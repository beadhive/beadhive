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
from tests.test_trust_policy import BACKEND, CMD_HASH, JUNIT, KEY

from beadhive import selective_validation, validation_admission_port, work
from beadhive.bootstrap import validation_routing
from beadhive.bootstrap.attested_validation import trust_policy_for_hive
from beadhive.modules.work.application import predispatch, remote_backend_routed, route_ledger
from beadhive.modules.work.application.attested_store import AttestedStore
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
    #: Sign a failed outcome (with ``failing`` naming the shard).
    red: bool = False
    on_arrival: object = None
    #: A send-ahead looks for no run (the run is found later, by correlation id).
    lazy: bool = False
    lookups: list = field(default_factory=list)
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

    def dispatch_only(self, ref, *, corr, **_kwargs):
        if not self.lazy:
            return self.dispatch(ref, corr=corr)
        self.corrs[ref.ref] = corr
        return ref

    def find_dispatched(self, ref, *, corr):
        self.lookups.append(corr)
        if self.poll(ref).run.run_id is None:
            self.advance(ref)
        return self.poll(ref).run

    def cancel(self, ref):
        if ref.run_id is None:  # as GitHub: a run is cancelled by its id
            raise RemoteBackendError("no run id to cancel")
        super().cancel(ref)

    def signed_material(self, ref, key):
        if key != KEY:
            return None, None
        if self.on_arrival is not None:
            self.on_arrival()
        world = self.world
        world.tree, world.commit = ref.tree, ref.commit
        changes = {"outcome": "fail", "exit_code": 1} if self.red else {}
        document = world.attestation(ref, shards=1, request__corr=self.corrs[ref.ref], **changes)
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

    def stopped(self) -> bool:
        """Every request still in the ledger is a cancelled one, kept for its ingest."""
        return all(e.cancel == "cancelled" for e in self.runs())

    def collect(self) -> None:
        selective_validation.predicted_runs(self.entry, self.cfg, BEAD, collect=True)

    def red_recorded(self, tree: str) -> str:
        return AttestedStore(self.gate.root).red_reported(tree, CMD_HASH, KEY)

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
    assert waited == predispatch.Waited(100.0, True, True) and clock.now == 100.0
    assert ahead.remote.cancels == 1
    assert ahead.stopped() and ahead.refs() == [] and ahead.remote.remote_refs == {}


def test_main_moved_the_run_is_of_no_merge_and_is_stopped(ahead):
    ahead.send()
    ahead.remote.finish()
    ahead.gate.docs("moved")
    base = ahead.git("rev-parse", "main")

    assert ahead.wait().slept is False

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
    (entry,) = [e for e in ahead.runs() if e.cancel == "abandoned"]
    assert entry.ref.tree == ahead.remote.submitted[-1][0].tree
    assert list(ahead.remote.remote_refs) == [entry.ref.ref]


def test_cancel_stops_the_run_and_leaves_no_ref(ahead):
    ahead.send()
    predispatch.cancel(work, ahead.cfg, ahead.entry, ahead.repo, BEAD, why="bounced")
    assert ahead.remote.cancels == 1
    assert ahead.stopped() and ahead.refs() == [] and ahead.remote.remote_refs == {}
    ahead.collect()
    assert ahead.runs() == []


def test_cancel_that_fails_leaves_a_request_the_orphan_pass_cancels(ahead, monkeypatch):
    ahead.send()

    def down(_ref):
        raise RemoteBackendError("no network")

    monkeypatch.setattr(ahead.remote, "cancel", down)
    predispatch.cancel(work, ahead.cfg, ahead.entry, ahead.repo, BEAD, why="abandoned")
    states = {(e.predicted, e.cancel, e.state) for e in ahead.runs()}
    assert states == {(True, "none", "released")}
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


# ---- what a stopped run had already finished red (rev/merlin) ---------------------------------


