#!/usr/bin/env python3
"""Split the collector and direct-exit saving on the `bh work approve` fast path (imports only).

    python3 -I exit_variants.py <release python> <empty home> <out.json>

Interleaved; no command runs. Run it in a network namespace with an empty HOME."""

import json
import os
import resource
import statistics
import subprocess
import sys
import time

py, home, out = sys.argv[1:4]
FAST = (
    "from beadhive import cli_fastpath; "
    "assert cli_fastpath.app_for(['work', 'approve', 'x']) is not None"
)
EXIT = "import os, sys; sys.stdout.flush(); sys.stderr.flush(); os._exit(0)"
OFF = "import gc; gc.disable()"
VARIANTS = {
    "as-today": [FAST],
    "direct-exit": [FAST, EXIT],
    "collector-off": [OFF, FAST],
    "off-for-import-then-freeze": [OFF, FAST, "gc.freeze(); gc.enable()"],
    "freeze-and-direct-exit": [OFF, FAST, "gc.freeze(); gc.enable()", EXIT],
    "off-and-direct-exit": [OFF, FAST, EXIT],
}
env = {
    "HOME": home,
    "BH_HOME": os.path.join(home, ".beadhive"),
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
}
runs = {name: [] for name in VARIANTS}
for turn in range(11):
    order = list(VARIANTS)
    order = order[turn % len(order) :] + order[: turn % len(order)]
    for name in order:
        load = os.getloadavg()[0]
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.monotonic()
        res = subprocess.run(
            [py, "-c", "\n".join(VARIANTS[name])], env=env, cwd=home, capture_output=True, text=True
        )
        wall = time.monotonic() - start
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        if res.returncode:
            sys.exit(f"{name}: {res.stderr[-800:]}")
        cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
        runs[name].append({"wall": round(wall, 3), "cpu": round(cpu, 3), "load": round(load, 1)})
json.dump(runs, open(out, "w"), indent=1)
for name, rows in runs.items():
    w = [r["wall"] for r in rows]
    print(
        f"{name:28} wall {statistics.median(w):.2f} ({min(w):.2f}-{max(w):.2f}) "
        f"cpu {statistics.median(r['cpu'] for r in rows):.2f} "
        f"load {min(r['load'] for r in rows)}-{max(r['load'] for r in rows)}"
    )
