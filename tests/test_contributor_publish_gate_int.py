"""The publication gate of ``contributor.publish`` on a real bd store (bh-zy6drl, bh-09jscw).

GitHub is the one thing replaced: a fake behind the adapter's HTTP seam records every request,
the token is a planted one, and any ``bd github`` call is a failure."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections import namedtuple
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from beadhive import contributor, registry
from beadhive.cli import app
from beadhive.state import OUTBOUND_PENDING
from beadhive_plugins.credentials import ResolvedToken
from harness.beads import bd
from harness.server_store import store_template, stores

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed"),
]

Completed = namedtuple("Completed", "returncode stdout stderr")

SEAT = "contrib/ann"


TOKEN = "ghp_" + "P" * 36  # planted


class Killed(BaseException):
    """The process dies here: nothing catches it and nothing is tidied up."""


class FakeGitHub:
    """github.com behind the adapter's ``httpx`` seam."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.answer = None  # a callable for the next request only, else a new issue

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer, self.answer = self.answer, None
        if answer is not None:
            return answer(request)
        url = f"https://github.com/up/widget/issues/{len(self.requests)}"
        return httpx.Response(201, json={"html_url": url})

    def sent(self) -> list[dict]:
        return [json.loads(request.content) for request in self.requests]


class Hive:
    def __init__(self, path, github):
        self.path = path
        self.github = github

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

    def resolve(self, gate: str, reason: str | None = None, who: str = "Pat") -> None:
        flag = [] if reason is None else ["--reason", reason]
        bd("gate", "resolve", gate, *flag, "--actor", who, cwd=self.path, capture=True)

    def comments(self, gate: str) -> list[str]:
        out = bd("comments", gate, "--json", cwd=self.path, capture=True)
        return [row["text"] for row in json.loads(out.stdout or "null") or []]

    def show(self, issue: str) -> str:
        return bd("show", issue, cwd=self.path, capture=True).stdout

    def data(self, bead: str) -> dict:
        (row,) = json.loads(bd("show", bead, "--json", cwd=self.path, capture=True).stdout)
        return row

    def publish(self, bead: str) -> tuple[int, str]:
        code, error, _message = contributor.publish(self.path, bead, SEAT)
        return code, error


@pytest.fixture
def hive(tmp_path, tmp_path_factory, monkeypatch):
    for name in (
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_OWNER",
        "GITHUB_REPO",
        "GITHUB_REPOSITORY",
    ):
        monkeypatch.delenv(name, raising=False)
    github = FakeGitHub()
    token = ResolvedToken(TOKEN, "env:GITHUB_TOKEN")
    monkeypatch.setattr(contributor, "_token_source", lambda cfg: lambda: token)
    monkeypatch.setattr(
        contributor, "_github_transport", lambda: httpx.MockTransport(github.handle)
    )
    real = contributor.bd.run

    def run(args, cwd, **kwargs):
        assert args[:1] != ["github"], args
        return real(args, cwd, **kwargs)

    monkeypatch.setattr(contributor.bd, "run", run)
    with stores(tmp_path) as held:
        store = held.copy(store_template(tmp_path_factory, "pg"))
        store.pin_ambient_port(monkeypatch)
        for key, value in (("github.owner", "up"), ("github.repo", "widget")):
            bd("config", "set", key, value, cwd=store.path, capture=True)
        # bd 1.3.4 refuses to pull over uncommitted settings; bd 1.4.0 does not.
        committed = bd("dolt", "commit", "-m", "settings", cwd=store.path, capture=True)
        assert committed.returncode == 0, committed.stderr
        yield Hive(store.path, github)


def _refused(hive: Hive, bead: str) -> str:
    code, error = hive.publish(bead)
    assert (code, hive.github.requests) == (1, []), error
    return error


def test_an_approved_gate_creates_exactly_the_approved_issue(hive):
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    assert hive.publish(bead) == (0, "")
    (request,) = hive.github.requests
    assert (request.method, str(request.url)) == (
        "POST",
        "https://api.github.com/repos/up/widget/issues",
    )
    assert request.headers["authorization"].endswith(TOKEN)
    assert hive.github.sent() == [
        {
            "title": "upstream crash",
            "body": "It crashes.",
            "labels": ["type::task", "priority::medium"],
        }
    ]
    data = hive.data(bead)
    assert data["external_ref"] == "https://github.com/up/widget/issues/1"
    assert "publish:approved" in data["labels"]
    assert data["metadata"]["publication"]["state"] == "sent"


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
    content, note = hive.comments(gate)  # no automatic push here, so the one warning
    assert "another host can't see this send" in note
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
    assert ([g["id"] for g in hive.gates()], hive.comments(gate)) == ([gate], [content, note])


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
    assert "body: host path `/home/someone/x`" in warnings


