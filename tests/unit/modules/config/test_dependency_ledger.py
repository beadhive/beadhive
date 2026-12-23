"""The config dependency ledger is a one-way ratchet with no volatile detail (bh-j926ql).

The checked ledger commits CEILINGS (importer paths, per-file patch-point maxima), never line
numbers or live counts. The real checkout must stay within them; the synthetic trees below prove
the ratchet's contract: growth fails, shrinkage and line shifts change nothing.
"""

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


LEDGER_BUILD = "config-dependency-measurement"


@pytest.fixture(scope="session")
@reads_repo_fixture(paths=["src/beadhive/**", "tests/**"])
def live_measurement(tmp_path_factory) -> str:
    """Measure the checkout once per RUN (not per xdist worker); consumers only read the text."""
    module = _ledger_module()
    return build_once(tmp_path_factory, LEDGER_BUILD, lambda: json.dumps(module.measure()))


@pytest.fixture
def checked_text() -> str:
    return _ledger_module().DEFAULT_LEDGER.read_text(encoding="utf-8")


@pytest.mark.reads_repo(paths=["docs/design/config-consumer-migration-ledger.json"])
def test_checkout_stays_within_the_checked_config_dependency_ceilings(
    live_measurement, checked_text
):
    module = _ledger_module()

    assert module.check(checked_text, json.loads(live_measurement)) == []


def test_dependency_measurement_is_built_once_per_run(live_measurement, tmp_path_factory):
    assert build_count(tmp_path_factory, LEDGER_BUILD) == 1


@pytest.mark.reads_repo(paths=["docs/design/config-consumer-migration-ledger.json"])
def test_dependency_ledger_records_honest_compatibility_and_no_volatile_detail(checked_text):
    ledger = json.loads(checked_text)
    ceilings = ledger["ceilings"]

    assert ledger["schema_version"] == 4
    assert ledger["baseline"]["historical_test_blast_radius"] == 129
    assert len(ceilings["production_config_importers"]) < 95
    # bh-q1xyzo: no committed shared count; bh-j926ql: no line numbers, no live counts.
    assert not any(key.endswith("_count") for key in ceilings)
    assert '"line"' not in checked_text
    assert all(
        isinstance(limit, int) and limit > 0 for limit in ceilings["config_patch_points"].values()
    )
    dependencies = ledger["remaining_broad_dependencies"]
    assert dependencies["owner"] and dependencies["rationale"]
    assert ledger["compatibility"]["facades_retained"] == [
        "beadhive.config",
        "beadhive.config_schema",
    ]
    assert ledger["selective_ci_graduation_claimed"] is False


def _points(source: str, aliases: dict[str, dict[str, str]]) -> set[tuple[str, str, str]]:
    module = _ledger_module()
    return {point[1:] for point in module.source_patch_points(ast.parse(source), aliases)}


def test_patch_point_classifier_finds_direct_string_and_indirect_facade_patches():
    source = (
        "from beadhive import config\n"
        "from beadhive import work as lifecycle\n"
        "monkeypatch.setattr(config, 'load', fake)\n"
        "monkeypatch.setattr('beadhive.config.hq_dir', fake)\n"
        "patch('beadhive.config.load_host', fake)\n"
        "monkeypatch.setattr(lifecycle.config, 'max_commits', fake)\n"
        "monkeypatch.setattr(lifecycle.registry, 'load', fake)\n"
        "monkeypatch.setattr(other, 'load', fake)\n"
    )

    assert _points(source, {"beadhive.work": {"config": "beadhive.config"}}) == {
        ("beadhive.config.load", "beadhive.config.load", "direct-facade"),
        ("beadhive.config.hq_dir", "beadhive.config.hq_dir", "string-facade"),
        ("beadhive.config.load_host", "beadhive.config.load_host", "string-facade"),
        ("beadhive.work.config.max_commits", "beadhive.config.max_commits", "indirect-adapter"),
    }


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


