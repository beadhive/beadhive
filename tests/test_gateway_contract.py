"""Deterministic catalog projection contract for the Frame Bridge Gateway wire surface."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from functools import cache
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from starlette.routing import Route

from beadhive import frame_bridge, gateway_contract, gateway_read


@cache
def _cached_baseline_document() -> dict[str, object]:
    """Generate the unmutated gateway document once per pytest worker process."""
    return gateway_contract.generate_document()


def _baseline_document() -> dict[str, object]:
    """Give a test an isolated copy of the worker's unmutated gateway document."""
    return deepcopy(_cached_baseline_document())


def _canonical_digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return f"sha256:{sha256(encoded).hexdigest()}"


def _compact_frame_snapshot(*, event_cursor: str | None = None) -> dict[str, object]:
    limits = {"maxBytes": 917_504, "maxWorkItems": 4_096}
    value: dict[str, object] = {
        "schemaVersion": 1,
        "revision": "sha256:" + "a" * 64,
        "generatedAt": 1724716800000,
        "projectionPolicy": "beadhive.snapshot-summary/v1",
        "limits": limits,
        "coverage": {
            "state": "complete",
            "generatedAt": 1724716800000,
            "eligible": 0,
            "returned": 0,
            "reason": None,
            "policy": "beadhive.snapshot-summary/v1",
            "sourceRevision": "sha256:" + "a" * 64,
            "limits": limits,
            "workItemRetrieval": {
                "contract": "beadhive.work-items/v1",
                "revision": "sha256:" + "a" * 64,
                "views": ["ready", "active", "blocked", "recent"],
                "maxPageItems": 200,
                "maxPageBytes": 917_504,
                "maxDetailBytes": 917_504,
            },
        },
        "workItems": [],
    }
    if event_cursor is not None:
        value["eventCursor"] = event_cursor
    return value


def _resolve_wire_schema(document: dict[str, object], reference: str) -> dict[str, object]:
    contract_id, fragment = reference.split("#", 1)
    contracts = {
        contract["$id"]: contract
        for contract in document["wireContracts"]  # type: ignore[index,union-attr]
    }
    assert fragment.startswith("/schemas/")
    schema_name = fragment.removeprefix("/schemas/")
    return contracts[contract_id]["schemas"][schema_name]  # type: ignore[index,return-value]


def _gateway_app():
    return frame_bridge.build_development_frame_bridge_application(
        config=frame_bridge.DevelopmentFrameBridgeConfig(
            issuer=frame_bridge.DEVELOPMENT_ISSUER,
            audience="beadhive-gateway-dev",
            app_origin="https://app-dev.beadhive.cloud",
            gateway_origin="https://gateway-dev.beadhive.cloud",
        ),
        verifier=object(),
        registry=frame_bridge.DevelopmentInstanceRegistry(instances={}),
    )


def _success_gateway_app():
    subject = "review-subject"

    class Verifier:
        def verify(self, encoded: str) -> str:
            assert encoded == "review-token"
            return subject

    async def snapshot():
        return _compact_frame_snapshot()

    async def online() -> bool:
        return True

    async def refresh(expected_revision: str, correlation_id: str):
        assert expected_revision == "sha256:" + "a" * 64
        assert correlation_id == "123e4567-e89b-42d3-a456-426614174000"
        return {"status": "completed", "revision": "sha256:" + "b" * 64}

    config = frame_bridge.DevelopmentFrameBridgeConfig(
        issuer=frame_bridge.DEVELOPMENT_ISSUER,
        audience="beadhive-gateway-dev",
        app_origin="https://app-dev.beadhive.cloud",
        gateway_origin="https://gateway-dev.beadhive.cloud",
    )
    registry = frame_bridge.DevelopmentInstanceRegistry(
        instances={
            frame_bridge.DEVELOPMENT_INSTANCE_ID: frame_bridge.RemoteInstance(
                display_name="Development demo",
                authorized_subjects=frozenset({subject}),
                snapshot=snapshot,
                online=online,
                refresh=refresh,
            )
        }
    )
    return frame_bridge.build_development_frame_bridge_application(
        config=config,
        verifier=Verifier(),
        registry=registry,
        read_source=gateway_read.load_packaged_development_source(
            authorized_subjects=frozenset({subject})
        ),
    )