@pytest.mark.parametrize("path", ["bounce", "abandon", "resubmit", "main moved"])
def test_a_finished_red_is_recorded_whatever_stops_the_run(ahead, monkeypatch, path):
    ahead.remote.red = True
    ahead.remote.failing = frozenset({KEY})
    ahead.send()
    tree = ahead.remote.submitted[0][0].tree
    ahead.remote.finish()
    assert ahead.red_recorded(tree) == ""  # nobody has read the run yet

    fetch = ahead.remote.fetch
    if path in ("bounce", "abandon"):
        # Neither verb fetches, so a slow or failing download holds up neither.
        monkeypatch.setattr(ahead.remote, "fetch", lambda _ref: pytest.fail("fetched"))
        predispatch.cancel(work, ahead.cfg, ahead.entry, ahead.repo, BEAD, why=path)
        monkeypatch.setattr(ahead.remote, "fetch", fetch)
        assert ahead.remote.remote_refs == {} and ahead.refs() == []
        ahead.collect()
    elif path == "resubmit":
        ahead.git("checkout", "-q", BRANCH)
        ahead.gate.commit({"unit/a.txt": "again"})
        ahead.git("checkout", "-q", "main")
        ahead.send()  # reads nothing: the next pass reads the old run
        ahead.collect()
    else:
        ahead.gate.docs("moved")
        ahead.wait()

    assert "a remote red is recorded" in ahead.red_recorded(tree)


def test_a_fetch_that_fails_keeps_the_stopped_run_for_a_later_pass(ahead, monkeypatch):
    ahead.remote.red = True
    ahead.remote.failing = frozenset({KEY})
    ahead.send()
    tree = ahead.remote.submitted[0][0].tree
    ahead.remote.finish()
    fetch = ahead.remote.fetch

    def down(_ref):
        raise RemoteBackendError("no network")

    monkeypatch.setattr(ahead.remote, "fetch", down)
    ahead.gate.docs("moved")
    waited = ahead.wait()
    assert waited.slept is False  # the merge does not wait for a run of another tree
    assert ahead.red_recorded(tree) == "" and len(ahead.runs()) == 1

    monkeypatch.setattr(ahead.remote, "fetch", fetch)
    ahead.collect()

    assert "a remote red is recorded" in ahead.red_recorded(tree) and ahead.runs() == []


def test_the_ahead_ingest_refuses_a_run_of_another_shard_count(ahead):
    ahead.send()
    path = ahead.gate.root / validation_routing.ROUTES_DIR
    (entry,) = ahead.runs()
    assert dict(entry.shards) == {KEY: 1}
    ledger = RouteLedger(path)
    ledger.hand_off(entry, {KEY: 2})
    ahead.remote.finish()
    ahead.gate.capsys.readouterr()

    ahead.collect()

    out = ahead.gate.capsys.readouterr()
    assert "no whole result" in out.out + out.err
    assert list(AttestedStore(ahead.gate.root).find(entry.ref.tree, CMD_HASH, KEY)) == []


@pytest.mark.parametrize("outcome", ["ok", "nothing came back"])
def test_the_ahead_ingest_tells_the_circuit_breaker(ahead, monkeypatch, outcome):
    ahead.send()
    seen: list = []
    monkeypatch.setattr(RouteLedger, "record_outcome", lambda _s, name, what, _t: seen.append(what))
    ahead.remote.finish()
    if outcome != "ok":
        monkeypatch.setattr(ahead.remote, "fetch", lambda _ref: [])

    ahead.collect()

    assert seen == ["ok" if outcome == "ok" else "unknown"]


@pytest.mark.parametrize("routed_has_it", [False, True])
def test_only_keys_routed_to_an_entry_with_predispatch_are_sent(ahead, routed_has_it):
    """Two entries: that another one has ``predispatch`` sends nothing through this one."""
    cfg = ahead.config(predispatch=routed_has_it)
    other = dict(cfg["work"]["validation_trust"][BACKEND], predispatch=True)
    cfg["work"]["validation_trust"]["gh-other"] = other
    backends = cfg["work"]["validation_routing"]["backends"]
    backends[0].update(max_parallel=4, ref_prefix="refs/heads/bh/validate/first/")
    backends.insert(
        1, dict(backends[0], name="gh-other", ref_prefix="refs/heads/bh/validate/other/")
    )

    out = ahead.send(cfg)

    assert bool(ahead.remote.submitted) is routed_has_it, out
    assert bool(ahead.runs()) is routed_has_it