_PATCHING_TEST = (
    "from beadhive import config\n"
    "\n"
    "def test_reads(monkeypatch):\n"
    "    monkeypatch.setattr(config, 'load', dict)\n"
    "    monkeypatch.setattr(config, 'hq_dir', str)\n"
)
_NEW_PATCHING_TEST = (
    "def test_new(monkeypatch):\n    monkeypatch.setattr('beadhive.config.load', dict)\n"
)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A synthetic checkout: one production importer, one schema importer, one patching test."""
    src = tmp_path / "src" / "beadhive"
    src.mkdir(parents=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "config.py").write_text("KEYS = ('a',)\n", encoding="utf-8")
    (src / "legacy.py").write_text("from beadhive import config\n", encoding="utf-8")
    (src / "schema_user.py").write_text("from . import config_schema\n", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_patching.py").write_text(_PATCHING_TEST, encoding="utf-8")
    return tmp_path


def _recorded(module, root: Path) -> str:
    """The ledger text ``--admit`` writes for ``root``."""
    return module._render(module.build_ledger(module.measure(root)))


def test_ratchet_fails_on_a_new_importer_or_patch_point(tree):
    module = _ledger_module()
    recorded = _recorded(module, tree)
    assert module.check(recorded, module.measure(tree)) == []

    (tree / "src/beadhive/newcomer.py").write_text("import beadhive.config\n", encoding="utf-8")
    (tree / "tests/test_patching.py").write_text(
        _PATCHING_TEST + "    monkeypatch.setattr(config, 'load_host', dict)\n", encoding="utf-8"
    )
    (tree / "tests/test_new.py").write_text(_NEW_PATCHING_TEST, encoding="utf-8")

    errors = module.check(recorded, module.measure(tree))
    assert errors[:-1] == [
        "src/beadhive/newcomer.py: new beadhive.config importer, "
        "not in ceilings.production_config_importers",
        "tests/test_new.py: 1 config patch points exceed its ceiling 0 "
        "(ceilings.config_patch_points)",
        "tests/test_patching.py: 3 config patch points exceed its ceiling 2 "
        "(ceilings.config_patch_points)",
    ]
    assert "--admit" in errors[-1]


_ADAPTER_MODULE = "from .config_consumer_ports import work_settings as config\n"
_INDIRECT_PATCHING_TEST = (
    "from beadhive import lifecycle as mod\n"
    "\n"
    "def test_gate(monkeypatch):\n"
    "    monkeypatch.setattr(mod.config, 'max_commits', 1)\n"
)


def test_ratchet_counts_indirect_patches_through_a_consumer_port_alias(tree):
    module = _ledger_module()
    patching = tree / "tests/test_indirect.py"
    patching.write_text(_INDIRECT_PATCHING_TEST, encoding="utf-8")
    assert "tests/test_indirect.py" not in module.measure(tree)["config_patch_points"]

    (tree / "src/beadhive/lifecycle.py").write_text(_ADAPTER_MODULE, encoding="utf-8")

    assert module._adapter_aliases(tree) == {"beadhive.lifecycle": {"config": "beadhive.config"}}
    assert module.measure(tree)["config_patch_points"]["tests/test_indirect.py"] == 1
    recorded = _recorded(module, tree)
    assert module.check(recorded, module.measure(tree)) == []

    patching.write_text(
        _INDIRECT_PATCHING_TEST + "    monkeypatch.setattr(mod.config, 'review_gate', 'none')\n",
        encoding="utf-8",
    )

    errors = module.check(recorded, module.measure(tree))
    assert errors[:-1] == [
        "tests/test_indirect.py: 2 config patch points exceed its ceiling 1 "
        "(ceilings.config_patch_points)"
    ]
    assert "--admit" in errors[-1]


def test_line_shifts_and_unrelated_keys_change_no_ceiling(tree):
    module = _ledger_module()
    recorded = _recorded(module, tree)

    test_file = tree / "tests/test_patching.py"
    test_file.write_text("\n\n\n" + test_file.read_text(encoding="utf-8"), encoding="utf-8")
    (tree / "src/beadhive/config.py").write_text("KEYS = ('a', 'unrelated')\n", encoding="utf-8")

    assert module.check(recorded, module.measure(tree)) == []
    assert _recorded(module, tree) == recorded


def test_shrinking_is_allowed_and_tightening_never_raises(tree):
    module = _ledger_module()
    ceilings = json.loads(_recorded(module, tree))["ceilings"]

    (tree / "src/beadhive/legacy.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tree / "tests/test_patching.py").write_text(
        "from beadhive import config\n\ndef test_reads(monkeypatch):\n"
        "    monkeypatch.setattr(config, 'load', dict)\n",
        encoding="utf-8",
    )
    (tree / "tests/test_new.py").write_text(_NEW_PATCHING_TEST, encoding="utf-8")
    live = module.measure(tree)

    assert module.violations(live, ceilings) == [
        "tests/test_new.py: 1 config patch points exceed its ceiling 0 "
        "(ceilings.config_patch_points)"
    ]
    tightened = module.tighten(ceilings, live)
    assert tightened["production_config_importers"] == []
    assert tightened["config_patch_points"] == {"tests/test_patching.py": 1}


def test_a_hand_edited_ledger_is_not_canonical(tree):
    module = _ledger_module()
    recorded = _recorded(module, tree)

    assert module.check(recorded.replace("\n", "\n ", 1), module.measure(tree)) == [
        "not the canonical rendering of its ceilings; run "
        "uv run python scripts/config_dependency_ledger.py (tightens, never raises)"
    ]
