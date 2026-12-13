"""pytest plugin that keeps one shard of a collection (bh-d0q7vs); loaded only with ``-p``.

``scripts/validate_runner.py`` copies this file next to nothing else and adds that directory to
``PYTHONPATH`` for the lane's own pytest command, so the module is importable there and nowhere
else.  It is not an installed distribution (no entry point), so it changes no installed-plugin
digest, and it is never put in ``PYTEST_ADDOPTS`` (nested pytest runs would inherit it).

Selection is deterministic and needs no state shared between xdist workers: every worker sees the
same items, sorts them longest-first by recorded duration (ties by node id; an item with no
recorded duration costs the mean), assigns each to the shard with the least accumulated duration
(ties to the lowest index) and keeps its own shard's items, in their original order.
"""

from __future__ import annotations

import heapq
import json
from pathlib import Path


def pytest_addoption(parser) -> None:
    group = parser.getgroup("bh-shard")
    group.addoption("--bh-shard-count", type=int, default=1)
    group.addoption("--bh-shard-index", type=int, default=1)
    group.addoption("--bh-shard-durations", default="")


def assign(items: list[str], durations: dict[str, float], count: int) -> dict[str, int]:
    """Node id -> shard index (1-based), balancing recorded durations."""
    known = [durations[i] for i in items if i in durations]
    mean = sum(known) / len(known) if known else 1.0
    heap = [(0.0, shard) for shard in range(1, count + 1)]
    heapq.heapify(heap)
    owner: dict[str, int] = {}
    for nodeid in sorted(items, key=lambda i: (-durations.get(i, mean), i)):
        load, shard = heapq.heappop(heap)
        owner[nodeid] = shard
        heapq.heappush(heap, (load + durations.get(nodeid, mean), shard))
    return owner


def pytest_collection_modifyitems(config, items) -> None:
    count = config.getoption("--bh-shard-count")
    index = config.getoption("--bh-shard-index")
    if count <= 1:
        return
    path = config.getoption("--bh-shard-durations")
    try:
        durations = json.loads(Path(path).read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        durations = {}
    owner = assign([item.nodeid for item in items], durations, count)
    kept = [item for item in items if owner[item.nodeid] == index]
    dropped = [item for item in items if owner[item.nodeid] != index]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = kept
