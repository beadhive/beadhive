#!/usr/bin/env python3
"""bh-37jb2y: where does Python import cost go for a bh invocation?

Runs the installed bh's own interpreter under `-X importtime` and prints module count,
summed self time, and self time grouped by top-level package.

usage: import_cost.py [--bead bh-37jb2y]    (cwd: any registered hive)
"""

import argparse
import collections
import re
import shutil
import subprocess

ROW = re.compile(r"import time:\s+(\d+) \|\s+(\d+) \|\s*(\S+)")
CODE = (
    "import sys; sys.argv = ['bh'] + sys.argv[1:]\n"
    "from beadhive.bootstrap.cli import main\n"
    "try:\n    main()\nexcept SystemExit:\n    pass\n"
)


def profile(py, argv, top=12):
    r = subprocess.run([py, "-X", "importtime", "-c", CODE, *argv], capture_output=True, text=True)
    rows = [(int(m[1]), int(m[2]), m[3]) for m in map(ROW.match, r.stderr.splitlines()) if m]
    by_pkg = collections.Counter()
    for self_us, _cum, name in rows:
        by_pkg[name.split(".")[0]] += self_us
    print(
        f"== bh {' '.join(argv)}: {len(rows)} modules, {sum(r[0] for r in rows) / 1000:.0f} ms self"
    )
    for pkg, us in by_pkg.most_common(top):
        print(f"  {us / 1000:8.0f} ms  {pkg}")
    print("  top cumulative:")
    for _self_us, cum, name in sorted(rows, key=lambda x: -x[1])[:top]:
        print(f"  {cum / 1000:8.0f} ms  {name}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bead", default="bh-37jb2y")
    a = ap.parse_args()
    with open(shutil.which("bh")) as fh:
        py = fh.readline().strip().removeprefix("#!")
    profile(py, ["--version"])
    profile(py, ["work", "issue", a.bead])


main()
