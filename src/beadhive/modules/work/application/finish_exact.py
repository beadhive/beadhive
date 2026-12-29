"""The exact-tree finish: build M, validate T_M, land M itself (trust ADR Amendment S1B, 1b.3).

A top-level ``bh work finish`` normally validates the container C, then merges it onto the
integration branch with ``merge_no_ff`` and, when the branch moved under the container, re-runs
the ``postland`` stale arm on the landed tree.  With ``finish-exact`` in a global trust entry's
``shadow_at`` or ``accept_at`` (and only then) ``beadhive.work_merge`` calls this module.  Every
effect goes through the ``api`` it is handed (the ``beadhive.work`` facade: its ``worktree``,
``selective_validation``, ``config``, ``otel`` and ``typer`` collaborators); nothing here imports
a package-root module.

* :func:`prepare` decides whether this finish takes the path at all and builds M.  It is taken
  only when ALL hold: ``finish-exact`` is configured, the land is not shared, there is no
  validation override, the hive lands locally onto its integration branch (a top-level epic; a
  nested epic's finish into a container builds nothing), ``work.validation`` is ``relaxed``,
  selective validation is on under the key model, the emergency validation bypass is off, and
  no ``finish-exact`` request for the epic is still in the route ledger.  Anything else is
  ``None`` and the finish is today's, byte for byte.  M is built in a scratch worktree detached
  at P with the land's own merge command (``worktree_merge.scratch_merge_no_ff``); a temp ref
  (``refs/bh/finish-exact/<epic>``) keeps M reachable until its run ends.
* **Accept** (``finish-exact`` in an ``accept``-mode entry's ``accept_at``): :func:`validate`
  runs the ``molecule`` gate on M with the candidate (routed keys are dispatched as M, the rest
  run locally from a checkout of M, and the gate waits); then, under the merge slot,
  :func:`land` checks P and C are unmoved, re-verifies every green key at use with the config
  re-read, makes sure the clone ``clone_for_branch`` returns has the integration branch checked
  out, and lands M by compare-and-swap: ``git update-ref refs/heads/<base> M P``, then
  ``git update-index -q --refresh`` and ``git read-tree -m -u P M``.  Never ``--ff-only``, and
  the working tree of no other branch is ever touched.  The ``postland`` stale arm is skipped
  on this path only: the landed tree is T_M, the tree the gate validated.
* **Shadow** (``shadow_at``, or ``accept_at`` under ``mode: shadow``): :func:`dispatch_shadow`
  sends M as a ``shadow`` request and returns without waiting; the local finish is today's,
  and :func:`record_reproduction` records whether the tree today's land wrote equals T_M (S5).

Every failure -- a moved P or C, a red or unknown key on T_M, a re-verification that fails, a
refused checkout or compare-and-swap -- falls back to today's local finish under the slot
(open decision 4): it validates C, lands with ``merge_no_ff`` and runs the ``postland`` stale
arm.  The one failure that cannot fall back is a tree update refused AFTER the swap: the
integration branch is already at M, so it is reported loudly and the finish stops with the land
standing (never a silent half-land).
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ..contracts.trust_seam import FinishCandidate

__all__ = [
    "FINISH_EXACT",
    "TEMP_REF_PREFIX",
    "Built",
    "Conflict",
    "configured_variant",
    "drop_ref",
    "land",
    "prepare",
    "record_reproduction",
    "dispatch_shadow",
    "validate",
]

FINISH_EXACT = "finish-exact"
#: Where M is kept reachable until its run ends: ``refs/bh/finish-exact/<epic>``.
TEMP_REF_PREFIX = "refs/bh/finish-exact/"
#: Where the shadow variant's S5 records go, under the hive's ``<git-private>/validation``.
REPRODUCTION_DIR = "finish-exact"

Variant = Literal["accept", "shadow"]


@dataclass(frozen=True)
class Built:
    """A built finish candidate: the variant, M/P/C and the epic, T_M and M's temp ref."""

    variant: Variant
    candidate: FinishCandidate
    tree: str
    ref: str
    outcomes: dict = field(default_factory=dict, compare=False)
    #: When M was built (ISO, UTC): the start of the candidate-to-verdict wall time the shadow
    #: report shows.  Not part of the candidate's identity.
    built_at: str = field(default="", compare=False)

    @property
    def merge(self) -> str:
        return self.candidate.merge

    @property
    def parent(self) -> str:
        return self.candidate.parent

    @property
    def container(self) -> str:
        return self.candidate.container


