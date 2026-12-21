#!/usr/bin/env python3
"""Fail when the native path impact map cannot account for tracked repository inputs."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from beadhive.adapters.impact_paths import (
    PATHS_BACKEND,
    ROOT_COMPOSITION,
    UnresolvedRootComposition,
    expanded_selector_patterns,
    matches_path,
    root_composition_package_patterns,
)
from beadhive.bootstrap.impact import attest_keys
from beadhive.modules.config.contracts import AttestConfig

try:
    from check_attest_catalog import snapshot_catalog_errors
except ImportError:  # imported as scripts.check_native_impact_map
    from scripts.check_attest_catalog import snapshot_catalog_errors

ROOT = Path(__file__).resolve().parents[1]
# The attest catalog is a committed snapshot, never live bh config or the fleet (bh-dyl0ba):
# scripts/generate_attest_catalog_snapshot.py is the only reader of live config (`--write`).
# `just generated-evidence-check` runs its `--check`, which compares this file with tracked
# files only (justfile attest-* recipes, docs/ATTEST-KEYS.md, KEY_RECIPES), never live config;
# drift from live config shows only under `--compare-live`, which is informational (rc 0).
SNAPSHOT = Path("docs/design/attest-catalog-snapshot-v1.json")
ROOT_CODE_KEYS = ("stateful", "integration", "demos")
ROOT_COMPOSITION_KEY = "root-composition"
# The stateful suite no longer re-runs the real-tree structural assertions (bh-w2zi5); the
# architecture-contracts key owns them, so it must be selected for every path stateful is.
STATEFUL_KEY = "stateful"
STRUCTURAL_KEY = "architecture-contracts"
# The keys whose command runs root pytest (`stateful-native` and `root-composition-native` are
# disjoint partitions of it).  A root source module whose change selects neither would let the
# selective gate pass without running its tests (bh-i6qhl1), so each must select every one.
ROOT_PYTEST_KEYS = (STATEFUL_KEY, ROOT_COMPOSITION_KEY)
ROOT_SOURCE_PREFIX = "src/beadhive/"


def tracked_files(repo: Path) -> tuple[str, ...]:
    result = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True
    )
    return tuple(path.decode() for path in result.stdout.split(b"\0") if path)


def structural_selection_errors(rules: dict[str, tuple[str, ...]]) -> list[str]:
    """Every pattern selecting stateful must be covered by an architecture-contracts pattern."""
    structural = rules.get(STRUCTURAL_KEY)
    stateful = rules.get(STATEFUL_KEY)
    if structural is None or stateful is None:
        return []  # a missing key is reported by the catalog check
    return [
        f"{STATEFUL_KEY}: selector {pattern!r} is not covered by {STRUCTURAL_KEY}, so a change "
        f"selecting {STATEFUL_KEY} would skip the structural checks it no longer repeats"
        for pattern in stateful
        if not any(matches_path(pattern, covering) for covering in structural)
    ]


def root_pytest_selection_errors(
    rules: dict[str, tuple[str, ...]], paths: tuple[str, ...]
) -> list[str]:
    """Every tracked root source module must select every root pytest key."""
    errors: list[str] = []
    sources = [p for p in paths if p.startswith(ROOT_SOURCE_PREFIX) and p.endswith(".py")]
    for name in ROOT_PYTEST_KEYS:
        patterns = rules.get(name)
        if patterns is None:
            continue  # a missing key is reported by the catalog check
        missed = [p for p in sources if not any(matches_path(p, pat) for pat in patterns)]
        if missed:
            errors.append(
                f"{name}: these root source modules match no {name} selector, so a change to "
                f"them would skip the root pytest tests ({name} key): " + ", ".join(missed)
            )
    return errors


def check(repo: Path, attest: AttestConfig, paths: tuple[str, ...] | None = None) -> list[str]:
    errors: list[str] = []
    keys = attest_keys(attest)
    try:
        rules = {
            key.name: expanded_selector_patterns(repo, key.selector(PATHS_BACKEND)) for key in keys
        }
    except UnresolvedRootComposition as exc:
        return [f"root-composition impact is unresolved: {exc}"]
    if attest.impact.backend != PATHS_BACKEND:
        errors.append(f"impact backend must be {PATHS_BACKEND!r}, got {attest.impact.backend!r}")
    for name, patterns in rules.items():
        if not patterns:
            errors.append(f"{name}: no {PATHS_BACKEND} selector patterns")

    errors += structural_selection_errors(rules)

    paths = tracked_files(repo) if paths is None else paths
    errors += root_pytest_selection_errors(rules, paths)
    uncovered = [
        path
        for path in paths
        if not any(
            matches_path(path, pattern) for patterns in rules.values() for pattern in patterns
        )
    ]
    if uncovered:
        errors.append("tracked paths have no native impact owner: " + ", ".join(uncovered))

    dependent_patterns = root_composition_package_patterns(repo)
    if dependent_patterns:
        by_name = {key.name: key for key in keys}
        composition = by_name.get(ROOT_COMPOSITION_KEY)
        if composition is None:
            errors.append(f"missing root-composition attest key {ROOT_COMPOSITION_KEY!r}")
        elif ROOT_COMPOSITION not in (composition.selector(PATHS_BACKEND) or "").splitlines():
            errors.append(
                f"{ROOT_COMPOSITION_KEY}: root depends on workspace packages "
                f"{dependent_patterns!r}, but its selector lacks {ROOT_COMPOSITION}"
            )
        for name in ROOT_CODE_KEYS:
            key = by_name.get(name)
            if key is None:
                errors.append(f"missing root-code attest key {name!r}")
                continue
            configured = key.selector(PATHS_BACKEND) or ""
            if ROOT_COMPOSITION in configured.splitlines():
                errors.append(
                    f"{name}: workspace package changes belong only to {ROOT_COMPOSITION_KEY!r}; "
                    f"remove {ROOT_COMPOSITION}"
                )
    return errors


def load_snapshot(repo: Path = ROOT) -> AttestConfig:
    document = json.loads((repo / SNAPSHOT).read_text(encoding="utf-8"))
    return AttestConfig.model_validate(document["attest"])


def main() -> int:
    try:
        attest = load_snapshot()
    except (OSError, ValueError, KeyError) as exc:  # a missing or unreadable snapshot fails closed
        print(f"native-impact-map: cannot read {SNAPSHOT}: {exc}", file=sys.stderr)
        return 1
    errors = check(ROOT, attest)
    # The snapshot must agree with the TRACKED catalog (justfile attest-* recipes, docs table,
    # KEY_RECIPES); dropping or altering an operation fails here and names it (bh-phbv8n).
    errors += snapshot_catalog_errors(
        attest,
        (ROOT / "justfile").read_text(encoding="utf-8"),
        (ROOT / "docs" / "ATTEST-KEYS.md").read_text(encoding="utf-8"),
        f"{SNAPSHOT} snapshot",
    )
    if errors:
        print("native-impact-map: invalid", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"native-impact-map: OK ({len(tracked_files(ROOT))} tracked paths)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
