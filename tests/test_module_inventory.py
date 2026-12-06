"""Module inventory: byte-for-byte generation, total unique ownership, helper and drift check."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import textwrap
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from beadhive.module_inventory import (
    KINDS,
    ambiguous_paths,
    build_inventory,
    glob_matches,
    module_for_path,
    render,
    unowned_paths,
)

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT = ROOT / "docs" / "design" / "module-inventory-v1.json"
SCHEMA = ROOT / "docs" / "design" / "module-inventory-v1.schema.json"
SCRIPT = ROOT / "scripts" / "render_module_inventory.py"
_SPEC = importlib.util.spec_from_file_location("render_module_inventory", SCRIPT)
assert _SPEC and _SPEC.loader
SCRIPT_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(SCRIPT_MODULE)


def _tracked() -> list[str]:
    return SCRIPT_MODULE.tracked_files(ROOT)


def test_checked_inventory_is_reproduced_byte_for_byte_and_schema_valid() -> None:
    text = render(build_inventory(ROOT, _tracked()))
    assert text == render(build_inventory(ROOT, _tracked()))
    assert ARTIFACT.read_text(encoding="utf-8") == text
    Draft202012Validator(json.loads(SCHEMA.read_text())).validate(json.loads(text))


def test_every_tracked_source_file_maps_to_exactly_one_module() -> None:
    inventory = json.loads(ARTIFACT.read_text(encoding="utf-8"))
    tracked = _tracked()
    assert unowned_paths(tracked, inventory) == []
    assert ambiguous_paths(tracked, inventory) == []
    sources = [p for p in tracked if p.startswith(("src/", "packages/", "crates/"))]
    for path in (p for p in sources if p.endswith((".py", ".rs"))):
        assert module_for_path(path, inventory) is not None, path


def test_inventory_covers_every_kind_but_ids_are_unique() -> None:
    modules = json.loads(ARTIFACT.read_text(encoding="utf-8"))["modules"]
    assert len({m["id"] for m in modules}) == len(modules)
    assert {m["kind"] for m in modules} == set(KINDS)
    ids = {m["id"] for m in modules}
    assert all(set(m["allowed_dependencies"]) <= ids for m in modules)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/beadhive/cli.py", "root-flat"),
        ("src/beadhive/runtime/manager.py", "root-flat"),
        ("src/beadhive/modules/config/domain/x.py", "modules/config"),
        ("src/beadhive/kernel/plugins/contracts.py", "kernel/plugins"),
        ("src/beadhive/adapters/impact_git.py", "adapters/impact_git"),
        ("src/beadhive/bootstrap/cli.py", "bootstrap"),
        ("packages/beadhive-core/src/beadhive_core/__init__.py", "packages/beadhive-core"),
        ("crates/beadhive/src/main.rs", "crates/beadhive"),
        ("tests/test_cli.py", None),
        ("docs/design/module-inventory-v1.json", None),
    ],
)
def test_module_for_path_on_the_checked_inventory(path: str, expected: str | None) -> None:
    assert module_for_path(path, json.loads(ARTIFACT.read_text(encoding="utf-8"))) == expected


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


def test_drift_check_fails_when_stale_and_passes_after_regeneration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git_tree(tmp_path, _FILES)
    target = tmp_path / "docs" / "design" / "module-inventory-v1.json"
    monkeypatch.setattr(SCRIPT_MODULE, "ROOT", tmp_path)
    monkeypatch.setattr(SCRIPT_MODULE, "TARGET", target)

    with pytest.raises(SystemExit) as missing:
        SCRIPT_MODULE.main(["--check"])
    assert missing.value.code == 2

    assert SCRIPT_MODULE.main([]) == 0
    assert SCRIPT_MODULE.main(["--check"]) == 0

    _write(tmp_path, {"src/beadhive/modules/another/__init__.py": ""})
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    with pytest.raises(SystemExit) as stale:
        SCRIPT_MODULE.main(["--check"])
    assert stale.value.code == 2

    assert SCRIPT_MODULE.main([]) == 0
    assert SCRIPT_MODULE.main(["--check"]) == 0


def test_drift_check_is_wired_into_the_architecture_contracts_recipe() -> None:
    justfile = (ROOT / "justfile").read_text(encoding="utf-8")
    structural = justfile.split("architecture-structural-check:\n", 1)[1].split("\n\n", 1)[0]
    assert "scripts/render_module_inventory.py --check" in structural
    assert "attest-architecture-contracts:\n    just architecture-structural-check" in justfile
