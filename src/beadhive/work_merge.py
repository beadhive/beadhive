"""Molecule, bead, and PR landing orchestration.

The stable :mod:`beadhive.work` facade supplies mutable collaborators explicitly on every
call, while merge-slot serialization and integration primitives remain owned by their existing
policy modules.
"""

from __future__ import annotations

import contextlib
import re

from . import (
    validation_bypass,
    work_backup,
    work_local_lock,
    work_shared_land,
)
from .modules.work.application import container_probe as work_container_probe
from .modules.work.application import finish_exact as work_finish_exact
from .modules.work.application import land_proof as work_land_proof
from .modules.work.application import predispatch as work_predispatch


def impl__delete_branch(api, main, branch):
    """Best-effort delete of a landed molecule branch. The molecule already landed, so a failure
    here only warns (leaving a stale ref the coordinator can drop). GIT_* dir-pointing env is
    scrubbed so our explicit `-C <main>` always wins."""
    env = {k: v for k, v in api.os.environ.items() if not k.startswith("GIT_")}
    res = api.run(
        ["git", "-C", str(main), "branch", "-d", branch], check=False, capture=True, env=env
    )
    if res.returncode != 0:
        api.typer.echo(f"⚠ landed but failed to delete {branch} — delete it manually", err=True)


def impl__rollback_or_keep(api, entry, main, base, pre, slot_attrs, merged):
    """Handle a RED post-merge re-validation while still holding the slot: roll `base` back to its
    pre-merge sha `pre` IFF the branch is safe to rewrite (local/unpushed) and that undoes this
    land's own merge `merged` and nothing else (`worktree.undo_issue`), else leave the merge
    bubble standing (a shared/pushed branch is fixed FORWARD, never reset). Emits the
    rolled_back/red_kept merge-outcome metric. Returns True iff the tip was rolled back — the caller
    renders the (site-specific) message and any bead bounce."""
    base_clone = api.worktree.clone_for_branch(entry, base)
    rolled = (
        api.worktree.safe_to_rewrite(main, base)
        and not api.worktree.undo_issue(base_clone, base, merged, pre)
        and api.worktree.reset_hard(base_clone, pre) == 0
    )
    how = "rolled_back" if rolled else "red_kept"
    api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": how})
    return rolled


def impl__pr_ref(api, pr):
    """The human/bd-facing 'PR #<n> <url>' handle for a gh PR row."""
    num = str((pr or {}).get("number") or "").strip()
    url = str((pr or {}).get("url") or "").strip()
    return " ".join(x for x in (f"PR #{num}" if num else "PR", url) if x)


def impl__close_swarm_bead(api, epic, main):
    """Close the swarm orchestration bead(s) created over `epic` at kickoff (bh-7tno): without
    this every landed molecule leaves one permanent open type:molecule bead behind, silting up
    `work list` until a manual groom sweep. Best-effort — a failure warns, never unwinds a
    completed land. Batched into ONE `bd close` for every still-open match (`bd close` accepts
    multiple ids) instead of a subprocess-per-swarm loop."""
    data = api.bd_cli.routes(main).swarm_list()
    swarms = data.get("swarms") if isinstance(data, dict) else None
    ids = [
        str(sw.get("id") or "")
        for sw in swarms or []
        if str(sw.get("epic_id")) == epic and str(sw.get("status", "")) != "closed" and sw.get("id")
    ]
    if not ids:
        return
    if api.bd_cli.routes(main).issue_close(ids, reason=f"molecule {epic} landed").returncode != 0:
        api.typer.echo(
            f"⚠ landed but failed to close swarm bead(s) {', '.join(ids)} — close manually",
            err=True,
        )


def impl__pr_merge_gates(api, bead, main):
    """The OPEN gates a PR landing of `bead` opened itself (`is_own_pr_merge_gate`): the ones a
    re-run reuses and `work land` resolves."""
    return [
        g
        for g in api.work_logic._bead_gates(bead, main)
        if str(g.get("status")) == "open" and api.work_logic.is_own_pr_merge_gate(g)
    ]


def impl__ensure_pr_gate(api, main, bead, ref, await_id=""):
    """Idempotently open the bd `gh:pr` gate that blocks `bead` until its landing PR merges —
    bd's own gate check/discover watcher machinery can resolve it, and `work land` resolves any
    survivor at close. Reuses an already-open pr-merge gate on re-runs (submit's reuse rule).
    `await_id` (the PR number) is what bd's gh:pr checker waits on (bh-srb1r)."""
    gates = api._pr_merge_gates(bead, main)
    if gates:
        api.typer.echo(f"• gh:pr gate {gates[0].get('id')} already open for {bead} — reusing it")
        return
    g = api.bd_cli.routes(main).gate_create(
        bead, "gh:pr", f"pr-merge {ref}", await_id=str(await_id or "")
    )
    if g.returncode != 0:
        opened = [
            gg
            for gg in api._pr_merge_gates(bead, main)
            if f"pr-merge {ref}" in str(gg.get("description") or "")
        ]
        if not opened:
            api.typer.echo(
                "✗ PR opened but failed to open the gh:pr gate — re-run the merge to retry",
                err=True,
            )
            raise api.typer.Exit(1)
        api.typer.echo(
            "· gh:pr gate opened without a blocking dep (bd refuses blocks edges onto epics)"
        )


def impl__open_landing_pr(api, cfg, entry, main, bead, data, branch, base):
    """The `work.landing: pr` boundary — landing onto the SHARED integration branch of a
    PR-only-main repo. Instead of a local --no-ff merge: push the branch (work.push_remote) and
    open a GitHub PR against `base` (title from the bead digest, body carries id + acceptance),
    record the PR on the bead, and leave the bead/epic OPEN in a `landing=pr-pending` condition
    behind a `gh:pr` gate. CI on the PR takes over the postland-validation role; the close (with
    the squash-proof close_reason) fires from `work land` once GitHub reports the PR merged.
    Idempotent: a re-run reuses the open PR and its gate."""
    if not api.ghpr.available():
        api.typer.echo(
            "✗ work.landing is 'pr' but `gh` is not on PATH — install gh or set landing: local",
            err=True,
        )
        raise api.typer.Exit(1)
    remote = api.config.push_remote(cfg, entry)
    api._guard_fork_remote(entry, remote)
    if api.worktree.push_branch(entry, branch, remote) != 0:
        api.typer.echo(f"✗ failed to push {branch} to {remote} — nothing landed", err=True)
        raise api.typer.Exit(1)
    pr = api.ghpr.open_pr_for(entry, branch)
    if pr:
        api.typer.echo(f"• {api._pr_ref(pr)} already open for {branch} — reusing it")
    else:
        title = str(api._first(data, "title") or bead)
        acceptance = api._first(data, "acceptance_criteria", "acceptance") or ""
        body = f"Lands {bead} ({branch} → {base}) via `work.landing: pr`."
        if acceptance:
            body += f"\n\n## Acceptance\n{acceptance}"
        rc, out = api.ghpr.create_pr(entry, base, branch, title, body)
        if rc != 0:
            api.typer.echo(f"✗ `gh pr create` failed — nothing landed:\n{out}", err=True)
            raise api.typer.Exit(1)
        pr = api.ghpr.pr_from_url(out)
    ref = api._pr_ref(pr)
    api._ensure_pr_gate(main, bead, ref, await_id=str(pr.get("number") or ""))
    if (
        api.bd_cli.routes(main).issue_set_state(bead, "landing=pr-pending", reason=ref).returncode
        != 0
    ):
        api.typer.echo(
            "⚠ PR opened but failed to record landing=pr-pending — set it by hand", err=True
        )
    api.otel.count_bead_transition("pr_pending")
    api.typer.echo(
        f"✓ opened {ref} for {bead} ({branch} → {base}); bead stays OPEN (pr-pending) — "
        f"`{api.config.BINARY_ALIAS} work land {bead}` once the PR merges"
    )


def impl__guard_molecule_children(api, epic, main):
    """Guard the molecule is complete — every child closed, except a REPORT child (an adopted origin
    report linked child-of the epic as PROVENANCE, not molecule work) — it carries no acceptance
    and never gets worked/closed on its own, so it must never gate the land. The role is
    `adopt.is_report_child` (binding + `intake:` disposition), never an `origin:` label: an OPEN
    accepted-in-place report child is work and blocks the land (bh-l1m3p). Returns the origin-report
    children (the intended jf5k/jey0 behavior: the report rides the epic to completion) for the
    caller to auto-close once the epic lands. Children come from `bd.children`, which trusts the
    parent EDGE — bd's own `--parent` matches by dotted-id PREFIX, so a bead detached from this
    epic used to gate the land forever on the strength of its id alone (bh-89mrf)."""
    children = api.bd.children(epic, main)
    if not isinstance(children, list):
        api.typer.echo(f"✗ cannot list children of {epic} — refusing to land", err=True)
        raise api.typer.Exit(1)
    origin_reports = [c for c in children if api.adopt.is_report_child(c)]
    open_kids = [
        str(c.get("id"))
        for c in children
        if str(c.get("status", "")) != "closed" and not api.adopt.is_report_child(c)
    ]
    if open_kids:
        api.typer.echo(
            f"✗ molecule {epic} incomplete — open child issue(s): {', '.join(open_kids)}", err=True
        )
        raise api.typer.Exit(1)
    return origin_reports


def _guard_epic_gates(api, cfg, entry, epic, main, *, rows=None):
    """Refuse a molecule land while a gate naming `epic` is open (bh-6strrt): broad on purpose, as
    for one bead (`impl__guard_bead_merge_gates`). bd cannot wire a blocks edge onto an epic, so
    these gates hold nothing back by themselves. The PR landing's own `pr-merge` gate is open by
    design, and a re-run must get past it."""
    landing_pr = api.config.work_landing(cfg, entry) == "pr"
    gate_lines = api.work_logic.open_gate_lines(epic, main, own_pr_merge=landing_pr, rows=rows)
    if gate_lines:
        api.typer.echo(
            f"✗ {epic}: open gate(s) block the land:\n" + "\n".join(gate_lines), err=True
        )
        raise api.typer.Exit(1)


def impl__guard_molecule_land_base(api, entry, epic, integration):
    """Recursive land (xn3o.7): resolve the land target one tier up via the integration_base climb,
    so `finish <container>` lands wt/bead/epic/<container> onto its nearest container ancestor —
    a top-level epic onto main (byte-identical to the old hardcoded target), a nested epic
    <ws>.<epic> onto its workstream container. Guards a container parent-link ambiguity and a
    closed-epic land target before resolving."""
    conflict = api.worktree.container_conflict(entry, epic, integration)
    if conflict:
        id_base, link_base = conflict
        api.typer.echo(
            f"✗ {epic}: container ambiguity — the dotted id resolves to {id_base} but the "
            f"parent-child link resolves to {link_base}. A re-parent/split left both containers "
            "live; refusing to land onto a guessed container. Reconcile the parent link, retry.",
            err=True,
        )
        raise api.typer.Exit(1)
    base = api.worktree.integration_base(entry, epic, integration)
    if api.worktree.container_epic_closed(entry, base):
        api.typer.echo(
            f"✗ {epic}: land target {base} belongs to a CLOSED epic — refusing to resurrect "
            f"a landed container. Re-parent {epic} onto a live container and retry.",
            err=True,
        )
        raise api.typer.Exit(1)
    return base


def impl__open_molecule_pr(
    api, cfg, entry, main, epic, epic_data, mol_branch, base, mode, override=None
):
    """PR-only-main landing (work.landing: pr): a molecule landing onto the SHARED integration
    branch publishes as a PR instead of local-merging. The assembled molecule is still validated
    from a clean checkout first (a red molecule never reaches the PR either); the
    postland/combined validation role passes to CI on the PR. Reuses an exact-tree verdict on the
    same terms as the local-land path (`_validate_molecule_checkout`)."""
    if mode == "loose" and override is not None:
        api.typer.echo(
            "✗ validation override requested, but molecule validation is disabled by "
            "work.validation=loose",
            err=True,
        )
        raise api.typer.Exit(1)
    if mode != "loose":
        command = api.config.validate_cmd(cfg, entry, "molecule")
        if override is not None:
            sha = api.worktree._branch_sha(entry, mol_branch)
            tree = api.validation_ledger.tree_of(entry, sha)
            try:
                validation_bypass.record_override(
                    cfg,
                    entry,
                    override,
                    sha=sha,
                    tree=tree,
                    command=command,
                    branch=mol_branch,
                    audit=lambda event: validation_bypass.write_bead_event(api.bd, main, event),
                )
            except (validation_bypass.OverrideRefused, validation_bypass.BypassAuditError) as exc:
                api.typer.echo(f"✗ {exc} — no PR opened", err=True)
                raise api.typer.Exit(1) from None
            rc = validation_bypass.BYPASSED_EXIT
        else:
            rc = api.worktree.clean_checkout(
                entry, mol_branch, command, cfg=cfg, reuse=True, phase="molecule", target_ref=base
            )
        if not getattr(rc, "bypassed", False):
            api.otel.count_validation(rc == 0, {"bh.work.phase": "molecule"})
        if rc != 0:
            api.typer.echo(f"✗ molecule validation failed (exit {rc}) — no PR opened", err=True)
            raise api.typer.Exit(rc)
    _guard_epic_gates(api, cfg, entry, epic, main)  # one may have opened while validating
    api._open_landing_pr(cfg, entry, main, epic, epic_data, mol_branch, base)


