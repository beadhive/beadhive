"""HTTP seam checks exercise policy around generated models, without emulating Beads."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from bd_api_v0_client.models import (
    ApplyBatchRequest,
    ApplyCreateItem,
    ApplyDepAddItem,
    ApplyItem,
    ApplyItemKind,
    CreateIssueRequest,
    IssuesPage,
    Ref,
)
from beadhive_beads_client import (
    CLIENT_WIRE_REVISION,
    BeadsSession,
    CliCompatibilityRequired,
    ExpectedContext,
    IncompatibleService,
    IndeterminateWrite,
    LocalEndpoint,
    RemoteEndpoint,
    ServiceProblem,
    WireRevisionUnsupported,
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
        "bd_version": "1.3.4",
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


def context_v14(*, floor: int = 2, revision: int = 2) -> dict[str, object]:
    """A bd 1.4.0 context: the 1.3 members plus the wire-revision signal."""
    return {
        **context(),
        "bd_version": "1.4.0",
        "wire_revision": revision,
        "min_client_wire_revision": floor,
    }


def _negotiating_session(
    seen: list[httpx.Request], served: dict[str, object] | httpx.Response
) -> BeadsSession:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            if isinstance(served, httpx.Response):
                return served
            return httpx.Response(200, json=served)
        return httpx.Response(200, json={"items": [], "has_more": False})

    return BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    )


_DUE_ROW = {
    "dependency_count": 0,
    "dependent_count": 0,
    "comment_count": 0,
    "id": "bh-1",
    "title": "snoozed",
    "priority": 2,
    "status": "deferred",
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-01-01T00:00:00Z",
}


def _opening_reads(*, filters: bool, due: list[dict[str, object]]) -> list[httpx.Request]:
    """The store reads opening a session makes, on a server with or without the list filters."""
    seen: list[httpx.Request] = []
    served = context_v14() if filters else context()
    if filters:
        served["capabilities"] = [*CAPABILITIES, "issues.list.filters"]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=served)
        rows = due if request.url.path == "/v0/beads/issues" else []
        return httpx.Response(200, json={"items": rows, "has_more": False})

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ):
        pass
    return seen[2:]


def test_opening_asks_only_whether_a_defer_is_due_when_the_server_can_say() -> None:
    before = datetime.now(UTC)
    [asked] = _opening_reads(filters=True, due=[])
    after = datetime.now(UTC)

    assert asked.url.path == "/v0/beads/issues"
    params = asked.url.params
    assert (params["status"], params["limit"]) == ("deferred", "1")
    # every kind of row the wake sweeps
    for flag in ("all", "include_gates", "include_infra", "include_templates", "include_ephemeral"):
        assert params[flag] == "true", flag
    due_before = datetime.fromisoformat(params["defer_before"])
    assert due_before.utcoffset() == timedelta(0)
    # a minute past this clock: a service whose store is a little ahead is not missed
    assert before + timedelta(seconds=60) <= due_before <= after + timedelta(seconds=60)


def test_opening_follows_a_due_defer_with_the_ready_read_that_wakes_it() -> None:
    reads = _opening_reads(filters=True, due=[_DUE_ROW])
    assert [r.url.path for r in reads] == ["/v0/beads/issues", "/v0/beads/ready"]
    assert reads[1].url.params["limit"] == "1"


def test_opening_reads_ready_work_on_a_server_that_cannot_filter_on_the_defer_date() -> None:
    [read] = _opening_reads(filters=False, due=[_DUE_ROW])
    assert read.url.path == "/v0/beads/ready"
    assert read.url.params["limit"] == "1"


@pytest.mark.parametrize(
    ("served", "server_revision", "negotiated"),
    [
        pytest.param(context(), None, 1, id="bd-1.3-pre-signal"),
        pytest.param(context_v14(), 2, 2, id="bd-1.4"),
        pytest.param(context_v14(revision=3), 3, 3, id="newer-server-still-serving-2"),
    ],
)
def test_negotiation_tolerates_a_pre_signal_server_and_sends_both_headers(
    served: dict[str, object], server_revision: int | None, negotiated: int
) -> None:
    seen: list[httpx.Request] = []
    with _negotiating_session(seen, served) as session:
        assert session.context is not None
        assert session.server_wire_revision == server_revision
        assert session.wire_revision == negotiated
        session.list_issues(limit=1)
    # Every request declares the client's revision, including the context handshake itself.
    assert CLIENT_WIRE_REVISION == 2
    assert all(r.headers["Bd-Wire-Revision"] == "2" for r in seen)
    paths = [r.url.path for r in seen]
    assert paths[:3] == ["/healthz", "/v0/beads/context", "/v0/beads/ready"]
    # The project stamp follows the handshake, which is where the id is learned.
    assert "Bd-Project-Id" not in seen[1].headers
    assert all(r.headers["Bd-Project-Id"] == "expected" for r in seen[2:])


def test_a_server_floor_above_the_client_revision_fails_before_any_work_read() -> None:
    seen: list[httpx.Request] = []
    session = _negotiating_session(seen, context_v14(floor=3, revision=3))
    with pytest.raises(WireRevisionUnsupported, match="floor 3"):
        session.open()
    assert [r.url.path for r in seen] == ["/healthz", "/v0/beads/context"]
    assert session.context is None


def test_a_wire_revision_refusal_is_not_retried_and_keeps_the_problem() -> None:
    seen: list[httpx.Request] = []
    refusal = httpx.Response(
        400,
        json={
            "status": 400,
            "title": "Bad Request",
            "code": "invalid_argument",
            "request_id": "r1",
            "param": "Bd-Wire-Revision",
            "reason": "wire_revision_unsupported",
            "min_wire_revision": 3,
            "wire_revision": 4,
        },
    )
    session = _negotiating_session(seen, refusal)
    with pytest.raises(WireRevisionUnsupported, match="floor 3") as failure:
        session.open()
    assert failure.value.problem is not None
    assert failure.value.problem.min_wire_revision == 3
    assert not isinstance(failure.value.__cause__, ServiceProblem)


def test_a_context_with_half_the_wire_signal_is_refused() -> None:
    served = {**context(), "wire_revision": 2}
    with pytest.raises(IncompatibleService, match="only wire_revision"):
        _negotiating_session([], served).open()


#: Every defaulted request input the bd 1.3.0-generated client already had. A 1.3.x server
#: knows each, so the session sends them as before; anything defaulted beyond this set must be in
#: the session's post-1.3 omission table, or a 1.3.x server refuses the request.
_DEFAULTED_INPUTS_KNOWN_TO_1_3 = frozenset(
    {
        "ApplyBatchRequest.force_id_prefix",
        "ApplyBatchRequest.skip_per_edge_cycle_check",
        "ApplyCloseItem.force",
        "ApplyCreateItem.ephemeral",
        "ApplyCreateItem.no_history",
        "ApplyUpdateItem.force_assignee_transfer",
        "ApplyUpdateItem.force_close_policy",
        "BatchCloseRequest.force",
        "CloseIssueRequest.force",
        "CreateIssueDependency.reverse",
        "CreateIssueRequest.ephemeral",
        "CreateIssueRequest.force_id_prefix",
        "CreateIssueRequest.inherit_labels_from_parent",
        "CreateIssueRequest.no_history",
        "DeleteIssuesRequest.cascade",
        "DeleteIssuesRequest.dry_run",
        "DeleteIssuesRequest.force",
        "ReleaseIssueRequest.force",
        "SweepRequest.dry_run",
        "SweepRequest.protect_referenced",
        "UpdateIssueRequest.force_assignee_transfer",
        "UpdateIssueRequest.force_close_policy",
        "claim_next_issue.include_deferred",
        "claim_next_issue.include_ephemeral",
        "claim_next_issue.sort",
        "count_issues.empty_description",
        "count_issues.include_infra",
        "count_issues.no_assignee",
        "count_issues.no_labels",
        "count_ready_work.include_deferred",
        "count_ready_work.include_ephemeral",
        "get_dependency_tree.direction",
        "get_dependency_tree.max_depth",
        "get_issue.brief_deps",
        "get_issue.include_comments",
        "get_issue.include_dependents",
        "get_stats.skip_blocked",
        "list_events.limit",
        "list_issues.all_",
        "list_issues.brief",
        "list_issues.include_ephemeral",
        "list_issues.include_gates",
        "list_issues.include_infra",
        "list_issues.include_templates",
        "list_issues.limit",
        "list_issues.sort",
        "list_ready_work.brief",
        "list_ready_work.include_deferred",
        "list_ready_work.include_ephemeral",
        "list_ready_work.limit",
        "list_ready_work.sort",
        "query_issues.all_",
        "query_issues.limit",
        "query_issues.reverse",
    }
)


def _generated_defaulted_inputs() -> set[str]:
    """``Model.member`` / ``operation.param`` for every request input the generator defaults."""
    import importlib
    import inspect
    import pkgutil

    import attrs

    from bd_api_v0_client import models
    from bd_api_v0_client.api import default
    from bd_api_v0_client.types import UNSET

    found: set[str] = set()
    for name in models.__all__:
        cls = getattr(models, name)
        if attrs.has(cls):
            found |= {
                f"{name}.{member.name}"
                for member in attrs.fields(cls)
                if member.init
                and member.default is not attrs.NOTHING
                and member.default is not UNSET
                and not isinstance(member.default, attrs.Factory)  # type: ignore[arg-type]
            }
    for module in pkgutil.iter_modules(default.__path__):
        operation = importlib.import_module(f"{default.__name__}.{module.name}")
        found |= {
            f"{module.name}.{param.name}"
            for param in inspect.signature(operation.sync_detailed).parameters.values()
            if param.default is not inspect.Parameter.empty and param.default is not UNSET
        }
    return found


def test_every_post_1_3_defaulted_input_is_omitted_at_its_default() -> None:
    from beadhive_beads_client.session import (
        _POST_1_3_DEFAULTED_MEMBERS,
        _POST_1_3_DEFAULTED_PARAMS,
    )

    omitted = {
        f"{owner}.{name}"
        for table in (_POST_1_3_DEFAULTED_MEMBERS, _POST_1_3_DEFAULTED_PARAMS)
        for owner, names in table.items()
        for name in names
    }
    assert not omitted & _DEFAULTED_INPUTS_KNOWN_TO_1_3
    assert _generated_defaulted_inputs() == omitted | _DEFAULTED_INPUTS_KNOWN_TO_1_3


def _write_recording_session(seen: list[httpx.Request]) -> BeadsSession:
    """A 1.3-shaped server that records every request and loses every write reply."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            writes = ["issues.update", "issues.close", "issues.batchApply"]
            return httpx.Response(200, json={**context(), "capabilities": CAPABILITIES + writes})
        if request.method == "GET":
            return httpx.Response(200, json={"items": [], "has_more": False})
        raise httpx.ReadTimeout("reply lost")

    return BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    )


