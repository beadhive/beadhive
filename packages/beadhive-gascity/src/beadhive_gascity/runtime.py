"""`work.runtime: gascity`: `bh work loop` claims, Gas City hosts each seat in a tmux session.

The loop keeps everything it owns (claims, causes, gates, the outcome harvest). This runtime only
asks a Gas City city for one session per turn and reads the result back:

* ``schedule()`` writes the seat manager's argv and environment to the spool
  (:mod:`beadhive_gascity.spool`) and runs ``gc session new <template> --no-attach --alias
  <alias>``. The city's template runs :mod:`beadhive_gascity.session`, which execs the manager.
* ``observe()`` is :func:`beadhive.runtime.manager.observe`. While no result is recorded it also
  asks gc whether the session is still open, and fails the turn when it is gone.
* A turn whose seat manager never started (a broken provider command, a refusing session
  program, a gc that never ran the pane) ends after ``start_timeout`` seconds. Every such end
  first takes the session's start gate (:func:`beadhive_gascity.spool.take_gate`), the same
  gate the session program must take before it execs the manager: one of them wins, so the turn
  is reported over only when no manager runs for it and none can start later.
* On the first terminal answer it closes the gc session and retires the spool entry, so gc's
  relaunch of an exited session has nothing to run.
* ``cancel()`` closes the session (a hard stop: the manager runs its stop ladder and records a
  killed run) and reads the record back.
* Sessions outlive the loop (``adoptable``); ``close()`` stops nothing.

Supported session provider: tmux only (gc's default). See the package README.
"""

from __future__ import annotations

import os
import shutil
import time
import tomllib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from beadhive.runtime import RoleHandle, RoleOutcome, ScheduleRefused, manager, plugin_settings

from . import spool
from .gc import GcClient, GcError, Runner, subprocess_runner
from .settings import DEFAULTS, PLUGIN_ID

__all__ = ["CancelUnconfirmed", "GasCityRuntime", "make_runtime", "session_environment"]

#: Gate states that settle a turn whose seat manager never ran (and, the gate being taken, never
#: will).
_NEVER_STARTED = frozenset({spool.GATE_ENDED, spool.GATE_EXEC_FAILED})

NAME = "gascity"

