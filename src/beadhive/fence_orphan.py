"""The managed write path's divert and the writer's orphan merge (bh-4z3oz, P-M6).

ADR ``docs/design/hive-writer-partitioning-adr.md`` §2 "Managed write path" (``bh-vje85`` E3,
R3; prototype ``tests/harness/composed_fence.py``). Everything here is dormant until a hive's
data is cut over: on a legacy hive :func:`managed_preflight` answers "proceed" without a read.

* **Commit before push** (:func:`managed_preflight`): in server mode bd's write commit leaves the
  guard's marks unstaged (``bh-vje85`` E7), so ``Engine.push_state`` runs ``bd dolt commit``
  first. On a cut-over hive in server mode a FAILED commit now refuses the push instead of
  pushing a ``main`` whose marks stayed behind.
* **Divert when superseded** (:func:`divert_if_superseded`): fetch (never merge) and compare the
  ``bh_writer.epoch`` this frame's committed ``main`` holds with the remote head's. When the
  remote is ahead the frame stops writing ``main``: it commits its working set, pushes its
  unpublished commits to a fresh ``frame/<id>/orphan-<epoch>-<n>`` branch, verifies the branch
  landed, and only then resets to the remote head through :meth:`FenceNode.sync_to_remote`.
  In server mode that reset is :meth:`beadhive.fence_data.BdServerEngine.reset_to_remote`,
  which kills every forwarder session first (``quiesce_before_reset``, M13 E5), so an in-flight
  forwarded write is refused rather than acknowledged and then dropped by the reset. Nothing is
  lost: the reset never runs before the orphan is on the remote.
Every Dolt read and branch move goes through the node's Dolt-only ``DoltHistory`` and
``DoltMerge`` capabilities (bh-3kl1k); a node without them is refused before any I/O.

* **Orphan merge** (:func:`merge_orphan`): the writer merges one named orphan deliberately, in
  ONE SQL session: ``dolt_force_transaction_commit`` lets the retired-epoch marks past the
  foreign key for exactly that session, the marks are re-stamped to the live epoch, the
  violation rows are cleared and the merge is committed as ``bh: merge frame/…`` — the subject
  :mod:`beadhive.fence_audit`'s history check sanctions. It never runs a plain ``vc merge`` and
  never resolves a conflict: any conflict (on ``bh_*`` or elsewhere) refuses before the merge.

* **A fenced replica's pull** (:func:`replica_pull`, bh-cwyj6s): the replica-side twin of the
  divert — a frame that is not the writer never merges on pull; it keeps bd's own local commits
  (and its working set) on a dated ``bh/replica-kept/…`` branch, resets to the remote and
  fast-forwards, and refuses on any other local commit. See the section at the end.

The worktree-commit pairing (M14, ``bh-cqvj6``) is unchanged: rule P backs up a bead's work
before its state write, so bead state that ends up on an orphan still has its work on the
per-(bead, frame) backup ref.

Typer-free; the CLI is :mod:`beadhive.hive_fence_cli` (``bh hive fence orphans|orphan-merge``).
"""

from __future__ import annotations

import datetime as dt
import importlib
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from beadhive_hq_storage import StorageUnavailable, require_capability
from beadhive_hq_storage_dolt import DoltHistory, DoltMerge

from . import fence_audit, fence_data, log
from .fence_data import FenceError, FenceNode, SqlFailed
from .writer_adopt import DataUnreachable, WriterRow

__all__ = [
    "BD_AUTO_COMMIT",
    "BD_INIT",
    "BD_MERGE_AFTER_FETCH",
    "BD_MERGE_FROM_URL",
    "BD_RECOMPUTE_AFTER_PULL",
    "MERGE_PREFIX",
    "ORPHAN_PATTERN",
    "REPLICA_KEPT_PREFIX",
    "REPLICA_WORKING_SET_MESSAGE",
    "LocalCommit",
    "ReplicaLevel",
    "ReplicaRefused",
    "ReplicaStore",
    "bd_owned",
    "fenced_replica",
    "kept_lines",
    "level_before_adopt",
    "level_replica",
    "local_commits",
    "replica_pull",
    "replica_refused_result",
    "replica_store_for",
    "tracking_ref",
    "DivertFailed",
    "DivertOutcome",
    "MergeResult",
    "Orphan",
    "OrphanError",
    "OrphanMergeFailed",
    "OrphanMergeRefused",
    "committed_writer",
    "divert_if_superseded",
    "is_non_fast_forward",
    "list_orphans",
    "managed_preflight",
    "merge_orphan",
    "orphan_branch",
    "parse_orphan",
]

#: The sanctioned merge subject (shared with :mod:`beadhive.fence_audit`).
MERGE_PREFIX = fence_audit.MERGE_PREFIX
#: ``frame/<frame>/orphan-<epoch>-<n>``.
ORPHAN_PATTERN = re.compile(
    r"frame/(?P<frame>[A-Za-z0-9._-]+)/orphan-(?P<epoch>[0-9]+)-(?P<n>[0-9a-z]+)"
)
_FRAME = re.compile(r"[A-Za-z0-9._-]+")
_BD_PROGRAM = "bd"