def test_a_bead_already_linked_upstream_is_not_updated(hive):
    bead = hive.bead()
    hive.edit(bead, "--external-ref", "https://github.com/up/widget/issues/3")
    assert "isn't supported yet" in _refused(hive, bead)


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
    assert bool(hive.github.requests) is pushes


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
    names = [call[0] for call in calls]
    first_gates = names.index("gate")
    last_gates = max(i for i, name in enumerate(names) if name == "gate")
    # the bead and the target again, then the gates again, what the gate showed and who
    # approved it, then the record of the send
    between = names[first_gates + 1 : last_gates]
    assert "show" in between and "config" in between
    after = names[last_gates + 1 :]
    assert [name for name in after[: after.index("update")] if name != "sql"] == ["comments"]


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
    assert hive.data(bead)["external_ref"] == "https://github.com/up/widget/issues/1"


# ---- the send: at most one create ---------------------------------------------------------


def _approved(hive: Hive) -> str:
    bead = hive.bead()
    hive.resolve(hive.bh_gate(bead), "approved")
    return bead


def _die(*_args, **_kwargs):
    raise Killed


def _die_at(monkeypatch, *head: str) -> None:
    run = contributor.bd.run

    def dying(args, cwd, **kwargs):
        if list(args[: len(head)]) == list(head) or (head[0] in args and head[0].startswith("-")):
            raise Killed
        return run(args, cwd, **kwargs)

    monkeypatch.setattr(contributor.bd, "run", dying)


def _killed(hive: Hive, bead: str) -> None:
    with pytest.raises(Killed):
        hive.publish(bead)


def test_killed_before_the_call_a_rerun_creates_nothing(hive):
    bead = _approved(hive)
    hive.github.answer = _die  # "sending" is written, the request never gets there
    _killed(hive, bead)
    assert hive.data(bead)["metadata"]["publication"]["state"] == "sending"
    code, error = hive.publish(bead)
    assert (code, len(hive.github.requests)) == (1, 1), error
    assert "result is unknown" in error and "Search up/widget" in error


def test_killed_before_the_result_is_recorded_a_rerun_creates_nothing(hive, monkeypatch):
    bead = _approved(hive)
    record = contributor._record

    def dies_on_sent(cwd, name, document, actor):
        if document["state"] == "sent":
            raise Killed
        return record(cwd, name, document, actor)

    with monkeypatch.context() as patched:
        patched.setattr(contributor, "_record", dies_on_sent)
        _killed(hive, bead)
    code, error = hive.publish(bead)
    assert (code, len(hive.github.requests)) == (1, 1), error
    assert "result is unknown" in error


@pytest.mark.parametrize("dies_on", ["--external-ref", "set-state"])
def test_killed_after_the_result_is_recorded_a_rerun_only_finishes(hive, monkeypatch, dies_on):
    bead = _approved(hive)
    with monkeypatch.context() as patched:
        _die_at(patched, dies_on)
        _killed(hive, bead)
    assert hive.publish(bead) == (0, "")
    assert len(hive.github.requests) == 1
    data = hive.data(bead)
    assert data["external_ref"] == "https://github.com/up/widget/issues/1"
    assert "publish:approved" in data["labels"]
    code, error = hive.publish(bead)
    assert (code, len(hive.github.requests)) == (1, 1)
    assert "already published: https://github.com/up/widget/issues/1" in error


def _status(code: int, **headers):
    return lambda _request: httpx.Response(code, json={"message": f"no {TOKEN}"}, headers=headers)


def _drop(request):
    raise httpx.ReadTimeout("gone", request=request)


@pytest.mark.parametrize(
    "answer",
    [
        _status(500),
        _status(502),
        _drop,
        _status(301, location="https://api.github.com/elsewhere"),
        lambda _request: httpx.Response(201, json={"number": 3}),
        lambda _request: httpx.Response(201, content=b"<html>"),
    ],
    ids=["500", "502", "timeout", "redirect", "no-url", "unreadable"],
)
def test_an_unknown_result_is_never_retried(hive, answer):
    bead = _approved(hive)
    hive.github.answer = answer
    for _run in range(2):
        code, error = hive.publish(bead)
        assert (code, len(hive.github.requests)) == (1, 1), error
        assert "result is unknown" in error and TOKEN not in error
    # the last hand step, when the search finds nothing
    bd("update", bead, "--unset-metadata", "publication", cwd=hive.path, capture=True)
    assert hive.publish(bead) == (0, "")
    assert len(hive.github.requests) == 2