def impl__validate_molecule_checkout(
    api, entry, mol_branch, cfg, mode, override=None, target_ref=None
):
    """Validate the ASSEMBLED molecule from a clean checkout before landing — the land must not
    depend on dirty local state, and a red molecule never reaches the integration line. `loose`
    trusts the per-bead submits and skips even this. Raises on a red result.

    `reuse=True` — LANDING-BOUNDARY REUSE, ADR Decision 4 (bh-ku9n9.17). The ledger is keyed on
    (TREE, cmd_hash) since bh-ku9n9.3, so a hit IS the exact-tree-match test and nothing else can
    hit: same patch on a different base, a subtree, a moved base, a changed command, a stale entry
    and a red verdict all miss and run the gate for real. That is the whole condition Decision 4
    relaxes to, so there is deliberately no second tree comparison layered on top of the key —
    one source of truth for "same bytes", and it is the lookup. The last bead to land onto
    mol/<epic> already validated this exact tree; re-running it here proves nothing new."""
    if mode == "loose":
        if override is not None:
            api.typer.echo(
                "✗ validation override requested, but molecule validation is disabled by "
                "work.validation=loose",
                err=True,
            )
            raise api.typer.Exit(1)
        return
    v_start = api.time.perf_counter()
    command = api.config.validate_cmd(cfg, entry, "molecule")
    if override is not None:
        sha = api.worktree._branch_sha(entry, mol_branch)
        tree = api.validation_ledger.tree_of(entry, sha)
        try:
            validation_bypass.record_override(
                cfg,
                entry,
                override,
                sha=sha,
                tree=tree,
                command=command,
                branch=mol_branch,
                audit=lambda event: validation_bypass.write_bead_event(
                    api.bd, api.registry.hive_dir(entry), event
                ),
            )
        except (validation_bypass.OverrideRefused, validation_bypass.BypassAuditError) as exc:
            api.typer.echo(f"✗ {exc} — nothing landed", err=True)
            raise api.typer.Exit(1) from None
        rc = validation_bypass.BYPASSED_EXIT
    elif api.config.validation_bypass_enabled(cfg, entry):
        rc = api.worktree.clean_checkout(
            entry,
            mol_branch,
            command,
            cfg=cfg,
            reuse=False,
            phase="molecule",
            target_ref=target_ref,
        )
    elif api.selective_validation.configured(cfg, entry):
        base = api.config.integration_branch(cfg, entry)
        from .validation_key_runner import CheckoutKeyRunner

        rc = api.selective_validation.run(
            entry,
            cfg,
            base_rev=base,
            head_rev=mol_branch,
            phase="molecule",
            legacy_cmd=command,
            repo_path=str(api.worktree.clone_for_branch(entry, mol_branch)),
            target_ref=target_ref,
            runner=CheckoutKeyRunner(
                api.worktree,
                entry,
                mol_branch,
                cfg=cfg,
                reuse=True,
                phase="molecule",
                target_ref=target_ref,
            ),
        )
    else:
        rc = api.worktree.clean_checkout(
            entry,
            mol_branch,
            api.config.validate_cmd(cfg, entry, "molecule"),
            cfg=cfg,
            reuse=True,
            phase="molecule",
            target_ref=target_ref,
        )
    api.otel.record_validation_duration(
        api.time.perf_counter() - v_start,
        {
            "bh.work.phase": "molecule",
            "bh.validation.result": api._vres(rc),
            "bh.hive": api._hive(entry),
        },
    )
    if not getattr(rc, "bypassed", False):
        api.otel.count_validation(rc == 0, {"bh.work.phase": "molecule"})
    if rc != 0:
        api.typer.echo(f"✗ molecule validation failed (exit {rc}) — nothing landed", err=True)
        raise api.typer.Exit(rc)


def impl__postland_revalidate_molecule(
    api, cfg, entry, main, base, pre, mode, stale, epic, mol_branch, slot_attrs
):
    """Post-land re-validation of the integration tip. Runs under `conservative` always, and as a
    correctness backstop under `relaxed` when main moved (stale). Still holding the slot, so a red
    tip is reset to its pre-land sha before release — no one ever sees a broken main. Raises on an
    unrecoverable red result. Reuses an exact-tree verdict (Decision 4, see
    `_validate_molecule_checkout`): a land onto an UNMOVED base produces a merge commit whose tree
    is byte-identical to the molecule's, which the pre-land run just proved — and the `stale` arm
    above is exactly the case where the base MOVED, so that tree is new and the lookup misses.

    A run that raises (refused, interrupted) gave no verdict, so it is settled as such rather than
    left looking like a validated land (`work_land_proof.no_verdict`, bh-fb9e9r)."""
    merged = api.worktree.merged_tip(main, base, pre)
    try:
        vrc = _postland_molecule_rc(api, cfg, entry, base, mode, stale, epic, mol_branch)
    except BaseException as exc:
        work_land_proof.no_verdict(
            api,
            entry,
            main,
            base=base,
            pre=pre,
            merged=merged,
            subject=epic,
            verb=f"finish {epic}",
            slot_attrs=slot_attrs,
            exc=exc,
        )
        raise
    if vrc != 0:
        if api._rollback_or_keep(entry, main, base, pre, slot_attrs, merged):
            api.typer.echo(
                f"✗ post-land validation failed (exit {vrc}) — the integration tip is RED "
                f"after landing {epic} (main moved underneath it). Rolled {base} back to "
                f"{pre[:7]}; {mol_branch} preserved, epic still open. Rebase the molecule "
                f"on {base} and re-run the wrap-up.",
                err=True,
            )
        elif api.worktree.safe_to_rewrite(main, base):
            work_land_proof.landed_red(
                api,
                main,
                base=base,
                merged=merged,
                subject=epic,
                verb=f"finish {epic}",
                rc=vrc,
                kept=api.worktree.undo_issue(
                    api.worktree.clone_for_branch(entry, base), base, merged, pre
                ),
            )
        else:
            api.typer.echo(
                f"✗✗ post-land validation failed (exit {vrc}) — {base} is RED after "
                f"landing {epic} (main moved underneath it), and {base} is shared "
                "(pushed) so it is NOT rewritten. The merge bubble stands; epic left "
                "open. Fix forward: revert the bubble or land a follow-up fix.",
                err=True,
            )
        raise api.typer.Exit(vrc)


def _postland_molecule_due(mode, stale):
    """Whether ``work.validation`` owes a molecule land its post-land run."""
    return mode == "conservative" or (mode != "loose" and stale)


def _postland_molecule_rc(api, cfg, entry, base, mode, stale, epic, mol_branch):
    """The post-land validation exit code for a molecule land onto `base` (0 = green or skipped
    by ``work.validation``), counted; the red handling is the caller's. Shared by the local land
    (:func:`impl__postland_revalidate_molecule`) and the shared land (``work_shared_land``), so
    both run it under exactly the same mode and staleness conditions."""
    if _postland_molecule_due(mode, stale):
        command = api.config.validate_cmd(cfg, entry, "postland")
        if api.selective_validation.configured(cfg, entry) and (
            api.config.gate_model(cfg, entry) == "keys"
        ):
            # Key model: exact-tree reuse (unmoved base) and carry from the validated pre-land
            # molecule tree (moved base) via the evaluator; legacy never takes this branch.
            from .validation_key_runner import CheckoutKeyRunner

            vrc = api.selective_validation.run(
                entry,
                cfg,
                base_rev=mol_branch,
                head_rev=base,
                phase="postland",
                legacy_cmd=command,
                repo_path=str(api.worktree.clone_for_branch(entry, base)),
                target_ref=base,
                runner=CheckoutKeyRunner(
                    api.worktree,
                    entry,
                    base,
                    cfg=cfg,
                    reuse=True,
                    phase="postland",
                    target_ref=base,
                ),
            )
        else:
            vrc = api.worktree.clean_checkout(
                entry,
                base,
                command,
                cfg=cfg,
                reuse=True,
                phase="postland",
                target_ref=base,
            )
        if not getattr(vrc, "bypassed", False):
            api.otel.count_validation(vrc == 0, {"bh.work.phase": "postland"})
        return vrc
    if mode == "loose" and stale:
        api.typer.echo(
            f"⚠ main advanced under {epic}; skipping post-land revalidation per loose mode — "
            f"{base} may be red",
            err=True,
        )
    return 0


def _plain_closeable_reports(api, reports):
    """Ids of still-open origin reports an epic landing may close with a plain bead close.

    A BOUND report (it carries the intake ``intake.source`` document, i.e. it was imported from an
    external issue) is never one of them (bh-p28yo): its close is the intake close path's (the
    held close, the reply, the issue close, the completion record), and a plain `bd close` would
    skip all of it. The planner never adopts a bound report child-of an epic (it links `tracks`),
    so this only fires on a hand-made or legacy child-of edge; the report stays open and is warned
    about so it can be closed through `bh work` intake."""
    ids = []
    for r in reports:
        if str(r.get("status", "")) == "closed":
            continue
        if api.adopt.is_bound_report(r):
            api.typer.echo(
                f"⚠ origin report {r.get('id')} is bound to an external issue — not closed by the "
                "epic landing; close it through the intake close path",
                err=True,
            )
            continue
        ids.append(str(r.get("id")))
    return ids


def impl__close_molecule_origin_reports(api, origin_reports, epic, main):
    """Auto-close any adopted origin report now that its epic has landed: the report is
    provenance that rides the epic to completion, so it closes WITH the molecule rather than
    lingering open forever. Best-effort — a close failure only warns, never unwinds a completed
    land. Batched into ONE `bd close` for every still-open report (`bd close` accepts multiple
    ids) instead of a subprocess-per-report loop."""
    ids = _plain_closeable_reports(api, origin_reports)
    if not ids:
        return
    if (
        api.bd_cli.routes(main).issue_close(ids, reason=f"adopted epic {epic} landed").returncode
        != 0
    ):
        api.typer.echo(
            f"⚠ landed but failed to close origin report(s) {', '.join(ids)} — close manually",
            err=True,
        )


def impl__reconcile_landed_molecule(api, cfg, entry, main, epic, epic_data, mol_branch, base, hive):
    """Finish the bookkeeping half of a molecule land whose CODE already landed (bh-lvqs).

    The molecule twin of `_reconcile_landed_bead`, and the one with the least forgiving failure
    mode: `merge_no_ff` over an already-merged container succeeds with "Already up to date", so
    the old path could re-run forever, reporting nothing wrong while the epic stayed open and its
    seat worktree and container branch stayed alive. Reconcile does the tail the first run missed —
    close the epic, ride the origin reports and swarm bead down with it, tear the seat down, delete
    the container — and exits 0.

    A land whose validation never gave a verdict looks the same, so the epic is closed only once a
    green verdict covers the landed tree; without one the owed validation runs first
    (`work_land_proof.settle`, bh-fb9e9r). `loose` owes none."""
    origin_reports = api._guard_molecule_children(epic, main)
    slot_attrs = {"bh.merge.kind": "molecule", "bh.hive": api._hive(entry)}
    mode = api.config.validation_mode(cfg, entry)
    with api.work_group.merge_slot(main, slot_attrs, cfg=cfg, entry=entry):
        if not api.worktree.is_merged(entry, mol_branch, base):
            api.typer.echo(
                f"✗ {epic}: {mol_branch} is no longer contained by {base} (a concurrent finish "
                "completed or rolled it back) — nothing closed; re-run finish",
                err=True,
            )
            raise api.typer.Exit(1)
        why = "work.validation=loose owes it no validation"
        if _landed_by_pr(api, cfg, entry, base):
            why = "a PR landing is validated by its PR"
        elif mode != "loose":
            landed = work_land_proof.locate(api, main, branch=mol_branch, base=base)
            gates = work_land_proof.molecule_gates(
                api,
                cfg,
                entry,
                main,
                epic=epic,
                mol_branch=mol_branch,
                base=base,
                mode=mode,
                landed=landed,
            )
            why = work_land_proof.settle(
                api,
                cfg,
                entry,
                main,
                landed=landed,
                base=base,
                subject=epic,
                verb=f"finish {epic}",
                slot_attrs=slot_attrs,
                gates=[gates],
                revalidate=lambda _parent: _postland_molecule_rc(
                    api, cfg, entry, base, mode, True, epic, mol_branch
                ),
                rolled_back=lambda: (
                    f"{mol_branch} preserved, epic still open. Rebase the molecule on {base} and "
                    "re-run the wrap-up."
                ),
            )
        _pair_container_or_exit(api, cfg, entry, main, epic, base)
        closed, kept = api.work_logic.close_merged_outcome(
            epic, main, "molecule landed", data=epic_data
        )
        if closed:
            _milestone_merged(
                api,
                cfg,
                entry,
                main,
                base,
                api.config.integration_branch(cfg, entry),
                [epic],
                hive,
                molecule=epic,
            )
        if not kept:
            api._close_molecule_origin_reports(origin_reports, epic, main)
            api._close_swarm_bead(epic, main)
            # The seat goes first: a checked-out branch cannot be deleted, so a kept seat keeps it.
            reclaimed = api.worktree.reclaim_merged(hive, epic)
            if reclaimed:
                api._delete_branch(api.worktree.clone_for_branch(entry, base), mol_branch)
    if kept:
        api.typer.echo(api.work_logic.kept_open_line(epic, kept))
        return
    if not closed:
        assignee = str(epic_data.get("assignee") or "").strip()
        api.typer.echo(
            f"✗ molecule {epic} is ALREADY LANDED ({mol_branch} → {base}) but {epic} "
            f"could not be closed{f' (assignee {assignee!r})' if assignee else ''} — close it "
            f"manually; the molecule is on {base}, do NOT re-land it",
            err=True,
        )
        raise api.typer.Exit(1)
    api.work_logic.report_open_gates(epic, main)
    cleaned = ", tore down the seat, deleted the container" if reclaimed else ""
    api.typer.echo(
        f"✓ molecule {epic} was already landed ({mol_branch} → {base}) — reconciled "
        f"bookkeeping (closed {epic}{cleaned}; no re-merge); {why}"
    )
    _durable_push(api, cfg, main, f"finish {epic}")


