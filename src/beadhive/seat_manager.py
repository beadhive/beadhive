"""The seat manager: the one process an outside runtime's host starts to run ONE seat turn that
the loop has already claimed and scheduled (bh-gp4mf).

An outside runtime (Gas City, say) cannot hold a seat's pipes: its sessions are not child
processes of the loop. So the runtime's ``schedule()`` hands the loop's own inputs (workspace,
bead, instructions, session id, model or routing decision, bundle) to this manager, which its host
starts as the session program. The public face is :mod:`beadhive.runtime.manager`; this module is
the process owner behind it.

WHAT IT DOES
------------
1. Takes an exclusive lock keyed on the LOOP's session id. A second manager for the same session
   (a host that relaunches an exited session under the same id, or creates a second session with
   the same alias) finds the lock held, or a result already recorded, and starts no seat.
2. Decides the launch through :func:`beadhive.localloop.plan_seat_launch`, the same function
   ``LocalRuntime.schedule`` uses: launch checks, routing block, model translation, workspace
   validation, argv, run journal. A refusal is recorded as the turn's result.
3. Spawns the seat through :func:`beadhive.localloop.spawn_seat`: its own session and process
   group, all three pipes held, ``BAML_PROFILE_DIR`` stamped, journal ``process.spawned``.
4. Starts :mod:`beadhive.process_watchdog` for the seat's group, so a SIGKILLed manager does not
   strand its seat.
5. Waits for the seat to exit or for a stop signal, then walks the stop ladder (below), reaps the
   group, and never returns while anything in it is alive.
6. Records the result: first a write-once local record (``fsync``\\ ed), then the bead's outcome
   record ``bh.outcome.<session_id>`` through the outcome sink. If the bead write is cut off, the
   local record stays, and the next manager start for the session or the runtime's ``observe()``
   publishes it.

It makes NO lifecycle writes. It never claims, assigns, changes status, writes a label or a cause,
or resolves a gate. The one bead write is its own outcome record.

THE STOP LADDER (graces from the bh-4vcb2 spike, docs/spikes/bh-4vcb2-gc-session-stop.md)
------------------------------------------------------------------------------------------------
``SIGINT``, ``SIGHUP`` and ``SIGTERM`` are handled from before the seat is spawned. The first one
starts ONE stop; a later one can only make it harder, never restart it. The steps, in order, each
taken only when it fits the signal received:

* ``cooperative`` (the wrap-up line): ALWAYS skipped. It needs up to a minute, and no measured
  stop path gives one.
* ``hard`` (the out-of-band control request on the seat's stdin): only when the first signal was
  SIGINT, the one stop that comes with a warning window. It waits :attr:`Ladder.soft_grace`, and a
  later SIGHUP or SIGTERM cuts that wait short. Skipped for SIGHUP or SIGTERM first: that is a hard
  stop, the normal case (pool sessions, ``--force``, close, kill, suspend, reset, drain).
* ``signal``: SIGTERM to the seat's direct child only, holding the pipe for
  :attr:`Ladder.envelope_grace` while a priced envelope arrives.
* the reaper: group SIGTERM, then group SIGKILL, :attr:`Ladder.terminate_grace` each, polled until
  the group is gone.

Never SIGINT to a seat (:data:`beadhive.localloop.FORBIDDEN_SIGNALS`).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import identity, localloop, log, otel, outcome, seatrun
from .runtime.protocol import RoleOutcome

_LOG = log.get_logger(__name__)

#: The signals a manager treats as "stop". The first SIGINT is the only soft one.
STOP_SIGNALS: tuple[signal.Signals, ...] = (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)

#: Exit status: a result is recorded for the session (by this run or an earlier one), or another
#: live manager owns it. A host that relaunches on exit finds the result and starts no seat.
EXIT_RECORDED = 0
#: Exit status: no result could be recorded locally (the state directory is not writable).
EXIT_UNRECORDED = 3

RECORD_VERSION = 1

#: How a turn ended, as the local record names it.
ENDED_EXITED = "exited"  # the seat finished on its own
ENDED_STOPPED = "stopped"  # a stop signal walked the ladder
ENDED_REFUSED = "refused"  # the launch was refused before anything started
ENDED_CRASHED = "crashed"  # a manager started the seat and died before recording


@dataclass(frozen=True)
class Ladder:
    """The stop ladder's graces, in seconds. Starting values from the bh-4vcb2 spike for the
    tmux provider, where the seat gets 2.0 s after gc's own SIGTERM and the manager 4.0 s after
    the first stop signal. A real seat's envelope arrives about 0.63 s after SIGTERM (bh-a7so.7),
    which ``envelope_grace`` twice over covers (the exit wait, then the pipe read). Worst case
    for a hard stop of a seat that ignores SIGTERM: about 2.3 s to an empty group, and the local
    record is written straight after."""

    #: SIGINT only: how long to wait after the control request before SIGTERM.
    soft_grace: float = 1.0
    #: How long to hold the pipe for the seat's envelope, after SIGTERM and again at harvest.
    envelope_grace: float = 0.6
    #: Each of the reaper's two waits (after group SIGTERM, after group SIGKILL).
    terminate_grace: float = 0.25
    #: After a stop that only ever saw SIGINT: how long to stay up, seat already reaped and the
    #: result recorded, for the host's hard stop. Measured in the Gas City sandbox: a manager that
    #: exits inside the interrupt window makes gc's following stop fail ("unexpected pane process
    #: state"). gc's window is its ``shutdown_timeout`` (default 5 s); a later SIGHUP or SIGTERM
    #: ends the wait at once.
    soft_linger: float = 6.0
    #: After the result is recorded, how long to stay up for the host to stop the session (0:
    #: exit at once). Measured in the Gas City sandbox: ``gc session close`` of a session whose
    #: program had already exited failed ("unexpected pane process state"), and gc relaunches an
    #: exited session. A runtime that closes the session once ``observe()`` is terminal sets this
    #: so the close finds a live program; a SIGHUP or SIGTERM ends the wait at once.
    hold_after_result: float = 0.0


@dataclass(frozen=True)
class SeatRequest:
    """The loop's own ``schedule()`` inputs plus the launch inputs ``LocalRuntime`` takes from
    config, exactly what the manager needs to launch the seat the loop asked for."""

    bead_id: str
    role: str
    workspace: str
    instructions: str
    #: The LOOP's session id: the seat's ``--session_id`` and the key of everything recorded.
    session_id: str
    model: str | None = None
    decision: object | None = None  # beadhive.model_routing.ModelDecision
    action: str = "schedule"
    seat_command: str = "bh-{role}"
    seat_bundle: str = ""
    harness: str = "claude"


# ---- the per-session files -------------------------------------------------------------------


def _file_stem(session_id: str) -> str:
    """A filesystem-safe, collision-free name for one session's files."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", session_id)[:80] or "session"
    return f"{safe}-{hashlib.sha256(session_id.encode()).hexdigest()[:12]}"


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class SessionFiles:
    """One session's files under the manager's state directory.

    ``<stem>.lock`` is held (``flock``) by the live manager for its whole life. ``<stem>.started``
    says a seat was spawned. ``<stem>.record.json`` is the write-once result. ``<stem>.published``
    says the result reached the bead. ``<stem>.log`` is the manager's own log."""

    def __init__(self, state_dir: str | os.PathLike[str], session_id: str):
        if not session_id:
            raise ValueError("a seat manager needs a session id")
        self.dir = Path(state_dir)
        self.session_id = session_id
        stem = _file_stem(session_id)
        self.lock_path = self.dir / f"{stem}.lock"
        self.started_path = self.dir / f"{stem}.started"
        self.record_path = self.dir / f"{stem}.record.json"
        self.published_path = self.dir / f"{stem}.published"
        self.log_path = self.dir / f"{stem}.log"

    def ensure(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)

    # The lock. The fd is close-on-exec (Python's default) and every child is spawned with
    # close_fds, so neither the seat nor the watchdog can keep it held after the manager dies.

    def try_lock(self) -> int | None:
        """The lock's fd when this process now holds it, ``None`` when another process does."""
        self.ensure()
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        return fd

    @staticmethod
    def unlock(fd: int | None) -> None:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)  # closing the only fd releases the flock

    def started(self) -> dict | None:
        return _read_json(self.started_path)

    def mark_started(self, info: dict) -> None:
        self.ensure()
        _write_durable(self.started_path, info)

    def record(self) -> dict | None:
        return _read_json(self.record_path)

    def write_record(self, record: dict) -> bool:
        """Write the result once, durably. ``False`` when a record already exists (it stays)."""
        self.ensure()
        tmp = self.dir / f".{self.record_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        try:
            _write_durable(tmp, record)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()  # a full disk must not leave a partial file behind
            raise
        try:
            os.link(tmp, self.record_path)  # atomic and exclusive: never overwrites
        except FileExistsError:
            return False
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
        _fsync_dir(self.dir)
        return True

    def published(self) -> bool:
        return self.published_path.exists()

    def mark_published(self) -> None:
        with contextlib.suppress(OSError):
            _write_durable(self.published_path, {"session_id": self.session_id})


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_durable(path: Path, data: dict) -> None:
    """Write *data* to *path*, owner-only (0600, like the lock and the log), and fsync it."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, sort_keys=True))
        fh.flush()
        os.fsync(fh.fileno())


# ---- records -----------------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _envelope(session_id: str, reason: str) -> dict:
    """A killed-run envelope (no ``outcome``): classifies ``failed`` with *reason*."""
    return {"session_id": session_id, "cost_usd": 0.0, "usage": {}, "terminal_reason": reason}


def make_record(
    *,
    bead_id: str,
    session_id: str,
    document: dict,
    ended: str,
    actor: str = "",
    exit_code: int | None = None,
    stop: dict | None = None,
    routing: dict | None = None,
) -> dict:
    """One session's local record. ``document`` is exactly what goes to the bead's
    ``bh.outcome.<session_id>`` key; the rest stays local (how the turn ended, the stop steps)."""
    return {
        "version": RECORD_VERSION,
        "bead_id": bead_id,
        "session_id": session_id,
        "document": document,
        "ended": ended,
        "exit_code": exit_code,
        "stop": stop,
        "routing": routing,
        "actor": actor,
        "recorded_at": _now(),
    }


def crash_record(bead_id: str, session_id: str, *, actor: str = "", detail: str = "") -> dict:
    """The result for a session whose manager started a seat and died without recording."""
    reason = "seat manager ended without recording a result after starting the seat"
    return make_record(
        bead_id=bead_id,
        session_id=session_id,
        document=_envelope(session_id, f"{reason}{'; ' + detail if detail else ''}"),
        ended=ENDED_CRASHED,
        actor=actor,
    )


def refused_document(session_id: str, bead_id: str, *, status: str, reason: str) -> dict:
    """The record of a launch refused before anything started. A strict routing block is
    ``blocked`` (what the loop records for the same refusal); anything else is ``failed``."""
    if status == "blocked":
        return {
            "outcome": {"status": "blocked", "summary": reason, "bead_id": bead_id},
            "session_id": session_id,
            "cost_usd": 0.0,
            "usage": {},
            "packs": [],
        }
    return _envelope(session_id, f"launch refused: {reason}")


def record_outcome(record: dict) -> RoleOutcome:
    """The :class:`RoleOutcome` a local record answers, through the shared classifier: what
    ``LocalRuntime.observe`` would have answered from the same stdout and exit code, plus the
    stop rung when the turn was stopped."""
    text = json.dumps(record.get("document") or {})
    exit_code = record.get("exit_code")
    cls = seatrun.classify_run(
        exit_code if isinstance(exit_code, int) else -1, text, bead=record.get("bead_id")
    )
    result = RoleOutcome.from_classification(
        cls,
        routing=record.get("routing"),
        exit_code=exit_code if isinstance(exit_code, int) else None,
    )
    stop = record.get("stop") or {}
    rung = stop.get("rung") if isinstance(stop, dict) else None
    return dataclasses.replace(result, cancel_rung=rung) if rung else result


# ---- publishing ----------------------------------------------------------------------------------

#: ``(record) -> True`` once the bead carries the session's record. *record* is the local
#: record (:func:`make_record`): its ``bead_id``, ``session_id``, ``document`` and ``actor``.
Publisher = Callable[[dict], bool]


class BeadPublisher:
    """Publish a record to ``bh.outcome.<session_id>`` through the outcome sink
    (:func:`beadhive.outcome.write`): one metadata key, write-once, as *actor* (else the actor
    the record names, which is the manager's)."""

    def __init__(self, hive_dir: str | os.PathLike[str], actor: str = ""):
        self.hive_dir = Path(hive_dir)
        self.actor = actor

    def __call__(self, record: dict) -> bool:
        bead_id = record["bead_id"]
        # Never an empty actor: bd would then fall back to its own default (inside a Gas City
        # session, the session's BEADS_ACTOR), and the record would be misattributed.
        actor = self.actor or record.get("actor") or identity.resolve_actor()
        try:
            outcome.write(
                bead_id,
                record["session_id"],
                json.dumps(record["document"]),
                exit_code=None,
                cwd=self.hive_dir,
                actor=actor,
            )
        except outcome.OutcomeWriteError as exc:
            _LOG.warning("seat_manager_publish_failed", bead=bead_id, error=str(exc))
            return False
        return True


def publish_record(files: SessionFiles, record: dict, publisher: Publisher | None) -> bool:
    """Publish *record* unless that already happened. ``True`` once the bead carries it."""
    if files.published():
        return True
    if publisher is None:
        return False
    try:
        done = publisher(record)
    except Exception as exc:  # noqa: BLE001 - a failed publish leaves the local record for later
        _LOG.warning("seat_manager_publish_raised", session_id=files.session_id, error=str(exc))
        return False
    if done:
        files.mark_published()
    return bool(done)


# ---- the manager -------------------------------------------------------------------------------


class SeatManager:
    """One seat turn, owned from spawn to recorded result. See the module docstring.

    Everything a test needs to drive it without real signals is injectable: ``request_stop`` is
    what the signal handlers call, and ``install_signal_handlers=False`` leaves the process's
    handlers alone."""

    def __init__(
        self,
        request: SeatRequest,
        *,
        state_dir: str | os.PathLike[str],
        publisher: Publisher | None = None,
        actor: str = "",
        ladder: Ladder | None = None,
        launch_context: Callable[[str], localloop.SeatLaunchContext] | None = None,
        run_identity: Callable | None = None,
        journal_base: Path | None = None,
        env: dict | None = None,
        lock_wait: float = 3.0,
        watchdog: bool = True,
        install_signal_handlers: bool = True,
    ):
        self.request = request
        self.files = SessionFiles(state_dir, request.session_id)
        self.publisher = publisher
        self.actor = actor
        self.ladder = ladder or Ladder()
        self._launch_context = launch_context
        self._run_identity = run_identity
        self._journal_base = journal_base
        self.env = env
        self.lock_wait = lock_wait
        self.watchdog_enabled = watchdog
        self._install_handlers = install_signal_handlers
        #: Every stop signal received, in order, by name.
        self.signals_received: list[str] = []
        self._stop: asyncio.Event | None = None
        self._hard: asyncio.Event | None = None
        self.seat: localloop.SeatProcess | None = None
        self.watchdog: subprocess.Popen | None = None
        #: The record this run wrote (or found), once it has one.
        self.record: dict | None = None
        self.published = False

    # ---- signals -------------------------------------------------------------------------

    def request_stop(self, sig: signal.Signals) -> None:
        """Ask for a stop, as a signal handler would. The first request starts the ladder; a
        SIGHUP or SIGTERM after a SIGINT makes it a hard stop; nothing ever restarts it."""
        sig = signal.Signals(sig)
        self.signals_received.append(sig.name)
        self._note("stop_signal", signal=sig.name, nth=len(self.signals_received))
        self._apply(sig)

    def _apply(self, sig: signal.Signals) -> None:
        if self._stop is None:  # before run() made its events; run() applies it then
            return
        self._stop.set()
        if sig is not signal.SIGINT:
            self._hard.set()

    def _install(self, loop: asyncio.AbstractEventLoop) -> list[signal.Signals]:
        installed = []
        for sig in STOP_SIGNALS:
            try:
                loop.add_signal_handler(sig, self.request_stop, sig)
            except (NotImplementedError, RuntimeError, ValueError):
                continue
            installed.append(sig)
        return installed

    # ---- logging ---------------------------------------------------------------------------

    def _note(self, event: str, **fields: object) -> None:
        """One JSON line in the session log (``<stem>.log``): the manager's only output. It never
        writes to stdout or stderr, which may be a terminal that hung up."""
        line = {"t": round(time.monotonic(), 3), "at": _now(), "event": event, **fields}
        with contextlib.suppress(OSError):
            self.files.ensure()
            with open(self.files.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, default=str) + "\n")

    # ---- the run ---------------------------------------------------------------------------

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        self._stop, self._hard = asyncio.Event(), asyncio.Event()
        installed = self._install(loop) if self._install_handlers else []
        for name in list(self.signals_received):  # any stop that arrived before the loop ran
            self._apply(signal.Signals[name])
        self._note("manager_started", pid=os.getpid(), bead=self.request.bead_id)
        try:
            lock = await self._acquire_lock()
        except OSError as exc:  # the state directory cannot be written: start nothing
            self._note("state_dir_unusable", error=str(exc))
            return EXIT_UNRECORDED
        try:
            if lock is None:
                self._note("session_locked", reason="another seat manager holds this session")
                # A duplicate session the host will close: hold like the owner would, so that
                # close finds a live program too.
                await self._wait_for_host_stop()
                return EXIT_RECORDED
            code = await self._run_locked()
            await self._wait_for_host_stop()
            self._republish_before_release()
            return code
        finally:
            SessionFiles.unlock(lock)
            for sig in installed:
                with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                    loop.remove_signal_handler(sig)

    async def _acquire_lock(self) -> int | None:
        """The session lock, retried for ``lock_wait`` seconds: an ``observe()`` may hold it for
        an instant, and only a manager that keeps holding it is a duplicate."""
        deadline = time.monotonic() + max(self.lock_wait, 0.0)
        while True:
            fd = self.files.try_lock()
            if fd is not None or time.monotonic() >= deadline:
                return fd
            await asyncio.sleep(0.05)

    async def _run_locked(self) -> int:
        req = self.request
        existing = self.files.record()
        if existing is not None:
            self._note("result_exists", ended=existing.get("ended"))
            self.record = existing
            self.published = publish_record(self.files, existing, self.publisher)
            return EXIT_RECORDED
        if self.files.started() is not None:
            # An earlier manager for this session spawned a seat and died without a result. Never
            # start the seat a second time for one session: record the crash instead.
            self._note("earlier_manager_crashed")
            return self._finish(crash_record(req.bead_id, req.session_id, actor=self.actor))
        if self._stop.is_set():
            return self._finish_stopped_before_start()
        try:
            plan = localloop.plan_seat_launch(
                req.bead_id,
                req.role,
                workspace=req.workspace,
                instructions=req.instructions,
                session_id=req.session_id,
                model=req.model,
                decision=req.decision,
                action=req.action,
                seat_command=req.seat_command,
                seat_bundle=req.seat_bundle,
                harness=req.harness,
                launch_context=self._launch_context,
                run_identity=self._run_identity,
                journal_base=self._journal_base,
            )
        except Exception as exc:  # noqa: BLE001 - ScheduleRefused, RoleLaunchRefused, or worse
            # Whatever stopped the launch, the session gets a result rather than none at all.
            status = getattr(exc, "status", "failed")
            reason = getattr(exc, "reason", "") or _refusal_text(exc)
            self._note("launch_refused", status=status, reason=reason)
            return self._finish(
                make_record(
                    bead_id=req.bead_id,
                    session_id=req.session_id,
                    document=refused_document(
                        req.session_id, req.bead_id, status=status, reason=reason
                    ),
                    ended=ENDED_REFUSED,
                    actor=self.actor,
                )
            )
        if self._stop.is_set():  # a stop that arrived while the launch was being decided
            return self._finish_stopped_before_start()
        return await self._run_seat(plan)

    def _finish_stopped_before_start(self) -> int:
        req = self.request
        return self._finish(
            make_record(
                bead_id=req.bead_id,
                session_id=req.session_id,
                document=_envelope(
                    req.session_id,
                    f"stopped by {self.signals_received[0]} before the seat started",
                ),
                ended=ENDED_STOPPED,
                actor=self.actor,
                stop={"signals": list(self.signals_received), "rung": None, "steps": []},
            )
        )

    def _finish(self, record: dict) -> int:
        """Record *record* locally, then on the bead. A local write that fails (a full disk, an
        unwritable state directory) still tries the bead, and the exit status says so."""
        code = EXIT_RECORDED
        try:
            if not self.files.write_record(record):
                record = self.files.record() or record  # someone recorded first; theirs stands
            self._note("recorded", ended=record.get("ended"))
        except OSError as exc:
            code = EXIT_UNRECORDED
            self._note("local_record_failed", error=str(exc))
        self.record = record
        self.published = publish_record(self.files, record, self.publisher)
        self._note("published" if self.published else "publish_pending")
        return code

    async def _run_seat(self, plan: localloop.LaunchPlan) -> int:
        req = self.request
        seat_process_id = f"seat-{uuid.uuid4()}"
        try:
            self.files.mark_started(
                {"session_id": req.session_id, "bead_id": req.bead_id, "manager_pid": os.getpid()}
            )
        except OSError as exc:
            # Without the marker a later manager could start the seat again, so start none.
            self._note("started_marker_failed", error=str(exc))
            return self._finish(
                make_record(
                    bead_id=req.bead_id,
                    session_id=req.session_id,
                    document=_envelope(
                        req.session_id, f"launch refused: state directory not writable: {exc}"
                    ),
                    ended=ENDED_REFUSED,
                    actor=self.actor,
                )
            )
        try:
            with otel.record_agent_dispatch(
                agent=req.role,
                model=plan.canonical_model or "",
                system=plan.system,
                attributes=plan.attributes,
            ):
                seat = await self._spawn(plan, seat_process_id)
        except OSError as exc:
            reason = self._spawn_failure(plan, exc)
            self._note("spawn_failed", error=reason)
            return self._finish(
                make_record(
                    bead_id=req.bead_id,
                    session_id=req.session_id,
                    document=_envelope(req.session_id, reason),
                    ended=ENDED_REFUSED,
                    actor=self.actor,
                )
            )
        self.seat = seat
        self._note("seat_spawned", pid=seat.pid, pgid=seat.pgid)
        self.watchdog = self._start_watchdog(seat)
        try:
            record = await self._supervise(seat)
        except BaseException:
            # Whatever went wrong here, the seat's group must not outlive this process.
            await self._reap_until_gone(seat)
            raise
        code = self._finish(record)
        await self._await_watchdog()
        return code

    def _spawn_failure(self, plan: localloop.LaunchPlan, exc: OSError) -> str:
        """The recorded reason for a seat that did not start. When its program does not resolve
        (judged after the fact, with the seat's own environment and working directory, so
        nothing is guessed) the reason names the program and the config key and what provides
        it, with only the error's ``strerror``: the full error quotes ``argv[0]``, which may be
        an assignment carrying a secret, and this record is written to the bead (bh-hywm7).
        Any other failure keeps the error text."""
        from . import seat_program

        req = self.request
        program = plan.argv[0] if plan.argv else ""
        resolution = seat_program.resolve(program, env=self.env, cwd=req.workspace)
        if not resolution.refuses:
            return f"seat failed to start: {exc}"
        source = (
            seat_program.BAML_ARTIFACT_SOURCE
            if self._launch_context is not None
            else seat_program.MANAGER_SOURCE
        )
        text = seat_program.refusal_text(resolution, role=req.role, source=source)
        return f"seat failed to start: {text} ({exc.strerror or type(exc).__name__})"

    def _republish_before_release(self) -> None:
        """One more bead write, still holding the lock, when the first one did not land.

        While this manager holds the lock, ``observe()`` answers from the local record but may
        not publish it (one writer per session), and a loop stops observing a turn once it is
        terminal. So a result whose bead write failed earlier is retried here, after any hold or
        linger, before the lock is released. If this write fails too, the local record stays:
        the next ``observe()`` of the session, or the next manager start for it, publishes it."""
        if self.record is None or self.published or self.files.published():
            return
        self._note("publish_retry")
        self.published = publish_record(self.files, self.record, self.publisher)
        self._note("published" if self.published else "publish_pending")

    async def _wait_for_host_stop(self) -> None:
        """With the result recorded and the seat's group empty, stay up for the host's own stop:
        ``soft_linger`` after a stop that only saw SIGINT (exiting inside the host's interrupt
        window breaks its stop), and ``hold_after_result`` always. A SIGHUP or SIGTERM ends the
        wait at once. Nothing is left for the host to clean up either way."""
        waits = [self.ladder.hold_after_result]
        if self.signals_received and not self._hard.is_set():
            waits.append(self.ladder.soft_linger)
        wait = max(waits)
        if self._hard.is_set() or wait <= 0:
            return
        self._note("linger", grace=wait)
        deadline = time.monotonic() + wait
        while not self._hard.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        self._note("linger_done", hard_stop=self._hard.is_set())

    async def _spawn(self, plan: localloop.LaunchPlan, seat_process_id: str):
        req = self.request
        return await localloop.spawn_seat(
            plan.argv,
            bead_id=req.bead_id,
            role=req.role,
            action=req.action,
            session_id=seat_process_id,
            provider_continuation=req.session_id,
            cwd=req.workspace,
            env=self.env,
            routing=plan.routing,
            journal=plan.journal,
        )

    def _start_watchdog(self, seat: localloop.SeatProcess) -> subprocess.Popen | None:
        """:mod:`beadhive.process_watchdog`, outside the manager's group: if this process is
        SIGKILLed it SIGTERMs, then SIGKILLs, the seat's group, and it exits by itself once the
        group is empty. Nothing ever signals it."""
        if not self.watchdog_enabled or seat.pgid != seat.pid:
            return None
        token = _start_token(os.getpid())
        try:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "beadhive.process_watchdog",
                    str(os.getpid()),
                    token,
                    str(seat.pgid),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as exc:
            self._note("watchdog_unavailable", error=str(exc))
            return None
        self._note("watchdog_started", pid=proc.pid)
        return proc

    async def _await_watchdog(self) -> None:
        """Reap the watchdog, which exits once the seat's group is empty. Bounded and never a
        signal: a watchdog that has not exited yet is left to finish on its own."""
        proc = self.watchdog
        if proc is None:
            return
        deadline = time.monotonic() + 1.0
        while proc.poll() is None and time.monotonic() < deadline:
            await asyncio.sleep(0.02)

    async def _supervise(self, seat: localloop.SeatProcess) -> dict:
        while not seat.finished and not self._stop.is_set():
            await _first_of(seat, self._stop, timeout=None)
        if seat.finished:
            return await self._harvest(seat)
        return await self._stop_ladder(seat)

    async def _harvest(self, seat: localloop.SeatProcess) -> dict:
        """The seat finished on its own: read the held pipe, reap, classify, journal
        ``process.harvested`` (as ``LocalRuntime.observe`` does) and build the record."""
        stdout = await seat.collect(timeout=self.ladder.envelope_grace)
        reap = await localloop.reap_group(seat, grace=self.ladder.terminate_grace)
        if not reap.group_gone:
            reap = await self._reap_until_gone(seat)
        code = seat.proc.returncode
        cls = seatrun.classify_run(code or 0, stdout, bead=seat.bead_id)
        localloop.journal_harvest(seat, cls, reap)
        self._note("seat_harvested", exit_code=code, outcome=str(cls.outcome))
        stop = None
        if self.signals_received:  # a stop arrived as the seat was already exiting
            stop = {"signals": list(self.signals_received), "rung": localloop.RUNG_EXITED}
            stop["steps"] = []
        return make_record(
            bead_id=seat.bead_id,
            session_id=self.request.session_id,
            document=outcome.record_document(stdout, self.request.session_id, exit_code=code),
            ended=ENDED_EXITED,
            actor=self.actor,
            exit_code=code,
            stop=stop,
            routing=seat.routing,
        )

    async def _stop_ladder(self, seat: localloop.SeatProcess) -> dict:
        ladder = self.ladder
        steps: list[str] = ["cooperative:skipped"]
        rung = localloop.RUNG_EXITED
        if not self._hard.is_set() and not seat.finished:
            if seat.write_stdin(localloop.CONTROL_REQUEST_INTERRUPT):
                rung = localloop.RUNG_HARD
                steps.append("hard:control_request")
                self._note("stop_step", step="hard", grace=ladder.soft_grace)
                await _first_of(seat, self._hard, timeout=ladder.soft_grace)
                if self._hard.is_set() and not seat.finished:
                    steps.append("hard:cut_short")
            else:
                steps.append("hard:stdin_closed")
        else:
            steps.append("hard:skipped")
        if not seat.finished:
            rung = localloop.RUNG_SIGNAL
            localloop.send_signal(seat.pid, signal.SIGTERM, group=False)
            seat.signals.append("SIGTERM(child)")
            steps.append("signal:SIGTERM(child)")
            self._note("stop_step", step="signal", grace=ladder.envelope_grace)
            await seat.wait_exit(ladder.envelope_grace)
        stdout = await seat.collect(timeout=ladder.envelope_grace)
        reap = await localloop.reap_group(seat, grace=ladder.terminate_grace)
        if not reap.group_gone:
            reap = await self._reap_until_gone(seat)
        stdout = stdout or await seat.collect(timeout=ladder.terminate_grace)
        code = seat.proc.returncode
        cls = seatrun.classify_run(code if code is not None else -1, stdout, bead=seat.bead_id)
        result = localloop.CancelResult(
            bead_id=seat.bead_id,
            rung=rung,
            stdout=stdout,
            exit_code=code,
            classification=cls,
            reap=reap,
            signals=tuple(seat.signals),
        )
        localloop.journal_cancelled(seat, result)
        stop = {
            "signals": list(self.signals_received),
            "rung": rung,
            "steps": steps,
            "seat_signals": list(seat.signals),
            "group_gone": reap.group_gone,
        }
        self._note("seat_stopped", **stop, exit_code=code, outcome=str(cls.outcome))
        session = self.request.session_id
        if cls.seat_run is not None or cls.envelope is not None:
            document = json.loads(stdout.strip())
        else:
            document = _envelope(
                session,
                f"stopped by {self.signals_received[0]}: rung {rung}; the seat printed no "
                f"SeatRun or envelope (exit {code})",
            )
        return make_record(
            bead_id=seat.bead_id,
            session_id=session,
            document=document,
            ended=ENDED_STOPPED,
            actor=self.actor,
            exit_code=code,
            stop=stop,
            routing=seat.routing,
        )

    async def _reap_until_gone(self, seat: localloop.SeatProcess) -> localloop.ReapResult:
        """Never return while the seat's group is alive: group SIGKILL, poll, repeat."""
        reap = await localloop.reap_group(seat, grace=self.ladder.terminate_grace)
        while not reap.group_gone:
            self._note("seat_group_survived", pgid=seat.pgid)
            localloop.send_signal(seat.pgid, signal.SIGKILL, group=True)
            seat.signals.append("SIGKILL(group)")
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and (
                not seat.finished or localloop.group_alive(seat.pgid)
            ):
                await asyncio.sleep(0.05)
            gone = seat.finished and not localloop.group_alive(seat.pgid)
            reap = localloop.ReapResult(group_gone=gone, sent_sigkill=True, detail="repeated")
        return reap


