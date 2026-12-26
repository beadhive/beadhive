# ruff: noqa
"""Time importing bh's CLI in the installed release, with and without two cheap changes.

Usage: python -I imports.py <release python> <out.json>. The variants run interleaved."""

import json
import os
import statistics as st
import subprocess
import sys
import time

VARIANTS = {
    "python -c pass": "pass",
    "import beadhive.cli": "import beadhive.cli",
    "import, then os._exit": "import beadhive.cli, os; os._exit(0)",
    "collector off, import": "import gc; gc.disable(); import beadhive.cli",
    "collector off, import, os._exit": (
        "import gc; gc.disable(); import beadhive.cli, os; os._exit(0)"
    ),
}

runs = []
for i in range(7):
    for name, code in VARIANTS.items():
        load = os.getloadavg()[0]
        start = time.monotonic()
        subprocess.run([sys.argv[1], "-c", code], check=True, capture_output=True)
        runs.append(
            {
                "variant": name,
                "run": i,
                "wall": round(time.monotonic() - start, 3),
                "load": round(load, 1),
            }
        )
with open(sys.argv[2], "w") as fh:
    json.dump(runs, fh, indent=1)
for name in VARIANTS:
    wall = [r["wall"] for r in runs if r["variant"] == name]
    load = [r["load"] for r in runs if r["variant"] == name]
    print(
        f"{name:34s} median={st.median(wall):.2f} min={min(wall):.2f} max={max(wall):.2f}"
        f" load={min(load):.0f}-{max(load):.0f}"
    )
