"""Check, submit, and review-gate lifecycle orchestration.

Mutable collaborators are supplied explicitly by the stable :mod:`beadhive.work` facade on
each call, keeping ledger and gate state transitions in one boundary without importing it.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

from . import host_beads, post_fix_check, validation_bypass, work_backup, work_merge
from .modules.work.application import predispatch as work_predispatch
from .validation_admission_port import hold_host_slot


def impl_check(api, bead, hive):
    """Resolve the target, then hold admission across its entire validation lifecycle.

    The permit is a :class:`~beadhive.validation_admission_port.HostPermit`: the gate takes its
    keys' identities without waiting under it, or gives it back while it waits for them
    (identity before host slot, bh-3rag90.4)."""
    from .hq_authority_expiry import warn_if_expiring

    warn_if_expiring()
    cfg = api.config.load()
    entry, _main, _target, _branch = api.worktree.locate(cfg, hive, bead)
    if validation_bypass.enabled(cfg, entry):
        return _impl_check_unadmitted(api, bead, hive, permit=None)
    with hold_host_slot(cfg, entry, phase="check") as permit:
        return _impl_check_unadmitted(api, bead, hive, permit=permit)


def _impl_check_unadmitted(api, bead, hive, *, permit=None):
    from . import worktree_verify

    api.otel.set_bead(bead)
    cfg = api.config.load()
    entry, main, target, _branch = api.worktree.locate(cfg, hive, bead)
    grp, batch_target = api._batch_worktree(cfg, hive, bead, main)
    if grp:
        if batch_target is None:
            api.typer.echo(api._batch_member_procedure_msg(bead, grp), err=True)
            raise api.typer.Exit(1)
        target = batch_target
    elif not target.exists():
        api.typer.echo(f"✗ no worktree for {bead} — claim it first", err=True)
        raise api.typer.Exit(1)
    if not api.worktree.in_bead_worktree(target):
        api.typer.echo(
            "WARNING: cwd is not the bead worktree — uncommitted edits here are invisible.\n"
            f'  → cd "{target}"  # work happens in the worktree, NOT the main clone',
            err=True,
        )
    cmd = api.config.validate_cmd(cfg, entry)
    sha = api.worktree.head_full_sha(target)
    clean_sha = api._checked_sha(target)
    if not grp:
        # D2a: `check` is a checkpoint — back up the committed tip (best-effort, pairing on).
        work_backup.checkpoint_worktree(
            cfg=cfg,
            entry=entry,
            main=main,
            bead=bead,
            target=target,
            say=api.typer.echo,
            warn=lambda line: api.typer.echo(line, err=True),
        )
    tree = api.validation_ledger.tree_of(entry, clean_sha) if clean_sha else ""
    try:
        if validation_bypass.maybe_record(
            cfg,
            entry,
            phase="check",
            command=cmd,
            bead=bead,
            sha=sha,
            tree=tree,
            branch=_branch,
        ):
            return
    except validation_bypass.BypassAuditError as exc:
        api.typer.echo(f"✗ {exc}", err=True)
        raise api.typer.Exit(2) from None
    if post_fix_check.requested():
        # Opt-in developer-only partial check (bh-ecmmo.1); None => run the full check below.
        rc = post_fix_check.run_post_fix(
            entry,
            cfg,
            main,
            target,
            bead=bead,
            branch=_branch,
            sha=clean_sha,
            tree=tree,
            command=cmd,
        )
        if rc is not None:
            raise api.typer.Exit(rc)
    if clean_sha and api.selective_validation.configured(cfg, entry):
        base = api.worktree.measuring_base(cfg, entry, bead, fork_of=sha)
        from .validation_key_runner import CheckoutKeyRunner

        rc = api.selective_validation.run(
            entry,
            cfg,
            base_rev=base,
            head_rev=sha,
            phase="check",
            legacy_cmd=cmd,
            repo_path=str(target),
            target_ref=f"wt/batch/{grp}" if grp else _branch,
            runner=CheckoutKeyRunner(
                api.worktree,
                entry,
                sha,
                cfg=cfg,
                reuse=False,
                bead=bead,
                phase="check",
                permit=permit,
                target_ref=f"wt/batch/{grp}" if grp else _branch,
            ),
        )
        if rc:
            raise api.typer.Exit(rc)
        return
    artifact_root_config = api.config.work_value(cfg, entry, "validation_artifact_root", "")
    try:
        api.validation_records.artifact_root(main, artifact_root_config)
    except ValueError as exc:
        api.typer.echo(f"✗ {exc}", err=True)
        raise api.typer.Exit(2) from None
    run_record = api.validation_records.begin_run(
        main,
        bead=bead,
        phase="check",
        branch=_branch,
        worktree=target,
        sha=sha,
        tree=tree,
        command_hash=api.validation_ledger.cmd_hash(cmd),
        command=cmd,
        owner_start=api.worktree._pid_start(api.os.getpid()),
        artifact_root_config=artifact_root_config,
        admission=worktree_verify._permit_record(permit),
    )
    try:
        api.worktree.run_init(cfg, entry, target, verify_only=True)
    except BaseException:
        if run_record is not None:
            api.validation_records.finish_run(main, run_record["run_id"], reason="setup_failure")
            api.validation_records.record_use(
                main,
                run_id=run_record["run_id"],
                bead=bead,
                phase="check",
                branch=_branch,
                worktree=target,
                sha=sha,
                tree=tree,
                command_hash=api.validation_ledger.cmd_hash(cmd),
                reused=False,
            )
        raise
    v_start = api.time.perf_counter()
    artifacts = (run_record or {}).get("artifacts") or {}
    if artifacts:
        drop_context = api.test_report.drop_zone(Path(artifacts["reports"]))
        log_context = contextlib.nullcontext(Path(artifacts["gate_log"]))
    else:
        drop_context = api.test_report.drop_zone()
        log_context = api.triage_store.gate_log()
    with drop_context as drop, log_context as log:
        protocol_path = api.validation_records.protocol_path(
            drop, api.config.work_value(cfg, entry, "validation_protocol", "none")
        )
        child_env = api.test_report.export(api.otel.telemetry_neutral_env(), drop)
        if protocol_path is not None:
            child_env[api.validation_records.PROTOCOL_RESULT_ENV] = str(protocol_path)
        try:
            res = api.run(
                api.shlex.split(cmd),
                cwd=str(target),
                check=False,
                env=child_env,
                tee=log,
            )
        except BaseException:
            if run_record is not None:
                api.validation_records.finish_run(main, run_record["run_id"], reason="interrupted")
                api.validation_records.record_use(
                    main,
                    run_id=run_record["run_id"],
                    bead=bead,
                    phase="check",
                    branch=_branch,
                    worktree=target,
                    sha=sha,
                    tree=tree,
                    command_hash=api.validation_ledger.cmd_hash(cmd),
                    reused=False,
                )
            raise
        rc = res.returncode
        v_elapsed = api.time.perf_counter() - v_start
        report = api.test_report.ingest(drop, rc)
        if run_record is not None:
            api.validation_records.attach_summary(
                main,
                run_record["run_id"],
                {"counts": api.test_report.counts(report), "tree": tree},
            )
        missing = api.missing_binary(res)
        if run_record is not None:
            finished = api.validation_records.finish_run(
                main,
                run_record["run_id"],
                exit_code=rc,
                signal_number=-rc if rc < 0 else None,
                reason=(
                    "missing_binary" if missing else "interrupted" if rc < 0 else "command_exit"
                ),
                protocol=api.validation_records.read_protocol(protocol_path),
            )
            if finished is not None and (line := api.validation_records.admission_line(finished)):
                api.typer.echo(line)
            if rc != 0 or not clean_sha:
                api.validation_records.record_use(
                    main,
                    run_id=run_record["run_id"],
                    bead=bead,
                    phase="check",
                    branch=_branch,
                    worktree=target,
                    sha=sha,
                    tree=tree,
                    command_hash=api.validation_ledger.cmd_hash(cmd),
                    reused=False,
                )
        api._record_check_verdict(
            entry,
            target,
            cmd,
            rc,
            report,
            drop,
            log,
            cfg=cfg,
            run_id=run_record["run_id"] if run_record else None,
            bead=bead,
            branch=_branch,
        )
    api.otel.record_validation_duration(
        v_elapsed,
        {
            "bh.work.phase": "check",
            "bh.validation.result": api._vres(rc),
            "bh.hive": api._hive(entry),
        },
    )
    api.otel.count_validation(rc == 0, {"bh.work.phase": "check"})
    api._mark_self_check(cfg, entry, target, rc)
    if rc != 0 and (not missing):
        api.converge.converge(entry, cfg, target, api._checked_sha(target), report)
    if missing:
        api.typer.echo(
            f"✗ validation could not RUN: `{missing}` is not on PATH "
            f"(validate_cmd is {cmd!r}). This is not a test failure — install it or fix "
            "PATH, then re-run.",
            err=True,
        )
    elif rc == api.RETRYABLE_VALIDATION_EXIT:
        api.typer.echo(
            f"⚠ validation could not complete (exit {rc}) — a network dependency was "
            "unreachable. This is NOT a test failure — retry once connectivity recovers.",
            err=True,
        )
    if rc != 0:
        raise api.typer.Exit(rc)


def impl__mark_self_check(api, cfg, entry, target, rc):
    if not api.otel.is_active():
        return
    sha = api._checked_sha(target)
    record = api.claim_authority.get_authority(api.config.claim_authority(cfg, entry)).read(target)
    api.otel.set_self_check(
        rc == 0,
        seat=record.seat if record else "",
        tree=api.validation_ledger.tree_of(entry, sha or api.worktree.head_full_sha(target)),
        dirty=not sha,
    )


def impl__record_check_verdict(
    api, entry, target, cmd, rc, report, drop, log, cfg, run_id=None, bead=None, branch=None
):
    sha = api._checked_sha(target)
    if not sha:
        return
    api.triage_store.store(entry, sha, cmd, rc, report, drop, log, run_id=run_id)
    if rc == 0:
        api.validation_ledger.record(
            entry,
            sha,
            cmd,
            rc,
            report=report,
            cfg=cfg,
            run_id=run_id,
            phase="check",
            bead=bead,
            branch=branch,
            worktree=target,
        )
        api.converge.warn_flakes(entry, sha, rc)


def impl__checked_sha(api, target):
    return api.worktree.head_full_sha(target) if api.worktree.is_clean(target) else ""


def impl__guard_fork_remote(api, entry, remote):
    if str((entry or {}).get("kind", "")) == "external" and remote == api.worktree.UPSTREAM_REMOTE:
        api.typer.echo(
            "✗ refusing to push an external hive's branch to 'upstream' — it's the fork "
            "(origin) or nothing; check work.push_remote",
            err=True,
        )
        raise api.typer.Exit(1)


@host_beads.command_sessions()
def impl_submit(api, bead, as_, hive, group, override_validation="", override_actor=""):
    from .hq_authority_expiry import warn_if_expiring

    api._refuse_public("submit", bead, group)  # bh-lniwf.5: never a public projection id
    warn_if_expiring()
    cfg = api.config.load()
    api.guard.guard_capability("publish", hive, cfg=cfg, verb="work submit")
    if override_actor and not override_validation:
        api.typer.echo("✗ --override-as requires --override-validation REASON", err=True)
        raise api.typer.Exit(1)
    group = api.work_logic.opt_str(group)
    if group:
        if override_validation:
            api.typer.echo(
                "✗ one-shot validation override requires one exact bead; --group is unsupported",
                err=True,
            )
            raise api.typer.Exit(1)
        if bead:
            api.typer.echo("✗ pass either <id> or --group, not both", err=True)
            raise api.typer.Exit(1)

        # The advisory remote lane (bh-8uqmq8): one run for the shared batch commit, recorded
        # for every member, once the one gate is open. Off by default; never refuses.
        def after_gate(entry, main, members, branch, actor):
            api.work_show.start_advisory_lane(
                cfg, entry, main, members[0], branch, actor, members=members
            )

        api.work_group.submit_group(cfg, hive, group, as_, after_gate=after_gate)
        return
    if not bead:
        api.typer.echo("✗ pass a bead <id> (or --group <ids> for a batch)", err=True)
        raise api.typer.Exit(1)
    api.otel.set_bead(bead)
    entry, main, target, branch = api.worktree.locate(cfg, hive, bead)
    api._guard_submit_worktree(bead, main, target)
    # Submit's policy checks all inspect the same pre-mutation bead, read ONCE by the core's
    # claim-holder admission (bh-sy36q.1); no state transition occurs until the gate opens.
    actor, data = api._resolve_submit_actor(cfg, entry, target, bead, main, as_, hive)
    api._guard_claim_fence(cfg, entry, target, hive)
    base = api._guard_submit_ready(entry, target, branch, bead, cfg, data)
    api.work_logic.refuse_unsubmittable(
        bead, api.worktree.head_sha(target), main, api.config.review_gate(cfg, entry)
    )
    api._warn_submit_release_hint(bead, main, entry, branch, base, data)
    override = None
    if override_validation:
        sha = api.worktree._branch_sha(entry, branch)
        tree = api.validation_ledger.tree_of(entry, sha)
        try:
            override = validation_bypass.bind_override(
                actor=override_actor,
                bead=bead,
                phase="submit",
                reason=override_validation,
                sha=sha,
                tree=tree,
            )
        except validation_bypass.OverrideRefused as exc:
            api.typer.echo(f"✗ {exc}", err=True)
            raise api.typer.Exit(1) from None
    api._validate_submit_checkout(entry, branch, cfg, bead=bead, override=override)
    # Condition 18 / M14 rule P: the validated tip lands on this frame's backup ref BEFORE any
    # work-asserting state (gate, review=pending) is written. A refused push writes nothing.
    pair_before_state(
        api, cfg, entry, main, [bead], api.worktree._branch_sha(entry, branch), target, "submitted"
    )
    sha = api.worktree.head_sha(target)
    gate, reuse = api._open_submit_gate(cfg, entry, bead, branch, main, sha, actor, hive)
    # Commit linkage follows the gate and review state (bh-vx6qni.4): a submit refused on the
    # way to review=pending then leaves no linkage behind, only what its refusal names.
    api._record_submit_commits(bead, main, entry, branch, base)
    # The gate + local review state above are submit's acceptance boundary. Reap before the
    # best-effort remote state push so a remote warning cannot retain already-accepted backups.
    _reap_accepted_safety_refs(api, entry, branch, labels=("refine",), boundary="submit")
    # `hive.sync.single_pusher` (bh-kptl2v): submit requests an IMMEDIATE flush from the pusher
    # instead of pushing; off, it pushes exactly as before.
    api._push_state(cfg, main, actor, f"submit {bead} @ {sha}", entry=entry, immediate=True)
    api.otel.count_bead_transition("review_pending", {"bh.review.gate": gate})
    verb = "reused open" if reuse else "opened"
    api.typer.echo(f"✓ submitted {bead} @ {sha} — {verb} {gate} review gate (worktree left intact)")
    # The advisory remote lane (bh-8uqmq8): only after the local keys passed and the gate opened,
    # without waiting for the run. Off by default; a failure is a warning, never a refusal.
    api.work_show.start_advisory_lane(cfg, entry, main, bead, branch, actor)
    # The predicted merge tree's remote runs (trust ADR Amendment PE.4; `predispatch`, off by
    # default): without waiting; a failure is a note, never a refusal.
    if work_predispatch.configured(cfg) and override is None:
        _send_ahead(api, cfg, entry, main, bead, branch, data)


def _send_ahead(api, cfg, entry, main, bead, branch, data) -> None:
    integration = api.config.integration_branch(cfg, entry)

    def eligible() -> bool:
        base = api.worktree.integration_base(entry, bead, integration, data)
        return work_merge.predispatch_eligible(api, cfg, entry, main, bead, base, integration)

    work_predispatch.send(
        api, cfg, entry, main, bead=bead, branch=branch, base=integration, eligible=eligible
    )


def pair_before_state(api, cfg, entry, main, beads, sha, worktree, verb):
    """Rule P (M14 D2) at a verb boundary: push the backups or exit 1 with nothing written."""
    try:
        work_backup.pair(
            cfg=cfg,
            entry=entry,
            main=main,
            beads=beads,
            sha=sha,
            verb=verb,
            cwd=worktree if worktree is not None else main,
            worktree=worktree,
            echo=api.typer.echo,
        )
    except work_backup.PairingRefused as exc:
        api.typer.echo(f"✗ {exc}", err=True)
        raise api.typer.Exit(1) from None


def _reap_accepted_safety_refs(api, entry, branch, *, labels, boundary):
    """Best-effort exact-ref cleanup after a lifecycle boundary has accepted the branch."""
    reaped, failed = api.worktree.delete_safety_refs(entry, branch, labels=labels)
    if reaped:
        api.typer.echo(f"  reaped {len(reaped)} accepted safety ref(s) after {boundary}")
    if failed:
        api.typer.echo(
            f"⚠ {boundary} succeeded but safety ref cleanup was refused for: " + ", ".join(failed),
            err=True,
        )


def impl__record_submit_commits(api, bead, main, entry, branch, base):
    try:
        shas = api.worktree.commit_shas(entry, branch, base)
        if shas:
            api.git_linkage.record_commits(bead, main, shas)
    except Exception as exc:
        api.typer.echo(f"⚠ failed to record commit linkage for {bead}: {exc}", err=True)


def impl__guard_submit_worktree(api, bead, main, target):
    if target.exists():
        return
    grp = api.work_group.batch_label(api.bd.show(bead, main))
    if grp:
        api.typer.echo(api._batch_member_procedure_msg(bead, grp), err=True)
    else:
        api.typer.echo(f"✗ no worktree for {bead} — claim it first", err=True)
    raise api.typer.Exit(1)


def impl__resolve_submit_actor(api, cfg, entry, target, bead, main, as_, hive=""):
    authority = api.claim_authority.get_authority(api.config.claim_authority(cfg, entry))
    record = authority.read(target)
    claim_holder = record.seat if authority.verify(record, "submit", "") else ""
    actor = api.identity.resolve_actor(
        api.work_logic.opt_str(as_),
        claim_holder or api.config.work_identity(cfg, entry)["name"] or "",
    )
    data = api.work_lifecycle.admit_submission(cfg, hive, entry, main, bead, actor)
    if not api.worktree.in_bead_worktree(target):
        api.typer.echo(
            "WARNING: cwd is not the bead worktree — ensure all changes are committed.\n"
            f'  → cd "{target}"  # work happens in the worktree, NOT the main clone',
            err=True,
        )
    return actor, data


def impl__guard_claim_fence(api, cfg, entry, target, hive):
    authority = api.claim_authority.get_authority(api.config.claim_authority(cfg, entry))
    api.guard.guard_claim_epoch(authority.read(target), hive, cfg=cfg, verb="work submit")


def impl__guard_submit_ready(api, entry, target, branch, bead, cfg, data=None):
    if not api.worktree.is_clean(target):
        api.typer.echo("✗ working tree not clean — commit or discard changes first", err=True)
        raise api.typer.Exit(1)
    cur = api.worktree.current_branch(target)
    if cur != branch:
        api.typer.echo(f"✗ on branch {cur or '(detached)'}, expected {branch}", err=True)
        raise api.typer.Exit(1)
    base = api.worktree.measuring_base(cfg, entry, bead, data, fetch=True, strict=True)
    data = data if data is not None else api.bd.show(bead, api.registry.hive_dir(entry))
    # Leaf budget counts only the child's own first-parent line (bh-sl7w0); an epic is audited
    # over its whole reviewed graph by epic_history_policy, so it keeps the full range.
    count, subjects = api.worktree.history(entry, branch, base, first_parent=not api._is_epic(data))
    limit = api.config.max_commits(cfg, entry)
    if api._is_epic(data):
        policy = api.work_logic.epic_history_policy(
            entry,
            api.registry.hive_dir(entry),
            bead,
            branch,
            base,
            limit,
            api.config.integration_branch(cfg, entry),
        )
        if not policy["valid"]:
            api.typer.echo(
                "✗ epic history topology is not fully attributable to reviewed direct-child "
                "integrations:\n  "
                + "\n  ".join(policy["errors"])
                + api.work_logic.spine_refresh_hint(bead, policy["errors"]),
                err=True,
            )
            raise api.typer.Exit(1)
        limit = int(policy["effective_max_commits"])
        api.typer.echo(
            f"· epic history policy: {policy['basis']} (configured leaf max "
            f"{policy['configured_max_commits']})"
        )
    ok, msg = api._history_ok(count, subjects, limit)
    if not ok:
        api.typer.echo(f"✗ {msg}", err=True)
        raise api.typer.Exit(1)
    return base


def impl__warn_submit_release_hint(api, bead, main, entry, branch, base, data=None):
    warn = api.work_logic.reconcile_release_hint(
        api.work_logic.release_hint(data if data is not None else api.bd.show(bead, main)),
        api.worktree.commit_messages(entry, branch, base),
    )
    if warn:
        api.typer.echo(f"⚠ {warn}", err=True)


def impl__validate_submit_checkout(api, entry, branch, cfg, bead=None, override=None):
    main = api.registry.hive_dir(entry)
    sha = api.worktree._branch_sha(entry, branch)
    tree = api.validation_ledger.tree_of(entry, sha)
    command = api.config.validate_cmd(cfg, entry, "submit")
    command_hash = api.validation_ledger.cmd_hash(command)
    if override is not None:
        v_start = api.time.perf_counter()
        try:
            validation_bypass.record_override(
                cfg,
                entry,
                override,
                sha=sha,
                tree=tree,
                command=command,
                branch=branch,
                audit=lambda event: validation_bypass.write_bead_event(api.bd, main, event),
            )
        except (validation_bypass.OverrideRefused, validation_bypass.BypassAuditError) as exc:
            api.typer.echo(f"✗ {exc} — nothing submitted", err=True)
            raise api.typer.Exit(1) from None
        api.otel.record_validation_duration(
            api.time.perf_counter() - v_start,
            {
                "bh.work.phase": "submit",
                "bh.validation.result": "bypassed",
                "bh.hive": api._hive(entry),
            },
        )
        return
    if validation_bypass.enabled(cfg, entry):
        v_start = api.time.perf_counter()
        rc = api.worktree.clean_checkout(
            entry,
            branch,
            command,
            cfg=cfg,
            reuse=False,
            bead=bead,
            phase="submit",
        )
        api.otel.record_validation_duration(
            api.time.perf_counter() - v_start,
            {
                "bh.work.phase": "submit",
                "bh.validation.result": api._vres(rc),
                "bh.hive": api._hive(entry),
            },
        )
        if rc != 0:
            api.typer.echo(f"✗ validation bypass failed (exit {rc}) — nothing submitted", err=True)
            raise api.typer.Exit(1)
        return
    observed_active_run_id = None
    for active in api.validation_records.running_runs(main, bead=bead, tree=tree):
        owner = active.get("owner") or {}
        pid = owner.get("pid")
        token = owner.get("start_token")
        owner_dead = False
        if owner.get("host") == api.host.host_id() and isinstance(pid, int):
            owner_dead = not api.worktree._pid_alive(pid)
            if not owner_dead:
                owner_dead = api.worktree._pid_state(pid).upper().startswith("Z")
            if not owner_dead and token:
                current_token = api.worktree._pid_start(pid)
                owner_dead = bool(current_token and current_token != token)
        if owner_dead:
            api.validation_records.abandon_run(main, active["run_id"], reason="owner_dead")
            api.typer.echo(
                f"⚠ validation run {active['run_id']} owned by pid {pid} "
                f"(start {token or 'unprobeable'}) was abandoned after owner death; retrying"
            )
            continue
        details = (
            f"run {active['run_id']} owned by pid {pid} (start {token or 'unprobeable'}), "
            f"phase {active.get('phase') or 'validation'}"
        )
        api.typer.echo(f"  → validation already active: {details}; waiting for that run")
        if active.get("command_hash") != command_hash:
            api.typer.echo(
                f"⚠ submit command conflicts with active {details}; wait for it or confirm its "
                "owner is dead before retrying. Use `bh work check`, not raw `just check`, when "
                "you intend to seed a reusable pre-submit verdict.",
                err=True,
            )
            raise api.typer.Exit(api.RETRYABLE_VALIDATION_EXIT)
        # Preserve the exact blocker across the orchestration boundary. The leader may complete
        # after this observation but before clean_checkout takes its own prior snapshot; without
        # this identity that ordering degrades into ordinary historical reuse and loses the
        # coalesced outcome the submit actually waited for.
        observed_active_run_id = active["run_id"]
    v_start = api.time.perf_counter()
    selective = getattr(api, "selective_validation", None)
    if selective is not None and selective.configured(cfg, entry):
        base = api.worktree.measuring_base(cfg, entry, bead, fork_of=branch)
        from .validation_key_runner import CheckoutKeyRunner

        # The same group-capable runner check and finish hand the evaluator (bh-dub6mf): under
        # engine local the pending keys run side by side within the broker's CPU / Dolt budget,
        # so submit pays its longest key, not their sum. Calling it is the old per-key lambda.
        rc = selective.run(
            entry,
            cfg,
            base_rev=base,
            head_rev=branch,
            phase="submit",
            legacy_cmd=command,
            repo_path=str(api.worktree.clone_for_branch(entry, branch)),
            target_ref=branch,
            runner=CheckoutKeyRunner(
                api.worktree,
                entry,
                branch,
                cfg=cfg,
                reuse=True,
                bead=bead,
                phase="submit",
                target_ref=branch,
            ),
        )
    else:
        rc = api.worktree.clean_checkout(
            entry,
            branch,
            command,
            reuse=True,
            bead=bead,
            phase="submit",
            observed_active_run_id=observed_active_run_id,
            target_ref=branch,
        )
    api.otel.record_validation_duration(
        api.time.perf_counter() - v_start,
        {
            "bh.work.phase": "submit",
            "bh.validation.result": api._vres(rc),
            "bh.hive": api._hive(entry),
        },
    )
    if not validation_bypass.is_bypassed(rc):
        api.otel.count_validation(rc == 0, {"bh.work.phase": "submit"})
    if rc == api.RETRYABLE_VALIDATION_EXIT:
        api.typer.echo(
            f"⚠ validation could not complete (exit {rc}) — a network dependency was "
            "unreachable; nothing submitted. This is NOT a policy verdict — retry "
            "`bh work submit` once connectivity recovers.",
            err=True,
        )
        raise api.typer.Exit(rc)
    if rc != 0:
        api.typer.echo(
            f"✗ clean-checkout validation failed (exit {rc}) — nothing submitted", err=True
        )
        raise api.typer.Exit(1)


def _submit_opens_pr(entry, gate) -> bool:
    """True iff this submit owns the review PR: a `gh:pr` gate waits on a PR merge, so submit
    opens (or adopts) that PR itself (bh-srb1r). A contribution (kind=external) hive is excluded —
    its PR targets the upstream from the fork, which is the contribution plane's job."""
    return gate == "gh:pr" and str((entry or {}).get("kind", "")) != "external"