def _durable_push(api, cfg, main, message):
    """`finish` is a durable verb (hive.sync, bh-midl0; partitioning ADR condition 18): it
    publishes the epic's close synchronously once the molecule has landed — never ahead of the
    commits it describes. Best-effort like submit's push: a failure warns and never unwinds the
    completed land. With `hive.sync.single_pusher` on (bh-kptl2v) it commits and requests an
    IMMEDIATE flush from the pusher instead, and returns without the 7-10 min push."""
    api._push_state(cfg, main, "", message, immediate=True)


def _publish_nonwriter_merge(api, cfg, entry, main, bead):
    """A non-writer frame's merge (open + shared, bh-vx6qni.5; write audit NEW-2) closed the bead
    and recorded its linkage on this frame's own replica only. Publish them to the frame ref now,
    after the land's push is confirmed (condition 18: never ahead of the commits they describe),
    so the writer's frame-ref merge does not see main landed with the bead still open.
    Best-effort like ``_push_state``; a writer frame or any other mode publishes exactly as before
    (nothing). With ``hive.sync.single_pusher`` on (bh-kptl2v) it hands off WITHOUT an immediate
    flush, unlike submit and finish: the loop's timer or ``max_pending`` carries it."""
    if work_local_lock.applies(cfg, entry):
        api._push_state(cfg, main, "", f"merge {bead}", entry=entry)


def _sync_shared_base(api, cfg, entry, main, base, kind):
    """Shared integration (bh-4nozqp): before the land guards measure anything against `base`,
    bring the local integration branch to the freshly fetched remote tip under the merge slot,
    so the history budget, the already-landed check and the epic audit see what other frames
    already pushed rather than a stale local `main`."""
    with api.work_group.merge_slot(
        main, {"bh.merge.kind": kind, "bh.hive": api._hive(entry)}, cfg=cfg, entry=entry
    ):
        work_shared_land.sync_base(api, cfg, entry, base)


def _land_shared_molecule(
    api, cfg, entry, main, epic, mol_branch, base, mode, slot_attrs, merge_container
):
    """The molecule's shared land (``work_shared_land``): merge onto the fetched tip, revalidate
    exactly as a local land would (always under ``conservative``, when the target moved under
    ``relaxed``), push under the lease, retry a lost race. Returns the fetched tip the pushed
    bubble sits on, and that bubble; the caller closes the epic only after that push landed."""
    stale = [False]  # whether the current attempt's fetched tip moved past the container's base

    def merge(fetched):
        stale[0] = api.worktree.base_of(entry, mol_branch, base) != fetched
        merge_container()

    def validate(_fetched):
        return _postland_molecule_rc(api, cfg, entry, base, mode, stale[0], epic, mol_branch)

    def on_red(dropped, vrc):
        api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": "rolled_back"})
        api.typer.echo(
            f"✗ post-land validation failed (exit {vrc}) — {epic} on the fetched {base} tip is "
            f"RED in combination. Nothing pushed; {dropped}, {mol_branch} "
            f"preserved, epic still open. Rebase the molecule on {base} and re-run the wrap-up.",
            err=True,
        )
        raise api.typer.Exit(vrc)

    landed = work_shared_land.land(
        api,
        cfg,
        entry,
        main,
        base,
        subject=epic,
        verb=f"finish {epic}",
        merge=merge,
        validate=validate,
        on_red=on_red,
    )
    return landed.fetched, landed.merged


def impl__merge_molecule(api, cfg, epic, hive, override_reason="", override_actor=""):
    """The molecule wrap-up / land: collapse a whole assembled `mol/<epic>` onto the hive
    integration branch as ONE `--no-ff` bubble (the bead merges live inside it). Guards the
    molecule is complete (every child closed) + clean, holds the hive merge slot, validates the
    assembled branch from a clean checkout, lands it, closes the epic, and deletes the branch.
    On conflict / validation failure it aborts and releases the slot — never drops work."""
    entry, main, _target, _branch = api.worktree.locate(cfg, hive, epic)
    epic_data = api.bd.show(epic, main)
    api._guard_open(epic_data, epic)
    mol_branch = f"{api.worktree._BEAD_PREFIX}epic/{epic}"
    if not api.worktree._branch_exists(main, mol_branch):
        api.typer.echo(f"✗ no container branch {mol_branch} — was {epic} kicked off?", err=True)
        raise api.typer.Exit(1)
    origin_reports = api._guard_molecule_children(epic, main)
    integration = api.config.integration_branch(cfg, entry)
    base = api._guard_molecule_land_base(entry, epic, integration)
    shared = api.config.work_landing(cfg, entry) != "pr" and work_shared_land.active(
        api, cfg, entry, base, integration
    )
    if shared:
        _sync_shared_base(api, cfg, entry, main, base, "molecule")
    api.work_logic.guard_container_refresh(
        entry, base, integration, action=f"finish molecule {epic} into {base}"
    )
    issue = api.worktree.merge_workspace_issue(
        api.worktree.clone_for_branch(entry, base), base, mol_branch
    )
    if issue:
        api.typer.echo(f"✗ cannot land molecule: {issue}", err=True)
        raise api.typer.Exit(1)
    if api.already_landed(entry, mol_branch, base):
        if override_reason:
            api.typer.echo(
                "✗ validation override requested, but the molecule is already landed: a re-run "
                "closes it on a green verdict only, never on an override",
                err=True,
            )
            raise api.typer.Exit(1)
        api._reconcile_landed_molecule(cfg, entry, main, epic, epic_data, mol_branch, base, hive)
        return
    # One read for both guards, before anything a refusal would have to wait for or undo.
    gates = api.work_logic.read_bead_gates(epic, main, include_resolved=True)
    if gates is None:
        api.work_logic.refuse_unread_gates(epic)
    _guard_epic_gates(api, cfg, entry, epic, main, rows=gates)
    rejection = api.work_metrics.standing_rejection(epic, main, reviewer_only=True, rows=gates)
    if rejection:
        alias = api.config.BINARY_ALIAS
        api.typer.echo(
            api.work_metrics.rejection_line(epic, rejection, then=f"`{alias} work finish {epic}`"),
            err=True,
        )
        raise api.typer.Exit(1)
    policy = api.work_logic.epic_history_policy(
        entry,
        main,
        epic,
        mol_branch,
        base,
        api.config.max_commits(cfg, entry),
        integration,
    )
    if not policy["valid"]:
        api.typer.echo(
            "✗ epic history topology is not fully attributable to reviewed direct-child "
            "integrations:\n  "
            + "\n  ".join(policy["errors"])
            + api.work_logic.spine_refresh_hint(epic, policy["errors"])
            + "\n  Repair the container integration graph; do not refine away reviewed "
            "merge bubbles.",
            err=True,
        )
        raise api.typer.Exit(1)
    count, subjects = api.worktree.history(entry, mol_branch, base)
    ok, msg = api._history_ok(count, subjects, int(policy["effective_max_commits"]))
    if not ok:
        api.typer.echo(
            f"✗ {msg} — repair the container integration graph; do not refine reviewed "
            "merge history",
            err=True,
        )
        raise api.typer.Exit(1)
    api.typer.echo(
        f"· epic history policy: {policy['basis']} (configured leaf max "
        f"{policy['configured_max_commits']})"
    )
    api._guard_signed_history(entry, mol_branch, base, cfg)
    _warn_advisory(api, cfg, entry, main, epic, mol_branch)
    mode = api.config.validation_mode(cfg, entry)
    override = None
    if override_reason:
        sha = api.worktree._branch_sha(entry, mol_branch)
        tree = api.validation_ledger.tree_of(entry, sha)
        try:
            override = validation_bypass.bind_override(
                actor=override_actor,
                bead=epic,
                phase="molecule",
                reason=override_reason,
                sha=sha,
                tree=tree,
            )
        except validation_bypass.OverrideRefused as exc:
            api.typer.echo(f"✗ {exc}", err=True)
            raise api.typer.Exit(1) from None
    if base == integration and api.config.work_landing(cfg, entry) == "pr":
        if override is not None:
            api._open_molecule_pr(
                cfg, entry, main, epic, epic_data, mol_branch, base, mode, override
            )
        else:
            api._open_molecule_pr(cfg, entry, main, epic, epic_data, mol_branch, base, mode)
        return
    slot_attrs = {"bh.merge.kind": "molecule", "bh.hive": api._hive(entry)}

    def merge_identity():
        """The land's merge identity: today's `merge_no_ff` and the exact-tree finish's scratch
        build of M (trust ADR Amendment S1B step 2) take the same one, so the two cannot drift."""
        prof = api.config.work_identity(cfg, entry)
        agent = prof["mode"] == "agent"
        return {
            "name": prof["name"] or "" if agent else "",
            "email": prof["email"] or "" if agent else "",
            "signing_key": prof["signing_key"] or "" if agent else "",
            "sign": prof["sign"] if agent else False,
        }

    def bounce_conflict(mrc, out):
        """Today's conflict path: nothing landed; bounce the epic with the conflicting paths."""
        api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": "conflict"})
        where, bounced = api.work_logic.record_merge_conflict_outcome(
            entry, mol_branch, base, main, [epic], "molecule land"
        )
        api.typer.echo(
            f"✗ molecule merge failed — aborted, nothing landed; "
            f"{api.work_logic.bounce_text([epic], bounced)} "
            f"(conflict in: {where}) — resolve in the {mol_branch} "
            f"seat, then re-run `{api.config.BINARY_ALIAS} work finish {epic}`:\n{out}",
            err=True,
        )
        raise api.typer.Exit(mrc)

    def merge_container():
        """Merge the assembled container onto `base` as ONE `--no-ff` bubble. A conflict aborts
        (nothing landed), bounces the epic with the conflicting paths and raises."""
        _guard_epic_gates(api, cfg, entry, epic, main)  # one may have opened while validating
        try:
            mrc, out = api.worktree.merge_no_ff(
                entry,
                mol_branch,
                base,
                **merge_identity(),
                message=f"chore(merge): molecule {epic}",
            )
        except api.worktree.MergePreconditionError as exc:
            api.typer.echo(f"✗ workspace precondition failed — nothing landed: {exc}", err=True)
            raise api.typer.Exit(1) from None
        if mrc != 0:
            bounce_conflict(mrc, out)

    # The exact-tree finish (trust ADR Amendment S1B; `work_finish_exact`): `None` unless
    # `finish-exact` is configured and every condition holds -- then this finish is today's.
    exact = work_finish_exact.prepare(
        api,
        cfg,
        entry,
        main,
        epic=epic,
        mol_branch=mol_branch,
        base=base,
        integration=integration,
        shared=shared,
        override=override,
        mode=mode,
        identity=merge_identity,
    )
    if isinstance(exact, work_finish_exact.Conflict):
        with api.work_group.merge_slot(main, slot_attrs, cfg=cfg, entry=entry):
            bounce_conflict(exact.returncode, exact.output)
    try:
        _land_molecule(
            api,
            cfg,
            entry,
            main,
            epic,
            epic_data,
            hive,
            mol_branch,
            base,
            integration,
            mode,
            override,
            shared,
            slot_attrs,
            origin_reports,
            merge_container,
            exact,
        )
    finally:
        if isinstance(exact, work_finish_exact.Built) and exact.variant == "accept":
            work_finish_exact.drop_ref(api, main, exact)  # its run has ended


def _land_molecule(
    api,
    cfg,
    entry,
    main,
    epic,
    epic_data,
    hive,
    mol_branch,
    base,
    integration,
    mode,
    override,
    shared,
    slot_attrs,
    origin_reports,
    merge_container,
    exact,
):
    """The land half of :func:`impl__merge_molecule`: with ``exact`` ``None`` it is today's land,
    unchanged.  An accept-variant ``exact`` validates T_M first and, under the slot, lands M by
    compare-and-swap with no ``postland`` stale arm, or falls back to today's land; a shadow
    ``exact`` dispatches M without waiting and records S5 after today's land."""
    validated = False
    if exact is not None and exact.variant == "accept":
        from .validation_key_runner import CheckoutKeyRunner

        validated = work_finish_exact.validate(
            api,
            cfg,
            entry,
            exact,
            base=base,
            mol_branch=mol_branch,
            runner=CheckoutKeyRunner(
                api.worktree,
                entry,
                exact.ref,
                cfg=cfg,
                reuse=True,
                phase="molecule",
                target_ref=base,
            ),
        )
    elif exact is not None:
        work_finish_exact.dispatch_shadow(api, cfg, entry, exact, base=base, mol_branch=mol_branch)
    started = api.time.perf_counter()
    with api.work_group.merge_slot(main, slot_attrs, cfg=cfg, entry=entry):
        if validated:
            _guard_epic_gates(api, cfg, entry, epic, main)  # as `merge_container` does
        if validated and work_finish_exact.land(
            api, cfg, entry, main, exact, base=base, mol_branch=mol_branch
        ):
            pre, landed = exact.parent, base  # no postland stale arm (1b.3 step 9)
        else:
            if override is not None:
                api._validate_molecule_checkout(
                    entry, mol_branch, cfg, mode, override, target_ref=base
                )
            else:
                api._validate_molecule_checkout(entry, mol_branch, cfg, mode, target_ref=base)
            if shared:
                pre, landed = _land_shared_molecule(
                    api,
                    cfg,
                    entry,
                    main,
                    epic,
                    mol_branch,
                    base,
                    mode,
                    slot_attrs,
                    merge_container,
                )
            else:
                pre, landed = api.worktree._ref_sha(main, base), base
                stale = api.worktree.base_of(entry, mol_branch, base) != pre
                if _postland_molecule_due(mode, stale):
                    work_land_proof.preflight(
                        api,
                        cfg,
                        entry,
                        main,
                        gate=work_land_proof.postland_gate(api, cfg, entry, mol_branch=mol_branch),
                        branch=mol_branch,
                        base=base,
                        pre=pre,
                        subject=epic,
                        verb=f"finish {epic}",
                    )
                merge_container()
                if exact is not None and exact.variant == "shadow":
                    work_finish_exact.record_reproduction(
                        api, entry, main, exact, base=base, pre=pre
                    )
                api._postland_revalidate_molecule(
                    cfg, entry, main, base, pre, mode, stale, epic, mol_branch, slot_attrs
                )
        api._record_merge_commit(epic, main, landed)
        api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": "no_ff"})
        _pair_container_or_exit(api, cfg, entry, main, epic, base)
        closed, kept = api.work_logic.close_merged_outcome(
            epic, main, "molecule landed", data=epic_data
        )
        if closed:
            _milestone_merged(api, cfg, entry, main, base, integration, [epic], hive, molecule=epic)
        if not kept:
            api._close_molecule_origin_reports(origin_reports, epic, main)
            api._close_swarm_bead(epic, main)
            # The seat goes first: a checked-out branch cannot be deleted, so a kept seat keeps it.
            if api.worktree.reclaim_merged(hive, epic):
                api._delete_branch(api.worktree.clone_for_branch(entry, base), mol_branch)
    api.otel.record_merge_duration(api.time.perf_counter() - started, {"bh.merge.kind": "molecule"})
    try:
        api._emit_cycle(epic_data, {"bh.merge.kind": "molecule", "bh.hive": api._hive(entry)})
    except Exception:
        pass
    api.otel.count_bead_transition("molecule_landed")
    _post_land_probe(api, cfg, entry, main, base, integration, [epic], hive)
    if kept:
        api.typer.echo(f"landed molecule {epic} ({mol_branch} --no-ff → {base})")
        api.typer.echo(api.work_logic.kept_open_line(epic, kept))
        return
    if not closed:
        assignee = str(epic_data.get("assignee") or "").strip()
        api.typer.echo(
            f"✗ landed molecule {epic} ({mol_branch} --no-ff → {base}) but FAILED to "
            f"close {epic}{f' (assignee {assignee!r})' if assignee else ''} — run "
            f"`{api.config.BINARY_ALIAS} worktree mark-landed {epic}`",
            err=True,
        )
        raise api.typer.Exit(1)
    _reap_backups_after_land(api, cfg, entry, main, [epic], base)
    _post_merge_backfill(api, cfg, entry, main, base, integration, [epic], pre)
    api.typer.echo(f"✓ landed molecule {epic} ({mol_branch} --no-ff → {base}); closed {epic}")
    _durable_push(api, cfg, main, f"finish {epic}")


