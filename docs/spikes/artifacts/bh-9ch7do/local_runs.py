#!/usr/bin/env python3
"""Spike bh-9ch7do: summarise the factory's own local gate runs of each attest key (read-only).

    local_runs.py <git-private validation dir> [--since 2026-12-15] [--json out.json]

Reads ``runs/*/manifest.json`` (the run manifests every local gate run writes) and prints, per
``just attest-<key>`` command and per phase, the completed green runs' count and wall time
(``finished_at - started_at``) p50 / p90 / max, plus peak memory (the manifest's
``memory.peak_bytes``).  Only ``lifecycle: completed`` runs with ``verdict: green`` count, so a
red or killed run never shortens or lengthens the numbers.  Opens nothing for writing but the
optional ``--json`` file.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path


def _ts(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value)


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("validation", type=Path)
    parser.add_argument("--since", default="2026-12-15")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    since = dt.datetime.fromisoformat(args.since).replace(tzinfo=dt.UTC)
    walls: dict[tuple[str, str], list[float]] = defaultdict(list)
    peaks: dict[tuple[str, str], list[int]] = defaultdict(list)
    for manifest in (args.validation / "runs").glob("*/manifest.json"):
        try:
            data = json.loads(manifest.read_text())
        except (OSError, ValueError):
            continue
        command = data.get("command") or ""
        if not command.startswith("just attest-"):
            continue
        if data.get("lifecycle") != "completed" or data.get("verdict") != "green":
            continue
        try:
            started, finished = _ts(data["started_at"]), _ts(data["finished_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if started < since:
            continue
        key = command.removeprefix("just attest-")
        phase = data.get("phase") or "?"
        for bucket in ((key, phase), (key, "*")):
            walls[bucket].append((finished - started).total_seconds())
            peak = (data.get("memory") or {}).get("peak_bytes")
            if isinstance(peak, int):
                peaks[bucket].append(peak)
    rows = []
    for (key, phase), values in sorted(walls.items()):
        mem = peaks.get((key, phase)) or []
        rows.append(
            {
                "key": key,
                "phase": phase,
                "n": len(values),
                "p50_s": round(statistics.median(values), 1),
                "p90_s": round(_pct(values, 0.9), 1),
                "max_s": round(max(values), 1),
                "peak_mb_p50": round(statistics.median(mem) / 2**20) if mem else None,
                "peak_mb_max": round(max(mem) / 2**20) if mem else None,
            }
        )
    for row in rows:
        print(
            f"{row['key']:24} {row['phase']:10} n={row['n']:4} p50={row['p50_s']:7}s "
            f"p90={row['p90_s']:7}s max={row['max_s']:7}s "
            f"peak_mb p50={row['peak_mb_p50']} max={row['peak_mb_max']}"
        )
    if args.json:
        args.json.write_text(json.dumps({"since": args.since, "rows": rows}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
