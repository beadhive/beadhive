from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(
    paths=[
        "docs/design/**",
        "scripts/config_module_metrics.py",
        "src/beadhive/modules/config/**",
        "git:*",
    ]
)

ROOT = Path(__file__).resolve().parents[4]


def _read(name: str):
    return json.loads((ROOT / "docs/design" / name).read_text(encoding="utf-8"))


def _fresh_metrics():
    """The structural metrics, built fresh: they are not committed (generated-artifacts ADR,
    Amendment 1)."""
    script = ROOT / "scripts/config_module_metrics.py"
    spec = importlib.util.spec_from_file_location("config_module_metrics_fresh", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build_metrics()


def test_config_module_evidence_matches_checked_ledgers(runtime_test_scope):
    del runtime_test_scope
    evidence = _read("config-module-evidence.json")
    dependencies = _read("config-consumer-migration-ledger.json")
    metrics = _fresh_metrics()

    # bh-q1xyzo: the current counts are measured live against the ledger's ceiling lists
    # (bh-j926ql), never committed here.
    assert "production_config_importers_after" not in evidence["fan_in"]
    assert "production_config_schema_importers_after" not in evidence["fan_in"]
    assert "exact_ast_files_after" not in evidence["static_test_blast_radius"]
    for source in (
        "production_config_importers",
        "production_config_schema_importers",
        "test_config_importers",
    ):
        assert isinstance(dependencies["ceilings"][source], list)
    assert metrics["before"]["revision"] == evidence["baseline_revision"]
    assert metrics["after"]["cyclomatic_max"] <= metrics["before"]["cyclomatic_max"]
    assert metrics["after"]["cyclomatic_mean"] == round(
        metrics["after"]["cyclomatic_sum"] / metrics["after"]["functions"], 3
    )


def test_config_evidence_keeps_full_gate_and_selective_ci_claim_honest():
    evidence = _read("config-module-evidence.json")

    assert evidence["full_gate"]["command"] == "just check"
    assert evidence["full_gate"]["status"] == "green before authoritative group submit"
    assert evidence["full_gate"]["passed"] == 7344
    assert evidence["selective_ci_graduation_claimed"] is False
    assert "not a selective-CI graduation" in evidence["unit_coverage"]["warning"]
