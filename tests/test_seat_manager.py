"""The seat manager (bh-gp4mf): one loop-scheduled seat turn, owned from spawn to a recorded
result, for a runtime whose sessions are not the loop's children.

Real seat processes throughout (``tests/fixtures/ladder_seat.py``). A stop is requested through
``SeatManager.request_stop`` (what its signal handlers call) for the ladder tests, and by a real
signal to a manager process this test started, by its exact PID, for the handler tests. Nothing
here waits on a clock to decide a result: each wait is for an event (a file the seat writes, the
manager's task finishing), bounded only by a hang guard, and every ladder grace that matters for
an assertion is either irrelevant to it or made long enough that only an event can end it.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from beadhive import localloop, seat_manager
from beadhive.runtime import RoleHandle
from beadhive.runtime import manager as public

LADDER_SEAT = Path(__file__).parent / "fixtures" / "ladder_seat.py"
SEAT_COMMAND = f"{sys.executable} {LADDER_SEAT}"
BEAD = "bh-sm1"
HANG_GUARD = 60.0
#: Graces so long that only the seat's own exit can end the ladder's waits. Every test whose seat
#: exits on SIGTERM uses them, so no assertion depends on how fast the stand-in reacts.
PATIENT = {"envelope_grace": 600.0, "terminate_grace": 600.0, "soft_linger": 0.0}


class Seat:
    """The files one ladder seat writes, and the env that points it at them."""

    def __init__(self, root: Path, mode: str, *, grandchild: bool = False):
        self.root = root
        self.ready = root / "ready"
        self.seen = root / "seen"
        self.starts = root / "starts"
        self.grandchild = root / "grandchild" if grandchild else None
        self.env = dict(
            os.environ,
            LADDER_MODE=mode,
            LADDER_READY=str(self.ready),
            LADDER_SEEN=str(self.seen),
            LADDER_STARTS=str(self.starts),
        )
        if self.grandchild is not None:
            self.env["LADDER_GRANDCHILD"] = str(self.grandchild)

    def lines(self, path: Path) -> list[str]:
        return path.read_text(encoding="utf-8").split("\n")[:-1] if path.exists() else []


class Published:
    """A publisher that records what reached 'the bead', and can be told to fail."""

    def __init__(self, ok: bool = True):
        self.ok = ok
        self.calls: list[dict] = []

    def __call__(self, record: dict) -> bool:
        self.calls.append(record)
        return self.ok


@pytest.fixture(autouse=True)
def _cwd_off_the_checkout(tmp_cwd):
    """Managers, their watchdogs and the manager processes these tests start inherit the cwd:
    keep it the test's ``tmp_path``, never the checkout (bh-xma5bg)."""


def _request(tmp_path: Path, **kw) -> seat_manager.SeatRequest:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    instructions = tmp_path / "brief.md"
    instructions.write_text("ladder turn\n", encoding="utf-8")
    fields = {
        "bead_id": BEAD,
        "role": "developer",
        "workspace": str(ws),
        "instructions": str(instructions),
        "session_id": f"provider-{uuid.uuid4()}",
        "seat_command": SEAT_COMMAND,
    }
    fields.update(kw)
    return seat_manager.SeatRequest(**fields)


def _manager(tmp_path, seat: Seat, *, request=None, ladder=None, publisher=None, **kw):
    return seat_manager.SeatManager(
        request or _request(tmp_path),
        state_dir=tmp_path / "state",
        publisher=publisher if publisher is not None else Published(),
        actor="dev/test",
        ladder=ladder or seat_manager.Ladder(**PATIENT),
        env=seat.env,
        install_signal_handlers=False,
        **kw,
    )


async def _until(predicate, what: str) -> None:
    deadline = time.monotonic() + HANG_GUARD
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"hang guard: never saw {what}")
        await asyncio.sleep(0.02)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, HANG_GUARD))


async def _stop_after_ready(manager, seat: Seat, *signals: signal.Signals) -> int:
    task = asyncio.create_task(manager.run())
    await _until(seat.ready.exists, "the seat arm its handlers")
    for sig in signals:
        manager.request_stop(sig)
    return await task


def _assert_group_gone(manager) -> None:
    assert manager.seat is not None
    assert not localloop.group_alive(manager.seat.pgid)
    assert "SIGINT" not in " ".join(manager.seat.signals)


# ---- a normal finish ---------------------------------------------------------------------------


def test_a_seat_that_finishes_is_harvested_recorded_and_published_once(tmp_path):
    seat = Seat(tmp_path, "done")
    published = Published()
    manager = _manager(tmp_path, seat, publisher=published)

    assert _run(manager.run()) == seat_manager.EXIT_RECORDED

    record = manager.record
    assert record["ended"] == seat_manager.ENDED_EXITED and record["exit_code"] == 0
    assert record["document"]["outcome"]["status"] == "done"
    assert record["document"]["session_id"] == manager.request.session_id
    assert published.calls == [record] and manager.published
    assert manager.files.record() == record  # the local record is the same, on disk
    _assert_group_gone(manager)
    seen = seat_manager.observe_session(
        BEAD, manager.request.session_id, state_dir=tmp_path / "state"
    )
    assert (seen.status, seen.exit_code, seen.cost_usd) == ("done", 0, 0.02)


