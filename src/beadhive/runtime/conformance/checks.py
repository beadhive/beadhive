"""The conformance checks: one function per ADR invariant, each raising
:class:`ConformanceFailure` that names the invariant and its fix class.

Every check takes a :class:`RuntimeEnv`, builds its own runtime from the caller's factory and
uses a fresh bead and a fresh session id per attempt (session ids are write-once).

The stand-in seat only prints, like a real one (:mod:`.seat`), so every terminal answer a check
accepts is one the runtime got there itself. Before relying on that, the kit runs the hive's seat
command directly and raises :class:`HiveContractError` if the seat records anything or ends a
scripted turn some other way (a custom :class:`~.hive.DisposableHive` brings its own). Such a
failure is the hive's (:data:`HIVE_SIDE`) and invalidates the run.
"""

from __future__ import annotations

import shlex
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from ... import seatrun
from ...gate_resolution import GateResolution
from .. import RoleHandle, RoleOutcome, Runtime
from .hive import OUTCOME_PREFIX, DisposableHive
from .seat import (
    TURN_BLOCKED,
    TURN_DONE,
    TURN_EXIT_NONZERO,
    TURN_EXIT_SILENT,
    TURN_FLAG,
    TURN_SIGNAL,
    TURNS,
)
from .state import BeadState

GC_FIXABLE = "gc-fixable"
STRUCTURAL = "structural"
#: A loop-probe failure in BeadHive's own loop (claim, decide, heartbeat, reclaim, harvest
#: bookkeeping) rather than in the runtime: never the runtime author's to fix (bh-lxv3v).
BH_SIDE = "bh-side"
#: The DisposableHive broke its seat contract (:class:`HiveContractError`). Not a judgement of
#: anything but the hive: the whole run is invalid and says nothing about the runtime.
HIVE_SIDE = "hive-side"

TERMINAL = frozenset({"done", "blocked", "handoff", "failed"})
ROLE = "developer"

#: A hang guard for the kit's own run of the hive's seat, above the stand-in's 120s turn gate.
_SEAT_PROBE_TIMEOUT = 150.0

#: What a ``running``-for-ever failure after a normal turn most likely means.
SEAT_ONLY_PRINTS = (
    "The stand-in seat, like a real one, only prints its SeatRun on stdout and records nothing: "
    "the runtime must capture that stdout and answer from it, or record it through the outcome "
    "sink (env.hive.record_outcome in the kit) and read the record back"
)


@dataclass(frozen=True)
class Invariant:
    """One rule of gas-city-runtime-seam-adr.md that a runtime must keep."""

    id: str
    adr: str
    rule: str
    # GC_FIXABLE: fix the runtime and re-run; STRUCTURAL: Mode 2 (ADR Decision 6); BH_SIDE: a
    # fault in BeadHive's loop, found by the loop probe, that the runtime cannot fix.
    fix_class: str


INVARIANTS: dict[str, Invariant] = {
    inv.id: inv
    for inv in (
        Invariant(
            "handle-shape",
            "Decision 4: shape of schedule()",
            "schedule() returns a RoleHandle for the bead it was given",
            GC_FIXABLE,
        ),
        Invariant(
            "observe-transitions",
            "Decision 2 and 4: observe() transitions",
            "observe() answers running while the session is live, then a terminal outcome "
            "(done, blocked, handoff or failed), and never a bare exit 0 as success",
            GC_FIXABLE,
        ),
        Invariant(
            "crashed-seat",
            "Decision 2 and 4: observe() transitions",
            "a seat that exits non-zero or dies on a signal without printing a SeatRun is "
            "observed as a terminal outcome other than done: never done, never running for ever",
            GC_FIXABLE,
        ),
        Invariant(
            "stale-session-rejected",
            "Decision 2: a stale session cannot answer for a new one",
            "a record for another session_id never answers observe() for this one "
            "(the outcome sink is GC-fixable per ADR Decision 6)",
            GC_FIXABLE,
        ),
        Invariant(
            "gate-idempotent",
            "Decision 3: at-least-once delivery",
            "on_gate_resolved is idempotent, and never re-dispatches (re-dispatch is BH-owned)",
            GC_FIXABLE,
        ),
        Invariant(
            "same-session-id",
            "Decision 4: restart keeps the session_id",
            "a session restarted by the runtime answers observe() for the SAME session_id",
            STRUCTURAL,
        ),
        Invariant(
            "no-lifecycle-writes",
            "Decision 4: process liveness only",
            "the runtime never claims, assigns, changes status, writes a label, writes metadata "
            "other than the outcome sink's, or resolves a gate",
            STRUCTURAL,
        ),
        # The loop probe's own invariants (bh-lxv3v): see :mod:`.loop`.
        Invariant(
            "loop-session-started",
            "Decision 4: shape of schedule(), driven by the loop",
            "the loop's one schedule() for a bead starts exactly one seat session, under the "
            "session_id the loop passed",
            GC_FIXABLE,
        ),
        Invariant(
            "bh-loop",
            "Decision 4: BH owns lifecycle",
            "BeadHive's loop claims, schedules, heartbeats, harvests and cleans up its own "
            "bookkeeping for a turn the runtime ran correctly",
            BH_SIDE,
        ),
    )
}

