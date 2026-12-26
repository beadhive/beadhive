"""``bh work approve`` / ``bounce`` join the ``work.beads.route`` cohort (bh-vx6qni.6).

One test (or parametrized test) per row of the bead's outcome table. The bd route is driven
through the product engine (the open allow-list and the readiness warning) over a stateful fake
bd that records every call it receives; the API route is a recording fake session. Real bd and
Dolt run in ``tests/test_open_shared_gates_int.py``.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import types

import pytest
from typer.testing import CliRunner

import beadhive_core as core
from beadhive import bd, cli, config_store, engine, fence_data, work_review, write_policy
from beadhive_beads_client.service import ServiceUnavailable
from test_open_shared_operations import HELD, HELD_LEASE, RELEASED, _isolated, _policy  # noqa: F401
from test_work import CONFIG_YAML, hive

__all__ = ["hive"]

BEAD = "mr-7"
GATE = "mr-g1"
AT = "2026-12-07T12:00:00+00:00"
SHA = "0123abc"


def _gate(status="open"):
    return {
        "id": GATE,
        "status": status,
        "description": f"blocks {BEAD}\n\nReason: bh:review {SHA}",
        "await_type": "human",
    }


class FakeBd:
    """A stateful fake bd: records every argv, keeps labels, gates and comments."""

    def __init__(self, labels):
        self.labels = list(labels)
        self.gates = [_gate()]
        self.comments: list[str] = []
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **_kwargs):
        args = [str(c) for c in cmd[1:]]
        while args and args[0] in ("-C", "--actor", "--db"):
            args = args[2:]
        self.calls.append(args)
        out = ""
        head = args[:2]
        if args[:1] == ["show"] and args[1] == GATE:
            out = json.dumps(self.gates)
        elif args[:1] == ["show"]:
            out = json.dumps(
                [{"id": BEAD, "status": "in_progress", "assignee": "dev/alice",
                  "labels": self.labels, "title": "t", "priority": 2}]
            )  # fmt: skip
        elif head == ["gate", "list"]:
            out = json.dumps(self.gates)
        elif head == ["gate", "resolve"]:
            if self.gates[0]["status"] == "open":  # a closed gate keeps the first reason
                reason = args[args.index("--reason") + 1]
                self.gates = [{**_gate("closed"), "close_reason": reason}]
        elif head == ["label", "add"]:
            self.labels.append(args[3])
        elif head == ["label", "remove"]:
            # bd 1.4.0 exits 0 for a label the bead does not carry
            self.labels = [x for x in self.labels if x != args[3]]
        elif head == ["comments", "add"]:
            self.comments.append(args[3])
        elif args[:1] == ["set-state"]:
            dim, _, value = args[2].partition("=")
            self.labels = [x for x in self.labels if not x.startswith(f"{dim}:")]
            self.labels.append(f"{dim}:{value}")
        return subprocess.CompletedProcess(cmd, 0, out, "")

    def verbs(self, *names):
        return [a for a in self.calls if a[:1] == list(names) or a[:2] == list(names)]

    @property
    def writes(self):
        reads = ("gate list", "comments --json")
        return [
            a
            for a in self.calls
            if " ".join(a[:2]) not in reads
            and a[:1] != ["show"]
            and not (a[:1] == ["sql"] and a[1].startswith("SELECT "))
        ]


class Api:
    """A recording fake API session: how the API route is observed."""

    def __init__(self, labels=("review:pending",)):
        self.labels = list(labels)
        self.requests: list[tuple] = []
        self.opened = 0

    def factory(self, main, entry):
        self.opened += 1
        api = self

        class Session:
            def get_issue(self, bead):
                if bead == GATE:
                    return types.SimpleNamespace(
                        status="closed", close_reason="approved by rev/zed"
                    )
                return types.SimpleNamespace(
                    status="in_progress", assignee="dev/alice", labels=api.labels, revision="r"
                )

            def update_issue(self, bead, request):
                api.requests.append(("update", list(request.patch.remove_labels or [])))

            def add_comment(self, bead, request):
                api.requests.append(("comment", request.text))

        return contextlib.nullcontext(Session())


@pytest.fixture
def review(hive, monkeypatch):
    """``set(route, labels, policy, where)``: the hive's route, a stateful bd under the real
    engine, and the open context (``where=None``: this host is the writer)."""
    monkeypatch.setattr(engine, "_id_mode", lambda _cwd: "")
    monkeypatch.setattr(fence_data, "ensure_replica_ident", lambda d, **k: None)
    monkeypatch.setattr("beadhive.bd_cli._utc_now", lambda: AT)

    def set_up(route, labels=("review:pending",), policy="open", mode="shared", where=None):
        text = CONFIG_YAML.replace('"api+cli-fallback"', f'"{route}"')
        hive.cfg_path.write_text(text)
        config_store.clear_load_cache()
        fake = FakeBd(labels)
        monkeypatch.setattr(bd, "_run", fake)
        entry = {"prefix": "os", "work": {"integration": {"mode": mode}}}
        open_write = (
            write_policy.OpenWrite(_policy(policy), where, entry)
            if where is not None and policy == "open"
            else None
        )
        monkeypatch.setattr(write_policy, "open_write", lambda *_a, **_k: open_write)
        return fake

    return set_up


def _run(verb, *extra):
    args = ["work", verb, BEAD, *extra, "--as", "rev/zed", "--hive", "myrepo"]
    if verb == "bounce":
        args[3:3] = ["-m", "add a test"]
    return CliRunner().invoke(cli.app, args)


def _events(fake):
    """The review values the fake's ``bh:state-event`` comments record, oldest first."""
    return [
        c.split("\n", 1)[0].split("=", 1)[1]
        for c in fake.comments
        if c.startswith("bh:state-event review=")
    ]


