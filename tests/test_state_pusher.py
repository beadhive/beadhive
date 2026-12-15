"""The hive.sync loop as the single pusher per store (``hive.sync.single_pusher``, bh-kptl2v).

Every test drives a fake bd (a recording engine whose push fails the test when a verb calls it)
and a fake clock: the loop's timer, its backoff and every ``--wait`` advance the clock explicitly
and tick the loop, so nothing here sleeps or depends on real time. State lives in ``tmp_path``.
"""

from __future__ import annotations

import datetime
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from pydantic import ValidationError
from typer.testing import CliRunner

from beadhive import (
    engine,
    hive_sync_settings,
    hive_sync_state,
    host_cli,
    registry,
    state_push,
    state_pusher,
    state_unpublished,
    sync_remote,
    work,
    work_close,
    work_merge,
)
from beadhive.hive_sync_loop import MAIN, NONE, Route, SyncHive, SyncLoop
from beadhive.modules.config.contracts import BeadhiveConfig, HiveSyncConfig, HiveSyncOverride

pytestmark = pytest.mark.reads_repo(paths=["justfile"])

ROOT = Path(__file__).resolve().parents[1]
JUSTFILE = ROOT / "justfile"


class Clock:
    """Moves only when told to."""

    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _ok() -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["bd"], 0, "", "")


class FakeBd:
    """The engine a verb sees: commits count as pending, a verb's push fails the test. The
    loop's push (``push``) is the only one that may run; it lands every pending commit."""

    def __init__(self, *, alive: bool = True):
        self.alive = alive
        self.commits: list[str] = []
        self.pending = 0
        self.pushes = 0

    def commit_state(self, cwd, actor="", message=""):
        self.commits.append(message)
        self.pending += 1
        return _ok()

    def push_state(self, *_a, **_k):  # a verb never pushes with the key on
        pytest.fail("a verb pushed with hive.sync.single_pusher on")

    def loop_push(self, _hive, _route):
        self.pushes += 1
        if not self.alive:
            return subprocess.CompletedProcess(["bd"], 1, "", "fatal: remote unreachable\n")
        self.pending = 0
        return _ok()


