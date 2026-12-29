"""The merge of one bead at the ``finish`` column (trust ADR Amendment PE.4; bh-op1a3u).

| Case (merge of one bead) | Tests |
|---|---|
| ``finish`` not listed: today's behaviour, nothing new read | ``test_finish_not_listed_*`` |
| Accepted result for the merged tree: nothing runs | ``test_an_accepted_result_*``,
  ``test_an_exact_columns_result_needs_share`` |
| Any other gate at ``finish`` (union, postland, molecule, batch): nothing counts or is read |
  ``test_a_gate_that_is_not_a_one_bead_merge_*`` |
| ``loose``, ``pr`` or shared land | ``test_loose_pr_and_shared_land_count_nothing`` |
| A local or recorded red: run here, not sent | ``test_a_red_*`` |
| No result: sent, waited for at most ``merge_wait_seconds``, then local |
  ``test_a_stuck_run_*``, ``test_a_green_run_*`` |
| Cancelled run, no network, expired login, Ctrl-C, SIGTERM | ``test_a_cancelled_run_*``,
  ``test_a_send_that_fails_*``, ``test_ctrl_c_*``, ``test_sigterm_*`` |
| GitHub red: the local run decides, whatever ``on_remote_red`` says |
  ``test_a_github_red_*`` |
| ``finish`` removed again: the next gate takes no result | ``test_finish_removed_*`` |
| Only a leaf bead is marked, never an epic's plain merge | ``test_only_a_leaf_*``,
  ``test_the_merge_run_of_*`` |
| A local red recorded during the wait | ``test_a_red_recorded_*`` |
| Keys that fall back run side by side (the merge slot is held) | ``test_fallen_back_keys_*`` |
| push-main's missing keys, the release's local runs, attest, epic finish: run here as today |
  ``test_another_caller_*``, ``test_the_releases_own_local_runs_*``, ``test_only_the_bead_*`` |

The gate half uses ``test_shared_proof``'s real repository, ledger, store and verifier; the
router half the in-memory fake remote on an injected clock.  Planted dummy values only.
"""

from __future__ import annotations

import os
import re
import signal
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests import test_shared_proof as _sp
from tests import test_trust_policy as _tp
from tests import test_validation_remote_red_router as _rr
from tests.test_shared_proof import DOCS, EXACT, REUSED, UNIT
from tests.test_trust_policy import ENTRY, KEY

from beadhive import release, selective_validation, validation_key_runner, work_guards, work_merge
from beadhive.bootstrap import attested_validation, validation_routing
from beadhive.modules.config.contracts import AttestConfig
from beadhive.modules.work.application.attested_store import AttestedStore
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.contracts.remote_backend import RemoteBackendError
from beadhive.modules.work.contracts.trust_seam import Accepted
from beadhive.modules.work.domain.landing_boundary import release_label
from beadhive.validation_side_by_side import GroupResult, KeyOutcome

_routed_remotes_offline = _tp._routed_remotes_offline
git_env = _tp.git_env
hive = _tp.hive
sigstore = _tp.sigstore
world = _tp.world
gate = _sp.gate

MERGE = {"phase": "merge", "target": "main"}
LANDS = {**MERGE, "lands_bead": True, "bead": "bh-x"}
LISTED = ["submit", "merge", "finish", EXACT]


def _listed(gate, **kw) -> dict:
    kw.setdefault("share", None)
    return gate.cfg(accept_at=LISTED, **kw)


def _merged(gate) -> str:
    return gate.docs("1")


def _never(*_a, **_k):
    raise AssertionError("read")


def _forbid_reads(monkeypatch) -> None:
    for name in ("find", "attested_trees", "holds_record", "red_reported"):
        monkeypatch.setattr(AttestedStore, name, _never)
    monkeypatch.setattr(selective_validation._LocalReds, "_read", _never)


# ---- the gate ---------------------------------------------------------------------------------


def test_an_accepted_result_for_the_merged_tree_means_nothing_runs(gate):
    head = _merged(gate)
    gate.plant(head, "submit")
    ran, out = gate.run(gate.c0, head, _listed(gate), **LANDS)
    assert ran == [DOCS] and REUSED in out and "verified at finish" in out


