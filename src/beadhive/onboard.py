"""onboard.py — onboarding step/check framework + two-phase preflight gate.

Models ``ws hive onboard``/``init`` as a small DAG of **steps**, each declaring **preflight
checks** tied to its layer. ``run_onboard`` evaluates every statically-evaluable check up
front and fails as a **batch** — so onboarding never starts mutating and then has to roll
back — then executes the enabled steps in topological order.

This module holds the tiny reusable core (this bead):
  - ``Check``       — a read-only ``(ok, detail)`` predicate with an id + overridable flag.
  - ``CheckResult`` — the recorded outcome of evaluating a ``Check``.
  - ``Step``        — a DAG node: id, requires (edges), mutates, enabled, checks, action.
  - ``OnboardPlan`` — the structured outcome; tests assert on it, not on stdout (retire pattern).
  - ``Ctx``         — the context threaded through every ``check.fn`` / ``step.action``.
  - ``run_onboard(ctx, *, dry_run, skip_checks)`` — the two-phase executor.

Modelled on ``retire.py``'s phased pattern and ``hive_ready``'s ``Check`` NamedTuple. It is
onboarding-specific by design — NOT a generic workflow engine (retire keeps its own flow).

Two-phase execution
-------------------
- **Phase A — preflight (read-only, batch fast-fail).** Evaluate each step's applicable
  checks. The DAG's single *preflight* step (the clone/acquire) is the carve-out: its own
  checks gate as a batch, its action runs, and it opens a second batch for the now-present
  repo's checks. Any non-overridable — or non-skipped overridable — failure prints EVERY
  failure in the batch and raises ``typer.Exit`` before any further mutation.
- **Phase B — execute.** Run the remaining enabled steps' actions in topological order.
  ``--dry-run`` skips mutating actions (read-only assessment actions still run) but returns a
  fully-populated ``OnboardPlan``. An overridable failure whose id is in ``skip_checks`` is
  downgraded to a ``⚠`` warning and recorded in ``OnboardPlan.skipped_checks``.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import typer

from . import bd as bd_mod
from . import (
    config,
    jsonout,
    registry,
    safety,
    store_identity,
    store_locator,
)
from . import plugins as _plugins
from .adapters import userfile
from .storage_migrate import SHARED_SERVER_CONFIG_KEY, SHARED_SERVER_FLAG
from .storage_migrate import origin_has_dolt_data as _probe_origin_has_dolt_data

# typer glyphs (house style, cf. hive_ready._GLYPH): pass / fail / downgraded / info.
_GLYPH_OK = "✓"
_GLYPH_FAIL = "✗"
_GLYPH_WARN = "⚠"
_GLYPH_INFO = "•"


class Check(NamedTuple):
    """A read-only preflight predicate.

    ``fn(ctx) -> (ok, detail)`` must be pure/read-only. ``overridable=False`` marks an
    invariant that ``--skip-check`` can never bypass (e.g. excluded, prefix-policy).
    ``applies(ctx)`` gates evaluation (e.g. dirty-tree only for an existing folder).
    """

    id: str
    label: str
    overridable: bool
    fn: Callable[[Any], tuple[bool, str]]
    applies: Callable[[Any], bool] = lambda c: True


@dataclass
class CheckResult:
    """Recorded outcome of evaluating one ``Check`` (mirrors the printed line)."""

    id: str
    label: str
    ok: bool
    detail: str
    overridable: bool
    skipped: bool = False  # overridable failure downgraded to a warning via skip_checks

    @property
    def glyph(self) -> str:
        if self.ok:
            return _GLYPH_OK
        return _GLYPH_WARN if self.skipped else _GLYPH_FAIL


@dataclass
class Step:
    """A DAG node. ``requires`` are predecessor step ids (the edges); ``enabled(ctx)``
    flag-gates the step (e.g. ``--claude``); ``action(ctx)`` performs the work.

    ``preflight=True`` marks the single acquire step (clone) whose action runs *during*
    Phase A — it creates rather than modifies, so there is nothing to roll back — splitting
    the preflight batch into pre-acquire and repo-level halves.
    """

    id: str
    label: str
    action: Callable[[Any], None]
    requires: list[str] = field(default_factory=list)
    mutates: bool = False
    checks: list[Check] = field(default_factory=list)
    enabled: Callable[[Any], bool] = lambda c: True
    preflight: bool = False


@dataclass
class OnboardPlan:
    """Structured outcome of ``run_onboard`` — mirrors the printed summary so callers/tests
    assert on the object, never on stdout (the ``retire.RetirePlan`` pattern)."""

    hive: str
    target: str
    dry_run: bool
    cloned: bool = False
    checks: list[CheckResult] = field(default_factory=list)
    skipped_checks: list[str] = field(default_factory=list)
    steps_run: list[str] = field(default_factory=list)
    registered: bool = False
    published: bool = False  # bh-buaij: the bead database was pushed before registration
    installers_run: list[str] = field(default_factory=list)
    hub_synced: bool = False
    warnings: list[str] = field(default_factory=list)  # fenced step failures (non-fatal)
    prefix: str = ""
    kind: str = ""
    # bh-sj2bf: the local_only reason this run registered (push-denied | opt-in | external),
    # "" when the registration is replicated or unchanged. Text/warnings only (no JSON field).
    local_only: str = ""

    @property
    def failures(self) -> list[CheckResult]:
        return [result for result in self.checks if not result.ok and not result.skipped]

    @property
    def successful(self) -> bool:
        return not self.failures


@dataclass
class Ctx:
    """Context threaded through every ``check.fn`` and ``step.action``.

    The engine needs only ``hive``/``target``/``steps`` plus the mutable ``cloned``/``plan``
    slots it maintains. The concrete onboard DAG (``build_steps``) additionally reads the
    identity triplet, the installer flags, and the config — and memoizes the derived
    kind/prefix/upstream (``_ensure_derived``) so checks and actions agree on one derivation.
    """

    hive: str
    target: str
    steps: list[Step] = field(default_factory=list)
    cloned: bool = False
    plan: OnboardPlan | None = None

    # ---- concrete onboard inputs (built by hive.onboard/hive.init) ----
    provider: str = ""
    org: str = ""
    repo: str = ""
    clone_url: str = ""
    cwd: str | None = None  # target hive dir threaded to installers (None = process cwd)
    cfg: Any = None
    # Declared footprint: None = not passed (resolve from installer flags → registry entry →
    # default zero-footprint); _ensure_derived collapses this to a concrete bool.
    furnish: bool | None = None
    claude: bool = False
    skills: bool = False
    observaloop: bool = False
    agents: bool = False
    opencode: bool = False
    codex: bool = False
    # bh-n0m7n: modifier on claude/codex — grant the WHOLE worktrees_root() in the harness's
    # GLOBAL config instead of this hive's own subtree. Opt-in, defaults off (per-hive stays
    # the default posture for both harnesses).
    global_grant: bool = False
    plugins: list[str] = field(default_factory=list)  # plugin names forced on via --plugin
    force: bool = False
    yes: bool = False
    kind: str = ""
    prefix: str = ""
    # tri-state (bh-d5jhc.1): None = default — sync THIS hive synchronously, background the
    # fleet-wide aggregation walk; True = wait for the full `hub.sync()` synchronously (explicit
    # `--hub-sync`, the pre-bh-d5jhc.1 behavior); False = skip the hub step entirely (`hive
    # init`'s default, or explicit `--no-hub-sync`).
    hub_sync: bool | None = False
    # bh-sj2bf: explicit --local-only (reason opt-in): register this hive local-only to this
    # host, unset sync.remote and skip publication even when push access is confirmed.
    local_only: bool = False
    # bh-sj2bf rollout floor: waive frames whose release is unknown (never an older release).
    allow_unknown_readers: bool = False
    # ---- derived once by _ensure_derived, read by checks + actions ----
    existing: Any = None
    # The bead-store project id `hive.adopt_existing` read (or the registry recorded), "" when
    # unknown — never derived (bh-m2irb).
    project_id: str = ""
    # Where the clone URL came from when the operator passed none (bh-m2irb): "" = --clone-url.
    clone_url_source: str = ""
    upstream: str = ""
    classification: str = ""
    prefix_override: bool = False
    kind_override: bool = False
    reconfigure: bool = False
    furnish_explicit: bool = False  # declared this invocation (flag or installer) vs sticky
    _derived: bool = False
    _local_only_reason: str | None = None  # memo of _local_only_reason (None = not computed)

    @property
    def base(self) -> Path:
        """The hive dir installers/checks operate on (``cwd`` when threaded, else process cwd)."""
        return Path(self.cwd) if self.cwd else Path(".")

    @property
    def target_exists(self) -> bool:
        return Path(self.target).exists()


def _topo_order(steps: Sequence[Step]) -> list[Step]:
    """Kahn topological sort over ``Step.requires`` (same shape as ``molecule._topo_order``).

    Only counts ``requires`` edges to steps that are *present* in this set, so filtering out
    disabled steps never deadlocks the sort. Raises ``ValueError`` on a dependency cycle.
    """
    by_id = {s.id: s for s in steps}
    indegree = {s.id: sum(1 for r in s.requires if r in by_id) for s in steps}
    ready = [s for s in steps if indegree[s.id] == 0]
    out: list[Step] = []
    while ready:
        cur = ready.pop(0)
        out.append(cur)
        for s in steps:  # any step requiring cur loses an in-edge
            if cur.id in s.requires:
                indegree[s.id] -= 1
                if indegree[s.id] == 0:
                    ready.append(by_id[s.id])
    if len(out) != len(steps):
        raise ValueError("onboard steps contain a dependency cycle")
    return out


_BEADS_CHECK_ID = "beads-uncommitted"


class _OnboardRejected(Exception):
    """Internal structured short-circuit after a failed preflight batch."""


def _gate(batch: list[CheckResult], plan: OnboardPlan) -> None:
    """Record a preflight batch onto the plan and fast-fail as a group.

    Every result in ``batch`` is appended to ``plan.checks``; downgraded (skipped) overridable
    failures are recorded in ``plan.skipped_checks``. If any HARD failure remains (a failure
    that was not downgraded — always the case for non-overridable checks), print EVERY failure
    and raise ``typer.Exit(1)`` before the caller runs any further mutation.
    """
    failures = _record_batch(batch, plan)
    if not failures:
        return
    raise _OnboardRejected


def _record_batch(batch: list[CheckResult], plan: OnboardPlan) -> list[CheckResult]:
    """Append every result onto the plan, track skipped checks, and return HARD failures."""
    for res in batch:
        plan.checks.append(res)
        if res.skipped:
            plan.skipped_checks.append(res.id)
    return [r for r in batch if not r.ok and not r.skipped]


def _print_failures(failures: list[CheckResult]) -> None:
    """Print every failure in the batch plus an ``--skip-check`` hint for overridable ones."""
    typer.echo("✗ onboarding preflight failed:", err=True)
    for r in failures:
        typer.echo(f"  {_GLYPH_FAIL} {r.id}: {r.detail}", err=True)
    overridable = [r.id for r in failures if r.overridable]
    if overridable:
        typer.echo(f"  override with --skip-check {','.join(overridable)}", err=True)


def _evaluate(step: Step, ctx: Ctx, skip: set[str], batch: list[CheckResult]) -> None:
    """Append this step's applicable check results to the current preflight batch."""
    for chk in step.checks:
        if not chk.applies(ctx):
            continue
        ok, detail = chk.fn(ctx)
        skipped = (not ok) and chk.overridable and chk.id in skip
        batch.append(CheckResult(chk.id, chk.label, ok, detail, chk.overridable, skipped))


def _run_action(step: Step, ctx: Ctx, dry_run: bool) -> bool:
    """Execute a step's action. Returns True iff the action actually ran.

    A *mutating* step's action is skipped under ``dry_run``; read-only assessment actions
    still run. ``plan.steps_run`` is the topological plan (recorded up front), so a skipped
    mutating step still appears there — the retire ``removed``-in-dry-run idiom.
    """
    if step.mutates and dry_run:
        return False
    step.action(ctx)
    return True


def execute_onboard(
    ctx: Ctx, *, dry_run: bool = False, skip_checks: Iterable[str] = ()
) -> OnboardPlan:
    """Two-phase onboarding: batch preflight (fast-fail), then topological execute.

    Phase A evaluates every applicable check as a batch and refuses (printing ALL failures)
    before any mutation; the sole ``preflight`` step (clone) is the carve-out that runs
    mid-preflight so the repo-level checks can inspect the now-present repo. Phase B runs the
    remaining enabled steps' actions in topological order. ``dry_run`` skips mutating actions
    but still returns a fully-populated ``OnboardPlan``. An overridable failure whose id is in
    ``skip_checks`` is downgraded to a warning; non-overridable failures never bypass.

    Raises ``typer.Exit`` on a refused preflight gate.
    """
    skip = set(skip_checks)
    plan = OnboardPlan(hive=ctx.hive, target=ctx.target, dry_run=dry_run)
    ctx.plan = plan
    ctx.cloned = False

    ordered = _topo_order([s for s in ctx.steps if s.enabled(ctx)])
    plan.steps_run = [s.id for s in ordered]  # the topological plan (retire dry-run idiom)

    # ---- Phase A: preflight (batched, with the clone/acquire carve-out) ----
    batch: list[CheckResult] = []
    phase_b: list[Step] = []
    try:
        for step in ordered:
            _evaluate(step, ctx, skip, batch)
            if step.preflight:
                _gate(batch, plan)  # gate the pre-acquire batch before the acquire mutation
                batch = []
                if _run_action(step, ctx, dry_run):
                    ctx.cloned = True
            else:
                phase_b.append(step)
        _gate(batch, plan)  # gate the repo-level batch before Phase B
    except _OnboardRejected:
        plan.prefix = ctx.prefix
        plan.kind = ctx.kind
        return plan

    plan.cloned = ctx.cloned

    # ---- Phase B: execute the remaining enabled steps in topological order ----
    try:
        for step in phase_b:
            _run_action(step, ctx, dry_run)
    finally:
        # Only a run that checked `.beads` first knows that what is left is its own.
        if not dry_run and any(c.id == _BEADS_CHECK_ID for s in ordered for c in s.checks):
            with contextlib.suppress(OSError):  # a note only: never mask the run's result
                safety.note_beads_leftovers(ctx.base, jsonl_is_source=_jsonl_is_source(ctx))

    plan.prefix = ctx.prefix
    plan.kind = ctx.kind
    return plan


def run_onboard(ctx: Ctx, *, dry_run: bool = False, skip_checks: Iterable[str] = ()) -> OnboardPlan:
    """Compatibility entry that renders and exits around structured execution."""

    plan = execute_onboard(ctx, dry_run=dry_run, skip_checks=skip_checks)
    if not plan.successful:
        _print_failures(plan.failures)
        raise typer.Exit(1)
    _render(plan)
    return plan


def _summary_text(plan: OnboardPlan) -> str:
    """Return the exact final plan summary historically printed by :func:`_render`."""
    tag = "DRY-RUN " if plan.dry_run else ""
    lines = [f"{tag}onboard {plan.target}"]
    for res in plan.checks:
        # Render the check id (targetable by --skip-check) + human label + detail.
        detail = f"  {res.detail}" if res.detail else ""
        lines.append(f"  {res.glyph} {res.id} ({res.label}){detail}")
    for sid in plan.steps_run:
        verb = "would run" if plan.dry_run else "ran"
        lines.append(f"  {_GLYPH_INFO} {verb} {sid}")
    for warning in plan.warnings:
        # Fenced step failures: summarized here so they survive the step-by-step scroll,
        # but never fail the onboard (exit stays 0 for this class of failure).
        lines.append(f"  ⚠ {warning}")
    return "\n".join(lines) + "\n"


