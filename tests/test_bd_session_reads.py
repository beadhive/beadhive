"""Route-aware shell reads (bh-6jtufc): ``bd.show`` / ``child_rows`` / ``children`` and the config
reads ride the hive's Beads session when a seam that already holds one binds it.

Two halves, matching the bead's acceptance:

* **API route with an open session.** A real :class:`BeadsSession` over ``httpx.MockTransport``
  is bound with :func:`beadhive.beads_routing.bind_reads`; every read for that hive is answered
  over HTTP and no ``bd`` process is spawned (``bd._run`` refuses).
* **No session, another hive, or a read the API cannot answer exactly** — the ``bd`` subprocess
  route, with the same argv it always had.

The row shapes are the 1.3.4 measurement recorded in the bead notes: ``get_issue`` (no comments,
no dependents) and ``list_issues(parent, sort=priority)`` equal ``bd show`` / ``bd list --parent``
once timestamps are respelled ``Z``; the settings plane redacts by key NAME
(``bh.pairing.secret_scan.*`` is withheld), so a redacted row is never read as "unset".
"""

from __future__ import annotations

import contextvars
import datetime as _dt
import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from beadhive import (
    bd,
    beads_routing,
    engine,
    failover_reclaim,
    hive_forward,
    work_pairing_policy,
)
from beadhive_beads_client import BeadsSession, ExpectedContext, RemoteEndpoint

ALL_CAPABILITIES = [
    "project.enforce",
    "issues.get",
    "issues.list",
    "ready.list",
    "config.list",
    "config.get",
]
STAMP = "2026-01-01T00:00:00+00:00"


def _row(bead: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": bead,
        "title": f"title {bead}",
        "priority": 2,
        "created_at": STAMP,
        "updated_at": STAMP,
        "status": "open",
        "issue_type": "task",
        **extra,
    }


def _list_row(row: dict[str, Any]) -> dict[str, Any]:
    """A ``bd show``-shaped row as ``GET /v0/beads/issues`` lists it: counts, and its
    dependencies as bare edges rather than embedded issues."""
    out = {k: v for k, v in row.items() if k not in ("revision", "comments_omitted")}
    deps = row.get("dependencies") or []
    out["dependencies"] = [
        {
            "issue_id": row["id"],
            "depends_on_id": dep["id"],
            "type": dep["dependency_type"],
            "created_at": STAMP,
        }
        for dep in deps
    ]
    return {"dependency_count": len(deps), "dependent_count": 0, "comment_count": 0, **out}


class Service:
    """A minimal Beads v0 service: issues by id, ``parent`` listing, the settings plane."""

    def __init__(self, capabilities: list[str] | None = None) -> None:
        self.capabilities = capabilities if capabilities is not None else ALL_CAPABILITIES
        self.issues: dict[str, dict[str, Any]] = {}
        self.settings: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self.fail: set[str] = set()
        self.settings_more = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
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
        if path in self.fail:
            return httpx.Response(
                500,
                json={"status": 500, "title": "x", "code": "internal", "request_id": "r"},
            )
        if path == "/v0/beads/issues:batchGet":
            ids = list(dict.fromkeys(json.loads(request.content)["ids"]))
            known = [self.issues[i] for i in ids if i in self.issues]
            return httpx.Response(
                200,
                json={
                    "issues": [
                        {
                            **{k: v for k, v in row.items() if k != "comments_omitted"},
                            "revision": "0",
                        }
                        for row in known
                    ],
                    "missing": [i for i in ids if i not in self.issues],
                },
            )
        if path == "/v0/beads/issues":
            parent = request.url.params.get("parent")
            show_all = request.url.params.get("all") == "true"
            rows = [
                _list_row(row)
                for row in self.issues.values()
                if row["id"].startswith(f"{parent}.")
                and (show_all or row.get("status") != "closed")
            ]
            return httpx.Response(200, json={"items": rows, "has_more": False})
        if path == "/v0/beads/config":
            page: dict[str, Any] = {"items": self.settings, "has_more": self.settings_more}
            if self.settings_more:
                page["next_cursor"] = "c2"
            return httpx.Response(200, json=page)
        if path.startswith("/v0/beads/config/"):
            key = path.rsplit("/", 1)[-1]
            row = next((s for s in self.settings if s["key"] == key), {"key": key})
            return httpx.Response(200, json={"redacted": False, **row})
        bead = path.rsplit("/", 1)[-1]
        row = self.issues.get(bead)
        if row is None:
            return httpx.Response(
                404,
                json={"status": 404, "title": "nf", "code": "not_found", "request_id": "r"},
            )
        return httpx.Response(200, json={"revision": "0", **row})

    def session(self) -> BeadsSession:
        return BeadsSession(
            RemoteEndpoint("http://127.0.0.1:9"),
            ExpectedContext("p", "db", required_capabilities=frozenset({"project.enforce"})),
            transport=httpx.MockTransport(self.handle),
        )

    def paths(self) -> list[str]:
        skip = {"/healthz", "/v0/beads/context"}
        return [
            r.url.path
            for r in self.requests
            if r.url.path not in skip and r.url.params.get("assignee") != "bh:readiness-probe"
        ]


