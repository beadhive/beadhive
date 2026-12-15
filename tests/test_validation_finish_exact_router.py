"""The routing executor at ``finish-exact`` (bh-l26fnu; trust ADR Amendment S1B, 1b.3 step 3).

Every row of the bead's acceptance table is a test here, against the in-memory fake backend, a
real route ledger in a temporary directory and an injected clock; the gate-level rows go
through ``selective_validation.run`` on a throwaway git hive.  No network, no wall-clock wait;
planted dummy values only.

| Check | Expected | Tests |
|---|---|---|
| finish-exact in neither list | resubmit's advisory shadow dispatched as today |
  ``test_outside_the_scope_the_advisory_shadow_is_dispatched_as_today`` |
| finish-exact entry in the ledger and the column in a list | no advisory shadow for that bead |
  ``test_a_finish_exact_entry_in_the_ledger_suppresses_the_beads_shadows`` |
| Column removed from both lists | suppression lifts at once |
  ``test_removing_the_column_from_both_lists_lifts_the_suppression_at_once`` |
| Accept-mode evidence key | recorded by the shadow evaluation, not ``attest``, not re-routed |
  ``test_an_evidence_key_rides_the_gate_run_and_is_recorded_not_attested`` |
| Finish-exact M run (a remote placement) | every key's identity held through ``hold_identity``,
  sorted by ``cmd_hash``, before the first dispatch; released on close |
  ``test_a_finish_exact_gate_holds_every_identity_in_cmd_hash_order_and_releases_on_close`` |
| D4 at finish-exact | no local runs/verdicts/carried record for an accepted key |
  ``test_d4_at_finish_exact_an_accepted_key_leaves_no_local_record`` |
| ``reachable_columns("molecule")`` | includes finish-exact |
  ``test_reachable_columns_of_molecule_include_finish_exact`` |
| No candidate passed | every gate path byte-for-byte today |
  ``test_no_candidate_is_todays_request`` and ``test_no_candidate_*`` |
| Workflow concurrency-group shape test | passes on the current expression |
  ``test_the_dispatch_workflow_concurrency_group_shape`` |
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path

import pytest
from tests.test_validation_routed_gate import (
    BEAD,
    COMMIT,
    TREE,
    DispatchFake,
    LocalRuns,
    Trust,
    _cfg,
    _gate,
    _sh,
    fake,
    fleet,
    gh,
    git_env,
    hive,
    key,
    local,
    router,
    table,
)

from beadhive.modules.work.application.validation_router import Candidate
from beadhive.modules.work.application.validation_routing import reachable_columns
from beadhive.modules.work.contracts.trust_seam import FinishCandidate
from beadhive.modules.work.domain.remote_attestation import command_hash

# The fixtures this module reuses by name.
_FIXTURES = (fleet, git_env, hive)

EXACT = "finish-exact"
PARENT = "c" * 40
CONTAINER = "d" * 40
FINISH = FinishCandidate(BEAD, COMMIT, PARENT, CONTAINER)
EXACT_CANDIDATE = Candidate(tree=TREE, commit=COMMIT, bead=BEAD, finish=FINISH)
PLAIN_CANDIDATE = Candidate(tree=TREE, commit=COMMIT, bead=BEAD)


class ExactTrust(Trust):
    """Counts local entries and ``unit`` on the remote entries named; knows ``finish-exact``'s
    configuration (``configured``) and records every shadow evaluation."""

    def __init__(self, *remote: str, configured: bool = True, **kw) -> None:
        super().__init__(*remote, **kw)
        self.configured = configured
        self.evaluated: list[tuple] = []

    def counts(self, entry, key, boundary) -> bool:
        return entry.type == "local" or (entry.name in self.remote and key == "unit")

    def finish_exact_configured(self, name: str) -> bool:
        return self.configured

    def shadow_evaluate(self, entry, key, boundary, tree, cmd_hash, result, *, purpose):
        self.evaluated.append((entry.name, key, boundary, tree, cmd_hash, purpose, result.ledger))
        return f"report:{key}"


def _phase2(tmp_path, **top):
    remote = fake(tmp_path, "gh-m", DispatchFake)
    return remote, table(gh("gh-m", dispatch="main-with-input"), local(), **top)


def _gate_ledger_entries(r):
    return [e for e in r.ledger.entries() if e.purpose == "gate"]


# ---- evidence keys ----------------------------------------------------------------------------


def test_an_evidence_key_rides_the_gate_run_and_is_recorded_not_attested(tmp_path):
    remote, tbl = _phase2(tmp_path)
    trust = ExactTrust("gh-m")
    r, _clock, _lines = router(tmp_path, tbl, trust, remote, boundary=EXACT)
    reports: list = []
    r.io.record_report = reports.append
    gate = r.start([key("unit"), key("docs")], EXACT_CANDIDATE)
    # unit is a gate key; docs is admitted but not counted: it runs locally AND rides along.
    assert [x.backend.name for x in gate.remote] == ["gh-m"] and gate.local == ["docs"]
    (run,) = remote._runs.values()
    assert sorted(k.key for k in run.request.keys) == ["docs", "unit"]
    (entry,) = _gate_ledger_entries(r)
    assert (entry.boundary, entry.purpose) == (EXACT, "gate")
    assert entry.facts.candidate == FINISH
    assert sorted(entry.keys) == ["docs", "unit"]
    assert [e.purpose for e in r.ledger.entries()] == ["gate"]  # no shadow: docs rides the gate
    assert gate.evidence_keys == {"docs"}
    local_runs = LocalRuns()
    out = gate.finish(local_runs)
    assert out == {"unit": 0}  # the gate key's result only; the evidence key has none
    assert [a[1] for a in trust.attested] == ["unit"]  # never `attest`
    assert [e[1:3] for e in trust.evaluated] == [("docs", EXACT)]
    assert trust.evaluated[0][5] == "gate" and trust.evaluated[0][6].candidate == FINISH
    assert reports == ["report:docs"] and gate.evidence_recorded == {"docs": True}
    assert local_runs.ran == []  # not re-routed: the caller runs docs locally by its own loop
    assert gate.rerouted == []


def test_an_evidence_key_with_no_shadow_evaluation_is_recorded_nowhere(tmp_path):
    remote, tbl = _phase2(tmp_path)

    class NoEvaluation(Trust):
        def counts(self, entry, key, boundary):
            return entry.type == "local" or key == "unit"

    trust = NoEvaluation("gh-m")
    r, _clock, _lines = router(tmp_path, tbl, trust, remote, boundary=EXACT)
    gate = r.start([key("unit"), key("docs")], EXACT_CANDIDATE)
    assert gate.finish(LocalRuns()) == {"unit": 0}
    assert gate.evidence_recorded == {"docs": False}


def test_an_unexpected_shadow_evaluation_error_never_aborts_the_gate_keys(tmp_path):
    """Router review follow-up (bh-g17egp): evidence is advisory, so a seam error recording it
    -- any exception, not only ``OSError`` / ``ValueError`` / ``TypeError`` -- records nothing
    for that key and the gate key's result is still decided."""
    remote, tbl = _phase2(tmp_path)

    class Raising(ExactTrust):
        def shadow_evaluate(self, *args, **kwargs):
            raise RuntimeError("planted seam bug")

    trust = Raising("gh-m")
    r, _clock, lines = router(tmp_path, tbl, trust, remote, boundary=EXACT)
    gate = r.start([key("unit"), key("docs")], EXACT_CANDIDATE)
    assert gate.finish(LocalRuns()) == {"unit": 0}
    assert gate.evidence_recorded == {"docs": False}
    assert [a[1] for a in trust.attested] == ["unit"]
    assert any("evidence docs: report not recorded: RuntimeError" in line for line in lines)


