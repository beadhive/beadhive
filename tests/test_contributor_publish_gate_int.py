"""The publication gate of ``contributor.publish`` on a real bd store (bh-zy6drl).

The push is the one thing replaced: every ``bd github`` call is recorded here and never
reaches bd, and no tracker token is in the environment."""

from __future__ import annotations

import json
import shutil
from collections import namedtuple

import pytest

from beadhive import contributor
from beadhive.state import OUTBOUND_PENDING
from harness.beads import bd
from harness.server_store import store_template, stores

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed"),
]

Completed = namedtuple("Completed", "returncode stdout stderr")

SEAT = "contrib/ann"


class Hive:
    def __init__(self, path, pushed):
        self.path = path
        self.pushed = pushed

    def _new(self, *args: str) -> str:
        out = bd(*args, "--json", cwd=self.path, capture=True).stdout
        return json.loads(out)["id"]

    def bead(self, title: str = "upstream crash", body: str = "It crashes.") -> str:
        return self._new("create", title, "-d", body, "--labels", OUTBOUND_PENDING)

    def edit(self, bead: str, *args: str) -> None:
        bd("update", bead, *args, cwd=self.path, capture=True)

    def gate(self, bead: str, reason: str) -> str:
        return self._new("gate", "create", "--blocks", bead, "--type", "human", "--reason", reason)

    def bh_gate(self, bead: str) -> str:
        """The gate ``contrib publish`` opens for the bead as it is now."""
        before = {g["id"] for g in self.gates()}
        code, error = self.publish(bead)
        assert code == 1 and "Opened publication gate" in error, error
        (opened,) = [g["id"] for g in self.gates() if g["id"] not in before]
        return opened

    def gates(self) -> list[dict]:
        out = bd("gate", "list", "--all", "--limit", "0", "--json", cwd=self.path, capture=True)
        return json.loads(out.stdout or "null") or []

    def resolve(self, gate: str, reason: str | None = None) -> None:
        flag = [] if reason is None else ["--reason", reason]
        bd("gate", "resolve", gate, *flag, cwd=self.path, capture=True)

    def comments(self, gate: str) -> list[str]:
        out = bd("comments", gate, "--json", cwd=self.path, capture=True)
        return [row["text"] for row in json.loads(out.stdout or "null") or []]

    def show(self, issue: str) -> str:
        return bd("show", issue, cwd=self.path, capture=True).stdout

    def publish(self, bead: str) -> tuple[int, str]:
        code, error, _message = contributor.publish(self.path, bead, SEAT)
        return code, error


@pytest.fixture
def hive(tmp_path, tmp_path_factory, monkeypatch):
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    pushed: list[list[str]] = []
    real = contributor.bd.run

    def run(args, cwd, **kwargs):
        if args[:1] == ["github"]:
            pushed.append(list(args))
            return Completed(0, "", "")
        return real(args, cwd, **kwargs)

    monkeypatch.setattr(contributor.bd, "run", run)
    with stores(tmp_path) as held:
        store = held.copy(store_template(tmp_path_factory, "pg"))
        store.pin_ambient_port(monkeypatch)
        for key, value in (("github.owner", "up"), ("github.repo", "widget")):
            bd("config", "set", key, value, cwd=store.path, capture=True)
        yield Hive(store.path, pushed)


def _refused(hive: Hive, bead: str) -> str:
    code, error = hive.publish(bead)
    assert (code, hive.pushed) == (1, []), error
    return error


def test_an_approved_gate_pushes_exactly_this_bead(hive):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    assert hive.publish(bead) == (0, "")
    assert hive.pushed == [["github", "push", "--issues", bead]]


@pytest.mark.parametrize("reason", ["approved by releaser/bo", "  APPROVED ", "Approved by ann"])
def test_the_approval_wordings_count(hive, reason):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), reason)
    assert hive.publish(bead) == (0, "")


