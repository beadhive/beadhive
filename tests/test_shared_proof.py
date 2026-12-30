"""Shared results before the integration branch (trust ADR Amendment PE, step 1; bh-fy971z).

The real evaluator (``selective_validation.run``) over a real git repository, the real local
ledger and attested store, the production verifier and real cryptography (``test_trust_policy``'s
planted Sigstore).  Impact is the real fail-closed resolver over a two-directory backend: ``unit/``
and ``docs/``.  No network, no wall clock in an assertion, planted dummies only.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace

import pytest
from tests import test_trust_policy as _tp
from tests import test_validation_remote_red_router as _rr
from tests.test_trust_finish_exact import FACTS
from tests.test_trust_policy import (
    BACKEND,
    CMD_HASH,
    DAY,
    ENTRY,
    KEY,
    NOW,
    Material,
    _edge_cfg,
    _git,
    _trust_dict,
)

from beadhive import selective_validation, validation_ledger, validation_records
from beadhive.adapters.impact_git import GitTreeDiff
from beadhive.bootstrap import attested_validation, validation_routing
from beadhive.modules.work.application.attested_store import (
    ATTESTED_DIR,
    TRUST_REPORTS_DIR,
    AttestedStore,
)
from beadhive.modules.work.application.impact import FailClosedResolver
from beadhive.modules.work.application.trust_policy import keyless_factory
from beadhive.modules.work.application.validation_router import Candidate
from beadhive.modules.work.contracts.trust_seam import (
    COLUMNS,
    Accepted,
    FinishCandidate,
    LedgerFacts,
)
from beadhive.modules.work.domain.impact import BackendImpact
from beadhive.modules.work.domain.landing_boundary import release_label

# The world fixtures, resolved by name (test_trust_policy's own; autouse included).
_routed_remotes_offline = _tp._routed_remotes_offline
git_env = _tp.git_env
hive = _tp.hive
sigstore = _tp.sigstore
world = _tp.world

_REAL_REUSE_FILTER = attested_validation.reuse_filter
EXACT = "finish-exact"
RELEASE = "release-exact"
BEAD = "wt/bead/issue/bh-x"
CONTAINER = "wt/bead/epic/bh-e"
UNIT, DOCS = "just attest-unit", "just attest-docs"
CARRIED = "unit: carried from shared result at"
REUSED = "unit: remote attestation reused"


class _Backend:
    name = "fake"
    version = "1"

    def analyze(self, request):
        owners = {
            change.path: (change.path.split("/")[0],)
            for change in request.changed
            if change.path.split("/")[0] in ("unit", "docs")
        }
        return BackendImpact(
            backend_version="1",
            owners=owners,
            key_units={"unit": ("unit",), "docs": ("docs",)},
            proven_keys=frozenset({"unit", "docs"}),
            global_inputs=(),
        )


class Gate:
    """One hive: commits, planted remote results, local records and gate runs."""

    def __init__(self, world, hive, monkeypatch, capsys):
        self.world, self.monkeypatch, self.capsys = world, monkeypatch, capsys
        self.entry, self.repo = hive
        self.root = selective_validation.hive_trust_settings(
            {}, self.entry, create=True
        ).validation_root
        self.clock = NOW
        self.c0 = self.commit({"unit/a.txt": "0", "docs/r.md": "0"})

    def commit(self, files: dict[str, str]) -> str:
        for path, text in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "change")
        return _git(self.repo, "rev-parse", "HEAD")

    def docs(self, text: str) -> str:
        """A docs-only commit: ``unit`` is unaffected by it."""
        return self.commit({"docs/r.md": text})

    def tree(self, rev: str) -> str:
        return _git(self.repo, "rev-parse", f"{rev}^{{tree}}")

    def cfg(self, *, share=True, carry=None, keys=("unit", "docs"), **trust) -> dict:
        rule = {"accept_at": ["submit", "merge", EXACT], **trust}
        if share is not None:
            rule["share"] = share
        cfg = _edge_cfg(self.world, trust=_trust_dict(self.world, **rule), keys=keys)
        cfg["work"]["gate"]["carry"] = carry or {}
        for key in cfg["work"]["attest"]["keys"]:
            key["selectors"] = {"fake": f"attest:{key['name']}"}
        return cfg

    def plant(self, rev: str, column: str = EXACT, *, at: float | None = None, **run) -> None:
        """A remote result of ``unit`` at ``rev``'s tree, accepted and recorded at ``column``."""
        self.world.tree, self.world.commit = self.tree(rev), rev
        if column == RELEASE:
            run["bead"] = release_label(rev)
        result = self.world.run(**run)
        if column == RELEASE:
            facts = LedgerFacts(RELEASE, "gate", release_label(rev))
            result = replace(result, ledger=facts)
        if column == EXACT:
            result = replace(result, ledger=replace(FACTS, merge=rev))
        rule = self.world.rule(accept_at=["submit", "merge", EXACT, RELEASE])
        policy = self.world.policy(
            rule, recorder=AttestedStore(self.root, clock=lambda: NOW), shared_land=False
        )
        decision = policy.attest(ENTRY, KEY, column, self.world.tree, CMD_HASH, result)
        assert isinstance(decision, Accepted), decision
        if at is not None:
            for path in (self.root / ATTESTED_DIR / self.world.tree / CMD_HASH).iterdir():
                os.utime(path, (at, at))

    def record(self, rev: str, rc: int, cmd: str = UNIT) -> None:
        validation_ledger.record(self.entry, rev, cmd, rc, cfg=self.cfg())

    def wire(self) -> None:
        """The reuse filter on the planted verifier and clock, and the two-directory impact."""
        material = Material({hashlib.sha256(self.world.root).hexdigest(): self.world.root})
        factory = keyless_factory(repo=self.world.repo, integration_branch="main")
        self.monkeypatch.setattr(
            attested_validation,
            "reuse_filter",
            lambda *a, **k: _REAL_REUSE_FILTER(
                *a, clock=lambda: self.clock, material=material, verifier_factory=factory, **k
            ),
        )
        self.monkeypatch.setattr(
            selective_validation,
            "impact_resolver",
            lambda *a, **k: FailClosedResolver(_Backend(), GitTreeDiff()),
        )

    def run(
        self, base: str, head: str, cfg=None, *, phase="check", target=BEAD, candidate=None, **more
    ) -> tuple[list[str], str]:
        """One gate; what it ran and everything it said."""
        cfg = cfg if cfg is not None else self.cfg()
        self.wire()
        ran: list[str] = []

        def runner(cmd: str) -> int:
            ran.append(cmd)
            return 0

        self.capsys.readouterr()
        rc = selective_validation.run(
            self.entry,
            cfg,
            base_rev=base,
            head_rev=head,
            runner=runner,
            repo_path=str(self.repo),
            phase=phase,
            target_ref=target,
            candidate=candidate,
            **more,
        )
        assert rc == 0
        out = self.capsys.readouterr()
        return ran, out.out + out.err

    def proofs(self) -> set[str]:
        """Every file that could be read as proof of ``unit``."""
        return {
            str(path.relative_to(self.root))
            for folder in ("attested", "carried", "verdicts")
            for path in (self.root / folder).rglob("*")
            if path.is_file() and CMD_HASH in str(path)
        }


