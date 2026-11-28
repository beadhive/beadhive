"""The gascity runtime against a scripted `gc` and a scripted seat manager: no gc, no tmux."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from beadhive.runtime import RoleHandle, RoleOutcome, ScheduleRefused, is_adoptable, manager
from beadhive_gascity import spool
from beadhive_gascity.gc import GcResult
from beadhive_gascity.runtime import GasCityRuntime, make_runtime, session_environment

SESSION = "provider-0000"
ALIAS = spool.alias_for(SESSION)


class FakeGc:
    """Records each gc argv; answers from a table of open aliases."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.open: set[str] = set()
        self.fail_new = False
        self.fail_close = False
        self.fail_list = False

    def __call__(self, argv, timeout):
        argv = list(argv)
        self.calls.append(argv)
        verb = argv[1:3]
        if verb == ["session", "new"]:
            if self.fail_new:
                return GcResult(1, "", "error: no such template\n")
            self.open.add(argv[argv.index("--alias") + 1])
            return GcResult(0, "created\n", "")
        if verb == ["session", "close"]:
            if self.fail_close:
                return GcResult(1, "", "error: controller not running\n")
            self.open.discard(argv[3])
            return GcResult(0, "closed\n", "")
        if verb == ["session", "list"]:
            if self.fail_list:
                return GcResult(1, "", "error: supervisor unreachable\n")
            rows = [{"alias": a, "closed": False, "state": "active"} for a in sorted(self.open)]
            return GcResult(0, json.dumps({"sessions": rows}), "")
        raise AssertionError(f"unexpected gc call {argv}")

    def verbs(self) -> list[str]:
        return [" ".join(c[1:3]) for c in self.calls]


class FakeManager:
    """Stands in for manager.observe: a queue of answers, the last one repeated."""

    def __init__(self, *answers: RoleOutcome) -> None:
        self.answers = list(answers) or [RoleOutcome(status="running")]
        self.calls: list[dict] = []

    def __call__(self, handle, **kwargs):
        self.calls.append(kwargs)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _city(tmp_path: Path, provider: str | None = None) -> Path:
    city = tmp_path / "city"
    (city / "agents" / "bh-seat").mkdir(parents=True, exist_ok=True)
    text = "[workspace]\n"
    if provider:
        text += f'\n[session]\nprovider = "{provider}"\n'
    (city / "city.toml").write_text(text, encoding="utf-8")
    return city


def _runtime(tmp_path: Path, gc: FakeGc, observer: FakeManager, **kw) -> GasCityRuntime:
    clock = kw.pop("clock", None) or FakeClock()
    city = kw.pop("city", None) or _city(tmp_path)
    return GasCityRuntime(
        city_path=str(city),
        hive_dir=kw.pop("hive_dir", tmp_path / "hive"),
        spool_dir=tmp_path / "spool",
        state_dir=tmp_path / "state",
        environ=kw.pop("environ", {"PATH": "/usr/bin:/bin", "BH_HOME": "/h", "SECRET": "x"}),
        runner=gc,
        observer=observer,
        clock=clock,
        sleep=clock.sleep,
        **kw,
    )


def _schedule(rt: GasCityRuntime, tmp_path: Path) -> RoleHandle:
    return rt.schedule(
        "gt-1",
        "developer",
        workspace=str(tmp_path / "wt"),
        instructions=str(tmp_path / "brief.md"),
        session_id=SESSION,
    )


DONE = RoleOutcome(status="done", summary="ok")
RUNNING = RoleOutcome(status="running")


def _started(tmp_path: Path) -> None:
    """What the session program does before it execs the manager: take the start gate."""
    won, _ = spool.take_gate(tmp_path / "spool", ALIAS, state=spool.GATE_STARTED)
    assert won