ENTRY = {"prefix": "fx", "hive": {"sync": {"single_pusher": True}}}
CFG = {"managed_repos": [ENTRY]}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A pusher hive at ``tmp_path/hive`` with a fake bd, a fake clock, the loop over it and
    every record under ``tmp_path``."""
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    hive_dir = tmp_path / "hive"
    hive_dir.mkdir()
    bd = FakeBd()
    clock = Clock()
    monkeypatch.setattr(engine, "get_engine", lambda cfg=None: bd)
    monkeypatch.setattr(engine, "forwarded", lambda cwd: False)
    monkeypatch.setattr(registry, "entry_for_dir", lambda cfg, path: ENTRY)
    monkeypatch.setattr(registry, "hive_dir", lambda entry: hive_dir)  # the checkout here
    monkeypatch.setattr(state_push, "store_key", lambda cwd: "storekey0000")
    state_path = tmp_path / "state" / "hive-sync.json"
    settings = hive_sync_settings.for_entry(ENTRY, CFG)
    hive = SyncHive("fx", hive_dir, settings)
    route = {"now": Route(MAIN, MAIN)}
    loop = SyncLoop(
        hives=lambda: [hive],
        route=lambda _h: route["now"],
        pending=lambda _h, _r: bd.pending,
        push=bd.loop_push,
        pull=lambda _h: _ok(),
        merge_frames=lambda _h: [],
        clock=clock,
        state_path=state_path,
        settled=lambda h, at: state_push.settle_unpushed(state_push.store_key(h.hive_dir), at),
    )

    def sleep(seconds: float) -> None:
        clock.advance(seconds)
        loop.tick()

    return SimpleNamespace(
        hive_dir=hive_dir,
        bd=bd,
        clock=clock,
        loop=loop,
        route=route,
        settings=settings,
        state_path=state_path,
        sleep=sleep,
        echoed=[],
    )


def _verb(world, message: str, *, immediate: bool = False) -> bool:
    return state_pusher.hand_off(
        CFG,
        world.hive_dir,
        "dev/test",
        message,
        immediate=immediate,
        echo=lambda line, err=False: world.echoed.append(line),
        now=world.clock,
        state_path=world.state_path,
    )


def _flush(world, **kwargs):
    return state_pusher.flush(
        CFG,
        world.hive_dir,
        sleep=world.sleep,
        clock=world.clock,
        now=world.clock,
        state_path=world.state_path,
        **kwargs,
    )


# =============================================================================================
# Configuration: the opt-in key, the 10-minute default, max_pending, validation
# =============================================================================================


def test_the_key_is_opt_in_and_off_by_default():
    assert BeadhiveConfig.model_validate({}).hive.sync.single_pusher is False
    settings = hive_sync_settings.resolve({})
    assert settings.single_pusher is False
    assert settings.push_enabled is False
    assert settings.push_interval_s == 300.0


def test_on_it_implies_auto_push_and_an_unset_interval_is_ten_minutes():
    settings = hive_sync_settings.resolve({"single_pusher": True})
    assert (settings.single_pusher, settings.push_enabled, settings.active) == (True, True, True)
    assert settings.push_interval_s == 600.0
    assert settings.max_pending == 50
    assert (settings.backoff_first_s, settings.backoff_cap_s) == (30.0, 600.0)


def test_interval_and_max_pending_are_configurable_per_fleet_and_per_hive():
    fleet = {"single_pusher": True, "auto_push": {"interval": "15m", "max_pending": 7}}
    assert hive_sync_settings.resolve(fleet).push_interval_s == 900.0
    assert hive_sync_settings.resolve(fleet).max_pending == 7
    own = {"auto_push": {"interval": "20m", "max_pending": 3}}
    merged = hive_sync_settings.resolve(fleet, own)
    assert (merged.push_interval_s, merged.max_pending) == (1200.0, 3)
    assert hive_sync_settings.resolve({}, {"single_pusher": True}).single_pusher is True
    assert hive_sync_settings.resolve({"single_pusher": True}, {"single_pusher": False}) == (
        hive_sync_settings.resolve({})
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"auto_push": {"interval": "0s"}},
        {"auto_push": {"interval": "soon"}},
        {"auto_push": {"max_pending": 0}},
        {"single_pusher": "sometimes"},
    ],
)
def test_bad_values_are_refused_at_both_layers(bad):
    with pytest.raises(ValidationError):
        HiveSyncConfig.model_validate(bad)
    with pytest.raises(ValidationError):
        HiveSyncOverride.model_validate(bad)


def test_the_banner_threshold_follows_the_pusher_interval():
    assert state_unpublished.threshold_seconds({"hive": {"sync": {"single_pusher": True}}}) == (
        1200.0
    )
    assert state_unpublished.threshold_seconds({}) == 600.0


def test_the_banner_threshold_honours_a_hive_level_pusher_key():
    """A hive with the key on in its own hive.sync waits for its own 10 m timer, so the banner
    may not fire before two of them; a hive without it, or a non-pusher interval, changes
    nothing (key off stays byte-identical)."""
    pusher = {"prefix": "fx", "hive": {"sync": {"single_pusher": True}}}
    assert state_unpublished.threshold_seconds({"managed_repos": [pusher]}) == 1200.0
    slow = {
        "prefix": "fy",
        "hive": {"sync": {"single_pusher": True, "auto_push": {"interval": "30m"}}},
    }
    assert state_unpublished.threshold_seconds({"managed_repos": [pusher, slow]}) == 3600.0
    plain = {"prefix": "fz", "hive": {"sync": {"auto_push": {"interval": "30m"}}}}
    assert state_unpublished.threshold_seconds({"managed_repos": [plain]}) == 600.0
    off = {"prefix": "fw", "hive": {"sync": {"single_pusher": False}}}
    fleet_on = {"hive": {"sync": {"single_pusher": True}}, "managed_repos": [off]}
    assert state_unpublished.threshold_seconds(fleet_on) == 1200.0
    # the fleet key on, the hive overriding only its interval: still a pusher hive
    slower = {"prefix": "fv", "hive": {"sync": {"auto_push": {"interval": "30m"}}}}
    fleet_slower = {"hive": {"sync": {"single_pusher": True}}, "managed_repos": [slower]}
    assert state_unpublished.threshold_seconds(fleet_slower) == 3600.0


# =============================================================================================
# Key on: verbs commit, mark, request and return; N verbs in one interval are one push
# =============================================================================================


def test_n_verbs_inside_one_interval_produce_one_push_and_never_wait(world):
    """The timer runs from the last push attempt: the first commit after a quiet spell is
    pushed at the next pending count (at most a minute), and every verb after it inside the
    interval rides the next timer push."""
    world.loop.tick()  # the loop's first pass: nothing pending, nothing pushed
    _verb(world, "assign fx-0")
    world.sleep(60.0)
    assert world.bd.pushes == 1  # the push that starts the interval
    for n in range(1, 6):
        assert _verb(world, f"assign fx-{n}") is True  # returns at once, no push
        assert world.bd.pushes == 1
        world.sleep(100.0)  # 5 verbs over 500 s: inside one 600 s interval
    assert world.bd.commits == [f"assign fx-{n}" for n in range(6)]
    assert world.bd.pushes == 1  # no verb pushed and the timer is not due yet
    world.sleep(100.0)  # 600 s since the last push started
    assert world.bd.pushes == 2  # the five verbs: one push
    assert hive_sync_state.recorded("fx", path=world.state_path).push.reason == "timer"
    for _ in range(12):
        world.sleep(60.0)
    assert world.bd.pushes == 2  # nothing pending: nothing pushed
    assert all("pusher" in line for line in world.echoed)


def test_submit_and_finish_request_an_immediate_flush(world):
    world.loop.tick()
    assert _verb(world, "submit fx-1 @ abc", immediate=True)
    world.sleep(5.0)  # the loop's next poll
    assert world.bd.pushes == 1
    assert hive_sync_state.recorded("fx", path=world.state_path).push.reason == "flush"


def test_a_burst_pushes_early_at_max_pending(world, monkeypatch):
    world.loop.hives = lambda: [
        SyncHive(
            "fx",
            world.hive_dir,
            hive_sync_settings.resolve({"single_pusher": True, "auto_push": {"max_pending": 3}}),
        )
    ]
    world.loop.tick()
    _verb(world, "close fx-0")
    world.sleep(60.0)
    assert world.bd.pushes == 1  # starts the 600 s interval
    for n in range(1, 4):
        _verb(world, f"close fx-{n}")
    world.sleep(60.0)  # the pending count is refreshed once a minute; the timer is not due
    assert world.bd.pushes == 2
    assert hive_sync_state.recorded("fx", path=world.state_path).push.reason == "max_pending"


def test_a_failed_push_backs_off_and_is_retried(world):
    world.bd.alive = False
    world.loop.tick()
    _verb(world, "assign fx-1", immediate=True)
    world.sleep(5.0)
    record = hive_sync_state.recorded("fx", path=world.state_path)
    assert (world.bd.pushes, record.failures) == (1, 1)
    world.sleep(5.0)
    assert world.bd.pushes == 1  # inside the 30 s backoff
    world.bd.alive = True
    world.sleep(30.0)
    assert world.bd.pushes == 2
    assert hive_sync_state.recorded("fx", path=world.state_path).push.status == "ok"


def test_key_off_hands_nothing_off_and_reads_no_registry(monkeypatch, tmp_path):
    monkeypatch.setattr(
        registry, "entry_for_dir", lambda *_a: pytest.fail("registry read with no hive.sync")
    )
    monkeypatch.setattr(engine, "get_engine", lambda cfg=None: pytest.fail("engine touched"))
    assert state_pusher.hand_off({}, tmp_path, "a", "m", immediate=True) is False
    assert state_pusher.flush({}, tmp_path).state == state_pusher.OFF
    assert state_pusher.enabled({"managed_repos": [{"prefix": "x"}]}, tmp_path) is False


def test_key_off_with_hive_sync_set_still_pushes_as_before(monkeypatch, tmp_path):
    cfg = {"hive": {"sync": {"auto_push": {"enabled": True}}}, "managed_repos": [{"prefix": "x"}]}
    monkeypatch.setattr(registry, "entry_for_dir", lambda *_a: {"prefix": "x"})
    monkeypatch.setattr(engine, "get_engine", lambda cfg=None: pytest.fail("engine touched"))
    assert state_pusher.hand_off(cfg, tmp_path, "a", "m") is False


def test_an_unregistered_checkout_is_not_handed_off(world, monkeypatch):
    """registry.entry_for_dir makes up an entry for a checkout that is not registered; with the
    fleet-level key on, handing it off would leave its state with no pusher (the loop serves
    only registered hives with a checkout here), so it pushes inline."""
    fleet = {"hive": {"sync": {"single_pusher": True}}, "managed_repos": [ENTRY]}
    made_up = {"provider": "github", "org": "o", "repo": "stray", "prefix": "stray"}
    monkeypatch.setattr(registry, "entry_for_dir", lambda cfg, path: made_up)
    monkeypatch.setattr(engine, "get_engine", lambda cfg=None: pytest.fail("engine touched"))
    assert state_pusher.hand_off(fleet, world.hive_dir, "a", "m", immediate=True) is False
    assert state_pusher.enabled(fleet, world.hive_dir) is False
    assert state_pusher.flush(fleet, world.hive_dir).state == state_pusher.OFF
    assert state_unpublished.read_pending() == {}  # no marker for a store nobody would push


def test_a_registered_hive_without_a_checkout_here_is_not_handed_off(world, monkeypatch):
    monkeypatch.setattr(registry, "hive_dir", lambda entry: world.hive_dir / "gone")
    monkeypatch.setattr(engine, "get_engine", lambda cfg=None: pytest.fail("engine touched"))
    assert _verb(world, "assign fx-1", immediate=True) is False


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"prefix": "hq", "kind": registry.HQ_KIND}, id="hq-singleton"),
        pytest.param({"repo": "noprefix"}, id="no-prefix"),
    ],
)
def test_a_registered_entry_the_loop_skips_is_not_handed_off(world, monkeypatch, entry):
    """The loop serves no HQ singleton and no entry without a prefix (hive_sync_loop.live_hives),
    so with the fleet key on and a checkout here they still push inline."""
    fleet = {"hive": {"sync": {"single_pusher": True}}, "managed_repos": [entry]}
    monkeypatch.setattr(registry, "entry_for_dir", lambda cfg, path: entry)
    monkeypatch.setattr(engine, "get_engine", lambda cfg=None: pytest.fail("engine touched"))
    assert state_pusher.enabled(fleet, world.hive_dir) is False
    assert state_pusher.hand_off(fleet, world.hive_dir, "a", "m", immediate=True) is False


def test_a_registered_served_hive_is_handed_off_under_the_fleet_key(world):
    fleet = {"hive": {"sync": {"single_pusher": True}}, "managed_repos": [ENTRY]}
    assert state_pusher.enabled(fleet, world.hive_dir) is True


def test_a_forwarded_checkout_hands_off_without_committing(world, monkeypatch):
    monkeypatch.setattr(engine, "forwarded", lambda cwd: True)
    assert _verb(world, "submit fx-1", immediate=True) is True
    assert world.bd.commits == []


# =============================================================================================
# The verbs that hand off: work._push_state (assign, merge publish), submit, finish, close
# =============================================================================================


def test_push_state_hands_off_instead_of_pushing_or_spawning(world, monkeypatch):
    from beadhive import state_push as sp

    monkeypatch.setattr(sp, "start", lambda *a, **k: pytest.fail("spawned a child"))
    work._push_state(CFG, world.hive_dir, "dev/test", "assign fx-1", entry=ENTRY)
    assert world.bd.commits == ["assign fx-1"]


def test_finish_requests_an_immediate_flush_and_does_not_push(world, monkeypatch):
    monkeypatch.setattr(
        state_pusher,
        "hive_sync_state",
        SimpleNamespace(
            request_flush=lambda prefix, now, path: world.echoed.append(f"flush {prefix}")
        ),
    )
    from beadhive import state_push as sp

    monkeypatch.setattr(sp, "start", lambda *a, **k: pytest.fail("spawned a child"))
    # the real _push_state: FakeBd.push_state fails the test if finish pushes inline
    api = SimpleNamespace(_push_state=work._push_state)
    work_merge._durable_push(api, CFG, world.hive_dir, "finish fx-epic")
    assert world.bd.commits == ["finish fx-epic"]
    assert "flush fx" in world.echoed


def test_finish_with_the_key_off_pushes_exactly_as_before():
    pushed = []
    api = SimpleNamespace(
        _push_state=lambda cfg, main, actor, message, **_kw: pushed.append(message)
    )
    work_merge._durable_push(api, {}, Path("/hive"), "finish fx-epic")
    assert pushed == ["finish fx-epic"]


def test_push_state_requests_a_flush_only_when_immediate(world, monkeypatch):
    """``immediate`` (submit, finish) is what asks the loop for a flush; assign and the merge
    publish only mark the store and ride the timer. submit's own call is pinned end to end in
    tests/test_work.py (test_submit_with_the_single_pusher_requests_a_flush_and_never_pushes)."""
    from beadhive import state_push as sp

    monkeypatch.setattr(sp, "start", lambda *a, **k: pytest.fail("spawned a child"))
    monkeypatch.setattr(hive_sync_state, "state_path", lambda: world.state_path)
    work._push_state(CFG, world.hive_dir, "dev/test", "assign fx-1", entry=ENTRY)
    assert hive_sync_state.recorded("fx", path=world.state_path).flush_requested_at is None
    work._push_state(
        CFG, world.hive_dir, "dev/test", "submit fx-1 @ a", entry=ENTRY, immediate=True
    )
    assert hive_sync_state.recorded("fx", path=world.state_path).flush_requested_at is not None
    assert world.bd.commits == ["assign fx-1", "submit fx-1 @ a"]


def test_the_nonwriter_merge_publish_hands_off_without_a_flush(world, monkeypatch):
    """Only submit, finish, bh hive sync and a durable or --await-sync close ask for an
    immediate flush; the non-writer merge publish rides the loop's timer."""
    from beadhive import state_push as sp

    monkeypatch.setattr(sp, "start", lambda *a, **k: pytest.fail("spawned a child"))
    monkeypatch.setattr(hive_sync_state, "state_path", lambda: world.state_path)
    monkeypatch.setattr(work_merge.work_local_lock, "applies", lambda cfg, entry: True)
    api = SimpleNamespace(_push_state=work._push_state)
    work_merge._publish_nonwriter_merge(api, CFG, ENTRY, world.hive_dir, "fx-1")
    assert world.bd.commits == ["merge fx-1"]
    assert hive_sync_state.recorded("fx", path=world.state_path).flush_requested_at is None


