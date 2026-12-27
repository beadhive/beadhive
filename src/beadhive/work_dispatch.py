"""Next, local-loop, and schedule lifecycle orchestration.

Mutable collaborators are supplied explicitly by the stable :mod:`beadhive.work` facade on
each call.
"""

from __future__ import annotations


def impl__next_seat_actor(api, actor, data):
    want = "dispatcher" if api._is_epic(data) else "developer"
    declared = api._seat_of(actor)
    if declared == "":
        prefix = api._DISP_PREFIX if want == "dispatcher" else api._DEV_PREFIX
        return f"{prefix}{actor}"
    if declared == want:
        return actor
    return None


def impl__molecule_members(api, epic, main):
    """The CLI-compatibility route's membership read (`bd children --include-infra --all`).

    Reached only once :func:`impl_next_` has already selected the CLI route for an `--epic`
    claim — the epic-scoped API route (``work_queue.claim_in_epic``, bh-7ip8t) reads the same
    membership over HTTP itself, so there is nothing left to attempt here first: a hive whose
    queue session did not open would not open a second one for this read either."""
    rows = api.bd.children(epic, main, ["--include-infra", "--all"]) or []
    members = {str(r.get("id") or "") for r in rows if isinstance(r, dict)}
    members.add(epic)
    members.discard("")
    return members


def impl__next_payload(
    api,
    hive,
    actor,
    claimed,
    claim_actor,
    rows,
    tried,
    refused,
    status,
    reason,
    worktree_path,
    ident,
):
    return api.jsonout.envelope(
        "work next",
        api.NEXT_SCHEMA,
        {
            "status": status,
            "bead": claimed,
            "actor": claim_actor if claimed else actor,
            "seat": api._seat_of(claim_actor if claimed else actor),
            "hive": hive,
            "worktree": worktree_path or None,
            "identity": ident,
            "reason": reason,
            "tried": list(tried),
            "refused": list(refused),
        },
    )


def _member_delegated(row) -> bool:
    from . import dispatch_loop_owner

    return dispatch_loop_owner.member_delegated(row.get("labels") if hasattr(row, "get") else None)


def _next_via_api(api, cfg, hive, main, actor, api_result):
    """Translate one `work_queue.claim_next` verdict into this verb's own vocabulary.

    The atomic route already decided claimed/refused/reason; this only provisions the worktree
    for a win, exactly the same `_provision_claim` every other route uses."""
    claimed = api_result.claimed
    worktree_path, ident = ("", None)
    if claimed:
        worktree_path, ident = api._provision_claim(cfg, hive, main, claimed, actor)
    return claimed, list(api_result.refused), worktree_path, ident, api_result.reason


def _next_via_epic_api(api, cfg, hive, main, actor, outcome):
    """Translate one ``work_queue.claim_in_epic`` outcome (the core ``EpicClaimOutcome``) into this
    verb's own vocabulary, provisioning a win exactly like every other route."""
    claimed = outcome.claimed
    worktree_path, ident = ("", None)
    if claimed:
        worktree_path, ident = api._provision_claim(cfg, hive, main, claimed, actor)
    return (
        claimed,
        outcome.claim_actor or actor,
        list(outcome.refused),
        list(outcome.tried),
        list(outcome.rows),
        worktree_path,
        ident,
        outcome.reason,
    )