def test_list_issues_sends_no_post_1_3_parameter_a_1_3_server_would_refuse() -> None:
    seen: list[httpx.Request] = []
    with _write_recording_session(seen) as session:
        session.list_issues(limit=1)
    params = seen[-1].url.params
    for name in ("no_assignee", "no_labels", "no_parent", "pinned", "no_pinned", "overdue"):
        assert name not in params
    assert {"deferred", "empty_description"}.isdisjoint(params)
    assert params["include_gates"] == "false"


def test_write_bodies_omit_post_1_3_members_at_their_default_only() -> None:
    from bd_api_v0_client.models import (
        ApplyPatchBody,
        ApplyUpdateItem,
        CloseIssueRequest,
        IssuePatchBody,
        UpdateIssueRequest,
    )

    seen: list[httpx.Request] = []
    plain = UpdateIssueRequest(actor="agent", patch=IssuePatchBody(title="t"))
    claiming = UpdateIssueRequest(actor="agent", patch=IssuePatchBody(), claim=True)
    batch = ApplyBatchRequest(
        actor="agent",
        items=[
            ApplyItem(
                kind=ApplyItemKind.UPDATE,
                update=ApplyUpdateItem(target=Ref(id="bh-1"), patch=ApplyPatchBody(title="t")),
            )
        ],
    )
    with _write_recording_session(seen) as session:
        for send in (
            lambda: session.update_issue("bh-1", plain),
            lambda: session.update_issue("bh-1", claiming),
            lambda: session.close_issue("bh-1", CloseIssueRequest(actor="agent")),
            lambda: session.batch_apply(batch),
        ):
            with pytest.raises(IndeterminateWrite):
                send()
    import json

    bodies = [json.loads(request.content) for request in seen if request.method != "GET"]
    assert bodies[0] == {
        "actor": "agent",
        "patch": {"title": "t"},
        "force_close_policy": False,
        "force_assignee_transfer": False,
    }
    assert bodies[1]["claim"] is True
    assert {"force_notes_overwrite", "allow_template"}.isdisjoint(bodies[1])
    assert "auto_close_molecule" not in bodies[2]
    assert "force_notes_overwrite" not in bodies[3]["items"][0]["update"]
    assert bodies[3]["items"][0]["update"]["force_close_policy"] is False
    # The caller's models are untouched: the omission is a copy.
    assert plain.claim is False and batch.items[0].update.force_notes_overwrite is False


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
        ("1.3.4", True),
        ("v1.3.4", True),
        ("1.3.5", True),
        ("1.3.4-rc1", True),
        ("1.3.3", False),
        ("1.3.1", False),
        ("1.3.0", False),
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
def test_bd_version_range_is_min_1_3_4_below_2(version: str | None, supported: bool) -> None:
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