@pytest.mark.parametrize(
    "answer",
    [_status(401), _status(403), _status(404), _status(422), _status(429, **{"retry-after": "1"})],
    ids=["401", "403", "404", "422", "rate-limit"],
)
def test_a_refusal_by_github_leaves_the_bead_sendable(hive, answer):
    bead = _approved(hive)
    hive.github.answer = answer
    code, error = hive.publish(bead)
    assert (code, len(hive.github.requests)) == (1, 1), error  # one request, no resend
    assert "nothing was created" in error and TOKEN not in error
    assert "publication" not in (hive.data(bead).get("metadata") or {})
    assert hive.publish(bead) == (0, "")


@pytest.mark.parametrize("source", [lambda: None, _die], ids=["none", "fails"])
def test_without_a_token_nothing_is_recorded(hive, monkeypatch, source):
    bead = _approved(hive)

    def failing():
        if source is _die:
            raise RuntimeError(f"helper said {TOKEN}")
        return None

    monkeypatch.setattr(contributor, "_token_source", lambda cfg: failing)
    error = _refused(hive, bead)
    assert "no GitHub token" in error and TOKEN not in error
    assert "publication" not in (hive.data(bead).get("metadata") or {})


def test_without_githubkit_nothing_is_recorded(hive, monkeypatch):
    from beadhive.bootstrap import tracker

    bead = _approved(hive)
    monkeypatch.setattr(tracker, "github_create_missing", lambda: "githubkit")
    assert "beadhive[github]" in _refused(hive, bead)
    assert "publication" not in (hive.data(bead).get("metadata") or {})


def test_a_send_started_meanwhile_is_not_repeated(hive, monkeypatch):
    bead = _approved(hive)
    real = contributor.publication_refusal

    def sent_meanwhile(*args):
        refusal = real(*args)
        record = {"state": "sending", "repo": "up/widget", "title": "upstream crash"}
        assert contributor._record(hive.path, bead, record, SEAT) == ""
        return refusal

    monkeypatch.setattr(contributor, "publication_refusal", sent_meanwhile)
    assert "result is unknown" in _refused(hive, bead)


def test_an_external_ref_is_not_taken(hive):
    bead = _approved(hive)
    code, error, _message = contributor.publish(hive.path, bead, SEAT, external_ref="gh-42")
    assert (code, hive.github.requests) == (1, [])
    assert "bh creates the issue and sets the reference" in error


def test_a_variable_naming_another_repository_is_said_to_be_ignored(hive, monkeypatch):
    monkeypatch.setenv("GITHUB_OWNER", "someone-else")
    bead = hive.bead()
    error = _refused(hive, bead)
    assert "GITHUB_OWNER says `someone-else` and is ignored" in error
    assert error.index("Warning") < error.index("What would be made public")
    assert "cannot be taken back" in error and "Only a person may approve" in error


# ---- review round: invisible text, limits, approver, repair --------------------------------


def test_invisible_text_is_shown_as_an_escape_and_sent_as_approved(hive):
    raw = "it\ufe0f crashes\u3164 \u2602\ufe0f"
    bead = hive.bead(body=raw)
    gate = hive.bh_gate(bead)
    shown = "\n".join(hive.comments(gate))
    assert "it<U+FE0F> crashes<U+3164> \u2602\ufe0f" in shown
    assert "invisible character `U+3164`" in shown
    hive.resolve(gate, "approved")
    assert hive.publish(bead) == (0, "")
    assert hive.github.sent()[0]["body"] == raw


@pytest.mark.parametrize(
    "over", [{"title": "t" * 257}, {"body": "d" * 65537}], ids=["title", "body"]
)
def test_text_over_githubs_limit_is_refused_before_a_gate(hive, over):
    bead = hive.bead(**over)
    assert "GitHub allows" in _refused(hive, bead)
    assert hive.gates() == []


def test_a_very_long_body_is_shown_whole_on_the_gate(hive):
    bead = hive.bead(body="x" + "\n" * 65000 + "end")
    gate = hive.bh_gate(bead)
    assert "| end" in hive.comments(gate)[0]
    hive.resolve(gate, "approved")
    assert hive.publish(bead) == (0, "")