def test_schedule_spools_the_manager_command_then_asks_gc_for_a_session(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager())

    handle = _schedule(rt, tmp_path)

    assert handle == RoleHandle(bead_id="gt-1", session_id=SESSION)
    assert gc.calls == [
        [
            "gc",
            "session",
            "new",
            "bh-seat",
            "--no-attach",
            "--alias",
            ALIAS,
            "--city",
            str(tmp_path / "city"),
        ]
    ]
    doc = spool.read(tmp_path / "spool", ALIAS)
    assert doc is not None and doc["retired"] is False
    assert doc["argv"][1:3] == ["-m", manager.MODULE]
    argv = doc["argv"]
    assert argv[argv.index("--session-id") + 1] == SESSION
    assert argv[argv.index("--state-dir") + 1] == str(tmp_path / "state")
    assert argv[argv.index("--hive-dir") + 1] == str(tmp_path / "hive")
    assert argv[argv.index("--hold-after-result") + 1] == "600.0"
    assert doc["env"] == {"PATH": "/usr/bin:/bin", "BH_HOME": "/h"}
    mode = stat.S_IMODE((tmp_path / "spool" / f"{ALIAS}.json").stat().st_mode)
    assert mode == 0o600


def test_pass_env_adds_named_variables_only() -> None:
    env = session_environment({"A": "1", "B": "2", "BH_X": "3", "PATH": "/p"}, ["B"])
    assert env == {"B": "2", "BH_X": "3", "PATH": "/p"}


def test_a_failed_session_start_is_a_refusal_and_retires_the_inputs(tmp_path: Path) -> None:
    gc = FakeGc()
    gc.fail_new = True
    rt = _runtime(tmp_path, gc, FakeManager())

    with pytest.raises(ScheduleRefused) as caught:
        _schedule(rt, tmp_path)

    assert caught.value.status == "failed"
    assert "no such template" in str(caught.value)
    assert spool.read(tmp_path / "spool", ALIAS)["retired"] is True


def test_scheduling_a_session_id_again_starts_nothing(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(DONE))
    first = _schedule(rt, tmp_path)
    assert rt.observe(first) == DONE

    again = _schedule(rt, tmp_path)

    assert again == first
    assert gc.verbs().count("session new") == 1
    assert rt.observe(again) == DONE


def test_running_while_gc_lists_the_session(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)

    assert rt.observe(handle).status == "running"
    assert gc.verbs()[-1] == "session list"


def test_the_first_terminal_answer_closes_the_session_once(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(DONE))
    handle = _schedule(rt, tmp_path)

    assert rt.observe(handle) == DONE
    assert rt.observe(handle) == DONE

    assert gc.verbs().count("session close") == 1
    assert ALIAS not in gc.open
    assert spool.read(tmp_path / "spool", ALIAS) == {
        "alias": ALIAS,
        "session_id": SESSION,
        "bead_id": "gt-1",
        "workspace": str(tmp_path / "wt"),
        "retired": True,
    }


def test_a_vanished_session_without_a_result_fails_the_turn(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)
    gc.open.clear()  # the operator closed it, or gc lost it

    seen = rt.observe(handle)

    assert seen.status == "failed"
    assert ALIAS in seen.summary
    assert spool.read(tmp_path / "spool", ALIAS)["retired"] is True


def test_a_vanished_session_that_recorded_as_it_ended_answers_its_record(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING, DONE))
    handle = _schedule(rt, tmp_path)
    gc.open.clear()

    assert rt.observe(handle) == DONE


def test_cancel_closes_the_session_and_reads_the_stop_record(tmp_path: Path) -> None:
    gc = FakeGc()
    killed = RoleOutcome(status="failed", summary="killed", cancel_rung="signal")
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING, RUNNING, killed))
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)

    assert rt.cancel(handle) == killed
    assert "session close" in gc.verbs()


def test_cancel_of_a_finished_turn_reports_exited(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, FakeGc(), FakeManager(DONE))
    handle = _schedule(rt, tmp_path)

    assert rt.cancel(handle).cancel_rung == "exited"


def test_cancel_without_a_record_confirms_only_a_gone_process(tmp_path: Path) -> None:
    """After the close and the wait, no record: the stop is confirmed only by the gate's process
    being gone (it never took the manager lock); while it may be alive, cancel raises."""
    gone = {"answer": False}
    rt = _runtime(
        tmp_path, FakeGc(), FakeManager(RUNNING), process_gone=lambda gate: gone["answer"]
    )
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)

    with pytest.raises(RuntimeError, match="no stop is recorded"):
        rt.cancel(handle)
    gone["answer"] = True
    seen = rt.cancel(handle)

    assert seen.status == "failed" and seen.cancel_rung == "signal"
    assert "exited before it started a seat" in seen.detail


def test_cancel_of_an_unknown_session_is_none(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, FakeGc(), FakeManager())
    assert rt.cancel(RoleHandle(bead_id="gt-1", session_id="never")) is None


