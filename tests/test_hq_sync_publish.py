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

from beadhive import (
    engine,
    guard,
    hive_sync_loop,
    hive_sync_settings,
    hive_sync_state,
    state_push,
    sync_remote,
)
from beadhive.hive_sync_loop import HQ, MAIN, NONE, Route, SyncHive, SyncLoop
from beadhive.hive_sync_state import Status
from beadhive.host_lease_contracts import HostLease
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


# =============================================================================================
# HQ's writer fence (bh-glo8e3.3): only the holder of HQ's writer authority pushes HQ's main
# =============================================================================================

_HQ_ENTRY = {"provider": "local", "org": "factory", "repo": "hq", "prefix": "hq", "kind": "hq"}
_HQ_CFG = {**_CFG, "managed_repos": [_HQ_ENTRY]}
_THIS_HOST = "host-a"


def _lease(holder: str) -> HostLease:
    return HostLease(holder, holder, 7, "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")


class _Engine:
    """Records every :meth:`Engine.push_state` it is asked for."""

    def __init__(self):
        self.pushes: list[str] = []

    def push_state(self, cwd, **_kwargs):
        self.pushes.append(str(cwd))
        return _result(0)


@pytest.fixture
def hq_fence(tmp_path, monkeypatch):
    """A disposable HQ store on this host, the hq.sync key on, a ``kind=hq`` entry registered,
    and the guard's two fence reads (``bh_writer``, host lease) under the test's control. The
    reads record the entry they were handed, so the test can see HQ's own entry was asked."""
    monkeypatch.setenv("BH_HOME", str(tmp_path / "home"))
    hq_dir = tmp_path / "hq"
    (hq_dir / ".beads").mkdir(parents=True)
    (hq_dir / ".beads" / "metadata.json").write_text(
        json.dumps({"dolt_mode": "server", "dolt_server_database": "hq"})
    )
    cfg = {"value": _HQ_CFG}
    monkeypatch.setattr(
        hive_sync_loop,
        "_settings_port",
        lambda: types.SimpleNamespace(load=lambda: cfg["value"], hq_dir=lambda: hq_dir),
    )
    fence = types.SimpleNamespace(writer=None, lease=None, asked=[], cfg=cfg, dir=hq_dir)

    def writer_state(hive="", *, cfg=None, hive_dir=None, entry=None):
        fence.asked.append(("writer", entry, hive_dir))
        if isinstance(fence.writer, Exception):
            raise fence.writer
        return None if fence.writer is None else ("hq", _THIS_HOST, fence.writer)

    def primary_state(hive="", *, cfg=None, hive_dir=None, entry=None):
        fence.asked.append(("lease", entry, hive_dir))
        return None if fence.lease is None else ("hq", _THIS_HOST, fence.lease)

    monkeypatch.setattr(guard, "writer_state", writer_state)
    monkeypatch.setattr(guard, "primary_state", primary_state)
    fake = _Engine()
    monkeypatch.setattr(hive_sync_loop, "_engine", lambda: fake)
    fence.engine = fake
    return fence


def _live_loop(tmp_path, now):
    return SyncLoop(
        hives=hive_sync_loop.live_members,
        route=hive_sync_loop.live_route,
        pending=lambda _h, _r: 3,
        push=hive_sync_loop.live_push,
        pull=lambda _h: _result(0),
        merge_frames=lambda _h: [],
        clock=lambda: now["t"],
        state_path=tmp_path / "state.json",
    )


def _marker(hq_dir: Path) -> Path:
    return state_push.flush_marker(state_push.store_key(hq_dir))


@pytest.mark.parametrize("holder", ["lease", "writer", "single-host"])
def test_the_holder_of_hqs_writer_authority_pushes_hqs_main(tmp_path, hq_fence, holder):
    if holder == "lease":
        hq_fence.lease = _lease(_THIS_HOST)
    elif holder == "writer":
        hq_fence.writer = types.SimpleNamespace(frame=_THIS_HOST, epoch=7)
    member = hive_sync_loop.live_hq(_HQ_CFG)
    assert member is not None
    assert hive_sync_loop.live_route(member) == Route(MAIN, MAIN)
    assert ("writer", _HQ_ENTRY, hq_fence.dir) in hq_fence.asked  # HQ's own entry, not a dir guess
    now = {"t": 1_000_000.0}
    loop = _live_loop(tmp_path, now)
    loop.tick()
    assert hq_fence.engine.pushes == [str(hq_fence.dir)]
    push = hive_sync_state.recorded(HQ, path=loop.state_path).push
    assert push.status == Status.OK and push.target == MAIN
    assert _marker(hq_fence.dir).exists()  # the holder's publish notes the store, as before


