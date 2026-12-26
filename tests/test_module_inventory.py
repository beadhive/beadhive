"""Module inventory: deterministic generation, total unique ownership, helper and the
totality check. The inventory is not committed (generated-artifacts ADR, Amendment 1): every
test here builds it fresh."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from beadhive.module_inventory import (
    FLAT_GROUPS,
    KINDS,
    InventoryError,
    ambiguous_paths,
    build_inventory,
    glob_matches,
    module_for_path,
    render,
    unowned_paths,
)
from beadhive.open_overlap import modules_for
from harness.data_read_guard import reads_repo_fixture

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "docs" / "design" / "module-inventory-v1.schema.json"
SCRIPT = ROOT / "scripts" / "render_module_inventory.py"
_SPEC = importlib.util.spec_from_file_location("render_module_inventory", SCRIPT)
assert _SPEC and _SPEC.loader
SCRIPT_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(SCRIPT_MODULE)


#: What a real build of this checkout's inventory reads.
_BUILD_READS = [
    "crates/*/Cargo.toml",
    "docs/design/import-boundary-exceptions.toml",
    "packages/**",
    "src/beadhive/**",
    "git:*",
]


def _tracked() -> list[str]:
    return SCRIPT_MODULE.tracked_files(ROOT)


@pytest.fixture(scope="module")
@reads_repo_fixture(paths=_BUILD_READS)
def inventory() -> dict:
    """One fresh build of this checkout's inventory, shared by the tests that read it."""
    return build_inventory(ROOT, _tracked())


@pytest.mark.reads_repo(paths=[*_BUILD_READS, "docs/design/module-inventory-v1.schema.json"])
def test_fresh_inventory_is_deterministic_and_schema_valid(inventory: dict) -> None:
    text = render(inventory)
    assert text == render(build_inventory(ROOT, _tracked()))
    Draft202012Validator(json.loads(SCHEMA.read_text())).validate(json.loads(text))


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/beadhive/work_merge.py", "flat/work"),
        ("src/beadhive/worktree_merge.py", "flat/work"),
        ("src/beadhive/worktree_git.py", "flat/worktree"),
        ("src/beadhive/doctor.py", "flat/doctor"),
        ("src/beadhive/host_daemon.py", "flat/daemon"),
        ("src/beadhive/host_cli.py", "flat/host"),
        ("src/beadhive/hive_sync_loop.py", "flat/hive-sync"),
        ("src/beadhive/work_not_yet_written.py", "flat/work"),
        ("src/beadhive/not_yet_written.py", "root-flat"),
    ],
)
def test_flat_files_map_to_their_named_group(inventory: dict, path: str, expected: str) -> None:
    assert module_for_path(path, inventory) == expected


def test_work_and_doctor_footprints_do_not_overlap(inventory: dict) -> None:
    work, _ = modules_for(["path:src/beadhive/work_merge.py"], inventory)
    doctor, _ = modules_for(["path:src/beadhive/doctor.py"], inventory)
    assert work == {"flat/work"}
    assert doctor == {"flat/doctor"}
    # a component name that a layer already answers keeps that answer
    assert modules_for(["component:work", "component:doctor"], inventory) == (
        {"modules/work", "flat/doctor"},
        [],
    )


def test_a_flat_group_never_takes_over_a_component_label_that_resolved_without_it(
    inventory: dict,
) -> None:
    before = {"modules": [m for m in inventory["modules"] if m["kind"] != "flat-group"]}
    names = set()
    for module in inventory["modules"]:
        leaf = module["id"].rsplit("/", 1)[-1]
        for name in (module["id"], leaf, leaf.removeprefix("beadhive-")):
            names |= {name, name.replace("-", "_"), name.replace("_", "-")}
    for name in sorted(names):
        label = [f"component:{name}"]
        previous, _ = modules_for(label, before)
        if previous:
            assert modules_for(label, inventory)[0] == previous, name
    assert modules_for(["component:backfill"], inventory)[0] == {"packages/beadhive-backfill"}
    assert modules_for(["component:hive_sync"], inventory)[0] == {"flat/hive-sync"}


