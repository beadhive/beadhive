"""ws-managed git worktrees in a shadow tree outside $GIT_WORKSPACE.

Each worktree is a normal linked `git worktree` of a hive's main clone
($GIT_WORKSPACE/<provider>/<org>/<repo>), but its working dir lives under a single
shadow root (default ~/.beadhive/worktrees, $BH_WORKTREES / config worktrees.root) mirroring
the triplet path:  <root>/<provider>/<org>/<repo>/<leaf>. Living outside the workspace
means no collision with git-workspace repo roots, "ours vs hand-made" is just a
path-prefix test, and bulk cleanup is one subtree.

Every managed branch is prefixed `wt/` (applied once, centrally), so a worktree branch is
obvious at a glance. Each mode only computes the suffix after it (templates configurable):
  --bead ID    -> wt/ + worktrees.bead_branch  (default "bead/{kind}/{id}") -> wt/bead/<type>/<id>
  --branch B   -> wt/ + B                         (not a full override)   -> wt/<B>
  neither      -> wt/ + worktrees.session_branch (default "session/{ts}-{rand}")
The leaf is the sanitized last path segment of the branch (bead ids / session ids are
already unique, so the namespace prefix is dropped for a clean dir name).

Post-create init is declarative config (no scripting): a list of {run, if_exists?} rules.
Global worktrees.init runs first, then the hive's worktree_init. if_exists is a glob
relative to the new worktree; omit it to always run. Failures warn and continue.
"""

from __future__ import annotations

import contextlib  # noqa: F401 - compatibility patch seam
import contextvars
import datetime
import fnmatch
import importlib
import json
import os
import secrets  # noqa: F401 - compatibility patch seam
import shlex  # noqa: F401 - compatibility patch seam
import shutil  # noqa: F401 - compatibility patch seam
import subprocess  # noqa: F401 - compatibility patch seam
import tempfile  # noqa: F401 - compatibility patch seam
import time
from concurrent.futures import ThreadPoolExecutor, as_completed  # noqa: F401 - facade seam
from dataclasses import dataclass
from pathlib import Path

import typer

from beadhive_plugins.binding import bind_application_port
from beadhive_plugins.contracts import CapabilitySelection, DiscoveryResult
from beadhive_worktrees import (
    WORKTREE_MANAGER,
    WORKTREE_MANAGER_KEY,
    audit_refresh_tree,
    classify_unmerged,
    has_conflict_markers,
    native_worktree_manager_provider_binding,
    parse_refresh_trailers,
    parse_unmerged_stages,
    paths_outside_globs,
    refresh_message,
    regenerate_environment,
    substitute_resolver_argv,
)

from . import (
    bd,
    ghpr,  # noqa: F401 - compatibility patch seam
    host,  # noqa: F401 - compatibility patch seam
    plugins,
    precious,  # noqa: F401 - compatibility patch seam
    registry,
    test_report,  # noqa: F401 - compatibility patch seam
    worktree_lifecycle_observers,
    worktree_merge,
    wt_status,  # noqa: F401 - compatibility patch seam
)  # noqa: F401 - compatibility patch seams retained on the facade
from .config_consumer_ports import work_settings as config
from .identity import resolve_actor, workspace_identity
from .modules.work.adapters import tracked_edits
from .modules.work.adapters.operator_files import git_reader
from .modules.worktrees import (
    BATCH_BRANCH_PREFIX as _BATCH_BRANCH_PREFIX,
)
from .modules.worktrees import (
    BATCH_LEAF_PREFIX as _BATCH_LEAF_PREFIX,
)
from .modules.worktrees import (
    WT_PREFIX,
    NativeGitBranchInspector,
    NativeGitWorktreeManager,
    WorktreeBranchPolicy,
    WorktreeHandle,
    WorktreeLifecycleService,
    WorktreeManagerError,
    WorktreeSpec,
    bind_worktree,
    branch_suffix,
    leaf_for_branch,
)
from .modules.worktrees import (
    apply_prefix as _policy_apply_prefix,
)
from .run import missing_binary, retry_on_index_lock, run  # noqa: F401 - compatibility patch seams

BATCH_BRANCH_PREFIX = _BATCH_BRANCH_PREFIX
BATCH_LEAF_PREFIX = _BATCH_LEAF_PREFIX

# Compatibility patch seam only (bh-qdezo.6): `worktree.otel.*` is still a documented monkeypatch
# point for the validation-reuse counter in `worktree_verify.py`'s own otel import (patching a
# module attribute mutates the one shared module object, so either name intercepts it). Resolved
# through `importlib.import_module` rather than a plain `from . import otel`: this file's own
# create/attach telemetry moved to `worktree_lifecycle_observers` (cycle-edge-041), and a plain
# import here would silently reopen that edge — `otel` already imports this module back (cwd/hive
# tagging), so only the checker-invisible form keeps the facade genuinely import-free of it.
otel = importlib.import_module(".otel", __package__)  # noqa: F401 - compatibility patch seam

# Re-export the integration-merge tier (in worktree_merge) so ws.worktree.<name> still works.
merge_no_ff = worktree_merge.merge_no_ff
scratch_merge_no_ff = worktree_merge.scratch_merge_no_ff
merge_workspace_issue = worktree_merge.merge_workspace_issue
MergePreconditionError = worktree_merge.MergePreconditionError
UnionStandsRed = worktree_merge.UnionStandsRed
merged_tip = worktree_merge.merged_tip
undo_issue = worktree_merge.undo_issue
BranchMoved = worktree_merge.BranchMoved
BeadWorktreeBusy = worktree_merge.BeadWorktreeBusy
replayed_from = worktree_merge.replayed_from
merge_conflict_paths = worktree_merge.merge_conflict_paths
merge_with_union = worktree_merge.merge_with_union
try_merge_rebase = worktree_merge.try_merge_rebase
_all_union_eligible = worktree_merge._all_union_eligible
_ref_sha = worktree_merge._ref_sha
_try_union_tier = worktree_merge._try_union_tier

_RAND_BYTES = 2  # 4 hex chars — collision cover for two sessions in the same second

# Classification is mostly git / bead-store subprocess I/O.  A small fixed ceiling lets a hub
# make progress across a fleet without stampeding a shared filesystem or store service.
_CLASSIFY_MAX_WORKERS = 8


def _run_git(args, **kw):
    """Compatibility facade for ``worktree_git.impl__run_git``."""
    return _worktree_git.impl__run_git(args, **kw)


# ---- naming -----------------------------------------------------------------


VERIFY_LEAF_PREFIX = "verify-"  # ephemeral clean-checkout worktrees (clean_checkout); not a seat
# Per-invocation verify- dirs (bh-nikb): each clean_checkout gets its own
# verify-<branch-leaf>-<rand6> dir, so two processes validating the same branch never share (and
# never destroy) one deterministic path. A git-private liveness marker (the merge-slot
# HolderToken analog, work_group._slot_holder) lets a global sweep reap orphans left by a killed
# run without ever touching a live sibling. VERIFY_MARKER names only the legacy in-checkout file
# retained for pre-upgrade orphan compatibility; new markers live below .git/bh/validation/active.
VERIFY_MARKER = ".bh-verify.json"
VERIFY_ACTIVE_PATH = Path("bh") / "validation" / "active"
_VERIFY_RAND_BYTES = 3  # 6 hex chars — per-invocation isolation suffix
_VERIFY_CREATE_ATTEMPTS = 8  # mkdtemp-style retry budget on suffix collision
_VERIFY_GRACE_SECONDS = 5 * 60  # marker missing/unreadable: reap only past this window
_VERIFY_TTL_SECONDS = 24 * 60 * 60  # hard age backstop (reboots / cross-host / shared FS)
# A work-group's shared branch is `wt/batch/<group>`, but its worktree DIR carries a `batch-`
# prefix (`batch-<group>`) so it can never resolve onto a *bead* worktree that shares the group
# name. The load-bearing case: collapsed mode uses the epic id as the group, whose coordinator
# seat is `wt/bead/epic/<epic>` — a bare-`<epic>` leaf, i.e. the SAME dir the batch would want.
# Without the prefix `ensure` returns the pre-existing seat worktree and commits land on the seat
# branch instead of `wt/batch/<epic>`, breaking `merge --group`.
# Every bead branch is wt/bead/<type>/<id>. <type> is a legible role assertion in the ref path:
# CONTAINER_TYPES are landing targets — an epic at ANY tier (a workstream is an epic-of-epics, per
# xn3o.7) opens its own container/integration line; a leaf `issue` is never a landing target. The
# integration-target climb probes only the container namespace, so it stays a pure-git string walk
# (no bd call). `mol/<epic>` is retired: a container branch is just wt/bead/epic/<id>, in the one
# universal wt/bead/… namespace.
CONTAINER_TYPES = ("epic",)
BEAD_KINDS = ("epic", "issue")  # container namespace(s) first — the parse/probe order
_BEAD_PREFIX = f"{WT_PREFIX}bead/"  # the wt/bead/ ref prefix; <type>/<id> follows


def _ts_rand(now=None, rand=None):
    """Fixed-width basic-ISO UTC timestamp (YYYYMMDDTHHMMSSZ) + short random hex. The ts
    leads, so lexical sort == chronological; both are git-ref / filesystem safe."""
    now = now or datetime.datetime.now(datetime.UTC)
    ts = now.strftime("%Y%m%dT%H%M%SZ")
    rnd = rand if rand is not None else os.urandom(_RAND_BYTES).hex()
    return ts, rnd


def _session_id(now=None, rand=None) -> str:
    """`<ts>-<rand>` — the session branch/leaf tail (see _ts_rand for sortability)."""
    ts, rnd = _ts_rand(now, rand)
    return f"{ts}-{rnd}"


def _leaf(branch: str) -> str:
    """Worktree-directory leaf for a managed branch/ref. Normally the sanitized last path segment
    ('wt/bead/issue/ag-7' -> 'ag-7'). A batch branch is special-cased to a `batch-<group>` leaf
    ('wt/batch/<group>' -> 'batch-<group>') so the shared batch worktree gets its OWN directory and
    can never resolve onto a bead worktree sharing the group name — in collapsed mode the group IS
    the epic id, whose seat `wt/bead/epic/<epic>` would otherwise be the same dir (ev1l).
    Idempotent on an already-computed leaf (`batch-<group>` has no `batch/` segment).
    """
    return leaf_for_branch(branch)


def _suffix(cfg, bead="", branch="", kind="issue", now=None, rand=None) -> str:
    """The branch suffix (everything after the wt/ prefix) for each creation mode. Adding a
    fourth mode = adding a branch here; the wt/ prefix is applied once in _branch_and_leaf.
    A bead branch carries its `<type>` segment (`bead/{kind}/{id}`); callers resolve `kind`
    (`_bead_kind`) — the leaf default 'issue' keeps a bare template call well-formed."""
    wcfg = config.worktrees_cfg(cfg)
    policy = WorktreeBranchPolicy(
        bead_template=str(wcfg.get("bead_branch", "bead/{kind}/{id}")),
        session_template=str(wcfg.get("session_branch", "session/{ts}-{rand}")),
    )
    ts = rnd = ""
    if not bead and not branch:
        ts, rnd = _ts_rand(now=now, rand=rand)
    return branch_suffix(
        policy,
        bead=bead,
        branch=branch,
        kind=kind,
        timestamp=ts,
        random_token=rnd,
    )


def apply_prefix(suffix: str) -> str:
    """Prepend the managed wt/ prefix to a branch suffix, never doubling an existing wt/."""
    return _policy_apply_prefix(suffix)


def _branch_and_leaf(cfg, bead="", branch="", kind="issue", now=None, rand=None):
    """(branch, leaf). Every mode yields a suffix; we always prepend wt/ (so a managed
    worktree is obvious from the branch), normalizing to never double a wt/wt/. The leaf is
    the last path segment — for a bead branch that is `<id>` regardless of `<type>`, so a
    worktree dir is named the same under the new namespace as before."""
    binding = bind_worktree(_suffix(cfg, bead=bead, branch=branch, kind=kind, now=now, rand=rand))
    return binding.branch, binding.leaf


def _bead_kind(main: Path, bead: str, kind: str = "") -> str:
    """The `<type>` segment for a bead's branch `wt/bead/<type>/<id>`. An explicit `kind`
    (resolved from the bead's issue_type at a write seam) wins and is authoritative for a
    branch that does not exist yet. Otherwise probe the container namespace by exact ref — an
    already-opened epic/container answers — and fall back to the leaf default 'issue'. At most
    one show-ref, no bd call, so it stays cheap on the read path (`locate`)."""
    if kind:
        return kind
    for t in CONTAINER_TYPES:
        if _branch_exists(main, f"{_BEAD_PREFIX}{t}/{bead}"):
            return t
    return "issue"


def _bead_id_from_branch(branch: str) -> str | None:
    """Parse the bead id out of a real `wt/bead/<type>/<id>` ref (dots preserved). Returns None
    for a non-bead branch (batch/session). Tolerates a legacy tail-less `wt/bead/<id>` ref so a
    pre-migration worktree still classifies."""
    if not branch or not branch.startswith(_BEAD_PREFIX):
        return None
    rest = branch[len(_BEAD_PREFIX) :]
    head, sep, tail = rest.partition("/")
    if sep and head in BEAD_KINDS:
        return tail or None  # wt/bead/<type>/<id>
    return rest or None  # legacy wt/bead/<id>


# ---- hive / path resolution --------------------------------------------------


def wt_dir(entry, leaf: str) -> Path:
    """<root>/<provider>/<org>/<repo>/<leaf> — mirrors registry.hive_dir under the shadow root."""
    rel = Path(*registry.entry_triplet(entry), leaf)
    roots = config.worktrees_roots()
    # An EXISTING worktree is found in whichever root holds it (the primary first); a new one is
    # always created under the primary root (bh-uwlsw: macOS keeps old $TMPDIR worktrees reachable).
    for root in roots:
        if (root / rel).exists():
            return root / rel
    return roots[0] / rel


def _resolve_entry(cfg, hive):
    """The managed_repos entry for `hive`, or (when hive is empty) the hive owning cwd, resolved
    through the shared `registry.current_hive` cwd resolver (identity -> shadow-root reverse-map
    -> synthesize; DRY with the `work`/`plan` bead-less defaults). Clear error only when cwd
    belongs to no hive at all."""
    if hive:
        return registry.resolve_hive(cfg, hive)
    entry = registry.current_hive(cfg)
    if entry is None:
        typer.echo("✗ no --hive given and cwd is not a repo under $GIT_WORKSPACE", err=True)
        raise typer.Exit(1)
    return entry


def _entry_for_path(cfg, path: Path):
    """Reverse a worktree path back to its hive entry via the triplet segments under root."""
    root = config.root_containing(path)
    if root is None:
        typer.echo(
            f"✗ {path} is not under the managed worktree root {config.worktrees_root()}",
            err=True,
        )
        raise typer.Exit(1)
    parts = path.resolve().relative_to(root).parts
    if len(parts) < 4:
        typer.echo(f"✗ {path} is not a <provider>/<org>/<repo>/<leaf> worktree", err=True)
        raise typer.Exit(1)
    provider, org, repo = parts[0], parts[1], parts[2]
    for e in cfg.get("managed_repos", []) or []:
        if registry.entry_matches_triplet(e, provider, org, repo):
            return e
    return {"provider": provider, "org": org, "repo": repo, "prefix": repo}


# ---- init rules -------------------------------------------------------------


def _rules(cfg, entry):
    """Compatibility facade for ``worktree_verify.impl__rules``."""
    return _worktree_verify.impl__rules(cfg, entry)


def run_init(cfg, entry, path: Path, verify_only: bool = False):
    """Compatibility facade for ``worktree_verify.impl_run_init``."""
    return _worktree_verify.impl_run_init(cfg, entry, path, verify_only)


def _init_rules_fingerprint(cfg, entry) -> str:
    """Compatibility facade for ``worktree_verify.impl__init_rules_fingerprint``."""
    return _worktree_verify.impl__init_rules_fingerprint(cfg, entry)


def _read_init_rules_fingerprint(path: Path) -> str | None:
    """Compatibility facade for ``worktree_verify.impl__read_init_rules_fingerprint``."""
    return _worktree_verify.impl__read_init_rules_fingerprint(path)


def record_init_rules(cfg, entry, path: Path) -> bool:
    """Compatibility facade for ``worktree_verify.impl_record_init_rules``."""
    return _worktree_verify.impl_record_init_rules(cfg, entry, path)


def warn_init_rules_drift(cfg, entry, path: Path) -> bool:
    """Compatibility facade for ``worktree_verify.impl_warn_init_rules_drift``."""
    return _worktree_verify.impl_warn_init_rules_drift(cfg, entry, path)


def provision_observaloop(cfg, entry, target: Path) -> None:
    """Compatibility facade for ``worktree_lifecycle_observers.provision_observaloop`` — run on
    a TRUE worktree create (after ``run_init``, from ``_do_add`` — the chokepoint that
    ``clean_checkout`` bypasses, so ephemeral ``verify-`` worktrees never reach here). Moved
    off the facade (bh-qdezo.6, cycle-edge-039/040): the observaloop/observaloop_env imports
    live in that one dedicated collaborator now, not here."""
    return worktree_lifecycle_observers.provision_observaloop(cfg, entry, target)


