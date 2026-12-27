"""Removal and SAFE-prune effect coordination for managed worktrees.

This module executes effects only after the facade's inventory and :mod:`beadhive.wt_status`
policy have classified them. Terminal/reaping policy remains owned by those existing layers.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import typer

from beadhive_worktrees import (
    WorktreeHandle,
    WorktreeManagerError,
    WorktreeRemoved,
    execute_removal,
    reclaim_empty_parents,
    split_safe_skipped,
    withhold_untrustworthy,
)

from . import precious, registry, worktree_state_adapters, wt_status
from .config_consumer_ports import work_settings as config
from .modules.work.adapters import tracked_edits


def _facade():
    from . import worktree

    return worktree


def _call_facade(name, *args, **kwargs):
    return getattr(_facade(), name)(*args, **kwargs)


def _rmdir_empty_parents(*args, **kwargs):
    return _call_facade("_rmdir_empty_parents", *args, **kwargs)


def _refuse_unknown_removal(*args, **kwargs):
    return _call_facade("_refuse_unknown_removal", *args, **kwargs)


def remove(*args, **kwargs):
    return _call_facade("remove", *args, **kwargs)


def _removal_loss(*args, **kwargs):
    return _call_facade("removal_loss", *args, **kwargs)


def _prune_load_entries(*args, **kwargs):
    return _call_facade("_prune_load_entries", *args, **kwargs)


def _prune_sweep_orphans(*args, **kwargs):
    return _call_facade("_prune_sweep_orphans", *args, **kwargs)


def _prune_classify(*args, **kwargs):
    return _call_facade("_prune_classify", *args, **kwargs)


def _prune_withhold_untrustworthy(*args, **kwargs):
    return _call_facade("_prune_withhold_untrustworthy", *args, **kwargs)


def _prune_report_skipped(*args, **kwargs):
    return _call_facade("_prune_report_skipped", *args, **kwargs)


def _prune_remove_one(*args, **kwargs):
    return _call_facade("_prune_remove_one", *args, **kwargs)


def _prune_remove_all(*args, **kwargs):
    return _call_facade("_prune_remove_all", *args, **kwargs)


def prune(*args, **kwargs):
    return _call_facade("prune", *args, **kwargs)


def _worktree_lifecycle_service(*args, **kwargs):
    return _call_facade("_worktree_lifecycle_service", *args, **kwargs)


def _remove_worktree(*args, **kwargs):
    return _call_facade("_remove_worktree", *args, **kwargs)


def _leaf(*args, **kwargs):
    return _call_facade("_leaf", *args, **kwargs)


def _record_wt_event(*args, **kwargs):
    return _call_facade("_record_wt_event", *args, **kwargs)


def _record_wt_op_duration(*args, **kwargs):
    return _call_facade("_record_wt_op_duration", *args, **kwargs)


def _resolve_entry(*args, **kwargs):
    return _call_facade("_resolve_entry", *args, **kwargs)


def _run_git(*args, **kwargs):
    return _call_facade("_run_git", *args, **kwargs)


def _ref_sha(*args, **kwargs):
    return _call_facade("_ref_sha", *args, **kwargs)


def _wt_dirty(*args, **kwargs):
    return _call_facade("_wt_dirty", *args, **kwargs)


def wt_dir(*args, **kwargs):
    return _call_facade("wt_dir", *args, **kwargs)


def managed(*args, **kwargs):
    return _call_facade("managed", *args, **kwargs)


def _classify_entry(*args, **kwargs):
    return _call_facade("_classify_entry", *args, **kwargs)


def _classify_entries(*args, **kwargs):
    return _call_facade("_classify_entries", *args, **kwargs)


def sweep_verify_dirs(*args, **kwargs):
    return _call_facade("sweep_verify_dirs", *args, **kwargs)


def _warn_untrustworthy(*args, **kwargs):
    return _call_facade("_warn_untrustworthy", *args, **kwargs)


def impl__rmdir_empty_parents(leaf_path, cfg):
    """Climb from a removed worktree's parent toward the shadow root, removing now-empty
    triplet dirs — ``beadhive_worktrees.reclaim_empty_parents`` (bh-qdezo.7, moved verbatim).
    Disabled by `worktrees.rmdir_empty: false` (absent ⇒ enabled); that config read, like the
    shadow root itself, stays root's job."""
    reclaim_empty_parents(
        leaf_path,
        config.root_containing(leaf_path) or config.worktrees_root(),
        enabled=config.worktrees_cfg(cfg).get("rmdir_empty", True),
    )


#: the commit :func:`precious.record_holds` names for a detached ``HEAD``
_DETACHED = re.compile(r"a detached HEAD at ([0-9a-f]+)")