class RecordedBd:
    """``bd._run``: answers ``show`` / ``list`` / ``config`` from canned JSON and records argv."""

    def __init__(self, answers: dict[str, Any] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **_kwargs):
        args = list(cmd[1:])
        while args and args[0] in ("-C", "--actor"):
            args = args[2:]
        self.calls.append(args)
        verb = " ".join(a for a in args[:2] if not a.startswith("-"))
        if verb in self.answers:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.answers[verb]), "")
        return subprocess.CompletedProcess(cmd, 1, "", f"Error: unexpected bd {args}")


@pytest.fixture
def recorded(monkeypatch):
    def install(answers: dict[str, Any] | None = None) -> RecordedBd:
        runner = RecordedBd(answers)
        monkeypatch.setattr(bd, "_run", runner)
        return runner

    return install


@pytest.fixture
def no_bd(monkeypatch):
    def refuse(cmd, **_kwargs):
        raise AssertionError(f"a bound read spawned bd: {cmd}")

    monkeypatch.setattr(bd, "_run", refuse)


@pytest.fixture
def service():
    svc = Service()
    svc.issues = {
        "mr-1": _row("mr-1", issue_type="epic"),
        "mr-1.1": _row("mr-1.1", labels=["review:pending"], comments_omitted=True),
        "mr-1.2": _row("mr-1.2", status="closed", closed_at=STAMP),
        "mr-1.3": _row(
            "mr-1.3",
            dependencies=[
                {**_row("mr-1"), "dependency_type": "parent-child"},
            ],
        ),
    }
    svc.settings = [
        {"key": "bh.pairing.enabled", "redacted": False, "value": "true"},
        {"key": "bh.reclaim.failover.mode", "redacted": False, "value": "report"},
        {"key": "issue_id_mode", "redacted": False, "value": "counter"},
        {"key": "issue_prefix", "redacted": False, "value": "mr"},
    ]
    return svc


# ---- API route with an open session --------------------------------------------------------


def test_show_rides_the_bound_session_and_spells_timestamps_as_bd(tmp_path, service, no_bd):
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        row = bd.show("mr-1.1", tmp_path)
        assert bd.show("mr-404", tmp_path) is None  # not_found is "no such bead", as from bd

    assert row is not None
    assert row["id"] == "mr-1.1" and row["labels"] == ["review:pending"]
    assert row["created_at"] == "2026-01-01T00:00:00Z"  # bd's spelling, not +00:00
    assert row["comments_omitted"] is True
    assert service.paths() == ["/v0/beads/issues/mr-1.1", "/v0/beads/issues/mr-404"]
    get = next(r for r in service.requests if r.url.path.endswith("/mr-1.1"))
    # bd show omits comments and dependents: so does this read
    assert get.url.params["include_comments"] == "false"
    assert get.url.params.get("include_dependents", "false") == "false"