def test_a_finished_seats_grandchild_is_reaped_before_the_manager_returns(tmp_path):
    seat = Seat(tmp_path, "done", grandchild=True)
    manager = _manager(tmp_path, seat)

    _run(manager.run())

    (pid,) = seat.lines(seat.grandchild)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid), 0)  # a probe, not a signal
    _assert_group_gone(manager)


# ---- the stop ladder ---------------------------------------------------------------------------


def test_a_sigint_stop_sends_the_control_request_and_a_seat_that_honors_it_stops_there(tmp_path):
    seat = Seat(tmp_path, "honor")
    # A soft grace no test would wait out: only the seat honoring the request ends this step.
    manager = _manager(tmp_path, seat, ladder=seat_manager.Ladder(soft_grace=600, **PATIENT))

    _run(_stop_after_ready(manager, seat, signal.SIGINT))

    stop = manager.record["stop"]
    assert stop["signals"] == ["SIGINT"]
    assert stop["steps"] == ["cooperative:skipped", "hard:control_request"]
    assert stop["rung"] == localloop.RUNG_HARD and stop["group_gone"] is True
    assert stop["seat_signals"] == []
    assert manager.record["document"]["terminal_reason"] == "interrupted"
    assert '"subtype": "interrupt"' in seat.lines(seat.seen)[0]
    outcome = seat_manager.record_outcome(manager.record)
    assert (outcome.status, outcome.cancel_rung, outcome.exit_code) == ("failed", "hard", 1)
    _assert_group_gone(manager)


def test_a_seat_that_ignores_the_control_request_gets_sigterm_next(tmp_path):
    seat = Seat(tmp_path, "ignore")
    manager = _manager(tmp_path, seat, ladder=seat_manager.Ladder(soft_grace=0.1, **PATIENT))

    _run(_stop_after_ready(manager, seat, signal.SIGINT))

    stop = manager.record["stop"]
    assert stop["steps"] == [
        "cooperative:skipped",
        "hard:control_request",
        "signal:SIGTERM(child)",
    ]
    assert stop["rung"] == localloop.RUNG_SIGNAL
    assert stop["seat_signals"][0] == "SIGTERM(child)"
    assert manager.record["document"]["terminal_reason"] == "sigterm"
    assert manager.record["exit_code"] == 143
    _assert_group_gone(manager)


def test_a_repeated_stop_cuts_the_gentle_step_short_and_never_restarts_the_ladder(tmp_path):
    seat = Seat(tmp_path, "ignore")
    manager = _manager(tmp_path, seat, ladder=seat_manager.Ladder(soft_grace=600, **PATIENT))

    async def go():
        task = asyncio.create_task(manager.run())
        await _until(seat.ready.exists, "the seat arm its handlers")
        manager.request_stop(signal.SIGINT)
        await _until(lambda: seat.lines(seat.seen), "the control request reach the seat")
        manager.request_stop(signal.SIGTERM)  # the 600 s wait can only end through this
        manager.request_stop(signal.SIGINT)  # and a later stop changes nothing
        return await task

    _run(go())

    stop = manager.record["stop"]
    assert stop["signals"] == ["SIGINT", "SIGTERM", "SIGINT"]
    assert stop["steps"] == [
        "cooperative:skipped",
        "hard:control_request",
        "hard:cut_short",
        "signal:SIGTERM(child)",
    ]
    assert stop["rung"] == localloop.RUNG_SIGNAL
    assert len(seat.lines(seat.seen)) == 1  # one control request, one ladder
    assert manager.files.record() == manager.record
    _assert_group_gone(manager)


def _noted(manager, event: str) -> bool:
    return any(e["event"] == event for e in _log_events(manager.files))


def test_after_a_sigint_only_stop_the_manager_waits_for_the_hosts_hard_stop(tmp_path):
    """The seat is reaped and the result recorded, but exiting inside the host's interrupt window
    breaks the host's own stop (gc, measured), so the manager waits for SIGHUP or SIGTERM."""
    seat = Seat(tmp_path, "honor")
    ladder = seat_manager.Ladder(soft_grace=600, **{**PATIENT, "soft_linger": 600})
    manager = _manager(tmp_path, seat, ladder=ladder, watchdog=False)

    async def go():
        task = asyncio.create_task(manager.run())
        await _until(seat.ready.exists, "the seat arm its handlers")
        manager.request_stop(signal.SIGINT)
        await _until(lambda: _noted(manager, "linger"), "the manager wait for the hard stop")
        assert not task.done()
        manager.request_stop(signal.SIGTERM)
        return await task

    _run(go())

    assert manager.record["stop"]["signals"] == ["SIGINT"]  # recorded before the hard stop
    assert manager.signals_received == ["SIGINT", "SIGTERM"]
    (done,) = [e for e in _log_events(manager.files) if e["event"] == "linger_done"]
    assert done["hard_stop"] is True
    _assert_group_gone(manager)