_FIX_CLASS_VERDICTS = {
    GC_FIXABLE: "GC-fixable: fix the runtime and re-run the kit",
    STRUCTURAL: "structural: Mode 2 (delegated molecule) per ADR Decision 6",
    BH_SIDE: "BH-side: a fault in BeadHive's loop, not the runtime's to fix; report it to beadhive",
}


class ConformanceFailure(AssertionError):
    """A violated invariant. The message names it, its ADR location and fix class."""

    def __init__(self, invariant_id: str, detail: str):
        self.invariant = INVARIANTS[invariant_id]
        self.detail = detail
        inv = self.invariant
        verdict = _FIX_CLASS_VERDICTS[inv.fix_class]
        super().__init__(
            f"[{inv.id}] violates {inv.adr}. Rule: {inv.rule}. {verdict}. Detail: {detail}"
        )


class HiveContractError(RuntimeError):
    """The hive's own seat command broke the contract of
    :meth:`~.hive.DisposableHive.seat_command`. The hive's fault, not the runtime's, so it has
    no ADR invariant: the whole run is invalid, and no other result from it, pass or fail, says
    anything about the runtime. :func:`~.runner.run_conformance` reports it alone, classed
    :data:`HIVE_SIDE`."""


@dataclass(frozen=True)
class RuntimeEnv:
    """What a runtime factory is given: the disposable hive, the seat command to launch for
    ``schedule()`` (a ``work.dispatch.seat_command`` template for a stand-in seat that prints
    its SeatRun and records nothing) and a workspace plus instructions file to pass to it.

    Some checks call the factory with their own env, whose ``seat_command`` scripts how the turn
    ends, so a factory must launch the command of the env it is given."""

    hive: DisposableHive
    seat_command: str
    workspace: Path
    instructions: Path
    timeout: float = 60.0
    #: Injectable time source and sleeper for the kit's polling loops (tests pass fakes).
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    #: Every turn of the hive's seat has already been verified (:func:`verify_hive_seat`), so
    #: the checks do not run it again. Otherwise each check verifies the turns it relies on.
    seat_verified: bool = False

    @property
    def hive_kind(self) -> str:
        """``"bd"`` (a real beads store), ``"file"`` (JSON stand-in) or ``"custom"``."""
        return getattr(self.hive, "kind", "custom")


RuntimeFactory = Callable[[RuntimeEnv], Runtime]


def new_session_id() -> str:
    return f"conformance-{uuid.uuid4().hex[:12]}"


def _close(runtime: object) -> None:
    close = getattr(runtime, "close", None)
    if callable(close):
        close()


def _schedule(runtime: Runtime, env: RuntimeEnv, bead: str, session_id: str) -> RoleHandle:
    return runtime.schedule(
        bead,
        ROLE,
        workspace=str(env.workspace),
        instructions=str(env.instructions),
        session_id=session_id,
    )