# ---- operations -------------------------------------------------------------


def _branch_exists(main: Path, branch: str) -> bool:
    """True iff `branch` is a local head in the hive's main clone."""
    return (
        _run_git(
            ["git", "-C", str(main), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
            check=False,
        ).returncode
        == 0
    )


def _container_at(main: Path, parent: str) -> str:
    """The started container branch `wt/bead/<type>/<parent>` for `parent` if one exists (probed
    by exact `show-ref` over CONTAINER_TYPES), else ''."""
    for t in CONTAINER_TYPES:
        branch = f"{_BEAD_PREFIX}{t}/{parent}"
        if _branch_exists(main, branch):
            return branch
    return ""


def _id_prefix_base(main: Path, bead: str, integration: str) -> str:
    """Nearest started container ancestor by the dotted `<parent>.<n>` id chain (pure git + string;
    skips issue-type ancestors for free), falling back to `integration` at the dotless root."""
    node = bead or ""
    while True:
        parent, sep, _ = node.rpartition(".")  # split on the LAST '.'
        if not sep or not parent:
            return integration  # dotless root → the hive integration branch
        branch = _container_at(main, parent)
        if branch:
            return branch  # nearest started container ancestor wins
        node = parent  # climb; a non-container (issue) ancestor is skipped


def _parent_link_base(
    main: Path, bead: str, integration: str, bead_data: dict | None = None
) -> str:
    """Nearest started container ancestor by the bd parent-child link — the source of truth after
    a re-parent/split, where the dotted id keeps its birth prefix but the real parent has moved.
    Climbs the `BeadStateLookup` port's `show` (`bd show <id>`) `parent` field, checking for a
    started container at each hop. Returns `integration` on any bd failure (bead/DB absent) or a
    missing parent, so the caller can fall back to the id-prefix climb — byte-identical to the
    pre-parent-link behavior when bd is silent or the two agree."""
    seen: set[str] = set()
    node = bead or ""
    try:
        while node and node not in seen:
            seen.add(node)
            data = (
                bead_data
                if node == bead and bead_data is not None
                else worktree_state_adapters.BEAD_STATE_LOOKUP.show(node, main)
            )
            parent = str((data or {}).get("parent") or "")
            if not parent:
                return integration
            branch = _container_at(main, parent)
            if branch:
                return branch
            node = parent  # climb past a non-container (issue) parent
    except Exception:  # bd unavailable / malformed — defer to the id-prefix climb
        return integration
    return integration


def integration_base(entry, bead: str, integration: str, bead_data: dict | None = None) -> str:
    """Resolve the integration target for a bead's merges — the branch its worktree forks from and
    its merges land on — as the NEAREST started container ancestor, falling back to `integration`
    (the hive branch, main) at the root.

    A container is "started" iff its branch `wt/bead/<type>/<parent>` exists in the hive's main
    clone (only kickoff opens it). Resolution follows the **bd parent-child link first** — the
    source of truth after any re-parent/split (see bh-2m6v / bh-bfoy): a child re-parented under a
    new epic but keeping its original `<oldepic>.<n>` dotted id lands on its parent-link container,
    not the stale prefix container. The dotted-id climb is the fallback: used when bd is silent
    (no DB / synthetic ids) or when the two already agree — so a never-reparented bead (the common
    case) and every bd-free caller stay byte-identical to before. Nearest-first gives the tightest
    isolation: a child lands on its own epic even when a workstream exists above."""
    main = registry.hive_dir(entry)
    id_base = _id_prefix_base(main, bead, integration)
    link_base = _parent_link_base(main, bead, integration, bead_data)
    # Prefer the parent-link container whenever bd resolves one that differs from the stale prefix.
    if link_base != integration and link_base != id_base:
        return link_base
    return id_base


def container_conflict(entry, bead: str, integration: str) -> tuple[str, str] | None:
    """Return `(id_prefix_base, parent_link_base)` when the dotted-id prefix and the bd parent-link
    resolve to two DIFFERENT started containers — a genuine re-parent/split ambiguity a merge must
    refuse rather than silently pick (see bh-2m6v). Returns None when they agree, or when only one
    side names a real container (the unambiguous re-parent case: the stale prefix container is gone,
    so integration_base's parent-link answer is trusted)."""
    main = registry.hive_dir(entry)
    id_base = _id_prefix_base(main, bead, integration)
    link_base = _parent_link_base(main, bead, integration)
    if id_base != integration and link_base != integration and id_base != link_base:
        return (id_base, link_base)
    return None


def container_epic_closed(entry, base: str) -> bool:
    """True iff `base` is a container branch whose epic is CLOSED — a merge must never resurrect or
    land onto a landed epic's container (see bh-2m6v). False for the integration branch, a
    non-container ref, or when bd cannot resolve the epic (fail open — the merge's other guards
    still apply)."""
    epic = _bead_id_from_branch(base)
    if not epic:
        return False
    try:
        data = worktree_state_adapters.BEAD_STATE_LOOKUP.show(epic, registry.hive_dir(entry))
    except Exception:
        return False
    return bool(data) and str(data.get("status", "")) == "closed"


# `ensure_integration_branch` retired (xn3o.6): under the collapsed container==seat model the
# container branch IS `wt/bead/epic/<id>` — a first-class managed-worktree branch — so "open the
# container" and "attach a worktree" are one op. `worktree.ensure(cfg, hive, bead=<epic>,
# kind="epic")` opens the branch off `integration_base(<epic>)` AND attaches the seat, subsuming
# the old branch-only seam. `start`/`assign`/`_maybe_open_molecule` all route through `ensure`.


def _record_wt_event(op: str, outcome: str = "ok", *, hive: str = "", leaf: str = "") -> None:
    """Compatibility facade for ``worktree_lifecycle_observers.record_create_event`` — the
    ``ws.worktree.events`` metric at a create/remove/prune seam. Moved off the facade
    (bh-qdezo.6, cycle-edge-041): the ``otel`` import lives in that one dedicated collaborator
    now, not here. ``worktree_cleanup``'s remove/prune paths keep calling this exact name
    through the facade (unchanged)."""
    return worktree_lifecycle_observers.record_create_event(op, outcome, hive=hive, leaf=leaf)


def _record_wt_op_duration(
    op: str, seconds: float, outcome: str = "ok", *, hive: str = "", leaf: str = ""
) -> None:
    """Compatibility facade for ``worktree_lifecycle_observers.record_op_duration`` — the
    ``ws.worktree.op.duration`` histogram for a worktree git op. Mirrors ``_record_wt_event``'s
    move exactly."""
    return worktree_lifecycle_observers.record_op_duration(
        op, seconds, outcome, hive=hive, leaf=leaf
    )


def _notify_wt_create(
    hook: str,
    cfg,
    entry,
    *,
    main: Path,
    branch: str,
    target: Path,
    start_point: str = "",
    composition=None,
) -> None:
    """Run an observing worktree-create hook for every enabled plugin.

    Unlike ``wt_create``, these hooks never take ownership of ``git worktree add``.  They are
    deliberately best-effort: one failed observer must not prevent either creation or a later
    observer from running.
    """
    request = plugins.WorktreeCreateRequest(main, branch, target, start_point)
    for observer in plugins.worktree_observers(hook, cfg, entry, composition=composition):
        report = observer.deliver(cfg, entry, request)
        if not plugins.delivery_succeeded(report):
            error = report.deliveries[-1].attempts[-1].error
            typer.echo(
                f"⚠ plugin {observer.plugin_id} {hook} failed, continuing: {error}", err=True
            )


class _PluginCreateObserver:
    """Adapt the ``wt_creating``/``wt_created`` plugin observer list to the lifecycle service.

    Observation only: these hooks never own worktree mechanics (that is the one selected
    ``worktrees.manager``), and one failing observer never blocks the create or a later
    observer (see ``_notify_wt_create``)."""

    def __init__(self, cfg, entry, composition) -> None:
        self._cfg = cfg
        self._entry = entry
        self._composition = composition

    def creating(self, spec: WorktreeSpec) -> None:
        _notify_wt_create(
            "wt_creating",
            self._cfg,
            self._entry,
            main=spec.main,
            branch=spec.branch,
            target=spec.path,
            start_point=spec.base,
            composition=self._composition,
        )

    def created(self, handle: WorktreeHandle) -> None:
        _notify_wt_create(
            "wt_created",
            self._cfg,
            self._entry,
            main=handle.main,
            branch=handle.branch,
            target=handle.path,
            composition=self._composition,
        )


def _selected_worktree_manager(cfg):
    """Bind the ONE configured ``worktrees.manager`` through the declared ``worktree.manager``
    slot (bh-055ot.1). No plugin is consulted in registry order and nothing falls back: the
    selection is explicit config, ``native`` is the default and the only legal value, and any
    other value is refused here with the config error's own message."""
    try:
        selected = config.worktrees_manager(cfg)
    except ValueError as exc:  # config.ConfigError — refuse loudly, never fall back to native
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    # An out-of-process owner, selected by plugin_kernel.capability_owners behind both plugin
    # gates (bh-icjn2i), replaces native. With no owner named this is a cheap config read and the
    # native path below is untouched; a named owner that cannot be used refuses, never falls back.
    kernel_section = cfg.get("plugin_kernel") if hasattr(cfg, "get") else None
    if hasattr(kernel_section, "get") and kernel_section.get("capability_owners"):
        from .kernel.plugins.process_policy import ProcessSelectionError
        from .modules.worktrees.process_manager import process_worktree_manager

        try:
            process_port = process_worktree_manager(cfg)
        except ProcessSelectionError as exc:
            typer.echo(f"✗ {exc}", err=True)
            raise typer.Exit(1) from None
        if process_port is not None:
            return process_port
    # Native is a built-in default, not a discovered plugin: compose the one-entry discovery
    # result that selects it and obtain the port through the declared worktree.manager slot with
    # bind_application_port, mirroring how compose_application() binds the built-in
    # agent.session@1 provider (beadhive/integrations/herdr/cli.py).
    discovery = DiscoveryResult((), (CapabilitySelection(WORKTREE_MANAGER, selected),), ())
    providers = (native_worktree_manager_provider_binding(NativeGitWorktreeManager(_run_git)),)
    return bind_application_port(WORKTREE_MANAGER_KEY, discovery, providers)


def _worktree_lifecycle_service(
    cfg, entry, *, composition=None, bindings=()
) -> WorktreeLifecycleService:
    """Compose the selected manager, the create-observer list, the E37 attach guard, and any
    candidate ``workspace.binding`` (kept only when the manager does not bind that presenter
    itself) over the facade's established dynamic patch seams (``_run_git``,
    ``_notify_wt_create``)."""
    return WorktreeLifecycleService(
        manager=_selected_worktree_manager(cfg),
        observer=_PluginCreateObserver(cfg, entry, composition),
        branches=NativeGitBranchInspector(_run_git),
        bindings=bindings,
        warn=lambda message: typer.echo(f"⚠ {message}", err=True),
    )


def _remove_worktree(cfg, entry, main: Path, path: Path, branch: str = "", *, force: bool):
    """The ONE Beadhive removal effect: release every recorded presentation binding, then let
    the selected manager remove the worktree (E30, bh-cb4jo.2).

    ``bh worktree rm``, SAFE prune, and every teardown that calls them route here, so a native
    remove without a prior release is not reachable through Beadhive. An unreleasable binding
    (presenter down) is reported and the remove still runs; the resulting orphan is repaired by
    ``bh worktree rebind`` with ``workspace close`` (E31), never a forced native remove."""
    handle, bindings = _binding_reconcile.recorded_handle(main, path, branch)
    removed = _worktree_lifecycle_service(cfg, entry or {}, bindings=bindings).remove(
        handle, force=force
    )
    if removed.gaps:
        typer.echo(
            f"  → close the orphaned presentation later: {config.BINARY_ALIAS} worktree rebind",
            err=True,
        )
    return removed


def _refuse_memory_backed_root(cfg) -> None:
    """Refuse to provision a NEW worktree on a RAM-backed (tmpfs/ramfs) root unless
    ``worktrees.allow_tmpfs`` opts in (bh-xzsdf). Re-attaching an existing dir never reaches
    here, so worktrees already living on tmpfs keep working until reclaimed."""
    message = config.worktrees_root_refusal(cfg)
    if message:
        typer.echo(f"✗ {message}", err=True)
        raise typer.Exit(1)


def _do_add(
    cfg, entry, main: Path, br: str, target: Path, *, new_branch: bool, start_point: str = ""
):
    """Create the linked worktree (new `-b` branch, or attach an existing one) + run init.
    Attaching an existing branch prunes stale admin entries first, so a worktree whose dir
    was deleted out-of-band (not via `worktree remove`) doesn't block re-attach.
    `start_point` is only honoured for new-branch creation — it sets the commit the branch
    forks from (e.g. `wt/bead/epic/<epic>` so the bead sees intra-molecule merged work); an
    attach never moves the existing branch tip (E37).

    Mechanics route explicitly to the selected ``worktrees.manager``'s ``create`` or
    ``attach`` (bh-055ot.1) — there is no plugin delegation seam any more; ``wt_creating`` /
    ``wt_created`` observers still fire around either."""
    _refuse_memory_backed_root(cfg)
    enforce_live_cap(cfg)  # bh-qbu9t: reclaim clean merged trees, else refuse at the cap
    hive = str(entry.get("prefix", ""))
    started = time.monotonic()
    composition = plugins.action_composition(cfg, entry)
    service = _worktree_lifecycle_service(cfg, entry, composition=composition)
    try:
        if new_branch:
            handle = service.create(WorktreeSpec(main, br, target, start_point))
        else:
            _worktree_cleanup.impl_free_for_attach(entry, main, target, br)
            handle = service.attach(WorktreeSpec(main, br, target))
    except WorktreeManagerError as exc:
        # Time + tag the create. The error path used to raise BEFORE any emission (always-"ok"
        # gap), so a failed create recorded nothing — now both the events counter AND the
        # op.duration histogram fire with outcome=error before the re-raise. Best-effort + gated
        # (verify- trees never reach this chokepoint; clean_checkout bypasses _do_add entirely).
        elapsed = time.monotonic() - started
        _record_wt_event("create", "error", hive=hive, leaf=target.name)
        _record_wt_op_duration("create", elapsed, "error", hive=hive, leaf=target.name)
        if exc.error:  # native git already streamed its own stderr; name anything else
            typer.echo(f"✗ {exc.error}", err=True)
        raise typer.Exit(exc.returncode) from None
    target = handle.path
    elapsed = time.monotonic() - started
    _record_wt_op_duration("create", elapsed, "ok", hive=hive, leaf=target.name)
    if run_init(cfg, entry, target):
        record_init_rules(cfg, entry, target)
    provision_observaloop(cfg, entry, target)
    _record_wt_event("create", hive=hive, leaf=target.name)


def add(hive="", bead="", branch="", dry_run=False, as_json=False):
    """Create a managed worktree (off the hive's HEAD) + run init ops. `dry_run` (`--preview` is
    an alias) prints the `preview()` contract and changes nothing; `as_json` renders it (or the
    real result) as the machine-readable schema instead of the human lines, so an external
    orchestrator parses both phases with one shape."""
    if bead and branch:
        typer.echo("✗ pass at most one of --bead / --branch", err=True)
        raise typer.Exit(1)
    cfg = config.load()
    if dry_run:
        result = preview(cfg, hive, bead=bead, branch=branch)
        if as_json:
            typer.echo(json.dumps(result, indent=2))
            return
        typer.echo(f"hive {result['hive']}  branch {result['branch']}")
        typer.echo(f"  → {result['path']}")
        typer.echo(f"  would {result['would']}")
        typer.echo("(dry-run — nothing changed)")
        return

    entry, main, target, br = locate(cfg, hive, bead=bead, branch=branch)
    if not (main / ".git").exists():
        typer.echo(f"✗ no clone for hive at {main} — clone it first", err=True)
        raise typer.Exit(1)
    typer.echo(f"hive {registry.hive_key(entry)}  branch {br}")
    typer.echo(f"  → {target}")
    if target.exists():
        typer.echo(f"✗ worktree path already exists: {target}", err=True)
        raise typer.Exit(1)
    _refuse_if_codex_unreachable(cfg, entry, main, target)
    _do_add(cfg, entry, main, br, target, new_branch=True)
    # branch/worktree churn on this hive: invalidate its cached fleet metadata (bh-qdezo.6 moved
    # the `metadata` import into worktree_lifecycle_observers — the facade no longer imports it).
    worktree_lifecycle_observers.invalidate_metadata(cfg, registry.hive_key(entry))
    typer.echo(f"✓ worktree ready: {target}")
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "op": "add",
                    "hive": registry.hive_key(entry),
                    "bead": bead,
                    "branch": br,
                    "path": str(target),
                    "created": True,
                },
                indent=2,
            )
        )


# ---- ws work helpers (idempotent provision/re-attach + submit-time git) ------