#: Copied from the loop's environment into the seat manager's (plus ``pass_env``): what bh, bd,
#: git and the seat program read. Anything else must be named in ``plugins.gascity.pass_env``.
PASS_PREFIXES = ("BH_", "BEADS_", "BD_", "DOLT_", "GIT_", "LC_", "XDG_")
PASS_NAMES = frozenset(
    {"PATH", "HOME", "USER", "LOGNAME", "LANG", "TZ", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV"}
)

#: How long ``cancel()`` waits for the manager's record after ``gc session close``. On tmux, gc
#: kills the manager 4 s after its first stop signal, and the manager records before that.
CANCEL_WAIT_SECONDS = 10.0
_CANCEL_POLL = 0.25


def session_environment(source: dict[str, str], pass_env: list[str]) -> dict[str, str]:
    """The part of the loop's environment the seat manager is started with."""
    extra = set(pass_env)
    return {
        key: value
        for key, value in source.items()
        if key.startswith(PASS_PREFIXES) or key in PASS_NAMES or key in extra
    }


def _session_provider(city: Path) -> str:
    """The city's `[session] provider`, `tmux` when unset (gc's default)."""
    try:
        with (city / "city.toml").open("rb") as fh:
            doc = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return ""
    section = doc.get("session")
    provider = section.get("provider") if isinstance(section, dict) else None
    return str(provider) if provider else "tmux"


class CancelUnconfirmed(RuntimeError):
    """``cancel()`` could not confirm the seat stopped. The loop treats a raise as its ``error``
    rung: the turn stays in flight and the cancel is retried."""


class GasCityRuntime:
    """The `gascity` runtime. Build it with :func:`make_runtime` (the entry point)."""

    name = NAME
    adoptable = True

    def __init__(
        self,
        *,
        city_path: str,
        hive_dir: str | os.PathLike[str] | None = None,
        template: str = str(DEFAULTS["template"]),
        gc_binary: str = str(DEFAULTS["gc_binary"]),
        spool_dir: str | os.PathLike[str] | None = None,
        state_dir: str | os.PathLike[str] | None = None,
        hold_after_result: float | None = float(DEFAULTS["hold_after_result"]),  # type: ignore[arg-type]
        soft_linger: float | None = None,
        gc_timeout: float = float(DEFAULTS["gc_timeout"]),  # type: ignore[arg-type]
        start_timeout: float | None = float(DEFAULTS["start_timeout"]),  # type: ignore[arg-type]
        baml_required: bool = False,
        pass_env: list[str] | None = None,
        seat_command: str | None = None,
        environ: dict[str, str] | None = None,
        runner: Runner = subprocess_runner,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        observer: Callable[..., RoleOutcome] = manager.observe,
        manager_running: Callable[..., bool] = manager.manager_running,
        process_gone: Callable[[dict], bool] = spool.process_gone,
        manager_records: Callable[..., bool] = manager.manager_left_records,
    ):
        self.city = Path(city_path)
        self.hive_dir = Path(hive_dir) if hive_dir is not None else None
        self.template = template
        self.state_dir = Path(state_dir) if state_dir else manager.default_state_dir()
        self.spool_dir = Path(spool_dir) if spool_dir else spool.default_dir()
        self.hold_after_result = hold_after_result
        self.start_timeout = start_timeout
        self.soft_linger = soft_linger
        self.baml_required = baml_required
        self.pass_env = list(pass_env or [])
        self.seat_command = seat_command
        self._environ = environ
        self._gc = GcClient(
            binary=gc_binary, city=str(self.city), timeout=gc_timeout, runner=runner
        )
        self._clock = clock
        self._sleep = sleep
        self._observe = observer
        self._running = manager_running
        self._process_gone = process_gone
        self._records = manager_records
        #: Sessions already closed by this process (observe is called again until harvest).
        self._retired: set[str] = set()
        #: When this process first knew of each session (its start deadline counts from there).
        self._first_seen: dict[str, float] = {}

    # ---- helpers ---------------------------------------------------------------------------

    def _env(self) -> dict[str, str]:
        return session_environment(
            dict(self._environ if self._environ is not None else os.environ), self.pass_env
        )

    def _hive_dir_for(self, alias: str) -> str | None:
        if self.hive_dir is not None:
            return str(self.hive_dir)
        doc = spool.read(self.spool_dir, alias) or {}
        workspace = doc.get("workspace")
        return str(workspace) if workspace else None

    def _manager_answer(self, handle: RoleHandle, alias: str) -> RoleOutcome:
        return self._observe(handle, state_dir=self.state_dir, hive_dir=self._hive_dir_for(alias))

    def _tombstone(self, alias: str) -> None:
        try:
            spool.retire(self.spool_dir, alias)
        except OSError:
            pass  # best effort: a relaunch also finds the manager's own record and runs nothing

    def _close_session(self, alias: str) -> None:
        """Close the gc session for *alias* if gc lists one open. Raises :class:`GcError` when
        gc cannot list or close it: the caller decides whether an unconfirmed close matters."""
        if self._gc.live_sessions(alias):
            self._gc.close_session(alias)
        self._retired.add(alias)

    def _manager_running(self, handle: RoleHandle) -> bool:
        return self._running(handle.session_id, state_dir=self.state_dir)

    def _retire(self, alias: str) -> None:
        """After a recorded result: leave a tombstone and close the gc session. Best effort,
        and retried on the next call when gc failed; if no call comes, the session ends when
        the manager's hold expires and gc's relaunch finds the tombstone and closes itself."""
        if alias in self._retired:
            return
        self._tombstone(alias)
        try:
            self._close_session(alias)
        except GcError:
            pass

    def _end_unstarted(self, alias: str, summary: str, detail: str) -> RoleOutcome | None:
        """End a turn whose seat manager never started, if that is still true: take the start
        gate as ``ended``. ``None`` when that is not certain (a session program took the gate
        first, or the gate cannot be written): the turn stays in flight.

        Winning the gate is the whole argument. The session program execs the manager only after
        it took the gate itself, so with the gate ours no manager has started and none can: a
        late session (gc slow, gc back from an outage, a relaunch) loses and runs nothing."""
        try:
            won, gate = spool.take_gate(
                self.spool_dir, alias, state=spool.GATE_ENDED, reason=detail
            )
        except (OSError, ValueError):
            return None
        if not won:
            if gate.get("state") not in _NEVER_STARTED:
                return None
            self._retire(alias)
            return self._never_started(alias, gate)
        # The gate already settles it; the tombstone and the close only tidy up (best effort:
        # a session that stays open runs nothing and closes itself when it starts).
        self._tombstone(alias)
        try:
            self._close_session(alias)
        except GcError:
            self._retired.add(alias)
        return RoleOutcome(status="failed", summary=summary, detail=detail)

    def _manager_left_files(self, handle: RoleHandle) -> bool:
        """Did a seat manager for this session record anything (a result, or that it spawned a
        seat)? Then the manager's own records decide, never the gate's pid."""
        try:
            return self._records(handle.session_id, state_dir=self.state_dir)
        except OSError:
            return True  # cannot tell: leave it to the manager's records, never to the pid

    def _started_turn_gone(self, handle: RoleHandle, alias: str, gate: dict) -> RoleOutcome | None:
        """End a turn whose session program took the gate (``started``) but whose manager left
        no lock held, no record and no started marker, once the gate's process is certainly gone.
        ``None`` (the turn stays in flight) whenever that is not certain.

        The argument: the gate's pid is the session program's, and ``exec`` keeps it as the
        manager's. That process gone, and no started marker (written before any seat is
        spawned), no seat was ever started; the gate being taken, no relaunch can start one."""
        if gate.get("state") != spool.GATE_STARTED or self._manager_left_files(handle):
            return None
        if not self._process_gone(gate):
            return None
        # The process is gone, so nothing below can change any more: read the records again.
        seen = self._manager_answer(handle, alias)
        if seen.status != "running":
            self._retire(alias)
            return seen
        if self._manager_running(handle) or self._manager_left_files(handle):
            return None
        self._tombstone(alias)
        try:
            self._close_session(alias)
        except GcError:
            self._retired.add(alias)
        detail = (
            f"gascity: the seat manager process for gc session {alias} (pid {gate.get('pid')}) "
            "exited before it started a seat"
        )
        return RoleOutcome(status="failed", summary=detail, detail=detail)

    def _never_started(self, alias: str, gate: dict) -> RoleOutcome:
        reason = str(gate.get("reason") or f"no seat manager started for gc session {alias}")
        if not reason.startswith("gascity:"):
            reason = f"gascity: {reason}"
        return RoleOutcome(status="failed", summary=reason, detail=reason)

    def _no_start_detail(self, alias: str) -> str:
        """Why a session's manager may not have started, for the cause a tester reads."""
        notes = []
        try:
            spool.check_dir(self.spool_dir)
        except spool.InsecureSpool as exc:
            notes.append(str(exc))
        try:
            states = sorted({str(row.get("state") or "?") for row in self._gc.live_sessions(alias)})
            notes.append(f"gc lists it as {', '.join(states)}" if states else "gc does not list it")
        except GcError as exc:
            notes.append(f"gc could not list sessions: {exc}")
        return (
            f"gascity: no seat manager started for gc session {alias} within "
            f"{self.start_timeout:g}s (plugins.gascity.start_timeout); {'; '.join(notes)}. "
            f"{self._provider_hint()}"
        )

    def _provider_hint(self) -> str:
        return (
            f"Check the city's [providers.{self.template}] command (its interpreter, and --spool "
            f"{self.spool_dir}) and the session's pane output (gc session peek)"
        )

    def _start_deadline(self, alias: str) -> RoleOutcome | None:
        """The failed outcome once *alias* is past its start deadline and the gate is ours."""
        if not self.start_timeout or self.start_timeout <= 0:
            return None
        first = self._first_seen.setdefault(alias, self._clock())
        if self._clock() - first < self.start_timeout:
            return None
        detail = self._no_start_detail(alias)
        return self._end_unstarted(alias, summary=detail, detail=detail)

    # ---- the Runtime protocol --------------------------------------------------------------

    def schedule(
        self,
        bead_id,
        role,
        *,
        workspace,
        instructions,
        session_id,
        model=None,
        decision=None,
    ) -> RoleHandle:
        alias = spool.alias_for(session_id)
        argv = manager.command(
            bead_id,
            role,
            workspace=workspace,
            instructions=instructions,
            session_id=session_id,
            model=model,
            decision=decision,
            seat_command=self.seat_command,
            baml_required=self.baml_required,
            hive_dir=self.hive_dir,
            state_dir=self.state_dir,
            soft_linger=self.soft_linger,
            hold_after_result=self.hold_after_result,
        )
        try:
            spool.write(
                self.spool_dir,
                session_id=session_id,
                bead_id=bead_id,
                argv=argv,
                env=self._env(),
                workspace=str(workspace),
            )
        except FileExistsError:
            # This session id was scheduled before (a restart of the same session): one session
            # per id, so start nothing. observe() answers from that session's record.
            return RoleHandle(bead_id=bead_id, session_id=session_id)
        except OSError as exc:
            raise ScheduleRefused(
                f"could not write the session inputs: {type(exc).__name__}",
                status="failed",
                reason=f"gascity: session inputs not written ({type(exc).__name__})",
            ) from exc
        handle = RoleHandle(bead_id=bead_id, session_id=session_id)
        try:
            self._gc.new_session(self.template, alias)
        except GcError as exc:
            # Nothing started, or gc could not say. Refuse only with the start gate ours, so a
            # late session gc did create runs nothing; else the turn runs and observe() reads it.
            ended = self._end_unstarted(alias, summary=f"gascity: {exc}", detail=f"gascity: {exc}")
            if ended is None:
                self._first_seen.setdefault(alias, self._clock())
                return handle
            raise ScheduleRefused(str(exc), status="failed", reason=f"gascity: {exc}") from exc
        self._first_seen.setdefault(alias, self._clock())
        return handle

    def observe(self, handle: RoleHandle) -> RoleOutcome:
        alias = spool.alias_for(handle.session_id)
        seen = self._manager_answer(handle, alias)
        if seen.status != "running":
            self._retire(alias)
            return seen
        if self._manager_running(handle):
            # A live manager is the seat's own proof of life; gc is not asked.
            return seen
        try:
            gate = spool.read_gate(self.spool_dir, alias)
        except (OSError, ValueError) as exc:
            return replace(seen, summary=f"{seen.summary}; start gate unreadable: {exc}")
        if gate is not None and gate.get("state") in _NEVER_STARTED:
            self._retire(alias)
            return self._never_started(alias, gate)
        if gate is not None:
            # A session program took the gate: only its process being gone ends the turn. gc's
            # listing is not asked; a pane gc no longer lists may still be running it.
            return self._started_turn_gone(handle, alias, gate) or seen
        ended = self._start_deadline(alias)
        if ended is not None:
            return ended
        if alias in self._retired:
            return seen
        # No manager holds the session: it has not started yet, or gc never ran it. Only an
        # answer from gc that the session is gone ends the turn. A gc that cannot answer is
        # not evidence (it must never turn into a released claim while a seat may run).
        try:
            live = self._gc.live_sessions(alias)
        except GcError as exc:
            return replace(seen, summary=f"{seen.summary}; gc could not list sessions: {exc}")
        if live:
            return seen
        # Read once more: a manager may have started and recorded since the first read.
        seen = self._manager_answer(handle, alias)
        if seen.status != "running" or self._manager_running(handle):
            if seen.status != "running":
                self._retire(alias)
            return seen
        # Nobody took the gate: the session program refused or never ran. End only with the gate
        # ours; a session program that takes it first makes this turn running again.
        summary = f"gascity: gc session {alias} is gone and no seat manager ran for it"
        ended = self._end_unstarted(
            alias,
            summary=summary,
            detail=f"{summary}: the session program refused or could not run. "
            f"{self._provider_hint()}",
        )
        return ended if ended is not None else seen

    def on_gate_resolved(self, resolution) -> None:
        """Nothing to do: a session ends with its turn, and re-dispatch is the loop's."""

    # ---- optional capabilities -------------------------------------------------------------

    def cancel(self, handle: RoleHandle) -> RoleOutcome | None:
        """Close the session and return the manager's record of the stop.

        Only a recorded result confirms the stop (the manager records once the seat's process
        group is gone), or, when no manager ever ran, the start gate taken as ``ended`` (no gc
        needed: no manager can start after that), or, for a session program that took the gate
        and left no manager records, its process certainly gone.
        Anything less raises :class:`CancelUnconfirmed`, so the loop takes its ``error`` rung and
        keeps the turn in flight instead of releasing a claim the seat may still be using. Each
        call tries the close again; a failed close is never remembered as done."""
        alias = spool.alias_for(handle.session_id)
        if spool.read(self.spool_dir, alias) is None:
            return None
        seen = self._manager_answer(handle, alias)
        if seen.status != "running":
            self._retire(alias)
            return replace(seen, cancel_rung=seen.cancel_rung or "exited")
        if not self._manager_running(handle):
            detail = f"gascity: cancelled gc session {alias} before a seat manager started"
            ended = self._end_unstarted(alias, summary=detail, detail=detail)
            if ended is not None:
                return replace(ended, cancel_rung="signal")
        # Tombstone first: should the close not reach gc, a relaunch still has nothing to run.
        self._tombstone(alias)
        try:
            self._close_session(alias)
        except GcError as exc:
            raise CancelUnconfirmed(f"gascity: could not close gc session {alias}: {exc}") from exc
        deadline = self._clock() + CANCEL_WAIT_SECONDS
        while True:
            seen = self._manager_answer(handle, alias)
            if seen.status != "running":
                return replace(seen, cancel_rung=seen.cancel_rung or "signal")
            if self._clock() >= deadline:
                break
            self._sleep(_CANCEL_POLL)
        if not self._manager_running(handle):
            try:
                gate = spool.read_gate(self.spool_dir, alias)
            except (OSError, ValueError):
                gate = None
            ended = self._started_turn_gone(handle, alias, gate) if gate else None
            if ended is not None:
                return replace(ended, cancel_rung=ended.cancel_rung or "signal")
        raise CancelUnconfirmed(
            f"gascity: closed gc session {alias}, but no stop is recorded yet "
            f"after {CANCEL_WAIT_SECONDS:g}s"
        )

    def close(self) -> None:
        """Releases nothing and stops nothing: sessions stay up for the next loop to adopt."""

    def check_launch(self, role: str) -> str | None:
        if not (self.city / "city.toml").is_file():
            return "gascity: plugins.gascity.city_path is not a Gas City city (no city.toml)"
        provider = _session_provider(self.city)
        if provider != "tmux":
            return (
                f"gascity: the city's session provider is {provider or 'unreadable'!s}; "
                "only tmux is supported ([session] provider in city.toml)"
            )
        if not (self.city / "agents" / self.template).is_dir():
            return (
                f"gascity: the city has no agent template {self.template!r} "
                "(plugins.gascity.template; run python -m beadhive_gascity city-config)"
            )
        try:
            spool.check_dir(self.spool_dir)
        except spool.InsecureSpool as exc:
            return f"gascity: {exc} (plugins.gascity.spool_dir); make it 0700 and your own"
        try:
            spool.check_links(self.spool_dir)
        except OSError as exc:
            return (
                f"gascity: the spool directory {self.spool_dir} cannot hold the start gate: its "
                f"filesystem refused a hard link ({type(exc).__name__}: {exc.strerror or exc}); "
                "set plugins.gascity.spool_dir on a local filesystem"
            )
        env = self._env()
        if shutil.which(self._gc.binary, path=env.get("PATH")) is None:
            return f"gascity: {self._gc.binary!r} is not on PATH (plugins.gascity.gc_binary)"
        return manager.check_launch(
            role,
            hive_dir=self.hive_dir if self.hive_dir is not None else Path.cwd(),
            seat_command=self.seat_command,
            env=env,
        )


def make_runtime(cfg, entry) -> GasCityRuntime:
    """The `beadhive.runtimes` entry point: a `(cfg, entry)` factory bh registers as `gascity`."""
    settings = plugin_settings(cfg, entry, PLUGIN_ID)
    city = settings.get("city_path")
    if not city:
        raise ValueError("plugins.gascity.city_path is not set")
    return GasCityRuntime(
        city_path=str(city),
        hive_dir=manager.hive_dir(entry) if entry else None,
        template=str(settings.get("template", DEFAULTS["template"])),
        gc_binary=str(settings.get("gc_binary", DEFAULTS["gc_binary"])),
        spool_dir=settings.get("spool_dir"),
        state_dir=settings.get("state_dir"),
        hold_after_result=float(settings.get("hold_after_result", DEFAULTS["hold_after_result"])),
        soft_linger=(
            float(settings["soft_linger"]) if settings.get("soft_linger") is not None else None
        ),
        gc_timeout=float(settings.get("gc_timeout", DEFAULTS["gc_timeout"])),
        start_timeout=float(settings.get("start_timeout", DEFAULTS["start_timeout"])),
        baml_required=bool(settings.get("baml_required", DEFAULTS["baml_required"])),
        pass_env=list(settings.get("pass_env") or []),
    )
