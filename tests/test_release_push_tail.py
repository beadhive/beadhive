"""The release-push tail after B's ``release-exact`` run (bh-34saje): what it still does, and that
trimming it kept every guard.

v0.54.0 spent ~273 s between GitHub finishing B's run and the atomic push.  Three reads of B's
release proofs (B's background run's closing read, ``prepare``'s read, the pre-push hook's re-read)
cost ~70 s each, nearly all of it re-parsing every retained run manifest once per key lookup; the
GitHub poll grew to 60 s and ``prepare`` polled B's process every 10 s.  On the same hive the
reads now run inside one manifest-cache scope and one config load, the release-exact poll is
capped at 15 s and ``prepare`` polls every 2 s.

Same fixtures as ``test_release_push_step2``: a real registered hive with a real bump commit B and
its tag, the remote half a planted read filter and every local key run recorded instead of run.
Clocks are injected fakes; nothing sleeps, pushes or dispatches.

| Check | Expected | Tests |
|---|---|---|
| each proof read | one manifest-cache scope, verdicts unchanged | ``test_*_cache_scope`` |
| the scripts | one effective-config load per invocation | ``test_the_scripts_*`` |
| B's process poll | 2 s by default | ``test_prepare_*_two_second*`` |
| the GitHub poll | capped at 15 s for release-exact only | ``test_release_exact_*`` |
| timing lines | on the injected clock | ``test_*_times_*`` |
| the hook's guard | re-reads at the push; a red since ``prepare`` wins | ``test_a_local_red_*`` |
"""

from __future__ import annotations

import os

import pytest
from tests.test_release_exact_flow import _Hit, _record, _reuse, _script
from tests.test_release_flow import GATE_CMD, _minted_host_identity, hive
from tests.test_release_push_step2 import (
    TAG,
    _bumped,
    _FakeClock,
    _guard_real_clock,
    _hook,
    _prepare,
    _runs,
    _step,
)

from beadhive import config_store, release, selective_validation
from beadhive.modules.work.adapters import run_store_fs

_FIXTURES = (hive, _minted_host_identity)


def _scoped(monkeypatch, module, name: str) -> list[bool]:
    """Wrap ``module.name`` to record whether each call ran inside a manifest-cache scope."""
    seen: list[bool] = []
    real = getattr(module, name)

    def spy(*args, **kwargs):
        seen.append(run_store_fs._MANIFEST_CACHE is not None)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, spy)
    return seen


# ---- the proof reads: one manifest scan per read, same verdicts ---------------------------