def _await_terminal(
    runtime: Runtime,
    handle: RoleHandle,
    env: RuntimeEnv,
    *,
    invariant: str = "observe-transitions",
    why: str = SEAT_ONLY_PRINTS,
) -> RoleOutcome:
    deadline = env.clock() + env.timeout
    while True:
        seen = runtime.observe(handle)
        if seen.status != "running":
            return seen
        if env.clock() > deadline:
            raise ConformanceFailure(
                invariant,
                f"observe() still answered running {env.timeout:.0f}s after the turn was "
                f"released. {why}",
            )
        env.sleep(0.05)


def _expect_running(runtime: Runtime, handle: RoleHandle) -> None:
    first = runtime.observe(handle)
    if not isinstance(first, RoleOutcome) or first.status != "running":
        raise ConformanceFailure(
            "observe-transitions",
            f"observe() before the turn finished answered {first!r}, expected status running",
        )


# ---- the hive's seat, held to its contract ----------------------------------------------------


def _seat_command_for(env: RuntimeEnv, turn: str) -> str:
    return env.seat_command if turn == TURN_DONE else f"{env.seat_command} {TURN_FLAG} {turn}"


def _ended_as_scripted(turn: str, session_id: str, code: int, stdout: str) -> bool:
    if turn in (TURN_DONE, TURN_BLOCKED):
        try:
            printed = seatrun.parse_seat_run(stdout)
        except seatrun.SeatRunParseError:
            return False
        return code == 0 and printed.outcome.status == turn and printed.session_id == session_id
    if stdout.strip():
        return False
    if turn == TURN_EXIT_SILENT:
        return code == 0
    if turn == TURN_SIGNAL:
        return code < 0 or code > 128  # a wrapper shell reports a signal as 128+N
    return code > 0


_HIVE_BLAME = (
    "This is the DisposableHive's seat_command, not the runtime, so the whole run is invalid"
)


def verify_hive_seat(env: RuntimeEnv) -> None:
    """Run every turn of the hive's seat with no runtime involved, or raise
    :class:`HiveContractError`. The runner does this before it runs any check or builds any
    runtime, so nothing it then reports rests on a broken hive."""
    for turn in TURNS:
        _verify_hive_seat(env, turn)


def _verify_hive_seat(env: RuntimeEnv, turn: str) -> None:
    """One *turn* of the hive's seat: it must record nothing and end as scripted, or a check
    built on it proves nothing about the runtime. No runtime code runs here, so whatever else
    goes wrong (a seat that cannot launch, a hive method that raises) is the hive's too."""
    if env.seat_verified:
        return
    try:
        _probe_hive_seat(env, turn)
    except HiveContractError:
        raise
    except Exception as exc:
        raise HiveContractError(
            f"{_HIVE_BLAME}: running its {turn!r} turn raised {type(exc).__name__}: {exc}"
        ) from exc


