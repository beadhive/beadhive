"""Session-served shell writes (bh-tue9d1): label add/remove, comment add, dependency add/remove
and a one-key metadata document ride the Beads session a seam already holds, through the
operation matrix, and land the SAME bead state as the ``bd`` CLI route.

One in-memory :class:`World` backs both fakes — the httpx fake service (API route) and the ``bd``
process fake (CLI route) — so "identical bead state" is a plain equality of two worlds after the
same sequence of writes. The remaining tests pin the route rules: nothing is bound means the CLI,
a write the session declines before sending (no capability, no actor) falls to the CLI for that
write only, and a write that was SENT and came back refused or unknown is reported and never
replayed through ``bd``.
"""

from __future__ import annotations

import copy
import json
import subprocess
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from beadhive import bd, beads_routing
from beadhive_beads_client import BeadsSession, ExpectedContext, RemoteEndpoint

STAMP = "2026-01-01T00:00:00+00:00"
WRITE_CAPABILITIES = [
    "project.enforce",
    "issues.get",
    "issues.update",
    "issues.addComment",
    "issues.casMetadata",
    "dependencies.add",
    "dependencies.remove",
]
SEED = {"w-1": {}, "w-2": {}}


class World:
    """Bead state: labels, comments, dependency edges and metadata per bead."""

    def __init__(self) -> None:
        self.beads: dict[str, dict[str, Any]] = {
            bead: {"labels": [], "comments": [], "metadata": {}, **extra}
            for bead, extra in SEED.items()
        }
        self.edges: list[tuple[str, str, str]] = []

    def state(self) -> dict[str, Any]:
        return {
            "beads": copy.deepcopy(self.beads),
            "edges": sorted(self.edges),
        }

    # one implementation of every write, shared by both routes
    def label_add(self, bead: str, label: str) -> None:
        if label not in self.beads[bead]["labels"]:
            self.beads[bead]["labels"].append(label)

    def label_remove(self, bead: str, label: str) -> None:
        if label in self.beads[bead]["labels"]:
            self.beads[bead]["labels"].remove(label)

    def comment(self, bead: str, author: str, text: str) -> None:
        self.beads[bead]["comments"].append([author, text])

    def dep_add(self, source: str, target: str, type_: str) -> None:
        edge = (source, target, type_)
        if edge not in self.edges:
            self.edges.append(edge)

    def dep_remove(self, source: str, target: str) -> None:
        self.edges = [e for e in self.edges if e[:2] != (source, target)]

    def set_document(self, bead: str, key: str, document: Any) -> None:
        self.beads[bead]["metadata"][key] = document


def _issue(world: World, bead: str) -> dict[str, Any]:
    row = world.beads[bead]
    return {
        "id": bead,
        "title": bead,
        "priority": 2,
        "created_at": STAMP,
        "updated_at": STAMP,
        "status": "open",
        "issue_type": "task",
        "labels": list(row["labels"]),
        "metadata": dict(row["metadata"]),
    }


