"""Host quiet mode (bh-d1d87j): a machine-enforced pause for new validation on this host.

Installs and the release-pointer adopt need every agent paused. A message asking agents to stop
is not a pause: a new ``bh work submit`` started anyway on 2026-12-21. Quiet mode is one state
file under the bh home, ``$BH_HOME/quiesce.json``, that ``bh work check``, ``submit``, ``merge``
and ``finish`` (and the ``just attest`` / ``just remote-attest`` recipes, through :func:`main`)
read before they start. While it is on they refuse with the reason and who set it, exit
:data:`EXIT_QUIESCED`. A run that already started is never interrupted: it reads nothing here
after it starts, and :func:`in_flight` reports it as draining.

No config key: quiet is off unless the file says otherwise, so an absent file is today's
behavior exactly. A file that exists but cannot be read is quiet (fail closed): the refusal
names the file, and ``bh host quiesce off`` rewrites it.

``bh host runtime adopt`` and ``switch`` hold quiet for their duration through :func:`held`,
and clear it afterwards only when they set it themselves (the token they wrote is still the
file's). An operator's own ``on`` always writes a fresh token, so an adopt that started under
the operator's quiet, or whose quiet the operator re-asserted, leaves it on.

Every function takes the state file's path, so tests need no clock and no sleep: the path and
``now`` are parameters, and :func:`state_path` is only the default.
"""

from __future__ import annotations

import argparse
import fcntl
import getpass
import json
import os
import secrets
import socket
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

#: Exit code of a lifecycle verb (or the attest guard) refused because the host is quiet.
#: ``EX_NOPERM`` from sysexits: not a failure of the work, a refusal to start it.
EXIT_QUIESCED = 77

STATE_FILE = "quiesce.json"
SCHEMA = 1

Clock = Callable[[], datetime]


@dataclass(frozen=True)
class QuietState:
    """What the state file says. ``quiet`` False with ``reason`` set is the last quiet, kept."""

    quiet: bool
    reason: str | None = None
    set_by: str | None = None
    set_at: str | None = None
    token: str | None = None
    cleared_by: str | None = None
    cleared_at: str | None = None
    path: str | None = None

    def as_dict(self) -> dict:
        row = asdict(self)
        row.pop("token")
        return row


def default_home() -> Path:
    """``$BH_HOME``, else ``$WS_HOME`` (empty values skipped), else ``~/.beadhive``: the bh home,
    read without loading config so the attest guard stays a few imports (the release store's
    ``host_runtime_reader.default_home`` rule)."""
    for name in ("BH_HOME", "WS_HOME"):
        if os.environ.get(name):
            return Path(os.environ[name]).expanduser()
    return Path("~/.beadhive").expanduser()


def state_path(home: Path | None = None) -> Path:
    """``<bh home>/quiesce.json``."""
    return (home if home is not None else default_home()) / STATE_FILE


def default_actor(as_: str | None = None) -> str:
    """Who is setting quiet: ``--as``, else ``$BH_DEV``, else ``user@hostname``."""
    if as_:
        return as_
    if os.environ.get("BH_DEV"):
        return os.environ["BH_DEV"]
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no passwd entry still names the host
        user = "unknown"
    return f"{user}@{socket.gethostname()}"


def _now(clock: Clock | None) -> str:
    value = clock() if clock is not None else datetime.now(UTC)
    return value.isoformat(timespec="seconds")


