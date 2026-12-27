"""archive.py — list and prune the soft-archive graveyard created by ``ws hive retire``.

``ws hive retire`` moves retired clones into ``archive.dir`` (default
``$GIT_WORKSPACE/.archived``) under a ``<provider>/<org>/<repo>`` subpath.  This module
provides the read and reclaim commands:

- ``list_archived(archive_dir)``  → ``list[ArchivedRepo]`` sorted by descending age.
- ``prune_archived(archive_dir, *, older_than_days, all, dry_run)`` → ``PruneResult``.
  Age picks the candidates. One that holds work found nowhere else, or whose check cannot
  finish, is kept and reported, and the others are still pruned.

Guard: ``prune_archived`` resolves every candidate path and asserts it is strictly inside
``archive_dir`` before calling ``shutil.rmtree`` — so a misconfigured or symlinked
``archive.dir`` can never cause collateral damage outside the graveyard.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import precious, registry, safety, store_locator
from .adapters import dolt_offline

#: How long the check of one archive may take before it counts as unfinished.
CHECK_SECONDS = 120.0
#: How much longer a delete anyway waits for a check that ran out of time.
SETTLE_SECONDS = 10.0

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _dir_size(path: Path) -> int:
    """Recursively sum the sizes of all files under ``path``."""
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += (Path(root) / f).stat().st_size
                except OSError:
                    pass
    except (OSError, PermissionError):
        pass
    return total


def _age_days(path: Path) -> float:
    """Age of ``path`` in fractional days (mtime-based)."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return 0.0
    return (time.time() - mtime) / 86400.0


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass
class ArchivedRepo:
    """One archived clone entry under ``archive_dir``."""

    path: Path
    """Absolute path of the archived clone (``<archive_dir>/<provider>/<org>/<repo>``)."""

    triplet: str
    """``<provider>/<org>/<repo>`` — the human-readable identity."""

    age_days: float
    """Fractional days since the directory was last modified (mtime)."""

    size_bytes: int
    """Total size of all files under the clone directory."""


@dataclass
class KeptArchive:
    """An archive old enough to prune that was left in place, and why."""

    triplet: str
    size_bytes: int
    holds: list[str]
    notes: list[str] = field(default_factory=list)
    """What would go with it besides, and does not hold it."""


@dataclass
class PruneResult:
    """Outcome of ``prune_archived``."""

    removed: list[str] = field(default_factory=list)
    """Triplets removed (or would-remove under dry-run)."""

    reclaimed_bytes: int = 0
    """Total bytes freed (0 on dry-run — nothing was actually removed)."""

    dry_run: bool = False

    kept: list[KeptArchive] = field(default_factory=list)
    """Old enough to go, but kept for what they hold (or would keep under dry-run)."""


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------


def list_archived(archive_dir: Path) -> list[ArchivedRepo]:
    """Return all ``<provider>/<org>/<repo>`` entries under ``archive_dir``, sorted by age
    (oldest first — matches the prune ordering so the output and pruning are consistent).

    Returns an empty list when ``archive_dir`` does not exist.
    """
    if not archive_dir.exists():
        return []

    repos: list[ArchivedRepo] = []
    for provider_dir in sorted(archive_dir.iterdir()):
        if not provider_dir.is_dir():
            continue
        for org_dir in sorted(provider_dir.iterdir()):
            if not org_dir.is_dir():
                continue
            for repo_dir in sorted(org_dir.iterdir()):
                if not repo_dir.is_dir():
                    continue
                triplet = f"{provider_dir.name}/{org_dir.name}/{repo_dir.name}"
                repos.append(
                    ArchivedRepo(
                        path=repo_dir,
                        triplet=triplet,
                        age_days=_age_days(repo_dir),
                        size_bytes=_dir_size(repo_dir),
                    )
                )
    # Oldest first
    repos.sort(key=lambda r: r.age_days, reverse=True)
    return repos