@dataclass(frozen=True)
class RemovalLoss:
    """What removing a checkout would delete for good.  True when there is something, or when
    that cannot be told."""

    files: tuple = ()
    reason: str = ""  # why it cannot be told
    commits: tuple = ()  # ``precious.LooseCommits``
    tree: str = ""  # where they are, for the command that saves them
    submodules: bool = False  # git then wants --force for the removal
    gone: str = ""  # its folder is gone: what only its record keeps, and the way back

    def __bool__(self) -> bool:
        return bool(self.files or self.commits or self.reason or self.gone)

    def describe(self, limit: int = 0, *, offer_discard: bool = True) -> str:
        """With *limit*, for a command that offers no ``--discard``, so many files are named.
        Without *offer_discard* the option is not named beside the commits either."""
        parts = []
        listed = bool(self.files or self.reason or self.gone)
        drop = "then --discard is still needed; it drops only what else is listed here"
        if self.files:
            parts.append(f"it holds files that may exist nowhere else: {self.named(limit)}")
        for loose in self.commits:
            if loose.save:
                released = drop if listed else "releases the worktree"
                after = released
                if not (listed or loose.save_releases):
                    after = "then --discard is still needed"
                saved = f" ({after})" if offer_discard else ""
                published = f" ({released})" if offer_discard else ""
                push = "; it has no remote"
                if loose.push:
                    push = f", or publish them to its remote with `{loose.push}`{published}"
                parts.append(
                    f"{loose.held_by} holds {loose.count} commit(s) that no remote branch "
                    f"reaches, the newest {loose.sha}; keep a copy on this machine with "
                    f"`{loose.save}`{saved}{push}"
                )
                parts += loose.tagged
                continue
            parts.append(
                f"{loose.held_by} holds {loose.count} commit(s) that no branch, tag, stash or "
                f"remote reaches, the newest {loose.sha}; save them with "
                f"`git -C {shlex.quote(self.tree)} branch saved/{loose.sha[:12]} {loose.sha}`"
            )
        if self.reason:
            parts.append(self.reason)
        if self.gone:
            parts.append(self.gone)
        return "; ".join(parts)

    def deleted(self) -> str:
        """What ``--discard`` let go, for the message after the removal."""
        parts = [self.named()] if self.files else []
        parts += [f"{loose.count} commit(s) up to {loose.sha}" for loose in self.commits]
        if self.reason:
            parts.append(f"removed without a complete check: {self.reason}")
        if self.gone:  # the id finds the commit again in another clone
            at = "".join(f", detached HEAD at {sha}" for sha in _DETACHED.findall(self.gone))
            parts.append(f"the record of a worktree whose folder is gone{at}")
        return "; ".join(parts)

    def named(self, limit: int = 0) -> str:
        return precious.describe(self.files, limit or len(self.files))

    def only_commits(self) -> bool:
        """Whether saving the commits is all it takes: nothing else holds the worktree."""
        saved = all(loose.releases for loose in self.commits)
        return bool(self.commits) and saved and not (self.files or self.reason or self.gone)

    def records(self) -> list[dict]:
        """For ``--json``: the files, then the commits under the same keys."""
        files = [{"path": f.path, "bytes": f.bytes, "note": f.note} for f in self.files]
        return files + [
            {
                "path": c.at,
                "bytes": 0,
                "note": f"{c.count} commit(s) held by {c.held_by}",
                "commit": c.sha,
                "count": c.count,
            }
            for c in self.commits
        ]


def impl_removal_loss(
    cfg, entry, path, *, uncommitted: bool = False, purge: bool = False
) -> RemovalLoss:
    """Judge the checkout at *path* by :func:`precious.scan_worktree` and
    :func:`precious.loose_commits`.  With ``uncommitted`` its tracked changes and untracked files
    count too.  Commits and changes are asked about after the scan, so work written while it ran
    is seen.  With ``purge`` the path is a main clone about to be deleted: the files bh and bd
    write again do not count, and its commits are the retire assessment's to judge, since every
    ref goes with it.  A path that does not exist holds what its record alone keeps."""
    if not purge and (records := _gone_records(entry, path)):
        return _records_loss(registry.hive_dir(entry), records)
    try:
        os.stat(path)
    except FileNotFoundError:
        return RemovalLoss()
    except OSError as exc:
        return RemovalLoss(reason=f"it could not be read ({type(exc).__name__})")
    files: list = []
    reasons = []
    try:
        found = precious.scan_worktree(path, config, cfg, entry)
        if purge:
            found = precious.purge_findings(path, found)
    except Exception as exc:  # noqa: BLE001 — in doubt, keep the tree
        reasons.append(f"its ignored files could not be scanned ({type(exc).__name__})")
    else:
        files += [item for item in found if item.category != "unscanned"]
        reasons += [
            f"{item.path} could not be scanned ({item.note})"
            for item in found
            if item.category == "unscanned"
        ]
        hidden, unchecked = _hidden_findings(path)
        files += [item for item in hidden if item.path not in {held.path for held in files}]
        reasons += unchecked
    commits: list = []
    if not purge:
        try:
            commits = precious.loose_commits(path)
        except Exception as exc:  # noqa: BLE001 — in doubt, keep the tree
            reasons.append(f"its HEAD could not be read ({type(exc).__name__})")
    submodules = False
    try:
        commits += precious.submodule_commits(path)
        submodules = precious.has_submodules(path)
    except Exception as exc:  # noqa: BLE001 — in doubt, keep the tree
        why = exc if isinstance(exc, ValueError) else type(exc).__name__
        reasons.append(f"its submodules could not be read ({why})")
        submodules = True
    if uncommitted and _wt_dirty(str(path)):
        try:
            changed = precious.uncommitted(path)
        except Exception:  # noqa: BLE001 — in doubt, keep the tree
            changed = []
        listed = {item.path for item in files}
        files += [item for item in changed if item.path not in listed]
        if not changed:
            reasons.append("its uncommitted changes could not be read")
    return RemovalLoss(tuple(files), "; ".join(reasons), tuple(commits), str(path), submodules)