def onboard_payload(
    plan: OnboardPlan | None,
    *,
    text: str | None = None,
    exit_code: int = 0,
    hive: str = "",
    target: str = "",
    dry_run: bool = False,
) -> dict:
    """Build the versioned onboarding result consumed by both CLI renderings.

    The normal completed path derives every structured field from ``OnboardPlan``.  ``plan`` may
    be absent only when input validation fails before a plan can be built; identity and target
    remain explicit in that error envelope.  ``text`` is bh's own complete transcript in JSON
    mode and the exact historical summary in human mode.
    """
    if plan is not None:
        hive = plan.hive
        target = plan.target
        dry_run = plan.dry_run
    checks = plan.checks if plan is not None else []
    return jsonout.envelope(
        "hive onboard",
        jsonout.HIVE_ONBOARD_SCHEMA,
        {
            "success": exit_code == 0,
            "exit_code": exit_code,
            "hive": hive,
            "target": target,
            "dry_run": dry_run,
            "cloned": plan.cloned if plan is not None else False,
            "checks": [
                {
                    "id": result.id,
                    "label": result.label,
                    "ok": result.ok,
                    "detail": result.detail,
                    "overridable": result.overridable,
                    "skipped": result.skipped,
                    "text": (
                        f"  {result.glyph} {result.id} ({result.label})"
                        f"{'  ' + result.detail if result.detail else ''}"
                    ),
                }
                for result in checks
            ],
            "steps": list(plan.steps_run) if plan is not None else [],
            "registered": plan.registered if plan is not None else False,
            "installers": list(plan.installers_run) if plan is not None else [],
            "hub_synced": plan.hub_synced if plan is not None else False,
            "warnings": list(plan.warnings) if plan is not None else [],
            "text": _summary_text(plan) if text is None and plan is not None else (text or ""),
        },
    )


def _render(plan: OnboardPlan, *, text: str | None = None) -> None:
    """Print the human text from the same pure payload builder used by ``--json``."""
    typer.echo(onboard_payload(plan, text=text)["text"], nl=False)


# ===========================================================================
# The concrete onboard DAG — steps + per-step preflight checks (bead .3)
# ===========================================================================
#
# Steps reuse the existing hive.py helpers + registry/safety/hub; no logic is
# reimplemented here. Derivation (existing lookup → classify → kind/prefix/upstream →
# reconfigure, with the reinit diagnostics) is done ONCE in _ensure_derived, matching
# hive.init's assessment block verbatim, so checks and actions agree on one outcome.


def _ensure_derived(ctx: Ctx) -> None:
    """Resolve kind/prefix/upstream/reconfigure once (idempotent), mirroring hive.init's
    assessment (existing-vs-fresh/force branching + the /a12 diagnostics).

    Read-only w.r.t. the repo/registry — it only classifies, derives, and prints the same
    notes hive.init did; the actual register()/bd-init happen later in Phase B. Excluded/fork
    are NOT raised here (the not-excluded / fork-needs-yes checks own the gate)."""
    if ctx._derived:
        return
    ctx._derived = True

    cfg = ctx.cfg
    provider, org, repo = ctx.provider, ctx.org, ctx.repo
    existing = registry.find_entry(cfg, provider, org, repo)
    ctx.existing = existing
    ctx.prefix_override = bool(ctx.prefix)
    ctx.kind_override = bool(ctx.kind)

    _resolve_kind_prefix_upstream(ctx, cfg, provider, org, repo, existing)
    _note_prefix_drift(ctx, cfg, provider, org, repo, existing)

    ctx.reconfigure = existing is None or ctx.force or ctx.prefix_override or ctx.kind_override

    _resolve_furnish(ctx, existing)


def _resolve_kind_prefix_upstream(
    ctx: Ctx, cfg: Any, provider: str, org: str, repo: str, existing: Any
) -> None:
    """Resolve ``ctx.kind``/``ctx.prefix``/``ctx.upstream`` once.

    Preserve path (registered + not ``--force``): start from the recorded entry, apply only
    explicit overrides. Otherwise classify + derive from scratch, mirroring hive.init's
    assessment branching.
    """
    if existing is not None and not ctx.force:
        # Preserve path: start from the recorded entry, apply only explicit overrides.
        ctx.prefix = ctx.prefix or str(existing["prefix"])
        ctx.kind = ctx.kind or str(existing["kind"])
        ctx.upstream = str(existing.get("upstream", "") or "")
        if ctx.prefix == str(existing["prefix"]):
            ctx.project_id = str(existing.get("project_id", "") or "")
    else:
        # Fresh hive, or --force: classify + derive from scratch.
        if ctx.kind == "external":
            # Explicit --kind external: the passed triplet IS the fork target, so upstream is
            # deterministic — no classify()/gh probe needed to know it (and none should run
            # before a --dry-run's plan is final).
            ctx.classification = ""
            ctx.upstream = ctx.upstream or f"{org}/{repo}"
        else:
            cls = registry.classify(provider, org, repo, cfg)
            ctx.classification = cls
            if cls == "org-native":
                ctx.kind = ctx.kind or "org-native"
            elif cls.startswith("fork upstream="):
                ctx.upstream = cls[len("fork upstream=") :]
                ctx.kind = ctx.kind or "fork"
            elif cls != "excluded":
                # A repo outside $GIT_WORKSPACE (or missing a lock upstream) still classifies as
                # a fork when its local `upstream` remote differs from `origin` (bh-rax6).
                local_up = _distinct_upstream(ctx.base) if ctx.target_exists else ""
                if local_up:
                    ctx.upstream = ctx.upstream or local_up
                    ctx.kind = ctx.kind or "fork"
                else:
                    ctx.kind = ctx.kind or "prototype"
        if existing is not None:
            # --force on a registered hive keeps the registered prefix:
            # re-registering under a re-derived prefix would orphan every existing bead ID.
            ctx.prefix = ctx.prefix or str(existing["prefix"])
            if ctx.prefix == str(existing["prefix"]):
                ctx.project_id = str(existing.get("project_id", "") or "")
        if not ctx.prefix and store_identity.adopt_existing_enabled(cfg):
            _adopt_store_identity(ctx)
        if not ctx.prefix:
            ctx.prefix, warns = registry.derive_prefix(provider, org, repo, ctx.kind, cfg)
            for w in warns:
                typer.echo(w, err=True)
            ctx.prefix = _adopt_store_prefix(ctx, ctx.prefix)


def _origin_url(base: Path) -> str:
    """The checkout's own `origin` URL, or "" (no repo / no origin / git unreadable)."""
    from . import hive  # via hive.run so it honors the same patched run seam

    res = hive.run(
        ["git", "-C", str(base), "remote", "get-url", "origin"], check=False, capture=True
    )
    if getattr(res, "returncode", 1) != 0:
        return ""
    return (getattr(res, "stdout", "") or "").strip()


def _adopt_store_identity(ctx: Ctx) -> None:
    """`hive.adopt_existing` (bh-m2irb): take the prefix and project id the hive's OWN store
    declares — the local checkout's store first, then the remote's `refs/dolt/data` — before
    anything is derived. Leaves ``ctx.prefix`` empty when there is no store anywhere, which
    is the one case deriving is for.

    The remote probe is what the working-copy read in :func:`_adopt_store_prefix` cannot do:
    a zero-footprint hive's clone carries no `.beads/` at all (bead state rides
    `refs/dolt/data`, and `metadata.json` is never tracked), so on a fresh host the only copy
    of the identity is the remote's (bh-ajgot)."""
    url = ctx.clone_url or (_origin_url(ctx.base) if ctx.target_exists else "")
    if not url:
        url = _registered_clone_url(ctx)
    from . import config  # lazy, as elsewhere in this module

    found = store_identity.resolve(
        ctx.target if ctx.target_exists else None,
        url,
        scratch=store_identity.scratch_dir(config.cache_dir()),
        timeout=store_identity.probe_timeout(ctx.cfg),
    )
    if found is None:
        return
    ctx.prefix = found.prefix
    ctx.project_id = found.project_id
    pid = f", project id {found.project_id}" if found.project_id else ""
    typer.echo(
        f"note: adopting prefix '{found.prefix}'{pid} from {found.source} "
        "(hive.adopt_existing) — not derived from the repo name",
        err=True,
    )
    if registry.prefix_taken(ctx.cfg, found.prefix, ctx.hive):
        typer.echo(
            f"warn: adopted prefix '{found.prefix}' is already registered to another hive — "
            "two hives cannot share one store (use --prefix to override)",
            err=True,
        )


def _adopt_store_prefix(ctx: Ctx, derived: str) -> str:
    """The prefix an EXISTING bead store declares for itself, preferred over one derived from
    the repo name — and reported whenever the two disagree (bh-ezrq9).

    THE BUG. `bh hive onboard github/briancripe/nvidia-hackathon` registered prefix
    `nvidia-hackathon` while the store that came down with the clone held ~40 beads, all
    `nvhack-`. The registration named a hive whose own beads could not be reached by the
    registered name. Worse for the dolt-ref sync story specifically: re-onboarding on a second
    machine produced a different answer than the first, which makes cloning on a new host a
    migration rather than the sync it is supposed to be.

    Only reached on the fresh/derive path. A REGISTERED prefix still wins (re-registering under
    a different one would orphan every existing bead id) — `_note_prefix_drift` owns that case.

    Reads the working copy, not the remote. By the time any check calls `_ensure_derived` the
    clone has happened: the `prefix` step requires `classify` -> `identity` -> `clone`, and the
    clone is the preflight carve-out that runs mid-batch precisely so repo-level checks can
    inspect the now-present repo. The one exception is a `--dry-run` against an absent target,
    where nothing was cloned and there is no store to ask; that says so rather than presenting
    the derived prefix as settled.
    """
    if not ctx.target_exists:
        if ctx.clone_url:
            typer.echo(
                f"note: '{ctx.target}' is not on disk yet, so an existing bead store could not "
                f"be consulted — prefix '{derived}' is derived from the repo name and may be "
                "replaced by the store's own once the clone lands",
                err=True,
            )
        return derived
    stored = bd_mod.store_prefix(Path(ctx.target))
    if not stored or stored == derived:
        return derived
    # LOUD, not silent (the bead's third acceptance criterion). Adopting the store's prefix is
    # the right call and is still a surprise: the operator asked for a repo by name and got a
    # hive registered under a different one.
    typer.echo(
        f"note: the bead store in '{ctx.target}' declares prefix '{stored}'; adopting it over "
        f"'{derived}' derived from the repo name — its existing beads are named '{stored}-*' "
        f"and would be unreachable under '{derived}' (use --prefix to override)",
        err=True,
    )
    return stored


def _note_prefix_drift(
    ctx: Ctx, cfg: Any, provider: str, org: str, repo: str, existing: Any
) -> None:
    """Warn (non-fatal) when the registered prefix no longer matches what re-deriving now
    would produce — the registered prefix always wins unless ``--prefix`` overrides it."""
    if existing is not None and not ctx.prefix_override:
        if existing.get("project_id") and ctx.prefix == str(existing["prefix"]):
            # Adopted from the store itself (bh-m2irb): the repo-name derivation was never the
            # source of this prefix, so a difference from it is not drift worth reporting.
            return
        derived, _ = registry.derive_prefix(provider, org, repo, ctx.kind, cfg)
        if derived != ctx.prefix:
            typer.echo(
                f"note: derived prefix '{derived}' differs from the registered prefix "
                f"'{ctx.prefix}' — keeping the registered one (use --prefix <p> --yes "
                "to change it)",
                err=True,
            )


def _resolve_furnish(ctx: Ctx, existing: Any) -> None:
    """Resolve ``ctx.furnish`` (declared footprint) once.

    Furnishing (tracked scaffolding + a scaffold commit) is a conscious opt-in: explicit
    --furnish/--no-furnish wins; a tracked-furniture installer flag IS the declaration;
    otherwise the registry entry's declared state is sticky; default zero-footprint.
    """
    ctx.furnish_explicit = (
        ctx.furnish is not None or ctx.claude or ctx.agents or ctx.skills or ctx.opencode
    )
    if ctx.furnish is None:
        if ctx.claude or ctx.agents or ctx.skills or ctx.opencode:
            ctx.furnish = True
        else:
            ctx.furnish = existing is not None and registry.furnish_of(existing) == "full"
    if ctx.furnish and not ctx.furnish_explicit:
        # Sticky furnish from the registry: the ownership decision was made when it was
        # declared — only re-verify EXTERNALITY (cheap, local) and downgrade with a note
        # instead of bricking the re-onboard. Explicit/implied declarations are hard-gated
        # by the furnish-allowed preflight check instead.
        reason = _external_reason(ctx)
        if reason:
            typer.echo(f"note: furnish downgraded to zero-footprint — {reason}", err=True)
            ctx.furnish = False
    if (
        existing is not None
        and ctx.furnish_explicit
        and ((registry.furnish_of(existing) == "full") != bool(ctx.furnish))
    ):
        ctx.reconfigure = True  # persist the changed footprint declaration


def _external_reason(ctx: Ctx) -> str:
    """Why this repo counts as EXTERNAL (never furnished): fork kind, or a distinct
    `upstream` remote — tracked scaffolding would pollute a repo with an external upstream.
    '' when the repo is not external."""
    upstream = ctx.upstream or (_distinct_upstream(ctx.base) if ctx.target_exists else "")
    if ctx.kind in ("fork", "external") or upstream:
        suffix = f" of {upstream}" if upstream else ""
        return f"{ctx.hive} is external{suffix} — external hives are never furnished"
    return ""


# ---- checks (pure, read-only (ok, detail) predicates) ----------------------


def _chk_valid_triplet(ctx: Ctx) -> tuple[bool, str]:
    parts = ctx.hive.split("/")
    ok = len(parts) == 3 and all(parts)
    return ok, ctx.hive if ok else f"expected a provider/org/repo triplet, got '{ctx.hive}'"


def hive_clone_url(cfg: Any, provider: str, org: str, repo: str) -> str:
    """The clone URL the fleet would use for ``provider/org/repo`` (`hub._hive_url`: the
    git-workspace lock, else the github/gitlab form), or "". Exposed here so `hive.add` reaches
    it through its existing `hive -> onboard` edge rather than a new `hive -> hub` cycle."""
    from . import hub

    return str(hub._hive_url(cfg, {"provider": provider, "org": org, "repo": repo}) or "")


def _registered_clone_url(ctx: Ctx) -> str:
    """The clone URL the fleet registry already implies for a REGISTERED hive — the exact
    git-workspace lock URL, else the github/gitlab form `hub` hydrates caches from — or ""
    when the hive is not registered (an unregistered repo's URL is not ours to guess)."""
    from . import hub  # lazy: hub imports onboard's neighbours

    entry = registry.find_entry(ctx.cfg, ctx.provider, ctx.org, ctx.repo) if ctx.cfg else None
    if entry is None:
        return ""
    return str(hub._hive_url(ctx.cfg, entry) or "")


