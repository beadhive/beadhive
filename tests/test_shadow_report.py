"""The shadow agreement report (bh-dc5ova): agree / disagree / contradicted green / pending.

Offline fixtures: trust reports and shard records written exactly as ``AttestedStore`` and
``ingest_advisory`` write them, local verdicts from planted run manifests.  Every digest is a
dummy.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beadhive import doctor, validation_records
from beadhive.bootstrap.validation_routing_report import local_verdict_reader, shadow_for_root
from beadhive.modules.work.application import shadow_report as sr
from beadhive.modules.work.application.attested_store import AttestedStore
from beadhive.modules.work.application.trust_policy import (
    RETURN_TIME_CHECKS,
    Binding,
    TrustCheck,
    TrustReport,
)
from beadhive.modules.work.contracts.trust_seam import BackendEntry

TREE = "a" * 40
TREE_2 = "b" * 40
CMD = "0123456789abcdef"
ENTRY = BackendEntry(name="gh-actions", type="gh-actions", dispatch_shape="main-with-input")


def _checks(**failing: str) -> tuple[TrustCheck, ...]:
    """Every return-time check, ok unless named in ``failing`` (name -> detail)."""
    return tuple(
        TrustCheck(name, name not in failing, failing.get(name, "holds"))
        for name in RETURN_TIME_CHECKS
    )


def _write(store: AttestedStore, *, tree=TREE, key="docs", run=1, cmd=CMD, **failing):
    binding = Binding("o/r", run, 1, None, "bh-x", "c" * 40, "d" * 40, tree)
    checks = _checks(**failing)
    store.write_report(
        TrustReport(ENTRY, key, "submit", tree, cmd, "shadow", checks, binding=binding)
    )


def _advisory(root: Path, *, tree=TREE, key="docs", outcome="fail", name="gh-actions", run=1):
    folder = root / "advisory" / tree
    folder.mkdir(parents=True, exist_ok=True)
    record = {
        "kind": "advisory",
        "tree": tree,
        "key": key,
        "outcome": outcome,
        "backend_name": name,
        "shard": {"index": 1, "count": 1},
        "run_url": f"https://github.com/o/r/actions/runs/{run}",
    }
    (folder / f"{key}.shard-1-of-1.json").write_text(json.dumps(record))


def _report(root: Path, local: dict) -> sr.ShadowReport:
    reports, skipped = sr.read_trust_reports(root)
    return sr.build_report(
        reports,
        sr.read_remote_reds(root),
        lambda tree, cmd: local.get((tree, cmd)),
        skipped=skipped,
    )


@pytest.fixture
def root(tmp_path):
    return tmp_path / "validation"


@pytest.fixture
def store(root):
    return AttestedStore(root)


# a clean report is a verified green; the three policy checks are not held against it ----------


def test_a_report_failing_only_the_policy_checks_is_a_verified_green_that_agrees(root, store):
    _write(store, **{"mode": "the trust mode is shadow", "accept-at": "no", "accept-keys": "no"})
    report = _report(root, {(TREE, CMD): "green"})
    (pair,) = report.pairs
    assert (pair.remote, pair.local, pair.status) == ("green", "green", "agree")
    (tally,) = report.keys
    assert tally.agree == 1 and tally.contradicted_green == 0


def test_a_remote_green_where_the_executed_local_run_is_red_is_a_contradicted_green(root, store):
    _write(store)
    report = _report(root, {(TREE, CMD): "red"})
    (pair,) = report.contradicted
    assert (pair.entry, pair.key, pair.status) == ("gh-actions", "docs", "contradicted_green")
    assert report.to_json()["contradicted_green"][0]["tree"] == TREE


def test_a_remote_red_is_judged_by_the_recorded_shard_outcome_not_by_the_checks(root, store):
    _write(store, signed="the run is not signed", green="cannot be evaluated: no valid attestation")
    _advisory(root, outcome="fail")
    assert _report(root, {(TREE, CMD): "red"}).pairs[0].status == "agree"
    assert _report(root, {(TREE, CMD): "green"}).pairs[0].status == "disagree"
    assert _report(root, {}).pairs[0].status == "pending"


def test_a_failed_check_without_a_red_shard_is_unverified_and_counts_for_nothing(root, store):
    _write(store, fence="the run was unfenced")
    _advisory(root, outcome="pass")
    report = _report(root, {(TREE, CMD): "red"})
    (pair,) = report.pairs
    assert (pair.remote, pair.local, pair.status) == ("unverified", None, "unverified")
    assert pair.first_failed == "fence"
    assert report.keys[0].counts == {"unverified": 1}
    assert report.keys[0].unverified_by == {"fence": 1}
    assert report.to_json()["keys"][0]["unverified_by"] == {"fence": 1}


def test_a_red_shard_recorded_by_another_entry_or_tree_is_not_this_reports_red(root, store):
    _write(store, signed="no")
    _advisory(root, outcome="fail", name="other")
    _advisory(root, outcome="fail", tree=TREE_2)
    assert _report(root, {(TREE, CMD): "red"}).pairs[0].status == "unverified"


def test_no_executed_local_verdict_leaves_a_green_pending(root, store):
    _write(store)
    report = _report(root, {})
    assert report.pairs[0].status == "pending" and report.keys[0].counts == {"pending": 1}


def test_the_newest_report_per_entry_tree_command_and_key_is_the_only_pair(root, store):
    ticks = iter(range(100))
    store.clock = lambda: __import__("datetime").datetime(
        2026, 12, 14, 0, 0, next(ticks), tzinfo=__import__("datetime").UTC
    )
    _write(store, run=1, fence="unfenced")
    _write(store, run=2)  # newer, clean
    report = _report(root, {(TREE, CMD): "green"})
    assert len(report.pairs) == 1 and report.pairs[0].status == "agree"


def test_tallies_are_per_entry_and_key_and_every_status_is_counted(root, store):
    _write(store, key="docs", tree=TREE)
    _write(store, key="docs", tree=TREE_2)
    _write(store, key="unit", tree=TREE, cmd="fedcba9876543210")
    local = {(TREE, CMD): "green", (TREE_2, CMD): "red", (TREE, "fedcba9876543210"): "green"}
    report = _report(root, local)
    by_key = {(t.entry, t.key): t.counts for t in report.keys}
    assert by_key[("gh-actions", "docs")] == {"agree": 1, "contradicted_green": 1}
    assert by_key[("gh-actions", "unit")] == {"agree": 1}
    assert [row["agree"] for row in report.to_json()["keys"]] == [1, 1]


def test_a_misplaced_or_unreadable_report_is_skipped_and_counted_never_paired(root, store):
    _write(store)
    folder = root / "trust-reports" / TREE / CMD
    (folder / "junk.json").write_text("{not json")
    moved = root / "trust-reports" / TREE_2 / CMD
    moved.mkdir(parents=True)
    (moved / "gh-actions-1.json").write_text(next(folder.glob("gh-actions-*.json")).read_text())
    report = _report(root, {(TREE, CMD): "green"})
    assert len(report.pairs) == 1 and report.skipped == 2


def test_an_empty_store_reports_nothing(root):
    assert sr.read_trust_reports(root) == ([], 0)
    assert sr.read_remote_reds(root) == set()


# the local side: executed runs only --------------------------------------------------------


def _shadow(hive: Path):
    return shadow_for_root(validation_records._validation_root(hive), doctor._local_runs(hive))


def _manifest(hive: Path, run_id: str, *, verdict="green", exit_code=0, **fields) -> None:
    root = hive / ".git" / "bh" / "validation" / "runs" / run_id
    root.mkdir(parents=True)
    manifest = {
        "schema": 1,
        "run_id": run_id,
        "tree": TREE,
        "command_hash": CMD,
        "lifecycle": "completed",
        "verdict": verdict,
        "exit_code": exit_code,
        "signal": None,
        "reason": None,
        "started_at": "2026-12-14T00:00:00+00:00",
        "finished_at": f"2026-12-14T00:00:{run_id[-2:]}+00:00",
        **fields,
    }
    (root / "manifest.json").write_text(json.dumps(manifest))


@pytest.fixture
def hive(tmp_path, monkeypatch):
    path = tmp_path / "hive"
    (path / ".git").mkdir(parents=True)
    from beadhive import private_paths

    monkeypatch.setattr(private_paths, "git_private_root", lambda hive: Path(hive) / ".git" / "bh")
    return path


def test_local_verdict_is_the_newest_executed_completed_run(hive):
    read = local_verdict_reader(doctor._local_runs(hive))
    assert read(TREE, CMD) is None
    _manifest(hive, "run-01", verdict="red", exit_code=1)
    assert read(TREE, CMD) == "red"
    _manifest(hive, "run-02")
    assert read(TREE, CMD) == "green"


@pytest.mark.parametrize(
    "fields",
    [
        {"lifecycle": "running", "verdict": "none", "exit_code": None},
        {"verdict": "none", "exit_code": None},
        {"verdict": "red", "exit_code": 1, "reason": "interrupted"},
        {"provenance": {"kind": "legacy_import"}},
        {"phase": "legacy-ledger-import"},
    ],
)
def test_only_an_executed_result_counts_locally(hive, fields):
    _manifest(hive, "run-01", **fields)
    assert local_verdict_reader(doctor._local_runs(hive))(TREE, CMD) is None


def test_a_carried_verdict_is_not_a_run_and_is_never_read(hive):
    carried = hive / ".git" / "bh" / "validation" / "carried" / TREE
    carried.mkdir(parents=True)
    (carried / f"{CMD}.json").write_text(json.dumps({"verdict": "green"}))
    assert local_verdict_reader(doctor._local_runs(hive))(TREE, CMD) is None


def test_the_hive_report_pairs_a_stored_shadow_with_the_executed_run(hive):
    root = hive / ".git" / "bh" / "validation"
    _write(AttestedStore(root))
    assert _shadow(hive).pairs[0].status == "pending"
    _manifest(hive, "run-01", verdict="red", exit_code=1)
    assert _shadow(hive).pairs[0].status == "contradicted_green"


def test_a_hive_without_trust_reports_has_no_shadow_report(hive):
    assert _shadow(hive) is None
    assert validation_records.matching_runs(hive, tree=TREE, command_hash=CMD) == []


def test_statuses_are_the_documented_five():
    assert sr.STATUSES == ("agree", "disagree", "contradicted_green", "unverified", "pending")
    assert sr.classify("green", "green") == "agree"
    assert sr.classify("red", "red") == "agree"
    assert sr.classify("red", "green") == "disagree"
    assert sr.classify("green", "red") == "contradicted_green"
    assert sr.classify("green", None) == "pending"
    assert sr.classify("unverified", "green") == "unverified"


# trust ADR Amendment RR, delta 3: a red matched by run; a red refused under fail ----------------


def _refused(store: AttestedStore, *, run=1, tree=TREE, key="docs"):
    """A decided red's report as the gate records it under ``on_remote_red: fail``."""
    binding = Binding("o/r", run, 1, None, "bh-x", "c" * 40, "d" * 40, tree)
    checks = _checks(green="outcome 'fail'", **{"shard-verdicts": "the fetched shards are red"})
    report = TrustReport(ENTRY, key, "submit", tree, CMD, "accept", checks, binding=binding)
    store.write_report(__import__("dataclasses").replace(report, remote_red_policy="fail"))