class OrphanError(FenceError):
    """The divert or the orphan merge could not be completed."""


class DivertFailed(OrphanError):
    """The superseded frame could not publish its orphan; it did NOT reset (nothing lost)."""


class OrphanMergeRefused(OrphanError):
    """The orphan merge was refused before anything was written."""


class OrphanMergeFailed(OrphanError):
    """The one-session orphan merge did not land as a clean, re-stamped merge commit."""


# =============================================================================================
# Names and reads
# =============================================================================================


def orphan_branch(frame: str, epoch: int, n: int | str) -> str:
    if not _FRAME.fullmatch(frame or ""):
        raise OrphanError(f"frame id {frame!r} cannot name an orphan branch")
    return f"frame/{frame}/orphan-{int(epoch)}-{n}"


def parse_orphan(branch: str) -> tuple[str, int, str] | None:
    """``(frame, epoch, n)`` for an orphan branch name, else ``None``."""
    m = ORPHAN_PATTERN.fullmatch(branch or "")
    return (m["frame"], int(m["epoch"]), m["n"]) if m else None


@dataclass(frozen=True)
class Orphan:
    """One published orphan branch on the hive's remote."""

    branch: str
    frame: str
    epoch: int
    n: str
    commit: str

    def as_dict(self) -> dict:
        return {
            "branch": self.branch,
            "frame": self.frame,
            "epoch": self.epoch,
            "n": self.n,
            "commit": self.commit,
        }


def _remote_ref(node: FenceNode, branch: str) -> str:
    return f"{node.remote}/{branch}"


def _history(node: FenceNode) -> DoltHistory:
    return require_capability(node, DoltHistory)


def _merge(node: FenceNode) -> DoltMerge:
    return require_capability(node, DoltMerge)


def committed_writer(node: FenceNode, rev: str = "main") -> WriterRow | None:
    """``bh_writer`` as of a COMMIT (``rev``). A refused server-mode pull leaves the new writer
    merged into the working set only (``bh-vje85`` E6), so the held epoch is read from history.
    ``None`` when that commit carries no ``bh_writer``."""
    return _history(node).writer_at(rev)


def _published(node: FenceNode) -> bool:
    """Whether committed ``main`` is already contained in the remote head."""
    return _history(node).is_ancestor(node.branch, _remote_ref(node, node.branch))


def _remote_branches(node: FenceNode) -> dict[str, str]:
    """``{branch: hash}`` of the remote-tracking branches (after the caller's fetch)."""
    return {
        name: str(commit) for name, commit in _history(node).remote_branches(node.remote).items()
    }


def list_orphans(
    node: FenceNode, *, fetch: bool = True, include_merged: bool = False
) -> list[Orphan]:
    """Published orphan branches NOT yet merged into the remote head (``include_merged``: all of
    them). Pure read: a fetch moves only remote-tracking refs."""
    history = _history(node)  # refused before any I/O
    if fetch:
        node.fetch()
    head = _remote_ref(node, node.branch)
    out = []
    for name, commit in sorted(_remote_branches(node).items()):
        parsed = parse_orphan(name)
        if parsed is None:
            continue
        if not include_merged and history.is_ancestor(commit, head):
            continue
        frame, epoch, n = parsed
        out.append(Orphan(name, frame, epoch, n, commit))
    return out


def _next_n(node: FenceNode, frame: str, epoch: int) -> int:
    taken = [
        int(p[2])
        for name in _remote_branches(node)
        if (p := parse_orphan(name)) and p[0] == frame and p[1] == epoch and p[2].isdigit()
    ]
    return max(taken, default=0) + 1


# =============================================================================================
# The divert
# =============================================================================================


@dataclass(frozen=True)
class DivertOutcome:
    #: The remote head names a higher ``bh_writer.epoch`` than this frame's committed ``main``.
    superseded: bool
    held: WriterRow | None = None
    remote: WriterRow | None = None
    #: The orphan branch the unpublished commits went to (``None``: nothing was unpublished).
    branch: str | None = None
    commit: str | None = None
    #: Whether local ``main`` was reset to the remote head.
    reset: bool = False

    def describe(self, prefix: str) -> str:
        if not self.superseded:
            return f"{prefix}: current (remote writer epoch is not ahead)"
        held = f"epoch {self.held.epoch}" if self.held else "an unknown epoch"
        remote = f"{self.remote.frame}@{self.remote.epoch}" if self.remote else "?"
        kept = (
            f"its unpublished commits are on {self.branch} ({(self.commit or '')[:12]})"
            if self.branch
            else "nothing was unpublished"
        )
        return (
            f"{prefix}: superseded — this frame held {held} but the remote writer is {remote}. "
            f"main was NOT pushed; {kept}; local main was reset to the remote head. The writer "
            f"merges the orphan with `bh hive fence orphan-merge {prefix} <branch>`."
        )


