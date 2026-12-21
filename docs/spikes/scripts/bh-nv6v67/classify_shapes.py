#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-nv6v67: classify every M3-family call shape from counts.json as natively answered or delegated.

For each distinct shape (command words + flag names; positionals and flag values were already
reduced to P by count_shapes.py) in an owned family, rebuild a runnable argv with PLANTED values
(bead fx-aaa, search text Fixture, status open, limit 5) and run the shim with the payload made
unreachable (BH_SHIM_DEV_CHECKOUT=/nonexistent-payload).  The shim answered natively iff it did not
fail the way a delegation to a missing payload fails (exit 70-73 / the payload's refusal text);
this matches the byte-equality probe used by time_commands.py (checked on the read shapes).
A shape whose argv cannot be rebuilt faithfully (a flag whose value kind is unknown) is run
with a planted value and counted as given: a parse failure delegates, so that undercounts native.

Runs in two scenarios: `hqless` (plain world, no extra env) and `factory` (HQ dir + hq section +
BH_DEV).  Shapes whose key is outside the owned set are not run: the ownership table says
delegate.

usage: classify_shapes.py --bh SHIM --counts counts.json --plain WORLD --factory WORLD --checkout DIR --out F.json
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

_REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..")
sys.path[:0] = [
    os.path.join(_REPO, "tests"),
    os.path.join(_REPO, "tests", "harness"),
    os.path.join(_REPO, "scripts"),
]
import oracle_corpus as oc  # noqa: E402

OWNED_PREFIXES = (
    "bh config get",
    "bh config set",
    "bh config unset",
    "bh hive context",
    "bh work issue",
    "bh work brief",
    "bh work list",
    "bh work ready",
    "bh worktree path",
    "bh bd ",
    "bh --version",
    "bh -V",
)
VALUE = {
    "--status": "open",
    "--limit": "5",
    "-n": "5",
    "--bead": "fx-aaa",
    "--label": "x",
    "--priority": "2",
    "-p": "2",
    "-t": "task",
    "--type": "task",
    "--title": "t",
    "--assignee": "a",
    "--sort": "id",
}
MUTATORS = {"bh config set", "bh config unset"}
GLOBAL = {"-r": "fx", "--hive": "fx"}


EXPECTED_POS = {
    "bh config get": 1,
    "bh worktree path": 0,
    "bh bd list": 0,
    "bh work list": 0,
    "bh work ready": 0,
    "bh hive context": 0,
    "bh --version": 0,
    "bh bd search": 1,
}
EXTRA = {}


def rebuild(key, shape):
    extra_pos = False
    words = [w for w in key.split()[1:] if not w.startswith("-")]
    toks = list(shape)
    out, positional = [], 0
    i = 0
    while i < len(toks):
        t = toks[i]
        if t == "P" and words:
            out.append(words.pop(0))  # the command words were reduced to P by count_shapes.py
        elif t == "P":
            if key == "bh bd search" and positional == 0:
                out.append("Fixture")
            elif (
                key == "bh config get"
                or key.startswith("bh config set")
                or key.startswith("bh config unset")
            ):
                out.append("passthrough.bd_enabled" if positional == 0 else "true")
            else:
                out.append("fx-aaa")
            positional += 1
            extra_pos = positional > EXPECTED_POS.get(key, 1)
        elif t in GLOBAL or t in VALUE:
            out.append(t)
            if i + 1 < len(toks) and toks[i + 1] == "P":
                out.append(GLOBAL.get(t) or VALUE[t])
                i += 1
        else:
            out.append(t)
        i += 1
    EXTRA[(key, tuple(shape))] = extra_pos
    return out


def main():
    ap = argparse.ArgumentParser()
    for n in ("bh", "counts", "plain", "factory", "checkout", "out"):
        ap.add_argument("--" + n, required=True)
    a = ap.parse_args()
    counts = json.load(open(a.counts))
    spec = oc.load_spec(Path(a.checkout) / "tests/oracle/templates", "hive-fx")
    scen = {"hqless": (Path(a.plain), {}), "factory": (Path(a.factory), {"BH_DEV": "dummy"})}
    rows = []
    for sh in counts["shapes"]:
        key = sh["key"]
        if not key.startswith(OWNED_PREFIXES):
            continue
        argv = rebuild(key, sh["shape"])
        row = {"key": key, "shape": sh["shape"], "n": sh["n"]}
        for name, (world, extra) in scen.items():
            env = {**oc.world_env(world), "BH_SHIM_DEV_CHECKOUT": "/nonexistent-payload", **extra}
            cwd = oc.hive_main(world, spec)
            p = subprocess.run(
                [a.bh, *argv],
                cwd=cwd,
                env=env,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=120,
            )
            # delegation to an unreachable payload exits 70-73; nothing else the shim does can
            verdict = "delegate" if 70 <= p.returncode <= 73 else "native"
            if verdict == "native" and key not in MUTATORS:
                renv = {
                    **oc.world_env(world),
                    "BH_SHIM_DEV_CHECKOUT": a.checkout,
                    "BH_NATIVE": "0",
                    **extra,
                }
                r = subprocess.run(
                    [a.bh, *argv],
                    cwd=cwd,
                    env=renv,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=120,
                )
                if (r.returncode, r.stdout) != (p.returncode, p.stdout):
                    verdict = "mismatch"  # answered, but not byte-equal to Python: a probe artifact, counted as delegate
            if EXTRA.get((key, tuple(sh["shape"]))) and verdict == "native":
                verdict = "uncertain"  # more positionals than the command takes: argv not faithfully rebuilt
            row[name] = verdict
            row[name + "_rc"] = p.returncode
        rows.append(row)
        print(
            f"{sh['n']:5d} {key:24s} {' '.join(sh['shape'])[:50]:50s} {row['hqless']:9s} {row['factory']}",
            flush=True,
        )
    json.dump(rows, open(a.out, "w"), indent=1)


main()
