"""HTTP seam checks exercise policy around generated models, without emulating Beads."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from beadhive_beads_client import (
    BeadsSession,
    CliCompatibilityRequired,
    ExpectedContext,
    IncompatibleService,
    IndeterminateWrite,
    LocalEndpoint,
    RemoteEndpoint,
    ServiceProblem,
)
from beads_v1_3.models import (
    ApplyBatchRequest,
    ApplyCreateItem,
    ApplyDepAddItem,
    ApplyItem,
    ApplyItemKind,
    CreateIssueRequest,
    IssuesPage,
    Ref,
)

CAPABILITIES = [
    "project.enforce",
    "issues.get",
    "issues.list",
    "ready.list",
    "issues.create",
]


def context(*, project_id: str = "expected") -> dict[str, object]:
    return {
        "api_version": "v0",
        "bd_version": "1.3.0",
        "schema_version": 1,
        "backend": "dolt",
        "dolt_mode": "embedded",
        "database": "scratch",
        "project_id": project_id,
        "capabilities": CAPABILITIES,
    }


def test_negotiation_stamps_project_and_returns_generated_page() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        assert request.headers["Bd-Project-Id"] == "expected"
        if request.url.path == "/v0/beads/ready":
            return httpx.Response(200, json={"items": [], "has_more": False})
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        page = session.list_issues(limit=2)
        assert isinstance(page, IssuesPage)
        assert page.items == []
    assert seen[-1].url.params["limit"] == "2"


def test_wrong_context_fails_closed_before_work_read() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(200, json=context(project_id="other"))

    session = BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(IncompatibleService, match="identity mismatch"):
        session.open()


def test_typed_problem_and_ambiguous_write_are_distinct() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        if request.url.path == "/v0/beads/ready":
            return httpx.Response(200, json={"items": [], "has_more": False})
        if request.method == "GET":
            return httpx.Response(
                404,
                json={"status": 404, "title": "Not Found", "code": "not_found", "request_id": "r1"},
            )
        raise httpx.ReadTimeout("reply lost")

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        with pytest.raises(ServiceProblem) as failure:
            session.get_issue("missing")
        assert failure.value.problem.code == "not_found"
        with pytest.raises(IndeterminateWrite):
            session.create_issue(CreateIssueRequest(actor="agent", title="one"))


def test_cli_compatibility_is_explicit() -> None:
    with pytest.raises(CliCompatibilityRequired, match="work.gate.resolve"):
        BeadsSession.require_cli("work.gate.resolve")
    with pytest.raises(CliCompatibilityRequired, match="admin.sync"):
        BeadsSession.require_cli("admin.sync")
    with pytest.raises(ValueError, match="no approved CLI"):
        BeadsSession.require_cli("issues.delete")
    with pytest.raises(ValueError, match="no approved CLI"):
        BeadsSession.require_cli("work.issue.get")


def test_local_transport_uses_same_contract_without_spawning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_spawn(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("transport seam must not start bd")

    monkeypatch.setattr("beadhive_beads_client.session.subprocess.Popen", forbidden_spawn)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        assert request.headers["Bd-Project-Id"] == "expected"
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        LocalEndpoint(Path("/scratch"), port=8123),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        assert session.list_ready().items == []


def test_list_ready_forwards_narrowing_kwargs_as_query_params() -> None:
    """bh-mu5yb.1: `BeadsSession.list_ready` widened beyond `limit` — every added keyword must
    reach the wire under `GET /v0/beads/ready`'s own parameter names."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        session.list_ready(
            limit=0,
            assignee="dev/alice",
            unassigned=True,
            type_="task",
            exclude_type=["gate"],
            label=["size:l"],
            label_any=["model:opus"],
            exclude_label=["blocked"],
            priority=1,
            parent="ep-1",
            has_metadata_key="spec_id",
            metadata_field=["team=core"],
        )
    params = seen[-1].url.params
    assert params["limit"] == "0"
    assert params["assignee"] == "dev/alice"
    assert params["unassigned"] == "true"
    assert params["type"] == "task"
    assert params.get_list("exclude_type") == ["gate"]
    assert params.get_list("label") == ["size:l"]
    assert params.get_list("label_any") == ["model:opus"]
    assert params.get_list("exclude_label") == ["blocked"]
    assert params["priority"] == "1"
    assert params["parent"] == "ep-1"
    assert params["has_metadata_key"] == "spec_id"
    assert params.get_list("metadata_field") == ["team=core"]