def test_every_flat_group_pattern_claims_a_file_and_the_root_keeps_a_quarter_at_most(
    inventory: dict,
) -> None:
    flat = [p for p in _tracked() if p.startswith("src/beadhive/") and p.count("/") == 2]
    names = [p.removeprefix("src/beadhive/") for p in flat]
    for module_id, patterns in FLAT_GROUPS.items():
        for pattern in patterns:
            assert any(glob_matches(pattern, n) for n in names), (
                f"{module_id}: pattern {pattern!r} claims no file; update FLAT_GROUPS in "
                "beadhive/module_inventory.py"
            )
    sources = [p for p in flat if p.endswith(".py")]
    remainder = [p for p in sources if module_for_path(p, inventory) == "root-flat"]
    # 25% of the 457 flat files root-flat held when it was split (bh-ru8osq)
    assert len(remainder) <= 114


def test_every_tracked_source_file_maps_to_exactly_one_module(inventory: dict) -> None:
    tracked = _tracked()
    assert unowned_paths(tracked, inventory) == []
    assert ambiguous_paths(tracked, inventory) == []
    sources = [p for p in tracked if p.startswith(("src/", "packages/", "crates/"))]
    for path in (p for p in sources if p.endswith((".py", ".rs"))):
        assert module_for_path(path, inventory) is not None, path


def test_inventory_covers_every_kind_but_ids_are_unique(inventory: dict) -> None:
    modules = inventory["modules"]
    assert len({m["id"] for m in modules}) == len(modules)
    assert {m["kind"] for m in modules} == set(KINDS)
    ids = {m["id"] for m in modules}
    assert all(set(m["allowed_dependencies"]) <= ids for m in modules)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/beadhive/cli.py", "flat/cli"),
        ("src/beadhive/run.py", "root-flat"),
        ("src/beadhive/runtime/manager.py", "root-flat"),
        ("src/beadhive/modules/config/domain/x.py", "modules/config"),
        ("src/beadhive/kernel/plugins/contracts.py", "kernel/plugins"),
        ("src/beadhive/adapters/impact_git.py", "adapters/impact_git"),
        ("src/beadhive/bootstrap/cli.py", "bootstrap"),
        ("packages/beadhive-core/src/beadhive_core/__init__.py", "packages/beadhive-core"),
        ("crates/beadhive/src/main.rs", "crates/beadhive"),
        ("tests/test_cli.py", None),
        ("docs/design/module-inventory-v1.schema.json", None),
    ],
)
def test_module_for_path_on_the_fresh_inventory(
    inventory: dict, path: str, expected: str | None
) -> None:
    assert module_for_path(path, inventory) == expected


def test_module_for_path_accepts_a_modules_list_and_rejects_overlap() -> None:
    a = {"id": "a", "owned_paths": ["x/**"]}
    b = {"id": "b", "owned_paths": ["x/y/*.py"]}
    assert module_for_path("./x/z.py", [a, b]) == "a"
    with pytest.raises(ValueError, match="several modules"):
        module_for_path("x/y/f.py", [a, b])


def test_glob_semantics() -> None:
    assert glob_matches("a/**", "a/b/c.py")
    assert glob_matches("a/*", "a/b.py")
    assert not glob_matches("a/*", "a/b/c.py")
    assert not glob_matches("a/b.py", "a/b.pyc")


# --- a synthetic tree: derivation rules and drift -------------------------------------------

_FILES = {
    "src/beadhive/__init__.py": "",
    "src/beadhive/flat.py": "from beadhive_lib.api import thing\nimport beadhive_lib._private\n",
    "src/beadhive/runtime/m.py": "",
    "src/beadhive/modules/__init__.py": "",
    "src/beadhive/modules/cap/__init__.py": "",
    "src/beadhive/modules/cap/contracts/__init__.py": "",
    "src/beadhive/kernel/__init__.py": "",
    "src/beadhive/kernel/core/__init__.py": "",
    "src/beadhive/adapters/__init__.py": "",
    "src/beadhive/adapters/edge.py": "",
    "src/beadhive/bootstrap/cli.py": "",
    "packages/beadhive-lib/pyproject.toml": '[project]\nname = "beadhive-lib"\ndependencies = []\n',
    "packages/beadhive-lib/src/beadhive_lib/__init__.py": "",
    "packages/beadhive-lib/src/beadhive_lib/api.py": "",
    "packages/beadhive-plug/pyproject.toml": (
        '[project]\nname = "beadhive-plug"\ndependencies = ["beadhive", "beadhive-lib"]\n'
    ),
    "packages/beadhive-plug/src/beadhive_plug/__init__.py": "",
    "packages/beadhive-plug/src/beadhive_plug/plugin.json": "{}",
    "crates/one/Cargo.toml": '[package]\nname = "one"\n[[bin]]\nname = "o"\npath = "src/main.rs"\n',
    "crates/one/src/main.rs": "",
    "crates/two/Cargo.toml": (
        '[package]\nname = "two"\n[dependencies]\none = { path = "../one" }\n'
    ),
    "crates/two/src/lib.rs": "",
    "docs/design/import-boundary-exceptions.toml": textwrap.dedent(
        """\
        [[cycle_exception]]
        id = "cycle-edge-001"
        importer_path = "src/beadhive/flat.py"
        [[facade]]
        id = "facade-x"
        facade_path = "src/beadhive/adapters/edge.py"
        """
    ),
}


