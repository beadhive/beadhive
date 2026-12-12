"""THROWAWAY spike artifact (bh-q442v): fold one key's JUnit reports into a vacuity verdict.

Not product code; nothing on main imports it. A key "passes vacuously" when its pytest legs ran
nothing (no reports, or zero test cases) or skipped every case, so the verdict comes from the
reports rather than from the exit code. Prints one JSON object and a Markdown block for
$GITHUB_STEP_SUMMARY.

Usage: python3 summarize_junit.py <key> <rc> <wall_s> <fence_state> <fence_mechanism> <reports_dir>
"""

from __future__ import annotations

import collections
import json
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def tally(reports: Path) -> dict[str, object]:
    files = sorted(reports.glob("*.xml")) if reports.is_dir() else []
    counts = collections.Counter()
    reasons: collections.Counter[str] = collections.Counter()
    for path in files:
        for case in ET.parse(path).getroot().iter("testcase"):
            counts["tests"] += 1
            outcome = "passed"
            for child in case:
                if child.tag in {"failure", "error", "skipped"}:
                    outcome = child.tag
                    if child.tag == "skipped":
                        reasons[(child.get("message") or "")[:120]] += 1
                    break
            counts[outcome] += 1
    return {
        "reports": len(files),
        "tests": counts["tests"],
        "passed": counts["passed"],
        "failed": counts["failure"],
        "errors": counts["error"],
        "skipped": counts["skipped"],
        "top_skip_reasons": reasons.most_common(8),
    }


def verdict(rc: int, junit: dict[str, object], pytest_key: bool) -> str:
    if rc != 0:
        return "fail"
    if not pytest_key:
        return "pass"
    tests = int(junit["tests"])  # type: ignore[arg-type]
    skipped = int(junit["skipped"])  # type: ignore[arg-type]
    if tests == 0 or skipped == tests:
        return "vacuous"
    return "pass"


def main(argv: list[str]) -> int:
    key, rc, wall, fence_state, fence_mechanism, reports = argv[1:7]
    junit = tally(Path(reports))
    # docs, unit, rust, architecture-contracts and demos run no pytest leg, so have no JUnit.
    no_junit = {"docs", "unit", "rust", "demos"}
    pytest_key = key not in no_junit and not key.startswith("architecture-")
    result = {
        "key": key,
        "rc": int(rc),
        "wall_s": int(wall),
        "result": verdict(int(rc), junit, pytest_key),
        "fence_state": fence_state,
        "fence_mechanism": fence_mechanism,
        "pytest_key": pytest_key,
        "env": "raw-runner" if os.environ.get("PROBE_RAW_ENV") == "1" else "local-key-scrub",
        **junit,
    }
    print("BH_Q442V_RESULT " + json.dumps(result, sort_keys=True))
    lines = [
        f"### attest-{key}: {result['result']}",
        "",
        "| rc | wall s | fence | tests | passed | failed | errors | skipped |",
        "|---|---|---|---|---|---|---|---|",
        f"| {rc} | {wall} | {fence_state} ({fence_mechanism}) | {junit['tests']} | "
        f"{junit['passed']} | {junit['failed']} | {junit['errors']} | {junit['skipped']} |",
    ]
    for reason, count in junit["top_skip_reasons"]:  # type: ignore[attr-defined]
        lines.append(f"- skipped x{count}: {reason}")
    summary = Path(reports).parent / f"{key}.summary.md"
    summary.write_text("\n".join(lines) + "\n")
    (Path(reports).parent / f"{key}.result.json").write_text(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