def test_hold_after_result_keeps_the_manager_up_until_the_host_stops_it(tmp_path):
    """So the host's close finds a live program (gc's close of an exited session failed)."""
    seat = Seat(tmp_path, "done")
    ladder = seat_manager.Ladder(**{**PATIENT, "hold_after_result": 600})
    manager = _manager(tmp_path, seat, ladder=ladder, watchdog=False)

    async def go():
        task = asyncio.create_task(manager.run())
        await _until(lambda: _noted(manager, "linger"), "the manager hold after its result")
        assert not task.done() and manager.files.record()["ended"] == "exited"
        manager.request_stop(signal.SIGHUP)
        return await task

    assert _run(go()) == seat_manager.EXIT_RECORDED
    assert manager.record["stop"] is None  # the stop came after the result, and changed nothing


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_a_hard_stop_skips_the_stdin_steps(tmp_path, sig):
    seat = Seat(tmp_path, "ignore")
    manager = _manager(tmp_path, seat)

    _run(_stop_after_ready(manager, seat, sig))

    stop = manager.record["stop"]
    assert stop["signals"] == [sig.name]
    assert stop["steps"] == ["cooperative:skipped", "hard:skipped", "signal:SIGTERM(child)"]
    assert seat.lines(seat.seen) == []  # nothing was written to the seat's stdin
    assert manager.record["document"]["terminal_reason"] == "sigterm"
    _assert_group_gone(manager)


def test_a_seat_that_ignores_sigterm_is_killed_with_its_group(tmp_path):
    seat = Seat(tmp_path, "stubborn", grandchild=True)
    # The default, short graces: the seat ignores SIGTERM, so every wait runs out whatever the
    # timing, and the group SIGTERM and SIGKILL always follow.
    manager = _manager(tmp_path, seat, ladder=seat_manager.Ladder(soft_linger=0))

    _run(_stop_after_ready(manager, seat, signal.SIGTERM))

    stop = manager.record["stop"]
    assert stop["seat_signals"] == ["SIGTERM(child)", "SIGTERM(group)", "SIGKILL(group)"]
    assert stop["group_gone"] is True and manager.record["exit_code"] == -signal.SIGKILL
    reason = manager.record["document"]["terminal_reason"]
    assert reason.startswith("stopped by SIGTERM: rung signal")
    (pid,) = seat.lines(seat.grandchild)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid), 0)
    _assert_group_gone(manager)
    assert seat_manager.record_outcome(manager.record).status == "failed"


def test_a_stop_before_the_seat_starts_records_it_and_starts_nothing(tmp_path):
    seat = Seat(tmp_path, "done")
    manager = _manager(tmp_path, seat)
    manager.request_stop(signal.SIGTERM)

    _run(manager.run())

    assert manager.seat is None and seat.lines(seat.starts) == []
    assert manager.record["ended"] == seat_manager.ENDED_STOPPED
    assert "before the seat started" in manager.record["document"]["terminal_reason"]


# ---- one seat per loop session -----------------------------------------------------------------


def test_a_relaunched_manager_for_a_recorded_session_starts_no_seat(tmp_path):
    seat = Seat(tmp_path, "done")
    request = _request(tmp_path)
    published = Published()
    first = _manager(tmp_path, seat, request=request, publisher=published)
    _run(first.run())

    again = _manager(tmp_path, seat, request=request, publisher=published)
    assert _run(again.run()) == seat_manager.EXIT_RECORDED

    assert seat.lines(seat.starts) == [request.session_id]
    assert again.seat is None and again.record == first.record
    assert len(published.calls) == 1  # already published; not written twice


def test_a_manager_finding_the_session_locked_starts_no_seat_and_records_nothing(tmp_path):
    seat = Seat(tmp_path, "done")
    request = _request(tmp_path)
    holder = seat_manager.SessionFiles(tmp_path / "state", request.session_id)
    fd = holder.try_lock()
    try:
        manager = _manager(tmp_path, seat, request=request, lock_wait=0)
        assert _run(manager.run()) == seat_manager.EXIT_RECORDED
    finally:
        seat_manager.SessionFiles.unlock(fd)
    assert seat.lines(seat.starts) == [] and holder.record() is None


def test_a_session_whose_seat_was_started_by_a_dead_manager_is_recorded_as_crashed(tmp_path):
    seat = Seat(tmp_path, "done")
    request = _request(tmp_path)
    files = seat_manager.SessionFiles(tmp_path / "state", request.session_id)
    files.mark_started({"session_id": request.session_id})

    manager = _manager(tmp_path, seat, request=request)
    _run(manager.run())

    assert seat.lines(seat.starts) == []
    assert manager.record["ended"] == seat_manager.ENDED_CRASHED
    assert seat_manager.record_outcome(manager.record).status == "failed"


# ---- recording and late publishing ---------------------------------------------------------------


def test_a_cut_off_bead_write_leaves_the_local_record_for_observe_to_publish(tmp_path):
    seat = Seat(tmp_path, "done")
    failing = Published(ok=False)
    manager = _manager(tmp_path, seat, publisher=failing)
    _run(manager.run())
    # the first write and the retry before the lock is released both failed
    assert manager.published is False and len(failing.calls) == 2
    assert not manager.files.published()

    later = Published()
    handle = RoleHandle(bead_id=BEAD, session_id=manager.request.session_id)
    seen = public.observe(handle, state_dir=tmp_path / "state", publisher=later)
    assert seen.status == "done" and later.calls == [manager.record]
    public.observe(handle, state_dir=tmp_path / "state", publisher=later)
    assert len(later.calls) == 1  # published once, then marked


