"""The merged tree's remote runs, started at submit (trust ADR Amendment PE.4, step 2b).

After ``bh work submit`` passes, the tree the bead's merge is expected to write (the bead tip
merged onto the integration branch as it stands) is built in a scratch checkout, and the keys that
tree has no proof of are sent to their remote entry **without waiting**.  At the merge a run still
going for the tree the merge will write is waited for **before** the merge slot is taken.

* **The prediction is never proof.**  A returned run is verified by the trust seam and kept as an
  accepted record under its own tree (``beadhive.bootstrap.validation_routing``'s reclaim
  ingest); the merge's gate reads it only when the tree it wrote is that tree.  A tree that
  differs cancels the run.
* **The route ledger** holds each request as ``released``, ``abandoned`` (no orphan pass cancels
  it) and ``predicted`` (its ingest attests it).
* ``refs/bh/predict/<bead>`` keeps the predicted merge commit reachable while a request of the
  bead is in the ledger.
* **Off by default** (``work.validation_trust.<entry>.predispatch``).  Nothing here is reached
  without it.  Sending and cancelling are best effort: they never fail a lifecycle verb.

Every effect goes through the ``api`` it is handed (the ``beadhive.work`` facade); nothing here
imports a package-root module.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .validation_router import Pacing

__all__ = [
    "PREDICT_REF_PREFIX",
    "SEND_BUDGET",
    "Waited",
    "cancel",
    "configured",
    "send",
    "wait",
]

#: Where a predicted merge commit is kept while its request is in the ledger.
PREDICT_REF_PREFIX = "refs/bh/predict/"
#: The pause between two looks at a run still going: first, growth, cap (seconds).
FIRST_DELAY, FACTOR, MAX_DELAY = 10.0, 1.5, 60.0
#: The most ``bh work submit`` spends on the network for a send, all ``git`` and ``gh`` calls
#: together.  Not bounded by it: the scratch checkout (and its checkout hook) and the local
#: reading of the keys.
SEND_BUDGET = 30.0
#: Failed reads in a row after which the wait gives a run up: the gate's own count.
MAX_READ_ERRORS = Pacing().max_poll_errors
#: The clock and the pause of :func:`wait` (tests replace both).
CLOCK: Callable[[], float] = time.monotonic
SLEEP: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class Waited:
    """What :func:`wait` spent of the merge's ``merge_wait_seconds``, whether all of it, and
    whether it paused at all (the caller then checks its approval again)."""

    seconds: float = 0.0
    exhausted: bool = False
    slept: bool = False


def _rules(cfg) -> dict[str, Mapping]:
    """The global trust entries that send ahead: ``predispatch`` on, ``mode: accept``, with
    ``finish`` in ``accept_at``."""
    work = cfg.get("work") if isinstance(cfg, Mapping) else None
    section = work.get("validation_trust") if isinstance(work, Mapping) else None
    if not isinstance(section, Mapping):
        return {}
    return {
        name: rule
        for name, rule in section.items()
        if isinstance(rule, Mapping)
        and rule.get("predispatch") is True
        and rule.get("mode") == "accept"
        and isinstance(rule.get("accept_at"), list)
        and "finish" in rule["accept_at"]
    }


def configured(cfg) -> bool:
    """A config read only: with ``predispatch`` set nowhere, nothing else is read."""
    return bool(_rules(cfg))


def _git(api, main, *args):
    return api.worktree._run_git(["git", "-C", str(main), *args], check=False, capture=True)


def _note(api, line: str) -> None:
    api.typer.echo(f"· predispatch: {line}", err=True)


def _ref(bead: str) -> str:
    return f"{PREDICT_REF_PREFIX}{bead}"


def _running(api, cfg, entry, bead: str) -> list:
    """The bead's requests sent ahead whose runs were not stopped."""
    found = api.selective_validation.predicted_runs(entry, cfg, bead)
    return [run for run in found if run.cancel != "cancelled"]