# ---- the send is bounded, and stands alone (rev/osprey) ---------------------------------------


def test_a_sweep_between_the_ref_and_the_send_does_not_stop_it(ahead, monkeypatch):
    """Another verb's sweep sees no request yet and takes the ref; the send goes all the same."""
    real = selective_validation.send_ahead

    def swept(*a, **k):
        predispatch._sweep(work, ahead.cfg, ahead.entry, ahead.repo)
        assert ahead.refs() == []
        return real(*a, **k)

    monkeypatch.setattr(selective_validation, "send_ahead", swept)

    out = ahead.send()

    assert len(ahead.remote.submitted) == 1, out
    assert ahead.refs() == [f"refs/bh/predict/{BEAD}"]


def test_a_send_looks_for_no_run_and_the_later_pass_finds_it(ahead):
    ahead.remote.lazy = True
    ahead.send()
    (entry,) = ahead.runs()
    assert entry.predicted and not entry.observed and ahead.remote.lookups == []

    ahead.collect()  # inside the dispatch window: looked for all the same
    ahead.remote.finish()
    ahead.collect()

    assert ahead.remote.lookups and ahead.runs() == []
    assert list(AttestedStore(ahead.gate.root).find(entry.ref.tree, CMD_HASH, KEY))


def test_cancel_finds_a_run_it_never_looked_for(ahead):
    ahead.remote.lazy = True
    ahead.send()

    predispatch.cancel(work, ahead.cfg, ahead.entry, ahead.repo, BEAD, why="bounced")

    assert ahead.remote.cancels == 1 and ahead.stopped() and ahead.remote.remote_refs == {}


def test_every_call_of_a_send_shares_one_budget(ahead, monkeypatch):
    clock = Clock(monkeypatch)
    seen: list = []

    def submit(request):
        seen.append(remote_backend_routed.budget_left())
        clock.now += predispatch.SEND_BUDGET + 1
        seen.append(remote_backend_routed.budget_left())
        raise RemoteBackendError("slow")

    monkeypatch.setattr(ahead.remote, "submit", submit)

    out = ahead.send()

    assert seen == [predispatch.SEND_BUDGET, 0.0]
    assert "stopped after 30s" in out and ahead.runs() == [] and ahead.refs() == []
    assert remote_backend_routed.budget_left() is None


def test_a_spent_budget_starts_no_call_and_a_left_one_bounds_it():
    now = [0.0]
    asked: list = []
    gh = remote_backend_routed.bounded_gh(120, lambda args, timeout: asked.append(timeout))

    def make(git_timeout, push_timeout):
        def run(args, **_kwargs):
            asked.append((git_timeout, push_timeout))

        return run

    git = remote_backend_routed.bounded_git(60, 300, make)
    gh([]), git(["push"])
    assert asked == [120, (60, 300)]
    asked.clear()
    with remote_backend_routed.time_budget(30, lambda: now[0]):
        now[0] = 20.0
        gh([]), git(["push"])
        assert asked == [10.0, (10.0, 10.0)]
        now[0] = 31.0
        spent = remote_backend_routed.NOT_STARTED
        assert gh([]).returncode == spent and git(["push"]).returncode == spent
        assert len(asked) == 2


RUN_URL = "https://github.com/planted/repo/actions/runs/77\n"


