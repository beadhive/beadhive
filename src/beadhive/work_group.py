"""Work-group (batch) mechanics for `ws work` — claim + merge a set of beads as ONE unit.

A *batch* is several beads sharing a `batch:<group>` label (the data model — label/spec field +
cohesion/size validation — already landed in 8v8.1), handled by ONE agent in ONE shared
`wt/batch/<group>` worktree, then validated and merged ONCE as a single `--no-ff` bubble with the
per-bead commits preserved inside (lossless / bisectable). Split out of `work.py` so the
single-bead lifecycle verbs stay the default path and a different file carries the opt-in batch
logic. The bd seam is `bd.run` / `bd.show` / `bd.state`; the shared guards (`_guard_open` /
`_guard_not_other` / `open_gate_lines` / `_history_ok` / `_stamp`) live in the typer-free
`work_logic`,
so this module never imports `work` at all — it depends only on `bd` / `work_logic` / `worktree`.
"""

from __future__ import annotations

import json
import os
import signal
import time
from contextlib import contextmanager

import typer

from . import (
    bd_cli,
    host,
    identity,
    otel,
    selective_validation,
    validation_bypass,
    work_local_lock,
    worktree,
)
from .config_consumer_ports import work_settings as config

BATCH_PREFIX = "batch/"  # a work-group's shared worktree branch is wt/batch/<group>

# Merge-slot staleness (bh-62ex): a slot orphaned by a killed merge (SIGTERM/SIGKILL mid-run)
# self-heals instead of wedging the pipeline. A same-host holder is judged by pid liveness
# (reclaim iff the process is gone); a cross-host holder — whose pid we can't probe — falls back
# to this generous TTL, set well beyond any real merge (~2 min) so a live merge is never stolen.
_SLOT_TTL_SECONDS = 30 * 60
_SLOT_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, name)
)


def _slot_holder(actor: str) -> str:
    """A structured merge-slot holder token embedding host+pid+acquire-time so a later acquirer can
    tell a live holder from an orphan. The human actor stays the leading field for readability.
    `host` is the stable `host_id()` UUID (bh-ytbb.4), not `socket.gethostname()` — a machine
    rename must not orphan its own slot, and a reused hostname must not let reclaim steal a live
    one from a different machine."""
    name = actor or "unknown"
    return f"{name}|host={host.host_id()}|pid={os.getpid()}|ts={int(time.time())}"


def _parse_holder(token) -> dict:
    """Parse a `_slot_holder` token into its `{host, pid, ts}` fields; `{}` for a legacy/bare or
    empty holder (which is never reclaimed)."""
    if not isinstance(token, str):
        return {}
    fields: dict[str, str] = {}
    for part in token.split("|")[1:]:
        if "=" in part:
            key, val = part.split("=", 1)
            fields[key] = val
    return fields


def _pid_alive(pid: int) -> bool:
    """True iff a process with `pid` exists on this host (POSIX ``kill -0``)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists — just not ours to signal
    except (OverflowError, ValueError, OSError):
        return False
    return True


def _holder_is_stale(token, ttl: int = _SLOT_TTL_SECONDS) -> bool:
    """Whether the current slot holder is an orphan safe to reclaim. Prefer a same-host pid probe
    (reclaim iff the holder process is gone); fall back to a generous TTL for a cross-host holder
    or one with no timestamp. A legacy/bare holder (no fields) is NEVER reclaimed — conservative,
    so a live merge whose token we can't read is never stolen."""
    fields = _parse_holder(token)
    if not fields:
        return False
    token_host, pid_s, ts_s = fields.get("host"), fields.get("pid"), fields.get("ts")
    if token_host == host.host_id() and pid_s and pid_s.isdigit():
        return not _pid_alive(int(pid_s))
    if ts_s and ts_s.isdigit():
        return (time.time() - int(ts_s)) > ttl
    return False


def _current_holder(bd, main):
    """The slot's current holder token via ``bd merge-slot check --json`` (None if unreadable)."""
    res = bd.merge_slot_check()
    if res.returncode != 0 or not (res.stdout or "").strip():
        return None
    try:
        return (json.loads(res.stdout) or {}).get("holder")
    except (ValueError, TypeError):
        return None


def _acquire_slot(bd, main, holder) -> bool:
    """Acquire the slot as `holder`; on a held slot, reclaim a demonstrably-orphaned holder (dead
    pid / TTL-exceeded) exactly once and retry. Returns True iff the slot is held on return."""
    if bd.merge_slot_acquire(holder).returncode == 0:
        return True
    if _holder_is_stale(_current_holder(bd, main)):
        typer.echo("• merge slot held by an orphaned process — reclaiming", err=True)
        bd.merge_slot_release()
        return bd.merge_slot_acquire(holder).returncode == 0
    return False


def _install_slot_signal_release(release):
    """Install best-effort handlers that release the merge slot if the process is signalled
    mid-hold (SIGTERM from a timeout kill, Ctrl-C, hangup) — the crash-safe half of the release.
    SIGKILL can't be caught; the stale-holder reclaim on the next acquire is the backstop for that.
    Returns the previous handlers to restore. No-op off the main thread, where ``signal.signal``
    would raise."""
    installed: dict[int, object] = {}

    def _handler(signum, _frame):
        release()
        prev = installed.get(signum)
        signal.signal(signum, prev if prev is not None else signal.SIG_DFL)
        os.kill(os.getpid(), signum)  # re-raise with the restored disposition (normal exit code)

    for sig in _SLOT_SIGNALS:
        try:
            installed[sig] = signal.signal(sig, _handler)
        except (ValueError, OSError, RuntimeError):
            pass  # not the main thread / unsupported — skip; the reclaim path still covers it
    return installed