async def _first_of(seat: localloop.SeatProcess, event: asyncio.Event, *, timeout) -> None:
    """Wait until the seat's direct child exits, *event* is set, or *timeout* passes."""
    deadline = None if timeout is None else time.monotonic() + max(timeout, 0.0)
    while not seat.finished and not event.is_set():
        if deadline is not None and time.monotonic() >= deadline:
            return
        await asyncio.sleep(0.02)


def _refusal_text(exc: Exception) -> str:
    code, detail = getattr(exc, "code", ""), getattr(exc, "detail", "")
    return f"{code}: {detail}" if code else str(exc)


def _start_token(pid: int) -> str:
    """Linux process-start token, so the watchdog never trusts a recycled manager pid."""
    try:
        with open(f"/proc/{pid}/stat") as stream:
            return stream.read().rsplit(")", 1)[-1].split()[19]
    except (OSError, IndexError):
        return ""


# ---- the reader a runtime's observe() uses -------------------------------------------------------


def observe_session(
    bead_id: str,
    session_id: str,
    *,
    state_dir: str | os.PathLike[str],
    publisher: Publisher | None = None,
    read_bead: Callable[[str, str], RoleOutcome | None] | None = None,
) -> RoleOutcome:
    """What a runtime's ``observe()`` answers for one managed session. A status read, never a
    wait, and never authoritative about the bead's lifecycle:

    1. the local record, when this host has one, classified exactly as ``LocalRuntime.observe``
       classifies the same stdout. It is published here only while this call holds the session
       lock, that is once no manager is running: a live manager may be writing the bead itself,
       and the outcome sink assumes one writer per session;
    2. else the bead's outcome record (*read_bead*), for a manager on another host;
    3. else ``running`` while a manager holds the session's lock, or before any manager started;
    4. else (a seat was started, nobody holds the lock, nothing was recorded) the manager died:
       a crash record is written and published, and ``failed`` is answered.

    It answers ``failed`` from local state only once it has established that no manager is
    running (it holds the lock). An error that keeps it from establishing that (the lock file
    cannot be opened, say) raises, so the caller's runtime-error budget applies and a live seat
    is never settled as failed.
    """
    return _observe_files(
        SessionFiles(state_dir, session_id), bead_id, session_id, publisher, read_bead
    )