def test_adoptable_and_close_stops_nothing(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    _schedule(rt, tmp_path)

    rt.close()

    assert is_adoptable(rt)
    assert "session close" not in gc.verbs()


def test_a_restarted_runtime_observes_from_the_handle_alone(tmp_path: Path) -> None:
    gc = FakeGc()
    first = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(first, tmp_path)
    observer = FakeManager(RUNNING)
    second = _runtime(tmp_path, gc, observer, hive_dir=None)

    assert second.observe(handle).status == "running"
    assert observer.calls[-1]["hive_dir"] == str(tmp_path / "wt")


def test_check_launch_refuses_a_city_without_the_template(tmp_path: Path) -> None:
    city = _city(tmp_path)
    rt = _runtime(tmp_path, FakeGc(), FakeManager(), city=city, template="other")
    assert "agent template 'other'" in rt.check_launch("developer")


def test_check_launch_refuses_another_session_provider(tmp_path: Path) -> None:
    city = _city(tmp_path, "subprocess")
    rt = _runtime(tmp_path, FakeGc(), FakeManager(), city=city)
    assert "only tmux" in rt.check_launch("developer")


def test_check_launch_refuses_a_missing_gc(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, FakeGc(), FakeManager(), gc_binary="no-such-gc-binary")
    assert "plugins.gascity.gc_binary" in rt.check_launch("developer")


def test_check_launch_refuses_a_path_that_is_not_a_city(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, FakeGc(), FakeManager(), city=tmp_path / "nowhere")
    assert "no city.toml" in rt.check_launch("developer")


def test_factory_requires_a_city(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="city_path"):
        make_runtime({"schema_version": 1}, None)


def test_factory_reads_the_plugin_settings(tmp_path: Path) -> None:
    cfg = {
        "plugins": {
            "gascity": {
                "city_path": "/c",
                "template": "t",
                "hold_after_result": 5,
                "pass_env": ["X"],
            }
        }
    }
    rt = make_runtime(cfg, None)
    assert (rt.city, rt.template, rt.hold_after_result, rt.pass_env) == (
        Path("/c"),
        "t",
        5.0,
        ["X"],
    )


# ---- a stop is reported only once it is confirmed (bh-1kvun review) -----------------------


class Lock:
    """Stands in for manager.manager_running."""

    def __init__(self, running: bool = False) -> None:
        self.running = running

    def __call__(self, session_id, **kwargs) -> bool:
        return self.running


def test_cancel_with_a_failed_close_raises_and_keeps_the_turn(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)
    gc.fail_close = True

    with pytest.raises(RuntimeError, match="could not close"):
        rt.cancel(handle)

    assert ALIAS in gc.open
    assert rt.observe(handle).status == "running"


def test_a_cancel_retried_after_a_failed_close_closes_again(tmp_path: Path) -> None:
    gc = FakeGc()
    killed = RoleOutcome(status="failed", summary="killed", cancel_rung="signal")
    observer = FakeManager(RUNNING)
    rt = _runtime(tmp_path, gc, observer)
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)
    gc.fail_close = True
    with pytest.raises(RuntimeError):
        rt.cancel(handle)
    gc.fail_close = False
    observer.answers = [RUNNING, killed]

    assert rt.cancel(handle) == killed
    assert gc.verbs().count("session close") == 2
    assert ALIAS not in gc.open


def test_cancel_with_a_failed_list_raises(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)
    gc.fail_list = True

    with pytest.raises(RuntimeError, match="could not close"):
        rt.cancel(handle)
    assert "session close" not in gc.verbs()


def test_cancel_whose_manager_still_runs_after_the_wait_raises(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING), manager_running=Lock(running=True))
    handle = _schedule(rt, tmp_path)

    with pytest.raises(RuntimeError, match="no stop is recorded"):
        rt.cancel(handle)
    assert ALIAS not in gc.open  # the close itself went through


def test_observe_keeps_running_while_gc_cannot_list(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)
    gc.fail_list = True

    for _ in range(5):  # more than the loop's runtime_error_limit
        seen = rt.observe(handle)
        assert seen.status == "running"
        assert "gc could not list" in seen.summary


