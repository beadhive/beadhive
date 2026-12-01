from __future__ import annotations

import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "check_declared_dependencies.py"
SPEC = importlib.util.spec_from_file_location("check_declared_dependencies", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

ROOT = Path(__file__).parents[1]
# bh-g999e7: imported directly by shipped code, formerly resolved only through fastmcp's graph.
FORMERLY_TRANSITIVE = ("pyyaml", "platformdirs", "mcp", "pydantic", "pydantic-core")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _tree(root: Path, deps: str, source: str) -> None:
    _write(
        root / "pyproject.toml",
        f'[project]\nname = "demo"\ndependencies = [{deps}]\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/demo"]\n',
    )
    _write(root / "src" / "demo" / "__init__.py", source)


def test_real_repository_declares_every_imported_third_party_module() -> None:
    assert MODULE.check(ROOT) == []


def test_root_declares_the_five_formerly_transitive_modules_with_a_floor() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = {MODULE._req_name(r): r for r in project["dependencies"]}
    for name in FORMERLY_TRANSITIVE:
        assert name in declared, f"{name} must be a direct dependency"
        assert any(op in declared[name] for op in (">=", "==")), f"{name} needs a floor"


def test_planted_undeclared_import_fails(tmp_path: Path) -> None:
    _tree(tmp_path, '"typer>=0.12"', "import requests_toolbelt_not_declared_anywhere\n")
    violations = MODULE.check(tmp_path)
    assert [v.module for v in violations] == ["requests_toolbelt_not_declared_anywhere"]
    assert violations[0].line == 1


def test_lazy_function_level_import_is_checked(tmp_path: Path) -> None:
    _tree(tmp_path, "", "def f():\n    import some_lazy_thing\n")
    assert [v.module for v in MODULE.check(tmp_path)] == ["some_lazy_thing"]


def test_stdlib_relative_and_declared_imports_pass(tmp_path: Path) -> None:
    _tree(
        tmp_path, '"PyYAML>=6"', "import os\nimport yaml\nfrom . import sibling\nfrom .x import y\n"
    )
    assert MODULE.check(tmp_path) == []


def test_extra_declaration_covers_a_lazy_import(tmp_path: Path) -> None:
    _tree(tmp_path, "", "import yaml\n")
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8") + '[project.optional-dependencies]\nx = ["pyyaml"]\n',
        encoding="utf-8",
    )
    assert MODULE.check(tmp_path) == []


@pytest.mark.parametrize("declared", ["pydantic-settings>=2.11"])
def test_a_sibling_distribution_does_not_declare_pydantic(tmp_path: Path, declared: str) -> None:
    _tree(tmp_path, f'"{declared}"', "import pydantic\n")
    assert [v.module for v in MODULE.check(tmp_path)] == ["pydantic"]


def test_main_exits_nonzero_on_a_violation(monkeypatch, capsys) -> None:
    monkeypatch.setattr(MODULE, "check", lambda: [MODULE.Violation("a.py", 3, "zzz", "demo")])
    assert MODULE.main() == 1
    assert "a.py:3" in capsys.readouterr().err