def _warn_advisory(api, cfg, entry, main, epic, branch):
    """Finish preflight: print the advisory state of the molecule's beads and container tip;
    red or missing results are warnings (key + run URL) on stderr. Never refuses (bh-euyxw3,
    bh-8uqmq8): finish runs its own molecule profile whatever the remote lane says."""
    for line in api.work_show.advisory_finish_lines(cfg, entry, main, epic, branch):
        api.typer.echo(line, err=line.startswith("⚠"))


def impl_finish(api, epic, hive, override_validation="", override_actor=""):
    """Coordinator/merger wrap-up: land a whole assembled molecule. Epic-only alias of
    `merge --molecule` — guards the bead is an epic, then validates the assembled `mol/<epic>`,
    lands it onto the integration branch as ONE `--no-ff` bubble, closes the epic, and deletes the
    branch. `merge --molecule <epic>` remains the equivalent."""
    api.worktree.load_presenters()  # teardown follows the landing (bh-iqqfuu)
    api.otel.set_bead(epic)
    cfg = api.config.load()
    # The same publish check `merge --molecule` takes (trust-profiles ADR section 1 names
    # `work finish` a publish verb); under open + work.integration.mode shared it is one of the
    # git verbs a non-writer may run (bh-ktyvw6).
    api.guard.guard_capability("publish", hive, cfg=cfg, verb="work finish")
    api.work_intake.load_hooks(cfg)  # before any write (bh-iqqfuu)
    if override_actor and not override_validation:
        api.typer.echo("✗ --override-as requires --override-validation REASON", err=True)
        raise api.typer.Exit(1)
    entry, main, _target, _branch = api.worktree.locate(cfg, hive, epic)
    data = api.bd.show(epic, main)
    api._guard_open(data, epic)
    if not api._is_epic(data):
        api.typer.echo(f"✗ {epic} is not an epic — nothing to finish", err=True)
        raise api.typer.Exit(1)
    if override_validation:
        try:
            validation_bypass.authorize_override(
                actor=override_actor,
                bead=epic,
                phase="molecule",
                reason=override_validation,
            )
        except validation_bypass.OverrideRefused as exc:
            api.typer.echo(f"✗ {exc}", err=True)
            raise api.typer.Exit(1) from None
    if override_validation:
        api._merge_molecule(cfg, epic, hive, override_validation, override_actor)
    else:
        api._merge_molecule(cfg, epic, hive)


def impl_land(api, bead, hive):
    """Complete a `work.landing: pr` landing after GitHub merges the PR: confirm a MERGED PR
    with head `wt/bead/<type>/<id>` (`gh pr list --state merged --head …`), resolve the gh:pr
    gate, and close the bead with the squash-proof close_reason (`merged`; `molecule landed`
    for an epic) that `worktree prune`'s landed detection honors. Refuses while the PR is
    unmerged — completion is driven by PR STATE, never asserted (the operator escape hatch for
    an out-of-band landing is `worktree mark-landed`). For an epic it also closes adopted
    origin reports and tears down the coordinator seat, mirroring the local land; the pushed
    branch itself is left for `worktree prune` to reap."""
    api.worktree.load_presenters()  # teardown follows the close (bh-iqqfuu)
    api.otel.set_bead(bead)
    cfg = api.config.load()
    entry, main, _target, branch = api.worktree.locate(cfg, hive, bead)
    data = api.bd.show(bead, main)
    api._guard_open(data, bead)
    api._guard_land_pr_pending(bead, main)
    pr = api._resolve_merged_land_pr(entry, branch)
    ref = api._pr_ref(pr)
    api._resolve_land_pr_merge_gates(bead, main, ref)
    reason = "molecule landed" if api._is_epic(data) else "merged"
    closed, kept = api.work_logic.close_merged_outcome(bead, main, reason, data=data)
    if kept:
        api.typer.echo(api.work_logic.kept_open_line(bead, kept))
        return
    if not closed:
        api.typer.echo(
            f"✗ PR merged but failed to close {bead} — run "
            f"`{api.config.BINARY_ALIAS} worktree mark-landed {bead}`",
            err=True,
        )
        raise api.typer.Exit(1)
    api.work_logic.report_open_gates(bead, main)
    api._clear_review_label(bead, data, main)
    reclaimed = True
    if api._is_epic(data):
        api._close_land_origin_reports(bead, main)
        api._close_swarm_bead(bead, main)
        reclaimed = api.worktree.reclaim_merged(hive, bead)
    if reclaimed:  # prune ignores .beads/*.jsonl edits, so it could remove a seat just kept
        api._prune_landed_hive(entry)
    api.otel.count_bead_transition("pr_landed")
    api.typer.echo(
        f"✓ {ref} merged — closed {bead} (close_reason: {reason})"
        f"{'; reaped any SAFE worktree(s)' if reclaimed else ''}"
    )


def impl__prune_landed_hive(api, entry):
    """Best-effort cleanup after a PR-confirmed land.

    ``worktree.prune`` applies the SAFE classifier, so this can only reclaim work that is
    already closed, landed, and clean.  The close has already completed, however, so a metadata
    or filesystem failure here must never turn a successful land into a failed command.
    """
    hive = api._hive(entry)
    try:
        api.worktree.prune(hive=hive)
    except Exception as exc:
        api.typer.echo(f"⚠ landed but automatic worktree prune for {hive} failed: {exc}", err=True)


def impl__guard_land_pr_pending(api, bead, main):
    """Refuse `land` on a bead that isn't `pr-pending` — it only completes a `work.landing: pr`
    landing opened by `merge`/`finish`, or the review PR a `gh:pr` submit opened (both record
    `landing=pr-pending`)."""
    if api.bd.state(bead, "landing", main) != "pr-pending":
        api.typer.echo(
            f"✗ {bead} is not pr-pending — `land` completes a PR opened by merge/finish "
            "(`work.landing: pr`) or by a `gh:pr` submit",
            err=True,
        )
        raise api.typer.Exit(1)


def impl__resolve_merged_land_pr(api, entry, branch):
    """The MERGED PR for `branch`, or refuse — completion is driven by PR STATE, never asserted
    (the operator escape hatch for an out-of-band landing is `worktree mark-landed`)."""
    pr = api.ghpr.merged_pr_for(entry, branch)
    if pr:
        return pr
    cur = api.ghpr.pr_for_branch(entry, branch)
    state = str((cur or {}).get("state") or "not found")
    api.typer.echo(f"✗ PR for {branch} is {state}, not MERGED — nothing landed", err=True)
    raise api.typer.Exit(1)


def impl__resolve_land_pr_merge_gates(api, bead, main, ref):
    """Resolve any still-open pr-merge gate, and any still-open `gh:pr` REVIEW gate a submit
    opened on the same PR (bh-srb1r) — bd's own gh:pr gate watcher may already have (both orders
    are fine); a resolve failure only warns, the merge already happened on GitHub. `bd gate
    resolve` only ever takes ONE gate id, so this stays a per-gate spawn (not batchable)."""
    open_review, _resolved = api.work_logic.review_gates(bead, main)
    pr_review = [g for g in open_review if str(g.get("await_type") or "") == "gh:pr"]
    for g in [*api._pr_merge_gates(bead, main), *pr_review]:
        gid = str(g.get("id") or "")
        if api.bd_cli.routes(main).gate_resolve(gid, reason=f"{ref} merged").returncode != 0:
            api.typer.echo(f"⚠ failed to resolve gh:pr gate {gid} — resolve it manually", err=True)


def impl__close_land_origin_reports(api, bead, main):
    """Epic parity with the local land: adopted origin reports ride the epic to completion.
    Best-effort — never unwinds a completed land. Batched into ONE `bd close` for every
    still-open report (`bd close` accepts multiple ids) instead of a subprocess-per-report loop.

    Uses `bd.children` (the parent EDGE), matching `_guard_molecule_children`. These are the READ
    and WRITE halves of one feature, and a first pass at bh-89mrf fixed only the read — leaving a
    detached bead invisible to the guard yet still CLOSED by the land, which is worse than fixing
    neither."""
    children = api.bd.children(bead, main)
    ids = _plain_closeable_reports(
        api,
        [
            r
            for r in (children if isinstance(children, list) else [])
            if api.adopt.is_report_child(r)
        ],
    )
    if not ids:
        return
    if (
        api.bd_cli.routes(main).issue_close(ids, reason=f"adopted epic {bead} landed").returncode
        != 0
    ):
        api.typer.echo(f"⚠ landed but failed to close origin report(s) {', '.join(ids)}", err=True)


def impl_merge(api, bead, hive, rm, molecule, group, override_validation="", override_actor=""):
    """Merger-only: serialize integration of an *approved* bead onto the integration branch.
    Holds the hive merge slot, re-verifies a small clean conventional history, merges `--no-ff`
    (history preserved, never squashed at the boundary), closes the bead, releases the slot.
    Refuses unless the review gate is resolved; on conflict it aborts and releases — never drops
    work. (No worker-side ack: this is the merge owner, not the developer.)

    With `--molecule`, the positional arg is an *epic* and this lands the assembled `mol/<epic>`
    onto the integration branch as ONE `--no-ff` bubble (the wrap-up verb): guard the molecule is
    complete + clean, validate it, land it, close the epic, delete the branch.

    With `--group <ids>`, lands a whole work-group: validate the shared `wt/batch/<group>` branch
    once, merge it `--no-ff` into the members' molecule as ONE bubble (per-bead commits preserved
    inside, so it stays bisectable), then close every member — release the slot either way."""
    from .hq_authority_expiry import warn_if_expiring

    api._refuse_public("merge", bead, group)  # bh-lniwf.5: never a public projection id

    api.worktree.load_presenters()  # teardown follows the landing (bh-iqqfuu)
    warn_if_expiring()
    cfg = api.config.load()
    api.guard.guard_capability("publish", hive, cfg=cfg, verb="work merge")
    api.work_intake.load_hooks(cfg)  # before any write (bh-iqqfuu)
    if not isinstance(rm, bool):  # --rm unset: follow worktrees.reclaim_on_merge
        rm = api.config.worktrees_reclaim_on_merge(cfg)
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
            api.typer.echo(
                f"✗ pass either <id> or --group, not both (got <id>={bead}, "
                f"--group={group}).\n"
                "  --group takes ONE comma-separated value — ids must not be "
                "space-separated:\n"
                f"      {api.config.BINARY_ALIAS} work merge --group {group},{bead}   "
                "# correct\n"
                f"      {api.config.BINARY_ALIAS} work merge --group {group} {bead}   "
                f"# drops {bead}",
                err=True,
            )
            raise api.typer.Exit(1)
        api.work_group.merge_group(
            cfg,
            group,
            hive,
            rm,
            lambda landing: work_predispatch.cancel_members(
                api, cfg, hive, landing, why="the bead merges in a group"
            ),
        )
        return
    if not bead:
        api.typer.echo("✗ pass a bead <id> (or --group <ids> / --molecule <epic>)", err=True)
        raise api.typer.Exit(1)
    api.otel.set_bead(bead)
    if override_validation:
        phase = "molecule" if molecule else "merge"
        try:
            validation_bypass.authorize_override(
                actor=override_actor, bead=bead, phase=phase, reason=override_validation
            )
        except validation_bypass.OverrideRefused as exc:
            api.typer.echo(f"✗ {exc}", err=True)
            raise api.typer.Exit(1) from None
    if molecule:
        if override_validation:
            api._merge_molecule(cfg, bead, hive, override_validation, override_actor)
        else:
            api._merge_molecule(cfg, bead, hive)
        return
    if override_validation:
        api._merge_bead(cfg, bead, hive, rm, override_validation, override_actor)
    else:
        api._merge_bead(cfg, bead, hive, rm)