def _gone_records(entry, path) -> list:
    """The records of the worktree at *path* when its folder or ``.git`` file is gone; git can
    hold more than one.  A hive that git cannot read has none to drop."""
    if entry is None or precious.has_dot_git(path):
        return []
    try:
        wanted = os.path.realpath(path)
        found = precious.gone_worktrees(registry.hive_dir(entry))
    except Exception:  # noqa: BLE001 — no record is read, so none is dropped
        return []
    return [gone for gone in found if os.path.realpath(gone.path) == wanted]


def has_record(entry, path) -> bool:
    return bool(_gone_records(entry, path))


@dataclass(frozen=True)
class _Droppable:
    """A record that may be deleted.  Made only for one judged plainly empty, or given up with
    ``--discard``."""

    gone: precious.GoneWorktree


@dataclass(frozen=True)
class _Judgement:
    """What one record was found to be: ``droppable``, or holding ``loss``.  A held one that
    ``changed`` under its checks is still held."""

    loss: RemovalLoss = RemovalLoss()
    changed: bool = False
    droppable: _Droppable | None = None


def _judge(main: Path, gone) -> _Judgement:
    holds = precious.record_holds(gone)
    if not holds:
        return _Judgement(droppable=_Droppable(gone))
    return _Judgement(loss=_held_loss(main, gone, holds), changed=precious.changed(gone))


def _held_loss(main: Path, gone, holds) -> RemovalLoss:
    path, root = precious._quote(str(gone.path)), precious._quote(str(main))
    found = f" and its record holds {', '.join(holds.found)}" if holds.found else ""
    way = f"bring it back with `mkdir -p {path} && git -C {root} worktree repair`"
    if holds.unreadable_index:  # nothing staged can be read from it; keep it all the same
        keep = f"{gone.path}.index-broken"
        number = 1
        while os.path.lexists(keep):  # never over an earlier copy
            number += 1
            keep = f"{gone.path}.index-broken-{number}"
        keep, index = precious._quote(keep), precious._quote(str(gone.record / "index"))
        start = f"cp {index} {keep} && git -C {path} read-tree HEAD"
        way += f", then `test -e {keep} || {{ {start}; }}` starts a new index"
    way += f", then `git -C {path} checkout-index -a` writes its files back as last staged"
    way += f" (a moved folder: `git -C {root} worktree repair <new path>`)"
    text = f"its folder is gone{found}; {way}"
    return RemovalLoss(commits=holds.commits, tree=str(gone.path), gone=text)


def _records_loss(main: Path, records: list) -> RemovalLoss:
    """What the records of one path hold, together."""
    return _together([_judge(main, gone) for gone in records])


def _together(judged: list) -> RemovalLoss:
    losses = [item.loss for item in judged if item.loss]
    if not losses:
        return RemovalLoss()
    return RemovalLoss(
        commits=tuple(commit for loss in losses for commit in loss.commits),
        tree=losses[0].tree,
        gone="; ".join(loss.gone for loss in losses),
    )


def _drop_record(record: _Droppable) -> bool:
    """Delete the judged record itself.  Never through git by path: that takes the first record
    naming the path, and the folder with it.  The record is first moved out of ``worktrees/``,
    where neither ``git worktree add`` nor ``repair`` sees it, and checked once more there; a
    folder that has returned gets it back.  False when it was kept."""
    gone = record.gone
    if not precious.still_gone(gone, gone.record):
        return False
    try:
        parent = gone.record.parent.parent / "bh"
        parent.mkdir(exist_ok=True)
        parking = Path(tempfile.mkdtemp(prefix="dropping-", dir=parent))
    except OSError:
        return False
    parked = parking / gone.record.name
    try:
        os.rename(gone.record, parked)
    except OSError:  # another process took it first
        parking.rmdir()
        return False
    if precious.still_gone(gone, parked):
        shutil.rmtree(parking, ignore_errors=True)
        return True
    try:
        # ``git gc`` and ``prune`` remove it when the parked record was the only one
        gone.record.parent.mkdir(exist_ok=True)
        os.rename(parked, gone.record)
        parking.rmdir()
    except OSError:
        # a new record took its place while it was away: the judged, empty one is done with
        if os.path.lexists(gone.record) and precious.same_record(gone, parked):
            shutil.rmtree(parking, ignore_errors=True)
            return False
        typer.echo(f"⚠ a worktree record changed while it was dropped; kept at {parked}", err=True)
    return False


def _drop_gone(main: Path, path: Path, records: list, *, discard: bool) -> WorktreeRemoved:
    """The removal of a worktree whose folder is gone: its records, and nothing on disk.  Without
    ``discard`` each is judged again here, and only a plainly empty one goes."""
    droppable = [_Droppable(g) if discard else _judge(main, g).droppable for g in records]
    if not all([item is not None and _drop_record(item) for item in droppable]):
        why = "its record holds something, is locked, or changed since it was checked; it was kept"
        typer.echo(f"✗ {path}: {why}", err=True)
        raise WorktreeManagerError(path, 1, why)
    return WorktreeRemoved(WorktreeHandle.for_removal(main, path))