@pytest.mark.parametrize("share,used", [(True, True), (False, False)])
def test_an_exact_columns_result_needs_share(gate, share, used):
    head = _merged(gate)
    gate.plant(head)  # accepted at finish-exact
    ran, _out = gate.run(gate.c0, head, _listed(gate, share=share), **LANDS)
    assert (UNIT not in ran) is used


def test_main_moved_unaffected_keys_carry_with_share(gate):
    gate.plant(gate.c0)
    head = _merged(gate)
    ran, out = gate.run(gate.c0, head, _listed(gate, share=True), **LANDS)
    assert ran == [DOCS] and _sp.CARRIED in out


def test_finish_not_listed_is_todays_merge_and_reads_nothing_new(gate, monkeypatch):
    head = _merged(gate)
    gate.plant(head, "submit")
    _forbid_reads(monkeypatch)
    ran, out = gate.run(gate.c0, head, gate.cfg(share=True), **LANDS)
    assert sorted(ran) == [DOCS, UNIT] and "shared" not in out and "not sent" not in out


def test_finish_removed_from_accept_at_takes_effect_at_the_next_gate(gate):
    head = _merged(gate)
    gate.plant(head, "submit")
    ran, out = gate.run(gate.c0, head, _listed(gate, share=True), **LANDS)
    assert ran == [DOCS] and REUSED in out
    ran, out = gate.run(gate.c0, head, gate.cfg(share=True), **LANDS)
    assert sorted(ran) == [DOCS, UNIT] and REUSED not in out


@pytest.mark.parametrize("phase", ["merge", "union", "postland", "molecule"])
def test_a_gate_that_is_not_a_one_bead_merge_counts_and_reads_nothing(gate, monkeypatch, phase):
    head = _merged(gate)
    gate.plant(head, "submit")
    _forbid_reads(monkeypatch)
    ran, out = gate.run(gate.c0, head, _listed(gate, share=True), phase=phase, target="main")
    assert sorted(ran) == [DOCS, UNIT] and REUSED not in out


@pytest.mark.parametrize("red_at", ["local", "remote"])
def test_a_red_for_the_tree_runs_here_whatever_github_said(gate, red_at):
    head = _merged(gate)
    gate.plant(head, "submit")
    if red_at == "local":
        gate.record(head, 1)
    else:
        _sp._remote_red(gate, head)
    ran, out = gate.run(gate.c0, head, _listed(gate), **LANDS)
    assert UNIT in ran and REUSED not in out
    assert ("a local red" if red_at == "local" else "red") in out


def test_loose_pr_and_shared_land_count_nothing(world):
    rule = world.rule(accept_at=["submit", "finish"], share=True)

    def counts(**kw) -> bool:
        kw.setdefault("shared_land", False)
        policy = world.policy(rule, **kw)
        policy.lands_one_bead = True
        return policy.counts(ENTRY, KEY, "finish")

    assert counts()
    assert not counts(landing="pr")
    assert not counts(validation="loose")
    assert not counts(shared_land=True)
    assert not counts(shared_land=None)
    unmarked = world.policy(rule, shared_land=False)
    assert not unmarked.counts(ENTRY, KEY, "finish")
    assert not unmarked.shares(ENTRY, "finish")


def test_the_mark_changes_no_other_column(world):
    rule = world.rule(accept_at=["submit", "merge", "finish", EXACT, "release-exact"], share=True)
    plain = world.policy(rule, shared_land=False)
    marked = world.policy(rule, shared_land=False)
    marked.lands_one_bead = True
    for column in ("submit", "merge", "molecule", "union", "postland", EXACT, "release-exact"):
        assert plain.counts(ENTRY, KEY, column) == marked.counts(ENTRY, KEY, column)
        assert plain.shares(ENTRY, column) == marked.shares(ENTRY, column)


def test_the_reuse_filter_reads_nothing_at_finish_without_the_mark(gate):
    cfg = _listed(gate)
    built = attested_validation.reuse_filter(
        cfg,
        gate.entry,
        phase="merge",
        target_ref="main",
        integration_branch="main",
        settings=_never,
    )
    assert built is None


