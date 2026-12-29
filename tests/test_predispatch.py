"""The merged tree's runs, started at submit (trust ADR Amendment PE.4, step 2b; bh-l7z0dv).

Real git repository, route ledger, router, attested store, evaluator and cryptography
(``test_shared_proof``'s gate); the remote runtime is the in-memory fake, its runs signed by the
planted Sigstore and advanced only by a test.  The wait runs on a planted clock.

| Acceptance row | Tests |
|---|---|
| ``predispatch`` off: nothing is read or sent | ``test_off_*`` |
| Submit passes: predicted tree built, missing keys sent, no wait | ``test_send_*`` |
| A run finished unwatched is verified and kept; the merge uses it | ``test_an_unwatched_*`` |
| Run still going: waited for before the slot, bounded once | ``test_the_wait_*`` |
| Main moved: no false match | ``test_main_moved_*`` |
| Bounce, abandon, resubmit: cancelled, no ref left | ``test_cancel_*``, ``test_a_resubmit_*`` |
| Conflict, job limit, no network, held lane: nothing sent | ``test_nothing_is_sent_*`` |

Planted dummy values only.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest
from tests import test_shared_proof as _sp
from tests import test_trust_policy as _tp
from tests.test_shared_proof import REUSED, UNIT
from tests.test_trust_policy import BACKEND, JUNIT, KEY

from beadhive import selective_validation, work
from beadhive.bootstrap import validation_routing
from beadhive.bootstrap.attested_validation import trust_policy_for_hive
from beadhive.modules.work.application import predispatch
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.route_ledger import RouteLedger
from beadhive.modules.work.application.trust_policy import keyless_factory
from beadhive.modules.work.contracts.remote_backend import RemoteBackendError
from beadhive.modules.work.domain import remote_attestation as signed
from harness.synthetic_sigstore import production_claims

_routed_remotes_offline = _tp._routed_remotes_offline
git_env = _tp.git_env
hive = _tp.hive
sigstore = _tp.sigstore
world = _tp.world
gate = _sp.gate

BEAD = "bh-x"
BRANCH = f"wt/bead/issue/{BEAD}"
LISTED = ["submit", "merge", "finish"]
LANDS = {"phase": "merge", "target": "main", "lands_bead": True, "bead": BEAD}


@dataclass
class Signing(FakeRemoteBackend):
    """The fake, each run's ``unit`` key signed as the planted world signs it."""

    world: object = None
    broken: bool = False
    #: Complete a run as it is dispatched, and call ``on_arrival`` as its signature is read.
    at_once: bool = False
    on_arrival: object = None
    submitted: list = field(default_factory=list)
    corrs: dict = field(default_factory=dict)

    def submit(self, request):
        if self.broken:
            raise RemoteBackendError("no network")
        ref = super().submit(request)
        self.submitted.append((ref, [item.key for item in request.keys]))
        return ref

    def dispatch(self, ref, *, corr, **_kwargs):
        self.corrs[ref.ref] = corr
        self.advance(ref)
        if self.at_once:
            self.complete(ref)
        return self.poll(ref).run

    def signed_material(self, ref, key):
        if key != KEY:
            return None, None
        if self.on_arrival is not None:
            self.on_arrival()
        world = self.world
        world.tree, world.commit = ref.tree, ref.commit
        document = world.attestation(ref, shards=1, request__corr=self.corrs[ref.ref])
        data = signed.attestation_text(document).encode()
        artifact = self.workdir / f"signed-{ref.tree[:12]}-{ref.run_id}"
        artifact.mkdir(parents=True, exist_ok=True)
        (artifact / f"junit-{KEY}.xml").write_bytes(JUNIT)
        path = artifact / "attestation.sigstore.jsonl"
        claims = production_claims(sha=world.validator, run_id=ref.run_id, attempt=ref.run_attempt)
        path.write_bytes(world.sigstore.build(data, claims))
        return json.loads(data), path

    def finish(self) -> None:
        for ref, _keys in self.submitted:
            if ref.ref in self.remote_refs:
                self.complete(ref)

    def delete(self, ref):
        self.remote_refs.pop(ref.ref, None)