def impl_drop_empty_records(main: Path) -> set[str]:
    """Drop each record of *main* whose folder is gone and that is plainly empty, as ``git
    worktree prune`` would.  The others stay.  Returns the paths left with no record."""
    try:
        gone = precious.gone_worktrees(main)
    except Exception:  # noqa: BLE001 — nothing read, nothing dropped
        return set()
    dropped, kept = set(), set()
    for item in gone:
        droppable = _judge(main, item).droppable
        done = droppable is not None and _drop_record(droppable)
        (dropped if done else kept).add(str(item.path))
    return dropped - kept


def impl_free_for_attach(entry, main: Path, target: Path, branch: str) -> None:
    """Before *branch* is attached at *target*: drop the records of gone folders that are in the
    way, those at that path or on that branch, and refuse when one holds anything."""
    try:
        gone = precious.gone_worktrees(main)
    except Exception:  # noqa: BLE001 — nothing is dropped; git says why the attach fails
        return
    wanted = os.path.realpath(target)
    in_the_way = [
        item
        for item in gone
        if not item.locked and (os.path.realpath(item.path) == wanted or item.branch == branch)
    ]
    judged = [(item, _judge(main, item)) for item in in_the_way]
    for item, found in judged:
        # one that changed under its checks is another process's: neither refused nor dropped,
        # and git says why the attach fails
        if found.loss and not found.changed:
            loss = found.loss
            give_up = f"git -C {precious._quote(str(main))} worktree remove "
            give_up += precious._quote(str(item.path))
            if os.path.realpath(item.path) == wanted:
                prefix = entry.get("prefix", "")
                leaf = precious._quote(target.name)
                give_up = f"{config.BINARY_ALIAS} worktree rm {leaf} --hive {prefix}"
                give_up += " --discard"
            typer.echo(
                f"✗ not attaching {branch} at {target}: {item.path}: {loss.describe()}\n"
                f"  Nothing was changed. To give it up: `{give_up}`",
                err=True,
            )
            raise typer.Exit(1)
    for _, found in judged:
        if found.droppable:
            _drop_record(found.droppable)


def _hidden_findings(path) -> tuple[list, list[str]]:
    """The edits of the checkout at *path* that ``git status`` does not show (bh-0vrrr3), or why
    they could not be looked for."""
    root = Path(path)
    try:
        edited = tracked_edits.hidden_edits(root)
    except Exception as exc:  # noqa: BLE001 — in doubt, keep the tree
        return [], [f"its files hidden from git status could not be checked ({type(exc).__name__})"]
    note = "edited, hidden from git status"
    return [
        precious.PreciousFile(precious._printable(item), _size(root / item), "precious", None, note)
        for item in edited
    ], []


def _size(path: Path) -> int:
    try:
        return path.lstat().st_size
    except OSError:
        return 0


def impl_removal_blocker(path) -> str:
    """Why the checkout or clone at *path* cannot be deleted whole, else ``""``.  Asked before
    a removal, which would otherwise stop part way with git's own error."""
    target = Path(path)
    if target.is_symlink():
        return "it is a symbolic link, which would not be removed cleanly"
    if not target.is_dir():
        return ""
    try:
        pointer = (target / ".git").read_text(encoding="utf-8").partition("gitdir:")[2].strip()
        if pointer and (target / pointer / "locked").exists():
            return "it is locked (`git worktree unlock` releases it)"
    except (OSError, UnicodeError):
        pass  # not a linked worktree
    sealed: list[str] = []
    for directory, _folders, _files in os.walk(
        target, onerror=lambda error: sealed.append(str(error.filename))
    ):
        if not os.access(directory, os.R_OK | os.W_OK | os.X_OK):
            sealed.append(directory)
        if sealed:
            break
    if sealed:  # also the last folder, which only the error handler saw
        where = precious._printable(os.path.relpath(sealed[0], target))
        return f"a folder in it cannot be read or changed: {where}"
    return ""


def impl__refuse_unknown_removal(cfg, entry, target: Path, *, force: bool) -> None:
    """Refuse to remove a worktree whose bead could not be RESOLVED (bh-167s0), unless forced.

    ``rm`` names one target, so "unattended" does not bite here the way it does for ``prune`` —
    but the operator's premise does.  Whoever types ``rm`` decided this seat was disposable, and
    on the hive that produced this bead that decision would have been made against rows reading
    ACTIVE that were neither active nor readable.  An UNKNOWN row means bh cannot say what is on
    that branch; refusing is the only answer that is not a guess.

    ``--force`` still removes it, deliberately: the operator may know exactly what this is (they
    just retired the prefix, say), and a preflight that cannot be overridden becomes a preflight
    people route around.  The refusal names ``--force`` so the escape is not a secret.

    A path that is not a managed worktree has no bead to resolve and passes.  A failure while
    deciding refuses, with the same ``--force`` escape: what cannot be told is kept.
    """
    if force:
        return
    try:
        rows = [r for r in managed(cfg) if Path(r[1]) == target]
        if not rows:
            return
        statuses = _classify_entry(entry, rows, cfg)
    except Exception as exc:  # noqa: BLE001 — in doubt, keep the tree
        typer.echo(
            f"✗ refusing to remove {target}: it could not be checked ({type(exc).__name__}); "
            f"`{config.BINARY_ALIAS} worktree status` shows why, `--force` removes it anyway.",
            err=True,
        )
        raise typer.Exit(1) from exc
    unknown = wt_status.untrustworthy(statuses)
    if not unknown:
        return
    st = unknown[0]
    typer.echo(
        f"✗ refusing to remove {target}: its bead ({st.bead_id}) could NOT BE RESOLVED, so bh "
        f"cannot tell you whether this worktree holds unmerged work.",
        err=True,
    )
    if st.unknown_reason:
        typer.echo(f"    {st.unknown_reason}", err=True)
    typer.echo(
        "  Resolve the hive's bead store (or the branch name) and re-check with "
        f"`{config.BINARY_ALIAS} worktree status`; `--force` removes it anyway.",
        err=True,
    )
    raise typer.Exit(1)