def test_the_local_record_is_write_once(tmp_path):
    files = seat_manager.SessionFiles(tmp_path, "provider-x")
    first = seat_manager.crash_record(BEAD, "provider-x")
    assert files.write_record(first) is True
    assert files.write_record(seat_manager.crash_record(BEAD, "provider-x", detail="2")) is False
    assert files.record() == first


def test_observe_answers_running_while_a_manager_holds_the_session(tmp_path):
    files = seat_manager.SessionFiles(tmp_path, "provider-live")
    files.mark_started({"session_id": "provider-live"})
    fd = files.try_lock()
    try:
        seen = seat_manager.observe_session(BEAD, "provider-live", state_dir=tmp_path)
    finally:
        seat_manager.SessionFiles.unlock(fd)
    assert seen.status == "running" and files.record() is None


def test_observe_answers_running_before_any_manager_started(tmp_path):
    seen = seat_manager.observe_session(BEAD, "provider-none", state_dir=tmp_path / "nothing")
    assert seen.status == "running"
    files = seat_manager.SessionFiles(tmp_path, "provider-none")
    files.ensure()
    assert seat_manager.observe_session(BEAD, "provider-none", state_dir=tmp_path).status == (
        "running"
    )


def test_observe_records_a_crash_when_the_seat_was_started_and_nobody_holds_the_lock(tmp_path):
    files = seat_manager.SessionFiles(tmp_path, "provider-dead")
    files.mark_started({"session_id": "provider-dead"})
    published = Published()

    seen = seat_manager.observe_session(
        BEAD, "provider-dead", state_dir=tmp_path, publisher=published
    )

    assert seen.status == "failed" and "without recording" in seen.terminal_reason
    assert files.record()["ended"] == seat_manager.ENDED_CRASHED
    assert [r["session_id"] for r in published.calls] == ["provider-dead"]


def test_observe_reads_the_bead_when_this_host_has_no_record(tmp_path):
    from beadhive.runtime import RoleOutcome

    found = RoleOutcome(status="handoff", summary="from the bead")
    seen = seat_manager.observe_session(
        BEAD, "provider-other-host", state_dir=tmp_path, read_bead=lambda _b, _s: found
    )
    assert seen is found


# ---- the public command ---------------------------------------------------------------------


def test_the_command_passes_the_schedule_inputs_through(tmp_path):
    from beadhive.complexity import ComplexityTier
    from beadhive.model_routing import ModelSelection

    decision = ModelSelection(
        required_tier=ComplexityTier.COMPLEX,
        preferred_model=None,
        selected_model="anthropic/claude-sonnet-4-5",
        policy="loose",
        role="developer",
        harness="claude",
        endpoint=None,
        availability_source="explicit_configuration",
        selection_reason="least-overpowered",
    )
    argv = public.command(
        BEAD,
        "developer",
        workspace=tmp_path,
        instructions=tmp_path / "i.md",
        session_id="provider-1",
        decision=decision,
        python="/py",
    )
    assert argv[:3] == ["/py", "-m", "beadhive.runtime.manager"]
    flags = dict(zip(argv[3::2], argv[4::2], strict=False))
    assert flags["--bead"] == BEAD and flags["--session-id"] == "provider-1"
    assert flags["--workspace"] == str(tmp_path) and flags["--role"] == "developer"
    assert public.decision_from_document(json.loads(flags["--decision"])) == decision
    assert "--publish" not in flags  # the bead sink is the default


def test_the_command_hive_dir_survives_the_managers_own_parser(tmp_path):
    """command() and the manager's parser must agree on every flag spelling (spike bh-7uaoi F4).

    Parses the emitted argv back through the manager's own parser, with no store and no process:
    a flag the parser renamed or dropped makes argparse exit, and one it ignored loses the dir.
    """
    hive = tmp_path / "hive"
    argv = public.command(
        BEAD,
        "developer",
        workspace=tmp_path,
        instructions=tmp_path / "i.md",
        session_id="provider-1",
        hive_dir=hive,
        python="/py",
    )
    assert "--hive-dir" in argv
    # allow_abbrev lets a longer renamed flag (--hive-directory) still accept --hive-dir, so
    # also pin the exact spelling the parser registers.
    assert "--hive-dir" in {o for a in public._parser()._actions for o in a.option_strings}
    args = public._parser().parse_args(argv[3:])
    assert args.hive_dir == str(hive)
    assert args.bead == BEAD and args.workspace == str(tmp_path)


def test_a_blocked_decision_survives_the_process_boundary():
    from beadhive.complexity import ComplexityTier
    from beadhive.model_routing import ModelBlockedVerdict

    blocked = ModelBlockedVerdict(
        required_tier=ComplexityTier.REASONING,
        preferred_model="openai/missing",
        policy="strict",
        role="developer",
        harness="claude",
        availability_source="gateway_live",
        reason="preferred model openai/missing is unavailable",
        remediation="configure an available route",
        warnings=("w",),
    )
    doc = public.decision_document(blocked)
    assert public.decision_from_document(json.loads(json.dumps(doc))) == blocked
    assert public.decision_document(None) is None and public.decision_from_document(None) is None