@pytest.fixture
def gate(world, hive, monkeypatch, capsys):
    return Gate(world, hive, monkeypatch, capsys)


AT_GATES = [("check", BEAD), ("submit", BEAD), ("merge", CONTAINER)]


# ---- what step 1 accepts ----------------------------------------------------------------------


@pytest.mark.parametrize("phase,target", AT_GATES)
def test_unaffected_key_is_carried_from_the_base_result_of_another_gate(gate, phase, target):
    gate.plant(gate.c0)  # accepted at finish-exact
    head = gate.docs("1")
    ran, out = gate.run(gate.c0, head, phase=phase, target=target)
    assert ran == [DOCS]
    assert f"{CARRIED} {gate.tree(gate.c0)[:12]}" in out


def test_a_release_result_is_carried_from_the_base_and_used_at_its_own_tree(gate):
    gate.plant(gate.c0, RELEASE)
    head = gate.docs("1")
    ran, out = gate.run(gate.c0, head)
    assert ran == [DOCS] and CARRIED in out
    gate.plant(head, RELEASE)
    ran, out = gate.run(gate.c0, head, phase="submit")
    assert ran == [DOCS] and REUSED in out


def test_a_base_without_a_record_carries_from_a_recent_attested_tree(gate):
    gate.plant(gate.c0)
    base = gate.docs("1")
    head = gate.docs("2")
    ran, out = gate.run(base, head)
    assert ran == [DOCS]
    assert f"{CARRIED} {gate.tree(gate.c0)[:12]}" in out