def _restore_signal_handlers(prev: dict) -> None:
    for sig, handler in prev.items():
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError, RuntimeError):
            pass


@contextmanager
def merge_slot(main, slot_attrs=None, *, cfg=None, entry=None):
    """Hold the hive's exclusive merge slot for the block: create (idempotent) -> acquire -> yield
    -> release, crash-safe on every exit path INCLUDING a mid-hold signal. The one merge-slot
    skeleton shared by the bead / molecule / batch land sites. When `slot_attrs` is given, also
    emit the slot wait/hold otel timings (the bead & molecule sites pass them; the batch site does
    not, so its otel is unchanged).

    bh-62ex: a merge killed mid-run (e.g. a foreground-timeout SIGTERM during the ~110s validation)
    used to leak the slot and wedge every retry with '✗ could not acquire merge slot'. Two guards
    now fix that: (1) signal handlers release the slot before the process dies, and (2) the acquire
    reclaims a holder whose owning process is gone (or that blew a generous TTL), so even an
    uncatchable SIGKILL self-heals on the next attempt."""
    actor = identity.resolve_actor()
    local = None
    routes = None
    if cfg is not None and work_local_lock.applies(cfg, entry):
        # bh-vx6qni.5: a non-writer frame under open + shared cannot write the bd slot row; the
        # host-local flock keeps two merges on this host apart and the CAS push serializes the rest.
        slot_mark = time.perf_counter()
        try:
            local = work_local_lock.acquire(entry, actor)
        except work_local_lock.LockHeld as exc:
            typer.echo(f"✗ could not acquire the merge lock — {exc}", err=True)
            raise typer.Exit(1) from None
    else:
        routes = bd_cli.routes(main)
        routes.merge_slot_create()  # idempotent: no-op once the hive's slot bead exists
        slot_mark = time.perf_counter()
        if not _acquire_slot(routes, main, _slot_holder(actor)):
            typer.echo("✗ could not acquire merge slot — another merge holds it", err=True)
            raise typer.Exit(1)
    slot_acquired = time.perf_counter()
    if slot_attrs is not None:
        otel.record_merge_slot_wait(slot_acquired - slot_mark, slot_attrs)

    released = False

    def _release():
        nonlocal released
        if not released:
            released = True
            if local is not None:
                local.release()
            else:
                routes.merge_slot_release()

    prev_handlers = _install_slot_signal_release(_release)
    try:
        yield
    finally:
        _restore_signal_handlers(prev_handlers)
        if slot_attrs is not None:
            otel.record_merge_slot_hold(time.perf_counter() - slot_acquired, slot_attrs)
        _release()


def members_of(group_arg: str) -> list[str]:
    """Parse `--group` into member bead ids (comma/whitespace separated, de-duped, order kept)."""
    seen: dict[str, None] = {}
    for tok in group_arg.replace(",", " ").split():
        if tok:
            seen.setdefault(tok, None)
    return list(seen)


def batch_label(data) -> str:
    """The `<group>` of a bead's `batch:<group>` label ('' if it carries none)."""
    for lbl in (data or {}).get("labels", []) or []:
        s = str(lbl)
        if s.startswith("batch:"):
            return s[len("batch:") :]
    return ""


def resolve_group(members, datas) -> str:
    """The single batch group name shared by every member (read from their existing
    `batch:<group>` labels). Refuse a member with no batch label, or a mix of groups — those
    aren't a runnable unit (8v8.1 validates this at plan time; we re-guard at the verb)."""
    names = {batch_label(datas[m]) for m in members}
    if "" in names:
        bare = [m for m in members if not batch_label(datas[m])]
        typer.echo(
            f"✗ not batch members (no batch:<group> label): {', '.join(bare)}\n"
            "  (an epic's un-batched children can also be claimed together via --collapse <epic>)",
            err=True,
        )
        raise typer.Exit(1)
    if len(names) != 1:
        typer.echo(f"✗ members span multiple batch groups: {', '.join(sorted(names))}", err=True)
        raise typer.Exit(1)
    return next(iter(names))


def _members(group_arg):
    members = members_of(group_arg)
    if not members:
        typer.echo("✗ --group needs at least one member id", err=True)
        raise typer.Exit(1)
    return members


def ready_children(epic, main) -> list[str]:
    """Ids of an epic's ready (un-closed) child beads, in listing order — the candidate members of
    a collapsed run. Returns `[]` when the epic has no listable children so callers refuse a
    runnable-empty collapse rather than crashing."""
    from . import bd  # lazy: avoids a circular import at module level

    kids = bd.children(epic, main)
    if not isinstance(kids, list):
        return []
    return [str(k["id"]) for k in kids if k.get("id") and str(k.get("status", "")) != "closed"]


