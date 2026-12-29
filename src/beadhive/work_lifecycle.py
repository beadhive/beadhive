"""Top-level adapter selecting the ``beadhive_core`` lifecycle handlers (bh-sy36q.1).

The one composition seam for ``bh work assign`` / ``claim`` / ``resume`` / ``abandon``, the
bead-state half of ``bh work submit`` (the claim-holder admission read and the ``review=pending``
transition), and the claim/release/provision steps `bh work next`'s CLI-compatibility loop
shares. It resolves the shell-owned inputs (config, hive, actor), supplies the core's ports over
the named routes, and renders the core's streamed output. The policy — guards, claim
verification, release-on-failed-provisioning, abandon's re-read — lives in
:mod:`beadhive_core.lifecycle`.

Route selection (same pre-execution rule as :mod:`beadhive.work_queue`, bh-l5sxi.2): the
api-ready ``work.issue.get`` / ``work.issue.update`` rows are served over the hive's one
supervised Beads service (``bh host beads``) when a verified session with
``LIFECYCLE_CAPABILITIES`` can be opened. When it cannot — no service running, an embedded-Dolt
hive that Beads 1.3 cannot serve, a missing capability — the route is selected as the ``bd``
compatibility read/assign BEFORE the first Beads operation of the command, never as a retry after
an API call failed. These verbs are the recovery path for stalled work (``abandon``) and the
first step of every developer loop (``claim``), so they must not fail closed on hives the API
cannot serve. The ``work.lease.*``, ``work.state.*`` and ``work.gate.*`` rows are
``cli-compatibility`` in the matrix and always take their named ``bd`` route here. Every ``bd``
route (``CliIssues``, ``CliLeases``, ``CliStateReads``, ``CliStateOperations``,
``CliGateOperations``) lives in the ``beadhive-bd-cli`` library package, resolved lazily by name
through :mod:`beadhive.bd_cli` (bh-o3xuf).

Worktree, identity, claim-record and state-sync effects are the supplied capabilities of
:class:`ShellWorkspace`; worktree mechanics go through ``worktree.ensure`` / ``worktree.remove``,
which bind the selected ``worktrees.manager`` (``beadhive-worktrees``, bh-055ot). They are
reached through the ``beadhive.work`` facade at call time so its historical patch seams stay
live. ``beadhive_core`` is resolved lazily by name — ``src/beadhive`` never imports a workspace
package statically (``scripts/check_package_imports.py``).
"""

from __future__ import annotations

import functools
import importlib
import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from typing import Any

import typer

from . import bd_cli, beads_routing, host_beads, log, otel
from .config_consumer_ports import work_settings as config
from .modules.work.application import predispatch
from .modules.work.domain import agent_admission

_CORE_MODULE = "beadhive_core"


def _core() -> Any:
    return importlib.import_module(_CORE_MODULE)


def _work() -> Any:
    """The ``beadhive.work`` facade, resolved at call time (it imports this module)."""
    return importlib.import_module("beadhive.work")


# ---- route selection -------------------------------------------------------------------------


class TelemetryRoutingObserver:
    def selected(self, name: str, kind: str) -> None:
        log.get_logger("beadhive.work").info("route_selected", operation=name, route=kind)


def hive_session(main: Path, entry: Any) -> Any:
    """An unopened session for this cohort's ``LIFECYCLE_CAPABILITIES`` — see
    :func:`beadhive.beads_routing.hive_session` (the one composition decision, including the
    ``work.beads.route`` cli route)."""
    return beads_routing.hive_session(main, entry, _core().LIFECYCLE_CAPABILITIES)


#: The session seam: ``(main, entry)`` -> an unopened ``BeadsSession``. Tests substitute a
#: transport-fixture session here; production resolves the hive's supervised service.
session_factory: Callable[[Path, Any], Any] = hive_session


def _unavailable_errors() -> tuple[type[BaseException], ...]:
    return (*beads_routing.unavailable_errors(), OSError, ValueError)


