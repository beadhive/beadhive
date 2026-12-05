"""Executable boundaries for the four installed transport composition roots."""

from __future__ import annotations

import ast
import importlib
import json
import os
import sys
import tomllib
from pathlib import Path

import pytest

from beadhive import operation_catalog
from beadhive.kernel import operations
from beadhive.transport_inventory import document, registration_drift, validate_registration_drift
from harness.shared_build import build_count, build_once

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "beadhive"

ROOTS = {
    "cli": ("bh", "beadhive.bootstrap.cli:main"),
    "mcp": ("bh-mcp", "beadhive.bootstrap.mcp:main"),
    "operator-api": ("bh-host-daemon", "beadhive.bootstrap.host:main"),
    "gateway": ("beadhive-frame-bridge", "beadhive.bootstrap.frame_bridge:main"),
}


def _module_path(module: str) -> Path:
    return SOURCE.parent / Path(*module.split(".")).with_suffix(".py")


def test_installed_transport_entrypoints_are_thin_bootstrap_modules() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    # `beadlog` is the vendored BeadHive-free library's own CLI (bh-7br2h), not a transport root.
    assert project["project"]["scripts"] == {
        **{script: target for script, target in (spec for spec in ROOTS.values())},
        "beadlog": "beadlog_sources.cli:main",
    }

    for _surface, (_script, target) in ROOTS.items():
        module, callable_name = target.split(":", 1)
        source = _module_path(module).read_text()
        tree = ast.parse(source)
        assert callable(getattr(importlib.import_module(module), callable_name))
        assert sum(isinstance(node, ast.ClassDef) for node in tree.body) == 0
        assert (
            sum(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) for node in tree.body)
            == 1
        )
        assert len(source.splitlines()) <= 40