def _next_via_cli(api, cfg, hive, main, actor, epic):
    """The CLI-compatibility pick/claim/re-verify loop: `bd ready`, then optimistically claim and
    re-verify each eligible candidate in ready order, retrying the next one on a lost race.

    Selected explicitly (never as a retry after an API route fails) whenever neither API route —
    the atomic claim-next, or the `--epic` guarded claim — applies up front: see `work_queue`'s
    module docstring for exactly when and why."""
    rows = [r for r in api.bd_cli.ready_rows(main, ["--limit", "0"]) or [] if isinstance(r, dict)]
    # `dispatch-owner:gc` members are gc's to pick (bh-njarn): the same stand-down predicate.
    rows = [r for r in rows if not _member_delegated(r)]
    if epic:
        members = api._molecule_members(epic, main)
        rows = [r for r in rows if str(r.get("id") or "") in members]
    rows_by_id = {str(r.get("id") or ""): r for r in rows}
    tried: list[str] = []
    refused: list[str] = []
    claimed = ""
    worktree_path = ""
    ident: dict | None = None
    claim_actor = actor
    for bead in api.work_next.eligible(rows, actor):
        seat_actor = api._next_seat_actor(actor, rows_by_id.get(bead, {}))
        if seat_actor is None:
            refused.append(bead)
            continue
        tried.append(bead)
        if api._try_claim(bead, seat_actor, main):
            claimed = bead
            claim_actor = seat_actor
            api.otel.set_bead(bead)
            api.otel.count_bead_transition("claimed")
            worktree_path, ident = api._provision_claim(cfg, hive, main, bead, actor)
            break
    reason = "" if claimed else api.work_next.decline(rows, tried)
    return claimed, claim_actor, refused, tried, rows, worktree_path, ident, reason


def impl_next_(api, as_, hive, as_json, epic):
    cfg = api.config.load()
    api.guard.guard_capability("execute", hive, cfg=cfg, verb="work next")
    api.work_intake.load_hooks(cfg)  # before any write (bh-iqqfuu)
    main = api.registry.hive_dir_for(cfg, hive)
    entry = api.registry.entry_for_dir(cfg, main) or {}
    actor = api.identity.resolve_actor(as_, api.config.work_identity(cfg, entry)["name"] or "")
    _refuse_if_loop_delegated(api, "work next", cfg, entry, hive)
    api._pull_state(cfg, main)

    # Pre-execution route selection (never a retry after an API failure): `--epic` scoping tries
    # the epic-scoped guarded-claim route, anything else the atomic `work.claim-next` route (an
    # undeclared actor stays CLI-compatibility for that one — see `work_queue`'s module
    # docstring). Either returns `None` to mean "select CLI instead" (service absent or a
    # capability missing, and `work.beads.route` permits it), decided before any Beads write.
    gc_skipped: list[str] = []

    def _epic_seat_actor(row):
        if _member_delegated(row):
            gc_skipped.append(str(row.get("id") or ""))
            return None
        return api._next_seat_actor(actor, row)

    if epic:
        epic_result = api.work_queue.claim_in_epic(main, entry, epic, actor, _epic_seat_actor)
        api_result = None
    else:
        epic_result = None
        api_result = api.work_queue.claim_next(main, entry, actor)
    rows: list = []
    tried: list[str] = []
    if epic_result is not None:
        (
            claimed,
            claim_actor,
            refused,
            tried,
            rows,
            worktree_path,
            ident,
            reason,
        ) = _next_via_epic_api(api, cfg, hive, main, actor, epic_result)
    elif api_result is not None:
        claimed, refused, worktree_path, ident, reason = _next_via_api(
            api, cfg, hive, main, actor, api_result
        )
        claim_actor = actor
        if claimed:
            tried = [claimed]
    else:
        (
            claimed,
            claim_actor,
            refused,
            tried,
            rows,
            worktree_path,
            ident,
            reason,
        ) = _next_via_cli(api, cfg, hive, main, actor, epic)

    if gc_skipped:
        refused = [b for b in refused if b not in gc_skipped]
    if claimed:
        status = "claimed"
    elif gc_skipped and not refused and not tried:
        status, reason = ("declined", "dispatch_owner_gc")
    elif refused and (not tried):
        status, reason = ("refused", "seat_mismatch")
    else:
        status = "declined"
    if as_json:
        api.jsonout.emit(
            api._next_payload(
                api._hive(entry),
                actor,
                claimed,
                claim_actor,
                rows,
                tried,
                refused,
                status,
                reason,
                worktree_path,
                ident,
            )
        )
    elif claimed:
        api.typer.echo(f"✓ claimed {claimed} as {claim_actor}; worktree {worktree_path}")
    elif status == "refused":
        want = ", ".join(refused)
        api.typer.echo(
            f"✗ {actor} declares a seat that does not match {want} — "
            f"an epic may only be worked by {api._DISP_PREFIX}<name>, any other bead only by "
            f"{api._DEV_PREFIX}<name>",
            err=True,
        )
    else:
        api.typer.echo(f"— nothing to claim ({reason})", err=True)
    if status == "refused":
        raise api.typer.Exit(api.NEXT_REFUSE_EXIT)
    if not claimed:
        raise api.typer.Exit(api.NEXT_DECLINE_EXIT)