def test_an_advisory_gate_answer_reroutes_only_the_gate_key_never_the_evidence(tmp_path):
    remote, tbl = _phase2(tmp_path)
    trust = ExactTrust("gh-m", decision="advisory")
    r, _clock, _lines = router(tmp_path, tbl, trust, remote, boundary=EXACT)
    gate = r.start([key("unit"), key("docs")], EXACT_CANDIDATE)
    local_runs = LocalRuns()
    out = gate.finish(local_runs)
    assert local_runs.ran == ["unit"] and out == {"unit": 0}  # re-routed local; docs is not
    assert gate.rerouted == ["unit"] and "docs" not in out
    assert gate.evidence_recorded == {"docs": True}


def test_evidence_does_not_ride_a_gate_of_another_column(tmp_path):
    remote, tbl = _phase2(tmp_path)
    r, _clock, _lines = router(tmp_path, tbl, ExactTrust("gh-m"), remote, boundary="finish")
    gate = r.start([key("unit"), key("docs")], EXACT_CANDIDATE)  # a candidate, another column
    assert gate.evidence_keys == set()
    (gate_entry,) = _gate_ledger_entries(r)
    assert sorted(gate_entry.keys) == ["unit"] and gate_entry.facts.candidate is None
    assert gate_entry.boundary == "finish"


