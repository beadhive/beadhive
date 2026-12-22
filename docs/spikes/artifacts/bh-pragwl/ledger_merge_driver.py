#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-pragwl): a git merge driver for the schema-4 config ledger.

Not product code; nothing on main imports or calls it. It shows that
``docs/design/config-consumer-migration-ledger.json`` (a one-way ratchet of ceilings, bh-j926ql)
can be merged structurally from the three file versions alone, with no other path and no
generator run, so it also works inside ``git merge-tree`` probes.

Wire it up (host-local git config; ``.gitattributes`` alone does nothing)::

    git config merge.bh-ledger.name "config ledger ceilings (3-way)"
    git config merge.bh-ledger.driver "python3 <this file> %O %A %B %P"
    echo 'docs/design/config-consumer-migration-ledger.json merge=bh-ledger' >> .gitattributes

Rules (every result value comes from a reviewed side, so no unreviewed raise):

- every non-``ceilings`` key: ordinary 3-way (equal, or only one side changed it), else bail;
- importer lists: the union of both sides (a removal that one side made stays as headroom until
  the next default tightening run, never a false failure);
- patch-point maxima: ``max(ours, theirs, ours + theirs - base)``, so two reviewed raises add up
  and a raise beats a tightening.

It bails (exit 1, standard conflict markers written by ``git merge-file``) on any parse error or
when a version is not schema 4, so a schema migration still needs a human.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCHEMA_VERSION = 4
PATCH_POINTS = "config_patch_points"


class Bail(Exception):
    """The versions cannot be merged by rule; leave a normal textual conflict."""


def _three_way(base, ours, theirs, label: str):
    if ours == theirs:
        return ours
    if ours == base:
        return theirs
    if theirs == base:
        return ours
    raise Bail(f"{label} changed on both sides")


def merge_ceilings(base: dict, ours: dict, theirs: dict) -> dict:
    merged: dict = {}
    for key in sorted(set(base) | set(ours) | set(theirs)):
        if key == PATCH_POINTS:
            b, o, t = (side.get(key) or {} for side in (base, ours, theirs))
            limits = {}
            for path in sorted(set(o) | set(t)):
                bv, ov, tv = b.get(path, 0), o.get(path, 0), t.get(path, 0)
                limits[path] = max(ov, tv, ov + tv - bv)
            merged[key] = {path: value for path, value in limits.items() if value > 0}
        else:
            merged[key] = sorted(set(ours.get(key) or ()) | set(theirs.get(key) or ()))
    return merged


def merge_ledger(base: dict, ours: dict, theirs: dict) -> dict:
    for label, side in (("base", base), ("ours", ours), ("theirs", theirs)):
        if side.get("schema_version") != SCHEMA_VERSION:
            raise Bail(f"{label} is not schema {SCHEMA_VERSION}")
    merged = {}
    for key in sorted(set(base) | set(ours) | set(theirs)):
        if key == "ceilings":
            merged[key] = merge_ceilings(base[key], ours[key], theirs[key])
        else:
            merged[key] = _three_way(base.get(key), ours.get(key), theirs.get(key), key)
    return merged


def render(ledger: dict) -> str:
    """Byte-identical to ``scripts/config_dependency_ledger.py``'s ``_render``."""
    return json.dumps(ledger, indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    base_path, ours_path, theirs_path = (Path(arg) for arg in argv[1:4])
    label = argv[4] if len(argv) > 4 else "ledger"
    try:
        sides = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in (base_path, ours_path, theirs_path)
        ]
        ours_path.write_text(render(merge_ledger(*sides)), encoding="utf-8")
        return 0
    except (Bail, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(
            f"bh-ledger merge driver: {label}: {exc}; leaving a textual conflict", file=sys.stderr
        )
    textual = subprocess.run(
        [
            "git",
            "merge-file",
            "-L",
            "ours",
            "-L",
            "base",
            "-L",
            "theirs",
            str(ours_path),
            str(base_path),
            str(theirs_path),
        ],
        check=False,
    )
    return textual.returncode or 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