def _sends(monkeypatch, tmp_path) -> list[list[str]]:
    """The gate requests the router sends; each fails, so the key then runs here."""
    sent: list[list[str]] = []

    class Recording(FakeRemoteBackend):
        def submit(self, request):
            sent.append([item.key for item in request.keys])
            raise RemoteBackendError("no network")

    monkeypatch.setattr(
        validation_routing,
        "backend_for",
        lambda entry, **_k: Recording(workdir=tmp_path / "remote", name=entry.name),
    )
    return sent


def test_with_no_result_the_merge_of_one_bead_sends_the_key(gate, monkeypatch, tmp_path):
    sent = _sends(monkeypatch, tmp_path)
    ran, out = gate.run(gate.c0, _merged(gate), _listed(gate), **LANDS)
    assert sent and all("unit" in keys for keys in sent), out
    assert UNIT in ran


@pytest.mark.parametrize("how", ["not the mark", "not listed", "local red"])
def test_nothing_else_sends_at_finish(gate, monkeypatch, tmp_path, how):
    sent = _sends(monkeypatch, tmp_path)
    head = _merged(gate)
    if how == "local red":
        gate.record(head, 1)
        gate.record(head, 1, cmd=DOCS)
    cfg = gate.cfg(share=None) if how == "not listed" else _listed(gate)
    ran, _out = gate.run(
        gate.c0, head, cfg, **({**MERGE, "bead": "bh-x"} if how == "not the mark" else LANDS)
    )
    assert sent == [] and UNIT in ran


# ---- the send and the wait --------------------------------------------------------------------


class _Trust(_rr.Trust):
    wait = 900

    def merge_wait_seconds(self, name: str) -> int:
        return self.wait

    def attest(self, entry, key, boundary, tree, cmd_hash, result):
        return object.__new__(Accepted)  # only its type is read


def _sent(tmp_path, trust=None, boundary="finish", **fake_kw):
    backend = _rr.fake(tmp_path, **fake_kw)
    trust = trust or _Trust({"*": "local"})
    router, seen = _rr.router(tmp_path, trust, backend, boundary=boundary)
    return backend, router, seen


def test_a_green_run_within_the_wait_needs_no_local_run(tmp_path):
    backend, router, _seen = _sent(tmp_path)
    gate = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    runs = _rr.LocalRuns()
    assert gate.finish(runs) == {"stateful": 0} and runs.ran == [] and backend.cancels == 0


@pytest.mark.parametrize("wait", [7, 900])
def test_a_stuck_run_is_cancelled_at_the_wait_and_the_key_runs_here(tmp_path, wait):
    trust = _Trust({"*": "local"})
    trust.wait = wait
    backend, router, seen = _sent(tmp_path, trust)
    clock = router.io.clock
    clock.fakes = []  # nothing ever advances
    router.io.pacing = replace(
        router.io.pacing, first_delay=5, max_delay=60, factor=2, find_within=10_000
    )
    gate = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    runs = _rr.LocalRuns()
    assert gate.finish(runs) == {"stateful": 0} and runs.ran == ["stateful"]
    assert clock.now == wait  # the last sleep is cut to the bound
    assert backend.cancels == 1
    assert any("merge_wait_seconds" in line for line in seen.lines)
    assert router.ledger.breaker_reason("gh") is None
    assert router.ledger.in_flight() == {}
    gate.close()


def test_the_wait_bound_is_read_at_finish_only(tmp_path):
    trust = _Trust({"*": "local"})
    trust.wait = 3
    backend, router, seen = _sent(tmp_path, trust, boundary="submit")
    gate = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    gate.finish(_rr.LocalRuns())
    assert not any("merge_wait_seconds" in line for line in seen.lines) and backend.cancels == 0


@pytest.mark.parametrize("policy", ["local", "fail"])
def test_a_github_red_gives_way_to_a_local_run(tmp_path, policy):
    backend = _rr.fake(tmp_path, failing=_rr.ECVN5W)
    trust = _Trust({"*": policy})
    router, _seen = _rr.router(tmp_path, trust, backend, boundary="finish", shards={"stateful": 6})
    gate = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    runs = _rr.LocalRuns()
    assert gate.finish(runs) == {"stateful": 0} and runs.ran == ["stateful"]
    assert backend.material_calls == []


