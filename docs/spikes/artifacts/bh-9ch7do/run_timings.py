#!/usr/bin/env python3
"""Spike bh-9ch7do: per-key wall times of a validate-dispatch run, from its saved job list.

    gh run view <id> -R beadhive/beadhive --json createdAt,updatedAt,jobs > run-<id>.json
    python3 run_timings.py run-<id>.json [...]

Prints the run's created-to-updated wall, then per shard job its whole wall, its
``validate-setup`` step and its key step (the validator's fenced ``just attest-<key>``).
"""

from __future__ import annotations

import datetime as dt
import json
import sys


def _t(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def main(paths: list[str]) -> int:
    for path in paths:
        run = json.load(open(path))
        total = (_t(run["updatedAt"]) - _t(run["createdAt"])).total_seconds()
        print(f"{path}: created {run['createdAt']} total {total:.0f}s")
        for job in run["jobs"]:
            if job.get("conclusion") == "skipped":
                continue
            wall = (_t(job["completedAt"]) - _t(job["startedAt"])).total_seconds()
            setup = key = None
            for step in job["steps"]:
                if step["startedAt"].startswith("0001"):
                    continue
                took = (_t(step["completedAt"]) - _t(step["startedAt"])).total_seconds()
                if step["name"].startswith("Run ") and "validate-setup" in step["name"]:
                    setup = took
                elif "fence wraps the key" in step["name"]:
                    key = took
            print(
                f"  {job['name'][:40]:40} {job['conclusion']:8} job {wall:4.0f}s"
                + (f"  setup {setup:3.0f}s" if setup is not None else "")
                + (f"  key {key:3.0f}s" if key is not None else "")
            )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