def test_a_live_manager_is_running_whatever_gc_lists(tmp_path: Path) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING), manager_running=Lock(running=True))
    handle = _schedule(rt, tmp_path)
    gc.open.clear()

    assert rt.observe(handle).status == "running"
    assert "session list" not in gc.verbs()


# ---- spool hardening -------------------------------------------------------------------


def test_a_loose_spool_directory_is_refused(tmp_path: Path) -> None:
    loose = tmp_path / "spool"
    loose.mkdir()
    loose.chmod(0o777)
    rt = _runtime(tmp_path, FakeGc(), FakeManager())

    with pytest.raises(ScheduleRefused):
        _schedule(rt, tmp_path)
    assert stat.S_IMODE(loose.stat().st_mode) == 0o777
    assert not (loose / f"{ALIAS}.json").exists()


def test_check_launch_refuses_a_loose_spool_directory_before_any_claim(tmp_path: Path) -> None:
    loose = tmp_path / "spool"
    loose.mkdir()
    loose.chmod(0o770)
    rt = _runtime(tmp_path, FakeGc(), FakeManager())

    refusal = rt.check_launch("developer")

    assert refusal is not None and "group- or world-accessible" in refusal
    assert "plugins.gascity.spool_dir" in refusal


# ---- a turn whose seat manager never starts (bh-u7ywc3) -----------------------------------
#
# The rule: a turn is reported over only when no seat manager runs for it AND none can start
# later. Each "over" below is reached by taking the start gate, which the session program must
# also take before it execs the manager; each test that ends a turn also runs the other order.


def _late_session(tmp_path: Path, monkeypatch) -> list[str]:
    """Run the real session program for ALIAS (gc, exec and the stop wait faked); returns what
    it exec'd, if anything."""
    from beadhive_gascity import session

    execd: list[str] = []

    def fake_execve(path, argv, env):
        execd.append(path)
        raise SystemExit(0)

    monkeypatch.setattr(session.os, "execve", fake_execve)
    monkeypatch.setattr(session.subprocess, "Popen", lambda argv, **kw: None)
    monkeypatch.setattr(session, "RETIRE_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(session.os, "environ", {"GC_ALIAS": ALIAS, "GC_BIN": "/gc"})
    try:
        session.main(["--spool", str(tmp_path / "spool")])
    except SystemExit:
        pass
    return execd


def test_a_session_that_never_starts_ends_at_the_start_deadline(tmp_path: Path) -> None:
    gc = FakeGc()  # gc keeps listing the session (a pane whose command fails, start-pending)
    clock = FakeClock()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING), clock=clock, start_timeout=300.0)
    handle = _schedule(rt, tmp_path)

    clock.now = 299.0
    assert rt.observe(handle).status == "running"
    clock.now = 300.0
    seen = rt.observe(handle)

    assert seen.status == "failed"
    assert "within 300s" in seen.detail and "plugins.gascity.start_timeout" in seen.detail
    assert "gc lists it as active" in seen.detail
    assert "[providers.bh-seat] command" in seen.detail
    assert spool.read_gate(tmp_path / "spool", ALIAS)["state"] == spool.GATE_ENDED
    assert spool.read(tmp_path / "spool", ALIAS)["retired"] is True
    assert ALIAS not in gc.open
    assert rt.observe(handle).status == "failed"  # settled: asked again, the same answer


def test_after_the_deadline_a_late_session_runs_no_seat(tmp_path: Path, monkeypatch) -> None:
    """Order 1: the runtime ends the turn, then gc finally runs the session program."""
    clock = FakeClock()
    rt = _runtime(tmp_path, FakeGc(), FakeManager(RUNNING), clock=clock, start_timeout=300.0)
    handle = _schedule(rt, tmp_path)
    clock.now = 301.0
    assert rt.observe(handle).status == "failed"

    assert _late_session(tmp_path, monkeypatch) == []


def test_a_session_that_starts_first_keeps_its_turn_past_the_deadline(
    tmp_path: Path, monkeypatch
) -> None:
    """Order 2: the session program takes the gate just before the deadline; its manager has not
    taken its lock yet. The turn stays running however late it gets."""
    clock = FakeClock()
    rt = _runtime(tmp_path, FakeGc(), FakeManager(RUNNING), clock=clock, start_timeout=300.0)
    handle = _schedule(rt, tmp_path)
    clock.now = 299.0
    assert rt.observe(handle).status == "running"

    assert _late_session(tmp_path, monkeypatch) != []
    clock.now = 10_000.0

    assert rt.observe(handle).status == "running"
    assert spool.read_gate(tmp_path / "spool", ALIAS)["state"] == spool.GATE_STARTED
    assert spool.read(tmp_path / "spool", ALIAS)["retired"] is False