def impl__guard_submit_pr_capable(api, entry):
    """Refuse a `gh:pr` submit up front — before anything is pushed or gated — when no PR can be
    opened: `gh` missing or the hive not GitHub-backed. Otherwise the gate would wait on a PR
    that never exists."""
    if not api.ghpr.available():
        api.typer.echo(
            "✗ work.review_gate is 'gh:pr' but `gh` is not on PATH — install gh or use another "
            "review gate; nothing submitted",
            err=True,
        )
        raise api.typer.Exit(1)
    if not api.ghpr.is_github(entry) or not api.ghpr.repo_slug(entry):
        api.typer.echo(
            "✗ work.review_gate is 'gh:pr' but this hive is not a GitHub repo — nothing submitted",
            err=True,
        )
        raise api.typer.Exit(1)


def impl__open_submit_pr(api, cfg, entry, main, bead, branch):
    """Open — or adopt the already-open — PR for the pushed bead branch and return its
    ``{number, url}`` row. Idempotent across resubmits: an open PR whose head is ``branch`` is
    reused, never duplicated. The base is the bead's integration base (the branch `merge` would
    land it on). A failed `gh pr create` refuses the submit before any gate is opened, so a bead is
    never review=pending behind a gate with nothing to observe."""
    pr = api.ghpr.open_pr_for(entry, branch)
    if pr:
        api.typer.echo(f"• {api._pr_ref(pr)} already open for {branch} — adopting it")
        return pr
    base = api.worktree.integration_base(entry, bead, api.config.integration_branch(cfg, entry))
    data = api.bd.show(bead, main) or {}
    title = str(api._first(data, "title") or bead)
    acceptance = api._first(data, "acceptance_criteria", "acceptance") or ""
    body = f"Review for {bead} ({branch} → {base}) via `work.review_gate: gh:pr`."
    if acceptance:
        body += f"\n\n## Acceptance\n{acceptance}"
    rc, out = api.ghpr.create_pr(entry, base, branch, title, body)
    pr = api.ghpr.pr_from_url(out) if rc == 0 else {}
    if not pr.get("number"):
        api.typer.echo(f"✗ `gh pr create` failed — nothing submitted:\n{out}", err=True)
        raise api.typer.Exit(1)
    api.typer.echo(f"• opened {api._pr_ref(pr)} for {branch} → {base}")
    return pr


