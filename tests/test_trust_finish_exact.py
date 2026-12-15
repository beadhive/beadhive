"""The trust seam at ``finish-exact`` (bh-8caoj8; trust ADR Amendment S1B, 1b.2 and 1b.3).

Every row of the bead's acceptance table is a test here, through the production verifier and
real cryptography (``test_trust_policy``'s world: a planted Sigstore, a throwaway validator
repository, the in-memory fake backend).  No network, no wall clock, planted dummies only.

| Check | Expected | Tests |
|---|---|---|
| Each of F1, F2, F5 broken in a test | verdict advisory; shadow evaluation records which check
  failed | ``test_f1_*``, ``test_f2_*``, ``test_f5_*`` |
| submit/merge attested record for an equal tree, read at finish-exact | never counts |
  ``test_a_stage_1_record_never_counts_at_finish_exact`` |
| finish-exact record read at submit/merge/molecule | never counts |
  ``test_a_finish_exact_record_counts_nowhere_else`` |
| finish-exact in shadow_at only | counts false; evaluation recorded, no decision |
  ``test_shadow_at_*`` |
| conservative / pr / loose / shared-land hive | counts false at finish-exact |
  ``test_f5_*`` |
| Ledger entry with M/P/C | round-trips; an old entry without them still reads |
  ``test_ledger_*`` |
| Pins and allow-list | no new pin set; a wider identity is refused | ``test_pins_*`` |
| Mode off, finish-exact not configured | attest/counts byte-for-byte today |
  ``test_unconfigured_*`` |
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
    CORR,
    DAY,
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

from beadhive.modules.config.contracts import GhActionsTrustPins, ValidationTrustConfig
from beadhive.modules.work.application.attested_store import ATTESTED_DIR, AttestedStore
from beadhive.modules.work.application.route_ledger import (
    LedgerEntry,
    Owner,
    RouteLedger,
    attest_checked,
)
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
    BackendEntry,
    FinishCandidate,
    LedgerFacts,
)

# The world fixtures, resolved by name (test_trust_policy's own; autouse included).
_routed_remotes_offline = _tp._routed_remotes_offline
git_env = _tp.git_env
hive = _tp.hive
sigstore = _tp.sigstore
world = _tp.world

EXACT = "finish-exact"
EPIC = "bh-x"  # the world's run names this bead: the finish's epic
PARENT = "c" * 40
CONTAINER = "d" * 40
CANDIDATE = FinishCandidate(EPIC, COMMIT, PARENT, CONTAINER)
FACTS = LedgerFacts(EXACT, "gate", EPIC, COMMIT, PARENT, CONTAINER)
#: The stage-1 return-time list, exactly what ``attest`` evaluated before S1B.
STAGE_1 = [name for name, _ in CHECKS if name not in ("stored-material", *FINISH_EXACT_CHECKS)]


def exact_rule(world, **changes) -> ValidationTrustConfig:
    changes.setdefault("accept_at", ["submit", "merge", EXACT])
    return world.rule(**changes)


def exact_policy(world, rule=None, **changes):
    changes.setdefault("shared_land", False)
    return world.policy(rule or exact_rule(world), **changes)


def exact_run(world, facts: LedgerFacts | None = FACTS, **changes):
    return replace(world.run(**changes), ledger=facts)


def _failed(report) -> list[str]:
    return [check.name for check in report.failed]


def _attest(policy, result, boundary=EXACT):
    return policy.attest(ENTRY, KEY, boundary, TREE, CMD_HASH, result)


def _shadow(policy, result, purpose="gate", boundary=EXACT):
    return policy.shadow_evaluate(ENTRY, KEY, boundary, TREE, CMD_HASH, result, purpose=purpose)


# ---- the column accepts, with every F condition holding --------------------------------------


def test_every_f_condition_holding_is_accepted_at_finish_exact(world, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    policy = exact_policy(world, recorder=store)
    assert policy.counts(ENTRY, KEY, EXACT)
    decision = _attest(policy, exact_run(world))
    assert decision == Accepted(ENTRY, KEY, EXACT, TREE, CMD_HASH)
    (path,) = (tmp_path / "validation" / ATTESTED_DIR / TREE / CMD_HASH).glob(
        f"{BACKEND}-*[0-9]-finish-exact.json"
    )
    record = json.loads(path.read_text())
    assert record["boundary"] == EXACT and record["ledger"] == FACTS.to_json()
    assert {c["name"] for c in record["checks"]} >= {"finish-landing", "candidate"}


def test_a_finish_exact_record_stem_names_its_column_and_an_old_stem_still_reads(world, tmp_path):
    """Seam review follow-up (bh-g17egp): a ``finish-exact`` record's file stem carries the column
    (``<entry>-<run>-finish-exact``), every other column's stem is unchanged, and a record kept
    under the old ``<entry>-<run>`` stem is still found by the reader."""
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    policy = exact_policy(world, recorder=store)
    assert _attest(policy, exact_run(world)) == Accepted(ENTRY, KEY, EXACT, TREE, CMD_HASH)
    folder = tmp_path / "validation" / ATTESTED_DIR / TREE / CMD_HASH
    (path,) = [p for p in folder.glob("*.json") if not p.name.endswith(".attestation.json")]
    assert path.name.endswith(f"-{EXACT}.json")
    old = path.with_name(path.name.removesuffix(f"-{EXACT}.json") + ".json")
    path.rename(old)
    (found,) = store.find(TREE, CMD_HASH, KEY, boundary=EXACT)
    assert found.path == old and found.boundary == EXACT


# ---- F1: the candidate, not only the tree ------------------------------------------------------

F1_BREAKS = {
    "no ledger facts": None,
    "boundary submit": replace(FACTS, boundary="submit"),
    "no boundary": replace(FACTS, boundary=None),
    "purpose shadow": replace(FACTS, purpose="shadow"),
    "no M, P, C": LedgerFacts(EXACT, "gate", EPIC),
    "M is another commit": replace(FACTS, merge="e" * 40),
    "bead is not the epic": replace(FACTS, bead="bh-y"),
}


@pytest.mark.parametrize("facts", F1_BREAKS.values(), ids=F1_BREAKS.keys())
def test_f1_broken_is_advisory_and_the_shadow_evaluation_names_it(world, facts):
    policy = exact_policy(world)
    result = exact_run(world, facts)
    decision = _attest(policy, result)
    assert isinstance(decision, Advisory) and "(candidate)" in decision.reason
    report = _shadow(policy, result)
    assert _failed(report) == ["candidate"] and not report.accepted
    assert report.shadow is not None and isinstance(report.decision, Advisory)


def test_f1_the_signed_candidate_must_be_m(world):
    """The ledger names M, but the attestation signs another commit (and so another tree):
    never counts."""
    other = replace(FACTS, merge="e" * 40)
    result = exact_run(world, other, candidate__commit="e" * 40)
    report = exact_policy(world).evaluate(ENTRY, KEY, EXACT, TREE, CMD_HASH, result)
    assert "candidate" in _failed(report) and not report.accepted


def test_f1_a_shadow_entry_never_counts_even_in_accept(world):
    """A run opened as ``shadow`` while finish-exact was in shadow_at never counts, even once
    finish-exact moved to accept_at: ``attest`` requires purpose ``gate``."""
    result = exact_run(world, replace(FACTS, purpose="shadow"))
    assert isinstance(_attest(exact_policy(world), result), Advisory)
    shadow = _shadow(exact_policy(world), result, purpose="shadow")
    assert _failed(shadow) == [] and not shadow.accepted


# ---- F2: no reuse into or out of the column ----------------------------------------------------


def _ledger(tmp_path) -> RouteLedger:
    return RouteLedger(tmp_path / "routes", owner=lambda: Owner(pid=1, start="linux:1"))


def _open(ledger, result, *, boundary, candidate=None):
    return ledger.open(
        result.ref,
        type="gh-actions",
        purpose="gate",
        keys=(KEY,),
        jobs=1,
        corr=CORR,
        boundary=boundary,
        candidate=candidate,
    )


def test_attest_checked_hands_the_seam_the_ledger_facts_at_finish_exact(world, tmp_path):
    ledger = _ledger(tmp_path)
    result = world.run()
    _open(ledger, result, boundary=EXACT, candidate=CANDIDATE)
    decision = attest_checked(
        ledger, exact_policy(world), ENTRY, KEY, EXACT, TREE, CMD_HASH, result
    )
    assert decision == Accepted(ENTRY, KEY, EXACT, TREE, CMD_HASH)


@pytest.mark.parametrize(
    "dispatched,read",
    [("submit", EXACT), ("merge", EXACT), (None, EXACT), (EXACT, "submit"), (EXACT, "merge")],
)
def test_f2_a_run_never_moves_into_or_out_of_finish_exact_at_return_time(
    world, tmp_path, dispatched, read
):
    ledger = _ledger(tmp_path)
    result = world.run()
    _open(ledger, result, boundary=dispatched, candidate=CANDIDATE if dispatched == EXACT else None)
    policy = exact_policy(world, recorder=Recorded())
    decision = attest_checked(ledger, policy, ENTRY, KEY, read, TREE, CMD_HASH, result)
    assert isinstance(decision, Advisory) and "F2" in decision.reason
    assert policy.recorder.reports == []  # refused before the seam: nothing evaluated


def test_f2_the_shadow_evaluation_records_a_run_dispatched_elsewhere(world):
    """At return time F2's breach is the ledger's column, which F1 reads: recorded as
    ``candidate``."""
    report = _shadow(exact_policy(world), exact_run(world, replace(FACTS, boundary="submit")))
    assert _failed(report) == ["candidate"]
    assert "'submit'" in report.check("candidate").detail


@pytest.fixture
def stage_1_record(world, tmp_path):
    """An attested record of (TREE, CMD_HASH, KEY) accepted at submit."""
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    assert isinstance(_attest(exact_policy(world, recorder=store), world.run(), "submit"), Accepted)
    return store


@pytest.fixture
def exact_record(world, tmp_path):
    """An attested record of the same (TREE, CMD_HASH, KEY) accepted at finish-exact."""
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    assert isinstance(_attest(exact_policy(world, recorder=store), exact_run(world)), Accepted)
    return store


def _reuse(world, store, boundary, candidate=None):
    from beadhive.bootstrap.attested_validation import AttestedReuse

    return AttestedReuse(
        policy=exact_policy(world), store=store, boundary=boundary, candidate=candidate
    )


def test_a_stage_1_record_never_counts_at_finish_exact(world, stage_1_record):
    store = stage_1_record
    assert _reuse(world, store, "submit").lookup(KEY, CMD_HASH, TREE) is not None  # control
    assert list(store.find(TREE, CMD_HASH, KEY, boundary=EXACT)) == []
    assert _reuse(world, store, EXACT, CANDIDATE).lookup(KEY, CMD_HASH, TREE) is None
    # Handed to reverify anyway, F2's ``column`` check refuses it.
    (found,) = store.find(TREE, CMD_HASH, KEY)
    report = _reverify(exact_policy(world), found, EXACT, CANDIDATE)
    assert "column" in _failed(report) and not report.accepted


@pytest.mark.parametrize("column", ["submit", "merge", "molecule"])
def test_a_finish_exact_record_counts_nowhere_else(world, exact_record, column):
    store = exact_record
    assert _reuse(world, store, EXACT, CANDIDATE).lookup(KEY, CMD_HASH, TREE) is not None
    assert list(store.find(TREE, CMD_HASH, KEY, boundary=column)) == []
    assert _reuse(world, store, column).lookup(KEY, CMD_HASH, TREE) is None
    (found,) = store.find(TREE, CMD_HASH, KEY)
    report = _reverify(exact_policy(world), found, column)
    assert _failed(report)[-1:] == ["column"] and not report.accepted


def test_f1_at_use_needs_the_readers_own_candidate(world, exact_record):
    (found,) = exact_record.find(TREE, CMD_HASH, KEY, boundary=EXACT)
    policy = exact_policy(world)
    assert _reverify(policy, found, EXACT, CANDIDATE).accepted
    for other in (None, replace(CANDIDATE, parent="e" * 40), replace(CANDIDATE, epic="bh-y")):
        report = _reverify(policy, found, EXACT, other)
        assert _failed(report) == ["candidate"] and not report.accepted


def _reverify(policy, found, boundary, candidate=None):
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
    )


# ---- F5: the local land path under relaxed ------------------------------------------------------

F5_HIVES = {
    "conservative": {"validation": "conservative"},
    "loose": {"validation": "loose"},
    "pr": {"landing": "pr"},
    "shared land": {"shared_land": True},
    "shared land unknown": {"shared_land": None},
}


@pytest.mark.parametrize("hive_settings", F5_HIVES.values(), ids=F5_HIVES.keys())
def test_f5_broken_counts_false_is_advisory_and_is_recorded(world, hive_settings):
    policy = exact_policy(world, **hive_settings)
    assert not policy.counts(ENTRY, KEY, EXACT)
    assert isinstance(_attest(policy, exact_run(world)), Advisory)
    report = _shadow(policy, exact_run(world))
    assert "finish-landing" in _failed(report)
    assert set(_failed(report)) <= {"finish-landing", "local-landing"}


def test_f5_leaves_a_conservative_hive_at_submit_as_it_was(world):
    policy = exact_policy(world, validation="conservative", shared_land=None)
    assert policy.counts(ENTRY, KEY, "submit")
    assert isinstance(_attest(policy, world.run(), "submit"), Accepted)


def test_f5_shared_land_is_the_hives_effective_setting(world, hive, monkeypatch):
    from beadhive import selective_validation, worktree

    entry, _repo = hive
    calls = []
    monkeypatch.setattr(
        worktree, "shared_integration_active", lambda cfg, entry: calls.append(1) or True
    )
    stage_1 = _edge_cfg(world, trust=_trust_dict(world))
    assert selective_validation.hive_trust_settings(stage_1, entry).shared_land is None
    assert calls == []  # finish-exact not configured: nothing more is read
    exact = _edge_cfg(world, trust=_trust_dict(world, accept_at=["submit", EXACT]))
    assert selective_validation.hive_trust_settings(exact, entry).shared_land is True
    shadow = _edge_cfg(world, trust=_trust_dict(world, shadow_at=[EXACT]))
    assert selective_validation.hive_trust_settings(shadow, entry).shared_land is True
    pr = {**entry, "work": {"landing": "pr"}}
    assert selective_validation.hive_trust_settings(exact, pr).shared_land is False


# ---- shadow_at: evaluated and recorded, no decision -------------------------------------------


def test_shadow_at_only_counts_false_and_records_without_deciding(world, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    rule = world.rule(accept_at=["submit"], shadow_at=[EXACT])
    policy = exact_policy(world, rule, recorder=store)
    assert not policy.counts(ENTRY, KEY, EXACT)
    assert isinstance(_attest(policy, exact_run(world)), Advisory)
    report = _shadow(policy, exact_run(world, replace(FACTS, purpose="shadow")), "shadow")
    assert _failed(report) == ["accept-at"] and "shadow_at" in report.check("accept-at").detail
    assert not report.accepted and isinstance(report.decision, Advisory)
    store.record(report)
    assert not (tmp_path / "validation" / ATTESTED_DIR).exists()
    (path,) = (tmp_path / "validation" / "trust-reports").rglob("*.json")
    body = json.loads(path.read_text())
    assert body["accepted"] is False and body["shadow"]["decision"] is None
    assert body["shadow"]["purpose"] == "shadow" and body["ledger"]["merge"] == COMMIT


def test_shadow_at_submit_never_counts_either(world):
    rule = world.rule(accept_at=["merge"], shadow_at=["submit"])
    policy = exact_policy(world, rule)
    assert not policy.counts(ENTRY, KEY, "submit") and policy.counts(ENTRY, KEY, "merge")


def test_shadow_ttl_is_as_of_the_runs_completion_and_the_lag_is_recorded(world):
    """Three days after the run (TTL one day): ``attest`` would refuse the stale signature, the
    shadow evaluation checks the TTL as of completion and records the lag beside it."""
    later = NOW + 3 * DAY
    result = exact_run(world, replace(FACTS, purpose="shadow"))
    stale = exact_policy(world, clock=later).evaluate(ENTRY, KEY, EXACT, TREE, CMD_HASH, result)
    assert "verified" in _failed(stale)
    report = _shadow(exact_policy(world, clock=later), result, "shadow")
    assert _failed(report) == [] and report.check("verified").ok
    assert report.shadow.as_of_source == "created_at"
    assert report.shadow.lag_seconds == (later - report.shadow.as_of).total_seconds() > 2 * 86400


def test_shadow_without_a_completion_time_checks_the_ttl_now(world):
    result = exact_run(world, replace(FACTS, purpose="shadow"), created_at="not a time")
    report = _shadow(exact_policy(world, clock=NOW + 3 * DAY), result, "shadow")
    assert report.shadow.as_of_source == "evaluation" and report.shadow.lag_seconds == 0
    assert "verified" in _failed(report)


def test_shadow_evaluation_is_none_under_mode_off(world):
    policy = exact_policy(world, exact_rule(world, mode="off"))
    assert _shadow(policy, exact_run(world)) is None


def test_ingest_routes_a_finish_exact_shadow_entry_to_the_shadow_evaluation(world, tmp_path):
    from beadhive.bootstrap.validation_routing import _shadow_reports

    result = world.run()

    class Port:
        def signed_material(self, ref, key):
            return result.attestation, result.bundle

    rule = world.rule(accept_at=["submit"], shadow_at=[EXACT])
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    entry = LedgerEntry(
        job="j",
        ref=result.ref,
        type="gh-actions",
        purpose="shadow",
        owner=Owner(pid=1, start="linux:1"),
        keys=(KEY,),
        jobs=1,
        opened_at=0.0,
        corr=CORR,
        boundary=EXACT,
        merge=COMMIT,
        parent=PARENT,
        container=CONTAINER,
    )
    written = _shadow_reports(
        exact_policy(world, rule),
        store,
        {KEY: f"just attest-{KEY}"},
        {BACKEND: Port()},
        entry,
        list(result.verdicts),
        lambda _line: None,
    )
    assert written == 1
    (path,) = (tmp_path / "validation" / "trust-reports").rglob("*.json")
    body = json.loads(path.read_text())
    assert body["boundary"] == EXACT and body["shadow"]["purpose"] == "shadow"
    failed = [c["name"] for c in body["checks"] if not c["ok"]]
    assert failed == ["accept-at"]  # F1 holds against the entry's own M, P, C


# ---- the route ledger: M, P, C and the scoped query ----------------------------------------------


def test_ledger_entry_with_m_p_c_round_trips(world, tmp_path):
    ledger = _ledger(tmp_path)
    result = world.run()
    opened = _open(ledger, result, boundary=EXACT, candidate=CANDIDATE)
    (read,) = ledger.entries()
    assert read == opened and LedgerEntry.from_json(opened.to_json()) == opened
    assert read.facts == FACTS and read.facts.candidate == CANDIDATE
    assert opened.to_json()["candidate"] == {
        "merge": COMMIT,
        "parent": PARENT,
        "container": CONTAINER,
    }


def test_ledger_an_old_entry_without_m_p_c_still_reads(world, tmp_path):
    ledger = _ledger(tmp_path)
    opened = _open(ledger, world.run(), boundary="submit")
    data = opened.to_json()
    assert "candidate" not in data  # an entry without them is written exactly as before
    for missing in ("boundary", "corr"):
        data.pop(missing)
    old = LedgerEntry.from_json(data)
    assert (old.merge, old.parent, old.container, old.boundary) == (None, None, None, None)


@pytest.mark.parametrize(
    "candidate",
    [{"merge": COMMIT}, {"merge": COMMIT, "parent": PARENT, "container": 7}, "x"],
)
def test_ledger_a_partial_candidate_is_malformed(world, tmp_path, candidate):
    data = _open(_ledger(tmp_path), world.run(), boundary=EXACT).to_json()
    data["candidate"] = candidate
    with pytest.raises((ValueError, TypeError)):
        LedgerEntry.from_json(data)


def test_ledger_a_candidate_is_recorded_only_at_finish_exact_for_its_epic(world, tmp_path):
    ledger = _ledger(tmp_path)
    with pytest.raises(ValueError, match="finish-exact"):
        _open(ledger, world.run(), boundary="submit", candidate=CANDIDATE)
    with pytest.raises(ValueError, match="epic"):
        _open(ledger, world.run(), boundary=EXACT, candidate=replace(CANDIDATE, epic="bh-y"))


def test_ledger_finish_exact_entries_are_scoped_by_the_routing_table(world, tmp_path):
    ledger = _ledger(tmp_path)
    routed = {BACKEND: ENTRY}
    base = world.run()

    def run(n: int):  # distinct requests: distinct wrapper commits, distinct ledger jobs
        return replace(base, ref=replace(base.ref, head_sha=str(n) * 40))

    exact = _open(ledger, run(1), boundary=EXACT, candidate=CANDIDATE)
    _open(ledger, run(2), boundary="submit")  # another column: out of scope
    released = ledger.release(_open(ledger, run(3), boundary=EXACT, candidate=CANDIDATE), "timeout")
    found = ledger.finish_exact_entries(EPIC, routed)
    assert [e.job for e in found] == [exact.job, released.job]  # open or released
    assert ledger.finish_exact_entries("bh-y", routed) == []  # another bead
    reshaped = {BACKEND: BackendEntry(BACKEND, "gh-actions", "candidate-ref")}
    assert ledger.finish_exact_entries(EPIC, reshaped) == []  # not main-with-input
    assert ledger.finish_exact_entries(EPIC, {}) == []  # no longer routed


def test_finish_exact_configured_reads_shadow_at_and_accept_at(world):
    assert exact_policy(world).finish_exact_configured(BACKEND)
    shadow = world.rule(accept_at=["submit"], shadow_at=[EXACT])
    assert exact_policy(world, shadow).finish_exact_configured(BACKEND)
    assert not exact_policy(world, world.rule()).finish_exact_configured(BACKEND)
    assert not exact_policy(world, exact_rule(world, mode="off")).finish_exact_configured(BACKEND)
    assert not exact_policy(world).finish_exact_configured("unknown")


# ---- F3: the same pins, the same allow-list ------------------------------------------------------


def test_pins_there_is_one_pin_set_and_one_allow_list():
    fields = ValidationTrustConfig.model_fields
    assert [n for n, f in fields.items() if f.annotation is GhActionsTrustPins] == ["pins"]
    assert not [n for n in fields if "finish" in n or "exact" in n]
    assert [n for n in fields if "digest" in n] == ["validator_digests"]
    assert set(GhActionsTrustPins.model_fields) == {
        "repository_id",
        "identity",
        "source_ref",
        "trigger",
        "trusted_root_sha256",
        "seed_identity",
    }


def test_pins_finish_exact_verifies_under_the_entrys_own_rule(world):
    seen = []
    rule = exact_rule(world)
    policy = exact_policy(world, rule)
    factory = policy.verifier_factory

    def spy(name, used, root):
        seen.append((name, used))
        return factory(name, used, root)

    policy.verifier_factory = spy
    assert isinstance(_attest(policy, exact_run(world)), Accepted)
    assert seen == [(BACKEND, rule)]


@pytest.mark.parametrize(
    "claims",
    [
        {"workflow": ".github/workflows/other.yml"},
        {"ref": "refs/heads/feature"},
        {"repository": "example/fork"},
    ],
)
def test_pins_a_wider_identity_is_refused(world, claims):
    report = exact_policy(world).evaluate(
        ENTRY, KEY, EXACT, TREE, CMD_HASH, exact_run(world, claim_changes=claims)
    )
    assert "verified" in _failed(report) and not report.accepted


@pytest.mark.parametrize(
    "identity",
    [
        "https://github.com/example/example/",
        "https://github.com/example/example/.github/workflows/validate-dispatch.yml",
    ],
)
def test_pins_a_wider_configured_identity_is_refused_by_the_config(world, identity):
    with pytest.raises(ValueError, match="exact certificate identity"):
        exact_rule(world, pins={**world.rule().pins.model_dump(), "identity": identity})


# ---- mode off / finish-exact not configured: today's behaviour byte for byte --------------------


def test_unconfigured_counts_are_todays(world):
    policy = world.policy()  # stage 1: accept at submit and merge, no shared-land input
    for entry in (LOCAL, ENTRY, *REMOTE_ENTRIES):
        for key in KEYS:
            for column in COLUMNS:
                expected = entry.is_local or (
                    entry == ENTRY and key == KEY and column in ("submit", "merge")
                )
                assert policy.counts(entry, key, column) == expected, (entry, key, column)


@pytest.mark.parametrize("column", ["submit", "merge"])
def test_unconfigured_attest_reports_and_records_are_todays(world, tmp_path, column):
    shadow_store = AttestedStore(tmp_path / "shadow", clock=lambda: NOW)
    report = world.policy(world.rule(mode="shadow"), recorder=shadow_store).evaluate(
        ENTRY, KEY, column, TREE, CMD_HASH, world.run()
    )
    assert [c.name for c in report.checks] == STAGE_1
    assert report.expected_names == tuple(STAGE_1)
    shadow_store.record(report)
    (path,) = (tmp_path / "shadow").rglob("*.json")
    assert set(json.loads(path.read_text())) == {
        "kind", "schema", "entry", "key", "boundary", "tree", "cmd_hash", "mode",
        "accepted", "reason", "checks", "binding", "recorded_at",
    }  # fmt: skip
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
    policy = exact_policy(world, exact_rule(world, mode="off"))
    baseline = AdvisoryOnly()
    for entry in (LOCAL, *REMOTE_ENTRIES):
        for column in COLUMNS:
            assert policy.counts(entry, KEY, column) == baseline.counts(entry, KEY, column)
    assert isinstance(_attest(policy, exact_run(world)), Advisory)


def test_unconfigured_reuse_filter_never_reaches_finish_exact(world, tmp_path):
    """Without a finish candidate no caller reaches the column; with one, the filter is at
    finish-exact and carries it."""
    from beadhive.bootstrap.attested_validation import reuse_filter

    cfg = _edge_cfg(world, trust=_trust_dict(world, accept_at=["submit", EXACT]))

    def build(**more):
        return reuse_filter(
            cfg,
            {},
            phase="molecule",
            target_ref="main",
            integration_branch="main",
            settings=lambda: _settings(world, tmp_path, shared_land=False),
            clock=lambda: NOW,
            material=Material({}),
            **more,
        )

    assert build() is None  # column finish: nothing accepts there
    found = build(finish=CANDIDATE)
    assert found is not None and found.boundary == EXACT and found.candidate == CANDIDATE
    assert found.policy.shared_land is False


def test_finish_exact_check_names_are_distinct_from_every_other(world):
    names = [name for name, _ in CHECKS]
    assert len(names) == len(set(names))
    assert set(FINISH_EXACT_CHECKS) <= set(names)
    assert expected_checks(EXACT) == tuple(
        n for n in names if n not in ("stored-material", "column")
    )