@pytest.mark.parametrize("phase,target", AT_GATES)
def test_the_same_trees_result_from_another_gate_is_used(gate, phase, target):
    head = gate.docs("1")
    gate.plant(head)
    ran, out = gate.run(gate.c0, head, phase=phase, target=target)
    assert ran == [DOCS] and REUSED in out


def test_an_affected_key_is_not_carried(gate):
    gate.plant(gate.c0)
    head = gate.commit({"unit/a.txt": "1"})
    ran, _out = gate.run(gate.c0, head)
    assert UNIT in ran


def test_high_water_off_reads_the_base_tree_only(gate):
    gate.plant(gate.c0)
    base = gate.docs("1")
    ran, _out = gate.run(base, gate.docs("2"), gate.cfg(carry={"high_water": False}))
    assert UNIT in ran


def test_the_number_of_trees_looked_at_is_capped(gate):
    gate.plant(gate.c0, at=1_000)
    other = gate.commit({"unit/a.txt": "1"})  # newer, and unit differs from it to the head
    gate.plant(other, at=2_000)
    base = gate.commit({"unit/a.txt": "0", "docs/r.md": "1"})
    head = gate.docs("2")
    ran, _out = gate.run(base, head, gate.cfg(carry={"max_roots": 1}))
    assert UNIT in ran
    ran, _out = gate.run(base, head, gate.cfg(carry={"max_roots": 2}))
    assert UNIT not in ran


# ---- a red wins -------------------------------------------------------------------------------


def _three(gate):
    """A result at c0 (the high-water source), a base with no record, and a head."""
    gate.plant(gate.c0)
    base = gate.docs("1")
    return {"source": gate.c0, "base": base, "head": gate.docs("2")}


@pytest.mark.parametrize("where", ["head", "base", "source"])
def test_a_local_red_recorded_after_the_green_wins(gate, where):
    revs = _three(gate)
    gate.record(revs[where], 1)
    ran, out = gate.run(revs["base"], revs["head"])
    assert UNIT in ran and CARRIED not in out
    if where != "head":
        assert "a local red" in out


@pytest.mark.parametrize("where", ["head", "base", "source"])
def test_a_red_stays_a_red_behind_a_newer_unfinished_run(gate, where):
    """The ledger's read answers the newest run; a shared result looks at every retained one."""
    revs = _three(gate)
    gate.record(revs[where], 1)
    assert validation_records.begin_run(
        gate.repo,
        bead="bh-x",
        branch=BEAD,
        worktree=gate.repo,
        phase="check",
        sha=revs[where],
        tree=gate.tree(revs[where]),
        command_hash=CMD_HASH,
        command=UNIT,
    )
    ran, out = gate.run(revs["base"], revs["head"])
    assert UNIT in ran and CARRIED not in out and "a local red" in out


def test_a_local_red_bars_the_same_trees_shared_result_and_says_so(gate):
    head = gate.docs("1")
    gate.plant(head)
    gate.record(head, 1)
    ran, out = gate.run(gate.c0, head)
    assert UNIT in ran and REUSED not in out and "a local red" in out


def test_exit_75_is_not_a_red(gate):
    revs = _three(gate)
    gate.record(revs["source"], 75)
    ran, _out = gate.run(revs["base"], revs["head"])
    assert UNIT not in ran


def test_a_red_of_another_command_changes_nothing(gate):
    revs = _three(gate)
    gate.record(revs["source"], 1, cmd=DOCS)
    ran, _out = gate.run(revs["base"], revs["head"])
    assert UNIT not in ran


def test_unreadable_local_history_shares_nothing(gate, monkeypatch):
    revs = _three(gate)
    monkeypatch.setattr(validation_records, "run_store", lambda *_a, **_k: None)
    reds = selective_validation._LocalReds(gate.entry, gate.cfg())
    assert "cannot be read" in reds(gate.tree(revs["source"]), CMD_HASH)


