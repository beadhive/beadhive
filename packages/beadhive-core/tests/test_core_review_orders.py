"""``approve`` against ``bounce`` in every order, on both routes (bh-dglmiz).

One in-memory store stands for the bead server's database, with the behaviour measured on bd
1.4.0 that the race depends on: resolving a closed gate succeeds and keeps the first reason,
label edits are independent rows and do not move the bead's ``revision``. Two hosts are two
separate command objects over that one store; nothing is shared but the store.

The order is forced, never timed: every store call of a command passes through ``Store.call``,
and the other command is run to the end just before call number ``k``, for every ``k``.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from beadhive_bd_cli.review import (
    CliGateOperations,
    CliReviewSession,
    CliStateLabels,
    CliStateOperations,
)
from beadhive_beads_client import BeadsSession, ExpectedContext, RemoteEndpoint
from beadhive_core import (
    REVIEW_CAPABILITIES,
    CommentEventStates,
    ReviewCommands,
    ReviewFailed,
    ReviewPolicy,
)
from beadhive_core.review import review_state

BEAD = "bh-7"
MATE = "bh-8"
ROUTES = ("api", "bd")
#: ``writer`` records state with ``bd set-state``; ``shared`` is a non-writer frame under
#: ``open`` + shared, which swaps the label and comments, and adds ``review:approved``.
MODES = ("writer", "shared")
CR = "review:changes-requested"


class LostReply(RuntimeError):
    pass


@dataclass
class Store:
    labels: dict[str, list[str]] = field(default_factory=lambda: {BEAD: ["review:pending"]})
    gates: list[dict[str, Any]] = field(default_factory=list)
    comments: list[tuple[str, str]] = field(default_factory=list)
    events: list[tuple[str, str]] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    hooks: dict[int, Callable[[], None]] = field(default_factory=dict)
    lose: str = ""
    depth: int = 0

    def open_gate(self, gate_id: str, reason: str = "bh:review abc1234") -> None:
        self.gates.append(
            {
                "id": gate_id,
                "status": "open",
                "description": f"blocks {BEAD}\n\nReason: {reason}",
                "await_type": "human",
                "created_at": f"2026-12-26T00:00:{len(self.gates):02d}Z",
            }
        )

    def call(self, name: str, write: bool, apply: Callable[[], Any]) -> Any:
        """One store call. A nested (hooked) command is neither counted nor hooked."""
        if self.depth:
            return apply()
        self.calls.append(name)
        hook = self.hooks.pop(len(self.calls), None)
        if hook is not None:
            self.depth += 1
            try:
                hook()
            finally:
                self.depth -= 1
        result = apply()
        if write and self.lose and name.startswith(self.lose):
            self.lose = ""
            raise LostReply(name)
        return result

    def row(self, bead: str) -> dict[str, Any]:
        """A bead or a gate (a gate is an issue too), as a read returns it."""
        base = {"id": bead, "title": "t", "status": "in_progress", "assignee": "dev/alice"}
        gate = next((g for g in self.gates if g["id"] == bead), None)
        return {**base, **gate} if gate else {**base, "labels": list(self.labels[bead])}

    def set_state(self, bead: str, value: str) -> None:
        kept = [x for x in self.labels[bead] if not x.startswith("review:")]
        self.labels[bead] = [*kept, f"review:{value}"]
        self.events.append((bead, value))

    def resubmit(self, gate_id: str) -> None:
        self.open_gate(gate_id, "bh:review def5678")
        self.set_state(BEAD, "pending")


class Bd:
    """The ``bd`` argv routes over the store, as ``BdTransport`` presents them."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def run(self, args: list[str], cwd: Any, **_kwargs: Any) -> subprocess.CompletedProcess:
        store = self.store
        head = args[:2]

        def done(out: str = "") -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess(args, 0, out, "")

        if head == ["gate", "list"]:
            apply = lambda: done(json.dumps(store.gates))  # noqa: E731
        elif head == ["gate", "resolve"]:

            def apply() -> subprocess.CompletedProcess:
                gate = next(g for g in store.gates if g["id"] == args[2])
                if gate["status"] == "open":
                    gate.update(status="closed", close_reason=args[args.index("--reason") + 1])
                return done()

        elif args[0] == "show":
            apply = lambda: done(json.dumps([store.row(args[1])]))  # noqa: E731
        elif args[0] == "set-state":

            def apply() -> subprocess.CompletedProcess:
                store.set_state(args[1], args[2].partition("=")[2])
                return done()

        elif head == ["label", "add"]:

            def apply() -> subprocess.CompletedProcess:
                if args[3] not in store.labels[args[2]]:
                    store.labels[args[2]].append(args[3])
                return done()

        elif head == ["label", "remove"]:

            def apply() -> subprocess.CompletedProcess:
                if args[3] in store.labels[args[2]]:
                    store.labels[args[2]].remove(args[3])
                return done()

        elif head == ["comments", "add"]:

            def apply() -> subprocess.CompletedProcess:
                store.comments.append((args[2], args[3]))
                return done()

        else:
            raise AssertionError(f"unexpected bd {args}")
        write = head[-1] in {"resolve", "add", "remove"} or args[0] == "set-state"
        name = " ".join(head) if args[0] not in ("show", "set-state") else args[0]
        try:
            return store.call(name, write, apply)
        except LostReply:
            return subprocess.CompletedProcess(args, 1, "", "connection reset")

    def json(self, args: list[str], cwd: Any) -> Any:
        result = self.run(args, cwd)
        return json.loads(result.stdout) if result.returncode == 0 else None


