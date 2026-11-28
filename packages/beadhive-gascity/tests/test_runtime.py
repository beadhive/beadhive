"""The gascity runtime against a scripted `gc` and a scripted seat manager: no gc, no tmux."""

from __future__ import annotations

import json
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
    clock = FakeClock()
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

    assert rt.cancel(handle) == killed
    assert "session close" in gc.verbs()


def test_cancel_of_a_finished_turn_reports_exited(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, FakeGc(), FakeManager(DONE))
    handle = _schedule(rt, tmp_path)

    assert rt.cancel(handle).cancel_rung == "exited"


def test_cancel_without_a_record_gives_up_after_its_bound(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, FakeGc(), FakeManager(RUNNING))
    handle = _schedule(rt, tmp_path)

    seen = rt.cancel(handle)

    assert seen.status == "failed" and seen.cancel_rung == "signal"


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