@pytest.mark.parametrize("failing", [0, 1], ids=["content", "warnings"])
def test_a_rerun_repairs_a_gate_a_failed_comment_left(hive, monkeypatch, failing):
    bead = hive.bead(body="see /home/planted/widget.toml")
    run = contributor.bd.run
    seen = []

    def once(args, cwd, **kwargs):
        if list(args[:2]) == ["comments", "add"]:
            seen.append(args)
            if len(seen) == failing + 1:
                return subprocess.CompletedProcess(args, 1, "", "disk full")
        return run(args, cwd, **kwargs)

    monkeypatch.setattr(contributor.bd, "run", once)
    assert "does not show its content" in _refused(hive, bead)
    (gate,) = hive.gates()
    _refused(hive, bead)
    texts = hive.comments(gate["id"])
    assert len(texts) == 2 and "widget.toml" in texts[1]
    _refused(hive, bead)
    assert hive.comments(gate["id"]) == texts


@pytest.mark.parametrize("key, value", [("owner", ".."), ("repo", "."), ("repo", "..")])
def test_a_dot_name_is_not_a_repository(hive, key, value):
    bd("config", "set", f"github.{key}", value, cwd=hive.path, capture=True)
    bead = hive.bead()
    assert "no upstream repository" in _refused(hive, bead)
    assert hive.gates() == []


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
def test_a_connection_never_made_leaves_the_bead_sendable(hive, error):
    bead = _approved(hive)

    def refused(request):
        raise error("name lookup failed", request=request)

    hive.github.answer = refused
    code, said = hive.publish(bead)
    assert code == 1 and "nothing was created" in said
    assert "publication" not in (hive.data(bead).get("metadata") or {})
    assert hive.publish(bead) == (0, "")


@pytest.mark.parametrize(
    "who, reason",
    [
        ("contrib/ann", "approved"),
        ("dev/x", "approved"),
        ("disp/y", "approved"),
        ("Dev/x", "approved"),
        ("Pat", "approved by contrib/ann"),
    ],
)
def test_an_agent_seat_cannot_approve(hive, who, reason):
    bead = hive.bead()
    gate = hive.bh_gate(bead)
    hive.resolve(gate, reason, who=who)
    error = _refused(hive, bead)
    assert "only a person may approve" in error and f"reopen {gate}" in error


def test_the_actor_that_asked_cannot_approve(hive, monkeypatch):
    bead = hive.bead()
    gate = hive.bh_gate(bead)
    monkeypatch.setattr(contributor, "names_a_seat", lambda name: False)
    hive.resolve(gate, "approved", who=SEAT)
    assert "only a person may approve" in _refused(hive, bead)


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"actor": "", "event_type": "closed", "created_at": "2"}],
        [
            {"actor": "Pat", "event_type": "closed", "created_at": "1"},
            {"actor": "Pat", "event_type": "status_changed", "created_at": "2"},
        ],
        RuntimeError("sql read failed"),
    ],
    ids=["no-events", "no-actor", "closed-another-way", "unreadable"],
)
def test_an_approval_whose_author_cannot_be_read_is_refused(hive, monkeypatch, rows):
    bead = _approved(hive)

    def events(_cwd, _gate_id):
        if isinstance(rows, Exception):
            raise rows
        return rows

    monkeypatch.setattr(contributor, "_gate_events", events)
    assert "only a person may approve" in _refused(hive, bead)


def test_a_persons_later_approval_counts(hive, monkeypatch):
    bead = _approved(hive)
    rows = [
        {"actor": "dev/x", "event_type": "closed", "created_at": "1"},
        {"actor": "Pat", "event_type": "closed", "created_at": "2"},
    ]
    monkeypatch.setattr(contributor, "_gate_events", lambda _cwd, _gate: rows)
    assert hive.publish(bead) == (0, "")


# ---- another host: the bead state is pulled before the last check and pushed before the call