def _api(store: Store) -> httpx.MockTransport:
    def issue(bead: str) -> dict[str, Any]:
        row = store.row(bead)
        extra = {k: row[k] for k in ("close_reason", "labels") if k in row}
        return {
            "id": bead,
            "title": "t",
            "priority": 2,
            "created_at": "2026-12-26T00:00:00Z",
            "updated_at": "2026-12-26T00:00:00Z",
            "revision": "rev-1",
            "status": row["status"],
            "assignee": "dev/alice",
            **extra,
        }

    def handle(request: httpx.Request) -> httpx.Response:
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
                    "database": "bh",
                    "project_id": "proj",
                    "capabilities": sorted(REVIEW_CAPABILITIES),
                },
            )
        if request.url.params.get("assignee") == "bh:readiness-probe":
            return httpx.Response(200, json={"items": [], "has_more": False})
        bead = path.split("/")[4]
        body = json.loads(request.content or b"{}")

        def apply() -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json=issue(bead))
            if request.method == "PATCH":
                removed = set(body["patch"].get("remove_labels", []))
                store.labels[bead] = [x for x in store.labels[bead] if x not in removed]
                reply = {"issue": issue(bead), "changed": True, "revision": "rev-1"}
                return httpx.Response(200, json=reply)
            store.comments.append((bead, body["text"]))
            return httpx.Response(
                200,
                json={
                    "id": "c1",
                    "issue_id": bead,
                    "author": body["author"],
                    "text": body["text"],
                    "created_at": "2026-12-26T00:00:00Z",
                },
            )

        name = {"GET": "show", "PATCH": "label patch", "POST": "comments add"}[request.method]
        try:
            return store.call(name, request.method != "GET", apply)
        except LostReply as exc:
            raise httpx.ReadTimeout("lost", request=request) from exc

    return httpx.MockTransport(handle)


def commands(store: Store, route: str, mode: str = "writer") -> ReviewCommands:
    """One host's command object: its own adapters and session over the shared ``store``."""
    bd = Bd(store)

    def open_session() -> Any:
        if route == "bd":
            return CliReviewSession(bd, "/hive")
        return BeadsSession(
            RemoteEndpoint("http://127.0.0.1:8080"),
            ExpectedContext("proj", "bh", required_capabilities=REVIEW_CAPABILITIES),
            transport=_api(store),
        )

    shared = mode == "shared"
    states = (
        CommentEventStates(CliStateLabels(bd, "/hive"), clock=lambda: "2026-12-26T00:00:00Z")
        if shared
        else CliStateOperations(bd, "/hive")
    )
    return ReviewCommands(
        open_session,
        CliGateOperations(bd, "/hive"),
        states,
        policy=ReviewPolicy(record_approval=shared, shared_state=True),
    )


