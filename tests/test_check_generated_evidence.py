"""bh-2kodj: the fast generated-evidence pre-check names the generator to re-run."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_generated_evidence.py"
SPEC = importlib.util.spec_from_file_location("check_generated_evidence", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def _documents(*, committed_count=False):
    evidence = {
        "baseline_revision": "base",
        "fan_in": {"production_config_importers_before": 95},
        "static_test_blast_radius": {"exact_ast_files_at_baseline": 135},
    }
    if committed_count:
        evidence["static_test_blast_radius"]["exact_ast_files_after"] = 158
    ledger = {
        "ceilings": {
            "production_config_importers": ["src/beadhive/a.py"],
            "production_config_schema_importers": [],
            "test_config_importers": ["tests/test_a.py"],
        }
    }
    return evidence, ledger


def test_module_evidence_matching_the_checked_ledger_is_current() -> None:
    assert MODULE.module_evidence_errors(*_documents()) == []


def test_module_evidence_drift_names_the_exact_field_and_value() -> None:
    errors = MODULE.module_evidence_errors(*_documents(committed_count=True))

    assert errors == [
        "docs/design/config-module-evidence.json: delete static_test_blast_radius."
        "exact_ast_files_after; the current count is measured live against "
        "ceilings.test_config_importers in docs/design/config-consumer-migration-ledger.json "
        "at check time",
    ]


def test_module_evidence_fails_closed_on_a_ledger_without_its_lists() -> None:
    evidence, _ledger = _documents()

    errors = MODULE.module_evidence_errors(evidence, {})

    assert errors == [
        f"docs/design/config-consumer-migration-ledger.json: ceilings.{source} must be a list"
        for source in (
            "production_config_importers",
            "production_config_schema_importers",
            "test_config_importers",
        )
    ]


def _check(name, outcome):
    return MODULE.Check(name, f"{name}.json", f"regen-{name}", lambda _root: outcome)


def test_checks_run_concurrently_but_report_in_declared_order_and_crashes_are_red() -> None:
    def crash(_root):
        raise RuntimeError("boom")

    checks = (
        _check("a", MODULE.Outcome(True)),
        MODULE.Check("b", "b.json", "regen-b", crash),
        _check("c", MODULE.Outcome(False, "drifted")),
    )

    results = MODULE.run_checks(checks, ROOT, workers=3)

    assert [check.name for check, _ in results] == ["a", "b", "c"]
    assert [outcome.ok for _, outcome in results] == [True, False, False]
    assert results[1][1].detail == "RuntimeError: boom"


def test_stale_report_names_each_artifact_and_its_generator(capsys) -> None:
    results = [
        (_check("ledger", MODULE.Outcome(False, "ledger drifted")), MODULE.Outcome(False, "x")),
        (_check("metrics", MODULE.Outcome(True)), MODULE.Outcome(True)),
    ]

    assert MODULE.report(results, 1.25) == 1

    out = capsys.readouterr().out
    assert "generated-evidence: STALE (1 of 2 checks, 1.2s)" in out
    assert "✗ ledger is not current: ledger.json" in out
    assert "→ re-run: regen-ledger" in out
    assert "metrics is not current" not in out


def test_green_report_is_one_summary_line(capsys) -> None:
    results = [(_check("ledger", MODULE.Outcome(True)), MODULE.Outcome(True))]

    assert MODULE.report(results, 0.5) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "generated-evidence: OK (1 checks, 0.5s)"


@pytest.mark.reads_repo(paths=["justfile"])
def test_every_shipped_check_names_a_generator_and_an_artifact() -> None:
    names = [check.name for check in MODULE.CHECKS]

    assert len(names) == len(set(names))
    assert {
        "config dependency ledger",
        "config module evidence",
        "config evidence assertions",
        "attest catalog snapshot",
        "native impact map",
        "module inventory totality",
        "root composition registry",
    } <= set(names)
    # Generated-artifacts ADR, Amendment 1: these files are no longer committed or guarded.
    retired = (
        "config-module-structural-metrics.json",
        "transport-projection-inventory-v1.json",
        "module-inventory-v1.json",
    )
    for check in MODULE.CHECKS:
        assert not any(name in f"{check.artifact} {check.regenerate}" for name in retired)
    assert not {"config structural metrics", "transport inventory"} & set(names)
    assert all(check.artifact and check.regenerate for check in MODULE.CHECKS)
    justfile = (ROOT / "justfile").read_text(encoding="utf-8")
    assert "generated-evidence-check:\n    uv run python scripts/check_generated_evidence.py" in (
        justfile
    )


def test_evidence_assertions_cover_every_config_evidence_test_file() -> None:
    """A currency-only precheck passed a regenerated tree that its pinned literals fail
    (bh-c23lc), so each of those test files must run in the precheck."""
    assert all((ROOT / path).is_file() for path in MODULE.EVIDENCE_TESTS)
    on_disk = {
        path.relative_to(ROOT).as_posix()
        for pattern in ("test_dependency_ledger.py", "test_structural_metrics.py")
        for path in (ROOT / "tests/unit/modules/config").glob(pattern)
    }
    assert on_disk | {"tests/unit/modules/config/test_module_evidence.py"} == set(
        MODULE.EVIDENCE_TESTS
    )


def test_pytest_failure_detail_is_the_failed_tests_then_one_headline_each() -> None:
    output = (
        "FF\n___ t ___\nx.py:1: in t\n"
        "E   assert 95 < 95\n"
        "___ u ___\n"
        "E   AssertionError: assert {1} == {2}\n"
        "E     Extra items in the left set:\n"
        "E     ?           ^\n"
        "FAILED x.py::t - assert 95 < 95\n"
        "FAILED x.py::u - AssertionError\n"
    )

    assert MODULE.pytest_failure_detail(output).splitlines() == [
        "FAILED x.py::t - assert 95 < 95",
        "FAILED x.py::u - AssertionError",
        "E   assert 95 < 95",
        "E   AssertionError: assert {1} == {2}",
    ]


def test_pytest_failure_detail_keeps_everything_when_no_test_was_reached() -> None:
    output = "\nbash: scripts/hermetic.sh: No such file or directory\n"

    assert MODULE.pytest_failure_detail(output) == (
        "bash: scripts/hermetic.sh: No such file or directory"
    )


def _workspace_with_unregistered_consumer(tmp_path: Path) -> None:
    package = tmp_path / "packages" / "beadhive-example"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text(
        '[project]\nname = "beadhive-example"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/beadhive_example"]\n'
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_consumer.py").write_text("import beadhive_example\n")


@pytest.mark.parametrize(("registered", "ok"), [((), False), (("tests/test_consumer.py",), True)])
def test_precheck_fails_an_unregistered_root_dependent_and_passes_a_registered_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registered: tuple[str, ...], ok: bool
) -> None:
    _workspace_with_unregistered_consumer(tmp_path)
    composition = MODULE._root_composition()
    monkeypatch.setattr(composition, "PACKAGE_TESTS", {"beadhive-example": registered})
    check = next(c for c in MODULE.CHECKS if c.name == "root composition registry")

    outcome = check.run(tmp_path)

    assert outcome.ok is ok
    if not ok:
        assert outcome.detail == (
            "direct root dependents lack PACKAGE_TESTS coverage: "
            "beadhive-example: tests/test_consumer.py"
        )