def test_a_cancelled_run_gives_way_to_a_local_run(tmp_path):
    backend, router, _seen = _sent(tmp_path)
    gate = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    backend.cancel(gate.remote[0].entry.ref)
    runs = _rr.LocalRuns()
    assert gate.finish(runs) == {"stateful": 0} and runs.ran == ["stateful"]
    assert router.ledger.in_flight() == {}


@pytest.mark.parametrize("why", ["no network", "expired login"])
def test_a_send_that_fails_leaves_no_run_and_the_key_runs_here(tmp_path, monkeypatch, why):
    def refuse(*_a, **_k):
        raise RemoteBackendError(why)

    monkeypatch.setattr(FakeRemoteBackend, "submit", refuse)
    backend, router, _seen = _sent(tmp_path)
    gate = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    assert gate.local == ["stateful"] and gate.remote == []
    assert router.ledger.entries() == [] and backend.cancels == 0
    gate.close()


def test_ctrl_c_in_the_wait_cancels_the_run(tmp_path):
    backend, router, _seen = _sent(tmp_path)
    router.io.clock.fakes = []

    def interrupt(_seconds):
        raise KeyboardInterrupt

    router.io.sleep = interrupt
    gate = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    with pytest.raises(KeyboardInterrupt):
        try:
            gate.finish(_rr.LocalRuns())
        finally:
            gate.close()
    assert backend.cancels == 1 and router.ledger.in_flight() == {}


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_sigterm_unwinds_instead_of_killing_the_merge(sig):
    seen: list[int] = []
    previous = signal.signal(sig, lambda signum, _frame: seen.append(signum))
    try:
        outer = signal.getsignal(sig)
        with pytest.raises(SystemExit) as stopped:
            with selective_validation._unwind_on_signal():
                os.kill(os.getpid(), sig)
                signal.sigtimedwait([], 0)  # let the handler run
        assert stopped.value.code == 128 + sig and seen == []
        assert signal.getsignal(sig) is outer
    finally:
        signal.signal(sig, previous)


def test_an_ignored_signal_stays_ignored():
    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        with selective_validation._unwind_on_signal():
            assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, previous)


# ---- the keys that fall back -------------------------------------------------------------------

HEAVY = ("stateful", "root-composition", "rust")


class _Grouping:
    """A key runner that takes a group, all but ``refused``; records what ran where."""

    def __init__(self, *refused: str) -> None:
        self.refused = refused
        self.groups: list[list[str]] = []
        self.alone: list[str] = []

    def __call__(self, cmd: str) -> int:
        self.alone.append(cmd)
        return 0

    def run_group(self, _engine, keys, *, report, **_k):
        self.groups.append(sorted(key.name for key in keys))
        result = GroupResult()
        for key in keys:
            if key.name in self.refused:
                result.fallback[key.name] = "it does not fit"
                continue
            result.outcomes[key.name] = KeyOutcome(key.name, 0, 1.0)
            report(result.outcomes[key.name])
        return result


def _fall_back(tmp_path, monkeypatch, runner, **kw) -> int:
    """``_run_keys`` over a gate whose three remote runs were all cancelled."""
    monkeypatch.setattr(selective_validation, "historical_costs", lambda *_a: {})
    monkeypatch.setattr(selective_validation, "_side_by_side_engine", lambda *_a: object())
    backend, router, _seen = _sent(tmp_path)
    routed = router.start([_rr.key(name) for name in HEAVY], _rr.CANDIDATE)
    for remote in routed.remote:
        backend.cancel(remote.entry.ref)
    keys = AttestConfig.model_validate(
        {"keys": [{"name": n, "cmd": f"just attest-{n}", "policy": "required"} for n in HEAVY]}
    ).keys
    return selective_validation._run_keys(
        {},
        {},
        runner,
        by_name={key.name: key for key in keys},
        names=[],
        active_keys=keys,
        outcomes={},
        unaffected_run=dict.fromkeys(HEAVY, False),
        fail_fast=False,
        stopped_after="",
        precheck_red=False,
        validation_started=0.0,
        gate=routed,
        **kw,
    )