# ---- capability-gated (bd 1.4.0) operations, bh-ubbsc9 ------------------------------------------

_STAMP = "2026-12-14T10:00:00Z"
_ISSUE = {"id": "bx-1", "title": "one", "priority": 2, "created_at": _STAMP, "updated_at": _STAMP}
_GATED_CAPABILITIES = [
    "blocked.list",
    "issues.batchGet",
    "issues.heartbeat",
    "issues.reclaim",
    "issues.advanceMolecule",
]

#: One served answer per gated operation, keyed by (method, path) as the 1.4.0 spec routes it.
_GATED_ANSWERS: dict[tuple[str, str], dict[str, object]] = {
    ("GET", "/v0/beads/blocked"): {
        "items": [{**_ISSUE, "blocked_by_count": 1, "blocked_by": ["bx-0"]}],
        "has_more": False,
    },
    ("POST", "/v0/beads/issues:batchGet"): {
        "issues": [{**_ISSUE, "revision": "r7"}],
        "missing": ["bx-404"],
    },
    ("POST", "/v0/beads/issues/bx-1:heartbeat"): {
        "id": "bx-1",
        "holder": "agent",
        "heartbeat_at": _STAMP,
        "lease_expires_at": "2026-12-14T10:05:00Z",
        "rearmed": False,
    },
    ("POST", "/v0/beads/issues:reclaim"): {
        "reclaimed": [{"id": "bx-1", "previous_owner": "gone", "revision": "r8"}]
    },
    ("POST", "/v0/beads/issues/bx-1:advanceMolecule"): {
        "closed_step": {**_ISSUE, "status": "closed"},
        "complete": False,
        "claimed": True,
        "molecule_id": "bx-epic",
        "next_step": {**_ISSUE, "id": "bx-2", "assignee": "agent"},
    },
}