def _sweep(api, cfg, entry, main) -> None:
    """Drop every predict ref whose bead has no run left going."""
    listed = _git(
        api, main, "for-each-ref", "--format=%(refname) %(objectname)", PREDICT_REF_PREFIX
    )
    if listed.returncode != 0:
        return
    for line in (listed.stdout or "").splitlines():
        ref, _, sha = line.partition(" ")
        bead = ref.removeprefix(PREDICT_REF_PREFIX)
        if bead and sha and not _running(api, cfg, entry, bead):
            _git(api, main, "update-ref", "-d", ref, sha)


def cancel(api, cfg, entry, main, bead: str, *, keep_tree: str = "", why: str) -> None:
    """Cancel the bead's runs started ahead, but those of ``keep_tree``, and delete their refs.
    Nothing is fetched: what a stopped run already ran, a red above all, is ingested by the
    ledger's next orphan pass, which also cancels one that cannot be cancelled now."""
    if not configured(cfg):
        return
    try:
        stopped = api.selective_validation.cancel_predicted(entry, cfg, bead, keep_tree=keep_tree)
        if stopped:
            _note(api, f"{stopped} run(s) of {bead} stopped: {why}")
        _sweep(api, cfg, entry, main)
    except Exception as exc:  # noqa: BLE001 -- housekeeping never fails the verb
        _note(api, f"the runs of {bead} could not be stopped ({type(exc).__name__})")


def cancel_members(api, cfg, hive, beads, *, why: str) -> None:
    """:func:`cancel` for each of ``beads``, for a merge that names them only."""
    if not configured(cfg):
        return
    for bead in beads:
        try:
            entry, main, _target, _branch = api.worktree.locate(cfg, hive, bead)
        except Exception as exc:  # noqa: BLE001 -- the merge says what is wrong with it
            _note(api, f"the runs of {bead} were not looked for ({type(exc).__name__})")
            continue
        cancel(api, cfg, entry, main, bead, why=why)


def send(
    api,
    cfg,
    entry,
    main,
    *,
    bead: str,
    branch: str,
    base: str,
    eligible: Callable[[], bool],
) -> None:
    """After submit passed: build the predicted merge of ``branch`` onto ``base`` and send the
    keys its tree lacks, without waiting.  ``eligible()`` says whether this bead's merge would
    carry the one-bead mark.  Runs of an earlier tip are stopped first.  Never raises."""
    if not configured(cfg):
        return
    try:
        started = CLOCK()
        with api.selective_validation.send_budget(SEND_BUDGET, CLOCK):
            _send(api, cfg, entry, main, bead=bead, branch=branch, base=base, eligible=eligible)
        if CLOCK() - started >= SEND_BUDGET:
            _note(api, f"stopped after {SEND_BUDGET:.0f}s; the merge runs what was not sent")
    except KeyboardInterrupt:  # the submit is already accepted: no traceback over it
        _note(api, "interrupted; the submit stands")
    except Exception as exc:  # noqa: BLE001 -- submit never fails because of a send
        _note(api, f"nothing sent ({type(exc).__name__}: {exc})"[:300])