def test_fallen_back_keys_of_a_bead_merge_run_side_by_side(tmp_path, monkeypatch):
    runner = _Grouping()
    assert _fall_back(tmp_path, monkeypatch, runner, group_fallback=True) == 0
    assert runner.groups == [sorted(HEAVY)] and runner.alone == []


def test_fallen_back_keys_the_group_cannot_take_run_one_at_a_time(tmp_path, monkeypatch):
    runner = _Grouping("rust")
    assert _fall_back(tmp_path, monkeypatch, runner, group_fallback=True) == 0
    assert runner.alone == ["just attest-rust"]


def test_fallen_back_keys_of_any_other_gate_stay_one_at_a_time(tmp_path, monkeypatch):
    runner = _Grouping()
    assert _fall_back(tmp_path, monkeypatch, runner) == 0
    assert runner.groups == [] and len(runner.alone) == len(HEAVY)


# ---- every other caller of the evaluator at the integration branch -------------------------------

#: How each caller other than the merge of one bead names its gate onto ``main``.
OTHER_CALLERS = {
    "push-main hook's missing keys": {"phase": "push-main"},
    "release bump's local run": {"phase": "release"},
    "release attest (routed)": {"phase": "release", "bead": "bh-x"},
    "epic finish": {"phase": "molecule", "bead": "bh-x"},
    "epic finish, after the land": {"phase": "postland", "bead": "bh-x"},
    "union": {"phase": "union", "bead": "bh-x"},
}


def _perfect_green(gate) -> str:
    """A head whose every remote result is there, at the columns a reader could take it from."""
    head = _merged(gate)
    gate.plant(head, "submit")
    gate.plant(head)  # finish-exact
    gate.plant(head, _sp.RELEASE)
    return head


@pytest.mark.parametrize("how", OTHER_CALLERS)
def test_another_caller_with_finish_accepted_runs_here_as_today(gate, monkeypatch, tmp_path, how):
    head = _perfect_green(gate)
    sent = _sends(monkeypatch, tmp_path)
    _forbid_reads(monkeypatch)
    args = {"target": "main", **OTHER_CALLERS[how]}
    today, _out = gate.run(gate.c0, head, gate.cfg(share=True), **args)
    listed, out = gate.run(gate.c0, head, _listed(gate, share=True), **args)
    assert sorted(listed) == sorted(today) == [DOCS, UNIT]
    assert sent == [] and REUSED not in out and _sp.CARRIED not in out


@pytest.mark.parametrize("caller", ["_attest_remote_local", "_release_push_local"])
def test_the_releases_own_local_runs_take_no_remote_result(gate, monkeypatch, tmp_path, caller):
    head = _perfect_green(gate)
    sent = _sends(monkeypatch, tmp_path)
    ran: list[str] = []

    class Runner:
        def __init__(self, *_a, **_k):
            self.kwargs = {}

        def __call__(self, cmd: str) -> int:
            ran.append(cmd)
            return 0

    monkeypatch.setattr(validation_key_runner, "CheckoutKeyRunner", Runner)
    gate.wire()
    cfg = _listed(gate, share=True)
    label = release_label(head)
    if caller == "_attest_remote_local":
        rc = release._attest_remote_local(gate.entry, cfg, "just check", gate.repo, head, label)
    else:
        rc = release._release_push_local(gate.entry, cfg, "just check", gate.repo, head)
    assert rc == 0 and sorted(ran) == [DOCS, UNIT] and sent == []


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_only_the_bead_merge_marks_a_gate():
    """The mark is how ``finish`` accepts anything, so only the merge of one bead sets it."""
    root = Path(__file__).resolve().parents[1] / "src" / "beadhive"
    marking = {
        path.name
        for path in root.rglob("*.py")
        if re.search(r"lands_bead=True|\"lands_bead\": True", path.read_text())
    }
    assert marking == {"work_merge.py", "selective_validation.py"}


# ---- only a leaf bead is marked --------------------------------------------------------------