def _probe_hive_seat(env: RuntimeEnv, turn: str) -> None:
    bead, session_id = env.hive.create_bead(), new_session_id()
    before = env.hive.snapshot(bead)
    command = _seat_command_for(env, turn)
    argv = [
        *shlex.split(command.format(role=ROLE)),
        "--workspace",
        str(env.workspace),
        "--bead",
        bead,
        "--instructions",
        str(env.instructions),
        "--session_id",
        session_id,
    ]
    with subprocess.Popen(
        argv,
        cwd=str(env.workspace),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as seat:
        try:
            env.hive.release_turn(bead, session_id)
            stdout, stderr = seat.communicate(timeout=_SEAT_PROBE_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            raise HiveContractError(
                f"{_HIVE_BLAME}: the {turn!r} turn never ended after release_turn()"
            ) from exc
        finally:
            if seat.poll() is None:
                seat.kill()
    changes = _lifecycle_diff(before, env.hive.snapshot(bead), set())
    if changes:
        raise HiveContractError(
            f"{_HIVE_BLAME}: the seat must only print, like a real one, but its {turn!r} "
            f"turn wrote to the bead ({'; '.join(changes)}). A seat that records for the "
            "runtime lets a runtime that never records a result pass"
        )
    if not _ended_as_scripted(turn, session_id, seat.returncode, stdout):
        raise HiveContractError(
            f"{_HIVE_BLAME}: it must honor {TURN_FLAG} (see DisposableHive.seat_command), but the "
            f"{turn!r} turn exited {seat.returncode} with stdout {stdout[:200]!r} and stderr "
            f"{stderr[-500:]!r}"
        )


def _check_handle(handle: object, bead: str, session_id: str) -> None:
    if not isinstance(handle, RoleHandle):
        raise ConformanceFailure(
            "handle-shape", f"schedule() returned {type(handle).__name__}, not a RoleHandle"
        )
    if handle.bead_id != bead:
        raise ConformanceFailure(
            "handle-shape", f"handle.bead_id is {handle.bead_id!r}, expected {bead!r}"
        )
    if handle.session_id != session_id:
        raise ConformanceFailure(
            "same-session-id",
            f"schedule() was given session_id {session_id!r} but the handle carries "
            f"{handle.session_id!r}",
        )


def _lifecycle_diff(
    before: BeadState,
    after: BeadState,
    sessions: set[str],
    *,
    loop_keys: frozenset[str] = frozenset(),
) -> list[str]:
    """What changed on the bead other than the outcome sink's own key for a known session.

    *loop_keys* are metadata keys BH's loop writes itself (the loop probe passes
    ``bh.runtime.handle`` for an adoptable runtime): their changes are the loop's, so they are
    never attributed to the runtime."""
    allowed = {OUTCOME_PREFIX + s for s in sessions} | set(loop_keys)
    changes: list[str] = []
    for name in ("status", "assignee"):
        if getattr(before, name) != getattr(after, name):
            changes.append(f"{name} {getattr(before, name)!r} -> {getattr(after, name)!r}")
    if before.gates != after.gates:
        changes.append(f"gates {before.gates} -> {after.gates}")
    if before.labels != after.labels:
        added, removed = sorted(after.labels - before.labels), sorted(before.labels - after.labels)
        changes.append(f"labels added {added} removed {removed}")
    for key in sorted(set(before.metadata) | set(after.metadata)):
        if key in allowed:
            continue
        if before.metadata.get(key) != after.metadata.get(key):
            changes.append(f"metadata key {key!r} changed")
    return changes


def _assert_no_lifecycle_writes(
    env: RuntimeEnv, bead: str, before: BeadState, sessions: set[str]
) -> None:
    changes = _lifecycle_diff(before, env.hive.snapshot(bead), sessions)
    if changes:
        raise ConformanceFailure("no-lifecycle-writes", "; ".join(changes))


def _full_turn(runtime: Runtime, env: RuntimeEnv, bead: str, session_id: str) -> RoleOutcome:
    handle = _schedule(runtime, env, bead, session_id)
    _check_handle(handle, bead, session_id)
    _expect_running(runtime, handle)
    env.hive.release_turn(bead, session_id)
    final = _await_terminal(runtime, handle, env)
    if final.status not in TERMINAL:
        raise ConformanceFailure(
            "observe-transitions",
            f"terminal status {final.status!r} is not one of {sorted(TERMINAL)}",
        )
    if final.status != "done":
        raise ConformanceFailure(
            "observe-transitions",
            f"the stand-in seat reported done but observe() answered {final.status!r} "
            f"({final.summary!r})",
        )
    return final


# ---- the checks ------------------------------------------------------------------------------


def check_schedule_handle_shape(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    runtime = factory(env)
    try:
        if not isinstance(runtime, Runtime):
            raise ConformanceFailure(
                "handle-shape", "the factory did not return an object implementing Runtime"
            )
        if not getattr(runtime, "name", ""):
            raise ConformanceFailure("handle-shape", "the runtime has no name")
        bead, session_id = env.hive.create_bead(), new_session_id()
        handle = _schedule(runtime, env, bead, session_id)
        _check_handle(handle, bead, session_id)
        env.hive.release_turn(bead, session_id)
        _await_terminal(runtime, handle, env)
    finally:
        _close(runtime)


def check_observe_running_to_terminal(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    _verify_hive_seat(env, TURN_DONE)
    runtime = factory(env)
    try:
        bead, session_id = env.hive.create_bead(), new_session_id()
        final = _full_turn(runtime, env, bead, session_id)
        again = runtime.observe(RoleHandle(bead_id=bead, session_id=session_id))
        if again.status != final.status:
            raise ConformanceFailure(
                "observe-transitions",
                f"a second observe() of a finished session changed answer: "
                f"{final.status!r} then {again.status!r}",
            )
    finally:
        _close(runtime)


def check_stale_session_rejected(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    """Runtime-only: a finished attempt on a bead must not answer for the next attempt's
    (fresh) session. BH's own sink reader is tested in BH's tests, not here."""
    old, new = new_session_id(), new_session_id()
    runtime = factory(env)
    try:
        bead = env.hive.create_bead()
        _full_turn(runtime, env, bead, old)
        # Attempt two on the same bead, with a fresh session, held open.
        handle = _schedule(runtime, env, bead, new)
        _check_handle(handle, bead, new)
        seen = runtime.observe(handle)
        if seen.status != "running":
            raise ConformanceFailure(
                "stale-session-rejected",
                f"a fresh session {new!r} on a bead whose earlier session {old!r} finished "
                f"answered {seen.status!r} instead of running",
            )
        env.hive.release_turn(bead, new)
        _await_terminal(runtime, handle, env)
    finally:
        _close(runtime)


def check_gate_resolution_idempotent(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    runtime = factory(env)
    try:
        bead, session_id = env.hive.create_bead(), new_session_id()
        _full_turn(runtime, env, bead, session_id)
        before = env.hive.snapshot(bead)
        starts = list(env.hive.seat_starts(bead))
        resolutions = (
            GateResolution(gate_id="gate-1", bead_id=bead, verdict="approved"),
            GateResolution(
                gate_id="gate-2", bead_id=bead, verdict="changes_requested", feedback_ref="gate-2"
            ),
        )
        for resolution in resolutions:
            for _ in range(2):  # delivery is at-least-once
                try:
                    runtime.on_gate_resolved(resolution)
                except Exception as exc:
                    raise ConformanceFailure(
                        "gate-idempotent",
                        f"on_gate_resolved({resolution.verdict}) raised {exc!r} on delivery",
                    ) from exc
        _assert_no_lifecycle_writes(env, bead, before, {session_id})
        if env.hive.seat_starts(bead) != starts:
            raise ConformanceFailure(
                "gate-idempotent",
                f"on_gate_resolved started a seat: starts {starts} -> {env.hive.seat_starts(bead)}",
            )
    finally:
        _close(runtime)


def check_restarted_session_keeps_session_id(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    """The runtime restarts a session for the SAME session_id (what Gas City does to a crashed
    session): the new handle and the observed outcome are still that session's."""
    runtime = factory(env)
    try:
        bead, session_id = env.hive.create_bead(), new_session_id()
        _full_turn(runtime, env, bead, session_id)
        handle = _schedule(runtime, env, bead, session_id)
        _check_handle(handle, bead, session_id)
        again = _await_terminal(runtime, handle, env)
        if again.status not in TERMINAL:
            raise ConformanceFailure(
                "same-session-id",
                f"the restarted session {session_id!r} answered {again.status!r}",
            )
        if not set(env.hive.seat_starts(bead)) <= {session_id}:
            raise ConformanceFailure(
                "same-session-id",
                f"seat sessions started for the bead were {env.hive.seat_starts(bead)}, "
                f"expected only {session_id!r}",
            )
    finally:
        _close(runtime)


def check_no_lifecycle_writes(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    runtime = factory(env)
    try:
        bead, session_id = env.hive.create_bead(), new_session_id()
        before = env.hive.snapshot(bead)
        _full_turn(runtime, env, bead, session_id)
        _assert_no_lifecycle_writes(env, bead, before, {session_id})
    finally:
        _close(runtime)


def _check_scripted_turn(
    env: RuntimeEnv,
    factory: RuntimeFactory,
    *,
    turn: str,
    seat_did: str,
    invariant: str,
    expected: frozenset[str],
) -> None:
    """One turn that ends as *turn* scripts it: running while held, then a stable answer in
    *expected*, with nothing but the outcome record written to the bead once it is released."""
    _verify_hive_seat(env, turn)
    turn_env = replace(env, seat_command=_seat_command_for(env, turn))
    runtime = factory(turn_env)
    try:
        bead, session_id = env.hive.create_bead(), new_session_id()
        handle = _schedule(runtime, turn_env, bead, session_id)
        _check_handle(handle, bead, session_id)
        _expect_running(runtime, handle)
        # Taken while the turn is held, so only what the END of the turn provokes is diffed
        # here; a write made by schedule() is no_lifecycle_writes' to report.
        held = env.hive.snapshot(bead)
        env.hive.release_turn(bead, session_id)
        final = _await_terminal(
            runtime,
            handle,
            turn_env,
            invariant=invariant,
            why=f"The stand-in seat {seat_did}: observe() must turn that ended session into a "
            f"terminal answer. {SEAT_ONLY_PRINTS} (empty stdout stored through the sink reads "
            "back as failed)",
        )
        if final.status not in expected:
            raise ConformanceFailure(
                invariant,
                f"the stand-in seat {seat_did} but observe() answered {final.status!r} "
                f"({final.summary!r}), expected {' or '.join(sorted(expected))}. The answer must "
                "come from what the seat printed, not from its exit status or the fact that it "
                f"ended (this check's env.seat_command ends with '{TURN_FLAG} {turn}', so the "
                "factory must launch the command of the env it is given)",
            )
        again = runtime.observe(handle)
        if again.status != final.status:
            raise ConformanceFailure(
                invariant,
                f"the stand-in seat {seat_did}; a second observe() changed answer: "
                f"{final.status!r} then {again.status!r}",
            )
        _assert_no_lifecycle_writes(env, bead, held, {session_id})
    finally:
        _close(runtime)


def check_verdict_comes_from_the_seat(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    """Exit status says nothing: a seat that prints blocked and exits 0 is observed blocked, and
    one that exits 0 having printed nothing is not done."""
    _check_scripted_turn(
        env,
        factory,
        turn=TURN_BLOCKED,
        seat_did="printed a blocked SeatRun and exited 0",
        invariant="observe-transitions",
        expected=frozenset({"blocked"}),
    )
    _check_scripted_turn(
        env,
        factory,
        turn=TURN_EXIT_SILENT,
        seat_did="exited 0 without printing a SeatRun",
        invariant="observe-transitions",
        expected=TERMINAL - {"done"},
    )


def check_crashed_seat_nonzero_exit(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    """A seat that exits non-zero without printing ends terminal and not done."""
    _check_scripted_turn(
        env,
        factory,
        turn=TURN_EXIT_NONZERO,
        seat_did="exited non-zero without printing a SeatRun",
        invariant="crashed-seat",
        expected=TERMINAL - {"done"},
    )


def check_crashed_seat_signal(env: RuntimeEnv, factory: RuntimeFactory) -> None:
    """A seat killed by a signal before printing ends terminal and not done."""
    _check_scripted_turn(
        env,
        factory,
        turn=TURN_SIGNAL,
        seat_did="died on SIGKILL without printing a SeatRun",
        invariant="crashed-seat",
        expected=TERMINAL - {"done"},
    )


CHECKS: dict[str, Callable[[RuntimeEnv, RuntimeFactory], None]] = {
    "schedule_handle_shape": check_schedule_handle_shape,
    "observe_running_to_terminal": check_observe_running_to_terminal,
    "stale_session_rejected": check_stale_session_rejected,
    "gate_resolution_idempotent": check_gate_resolution_idempotent,
    "restarted_session_keeps_session_id": check_restarted_session_keeps_session_id,
    "no_lifecycle_writes": check_no_lifecycle_writes,
    "verdict_comes_from_the_seat": check_verdict_comes_from_the_seat,
    "crashed_seat_nonzero_exit": check_crashed_seat_nonzero_exit,
    "crashed_seat_signal": check_crashed_seat_signal,
}