class World:
    def __init__(self, gate, tmp_path, monkeypatch):
        self.gate, self.monkeypatch = gate, monkeypatch
        self.entry, self.repo = gate.entry, gate.repo
        self.remote = Signing(workdir=tmp_path / "remote", name=BACKEND, world=gate.world)
        monkeypatch.setattr(validation_routing, "backend_for", lambda *_a, **_k: self.remote)
        self.remote.probe = lambda: None
        gate.wire()
        root = gate.world.root
        material = _tp.Material({hashlib.sha256(root).hexdigest(): root})
        factory = keyless_factory(repo=gate.world.repo, integration_branch="main")
        monkeypatch.setattr(
            validation_routing,
            "trust_policy_for_hive",
            lambda *a, **k: trust_policy_for_hive(
                *a, clock=lambda: gate.clock, material=material, verifier_factory=factory, **k
            ),
        )
        self.git("config", "user.name", "planted")
        self.git("config", "user.email", "planted@example.invalid")
        self.git("checkout", "-q", "-b", BRANCH)
        gate.commit({"unit/a.txt": "bead"})
        self.git("checkout", "-q", "main")
        self.cfg = self.config()

    def git(self, *args) -> str:
        return _sp._git(self.repo, *args)

    def config(self, **trust) -> dict:
        trust.setdefault("predispatch", True)
        trust.setdefault("accept_at", LISTED)
        return self.gate.cfg(share=None, **trust)

    def send(self, cfg=None, *, eligible=True) -> str:
        self.gate.capsys.readouterr()
        predispatch.send(
            work,
            cfg or self.cfg,
            self.entry,
            self.repo,
            bead=BEAD,
            branch=BRANCH,
            base="main",
            eligible=lambda: eligible,
        )
        out = self.gate.capsys.readouterr()
        return out.out + out.err

    def wait(self, cfg=None) -> predispatch.Waited:
        return predispatch.wait(
            work, cfg or self.cfg, self.entry, self.repo, bead=BEAD, branch=BRANCH, base="main"
        )

    def runs(self) -> list:
        return RouteLedger(self.gate.root / validation_routing.ROUTES_DIR).entries()

    def refs(self) -> list[str]:
        return self.git("for-each-ref", "--format=%(refname)", "refs/bh/predict/").split()

    def land(self) -> str:
        """The bead's merge onto main, its own commit (another time, the same tree)."""
        self.git("merge", "-q", "--no-ff", "-m", f"chore(merge): bead {BEAD}", BRANCH)
        return self.git("rev-parse", "HEAD")


@pytest.fixture(autouse=True)
def _planted_clock(monkeypatch):
    """No test ever pauses: a wait runs on a planted clock."""
    Clock(monkeypatch)


@pytest.fixture
def ahead(gate, tmp_path, monkeypatch):
    return World(gate, tmp_path, monkeypatch)


class Clock:
    def __init__(self, monkeypatch, on_sleep=None):
        self.now, self.slept, self.on_sleep = 0.0, [], on_sleep
        monkeypatch.setattr(predispatch, "CLOCK", lambda: self.now)
        monkeypatch.setattr(predispatch, "SLEEP", self.sleep)

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(self)


def test_off_reads_and_sends_nothing(ahead, monkeypatch):
    def never(*_a, **_k):
        raise AssertionError("read")

    monkeypatch.setattr(selective_validation, "predicted_runs", never)
    monkeypatch.setattr(selective_validation, "send_ahead", never)
    monkeypatch.setattr(work.worktree, "scratch_merge_no_ff", never)
    off = ahead.config(predispatch=False)
    assert ahead.send(off) == ""
    assert ahead.wait(off) == predispatch.Waited()
    predispatch.cancel(work, off, ahead.entry, ahead.repo, BEAD, why="x")
    assert ahead.runs() == [] and ahead.refs() == [] and ahead.remote.submitted == []


def test_send_sends_the_missing_keys_of_the_merged_tree_and_waits_for_nothing(ahead):
    main = ahead.git("rev-parse", "main")
    out = ahead.send()
    assert "not waiting" in out
    assert sorted(k for _ref, keys in ahead.remote.submitted for k in keys) == [
        "unit"
    ]  # the one trusted key
    assert ahead.git("rev-parse", "main") == main
    entries = ahead.runs()
    assert {(e.predicted, e.state, e.cancel) for e in entries} == {(True, "released", "abandoned")}
    assert {(e.boundary, e.purpose) for e in entries} == {("finish", "gate")}
    assert ahead.refs() == [f"refs/bh/predict/{BEAD}"]
    assert ahead.remote.cancels == 0
    (tree,) = {ref.tree for ref, _keys in ahead.remote.submitted}
    assert tree == ahead.git("rev-parse", f"{ahead.land()}^{{tree}}")


def test_send_twice_for_one_tree_sends_once(ahead):
    ahead.send()
    ahead.send()
    assert len(ahead.remote.submitted) == 1 and ahead.remote.cancels == 0


def test_send_for_a_bead_whose_merge_takes_no_result_sends_nothing(ahead):
    ahead.send(eligible=False)
    assert ahead.remote.submitted == [] and ahead.refs() == []


def test_an_unwatched_run_is_attested_and_the_merge_of_that_tree_uses_it(ahead):
    ahead.send()
    ahead.remote.finish()
    base = ahead.git("rev-parse", "main")

    assert ahead.wait().exhausted is False
    said = ahead.gate.capsys.readouterr()
    assert "unit of a run sent ahead on gh-phase2: accepted" in said.out + said.err, said

    assert ahead.runs() == [] and ahead.refs() == [] and ahead.remote.remote_refs == {}
    head = ahead.land()
    ahead.remote.broken = True  # whatever the gate would still send runs here
    ran, out = ahead.gate.run(base, head, ahead.config(), **LANDS)
    assert UNIT not in ran and REUSED in out and "verified at finish" in out