#: `work.runtime` values the loop refuses at start: they name a tier, not a scheduler the loop
#: can hand a seat to. `temporal` already fails inside its factory (unimplemented, bh-c6dk.4).
_UNSCHEDULABLE_RUNTIMES = {
    "claude": (
        "work.runtime=claude is the Task-tool sub-agent fanout a harness session drives itself; "
        "`bh work loop` has nothing to schedule seats on. Use work.runtime=local (the default) "
        "or a registered runtime."
    ),
}


class LoopRuntimeError(ValueError):
    """The hive's `work.runtime` cannot drive `bh work loop`. Raised at loop start only."""


def loop_runtime(cfg, entry):
    """The ONE runtime instance a `bh work loop` drives: `runtime.get_runtime(cfg, entry)`, or a
    :class:`LoopRuntimeError` naming why it cannot be used — an unregistered name, an
    unimplemented tier (`temporal`), a tier that schedules nothing (`claude`), or a factory that
    returned something that is not a :class:`beadhive.runtime.Runtime`. Fails loudly at start;
    the loop never falls back to a different runtime than the one configured. Lives here, beside
    `impl_loop`, not in `localloop`: resolution goes through the runtime REGISTRY, whose `local`
    factory imports `localloop`, so `localloop` itself only ever imports the leaf
    `beadhive.runtime.protocol` (bh-03rvd)."""
    from . import runtime
    from .config_consumer_ports import work_settings as config

    name = config.work_runtime(cfg, entry) if cfg is not None else "local"
    if name in _UNSCHEDULABLE_RUNTIMES:
        raise LoopRuntimeError(_UNSCHEDULABLE_RUNTIMES[name])
    try:
        rt = runtime.get_runtime(cfg, entry)
    except NotImplementedError as exc:
        raise LoopRuntimeError(f"work.runtime={name} cannot run the loop: {exc}") from exc
    except ValueError as exc:
        raise LoopRuntimeError(f"work.runtime={name} is not usable: {exc}") from exc
    if not isinstance(rt, runtime.Runtime):
        raise LoopRuntimeError(
            f"work.runtime={name} resolved to {type(rt).__name__}, which does not implement the "
            "Runtime protocol (name, schedule, observe, on_gate_resolved)"
        )
    return rt


def _loop_runtime(api, cfg, entry, *, seat_binary, launch_contexts):
    """The ONE runtime instance `bh work loop` drives (bh-03rvd): the hive's
    `get_runtime(cfg, entry)`, carrying this invocation's launch overrides. Seat scheduling AND
    the gate hook (`on_gate_resolved`, gas-city-runtime-seam-adr.md Decision 3) use this same
    instance. A runtime that cannot drive the loop — unregistered, unimplemented (`temporal`), a
    tier with no scheduler (`claude`) — fails the loop START with a clear `✗` line rather than
    degrading to a silent `None` hook or a different runtime. `--seat-binary` and the qualified
    BAML launch contexts are LocalRuntime launch inputs; a third-party runtime refuses them by
    name rather than dropping them."""
    from . import localloop

    try:
        rt = loop_runtime(cfg, entry)
    except LoopRuntimeError as exc:
        api.typer.echo(f"✗ runtime_unavailable: {exc}", err=True)
        raise api.typer.Exit(1) from None
    overrides = {}
    if seat_binary:
        overrides.update(seat_command=seat_binary, seat_bundle="")
    if launch_contexts is not None:
        overrides["launch_context"] = lambda role: launch_contexts[role]
    if overrides and not localloop.bind_local_launch(rt, **overrides):
        flag = "--seat-binary" if seat_binary else "--baml-required"
        api.typer.echo(
            f"✗ runtime_conflict: {flag} configures the local seat launch, but this hive's "
            f"work.runtime is {getattr(rt, 'name', type(rt).__name__)!r}, which launches seats "
            "its own way",
            err=True,
        )
        raise api.typer.Exit(1)
    return rt


