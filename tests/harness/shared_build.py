"""Build-once-per-run cache for expensive read-only test artifacts under pytest-xdist.

Each xdist worker is its own process, so a plain ``scope="session"`` fixture builds once per
worker. :func:`build_once` instead builds under the run's shared base directory
(``tmp_path_factory.getbasetemp().parent``) behind an exclusive ``fcntl`` lock: the first
process builds and publishes the text atomically, every later process reads it. Without xdist
the base directory has no sibling workers and the same code degrades to one in-process build.

Consumers receive an immutable ``str``; each build also appends one line to a ``<name>.builds``
marker so a test can assert the build count (not elapsed time).

Two siblings cover what a string cannot (bh-tx6h9q):

* :func:`build_tree_once` -- the same run-wide build-once for a DIRECTORY template. Consumers
  copy it (copy-on-acquire) and never write into it, so the tree must not depend on its own
  absolute path; it is built under a private name and published by one atomic rename.
* :func:`once_per_worker` -- a per-PROCESS (so per xdist worker) cache for a live, path-bound
  resource that cannot be shared across processes (a running server, a tree restored in place).
  A session-scoped fixture in several modules acquires the same entry, so a worker moving
  between modules never rebuilds it.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
from collections import Counter
from collections.abc import Callable, Hashable
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")


def shared_root(tmp_path_factory) -> Path:
    """The directory shared by every xdist worker of this run (the base itself without xdist)."""
    base = Path(tmp_path_factory.getbasetemp())
    root = base.parent if base.name.startswith("popen-gw") else base
    root = root / "shared-builds"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _record_build(marker: Path) -> None:
    with marker.open("a") as builds:
        builds.write(f"{os.getpid()}\n")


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
                _record_build(marker)
            return result.read_text(encoding="utf-8")
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def build_count(tmp_path_factory, name: str) -> int:
    """How many times ``name`` was built in this run (0 if never)."""
    marker = shared_root(tmp_path_factory) / f"{name}.builds"
    return len(marker.read_text().splitlines()) if marker.exists() else 0


def build_tree_once(tmp_path_factory, name: str, build: Callable[[Path], None]) -> Path:
    """Return the template directory ``build`` filled, running ``build`` at most once per run.

    ``build`` receives an empty private directory; the finished tree is renamed into place, so no
    worker ever sees a partial template. Callers copy the returned tree and never write into it."""
    root = shared_root(tmp_path_factory)
    tree = root / name
    marker = root / f"{name}.builds"
    with (root / f"{name}.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if not tree.is_dir():
                partial = root / f"{name}.{os.getpid()}.partial"
                shutil.rmtree(partial, ignore_errors=True)
                partial.mkdir()
                try:
                    build(partial)
                except BaseException:
                    shutil.rmtree(partial, ignore_errors=True)
                    raise
                partial.rename(tree)
                _record_build(marker)
            return tree
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


_worker_entries: dict[Hashable, Any] = {}
_worker_builds: Counter[Hashable] = Counter()
_worker_refreshes: Counter[Hashable] = Counter()


def once_per_worker(
    key: Hashable, build: Callable[[], T], *, reusable: Callable[[T], bool] | None = None
) -> T:
    """Return this process's ``build()`` for ``key``, building it on first use only.

    ``reusable`` lets an entry with a bounded lifetime (signed grants that expire, say) be
    rebuilt once it can no longer serve; that rebuild is counted as a refresh, not as churn."""
    if key in _worker_entries:
        entry = _worker_entries[key]
        if reusable is None or reusable(entry):
            return entry
        _worker_refreshes[key] += 1
    entry = build()
    _worker_entries[key] = entry
    _worker_builds[key] += 1
    return entry


def worker_build_count(key: Hashable) -> int:
    """How many times this process built ``key``, refreshes excluded (0 if never)."""
    return _worker_builds[key] - _worker_refreshes[key]


def tree_digest(root: Path) -> str:
    """Content digest of every regular file and symlink under ``root`` (relative paths, bytes and
    link targets; sockets and other special files are skipped). Equal digests: equal trees."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix().encode()
        if path.is_symlink():
            digest.update(b"L" + rel + b"\0" + os.readlink(path).encode() + b"\0")
        elif path.is_file():
            digest.update(b"F" + rel + b"\0" + path.read_bytes() + b"\0")
        elif path.is_dir():
            digest.update(b"D" + rel + b"\0")
    return digest.hexdigest()
