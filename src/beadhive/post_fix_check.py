"""Post-fix developer check — rerun the previous full-red failures on the edited tree (bh-ecmmo.1).

`work check` after an agent's fix starts the whole suite again. This opt-in path
(`BH_CHECK_POST_FIX=1 bh work check`) instead reads the **latest completed full-red check** for
the same bead and branch,
takes exactly the failed/error case names that run reported, and hands them — and only them — to
`work.validate_subset` on the current tree.

**It is a partial developer check and can never be a verdict.** The ledger is sealed
(:func:`validation_ledger.seal_subset_run`) *before* the subset command spawns, exactly as the
converge loop does, so no attestation can be written by this process afterwards; this module
never calls `validation_ledger.record` and never opens a run record, so nothing here can satisfy
submit, merge, finish or attest. A passing subset exits :data:`PARTIAL_PASS_EXIT` (non-zero,
deliberately) so a shell chain such as `check && submit` cannot read it as a whole-suite pass;
the full clean validation stays mandatory for every gate.

**bh never guesses.** Case names come only from bh's own durable evidence: a completed, red,
non-infrastructure run manifest for this bead+branch+phase `check`, joined by run id to its
per-tree triage summary, whose recorded counts must account for exactly the names selected.
Anything missing, malformed, incomplete or mismatched yields a :class:`Fallback` with a reason,
and the caller runs the ordinary full check — visibly.
"""

from __future__ import annotations

import json
import os
import shlex
from dataclasses import dataclass
from pathlib import Path

import typer

from . import (
    converge,
    observaloop_env,
    otel,
    registry,
    test_report,
    triage_store,
    validation_ledger,
    validation_records,
)
from .run import run

#: The explicit opt-in. An env var, not a `--post-fix` flag: a new `work check` option would cut a
#: wire release (the operation catalog pins handler signatures). Set it per invocation:
#: `BH_CHECK_POST_FIX=1 bh work check <id>`. Unset/anything else is the ordinary full check.
ENV_VAR = "BH_CHECK_POST_FIX"

#: Exit code of a subset that passed. Non-zero on purpose: a partial pass is not a green check.
PARTIAL_PASS_EXIT = 3

#: Statuses selected as "previously failing". Skipped cases are not failures.
FAILED_STATUSES = frozenset({"failed", "error"})

RECORD_REL = ".bh/post-fix"


@dataclass(frozen=True)
class Selection:
    """The evidence a post-fix subset is drawn from."""

    run_id: str
    source_tree: str
    source_sha: str
    bead: str
    branch: str
    cases: tuple[str, ...]


@dataclass(frozen=True)
class Fallback:
    """Why no subset can be named; the caller must run the ordinary full check."""

    reason: str


def requested() -> bool:
    return os.environ.get(ENV_VAR) == "1"


def _completed_checks(main: Path, bead: str, branch: str) -> list[dict]:
    root = validation_records._validation_root(main)
    directory = root / "runs" if root else None
    return [
        value
        for value in validation_records._read_run_directory(directory)
        if value.get("phase") == "check"
        and value.get("lifecycle") == "completed"
        and value.get("bead") == bead
        and value.get("branch") == branch
    ]


def select(
    entry, main: Path, *, bead: str, branch: str, current_tree: str, command: str
) -> Selection | Fallback:
    """Case names of the latest completed full check for this bead+branch, if it was red and its
    evidence is complete; otherwise a :class:`Fallback`. Never raises."""
    try:
        return _select(entry, main, bead, branch, current_tree, command)
    except (OSError, ValueError, TypeError, AttributeError):
        return Fallback("prior validation evidence is unreadable")


def _select(entry, main, bead, branch, current_tree, command) -> Selection | Fallback:
    if not bead or not branch:
        return Fallback("bead or branch is unknown")
    runs = _completed_checks(main, bead, branch)
    if not runs:
        return Fallback("no completed full check recorded for this bead and branch")
    latest = max(runs, key=validation_records._run_order_key)
    if latest.get("verdict") != "red" or type(latest.get("exit_code")) is not int:
        return Fallback("the latest full check for this bead and branch was not a red run")
    if (
        latest.get("exit_code") == 0
        or latest.get("reason") in validation_records.INFRASTRUCTURE_REASONS
    ):
        return Fallback("the latest full check did not fail on test results")
    if latest.get("command_hash") != validation_ledger.cmd_hash(command):
        return Fallback("the validation command changed since the failing run")
    run_id, source_tree = latest.get("run_id"), latest.get("tree")
    if not isinstance(run_id, str) or not run_id or not isinstance(source_tree, str):
        return Fallback("the latest full-red run record is malformed")
    if not source_tree or source_tree == current_tree:
        return Fallback("the current tree is unchanged since the failing run — nothing was fixed")
    summaries = [
        r for r in triage_store.runs(entry, latest.get("sha") or "") if r.get("run_id") == run_id
    ]
    if len(summaries) != 1:
        return Fallback("the failing run's case report is unavailable")
    summary = summaries[0]
    if summary.get("cmd_hash") != latest.get("command_hash") or summary.get("rc") != latest.get(
        "exit_code"
    ):
        return Fallback("the failing run's case report does not match its run record")
    counts = summary.get("counts")
    cases = summary.get("cases")
    if not isinstance(counts, dict) or not isinstance(cases, list):
        return Fallback("the failing run reported no machine-readable cases")
    names = sorted(
        {
            c["test.case.name"]
            for c in cases
            if isinstance(c, dict)
            and c.get("test.case.result.status") in FAILED_STATUSES
            and isinstance(c.get("test.case.name"), str)
            and c["test.case.name"]
        }
    )
    expected = counts.get("failures", 0) + counts.get("errors", 0)
    if not names or len(names) != expected:
        return Fallback("the failing run's case report is incomplete")
    return Selection(run_id, source_tree, latest.get("sha") or "", bead, branch, tuple(names))