def synthesize_batch_labels(members, epic, datas, main, actor) -> None:
    """Collapsed-claim pre-step: stamp a synthetic `batch:<epic>` label onto every member that
    carries no `batch:` label yet, so `resolve_group`'s existing precondition holds for an
    un-batched epic (it is NOT modified — this only makes its precondition true). Additive and
    idempotent: a member already carrying a batch label (planner-authored or a prior stamp) is left
    untouched, and no other label is ever removed."""
    label = f"batch:{epic}"
    for m in members:
        if batch_label(datas[m]):
            continue  # read-only w.r.t. existing (planner) batch labels — never overwrite
        if bd_cli.routes(main).issue_add_label(m, label, actor=actor).returncode != 0:
            typer.echo(f"✗ could not stamp {label} on {m}", err=True)
            raise typer.Exit(1)


def claim_collapsed(cfg, hive, epic, as_):
    """Collapsed claim: run an epic's ready children as ONE grouped session even when the planner
    authored no `batch:` labels. Synthesizes a `batch:<epic>` label on each un-batched ready child
    as a PRE-STEP (making `resolve_group`'s precondition true), then delegates to the existing
    `claim_group` — the same one-shared-`wt/batch/<group>`-worktree path the planner-batch flow
    uses. The stamping is additive/idempotent, so re-running a collapse is safe."""
    from . import bd, work_logic  # lazy: avoids a circular import at module level

    entry, main, _target, _branch = worktree.locate(cfg, hive, epic)
    members = ready_children(epic, main)
    if not members:
        typer.echo(f"✗ no ready children under {epic} to collapse", err=True)
        raise typer.Exit(1)
    actor = identity.resolve_actor(as_, config.work_identity(cfg, entry)["name"] or "")
    # Provision the epic container BEFORE the batch worktree so wt/batch/<epic> forks off
    # wt/bead/epic/<epic> (not main) — else merge --group lands on main and finish refuses.
    work_logic.ensure_container(cfg, hive, epic, main)
    datas = {m: bd.show(m, main) for m in members}
    synthesize_batch_labels(members, epic, datas, main, actor)
    claim_group(cfg, hive, ",".join(members), as_)


def claim_group(cfg, hive, group_arg, as_):
    """Group-aware claim: one shared `wt/batch/<group>` worktree + identity for every member.
    Guards each member first (open, and not another actor's), resolves the shared group name from
    the existing `batch:<group>` labels, provisions/stamps the one batch worktree (forked off the
    members' molecule), then `bd update --claim`s each member as the single actor."""
    from . import bd, work_lifecycle, work_logic  # lazy: guards/_stamp; avoids the cycle

    members = _members(group_arg)
    entry, main, _target, _branch = worktree.locate(cfg, hive, members[0])
    actor = identity.resolve_actor(as_, config.work_identity(cfg, entry)["name"] or "")
    datas = {}
    for m in members:
        data = bd.show(m, main)
        work_logic._guard_open(data, m)
        work_logic._guard_not_other(data, actor, m)
        if refusal := work_lifecycle.claim_refusal(data, m):
            typer.echo(refusal, err=True)
            raise typer.Exit(1)
        work_logic._guard_not_held_report(m, main)
        datas[m] = data
    # Reconcile the scheduler's collapsed groups (bh-n5z3.5): `bh work schedule` emits
    # operator-forced collapsed groups but stays read-only/advisory and never stamps batch:<group>
    # labels — so the exact `claim --group` it implies would refuse "not batch members". Self-heal:
    # if NO member carries a batch label and they share exactly one parent epic, synthesize
    # batch:<epic> labels (reusing the collapse pre-step) and patch datas in-memory so
    # `resolve_group`'s precondition holds. A partial/mixed-label group is left to refuse as before.
    if all(not batch_label(datas[m]) for m in members):
        parents = {str(datas[m].get("parent") or m.rpartition(".")[0]) for m in members}
        parents.discard("")
        if len(parents) == 1:
            epic_parent = next(iter(parents))
            synthesize_batch_labels(members, epic_parent, datas, main, actor)
            for m in members:
                datas[m]["labels"] = [*(datas[m].get("labels") or []), f"batch:{epic_parent}"]
    group = resolve_group(members, datas)
    # Provision the epic container first (idempotent) so the batch branch forks off
    # wt/bead/epic/<epic>, not main — makes planner-batch and schedule-driven groups land into the
    # container too, matching per-bead claim's _maybe_open_molecule behavior (bh-n5z3.2).
    epic = work_logic.parent_epic(members[0], main, datas[members[0]])
    if epic:
        work_logic.ensure_container(cfg, hive, epic, main)
    entry, target, branch = worktree.ensure(
        cfg, hive, branch=f"{BATCH_PREFIX}{group}", base_bead=members[0]
    )
    # Guard: the batch worktree MUST be checked out on its own wt/batch/<group>
    # branch. If it resolved onto another seat's dir (e.g. the coordinator's wt/bead/epic/<epic>,
    # which shares the leaf in collapsed mode), commits would silently land on the wrong branch and
    # `merge --group` would find no delta. Hard-fail rather than stamp+claim into the wrong tree.
    on = worktree.current_branch(target)
    if on != branch:
        typer.echo(
            f"✗ refusing to claim batch {group}: worktree {target} is on '{on}', not '{branch}'.\n"
            f"  A batch/collapsed session needs its OWN wt/batch/<group> worktree; this dir\n"
            f"  belongs to another seat. Committing here would land on the wrong branch.",
            err=True,
        )
        raise typer.Exit(1)
    work_logic._stamp(cfg, entry, target, actor)
    from . import work_backup, work_pairing_policy

    pairing = work_pairing_policy.read(main)
    for m in members:
        from . import guard

        guard.require_capability("claim", hive, cfg=cfg, hive_dir=main)
        if bd_cli.routes(main).issue_claim(m, actor=actor).returncode != 0:
            raise typer.Exit(1)
        try:  # M14 D4: the claiming frame, best-effort (an unattributed claim is never rewound)
            work_backup.record_claim_frame(main, m, actor, policy=pairing)
        except Exception as exc:
            typer.echo(f"⚠ could not record the claiming frame for {m}: {exc}", err=True)
        otel.count_bead_transition("claimed", {"bh.bead": m, "bh.batch": group})
    typer.echo(
        f"✓ claimed batch {group} ({len(members)} beads: {', '.join(members)}) as {actor}; "
        f"worktree {target}"
    )
    from . import work_intake

    # the started milestone (bh-dev42): free unless opted in, never fails the claim
    work_intake.on_work_claimed(cfg, entry, main, members, actor, hive)
    if not worktree.in_bead_worktree(target):
        typer.echo(
            f"\nWARNING: cwd is not the batch worktree — edits here target the wrong tree.\n"
            f'  → cd "{target}"  # the whole group is implemented in this one worktree',
            err=True,
        )