def divert_if_superseded(node: FenceNode, *, frame: str) -> DivertOutcome:
    """The managed rejoin (ADR §2): fetch without merging; when the remote head's
    ``bh_writer.epoch`` is above the one committed ``main`` holds, publish the unpublished
    commits to ``frame/<frame>/orphan-<held epoch>-<n>`` and reset to the remote head.

    Never pushes ``main`` and never merges. The reset runs only after the orphan is verified
    on the remote (:class:`DivertFailed` otherwise, with nothing reset), and goes through
    :meth:`FenceNode.sync_to_remote`, whose server-mode engine quiesces forwarders first."""
    history, merge = _history(node), _merge(node)  # refused before any I/O
    node.fetch()
    held = committed_writer(node, node.branch)
    remote = committed_writer(node, _remote_ref(node, node.branch))
    if remote is None or held is None or remote.epoch <= held.epoch:
        return DivertOutcome(superseded=False, held=held, remote=remote)
    logger = log.get_logger(__name__)
    merge.commit_working_set("bh: commit working set before orphan diversion")
    branch = commit = None
    if not _published(node):
        branch = orphan_branch(frame, held.epoch, _next_n(node, frame, held.epoch))
        commit = str(history.head(node.branch))
        try:
            merge.publish_branch(branch)
            node.fetch()
            landed = _remote_branches(node).get(branch, "")
        except StorageUnavailable as exc:
            raise DivertFailed(
                f"superseded (remote writer {remote.frame}@{remote.epoch}), but the orphan "
                f"{branch} could not be published: {exc}. Local main was NOT reset; nothing "
                "was lost. Retry the push once the remote is reachable."
            ) from exc
        if landed != commit:
            raise DivertFailed(
                f"orphan {branch} is {landed or 'missing'} on the remote, not {commit}; local "
                "main was NOT reset (nothing lost)"
            )
        logger.warning(
            "fence_orphan_diverted",
            branch=branch,
            commit=commit,
            held_epoch=held.epoch,
            remote_writer=remote.frame,
            remote_epoch=remote.epoch,
        )
    node.sync_to_remote()
    return DivertOutcome(
        superseded=True, held=held, remote=remote, branch=branch, commit=commit, reset=True
    )


def _failed_commit(result: object) -> str:
    """Non-empty when ``bd dolt commit`` failed (``Nothing to commit.`` exits 0)."""
    if result is None or not getattr(result, "returncode", 0):
        return ""
    text = f"{getattr(result, 'stdout', '') or ''}{getattr(result, 'stderr', '') or ''}"
    if "nothing to commit" in text.lower():
        return ""
    return text.strip()[:400] or f"exit {result.returncode}"


def failed_commit(result: object) -> str:
    """Public name for :func:`_failed_commit`: non-empty when ``bd dolt commit`` failed."""
    return _failed_commit(result)


def is_non_fast_forward(result: object) -> bool:
    """Whether a failed push reads as a lost race (non-fast-forward), not an unreachable remote."""
    from .fence_data import _NON_FF_MARKERS

    text = f"{getattr(result, 'stdout', '') or ''}{getattr(result, 'stderr', '') or ''}".lower()
    return bool(getattr(result, "returncode", 0)) and any(m in text for m in _NON_FF_MARKERS)


def managed_preflight(
    cwd: Path, *, commit_result: subprocess.CompletedProcess | None = None, cfg=None
) -> str | None:
    """The cut-over half of ``Engine.push_state``, run after its ``bd dolt commit``.

    ``None`` means proceed (a legacy hive, or a cut-over hive whose remote writer is not ahead).
    A string is the refusal: the commit-before-push failed in server mode, the remote epoch
    could not be checked (fail closed), or the frame was superseded and diverted — ``main`` is
    never pushed in any of these."""
    from . import fence_data, fence_data_port, guard  # lazy: only cut-over hives get past here

    try:
        state = guard.writer_state(cfg=cfg, hive_dir=Path(cwd))
    except guard.WriterUnreadable as exc:
        return f"managed push refused: {exc}"
    if state is None:
        return None
    prefix, this_frame, _writer = state
    node = fence_data_port.fence_data_for(prefix, Path(cwd))
    if not isinstance(node, FenceNode):
        return None
    if isinstance(node.engine, fence_data.BdServerEngine):
        failed = _failed_commit(commit_result)
        if failed:
            return (
                f"{prefix}: commit-before-push failed, so the guard's marks would not travel "
                f"with the write; managed push refused before data transfer.\n  bd: {failed}"
            )
    try:
        outcome = divert_if_superseded(node, frame=this_frame)
    except DivertFailed as exc:
        return f"{prefix}: {exc}"
    except (FenceError, DataUnreachable, RuntimeError) as exc:
        return (
            f"{prefix}: could not check the remote writer epoch before pushing main (fail "
            f"closed): {exc}"
        )
    if outcome.superseded:
        return outcome.describe(prefix)
    return None


# =============================================================================================
# The writer's orphan merge
# =============================================================================================


