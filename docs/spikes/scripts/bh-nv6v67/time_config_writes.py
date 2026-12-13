#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-nv6v67: host-level `config set` / `config unset` timing, native vs BH_NATIVE=0.

The write commands change the planted host config, so every call (probe, warm-up and each timed
rep) starts from the template's original config bytes: the file is restored OUTSIDE the timed
span, so writes never accumulate and every rep does the same work.  Builds one `config-host`
world (tests/oracle/templates/config-host) under the scratch root; the real ~/.beadhive and host
config are never read or written.  Same scheme as time_commands.py: 1 warm-up + N timed (default
11), the payload-unreachable probe says whether the shim answered natively (the probe's exit code,
stdout and resulting config bytes all equal the BH_NATIVE=0 reference's).

Needs BH_HERMETIC_FENCE=1 exported by the invoker for the one-time world build (the harness
refuses to build outside a fence); this script does not set it.  Run each timing under the light
lock + load gate.

usage: time_config_writes.py --bh SHIM --scratch DIR --checkout DIR --out F.json [--native 0|1] [--reps 11]
"""

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

_REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..")
sys.path[:0] = [
    os.path.join(_REPO, "tests"),
    os.path.join(_REPO, "tests", "harness"),
    os.path.join(_REPO, "scripts"),
]
import oracle_corpus as oc  # noqa: E402

CMDS = {
    "bh config set (int)": ["config", "set", "work.max_commits", "9"],
    "bh config set (string)": ["config", "set", "work.review_gate", "agent"],
    "bh config set --scope host": ["config", "set", "--scope", "host", "work.max_commits", "7"],
    "bh config unset": ["config", "unset", "work.validate_cmd"],
    "bh config unset --scope host": ["config", "unset", "--scope", "host", "work.review_gate"],
}


def pct(ts, q):
    return ts[min(len(ts) - 1, int(round(q * (len(ts) - 1))))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bh", required=True)
    ap.add_argument("--scratch", required=True)
    ap.add_argument("--checkout", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--native", default="1")
    ap.add_argument("--reps", type=int, default=11)
    a = ap.parse_args()
    a.checkout = str(Path(a.checkout).resolve())
    templates = Path(a.checkout) / "tests" / "oracle" / "templates"
    world = Path(a.scratch) / f"cfg-host-{a.native}"
    if world.exists():
        shutil.rmtree(world)
    oc.build_template(templates, "config-host", world)
    cfg = world / "config.yaml"
    original = cfg.read_bytes()
    base = oc.world_env(world)

    def env(native, checkout):
        e = {**base, "BH_SHIM_DEV_CHECKOUT": checkout}
        if native == "0":
            e["BH_NATIVE"] = "0"
        return e

    def run(argv, e):
        cfg.write_bytes(original)  # reset before, outside the timed span
        t = time.perf_counter()
        p = subprocess.run(
            [a.bh, *argv], cwd=world, env=e, capture_output=True, stdin=subprocess.DEVNULL
        )
        dt = time.perf_counter() - t
        return dt, p, cfg.read_bytes()

    out = {
        "load_before": os.getloadavg(),
        "native": a.native,
        "world": "config-host",
        "reps": a.reps,
        "results": {},
    }
    for name, argv in CMDS.items():
        _, ref, ref_cfg = run(argv, env("0", a.checkout))
        _, pr, pr_cfg = run(argv, env(a.native, "/nonexistent-payload"))
        answered = (
            ref.returncode == 0
            and pr.returncode == 0
            and pr.stdout == ref.stdout
            and pr_cfg == ref_cfg
            and ref_cfg != original
        )
        run(argv, env(a.native, a.checkout))  # warm-up
        ts = sorted(run(argv, env(a.native, a.checkout))[0] for _ in range(a.reps))
        out["results"][name] = {
            "rc_ref": ref.returncode,
            "rc_probe": pr.returncode,
            "native_answered": answered,
            "n": a.reps,
            "p50": statistics.median(ts),
            "p90": pct(ts, 0.9),
            "p95": pct(ts, 0.95),
            "min": ts[0],
            "max": ts[-1],
            "samples": ts,
        }
        print(
            f"{name:30s} native={answered!s:5} p50={statistics.median(ts) * 1000:8.0f}ms p90={pct(ts, 0.9) * 1000:8.0f}ms",
            flush=True,
        )
    out["load_after"] = os.getloadavg()
    json.dump(out, open(a.out, "w"), indent=1)


main()