def _no_api(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("the API session was resolved")

    monkeypatch.setattr(work_review, "session_factory", refuse)


UNAVAILABLE = [
    pytest.param(ServiceUnavailable("no service", state="absent", start_command="x"), id="absent"),
    pytest.param(core.SessionUnavailable("embedded Dolt"), id="unservable"),
]


def _fail(error):
    def factory(_main, _entry):
        raise error

    return factory


# ---- rows: api (default) ---------------------------------------------------------------------


@pytest.mark.parametrize("verb", ["approve", "bounce"])
def test_api_with_a_running_service_is_the_api_route_exactly_as_today(review, monkeypatch, verb):
    fake = review("api")
    api = Api()
    monkeypatch.setattr(work_review, "session_factory", api.factory)

    result = _run(verb)

    assert result.exit_code == 0, result.output
    assert api.opened == 1
    assert fake.verbs("show") == []  # the issue read went over the API, not bd
    assert fake.verbs("gate", "resolve")  # gates stay a bd route, as ever
    if verb == "approve":
        assert api.requests == [("update", ["review:pending"])] and fake.verbs("label") == []
    else:
        assert [r[0] for r in api.requests] == ["comment"] and fake.verbs("set-state")


@pytest.mark.parametrize("verb", ["approve", "bounce"])
def test_api_with_no_service_fails_closed_naming_the_start_command_and_the_route(
    review, monkeypatch, verb
):
    fake = review("api")
    monkeypatch.setattr(
        work_review,
        "session_factory",
        _fail(ServiceUnavailable("no service", state="absent", start_command="x")),
    )

    result = _run(verb)

    assert result.exit_code == 1
    assert "✗ Beads service unavailable:" in result.stderr
    assert "work.beads.route is 'api'" in result.stderr
    assert "'api+cli-fallback' or 'cli'" in result.stderr
    assert fake.calls == []  # nothing ran, no bd route selected


# ---- rows: api+cli-fallback ------------------------------------------------------------------


@pytest.mark.parametrize("verb", ["approve", "bounce"])
def test_fallback_with_a_running_service_takes_the_api_route(review, monkeypatch, verb):
    fake = review("api+cli-fallback")
    api = Api()
    monkeypatch.setattr(work_review, "session_factory", api.factory)

    assert _run(verb).exit_code == 0
    assert api.opened == 1 and api.requests and fake.verbs("show") == []


@pytest.mark.parametrize("error", UNAVAILABLE)
@pytest.mark.parametrize("verb", ["approve", "bounce"])
def test_fallback_with_no_service_takes_the_bd_route_for_the_whole_command(
    review, monkeypatch, error, verb
):
    fake = review("api+cli-fallback", where=None)
    monkeypatch.setattr(work_review, "session_factory", _fail(error))

    result = _run(verb)

    assert result.exit_code == 0, result.output
    assert fake.verbs("show") and fake.verbs("gate", "resolve")  # read and write over bd
    if verb == "bounce":
        assert any(c.startswith("changes requested by rev/zed: add a test") for c in fake.comments)


# ---- row: cli --------------------------------------------------------------------------------


@pytest.mark.parametrize("verb", ["approve", "bounce"])
def test_cli_takes_the_bd_route_without_resolving_the_service(review, monkeypatch, verb):
    fake = review("cli")
    _no_api(monkeypatch)

    result = _run(verb)

    assert result.exit_code == 0, result.output
    assert fake.verbs("show") and fake.verbs("gate", "resolve")


# ---- rows: cli, non-writer under open + shared -----------------------------------------------


@pytest.mark.parametrize("where", [HELD, HELD_LEASE], ids=["cut-over", "lease-gated"])
def test_cli_off_the_writer_approve_swaps_to_approved_through_the_allow_list(
    review, monkeypatch, capsys, where
):
    """Row: gate resolved; review:approved label swap + comment event; the stale review:pending
    removed; no set-state; every write passed the engine's open decision (the fake bd only sees
    what it allowed) and the readiness warning printed once."""
    fake = review("cli", labels=["review:pending"], where=where)
    _no_api(monkeypatch)

    result = _run("approve")

    assert result.exit_code == 0, result.output
    assert fake.gates[0]["status"] == "closed"
    assert fake.labels == ["review:approved"]
    assert _events(fake) == ["approved"]
    assert fake.verbs("set-state") == []
    assert [a[:2] for a in fake.writes] == [
        ["gate", "resolve"],
        ["label", "add"],
        ["label", "remove"],
        ["comments", "add"],
    ]
    assert result.stderr.count("Accepted merge risk") == 1  # one readiness warning per command


@pytest.mark.parametrize("where", [HELD, HELD_LEASE], ids=["cut-over", "lease-gated"])
def test_cli_off_the_writer_bounce_records_changes_requested_and_the_feedback(
    review, monkeypatch, where
):
    """Row: gate resolved; feedback comment; review:changes-requested label swap + comment event;
    the next ``resume`` reads changes-requested from the label."""
    fake = review("cli", labels=["review:pending"], where=where)
    _no_api(monkeypatch)

    result = _run("bounce")

    assert result.exit_code == 0, result.output
    assert fake.gates[0]["status"] == "closed"
    assert fake.labels == ["review:changes-requested"]
    assert _events(fake) == ["changes-requested"]
    assert "changes requested by rev/zed: add a test" in fake.comments
    assert fake.verbs("set-state") == []
    assert result.stderr.count("Accepted merge risk") == 1
    assert "review:changes-requested" in fake.labels  # what resume reads


@pytest.mark.parametrize("where", [RELEASED], ids=["released"])
@pytest.mark.parametrize("verb", ["approve", "bounce"])
def test_cli_with_the_lease_missing_or_released_is_refused(review, monkeypatch, where, verb):
    fake = review("cli", labels=["review:pending"], where=where)
    _no_api(monkeypatch)

    result = _run(verb)

    assert result.exit_code != 0
    assert fake.writes == [] and fake.labels == ["review:pending"]  # nothing was written
    assert fake.gates[0]["status"] == "open"


# ---- row: cli, a writer or any other policy --------------------------------------------------


@pytest.mark.parametrize(
    ("policy", "mode"),
    [("open", "shared"), ("open", "local"), ("fenced", "shared")],
    ids=["writer-shared", "writer-local", "writer-fenced"],
)
def test_cli_on_a_writer_or_any_other_policy_keeps_set_state(review, monkeypatch, policy, mode):
    """Row: bd route with set-state, the same bead state as the API route — a bounce sets
    changes-requested with set-state, and an approve of a pending bead only drops the stale label
    (no approved label, no comment event), exactly as the API route."""
    _no_api(monkeypatch)
    bounced = review("cli", policy=policy, mode=mode)
    assert _run("bounce").exit_code == 0
    assert bounced.verbs("set-state") and _events(bounced) == []
    assert bounced.labels == ["review:changes-requested"]

    approved = review("cli", policy=policy, mode=mode)
    assert _run("approve").exit_code == 0
    assert approved.verbs("set-state") == [] and approved.verbs("label", "remove")
    assert approved.labels == [] and _events(approved) == []

    rejected = review("cli", labels=["review:changes-requested"], policy=policy, mode=mode)
    assert _run("approve").exit_code == 1
    assert rejected.writes == [] and rejected.labels == ["review:changes-requested"]
