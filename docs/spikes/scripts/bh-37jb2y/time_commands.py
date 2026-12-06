#!/usr/bin/env python3
# ruff: noqa: E501, E701, E702
"""bh-37jb2y: wall-time p50/p95 for the most-called read-only bh commands, plus floors.

Run on a quiet host (the script records load average before/after).  Mutating
commands (claim/assign/approve/submit/...) are NOT executed; their cost is taken from
transcript tool_use->tool_result gaps (count_invocations.py) and the --help floor here.

usage: time_commands.py [--reps 11] [--bead bh-37jb2y] [--cwd DIR] [--out timings.json]
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import time


def run(cmd, cwd, reps):
    subprocess.run(cmd, cwd=cwd, capture_output=True)  # warm-up (page cache, bd/dolt)
    ts = []
    for _ in range(reps):
        t = time.perf_counter()
        subprocess.run(cmd, cwd=cwd, capture_output=True)
        ts.append(time.perf_counter() - t)
    ts.sort()
    return dict(
        n=reps,
        p50=statistics.median(ts),
        p95=ts[min(len(ts) - 1, int(round(0.95 * (len(ts) - 1))))],
        min=ts[0],
        max=ts[-1],
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=11)
    ap.add_argument("--bead", default="bh-37jb2y")
    ap.add_argument("--cwd", default=os.getcwd())
    ap.add_argument("--out", default="timings.json")
    a = ap.parse_args()
    b = a.bead
    cmds = {
        "python -c pass (interpreter floor)": [sys.executable, "-c", "pass"],
        "bd show (downstream tracker, direct)": ["bd", "show", b],
        "bh --version": ["bh", "--version"],
        "bh --help": ["bh", "--help"],
        "bh work claim --help (verb floor)": ["bh", "work", "claim", "--help"],
        "bh config get": ["bh", "config", "get", "work.identity.name"],
        "bh hive context --hook-json": ["bh", "hive", "context", "--hook-json"],
        "bh worktree path": ["bh", "worktree", "path", "--bead", b],
        "bh bd show": ["bh", "bd", "show", b],
        "bh bd comments": ["bh", "bd", "comments", b],
        "bh bd list": ["bh", "bd", "list", "--limit", "5"],
        "bh work issue": ["bh", "work", "issue", b],
        "bh work brief": ["bh", "work", "brief", b],
        "bh work show": ["bh", "work", "show", b],
        "bh work ready": ["bh", "work", "ready"],
        "bh work list": ["bh", "work", "list", "--status", "open"],
        "bh plan show": ["bh", "plan", "show", "bh-axeruy"],
        "bh hq authority status": ["bh", "hq", "authority", "status"],
    }
    la0 = os.getloadavg()
    out = {"load_before": la0, "cwd": a.cwd, "reps": a.reps, "results": {}}
    for name, c in cmds.items():
        out["results"][name] = run(c, a.cwd, a.reps)
        r = out["results"][name]
        print(f"{name:42s} p50={r['p50'] * 1000:8.0f}ms p95={r['p95'] * 1000:8.0f}ms", flush=True)
    out["load_after"] = os.getloadavg()
    json.dump(out, open(a.out, "w"), indent=1)


main()
