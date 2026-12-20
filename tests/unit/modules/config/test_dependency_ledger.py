from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path

import pytest

from harness.data_read_guard import reads_repo_fixture
from harness.shared_build import build_count, build_once

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts/config_dependency_ledger.py"


def _ledger_module():
    spec = importlib.util.spec_from_file_location("config_dependency_ledger", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LEDGER_BUILD = "config-dependency-ledger"


@pytest.fixture(scope="session")
@reads_repo_fixture(paths=["src/beadhive/**", "tests/**"])
def rendered_ledger(tmp_path_factory) -> str:
    """Build the live ledger once per RUN (not per xdist worker); consumers only read the text."""
    module = _ledger_module()
    return build_once(tmp_path_factory, LEDGER_BUILD, lambda: module._render(module.build_ledger()))


@pytest.fixture
def built(rendered_ledger) -> tuple:
    """A private parsed copy per test, so no test can mutate the shared build."""
    return _ledger_module(), json.loads(rendered_ledger)


@pytest.mark.reads_repo(paths=["docs/design/config-consumer-migration-ledger.json"])
def test_checked_config_dependency_ledger_is_current(rendered_ledger):
    module = _ledger_module()
    checked = module.DEFAULT_LEDGER.read_text(encoding="utf-8")

    assert checked == rendered_ledger


def test_dependency_ledger_is_built_once_per_run(rendered_ledger, tmp_path_factory):
    assert build_count(tmp_path_factory, LEDGER_BUILD) == 1


def test_dependency_ledger_records_honest_compatibility_and_no_ci_graduation(built):
    _module, ledger = built

    assert ledger["baseline"]["historical_test_blast_radius"] == 129
    assert len(ledger["current"]["production_config_importers"]) < 95
    assert ledger["current"]["config_patch_points"]
    # bh-q1xyzo: a count is len() of its list, never a committed shared number.
    assert not any(key.endswith("_count") for key in ledger["current"])
    assert [item["path"] for item in ledger["current"]["remaining_broad_dependencies"]] == (
        ledger["current"]["production_config_importers"]
    )
    assert all(
        item["owner"] and item["rationale"]
        for item in ledger["current"]["remaining_broad_dependencies"]
    )
    assert ledger["compatibility"]["facades_retained"] == [
        "beadhive.config",
        "beadhive.config_schema",
    ]
    assert ledger["selective_ci_graduation_claimed"] is False


def test_dependency_ledger_records_indirect_adapter_patch_points_exactly(built):
    _module, ledger = built
    points = ledger["current"]["config_patch_points"]

    assert ledger["schema_version"] == 3
    # + 18 from the trust-profiles container's tests (bh-sfp9o, merged with main in bh-sfp9o.6),
    # + 17 from the host runtime B container's tests (bh-7r6859, merged with main in bh-7r6859.6).
    # + 3 from the runtime-alerts tests (bh-7r6859.4).
    # + 5 from the validation routing report and GH1 script tests (bh-dc5ova).
    # + 3 from the SQL-route hq push dry-run tests (bh-ilm1ey).
    # + 2 from the remote-behind doctor surface tests (bh-ilm1ey).
    # + 1 from the bump preflight's HOST-layer key tests (bh-er64ua).
    # + 1 from the run-record store adapter key's HOST-layer tests (bh-p65vt6).
    assert len(points) == 405
    provisioning_patches = {
        (point["line"], point["target"], point["facade_target"], point["kind"])
        for point in points
        if point["path"] == "tests/test_hq_sql_provision_history_int.py"
    }
    assert provisioning_patches == {
        (1068, "beadhive.config.load", "beadhive.config.load", "direct-facade"),
        (1069, "beadhive.config.hq_dir", "beadhive.config.hq_dir", "direct-facade"),
        (
            1070,
            "beadhive.config.fleet_sql_selected",
            "beadhive.config.fleet_sql_selected",
            "direct-facade",
        ),
    }
    eligibility_host_patches = {
        point["line"]
        for point in points
        if point["path"] == "tests/test_frame_eligibility.py"
        and point["target"] == "beadhive.config.load_host"
        and point["kind"] == "direct-facade"
    }
    assert eligibility_host_patches == {96, 181, 183, 185, 200, 217, 228, 328, 432}
    expected = {
        (
            "tests/test_structural_facade_contracts.py",
            "beadhive.work.config.load",
            "beadhive.config.load",
        ),
        (
            "tests/test_orca.py",
            "beadhive.orca.config.orca_data_path",
            "beadhive.config.orca_data_path",
        ),
        (
            "tests/test_validation_ledger_cfg_threading.py",
            "beadhive.validation_ledger.config.load",
            "beadhive.config.load",
        ),
    }
    actual = {
        (point["path"], point["target"], point["facade_target"])
        for point in points
        if point["kind"] == "indirect-adapter"
    }
    assert expected <= actual


def test_indirect_patch_classifier_follows_only_declared_dynamic_adapter_aliases():
    module = _ledger_module()
    tree = ast.parse(
        "from beadhive import work as lifecycle\n"
        "monkeypatch.setattr(lifecycle.config, 'load', replacement)\n"
        "import beadhive.work\n"
        "monkeypatch.setattr(beadhive.work.config, 'max_commits', replacement)\n"
        "from beadhive.work import config as imported_settings\n"
        "monkeypatch.setattr(imported_settings, 'review_gate', replacement)\n"
        "monkeypatch.setattr(lifecycle.registry, 'load', replacement)\n"
    )
    imports = module._beadhive_module_imports(tree)
    receiver, qualified, imported, unrelated = [
        call.args[0] for call in ast.walk(tree) if isinstance(call, ast.Call) and call.args
    ]
    routes = {"beadhive.work": {"config": "beadhive.config"}}

    assert module._indirect_adapter_patch(receiver, "load", imports, routes) == (
        "beadhive.work.config.load",
        "beadhive.config.load",
    )
    assert module._indirect_adapter_patch(qualified, "max_commits", imports, routes) == (
        "beadhive.work.config.max_commits",
        "beadhive.config.max_commits",
    )
    assert module._indirect_adapter_patch(imported, "review_gate", imports, routes) == (
        "beadhive.work.config.review_gate",
        "beadhive.config.review_gate",
    )
    assert module._indirect_adapter_patch(unrelated, "load", imports, routes) is None