def _write(root: Path, files: dict[str, str]) -> list[str]:
    for rel, body in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    return sorted(files)


def test_derivation_on_a_synthetic_tree(tmp_path: Path) -> None:
    tracked = _write(tmp_path, _FILES)
    inventory = build_inventory(tmp_path, tracked)
    by_id = {m["id"]: m for m in inventory["modules"]}
    assert set(by_id) == {
        "root-flat",
        "modules/cap",
        "kernel/core",
        "adapters/edge",
        "bootstrap",
        "packages/beadhive-lib",
        "packages/beadhive-plug",
        "crates/one",
        "crates/two",
    }
    assert by_id["packages/beadhive-plug"]["kind"] == "package-plugin"
    assert by_id["packages/beadhive-lib"]["kind"] == "package-library"
    # consumers' public paths widen the interface; private paths do not
    assert by_id["packages/beadhive-lib"]["public_interface"] == [
        "beadhive_lib",
        "beadhive_lib.api",
    ]
    assert set(by_id["packages/beadhive-plug"]["allowed_dependencies"]) == {
        "modules/cap",
        "kernel/core",
        "packages/beadhive-lib",
        "root-flat",
    }
    assert by_id["modules/cap"]["public_interface"] == ["beadhive.modules.cap.contracts"]
    assert by_id["crates/two"]["allowed_dependencies"] == ["crates/one"]
    assert by_id["crates/one"]["public_interface"] == ["bin:o"]
    assert by_id["crates/one"]["port_status"] == "rust"
    assert by_id["root-flat"]["ledger_entries"] == ["cycle-edge-001"]
    assert by_id["adapters/edge"]["ledger_entries"] == ["facade-x"]
    assert unowned_paths(tracked, inventory) == []
    assert ambiguous_paths(tracked, inventory) == []
    # layer-level files and unclaimed directories fall to the flat root
    assert module_for_path("src/beadhive/kernel/__init__.py", inventory) == "root-flat"
    assert module_for_path("src/beadhive/runtime/m.py", inventory) == "root-flat"


def test_underscore_layer_directory_falls_to_the_flat_root(tmp_path: Path) -> None:
    tracked = _write(tmp_path, {**_FILES, "src/beadhive/kernel/_shared/x.py": ""})
    inventory = build_inventory(tmp_path, tracked)
    assert module_for_path("src/beadhive/kernel/_shared/x.py", inventory) == "root-flat"
    assert unowned_paths(tracked, inventory) == []


def test_flat_root_interface_records_the_import_paths_plugins_use(tmp_path: Path) -> None:
    files = {
        **_FILES,
        "src/beadhive/runtime/__init__.py": "",
        "packages/beadhive-plug/src/beadhive_plug/use.py": (
            "from beadhive.runtime import thing\nimport beadhive.modules.cap.contracts\n"
            "from beadhive.runtime._private import x\n"
        ),
    }
    inventory = build_inventory(tmp_path, _write(tmp_path, files))
    flat = next(m for m in inventory["modules"] if m["id"] == "root-flat")
    assert flat["public_interface"] == ["beadhive.runtime"]


def test_from_beadhive_import_module_is_recorded_as_a_flat_root_path(tmp_path: Path) -> None:
    files = {
        **_FILES,
        "src/beadhive/runtime.py": "",
        "packages/beadhive-plug/src/beadhive_plug/use.py": (
            "from beadhive import runtime, not_a_module, _hidden\n"
        ),
    }
    inventory = build_inventory(tmp_path, _write(tmp_path, files))
    flat = next(m for m in inventory["modules"] if m["id"] == "root-flat")
    assert flat["public_interface"] == ["beadhive.runtime"]