def _gated_session(
    seen: list[httpx.Request],
    *,
    v14: bool,
    answers: dict[tuple[str, str], object] | None = None,
) -> BeadsSession:
    """A bd 1.4.0 server advertising every gated capability, or a 1.3.x one advertising none."""
    served = (
        {**context_v14(), "capabilities": [*CAPABILITIES, *_GATED_CAPABILITIES]}
        if v14
        else context()
    )
    table = {**_GATED_ANSWERS, **(answers or {})}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(200, json=served)
        if request.url.path == "/v0/beads/ready":
            return httpx.Response(200, json={"items": [], "has_more": False})
        answer = table[(request.method, request.url.path)]
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(200, json=answer)

    return BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    )


def _gated_calls() -> dict[str, tuple[object, ...]]:
    """Each gated session method (the matrix's ``api_ready_when.session_method``) with sample
    arguments, its capability, the request it must send and the typed answer it returns."""
    from bd_api_v0_client.models import (
        AdvanceMoleculeRequest,
        AdvanceMoleculeResponse,
        BatchGetIssuesResult,
        BlockedPage,
        HeartbeatIssueRequest,
        HeartbeatIssueResponse,
        ReclaimIssuesRequest,
        ReclaimIssuesResult,
    )

    return {
        "list_blocked": (
            "blocked.list",
            lambda s: s.list_blocked(parent="bx-epic", label=["a"]),
            ("GET", "/v0/beads/blocked"),
            BlockedPage,
        ),
        "batch_get_issues": (
            "issues.batchGet",
            lambda s: s.batch_get_issues(["bx-1", "bx-404"]),
            ("POST", "/v0/beads/issues:batchGet"),
            BatchGetIssuesResult,
        ),
        "heartbeat_issue": (
            "issues.heartbeat",
            lambda s: s.heartbeat_issue("bx-1", HeartbeatIssueRequest(actor="agent")),
            ("POST", "/v0/beads/issues/bx-1:heartbeat"),
            HeartbeatIssueResponse,
        ),
        "reclaim_issues": (
            "issues.reclaim",
            lambda s: s.reclaim_issues(ReclaimIssuesRequest(actor="clock", ids=["bx-1"])),
            ("POST", "/v0/beads/issues:reclaim"),
            ReclaimIssuesResult,
        ),
        "advance_molecule": (
            "issues.advanceMolecule",
            lambda s: s.advance_molecule(
                "bx-1", AdvanceMoleculeRequest(actor="agent", auto_claim=True)
            ),
            ("POST", "/v0/beads/issues/bx-1:advanceMolecule"),
            AdvanceMoleculeResponse,
        ),
    }