def test_no_candidate_is_todays_request(tmp_path):
    remote, tbl = _phase2(tmp_path)
    r, _clock, _lines = router(tmp_path, tbl, ExactTrust("gh-m"), remote, boundary="submit")
    gate = r.start([key("unit"), key("docs")], PLAIN_CANDIDATE)
    assert gate.evidence_keys == set()
    by_purpose = {e.purpose: sorted(e.keys) for e in r.ledger.entries()}
    assert by_purpose == {"gate": ["unit"], "shadow": ["docs"]}  # docs gets its advisory shadow
    assert all(e.facts.candidate is None for e in r.ledger.entries())
    assert gate.finish(LocalRuns()) == {"unit": 0}
    assert gate.evidence_recorded == {} and ExactTrust().evaluated == []


# ---- identity locks (bh-xmz1bj meets Amendment S1B) -------------------------------------------


def test_a_finish_exact_gate_holds_every_identity_in_cmd_hash_order_and_releases_on_close(
    tmp_path,
):
    """A finish-exact M run is a remote placement (routing ADR item 8): before its first remote
    dispatch it takes, through ``hold_identity``, the identity lock of every key it validates
    -- the evidence key ``docs`` included, which rides the gate run -- once each, on M's tree,
    sorted by ``cmd_hash``; :meth:`close` releases them in reverse."""
    remote, tbl = _phase2(tmp_path)
    r, _clock, _lines = router(tmp_path, tbl, ExactTrust("gh-m"), remote, boundary=EXACT)
    events: list = []

    @contextmanager
    def hold(tree, digest):
        events.append(("enter", tree, digest, len(remote._runs)))
        yield
        events.append(("exit", tree, digest))

    r.io.hold_identity = hold
    keys = [key("lint"), key("unit"), key("docs")]
    order = sorted(k.cmd_hash for k in keys)
    assert [k.cmd_hash for k in keys] != order  # input order differs from the lock order
    gate = r.start(keys, EXACT_CANDIDATE)
    assert [x.backend.name for x in gate.remote] == ["gh-m"] and "docs" in gate.evidence_keys
    # every lock taken on M's tree, sorted, before any remote run existed
    assert events == [("enter", TREE, digest, 0) for digest in order]
    gate.close()
    assert events[len(order) :] == [("exit", TREE, digest) for digest in reversed(order)]
    gate.close()  # closing twice releases nothing twice
    assert len(events) == 2 * len(order)


# ---- shadow suppression -----------------------------------------------------------------------


def _first_finish(tmp_path, tbl, remote):
    """A finish-exact gate run leaves a (released) M entry in the ledger."""
    r, _clock, _lines = router(tmp_path, tbl, ExactTrust("gh-m"), remote, boundary=EXACT)
    r.start([key("unit"), key("docs")], EXACT_CANDIDATE).close()


