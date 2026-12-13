"""THROWAWAY spike artifact (bh-dv4eo): fold one key job into the verdict JSON a client fetches.

Not product code; nothing on main imports it. Writes ``verdict.json`` (the function's return
value), ``summary.md`` (for $GITHUB_STEP_SUMMARY) and ``junit-keys.txt.gz`` (the sorted
``classname::name`` of every case, so a client can prove shards are disjoint) into ``--out``.

Verdict fields: the identity a local verdict is keyed by (``tree``, ``commit``, ``key``,
``cmd``, ``cmd_hash`` = sha256(cmd)[:16] as ``validation_records`` computes it), the outcome
(``rc``, ``result``), the fence state, the runner image, the cache hits, the setup phases, and
the JUnit tally PER SUB-RUN (one report file per pytest invocation).

``result`` is fail-closed:
  * ``fail``     rc != 0;
  * ``vacuous``  a pytest key or shard produced no report, or ANY of its sub-runs has zero cases
                 or skipped every case (checked per sub-run, not per key: a key whose second
                 pytest leg ran nothing is vacuous even if the first ran thousands);
  * ``error``    a collect job whose collected count could not be read;
  * ``pass``     otherwise.
Exit status: 0 for pass/fail (the job's status follows the key's rc), 3 for vacuous/error.
"""

from __future__ import annotations

import argparse
import collections
import gzip
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - our own reports
from pathlib import Path

NO_PYTEST = {"docs", "unit", "rust", "demos", "architecture-contracts"}
COLLECTED = re.compile(r"(?:(\d+)/)?(\d+) tests? collected(?: \((\d+) deselected\))?")
SPLIT_GROUP = re.compile(
    r"\[pytest-split\] Running group (\d+)/(\d+) \(estimated duration: ([\d.]+)s\)"
)


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, check=False
    ).stdout.strip()


def sub_runs(reports: Path) -> tuple[list[dict[str, object]], list[str], collections.Counter]:
    runs, keys, reasons = [], [], collections.Counter()
    for path in sorted(reports.glob("*.xml")) if reports.is_dir() else []:
        counts = collections.Counter()
        for case in ET.parse(path).getroot().iter("testcase"):  # noqa: S314
            counts["tests"] += 1
            keys.append(f"{case.get('classname', '')}::{case.get('name', '')}")
            outcome = "passed"
            for child in case:
                if child.tag in {"failure", "error", "skipped"}:
                    outcome = child.tag
                    if child.tag == "skipped":
                        reasons[(child.get("message") or "")[:100]] += 1
                    break
            counts[outcome] += 1
        tests, skipped = counts["tests"], counts["skipped"]
        runs.append(
            {
                "report": path.name,
                "tests": tests,
                "passed": counts["passed"],
                "failed": counts["failure"],
                "errors": counts["error"],
                "skipped": skipped,
                "vacuous": tests == 0 or skipped == tests,
            }
        )
    return runs, keys, reasons


def setup_phases(path: Path) -> list[dict[str, object]]:
    phases = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, seconds, hit = (line.split("\t") + ["", ""])[:3]
            phases.append({"phase": name, "seconds": float(seconds or 0), "cache": hit})
    return phases


