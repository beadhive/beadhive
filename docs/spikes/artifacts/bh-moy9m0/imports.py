#!/usr/bin/env python3
"""Interleaved import-time runs: full tree, today's `bh work` fast path, and only approve's modules.

    python3 -I imports.py <release python> <empty home> <out.json>

Imports only: no command runs. Run it in a network namespace with an empty HOME."""

import json
import os
import resource
import statistics
import subprocess
import sys
import time

py, home, out = sys.argv[1:4]
COUNT = "import sys; print(len(sys.modules), sum(m.startswith('beadhive') for m in sys.modules))"
VARIANTS = {
    "python": "",
    "full-tree": "import beadhive.cli",
    "work-fast-path": (
        "from beadhive import cli_fastpath; "
        "assert cli_fastpath.app_for(['work', 'approve', 'x']) is not None"
    ),
    "approve-modules-only": (
        "import beadhive.cli_root, beadhive.work_review, beadhive.registry, beadhive.worktree, "
        "beadhive.identity, beadhive.host_beads, beadhive.bd, beadhive.engine, beadhive.guard, "
        "beadhive.write_policy, beadhive.otel, beadhive_core, beadhive_beads_client, "
        "beadhive_bd_cli"
    ),
}
env = {
    "HOME": home,
    "BH_HOME": os.path.join(home, ".beadhive"),
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "PYTHONDONTWRITEBYTECODE": "1",
}
runs = {name: [] for name in VARIANTS}
for _ in range(7):
    for name, code in VARIANTS.items():
        load = os.getloadavg()[0]
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.monotonic()
        res = subprocess.run(
            [py, "-c", f"{code}\n{COUNT}"], env=env, cwd=home, capture_output=True, text=True
        )
        wall = time.monotonic() - start
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
        if res.returncode:
            sys.exit(f"{name}: {res.stderr[-800:]}")
        modules, own = map(int, res.stdout.split()[-2:])
        runs[name].append(
            {
                "wall": round(wall, 3),
                "cpu": round(cpu, 3),
                "load": round(load, 1),
                "modules": modules,
                "beadhive_modules": own,
            }
        )
json.dump(runs, open(out, "w"), indent=1)
for name, rows in runs.items():
    w = [r["wall"] for r in rows]
    c = [r["cpu"] for r in rows]
    print(
        f"{name:22} wall {statistics.median(w):.2f} ({min(w):.2f}-{max(w):.2f}) "
        f"cpu {statistics.median(c):.2f}  modules {rows[0]['modules']} "
        f"beadhive {rows[0]['beadhive_modules']}  "
        f"load {min(r['load'] for r in rows)}-{max(r['load'] for r in rows)}"
    )
