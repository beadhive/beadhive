"""Completeness and drift gates for every public transport projection."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator
from starlette.routing import Route, WebSocketRoute
from typer.testing import CliRunner

from beadhive import (
    cli,
    daemon_contract,
    frame_bridge,
    host_daemon,
    mcp,
    operation_catalog,
    operator_api,
)
from beadhive.transport_inventory import document, projections

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "docs" / "design" / "transport-projection-inventory-v1.schema.json"
RENDER = ROOT / "scripts" / "render_transport_inventory.py"


def _render_script():
    spec = importlib.util.spec_from_file_location("render_transport_inventory", RENDER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _route_inventory(routes) -> set[str]:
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


@pytest.mark.reads_repo(
    paths=[
        "docs/design/transport-projection-inventory-v1.schema.json",
        "scripts/render_transport_inventory.py",
    ]
)
def test_fresh_inventory_is_deterministic_and_schema_valid(tmp_path: Path) -> None:
    """The inventory is not committed (generated-artifacts ADR, Amendment 1): a fresh render
    must be deterministic and valid against the committed schema."""
    first = document()
    assert first == document()
    assert first["inventory_version"] == "1.5.0"
    output = tmp_path / "generated" / "transport-projection-inventory-v1.json"
    assert _render_script().main(["--output", str(output)]) == 0
    assert json.loads(output.read_text(encoding="utf-8")) == first
    schema = json.loads(SCHEMA.read_text())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(first)

    rows = first["projections"]
    keys = [(row["surface"], row["identifier"]) for row in rows]
    assert keys == sorted(keys)
    assert len(keys) == len(set(keys))


def test_generated_cli_and_mcp_inventory_exactly_covers_the_catalog() -> None:
    counts: dict[str, int] = {}
    for row in projections():
        counts[row.surface] = counts.get(row.surface, 0) + 1
    assert counts == {
        # + `outbox backfill-close` (bh-pr5ll), `send-approved` (bh-pc9rf), `reopen` (bh-ih484),
        # `work validation reindex` (bh-0qazu), `work delivery sweep` (bh-qwv0t),
        # `backfill decide` and `backfill view decisions` (bh-2sicb), `host release-check`
        # (bh-vw6x2), `hq publish-registration` (bh-8nla1l), six `host runtime` verbs
        # (bh-vukgy5), then `work close`, `hq why` and `hive frames` (bh-sfp9o, wire 2.42.0),
        # then `host runtime launcher-restore` (bh-luz16s) and `host runtime adopt` and
        # `unadopt` (bh-2x5kma, wire 2.43.0), then `work refresh` (bh-d7bncq, wire 2.44.0),
        # then `hive flush` (bh-kptl2v, wire 2.45.0), then `host quiesce on`, `off` and
        # `status` (bh-d1d87j, wire 2.47.0)
        "cli": 328,
        "gateway": 36,
        "mcp-resource": 21,
        "mcp-tool": 10,
        "operator-api": 16,
    }

    rows = {(row.surface, row.identifier): row for row in projections()}
    assert rows["cli", "host eligible"].operation == "host.eligible"
    catalog_rows = operation_catalog.operations()
    for operation in catalog_rows:
        if cli := operation.surfaces.get("cli"):
            assert rows["cli", cli["path"]].operation == operation.name
            for alias in cli["aliases"]:
                assert rows["cli", alias["path"]].operation == operation.name
        if mcp := operation.surfaces.get("mcp"):
            if tool := mcp.get("tool"):
                assert rows["mcp-tool", tool].operation == operation.name
            if resource := mcp.get("resource"):
                assert rows["mcp-resource", resource].operation == operation.name


def test_one_operation_meaning_has_promised_parity_and_explicit_transport_differences() -> None:
    catalog = {operation.name: operation for operation in operation_catalog.operations()}
    work_list = catalog["work.list"]
    rows = [
        row for row in projections() if row.operation == "work.list" or "work.list" in row.composes
    ]

    exact = next(row for row in rows if row.identifier == "work list")
    assert (exact.surface, exact.shape, exact.request_schema, exact.result_schema) == (
        "cli",
        "exact",
        "catalog:work.list#parameters",
        work_list.result_schema,
    )
    richer = next(
        row
        for row in rows
        if row.surface == "operator-api" and row.identifier.endswith("/work-items")
    )
    assert (richer.surface, richer.classification, richer.operation, richer.shape) == (
        "operator-api",
        "catalog-entry",
        "work.list",
        "richer",
    )
    composites = [row for row in rows if row.classification == "composite"]
    assert {(row.surface, row.shape, row.composes) for row in composites} == {
        ("operator-api", "coarser", ("work.list", "work.schedule")),
        ("gateway", "coarser", ("work.list", "work.schedule")),
    }
    assert {row.identifier for row in composites} == {
        "GET /api/v1/hives/{hive_id:path}/snapshot",
        "GET /api/v1/hives/{hive_id:path}/snapshot-with-work-items",
        "GET /v1/factories/{factory_id}/hives/{hive_id:path}/snapshot",
        "GET /v1/instances/{stage}/{slug}/experience",
        "GET /v1/instances/{stage}/{slug}/hives/{hive_id:path}/snapshot",
        "GET /v1/instances/{stage}/{slug}/snapshot",
    }
    for row in rows:
        contracts = {contract.operation: contract for contract in row.canonical_contracts}
        if row.surface in {"operator-api", "gateway"}:
            assert contracts["work.list"].result_schema == work_list.result_schema
            assert contracts["work.list"].privilege == work_list.privilege
            assert contracts["work.list"].side_effects == "none"


def test_operator_inventory_matches_runtime_routes_and_checked_openapi() -> None:
    async def events(_request):  # pragma: no cover - only its route declaration is inspected
        raise AssertionError("inventory must not dispatch")

    api = operator_api.OperatorAPI(
        sources=object(),
        feed=object(),
        host_id="host-test",
        instance_id="instance-test",
        ready=lambda: True,
        events=events,
        activity_publisher=lambda *_args: None,
        activity_max_body_bytes=1,
    )
    runtime = host_daemon.DaemonRuntime()
    app = host_daemon.build_application(runtime=runtime, routes=api.routes())
    actual = _route_inventory(app.routes)
    declared = {row.identifier for row in projections() if row.surface == "operator-api"}
    assert actual == {row for row in declared if row != "OPTIONS *"}

    openapi = operator_api.openapi_document()
    openapi_methods = {
        f"{'WEBSOCKET' if method == 'x-beadhive-websocket' else method.upper()} {path}"
        for path, path_item in openapi["paths"].items()
        for method in path_item
        if method in {"get", "post", "put", "patch", "delete", "x-beadhive-websocket"}
    }
    normalized_declared = {
        identifier.replace(":path}", "}") for identifier in declared if identifier != "OPTIONS *"
    }
    assert openapi_methods == normalized_declared
    assert openapi["x-beadhive-secure-network-preflight"]["method"] == "OPTIONS"

    def resolve(pointer: str):
        value = openapi
        for token in pointer.removeprefix("/").split("/"):
            value = value[token.replace("~1", "/").replace("~0", "~")]
        return value

    for row in projections():
        if row.surface != "operator-api":
            continue
        for reference in (row.request_schema, row.result_schema):
            if reference.startswith("openapi:beadhive-host-openapi-v1.json#"):
                assert resolve(reference.split("#", 1)[1]) is not None

        method, path = row.identifier.split(" ", 1)
        if method == "OPTIONS":
            continue
        operation_key = "x-beadhive-websocket" if method == "WEBSOCKET" else method.lower()
        operation = openapi["paths"][path.replace(":path}", "}")][operation_key]
        assert operation["x-beadhive-catalog-projection"] == {
            "classification": row.classification,
            "shape": row.shape,
            "canonicalContracts": [
                {
                    "operation": contract.operation,
                    "requestSchema": contract.request_schema,
                    "resultSchema": contract.result_schema,
                    "privilege": contract.privilege,
                    "sideEffects": contract.side_effects,
                }
                for contract in row.canonical_contracts
            ],
            "transportOwner": row.transport_owner,
            "transportPrivilege": row.privilege,
            "sideEffects": row.side_effects,
            "reason": row.reason,
        }


def test_gateway_inventory_matches_every_registered_runtime_route() -> None:
    config = frame_bridge.DevelopmentFrameBridgeConfig(
        issuer=frame_bridge.DEVELOPMENT_ISSUER,
        audience="beadhive-gateway-dev",
        app_origin="https://app-dev.beadhive.cloud",
        gateway_origin="https://gateway-dev.beadhive.cloud",
    )
    app = frame_bridge.build_development_frame_bridge_application(
        config=config,
        verifier=object(),
        registry=frame_bridge.DevelopmentInstanceRegistry(instances={}),
    )
    actual = _route_inventory(app.routes)
    declared = {row.identifier for row in projections() if row.surface == "gateway"}
    assert actual == declared


def test_classifications_are_closed_and_composites_preserve_application_policy() -> None:
    catalog = {operation.name: operation for operation in operation_catalog.operations()}
    for row in projections():
        assert row.request_schema
        assert row.result_schema
        assert row.privilege
        assert row.availability
        assert row.compatibility
        assert row.reason
        assert row.transport_owner
        if row.classification == "catalog-entry":
            assert row.operation in catalog
            assert not row.composes
        elif row.classification == "composite":
            assert row.operation is None or row.operation in catalog
            assert row.composes
            for component_name in row.composes:
                component = catalog[component_name]
                assert component.privilege != "privileged"
                assert not component.constraints["hq_write"]
                assert not component.constraints["secret_material"]
                assert not component.constraints["interactive"]
                if row.surface in {"operator-api", "gateway"}:
                    assert component.kind == "read-resource"
        else:
            assert row.operation is None
            assert not row.composes

        expected_contract_names = (
            ((row.operation,) if row.operation else row.composes)
            if row.surface in {"operator-api", "gateway"}
            else ()
        )
        assert tuple(contract.operation for contract in row.canonical_contracts) == tuple(
            expected_contract_names
        )
        for contract in row.canonical_contracts:
            operation = catalog[contract.operation]
            assert contract.request_schema == f"catalog:{operation.name}#parameters"
            assert contract.result_schema == operation.result_schema
            assert contract.privilege == operation.privilege
            assert contract.side_effects == (
                "none" if operation.kind == "read-resource" else "application-mutation"
            )

        if row.surface.startswith("mcp"):
            assert row.privilege != "privileged"
            assert row.prompts is False


def test_http_projection_shapes_and_non_catalog_ownership_are_explicit() -> None:
    rows = {(row.surface, row.identifier): row for row in projections()}

    assert rows["operator-api", "GET /api/v1/hives/{hive_id:path}/work-items"].shape == "richer"
    assert rows["gateway", "GET /v1/instances/{stage}/{slug}/snapshot"].shape == "coarser"
    assert rows["gateway", "GET /v1/instances/{stage}/{slug}/snapshot"].composes == (
        "work.list",
        "work.schedule",
    )

    exclusions = {
        (row.surface, row.identifier)
        for row in projections()
        if row.classification == "explicit-exclusion"
    }
    assert exclusions == {
        ("operator-api", "GET /api/v1/runs/{run_id}/activity"),
        ("operator-api", "POST /api/v1/runs/{run_id}/activity"),
        ("gateway", "POST /v1/instances/{stage}/{slug}/commands/refresh"),
    }
    assert all(
        row.transport_owner == "bh-q0lol" for row in projections() if row.surface == "operator-api"
    )
    assert all(
        row.transport_owner == "gateway-contract"
        for row in projections()
        if row.surface == "gateway"
    )


def test_operator_manifest_itself_is_exactly_inventoried() -> None:
    manifest = {f"{route.method} {route.path}" for route in daemon_contract.NON_MCP_ROUTES}
    declared = {
        row.identifier.replace(":path}", "}")
        for row in projections()
        if row.surface == "operator-api" and row.identifier != "OPTIONS *"
    }
    assert declared == manifest


def test_cli_and_stdio_mcp_do_not_compose_network_transports(monkeypatch) -> None:
    def network_transport_is_a_failure(*_args, **_kwargs):
        raise AssertionError("direct transports must not compose a daemon or gateway")

    monkeypatch.setattr(host_daemon, "build_application", network_transport_is_a_failure)
    monkeypatch.setattr(
        frame_bridge, "build_development_frame_bridge_application", network_transport_is_a_failure
    )

    cli_result = CliRunner().invoke(cli.app, ["--version"])
    assert cli_result.exit_code == 0

    async def discover_stdio() -> tuple[int, int]:
        async with Client(mcp.build_server()) as client:
            return len(await client.list_tools()), len(await client.list_resources()) + len(
                await client.list_resource_templates()
            )

    assert asyncio.run(discover_stdio()) == (10, 21)


def test_mcp_composite_declaration_fails_closed_on_unsafe_components(monkeypatch) -> None:
    monkeypatch.setattr(operation_catalog, "_MCP_COMPOSITES", {"hive.onboard": ("hq.push",)})
    with pytest.raises(ValueError, match="bypasses component policy.*hq.push"):
        operation_catalog.operations()
