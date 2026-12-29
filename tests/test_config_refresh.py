"""The host daemon's side of the config refresh (bh-73lptm): the loop, its child and the hidden
verb. What the refresh does to the entry is pinned in ``test_config_load_cache.py``. No test
waits on time: the loop's waits are recorded, and a child's life is followed by its pipes."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading

import pytest

from beadhive import cli_entrypoint, config_refresh
from beadhive.config_refresh import (
    FAILED,
    NOT_APPLICABLE,
    NOT_WRITTEN,
    WRITTEN,
    Child,
    ConfigRefresher,
    ConfigRefreshLoop,
    Result,
)

NOW = 1_000.0


def _refresher(*results: Result) -> ConfigRefresher:
    pending = list(results)
    return ConfigRefresher(lambda: pending.pop(0), clock=lambda: NOW)


def test_the_next_refresh_starts_before_the_entry_runs_out():
    refresher = _refresher(Result(WRITTEN, NOW + 30), Result(WRITTEN, NOW + 1))
    assert refresher.step() == 30 - config_refresh.LEAD_S
    assert refresher.step() == config_refresh.MIN_DELAY_S


def test_failures_back_off_to_the_limit_and_log_only_the_changes(caplog):
    caplog.set_level(logging.INFO, logger="beadhive.config_refresh")
    refresher = _refresher(*[Result(FAILED)] * 6, Result(WRITTEN, NOW + 30), Result(FAILED))
    assert [refresher.step() for _ in range(6)] == [20, 40, 80, 160, 300, 300]
    assert refresher.step() == 20
    assert refresher.step() == 20
    assert [record.levelname for record in caplog.records] == ["WARNING", "INFO", "WARNING"]


def test_a_read_that_wrote_nothing_is_retried_once_at_once():
    refresher = _refresher(Result(NOT_WRITTEN), Result(NOT_WRITTEN), Result(NOT_WRITTEN))
    assert [refresher.step() for _ in range(3)] == [config_refresh.RETRY_UNWRITTEN_S, 20, 40]


@pytest.mark.parametrize("code", [NOT_APPLICABLE, 2])  # 2: an older bh without the verb
def test_a_host_with_nothing_to_refresh_is_asked_rarely_and_told_once(code, caplog):
    caplog.set_level(logging.INFO, logger="beadhive.config_refresh")
    refresher = _refresher(Result(code), Result(code))
    assert [refresher.step(), refresher.step()] == [config_refresh.MAX_DELAY_S] * 2
    assert [record.levelname for record in caplog.records] == ["INFO"]


def test_the_loop_ends_when_told_to_stop():
    refresher = _refresher(Result(WRITTEN, NOW + 30))
    waits: list[float] = []

    def wait(delay: float) -> bool:
        waits.append(delay)
        return delay > 0

    refresher.run(wait)
    assert waits == [0, 30 - config_refresh.LEAD_S]


def test_the_child_environment_is_the_allow_list():
    daemon = {
        "HOME": "/home/login",
        "PATH": "/usr/bin",
        "BH_HOME": "/daemon/home",
        "BH_CONFIG": "/daemon/config.yaml",
        "BH_HQ_ROUTE": "api",
        "BH_UNIT_BIN_DIR": "/bin",
        "PLANTED_TOKEN": "dummy",
        "PYTHONPATH": "/elsewhere",
    }
    assert config_refresh.child_environment(daemon) == {"HOME": "/home/login", "PATH": "/usr/bin"}


def _script(code: str, **kwargs) -> Child:
    return Child(lambda: [sys.executable, "-I", "-c", code], **kwargs)


def test_the_child_gets_only_the_listed_variables(tmp_path):
    code = (
        "import os,sys;"
        "sys.exit(0 if 'PLANTED_TOKEN' not in os.environ and 'BH_HOME' not in os.environ else 1)"
    )
    environ = {"HOME": str(tmp_path), "PLANTED_TOKEN": "dummy", "BH_HOME": "x"}
    # Exit 0 without a status line is a failure, so the check reads the code through 4.
    child = _script(code.replace("0 if", "4 if"), environ=environ)
    assert child() == Result(NOT_WRITTEN)


def test_a_written_status_line_carries_the_validity():
    code = "print('noise'); print('config-refresh: written 1234.500')"
    assert _script(code)() == Result(WRITTEN, 1234.5)
    assert _script("print('config-refresh: written')")() == Result(FAILED)


def test_a_child_past_its_limit_is_killed():
    assert _script("import time; time.sleep(600)", timeout_s=0)() == Result(FAILED)


def test_stopping_kills_the_child_and_its_own_children(tmp_path):
    """The grandchild holds the child's stdout: the call returns only once both are dead."""
    ready = tmp_path / "ready"
    os.mkfifo(ready)
    child = Child(lambda: ["sh", "-c", f"sleep 600 & echo up > {ready}; wait"], timeout_s=600)
    results: list[Result] = []
    worker = threading.Thread(target=lambda: results.append(child()))
    worker.start()
    with ready.open() as handle:
        assert handle.readline() == "up\n"
    child.stop()
    worker.join()
    assert results[0].code < 0
    assert child() == Result(FAILED)  # none is started after a stop


def test_the_component_stops_its_child_and_thread_on_shutdown():
    refreshed = threading.Event()
    stopped: list[bool] = []

    class Recorded(Child):
        def stop(self) -> None:
            stopped.append(True)

    def refresh() -> Result:
        refreshed.set()
        return Result(NOT_APPLICABLE)

    loop = ConfigRefreshLoop(Recorded(), ConfigRefresher(refresh))

    async def run() -> None:
        async with loop.component().lifespan(None):
            await asyncio.to_thread(refreshed.wait)

    asyncio.run(run())  # returns although the loop's next wait is MAX_DELAY_S
    assert stopped == [True]


def test_the_child_runs_the_stable_bh_entry(monkeypatch, tmp_path):
    monkeypatch.setenv("BH_UNIT_BIN_DIR", str(tmp_path))
    assert config_refresh.refresh_argv() == [str(tmp_path / "bh"), config_refresh.VERB]


def test_the_hidden_verb_is_selected_from_raw_argv(monkeypatch):
    ran = []
    monkeypatch.setattr(config_refresh, "run_refresh", lambda command: ran.append(command) or 3)
    monkeypatch.setattr(sys, "argv", ["bh", config_refresh.VERB])
    with pytest.raises(SystemExit) as exit_:
        cli_entrypoint.main()
    assert exit_.value.code == 3 and ran == [cli_entrypoint.main]
    assert cli_entrypoint._CONFIG_REFRESH_VERB == config_refresh.VERB