def read_state(path: Path) -> QuietState:
    """The state at ``path``: absent is off; unreadable or malformed is quiet (fail closed)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return QuietState(quiet=False, path=str(path))
    except OSError as exc:
        return _unreadable(path, str(exc))
    try:
        data = json.loads(text)
    except ValueError as exc:
        return _unreadable(path, f"not JSON ({exc})")
    if not isinstance(data, dict) or not isinstance(data.get("quiet"), bool):
        return _unreadable(path, "no boolean 'quiet'")

    def text_of(key: str) -> str | None:
        value = data.get(key)
        return value if isinstance(value, str) else None

    return QuietState(
        quiet=data["quiet"],
        reason=text_of("reason"),
        set_by=text_of("set_by"),
        set_at=text_of("set_at"),
        token=text_of("token"),
        cleared_by=text_of("cleared_by"),
        cleared_at=text_of("cleared_at"),
        path=str(path),
    )


def _unreadable(path: Path, why: str) -> QuietState:
    return QuietState(
        quiet=True,
        reason=(
            f"the quiet-mode state file is unreadable ({why}); `bh host quiesce off` rewrites it"
        ),
        set_by="unknown",
        path=str(path),
    )


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Serialize read-modify-write of the state file (on, off, held) across processes, with an
    ``flock`` on its directory so no lock file is left behind. Readers (the guard, status) take
    no lock: every write is an atomic rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the last descriptor releases the lock


def _raw(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _restore(path: Path, raw: bytes | None) -> None:
    if raw is None:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)


def _write_on(path: Path, *, reason: str, set_by: str, clock: Clock | None) -> QuietState:
    state = QuietState(
        quiet=True,
        reason=reason,
        set_by=set_by,
        set_at=_now(clock),
        token=secrets.token_hex(8),
        path=str(path),
    )
    _write(
        path,
        {
            "schema": SCHEMA,
            "quiet": True,
            "reason": state.reason,
            "set_by": state.set_by,
            "set_at": state.set_at,
            "token": state.token,
        },
    )
    return state


def set_quiet(
    path: Path, *, reason: str, set_by: str, clock: Clock | None = None
) -> tuple[QuietState, QuietState]:
    """Turn quiet on (or re-assert it with a new reason and owner). Returns (before, after).

    Always writes a fresh token, so a :func:`held` holder that started before this no longer
    owns the quiet and leaves it on when it finishes."""
    with _locked(path):
        before = read_state(path)
        return before, _write_on(path, reason=reason, set_by=set_by, clock=clock)


def clear(
    path: Path, *, cleared_by: str, token: str | None = None, clock: Clock | None = None
) -> tuple[QuietState, bool]:
    """Turn quiet off. With ``token``, only when the file still carries it (the holder's own
    quiet). Returns (the state before, whether this call cleared it). Off already: no write."""
    with _locked(path):
        before = read_state(path)
        if not before.quiet or (token is not None and before.token != token):
            return before, False
        _write(
            path,
            {
                "schema": SCHEMA,
                "quiet": False,
                "reason": before.reason,
                "set_by": before.set_by,
                "set_at": before.set_at,
                "cleared_by": cleared_by,
                "cleared_at": _now(clock),
            },
        )
        return before, True


def refusal(verb: str, state: QuietState) -> str:
    """The message a refused verb prints: the reason, who set it and when, and the way out."""
    when = f" at {state.set_at}" if state.set_at else ""
    return (
        f"✗ this host is quiet: `{verb}` refused (exit {EXIT_QUIESCED}); nothing started\n"
        f"  reason: {state.reason or 'none given'}\n"
        f"  set by: {state.set_by or 'unknown'}{when}\n"
        "  Runs already in flight finish. Retry once `bh host quiesce status` shows quiet off"
        " (`bh host quiesce off` clears it)."
    )


def check(verb: str, path: Path | None = None) -> str | None:
    """``None`` when ``verb`` may start, else the refusal message. Reads one file."""
    state = read_state(path if path is not None else state_path())
    return refusal(verb, state) if state.quiet else None


@contextmanager
def held(
    verb: str, path: Path | None = None, *, clock: Clock | None = None
) -> Iterator[QuietState | None]:
    """Hold quiet for the body (adopt, switch). Yields the quiet this call set, or ``None`` when
    quiet was already on (then it is left exactly as found).

    A quiet this call set is undone in ``finally``, however the body ends, and only while the
    file still carries this call's token: the state file is put back exactly as it was before
    (absent stays absent, an earlier quiet's record is kept), so a held verb leaves nothing
    behind. Someone else's ``on`` in the meantime replaced the token, so their quiet stays."""
    target = path if path is not None else state_path()
    holder = f"{verb} (pid {os.getpid()})"
    with _locked(target):
        if read_state(target).quiet:
            owned, prior = None, None
        else:
            prior = _raw(target)
            owned = _write_on(target, reason=f"{verb} in progress", set_by=holder, clock=clock)
    try:
        yield owned
    finally:
        if owned is not None:
            with _locked(target):
                if read_state(target).token == owned.token:
                    _restore(target, prior)


# ---------------------------------------------------------------- in-flight runs (draining)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def in_flight(
    hives: Iterable[tuple[str, Path]],
    *,
    host_id: str | None,
    running: Callable[[Path], list[dict]],
    pid_alive: Callable[[int], bool] = _pid_alive,
) -> list[dict]:
    """Validation runs this host's ledgers record as running, one row per run.

    ``hives`` is (name, hive dir); ``running`` reads one hive's running manifests
    (``validation_records.running_runs``). A run owned by another host is skipped (its ledger
    copy is not this host's to drain). ``owner_alive`` is False for a run whose owner pid is
    gone: a crashed run the next submit abandons, not one still draining."""
    rows: list[dict] = []
    for name, hive_dir in hives:
        try:
            runs = running(hive_dir)
        except Exception:  # noqa: BLE001 - one unreadable ledger never hides the others
            continue
        for run in runs:
            owner = run.get("owner") or {}
            if host_id is not None and owner.get("host") not in (None, host_id):
                continue
            pid = owner.get("pid")
            rows.append(
                {
                    "hive": name,
                    "run_id": run.get("run_id"),
                    "bead": run.get("bead"),
                    "phase": run.get("phase"),
                    "pid": pid,
                    "started_at": run.get("started_at"),
                    "owner_alive": pid_alive(pid) if isinstance(pid, int) else None,
                }
            )
    return rows