def what_it_holds(cfg, clone: Path, triplet: str) -> list[str]:
    """Why deleting the archived *clone* would lose something, or why that cannot be told.
    Empty when nothing would be lost.  Names and sizes only.

    These are the checks of ``hive retire --purge``: the removal check for files, hidden edits
    and submodules, the retire assessment for commits and stashes (asked only for what exists
    nowhere else), and the records of deleted worktrees.  A Beads store inside the clone goes
    unnamed once :mod:`beadhive.adapters.dolt_offline` shows a remote has all of it.
    """
    from . import worktree

    if not precious.has_dot_git(clone):  # git would answer for a repository above it
        return ["it is not a git clone, so what it holds cannot be told"]
    entry = registry.find_entry(cfg, *triplet.split("/")) or {}
    loss = worktree.removal_loss(cfg, entry, clone, purge=True, uncommitted=True)
    unproven, files, stores = [], [], {}
    for item in loss.files:
        store = next((s for s in dolt_offline.STORES if item.path.startswith(s)), "")
        if store and store not in stores:
            stores[store] = dolt_offline.unpushed(clone / store, clone)
            unproven += stores[store]
        if not store or stores[store]:
            files.append(item)
    loss = replace(loss, files=tuple(files))
    holds = [loss.describe(offer_discard=False)] if loss else []
    holds += unproven
    running = dolt_offline.servers(clone, store_locator.shared_server_dir())
    if pids := sorted(running.inside + running.pointed):
        holds.append(
            f"a Dolt server runs on it (pid {', '.join(map(str, pids))}), which bh does not stop"
        )
    if running.unknown:
        holds.append(f"could not tell whether a Dolt server runs on it: {running.unknown}")
    assessment = safety.assess_retire(
        clone,
        unique_only=True,
        own_branch=_own_branch,
    )
    if assessment.verdict != safety.RetireVerdict.SAFE:
        holds += assessment.reasons
    return holds + precious.held_by_records(clone)


def _own_branch(name: str) -> bool:
    """Whether *name* is a safety copy bh made before rewriting a branch."""
    from . import worktree

    return worktree.parse_safety_ref(name) is not None


def _settle(thread: threading.Thread, seconds: float) -> None:
    thread.join(seconds)


def _bounded(check: Callable[[], list[str]], seconds: float, late: list) -> list[str]:
    """The answer of *check*, or why there is none after *seconds*.  A check that runs out of
    time is left to finish on its own, and its thread put in *late*: it only reads."""
    answer: list[list[str]] = []

    def run() -> None:
        try:
            answer.append(check())
        except Exception as exc:  # noqa: BLE001 — in doubt, keep the archive
            answer.append([f"the check could not finish ({type(exc).__name__})"])

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        late.append(thread)
        return [f"the check could not finish in {seconds:g}s"]
    return answer[0] if answer else ["the check could not finish"]


def prune_archived(
    archive_dir: Path,
    *,
    cfg,
    older_than_days: float,
    remove_all: bool = False,
    dry_run: bool = False,
    discard: bool = False,
    announce: Callable[[str], None] | None = None,
    check_seconds: float = CHECK_SECONDS,
) -> PruneResult:
    """Remove archived repos that are older than ``older_than_days`` days.

    When ``remove_all`` is True, every archived repo is removed regardless of age.
    When ``dry_run`` is True, nothing is mutated — the result reports what *would* be removed
    and the total bytes that would be reclaimed.

    An archive that :func:`what_it_holds` says anything about, or whose check takes longer
    than ``check_seconds``, is kept and listed in ``kept``.  With ``discard`` it is removed all
    the same.  *announce* is given one line for each thing that goes with a removed archive,
    first; that includes what :func:`safety.goes_unasked` names, which holds nothing.

    Path-escape guard: each candidate path is resolved and checked to be strictly under the
    resolved ``archive_dir`` before any ``shutil.rmtree`` call.  A repo path that escapes the
    archive dir is silently skipped (never deleted).
    """
    result = PruneResult(dry_run=dry_run)
    repos = list_archived(archive_dir)
    resolved_root = archive_dir.resolve()

    for repo in repos:
        if not remove_all and repo.age_days < older_than_days:
            continue

        # Path-escape guard: resolve first, then check containment.
        resolved_path = repo.path.resolve()
        try:
            resolved_path.relative_to(resolved_root)
        except ValueError:
            # Path escapes archive_dir — skip unconditionally.
            continue

        size = repo.size_bytes
        notes: list[str] = []

        def check(path=resolved_path, triplet=repo.triplet, notes=notes) -> list[str]:
            holds = what_it_holds(cfg, path, triplet)
            if precious.has_dot_git(path):
                try:
                    notes.extend(safety.goes_unasked(str(path), _own_branch))
                except OSError:  # a broken clone is held for its own reasons, which stay
                    return holds or ["its refs could not be listed"]
            return holds

        late: list[threading.Thread] = []
        holds = _bounded(check, check_seconds, late)
        if holds and not discard:
            result.kept.append(KeptArchive(repo.triplet, size, holds, list(notes)))
            continue
        result.removed.append(repo.triplet)
        if announce:
            for line in [*holds, *notes]:
                announce(f"{repo.triplet}: {line}")

        if not dry_run:
            for thread in late:  # give a slow check time to stop reading what is about to go
                _settle(thread, SETTLE_SECONDS)
            shutil.rmtree(resolved_path, ignore_errors=True)
            result.reclaimed_bytes += size

    return result
