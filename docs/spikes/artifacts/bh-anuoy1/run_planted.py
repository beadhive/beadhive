#!/usr/bin/env python3
"""bh-anuoy1: run every planted_effective_config.py scenario in one scratch world.

One process per scenario, so the cross-process cache is what carries state between them. Prints a
JSON list: each scenario's own result line plus its stderr lines (the banner is what shows there).

usage: run_planted.py > results/planted-run.json     (run with the checkout's python)
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORDER = ["seed", "reuse", "checkout", "host-edit", "reuse", "floor", "reuse", "expiry", "signed"]


def main() -> None:
    runs = []
    with tempfile.TemporaryDirectory() as world:
        for scenario in ORDER:
            done = subprocess.run(  # noqa: S603 - our own checked-in script
                [sys.executable, str(HERE / "planted_effective_config.py"), scenario, world],
                capture_output=True,
                text=True,
                check=False,
            )
            line = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else "{}"
            result = json.loads(line)
            result["stderr"] = done.stderr.splitlines()
            result["exit"] = done.returncode
            runs.append(result)
    print(json.dumps(runs, indent=1, sort_keys=True))


main()
