# ruff: noqa

"""Time read-only bd commands on the live hive; print medians and ranges only."""

import os
import statistics as st
import subprocess
import time

M = os.environ["BH_SPIKE_REPO"]  # the hive's main checkout
cmds = {
    "bd --version": ["--version"],
    "bd show": ["show", "bh-fs1xmp", "--json"],
    "bd gate list": ["gate", "list", "--json"],
    "bd sql bh_writer": ["sql", "select frame, epoch, revision from bh_writer"],
    "bd list in_progress": ["list", "--status", "in_progress", "--json"],
}
for name, a in cmds.items():
    d, l, rcs = [], [], set()
    for _ in range(6):
        l.append(os.getloadavg()[0])
        t = time.monotonic()
        rcs.add(subprocess.run(["bd", *a], cwd=M, capture_output=True, timeout=60).returncode)
        d.append(time.monotonic() - t)
    print(
        f"{name:22s} rc={rcs} median={st.median(d):.2f} min={min(d):.2f} max={max(d):.2f} load={min(l):.0f}-{max(l):.0f}"
    )