def test_the_start_deadline_ends_a_turn_while_gc_is_down(tmp_path: Path, monkeypatch) -> None:
    """No gc answer is needed: the gate alone says nothing can start."""
    gc = FakeGc()
    clock = FakeClock()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING), clock=clock, start_timeout=300.0)
    handle = _schedule(rt, tmp_path)
    gc.fail_list = gc.fail_close = True
    clock.now = 300.0

    seen = rt.observe(handle)

    assert seen.status == "failed" and "gc could not list sessions" in seen.detail
    gc.fail_list = gc.fail_close = False  # gc comes back and starts the session after all
    assert _late_session(tmp_path, monkeypatch) == []


def test_a_zero_start_timeout_waits_for_ever(tmp_path: Path) -> None:
    clock = FakeClock()
    rt = _runtime(tmp_path, FakeGc(), FakeManager(RUNNING), clock=clock, start_timeout=0.0)
    handle = _schedule(rt, tmp_path)
    clock.now = 1e9

    assert rt.observe(handle).status == "running"
    assert spool.read_gate(tmp_path / "spool", ALIAS) is None


def test_a_live_manager_is_never_ended_by_the_deadline(tmp_path: Path) -> None:
    clock = FakeClock()
    rt = _runtime(
        tmp_path,
        FakeGc(),
        FakeManager(RUNNING),
        clock=clock,
        start_timeout=300.0,
        manager_running=Lock(running=True),
    )
    handle = _schedule(rt, tmp_path)
    clock.now = 1e9

    assert rt.observe(handle).status == "running"
    assert spool.read_gate(tmp_path / "spool", ALIAS) is None


def test_an_adopted_turn_counts_its_deadline_from_the_new_loop(tmp_path: Path) -> None:
    gc = FakeGc()
    first = _runtime(tmp_path, gc, FakeManager(RUNNING), start_timeout=300.0)
    handle = _schedule(first, tmp_path)
    clock = FakeClock()
    clock.now = 5_000.0
    second = _runtime(tmp_path, gc, FakeManager(RUNNING), clock=clock, start_timeout=300.0)

    assert second.observe(handle).status == "running"
    clock.now = 5_299.0
    assert second.observe(handle).status == "running"
    clock.now = 5_300.0
    assert second.observe(handle).status == "failed"


def test_a_manager_that_could_not_be_execd_ends_the_turn_with_its_reason(
    tmp_path: Path, monkeypatch
) -> None:
    from beadhive_gascity import session

    rt = _runtime(tmp_path, FakeGc(), FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)

    def broken_execve(path, argv, env):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(session.os, "execve", broken_execve)
    monkeypatch.setattr(session.subprocess, "Popen", lambda argv, **kw: None)
    monkeypatch.setattr(session, "RETIRE_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(session.os, "environ", {"GC_ALIAS": ALIAS})
    assert session.main(["--spool", str(tmp_path / "spool")]) == session.EXIT_NO_START

    seen = rt.observe(handle)

    assert seen.status == "failed"
    assert "could not start the seat manager" in seen.detail and "PermissionError" in seen.detail
    assert _late_session(tmp_path, monkeypatch) == []  # a relaunch runs nothing either


def test_a_vanished_session_nobody_started_cannot_start_later(tmp_path: Path, monkeypatch) -> None:
    """The session program refused (and closed its own session) or gc lost it: gone, gate free.
    Order 1: the runtime ends it, then a relaunch runs nothing."""
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)
    gc.open.clear()

    seen = rt.observe(handle)

    assert seen.status == "failed" and "refused or could not run" in seen.detail
    assert "[providers.bh-seat] command" in seen.detail
    assert _late_session(tmp_path, monkeypatch) == []


