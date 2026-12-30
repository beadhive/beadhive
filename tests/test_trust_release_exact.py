"""The trust seam at ``release-exact`` (bh-0bawn4; trust ADR Amendment RX, RX.1 and RX.2).

Every row of the bead's acceptance table is a test here, through the production verifier and
real cryptography (``test_trust_policy``'s world: a planted Sigstore, a throwaway validator
repository, the in-memory fake backend).  No network, no wall clock, planted dummies only.

| Check | Expected | Tests |
|---|---|---|
| Every R condition holding | accepted at release-exact | ``test_every_r_condition_*`` |
| R1 broken (ledger boundary, purpose, bead, signed bead or commit, reader's R) | advisory; the
  shadow evaluation names ``candidate`` | ``test_r1_*`` |
| submit / merge / finish-exact record for an equal tree, read at release-exact | never counts |
  ``test_a_*_record_never_counts_at_release_exact`` |
| release-exact record read at any other column | never counts |
  ``test_a_release_exact_record_counts_nowhere_else`` |
| A run dispatched for another column | never attested at release-exact, and the reverse |
  ``test_r2_*`` |
| release-exact in shadow_at only | counts false; evaluation recorded, no decision |
  ``test_shadow_at_*`` |
| conservative / pr / loose / shared-land hive | counts false (R5) | ``test_r5_*`` |
| Pins and allow-list | no new pin set | ``test_r3_*`` |
| release-exact not configured | byte-for-byte today | ``test_unconfigured_*`` |
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from tests import test_trust_policy as _tp
from tests.test_trust_policy import (
    BACKEND,
    CMD_HASH,
    COMMIT,
    ENTRY,
    KEY,
    KEYS,
    LOCAL,
    NOW,
    REMOTE_ENTRIES,
    TREE,
    Material,
    Recorded,
    _edge_cfg,
    _settings,
    _trust_dict,
)

from beadhive.modules.config.contracts import ValidationTrustConfig
from beadhive.modules.work.application.attested_store import ATTESTED_DIR, AttestedStore
from beadhive.modules.work.application.route_ledger import Owner, RouteLedger, attest_checked
from beadhive.modules.work.application.trust_policy import (
    CHECKS,
    FINISH_EXACT_CHECKS,
    expected_checks,
)
from beadhive.modules.work.contracts.trust_seam import (
    COLUMNS,
    Accepted,
    Advisory,
    AdvisoryOnly,
    FinishCandidate,
    LedgerFacts,
)
from beadhive.modules.work.domain.landing_boundary import release_label

# The world fixtures, resolved by name (test_trust_policy's own; autouse included).
_routed_remotes_offline = _tp._routed_remotes_offline
git_env = _tp.git_env
hive = _tp.hive
sigstore = _tp.sigstore
world = _tp.world

EXACT = "release-exact"
FINISH_EXACT = "finish-exact"
R = COMMIT  # the release commit: the world's run is a run for this commit
LABEL = release_label(R)
FACTS = LedgerFacts(EXACT, "gate", LABEL)
STAGE_1 = [name for name, _ in CHECKS if name not in ("stored-material", *FINISH_EXACT_CHECKS)]


def release_rule(world, **changes) -> ValidationTrustConfig:
    changes.setdefault("accept_at", ["submit", "merge", EXACT])
    return world.rule(**changes)


def release_policy(world, rule=None, **changes):
    changes.setdefault("shared_land", False)
    return world.policy(rule or release_rule(world), **changes)


def release_run(world, facts: LedgerFacts | None = FACTS, **changes):
    """A signed run for R whose request bead is R's release label."""
    changes.setdefault("bead", LABEL)
    return replace(world.run(**changes), ledger=facts)


def _failed(report) -> list[str]:
    return [check.name for check in report.failed]


def _attest(policy, result, boundary=EXACT):
    return policy.attest(ENTRY, KEY, boundary, TREE, CMD_HASH, result)


def _shadow(policy, result, purpose="gate", boundary=EXACT):
    return policy.shadow_evaluate(ENTRY, KEY, boundary, TREE, CMD_HASH, result, purpose=purpose)


