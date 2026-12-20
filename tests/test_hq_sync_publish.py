"""hq.sync: the host daemon publishes HQ's Beads state on a timer (bh-8fdm2h).

Time is a fake clock; nothing waits on real time. The lock test blocks on a held flock with an
event, never a sleep.
"""

from __future__ import annotations

import fcntl
import json
import subprocess
import threading
import types
from pathlib import Path

import pytest
from pydantic import ValidationError

from beadhive import engine, hive_sync_loop, hive_sync_settings, hive_sync_state, state_push
from beadhive.hive_sync_loop import HQ, MAIN, Route, SyncHive, SyncLoop
from beadhive.modules.config.contracts import BeadhiveConfig, HqSyncConfig

_BOUND = 60.0  # a hang guard, never a timing assertion
_CFG = {"hq": {"sync": {"enabled": True, "interval": "10m", "retry_backoff": "30s..10m"}}}


def _result(code: int) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["bd"], code, "", "" if code == 0 else "refused\n")


def test_the_defaults_are_off_and_configurable():
    sync = BeadhiveConfig.model_validate({}).hq.sync
    assert (sync.enabled, sync.interval, sync.retry_backoff) == (False, "10m", "30s..10m")
    off = hive_sync_settings.for_hq({})
    assert not off.push_enabled and off.push_interval_s == 600.0
    on = hive_sync_settings.for_hq({"hq": {"sync": {"enabled": True, "interval": "2m"}}})
    assert on.push_enabled and on.push_interval_s == 120.0 and not on.pull_enabled
    assert hive_sync_loop.configured({}) is False
    assert hive_sync_loop.configured(_CFG) is True


@pytest.mark.parametrize("bad", [{"interval": "0s"}, {"retry_backoff": "10m..30s"}, {"x": 1}])
def test_bad_values_are_refused(bad):
    with pytest.raises(ValidationError):
        HqSyncConfig.model_validate(bad)


def test_the_loop_serves_hq_only_with_a_local_store_and_the_key_on(tmp_path, monkeypatch):
    from beadhive import config

    monkeypatch.setattr(config, "hq_dir", lambda: tmp_path / "hq")
    assert hive_sync_loop.live_hq(_CFG) is None  # no store here
    (tmp_path / "hq" / ".beads").mkdir(parents=True)
    member = hive_sync_loop.live_hq(_CFG)
    assert member is not None and member.hive == HQ and member.hive_dir == tmp_path / "hq"
    assert hive_sync_loop.live_hq({}) is None  # key off
    assert hive_sync_loop.live_route(member) == Route(MAIN, MAIN)


def _loop(tmp_path, pushes, *, ok):
    now = {"t": 1_000_000.0}
    hq = SyncHive(HQ, tmp_path / "hq", hive_sync_settings.for_hq(_CFG))

    def push(hive, route):
        pushes.append(hive.hive)
        return _result(0 if ok[0] else 1)

    loop = SyncLoop(
        hives=lambda: [hq],
        route=lambda _h: Route(MAIN, MAIN),
        pending=lambda _h, _r: 3,
        push=push,
        pull=lambda _h: _result(0),
        merge_frames=lambda _h: [],
        clock=lambda: now["t"],
        state_path=tmp_path / "state.json",
    )
    return loop, now


def test_hq_is_pushed_within_the_interval_and_backs_off_after_a_failure(tmp_path):
    pushes: list[str] = []
    ok = [False]
    loop, now = _loop(tmp_path, pushes, ok=ok)
    loop.tick()  # a write is pending and the timer is due: the push runs and fails
    assert pushes == [HQ]
    record = hive_sync_state.recorded(HQ, path=loop.state_path)
    assert record.failures == 1 and record.next_retry_at == now["t"] + 30.0
    now["t"] += 10.0
    loop.tick()
    assert pushes == [HQ]  # still backing off
    now["t"] += 30.0
    ok[0] = True
    loop.tick()  # backoff over: the retry lands
    assert pushes == [HQ, HQ]
    assert hive_sync_state.recorded(HQ, path=loop.state_path).failures == 0
    now["t"] += 599.0
    loop.tick()
    assert pushes == [HQ, HQ]  # the next push waits out the interval
    now["t"] += 1.0
    loop.tick()
    assert pushes == [HQ, HQ, HQ]


def test_live_push_marks_the_store_unpushed_and_goes_through_push_state(tmp_path, monkeypatch):
    seen = []

    class Fake:
        def push_state(self, cwd, **kwargs):
            seen.append((str(cwd), kwargs.get("message")))
            return _result(1)  # a failed push leaves the marker

    monkeypatch.setattr(hive_sync_loop, "_engine", lambda: Fake())
    hq_dir = tmp_path / "hq"
    (hq_dir / ".beads").mkdir(parents=True)
    (hq_dir / ".beads" / "metadata.json").write_text(
        json.dumps({"dolt_mode": "server", "dolt_server_database": "hq"})
    )
    result = hive_sync_loop.live_push(SyncHive(HQ, hq_dir, hive_sync_settings.for_hq(_CFG)), None)
    assert result.returncode == 1 and seen == [(str(hq_dir), "bh: hq.sync auto-push")]
    marker = state_push.flush_marker(state_push.store_key(hq_dir))
    assert json.loads(marker.read_text())["hive"] == HQ  # what `bh doctor` reads as pending


def test_the_timed_push_and_a_manual_hq_push_wait_for_one_store_lock(tmp_path, monkeypatch):
    real = fcntl.flock
    waiting = threading.Event()

    def flock(fd, op):
        if op == fcntl.LOCK_EX:
            try:
                real(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                waiting.set()
                real(fd, fcntl.LOCK_EX)
            return None
        return real(fd, op)

    monkeypatch.setattr(
        state_push,
        "fcntl",
        types.SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB),
    )
    pushed: list[str] = []
    monkeypatch.setattr(
        engine.BdEngine,
        "_push_state_locked",
        lambda self, cwd, *a, **k: pushed.append(str(cwd)) or _result(0),
    )
    monkeypatch.setattr(engine, "_forward_noop", lambda *a, **k: None)
    hq_dir = Path(tmp_path / "hq")
    (hq_dir / ".beads").mkdir(parents=True)
    (hq_dir / ".beads" / "metadata.json").write_text(
        json.dumps({"dolt_mode": "server", "dolt_server_database": "hq"})
    )
    holding, release = threading.Event(), threading.Event()

    def hold():  # a push of HQ's store (a manual `bh hq push`) in flight
        with state_push.store_lock(str(hq_dir)):
            holding.set()
            assert release.wait(_BOUND)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(_BOUND)
    member = SyncHive(HQ, hq_dir, hive_sync_settings.for_hq(_CFG))
    monkeypatch.setattr(hive_sync_loop, "_engine", lambda: engine.BdEngine())
    timed = threading.Thread(target=lambda: hive_sync_loop.live_push(member, Route(MAIN, MAIN)))
    timed.start()
    assert waiting.wait(_BOUND)  # the timed push is blocked on the store lock
    assert pushed == []
    release.set()
    holder.join(_BOUND)
    timed.join(_BOUND)
    assert pushed == [str(hq_dir)]  # it ran once, after the holder let go