def test_a_vanished_session_whose_program_just_took_the_gate_stays_running(
    tmp_path: Path, monkeypatch
) -> None:
    """Order 2 of the same race: the session program wins the gate between gc's list and the
    runtime's end. The runtime loses the gate and the turn stays in flight."""
    gc = FakeGc()
    observer = FakeManager(RUNNING)
    rt = _runtime(tmp_path, gc, observer)
    handle = _schedule(rt, tmp_path)
    gc.open.clear()
    real_take = spool.take_gate

    def racing_take(spool_dir, alias, *, state, reason=""):
        if state == spool.GATE_ENDED:
            real_take(spool_dir, alias, state=spool.GATE_STARTED)  # the session program wins
        return real_take(spool_dir, alias, state=state, reason=reason)

    monkeypatch.setattr(spool, "take_gate", racing_take)
    seen = rt.observe(handle)
    monkeypatch.undo()

    assert seen.status == "running"
    assert spool.read(tmp_path / "spool", ALIAS)["retired"] is False


def test_a_cancel_that_cannot_reach_gc_still_stops_a_turn_that_never_started(
    tmp_path: Path, monkeypatch
) -> None:
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)
    gc.fail_list = gc.fail_close = True

    seen = rt.cancel(handle)

    assert seen.status == "failed" and seen.cancel_rung == "signal"
    assert "before a seat manager started" in seen.detail
    gc.fail_list = gc.fail_close = False  # gc returns and starts the session
    assert _late_session(tmp_path, monkeypatch) == []


def test_a_cancel_after_the_session_started_still_needs_its_stop_record(tmp_path: Path) -> None:
    """The other order: the session program took the gate first; gc is down, so the stop cannot
    be confirmed and cancel raises, keeping the turn in flight (bh-1kvun)."""
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)
    gc.fail_list = gc.fail_close = True

    with pytest.raises(RuntimeError, match="could not close"):
        rt.cancel(handle)
    # The tombstone went first, before the close was tried.
    assert spool.read(tmp_path / "spool", ALIAS)["retired"] is True
    assert rt.observe(handle).status == "running"


def test_a_failed_session_start_refused_only_with_the_gate_taken(
    tmp_path: Path, monkeypatch
) -> None:
    gc = FakeGc()
    gc.fail_new = True
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))

    with pytest.raises(ScheduleRefused):
        _schedule(rt, tmp_path)
    assert _late_session(tmp_path, monkeypatch) == []


def test_a_failed_session_start_whose_session_ran_anyway_keeps_the_turn(tmp_path: Path) -> None:
    """gc reported an error, but its session already took the gate: refusing would release a
    claim a seat is using, so schedule() returns the handle and observe() follows it."""
    gc = FakeGc()
    rt = _runtime(tmp_path, gc, FakeManager(RUNNING))
    real_gc = gc.__call__

    def new_then_fail(argv, timeout):
        if list(argv[1:3]) == ["session", "new"]:
            real_gc(argv, timeout)
            _started(tmp_path)
            return GcResult(1, "", "error: timed out waiting for the session\n")
        return real_gc(argv, timeout)

    rt._gc._run = new_then_fail

    handle = _schedule(rt, tmp_path)

    assert handle == RoleHandle(bead_id="gt-1", session_id=SESSION)
    assert rt.observe(handle).status == "running"


def test_factory_reads_the_start_timeout(tmp_path: Path) -> None:
    cfg = {"plugins": {"gascity": {"city_path": "/c", "start_timeout": 45}}}
    assert make_runtime(cfg, None).start_timeout == 45.0
    assert make_runtime({"plugins": {"gascity": {"city_path": "/c"}}}, None).start_timeout == 300.0


# ---- a started gate ends a turn only with its process certainly gone (bh-u7ywc3 review) -----


def _gone_runtime(tmp_path: Path, gc: FakeGc, answer: dict, **kw) -> GasCityRuntime:
    seen: list[dict] = []

    def process_gone(gate: dict) -> bool:
        seen.append(gate)
        return answer["gone"]

    rt = _runtime(tmp_path, gc, FakeManager(RUNNING), process_gone=process_gone, **kw)
    rt.checked = seen  # type: ignore[attr-defined]
    return rt


def test_a_started_session_gc_no_longer_lists_stays_running_while_its_process_lives(
    tmp_path: Path,
) -> None:
    """The reviewer's reproduction: the session program won the gate and exec'd; the manager
    is still loading config (no lock yet) and gc no longer lists the session."""
    gc = FakeGc()
    rt = _gone_runtime(tmp_path, gc, {"gone": False})
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)
    gc.open.clear()

    for _ in range(3):
        assert rt.observe(handle).status == "running"
    assert rt.checked[-1]["pid"] == os.getpid()  # the gate's own pid is what is checked
    assert spool.read(tmp_path / "spool", ALIAS)["retired"] is False