def _land(*branches: str, data=("task",), unreadable: bool = False):
    """An api whose hive holds ``branches`` and whose bead is of type ``data``."""

    def show(_bead, _main):
        if unreadable:
            raise OSError("no tracker")
        return {"issue_type": data[0]} if data else None

    return SimpleNamespace(
        bd=SimpleNamespace(show=show),
        _is_epic=work_guards.is_epic,
        worktree=SimpleNamespace(
            _BEAD_PREFIX="wt/bead/",
            _branch_exists=lambda _main, branch: branch in branches,
            _container_at=lambda _main, bead: (
                f"wt/bead/epic/{bead}" if f"wt/bead/epic/{bead}" in branches else ""
            ),
        ),
    )


LEAF = "wt/bead/issue/bh-x"
CONTAINER = "wt/bead/epic/bh-x"


@pytest.mark.parametrize(
    "api,leaf",
    [
        (_land(LEAF), True),
        (_land(CONTAINER, data=("epic",)), False),
        (_land(LEAF, data=("epic",)), False),
        (_land(LEAF, CONTAINER), False),
        (_land("wt/batch/g"), False),
        (_land(LEAF, data=()), False),
        (_land(LEAF, data=("",)), False),
        (_land(LEAF, unreadable=True), False),
    ],
)
def test_only_a_leaf_bead_can_be_marked(api, leaf):
    assert work_merge._lands_leaf_bead(api, Path("/main"), "bh-x") is leaf


@pytest.mark.parametrize("kind,branch,marked", [("task", LEAF, True), ("epic", CONTAINER, False)])
def test_the_merge_run_of_a_plain_merge_is_marked_for_a_leaf_only(
    monkeypatch, kind, branch, marked
):
    """``_postland_bead_rc`` is the run of both call sites: the land and a rerun over it."""
    api = _land(branch, data=(kind,))
    seen: dict = {}
    api.config = SimpleNamespace(
        validate_cmd=lambda *_a, **_k: "just check",
        validation_bypass_enabled=lambda *_a: False,
    )
    api.selective_validation = SimpleNamespace(
        configured=lambda *_a: True, run=lambda *_a, **k: seen.update(k) or 0
    )
    api.worktree.clone_for_branch = lambda *_a: Path("/main")
    api.otel = SimpleNamespace(count_validation=lambda *_a: None)
    monkeypatch.setattr(attested_validation, "may_accept_at", lambda *_a: True)
    monkeypatch.setattr(validation_key_runner, "CheckoutKeyRunner", lambda *_a, **_k: None)
    args = (api, {}, {}, Path("/main"), "main", "pre", "bh-x", True)
    assert work_merge._postland_bead_rc(*args, lands_bead=True) == 0
    assert seen.get("lands_bead", False) is marked


# ---- a red recorded during the wait ----------------------------------------------------------


@pytest.mark.parametrize("red", ["", "a local red"])
def test_a_red_recorded_while_waiting_runs_the_key_here(tmp_path, monkeypatch, red):
    monkeypatch.setattr(selective_validation, "historical_costs", lambda *_a: {})
    _backend, router, _seen = _sent(tmp_path)
    routed = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    keys = AttestConfig.model_validate(
        {"keys": [{"name": "stateful", "cmd": "just attest-stateful", "policy": "required"}]}
    ).keys
    ran: list[str] = []
    rc = selective_validation._run_keys(
        {},
        {},
        lambda cmd: ran.append(cmd) or 1,
        by_name={"stateful": keys[0]},
        names=[],
        active_keys=keys,
        outcomes={},
        unaffected_run={"stateful": False},
        fail_fast=False,
        stopped_after="",
        precheck_red=False,
        validation_started=0.0,
        gate=routed,
        red_on_arrival=lambda _name: red,
    )
    assert (rc, ran) == ((1, ["just attest-stateful"]) if red else (0, []))


@pytest.mark.parametrize("waited,left", [(0.0, 9), (7.0, 2), (30.0, 0)])
def test_what_was_waited_before_the_slot_counts_against_the_same_bound(tmp_path, waited, left):
    """PE.4 step 2b (bh-l7z0dv): ``merge_wait_seconds`` is spent once, not once per wait."""
    trust = _Trust({"*": "local"})
    trust.wait = 9
    _backend, router, _seen = _sent(tmp_path, trust)
    router.waited = waited
    gate = router.start([_rr.key("stateful")], _rr.CANDIDATE)
    (remote,) = gate.remote
    assert remote.wait_until - router.io.clock() == left
    gate.close()
