#!/usr/bin/env python3
# ruff: noqa: E501, E701, E702
"""bh-37jb2y: rank commands by window cost = count x p50, and estimate native savings.

inputs : counts.json (count_invocations.py), timings.json (time_commands.py)
p50 source per command: 'M' = quiet-host measurement; 'T' = transcript tool_use->tool_result gap
(includes harness latency and the command's real work); 'F' = estimated from the measured verb floor.
Native estimate: a native shim recognising a read-only command and exec'ing `bd` costs
bd_direct + shim (default 0.02 s); a native command that still has to delegate keeps its p50.
usage: rank.py counts.json timings.json [--top 15]
"""

import json
import sys

counts = json.load(open(sys.argv[1]))
tim = json.load(open(sys.argv[2]))["results"]
top = int(sys.argv[sys.argv.index("--top") + 1]) if "--top" in sys.argv else 15
dur = counts["durations_from_transcripts"]
FLOOR = tim["bh work claim --help (verb floor)"]["p50"]
BD = tim["bd show (downstream tracker, direct)"]["p50"]
SHIM = 0.02
M = {  # command key -> timing row
    "bh --version": "bh --version",
    "bh bd show": "bh bd show",
    "bh bd comments": "bh bd comments",
    "bh bd list": "bh bd list",
    "bh work issue": "bh work issue",
    "bh work brief": "bh work brief",
    "bh work show": "bh work show",
    "bh work ready": "bh work ready",
    "bh work list": "bh work list",
    "bh config get": "bh config get",
    "bh plan show": "bh plan show",
    "bh worktree path": "bh worktree path",
    "bh hq authority": "bh hq authority status",
    "bh hive context": "bh hive context --hook-json",
}
# read-only ops a native shim could own in M3 (all unprivileged-read or bd read passthrough)
NATIVE = {
    "bh bd show",
    "bh bd comments",
    "bh bd list",
    "bh bd search",
    "bh work issue",
    "bh work brief",
    "bh work show",
    "bh work ready",
    "bh work list",
    "bh worktree path",
    "bh config get",
    "bh plan show",
    "bh --version",
    "bh hive list",
}
rows = []
for k, n in counts["bh"].items():
    if k in M:
        p50, src = tim[M[k]]["p50"], "M"
    elif k in dur and dur[k]["n"] >= 3:
        p50, src = dur[k]["p50"], "T"
    else:
        p50, src = FLOOR, "F"
    nat = (
        (
            BD + SHIM
            if k.startswith(
                ("bh bd", "bh work issue", "bh work brief", "bh work ready", "bh work list")
            )
            else 0.05 + SHIM
        )
        if k in NATIVE and k != "bh --version"
        else (0.01 if k == "bh --version" else p50)
    )
    rows.append((k, n, p50, src, n * p50, n * (p50 - nat) if k in NATIVE else 0.0))
rows.sort(key=lambda r: -r[4])
tot = sum(r[4] for r in rows)
sav = sum(r[5] for r in rows)
print("| # | command | count | p50 s | src | window cost (n x p50) | share | native saving |")
print("|--:|---|--:|--:|:-:|--:|--:|--:|")
for i, (k, n, p, s, c, sv) in enumerate(rows[:top], 1):
    print(
        f"| {i} | `{k}` | {n} | {p:.2f} | {s} | {c / 60:.1f} min | {c / tot:.1%} | {sv / 60:.1f} min |"
        if sv
        else f"| {i} | `{k}` | {n} | {p:.2f} | {s} | {c / 60:.1f} min | {c / tot:.1%} | - |"
    )
print(
    f"\nall {len(rows)} keys: {sum(r[1] for r in rows)} invocations, {tot / 3600:.2f} h total; "
    f"recommended native set saves {sav / 3600:.2f} h ({sav / tot:.1%}); startup floor {FLOOR:.2f}s x {sum(r[1] for r in rows)} = {FLOOR * sum(r[1] for r in rows) / 3600:.2f} h"
)
nat_n = sum(r[1] for r in rows if r[0] in NATIVE)
print(f"native set invocations: {nat_n} ({nat_n / sum(r[1] for r in rows):.1%})")

# second ranking: the part of the cost a front end can remove (interpreter + import floor, capped at p50)
print("\n### Startup-attributable ranking (n x min(p50, startup floor))\n")
print("| # | command | count | attributable | native-eligible (read-only) |")
print("|--:|---|--:|--:|:-:|")
att = sorted(rows, key=lambda r: -(r[1] * min(r[2], FLOOR)))
for i, r in enumerate(att[:12], 1):
    print(
        f"| {i} | `{r[0]}` | {r[1]} | {r[1] * min(r[2], FLOOR) / 60:.1f} min | {'yes' if r[0] in NATIVE else 'no'} |"
    )
