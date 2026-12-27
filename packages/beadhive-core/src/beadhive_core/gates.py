"""Which kind a gate is: the one classifier every verb shares (bh-ngsnbe).

A gate's kind decides who may close it, so the kinds are tested in one order and the holds come
first: a gate that carries a ``security:`` marker is never a review gate, whatever else its text
says. A review gate, a PR landing gate and a publication gate are bh's own, so their *whole*
reason must be the one bh writes; a gate that merely mentions one of them is ``other``.

Pure and dependency-free: it reads the text of one gate, nothing else.
"""

from __future__ import annotations

import re
from typing import Literal

__all__ = ["GateKind", "classify_gate", "reads_like_review", "review_gate_sha"]

GateKind = Literal[
    "security",
    "release-hold",
    "intake-hold",
    "pr-merge",
    "publish",
    "review",
    "kickoff",
    "other",
]

#: The hold kinds and the marker each one's reason carries, in the order they are tested.
_HOLDS: tuple[tuple[GateKind, str], ...] = (
    ("security", "security:"),
    ("release-hold", "release-hold:"),
    ("intake-hold", "intake-hold:"),
)

#: What precedes the reason in a description: the header line bd writes, when there is one.
_HEAD = r"\A(?:[^\n]*\n\n)?Reason: "
_PR = r"PR(?: #\d+)?(?: https?://\S+)?"
_ID = r"[\w.-]+"

#: The reasons ``work submit`` has written: ``[bh:]review <sha>``, then nothing, a batch's group
#: and members, or the pull request the gate waits on.
_REVIEW = re.compile(
    _HEAD
    + r"(?:bh:)?review (?P<sha>[0-9a-f]{7,40})"
    + rf"(?: batch (?:[^\n]+?: {_ID}(?:, {_ID})*|[^\s:]+)| {_PR})?\s*\Z"
)
#: A review reason anywhere in a description: what the refusals use to say why a gate that only
#: reads like one does not count. Never a selector.
_LOOKALIKE = re.compile(r"reason:.*\breview [0-9a-f]{7,40}\b", re.IGNORECASE | re.DOTALL)
_PR_MERGE = re.compile(_HEAD + rf"pr-merge {_PR}\s*\Z")
_PUBLISH = re.compile(_HEAD + r"bh:publish \S+ — human publication gate \(external upstream\)\s*\Z")
#: The gate types a review gate has had (``work.review_gate``). No type given reads as ``human``.
_REVIEW_TYPES = frozenset({"", "human", "timer", "gh:run", "gh:pr"})


def review_gate_sha(description: str) -> str:
    """The revision a review reason names, or ``""`` when the description is not exactly one.
    The text alone: :func:`classify_gate` also tests the holds and the gate's type."""
    found = _REVIEW.match(description)
    return found["sha"] if found else ""


def reads_like_review(description: str) -> bool:
    """True when the reason says ``review <sha>`` somewhere: worth explaining, never a review."""
    return bool(_LOOKALIKE.search(description))


def classify_gate(description: str, *, reason: str = "", await_type: str = "") -> GateKind:
    """The kind of the gate with this ``description``, ``reason`` field and ``await_type``."""
    text, field = description.lower(), reason.lower()
    for kind, marker in _HOLDS:
        if marker in field or f"reason: {marker}" in text:
            return kind
    if await_type == "gh:pr" and _PR_MERGE.match(description):
        return "pr-merge"
    if _PUBLISH.match(description):
        return "publish"
    if await_type in _REVIEW_TYPES and review_gate_sha(description):
        return "review"
    return "kickoff" if "kickoff" in text else "other"