class SelectedIssues:
    """The ``Issues`` port, its route selected on first use and held for the whole command.

    Selection happens before the first Beads operation that needs it and never changes
    afterwards: once the api-ready route is chosen, a failing call is reported by the core
    (fail closed), never replayed through ``bd``. The ``bd`` route is selected only when the
    hive's ``work.beads.route`` allows it (``beads_routing.allow_cli_route``, bh-m36pc).
    """

    def __init__(self, main: Path, entry: Any, stack: ExitStack) -> None:
        self._main = main
        self._entry = entry
        self._stack = stack
        self._route: Any = None

    def _selected(self) -> Any:
        if self._route is None:
            self._route = self._select()
        return self._route

    def _select(self) -> Any:
        core = _core()
        try:
            session = self._stack.enter_context(session_factory(self._main, self._entry))
        except _unavailable_errors() as exc:
            beads_routing.allow_cli_route(self._entry, exc)
            log.get_logger("beadhive.work").info(
                "lifecycle_route_fallback", operation="work.issue.get", detail=str(exc)
            )
            return bd_cli.issues(self._main)
        # the command's own bead/config reads ride the session it now holds (bh-6jtufc)
        self._stack.enter_context(beads_routing.bind_session(self._main, session))
        return core.SessionIssues(session, observer=TelemetryRoutingObserver())

    @property
    def route(self) -> str:
        return str(self._selected().route)

    def get(self, bead: str) -> Any:
        return self._selected().get(bead)

    def assign(self, bead: str, assignee: str, *, actor: str, read: Any) -> None:
        self._selected().assign(bead, assignee, actor=actor, read=read)


# ---- supplied capabilities -------------------------------------------------------------------


class ShellWorkspace:
    """Worktree, identity, claim-record, state-sync and dispatch-gate capabilities."""

    def __init__(
        self,
        cfg: Any,
        hive: str,
        main: Path,
        entry: Any,
        refreshed: list[str] | None = None,
        force_refresh: bool = False,
        discard: bool = False,
    ) -> None:
        self.discard = discard  # ``abandon --rm --discard``
        self.discarded: Any = None
        self._cfg = cfg
        self._hive = hive
        self._main = main
        self._entry = entry
        self._refreshed = refreshed
        self._force = {"refresh": True} if force_refresh else {}

    def refresh(self) -> None:
        failure = _work()._pull_state(self._cfg, self._main, **self._force)
        if self._refreshed is not None:  # the caller's copy of the outcome (bh-s295ru)
            self._refreshed.append(failure if isinstance(failure, str) else "")

    def publish(self, actor: str, message: str) -> None:
        _work()._push_state(self._cfg, self._main, actor, message, entry=self._entry)

    def dispatch_gate(self, issue: Any, bead: str) -> None:
        try:
            # a held external report is never dispatched, whatever its epic's conventions say
            _work().work_logic._guard_not_held_report(bead, self._main)
            _work()._guard_conventions(self._cfg, issue, bead, self._main, action="dispatch")
        except typer.Exit as exc:  # the gate printed its own findings
            raise _core().Refused(exc.exit_code) from exc

    def open_container(self, bead: str) -> None:
        _work()._maybe_open_molecule(self._cfg, self._hive, bead, self._main)

    def provision(self, bead: str, kind: str) -> Any:
        worktree = _work().worktree
        if kind:
            entry, target, branch = worktree.ensure(self._cfg, self._hive, bead, kind=kind)
        else:
            entry, target, branch = worktree.ensure(self._cfg, self._hive, bead)
        return _core().Provisioned(Path(target), str(branch), entry)

    def batch_checkout(self, group: str) -> Any:
        work = _work()
        branch = f"{work.work_group.BATCH_PREFIX}{group}"
        target = work.worktree.locate(self._cfg, self._hive, branch=branch)[2]
        if not target.exists():
            return None
        return _core().Provisioned(Path(target), branch, self._entry)

    def stamp(self, checkout: Any, actor: str) -> None:
        _work()._stamp(self._cfg, checkout.handle or self._entry, checkout.target, actor)

    def record_claim(self, bead: str, actor: str, checkout: Any) -> None:
        _work()._issue_claim(
            self._cfg, checkout.handle or self._entry, bead, actor, checkout.target, self._hive
        )

    def record_frame(self, bead: str, actor: str) -> None:
        """Record ``claim-frame=<this frame>`` in hive data when pairing is on (M14 D4)."""
        from . import work_backup

        work_backup.record_claim_frame(self._main, bead, actor)

    def check_removal(self, bead: str) -> None:
        """Refuse ``abandon --rm`` while the worktree holds files found nowhere else."""
        self._judge_removal(bead, "nothing was changed: the bead and the worktree are as before")

    def _judge_removal(self, bead: str, outcome: str) -> None:
        worktree = _work().worktree
        entry, _main, target, _branch = worktree.locate(self._cfg, self._hive, bead)
        if blocker := worktree.removal_blocker(target):
            typer.echo(f"✗ refusing to remove {target}: {blocker}\n  {outcome}.", err=True)
            raise _core().LifecycleFailed(1)
        loss = worktree.removal_loss(self._cfg, entry, target, uncommitted=True)
        if not loss:
            return
        if self.discard:
            self.discarded = loss
            return
        hive = f" --hive {self._hive}" if self._hive else ""
        again = ""
        if loss.only_commits():  # once saved, the same command goes through
            again = f"then run `{config.BINARY_ALIAS} work abandon {bead} --rm{hive}`, "
        typer.echo(
            f"✗ refusing to remove {target}: {loss.describe()}\n  {outcome}. Save what you "
            f"need, {again}or delete it with: "
            f"`{config.BINARY_ALIAS} work abandon {bead} --rm --discard{hive}`",
            err=True,
        )
        raise _core().LifecycleFailed(1)

    def remove(self, bead: str) -> bool:
        worktree = _work().worktree
        entry, _main, target, _branch = worktree.locate(self._cfg, self._hive, bead)
        if not target.exists() and not worktree.has_record(entry, target):
            return False
        # asked again right before the removal: a file may have arrived since
        self._judge_removal(bead, "The worktree was kept")
        named = bool(self.discarded and self.discarded.gone)  # only a record a check named
        worktree.remove(self._hive, bead, force=True, discard=named, judged=True)
        if self.discarded:
            typer.echo(f"  discarded: {self.discarded.deleted()}")
        return True