def impl_remove(hive, ref, force=False, as_json=False, *, discard=False, judged=False):
    """Remove one managed worktree through the selected ``worktrees.manager``. The branch is the
    durable artifact here (a bead's history lives on it) and a manager's ``remove`` never
    deletes it — never call this for a disposable prune removal (see `prune`). `as_json`
    (bh-73rz.4) emits the same `{op, hive, path, removed}` machine-readable shape an external
    orchestrator's preview→create→…→remove flow parses, mirroring `add --json`.

    The claim-record resolve/retire sequencing around the ONE removal effect
    (`_remove_worktree`, which releases any recorded presentation binding before the native
    remove per E30/bh-cb4jo.2) is `beadhive_worktrees.execute_removal` (bh-qdezo.7, moved
    verbatim); telemetry, the CLI exit-code contract, and metadata invalidation stay here.

    A worktree holding files or commits found nowhere else is refused unless ``discard``, which
    ``force`` never implies (bh-9yrn.4).  ``judged`` is a caller that has just done that check
    itself."""
    cfg = config.load()
    entry = _resolve_entry(cfg, hive)
    main = registry.hive_dir(entry)
    target = wt_dir(entry, _leaf(ref))

    hive_key = registry.hive_key(entry)
    hive = str(entry.get("prefix", ""))
    # read once, before any judgement: a folder that returns meanwhile must not turn this into a
    # removal by path, which would delete it
    records = _gone_records(entry, target)
    _refuse_unknown_removal(cfg, entry, target, force=force)
    blocker = impl_removal_blocker(target)
    loss = RemovalLoss() if judged else _removal_loss(cfg, entry, target)
    if loss and loss.submodules:  # --force, which submodules need, takes the changes too
        loss = _removal_loss(cfg, entry, target, uncommitted=True)
    if blocker and not (loss and not discard):
        if as_json:
            refused = {"op": "rm", "hive": hive_key, "path": str(target), "removed": False}
            typer.echo(json.dumps({**refused, "reason": blocker}, indent=2))
        typer.echo(f"✗ refusing to remove {target}: {blocker}\n  Nothing was removed.", err=True)
        raise typer.Exit(1)
    if loss and not discard:
        note = ""
        if not force and loss.submodules and precious.clean_beside_submodules(target):
            force = True
        elif not force and _wt_dirty(str(target)):  # git would refuse the command without it
            force, note = True, " (--force: it also has uncommitted changes, deleted with it)"
        command = f"worktree rm {target.name} --hive {hive}{' --force' if force else ''} --discard"
        if as_json:
            typer.echo(
                json.dumps(
                    {
                        "op": "rm",
                        "hive": hive_key,
                        "path": str(target),
                        "removed": False,
                        "held": loss.records(),
                        "reason": loss.describe(),
                    },
                    indent=2,
                )
            )
        way = f"or delete it with: `{config.BINARY_ALIAS} {command}`{note}"
        if loss.only_commits() and not note:  # once saved, no --discard is needed
            plain = f"worktree rm {target.name} --hive {hive}{' --force' if force else ''}"
            way = f"then run `{config.BINARY_ALIAS} {plain}`, {way}"
        if blocker:
            way = f"--discard cannot delete it either: {blocker}"
        typer.echo(
            f"✗ refusing to remove {target}: {loss.describe()}\n  Nothing was removed. Save what "
            f"you need, {way}",
            err=True,
        )
        raise typer.Exit(1)
    # git refuses any worktree with submodules; --discard has answered for what is in them
    if discard and loss and loss.submodules and not force:
        force = precious.clean_beside_submodules(target)
    started = time.monotonic()

    def removal():
        if records:  # --discard gives up what a check named, no more
            named = discard and (judged or bool(loss.gone))
            return _drop_gone(main, target, records, discard=named)
        return _remove_worktree(cfg, entry, main, target, force=force)

    outcome = execute_removal(
        removal,
        claim_records=worktree_state_adapters.CLAIM_RECORDS,
        target=target,
    )
    elapsed = time.monotonic() - started
    if not outcome.ok:
        _record_wt_event("remove", "error", hive=hive, leaf=target.name)
        _record_wt_op_duration("remove", elapsed, "error", hive=hive, leaf=target.name)
        raise typer.Exit(outcome.returncode)
    _rmdir_empty_parents(target, cfg)
    _record_wt_op_duration("remove", elapsed, "ok", hive=hive, leaf=target.name)
    _record_wt_event("remove", hive=hive, leaf=target.name)
    from . import metadata

    metadata.invalidate(cfg, registry.hive_key(entry))  # branch/worktree churn on this hive
    if as_json:
        done = {"op": "rm", "hive": hive_key, "path": str(target), "removed": True}
        if loss:
            done["discarded"] = loss.records()
        typer.echo(json.dumps(done, indent=2))
        return
    typer.echo(f"✓ removed {target}")
    if loss:
        typer.echo(f"  discarded: {loss.deleted()}")