@pytest.mark.parametrize(
    "reason",
    [
        "declined, do not publish",
        "",
        None,
        "done",
        "Closed",
        "not approved",
        "ok",
        "approved? no",
        "approved by nobody, declined",
        "approved, pending legal - do NOT publish yet",
        "approvedn't",
        "approved: ship it",
        "approved by ann; not yet",
        "approved by",
    ],
)
def test_a_gate_closed_without_approval_refuses_and_is_not_asked_again(hive, reason):
    bead = hive.bead()
    gate = hive.bh_gate(bead)
    hive.resolve(gate, reason)
    error = _refused(hive, bead)
    assert "does not ask again" in error and f"reopen {gate}" in error
    assert "gate create" not in error
    assert [g["id"] for g in hive.gates()] == [gate]


def test_a_gate_closed_by_bd_close_refuses(hive):
    bead = hive.bead()
    bd("close", hive.bh_gate(bead), cwd=hive.path, capture=True)
    _refused(hive, bead)


def test_publish_opens_the_approval_shows_the_content_and_stops(hive):
    body = "Steps:\n\n    run it\n\n<!-- hidden? --> **bold** [a](http://x.example) \nends here"
    bead = hive.bead("crash on `x` <y>", body)
    error = _refused(hive, bead)
    (gate,) = [g["id"] for g in hive.gates()]
    assert f"Opened publication gate {gate}" in error
    (content,) = hive.comments(gate)
    assert "Repository: https://github.com/up/widget" in content
    assert "Labels: type::task, priority::medium" in content
    assert OUTBOUND_PENDING not in content
    # what the human reads is the content as it is, not a rendering that could hide part of it
    # (bd wraps long lines, so the comparison ignores white space)
    shown = "".join(hive.show(gate).split())
    for line in content.split("\n")[3:-1]:
        assert "".join(line.split()) in shown, line
    assert "| Steps:" in error and "|     run it" in error  # publish prints it too
    again = _refused(hive, bead)  # idempotent: the same open gate, no second comment
    assert f"gate {gate} is open" in again
    assert ([g["id"] for g in hive.gates()], hive.comments(gate)) == ([gate], [content])


@pytest.mark.parametrize(
    ("edit", "named"),
    [
        (("--title", "another"), "title"),
        (("-d", "other text"), "body"),
        (("-p", "0"), "labels"),
    ],
)
def test_an_edit_after_the_approval_needs_a_new_one_and_says_what_changed(hive, edit, named):
    bead = hive.bead()
    old = hive.bh_gate(bead)
    hive.resolve(old, "approved")
    hive.edit(bead, *edit)
    error = _refused(hive, bead)
    assert f"{named} changed since gate {old}" in error
    (new,) = [g["id"] for g in hive.gates() if g["id"] != old]
    hive.resolve(new, "approved")
    assert hive.publish(bead) == (0, "")


def test_an_edit_that_is_not_sent_keeps_the_approval(hive):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    hive.edit(bead, "--add-label", "org:acme", "--notes", "private", "--design", "d")
    assert hive.publish(bead) == (0, "")


def test_an_edit_while_the_gate_is_open_names_how_to_close_it(hive):
    bead = hive.bead()
    old = hive.bh_gate(bead)
    hive.edit(bead, "--title", "another")
    error = _refused(hive, bead)
    assert f"title changed since gate {old}" in error
    assert f"gate resolve {old} --reason superseded" in error
    hive.resolve(old, "superseded")
    assert hive.bh_gate(bead) != old


def test_a_gate_from_before_content_binding_approves_nothing(hive):
    bead = hive.bead()
    reason = f"bh:publish {bead} — human publication gate (external upstream)"
    old = hive.gate(bead, reason)
    assert f"gate {old} predates content binding" in _refused(hive, bead)
    hive.resolve(old, "approved")
    error = _refused(hive, bead)
    assert f"gate {old} predates content binding" in error and "Opened publication gate" in error


def test_a_token_opens_no_approval(hive):
    planted = "ghp_" + "B" * 36
    bead = hive.bead(body=f"see {planted}")
    error = _refused(hive, bead)
    assert "body" in error and planted not in error
    assert hive.gates() == []