def impl__open_submit_gate(api, cfg, entry, bead, branch, main, sha, actor="", hive=""):
    gate = api.config.review_gate(cfg, entry)
    opens_pr = _submit_opens_pr(entry, gate)
    if opens_pr:
        impl__guard_submit_pr_capable(api, entry)
    done = "validation ran and any backup push stands"
    if gate.startswith("gh:") or str(entry.get("kind", "")) == "external":
        remote = api.config.push_remote(cfg, entry)
        api._guard_fork_remote(entry, remote)
        if api.worktree.push_branch(entry, branch, remote) != 0:
            api.typer.echo("✗ failed to push branch for review — nothing submitted", err=True)
            raise api.typer.Exit(1)
        done += f", and {branch} was pushed to {remote}"
    if not opens_pr:
        reuse = api.work_logic.ensure_review_gate(main, bead, sha, gate, done=done)
        _mark_submitted(api, cfg, hive, entry, main, bead, sha, actor, reuse)
        return (gate, reuse)
    pr = impl__open_submit_pr(api, cfg, entry, main, bead, branch)
    ref = api._pr_ref(pr)
    reuse = api.work_logic.ensure_review_gate(
        main,
        bead,
        sha,
        gate,
        reason=f"bh:review {sha} {ref}",
        await_id=str(pr["number"]),
        done=f"{done}, and {ref} is open (a resubmit adopts it)",
    )
    # The PR is now the bead's landing vehicle: record the same `landing=pr-pending` condition
    # the merge/finish PR path records, so `work land` completes it once GitHub merges the PR.
    if (
        api.bd_cli.routes(main).issue_set_state(bead, "landing=pr-pending", reason=ref).returncode
        != 0
    ):
        api.typer.echo(
            "⚠ PR opened but failed to record landing=pr-pending — set it by hand", err=True
        )
    _mark_submitted(api, cfg, hive, entry, main, bead, sha, actor, reuse)
    return (gate, reuse)