# ---- the real process: signal handlers and a SIGKILLed manager ---------------------------------


def _start_process(tmp_path: Path, seat: Seat, request, **kw) -> subprocess.Popen:
    """Start ``python -m beadhive.runtime.manager`` in its own session, as a host would. This
    test owns the process: it is the only one any test here signals, and only by its PID."""
    argv = public.command(
        request.bead_id,
        request.role,
        workspace=request.workspace,
        instructions=request.instructions,
        session_id=request.session_id,
        seat_command=SEAT_COMMAND,
        bundle="",
        harness="claude",
        state_dir=tmp_path / "state",
        publish=public.PUBLISH_NONE,
        actor="dev/test",
        **kw,
    )
    return subprocess.Popen(
        argv,
        env=seat.env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _wait(predicate, what: str) -> None:
    deadline = time.monotonic() + HANG_GUARD
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"hang guard: never saw {what}")
        time.sleep(0.02)


def _log_events(files: seat_manager.SessionFiles) -> list[dict]:
    text = files.log_path.read_text(encoding="utf-8") if files.log_path.exists() else ""
    events = []
    for line in text.splitlines():
        with_brace = line.strip()
        if with_brace.startswith("{") and '"at"' in with_brace:
            events.append(json.loads(with_brace))
    return events


def _seat_pgid(files: seat_manager.SessionFiles) -> int:
    (spawned,) = [e for e in _log_events(files) if e["event"] == "seat_spawned"]
    return int(spawned["pgid"])


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_the_manager_process_turns_a_real_stop_signal_into_the_ladder(tmp_path, sig):
    seat = Seat(tmp_path, "ignore")
    request = _request(tmp_path)
    files = seat_manager.SessionFiles(tmp_path / "state", request.session_id)
    proc = _start_process(tmp_path, seat, request, soft_grace=0.1, **PATIENT)
    try:
        _wait(seat.ready.exists, "the seat arm its handlers")
        _wait(lambda: any(e["event"] == "watchdog_started" for e in _log_events(files)), "watch")
        os.kill(proc.pid, sig)  # our own child, by its exact pid
        assert proc.wait(timeout=HANG_GUARD) == seat_manager.EXIT_RECORDED
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    record = files.record()
    assert record["ended"] == seat_manager.ENDED_STOPPED
    assert record["stop"]["signals"] == [sig.name]
    assert record["stop"]["rung"] == localloop.RUNG_SIGNAL
    assert not localloop.group_alive(_seat_pgid(files))
    handle = RoleHandle(bead_id=BEAD, session_id=request.session_id)
    assert public.observe(handle, state_dir=tmp_path / "state").status == "failed"


def test_a_sigkilled_manager_leaves_no_seat_and_observe_records_the_crash(tmp_path):
    seat = Seat(tmp_path, "stubborn", grandchild=True)
    request = _request(tmp_path)
    files = seat_manager.SessionFiles(tmp_path / "state", request.session_id)
    proc = _start_process(tmp_path, seat, request)
    try:
        _wait(seat.ready.exists, "the seat arm its handlers")
        _wait(lambda: any(e["event"] == "watchdog_started" for e in _log_events(files)), "watch")
        pgid = _seat_pgid(files)
        os.kill(proc.pid, signal.SIGKILL)  # our own child, by its exact pid
        proc.wait(timeout=HANG_GUARD)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    # The watchdog, not this test, ends the seat's group (which ignores SIGTERM: SIGKILL).
    _wait(lambda: not localloop.group_alive(pgid), "the watchdog reap the seat's group")
    (pid,) = seat.lines(seat.grandchild)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid), 0)
    assert files.record() is None
    handle = RoleHandle(bead_id=BEAD, session_id=request.session_id)
    seen = public.observe(handle, state_dir=tmp_path / "state")
    assert seen.status == "failed" and files.record()["ended"] == seat_manager.ENDED_CRASHED


_DETACH_PROGRAM = """
import sys, time
from pathlib import Path
from beadhive.runtime.manager import _detach_stdio
root = Path(sys.argv[1])
_detach_stdio(root / "manager.log")
(root / "detached").write_text("yes")
while not (root / "release").exists():
    time.sleep(0.02)
"""