def _record_group_commits(members, main, shas: list[str]) -> None:
    """Append `shas` onto EVERY member's `git.commits` linkage (bh-1b0rc.2,
    docs/design/bead-commit-linkage-contract.md) — same conceptual verb as the single-bead
    submit/merge paths, fanned out across the group's members since one shared batch branch (or
    one shared `--no-ff` merge bubble) carries all their commits. Non-fatal by construction: a
    metadata write must never fail a submit/merge whose code already landed — a failure is
    surfaced as a warning, never swallowed silently and never raised."""
    shas = [s for s in shas if s]
    if not shas:
        return
    from . import git_linkage  # lazy: mirrors this module's existing bd/work_logic imports

    try:
        for m in members:
            git_linkage.record_commits(m, main, shas)
    except Exception as exc:  # best-effort: linkage must never fail a submit/merge
        typer.echo(f"⚠ failed to record commit linkage for {', '.join(members)}: {exc}", err=True)


def _validate_group_checkout(
    entry, cfg, head_sha, base_sha, repo_path, *, phase: str, reuse: bool, target_ref: str
) -> int:
    """Validate a batch branch through the configured attestation boundary.

    A validation bypass remains one audited bypass of the phase's monolithic command. With no
    key catalog, retain the existing group behavior, including submit/merge reuse policy. With a
    catalog, run selected keys in clean checkouts and allow exact-tree proof from an earlier
    lifecycle phase to satisfy them.
    """
    if (
        not repo_path.exists()
        or not worktree.is_clean(repo_path)
        or worktree.head_full_sha(repo_path) != head_sha
    ):
        typer.echo("✗ batch selection checkout no longer matches the pinned head", err=True)
        raise typer.Exit(1)
    command = config.validate_cmd(cfg, entry, phase)
    if validation_bypass.enabled(cfg, entry) or not selective_validation.configured(cfg, entry):
        return worktree.clean_checkout(
            entry,
            head_sha,
            command,
            cfg=cfg,
            reuse=reuse,
            phase=phase,
            target_ref=target_ref,
        )
    from .validation_key_runner import CheckoutKeyRunner

    return selective_validation.run(
        entry,
        cfg,
        base_rev=base_sha,
        head_rev=head_sha,
        phase=phase,
        legacy_cmd=command,
        repo_path=str(repo_path),
        target_ref=target_ref,
        runner=CheckoutKeyRunner(
            worktree,
            entry,
            head_sha,
            cfg=cfg,
            reuse=True,
            phase=phase,
            target_ref=target_ref,
        ),
    )


def _guard_group_refs(main, branch, head_sha, base, base_sha, *, boundary: str) -> None:
    """Fail when either ref moved after the immutable validation snapshot was pinned."""
    moved = []
    if worktree._ref_sha(main, branch) != head_sha:
        moved.append(branch)
    if worktree._ref_sha(main, base) != base_sha:
        moved.append(base)
    if moved:
        typer.echo(
            f"✗ {', '.join(moved)} moved during batch validation — refusing to {boundary}; "
            "retry against the new refs",
            err=True,
        )
        raise typer.Exit(1)


def _guard_group_base_ancestor(entry, branch, head_sha, base, base_sha, *, boundary: str) -> None:
    """Require the pinned integration base to be part of the validated batch tree.

    A sibling batch can advance an epic container after this batch forked. Validating only the
    stale batch head and then merging it into that newer base would compose a tree no validation
    ever saw. An unreadable ancestry result fails in the same safe direction as divergence.
    """
    if worktree.base_of(entry, base_sha, head_sha) == base_sha:
        return
    typer.echo(
        f"✗ {base} is not an ancestor of {branch} — refusing to {boundary} an unvalidated "
        "composition.\n"
        f"  Rebase {branch} onto {base}, resolve any conflicts, then resubmit the batch.",
        err=True,
    )
    raise typer.Exit(1)