@dataclass(frozen=True)
class Conflict:
    """Building M conflicted: today's conflict path runs (abort, bounce, nothing landed)."""

    returncode: int
    output: str


def configured_variant(cfg) -> Variant | None:
    """``accept`` when a global trust entry in ``mode: accept`` lists ``finish-exact`` in
    ``accept_at``; ``shadow`` when one (``shadow`` or ``accept`` mode) lists it in ``shadow_at``,
    or a ``mode: shadow`` entry lists it in ``accept_at`` (which then behaves as ``shadow_at``);
    else ``None``.  Reads only the global ``work.validation_trust`` mapping: with ``finish-exact``
    configured nowhere nothing else is read and the finish is today's."""
    work = cfg.get("work") if isinstance(cfg, Mapping) else None
    section = work.get("validation_trust") if isinstance(work, Mapping) else None
    if not isinstance(section, Mapping):
        return None
    found: Variant | None = None
    for rule in section.values():
        if not isinstance(rule, Mapping):
            continue
        mode = rule.get("mode")
        accept_at = rule.get("accept_at") if isinstance(rule.get("accept_at"), list) else []
        shadow_at = rule.get("shadow_at") if isinstance(rule.get("shadow_at"), list) else []
        if mode == "accept" and FINISH_EXACT in accept_at:
            return "accept"
        if (mode in ("shadow", "accept") and FINISH_EXACT in shadow_at) or (
            mode == "shadow" and FINISH_EXACT in accept_at
        ):
            found = "shadow"
    return found


def _ineligible(api, cfg, entry, *, base, integration, shared, override, mode) -> str:
    """Why this finish builds no candidate (F5, condition 13, 1b.4), or ``""``."""
    if override is not None:
        return "a validation override is in force (the audited bypass)"
    if base != integration:
        return f"a nested epic's finish lands on {base}, not the integration branch"
    if api.config.work_landing(cfg, entry) != "local":
        return "the hive does not land locally"
    if shared:
        return "the land is a shared land"
    if mode != "relaxed":
        return f"work.validation is {mode!r}, not 'relaxed'"
    if api.config.validation_bypass_enabled(cfg, entry):
        return "the emergency validation bypass is on"
    if not api.selective_validation.configured(cfg, entry):
        return "selective validation is not configured"
    if api.config.gate_model(cfg, entry) != "keys":
        return "the gate model is not 'keys'"
    return ""


def _git(api, cwd, *args):
    """``git -C cwd args`` through the worktree seam (ambient ``GIT_*`` scrubbed)."""
    return api.worktree._run_git(["git", "-C", str(cwd), *args], check=False, capture=True)


def _note(api, line: str) -> None:
    api.typer.echo(f"· finish-exact: {line}", err=True)


def _sweep_refs(api, cfg, entry, main) -> None:
    """Drop every ``refs/bh/finish-exact/<epic>`` whose run has ended (no ``finish-exact``
    request for that epic left in the route ledger).  Best effort: a ref whose ledger cannot be
    read is kept."""
    listed = _git(api, main, "for-each-ref", "--format=%(refname) %(objectname)", TEMP_REF_PREFIX)
    if listed.returncode != 0:
        return
    for line in (listed.stdout or "").splitlines():
        ref, _, sha = line.partition(" ")
        epic = ref.removeprefix(TEMP_REF_PREFIX)
        if not epic or not sha:
            continue
        if api.selective_validation.finish_in_flight(entry, cfg, epic):
            continue
        _git(api, main, "update-ref", "-d", ref, sha)


def drop_ref(api, main, built: Built | None) -> None:
    """Delete M's temp ref once its run has ended (best effort, compare-and-delete)."""
    if built is None or not isinstance(built, Built):
        return
    _git(api, main, "update-ref", "-d", built.ref, built.merge)