def _mark_submitted(api, cfg, hive, entry, main, bead, sha, actor, reuse):
    """``review=pending`` behind the now-open review gate; when that write is refused, resolve
    the gate THIS submit opened, so no orphan open gate is left behind a bead that never reached
    review, and say what was written (bh-vx6qni.4). A gate reused from an earlier submit of the
    same sha was not written by this one and stays open (a resubmit reuses it again)."""
    try:
        api.work_lifecycle.mark_submitted(cfg, hive, entry, main, bead, sha, actor)
    except api.typer.Exit:
        _report_refused_review_state(api, main, bead, sha, reuse)
        raise


def _report_refused_review_state(api, main, bead, sha, reuse):
    """Say what the refused submit left written: the gate it opened (resolved again when it can
    be), or the reused one, and the gates it superseded for `sha`, which stay resolved."""
    open_gates, resolved = api.work_logic.review_gates(bead, main)
    opened = [
        str(g.get("id") or "?")
        for g in open_gates
        if f"review {sha}" in str(g.get("description") or "")
    ]
    names = ", ".join(opened)
    superseded = ", ".join(
        str(g.get("id") or "?")
        for g in resolved
        if str(g.get("close_reason") or "").strip() == f"superseded by resubmit {sha}"
    )
    none_linked = "this submit recorded no commit linkage"
    if superseded:
        none_linked = (
            f"superseded review gate(s) {superseded} stay resolved for {sha}; {none_linked}"
        )
    if reuse:
        api.typer.echo(
            f"  review gate {names or '?'} was already open for {sha} before this submit and "
            f"stays open (a resubmit reuses it); {none_linked}",
            err=True,
        )
        return
    if not opened:
        api.typer.echo(
            f"  written: a review gate for {sha}, which could not be listed again, so it may "
            f"still be open (a resubmit of the same sha reuses it); {none_linked}",
            err=True,
        )
        return
    left = []
    for gate_id in opened:
        res = api.bd_cli.routes(main).gate_resolve(
            gate_id, reason=f"submit {sha} refused before review=pending"
        )
        if res.returncode != 0:
            left.append(gate_id)
    if left:
        api.typer.echo(
            f"  written: review gate {names} for {sha}; could not resolve {', '.join(left)} "
            f"again, so it stays open (a resubmit of the same sha reuses it); {none_linked}",
            err=True,
        )
    else:
        api.typer.echo(
            f"  written: review gate {names} for {sha}, resolved again — no open review gate "
            f"is left; {none_linked}",
            err=True,
        )