def _resubmit(tmp_path, tbl, remote, trust):
    r, _clock, lines = router(tmp_path, tbl, trust, remote, boundary="submit")
    r.start([key("docs")], PLAIN_CANDIDATE).close()
    shadows = [e for e in r.ledger.entries() if e.purpose == "shadow"]
    return shadows, lines


def test_outside_the_scope_the_advisory_shadow_is_dispatched_as_today(tmp_path):
    remote, tbl = _phase2(tmp_path)
    shadows, lines = _resubmit(tmp_path, tbl, remote, ExactTrust(configured=False))
    assert [s.keys for s in shadows] == [("docs",)]
    assert not any("suppressed" in line for line in lines)


def test_finish_exact_in_neither_list_with_an_old_entry_still_dispatches(tmp_path):
    remote, tbl = _phase2(tmp_path)
    _first_finish(tmp_path, tbl, remote)  # an M entry is in the ledger ...
    shadows, _lines = _resubmit(tmp_path, tbl, remote, ExactTrust(configured=False))
    assert [s.keys for s in shadows] == [("docs",)]  # ... but the column is in no list


def test_a_finish_exact_entry_in_the_ledger_suppresses_the_beads_shadows(tmp_path):
    remote, tbl = _phase2(tmp_path)
    _first_finish(tmp_path, tbl, remote)
    before = len(remote._runs)
    shadows, lines = _resubmit(tmp_path, tbl, remote, ExactTrust(configured=True))
    assert shadows == [] and len(remote._runs) == before
    assert any("advisory shadows suppressed" in line for line in lines)


def test_the_suppression_is_scoped_to_the_bead(tmp_path):
    remote, tbl = _phase2(tmp_path)
    _first_finish(tmp_path, tbl, remote)
    other = Candidate(tree=TREE, commit=COMMIT, bead="bh-other")
    r, _clock, _lines = router(
        tmp_path, tbl, ExactTrust(configured=True), remote, boundary="submit"
    )
    r.start([key("docs")], other).close()
    assert [e.ref.bead for e in r.ledger.entries() if e.purpose == "shadow"] == ["bh-other"]


def test_the_suppression_needs_a_main_with_input_entry(tmp_path):
    remote, tbl = _phase2(tmp_path)
    _first_finish(tmp_path, tbl, remote)
    plain = table(gh("gh-m"), local())  # the same name, no longer main-with-input
    r, _clock, _lines = router(
        tmp_path, plain, ExactTrust(configured=True), remote, boundary="submit"
    )
    r.start([key("docs")], PLAIN_CANDIDATE).close()
    assert [e.purpose for e in r.ledger.entries()].count("shadow") == 1


def test_removing_the_column_from_both_lists_lifts_the_suppression_at_once(tmp_path):
    remote, tbl = _phase2(tmp_path)
    _first_finish(tmp_path, tbl, remote)
    suppressed, _ = _resubmit(tmp_path, tbl, remote, ExactTrust(configured=True))
    assert suppressed == []
    lifted, _ = _resubmit(tmp_path, tbl, remote, ExactTrust(configured=False))
    assert [s.keys for s in lifted] == [("docs",)]  # the entry is still in the ledger


def test_a_trust_seam_that_cannot_say_suppresses_nothing(tmp_path):
    remote, tbl = _phase2(tmp_path)
    _first_finish(tmp_path, tbl, remote)
    shadows, _lines = _resubmit(tmp_path, tbl, remote, Trust())  # no finish_exact_configured
    assert [s.keys for s in shadows] == [("docs",)]


# ---- the contract row -------------------------------------------------------------------------


def test_reachable_columns_of_molecule_include_finish_exact():
    assert EXACT in reachable_columns("molecule")
    assert EXACT not in reachable_columns("submit")


# ---- the gate level: candidate threading, a second finish, D4 ---------------------------------


def _finish_cfg(trust_key: str = "unit"):
    return _cfg(
        {
            "enabled": True,
            "backends": [gh("gh-m", dispatch="main-with-input"), local()],
        }
    )