def baml_launch_contexts(cfg, *, hive_identity: str, harness: str) -> dict:
    """The qualified BAML launch context of every dispatchable role, resolved up front — what
    ``bh work loop --baml-required`` and a seat manager started with ``--baml-required`` both
    launch through (bh-gp4mf), so the two refuse the same launches.

    Raises :class:`beadhive.role_execution.RoleLaunchRefused` (``code``, ``detail``) for a hive
    whose source descriptor is unavailable or names another hive, for a role whose qualified
    plan is refused, and for a plan without an artifact."""
    from . import localloop, role_execution, source_descriptors

    sources = source_descriptors.resolve_named_hive_sources(hive_identity, cfg=cfg)
    if sources.decision is not source_descriptors.ResolutionDecision.AVAILABLE:
        reason = sources.reasons[0].value if sources.reasons else "source_unavailable"
        raise role_execution.RoleLaunchRefused("source_descriptor_refused", reason)
    descriptor = sources.descriptor
    if descriptor is None or descriptor.identity.registered_identity != hive_identity:
        raise role_execution.RoleLaunchRefused("source_descriptor_refused", "conflicting_context")
    contexts: dict[str, localloop.SeatLaunchContext] = {}
    for role in sorted(set(localloop.ROLE_FOR_ACTION.values())):
        plan = role_execution.resolve_headless_plan(
            role, harness, cfg, explicit_harness=True, baml_required=True, no_hitch=True
        )
        artifact = plan.artifact
        if artifact is None:
            raise role_execution.RoleLaunchRefused(
                "artifact_missing", "qualified BAML artifact required"
            )
        contexts[role] = localloop.SeatLaunchContext(
            command=str(artifact.binary),
            bundle="",
            hive=descriptor.identity.registered_identity,
            driver=role_execution.BAML_DRIVER,
            provider=artifact.provider,
            manifest_digest=artifact.manifest_digest,
        )
    return contexts


def _refuse_if_loop_delegated(api, verb, cfg, entry, hive):
    """Loop-owning verbs refuse under `work.dispatch.loop: gc`, naming gc as the owner (bh-njarn,
    ADR Decision 7). Lifecycle verbs (claim, submit, review, merge, gate resolve) never call
    this."""
    from . import dispatch_loop_owner

    if dispatch_loop_owner.hive_delegated(cfg, entry):
        api.typer.echo(f"✗ {dispatch_loop_owner.refusal(verb, hive)}", err=True)
        raise api.typer.Exit(1)