class Remote:
    """The store's state remote, at the engine."""

    def __init__(self, hive, monkeypatch):
        self.log: list[str] = []
        self.fail: dict[str, int] = {}
        self.listed = True
        self.on_pull = lambda: None
        self.hive = hive
        monkeypatch.setattr(contributor, "_state_engine", lambda: self)
        monkeypatch.setattr(contributor, "_pushes_by_itself", lambda _cwd: True)

    def _done(self, what):
        self.log.append(f"{what}:{len(self.hive.github.requests)}")
        self.fail[what] = self.fail.get(what, 99) - 1
        code = 1 if self.fail[what] == 0 else 0
        return subprocess.CompletedProcess([what], code, "", f"{what} rejected" if code else "")

    def list_remotes(self, _cwd):
        return namedtuple("Listing", "ok remotes error")(self.listed, ("origin",), "boom")

    def pull_state(self, _cwd):
        self.on_pull()
        return self._done("pull")

    def push_state(self, _cwd, actor="", message=""):
        return self._done("push")


def test_the_state_is_pulled_then_pushed_around_the_one_call(hive, monkeypatch):
    bead = _approved(hive)
    remote = Remote(hive, monkeypatch)
    assert hive.publish(bead) == (0, "")
    assert remote.log == ["pull:0", "push:0", "push:1"]


@pytest.mark.parametrize("what", ["pull", "push"])
def test_a_failed_sync_sends_nothing(hive, monkeypatch, what):
    bead = _approved(hive)
    remote = Remote(hive, monkeypatch)
    remote.fail[what] = 1
    assert f"{what} rejected" in _refused(hive, bead)
    assert "publication" not in (hive.data(bead).get("metadata") or {})
    assert hive.publish(bead) == (0, "")


def test_unreadable_remotes_send_nothing(hive, monkeypatch):
    bead = _approved(hive)
    Remote(hive, monkeypatch).listed = False
    assert "remotes could not be read" in _refused(hive, bead)


def test_another_hosts_send_arriving_with_the_pull_is_not_repeated(hive, monkeypatch):
    bead = _approved(hive)
    remote = Remote(hive, monkeypatch)
    record = {"state": "sending", "repo": "up/widget", "title": "upstream crash"}
    remote.on_pull = lambda: contributor._record(hive.path, bead, record, SEAT)
    assert "result is unknown" in _refused(hive, bead)


def test_an_approval_withdrawn_elsewhere_arrives_with_the_pull(hive, monkeypatch):
    bead = hive.bead()
    gate = hive.bh_gate(bead)
    hive.resolve(gate, "approved")
    remote = Remote(hive, monkeypatch)
    remote.on_pull = lambda: bd("reopen", gate, cwd=hive.path, capture=True)
    assert "is open" in _refused(hive, bead)


def test_without_automatic_push_the_state_is_only_pulled(hive, monkeypatch):
    bead = _approved(hive)
    remote = Remote(hive, monkeypatch)
    monkeypatch.setattr(contributor, "_pushes_by_itself", lambda _cwd: False)
    assert hive.publish(bead) == (0, "")
    assert remote.log == ["pull:0"]


def test_a_push_that_fails_after_the_send_says_to_pull_first(hive, monkeypatch):
    bead = _approved(hive)
    Remote(hive, monkeypatch).fail["push"] = 2
    code, _error, message = contributor.publish(hive.path, bead, SEAT)
    assert code == 0
    assert "the issue is published" in message and "bh doctor" in message
    assert f"`bh hive sync remotes --pull {contributor._hive_name(hive.path)}`" in message
    assert "if the host daemon is running" in message and "--push" not in message