def prepare(
    api,
    cfg,
    entry,
    main,
    *,
    epic: str,
    mol_branch: str,
    base: str,
    integration: str,
    shared: bool,
    override,
    mode: str,
    identity: Callable[[], Mapping],
) -> Built | Conflict | None:
    """Build this finish's candidate M (1b.3 step 2) when the exact-tree path applies (module
    docstring), else ``None`` (today's finish).  ``identity()`` gives the merge identity today's
    land uses (``name``, ``email``, ``signing_key``, ``sign``); it is read only on this path."""
    variant = configured_variant(cfg)
    if variant is None:
        return None
    why = _ineligible(
        api,
        cfg,
        entry,
        base=base,
        integration=integration,
        shared=shared,
        override=override,
        mode=mode,
    )
    if not why:
        why = api.selective_validation.finish_in_flight(entry, cfg, epic)
    if why:
        _note(api, f"no candidate ({why}); today's local finish")
        return None
    _sweep_refs(api, cfg, entry, main)
    parent = api.worktree._ref_sha(main, f"refs/heads/{_branch(base)}")
    if not parent:
        _note(api, f"no candidate ({base} cannot be read); today's local finish")
        return None
    try:
        scratch = api.worktree.scratch_merge_no_ff(
            entry, mol_branch, parent, message=f"chore(merge): molecule {epic}", **identity()
        )
    except api.worktree.MergePreconditionError as exc:
        _note(api, f"no candidate (the scratch merge failed: {str(exc).strip()[:200]})")
        return None
    if scratch.returncode != 0:
        return Conflict(scratch.returncode, scratch.output)
    try:
        candidate = FinishCandidate(epic, scratch.commit, scratch.parent, scratch.container)
    except ValueError as exc:
        _note(api, f"no candidate ({exc}); today's local finish")
        return None
    ref = f"{TEMP_REF_PREFIX}{epic}"
    kept = _git(api, main, "update-ref", ref, candidate.merge)
    if kept.returncode != 0:
        _note(api, f"no candidate (M cannot be kept reachable at {ref}); today's local finish")
        return None
    api.typer.echo(
        f"· finish-exact ({variant}): candidate M {candidate.merge[:12]} = {mol_branch} "
        f"({candidate.container[:12]}) --no-ff onto {base} ({candidate.parent[:12]}), "
        f"tree {scratch.tree[:12]}"
    )
    built_at = dt.datetime.now(dt.UTC).isoformat()
    return Built(variant, candidate, scratch.tree, ref, built_at=built_at)


def _branch(base: str) -> str:
    return base.removeprefix("refs/heads/")


def validate(
    api, cfg, entry, built: Built, *, base: str, mol_branch: str, runner: Callable[[str], object]
) -> bool:
    """Validate T_M (1b.3 steps 3-5): the ``molecule`` gate on M with the candidate, so the
    routed keys are dispatched as M (bead = the epic, signed) and the rest run locally through
    ``runner`` -- the caller's clean-checkout key runner on M's temp ref; the gate waits.
    ``True`` only when it ends green; its key results are kept in ``built.outcomes`` for the
    re-verification at use.  Anything else is a fallback."""
    epic = built.candidate.epic
    started = api.time.perf_counter()
    try:
        rc = api.selective_validation.run(
            entry,
            cfg,
            base_rev=built.parent,
            head_rev=built.ref,
            phase="molecule",
            legacy_cmd=api.config.validate_cmd(cfg, entry, "molecule"),
            repo_path=str(api.worktree.clone_for_branch(entry, mol_branch)),
            target_ref=base,
            bead=epic,
            candidate=built.candidate,
            outcomes=built.outcomes,
            runner=runner,
        )
    except Exception as exc:  # noqa: BLE001 -- any failure is the fallback: today's finish
        _note(api, f"the validation of M failed ({type(exc).__name__}); today's local finish")
        return False
    api.otel.record_validation_duration(
        api.time.perf_counter() - started,
        {
            "bh.work.phase": "molecule",
            "bh.validation.result": api._vres(rc),
            "bh.hive": api._hive(entry),
        },
    )
    api.otel.count_validation(rc == 0, {"bh.work.phase": "molecule"})
    if rc != 0:
        _note(api, f"M's tree is not green (exit {rc}); today's local finish")
        return False
    return True