def impl_loop(
    api, epic, as_, hive, passes, as_json, dry_run, seat_binary, harness="", baml_required=False
):
    cfg = api.config.load()
    api.guard.guard_capability("execute", hive, cfg=cfg, verb="work loop")
    main = api.registry.hive_dir_for(cfg, hive)
    entry = api.registry.entry_for_dir(cfg, main) or {}
    actor = api.identity.resolve_actor(as_, api.config.work_identity(cfg, entry)["name"] or "")
    api.otel.set_bead(epic)
    _refuse_if_loop_delegated(api, "work loop", cfg, entry, hive)
    dispatch_sink = api.os.environ.get("BH_DISPATCH_LOG_SINK", "").strip()
    if dispatch_sink:
        api.log.add_file_sink(dispatch_sink)
    from . import localloop

    launch_contexts = None
    if baml_required:
        from . import role_execution

        if seat_binary:
            api.typer.echo(
                "✗ conflicting_context: --seat-binary cannot replace a BAML-required artifact",
                err=True,
            )
            raise api.typer.Exit(1)
        try:
            launch_contexts = baml_launch_contexts(
                cfg,
                hive_identity=api.registry.hive_key(entry),
                harness=harness or api.config.harness_name(cfg, entry),
            )
        except role_execution.RoleLaunchRefused as exc:
            api.typer.echo(f"✗ {exc.code}: {exc.detail}", err=True)
            raise api.typer.Exit(1) from None

    rt = _loop_runtime(api, cfg, entry, seat_binary=seat_binary, launch_contexts=launch_contexts)
    # Every seat program the molecule will need, before the first pass claims anything
    # (bh-hywm7). A dry run spawns nothing, so it is told and goes on.
    from . import log

    refused = localloop.check_launches(rt)
    for role, refusal in refused:
        # Logged as well as echoed: `bh host dispatch` discards a loop child's stderr, so the
        # event in the dispatch sink is how an operator learns why the loop exits 1.
        log.get_logger(__name__).error(
            "seat_launch_refused",
            epic=epic,
            role=role,
            reason=refusal,
            stage="startup",
            dry_run=dry_run,
        )
        api.typer.echo(f"{'⚠' if dry_run else '✗'} {refusal}", err=True)
    if refused and not dry_run:
        raise api.typer.Exit(1)
    driver = localloop.LocalLoop(
        hive_dir=main,
        epic=epic,
        actor=actor,
        caps=localloop.Caps(
            max_concurrency=api.config.dispatch_max_concurrency(cfg, entry),
            max_run_seconds=api.config.dispatch_max_run_seconds(cfg, entry),
        ),
        seat_command=seat_binary or api.config.dispatch_seat_command(cfg, entry),
        seat_bundle="" if seat_binary else api.config.dispatch_seat_bundle(cfg, entry),
        poll_interval=api.config.dispatch_poll_interval(cfg, entry),
        envelope_grace=api.config.dispatch_envelope_grace(cfg, entry),
        terminate_grace=api.config.dispatch_terminate_grace(cfg, entry),
        max_action_retries=api.config.dispatch_max_action_retries(cfg, entry),
        lease=localloop.lease_keeper_for(hive, cfg=cfg, hive_dir=main),
        dry_run=dry_run,
        runtime=rt,
        on_gate_resolved=rt.on_gate_resolved,
        launch_context=(
            (lambda role: launch_contexts[role]) if launch_contexts is not None else None
        ),
    )

    def _emit(report) -> None:
        """Render ONE pass, the moment it ends.

        `--help` promises "one JSON pass report per line", and a caller tailing this — the whole
        reason `bh host dispatch run` spawns it with `--json` — needs it to be a stream. Emitting
        after `run()` returned made it a batch: with `--passes 0` (the supervised default) that
        is nothing at all until the molecule lands, hours later, while the accumulated list of
        reports grows unboundedly in memory for the entire run."""
        if as_json:
            api.jsonout.emit(report.as_dict())
            return
        decision = report.decision
        prefix = "[DRY RUN] " if report.dry_run else ""
        api.typer.echo(
            f"{prefix}pass {report.number}: {decision.row if decision else '—'} "
            f"→ {decision.action if decision else '—'} "
            f"(dispatched {len(report.dispatched)}, harvested {len(report.harvested)}, "
            f"reclaimed {len(report.reclaimed)})"
        )
        for _role, refusal in report.launch_refused:
            api.typer.echo(f"✗ {refusal}", err=True)
        if report.dry_run and decision and (decision.action == "dispatch"):
            api.typer.echo(
                f"{prefix}  would claim: "
                f"{', '.join(report.claimable) if report.claimable else '(none — all blocked)'}"
            )
            api.typer.echo(
                f"{prefix}  budget bound (NOT a plan; may include blocked beads): "
                f"{', '.join(decision.beads)}"
            )

    if dry_run:
        api.typer.echo(
            "⚠ DRY RUN — decide-only: nothing will be claimed, provisioned, spawned, or "
            "written to any bead. This is a LOWER BOUND: reclaim is skipped (it writes), so a "
            "real pass may see additional beads freed from stale claims and dispatch more than "
            "shown here.",
            err=True,
        )
        run_passes = 1
    else:
        run_passes = passes or None
    api.asyncio.run(driver.run(max_passes=run_passes, on_pass=_emit))
    if driver.halted:
        raise api.typer.Exit(1)