def test_close_hands_off_and_await_sync_waits_for_the_pusher(world, monkeypatch, capsys):
    class Routes:
        def issue_close(self, bead, **_kw):
            return _ok()

    monkeypatch.setattr(work_close, "config", SimpleNamespace(load=lambda: CFG))
    monkeypatch.setattr(
        work_close,
        "registry",
        SimpleNamespace(
            hive_dir_for=lambda _c, _h: world.hive_dir, entry_for_dir=lambda _c, _d: ENTRY
        ),
    )
    monkeypatch.setattr(work_close, "bd_cli", SimpleNamespace(routes=lambda _d: Routes()))
    monkeypatch.setattr(work_close.identity, "resolve_actor", lambda _as="": "dev/test")
    world.loop.tick()

    work_close.close(
        "fx-1",
        push=lambda *a: pytest.fail("close pushed"),
        now=world.clock,
        state_path=world.state_path,
    )
    assert world.bd.commits == ["close fx-1"]
    assert world.bd.pushes == 0

    work_close.close(
        "fx-2",
        await_sync=True,
        push=lambda *a: pytest.fail("close pushed"),
        wait=world.sleep,
        clock=world.clock,
        now=world.clock,
        state_path=world.state_path,
    )
    assert world.bd.pushes == 1
    assert "✓ synced" in capsys.readouterr().out