def _chk_clone_url_present(ctx: Ctx) -> tuple[bool, str]:
    if not ctx.clone_url and store_identity.adopt_existing_enabled(ctx.cfg):
        # bh-6csoa: materialising a REGISTERED hive on a fresh host needs no --clone-url — the
        # fleet configuration already names it.
        url = _registered_clone_url(ctx)
        if url:
            ctx.clone_url = url
            ctx.clone_url_source = "fleet registry"
    ok = bool(ctx.clone_url)
    if ok and ctx.clone_url_source:
        return ok, f"{ctx.clone_url} (from the {ctx.clone_url_source})"
    return ok, ctx.clone_url if ok else f"{ctx.target} absent — pass --clone-url to clone it"


def _chk_clone_url_reachable(ctx: Ctx) -> tuple[bool, str]:
    # ponytail: a live `git ls-remote` reachability probe is a tracked follow-up (optional,
    # network). The id is surfaced in --dry-run + targetable by --skip-check; today it never
    # blocks onboarding on a transient network condition.
    return True, "not probed (reachability deferred)"


def _chk_parent_writable(ctx: Ctx) -> tuple[bool, str]:
    parent = Path(ctx.target).parent
    probe = parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    ok = os.access(probe, os.W_OK)
    return ok, str(parent) if ok else f"{probe} is not writable"


def _chk_under_git_workspace(ctx: Ctx) -> tuple[bool, str]:
    from . import hive  # via hive so it honors the same workspace_identity binding hive uses

    ident = hive.workspace_identity(cwd=ctx.cwd)
    ok = ident is not None
    return ok, "under $GIT_WORKSPACE" if ok else "not in a git repo under $GIT_WORKSPACE"


def _chk_not_excluded(ctx: Ctx) -> tuple[bool, str]:
    _ensure_derived(ctx)
    ok = ctx.classification != "excluded"
    return ok, "not excluded" if ok else f"{ctx.hive} is excluded by the registry"


def _distinct_upstream(base: Path) -> str:
    """The `upstream` git remote's `owner/repo` slug when it differs from `origin` — an INDEPENDENT
    fork signal (a fork always carries an upstream remote) that never depends on classify resolving
    kind=fork (bh-4k3w/bh-djx2/bh-rax6). '' when there is no distinct upstream, or git is
    unreadable."""
    from . import gitworkspace, hive  # via hive.run so it honors the same patched run seam

    def _get(remote: str) -> str:
        res = hive.run(
            ["git", "-C", str(base), "remote", "get-url", remote], check=False, capture=True
        )
        if getattr(res, "returncode", 1) != 0:
            return ""
        return (getattr(res, "stdout", "") or "").strip()

    up_slug = gitworkspace.url_slug(_get("upstream"))
    if not up_slug or up_slug == gitworkspace.url_slug(_get("origin")):
        return ""
    return up_slug


def _chk_fork_needs_yes(ctx: Ctx) -> tuple[bool, str]:
    _ensure_derived(ctx)
    # A fork is a fork whether or not classify resolved kind=fork: an `upstream` remote distinct
    # from `origin` is a first-class, gh-free signal (bh-4k3w).
    upstream = ctx.upstream or _distinct_upstream(ctx.base)
    is_fork = ctx.kind in ("fork", "external") or bool(upstream)
    blocked = is_fork and not ctx.yes
    if not blocked:
        return True, "ok"
    suffix = f" of {upstream}" if upstream else ""
    return False, f"{ctx.hive} is a fork{suffix} — pass --yes to track it (beads is OFF by default)"


def _chk_external_no_furnish(ctx: Ctx) -> tuple[bool, str]:
    """A furnish declared THIS invocation (explicit --furnish or an installer flag) is refused
    outright on an external hive — never overridable, unlike the sticky-registry downgrade."""
    _ensure_derived(ctx)
    if not (ctx.furnish and ctx.furnish_explicit):
        return True, "ok"
    reason = _external_reason(ctx)
    return (not reason), reason or "ok"


def _chk_furnish_needs_ownership(ctx: Ctx) -> tuple[bool, str]:
    """Furnishing puts resources into the repo's history — only its OWNER opts in. Requires
    CONFIRMED push access (viewerPermission ADMIN/WRITE/MAINTAIN); fail-closed like
    `_guard_beads_remote` (bh-dhl6): gh absent / probe error refuse the furnish."""
    _ensure_derived(ctx)
    if not (ctx.furnish and ctx.furnish_explicit):
        return True, "ok"
    if _push_access(ctx).state == registry.PUSH_CONFIRMED:
        return True, f"push access to {ctx.org}/{ctx.repo} confirmed"
    return False, (
        f"no confirmed push access to {ctx.org}/{ctx.repo} — only the hive's owner may "
        "furnish it (drop --furnish/--claude/--agents/--skills for a zero-footprint onboard)"
    )


def _push_access(ctx: Ctx) -> registry.PushAccess:
    """The tri-state push-access answer for this hive (bh-9eua2), normalized so a legacy bool
    answer (True = confirmed, False = denied) still reads as a `PushAccess`."""
    ans = registry.has_push_access(ctx.provider, ctx.org, ctx.repo)
    if isinstance(ans, registry.PushAccess):
        return ans
    return registry.PushAccess(registry.PUSH_CONFIRMED if ans else registry.PUSH_DENIED)


#: what an UNKNOWN push-access probe means, by cause category (named in the refusal)
_UNKNOWN_CAUSES = {
    registry.CAUSE_GH_MISSING: ("gh is not on PATH", "install gh and run `gh auth login`"),
    registry.CAUSE_PROBE_FAILED: (
        "the gh probe for viewerPermission failed",
        "check `gh auth status` / network access",
    ),
    registry.CAUSE_UNPARSEABLE: (
        "the gh probe returned an unparseable or unrecognised answer",
        "check `gh repo view --json viewerPermission` by hand",
    ),
    registry.CAUSE_NO_PROBE: (
        "provider has no push-access probe",
        "only github hives can be probed",
    ),
}
PUSH_ACCESS_CHECK_ID = "push-access-confirmed"


def _push_access_applies(ctx: Ctx) -> bool:
    """Only a fresh store (no `.beads/` yet) of a non-external hive: an external hive is
    pull-only and never publishes; an initialized store is not re-guarded."""
    _ensure_derived(ctx)
    return ctx.kind != "external" and not (ctx.base / ".beads").exists()


def _chk_push_access_known(ctx: Ctx) -> tuple[bool, str]:
    """Refuse a fleet-registering onboard whose push access cannot be CONFIRMED or DENIED
    (bh-9eua2): an unknown answer used to silently take the denied path (unset sync.remote,
    local store) yet still register the hive fleet-wide. confirmed and denied pass untouched.
    Overridable: `--skip-check push-access-confirmed` knowingly accepts the local path (the
    beads remote is then left unset, exactly as for a denied hive — bh-dhl6 still holds)."""
    _ensure_derived(ctx)
    ans = _push_access(ctx)
    if ans.state != registry.PUSH_UNKNOWN:
        return True, f"push access {ans.state}"
    what, remedy = _UNKNOWN_CAUSES.get(ans.cause, ("push access could not be probed", "retry"))
    return False, (
        f"cannot confirm push access to {ctx.org}/{ctx.repo} ({ans.cause}: {what}) — "
        f"remedy: {remedy} and retry; or pass --skip-check {PUSH_ACCESS_CHECK_ID} to "
        "onboard it knowingly as a local-only hive (beads remote left unset)"
    )


# ---- local-only hives (bh-sj2bf, docs/design/local-only-hives.md) ----------


def _local_only_reason(ctx: Ctx) -> str:
    """The ``local_only.reason`` this onboard will register, or "" (replicated / unchanged).

    Only a FIRST onboard (no registry entry yet) writes the marker; a re-registration carries
    an existing one (it is not register-owned) and an existing unpublished registration is
    `bh hive repair --local-only`'s job. In order: ``external`` (an external hive is never
    published), ``opt-in`` (explicit ``--local-only``), then — for a fresh store the push guard
    will leave without a beads remote, when origin carries no ``refs/dolt/data`` to bootstrap
    from — ``push-denied`` (a definite denied probe) or ``opt-in`` (an unknown probe the operator
    accepted with ``--skip-check push-access-confirmed``). Memoized: checks and the register
    action agree on one answer computed before any mutation."""
    if ctx._local_only_reason is not None:
        return ctx._local_only_reason
    _ensure_derived(ctx)
    reason = ""
    if ctx.existing is None:
        if ctx.kind == "external":
            reason = registry.LOCAL_ONLY_EXTERNAL
        elif ctx.local_only:
            reason = registry.LOCAL_ONLY_OPT_IN
        elif not (ctx.base / ".beads").exists():
            state = _push_access(ctx).state
            if state != registry.PUSH_CONFIRMED and not _origin_has_dolt_data(ctx):
                reason = (
                    registry.LOCAL_ONLY_PUSH_DENIED
                    if state == registry.PUSH_DENIED
                    else registry.LOCAL_ONLY_OPT_IN
                )
    ctx._local_only_reason = reason
    return reason


LOCAL_ONLY_OWNER_CHECK_ID = "local-only-owner"


def _chk_local_only_owner(ctx: Ctx) -> tuple[bool, str]:
    """Refuse onboarding a local-only hive on a host that does not own it (R6) — never
    overridable. Evaluated in ``resolve``, before ``clone`` and ``bd-init``, so a refused
    onboard clones nothing and creates no database. Reads the existing fleet registry entry
    directly (the derivation has not run yet)."""
    from . import host

    entry = registry.find_entry(ctx.cfg, ctx.provider, ctx.org, ctx.repo) if ctx.cfg else None
    marker = registry.local_only_of(entry)
    if marker is None:
        return True, "not local-only"
    owner = marker["owner_host"]
    if owner == host.host_id_or_none():
        return True, f"local-only to this host ({marker['reason']})"
    tail = (
        "External hives are never replicated; work on that host."
        if marker["reason"] == registry.LOCAL_ONLY_EXTERNAL
        else "Work on that host, or have its owner run "
        f"`bh hive replicate {entry.get('prefix', '')}` once it has push access."
    )
    return False, (
        f"{ctx.org}/{ctx.repo} (prefix {entry.get('prefix', '')}) is local-only on host "
        f"{registry.host_label(owner)} ({owner}): its bead database exists only there and was "
        "never published. Onboarding here would create a second, divergent database under the "
        f"same prefix. {tail}"
    )


def _chk_local_only_first_onboard(ctx: Ctx) -> tuple[bool, str]:
    """``--local-only`` declares a FIRST onboard's registration; it never rewrites an existing
    replicated one (that is ``bh hive repair --local-only --yes``)."""
    entry = registry.find_entry(ctx.cfg, ctx.provider, ctx.org, ctx.repo) if ctx.cfg else None
    if entry is None or registry.local_only_of(entry) is not None:
        return True, "first onboard" if entry is None else "already local-only"
    return False, (
        f"--local-only applies to a first onboard: {ctx.org}/{ctx.repo} is already registered "
        "as replicated; record an existing unpublished registration with "
        "`bh hive repair --local-only --yes` on the host that holds its store"
    )


def _will_be_local_only(ctx: Ctx) -> bool:
    return bool(_local_only_reason(ctx))


def _chk_local_only_host_id(ctx: Ctx) -> tuple[bool, str]:
    """A local-only registration records this host's ``host_id`` — never an empty owner."""
    from . import host

    if host.host_id_or_none():
        return True, "host.yaml host_id readable"
    return False, (
        "this onboard registers a local-only hive owned by this host, but host.yaml (the "
        f"host_id) is missing or unreadable — run `{config.BINARY_ALIAS} config init` to mint it"
    )


def _chk_local_only_readers(ctx: Ctx) -> tuple[bool, str]:
    """Rollout floor (R3): never write ``local_only`` while a frame cannot read it."""
    from . import local_only_rollout

    why = local_only_rollout.refusal(allow_unknown_readers=ctx.allow_unknown_readers)
    return (why is None), why or (
        f"every measured frame reads local_only (>= {local_only_rollout.MIN_LOCAL_ONLY_READER})"
    )


def _chk_prefix_policy(ctx: Ctx) -> tuple[bool, str]:
    _ensure_derived(ctx)
    if registry.org_policy(ctx.cfg, ctx.org) == "required":
        code = registry.org_code(ctx.cfg, ctx.org)
        ok = registry.required_prefix_ok(code, ctx.org, ctx.repo, ctx.prefix)
        detail = (
            ctx.prefix
            if ok
            else (f"prefix '{ctx.prefix}' violates required-org policy (expected {code}-*)")
        )
        return ok, detail
    return True, ctx.prefix


def _chk_prefix_change_needs_yes(ctx: Ctx) -> tuple[bool, str]:
    #: changing a registered hive's prefix orphans every existing bead ID,
    # so an explicit --prefix that differs from the registered one needs --yes (the same
    # confirmation mechanism the fork gate uses). Never bypassable via --skip-check.
    _ensure_derived(ctx)
    if ctx.existing is None or not ctx.prefix_override or ctx.prefix == str(ctx.existing["prefix"]):
        return True, ctx.prefix
    registered = ctx.existing["prefix"]
    if ctx.yes:
        return True, f"prefix change '{registered}' → '{ctx.prefix}' confirmed (--yes)"
    return False, (
        f"--prefix '{ctx.prefix}' differs from the registered prefix '{registered}' — "
        "changing it orphans every existing bead ID; pass --yes to confirm"
    )


def _chk_dirty_tree(ctx: Ctx) -> tuple[bool, str]:
    # Hive-state residue (.beads/, .claude/, CLAUDE.md — exactly what a prior onboard leaves
    # behind) is discounted, mirroring safety.difficulty(): the footprint step is about to
    # commit those paths anyway, so only genuine dirt should block a (re-)onboard.
    dirt = safety._non_hive_dirty_paths(str(ctx.base))
    if dirt is None:  # git status failed — fall back to the scan-based signal
        record = safety.scan(ctx.base)
        dirty = any(b.dirty for b in record.branches)
    else:
        dirty = bool(dirt)
    return (not dirty), "clean" if not dirty else "working tree has uncommitted changes"


def _jsonl_is_source(ctx: Ctx) -> bool:
    from . import hive  # lazy: hive imports onboard

    return hive._jsonl_is_authoritative(ctx.base)


def _uncommitted_beads(ctx: Ctx) -> list[str]:
    return safety.uncommitted_beads(ctx.base, jsonl_is_source=_jsonl_is_source(ctx))


# Credentials bd keeps there: never to be committed, ignored or not.
_BEADS_SECRETS = (".beads/.env", ".beads/.beads-credential-key")


def _chk_beads_committed(ctx: Ctx) -> tuple[bool, str]:
    paths = _uncommitted_beads(ctx)
    if not paths:
        return True, "clean"
    ours = [p for p in paths if p in safety.SETUP_REWRITES]
    head = (
        safety.git_paths(ctx.base, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *ours)
        if ours
        else []
    )
    restorable = [p for p in ours if p in head]
    # moved out rather than committed or restored: secrets, and ours with nothing to go back to
    away = [p for p in paths if p in _BEADS_SECRETS or (p in ours and p not in head)]
    theirs = [p for p in paths if p not in ours and p not in away]
    advice = []
    if theirs:
        advice.append(f"commit {', '.join(theirs)}, or move them out of .beads")
    if away:
        advice.append(
            f"do not commit {', '.join(away)}; move out of .beads (if staged, unstage first "
            f"with `git rm --cached -f --ignore-unmatch -- {' '.join(away)}`)"
        )
    if restorable:
        advice.append(
            f"do not commit {', '.join(restorable)} (a run cut short can leave your internal "
            "remote's address there): copy out any edit of your own, then restore with "
            f"`git checkout HEAD -- {' '.join(restorable)}`"
        )
    return False, (
        f"uncommitted changes under .beads ({', '.join(paths)}) that onboarding could revert "
        f"or delete — nothing was touched. To go on: {'; '.join(advice)}; then re-run"
    )