def test_child_rows_and_children_ride_the_bound_session(tmp_path, service, no_bd):
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        rows = bd.child_rows("mr-1", tmp_path, ["--include-infra"], include_closed=True)
        kids = bd.children("mr-1", tmp_path)

    assert [r["id"] for r in rows] == ["mr-1.1", "mr-1.2", "mr-1.3"]  # dotted stream, closed too
    assert rows[1]["closed_at"] == "2026-01-01T00:00:00Z"
    assert [r["id"] for r in kids] == ["mr-1.3"]  # narrowed to the parent EDGE, open only
    first, second = [
        r.url.params
        for r in service.requests
        if r.url.path == "/v0/beads/issues" and "assignee" not in r.url.params
    ]
    assert (first["parent"], first["sort"], first["limit"]) == ("mr-1", "priority", "0")
    assert (first["all"], first["include_infra"]) == ("true", "true")
    assert (second.get("all", "false"), second.get("include_infra", "false")) == ("false", "false")


def test_a_failed_read_over_the_session_is_not_replayed_through_bd(tmp_path, service, no_bd):
    service.fail = {"/v0/beads/issues/mr-1", "/v0/beads/issues"}
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        assert bd.show("mr-1", tmp_path) is None
        assert bd.child_rows("mr-1", tmp_path) is None
        assert bd.children("mr-1", tmp_path) is None


def test_config_reads_ride_the_bound_session(tmp_path, service, no_bd):
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        rows = bd.config_list(tmp_path, prefix="bh.")
        one = bd.config_get("issue_prefix", tmp_path)
        policy = work_pairing_policy.read(tmp_path)
        id_mode = engine._id_mode(tmp_path)

    assert rows == {"bh.pairing.enabled": "true", "bh.reclaim.failover.mode": "report"}
    assert one == {"key": "issue_prefix", "value": "mr"}
    assert policy.enabled and policy.reclaim_mode("failover") == "report"
    assert id_mode == "counter"


# ---- the bd route: unchanged --------------------------------------------------------------


def test_with_no_session_bound_every_read_is_the_bd_subprocess(tmp_path, recorded):
    runner = recorded(
        {
            "show mr-1": [{"id": "mr-1", "status": "open"}],
            "list": [{"id": "mr-1.1", "parent": "mr-1"}, {"id": "mr-1.9"}],
            "config list": {"bh.pairing.enabled": "true", "issue_prefix": "mr"},
            "config get": {"key": "issue_prefix", "value": "mr"},
        }
    )

    assert bd.show("mr-1", tmp_path) == {"id": "mr-1", "status": "open"}
    assert [r["id"] for r in bd.child_rows("mr-1", tmp_path, include_closed=True)] == [
        "mr-1.1",
        "mr-1.9",
    ]
    assert [r["id"] for r in bd.children("mr-1", tmp_path)] == ["mr-1.1"]
    assert bd.config_list(tmp_path) == {"bh.pairing.enabled": "true", "issue_prefix": "mr"}
    assert bd.config_list(tmp_path, prefix="bh.") == {"bh.pairing.enabled": "true"}
    assert bd.config_get("issue_prefix", tmp_path) == {"key": "issue_prefix", "value": "mr"}
    assert runner.calls == [
        ["show", "mr-1", "--json"],
        ["list", "--parent", "mr-1", "--limit", "0", "--all", "--json"],
        ["list", "--parent", "mr-1", "--limit", "0", "--json"],
        ["config", "list", "--json"],
        ["config", "list", "--json"],
        ["config", "get", "issue_prefix", "--json"],
    ]


def test_a_session_bound_for_another_directory_is_not_consulted(tmp_path, service, recorded):
    runner = recorded({"show mr-1": {"id": "mr-1"}})
    worktree = tmp_path / "wt"
    worktree.mkdir()
    with service.session() as session, beads_routing.bind_reads(tmp_path / "main", session):
        assert bd.show("mr-1", worktree) == {"id": "mr-1"}
    assert runner.calls == [["show", "mr-1", "--json"]]
    assert service.paths() == []


def test_the_binding_ends_with_its_block(tmp_path, service, recorded):
    runner = recorded({"show mr-1": {"id": "mr-1", "from": "bd"}})
    with service.session() as session:
        with beads_routing.bind_reads(tmp_path, session):
            assert bd.bound_reads(tmp_path) is not None
        assert bd.bound_reads(tmp_path) is None
        assert bd.show("mr-1", tmp_path) == {"id": "mr-1", "from": "bd"}
    assert runner.calls == [["show", "mr-1", "--json"]]