@dataclass(frozen=True)
class MergeResult:
    branch: str
    orphan_commit: str
    epoch: int
    #: ``True`` when the orphan was already contained in local ``main`` (nothing written).
    already: bool = False
    commit: str | None = None
    #: Marks the merge brought in, re-stamped to ``epoch``.
    restamped: int = 0
    parents: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict:
        return {
            "branch": self.branch,
            "orphan_commit": self.orphan_commit,
            "epoch": self.epoch,
            "already": self.already,
            "commit": self.commit,
            "restamped": self.restamped,
            "parents": list(self.parents),
        }


def merge_message(branch: str, epoch: int) -> str:
    return f"bh: merge {branch}, re-stamp its marks at epoch {int(epoch)}"


def _postflight(node: FenceNode, prev: str, orphan: str, message: str, epoch: int) -> list[str]:
    problems = []
    head = _history(node).head(node.branch)
    found = _history(node).commit(head)
    parents = tuple(sorted(found.parents)) if found else ()
    subject = found.message if found else ""
    if parents != tuple(sorted((prev, orphan))):
        problems.append(f"HEAD {head[:12]} is not the merge of {prev[:12]} and {orphan[:12]}")
    if subject != message:
        problems.append(f"HEAD subject is {subject[:80]!r}, not {message!r}")
    residue = _merge(node).residue(epoch=int(epoch))
    if residue.constraint_violations:
        problems.append("constraint violations remain in the working set")
    if residue.conflicts:
        problems.append("conflicts remain in the working set")
    if residue.off_epoch_marks:
        problems.append(f"{residue.off_epoch_marks} marks are not at the live epoch {epoch}")
    return problems


def _restore(node: FenceNode, prev: str) -> list[str]:
    """After a failed merge: abort an open merge and hard-reset local ``main`` back to ``prev``
    (the pre-merge head) through the sanctioned reset (``DoltMerge.reset_hard``), so nothing
    the failed batch committed (a non-merge re-stamp commit) can ride the next managed push.
    Returns what it did; a ``main`` it could not restore is reported, loudly, as such."""
    history = _history(node)
    try:
        head = str(history.head(node.branch))
    except StorageUnavailable:
        head = ""
    try:
        _merge(node).reset_hard(prev)
        after = str(history.head(node.branch))
    except StorageUnavailable as exc:
        return [f"MAIN NOT RESTORED to {prev} ({exc}) — do not push; reset it by hand"]
    if after != prev:
        return [f"MAIN NOT RESTORED: it is {after}, not {prev} — do not push; reset it by hand"]
    log.get_logger(__name__).warning(
        "fence_orphan_merge_restored", prev=prev, discarded=head if head != prev else ""
    )
    moved = f" (discarded {head[:12]})" if head and head != prev else ""
    return [f"local main was restored to {prev[:12]}{moved}"]


def merge_orphan(node: FenceNode, branch: str, *, frame: str) -> MergeResult:
    """Merge the published orphan ``branch`` into local ``main`` on the writer, re-stamping its
    marks at the live epoch, in one SQL session. Not pushed: publishing is the caller's
    managed push.

    Refuses (:class:`OrphanMergeRefused`, nothing written) unless: ``branch`` is an orphan name,
    this node carries all 44 triggers, its local ``bh_writer`` names ``frame``, the remote writer
    is not ahead, the orphan exists on the remote, and the merge would raise no conflict at all
    — conflicts are never resolved here, on ``bh_*`` or anywhere else. Raises
    :class:`OrphanMergeFailed` when the merge did not land as the expected merge commit (an
    open merge is aborted)."""
    if parse_orphan(branch) is None:
        raise OrphanMergeRefused(
            f"{branch!r} is not an orphan branch (frame/<id>/orphan-<epoch>-<n>); only orphans "
            "merge through this verb — never a plain vc merge"
        )
    history, merge = _history(node), _merge(node)  # refused before any I/O
    node.require_writer_ready()
    local = node.writer()
    if local is None or not frame or local.frame != frame:
        held = f"{local.frame}@{local.epoch}" if local else "nobody (not cut over)"
        raise OrphanMergeRefused(
            f"only the writer merges an orphan: local bh_writer names {held}, this frame is "
            f"{frame or '?'}"
        )
    node.fetch()
    remote = committed_writer(node, _remote_ref(node, node.branch))
    if remote is not None and remote.epoch > local.epoch:
        raise OrphanMergeRefused(
            f"this frame is superseded (remote writer {remote.frame}@{remote.epoch} > "
            f"{local.epoch}); it must divert, not merge"
        )
    merge.commit_working_set("bh: commit working set before orphan merge")
    rev = _remote_ref(node, branch)
    orphan = _remote_branches(node).get(branch, "")
    if not orphan:
        raise OrphanMergeRefused(f"no orphan {branch} on {node.remote} (after a fetch)")
    live = history.live_epoch_at(None)
    if live != local.epoch:
        raise OrphanMergeRefused(
            f"live epoch {live} does not match bh_writer epoch {local.epoch}; re-run the adopt"
        )
    if history.is_ancestor(orphan, node.branch):
        return MergeResult(branch, orphan, live, already=True)
    conflicts = merge.preview_conflicts(node.branch, rev)
    if conflicts:
        fenced = [t for t in conflicts if t.startswith("bh_")]
        never = f" (and one on {', '.join(fenced)} is never resolved at all)" if fenced else ""
        raise OrphanMergeRefused(
            f"merging {branch} would conflict on {', '.join(conflicts)}; this verb never "
            f"resolves a conflict{never}. Nothing was written."
        )
    prev = str(history.head(node.branch))
    before = history.mark_ids_at(prev)
    message = merge_message(branch, live)
    error = ""
    try:  # one session; the adapter guards every step on the merge being open
        merge.merge_restamping(rev, epoch=live, message=message)
    except SqlFailed as exc:
        error = str(exc)
    try:
        problems = _postflight(node, prev, orphan, message, live)
    except StorageUnavailable as exc:
        problems = [f"postflight unreadable: {exc}"]
    if problems:
        problems += _restore(node, prev)
        raise OrphanMergeFailed(
            f"orphan merge of {branch} did not land cleanly: {'; '.join(problems)}"
            + (f" (session: {error})" if error else "")
        )
    head = str(history.head(node.branch))
    restamped = len(history.mark_ids_at(head) - before)
    log.get_logger(__name__).info(
        "fence_orphan_merged", branch=branch, commit=head, epoch=live, restamped=restamped
    )
    return MergeResult(
        branch,
        orphan,
        live,
        commit=head,
        restamped=restamped,
        parents=(prev, orphan),
    )