def test_a_flat_group_owns_its_files_and_records_the_import_paths_plugins_use(
    tmp_path: Path,
) -> None:
    files = {
        **_FILES,
        "src/beadhive/work.py": "",
        "src/beadhive/work_merge.py": "",
        "packages/beadhive-plug/src/beadhive_plug/use.py": "from beadhive import work\n",
    }
    tracked = _write(tmp_path, files)
    inventory = build_inventory(tmp_path, tracked)
    by_id = {m["id"]: m for m in inventory["modules"]}
    group = by_id["flat/work"]
    assert group["kind"] == "flat-group"
    assert group["owned_paths"] == ["src/beadhive/work.py", "src/beadhive/work_*.py"]
    assert group["public_interface"] == ["beadhive.work"]
    assert "root-flat" in group["allowed_dependencies"]
    assert "flat/work" in by_id["root-flat"]["allowed_dependencies"]
    assert "flat/work" in by_id["packages/beadhive-plug"]["allowed_dependencies"]
    assert "src/beadhive/flat.py" in by_id["root-flat"]["owned_paths"]
    assert ambiguous_paths(tracked, inventory) == []


def test_a_file_two_flat_groups_claim_names_both_and_the_table_to_edit(tmp_path: Path) -> None:
    tracked = _write(tmp_path, {**_FILES, "src/beadhive/hq_plugin.py": ""})
    with pytest.raises(
        InventoryError,
        match=r"hq_plugin\.py is owned by several modules: flat/hq, flat/plugins.*FLAT_GROUPS",
    ):
        build_inventory(tmp_path, tracked)


def test_duplicate_module_ids_are_an_error(tmp_path: Path) -> None:
    tracked = _write(
        tmp_path,
        {**_FILES, "src/beadhive/modules/dup.py": "", "src/beadhive/modules/dup/__init__.py": ""},
    )
    with pytest.raises(InventoryError, match="duplicate module id 'modules/dup'"):
        build_inventory(tmp_path, tracked)


def test_cargo_renamed_target_and_auto_discovered_targets(tmp_path: Path) -> None:
    files = {
        **_FILES,
        "crates/three/Cargo.toml": (
            '[package]\nname = "three"\n'
            '[target.\'cfg(unix)\'.dependencies]\nalias = { path = "../one", package = "one" }\n'
        ),
        "crates/three/src/main.rs": "",
        "crates/three/src/bin/tool.rs": "",
    }
    inventory = build_inventory(tmp_path, _write(tmp_path, files))
    three = next(m for m in inventory["modules"] if m["id"] == "crates/three")
    assert three["allowed_dependencies"] == ["crates/one"]
    assert three["public_interface"] == ["bin:three", "bin:tool"]


def test_a_tracked_but_deleted_file_is_skipped(tmp_path: Path) -> None:
    tracked = _write(tmp_path, _FILES) + ["src/beadhive/gone.py"]
    inventory = build_inventory(tmp_path, tracked)
    assert module_for_path("src/beadhive/gone.py", inventory) == "root-flat"


def test_build_fails_on_an_unowned_path(tmp_path: Path) -> None:
    # a package directory without pyproject.toml is no module, so its source is unowned
    tracked = _write(tmp_path, {**_FILES, "packages/orphan/src/orphan/x.py": ""})
    with pytest.raises(InventoryError, match="unowned.*packages/orphan/src/orphan/x.py"):
        build_inventory(tmp_path, tracked)


def test_totality_check_fails_on_an_unowned_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git_tree(tmp_path, {**_FILES, "packages/orphan/src/orphan/x.py": ""})
    monkeypatch.setattr(SCRIPT_MODULE, "ROOT", tmp_path)
    monkeypatch.setattr(SCRIPT_MODULE, "TARGET", tmp_path / ".bh" / "generated" / "m.json")
    for argv in (["--check"], []):
        with pytest.raises(SystemExit) as failed:
            SCRIPT_MODULE.main(argv)
        assert failed.value.code == 2


