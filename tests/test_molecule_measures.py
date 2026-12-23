"""``beadhive.modules.work.domain.molecule_measures``: the repair ratio and cycle time per molecule.

Reproduces the 2026-12-21 retrospective (12 repair leaves of 30; bh-7sfaiq 53 minutes kickoff to
landed) from rows captured in ``molecule_measures_fixture``. Pure: no clock, no bd, no git.
"""

from __future__ import annotations

import pytest

from beadhive.modules.work.domain import molecule_measures as mm
from molecule_measures_fixture import RETRO_AS_OF, ROWS


def _measure(epic_id: str, **kwargs):
    rows = ROWS[epic_id]
    return mm.measure_molecule(rows["epic"], rows["children"], **kwargs)


def _retro():
    as_of = mm.parse_time(RETRO_AS_OF)
    return [_measure(epic_id, as_of=as_of) for epic_id in ROWS]


def test_retro_reproduces_twelve_repair_leaves_of_thirty() -> None:
    summary = mm.summarize(_retro())
    assert (summary["repair_leaves"], summary["leaves"]) == (12, 30)
    assert summary["repair_ratio"] == 0.4
    assert summary["unclassified"] == []


def test_retro_splits_eight_reconciles_and_four_failure_fixes() -> None:
    measures = _retro()
    assert sum(m["counts"]["reconcile"] for m in measures) == 8
    assert sum(m["counts"]["failure_fix"] for m in measures) == 4
    fixes = {
        leaf["id"] for m in measures for leaf in m["leaf_list"] if leaf["kind"] == "failure_fix"
    }
    assert fixes == {"bh-jur4jg.4", "bh-00n4zk.4", "bh-ecvn5w.5", "bh-qxzifj.4"}


def test_7sfaiq_took_53_minutes_kickoff_to_landed() -> None:
    measure = _measure("bh-7sfaiq")
    assert measure["kickoff_to_landed_s"] // 60 == 53
    assert (measure["leaves"], measure["repair_leaves"]) == (1, 0)


def test_phases_partition_the_cycle_for_7sfaiq() -> None:
    phases = _measure("bh-7sfaiq")["phases_s"]
    cycle = _measure("bh-7sfaiq")["kickoff_to_landed_s"]
    assert phases["planned_work"] + phases["integration_tail"] == cycle
    assert phases["approval_hold"] > 0


def test_as_of_leaves_out_a_leaf_filed_afterwards_and_an_unfinished_landing() -> None:
    late = _measure("bh-0c2k1i")
    assert (late["leaves"], late["repair_leaves"]) == (5, 2)
    early = _measure("bh-0c2k1i", as_of=mm.parse_time(RETRO_AS_OF))
    assert (early["leaves"], early["repair_leaves"]) == (4, 1)
    assert early["kickoff_to_landed_s"] is None


@pytest.mark.parametrize(
    ("leaf", "kind"),
    [
        (
            {"title": "chore(config): reconcile x with main", "created_at": "2026-01-02T00:00:00Z"},
            "reconcile",
        ),
        (
            {
                "title": "fix(config): absorb main into the container",
                "created_at": "2026-01-02T00:00:00Z",
            },
            "reconcile",
        ),
        (
            {"title": "fix(tests): declare the read", "created_at": "2026-01-02T00:00:00Z"},
            "failure_fix",
        ),
        ({"title": "x", "issue_type": "bug", "created_at": "2026-01-02T00:00:00Z"}, "failure_fix"),
        ({"title": "feat(a): later idea", "created_at": "2026-01-02T00:00:00Z"}, "unclassified"),
        (
            {"title": "reconcile before the kickoff", "created_at": "2025-12-31T00:00:00Z"},
            "planned",
        ),
    ],
)
def test_classification_rule(leaf: dict, kind: str) -> None:
    assert mm.classify_leaf(leaf, mm.parse_time("2026-01-01T00:00:00Z"))[0] == kind


def test_unclassified_leaves_are_listed_and_not_counted_as_repairs() -> None:
    epic = {"id": "m", "started_at": "2026-01-01T00:00:00Z", "closed_at": "2026-01-01T02:00:00Z"}
    kids = [
        {
            "id": "m.1",
            "title": "feat(a): extra",
            "issue_type": "task",
            "created_at": "2026-01-01T01:00:00Z",
        },
        {"id": "m.2", "title": "State change: review → pending", "issue_type": "event"},
    ]
    measure = mm.measure_molecule(epic, kids)
    assert measure["unclassified"] == ["m.1"]
    assert (measure["leaves"], measure["repair_leaves"]) == (1, 0)


def test_merge_log_parser_keeps_the_newest_molecule_merge() -> None:
    log = (
        "2026-12-22T02:20:07+00:00\tchore(merge): molecule bh-7sfaiq\n"
        "2026-12-22T01:00:00+00:00\tchore(merge): bead bh-x66bre\n"
        "2026-12-20T01:00:00+00:00\tchore(merge): molecule bh-7sfaiq\n"
    )
    assert mm.parse_merge_log(log) == {"bh-7sfaiq": "2026-12-22T02:20:07+00:00"}


def test_landed_falls_back_to_the_merge_commit_without_a_close() -> None:
    epic = {"id": "m", "started_at": "2026-01-01T00:00:00Z"}
    measure = mm.measure_molecule(epic, [], merged_at="2026-01-01T00:30:00+00:00")
    assert measure["kickoff_to_landed_s"] == 1800


@pytest.mark.reads_repo(paths=["scripts/molecule_measures.py"])
def test_script_reports_the_retro_with_json_over_fake_bd(monkeypatch, tmp_path) -> None:
    import importlib.util
    import json
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "molecule_measures_script", Path(__file__).parents[1] / "scripts" / "molecule_measures.py"
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script.bd, "show", lambda bead, cwd: ROWS[bead]["epic"])
    monkeypatch.setattr(
        script.bd, "children", lambda bead, cwd, include_closed=False: ROWS[bead]["children"]
    )
    monkeypatch.setattr(script, "merge_times", lambda repo: {})
    args = script.argparse.Namespace(
        repo=str(tmp_path),
        molecules=list(ROWS),
        days=7,
        since="",
        until="2026-12-23T00:00:00Z",
        as_of=RETRO_AS_OF,
    )
    payload = script.build(args)
    assert json.loads(json.dumps(payload, default=str))["summary"]["repair_leaves"] == 12
    assert payload["command"] == "molecule measures"
    assert script.render(payload).splitlines()[-1] == "total: 7 molecule(s), repairs 12/30 (40%)"