def _close_world(world, monkeypatch, entry):
    class Routes:
        def issue_close(self, bead, **_kw):
            return _ok()

    cfg = {"managed_repos": [entry]}
    monkeypatch.setattr(registry, "entry_for_dir", lambda cfg, path: entry)
    monkeypatch.setattr(work_close, "config", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(
        work_close,
        "registry",
        SimpleNamespace(
            hive_dir_for=lambda _c, _h: world.hive_dir, entry_for_dir=lambda _c, _d: entry
        ),
    )
    monkeypatch.setattr(work_close, "bd_cli", SimpleNamespace(routes=lambda _d: Routes()))
    monkeypatch.setattr(work_close.identity, "resolve_actor", lambda _as="": "dev/test")


def test_a_durable_close_requests_an_immediate_flush(world, monkeypatch):
    """``close`` in ``durable_verbs``: the close returns at once (no push) but the loop pushes
    it at its next poll rather than on the 10 m timer."""
    durable = {
        "prefix": "fx",
        "hive": {"sync": {"single_pusher": True, "durable_verbs": ["submit", "finish", "close"]}},
    }
    _close_world(world, monkeypatch, durable)
    world.loop.tick()
    work_close.close(
        "fx-1",
        push=lambda *a: pytest.fail("close pushed"),
        now=world.clock,
        state_path=world.state_path,
    )
    assert hive_sync_state.recorded("fx", path=world.state_path).flush_requested_at is not None
    world.sleep(5.0)  # the loop's next poll, long before the 600 s timer
    assert world.bd.pushes == 1
    assert hive_sync_state.recorded("fx", path=world.state_path).push.reason == "flush"


def _unserved_close(world, monkeypatch, sync):
    """A close from an unregistered checkout (a made-up entry) with the fleet key on."""
    made_up = {"provider": "github", "org": "o", "repo": "stray", "prefix": "stray"}
    _close_world(world, monkeypatch, made_up)
    cfg = {"hive": {"sync": sync}, "managed_repos": [ENTRY]}
    monkeypatch.setattr(work_close, "config", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(engine, "get_engine", lambda cfg=None: pytest.fail("engine touched"))


def test_a_durable_close_of_an_unserved_checkout_pushes_inline(world, monkeypatch, capsys):
    pushed = []
    durable = {"single_pusher": True, "durable_verbs": ["submit", "finish", "close"]}
    _unserved_close(world, monkeypatch, durable)
    work_close.close(
        "stray-1",
        push=lambda *a: pushed.append(a[3]) or (True, ""),
        now=world.clock,
        state_path=world.state_path,
    )
    assert pushed == ["close stray-1"]
    assert "✓ state pushed (durable verb)" in capsys.readouterr().out
    assert hive_sync_state.recorded("stray", path=world.state_path).flush_requested_at is None


def test_an_await_sync_close_of_an_unserved_checkout_pushes_inline(world, monkeypatch, capsys):
    """No loop serves it, so there is no flush to wait for: push now, never wait the timeout."""
    pushed = []
    _unserved_close(world, monkeypatch, {"single_pusher": True})
    work_close.close(
        "stray-1",
        await_sync=True,
        await_timeout=20,
        push=lambda *a: pushed.append(a[3]) or (True, ""),
        wait=lambda _s: pytest.fail("waited for a flush no loop serves"),
        clock=world.clock,
        now=world.clock,
        state_path=world.state_path,
    )
    assert pushed == ["close stray-1"]
    assert "✓ state pushed (no auto-push)" in capsys.readouterr().out
    assert hive_sync_state.recorded("stray", path=world.state_path).flush_requested_at is None


def test_a_plain_close_rides_the_timer(world, monkeypatch):
    _close_world(world, monkeypatch, ENTRY)
    world.loop.tick()
    work_close.close(
        "fx-1",
        push=lambda *a: pytest.fail("close pushed"),
        now=world.clock,
        state_path=world.state_path,
    )
    assert hive_sync_state.recorded("fx", path=world.state_path).flush_requested_at is None
    assert all("immediate" not in line for line in world.echoed)


def test_an_await_sync_close_hands_off_with_an_immediate_flush(world, monkeypatch, capsys):
    _close_world(world, monkeypatch, ENTRY)
    world.loop.tick()
    work_close.close(
        "fx-1",
        await_sync=True,
        push=lambda *a: pytest.fail("close pushed"),
        wait=world.sleep,
        clock=world.clock,
        now=world.clock,
        state_path=world.state_path,
    )
    out = capsys.readouterr().out
    assert "immediate flush requested from the hive.sync pusher" in out
    assert "✓ synced" in out and world.bd.pushes == 1


def test_an_await_sync_close_of_a_forwarded_checkout_returns_without_waiting(
    world, monkeypatch, capsys
):
    """bh-s2vdum: a forwarded checkout's state is the primary's to publish, so no flush here
    ever carries the close; --await-sync returns at once, as `bh hive flush` answers
    ``forwarded``, rather than running out the timeout."""
    _close_world(world, monkeypatch, ENTRY)
    monkeypatch.setattr(engine, "forwarded", lambda cwd: True)
    world.loop.tick()
    work_close.close(
        "fx-1",
        await_sync=True,
        await_timeout=600,
        push=lambda *a: pytest.fail("close pushed"),
        wait=lambda _s: pytest.fail("waited for a flush only the primary makes"),
        clock=world.clock,
        now=world.clock,
        state_path=world.state_path,
    )
    out = capsys.readouterr().out
    assert "forwarded: the hive's primary publishes it" in out
    assert world.bd.commits == [] and world.bd.pushes == 0
    assert hive_sync_state.recorded("fx", path=world.state_path).flush_requested_at is None


# =============================================================================================
# Explicit flush: --wait blocks until the push lands; a failure or a timeout is surfaced
# =============================================================================================


def test_flush_wait_blocks_until_the_push_lands(world):
    world.loop.tick()
    _verb(world, "assign fx-1")
    result = _flush(world, wait=True)
    assert result.state == state_pusher.PUBLISHED and result.ok
    assert world.bd.pushes == 1
    assert "pushed" in result.line()


def test_flush_without_wait_only_requests(world):
    world.loop.tick()
    result = _flush(world, wait=False)
    assert (result.state, world.bd.pushes) == (state_pusher.REQUESTED, 0)
    world.sleep(5.0)
    assert world.bd.pushes == 0  # nothing pending: the request is answered clean
    assert hive_sync_state.recorded("fx", path=world.state_path).push.status == "clean"


def test_flush_wait_surfaces_a_failed_push_at_once(world):
    world.bd.alive = False
    world.loop.tick()
    _verb(world, "assign fx-1")
    result = _flush(world, wait=True, timeout_s=3600)
    assert result.state == state_pusher.FAILED and not result.ok
    assert "remote unreachable" in result.detail
    assert "retries in" in result.detail
    assert world.bd.pushes == 1  # it did not sit out the retries


def test_flush_wait_to_a_host_that_does_not_push_the_hive_fails_at_once(world):
    """A deposed writer: the loop recorded the skip long before the request. It records the
    skip anew to answer the flush, and the explicit flush fails at its first poll with that
    cause instead of waiting out the 1800 s default."""
    world.route["now"] = Route(NONE, reason="not the writer")
    world.loop.tick()  # the skip, recorded once
    world.sleep(300.0)
    world.sleep(300.0)  # the loop does not rewrite it every tick
    skipped_at = hive_sync_state.recorded("fx", path=world.state_path).push.attempted_at
    assert skipped_at < world.clock()
    started = world.clock()
    result = _flush(world, wait=True)
    assert result.state == state_pusher.NO_PUSHER and not result.ok
    assert "does not push this hive here: not the writer" in result.detail
    assert world.clock() - started <= 2 * state_pusher.POLL_S
    assert world.bd.pushes == 0


def test_a_stale_failure_never_answers_a_newer_flush(world):
    """A push that failed BEFORE the request carries none of the commits since: fail_fast must
    not return it. The request is answered by the next push the loop starts."""
    world.bd.alive = False
    world.loop.tick()
    _verb(world, "assign fx-1", immediate=True)
    world.sleep(5.0)
    stale = hive_sync_state.recorded("fx", path=world.state_path).push
    assert stale.status == "failed"
    world.clock.advance(10.0)
    requested = hive_sync_state.request_flush("fx", now=world.clock, path=world.state_path)
    assert requested > stale.attempted_at
    assert hive_sync_state.attempted("fx", requested, path=world.state_path) is None
    outcome = hive_sync_state.await_flush(
        "fx",
        requested,
        timeout_s=10.0,
        wait=world.clock.advance,  # time passes, the loop does not run
        clock=world.clock,
        path=world.state_path,
        fail_fast=True,
    )
    assert outcome is None  # timed out: the stale failure did not answer


def test_a_stale_skip_never_answers_a_newer_flush(world):
    world.route["now"] = Route(NONE, reason="not the writer")
    world.loop.tick()
    world.clock.advance(10.0)
    requested = hive_sync_state.request_flush("fx", now=world.clock, path=world.state_path)
    outcome = hive_sync_state.await_flush(
        "fx",
        requested,
        timeout_s=10.0,
        wait=world.clock.advance,
        clock=world.clock,
        path=world.state_path,
        fail_fast=True,
    )
    assert outcome is None


def test_flush_wait_without_a_daemon_says_so(world):
    result = state_pusher.flush(
        CFG,
        world.hive_dir,
        wait=True,
        timeout_s=10,
        sleep=world.clock.advance,  # time passes, no loop ticks
        clock=world.clock,
        now=world.clock,
        state_path=world.state_path,
    )
    assert result.state == state_pusher.TIMEOUT
    assert "is the host daemon running?" in result.detail


def test_flush_verb_exit_codes(world, monkeypatch, capsys):
    monkeypatch.setattr(registry, "resolve_hive", lambda cfg, hive: ENTRY)
    monkeypatch.setattr(registry, "hive_dir", lambda entry: world.hive_dir)
    calls = []

    def fake_flush(cfg, hive_dir, **kwargs):
        calls.append(kwargs)
        return state_pusher.Flush("fx", fake_flush.state, "boom")

    monkeypatch.setattr(state_pusher, "flush", fake_flush)
    for state, code in (
        (state_pusher.PUBLISHED, 0),
        (state_pusher.REQUESTED, 0),
        (state_pusher.OFF, 0),
        (state_pusher.FAILED, 1),
        (state_pusher.TIMEOUT, 1),
        (state_pusher.NO_PUSHER, 1),
    ):
        fake_flush.state = state
        assert state_pusher.flush_cmd(CFG, "fx", wait=True, timeout_s=9) == code
    assert calls[0] == {"entry": ENTRY, "wait": True, "timeout_s": 9}
    monkeypatch.setattr(registry, "current_hive", lambda cfg: None)
    assert state_pusher.flush_cmd(CFG, "") == 1
    assert "not inside a registered hive" in capsys.readouterr().err


def test_flush_verb_with_no_hive_sync_anywhere_exits_0_before_resolving_a_hive(monkeypatch, capsys):
    """`just push` / `just release` run `bh hive flush --wait` from anywhere: with the key off
    (no hive.sync in the config, or no config at all) it must pass, not fail on cwd."""
    monkeypatch.setattr(registry, "current_hive", lambda cfg: pytest.fail("resolved cwd"))
    monkeypatch.setattr(registry, "resolve_hive", lambda cfg, hive: pytest.fail("resolved hive"))
    assert state_pusher.flush_cmd({}, "", wait=True) == 0
    assert state_pusher.flush_cmd({"managed_repos": [{"prefix": "x"}]}, "x", wait=True) == 0
    assert "nothing to flush" in capsys.readouterr().out


def test_flush_verb_with_the_key_on_nowhere_exits_0_before_resolving_a_hive(monkeypatch, capsys):
    """hive.sync set (auto-push, or a hive turning the key off) but single_pusher on nowhere:
    `just push` from an unregistered checkout passes as with no hive.sync at all."""
    monkeypatch.setattr(registry, "current_hive", lambda cfg: pytest.fail("resolved cwd"))
    off = {"prefix": "x", "hive": {"sync": {"single_pusher": False}}}
    cfg = {"hive": {"sync": {"auto_push": {"enabled": True}}}, "managed_repos": [off]}
    assert state_pusher.flush_cmd(cfg, "", wait=True) == 0
    assert "nothing to flush" in capsys.readouterr().out
    monkeypatch.setattr(registry, "current_hive", lambda cfg: None)
    fleet_on = {"hive": {"sync": {"single_pusher": True}}}
    assert state_pusher.flush_cmd(fleet_on, "", wait=True) == 1  # resolved cwd: in no hive
    assert "not inside a registered hive" in capsys.readouterr().err


def test_bh_hive_flush_without_a_config_exits_0(monkeypatch, tmp_path):
    from beadhive import cli, config_store

    monkeypatch.setenv("BH_CONFIG", str(tmp_path / "none.yaml"))  # no bh config at all
    monkeypatch.delenv("WS_CONFIG", raising=False)
    config_store.clear_load_cache()
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli.app, ["hive", "flush", "--wait"])
    config_store.clear_load_cache()
    assert result.exit_code == 0, result.output
    assert "nothing to flush" in result.output


def test_bh_hive_flush_is_a_cli_verb():
    from beadhive import cli

    result = CliRunner().invoke(cli.app, ["hive", "flush", "--help"])
    assert result.exit_code == 0
    assert "--wait" in result.output and "--timeout" in result.output


# =============================================================================================
# Flush points: bh hive sync --push, host retire and lease release, just push / release
# =============================================================================================


def test_hive_sync_requests_and_hive_sync_push_waits(world, monkeypatch, capsys):
    plan = sync_remote.SyncPlan(dry_run=False)
    assert sync_remote._pusher_leg(CFG, plan, "h", world.hive_dir, "request", inline=False) == (
        "requested"
    )
    assert plan.flush_requested == ["h"] and world.bd.commits
    assert hive_sync_state.recorded("fx").flush_requested_at is not None  # requested, not waited
    assert world.bd.pushes == 0

    monkeypatch.setattr(
        state_pusher, "flush", lambda cfg, d, wait: state_pusher.Flush("fx", "failed", "boom")
    )
    assert sync_remote._pusher_leg(CFG, plan, "h", world.hive_dir, "await", inline=False) == (
        "failed"
    )
    assert "boom" in capsys.readouterr().err
    monkeypatch.setattr(
        state_pusher, "flush", lambda cfg, d, wait: state_pusher.Flush("fx", "published", "ok")
    )
    assert sync_remote._pusher_leg(CFG, plan, "h", world.hive_dir, "await", inline=False) == (
        "flushed"
    )
    assert plan.dolt_pushed == ["h"]
    # --remote / --force / an HQ remote, and key off, push inline as before
    assert sync_remote._pusher_leg(CFG, plan, "h", world.hive_dir, "await", inline=True) == ""
    assert sync_remote._pusher_leg({}, plan, "h", world.hive_dir, "await", inline=False) == ""


def test_handover_flushes_first_and_keeps_the_lease_on_failure(monkeypatch, capsys):
    monkeypatch.setattr(
        state_pusher, "flush_hive", lambda cfg, hive, wait: state_pusher.Flush(hive, "off", "")
    )
    assert host_cli.flush_before_handover({}, "fx") == ""
    monkeypatch.setattr(
        state_pusher,
        "flush_hive",
        lambda cfg, hive, wait: state_pusher.Flush(hive, "published", "pushed"),
    )
    assert host_cli.flush_before_handover({}, "fx") == ""
    assert "flushed fx" in capsys.readouterr().out
    monkeypatch.setattr(
        state_pusher,
        "flush_hive",
        lambda cfg, hive, wait: state_pusher.Flush(hive, "failed", "remote down"),
    )
    refused = host_cli.flush_before_handover({}, "fx")
    assert "lease kept" in refused and "remote down" in refused


def _lease_world(monkeypatch, refuse: set[str]):
    from beadhive import host_lease

    released: list[str] = []
    monkeypatch.setattr(
        host_cli,
        "flush_before_handover",
        lambda cfg, prefix: "bead state not flushed, lease kept" if prefix in refuse else "",
    )
    monkeypatch.setattr(
        host_lease,
        "release",
        lambda remote, prefix, host_id, cwd: (
            released.append(prefix) or SimpleNamespace(lease=SimpleNamespace(epoch=1))
        ),
    )
    monkeypatch.setattr(host_lease, "cache", lambda *a, **k: None)
    monkeypatch.setattr(host_cli, "_require_hq_dir", lambda: Path("/hq"))
    monkeypatch.setattr(host_cli, "_require_host_id", lambda: "h1")
    monkeypatch.setattr(host_cli.config, "load", lambda: CFG)
    monkeypatch.setattr(host_cli.registry, "resolve_hive", lambda cfg, hive: {"prefix": hive})
    return released


def test_lease_release_keeps_the_lease_when_the_flush_fails(monkeypatch, capsys):
    released = _lease_world(monkeypatch, refuse={"fx"})
    with pytest.raises(typer.Exit) as exc:
        host_cli.release_cmd(hive="fx", all_hives=False)
    assert exc.value.exit_code == 1
    assert released == []  # the lease is kept
    assert "lease kept" in capsys.readouterr().err
    host_cli.release_cmd(hive="fy", all_hives=False)
    assert released == ["fy"]


def test_lease_release_all_keeps_each_lease_whose_flush_fails(monkeypatch, capsys):
    released = _lease_world(monkeypatch, refuse={"fx"})
    monkeypatch.setattr(
        host_cli, "_scan_leases", lambda hq, cfg, host_id: ([("fx", None), ("fy", None)], [])
    )
    with pytest.raises(typer.Exit) as exc:
        host_cli.release_cmd(hive=None, all_hives=True)
    assert exc.value.exit_code == 1
    assert released == ["fy"]  # fx's flush failed: its lease is kept, the rest go on
    assert "fx: bead state not flushed, lease kept" in capsys.readouterr().err


def test_retire_sync_step_waits_for_the_pusher(monkeypatch):
    """host retire's sync + push step is an explicit flush point: it AWAITS the pusher's push
    (a request alone would let retire reclaim the checkout before the state left) and names the
    hives already flushed before their lease release."""
    from beadhive import host_retire

    seen = {}

    def fake_sync(**kwargs):
        seen.update(kwargs)
        return sync_remote.SyncPlan(dry_run=kwargs["dry_run"])

    monkeypatch.setattr(sync_remote, "sync_remote", fake_sync)
    assessment = SimpleNamespace(hives=[])
    host_retire._step_sync_hives(assessment, dry_run=False, flushed={"fx"})
    assert seen["pusher"] == sync_remote.PUSHER_AWAIT
    assert seen["flushed"] == frozenset({"fx"})


def test_retire_flushes_before_releasing_and_skips_the_flushed_hive_after(monkeypatch):
    from beadhive import host_lease, host_retire

    order: list[str] = []
    monkeypatch.setattr(
        host_cli, "flush_before_handover", lambda cfg, prefix: order.append(f"flush {prefix}") or ""
    )
    monkeypatch.setattr(
        host_lease,
        "release",
        lambda remote, prefix, host_id, cwd: (
            order.append(f"release {prefix}") or SimpleNamespace(lease=SimpleNamespace(epoch=1))
        ),
    )
    monkeypatch.setattr(host_lease, "cache", lambda *a, **k: None)
    flushed: set[str] = set()
    step = host_retire._step_release_leases(
        Path("/hq"), "h1", [("fx", None)], dry_run=False, cfg={}, flushed=flushed
    )
    assert step.status == "done"
    assert order == ["flush fx", "release fx"]
    assert flushed == {"fx"}

    monkeypatch.setattr(host_cli, "flush_before_handover", lambda cfg, prefix: "remote down")
    step = host_retire._step_release_leases(
        Path("/hq"), "h1", [("fx", None)], dry_run=False, cfg={}
    )
    assert step.status == "failed" and "remote down" in step.detail


needs_just = pytest.mark.skipif(shutil.which("just") is None, reason="needs just")
#: Running a recipe of the checkout's justfile counts as a whole-checkout read for the
#: data-read guard (docs/TEST_PROCESS_POLICY.md), so these tests declare ``**``.
runs_just_recipe = pytest.mark.reads_repo(paths=["**"])


def _stub_bh(tmp_path: Path, *, has_flush: bool, flush_exit: int) -> Path:
    script = tmp_path / "bh"
    calls = tmp_path / "calls"
    help_line = 'echo "--wait --timeout"' if has_flush else "true"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{calls}"\n'
        'if [ "$1" = "hive" ] && [ "$2" = "flush" ] && [ "$3" = "--help" ]; then\n'
        f"  {help_line}\n"
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "hive" ] && [ "$2" = "flush" ]; then\n'
        f"  exit {flush_exit}\n"
        "fi\n"
        "exit 2\n"
    )
    script.chmod(0o755)
    return script