def test_the_wait_is_for_the_run_of_the_merges_tree_and_ends_when_it_does(ahead, monkeypatch):
    ahead.send()
    clock = Clock(monkeypatch, lambda c: ahead.remote.finish() if len(c.slept) == 2 else None)
    waited = ahead.wait()
    assert len(clock.slept) == 2 and waited.seconds == clock.now and not waited.exhausted
    assert ahead.runs() == [] and ahead.remote.cancels == 0


def test_the_wait_is_bounded_and_stops_the_run(ahead, monkeypatch):
    cfg = ahead.config(merge_wait_seconds=100)
    ahead.send(cfg)
    clock = Clock(monkeypatch)
    waited = ahead.wait(cfg)
    assert waited == predispatch.Waited(100.0, True) and clock.now == 100.0
    assert ahead.remote.cancels == 1
    assert ahead.runs() == [] and ahead.refs() == [] and ahead.remote.remote_refs == {}


def test_main_moved_the_run_is_of_no_merge_and_is_stopped(ahead):
    ahead.send()
    ahead.remote.finish()
    ahead.gate.docs("moved")
    base = ahead.git("rev-parse", "main")

    assert ahead.wait() == predispatch.Waited(ahead.wait().seconds, False)

    head = ahead.land()
    ahead.remote.broken = True  # whatever the gate would still send runs here
    ran, out = ahead.gate.run(base, head, ahead.config(), **LANDS)
    assert UNIT in ran and REUSED not in out
    assert [e for e in ahead.runs() if e.predicted] == [] and ahead.refs() == []


def test_a_resubmit_stops_the_old_run_before_sending_the_new_tree(ahead):
    ahead.send()
    ahead.git("checkout", "-q", BRANCH)
    ahead.gate.commit({"unit/a.txt": "again"})
    ahead.git("checkout", "-q", "main")
    ahead.send()
    assert ahead.remote.cancels == 1 and len(ahead.remote.submitted) == 2
    entries = ahead.runs()
    assert {e.ref.tree for e in entries} == {ahead.remote.submitted[-1][0].tree}
    assert set(ahead.remote.remote_refs) == {e.ref.ref for e in entries}


def test_cancel_stops_the_run_and_leaves_no_ref(ahead):
    ahead.send()
    predispatch.cancel(work, ahead.cfg, ahead.entry, ahead.repo, BEAD, why="bounced")
    assert ahead.remote.cancels == 1
    assert ahead.runs() == [] and ahead.refs() == [] and ahead.remote.remote_refs == {}


def test_cancel_that_fails_leaves_a_request_the_orphan_pass_cancels(ahead, monkeypatch):
    ahead.send()

    def down(_ref):
        raise RemoteBackendError("no network")

    monkeypatch.setattr(ahead.remote, "cancel", down)
    predispatch.cancel(work, ahead.cfg, ahead.entry, ahead.repo, BEAD, why="abandoned")
    states = {(e.predicted, e.cancel, e.state) for e in ahead.runs()}
    assert states == {(False, "none", "released")}
    monkeypatch.undo()
    monkeypatch.setattr(validation_routing, "backend_for", lambda *_a, **_k: ahead.remote)
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)
    RouteLedger(ahead.gate.root / validation_routing.ROUTES_DIR).reclaim(
        {BACKEND: ahead.remote}, lambda *_a: None, max_age_s=3600
    )
    assert ahead.remote.cancels == 1


@pytest.mark.parametrize("why", ["conflict", "network", "job limit", "lane"])
def test_nothing_is_sent(ahead, monkeypatch, why):
    if why == "conflict":
        ahead.gate.commit({"unit/a.txt": "main's own"})
    elif why == "network":
        ahead.remote.broken = True
    elif why == "lane":
        lane = SimpleNamespace(held=lambda: object())
        monkeypatch.setattr(selective_validation, "release_lane_for", lambda: lane)
    else:
        monkeypatch.setattr(RouteLedger, "in_flight", lambda _self, _name: 1000)
    out = ahead.send()
    assert ahead.remote.submitted == [] and ahead.runs() == [] and ahead.refs() == []
    assert "not waiting" not in out


@pytest.mark.parametrize("red", [False, True])
def test_a_red_recorded_during_the_wait_of_the_merge_gate_runs_here(ahead, red):
    """``red_on_arrival`` through the real gate: the red is recorded after the gate first read
    its history, while the remote green is on its way (``rev/osprey``'s leftover)."""
    base = ahead.git("rev-parse", "main")
    head = ahead.land()
    ahead.remote.at_once = True
    if red:
        ahead.remote.on_arrival = lambda: ahead.gate.record(head, 1)

    ran, out = ahead.gate.run(base, head, ahead.config(predispatch=False), **LANDS)

    assert ahead.remote.submitted, out
    assert (UNIT in ran) is red, out
    assert ("local red" in out) is red, out