class Service:
    """An httpx fake of the write routes over a :class:`World`."""

    def __init__(self, world: World, capabilities: list[str] | None = None) -> None:
        self.world = world
        self.capabilities = WRITE_CAPABILITIES if capabilities is None else capabilities
        self.requests: list[httpx.Request] = []
        self.refuse: str | None = None  # a path suffix answered 409
        self.lose: str | None = None  # a path suffix whose response is lost (transport error)

    def _problem(self, status: int, code: str) -> httpx.Response:
        return httpx.Response(
            status, json={"status": status, "title": code, "code": code, "request_id": "r"}
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/v0/beads/context":
            return httpx.Response(
                200,
                json={
                    "api_version": "v0",
                    "bd_version": "1.3.4",
                    "schema_version": 1,
                    "backend": "dolt",
                    "dolt_mode": "server",
                    "database": "db",
                    "project_id": "p",
                    "capabilities": self.capabilities,
                },
            )
        if request.url.params.get("assignee") == "bh:readiness-probe":
            return httpx.Response(200, json={"items": [], "has_more": False})
        self.requests.append(request)
        if self.lose and path.endswith(self.lose):
            raise httpx.ConnectError("response lost", request=request)
        if self.refuse and path.endswith(self.refuse):
            return self._problem(409, "refused")
        body = json.loads(request.content or b"{}")
        world = self.world
        if path == "/v0/beads/dependencies:add":
            added = []
            for edge in body["edges"]:
                world.dep_add(edge["issue_id"], edge["depends_on_id"], edge["type"])
                added.append(edge)
            return httpx.Response(200, json={"added": added})
        if path == "/v0/beads/dependencies:remove":
            world.dep_remove(body["issue_id"], body["depends_on_id"])
            return httpx.Response(200, json={"removed": True})
        bead = path.rsplit("/", 1)[-1].split(":")[0]
        if path.endswith("/comments"):
            bead = path.split("/")[-2]
        if bead not in world.beads:
            return self._problem(404, "not_found")
        if path.endswith("/comments"):
            world.comment(bead, body["author"], body["text"])
            return httpx.Response(
                200,
                json={
                    "id": "c1",
                    "issue_id": bead,
                    "author": body["author"],
                    "text": body["text"],
                    "created_at": STAMP,
                },
            )
        if path.endswith(":casMetadata"):
            current = world.beads[bead]["metadata"]
            if "expected" in body and current.get(body["key"]) != body["expected"]:
                return httpx.Response(
                    200, json={"swapped": False, "current": current.get(body["key"])}
                )
            if "expected" not in body and body["key"] in current:
                return httpx.Response(200, json={"swapped": False, "current": current[body["key"]]})
            world.set_document(bead, body["key"], body["value"])
            return httpx.Response(200, json={"swapped": True})
        if request.method == "PATCH":
            patch = body["patch"]
            for label in patch.get("add_labels", []):
                world.label_add(bead, label)
            for label in patch.get("remove_labels", []):
                world.label_remove(bead, label)
            return httpx.Response(
                200,
                json={"issue": _issue(world, bead), "changed": True, "revision": "1"},
            )
        return httpx.Response(200, json={"revision": "0", **_issue(world, bead)})

    def session(self) -> BeadsSession:
        return BeadsSession(
            RemoteEndpoint("http://127.0.0.1:9"),
            ExpectedContext("p", "db", required_capabilities=frozenset({"project.enforce"})),
            transport=httpx.MockTransport(self.handle),
        )

    def writes(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests if r.method != "GET"]


class FakeBd:
    """``bd._run``: applies the CLI spelling of each write to the same :class:`World`."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        args = list(cmd[1:])
        actor = ""
        while args and args[0] in ("-C", "--actor"):
            if args[0] == "--actor":
                actor = args[1]
            args = args[2:]
        self.calls.append(args)
        world = self.world
        match args:
            case ["label", "add", bead, label]:
                world.label_add(bead, label)
            case ["label", "remove", bead, label]:
                world.label_remove(bead, label)
            case ["comments", "add", bead, body, *rest]:
                author = rest[1] if rest[:1] == ["--author"] else actor
                world.comment(bead, author, body)
            case ["dep", "add", source, target, "-t", type_]:
                world.dep_add(source, target, type_)
            case ["dep", "remove", source, target]:
                world.dep_remove(source, target)
            case ["update", bead, "--metadata", "@/dev/stdin"]:
                for key, document in json.loads(kwargs["text_input"]).items():
                    world.set_document(bead, key, document)
            case _:
                return subprocess.CompletedProcess(cmd, 1, "", f"Error: unexpected bd {args}")
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def cli(monkeypatch, world) -> FakeBd:
    fake = FakeBd(world)
    monkeypatch.setattr(bd, "_run", fake)
    return fake


@pytest.fixture
def no_bd(monkeypatch):
    def refuse(cmd, **_kwargs):
        raise AssertionError(f"a session-served write spawned bd: {cmd}")

    monkeypatch.setattr(bd, "_run", refuse)


# Each case: the shell call (through ``bd.routes``) and what it must leave in the world.
Write = Callable[[Any], Any]
CASES: dict[str, Write] = {
    "label add": lambda r: r.issue_add_label("w-1", "wave:x", actor="dev/a"),
    "label remove": lambda r: (
        r.issue_add_label("w-1", "review:pending", actor="dev/a"),
        r.issue_remove_label("w-1", "review:pending", actor="dev/a", capture=True),
    ),
    "comment add": lambda r: r.comment_add("w-1", "hello", actor="ops/a"),
    "comment add authored": lambda r: r.comment_add_authored(
        "w-1", "double claim", author="bh", actor="bh"
    ),
    "dependency add": lambda r: r.dependency_add("w-1", "w-2", "blocks", actor="dev/a"),
    "dependency remove": lambda r: (
        r.dependency_add("w-1", "w-2", "tracks", actor="dev/a"),
        r.dependency_remove("w-1", "w-2", actor="dev/a"),
    ),
    "metadata document": lambda r: (
        r.issue_set_metadata_document("w-1", "intake.thread", {"seq": 1, "t": "é"}, actor="x/a"),
        r.issue_set_metadata_document("w-1", "intake.thread", {"seq": 2}, actor="x/a"),
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_api_and_cli_routes_leave_identical_bead_state(case, tmp_path, monkeypatch):
    cli_world, api_world = World(), World()

    monkeypatch.setattr(bd, "_run", FakeBd(cli_world))
    result = CASES[case](bd.routes(tmp_path))
    cli_calls = bd._run.calls
    assert cli_calls, "the CLI route spawned nothing"

    service = Service(api_world)
    monkeypatch.setattr(bd, "_run", lambda cmd, **_: pytest.fail(f"spawned bd: {cmd}"))
    with service.session() as session, beads_routing.bind_session(tmp_path, session):
        served = CASES[case](bd.routes(tmp_path))

    assert api_world.state() == cli_world.state()
    assert service.writes(), "the API route sent nothing"
    last = served[-1] if isinstance(served, tuple) else served
    assert last.returncode == 0
    del result


def test_every_session_write_is_a_matrix_call(tmp_path, world, no_bd, monkeypatch):
    """The session method is the one the matrix names, never picked in the shell: spy on
    ``RoutingTable.call_api`` and require each write to name its operation row."""
    core = pytest.importorskip("beadhive_core")
    named: list[str] = []
    real = type(core.default_table()).call_api

    def spy(self, session, name, *args, **kwargs):
        named.append(name)
        return real(self, session, name, *args, **kwargs)

    monkeypatch.setattr(type(core.default_table()), "call_api", spy)
    service = Service(world)
    with service.session() as session, beads_routing.bind_session(tmp_path, session):
        r = bd.routes(tmp_path)
        r.issue_add_label("w-1", "a", actor="d")
        r.comment_add("w-1", "t", actor="d")
        r.dependency_add("w-1", "w-2", "blocks", actor="d")
        r.dependency_remove("w-1", "w-2", actor="d")
        r.issue_set_metadata_document("w-1", "k", {"v": 1}, actor="d")

    assert named == [
        "plan.labels.update",
        "work.feedback.comment.add",
        "work.dependencies.add",
        "work.dependencies.remove",
        "work.issue.get",
        "plan.metadata.compare-and-set",
    ]


# ---- the route rules ----------------------------------------------------------------------


def test_with_no_session_bound_every_write_is_the_cli(tmp_path, world, cli):
    result = bd.routes(tmp_path).issue_add_label("w-1", "x", actor="dev/a")
    assert result.returncode == 0
    assert cli.calls == [["label", "add", "w-1", "x"]]
    assert world.beads["w-1"]["labels"] == ["x"]


def test_a_session_for_another_directory_is_not_consulted(tmp_path, world, cli):
    other = tmp_path / "wt"
    other.mkdir()
    service = Service(world)
    with service.session() as session, beads_routing.bind_session(tmp_path / "main", session):
        bd.routes(other).issue_add_label("w-1", "x", actor="dev/a")
    assert cli.calls == [["label", "add", "w-1", "x"]]
    assert service.writes() == []


def test_a_write_without_an_actor_is_declined_before_sending_and_runs_on_the_cli(
    tmp_path, world, cli
):
    service = Service(world)
    with service.session() as session, beads_routing.bind_session(tmp_path, session):
        bd.routes(tmp_path).dependency_add("w-1", "w-2", "blocks")
    assert cli.calls == [["dep", "add", "w-1", "w-2", "-t", "blocks"]]
    assert service.writes() == []
    assert world.edges == [("w-1", "w-2", "blocks")]


def test_a_capability_the_service_lacks_declines_only_that_write(tmp_path, world, cli):
    no_comments = [c for c in WRITE_CAPABILITIES if c != "issues.addComment"]
    service = Service(world, no_comments)
    with service.session() as session, beads_routing.bind_session(tmp_path, session):
        routes = bd.routes(tmp_path)
        routes.comment_add("w-1", "hi", actor="dev/a")  # CLI: row not servable here
        routes.issue_add_label("w-1", "x", actor="dev/a")  # still the API
    assert cli.calls == [["comments", "add", "w-1", "hi"]]
    assert service.writes() == ["PATCH /v0/beads/issues/w-1"]
    assert world.beads["w-1"]["comments"] == [["dev/a", "hi"]]
    assert world.beads["w-1"]["labels"] == ["x"]


def test_a_refused_write_is_reported_and_never_replayed_through_bd(tmp_path, world, no_bd):
    service = Service(world)
    service.refuse = "/dependencies:add"
    with service.session() as session, beads_routing.bind_session(tmp_path, session):
        result = bd.routes(tmp_path).dependency_add("w-1", "w-2", "blocks", actor="dev/a")
    assert result.returncode == 1
    assert "refused" in bd.err_line(result)
    assert world.edges == []


def test_an_indeterminate_write_is_never_replayed_through_bd(tmp_path, world, no_bd):
    service = Service(world)
    service.lose = "/comments"
    with service.session() as session, beads_routing.bind_session(tmp_path, session):
        result = bd.routes(tmp_path).comment_add("w-1", "once", actor="dev/a")
    assert result.returncode == 1
    assert "outcome unknown" in bd.err_line(result)
    assert "never replayed" in result.stderr
    assert len(service.writes()) == 1  # sent once; bd (which would raise here) never spawned


def test_a_metadata_swap_lost_to_a_racing_write_writes_nothing(tmp_path, world, no_bd):
    class Racing(Service):
        def handle(self, request):
            if request.url.path.endswith(":casMetadata"):  # someone writes between read and swap
                world.set_document("w-1", "k", {"other": True})
            return super().handle(request)

    service = Racing(world)
    with service.session() as session, beads_routing.bind_session(tmp_path, session):
        result = bd.routes(tmp_path).issue_set_metadata_document(
            "w-1", "k", {"mine": True}, actor="dev/a"
        )
    assert result.returncode == 1 and "changed since it was read" in result.stderr
    assert world.beads["w-1"]["metadata"] == {"k": {"other": True}}


def test_a_forwarded_checkout_binds_no_session_writes(tmp_path, world, cli, monkeypatch):
    monkeypatch.setattr(beads_routing, "_forwarded", lambda main: True)
    service = Service(world)
    with service.session() as session, beads_routing.bind_session(tmp_path, session):
        bd.routes(tmp_path).issue_add_label("w-1", "x", actor="dev/a")
    assert cli.calls == [["label", "add", "w-1", "x"]]
    assert service.writes() == []