def _just(bh: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["just", "-f", str(JUSTFILE), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        env={**os.environ, "BH_EXEC": str(bh)},
        check=False,
    )


@needs_just
@runs_just_recipe
def test_just_flush_recipe_waits_and_stops_on_a_failed_flush(tmp_path):
    ok = _just(_stub_bh(tmp_path, has_flush=True, flush_exit=0), "_flush-bead-state")
    assert ok.returncode == 0, ok.stderr
    assert "hive flush --wait" in (tmp_path / "calls").read_text()
    failed = _just(_stub_bh(tmp_path, has_flush=True, flush_exit=1), "_flush-bead-state")
    assert failed.returncode != 0


@needs_just
@runs_just_recipe
def test_just_flush_recipe_on_an_older_bh_warns_and_does_not_block(tmp_path):
    res = _just(_stub_bh(tmp_path, has_flush=False, flush_exit=1), "_flush-bead-state")
    assert res.returncode == 0, res.stderr
    assert "BEAD STATE IS NOT FLUSHED FIRST" in res.stderr


@pytest.mark.parametrize("recipe", ["push", "release"])
def test_push_and_release_flush_before_anything_leaves(recipe):
    text = JUSTFILE.read_text()
    head = (
        f'\n{recipe} remote="origin" branch="main":\n'
        if recipe == "push"
        else ('\nrelease tag="" remote="origin":\n')
    )
    body = text.split(head, 1)[1].split("\n\n", 1)[0]
    assert body.index("_flush-bead-state") < body.index("scripts/push-main.sh")


# =============================================================================================
# Unpublished state: the pusher's markers feed state_unpublished `pending`
# =============================================================================================


def test_marker_constants_match_between_the_pusher_and_the_reader(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    assert state_unpublished.FLUSH_SUFFIX == state_push.FLUSH_SUFFIX
    assert state_unpublished.default_marker_dir() == state_push.lock_dir()


def test_a_handed_off_verb_reads_as_flush_pending_until_a_push_carries_it(world):
    world.loop.tick()
    _verb(world, "assign fx-1")
    pending = state_unpublished.read_pending()
    assert list(pending) == ["storekey0000"]
    assert pending["storekey0000"] == datetime.datetime.fromtimestamp(world.clock(), datetime.UTC)
    found = state_unpublished.current(log=world.hive_dir / "no.log")
    assert [u.line().endswith("(flush pending)") for u in found] == [True]
    # the loop's push goes through Engine.push_state, whose record() settles the marker
    world.bd.loop_push(None, None)
    state_push.record(world.hive_dir, "m", _ok(), elapsed=0.0, waited=0.0)
    assert state_unpublished.read_pending() == {}


def test_a_push_that_started_before_a_later_commit_keeps_it_pending(tmp_path):
    state_push.note_unpushed(tmp_path, hive="fx", now=100.0, locks=tmp_path / "locks")
    key = state_push.store_key(tmp_path)
    state_push.note_unpushed(tmp_path, hive="fx", now=200.0, locks=tmp_path / "locks")
    state_push.settle_unpushed(key, 150.0, locks=tmp_path / "locks")
    pending = state_unpublished.read_pending(tmp_path / "locks")
    assert pending[key] == datetime.datetime.fromtimestamp(150.0, datetime.UTC)
    state_push.settle_unpushed(key, 200.0, locks=tmp_path / "locks")
    assert state_unpublished.read_pending(tmp_path / "locks") == {}


def test_a_failed_push_does_not_settle_the_marker(world):
    world.loop.tick()
    _verb(world, "assign fx-1")
    failed = subprocess.CompletedProcess(["bd"], 1, "", "fatal: remote unreachable\n")
    world.clock.advance(60.0)
    state_push.record(world.hive_dir, "m", failed, elapsed=0.0, waited=0.0)
    assert list(state_unpublished.read_pending()) == ["storekey0000"]
    state_push.record(world.hive_dir, "m", _ok(), elapsed=0.0, waited=0.0)
    assert state_unpublished.read_pending() == {}


def test_a_clean_answer_clears_the_marker(world):
    world.loop.tick()
    state_push.note_unpushed(world.hive_dir, hive="fx", now=world.clock())
    world.clock.advance(1.0)
    hive_sync_state.request_flush("fx", now=world.clock, path=world.state_path)
    world.sleep(5.0)  # pending is 0 in the fake bd: answered clean, marker settled
    assert hive_sync_state.recorded("fx", path=world.state_path).push.status == "clean"
    assert state_unpublished.read_pending() == {}


def test_key_off_writes_no_marker_and_record_reads_none(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    state_push.record(tmp_path, "m", _ok(), elapsed=1.0, waited=0.0)
    assert list(tmp_path.rglob("*.flush.json")) == []
    assert state_unpublished.read_pending() == {}
