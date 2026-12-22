#!/usr/bin/env python3
"""Standing measures per molecule: integration-repair ratio and kickoff-to-landed cycle time.

A read-only report over bead rows (``bd``) and the molecule merge commits in git history; the
computation is ``beadhive.modules.work.domain.molecule_measures`` and the classification rule is
documented in ``docs/MOLECULE-MEASURES.md``. It is a script, not a ``bh`` subcommand, because a
new subcommand is a wire-catalog release; promoting it is that release's decision.

Usage::

    uv run python scripts/molecule_measures.py --repo . bh-7sfaiq bh-jur4jg
    uv run python scripts/molecule_measures.py --repo . --days 7 --json
    uv run python scripts/molecule_measures.py --repo . --as-of 2026-12-22T08:00:00Z bh-0c2k1i
"""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from beadhive import bd, jsonout
from beadhive.modules.work.domain import molecule_measures as mm


def _iso(value: datetime.datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def merge_times(repo: Path) -> dict[str, str]:
    """Molecule merge commit times from the repo's history, or empty when git cannot be read."""
    done = subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%cI%x09%s", "--grep=^chore(merge): molecule "],
        capture_output=True,
        text=True,
        check=False,
    )
    return mm.parse_merge_log(done.stdout) if done.returncode == 0 else {}


def epics(repo: Path, ids: Sequence[str], low: datetime.datetime, high: datetime.datetime) -> list:
    """The named epics, else every closed epic landed inside the window."""
    if ids:
        rows = [bd.show(i, repo) for i in ids]
        return [r[0] if isinstance(r, list) and r else r for r in rows if r]
    rows = bd.json(["list", "--type", "epic", "--status", "closed", "--all", "--limit", "0"], repo)
    return [
        r for r in rows or [] if (when := mm.parse_time(r.get("closed_at"))) and low <= when <= high
    ]


def build(args: argparse.Namespace) -> dict:
    repo = Path(args.repo).resolve()
    high = mm.parse_time(args.until) if args.until else datetime.datetime.now(datetime.UTC)
    low = mm.parse_time(args.since) if args.since else high - datetime.timedelta(days=args.days)
    replay = mm.parse_time(args.as_of) if args.as_of else None
    if high is None or low is None or (args.as_of and replay is None):
        raise SystemExit("a time option is not an ISO 8601 timestamp")
    merges = merge_times(repo)
    found = []
    for epic in epics(repo, args.molecules, low, high):
        kids = bd.children(str(epic.get("id")), repo, include_closed=True) or []
        found.append(
            mm.measure_molecule(epic, kids, merged_at=merges.get(str(epic.get("id"))), as_of=replay)
        )
    return jsonout.envelope(
        "molecule measures",
        mm.SCHEMA,
        {
            "window": {"since": _iso(low), "until": _iso(high)},
            "summary": mm.summarize(found),
            "molecules": found,
        },
    )


def render(payload: dict) -> str:
    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.0%}"

    lines = []
    for m in payload["molecules"]:
        cycle = m["kickoff_to_landed_s"]
        landed = "not landed" if cycle is None else f"{cycle // 60} min"
        lines.append(
            f"{m['id']}  repairs {m['repair_leaves']}/{m['leaves']} "
            f"({pct(m['repair_ratio'])})  kickoff-to-landed {landed}"
        )
    s = payload["summary"]
    lines.append(
        f"total: {s['molecules']} molecule(s), repairs {s['repair_leaves']}/{s['leaves']} "
        f"({pct(s['repair_ratio'])})"
    )
    lines += [f"  unclassified (counted as not a repair): {leaf}" for leaf in s["unclassified"]]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("molecules", nargs="*", help="epic ids to measure (default: the window)")
    parser.add_argument("--repo", default=".", help="the hive's repository (default: cwd)")
    parser.add_argument("--days", type=int, default=7, help="window: landed in the last N days")
    parser.add_argument("--since", default="", help="window start (ISO 8601); overrides --days")
    parser.add_argument("--until", default="", help="window end (ISO 8601; default now)")
    parser.add_argument("--as-of", default="", help="replay each molecule as of this instant")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    payload = build(args)
    print(json.dumps(payload, indent=2, default=str) if args.json else render(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