class _GateTrust(ExactTrust):
    def counts(self, entry, key, boundary) -> bool:
        return entry.type == "local" or (
            entry.name in self.remote and key == "unit" and boundary == EXACT
        )


def _head(repo: Path) -> str:
    return _sh(repo, "rev-parse", "HEAD^{commit}")


def _finish_gate(entry, cfg, candidate):
    from beadhive import selective_validation, validation_ledger

    ran: list[str] = []

    def runner(command):
        ran.append(command)
        validation_ledger.record(entry, "HEAD", command, 0, cfg=cfg)
        return 0

    rc = selective_validation.run(
        entry,
        cfg,
        base_rev="HEAD",
        head_rev="HEAD",
        runner=runner,
        full=True,
        phase="molecule",
        target_ref="main",
        bead=BEAD,
        candidate=candidate,
    )
    return rc, ran


def test_d4_at_finish_exact_an_accepted_key_leaves_no_local_record(
    hive, fleet, monkeypatch, capsys
):
    from beadhive import private_paths, validation_ledger
    from beadhive.bootstrap import validation_routing as routing
    from beadhive.modules.work.domain.impact import AttestKey

    entry, repo = hive
    fleet.classes["gh-m"] = DispatchFake
    trust = _GateTrust("gh-m")
    monkeypatch.setattr(routing, "trust_policy_for_hive", lambda *a, **k: trust)
    reports: list = []
    monkeypatch.setattr(
        routing.AttestedStore, "write_report", lambda _s, report: reports.append(report)
    )
    head = _head(repo)
    candidate = FinishCandidate(BEAD, head, PARENT, CONTAINER)
    rc, ran = _finish_gate(entry, _finish_cfg(), candidate)
    assert rc == 0 and ran == ["just attest-docs"]  # unit ran nowhere locally
    assert [a[:3] for a in trust.attested] == [("gh-m", "unit", EXACT)]
    # docs is the evidence key: it ran locally and rode the gate request
    assert [e[1] for e in trust.evaluated] == ["docs"] and reports == ["report:docs"]
    (run,) = fleet.fakes["gh-m"]._runs.values()
    assert sorted(k.key for k in run.request.keys) == ["docs", "unit"]
    assert "unit: remote green on gh-m" in capsys.readouterr().out
    unit = AttestKey("unit", "just attest-unit", selectors={})
    assert validation_ledger.key_verdict(entry, "HEAD", unit).state == "absent"
    validation = private_paths.git_private_root(repo) / "validation"
    tree = _sh(repo, "rev-parse", "HEAD^{tree}")
    unit_hash = command_hash("just attest-unit")
    assert not (validation / "verdicts" / tree / f"{unit_hash}.json").exists()
    assert not (validation / "carried" / tree / f"{unit_hash}.json").exists()
    assert not any(
        b"just attest-unit" in path.read_bytes()
        for path in (validation / "runs").rglob("*")
        if path.is_file()
    )


def test_a_second_finish_of_the_same_epic_builds_no_candidate(hive, fleet, monkeypatch, capsys):
    from beadhive.bootstrap import validation_routing as routing

    entry, repo = hive
    fleet.classes["gh-m"] = DispatchFake
    trust = _GateTrust("gh-m")
    monkeypatch.setattr(routing, "trust_policy_for_hive", lambda *a, **k: trust)
    monkeypatch.setattr(routing.AttestedStore, "write_report", lambda _s, _report: None)
    candidate = FinishCandidate(BEAD, _head(repo), PARENT, CONTAINER)
    first_rc, _ran = _finish_gate(entry, _finish_cfg(), candidate)
    assert first_rc == 0
    assert len(fleet.fakes["gh-m"]._runs) == 1  # M's run (the entry is closed on return ...)
    # ... so keep one in the ledger, as an unfinished finish would
    from beadhive import private_paths
    from beadhive.modules.work.application.route_ledger import RouteLedger
    from beadhive.modules.work.contracts.remote_backend import RunRef

    ledger = RouteLedger(private_paths.git_private_root(repo) / "validation" / "routes")
    (run,) = fleet.fakes["gh-m"]._runs.values()
    ledger.open(
        run.ref if isinstance(run.ref, RunRef) else run.ref,
        type="gh-actions",
        purpose="gate",
        keys=("unit",),
        jobs=1,
        corr="0f8fad5b-d9cb-469f-a165-70867728950e",
        boundary=EXACT,
        candidate=candidate,
    )
    capsys.readouterr()
    rc, ran = _finish_gate(entry, _finish_cfg(), candidate)
    err = capsys.readouterr().err
    assert rc == 0 and "finish candidate dropped" in err
    # today's local finish: unit now runs locally (docs' verdict is already recorded)
    assert ran == ["just attest-unit"] and trust.attested == [trust.attested[0]]