def clone_for_branch(entry, branch: str) -> Path:
    """The working dir an integration merge/reset for `branch` must run in: the linked worktree
    that currently has `branch` checked out, else the hive's main clone. A branch can only be
    checked out (and thus merged/reset onto) where it lives — under the collapsed container==seat
    model (xn3o.6) the container branch `wt/bead/epic/<id>` lives in the coordinator seat worktree,
    so a child's merge ONTO it runs there, not in the main clone (which holds `main`). For a
    top-level land onto `main` the main clone wins (nothing else has `main` checked out). Merging
    a branch that is checked out elsewhere is fine — only checking it OUT twice is refused — so
    this only matters for the merge/reset *target* (`base`), never the source."""
    main = registry.hive_dir(entry)
    res = _run_git(
        ["git", "-C", str(main), "worktree", "list", "--porcelain"], check=False, capture=True
    )
    if res.returncode != 0:
        return main
    path = None
    for line in (res.stdout or "").splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree ") :]
        elif line.startswith("branch "):
            br = line[len("branch ") :].removeprefix("refs/heads/")
            if br == branch and path:
                return Path(path)
    return main


def binding_store():
    """The per-worktree presentation-binding record (``worktree_bindings.STORE``), exposed on
    the facade so integrations reach it through their ``worktree`` composition port."""
    from . import worktree_bindings

    return worktree_bindings.STORE


def locate(cfg, hive, bead="", branch="", kind=""):
    """Resolve (entry, main, target, branch) for a managed worktree — no side effects. Keys on a
    single `bead` (`wt/bead/<type>/<id>`) or a raw `branch` suffix (`wt/<name>`, e.g. a batch
    worktree). `kind` (epic|issue) fixes the bead branch's `<type>` when the caller knows the
    issue_type; otherwise it's resolved by probing (`_bead_kind`) so a read seam stays type-aware
    with no bd call. The worktree dir (leaf = `<id>`) is unaffected by `<type>`."""
    entry = _resolve_entry(cfg, hive)
    main = registry.hive_dir(entry)
    if bead:
        kind = _bead_kind(main, bead, kind)
    br, leaf = _branch_and_leaf(cfg, bead=bead, branch=branch, kind=kind)
    return entry, main, wt_dir(entry, leaf), br


def preview(cfg, hive, bead="", branch="", kind="", op="add") -> dict:
    """Side-effect-free "what would this provisioning call produce" — the JSON contract external
    orchestrators (`add --preview`, `work claim|assign --preview`) parse before committing. Built
    entirely on the read-only resolvers `locate`/`_branch_exists`/`_rules`/`integration_base` — no
    `git worktree add`, no `bd` write. `would` mirrors `ensure`'s reuse-live-dir /
    attach-existing-branch / create-forked-off-integration-base decision tree, whatever op
    ultimately provisions through it."""
    entry, main, target, br = locate(cfg, hive, bead=bead, branch=branch, kind=kind)
    if not (main / ".git").exists():
        typer.echo(f"✗ no clone for hive at {main} — clone it first", err=True)
        raise typer.Exit(1)
    path_exists = target.exists()
    branch_exists = _branch_exists(main, br)
    would = "reuse" if path_exists else "attach" if branch_exists else "create"
    start_point = ""
    if would == "create":
        start_point = measuring_base(cfg, entry, bead)
    return {
        "op": op,
        "hive": registry.hive_key(entry),
        "bead": bead,
        "branch": br,
        "path": str(target),
        "would": would,
        "start_point": start_point,
        "branch_exists": branch_exists,
        "path_exists": path_exists,
        "init": _rules(cfg, entry),
    }


def in_bead_worktree(target: Path, cwd: Path | None = None) -> bool:
    """True iff `cwd` (default: Path.cwd()) resolves to or is inside the bead's managed
    worktree at `target`. Used by claim/check/submit to warn when the caller is operating
    from the main clone instead of the worktree — absolute paths under the hive root resolve
    to the main clone (the wrong tree), not the worktree."""
    try:
        resolved = (cwd or Path.cwd()).resolve()
        t = target.resolve()
        return resolved == t or resolved.is_relative_to(t)
    except OSError:
        return False


def cwd_identity(cfg=None, cwd=None):
    """``((provider, org, repo) | None, leaf)`` for the current location — side-effect free
    (no typer.Exit / echo), so it's safe to stamp telemetry identity. Two resolution paths mirror
    ``_resolve_entry`` but quietly:
      - cwd under the shadow worktree root → triplet + worktree ``leaf`` from the path segments
        ``<root>/<provider>/<org>/<repo>/<leaf>`` (the managed-worktree case, whose path is NOT
        under $GIT_WORKSPACE);
      - else a real hive checkout under $GIT_WORKSPACE → ``workspace_identity`` triplet, leaf ``''``
        (the main clone is not a managed worktree);
      - neither → ``(None, '')``.
    """
    here = Path(cwd) if cwd else Path.cwd()
    root = config.root_containing(here, cfg)
    try:
        parts = here.resolve().relative_to(root).parts if root else ()
    except (ValueError, OSError):
        parts = ()
    if len(parts) >= 4:
        return (parts[0], parts[1], parts[2]), _leaf(parts[3])
    if len(parts) >= 3:
        return (parts[0], parts[1], parts[2]), ""
    return workspace_identity(str(here)), ""


def cwd_worktree_dir(cfg=None, cwd=None) -> Path | None:
    """The managed-worktree ROOT dir containing ``cwd`` (``<root>/<provider>/<org>/<repo>/<leaf>``),
    or ``None`` when ``cwd`` is not inside a managed worktree. Side-effect free (no typer.Exit /
    echo) — the path companion to ``cwd_identity``: where ``cwd_identity`` yields the telemetry
    triplet+leaf, this yields the worktree dir itself so a per-worktree overlay (``.ws/otel.env``)
    can be located even when ``cwd`` is nested below the worktree root. ``None`` for the main clone
    (under $GIT_WORKSPACE, not the shadow root) and anywhere outside the shadow root."""
    here = Path(cwd) if cwd else Path.cwd()
    root = config.root_containing(here, cfg)
    if root is None:
        return None
    try:
        parts = here.resolve().relative_to(root).parts
    except (ValueError, OSError):
        return None
    if len(parts) < 4:
        return None
    return root.joinpath(*parts[:4])


def _commits_behind(main: Path, branch: str, base: str) -> int:
    """Count of commits on `base` not yet reachable from `branch` (0 when the range can't be
    resolved) — the "how stale is this child" measure `_repoint_if_stale` re-points against."""
    res = _run_git(
        ["git", "-C", str(main), "rev-list", "--count", f"{branch}..{base}"],
        check=False,
        capture=True,
    )
    return int((res.stdout or "0").strip() or "0") if res.returncode == 0 else 0


def hidden_edit_note(target: Path) -> str:
    """What to add to "is it clean?" before a write into ``target``: ``""``, or the edits that
    ``git status`` does not show and a reset overwrites (bh-0vrrr3)."""
    try:
        edited = tracked_edits.hidden_edits(Path(target), heed_file_mode=False)
        marks = tracked_edits.marks(Path(target), edited) if edited else {}
    except (OSError, subprocess.SubprocessError) as exc:
        return f"its files hidden from git status could not be checked ({type(exc).__name__})"
    if not edited:
        return ""
    names = ", ".join(map(precious._printable, edited[:10]))
    commands = []
    for mark in ("assume-unchanged", "skip-worktree"):
        if files := [name for name in edited if mark in marks.get(name, ())]:
            words = " ".join(
                shlex.quote(name) if name.isprintable() else "<file>" for name in files[:10]
            )
            commands.append(f"`git update-index --no-{mark} -- {words}`")
    return (
        f"edited, hidden from git status: {names}; {' and '.join(commands)} "
        "(names are relative to the worktree root) "
        "shows the edit to git, then commit or discard it"
    )


def _repoint_if_stale(cfg, entry, main, branch, target, base_bead) -> None:
    """Re-point a child branch that was provisioned BEFORE its container was refreshed (bh-4wwi).

    An idempotent re-assign returns the existing worktree as-is, so a child forked off a now-stale
    container tip stays behind. When the child branch has NO unique commits and is behind its
    container tip, fast-forward it (`reset --hard`) to the refreshed tip — a lossless move, since it
    has no work of its own. A child with real commits is NEVER re-pointed (its work is preserved),
    and a dirty / elsewhere-checked-out worktree is left untouched with a warning."""
    base = measuring_base(cfg, entry, base_bead)
    count, _subjects = history(entry, branch, base)
    if count != 0:
        return  # real work on the child branch — never re-point it
    behind = _commits_behind(main, branch, base)
    if behind <= 0:
        return  # already at the container tip (or the range is unresolvable) — nothing to refresh
    hidden = hidden_edit_note(target)
    if current_branch(target) != branch or not is_clean(target) or hidden:
        typer.echo(
            f"WARNING: child {branch} is {behind} commit(s) behind {base} but its worktree is "
            f"dirty or checked out elsewhere — reusing it as-is; refresh by hand"
            + (f" ({hidden})" if hidden else ""),
            err=True,
        )
        return
    if issue := merge_workspace_issue(target, "HEAD", base):
        typer.echo(
            f"WARNING: child {branch} is {behind} commit(s) behind {base} and was not re-pointed, "
            f"reusing it as-is: in {target}, {issue}. Then re-run `bh work assign` / "
            "`bh work claim`",
            err=True,
        )
        return
    if reset_hard(target, base, submodules=True) == 0:
        typer.echo(f"✓ re-pointed stale child {branch} to refreshed {base} ({behind} commit(s))")


def pr_base_ref(cfg, entry) -> str:
    """The git ref a NEW bead branch forks from at the hive root (no started container above
    it): for a `kind=external` (contribution) hive, `upstream/<pr_base>` — freshly fetched from
    the `upstream` remote so a contribution's diff is measured against CURRENT upstream work,
    never a stale or locally-diverged `main`. Every other hive is unaffected: the local
    `config.integration_branch` name, unchanged.

    Fetch failure (offline, upstream unreachable) warns and falls back to the local branch name
    rather than hard-failing worktree provisioning — a degraded-but-working base beats a blocked
    claim."""
    base = config.pr_base(cfg, entry)
    if str((entry or {}).get("kind", "")) != "external":
        if shared_integration_active(cfg, entry):
            return shared_remote_ref(cfg, entry)
        return base
    main = registry.hive_dir(entry)
    fetched = _run_git(["git", "-C", str(main), "fetch", UPSTREAM_REMOTE, base], check=False)
    if fetched.returncode != 0:
        typer.echo(f"⚠ fetch {UPSTREAM_REMOTE} failed — basing off local {base} instead", err=True)
        return base
    return f"{UPSTREAM_REMOTE}/{base}"


#: The default remote a shared-integration hive publishes its integration branch to (bh-fk2xdd);
#: :func:`shared_remote` honours ``work.push_remote`` over it.
SHARED_REMOTE = "origin"

# Outcomes of :func:`shared_push` (bh-4nozqp).
SHARED_PUSHED = "pushed"
#: The remote moved past the leased sha: another frame won the race (retryable).
SHARED_STALE = "stale"
#: The remote refused the update for any other reason (a hook, a protected branch, a rewrite).
SHARED_REFUSED = "refused"
#: No per-ref verdict: the remote could not be reached or the status is unverifiable.
SHARED_UNREACHABLE = "unreachable"

#: ``git push --porcelain`` rejections that mean the remote moved under the lease, keyed by the
#: summary's verdict tag: the client-side check (``[rejected]``) and the receiving side's ref
#: transaction losing to a concurrent update (``[remote rejected]``). Each entry is a tuple of
#: substrings that must ALL appear, so ``cannot lock ref`` only counts when git says the ref "is
#: at X but expected Y" (not a stale ``.lock`` file) and a hook's refusal never reads as a race.
_LOST_RACE_REASONS = {
    "[rejected]": (("stale info",), ("fetch first",), ("non-fast-forward",)),
    "[remote rejected]": (("cannot lock ref", "but expected"), ("failed to update ref",)),
}


def shared_integration_active(cfg, entry) -> bool:
    """True iff this hive runs shared integration on this host (``open`` write policy AND the
    effective ``work.integration.mode`` is ``shared``, bh-ktyvw6). Decided by
    :func:`beadhive.guard.shared_integration` — the one resolver that applies tighten-only layering
    — and fails closed to ``False`` (local) when the policy or mode cannot be resolved."""
    guard = importlib.import_module("beadhive.guard")
    try:
        return bool(guard.shared_integration("author", cfg=cfg, hive_dir=registry.hive_dir(entry)))
    except Exception:  # noqa: BLE001 - unresolvable means local, never shared
        return False


def shared_remote(cfg, entry) -> str:
    """The ONE remote shared integration fetches from, leases against and pushes to (bh-4nozqp):
    ``work.push_remote`` (default :data:`SHARED_REMOTE`). Provisioning, the refresh audit's
    ancestry probe and the land all name it through here, so fetch and push cannot diverge.
    :func:`shared_remote_refusal` says whether shared integration may use it at all."""
    return str(config.push_remote(cfg, entry) or SHARED_REMOTE)


def shared_remote_refusal(remote: str) -> str:
    """Why shared integration refuses `remote`, or ``""``. ``upstream`` is pull-only (a
    contribution hive's source repo), so both :func:`shared_fetch` and :func:`shared_push` refuse
    it: fetching the integration tip from one remote and pushing it to another would lease
    against a tip the push target never had."""
    if remote == UPSTREAM_REMOTE:
        return (
            f"shared integration never fetches from or pushes to {UPSTREAM_REMOTE!r} "
            "(work.push_remote): it is pull-only"
        )
    return ""


@dataclass(frozen=True)
class SharedFetch:
    """One fetch of the integration branch: ``ref`` is the remote-tracking name
    (``origin/main``) and ``sha`` its tip; ``ok`` is false with git's ``detail`` on failure."""

    ok: bool
    ref: str
    sha: str = ""
    detail: str = ""


@dataclass(frozen=True)
class SharedPush:
    """One lease push of the integration branch: a ``SHARED_*`` status and git's own line."""

    status: str
    remote: str
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == SHARED_PUSHED


def shared_fetch(cfg, entry) -> SharedFetch:
    """Fetch ``<remote>/<integration_branch>`` with an explicit refspec
    (``+refs/heads/<b>:refs/remotes/<remote>/<b>``), so the tracking ref moves whatever the clone's
    configured fetch refspecs say, and return its tip. Never touches a local branch."""
    branch = config.integration_branch(cfg, entry)
    remote = shared_remote(cfg, entry)
    refusal = shared_remote_refusal(remote)
    if refusal:
        return SharedFetch(False, f"{remote}/{branch}", detail=refusal)
    main = registry.hive_dir(entry)
    tracking = f"refs/remotes/{remote}/{branch}"
    res = _run_git(
        ["git", "-C", str(main), "fetch", remote, f"+refs/heads/{branch}:{tracking}"],
        check=False,
        capture=True,
    )
    ref = f"{remote}/{branch}"
    if res.returncode != 0:
        return SharedFetch(False, ref, detail=((res.stderr or "") + (res.stdout or "")).strip())
    sha = worktree_merge._ref_sha(main, tracking)
    if not sha:
        return SharedFetch(False, ref, detail=f"{tracking} did not resolve after the fetch")
    return SharedFetch(True, ref, sha)