# =============================================================================================
# A fenced replica's pull: fast-forward or reset to the remote, never merge (bh-cwyj6s)
# =============================================================================================
#
# ``bd dolt pull`` commits the working set first (``auto-commit before pull``, measured on bd
# 1.3.4 and again on bd 1.4.0) and then MERGES the remote into local ``main``, writing a
# ``Merge branch 'origin/main' into main`` commit. On the writer that is the price of a pull. On
# a frame that is not the writer it is pure harm: the replica's ``main`` diverges from the
# writer's with commits nobody will push, and the divergence surfaces later as a conflict (the
# factory's ``hl`` replica carried a 2026-11-29 auto-commit that conflicted on adopt; xeno-mac's
# ``bh`` remote tip was the same message). A replica has nothing of its own to keep, so this is
# the replica-side twin of the divert above: keep the local state on a branch, then reset.
#
# Every bh pull on a non-writer goes through ``Engine.pull_state``: ``bh hive sync remotes``
# (pull leg), the host daemon's ``hive.sync`` auto-pull, the claim/resume refresh, and
# ``bh host adopt`` before it moves anything (:func:`level_before_adopt`). On a FENCED replica
# (not the writer per ``write_policy.off_primary``, and not under the ``open`` write policy,
# whose replicas own commits) that pull is: level against ``<remote>/main`` (a commit bd did
# not make on its own refuses, touching nothing; otherwise the working set is committed, local
# ``main`` is kept on a dated ``bh/replica-kept/<UTC stamp>-<hash>`` branch, local only, and
# reset), then bd's own ``bd dolt pull`` (now a fast-forward), then level again in case bd still
# committed something of its own. Writers, single-host hives, forwarded checkouts and ``open``
# replicas keep the plain ``bd dolt pull``.
#
# bd's own commits, measured on bd 1.4.0 (98652e20e) and bd 1.3.4 (7ef2fd05e) with two bd
# server-mode frames sharing a ``git+file://`` remote (committer ``beads`` for bd's, the SQL user
# for the merge):
#
# * ``auto-commit before pull`` — a pull over a dirty working set commits it first (both).
# * ``Merge branch 'origin/main' into main`` (bd 1.4.0) or ``Merge branch 'main' of <remote
#   URL> into main`` (bd 1.3.4, whose pull is Dolt's own ``DOLT_PULL``) — a pull whose local main
#   is not an ancestor. Only the 1.4.0 subject was known at first, so a 1.3.4 replica that had
#   taken one plain diverging pull was refused for bd's own merge on every pull after it
#   (bh-5c9xbu). Either merge only joins the two sides: every commit on the local side is still
#   in ``<remote>/main..main`` and checked on its own.
# * ``bd init`` — a joining frame's own init commit on top of the remote it cloned (exactly
#   that subject; ``bd init`` writes no other message into the store).
# * ``bd: recompute is_blocked after pull`` — after ANY pull that changed issues, bd recomputes
#   the derived ``is_blocked`` column over the pulled range and commits when it differs. Seen
#   both after a merge (the writer added a dependency while the replica's dirty set closed its
#   target) and on a plain fast-forward over a remote whose ``is_blocked`` was stale (the
#   writer closed the target by raw SQL). The fast-forward case is the one a levelled replica
#   hits, so without it in the set the after-pull level would refuse and the replica would stop
#   syncing. Kept and reset like the others: a replica mirrors the writer, derived staleness
#   included, and the writer's next recompute repairs it. A pull that changes nothing (already
#   level) commits nothing.
#
# Left out on purpose: ``bd: recompute is_blocked (full)`` and ``doctor: recompute is_blocked for
# all issues`` are written only by an operator's ``bd recompute-blocked`` / ``bd doctor --fix``,
# never by a pull; ``bd: recheck blocked after …`` was not seen on any pull. An unrecognised
# commit refuses loudly (naming it) rather than being reset, so a missing entry costs a stopped
# replica, never lost work.

