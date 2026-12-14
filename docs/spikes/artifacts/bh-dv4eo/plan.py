"""THROWAWAY spike artifact (bh-dv4eo): turn the dispatch inputs into the key-job matrix.

Not product code; nothing on main imports it. Reads PLAN_KEYS (space-separated keys, each one
unsharded job), PLAN_SHARDS (``key:N[,M] ...``: one job per shard per shard count, plus ONE
``collect`` job per sharded key that counts what the unsharded selection collects, for the
shard-count reconciliation) and PLAN_MAX_PARALLEL, and writes ``matrix`` and ``max_parallel`` to
$GITHUB_OUTPUT. Fails closed on an unknown key, a shard count below 2 or an empty plan.

The matrix is ordered LONGEST-FIRST by an estimated warm job span (``estimate``), so that when
max-parallel is below the job count the short jobs (collect, small keys) are the ones that wait,
not the critical-path shards. Changed after the measured runs, which used input order (unsharded
keys first, then each sharded key's shards and its collect job).
"""

from __future__ import annotations

import json
import os
import sys

KEYS = (
    "docs unit stateful root-composition integration architecture-contracts packages bd-cli "
    "hq-storage rust demos"
).split()
# Only these keys have one pytest leg that a pytest-split argument can be appended to.
SHARDABLE = {"stateful", "integration"}
JOB_LIMIT = 256  # GitHub's per-matrix job limit
# Warm job spans (s) measured unsharded in run 49052137471 (spike doc E1); used only for ordering.
WARM_JOB_S = {
    "integration": 2253,
    "stateful": 718,
    "root-composition": 199,
    "demos": 134,
    "bd-cli": 88,
    "architecture-contracts": 81,
    "packages": 75,
    "docs": 62,
    "rust": 62,
    "hq-storage": 60,
    "unit": 36,
}
SHARD_FIXED_S = 95  # per-shard fixed cost: ~50 s collection + ~45 s warm job overhead (E3)
COLLECT_S = 100  # a collect job: 46-53 s of collection + warm job overhead


def estimate(item: dict[str, object]) -> float:
    key, shards = str(item["key"]), item["shards"]
    assert isinstance(shards, int)
    if item["mode"] == "collect":
        return COLLECT_S
    if shards == 1:
        return WARM_JOB_S[key]
    return WARM_JOB_S[key] / shards + SHARD_FIXED_S


def entry(key: str, shards: int = 1, group: int = 1, mode: str = "run") -> dict[str, object]:
    if mode == "collect":
        label, slug = f"{key} collect", f"{key}-collect"
    elif shards == 1:
        label, slug = key, key
    else:
        label, slug = f"{key} {group}/{shards}", f"{key}-s{group}of{shards}"
    return {
        "key": key,
        "shards": shards,
        "group": group,
        "mode": mode,
        "label": label,
        "slug": slug,
    }


def plan(keys: str, shards: str) -> list[dict[str, object]]:
    include = []
    # "none" runs no unsharded key. An empty input cannot say that: the workflow's
    # `inputs.keys || '<all keys>'` falls back on '' and GitHub trims a whitespace-only input to ''
    # (both seen on the shard dispatches, runs 49052487525 and 49052565926, cancelled).
    for key in [] if keys.strip() == "none" else keys.split():
        if key not in KEYS:
            raise SystemExit(f"plan: unknown key {key!r}")
        include.append(entry(key))
    for spec in shards.split():
        key, _, counts = spec.partition(":")
        if key not in SHARDABLE:
            raise SystemExit(f"plan: key {key!r} cannot be sharded")
        for count in counts.split(","):
            n = int(count)
            if n < 2:
                raise SystemExit(f"plan: shard count {n} for {key} is below 2")
            include.extend(entry(key, n, g) for g in range(1, n + 1))
        include.append(entry(key, mode="collect"))
    if not include:
        raise SystemExit("plan: nothing to run")
    if len(include) > JOB_LIMIT:
        raise SystemExit(f"plan: {len(include)} jobs exceed the matrix limit {JOB_LIMIT}")
    # Longest first; sorted() is stable, so equal estimates keep their input order.
    return sorted(include, key=estimate, reverse=True)


def main() -> int:
    include = plan(os.environ.get("PLAN_KEYS", ""), os.environ.get("PLAN_SHARDS", ""))
    max_parallel = int(os.environ.get("PLAN_MAX_PARALLEL") or "20")
    matrix = json.dumps({"include": include}, separators=(",", ":"))
    print(f"plan: {len(include)} jobs, max-parallel {max_parallel}")
    for item in include:
        print(f"  {item['label']}  (~{estimate(item):.0f} s)")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write(f"matrix={matrix}\nmax_parallel={max_parallel}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
