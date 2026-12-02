"""``beadhive-plugin-sdk`` stays stdlib-only: no third-party import, never ``beadhive``."""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path

import beadhive_plugin_sdk

PACKAGE = Path(__file__).resolve().parents[1]
SOURCE = PACKAGE / "src" / "beadhive_plugin_sdk"


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "import_module":
            raise AssertionError(f"{path.name}: dynamic imports are not part of this package")
    return roots


def test_the_package_imports_only_the_standard_library_and_itself() -> None:
    sources = sorted(SOURCE.rglob("*.py"))
    assert sources
    allowed = set(sys.stdlib_module_names) | {"beadhive_plugin_sdk"}
    for path in sources:
        assert _imported_roots(path) <= allowed, (path.name, _imported_roots(path) - allowed)


def test_the_distribution_declares_no_dependency() -> None:
    project = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["dependencies"] == []
    assert project["name"] == "beadhive-plugin-sdk"


def test_the_public_surface_is_what_a_plugin_author_needs() -> None:
    assert set(beadhive_plugin_sdk.__all__) == {
        "HostCallError",
        "PluginServer",
        "PortSpec",
        "ReadRequest",
        "ServedMethods",
        "ServedPort",
        "serve_stdio",
    }
    for name in beadhive_plugin_sdk.__all__:
        assert hasattr(beadhive_plugin_sdk, name)