def test_a_later_unclean_report_of_another_run_on_the_same_tree_is_unverified(root, store):
    _write(store, run=2, signed="the run is not signed")
    _advisory(root, outcome="fail", run=1)  # an earlier run's red of the same tree, key, entry
    (pair,) = _report(root, {(TREE, CMD): "green"}).pairs
    assert (pair.remote, pair.status) == ("unverified", "unverified")


def test_an_earlier_runs_red_whose_records_a_later_run_replaced_is_unverified(root, store):
    _write(store, run=1, green="outcome 'fail'")
    _advisory(root, outcome="fail", run=1)
    assert _report(root, {(TREE, CMD): "green"}).pairs[0].remote == "red"
    _advisory(root, outcome="pass", run=2)  # one record per (tree, key, shard): run 2 replaces it
    assert _report(root, {(TREE, CMD): "green"}).pairs[0].remote == "unverified"


def test_a_red_refused_under_fail_is_its_own_column_until_a_local_run_pairs_it(root, store):
    _refused(store)
    _advisory(root, outcome="fail", run=1)
    report = _report(root, {})
    (pair,) = report.pairs
    assert (pair.remote, pair.status) == ("red", sr.REFUSED_UNDER_FAIL)
    assert report.keys[0].counts == {sr.REFUSED_UNDER_FAIL: 1}
    row = report.to_json()["keys"][0]
    assert row[sr.REFUSED_UNDER_FAIL] == 1 and row["pending"] == 0
    # A green local run on T: the refused red was a false red, counted as disagree (S6).
    assert _report(root, {(TREE, CMD): "green"}).pairs[0].status == "disagree"
    assert _report(root, {(TREE, CMD): "red"}).pairs[0].status == "agree"