def _reverify(policy, found, boundary, release_commit=None, candidate=None):
    return policy.reverify(
        ENTRY,
        KEY,
        boundary,
        TREE,
        CMD_HASH,
        binding=found.binding,
        material=found.material,
        digests=found.digests,
        recorded_boundary=found.boundary,
        ledger=found.ledger,
        candidate=candidate,
        release_commit=release_commit,
    )


# ---- the column accepts, with every R condition holding --------------------------------------


def test_every_r_condition_holding_is_accepted_at_release_exact(world, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    policy = release_policy(world, recorder=store)
    assert policy.counts(ENTRY, KEY, EXACT)
    assert _attest(policy, release_run(world)) == Accepted(ENTRY, KEY, EXACT, TREE, CMD_HASH)
    (path,) = (tmp_path / "validation" / ATTESTED_DIR / TREE / CMD_HASH).glob(
        f"{BACKEND}-*[0-9]-release-exact.json"
    )
    record = json.loads(path.read_text())
    assert record["boundary"] == EXACT and record["ledger"] == FACTS.to_json()
    assert {c["name"] for c in record["checks"]} >= {"finish-landing", "candidate"}
    (found,) = store.find(TREE, CMD_HASH, KEY, boundary=EXACT)
    report = _reverify(release_policy(world), found, EXACT, R)
    assert report.accepted and report.check("column") is not None
    assert report.expected_names == expected_checks(EXACT, at_use=True)


def test_the_checks_at_release_exact_are_the_exact_column_list(world):
    names = tuple(n for n, _ in CHECKS)
    assert expected_checks(EXACT) == expected_checks(FINISH_EXACT)
    assert set(FINISH_EXACT_CHECKS) <= set(expected_checks(EXACT, at_use=True))
    assert set(FINISH_EXACT_CHECKS).isdisjoint(expected_checks("submit", at_use=True))
    assert expected_checks(EXACT) == tuple(
        n for n in names if n not in ("stored-material", "column")
    )


def test_a_release_exact_record_stem_names_its_column(world, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    assert isinstance(_attest(release_policy(world, recorder=store), release_run(world)), Accepted)
    assert isinstance(
        _attest(release_policy(world, recorder=store), world.run(), "submit"), Accepted
    )
    names = sorted(
        p.name
        for p in (tmp_path / "validation" / ATTESTED_DIR).rglob("*.json")
        if not p.name.endswith(".attestation.json")
    )
    assert len(names) == 2 and sum(n.endswith("-release-exact.json") for n in names) == 1


# ---- R1: the exact commit, the release label, the ledger's gate entry -----------------------

R1_BREAKS = {
    "no ledger facts": None,
    "boundary submit": replace(FACTS, boundary="submit"),
    "boundary finish-exact": replace(FACTS, boundary=FINISH_EXACT),
    "no boundary": replace(FACTS, boundary=None),
    "purpose shadow": replace(FACTS, purpose="shadow"),
    "bead is another label": replace(FACTS, bead=release_label("e" * 40)),
    "bead is not a release label": replace(FACTS, bead="bh-x"),
}


@pytest.mark.parametrize("facts", R1_BREAKS.values(), ids=R1_BREAKS.keys())
def test_r1_broken_is_advisory_and_the_shadow_evaluation_names_it(world, facts):
    policy = release_policy(world)
    result = release_run(world, facts)
    decision = _attest(policy, result)
    assert isinstance(decision, Advisory) and "(candidate)" in decision.reason
    report = _shadow(policy, result)
    assert _failed(report) == ["candidate"] and not report.accepted
    assert report.shadow is not None and isinstance(report.decision, Advisory)


def test_r1_the_runs_request_bead_must_be_the_release_label(world):
    """The run was dispatched for another bead (a finish's epic), though its ledger says so
    truthfully: never counts."""
    result = release_run(world, replace(FACTS, bead="bh-x"), bead="bh-x")
    report = release_policy(world).evaluate(ENTRY, KEY, EXACT, TREE, CMD_HASH, result)
    assert "candidate" in _failed(report) and not report.accepted


def test_r1_the_signed_request_bead_must_be_the_label(world):
    result = release_run(world, request__bead=release_label("e" * 40))
    report = release_policy(world).evaluate(ENTRY, KEY, EXACT, TREE, CMD_HASH, result)
    assert "candidate" in _failed(report) and not report.accepted
    assert not isinstance(_attest(release_policy(world), result), Accepted)


def test_r1_the_signed_commit_must_be_r(world):
    """The attestation signs another commit than the run's R: never counts, even if the tree
    is R's."""
    result = release_run(world, candidate__commit="e" * 40)
    report = release_policy(world).evaluate(ENTRY, KEY, EXACT, TREE, CMD_HASH, result)
    assert "candidate" in _failed(report) and not report.accepted


def test_r1_an_attestation_of_another_commit_never_counts_even_for_an_equal_tree(world, tmp_path):
    """A genuine release-exact record for commit E whose tree equals T_R: read for R it is
    refused at use, because it is another commit's."""
    other = "e" * 40
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    other_world = replace(world, commit=other)
    facts = LedgerFacts(EXACT, "gate", release_label(other))
    result = replace(other_world.run(bead=release_label(other)), ledger=facts)
    assert isinstance(_attest(release_policy(world, recorder=store), result), Accepted)  # E's own
    (found,) = store.find(TREE, CMD_HASH, KEY, boundary=EXACT)
    policy = release_policy(world)
    assert _reverify(policy, found, EXACT, other).accepted
    report = _reverify(policy, found, EXACT, R)
    assert _failed(report) == ["candidate"] and not report.accepted


def test_r1_a_shadow_entry_never_counts_even_in_accept(world):
    """A run opened as ``shadow`` while release-exact was in shadow_at never counts, even once
    release-exact moved to accept_at: ``attest`` requires purpose ``gate``."""
    result = release_run(world, replace(FACTS, purpose="shadow"))
    assert isinstance(_attest(release_policy(world), result), Advisory)
    shadow = _shadow(release_policy(world), result, purpose="shadow")
    assert _failed(shadow) == [] and not shadow.accepted


@pytest.fixture
def release_record(world, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    assert isinstance(_attest(release_policy(world, recorder=store), release_run(world)), Accepted)
    return store


def test_r1_at_use_needs_the_readers_own_r(world, release_record):
    (found,) = release_record.find(TREE, CMD_HASH, KEY, boundary=EXACT)
    policy = release_policy(world)
    assert _reverify(policy, found, EXACT, R).accepted
    for other in (None, "e" * 40, "c" * 64):
        report = _reverify(policy, found, EXACT, other)
        assert _failed(report) == ["candidate"] and not report.accepted


def test_r1_at_use_a_finish_candidate_is_not_an_r(world, release_record):
    (found,) = release_record.find(TREE, CMD_HASH, KEY, boundary=EXACT)
    report = _reverify(
        release_policy(world), found, EXACT, None, FinishCandidate("bh-x", R, "c" * 40, "d" * 40)
    )
    assert _failed(report) == ["candidate"] and not report.accepted


# ---- R2: no reuse across columns ------------------------------------------------------------


def _ledger(tmp_path) -> RouteLedger:
    return RouteLedger(tmp_path / "routes", owner=lambda: Owner(pid=1, start="linux:1"))


def _open(ledger, result, *, boundary, candidate=None):
    return ledger.open(
        result.ref,
        type="gh-actions",
        purpose="gate",
        keys=(KEY,),
        jobs=1,
        corr=_tp.CORR,
        boundary=boundary,
        candidate=candidate,
    )


def test_attest_checked_hands_the_seam_the_ledger_facts_at_release_exact(world, tmp_path):
    ledger = _ledger(tmp_path)
    result = world.run(bead=LABEL)
    _open(ledger, result, boundary=EXACT)
    decision = attest_checked(
        ledger, release_policy(world), ENTRY, KEY, EXACT, TREE, CMD_HASH, result
    )
    assert decision == Accepted(ENTRY, KEY, EXACT, TREE, CMD_HASH)


@pytest.mark.parametrize(
    "dispatched,read",
    [
        ("submit", EXACT),
        ("merge", EXACT),
        (FINISH_EXACT, EXACT),
        (None, EXACT),
        (EXACT, "submit"),
        (EXACT, "merge"),
        (EXACT, FINISH_EXACT),
    ],
)
def test_r2_a_run_never_moves_into_or_out_of_release_exact_at_return_time(
    world, tmp_path, dispatched, read
):
    ledger = _ledger(tmp_path)
    result = world.run(bead=LABEL)
    _open(ledger, result, boundary=dispatched)
    policy = release_policy(world, recorder=Recorded())
    decision = attest_checked(ledger, policy, ENTRY, KEY, read, TREE, CMD_HASH, result)
    assert isinstance(decision, Advisory) and "R2" in decision.reason
    assert policy.recorder.reports == []  # refused before the seam: nothing evaluated


def test_r2_the_shadow_evaluation_records_a_run_dispatched_elsewhere(world):
    report = _shadow(release_policy(world), release_run(world, replace(FACTS, boundary="submit")))
    assert _failed(report) == ["candidate"]
    assert "'submit'" in report.check("candidate").detail


@pytest.fixture
def other_column_records(world, tmp_path):
    """Attested records of the same (TREE, CMD_HASH, KEY) accepted at submit, merge and
    finish-exact (the latter for the commit that is now R)."""
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    exact = world.rule(accept_at=["submit", "merge", FINISH_EXACT])
    policy = world.policy(exact, recorder=store, shared_land=False)
    for column in ("submit", "merge"):
        assert isinstance(_attest(policy, world.run(), column), Accepted)
    facts = LedgerFacts(FINISH_EXACT, "gate", "bh-x", R, "c" * 40, "d" * 40)
    assert isinstance(_attest(policy, replace(world.run(), ledger=facts), FINISH_EXACT), Accepted)
    return store


def _reuse(world, store, boundary, release_commit=None):
    from beadhive.bootstrap.attested_validation import AttestedReuse

    return AttestedReuse(
        policy=release_policy(world), store=store, boundary=boundary, release_commit=release_commit
    )


@pytest.mark.parametrize("recorded", ["submit", "merge", FINISH_EXACT])
def test_a_stage_1_or_finish_exact_record_never_counts_at_release_exact(
    world, other_column_records, recorded
):
    store = other_column_records
    assert list(store.find(TREE, CMD_HASH, KEY))  # control: the records exist
    assert list(store.find(TREE, CMD_HASH, KEY, boundary=EXACT)) == []
    assert _reuse(world, store, EXACT, R).lookup(KEY, CMD_HASH, TREE) is None
    # Handed to reverify anyway, R2's ``column`` check refuses each of them.
    for found in store.find(TREE, CMD_HASH, KEY):
        if found.boundary != recorded:
            continue
        report = _reverify(release_policy(world), found, EXACT, R)
        assert "column" in _failed(report) and not report.accepted


@pytest.mark.parametrize("column", ["submit", "merge", "molecule", FINISH_EXACT])
def test_a_release_exact_record_counts_nowhere_else(world, release_record, column):
    store = release_record
    assert _reuse(world, store, EXACT, R).lookup(KEY, CMD_HASH, TREE) is not None
    assert list(store.find(TREE, CMD_HASH, KEY, boundary=column)) == []
    assert _reuse(world, store, column).lookup(KEY, CMD_HASH, TREE) is None
    (found,) = store.find(TREE, CMD_HASH, KEY)
    report = _reverify(release_policy(world), found, column)
    assert "column" in _failed(report) and not report.accepted


def test_neither_exact_column_reads_the_others_record_even_with_both_present(world, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    both = world.rule(accept_at=["submit", FINISH_EXACT, EXACT])
    policy = world.policy(both, recorder=store, shared_land=False)
    facts = LedgerFacts(FINISH_EXACT, "gate", "bh-x", R, "c" * 40, "d" * 40)
    assert isinstance(_attest(policy, replace(world.run(), ledger=facts), FINISH_EXACT), Accepted)
    assert isinstance(_attest(policy, release_run(world), EXACT), Accepted)
    assert [f.boundary for f in store.find(TREE, CMD_HASH, KEY, boundary=EXACT)] == [EXACT]
    assert [f.boundary for f in store.find(TREE, CMD_HASH, KEY, boundary=FINISH_EXACT)] == [
        FINISH_EXACT
    ]
    assert {f.boundary for f in store.find(TREE, CMD_HASH, KEY, boundary="submit")} == set()


# ---- R5: the local land path under relaxed -------------------------------------------------

R5_HIVES = {
    "conservative": {"validation": "conservative"},
    "loose": {"validation": "loose"},
    "pr": {"landing": "pr"},
    "shared land": {"shared_land": True},
    "shared land unknown": {"shared_land": None},
}


@pytest.mark.parametrize("hive_settings", R5_HIVES.values(), ids=R5_HIVES.keys())
def test_r5_broken_counts_false_is_advisory_and_is_recorded(world, hive_settings):
    policy = release_policy(world, **hive_settings)
    assert not policy.counts(ENTRY, KEY, EXACT)
    assert isinstance(_attest(policy, release_run(world)), Advisory)
    report = _shadow(policy, release_run(world))
    assert "finish-landing" in _failed(report)
    assert set(_failed(report)) <= {"finish-landing", "local-landing"}
    assert "release-exact needs" in report.check("finish-landing").detail


def test_r5_leaves_a_conservative_hive_at_submit_as_it_was(world):
    policy = release_policy(world, validation="conservative", shared_land=None)
    assert policy.counts(ENTRY, KEY, "submit")
    assert isinstance(_attest(policy, world.run(), "submit"), Accepted)


def test_r5_shared_land_is_resolved_when_release_exact_is_configured(world, hive, monkeypatch):
    from beadhive import selective_validation, worktree

    entry, _repo = hive
    calls = []
    monkeypatch.setattr(
        worktree, "shared_integration_active", lambda cfg, entry: calls.append(1) or True
    )
    stage_1 = _edge_cfg(world, trust=_trust_dict(world))
    assert selective_validation.hive_trust_settings(stage_1, entry).shared_land is None
    assert calls == []  # neither exact column configured: nothing more is read
    accept = _edge_cfg(world, trust=_trust_dict(world, accept_at=["submit", EXACT]))
    assert selective_validation.hive_trust_settings(accept, entry).shared_land is True
    shadow = _edge_cfg(world, trust=_trust_dict(world, shadow_at=[EXACT]))
    assert selective_validation.hive_trust_settings(shadow, entry).shared_land is True


# ---- the cell: gh-actions + main-with-input, accept, accept_at and not shadow_at, accept_keys


def test_the_release_exact_cell(world):
    policy = release_policy(world)
    assert policy.counts(ENTRY, KEY, EXACT)
    for entry in REMOTE_ENTRIES:
        assert entry == ENTRY or not policy.counts(entry, KEY, EXACT)
    assert not policy.counts(ENTRY, "docs", EXACT)  # a key outside accept_keys
    assert not release_policy(world, release_rule(world, mode="shadow")).counts(ENTRY, KEY, EXACT)
    assert not release_policy(world, release_rule(world, mode="off")).counts(ENTRY, KEY, EXACT)
    assert not release_policy(world, world.rule()).counts(ENTRY, KEY, EXACT)  # not in accept_at
    assert policy.counts(LOCAL, KEY, EXACT)  # a local entry always counts, at every column


def test_shadow_at_only_counts_false_and_records_without_deciding(world, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    rule = world.rule(accept_at=["submit"], shadow_at=[EXACT])
    policy = release_policy(world, rule, recorder=store)
    assert not policy.counts(ENTRY, KEY, EXACT)
    decision = _attest(policy, release_run(world))
    assert isinstance(decision, Advisory) and "shadow_at" in decision.reason
    assert list((tmp_path / "validation").rglob(f"*{ATTESTED_DIR}*/**/*.json")) == []
    report = _shadow(policy, release_run(world))
    assert not report.accepted and isinstance(report.decision, Advisory)
    assert _failed(report) == ["accept-at"]


def test_the_release_exact_column_is_a_valid_column_and_the_lists_stay_disjoint():
    both = ValidationTrustConfig(type="gh-actions", accept_at=[EXACT], shadow_at=[EXACT])
    assert any("disjoint" in problem for problem in both.problems("x"))
    accept = ValidationTrustConfig(type="gh-actions", accept_at=["submit", EXACT])
    assert accept.accept_at == ["submit", EXACT] and accept.accepts_at(EXACT) is False  # mode off
    assert ValidationTrustConfig(type="gh-actions", shadow_at=[EXACT]).shadow_at == [EXACT]
    with pytest.raises(ValueError):
        ValidationTrustConfig(type="gh-actions", accept_at=["molecule"])


# ---- R3: the same pins, the same allow-list ------------------------------------------------


def test_r3_no_release_only_pin_set_identity_or_key_list():
    """R3 refuses release-only trust MATERIAL.  The one release field is step 2's own switch
    (RX.6, ``release_push``): a bool, never a pin set, an identity or a key list."""
    fields = ValidationTrustConfig.model_fields
    assert [n for n in fields if "release" in n] == ["release_push"]
    assert fields["release_push"].annotation is bool and fields["release_push"].default is False
    assert [n for n in fields if "digest" in n] == ["validator_digests"]


def test_r3_release_exact_verifies_under_the_entrys_own_rule(world):
    seen = []
    policy = release_policy(world)
    factory = policy.verifier_factory

    def spy(name, used, root):
        seen.append((name, used))
        return factory(name, used, root)

    policy.verifier_factory = spy
    assert isinstance(_attest(policy, release_run(world)), Accepted)
    assert seen == [(BACKEND, release_policy(world).trust[BACKEND])]


def test_r3_a_validator_digest_outside_the_allow_list_is_refused_at_release_exact(world):
    rule = release_rule(world, validator_digests=["f" * 64])
    result = release_run(world)
    assert isinstance(_attest(release_policy(world, rule), result), Advisory)


# ---- release-exact not configured: byte for byte today -----------------------------------


def test_unconfigured_counts_are_todays(world):
    policy = world.policy()  # stage 1: accept at submit and merge
    for entry in (LOCAL, ENTRY, *REMOTE_ENTRIES):
        for key in KEYS:
            for column in COLUMNS:
                expected = entry.is_local or (
                    entry == ENTRY and key == KEY and column in ("submit", "merge")
                )
                assert policy.counts(entry, key, column) == expected, (entry, key, column)
    only_finish = release_policy(world, world.rule(accept_at=["submit", FINISH_EXACT]))
    assert only_finish.counts(ENTRY, KEY, FINISH_EXACT)
    assert not only_finish.counts(ENTRY, KEY, EXACT)  # one column's opt-in is not the other's


@pytest.mark.parametrize("column", ["submit", "merge"])
def test_unconfigured_attest_reports_and_records_are_todays(world, tmp_path, column):
    shadow_store = AttestedStore(tmp_path / "shadow", clock=lambda: NOW)
    report = world.policy(world.rule(mode="shadow"), recorder=shadow_store).evaluate(
        ENTRY, KEY, column, TREE, CMD_HASH, world.run()
    )
    assert [c.name for c in report.checks] == STAGE_1
    shadow_store.record(report)
    (path,) = (tmp_path / "shadow").rglob("*.json")
    assert "ledger" not in json.loads(path.read_text())
    store = AttestedStore(tmp_path / "accept", clock=lambda: NOW)
    assert isinstance(_attest(world.policy(recorder=store), world.run(), column), Accepted)
    (found,) = store.find(TREE, CMD_HASH, KEY)
    assert "ledger" not in found.record and found.ledger is None
    assert [c["name"] for c in found.record["checks"]] == STAGE_1
    assert list(store.find(TREE, CMD_HASH, KEY, boundary=column)) == [found]
    at_use = _reverify(world.policy(), found, column)
    assert at_use.accepted and at_use.check("column") is None
    assert at_use.expected_names == expected_checks(column, at_use=True)


def test_unconfigured_attest_checked_passes_the_result_through(world, tmp_path):
    seen = []

    class Spy:
        def counts(self, *args):
            return True

        def attest(self, entry, key, boundary, tree, cmd_hash, result):
            seen.append(result)
            return Advisory("spy")

    ledger = _ledger(tmp_path)
    result = world.run()
    _open(ledger, result, boundary="submit")
    attest_checked(ledger, Spy(), ENTRY, KEY, "submit", TREE, CMD_HASH, result)
    assert seen == [result] and seen[0].ledger is None


def test_unconfigured_mode_off_is_advisory_only_at_every_column(world):
    policy = release_policy(world, release_rule(world, mode="off"))
    baseline = AdvisoryOnly()
    for entry in (LOCAL, *REMOTE_ENTRIES):
        for column in COLUMNS:
            assert policy.counts(entry, KEY, column) == baseline.counts(entry, KEY, column)
    assert isinstance(_attest(policy, release_run(world)), Advisory)


def test_unconfigured_reuse_filter_never_reaches_release_exact(world, tmp_path):
    """Without ``release_commit`` and a ``release`` phase no caller reaches the column; with
    them the filter is at ``release-exact`` and carries R."""
    from beadhive.bootstrap.attested_validation import reuse_filter

    def build(cfg, **more):
        kwargs = {
            "phase": "release",
            "target_ref": "main",
            "integration_branch": "main",
            "settings": lambda: _settings(world, tmp_path, shared_land=False),
            "clock": lambda: NOW,
            "material": Material({}),
        }
        kwargs.update(more)
        return reuse_filter(cfg, {}, **kwargs)

    cfg = _edge_cfg(world, trust=_trust_dict(world, accept_at=["submit", EXACT]))
    assert build(cfg) is None  # no release commit: column finish, nothing accepts there
    found = build(cfg, release_commit=R)
    assert found is not None and found.boundary == EXACT and found.release_commit == R
    assert found.candidate is None and found.policy.shared_land is False
    # another phase with an R is finish: nothing accepts there
    for phase in ("push-main", "merge", "molecule", "submit", "union"):
        assert build(cfg, phase=phase, release_commit=R) is None
    assert build(cfg, target_ref="refs/heads/wt/bead/epic/bh-e", release_commit=R) is None
    assert build(cfg, release_commit="not-an-oid") is None
    assert (
        build(cfg, release_commit=R, finish=FinishCandidate("bh-x", R, "c" * 40, "d" * 40)) is None
    )
    # release-exact not configured: the filter is None before any hive setting is read
    plain = _edge_cfg(world, trust=_trust_dict(world))
    assert build(plain, release_commit=R, settings=lambda: 1 / 0) is None
    finish_only = _edge_cfg(world, trust=_trust_dict(world, accept_at=["submit", FINISH_EXACT]))
    assert build(finish_only, release_commit=R, settings=lambda: 1 / 0) is None
    in_shadow = _edge_cfg(world, trust=_trust_dict(world, shadow_at=[EXACT]))
    assert build(in_shadow, release_commit=R, settings=lambda: 1 / 0) is None  # shadow never reads


def test_a_finish_candidate_filter_is_unchanged_by_the_release_column(world, tmp_path):
    from beadhive.bootstrap.attested_validation import reuse_filter

    cfg = _edge_cfg(world, trust=_trust_dict(world, accept_at=["submit", FINISH_EXACT, EXACT]))
    candidate = FinishCandidate("bh-x", R, "c" * 40, "d" * 40)
    found = reuse_filter(
        cfg,
        {},
        phase="molecule",
        target_ref="main",
        integration_branch="main",
        settings=lambda: _settings(world, tmp_path, shared_land=False),
        clock=lambda: NOW,
        material=Material({}),
        finish=candidate,
    )
    assert found is not None and found.boundary == FINISH_EXACT
    assert found.candidate == candidate and found.release_commit is None