def impl__guard_bead_merge_gates(api, bead, main, landing_pr, gates=None):
    """Guard `bead` is mergeable: not changes-requested, and no open gate blocks it (broad on
    purpose — the warden's security:* gate blocks in parallel with review); the refusal
    enumerates each open gate by kind so the merger knows who clears what (bh-c3il). Under
    `landing: pr` the ONE exception is the landing path's own `pr-merge` gate — it must not block
    an idempotent re-run of that same path (which reuses the open PR + gate rather than opening
    duplicates)."""
    if api.bd.state(bead, "review", main) == "changes-requested":
        api.typer.echo(f"✗ {bead} has changes-requested — resume & resubmit, don't merge", err=True)
        raise api.typer.Exit(1)
    gate_lines = api.work_logic.open_gate_lines(bead, main, own_pr_merge=landing_pr, rows=gates)
    if gate_lines:
        api.typer.echo(
            f"✗ {bead}: open gate(s) block the merge:\n" + "\n".join(gate_lines), err=True
        )
        raise api.typer.Exit(1)
    rejection = api.work_metrics.standing_rejection(bead, main, rows=gates)
    if rejection:
        api.typer.echo(api.work_metrics.rejection_line(bead, rejection), err=True)
        raise api.typer.Exit(1)


def _approved_state(api, entry, main, branch, base, head, approved) -> bool:
    """Whether ``head`` is ``approved``, or only what bh itself made of it: a merge's own replay
    onto a newer base (left by an interrupted or unpublished land), or a clean refresh from
    ``base``. Neither adds a commit that no one reviewed."""
    seen = set()
    while head and head != approved and head not in seen:
        seen.add(head)
        head = api.work_logic.refreshed_from(
            entry, head, branch, base
        ) or api.worktree.replayed_from(main, branch, head)
    return bool(approved) and head == approved


def _review_again(api, bead, bead_data) -> str:
    """The commands that land what ``bead``'s branch holds after a commit its approval lacks."""
    alias = api.config.BINARY_ALIAS
    author = str((bead_data or {}).get("assignee") or "").strip()
    return (
        f"      {alias} work submit {bead}{f' --as {author}' if author else ''}\n"
        f"      {alias} work approve {bead}   # a reviewer, not the author\n"
        f"      {alias} work merge {bead}"
    )


def _guard_approved_head(
    api, cfg, entry, main, bead, bead_data, branch, base, target, gates=None
) -> str:
    """Under human review: the head of ``branch``, proven to be the commit its approval names, for
    the land to merge that commit and no other. Refuses otherwise, before anything is written
    (bh-ayaytq). ``""`` when there is nothing to compare: another review gate decides, or the branch
    is missing or empty, which the history guard refuses.

    A batch asks the same of its shared branch (`work_group.merge_group`)."""
    if api.config.review_gate(cfg, entry) != "human":
        return ""
    head = api.worktree._ref_sha(main, f"refs/heads/{branch}")
    if not head:
        return ""
    resolved = api.work_logic.review_gates(bead, main, rows=gates)[1]
    gate = api.work_logic.standing_approval(resolved)
    named = str(gate.get("description") or "")
    approved = api.work_logic.resolved_review_gate_sha(named, main)
    if _approved_state(api, entry, main, branch, base, head, approved):
        return head
    empty = api.worktree.history(entry, branch, base)[0] == 0
    if empty and not approved:
        return ""
    if gate:
        marker = approved or f"{api.work_logic.review_gate_sha(named)} (not found in this clone)"
        why = (
            f"review approved commit {marker} (gate {gate.get('id') or '?'}), but {branch} is now "
            f"at {head}. What it holds now was not reviewed"
        )
    else:
        why = (
            f"no approved review gate records which commit was reviewed, so {branch} at {head} "
            "cannot be shown to be approved work"
        )
    if empty:
        back = (
            f"git -C {target} reset --keep {approved}"
            if target.exists()
            else f"git -C {main} branch -f {branch} {approved}"
        )
        way = (
            f"The branch holds no commit of its own over {base}, so there is nothing to resubmit. "
            f"Put the approved commit back and merge it:\n      {back}\n"
            f"      {api.config.BINARY_ALIAS} work merge {bead}"
        )
    else:
        way = (
            "Submit the branch again as it is now, have it approved, then merge:\n"
            + _review_again(api, bead, bead_data)
        )
    api.typer.echo(f"✗ {bead}: {why}. Nothing was merged or changed.\n  {way}", err=True)
    raise api.typer.Exit(1)


def impl__guard_bead_land_base(api, entry, bead, integration):
    """Recursive land (xn3o.7): guard a container parent-link ambiguity and a closed-epic land
    target, then resolve `bead`'s land base one tier up via the integration_base climb."""
    conflict = api.worktree.container_conflict(entry, bead, integration)
    if conflict:
        id_base, link_base = conflict
        api.typer.echo(
            f"✗ {bead}: container ambiguity — the dotted id resolves to {id_base} but the "
            f"parent-child link resolves to {link_base}. A re-parent/split left both containers "
            "live; refusing to guess. Reconcile the parent link (or retire the stale container) "
            "and retry.",
            err=True,
        )
        raise api.typer.Exit(1)
    base = api.worktree.integration_base(entry, bead, integration)
    if api.worktree.container_epic_closed(entry, base):
        api.typer.echo(
            f"✗ {bead}: {base} belongs to a CLOSED epic — refusing to land on (or "
            f"resurrect) a landed container. Re-parent {bead} onto a live epic and retry.",
            err=True,
        )
        raise api.typer.Exit(1)
    return base


def impl_already_landed(api, entry, branch, base):
    """Merge-verb alias for :func:`worktree.landed_via_merge` — the branch's commits are on `base`
    because they were merged there, not because the branch was never implemented (bh-lvqs)."""
    return api.worktree.landed_via_merge(entry, branch, base)


# A bead's own no-ff integration bubble, in every subject shape bh has written: the current
# ``chore(merge): bead <id>`` plus the pre-convention ``merge <id>`` seen in real main history
# (e4ab0d52).  The id must end at a word boundary so ``bh-x`` never claims ``bh-x.1``'s bubble.
_OWN_BUBBLE_SUBJECT = re.compile(
    r"^(?:chore\(merge\): bead|merge(?: bead)?) (?P<id>\S+?)(?=$|[\s:(])"
)


def _names_own_bubble(row, bead):
    """Whether ``row`` is a two-parent integration bubble whose subject names exactly ``bead``."""
    if len(row.get("parents") or []) != 2:
        return False
    match = _OWN_BUBBLE_SUBJECT.match(str(row.get("subject") or ""))
    return bool(match) and match.group("id") == bead


def _own_bubbles(api, entry, base, bead, bead_data, branch=""):
    """The no-ff bubbles on ``base`` that attribute landed history to ``bead``, as commit shas.

    Ancestry alone cannot identify the owner of a commit: two reviewed children can produce the
    same commit object when their tree, parent, identity, message, and second-resolution timestamp
    match.  Attribution therefore always requires a two-parent bubble whose subject names THIS
    bead, anchored to this bead's own evidence by one of:

    * the bubble's sha is in the bead's ``git.commits`` linkage (merge records it);
    * the bubble's second parent is the branch tip or a linked commit — legacy landings whose
      bubble sha never reached the linkage (bh-ubxn1: bh-9qg02 d26e24a0, bh-p3lg5 6294d216);
    * the branch tip IS the bubble — a branch moved onto its own merge commit sits on the base's
      first-parent chain, so ancestry-based ``landed_via_merge`` misses it (bh-8mm0v 46422812).

    Another child's bubble names that child, so a shared commit object can never close this one.
    Works without the branch (``--rm`` may have deleted it) from the linked commits alone.
    """
    linked = set(api.git_linkage.commits_from_data(bead_data))
    tip = api.worktree._ref_sha(api.registry.hive_dir(entry), branch) if branch else ""
    anchors = [tip] if tip else []
    anchors += sorted(sha for sha in linked if sha != tip)
    for anchor in anchors:
        if not api.worktree.is_merged(entry, anchor, base):
            continue
        for row in api.worktree.commit_rows(entry, f"{anchor}^", anchor):
            if row.get("sha") == anchor and _names_own_bubble(row, bead):
                yield anchor
        evidence = linked | {anchor}
        for row in api.worktree.commit_rows(entry, anchor, base):
            if _names_own_bubble(row, bead) and (
                row.get("sha") in linked or row["parents"][1] in evidence
            ):
                yield row["sha"]


def _landing_attributed(api, entry, base, bead, bead_data, branch=""):
    """Whether ``bead`` owns a bubble on ``base`` (:func:`_own_bubbles`)."""
    return any(_own_bubbles(api, entry, base, bead, bead_data, branch))


def _closed_merged_base(api, entry, bead, bead_data, branch, integration):
    """The base a CLOSED bead's own bubble already sits on, or ``""``.

    Checks the bead's resolved land base (its container) and the integration branch itself, so
    a re-run over a bead merged into a container — even one that has since landed or closed —
    reports "already merged" instead of falling through to a guard that rewrites review state."""
    candidates = []
    try:
        candidates.append(api.worktree.integration_base(entry, bead, integration))
    except Exception:
        pass
    candidates.append(integration)
    for base in dict.fromkeys(c for c in candidates if c):
        if _landing_attributed(api, entry, base, bead, bead_data, branch):
            return base
    return ""


def impl__guard_bead_clean_history(
    api, entry, branch, base, cfg, *, bead="", main=None, bead_data=None
):
    """Guard the branch is a small clean conventional history before it's allowed to merge —
    reuses submit's `_history_ok` check as a merge-time backstop.

    Returns True when the branch is ALREADY LANDED, so the caller reconciles bookkeeping instead
    of merging (bh-lvqs); False on the ordinary path. A genuinely empty branch — no commits over
    base and NOT an ancestor of it — still takes the self-refine bounce unchanged."""
    count, subjects = api.worktree.history(entry, branch, base, first_parent=True)
    if count == 0 and bead and _landing_attributed(api, entry, base, bead, bead_data, branch):
        return True
    if count == 0 and api.already_landed(entry, branch, base):
        if not bead:
            return True
        # A concurrent first run may have linked (or closed) the bead since our snapshot: re-read
        # before bouncing, and never write review state onto a bead that is already closed.
        fresh = api.bd.show(bead, main) if main is not None else None
        if fresh and _landing_attributed(api, entry, base, bead, fresh, branch):
            return True
        if fresh and str(fresh.get("status")) == "closed":
            api.typer.echo(
                f"✗ zero-delta merge for {bead}: {branch} is reachable from {base}, but no "
                "bead-linked no-ff integration bubble attributes that history to this child; "
                "the bead is already closed — leaving its review state untouched",
                err=True,
            )
            raise api.typer.Exit(1)
        _where, bounced = api.work_logic.record_merge_conflict_outcome(
            entry, branch, base, main, [bead], "merge"
        )
        api.typer.echo(
            f"✗ zero-delta merge for {bead}: {branch} is reachable from {base}, but no "
            "bead-linked no-ff integration bubble attributes that history to this child; "
            f"{api.work_logic.bounce_text([bead], bounced)} instead of closing another "
            "child's work",
            err=True,
        )
        raise api.typer.Exit(1)
    ok, msg = api._history_ok(count, subjects, api.config.max_commits(cfg, entry))
    if not ok:
        api.typer.echo(f"✗ {msg} — bounce back for self-refine", err=True)
        raise api.typer.Exit(1)
    return False


def impl__reconcile_landed_bead(api, cfg, entry, main, bead, bead_data, branch, base, hive, rm):
    """Finish the bookkeeping half of a merge whose CODE already landed (bh-lvqs).

    Reached when the branch is an ancestor of the base — the merge happened, but the run that did
    it died before closing the bead, so the tracker still says in-progress while main carries the
    work. Re-running merge used to report that as "nothing to submit". This makes the verb
    IDEMPOTENT instead: do exactly the steps the first run missed and exit 0.

    Deliberately does NOT re-merge or re-emit merge-outcome metrics — the merge is not happening
    now, it happened then, and counting it twice would corrupt the very telemetry an operator would
    use to spot this failure. The merge slot is still held around the close so a concurrent merger
    cannot interleave with the reconcile.

    A merge whose validation never gave a verdict (refused, interrupted, killed) looks the same, so
    the bead is closed only once a green verdict covers the landed tree or a later one containing
    it. A validated land has one, and nothing runs; without one the owed validation runs first, and
    red or refused leaves the bead open (`work_land_proof.settle`, bh-fb9e9r)."""
    slot_attrs = {"bh.merge.kind": "bead", "bh.hive": api._hive(entry)}
    with api.work_group.merge_slot(main, slot_attrs, cfg=cfg, entry=entry):
        # Re-read under the slot: a concurrent run that landed this bead may have closed it while
        # we waited, or rolled its bubble back on a red post-land gate.
        fresh = api.bd.show(bead, main) or bead_data
        if str(fresh.get("status")) == "closed":
            api.typer.echo(f"✓ {bead} is already merged on {base}; nothing to reconcile")
            return
        if not api.worktree.is_merged(entry, branch, base):
            api.typer.echo(
                f"✗ {bead}: {branch} is no longer contained by {base} (a concurrent merge rolled "
                "it back) — re-run merge to land it",
                err=True,
            )
            raise api.typer.Exit(1)
        why = _settle_landed_bead(api, cfg, entry, main, bead, fresh, branch, base, slot_attrs)
        _pair_container_or_exit(api, cfg, entry, main, bead, base)
        closed, kept = api.work_logic.close_merged_outcome(bead, main, "merged", data=fresh)
        api._clear_review_label(bead, fresh, main)
        if closed:
            _milestone_merged(
                api, cfg, entry, main, base, api.config.integration_branch(cfg, entry), [bead], hive
            )
    if rm:
        api.worktree.reclaim_merged(hive, bead)
    if kept:
        api.typer.echo(api.work_logic.kept_open_line(bead, kept))
        return
    if not closed:
        assignee = str(bead_data.get("assignee") or "").strip()
        api.typer.echo(
            f"✗ {bead} is ALREADY MERGED ({branch} → {base}) but could not be closed"
            f"{f' (assignee {assignee!r})' if assignee else ''} — run "
            f"`{api.config.BINARY_ALIAS} worktree mark-landed {bead}`; "
            "the code is on the integration branch, do NOT re-implement it",
            err=True,
        )
        raise api.typer.Exit(1)
    api.work_logic.report_open_gates(bead, main)
    _reap_accepted_safety_refs(api, entry, branch, boundary="merge reconcile")
    _reap_backups_after_land(api, cfg, entry, main, [bead], base)
    api.typer.echo(
        f"✓ {bead} was already merged ({branch} → {base}) — reconciled bookkeeping "
        f"(closed the bead; no re-merge); {why}"
    )