def _gated_rows() -> dict[str, dict[str, object]]:
    from beadhive_beads_client import load_operation_matrix

    return {
        row["name"]: row["api_ready_when"]
        for row in load_operation_matrix()["operations"]
        if "api_ready_when" in row
    }


def test_every_gated_matrix_row_names_a_tested_session_method_and_its_capability() -> None:
    calls = _gated_calls()
    rows = _gated_rows()
    assert sorted(gate["session_method"] for gate in rows.values()) == sorted(calls)
    for gate in rows.values():
        assert gate["capability"] == calls[str(gate["session_method"])][0]
    assert sorted(gate["capability"] for gate in rows.values()) == sorted(_GATED_CAPABILITIES)


@pytest.mark.parametrize("method", sorted(_gated_calls()))
def test_gated_method_calls_the_api_on_a_server_advertising_its_capability(method: str) -> None:
    capability, call, (verb, path), model = _gated_calls()[method]
    seen: list[httpx.Request] = []
    with _gated_session(seen, v14=True) as session:
        sent = len(seen)
        answer = call(session)  # type: ignore[operator]
    assert isinstance(answer, model)  # type: ignore[arg-type]
    assert [(r.method, r.url.path) for r in seen[sent:]] == [(verb, path)]
    assert seen[-1].headers["Bd-Project-Id"] == "expected"


@pytest.mark.parametrize("method", sorted(_gated_calls()))
def test_gated_method_raises_cli_compatibility_on_a_1_3_server_before_sending(method: str) -> None:
    from beadhive_beads_client import CapabilityMissing, capability_gated_operations

    capability, call, _request, _model = _gated_calls()[method]
    seen: list[httpx.Request] = []
    with _gated_session(seen, v14=False) as session:
        sent = len(seen)
        with pytest.raises(CliCompatibilityRequired) as refusal:
            call(session)  # type: ignore[operator]
        assert len(seen) == sent
    assert refusal.value.capability == capability
    assert not isinstance(refusal.value, CapabilityMissing)
    for row in capability_gated_operations()[str(capability)]:
        assert row in str(refusal.value)


def test_gated_methods_refuse_a_closed_session() -> None:
    session = _gated_session([], v14=True)
    with pytest.raises(RuntimeError, match="not open"):
        session.list_blocked()


def test_gated_request_bodies_and_query_match_the_spec() -> None:
    import json

    seen: list[httpx.Request] = []
    with _gated_session(seen, v14=True) as session:
        calls = _gated_calls()
        for method in calls:
            calls[method][1](session)  # type: ignore[operator]
        session.list_blocked()
    by_path = {r.url.path: r for r in seen}
    blocked = [r for r in seen if r.url.path == "/v0/beads/blocked"]
    assert dict(blocked[0].url.params) == {"parent": "bx-epic", "label": "a"}
    assert dict(blocked[1].url.params) == {}  # filters left None are not sent
    assert json.loads(by_path["/v0/beads/issues:batchGet"].content) == {"ids": ["bx-1", "bx-404"]}
    assert json.loads(by_path["/v0/beads/issues/bx-1:heartbeat"].content) == {"actor": "agent"}
    assert json.loads(by_path["/v0/beads/issues:reclaim"].content) == {
        "actor": "clock",
        "ids": ["bx-1"],
    }
    assert json.loads(by_path["/v0/beads/issues/bx-1:advanceMolecule"].content) == {
        "actor": "agent",
        "auto_claim": True,
    }