def _send(api, cfg, entry, main, *, bead, branch, base, eligible) -> None:
    if not eligible():
        cancel(api, cfg, entry, main, bead, why="its merge takes no remote result")
        return
    parent = api.worktree._ref_sha(main, f"refs/heads/{base}")
    if not parent:
        _note(api, f"nothing sent ({base} cannot be read)")
        return
    profile = api.config.work_identity(cfg, entry)
    agent = profile["mode"] == "agent"
    built = api.worktree.scratch_merge_no_ff(
        entry,
        branch,
        parent,
        message=f"chore(merge): bead {bead}",
        name=profile["name"] or "" if agent else "",
        email=profile["email"] or "" if agent else "",
        signing_key="",
        sign=False,
        quiet=True,
    )
    if built.returncode != 0:
        cancel(api, cfg, entry, main, bead, why="the new tip conflicts with " + base)
        _note(api, f"nothing sent ({branch} conflicts with {base})")
        return
    cancel(api, cfg, entry, main, bead, keep_tree=built.tree, why="the predicted tree changed")
    in_flight = frozenset(
        key
        for run in api.selective_validation.predicted_runs(entry, cfg, bead)
        if run.ref.tree == built.tree
        if run.cancel == "abandoned"  # still running for us; a stopped one is sent again
        for key in run.keys
    )
    ref = _ref(bead)
    if _git(api, main, "update-ref", ref, built.commit).returncode != 0:
        _note(api, f"nothing sent (the predicted commit cannot be kept at {ref})")
        return
    sent: list[str] = []
    try:
        sent = api.selective_validation.send_ahead(
            entry,
            cfg,
            base_rev=parent,
            head_rev=built.commit,  # not the ref: another verb's sweep may take it
            legacy_cmd=api.config.validate_cmd(cfg, entry, "merge", main_gate=True),
            repo_path=str(main),
            target_ref=base,
            bead=bead,
            entries=frozenset(_rules(cfg)),
            in_flight=in_flight,
        )
    finally:
        if not sent and not in_flight:
            _git(api, main, "update-ref", "-d", ref, built.commit)
        else:  # a sweep during the send saw no request yet
            _git(api, main, "update-ref", ref, built.commit)
    if sent:
        _note(
            api,
            f"sent {', '.join(sent)} for the predicted merge tree {built.tree[:12]}; not waiting",
        )


def wait(api, cfg, entry, main, *, bead: str, branch: str, base: str) -> Waited:
    """Before the merge slot: collect the bead's runs started ahead, waiting for one of the tree
    this merge will write, at most ``merge_wait_seconds``.  A run of another tree, and one past
    the bound, is stopped.  An interrupt leaves a run going: it is the submit's, and the next
    ``bh work merge`` finds it.  Any other failure waits no longer."""
    if not configured(cfg):
        return Waited()
    started = CLOCK()
    exhausted = slept = False
    try:
        if not api.selective_validation.predicted_runs(entry, cfg, bead):
            return Waited()
        bound = min(int(rule.get("merge_wait_seconds") or 900) for rule in _rules(cfg).values())
        delay, said = FIRST_DELAY, False
        failed: dict[str, int] = {}
        while True:
            merged = _git(api, main, "merge-tree", "--write-tree", f"refs/heads/{base}", branch)
            tree = (merged.stdout or "").split("\n", 1)[0] if merged.returncode == 0 else ""
            # Collect before stopping anything: what already finished is read now.
            errors: dict[str, str] = {}
            found = api.selective_validation.predicted_runs(
                entry, cfg, bead, collect=True, errors=errors
            )
            cancel(api, cfg, entry, main, bead, keep_tree=tree, why="not the tree of this merge")
            runs = [r for r in found if r.ref.tree == tree and r.cancel == "abandoned"]
            if not runs:
                break
            failed = {r.job: failed.get(r.job, 0) + 1 for r in runs if r.job in errors}
            if any(errors[job] == "fetch" or n >= MAX_READ_ERRORS for job, n in failed.items()):
                # As the gate does: a run that cannot be read is not waited for.
                cancel(api, cfg, entry, main, bead, why="its run cannot be read")
                break
            spent = CLOCK() - started
            if spent >= bound:
                exhausted = True
                cancel(api, cfg, entry, main, bead, why="the merge stopped waiting")
                break
            if not said:
                said = True
                _note(
                    api,
                    f"waiting up to {bound}s for the run of tree {tree[:12]}, before the "
                    "merge slot is taken",
                )
            slept = True
            SLEEP(min(delay, bound - spent))
            delay = min(delay * FACTOR, MAX_DELAY)
        _sweep(api, cfg, entry, main)
    except Exception as exc:  # noqa: BLE001 -- the merge's own gate still decides
        _note(api, f"not waiting ({type(exc).__name__}: {exc})"[:300])
    return Waited(max(CLOCK() - started, 0.0), exhausted, slept)