#: The dated branches a replica level keeps local commits on (local only; never pushed).
REPLICA_KEPT_PREFIX = "bh/replica-kept/"
#: The message bh commits a replica's working set with before keeping it.
REPLICA_WORKING_SET_MESSAGE = "bh: replica working set kept before pull"
#: bd's own pre-pull commit (measured: bd 1.3.4 and 1.4.0, committer ``beads``).
BD_AUTO_COMMIT = "auto-commit before pull"
#: bd's post-pull recompute of the derived ``is_blocked`` column (measured: bd 1.3.4 and 1.4.0,
#: committer ``beads``; after a merge AND on a fast-forward over a stale remote).
BD_RECOMPUTE_AFTER_PULL = "bd: recompute is_blocked after pull"
#: A joining frame's own init commit (measured: bd 1.4.0, committer ``beads``; exact subject).
BD_INIT = "bd init"
#: The merge a diverging pull writes on bd 1.4.0 (fetch, then merge the tracking ref; committer
#: the SQL user): ``Merge branch 'origin/main' into main``.
BD_MERGE_AFTER_FETCH = r"Merge branch '[A-Za-z0-9._-]+/main' into main"
#: The merge a diverging pull writes on bd 1.3.4 (``DOLT_PULL`` names the remote's URL; committer
#: the frame's Dolt user): ``Merge branch 'main' of git+file:///…/remote.git into main``.
BD_MERGE_FROM_URL = r"Merge branch 'main' of \S+ into main"

_PLAIN_NAME = re.compile(r"[A-Za-z0-9._-]+")
#: Subjects of commits bd (or this module) makes on a replica without anyone asking: the
#: pre-pull auto-commit, the merge commit a pull writes, the join's own ``bd init`` and the
#: working set this module keeps. Anything else is somebody's work and is never reset.
_BD_OWNED = (
    re.compile(re.escape(BD_AUTO_COMMIT)),
    re.compile(re.escape(BD_RECOMPUTE_AFTER_PULL)),
    re.compile(BD_MERGE_AFTER_FETCH),
    re.compile(BD_MERGE_FROM_URL),
    re.compile(re.escape(BD_INIT)),
    re.compile(re.escape(REPLICA_WORKING_SET_MESSAGE)),
)


class ReplicaStore(Protocol):
    """What a replica level needs from the replica's store (:mod:`beadhive.fence_data` engines)."""

    def query(self, sql: str) -> list[dict]: ...

    def execute(self, statements: Sequence[str]) -> None: ...

    def commit(self, message: str) -> bool: ...

    def reset_hard(self, rev: str) -> None: ...


@dataclass(frozen=True)
class LocalCommit:
    """A commit on local ``main`` that the tracking ref does not have."""

    hash: str
    message: str
    committer: str = ""

    @property
    def short(self) -> str:
        return self.hash[:8]

    def describe(self) -> str:
        subject = self.message.strip().splitlines()[0] if self.message.strip() else "(no message)"
        by = f" by {self.committer}" if self.committer else ""
        return f"{self.short} {subject!r}{by}"


class ReplicaRefused(RuntimeError):
    """Local ``main`` carries a commit bd did not make on its own; nothing was touched."""

    def __init__(self, message: str, commits: Sequence[LocalCommit]):
        super().__init__(message)
        self.commits = tuple(commits)

    def summary(self) -> str:
        """One line naming every refused commit, for a one-line warning (the message itself
        spans several lines, and a first-line reader would lose the names)."""
        named = "; ".join(c.describe() for c in self.commits) or "(none named)"
        return (
            f"not the hive's writer, and local main carries {len(self.commits)} commit(s) bd "
            f"did not make on its own: {named} — nothing kept or reset (a replica never merges)"
        )


@dataclass(frozen=True)
class ReplicaLevel:
    """What one replica level did."""

    #: Local commits that were not on the tracking ref (before the working set was committed).
    commits: tuple[LocalCommit, ...] = ()
    #: Whether the working set was dirty (and so committed onto the kept branch).
    dirty: bool = False
    #: The dated branch the local state was kept on; ``""`` when there was nothing to keep.
    kept: str = ""

    @property
    def moved(self) -> bool:
        return bool(self.kept)

    def describe(self, tracking: str) -> str:
        parts = [c.describe() for c in self.commits]
        if self.dirty:
            parts.append("the uncommitted working set")
        return (
            f"replica: kept {', '.join(parts)} on {self.kept}; local main reset to {tracking} "
            "(a replica never merges)"
        )


@dataclass
class _ReplicaOutcome:
    before: ReplicaLevel | None = None
    after: ReplicaLevel | None = None
    notes: list[str] = field(default_factory=list)


def bd_owned(message: str) -> bool:
    """Whether a commit subject is one bd (or this module) writes on a replica unasked."""
    subject = message.strip().splitlines()[0].strip() if message.strip() else ""
    return any(pattern.fullmatch(subject) for pattern in _BD_OWNED)