class TyperOutput:
    def __init__(self, main: Path) -> None:
        self._main = main

    def say(self, text: str, *, error: bool = False) -> None:
        typer.echo(text, err=error)

    def feedback(self, bead: str) -> None:
        # Presentation, not lifecycle state: bd's markdown comment renderer is the operator
        # contract and is not reproducible from typed comment rows.
        bd_cli.routes(self._main).comments(bead)


class TelemetryLifecycleObserver:
    def __init__(self, cfg: Any, entry: Any) -> None:
        self._cfg = cfg
        self._entry = entry

    def transition(self, name: str) -> None:
        otel.count_bead_transition(name)

    def dispatch(self, *, agent: str, bead: str, brief: str) -> Any:
        return otel.record_agent_dispatch(
            agent=agent,
            model=config.otel_genai_model(self._cfg),
            system=config.otel_genai_system(self._cfg, self._entry),
            brief=brief or None,
            attributes={"bh.bead": bead},
        )

    def legacy_seat(self, *, deprecated: str, replacement: str, seat: str) -> None:
        log.get_logger("beadhive.work_guards").warning(
            "legacy_seat_prefix_deprecated",
            deprecated=deprecated,
            replacement=replacement,
            seat=seat,
            reason="seat prefixes renamed per roles/RBAC matrix (coord/->disp/, crew/->dev/)",
        )


class GuardedFrameLease:
    """Keep the authorization check adjacent to each CLI claim write."""

    def __init__(self, leases, main):
        self.leases, self.main = leases, main

    def __getattr__(self, name):
        return getattr(self.leases, name)

    def acquire(self, bead, *, actor):
        from . import bd_floor, guard

        guard.require_capability("claim", hive_dir=self.main)
        bd_floor.require_atomic_claim(hive_dir=self.main)
        return self.leases.acquire(bead, actor=actor)


@contextmanager
def commands(
    cfg: Any,
    hive: str,
    main: Path,
    entry: Any,
    refreshed: list[str] | None = None,
    force_refresh: bool = False,
    discard: bool = False,
) -> Iterator[Any]:
    """One command's ``LifecycleCommands`` with every port bound; closes any session it opened.
    `refreshed`, when given, collects why each state refresh failed (``""``: it did not)."""
    core = _core()
    main = Path(main)
    with ExitStack() as stack:
        yield core.LifecycleCommands(
            SelectedIssues(main, entry, stack),
            GuardedFrameLease(bd_cli.leases(main), main),
            bd_cli.state_operations(main),
            bd_cli.state_reads(main),
            bd_cli.gate_operations(main),
            ShellWorkspace(cfg, hive, main, entry, refreshed, force_refresh, discard),
            TyperOutput(main),
            observer=TelemetryLifecycleObserver(cfg, entry),
            policy=core.LifecyclePolicy(cli_name=config.BINARY_ALIAS),
        )