@pytest.mark.parametrize(
    "code,said,run_id",
    [
        (0, RUN_URL, 77),  # the printed run, queued or not
        (0, "planted", None),
        (124, "planted", None),  # timed out: maybe accepted, looked for later
        (1, "planted", RemoteBackendError),
        (125, "planted", RemoteBackendError),
    ],
)
def test_a_send_dispatches_with_one_gh_call(monkeypatch, code, said, run_id):
    calls: list = []

    def gh(args):
        calls.append(list(args[:2]))
        return remote_backend_routed.GhResult(code, said, "")

    backend = SimpleNamespace(
        dispatched=True,
        name="gh",
        integration_branch="main",
        workflow_file="validate-dispatch.yml",
        gh=gh,
    )
    monkeypatch.setattr(
        remote_backend_routed, "dispatch_command", lambda ref, **_k: ["workflow", "run"]
    )
    only = remote_backend_routed.RoutedGhActionsBackend.dispatch_only
    ref = SimpleNamespace(repository="planted/repo", with_run=lambda n, attempt: (n, attempt))

    if run_id is RemoteBackendError:
        with pytest.raises(RemoteBackendError):
            only(backend, ref, corr="c", sign=False)
    else:
        got = only(backend, ref, corr="c", sign=False)
        assert got == ((run_id, 1) if run_id else ref)
    assert calls == [["workflow", "run"]]


@pytest.mark.parametrize(
    "said", ["no artifact matches any of the names or patterns provided", "HTTP 502"]
)
def test_signed_material_tells_no_artifact_from_a_failed_download(tmp_path, said):
    backend = SimpleNamespace(
        workdir=tmp_path, gh=lambda _args: remote_backend_routed.GhResult(1, "", said)
    )
    ref = SimpleNamespace(run_id=7, run_attempt=1, repository="planted/repo")
    read = remote_backend_routed.RoutedGhActionsBackend.signed_material

    if said.startswith("no artifact"):
        assert read(backend, ref, KEY) == (None, None)
    else:
        with pytest.raises(RemoteBackendError):
            read(backend, ref, KEY)


# ---- what a send or a failed read must not close (rev/osprey, round 3) ------------------------


def test_a_run_sent_without_a_run_id_holds_its_job(ahead):
    ahead.remote.lazy = True
    ahead.send()
    ledger = RouteLedger(ahead.gate.root / validation_routing.ROUTES_DIR)
    assert not ahead.runs()[0].observed and ledger.in_flight() == {BACKEND: 1}


def test_a_send_reads_and_closes_no_earlier_run(ahead, monkeypatch):
    ahead.remote.red = True
    ahead.remote.failing = frozenset({KEY})
    ahead.send()
    tree = ahead.remote.submitted[0][0].tree
    ahead.remote.finish()
    ahead.git("checkout", "-q", BRANCH)
    ahead.gate.commit({"unit/a.txt": "again"})
    ahead.git("checkout", "-q", "main")
    fetch = ahead.remote.fetch
    monkeypatch.setattr(ahead.remote, "fetch", lambda _ref: pytest.fail("fetched in a send"))

    ahead.send()

    assert len(ahead.remote.submitted) == 2 and len(ahead.runs()) == 2
    monkeypatch.setattr(ahead.remote, "fetch", fetch)
    ahead.collect()
    assert "a remote red is recorded" in ahead.red_recorded(tree)


def test_a_failed_signature_download_keeps_the_run_for_a_later_pass(ahead, monkeypatch):
    ahead.remote.red = True
    ahead.remote.failing = frozenset({KEY})
    ahead.send()
    tree = ahead.remote.submitted[0][0].tree
    ahead.remote.finish()
    seen: list = []
    monkeypatch.setattr(RouteLedger, "record_outcome", lambda _s, _n, what, _t: seen.append(what))
    material = ahead.remote.signed_material

    def down(_ref, _key):
        raise RemoteBackendError("HTTP 502")

    monkeypatch.setattr(ahead.remote, "signed_material", down)
    errors: dict = {}
    selective_validation.predicted_runs(ahead.entry, ahead.cfg, BEAD, collect=True, errors=errors)
    assert list(errors.values()) == ["fetch"] and len(ahead.runs()) == 1
    assert ahead.remote.remote_refs != {} and ahead.red_recorded(tree) == "" and seen == []

    monkeypatch.setattr(ahead.remote, "signed_material", material)
    ahead.collect()

    assert "a remote red is recorded" in ahead.red_recorded(tree)
    assert ahead.runs() == [] and ahead.remote.remote_refs == {} and len(seen) == 1


