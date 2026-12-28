"""One classifier: the holds come first, and bh's own gates are known by their whole reason."""

from __future__ import annotations

import pytest

from beadhive_core.gates import classify_gate, review_gate_sha
from beadhive_core.review import Gate

HEAD = "Ad-hoc gate blocking bh-1\n\nReason: "
SHA = "0ddba11"


@pytest.mark.parametrize(
    "reason",
    [
        f"Review {SHA}",
        f"BH:REVIEW {SHA}",
        "bh:review 0DDBA11",
        f"review {SHA} with ops",
        f"please review {SHA}",
        f"review {SHA}\nand the rollout",
        f"review {SHA}\n\nReason: review {SHA}",
        f"bh:review {SHA} batch of things with ops",
        "bh:review ",
        "review the rollout plan",
    ],
)
def test_other_wording_is_not_a_review_gate(reason):
    assert classify_gate(HEAD + reason, await_type="human") == "other"


def test_a_review_gate_needs_a_review_gate_type():
    assert classify_gate(f"{HEAD}bh:review {SHA}", await_type="mail") == "other"
    assert review_gate_sha(f"{HEAD}bh:review {SHA}\n") == SHA


@pytest.mark.parametrize(
    "reason, kind",
    [
        (f"security: leak, reason: review {SHA}", "security"),
        (f"release-hold: until bh:review {SHA}", "release-hold"),
        ("intake-hold: external report", "intake-hold"),
        ("release-hold: security: audit", "release-hold"),
        ("kickoff bh-1", "kickoff"),
        (f"bh:review {SHA}", "review"),
    ],
)
def test_each_kind(reason, kind):
    assert classify_gate(HEAD + reason, await_type="human") == kind


def test_the_reason_field_marks_a_hold_over_a_review_description():
    gate = Gate("g1", "open", f"{HEAD}bh:review {SHA}", reason="security: leak")
    assert gate.is_security and not gate.is_review


def test_pr_merge_and_publish_are_known_by_their_whole_reason():
    assert classify_gate(f"{HEAD}pr-merge PR #3", await_type="gh:pr") == "pr-merge"
    assert classify_gate(f"{HEAD}pr-merge PR #3", await_type="human") == "other"
    published = f"{HEAD}bh:publish bh-1 — human publication gate (external upstream)"
    assert classify_gate(published, await_type="human") == "publish"
    assert classify_gate(f"{published} now", await_type="human") == "other"


@pytest.mark.parametrize(
    "reason, await_type",
    [
        (f"review {SHA} batch rollout", "human"),
        (f"bh:review {SHA} batch the rollout with ops: alice", "human"),
        (f"review {SHA} batch wave: bh-1", "human"),
        (f"bh:review {SHA} batch wave: bh-2, bh-3", "human"),
        (f"review {SHA} PR", "human"),
        (f"review {SHA} PR #5", "gh:pr"),
        (f"bh:review {SHA} PR #5", "human"),
        (f"bh:review {SHA} PR", "gh:pr"),
    ],
)
def test_near_forms_bh_never_wrote_are_not_review_gates(reason, await_type):
    assert classify_gate(HEAD + reason, await_type=await_type) == "other"


def test_a_batch_gate_names_the_bead_it_blocks():
    reason = f"bh:review {SHA} batch wave: bh-2, bh-1"
    assert classify_gate(HEAD + reason, await_type="human") == "review"
    assert classify_gate(f"Reason: {reason}", await_type="human") == "other"


def test_a_pr_review_gate_waits_on_its_pr():
    reason = f"bh:review {SHA} PR #5 https://example.test/pull/5"
    assert classify_gate(HEAD + reason, await_type="gh:pr") == "review"
