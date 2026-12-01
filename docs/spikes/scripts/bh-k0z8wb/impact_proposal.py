#!/usr/bin/env python3
"""Evaluate the proposed `rust` attest key against the live key catalog's path selectors.

Uses the same matching the native impact backend uses (``fnmatch.fnmatchcase`` over
newline-separated selectors, ``*`` crossing ``/``) and the same fail-closed rule: a changed path
no key owns invalidates EVERY key (``ImpactReason.UNOWNED_PATH``).

The ``CURRENT`` selectors are the beadhive hive's ``work.attest.keys`` as published in the HQ
config (read 2026-12-01 from the HQ floor snapshot); they live in HQ config, not in this repo.
Nothing here changes any gate: it is arithmetic over strings.
"""

from __future__ import annotations

import fnmatch
import json
import sys

DOCS_PY = "docs/design/*.json\ndocs/design/*.yaml\ndocs/design/*.toml\n"
CURRENT: dict[str, str] = {
    "docs": "*.md\n",
    "unit": (
        "src/*\ntests/*\nscripts/*\n.beads/*\n.claude/*\n.github/*\n3rdparty/*\ndeploy/*\n"
        "docker/*\nnix/*\ndocs/BUILD\ndocs/assets/*\n"
        + DOCS_PY
        + "docs/examples/*.yaml\ndocs/proof/*.json\ndocs/proof/*.patch\ndocs/schemas/*.json\n"
        "docs/schemas/*.jsonl\ndocs/spikes/*.json\ndocs/spikes/*.patch\ndocs/spikes/*.py\n"
        "docs/spikes/*.yaml\n.env.example\n.git-blame-ignore-revs\n.gitignore\n"
        ".markdownlint-cli2.jsonc\n.mise.toml\n.python-version\nBUILD\nBrewfile\nLICENSE\n"
        "docker-bake.hcl\ndocker-compose.yml\nflake.lock\nflake.nix\njustfile\nlefthook.yml\n"
        "osv-scanner.toml\npants.toml\npyproject.toml\nuv.lock\nserver.json\n"
    ),
    "stateful": (
        "src/*\ntests/*\nscripts/*\ndocs/design/*.json\ndocs/proof/*.json\ndocs/schemas/*.json\n"
        "docs/schemas/*.jsonl\npyproject.toml\nuv.lock\njustfile\nserver.json\n"
    ),
    "root-composition": (
        "src/*\ntests/*\nscripts/*\ndocs/design/*.json\ndocs/proof/*.json\ndocs/schemas/*.json\n"
        "docs/schemas/*.jsonl\ndocs/design/*.md\nREADME.md\npyproject.toml\nuv.lock\njustfile\n"
        "packages/_template/*\n"
    ),
    "integration": (
        "src/*\ntests/*\nscripts/*\n.beads/*\ndocs/design/*.json\ndocs/proof/*.json\n"
        "docs/schemas/*.json\ndocs/schemas/*.jsonl\npyproject.toml\nuv.lock\njustfile\n"
        "packages/beadhive-hq-storage/*\npackages/beadhive-hq-storage-dolt/*\n"
    ),
    "architecture-contracts": (
        "src/*\ntests/*\nscripts/*\ndocs/design/*.json\ndocs/design/*.yaml\ndocs/design/*.toml\n"
        "docs/proof/*.json\ndocs/proof/*.patch\ndocs/schemas/*.json\ndocs/schemas/*.jsonl\n"
        "pyproject.toml\nuv.lock\njustfile\nserver.json\n"
    ),
    "packages": (
        "packages/_template/*\npackages/beadhive-beads-client/*\npackages/beadhive-core/*\n"
        "packages/beadhive-plugins/*\npackages/beadhive-validation-broker/*\n"
        "packages/beadhive-worktrees/*\npackages/beadlog/*\npackages/beadlog-sources/*\n"
        "packages/beadhive-backfill/*\ndocs/schemas/beadlog/*\npackages/beadlog-xtdb/*\n"
        "packages/beadhive-beadlog-xtdb/*\npyproject.toml\nuv.lock\njustfile\nscripts/*\n"
    ),
    "bd-cli": (
        "packages/beadhive-bd-cli/*\npackages/beadhive-core/*\npackages/beadhive-beads-client/*\n"
        "pyproject.toml\nuv.lock\njustfile\nscripts/*\n"
    ),
    "hq-storage": (
        "packages/beadhive-hq-storage/*\npackages/beadhive-hq-storage-dolt/*\n"
        "pyproject.toml\nuv.lock\njustfile\nscripts/*\n"
    ),
    "demos": "src/*\nscripts/*\ntests/fixtures/*\npyproject.toml\nuv.lock\njustfile\n",
}

