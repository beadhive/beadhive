"""Spike bh-qiehr2 prototype: who resolved each review gate, and which resolutions share a handle.

Not product code. Standard library only; reads the hive through `bh bd` (read verbs only).

    uv run python docs/spikes/artifacts/bh-qiehr2/self_review_inventory.py \
        [--after 2026-12-21T08:00:00Z] [--before 2026-12-22T08:00:00Z]
    uv run python docs/spikes/artifacts/bh-qiehr2/self_review_inventory.py selftest

The default window is 2026-12-21 in Pacific time (UTC-8). For every review gate (`Reason:
bh:review <sha>`) closed in the window by an approval or a bounce, it prints the bead, the
submitter (the gate's `created_by`), the bead's assignee, the seat that resolved the gate, and
any `rev/` seat the resolution text names (a dispatcher relaying a reviewer sub-agent's verdict).

Columns `today` and `named` apply the rule `bh work approve` enforces today
(`packages/beadhive-core/src/beadhive_core/review.py`, `person_of` and `_guard_self_review`): the
part after the first `/` of the resolving seat equals that of the assignee. `today` compares the
resolving seat (what the guard sees); `named` compares the reviewer the text names, when the
resolver is a relay. A bounce is never guarded today; its rows are listed for completeness.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

GATE_HEAD = re.compile(r"^Ad-hoc gate blocking (?P<bead>\S+)")
REVIEW_REASON = re.compile(r"Reason: (?:bh:)?review (?P<sha>[0-9a-f]{7,40})\b")
RESOLUTION = re.compile(r"^(?P<verb>approved by|changes requested by) (?P<actor>[^\s:]+)")
NAMED_REVIEWER = re.compile(r"\brev/[A-Za-z0-9._-]*[A-Za-z0-9]")


def person_of(name: str) -> str:
    """Today's rule, verbatim from beadhive_core.review.person_of."""
    return name.split("/", 1)[1] if "/" in name else name


@dataclass(frozen=True)
class Row:
    gate: str
    bead: str
    sha: str
    closed_at: str
    verb: str  # "approve" or "bounce"
    submitter: str
    assignee: str
    resolver: str
    named: tuple[str, ...]

    @property
    def today(self) -> bool:
        """The approve guard's comparison: resolver handle == assignee handle."""
        return bool(self.assignee) and person_of(self.resolver) == person_of(self.assignee)

    @property
    def named_collision(self) -> bool:
        """A relayed verdict whose named reviewer shares the assignee's handle."""
        return any(self.assignee and person_of(n) == person_of(self.assignee) for n in self.named)

    @property
    def relayed(self) -> bool:
        return not self.resolver.startswith("rev/")


def rows_from(gates: Sequence[dict], assignees: dict[str, str]) -> list[Row]:
    rows: list[Row] = []
    for gate in gates:
        description = str(gate.get("description") or "")
        head = GATE_HEAD.match(description)
        review = REVIEW_REASON.search(description)
        reason = str(gate.get("close_reason") or "")
        resolution = RESOLUTION.match(reason)
        if not (head and review and resolution):
            continue
        actor = resolution["actor"]
        named = tuple(sorted({n for n in NAMED_REVIEWER.findall(reason) if n != actor}))
        rows.append(
            Row(
                gate=str(gate["id"]),
                bead=head["bead"],
                sha=review["sha"],
                closed_at=str(gate.get("closed_at") or ""),
                verb="approve" if resolution["verb"] == "approved by" else "bounce",
                submitter=str(gate.get("created_by") or ""),
                assignee=assignees.get(head["bead"], ""),
                resolver=actor,
                named=named,
            )
        )
    return sorted(rows, key=lambda r: r.closed_at)


def _bd_json(args: Sequence[str]) -> list[dict]:
    out = subprocess.run(
        ["bh", "bd", *args, "--json"], check=True, capture_output=True, text=True
    ).stdout
    return json.loads(out or "[]")


def fetch(after: str, before: str) -> tuple[list[dict], dict[str, str]]:
    gates = _bd_json(
        [
            "list",
            "--all",
            "--type",
            "gate",
            "--include-gates",
            "--closed-after",
            after,
            "--closed-before",
            before,
            "--limit",
            "0",
        ]
    )
    beads = sorted(
        {m["bead"] for g in gates if (m := GATE_HEAD.match(str(g.get("description") or "")))}
    )
    assignees: dict[str, str] = {}
    for i in range(0, len(beads), 40):
        for issue in _bd_json(["show", *beads[i : i + 40]]):
            assignees[str(issue["id"])] = str(issue.get("assignee") or "")
    return gates, assignees


