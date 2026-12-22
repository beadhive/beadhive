"""Standing measures per molecule: integration-repair ratio and kickoff-to-landed cycle time.

The 2026-12-21 retrospective counted by hand how many of a molecule's leaves were integration
repairs (a reconcile after main moved, a fix for a failure seen only at finish) instead of planned
work, and how long each molecule took from kickoff to landed. This module is that count as a
repeatable, pure computation over bead rows (``bd list --parent`` / ``bd show`` JSON) plus, when
available, the integration branch's molecule merge commits. The report is
``scripts/molecule_measures.py`` (not a ``bh`` subcommand; see ``docs/MOLECULE-MEASURES.md``).

The classification rule is documented in ``docs/MOLECULE-MEASURES.md``; the short form:

* a *leaf* is a child of the molecule's epic that is not an ``event`` (kickoff and review state
  markers), ``epic`` or ``molecule``;
* the *kickoff* is the epic's ``started_at`` (else the ``kickoff -> approved`` event, else the
  epic's ``created_at``);
* a leaf created before the kickoff is ``planned``;
* a leaf created at or after the kickoff is filed *during execution*: it is a ``reconcile`` when its
  title names reconciling or absorbing main, a ``failure_fix`` when it is a ``bug`` or a ``fix``
  title, and otherwise ``unclassified`` (counted as not a repair, and listed).

Nothing here reads the clock, the filesystem or ``bd``: every time is an input, so a fixture of
rows reproduces the numbers exactly.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = [
    "KINDS",
    "REPAIR_KINDS",
    "SCHEMA",
    "classify_leaf",
    "kickoff_time",
    "measure_molecule",
    "parse_merge_log",
    "parse_time",
    "summarize",
]

#: The ``--json`` payload's own version: bumped only when a key is renamed or removed.
SCHEMA = 1

KINDS = ("planned", "reconcile", "failure_fix", "unclassified")
REPAIR_KINDS = frozenset({"reconcile", "failure_fix"})

#: Issue types that are never leaves: state markers and containers.
_NOT_LEAF_TYPES = frozenset({"event", "epic", "molecule"})

_RECONCILE = re.compile(r"\b(reconcile|absorb)\b|\brefresh\b.*\bmain\b|\bmerge\s+main\b", re.I)
_FIX_TITLE = re.compile(r"^\s*fix(\([^)]*\))?!?:", re.I)
_KICKOFF_APPROVED = re.compile(r"kickoff\s*(→|->)\s*approved", re.I)
_KICKOFF_PENDING = re.compile(r"kickoff\s*(→|->)\s*pending", re.I)
_CHANGES_REQUESTED = re.compile(r"review\s*(→|->)\s*changes-requested", re.I)
_MERGE_SUBJECT = re.compile(r"^chore\(merge\):\s*molecule\s+(\S+)\s*$")


def parse_time(value: object) -> datetime.datetime | None:
    """An ISO 8601 timestamp (``Z`` or offset) as an aware UTC datetime, or ``None``."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.UTC)
    return parsed.astimezone(datetime.UTC)