def _announce(sel: Selection, current_tree: str, current_sha: str) -> None:
    typer.echo("  ⟳ POST-FIX CHECK — a PARTIAL developer check, NOT a validation verdict")
    typer.echo(f"     bead/branch : {sel.bead} / {sel.branch}")
    typer.echo(f"     source run  : {sel.run_id} (tree {sel.source_tree})")
    typer.echo(f"     current tree: {current_tree} (sha {current_sha})")
    typer.echo(f"     selected    : {len(sel.cases)} previously failing case(s)")
    for name in sel.cases:
        typer.echo(f"       - {name}")


def _record(entry, main, sel, tree, sha, cmd, rc, outcome, still) -> None:
    """Best-effort durable note. It is not a run record, a verdict, or a ledger entry."""
    try:
        dest = Path(main) / RECORD_REL / sel.bead
        dest.mkdir(parents=True, exist_ok=True)
        observaloop_env._git_exclude(Path(registry.hive_dir(entry)), ".bh/")
        payload = {
            "partial": True,
            "attestable": False,
            "source_run": sel.run_id,
            "source_tree": sel.source_tree,
            "current_tree": tree,
            "current_sha": sha,
            "bead": sel.bead,
            "branch": sel.branch,
            "selected": list(sel.cases),
            "command": cmd,
            "rc": rc,
            "outcome": outcome,
            "still_failing": still,
        }
        tmp = dest / f"latest.json.tmp{os.getpid()}"
        tmp.write_text(json.dumps(payload) + "\n")
        os.replace(tmp, dest / "latest.json")
    except OSError:
        pass


def run_post_fix(
    entry, cfg, main, target, *, bead: str, branch: str, sha: str, tree: str, command: str
) -> int | None:
    """Run the post-fix subset. Returns its exit code, or `None` when the caller must run the
    ordinary full check (the reason has already been printed)."""
    tmpl = converge.template(cfg, entry)
    reason = None
    sel: Selection | Fallback | None = None
    if not sha or not tree:
        reason = "the worktree is dirty — commit first so the check names a tree"
    elif not tmpl:
        reason = "work.validate_subset is not configured"
    else:
        sel = select(
            entry, Path(main), bead=bead, branch=branch, current_tree=tree, command=command
        )
        if isinstance(sel, Fallback):
            reason = sel.reason
    if reason is not None or not isinstance(sel, Selection):
        typer.echo(f"  ⚠ post-fix check unavailable: {reason} — running the FULL check instead")
        return None
    _announce(sel, tree, sha)
    cmd = converge.subset_cmd(tmpl, sel.cases)
    validation_ledger.seal_subset_run()  # before the spawn: nothing may attest after this
    with test_report.drop_zone() as drop, triage_store.gate_log() as log:
        res = run(
            shlex.split(cmd),
            cwd=str(target),
            check=False,
            env=test_report.export(otel.telemetry_neutral_env(), drop),
            tee=log,
        )
        report = test_report.ingest(drop, res.returncode)
    still = converge.failing(report)
    seen = {
        c.get("test.case.name"): c.get("test.case.result.status")
        for c in (report or {}).get("cases") or []
    }
    unrun = [n for n in sel.cases if n not in seen]
    passed = res.returncode == 0 and not still and not unrun and report is not None
    outcome = "partial-pass" if passed else "partial-fail"
    _record(entry, main, sel, tree, sha, cmd, res.returncode, outcome, still + unrun)
    if passed:
        typer.echo(
            f"  ⚑ PARTIAL PASS — {len(sel.cases)} previously failing case(s) now pass. This is "
            "NOT a whole-suite pass and nothing was recorded green: run the full `bh work check` "
            "(and submit) to earn a verdict."
        )
        return PARTIAL_PASS_EXIT
    if still or unrun:
        typer.echo("  ✗ still failing or unconfirmed: " + ", ".join(still + unrun))
    return res.returncode or 1


__all__ = ["ENV_VAR", "PARTIAL_PASS_EXIT", "Fallback", "Selection", "run_post_fix", "select"]