def _landed_by_pr(api, cfg, entry, base):
    """Whether a land onto `base` goes through a pull request, whose checks validate it."""
    return api.config.work_landing(cfg, entry) == "pr" and base == api.config.integration_branch(
        cfg, entry
    )


def _bead_revalidates(mode, on_main):
    """Whether ``work.validation`` validates a bead's merge: always under `conservative`, onto the
    integration branch unless `loose`."""
    return mode == "conservative" or (on_main and mode != "loose")


def _settle_landed_bead(api, cfg, entry, main, bead, bead_data, branch, base, slot_attrs):
    """Why a landed bead may be closed now (`work_land_proof.settle`), or raise with it open.

    It owes what its first run did: the union validation when the union tier resolved its merge,
    and the post-merge one where ``work.validation`` asks for it. Both, when both apply."""
    mode = api.config.validation_mode(cfg, entry)
    on_main = base == api.config.integration_branch(cfg, entry)
    if _landed_by_pr(api, cfg, entry, base):
        return "a PR landing is validated by its PR"
    revalidates = _bead_revalidates(mode, on_main)
    landed = work_land_proof.locate(
        api,
        main,
        branch=branch,
        base=base,
        own=sorted(set(_own_bubbles(api, entry, base, bead, bead_data, branch))),
    )
    union = work_land_proof.landed_by_union(api, main, landed)
    if not union and not revalidates:
        return f"work.validation={mode} owes a merge into {base} no validation"
    gates = []
    if union:
        gates.append([work_land_proof.union_gate(api, cfg, entry, pre=landed.parent)])
    if revalidates:
        merge_gate = work_land_proof.bead_gate(
            api, cfg, entry, pre=landed.parent, on_main=on_main, bead=bead
        )
        gates.append([merge_gate])

    def rolled_back():
        bounced = api.work_logic.bounce_review_state(
            main,
            bead,
            "the owed validation of the landed merge is red — may be an interaction with "
            "already-merged siblings; rebase on the current tip and fix",
        )
        return _bounce_tail(api, bead, bounced)

    def revalidate(parent):
        union_rc = _union_rc(api, cfg, entry, parent, base) if union else 0
        if union_rc != 0 or not revalidates:
            return union_rc
        return _postland_bead_rc(
            api, cfg, entry, main, base, parent, bead, on_main, lands_bead=True
        )

    return work_land_proof.settle(
        api,
        cfg,
        entry,
        main,
        landed=landed,
        base=base,
        subject=bead,
        verb=f"merge {bead}",
        slot_attrs=slot_attrs,
        gates=gates,
        revalidate=revalidate,
        rolled_back=rolled_back,
    )


def impl__guard_signed_history(api, entry, branch, base, cfg):
    """The enforce-signing gate (bh-ijd4), beside the clean-history check because that is
    already the pre-merge guard: with `work.enforce_signing` on, EVERY commit in the merge
    range must verify as trusted, not just the tip. A no-op when the flag is off, so default
    behaviour is byte-identical to before."""
    if not api.config.enforce_signing(cfg, entry):
        return
    ok, msg = api.work_logic._signing_ok(
        api.worktree.signature_status(entry, branch, base), branch, base
    )
    if not ok:
        api.typer.echo(f"✗ {msg}", err=True)
        raise api.typer.Exit(1)


def _union_key_validator(api, cfg, entry):
    """Under `work.gate.model: keys` (with a catalog) a callable `(base_rev, head_rev, base)` that
    runs the evaluator for phase `union`; otherwise None, so the union tier keeps running the
    `validate.union` command string exactly as before."""
    if not (
        api.selective_validation.configured(cfg, entry)
        and api.config.gate_model(cfg, entry) == "keys"
    ):
        return None
    command = api.config.validate_cmd(cfg, entry, "union")

    def validate(base_rev, head_rev, base):
        from .validation_key_runner import CheckoutKeyRunner

        return api.selective_validation.run(
            entry,
            cfg,
            base_rev=base_rev,
            head_rev=head_rev,
            phase="union",
            legacy_cmd=command,
            repo_path=str(api.worktree.clone_for_branch(entry, base)),
            target_ref=base,
            runner=CheckoutKeyRunner(
                api.worktree, entry, base, cfg=cfg, reuse=True, phase="union", target_ref=base
            ),
        )

    return validate


def _union_rc(api, cfg, entry, pre, base):
    """The union tier's own re-validation of the `base` tip, for a re-run that still owes it."""
    keyed = _union_key_validator(api, cfg, entry)
    if keyed is not None:
        return keyed(pre, base, base)
    return api.worktree.clean_checkout(
        entry,
        base,
        api.config.validate_cmd(cfg, entry, "union"),
        cfg=cfg,
        reuse=True,
        phase="union",
        target_ref=base,
    )


def impl__merge_bead_no_ff(api, entry, branch, base, target, cfg, bead, main, slot_attrs, tip=""):
    """rebase-then-retry the merge: a replay-resolvable conflict (a coupled sibling's change
    already landed on the base — e.g. both beads added the same boilerplate line) is recovered by
    rebasing this bead onto the newer base; a genuinely divergent conflict still fails cleanly
    with the bead branch restored, so the merger bounces it for rework. Returns `how`
    ('merged'/'rebased'/'union') on success; raises Exit on a real conflict.

    On a real conflict the merger has no write authority to hand-resolve it (bh-2p6w — the
    merger seat is 'not implement' per `docs/design/roles-rbac-matrix.md`), so the bounce is
    made RECORDED + ROUTABLE state (`work_logic.record_merge_conflict`: a note + bounce to
    `review=changes-requested` naming the conflicted paths), not just this stderr transcript.

    `tip` is the approved commit (`_guard_approved_head`): that commit is merged, and a branch that
    has moved off it since the check refuses with nothing landed (bh-ayaytq)."""
    prof = api.config.work_identity(cfg, entry)
    agent = prof["mode"] == "agent"
    before = api.worktree._ref_sha(main, base)
    try:
        rc, out, how = api.worktree.try_merge_rebase(
            entry,
            branch,
            base,
            target,
            name=prof["name"] or "" if agent else "",
            email=prof["email"] or "" if agent else "",
            signing_key=prof["signing_key"] or "" if agent else "",
            sign=prof["sign"] if agent else False,
            message=f"chore(merge): bead {bead}",
            union_globs=tuple(api.config.union_globs(cfg, entry)),
            validate_cmd=api.config.validate_cmd(cfg, entry, "union"),
            union_validate=_union_key_validator(api, cfg, entry),
            tip=tip,
        )
    except api.worktree.BranchMoved as exc:
        api.typer.echo(
            f"✗ {bead}: {exc}. What it holds now was not checked against the approval, so nothing "
            f"landed. Re-run `{api.config.BINARY_ALIAS} work merge {bead}`: it says how to go on",
            err=True,
        )
        raise api.typer.Exit(1) from None
    except api.worktree.BeadWorktreeBusy as exc:
        way = "merge again:\n"
        if exc.back:
            way = f"put it back, then merge again:\n      {exc.back}\n"
        way = (
            f"  With no new commit on {branch}, {way}"
            f"      {api.config.BINARY_ALIAS} work merge {bead}"
        )
        if tip:
            way += (
                "\n  A commit there is work the approval does not cover, so submit it first:\n"
                + _review_again(api, bead, api.bd.show(bead, main))
            )
        api.typer.echo(f"✗ {bead}: nothing landed: {exc}\n{way}", err=True)
        raise api.typer.Exit(1) from None
    except api.worktree.MergePreconditionError as exc:
        api.typer.echo(f"✗ workspace precondition failed — nothing landed: {exc}", err=True)
        raise api.typer.Exit(1) from None
    except api.worktree.UnionStandsRed as exc:
        api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": "red_kept"})
        work_land_proof.landed_red(
            api,
            main,
            base=base,
            merged="",
            subject=bead,
            verb=f"merge {bead}",
            rc=exc.returncode,
            kept=str(exc),
        )
        raise api.typer.Exit(exc.returncode) from None
    except Exception as exc:
        # The union tier's validation was refused. It undid its own merge, unless that could have
        # discarded work the merge did not make.
        if api.worktree.is_merged(entry, tip or branch, base):
            work_land_proof.landed_unvalidated(
                api,
                main,
                base=base,
                merged="",
                subject=bead,
                verb=f"merge {bead}",
                exc=exc,
                kept=f"{base} also holds work this merge did not make",
            )
        elif before and api.worktree._ref_sha(main, base) == before:
            api.typer.echo(
                f"✗ the merge of {bead} stopped before its validation gave a verdict — nothing "
                f"landed: {base} is still at {before[:7]} and {bead} stays approved. Re-run "
                f"`{api.config.BINARY_ALIAS} work merge {bead}` once validation can run",
                err=True,
            )
        raise
    if rc != 0:
        api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": "conflict"})
        where, bounced = api.work_logic.record_merge_conflict_outcome(
            entry, branch, base, main, [bead], "merge"
        )
        api.typer.echo(
            f"✗ real conflict merging {bead} — rebase retry failed, bead branch restored; "
            f"{api.work_logic.bounce_text([bead], bounced)} (conflict in: {where}) — "
            f"`{api.config.BINARY_ALIAS} work resume {bead}`, rebase onto {base}, resolve, "
            f"resubmit:\n{out}",
            err=True,
        )
        raise api.typer.Exit(rc)
    return how


def _bounce_tail(api, bead, bounced):
    """The closing clause of a rolled-back-red message: "bounced" only when the write landed."""
    if bounced:
        return "bounced the bead to changes-requested."
    return (
        f"the bounce could not be recorded, so {bead} is still approved "
        f"(run `{api.config.BINARY_ALIAS} work bounce {bead}`)."
    )


def predispatch_eligible(api, cfg, entry, main, bead, base, integration) -> bool:
    """Whether ``bead``'s merge would carry the one-bead mark, so its predicted tree may be sent
    at submit (trust ADR Amendment PE.4): a leaf bead whose merge lands locally onto the
    integration branch, not shared, and is validated there, per key."""
    return (
        base == integration
        and api.config.work_landing(cfg, entry) == "local"
        and _bead_revalidates(api.config.validation_mode(cfg, entry), True)
        and not work_shared_land.active(api, cfg, entry, base, integration)
        and api.selective_validation.per_key(cfg, entry)
        and _lands_leaf_bead(api, main, bead)
    )


def _waited_scope(api, cfg, waited):
    """The merge's gates share ``merge_wait_seconds`` with what :func:`work_predispatch.wait`
    spent; with nothing sent ahead, nothing at all."""
    if waited is None:
        return contextlib.nullcontext()
    return api.selective_validation.merge_waited(waited.seconds, waited.exhausted)


def _lands_leaf_bead(api, main, bead) -> bool:
    """Whether what a plain ``work merge <bead>`` lands is one leaf bead. Without ``--molecule``
    an epic is not refused, so its container lands the same way; only a bead known not to be an
    epic, with its own bead branch and no container branch, counts. Anything untold is not."""
    try:
        data = api.bd.show(bead, main)
        return bool(
            data
            and data.get("issue_type")
            and not api._is_epic(data)
            and api.worktree._branch_exists(main, f"{api.worktree._BEAD_PREFIX}issue/{bead}")
            and not api.worktree._container_at(main, bead)
        )
    except Exception:  # noqa: BLE001 -- fail closed: no mark
        return False