def _run(command: Callable[[], Any]) -> tuple[bool, str]:
    try:
        outcome = command()
    except ReviewFailed as failure:
        return False, "\n".join(n.text for n in failure.notices)
    return True, "\n".join(n.text for n in outcome.notices)


def _fresh() -> Store:
    store = Store()
    store.open_gate("g1")
    return store


def _steps(command: Callable[[Store], Any]) -> int:
    store = _fresh()
    _run(lambda: command(store))
    return len(store.calls)


def _review(store: Store, bead: str = BEAD) -> list[str]:
    return [x for x in store.labels[bead] if x.startswith("review:")]


MATRIX = [(r, a, b) for r in ROUTES for a in MODES for b in MODES]


@pytest.mark.parametrize(("route", "approver", "bouncer"), MATRIX)
def test_bounce_anywhere_inside_approve_fails_the_approval(
    route: str, approver: str, bouncer: str
) -> None:
    def approve(store: Store) -> Any:
        return commands(store, route, approver).approve(BEAD, "rev/bob")

    steps = _steps(approve)
    assert steps >= 4
    for k in range(1, steps + 1):
        store = _fresh()
        inner: list[tuple[bool, str]] = []
        store.hooks[k] = lambda store=store, inner=inner: inner.append(
            _run(lambda: commands(store, route, bouncer).bounce(BEAD, "rev/eve", "no"))
        )

        ok, said = _run(lambda store=store: approve(store))

        where = f"before call {k}: {store.calls}"
        assert inner and inner[0][0], where
        assert not ok, where
        assert "the review changed" in said, where
        assert _review(store) == [CR], where


@pytest.mark.parametrize(("route", "approver", "bouncer"), MATRIX)
def test_approve_anywhere_inside_bounce_leaves_the_rejection(
    route: str, approver: str, bouncer: str
) -> None:
    def bounce(store: Store) -> Any:
        return commands(store, route, bouncer).bounce(BEAD, "rev/eve", "no")

    for k in range(1, _steps(bounce) + 1):
        store = _fresh()
        store.hooks[k] = lambda store=store: _run(
            lambda: commands(store, route, approver).approve(BEAD, "rev/bob")
        )

        ok, said = _run(lambda store=store: bounce(store))

        where = f"before call {k}: {store.calls}"
        assert ok, (where, said)
        assert _review(store) == [CR], where


@pytest.mark.parametrize(("route", "approver", "bouncer"), MATRIX)
def test_in_turn_bounce_refuses_a_later_approve_and_wins_an_earlier_one(
    route: str, approver: str, bouncer: str
) -> None:
    store = _fresh()
    assert _run(lambda: commands(store, route, bouncer).bounce(BEAD, "rev/eve"))[0]
    ok, said = _run(lambda: commands(store, route, approver).approve(BEAD, "rev/bob"))
    assert not ok and "nothing to approve" in said
    assert _review(store) == [CR]

    store = _fresh()
    assert _run(lambda: commands(store, route, approver).approve(BEAD, "rev/bob"))[0]
    assert _run(lambda: commands(store, route, bouncer).bounce(BEAD, "rev/eve"))[0]
    assert _review(store) == [CR]


@pytest.mark.parametrize(("route", "mode"), [(r, m) for r in ROUTES for m in MODES])
def test_two_approvals_at_once_approve_once_and_the_second_says_so(route: str, mode: str) -> None:
    def first(store: Store) -> Any:
        return commands(store, route, mode).approve(BEAD, "rev/bob")

    for k in range(1, _steps(first) + 1):
        store = _fresh()
        inner: list[tuple[bool, str]] = []
        store.hooks[k] = lambda store=store, inner=inner: inner.append(
            _run(lambda: commands(store, route, mode).approve(BEAD, "rev/carol"))
        )

        outer = _run(lambda store=store: first(store))

        where = f"before call {k}: {store.calls} {outer} {inner}"
        said = " ".join(text for _ok, text in (outer, inner[0]))
        assert outer[0] or inner[0][0], where
        assert "already approved" in said or "nothing to approve" in said, where
        assert CR not in _review(store) and "review:pending" not in _review(store), where
        assert _review(store) == (["review:approved"] if mode == "shared" else []), where
        assert len([e for e in store.comments if "review=approved" in e[1]]) == (
            1 if mode == "shared" else 0
        ), where