def impl__prune_load_entries(cfg) -> tuple:
    """`(mains, keys, entries_by_prefix)` lookup tables, keyed by hive prefix, for every
    managed_repos entry — the per-hive tables `prune` needs regardless of `--hive` scoping."""
    mains: dict[str, Path] = {}
    keys: dict[str, str] = {}
    entries_by_prefix: dict[str, dict] = {}
    for e in cfg.get("managed_repos", []) or []:
        p = str(e["prefix"])
        mains[p] = registry.hive_dir(e)
        keys[p] = registry.hive_key(e)
        entries_by_prefix[p] = e
    return mains, keys, entries_by_prefix


def impl__prune_sweep_orphans(entries_by_prefix: dict, want: str | None) -> int:
    """Reap orphaned ephemeral verify-* clean-checkout dirs across in-scope hives (bh-nikb) before
    classification: they are not classifier rows to prune (detached, no bead) — the marker-based
    liveness sweep shared with `clean_checkout` is what reclaims them. Live ones are always spared
    and simply show up as DETACHED skips. Returns the number reaped."""
    return sum(
        sweep_verify_dirs(e) for p, e in entries_by_prefix.items() if want is None or p == want
    )


def impl__prune_classify(cfg, entries_by_prefix: dict, rows: list) -> tuple:
    """Classify every candidate row concurrently. Returns `(safe_set, skipped)` — the
    SAFE-to-remove and NOT-SAFE ``WtStatus`` lists.

    The concurrent classification stays root-adjacent orchestration (it drives git/bd I/O
    through the classifier); the post-classification split itself is
    ``beadhive_worktrees.split_safe_skipped`` (bh-qdezo.7, moved verbatim)."""
    prefixes = list(dict.fromkeys(r[0] for r in rows))
    entries = [entries_by_prefix[prefix] for prefix in prefixes if prefix in entries_by_prefix]
    rows_by_prefix: dict[str, list] = {}
    for row in rows:
        rows_by_prefix.setdefault(row[0], []).append(row)
    statuses_by_prefix = _classify_entries(cfg, entries, rows_by_prefix)

    all_statuses = [status for prefix in prefixes for status in statuses_by_prefix.get(prefix, [])]
    return split_safe_skipped(all_statuses)


def impl__prune_withhold_untrustworthy(
    safe_set: list, skipped: list
) -> tuple[list, list, set[str]]:
    """Drop every hive carrying an UNKNOWN row out of the removal set (bh-167s0) —
    ``beadhive_worktrees.withhold_untrustworthy`` (bh-qdezo.7, moved verbatim; see that
    function's docstring for the bh-167s0 rationale)."""
    return withhold_untrustworthy(safe_set, skipped)


def impl__prune_report_skipped(skipped: list) -> None:
    """Echo the '<n> skipped (not SAFE)' block `prune` renders both on the early "nothing to
    prune" return and after a real removal pass."""
    if skipped:
        typer.echo(f"  {len(skipped)} skipped (not SAFE):")
        for s in skipped:
            if getattr(s, "precious", ()):
                paths = precious.describe(s.precious)
                base = s.underlying or s.classification
                typer.echo(f"    {s.leaf}  HELD (base: {base}; precious: {paths})")
            else:
                why = getattr(s, "unlanded_reason", "")
                typer.echo(f"    {s.leaf}  {s.classification}{f'  {why}' if why else ''}")


def _held_reason(cfg, entry, path) -> str:
    """Why the ignored files or unnamed commits of the worktree at *path* keep it, else ``""``."""
    return _removal_loss(cfg, entry, path).describe(20)