@pytest.mark.parametrize("module", ["beadhive.bootstrap.host", "beadhive.bootstrap.frame_bridge"])
def test_daemon_help_exits_before_startup(module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    root = importlib.import_module(module)
    target = root.host_daemon_entrypoint if module.endswith("host") else root.frame_bridge_runtime
    monkeypatch.setattr(sys, "argv", [module, "--help"])
    monkeypatch.setattr(target, "main", lambda: pytest.fail("--help started the daemon"))
    with pytest.raises(SystemExit) as exc:
        root.main()
    assert exc.value.code == 0


@pytest.mark.parametrize("module", ["beadhive.bootstrap.host", "beadhive.bootstrap.frame_bridge"])
def test_daemon_entrypoint_preserves_flagless_start_and_rejects_unknown_flags(
    module: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = importlib.import_module(module)
    target = root.host_daemon_entrypoint if module.endswith("host") else root.frame_bridge_runtime
    starts: list[bool] = []
    monkeypatch.setattr(target, "main", lambda: starts.append(True))
    monkeypatch.setattr(sys, "argv", [module])
    root.main()
    assert starts == [True]
    monkeypatch.setattr(sys, "argv", [module, "--unknown"])
    with pytest.raises(SystemExit) as exc:
        root.main()
    assert exc.value.code == 2
    assert starts == [True]


def test_production_code_never_depends_back_on_bootstrap() -> None:
    offenders: list[str] = []
    # `python -m beadhive` is itself a process root, the one the Rust `bh` runs (ADR A12): it may
    # name bootstrap, and nothing else (below), so nothing can depend on it in turn.
    main = SOURCE / "__main__.py"
    for path in SOURCE.rglob("*.py"):
        if "bootstrap" in path.relative_to(SOURCE).parts or path == main:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            if any(name.startswith("beadhive.bootstrap") for name in names):
                offenders.append(path.relative_to(ROOT).as_posix())
    assert offenders == []

    main_imports = {
        node.module
        for node in ast.walk(ast.parse(main.read_text(), filename=str(main)))
        if isinstance(node, ast.ImportFrom) and node.module != "__future__"
    }
    assert main_imports == {"beadhive.bootstrap", "beadhive.bootstrap.cli"}
    assert not any(isinstance(n, ast.Import) for n in ast.walk(ast.parse(main.read_text())))


def test_kernel_operation_catalog_is_the_compatibility_identity() -> None:
    assert operation_catalog is operations
    assert operation_catalog.OperationSpec is operations.OperationSpec
    assert operation_catalog.operations is operations.operations

    for relative in (
        "adapters/cli/declarations.py",
        "adapters/cli/projection.py",
        "adapters/cli/tree.py",
        "mcp.py",
        "transport_inventory.py",
    ):
        tree = ast.parse((SOURCE / relative).read_text())
        imported_modules = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        }
        imported_modules.update(
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        )
        assert "operation_catalog" not in imported_modules


def test_checked_inventory_names_every_installed_composition_root() -> None:
    roots = document()["composition_roots"]
    assert {
        row["surface"]: (row["console_script"], f"{row['module']}:{row['callable']}")
        for row in roots
    } == {surface: spec for surface, spec in ROOTS.items()}
    assert all(row["responsibility"] == "composition-and-process-lifecycle-only" for row in roots)
    assert all(row["registration_drift_test"] for row in roots)
    for row in roots:
        assert "tests/test_transport_composition_roots.py" in row["test_closure"]
        if row["surface"] in {"gateway", "operator-api"}:
            assert "tests/test_transport_inventory.py" in row["test_closure"]


COMPOSITION_BUILD = "transport-composition-evidence"


def _render_under_failing_git(fake_bin: Path) -> str:
    fake_git = fake_bin / "git"
    fake_git.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    fake_git.chmod(0o755)
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from scripts import render_transport_composition_evidence as composition_evidence_script

        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")
            return composition_evidence_script.render()
    finally:
        sys.path.remove(str(ROOT / "scripts"))


@pytest.fixture(scope="session")
def composition_evidence(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """Render the live evidence once per RUN, in-process, with a failing ``git`` first on PATH.

    Rendering succeeding under the failing ``git`` proves the evidence needs no unreachable git
    object; ``render()`` is the same live semantic validation ``--check`` performs. The render is
    shared across xdist workers through ``build_once``; each test gets a private parsed copy.
    """
    fake_bin = tmp_path_factory.mktemp("failing-git")
    return json.loads(
        build_once(tmp_path_factory, COMPOSITION_BUILD, lambda: _render_under_failing_git(fake_bin))
    )


def test_live_composition_evidence_is_current_and_closes_every_root(composition_evidence) -> None:
    evidence = composition_evidence
    assert evidence["format_version"] == 1
    assert evidence["validation_cadence"] == "strict"
    assert evidence["artifact_drift_gate"] == "just transport-artifact-check"
    assert {row["surface"] for row in evidence["roots"]} == set(ROOTS)
    for row in evidence["roots"]:
        drift = row["registration_drift"]
        assert drift["matches"] is True
        assert drift["delta"] == 0
        assert drift["additions"] == []
        assert drift["removals"] == []
        assert drift["declared"] == drift["observed"]
        assert drift["declared_count"] == drift["observed_count"] == len(drift["declared"])
        exclusions = drift["comparison"]["excluded_declarations"]
        if row["surface"] == "operator-api":
            assert exclusions == ["OPTIONS *"]
            assert drift["comparison"]["projection_declaration_count"] == 16
            assert "OpenAPI" in drift["comparison"]["exclusion_reason"]
        else:
            assert exclusions == []
            assert drift["comparison"]["projection_declaration_count"] == len(drift["declared"])
    assert all(not row["current_shape"]["cycle_member"] for row in evidence["roots"])


def test_live_composition_evidence_does_not_require_an_unreachable_git_object(
    composition_evidence, tmp_path_factory
) -> None:
    # The shared render ran with a failing ``git`` first on PATH and still succeeded, and it was
    # built exactly once for the whole run.
    assert composition_evidence["roots"]
    assert build_count(tmp_path_factory, COMPOSITION_BUILD) == 1


@pytest.mark.parametrize("surface", ROOTS)
@pytest.mark.parametrize("mutation", ["addition", "removal"])
def test_registration_drift_validation_rejects_additions_and_removals(
    surface: str, mutation: str
) -> None:
    declared = frozenset({"one", "two"})
    observed = (
        frozenset({"one", "two", "undeclared"}) if mutation == "addition" else frozenset({"one"})
    )
    drift = registration_drift(surface, declared, observed)

    assert drift["delta"] == 1
    with pytest.raises(RuntimeError, match=rf"{surface} registration drift"):
        validate_registration_drift(drift)