def land(api, cfg, entry, main, built: Built, *, base: str, mol_branch: str) -> bool:
    """Land M by compare-and-swap (1b.3 steps 6-8); the caller holds the merge slot.

    ``True`` when the integration branch is now M and the clone's index and working tree are
    T_M.  ``False`` -- nothing landed, the caller runs today's finish -- when P or C moved, the
    re-verification at use fails, the clone cannot be put on the integration branch, or the
    compare-and-swap is refused.  A tree update refused after the swap raises ``typer.Exit``
    after a loud message: the branch is at M and the land stands."""
    branch = _branch(base)
    head_ref = f"refs/heads/{branch}"
    if api.worktree._ref_sha(main, head_ref) != built.parent:
        _note(api, f"{base} moved since M was built; M not landed, today's local finish")
        return False
    if api.worktree._ref_sha(main, f"refs/heads/{mol_branch}") != built.container:
        _note(api, f"{mol_branch} moved since M was built; M not landed, today's local finish")
        return False
    if api.worktree._ref_sha(main, f"{built.merge}^{{tree}}") != built.tree:
        # T_M is carried explicitly from the build: the commit that would land must hold the
        # very tree the gate validated and the re-verification below checks (F1 at use).
        _note(api, "M's tree is not the validated tree T_M; M not landed, today's local finish")
        return False
    try:
        now = api.config.load()
    except Exception as exc:  # noqa: BLE001 -- unreadable config: no use, fallback
        _note(api, f"config cannot be re-read ({type(exc).__name__}); today's local finish")
        return False
    if configured_variant(now) != "accept":
        _note(api, "finish-exact is no longer in accept_at; today's local finish")
        return False
    problems = api.selective_validation.reverify_finish(
        entry,
        now,
        head_rev=built.ref,
        tree=built.tree,
        target_ref=base,
        candidate=built.candidate,
        outcomes=built.outcomes,
    )
    if problems:
        for problem in problems:
            _note(api, f"re-verification at use: {problem}")
        _note(api, "M not landed; today's local finish")
        return False
    clone = api.worktree.clone_for_branch(entry, base)
    # Again here, after the long gate: a file ignored now may have appeared during it, and both
    # the checkout and the ``read-tree -u`` below would overwrite it without a word.
    if issue := api.worktree.merge_workspace_issue(clone, branch, built.merge):
        _note(api, f"in {clone}, {issue}; M not landed, today's local finish")
        return False
    if not _on_branch(api, clone, head_ref):
        checkout = _git(api, clone, "checkout", "-q", "--no-recurse-submodules", branch)
        if checkout.returncode != 0 or not _on_branch(api, clone, head_ref):
            detail = ((checkout.stdout or "") + (checkout.stderr or "")).strip()[:200]
            _note(api, f"{clone} cannot check out {branch} ({detail}); today's local finish")
            return False
    if _git(api, clone, "rev-parse", "HEAD").stdout.strip() != built.parent:
        _note(api, f"{clone} is not at P after its checkout; today's local finish")
        return False
    epic = built.candidate.epic
    swap = _git(
        api,
        clone,
        "update-ref",
        "-m",
        f"finish-exact: molecule {epic}",
        head_ref,
        built.merge,
        built.parent,
    )
    if swap.returncode != 0:
        detail = ((swap.stdout or "") + (swap.stderr or "")).strip()[:200]
        _note(api, f"the compare-and-swap was refused ({detail}); nothing landed")
        return False
    _git(api, clone, "update-index", "-q", "--refresh")
    tree = _git(
        api, clone, "read-tree", "--no-recurse-submodules", "-m", "-u", built.parent, built.merge
    )
    if tree.returncode != 0:
        detail = ((tree.stdout or "") + (tree.stderr or "")).strip()[:400]
        api.typer.echo(
            f"✗✗ finish-exact: {base} is at M {built.merge[:12]} (the land stands), but the "
            f"tree update of {clone} was refused:\n{detail}\n"
            f"  Its index and working tree still hold P {built.parent[:12]}. Resolve the local "
            f"changes there, then run `git -C {clone} read-tree -m -u {built.parent} "
            f"{built.merge}` and re-run `{api.config.BINARY_ALIAS} work finish {epic}` to "
            "finish its bookkeeping. Do NOT re-land the molecule.",
            err=True,
        )
        raise api.typer.Exit(1)
    if _git(api, clone, "diff-index", "--cached", "--quiet", built.merge).returncode != 0:
        api.typer.echo(
            f"✗✗ finish-exact: {base} is at M {built.merge[:12]} (the land stands), but the "
            f"index of {clone} is not T_M {built.tree[:12]} after its tree update. Bring it to "
            f"M, then re-run `{api.config.BINARY_ALIAS} work finish {epic}` to finish its "
            "bookkeeping. Do NOT re-land the molecule.",
            err=True,
        )
        raise api.typer.Exit(1)
    api.typer.echo(
        f"✓ finish-exact: landed M {built.merge[:12]} on {base} by compare-and-swap (tree "
        f"{built.tree[:12]}, the validated tree); the postland stale arm is skipped"
    )
    return True