def _observe_files(files, bead_id, session_id, publisher, read_bead) -> RoleOutcome:
    record = files.record()
    if record is not None:
        if not files.published() and files.dir.is_dir():
            try:
                fd = files.try_lock()
            except OSError:  # the answer is the record either way; the publish can wait
                fd = None
            if fd is not None:  # no manager is running: the late publish is this call's
                try:
                    publish_record(files, record, publisher)
                finally:
                    SessionFiles.unlock(fd)
        return record_outcome(record)
    if read_bead is not None:
        found = read_bead(bead_id, session_id)
        if found is not None:
            return found
    if not files.dir.is_dir():
        return RoleOutcome(status="running", summary="no seat manager has started yet")
    fd = files.try_lock()
    if fd is None:
        return RoleOutcome(status="running", summary="a seat manager holds the session")
    try:
        record = files.record()  # the manager may have finished between the two reads
        if record is None:
            if files.started() is None:
                return RoleOutcome(status="running", summary="no seat manager has started yet")
            record = crash_record(bead_id, session_id, detail="observed with the lock free")
            try:
                if not files.write_record(record):
                    record = files.record() or record
            except OSError:
                pass  # answer the crash anyway; the bead publish below is still tried
        publish_record(files, record, publisher)
    finally:
        SessionFiles.unlock(fd)
    return record_outcome(record)


