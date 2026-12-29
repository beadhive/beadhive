#!/usr/bin/env python3
"""May ``finish`` accept a GitHub result yet? The bar of trust ADR Amendment PE.5 (bh-5la01g).

Read only and offline: ``uv run python scripts/github_pair_report.py``, in a hive's checkout. It
reads that hive's ``<git-private>/validation`` and the merges on its ``main``. Nothing is written
and no setting is read or changed.

A **pair** is one (key, tree, command) with a GitHub result and an executed local run:

* GitHub's side is the shadow report's reading of a trust report: ``green`` when every check
  holds but the opt-in ones, ``red`` when the same run's shard record failed. At ``finish`` the
  column itself is one of the opt-in ones, since it is what the bar would open. Anything else is
  unverified and is no result. A ``shadow`` result counts as evidence here, never as proof.
  Every report is read: one verified green is a green, whatever a later report says.
* The local side is every completed executed run of that tree and command. Any red makes it
  red, so a retry that passed hides nothing. A carried verdict is not a run, and neither is a
  ``full-gate-key`` record, which a full run writes for keys it did not run by themselves.
* A result the seam accepted leaves no trust report, so it is not a pair, as in the shadow
  report. It is a GitHub green all the same: with a local red it is a contradiction.
* A landing counts towards item 4 only when some pair compared its tree. Evidence that cannot
  be read leaves item 4 unknown.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from collections.abc import Iterable
from pathlib import Path

from beadhive import validation_records
from beadhive.modules.work.adapters import run_store_fs
from beadhive.modules.work.application import shadow_report
from beadhive.modules.work.application.attested_store import (
    ATTESTED_DIR,
    ATTESTED_KIND,
    TRUST_REPORTS_DIR,
)

KEYS = ("stateful", "root-composition", "rust")
PAIRS_NEEDED = 100
LANDINGS_NEEDED = 30


def _moment(text: object) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def _executed(runs: Iterable[dict]) -> dict[tuple[str, str], list[tuple[str, dict]]]:
    """``{(tree, cmd_hash): [("green" | "red", run), ...]}`` of the completed, executed runs."""
    found: dict[tuple[str, str], list[tuple[str, dict]]] = {}
    for run in runs:
        provenance = run.get("provenance")
        imported = isinstance(provenance, dict) and provenance.get("kind") == "legacy_import"
        if run.get("lifecycle") != "completed" or imported:
            continue
        phase = str(run.get("phase", ""))
        if phase.startswith("legacy-") or phase == "full-gate-key":
            continue
        if validation_records.is_qualifying_green(run):
            verdict = "green"
        elif (
            run.get("verdict") == "red"
            and run.get("reason") not in validation_records.INFRASTRUCTURE_REASONS
        ):
            verdict = "red"
        else:
            continue
        found.setdefault((run.get("tree"), run.get("command_hash")), []).append((verdict, run))
    return found


def _open_finish(reports: list[dict]) -> list[dict]:
    """The reports with the ``finish`` column held to be open, which is the question asked."""
    for report in reports:
        if report.get("boundary") == "finish":
            for check in report["checks"]:
                if check["name"] == "dispatch-shape" and str(check.get("detail", "")).endswith(
                    "is advisory at finish"
                ):
                    check["ok"] = True
    return reports


def _json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def read_runs(root: Path) -> tuple[list[dict], int]:
    """Every run manifest under ``root``, and the count of those that cannot be read."""
    runs, unreadable = [], 0
    for path in run_store_fs.control_runs_dir(root).glob(f"*/{run_store_fs.MANIFEST_NAME}"):
        run = _json(path)
        if run is None:
            unreadable += 1
        else:
            runs.append(run)
    return runs, unreadable


def _closed_folders(root: Path) -> int:
    """Folders of evidence that cannot be listed, which a glob would pass over in silence."""
    errors: list[OSError] = []
    for folder in (
        root / TRUST_REPORTS_DIR,
        root / ATTESTED_DIR,
        run_store_fs.control_runs_dir(root),
    ):
        if folder.exists():
            for _ in os.walk(folder, onerror=errors.append):
                pass
    return len(errors)


def _accepted(root: Path) -> tuple[list[tuple[tuple[str, str, str], dict]], int]:
    """``((key, tree, cmd_hash), record)`` of every accepted result, and the unreadable count."""
    records, unreadable = [], 0
    for path in (root / ATTESTED_DIR).glob("*/*/*.json"):
        if path.name.endswith(".attestation.json"):
            continue
        record = _json(path)
        if (
            record is None
            or record.get("kind") != ATTESTED_KIND
            or record.get("tree") != path.parent.parent.name
            or not isinstance(record.get("key"), str)
        ):
            unreadable += 1
            continue
        records.append(((record["key"], record["tree"], path.parent.name), record))
    return records, unreadable


def _field(record: dict, section: str, name: str) -> str | None:
    value = record.get(section)
    found = value.get(name) if isinstance(value, dict) else None
    return found if isinstance(found, str) else None


def read_pairs(root: Path, runs: Iterable[dict], unreadable_runs: int = 0) -> dict:
    """Every pair and every contradiction under ``root`` against ``runs``, and what was left
    out."""
    executed = _executed(runs)
    reports, unreadable = shadow_report.read_trust_reports(root)
    reds = shadow_report.read_remote_reds(root)
    grouped: dict[tuple[str, str, str], list] = {}
    for report in _open_finish(reports):
        # One at a time: build_report keeps only the newest report of an identity.
        (pair,) = shadow_report.build_report([report], reds, lambda *_: None).pairs
        url = _field(report, "binding", "run_url")
        grouped.setdefault((pair.key, pair.tree, pair.cmd_hash), []).append((pair, url))

    pairs, left_out = [], {"unverified": 0, "no local run": 0}
    greens: dict[tuple[str, str, str], list[tuple[str | None, str | None]]] = {}
    for ident, found in grouped.items():
        key, tree, cmd_hash = ident
        results = {pair.remote for pair, _url in found} - {"unverified"}
        for pair, url in found:
            if pair.remote == "green":
                greens.setdefault(ident, []).append((pair.recorded_at, url))
        if not results or (tree, cmd_hash) not in executed:
            left_out["no local run" if results else "unverified"] += 1
            continue
        red_here = any(verdict == "red" for verdict, _run in executed[(tree, cmd_hash)])
        if "green" in results and red_here:
            status = "contradicted"
        elif not red_here and "red" in results:
            status = "github_stricter"
        else:
            status = "agree"
        pairs.append({"key": key, "tree": tree, "cmd_hash": cmd_hash, "status": status})

    records, unreadable_records = _accepted(root)
    paired = {(p["key"], p["tree"], p["cmd_hash"]) for p in pairs}
    also_ran = set()
    for ident, record in records:
        if ident[1:] not in executed:
            continue
        greens.setdefault(ident, []).append(
            (_field(record, "signature", "signed_at"), _field(record, "binding", "run_url"))
        )
        if ident not in paired and ident[0] in KEYS:
            also_ran.add(ident)

    contradicted = []
    for ident, found in greens.items():
        key, tree, cmd_hash = ident
        ran = [run for verdict, run in executed.get((tree, cmd_hash), ()) if verdict == "red"]
        if not ran:
            continue
        finished = [_moment(run.get("finished_at")) for run in ran]
        times = [*finished, *(_moment(at) for at, _url in found)]
        contradicted.append(
            {
                "key": key,
                "tree": tree,
                # A red of unknown time could be newer than every landing: no count from it.
                "at": max(t for t in times if t) if all(finished) else None,
                "github": sorted({url for _at, url in found if url}),
                "local": ran,
                "counted": ident in paired,
            }
        )
    left_out["accepted, with a local run"] = len(also_ran)
    return {
        "pairs": pairs,
        "contradicted": contradicted,
        "left_out": left_out,
        "unreadable": unreadable + unreadable_records + unreadable_runs + _closed_folders(root),
    }


def render(found: dict, landings: Iterable[tuple[dt.datetime, str]]) -> str:
    """The report: pairs per key, each contradicted pair, the landings since, and PE.5."""
    pairs = found["pairs"]
    lines = [
        "Pairs of executed local and GitHub results for the same tree and command",
        "From this host's store only: what ran elsewhere, or was removed, is not seen.",
        "",
    ]
    lines.append(
        f"{'key':<18}{'pairs':>6}{'agree':>7}"
        f"{'GitHub green, local red':>26}{'red, local green':>19}"
    )
    counts = {}
    for key in KEYS:
        mine = [p["status"] for p in pairs if p["key"] == key]
        counts[key] = len(mine)
        lines.append(
            f"{key:<18}{len(mine):>6}{mine.count('agree'):>7}"
            f"{mine.count('contradicted'):>26}{mine.count('github_stricter'):>19}"
        )
    left_out = ", ".join(f"{k} {v}" for k, v in found["left_out"].items())
    lines += ["", f"Not counted: {left_out}", f"Unreadable evidence: {found['unreadable']}"]
    bad = sorted(found["contradicted"], key=lambda p: (str(p["at"]), p["key"], p["tree"]))
    if bad:
        lines += ["", "GitHub green, local red:"]
    for pair in bad:
        note = "" if pair["counted"] else " (accepted result, not in the totals)"
        lines.append(f"  {pair['key']} tree {pair['tree'][:12]}{note}")
        lines.append(f"    GitHub: {', '.join(pair['github']) or 'run unknown'}")
        for run in pair["local"]:
            lines.append(
                f"    local:  {run.get('run_id')} ({run.get('phase')}, {run.get('finished_at')})"
            )
            log = (run.get("artifacts") or {}).get("gate_log")
            lines.append(
                f"            bead {run.get('bead') or 'none'}, exit {run.get('exit_code')}, "
                f"log {log or 'none'}"
            )

    # With no contradiction the count runs from the first landing, else from the last one.
    timeless = any(p["at"] is None for p in bad)
    since = max(p["at"] for p in bad) if bad and not timeless else None
    after = [tree for moment, tree in landings if since is None or moment > since]
    compared = {p["tree"] for p in pairs if p["key"] in KEYS}
    count = 0 if timeless else sum(1 for tree in after if tree in compared)
    start = "since the last such pair" if bad else "in all"
    plain = "unknown" if timeless else str(len(after))
    lines += ["", f"Landings on main {start}: {count} compared, {plain} landed", ""]

    short = [f"{key} {n}/{PAIRS_NEEDED}" for key, n in counts.items() if n < PAIRS_NEEDED]
    if found["unreadable"] or timeless:
        fourth = ("unknown", "some evidence cannot be read")
    elif count < LANDINGS_NEEDED:
        fourth = ("not met", f"{count} of {LANDINGS_NEEDED} compared landings")
    elif bad:
        fourth = ("unknown", "the store cannot show that each pair's root-cause bead is closed")
    else:
        fourth = ("met", f"{count} compared landings")
    items = [
        ("unknown", "PE.3 on for 7 days and a release: the store does not record when"),
        ("unknown", "same bd minor version on the runner and this host: no result records it"),
        ("not met" if short else "met", "pairs per key: " + (", ".join(short) or "enough")),
        (fourth[0], "no GitHub-green, local-red pair: " + fourth[1]),
        ("unknown", "one rehearsal of each case: the store records none"),
    ]
    lines.append("PE.5:")
    lines += [f"  {n}. {state.upper():<8} {text}" for n, (state, text) in enumerate(items, 1)]
    failed = [str(n) for n, (state, _) in enumerate(items, 1) if state == "not met"]
    open_ = [str(n) for n, (state, _) in enumerate(items, 1) if state == "unknown"]
    answer = f"No: not met {', '.join(failed)}" if failed else "Not shown"
    lines += ["", f"May finish accept GitHub results? {answer}; unknown {', '.join(open_)}."]
    return "\n".join(lines)


def landings_on_main(hive: Path) -> list[tuple[dt.datetime, str]]:
    """``(time, tree)`` of every merge on ``main``'s first-parent line."""
    out = subprocess.run(
        ["git", "-C", str(hive), "log", "main", "--first-parent", "--merges", "--format=%cI %T"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    rows = (line.split() for line in out.splitlines())
    return [(dt.datetime.fromisoformat(at), tree) for at, tree in rows]


def report(hive: Path) -> str:
    root = validation_records._validation_root(hive)
    if root is None:
        raise SystemExit(f"no validation store for {hive}")
    runs, unreadable = read_runs(root)
    return render(read_pairs(root, runs, unreadable), landings_on_main(hive))


if __name__ == "__main__":
    print(report(Path.cwd()))
