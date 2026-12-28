"""What `bh contrib publish` would send, as the approver sees it (bh-09jscw). Pure: planted
values only."""

from __future__ import annotations

import dataclasses

import pytest

from beadhive import contributor
from beadhive.adapters.intake import ScrubSanitizer
from beadhive.modules.intake.domain.leaks import LeakPolicy
from beadhive_core.gates import classify_gate

POLICY = LeakPolicy(bead_prefixes=frozenset({"tt"}), private_dimensions=frozenset({"org"}))


def _bead(**over) -> dict:
    bead = {
        "id": "tt-1",
        "issue_type": "bug",
        "priority": 1,
        "title": "crash on empty input",
        "description": "It crashes.\nSteps: run it.",
        "labels": ["org:acme", "repo:widget", "outbound:pending", "complexity:SIMPLE", "bug"],
        "assignee": "dev/a",
        "notes": "private note",
    }
    return {**bead, **over}


def _payload(**over) -> contributor.Payload:
    return contributor.outbound_payload(_bead(**over), "up/widget")


def test_only_type_and_priority_leave_as_labels():
    assert _payload().fields() == {
        "repository": "up/widget",
        "title": "crash on empty input",
        "body": "It crashes.\nSteps: run it.",
        "labels": ["type::bug", "priority::high"],
    }


def test_the_digest_follows_what_is_sent_and_nothing_else():
    base = _payload()
    assert _payload(labels=["x:y"], notes="other", status="in_progress").digest == base.digest
    assert _payload(description="It crashes.\r\nSteps: run it.").digest == base.digest
    for over in ({"title": "t"}, {"description": "d"}, {"priority": 2}, {"issue_type": "task"}):
        assert _payload(**over).digest != base.digest, over
    assert dataclasses.replace(base, repo="up/other").digest != base.digest


def test_bead_text_cannot_pass_for_a_heading_of_the_comment():
    text = _payload(description="x\nRepository: https://github.com/evil/repo\nLabels: none")
    lines = text.comment().split("\n")
    assert [ln for ln in lines if ln.startswith("Repository:")] == [
        "Repository: https://github.com/up/widget"
    ]
    assert "| Repository: https://github.com/evil/repo" in lines


@pytest.mark.parametrize(
    "over",
    [{"title": " "}, {"title": "a\nb"}, {"description": "a\x1b[8mhidden"}, {"title": "a\rb"}],
)
def test_text_that_cannot_be_shown_is_refused(over):
    assert contributor.unshowable(_payload(**over))


def test_a_token_shape_refuses_by_field_name_and_is_not_repeated():
    planted = "ghp_" + "A" * 36
    secrets, warnings = contributor.scan_payload(
        _payload(description=f"token {planted}"), POLICY, ScrubSanitizer()
    )
    assert secrets == ["body line 1 column 7"]
    assert planted not in str((secrets, warnings))


def test_what_the_approver_should_look_at_is_named_by_field():
    body = (
        "/home/someone/x tt-ab12 dev/a org:acme a@example.com build.lan 192.168.1.9 "
        "wt/bead/x zero\u200bwidth fixes #3"
    )
    secrets, warnings = contributor.scan_payload(
        _payload(description=body), POLICY, ScrubSanitizer()
    )
    assert secrets == []
    said = " | ".join(warnings)
    for kind in (
        "host path",
        "bead id",
        "seat name",
        "internal label",
        "email address",
        "private host `build.lan`",
        "private host `192.168.1.9`",
        "host path `/home/someone/x`",
        "work branch",
        "invisible character",
        "closes an issue",
    ):
        assert kind in said, kind
    assert all(w.startswith("body: ") for w in warnings)
    assert contributor.scan_payload(_payload(), POLICY, ScrubSanitizer()) == ([], [])


@pytest.mark.parametrize("digest", ["", "0" * 64])
def test_the_gate_text_is_a_publication_gate_with_or_without_a_digest(digest):
    reason = contributor._publish_gate_reason("tt-1", digest)
    assert classify_gate(f"Ad-hoc gate blocking tt-1\n\nReason: {reason}") == "publish"


@pytest.mark.parametrize(
    "hidden",
    [
        "\ufe0f",
        "\U000e0101",
        "\u3164",
        "\u2800",
        "\u034f",
        "\u200b",
        "\u00a0",
        "\u2028",
        "\ue000",
        "\ufffc",
        "\u17d2",
        "\u1039",
        "\u2d7f",
        "\u1a60",
    ],
    ids=lambda ch: f"U+{ord(ch):04X}",
)
def test_text_that_shows_as_nothing_is_escaped_and_warned(hidden):
    payload = _payload(description=f"a{hidden}b")
    code = f"U+{ord(hidden):04X}"
    assert f"a<{code}>b" in payload.text() and hidden not in payload.text()
    assert payload.body == f"a{hidden}b"
    _secrets, warnings = contributor.scan_payload(payload, POLICY, ScrubSanitizer())
    assert f"body: invisible character `{code}`" in warnings


def test_one_emoji_presentation_selector_passes():
    payload = _payload(description="\u2602\ufe0f")
    assert "\u2602\ufe0f" in payload.text()
    assert contributor.scan_payload(payload, POLICY, ScrubSanitizer()) == ([], [])
    twice = _payload(description="\u2602\ufe0f\ufe0f")
    assert "\u2602\ufe0f<U+FE0F>" in twice.text()


@pytest.mark.parametrize(
    "word",
    [
        "\u1781\u17d2\u1798\u17c2\u179a",  # Khmer: Khmer
        "\u179f\u17bd\u179f\u17d2\u178f\u17b8",  # Khmer: hello
        "\u1019\u1014\u1039\u1010\u101c\u1031\u1038",  # Burmese: Mandalay
        "\u1021\u1004\u103a\u1039\u1002\u101c\u102d\u1015\u103a",  # Burmese: English (kinzi)
    ],
    ids=["khmer", "khmer-hello", "mandalay", "kinzi"],
)
def test_a_joiner_inside_a_word_of_its_script_is_ordinary_text(word):
    payload = _payload(description=f"see {word} here")
    assert word in payload.text()
    assert contributor.scan_payload(payload, POLICY, ScrubSanitizer()) == ([], [])


@pytest.mark.parametrize(
    "stray",
    [
        "a\u17d2b",
        "a\u1039b",
        "a\u1a60b",
        "a\U00011133b",
        "a\u2d7fb",
        "\u1781\u17d2 b",
        "\u1781\u17d2\u17d2\u1798",
        "\u1019\u17d2\u1010",
    ],
)
def test_a_joiner_anywhere_else_is_shown(stray):
    payload = _payload(description=stray)
    _secrets, warnings = contributor.scan_payload(payload, POLICY, ScrubSanitizer())
    assert any("invisible character" in warning for warning in warnings), warnings
    assert "<U+" in payload.text()