def _remote_red(gate, rev: str) -> None:
    gate.world.tree, gate.world.commit = gate.tree(rev), rev
    result = gate.world.run(outcome="fail", exit_code=1)
    policy = gate.world.policy(recorder=AttestedStore(gate.root, clock=lambda: NOW))
    policy.attest(ENTRY, KEY, "submit", gate.world.tree, CMD_HASH, result)
    assert list((gate.root / TRUST_REPORTS_DIR / gate.world.tree).rglob("*.json"))


@pytest.mark.parametrize("where", ["head", "base", "source"])
def test_a_recorded_remote_red_wins(gate, where):
    revs = _three(gate)
    _remote_red(gate, revs[where])
    ran, out = gate.run(revs["base"], revs["head"])
    assert UNIT in ran and CARRIED not in out and "a remote red is recorded" in out


def test_a_recorded_remote_red_bars_the_same_trees_shared_result(gate):
    head = gate.docs("1")
    gate.plant(head)
    _remote_red(gate, head)
    ran, out = gate.run(gate.c0, head)
    assert UNIT in ran and "a remote red is recorded" in out


# ---- what never enters, at the same tree and through a carry ------------------------------------


@pytest.fixture(params=["same-tree", "carry"])
def shape(request, gate):
    """``(planted rev, base, head)``: the result read at the head's own tree, or carried."""
    if request.param == "same-tree":
        head = gate.docs("1")
        return head, gate.c0, head
    return gate.c0, gate.c0, gate.docs("1")


def _refused(gate, base, head, cfg=None) -> str:
    ran, out = gate.run(base, head, cfg)
    assert UNIT in ran and REUSED not in out and CARRIED not in out
    return out


REVOCATIONS = {
    "validator digest removed": ({"validator_digests": ["f" * 64]}, "validator"),
    "identity pin changed": (
        {
            "pins": {
                "repository_id": 1,
                "identity": "https://github.com/x/y/.github/workflows/z.yml@refs/heads/main",
                "source_ref": "refs/heads/main",
                "trusted_root_sha256": "0" * 64,
            }
        },
        "trusted root",
    ),
    "key no longer accepted": ({"accept_keys": ["docs"]}, ""),
    "mode shadow": ({"mode": "shadow"}, ""),
    "column not accepted": ({"accept_at": ["merge"]}, ""),
    "column in shadow_at": ({"accept_at": ["merge"], "shadow_at": ["submit"]}, ""),
}


@pytest.mark.parametrize("changes,says", REVOCATIONS.values(), ids=REVOCATIONS.keys())
def test_a_revoked_result_is_never_used(gate, shape, changes, says):
    planted, base, head = shape
    gate.plant(planted)
    assert says in _refused(gate, base, head, gate.cfg(**changes))


def test_an_expired_result_is_never_used(gate, shape):
    planted, base, head = shape
    gate.plant(planted)
    gate.clock = NOW + 3 * DAY
    assert "shared result at" in _refused(gate, base, head)


def test_a_result_whose_bundle_is_gone_is_never_used(gate, shape):
    planted, base, head = shape
    gate.plant(planted)
    for bundle in gate.root.rglob("*.sigstore.jsonl"):
        bundle.unlink()
    assert "incomplete or unreadable" in _refused(gate, base, head)


def test_a_result_whose_bundle_was_replaced_is_never_used(gate, shape):
    """Unsigned: the retained bytes no longer verify."""
    planted, base, head = shape
    gate.plant(planted)
    for bundle in gate.root.rglob("*.sigstore.jsonl"):
        bundle.write_bytes(b"{}")
    assert "shared result at" in _refused(gate, base, head)


def test_an_unfenced_result_is_never_used_once_its_exemption_is_gone(gate, shape):
    planted, base, head = shape
    unfenced = {
        "fence": {
            "state": "not-applicable",
            "mechanisms": [],
            "shards": [{"index": 1, "state": "not-applicable", "mechanism": None}],
        }
    }
    gate.world.tree, gate.world.commit = gate.tree(planted), planted
    result = gate.world.run(**unfenced)
    policy = gate.world.policy(
        gate.world.rule(fence_exempt_keys=[KEY]),
        recorder=AttestedStore(gate.root, clock=lambda: NOW),
    )
    assert isinstance(
        policy.attest(ENTRY, KEY, "submit", gate.world.tree, CMD_HASH, result), Accepted
    )
    ran, _out = gate.run(base, head, gate.cfg(fence_exempt_keys=[KEY]))
    assert UNIT not in ran  # control: exempt, it counts
    assert "fence" in _refused(gate, base, head)