def test_no_candidate_through_run_is_todays_gate(hive, fleet, monkeypatch, capsys):
    from beadhive.bootstrap import validation_routing as routing

    entry, _repo = hive
    trust = Trust("gh-a")
    monkeypatch.setattr(routing, "trust_policy_for_hive", lambda *a, **k: trust)
    cfg = _cfg({"enabled": True, "advisory_shadow": False, "backends": [gh("gh-a"), local()]})
    rc, ran = _gate(entry, cfg)
    assert rc == 0 and trust.attested != [] and ran == []
    capsys.readouterr()


# ---- the candidate is dropped before any column read when the gate is not M's (bh-g17egp) -----


def _column_spies(monkeypatch):
    """Record the candidate every column-reading step of the gate receives."""
    from beadhive import selective_validation

    seen: dict[str, list] = {"reuse": [], "router": []}
    reuse, gate_router = selective_validation._attested_reuse, selective_validation._gate_router

    def spy_reuse(entry, cfg, phase, target_ref, candidate=None):
        seen["reuse"].append(candidate)
        return reuse(entry, cfg, phase, target_ref, candidate)

    def spy_router(entry, cfg, **kwargs):
        seen["router"].append(kwargs.get("candidate"))
        return gate_router(entry, cfg, **kwargs)

    monkeypatch.setattr(selective_validation, "_attested_reuse", spy_reuse)
    monkeypatch.setattr(selective_validation, "_gate_router", spy_router)
    return seen


@pytest.mark.parametrize(
    ("merge", "epic"), [("e" * 40, BEAD), (None, "bh-other")], ids=["head-not-m", "not-the-epic"]
)
def test_a_gate_that_is_not_ms_drops_the_candidate_before_any_column_read(
    hive, fleet, monkeypatch, capsys, merge, epic
):
    """Router review follow-up: the candidate is compared with the gate's head (and the request's
    bead with the epic) at the top of the run, so the boundary read filter, the router and the
    ledger never see ``finish-exact`` for a gate that is not M's."""
    from beadhive.bootstrap import validation_routing as routing

    entry, repo = hive
    fleet.classes["gh-m"] = DispatchFake
    trust = _GateTrust("gh-m")
    monkeypatch.setattr(routing, "trust_policy_for_hive", lambda *a, **k: trust)
    seen = _column_spies(monkeypatch)
    candidate = FinishCandidate(epic, merge or _head(repo), PARENT, CONTAINER)
    rc, ran = _finish_gate(entry, _finish_cfg(), candidate)
    err = capsys.readouterr().err
    assert rc == 0 and "finish candidate:" in err
    assert seen["reuse"] == [None] and seen["router"] == [None]
    assert sorted(ran) == ["just attest-docs", "just attest-unit"]  # column finish: all local
    assert trust.attested == []
    from beadhive import private_paths
    from beadhive.modules.work.application.route_ledger import RouteLedger

    ledger = RouteLedger(private_paths.git_private_root(repo) / "validation" / "routes")
    assert all(e.boundary != EXACT for e in ledger.entries())


