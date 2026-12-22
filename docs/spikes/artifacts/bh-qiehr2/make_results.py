"""Spike bh-qiehr2: regenerate every file under results/ from the two prototypes.

Not product code. Run from anywhere in the tree:

    uv run python docs/spikes/artifacts/bh-qiehr2/make_results.py

`self-review-inventory.md` reads the live hive through `bh bd` (read verbs only); the other
files read only git. Each file records when it was generated.
"""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
PROTO = HERE / "attest_proto.py"
INVENTORY = HERE / "self_review_inventory.py"
DEC = "2026-12-01T08:00:00Z"
ADR = "docs/design/generated-artifacts-commit-policy-adr.md"
RETIRED = (
    "docs/design/config-module-structural-metrics.json",
    "docs/design/transport-projection-inventory-v1.json",
    "docs/design/module-inventory-v1.json",
)


def run(script: Path, *args: str) -> str:
    out = subprocess.run(
        [sys.executable, str(script), *args], check=True, capture_output=True, text=True
    )
    return out.stdout.rstrip("\n")


def summary(text: str) -> str:
    """The header line and the summary block of a `load` run (not its per-bead table)."""
    lines = text.splitlines()
    keep = [line for line in lines if line.startswith("# bead merges")]
    start = next(i for i, line in enumerate(lines) if line.startswith("# beads:"))
    return "\n".join(keep + lines[start:])


def para(text: str) -> str:
    return textwrap.fill(" ".join(text.split()), width=100)


def block(command: str, output: str) -> str:
    return f"```text\n$ {command}\n{output}\n```"


def write(name: str, title: str, intro: str, sections: list[tuple[str, str]]) -> None:
    stamp = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%MZ")
    parts = [f"# {title}", para(f"Generated {stamp} by `make_results.py`. {intro}")]
    for heading, body in sections:
        if heading:
            parts.append(f"## {heading}")
        parts.append(body)
    (RESULTS / name).write_text("\n\n".join(parts) + "\n")


def main() -> int:
    RESULTS.mkdir(exist_ok=True)
    proto = "uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py"
    inv = "uv run python docs/spikes/artifacts/bh-qiehr2/self_review_inventory.py"
    write(
        "selftest.md",
        "Spike bh-qiehr2: prototype selftests",
        "Both use planted data only: synthetic changes and gates, and two throwaway ed25519 "
        "keys generated in a temporary directory (`planted-operator`, `planted-agent`).",
        [
            ("", block(f"{proto} selftest", run(PROTO, "selftest"))),
            ("", block(f"{inv} selftest", run(INVENTORY, "selftest"))),
        ],
    )
    deletes = [arg for path in RETIRED for arg in ("--delete", path)]
    write(
        "cases.md",
        "Spike bh-qiehr2: the 2026-12-21 cases through the item computation",
        "Each case is the bead's own `chore(merge): bead <id>` bubble diffed against its first "
        "parent.",
        [
            (
                "With the registry's detectors (the proposal)",
                block(f"{proto} cases", run(PROTO, "cases")),
            ),
            (
                "ADR scope only (no detectors)",
                block(f"{proto} cases --scope-only", run(PROTO, "cases", "--scope-only")),
            ),
            (
                "The ADR's plan, by the paths it names",
                para(
                    "Every tracked path named in backticks in the ADR at the reviewed commit, "
                    "taken as a modify, through the ADR scope only (the content detectors are "
                    "off: a plan has no diff to run them on); the second run declares the three "
                    "files the ADR stops committing as deletions."
                )
                + "\n\n"
                + block(
                    f"{proto} plan-paths 7db45c30a {ADR}",
                    run(PROTO, "plan-paths", "7db45c30a", ADR),
                )
                + "\n\n"
                + block(
                    f"{proto} plan-paths 7db45c30a {ADR} --delete <each retired file>",
                    run(PROTO, "plan-paths", "7db45c30a", ADR, *deletes),
                ),
            ),
        ],
    )
    write(
        "load.md",
        "Spike bh-qiehr2: item load on merged beads",
        "Every `chore(merge): bead <id>` commit on any ref, with committer date in the window, "
        "diffed against its first parent (what the bead brought; a reconcile leaf therefore "
        "carries the main-side changes it merged). Items are counted per bead. Reproducible "
        "while the merged refs exist; the 2026-12-21 table lists every bead.",
        [
            (
                "2026-12-21 (Pacific), with the registry's detectors: full table",
                block(f"{proto} load", run(PROTO, "load")),
            ),
            (
                "2026-12-21 (Pacific), ADR scope only",
                block(f"{proto} load --scope-only", summary(run(PROTO, "load", "--scope-only"))),
            ),
            (
                "2026-12-21 (Pacific), detectors, the 3 retired generated files dropped",
                block(
                    f"{proto} load --retired-gone", summary(run(PROTO, "load", "--retired-gone"))
                ),
            ),
            (
                "2026-12-01 to 2026-12-21 (Pacific), with the registry's detectors",
                block(f"{proto} load --after {DEC}", summary(run(PROTO, "load", "--after", DEC))),
            ),
            (
                "2026-12-01 to 2026-12-21 (Pacific), ADR scope only",
                block(
                    f"{proto} load --after {DEC} --scope-only",
                    summary(run(PROTO, "load", "--after", DEC, "--scope-only")),
                ),
            ),
            (
                "2026-12-01 to 2026-12-21 (Pacific), detectors, the 3 retired files dropped",
                block(
                    f"{proto} load --after {DEC} --retired-gone",
                    summary(run(PROTO, "load", "--after", DEC, "--retired-gone")),
                ),
            ),
        ],
    )
    write(
        "self-review-inventory.md",
        "Spike bh-qiehr2: review-gate resolutions on 2026-12-21 (Pacific)",
        "Read from hive `bh` through `bh bd` (read verbs only).",
        [("", block(inv, run(INVENTORY)))],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