def test_a_shadow_result_is_never_used(gate, shape):
    planted, base, head = shape
    gate.world.tree, gate.world.commit = gate.tree(planted), planted
    policy = gate.world.policy(recorder=AttestedStore(gate.root, clock=lambda: NOW))
    report = policy.shadow_evaluate(
        ENTRY, KEY, "submit", gate.world.tree, CMD_HASH, gate.world.run(), purpose="gate"
    )
    AttestedStore(gate.root, clock=lambda: NOW).record(report)
    out = _refused(gate, base, head)
    assert "remote red" not in out  # a shadow green bars nothing either


def test_another_commands_result_is_never_used(gate, shape):
    """A subset or changed recipe has its own ``cmd_hash``."""
    planted, base, head = shape
    gate.plant(planted)
    cfg = gate.cfg()
    cfg["work"]["attest"]["keys"][0]["cmd"] = "just attest-unit-subset"
    ran, out = gate.run(base, head, cfg)
    assert "just attest-unit-subset" in ran and REUSED not in out and CARRIED not in out


# ---- nothing carried becomes a source -----------------------------------------------------------


def test_a_carry_writes_no_proof_and_is_derived_again_each_time(gate):
    gate.plant(gate.c0)
    first = gate.docs("1")
    before = gate.proofs()
    ran, _out = gate.run(gate.c0, first)
    assert UNIT not in ran and gate.proofs() == before

    second = gate.docs("2")
    ran, out = gate.run(first, second)  # the carried tree is the base: still the original source
    assert UNIT not in ran and f"{CARRIED} {gate.tree(gate.c0)[:12]}" in out
    ran, _out = gate.run(first, second, gate.cfg(carry={"high_water": False}))
    assert UNIT in ran  # the carried tree itself holds nothing
    _refused(gate, first, second, gate.cfg(accept_keys=["docs"]))  # revoked at once


# ---- share off, and every other column ----------------------------------------------------------


@pytest.mark.parametrize("share", [None, False])
def test_share_off_reads_nothing_new(gate, monkeypatch, share):
    gate.plant(gate.c0)
    head = gate.docs("1")

    def never(*_a, **_k):
        raise AssertionError("read with share off")

    for name in ("attested_trees", "holds_record", "red_reported"):
        monkeypatch.setattr(AttestedStore, name, never)
    monkeypatch.setattr(selective_validation._LocalReds, "_read", never)
    ran, out = gate.run(gate.c0, head, gate.cfg(share=share))
    assert sorted(ran) == [DOCS, UNIT] and "shared" not in out


def test_share_off_does_not_read_a_finish_exact_result_of_the_same_tree(gate):
    head = gate.docs("1")
    gate.plant(head)
    ran, out = gate.run(gate.c0, head, gate.cfg(share=False))
    assert UNIT in ran and REUSED not in out


@pytest.mark.parametrize(
    "phase,target",
    [
        ("merge", "main"),
        ("molecule", "main"),
        ("postland", "main"),
        ("union", "main"),
        ("molecule", CONTAINER),
        ("postland", CONTAINER),
        ("union", CONTAINER),
        ("merge", None),
    ],
)
@pytest.mark.parametrize("planted_at", ["submit", EXACT])
def test_every_other_column_is_unchanged_with_share_on(gate, phase, target, planted_at):
    """``finish`` reads nothing remote, and the columns above ``merge`` neither share nor
    carry."""
    gate.plant(gate.c0, planted_at)
    head = gate.docs("1")
    gate.plant(head, "submit")
    ran, out = gate.run(gate.c0, head, phase=phase, target=target)
    assert UNIT in ran and REUSED not in out and CARRIED not in out


