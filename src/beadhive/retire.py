"""retire.py — guarded teardown for the retire and reclaim flows.

Before a hive's clone is removed, every managed worktree must be torn down cleanly.
Dirty worktrees (uncommitted changes) are never force-removed — they are surfaced in the
result so the caller (``bh hive retire`` / ``bh hive reclaim``) can gate on them or request
explicit consent.

``managed_repos`` is FLEET-scoped truth (``config_partition.py`` — every host sees the same
registry), so unregistering a hive is a fleet-wide act: every other host loses it too. The
two public orchestrators below share one teardown core (``_teardown_and_dispose``) and differ
in exactly ONE step — whether the registry is touched:

- ``retire_hive`` — FLEET-WIDE: assess → (backup|consent) → worktree teardown → **unregister**
  → soft-archive (or hard-purge) the clone. Use when no host needs this hive anymore.
- ``reclaim_hive`` — HOST-LOCAL: the identical assess → (backup|consent) → worktree teardown →
  soft-archive (or hard-purge) the clone, but the registry step is skipped entirely — the
  hive stays registered for the fleet, and every OTHER host's clone/worktrees are untouched.
  Use when this host no longer wants a local copy but other hosts (or the fleet itself) still
  do. The data-loss risk of losing this host's own clone is identical to retire's, so it
  reuses ``safety.assess_retire`` unchanged.

Exported API
------------
- ``TeardownResult`` — structured result: removed, dirty, reclaimed_dirs
- ``teardown_worktrees(hive, *, dry_run=False)`` — enumerate + selectively tear down all
  managed worktrees for a hive; dirty worktrees are flagged and skipped, not force-removed.
- ``RetirePlan`` — structured outcome of ``retire_hive``/``reclaim_hive`` (what happened / would
  happen).
- ``retire_hive(hive, *, dry_run, backup, confirm, purge)`` — fleet-wide guarded teardown:
  unregisters the hive.
- ``reclaim_hive(hive, *, dry_run, backup, confirm, purge)`` — host-local guarded teardown:
  never unregisters; ``managed_repos`` is left byte-identical.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

import typer

from . import config, plugins, precious, registry, safety, store_locator, worktree
from .adapters import dolt_offline, process_tree
from .identity import workspace_root
from .modules.hives import RetireEvent
from .safety import RetireVerdict

#: how long a clone's own Dolt server is given to stop
SERVER_STOP_SECONDS = 30.0


@dataclass
class TeardownResult:
    """Outcome of ``teardown_worktrees``.

    ``removed`` is populated in both real and dry-run modes — in dry-run it holds the paths
    that *would* be removed.  ``reclaimed_dirs`` is only populated in real (non-dry-run) runs.
    """

    removed: list[str] = field(default_factory=list)
    """Paths of managed worktrees removed (or would-be-removed in dry_run)."""

    dirty: list[str] = field(default_factory=list)
    """Paths of managed worktrees skipped because they contain uncommitted changes."""

    reclaimed_dirs: list[str] = field(default_factory=list)
    """Empty triplet dirs (parent dirs under the shadow root) reclaimed after removal."""

    failed: list[str] = field(default_factory=list)
    """Paths of clean worktrees whose removal FAILED (git error) — surfaced, not swallowed,
    so the orchestrator can refuse before deleting a clone a live worktree still points at."""

    discarded: dict = field(default_factory=dict)
    """With ``discard``, what each removed worktree held right before its removal, by path."""


def teardown_worktrees(
    hive: str, *, dry_run: bool = False, discard: bool = False
) -> TeardownResult:
    """Enumerate and tear down all managed worktrees for ``hive`` before clone removal.

    Dirty worktrees are detected via ``worktree.is_clean`` and are never force-removed;
    they appear in ``TeardownResult.dirty`` so the caller can surface them and gate on
    them.  ``dry_run=True`` previews the plan (populates ``removed``) without touching
    anything.

    Reuses ``worktree.managed``, ``worktree.is_clean``, ``worktree.remove``, and
    ``worktree._rmdir_empty_parents`` — does not duplicate git plumbing.

    Runs inside ``worktree.store_probe_cache()`` (bh-ioub2). Every ``remove`` here runs the
    UNKNOWN preflight, which asks whether THIS hive's bead store can be read — one hive-level
    fact that was otherwise re-probed once per worktree. Retiring the 28-worktree
    agentguides/runtime hive paid 28 of them, against a store that is by that bead's own premise
    slow or refusing. The cache is scoped to this call, so the answer is fresh per command and
    two teardowns never share one.
    """
    cfg = config.load()
    result = TeardownResult()

    all_rows = worktree.managed(cfg)
    rows = [r for r in all_rows if r[0] == hive]
    root = config.worktrees_root().resolve()

    entry = registry.resolve_hive(cfg, hive) if rows else None
    with worktree.store_probe_cache():
        return _teardown_rows(
            rows, root, result, dry_run=dry_run, discard=discard, cfg=cfg, entry=entry
        )


def _only_submodule_work(cfg, entry, target: Path) -> bool:
    """Whether all that is uncommitted at *target* is inside its submodules.  Neither a snapshot
    nor ``--confirm`` answers for that: the unique-files gate lists it, and ``--discard`` does."""
    if not precious.clean_beside_submodules(target):
        return False
    loss = worktree.removal_loss(cfg, entry, target)
    return bool(loss) and loss.submodules


def _teardown_rows(
    rows, root: Path, result: TeardownResult, *, dry_run: bool, discard: bool, cfg, entry
) -> TeardownResult:
    """The per-worktree loop, extracted only so `teardown_worktrees` can hold the store-probe
    cache around the whole pass without re-indenting the body."""
    for prefix, path, _brref in rows:
        target = Path(path)

        gone = not precious.has_dot_git(target)
        if gone and worktree.removal_loss(cfg, entry, target):
            continue  # its record stays with the clone; --purge is gated on it
        if (
            not gone
            and not worktree.is_clean(target)
            and not (discard and _only_submodule_work(cfg, entry, target))
        ):
            result.dirty.append(str(target))
            continue

        if dry_run:
            result.removed.append(str(target))
            continue

        # Collect candidate parent dirs before removal to detect what _rmdir_empty_parents
        # reclaims after the worktree dir is gone.
        candidates: list[Path] = []
        p = target.parent.resolve()
        root = config.root_containing(target) or root  # old $TMPDIR worktrees (bh-uwlsw)
        while root in p.parents and p != root:
            candidates.append(p)
            p = p.parent

        # Remove the clean worktree; worktree.remove handles git + _rmdir_empty_parents.
        # asked right before the removal: what is there now is what --discard deletes
        loss = worktree.removal_loss(cfg, entry, target) if discard else None
        try:
            worktree.remove(prefix, target.name, discard=discard)
        except typer.Exit:
            # Removal failed (git error). Record it so the orchestrator can gate on it
            # instead of silently proceeding to delete a clone a live worktree references.
            result.failed.append(str(target))
            continue

        result.removed.append(str(target))
        if loss:
            result.discarded[str(target)] = loss

        for candidate in candidates:
            if not candidate.exists():
                result.reclaimed_dirs.append(str(candidate))

    return result


# ---------------------------------------------------------------------------
# Guarded teardown orchestrator
# ---------------------------------------------------------------------------


@dataclass
class RetirePlan:
    """Structured outcome of ``retire_hive``/``reclaim_hive`` — what happened (or would happen
    on dry-run).

    Carries semantic events so callers/tests can assert without parsing stdout.
    ``unregistered`` is only ever set ``True`` by ``retire_hive``'s fleet-wide path;
    ``reclaim_hive`` never sets it (it never calls ``registry.unregister``).
    """

    hive: str
    clone_path: str
    verdict: RetireVerdict
    dry_run: bool
    backed_up: bool = False
    backup_actions: list[str] = field(default_factory=list)
    teardown: TeardownResult | None = None
    unregistered: bool = False
    archived_to: str | None = None
    purged: bool = False
    plugins_notified: list[str] = field(default_factory=list)
    events: list[RetireEvent] = field(default_factory=list)
    successful: bool = True


class _RetireRefused(Exception):
    def __init__(self, plan: RetirePlan) -> None:
        super().__init__("retire refused")
        self.plan = plan


def _note(plan: RetirePlan, code: str, *, error: bool = False, render: bool, **facts) -> None:
    event = RetireEvent(code, MappingProxyType(facts), error)
    plan.events.append(event)
    if render:
        typer.echo(_event_text(plan, event), err=error)


def _event_text(plan: RetirePlan, event: RetireEvent) -> str:
    """Render a semantic retirement event for the legacy direct-call adapter."""

    facts = event.facts
    action = "retire" if facts.get("fleet", False) else "reclaim"
    prefix = "DRY-RUN " if plan.dry_run else ""
    code = event.code
    if code == "operation":
        return f"{prefix}{action} {facts['identity']}"
    if code == "clone":
        return f"  clone: {facts['path']}"
    if code == "scope":
        return (
            "  scope: host-local — managed_repos is untouched; "
            f"{facts['identity']} stays registered for the fleet"
        )
    if code == "clone_missing":
        return f"✗ clone path does not exist: {facts['path']}"
    if code == "assessment":
        return f"  assess: {facts['verdict']}"
    if code in {"assessment_reason", "backup_reason", "dirty_worktree", "failed_worktree"}:
        return f"    - {facts['reason']}"
    if code == "worktree_removed":
        verb = "would remove" if plan.dry_run else "removed"
        return f"  worktree: {verb} {facts['path']}"
    if code == "unique_files":
        return f"✗ refusing: {facts['path']}: {facts['reason']}"
    if code == "cannot_remove":
        return f"✗ refusing: {facts['path']}: {facts['reason']}; nothing was removed or changed"
    if code == "server_refused":
        return f"✗ refusing: {facts['path']}: {facts['reason']}"
    if code == "server_would_stop":
        return f"  dolt server: would stop the clone's own ({facts['pids']})"
    if code == "server_stopped":
        return f"  dolt server: stopped the clone's own ({facts['pids']})"
    if code == "server_unknown":
        return f"  dolt server: could not tell ({facts['reason']}); --confirm accepts that"
    if code == "discard_hint":
        return (
            "  nothing was removed or changed; save what you need, or delete it with: "
            f"`{facts['command']}`"
        )
    if code == "discarded":
        verb = "would discard" if plan.dry_run else "discarded"
        return f"  {verb} from {facts['path']}: {facts['files']}"
    if code == "held_record":
        return (
            f"  ⚠ {facts['holds']}; it goes into {facts['archive']} with the clone, where "
            f"`{config.BINARY_ALIAS} hive archive prune` keeps such an archive"
        )
    if code == "changed_since_assessed":
        return f"✗ refusing: {facts['path']} changed since it was assessed; it was kept"
    if code == "purge":
        verb = "would rm -rf" if plan.dry_run else "rm -rf"
        return f"  purge: {verb} {facts['path']}"
    if code == "archive":
        verb = "would move" if plan.dry_run else "moved"
        return f"  archive: {verb} {facts['source']} → {facts['destination']}"
    if code == "archive_exists":
        return f"✗ archive destination already exists: {facts['path']}"
    if code == "unregister":
        return (
            f"  unregister: would drop {facts['identity']} from the registry "
            "(fleet-wide — every host loses this hive)"
        )
    if code == "registry_retained":
        return f"  registry: left untouched — {facts['identity']} remains registered for the fleet"
    if code == "plugin_preview":
        return f"  plugin {facts['plugin']}: would notify of retire (manual removal)"
    if code == "plugin_failed":
        return f"  plugin {facts['plugin']}: notify failed ({facts['reason']})"
    if code == "complete":
        return "✓ dry-run complete — nothing changed" if plan.dry_run else f"✓ {action} complete"
    if code == "backup_failed":
        return f"✗ backup failed: {facts['reason']}"
    if code == "nothing_deleted":
        return "  nothing was deleted — resolve the error and retry"
    if code == "backup_incomplete_accepted":
        return "  backup: incomplete — --confirm accepts the remaining loss"
    if code == "backup_unsafe":
        return "✗ refusing: backup did not make the repository safe:"
    if code == "confirm_hint":
        hints = {
            "remaining_loss": "  pass --confirm to accept the remaining loss",
            "blocked": "  pass --confirm to override and proceed anyway",
            "teardown": "  resolve the failure, or pass --confirm to proceed anyway",
        }
        return hints[facts["kind"]]
    if code == "backup_skipped":
        return "  backup: skipped — --confirm accepts the data loss"
    if code == "unbacked_work":
        return "✗ refusing: repository has unbacked work that would be lost"
    if code == "backup_hint":
        noun = facts["subject"]
        return (
            "  pass --backup to snapshot it durably, or --confirm to accept the loss"
            if noun == "repository"
            else "  pass --backup to snapshot them, or --confirm to accept the loss"
        )
    if code == "blocked_overridden":
        return "  assess: BLOCKED overridden by --confirm"
    if code == "assessment_blocked":
        return "✗ refusing: assessment is BLOCKED (see reasons above)"
    if code == "dirty_worktree_accepted":
        return f"  worktree: keeping dirty {facts['path']} — --confirm accepts the loss"
    if code == "dirty_worktrees":
        return "✗ refusing: dirty worktrees hold unbacked work:"
    if code == "teardown_failed_accepted":
        return f"  worktree: FAILED to remove {facts['path']} — --confirm proceeds anyway"
    if code == "teardown_failed":
        return "✗ refusing: worktree teardown failed (live worktrees remain):"
    if code == "backup":
        verb = "would back up" if plan.dry_run else "backed up"
        return f"  backup: {verb} {facts['label']} {facts['path']}"
    if code == "backup_action":
        return f"    · {facts['action']}"
    raise ValueError(f"unknown retirement event: {code}")


def _refuse(plan: RetirePlan) -> None:
    plan.successful = False
    raise _RetireRefused(plan)


def _archive_dir(cfg) -> Path:
    """Resolve the soft-archive root via the formal ``archive`` config section.

    Delegates to ``config.archive_dir`` which reads ``archive.dir`` with a graceful
    fallback to ``workspace_root()/.archived``.
    """
    return config.archive_dir(cfg)


def retire_hive(
    hive: str,
    *,
    dry_run: bool = False,
    backup: bool = False,
    confirm: bool = False,
    purge: bool = False,
    discard: bool = False,
) -> RetirePlan:
    """FLEET-WIDE guarded teardown of a hive: assess → (backup|consent) → teardown →
    **unregister** → archive. Unregistering drops ``managed_repos`` — every host loses this
    hive, not just this one. Use ``reclaim_hive`` instead when only THIS host should drop its
    local copy.

    The whole point is the guardrail contract: **a repo must NEVER lose data without operator
    consent.** The safety gate (``safety.assess_retire``) and the dirty-worktree check both
    refuse to proceed unless the operator either backs the work up (``--backup``) or explicitly
    accepts the loss (``--confirm``).

    Order
    -----
    1. Resolve the hive entry + its on-disk clone (``workspace_root()/provider/org/repo``).
    2. ``safety.assess_retire`` gate — SAFE proceeds; NEEDS_BACKUP needs ``--backup`` or
       ``--confirm``; BLOCKED needs ``--confirm``.
    3. ``teardown_worktrees`` — dirty worktrees are unbacked work: need ``--backup`` or
       ``--confirm``.
    4. Soft-archive the clone to the archive dir (``--purge`` hard-deletes instead) —
       skipped on dry-run.
    5. ``registry.unregister`` — FLEET-WIDE (skipped on dry-run).

    ``--dry-run`` prints the full plan and performs ZERO mutation (default-safe mindset).

    Returns a ``RetirePlan`` describing what happened (or would happen). Raises ``typer.Exit``
    on a refused gate or an unresolvable/absent clone.
    """
    try:
        return _teardown_and_dispose(
            hive,
            dry_run=dry_run,
            backup=backup,
            confirm=confirm,
            purge=purge,
            discard=discard,
            unregister=True,
            render=True,
        )
    except _RetireRefused as exc:
        raise typer.Exit(1) from exc
    except registry.FleetEntryError as exc:
        typer.echo(f"✗ refusing to retire {hive}: {exc}", err=True)
        raise typer.Exit(1) from exc


def execute_retire_hive(
    hive: str, *, dry_run: bool, backup: bool, confirm: bool, purge: bool, discard: bool = False
) -> RetirePlan:
    """Transport-neutral fleet retirement used by the hives application adapter."""

    try:
        return _teardown_and_dispose(
            hive,
            dry_run=dry_run,
            backup=backup,
            confirm=confirm,
            purge=purge,
            discard=discard,
            unregister=True,
            render=False,
        )
    except _RetireRefused as exc:
        return exc.plan


def reclaim_hive(
    hive: str,
    *,
    dry_run: bool = False,
    backup: bool = False,
    confirm: bool = False,
    purge: bool = False,
    discard: bool = False,
) -> RetirePlan:
    """HOST-LOCAL guarded teardown of a hive: assess → (backup|consent) → teardown → archive —
    the identical data-loss-safety contract as ``retire_hive``, but the registry step is
    skipped entirely: ``managed_repos`` (and therefore every other host's view of this hive)
    is left byte-identical. Use when this host no longer wants a local clone of a hive that
    stays registered for the fleet (or that other hosts still hold).

    Reuses ``safety.assess_retire`` UNCHANGED — losing this host's own unbacked/unpushed work
    is exactly as risky here as it is on the fleet-wide path, so the same SAFE / NEEDS_BACKUP /
    BLOCKED gate applies verbatim. Only the final registry step differs from ``retire_hive``
    (omitted here, not merely deferred) — see that function for the full order and the
    guardrail contract shared by both.

    Returns a ``RetirePlan`` describing what happened (or would happen); ``plan.unregistered``
    is always ``False`` — this path never calls ``registry.unregister``. Raises ``typer.Exit``
    on a refused gate or an unresolvable/absent clone.
    """
    try:
        return _teardown_and_dispose(
            hive,
            dry_run=dry_run,
            backup=backup,
            confirm=confirm,
            purge=purge,
            discard=discard,
            unregister=False,
            render=True,
        )
    except _RetireRefused as exc:
        raise typer.Exit(1) from exc
    except registry.FleetEntryError as exc:
        typer.echo(f"✗ refusing to reclaim {hive}: {exc}", err=True)
        raise typer.Exit(1) from exc


def execute_reclaim_hive(
    hive: str, *, dry_run: bool, backup: bool, confirm: bool, purge: bool, discard: bool = False
) -> RetirePlan:
    """Transport-neutral host reclaim used by the hives application adapter."""

    try:
        return _teardown_and_dispose(
            hive,
            dry_run=dry_run,
            backup=backup,
            confirm=confirm,
            purge=purge,
            discard=discard,
            unregister=False,
            render=False,
        )
    except _RetireRefused as exc:
        return exc.plan


def _teardown_and_dispose(
    hive: str,
    *,
    dry_run: bool,
    backup: bool,
    confirm: bool,
    purge: bool,
    discard: bool,
    unregister: bool,
    render: bool,
) -> RetirePlan:
    """Shared core behind ``retire_hive`` (``unregister=True``, fleet-wide) and
    ``reclaim_hive`` (``unregister=False``, host-local). Every step through the archive/purge
    is identical between the two scopes; only the registry step (last, and only reached once
    the clone is provably gone/moved) is conditional. See the two public wrappers' docstrings
    for the guardrail contract and full step order.
    """
    worktree.load_presenters()  # teardown follows the backup
    cfg = config.load()
    entry = registry.resolve_hive(cfg, hive)
    provider, org, repo = registry.entry_triplet(entry)  # FleetEntryError: refuse (bh-n2gj1)
    clone_path = Path(workspace_root()) / provider / org / repo

    plan = RetirePlan(
        hive=hive,
        clone_path=str(clone_path),
        verdict=RetireVerdict.SAFE,
        dry_run=dry_run,
    )
    _note(
        plan,
        "operation",
        identity=f"{provider}/{org}/{repo}",
        fleet=unregister,
        render=render,
    )
    _note(plan, "clone", path=str(clone_path), render=render)
    if not unregister:
        _note(
            plan,
            "scope",
            identity=f"{org}/{repo}",
            render=render,
        )

    # --- Step 1: clone must exist on disk ---
    if not clone_path.exists():
        _note(
            plan,
            "clone_missing",
            path=str(clone_path),
            error=True,
            render=render,
        )
        _refuse(plan)

    # --- Step 2: safety gate ---
    assessment = safety.assess_retire(clone_path)
    plan.verdict = assessment.verdict
    _note(plan, "assessment", verdict=str(assessment.verdict), render=render)
    for reason in assessment.reasons:
        _note(plan, "assessment_reason", reason=reason, render=render)

    running = _gate_servers(
        plan,
        clone_path,
        confirm=confirm,
        render=render,
        unchanged="; nothing was removed or changed",
    )
    if dry_run and running.inside:
        _note(plan, "server_would_stop", pids=_own_servers(running), render=render)

    # --- Step 2b: what would stop or lose something. All before the backup, which pushes: a
    # refusal leaves everything as it was, here and on the remote. ---
    _gate_removable(
        cfg,
        entry,
        plan,
        clone_path,
        backup=backup,
        purge=purge,
        confirm=confirm,
        render=render,
    )
    if not purge and not dry_run:
        _gate_archive_free(_archive_dir(cfg) / provider / org / repo, plan, render=render)
    losses = _gate_unique_files(
        cfg,
        entry,
        plan,
        clone_path,
        backup=backup,
        purge=purge,
        discard=discard,
        unregister=unregister,
        confirm=confirm,
        render=render,
    )

    _gate_backup(
        clone_path,
        assessment,
        plan,
        backup=backup,
        confirm=confirm,
        dry_run=dry_run,
        render=render,
    )

    # --- Step 3: worktree teardown ---
    # Gate-first: probe with dry_run=True to discover the dirty set WITHOUT mutating, so the
    # dirty gate fires before any clean worktree is removed. This preserves the keystone
    # "assess fully, then act" contract — a real run against a hive with both clean and dirty
    # worktrees must never remove the clean ones and *then* refuse on the dirty ones.
    left_dirty = _gate_dirty_worktrees(
        hive,
        plan,
        backup=backup,
        confirm=confirm,
        discard=discard,
        dry_run=dry_run,
        render=render,
    )

    # Gate passed — only now do the REAL teardown (still zero-mutation under --dry-run).
    # The real run removes the clean worktrees and still skips any dirty ones, which by now
    # are either backed up or explicitly accepted via --confirm.
    teardown = teardown_worktrees(hive, dry_run=dry_run, discard=discard)
    plan.teardown = teardown
    for path in teardown.removed:
        _note(plan, "worktree_removed", path=path, render=render)
        if loss := (losses if dry_run else teardown.discarded).get(path):
            _note_discarded(plan, path, loss, render=render)

    # --- Gate: a clean worktree that FAILED to remove still points at the clone. ---
    # Do not move/delete a clone out from under a live worktree.
    _gate_failed_teardown(teardown, plan, confirm=confirm, render=render)

    # --- Step 4: the IRREVERSIBLE filesystem step FIRST (archive/purge). ---
    # Unregister (fleet-wide path only) happens only AFTER this succeeds, so a failed
    # move/purge can never leave the hive unregistered-but-on-disk (it would propagate before
    # the unregister below).
    if purge:
        _note(
            plan,
            "purge",
            path=str(clone_path),
            render=render,
        )
        loss = losses.get(str(clone_path))
        if not dry_run:
            # listed right before the repository check, which is asked last
            if discard:
                loss = worktree.removal_loss(cfg, entry, clone_path, purge=True)
            _recheck_before_purge(
                cfg,
                entry,
                plan,
                clone_path,
                discard=discard,
                confirm=confirm,
                covered=left_dirty,
                render=render,
            )
        # first, so that only the delete comes after the listing: stopping a server takes time
        stopped = not dry_run and _stop_servers(plan, clone_path, confirm=confirm, render=render)
        # listed now, not from the first listing: a folder may have gone since
        held = {
            str(path): worktree.removal_loss(cfg, entry, path) for path in _held_records(cfg, entry)
        }
        nameless = precious.held_by_nameless_records(clone_path, seen=list(held))
        if not discard and (held or nameless):  # appeared after the last check: kept, not named
            reasons = [(path, gone.describe()) for path, gone in held.items()]
            left = "; its Dolt server was stopped and stays stopped" if stopped else ""
            for path, reason in [*reasons, *nameless]:
                reason += left
                _note(plan, "unique_files", path=path, reason=reason, error=True, render=render)
            _refuse(plan)
        if not dry_run:
            shutil.rmtree(clone_path)
        for path, gone in held.items():
            _note_discarded(plan, path, gone, render=render)
        for path, line in nameless:
            _note(plan, "discarded", path=path, files=line, dry_run=dry_run, render=render)
        if loss:
            _note_discarded(plan, str(clone_path), loss, render=render)
        plan.purged = True
    else:
        dest = _archive_dir(cfg) / provider / org / repo
        _note(
            plan,
            "archive",
            source=str(clone_path),
            destination=str(dest),
            render=render,
        )
        if not dry_run:
            _gate_archive_free(dest, plan, render=render)
            _stop_servers(plan, clone_path, confirm=confirm, render=render)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(clone_path), str(dest))
        plan.archived_to = str(dest)
        for line in precious.held_by_records(clone_path if dry_run else dest):
            _note(plan, "held_record", holds=line, archive=str(dest), render=render)

    # --- Step 5: registry, LAST (only reached once the clone is provably gone/moved). ---
    # Fleet-wide (retire_hive) drops managed_repos here; host-local (reclaim_hive) never
    # touches it at all — that's the whole point, not merely a deferral.
    if unregister:
        if dry_run:
            _note(
                plan,
                "unregister",
                identity=f"{org}/{repo}",
                render=render,
            )
        else:
            registry.unregister(provider, org, repo)
            plan.unregistered = True
    else:
        _note(
            plan,
            "registry_retained",
            identity=f"{org}/{repo}",
            render=render,
        )

    # --- Generic plugin notify: WARN-ONLY. Plugins have no de-registration verb (see orca),
    # so this only reminds; it never mutates any plugin's state. Loops the registry generically
    # so no integration is hardcoded here. Dry-run previews but does NOT record (mutation
    # contract). Runs for BOTH scopes: THIS host's clone is disappearing either way.
    for observer in plugins.retire_observers(cfg, entry):
        if dry_run:
            _note(
                plan,
                "plugin_preview",
                plugin=observer.plugin_id,
                render=render,
            )
            continue
        report = observer.deliver(str(clone_path), cfg, entry)
        if not plugins.delivery_succeeded(report):
            error = report.deliveries[-1].attempts[-1].error
            _note(
                plan,
                "plugin_failed",
                plugin=observer.plugin_id,
                reason=error,
                error=True,
                render=render,
            )
            continue
        plan.plugins_notified.append(observer.plugin_id)

    if dry_run:
        _note(plan, "complete", fleet=unregister, render=render)
    else:
        _note(plan, "complete", fleet=unregister, render=render)
    return plan


def _teardown_paths(cfg, entry, *, backup) -> list[Path]:
    """The worktrees a run would remove: a dirty one is kept, unless ``--backup`` cleans it."""
    prefix = str(entry.get("prefix", ""))
    paths = [Path(path) for row, path, _ref in worktree.managed(cfg) if row == prefix]
    held = _held_records(cfg, entry)
    return [
        path
        for path in paths
        if path not in held
        and (
            backup
            or not precious.has_dot_git(path)
            or worktree.is_clean(path)
            or _only_submodule_work(cfg, entry, path)
        )
    ]


def _held_records(cfg, entry) -> list[Path]:
    """The worktrees whose folder is gone and whose record holds something: no run removes one,
    and ``--purge`` would delete it with the clone."""
    prefix = str(entry.get("prefix", ""))
    paths = [Path(path) for row, path, _ref in worktree.managed(cfg) if row == prefix]
    return [
        path
        for path in paths
        if not precious.has_dot_git(path) and worktree.removal_loss(cfg, entry, path)
    ]


def _gate_removable(cfg, entry, plan, clone_path, *, backup, purge, confirm, render):
    """Refused where a delete would stop part way: a locked or linked worktree, or a folder
    that cannot be changed. ``--confirm`` leaves such a worktree behind, as it does any that
    fails to remove; a ``--purge`` of such a clone is refused all the same."""
    blocked = []
    if not confirm:
        for path in _teardown_paths(cfg, entry, backup=backup):
            if why := worktree.removal_blocker(path):
                blocked.append((path, why))
    if purge and (why := worktree.removal_blocker(clone_path)):
        blocked.append((clone_path, why))
    for path, why in blocked:
        _note(plan, "cannot_remove", path=str(path), reason=why, error=True, render=render)
    if blocked:
        _refuse(plan)


def _pids(pids) -> str:
    return f"pid {', '.join(map(str, pids))}"


def _own_servers(found) -> str:
    """The servers a run stops, each with whose store it serves when that is a nested one."""
    nested = dict(found.nested)
    return ", ".join(
        f"pid {pid} (store of {nested[pid]})" if pid in nested else f"pid {pid}"
        for pid in found.inside
    )


def _gate_servers(plan, clone_path, *, confirm, render, unchanged=""):
    """The clone's own Dolt servers, which the run stops.  Refused where a server cannot be shown
    to be the clone's own yet may be using it, and ``--confirm`` alone accepts not being able to
    tell.  Signals nothing."""
    found = dolt_offline.servers(clone_path, store_locator.shared_server_dir())
    reason = ""
    if found.pointed:
        reason = (
            f"a Dolt server that is not its own uses it ({_pids(found.pointed)}); "
            "stop that server yourself, then run this again"
        )
    elif found.unknown and not confirm:
        reason = (
            f"could not tell whether a Dolt server runs on it: {found.unknown}; "
            "pass --confirm if none does"
        )
    if reason:
        path = str(clone_path)
        _note(
            plan,
            "server_refused",
            path=path,
            reason=reason + unchanged,
            error=True,
            render=render,
        )
        _refuse(plan)
    if found.unknown:
        _note(plan, "server_unknown", reason=found.unknown, render=render)
    return found


def _signal_server(pid, start, clone_path, shared) -> None:
    """SIGTERM *pid* only if it is still the server that was looked at: the same start, and still
    the clone's own.  The pidfd, where there is one, holds the process looked at."""
    handle = None
    if hasattr(os, "pidfd_open"):
        # an old kernel or a sandbox refuses it: the start time below then stands alone
        with contextlib.suppress(OSError):
            handle = os.pidfd_open(pid)
    try:
        if not start or dolt_offline.started(pid) != start:
            return
        if pid not in dolt_offline.servers(clone_path, shared).inside:
            return
        if handle is None:
            os.kill(pid, signal.SIGTERM)
        else:
            signal.pidfd_send_signal(handle, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass  # gone, or not ours to end: the wait after this says which
    finally:
        if handle is not None:
            os.close(handle)


def _stop_servers(plan, clone_path, *, confirm, render, clock=None) -> bool:
    """Asked right before the clone is moved or deleted: end the servers that run in it, which
    would otherwise lose their store from under them.  SIGTERM only; one that stays refuses.
    True when one was stopped."""
    clock = clock or process_tree.SystemClock()
    found = _gate_servers(plan, clone_path, confirm=confirm, render=render)
    if not found.inside:
        return False
    shared = store_locator.shared_server_dir()
    for pid, start in [(pid, dolt_offline.started(pid)) for pid in found.inside]:
        _signal_server(pid, start, clone_path, shared)
    deadline = clock.monotonic() + SERVER_STOP_SECONDS
    while left := dolt_offline.servers(clone_path, shared).inside:
        if clock.monotonic() >= deadline:
            reason = f"its Dolt server did not stop ({_pids(left)}); stop it, then run this again"
            _note(
                plan,
                "server_refused",
                path=str(clone_path),
                reason=reason,
                error=True,
                render=render,
            )
            _refuse(plan)
        clock.sleep(process_tree.POLL_SECONDS)
    _note(plan, "server_stopped", pids=_own_servers(found), render=render)
    return True


def _gate_archive_free(dest, plan, *, render):
    if dest.exists():
        _note(plan, "archive_exists", path=str(dest), error=True, render=render)
        _refuse(plan)


def _gate_unique_files(
    cfg, entry, plan, clone_path, *, backup, purge, discard, unregister, confirm, render
) -> dict:
    """What this run would delete for good, by path: each worktree it would remove, and with
    ``purge`` the clone. Refused unless ``discard``; returns it so a run can name what it
    deleted."""
    paths = _teardown_paths(cfg, entry, backup=backup)
    held = _held_records(cfg, entry) if purge else []
    if purge:
        paths += [*held, clone_path]
    losses = {}
    for path in paths:
        loss = worktree.removal_loss(cfg, entry, path, purge=path == clone_path)
        if loss:
            losses[str(path)] = loss
    nameless = precious.held_by_nameless_records(clone_path, seen=held) if purge else []
    if discard or not (losses or nameless):
        return losses
    reasons = [(path, loss.describe()) for path, loss in losses.items()]
    for path, reason in [*reasons, *nameless]:
        _note(plan, "unique_files", path=path, reason=reason, error=True, render=render)
    stuck = [
        Path(path)
        for path, loss in losses.items()
        if path != str(clone_path) and loss.submodules and loss.reason
        if not worktree.is_clean(path)
    ]
    for path in stuck:  # --discard here would refuse it again: git cannot say what it is
        command = f"{config.BINARY_ALIAS} worktree rm {path.name} --hive {plan.hive}"
        _note(
            plan, "discard_hint", command=f"{command} --force --discard", error=True, render=render
        )
    if stuck:
        _refuse(plan)
    flags = "".join(
        f" --{name}"
        for name, given in (
            ("dry-run", plan.dry_run),
            ("purge", purge),
            ("backup", backup),
            ("confirm", confirm),
        )
        if given
    )
    verb = "retire" if unregister else "reclaim"
    command = f"{config.BINARY_ALIAS} hive {verb} {plan.hive}{flags} --discard"
    _note(plan, "discard_hint", command=command, error=True, render=render)
    _refuse(plan)


def _note_discarded(plan, path, loss, *, render) -> None:
    _note(plan, "discarded", path=path, files=loss.deleted(), dry_run=plan.dry_run, render=render)


def _recheck_before_purge(
    cfg, entry, plan, clone_path, *, discard, confirm, covered, render
) -> None:
    """Asked again right before the clone is deleted: each worktree, the files of the clone, the
    repository last.  ``discard`` answers for files only, never for edits or commits made
    meanwhile.  ``confirm`` answers for a worktree that is there; ``covered`` are those the
    backup had to leave dirty."""

    def refuse(path, reason):
        _note(plan, "unique_files", path=str(path), reason=reason, error=True, render=render)
        _refuse(plan)

    prefix = str(entry.get("prefix", ""))
    for row, path, _ref in worktree.managed(cfg):
        if row != prefix:
            continue
        # one look at each: a folder that comes and goes between two checks is seen by neither
        there = precious.has_dot_git(path)
        if there and (confirm or path in covered):
            continue
        if there and not worktree.is_clean(path):
            refuse(path, "it holds uncommitted work, or its status cannot be read")
        elif not discard and (loss := worktree.removal_loss(cfg, entry, path)):
            refuse(path, loss.describe())
    if not discard and (loss := worktree.removal_loss(cfg, entry, clone_path, purge=True)):
        refuse(clone_path, loss.describe())
    if not confirm and safety.assess_retire(clone_path).verdict != RetireVerdict.SAFE:
        _note(plan, "changed_since_assessed", path=str(clone_path), error=True, render=render)
        _refuse(plan)


def _gate_backup(clone_path, assessment, plan, *, backup, confirm, dry_run, render):
    """Consent gate for the safety assessment (data-loss critical). NEEDS_BACKUP proceeds only with
    --backup (verified to make the clone SAFE — else --confirm accepts the remainder) or --confirm
    (accept the loss); BLOCKED proceeds only with --confirm. Mutates ``plan.backed_up``; raises
    ``typer.Exit(1)`` on a refused gate. Prompts / refusals / backups preserved byte-for-byte."""
    if assessment.verdict == RetireVerdict.NEEDS_BACKUP:
        if backup:
            try:
                _backup_path(clone_path, plan, dry_run=dry_run, label="clone", render=render)
            except (RuntimeError, ValueError) as exc:
                # Backup raised (e.g. a push failed) BEFORE anything was torn down —
                # nothing is deleted; refuse so the operator can resolve and retry.
                _note(
                    plan,
                    "backup_failed",
                    reason=str(exc),
                    error=True,
                    render=render,
                )
                _note(
                    plan,
                    "nothing_deleted",
                    error=True,
                    render=render,
                )
                _refuse(plan)
            if dry_run:
                plan.backed_up = True
            else:
                # Verify the backup actually made the clone safe BEFORE any destructive
                # step. backup_unpushed self-verifies too; this is the orchestrator's
                # independent gate (and the only place --confirm can accept a remainder).
                recheck = safety.assess_retire(clone_path)
                if recheck.verdict == RetireVerdict.SAFE:
                    plan.backed_up = True
                elif confirm:
                    _note(
                        plan,
                        "backup_incomplete_accepted",
                        render=render,
                    )
                    for reason in recheck.reasons:
                        _note(plan, "backup_reason", reason=reason, render=render)
                else:
                    _note(
                        plan,
                        "backup_unsafe",
                        error=True,
                        render=render,
                    )
                    for reason in recheck.reasons:
                        _note(
                            plan,
                            "backup_reason",
                            reason=reason,
                            error=True,
                            render=render,
                        )
                    _note(
                        plan,
                        "confirm_hint",
                        kind="remaining_loss",
                        error=True,
                        render=render,
                    )
                    _refuse(plan)
        elif confirm:
            _note(
                plan,
                "backup_skipped",
                render=render,
            )
        else:
            _note(
                plan,
                "unbacked_work",
                error=True,
                render=render,
            )
            _note(
                plan,
                "backup_hint",
                subject="repository",
                error=True,
                render=render,
            )
            _refuse(plan)
    elif assessment.verdict == RetireVerdict.BLOCKED:
        if confirm:
            _note(
                plan,
                "blocked_overridden",
                render=render,
            )
        else:
            _note(
                plan,
                "assessment_blocked",
                error=True,
                render=render,
            )
            _note(
                plan,
                "confirm_hint",
                kind="blocked",
                error=True,
                render=render,
            )
            _refuse(plan)


def _gate_dirty_worktrees(hive, plan, *, backup, confirm, discard, dry_run, render) -> list[str]:
    """Consent gate for dirty worktrees (unbacked work). Probe the dirty set WITHOUT mutating, then
    require --backup (snapshot each) or --confirm (accept the loss) before any real teardown — so
    the gate fires before any clean worktree is removed. Mutates ``plan.backed_up``; raises
    ``typer.Exit(1)`` on refusal. Semantics preserved byte-for-byte."""
    probe = teardown_worktrees(hive, dry_run=True, discard=discard)
    left_dirty: list[str] = []
    if probe.dirty:
        if backup:
            for path in probe.dirty:
                _backup_path(Path(path), plan, dry_run=dry_run, label="worktree", render=render)
                plan.backed_up = True
            left_dirty = [path for path in probe.dirty if not worktree.is_clean(path)]
        elif confirm:
            for path in probe.dirty:
                _note(
                    plan,
                    "dirty_worktree_accepted",
                    path=path,
                    render=render,
                )
        else:
            _note(
                plan,
                "dirty_worktrees",
                error=True,
                render=render,
            )
            for path in probe.dirty:
                _note(
                    plan,
                    "dirty_worktree",
                    reason=path,
                    error=True,
                    render=render,
                )
            _note(
                plan,
                "backup_hint",
                subject="worktrees",
                error=True,
                render=render,
            )
            _refuse(plan)
    return left_dirty


def _gate_failed_teardown(teardown, plan, *, confirm, render):
    """Consent gate for a clean worktree that FAILED to remove (a live worktree still points at the
    clone): refuse to move/delete the clone out from under it unless --confirm proceeds anyway.
    Raises ``typer.Exit(1)`` on refusal. Semantics preserved byte-for-byte."""
    if teardown.failed:
        if confirm:
            for path in teardown.failed:
                _note(
                    plan,
                    "teardown_failed_accepted",
                    path=path,
                    render=render,
                )
        else:
            _note(
                plan,
                "teardown_failed",
                error=True,
                render=render,
            )
            for path in teardown.failed:
                _note(
                    plan,
                    "failed_worktree",
                    reason=path,
                    error=True,
                    render=render,
                )
            _note(
                plan,
                "confirm_hint",
                kind="teardown",
                error=True,
                render=render,
            )
            _refuse(plan)


def _backup_path(
    path: Path, plan: RetirePlan, *, dry_run: bool, label: str, render: bool
) -> safety.BackupResult:
    """Back up unpushed work at ``path`` via ``backup_unpushed`` and record it on the plan.

    Does NOT set ``plan.backed_up`` — the caller owns that, setting it only once the work is
    provably safe (the clone case re-asserts ``assess_retire`` is SAFE before trusting it).
    """
    result = safety.backup_unpushed(path, dry_run=dry_run)
    plan.backup_actions.extend(result.actions)
    _note(plan, "backup", label=label, path=str(path), render=render)
    for action in result.actions:
        _note(plan, "backup_action", action=action, render=render)
    return result
