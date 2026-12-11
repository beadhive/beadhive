"""Review state as a label swap plus a comment event (bh-vx6qni.4, amendment 1).

Off the writer under ``open`` + ``work.integration.mode: shared`` the shell records a
state-dimension transition with :class:`beadhive_core.CommentEventStates` instead of ``bd
set-state`` (whose event is a child bead no replica may create). Fake ports only; the clock is a
constant, never read.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from beadhive_core import (
    STATE_EVENT_MARKER,
    CommentEventStates,
    StateUpdateFailed,
    state_event_comment,
    state_event_from_comment,
    state_events_from_comments,
)

BEAD = "bh-7"
AT = "2026-12-07T12:00:00+00:00"


@dataclass
class Labels:
    """The ``StateLabels`` port: one bead's labels and comments; `fail` names the write
    (``add`` / ``remove`` / ``comment``) to refuse, once."""

    current: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    writes: list[tuple[str, str, str]] = field(default_factory=list)
    fail: str = ""

    def labels(self, bead: str) -> list[str]:
        assert bead == BEAD
        return list(self.current)

    def _write(self, what: str, value: str, actor: str) -> None:
        if self.fail == what:
            self.fail = ""
            raise StateUpdateFailed(1, f"{what} refused")
        self.writes.append((what, value, actor))

    def add_label(self, bead: str, label: str, *, actor: str) -> None:
        self._write("add", label, actor)
        self.current.append(label)

    def remove_label(self, bead: str, label: str, *, actor: str) -> None:
        self._write("remove", label, actor)
        self.current.remove(label)

    def add_comment(self, bead: str, text: str, *, actor: str) -> None:
        self._write("comment", text, actor)
        self.comments.append(text)


def _states(labels: Labels, sha_of=None) -> CommentEventStates:
    return CommentEventStates(labels, clock=lambda: AT, sha_of=sha_of)


def test_a_transition_is_a_label_swap_plus_one_comment_carrying_the_event() -> None:
    labels = Labels(["component:x", "review:changes-requested"])

    _states(labels).set_state(
        BEAD, "review", "pending", reason="submitted abc1234", actor="dev/alice"
    )

    assert labels.current == ["component:x", "review:pending"]
    assert [(what, value) for what, value, _ in labels.writes[:2]] == [
        ("add", "review:pending"),
        ("remove", "review:changes-requested"),
    ]
    assert {actor for _, _, actor in labels.writes} == {"dev/alice"}
    [comment] = labels.comments
    assert comment == (
        f"{STATE_EVENT_MARKER} review=pending\n"
        "State change: review → pending\n"
        "Reason: submitted abc1234\n"
        "Sha: abc1234\n"
        "Actor: dev/alice\n"
        f"At: {AT}"
    )


def test_a_label_already_set_is_not_rewritten_but_the_event_is_still_recorded() -> None:
    labels = Labels(["review:pending"])

    _states(labels).set_state(BEAD, "review", "pending", reason="submitted abc1234", actor="d/a")

    assert [what for what, _, _ in labels.writes] == ["comment"]


def test_the_sha_comes_from_the_submit_reason_else_from_the_review_under_way() -> None:
    labels = Labels(["review:pending"])
    states = _states(labels, sha_of=lambda bead: "0ddba11")

    states.set_state(
        BEAD, "review", "changes-requested", reason="changes requested by r/b: x", actor="r/b"
    )

    event = state_event_from_comment({"id": "c1", "issue_id": BEAD, "text": labels.comments[0]})
    assert event is not None and event["sha"] == "0ddba11"


def test_a_failing_sha_lookup_never_refuses_the_transition() -> None:
    labels = Labels(["review:pending"])

    def broken(bead: str) -> str:
        raise RuntimeError("gate list failed")

    _states(labels, sha_of=broken).set_state(BEAD, "review", "approved", reason="ok", actor="r/b")

    assert labels.current == ["review:approved"]
    assert "Sha:" not in labels.comments[0]


@pytest.mark.parametrize("fail", ["add", "remove", "comment"])
def test_a_refused_write_undoes_the_ones_before_it_and_raises(fail: str) -> None:
    labels = Labels(["review:changes-requested"], fail=fail)

    with pytest.raises(StateUpdateFailed):
        _states(labels).set_state(
            BEAD, "review", "pending", reason="submitted abc1234", actor="d/a"
        )

    assert labels.current == ["review:changes-requested"]
    assert labels.comments == []


def test_the_parsed_comment_reads_like_the_event_bead_set_state_writes() -> None:
    text = state_event_comment(
        "review",
        "changes-requested",
        reason="changes requested by r/b:\n  add a test",
        actor="r/b",
        at=AT,
        sha="abc1234",
    )

    event = state_event_from_comment(
        {"id": "c9", "issue_id": BEAD, "author": "bees", "text": text, "created_at": "x"}
    )

    assert event == {
        "id": f"{BEAD}#comment-c9",
        "issue_type": "event",
        "source": "comment",
        "parent": BEAD,
        "title": "State change: review → changes-requested",
        "description": (
            "Set review to changes-requested\n\nReason: changes requested by r/b: add a test"
        ),
        "sha": "abc1234",
        "actor": "r/b",
        "created_at": AT,
        "status": "closed",
    }


def test_only_a_comment_that_starts_with_the_marker_is_an_event() -> None:
    event = state_event_comment("review", "pending", reason="submitted abc1234", actor="d", at=AT)
    rows = [
        {"id": "1", "text": "State change: review → pending"},
        {"id": "2", "text": f"lgtm\n{event}"},
        {"id": "3", "text": f"{STATE_EVENT_MARKER} review pending"},
        {"id": "4", "text": event, "created_at": "2026-12-07T12:00:01Z"},
        "not a row",
    ]

    events = state_events_from_comments(rows, BEAD)

    assert [e["id"] for e in events] == [f"{BEAD}#comment-4"]
    assert state_events_from_comments(None, BEAD) == []
