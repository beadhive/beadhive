"""`beadhive.dispatch_state` (bh-ey29oo): lease heartbeat / reclaim over the Beads API when the
server advertises the capability, the existing `bd` path otherwise — selected before anything is
sent.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from beadhive import coordination, dispatch_state
from beadhive_beads_client import BeadsSession, ExpectedContext, RemoteEndpoint
from beadhive_core import DISPATCH_CAPABILITIES

PROJECT = "proj"
GATED = ("issues.heartbeat", "issues.reclaim")
ENTRY = {"prefix": "mr", "work": {"beads": {"route": "api+cli-fallback"}}}
STAMP = "2026-12-14T00:00:00Z"


class FakeService:
    def __init__(self, *, v14: bool, heartbeat_status: int = 200, lose_response: bool = False):
        self.v14 = v14
        self.heartbeat_status = heartbeat_status
        self.lose_response = lose_response
        self.requests: list[tuple[str, str, dict]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/v0/beads/context":
            caps = sorted(DISPATCH_CAPABILITIES | (set(GATED) if self.v14 else set()))
            return httpx.Response(
                200,
                json={
                    "api_version": "v0",
                    "bd_version": "1.4.0" if self.v14 else "1.3.4",
                    "schema_version": 1,
                    "backend": "dolt",
                    "dolt_mode": "server",
                    "database": "bh",
                    "project_id": PROJECT,
                    "capabilities": caps,
                },
            )
        if request.url.params.get("assignee") == "bh:readiness-probe":
            return httpx.Response(200, json={"items": [], "has_more": False})
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.method, path, body))
        if self.lose_response:
            raise httpx.ReadError("lost", request=request)
        if path.endswith(":heartbeat"):
            if self.heartbeat_status != 200:
                return httpx.Response(
                    self.heartbeat_status,
                    json={
                        "status": self.heartbeat_status,
                        "title": "Conflict",
                        "code": "not_holder",
                        "request_id": "r1",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": "bx-1",
                    "holder": body["actor"],
                    "heartbeat_at": STAMP,
                    "lease_expires_at": STAMP,
                    "rearmed": False,
                },
            )
        if path == "/v0/beads/issues:reclaim":
            return httpx.Response(
                200,
                json={"reclaimed": [{"id": "bx-1", "previous_owner": "gone", "revision": "r8"}]},
            )
        raise AssertionError(f"unexpected request: {request.method} {path}")


@pytest.fixture
def bd_calls(monkeypatch):
    calls: list[tuple[str, tuple, dict]] = []

    def heartbeat(cwd, bead, **kw):
        calls.append(("heartbeat", (bead,), kw))
        return coordination.HeartbeatResult(ok=True)

    def reclaim(cwd, **kw):
        calls.append(("reclaim", (), kw))
        return coordination.ReclaimResult(
            ok=True, count=1, reclaimed=(coordination.ReclaimedIssue("bx-1", "gone"),)
        )

    monkeypatch.setattr(coordination, "heartbeat", heartbeat)
    monkeypatch.setattr(coordination, "reclaim", reclaim)
    return calls


def _serve(monkeypatch, fixture: FakeService) -> None:
    def factory(_main, _entry):
        return BeadsSession(
            RemoteEndpoint("http://127.0.0.1:8080"),
            ExpectedContext(PROJECT, "bh", required_capabilities=DISPATCH_CAPABILITIES),
            transport=httpx.MockTransport(fixture.handle),
        )

    monkeypatch.setattr(dispatch_state, "session_factory", factory)


MAIN = Path("/fake/main")


def test_heartbeat_goes_over_http_on_a_1_4_server(monkeypatch, bd_calls):
    fixture = FakeService(v14=True)
    _serve(monkeypatch, fixture)
    result = dispatch_state.lease_heartbeat(MAIN, ENTRY, "bx-1", actor="dev/x")
    assert result.ok
    assert fixture.requests == [("POST", "/v0/beads/issues/bx-1:heartbeat", {"actor": "dev/x"})]
    assert bd_calls == []


def test_reclaim_goes_over_http_on_a_1_4_server(monkeypatch, bd_calls):
    fixture = FakeService(v14=True)
    _serve(monkeypatch, fixture)
    result = dispatch_state.lease_reclaim(
        MAIN, ENTRY, exclude_label=["dispatch-owner:gc"], actor="loop"
    )
    assert (result.ok, result.reclaimed_ids, result.count) == (True, ("bx-1",), 1)
    assert result.reclaimed[0].previous_owner == "gone"
    assert fixture.requests == [
        (
            "POST",
            "/v0/beads/issues:reclaim",
            {
                "actor": "loop",
                "older_than_seconds": dispatch_state.RECLAIM_DEFAULT_GRACE_SECONDS,
                "exclude_labels": ["dispatch-owner:gc"],
            },
        )
    ]
    assert bd_calls == []


def test_reclaim_api_request_carries_the_cli_default_grace(monkeypatch, bd_calls):
    fixture = FakeService(v14=True)
    _serve(monkeypatch, fixture)
    dispatch_state.lease_reclaim(MAIN, ENTRY, actor="loop", any_replica=True)
    body = fixture.requests[0][2]
    assert body["older_than_seconds"] == 600.0
    assert body["any_replica"] is True


def test_a_1_3_server_takes_the_cli_path_and_sends_nothing(monkeypatch, bd_calls):
    fixture = FakeService(v14=False)
    _serve(monkeypatch, fixture)
    assert dispatch_state.lease_heartbeat(MAIN, ENTRY, "bx-1", actor="dev/x").ok
    result = dispatch_state.lease_reclaim(
        MAIN, ENTRY, ids=["bx-1"], assignee=["gone"], actor="loop"
    )
    assert result.reclaimed_ids == ("bx-1",)
    assert fixture.requests == []
    assert [c[0] for c in bd_calls] == ["heartbeat", "reclaim"]
    assert bd_calls[1][2]["ids"] == ["bx-1"] and bd_calls[1][2]["assignee"] == ["gone"]


def test_a_refused_heartbeat_is_a_failed_result_not_a_bd_retry(monkeypatch, bd_calls):
    _serve(monkeypatch, FakeService(v14=True, heartbeat_status=409))
    result = dispatch_state.lease_heartbeat(MAIN, ENTRY, "bx-1", actor="dev/x")
    assert not result.ok and "not_holder" in result.error
    assert bd_calls == []


def test_a_lost_write_response_is_never_replayed_through_bd(monkeypatch, bd_calls):
    fixture = FakeService(v14=True, lose_response=True)
    _serve(monkeypatch, fixture)
    assert not dispatch_state.lease_heartbeat(MAIN, ENTRY, "bx-1", actor="dev/x").ok
    assert not dispatch_state.lease_reclaim(MAIN, ENTRY, actor="loop").ok
    assert bd_calls == []


def test_older_than_and_no_service_take_the_cli_path(monkeypatch, bd_calls):
    fixture = FakeService(v14=True)
    _serve(monkeypatch, fixture)
    dispatch_state.lease_reclaim(MAIN, ENTRY, older_than="1h", actor="loop")
    assert fixture.requests == [] and bd_calls[-1][2]["older_than"] == "1h"

    def absent(_main, _entry):
        from beadhive_beads_client.service import ServiceUnavailable

        raise ServiceUnavailable("no", state="absent", start_command="x")

    monkeypatch.setattr(dispatch_state, "session_factory", absent)
    assert dispatch_state.lease_heartbeat(MAIN, ENTRY, "bx-1", actor="dev/x").ok
    assert bd_calls[-1][0] == "heartbeat"