@pytest.mark.parametrize(("route", "mode"), [(r, m) for r in ROUTES for m in MODES])
def test_a_resubmit_after_a_bounce_is_approved_as_before(route: str, mode: str) -> None:
    store = _fresh()
    assert _run(lambda: commands(store, route, mode).bounce(BEAD, "rev/eve"))[0]
    store.resubmit("g2")

    ok, said = _run(lambda: commands(store, route, mode).approve(BEAD, "rev/bob"))

    assert ok and "✓ approved" in said, said
    assert CR not in _review(store)


@pytest.mark.parametrize("route", ROUTES)
def test_an_open_gate_on_a_rejected_bead_is_not_approved_and_nothing_is_written(
    route: str,
) -> None:
    store = _fresh()
    store.set_state(BEAD, "changes-requested")

    ok, said = _run(lambda: commands(store, route).approve(BEAD, "rev/bob"))

    assert not ok and "the review changed" in said, said
    assert _review(store) == [CR] and store.gates[0]["status"] == "open"


@pytest.mark.parametrize(("route", "mode"), [(r, m) for r in ROUTES for m in MODES])
def test_a_batch_member_bounced_inside_the_approval_of_another_fails_it(
    route: str, mode: str
) -> None:
    def batch() -> Store:
        store = Store(labels={BEAD: ["review:pending"], MATE: ["review:pending"]})
        store.open_gate("g1", f"bh:review abc1234 batch wave: {BEAD}, {MATE}")
        store.gates[0]["description"] += f"\nblocks {MATE}"
        return store

    probe = batch()
    _run(lambda: commands(probe, route, mode).approve(BEAD, "rev/bob"))
    for k in range(1, len(probe.calls) + 1):
        store = batch()
        store.hooks[k] = lambda store=store: _run(
            lambda: commands(store, route, mode).bounce(MATE, "rev/eve", "no")
        )

        ok, said = _run(lambda store=store: commands(store, route, mode).approve(BEAD, "rev/bob"))

        where = f"before call {k}: {store.calls}"
        assert not ok and "the review changed" in said, (where, said)
        assert _review(store, MATE) == [CR], where


def _writes(command: Callable[[Store], Any]) -> list[str]:
    store = _fresh()
    _run(lambda: command(store))
    reads = {"show", "gate list"}
    return list(dict.fromkeys(name for name in store.calls if name not in reads))


@pytest.mark.parametrize(("route", "mode"), [(r, m) for r in ROUTES for m in MODES])
@pytest.mark.parametrize("verb", ["approve", "bounce"])
def test_a_lost_reply_is_reported_unknown_and_never_approves_over_a_rejection(
    route: str, mode: str, verb: str
) -> None:
    def command(store: Store) -> Any:
        actor = "rev/bob" if verb == "approve" else "rev/eve"
        return getattr(commands(store, route, mode), verb)(BEAD, actor)

    writes = _writes(command)
    assert writes
    for name in writes:
        store = _fresh()
        store.lose = name

        ok, said = _run(lambda store=store: command(store))

        assert not ok and "outcome unknown" in said, (name, said)
        if verb == "approve":
            # The rejection that follows (or raced) still wins.
            assert _run(lambda store=store: commands(store, route, mode).bounce(BEAD, "rev/eve"))[0]
            assert _review(store) == [CR], name
        else:
            # Whatever the lost bounce committed, a later approval refuses.
            ok, _said = _run(
                lambda store=store: commands(store, route, mode).approve(BEAD, "rev/x")
            )
            assert not ok, name
            assert "review:approved" not in _review(store), name