def _chk_on_default_branch(ctx: Ctx) -> tuple[bool, str]:
    return safety.on_default_branch(str(ctx.base))


# ---- actions (mutations reuse hive.py helpers) ------------------------------


def _noop(ctx: Ctx) -> None:
    """Assessment steps carry checks only; their derivation is memoized in _ensure_derived."""


def _act_clone(ctx: Ctx) -> None:
    from . import hive  # lazy: hive imports onboard

    Path(ctx.target).parent.mkdir(parents=True, exist_ok=True)
    if ctx.kind == "external":
        # `gh repo fork <target> --clone --remote` forks the triplet, clones the FORK to
        # ctx.target (extra `git clone` args after `--`), sets origin=our fork, and adds
        # `upstream` = the target repo we forked from — the whole dual-remote wiring in one
        # call (bh-uxam.1). Never consumed as a push target here — pull-only (worktree.push_branch).
        target_repo = f"{ctx.org}/{ctx.repo}"
        typer.echo(f"• forking {target_repo} → {ctx.target} (origin=fork, upstream={target_repo})")
        hive.run(["gh", "repo", "fork", target_repo, "--clone", "--remote", "--", str(ctx.target)])
    else:
        typer.echo(f"• cloning {ctx.clone_url} → {ctx.target}")
        hive.run(["git", "clone", ctx.clone_url, str(ctx.target)])


def _run_bd_mint(cmd: list[str], ctx: Ctx, *, env: dict) -> None:
    """Run a `bd init`/`bd bootstrap` MINT step (never on an already-initialized hive — every
    caller is inside a branch the `.beads`-exists skip has already ruled out) with bd's own
    stdout/stderr streaming straight through (never captured — bd's own progress and error
    output is already good, per this bead's own review: keep it verbatim, don't paraphrase
    it). A failure is caught HERE (`check=False`) rather than left to raise
    `subprocess.CalledProcessError` into bh's generic top-level handler, which would otherwise
    dump a raw traceback plus a structlog JSON blob a first-time user has no way to parse —
    the exact busy-port failure this bead's review reproduced.

    A failed mint is cleaned up before exiting (`hive.cleanup_failed_bd_init`): `.beads/` and
    any stray tracked `.gitignore` bd wrote are removed, so a retry is never blocked by
    wreckage the idempotent `.beads`-exists skip would otherwise mistake for a real store —
    the review's second, worse finding: a user following bh's own `--skip-check dirty-tree`
    hint got a hive reported `✓ ready` whose store never existed."""
    from . import hive

    res = bd_mod.run(
        cmd[1:],
        ctx.base,
        env=env,
        hive_aware=False,
        pin_process_cwd=True,
    )
    if getattr(res, "returncode", 1) == 0:
        return
    hive.cleanup_failed_bd_init(ctx.base)
    typer.echo(
        "✗ beads: onboarding did not complete — bd's error is above. The working tree has "
        "been cleaned up (nothing left behind to trip a retry); resolve the underlying issue "
        "(e.g. free the port, or set BEADS_DOLT_SERVER_HOST/_PORT to point at the right "
        "server) and re-run.",
        err=True,
    )
    raise typer.Exit(1)


def _act_bd_init(ctx: Ctx) -> None:
    """Materialize the local beads store, landing a BRAND-NEW hive on bd's shared server —
    the fleet's target mode and the default for newly-onboarded hives, per
    `docs/design/dolt-server-mode-adr.md` / `bh-ukit.4` ("Not per-hive opt-in" — no flag, no
    config key, always on for a mint/bootstrap). Furnished hives run today's tracked-convention
    `bd init --shared-server`; zero-footprint hives bootstrap from origin's `refs/dolt/data`
    when it exists (second-host case, `BEADS_DOLT_SHARED_SERVER=1`) or run
    `bd init --setup-exclude --shared-server` — zero commits, zero tracked changes (bd's stray
    .gitignore append is relocated into .git/info/exclude).

    EXISTING hives are never touched here: the `.beads`-exists idempotent skip below returns
    before any of this runs, so an operator on an embedded hive stays embedded across an
    upgrade — moving them is `bh hive migrate-storage`'s job, a deliberate operator action,
    never a side effect of re-running onboard (bh-areg.7's own constraint).

    That skip trusts `.beads/` existing to mean "already initialized" (unchanged from before
    this bead, and depended on by a wide, pre-existing hermetic-test convention across this
    suite: `.beads/` pre-created so onboarding skips a real `bd` call entirely). This bead
    keeps that trust HONEST from the other end instead of hardening the check itself: a
    FAILED mint (`_run_bd_mint` below) cleans up whatever it left behind before returning, so
    `.beads/` genuinely does not exist after a failure and the skip is never fooled by
    wreckage from THIS run (bh-areg.7's own review finding — a busy dolt-server port left a
    `.beads/` with no store behind, and the skip reported the hive ready anyway)."""
    from . import hive  # via hive.run so it honors the same run binding hive.init used

    _ensure_derived(ctx)
    stores_entry = _partitioned_entry(ctx)
    descriptor = _hq_remote_descriptor(ctx)
    tracked_scaffold = (ctx.base / ".beads").exists()
    if tracked_scaffold and not _internal_store_missing(ctx, descriptor):
        # ponytail: idempotent — skip bd init so re-runs (e.g. to add --skills) never abort.
        # Never touches dolt_mode: an already-initialized hive (embedded or otherwise) is left
        # in its current storage mode; only the local backup-artifact ignore rules are healed.
        # A FAILED
        # mint never leaves `.beads/` behind to be misread here — see `_run_bd_mint`.
        typer.echo("ℹ beads already initialized — skipping bd init.")
        hive._ensure_bd_backup_gitignored(ctx.base)
        _configure_auto_export(ctx)
        if stores_entry is not None:  # a partitioned hive may still lack its public store
            _bootstrap_stores(ctx, stores_entry, descriptor=descriptor)
        return
    env = dict(os.environ, BD_NON_INTERACTIVE="1")
    # ONE ordered flow (bh-rz379). The operational store comes first: from the HQ
    # dolt-remote-descriptor/v1 when the hive declares one — HQ policy wins BEFORE any Git-origin
    # probe (bh-b1scz.6), so a managed private hive never bootstraps from the code repository's
    # public refs/dolt/data — else today's mint / origin-bootstrap chain. A partitioned hive
    # (bh-lniwf.4) runs the same two steps through `store_bootstrap`'s phase order, which then
    # initialises the public store; its internal phase delegates the clone to the HQ bootstrap
    # below, so there is exactly one clone path and no double clone.
    hq_sourced = False

    def operational_store() -> None:
        nonlocal hq_sourced
        if descriptor is not None:
            _bootstrap_from_hq_remote(ctx, descriptor, env)
            hq_sourced = True
        else:
            _bootstrap_from_origin_or_mint(ctx, env)

    with hive.keeping_beads(ctx.base):  # a failed store setup removes only what it added
        if tracked_scaffold:
            typer.echo(
                "• beads: .beads/ is checked-out scaffolding without its store — "
                "cloning from the HQ remote."
            )
        if stores_entry is None:
            operational_store()
        else:
            _bootstrap_stores(
                ctx,
                stores_entry,
                descriptor=descriptor,
                legacy=operational_store,
                # `.beads/` here is only checked-out scaffolding, never a store (bh-ky918).
                internal_present=False if tracked_scaffold else None,
            )
            hq_sourced = hq_sourced or descriptor is not None
    # One call site for every fresh-store path above (never reached by the existing-hive skip
    # branch): persist dolt_mode for real. Automatic Dolt backup stays at bd's shared-server
    # default (off); opting into a backup is an explicit operator decision.
    _ensure_server_mode_persisted(ctx)
    hive._ensure_bd_backup_gitignored(ctx.base)
    _configure_auto_export(ctx)
    if not hq_sourced:  # an HQ-declared remote is never the Git origin's (bh-dhl6 guard)
        _guard_beads_remote(ctx)


def _internal_store_missing(ctx: Ctx, descriptor) -> bool:
    """True when `.beads/` is present but the internal store behind it is demonstrably absent
    and the hive's HQ descriptor can supply it (bh-ky918).

    A furnished hive TRACKS `.beads/` scaffolding (config.yaml, metadata.json, ...), so on a
    new host a plain `git clone` already has `.beads/` while the server-mode database does not
    exist; the `.beads`-exists skip would call that "initialized" and every bd verb would then
    fail with `database not found`. Narrowest correct predicate, chosen over a blanket
    store-presence probe so the wide hermetic-test convention (a pre-created `.beads/` means
    "skip bd") keeps holding: it is only true when ALL of these hold --
    * the hive declares an HQ descriptor (otherwise there is nothing bh may clone from, and
      the origin-bootstrap path is exactly what this must never reach);
    * `.beads/metadata.json` records `dolt_mode: "server"` -- an embedded store lives inside
      `.beads/` (moving it is `bh hive migrate-storage`'s job), and a bare `.beads/` with no
      recorded mode (the hermetic-test convention, or an interrupted init) is left alone;
    * bd is not pointed at a remote server (`BEADS_DOLT_SERVER_HOST` non-local): the shared
      server's data directory cannot be probed from here, so presence is assumed;
    * the shared server's on-disk database (`store_locator.has_direct_server_database`, a pure
      filesystem probe: never starts a server) is absent.
    Trade-off: a filesystem probe cannot see a server whose data dir differs from
    `BEADS_SHARED_SERVER_DIR`; in that case we assume present (today's behaviour) rather than
    risk a clone over a live database."""
    if descriptor is None or store_locator.dolt_mode(ctx.base) != "server":
        return False
    if os.environ.get("BEADS_DOLT_SERVER_HOST", "") not in {"", "127.0.0.1", "localhost", "::1"}:
        return False
    database = store_locator.server_database(ctx.base, ctx.prefix or "")
    if not database:
        return False
    return not store_locator.has_direct_server_database(database)


def _bootstrap_from_origin_or_mint(ctx: Ctx, env: dict) -> None:
    """Today's no-HQ-policy path: when origin already carries refs/dolt/data the store is
    bootstrapped from it — furnished or zero-footprint alike (bh-pjhwe: a furnished hive used to
    mint a fresh store over existing remote history, which the publish step then skipped, so the
    two diverged unreconciled) — else a furnished hive mints and a zero-footprint hive mints with
    zero tracked footprint."""
    from . import hive

    if _origin_has_dolt_data(ctx):
        if store_identity.adopt_existing_enabled(ctx.cfg):
            # hive.adopt_existing (bh-m2irb): the same replica bootstrap, then the store's
            # identity is verified against the one the registration adopted.
            _bootstrap_adopted(ctx, env)
        else:
            _bootstrap_from_origin(ctx, env)
    elif ctx.furnish:
        bd_init = [
            "bd",
            "init",
            "--prefix",
            ctx.prefix,
            SHARED_SERVER_FLAG,
            "--skip-agents",
            "--skip-hooks",
            "--init-if-missing",
        ]
        _run_bd_mint(bd_init + ["--non-interactive"], ctx, env=env)
        # A bare `bd init` (no --remote) always MINTS a fresh store — the shape bh-u562.1
        # Finding 7 measured as reproducing the GH#2455 dirty-config bug under any server mode.
        _bypass_gh2455_dirty_config(ctx)
    else:
        bd_init = [
            "bd",
            "init",
            "--prefix",
            ctx.prefix,
            "--setup-exclude",
            SHARED_SERVER_FLAG,
            "--skip-agents",
            "--skip-hooks",
            "--init-if-missing",
        ]
        _run_bd_mint(bd_init + ["--non-interactive"], ctx, env=env)
        if hive._relocate_bd_gitignore(ctx.base):
            typer.echo(
                "• beads: relocated bd's .gitignore block into .git/info/exclude (zero-footprint)"
            )
        # Same reasoning as the furnished branch above: a bare `bd init` mints a fresh store.
        _bypass_gh2455_dirty_config(ctx)


def _bootstrap_from_origin(ctx: Ctx, env: dict) -> str | None:
    """Replica bootstrap from origin's refs/dolt/data — the second-host case (bh-pjhwe).

    Three things a busy executor needs that a bare `bd bootstrap` does not give it:

    * the database is NAMED from the registered prefix before bd reads metadata
      (`_stamp_clone_identity`, the HQ-clone path's own stamp): a zero-footprint clone carries no
      metadata, so bd otherwise lands it on its generic default — a name another hive already
      uses on the shared server (bh-g5ujg / bh-fnn3d);
    * the shared server is started when nothing answers yet (`bd bootstrap` never auto-starts
      it), and running servers are never stopped or restarted;
    * bd's exclusive shared-Dolt gate, which every other hive's live bd server holds shared, is
      taken within bd's own bounded window — and, for a database that does not exist yet,
      bypassed rather than waited on (`replica_bootstrap.run_through_gate`).

    `bd bootstrap` has no --shared-server flag of its own (unlike `bd init`) — the target mode is
    activated via bd's own env var (measured: a FRESH bootstrap persists `dolt_mode: "server"`
    from this alone; `_ensure_server_mode_persisted` still re-asserts it defensively).

    No GH#2455 bypass here, deliberately: `bd bootstrap`'s sync-from-origin action calls the
    SAME clone primitive as `bd init --remote` (bd source: cmd/bd/bootstrap.go's
    executeSyncAction -> cloneFromRemote) — the exact recipe bh-u562.1 Finding 7 measured as
    producing a clean `dolt_status` on every server mode, because a clone pulls an
    already-committed dolt history rather than minting a fresh one."""
    from . import hive, replica_bootstrap

    shape = "furnished" if ctx.furnish else "zero-footprint"
    typer.echo(f"• beads: bootstrapping from origin refs/dolt/data ({shape})")
    database = _stamp_clone_identity(ctx)
    _start_shared_server_for_clone(ctx)

    def attempt(attempt_env: dict):
        res = bd_mod.run(
            ["bootstrap", "--non-interactive"],
            ctx.base,
            env=attempt_env,
            capture=True,
            hive_aware=False,
            pin_process_cwd=True,
        )
        _echo_captured(res)  # bd's own progress/error output, verbatim (never paraphrased)
        return res

    res = replica_bootstrap.run_through_gate(
        attempt,
        dict(env, BEADS_DOLT_SHARED_SERVER="1"),
        database,
        note=lambda line: typer.echo(line, err=True),
    )
    if getattr(res, "returncode", 1) != 0:
        hive.cleanup_failed_bd_init(ctx.base)
        typer.echo(
            "✗ beads: replica bootstrap did not complete — bd's error is above. The working "
            "tree has been cleaned up; no bd server was stopped. Re-run onboarding once the "
            "cause is resolved.",
            err=True,
        )
        raise typer.Exit(1)
    if database:  # recorded, never re-derived (bh-g5ujg); bd's bootstrap drops the key
        store_locator.ensure_server_database_persisted(ctx.base, database)
    # `bd bootstrap` writes no ignore rules at all, so `.beads/` and bd's root gate lock would
    # leave a zero-footprint checkout dirty — the HQ clone path's own exclusion step.
    _exclude_clone_footprint(ctx)
    return database