def impl__merged_batch_groups(api, cfg, entry, main, beads):
    integration = api.config.integration_branch(cfg, entry)
    groups = {api.schedule_mod.batch_group(b) for b in beads}
    groups.discard("")
    merged: set[str] = set()
    for g in groups:
        branch = f"{api.worktree.WT_PREFIX}{api.worktree.BATCH_BRANCH_PREFIX}{g}"
        if api.worktree._branch_exists(main, branch) and api.worktree.is_merged(
            entry, branch, integration
        ):
            merged.add(g)
    return merged


def _impl_schedule_children(api, epic, entry, main):
    """`bh work schedule`'s one fetch: an epic's direct, non-closed children.

    Pre-execution route selection (never a retry after an API failure): try the `work.issue.list`
    route first; it returns `None` to mean "select CLI instead" (service absent or a capability
    missing), decided before any Beads read is attempted — see `work_queue.open_children`'s
    docstring. Split out from `impl_schedule_payload` so this ONE decision is testable without the
    batching/model-routing pipeline downstream of it."""
    children = api.work_queue.open_children(main, entry, epic)
    if children is None:
        children = api.bd.children(epic, main)
    return children


def impl_schedule_payload(api, epic, cfg, entry, main):
    children = _impl_schedule_children(api, epic, entry, main)
    if not isinstance(children, list):
        raise ValueError(f"cannot list children of {epic} — is it an epic in this hive?")
    beads = [c for c in children if str(c.get("status", "")) != "closed"]
    by_id = {str(b.get("id")): b for b in beads if b.get("id")}
    from . import localloop

    mode = api.config.dispatch_mode(cfg, entry)
    max_size = api.config.batch_max_size(cfg, entry)
    collapse = mode == "collapsed" or (
        mode == "auto"
        and api.schedule_mod.auto_should_collapse(
            beads, budget=api.config.dispatch_auto_budget(cfg, entry)
        )
    )
    if collapse:
        sched = api.schedule_mod.plan_schedule(
            beads,
            max_size=max_size,
            force_single_group=True,
            max_beads_per_session=api.config.dispatch_max_beads_per_session(cfg, entry),
        )
    else:
        merged_groups = api._merged_batch_groups(cfg, entry, main, beads)
        sched = api.schedule_mod.plan_schedule(
            beads, max_size=max_size, merged_groups=merged_groups
        )
    routes = api.config.routing_tiers(cfg, entry)
    policy = api.config.routing_policy(cfg, entry)
    harness = api.config.harness_name(cfg, entry)
    gateway = api.model_routing.GatewayAvailabilityAdapter()
    defaults = api.model_routing.HarnessAvailabilityAdapter()
    dev_availability = api.model_routing.discover_availability(
        routes, role="developer", harness=harness, gateway=gateway, harness_defaults=defaults
    )
    coord_availability = api.model_routing.discover_availability(
        routes, role="dispatcher", harness=harness, gateway=gateway, harness_defaults=defaults
    )

    def _decision(ids, *, role, availability):
        members = [by_id[i] for i in ids if i in by_id]
        decision = api.schedule_mod.resolve_launch_decision(
            members,
            policy=policy,
            role=role,
            harness=harness,
            routes=routes,
            availability=availability,
        )
        result = decision.as_dict()
        result["model"] = result["selected_model"]
        result["mode"] = (
            "headless-safe" if localloop.headless_capable(role) else "attached-required"
        )
        return result

    max_depth = api.config.dispatch_max_depth(cfg, entry)
    coord_dispatch = "nested-coordinator Task" if max_depth >= 1 else "separate supervised session"
    groups = [
        {
            "kind": g.kind,
            "ids": list(g.ids),
            "reason": g.reason,
            **_decision(g.ids, role="developer", availability=dev_availability),
        }
        for g in sched.groups
    ]
    coordinators = [
        {
            "id": c,
            "dispatch": coord_dispatch,
            **_decision([c], role="dispatcher", availability=coord_availability),
        }
        for c in sched.coordinators
    ]
    singletons = [
        {"id": singleton, **_decision([singleton], role="developer", availability=dev_availability)}
        for singleton in sched.singletons
    ]
    payload = {
        "groups": groups,
        "singletons": singletons,
        "coordinators": coordinators,
        "max_depth": max_depth,
    }
    api._apply_start_gating(payload, beads, cfg, entry)
    return payload