# The proposal. `*` crosses `/`, so `crates/*` owns the whole tree. `justfile` is deliberately
# absent: a justfile edit is not a Rust change, and the recipe graph is covered by
# check-attest-catalog. `docs/schemas/wire/*` is the catalog the crates compile in (M2).
PROPOSED_RUST = (
    "crates/*\nCargo.toml\nCargo.lock\nrust-toolchain.toml\nrustfmt*.toml\ndeny.toml\n.cargo/*\n"
    ".mise.toml\nscripts/rust-*\ndocs/schemas/wire/*\n"
)

CHANGES: dict[str, list[str]] = {
    "Python-only (src + test)": ["src/beadhive/work.py", "tests/test_work.py"],
    "Python-only (package + lock)": ["packages/beadhive-core/src/x.py", "uv.lock"],
    "docs only": ["docs/design/foo.md", "README.md"],
    "justfile only": ["justfile"],
    "Rust source": ["crates/bh-shim/src/main.rs"],
    "Rust test only": ["crates/bh-shim/tests/cli.rs"],
    "Cargo.lock bump": ["Cargo.lock"],
    "toolchain pin": ["rust-toolchain.toml"],
    "fmt config": ["rustfmt.toml", "rustfmt-nightly.toml"],
    "deny policy": ["deny.toml"],
    "sccache pin": [".mise.toml"],
    "wire catalog regenerated": ["docs/schemas/wire/v2.39.0/operation-catalog-v1.json"],
    "Rust + Python together": ["crates/bh-wire/src/lib.rs", "src/beadhive/work.py"],
}


def owners(path: str, catalog: dict[str, str]) -> set[str]:
    return {
        key
        for key, selector in catalog.items()
        for pattern in selector.split()
        if fnmatch.fnmatchcase(path, pattern)
    }


def select(paths: list[str], catalog: dict[str, str]) -> tuple[str, list[str]]:
    """Return ("selected"|"UNOWNED -> ALL keys", keys)."""
    unowned = [p for p in paths if not owners(p, catalog)]
    if unowned:
        return "UNOWNED -> ALL keys", sorted(catalog)
    return "selected", sorted(set().union(*(owners(p, catalog) for p in paths)))


def main() -> int:
    proposed = {**CURRENT, "rust": PROPOSED_RUST}
    rows = []
    for name, paths in CHANGES.items():
        before_mode, before = select(paths, CURRENT)
        after_mode, after = select(paths, proposed)
        rows.append(
            {
                "change": name,
                "paths": paths,
                "today": {"mode": before_mode, "keys": before},
                "proposed": {"mode": after_mode, "keys": after, "runs_rust": "rust" in after},
            }
        )
    if "--json" in sys.argv:
        print(json.dumps(rows, indent=2))
        return 0
    print("| change | today | proposed (keys) | rust key runs |")
    print("|---|---|---|---|")
    for row in rows:
        today = row["today"]
        prop = row["proposed"]
        t = (
            f"ALL {len(today['keys'])} keys (unowned)"
            if today["mode"] != "selected"
            else ", ".join(today["keys"])
        )
        runs = "yes" if prop["runs_rust"] else "no"
        print(f"| {row['change']} | {t} | {', '.join(prop['keys'])} | {runs} |")
    # The proposed Rust selector must not capture Python paths, or Python-only changes pay.
    python_probe = [
        p
        for paths in CHANGES.values()
        for p in paths
        if p.startswith(("src/", "tests/", "packages/"))
    ]
    captured = [p for p in python_probe if "rust" in owners(p, proposed)]
    print("\nPython paths captured by the rust key:", captured or "none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