@pytest.mark.parametrize("planted_at", ["submit", EXACT])
def test_finish_exact_neither_shares_nor_carries(gate, monkeypatch, planted_at):
    gate.plant(gate.c0, planted_at)
    head = gate.docs("1")
    if planted_at == "submit":
        gate.plant(head, "submit")  # an equal tree from stage 1 never counts at finish-exact
    monkeypatch.setattr(selective_validation, "_unless_head_is_m", lambda _r, _h, _n, c: c)
    candidate = FinishCandidate("bh-x", head, gate.c0, gate.c0)
    ran, out = gate.run(gate.c0, head, phase="molecule", target="main", candidate=candidate)
    assert UNIT in ran and REUSED not in out and CARRIED not in out


def test_an_older_record_of_an_entry_that_does_not_share_is_no_carry_source(gate):
    """``share`` is per trust entry: a submit record of a non-sharing entry is not carried."""
    gate.plant(gate.c0, "submit")
    ran, _out = gate.run(gate.c0, gate.docs("1"), gate.cfg(share=False))
    assert UNIT in ran


def test_share_is_off_by_default_and_refused_values_are_refused(world):
    assert world.rule().share is False
    with pytest.raises(ValueError):
        world.rule(share="sometimes")


# ---- the guards behind the guards ---------------------------------------------------------------


@pytest.mark.parametrize("column", COLUMNS)
def test_only_submit_and_merge_share(world, column):
    """The column list, asked directly: the exact columns also have F1 and R1 behind it."""
    policy = world.policy(world.rule(accept_at=["submit", "merge", EXACT], share=True))
    assert policy.shares(ENTRY, column) is (column in ("submit", "merge"))


@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_only_an_accept_entry_shares(world, mode):
    assert not world.policy(world.rule(mode=mode, share=True)).shares(ENTRY, "submit")


def _reuse(gate, **trust):
    """The read filter at ``submit`` over the hive's store, with ``trust`` entries by name."""
    policy = gate.world.policy()
    policy.trust = {name: gate.world.rule(share=share) for name, share in trust.items()}
    policy.routed = {name: replace(ENTRY, name=name) for name in trust}
    return attested_validation.AttestedReuse(
        policy=policy,
        store=AttestedStore(gate.root),
        boundary="submit",
        local_red=lambda _tree, _hash: "",
    )


def test_a_non_sharing_entrys_record_is_no_source_even_beside_a_sharing_entry(gate):
    gate.plant(gate.c0, "submit")
    tree = gate.tree(gate.c0)
    both = _reuse(gate, **{BACKEND: False, "other": True})
    assert both.sharing
    assert both.lookup(KEY, CMD_HASH, tree) is not None  # its own exact-tree read, as before
    assert both.lookup(KEY, CMD_HASH, tree, source=True) is None
    assert _reuse(gate, **{BACKEND: True}).lookup(KEY, CMD_HASH, tree, source=True) is not None


def test_without_sharing_nothing_is_a_source(gate):
    gate.plant(gate.c0, "submit")
    assert (
        _reuse(gate, **{BACKEND: False}).lookup(KEY, CMD_HASH, gate.tree(gate.c0), source=True)
        is None
    )


def test_without_a_reader_of_local_reds_nothing_is_shared(gate):
    gate.plant(gate.c0, "submit")
    reuse = replace(_reuse(gate, **{BACKEND: True}), local_red=None)
    assert not reuse.sharing and reuse.red(KEY, CMD_HASH, gate.tree(gate.c0))


def test_shared_carry_refuses_an_affected_key_handed_to_it(gate):
    gate.plant(gate.c0, "submit")
    head = gate.commit({"unit/a.txt": "1"})
    cfg = gate.cfg()
    keys = selective_validation.required_keys(gate.entry, cfg, "check")
    resolver = FailClosedResolver(_Backend(), GitTreeDiff())
    receipt = resolver.resolve(str(gate.repo), gate.c0, head, keys)
    assert (
        selective_validation.shared_carry(
            _reuse(gate, **{BACKEND: True}),
            gate.entry,
            cfg,
            resolver=resolver,
            repo=str(gate.repo),
            head_rev=head,
            receipt=receipt,
            keys=[key for key in keys if key.name == KEY],
            scope=keys,
        )
        == ()
    )


# ---- every remote red this host knows of -------------------------------------------------------