def _iso(value: datetime.datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def _seconds(start: datetime.datetime | None, end: datetime.datetime | None) -> int | None:
    if start is None or end is None:
        return None
    return max(0, int((end - start).total_seconds()))


def parse_merge_log(text: str) -> dict[str, str]:
    """``{epic id: merge time}`` from ``git log --format=%cI%x09%s`` lines.

    Only ``chore(merge): molecule <id>`` subjects count, the commit ``bh work finish`` makes when
    it lands a container. ``git log`` lists newest first and the first line seen for an id is
    kept, so a re-landed container reports its latest merge."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        when, _, subject = line.partition("\t")
        found = _MERGE_SUBJECT.match(subject.strip())
        if found and found.group(1) not in out and parse_time(when):
            out[found.group(1)] = when.strip()
    return out


def kickoff_time(
    epic: Mapping[str, Any], children: Iterable[Mapping[str, Any]]
) -> datetime.datetime | None:
    """When the molecule started: the epic's ``started_at``, else its approval event, else its
    ``created_at``."""
    started = parse_time(epic.get("started_at"))
    if started:
        return started
    for child in children:
        if child.get("issue_type") == "event" and _KICKOFF_APPROVED.search(str(child.get("title"))):
            return parse_time(child.get("created_at"))
    return parse_time(epic.get("created_at"))


def classify_leaf(leaf: Mapping[str, Any], kickoff: datetime.datetime | None) -> tuple[str, str]:
    """``(kind, reason)`` for one leaf under the documented rule (see the module docstring)."""
    title = str(leaf.get("title") or "")
    created = parse_time(leaf.get("created_at"))
    if kickoff is None or created is None or created < kickoff:
        return "planned", "filed before the kickoff"
    if _RECONCILE.search(title):
        return "reconcile", "filed during execution; the title reconciles or absorbs main"
    if leaf.get("issue_type") == "bug" or _FIX_TITLE.match(title):
        return "failure_fix", "filed during execution; a bug or fix title"
    return "unclassified", "filed during execution; no repair rule matches"


def measure_molecule(
    epic: Mapping[str, Any],
    children: Sequence[Mapping[str, Any]],
    *,
    merged_at: str | None = None,
    as_of: datetime.datetime | None = None,
) -> dict[str, Any]:
    """The measures of one molecule.

    ``as_of`` replays the molecule as it stood at that instant: a leaf created after it is left
    out and a close after it counts as not landed. ``merged_at`` is the molecule merge commit's
    time, reported beside the bead's own close (it is the landed time only when the epic carries
    no ``closed_at``)."""

    def seen(row: Mapping[str, Any]) -> bool:
        created = parse_time(row.get("created_at"))
        return as_of is None or created is None or created <= as_of

    visible = [row for row in children if seen(row)]
    kickoff = kickoff_time(epic, visible)
    closed = parse_time(epic.get("closed_at")) or parse_time(merged_at)
    if as_of is not None and closed is not None and closed > as_of:
        closed = None

    leaves = []
    for row in visible:
        if row.get("issue_type") in _NOT_LEAF_TYPES:
            continue
        kind, reason = classify_leaf(row, kickoff)
        leaves.append(
            {
                "id": row.get("id"),
                "title": row.get("title"),
                "kind": kind,
                "reason": reason,
                "created_at": row.get("created_at"),
                "closed_at": row.get("closed_at"),
            }
        )
    counts = {kind: sum(1 for leaf in leaves if leaf["kind"] == kind) for kind in KINDS}
    repairs = sum(counts[kind] for kind in REPAIR_KINDS)

    pending = next(
        (
            parse_time(row.get("created_at"))
            for row in visible
            if row.get("issue_type") == "event" and _KICKOFF_PENDING.search(str(row.get("title")))
        ),
        None,
    ) or parse_time(epic.get("created_at"))
    planned_end = max(
        (
            when
            for leaf in leaves
            if leaf["kind"] == "planned"
            and (when := parse_time(leaf["closed_at"]))
            and (as_of is None or when <= as_of)
        ),
        default=None,
    )
    if planned_end is not None and closed is not None:
        planned_end = min(planned_end, closed)
    cycle = _seconds(kickoff, closed)
    return {
        "id": epic.get("id"),
        "title": epic.get("title"),
        "kickoff_at": _iso(kickoff),
        "landed_at": _iso(closed),
        "merged_at": merged_at,
        "leaves": len(leaves),
        "repair_leaves": repairs,
        "repair_ratio": round(repairs / len(leaves), 4) if leaves else None,
        "counts": counts,
        "kickoff_to_landed_s": cycle,
        "phases_s": {
            "planned_work": _seconds(kickoff, planned_end) if planned_end else None,
            "integration_tail": _seconds(planned_end, closed) if planned_end and closed else None,
            "approval_hold": _seconds(pending, kickoff),
        },
        "changes_requested": sum(
            1
            for row in visible
            if row.get("issue_type") == "event" and _CHANGES_REQUESTED.search(str(row.get("title")))
        ),
        "leaf_list": leaves,
        "unclassified": [leaf["id"] for leaf in leaves if leaf["kind"] == "unclassified"],
    }


def summarize(measures: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Window totals over per-molecule measures."""
    leaves = sum(int(m["leaves"]) for m in measures)
    repairs = sum(int(m["repair_leaves"]) for m in measures)
    cycles = sorted(
        int(m["kickoff_to_landed_s"]) for m in measures if m["kickoff_to_landed_s"] is not None
    )
    middle = len(cycles) // 2
    median = None
    if cycles:
        median = cycles[middle] if len(cycles) % 2 else (cycles[middle - 1] + cycles[middle]) // 2
    return {
        "molecules": len(measures),
        "landed": len(cycles),
        "leaves": leaves,
        "repair_leaves": repairs,
        "repair_ratio": round(repairs / leaves, 4) if leaves else None,
        "kickoff_to_landed_median_s": median,
        "unclassified": [leaf for m in measures for leaf in m["unclassified"]],
    }