def test_a_gate_whose_head_is_m_keeps_the_candidate(hive, fleet, monkeypatch, capsys):
    from beadhive.bootstrap import validation_routing as routing

    entry, repo = hive
    fleet.classes["gh-m"] = DispatchFake
    monkeypatch.setattr(routing, "trust_policy_for_hive", lambda *a, **k: _GateTrust("gh-m"))
    monkeypatch.setattr(routing.AttestedStore, "write_report", lambda _s, _report: None)
    seen = _column_spies(monkeypatch)
    candidate = FinishCandidate(BEAD, _head(repo), PARENT, CONTAINER)
    rc, _ran = _finish_gate(entry, _finish_cfg(), candidate)
    assert rc == 0 and seen["reuse"] == [candidate] and seen["router"] == [candidate]
    assert "finish candidate:" not in capsys.readouterr().err


# ---- the shadow variant's dispatch (bh-g17egp) -------------------------------------------------


class _ShadowTrust(ExactTrust):
    """``finish-exact`` in ``shadow_at``: no remote entry counts there."""

    def counts(self, entry, key, boundary) -> bool:
        return entry.type == "local"


def test_the_shadow_dispatch_opens_a_shadow_entry_for_m_and_runs_nothing(
    hive, fleet, monkeypatch, capsys
):
    from beadhive import private_paths, selective_validation
    from beadhive.bootstrap import validation_routing as routing
    from beadhive.modules.work.application.route_ledger import RouteLedger

    entry, repo = hive
    fleet.classes["gh-m"] = DispatchFake
    monkeypatch.setattr(routing, "trust_policy_for_hive", lambda *a, **k: _ShadowTrust("gh-m"))
    cfg = _finish_cfg()
    candidate = FinishCandidate(BEAD, _head(repo), PARENT, CONTAINER)
    line = selective_validation.dispatch_finish_shadow(
        entry, cfg, head_rev="HEAD", target_ref="main", candidate=candidate
    )
    assert line.startswith("shadow of M sent") and "not waiting" in line
    ledger = RouteLedger(private_paths.git_private_root(repo) / "validation" / "routes")
    (shadow,) = ledger.entries()
    assert (shadow.purpose, shadow.boundary) == ("shadow", EXACT)
    assert shadow.facts.candidate == candidate and sorted(shadow.keys) == ["docs", "unit"]
    fake_backend = fleet.fakes["gh-m"]
    assert [purpose for purpose, _ref in fake_backend.purposes] == ["shadow"]
    (run,) = fake_backend._runs.values()
    assert run.request.commit == candidate.merge and run.request.bead == BEAD
    # nothing ran locally and nothing was recorded for M's tree
    validation = private_paths.git_private_root(repo) / "validation"
    assert not (validation / "verdicts").exists() and not (validation / "runs").exists()
    # the epic's later dispatches are now in the suppression rule's scope (1b.3 step 3)
    assert selective_validation.finish_in_flight(entry, cfg, BEAD)


def test_the_shadow_dispatch_sends_nothing_with_routing_off(hive, monkeypatch):
    from beadhive import selective_validation

    entry, repo = hive
    cfg = _cfg(None)
    candidate = FinishCandidate(BEAD, _head(repo), PARENT, CONTAINER)
    line = selective_validation.dispatch_finish_shadow(
        entry, cfg, head_rev="HEAD", target_ref="main", candidate=candidate
    )
    assert line == "no shadow of M sent (validation routing is off)"


# ---- the re-verification at use (bh-g17egp, 1b.3 step 7) ---------------------------------------


class _Reuse:
    """A boundary read filter at ``finish-exact`` whose lookup answers ``hit`` (or raises)."""

    boundary = EXACT

    def __init__(self, hit) -> None:
        self.hit = hit
        self.looked: list[tuple] = []

    def lookup(self, key, cmd_hash, tree):
        self.looked.append((key, cmd_hash, tree))
        if isinstance(self.hit, Exception):
            raise self.hit
        return self.hit