def test_the_suggested_pull_only_pulls(hive, monkeypatch, tmp_path):
    """Another host pushed in between: the command merges it and pushes neither state nor code."""
    _automatic_push_on(hive, monkeypatch, tmp_path)
    monkeypatch.setattr(registry, "resolve_hive", lambda _cfg, _name: registry.entry_for_dir(0, 0))
    origin = tmp_path / "origin.git"

    def git(*args: str, cwd=hive.path) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        done = subprocess.run(["git", *identity, *args], cwd=cwd, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    git("init", "-q", "--bare", str(origin), cwd=tmp_path)
    git("init", "-q")  # the store may be a repository already
    git("checkout", "-q", "-B", "main")
    (Path(hive.path) / ".git" / "info" / "exclude").write_text("*\n!code\n")
    (Path(hive.path) / "code").write_text("one\n")
    git("add", "code")
    git("commit", "-qm", "one", "--no-verify")
    git("remote", "add", "origin", str(origin))
    git("push", "-q", "-u", "origin", "main")
    (Path(hive.path) / "code").write_text("held back\n")
    git("commit", "-qam", "unpushed", "--no-verify")
    _add_remote(hive, tmp_path)
    theirs = hive.bead(title="from another host")
    assert _engine().push_state(hive.path, message="theirs").returncode == 0
    bd("sql", "CALL DOLT_RESET('--hard', 'HEAD~1')", cwd=hive.path, capture=True)
    ours = hive.bead(title="ours")
    assert _engine().push_state(hive.path, message="ours").returncode != 0
    git("commit", "-qam", "bd's own files", "--no-verify", "--allow-empty")  # a clean tree
    before = (git("rev-parse", "main", cwd=origin), git("rev-parse", "HEAD"))

    result = CliRunner().invoke(app, ["hive", "sync", "remotes", "--pull", "planted"])

    assert result.exit_code == 0, result.output
    assert (git("rev-parse", "main", cwd=origin), git("rev-parse", "HEAD")) == before
    assert theirs in _on_remote(hive) and ours not in _on_remote(hive)
    assert hive.data(theirs)["title"] == "from another host"
    assert _engine().push_state(hive.path, message="automatic").returncode == 0
    assert ours in _on_remote(hive)


def test_an_unreadable_approver_says_to_approve_on_this_host(hive, monkeypatch):
    bead = _approved(hive)
    monkeypatch.setattr(contributor, "_gate_events", lambda _cwd, _gate: [])
    error = _refused(hive, bead)
    assert "host that publishes" in error and "reopen" in error


# ---- the real state remote: publish pushes only what the hive's own setting already pushes


def _engine():
    return contributor._state_engine()


def _add_remote(hive: Hive, tmp_path, *, push: bool = True) -> None:
    added = _engine().add_remote(hive.path, "origin", f"file://{tmp_path}/state-remote")
    assert added.returncode == 0, added.stderr
    if push:
        pushed = _engine().push_state(hive.path, message="seed")
        assert pushed.returncode == 0, pushed.stderr


def _on_remote(hive: Hive) -> set[str]:
    """The issues the remote holds, as of the last push or pull of this store."""
    rows = _engine().query_rows(hive.path, "SELECT id FROM issues AS OF 'remotes/origin/main'")
    return {str(row["id"]) for row in rows}


def _automatic_push_on(hive: Hive, monkeypatch, tmp_path, **more) -> None:
    """Plant ``hive.sync.auto_push`` for this store, as for a hive the daemon serves."""
    entry = {"provider": "github", "org": "up", "repo": "widget", "prefix": "planted", **more}
    planted = tmp_path / "planted-config.yaml"
    document = {"hive": {"sync": {"auto_push": {"enabled": True}}}, "managed_repos": [entry]}
    planted.write_text(json.dumps(document))  # JSON is YAML
    monkeypatch.setenv("BH_CONFIG", str(planted))
    monkeypatch.setattr(registry, "entry_for_dir", lambda _cfg, _cwd: entry)
    monkeypatch.setattr(registry, "hive_dir", lambda _entry: hive.path)


@pytest.mark.parametrize(
    ("planted", "pushed", "said"),
    [
        (None, False, "another host can't see this send until"),
        ({}, True, ""),
        ({"kind": "external"}, False, "pull-only"),
    ],
    ids=["off", "on", "pull-only"],
)
def test_publish_pushes_other_beads_only_where_the_hive_pushes_by_itself(
    hive, monkeypatch, tmp_path, planted, pushed, said
):
    if planted is not None:
        _automatic_push_on(hive, monkeypatch, tmp_path, **planted)
    _add_remote(hive, tmp_path)
    bead = hive.bead()
    gate = hive.bh_gate(bead)
    for shown in ("\n".join(hive.comments(gate)), _refused(hive, bead)):
        assert (said in shown) if said else ("another host" not in shown)
        assert "sync remotes" not in shown and "no command" not in shown
        assert "BH_BD_PASS" not in shown
    hive.resolve(gate, "approved")
    unrelated = hive.bead(title="unrelated", body="private")
    assert hive.publish(bead) == (0, "")
    assert (unrelated in _on_remote(hive)) is pushed


@pytest.mark.parametrize("automatic", [False, True], ids=["off", "on"])
def test_a_remote_never_pushed_holds_no_state_to_wait_for(hive, monkeypatch, tmp_path, automatic):
    if automatic:
        _automatic_push_on(hive, monkeypatch, tmp_path)
    bead = _approved(hive)
    _add_remote(hive, tmp_path, push=False)
    assert hive.publish(bead) == (0, "")
    assert len(hive.github.requests) == 1
