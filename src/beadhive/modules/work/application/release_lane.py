"""The release lane (bh-7yqvzp): while a release is in flight, this frame's other remote
dispatches wait for it.

A validation run on GitHub Actions fans out to up to ``max_parallel`` jobs, about the account's
concurrent-job limit.  While a release is in flight (``just bump`` through the release push),
any other run this frame dispatches -- a molecule finish, a check routed remote, an advisory
shadow -- competes for the same runner slots, and the release's own ``release-exact`` run of
the bump commit B queues behind it.  The lane keeps that from happening:

* **Held.**  From the moment ``just bump`` dispatches B's ``release-exact`` run until the
  release push ends (success, failure or abandon), a marker in this host's state directory
  names the release commit B and the owning pid (:class:`LaneHold`).  ``just bump`` writes it
  (:meth:`ReleaseLane.acquire`), naming as owner a small keeper process
  (:meth:`ReleaseLane.keep`) it started first; the keeper lives while the lane is held.  The
  keeper never writes the marker: it only adopts a marker that already names its pid, and
  exits when none does within :attr:`ReleaseLane.adopt_within_s`, so a lane ended before the
  keeper got going is never re-created.
* **Waited on, never rerouted or dropped.**  :meth:`ReleaseLane.admit` is the remote-dispatch
  admission: while the lane is held, a gate that is not the release's own waits there, says
  it waits for the release lane (naming the release commit), and is admitted when the lane
  clears.  Waiters are released in arrival order: each takes a ticket in the queue directory
  and goes only when no older live ticket is left.  Nothing is run locally instead.
* **The release's own runs are never held**: a gate whose commit is the lane's B goes at once
  -- B's release-exact run, and B's own local release gate (``bh release attest``) whose
  routed keys or advisory shadows dispatch remote.
* **Stale is cleared, with a message.**  A marker whose owner pid is gone (a crashed or
  killed release) is removed by whoever reads it next, and that reader says so; it is never
  honoured.  So is a marker held past :attr:`ReleaseLane.max_hold_s` since it was taken, even
  when its owner pid is alive (a keeper that died and whose pid was reused).  A ticket whose
  owner pid is gone is dropped from the queue the same way.
* **Ended** by :meth:`ReleaseLane.release` (the push ended, the release refused or was
  abandoned): the marker is removed, the keeper sees it on its next poll and exits, and the
  waiters go in order.

Every effect is injected: the state directory, the wall ``clock``, the ``sleep`` between polls,
the pid probe (``alive``), this process's ``pid`` and the console.  Nothing here reads config.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "LANE_FILE",
    "QUEUE_DIR",
    "LaneHold",
    "LaneWait",
    "ReleaseLane",
    "pid_alive",
]

#: The lane marker, in the host state directory.
LANE_FILE = "release-lane.json"
#: The waiters' tickets, one file per waiting dispatch, in arrival order by name.
QUEUE_DIR = "release-lane-queue"
#: How often a waiter (and the keeper) re-reads the lane.
DEFAULT_POLL_S = 5.0
#: How long a starting keeper waits for ``just bump``'s marker naming it (it never writes one).
DEFAULT_ADOPT_WITHIN_S = 60.0


def pid_alive(pid: int) -> bool:
    """Whether ``pid`` names a live process on this host.  A process that exists but is not
    ours (``PermissionError``) is alive: only a missing process is evidence of an end."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


@dataclass(frozen=True)
class LaneHold:
    """A held lane: the release commit B, the owning pid, the host and when it was taken."""

    sha: str
    pid: int
    host: str = ""
    since: float = 0.0

    @property
    def short(self) -> str:
        return self.sha[:12]

    def to_json(self) -> dict:
        return {"sha": self.sha, "pid": self.pid, "host": self.host, "since": self.since}

    @classmethod
    def from_json(cls, data: object) -> LaneHold | None:
        if not isinstance(data, dict):
            return None
        sha, pid = data.get("sha"), data.get("pid")
        if not isinstance(sha, str) or not sha or type(pid) is not int or pid <= 0:
            return None
        since = data.get("since")
        return cls(
            sha=sha,
            pid=pid,
            host=str(data.get("host") or ""),
            since=float(since) if isinstance(since, int | float) else 0.0,
        )


@dataclass(frozen=True)
class LaneWait:
    """What one admission waited for: the release commit and how long (seconds)."""

    release: str
    waited_s: float

    def to_json(self) -> dict:
        return {"release": self.release, "waited_seconds": round(self.waited_s, 3)}