def test_warnings_reach_the_approver(hive):
    bead = hive.bead(body="see /home/someone/x")
    _title, warnings = hive.comments(hive.bh_gate(bead))
    assert "body: host path (1)" in warnings


def test_a_bead_already_linked_upstream_is_not_updated(hive):
    bead = hive.bead()
    hive.edit(bead, "--external-ref", "https://github.com/up/widget/issues/3")
    assert "does not update one" in _refused(hive, bead)


def test_an_approval_is_withdrawn_by_reopening_not_by_closing_again(hive):
    bead = hive.bead()
    gate = hive.bh_gate(bead)
    hive.resolve(gate, "approved")
    hive.resolve(gate, "declined, do not publish")  # reports success, stores nothing
    assert [g["close_reason"] for g in hive.gates() if g["id"] == gate] == ["approved"]
    bd("reopen", gate, cwd=hive.path, capture=True)
    assert f"gate {gate} is open" in _refused(hive, bead)


@pytest.mark.parametrize(
    "note",
    ["{reason} - declined, see the thread", "BH:PUBLISH hold: do not send"],
)
@pytest.mark.parametrize("closed", [True, False])
def test_a_later_gate_that_speaks_of_publishing_stops_an_older_approval(
    hive, monkeypatch, note, closed
):
    bead = hive.bead()
    approved = hive.bh_gate(bead)
    hive.resolve(approved, "approved")
    reason = f"bh:publish {bead} — human publication gate (external upstream)"
    later = hive.gate(bead, note.format(reason=reason))
    if closed:
        hive.resolve(later, "declined")
    _at(monkeypatch, {approved: "2026-01-01T00:00:00Z", later: "2026-01-02T00:00:00Z"})
    assert f"a later gate ({later})" in _refused(hive, bead)


def test_an_older_note_about_publishing_does_not_stop_a_newer_approval(hive, monkeypatch):
    bead = hive.bead()
    older = hive.gate(bead, "security: hold bh:publish until scan")
    hive.resolve(older)
    approved = hive.bh_gate(bead)
    hive.resolve(approved, "approved")
    _at(monkeypatch, {older: "2026-01-01T00:00:00Z", approved: "2026-01-02T00:00:00Z"})
    assert hive.publish(bead) == (0, "")


def test_no_gate_refuses(hive):
    _refused(hive, hive.bead())


def test_an_open_gate_refuses_and_names_the_approving_command(hive):
    bead = hive.bead()
    gate = hive.bh_gate(bead)
    assert f"gate resolve {gate} --reason approved`" in _refused(hive, bead)


def test_a_new_gate_after_a_decline_holds_until_it_is_approved(hive):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "declined, do not publish")
    hive.edit(bead, "--title", "reworded")
    again = hive.bh_gate(bead)
    assert f"gate {again} is open" in _refused(hive, bead)


@pytest.mark.parametrize(
    "text",
    [
        "security: hold bh:publish until scan",
        "who runs bh:publish?",
        "bh:publish {bead} — human publication gate (external upstream), or not",
        "bh:publish {other} — human publication gate (external upstream) for {bead}",
    ],
)
def test_a_foreign_gate_never_approves_and_is_not_reused(hive, text):
    bead = hive.bead()
    foreign = hive.gate(bead, text.format(bead=bead, other=hive.bead()))
    hive.resolve(foreign, "approved")
    error = _refused(hive, bead)
    assert "Opened publication gate" in error
    assert foreign not in [g["id"] for g in hive.gates() if g["status"] != "closed"]
    assert len([g for g in hive.gates() if g["status"] != "closed"]) == 1


def test_a_publication_gate_of_another_type_does_not_count(hive):
    bead = hive.bead()
    reason = f"bh:publish {bead} — human publication gate (external upstream)"
    gate = hive._new(
        "gate", "create", "--blocks", bead, "--type", "timer", "--timeout", "1h", "--reason", reason
    )
    hive.resolve(gate, "approved")
    _refused(hive, bead)


