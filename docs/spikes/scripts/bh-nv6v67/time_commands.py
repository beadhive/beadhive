#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-nv6v67: per-command p50/p90 for the M3 command shapes, native vs BH_NATIVE=0, plus a
payload-unreachable probe that says whether the shim answered natively or delegated.

Runs a shim built from the tree (debug) in a planted world (build_worlds.py).  Never touches the
real ~/.beadhive: the whole environment is the oracle's from-scratch world_env plus the named
extras.  Same repetition scheme as bh-37jb2y (1 warm-up + N timed, default 11).  Run each timing
under the light lock + load gate (see the spike doc).

usage: time_commands.py --bh SHIM --world WORLD --checkout DIR --out F.json
         [--native 0|1] [--env K=V ...] [--reps 11] [--only NAME ...] [--probe-only]
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import time

_REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..")
sys.path[:0] = [
    os.path.join(_REPO, "tests"),
    os.path.join(_REPO, "tests", "harness"),
    os.path.join(_REPO, "scripts"),
]
import oracle_corpus as oc  # noqa: E402

B = "fx-aaa"
CMDS = {
    "bh --version": ["--version"],
    "bh config get": ["config", "get", "passthrough.bd_enabled"],
    "bh hive context --hook-json": ["hive", "context", "--hook-json"],
    "bh hive context (text)": ["hive", "context"],
    "bh worktree path": ["worktree", "path", "--bead", B],
    "bh bd show": ["bd", "show", B],
    "bh bd show --json": ["bd", "show", B, "--json"],
    "bh bd comments": ["bd", "comments", B],
    "bh bd comments --json": ["bd", "comments", B, "--json"],
    "bh bd list --limit 5": ["bd", "list", "--limit", "5"],
    "bh bd list --json": ["bd", "list", "--json"],
    "bh bd search": ["bd", "search", "Fixture"],
    "bh bd search --json": ["bd", "search", "Fixture", "--json"],
    "bh work issue": ["work", "issue", B],
    "bh work issue --json": ["work", "issue", B, "--json"],
    "bh work brief": ["work", "brief", B],
    "bh work ready": ["work", "ready"],
    "bh work ready --json": ["work", "ready", "--json"],
    "bh work list --status open": ["work", "list", "--status", "open"],
    "bh work list --json": ["work", "list", "--json"],
    "bh work show (stays Python)": ["work", "show", B],
}


def pct(ts, q):
    return ts[min(len(ts) - 1, int(round(q * (len(ts) - 1))))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bh", required=True)
    ap.add_argument("--world", required=True)
    ap.add_argument("--checkout", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--native", default="1")
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--reps", type=int, default=11)
    ap.add_argument("--only", action="append")
    ap.add_argument("--probe-only", action="store_true")
    ap.add_argument(
        "--fd", action="store_true", help="run each command with a non-CLOEXEC fd 7 open"
    )
    a = ap.parse_args()
    from pathlib import Path

    world = Path(a.world)
    spec = oc.load_spec(Path(a.checkout) / "tests/oracle/templates", "hive-fx")
    cwd = oc.hive_main(world, spec)
    base = oc.world_env(world)
    extra = dict(e.split("=", 1) for e in a.env)

    def env(native, checkout):
        e = {**base, "BH_SHIM_DEV_CHECKOUT": checkout, **extra}
        if native == "0":
            e["BH_NATIVE"] = "0"
        return e

    def run(argv, e):
        cmd = [a.bh, *argv]
        if a.fd:
            cmd = ["bash", "-c", 'exec 7>/dev/null; exec "$@"', "x", *cmd]
        t = time.perf_counter()
        p = subprocess.run(cmd, cwd=cwd, env=e, capture_output=True, stdin=subprocess.DEVNULL)
        return time.perf_counter() - t, p

    la0 = os.getloadavg()
    out = {
        "load_before": la0,
        "native": a.native,
        "env_names": sorted(extra),
        "world": os.path.basename(a.world),
        "reps": a.reps,
        "fd7_open": a.fd,
        "results": {},
    }
    for name, argv in CMDS.items():
        if a.only and name not in a.only:
            continue
        # reference: Python answers (BH_NATIVE=0, real checkout)
        _, ref = run(argv, env("0", a.checkout))
        # probe: payload unreachable; native answers iff the result equals the reference
        _, pr = run(argv, env(a.native, "/nonexistent-payload"))
        answered = bool(ref.stdout) and pr.returncode == ref.returncode and pr.stdout == ref.stdout
        row = {"rc_ref": ref.returncode, "rc_probe": pr.returncode, "native_answered": answered}
        if not a.probe_only:
            run(argv, env(a.native, a.checkout))  # warm-up
            ts = sorted(run(argv, env(a.native, a.checkout))[0] for _ in range(a.reps))
            row.update(
                n=a.reps,
                p50=statistics.median(ts),
                p90=pct(ts, 0.9),
                p95=pct(ts, 0.95),
                min=ts[0],
                max=ts[-1],
                samples=ts,
            )
            print(
                f"{name:34s} native={answered!s:5} p50={row['p50'] * 1000:8.0f}ms p90={row['p90'] * 1000:8.0f}ms",
                flush=True,
            )
        else:
            print(
                f"{name:34s} native={answered!s:5} rc={pr.returncode}/{ref.returncode}", flush=True
            )
        out["results"][name] = row
    out["load_after"] = os.getloadavg()
    json.dump(out, open(a.out, "w"), indent=1)


main()