@pytest.mark.parametrize(
    ("reader", "argv"),
    [
        (
            lambda cwd: bd.child_rows("mr-1", cwd, ["--type", "task"]),
            ["list", "--parent", "mr-1", "--limit", "0", "--type", "task", "--json"],
        ),
        (lambda cwd: bd.config_list(cwd), ["config", "list", "--json"]),
    ],
    ids=["a bd list flag with no API spelling", "the whole config map"],
)
def test_a_read_the_session_cannot_answer_exactly_takes_the_bd_route(
    tmp_path, service, recorded, reader, argv
):
    runner = recorded({"list": [], "config list": {}})
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        reader(tmp_path)
    assert runner.calls == [argv]
    assert service.paths() == []


def test_a_missing_capability_takes_the_bd_route_before_sending(tmp_path, recorded):
    svc = Service(capabilities=["project.enforce", "ready.list"])
    runner = recorded(
        {
            "show mr-1": {"id": "mr-1"},
            "list": [],
            "config list": {"bh.pairing.enabled": "true"},
            "config get": {"key": "k", "value": "v"},
        }
    )
    with svc.session() as session, beads_routing.bind_reads(tmp_path, session):
        assert bd.show("mr-1", tmp_path) == {"id": "mr-1"}
        assert bd.child_rows("mr-1", tmp_path) == []
        assert bd.config_list(tmp_path, prefix="bh.") == {"bh.pairing.enabled": "true"}
        assert bd.config_get("k", tmp_path) == {"key": "k", "value": "v"}
    assert [c[0] for c in runner.calls] == ["show", "list", "config", "config"]
    assert svc.paths() == []


def test_a_setting_redacted_by_name_is_read_from_bd_never_as_unset(tmp_path, service, recorded):
    """1.3.4 withholds ``bh.pairing.secret_scan.*`` (the name contains ``secret``): reading the
    redacted row as "unset" would turn a stored ``false`` into the default ``true``."""
    service.settings.append({"key": "bh.pairing.secret_scan.enabled", "redacted": True})
    stored = {"bh.pairing.enabled": "true", "bh.pairing.secret_scan.enabled": "false"}
    runner = recorded(
        {
            "config list": stored,
            "config get": {"key": "bh.pairing.secret_scan.enabled", "value": "false"},
        }
    )
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        policy = work_pairing_policy.read(tmp_path)
        one = bd.config_get("bh.pairing.secret_scan.enabled", tmp_path)
        issue_rows = bd.config_list(tmp_path, prefix="issue_")  # nothing redacted in scope

    assert policy.get("pairing.secret_scan.enabled") is False
    assert one == {"key": "bh.pairing.secret_scan.enabled", "value": "false"}
    assert issue_rows == {"issue_id_mode": "counter", "issue_prefix": "mr"}
    assert [c[:2] for c in runner.calls] == [["config", "list"], ["config", "get"]]


# ---- the failover reclaim's policy read ------------------------------------------------------


class FenceData:
    def __init__(self, rows: dict[str, str]) -> None:
        self.rows = rows
        self.reads = 0

    def config_rows(self) -> dict[str, str]:
        self.reads += 1
        return self.rows

    def claims(self) -> list:
        return []


def test_reclaim_policy_rides_the_bound_session_and_claims_stay_on_the_fence(tmp_path, service):
    fence = FenceData({"bh.reclaim.failover.mode": "off"})
    data = failover_reclaim.SessionPolicyData(fence, tmp_path)
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        rows = data.config_rows()
    assert rows == {"bh.pairing.enabled": "true", "bh.reclaim.failover.mode": "report"}
    assert data.claims() == [] and fence.reads == 0


def test_reclaim_policy_without_a_session_or_with_a_redacted_key_reads_the_fence(tmp_path, service):
    fence = FenceData({"bh.reclaim.failover.mode": "apply"})
    data = failover_reclaim.SessionPolicyData(fence, tmp_path)
    assert data.config_rows() == {"bh.reclaim.failover.mode": "apply"}
    service.settings.append({"key": "bh.pairing.secret_scan.command", "redacted": True})
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        assert data.config_rows() == {"bh.reclaim.failover.mode": "apply"}
    assert fence.reads == 2