def test_ambiguity_is_reported_for_overlapping_globs() -> None:
    from beadhive import module_inventory

    document = {
        "modules": [
            {"id": "a", "owned_paths": ["src/**"]},
            {"id": "b", "owned_paths": ["src/x.py"]},
        ]
    }
    assert module_inventory.ambiguous_paths(["src/x.py"], document) == ["src/x.py"]


def test_capability_rules_match_the_import_boundary_checker() -> None:
    from beadhive import module_inventory

    spec = importlib.util.spec_from_file_location(
        "check_import_boundaries", ROOT / "scripts" / "check_import_boundaries.py"
    )
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = checker  # dataclasses resolve their module through sys.modules
    try:
        spec.loader.exec_module(checker)
    finally:
        del sys.modules[spec.name]
    assert module_inventory.LEAF_CAPABILITIES == checker._LEAF_MODULES
    assert dict(module_inventory.CAPABILITY_EXCLUSIONS) == dict(checker._CONSUMER_EXCLUSIONS)


def test_new_file_in_an_existing_module_does_not_drift_but_a_new_module_does(
    tmp_path: Path,
) -> None:
    tracked = _write(tmp_path, _FILES)
    before = render(build_inventory(tmp_path, tracked))
    tracked += _write(
        tmp_path,
        {
            "src/beadhive/modules/cap/domain/more.py": "",
            "crates/one/src/extra.rs": "",
            "packages/beadhive-lib/src/beadhive_lib/extra.py": "",
        },
    )
    assert render(build_inventory(tmp_path, tracked)) == before
    tracked += _write(tmp_path, {"src/beadhive/modules/newcap/__init__.py": ""})
    assert render(build_inventory(tmp_path, tracked)) != before


def _git_tree(root: Path, files: dict[str, str]) -> None:
    _write(root, files)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)


@pytest.mark.reads_repo(paths=["docs/design/module-inventory-v1.schema.json"])
def test_totality_check_needs_no_written_file_and_the_render_writes_the_gitignored_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git_tree(tmp_path, _FILES)
    target = tmp_path / ".bh" / "generated" / "module-inventory-v1.json"
    monkeypatch.setattr(SCRIPT_MODULE, "ROOT", tmp_path)
    monkeypatch.setattr(SCRIPT_MODULE, "TARGET", target)

    assert SCRIPT_MODULE.main(["--check"]) == 0
    assert not target.exists()

    _write(tmp_path, {"src/beadhive/modules/another/__init__.py": ""})
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    assert SCRIPT_MODULE.main(["--check"]) == 0

    assert SCRIPT_MODULE.main([]) == 0
    assert target.read_text(encoding="utf-8") == SCRIPT_MODULE.rendered(tmp_path)
    explicit = tmp_path / "elsewhere" / "inventory.json"
    assert SCRIPT_MODULE.main(["--output", str(explicit)]) == 0
    assert explicit.read_text(encoding="utf-8") == target.read_text(encoding="utf-8")


@pytest.mark.reads_repo(paths=["docs/design/module-inventory-v1.schema.json"])
def test_totality_check_fails_on_a_schema_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git_tree(tmp_path, _FILES)
    monkeypatch.setattr(SCRIPT_MODULE, "ROOT", tmp_path)
    monkeypatch.setattr(SCRIPT_MODULE, "rendered", lambda: '{"format_version": 1}\n')
    with pytest.raises(SystemExit) as invalid:
        SCRIPT_MODULE.main(["--check"])
    assert invalid.value.code == 2


@pytest.mark.reads_repo(paths=["justfile"])
def test_totality_check_is_wired_into_the_architecture_contracts_recipe() -> None:
    justfile = (ROOT / "justfile").read_text(encoding="utf-8")
    structural = justfile.split("architecture-structural-check:\n", 1)[1].split("\n\n", 1)[0]
    assert "scripts/render_module_inventory.py --check" in structural
    assert "attest-architecture-contracts:\n    just architecture-structural-check" in justfile


@pytest.mark.reads_repo(paths=["justfile"])
@pytest.mark.parametrize("recipe", ["attest-packages", "attest-rust", "attest-root-composition"])
def test_totality_check_also_guards_the_packages_rust_and_root_composition_keys(
    recipe: str,
) -> None:
    justfile = (ROOT / "justfile").read_text(encoding="utf-8")
    body = justfile.split(f"\n{recipe}:\n", 1)[1].split("\n\n", 1)[0]
    assert "uv run python scripts/render_module_inventory.py --check" in body