def _push_verdict(stdout: str, ref: str) -> tuple[str, str] | None:
    """``(flag, summary)`` for ``ref`` from ``git push --porcelain`` output, if reported."""
    for line in (stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[1].endswith(":" + ref):
            return parts[0][:1], parts[2].strip()
    return None


def _lost_race(summary: str) -> bool:
    """Whether a rejected ref's porcelain `summary` (``[rejected] (stale info)``) means the remote
    moved under the lease (:data:`_LOST_RACE_REASONS`), as opposed to any other refusal."""
    for tag, reasons in _LOST_RACE_REASONS.items():
        if summary.startswith(tag):
            return any(all(part in summary for part in reason) for reason in reasons)
    return False


def shared_push(cfg, entry, sha: str, expected: str) -> SharedPush:
    """Publish `sha` as the integration branch under a lease (bh-4nozqp)::

        git push --porcelain --force-with-lease=refs/heads/<b>:<expected> \
            <remote> <sha>:refs/heads/<b>

    The lease is the compare-and-swap that serializes frames: the update lands only while the
    remote still points at `expected`, the tip this frame fetched and merged onto. The refspec
    carries no ``+``, and `sha` must descend from `expected`, so this never rewrites a pushed tip.
    The verdict is read from git's per-ref porcelain status: a lost race is
    :data:`SHARED_STALE`, any other rejection :data:`SHARED_REFUSED`, no verdict
    :data:`SHARED_UNREACHABLE`. Never retries; the caller owns the retry budget."""
    branch = config.integration_branch(cfg, entry)
    remote = shared_remote(cfg, entry)
    refusal = shared_remote_refusal(remote)
    if refusal:
        return SharedPush(SHARED_REFUSED, remote, refusal)
    main = registry.hive_dir(entry)
    ref = f"refs/heads/{branch}"
    descends = _run_git(
        ["git", "-C", str(main), "merge-base", "--is-ancestor", expected, sha],
        check=False,
        capture=True,
    )
    if not expected or descends.returncode != 0:
        return SharedPush(
            SHARED_REFUSED,
            remote,
            f"{sha[:12]} does not descend from the leased tip {expected[:12]}",
        )
    res = _run_git(
        [
            "git",
            "-C",
            str(main),
            "push",
            "--porcelain",
            f"--force-with-lease={ref}:{expected}",
            remote,
            f"{sha}:{ref}",
        ],
        check=False,
        capture=True,
    )
    verdict = _push_verdict(res.stdout or "", ref)
    lines = [ln.strip() for ln in ((res.stderr or "") + "\n" + (res.stdout or "")).splitlines()]
    detail = next((ln for ln in reversed(lines) if ln), f"exit {res.returncode}")
    if verdict is None:
        return SharedPush(SHARED_UNREACHABLE, remote, detail)
    flag, summary = verdict
    if flag == "!":
        status = SHARED_STALE if _lost_race(summary) else SHARED_REFUSED
        return SharedPush(status, remote, summary or detail)
    if res.returncode == 0 and flag in (" ", "*", "="):
        return SharedPush(SHARED_PUSHED, remote, summary)
    return SharedPush(SHARED_UNREACHABLE, remote, summary or detail)


def shared_remote_ref(cfg, entry) -> str:
    """Fetch ``origin/<integration_branch>`` and return that remote-tracking ref (bh-fk2xdd).

    A shared-integration frame never forks from a stale local ``main``: provisioning uses the
    freshly fetched origin tip. A failed fetch REFUSES provisioning (exit 1) — unlike
    :func:`pr_base_ref`'s external-hive fallback there is no degraded local base to fall back on,
    because a stale base is exactly what shared mode exists to prevent."""
    fetched = shared_fetch(cfg, entry)
    if not fetched.ok:
        branch = config.integration_branch(cfg, entry)
        typer.echo(
            f"✗ shared integration: fetching {fetched.ref} failed, so no worktree was "
            f"provisioned (it would start from a stale local {branch})"
            + (f":\n  {fetched.detail}" if fetched.detail else ""),
            err=True,
        )
        raise typer.Exit(1)
    return fetched.ref


def measuring_base(
    cfg,
    entry,
    bead: str,
    bead_data: dict | None = None,
    *,
    fetch: bool = False,
    strict: bool = False,
    fork_of: str = "",
) -> str:
    """The ref a bead is MEASURED against (bh-vx6qni.3): ``integration_base``, except that a
    shared-integration hive whose bead forks from the integration branch itself measures against
    the remote-tracking ``<remote>/<b>`` instead of local ``<b>``, which lags whenever other
    frames push. The merge-base with the remote-tracking ref is the bead's real fork point (the
    shared claim forked it from that ref, and tracking refs only move forward), so ``base..bead``
    holds only the bead's own commits. A nested container base is a local branch and is returned
    unchanged, as is everything in local mode (same mode predicate as provisioning; an
    unresolvable mode fails closed to local), unless ``fork_of`` narrows it as below.

    ``fetch`` refreshes the tracking ref first (submit); a failed fetch keeps the existing ref
    with a one-line note. Read verbs leave it False. When the tracking ref is absent, ``strict``
    (submit) refuses with the fix; otherwise local ``<b>`` is used with a one-line warning.
    ``fork_of`` (a branch or sha) narrows the answer, in every mode, to the merge-base of the
    measured ref and that rev: the bead's own fork point, for tree-diffing callers (selective
    validation) that must not see commits other beads landed or other frames pushed after the
    bead forked. Against the moving tip those commits appear, reversed, in the bead's own
    receipt and invalidate keys its change never touched (bh-fectxl); a key's result at the fork
    tree is the head's result whenever the bead's own paths leave that key unaffected."""
    integration = config.integration_branch(cfg, entry)
    base = (
        integration_base(entry, bead, integration)
        if bead_data is None
        else integration_base(entry, bead, integration, bead_data)
    )
    if base != integration or not shared_integration_active(cfg, entry):
        return (base_of(entry, fork_of, base) or base) if fork_of else base
    remote = shared_remote(cfg, entry)
    ref = f"{remote}/{integration}"
    if shared_remote_refusal(remote):
        return base  # upstream is pull-only: no shared tracking ref exists for it
    if fetch:
        fetched = shared_fetch(cfg, entry)
        if not fetched.ok:
            typer.echo(
                f"· {ref} not refreshed (fetch failed); measuring against the existing "
                f"remote-tracking ref" + (f": {fetched.detail}" if fetched.detail else ""),
                err=True,
            )
    if worktree_merge._ref_sha(registry.hive_dir(entry), f"refs/remotes/{ref}"):
        return (base_of(entry, fork_of, ref) or ref) if fork_of else ref
    if strict:
        typer.echo(
            f"✗ shared integration: {ref} is absent, so {bead} cannot be measured and nothing "
            f"was submitted; run `git fetch {remote} +refs/heads/{integration}:"
            f"refs/remotes/{ref}` in the hive clone",
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(f"⚠ {ref} is absent; measuring against local {integration} instead", err=True)
    return base


def _refuse_if_codex_unreachable(cfg, entry, main: Path, target: Path) -> None:
    """bh-rpzaj: refuse to (re)provision `target` when THIS invocation is itself running as a
    Codex tool call (`config.codex_sandbox_active`) and `target` sits outside Codex's own
    default sandbox roots (`config.codex_default_sandbox_covers`) — bh's own process can
    write there (it's the one doing the provisioning), but the SAME Codex sub-agent's later
    `apply_patch`/file-edit tool calls, routed through that session's actual sandbox, cannot.
    A current managed project-local Codex grant makes that subtree reachable; a stale
    project-local grant still shadows a global grant, matching `hive_ready`'s precedence.
    Fails fast with the exact remediation instead of leaving a claimed bead the agent can
    never edit."""
    if not config.codex_sandbox_active() or config.codex_default_sandbox_covers(target):
        return
    # `hive` reaches the cross-hive stores, which must stay outside this module's import-time
    # closure (the publish entry point imports worktree). Grant inspection only happens while
    # provisioning from a Codex session, so load those existing helpers lazily at that boundary.
    hive = importlib.import_module(".hive", package=__package__)

    cur = hive.codex_grant_is_current(cfg, main, *registry.entry_triplet(entry))
    if cur is True:
        return
    # A project-local sandbox table shadows the ambient global table, including when its
    # managed grant is stale. Only a hive with no per-hive grant can use the global fallback.
    if cur is None and hive.global_codex_grant_is_current(cfg):
        return
    wt_root = config.worktrees_root(cfg)
    typer.echo(
        f"✗ worktree root {target} is outside Codex's default sandbox (cwd + $TMPDIR) — "
        "this session cannot write there.\n"
        "  Fix one: install the grant with `bh hive init --codex` · "
        "move worktrees.path under $TMPDIR (macOS purges it) · "
        f"relaunch codex with --add-dir {wt_root}",
        err=True,
    )
    raise typer.Exit(1)


def _warn_legacy_temp_root(cfg) -> None:
    """Loud notice on claim/ensure while macOS still has worktrees under the purged $TMPDIR."""
    message = config.legacy_temp_warning(cfg)
    if message:
        typer.echo(f"⚠ {message}", err=True)


def _repair_if_gutted(main: Path, target: Path, branch: str) -> None:
    """Re-attach path: a dir that lost its ``.git`` file (macOS $TMPDIR purge, bh-uwlsw) is
    repaired when provably safe, else refused with the reason — never silently reused."""
    from . import worktree_repair

    if not worktree_repair.is_gutted(target):
        return
    result = worktree_repair.repair_gutted(main, target, branch)
    if not result.ok:
        typer.echo(f"✗ {result.reason}", err=True)
        raise typer.Exit(1)
    typer.echo(f"✓ {result.reason}", err=True)


def ensure(cfg, hive, bead="", branch="", base_bead="", kind=""):
    """Idempotent provision/re-attach for `ws work`. Returns (entry, target, branch): reuse a live
    dir; else attach an existing branch into a fresh dir; else create the branch+dir forked off its
    `integration_base` — the nearest started container (a parent epic/workstream) or `integration`
    (start-point threading). Keys on `bead` (single-bead `wt/bead/<type>/<id>`) or a raw `branch`
    suffix (a work-group's shared `wt/<name>` worktree); `kind` fixes the bead branch's `<type>`
    (epic for a coordinator seat, else issue); `base_bead` names the bead whose container sets the
    start point (defaults to `bead`). Init runs only on a new dir.

    For a `kind=external` hive, `integration` (the root fallback `integration_base` climbs to)
    is `pr_base_ref`'s freshly-fetched `upstream/<branch>` — a contribution worktree is always
    created off upstream, never local main (see `pr_base_ref`).

    Refuses up front (bh-rpzaj) rather than provisioning a dir a Codex sub-agent's own tool
    calls can never reach — see `_refuse_if_codex_unreachable`."""
    entry, main, target, br = locate(cfg, hive, bead=bead, branch=branch, kind=kind)
    if not (main / ".git").exists():
        typer.echo(f"✗ no clone for hive at {main} — clone it first", err=True)
        raise typer.Exit(1)
    _refuse_if_codex_unreachable(cfg, entry, main, target)
    _warn_legacy_temp_root(cfg)
    if target.exists():
        _repair_if_gutted(main, target, br)
        if bead:  # only a single-bead child branch tracks a refreshable container tip
            _repoint_if_stale(cfg, entry, main, br, target, base_bead or bead)
        warn_init_rules_drift(cfg, entry, target)
        return entry, target, br
    new_branch = not _branch_exists(main, br)
    start_point = ""
    if new_branch:
        integration = pr_base_ref(cfg, entry)
        start_point = integration_base(entry, base_bead or bead, integration)
    _do_add(cfg, entry, main, br, target, new_branch=new_branch, start_point=start_point)
    return entry, target, br


#: What one container refresh did (bh-d7bncq). ``refreshed`` wrote (or fast-forwarded) the
#: canonical refresh; ``up-to-date`` found nothing to merge; every other status left the container
#: exactly where it was: ``diverged`` (local upstream behind/diverged from its tracking ref),
#: ``not-checked-out`` (no seat holds the branch), ``dirty`` (the seat has local changes) and
#: ``conflict`` (the merge conflicted on ``conflicts`` and was aborted, seat left clean).
#: The regenerate tier (generated-artifacts ADR A1.4) adds no status: a ``refreshed`` outcome
#: carries ``regenerated`` / ``retired`` when the tier wrote the bubble, or ``stale`` when it
#: fell back to the plain merge commit; a ``conflict`` carries the tier's ``reason``.
REFRESH_APPLIED = ("refreshed", "up-to-date")


@dataclass(frozen=True)
class ContainerRefresh:
    """The outcome of :func:`refresh_container`; ``detail`` is the one-line reason it stopped
    (or, for a ``stale`` refresh, the warning)."""

    status: str
    behind: int = 0
    merge_ref: str = ""
    workdir: Path | None = None
    conflicts: tuple[str, ...] = ()
    detail: str = ""
    #: ``(entry, path)`` for each path the regenerate tier wrote into the bubble.
    regenerated: tuple[tuple[str, str], ...] = ()
    #: Regenerate entries whose check stayed red on a clean merge: plain merge commit instead.
    stale: tuple[str, ...] = ()
    #: Retired generated paths the bubble deleted (A1.8).
    retired: tuple[str, ...] = ()
    #: Why the regenerate tier did not apply (``conflict``) or fell back (``stale``).
    reason: str = ""


def refresh_subject(branch: str, upstream: str) -> str:
    """The lifecycle-owned refresh bubble subject finish's spine audit recognises.

    Explicit conventional subject (bh-cgxc): a bare `git merge --no-edit` writes git's default
    "Merge branch …" subject, which a commitizen commit-msg hook rejects on hook-enforcing hives.
    `chore(merge)` keeps this a no-version-bump merge, mirroring the landing-bubble subjects."""
    return f"chore(merge): refresh {branch} from {upstream}"


def refresh_verb(branch: str) -> str:
    """The `bh work refresh <epic>` next step for container `branch` (bh-d7bncq)."""
    prefix = f"{_BEAD_PREFIX}epic/"
    epic = branch[len(prefix) :] if branch.startswith(prefix) else branch
    return f"`{config.BINARY_ALIAS} work refresh {epic}`"


def refresh_container(
    entry, branch: str, upstream: str, source: str = "", *, warn: bool = True
) -> ContainerRefresh:
    """Refresh a container branch from `upstream` (its own integration base, e.g. `main`) so a
    child provisioned mid-molecule forks from CURRENT upstream work, not the container's stale
    open-time base (: the container opens on the FIRST child dispatch and was
    never refreshed, so fixes landing on main were invisible to later children). Runs in the
    seat worktree holding the branch: `git merge` fast-forwards a strictly-behind container and
    otherwise records a merge commit ON THE CONTAINER — fine, since submit's history rules judge
    `base..child` only. NEVER blocks dispatch: a dirty seat or a conflicting merge warns loudly
    (merge aborted, seat left clean) and provisioning proceeds from the stale base.

    `source` (bh-fk2xdd, shared integration): the ref actually merged — the freshly fetched
    `origin/<upstream>` — while `upstream` still names the refresh in its lifecycle-owned subject
    (`chore(merge): refresh <branch> from <upstream>`). The local-vs-tracking divergence check is
    skipped: the source is the fetched remote tip itself, not a local branch.

    Returns a :class:`ContainerRefresh`. `warn=False` (the explicit `bh work refresh` verb,
    bh-d7bncq) suppresses the dispatch-time warnings so the caller can refuse instead; the
    refresh itself is the same code path either way.

    The regenerate tier (generated-artifacts ADR, Amendment 1, A1.4; bh-eceyr0) is opt-in per
    hive (`work.conflict.regenerate`). With entries configured, a non-fast-forward refresh merges
    `--no-commit`, runs the entries and their checks, and commits a bubble whose trailers name
    every path the tier wrote; a conflict whose every unmerged path is eligible is resolved the
    same way. Any failure aborts with the A1.5 cleanup (conflict) or falls back to the plain merge
    commit with a `stale` warning (clean merge). The retired-path rule (A1.8) runs even with no
    entry. With neither, the refresh is byte-for-byte the plain `git merge`."""

    def stopped(status: str, detail: str, advice: str = "", **extra) -> ContainerRefresh:
        if warn:
            typer.echo(f"WARNING: {detail}{advice}", err=True)
        return ContainerRefresh(status, merge_ref=merge_ref, detail=detail, **extra)

    proceed = " — provisioning from the stale base"

    main = registry.hive_dir(entry)
    merge_ref = source or upstream
    tracking = _run_git(
        ["git", "-C", str(main), "rev-parse", "--abbrev-ref", f"{upstream}@{{upstream}}"],
        check=False,
        capture=True,
    )
    tracking_ref = (tracking.stdout or "").strip() if tracking.returncode == 0 else ""
    if tracking_ref and not source:
        local = _run_git(["git", "-C", str(main), "rev-parse", upstream], check=False, capture=True)
        tracked = _run_git(
            ["git", "-C", str(main), "rev-parse", tracking_ref], check=False, capture=True
        )
        local_rev = (local.stdout or "").strip()
        tracked_rev = (tracked.stdout or "").strip()
        if local.returncode != 0 or tracked.returncode != 0 or local_rev != tracked_rev:
            # Unequal: lands accumulate on local main before an eventual push, so local being
            # strictly AHEAD of origin (tracked is an ancestor of local) is the normal, safe,
            # fast-forward-publishable case — proceed instead of refusing. Only refuse when local
            # is behind or has diverged (tracked is NOT an ancestor of local), or either rev is
            # unresolvable.
            ahead = (
                local.returncode == 0
                and tracked.returncode == 0
                and _run_git(
                    ["git", "-C", str(main), "merge-base", "--is-ancestor", tracked_rev, local_rev],
                    check=False,
                    capture=True,
                ).returncode
                == 0
            )
            if not ahead:
                return stopped(
                    "diverged",
                    f"refusing refresh of {branch} from {upstream}: local {upstream} "
                    f"diverges from remote-tracking ref {tracking_ref}",
                )
    res = _run_git(
        ["git", "-C", str(main), "rev-list", "--count", f"{branch}..{merge_ref}"],
        check=False,
        capture=True,
    )
    behind = int((res.stdout or "0").strip() or "0") if res.returncode == 0 else 0
    if behind == 0:
        # container already contains upstream's tip (or the range is unresolvable)
        return ContainerRefresh("up-to-date", merge_ref=merge_ref)
    stale = f"container {branch} is {behind} commit(s) behind {merge_ref}"
    workdir = clone_for_branch(entry, branch)
    if current_branch(workdir) != branch:
        return stopped(
            "not-checked-out",
            f"{stale} and checked out nowhere",
            proceed,
            behind=behind,
        )
    hidden = hidden_edit_note(workdir)
    if not is_clean(workdir) or hidden:
        return stopped(
            "dirty",
            f"{stale} but its seat worktree is dirty" + (f" ({hidden})" if hidden else ""),
            proceed,
            behind=behind,
            workdir=workdir,
        )
    if issue := merge_workspace_issue(workdir, "HEAD", merge_ref):
        return stopped(
            "dirty",
            f"{stale} but its seat worktree is dirty: in {workdir}, {issue}. Then run "
            f"{refresh_verb(branch)}",
            proceed,
            behind=behind,
            workdir=workdir,
        )
    return _merge_refresh(
        entry,
        branch,
        upstream,
        merge_ref,
        workdir,
        behind=behind,
        stale=stale,
        stopped=stopped,
        warn=warn,
    )


def _merge_refresh(
    entry, branch, upstream, merge_ref, workdir: Path, *, behind: int, stale: str, stopped, warn
) -> ContainerRefresh:
    """The merge step of :func:`refresh_container`, with the regenerate tier (A1.4).

    No regenerate entry and no retired-path conflict is exactly the plain `git merge`. A
    fast-forward never runs the tier. Every failure inside the tier is caught: a conflict aborts
    with the A1.5 cleanup, a clean merge falls back to the plain merge commit."""
    subject = refresh_subject(branch, upstream)
    entries = _regenerate_entries(entry)
    head_res = _run_git(
        ["git", "-C", str(workdir), "rev-parse", "--verify", "HEAD"], check=False, capture=True
    )
    head = (head_res.stdout or "").strip() if head_res.returncode == 0 else ""
    theirs_res = _run_git(
        ["git", "-C", str(workdir), "rev-parse", "--verify", f"{merge_ref}^{{commit}}"],
        check=False,
        capture=True,
    )
    theirs = (theirs_res.stdout or "").strip() if theirs_res.returncode == 0 else ""
    seat = (
        _TierSeat(entry, workdir, branch, head, theirs, _untracked(workdir))
        if head and theirs
        else None
    )
    proceed = " — provisioning from the stale base"

    def merge(*flags: str):
        return _run_git(
            [
                "git",
                "-C",
                str(workdir),
                "-c",
                "rerere.enabled=false",
                "merge",
                *flags,
                "-m",
                subject,
                merge_ref,
            ],
            check=False,
            capture=True,
        )

    def done(regenerated=(), retired=(), stale_entries=(), detail="", reason=""):
        typer.echo(
            f"✓ refreshed container {branch} from {upstream} ({behind} commit(s))"
            f"{_tier_summary(regenerated, retired)}"
        )
        return ContainerRefresh(
            "refreshed",
            behind=behind,
            merge_ref=merge_ref,
            workdir=workdir,
            detail=detail,
            regenerated=tuple(regenerated),
            stale=tuple(stale_entries),
            retired=tuple(retired),
            reason=reason,
        )

    def conflicted(conflicts, reason="", outcome="CONFLICTS"):
        paths = f" ({', '.join(conflicts)})" if conflicts else ""
        tier = f"; regenerate tier: {reason}" if reason else ""
        return stopped(
            "conflict",
            f"{stale} and merging it {outcome}{paths}{tier}",
            f"{proceed}; resolve the conflicting paths through a reviewed child or an upstream "
            f"forward fix, then run {refresh_verb(branch)} (or rerun `bh work assign` / "
            "`bh work claim`); do not merge upstream into the container by hand",
            behind=behind,
            workdir=workdir,
            conflicts=conflicts,
            reason=reason,
        )

    def unclean(conflicts, reason, outcome="CONFLICTS"):
        dirty = ", ".join(dirty_paths(workdir)) or "(unknown)"
        return conflicted(
            conflicts, f"{reason}; cleanup could NOT restore a clean seat, dirty: {dirty}", outcome
        )

    # a fast-forward's result is upstream's own tree: the tier never runs on it (A1.4)
    tiered = bool(entries and seat) and (
        _run_git(
            ["git", "-C", str(workdir), "merge-base", "--is-ancestor", head, merge_ref],
            check=False,
            capture=True,
        ).returncode
        != 0
    )
    merged = merge("--no-ff", "--no-commit") if tiered else merge()
    if merged.returncode == 0 and not tiered:
        return done()
    if merged.returncode == 0:
        try:
            return done(*_tier_bubble(seat, subject, _RegenerateRun(workdir, entries, {}, ())))
        except Exception as exc:  # noqa: BLE001 - refresh never blocks dispatch (A1.4)
            reason = str(exc) or type(exc).__name__
            names = tuple(getattr(exc, "entries", ())) or tuple(e.name for e in entries)
        if not _tier_cleanup(seat):
            return unclean((), reason)
        merged = merge()
        if merged.returncode == 0:
            detail = (
                f"refreshed {branch} from {upstream} with the plain merge commit, but regenerate "
                f"entry {', '.join(names)} is STALE ({reason}); a later gate on the container "
                "fails until its generated files are regenerated"
            )
            if warn:
                typer.echo(f"WARNING: {detail}", err=True)
            return done(stale_entries=names, detail=detail, reason=reason)
        # the textual merge was clean, so this is not a conflict: say what actually failed
        failed = (
            f"{reason}; the tier was abandoned, then the plain merge commit failed"
            f"{_last_line(merged.stderr or merged.stdout)}"
        )
        if not _tier_cleanup(seat):
            return unclean((), failed, "FAILED")
        return conflicted((), failed, "FAILED")
    unmerged = _run_git(
        ["git", "-C", str(workdir), "diff", "--name-only", "--diff-filter=U"],
        check=False,
        capture=True,
    )
    conflicts = tuple(line.strip() for line in (unmerged.stdout or "").splitlines() if line.strip())
    stages = _unmerged_stages(workdir)
    found = classify_unmerged(stages, entries, RETIRED_GENERATED_PATHS)
    if seat and stages and not found.ineligible:
        try:
            tier = _RegenerateRun(workdir, entries, dict(found.eligible), found.retired)
            return done(*_tier_bubble(seat, subject, tier))
        except Exception as exc:  # noqa: BLE001 - refresh never blocks dispatch (A1.4)
            reason = str(exc) or type(exc).__name__
        if not _tier_cleanup(seat):
            return unclean(conflicts, reason)
        return conflicted(conflicts, reason)
    if not entries or not seat:
        _run_git(
            ["git", "-C", str(workdir), "-c", "submodule.recurse=false", "merge", "--abort"],
            check=False,
            capture=True,
        )
        return conflicted(conflicts)
    reason = "; ".join(f"{path}: {why}" for path, why in found.ineligible) or "merge failed"
    reason = f"not eligible ({reason})"
    if not _tier_cleanup(seat):
        return unclean(conflicts, reason)
    return conflicted(conflicts, reason)


# ---- regenerate tier (generated-artifacts ADR, Amendment 1, A1.3-A1.8; bh-eceyr0) -----------

#: The three generated files `bh-cdppxv` stopped writing, reading and guarding (A1.8). A refresh
#: whose upstream deleted one while the container still modified it resolves the modify/delete
#: by deleting the path, with no config key and even when no regenerate entry is configured.
RETIRED_GENERATED_PATHS = frozenset(
    {
        "docs/design/config-module-structural-metrics.json",
        "docs/design/module-inventory-v1.json",
        "docs/design/transport-projection-inventory-v1.json",
    }
)

#: Seconds between SIGTERM and SIGKILL for a tier command past its timeout (A1.5 rule 4).
TIER_KILL_GRACE_SECONDS = 10.0
#: Where a resolver's three stage files live while it runs: inside the seat, because a fenced
#: command (`scripts/isolate`) sees a private tmpfs `/tmp`. Removed before rule 2 reads the tree.
_TIER_STAGE_DIR = Path(".bh") / "regenerate-stages"


class _TierAbort(Exception):
    """A regenerate-tier rule or command failed. ``str()`` names the entry and the rule;
    ``entries`` names the entries the clean-merge fallback reports as stale."""

    def __init__(self, reason: str, entries: tuple[str, ...] = ()):
        super().__init__(reason)
        self.entries = entries


@dataclass(frozen=True)
class TierCommandResult:
    """One tier command's outcome; ``returncode`` is ``None`` when it timed out."""

    returncode: int | None
    output: str = ""

    @property
    def timed_out(self) -> bool:
        return self.returncode is None


def _signal_group(pgid: int, sig: int, killpg) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        killpg(pgid, sig)


def run_tier_command(
    argv,
    *,
    cwd: Path,
    env: dict,
    timeout: float,
    popen=None,
    killpg=None,
    grace: float = TIER_KILL_GRACE_SECONDS,
) -> TierCommandResult:
    """Run one regenerate-tier command (A1.5 rule 4, A1.6) in a new session.

    A missing executable is exit 127. Past `timeout` the whole process group gets SIGTERM, then
    SIGKILL after `grace` seconds. A command that exits in time still has its process group
    killed afterwards, so nothing it left running in the background outlives it and writes into
    the seat while the tier stages. `popen` / `killpg` are seams for tests."""
    import signal

    popen = popen or subprocess.Popen
    killpg = killpg or os.killpg
    try:
        proc = popen(
            list(argv),
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as exc:  # missing executable, not executable: a non-zero exit (rule 4)
        return TierCommandResult(127, f"{argv[0] if argv else '?'}: {exc.strerror or exc}")
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass
    else:
        _signal_group(proc.pid, signal.SIGKILL, killpg)  # leftovers of a finished command
        return TierCommandResult(proc.returncode, (out or b"").decode("utf-8", "replace"))
    _signal_group(proc.pid, signal.SIGTERM, killpg)
    try:
        proc.communicate(timeout=grace)
    except subprocess.TimeoutExpired:
        _signal_group(proc.pid, signal.SIGKILL, killpg)
        proc.kill()
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
    return TierCommandResult(None, f"timed out after {timeout:g}s; process group killed")


def _tier_git(workdir: Path, *args, check: bool = True, text_input=None):
    """git in the seat; a failure raises :class:`_TierAbort` unless ``check=False``."""
    res = _run_git(
        ["git", "-C", str(workdir), *args],
        check=False,
        capture=True,
        **({"text_input": text_input} if text_input is not None else {}),
    )
    if check and res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip().splitlines()
        verb = next((arg for arg in args if not arg.startswith("-")), "?")
        raise _TierAbort(f"git {verb} failed: {detail[-1] if detail else res.returncode}")
    return res


#: ``git --literal-pathspecs``: rule 3 stages the exact path list, so no path is a pathspec glob.
_LITERAL = "--literal-pathspecs"


def _nul_paths(output: str) -> list[str]:
    return [path for path in (output or "").split("\0") if path]


def _unmerged_stages(workdir: Path) -> dict[str, frozenset[int]]:
    res = _tier_git(workdir, "ls-files", "-u", "-z", check=False)
    return parse_unmerged_stages(res.stdout or "") if res.returncode == 0 else {}


def _changed_paths(workdir: Path) -> set[str]:
    """A1.5 rule 2's changed set: the working tree against the merge's own index (so paths the
    merge staged do not appear), plus untracked, non-ignored files."""
    diff = _tier_git(workdir, "diff", "--name-only", "-z")
    untracked = _tier_git(workdir, "ls-files", "--others", "--exclude-standard", "-z")
    return set(_nul_paths(diff.stdout)) | set(_nul_paths(untracked.stdout))


def _index_entries(workdir: Path) -> dict[str, tuple[str, ...]]:
    """The seat's index, one ``ls-files -s -v`` record list per path (mode, blob, stage and the
    assume-unchanged / skip-worktree tag), so any staging by a tier command shows."""
    records: dict[str, list[str]] = {}
    for record in _nul_paths(_tier_git(workdir, "ls-files", "-s", "-v", "-z").stdout):
        meta, _tab, path = record.partition("\t")
        records.setdefault(path, []).append(meta)
    return {path: tuple(sorted(metas)) for path, metas in records.items()}


def _symbolic_head(workdir: Path) -> str:
    res = _tier_git(workdir, "symbolic-ref", "-q", "HEAD", check=False)
    return (res.stdout or "").strip() if res.returncode == 0 else ""


@dataclass(frozen=True)
class _TierSeat:
    """The refresh the tier runs in: the seat on `branch` at the recorded `head`, merging the
    upstream commit `theirs` (resolved before the merge, so no command can repoint it)."""

    entry: dict
    workdir: Path
    branch: str
    head: str
    theirs: str
    #: What the seat held beside its tracked files before the merge (:func:`_untracked`): none
    #: of it is the tier's to remove. ``None`` when it could not be listed.
    before: frozenset[str] | None = None

    @property
    def ref(self) -> str:
        return f"refs/heads/{self.branch}"

    def held(self, path: str) -> bool:
        """Whether the untracked ``path`` was there before the merge."""
        before = self.before or frozenset()
        # itself, or a directory above it that was listed as one entry
        return path in before or any(
            path[: end + 1] in before for end, char in enumerate(path) if char == "/"
        )


def _untracked(workdir: Path) -> frozenset[str] | None:
    """Every untracked file in ``workdir``, ignored or not. A directory that an ignore rule
    matches, and a repository of its own, is one entry with a slash at the end. Any other
    directory is listed file by file: one that holds only leftovers is not itself "there".
    ``None`` when git cannot list them."""
    listed = git_reader(workdir)(
        "status",
        "--porcelain=v1",
        "--ignored=matching",
        "--untracked-files=all",
        "--no-renames",
        "-z",
    )
    if listed.returncode != 0:
        return None
    return frozenset(
        record[3:] for record in _nul_paths(listed.stdout) if record[:2] in ("??", "!!")
    )


def _remove_made(seat: _TierSeat) -> None:
    """Remove the untracked, non-ignored files that appeared since the merge began. Not `git
    clean`: what hid a file then need not hide it now (a command may have removed an untracked
    `.gitignore`), and nothing that was already there is removed."""
    if seat.before is None:
        return
    made = git_reader(seat.workdir)("ls-files", "--others", "--exclude-standard", "-z")
    for path in _nul_paths(made.stdout):
        # A trailing slash is a repository of its own, which `git clean -fd` leaves too.
        if path.endswith("/") or seat.held(path):
            continue
        target = seat.workdir / path
        with contextlib.suppress(OSError):
            target.unlink()
            for parent in target.parents:
                if parent == seat.workdir:
                    break
                parent.rmdir()  # stops at the first directory that still holds something


def _tier_cleanup(seat: _TierSeat) -> bool:
    """A1.5 abort and cleanup: abort the merge, hard-reset to the recorded `head`, remove the
    untracked non-ignored output (:func:`_remove_made`), then assert the seat is clean, on
    the container branch, at `head`. A command that switched or detached `HEAD` is undone first,
    so the reset moves the container branch and no other ref."""
    workdir = seat.workdir
    with contextlib.suppress(OSError):
        shutil.rmtree(workdir / _TIER_STAGE_DIR)
    if _symbolic_head(workdir) != seat.ref:
        _tier_git(workdir, "symbolic-ref", "HEAD", seat.ref, check=False)
    keep = ("-c", "submodule.recurse=false")  # as the merge: it moved no submodule
    _tier_git(workdir, *keep, "merge", "--abort", check=False)
    _tier_git(workdir, *keep, "reset", "-q", "--hard", seat.head, check=False)
    _remove_made(seat)
    at = _tier_git(workdir, "rev-parse", "--verify", "HEAD", check=False)
    return (
        is_clean(workdir)
        and _symbolic_head(workdir) == seat.ref
        and (at.stdout or "").strip() == seat.head
    )


def _last_line(output: str) -> str:
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    return f": {lines[-1][:200]}" if lines else ""


class _RegenerateRun:
    """One refresh's run of the tier over a merged, uncommitted seat (A1.4 order, A1.5 rules).

    `conflicted` maps each entry-eligible conflicted path to its entry's name; `retired` holds
    the retired paths chosen at classification, which nothing touches until staging."""

    def __init__(self, workdir: Path, entries, conflicted: dict[str, str], retired):
        self.workdir = workdir
        self.entries = list(entries)
        self.conflicted = dict(conflicted)
        self.retired = tuple(sorted(retired))
        self.ran: list = []
        self.env_base = dict(os.environ)
        # the merge's own index: only the rule 3 staging step may change it
        self.index = _index_entries(workdir)

    def _command(self, entry, what: str, argv) -> TierCommandResult:
        env = regenerate_environment(self.env_base, str(self.workdir), list(entry.pythonpath))
        # looked up per call so tests can substitute the module's `run_tier_command`
        result = run_tier_command(argv, cwd=self.workdir, env=env, timeout=float(entry.timeout))
        self._index_unchanged(entry, what)
        return result

    def _index_unchanged(self, entry, what: str) -> None:
        """A1.5 rule 2 for the index: rule 2's diff reads the working tree against the CURRENT
        index, so a command that stages a path itself would hide it; any index change aborts."""
        now = _index_entries(self.workdir)
        if now != self.index:
            changed = sorted(
                p for p in set(now) | set(self.index) if now.get(p) != self.index.get(p)
            )
            raise _TierAbort(
                f"entry {entry.name!r}: {what} changed the index at {', '.join(changed)}; only the "
                "tier stages, and only its exact path list (rule 2)",
                (entry.name,),
            )

    def _require(self, entry, what: str, argv) -> None:
        result = self._command(entry, what, argv)
        if result.timed_out:
            raise _TierAbort(
                f"entry {entry.name!r}: {what} timed out after {entry.timeout}s (rule 4)",
                (entry.name,),
            )
        if result.returncode != 0:
            raise _TierAbort(
                f"entry {entry.name!r}: {what} exited {result.returncode} (rule 4)"
                f"{_last_line(result.output)}",
                (entry.name,),
            )

    def _check_green(self, entry) -> bool:
        result = self._command(entry, "check", entry.check)
        return not result.timed_out and result.returncode == 0

    def _ran_globs(self) -> list[str]:
        return [glob for entry in self.ran for glob in entry.paths]

    def _rule2(self, entry=None) -> set[str]:
        changed = _changed_paths(self.workdir)
        outside = paths_outside_globs(
            changed, set(self.conflicted) | set(self.retired), self._ran_globs()
        )
        if outside:
            who = f"entry {entry.name!r}" if entry is not None else "the tier"
            raise _TierAbort(
                f"{who} changed {', '.join(outside)}, outside the globs of the entries that ran "
                "(rule 2)",
                (entry.name,) if entry is not None else tuple(e.name for e in self.ran),
            )
        return changed

    def _resolve(self, entry, path: str) -> None:
        stage_root = self.workdir / _TIER_STAGE_DIR / secrets.token_hex(4)
        files = {}
        for stage, name in ((1, "base"), (2, "ours"), (3, "theirs")):
            target = stage_root / name / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as handle:
                res = subprocess.run(
                    ["git", "-C", str(self.workdir), "cat-file", "blob", f":{stage}:{path}"],
                    stdout=handle,
                    stderr=subprocess.PIPE,
                    env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                    check=False,
                )
            if res.returncode != 0:
                raise _TierAbort(f"entry {entry.name!r}: cannot read stage :{stage}:{path}")
            files[name] = str(target)
        try:
            argv = substitute_resolver_argv(entry.run, path=path, **files)
            self._require(entry, f"resolver run on {path}", argv)
            (self.workdir / path).write_bytes(Path(files["ours"]).read_bytes())
        finally:
            shutil.rmtree(self.workdir / _TIER_STAGE_DIR, ignore_errors=True)
            with contextlib.suppress(OSError):
                (self.workdir / _TIER_STAGE_DIR).parent.rmdir()  # only if empty

    def run(self) -> tuple[tuple[str, str], ...]:
        """Resolvers, generators, every check, rules 1/2/4. Returns the ``(entry, path)`` pairs
        to stage (rule 3 is :meth:`stage`); raises :class:`_TierAbort` on any failure."""
        before = {path: (self.workdir / path).read_bytes() for path in self.conflicted}
        by_name = {entry.name: entry for entry in self.entries}
        for path, name in sorted(self.conflicted.items()):
            entry = by_name[name]
            if entry.kind == "resolver":
                self._resolve(entry, path)
                if entry not in self.ran:
                    self.ran.append(entry)
        for entry in self.entries:
            if entry.kind != "generator":
                continue
            owns_conflict = entry.name in self.conflicted.values()
            if owns_conflict or not self._check_green(entry):
                self._require(entry, "run", entry.run)
                self.ran.append(entry)
                self._rule2(entry)
        red = [entry.name for entry in self.entries if not self._check_green(entry)]
        if red:
            raise _TierAbort(
                f"entry {', '.join(map(repr, red))}: check still red after the tier (rule 4)",
                tuple(red),
            )
        for path, name in sorted(self.conflicted.items()):
            target = self.workdir / path
            owner = f"entry {name!r}: conflicted {path}"
            if not target.is_file():
                raise _TierAbort(f"{owner} was removed, not rewritten (rule 1)")
            data = target.read_bytes()
            if data == before[path]:
                raise _TierAbort(f"{owner} was not rewritten (rule 1)")
            if has_conflict_markers(data):
                raise _TierAbort(f"{owner} still holds conflict markers (rule 1)")
        changed = self._rule2()
        out = []
        for path in sorted(changed - set(self.retired)):
            name = self.conflicted.get(path) or next(
                entry.name
                for entry in self.ran
                if any(fnmatch.fnmatch(path, glob) for glob in entry.paths)
            )
            out.append((name, path))
        return tuple(out)

    def stage(self, regenerated) -> None:
        """A1.5 rule 3: explicit paths only, then the post-check."""
        for path in self.retired:
            _tier_git(self.workdir, _LITERAL, "rm", "-q", "--", path)
        paths = [path for _name, path in regenerated]
        if paths:
            _tier_git(self.workdir, _LITERAL, "add", "--", *paths)
        left = _tier_git(self.workdir, "diff", "--name-only", "--diff-filter=U", "-z")
        if _nul_paths(left.stdout):
            raise _TierAbort(f"unmerged after staging: {', '.join(_nul_paths(left.stdout))}")
        for path in self.retired:
            indexed = _tier_git(self.workdir, _LITERAL, "ls-files", "-s", "--", path)
            if (indexed.stdout or "").strip() or (self.workdir / path).exists():
                raise _TierAbort(f"retired {path} is still in the index or tree (rule 3)")


def _regenerate_entries(entry) -> list:
    """The hive's regenerate entries (per hive only, A1.7); any read failure is no tier."""
    try:
        return list(config.regenerate_entries(None, entry))
    except Exception:  # noqa: BLE001 - refresh never blocks dispatch
        return []


def _commit_bubble(seat: _TierSeat, message: str, entries) -> None:
    """Commit the staged merge as the refresh bubble: first parent the recorded `head`, second
    the upstream commit recorded before the merge, tree the index. Built with `git commit-tree`
    like :func:`record_absorbed_refresh` (signed exactly when the seat signs its commits), so no
    commit hook runs tree code outside the entries' own fence.

    Before any ref moves, the commit must pass the same trailer and tree audit every lifecycle
    guard runs on it (A1.11), and `refs/heads/<branch>` is moved explicitly, from `head` only,
    with `HEAD` still attached to it."""
    workdir = seat.workdir
    if _symbolic_head(workdir) != seat.ref:
        raise _TierAbort(f"HEAD is no longer {seat.ref} (a tier command switched branches)")
    merging = _tier_git(workdir, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
    if (merging.stdout or "").strip() != seat.theirs:
        raise _TierAbort(f"MERGE_HEAD is no longer the refreshed upstream {seat.theirs[:12]}")
    tree = _tier_git(workdir, "write-tree").stdout.strip()
    signing = ["-S"] if _signs_commits(workdir) else []
    made = _tier_git(
        workdir,
        "commit-tree",
        *signing,
        tree,
        "-p",
        seat.head,
        "-p",
        seat.theirs,
        "-F",
        "-",
        text_input=message,
    )
    bubble = made.stdout.strip()
    errors = _bubble_audit_errors(seat, bubble, entries)
    if errors:
        raise _TierAbort(f"the bubble fails the refresh audit: {'; '.join(errors)}")
    _tier_git(workdir, "update-ref", "-m", "refresh: regenerate tier", seat.ref, bubble, seat.head)
    _tier_git(workdir, "merge", "--quit")


def _bubble_audit_errors(seat: _TierSeat, bubble: str, entries) -> list[str]:
    """The A1.11 trailer and tree audit on a bubble the tier has written but not yet recorded:
    its tree against ``git merge-tree`` of `head` and the upstream commit, its trailers against
    the entries this refresh ran with."""
    remerge = refresh_remerge(seat.entry, bubble, seat.head, seat.theirs)
    if remerge is None:
        return [f"cannot re-merge {seat.head[:12]} and {seat.theirs[:12]} to audit the bubble"]
    return audit_refresh_tree(
        bubble[:12],
        parse_refresh_trailers(remerge.trailers),
        differing=remerge.differing,
        conflicted=remerge.conflicted,
        entry_globs={item.name: list(item.paths) for item in entries},
        retired_paths=RETIRED_GENERATED_PATHS,
        present=remerge.present,
    )


def _tier_bubble(
    seat: _TierSeat, subject: str, tier: _RegenerateRun
) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """Run `tier`, stage and commit the bubble; returns ``(regenerated, retired)``."""
    regenerated = tier.run()
    # Staged, such a file would be removed by the cleanup's ``reset --hard``.
    if held := [path for _name, path in regenerated if seat.held(path)]:
        raise _TierAbort(f"{', '.join(held)} was in the seat before the merge and is not tracked")
    tier.stage(regenerated)
    message = refresh_message(subject, regenerated, tier.retired)
    _commit_bubble(seat, message, tier.entries)
    return regenerated, tier.retired


def _tier_summary(regenerated, retired) -> str:
    parts = []
    if regenerated:
        names = ", ".join(sorted({name for name, _path in regenerated}))
        parts.append(f"regenerated {len(regenerated)} path(s) via {names}")
    if retired:
        parts.append(f"retired {len(retired)} path(s)")
    return f"; {'; '.join(parts)}" if parts else ""


@dataclass(frozen=True)
class RefreshRemerge:
    """What the refresh-bubble tree audit (A1.11 check 2) compares, read from the main clone.

    ``differing``: paths where the bubble's tree differs (blob or mode) from
    ``git merge-tree --write-tree <first> <second>``; ``conflicted``: the paths that re-merge
    reports as conflicted; ``trailers``: the bubble's parsed trailer block; ``present``: the
    :data:`RETIRED_GENERATED_PATHS` the bubble's tree still holds."""

    differing: tuple[str, ...]
    conflicted: tuple[str, ...]
    trailers: str
    present: frozenset[str]


def refresh_remerge(entry, sha: str, first: str, second: str) -> RefreshRemerge | None:
    """Re-merge a refresh bubble's two parents and diff the result against its tree.

    Read-only on the hive: `git merge-tree --write-tree` writes the merged tree's new objects
    into a throwaway object directory (the hive's own objects are an alternate), so a guard
    never adds objects to the shared store. ``None`` when any step fails, which the audit
    refuses (fail closed)."""
    main = registry.hive_dir(entry)
    common = _run_git(
        ["git", "-C", str(main), "rev-parse", "--git-common-dir"], check=False, capture=True
    )
    if common.returncode != 0 or not (common.stdout or "").strip():
        return None
    objects = (Path(main) / common.stdout.strip()).resolve() / "objects"
    with tempfile.TemporaryDirectory(prefix="bh-refresh-audit-") as scratch:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env |= {"GIT_OBJECT_DIRECTORY": scratch, "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects)}

        def git(*args):
            return run(["git", "-C", str(main), *args], check=False, capture=True, env=env)

        merged = git(
            "merge-tree", "--write-tree", "--name-only", "-z", "--no-messages", first, second
        )
        fields = (merged.stdout or "").split("\0")
        if merged.returncode not in (0, 1) or not fields[0].strip():
            return None
        tree, conflicted = fields[0].strip(), tuple(sorted({p for p in fields[1:] if p}))
        diff = git("diff-tree", "-r", "--no-renames", "--name-only", "-z", tree, sha)
        trailers = git("log", "-1", "--format=%(trailers:only,unfold)", sha)
        listed = git(
            "ls-tree", "-r", "--name-only", "-z", sha, "--", *sorted(RETIRED_GENERATED_PATHS)
        )
        if diff.returncode != 0 or trailers.returncode != 0 or listed.returncode != 0:
            return None
        return RefreshRemerge(
            differing=tuple(sorted({p for p in (diff.stdout or "").split("\0") if p})),
            conflicted=conflicted,
            trailers=trailers.stdout or "",
            present=frozenset(p for p in (listed.stdout or "").split("\0") if p),
        )


def _signs_commits(workdir) -> bool:
    """Whether the effective git config of `workdir` sets commit.gpgsign (worktree-scoped agent
    signing included); `git config --type=bool` normalises yes/on/1 to `true`."""
    res = _run_git(
        ["git", "-C", str(workdir), "config", "--type=bool", "--get", "commit.gpgsign"],
        check=False,
        capture=True,
    )
    return res.returncode == 0 and (res.stdout or "").strip() == "true"


def record_absorbed_refresh(entry, branch: str, upstream: str, merge_ref: str) -> str:
    """Write the canonical refresh bubble for a container that ALREADY contains `merge_ref`'s tip
    through a reviewed child's merge (bh-d7bncq decision (a), the bh-aeyuyi shape).

    `git merge` is a no-op there, so the bubble is built directly: first parent = the current
    container tip, second parent = the upstream tip, tree = the container tip's own tree. It
    therefore introduces no content and asserts only what the graph already proves (the
    upstream tip is reachable from the container). Refuses, writing nothing, unless the seat
    holds `branch`, is clean, and `merge_ref` really is an ancestor of the tip. Returns the new
    commit sha; raises :class:`ValueError` with the reason on refusal."""
    workdir = clone_for_branch(entry, branch)
    if current_branch(workdir) != branch:
        raise ValueError(f"container {branch} is checked out nowhere")
    if not is_clean(workdir):
        raise ValueError(f"the seat worktree {workdir} holding {branch} is dirty")

    def rev(ref: str) -> str:
        res = _run_git(
            ["git", "-C", str(workdir), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            check=False,
            capture=True,
        )
        return (res.stdout or "").strip() if res.returncode == 0 else ""

    tip, upstream_tip = rev(branch), rev(merge_ref)
    if not tip or not upstream_tip:
        raise ValueError(f"cannot resolve {branch} or {merge_ref}")
    contained = _run_git(
        ["git", "-C", str(workdir), "merge-base", "--is-ancestor", upstream_tip, tip],
        check=False,
        capture=True,
    )
    if contained.returncode != 0:
        raise ValueError(f"{branch} does not contain {merge_ref}; run the merging refresh instead")
    # `git commit-tree` ignores commit.gpgsign (git 2.9.1+) while the merging refresh's
    # `git merge` honours it, so pass `-S` explicitly to sign this bubble exactly when the seat's
    # config signs every other refresh bubble (agent SSH signing).
    made = _run_git(
        [
            "git",
            "-C",
            str(workdir),
            "commit-tree",
            *(["-S"] if _signs_commits(workdir) else []),
            f"{tip}^{{tree}}",
            "-p",
            tip,
            "-p",
            upstream_tip,
            "-m",
            refresh_subject(branch, upstream),
        ],
        check=False,
        capture=True,
    )
    bubble = (made.stdout or "").strip()
    if made.returncode != 0 or not bubble:
        raise ValueError(f"git commit-tree failed: {(made.stderr or '').strip()}")
    moved = _run_git(
        ["git", "-C", str(workdir), "merge", "--ff-only", "-q", bubble], check=False, capture=True
    )
    if moved.returncode != 0:
        raise ValueError(f"could not fast-forward {branch}: {(moved.stderr or '').strip()}")
    return bubble


def history(entry, branch, base, first_parent=False):
    """Compatibility facade for ``worktree_git.impl_history``."""
    return _worktree_git.impl_history(entry, branch, base, first_parent=first_parent)


def signature_status(entry, branch, base) -> list[tuple[str, str, str]]:
    """Compatibility facade for ``worktree_git.impl_signature_status``."""
    return _worktree_git.impl_signature_status(entry, branch, base)


def commit_messages(entry, branch, base) -> list[str]:
    """Compatibility facade for ``worktree_git.impl_commit_messages``."""
    return _worktree_git.impl_commit_messages(entry, branch, base)


def commit_shas(entry, branch, base) -> list[str]:
    """Compatibility facade for ``worktree_git.impl_commit_shas``."""
    return _worktree_git.impl_commit_shas(entry, branch, base)


def _pid_alive(pid: int) -> bool:
    """Compatibility facade for ``worktree_verify.impl__pid_alive``."""
    return _worktree_verify.impl__pid_alive(pid)


def _pid_state(pid: int) -> str:
    """Compatibility facade for ``worktree_verify.impl__pid_state``."""
    return _worktree_verify.impl__pid_state(pid)


def _pid_start(pid: int) -> str:
    """Compatibility facade for ``worktree_verify.impl__pid_start``."""
    return _worktree_verify.impl__pid_start(pid)


def _pid_starts(pids) -> dict:
    """Compatibility facade for ``worktree_verify.impl__pid_starts``."""
    return _worktree_verify.impl__pid_starts(pids)


def _verify_marker_root(main: Path) -> Path | None:
    """Compatibility facade for ``worktree_verify.impl__verify_marker_root``."""
    return _worktree_verify.impl__verify_marker_root(main)


def _verify_marker_path(marker_root: Path, d: Path) -> Path:
    """Compatibility facade for ``worktree_verify.impl__verify_marker_path``."""
    return _worktree_verify.impl__verify_marker_path(marker_root, d)


def _write_verify_marker(
    tmp: Path, branch: str, cmd: str, marker_root: Path | None = None
) -> Path | None:
    """Compatibility facade for ``worktree_verify.impl__write_verify_marker``."""
    return _worktree_verify.impl__write_verify_marker(tmp, branch, cmd, marker_root)


def _read_verify_marker(d: Path, marker_root: Path | None = None):
    """Compatibility facade for ``worktree_verify.impl__read_verify_marker``."""
    return _worktree_verify.impl__read_verify_marker(d, marker_root)


def _remove_verify_marker(d: Path, marker_root: Path | None = None) -> None:
    """Compatibility facade for ``worktree_verify.impl__remove_verify_marker``."""
    return _worktree_verify.impl__remove_verify_marker(d, marker_root)


def _verify_dir_is_orphan(
    d: Path,
    now: float,
    grace: int,
    ttl: int,
    pid_starts: dict | None = None,
    marker_root: Path | None = None,
) -> bool:
    """Compatibility facade for ``worktree_verify.impl__verify_dir_is_orphan``."""
    return _worktree_verify.impl__verify_dir_is_orphan(d, now, grace, ttl, pid_starts, marker_root)


def _verify_dir_candidates(parent: Path) -> list:
    """Compatibility facade for ``worktree_verify.impl__verify_dir_candidates``."""
    return _worktree_verify.impl__verify_dir_candidates(parent)


def _live_marker_pids(dirs, marker_root: Path | None = None) -> set:
    """Compatibility facade for ``worktree_verify.impl__live_marker_pids``."""
    return _worktree_verify.impl__live_marker_pids(dirs, marker_root)


def sweep_verify_dirs(entry, grace=_VERIFY_GRACE_SECONDS, ttl=_VERIFY_TTL_SECONDS) -> int:
    """Compatibility facade for ``worktree_verify.impl_sweep_verify_dirs``."""
    return _worktree_verify.impl_sweep_verify_dirs(entry, grace, ttl)


def _branch_sha(entry, branch) -> str:
    """Compatibility facade for ``worktree_verify.impl__branch_sha``."""
    return _worktree_verify.impl__branch_sha(entry, branch)


def _create_verify_dir(entry, leaf_base: str) -> Path | None:
    """Compatibility facade for ``worktree_verify.impl__create_verify_dir``."""
    return _worktree_verify.impl__create_verify_dir(entry, leaf_base)


# Color-forcing env stripped from a validation child's environment so a clean-checkout run never
# inherits the operator's terminal color settings. Kept deliberately separate from
# `otel.telemetry_neutral_env` (that scrub is telemetry-specific) — this is a sibling,
# color-hermeticity concern, composed on top of it at the one call site below. FORCE_COLOR /
# CLICOLOR_FORCE are the env vars several color libraries (incl. Rich, which Typer's `--help`
# renders through) honor to force ANSI output even when stdout isn't a TTY; left unscrubbed, an
# operator shell exporting either one leaks ANSI escapes into the validation child's output,
# which can break a plain-substring assert (e.g. `--verbose` in `--help` output) with a false RED
# that has nothing to do with the change under validation.
_COLOR_FORCE_ENV_KEYS = ("FORCE_COLOR", "CLICOLOR_FORCE")


def _color_neutral_env(base: dict[str, str]) -> dict[str, str]:
    """Compatibility facade for ``worktree_verify.impl__color_neutral_env``."""
    return _worktree_verify.impl__color_neutral_env(base)


# Rendered once, centrally, when the validation command fails in a verify checkout — every
# caller (submit / merge / postland / batch / review) inherits it without duplicating the text.
_BARE_CHECKOUT_HINT = (
    "  ↳ the command ran in a bare clean checkout: only worktree init rules flagged "
    "`verify: true` were applied. If this failure doesn't reproduce in your dev worktree, "
    "the checkout likely isn't provisioned — flag the dependency-sync rules (e.g. 'uv sync') "
    "with verify: true under worktrees.init / worktree_init, or make the repo self-provisioning "
    "(uv [dependency-groups] + tool.uv.default-groups make a bare 'uv run' self-sufficient; "
    "extras are NEVER synced by default). See docs/WORKTREES.md (verify-environment contract)."
)


def _reuse_verdict_hit(entry, sha: str, cmd: str, cfg=None, **kwargs) -> bool:
    """Compatibility facade for ``worktree_verify.impl__reuse_verdict_hit``."""
    return _worktree_verify.impl__reuse_verdict_hit(entry, sha, cmd, cfg, **kwargs)


def _prepare_verify_worktree(main: Path, entry, branch: str, cmd: str):
    """Compatibility facade for ``worktree_verify.impl__prepare_verify_worktree``."""
    return _worktree_verify.impl__prepare_verify_worktree(main, entry, branch, cmd)


def clean_checkout(
    entry,
    branch,
    cmd,
    cfg=None,
    reuse=False,
    *,
    bead=None,
    phase="validation",
    observed_active_run_id=None,
    permit=None,
    shared=None,
    target_ref=None,
) -> int:
    """Compatibility facade for ``worktree_verify.impl_clean_checkout``."""
    return _worktree_verify.impl_clean_checkout(
        entry,
        branch,
        cmd,
        cfg,
        reuse,
        bead=bead,
        phase=phase,
        observed_active_run_id=observed_active_run_id,
        permit=permit,
        **({"shared": shared} if shared else {}),
        **({"target_ref": target_ref} if target_ref else {}),
    )


#: External hives are pull-only (bh-uxam.1): `upstream` is a read rail, never a write target.
#: The single choke point for a branch push — checked here, not per-caller, so no future push
#: path can silently start writing to a repo we forked from.
UPSTREAM_REMOTE = "upstream"


def push_branch(entry, branch, remote="origin") -> int:
    """Compatibility facade for ``worktree_git.impl_push_branch``."""
    return _worktree_git.impl_push_branch(entry, branch, remote)


def is_clean(target: Path) -> bool:
    """Compatibility facade for ``worktree_git.impl_is_clean``."""
    return _worktree_git.impl_is_clean(target)


def dirty_paths(target: Path) -> list[str]:
    """Compatibility facade for ``worktree_git.impl_dirty_paths``."""
    return _worktree_git.impl_dirty_paths(target)


def current_branch(target: Path) -> str:
    """Compatibility facade for ``worktree_git.impl_current_branch``."""
    return _worktree_git.impl_current_branch(target)


def head_sha(target: Path) -> str:
    """Compatibility facade for ``worktree_git.impl_head_sha``."""
    return _worktree_git.impl_head_sha(target)


def head_full_sha(target: Path) -> str:
    """Compatibility facade for ``worktree_git.impl_head_full_sha``."""
    return _worktree_git.impl_head_full_sha(target)


# ---- show / refine git helpers (all git; no bd — keeps work.py's bd seam intact) ----
#
# `commit_rows` packs each commit into one log line with a record separator (RS) leading the
# format and a unit separator (FS) between fields, so the subject (last field, may contain
# spaces) never needs quoting; --name-only files trail each record until the next RS.
_ROW_RS = "\x1e"
_ROW_FS = "\x1f"
_ROW_FMT = _ROW_RS + _ROW_FS.join(["%H", "%h", "%P", "%an", "%ae", "%ad", "%G?", "%GS", "%s"])


def base_of(entry, branch, integration) -> str:
    """Compatibility facade for ``worktree_git.impl_base_of``."""
    return _worktree_git.impl_base_of(entry, branch, integration)


def commit_rows(entry, base, branch) -> list[dict]:
    """Compatibility facade for ``worktree_git.impl_commit_rows``."""
    return _worktree_git.impl_commit_rows(entry, base, branch)


def backup_branch(entry, branch, ts: str, label: str = "refine") -> str:
    """Compatibility facade for ``worktree_git.impl_backup_branch``."""
    return _worktree_git.impl_backup_branch(entry, branch, ts, label)


def parse_safety_ref(name: str, sha: str = ""):
    """Compatibility facade for ``worktree_git.impl_parse_safety_ref``."""
    return _worktree_git.impl_parse_safety_ref(name, sha)


def safety_refs(entry, branch: str = "", labels: tuple[str, ...] = ("refine", "premerge")):
    """Compatibility facade for ``worktree_git.impl_safety_refs``."""
    return _worktree_git.impl_safety_refs(entry, branch, labels)


def delete_safety_refs(
    entry,
    branch: str,
    *,
    labels: tuple[str, ...] = ("refine", "premerge"),
    keep: tuple[str, ...] = (),
):
    """Compatibility facade for ``worktree_git.impl_delete_safety_refs``."""
    return _worktree_git.impl_delete_safety_refs(entry, branch, labels=labels, keep=keep)


def _rebase_env(**extra) -> dict:
    """Compatibility facade for ``worktree_git.impl__rebase_env``."""
    return _worktree_git.impl__rebase_env(**extra)


def rebase_squash(target_wt, base, todo_lines) -> tuple[int, str]:
    """Compatibility facade for ``worktree_git.impl_rebase_squash``."""
    return _worktree_git.impl_rebase_squash(target_wt, base, todo_lines)


def rebase_autosquash(target_wt, base) -> tuple[int, str]:
    """Compatibility facade for ``worktree_git.impl_rebase_autosquash``."""
    return _worktree_git.impl_rebase_autosquash(target_wt, base)


def rebase_onto(target_wt, base) -> tuple[int, str]:
    """Compatibility facade for ``worktree_git.impl_rebase_onto``."""
    return _worktree_git.impl_rebase_onto(target_wt, base)


def rebase_abort(target_wt) -> None:
    """Compatibility facade for ``worktree_git.impl_rebase_abort``."""
    return _worktree_git.impl_rebase_abort(target_wt)


def reset_hard(target_wt, ref, *, submodules=False) -> int:
    """Compatibility facade for ``worktree_git.impl_reset_hard``."""
    return _worktree_git.impl_reset_hard(target_wt, ref, submodules=submodules)


def safe_to_rewrite(clone, branch) -> bool:
    """Compatibility facade for ``worktree_git.impl_safe_to_rewrite``."""
    return _worktree_git.impl_safe_to_rewrite(clone, branch)


def same_tree(entry, a, b) -> bool:
    """Compatibility facade for ``worktree_git.impl_same_tree``."""
    return _worktree_git.impl_same_tree(entry, a, b)


def is_merged(entry, branch: str, base: str) -> bool:
    """Compatibility facade for ``worktree_git.impl_is_merged``."""
    return _worktree_git.impl_is_merged(entry, branch, base)


def on_first_parent_chain(entry, branch: str, base: str) -> bool:
    """Compatibility facade for ``worktree_git.impl_on_first_parent_chain``."""
    return _worktree_git.impl_on_first_parent_chain(entry, branch, base)


def landed_via_merge(entry, branch: str, base: str) -> bool:
    """Compatibility facade for ``worktree_git.impl_landed_via_merge``."""
    return _worktree_git.impl_landed_via_merge(entry, branch, base)


def _all_cherry_landed(entry, branch: str, parent: str) -> bool:
    """Compatibility facade for ``worktree_git.impl__all_cherry_landed``."""
    return _worktree_git.impl__all_cherry_landed(entry, branch, parent)


def _record_landed_tip(bead: str, main: Path, branch: str) -> str:
    """Compatibility facade for ``worktree_git.impl__record_landed_tip``."""
    return _worktree_git.impl__record_landed_tip(bead, main, branch)


def unlanded_reason(entry, branch: str, parent: str, close_reason: str = "") -> str:
    """Compatibility facade for ``worktree_git.impl_unlanded_reason``."""
    return _worktree_git.impl_unlanded_reason(entry, branch, parent, close_reason)


def bead_and_parent(entry, path: str, integration: str, branch: str = "") -> tuple[str | None, str]:
    """Compatibility facade for ``worktree_git.impl_bead_and_parent``."""
    return _worktree_git.impl_bead_and_parent(entry, path, integration, branch)


def diff_range(entry, base, branch) -> int:
    """Compatibility facade for ``worktree_git.impl_diff_range``."""
    return _worktree_git.impl_diff_range(entry, base, branch)


def log_range(entry, base, branch) -> str:
    """Compatibility facade for ``worktree_git.impl_log_range``."""
    return _worktree_git.impl_log_range(entry, base, branch)


def _managed_for_entry(e, root: str) -> list:
    """Compatibility facade for ``worktree_inventory.impl__managed_for_entry``."""
    return _worktree_inventory.impl__managed_for_entry(e, root)


def managed(cfg):
    """Compatibility facade for ``worktree_inventory.impl_managed``."""
    return _worktree_inventory.impl_managed(cfg)


def _emit(out, entry, root, path, brref):
    """Compatibility facade for ``worktree_inventory.impl__emit``."""
    return _worktree_inventory.impl__emit(out, entry, root, path, brref)


def _worktree_branch(path) -> str:
    """Compatibility facade for ``worktree_inventory.impl__worktree_branch``."""
    return _worktree_inventory.impl__worktree_branch(path)


def unregistered_worktrees(cfg):
    """Compatibility facade for ``worktree_inventory.impl_unregistered_worktrees``."""
    return _worktree_inventory.impl_unregistered_worktrees(cfg)


def inventory_payload(*args, **kwargs):
    """Compatibility facade for ``worktree_inventory.impl_inventory_payload``."""
    return _worktree_inventory.impl_inventory_payload(*args, **kwargs)


def inventory_snapshot_payload(*args, **kwargs):
    """Compatibility facade for ``worktree_inventory.impl_inventory_snapshot_payload``."""
    return _worktree_inventory.impl_inventory_snapshot_payload(*args, **kwargs)


def list_cmd(*, as_json=False, hive="", states=(), limit=50, cursor=None):
    """Compatibility facade for ``worktree_inventory.impl_list_cmd``."""
    return _worktree_inventory.impl_list_cmd(
        as_json=as_json, hive=hive, states=states, limit=limit, cursor=cursor
    )


def path_of(hive, ref):
    cfg = config.load()
    entry = _resolve_entry(cfg, hive)
    target = wt_dir(entry, _leaf(ref))
    if not target.exists():
        typer.echo(f"✗ no managed worktree: {target}", err=True)
        raise typer.Exit(1)
    typer.echo(str(target))


def rebind(hive: str = "", ref: str = "", session: str = "", as_json: bool = False) -> None:
    """Repair presentation-binding gaps (bh-cb4jo.2): the explicit form of what launch does.

    With ``ref`` the one named worktree is (re-)bound even if it never had a binding. Without
    it, every managed worktree in scope (``--hive``, the cwd's hive, or all hives) that carries
    a recorded binding is re-bound through ``herdr worktree open --path`` (idempotent), and
    Beadhive-labelled orphaned ``"(deleted)"`` workspaces are closed with ``workspace close`` —
    never a forced native remove (E31). Exit 1 when any step could not be completed."""
    cfg = config.load()
    if ref:
        entry = _resolve_entry(cfg, hive)
        target = wt_dir(entry, _leaf(ref))
        if not target.exists():
            typer.echo(f"✗ no managed worktree: {target}", err=True)
            raise typer.Exit(1)
        targets = [
            _binding_reconcile.RebindTarget(
                target, registry.hive_dir(entry), registry.hive_key(entry)
            )
        ]
    else:
        entries = {str(e["prefix"]): e for e in cfg.get("managed_repos", []) or []}
        want = str(_resolve_entry(cfg, hive)["prefix"]) if hive else None
        targets = [
            _binding_reconcile.RebindTarget(
                Path(path), registry.hive_dir(entries[prefix]), registry.hive_key(entries[prefix])
            )
            for prefix, path, _branch in managed(cfg)
            if prefix in entries and (want is None or prefix == want)
        ]
    report = _binding_reconcile.rebind(targets, session=session, explicit=bool(ref))
    if as_json:
        typer.echo(json.dumps(report.as_dict(), indent=2))
    else:
        for row in report.rebound:
            was = (
                f" (was {row['previous']})" if row["previous"] not in ("", row["workspace"]) else ""
            )
            state = "already bound" if row["already_open"] == "true" else "bound"
            typer.echo(f"✓ {state} {row['path']} → herdr {row['session']}/{row['workspace']}{was}")
        for row in report.closed:
            typer.echo(
                f"✓ closed orphaned workspace {row['session']}/{row['workspace']} ({row['label']})"
            )
        for row in report.failed:
            where = row.get("path") or f"session {row['session']}"
            typer.echo(f"✗ {where}: {row['error']}", err=True)
        if not (report.rebound or report.closed or report.failed):
            typer.echo("no presentation bindings to repair")
    if not report.ok:
        raise typer.Exit(1)


def init_existing(path):
    cfg = config.load()
    p = Path(path)
    if not p.exists():
        typer.echo(f"✗ no such path: {p}", err=True)
        raise typer.Exit(1)
    entry = _entry_for_path(cfg, p)
    if run_init(cfg, entry, p):
        record_init_rules(cfg, entry, p)
    typer.echo(f"✓ re-ran init for {p}")


def _rmdir_empty_parents(leaf_path, cfg):
    """Compatibility facade for ``worktree_cleanup.impl__rmdir_empty_parents``."""
    return _worktree_cleanup.impl__rmdir_empty_parents(leaf_path, cfg)


def _refuse_unknown_removal(cfg, entry, target: Path, *, force: bool) -> None:
    """Compatibility facade for ``worktree_cleanup.impl__refuse_unknown_removal``."""
    return _worktree_cleanup.impl__refuse_unknown_removal(cfg, entry, target, force=force)


def remove(hive, ref, force=False, as_json=False, *, discard=False, judged=False):
    """Compatibility facade for ``worktree_cleanup.impl_remove``."""
    return _worktree_cleanup.impl_remove(hive, ref, force, as_json, discard=discard, judged=judged)


def removal_blocker(path) -> str:
    """Compatibility facade for ``worktree_cleanup.impl_removal_blocker``."""
    return _worktree_cleanup.impl_removal_blocker(path)


def has_record(entry, path) -> bool:
    """Compatibility facade for ``worktree_cleanup.has_record``."""
    return _worktree_cleanup.has_record(entry, path)


def removal_loss(cfg, entry, path, *, uncommitted: bool = False, purge: bool = False):
    """Compatibility facade for ``worktree_cleanup.impl_removal_loss``."""
    return _worktree_cleanup.impl_removal_loss(
        cfg, entry, path, uncommitted=uncommitted, purge=purge
    )


_LANDED_REASONS = ("merged", "molecule landed")  # the close_reasons that say a bead landed
_ABANDONED_REASONS = frozenset({"pivot", "superseded", "obsolete"})


def mark_landed(hive: str, ref: str, as_: str = "") -> None:
    """Operator escape hatch (bh-v0wu): assert an OUT-OF-BAND landing by stamping the
    authoritative close_reason (`merged`) on the bead, so `prune`'s landed detection reclassifies
    the seat LANDED when no git/gh signal exists to find (hand-squashed from a laptop, landed on
    another machine, a deleted PR, a non-GitHub remote …) and the seat unsticks.

    The assertion covers ONE commit, the branch's present tip: it is recorded on the bead
    (``git.landed_tip``), where ``prune`` looks for it, so a commit made afterwards still keeps
    the worktree. Done for an already-landed bead too, and safe to repeat.

    ``ref`` is a bead id or its ``wt/bead/<type>/<id>`` branch. An open bead is closed with
    reason ``merged``; one already closed with a landed reason stays closed; one closed for
    another reason is reopened + reclosed so the close_reason becomes authoritative (bd has no
    close-reason edit). This ASSERTS a landing — prefer `work land` when a PR exists to check.

    The close is attributed to the acting identity (``as_`` > config profile > ``$BH_DEV`` > git).
    Landing is a dispatcher/merger/operator step, so bd's assignee-vs-actor guard is bypassed
    for any such actor; a developer seat (`dev/<name>`) may only close a bead assigned to it."""
    cfg = config.load()
    bead = (_bead_id_from_branch(ref) or "") if ref.startswith(WT_PREFIX) else ref
    if not bead:
        typer.echo(f"✗ cannot parse a bead id from {ref}", err=True)
        raise typer.Exit(1)
    entry, main, _target, branch = locate(cfg, hive, bead)
    data = bd.show(bead, main)
    if data is None:
        typer.echo(f"✗ no such bead: {bead}", err=True)
        raise typer.Exit(1)
    actor = resolve_actor(as_, config.work_identity(cfg, entry)["name"] or "")
    assignee = str(data.get("assignee") or "").strip()
    if actor.startswith("dev/") and assignee and assignee != actor:
        typer.echo(
            f"✗ {bead} is assigned to {assignee!r}; a developer seat may not mark another seat's "
            f"bead landed — re-run as a dispatcher/merger seat or the operator "
            f"(`BH_DEV=disp/<name> {config.BINARY_ALIAS} worktree mark-landed {bead}`)",
            err=True,
        )
        raise typer.Exit(1)
    tip = _record_landed_tip(bead, main, branch)
    vouched = f"vouches for commit {tip}" if tip else f"no branch {branch} here: no commit recorded"
    if str(data.get("status")) == "closed":
        reason = str(data.get("close_reason") or "")
        if reason in _LANDED_REASONS:
            typer.echo(f"• {bead} already closed with close_reason '{reason}' — {vouched}")
            return
        if bd.routes(main).issue_reopen(bead).returncode != 0:
            typer.echo(f"✗ cannot reopen {bead} to restamp its close_reason", err=True)
            raise typer.Exit(1)
    routes = bd.routes(main)
    res = routes.issue_close(bead, reason="merged", actor=actor)
    if res.returncode != 0 and assignee and assignee != actor:
        # bd's assignee-vs-actor guard: landing is not the assignee's act, so keep the acting
        # identity on the close and bypass the guard (the seat rule above is the real check).
        res = routes.issue_close(bead, reason="merged", actor=actor, force=True)
    if res.returncode != 0:
        typer.echo(f"✗ failed to close {bead} with close_reason 'merged'", err=True)
        raise typer.Exit(1)
    reap = f"; `{config.BINARY_ALIAS} worktree prune` can now reap {branch}" if tip else ""
    typer.echo(f"✓ marked {bead} landed as {actor} (close_reason: merged) — {vouched}{reap}")


def _has_disposition_edge(data: dict, target: str, relation_type: str) -> bool:
    return any(
        isinstance(dep, dict)
        and str(dep.get("type") or dep.get("dependency_type") or "") == relation_type
        and str(dep.get("depends_on_id") or dep.get("id") or "") == target
        for dep in (data.get("dependencies") or [])
    )


def _has_any_edge(data: dict, target: str) -> bool:
    return any(
        isinstance(dep, dict) and str(dep.get("depends_on_id") or dep.get("id") or "") == target
        for dep in (data.get("dependencies") or [])
    )


def _restore_closed_reason(bead: str, close_reason: str, main: Path) -> bool:
    return bd.routes(main).issue_close(bead, reason=close_reason).returncode == 0


def mark_abandoned(
    hive: str,
    ref: str,
    reason: str,
    *,
    retained_for: str = "",
    superseded_by: str = "",
) -> None:
    """Record an authoritative non-landing disposition and its queryable relation.

    Mutation is ordered relation-first, close_reason-second.  A newly-created relation is
    compensated if reopen/reclose fails; a previously closed bead is reclosed with its original
    reason as part of that compensation.  Pre-existing relations are never removed.
    """
    if reason not in _ABANDONED_REASONS:
        typer.echo(
            f"✗ unsupported reason '{reason}' (choose pivot, superseded, or obsolete)",
            err=True,
        )
        raise typer.Exit(2)
    if retained_for and superseded_by:
        typer.echo("✗ --retained-for and --superseded-by are mutually exclusive", err=True)
        raise typer.Exit(2)
    if superseded_by and reason != "superseded":
        typer.echo("✗ --superseded-by requires --reason superseded", err=True)
        raise typer.Exit(2)

    cfg = config.load()
    bead = (_bead_id_from_branch(ref) or "") if ref.startswith(WT_PREFIX) else ref
    if not bead:
        typer.echo(f"✗ cannot parse a bead id from {ref}", err=True)
        raise typer.Exit(1)
    entry, main, _target, branch = locate(cfg, hive, bead)
    data = bd.show(bead, main)
    if data is None:
        typer.echo(f"✗ no such bead: {bead}", err=True)
        raise typer.Exit(1)

    if retained_for:
        state, citing = "retained", retained_for
        edge_source, edge_target, edge_type = bead, citing, "relates-to"
    elif superseded_by:
        state, citing = "superseded", superseded_by
        edge_source, edge_target, edge_type = citing, bead, "supersedes"
    else:
        state, citing = "stale", ""
        edge_source = edge_target = edge_type = ""

    if citing:
        if citing == bead:
            typer.echo("✗ a terminal disposition cannot cite its own bead", err=True)
            raise typer.Exit(2)
        citing_data = bd.show(citing, main)
        if citing_data is None:
            typer.echo(f"✗ no such citing bead: {citing}", err=True)
            raise typer.Exit(1)
    else:
        citing_data = {}

    close_reason = wt_status.format_disposition(state, reason, citing)
    edge_data = data if edge_source == bead else citing_data
    edge_existed = bool(edge_type) and _has_disposition_edge(edge_data, edge_target, edge_type)
    if edge_type and not edge_existed and _has_any_edge(edge_data, edge_target):
        typer.echo(
            f"✗ {edge_source} already has a different relation to {edge_target}; "
            "refusing an ambiguous disposition edge",
            err=True,
        )
        raise typer.Exit(1)
    already_stamped = (
        str(data.get("status") or "") == "closed"
        and str(data.get("close_reason") or "") == close_reason
    )
    if already_stamped and (not edge_type or edge_existed):
        typer.echo(f"• {bead} already records {state} ({reason}) — nothing to do")
        return

    edge_added = False
    if edge_type and not edge_existed:
        added = bd.routes(main).dependency_add(edge_source, edge_target, edge_type)
        if added.returncode != 0:
            typer.echo(f"✗ failed to record {edge_type} relation for {bead}", err=True)
            raise typer.Exit(1)
        edge_added = True

    was_closed = str(data.get("status") or "") == "closed"
    old_reason = str(data.get("close_reason") or "")
    if not already_stamped:
        if was_closed and bd.routes(main).issue_reopen(bead).returncode != 0:
            compensated = True
            if edge_added:
                compensated = (
                    bd.routes(main).dependency_remove(edge_source, edge_target).returncode == 0
                )
            detail = "" if compensated else "; relation compensation also failed"
            typer.echo(f"✗ cannot reopen {bead} to restamp its close_reason{detail}", err=True)
            raise typer.Exit(1)
        if bd.routes(main).issue_close(bead, reason=close_reason).returncode != 0:
            edge_restored = True
            if edge_added:
                edge_restored = (
                    bd.routes(main).dependency_remove(edge_source, edge_target).returncode == 0
                )
            restored = not was_closed or _restore_closed_reason(bead, old_reason, main)
            failures = []
            if not edge_restored:
                failures.append("relation compensation failed")
            if not restored:
                failures.append("original close_reason restoration failed")
            detail = f"; {'; '.join(failures)}" if failures else ""
            typer.echo(f"✗ failed to record terminal disposition for {bead}{detail}", err=True)
            raise typer.Exit(1)

    relation = f", citing {citing}" if citing else ""
    typer.echo(
        f"✓ marked {bead} {state} (reason: {reason}{relation}) — "
        f"`{config.BINARY_ALIAS} worktree status` now explains {branch}"
    )


def _prune_load_entries(cfg) -> tuple:
    """Compatibility facade for ``worktree_cleanup.impl__prune_load_entries``."""
    return _worktree_cleanup.impl__prune_load_entries(cfg)


def _prune_sweep_orphans(entries_by_prefix: dict, want: str | None) -> int:
    """Compatibility facade for ``worktree_cleanup.impl__prune_sweep_orphans``."""
    return _worktree_cleanup.impl__prune_sweep_orphans(entries_by_prefix, want)


def _classify_entries(
    cfg, entries: list, rows_by_prefix: dict[str, list], on_complete=None
) -> dict[str, list]:
    """Compatibility facade for ``worktree_inventory.impl__classify_entries``."""
    return _worktree_inventory.impl__classify_entries(cfg, entries, rows_by_prefix, on_complete)


def _prune_classify(cfg, entries_by_prefix: dict, rows: list) -> tuple:
    """Compatibility facade for ``worktree_cleanup.impl__prune_classify``."""
    return _worktree_cleanup.impl__prune_classify(cfg, entries_by_prefix, rows)


def _prune_withhold_untrustworthy(safe_set: list, skipped: list) -> tuple[list, list, set[str]]:
    """Compatibility facade for ``worktree_cleanup.impl__prune_withhold_untrustworthy``."""
    return _worktree_cleanup.impl__prune_withhold_untrustworthy(safe_set, skipped)


def _prune_report_skipped(skipped: list) -> None:
    """Compatibility facade for ``worktree_cleanup.impl__prune_report_skipped``."""
    return _worktree_cleanup.impl__prune_report_skipped(skipped)


def _prune_remove_one(cfg, entries_by_prefix: dict, main: Path, st) -> bool:
    """Compatibility facade for ``worktree_cleanup.impl__prune_remove_one``."""
    return _worktree_cleanup.impl__prune_remove_one(cfg, entries_by_prefix, main, st)


def _prune_remove_all(cfg, mains: dict, keys: dict, entries_by_prefix: dict, safe_set: list) -> int:
    """Compatibility facade for ``worktree_cleanup.impl__prune_remove_all``."""
    return _worktree_cleanup.impl__prune_remove_all(cfg, mains, keys, entries_by_prefix, safe_set)


def prune(hive=""):
    """Compatibility facade for ``worktree_cleanup.impl_prune``."""
    return _worktree_cleanup.impl_prune(hive)


def reclaim_merged(hive, ref) -> bool:
    """Compatibility facade for ``worktree_cleanup.impl_reclaim_merged``."""
    return _worktree_cleanup.impl_reclaim_merged(hive, ref)


def live_worktree_dirs(root):
    """Compatibility facade for ``worktree_cleanup.impl_live_worktree_dirs``."""
    return _worktree_cleanup.impl_live_worktree_dirs(root)


def enforce_live_cap(cfg) -> None:
    """Compatibility facade for ``worktree_cleanup.impl_enforce_live_cap``."""
    return _worktree_cleanup.impl_enforce_live_cap(cfg)


# ---- worktree status helpers -----------------------------------------------


def _wt_dirty(path: str) -> bool:
    """Compatibility facade for ``worktree_inventory.impl__wt_dirty``."""
    return _worktree_inventory.impl__wt_dirty(path)


#: Per-COMMAND memo for :func:`_store_readable`, keyed on ``str(main)``. ``None`` outside a
#: :func:`store_probe_cache` block, which means "probe every time" — the default.
_STORE_PROBE_CACHE: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "bh_store_probe_cache", default=None
)


def store_probe_cache():
    """Compatibility facade for ``worktree_inventory.impl_store_probe_cache``."""
    return _worktree_inventory.impl_store_probe_cache()


def _store_readable(main: Path) -> str:
    """Compatibility facade for ``worktree_inventory.impl__store_readable``."""
    return _worktree_inventory.impl__store_readable(main)


def _probe_store(main: Path) -> str:
    """Compatibility facade for ``worktree_inventory.impl__probe_store``."""
    return _worktree_inventory.impl__probe_store(main)


def _bead_statuses_for_entry(
    entry, rows: list[tuple[str, str, str]]
) -> tuple[dict[str, str], dict[str, str], dict[str, str], str]:
    """Compatibility facade for ``worktree_inventory.impl__bead_statuses_for_entry``."""
    return _worktree_inventory.impl__bead_statuses_for_entry(entry, rows)


def _bead_disposition_relations_for_entry(
    entry, bead_close_reasons: dict[str, str]
) -> dict[str, frozenset[tuple[str, str]]]:
    """Compatibility facade for disposition-relation inventory readback."""
    return _worktree_inventory.impl__bead_disposition_relations_for_entry(entry, bead_close_reasons)


def _classify_entry(entry, rows: list[tuple[str, str, str]], cfg) -> list:
    """Compatibility facade for ``worktree_inventory.impl__classify_entry``."""
    return _worktree_inventory.impl__classify_entry(entry, rows, cfg)


_BOX_PIPE = "│  "
_BOX_BRANCH = "├─ "
_BOX_LAST = "└─ "
_BOX_SPACE = "   "


def _status_tags(st) -> str:
    """Compatibility facade for ``worktree_inventory.impl__status_tags``."""
    return _worktree_inventory.impl__status_tags(st)


def _render_status(statuses: list, header: str = "") -> None:
    """Compatibility facade for ``worktree_inventory.impl__render_status``."""
    return _worktree_inventory.impl__render_status(statuses, header)


def _warn_untrustworthy(statuses: list) -> None:
    """Compatibility facade for ``worktree_inventory.impl__warn_untrustworthy``."""
    return _worktree_inventory.impl__warn_untrustworthy(statuses)


def _status_scope(cfg, hive: str, all_rows: list) -> tuple:
    """Compatibility facade for ``worktree_inventory.impl__status_scope``."""
    return _worktree_inventory.impl__status_scope(cfg, hive, all_rows)


def _status_classifications(hive: str = "", on_complete=None) -> tuple:
    """Compatibility facade for ``worktree_inventory.impl__status_classifications``."""
    return _worktree_inventory.impl__status_classifications(hive, on_complete)


def _ordered_statuses(entries: list, statuses_by_prefix: dict[str, list]) -> list:
    """Compatibility facade for ``worktree_inventory.impl__ordered_statuses``."""
    return _worktree_inventory.impl__ordered_statuses(entries, statuses_by_prefix)


def status_rows(hive: str = "") -> list:
    """Compatibility facade for ``worktree_inventory.impl_status_rows``."""
    return _worktree_inventory.impl_status_rows(hive)


def _warn_unregistered(unreg) -> None:
    """Compatibility facade for ``worktree_inventory.impl__warn_unregistered``."""
    return _worktree_inventory.impl__warn_unregistered(unreg)


def _render_status_multi(by_hive: dict) -> None:
    """Compatibility facade for ``worktree_inventory.impl__render_status_multi``."""
    return _worktree_inventory.impl__render_status_multi(by_hive)


def status_cmd(hive: str = "", as_json: bool = False) -> None:
    """Compatibility facade for ``worktree_inventory.impl_status_cmd``."""
    return _worktree_inventory.impl_status_cmd(hive, as_json)


def load_presenters() -> None:
    """Load what releasing a presentation binding needs, before a command's first write."""
    _binding_reconcile.load_presenters()


# Implementation modules load after the facade is defined, avoiding circular imports while
# keeping every historical worktree.* symbol and monkeypatch seam intact.
_worktree_git = importlib.import_module(".worktree_git", __package__)
MERGE_REPLAY = _worktree_git.MERGE_REPLAY
_worktree_verify = importlib.import_module(".worktree_verify", __package__)
_worktree_inventory = importlib.import_module(".worktree_inventory", __package__)
_worktree_cleanup = importlib.import_module(".worktree_cleanup", __package__)
_binding_reconcile = importlib.import_module(".worktree_binding_reconcile", __package__)
# The composed BeadStateLookup/ClaimRecords/MergeEvidence ports (bh-qdezo.9): the parent-link
# and container-closed reads go through `worktree_state_adapters.BEAD_STATE_LOOKUP` like every
# other worktree bead-state read, so one consumer-boundary substitution reaches all of them.
worktree_state_adapters = importlib.import_module(".worktree_state_adapters", __package__)