def test_a_started_session_whose_process_died_before_the_lock_ends(
    tmp_path: Path, monkeypatch
) -> None:
    """The reviewer's item 2: gc still lists the session, the cap is off, the manager died after
    the gate and before the lock. Its process gone and nothing recorded, the turn ends, and a
    relaunched pane loses the gate."""
    gc = FakeGc()
    rt = _gone_runtime(tmp_path, gc, {"gone": True}, start_timeout=0.0)
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)

    seen = rt.observe(handle)

    assert seen.status == "failed"
    assert f"pid {os.getpid()}" in seen.detail and "exited before it started a seat" in seen.detail
    assert ALIAS not in gc.open
    assert spool.read(tmp_path / "spool", ALIAS)["retired"] is True
    assert _late_session(tmp_path, monkeypatch) == []


def test_a_gone_process_with_a_started_marker_is_left_to_the_managers_records(
    tmp_path: Path,
) -> None:
    """A seat could have been started: the manager's records decide (observe_session writes the
    crash record), never the gate's pid."""
    rt = _gone_runtime(tmp_path, FakeGc(), {"gone": True}, manager_records=lambda sid, **kw: True)
    handle = _schedule(rt, tmp_path)
    _started(tmp_path)

    assert rt.observe(handle).status == "running"  # FakeManager stands in for the records
    assert rt.checked == []


def _gate(**fields) -> dict:
    return {"state": spool.GATE_STARTED, "pid": os.getpid(), "host": spool.host_id(), **fields}


def test_process_gone_is_false_whenever_it_is_unsure(monkeypatch) -> None:
    assert spool.process_gone(_gate()) is False  # alive: this process
    assert spool.process_gone(_gate(host="elsewhere|boot|pid:[1]")) is False
    assert spool.process_gone(_gate(host=None)) is False
    for pid in (None, "123", True, 0, 1, -5):
        assert spool.process_gone(_gate(pid=pid)) is False

    def not_ours(pid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(spool.os, "kill", not_ours)
    assert spool.process_gone(_gate(pid=99999)) is False
    monkeypatch.undo()
    monkeypatch.setattr(spool, "host_id", lambda: None)  # not Linux, or no /proc
    assert spool.process_gone(_gate(host=None)) is False


@pytest.mark.skipif(spool.host_id() is None, reason="needs /proc (Linux)")
def test_process_gone_against_a_real_child_alive_zombie_and_reaped() -> None:
    """No timing: the child blocks on its stdin until we close it, waitid(WNOWAIT) waits for its
    exit without reaping it (a zombie), and wait() reaps it."""
    import subprocess
    import sys

    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
    )
    gate = _gate(pid=child.pid)
    try:
        assert spool.process_gone(gate) is False  # alive
        child.stdin.close()
        os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        assert spool._zombie(child.pid) is True
        assert spool.process_gone(gate) is True  # exited, not yet reaped
    finally:
        child.wait()
    assert spool.process_gone(gate) is True  # reaped: the pid no longer exists
    # (a later reuse of that pid by a live process of ours would answer False: in flight)


def test_the_gate_records_where_its_pid_means_something(tmp_path: Path) -> None:
    won, doc = spool.take_gate(tmp_path, ALIAS, state=spool.GATE_STARTED)
    assert won and doc["pid"] == os.getpid() and doc["host"] == spool.host_id()
    assert spool.read_gate(tmp_path, ALIAS)["host"] == spool.host_id()


def test_check_launch_refuses_a_spool_without_hard_links(tmp_path: Path, monkeypatch) -> None:
    def no_links(src, dst, **kw):
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(spool.os, "link", no_links)
    rt = _runtime(tmp_path, FakeGc(), FakeManager())

    refusal = rt.check_launch("developer")

    assert refusal is not None and "refused a hard link" in refusal
    assert not [p for p in (tmp_path / "spool").iterdir()]  # the probe left nothing behind


def test_check_launch_link_probe_passes_and_cleans_up(tmp_path: Path) -> None:
    spool.check_links(tmp_path / "spool")
    assert list((tmp_path / "spool").iterdir()) == []