def _sql_quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def _plain_name(value: str, what: str) -> str:
    if not _PLAIN_NAME.fullmatch(value):
        raise ValueError(f"not a plain {what} name: {value!r}")
    return value


def tracking_ref(remote: str = "origin", branch: str = "main") -> str:
    return f"{_plain_name(remote, 'remote')}/{_plain_name(branch, 'branch')}"


def local_commits(
    store: ReplicaStore, *, remote: str = "origin", branch: str = "main"
) -> list[LocalCommit]:
    """Commits on local ``branch`` that ``<remote>/<branch>`` does not have (newest first).
    Raises whatever the store raises when the tracking ref does not exist yet."""
    tracking = tracking_ref(remote, branch)
    span = _sql_quote(f"{tracking}..{branch}")
    rows = store.query(f"SELECT commit_hash, committer, message FROM dolt_log({span})")
    return [
        LocalCommit(
            hash=str(row.get("commit_hash") or ""),
            message=str(row.get("message") or ""),
            committer=str(row.get("committer") or ""),
        )
        for row in rows
    ]


def replica_refusal_text(where: str, commits: Sequence[LocalCommit], tracking: str) -> str:
    named = "\n".join(f"    {c.describe()}" for c in commits)
    return (
        f"✗ {where}: this frame is not the hive's writer, and local main carries "
        f"{len(commits)} commit(s) bd did not make on its own:\n{named}\n"
        f"  Nothing was pulled, kept or reset. A replica has nothing of its own to keep, and a "
        f"merge here would diverge from the writer. Land that work through the writer, or move "
        f"it aside yourself (CALL DOLT_BRANCH('<name>', 'main')) and reset main to {tracking} "
        f"(CALL DOLT_RESET('--hard', '{tracking}')); then pull again."
    )


def _kept_stamp(now: dt.datetime) -> str:
    return now.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%SZ")


def level_replica(
    store: ReplicaStore,
    *,
    remote: str = "origin",
    branch: str = "main",
    where: str = "",
    clock: Callable[[], dt.datetime] | None = None,
) -> ReplicaLevel:
    """Make local ``branch`` exactly ``<remote>/<branch>`` (the tracking ref as it stands — no
    fetch), keeping any local state on a dated branch first.

    Raises :class:`ReplicaRefused` (nothing touched) when a local commit is not bd's own."""
    tracking = tracking_ref(remote, branch)
    commits = local_commits(store, remote=remote, branch=branch)
    foreign = [c for c in commits if not bd_owned(c.message)]
    if foreign:
        raise ReplicaRefused(replica_refusal_text(where or "replica", foreign, tracking), foreign)
    dirty = bool(store.query("SELECT table_name FROM dolt_status"))
    if not commits and not dirty:
        return ReplicaLevel()
    if dirty:
        store.commit(REPLICA_WORKING_SET_MESSAGE)
    head_rows = store.query(f"SELECT hashof({_sql_quote(branch)}) AS h")
    head = str(head_rows[0].get("h") or "") if head_rows else ""
    if not head:
        raise RuntimeError(f"cannot read the head of {branch}; nothing was reset")
    now = (clock or (lambda: dt.datetime.now(dt.UTC)))()
    kept = f"{REPLICA_KEPT_PREFIX}{_kept_stamp(now)}-{head[:8]}"
    store.execute([f"CALL DOLT_BRANCH({_sql_quote(kept)}, {_sql_quote(head)})"])
    store.reset_hard(tracking)
    outcome = ReplicaLevel(commits=tuple(commits), dirty=dirty, kept=kept)
    log.get_logger(__name__).warning(
        "replica_level_kept",
        where=where,
        kept=kept,
        commits=[c.short for c in commits],
        dirty=dirty,
        tracking=tracking,
    )
    return outcome


def _pull_argv() -> list[str]:
    """Display argv recorded on synthesized pull results (never executed)."""
    return [_BD_PROGRAM, "dolt", "pull"]


def _pull_result(pulled, *, stdout_extra: str = "", stderr_extra: str = "", returncode=None):
    stdout = (getattr(pulled, "stdout", "") or "") + stdout_extra
    stderr = (getattr(pulled, "stderr", "") or "") + stderr_extra
    rc = getattr(pulled, "returncode", 1) if returncode is None else returncode
    return subprocess.CompletedProcess(
        args=getattr(pulled, "args", _pull_argv()),
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
    )


def kept_lines(result: object) -> list[str]:
    """The ``replica: kept …`` lines a :func:`replica_pull` appended to its stdout."""
    stdout = getattr(result, "stdout", "")
    if not isinstance(stdout, str):
        return []
    return [line for line in stdout.splitlines() if line.startswith("replica: kept ")]


def replica_refused_result(exc: ReplicaRefused) -> subprocess.CompletedProcess:
    """A failed pull carrying the refusal (``.replica_refused`` is the exception)."""
    result = subprocess.CompletedProcess(
        args=_pull_argv(), returncode=1, stdout="", stderr=f"{exc}\n"
    )
    result.replica_refused = exc
    return result