def impl__prune_remove_one(cfg, entries_by_prefix: dict, main: Path, st) -> bool:
    """Remove one SAFE worktree through the selected ``worktrees.manager``, recording telemetry
    and deleting the now-merged branch afterwards. Returns True iff removal succeeded
    (outcome == "ok").

    The claim-record resolve/retire sequencing around the ONE removal effect is
    ``beadhive_worktrees.execute_removal`` (bh-qdezo.7, moved verbatim, same as `impl_remove`);
    telemetry, CLI echo, and the post-removal branch delete stay here."""
    prefix = st.hive
    entry = entries_by_prefix.get(prefix)

    records = _gone_records(entry, st.path)  # its folder went since it was classified
    why = _held_reason(cfg, entry, st.path)  # again: an ignored file may have arrived since
    # asked last, right before the removal: work written during the scan is seen
    if not why and (_ref_sha(main, f"refs/heads/{st.branch}") != st.tip or _wt_dirty(st.path)):
        why = "changed since it was checked"
    if why:
        typer.echo(f"  kept {st.path}  [{st.branch}]: {why}")
        return False

    started = time.monotonic()

    # SAFE (closed + merged + clean) → the branch is disposable; the manager removes only the
    # linked worktree and the `git update-ref -d` step below retires the branch. A row whose hive
    # left managed_repos still goes through the same release-then-remove effect (E30).
    def removal():
        if records:
            return _drop_gone(main, Path(st.path), records, discard=False)
        return _remove_worktree(cfg, entry, main, Path(st.path), st.branch, force=True)

    result = execute_removal(
        removal,
        claim_records=worktree_state_adapters.CLAIM_RECORDS,
        target=Path(st.path),
    )
    outcome = "ok" if result.ok else "error"
    elapsed = time.monotonic() - started
    if outcome == "ok":
        typer.echo(f"  removed {st.path}  [{st.branch}]")
    else:
        # A failure retains its captured stderr when the facade runner supplied it; this line
        # also prevents a misleading "removed" claim.
        typer.echo(
            f"  failed to remove {st.path}  [{st.branch}]: "
            f"{result.error or 'git worktree remove failed'}"
        )
    _record_wt_event("prune", outcome, hive=prefix, leaf=st.leaf)
    _record_wt_op_duration("prune", elapsed, outcome, hive=prefix, leaf=st.leaf)
    if outcome != "ok":
        return False
    _rmdir_empty_parents(st.path, cfg)
    # A SAFE tree is already merged, so once its worktree is gone the branch is dead weight.
    # Best-effort: a stray branch never blocks the prune loop. Naming the classified tip makes
    # git refuse when the branch has moved on; unlike `branch -D`, it does not refuse a branch
    # that another worktree has checked out.
    ref = f"refs/heads/{st.branch}"
    users = _run_git(
        ["git", "-C", str(main), "for-each-ref", "--format=%(worktreepath)", ref],
        check=False,
        capture=True,
    )
    if users.returncode != 0 or (users.stdout or "").strip():
        typer.echo(f"  kept branch {st.branch}: another worktree has it checked out")
        return True
    _run_git(
        ["git", "-C", str(main), "update-ref", "-d", ref, st.tip],
        check=False,
    )
    return True


def impl__prune_remove_all(
    cfg, mains: dict, keys: dict, entries_by_prefix: dict, safe_set: list
) -> int:
    """Remove every SAFE worktree and invalidate cached metadata for every hive touched. Returns
    the removed count."""
    from . import metadata

    removed_count = 0
    for st in safe_set:
        main = mains.get(st.hive)
        if main is None:
            continue
        if _prune_remove_one(cfg, entries_by_prefix, main, st):
            removed_count += 1

    for prefix in {s.hive for s in safe_set}:
        if prefix in keys:
            metadata.invalidate(cfg, keys[prefix])

    return removed_count


def impl_prune(hive=""):
    """Remove ONLY managed worktrees classified SAFE (closed + merged + clean).

    Uses the classifier to determine which worktrees are safe to remove on each run — no
    confirmation prompt and no --force flag are exposed: ``ws worktree status`` is the
    operator's pre-flight view.

    Scoping: ``--hive <id>`` limits to one hive; omit to prune all managed hives.

    Mode 1 (shared per-hive observaloop profile): this function deliberately does NOT tear down
    the hive's observaloop profile.  The profile is shared across all of the hive's worktrees and
    must remain up until the hive itself is retired — use ``ws observaloop down`` for that.
    Do NOT add per-worktree or per-prune observaloop teardown here; doing so would break the
    shared-profile contract and stop telemetry routing for any remaining worktrees or processes.

    Removal runs through the selected ``worktrees.manager`` (native git) and then deletes the
    now-merged branch (`git branch -D`) — SAFE means merged, so the branch is disposable.
    """
    cfg = config.load()
    want = str(registry.resolve_hive(cfg, hive)["prefix"]) if hive else None

    mains, keys, entries_by_prefix = _prune_load_entries(cfg)

    swept = _prune_sweep_orphans(entries_by_prefix, want)
    if swept:
        typer.echo(f"  reaped {swept} orphaned verify-* checkout(s)")

    all_rows = managed(cfg)
    rows = [r for r in all_rows if want is None or r[0] == want]

    # Drop the records of gone folders BEFORE classifying, for every hive in scope (bh-exe8):
    # a stale registration would otherwise fail on every run.  One at a time and only when
    # plainly empty (bh-foutnw); a held one stays and classifies HELD.
    dropped: set[str] = set()
    for prefix in {r[0] for r in rows}:
        main = mains.get(prefix)
        if main is not None:
            dropped |= impl_drop_empty_records(main)
    rows = [r for r in rows if r[1] not in dropped]

    safe_set, skipped = _prune_classify(cfg, entries_by_prefix, rows)
    safe_set, skipped, tainted = _prune_withhold_untrustworthy(safe_set, skipped)

    if not safe_set:
        typer.echo("no SAFE worktrees to prune")
        _prune_report_skipped(skipped)
        if tainted:
            _warn_untrustworthy(skipped)
            raise typer.Exit(1)
        return

    removed_count = _prune_remove_all(cfg, mains, keys, entries_by_prefix, safe_set)

    typer.echo(f"✓ pruned {removed_count} SAFE worktree(s)")
    _prune_report_skipped(skipped)
    if tainted:
        # Non-zero even though something WAS pruned: an unattended caller that only reads the
        # exit code must not come away believing the run was complete when a whole hive was
        # withheld. A partial prune reported as success is the same class of lie this bead is
        # about — a failure rendered as a normal result.
        _warn_untrustworthy(skipped)
        raise typer.Exit(1)