def _reverify(entry, cfg, repo, outcomes, monkeypatch, reuse):
    from beadhive import selective_validation

    calls: list = []

    def fake_reuse(entry, cfg, phase, target_ref, candidate=None):
        calls.append((phase, target_ref, candidate))
        return reuse

    monkeypatch.setattr(selective_validation, "_attested_reuse", fake_reuse)
    candidate = FinishCandidate(BEAD, _head(repo), PARENT, CONTAINER)
    problems = selective_validation.reverify_finish(
        entry,
        cfg,
        head_rev="HEAD",
        tree=_sh(repo, "rev-parse", "HEAD^{tree}"),
        target_ref="main",
        candidate=candidate,
        outcomes=outcomes,
    )
    return problems, calls, candidate


def test_reverify_reads_a_local_key_back_and_reverifies_an_accepted_one(hive, monkeypatch):
    from beadhive import validation_ledger

    entry, repo = hive
    cfg = _cfg(None)
    validation_ledger.record(entry, "HEAD", "just attest-docs", 0, cfg=cfg)
    reuse = _Reuse(hit=object())
    problems, calls, candidate = _reverify(
        entry, cfg, repo, {"docs": 0, "unit": 0}, monkeypatch, reuse
    )
    assert problems == []
    assert calls == [("molecule", "main", candidate)]
    tree = _sh(repo, "rev-parse", "HEAD^{tree}")
    assert reuse.looked == [("unit", command_hash("just attest-unit"), tree)]  # docs: local


@pytest.mark.parametrize(
    ("reuse", "why"),
    [
        (_Reuse(hit=None), "does not re-verify now"),  # TTL passed, pin or digest removed
        (_Reuse(hit=RuntimeError("planted")), "failed closed"),
        (None, "no trust entry accepts finish-exact now"),
    ],
    ids=["ttl-or-removed-pin", "lookup-raises", "column-no-longer-accepted"],
)
def test_reverify_refuses_an_accepted_key_that_does_not_reverify_now(hive, monkeypatch, reuse, why):
    entry, repo = hive
    problems, _calls, _candidate = _reverify(
        entry, _cfg(None), repo, {"unit": 0}, monkeypatch, reuse
    )
    assert len(problems) == 1 and why in problems[0] and problems[0].startswith("unit:")


def test_reverify_refuses_a_run_with_no_green_key_and_a_red_local_verdict(hive, monkeypatch):
    from beadhive import validation_ledger

    entry, repo = hive
    cfg = _cfg(None)
    problems, _c, _m = _reverify(entry, cfg, repo, {"unit": None}, monkeypatch, _Reuse(None))
    assert problems == ["no key of the run on M ended green"]
    validation_ledger.record(entry, "HEAD", "just attest-docs", 1, cfg=cfg)
    problems, _c, _m = _reverify(entry, cfg, repo, {"docs": 0}, monkeypatch, _Reuse(None))
    assert problems == ["docs: its local verdict for M's tree is not green"]


# ---- the workflow's concurrency group (read only) ---------------------------------------------


@pytest.mark.reads_repo(paths=[".github/workflows/validate-dispatch.yml"])
def test_the_dispatch_workflow_concurrency_group_shape():
    """The finish-exact suppression rule depends on the per-bead group: pin its expression and
    ``cancel-in-progress``.  If the group changes, the client rule (1b.3 step 3) is revisited."""
    root = Path(__file__).resolve().parent.parent
    text = (root / ".github/workflows/validate-dispatch.yml").read_text(encoding="utf-8")
    block = re.search(r"^concurrency:\n((?:[ \t]+.*\n|[ \t]*\n)+)", text, re.MULTILINE)
    assert block is not None
    lines = [ln.strip() for ln in block.group(1).splitlines() if not ln.strip().startswith("#")]
    settings = dict(ln.split(": ", 1) for ln in lines if ": " in ln)
    assert (
        settings["group"]
        == "bh-validate-dispatch-${{ inputs.purpose }}-${{ inputs.backend }}-${{ inputs.bead }}"
    )
    assert settings["cancel-in-progress"] == "true"