def _advisory(gate, rev: str, outcome: str = "fail", key: str = KEY) -> None:
    """An unsigned shard record, as the reclaim pass or the advisory lane stores one."""
    report = gate.repo.parent / f"junit-{key}-{outcome}.xml"
    failure = "<failure/>" if outcome == "fail" else ""
    report.write_text(
        f'<testsuite><testcase classname="c" name="n">{failure}</testcase></testsuite>'
    )
    verdict = {
        "schema": 1,
        "tree": gate.tree(rev),
        "sha": rev,
        "key": key,
        "backend": "gh-actions",
        "run_url": "https://github.com/example/example/actions/runs/1",
        "wall_seconds": 1.0,
        "outcome": outcome,
        "exit_code": {"pass": 0, "fail": 1, "error": None}[outcome],
    }
    validation_records.ingest_advisory(gate.repo, verdict, [report])


@pytest.mark.parametrize("outcome", ["fail", "error"])
@pytest.mark.parametrize("where", ["head", "base", "source"])
def test_an_advisory_red_wins(gate, where, outcome):
    revs = _three(gate)
    _advisory(gate, revs[where], outcome)
    ran, out = gate.run(revs["base"], revs["head"])
    assert UNIT in ran and CARRIED not in out and f"advisory/{gate.tree(revs[where])}" in out


def test_an_advisory_red_bars_the_same_trees_shared_result(gate):
    head = gate.docs("1")
    gate.plant(head)
    _advisory(gate, head)
    ran, out = gate.run(gate.c0, head)
    assert UNIT in ran and REUSED not in out and "a remote red is recorded" in out


def test_an_advisory_pass_or_another_keys_red_changes_nothing(gate):
    revs = _three(gate)
    _advisory(gate, revs["source"], "pass")
    _advisory(gate, revs["head"], "fail", key="docs")
    ran, _out = gate.run(revs["base"], revs["head"])
    assert UNIT not in ran


@pytest.mark.parametrize("policy", [{"*": "local"}, {"*": "fail"}], ids=["local", "fail-undecided"])
def test_a_gate_red_is_kept_and_then_bars_sharing(gate, policy):
    """The router's own wait, its real advisory store, then the next gate over the same tree."""

    class Sharing(_rr.Trust):
        def shares(self, _entry, boundary):
            return boundary in ("submit", "merge")

    revs = _three(gate)
    backend = _rr.fake(gate.repo.parent / "gh-run", failing=frozenset({"unit-1-of-1"}))
    backend.unsigned = True
    router, _seen = _rr.router(gate.repo.parent / "gh-run", Sharing(policy), backend)
    router.io = replace(
        router.io,
        store_shards=validation_routing._store_shards(
            lambda verdict, paths, name: validation_records.ingest_advisory(
                gate.repo, verdict, paths, backend_name=name
            ),
            lambda line: pytest.fail(line),
        ),
    )
    head = revs["head"]
    candidate = Candidate(tree=gate.tree(head), commit=head, bead="bh-x")
    runs = _rr.LocalRuns()
    assert router.start([_rr.key(KEY)], candidate).finish(runs) == {KEY: 0}
    assert runs.ran == [KEY]  # as before: it reran locally
    ran, out = gate.run(revs["base"], head)
    assert UNIT in ran and CARRIED not in out and "a remote red is recorded" in out


# ---- unreadable history shares nothing ----------------------------------------------------------


def _manifest(gate, name: str, text: str, *, mtime: float | None = None) -> str:
    path = gate.root / "runs" / name / "manifest.json"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return str(path)


@pytest.mark.parametrize("text", ['{"run_id": "run-broken", "verd', "", '{"run_id": "other"}'])
def test_an_unreadable_run_manifest_shares_nothing_and_is_named(gate, text):
    revs = _three(gate)
    path = _manifest(gate, "run-broken", text)
    ran, out = gate.run(revs["base"], revs["head"])
    assert UNIT in ran and CARRIED not in out
    assert f"unreadable run manifest {path}"[:100] in out


def test_an_unreadable_run_manifest_bars_the_same_trees_shared_result(gate):
    head = gate.docs("1")
    gate.plant(head)
    _manifest(gate, "run-broken", "{")
    ran, out = gate.run(gate.c0, head)
    assert UNIT in ran and REUSED not in out and "unreadable run manifest" in out