def _write_atomic(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _read_json(path: Path) -> object:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@dataclass
class ReleaseLane:
    """This host's release lane under ``root`` (module docstring)."""

    root: Path
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    echo: Callable[[str], None] = lambda _line: None
    alive: Callable[[int], bool] = pid_alive
    pid: int = field(default_factory=os.getpid)
    host: str = ""
    poll_s: float = DEFAULT_POLL_S
    #: The hold bound (``release.lane_max_hold_seconds``; ``0``: no bound): a marker taken
    #: longer ago than this is stale whoever owns it, and the keeper ends its lane there.
    max_hold_s: float = 0.0
    #: How long a starting keeper looks for the marker naming it before it gives up.
    adopt_within_s: float = DEFAULT_ADOPT_WITHIN_S

    @property
    def path(self) -> Path:
        return self.root / LANE_FILE

    @property
    def queue(self) -> Path:
        return self.root / QUEUE_DIR

    # -- the marker ------------------------------------------------------------------------

    def read(self) -> LaneHold | None:
        """The marker as written (no liveness check); ``None`` when absent or unreadable."""
        return LaneHold.from_json(_read_json(self.path))

    def held(self) -> LaneHold | None:
        """The lane while it is honoured: ``None`` when it is not held.  A marker whose owner
        is gone, or that was taken more than :attr:`max_hold_s` ago, is stale: it is removed
        here, with a message, and not honoured.  A marker that cannot be parsed is removed the
        same way (it can hold nothing)."""
        if not self.path.exists():
            return None
        hold = self.read()
        if hold is None:
            self._unlink(self.path)
            self.echo("  · release lane: an unreadable lane marker was cleared")
            return None
        if self._past_bound(hold):
            if self._remove_if(hold):
                self.echo(
                    f"  · release lane: release {hold.short}'s lane was taken more than "
                    f"{self.max_hold_s:.0f}s ago, past the lane's bound; the stale lane was "
                    "cleared, not honoured"
                )
            return None
        if self.alive(hold.pid):
            return hold
        if self._remove_if(hold):
            self.echo(
                f"  · release lane: release {hold.short}'s lane owner (pid {hold.pid}) is gone; "
                "the stale lane was cleared, not honoured"
            )
        return None

    def _past_bound(self, hold: LaneHold) -> bool:
        return (
            self.max_hold_s > 0 and hold.since > 0 and self.clock() - hold.since >= self.max_hold_s
        )

    def acquire(self, sha: str, *, owner: int | None = None) -> LaneHold:
        """Hold the lane for release ``sha``, owned by ``owner`` (default: this process).  A
        lane already held for another release is taken over (the newer bump is the release in
        flight), and said so."""
        previous = self.held()
        hold = LaneHold(
            sha=sha,
            pid=self.pid if owner is None else owner,
            host=self.host,
            since=self.clock(),
        )
        if previous is not None and previous.sha != sha:
            self.echo(
                f"  · release lane: taken over from release {previous.short} (pid {previous.pid})"
            )
        _write_atomic(self.path, json.dumps(hold.to_json(), sort_keys=True) + "\n")
        return hold

    def release(self, sha: str | None = None, *, why: str = "") -> LaneHold | None:
        """End the lane (``sha``: only when it is that release's).  The removed hold, or
        ``None`` when nothing was held for it.  Idempotent."""
        hold = self.read()
        if hold is None or (sha is not None and hold.sha != sha):
            return None
        if not self._remove_if(hold):
            return None
        self.echo(f"· release lane of {hold.short} ended{f': {why}' if why else ''}")
        return hold

    def _remove_if(self, hold: LaneHold) -> bool:
        """Remove the marker only while it still names ``hold`` (another process may have
        taken the lane over since it was read)."""
        if self.read() != hold:
            return False
        return self._unlink(self.path)

    @staticmethod
    def _unlink(path: Path) -> bool:
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError:
            return False
        return True

    # -- admission -------------------------------------------------------------------------

    def _tickets(self) -> list[Path]:
        """Live tickets in arrival order; a ticket whose owner is gone is dropped here."""
        try:
            names = sorted(p for p in self.queue.iterdir() if p.suffix == ".json")
        except OSError:
            return []
        live: list[Path] = []
        for ticket in names:
            data = _read_json(ticket)
            pid = data.get("pid") if isinstance(data, dict) else None
            if type(pid) is int and self.alive(pid):
                live.append(ticket)
            elif self._unlink(ticket):
                self.echo(f"  · release lane: a waiter (pid {pid}) is gone; its turn was dropped")
        return live

    def _take_ticket(self, hold: LaneHold | None) -> Path:
        stamp = int(self.clock() * 1_000_000_000)
        ticket = self.queue / f"{stamp:020d}-{self.pid}-{uuid.uuid4().hex[:8]}.json"
        payload = {"pid": self.pid, "since": self.clock(), "release": hold.sha if hold else None}
        _write_atomic(ticket, json.dumps(payload, sort_keys=True) + "\n")
        return ticket

    def admit(
        self,
        commit: str | None = None,
        *,
        while_waiting: Callable[[], AbstractContextManager[object]] = contextlib.nullcontext,
    ) -> LaneWait | None:
        """Return once this frame's release lane lets a remote dispatch go; ``None`` when it
        went at once, else what it waited for.

        ``commit`` is the gate's own commit (``None``: unknown).  A gate of the lane's release
        commit B -- B's release-exact run or B's local release gate -- goes at once.  Any other
        dispatch goes at once only when the lane
        is not held and no earlier dispatch is still waiting its turn; otherwise it takes a
        ticket, says it waits for the release lane (naming the release commit), and polls
        every :attr:`poll_s` on the injected ``sleep`` until the lane clears and its ticket is
        the oldest live one.  ``while_waiting`` is entered only around the wait (a caller
        gives its host slot back there).  The ticket is removed however the wait ends."""
        hold = self.held()
        if hold is not None and commit and commit == hold.sha:
            return None  # the release's own runs are never held
        if hold is None and not self._tickets():
            return None
        ticket = self._take_ticket(hold)
        started = self.clock()
        waited_for = hold.sha if hold is not None else ""
        try:
            with while_waiting():
                announced: str | None = None
                while True:
                    if hold is not None:
                        waited_for = hold.sha
                        if announced != hold.sha:
                            self.echo(
                                f"  ⏸ waiting for the release lane: release {hold.short} "
                                f"(pid {hold.pid}) is in flight on this frame; this remote "
                                "dispatch waits for it, in order (not run locally, not dropped)"
                            )
                            announced = hold.sha
                    elif self._first(ticket):
                        break
                    self.sleep(self.poll_s)
                    hold = self.held()
        finally:
            self._unlink(ticket)
        waited = max(0.0, self.clock() - started)
        if announced is not None:
            self.echo(
                f"  ▶ release lane clear after {waited:.0f}s (waited for release "
                f"{waited_for[:12]}); dispatching"
            )
        return LaneWait(release=waited_for, waited_s=waited)

    def _first(self, ticket: Path) -> bool:
        live = self._tickets()
        return not live or live[0] == ticket or ticket not in live

    # -- the keeper ------------------------------------------------------------------------

    def keep(self, sha: str, *, max_hold_s: float | None = None) -> str:
        """Own the lane for ``sha`` until it is ended (or taken over), or for at most
        ``max_hold_s`` seconds since it was taken (default :attr:`max_hold_s`; ``0``: no
        bound).  Returns why the hold ended; a hold past its bound ends the lane itself, so the
        frame is never held forever.

        The keeper never takes the lane: it adopts only a marker for ``sha`` that names this
        process as owner (``just bump`` writes it right after starting the keeper).  When none
        does within :attr:`adopt_within_s` on the injected clock -- the lane was ended before
        the keeper got going, or was never written -- it exits with ``"not adopted"``."""
        bound = self.max_hold_s if max_hold_s is None else max_hold_s
        started = self.clock()
        adopted: LaneHold | None = None
        while True:
            hold = self.read()
            mine = hold is not None and hold.sha == sha and hold.pid == self.pid
            if adopted is None:
                if mine:
                    adopted = hold
                elif self.clock() - started >= self.adopt_within_s:
                    return "not adopted"
                else:
                    self.sleep(self.poll_s)
                    continue
            if not mine:
                return "ended"
            since = adopted.since if adopted.since > 0 else started
            if bound > 0 and self.clock() - since >= bound:
                self.release(sha, why=f"held {bound:.0f}s, the lane's bound")
                return "bound"
            self.sleep(self.poll_s)