def submit_group(cfg, hive, group_arg, as_, after_gate=None):
    """Hand a whole work-group off to review from the ONE shared `wt/batch/<group>` worktree.
    Mirrors single-bead `submit` (clean tree, right branch, clean-checkout validation) with the
    batch history budget RELAXED to `max_commits × members`, then opens EXACTLY ONE review gate
    whose reason names every member — so the gate is description-visible to `review_gates(m)` for
    every member (a single `approve` on any member clears it, and a stray per-bead merge stays
    blocked) — and flips each member to `review=pending`. The batch's missing group-submit verb was
    the fail-open: a batch had no path to open a review gate before `merge --group` (bh-n5z3.4).

    ``after_gate(entry, main, members, branch, actor)``, when given, runs once the gate is open
    and every member is review=pending (submit's advisory-lane kick-off, bh-8uqmq8)."""
    from . import bd, work_logic  # lazy: guards/ensure_review_gate live in work_logic; avoid cycle

    members = _members(group_arg)
    entry, main, _target, _branch = worktree.locate(cfg, hive, members[0])
    actor = identity.resolve_actor(
        work_logic.opt_str(as_), config.work_identity(cfg, entry)["name"] or ""
    )
    datas = {}
    for m in members:
        data = bd.show(m, main)
        work_logic._guard_open(data, m)
        work_logic._guard_holds_claim(data, actor, m)  # must still hold the claim to open a gate
        datas[m] = data
    group = resolve_group(members, datas)

    _entry, _main, target, branch = worktree.locate(cfg, hive, branch=f"{BATCH_PREFIX}{group}")
    if not worktree._branch_exists(main, branch):
        typer.echo(f"✗ no batch branch {branch} — was the group claimed?", err=True)
        raise typer.Exit(1)
    if not worktree.is_clean(target):
        typer.echo("✗ working tree not clean — commit or discard changes first", err=True)
        raise typer.Exit(1)
    cur = worktree.current_branch(target)
    if cur != branch:
        typer.echo(f"✗ on branch {cur or '(detached)'}, expected {branch}", err=True)
        raise typer.Exit(1)

    base = worktree.integration_base(entry, members[0], config.integration_branch(cfg, entry))
    head_sha = worktree.head_full_sha(target)
    base_sha = worktree._ref_sha(main, base)
    if not head_sha or not base_sha:
        typer.echo("✗ could not pin batch validation revisions", err=True)
        raise typer.Exit(1)
    _guard_group_base_ancestor(entry, branch, head_sha, base, base_sha, boundary="submit")
    count, subjects = worktree.history(entry, head_sha, base_sha, first_parent=True)
    limit = config.max_commits(cfg, entry) * len(members)  # relaxed: per-bead-commits × members
    ok, msg = work_logic._history_ok(count, subjects, limit)
    if not ok:
        typer.echo(f"✗ {msg} — self-refine before submitting the batch", err=True)
        raise typer.Exit(1)

    work_logic.refuse_unsubmittable(members[0], head_sha, main, config.review_gate(cfg, entry))
    rc = _validate_group_checkout(
        entry,
        cfg,
        head_sha,
        base_sha,
        target,
        phase="submit",
        reuse=False,
        target_ref=branch,
    )
    if not validation_bypass.is_bypassed(rc):
        otel.count_validation(rc == 0, {"bh.batch": group, "bh.work.phase": "submit"})
    if rc != 0:
        typer.echo(f"✗ clean-checkout validation failed (exit {rc}) — nothing submitted", err=True)
        raise typer.Exit(rc)
    _guard_group_refs(main, branch, head_sha, base, base_sha, boundary="open review")
    # Condition 18 / M14 rule P: every member's backup lands at the shared tip BEFORE the one
    # review gate and any member's review=pending is written. A refused push writes nothing.
    from . import work_backup

    try:
        work_backup.pair(
            cfg=cfg,
            entry=entry,
            main=main,
            beads=members,
            sha=head_sha,
            verb="submitted",
            cwd=target,
            echo=typer.echo,
        )
    except work_backup.PairingRefused as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None

    sha = head_sha
    _record_group_commits(members, main, worktree.commit_shas(entry, head_sha, base_sha))
    gate = config.review_gate(cfg, entry)
    if (
        gate.startswith("gh:")
        and worktree.push_branch(entry, branch, config.push_remote(cfg, entry)) != 0
    ):
        typer.echo("✗ failed to push branch for review — nothing submitted", err=True)
        raise typer.Exit(1)

    # ONE gate for the whole batch: the sha stays DIRECTLY after the marker (so the gate-marker
    # regex classifies it as review) and every member id is named in the reason (so the one gate is
    # description-visible to review_gates(m) for each member — approve on any member resolves it).
    reason = f"bh:review {sha} batch {group}: {', '.join(members)}"
    done = "validation ran and any backup push and member commit linkage stand"
    if gate.startswith("gh:"):
        done += f", and {branch} was pushed"
    work_logic.ensure_review_gate(main, members[0], sha, gate, reason=reason, done=done)
    for m in members:
        sres = bd_cli.routes(main).issue_set_state(
            m, "review=pending", reason=f"submitted {sha} (batch {group})"
        )
        if sres.returncode != 0:
            typer.echo(f"✗ failed to set review state on {m} — batch partially submitted", err=True)
            raise typer.Exit(1)
        otel.count_bead_transition(
            "review_pending", {"bh.review.gate": gate, "bh.bead": m, "bh.batch": group}
        )
    typer.echo(
        f"✓ submitted batch {group} @ {sha} ({len(members)} beads: {', '.join(members)}) — "
        f"opened one {gate} review gate (approve any member to clear it)"
    )
    if after_gate is not None:
        after_gate(entry, main, tuple(members), branch, actor)


