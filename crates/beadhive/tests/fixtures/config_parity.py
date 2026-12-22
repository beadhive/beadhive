"""Run `bh` cases on the Python payload for tests/native_config_parity.rs (bh-kuaoyd).

Usage: ``python config_parity.py CASES.json``. ``CASES.json`` is a list of
``{"args": [...], "env": {...}, "cwd": "..."}``; every case runs ``<this python> -P -m beadhive
<args>`` (how the shim starts the payload) with EXACTLY ``env`` (nothing of this process's
environment) in ``cwd``, and the results are printed as one JSON list of
``{"stdout", "stderr", "code"}``, in case order. The worlds (``BH_HOME``, ``HOME``, the host
document) are built by the Rust test, which runs the same cases through the native shim and
compares.

The cases run in parallel, each in its own world: on the CPUs this validation key was granted
(``BH_GRANT_CPUS``), else this host's, at least 2 and at most ``MAX_JOBS`` (bh-pxwg1m). Each one
is a whole payload start (about 3 s, mostly importing the command tree), so the count is the
wall time; the results stay in case order whatever it is.

A test helper, not part of the shim: nothing under crates/*/src runs Python.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

#: The most payload processes at once, whatever the grant.
MAX_JOBS = 8


def jobs() -> int:
    granted = os.environ.get("BH_GRANT_CPUS", "")
    cpus = int(granted) if granted.isdecimal() and int(granted) > 0 else (os.cpu_count() or 2)
    return max(2, min(MAX_JOBS, cpus))


def run(case: dict) -> dict:
    done = subprocess.run(
        [sys.executable, "-P", "-m", "beadhive", *case["args"]],
        env=case["env"],
        cwd=case["cwd"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=300,
        check=False,
    )
    return {
        "stdout": done.stdout.decode("utf-8", "replace"),
        "stderr": done.stderr.decode("utf-8", "replace"),
        "code": done.returncode,
    }


def main(argv: list[str]) -> int:
    cases = json.loads(Path(argv[1]).read_text())
    with ThreadPoolExecutor(max_workers=jobs()) as pool:
        results = list(pool.map(run, cases))
    print(json.dumps(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
