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
* The local side is every completed executed run of that tree and command. Any red makes it
  red, so a retry that passed hides nothing. A carried verdict is not a run.
* A result the seam accepted leaves no trust report, so it is not a pair, as in the shadow
  report. Those that also ran locally are only counted on a line of their own.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from collections.abc import Iterable
from pathlib import Path

from beadhive import validation_records
from beadhive.modules.work.application import shadow_report
from beadhive.modules.work.application.attested_store import ATTESTED_DIR, ATTESTED_KIND
from beadhive.modules.work.contracts.run_store import RunQuery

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
        if str(run.get("phase", "")).startswith("legacy-"):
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


def read_pairs(root: Path, runs: Iterable[dict]) -> dict:
    """Every pair under ``root`` against ``runs``, and what was left out."""
    executed = _executed(runs)

    def local(tree: str, cmd_hash: str) -> str | None:
        verdicts = {verdict for verdict, _run in executed.get((tree, cmd_hash), ())}
        return "red" if "red" in verdicts else "green" if verdicts else None

    reports, unreadable = shadow_report.read_trust_reports(root)
    urls = {
        (r["entry"]["name"], r["tree"], r["cmd_hash"], str(r.get("boundary")), r["recorded_at"]): (
            r.get("binding") or {}
        ).get("run_url")
        for r in reports
    }
    report = shadow_report.build_report(
        _open_finish(reports), shadow_report.read_remote_reds(root), local
    )
    grouped: dict[tuple[str, str, str], list] = {}
    for pair in report.pairs:
        grouped.setdefault((pair.key, pair.tree, pair.cmd_hash), []).append(pair)
    pairs, left_out = [], {"unverified": 0, "no local run": 0}
    for (key, tree, cmd_hash), found in grouped.items():
        results = [p for p in found if p.remote != "unverified"]
        if not results or (tree, cmd_hash) not in executed:
            left_out["no local run" if results else "unverified"] += 1
            continue
        side = local(tree, cmd_hash)
        greens = [p for p in results if p.remote == "green"]
        if greens and side == "red":
            status = "contradicted"
        elif side == "green" and any(p.remote == "red" for p in results):
            status = "github_stricter"
        else:
            status = "agree"
        shown = (greens or results)[-1]
        ran = [run for verdict, run in executed[(tree, cmd_hash)] if verdict == side]
        times = [_moment(shown.recorded_at), *(_moment(r.get("finished_at")) for r in ran)]
        pairs.append(
            {
                "key": key,
                "tree": tree,
                "status": status,
                "at": max((t for t in times if t), default=None),
                "github": urls.get(
                    (shown.entry, tree, cmd_hash, shown.boundary, shown.recorded_at)
                ),
                "local": ran,
            }
        )
    paired = {(p.key, p.tree, p.cmd_hash) for p in report.pairs if p.remote != "unverified"}
    accepted = set()
    for path in (root / ATTESTED_DIR).glob("*/*/*.json"):
        try:
            record = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        ident = (record.get("key"), record.get("tree"), path.parent.name)
        if record.get("kind") == ATTESTED_KIND and ident[1:] in executed and ident not in paired:
            accepted.add(ident)
    left_out["accepted, with a local run"] = sum(1 for ident in accepted if ident[0] in KEYS)
    left_out["unreadable files"] = unreadable
    return {"pairs": pairs, "left_out": left_out}


def render(found: dict, landings: Iterable[dt.datetime]) -> str:
    """The report: pairs per key, each contradicted pair, the landings since, and PE.5."""
    pairs = found["pairs"]
    lines = ["Pairs of executed local and GitHub results for the same tree and command", ""]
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
    lines += ["", "Not counted: " + ", ".join(f"{k} {v}" for k, v in found["left_out"].items())]
    bad = sorted((p for p in pairs if p["status"] == "contradicted"), key=lambda p: str(p["at"]))
    if bad:
        lines += ["", "GitHub green, local red:"]
    for pair in bad:
        lines.append(f"  {pair['key']} tree {pair['tree'][:12]}")
        lines.append(f"    GitHub: {pair['github'] or 'run unknown'}")
        for run in pair["local"]:
            lines.append(
                f"    local:  {run.get('run_id')} ({run.get('phase')}, {run.get('finished_at')})"
            )
    times = [p["at"] for p in (bad or pairs) if p["at"]]
    # With no contradiction the count runs from the first pair, else from the last contradiction.
    since = (max if bad else min)(times) if times else None
    count = sum(1 for moment in landings if since and moment > since)
    start = "the last such pair" if bad else "the first pair"
    lines += ["", f"Landings on main since {start}: {count}", ""]

    short = [f"{key} {n}/{PAIRS_NEEDED}" for key, n in counts.items() if n < PAIRS_NEEDED]
    if count < LANDINGS_NEEDED:
        fourth = ("not met", f"{count} of {LANDINGS_NEEDED} landings")
    elif bad:
        fourth = ("unknown", "the store cannot show that each pair's root-cause bead is closed")
    else:
        fourth = ("met", f"{count} landings")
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


def landings_on_main(hive: Path) -> list[dt.datetime]:
    out = subprocess.run(
        ["git", "-C", str(hive), "log", "main", "--first-parent", "--merges", "--format=%cI"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [dt.datetime.fromisoformat(line) for line in out.split()]


def report(hive: Path) -> str:
    store = validation_records.run_store(hive)
    root = validation_records._validation_root(hive)
    if store is None or root is None:
        raise SystemExit(f"no validation store for {hive}")
    return render(read_pairs(root, store.runs(RunQuery())), landings_on_main(hive))


if __name__ == "__main__":
    print(report(Path.cwd()))