def test_a_failed_reclaim_policy_read_is_the_off_state_not_a_fence_replay(tmp_path, service):
    service.fail = {"/v0/beads/config"}
    fence = FenceData({"bh.reclaim.failover.mode": "apply", "bh.pairing.enabled": "true"})
    hook = failover_reclaim.for_fence_data(fence, cwd=tmp_path)
    assert isinstance(hook.data, failover_reclaim.SessionPolicyData)
    hook.clock = lambda: _dt.datetime(2026, 1, 1, tzinfo=_dt.UTC)
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        plan = hook.plan(dead_frame="frame-a", frame="frame-b", epoch=2)
    assert plan.mode == failover_reclaim.MODE_OFF and "policy:" in plan.error
    assert fence.reads == 0


def test_bind_reads_wraps_the_session_in_the_bd_port(tmp_path, service):
    with service.session() as session, beads_routing.bind_reads(Path(tmp_path), session):
        reads = bd.bound_reads(str(tmp_path) + "/.")
        assert isinstance(reads, beads_routing.SessionBeadReads)


# ---- review round 1: forwarding, paging, malformed answers, threads --------------------------


def _forward_marker(checkout: Path) -> None:
    """A ``bh hive forward point`` marker on a scratch git checkout (no server is contacted)."""
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=checkout, check=True)
    path = hive_forward.marker_path(checkout)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": hive_forward.MARKER_VERSION,
                "prefix": "mr",
                "state": "forwarding",
                "endpoint": {"host": "primary.invalid", "port": 3307},
            }
        )
    )


def test_a_forwarded_checkout_binds_no_session_reads(tmp_path, service):
    """A forwarding frame sends every hive-aware ``bd`` (reads too) to the primary; reading this
    frame's own service in between would be a stale read after the command's own write."""
    _forward_marker(tmp_path)
    assert hive_forward.read_marker(tmp_path) is not None
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        assert bd.bound_reads(tmp_path) is None
    assert service.paths() == []


def test_an_unreadable_forward_marker_binds_no_session_reads(tmp_path, service, monkeypatch):
    def broken(_hive_dir):
        raise OSError("unreadable")

    monkeypatch.setattr(hive_forward, "read_marker", broken)
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        assert bd.bound_reads(tmp_path) is None


def test_a_settings_list_with_more_pages_takes_the_bd_route(tmp_path, service, recorded):
    """``has_more`` is never true on 1.3.4; if a later service pages, a partial map must not
    read a ``bh.`` row on the next page as unset."""
    service.settings_more = True
    runner = recorded({"config list": {"bh.pairing.enabled": "false"}})
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        rows = bd.config_list(tmp_path, prefix="bh.")
    assert rows == {"bh.pairing.enabled": "false"}
    assert runner.calls == [["config", "list", "--json"]]


class _Session:
    """A stand-in open session whose context advertises every read capability."""

    class context:  # noqa: N801 - mirrors ``BeadsSession.context``
        capabilities = ALL_CAPABILITIES


@pytest.mark.parametrize(
    "answer",
    [object(), None, 7],
    ids=["no fields", "None", "not a model"],
)
def test_a_malformed_typed_answer_is_a_failed_read_not_a_crash(
    tmp_path, no_bd, monkeypatch, answer
):
    monkeypatch.setattr(
        beads_routing.SessionBeadReads, "_call", lambda self, operation, *a, **k: answer
    )
    with bd.serving_reads(tmp_path, beads_routing.SessionBeadReads(_Session())):
        assert bd.show("mr-1", tmp_path) is None
        assert bd.child_rows("mr-1", tmp_path) is None
        assert bd.config_list(tmp_path, prefix="bh.") is None
        assert bd.config_get("issue_prefix", tmp_path) is None
        assert work_pairing_policy.read(tmp_path) == work_pairing_policy.DEFAULT