@contextmanager
def _failing_closed() -> Iterator[None]:
    """Map a core refusal (already rendered) onto the CLI exit code."""
    from . import bd_floor

    try:
        yield
    except _core().LifecycleFailed as failure:
        raise typer.Exit(failure.exit_code) from failure
    except bd_floor.BdTooOldError as exc:  # a clean refusal naming the floor, not a traceback
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from exc


def _actor(cfg: Any, entry: Any, as_: str) -> str:
    work = _work()
    return work.identity.resolve_actor(as_, config.work_identity(cfg, entry)["name"] or "")


def _identity(cfg: Any, entry: Any, actor: str) -> dict:
    prof = config.work_identity(cfg, entry, actor)
    return {
        "mode": prof["mode"],
        "name": actor or prof["name"] or "",
        "email": prof["email"] or "",
        "signing_key": prof["signing_key"] or "",
        "sign": prof["sign"],
    }


def batch_member_procedure(bead: str, group: str) -> str:
    """The error a per-bead verb on a batch member gets (bh-n5z3.7)."""
    return str(_core().batch_member_procedure(bead, group, config.BINARY_ALIAS))


def claim_refusal(data: Any, bead: str) -> str:
    """Why ``bead``'s status stops a claim, and how to lift it; '' when it does not."""
    return str(_core().lifecycle.claim_refusal(data, bead, config.BINARY_ALIAS))


def admit_memory(cfg: Any) -> None:
    """Refuse (exit 1, with the numbers) when ``work.agent_admission`` is on and memory is short."""
    from . import validation_memory

    message = agent_admission.refusal(
        agent_admission.settings(cfg),
        validation_memory.read_meminfo,
        validation_memory.parse_size,
        validation_memory._human,
    )
    if message:
        typer.echo(f"✗ {message}", err=True)
        raise typer.Exit(1)


# ---- verbs -----------------------------------------------------------------------------------


@host_beads.command_sessions()
def assign(bead: str, to: str, as_: str, hive: str, preview: bool, as_json: bool) -> None:
    work = _work()
    otel.set_bead(bead)
    cfg = config.load()
    if preview:
        work._print_work_preview(cfg, hive, bead, to, op="assign", as_json=as_json)
        return
    work.guard.guard_capability("claim", hive, cfg=cfg, verb="work assign")
    admit_memory(cfg)
    entry, main, _target, _branch = work.worktree.locate(cfg, hive, bead)
    actor = _actor(cfg, entry, as_)
    with _failing_closed(), commands(cfg, hive, main, entry) as lifecycle:
        lifecycle.assign(bead, to, actor)


@host_beads.command_sessions()
def claim(
    bead: str,
    as_: str,
    group: str,
    collapse: str,
    hive: str,
    preview: bool,
    as_json: bool,
    refresh: bool = False,
) -> None:
    work = _work()
    cfg = config.load()
    group = work.work_logic.opt_str(group)
    collapse = work.work_logic.opt_str(collapse)
    if preview:
        if refresh:
            typer.echo("✗ --preview is read-only and --refresh pulls; pass one of them", err=True)
            raise typer.Exit(1)
        if collapse or group:
            typer.echo("✗ --preview supports a single <id> only (no --group/--collapse)", err=True)
            raise typer.Exit(1)
        if not bead:
            typer.echo("✗ pass a bead <id>", err=True)
            raise typer.Exit(1)
        entry, _main, _target, _branch = work.worktree.locate(cfg, hive, bead)
        actor = _actor(cfg, entry, as_)
        work._print_work_preview(cfg, hive, bead, actor, op="claim", as_json=as_json)
        return
    work.guard.guard_capability("claim", hive, cfg=cfg, verb="work claim")
    work.work_intake.load_hooks(cfg)  # before any write (bh-iqqfuu)
    admit_memory(cfg)
    if collapse:
        if bead or group:
            typer.echo("✗ pass either <id>, --group, or --collapse — not more than one", err=True)
            raise typer.Exit(1)
        if refresh:
            _refresh_batch(cfg, hive, collapse)
        _naming_unupgraded_store(work.work_group.claim_collapsed)(cfg, hive, collapse, as_)
        return
    if group:
        if bead:
            typer.echo("✗ pass either <id> or --group, not both", err=True)
            raise typer.Exit(1)
        if refresh:
            _refresh_batch(cfg, hive, work.work_group._members(group)[0])
        _naming_unupgraded_store(work.work_group.claim_group)(cfg, hive, group, as_)
        return
    if not bead:
        typer.echo("✗ pass a bead <id> (or --group <ids> for a batch)", err=True)
        raise typer.Exit(1)
    forced = {"refresh": True} if refresh else {}
    result = work._claim_single_bead(cfg, hive, bead, as_, **forced)
    typer.echo(f"✓ claimed {bead} as {result.actor}; worktree {result.worktree}")
    work._print_brief(cfg, result.entry, bead, result.bead)
    if not work.worktree.in_bead_worktree(result.worktree):
        typer.echo(
            "\nWARNING: cwd is not the bead worktree — edits here target the wrong tree.\n"
            f'  → cd "{result.worktree}"  # work happens in the worktree, NOT the main clone',
            err=True,
        )