def _event_gateway_app(calls: list[str], *, read_source=None):
    subject = "review-subject"
    epoch = "123e4567-e89b-42d3-a456-426614174000"

    class Verifier:
        def verify(self, encoded: str) -> str:
            assert encoded == "review-token"
            return subject

    async def snapshot():
        return _compact_frame_snapshot(event_cursor=f"{epoch}:0")

    async def online() -> bool:
        return True

    async def events(cursor: str):
        calls.append(cursor)
        sequence = int(cursor.rsplit(":", 1)[1])

        async def stream():
            yield {
                "cursor": f"{epoch}:{sequence + 1}",
                "revision": "sha256:" + "b" * 64,
            }

        return stream()

    return frame_bridge.build_development_frame_bridge_application(
        config=frame_bridge.DevelopmentFrameBridgeConfig(
            issuer=frame_bridge.DEVELOPMENT_ISSUER,
            audience="beadhive-gateway-dev",
            app_origin="https://app-dev.beadhive.cloud",
            gateway_origin="https://gateway-dev.beadhive.cloud",
        ),
        verifier=Verifier(),
        registry=frame_bridge.DevelopmentInstanceRegistry(
            instances={
                frame_bridge.DEVELOPMENT_INSTANCE_ID: frame_bridge.RemoteInstance(
                    display_name="Development demo",
                    authorized_subjects=frozenset({subject}),
                    snapshot=snapshot,
                    online=online,
                    events=events,
                )
            }
        ),
        read_source=read_source,
    )


def _live_routes() -> set[str]:
    app = _gateway_app()
    return {
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, Route)
        for method in route.methods or ()
        if method != "HEAD"
    }


@pytest.mark.reads_repo(
    paths=[
        "src/beadhive/schemas/beadhive-gateway-projection-v1.json",
        "src/beadhive/schemas/beadhive-gateway-projection-v1.schema.json",
    ]
)
def test_gateway_contract_is_deterministic_checked_and_schema_valid() -> None:
    first = gateway_contract.generate_document()
    assert first == gateway_contract.generate_document()
    assert json.loads(gateway_contract.contract_path().read_text()) == first

    schema = json.loads(gateway_contract.schema_path().read_text())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(first)

    assert first["$id"] == "urn:beadhive:gateway-projection-contract:1"
    assert first["contractVersion"] == "1.3.0"
    assert first["profile"] == "Development"
    assert first["policy"]["wireAuthority"] == (
        "gateway.v1 and gateway.read.v1 remain gateway-owned"
    )
    assert first["policy"]["runtimeAuthority"].endswith(
        "calls at the per-frame projection remain Frame Bridge-owned"
    )
    assert first["policy"]["localCompatibility"] == (
        "CLI and MCP stdio do not require the Frame Bridge or host daemon"
    )


def test_gateway_contract_matches_the_independently_composed_live_surface() -> None:
    checked = gateway_contract.checked_document()
    declared = {row["identifier"] for row in checked["operations"]}
    assert declared == _live_routes()
    identifiers = [row["identifier"] for row in checked["operations"]]
    canonical_start = next(i for i, value in enumerate(identifiers) if "/v1/factories/" in value)
    assert identifiers[:canonical_start] == sorted(identifiers[:canonical_start])
    assert identifiers[canonical_start:] == sorted(identifiers[canonical_start:])