def test_a_broken_manifest_older_than_the_ledger_ttl_is_ignored(gate):
    revs = _three(gate)
    _manifest(gate, "run-ancient", "{", mtime=1)
    (gate.root / "runs" / "run-claimed").mkdir()  # claimed, nothing written yet
    ran, _out = gate.run(revs["base"], revs["head"])
    assert UNIT not in ran


def test_the_age_of_a_broken_manifest_is_read_on_the_given_clock(gate):
    _manifest(gate, "run-broken", "{", mtime=1_000)
    cfg = gate.cfg()
    cfg["work"]["ledger_ttl"] = "PT1H"
    young = selective_validation._LocalReds(gate.entry, cfg, clock=lambda: 1_000 + 3599)
    old = selective_validation._LocalReds(gate.entry, cfg, clock=lambda: 1_000 + 3601)
    assert "run-broken" in young("a" * 40, CMD_HASH) and old("a" * 40, CMD_HASH) == ""


HISTORY = {
    "truncated trust report": (TRUST_REPORTS_DIR, f"{CMD_HASH}/x-1.json", '{"key": "un'),
    "trust report without checks": (TRUST_REPORTS_DIR, f"{CMD_HASH}/x-1.json", '{"key": "unit"}'),
    "truncated advisory record": ("advisory", "unit.shard-1-of-1.json", "{"),
    "advisory record that is no object": ("advisory", "unit.shard-1-of-1.json", "[]"),
}


@pytest.mark.parametrize("kind,name,text", HISTORY.values(), ids=HISTORY.keys())
@pytest.mark.parametrize("where", ["head", "base", "source"])
def test_an_unreadable_remote_record_shares_nothing_and_is_named(gate, where, kind, name, text):
    revs = _three(gate)
    path = gate.root / kind / gate.tree(revs[where]) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    ran, out = gate.run(revs["base"], revs["head"])
    assert UNIT in ran and CARRIED not in out
    assert "unreadable" in out and f"{kind}/{gate.tree(revs[where])}" in out


@pytest.mark.parametrize("kind", [TRUST_REPORTS_DIR, "advisory"])
def test_a_history_folder_that_cannot_be_listed_shares_nothing(gate, kind):
    revs = _three(gate)
    tree = gate.tree(revs["source"])
    folder = gate.root / kind / tree
    if kind == TRUST_REPORTS_DIR:
        folder = folder / CMD_HASH
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("not a directory")
    assert "unreadable" in AttestedStore(gate.root).red_reported(tree, CMD_HASH, KEY)


# ---- the readers beside the evaluator (bh-cm0sa6) ---------------------------------------------


def _head_proven_but_for_unit(gate) -> tuple[str, dict]:
    """A head whose ``unit`` has only a shared result (at the base) and ``docs`` a local green."""
    gate.plant(gate.c0)
    head = gate.docs("1")
    cfg = gate.cfg()
    gate.run(gate.c0, head, cfg)  # wires the resolver and the reader for the calls below
    gate.record(head, 0, DOCS)
    return head, cfg


@pytest.mark.parametrize("target,needs", [(CONTAINER, None), ("main", UNIT)])
def test_a_rerun_land_asks_the_shared_reader_at_its_own_column(gate, target, needs):
    head, cfg = _head_proven_but_for_unit(gate)
    before = gate.proofs()

    found = selective_validation.unproven_command(
        gate.entry,
        cfg,
        head_rev=head,
        legacy_cmd="just check",
        base_rev=gate.c0,
        repo_path=str(gate.repo),
        phase="merge",
        target_ref=target,
    )

    assert found == needs
    assert gate.proofs() == before


@pytest.mark.parametrize("phase", ["release", "push-main"])
def test_a_reader_that_publishes_reads_no_shared_result(gate, phase):
    head, cfg = _head_proven_but_for_unit(gate)
    cfg["work"]["gate"]["model"] = "keys"
    cfg["work"]["attest"]["drift_check"] = "true"
    gate.plant(head)  # accepted at the head's own tree as well

    def proven() -> bool:
        return selective_validation.attested_green(gate.entry, cfg, head, phase)

    assert not proven()
    gate.record(head, 0)  # the positive control: the same read over local verdicts
    assert proven()
