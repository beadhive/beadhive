"""Build-once-per-run cache for expensive read-only test artifacts under pytest-xdist.

Each xdist worker is its own process, so a plain ``scope="session"`` fixture builds once per
worker. :func:`build_once` instead builds under the run's shared base directory
(``tmp_path_factory.getbasetemp().parent``) behind an exclusive ``fcntl`` lock: the first
process builds and publishes the text atomically, every later process reads it. Without xdist
the base directory has no sibling workers and the same code degrades to one in-process build.

Consumers receive an immutable ``str``; each build also appends one line to a ``<name>.builds``
marker so a test can assert the build count (not elapsed time).
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Callable
from pathlib import Path


def shared_root(tmp_path_factory) -> Path:
    """The directory shared by every xdist worker of this run (the base itself without xdist)."""
    base = Path(tmp_path_factory.getbasetemp())
    root = base.parent if base.name.startswith("popen-gw") else base
    root = root / "shared-builds"
    root.mkdir(parents=True, exist_ok=True)
    return root


def build_once(tmp_path_factory, name: str, build: Callable[[], str]) -> str:
    """Return ``build()``'s text, running ``build`` at most once per run across all workers."""
    root = shared_root(tmp_path_factory)
    result = root / f"{name}.out"
    marker = root / f"{name}.builds"
    with (root / f"{name}.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if not result.exists():
                text = build()
                partial = result.with_suffix(f".{os.getpid()}.tmp")
                partial.write_text(text, encoding="utf-8")
                partial.replace(result)
                with marker.open("a") as builds:
                    builds.write(f"{os.getpid()}\n")
            return result.read_text(encoding="utf-8")
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def build_count(tmp_path_factory, name: str) -> int:
    """How many times ``name`` was built in this run (0 if never)."""
    marker = shared_root(tmp_path_factory) / f"{name}.builds"
    return len(marker.read_text().splitlines()) if marker.exists() else 0
