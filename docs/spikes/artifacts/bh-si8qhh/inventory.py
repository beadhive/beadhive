"""Spike bh-si8qhh prototype: the finish-only-red inventory of Evidence E2. Not product code.

    bh bd list --all --created-after 2026-12-01 -n 0 --json > beads.json
    uv run python docs/spikes/artifacts/bh-si8qhh/inventory.py beads.json

Applies the spike's description filter (`FILTER_1`, Method M3) to a bead export and prints every
candidate row with its hand disposition: a class P1 to P6 (E2), or the reason it is excluded.
Two beads the filter misses are added by hand (`ADDED`). A second, broader filter (`FILTER_2`)
is a recall check: its extra rows are listed with a provisional class read from the bead
description only, and are not in the E2 counts.

The export the spike used (2,537 beads, read 2026-12-22 10:25 UTC) is not committed; the
classification below is by hand and is the data, the filters only find the candidates.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

# Method M3, verbatim: description mentions a late boundary, a red, and a lane; the title is a
# fix, test or chore; gates and molecules are skipped.
FILTER_1 = {
    "where": re.compile(r"(finish|merge-main|molecule validation|land)", re.I),
    "red": re.compile(r"(went red|is red|failed|fails|red\b|teardown error|ERROR)", re.I),
    "lane": re.compile(
        r"(stateful|data-read guard|BH_DATA_READ_GUARD|root-composition|integration|shard)", re.I
    ),
    "title": re.compile(r"(fix|test|chore)\("),
    "skip_types": {"gate", "molecule"},
}

# Recall check, added in revision 2: title and description, a later boundary named differently
# (a merge-result probe, a release attest), no lane word; epics and events skipped.
FILTER_2 = {
    "where": re.compile(
        r"\bfinish|\blanding|merge-result|release (a|b) attest|attest of release", re.I
    ),
    "red": re.compile(r"\bred\b|\bfail|\berror", re.I),
    "title": re.compile(r"(fix|chore|test)\b"),
    "skip_types": {"event", "epic", "molecule", "gate"},
}

# The 29 finish-only reds of E2, classified by hand from each bead's description.
CLASS = {
    "bh-55z75u.3": "P1",
    "bh-6l46wa.6": "P1 (10 errors) + P2 (1 FAILED import invariant)",
    "bh-3rag90.6": "P1",
    "bh-923n9y.3": "P1",
    "bh-or9z8t.5": "P1",
    "bh-7qo3ir.3": "P1",
    "bh-jur4jg.4": "P1 placement; not INV-1: a guard false positive and a Hypothesis read",
    "bh-00n4zk.4": "P1",
    "bh-ecvn5w.5": "P1",
    "bh-0c2k1i.5": "P1",
    "bh-rcpr76.5": "P2",
    "bh-zs258m.3": "P2",
    "bh-4xir9s.3": "P2",
    "bh-qxzifj.4": "P2",
    "bh-glo8e3.6": "P2 (root-composition test, ratchet candidate)",
    "bh-pzzydz.3": "P3",
    "bh-lzr6j6.3": "P3",
    "bh-h8ysky.4": "P3",
    "bh-p7xc2c.3": "P3",
    "bh-55z75u.4": "P3",
    "bh-eetg8k.4": "P3",
    "bh-bky7w9.3": "P4",
    "bh-h4a82k.12": "P4",
    "bh-5mmuvi.3": "P5",
    "bh-pzzydz": "P5",
    "bh-35ncov": "P5",
    "bh-zy8cwr": "P5",
    "bh-lo4cy0.4": "P6",
    "bh-p7xc2c": "P6",
}

# FILTER_1 rows that are not finish-only reds.
EXCLUDED = {
    "bh-vx6qni.7": "product bug in the merge-bounce path, not a test red",
    "bh-aeyuyi": "follow-up epic (multi-writer nits), not a red",
    "bh-n1eljb": "test-cleanup molecule, not a red",
    "bh-923n9y": "epic: remote light-key routing bug at finish; its test red is bh-923n9y.3",
    "bh-iakig3": "remote-routing bug (dispatches stranded), not a test red",
    "bh-n7wvrn": "gate-fix epic; its two reds are bh-bky7w9.3 and bh-h4a82k.12 (P4)",
    "bh-h41aek": "remote-routing bug (unobserved run abandoned), not a test red",
    "bh-pshboe": "gate-correctness epic; its red is bh-0c2k1i.5",
}

# Finish-only reds FILTER_1 misses, added by hand.
ADDED = {
    "bh-jur4jg.4": "E1 incident; its description names the stateful-native run, not finish",
    "bh-00n4zk.4": "E1 incident; its description does not match the filter's wording",
}

# FILTER_2 rows outside FILTER_1: provisional, from the description only, not in the counts.
RECALL = {
    "bh-semkfu.3": "P2 (provisional): tests/test_bd_cli_boundary.py at a merge-result probe, "
    "the same root-composition test as bh-glo8e3.6",
    "bh-xgwbkw.3": "P3 (provisional): config dependency ledger stale after a container refresh",
    "bh-h8ysky.3": "P3 (provisional): config structural metrics stale (generated evidence)",
    "bh-2f0ww3.3": "P1 (provisional): guard teardown error at a merge-result probe; whether the "
    "change touched the test is not checked",
    "bh-df0ni0.4": "P5 (provisional): a test leaks its cwd to later tests in the worker",
    "bh-rlgnua.3": "P5 (provisional): fixed subprocess timeout on a loaded runner",
    "bh-gr6s3g": "not a red: a finish message wording change",
    "bh-og176l": "not a red: timeouts for the advisory lane",
    "bh-df0ni0.5": "not a red: a main-to-container merge conflict",
}


def matches(bead: dict, flt: dict) -> bool:
    if bead.get("issue_type") in flt["skip_types"]:
        return False
    title = bead.get("title", "")
    desc = bead.get("description") or ""
    text = desc if "lane" in flt else f"{title}\n{desc}"
    return bool(
        flt["title"].match(title)
        and flt["where"].search(text)
        and flt["red"].search(text)
        and ("lane" not in flt or flt["lane"].search(desc))
    )


def main(argv: list[str]) -> int:
    rows = json.loads(Path(argv[1]).read_text())
    rows = rows if isinstance(rows, list) else rows.get("issues", [])
    by_id = {r["id"]: r for r in rows}
    first = sorted(
        (r for r in rows if matches(r, FILTER_1)), key=lambda r: (r["created_at"], r["id"])
    )
    print(f"beads in the export: {len(rows)}")
    print(f"FILTER_1 candidates: {len(first)}\n")
    print("id | created | disposition | title")
    unknown = []
    for r in first:
        disposition = CLASS.get(r["id"]) or (
            f"excluded: {EXCLUDED[r['id']]}" if r["id"] in EXCLUDED else None
        )
        if disposition is None:
            unknown.append(r["id"])
            disposition = "UNCLASSIFIED"
        print(f"{r['id']} | {r['created_at'][:10]} | {disposition} | {r['title'][:90]}")
    print("\nadded by hand (finish-only reds FILTER_1 misses):")
    for bead, why in ADDED.items():
        r = by_id[bead]
        print(f"{bead} | {r['created_at'][:10]} | {CLASS[bead]} | {why}")
    kept = [r["id"] for r in first if r["id"] in CLASS]
    total = sorted({*kept, *ADDED})
    classes = Counter(CLASS[b].split()[0] for b in total)
    print(
        f"\nFILTER_1: {len(first)} rows = {len(kept)} finish-only reds + "
        f"{sum(r['id'] in EXCLUDED for r in first)} excluded; + {len(ADDED)} added by hand "
        f"= {len(total)} finish-only reds"
    )
    print("by class: " + ", ".join(f"{k} {v}" for k, v in sorted(classes.items())))
    first_ids = {r["id"] for r in first}
    extra = sorted(
        (r for r in rows if matches(r, FILTER_2) and r["id"] not in first_ids),
        key=lambda r: (r["created_at"], r["id"]),
    )
    print(f"\nrecall check: FILTER_2 rows outside FILTER_1: {len(extra)} (not in the counts)")
    for r in extra:
        note = RECALL.get(r["id"]) or (
            "already counted (added by hand)" if r["id"] in ADDED else "UNREVIEWED"
        )
        print(f"{r['id']} | {r['created_at'][:10]} | {note} | {r['title'][:90]}")
    if unknown:
        print(f"\nUNCLASSIFIED FILTER_1 rows: {unknown}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