def status_payload(state: QuietState, runs: list[dict]) -> dict:
    live = [run for run in runs if run.get("owner_alive") is not False]
    return {
        **state.as_dict(),
        "draining": state.quiet and bool(live),
        "in_flight": runs,
    }


def status_lines(payload: dict) -> list[str]:
    lines: list[str] = []
    if payload["quiet"]:
        lines.append("quiet: on")
        lines.append(f"  reason: {payload.get('reason') or 'none given'}")
        when = f" at {payload['set_at']}" if payload.get("set_at") else ""
        lines.append(f"  set by: {payload.get('set_by') or 'unknown'}{when}")
    else:
        lines.append("quiet: off")
        if payload.get("cleared_at"):
            lines.append(
                f"  last cleared by {payload.get('cleared_by') or 'unknown'}"
                f" at {payload['cleared_at']}"
            )
    runs = payload["in_flight"]
    live = [run for run in runs if run.get("owner_alive") is not False]
    if payload["quiet"]:
        lines.append(
            f"draining: {len(live)} validation run(s) in flight"
            if live
            else "drained: no validation run in flight"
        )
    else:
        lines.append(f"in flight: {len(live)} validation run(s)")
    for run in runs:
        dead = " (owner gone: not draining)" if run.get("owner_alive") is False else ""
        lines.append(
            f"  {run['hive']} {run.get('run_id')} bead {run.get('bead') or '-'}"
            f" phase {run.get('phase') or '-'} pid {run.get('pid')}"
            f" since {run.get('started_at') or '?'}{dead}"
        )
    return lines


# ---------------------------------------------------------------- the attest guard entry


def main(argv: list[str] | None = None) -> int:
    """``python -m beadhive.modules.work.application.host_quiesce guard --verb V [--state P]``:
    exit 0 when ``V`` may start, else print the refusal and exit :data:`EXIT_QUIESCED`. The
    ``just attest`` and ``just remote-attest`` recipes run it first."""
    parser = argparse.ArgumentParser(prog=f"python -m {__name__}")
    sub = parser.add_subparsers(dest="command", required=True)
    guard = sub.add_parser("guard", help="refuse to start when this host is quiet")
    guard.add_argument("--verb", required=True, help="the command being started")
    guard.add_argument("--state", type=Path, default=None, help="the state file (tests)")
    args = parser.parse_args(argv)
    message = check(args.verb, args.state)
    if message is None:
        return 0
    print(message, file=sys.stderr)
    return EXIT_QUIESCED


if __name__ == "__main__":
    raise SystemExit(main())