def _on_branch(api, clone, head_ref: str) -> bool:
    res = _git(api, clone, "symbolic-ref", "-q", "HEAD")
    return res.returncode == 0 and (res.stdout or "").strip() == head_ref


def dispatch_shadow(api, cfg, entry, built: Built, *, base: str, mol_branch: str) -> None:
    """The shadow variant's dispatch (1b.3 "In ``shadow``"): send M as a ``shadow`` request and
    return without waiting.  Best effort and advisory: nothing local depends on it."""
    try:
        line = api.selective_validation.dispatch_finish_shadow(
            entry,
            cfg,
            head_rev=built.ref,
            target_ref=base,
            candidate=built.candidate,
            repo_path=str(api.worktree.clone_for_branch(entry, mol_branch)),
        )
    except Exception as exc:  # noqa: BLE001 -- advisory only: today's finish runs regardless
        line = f"the shadow of M was not sent ({type(exc).__name__})"
    _note(api, line)


def record_reproduction(api, entry, main, built: Built, *, base: str, pre: str) -> None:
    """S5: whether the tree today's land wrote equals T_M, and whether the integration branch
    had moved since M was built (only an unmoved branch counts towards the bar).  Recorded under
    the hive's validation root and echoed; best effort."""
    landed = api.worktree._ref_sha(main, f"refs/heads/{_branch(base)}")
    landed_tree = api.worktree._ref_sha(main, f"{landed}^{{tree}}") if landed else ""
    moved = pre != built.parent
    equal = bool(landed_tree) and landed_tree == built.tree
    epic = built.candidate.epic
    record = {
        "kind": "finish-exact-reproduction",
        "schema": 1,
        "epic": epic,
        "merge": built.merge,
        "parent": built.parent,
        "container": built.container,
        "tree": built.tree,
        "landed_commit": landed,
        "landed_tree": landed_tree,
        "base_moved": moved,
        "equal": equal,
        "candidate_at": built.built_at or None,
        "recorded_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    verdict = "equals" if equal else "DIFFERS FROM"
    api.typer.echo(
        f"· finish-exact (shadow): today's land wrote tree {landed_tree[:12] or '?'}, which "
        f"{verdict} T_M {built.tree[:12]}"
        + (f" ({base} moved since M was built: not counted)" if moved else "")
    )
    try:
        root = api.validation_records._validation_root(api.registry.hive_dir(entry), create=True)
        if root is None:
            return
        folder = Path(root) / REPRODUCTION_DIR
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{epic}-{built.merge[:12]}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
        tmp.replace(path)
    except (OSError, ValueError) as exc:
        _note(api, f"the S5 record was not written ({type(exc).__name__})")