def test_list_issues_forwards_parent_and_sort() -> None:
    """bh-mu5yb.1: `BeadsSession.list_issues` widened with `parent` (recursive-descendant) and
    `sort` (the closed `created`/`priority` vocabulary) for `bh work schedule`'s children fetch."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        session.list_issues(limit=0, parent="ep-1", sort="priority")
    params = seen[-1].url.params
    assert params["limit"] == "0"
    assert params["parent"] == "ep-1"
    assert params["sort"] == "priority"


def test_list_issues_forwards_status_all_and_include_infra() -> None:
    """bh-sy36q.5: widened so a restartable molecule/swarm read can ask for the SAME full
    membership `bd list --parent <epic> --include-infra --all` returns — closed children and
    infra rows included, not just the default-exclusion view."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        session.list_issues(limit=0, parent="ep-1", all_=True, include_infra=True)
    params = seen[-1].url.params
    assert params["all"] == "true"
    assert params["include_infra"] == "true"

    del seen[:]
    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        session.list_issues(limit=0)
    params = seen[-1].url.params
    assert params["all"] == "false"
    assert params["include_infra"] == "false"

    del seen[:]
    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        session.list_issues(limit=0, status=["closed", "open"])
    params = seen[-1].url.params
    assert params.get_list("status") == ["closed", "open"]


def _recording_session(seen: list[httpx.Request]) -> BeadsSession:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        return httpx.Response(200, json={"items": [], "has_more": False})

    return BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    )


def test_list_issues_forwards_label_type_gate_and_metadata_filters() -> None:
    """bh-9o12j: the intake report store reads its queue (`label`), its bound reports
    (`has_metadata_key`) and its gates (`type_` + `include_gates`) through the service, so the
    wrapper passes the generated client's own filters through unchanged."""
    seen: list[httpx.Request] = []
    with _recording_session(seen) as session:
        session.list_issues(
            limit=0,
            label=["intake:untriaged", "origin:github"],
            label_any=["bug", "feature"],
            type_="gate",
            include_gates=True,
            has_metadata_key="intake.source",
            metadata_field=["team=core"],
            brief=True,
        )
    params = seen[-1].url.params
    assert params.get_list("label") == ["intake:untriaged", "origin:github"]
    assert params.get_list("label_any") == ["bug", "feature"]
    assert params["type"] == "gate"
    assert params["include_gates"] == "true"
    assert params["has_metadata_key"] == "intake.source"  # the dot is part of the key
    assert params.get_list("metadata_field") == ["team=core"]
    assert params["brief"] == "true"


def test_list_issues_omits_every_new_filter_it_was_not_given() -> None:
    seen: list[httpx.Request] = []
    with _recording_session(seen) as session:
        session.list_issues(limit=0)
    params = seen[-1].url.params
    for name in ("label", "label_any", "type", "has_metadata_key", "metadata_field"):
        assert name not in params
    assert params["include_gates"] == "false" and params["brief"] == "false"


def test_get_issue_asks_for_dependents_only_when_told_to() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        if request.url.path == "/v0/beads/ready":
            return httpx.Response(200, json={"items": [], "has_more": False})
        row = {
            "id": "x-1",
            "title": "t",
            "priority": 2,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "revision": "0",
        }
        return httpx.Response(200, json=row)

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        session.get_issue("x-1")
        assert seen[-1].url.params["include_dependents"] == "false"
        session.get_issue("x-1", include_dependents=True)
        assert seen[-1].url.params["include_dependents"] == "true"