def _postland_bead_rc(
    api,
    cfg,
    entry,
    main,
    base,
    pre,
    bead,
    on_main,
    override_reason="",
    override_actor="",
    *,
    lands_bead=False,
):
    """The post-merge validation exit code for a bead land onto `base` (0 = green), recorded
    and counted; the red handling is the caller's. Shared by the local land
    (:func:`impl__postland_revalidate_bead`) and the shared land (``work_shared_land``), so both
    validate the combined tip exactly alike under ``work.validation``.

    ``lands_bead`` is the local merge of one bead (trust ADR Amendment PE.4): onto the
    integration branch, with ``finish`` in some ``accept_at``, its keys may count and go to a
    remote runtime. A shared land never passes it, and a plain merge of anything but a leaf bead
    (:func:`_lands_leaf_bead`) does not count."""
    command = api.config.validate_cmd(cfg, entry, "merge", main_gate=on_main)
    if override_reason:
        sha = api.worktree._branch_sha(entry, base)
        tree = api.validation_ledger.tree_of(entry, sha)
        try:
            override = validation_bypass.bind_override(
                actor=override_actor,
                bead=bead,
                phase="merge",
                reason=override_reason,
                sha=sha,
                tree=tree,
            )
            current_sha = api.worktree._branch_sha(entry, base)
            current_tree = api.validation_ledger.tree_of(entry, current_sha)
            validation_bypass.record_override(
                cfg,
                entry,
                override,
                sha=current_sha,
                tree=current_tree,
                command=command,
                branch=base,
                audit=lambda event: validation_bypass.write_bead_event(api.bd, main, event),
            )
        except (validation_bypass.OverrideRefused, validation_bypass.BypassAuditError) as exc:
            api.typer.echo(f"✗ {exc}", err=True)
            vrc = 1
        else:
            vrc = validation_bypass.BYPASSED_EXIT
    elif api.config.validation_bypass_enabled(cfg, entry):
        vrc = api.worktree.clean_checkout(
            entry,
            base,
            command,
            cfg=cfg,
            reuse=False,
            bead=bead,
            phase="merge",
            target_ref=base,
        )
    elif api.selective_validation.configured(cfg, entry):
        from .bootstrap.attested_validation import may_accept_at
        from .validation_key_runner import CheckoutKeyRunner

        landing = (
            lands_bead
            and on_main
            and may_accept_at(cfg, "finish")
            and _lands_leaf_bead(api, main, bead)
        )
        vrc = api.selective_validation.run(
            entry,
            cfg,
            base_rev=pre,
            head_rev=base,
            phase="merge",
            main_gate=on_main,
            legacy_cmd=command,
            repo_path=str(api.worktree.clone_for_branch(entry, base)),
            target_ref=base,
            **({"lands_bead": True} if landing else {}),
            runner=CheckoutKeyRunner(
                api.worktree,
                entry,
                base,
                cfg=cfg,
                reuse=True,
                bead=bead,
                phase="merge",
                target_ref=base,
            ),
        )
    else:
        vrc = api.worktree.clean_checkout(
            entry,
            base,
            api.config.validate_cmd(cfg, entry, "merge", main_gate=on_main),
            cfg=cfg,
            reuse=True,
            bead=bead,
            phase="merge",
            target_ref=base,
        )
    if not getattr(vrc, "bypassed", False):
        api.otel.count_validation(vrc == 0, {"bh.work.phase": "merge"})
    return vrc


def impl__postland_revalidate_bead(
    api,
    cfg,
    entry,
    main,
    base,
    pre,
    bead,
    slot_attrs,
    on_main,
    override_reason="",
    override_actor="",
    restore_branch=None,
):
    """Re-test the integration tip after a clean bead merge — green in isolation at submit, but
    the COMBINATION with what's already on the tip may be red. Still holding the slot, so on red
    we reset a safe-to-rewrite tip (the private mol/<epic>, or an unpushed main) to its pre-merge
    sha and bounce the bead to changes-requested; a shared (pushed) tip is left standing and
    fixed forward. Returns a nonzero exit for red kept on a shared tip so the caller can finish
    landed bookkeeping before reporting the failure; a rollback still raises immediately. So does
    a private tip that by then holds work this merge did not make: the merge stands, and the bead
    stays open for the re-run.

    "The COMBINATION may be red" is precisely a statement about the TREE: a merge onto a base that
    moved since the branch forked produces a tree neither parent has, the (tree, cmd_hash) lookup
    misses, and this runs in full. When the base did NOT move the merge tree is byte-identical to
    the branch tip submit already validated, so there is no combination to test — that is ADR
    Decision 4 (bh-ku9n9.17), and the ledger key is the entire test for it (see
    `_validate_molecule_checkout` for why no second tree comparison exists).

    A run that raises (refused, interrupted) gave no verdict: `work_land_proof.no_verdict` undoes
    the merge or marks it landed but not validated, and the bead is not bounced (bh-fb9e9r).
    ``restore_branch()`` then puts a branch the merge replayed back to its approved tip."""
    merged = api.worktree.merged_tip(main, base, pre)
    try:
        vrc = _postland_bead_rc(
            api,
            cfg,
            entry,
            main,
            base,
            pre,
            bead,
            on_main,
            override_reason,
            override_actor,
            lands_bead=True,
        )
    except BaseException as exc:
        work_land_proof.no_verdict(
            api,
            entry,
            main,
            base=base,
            pre=pre,
            merged=merged,
            subject=bead,
            verb=f"merge {bead}",
            slot_attrs=slot_attrs,
            exc=exc,
            restore_branch=restore_branch,
        )
        raise
    if vrc == 0:
        return 0
    rolled = api._rollback_or_keep(entry, main, base, pre, slot_attrs, merged)
    if rolled:
        bounced = api.work_logic.bounce_review_state(
            main,
            bead,
            "combined-state red after merge — may be an interaction with "
            "already-merged siblings; rebase on the current tip and fix",
        )
        api.typer.echo(
            f"✗ {bead} merged clean but the {base} tip is RED in combination (exit "
            f"{vrc}) — rolled {base} back to {pre[:7]} and " + _bounce_tail(api, bead, bounced),
            err=True,
        )
        raise api.typer.Exit(vrc)
    if api.worktree.safe_to_rewrite(main, base):
        work_land_proof.landed_red(
            api,
            main,
            base=base,
            merged=merged,
            subject=bead,
            verb=f"merge {bead}",
            rc=vrc,
            kept=api.worktree.undo_issue(
                api.worktree.clone_for_branch(entry, base), base, merged, pre
            ),
        )
        raise api.typer.Exit(vrc)
    merge_sha = api.worktree._ref_sha(main, base)
    note = (
        f"Post-land validation failed (exit {vrc}) after merge {merge_sha} on shared {base}; "
        "merge stands and bead is landed. Fix forward: revert the merge or land a follow-up fix."
    )
    if api.bd_cli.routes(main).issue_note(bead, note).returncode != 0:
        api.typer.echo(f"⚠ could not record post-land red alert on {bead}: {note}", err=True)
    api.typer.echo(f"✗✗ {note}", err=True)
    return vrc


def impl__record_merge_commit(api, bead, main, base):
    """Append the just-landed merge commit's own sha onto `bead`'s `git.commits` linkage
    (bh-1b0rc.2, docs/design/bead-commit-linkage-contract.md). On a shared base the caller
    records it immediately after the no-ff merge, before post-land validation; on a rewriteable
    base it records only after validation so a rolled-back sha never enters the linkage. A
    metadata write failure warns rather than hiding a merge that already landed."""
    try:
        merge_sha = api.worktree._ref_sha(main, base)
        if merge_sha:
            api.git_linkage.record_commits(bead, main, [merge_sha])
    except Exception as exc:
        api.typer.echo(f"⚠ failed to record commit linkage for {bead}: {exc}", err=True)


class _BeadBranch:
    """What a land did to the bead's ``branch``, so that undoing the land undoes that and nothing
    else. A land undone without a verdict leaves the bead approved, so a branch its merge replayed
    goes back to the approved tip: the one ``branch`` has when this is made, before the merge."""

    def __init__(self, api, main, bead, branch, target):
        self.api, self.main, self.bead = api, main, bead
        self.branch, self.target = branch, target
        self.approved = self.made = api.worktree._ref_sha(main, branch)

    def merged(self, how):
        """Note a merge right after it. A replay moves the branch once, so its previous tip (the
        reflog's) must be the one this land knew; if not, someone else's commit is in there."""
        if how != "rebased":
            return
        tip = self.api.worktree._ref_sha(self.main, self.branch)
        start = self.api.worktree._ref_sha(self.main, f"{self.branch}@{{1}}")
        self.made = tip if self.made and start == self.made else ""

    def restore(self):
        """Undo the replay, or say why the branch is left as it is."""
        api, branch, approved = self.api, self.branch, self.approved
        now = api.worktree._ref_sha(self.main, branch)
        if now == approved:
            return
        if self.made == approved:
            issue = "this merge did not move it there"
        else:
            issue = api.worktree.undo_issue(self.target, branch, self.made, approved)
        if not issue:
            if api.worktree.reset_hard(self.target, approved) == 0:
                return
            issue = "git could not reset it"
        api.typer.echo(
            f"⚠ {branch} is left at {now[:12]}, not at {approved[:12]}, the tip approved for "
            f"{self.bead}: {issue}",
            err=True,
        )


def _record_rebased_commits(api, bead, main, entry, branch, base_before, how):
    """Persist the final child SHAs produced by successful merge-time replay.

    Submit linked the reviewed pre-rebase identities.  ``try_merge_rebase`` may replay those
    commits onto a newer container tip before landing, so the assembled epic needs both identities
    as durable provenance.  Record only after combined validation accepts the merge; like the
    existing merge-bubble linkage, metadata failure is non-fatal once code has landed.
    """
    if how != "rebased":
        return
    try:
        shas = api.worktree.commit_shas(entry, branch, base_before)
        if shas:
            api.git_linkage.record_commits(bead, main, shas)
    except Exception as exc:
        api.typer.echo(f"⚠ failed to record post-rebase commit linkage for {bead}: {exc}", err=True)


def _land_shared_bead(
    api,
    cfg,
    entry,
    main,
    bead,
    branch,
    base,
    target,
    slot_attrs,
    *,
    revalidate,
    on_main,
    override_reason="",
    override_actor="",
    tip="",
):
    """A bead's shared land (``work_shared_land``): the local land's own rebase-retry merge and
    post-merge validation, run against the fetched integration tip, then the lease push with a
    bounded retry. A red combination resets the unpushed merge and bounces the bead, as a
    rewritable tip does in a local land. Returns the confirmed :class:`work_shared_land.Landed`.

    ``rebased`` is sticky across attempts: an attempt that replayed the bead rewrote its branch
    for good, so even when a later attempt merges it cleanly the landed ``how`` stays
    ``rebased`` and the replayed SHAs (over the final fetched tip) enter the linkage. ``tip`` is
    the approved commit: an attempt merges it, or what the attempt before it replayed it into."""
    rebased = [False]
    checked = [tip]
    bead_branch = _BeadBranch(api, main, bead, branch, target)

    def merge(_fetched):
        how = api._merge_bead_no_ff(
            entry, branch, base, target, cfg, bead, main, slot_attrs, tip=checked[0]
        )
        bead_branch.merged(how)
        if checked[0]:
            checked[0] = api.worktree._ref_sha(main, f"{base}^2") or checked[0]
        rebased[0] = rebased[0] or how == "rebased"
        return "rebased" if rebased[0] else how

    def validate(fetched):
        if not revalidate:
            return 0
        return _postland_bead_rc(
            api, cfg, entry, main, base, fetched, bead, on_main, override_reason, override_actor
        )

    def on_red(dropped, vrc):
        api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": "rolled_back"})
        bounced = api.work_logic.bounce_review_state(
            main,
            bead,
            "combined-state red after merge onto the fetched integration tip — may be "
            "an interaction with work other frames landed; rebase on the current tip and fix",
        )
        api.typer.echo(
            f"✗ {bead} merged clean but the fetched {base} tip is RED in combination (exit "
            f"{vrc}) — nothing pushed; {dropped} and " + _bounce_tail(api, bead, bounced),
            err=True,
        )
        raise api.typer.Exit(vrc)

    return work_shared_land.land(
        api,
        cfg,
        entry,
        main,
        base,
        subject=bead,
        verb=f"merge {bead}",
        merge=merge,
        validate=validate,
        on_red=on_red,
        restore_branch=bead_branch.restore,
        single_attempt=bool(override_reason),
    )