def test_prepare_and_the_hook_read_inside_one_manifest_cache_scope(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    _runs(monkeypatch)
    seen = _scoped(monkeypatch, selective_validation, "attested_green")

    assert _prepare() == 0
    assert _hook(bumped) == 0

    assert seen == [True, True]  # prepare's read, then the hook's re-read
    assert run_store_fs._MANIFEST_CACHE is None  # the scope ends with the read
    assert "skipping the local push gate" in capsys.readouterr().err


def test_the_background_runs_closing_read_is_inside_one_manifest_cache_scope(hive, monkeypatch):
    bumped = _bumped(hive)
    _record(hive, "unit", rev=bumped)
    from beadhive import validation_ledger

    seen = _scoped(monkeypatch, validation_ledger, "key_verdicts")

    need = release._release_keys_needing_local(hive["entry"], {}, bumped, frozenset())

    assert need == ["docs"]  # unit has a local green; docs is neither local nor accepted
    assert seen == [True]
    assert run_store_fs._MANIFEST_CACHE is None


def test_a_local_red_recorded_after_prepare_still_sends_the_hook_to_its_local_gate(
    hive, monkeypatch, capsys
):
    """The hook's re-read is the guard that B is proven AT THE PUSH: a red written between
    ``prepare`` and the push (a new run manifest) is seen through the cache scope."""
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    _runs(monkeypatch)
    assert _prepare() == 0
    _record(hive, "unit", rc=1, rev=bumped)
    capsys.readouterr()

    assert _hook(bumped) == release.RELEASE_PUSH_NOT_TAKEN
    err = capsys.readouterr().err
    assert "✗ unit: local current verdict is not green" in err
    assert "the push gate runs locally" in err


# ---- one effective-config load per script invocation --------------------------------------


@pytest.mark.reads_repo(paths=["scripts/release_push_gate.py", "scripts/release_attest_remote.py"])
def test_the_scripts_run_their_verbs_inside_one_config_load(monkeypatch):
    depth: list[int] = []

    def record(*_a, **_k):
        depth.append(config_store._process_depth)
        return 0

    monkeypatch.setattr(release, "release_push_prepare", record)
    monkeypatch.setattr(release, "release_push_hook", record)
    monkeypatch.setattr(release, "attest_remote", record)
    gate = _script("release_push_gate")
    assert gate.main(["prepare", TAG]) == 0
    assert gate.main(["hook", "abc", TAG]) == 0
    assert _script("release_attest_remote").main(["abc", "--no-local"]) == 0

    assert depth == [1, 1, 1]
    assert config_store._process_depth == 0  # the memo ends with the invocation


# ---- B's process poll and the GitHub poll -------------------------------------------------


@pytest.mark.reads_repo(paths=["scripts/release_push_gate.py"])
def test_prepare_polls_bs_run_every_two_seconds_by_default(monkeypatch):
    seen: list = []
    monkeypatch.setattr(release, "release_push_prepare", lambda *a, **k: seen.append(k) or 4)
    assert _script("release_push_gate").main(["prepare", TAG]) == 4
    # no --timeout: prepare derives the wait from the entries' queue_timeout + timeout (bh-8bqi9a)
    assert seen == [{"timeout": None, "poll": 2.0}]


def test_prepare_waits_on_the_injected_two_second_poll(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    record = release._remote_run_path(hive["repo"], bumped, ".json")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f'{{"sha": "{bumped}", "pid": {os.getpid()}, "log": "b.log"}}\n')
    alive = iter([True, True, True, False])
    monkeypatch.setattr(release, "_still_running", lambda _marker: next(alive))
    _guard_real_clock(monkeypatch, monotonic=True)
    clock = _FakeClock()

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == 0
    assert clock.slept == [2.0, 2.0, 2.0]
    timing = "· release push timing: local-only keys 0.0s, wait for B's run 6.0s, proof read 0.0s"
    assert timing in capsys.readouterr().out


def test_release_exact_caps_the_github_poll_at_fifteen_seconds(monkeypatch):
    seen: list = []

    def router(entry, cfg, **kw):
        seen.append(kw)
        return None  # routing off: refused before anything is dispatched

    monkeypatch.setattr(selective_validation, "required_keys", lambda *a, **k: (_Key(),))
    monkeypatch.setattr(selective_validation, "attest_keys", lambda *_a: (_Key(),))
    monkeypatch.setattr(selective_validation, "_gate_router", router)

    found = selective_validation.dispatch_release({}, {}, commit="a" * 40, repo_path="/nowhere")

    assert found.refused
    (kw,) = seen
    assert kw["pacing"].max_delay == selective_validation.RELEASE_POLL_MAX_DELAY == 15.0
    default = type(kw["pacing"])()
    # Only the cap moves: the first wait, growth, find window and error budget are the defaults.
    assert (kw["pacing"].first_delay, kw["pacing"].factor) == (default.first_delay, default.factor)
    assert (kw["pacing"].find_within, kw["pacing"].max_poll_errors) == (
        default.find_within,
        default.max_poll_errors,
    )


def test_the_gate_router_hands_its_pacing_to_the_routing_executor(monkeypatch):
    """``pacing`` reaches the router; without it the router keeps its own default."""
    from beadhive.bootstrap import validation_routing as routing
    from beadhive.modules.work.application.validation_router import Pacing

    seen: list = []
    monkeypatch.setattr(selective_validation, "_routing_requested", lambda *a: True)
    monkeypatch.setattr(routing, "nested_request", lambda: False)
    monkeypatch.setattr(selective_validation.config, "gate_model", lambda *a: "keys")
    monkeypatch.setattr(selective_validation, "_route_durations", lambda *a: {})
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)
    monkeypatch.setattr(routing, "gate_router", lambda cfg, entry, **kw: seen.append(kw) or None)
    from beadhive import registry

    monkeypatch.setattr(registry, "hive_dir", lambda _entry: "/nowhere")

    pacing = Pacing(max_delay=1.0)
    common = {"keys": (), "pending": (), "phase": "release", "target_ref": "main"}
    selective_validation._gate_router({}, {}, **common, pacing=pacing)
    selective_validation._gate_router({}, {}, **common)

    assert seen[0]["pacing"] is pacing
    assert "pacing" not in seen[1]


class _Key:
    name = "unit"
    cmd = "just attest-unit"
    policy = "required"

    @staticmethod
    def is_disabled() -> bool:
        return False


# ---- timing lines on the injected clock ---------------------------------------------------


def test_the_hook_times_its_read_on_the_injected_clock(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    _runs(monkeypatch)
    assert _prepare() == 0
    capsys.readouterr()
    clock = _FakeClock(tick=1.5)

    assert release.release_push_hook(bumped, TAG, "mr", GATE_CMD, monotonic=clock.monotonic) == 0
    assert "skipping the local push gate (read in 1.5s)" in capsys.readouterr().err


def test_the_release_exact_run_times_its_remote_half_and_closing_read(hive, monkeypatch, capsys):
    """B's background log shows where the time after GitHub's run went: the remote half and the
    closing proof read, on the injected clock."""
    from tests.test_release_exact_flow import _config, _keys

    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    sha = hive["sha"]
    clock = _FakeClock(tick=0.0)

    def dispatched(entry, cfg, *, commit, repo_path=None):
        clock.now += 42.0  # the remote half: dispatch, wait and ingest
        return selective_validation.ReleaseDispatch(
            keys=("unit", "docs"), accepted=frozenset({"unit", "docs"}), sent=("refs/x",)
        )

    monkeypatch.setattr(selective_validation, "dispatch_release", dispatched)

    rc = release.attest_remote(sha, "mr", GATE_CMD, local=False, monotonic=clock.monotonic)

    out = capsys.readouterr().out
    assert rc == 0
    assert "· remote half (dispatch, wait, ingest): 42.0s" in out
    assert "· proof read of R's release keys: 0.0s" in out
