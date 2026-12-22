"""The finish-exact shadow bar S1-S8, the F5 doctor note and the runbooks (bh-grww7e).

One outcome-table test per acceptance row.  Offline fixtures: finish-exact trust reports written
as ``AttestedStore`` writes them (ledger and shadow facts included), S5 records written as
``finish_exact.record_reproduction`` writes them, local verdicts planted.  Every digest is a dummy.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path

import pytest

from beadhive import config_validate as cv
from beadhive.bootstrap import validation_routing_report as report
from beadhive.modules.config import contracts as config_contracts
from beadhive.modules.work.application import finish_exact
from beadhive.modules.work.application import shadow_bar as bar
from beadhive.modules.work.application import shadow_report as sr
from beadhive.modules.work.application.attested_store import AttestedStore
from beadhive.modules.work.application.trust_policy import (
    Binding,
    ShadowFacts,
    TrustCheck,
    TrustReport,
)
from beadhive.modules.work.contracts.trust_seam import BackendEntry, LedgerFacts

CMD = "0123456789abcdef"
ENTRY = BackendEntry(name="gh-actions", type="gh-actions", dispatch_shape="main-with-input")
NOW = "2026-12-20T00:00:00+00:00"
START = dt.datetime(2026, 12, 14, 12, 0, tzinfo=dt.UTC)


def _oid(n: int) -> str:
    return f"{n:040x}"


def _checks(boundary="finish-exact", drop=(), **failing):
    names = [n for n in sr._required(boundary) if n not in drop]
    names = [*names, "mode", "accept-at", "accept-keys"]
    return tuple(TrustCheck(n, n not in failing, failing.get(n, "holds")) for n in names)


def _finish(
    root: Path,
    n: int,
    *,
    keys=("stateful",),
    drop=(),
    local=True,
    moved=False,
    equal=True,
    candidate=True,
    minutes=9,
    lag=120.0,
    **failing,
):
    """One shadow finish: its S5 record and (when ``local`` is not None) its trust reports."""
    merge, tree = _oid(1000 + n), _oid(2000 + n)
    built = START + dt.timedelta(hours=n)
    if candidate is not None:
        record = {
            "kind": "finish-exact-reproduction",
            "schema": 1,
            "epic": f"bh-e{n}",
            "merge": merge,
            "parent": _oid(1),
            "container": _oid(2),
            "tree": tree,
            "landed_commit": merge,
            "landed_tree": tree if equal else _oid(9),
            "base_moved": moved,
            "equal": equal,
            "candidate_at": built.isoformat(),
            "recorded_at": (built + dt.timedelta(minutes=1)).isoformat(),
        }
        folder = root / "finish-exact"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"bh-e{n}-{merge[:12]}.json").write_text(json.dumps(record))
    if not local:
        return
    store = AttestedStore(
        root, clock=lambda: built + dt.timedelta(minutes=minutes, seconds=int(lag))
    )
    done = built + dt.timedelta(minutes=minutes)
    for key in keys:
        store.write_report(
            TrustReport(
                ENTRY,
                key,
                "finish-exact",
                tree,
                CMD,
                "shadow",
                _checks(drop=drop, **failing),
                binding=Binding(
                    "o/r", n * 100 + keys.index(key), 1, None, f"bh-e{n}", _oid(3), _oid(4), tree
                ),
                ledger=LedgerFacts("finish-exact", "shadow", f"bh-e{n}", merge, _oid(1), _oid(2)),
                shadow=ShadowFacts("shadow", done, "created_at", lag),
            )
        )


def _build(root: Path, verdicts: dict | None = None, default="green", **kw):
    reports, skipped = sr.read_trust_reports(root)
    verdicts = verdicts or {}
    return sr.build_report(
        reports,
        sr.read_remote_reds(root),
        lambda tree, cmd: verdicts.get(tree, default),
        skipped=skipped,
        finishes=sr.read_finish_records(root),
        now=NOW,
        **kw,
    )


def _row(rep, ident):
    return next(r for r in rep.bar["rows"] if r["id"] == ident)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "validation"


# S1-S8 table: each row prints count, threshold, met / not met ------------------------------


def test_every_row_s1_to_s8_prints_count_threshold_and_met(root):
    for n in range(3):
        _finish(root, n)
    rep = _build(root)
    assert [r["id"] for r in rep.bar["rows"]] == list(bar.BAR_IDS)
    lines = []
    report._render_bar(lines.append, rep.bar)
    for ident in bar.BAR_IDS:
        (line,) = [ln for ln in lines if ln.startswith(f"      {ident} ") and "threshold" in ln]
        assert line.rstrip().endswith(("met", "not met"))
    s2 = next(ln for ln in lines if ln.strip().startswith("S2 "))
    assert "3 (threshold >= 20): not met" in s2
    s5 = next(ln for ln in lines if ln.strip().startswith("S5 "))
    assert "3 (threshold 20 of 20, no mismatch): not met" in s5


def test_s3_s4_and_s6_print_per_key(root):
    for n in range(2):
        _finish(root, n, keys=("stateful", "root-composition"))
    lines = []
    report._render_bar(lines.append, _build(root).bar)
    for ident in ("S3", "S4", "S6"):
        for key in ("stateful", "root-composition"):
            assert any(ln.strip().startswith(f"{ident} {key}:") for ln in lines)


def test_a_bar_that_is_met_says_met_at_each_threshold(root):
    for n in range(20):
        _finish(root, n, keys=("stateful",))
    rep = _build(root, stage1_first_accept="2026-12-01T00:00:00+00:00")
    assert _row(rep, "S1")["met"] is True and _row(rep, "S1")["count"] == 19
    assert _row(rep, "S2")["met"] is True and _row(rep, "S2")["count"] == 20
    assert _row(rep, "S3")["met"] is True and _row(rep, "S5")["met"] is True
    s4 = _row(rep, "S4")["keys"][0]
    assert (s4["count"], s4["finish_exact"], s4["met"]) == (20, 20, False)  # 100 total needed
    assert _row(rep, "S6")["met"] is True and _row(rep, "S7")["met"] is True
    assert _row(rep, "S8")["met"] is False  # not machine readable: never silently met


def test_s7_ttl_is_at_completion_and_the_ingest_lag_is_shown_beside_it_not_counted(root):
    for n in range(3):
        _finish(root, n, lag=90000.0)  # a day of lag
    s7 = _row(_build(root), "S7")
    assert s7["count"] == 0 and s7["met"] is True
    assert s7["ingest_lag"] == {"p50_s": 90000.0, "max_s": 90000.0}
    assert "ingest lag p50 90000s" in s7["detail"]


def test_s7_counts_a_check_failure_and_an_identity_refusal(root):
    for n in range(9):
        _finish(root, n)
    _finish(root, 9, **{"run-binding": "the run is not the ledger's"})
    s7 = _row(_build(root), "S7")
    assert (s7["count"], s7["identity_refusals"], s7["met"]) == (1, 1, False)


def test_informational_wall_percentiles_and_stale_share(root):
    for n, minutes in enumerate((8, 9, 10, 11)):
        _finish(root, n, minutes=minutes, moved=(n == 3), keys=("k",))
    info = _build(root).bar["informational"]
    assert (info["wall_p50_s"], info["wall_p90_s"], info["wall_samples"]) == (540.0, 660.0, 4)
    assert info["stale_finishes"] == 1 and info["stale_share"] == 0.25


# a contradicted green resets the S2 count and shows per key --------------------------------


def test_a_contradicted_green_resets_s2_and_is_listed_per_key(root):
    for n in range(5):
        _finish(root, n, keys=("stateful", "unit"))
    bad = _oid(2000 + 2)  # the third finish
    rep = _build(root, {bad: "red"})
    # finishes 0, 1 counted, 2 resets (both keys contradicted), 3 and 4 count again
    s2 = _row(rep, "S2")
    assert s2["count"] == 2
    assert sorted(r["key"] for r in s2["resets"]) == ["stateful", "unit"]
    assert {r["epic"] for r in s2["resets"]} == {"bh-e2"}
    s3 = {k["key"]: k for k in _row(rep, "S3")["keys"]}
    assert s3["stateful"]["count"] == 1 and s3["stateful"]["met"] is False
    assert _row(rep, "S3")["met"] is False
    lines = []
    report._render_bar(lines.append, rep.bar)
    assert any("reset by contradicted green: stateful (epic bh-e2" in ln for ln in lines)
    assert any("reset by contradicted green: unit" in ln for ln in lines)


def test_a_contradicted_green_at_stage_1_stops_s1_and_s3_but_not_s2(root):
    _finish(root, 0)
    store = AttestedStore(root, clock=lambda: START)
    tree = _oid(77)
    store.write_report(
        TrustReport(
            ENTRY,
            "unit",
            "submit",
            tree,
            CMD,
            "shadow",
            _checks("submit"),
            binding=Binding("o/r", 7, 1, None, "bh-s", _oid(3), _oid(4), tree),
        )
    )
    rep = _build(root, {tree: "red"}, stage1_first_accept="2026-11-01T00:00:00+00:00")
    assert _row(rep, "S1")["met"] is False and "1 contradicted" in _row(rep, "S1")["detail"]
    assert _row(rep, "S3")["count"] == 1
    assert _row(rep, "S2")["count"] == 1


def test_a_submit_and_a_finish_exact_report_on_one_tree_both_survive(root):
    _finish(root, 0)
    tree = _oid(2000)  # the finish-exact tree of finish 0
    store = AttestedStore(root, clock=lambda: START + dt.timedelta(days=30))
    store.write_report(
        TrustReport(
            ENTRY,
            "stateful",
            "submit",
            tree,
            CMD,
            "shadow",
            _checks("submit"),
            binding=Binding("o/r", 9, 1, None, "bh-s", _oid(3), _oid(4), tree),
        )
    )
    # the submit report is the NEWER one on the same tree as the finish-exact report
    rep = _build(root, {tree: "red"}, stage1_first_accept="2026-11-01T00:00:00+00:00")
    assert sorted(p.boundary for p in rep.pairs) == ["finish-exact", "submit"]
    assert _row(rep, "S1")["met"] is False and "1 contradicted" in _row(rep, "S1")["detail"]
    s3 = _row(rep, "S3")
    assert s3["count"] == 2


# carried local verdicts are excluded from pairs --------------------------------------------


def test_a_finish_exact_pair_with_no_executed_local_verdict_is_pending_not_agreement(root):
    for n in range(2):
        _finish(root, n)
    rep = _build(root, default=None)  # a carried verdict is never read: no executed run
    assert {p.status for p in rep.pairs} == {"pending"}
    s4 = _row(rep, "S4")["keys"][0]
    assert s4["count"] == 0 and s4["finish_exact"] == 0
    assert _row(rep, "S2")["count"] == 2  # a completed remote run still completes the finish


def test_the_local_reader_never_reads_a_carried_verdict_at_a_finish_exact_tree(tmp_path):
    carried = tmp_path / "carried" / _oid(2000)
    carried.mkdir(parents=True)
    (carried / f"{CMD}.json").write_text(json.dumps({"verdict": "green"}))
    local = report.LocalRuns(
        runs=lambda t, c: [], is_green=lambda r: True, infrastructure=frozenset()
    )
    assert report.local_verdict_reader(local)(_oid(2000), CMD) is None


# stale finish with no executed pair: listed separately, not agreement ----------------------


def test_a_stale_finish_without_an_executed_pair_is_listed_separately(root):
    _finish(root, 0)
    _finish(root, 1, moved=True)
    rep = _build(root, {_oid(2001): None})
    info = rep.bar["informational"]
    assert info["stale_without_executed_pair"] == [{"epic": "bh-e1", "merge": _oid(1001)}]
    agree = [p for p in rep.pairs if p.status == "agree"]
    assert [p.epic for p in agree] == ["bh-e0"]
    lines = []
    report._render_bar(lines.append, rep.bar)
    assert any(
        "stale finish with no executed pair (not agreement): epic bh-e1" in ln for ln in lines
    )


def test_a_stale_finish_with_an_executed_pair_is_not_listed(root):
    _finish(root, 0, moved=True)
    assert _build(root).bar["informational"]["stale_without_executed_pair"] == []


# a suppressed or cancelled shadow: "no completed run", neither counts nor resets ------------


def test_a_finish_with_no_ingested_report_is_no_completed_run_and_does_not_reset(root):
    _finish(root, 0)
    _finish(root, 1, local=False)  # suppressed or cancelled: an S5 record, no report
    _finish(root, 2)
    s2 = _row(_build(root), "S2")
    assert s2["count"] == 2
    assert s2["no_completed_run"] == [{"epic": "bh-e1", "merge": _oid(1001)}]
    lines = []
    report._render_bar(lines.append, _build(root).bar)
    assert any(
        "no completed run: epic bh-e1" in ln and "neither counts nor resets" in ln for ln in lines
    )


def test_unverified_finishes_are_not_completed_runs_and_never_reach_s2(root):
    for n in range(25):
        _finish(root, n, drop=("candidate",))
    s2 = _row(_build(root), "S2")
    assert s2["count"] == 0 and s2["met"] is False
    assert len(s2["unverified"]) == 25 and s2["resets"] == []
    lines = []
    report._render_bar(lines.append, _build(root).bar)
    assert any("unverified pair: epic bh-e0" in ln for ln in lines)


def test_unverified_finishes_neither_count_nor_reset(root):
    _finish(root, 0)
    _finish(root, 1, drop=("finish-landing",))
    _finish(root, 2)
    s2 = _row(_build(root), "S2")
    assert s2["count"] == 2
    assert [u["epic"] for u in s2["unverified"]] == ["bh-e1"]


def test_s4_prints_n_of_m_keys_not_met_when_one_key_meets(root):
    for n in range(100):
        _finish(root, n, keys=("stateful",))
    _finish(root, 100, keys=("unit",))
    lines = []
    report._render_bar(lines.append, _build(root).bar)
    s4 = [ln for ln in lines if ln.strip().startswith("S4 agreeing")]
    assert s4 and "1 of 2 keys meet" in s4[0] and ": met" not in s4[0]


# gap (a): a finish-exact report missing candidate or finish-landing is never clean ----------


@pytest.mark.parametrize("missing", ["candidate", "finish-landing"])
def test_a_report_missing_a_finish_exact_check_is_never_counted_clean(root, missing):
    _finish(root, 0, drop=(missing,))
    rep = _build(root)
    (pair,) = rep.pairs
    assert pair.remote == "unverified" and pair.status == "unverified"
    assert pair.first_failed == f"{missing} (missing)"
    assert _row(rep, "S7")["count"] == 1


def test_a_failed_finish_exact_check_is_not_clean_either(root):
    _finish(root, 0)
    _finish(root, 1, **{"finish-landing": "work.validation is conservative"})
    by_epic = {p.epic: p for p in _build(root).pairs}
    assert by_epic["bh-e0"].status == "agree"
    assert (
        by_epic["bh-e1"].status == "unverified"
        and by_epic["bh-e1"].first_failed == "finish-landing"
    )


# S5 ----------------------------------------------------------------------------------------


def test_s5_a_mismatch_stops_the_bar_and_a_moved_main_is_not_counted(root):
    for n in range(20):
        _finish(root, n)
    assert _row(_build(root), "S5")["met"] is True
    _finish(root, 20, equal=False)
    _finish(root, 21, moved=True)
    s5 = _row(_build(root), "S5")
    assert s5["met"] is False and "1 mismatch(es) of 21 unmoved" in s5["detail"]
    assert "1 finish(es) with main moved are not counted" in s5["detail"]


# S6 ----------------------------------------------------------------------------------------


def test_s6_false_reds_per_key(root):
    for n in range(20):
        _finish(root, n, keys=("a", "b"))
    # key a: one red remote against green local = 1 in 20 (met); key b: two = 2 in 20 (not met)
    red = {(_oid(2000), "a"), (_oid(2000), "b"), (_oid(2001), "b")}
    reports, _ = sr.read_trust_reports(root)
    store_reds = set()
    for r in reports:  # make those reports not clean so the shard red (of their run) decides them
        if (r["tree"], r["key"]) in red:
            r["checks"] = [{**c, "ok": False} if c["name"] == "green" else c for c in r["checks"]]
            store_reds.add((r["tree"], r["key"], "gh-actions", r["binding"]["run_url"]))
    rep = sr.build_report(reports, store_reds, lambda t, c: "green", finishes=[], now=NOW)
    keys = {k["key"]: k for k in _row(rep, "S6")["keys"]}
    assert (keys["a"]["count"], keys["a"]["met"]) == (1, True)
    assert (keys["b"]["count"], keys["b"]["met"]) == (2, False)
    assert _row(rep, "S6")["met"] is False


# nothing configured: report and doctor output unchanged ------------------------------------


def test_without_finish_exact_evidence_the_report_has_no_bar_and_prints_as_before(root):
    store = AttestedStore(root, clock=lambda: START)
    tree = _oid(5)
    store.write_report(
        TrustReport(
            ENTRY,
            "docs",
            "submit",
            tree,
            CMD,
            "shadow",
            _checks("submit"),
            binding=Binding("o/r", 1, 1, None, "bh-x", _oid(3), _oid(4), tree),
        )
    )
    rep = _build(root)
    assert rep.bar is None and "bar" not in rep.to_json()
    assert set(rep.pairs[0].to_json()) == {
        "entry", "key", "tree", "cmd_hash", "mode", "boundary", "remote", "local", "status",
        "first_failed_check", "recorded_at",
    }  # fmt: skip
    lines: list[str] = []
    report.render(lines.append, {"configured": False, "shadow": []})
    assert lines == []
    data = {"configured": False, "scopes": [], "problems": [], "notes": [], "shadow": [
        {"hive": "h", **rep.to_json()}
    ]}  # fmt: skip
    report.render(lines.append, data)
    assert not any("finish-exact shadow bar" in ln for ln in lines)


def test_an_empty_validation_root_has_no_report(tmp_path):
    local = report.LocalRuns(
        runs=lambda t, c: [], is_green=lambda r: True, infrastructure=frozenset()
    )
    assert report.shadow_for_root(tmp_path / "nothing", local) is None
    assert sr.read_finish_records(tmp_path / "nothing") == []


def test_the_hive_report_builds_the_bar_from_s5_records_alone(root):
    _finish(root, 0, local=False)
    local = report.LocalRuns(
        runs=lambda t, c: [], is_green=lambda r: True, infrastructure=frozenset()
    )
    rep = report.shadow_for_root(root, local, now=START)
    assert rep is not None and rep.pairs == ()
    assert _row(rep, "S2")["no_completed_run"][0]["epic"] == "bh-e0"


# F5: the doctor flags finish-exact as inert --------------------------------------------------


def _cfg(work: dict, *hives: dict) -> dict:
    return {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": copy.deepcopy(work),
        "managed_repos": list(hives),
    }


def _trust(**fields) -> dict:
    return {"validation_trust": {"gh-actions": {"type": "gh-actions", **fields}}}


FE = {"mode": "shadow", "shadow_at": ["finish-exact"]}


def _fe_notes(cfg) -> list[str]:
    return [n for n in cv.validation_routing_notes(cfg) if "finish-exact" in n]


@pytest.mark.parametrize(
    ("hive_work", "why"),
    [
        ({"validation": "conservative"}, "work.validation is 'conservative'"),
        ({"validation": "loose"}, "work.validation is 'loose'"),
        ({"landing": "pr"}, "work.landing is 'pr'"),
        ({"integration": {"mode": "shared"}}, "work.integration.mode is shared"),
    ],
)
def test_finish_exact_in_an_ineligible_hive_is_flagged_inert(hive_work, why):
    cfg = _cfg(_trust(**FE), {"repo": "h", "prefix": "hh", "work": hive_work})
    (note,) = _fe_notes(cfg)
    assert "managed_repos[0] (hh)" in note and why in note
    assert "work.validation_trust.gh-actions lists finish-exact and is inert here" in note
    assert cv.validation_routing_problems(cfg) == []  # inert, never refused


def test_accept_at_finish_exact_is_flagged_too_and_the_note_needs_no_routing():
    cfg = _cfg(
        {
            "validation": "conservative",
            **_trust(mode="accept", accept_at=["submit", "finish-exact"]),
        }
    )
    (note,) = _fe_notes(cfg)
    assert note.startswith("`work`: work.validation_trust.gh-actions lists finish-exact")


def test_an_eligible_hive_and_a_config_without_finish_exact_have_no_note():
    assert _fe_notes(_cfg(_trust(**FE), {"repo": "h", "prefix": "hh"})) == []
    assert cv.validation_routing_notes(_cfg(_trust(mode="shadow"))) == []
    assert cv.validation_routing_notes(_cfg({})) == []
    assert report.routing_report(_cfg({}), {})["configured"] is False


# rollback ----------------------------------------------------------------------------------


def test_removing_the_column_from_both_lists_restores_todays_finish():
    both = {"work": _trust(mode="accept", accept_at=["submit", "finish-exact"], shadow_at=[])}
    assert finish_exact.configured_variant(both) == "accept"
    shadow = {"work": _trust(mode="shadow", shadow_at=["finish-exact"])}
    assert finish_exact.configured_variant(shadow) == "shadow"
    rolled = {"work": _trust(mode="accept", accept_at=["submit"], shadow_at=[])}
    assert finish_exact.configured_variant(rolled) is None
    assert finish_exact.configured_variant({"work": _trust(mode="shadow")}) is None


# the runbooks and the reference doc -------------------------------------------------------


@pytest.mark.reads_repo(
    paths=[
        "docs/VALIDATION-ROUTING.md",
        "docs/runbooks/gh1-validate-dispatch.md",
        "docs/runbooks/finish-exact.md",
    ]
)
def test_the_runbooks_cover_shadow_accept_and_rollback():
    repo = Path(__file__).resolve().parents[1]
    runbook = (repo / "docs/runbooks/finish-exact.md").read_text()
    for heading in (
        "## Add `finish-exact` to `shadow_at`",
        "## Move `finish-exact` to `accept_at`",
        "## Roll back",
    ):
        assert heading in runbook
    assert "(operator only, per key)" in runbook and "never perform step 3" in runbook
    assert "refs/bh/finish-exact" in runbook
    reference = (repo / "docs/VALIDATION-ROUTING.md").read_text()
    assert "S1-S8" in reference and "runbooks/finish-exact.md" in reference
    dispatch = (repo / "docs/runbooks/gh1-validate-dispatch.md").read_text()
    assert "finish-exact" in dispatch and "(finish-exact.md)" in dispatch