def fence(log: str) -> str:
    if re.search(r"running UNFENCED|hermetic: DISABLED", log):
        return "unfenced"
    if "hermetic.sh" not in log:
        return "n/a(no-hermetic-leg)"
    return os.environ.get("FENCE_STATE", "unknown")


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def main() -> int:
    ap = argparse.ArgumentParser()
    for name in ("key", "mode", "cmd", "reports", "log", "setup", "out"):
        ap.add_argument(f"--{name}", required=True)
    for name in ("shards", "group", "rc"):
        ap.add_argument(f"--{name}", type=int, required=True)
    ap.add_argument("--start", type=float, required=True)
    ap.add_argument("--end", type=float, required=True)
    a = ap.parse_args()

    out = Path(a.out)
    log = Path(a.log).read_text(encoding="utf-8", errors="replace") if Path(a.log).is_file() else ""
    runs, keys, reasons = sub_runs(Path(a.reports))
    pytest_key = a.key not in NO_PYTEST
    collected = None
    if a.mode == "collect":
        found = COLLECTED.findall(log)
        if found:
            selected, total, deselected = found[-1]
            collected = {
                "selected": int(selected or total),
                "total": int(total),
                "deselected": int(deselected or 0),
            }
    split = SPLIT_GROUP.findall(log)

    if a.rc != 0:
        result = "fail"
    elif a.mode == "collect":
        result = "pass" if collected and collected["selected"] > 0 else "error"
    elif pytest_key and (not runs or any(run["vacuous"] for run in runs)):
        result = "vacuous"
    else:
        result = "pass"

    tally = collections.Counter()
    for run in runs:
        for field in ("tests", "passed", "failed", "errors", "skipped"):
            tally[field] += int(run[field])  # type: ignore[arg-type]
    env = os.environ
    verdict = {
        "schema": "bh-dv4eo/verdict/1",
        "corr": env.get("DV4EO_CORR", ""),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "commit": git("rev-parse", "HEAD"),
        "ref": env.get("GITHUB_REF", ""),
        "key": a.key,
        "shard": {"group": a.group, "of": a.shards},
        "mode": a.mode,
        "label": env.get("DV4EO_LABEL", ""),
        "cmd": a.cmd,
        "cmd_hash": hashlib.sha256(a.cmd.encode()).hexdigest()[:16],
        "rc": a.rc,
        "result": result,
        "wall_s": round(a.end - a.start, 1),
        "started_at": a.start,
        "fence": {"state": fence(log), "mechanism": env.get("FENCE_MECHANISM", "none")},
        "runner": {
            "image": f"{env.get('ImageOS', '?')}/{env.get('ImageVersion', '?')}",
            "os": env.get("RUNNER_OS", ""),
            "arch": env.get("RUNNER_ARCH", platform.machine()),
            "nproc": os.cpu_count(),
            "cpu": cpu_model(),
            "grant_cpus": env.get("BH_GRANT_CPUS", ""),
        },
        "run": {
            "id": env.get("GITHUB_RUN_ID", ""),
            "attempt": env.get("GITHUB_RUN_ATTEMPT", ""),
            "event": env.get("GITHUB_EVENT_NAME", ""),
            "workflow_sha": env.get("GITHUB_WORKFLOW_SHA", ""),
        },
        "cache": {
            "mode": env.get("DV4EO_MODE", ""),
            "tools": env.get("DV4EO_HIT_TOOLS") == "true",
            "git": env.get("DV4EO_HIT_GIT") == "true",
            "uv": env.get("DV4EO_HIT_UV") == "true",
            "rust": env.get("DV4EO_HIT_RUST") == "true",
        },
        "setup": setup_phases(Path(a.setup)),
        "junit": {**dict(tally), "sub_runs": runs, "top_skips": reasons.most_common(6)},
        "collected": collected,
        "split": [{"group": int(g), "of": int(n), "estimated_s": float(s)} for g, n, s in split],
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "verdict.json").write_text(
        json.dumps(verdict, indent=1, sort_keys=True), encoding="utf-8"
    )
    with gzip.open(out / "junit-keys.txt.gz", "wt", encoding="utf-8") as fh:
        fh.write("\n".join(sorted(keys)) + ("\n" if keys else ""))
    lines = [
        f"### {verdict['label'] or a.key}: {result} (rc {a.rc}, {verdict['wall_s']} s)",
        "",
        f"fence {verdict['fence']['state']}; image {verdict['runner']['image']}; "
        f"cpu {verdict['runner']['cpu']}; cache {verdict['cache']}",
        "",
        "| report | tests | passed | failed | errors | skipped | vacuous |",
        "|---|---|---|---|---|---|---|",
    ]
    for run in runs:
        lines.append(
            f"| {run['report']} | {run['tests']} | {run['passed']} | {run['failed']} | "
            f"{run['errors']} | {run['skipped']} | {run['vacuous']} |"
        )
    if collected:
        lines.append(f"\ncollected: {collected}")
    for item in verdict["split"]:
        lines.append(f"\npytest-split: {item}")
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        "BH_DV4EO_VERDICT "
        + json.dumps(
            {
                k: verdict[k]
                for k in ("key", "shard", "mode", "rc", "result", "wall_s", "cmd_hash", "tree")
            },
            sort_keys=True,
        )
    )
    return 3 if result in {"vacuous", "error"} else 0


if __name__ == "__main__":
    sys.exit(main())