@pytest.mark.parametrize(
    "text", ["security: scan", "release hold", "bh:review " + "a" * 40, "who knows"]
)
def test_another_open_gate_on_the_bead_refuses(hive, text):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    other = hive.gate(bead, text)
    assert other in _refused(hive, bead)
    hive.resolve(other)
    assert hive.publish(bead) == (0, "")


def test_an_open_gate_of_another_bead_does_not_refuse(hive):
    bead, other = hive.bead(), hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    hive.gate(other, "security: scan")
    assert hive.publish(bead) == (0, "")


def _at(monkeypatch, times: dict[str, str | None]) -> None:
    """The store's gate rows with these creation times (bd stamps whole seconds)."""
    real = contributor._bead_gates

    def stamped(bead, cwd):
        return [{**g, "created_at": times.get(g["id"], g["created_at"])} for g in real(bead, cwd)]

    monkeypatch.setattr(contributor, "_bead_gates", stamped)


@pytest.mark.parametrize(
    ("older", "newer", "pushes"),
    [("declined", "approved", True), ("approved", "declined", False)],
)
def test_the_newest_publication_gate_decides(hive, monkeypatch, older, newer, pushes):
    bead = hive.bead()
    first = hive.bh_gate(bead)
    hive.resolve(first, older)
    hive.edit(bead, "--title", "reworded")
    second = hive.bh_gate(bead)
    hive.resolve(second, newer)
    _at(monkeypatch, {first: "2026-01-01T00:00:00Z", second: "2026-01-02T00:00:00Z"})
    assert (hive.publish(bead)[0] == 0) is pushes
    assert bool(hive.pushed) is pushes


@pytest.mark.parametrize("stamp", ["2026-01-01T00:00:00Z", "", "soon", None])
def test_two_publication_gates_with_no_newest_refuse(hive, monkeypatch, stamp):
    bead = hive.bead()
    first = hive.bh_gate(bead)
    hive.resolve(first, "approved")
    hive.edit(bead, "--title", "reworded")
    second = hive.bh_gate(bead)
    hive.resolve(second, "approved")
    _at(monkeypatch, {first: "2026-01-01T00:00:00Z", second: stamp})
    _refused(hive, bead)


@pytest.mark.parametrize(
    "answer",
    [
        Completed(1, "", "boom"),
        Completed(0, "", ""),
        Completed(0, "[{", ""),
        Completed(0, '{"error": "x"}', ""),
        Completed(0, '["gate"]', ""),
    ],
)
def test_an_unreadable_gate_list_refuses(hive, monkeypatch, answer):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    run = contributor.bd.run

    def unreadable(args, cwd, **kwargs):
        return answer if args[:2] == ["gate", "list"] else run(args, cwd, **kwargs)

    monkeypatch.setattr(contributor.bd, "run", unreadable)
    assert "could not be read" in _refused(hive, bead)


def test_after_the_gates_only_the_content_is_read_again_before_the_push(hive, monkeypatch):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    calls: list[list[str]] = []
    run = contributor.bd.run

    def recorded(args, cwd, **kwargs):
        calls.append(list(args))
        return run(args, cwd, **kwargs)

    monkeypatch.setattr(contributor.bd, "run", recorded)
    assert hive.publish(bead) == (0, "")
    push = calls.index(["github", "push", "--issues", bead])
    last_gates = max(i for i, call in enumerate(calls[:push]) if call[:2] == ["gate", "list"])
    # what the gate showed, the bead again, the target again: nothing else
    assert [call[0] for call in calls[last_gates + 1 : push]] == ["comments", "show", "config"]


def test_an_edit_between_the_approval_check_and_the_push_sends_nothing(hive, monkeypatch):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    real = contributor.publication_refusal

    def edited_meanwhile(*args):
        refusal = real(*args)
        hive.edit(bead, "--title", "another")
        return refusal

    monkeypatch.setattr(contributor, "publication_refusal", edited_meanwhile)
    assert "changed while it was being published" in _refused(hive, bead)


def test_a_partial_id_is_checked_and_pushed_as_the_bead_it_names(hive):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    assert hive.publish(bead.split("-", 1)[1]) == (0, "")
    assert hive.pushed == [["github", "push", "--issues", bead]]