def test_preflight_contracts_match_runtime_method_headers_auth_and_results() -> None:
    document = _baseline_document()
    operations = {operation["identifier"]: operation for operation in document["operations"]}
    preflights = [
        operation for operation in document["operations"] if operation["method"] == "OPTIONS"
    ]
    assert all(operation["transportPrivilege"] == "network-admission" for operation in preflights)

    command = operations["OPTIONS /v1/instances/{stage}/{slug}/commands/refresh"]
    assert command["wireRequestSchema"].endswith("#/schemas/commandPreflightRequest")
    command_request_schema = _resolve_wire_schema(document, command["wireRequestSchema"])
    runtime_request = {
        "origin": "https://app-dev.beadhive.cloud",
        "method": "POST",
        "headers": ["authorization", "content-type"],
    }
    Draft202012Validator(command_request_schema).validate(runtime_request)
    with pytest.raises(ValidationError):
        Draft202012Validator(command_request_schema).validate(
            runtime_request | {"method": "GET", "headers": ["authorization"]}
        )

    read = operations["OPTIONS /v1/instances"]
    assert read["wireRequestSchema"].endswith("#/schemas/readPreflightRequest")
    Draft202012Validator(_resolve_wire_schema(document, read["wireRequestSchema"])).validate(
        runtime_request | {"method": "GET", "headers": ["authorization"]}
    )

    async def exercise():
        transport = httpx.ASGITransport(app=_gateway_app(), client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(
            transport=transport, base_url="https://gateway-dev.beadhive.cloud"
        ) as client:
            allowed = await client.options(
                "/v1/instances/dev/demo/commands/refresh",
                headers={
                    "Origin": runtime_request["origin"],
                    "Access-Control-Request-Method": runtime_request["method"],
                    "Access-Control-Request-Headers": "Authorization, Content-Type",
                },
            )
            schema_shaped = await client.options(
                "/v1/instances/dev/demo/commands/refresh",
                headers={
                    "Origin": runtime_request["origin"],
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "Authorization",
                },
            )
            fallback = await client.options("/not-declared")
        return allowed, schema_shaped, fallback

    allowed, schema_shaped, fallback = asyncio.run(exercise())
    assert allowed.status_code == 204
    Draft202012Validator(_resolve_wire_schema(document, command["wireResultSchema"])).validate(
        allowed.text
    )
    assert schema_shaped.status_code == 403

    catch_all = operations["OPTIONS /{path:path}"]
    assert catch_all["wireResultSchema"].endswith("#/schemas/errorResponse")
    assert fallback.status_code == 403
    Draft202012Validator(_resolve_wire_schema(document, catch_all["wireResultSchema"])).validate(
        fallback.json()
    )


def test_every_live_non_streaming_success_response_validates_resolved_wire_schema() -> None:
    document = _baseline_document()
    operations = {operation["identifier"]: operation for operation in document["operations"]}
    auth = {
        "Authorization": "Bearer review-token",
        "Origin": "https://app-dev.beadhive.cloud",
    }

    async def exercise():
        transport = httpx.ASGITransport(app=_success_gateway_app(), client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(
            transport=transport, base_url="https://gateway-dev.beadhive.cloud"
        ) as client:
            return {
                "GET /healthz": await client.get("/healthz"),
                "GET /v1/instances": await client.get(
                    "/v1/instances", params={"limit": "50"}, headers=auth
                ),
                "GET /v1/instances/{stage}/{slug}/hives": await client.get(
                    "/v1/instances/dev/demo/hives", params={"limit": "50"}, headers=auth
                ),
                "GET /v1/instances/{stage}/{slug}/hives/{hive_id:path}/snapshot": (
                    await client.get(
                        "/v1/instances/dev/demo/hives/github%2Fbeadhive%2Fbaml-harness/snapshot",
                        headers=auth,
                    )
                ),
                "GET /v1/factories/{factory_id}": await client.get(
                    "/v1/factories/development", headers=auth
                ),
                "GET /v1/factories/{factory_id}/hives": await client.get(
                    "/v1/factories/development/hives",
                    params={"limit": "50"},
                    headers=auth,
                ),
                "GET /v1/factories/{factory_id}/hives/{hive_id:path}/snapshot": (
                    await client.get(
                        "/v1/factories/development/hives/github%2Fbeadhive%2Fbaml-harness/snapshot",
                        headers=auth,
                    )
                ),
                "GET /v1/instances/{stage}/{slug}/snapshot": await client.get(
                    "/v1/instances/dev/demo/snapshot", headers=auth
                ),
                "POST /v1/instances/{stage}/{slug}/commands/refresh": await client.post(
                    "/v1/instances/dev/demo/commands/refresh",
                    headers=auth,
                    json={
                        "schemaVersion": 1,
                        "correlationId": "123e4567-e89b-42d3-a456-426614174000",
                        "expectedRevision": "sha256:" + "a" * 64,
                    },
                ),
            }

    responses = asyncio.run(exercise())
    for identifier, response in responses.items():
        assert response.status_code == 200, (identifier, response.text)
        result_schema = _resolve_wire_schema(document, operations[identifier]["wireResultSchema"])
        Draft202012Validator(result_schema).validate(response.json())


def test_gateway_wire_references_resolve_to_versioned_digested_owned_contracts() -> None:
    document = _baseline_document()
    contracts = document["wireContracts"]
    assert [contract["contractVersion"] for contract in contracts] == [
        "gateway.read.v1",
        "gateway.v1",
        "gateway.experience.v1",
    ]
    for contract in contracts:
        digest_payload = {
            "contractVersion": contract["contractVersion"],
            "schemaVersion": contract["schemaVersion"],
            "schemas": contract["schemas"],
        }
        assert contract["digest"] == _canonical_digest(digest_payload)
        assert contract["$id"] == (
            "urn:beadhive:gateway-wire-contract:"
            f"{contract['contractVersion']}:{contract['schemaVersion']}:{contract['digest']}"
        )

    for operation in document["operations"]:
        request_schema = _resolve_wire_schema(document, operation["wireRequestSchema"])
        result_schema = _resolve_wire_schema(document, operation["wireResultSchema"])
        Draft202012Validator.check_schema(request_schema)
        Draft202012Validator.check_schema(result_schema)

    legacy_snapshot = _resolve_wire_schema(
        document,
        next(
            operation["wireResultSchema"]
            for operation in document["operations"]
            if operation["identifier"] == "GET /v1/instances/{stage}/{slug}/snapshot"
        ),
    )
    assert legacy_snapshot["properties"]["snapshot"]["required"] == sorted(
        frame_bridge._SNAPSHOT_KEYS
    )

    compact_snapshot = _resolve_wire_schema(
        document,
        next(
            operation["wireResultSchema"]
            for operation in document["operations"]
            if operation["identifier"]
            == "GET /v1/instances/{stage}/{slug}/hives/{hive_id:path}/snapshot"
        ),
    )
    assert compact_snapshot["properties"]["snapshot"]["required"] == sorted(
        gateway_read._COMPACT_SNAPSHOT_REQUIRED
    )

    canonical_schemas = {
        operation["identifier"]: operation["wireResultSchema"].rsplit("/", 1)[-1]
        for operation in document["operations"]
        if operation["identifier"].startswith("GET /v1/factories/")
        and not operation["identifier"].endswith("/events")
    }
    assert canonical_schemas == {
        "GET /v1/factories/{factory_id}": "factoryOverviewResponse",
        "GET /v1/factories/{factory_id}/hives": "canonicalHiveListResponse",
        "GET /v1/factories/{factory_id}/hives/{hive_id:path}/snapshot": (
            "canonicalSnapshotResponse"
        ),
        "GET /v1/factories/{factory_id}/hives/{hive_id:path}/work-items": (
            "canonicalWorkItemsResponse"
        ),
        "GET /v1/factories/{factory_id}/hives/{hive_id:path}/work-items/{bead_id}": (
            "canonicalWorkItemDetailResponse"
        ),
    }


def test_versioned_work_item_handoff_matches_generated_gateway_surface() -> None:
    fixture = json.loads(
        (
            Path(__file__).parent
            / "fixtures"
            / "frame_bridge_gateway_work_items_v1"
            / "frame-bridge-work-items-v1.json"
        ).read_text()
    )
    operations = {operation["identifier"] for operation in _baseline_document()["operations"]}

    assert fixture["handoffVersion"] == "frame-bridge-work-items/v1"
    assert fixture["snapshotCapability"] == {
        "contract": "beadhive.work-items/v1",
        "revisionBinding": "coverage.sourceRevision",
        "views": ["ready", "active", "blocked", "recent"],
        "maxPageItems": 200,
        "maxPageBytes": 917_504,
        "maxDetailBytes": 917_504,
    }
    assert fixture["queryLimits"] == {
        "maxCanonicalBytes": 16_384,
        "maxPriorities": 5,
        "maxLabels": 8,
        "maxLabelBytes": 64,
        "maxScalarBytes": 256,
        "maxCursorBytes": 4_096,
    }
    assert all(
        operation.replace("/{hive_id}/", "/{hive_id:path}/") in operations
        for operation in fixture["publicOperations"]
    )


def test_checked_legacy_event_cursor_schema_matches_runtime_grammar() -> None:
    document = gateway_contract.checked_document()
    events = next(
        operation
        for operation in document["operations"]
        if operation["identifier"] == "GET /v1/instances/{stage}/{slug}/events"
    )
    request_schema = _resolve_wire_schema(document, events["wireRequestSchema"])
    cursor_schema = request_schema["properties"]["cursor"]

    assert cursor_schema["pattern"] == frame_bridge._EVENT_CURSOR.pattern

    values = (
        "123e4567-e89b-42d3-a456-426614174000:0",
        "123e4567-e89b-42d3-a456-426614174000:1234567890123456",
        "",
        "not-a-cursor",
        "123e4567-e89b-12d3-a456-426614174000:1",
        "123e4567-e89b-42d3-a456-426614174000:01",
        "123e4567-e89b-42d3-a456-426614174000:12345678901234567",
        "123e4567-e89b-42d3-a456-426614174000:1\n",
    )
    validator = Draft202012Validator(cursor_schema)
    assert [not validator.is_valid(value) for value in values] == [
        frame_bridge._EVENT_CURSOR.fullmatch(value) is None for value in values
    ]

    calls: list[str] = []

    async def exercise():
        transport = httpx.ASGITransport(app=_event_gateway_app(calls), client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(
            transport=transport, base_url="https://gateway-dev.beadhive.cloud"
        ) as client:
            headers = {
                "Authorization": "Bearer review-token",
                "Origin": "https://app-dev.beadhive.cloud",
            }
            valid = await client.get(
                "/v1/instances/dev/demo/events", params={"cursor": values[0]}, headers=headers
            )
            malformed = [
                await client.get(
                    "/v1/instances/dev/demo/events", params={"cursor": value}, headers=headers
                )
                for value in values[2:]
            ]
            ambiguous = await client.get(
                "/v1/instances/dev/demo/events",
                params=[("cursor", values[0]), ("cursor", values[0])],
                headers=headers,
            )
            extra = await client.get(
                "/v1/instances/dev/demo/events",
                params={"cursor": values[0], "after": values[0]},
                headers=headers,
            )
            missing = await client.get("/v1/instances/dev/demo/events", headers=headers)
        return valid, malformed, ambiguous, extra, missing

    valid, malformed, ambiguous, extra, missing = asyncio.run(exercise())
    assert valid.status_code == 200
    assert all(response.status_code == 400 for response in malformed)
    assert ambiguous.status_code == extra.status_code == missing.status_code == 400
    assert calls == [values[0]]


def test_checked_gateway_read_request_constraints_match_runtime_admission() -> None:
    document = gateway_contract.checked_document()
    operations = {operation["identifier"]: operation for operation in document["operations"]}

    legacy_events = _resolve_wire_schema(
        document,
        operations["GET /v1/instances/{stage}/{slug}/events"]["wireRequestSchema"],
    )
    assert legacy_events["properties"]["stage"] == {"type": "string", "minLength": 1}
    assert legacy_events["properties"]["slug"] == {"type": "string", "minLength": 1}

    instances = _resolve_wire_schema(document, operations["GET /v1/instances"]["wireRequestSchema"])
    assert instances["properties"]["limit"] == {"const": 50}

    rich_events = _resolve_wire_schema(
        document,
        operations["GET /v1/instances/{stage}/{slug}/hives/{hive_id:path}/events"][
            "wireRequestSchema"
        ],
    )
    assert rich_events["properties"]["subscription"] == {
        "type": "string",
        "minLength": 1,
        "maxLength": gateway_read._EVENT_SUBSCRIPTION_MAX_LENGTH,
        "pattern": gateway_read._EVENT_SUBSCRIPTION_PATTERN,
        "not": {"pattern": gateway_read._EVENT_SUBSCRIPTION_TERMINATOR_PATTERN},
    }
    assert rich_events["properties"]["after"] == {
        "type": ["string", "null"],
        "minLength": 1,
        "maxLength": gateway_read._EVENT_AFTER_MAX_LENGTH,
    }
    validator = Draft202012Validator(rich_events)
    valid = {
        "factoryId": gateway_read.FACTORY_ID,
        "hiveId": "github/beadhive/beadhive",
        "subscription": "hive:github/beadhive/beadhive",
        "after": "epoch:1",
    }
    validator.validate(valid)
    for invalid in (
        valid | {"subscription": ""},
        valid | {"subscription": " padded"},
        valid | {"subscription": "padded "},
        valid | {"subscription": "s" * (gateway_read._EVENT_SUBSCRIPTION_MAX_LENGTH + 1)},
        valid | {"after": ""},
        valid | {"after": "a" * (gateway_read._EVENT_AFTER_MAX_LENGTH + 1)},
    ):
        assert not validator.is_valid(invalid)


def test_checked_rich_event_subscription_schema_matches_live_whitespace_admission() -> None:
    source_calls: list[str] = []

    class Source:
        cache_boundary = "rich-event-subscription-test"

        async def events(self, _subject, *, subscription, **_scope):
            source_calls.append(subscription)
            raise AssertionError("invalid subscription reached the rich event source")

    document = gateway_contract.checked_document()
    operation = next(
        operation
        for operation in document["operations"]
        if operation["identifier"] == "GET /v1/instances/{stage}/{slug}/hives/{hive_id:path}/events"
    )
    request_schema = _resolve_wire_schema(document, operation["wireRequestSchema"])
    validator = Draft202012Validator(request_schema)
    invalid_subscriptions = (
        "subscription\n",
        " subscription",
        "subscription ",
        "subscription\r",
        "subscription\u2028",
        "subscription\u2029",
    )

    async def exercise():
        app = _event_gateway_app([], read_source=Source())
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(
            transport=transport, base_url="https://gateway-dev.beadhive.cloud"
        ) as client:
            headers = {
                "Authorization": "Bearer review-token",
                "Origin": "https://app-dev.beadhive.cloud",
            }
            return [
                await client.get(
                    "/v1/instances/dev/demo/hives/github%2Fbeadhive%2Fbeadhive/events",
                    params={"subscription": subscription},
                    headers=headers,
                )
                for subscription in invalid_subscriptions
            ]

    responses = asyncio.run(exercise())
    assert all(response.status_code == 400 for response in responses)
    assert source_calls == []
    for subscription in invalid_subscriptions:
        assert not validator.is_valid(
            {
                "factoryId": gateway_read.FACTORY_ID,
                "hiveId": "github/beadhive/beadhive",
                "subscription": subscription,
            }
        )


def test_gateway_owned_wire_version_and_required_shape_drift_changes_artifact(
    monkeypatch,
) -> None:
    baseline = gateway_contract.render_document(_baseline_document())
    baseline_document = json.loads(baseline)
    baseline_operations = {
        operation["identifier"]: operation for operation in baseline_document["operations"]
    }
    legacy_snapshot = "GET /v1/instances/{stage}/{slug}/snapshot"
    rich_snapshot = "GET /v1/instances/{stage}/{slug}/hives/{hive_id:path}/snapshot"

    mutations = (
        (frame_bridge, "CONTRACT_VERSION", "gateway.v1-review-drift", legacy_snapshot),
        (gateway_read, "CONTRACT_VERSION", "gateway.read.v1-review-drift", rich_snapshot),
        (
            frame_bridge,
            "_SNAPSHOT_KEYS",
            frame_bridge._SNAPSHOT_KEYS | {"reviewRequired"},
            legacy_snapshot,
        ),
        (
            gateway_read,
            "_COMPACT_SNAPSHOT_REQUIRED",
            gateway_read._COMPACT_SNAPSHOT_REQUIRED | {"reviewRequired"},
            rich_snapshot,
        ),
    )
    for module, attribute, value, identifier in mutations:
        with monkeypatch.context() as context:
            context.setattr(module, attribute, value)
            mutated = gateway_contract.generate_document()
            assert gateway_contract.render_document(mutated) != baseline
            mutated_operations = {
                operation["identifier"]: operation for operation in mutated["operations"]
            }
            for reference in ("wireRequestSchema", "wireResultSchema"):
                assert (
                    mutated_operations[identifier][reference]
                    != baseline_operations[identifier][reference]
                )
            assert gateway_contract.check_artifact() is False


def test_gateway_contract_carries_canonical_and_transport_contracts() -> None:
    operations = {row["identifier"]: row for row in _baseline_document()["operations"]}

    work_items = operations["GET /v1/instances/{stage}/{slug}/hives/{hive_id:path}/snapshot"]
    assert work_items["classification"] == "composite"
    assert work_items["shape"] == "coarser"
    assert [row["operation"] for row in work_items["canonicalContracts"]] == [
        "work.list",
        "work.schedule",
    ]
    assert all(
        row["requestSchema"].startswith("catalog:") for row in work_items["canonicalContracts"]
    )
    assert all(
        row["resultSchema"].startswith("urn:beadhive:") for row in work_items["canonicalContracts"]
    )
    assert work_items["wireRequestSchema"].startswith(
        "urn:beadhive:gateway-wire-contract:gateway.read.v1:1:sha256:"
    )
    assert work_items["wireResultSchema"].startswith(
        "urn:beadhive:gateway-wire-contract:gateway.read.v1:1:sha256:"
    )
    assert work_items["transportPrivilege"] == "authenticated-development-subject"
    assert work_items["sideEffects"] == "none"

    refresh = operations["POST /v1/instances/{stage}/{slug}/commands/refresh"]
    assert refresh["classification"] == "explicit-exclusion"
    assert refresh["canonicalContracts"] == []
    assert refresh["sideEffects"] == "bounded-runtime-refresh"
    assert "not canonical sync" in refresh["reason"]


def test_generation_never_consumes_the_checked_artifact(monkeypatch, tmp_path: Path) -> None:
    first = gateway_contract.generate_document()

    def circular_read_is_a_failure() -> Path:
        raise AssertionError("generation must not read the artifact it checks")

    monkeypatch.setattr(gateway_contract, "contract_path", circular_read_is_a_failure)
    assert gateway_contract.generate_document() == first

    drifted = tmp_path / "gateway.json"
    drifted.write_text(json.dumps(first | {"contractVersion": "wrong"}))
    monkeypatch.setattr(gateway_contract, "contract_path", lambda: drifted)
    assert gateway_contract.check_artifact() is False