def test_advance_molecule_omits_auto_claim_at_its_default() -> None:
    import json

    from bd_api_v0_client.models import AdvanceMoleculeRequest

    seen: list[httpx.Request] = []
    with _gated_session(seen, v14=True) as session:
        session.advance_molecule("bx-1", AdvanceMoleculeRequest(actor="agent"))
    assert json.loads(seen[-1].content) == {"actor": "agent"}


def test_gated_answers_decode_to_the_typed_models() -> None:
    from bd_api_v0_client.models import HeartbeatIssueRequest, ReclaimIssuesRequest

    with _gated_session([], v14=True) as session:
        blocked = session.list_blocked()
        assert [(i.id, i.blocked_by) for i in blocked.items] == [("bx-1", ["bx-0"])]
        got = session.batch_get_issues(["bx-1", "bx-404"])
        assert [(i.id, i.revision) for i in got.issues] == [("bx-1", "r7")]
        assert got.missing == ["bx-404"]
        beat = session.heartbeat_issue("bx-1", HeartbeatIssueRequest(actor="agent"))
        assert (beat.holder, beat.rearmed) == ("agent", False)
        swept = session.reclaim_issues(ReclaimIssuesRequest(actor="clock"))
        assert [(r.id, r.previous_owner) for r in swept.reclaimed] == [("bx-1", "gone")]


def test_blocked_listing_claiming_more_is_refused_not_read_as_whole() -> None:
    truncated = {("GET", "/v0/beads/blocked"): {"items": [], "has_more": True}}
    with _gated_session([], v14=True, answers=truncated) as session:
        with pytest.raises(IncompatibleService, match="has_more"):
            session.list_blocked()


def test_batch_get_refuses_more_ids_than_the_request_cap_before_sending() -> None:
    from beadhive_beads_client import BATCH_GET_MAX_IDS

    seen: list[httpx.Request] = []
    with _gated_session(seen, v14=True) as session:
        sent = len(seen)
        with pytest.raises(ValueError, match="cap"):
            session.batch_get_issues([f"bx-{n}" for n in range(BATCH_GET_MAX_IDS + 1)])
        assert len(seen) == sent
        assert session.batch_get_issues([]) is not None  # empty is legal


def test_gated_reads_time_out_as_reads_and_writes_are_indeterminate() -> None:
    from bd_api_v0_client.models import (
        AdvanceMoleculeRequest,
        HeartbeatIssueRequest,
        ReclaimIssuesRequest,
    )
    from beadhive_beads_client import SessionTimeout

    lost = httpx.ReadTimeout("lost")
    answers: dict[tuple[str, str], object] = {key: lost for key in _GATED_ANSWERS}
    with _gated_session([], v14=True, answers=answers) as session:
        with pytest.raises(SessionTimeout):
            session.list_blocked()
        with pytest.raises(SessionTimeout):
            session.batch_get_issues(["bx-1"])
        with pytest.raises(IndeterminateWrite):
            session.heartbeat_issue("bx-1", HeartbeatIssueRequest(actor="agent"))
        with pytest.raises(IndeterminateWrite):
            session.reclaim_issues(ReclaimIssuesRequest(actor="clock"))
        with pytest.raises(IndeterminateWrite):
            session.advance_molecule("bx-1", AdvanceMoleculeRequest(actor="agent"))


def test_a_refused_gated_write_is_a_typed_problem() -> None:
    from bd_api_v0_client.models import HeartbeatIssueRequest

    problem = {
        "status": 409,
        "title": "Conflict",
        "code": "not_holder",
        "request_id": "r1",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v0/beads/context":
            return httpx.Response(
                200, json={**context_v14(), "capabilities": [*CAPABILITIES, "issues.heartbeat"]}
            )
        if request.url.path == "/v0/beads/ready":
            return httpx.Response(200, json={"items": [], "has_more": False})
        return httpx.Response(409, json=problem)

    with BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext("expected", "scratch"),
        transport=httpx.MockTransport(handler),
    ) as session:
        with pytest.raises(ServiceProblem) as refusal:
            session.heartbeat_issue("bx-1", HeartbeatIssueRequest(actor="other"))
    assert refusal.value.problem.code == "not_holder"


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
