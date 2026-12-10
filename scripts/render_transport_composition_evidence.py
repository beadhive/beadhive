#!/usr/bin/env python3
"""Render live evidence for the installed transport composition roots.

Every mode renders under a failing ``git`` (the evidence must never need a reachable git object)
and validates the pinned fields of the document, so ``--check`` fails closed on either fault.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import Any

# Bare sibling import for `python scripts/render_transport_composition_evidence.py`
# (scripts/ on sys.path, not repo root); Pants can't infer it since the module lives under
# the `scripts.` namespace. The real edge is declared explicitly in scripts/BUILD.
from check_import_boundaries import (
    _cyclic_edges,  # pants: no-infer-dep
    _strong_components,  # pants: no-infer-dep
    collect_imports,  # pants: no-infer-dep
)

from beadhive.plugins import projected_cli_commands
from beadhive.transport_inventory import (
    composition_roots,
    projections,
    registration_drift,
    validate_registration_drift,
)

ROOT = Path(__file__).resolve().parents[1]
REGISTRATION_OBSERVATION = {
    "cli": "live Typer command tree",
    "gateway": "live Starlette route table",
    "mcp": "live FastMCP tools, resources, and resource templates",
    "operator-api": "live Starlette route table",
}

# Pinned fields of the evidence document, checked by ``validate_document``. They are literals on
# purpose: a drifted value in ``document()`` must not also move the expectation it is checked by.
PINNED_FORMAT_VERSION = 1
PINNED_VALIDATION_CADENCE = "strict"
PINNED_ARTIFACT_DRIFT_GATE = "just transport-artifact-check"
PINNED_ROOT_SURFACES = frozenset({"cli", "gateway", "mcp", "operator-api"})
PINNED_OPERATOR_API_EXCLUSIONS = ["OPTIONS *"]
PINNED_OPERATOR_API_PROJECTION_DECLARATIONS = 16
FAILING_GIT_EXIT = 99


@contextmanager
def failing_git() -> Iterator[None]:
    """Run the body with every ``git`` invocation failing.

    A shim that exits ``FAILING_GIT_EXIT`` shadows ``git`` on ``PATH``, and ``GIT_DIR`` names a
    directory that does not exist, so a ``git`` reached by absolute path cannot find a repository
    either. The environment is restored on exit.
    """
    saved = {name: os.environ.get(name) for name in ("PATH", "GIT_DIR")}
    with tempfile.TemporaryDirectory(prefix="failing-git-") as shim_dir:
        shim = Path(shim_dir) / "git"
        shim.write_text(f"#!/bin/sh\nexit {FAILING_GIT_EXIT}\n", encoding="utf-8")
        shim.chmod(0o755)
        os.environ["PATH"] = os.pathsep.join(filter(None, (shim_dir, saved["PATH"])))
        os.environ["GIT_DIR"] = str(Path(shim_dir) / "no-such-git-dir")
        try:
            yield
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


def _shape(source_root: Path, module: str) -> dict[str, Any]:
    modules, edges, _dynamic = collect_imports(source_root)
    path = modules[module]
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    direct = sorted(
        {
            edge.imported_module
            for edge in edges
            if edge.importer == module
            and edge.imported_module != module
            and edge.imported_module.startswith("beadhive")
        }
    )
    components = _strong_components(modules, edges)
    component = next((sorted(row) for row in components if module in row), [])
    _all_components, cyclic_edges = _cyclic_edges(modules, edges)
    touching = [
        f"{edge.importer}->{edge.imported_module}"
        for edge in cyclic_edges
        if edge.importer == module or edge.imported_module == module
    ]
    return {
        "module": module,
        "physical_lines": len(source.splitlines()),
        "nonblank_lines": sum(bool(line.strip()) for line in source.splitlines()),
        "top_level_functions": sum(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) for node in tree.body
        ),
        "top_level_classes": sum(isinstance(node, ast.ClassDef) for node in tree.body),
        "direct_beadhive_dependencies": direct,
        "direct_beadhive_dependency_count": len(direct),
        "cycle_member": bool(component),
        "cycle_component": component,
        "cyclic_edges_touching_root": touching,
    }


def _route_inventory(routes: Any) -> set[str]:
    from starlette.routing import Route, WebSocketRoute

    result = {
        f"{method} {route.path}"
        for route in routes
        if isinstance(route, Route)
        for method in route.methods or ()
        if method != "HEAD"
    }
    result.update(
        f"WEBSOCKET {route.path}" for route in routes if isinstance(route, WebSocketRoute)
    )
    return result


@cache
def _declared_registration_sets() -> dict[str, frozenset[str]]:
    rows = projections()
    return {
        "cli": frozenset(
            (
                *(row.identifier for row in rows if row.surface == "cli"),
                *projected_cli_commands(),
            )
        ),
        "mcp": frozenset(
            f"tool {row.identifier}" if row.surface == "mcp-tool" else f"resource {row.identifier}"
            for row in rows
            if row.surface in {"mcp-tool", "mcp-resource"}
        ),
        "operator-api": frozenset(
            row.identifier
            for row in rows
            if row.surface == "operator-api" and row.identifier != "OPTIONS *"
        ),
        "gateway": frozenset(row.identifier for row in rows if row.surface == "gateway"),
    }


def _registration_comparison(surface: str, declared_count: int) -> dict[str, Any]:
    excluded = ["OPTIONS *"] if surface == "operator-api" else []
    reason = (
        "q0lol secure-network preflight is an OpenAPI contract extension, not a "
        "registered Starlette route"
        if excluded
        else None
    )
    return {
        "declared_source": (
            "checked transport projection inventory plus selected plugin manifests"
            if surface == "cli"
            else "checked transport projection inventory"
        ),
        "observed_source": REGISTRATION_OBSERVATION[surface],
        "projection_declaration_count": declared_count + len(excluded),
        "excluded_declarations": excluded,
        "exclusion_reason": reason,
    }


@cache
def _observed_registration_sets() -> dict[str, frozenset[str]]:
    from typer.main import get_command

    from beadhive import cli, frame_bridge, host_daemon, mcp, operator_api
    from beadhive.adapters.cli.declarations import GROUP_DEFAULT_COMMANDS

    def cli_inventory() -> frozenset[str]:
        found: set[str] = set()

        def walk(command: Any, path: tuple[str, ...] = ()) -> None:
            for name, child in command.commands.items():
                child_path = (*path, name)
                if getattr(child, "commands", None) is not None:
                    if " ".join(child_path) in GROUP_DEFAULT_COMMANDS:
                        found.add(" ".join(child_path))  # the group's default callback
                    walk(child, child_path)
                else:
                    found.add(" ".join(child_path))

        walk(get_command(cli.app))
        return frozenset(found)

    async def mcp_inventory() -> frozenset[str]:
        server = mcp.build_server()
        tools = await server.list_tools()
        resources = [*await server.list_resources(), *await server.list_resource_templates()]
        registrations = [*(f"tool {tool.name}" for tool in tools)]
        for resource in resources:
            identifier = getattr(resource, "uri", None) or resource.uri_template
            registrations.append(f"resource {identifier}")
        return frozenset(registrations)

    async def events(_request: Any) -> None:
        raise AssertionError("registration observation must not dispatch")

    operator = operator_api.OperatorAPI(
        sources=object(),
        feed=object(),
        host_id="evidence-host",
        instance_id="evidence-instance",
        ready=lambda: True,
        events=events,
        activity_publisher=lambda *_args: None,
        activity_max_body_bytes=1,
    )
    operator_app = host_daemon.build_application(
        runtime=host_daemon.DaemonRuntime(), routes=operator.routes()
    )
    gateway_app = frame_bridge.build_development_frame_bridge_application(
        config=frame_bridge.DevelopmentFrameBridgeConfig(
            issuer=frame_bridge.DEVELOPMENT_ISSUER,
            audience="beadhive-gateway-dev",
            app_origin="https://app-dev.beadhive.cloud",
            gateway_origin="https://gateway-dev.beadhive.cloud",
        ),
        verifier=object(),
        registry=frame_bridge.DevelopmentInstanceRegistry(instances={}),
    )
    return {
        "cli": cli_inventory(),
        "mcp": asyncio.run(mcp_inventory()),
        "operator-api": frozenset(_route_inventory(operator_app.routes)),
        "gateway": frozenset(_route_inventory(gateway_app.routes)),
    }


def validate_document(evidence: dict[str, Any]) -> None:
    """Fail closed when the evidence drifts from its pinned fields."""

    problems: list[str] = []

    def expect(condition: bool, problem: str) -> None:
        if not condition:
            problems.append(problem)

    expect(
        evidence.get("format_version") == PINNED_FORMAT_VERSION,
        f"format_version is {evidence.get('format_version')!r}, not {PINNED_FORMAT_VERSION!r}",
    )
    expect(
        evidence.get("validation_cadence") == PINNED_VALIDATION_CADENCE,
        f"validation_cadence is {evidence.get('validation_cadence')!r}, "
        f"not {PINNED_VALIDATION_CADENCE!r}",
    )
    expect(
        evidence.get("artifact_drift_gate") == PINNED_ARTIFACT_DRIFT_GATE,
        f"artifact_drift_gate is {evidence.get('artifact_drift_gate')!r}, "
        f"not {PINNED_ARTIFACT_DRIFT_GATE!r}",
    )
    roots = evidence.get("roots") or []
    surfaces = [row.get("surface") for row in roots]
    expect(
        sorted(surfaces) == sorted(PINNED_ROOT_SURFACES),
        f"root surfaces are {sorted(map(str, surfaces))}, not {sorted(PINNED_ROOT_SURFACES)}",
    )
    for row in roots:
        surface = row.get("surface")
        drift = row.get("registration_drift") or {}
        comparison = drift.get("comparison") or {}
        declared = drift.get("declared")
        expect(
            drift.get("matches") is True
            and drift.get("delta") == 0
            and drift.get("additions") == []
            and drift.get("removals") == []
            and declared == drift.get("observed")
            and isinstance(declared, list)
            and drift.get("declared_count") == drift.get("observed_count") == len(declared),
            f"{surface}: registration drift does not match exactly",
        )
        exclusions = comparison.get("excluded_declarations")
        count = comparison.get("projection_declaration_count")
        if surface == "operator-api":
            expect(
                exclusions == PINNED_OPERATOR_API_EXCLUSIONS,
                f"operator-api: excluded_declarations is {exclusions!r}, "
                f"not {PINNED_OPERATOR_API_EXCLUSIONS!r}",
            )
            expect(
                count == PINNED_OPERATOR_API_PROJECTION_DECLARATIONS,
                f"operator-api: projection_declaration_count is {count!r}, "
                f"not {PINNED_OPERATOR_API_PROJECTION_DECLARATIONS!r}",
            )
            expect(
                "OpenAPI" in (comparison.get("exclusion_reason") or ""),
                "operator-api: exclusion_reason does not name the OpenAPI contract extension",
            )
        else:
            expect(exclusions == [], f"{surface}: excluded_declarations is {exclusions!r}, not []")
            expect(
                isinstance(declared, list) and count == len(declared),
                f"{surface}: projection_declaration_count {count!r} is not the declared count",
            )
        expect(
            (row.get("current_shape") or {}).get("cycle_member") is False,
            f"{surface}: composition root is an import-cycle member",
        )
    if problems:
        raise RuntimeError(
            "transport composition evidence failed validation:\n  - " + "\n  - ".join(problems)
        )


def document() -> dict[str, Any]:
    current_source = ROOT / "src"
    declared = _declared_registration_sets()
    observed = _observed_registration_sets()
    roots = []
    for root in composition_roots():
        drift = registration_drift(root.surface, declared[root.surface], observed[root.surface])
        validate_registration_drift(drift)
        roots.append(
            {
                "surface": root.surface,
                "current_shape": _shape(current_source, root.module),
                "test_closure": list(root.test_closure),
                "registration_drift": drift
                | {
                    "comparison": _registration_comparison(
                        root.surface, len(declared[root.surface])
                    ),
                    "runtime_proof": root.registration_drift_test,
                },
            }
        )
    modules, edges, _dynamic = collect_imports(current_source)
    components, cyclic_edges = _cyclic_edges(modules, edges)
    evidence = {
        "format_version": 1,
        "bead": "bh-3qkmk.5",
        "validation_cadence": "strict",
        "north_star": (
            "installed bootstrap depends outward-to-inward on transport adapters and the "
            "canonical operation kernel; reusable production code never imports bootstrap"
        ),
        "invariants": [
            "catalog operation identity and transport eligibility are unchanged",
            "CLI and MCP stdio remain independent of daemon and gateway availability",
            (
                "bh-q0lol retains daemon authentication, streaming, sessions, OpenAPI runtime, "
                "and supervision"
            ),
            (
                "gateway wire, authentication, admission, rate-limit, status, and streaming "
                "policy remain gateway-owned"
            ),
        ],
        "non_goals": [
            "move legacy compatibility handler bodies",
            "change public transport behavior or wire contracts",
            "replace daemon or Frame Bridge runtime ownership",
            "graduate a selective merge gate",
        ],
        "current_graph": {
            "python_files": len(modules),
            "import_edges": len(edges),
            "cyclic_components": len(components),
            "cyclic_edges": len(cyclic_edges),
        },
        "roots": roots,
        "artifact_drift_gate": "just transport-artifact-check",
        "full_gate": "bh work check bh-3qkmk.5",
    }
    validate_document(evidence)
    return evidence


def render() -> str:
    return json.dumps(document(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="render and validate the live evidence under a failing git; write nothing",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    with failing_git():
        rendered = render()
    if args.check:
        # ``document()`` performs the live semantic validation (registration drift plus the
        # pinned fields) and ``failing_git`` proves it needs no git object. Runtime reports are
        # optional diagnostics, so check mode does not depend on a stored generated artifact.
        return 0
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