def record_setup_failure(
    state_dir: str | os.PathLike[str],
    bead_id: str,
    session_id: str,
    reason: str,
    *,
    actor: str = "",
    publisher: Publisher | None = None,
    lock_wait: float = 3.0,
) -> bool:
    """Record a manager that failed before it could run (bad arguments, config that would not
    load) as a refused launch, so ``observe()`` does not answer ``running`` for ever.

    Only while holding the session lock, and only when the session has no record and no
    ``.started`` marker: a second manager that fails its setup can never write a result for a
    session another manager owns or already ran. ``True`` when it recorded."""
    files = SessionFiles(state_dir, session_id)
    deadline = time.monotonic() + max(lock_wait, 0.0)
    try:
        fd = files.try_lock()
        while fd is None and time.monotonic() < deadline:
            time.sleep(0.05)
            fd = files.try_lock()
    except OSError:
        return False
    if fd is None:
        return False
    try:
        if files.record() is not None or files.started() is not None:
            return False
        record = make_record(
            bead_id=bead_id,
            session_id=session_id,
            document=_envelope(session_id, f"launch refused: seat manager setup failed: {reason}"),
            ended=ENDED_REFUSED,
            actor=actor,
        )
        try:
            files.write_record(record)
        except OSError:
            return False
        publish_record(files, record, publisher)
        return True
    finally:
        SessionFiles.unlock(fd)