def test_a_hive_with_no_key_under_fail_serialises_and_prints_as_before(root, store):
    from beadhive.bootstrap.validation_routing_report import _render_shadow

    _write(store, green="outcome 'fail'")
    _advisory(root, outcome="fail")
    row = _report(root, {}).to_json()["keys"][0]
    assert sr.REFUSED_UNDER_FAIL not in row
    lines: list[str] = []
    _render_shadow(
        lines.append,
        {"hive": "h", "pairs": 1, "skipped": 0, "keys": [row], "contradicted_green": []},
    )
    assert lines[1].endswith(", pending 1") and "refused under fail" not in lines[1]
    row[sr.REFUSED_UNDER_FAIL] = 2
    lines.clear()
    _render_shadow(
        lines.append,
        {"hive": "h", "pairs": 1, "skipped": 0, "keys": [row], "contradicted_green": []},
    )
    assert lines[1].endswith(", pending 1, refused under fail 2")


def test_the_policy_field_is_written_only_on_a_red_refused_under_fail(root, store):
    _write(store, run=1)
    _refused(store, run=2)
    folder = root / "trust-reports" / TREE / CMD
    plain = json.loads((folder / "gh-actions-1.json").read_text())
    refused = json.loads((folder / "gh-actions-2.json").read_text())
    assert "remote_red_policy" not in plain
    assert refused["remote_red_policy"] == "fail" and refused["schema"] == plain["schema"] == 1
    # An older reader checks only the fields it names: the additive field is ignored.
    assert sr._report_ok(refused, tree=TREE, cmd_hash=CMD)
    assert sr.read_refused_runs(root) == {"https://github.com/o/r/actions/runs/2"}
    assert sr.read_refused_runs(root, TREE_2) == set()


def test_bh_work_show_names_a_red_refused_under_fail():
    record = {
        "key": "docs",
        "shard": {"index": 1, "count": 1},
        "junit": {"failed": 1, "errors": 0, "skipped": 0, "tests": 1},
        "outcome": "fail",
        "run_url": "https://github.com/o/r/actions/runs/2",
    }
    (plain,) = validation_records.advisory_warning_lines([record])
    assert plain.endswith("(advisory only; gates ignore remote runs)")
    (refused,) = validation_records.advisory_warning_lines([record], {record["run_url"]})
    assert refused.endswith("(a decided red: the gate failed on it under on_remote_red fail)")
