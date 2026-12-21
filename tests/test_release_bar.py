"""The release-exact shadow bar X1-X10, the RX doctor note and the runbook (bh-k03g64).

One outcome-table test per acceptance row.  Offline fixtures: release-exact trust reports
written as ``AttestedStore`` writes them (ledger and shadow facts included), accepted records
planted as it writes them, local verdicts planted.  No clock, no network, every digest a dummy.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest

from beadhive import config_validate as cv
from beadhive import doctor
from beadhive.bootstrap import validation_routing_report as report
from beadhive.modules.config import contracts as config_contracts
from beadhive.modules.work.application import release_bar as rbar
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
NOW = "2027-02-01T00:00:00+00:00"
START = dt.datetime(2026, 12, 14, 12, 0, tzinfo=dt.UTC)


def _oid(n: int) -> str:
    return f"{n:040x}"


def _checks(boundary="release-exact", **failing):
    names = [*sr._required(boundary), "mode", "accept-at", "accept-keys"]
    return tuple(TrustCheck(n, n not in failing, failing.get(n, "holds")) for n in names)


def _run(root: Path, n: int, *, keys=("stateful",), boundary="release-exact", lag=60.0, **failing):
    """One release-exact shadow run on commit ``_oid(1000 + n)``: one trust report per key."""
    commit, tree = _oid(1000 + n), _oid(2000 + n)
    done = START + dt.timedelta(hours=n)
    store = AttestedStore(root, clock=lambda: done + dt.timedelta(seconds=int(lag)))
    label = "release-" + commit[:12]
    for index, key in enumerate(keys):
        store.write_report(
            TrustReport(
                ENTRY,
                key,
                boundary,
                tree,
                CMD,
                "shadow",
                _checks(boundary, **failing),
                binding=Binding("o/r", n * 100 + index, 1, None, label, _oid(3), commit, tree),
                ledger=LedgerFacts(boundary, "shadow", label),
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
        now=NOW,
        release_accepts=sr.read_attested_release_exact(root),
        **kw,
    )


def _row(rep, ident):
    return next(r for r in rep.release_bar["rows"] if r["id"] == ident)


def _tree(n: int) -> str:
    return _oid(2000 + n)


def _bumps(*ns: int) -> dict:
    return {_oid(1000 + n): _oid(9000 + n) for n in ns}


@pytest.fixture
def root(tmp_path):
    return tmp_path / "validation"


# X1-X10: each row prints count, threshold, met / not met ------------------------------------


def test_every_row_x1_to_x10_prints_count_threshold_and_met(root):
    _run(root, 0)
    rep = _build(root)
    assert [r["id"] for r in rep.release_bar["rows"]] == list(rbar.BAR_IDS)
    lines: list[str] = []
    data = {"configured": False, "scopes": [], "problems": [], "notes": [], "shadow": [
        {"hive": "h", **rep.to_json()}
    ]}  # fmt: skip
    report.render(lines.append, data)
    text = "\n".join(lines)
    assert "release-exact shadow bar (X1-X10" in text
    for ident in rbar.BAR_IDS:
        row = _row(rep, ident)
        assert f"{ident} {row['name']}: {row['count']} (threshold {row['threshold']})" in text
    assert "not met" in text and "informational: ingest lag" in text


def test_x2_counts_distinct_completed_tips_and_needs_three_real_bumps(root):
    for n in range(10):
        _run(root, n)
    short = _row(_build(root, release_bumps=lambda: _bumps(0, 1)), "X2")
    assert (short["count"], short["real_bumps"], short["met"]) == (10, 2, False)
    full = _row(_build(root, release_bumps=lambda: _bumps(0, 1, 2)), "X2")
    assert (full["count"], full["met"]) == (10, True)


def test_x2_nine_runs_are_not_met(root):
    for n in range(9):
        _run(root, n)
    row = _row(_build(root, release_bumps=lambda: _bumps(0, 1, 2)), "X2")
    assert (row["count"], row["met"]) == (9, False)


def test_x2_a_contradicted_green_resets_and_an_incomplete_run_does_not(root):
    for n in range(4):
        _run(root, n)
    _run(root, 4, fence="the run was not fenced")  # unverified: no result either way
    for n in range(5, 7):
        _run(root, n)
    rep = _build(root, {_tree(2): "red"}, release_bumps=lambda: _bumps(0, 1, 2, 3))
    row = _row(rep, "X2")
    assert (
        row["count"] == 3
    )  # runs 3, 5 and 6 after the reset at 2; run 4 neither counts nor resets
    assert [r["commit"] for r in row["resets"]] == [_oid(1002)]
    assert [g["commit"] for g in row["no_completed_run"]] == [_oid(1004)]
    assert _row(rep, "X3")["met"] is False


def test_x2_a_carried_or_missing_local_verdict_is_pending_and_never_counts(root):
    _run(root, 0)
    rep = _build(root, default=None)
    row = _row(rep, "X2")
    assert row["count"] == 0 and len(row["no_completed_run"]) == 1
    assert {p.status for p in rep.pairs} == {"pending"}
    assert _row(rep, "X4")["keys"][0]["count"] == 0


def test_the_local_reader_never_reads_a_carried_verdict_at_a_release_tree():
    carried = {"lifecycle": "carried", "verdict": "green", "run_id": "r1"}
    local = report.LocalRuns(
        runs=lambda t, c: [carried], is_green=lambda r: True, infrastructure=frozenset()
    )
    # A carried record is not a completed run: the reader reports no executed verdict.
    assert report.local_verdict_reader(local)(_tree(0), CMD) is None


def test_x3_x4_x5_are_per_key(root):
    for n in range(12):
        _run(root, n, keys=("stateful", "docs"))
    verdicts = {_tree(0): "red", _tree(1): "red"}  # remote green over local red: both keys
    rep = _build(root, verdicts)
    x3 = _row(rep, "X3")
    assert {k["key"]: k["count"] for k in x3["keys"]} == {"docs": 2, "stateful": 2}
    assert x3["met"] is False and x3["threshold"] == "0"
    x4 = _row(rep, "X4")
    assert all(k["count"] == 10 and k["met"] is False for k in x4["keys"])  # 10 < 100 total
    assert x4["met"] is False
    x5 = _row(rep, "X5")
    assert all(k["count"] == 0 for k in x5["keys"])


def test_x4_meets_only_with_a_hundred_agreeing_pairs_ten_at_release_exact(root):
    for n in range(10):
        _run(root, n)
    pairs = [
        sr.ShadowPair("e", "stateful", _oid(5000 + i), CMD, "shadow", "submit", "green", "green",
                      "agree", None, "2026-12-01T00:00:00+00:00") for i in range(90)
    ]  # fmt: skip
    rep = _build(root)
    row = rbar.build_bar([*rep.pairs, *pairs], now=NOW)["rows"][3]
    assert row["met"] is True and row["keys"][0]["count"] == 100
    only_stage1 = rbar.build_bar(pairs + pairs[:10], now=NOW)["rows"][3]
    assert only_stage1["met"] is False  # 100 agreeing but none at release-exact


def test_x5_false_reds_one_in_ten_at_release_exact(root):
    for n in range(10):
        _run(root, n, keys=("a",))
    ok = _build(root, {_tree(0): "red"} | {_tree(n): "green" for n in range(1, 10)})
    # remote is green for every run (a clean report); a red needs a stored remote red.
    assert _row(ok, "X5")["keys"][0]["count"] == 0
    reds = [
        sr.ShadowPair("e", "a", _oid(7000 + i), CMD, "shadow", "release-exact", "red", "green",
                      "disagree", None, "2026-12-01T00:00:00+00:00") for i in range(2)
    ]  # fmt: skip
    agree = [
        sr.ShadowPair("e", "a", _oid(7100 + i), CMD, "shadow", "release-exact", "green", "green",
                      "agree", None, "2026-12-01T00:00:00+00:00") for i in range(8)
    ]  # fmt: skip
    one = rbar.build_bar([*agree, reds[0]], now=NOW)["rows"][4]
    assert one["keys"][0]["met"] is False  # 1 in 9 overall exceeds 5%
    many = rbar.build_bar([*agree] * 3 + [reds[0]], now=NOW)["rows"][4]
    assert many["keys"][0]["met"] is True  # 1 in 25: within both limits
    two = rbar.build_bar([*agree, *reds], now=NOW)["rows"][4]
    assert two["keys"][0]["met"] is False and two["met"] is False


def test_x6_counts_check_failures_and_identity_refusals_and_shows_the_lag(root):
    for n in range(9):
        _run(root, n, lag=30.0)
    clean = _row(_build(root), "X6")
    assert clean["met"] is True and clean["ingest_lag"] == {"p50_s": 30.0, "max_s": 30.0}
    _run(root, 9, **{"run-binding": "not the ledger's run"})
    refused = _row(_build(root), "X6")
    assert refused["identity_refusals"] == 1 and refused["met"] is False
    _run(root, 10, fence="not fenced")
    _run(root, 11, fence="not fenced")
    many = _row(_build(root), "X6")
    assert many["count"] == 3 and many["met"] is False


def test_x7_is_never_counted_here(root):
    _run(root, 0)
    row = _row(_build(root), "X7")
    assert (row["count"], row["met"]) == (0, False) and "cannot count it" in row["detail"]


def test_x1_reads_stage_1_and_is_not_moved_by_release_exact_pairs(root):
    _run(root, 0)
    rep = _build(root, {_tree(0): "red"}, stage1_first_accept="2026-12-10T00:00:00+00:00")
    row = _row(rep, "X1")
    assert row["met"] is True and "0 contradicted green(s) at stage 1" in row["detail"]
    young = _build(root, stage1_first_accept="2027-01-25T00:00:00+00:00")
    assert _row(young, "X1")["met"] is False
    none = _build(root)
    assert _row(none, "X1")["count"] == 0 and "no accepted record" in _row(none, "X1")["detail"]


def _accepted(root: Path, n: int, *, signed: dt.datetime, boundary="release-exact") -> None:
    commit, tree = _oid(1000 + n), _oid(2000 + n)
    folder = root / "attested" / tree / CMD
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"gh-actions-stateful-{n}.json").write_text(
        json.dumps(
            {
                "kind": "attested",
                "boundary": boundary,
                "binding": {"commit": commit},
                "signature": {"signed_at": signed.isoformat()},
            }
        )
    )


def test_x8_counts_real_releases_with_an_accepted_record_and_the_days(root):
    for n in range(5):
        _accepted(root, n, signed=START + dt.timedelta(days=n * 10))
    _accepted(root, 9, signed=START)  # not a real bump's R
    _accepted(root, 8, signed=START, boundary="submit")  # another column
    records = sr.read_attested_release_exact(root)
    assert len(records) == 6
    rep = _build(root, release_bumps=lambda: _bumps(0, 1, 2, 3, 4))
    row = _row(rep, "X8")
    assert (row["count"], row["met"]) == (5, True)
    short = _build(root, release_bumps=lambda: _bumps(0, 1, 2, 3))
    assert (_row(short, "X8")["count"], _row(short, "X8")["met"]) == (4, False)


def test_x8_five_releases_inside_thirty_days_is_not_met(root):
    for n in range(5):
        _accepted(root, n, signed=dt.datetime(2027, 1, 10, tzinfo=dt.UTC) + dt.timedelta(days=n))
    rep = _build(root, release_bumps=lambda: _bumps(0, 1, 2, 3, 4))
    assert (_row(rep, "X8")["count"], _row(rep, "X8")["met"]) == (5, False)


def test_x9_needs_an_agreeing_run_on_every_counted_b(root):
    for n in (0, 1):
        _accepted(root, n, signed=START)
    bumps = {_oid(1000): _oid(1010), _oid(1001): _oid(1011)}
    _run(root, 10)  # B of release 0: commit _oid(1010)
    rep = _build(root, release_bumps=lambda: bumps)
    row = _row(rep, "X9")
    assert (row["count"], row["met"]) == (1, False)  # release 1 has no B run yet
    _run(root, 11)
    both = _build(root, release_bumps=lambda: bumps)
    assert (_row(both, "X9")["count"], _row(both, "X9")["met"]) == (2, True)
    bad = _build(root, {_tree(11): "red"}, release_bumps=lambda: bumps)
    assert (
        _row(bad, "X9")["met"] is False
        and "1 with a contradicted green" in _row(bad, "X9")["detail"]
    )


def test_x10_is_s1b_s3_and_s4_per_key():
    agree = [
        sr.ShadowPair("e", "docs", _oid(i), CMD, "shadow", "finish-exact" if i < 20 else "submit",
                      "green", "green", "agree", None, "2026-12-01T00:00:00+00:00")
        for i in range(100)
    ]  # fmt: skip
    met = rbar.build_bar(agree, now=NOW)["rows"][9]
    assert met["met"] is True and met["keys"][0]["key"] == "docs"
    contradicted = sr.ShadowPair(
        "e", "docs", _oid(999), CMD, "shadow", "submit", "green", "red", "contradicted_green",
        None, "2026-12-01T00:00:00+00:00",
    )  # fmt: skip
    bad = [*agree, contradicted]
    assert rbar.build_bar(bad, now=NOW)["rows"][9]["met"] is False
    assert rbar.build_bar(agree[:99], now=NOW)["rows"][9]["met"] is False


# release-exact not configured: nothing changes --------------------------------------------


def test_without_release_exact_evidence_the_report_is_unchanged_and_git_is_never_read(root):
    store = AttestedStore(root, clock=lambda: START)
    tree = _oid(5)
    store.write_report(
        TrustReport(
            ENTRY, "docs", "submit", tree, CMD, "shadow", _checks("submit"),
            binding=Binding("o/r", 1, 1, None, "bh-x", _oid(3), _oid(4), tree),
        )
    )  # fmt: skip
    rep = _build(root, release_bumps=lambda: pytest.fail("git read without release evidence"))
    assert rep.release_bar is None and "release_bar" not in rep.to_json()
    assert set(rep.pairs[0].to_json()) == {
        "entry", "key", "tree", "cmd_hash", "mode", "boundary", "remote", "local", "status",
        "first_failed_check", "recorded_at",
    }  # fmt: skip
    lines: list[str] = []
    data = {"configured": False, "scopes": [], "problems": [], "notes": [], "shadow": [
        {"hive": "h", **rep.to_json()}
    ]}  # fmt: skip
    report.render(lines.append, data)
    assert not any("release-exact" in ln for ln in lines)


def test_release_exact_pairs_do_not_move_the_finish_exact_bar(root):
    from beadhive.modules.work.application import finish_exact

    assert finish_exact.FINISH_EXACT == "finish-exact"
    _run(root, 0)
    rep = _build(root, {_tree(0): "red"})
    assert rep.bar is None  # no finish-exact evidence: no S bar, though a pair contradicts
    assert rep.release_bar is not None


def test_an_empty_validation_root_has_no_report(tmp_path):
    local = report.LocalRuns(
        runs=lambda t, c: [], is_green=lambda r: True, infrastructure=frozenset()
    )
    assert report.shadow_for_root(tmp_path / "nothing", local) is None


def test_the_hive_report_builds_the_bar_from_accepted_records_alone(root):
    _accepted(root, 0, signed=START)
    local = report.LocalRuns(
        runs=lambda t, c: [],
        is_green=lambda r: True,
        infrastructure=frozenset(),
        release_bumps=lambda: _bumps(0),
    )
    rep = report.shadow_for_root(root, local, now=dt.datetime(2027, 2, 1, tzinfo=dt.UTC))
    assert rep is not None and rep.pairs == ()
    assert _row(rep, "X8")["count"] == 1


def test_real_bumps_are_the_first_parents_of_bump_commits(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    env = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repo), *env, *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "feat: a")
    release = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "bump: version 1.0.0 → 1.0.1")
    bump = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "fix: b")
    assert doctor._release_bumps(repo) == {release: bump}
    assert doctor._release_bumps(tmp_path / "missing") == {}


# the doctor note --------------------------------------------------------------------------


def _cfg(work: dict, *hives: dict) -> dict:
    return {
        "schema_version": config_contracts.SCHEMA_VERSION,
        "work": copy.deepcopy(work),
        "managed_repos": list(hives),
    }


def _trust(**fields) -> dict:
    return {"validation_trust": {"gh-actions": {"type": "gh-actions", **fields}}}


RX = {"mode": "shadow", "shadow_at": ["release-exact"]}


def _rx_notes(cfg) -> list[str]:
    return [n for n in cv.validation_routing_notes(cfg) if "release-exact" in n]


@pytest.mark.parametrize(
    ("hive_work", "why"),
    [
        ({"validation": "conservative"}, "work.validation is 'conservative'"),
        ({"validation": "loose"}, "work.validation is 'loose'"),
        ({"landing": "pr"}, "work.landing is 'pr'"),
        ({"integration": {"mode": "shared"}}, "work.integration.mode is shared"),
    ],
)
def test_release_exact_in_an_ineligible_hive_is_flagged_inert(hive_work, why):
    cfg = _cfg(_trust(**RX), {"repo": "h", "prefix": "hh", "work": hive_work})
    (note,) = _rx_notes(cfg)
    assert "managed_repos[0] (hh)" in note and why in note
    assert "work.validation_trust.gh-actions lists release-exact and is inert here" in note
    assert "passes no candidate" in note
    assert cv.validation_routing_problems(cfg) == []  # inert, never refused


def test_accept_at_release_exact_is_flagged_too_and_needs_no_routing():
    cfg = _cfg(
        {
            "validation": "conservative",
            **_trust(mode="accept", accept_at=["submit", "release-exact"]),
        }
    )
    (note,) = _rx_notes(cfg)
    assert note.startswith("`work`: work.validation_trust.gh-actions lists release-exact")


def test_a_routed_entry_without_a_release_exact_cell_is_flagged_inert():
    routing = {
        "validation_routing": {
            "enabled": True,
            "backends": [{"name": "gh-actions", "type": "gh-actions", "repository": "o/r"}],
        }
    }
    cfg = _cfg({**_trust(**RX), **routing}, {"repo": "h", "prefix": "hh"})
    notes = _rx_notes(cfg)
    assert notes and all("only gh-actions with main-with-input has a release-exact cell" in n
                         for n in notes)  # fmt: skip


def test_an_eligible_hive_and_a_config_without_release_exact_have_no_note():
    assert _rx_notes(_cfg(_trust(**RX), {"repo": "h", "prefix": "hh"})) == []
    assert cv.validation_routing_notes(_cfg(_trust(mode="shadow"))) == []
    assert cv.validation_routing_notes(_cfg({})) == []
    assert report.routing_report(_cfg({}), {})["configured"] is False


def test_a_finish_exact_only_config_gets_the_same_notes_as_before():
    cfg = _cfg(
        _trust(mode="shadow", shadow_at=["finish-exact"]),
        {"repo": "h", "prefix": "hh", "work": {"validation": "loose"}},
    )
    assert _rx_notes(cfg) == []
    assert len(cv.validation_routing_notes(cfg)) == 1


# the runbook ------------------------------------------------------------------------------


@pytest.mark.reads_repo(
    paths=["docs/runbooks/release-exact.md", "docs/RELEASE-BUMP.md", "docs/VALIDATION-ROUTING.md"]
)
def test_the_runbook_covers_shadow_accept_and_rollback_with_the_real_verb_names():
    repo = Path(__file__).resolve().parents[1]
    runbook = (repo / "docs/runbooks/release-exact.md").read_text()
    for heading in (
        "## Add `release-exact` to `shadow_at`",
        "## Move `release-exact` to `accept_at`",
        "## Roll back",
    ):
        assert heading in runbook
    assert "just remote-attest" in runbook and "scripts/release_attest_remote.py" in runbook
    assert "--no-local" in runbook and "(operator only, per key)" in runbook
    assert "X1-X10" in runbook and "bh doctor" in runbook
    assert "bh release attest --remote" in runbook  # named only to say it does not exist
    assert "runbooks/release-exact.md" in (repo / "docs/RELEASE-BUMP.md").read_text()
    assert "runbooks/release-exact.md" in (repo / "docs/VALIDATION-ROUTING.md").read_text()