def test_a_binding_is_not_served_to_another_thread_even_with_a_copied_context(tmp_path, service):
    seen: list[object] = []
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        assert bd.bound_reads(tmp_path) is not None
        context = contextvars.copy_context()
        worker = threading.Thread(target=lambda: seen.append(context.run(bd.bound_reads, tmp_path)))
        worker.start()
        worker.join()
    assert seen == [None]


# ---- batchGet-served states_for (bh-abz2dd) ---------------------------------------------------

BATCH_CAPABILITIES = [*ALL_CAPABILITIES, "issues.batchGet"]


def _molecule(service: Service, members: int) -> list[str]:
    ids = [f"mr-1.{n}" for n in range(1, members + 1)]
    for n, bead in enumerate(ids):
        service.issues[bead] = _row(
            bead, labels=["review:pending" if n % 2 else "review:approved", f"batch:g{n}"]
        )
    return ids


def _bd_states(recorded, issues: dict[str, dict[str, Any]], asked: list[str]):
    """The ``bd list --id`` fallback answer for ``asked`` (what the CLI route returns)."""
    rows = [{"id": i, "labels": issues[i]["labels"]} for i in asked if i in issues]
    return recorded({"list": rows})


def test_states_for_is_one_batch_get_and_equals_the_per_bead_reads(tmp_path, no_bd):
    service = Service(BATCH_CAPABILITIES)
    ids = _molecule(service, 6)
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        before = {
            b: next(
                (
                    x.partition(":")[2]
                    for x in bd.show(b, tmp_path)["labels"]
                    if x.startswith("review:")
                ),
                "",
            )
            for b in ids
        }
        per_bead_requests = len(service.paths())
        service.requests.clear()
        after = bd.states_for([*ids, ids[0], "mr-404"], "review", tmp_path)
    assert after == {**before, "mr-404": ""}  # duplicates collapse, a missing id is ""
    assert list(after)[: len(ids)] == ids  # first-request order
    assert service.paths() == ["/v0/beads/issues:batchGet"]
    assert per_bead_requests == len(ids) and len(service.paths()) < per_bead_requests


def test_states_for_over_a_session_equals_the_bd_route_byte_for_byte(tmp_path, service, recorded):
    batch = Service(BATCH_CAPABILITIES)
    ids = _molecule(batch, 5)
    runner = _bd_states(recorded, batch.issues, [*ids, "mr-404"])
    fallback = bd.states_for([*ids, "mr-404"], "review", tmp_path)
    assert runner.calls  # no session bound: bd answered
    with batch.session() as session, beads_routing.bind_reads(tmp_path, session):
        bound = bd.states_for([*ids, "mr-404"], "review", tmp_path)
    assert bound == fallback and list(bound) == list(fallback)


def test_states_for_without_the_capability_asks_bd_and_sends_nothing(tmp_path, recorded):
    old = Service(ALL_CAPABILITIES)  # a 1.3.x server: no issues.batchGet
    ids = _molecule(old, 3)
    runner = _bd_states(recorded, old.issues, ids)
    with old.session() as session, beads_routing.bind_reads(tmp_path, session):
        got = bd.states_for(ids, "review", tmp_path)
    assert runner.calls and old.paths() == []
    assert got == {i: old.issues[i]["labels"][0].partition(":")[2] for i in ids}


def test_states_for_splits_at_the_batch_cap(tmp_path, no_bd, monkeypatch):
    import beadhive_beads_client as client

    service = Service(BATCH_CAPABILITIES)
    ids = _molecule(service, 5)
    monkeypatch.setattr(client, "BATCH_GET_MAX_IDS", 2)
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        got = bd.states_for(ids, "review", tmp_path)
    assert service.paths() == ["/v0/beads/issues:batchGet"] * 3
    assert list(got) == ids and all(got.values())


def test_states_for_failed_batch_get_is_blank_and_never_replayed_through_bd(tmp_path, no_bd):
    service = Service(BATCH_CAPABILITIES)
    ids = _molecule(service, 2)
    service.fail.add("/v0/beads/issues:batchGet")
    with service.session() as session, beads_routing.bind_reads(tmp_path, session):
        assert bd.states_for(ids, "review", tmp_path) == {i: "" for i in ids}