def _reconcile_landed_group(
    main, group, branch, base, members, hive, rm=False, cfg=None, entry=None
):
    """Finish the bookkeeping half of a batch merge whose CODE already landed (bh-lvqs).

    The group-shaped twin of `work._reconcile_landed_bead`, and the payoff is larger here: a batch
    leaves N beads stranded rather than one, and the message this replaces told the operator to go
    hunting for the commits on another branch and cherry-pick them back — advice that would
    duplicate work already sitting on `base`. No re-merge, no re-validation, no merge-outcome
    metric: the merge is not happening now.

    Unlike a bead merge or a molecule finish, it owes no validation check first (bh-fb9e9r):
    `merge_group` validates the pinned head BEFORE it merges, and requires `base` to be that
    head's ancestor, so the merge tree is the validated tree and no refused or interrupted
    validation can leave a merge behind."""
    from . import bd, work_logic  # lazy: mirrors merge_group's own import placement

    datas = {m: bd.show(m, main) for m in members}
    reason = f"merged in batch {group}"
    with merge_slot(main, {"bh.merge.kind": "batch", "bh.batch": group}, cfg=cfg, entry=entry):
        if cfg is not None:
            from . import work_backup

            try:
                work_backup.pair_container_merge(
                    cfg=cfg, entry=entry, main=main, base=base, verb="closed", echo=typer.echo
                )
            except work_backup.PairingRefused as exc:
                typer.echo(f"✗ batch {group}: {exc}; no member was closed", err=True)
                raise typer.Exit(1) from None
        outcomes = {
            m: work_logic.close_merged_outcome(m, main, reason, data=datas.get(m)) for m in members
        }
        failed = [m for m in members if not outcomes[m][0] and not outcomes[m][1]]
        kept_open = {m: outcomes[m][1] for m in members if outcomes[m][1]}
    if rm:
        # Tolerant by construction: reconcile exists BECAUSE a previous run got part-way, so the
        # worktree it would remove may already be gone. A failure to remove an absent tree must
        # not turn a successful reconcile into an error — that would make the idempotent path
        # non-idempotent, which is the bug this bead is about.
        worktree.reclaim_merged(hive, branch)
    for m, blockers in kept_open.items():
        typer.echo(work_logic.kept_open_line(m, blockers))
    for m in members:
        if outcomes[m][0]:
            work_logic.report_open_gates(m, main)
    if failed:
        typer.echo(
            f"✗ batch {group} is ALREADY MERGED ({branch} → {base}) but these members could not "
            f"be closed: {', '.join(failed)} — close them manually. The code is on {base}; do NOT "
            f"cherry-pick or re-implement it.",
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(
        f"✓ batch {group} was already merged ({branch} → {base}) — reconciled bookkeeping for "
        f"{len(members)} bead(s): {', '.join(members)} (no re-merge)"
    )


def merge_group(cfg, group_arg, hive, rm, before_land=lambda _members: None):
    """Land a work-group as ONE `--no-ff` bubble. Mirrors the single-bead merge guards per member
    (no changes-requested, no open gate), then — under the hive merge slot, held once — validates
    the shared `wt/batch/<group>` branch from a clean checkout, merges it `--no-ff` into the
    members' molecule base (per-bead commits preserved inside the one bubble), and closes every
    member. The history budget is RELAXED to ~per-bead-commits × members (a cohesive batch is
    several beads' worth of commits on one branch). The slot is released on every path; on conflict
    the merge aborts and nothing is closed — work is never dropped."""
    # lazy: guards/open_gate_lines/_history_ok live in work_logic
    from . import bd, work_logic, work_metrics

    members = _members(group_arg)
    entry, main, _target, _branch = worktree.locate(cfg, hive, members[0])
    datas = {}
    for m in members:
        data = bd.show(m, main)
        work_logic._guard_open(data, m)
        datas[m] = data
    group = resolve_group(members, datas)

    review_states = bd.states_for(members, "review", main)
    gates = work_logic.gate_listing(main)
    if gates is None:
        work_logic.refuse_unread_gates(", ".join(members))
    for m in members:
        if review_states[m] == "changes-requested":
            typer.echo(f"✗ {m} has changes-requested — resume & resubmit, don't merge", err=True)
            raise typer.Exit(1)
        # ANY open gate blocks the batch (broad on purpose — security:* gates block in parallel
        # with review); the refusal enumerates each open gate by kind (bh-c3il).
        gate_lines = work_logic.open_gate_lines(m, main, rows=gates)
        if gate_lines:
            typer.echo(
                f"✗ {m}: open gate(s) block the batch merge:\n" + "\n".join(gate_lines), err=True
            )
            raise typer.Exit(1)
        rejection = work_metrics.standing_rejection(m, main, rows=gates)
        if rejection:
            line = work_metrics.rejection_line(m, rejection, submit=f"--group {group_arg}")
            typer.echo(line, err=True)
            raise typer.Exit(1)

    _entry, _main, target, branch = worktree.locate(cfg, hive, branch=f"{BATCH_PREFIX}{group}")
    if not worktree._branch_exists(main, branch):
        typer.echo(f"✗ no batch branch {branch} — was the group claimed?", err=True)
        raise typer.Exit(1)

    base = worktree.integration_base(entry, members[0], config.integration_branch(cfg, entry))
    if base == config.integration_branch(cfg, entry) and worktree.shared_integration_active(
        cfg, entry
    ):
        # A batch land onto the integration branch would merge locally without the shared land's
        # fetch and lease push (bh-4nozqp), leaving local and remote diverged: refuse it.
        typer.echo(
            f"✗ shared integration lands onto {base} through `merge <id>` / `finish <epic>` "
            f"only; `merge --group` onto {base} is not supported — nothing landed. Parent the "
            "batch under an epic so it lands into the molecule container, then finish the epic",
            err=True,
        )
        raise typer.Exit(1)
    work_logic.guard_container_refresh(
        entry,
        base,
        config.integration_branch(cfg, entry),
        action=f"merge batch {group} into {base}",
    )
    head_sha = worktree._ref_sha(main, branch)
    base_sha = worktree._ref_sha(main, base)
    if not head_sha or not base_sha:
        typer.echo("✗ could not pin batch validation revisions", err=True)
        raise typer.Exit(1)
    count, subjects = worktree.history(entry, head_sha, base_sha, first_parent=True)
    if count == 0 and worktree.landed_via_merge(entry, branch, base):
        # ALREADY LANDED — the batch merged and its bookkeeping half did not finish (bh-lvqs).
        # Reconcile every member and exit 0 instead of routing the operator to the
        # cherry-pick-it-back advice below, which would be actively wrong here: the commits are
        # not on some other branch, they are on `base`.
        _reconcile_landed_group(main, group, branch, base, members, hive, rm, cfg, entry)
        return
    if count == 0:
        # Distinguish 'work landed on the wrong branch' from a genuinely empty group so the
        # operator gets an actionable path instead of the generic submit message (ev1l).
        typer.echo(
            f"✗ batch {branch} has no commits over {base} — nothing to merge.\n"
            f"  If the group WAS implemented, its commits likely landed on the wrong branch\n"
            f"  (e.g. a coordinator seat wt/bead/epic/<epic>), not {branch}. Find them with:\n"
            f"      git -C {main} log --oneline {base}..wt/bead/epic/<epic>\n"
            f"  then move them onto {branch} (cherry-pick) and re-run; else abandon the group.",
            err=True,
        )
        raise typer.Exit(1)
    _guard_group_base_ancestor(entry, branch, head_sha, base, base_sha, boundary="merge")
    if not target.exists() or not worktree.is_clean(target):
        typer.echo("✗ batch working tree missing or not clean", err=True)
        raise typer.Exit(1)
    cur = worktree.current_branch(target)
    if cur != branch:
        typer.echo(f"✗ on branch {cur or '(detached)'}, expected {branch}", err=True)
        raise typer.Exit(1)
    if worktree.head_full_sha(target) != head_sha:
        typer.echo("✗ batch working tree HEAD does not match its pinned branch", err=True)
        raise typer.Exit(1)
    limit = config.max_commits(cfg, entry) * len(members)  # relaxed: per-bead-commits × members
    ok, msg = work_logic._history_ok(count, subjects, limit)
    if not ok:
        typer.echo(f"✗ {msg} — bounce back for self-refine", err=True)
        raise typer.Exit(1)

    # Enforce-signing (bh-ijd4): the batch bubble lands the same commits a per-bead merge would,
    # so the same gate applies — every commit in the range, not just the tip. No-op when off.
    if config.enforce_signing(cfg, entry):
        sok, smsg = work_logic._signing_ok(
            worktree.signature_status(entry, head_sha, base_sha), branch, base
        )
        if not sok:
            typer.echo(f"✗ {smsg}", err=True)
            raise typer.Exit(1)

    # Fail closed under human review (bh-n5z3.4): a batch lands only after `submit --group` opened
    # one review gate and `approve` resolved it — which leaves a RESOLVED review gate on members[0].
    # With none, the batch was never reviewed; refuse rather than land zero-review work (the old
    # fail-open, field-verified on epic bh-5cgm). A changes-requested member is caught by the loop
    # above, so a bounced batch (whose gate resolved on bounce) can't slip through here.
    if config.review_gate(cfg, entry) == "human":
        _open, resolved = work_logic.review_gates(members[0], main, rows=gates)
        approved_head = any(
            work_logic.is_approved_review_gate(gate)
            and work_logic.resolved_review_gate_sha(str(gate.get("description") or ""), main)
            == head_sha.lower()
            for gate in resolved
        )
        if not approved_head:
            typer.echo(
                f"✗ batch {group} has no resolved review gate for current head {head_sha} — "
                "it was never submitted/approved at this revision.\n"
                f"  Open ONE gate for the whole batch and approve it before merging:\n"
                f"      {config.BINARY_ALIAS} work submit --group {group_arg}\n"
                f"      {config.BINARY_ALIAS} work approve {members[0]}\n"
                f"      {config.BINARY_ALIAS} work merge --group {group_arg}",
                err=True,
            )
            raise typer.Exit(1)

    before_land(members)  # the merge's own guards passed
    started = time.perf_counter()
    with merge_slot(main, cfg=cfg, entry=entry):
        # Landing-boundary reuse on exact tree match (ADR Decision 4, bh-ku9n9.17): the ledger is
        # keyed on (TREE, cmd_hash), so a hit here means this exact content already passed this
        # exact command — the batch branch is unchanged since its submit. A changed tree or
        # command, or a stale/red entry, misses and runs.
        rc = _validate_group_checkout(
            entry, cfg, head_sha, base_sha, target, phase="merge", reuse=True, target_ref=base
        )
        if not validation_bypass.is_bypassed(rc):
            otel.count_validation(rc == 0, {"bh.batch": group, "bh.work.phase": "batch"})
        if rc != 0:
            typer.echo(f"✗ batch validation failed (exit {rc}) — nothing landed", err=True)
            raise typer.Exit(rc)
        _guard_group_refs(main, branch, head_sha, base, base_sha, boundary="merge")

        prof = config.work_identity(cfg, entry)
        agent = prof["mode"] == "agent"
        try:
            mrc, out = worktree.merge_no_ff(
                entry,
                head_sha,
                base,
                name=(prof["name"] or "") if agent else "",
                email=(prof["email"] or "") if agent else "",
                signing_key=(prof["signing_key"] or "") if agent else "",
                sign=prof["sign"] if agent else False,
                message=f"chore(merge): batch {group}",
            )
        except worktree.MergePreconditionError as exc:
            typer.echo(
                f"✗ workspace precondition failed — aborted, nothing landed: {exc}", err=True
            )
            raise typer.Exit(1) from None
        if mrc != 0:
            # The merger has no write authority to hand-resolve this (bh-2p6w — merger is "not
            # implement" per docs/design/roles-rbac-matrix.md), so the escalation is made
            # RECORDED + ROUTABLE state on every member, not just this stderr transcript.
            where, bounced = work_logic.record_merge_conflict_outcome(
                entry, branch, base, main, members, "batch merge"
            )
            typer.echo(
                f"✗ batch merge failed — aborted, nothing landed; "
                f"{work_logic.bounce_text(members, bounced)} (conflict in: {where}) — "
                f"resolve and re-submit the batch:\n{out}",
                err=True,
            )
            raise typer.Exit(mrc)

        # The batch's one `--no-ff` bubble sha, recorded onto EVERY member (bh-1b0rc.2) — `base`
        # now points at the just-landed merge commit.
        _record_group_commits(members, main, [worktree._ref_sha(main, base)])

        # Close each member AS ITS OWN ASSIGNEE, not the merging actor (bh-r8el) — see
        # `work._merge_bead`'s matching fix. `failed_close` drives the final message + exit
        # code below (bh-3nuo): never claim a member closed without checking.
        reason = f"merged in batch {group}"
        # Condition 18 / M14 rule P: a batch landing in a container pushes the container's
        # backup before any member is closed (a land onto the integration branch needs no push).
        from . import work_backup

        try:
            work_backup.pair_container_merge(
                cfg=cfg, entry=entry, main=main, base=base, verb="closed", echo=typer.echo
            )
        except work_backup.PairingRefused as exc:
            typer.echo(
                f"✗ batch {group} is merged into {base} but {exc}; no member was closed — "
                "re-run the group merge once the backup remote is reachable",
                err=True,
            )
            raise typer.Exit(1) from None
        outcomes = {
            m: work_logic.close_merged_outcome(m, main, reason, data=datas.get(m)) for m in members
        }
        failed_close = [m for m in members if not outcomes[m][0]]
        kept_open = {m: outcomes[m][1] for m in failed_close if outcomes[m][1]}

    otel.record_merge_duration(
        time.perf_counter() - started, {"bh.merge.kind": "batch", "bh.batch": group}
    )
    for m in members:
        otel.count_bead_transition("merged", {"bh.bead": m, "bh.batch": group})
    if rm:
        worktree.reclaim_merged(hive, branch)
    if base == config.integration_branch(cfg, entry):
        from . import work_backup, work_intake, work_merge

        # The merge milestone (I10) for the members that closed; a no-op unless intake is on, and
        # it never fails the merge.
        work_intake.on_work_merged(
            cfg, entry, main, base, [m for m in members if m not in failed_close], hive
        )
        work_backup.reap_after_land(
            cfg=cfg,
            entry=entry,
            main=main,
            beads=members,
            echo=lambda line: typer.echo(line, err=line.startswith("⚠")),
        )
        # Continuous backfill (opt-in): the closed members' commits and timeline, after the slot.
        work_merge.post_merge_backfill(
            cfg,
            entry,
            main,
            base,
            base,
            [m for m in members if m not in failed_close],
            base_sha,
            home=config.home,
            echo=lambda line: typer.echo(line, err=True),
        )
        # The container probe (opt-in, bh-bqx9k2): report every active container's merge-tree
        # verdict against the new tip; never fails the merge.
        work_merge.post_land_container_probe(
            cfg,
            entry,
            main,
            base,
            base,
            [],
            hive,
            echo=lambda line: typer.echo(line, err=True),
            binary=config.BINARY_ALIAS,
        )
    for m, blockers in kept_open.items():
        typer.echo(work_logic.kept_open_line(m, blockers))
    failed_close = [m for m in failed_close if m not in kept_open]
    if failed_close:
        typer.echo(
            f"✗ merged batch {group} ({len(members)} beads: {', '.join(members)}) "
            f"({branch} --no-ff → {base}) but FAILED to close: {', '.join(failed_close)} — "
            f"run `{config.BINARY_ALIAS} worktree mark-landed <id>` for each",
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(
        f"✓ merged batch {group} ({len(members)} beads: {', '.join(members)}) "
        f"({branch} --no-ff → {base}) and closed "
        + ("all members" if not kept_open else f"all but {', '.join(kept_open)} (kept open)")
    )