def _refresh_batch(cfg: Any, hive: str, member: str) -> None:
    """``claim --refresh`` for a batch: it does not pull by itself, so the flag pulls here, once
    for the group, after the arguments were accepted."""
    work = _work()
    work._pull_state(cfg, work.worktree.locate(cfg, hive, member)[1], refresh=True)


def _naming_unupgraded_store(attempt):
    """When a claim fails on a store this bd cannot use until it is upgraded, say so after bd's
    own error (bh-63drij). Only a failed claim pays for the check; the exit is unchanged."""

    @functools.wraps(attempt)
    def named(cfg, hive, ids, *args, **kwargs):
        try:
            return attempt(cfg, hive, ids, *args, **kwargs)
        except Exception:
            try:
                from . import dolt_health

                # Silent: a claim that failed on the hive itself has already said so.
                with redirect_stderr(StringIO()):
                    main = _work().worktree.locate(cfg, hive, ids.split(",")[0].strip())[1]
                advice = dolt_health.store_upgrade_advice(main)
            except Exception:  # the claim's own failure is what must reach the user
                advice = None
            if advice:
                typer.echo(f"✗ {advice}", err=True)
            raise

    return named


@_naming_unupgraded_store
def claim_single_bead(cfg: Any, hive: str, bead: str, as_: str, *, refresh: bool = False) -> Any:
    """Claim one bead and return its structured ``ClaimResult`` envelope (no success output)."""
    work = _work()
    work.work_intake.load_hooks(cfg)  # before any write (bh-iqqfuu)
    otel.set_bead(bead)
    entry, main, _target, _branch = work.worktree.locate(cfg, hive, bead)
    actor = _actor(cfg, entry, as_)
    refreshed: list[str] = []
    with _failing_closed(), commands(cfg, hive, main, entry, refreshed, refresh) as lifecycle:
        outcome = lifecycle.claim(bead, actor)
    checkout = outcome.checkout
    entry = checkout.handle or entry
    if outcome.disposition == "claimed":  # a re-attach of a held claim is not a first claim
        # the started milestone (bh-dev42): free unless opted in, never fails the claim
        work.work_intake.on_work_claimed(cfg, entry, Path(main), [bead], actor, hive)
        # open hives only (bh-s295ru, D4): warn about other frames' claims on the same modules
        importlib.import_module("beadhive.open_overlap").after_claim(
            cfg,
            Path(main),
            bead,
            outcome.issue.get("labels") or [],
            refresh_failure=next((reason for reason in refreshed if reason), ""),
        )
    return work.ClaimResult(
        entry=entry,
        main=Path(main),
        bead=dict(outcome.issue),
        actor=actor,
        disposition=outcome.disposition,
        worktree=Path(checkout.target),
        identity=_identity(cfg, entry, actor),
        branch=str(checkout.branch),
    )


def try_claim(bead: str, actor: str, main: Path) -> bool:
    """`bh work next`'s CLI-loop claim: acquire the lease, then re-verify by re-reading."""
    with _failing_closed(), commands({}, "", main, None) as lifecycle:
        return bool(lifecycle.try_claim(bead, actor))


def release_claim(main: Path, bead: str, actor: str, detail: str = "") -> None:
    """Release a just-taken claim, recorded under ``dispatch=provisioning_failed``."""
    with commands({}, "", main, None) as lifecycle:
        lifecycle.release(bead, actor, detail=detail)