def impl__merge_bead(api, cfg, bead, hive, rm, override_reason="", override_actor=""):
    """Serialize the land of a single approved bead onto its integration base: guard open + review
    resolved + a small clean conventional history, hold the merge slot, rebase-retry merge
    `--no-ff`, re-validate the combined tip on a main-gate, close the bead. The single-bead
    sibling of `_merge_molecule` / `merge_group`; `merge` is the thin 3-way dispatch over them."""
    started = api.time.perf_counter()
    entry, main, target, branch = api.worktree.locate(cfg, hive, bead)
    bead_data = api.bd.show(bead, main)
    if bead_data and str(bead_data.get("status")) == "closed":
        integration = api.config.integration_branch(cfg, entry)
        landed_on = _closed_merged_base(api, entry, bead, bead_data, branch, integration)
        if landed_on:
            api.typer.echo(f"✓ {bead} is already merged on {landed_on}; nothing to reconcile")
            return
    api._guard_open(bead_data, bead)
    landing_pr = api.config.work_landing(cfg, entry) == "pr"
    integration = api.config.integration_branch(cfg, entry)
    base = api._guard_bead_land_base(entry, bead, integration)
    shared = not landing_pr and work_shared_land.active(api, cfg, entry, base, integration)
    if shared:
        _sync_shared_base(api, cfg, entry, main, base, "bead")
    # A post-land main-gate failure leaves the merge on the shared base (never rewritten) while
    # recording review=changes-requested.  A branch already contained by its base needs only
    # bookkeeping, so it is detected BEFORE review-state gating; ordinary bounced work that is
    # not landed still takes the gate refusal.
    contained = api.worktree.history(entry, branch, base)[0] == 0
    landed_here = contained and _landing_attributed(api, entry, base, bead, bead_data, branch)
    gates = api.work_logic.gate_listing(main, bead)
    if gates is None and not landed_here:  # a guard below reads them (bh-ya4lu5)
        api.work_logic.refuse_unread_gates(bead)
    if not (landed_here or (contained and api.already_landed(entry, branch, base))):
        api._guard_bead_merge_gates(bead, main, landing_pr, gates)
    tip = (
        ""
        if landed_here
        else _guard_approved_head(
            api, cfg, entry, main, bead, bead_data, branch, base, target, gates
        )
    )
    api.work_logic.guard_container_refresh(
        entry, base, integration, action=f"merge {bead} into {base}"
    )
    if api._guard_bead_clean_history(
        entry,
        branch,
        base,
        cfg,
        bead=bead,
        main=main,
        bead_data=bead_data,
    ):
        if override_reason:
            api.typer.echo(
                "✗ validation override requested, but the bead is already landed: a re-run "
                "closes it on a green verdict only, never on an override",
                err=True,
            )
            raise api.typer.Exit(1)
        api._reconcile_landed_bead(cfg, entry, main, bead, bead_data, branch, base, hive, rm)
        return
    api._guard_signed_history(entry, branch, base, cfg)
    if base == integration and landing_pr:
        if override_reason:
            api.typer.echo(
                "✗ validation override requested, but PR landing has no local merge validation "
                "boundary",
                err=True,
            )
            raise api.typer.Exit(1)
        api._open_landing_pr(cfg, entry, main, bead, bead_data, branch, base)
        return
    slot_attrs = {"bh.merge.kind": "bead", "bh.hive": api._hive(entry)}
    mode = api.config.validation_mode(cfg, entry)
    on_main = base == integration
    revalidate = _bead_revalidates(mode, on_main)
    if override_reason and not revalidate:
        api.typer.echo(
            "✗ validation override requested, but this merge has no validation boundary under "
            f"work.validation={mode}",
            err=True,
        )
        raise api.typer.Exit(1)
    # A run sent at submit for this tree is waited for before the slot, never inside it.
    waited = None
    if override_reason:  # an override lands without it (the runs are of no use any more)
        work_predispatch.cancel(api, cfg, entry, main, bead, why="the merge overrides validation")
    if (
        work_predispatch.configured(cfg)
        and on_main
        and revalidate
        and not shared
        and not override_reason
    ):
        waited = work_predispatch.wait(api, cfg, entry, main, bead=bead, branch=branch, base=base)
        if waited.slept:  # minutes may have passed: the bead may have been bounced meanwhile
            api._guard_open(api.bd.show(bead, main), bead)
            gates = api.work_logic.gate_listing(main, bead)
            if gates is None:
                api.work_logic.refuse_unread_gates(bead)
            api._guard_bead_merge_gates(bead, main, landing_pr, gates)
            tip = _guard_approved_head(
                api, cfg, entry, main, bead, bead_data, branch, base, target, gates
            )
    with (
        _waited_scope(api, cfg, waited),
        api.work_group.merge_slot(main, slot_attrs, cfg=cfg, entry=entry),
    ):
        if shared:
            # The push is confirmed before any linkage or close below (condition 18 ordering).
            landed = _land_shared_bead(
                api,
                cfg,
                entry,
                main,
                bead,
                branch,
                base,
                target,
                slot_attrs,
                revalidate=revalidate,
                on_main=on_main,
                override_reason=override_reason,
                override_actor=override_actor,
                tip=tip,
            )
            base_before, how, merge_tip = landed.fetched, landed.how, landed.merged
            shared_base, postland_rc = False, 0
        else:
            # Read under the slot: a merge that landed while this one waited is part of `base`, and
            # a red combination must roll back this bead's merge only.
            base_before = pre = api.worktree._ref_sha(main, base)
            merge_tip = base
            if revalidate and not override_reason:
                work_land_proof.preflight(
                    api,
                    cfg,
                    entry,
                    main,
                    gate=work_land_proof.bead_gate(
                        api, cfg, entry, pre=pre, on_main=on_main, bead=bead
                    ),
                    branch=branch,
                    base=base,
                    pre=pre,
                    subject=bead,
                    verb=f"merge {bead}",
                )
            bead_branch = _BeadBranch(api, main, bead, branch, target)
            how = api._merge_bead_no_ff(
                entry, branch, base, target, cfg, bead, main, slot_attrs, tip=tip
            )
            bead_branch.merged(how)
            # A shared tip cannot be rolled back. Persist its bead linkage before a potentially
            # red post-land gate so a crash or red verdict cannot strand already-landed history.
            shared_base = not api.worktree.safe_to_rewrite(main, base)
            if shared_base:
                api._record_merge_commit(bead, main, base)
            postland_rc = 0
            if revalidate:
                if override_reason:
                    postland_rc = api._postland_revalidate_bead(
                        cfg,
                        entry,
                        main,
                        base,
                        pre,
                        bead,
                        slot_attrs,
                        on_main,
                        override_reason,
                        override_actor,
                        restore_branch=bead_branch.restore,
                    )
                else:
                    postland_rc = api._postland_revalidate_bead(
                        cfg,
                        entry,
                        main,
                        base,
                        pre,
                        bead,
                        slot_attrs,
                        on_main,
                        restore_branch=bead_branch.restore,
                    )
        _record_rebased_commits(api, bead, main, entry, branch, base_before, how)
        if not shared_base:
            api._record_merge_commit(bead, main, merge_tip)
        if not postland_rc:
            api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": how})
        _pair_container_or_exit(api, cfg, entry, main, bead, base)
        try:
            closed, kept = api.work_logic.close_merged_outcome(bead, main, "merged", data=bead_data)
            api._clear_review_label(bead, bead_data, main)
        except Exception:
            assignee = str(bead_data.get("assignee") or "").strip()
            api.typer.echo(
                f"✗ {bead} MERGED SUCCESSFULLY ({branch} --no-ff → {base}) but its "
                f"bookkeeping did not complete.\n"
                f"  THE CODE IS ON {base} — do not re-implement or re-submit it.\n"
                f"  Unreconciled: bead {bead}"
                f"{f', assignee {assignee!r}' if assignee else ''}, branch {branch}.\n"
                f"  Re-run `{api.config.BINARY_ALIAS} work merge {bead}` — it is idempotent "
                "over an already-landed branch and will finish the reconcile.",
                err=True,
            )
            raise
        if closed:
            _reap_accepted_safety_refs(api, entry, branch, boundary="merge close")
            _milestone_merged(api, cfg, entry, main, base, integration, [bead], hive)
    if closed:
        _reap_backups_after_land(api, cfg, entry, main, [bead], base)
        _post_merge_backfill(api, cfg, entry, main, base, integration, [bead], base_before)
    api.otel.record_merge_duration(
        api.time.perf_counter() - started, {"bh.merge.kind": "bead", "bh.merge.how": how}
    )
    try:
        attrs = {"bh.merge.kind": "bead", "bh.hive": api._hive(entry)}
        api._emit_bead_flow(bead, bead_data, main, attrs, rows=gates)
    except Exception:
        pass
    api.otel.count_bead_transition("merged")
    _publish_nonwriter_merge(api, cfg, entry, main, bead)
    _post_land_probe(api, cfg, entry, main, base, integration, [], hive)
    note = ""
    if how == "rebased":
        note = " (rebased onto a newer base first)"
    elif how == "union":
        note = " (landed via union conflict resolution)"
    if rm:
        api.worktree.reclaim_merged(hive, bead)
    if kept:
        api.typer.echo(f"merged {bead} ({branch} --no-ff → {base}){note}")
        api.typer.echo(api.work_logic.kept_open_line(bead, kept))
    elif not closed:
        assignee = str(bead_data.get("assignee") or "").strip()
        api.typer.echo(
            f"✗ merged {bead} ({branch} --no-ff → {base}){note} but FAILED to close it"
            f"{f' (assignee {assignee!r})' if assignee else ''} — run "
            f"`{api.config.BINARY_ALIAS} worktree mark-landed {bead}`",
            err=True,
        )
        raise api.typer.Exit(1)
    if postland_rc:
        api.typer.echo(
            f"✗ {bead} is closed as merged because its code is on shared {base}; "
            "post-land validation remains red and needs a fix forward",
            err=True,
        )
        raise api.typer.Exit(postland_rc)
    if not kept:
        api.typer.echo(f"✓ merged {bead} ({branch} --no-ff → {base}){note} and closed it")


def _milestone_merged(api, cfg, entry, main, base, integration, beads, hive, *, molecule=""):
    """The merge milestone (I10): record ``delivery:merged`` on the reports that track the work
    just closed on ``base``. Only a land on the canonical integration branch counts: a merge into
    a container is not on main yet, and the molecule's own land triggers its children.

    Never fails the merge: ``work_intake.on_work_merged`` is a no-op unless
    ``intake.external.enabled`` and turns every failure into a warning."""
    if base != integration:
        return
    members = (lambda: api._molecule_members(molecule, main)) if molecule else None
    api.work_intake.on_work_merged(cfg, entry, main, base, beads, hive, members)


def post_merge_backfill(cfg, entry, main, base, integration, beads, since, *, home, echo):
    """Continuous backfill (``backfill.continuous``): append the just-landed beads' commits and
    lifecycle timeline through the incremental passes (``docs/BACKFILL.md``).

    Runs AFTER the merge slot is released, only for a land on the canonical integration branch (a
    land into a container is not on main yet), and **never fails the merge**: it is a no-op
    unless the hive enabled it, and any problem, an unexpected exception included, becomes a
    warning through ``echo``. ``since`` is the integration tip before the land (where this
    merge's commits start). Shared by the bead, molecule and group merges."""
    if base != integration:
        return
    from .backfill_effective import continuous_may_run  # light: no engine import

    if not continuous_may_run(cfg):
        return  # off by default (host block and every hive overlay): no import, no bd/git call
    try:
        # lazy: only a hive that enabled it pays for the imports
        from . import backfill_cli, backfill_continuous

        if not backfill_continuous.settings(cfg, entry).enabled:
            return  # this hive neither enabled it nor overlays it on

        backfill_continuous.on_work_merged(
            cfg,
            entry,
            main,
            base,
            list(beads),
            seams=backfill_cli,
            home=home(),
            since=since or None,
        )
    except Exception as exc:  # noqa: BLE001 - the merge has landed; this is bookkeeping
        echo(f"⚠ continuous backfill did not run (the merge is unaffected): {exc}")


def _post_merge_backfill(api, cfg, entry, main, base, integration, beads, since):
    post_merge_backfill(
        cfg,
        entry,
        main,
        base,
        integration,
        beads,
        since,
        home=lambda: api.config.home(),  # noqa: PLW0108 - read inside the hook's try
        echo=lambda line: api.typer.echo(line, err=True),
    )


def _container_probe_seams(cfg, entry, main, integration, hive):
    """The real seams of the container probe: git in the hive clone, bd reads, the epic comment
    and ``refresh-probe`` state, and the lifecycle refresh (``refresh_epic_container``)."""
    from . import bd, bd_cli, work_logic, worktree

    dimension = work_container_probe.STATE_DIMENSION

    def git(args):
        return worktree._run_git(["git", "-C", str(main), *args], check=False, capture=True)

    def record(epic, state, text):
        result = bd_cli.routes(main).comment_add_authored(epic, text, author="bh", actor="")
        if getattr(result, "returncode", 0) != 0:
            raise RuntimeError(bd.err_line(result))
        bd_cli.state_operations(main).set_state(
            epic, dimension, state, reason="container probe", actor=""
        )

    def refresh(epic):
        return work_logic.refresh_epic_container(
            cfg, hive, epic, action="auto-refresh the container after a landing", warn=False
        )[3]

    return work_container_probe.Seams(
        git=git,
        show=lambda epic: bd.show(epic, main),
        upstream=lambda epic: worktree.integration_base(entry, epic, integration),
        read_state=lambda epic: bd.state(epic, dimension, main),
        record=record,
        refresh=refresh,
    )


def post_land_container_probe(
    cfg, entry, main, base, integration, landed, hive, *, echo, binary="bh"
):
    """The opt-in container probe (``work.container_probe``, bh-bqx9k2) after a land on the
    integration branch: report every active container's merge-tree verdict, optionally refresh
    the clean ones through the lifecycle refresh. A no-op (no git or bd call) unless enabled and
    ``base`` is the integration branch; runs after the merge slot and never fails the merge.
    Shared by the bead, molecule and group merges."""
    if base != integration:
        return
    policy = work_container_probe.settings(cfg, entry)
    if not policy.enabled:
        return
    try:
        work_container_probe.run(
            policy,
            _container_probe_seams(cfg, entry, main, integration, hive),
            base=base,
            landed=list(landed),
            echo=echo,
            binary=binary,
        )
    except Exception as exc:  # noqa: BLE001 - the merge has landed; this is a report
        echo(f"⚠ container probe did not run (the landing is unaffected): {exc}")


def _post_land_probe(api, cfg, entry, main, base, integration, landed, hive):
    post_land_container_probe(
        cfg,
        entry,
        main,
        base,
        integration,
        landed,
        hive,
        echo=lambda line: api.typer.echo(line, err=True),
        binary=api.config.BINARY_ALIAS,
    )


def _reap_accepted_safety_refs(api, entry, branch, *, boundary):
    """Best-effort exact cleanup only after merge bookkeeping accepts the landed branch."""
    reaped, failed = api.worktree.delete_safety_refs(entry, branch)
    if reaped:
        api.typer.echo(f"  reaped {len(reaped)} accepted safety ref(s) after {boundary}")
    if failed:
        api.typer.echo(
            f"⚠ {boundary} succeeded but safety ref cleanup was refused for: " + ", ".join(failed),
            err=True,
        )


def _pair_container_or_exit(api, cfg, entry, main, bead, base):
    """Condition 18 / M14 rule P for a merge INTO a container: the closed child's work now lives
    in the container, so the container's backup lands before the child is closed. A refused push
    leaves the bead open; the merge itself is already on the container, so re-running merge (its
    idempotent reconcile path) finishes the close once the remote is reachable."""
    try:
        work_backup.pair_container_merge(
            cfg=cfg, entry=entry, main=main, base=base, verb="closed", echo=api.typer.echo
        )
    except work_backup.PairingRefused as exc:
        api.typer.echo(
            f"✗ {bead} is merged into {base} but {exc}; the bead was NOT closed — re-run "
            f"`{api.config.BINARY_ALIAS} work merge {bead}` once the backup remote is reachable "
            "(it reconciles without re-merging)",
            err=True,
        )
        raise api.typer.Exit(1) from None


def _reap_backups_after_land(api, cfg, entry, main, beads, base):
    """Best-effort pairing retention (M14 D7) after a land: reap covered backup refs and judge
    the landed beads' grace rules. Only a land onto the integration branch can cover anything."""
    if base != api.config.integration_branch(cfg, entry):
        return
    work_backup.reap_after_land(
        cfg=cfg,
        entry=entry,
        main=main,
        beads=beads,
        echo=lambda line: api.typer.echo(line, err=line.startswith("⚠")),
    )