# ---- automatic reclaim + live-count cap (bh-qbu9t) --------------------------------------------


def impl_reclaim_merged(hive, ref) -> bool:
    """Remove a MERGED bead's or epic's worktree after a clean ``work merge`` / ``finish`` /
    ``land``. The branch stays; an epic's caller deletes it, and only when this returned True.
    Never loses work: a tree with uncommitted or untracked changes (``git status --porcelain``)
    or an unreadable status is kept with a warning, and so is one ``removal_loss`` holds, as
    ``prune``: ignored files worth keeping (ordinary output like ``.venv`` does not count),
    commits no branch, tag, stash or remote reaches, or something that cannot be read.
    Returns True iff the worktree was removed or already absent."""
    cfg = config.load()
    entry = _resolve_entry(cfg, hive)
    target = wt_dir(entry, _leaf(ref))
    if not target.exists():
        if not (records := _gone_records(entry, target)):
            return True
        judged = [_judge(registry.hive_dir(entry), gone) for gone in records]
        if loss := _together(judged):
            typer.echo(f"⚠ kept the record of {target}: {loss.describe()}", err=True)
            return False
        return all([_drop_record(item.droppable) for item in judged])
    # The scan first and the status last: work written while the scan ran is still seen.
    loss = _removal_loss(cfg, entry, target)
    held = loss.describe()
    # Explicit flags: the user's git config can hide untracked files and submodule edits.
    flags = ["--porcelain", "--untracked-files=normal", "--ignore-submodules=none"]
    # quotepath: a name that is not UTF-8 must arrive as an escape, not fail to decode.
    status = ["git", "-C", str(target), "-c", "core.quotepath=true", "status", *flags]
    res = _run_git(status, check=False, capture=True)
    dirty = res.returncode != 0 or bool((getattr(res, "stdout", "") or "").strip())
    if dirty or held:
        why = "; ".join(
            part for part in ("uncommitted changes (or unreadable status)" * dirty, held) if part
        )
        flag = " --force" * (dirty or loss.submodules)
        flag += " --discard" * (bool(loss) and not loss.only_commits())
        typer.echo(
            f"⚠ kept {target} and its branch: {why}; the branch is merged — save what you need, "
            f"then `{config.BINARY_ALIAS} worktree rm {target.name} --hive {entry['prefix']}"
            f"{flag}`",
            err=True,
        )
        return False
    try:
        remove(hive, ref, True, judged=True)
    except Exception:  # noqa: BLE001 — the merge already succeeded; reclaim is best-effort
        typer.echo(f"⚠ merged, but could not remove {target}", err=True)
        return False
    return True


def impl_live_worktree_dirs(root: Path) -> list[Path]:
    """Linked-worktree directories under the shadow ``root`` (``<provider>/<org>/<repo>/<leaf>``
    with a ``.git`` entry) — bead trees and verify-* checkouts alike, registered or not. A
    cheap filesystem scan: no git or tracker calls, safe on every provision."""
    if not root.is_dir():
        return []
    return [leaf for leaf in sorted(root.glob("*/*/*/*")) if (leaf / ".git").exists()]


def impl_enforce_live_cap(cfg) -> None:
    """Refuse to provision a NEW worktree once ``worktrees.max_live`` trees already exist.

    At the cap it first reclaims what is provably disposable — orphaned verify-* checkouts and
    SAFE (closed + merged + clean) bead trees, exactly ``prune``'s classifier, so nothing with
    uncommitted or unmerged work is touched — and re-counts. Only if the host is still full does
    it refuse, with the count, the cap and the ways out. ``0`` disables the cap."""
    cap = config.worktrees_max_live(cfg)
    if cap <= 0:
        return
    root = config.worktrees_root(cfg)
    roots = config.worktrees_roots(cfg)  # includes an in-use macOS legacy $TMPDIR root
    live = [d for r in roots for d in impl_live_worktree_dirs(r)]
    if len(live) < cap:
        return
    typer.echo(
        f"• {len(live)} live worktrees under {root} (worktrees.max_live={cap}) — "
        "reclaiming clean, merged trees first",
        err=True,
    )
    try:
        prune()
    except Exception:  # noqa: BLE001 — a failed reclaim falls through to the refusal
        pass
    remaining = sum(len(impl_live_worktree_dirs(r)) for r in roots)
    if remaining < cap:
        return
    typer.echo(
        f"✗ refusing to provision another worktree: {remaining} live under {root} "
        f"(cap worktrees.max_live={cap}) and none are clean + merged to reclaim.\n"
        f"  Fix one: finish or `{config.BINARY_ALIAS} work abandon <id> --rm` stale beads "
        "(it refuses while a tree holds files found nowhere else; "
        f"see `{config.BINARY_ALIAS} worktree status`) · raise the cap with "
        f"`{config.BINARY_ALIAS} config set worktrees.max_live <n> --scope host` "
        "(0 disables it; or BH_WORKTREES_MAX_LIVE)",
        err=True,
    )
    raise typer.Exit(1)
