"""A landed merge is closed only on proof of the landed code (bh-fb9e9r).

``bh work merge`` and ``finish`` make the merge commit first and validate the merged tip after it.
Between the two the run can be refused (the disk floor), interrupted, or killed, and a merge whose
validation never gave a verdict looks exactly like one that was validated and died before its
close (bh-lvqs). This module keeps the two apart, on the validation ledger's evidence and never on
a guess:

* :func:`preflight` asks host admission BEFORE the merge commit exists. A run that would be
  refused, and is certainly needed, refuses the land with nothing changed.
* :func:`no_verdict` is the land whose validation raised after the merge: a base that may be
  rewritten goes back to its pre-merge tip and the work stays approved; a shared base, or one that
  by then holds work the land did not make, keeps the merge and the bead is marked landed but not
  validated.
* :func:`locate` finds where landed work sits on its base, and whether the merge that put it there
  is provably the subject's own. Only such a merge may ever be undone by a rerun.
* :func:`settle` is the rerun over landed work. A green verdict for the landed tree, or for a
  later tree of the base that contains it, lets the caller close the bead with no second run and
  no metric. Without one the owed validation runs now; red or refused, the bead is not closed.

A batch merge needs none of this: ``work_group.merge_group`` validates its pinned head before the
merge and requires the base to be that head's ancestor, so the merge tree is the validated tree.

Every effect goes through the ``api`` it is handed (the ``beadhive.work`` facade), as in the
sibling ``finish_exact``; nothing here imports a package-root module. The caller holds the merge
slot.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from ..contracts.trust_seam import FinishCandidate

__all__ = [
    "Gate",
    "Landed",
    "bead_gate",
    "landed_by_union",
    "landed_red",
    "landed_unvalidated",
    "locate",
    "molecule_gates",
    "no_verdict",
    "postland_gate",
    "preflight",
    "settle",
    "union_gate",
]


@dataclass(frozen=True)
class Gate:
    """One landing validation, as the land runs it: enough to ask what is already proven."""

    phase: str
    command: str
    base_rev: str
    #: The attest-key evaluator decides; otherwise the phase's one command does.
    keyed: bool
    main_gate: bool = False
    bead: str = ""
    candidate: FinishCandidate | None = None


@dataclass(frozen=True)
class Landed:
    """Where landed work sits on its base (:func:`locate`)."""

    #: The commit of the base's own line that brought the work in, and the base before it.
    merge: str
    parent: str
    #: The commits of the base's own line that hold both that merge and the branch, newest first.
    held: tuple[str, ...]
    #: ``merge`` is provably the subject's own merge of this branch, so undoing it drops no other
    #: work.
    own: bool
    #: The subject's own merge commits that ``merge`` brought in (``merge`` itself, usually).
    bubbles: tuple[str, ...] = ()


def bead_gate(api, cfg, entry, *, pre: str, on_main: bool, bead: str) -> Gate:
    """The post-merge validation of a bead merge onto a base that was at ``pre``."""
    return Gate(
        phase="merge",
        command=api.config.validate_cmd(cfg, entry, "merge", main_gate=on_main),
        base_rev=pre,
        keyed=api.selective_validation.configured(cfg, entry),
        main_gate=on_main,
        bead=bead,
    )


def union_gate(api, cfg, entry, *, pre: str) -> Gate:
    """The mandatory re-validation of a union-resolved bead merge onto ``pre``."""
    return Gate(
        phase="union",
        command=api.config.validate_cmd(cfg, entry, "union"),
        base_rev=pre,
        keyed=api.selective_validation.configured(cfg, entry)
        and api.config.gate_model(cfg, entry) == "keys",
    )


def landed_by_union(api, main, landed: Landed) -> bool:
    """Whether the work landed through a conflict the union tier resolved: its own merge does not
    merge cleanly by itself. That tier always owes its validation, on top of the one
    ``work.validation`` owes, because no one reviewed the resolved text. A merge that cannot be
    redone counts as resolved: the answer may only ever ask for more proof."""
    return any(
        _git(api, main, "merge-tree", "--write-tree", f"{own}^1", f"{own}^2").returncode != 0
        for own in landed.bubbles
    )


def postland_gate(api, cfg, entry, *, mol_branch: str) -> Gate:
    """The post-land validation of a molecule."""
    return Gate(
        phase="postland",
        command=api.config.validate_cmd(cfg, entry, "postland"),
        base_rev=mol_branch,
        keyed=api.selective_validation.configured(cfg, entry)
        and api.config.gate_model(cfg, entry) == "keys",
    )


def molecule_gates(
    api, cfg, entry, main, *, epic, mol_branch, base, mode, landed: Landed
) -> list[Gate]:
    """The gates any one of which proves a molecule that landed as ``landed``.

    The post-land one always does. The pre-land ``molecule`` one does where the land itself needs
    no more: under ``relaxed`` onto an unmoved base (the merge tree is the container's), and for
    an exact-tree finish, which validated the very commit it landed; its accepted remote keys
    count for that candidate only. A land onto a moved base owes the post-land run, so a pre-land
    green never stands in for a post-land red."""
    landing, parent = landed.merge, landed.parent
    gates = [postland_gate(api, cfg, entry, mol_branch=mol_branch)]
    if mode == "conservative":
        return gates
    exact = _landed_exact(api, main, base, epic, landing)
    if not exact and api.worktree.base_of(entry, mol_branch, parent) != parent:
        return gates
    container = api.worktree._ref_sha(main, f"{landing}^2")
    pre_land = Gate(
        phase="molecule",
        command=api.config.validate_cmd(cfg, entry, "molecule"),
        base_rev=parent,
        keyed=api.selective_validation.configured(cfg, entry),
        bead=epic,
        candidate=FinishCandidate(epic, landing, parent, container) if exact else None,
    )
    return [pre_land, *gates]


def _landed_exact(api, main, base: str, epic: str, landing: str) -> bool:
    """Whether the exact-tree finish put ``landing`` on ``base``: that compare-and-swap leaves its
    own reflog line. No line, no claim: the post-land proof is then asked for."""
    log = _git(api, main, "log", "-g", "--format=%H %gs", f"refs/heads/{base}", "--")
    return log.returncode == 0 and f"{landing} finish-exact: molecule {epic}" in (
        log.stdout or ""
    ).split("\n")


def _unproven(api, cfg, entry, gate: Gate, head: str, base: str) -> str | None:
    """The first command ``gate`` still has to run for ``head``; None when it is proven green."""
    if not gate.keyed:
        hit = api.validation_ledger.green_verdict(entry, head, gate.command, cfg=cfg)
        return None if hit is not None else gate.command
    return api.selective_validation.unproven_command(
        entry,
        cfg,
        head_rev=head,
        legacy_cmd=gate.command,
        base_rev=gate.base_rev,
        phase=gate.phase,
        main_gate=gate.main_gate,
        repo_path=str(api.worktree.clone_for_branch(entry, base)),
        target_ref=base,
        **({"bead": gate.bead} if gate.bead else {}),
        **({"candidate": gate.candidate} if gate.candidate is not None else {}),
    )


def _git(api, cwd, *args):
    return api.worktree._run_git(["git", "-C", str(cwd), *args], check=False, capture=True)


# ---- before the merge ----------------------------------------------------------------------------


def _merge_result(api, main, pre: str, branch: str) -> str:
    """A commit object holding the clean merge of ``branch`` onto ``pre``; no ref or checkout is
    touched. ``""`` on a conflict (the land's own rebase and union recovery decides that)."""
    merged = _git(api, main, "merge-tree", "--write-tree", pre, branch)
    if merged.returncode != 0:
        return ""
    tree = (merged.stdout or "").split("\n", 1)[0].strip()
    who = ("-c", "user.name=bh", "-c", "user.email=bh@localhost")
    made = _git(
        api, main, *who, "commit-tree", tree, "-p", pre, "-p", branch, "-m", "bh: merge preview"
    )
    return (made.stdout or "").strip() if made.returncode == 0 else ""


def preflight(api, cfg, entry, main, *, gate: Gate, branch, base, pre, subject, verb) -> None:
    """Refuse the land before its merge commit when host admission would refuse its validation.

    Only a run that is certainly needed counts: a merge tree that is already proven, or whose next
    key may run remotely or under the local broker, goes ahead, and :func:`no_verdict` covers a
    refusal that still comes. On an admitting host this costs one free-space probe."""
    refusal = api.validation_admission_port.admission().refusal(cfg, entry)
    if refusal is None or api.config.validation_bypass_enabled(cfg, entry):
        return
    api.typer.echo(
        f"· validation cannot start on this host now; checking whether landing {subject} needs a "
        "local run"
    )
    head = _merge_result(api, main, pre, branch)
    if not head:
        return
    command = _unproven(api, cfg, entry, gate, head, base)
    if command is None:
        return
    if gate.keyed and not api.selective_validation.takes_host_slot(entry, cfg, command):
        return
    api.typer.echo(refusal.message, err=True)
    api.typer.echo(
        f"✗ nothing landed: {base} is still at {pre[:7]} and {subject} stays approved. Re-run "
        f"`{api.config.BINARY_ALIAS} work {verb}` once validation can start",
        err=True,
    )
    raise api.typer.Exit(refusal.exit_code)


# ---- after the merge, no verdict -----------------------------------------------------------------


def _why(exc: BaseException) -> str:
    code = getattr(exc, "exit_code", None)
    if code is not None:
        return f"it was refused, exit {code}"
    if isinstance(exc, Exception):
        return f"{type(exc).__name__}: {exc}"[:200]
    return f"it was interrupted by {type(exc).__name__}"


def no_verdict(
    api,
    entry,
    main,
    *,
    base,
    pre,
    merged,
    subject,
    verb,
    slot_attrs,
    exc: BaseException,
    restore_branch: Callable[[], None] | None = None,
) -> None:
    """Settle a land whose validation raised instead of giving a verdict; the caller re-raises.

    ``merged`` is the land's own merge commit, read before the validation started: ``base`` goes
    back to ``pre`` only while that undoes this merge and nothing else (``undo_issue``).
    ``restore_branch()`` runs after a rollback only: the branch the merge replayed goes back to
    the tip that was approved.

    An interrupt never rewrites the base: the merge slot's signal handler has already released the
    slot, so another merge may be landing. It takes the shared base's outcome instead."""
    rerun = f"`{api.config.BINARY_ALIAS} work {verb}`"
    kept = ""
    rolled = False
    if isinstance(exc, Exception) and api.worktree.safe_to_rewrite(main, base):
        clone = api.worktree.clone_for_branch(entry, base)
        kept = api.worktree.undo_issue(clone, base, merged, pre)
        rolled = not kept and api.worktree.reset_hard(clone, pre) == 0
    if rolled:
        if restore_branch is not None:
            restore_branch()
        api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": "rolled_back"})
        api.typer.echo(
            f"✗ the validation of {subject} on {base} gave no verdict ({_why(exc)}) — rolled "
            f"{base} back to {pre[:7]}; {subject} stays approved and unlanded. Re-run {rerun} "
            "once validation can run",
            err=True,
        )
        return
    landed_unvalidated(
        api, main, base=base, merged=merged, subject=subject, verb=verb, exc=exc, kept=kept
    )


def landed_unvalidated(
    api, main, *, base, merged, subject, verb, exc: BaseException, kept: str = ""
) -> None:
    """Say, and record on the bead, that a merge stands on ``base`` without a verdict. ``kept``
    is why a base that may be rewritten was not rolled back."""
    why = f" It was not undone, because {kept}." if kept else ""
    note = (
        f"landed but NOT validated: {f'merge {merged}' if merged else 'its merge'} is on {base}, "
        f"and its validation gave no verdict ({_why(exc)}).{why} {subject} is not closed; re-run "
        f"`{api.config.BINARY_ALIAS} work {verb}`, which runs the owed validation before it "
        "closes anything."
    )
    api.typer.echo(f"✗✗ {note}", err=True)
    _record(api, main, subject, note)


def landed_red(api, main, *, base, merged, subject, verb, rc, kept: str = "") -> None:
    """Say, and record on the bead, that a merge stands on ``base`` with a red validation and
    ``subject`` open. ``kept`` is why a base that may be rewritten was not rolled back."""
    why = f" It was not undone, because {kept}." if kept else ""
    note = (
        f"landed on {base}{f' at {merged[:7]}' if merged else ''}, but the owed validation of "
        f"{base} is RED (exit {rc}). The merge stands and {subject} is not closed.{why} Fix "
        f"forward; re-run `{api.config.BINARY_ALIAS} work {verb}` once {base} is green."
    )
    api.typer.echo(f"✗✗ {note}", err=True)
    _record(api, main, subject, note)


def _record(api, main, subject, note: str) -> None:
    """Keep ``note`` on the bead. Best effort: it must never replace the failure it describes."""
    try:
        written = api.bd_cli.routes(main).issue_note(subject, note).returncode == 0
    except Exception:  # noqa: BLE001 -- reported below
        written = False
    if not written:
        api.typer.echo(f"⚠ could not record that on {subject}", err=True)


# ---- the rerun over landed work ------------------------------------------------------------------


def _holding(api, main, rev: str, base: str) -> list[str]:
    """The commits on ``base``'s own (first-parent) line that contain ``rev``, newest first;
    ``rev`` itself is one when it sits on that line. Empty when git cannot say."""
    line = _git(api, main, "rev-list", "--first-parent", f"{rev}..{base}")
    above = _git(api, main, "rev-list", "--ancestry-path", f"{rev}..{base}")
    if not rev or line.returncode != 0 or above.returncode != 0:
        return []
    newer = (line.stdout or "").split()
    holding = set((above.stdout or "").split())
    under = api.worktree._ref_sha(main, f"{newer[-1]}^1" if newer else base)
    return [sha for sha in newer if sha in holding] + ([rev] if under == rev else [])


def locate(api, main, *, branch: str, base: str, own: Sequence[str] | None = None) -> Landed:
    """Where ``branch`` landed on ``base``, or raise with nothing closed.

    ``own`` names the merge commits on ``base`` that are the subject's own (a bead's bubbles). The
    newest one is the landing, wherever the branch points now: a branch that was moved along the
    base's line points at a commit someone else made, and that commit is neither this subject's to
    undo nor the start of what it owes. ``None`` (a molecule, whose container lands once) takes
    the merge that brought the branch in."""
    tip = api.worktree._ref_sha(main, branch)
    above_tip = _holding(api, main, tip, base)
    if own is None:
        # A tip on the base's own line was not merged into it, so no merge can be named.
        ways = {} if tip in above_tip else {tip: above_tip}
    else:
        ways = {sha: _holding(api, main, sha, base) for sha in own}
    ways = {rev: held for rev, held in ways.items() if held}
    if not above_tip or not ways:
        api.typer.echo(f"✗ cannot read where {branch} landed on {base}; nothing closed", err=True)
        raise api.typer.Exit(1)
    # Commits that hold a revision are a run from the base's tip down: the shortest is the newest.
    newest = min(ways.values(), key=len)
    merge = newest[-1]
    second = api.worktree._ref_sha(main, f"{merge}^2")
    return Landed(
        merge=merge,
        parent=api.worktree._ref_sha(main, f"{merge}^1"),
        held=tuple(min(newest, above_tip, key=len)),
        own=bool(second) and (own is None or merge in own) and tip in (merge, second),
        bubbles=() if own is None else tuple(sha for sha, held in ways.items() if held == newest),
    )


def _proof(api, cfg, entry, gates: Sequence[Sequence[Gate]], held: Sequence[str], base: str) -> str:
    """The commit whose green verdicts cover the landing: the oldest that holds it, else the newest
    later one. Every group of ``gates`` must be proven there, each by any one of its gates."""

    def proven(rev: str, gate: Gate) -> bool:
        if rev != held[-1]:
            gate = replace(gate, candidate=None)
            if gate.keyed and not api.selective_validation.keys_on_record(
                entry, cfg, rev, gate.phase, main_gate=gate.main_gate
            ):
                return False
        return _unproven(api, cfg, entry, gate, rev, base) is None

    for rev in (held[-1], *held[:-1]):
        if all(any(proven(rev, gate) for gate in group) for group in gates):
            return rev
    return ""


def _roll_back(api, entry, main, base: str, landed: Landed) -> bool:
    """Undo a red landing on a rerun, only where the first run would have: the subject's own merge,
    on a rewritable base, with nothing landed since and no uncommitted change in the clone."""
    clone = api.worktree.clone_for_branch(entry, base)
    return bool(
        landed.own
        and landed.parent
        and api.worktree.safe_to_rewrite(main, base)
        and not api.worktree.undo_issue(clone, base, landed.merge, landed.parent)
        and api.worktree.reset_hard(clone, landed.parent) == 0
    )


def settle(
    api,
    cfg,
    entry,
    main,
    *,
    landed: Landed,
    base,
    subject,
    verb,
    slot_attrs,
    gates: Sequence[Sequence[Gate]],
    revalidate: Callable[[str], int],
    rolled_back: Callable[[], str],
) -> str:
    """Establish that landed work is validated, or raise with ``subject`` left open.

    ``gates`` names what proves the landing: every group, each by any one of its gates.
    ``revalidate(parent)`` is the land's own post-merge validation of the ``base`` tip, which
    counts itself; ``rolled_back()`` records the bounce after a red rollback and says so. Returns
    the reason the close is due."""
    landing, parent = landed.merge, landed.parent
    proof = _proof(api, cfg, entry, gates, landed.held, base)
    if proof:
        later = "" if proof == landing else f", which contains the landing {landing[:7]}"
        return f"a green verdict covers {proof[:7]}{later}"
    rerun = f"`{api.config.BINARY_ALIAS} work {verb}`"
    api.typer.echo(
        f"· {subject} landed on {base} at {landing[:7]}, but no green verdict covers it — running "
        f"the owed validation of {base} now"
    )
    try:
        rc = revalidate(parent)
    except BaseException as exc:
        api.typer.echo(
            f"✗ {subject} is landed but NOT validated: the owed validation of {base} gave no "
            f"verdict ({_why(exc)}). {subject} is not closed; re-run {rerun} once it can run",
            err=True,
        )
        raise
    if rc == 0:
        if getattr(rc, "bypassed", False):
            return "the owed validation was bypassed, as audited"
        return f"ran the owed validation of {base}: green"
    if _roll_back(api, entry, main, base, landed):
        api.otel.count_merge_outcome({**slot_attrs, "bh.merge.how": "rolled_back"})
        api.typer.echo(
            f"✗ the owed validation of {base} is RED (exit {rc}) with {subject} landed — rolled "
            f"{base} back to {parent[:7]}; {rolled_back()}",
            err=True,
        )
        raise api.typer.Exit(rc)
    landed_red(api, main, base=base, merged=landing, subject=subject, verb=verb, rc=rc)
    raise api.typer.Exit(rc)