def _echo_captured(res) -> None:
    """Replay a captured bd invocation's stdout/stderr unchanged, each to its own stream."""
    out = getattr(res, "stdout", "") or ""
    err = getattr(res, "stderr", "") or ""
    if out:
        typer.echo(out, nl=not out.endswith("\n"))
    if err:
        typer.echo(err, err=True, nl=not err.endswith("\n"))


def _partitioned_entry(ctx: Ctx):
    """The HQ-declared entry for this hive when it declares `stores` (bh-lniwf.2), else None.

    Read BEFORE registration: a managed hive's entry exists in fleet config ahead of the host
    onboarding it, and that declaration is what must win over origin auto-detection. A hive
    without `stores` returns None and onboarding is byte-for-byte unchanged."""
    from . import store_target

    if ctx.cfg is None:
        return None
    entry = registry.find_entry(ctx.cfg, ctx.provider, ctx.org, ctx.repo)
    if entry is None or entry.get("stores") is None:
        return None
    try:
        store_target.configured_stores(entry)
    except store_target.StoreConfigInvalid as e:
        typer.echo(f"✗ beads: {e}", err=True)
        raise typer.Exit(1) from None
    return entry


def _bootstrap_stores(
    ctx: Ctx, entry, *, descriptor=None, legacy=None, internal_present: bool | None = None
) -> None:
    """Run the partitioned-store phases (store_bootstrap) in their one order: the internal
    store first — cloned from the hive's HQ descriptor through `_bootstrap_from_hq_remote`
    (credentials, seeding, redaction, registration) when one is declared and the store is
    absent, else `legacy` — then the public store, minted at its detached path and given its
    own nested remote when it declares one. A failure names its phase and exits; the other store
    and the config are left untouched, so a re-run resumes idempotently."""
    from . import store_bootstrap, store_target

    def clone_internal(phase, url: str) -> None:
        if descriptor is None or descriptor.name != phase.remote or descriptor.url != url:
            raise store_bootstrap.RemoteUnresolved(
                store_bootstrap.PHASE_INTERNAL,
                f"internal store remote {phase.remote!r} is not the hive's HQ dolt_remote — "
                "refusing to fall back to the code origin",
            )
        _bootstrap_from_hq_remote(ctx, descriptor, dict(os.environ, BD_NON_INTERACTIVE="1"))

    try:
        phases = store_bootstrap.execute_bootstrap(
            entry,
            legacy=legacy,
            internal_present=internal_present,
            clone_internal=clone_internal,
            register_public=lambda phase, url: _register_public_remote(ctx, entry, phase, url),
        )
    except (store_bootstrap.BootstrapError, store_target.StoreResolutionError) as e:
        # A store that cannot even be planned (e.g. a public path inside the checkout) is
        # refused before any phase runs: nothing was created.
        typer.echo(f"✗ beads: {e}", err=True)
        raise typer.Exit(1) from None
    for phase in phases:
        if phase.mutates:
            typer.echo(f"• beads: {phase.name} → {phase.target.beads_dir} ({phase.target.scope})")


def _register_public_remote(ctx: Ctx, entry, phase, url: str) -> None:
    """Register a public store's own nested descriptor (bh-rz379) on its fresh mint, with that
    descriptor's host credentials. Raises with a redacted reason; store_bootstrap discards the
    mint and names the public phase."""
    from . import dolt_remote, dolt_remote_credentials, engine, store_target

    nested = store_target.configured_stores(entry).public.dolt_remote
    target = dolt_remote.classify(url)
    if not target.allows(dolt_remote.RemoteOp.ADD):
        raise RuntimeError(f"{target.redacted}: {target.error or target.capabilities.note}")
    creds = dolt_remote_credentials.resolve(target, nested.credentials, ctx.cfg)
    if not creds.ok:
        raise RuntimeError(f"credentials: {creds.missing}")
    added = engine.get_engine(ctx.cfg).add_remote(
        phase.target.store_root, str(phase.remote), url, extra_env=creds.env
    )
    if added.returncode:
        tail = (getattr(added, "stderr", "") or "").strip().splitlines()
        raise RuntimeError(tail[-1] if tail else f"exit {added.returncode}")
    typer.echo(f"• beads: public remote {phase.remote} → {target.redacted}")


#: Explicit, per-invocation operator intent to SEED an empty HQ remote while onboarding. Its
#: value must name the hive being onboarded (prefix or provider/org/repo), so a stale export
#: cannot seed a different hive. A failed clone is never read as "empty" (ADR, "Bootstrap from a
#: descriptor"); only this names the empty case.
SEED_REMOTE_ENV = "BH_ONBOARD_SEED_REMOTE"


def _hq_remote_descriptor(ctx: Ctx):
    """The hive's HQ ``dolt_remote`` descriptor, or None (no policy: today's behaviour)."""
    from .modules.config.contracts import DoltRemoteDescriptor

    if not ctx.cfg:
        return None
    entry = registry.find_entry(ctx.cfg, ctx.provider, ctx.org, ctx.repo)
    raw = (entry or {}).get("dolt_remote")
    return DoltRemoteDescriptor(**dict(raw)) if raw else None


def _seed_requested(ctx: Ctx) -> bool:
    wanted = (os.environ.get(SEED_REMOTE_ENV) or "").strip()
    return bool(wanted) and wanted in {ctx.prefix, ctx.hive}


def _hq_remote_failed(ctx: Ctx, phase: str, detail: str, *, cleanup: bool) -> None:
    from . import hive

    if cleanup:
        hive.cleanup_failed_bd_init(ctx.base)
    typer.echo(f"✗ beads: HQ remote bootstrap failed (phase: {phase}) — {detail}", err=True)
    typer.echo(
        "  Nothing was cloned over or deleted: the HQ declaration is unchanged and this "
        "checkout holds no partial store, so re-running onboarding is safe.",
        err=True,
    )
    raise typer.Exit(1)


def _bootstrap_from_hq_remote(ctx: Ctx, descriptor, env: dict) -> None:
    """Materialise the store from the HQ-declared remote instead of the Git origin.

    Populated remote: ``Engine.clone_remote`` (full history through ``bd bootstrap``). A clone
    failure — empty, missing, unauthorised or unreachable alike — stops here, names its phase and
    leaves nothing behind. Empty remote: only with ``BH_ONBOARD_SEED_REMOTE=<this hive>``, a
    fresh store is minted, registered and pushed; a remote that turns out to hold data rejects
    that push as a non-fast-forward (never forced)."""
    from . import dolt_remote, dolt_remote_credentials, engine, hive, replica_bootstrap

    target = dolt_remote.classify(descriptor.url)  # onboarding lands on server mode
    shown = f"{descriptor.name} → {target.redacted} ({target.family.value})"
    if not target.allows(dolt_remote.RemoteOp.CLONE):
        _hq_remote_failed(
            ctx, "preflight", f"{shown}: {target.error or target.capabilities.note}", cleanup=False
        )
    creds = dolt_remote_credentials.resolve(target, descriptor.credentials, ctx.cfg)
    if not creds.ok:
        _hq_remote_failed(ctx, "credentials", creds.missing, cleanup=False)
    eng = engine.get_engine(ctx.cfg)
    server_env = dict(env, BEADS_DOLT_SHARED_SERVER="1")
    if not _seed_requested(ctx):
        typer.echo(f"• beads: cloning full history from the HQ remote {shown}")
        scaffold = _internal_store_missing(ctx, descriptor)  # BEFORE the stamp writes metadata
        database = _stamp_clone_identity(ctx)
        _start_shared_server_for_clone(ctx)
        extra = {"tracked_scaffold": True} if scaffold else {}
        # bd's exclusive shared-Dolt gate within bd's own bounded window, bypassed for a
        # database that does not exist yet — never by stopping other hives' bd servers (bh-pjhwe).
        cloned = replica_bootstrap.run_through_gate(
            lambda attempt_env: eng.clone_remote(
                ctx.base, descriptor.url, env=attempt_env, extra_env=creds.env, **extra
            ),
            server_env,
            database,
            note=lambda line: typer.echo(line, err=True),
        )
        if cloned.returncode:
            tail = (getattr(cloned, "stderr", "") or "").strip().splitlines()
            reason = (tail[-1] if tail else f"exit {cloned.returncode}").replace(
                descriptor.url, target.redacted
            )
            _hq_remote_failed(
                ctx,
                "clone",
                f"{reason}. A failed clone is never treated as an empty remote; if this remote "
                f"is verified EMPTY, re-run with {SEED_REMOTE_ENV}={ctx.prefix or ctx.hive} to "
                "seed it from a fresh store",
                cleanup=True,
            )
        if scaffold:
            # The team's committed scaffolding stays authoritative: bd re-serialises
            # metadata.json (key order, project_id) and the engine's one-call hint touches
            # config.yaml, which would leave the tracked tree dirty. The database name needs no
            # `dolt_server_database` key here: a server-mode hive resolves it from the tracked
            # `dolt_database` (store_locator.server_database, grandfathered).
            hive.restore_tracked_beads(ctx.base)
        elif database:  # recorded, never re-derived (bh-g5ujg); bd's bootstrap drops the key
            store_locator.ensure_server_database_persisted(ctx.base, database)
        _exclude_clone_footprint(ctx)
        if descriptor.name != "origin":
            _register_hq_remote(ctx, eng, descriptor, target, creds, shown)
            bootstrap_origin = eng.get_remote(ctx.base, "origin")
            if bootstrap_origin and dolt_remote.same_remote(bootstrap_origin.url, descriptor.url):
                eng.remove_remote(ctx.base, "origin")
            _drop_code_origin_registration(ctx, eng, descriptor)
        return
    typer.echo(
        f"• beads: seeding the empty HQ remote {shown} from a fresh store ({SEED_REMOTE_ENV})"
    )
    bd_init = [
        "bd",
        "init",
        "--prefix",
        ctx.prefix,
        SHARED_SERVER_FLAG,
        "--skip-agents",
        "--skip-hooks",
        "--init-if-missing",
        # bd init auto-detects the Git origin and CLONES its refs/dolt/data when present, so a
        # bare init could "seed" the HQ remote with the code origin's (public or legacy) corpus
        # (bh-wy2ia). Naming the verified-empty descriptor URL makes bd consult it instead of
        # the origin: empty remote -> fresh mint, the origin ref is never read.
        "--remote",
        descriptor.url,
    ]
    if not ctx.furnish:
        bd_init.insert(4, "--setup-exclude")
    _run_bd_mint(bd_init + ["--non-interactive"], ctx, env=dict(env, **creds.env))
    if not ctx.furnish and hive._relocate_bd_gitignore(ctx.base):
        # Zero-footprint, as on the no-HQ mint path: bd's stray root .gitignore would leave the
        # checkout dirty, and a dirty checkout refuses `bh hive sync remotes --push`.
        typer.echo(
            "• beads: relocated bd's .gitignore block into .git/info/exclude (zero-footprint)"
        )
    _bypass_gh2455_dirty_config(ctx)
    # bd init wires the Git origin as `origin` when it can; a brand-new store has no history
    # to protect, and HQ policy outranks that probe, so the declared name is re-pointed.
    bd_mod.run(["config", "unset", "sync.remote"], ctx.base, capture=True)
    wired = eng.get_remote(ctx.base, descriptor.name)
    if wired is not None and not dolt_remote.same_remote(wired.url, descriptor.url):
        replaced = eng.replace_remote(
            ctx.base, descriptor.name, descriptor.url, extra_env=creds.env
        )
        if replaced.returncode:
            _hq_remote_failed(ctx, "register", f"{shown}: could not register", cleanup=True)
    else:
        _register_hq_remote(ctx, eng, descriptor, target, creds, shown)
    if descriptor.name != "origin":
        # `bd init --remote` registers the descriptor URL under bd's own name `origin`.
        bootstrap_origin = eng.get_remote(ctx.base, "origin")
        if bootstrap_origin and dolt_remote.same_remote(bootstrap_origin.url, descriptor.url):
            eng.remove_remote(ctx.base, "origin")
    _drop_code_origin_registration(ctx, eng, descriptor)
    pushed = eng.push_state(
        ctx.base,
        message="seed HQ-declared remote",
        remote=descriptor.name,
        extra_env=dict(creds.env),
    )
    if pushed.returncode:
        tail = (getattr(pushed, "stderr", "") or "").strip().splitlines()
        reason = (tail[-1] if tail else f"exit {pushed.returncode}").replace(
            descriptor.url, target.redacted
        )
        _hq_remote_failed(
            ctx,
            "seed-push",
            f"{reason}. A remote that already holds data rejects a seed; clone it instead",
            cleanup=True,
        )


def _exclude_clone_footprint(ctx: Ctx) -> None:
    """Keep a zero-footprint HQ clone zero-footprint. Unlike `bd init --setup-exclude`, the
    `bd bootstrap` clone leaves `.beads/` and bd's root gate lock untracked, so the checkout
    reads as dirty and `bh hive sync remotes --push` refuses it; exclude both locally, the same
    `.git/info/exclude` convention the mint path ends with."""
    from . import hive

    if ctx.furnish:
        return
    hive._ensure_stealth_exclude(ctx.base)
    hive._ensure_gate_lock_exclude(ctx.base)


def _drop_code_origin_registration(ctx: Ctx, eng, descriptor) -> None:
    """Remove bd's auto-wired ``origin`` Git registration from a HQ-managed internal store.

    `bd init` wires the checkout's Git origin as the Dolt remote ``origin`` when it can. When HQ
    declares a differently named remote for the internal store, that registration would let a
    bare `bd dolt push` publish the corpus on the code origin's refs/dolt/data (two-store ADR
    section 3: the internal remote is never git-origin), so it is dropped, for a one-store hive
    as well as a partitioned one (bh-wy2ia). A descriptor named ``origin`` is left alone."""
    from . import dolt_remote

    if descriptor.name == "origin":
        return
    wired = eng.get_remote(ctx.base, "origin")
    if wired is None or dolt_remote.classify(wired.url).family != dolt_remote.RemoteFamily.GIT:
        return
    removed = eng.remove_remote(ctx.base, "origin")
    if removed.returncode:
        _hq_remote_failed(
            ctx,
            "register",
            "could not remove bd's auto-wired `origin` (the code origin) from the internal store",
            cleanup=True,
        )
    typer.echo("• beads: dropped the code origin's auto-wired Dolt remote from the internal store")


def _stamp_clone_identity(ctx: Ctx) -> str | None:
    """Name the shared-server database the HQ clone lands in BEFORE `bd bootstrap` reads it.

    Without it `bd bootstrap` clones into bd's generic `beads` database, a name every hive on
    the shared server would claim (bh-g5ujg): the two-store clone this path replaced named it
    from the prefix (`bd init --prefix`), and hub hydration stamps the same identity for the
    same reason (bh-fnn3d). Returns the database, or None when the prefix cannot name one (the
    clone then keeps bd's own default)."""
    from . import hub_bulk

    recorded = store_locator._read_metadata(ctx.base)
    if recorded.get("dolt_mode") == "server" and recorded.get("dolt_database"):
        return str(recorded["dolt_database"])  # a checked-out scaffold names its own database
    database = store_locator.sanitize_database_name(ctx.prefix or "")
    if not database or database in hub_bulk.GENERIC_DATABASE_NAMES:
        return None
    beads = ctx.base / ".beads"
    beads.mkdir(exist_ok=True)
    path = beads / "metadata.json"
    current = store_locator._read_metadata(ctx.base)  # a tracked file keeps its other keys
    stamp = dict(current, dolt_database=database, dolt_mode="server")
    if stamp != current or not path.is_file():  # unchanged tracked metadata stays byte-identical
        userfile.write_text(path, json.dumps(stamp, indent=2, sort_keys=True) + "\n")
    return database