@pytest.mark.parametrize(
    ("writer", "lease", "fence"),
    [
        (None, _lease("host-b"), "host lease"),
        (types.SimpleNamespace(frame="host-b", epoch=8), None, "in-data bh_writer"),
    ],
)
def test_another_holder_means_no_push_a_named_reason_and_no_marker(
    tmp_path, hq_fence, writer, lease, fence
):
    hq_fence.writer, hq_fence.lease = writer, lease
    member = hive_sync_loop.live_hq(_HQ_CFG)
    route = hive_sync_loop.live_route(member)
    assert route.kind == NONE and f"host-b holds HQ's {fence}" in route.reason
    assert f"this host is {_THIS_HOST}" in route.reason
    now = {"t": 1_000_000.0}
    loop = _live_loop(tmp_path, now)
    for _ in range(3):
        loop.tick()
        now["t"] += 700.0  # well past the interval and any backoff
    assert hq_fence.engine.pushes == []
    record = hive_sync_state.recorded(HQ, path=loop.state_path)
    assert record.push.status == Status.SKIPPED and "host-b" in record.push.error
    assert record.failures == 0 and record.next_retry_at is None  # no retries
    assert not _marker(hq_fence.dir).exists()  # no flush-pending marker left


def test_a_released_hq_lease_names_nobody_and_pushes_nothing(hq_fence):
    hq_fence.lease = _lease("")  # a tombstone
    route = hive_sync_loop.live_route(hive_sync_loop.live_hq(_HQ_CFG))
    assert route.kind == NONE and "no host holds HQ's host lease" in route.reason


@pytest.mark.parametrize("unreadable", ["writer", "unregistered", "config"])
def test_unreadable_hq_authority_fails_closed(tmp_path, hq_fence, monkeypatch, unreadable):
    member = hive_sync_loop.live_hq(_HQ_CFG)
    if unreadable == "writer":
        hq_fence.writer = guard.WriterUnreadable("hq: cannot read the local bh_writer: boom")
    elif unreadable == "unregistered":
        hq_fence.cfg["value"] = _CFG  # hq.sync on, but no kind=hq entry
    route = hive_sync_loop.live_route(member)
    if unreadable == "config":

        def load():
            raise ValueError("config unreadable")

        monkeypatch.setattr(
            hive_sync_loop,
            "_settings_port",
            lambda: types.SimpleNamespace(load=load, hq_dir=lambda: hq_fence.dir),
        )
        route = hive_sync_loop.live_route(member)
    assert route.kind == NONE and route.reason.startswith("cannot decide who writes HQ")
    now = {"t": 1_000_000.0}
    loop = _live_loop(tmp_path, now)
    loop.hives = lambda: [member]
    loop.tick()
    assert hq_fence.engine.pushes == []
    record = hive_sync_state.recorded(HQ, path=loop.state_path)
    assert record.push.status == Status.SKIPPED and record.push.error == route.reason
    assert not _marker(hq_fence.dir).exists()


def test_live_push_never_publishes_hq_off_a_main_route(hq_fence):
    member = hive_sync_loop.live_hq(_HQ_CFG)
    with pytest.raises(RuntimeError, match="not pushed from this host"):
        hive_sync_loop.live_push(member, Route(NONE, reason="host-b holds it"))
    assert hq_fence.engine.pushes == [] and not _marker(hq_fence.dir).exists()


def test_the_timed_hq_push_takes_the_same_fenced_path_as_sync_remotes_push(tmp_path, monkeypatch):
    """`bh hive sync remotes <hq> --push` and the timer both publish HQ's store through
    :meth:`Engine.push_state` (whose managed preflight reserves the epoch fence), with no
    ``force`` and no bypass of their own."""
    monkeypatch.setenv("BH_HOME", str(tmp_path / "home"))
    calls: list[tuple[str, bool]] = []

    def push_state(self, cwd, actor="", message="", *, remote="", force=False, **_kw):
        calls.append((str(cwd), force))
        return _result(0)

    monkeypatch.setattr(engine.BdEngine, "push_state", push_state)
    monkeypatch.setattr(engine, "get_engine", lambda _cfg=None: engine.BdEngine())
    monkeypatch.setattr(hive_sync_loop, "_engine", lambda: engine.BdEngine())
    hq_dir = tmp_path / "hq"
    (hq_dir / ".beads").mkdir(parents=True)
    ok, _reason = sync_remote._push_dolt_state({}, hq_dir)
    member = SyncHive(HQ, hq_dir, hive_sync_settings.for_hq(_CFG))
    timed = hive_sync_loop.live_push(member, Route(MAIN, MAIN))
    assert ok and timed.returncode == 0
    assert calls == [(str(hq_dir), False), (str(hq_dir), False)]
