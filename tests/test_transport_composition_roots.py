"""Executable boundaries for the four installed transport composition roots."""

from __future__ import annotations

import ast
import importlib
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from beadhive import operation_catalog
from beadhive.kernel import operations
from beadhive.transport_inventory import document, registration_drift, validate_registration_drift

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


@pytest.mark.reads_repo(paths=["pyproject.toml", "src/beadhive/bootstrap/**"])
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


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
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


@pytest.mark.reads_repo(
    paths=[
        "src/beadhive/adapters/cli/**",
        "src/beadhive/mcp.py",
        "src/beadhive/transport_inventory.py",
    ]
)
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


@pytest.fixture(scope="module")
def evidence_script():
    """The composition-evidence script that ``architecture-structural-check`` runs with --check.

    It imports a scripts/ sibling by bare name, so scripts/ goes on ``sys.path`` for the import.
    """
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from scripts import render_transport_composition_evidence
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    return render_transport_composition_evidence


def _evidence_root(surface: str) -> dict:
    declared = ["one", "two"]
    excluded = ["OPTIONS *"] if surface == "operator-api" else []
    return {
        "surface": surface,
        "current_shape": {"cycle_member": False},
        "registration_drift": {
            "surface": surface,
            "declared": declared,
            "observed": list(declared),
            "declared_count": 2,
            "observed_count": 2,
            "additions": [],
            "removals": [],
            "delta": 0,
            "matches": True,
            "comparison": {
                "excluded_declarations": excluded,
                "projection_declaration_count": 16 if excluded else 2,
                "exclusion_reason": "an OpenAPI contract extension" if excluded else None,
            },
        },
    }


def _valid_evidence() -> dict:
    return {
        "format_version": 1,
        "validation_cadence": "strict",
        "artifact_drift_gate": "just transport-artifact-check",
        "roots": [_evidence_root(surface) for surface in ROOTS],
    }


def _root(evidence: dict, surface: str) -> dict:
    return next(row for row in evidence["roots"] if row["surface"] == surface)


def _drift(evidence: dict, surface: str) -> dict:
    return _root(evidence, surface)["registration_drift"]


EVIDENCE_MUTATIONS = {
    "format-version": lambda e: e.update(format_version=2),
    "lenient-cadence": lambda e: e.update(validation_cadence="lenient"),
    "renamed-drift-gate": lambda e: e.update(artifact_drift_gate="just architecture-check"),
    "missing-root": lambda e: e["roots"].remove(_root(e, "gateway")),
    "extra-root": lambda e: e["roots"].append(_evidence_root("websocket")),
    "registration-drift": lambda e: _drift(e, "mcp").update(
        additions=["three"], observed=["one", "three", "two"], delta=1, matches=False
    ),
    "operator-api-exclusion-dropped": lambda e: _drift(e, "operator-api")["comparison"].update(
        excluded_declarations=[]
    ),
    "operator-api-count": lambda e: _drift(e, "operator-api")["comparison"].update(
        projection_declaration_count=15
    ),
    "operator-api-reason": lambda e: _drift(e, "operator-api")["comparison"].update(
        exclusion_reason="unexplained"
    ),
    "cli-exclusion": lambda e: _drift(e, "cli")["comparison"].update(excluded_declarations=["one"]),
    "cycle-member": lambda e: _root(e, "cli")["current_shape"].update(cycle_member=True),
}


def test_composition_evidence_validation_accepts_the_pinned_document(evidence_script) -> None:
    evidence_script.validate_document(_valid_evidence())


@pytest.mark.parametrize("mutation", EVIDENCE_MUTATIONS)
def test_composition_evidence_validation_rejects_pinned_field_drift(
    evidence_script, mutation: str
) -> None:
    # ``document()`` ends in ``validate_document``, so the recipe's ``--check`` fails on each of
    # these; this pins the validator itself, which the live render cannot exercise.
    evidence = _valid_evidence()
    EVIDENCE_MUTATIONS[mutation](evidence)
    with pytest.raises(RuntimeError, match="failed validation"):
        evidence_script.validate_document(evidence)


@pytest.mark.reads_repo(paths=["git:*"])
def test_check_renders_under_a_git_that_always_fails(
    evidence_script, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ``main`` (every mode, --check included) renders inside ``failing_git``: evidence that
    # needs a git object fails the recipe instead of passing on a developer checkout.
    real_git = shutil.which("git")
    assert real_git is not None
    monkeypatch.delenv("GIT_DIR", raising=False)
    path_before = os.environ["PATH"]
    with evidence_script.failing_git():
        on_path = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True)
        absolute = subprocess.run(
            [real_git, "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True
        )
    assert on_path.returncode == evidence_script.FAILING_GIT_EXIT
    assert absolute.returncode != 0
    assert os.environ["PATH"] == path_before
    assert "GIT_DIR" not in os.environ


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