def _start_shared_server_for_clone(ctx: Ctx) -> None:
    """`bd bootstrap` never auto-starts the shared server (unlike the `bd init --shared-server`
    the two-store clone used to run), so a fresh host needs it started first — the same
    probe-then-start step hub hydration and `hq clone` take (bh-rz379). `bd dolt start` refuses
    to run outside a beads workspace, and a `.beads/` with a `config.yaml` is the least that
    counts: an empty one is written for the start and removed again, so the clone still lands
    in a store-less `.beads/` (a failed clone's cleanup removes the directory too)."""
    from . import hub

    beads = ctx.base / ".beads"
    config_path = beads / "config.yaml"
    created = not config_path.exists()
    beads.mkdir(exist_ok=True)
    config_path.touch()
    try:
        hub._ensure_shared_server_running(ctx.base)
    finally:
        if created and config_path.is_file() and not config_path.read_text().strip():
            config_path.unlink()


def _register_hq_remote(ctx: Ctx, eng, descriptor, target, creds, shown: str) -> None:
    added = eng.add_remote(ctx.base, descriptor.name, descriptor.url, extra_env=creds.env)
    if added.returncode:
        tail = (getattr(added, "stderr", "") or "").strip().splitlines()
        reason = (tail[-1] if tail else f"exit {added.returncode}").replace(
            descriptor.url, target.redacted
        )
        _hq_remote_failed(ctx, "register", f"{shown}: {reason}", cleanup=True)