def test_a_run_that_never_ingests_is_dropped_at_max_age(ahead):
    ahead.send()
    ahead.remote.finish()
    root = ahead.gate.root / validation_routing.ROUTES_DIR
    (entry,) = ahead.runs()

    def deferred(*_a):
        raise route_ledger.IngestDeferred("planted")

    young = RouteLedger(root, now=lambda: entry.opened_at + 10)
    (kept,) = young.reclaim({BACKEND: ahead.remote}, deferred, max_age_s=60)
    assert kept.action == "pending" and len(ahead.runs()) == 1

    old = RouteLedger(root, now=lambda: entry.opened_at + 61)
    (gone,) = old.reclaim({BACKEND: ahead.remote}, deferred, max_age_s=60)
    assert gone.action == "expired" and ahead.runs() == []


def test_a_send_takes_no_identity_lock(ahead, monkeypatch):
    def locked(*_a, **_k):
        pytest.fail("identity lock taken")

    monkeypatch.setattr(validation_admission_port, "remote_placement", locked)

    out = ahead.send()

    assert len(ahead.remote.submitted) == 1, out


def test_a_send_runs_no_merge_hook(ahead):
    hook = ahead.repo / ".git" / "hooks" / "commit-msg"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)

    out = ahead.send()

    assert len(ahead.remote.submitted) == 1, out


@pytest.mark.parametrize("at", ["submit", "dispatch"])
def test_ctrl_c_during_a_send_is_not_a_traceback(ahead, monkeypatch, at):
    def interrupted(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(ahead.remote, "submit" if at == "submit" else "dispatch", interrupted)

    out = ahead.send()

    assert "interrupted; the submit stands" in out
    assert all(e.cancel == "cancelled" or not e.predicted for e in ahead.runs())


def test_a_send_that_fails_does_not_count_against_the_entry(ahead, monkeypatch):
    seen: list = []
    monkeypatch.setattr(RouteLedger, "record_outcome", lambda _s, name, what, _t: seen.append(what))
    ahead.remote.broken = True

    ahead.send()

    assert seen == []


@pytest.mark.parametrize("read", ["poll", "fetch"])
def test_a_run_that_cannot_be_read_is_not_waited_for(ahead, monkeypatch, read):
    ahead.send()
    ahead.remote.finish()

    def down(_ref):
        raise RemoteBackendError("no network")

    monkeypatch.setattr(ahead.remote, read, down)
    clock = Clock(monkeypatch)

    waited = ahead.wait()

    looks = 1 if read == "fetch" else predispatch.MAX_READ_ERRORS
    assert len(clock.slept) == looks - 1 and waited.exhausted is False
    assert ahead.stopped()


def test_a_conflict_on_resubmit_stops_the_old_run(ahead):
    ahead.send()
    ahead.gate.commit({"unit/a.txt": "main's own"})

    ahead.send()

    assert ahead.remote.cancels == 1 and ahead.refs() == []


def test_the_wait_stops_a_run_of_another_tree(ahead):
    ahead.send()
    ahead.gate.docs("moved")

    waited = ahead.wait()

    assert ahead.remote.cancels == 1 and not waited.slept


@pytest.mark.parametrize("failing", ["cancel_predicted", "predicted_runs"])
def test_cancel_and_wait_never_raise(ahead, monkeypatch, failing):
    ahead.send()

    def boom(*_a, **_k):
        raise RuntimeError("planted")

    monkeypatch.setattr(selective_validation, failing, boom)

    predispatch.cancel(work, ahead.cfg, ahead.entry, ahead.repo, BEAD, why="bounced")
    predispatch.wait(
        work, ahead.cfg, ahead.entry, ahead.repo, bead=BEAD, branch=BRANCH, base="main"
    )
