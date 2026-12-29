"""safety.py — all-branch repo safety scan engine.

Ports the battle-tested git plumbing from scan.sh / verify-safe.sh into Python,
extended to inspect ALL local branches (scan.sh only checked the current branch).

Public API
----------
- ``Category``       — enum of risk categories (mirrors the verify-safe.sh risk set)
- ``BranchInfo``     — per-branch snapshot: ahead, behind, has_upstream, dirty
- ``DoltRefInfo``    — ``refs/dolt/data`` snapshot: status, ahead, behind (Beads' Dolt state)
- ``ScanResult``     — full repo record returned by ``scan``
- ``scan(repo_path)`` — entry point; returns a ``ScanResult``
- ``DifficultyResult`` — verdict + reasons returned by ``difficulty``
- ``difficulty(record)`` — collapse scan signals into easy|medium|hard|not-a-candidate
- ``RetireVerdict``  — SAFE | NEEDS_BACKUP | BLOCKED
- ``RetireResult``   — verdict + reasons returned by ``assess_retire``
- ``assess_retire(repo_path)`` — pure safety verdict that gates every destructive retire action
- ``on_default_branch(path)`` — read-only ``(ok, detail)`` default-branch preflight check
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import re
import shlex
import stat
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from .adapters import dolt_offline, userfile
from .modules.work.adapters.operator_files import switch_back_issue


def _clean_env() -> dict[str, str]:
    """Return the current environment without dir-pointing ``GIT_*`` variables.

    This must be constructed at the call site rather than at import time.  Callers may
    deliberately set ``HOME`` or ``XDG_CONFIG_HOME`` before asking safety to invoke ``bd``;
    retaining the import-time values would make the probe read a different Beads configuration
    from the caller.
    """
    # Git hooks export GIT_DIR / GIT_INDEX_FILE / GIT_WORK_TREE, which override -C.
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def format_bytes(nbytes: int) -> str:
    """Human-readable byte count (shared by survey and doctor)."""
    if nbytes < 1024:
        return f"{nbytes} B"
    if nbytes < 1024 * 1024:
        return f"{nbytes / 1024:.1f} KB"
    if nbytes < 1024 * 1024 * 1024:
        return f"{nbytes / (1024 * 1024):.1f} MB"
    return f"{nbytes / (1024 * 1024 * 1024):.1f} GB"


# Risk ranking for per-origin categories: higher = riskier (used by _worst_category).
_RISK: dict[str, int] = {
    "WIP_AND_AHEAD": 6,
    "PUSH_NEEDED": 5,
    "WIP_DIRTY": 4,
    "NO_UPSTREAM": 3,
    "READY": 2,
}


class Category(StrEnum):
    """Overall repo risk category, derived from the verify-safe.sh risk set.

    Default-fail (risk of losing work):
        NOT_A_REPO, NO_ORIGIN_*, PUSH_NEEDED, WIP_AND_AHEAD
    Strict-fail (work may still be recoverable, but unsafe to bulk-update):
        WIP_DIRTY, NO_UPSTREAM
    Safe:
        READY
    """

    READY = "READY"
    PUSH_NEEDED = "PUSH_NEEDED"
    WIP_DIRTY = "WIP_DIRTY"
    WIP_AND_AHEAD = "WIP_AND_AHEAD"
    NO_UPSTREAM = "NO_UPSTREAM"
    NO_ORIGIN_CLEAN = "NO_ORIGIN_CLEAN"
    NO_ORIGIN_DIRTY = "NO_ORIGIN_DIRTY"
    NO_ORIGIN_EMPTY = "NO_ORIGIN_EMPTY"
    NOT_A_REPO = "NOT_A_REPO"


@dataclass
class BranchInfo:
    """Per-branch status snapshot.

    ``dirty`` is True only for the currently checked-out branch; all other
    branches have ``dirty=False`` because they share no worktree state.
    """

    name: str
    ahead: int
    behind: int
    has_upstream: bool
    dirty: bool


# ``DoltRefInfo.reason`` marker distinguishing the *bd-local* origin of a ``"no-remote"``
# status (``_scan_bd_dolt_state``: bd's own store exists but has no configured Dolt remote —
# never touched ``refs/dolt/data`` as a git ref) from the *git-ref* origin (``_scan_dolt_ref``:
# a local ``refs/dolt/data`` ref genuinely exists and origin lacks a copy of it). The two are
# both real "no known backup" states, but only the git-ref one can honestly be described with
# "refs/dolt/data exists locally" — conflating them was bh-rzj2p (a false assertion, not a
# missing one, printed by ``assess_retire``).
_BD_LOCAL_NO_REMOTE_REASON = "bd-managed store has no configured Dolt remote"


# The third origin: a store inside the clone whose remotes could not be read.
_BD_UNREAD_REMOTE_REASON = "the remotes of the bd store could not be read"


def _bd_unprobed_remote_reason(payload: dict) -> str:
    """Explain why a configured bd remote has an unknown no-network status.

    Only call an engine embedded when bd positively identifies it as such.  Older bd
    payloads omit ``mode`` for owned and local-external stores, while shared-server
    payloads report ``external``; both need honest wording without guessing.
    """
    mode = payload.get("mode")
    if mode == "embedded":
        return "embedded engine — no read-only remote check ran"
    if mode == "external":
        return "external/shared-server engine — no read-only remote check ran"
    return "bd-managed store — no read-only remote check ran"


@dataclass
class DoltRefInfo:
    """Status of Beads' Dolt-backed issue state (BEAD-BACKENDS.md), separate from
    ``refs/heads/*`` and invisible to ``_scan_branches``.

    Two Dolt storage shapes exist, detected in this priority order by ``_scan_dolt_ref``:

    1. A backend that writes its data as git objects into the wrapping repo, on
       ``refs/dolt/data`` — e.g. a colima/docker-container Dolt setup.
    2. bd's embedded (in-process, no server) engine — the default/most common setup —
       whose noms-based database lives entirely at ``.beads/embeddeddolt``, outside the
       wrapping repo's ``.git``, so ``refs/dolt/data`` never exists for it (bh-fl26).

    ``status`` mirrors ``BranchInfo``'s ahead/behind vocabulary as a single label:
      - ``"absent"``    — no local ``refs/dolt/data`` ref AND this isn't a bd-managed
                          directory either (not a Dolt-backed hive at all, or its
                          refs/dolt/data state hasn't been pulled onto this clone yet)
      - ``"no-remote"`` — Dolt state exists locally (either shape) but there is no remote
                          copy to compare against — local Dolt state with no remote backup.
                          The two shapes reach this status through genuinely different
                          probes (shape 1: ``git ls-remote`` found no ``refs/dolt/data`` on
                          origin for a ref that DOES exist locally; shape 2: ``bd dolt
                          remote list`` reports no configured remote for bd's own local
                          store — which never touches ``refs/dolt/data`` as a git ref at
                          all). Callers that turn this into prose MUST NOT assume shape 1's
                          "refs/dolt/data exists locally" — check ``reason`` for
                          ``_BD_LOCAL_NO_REMOTE_REASON`` to tell them apart (see
                          ``assess_retire``).
      - ``"clean"``     — local sha == origin's ``refs/dolt/data`` sha (shape 1 only)
      - ``"ahead"``     — local commits not present on origin (would be lost on
                          retirement; shape 1 only)
      - ``"behind"``    — origin has commits not present locally (shape 1 only)
      - ``"diverged"``  — both ahead and behind (or the remote commit couldn't be diffed
                          locally without an implicit fetch — see ``_scan_dolt_ref``;
                          shape 1 only)
      - ``"unknown"``   — the Dolt state could not be verified: unreachable peer,
                          timeout, or unparseable status (see ``reason``) — or, on the
                          default no-network path, bd's embedded engine (shape 2) has a
                          remote configured but no read-only check ran. Callers should
                          treat this the same as ``"ahead"`` (needs a push attempt) and
                          trust ``bd dolt push``'s own idempotent success/failure —
                          never coerce ``"unknown"`` into in-sync.
    ``ahead`` / ``behind`` are commit counts when both sides were locally resolvable, 0
    otherwise (always 0 for ``"unknown"``, which by definition can't be counted).
    ``reason`` is a human-readable explanation for unverifiable/diverged states ("" when
    the status speaks for itself).
    """

    status: str
    ahead: int = 0
    behind: int = 0
    reason: str = ""


@dataclass
class ScanResult:
    """Full repo safety scan record returned by ``scan``."""

    category: Category
    has_origin: bool
    stash_count: int
    disk_bytes: int = 0
    branches: list[BranchInfo] = field(default_factory=list)
    worktrees: list[str] = field(default_factory=list)
    dolt_ref: DoltRefInfo = field(default_factory=lambda: DoltRefInfo(status="absent"))


# ---------------------------------------------------------------------------
# Internal git helpers
# ---------------------------------------------------------------------------


def _run(args: list[str], repo: str) -> tuple[int, str]:
    """Run ``git -C repo <args>``; return ``(returncode, stripped stdout)``."""
    result = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        env=_clean_env(),
    )
    return result.returncode, (result.stdout or "").strip()


def _parse_worktrees(porcelain: str) -> list[str]:
    """Extract linked-worktree paths from ``git worktree list --porcelain`` output.

    The first block is always the main worktree; return only the linked ones.
    """
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in porcelain.splitlines():
        if line.startswith("worktree ") and current:
            blocks.append(current)
            current = []
        current.append(line)
    if current:
        blocks.append(current)

    linked: list[str] = []
    for block in blocks[1:]:  # skip the main worktree (always first)
        for line in block:
            if line.startswith("worktree "):
                linked.append(line[len("worktree ") :].strip())
                break
    return linked


def _branch_category(branch: BranchInfo) -> str:
    """Derive a category name for a single branch (origin-present path only)."""
    if not branch.has_upstream:
        return "NO_UPSTREAM"
    if branch.dirty and branch.ahead > 0:
        return "WIP_AND_AHEAD"
    if branch.dirty:
        return "WIP_DIRTY"
    if branch.ahead > 0:
        return "PUSH_NEEDED"
    return "READY"


def _worst_category(branches: list[BranchInfo]) -> Category:
    """Return the highest-risk category across all branches."""
    if not branches:
        return Category.READY
    worst = "READY"
    for b in branches:
        cat = _branch_category(b)
        if _RISK.get(cat, 0) > _RISK.get(worst, 0):
            worst = cat
    return Category(worst)


def _measure_disk_usage(repo_path: str) -> int:
    """Measure a repository's disk usage in bytes: one os.walk over the whole repo root — working
    tree AND .git — summing each file's on-disk size. Unreadable files/dirs are skipped; returns 0
    when nothing is readable. (Walking .git directly is the accurate total; the old
    git-count-objects fast path only sized packed objects and needed a walk fallback anyway.)
    """
    repo_root = Path(repo_path).resolve()
    total_bytes = 0
    try:
        for root, _dirs, files in os.walk(repo_root):
            for f in files:
                try:
                    total_bytes += (Path(root) / f).stat().st_size
                except OSError:
                    pass
    except (OSError, PermissionError):
        pass
    return total_bytes


def _scan_branches(path: str) -> list[BranchInfo]:
    """Enumerate all local branches and collect per-branch info.

    Key extension over scan.sh: iterates ``refs/heads/`` instead of checking
    only HEAD. ``dirty`` is computed once for the current worktree and attached
    only to the checked-out branch; all others get ``dirty=False``.
    """
    # Current branch (empty string when HEAD is detached)
    rc, head = _run(["rev-parse", "--abbrev-ref", "HEAD"], path)
    current = head if rc == 0 and head != "HEAD" else ""

    # Worktree dirty state — only the checked-out branch can be dirty
    rc, status_out = _run(["status", "--porcelain"], path)
    is_dirty = rc == 0 and bool(status_out.strip())

    # All local branches + their upstream tracking refs in one call
    rc, ref_out = _run(
        ["for-each-ref", "--format=%(refname:short)\t%(upstream:short)", "refs/heads/"],
        path,
    )
    if rc != 0 or not ref_out.strip():
        return []

    infos: list[BranchInfo] = []
    for line in ref_out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 1)
        name = parts[0].strip()
        upstream = parts[1].strip() if len(parts) > 1 else ""
        has_upstream = bool(upstream)

        ahead = behind = 0
        if has_upstream:
            # --left-right --count: output is "<behind>\t<ahead>"
            # (upstream is the "left" side of the symmetric-difference range)
            rc2, ab = _run(
                ["rev-list", "--left-right", "--count", f"{upstream}...{name}"],
                path,
            )
            if rc2 == 0:
                ab_parts = ab.split()
                if len(ab_parts) == 2:
                    try:
                        behind = int(ab_parts[0])
                        ahead = int(ab_parts[1])
                    except ValueError:
                        pass

        infos.append(
            BranchInfo(
                name=name,
                ahead=ahead,
                behind=behind,
                has_upstream=has_upstream,
                dirty=is_dirty and name == current,
            )
        )
    return infos


def _bd_dolt_status_payload(path: str) -> dict | None:
    """The parsed ``bd dolt status --json`` object for *path*, or ``None`` when bd genuinely
    COULD NOT BE ASKED: not installed, timed out, non-zero exit, or output that doesn't parse
    as a JSON object.

    This is the one live probe of bd's process boundary, shared by ``_bd_dolt_mode`` (which
    key happens to live in the payload) and ``_scan_bd_dolt_state`` (which only needs to know
    bd answered at all). Splitting it out matters (bh-594t): bd's owned and local-external
    modes omit the ``"mode"`` key entirely from an otherwise perfectly valid response
    (bh-u562.1 finding 9) — a directory bd answered for is NOT "bd could not be asked", even
    when that answer is missing a key some caller wanted. Callers that need "bd could be
    asked at all" (a bd-managed store exists and is queryable) should check ``is None`` on
    THIS function's return, never on ``_bd_dolt_mode``'s — the latter conflates "couldn't ask"
    with "asked, got an answer without a mode key" into the same ``None``.

    Read-only: ``bd dolt status`` reports the engine's current state without mutating
    anything. Only called when ``.beads/`` already exists (see ``_scan_bd_dolt_state``), so
    a plain non-bd git repo never pays for a subprocess spawn here.

    ``bd-seam-justified``: safety deliberately bypasses bh's child-environment constructor
    and engine/config graph. Its scrubbed ``_clean_env`` is the security boundary documented
    in :mod:`beadhive.run`; routing this probe through the normal seam would put resolved
    ``GIT_*`` values back into an environment whose purpose is to exclude them.
    """
    try:
        result = subprocess.run(
            ["bd", "-C", path, "dolt", "status", "--json"],
            capture_output=True,
            text=True,
            env=_clean_env(),
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _bd_dolt_mode(path: str) -> str | None:
    """bd's own reported Dolt engine mode for *path* (e.g. ``"embedded"``), or ``None`` when
    bd couldn't be asked at all, OR it answered but that answer omits the ``"mode"`` key —
    bd's owned and local-external modes both do (bh-u562.1 finding 9). Those are DIFFERENT
    facts folded into the same ``None`` on purpose, because this function's only job is "the
    mode string, if bd happened to report one" — a caller that instead needs "is there a
    bd-managed store here at all" must use ``_bd_dolt_status_payload`` directly (see its
    docstring), not treat this function's ``None`` as that answer.
    """
    data = _bd_dolt_status_payload(path)
    if data is None:
        return None
    mode = data.get("mode")
    return mode if isinstance(mode, str) and mode else None


def _bd_has_dolt_remote(path: str) -> bool:
    """True iff bd reports at least one configured Dolt remote for *path*.

    Read-only: ``bd dolt remote list`` inspects local remote configuration only.
    ``bd-seam-justified`` for the same scrubbed-environment security boundary as
    :func:`_bd_dolt_status_payload`.
    """
    try:
        result = subprocess.run(
            ["bd", "-C", path, "dolt", "remote", "list", "--json"],
            capture_output=True,
            text=True,
            env=_clean_env(),
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    try:
        remotes = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(remotes, list) and len(remotes) > 0


def _dolt_ref_from_federation(fs) -> DoltRefInfo:
    """Map an ``engine.FederationStatus`` onto the ``DoltRefInfo`` vocabulary.
    (*fs* is untyped here because ``engine`` is only imported lazily on the fetch path.)

    The single place the two vocabularies meet — sync_remote/doctor/metadata all inherit
    this mapping through ``scan()``. A single peer is expected: prefer the peer named
    ``"origin"``, else the first. UNKNOWN is first-class and never coerced into in-sync —
    an unreachable peer's 0/0 counts are not trustworthy.
    """
    if not fs.ok:
        if fs.error == "timeout":
            return DoltRefInfo(status="unknown", reason="federation status timed out")
        if fs.error == "parse-error":
            return DoltRefInfo(status="unknown", reason="unparseable federation status")
        # exec failure / non-zero exit — not a federation-capable bd project here at all
        return DoltRefInfo(status="absent", reason=fs.error)
    if not fs.peers:
        return DoltRefInfo(status="no-remote")
    peer = next((p for p in fs.peers if p.peer == "origin"), fs.peers[0])
    if not peer.reachable:
        return DoltRefInfo(status="unknown", reason=peer.reach_error or "peer unreachable")
    if peer.ahead > 0 and peer.behind > 0:
        return DoltRefInfo(status="diverged", ahead=peer.ahead, behind=peer.behind)
    if peer.has_conflicts:
        return DoltRefInfo(
            status="diverged",
            ahead=peer.ahead,
            behind=peer.behind,
            reason="conflicts pending (bd federation sync)",
        )
    if peer.ahead > 0:
        return DoltRefInfo(status="ahead", ahead=peer.ahead)
    if peer.behind > 0:
        return DoltRefInfo(status="behind", behind=peer.behind)
    return DoltRefInfo(status="clean")


def _scan_bd_dolt_state(path: str, *, fetch: bool = False) -> DoltRefInfo:
    """Detect bd's own (non-git-ref) Dolt state — the embedded/local-server engine's
    default, which stores its database entirely outside the wrapping git repo
    (``.beads/embeddeddolt``), invisible to ``refs/dolt/data`` / ``_scan_branches`` (bh-fl26).

    bd exposes no read-only "peek the remote commit" primitive (no ``bd dolt fetch``), so
    this cannot predict ahead/behind counts the way the ``refs/dolt/data`` path does —
    that would require an implicit fetch or push. Instead it asks bd directly what it knows
    locally:
      - no ``.beads/`` directory at all, or ``bd`` genuinely couldn't be asked (not
        installed, timed out, errored, or answered with something that isn't a JSON
        object), or the embedded engine answered but ``data_dir_exists`` is ``false``
        (a ``.beads/`` scaffold exists — e.g. cloned from git — but no local database was
        ever created)                                                — ``"absent"``
        (nothing local to lose; nothing further to check)
      - bd-managed, database exists, no Dolt remote configured        — ``"no-remote"``
        (with ``reason=_BD_LOCAL_NO_REMOTE_REASON``, so ``assess_retire`` never describes
        this as "refs/dolt/data exists locally" — no such git ref exists on this path)
      - bd-managed with a Dolt remote configured                     — ``"unknown"`` (push
        status can't be verified without mutating; ``bd dolt push`` is idempotent, so
        callers should just attempt it and trust its own success/failure)

    Gates on ``_bd_dolt_status_payload`` — NOT ``_bd_dolt_mode`` — for that "absent" check
    (bh-594t). bd's owned and local-external modes answer with a valid payload that simply
    omits the ``"mode"`` key (bh-u562.1 finding 9); reusing ``_bd_dolt_mode``'s ``None`` here
    used to fold those two genuinely bd-managed modes into "absent" — indistinguishable from
    "not a bd hive at all" — which silently dropped their real unpushed state from every
    caller's tally (``bh doctor`` among them). "bd could not be asked" and "bd answered in a
    shape without a mode key" are different facts; only the first may yield "absent" here.

    With ``fetch=True`` (opt-in, pays for a real network fetch) the ``bd federation
    status`` primitive is consulted instead, yielding real ahead/behind counts — see
    ``_dolt_ref_from_federation``.
    """
    if not (Path(path) / ".beads").is_dir():
        return DoltRefInfo(status="absent")

    if fetch:
        from . import engine  # lazy: the default (fetch=False) path stays stdlib-only

        return _dolt_ref_from_federation(engine.get_engine().federation_status(path))

    payload = _bd_dolt_status_payload(path)
    if payload is None:
        return DoltRefInfo(status="absent")

    # bh-rzj2p: the embedded engine's payload distinguishes "this project WOULD use the
    # embedded engine" from "a local database has actually been created on disk" via
    # data_dir_exists (measured on a real clone that came from git — .beads/config.yaml
    # etc. tracked and checked out — but was never bd-bootstrapped: `bd dolt status --json`
    # answers cleanly with data_dir_exists: false rather than erroring). No database on
    # disk means there is NOTHING local to lose, independent of what `bd dolt remote list`
    # says — and that command itself errors "no beads database found" against a store that
    # was never created, which the has-a-remote check below would silently read as "no
    # remote configured" (implying real local state with nowhere to push, when there is no
    # local state at all). Only "embedded" carries this key (bh-u562.1 finding 9: owned/
    # shared/local-external don't), so this can never misfire on those three shapes.
    if payload.get("data_dir_exists") is False:
        return DoltRefInfo(status="absent")

    # A store inside the clone is read from its files: asking bd would start a server there.
    clone = Path(path)
    if any((clone / folder).is_dir() for folder in dolt_offline.STORES):
        remote = dolt_offline.has_remote(clone)
    else:
        remote = _bd_has_dolt_remote(path)
    if remote is None:
        return DoltRefInfo(status="unknown", reason=_BD_UNREAD_REMOTE_REASON)
    if remote:
        return DoltRefInfo(status="unknown", reason=_bd_unprobed_remote_reason(payload))
    return DoltRefInfo(status="no-remote", reason=_BD_LOCAL_NO_REMOTE_REASON)


def _scan_dolt_ref(
    path: str, has_origin: bool, *, fetch: bool = False, bd_probe: bool = True
) -> DoltRefInfo:
    """Compare local ``refs/dolt/data`` to origin's copy — the durability signal for Beads'
    Dolt-backed issue state (BEAD-BACKENDS.md), which lives outside ``refs/heads/*`` and so
    is invisible to ``_scan_branches``.

    Unlike a local branch, ``refs/dolt/data`` carries no upstream tracking config to read, so
    the remote side is resolved with ``git ls-remote`` — the same probe
    ``onboard._origin_has_dolt_data`` already uses to detect a hive's Dolt state on origin.
    Ahead/behind counts are then derived with the same ``rev-list --left-right --count``
    technique ``_scan_branches`` uses for ordinary branches, but only when the remote commit
    is already a local object — a read-only scan must never trigger an implicit fetch.

    When ``refs/dolt/data`` doesn't exist at all, this falls through to
    ``_scan_bd_dolt_state`` — bd's embedded/local engine (the default backend, bh-fl26)
    never writes that ref, so its state would otherwise silently report ``"absent"``
    (mistaken for "not a Dolt-backed hive") regardless of real unpushed state.
    """
    rc, local_sha = _run(["rev-parse", "--verify", "--quiet", "refs/dolt/data"], path)
    if rc != 0 or not local_sha:
        return _scan_bd_dolt_state(path, fetch=fetch) if bd_probe else DoltRefInfo("absent")

    if not has_origin:
        return DoltRefInfo(status="no-remote")

    rc, remote_out = _run(["ls-remote", "origin", "refs/dolt/data"], path)
    remote_sha = remote_out.split()[0] if rc == 0 and remote_out.strip() else ""
    if not remote_sha:
        return DoltRefInfo(status="no-remote")

    if remote_sha == local_sha:
        return DoltRefInfo(status="clean")

    rc, _ = _run(["cat-file", "-e", f"{remote_sha}^{{commit}}"], path)
    if rc != 0:
        # The remote's commit isn't locally resolvable (never fetched) — we know the two
        # sides differ (the ls-remote shas don't match) but not by how much, and a read-only
        # scan must never pay for a fetch to find out (bh-ummb9.3: even `git fetch --dry-run`
        # transfers the pack to negotiate, measured — there is no free way to get exact
        # counts here). This used to fall back to `bd federation status` when `fetch=True`,
        # but federation peers are a DIFFERENT mechanism (bh-ummb9 epic design) that happens
        # to duplicate this same git+ssh dolt remote on this fleet, not a lower-cost way to
        # read it — and it fails outright on the still-open peer-credentials defect
        # (bh-q5i2i), silently downgrading a known "diverged" into an opaque "unknown".
        # Report the honest, git-native divergence instead, independent of `fetch`.
        return DoltRefInfo(status="diverged")

    rc, ab = _run(
        ["rev-list", "--left-right", "--count", f"{remote_sha}...refs/dolt/data"],
        path,
    )
    ahead = behind = 0
    if rc == 0:
        ab_parts = ab.split()
        if len(ab_parts) == 2:
            try:
                behind = int(ab_parts[0])
                ahead = int(ab_parts[1])
            except ValueError:
                pass

    if ahead and behind:
        status = "diverged"
    elif ahead:
        status = "ahead"
    elif behind:
        status = "behind"
    else:
        status = "clean"
    return DoltRefInfo(status=status, ahead=ahead, behind=behind)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def store_dolt_state(target, *, fetch: bool = False) -> DoltRefInfo:
    """The Dolt durability state of one resolved store (``store_target.StoreTarget``).

    Git-ref safety checks apply ONLY to stores whose transport rides the code origin's
    ``refs/dolt/data`` (``git-ref``: the legacy store, or a store naming ``git-origin``). A store
    on an HQ remote descriptor (S3 and friends, bh-b1scz) has no Git ref to compare and no read-only
    ahead/behind proof from here, so it reports ``"unknown"`` with the reason — never
    ``"clean"`` (docs/design/two-store-scope-adr.md section 9). A store with no remote at all is
    ``"no-remote"``. A detached store is scanned at its own root, not the code checkout."""
    # Transport labels are store_target.TRANSPORT_* — compared by value so this module stays
    # free of an import edge into the store seam (safety sits below registry).
    if target.transport == "descriptor":
        return DoltRefInfo(
            status="unknown",
            reason=(
                f"store remote is HQ descriptor {target.remote!r}: no Git ref to compare and "
                "no read-only ahead/behind proof for a non-Git transport; the epoch fence is "
                "advisory for it (bh-tfapu)"
            ),
        )
    if target.transport == "none" and target.detached:
        return DoltRefInfo(status="no-remote", reason="detached store has no remote configured")
    path = str(Path(target.store_root if target.detached else target.repo_dir).resolve())
    rc, origin_url = _run(["remote", "get-url", "origin"], path)
    return _scan_dolt_ref(path, rc == 0 and bool(origin_url), fetch=fetch)


def scan(repo_path: str | Path, *, fetch: bool = False, bd_probe: bool = True) -> ScanResult:
    """Scan a git repository and return a structured safety record.

    Extends scan.sh by inspecting ALL local branches (not just HEAD).
    Derives an overall ``Category`` from the verify-safe.sh risk set.

    Parameters
    ----------
    repo_path:
        Path to the repository root (or any path inside a git worktree).
    fetch:
        Opt-in: consult ``bd federation status`` (a real network fetch) for the Dolt
        state, yielding verified ahead/behind counts. The default ``False`` keeps
        today's read-only, no-network scan byte-for-byte unchanged.
    bd_probe:
        ``False`` never runs bd: it may start a server inside the repository.

    Returns
    -------
    ScanResult
        ``category``     — overall risk category (see ``Category`` for the full set)
        ``has_origin``   — True iff a remote named ``origin`` is configured
        ``stash_count``  — number of stash entries
        ``disk_bytes``   — total disk usage in bytes (working tree + .git)
        ``branches``     — per-branch info for every local branch
        ``worktrees``    — paths of every linked (non-main) worktree
        ``dolt_ref``     — Beads' Dolt state: ``refs/dolt/data`` ahead/behind/no-remote status
                          for a git-ref-backed backend, or (bh-fl26) bd's embedded/local
                          engine's own absent/no-remote/unknown status — see ``DoltRefInfo``
    """
    path = str(Path(repo_path).resolve())

    # Gate 1: is it a git repo at all?
    rc, _ = _run(["rev-parse", "--git-dir"], path)
    if rc != 0:
        disk_bytes = _measure_disk_usage(path)
        return ScanResult(
            category=Category.NOT_A_REPO,
            has_origin=False,
            stash_count=0,
            disk_bytes=disk_bytes,
        )

    # Origin presence
    rc, origin_url = _run(["remote", "get-url", "origin"], path)
    has_origin = rc == 0 and bool(origin_url)

    # Commit count (HEAD is absent in a brand-new empty repo)
    rc, count_str = _run(["rev-list", "--count", "HEAD"], path)
    commit_count = int(count_str) if rc == 0 and count_str.isdigit() else 0

    # Stash count
    rc, stash_out = _run(["stash", "list"], path)
    stash_count = len([ln for ln in stash_out.splitlines() if ln.strip()]) if rc == 0 else 0

    # Linked worktrees
    rc, wt_out = _run(["worktree", "list", "--porcelain"], path)
    worktrees = _parse_worktrees(wt_out) if rc == 0 else []

    # Measure disk usage
    disk_bytes = _measure_disk_usage(path)

    # No-origin path — mirrors scan.sh classify() for the no-remote case
    if not has_origin:
        rc, status_out = _run(["status", "--porcelain"], path)
        is_dirty = rc == 0 and bool(status_out.strip())

        if commit_count == 0:
            cat = Category.NO_ORIGIN_EMPTY
        elif is_dirty:
            cat = Category.NO_ORIGIN_DIRTY
        else:
            cat = Category.NO_ORIGIN_CLEAN

        branches = _scan_branches(path)
        return ScanResult(
            category=cat,
            has_origin=False,
            stash_count=stash_count,
            disk_bytes=disk_bytes,
            branches=branches,
            worktrees=worktrees,
            dolt_ref=_scan_dolt_ref(path, has_origin=False, fetch=fetch, bd_probe=bd_probe),
        )

    # Has origin: derive category from all local branches
    branches = _scan_branches(path)
    cat = _worst_category(branches)

    return ScanResult(
        category=cat,
        has_origin=True,
        stash_count=stash_count,
        disk_bytes=disk_bytes,
        branches=branches,
        worktrees=worktrees,
        dolt_ref=_scan_dolt_ref(path, has_origin=True, fetch=fetch, bd_probe=bd_probe),
    )


# ---------------------------------------------------------------------------
# Difficulty scoring
# ---------------------------------------------------------------------------

# Maturity thresholds (commit count)
MATURITY_EASY_COMMITS: int = 50  # >= this many commits → mature (easy signal)
MATURITY_HARD_COMMITS: int = 5  # < this many commits → immature (hard signal)

# Maturity thresholds (last-commit recency, in days)
MATURITY_RECENT_DAYS: float = 90.0  # <= this many days → recently active (easy signal)
MATURITY_STALE_DAYS: float = 365.0  # >= this many days → stale/abandoned (hard signal)

# Hive-state artifacts: paths whose dirtiness is AGF bookkeeping, not repo risk.
# A fresh onboard (`ws hive init` / stealth `bd` setup) leaves exactly this residue
# (untracked .claude/settings.json + managed CLAUDE.md; churning .beads/*.jsonl
# ledgers), so counting it as a dirty-tree hard signal flipped repos EASY→HARD the
# moment they registered. Difficulty discounts dirt made up solely of these paths.
_HIVE_STATE_PREFIXES: tuple[str, ...] = (".beads/", ".claude/")
_HIVE_STATE_FILES: frozenset[str] = frozenset({"CLAUDE.md", "AGENTS.md"})

# Dirty categories → what the category would be without the working-tree dirt.
_HIVE_DIRT_DOWNGRADE: dict[Category, Category] = {
    Category.WIP_DIRTY: Category.READY,
    Category.WIP_AND_AHEAD: Category.PUSH_NEEDED,
    Category.NO_ORIGIN_DIRTY: Category.NO_ORIGIN_CLEAN,
}


def _is_hive_state_path(path: str) -> bool:
    """True when *path* (relative to the repo root) is a hive-state artifact."""
    return path in _HIVE_STATE_FILES or path.startswith(_HIVE_STATE_PREFIXES)


def _non_hive_dirty_paths(repo_path: str) -> list[str] | None:
    """Dirty working-tree paths excluding hive-state artifacts (None on git failure).

    Parses NUL-separated ``git status --porcelain=v1 -z`` (unquoted paths; can't
    use ``_run``, which strips the status-code whitespace off the first entry).
    For renames/copies both sides must be hive-state for the entry to be discounted.
    """
    result = subprocess.run(
        ["git", "-C", repo_path, "status", "--porcelain=v1", "-z"],
        capture_output=True,
        text=True,
        env=_clean_env(),
    )
    if result.returncode != 0:
        return None
    real_dirt: list[str] = []
    tokens = result.stdout.split("\0")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:  # "XY " + at least a 1-char path
            continue
        code, path = entry[:2], entry[3:]
        paths = [path]
        if code[0] in "RC" and i < len(tokens) and tokens[i]:
            paths.append(tokens[i])  # rename/copy source is the next NUL token
            i += 1
        if not all(_is_hive_state_path(p) for p in paths):
            real_dirt.append(path)
    return real_dirt


# ---- the user's own `.beads` changes (bh-5kbyhv) ------------------------------
# In a repo that tracks files under `.beads`, onboarding restores them and removes untracked ones
# when it clones or cleans up a failed store, so it starts only when nothing there is uncommitted.
# (With nothing tracked, it removes only what it added.) What a run itself leaves uncommitted is
# noted under `.git`, by content, so a second try is not refused over bh's own files.

_NOTE = "bh-onboard-left.json"
#: What a store setup rewrites in checked-out scaffolding: put back after it, and never to be
#: committed as a run cut short leaves them (config.yaml then names the internal remote).
SETUP_REWRITES = (".beads/config.yaml", ".beads/metadata.json", ".beads/.gitignore")
# bd's own runtime state, beside what ``precious`` lists. Never .env or .beads-credential-key.
_RUNTIME = re.compile(
    r"\.beads/("
    r"(push-state|sync-state|http_target|http_local_metadata)\.json|last_pull"
    r"|dolt-backup[^/]*\.json|(export-state|backup|dolt)/.*"
    # a server bd started here: bd 1.3.4 does it for a read, during our own preflight
    r"|dolt-server[^/]*)\Z"
)
# bd rewrites these from its store after writes; `hub-sync` itself dirties a tracked copy.
_EXPORTS = (".beads/issues.jsonl", ".beads/interactions.jsonl")


def _beads_git(base: Path, *args: str) -> str | None:
    res = subprocess.run(  # noqa: S603
        ["git", "--no-optional-locks", "-C", str(base), *args],  # noqa: S607
        capture_output=True,
        text=True,
        errors="surrogateescape",  # a file name need not be valid UTF-8
        env=_clean_env(),
    )
    return res.stdout if res.returncode == 0 else None


def git_paths(base: Path, *args: str) -> list[str]:
    """The paths a ``git ... -z`` query names, whatever bytes they hold."""
    return [p for p in (_beads_git(base, *args) or "").split("\0") if p]


def _rewritten() -> frozenset[str]:
    """bd's runtime files under ``.beads``, as ``precious`` knows them."""
    from .precious import PURGE_REWRITTEN

    kept = {".beads/.gitignore", ".beads/README.md"}  # a team's to edit
    return frozenset(p for p in PURGE_REWRITTEN if p.startswith(".beads/")) - kept


def _digest(path: Path) -> str:
    if path.is_symlink():
        return f"link:{os.readlink(path)}"
    if not path.is_file():
        return "not a file"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dirty_beads(base: Path, jsonl_is_source: bool) -> dict[str, str]:
    """``{path: digest}`` of every uncommitted or untracked path under ``.beads``."""
    out = _beads_git(
        base, "status", "--porcelain=v1", "-z", "--no-renames", "-uall", "--", ".beads"
    )  # fmt: skip
    paths = [entry[3:] for entry in (out or "").split("\0") if len(entry) > 3]
    # Nothing to lose in a deleted path, in what bh or bd writes again, or in our own leftovers.
    rewritten = _rewritten()
    paths = [
        p
        for p in paths
        if os.path.lexists(base / p)
        and p not in rewritten
        and not _RUNTIME.match(p)
        and not userfile.is_temporary(os.path.basename(p))
    ]
    if not jsonl_is_source:
        paths = [p for p in paths if p not in _EXPORTS]
    return {p: _digest(base / p) for p in paths}


def _note_path(base: Path) -> Path | None:
    out = (_beads_git(base, "rev-parse", "--git-path", _NOTE) or "").strip()
    return base / out if out else None


def _noted(base: Path) -> dict:
    note = _note_path(base)
    try:
        data = json.loads(note.read_text()) if note else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def uncommitted_beads(base: Path, *, jsonl_is_source: bool) -> list[str]:
    """The ``.beads`` paths holding changes that are not an earlier onboarding's own."""
    if not _beads_git(base, "ls-files", "--", ".beads"):
        return []
    dirty = _dirty_beads(base, jsonl_is_source)
    if not dirty:
        return []
    noted = _noted(base)
    return sorted(
        path.encode("utf-8", "backslashreplace").decode()  # for showing
        for path, digest in dirty.items()
        if noted.get(path) != digest
    )


def note_beads_leftovers(base: Path, *, jsonl_is_source: bool) -> None:
    """After a run that started with nothing of the user's uncommitted: note what it left."""
    note = _note_path(base)
    if note is None:
        return
    left = _dirty_beads(base, jsonl_is_source)
    if left:
        userfile.write_text(note, json.dumps(left, sort_keys=True) + "\n")
    else:
        note.unlink(missing_ok=True)


@dataclass
class DifficultyResult:
    """Onboarding difficulty verdict for a repository.

    ``verdict``  — ``"easy"`` | ``"medium"`` | ``"hard"`` | ``"not-a-candidate"``
    ``reasons``  — ordered list of human-readable signal descriptions
    """

    verdict: str
    reasons: list[str] = field(default_factory=list)


def _maturity_commit_count(repo_path: str) -> int:
    """Return total commit count reachable from HEAD (0 for empty/non-repo)."""
    rc, out = _run(["rev-list", "--count", "HEAD"], repo_path)
    return int(out) if rc == 0 and out.strip().isdigit() else 0


def _last_commit_age_days(repo_path: str) -> float:
    """Return age of the most-recent commit in fractional days (inf when absent).

    Uses git's ``%ct`` (committer date, Unix timestamp) so the result is
    timezone-independent and matches what ``git log`` shows.
    """
    rc, out = _run(["log", "-1", "--format=%ct"], repo_path)
    if rc != 0 or not out.strip():
        return float("inf")
    try:
        commit_ts = int(out.strip())
        return (time.time() - commit_ts) / 86400.0
    except ValueError:
        return float("inf")


def last_commit_age_days(repo_path: str | Path) -> float:
    """Return age of the most-recent commit in fractional days (inf when absent).

    Public entry point around the internal ``_last_commit_age_days`` helper,
    accepting both ``str`` and ``Path`` inputs.  Returns ``inf`` for empty
    repos and non-git directories.
    """
    return _last_commit_age_days(str(Path(repo_path).resolve()))


# ---------------------------------------------------------------------------
# Retire safety verdict
# ---------------------------------------------------------------------------


class RetireVerdict(StrEnum):
    """Retirement safety verdict.

    ``SAFE``         — every branch is pushed, the tree is clean, no stashes, origin present.
    ``NEEDS_BACKUP`` — work exists that would be lost on deletion; back up before retiring.
    ``BLOCKED``      — structural error (not a repo, no origin + no commits); cannot proceed.
    """

    SAFE = "SAFE"
    NEEDS_BACKUP = "NEEDS_BACKUP"
    BLOCKED = "BLOCKED"


@dataclass
class RetireResult:
    """Retirement safety verdict with per-item reasons.

    ``verdict``  — ``SAFE`` | ``NEEDS_BACKUP`` | ``BLOCKED``
    ``reasons``  — ordered list of human-readable explanations (empty when ``SAFE``)
    """

    verdict: RetireVerdict
    reasons: list[str] = field(default_factory=list)


# Ranking for verdict escalation (higher value = more severe).
_RETIRE_RANK: dict[RetireVerdict, int] = {
    RetireVerdict.SAFE: 0,
    RetireVerdict.NEEDS_BACKUP: 1,
    RetireVerdict.BLOCKED: 2,
}


#: Refs the remote-tracking rule does not ask about: the remote's own, what is judged elsewhere
#: (stashes, Beads' Dolt state) and bh's bookkeeping.
_NOT_WORK_REFS = (
    "refs/remotes/",
    "refs/prefetch/",  # `git maintenance` puts fetched copies here
    "refs/stash",
    "refs/dolt/",
    "refs/bh/",
    "refs/bh-validate-prune/",
)


def _commits_off_remotes(path: str, tip: str) -> int:
    rc, count = _run(
        ["--no-replace-objects", "rev-list", "--count", tip, "--not", "--remotes"], path
    )
    if rc != 0 or not count.isdigit():
        raise OSError("git rev-list failed")
    return int(count)


def _refs_off_remotes(path: str) -> list[str]:
    """One reason for each ref, other than a branch, that reaches commits no remote-tracking ref
    does, or holds something that is not a commit.  Local data only."""
    rc, listed = _run(["for-each-ref", "--format=%(refname)"], path)
    rc_all, unpushed = _run(
        ["--no-replace-objects", "rev-list", "--all", "--not", "--remotes"], path
    )
    if rc != 0 or rc_all != 0:
        return ["its refs could not be read"]
    absent = set(unpushed.split())
    reasons: list[str] = []
    for ref in listed.splitlines():
        if ref.startswith((*_NOT_WORK_REFS, "refs/heads/")):
            continue
        what = f"tag '{ref[10:]}'" if ref.startswith("refs/tags/") else f"ref '{ref}'"
        rc, commit = _run(
            ["--no-replace-objects", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], path
        )
        if rc != 0:
            reasons.append(f"{what} holds an object that no remote branch can be shown to have")
        elif commit in absent:
            count = _commits_off_remotes(path, commit)
            reasons.append(f"{what} reaches {count} commit(s) on no remote branch")
    return reasons


def _heads_off_remotes(path: str, own_branch: Callable[[str], bool]) -> list[str]:
    """One reason for each branch, and each detached ``HEAD`` of the clone or of a linked
    worktree, that reaches commits no remote-tracking ref does."""
    rc, listed = _run(
        ["for-each-ref", "--format=%(objectname) %(refname:lstrip=2)", "refs/heads/"], path
    )
    rc_wt, worktrees = _run(["worktree", "list", "--porcelain"], path)
    rc_all, unpushed = _run(
        ["--no-replace-objects", "rev-list", "--all", "--not", "--remotes"], path
    )
    if rc != 0 or rc_wt != 0 or rc_all != 0:
        return ["its branches could not be read"]
    absent = set(unpushed.split())
    reasons = []
    for line in listed.splitlines():
        tip, _, name = line.partition(" ")
        if tip in absent and not own_branch(name):
            count = _commits_off_remotes(path, tip)
            reasons.append(f"branch '{name}' has {count} commit(s) on no remote branch")
    for block in worktrees.split("\n\n"):
        lines = dict(line.partition(" ")[::2] for line in block.splitlines())
        if "detached" not in lines or not lines.get("HEAD", "").strip("0"):
            continue
        if count := _commits_off_remotes(path, lines["HEAD"]):
            reasons.append(
                f"the detached HEAD of {lines.get('worktree', '?')} has {count} commit(s) "
                "on no remote branch"
            )
    return reasons


def _way_past_refs(path: str) -> str:
    """What to do about the refs ``--backup`` leaves alone, when they are among the risks."""
    if not _refs_off_remotes(path):
        return ""
    return (
        ". --backup does not push tags or other refs, and a pushed tag alone is not enough: put "
        f"each on a branch of the remote (`git -C {shlex.quote(path)} push origin "
        "<ref>:refs/heads/keep/<name>`). Or run without --backup and with --confirm: the clone "
        "is then archived with these refs in it, and they go only if it is deleted (--purge, or "
        "`bh hive archive prune --discard` later). --confirm also waives the dirty-worktree and "
        "BLOCKED gates"
    )


#: Where bh keeps copies of work: with its safety branches, the refs that never hold anything.
_COPY_REFS = ("refs/bh/backup/", "refs/bh/release-recovery/", "refs/bh/release-recovery-staged/")


def goes_unasked(path: str, own_branch: Callable[[str], bool]) -> list[str]:
    """What a delete of the clone at *path* takes although ``assess_retire(unique_only=True)``
    does not hold it, one line for each kind, for the caller to say.  Raises when git fails."""
    rc, listed = _run(["for-each-ref", "--format=%(objecttype) %(refname)"], path)
    rc_all, unpushed = _run(
        ["--no-replace-objects", "rev-list", "--all", "--not", "--remotes"], path
    )
    if rc != 0 or rc_all != 0:
        raise OSError("git could not list the refs")
    absent = set(unpushed.split())
    annotated, copies = 0, []
    for line in listed.splitlines():
        kind, _, ref = line.partition(" ")
        rc, commit = _run(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], path)
        if ref.startswith(_COPY_REFS) or (
            ref.startswith("refs/heads/") and own_branch(ref.removeprefix("refs/heads/"))
        ):
            copies.append((ref, commit if rc == 0 else ""))
        elif kind == "tag" and ref.startswith("refs/tags/") and rc == 0 and commit not in absent:
            annotated += 1
    notes = []
    if annotated:
        notes.append(
            f"{annotated} annotated tag(s) cannot be compared with the remote offline; "
            "their messages go with the archive"
        )
    others = [f"--exclude={ref}" for ref, _commit in copies]
    only = []
    for ref, commit in copies:
        if commit not in absent:
            continue
        rc, count = _run(
            ["rev-list", "--count", commit, "--not", "--remotes", *others, "--all"], path
        )
        if rc != 0 or not count.isdigit():
            raise OSError("git rev-list failed")
        if int(count):
            only.append(f"{ref.removeprefix('refs/heads/')} ({count} commit(s))")
    if only:
        notes.append(f"only in a copy bh made, and going with the archive: {', '.join(only)}")
    return notes


def _index_on_disk(folder: Path, where: list[str], names: set[bytes]) -> set[bytes]:
    """Those of *names* whose index entry is what *folder* has on disk: the same bytes and kind,
    whatever the file's times say.  No filter from the clone's config is run."""

    def git(*args, data: bytes | None = None) -> bytes:
        result = subprocess.run(
            ["git", *where, *args], input=data, capture_output=True, env=_clean_env()
        )
        if result.returncode != 0:
            raise OSError("git could not read a worktree's index")
        return result.stdout

    entries: dict[bytes, list[tuple[bytes, bytes]]] = {}
    for record in git("ls-files", "--stage", "-z").split(b"\0"):
        meta, _, name = record.partition(b"\t")
        if name in names:
            mode, sha, _stage = meta.split()
            entries.setdefault(name, []).append((mode, sha))
    modes = _run([*where, "config", "--bool", "core.filemode"], str(folder))[1] != "false"
    same = set()
    for name, found in entries.items():
        if len(found) != 1:
            continue  # a conflict: its stages are only in the index
        [(mode, sha)] = found
        file = os.path.join(os.fsencode(folder), name)
        try:
            state = os.lstat(file)
        except FileNotFoundError:
            continue
        if mode == b"120000" and stat.S_ISLNK(state.st_mode):
            on_disk = git("hash-object", "--no-filters", "--stdin", data=os.readlink(file))
        elif mode in (b"100644", b"100755") and stat.S_ISREG(state.st_mode):
            if modes and bool(state.st_mode & stat.S_IXUSR) != (mode == b"100755"):
                continue
            on_disk = git("hash-object", "--no-filters", "--", file)
        else:
            continue
        if on_disk.strip() == sha:
            same.add(name)
    return same


def _staged_only(path: str) -> list[str]:
    """One line for each linked worktree outside the clone whose index, kept in the clone, holds
    a version of a file that is not on its disk.  Raises when git fails."""
    rc, common = _run(["rev-parse", "--path-format=absolute", "--git-common-dir"], path)
    if rc != 0:
        raise OSError("git could not find the worktree records")
    records = Path(common) / "worktrees"
    reasons = []
    for record in sorted(records.iterdir()) if records.is_dir() else []:
        try:
            pointer = Path((record / "gitdir").read_text(encoding="utf-8").rstrip("\n"))
        except (OSError, UnicodeError) as exc:
            raise OSError("a worktree record could not be read") from exc
        folder = (record / pointer).parent
        if not os.path.lexists(folder / pointer.name):
            continue  # its folder is gone: the record's own check names it
        where = ["-c", "core.fsmonitor=false", f"--git-dir={record}", f"--work-tree={folder}"]
        changed = []
        for query in (["diff-index", "--cached", "HEAD"], ["diff-files"]):
            result = subprocess.run(
                ["git", *where, *query, "--name-only", "-z"],
                capture_output=True,
                env=_clean_env(),
            )
            if result.returncode != 0:
                raise OSError("git could not read a worktree's index")
            changed.append(set(result.stdout.split(b"\0")) - {b""})
        # diff-files goes by the files' times too, so a candidate is compared by content
        candidates = changed[0] & changed[1]
        if candidates:
            candidates -= _index_on_disk(folder, where, candidates)
        if only := sorted(candidates):
            names = ", ".join(name.decode(errors="replace") for name in only[:5])
            more = f" and {len(only) - 5} more" if len(only) > 5 else ""
            reasons.append(
                f"the linked worktree {folder} has staged versions that are not on its disk, "
                f"kept only in this clone: {names}{more}"
            )
    return reasons


def assess_retire(
    repo_path: str | Path,
    *,
    unique_only: bool = False,
    own_branch: Callable[[str], bool] = lambda _name: False,
) -> RetireResult:
    """Pure read-only verdict for whether a repository is safe to retire.

    Calls ``scan()`` internally and maps the verify-safe.sh default-fail +
    strict-fail risk sets onto three verdict tiers.  Performs no mutations
    (no commits, pushes, branch creation, or deletion).

    Verdict mapping
    ---------------
    * ``BLOCKED``      — ``NOT_A_REPO``, ``NO_ORIGIN_EMPTY``
    * ``NEEDS_BACKUP`` — ``NO_ORIGIN_CLEAN``, ``NO_ORIGIN_DIRTY``, ``PUSH_NEEDED``,
                         ``WIP_AND_AHEAD``, ``WIP_DIRTY``, ``NO_UPSTREAM``,
                         plus any stash entries, detached-HEAD WIP, or unpushed/unbacked/
                         unverifiable Dolt state — either ``refs/dolt/data`` (a
                         git-ref-backed Dolt backend) or bd's embedded/local engine, whose
                         push status can't be predicted read-only (bh-fl26).
    * ``SAFE``         — ``READY`` with no stashes, no detached HEAD, and Dolt state (if
                         any) fully pushed and verified clean — see ``DoltRefInfo`` for the
                         per-status breakdown.

    A tag, note or other ref outside ``refs/heads`` and ``refs/remotes`` that reaches commits no
    remote-tracking ref does is ``NEEDS_BACKUP`` too.

    ``unique_only`` asks only what exists nowhere else, from local data: a branch without an
    upstream and a detached ``HEAD`` count only for commits no remote-tracking ref reaches (in
    linked worktrees as well), a branch ``own_branch`` names is bh's own copy and does not count,
    and bd is never run (it may start a server), so the caller judges a Dolt store inside the
    clone itself.  :func:`goes_unasked` says what else such a delete takes.

    Parameters
    ----------
    repo_path:
        Path to the repository root (or any path inside a git worktree).

    Returns
    -------
    RetireResult
        ``verdict`` — ``SAFE`` | ``NEEDS_BACKUP`` | ``BLOCKED``
        ``reasons`` — per-item explanations (empty list when verdict is ``SAFE``)
    """
    path = str(Path(repo_path).resolve())
    record = scan(path, bd_probe=not unique_only)
    reasons: list[str] = []
    verdict = RetireVerdict.SAFE

    def _escalate(to: RetireVerdict) -> None:
        nonlocal verdict
        if _RETIRE_RANK[to] > _RETIRE_RANK[verdict]:
            verdict = to

    # --- Gate: not a git repository at all ---
    if record.category == Category.NOT_A_REPO:
        return RetireResult(
            verdict=RetireVerdict.BLOCKED,
            reasons=["not a git repository — cannot assess retirement safety"],
        )

    # --- No-origin cases ---
    if not record.has_origin:
        if unique_only and record.category != Category.NO_ORIGIN_EMPTY:
            pass  # the commits are asked about below, against whatever remotes there are
        elif record.category == Category.NO_ORIGIN_EMPTY:
            _escalate(RetireVerdict.BLOCKED)
            reasons.append("no origin remote and no commits — repository cannot be safely assessed")
        else:
            # NO_ORIGIN_CLEAN or NO_ORIGIN_DIRTY
            _escalate(RetireVerdict.NEEDS_BACKUP)
            reasons.append("no origin remote — local commits have no remote backup")

    # --- Per-branch checks ---
    for branch in record.branches:
        if unique_only:
            if branch.dirty:
                _escalate(RetireVerdict.NEEDS_BACKUP)
                reasons.append(f"branch '{branch.name}' has uncommitted changes")
            continue
        if branch.ahead > 0:
            _escalate(RetireVerdict.NEEDS_BACKUP)
            commit_s = "commit" if branch.ahead == 1 else "commits"
            reasons.append(f"branch '{branch.name}' has {branch.ahead} unpushed {commit_s}")
        if not branch.has_upstream and record.has_origin:
            _escalate(RetireVerdict.NEEDS_BACKUP)
            reasons.append(
                f"branch '{branch.name}' has no upstream tracking ref — push status unknown"
            )
        if branch.dirty:
            _escalate(RetireVerdict.NEEDS_BACKUP)
            reasons.append(f"branch '{branch.name}' has uncommitted changes")

    # --- Dolt state: unpushed/unbacked refs/dolt/data (Beads' Dolt-backed issue state) ---
    dolt = record.dolt_ref
    if dolt.status in ("ahead", "diverged"):
        _escalate(RetireVerdict.NEEDS_BACKUP)
        if dolt.ahead:
            commit_s = "commit" if dolt.ahead == 1 else "commits"
            reasons.append(
                f"refs/dolt/data has {dolt.ahead} unpushed {commit_s} — Beads issue state "
                "would be lost on retirement"
            )
        else:
            reasons.append(
                "refs/dolt/data has diverged from origin — Beads issue state may be lost "
                "on retirement"
            )
    elif dolt.status == "unknown" and dolt.reason == _BD_UNREAD_REMOTE_REASON:
        _escalate(RetireVerdict.NEEDS_BACKUP)
        reasons.append(
            "the remotes of the Beads store in this clone could not be read (is `dolt` "
            "installed?) — Beads issue state may be lost on retirement"
        )
    elif dolt.status == "unknown":
        # bd's embedded/local engine (bh-fl26): a Dolt remote is configured but bd exposes
        # no read-only way to confirm everything has been pushed there — conservatively
        # treat as at-risk, the same as "ahead", rather than assume it's already safe.
        _escalate(RetireVerdict.NEEDS_BACKUP)
        reasons.append(
            "bd's embedded Dolt engine has a remote configured but push status can't be "
            "verified without mutating — run 'bd dolt push' before retiring"
        )
    elif dolt.status == "no-remote" and dolt.reason == _BD_LOCAL_NO_REMOTE_REASON:
        # bd's embedded/local engine (bh-fl26) with NO Dolt remote configured at all — this
        # is bh-rzj2p's fix: this "no-remote" never touched refs/dolt/data as a git ref (that
        # path is _scan_dolt_ref, handled below), so it must never be described as one. The
        # verdict is unconditional (unlike the git-ref branch below) because bd's own remote
        # config is orthogonal to whether the wrapping git repo happens to have an `origin` —
        # a local bd store with nothing configured to push to is unbacked either way.
        _escalate(RetireVerdict.NEEDS_BACKUP)
        reasons.append(
            "bd's local Dolt engine has no remote configured — Beads issue state exists "
            "only locally with no backup destination"
        )
    elif dolt.status == "no-remote" and record.has_origin:
        _escalate(RetireVerdict.NEEDS_BACKUP)
        reasons.append(
            "refs/dolt/data exists locally but origin has no copy — Beads issue state has "
            "no remote backup"
        )

    # --- Stashes force at least NEEDS_BACKUP ---
    if record.stash_count > 0:
        _escalate(RetireVerdict.NEEDS_BACKUP)
        s = "entry" if record.stash_count == 1 else "entries"
        reasons.append(f"{record.stash_count} stash {s} would be lost on retirement")

    # --- Detached HEAD: commits may not be reachable from any named branch ---
    rc, head_ref = _run(["rev-parse", "--abbrev-ref", "HEAD"], path)
    if not unique_only and rc == 0 and head_ref == "HEAD":
        rc2, status_out = _run(["status", "--porcelain"], path)
        is_dirty = rc2 == 0 and bool(status_out.strip())
        _escalate(RetireVerdict.NEEDS_BACKUP)
        if is_dirty:
            reasons.append("HEAD is detached with uncommitted changes")
        else:
            reasons.append("HEAD is detached — commits may be lost on garbage collection")

    # --- What no remote-tracking ref reaches ---
    asked = [(_refs_off_remotes, "its commits could not be compared with the remotes")]
    if unique_only:
        asked = [
            (lambda at: _heads_off_remotes(at, own_branch), asked[0][1]),
            (_staged_only, "the index or a file of a linked worktree could not be read"),
            *asked,
        ]
    found = []
    for ask, failed in asked:  # one that cannot answer takes no other's reasons with it
        try:
            found += ask(path)
        except OSError:
            found.append(failed)
    found = list(dict.fromkeys(found))
    if found:
        _escalate(RetireVerdict.NEEDS_BACKUP)
        reasons += found

    return RetireResult(verdict=verdict, reasons=reasons)


# ---------------------------------------------------------------------------
# Backup unpushed work
# ---------------------------------------------------------------------------


@dataclass
class BackupResult:
    """Result of ``backup_unpushed``.

    ``nothing_to_do``       — True when the repo is already safe (clean, all pushed).
    ``wip_branches_pushed`` — list of wip branch names pushed to origin.
    ``repo_published``      — True if ``gh repo create`` was run to publish the repo.
    ``dry_run``             — mirrors the input flag.
    ``actions``             — human-readable list of actions taken or planned.
    """

    nothing_to_do: bool
    wip_branches_pushed: list[str]
    repo_published: bool
    dry_run: bool
    actions: list[str] = field(default_factory=list)


def _current_branch(path: str) -> str:
    """Return the checked-out branch name, or empty string for detached HEAD."""
    rc, head = _run(["rev-parse", "--abbrev-ref", "HEAD"], path)
    if rc == 0 and head and head != "HEAD":
        return head
    return ""


def _default_branch(path: str) -> str:
    """Resolve the repo's default branch name.

    Preference order (read-only git plumbing, matching the onboarding preflight design):
    1. ``git symbolic-ref refs/remotes/origin/HEAD`` — the remote's advertised default.
    2. ``git config init.defaultBranch`` — the local/user configured default.
    3. ``main`` — the ultimate fallback.

    Never raises: a repo without an ``origin`` (or without ``origin/HEAD`` set) simply
    falls through to the next source.
    """
    rc, ref = _run(["symbolic-ref", "refs/remotes/origin/HEAD"], path)
    if rc == 0 and ref:
        # ref is like 'refs/remotes/origin/main' — take the trailing branch name.
        return ref.rsplit("/", 1)[-1]
    rc, configured = _run(["config", "init.defaultBranch"], path)
    if rc == 0 and configured:
        return configured
    return "main"


def on_default_branch(path: str | Path) -> tuple[bool, str]:
    """Report whether ``path``'s HEAD is on the repo's default branch.

    Returns ``(True, <branch>)`` when the checked-out branch is the resolved default
    (see ``_default_branch`` for resolution order), and ``(False, <detail>)`` otherwise.
    ``<detail>`` explains the mismatch: a detached HEAD, or the current-vs-default names.

    Read-only and typer-free — safe to call from a preflight check. Handles detached HEAD
    and repos without an ``origin`` gracefully (never raises for those cases).
    """
    repo = str(Path(path).resolve())
    default = _default_branch(repo)
    # symbolic-ref (not rev-parse) so a freshly-init'd repo on an *unborn* branch (no commits
    # yet) still reports its branch name; it fails only for a truly detached HEAD.
    rc, current = _run(["symbolic-ref", "--short", "HEAD"], repo)
    if rc != 0 or not current:
        return False, f"detached HEAD (default is '{default}')"
    if current == default:
        return True, current
    return False, f"on '{current}', not default '{default}'"


def _branch_exists(path: str, branch: str) -> bool:
    """Return True iff branch exists in the local repo."""
    rc, _ = _run(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], path)
    return rc == 0


def _unique_wip_name(path: str, base: str) -> str:
    """Return *base* if it is available as a local branch name, else *base*-N."""
    if not _branch_exists(path, base):
        return base
    for i in range(2, 1000):
        candidate = f"{base}-{i}"
        if not _branch_exists(path, candidate):
            return candidate
    raise RuntimeError(f"Cannot find a unique WIP branch name starting with {base!r}")


def _gh_authenticated() -> bool:
    """Return True iff ``gh`` is installed and authenticated."""
    try:
        result = subprocess.run(
            ["gh", "auth", "status"],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        # gh is not installed at all — treat as unauthenticated rather than crashing.
        return False
    return result.returncode == 0


def _set_upstream(path: str, branch: str, upstream_ref: str) -> None:
    """Point *branch*'s tracking ref at *upstream_ref* (e.g. ``origin/wip/...``).

    Used after a durable WIP backup so ``assess_retire`` no longer flags the original
    branch as ahead / no-upstream: its commits are now reachable on the remote and the
    branch tracks that remote ref (ahead==0).  Raises ``RuntimeError`` on failure.
    """
    rc, out = _run(["branch", f"--set-upstream-to={upstream_ref}", branch], path)
    if rc != 0:
        raise RuntimeError(f"git branch --set-upstream-to={upstream_ref} {branch} failed: {out}")


def _snapshot_dirty_branch(
    path: str,
    current_branch: str,
    wip_branch: str,
    has_origin: bool,
    dry_run: bool,
) -> tuple[bool, list[str]]:
    """Port of snapshot-wip.sh: commit all dirty files to *wip_branch* and push.

    Creates *wip_branch* from the current HEAD, stages everything (``git add -A``),
    commits with ``--no-verify``, pushes to origin (if *has_origin*), then switches
    back to *current_branch* and restores its tip via ``reset --soft``.

    Returns ``(pushed_to_origin, actions)``.
    Raises ``RuntimeError`` on any git failure.
    """
    timestamp = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    actions: list[str] = []
    pushed = False

    # The switch back writes over whatever ``add -A`` below does not take: an ignored file, or
    # what a repository standing there holds. Refuse before anything changes. Not ``add -f``: a
    # file someone stopped tracking and ignored is often a secret, and this snapshot is pushed.
    issue = switch_back_issue(Path(path), "HEAD")
    refusal = (
        f"cannot snapshot {path}, nothing changed; in the way of the switch back: {issue}"
        if issue
        else ""
    )

    if dry_run:
        if refusal:
            return False, [f"would refuse: {refusal}"]
        actions.append(f"git switch -c {wip_branch}")
        actions.append("git add -A")
        actions.append(f'git commit --no-verify -m "wip: retire snapshot {timestamp}"')
        if has_origin:
            actions.append(f"git push -u origin {wip_branch}")
            pushed = True
        actions.append(f"git switch {current_branch}")
        actions.append(f"git reset --soft {wip_branch}~1")
        actions.append("git reset HEAD --")
        return pushed, actions

    if refusal:
        raise RuntimeError(refusal)

    # 1. Create + switch to WIP branch (at the same commit as current_branch).
    rc, out = _run(["switch", "--no-recurse-submodules", "-c", wip_branch], path)
    if rc != 0:
        raise RuntimeError(f"git switch -c {wip_branch} failed: {out}")
    actions.append(f"git switch -c {wip_branch}")

    try:
        # 2. Stage everything including untracked files.
        #    A failed ``add`` would silently produce a PARTIAL backup, so gate on its rc.
        rc, out = _run(["add", "-A"], path)
        if rc != 0:
            raise RuntimeError(f"git add -A failed: {out}")
        actions.append("git add -A")

        # 3. Commit — skip hooks so pre-commit checks don't block the backup.
        rc, out = _run(
            ["commit", "--no-verify", "-m", f"wip: retire snapshot {timestamp}"],
            path,
        )
        if rc != 0:
            raise RuntimeError(f"git commit failed: {out}")
        actions.append("git commit --no-verify")

        # 4. Push the WIP branch to origin so the backup is durable.
        if has_origin:
            rc, out = _run(["push", "-u", "origin", wip_branch], path)
            if rc != 0:
                raise RuntimeError(f"git push failed: {out}")
            actions.append(f"git push -u origin {wip_branch}")
            pushed = True

    finally:
        # 5. Always switch back to the original branch.
        rc, out = _run(["switch", "--no-recurse-submodules", current_branch], path)
        if rc != 0:
            raise RuntimeError(f"CRITICAL: failed to switch back to {current_branch!r}: {out}")
        actions.append(f"git switch {current_branch}")

    # 6. Restore original branch HEAD to its pre-snapshot tip.
    #    ``reset --soft`` rewinds HEAD without touching the working tree.  This is a
    #    post-condition restore (the work is already safely committed on *wip_branch*),
    #    so a failure is not data loss — but the post-condition must hold, so surface it.
    rc, out = _run(["reset", "--soft", f"{wip_branch}~1"], path)
    if rc != 0:
        actions.append(f"WARNING: git reset --soft {wip_branch}~1 failed: {out}")
    else:
        actions.append(f"git reset --soft {wip_branch}~1")

    # 7. Drop staged paths so the index reflects the pre-snapshot state.
    rc, out = _run(["reset", "HEAD", "--"], path)
    if rc != 0:
        actions.append(f"WARNING: git reset HEAD -- failed: {out}")
    else:
        actions.append("git reset HEAD --")

    return pushed, actions


def _publish_no_origin(path: str, dry_run: bool) -> list[str]:
    """Port of publish.sh: create a GitHub repo for a no-origin local repo and push.

    Guards: requires ``gh`` installed + authenticated, no pre-existing origin,
    at least one commit.  Runs ``gh repo create --source=. --push --remote=origin``.

    Returns a list of human-readable action strings.
    Raises ``RuntimeError`` on any pre-condition failure.
    """
    # Guard: gh must be authenticated.
    if not _gh_authenticated():
        raise RuntimeError("gh CLI not available or not authenticated — run 'gh auth login'")

    cmd_str = "gh repo create --source=. --push --remote=origin"
    actions = [cmd_str]

    if not dry_run:
        result = subprocess.run(
            ["gh", "repo", "create", "--source=.", "--push", "--remote=origin"],
            cwd=path,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"gh repo create failed: {result.stderr.strip()}")

    return actions


def _backup_branch_at_tip(path: str, branch: str, wip_branch: str, dry_run: bool) -> list[str]:
    """Capture *branch*'s tip under *wip_branch*, push it durably, and re-point *branch*.

    Covers both the *ahead* (has upstream, unpushed commits) and *no-upstream* (commits
    with no tracking ref) cases — for the latter ``ahead`` is 0, so a plain ``ahead>0``
    filter misses it.  The branch tip is captured under a ``wip/retire-…`` ref, pushed to
    origin, and the original branch is re-pointed to track that durable ref so
    ``assess_retire`` rates it SAFE afterward.  Raises ``RuntimeError`` on any git failure.
    """
    if dry_run:
        return [
            f"git branch {wip_branch} {branch}",
            f"git push -u origin {wip_branch}",
            f"git branch --set-upstream-to=origin/{wip_branch} {branch}",
        ]
    actions: list[str] = []
    rc, out = _run(["branch", wip_branch, branch], path)
    if rc != 0:
        raise RuntimeError(f"git branch {wip_branch} {branch} failed: {out}")
    actions.append(f"git branch {wip_branch} {branch}")
    rc, out = _run(["push", "-u", "origin", wip_branch], path)
    if rc != 0:
        raise RuntimeError(f"git push -u origin {wip_branch} failed: {out}")
    actions.append(f"git push -u origin {wip_branch}")
    _set_upstream(path, branch, f"origin/{wip_branch}")
    actions.append(f"git branch --set-upstream-to=origin/{wip_branch} {branch}")
    return actions


def _snapshot_detached(
    path: str, wip_branch: str, has_origin: bool, dry_run: bool
) -> tuple[bool, list[str]]:
    """Snapshot a detached HEAD onto *wip_branch* (attaching HEAD) and push it.

    Detached-HEAD commits are reachable from no branch and are garbage-collection
    eligible; this captures them on a real branch.  Any uncommitted changes are committed
    first.  HEAD is left attached to *wip_branch* so ``assess_retire`` no longer flags a
    detached HEAD.  Returns ``(pushed, actions)``; raises ``RuntimeError`` on any failure.
    """
    timestamp = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    if dry_run:
        acts = [
            f"git switch -c {wip_branch}",
            f'git commit --no-verify -m "wip: retire detached snapshot {timestamp}" (if dirty)',
        ]
        if has_origin:
            acts.append(f"git push -u origin {wip_branch}")
        return has_origin, acts

    actions: list[str] = []
    rc, out = _run(["switch", "--no-recurse-submodules", "-c", wip_branch], path)
    if rc != 0:
        raise RuntimeError(f"git switch -c {wip_branch} (detached) failed: {out}")
    actions.append(f"git switch -c {wip_branch}")

    rc, status_out = _run(["status", "--porcelain"], path)
    if rc == 0 and status_out.strip():
        rc, out = _run(["add", "-A"], path)
        if rc != 0:
            raise RuntimeError(f"git add -A (detached) failed: {out}")
        actions.append("git add -A")
        rc, out = _run(
            ["commit", "--no-verify", "-m", f"wip: retire detached snapshot {timestamp}"],
            path,
        )
        if rc != 0:
            raise RuntimeError(f"git commit (detached) failed: {out}")
        actions.append("git commit --no-verify")

    pushed = False
    if has_origin:
        rc, out = _run(["push", "-u", "origin", wip_branch], path)
        if rc != 0:
            raise RuntimeError(f"git push -u origin {wip_branch} (detached) failed: {out}")
        actions.append(f"git push -u origin {wip_branch}")
        pushed = True
    return pushed, actions


def _backup_stashes(path: str, date_str: str, has_origin: bool, dry_run: bool) -> list[str]:
    """Back up every stash entry to a durable remote ref, then clear the local stashes.

    Each ``stash@{i}`` commit is parked on a local ``refs/stash-backup/retire-<date>/<i>``
    ref and pushed to origin (carrying its tree + parents), after which the local stash
    list is cleared so the repository assesses SAFE.  Refuses (raises ``RuntimeError``)
    when there is no origin to push to rather than silently dropping the stashes.
    """
    rc, out = _run(["stash", "list"], path)
    entries = [ln for ln in out.splitlines() if ln.strip()] if rc == 0 else []
    if not entries:
        return []
    if not has_origin:
        plural = "y" if len(entries) == 1 else "ies"
        raise RuntimeError(
            f"{len(entries)} stash entr{plural} present but no origin to back them up "
            "to — refusing to drop them"
        )

    actions: list[str] = []
    if dry_run:
        for i in range(len(entries)):
            actions.append(f"git push origin stash@{{{i}}}:refs/stash-backup/retire-{date_str}/{i}")
        actions.append("git stash clear")
        return actions

    for i in range(len(entries)):
        rc, sha = _run(["rev-parse", f"stash@{{{i}}}"], path)
        if rc != 0 or not sha.strip():
            raise RuntimeError(f"failed to resolve stash@{{{i}}}: {sha}")
        ref = f"refs/stash-backup/retire-{date_str}/{i}"
        # Park the stash commit on a real ref locally so push can name it reliably.
        rc, out = _run(["update-ref", ref, sha.strip()], path)
        if rc != 0:
            raise RuntimeError(f"git update-ref {ref} failed: {out}")
        rc, out = _run(["push", "origin", f"{ref}:{ref}"], path)
        if rc != 0:
            raise RuntimeError(f"git push stash backup ({ref}) failed: {out}")
        actions.append(f"git push origin {ref}")

    rc, out = _run(["stash", "clear"], path)
    if rc != 0:
        raise RuntimeError(f"git stash clear failed: {out}")
    actions.append("git stash clear")
    return actions


def backup_unpushed(
    repo_path: str | Path,
    *,
    dry_run: bool = False,
) -> BackupResult:
    """Back up unpushed work by pushing durable WIP branches and/or publishing the repo.

    Ports two bash scripts into a single Python function:

    *snapshot-wip.sh* (dirty / ahead branches with origin):
        For the checked-out branch when the working tree is dirty, creates a
        ``wip/retire-<date>`` branch, stages everything (``git add -A``), commits
        with ``--no-verify``, pushes to origin, then switches back and restores
        the original branch tip via ``reset --soft``.

        For branches that are ahead of their upstream (but not dirty), creates a
        ``wip/retire-<date>/<safe-branch-name>`` branch at the branch tip and pushes
        it — no checkout required.

    *publish.sh* (no-origin repos with commits):
        Runs ``gh repo create --source=. --push --remote=origin`` to publish an
        otherwise-unreachable local repo.  Requires ``gh`` auth.

    Parameters
    ----------
    repo_path:
        Path to the repository root (or any path inside a git worktree).
    dry_run:
        If True, preview the exact actions without mutating anything
        (no branches created, no pushes, no ``gh`` calls).

    Returns
    -------
    BackupResult
        ``nothing_to_do`` — True when the repo is already safe (READY, no work to back up).
        ``wip_branches_pushed`` — branch names pushed (empty on dry_run or nothing_to_do).
        ``repo_published`` — True if ``gh repo create`` was executed.
        ``dry_run`` — mirrors the input flag.
        ``actions`` — human-readable list of what was done (or what *would* be done).
    """
    path = str(Path(repo_path).resolve())
    record = scan(path)

    # --- Blocked: not a git repo at all ---
    if record.category == Category.NOT_A_REPO:
        raise ValueError(f"Not a git repository: {path}")

    # --- Drive off the retire verdict, NOT the coarse Category. ---
    # A repo can be Category.READY yet still NEEDS_BACKUP (stash entries, detached HEAD),
    # so an ``ahead>0`` / category==READY short-circuit would silently skip real at-risk
    # work.  Only a genuinely SAFE verdict means there is nothing to back up.
    assessment = assess_retire(path)
    if assessment.verdict == RetireVerdict.SAFE:
        return BackupResult(
            nothing_to_do=True,
            wip_branches_pushed=[],
            repo_published=False,
            dry_run=dry_run,
            actions=["all branches clean and pushed — nothing to back up"],
        )

    # NO_ORIGIN_EMPTY is BLOCKED (no commits) — there is genuinely nothing to back up.
    if record.category == Category.NO_ORIGIN_EMPTY:
        return BackupResult(
            nothing_to_do=True,
            wip_branches_pushed=[],
            repo_published=False,
            dry_run=dry_run,
            actions=["no commits — nothing to back up"],
        )

    date_str = datetime.date.today().isoformat()
    wip_branches_pushed: list[str] = []
    repo_published = False
    all_actions: list[str] = []

    # -----------------------------------------------------------------------
    # Step 0: Detached HEAD — capture GC-eligible commits onto a real branch
    # (and re-attach HEAD) before anything else.
    # -----------------------------------------------------------------------
    rc, head_ref = _run(["rev-parse", "--abbrev-ref", "HEAD"], path)
    is_detached = rc == 0 and head_ref == "HEAD"
    if is_detached:
        wip_name = _unique_wip_name(path, f"wip/retire-{date_str}/detached")
        pushed, acts = _snapshot_detached(path, wip_name, record.has_origin, dry_run)
        all_actions.extend(acts)
        if pushed and not dry_run:
            wip_branches_pushed.append(wip_name)

    # -----------------------------------------------------------------------
    # Step 1: Snapshot the dirty working tree (must run BEFORE publish so
    # that the working tree is clean when gh repo create runs).
    # -----------------------------------------------------------------------
    dirty_branch = next((b for b in record.branches if b.dirty), None)
    dirty_wip_branch: str | None = None

    if dirty_branch is not None and not is_detached:
        cur = _current_branch(path)
        if cur:
            base_wip = f"wip/retire-{date_str}"
            wip_name = _unique_wip_name(path, base_wip)
            dirty_wip_branch = wip_name
            pushed, acts = _snapshot_dirty_branch(path, cur, wip_name, record.has_origin, dry_run)
            all_actions.extend(acts)
            if pushed and not dry_run:
                wip_branches_pushed.append(wip_name)
            # When the snapshotted branch would still read as at-risk (ahead of its
            # upstream, or no upstream at all), re-point it at the durable WIP ref so
            # its now-backed-up commits no longer assess as unbacked work.
            if (
                not dry_run
                and record.has_origin
                and (dirty_branch.ahead > 0 or not dirty_branch.has_upstream)
            ):
                _set_upstream(path, cur, f"origin/{wip_name}")
                all_actions.append(f"git branch --set-upstream-to=origin/{wip_name} {cur}")

    # -----------------------------------------------------------------------
    # Step 2: Publish no-origin repos, then push EVERY branch + tags (not just
    # the checked-out one that ``gh repo create --push`` handles).
    # -----------------------------------------------------------------------
    if not record.has_origin:
        acts = _publish_no_origin(path, dry_run)
        all_actions.extend(acts)
        if not dry_run:
            repo_published = True
            rc, ourl = _run(["remote", "get-url", "origin"], path)
            if rc == 0 and ourl.strip():
                rc, bout = _run(["for-each-ref", "--format=%(refname:short)", "refs/heads/"], path)
                for bname in [ln.strip() for ln in bout.splitlines() if ln.strip()]:
                    rc, pout = _run(["push", "-u", "origin", bname], path)
                    if rc != 0:
                        raise RuntimeError(f"git push -u origin {bname} failed: {pout}")
                    all_actions.append(f"git push -u origin {bname}")
                    if bname not in wip_branches_pushed:
                        wip_branches_pushed.append(bname)
                rc, tout = _run(["push", "origin", "--tags"], path)
                if rc != 0:
                    raise RuntimeError(f"git push origin --tags failed: {tout}")
                all_actions.append("git push origin --tags")
        elif dirty_wip_branch is not None:
            all_actions.append(f"git push -u origin {dirty_wip_branch}")

    # -----------------------------------------------------------------------
    # Step 3: Back up ahead AND no-upstream branches when origin exists.
    # (No-upstream branches have ahead==0, so the old ``ahead>0`` filter missed them.)
    # -----------------------------------------------------------------------
    if record.has_origin:
        for branch in record.branches:
            if branch.dirty:
                continue  # already handled by the dirty snapshot above
            if branch.ahead > 0 or not branch.has_upstream:
                safe_name = branch.name.replace("/", "-").replace(".", "-")
                base_wip = f"wip/retire-{date_str}/{safe_name}"
                wip_name = _unique_wip_name(path, base_wip)
                acts = _backup_branch_at_tip(path, branch.name, wip_name, dry_run)
                all_actions.extend(acts)
                if not dry_run:
                    wip_branches_pushed.append(wip_name)

    # -----------------------------------------------------------------------
    # Step 4: Back up stash entries (push durable refs, then clear them).
    # -----------------------------------------------------------------------
    rc, ourl = _run(["remote", "get-url", "origin"], path)
    origin_now = rc == 0 and bool(ourl.strip())
    all_actions.extend(_backup_stashes(path, date_str, origin_now, dry_run))

    # -----------------------------------------------------------------------
    # Invariant: a NEEDS_BACKUP repo must be SAFE after backup — never silently
    # report success while at-risk work remains.
    # -----------------------------------------------------------------------
    if not dry_run:
        post = assess_retire(path)
        if post.verdict != RetireVerdict.SAFE:
            raise RuntimeError(
                "backup did not make the repository safe to retire; remaining risks: "
                + "; ".join(post.reasons)
                + _way_past_refs(path)
            )

    return BackupResult(
        nothing_to_do=False,
        wip_branches_pushed=wip_branches_pushed,
        repo_published=repo_published,
        dry_run=dry_run,
        actions=all_actions,
    )


def difficulty(
    record: ScanResult,
    *,
    repo_path: str | Path | None = None,
    classify: str | None = None,
) -> DifficultyResult:
    """Collapse scan signals into a single onboarding-difficulty verdict.

    Parameters
    ----------
    record:
        A ``ScanResult`` from ``scan()``.
    repo_path:
        Optional path to the repository root.  When supplied, maturity signals
        (commit count + last-commit recency) are included in the verdict.
        Without it, only cleanliness signals (from *record*) are evaluated.
    classify:
        Optional pre-computed result from ``registry.classify(provider, org,
        repo)``.  Pass ``"excluded"`` to short-circuit to ``"not-a-candidate"``
        without evaluating any other signals.

    Returns
    -------
    DifficultyResult
        ``verdict`` — ``"easy"`` | ``"medium"`` | ``"hard"`` | ``"not-a-candidate"``
        ``reasons`` — ordered signal descriptions explaining the verdict
    """
    # Short-circuit: excluded repos are never candidates for onboarding.
    if classify == "excluded":
        return DifficultyResult(
            verdict="not-a-candidate",
            reasons=["registry: excluded"],
        )

    reasons: list[str] = []
    hard_count = 0
    easy_count = 0

    # ------------------------------------------------------------------
    # Maturity signals (only when repo_path is provided)
    # ------------------------------------------------------------------
    if repo_path is not None:
        rp = str(Path(repo_path).resolve())

        commit_count = _maturity_commit_count(rp)
        if commit_count >= MATURITY_EASY_COMMITS:
            easy_count += 1
            reasons.append(f"maturity: {commit_count} commits (mature)")
        elif commit_count < MATURITY_HARD_COMMITS:
            hard_count += 1
            reasons.append(f"maturity: only {commit_count} commits (immature)")
        else:
            reasons.append(f"maturity: {commit_count} commits")

        age_days = _last_commit_age_days(rp)
        if math.isinf(age_days):
            hard_count += 1
            reasons.append("recency: no commits")
        elif age_days <= MATURITY_RECENT_DAYS:
            easy_count += 1
            reasons.append(f"recency: active ({age_days:.0f}d since last commit)")
        elif age_days >= MATURITY_STALE_DAYS:
            hard_count += 1
            reasons.append(f"recency: stale ({age_days:.0f}d since last commit)")
        else:
            reasons.append(f"recency: {age_days:.0f}d since last commit")

    # ------------------------------------------------------------------
    # Cleanliness signals (derived from the ScanResult record)
    # ------------------------------------------------------------------
    cat = record.category
    any_dirty = any(b.dirty for b in record.branches)

    # Hive-state discount: dirt made up solely of AGF bookkeeping paths
    # (.beads/, .claude/, CLAUDE.md) says nothing about onboarding difficulty —
    # score the category the tree would have without it, so the verdict stays
    # stable across the candidate→hive transition.
    if repo_path is not None and cat in _HIVE_DIRT_DOWNGRADE:
        real_dirt = _non_hive_dirty_paths(str(Path(repo_path).resolve()))
        if real_dirt is not None and not real_dirt:
            reasons.append(f"cleanliness: {cat} is hive-state artifacts only (discounted)")
            cat = _HIVE_DIRT_DOWNGRADE[cat]
            any_dirty = False

    if cat == Category.READY:
        easy_count += 1
        reasons.append("cleanliness: READY")
    elif cat in (Category.WIP_AND_AHEAD, Category.WIP_DIRTY):
        hard_count += 1
        reasons.append(f"cleanliness: {cat} (dirty working tree)")
    elif cat == Category.NO_ORIGIN_DIRTY:
        hard_count += 1
        reasons.append("cleanliness: no origin + dirty working tree")
    elif cat == Category.NO_ORIGIN_EMPTY:
        hard_count += 1
        reasons.append("cleanliness: no origin + no commits (empty repo)")
    elif cat == Category.NOT_A_REPO:
        hard_count += 1
        reasons.append("cleanliness: not a git repository")
    elif cat == Category.PUSH_NEEDED:
        reasons.append("cleanliness: PUSH_NEEDED (unpushed commits exist)")
    elif cat == Category.NO_UPSTREAM:
        reasons.append("cleanliness: NO_UPSTREAM (branches without tracking ref)")
    elif cat == Category.NO_ORIGIN_CLEAN:
        reasons.append("cleanliness: no origin remote configured")
    else:
        if any_dirty:
            hard_count += 1
            reasons.append(f"cleanliness: {cat} (dirty)")
        else:
            reasons.append(f"cleanliness: {cat}")

    # ------------------------------------------------------------------
    # Verdict: hard > easy (≥2 signals) > medium
    # ------------------------------------------------------------------
    if hard_count > 0:
        verdict = "hard"
    elif easy_count >= 2:
        verdict = "easy"
    else:
        verdict = "medium"

    return DifficultyResult(verdict=verdict, reasons=reasons)