@pytest.mark.parametrize(("route", "mode"), [(r, m) for r in ROUTES for m in MODES])
def test_a_second_approval_after_an_earlier_round_does_not_report_a_change(
    route: str, mode: str
) -> None:
    def second_round() -> Store:
        store = _fresh()
        assert _run(lambda: commands(store, route, mode).bounce(BEAD, "rev/eve"))[0]
        store.resubmit("g2")
        store.calls.clear()
        return store

    def approve(store: Store, actor: str) -> tuple[bool, str]:
        return _run(lambda: commands(store, route, mode).approve(BEAD, actor))

    probe = second_round()
    approve(probe, "rev/bob")
    listed_after_resolved = False
    for k in range(1, len(probe.calls) + 1):
        store = second_round()
        inner: list[tuple[bool, str]] = []
        store.hooks[k] = lambda store=store, inner=inner: inner.append(approve(store, "rev/carol"))

        outer = approve(store, "rev/bob")

        said = f"{outer[1]} {inner[0][1]}"
        assert "the review changed" not in said, (k, said)
        listed_after_resolved |= "nothing to approve" in inner[0][1]
    assert listed_after_resolved


@pytest.mark.parametrize("route", ROUTES)
def test_a_batch_mate_is_not_told_the_review_changed_after_an_earlier_round(route: str) -> None:
    store = Store(labels={BEAD: ["review:pending"], MATE: ["review:pending"]})
    for gate_id in ("g1", "g2"):
        store.open_gate(gate_id, f"bh:review abc1234 batch wave: {BEAD}, {MATE}")
        store.gates[-1]["description"] += f"\nblocks {MATE}"
        if gate_id == "g1":
            assert _run(lambda: commands(store, route).bounce(BEAD, "rev/eve"))[0]
            store.set_state(BEAD, "pending")
            store.set_state(MATE, "pending")
    assert _run(lambda: commands(store, route).approve(BEAD, "rev/bob"))[0]

    ok, said = _run(lambda: commands(store, route).approve(MATE, "rev/bob"))

    assert not ok and "nothing to approve" in said, said
    assert "the review changed" not in said, said


@pytest.mark.parametrize(("route", "mode"), [(r, m) for r in ROUTES for m in MODES])
def test_a_gate_a_bounce_closed_is_refused_before_the_bounce_labels_the_bead(
    route: str, mode: str
) -> None:
    """A bounce that has closed the gate and not yet (or never) written the label."""

    def approve(store: Store) -> tuple[bool, str]:
        return _run(lambda: commands(store, route, mode).approve(BEAD, "rev/bob"))

    probe = _fresh()
    approve(probe)
    store = _fresh()
    store.hooks[probe.calls.index("gate resolve") + 1] = lambda: store.gates[0].update(
        status="closed", close_reason="changes requested by rev/eve: no"
    )

    ok, said = approve(store)

    assert not ok and "gate g1 was closed first" in said, said
    assert "review:approved" not in _review(store)


@pytest.mark.parametrize(
    "labels", [["review:approved", CR], [CR, "review:approved"], ["review:pending", CR]]
)
def test_a_rejection_wins_over_any_label_beside_it(labels: list[str]) -> None:
    assert review_state(labels) == "changes-requested"


@pytest.mark.parametrize("route", ROUTES)
def test_a_bounce_on_the_writer_removes_an_approval_that_landed_under_it(route: str) -> None:
    """``review:approved`` added by a non-writer frame after the bounce's own state write."""

    def bounce(store: Store) -> tuple[bool, str]:
        return _run(lambda: commands(store, route).bounce(BEAD, "rev/eve", "no"))

    probe = _fresh()
    bounce(probe)
    store = _fresh()
    store.hooks[probe.calls.index("set-state") + 2] = lambda: store.labels[BEAD].append(
        "review:approved"
    )

    ok, said = bounce(store)

    assert ok, said
    assert _review(store) == [CR], store.calls