def report(rows: Sequence[Row], after: str, before: str) -> None:
    print(f"# window: closed_at in [{after}, {before})")
    print(
        "gate | bead | sha | closed_at | verb | submitter | assignee | resolver | named rev/ |"
        " today | named"
    )
    for r in rows:
        print(
            f"{r.gate} | {r.bead} | {r.sha} | {r.closed_at} | {r.verb} | {r.submitter} | "
            f"{r.assignee or '-'} | {r.resolver} | {','.join(r.named) or '-'} | "
            f"{'COLLIDE' if r.today else '-'} | {'COLLIDE' if r.named_collision else '-'}"
        )
    approvals = [r for r in rows if r.verb == "approve"]
    verbs = Counter(r.verb for r in rows)
    print(
        f"\n# review-gate resolutions: {len(rows)} "
        f"({verbs['approve']} approve, {verbs['bounce']} bounce)"
    )
    print(f"# approvals by a rev/ seat: {sum(not r.relayed for r in approvals)}")
    seats = Counter(r.resolver.split("/", 1)[0] for r in approvals if r.relayed)
    print(f"# approvals relayed by another seat: {sum(r.relayed for r in approvals)} {dict(seats)}")
    collide = [r for r in approvals if r.today]
    print(f"# approvals the guard sees as self-review (today's rule): {len(collide)}")
    for r in collide:
        print(f"#   {r.bead}: {r.resolver} approved {r.assignee}'s bead")
    named = [r for r in rows if r.named_collision]
    print(f"# resolutions whose named reviewer shares the assignee's handle: {len(named)}")
    exact = [r for r in approvals if r.resolver == r.assignee]
    print(f"# approvals by the assignee's exact seat: {len(exact)}")


def selftest() -> int:
    gates = [
        {
            "id": "g1",
            "description": "Ad-hoc gate blocking b-1\n\nReason: bh:review abcdef1",
            "closed_at": "2026-12-21T10:00:00Z",
            "created_by": "dev/adr",
            "close_reason": "approved by rev/adr",
        },
        {
            "id": "g2",
            "description": "Ad-hoc gate blocking b-2\n\nReason: bh:review abcdef2",
            "closed_at": "2026-12-21T11:00:00Z",
            "created_by": "dev/x",
            "close_reason": "changes requested by disp/e: Review 1 (rev/x) of abcdef2: no",
        },
        {
            "id": "g3",
            "description": "Ad-hoc gate blocking b-3\n\nReason: kickoff e",
            "closed_at": "2026-12-21T12:00:00Z",
            "created_by": "op",
            "close_reason": "",
        },
        {
            "id": "g4",
            "description": "Ad-hoc gate blocking b-4\n\nReason: bh:review abcdef4",
            "closed_at": "2026-12-21T13:00:00Z",
            "created_by": "dev/qx1",
            "close_reason": "approved by rev/qx",
        },
    ]
    assignees = {"b-1": "dev/adr", "b-2": "dev/x", "b-4": "dev/qx1"}
    rows = rows_from(gates, assignees)
    checks = [
        ("kickoff gates are skipped", [r.gate for r in rows] == ["g1", "g2", "g4"]),
        ("rev/adr approving dev/adr collides today", rows[0].today and rows[0].verb == "approve"),
        ("a relayed bounce names its reviewer", rows[1].relayed and rows[1].named == ("rev/x",)),
        ("the named reviewer collision is seen", rows[1].named_collision and not rows[1].today),
        ("rev/qx and dev/qx1 do not collide", not rows[2].today),
    ]
    failed = 0
    for name, ok in checks:
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    print(f"{len(checks) - failed} of {len(checks)} cases pass")
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cmd", nargs="?", default="report", choices=["report", "selftest"])
    parser.add_argument("--after", default="2026-12-21T08:00:00Z")
    parser.add_argument("--before", default="2026-12-22T08:00:00Z")
    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        return selftest()
    gates, assignees = fetch(args.after, args.before)
    # bd's date filters are coarse; the window is applied exactly here (RFC 3339 UTC strings
    # of one format compare in time order).
    rows = [r for r in rows_from(gates, assignees) if args.after <= r.closed_at < args.before]
    report(rows, args.after, args.before)
    return 0


if __name__ == "__main__":
    sys.exit(main())