def provision_claim(cfg: Any, hive: str, main: Path, bead: str, actor: str) -> tuple[str, dict]:
    """Provision/attach a just-won claim's worktree; releases the claim on any failure."""
    work = _work()
    entry = work.worktree.locate(cfg, hive, bead)[0]
    with commands(cfg, hive, main, entry) as lifecycle:
        checkout = lifecycle.provision_claim(bead, actor)
    # the started milestone (bh-dev42): free unless opted in, never fails the claim
    work.work_intake.on_work_claimed(cfg, checkout.handle or entry, Path(main), [bead], actor, hive)
    return (str(checkout.target), _identity(cfg, checkout.handle or entry, actor))


@host_beads.command_sessions()
def resume(bead: str, as_: str, hive: str) -> None:
    work = _work()
    otel.set_bead(bead)
    cfg = config.load()
    entry, main, _target, _branch = work.worktree.locate(cfg, hive, bead)
    actor = _actor(cfg, entry, as_)
    with _failing_closed(), commands(cfg, hive, main, entry) as lifecycle:
        lifecycle.resume(bead, actor)


def abandon(bead: str, hive: str, rm: bool, discard: bool = False) -> None:
    work = _work()
    otel.set_bead(bead)
    cfg = config.load()
    entry, main, _target, _branch = work.worktree.locate(cfg, hive, bead)
    actor = _actor(cfg, entry, os.environ.get("BH_DEV", ""))
    with _failing_closed(), commands(cfg, hive, main, entry, discard=discard) as lifecycle:
        lifecycle.abandon(bead, actor, remove=rm)
    if predispatch.configured(cfg):  # runs sent ahead for the released claim are stopped (PE.4)
        predispatch.cancel(work, cfg, entry, main, bead, why="the bead was abandoned")
    if not rm:
        mark_released(cfg, entry, Path(main), bead, actor)


def mark_released(cfg: Any, entry: Any, main: Path, bead: str, actor: str) -> None:
    """Pairing follow-up to a released claim (M14 D2 ``abandon`` row, D4): never push; if the
    claiming frame's backup carries work, mark the bead ``recovery=resumable`` with its
    ``<ref>@<sha>``; then clear ``claim-frame``. Best-effort and a no-op with pairing off."""
    from . import bd, work_backup, work_pairing_policy

    try:
        policy = work_pairing_policy.read(main)
        if not policy.enabled:
            return
        data = bd.show(bead, main) or {}
        frame = work_backup.state_label(data, work_backup.CLAIM_FRAME_DIMENSION)
        if not frame:
            return
        remote = work_backup.resolve_remote(policy, cfg, entry)
        verdict = work_backup.recoverability(
            main,
            remote,
            bead,
            frame,
            integration=config.integration_branch(cfg, entry),
            signature_policy=policy.signature_policy,
        )
        routes = bd_cli.routes(main)
        if verdict.status == work_backup.RECOVERABLE:
            mine = next(r for r in verdict.refs if r.frame == work_backup.segment(frame))
            routes.issue_set_state(
                bead,
                f"{work_backup.RECOVERY_DIMENSION}={work_backup.RESUMABLE}",
                reason=f"{mine.ref}@{mine.sha}",
                actor=actor,
                capture=True,
            )
            typer.echo(f"  {bead} marked resumable from {mine.ref}@{mine.sha[:12]}")
        elif verdict.status == work_backup.UNKNOWN:
            typer.echo(
                f"⚠ could not check {bead}'s backup ({verdict.detail}); not marked resumable",
                err=True,
            )
        routes.issue_remove_label(
            bead, f"{work_backup.CLAIM_FRAME_DIMENSION}:{frame}", actor=actor, capture=True
        )
    except Exception as exc:
        typer.echo(f"⚠ pairing follow-up after abandon skipped: {exc}", err=True)


# ---- submit's bead state ---------------------------------------------------------------------


def admit_submission(cfg: Any, hive: str, entry: Any, main: Path, bead: str, actor: str) -> dict:
    """The one pre-mutation bead read submit's policy checks share, refused unless ``actor``
    holds the claim."""
    with _failing_closed(), commands(cfg, hive, main, entry) as lifecycle:
        return dict(lifecycle.admit_submission(bead, actor))


def mark_submitted(
    cfg: Any, hive: str, entry: Any, main: Path, bead: str, sha: str, actor: str
) -> None:
    """``review=pending`` once the review gate is open."""
    with _failing_closed(), commands(cfg, hive, main, entry) as lifecycle:
        lifecycle.mark_submitted(bead, sha, actor)