def test_detaching_stdio_keeps_the_hosts_descriptors_open(tmp_path):
    """A tmux pane whose terminal loses its last descriptor is hung up (measured in the Gas City
    sandbox), so the manager stops using its stdio without closing it."""
    proc = subprocess.Popen(
        [sys.executable, "-c", _DETACH_PROGRAM, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait((tmp_path / "detached").exists, "the program detach its stdio")
        for stream in (proc.stdout, proc.stderr):
            os.set_blocking(stream.fileno(), False)
            with pytest.raises(BlockingIOError):
                os.read(stream.fileno(), 1)  # still open: no EOF, and nothing written
        proc.stdin.write(b"typed text\n")
        proc.stdin.flush()  # the write end stays deliverable: the child still holds stdin
    finally:
        (tmp_path / "release").write_text("go")
        proc.wait(timeout=HANG_GUARD)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()
    assert proc.returncode == 0


def test_baml_required_outside_a_registered_hive_is_a_recorded_refusal(tmp_path):
    """The per-role launch checks run in the manager: a launch they refuse is the turn's result,
    and no seat starts."""
    seat = Seat(tmp_path, "done")
    request = _request(tmp_path)
    proc = _start_process(tmp_path, seat, request, baml_required=True)
    assert proc.wait(timeout=HANG_GUARD) == seat_manager.EXIT_RECORDED
    record = seat_manager.SessionFiles(tmp_path / "state", request.session_id).record()
    assert record["ended"] == seat_manager.ENDED_REFUSED and seat.lines(seat.starts) == []
    assert record["document"]["terminal_reason"].startswith(
        "launch refused: launch_context_unavailable"
    )


# ---- review fixes (bh-gp4mf bounce) ---------------------------------------------------------


def test_observe_never_publishes_while_a_live_manager_holds_the_session(tmp_path):
    """The outcome sink assumes one writer per session: while the manager is still writing the
    bead, observe() answers from the local record and leaves the write to it."""
    import threading

    seat = Seat(tmp_path, "done")
    entered, release = threading.Event(), threading.Event()
    calls: list[str] = []

    def slow(record):
        calls.append("manager")
        entered.set()
        assert release.wait(HANG_GUARD)
        return True

    def fast(record):
        calls.append("observe")
        return True

    manager = _manager(tmp_path, seat, publisher=slow, watchdog=False)
    thread = threading.Thread(target=lambda: _run(manager.run()))
    thread.start()
    try:
        assert entered.wait(HANG_GUARD), "hang guard: the manager never started its bead write"
        seen = seat_manager.observe_session(
            BEAD, manager.request.session_id, state_dir=tmp_path / "state", publisher=fast
        )
        assert seen.status == "done" and calls == ["manager"]
    finally:
        release.set()
        thread.join(HANG_GUARD)
    seat_manager.observe_session(
        BEAD, manager.request.session_id, state_dir=tmp_path / "state", publisher=fast
    )
    assert calls == ["manager"]  # published by the manager; never a second writer


def _bad_decision_argv(tmp_path: Path, request) -> list[str]:
    argv = public.command(
        request.bead_id,
        request.role,
        workspace=request.workspace,
        instructions=request.instructions,
        session_id=request.session_id,
        seat_command=SEAT_COMMAND,
        bundle="",
        harness="claude",
        state_dir=tmp_path / "state",
        publish=public.PUBLISH_NONE,
        actor="dev/test",
    )
    return [*argv, "--decision", "{not json"]


def test_a_manager_whose_setup_fails_records_a_refusal_not_running_for_ever(tmp_path):
    seat = Seat(tmp_path, "done")
    request = _request(tmp_path)
    done = subprocess.run(
        _bad_decision_argv(tmp_path, request), env=seat.env, stdin=subprocess.DEVNULL, timeout=60
    )
    assert done.returncode == seat_manager.EXIT_RECORDED and seat.lines(seat.starts) == []
    record = seat_manager.SessionFiles(tmp_path / "state", request.session_id).record()
    assert record["ended"] == seat_manager.ENDED_REFUSED
    assert "seat manager setup failed: JSONDecodeError" in record["document"]["terminal_reason"]
    handle = RoleHandle(bead_id=BEAD, session_id=request.session_id)
    assert public.observe(handle, state_dir=tmp_path / "state").status == "failed"


def test_a_failed_setup_never_records_for_a_session_already_started_owned_or_recorded(tmp_path):
    files = seat_manager.SessionFiles(tmp_path, "provider-s")
    files.mark_started({"session_id": "provider-s"})
    assert not seat_manager.record_setup_failure(tmp_path, BEAD, "provider-s", "x", lock_wait=0)
    assert files.record() is None

    owned = seat_manager.SessionFiles(tmp_path, "provider-o")
    fd = owned.try_lock()
    try:
        assert not seat_manager.record_setup_failure(tmp_path, BEAD, "provider-o", "x", lock_wait=0)
    finally:
        seat_manager.SessionFiles.unlock(fd)
    assert owned.record() is None

    done = seat_manager.SessionFiles(tmp_path, "provider-d")
    first = seat_manager.crash_record(BEAD, "provider-d")
    done.write_record(first)
    assert not seat_manager.record_setup_failure(tmp_path, BEAD, "provider-d", "x", lock_wait=0)
    assert done.record() == first


def test_a_failed_setup_under_a_started_session_leaves_its_record_to_the_crash_path(tmp_path):
    """End to end: the second manager's setup failure writes nothing; observe() then records the
    first manager's crash."""
    seat = Seat(tmp_path, "done")
    request = _request(tmp_path)
    files = seat_manager.SessionFiles(tmp_path / "state", request.session_id)
    files.mark_started({"session_id": request.session_id})
    done = subprocess.run(
        _bad_decision_argv(tmp_path, request), env=seat.env, stdin=subprocess.DEVNULL, timeout=60
    )
    assert done.returncode == seat_manager.EXIT_UNRECORDED and files.record() is None
    handle = RoleHandle(bead_id=BEAD, session_id=request.session_id)
    assert public.observe(handle, state_dir=tmp_path / "state").status == "failed"
    assert files.record()["ended"] == seat_manager.ENDED_CRASHED


def test_a_local_write_that_fails_still_tries_the_bead_and_says_unrecorded(tmp_path, monkeypatch):
    def enospc(self, record):
        raise OSError(28, "No space left on device")

    seat = Seat(tmp_path, "done")
    published = Published()
    manager = _manager(tmp_path, seat, publisher=published)
    monkeypatch.setattr(seat_manager.SessionFiles, "write_record", enospc)

    assert _run(manager.run()) == seat_manager.EXIT_UNRECORDED
    assert [r["document"]["outcome"]["status"] for r in published.calls] == ["done"]
    _assert_group_gone(manager)
    seen = seat_manager.observe_session(
        BEAD, manager.request.session_id, state_dir=tmp_path / "state"
    )
    assert seen.status == "failed"  # a crash it could not record, answered, not raised


def test_a_transient_error_while_a_manager_runs_raises_never_settles_failed(tmp_path, monkeypatch):
    """observe() answers failed from local state only once it holds the lock. With the lock file
    unopenable (EMFILE in the loop's process) it cannot know whether the seat runs, so it raises
    and the loop's runtime-error budget applies instead of the bead being settled and re-run."""
    import errno
    import threading

    seat = Seat(tmp_path, "ignore")
    manager = _manager(tmp_path, seat, watchdog=False)
    loop_box: dict = {}

    def run_manager():
        loop = asyncio.new_event_loop()
        loop_box["loop"] = loop
        loop_box["code"] = loop.run_until_complete(manager.run())
        loop.close()

    thread = threading.Thread(target=run_manager)
    thread.start()
    try:
        _wait(seat.ready.exists, "the seat arm its handlers")
        real = seat_manager.SessionFiles.try_lock

        def emfile(self):
            raise OSError(errno.EMFILE, "Too many open files")

        monkeypatch.setattr(seat_manager.SessionFiles, "try_lock", emfile)
        with pytest.raises(OSError):
            seat_manager.observe_session(
                BEAD, manager.request.session_id, state_dir=tmp_path / "state"
            )
        monkeypatch.setattr(seat_manager.SessionFiles, "try_lock", real)
        assert not manager.seat.finished
    finally:
        _wait(lambda: "loop" in loop_box, "the manager's loop start")
        loop_box["loop"].call_soon_threadsafe(manager.request_stop, signal.SIGTERM)
        thread.join(HANG_GUARD)
    assert manager.record["ended"] == seat_manager.ENDED_STOPPED


def test_a_failed_first_bead_write_is_retried_before_the_lock_is_released(tmp_path):
    """With a hold, observe() answers terminal but may not publish (the manager holds the lock),
    and a loop stops observing a terminal turn: so the manager retries the bead write itself
    before it lets go of the lock."""
    attempts: list[bool] = []

    def flaky(record):
        attempts.append(True)
        return len(attempts) > 1  # the first write fails, the retry lands

    seat = Seat(tmp_path, "done")
    ladder = seat_manager.Ladder(**{**PATIENT, "hold_after_result": 600})
    manager = _manager(tmp_path, seat, ladder=ladder, publisher=flaky, watchdog=False)
    observed: list[str] = []

    async def go():
        task = asyncio.create_task(manager.run())
        await _until(lambda: _noted(manager, "linger"), "the manager hold after its result")
        seen = seat_manager.observe_session(
            BEAD,
            manager.request.session_id,
            state_dir=tmp_path / "state",
            publisher=lambda record: observed.append("observe") or True,
        )
        assert seen.status == "done" and observed == []  # terminal, but not observe's to write
        assert not manager.files.published()
        manager.request_stop(signal.SIGHUP)
        return await task

    assert _run(go()) == seat_manager.EXIT_RECORDED
    assert len(attempts) == 2 and manager.files.published() and manager.published


def test_a_duplicate_manager_holds_too_so_its_session_can_be_closed(tmp_path):
    seat = Seat(tmp_path, "done")
    request = _request(tmp_path)
    owner = seat_manager.SessionFiles(tmp_path / "state", request.session_id)
    fd = owner.try_lock()
    ladder = seat_manager.Ladder(**{**PATIENT, "hold_after_result": 600})
    duplicate = _manager(tmp_path, seat, request=request, ladder=ladder, lock_wait=0)
    try:

        async def go():
            task = asyncio.create_task(duplicate.run())
            await _until(lambda: _noted(duplicate, "linger"), "the duplicate hold")
            assert not task.done() and _noted(duplicate, "session_locked")
            duplicate.request_stop(signal.SIGTERM)
            return await task

        assert _run(go()) == seat_manager.EXIT_RECORDED
    finally:
        seat_manager.SessionFiles.unlock(fd)
    assert seat.lines(seat.starts) == [] and owner.record() is None


def test_the_bead_publisher_never_writes_with_an_empty_actor(tmp_path, monkeypatch):
    from beadhive import identity, outcome

    seen: list[str] = []
    monkeypatch.setattr(outcome, "write", lambda *a, actor, **k: seen.append(actor))
    monkeypatch.setattr(identity, "resolve_actor", lambda *a, **k: "dev/resolved")
    record = seat_manager.crash_record(BEAD, "provider-a")  # actor ""
    assert seat_manager.BeadPublisher(tmp_path)(record) is True
    assert seen == ["dev/resolved"]


def test_a_failed_record_write_leaves_no_temporary_file(tmp_path, monkeypatch):
    real = seat_manager._write_durable

    def half(path, data):
        real(path, data)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(seat_manager, "_write_durable", half)
    files = seat_manager.SessionFiles(tmp_path, "provider-t")
    with pytest.raises(OSError):
        files.write_record(seat_manager.crash_record(BEAD, "provider-t"))
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_a_stop_while_the_launch_is_decided_starts_no_seat(tmp_path):
    seat = Seat(tmp_path, "ignore")
    holder: dict = {}

    def context(role):
        holder["manager"].request_stop(signal.SIGTERM)  # lands while the plan is decided
        return localloop.SeatLaunchContext(
            command=SEAT_COMMAND,
            bundle="",
            hive="github/acme/core",
            driver="baml",
            provider="anthropic",
            manifest_digest="sha256:" + "c" * 64,
        )

    manager = _manager(
        tmp_path, seat, launch_context=context, journal_base=tmp_path / "journal", watchdog=False
    )
    holder["manager"] = manager
    _run(manager.run())
    assert manager.seat is None and seat.lines(seat.starts) == []
    assert "before the seat started" in manager.record["document"]["terminal_reason"]


def test_the_session_files_are_owner_only(tmp_path):
    seat = Seat(tmp_path, "done")
    manager = _manager(tmp_path, seat, watchdog=False)
    _run(manager.run())
    files = manager.files
    for path in (files.lock_path, files.started_path, files.record_path, files.published_path):
        assert path.stat().st_mode & 0o777 == 0o600, path.name


_EARLY_SIGNAL_PROGRAM = """
import os, signal, sys
from beadhive import identity
real = identity.resolve_actor
def resolve_then_get_stopped(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGTERM)  # a stop that lands during setup, before any handler
    return real(*args, **kwargs)
identity.resolve_actor = resolve_then_get_stopped
from beadhive.runtime import manager
sys.exit(manager.main(sys.argv[1:]))
"""


def test_a_stop_during_setup_is_replayed_into_the_manager(tmp_path):
    """main() catches stop signals before it builds the manager and hands them over, so a stop
    that lands during setup still stops the turn (no --actor, so setup resolves one)."""
    seat = Seat(tmp_path, "done")
    request = _request(tmp_path)
    argv = public.command(
        request.bead_id,
        request.role,
        workspace=request.workspace,
        instructions=request.instructions,
        session_id=request.session_id,
        seat_command=SEAT_COMMAND,
        bundle="",
        harness="claude",
        state_dir=tmp_path / "state",
        publish=public.PUBLISH_NONE,
    )
    done = subprocess.run(
        [sys.executable, "-c", _EARLY_SIGNAL_PROGRAM, *argv[3:]],
        env=seat.env,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    assert done.returncode == seat_manager.EXIT_RECORDED
    record = seat_manager.SessionFiles(tmp_path / "state", request.session_id).record()
    assert record["stop"]["signals"] == ["SIGTERM"] and seat.lines(seat.starts) == []


def test_hive_dir_names_the_entrys_checkout(monkeypatch, tmp_path: Path) -> None:
    # bh-1kvun: the public helper a runtime factory uses for observe()/check_launch().
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path))
    entry = {"provider": "github", "org": "acme", "repo": "tool", "prefix": "tl"}

    assert public.hive_dir(entry) == tmp_path / "github" / "acme" / "tool"


def test_manager_running_reads_the_session_lock(tmp_path: Path) -> None:
    # bh-1kvun: a runtime tells a live manager from a lost host session by the lock alone.
    assert public.manager_running("s-1", state_dir=tmp_path) is False
    files = seat_manager.SessionFiles(tmp_path, "s-1")
    files.ensure()
    held = files.try_lock()
    assert held is not None
    try:
        assert public.manager_running("s-1", state_dir=tmp_path) is True
    finally:
        seat_manager.SessionFiles.unlock(held)
    assert public.manager_running("s-1", state_dir=tmp_path) is False


def test_manager_left_records_reads_the_result_and_the_started_marker(tmp_path: Path) -> None:
    # bh-u7ywc3: no record and no started marker means no seat was ever spawned for the session.
    assert public.manager_left_records("s-1", state_dir=tmp_path) is False
    files = seat_manager.SessionFiles(tmp_path, "s-1")
    files.ensure()
    seat_manager.SessionFiles.unlock(files.try_lock())  # observe() creates the lock file
    assert public.manager_left_records("s-1", state_dir=tmp_path) is False
    files.mark_started({"manager_pid": 1})
    assert public.manager_left_records("s-1", state_dir=tmp_path) is True
    other = seat_manager.SessionFiles(tmp_path, "s-2")
    other.write_record({"bead_id": "b", "session_id": "s-2"})
    assert public.manager_left_records("s-2", state_dir=tmp_path) is True