def test_list_issues_rejects_an_unrecognized_sort_value() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        with pytest.raises(ValueError):
            session.list_issues(sort="not-a-real-sort")


def test_batch_apply_posts_the_ordered_plan_and_resolves_keys() -> None:
    """bh-sy36q.2: ``BeadsSession.batch_apply`` posts ``issues:batchApply`` verbatim and returns
    the generated ``ApplyBatchResponse`` (key->id map + per-item results) untouched — the seam
    :mod:`beadhive_core.planning` builds its request/response handling over."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            ctx = context()
            ctx["capabilities"] = [*CAPABILITIES, "issues.batchApply"]
            return httpx.Response(200, json=ctx)
        if request.url.path == "/v0/beads/ready":
            return httpx.Response(200, json={"items": [], "has_more": False})
        assert request.url.path == "/v0/beads/issues:batchApply"
        assert request.method == "POST"
        return httpx.Response(
            200,
            json={
                "keys": {"epic": "bh-1", "issue:root": "bh-1.1"},
                "items": [
                    {"kind": "create", "issue_id": "bh-1", "changed": True, "revision": "1"},
                    {"kind": "create", "issue_id": "bh-1.1", "changed": True, "revision": "1"},
                    {
                        "kind": "dep_add",
                        "issue_id": "bh-1.1",
                        "changed": True,
                        "revision": "0",
                        "depends_on_id": "bh-1",
                    },
                ],
            },
        )

    body = ApplyBatchRequest(
        actor="dev/alice",
        items=[
            ApplyItem(
                kind=ApplyItemKind.CREATE,
                create=ApplyCreateItem(title="epic", key="epic", issue_type="epic"),
            ),
            ApplyItem(
                kind=ApplyItemKind.CREATE,
                create=ApplyCreateItem(title="root", key="issue:root", issue_type="task"),
            ),
            ApplyItem(
                kind=ApplyItemKind.DEP_ADD,
                dep_add=ApplyDepAddItem(
                    source=Ref(key="issue:root"), target=Ref(key="epic"), type_="parent-child"
                ),
            ),
        ],
    )
    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        response = session.batch_apply(body)
    assert dict(response.keys.to_dict()) == {"epic": "bh-1", "issue:root": "bh-1.1"}
    assert [item.issue_id for item in response.items if item.kind.value == "create"] == [
        "bh-1",
        "bh-1.1",
    ]
    posted = seen[-1]
    assert posted.headers["Content-Type"] == "application/json"


def test_writes_use_the_write_deadline_and_reads_the_request_deadline() -> None:
    """bh-t0con: a write must not inherit the (short) read/probe deadline."""
    deadlines: dict[str, float] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        deadlines[f"{request.method} {request.url.path}"] = request.extensions["timeout"]["read"]
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        if request.method == "POST":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080", timeout_seconds=5.0, write_timeout_seconds=90.0),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        session.list_issues(limit=1)
        with pytest.raises(IndeterminateWrite):
            session.create_issue(CreateIssueRequest(actor="agent", title="one"))
    assert deadlines["GET /healthz"] == 5.0
    assert deadlines["GET /v0/beads/issues"] == 5.0
    assert deadlines["POST /v0/beads/issues"] == 90.0


def test_service_spec_separates_probe_and_write_deadlines() -> None:
    from beadhive_beads_client import service

    fields = service.ServiceSpec.__dataclass_fields__
    assert fields["probe_seconds"].default == 5.0
    assert fields["write_seconds"].default >= 60.0
    assert fields["write_seconds"].default > fields["request_seconds"].default
    assert RemoteEndpoint("http://127.0.0.1:1").write_timeout_seconds >= 60.0


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        ("1.3.0", True),
        ("1.3.1", True),
        ("1.9.4", True),
        ("1.4.0-rc1", True),
        ("1.2.9", False),
        ("0.9.0", False),
        ("2.0.0", False),
        ("junk", False),
        ("", False),
        (None, False),
    ],
)
def test_bd_version_range_is_min_1_3_0_below_2(version: str | None, supported: bool) -> None:
    from beadhive_beads_client.session import _bd_version_supported

    assert _bd_version_supported(version) is supported


def _settings_session(seen: list[httpx.Request], capabilities: list[str]) -> BeadsSession:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json={**context(), "capabilities": capabilities})
        if request.url.path == "/v0/beads/ready":
            return httpx.Response(200, json={"items": [], "has_more": False})
        if request.url.path == "/v0/beads/config":
            items = [
                {"key": "bh.pairing.enabled", "redacted": False, "value": "true"},
                {"key": "bh.pairing.secret_scan.enabled", "redacted": True},
            ]
            return httpx.Response(200, json={"items": items, "has_more": False})
        key = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"key": key, "redacted": False, "value": "sx"})

    return BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    )


def test_settings_reads_are_typed_and_keep_the_redaction_flag() -> None:
    seen: list[httpx.Request] = []
    with _settings_session(seen, [*CAPABILITIES, "config.list", "config.get"]) as session:
        page = session.list_settings()
        assert [(s.key, s.redacted) for s in page.items] == [
            ("bh.pairing.enabled", False),
            ("bh.pairing.secret_scan.enabled", True),
        ]
        assert seen[-1].url.path == "/v0/beads/config"
        one = session.get_setting("issue_prefix")
        assert (one.key, one.value, one.redacted) == ("issue_prefix", "sx", False)
        assert seen[-1].url.path == "/v0/beads/config/issue_prefix"


def test_settings_reads_need_their_capability_before_sending() -> None:
    seen: list[httpx.Request] = []
    with _settings_session(seen, CAPABILITIES) as session:
        sent = len(seen)
        with pytest.raises(IncompatibleService, match="config.list"):
            session.list_settings()
        with pytest.raises(IncompatibleService, match="config.get"):
            session.get_setting("issue_prefix")
        assert len(seen) == sent


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:x@example.invalid:9",
        "http://127.0.0.1:8080@example.invalid:9",
        "http://127.0.0.1@example.invalid",
        "http://127.0.0.1:8080:pw@evil.example:9",
        "http://user:p@ss@127.0.0.1:8080",
        "http://@127.0.0.1:8080",
        "http://:@127.0.0.1:8080",
        "https://user@example.invalid",
        "https://user:pw@example.invalid",
        "https://@example.invalid",
        "https://example.invalid@evil.invalid",
        "http://127.0.0.1:8080\\@example.invalid",
        "http://127.0.0.1\\.example.invalid:8080",
        "http://127.0.0.1:8080 @example.invalid",
        " http://127.0.0.1:8080",
        "http://127.0.0.1:8080\n",
        "http://127.0.0.1:8080\t",
        "http://127.0.0.1%2e.evil.invalid:8080",
        "http://127.0.0.1%40example.invalid:8080",
        "http://127.0.0.1.evil.invalid:8080",
        "http://localhost.evil.invalid:8080",
        "http://localhost:8080",
        "http://127.0.0.1.:8080",
        "http://127.0.0.1:99999",
        "http://127.0.0.1",
        "http://[::1]:8080",
        "http://[::ffff:127.0.0.1]:8080",
        "http://[127.0.0.1]:8080",
        "http://0.0.0.0:8080",
        "http://example.invalid",
        "http://example.invalid:8080",
        "ftp://127.0.0.1:8080",
        "file:///etc/passwd",
        "https://",
        "https:///path",
        "https://[::1",
        "127.0.0.1:8080",
        "",
    ],
)
def test_remote_endpoint_refuses_unsafe_urls(url: str) -> None:
    session = BeadsSession(
        RemoteEndpoint(url, "planted-dummy-token"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
    )
    with pytest.raises(ValueError):
        session.open()


@pytest.mark.parametrize(
    ("url", "token"),
    [
        ("http://127.0.0.1:8080", None),
        ("http://127.0.0.1:8080", "planted-dummy-token"),
        ("http://127.0.0.1:8080/", "planted-dummy-token"),
        ("HTTP://127.0.0.1:8080", "planted-dummy-token"),
        ("https://example.invalid", "planted-dummy-token"),
        ("HTTPS://Example.invalid", "planted-dummy-token"),
        ("https://[::1]:8443", "planted-dummy-token"),
        ("https://127.0.0.1:8443", "planted-dummy-token"),
    ],
)
def test_remote_endpoint_accepts_safe_urls(url: str, token: str | None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        RemoteEndpoint(url, token),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ):
        pass


@pytest.mark.parametrize("url", ["https://example.invalid", "http://example.invalid"])
def test_remote_endpoint_requires_token_off_loopback(url: str) -> None:
    session = BeadsSession(
        RemoteEndpoint(url),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
    )
    with pytest.raises(ValueError):
        session.open()


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080?x=1",
        "http://127.0.0.1:8080/?x=1",
        "http://127.0.0.1:8080?",
        "http://127.0.0.1:8080#frag",
        "http://127.0.0.1:8080/#",
        "https://example.invalid?x=1",
        "https://example.invalid#frag",
        "http://127.0.0.1:80",
        "http://127.0.0.1:80/",
        "http://127.0.0.1",
    ],
)
def test_remote_endpoint_refuses_query_fragment_and_port_80(url: str) -> None:
    session = BeadsSession(
        RemoteEndpoint(url, "planted-dummy-token"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
    )
    with pytest.raises(ValueError):
        session.open()


def _auth_headers_seen(token: str | None) -> list[str | None]:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=context())
        return httpx.Response(200, json={"items": [], "has_more": False})

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080", token),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ):
        pass
    return seen


@pytest.mark.parametrize("token", ["", " ", "\t \n"])
def test_blank_token_on_loopback_is_tokenless(token: str) -> None:
    assert set(_auth_headers_seen(token)) == {None}


def test_token_is_trimmed() -> None:
    assert set(_auth_headers_seen("  planted-dummy-token \n")) == {"Bearer planted-dummy-token"}


@pytest.mark.parametrize("token", ["", "   "])
def test_blank_token_off_loopback_is_refused(token: str) -> None:
    session = BeadsSession(
        RemoteEndpoint("https://example.invalid", token),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
    )
    with pytest.raises(ValueError, match="bearer token"):
        session.open()


def test_parse_error_traceback_does_not_echo_userinfo() -> None:
    import traceback

    url = "https://planteduser:plantedpass@[::1/"
    session = BeadsSession(
        RemoteEndpoint(url, "planted-dummy-token"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(lambda _r: httpx.Response(500)),
    )
    with pytest.raises(ValueError) as info:
        session.open()
    rendered = "".join(traceback.format_exception(info.value))
    assert "planteduser" not in rendered
    assert "plantedpass" not in rendered
    assert info.value.__cause__ is None


def test_loopback_request_ignores_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    auth_seen: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            auth_seen.append(self.headers.get("Authorization"))
            if self.path == "/healthz":
                body = b'{"status": "ok"}'
            elif self.path == "/v0/beads/context":
                import json

                body = json.dumps(context()).encode()
            else:
                body = b'{"items": [], "has_more": false}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # Planted proxy on a dead loopback port: a request that honoured it would fail to connect.
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    try:
        with BeadsSession(
            RemoteEndpoint(f"http://127.0.0.1:{server.server_port}", "planted-dummy-token"),
            ExpectedContext("expected", "scratch"),
        ):
            pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert auth_seen
    assert set(auth_seen) == {"Bearer planted-dummy-token"}
