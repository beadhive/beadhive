"""Shared-mode landing: merge onto the fetched integration tip and publish it under a lease.

Trust-profiles ADR, "Amendment 2026-12-05: shared integration for open hives", landing steps
1-8 (epic ``bh-vx6qni``, bead ``bh-4nozqp``). Under an effective ``open`` write policy with
``work.integration.mode: shared`` (:func:`beadhive.worktree.shared_integration_active`), a land
onto the integration branch publishes it, so frames integrate through git rather than through
one host's local ``main``:

1. the caller holds the local merge slot (the bd merge slot stays a local mutex);
2. fetch ``<remote>/<integration_branch>`` (:func:`beadhive.worktree.shared_fetch`) and
   fast-forward the local branch to it (:func:`sync_base`);
3. merge ``--no-ff`` onto that tip, run the configured validation (``work.validation``, exactly
   as for a local land) and secret-scan the new commits (:func:`beadhive.work_backup.secret_scan`);
4. push with ``--force-with-lease=<branch>:<fetched sha>`` (:func:`beadhive.worktree.shared_push`);
5. on a lost race reset the unpushed merge, refetch, re-merge and revalidate, up to
   ``work.integration.max_retries`` (default 3) retries;
6. a textual conflict bounces the bead to its author with the conflicting paths (the caller's
   merge step, unchanged from a local land), and nothing is pushed;
7. never force-push and never rewrite a pushed tip: only the local, unpushed merge is ever reset;
8. :func:`land` returns only once the push landed, so the caller writes the state that asserts
   the land (close, merged) after it.

Every merge, validation and bounce step is the caller's own local-mode code, passed in as a
callable, so a shared land validates and bounces exactly as a local one. This module owns the
fetch/merge/push loop and nothing else.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from . import work_backup, work_pairing_policy

#: ``work.integration.max_retries`` when unset: lost push races retried before giving up.
DEFAULT_MAX_RETRIES = 3


@dataclass(frozen=True)
class Landed:
    """A shared land whose push is confirmed on the remote."""

    #: The fetched integration tip the merge sits on (the land's ``pre``).
    fetched: str
    #: The pushed merge commit, now the remote's integration tip.
    merged: str
    #: The merge step's own result (a bead's ``clean``/``rebased``/``union``).
    how: object
    #: Lost races before this push landed.
    retries: int = 0


def active(api, cfg, entry, base: str, integration: str) -> bool:
    """Whether a land onto `base` takes the shared path: only a land onto the integration branch
    of a hive in shared integration. A land into a container stays local, and so does every land
    when the mode is ``local``, inert or unresolvable (fails closed)."""
    return base == integration and api.worktree.shared_integration_active(cfg, entry)


def max_retries(api, cfg, entry) -> int:
    """``work.integration.max_retries`` (per hive > global > :data:`DEFAULT_MAX_RETRIES`), read
    key by key so a hive that sets only ``work.integration.mode`` keeps the global retry budget."""
    hive_work = (entry or {}).get("work") if isinstance(entry, Mapping) else None
    hive = hive_work.get("integration") if isinstance(hive_work, Mapping) else None
    fleet = api.config.work_value(cfg, None, "integration", None)
    value = DEFAULT_MAX_RETRIES
    for layer in (fleet, hive):
        if isinstance(layer, Mapping) and layer.get("max_retries") is not None:
            value = layer["max_retries"]
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return DEFAULT_MAX_RETRIES


def _git(api, cwd, *args):
    return api.worktree._run_git(["git", "-C", str(cwd), *args], check=False, capture=True)


#: The subject of a local land's merge bubble (``work merge`` / ``finish``).
_LAND_BUBBLE = re.compile(r"chore\(merge\): (?:bead|molecule) \S+")


def _ahead_hint(api, clone, base: str, fetched, local: str) -> str:
    """What to do about local `base` commits the remote lacks. When every first-parent commit is
    a land bubble (``chore(merge): bead|molecule <id>``), they are local lands that were never
    published (a land made before the hive switched to shared integration): say how to drop
    them. Anything else may be real local work, so only point at it."""
    log = _git(api, clone, "log", "--first-parent", "--format=%s", f"{fetched.sha}..{local}")
    subjects = [line for line in (log.stdout or "").splitlines() if line.strip()]
    if log.returncode == 0 and subjects and all(_LAND_BUBBLE.fullmatch(s) for s in subjects):
        if api.worktree.current_branch(clone) == base:
            drop = f"git -C {clone} reset --keep {fetched.ref}"
        else:
            drop = f"git -C {clone} branch -f {base} {fetched.ref}"
        return (
            f"They are only unpublished local land bubble(s) ({'; '.join(subjects)}): drop "
            f"them (`{drop}`)"
        )
    return f"Publish or drop them (`git -C {clone} log {fetched.ref}..{base}`)"


def sync_base(api, cfg, entry, base: str) -> str:
    """Fetch the integration branch and fast-forward the local `base` to the fetched tip; return
    that tip. Refuses (exit 1, nothing landed) when the fetch fails, or when the local branch
    holds commits the remote does not: a shared land merges onto the fetched tip only and never
    publishes local history it did not just merge and validate."""
    fetched = api.worktree.shared_fetch(cfg, entry)
    if not fetched.ok:
        api.typer.echo(
            f"✗ shared integration: fetching {fetched.ref} failed — nothing landed"
            + (f":\n  {fetched.detail}" if fetched.detail else ""),
            err=True,
        )
        raise api.typer.Exit(1)
    clone = api.worktree.clone_for_branch(entry, base)
    local = api.worktree._ref_sha(clone, base)
    if local == fetched.sha:
        return fetched.sha
    if local and _git(api, clone, "merge-base", "--is-ancestor", local, fetched.sha).returncode:
        ahead = _git(api, clone, "rev-list", "--count", f"{fetched.sha}..{local}")
        count = (ahead.stdout or "").strip() or "some"
        api.typer.echo(
            f"✗ shared integration: local {base} has {count} commit(s) that {fetched.ref} does "
            f"not — a shared land merges onto the fetched tip only and never publishes local "
            f"history. {_ahead_hint(api, clone, base, fetched, local)}, then re-run; nothing "
            "landed",
            err=True,
        )
        raise api.typer.Exit(1)
    if api.worktree.current_branch(clone) == base:
        if issue := api.worktree.merge_workspace_issue(clone, "HEAD", fetched.sha):
            api.typer.echo(
                f"✗ workspace precondition failed — nothing landed: cannot fast-forward {base} "
                f"to {fetched.ref} in {clone}: {issue}. Then re-run",
                err=True,
            )
            raise api.typer.Exit(1)
        # --no-overwrite-ignore: git itself refuses a file that appeared since the check above
        moved = _git(
            api, clone, "merge", "--ff-only", "--no-overwrite-ignore", "--quiet", fetched.sha
        )
    else:
        moved = _git(api, clone, "update-ref", f"refs/heads/{base}", fetched.sha, local)
    if moved.returncode != 0:
        detail = ((moved.stderr or "") + (moved.stdout or "")).strip()
        api.typer.echo(
            f"✗ workspace precondition failed — nothing landed: could not fast-forward {base} "
            f"to {fetched.ref} ({fetched.sha[:12]}) in {clone}"
            + (f":\n  {detail}" if detail else ""),
            err=True,
        )
        raise api.typer.Exit(1)
    return fetched.sha


def _drop(api, entry, base: str, fetched: str, merged: str) -> tuple[bool, str]:
    """Drop the unpushed merge `merged`: `base` back to the fetched tip. Never a pushed tip — the
    merge commit being dropped was refused by the remote or never offered to it. Never anyone
    else's work either (`worktree.undo_issue`): then `base` stays as it is, and `sync_base` refuses
    the next land by name. Returns whether it was dropped, and the words that say so."""
    clone = api.worktree.clone_for_branch(entry, base)
    issue = api.worktree.undo_issue(clone, base, merged, fetched)
    if not issue and api.worktree.reset_hard(clone, fetched) == 0:
        return True, f"reset {base} to {fetched[:12]}"
    return False, f"left the unpushed merge on {base} ({issue or 'git could not reset it'})"


def land(
    api,
    cfg,
    entry,
    main,
    base: str,
    *,
    subject: str,
    verb: str,
    merge: Callable[[str], object],
    validate: Callable[[str], int],
    on_red: Callable[[str, int], None],
    restore_branch: Callable[[], None] | None = None,
    single_attempt: bool = False,
) -> Landed:
    """Run the shared land loop (module docstring) for `subject` and return once the push landed.

    `merge(fetched)` merges onto the fetched tip and raises on a conflict (after its own bounce);
    `validate(fetched)` returns the post-merge validation exit code under ``work.validation``
    (0 when the mode skips it); `on_red(dropped, rc)` reports a red combination, with the words
    for what became of the merge, and must raise. `restore_branch()` runs once a merge without a
    verdict was dropped: the branch it replayed goes back to its approved tip. `single_attempt`
    stops at the first lost race instead of retrying (a validation override is bound to one exact
    candidate). Every refusal drops the unpushed merge (`_drop`) and raises with the bead
    untouched: it stays approved and unlanded."""
    budget = max_retries(api, cfg, entry)
    policy = work_pairing_policy.read(main)
    rerun = f"`{api.config.BINARY_ALIAS} work {verb}`"
    lost = 0
    while True:
        fetched = sync_base(api, cfg, entry, base)
        how = merge(fetched)
        clone = api.worktree.clone_for_branch(entry, base)
        merged = api.worktree.merged_tip(clone, base, fetched)
        if not merged:
            api.typer.echo(
                f"✗ {base} got other commits than the merge of {subject} — nothing pushed; "
                f"re-run {rerun} once {base} holds only what its remote does",
                err=True,
            )
            raise api.typer.Exit(1)
        try:
            vrc = validate(fetched)
        except Exception:
            # No verdict (admission refused the run): drop the unpushed merge, as a red one is, so
            # a re-run starts clean. An interrupt keeps it (the slot is already released), and
            # sync_base then refuses the re-run by name.
            undone, dropped = _drop(api, entry, base, fetched, merged)
            if undone and restore_branch is not None:
                restore_branch()
            api.typer.echo(
                f"✗ the validation of {subject} on {base} gave no verdict — nothing pushed; "
                f"{dropped}; {subject} stays approved and unlanded. Re-run {rerun} once "
                "validation can run",
                err=True,
            )
            raise
        if vrc != 0:
            on_red(_drop(api, entry, base, fetched, merged)[1], vrc)
            raise api.typer.Exit(vrc)
        clean, why = work_backup.secret_scan(policy, clone, f"{fetched}..{merged}")
        if not clean:
            _undone, dropped = _drop(api, entry, base, fetched, merged)
            api.typer.echo(
                f"✗ secret scan refused publishing {subject} onto {base}: {why} — nothing "
                f"pushed; {dropped}; {subject} stays approved and unlanded",
                err=True,
            )
            raise api.typer.Exit(1)
        pushed = api.worktree.shared_push(cfg, entry, merged, fetched)
        if pushed.ok:
            after = f" after {lost} lost race(s)" if lost else ""
            api.typer.echo(
                f"✓ pushed {base} {fetched[:12]}..{merged[:12]} to {pushed.remote} under the "
                f"lease{after}"
            )
            return Landed(fetched, merged, how, lost)
        _undone, dropped = _drop(api, entry, base, fetched, merged)
        if pushed.status == api.worktree.SHARED_UNREACHABLE:
            api.typer.echo(
                f"✗ pushing {base} to {pushed.remote} returned no verdict for {base}: "
                f"{pushed.detail} — push outcome unknown; {dropped} locally "
                f"and {subject} left unclosed. Re-run {rerun} to reconcile: it refetches "
                f"{base}, and a merge that did reach {pushed.remote} is recorded as landed",
                err=True,
            )
            raise api.typer.Exit(1)
        if pushed.status != api.worktree.SHARED_STALE:
            api.typer.echo(
                f"✗ pushing {base} to {pushed.remote} {pushed.status}: {pushed.detail} — "
                f"nothing landed; {dropped}; {subject} stays approved and "
                f"unlanded. Re-run {rerun} once the remote accepts the push",
                err=True,
            )
            raise api.typer.Exit(1)
        lost += 1
        if single_attempt:
            api.typer.echo(
                f"✗ lost the push race for {base} ({pushed.remote} moved past {fetched[:12]}) and "
                f"the validation override was bound to that candidate — nothing landed; "
                f"{subject} stays approved and unlanded. Re-run {rerun} with a fresh override",
                err=True,
            )
            raise api.typer.Exit(1)
        if lost > budget:
            api.typer.echo(
                f"✗ lost the push race for {base} {lost} time(s) "
                f"(work.integration.max_retries={budget}) — nothing landed; {subject} stays "
                f"approved and unlanded; {dropped}. "
                f"Re-run {rerun} to try again",
                err=True,
            )
            raise api.typer.Exit(1)
        api.typer.echo(
            f"⚠ lost the push race for {base} ({pushed.remote} moved past {fetched[:12]}): "
            f"refetching and re-merging {subject} (retry {lost}/{budget})",
            err=True,
        )