def replica_pull(
    store: ReplicaStore,
    run_pull: Callable[[], subprocess.CompletedProcess],
    *,
    remote: str = "origin",
    branch: str = "main",
    where: str = "",
    clock: Callable[[], dt.datetime] | None = None,
) -> subprocess.CompletedProcess:
    """A fenced replica's pull: level, ``run_pull`` (bd's pull, now a fast-forward), level
    again. Returns ``run_pull``'s result with what was kept appended to stdout, or a refusal
    (exit 1, ``.replica_refused`` set) when a local commit is not bd's own."""
    tracking = tracking_ref(remote, branch)
    outcome = _ReplicaOutcome()
    try:
        outcome.before = level_replica(
            store, remote=remote, branch=branch, where=where, clock=clock
        )
    except ReplicaRefused as exc:
        return replica_refused_result(exc)
    except Exception as exc:  # noqa: BLE001 - no tracking ref yet / store unreadable
        outcome.notes.append(
            f"replica: could not level against {tracking} before pulling "
            f"({type(exc).__name__}: {str(exc)[:200]}); levelling after the pull instead"
        )
    pulled = run_pull()
    if getattr(pulled, "returncode", 1) != 0:
        lines = [o.describe(tracking) for o in (outcome.before,) if o and o.moved]
        return _pull_result(pulled, stdout_extra="".join(f"{line}\n" for line in lines))
    try:
        outcome.after = level_replica(store, remote=remote, branch=branch, where=where, clock=clock)
    except ReplicaRefused as exc:
        refused = _pull_result(
            pulled,
            stderr_extra=f"{exc}\n  (bd's pull itself landed; the level after it refused.)\n",
            returncode=1,
        )
        refused.replica_refused = exc
        return refused
    except Exception as exc:  # noqa: BLE001 - the pull itself landed; say the check did not
        outcome.notes.append(
            f"replica: could not check the pull left main level with {tracking} "
            f"({type(exc).__name__}: {str(exc)[:200]})"
        )
    lines = [o.describe(tracking) for o in (outcome.before, outcome.after) if o and o.moved]
    return _pull_result(
        pulled,
        stdout_extra="".join(f"{line}\n" for line in lines),
        stderr_extra="".join(f"⚠ {note}\n" for note in outcome.notes),
    )


# ---- wiring: is this a fenced replica, and its store ------------------------------------------


def fenced_replica(hive_dir: Path, cfg: Mapping | None = None) -> bool:
    """Whether this host is NOT the hive's writer and the hive does not run ``open``.

    ``False`` whenever that cannot be decided (no config, unreadable fence): the plain pull,
    exactly as before this change."""
    write_policy = importlib.import_module("beadhive.write_policy")
    try:
        if write_policy.off_primary(cfg=cfg, hive_dir=Path(hive_dir)) is None:
            return False
        policy = write_policy.for_dir(Path(hive_dir), cfg)
    except Exception:  # noqa: BLE001 - undecidable: today's pull
        return False
    return not (policy is not None and policy.open)


def replica_store_for(
    hive_dir: Path,
    *,
    remote: str = "",
    env: Mapping[str, str] | None = None,
    cfg: Mapping | None = None,
) -> ReplicaStore | None:
    """The replica's store when ``hive_dir`` is a fenced replica with a store on this host,
    else ``None`` (the caller pulls as before). The store lookup is filesystem-only and comes
    first, so a directory with no bd store never reads config."""
    engine_mod = importlib.import_module("beadhive.engine")
    store = fence_data.engine_for(
        Path(hive_dir),
        remote=remote or "origin",
        env=engine_mod.no_auto_push_env(env),
    )
    if store is None or not fenced_replica(Path(hive_dir), cfg):
        return None
    return store


def level_before_adopt(hive_dir: Path, *, pull_fn: Callable[[Path], object] | None = None) -> str:
    """Bring a fenced replica level with its remote before it adopts the hive (``bh host
    adopt``), so it never takes the writer role carrying a stale auto-commit. A no-op for a
    host that is already the writer, a single-host hive or a directory with no store.

    Raises :class:`ReplicaRefused` (nothing touched) on a local commit that is not bd's own.
    Any other pull failure is returned as text, not raised: the adopt decides from the remote
    it reads itself, and a cut-over adopt resets to the remote head anyway."""
    if pull_fn is None:
        config = importlib.import_module("beadhive.config")
        engine_mod = importlib.import_module("beadhive.engine")
        if replica_store_for(Path(hive_dir)) is None:
            return ""
        result = engine_mod.get_engine(config.load()).pull_state(Path(hive_dir))
    else:
        result = pull_fn(Path(hive_dir))
    refused = getattr(result, "replica_refused", None)
    if refused is not None:
        raise refused
    if getattr(result, "returncode", 0) != 0:
        text = f"{getattr(result, 'stdout', '') or ''}{getattr(result, 'stderr', '') or ''}"
        return text.strip()[:400] or f"pull exited {getattr(result, 'returncode', '?')}"
    return ""