def impl__apply_start_gating(api, payload, beads, cfg, entry):
    strategy = str(api.config.release_value(cfg, entry, "strategy", "") or "")
    if not strategy:
        return
    ordering = api.release_order.order_beads(
        beads, strategy=strategy, fix_churn_budget=api.config.release_fix_churn_budget(cfg, entry)
    )
    deferrals = api.schedule_mod.start_gate(
        beads, ordering.order, estimator=api.config.release_conflict_estimator(cfg, entry)
    )
    for _d in deferrals:
        api.otel.record_deferred_start({"bh.release.strategy": strategy})
    payload["release"] = {
        "strategy": strategy,
        "order": list(ordering.order),
        "deferred": [
            {"id": d.id, "likelihood": d.likelihood, "reason": d.reason} for d in deferrals
        ],
    }


def impl_schedule(api, epic, hive, as_json):
    cfg = api.config.load()
    entry, main, _target, _branch = api.worktree.locate(cfg, hive, epic)
    try:
        payload = api.schedule_payload(epic, cfg, entry, main)
    except ValueError as exc:
        api.typer.echo(f"✗ {exc}", err=True)
        raise api.typer.Exit(1) from None
    if as_json:
        api.typer.echo(api.json.dumps(payload, indent=2))
        return
    if not payload["groups"] and (not payload["singletons"]) and (not payload["coordinators"]):
        api.typer.echo("(no open children to schedule)")
        return

    def _routing_diagnostics(item):
        for warning in item.get("warnings", []):
            api.typer.echo(f"    ⚠ {warning}")
        if item.get("blocked"):
            api.typer.echo(f"    ✗ {item['selection_reason']}; {item['remediation']}")

    for c in payload["coordinators"]:
        model = c["selected_model"] or "BLOCKED"
        api.typer.echo(f"◆ coordinator {c['id']}  — child epic → {c['dispatch']} (model: {model})")
        _routing_diagnostics(c)
    for g in payload["groups"]:
        api.typer.echo(
            f"▸ group [{g['kind']}] {', '.join(g['ids'])}  — {g['reason']} "
            f"(model: {g['selected_model'] or 'BLOCKED'})"
        )
        if g["kind"] == "collapsed":
            api.typer.echo(
                f"    → {api.config.BINARY_ALIAS} work claim --group {','.join(g['ids'])}"
            )
        _routing_diagnostics(g)
    deferred = {d["id"]: d for d in payload.get("release", {}).get("deferred", [])}
    for singleton in payload["singletons"]:
        bead_id = singleton["id"]
        if bead_id in deferred:
            api.typer.echo(
                f"⏸ deferred {bead_id}  — {deferred[bead_id]['reason']} "
                "(start-gate: hold behind queue)"
            )
        else:
            model = singleton["selected_model"] or "BLOCKED"
            api.typer.echo(f"· single {bead_id} (model: {model})")
            _routing_diagnostics(singleton)