def _bootstrap_adopted(ctx: Ctx, env: dict) -> None:
    """Bootstrap a clone from origin's `refs/dolt/data` into the hive's OWN shared-server
    database and verify it is the adopted store (`hive.adopt_existing`, bh-m2irb / bh-6csoa).

    The bootstrap itself is :func:`_bootstrap_from_origin` (bh-pjhwe): it names the database
    from the registered prefix before bd reads metadata, starts the shared server, passes bd's
    shared-Dolt gate and excludes the clone footprint. On top of it adoption refuses a prefix
    that names no per-hive database, and VERIFIES the store afterwards — the database it landed
    in, the project id the registration recorded and the prefix the store declares — so a
    mismatch fails the onboard loudly rather than reporting a hive ready that reads some other
    hive's beads. (bh-sfp9o.6: this used to run its own `bd bootstrap`; main's replica bootstrap
    superseded that sequence, and only the adoption checks remain here.)"""
    from . import hive

    _ensure_derived(ctx)
    database = store_locator.sanitize_database_name(ctx.prefix)
    if not database or database in store_identity.GENERIC_DATABASES:
        typer.echo(
            f"✗ beads: prefix '{ctx.prefix}' resolves to shared-server database "
            f"{database or '(nothing)'!r}, which is not a per-hive name — pass --prefix.",
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(f"• beads: adopting this hive's existing store '{database}' (hive.adopt_existing)")
    _bootstrap_from_origin(ctx, env)
    problem = _adopted_store_problem(ctx, database)
    if problem:
        hive.cleanup_failed_bd_init(ctx.base)
        typer.echo(f"✗ beads: {problem} — refusing to report this hive ready.", err=True)
        raise typer.Exit(1)
    config_yaml = ctx.base / ".beads" / "config.yaml"
    if not config_yaml.exists():
        # ATTACH case: `bd bootstrap` against a database already on this server ("Database
        # already exists. Nothing to do" — e.g. hydrated by the hub cache) writes no
        # config.yaml, and every later `bd config set` then refuses with "run 'bd init' first".
        # Seed the one key that keeps the checkout on the shared server without the env var.
        userfile.write_text(config_yaml, "dolt:\n    shared-server: true\n")


def _adopted_store_problem(ctx: Ctx, database: str) -> str:
    """Why the bootstrapped checkout is NOT the adopted identity, or "" when it is."""
    landed = store_locator.dolt_database(ctx.base, "")
    if landed != database:
        return f"bootstrap resolved database {landed!r}, not the hive's own {database!r}"
    server = store_locator.server_store_dir()
    if not (server / database).is_dir():
        return f"database {database!r} is not on the shared server at {server}"
    recorded = store_locator.project_id(ctx.base)
    if ctx.project_id and recorded and recorded != ctx.project_id:
        return (
            f"database {database!r} carries project id {recorded}, not the hive's own "
            f"{ctx.project_id} — another store already holds that name"
        )
    stored = bd_mod.store_prefix(ctx.base)
    if stored and stored != ctx.prefix:
        return f"database {database!r} declares prefix '{stored}', not '{ctx.prefix}'"
    return ""


def _ensure_server_mode_persisted(ctx: Ctx) -> None:
    """Constraint 1 — bh-areg.4's hardest-won lesson, restated for onboarding: `dolt_mode` MUST
    be persisted into `.beads/metadata.json` ITSELF, never left to a per-invocation activation
    (`--shared-server` / `BEADS_DOLT_SHARED_SERVER=1`) that a future bd invocation might not
    repeat — exactly the drift bd's own `main.go:warnSharedServerEmbeddedMismatch` documents,
    and the one `store_locator.is_embedded_mode()` (bh-areg.1) depends on never happening.

    Measured for this bead against a real bd binary: a FRESH (non-`--reinit-local`) `bd init
    --shared-server` and a FRESH `bd bootstrap` (with the env var active) both already persist
    `dolt_mode: "server"` correctly on their own — unlike `--reinit-local`, which is the one bd
    verifiably leaves stale (bh-areg.4's finding, `storage_migrate.py`'s module docstring). This
    still re-asserts it defensively rather than trusting that measurement to hold across bd
    versions forever: silently leaving a newly-minted hive on the wrong mode is exactly the
    outcome that resurrects bh-areg.1's silent-no-op-restore bug. Also (re-)persists
    `dolt.shared-server: true` in `.beads/config.yaml` — belt-and-suspenders durability so a
    later invocation never depends on the activating flag/env var being supplied again
    (mirrors `storage_migrate._persist_shared_server_config`)."""
    if store_locator.ensure_server_mode_persisted(ctx.base):
        # Defensive path only — not the measured common case (see docstring). Already written
        # by the shared helper; fix it visibly, never silently, matching
        # `_bypass_gh2455_dirty_config`'s own "state the mutation out loud" discipline.
        typer.echo(
            "⚠ beads: dolt_mode was not persisted by bd init/bootstrap — wrote "
            'dolt_mode="server" directly to .beads/metadata.json so a restore never trusts '
            "a stale mode.",
            err=True,
        )
    bd_mod.run(["config", "set", SHARED_SERVER_CONFIG_KEY, "true"], ctx.base)


# GH#2455 dirty-config bypass (bh-areg.2) — ONE named unit, removable without archaeology.
#
# "GH#2455" is bd's own INTERNAL numbering; it resolves to no public issue. The real, open,
# unpatched upstream reports are gastownhall/beads#4934 and #5111 — cite those, not GH#2455,
# in anything user-facing.
_GH2455_UPSTREAM = "gastownhall/beads#4934, #5111 (both open, unpatched)"


def _bypass_gh2455_dirty_config(ctx: Ctx) -> None:
    """Clear bd's own dirty-`config`-table bug after a FRESH, non-clone server-mode `bd init`.

    bd's own storage layer can leave a freshly-minted server-mode store's `config` table
    reported as ``modified`` by `dolt_status` immediately after init, with no bd-native
    command able to clear it — `bd dolt commit` prints "Committed." while the row stays dirty
    (verified empirically, bh-u562.1 Finding 7). The next `bd dolt pull` then refuses with a
    dirty-config guard. Verified NOT to occur via a clone-based path (`bd init --remote`, or
    `bd bootstrap`'s equivalent origin-sync) — see the callers' own comments for why only the
    two bare-``bd init`` branches of ``_act_bd_init`` call this.

    No-ops instantly and SILENTLY (never prints) when there is nothing to report: embedded
    mode (`bd sql` is unsupported there — bd's own error is the discriminator, not a fragile
    parsed "mode" string, which bh-u562.1 Findings 8/9 found inconsistent across bd's four
    engine modes) or a store whose `dolt_status` is already clean. Written before either
    bare-`bd init` branch of `_act_bd_init` defaulted to server mode (bh-areg.7), so this
    fires on the overwhelmingly common case now rather than staying dormant ahead of it —
    still correctly a no-op for an unmigrated EXISTING embedded hive, which never reaches
    this call at all (the idempotent `.beads`-exists skip returns first).

    NOT sanctioned bd behavior: `bd sql --help` itself warns that direct SQL access "bypasses
    the storage layer." When it DOES have something to clear, it says so out loud (stdout on
    success, stderr if the bypass itself fails to clear it) — never silent about the mutation
    itself, only silent when there is truly nothing to do. See
    docs/design/gh2455-dirty-config-bypass-adr.md for the full decision record.

    REMOVAL CONDITION, stated so this never needs archaeology: delete this function and both
    of its call sites in `_act_bd_init` the moment bh's required bd floor version ships a fix
    for gastownhall/beads#4934 or #5111 — i.e. once a bd-native `bd dolt commit`/`bd dolt add`
    clears the dirty `config` row on a fresh server-mode init without this SQL bypass.
    """
    probe = bd_mod.run(
        ["sql", "--json", "SELECT * FROM dolt_status"], ctx.base, capture=True, timeout=30
    )
    if getattr(probe, "returncode", 1) != 0:
        return  # embedded mode (`bd sql` unsupported), or nothing to probe yet — nothing to do
    if not _dolt_status_has_dirty_config(getattr(probe, "stdout", "")):
        return  # clean — nothing to report

    typer.echo(
        "⚠ beads: bd's own dirty-config bug left the fresh server-mode store's `config` table "
        f"showing modified (bd-internal 'GH#2455'; tracked upstream at {_GH2455_UPSTREAM}). "
        "Clearing it via bd's own documented — but NOT bd-sanctioned — SQL bypass so "
        "`bd dolt pull` doesn't refuse.",
        err=True,
    )
    bd_mod.run(["sql", "CALL DOLT_ADD('-A')"], ctx.base, capture=True, timeout=30)
    bd_mod.run(
        ["sql", "CALL DOLT_COMMIT('-m', 'chore: clear bd dirty-config state (bh-areg.2)')"],
        ctx.base,
        capture=True,
        timeout=30,
    )
    verify = bd_mod.run(
        ["sql", "--json", "SELECT * FROM dolt_status"], ctx.base, capture=True, timeout=30
    )
    still_dirty = getattr(verify, "returncode", 1) != 0 or _dolt_status_has_dirty_config(
        getattr(verify, "stdout", "")
    )
    if still_dirty:
        typer.echo(
            "✗ beads: the GH#2455 bypass did not clear the dirty config — `bd dolt pull` may "
            'still refuse. Inspect with `bd sql "SELECT * FROM dolt_status"`; see '
            "docs/design/gh2455-dirty-config-bypass-adr.md.",
            err=True,
        )
    else:
        typer.echo("✓ beads: cleared bd's dirty-config state (GH#2455) — dolt_status is clean.")


def _dolt_status_has_dirty_config(raw_stdout: str) -> bool:
    """True iff *raw_stdout* (a `bd sql --json "SELECT * FROM dolt_status"` result) reports the
    internal `config` table as modified. Never raises on an unexpected/empty shape — treats it
    as clean rather than guessing."""
    try:
        rows = json.loads(raw_stdout or "[]")
    except (json.JSONDecodeError, TypeError):
        return False
    if not isinstance(rows, list):
        return False
    return any(isinstance(r, dict) and r.get("table_name") == "config" for r in rows)


# bd's own defaults, all off: export.auto=false, export.git-add=false, export.interval=60s.
# Only `auto` differs from what we want — `git-add` is pinned explicitly anyway because "never
# tracked" is a hard requirement and an unpinned default is one upstream change away from
# staging the snapshot on every write. interval stays at bd's 60s: a full export of a
# 1.5k-issue hive measures ~2.6s, so a shorter window spends a large fraction of wall-clock
# re-dumping and blocks the write that triggered it (bh-ug5u).
_EXPORT_CONFIG = (("export.auto", "true"), ("export.git-add", "false"))


REPAIR_FOOTPRINT_ENV = "BH_ONBOARD_REPAIR_FOOTPRINT"


def _repair_footprint_opted_in() -> bool:
    """bh-h7o9c opt-in (default off): ``BH_ONBOARD_REPAIR_FOOTPRINT=1`` applies and commits the
    scaffolding repair when re-onboarding an already-registered furnished hive."""
    return os.environ.get(REPAIR_FOOTPRINT_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _footprint_report_only(ctx: Ctx) -> bool:
    """bh-h7o9c: True when this run must NOT mutate or commit tracked scaffolding.

    A furnished hive tracks ``.beads/config.yaml`` and friends, so re-onboarding an
    already-registered one (e.g. just to mint a second store) must not silently edit them and
    leave an unpushed commit on the live checkout. Fresh onboarding, a footprint declared this
    invocation (``--furnish`` / an installer flag) and the ``BH_ONBOARD_REPAIR_FOOTPRINT`` opt-in
    all keep the apply-and-commit behaviour."""
    return (
        bool(ctx.furnish)
        and getattr(ctx, "existing", None) is not None
        and not getattr(ctx, "furnish_explicit", False)
        and not _repair_footprint_opted_in()
    )


def _note_footprint_drift(ctx: Ctx, drift: str) -> None:
    """Report-only drift: a warning (exit stays 0, like every other advisory) naming the opt-in."""
    warning = (
        f"{drift} — not repaired on re-onboard; set {REPAIR_FOOTPRINT_ENV}=1 to apply and commit"
    )
    typer.echo(f"{_GLYPH_WARN} footprint: {warning}", err=True)
    if ctx.plan is not None:
        ctx.plan.warnings.append(f"footprint: {warning}")


def _report_export_drift(ctx: Ctx) -> None:
    """Read-only twin of the ``bd config set`` loop in `_configure_auto_export`."""
    drifted = []
    for key, value in _EXPORT_CONFIG:
        data = bd_mod.json(["config", "get", key], ctx.base)
        raw = data.get("value", data.get("effective")) if isinstance(data, dict) else None
        if str(raw).strip().lower() != value:
            drifted.append(f"{key}={value}")
    if drifted:
        _note_footprint_drift(ctx, f"beads config differs from the template ({', '.join(drifted)})")


def _configure_auto_export(ctx: Ctx) -> None:
    """Turn on bd's throttled JSONL auto-export so external consumers get a fresh
    ``.beads/issues.jsonl`` without spawning bd, and keep that file out of git.

    Runs on the already-initialized path too, which is what migrates the existing fleet — no new
    verb needed, `bh hive onboard` is already safe to re-run.

    NOTE ON FRESHNESS, because the name oversells it: bd exports *after write commands*,
    throttled by ``export.interval``. It is not a timer — an idle hive emits nothing, and the
    snapshot is at most one interval stale relative to the last WRITE, not relative to now. For
    push-based state see bh-jksq."""
    from . import hive

    if hive._jsonl_is_authoritative(ctx.base):
        return

    if _footprint_report_only(ctx):
        _report_export_drift(ctx)
        return

    for key, value in _EXPORT_CONFIG:
        res = bd_mod.run(["config", "set", key, value], ctx.base)
        if getattr(res, "returncode", 1) != 0:
            # Advisory: never fail an onboard over an optional interop nicety. A bd that
            # predates these keys still produces a working hive.
            typer.echo(f"• beads: could not set {key} (bd too old?) — auto-export left as-is")
            return
    typer.echo("✓ beads: auto-export on (issues.jsonl, throttled 60s, never git-added)")
    if ctx.furnish and hive._ensure_export_exclude(ctx.base):
        typer.echo("✓ beads: excluded .beads/*.jsonl from git (furnished hive)")


def _origin_has_dolt_data(ctx: Ctx) -> bool:
    """True when origin already carries beads state under refs/dolt/data — the fresh-clone /
    second-host case where `bd bootstrap` re-materializes the DB instead of a fresh init.

    Delegates to `storage_migrate.origin_has_dolt_data` — the ONE probe this module's own
    bootstrap branch below and `storage_migrate`'s migrate-storage mechanism selection
    (bh-oa225) both answer the same question from, so the two can never drift into two
    different answers to "does this hive's remote already carry Dolt history"."""
    return _probe_origin_has_dolt_data(ctx.cwd)


def _guard_beads_remote(ctx: Ctx) -> None:
    """`bd init` derives the Dolt `sync.remote` from git origin, so onboarding a repo we do NOT own
    would point our beads remote at THEIR upstream. Beads must live on a repo we own or nowhere
    (bh-dhl6): unless push access is confirmed (viewerPermission ADMIN/WRITE/MAINTAIN), unset the
    remote. Fail-closed — denied and unknown (gh absent / non-github / probe error) both leave the
    remote unset; an unknown hive only gets here when the operator opted in (bh-9eua2)."""
    if ctx.local_only:
        _unset_beads_remote_local_only(ctx)
        return
    if _push_access(ctx).state == registry.PUSH_CONFIRMED:
        return
    res = bd_mod.run(["config", "unset", "sync.remote"], ctx.base, capture=True)
    if getattr(res, "returncode", 0) == 0:
        typer.echo(
            "• beads remote: unset sync.remote — no confirmed push access to "
            f"{ctx.org}/{ctx.repo}; beads stay local (bh-dhl6)."
        )


def _unset_beads_remote_local_only(ctx: Ctx) -> None:
    """``--local-only``: unset ``sync.remote`` whatever the push access (bh-sj2bf)."""
    res = bd_mod.run(["config", "unset", "sync.remote"], ctx.base, capture=True)
    if getattr(res, "returncode", 0) == 0:
        typer.echo("• beads remote: unset sync.remote — --local-only; beads stay on this host.")


def _act_publish(ctx: Ctx) -> None:
    """Publish the bead database to the hive's remote BEFORE fleet registration (bh-buaij).

    A zero-footprint onboard used to register the hive in ``managed_repos`` while its remote
    still had no ``refs/dolt/data``: no other host could create a replica, and because
    hives-ready requires every registered hive's replica, other executors' claims were fenced.
    So when the store has a beads remote (``sync.remote`` — kept only with confirmed push
    access, see ``_guard_beads_remote``) and origin does not yet carry ``refs/dolt/data``, push
    through the managed remote sync's own push leg (``sync_remote._push_dolt_state`` →
    ``Engine.push_state``, which reserves the remote fence) before ``register`` runs.

    Not applicable (returns quietly): an external hive (pull-only contribution policy, never
    published), an HQ-declared remote or partitioned stores (``_bootstrap_from_hq_remote``
    already clones a populated remote or seed-pushes an empty one, failing closed), a store
    with no beads remote (local by design), or a remote that already carries the data.

    A failed publish on a NEW registration exits before ``register``: the hive is never
    registered fleet-wide unpublished. The local store is kept, so a re-run takes the
    already-initialized path and retries the publish. On an already-registered hive (no
    re-registration this run) a failure is a warning, since there is no registration to hold."""
    from . import sync_remote

    _ensure_derived(ctx)
    if ctx.kind == "external" or _hq_remote_descriptor(ctx) is not None:
        return
    if _partitioned_entry(ctx) is not None:
        return
    if ctx.local_only:
        # bh-sj2bf: an explicit local-only hive is never published; an already-initialized
        # store may still carry its remote (the fresh-store guard did not run on it).
        if bd_mod.sync_remote(ctx.base):
            _unset_beads_remote_local_only(ctx)
        return
    if not bd_mod.sync_remote(ctx.base):
        return
    if _origin_has_dolt_data(ctx):
        typer.echo(f"{_GLYPH_INFO} beads: remote already carries refs/dolt/data — published")
        return
    typer.echo(f"{_GLYPH_INFO} beads: publishing the bead database before registration")
    ok, reason = sync_remote._push_dolt_state(ctx.cfg, ctx.base)
    if ok:
        typer.echo(f"{_GLYPH_OK} beads: published refs/dolt/data")
        if ctx.plan is not None:
            ctx.plan.published = True
        return
    for line in (reason or "").splitlines():
        typer.echo(f"    - {line}", err=True)
    if not ctx.reconfigure:
        warning = (
            "could not publish the bead database (refs/dolt/data) — other hosts cannot "
            "replicate this hive until `bh hive sync remotes --push` succeeds"
        )
        typer.echo(f"{_GLYPH_WARN} {warning}", err=True)
        if ctx.plan is not None:
            ctx.plan.warnings.append(warning)
        return
    typer.echo(
        f"{_GLYPH_FAIL} beads: publishing the bead database failed — the hive was NOT "
        "registered fleet-wide (an unpublished hive fences other hosts' replicas). The local "
        "store is kept; fix the push and re-run onboarding.",
        err=True,
    )
    raise typer.Exit(1)


def _act_register(ctx: Ctx) -> None:
    from . import host

    if ctx.reconfigure:
        reason = _local_only_reason(ctx)
        marker = {"owner_host": host.host_id_or_none() or "", "reason": reason} if reason else None
        from . import fleet_reader_guard

        fleet_reader_guard.guard_new_project_id(
            config.load(), ctx.provider, ctx.org, ctx.repo, ctx.prefix, ctx.project_id
        )
        registry.register(
            ctx.provider,
            ctx.org,
            ctx.repo,
            ctx.prefix,
            ctx.kind,
            ctx.upstream,
            furnish="full" if ctx.furnish else "none",
            # Contribution-plane marker (bh-uxam.1): today always "pull" — upstream is a read
            # rail only (worktree.push_branch refuses it); nothing yet consumes it for a PR.
            contribution="pull" if ctx.kind == "external" else "",
            project_id=ctx.project_id,
            local_only=marker,
        )
        if ctx.plan is not None:
            ctx.plan.registered = True
        if reason:
            _note_local_only(ctx, reason)
    else:
        typer.echo(
            f"ℹ hive already configured: prefix '{ctx.prefix}' (kind={ctx.kind})"
            + (f", upstream {ctx.upstream}" if ctx.upstream else "")
            + " — settings preserved (use --force to re-register, or --prefix <p> --yes "
            "to change just the prefix).",
            err=True,
        )


def _note_local_only(ctx: Ctx, reason: str) -> None:
    """Surface a local-only registration in text and in the plan's warnings (R7 Q7: no JSON
    property in this version)."""
    tail = (
        "external hives are never replicated"
        if reason == registry.LOCAL_ONLY_EXTERNAL
        else f"run `{config.BINARY_ALIAS} hive replicate {ctx.prefix}` once it has push access"
    )
    warning = (
        f"registered {ctx.org}/{ctx.repo} as local-only to this host (reason: {reason}) — its "
        f"bead database is not published and other hosts skip it; {tail}"
    )
    typer.echo(f"{_GLYPH_WARN} {warning}", err=True)
    if ctx.plan is not None:
        ctx.plan.local_only = reason
        ctx.plan.warnings.append(warning)


def _act_node_id(ctx: Ctx) -> None:
    """Set this HOST's bd `node_id` (bh-y85rj) if absent — never overwrites an existing value.

    Per-host, not per-hive (bd's own `bd reclaim --help`: every client of the same
    `dolt.shared-server = true` sql-server is ONE replica and must share one node_id), so this
    writes `~/.config/bd/config.yaml` via `bd config set node_id <host_id>`, reusing
    `host.host_id()` — the stable per-host identity `bh config init` already mints once and
    never regenerates — rather than inventing a second per-host name. Idempotent: an existing
    value (this host's own, or one an operator set by hand) is left exactly as it is.

    `host.host_id()` raises when `host.yaml` hasn't been minted yet (`bh config init` never
    ran) — never fatal to onboarding itself, just skipped; `bh doctor`/`bh hive repair
    --node-id` cover it once the host identity exists."""
    from . import bd, host

    current = bd.json(["config", "get", "node_id"], ctx.base)
    if isinstance(current, dict) and str(current.get("value") or "").strip():
        return
    try:
        node_id = host.host_id()
    except FileNotFoundError:
        return
    res = bd.run(["config", "set", "node_id", node_id], ctx.base)
    if res.returncode == 0:
        typer.echo(f"• beads: set this host's node_id ({node_id})")


def _act_beads_role(ctx: Ctx) -> None:
    """Set `beads.role` (git config) from the hive's registry `kind` (bh-f3blt) if absent.

    `hive_repair.expected_role` is the ONE kind->role mapping — this, `bh doctor`'s beads_role
    section, and `bh hive repair --role` all call it rather than re-deriving it separately. An
    existing value that already matches is left alone; a MISMATCH is reported (never silently
    overwritten — see the module's own acceptance bar) with the exact repair command."""
    from . import bd, config, hive_repair

    current = bd.json(["config", "get", "beads.role"], ctx.base, pin_process_cwd=True)
    actual = str((current or {}).get("value") or "").strip() if isinstance(current, dict) else ""
    target = hive_repair.expected_role(ctx.kind)
    if not actual:
        res = bd.run(["config", "set", "beads.role", target], ctx.base, pin_process_cwd=True)
        if res.returncode == 0:
            typer.echo(f"• beads: set beads.role={target} (kind={ctx.kind})")
        return
    if actual != target:
        typer.echo(
            f"⚠ beads.role='{actual}' disagrees with kind={ctx.kind} (expected '{target}') — "
            f"left unchanged; run `{config.BINARY_ALIAS} hive repair --hive {ctx.hive} --role "
            "--yes` to fix"
        )


def _act_beads_routing(ctx: Ctx) -> None:
    """Declare bd's routing as explicit (bh-5lpl9.1) when `work.beads.explicit_routing` is on.

    Sets `routing.mode: explicit` and `routing.default: .` in the hive's `.beads/config.yaml`
    when UNSET, so bd's actor-based `auto` heuristic is never the operative rule — bh routes by
    subject and visibility instead (docs/design/beads-methodology-divergence-adr.md). An
    existing differing value is reported, never overwritten — changing it is an explicit
    operator act (`bh -r <hive> bd config set <key> <value>`). `hive_repair.EXPECTED_ROUTING`
    is the one expected-value table. Off by default: with the key unset this step does
    nothing at all."""
    from . import config, hive_repair

    entry = registry.find_entry(ctx.cfg, ctx.provider, ctx.org, ctx.repo) if ctx.cfg else None
    if not config.beads_explicit_routing(ctx.cfg, entry):
        return
    current = hive_repair.read_routing(Path(ctx.base))
    if current is None:
        return
    plan = hive_repair.RoutingPlan(entry=entry or {}, cwd=Path(ctx.base), current=current)
    try:
        changes = hive_repair.apply_routing(plan, "", overwrite=False)
    except hive_repair.RepairError as e:
        typer.echo(f"⚠ beads: {e}")
        return
    for change in changes:
        typer.echo(f"• beads: set {change}")
    for key, value in plan.drift.items():
        if value:
            typer.echo(
                f"⚠ {key}='{value}' is not '{hive_repair.EXPECTED_ROUTING[key]}' — left "
                f"unchanged; run `{config.BINARY_ALIAS} -r {ctx.hive} bd config set {key} "
                f"{hive_repair.EXPECTED_ROUTING[key]}` to fix"
            )


def _installer(name: str, run_it):
    """Wrap an installer body so it records itself in plan.installers_run when it runs."""

    def action(ctx: Ctx) -> None:
        run_it(ctx)
        if ctx.plan is not None:
            ctx.plan.installers_run.append(name)

    return action


def _do_claude(ctx: Ctx) -> None:
    from . import config, hive

    # Local, idempotent steps first — they must land even when the plugin install
    # below aborts mid-run, so an interrupted --claude phase
    # leaves nothing unreachable and a re-run only has the fallible step left.
    hive._install_claude_settings(ctx.base)
    # bh-n0m7n: --global swaps WHICH grant gets written (whole worktrees_root() in the global
    # ~/.claude/settings.json vs this hive's own subtree in the project-local
    # settings.local.json) — everything else --claude installs is unaffected.
    if ctx.global_grant:
        hive._install_global_sandbox_grant(ctx.cfg)
    else:
        hive._install_sandbox_grant(ctx.cfg, ctx.provider, ctx.org, ctx.repo, ctx.base)
    hive._ensure_agf_hint(ctx.base / "CLAUDE.md", ctx.force, "--claude")
    source = config.claude_source(ctx.cfg)
    if source == "plugin":
        # Fallible last: shells out to the external `claude` CLI. Fenced warn-and-continue
        # (same guard as _do_observaloop / _plugin_step): harness setup never blocks repo
        # commissioning — on failure print the manual recovery, keep onboarding, exit 0.
        try:
            hive._install_plugin_claude(ctx.cfg)
        except Exception as exc:  # noqa: BLE001 - defensive fence: never aborts onboard
            warning = (
                f"--claude: plugin install failed ({exc}); recover manually with "
                f"`claude plugin marketplace add {config.REMOTE_MARKETPLACE} && "
                f"claude plugin install bh@beadhive --scope user`"
            )
            typer.echo(f"• {warning} — onboarding continues.", err=True)
            plan = getattr(ctx, "plan", None)
            if plan is not None:
                plan.warnings.append(warning)
    else:
        # legacy copy mode — copy agent files into .claude/agents/
        hive._install_agents_claude(ctx.force, ctx.base)


def _do_agents(ctx: Ctx) -> None:
    from . import hive

    hive._ensure_agf_hint(ctx.base / "AGENTS.md", ctx.force, "--agents")


def _do_codex(ctx: Ctx) -> None:
    from . import hive

    # bh-n0m7n: same --global swap as --claude above.
    if ctx.global_grant:
        hive._install_global_codex_sandbox_grant(ctx.cfg)
    else:
        hive._install_codex_sandbox_grant(ctx.cfg, ctx.provider, ctx.org, ctx.repo, ctx.base)


def _do_opencode(ctx: Ctx) -> None:
    from . import hive

    hive._install_opencode_config(ctx.base)
    hive._install_agents_opencode(ctx.force, ctx.base)
    hive._install_skills_opencode(ctx.force)
    hive._install_bd_steer_opencode(ctx.force, ctx.base)
    # OpenCode reads AGENTS.md natively (Codex/others too) — write the AGF hint stanza
    # regardless of --agents, mirroring --claude's own CLAUDE.md hint.
    hive._ensure_agf_hint(ctx.base / "AGENTS.md", ctx.force, "--opencode")


def _do_skills(ctx: Ctx) -> None:
    from . import config, hive

    # In plugin mode with --claude, skills come from the agf plugin — never write a local copy.
    # This guard is belt-and-suspenders: the CLI already rejects --claude --skills in plugin mode.
    if ctx.claude and config.claude_source(ctx.cfg) == "plugin":
        typer.echo(
            "• --skills: skipped — plugin mode vends skills via the agf plugin (no local copy)",
            err=True,
        )
        return
    hive._install_skills(ctx.force, ctx.base)
    if ctx.claude:
        hive._link_skills_claude(ctx.force, ctx.base)


def _do_observaloop(ctx: Ctx) -> None:
    from . import hive

    # Best-effort, fully isolated: an unexpected failure anywhere in the observaloop wiring must
    # never abort onboarding (matches hive.init's fence).
    try:
        hive._install_observaloop(ctx.cfg, {"prefix": ctx.prefix})
    except Exception as exc:  # pragma: no cover - defensive: wrappers never raise
        typer.echo(f"• --observaloop: skipped ({exc}) — onboarding continues.", err=True)


def _plugin_step(p) -> Step:
    """A generic typed lifecycle participant — fenced warn-and-continue,
    recording ``plan.installers_run`` on success (mirrors ``_do_observaloop``'s fence).

    Enabled when the plugin was forced on via ``--plugin <name>`` (``ctx.plugins``) OR the
    plugin's own ``enabled(cfg, entry)`` predicate is true.  A consent-only installer sets
    ``onboard_requires_opt_in`` so runtime availability can never trigger code installation."""

    def action(ctx: Ctx) -> None:
        report = p.deliver(ctx)
        if not report.deliveries:
            return
        if not _plugins.delivery_succeeded(report):
            error = report.deliveries[-1].attempts[-1].error
            typer.echo(
                f"• plugin {p.plugin_id}: skipped ({error}) — onboarding continues.", err=True
            )
            return
        if ctx.plan is not None:
            ctx.plan.installers_run.append(f"plugin-{p.plugin_id}")

    return Step(
        f"plugin-{p.plugin_id}",
        f"plugin {p.plugin_id}",
        action,
        requires=["register"],
        mutates=True,
        enabled=lambda c: p.enabled(forced=p.plugin_id in c.plugins),
    )


def _act_footprint(ctx: Ctx) -> None:
    """Settle the hive's declared footprint (see hive.py's convention note).

    Furnished hives (declared, ownership-gated): un-stealth .beads/ and commit the scaffolding
    so a green onboard ends with a clean survey row. Runs last (after hub-sync) so the
    exported .beads/*.jsonl stays local; re-runs amend an unpushed scaffold
    commit or use the distinct repair subject — never duplicate identically-titled commits.
    Zero-footprint hives (the default; every external hive): ensure .beads/ stays
    stealth-excluded and commit NOTHING — onboarding leaves no trace in the repo."""
    from . import hive

    _ensure_derived(ctx)
    # A distinct `upstream` remote makes this external regardless of the classified kind —
    # committing .beads/ + agent config onto it would pollute a repo with an external
    # upstream (bh-djx2); _ensure_derived already downgraded/refused furnish for it.
    if not ctx.furnish:
        if hive._ensure_stealth_exclude(ctx.base):
            typer.echo("✓ footprint: .beads/ stealth-excluded (zero-footprint)")
        typer.echo("• footprint: zero — nothing tracked, nothing committed")
        return
    if _footprint_report_only(ctx):
        dirty = hive._scaffold_drift(ctx.base)
        if dirty:
            _note_footprint_drift(ctx, f"tracked scaffolding has uncommitted changes ({dirty})")
        else:
            typer.echo("• footprint: report-only on re-onboard — no tracked scaffolding drift")
        return
    if hive._remove_stealth_exclude(ctx.base):
        typer.echo("✓ footprint: removed .beads/ stealth exclusion (furnished hive)")
    hive._ensure_export_exclude(ctx.base)
    try:
        if hive._untrack_export_jsonl(ctx.base):
            typer.echo("✓ footprint: removed tracked .beads JSONL exports from the index")
    except RuntimeError as exc:
        typer.echo(f"✗ footprint: {exc}", err=True)
        raise typer.Exit(1) from exc
    if hive._commit_scaffolding(ctx.base):
        typer.echo("✓ footprint: committed hive scaffolding")
    else:
        typer.echo("• footprint: nothing to commit — hive already clean")


def _act_hq_parent(ctx: Ctx) -> None:
    """Surface the escalation parent (kind=hq). Never fails the onboard or creates an HQ.

    With no HQ configured, none is needed (bh-73dtoo): information only. A configured HQ that
    is not on this machine is warned about (bh-ufne)."""
    from . import config

    if registry.hive_of_kind(ctx.cfg, registry.HQ_KIND) is not None:
        return
    if not config.hq_configured(ctx.cfg):
        typer.echo("• escalation parent: no HQ — none is needed on one machine")
        return
    what, run = config.hq_recovery(ctx.cfg)
    warning = f"{what}; run {run}"
    typer.echo(f"{_GLYPH_WARN} {warning} — onboarding continues.", err=True)
    if ctx.plan is not None:
        ctx.plan.warnings.append(warning)


def _act_hub_sync(ctx: Ctx) -> None:
    """Split per bh-d5jhc.1: the TRIGGERING hive's own export/`bd repo add` stays synchronous —
    `footprint` (below) depends on it landing before a furnished hive's scaffold commit — but
    the fleet-wide `bd repo sync` aggregation walk (every OTHER registered hive) moves off the
    interactive path by default. ``ctx.hub_sync``: ``True`` (explicit ``--hub-sync``) waits for
    the full `hub.sync()` synchronously, matching the pre-bh-d5jhc.1 behavior; ``None`` (default,
    unset) backgrounds the fleet walk (`hub.sync_background`, a best-effort daemon thread —
    mirrors `metadata._spawn_reload`); ``False`` (`hive init`, or explicit ``--no-hub-sync``)
    never reaches here — the step is disabled entirely (see ``enabled=`` below)."""
    from . import hub

    if ctx.hub_sync is True:
        hub.sync()
        if ctx.plan is not None:
            ctx.plan.hub_synced = True
        return
    ok = hub.sync_one(ctx.prefix, ctx.target)
    if ctx.plan is not None:
        ctx.plan.hub_synced = ok
    hub.sync_background(ctx.cfg)


def build_steps(ctx: Ctx) -> list[Step]:
    """The concrete onboarding DAG.

    Edges: resolve→clone→identity→{classify,worktree-clean}; classify→prefix;
    {prefix,worktree-clean}→bd-init→publish→register; register→{installers}；
    {register,installers}→hub-sync. Clone is the preflight/acquire step; hub-sync runs last
    and only when ``ctx.hub_sync is not False`` (onboard defaults to deferred; plain init passes
    ``False`` and skips it). dirty-tree/on-default-branch apply only to an existing folder we
    did NOT just clone."""
    repo_present = lambda c: c.target_exists  # noqa: E731
    # dirty/branch only make sense for an existing git repo we did NOT just clone.
    unclean_applies = lambda c: (  # noqa: E731
        c.target_exists and not c.cloned and (c.base / ".git").exists()
    )

    resolve = Step(
        "resolve",
        "resolve triplet",
        _noop,
        checks=[
            Check("valid-triplet", "valid triplet", False, _chk_valid_triplet),
            # bh-sj2bf R6: before clone/bd-init, so a refused onboard creates no database.
            Check(
                LOCAL_ONLY_OWNER_CHECK_ID,
                "hive is local-only to its owning host",
                False,
                _chk_local_only_owner,
            ),
            Check(
                "local-only-first-onboard",
                "--local-only needs a first onboard",
                False,
                _chk_local_only_first_onboard,
                applies=lambda c: c.local_only,
            ),
        ],
    )
    clone = Step(
        "clone",
        "clone if absent",
        _act_clone,
        requires=["resolve"],
        mutates=True,
        preflight=True,
        enabled=lambda c: not c.target_exists,
        checks=[
            # --kind external derives what to clone from the triplet itself (`gh repo fork`) —
            # no --clone-url needed.
            Check(
                "clone-url-present",
                "clone url present",
                False,
                _chk_clone_url_present,
                applies=lambda c: c.kind != "external",
            ),
            Check("clone-url-reachable", "clone url reachable", True, _chk_clone_url_reachable),
            Check("parent-writable", "parent writable", False, _chk_parent_writable),
        ],
    )
    identity = Step(
        "identity",
        "workspace identity",
        _noop,
        requires=["clone"],
        checks=[
            Check(
                "under-git-workspace",
                "under $GIT_WORKSPACE",
                False,
                _chk_under_git_workspace,
                applies=repo_present,
            )
        ],
    )
    classify = Step(
        "classify",
        "classify hive",
        _noop,
        requires=["identity"],
        # fresh/--force only — evaluated at plan time, so gate on a direct registry lookup
        # rather than the derived ctx.existing (which _ensure_derived sets later, during checks).
        enabled=lambda c: registry.find_entry(c.cfg, c.provider, c.org, c.repo) is None or c.force,
        checks=[
            Check("not-excluded", "not excluded", False, _chk_not_excluded),
            Check("fork-needs-yes", "fork needs --yes", False, _chk_fork_needs_yes),
        ],
    )
    prefix = Step(
        "prefix",
        "derive prefix",
        _noop,
        requires=["classify"],
        checks=[
            Check("prefix-policy", "prefix policy", False, _chk_prefix_policy),
            Check(
                "prefix-change-needs-yes",
                "prefix change needs --yes",
                False,
                _chk_prefix_change_needs_yes,
            ),
        ],
    )
    worktree_clean = Step(
        "worktree-clean",
        "working tree clean",
        _noop,
        requires=["identity"],
        checks=[
            Check("dirty-tree", "dirty tree", True, _chk_dirty_tree, applies=unclean_applies),
            # Not overridable: skipping it would revert or delete the files it names. Listed
            # only when it refuses, so a clean onboard prints what it always did.
            Check(
                _BEADS_CHECK_ID,
                ".beads changes",
                False,
                _chk_beads_committed,
                applies=lambda c: unclean_applies(c) and bool(_uncommitted_beads(c)),
            ),
            Check(
                "on-default-branch",
                "on default branch",
                True,
                _chk_on_default_branch,
                applies=unclean_applies,
            ),
        ],
    )
    bd_init = Step(
        "bd-init",
        "bd init",
        _act_bd_init,
        requires=["prefix", "worktree-clean"],
        mutates=True,
        checks=[
            Check(
                "external-no-furnish",
                "external hives are never furnished",
                False,
                _chk_external_no_furnish,
            ),
            Check(
                PUSH_ACCESS_CHECK_ID,
                "push access confirmed or denied",
                True,
                _chk_push_access_known,
                applies=_push_access_applies,
            ),
            Check(
                "furnish-needs-ownership",
                "furnish needs push access",
                False,
                _chk_furnish_needs_ownership,
            ),
            # bh-sj2bf: a local-only registration names its owner and must be readable by
            # every frame before it is written (rollout floor) — neither is overridable.
            Check(
                "local-only-host-id",
                "local-only owner host_id readable",
                False,
                _chk_local_only_host_id,
                applies=_will_be_local_only,
            ),
            Check(
                "local-only-readers",
                "every frame can read local_only",
                False,
                _chk_local_only_readers,
                applies=_will_be_local_only,
            ),
        ],
    )
    # bh-buaij: publish BEFORE register — a hive registered fleet-wide with no refs/dolt/data
    # on its remote cannot be replicated, and hives-ready then fences every other executor.
    publish = Step(
        "publish", "publish bead database", _act_publish, requires=["bd-init"], mutates=True
    )
    register = Step("register", "register hive", _act_register, requires=["publish"], mutates=True)

    # NO prepush-hook step (bh-smcj). Onboard used to furnish the pre-push fence hook here,
    # which made bh install a hook file as a side effect of onboarding — the thing
    # docs/design/hooks-as-functionality-adr.md forbids. Current bd suppresses transport hooks,
    # so this shim is compatibility/diagnostic tooling rather than enforcement. Managed pushes
    # reserve the remote fence in Engine.push_state. Operators who want the shim run
    # `bh hive hook install` explicitly.

    installers = [
        Step(
            "claude",
            "install .claude",
            _installer("claude", _do_claude),
            requires=["register"],
            mutates=True,
            enabled=lambda c: c.claude,
        ),
        Step(
            "agents",
            "install AGENTS hint",
            _installer("agents", _do_agents),
            requires=["register"],
            mutates=True,
            enabled=lambda c: c.agents,
        ),
        Step(
            "skills",
            "install skills",
            _installer("skills", _do_skills),
            requires=["register"],
            mutates=True,
            enabled=lambda c: c.skills,
        ),
        Step(
            "opencode",
            "install opencode furnishing",
            _installer("opencode", _do_opencode),
            requires=["register"],
            mutates=True,
            enabled=lambda c: c.opencode,
        ),
        Step(
            "codex",
            "install .codex sandbox grant",
            _installer("codex", _do_codex),
            requires=["register"],
            mutates=True,
            enabled=lambda c: c.codex,
        ),
        Step(
            "observaloop",
            "install observaloop",
            _installer("observaloop", _do_observaloop),
            requires=["register"],
            mutates=True,
            enabled=lambda c: c.observaloop,
        ),
    ]
    hub_sync = Step(
        "hub-sync",
        "sync hub",
        _act_hub_sync,
        requires=["register", *[s.id for s in installers]],
        mutates=True,
        enabled=lambda c: c.hub_sync is not False,
    )
    # Last on purpose: hub-sync exports .beads/issues.jsonl into the hive (synchronously, even
    # under the default deferred mode — bh-d5jhc.1). The furnished footprint excludes that
    # derived file before committing. When hub-sync is disabled (plain init, or explicit
    # --no-hub-sync) the edge is ignored by the topo sort, so footprint still runs after
    # register + installers.
    footprint = Step(
        "footprint",
        "settle declared footprint",
        _act_footprint,
        requires=["register", *[s.id for s in installers], "hub-sync"],
        mutates=True,
    )

    # Escalation-parent surfacing: read-only, information only — runs even under
    # --dry-run (assessment action), never fails the onboard, never auto-creates the HQ.
    hq_parent = Step("hq-parent", "escalation parent (HQ)", _act_hq_parent, requires=["register"])

    # bh-y85rj / bh-f3blt: two more config-drift gates set at onboard time, same shape as the
    # prefix reconciliation above — set-if-absent, never overwrite, `bh doctor`/`hive repair`
    # cover the backfill for hives onboarded before this existed.
    node_id = Step("node-id", "set host node_id", _act_node_id, requires=["register"], mutates=True)
    beads_role = Step(
        "beads-role", "set beads.role", _act_beads_role, requires=["register"], mutates=True
    )
    beads_routing = Step(
        "beads-routing",
        "declare bd routing explicit",
        _act_beads_routing,
        requires=["register"],
        mutates=True,
    )

    # Generic plugin steps: one per registered plugin that declares an on_onboard hook. When
    # the registry is empty, no plugin step is built (integrations are not hardcoded here).
    plugin_entry = (
        registry.find_entry(ctx.cfg, ctx.provider, ctx.org, ctx.repo)
        if ctx.cfg is not None
        else None
    )
    plugin_composition = _plugins.action_composition(
        ctx.cfg,
        plugin_entry,
        force_enabled=frozenset(ctx.plugins),
    )
    plugin_steps = [
        _plugin_step(participant)
        for participant in _plugins.onboard_participants(plugin_composition)
    ]

    return [
        resolve,
        clone,
        identity,
        classify,
        prefix,
        worktree_clean,
        bd_init,
        publish,
        register,
        node_id,
        beads_role,
        beads_routing,
        *installers,
        *plugin_steps,
        hq_parent,
        hub_sync,
        footprint,
    ]
