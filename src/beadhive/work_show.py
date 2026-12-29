"""Render helpers + the PR-style review packet for `ws work show` / `ws work review`.

Pure presentation over the rows `worktree.commit_rows` produces (plus the diff stream and the
review-state/molecule-intent text). Split out of `work.py` so the lifecycle verbs (which own the
bd seam) sit in a different file from the rendering. The bd lookups the review packet needs are
reached through the `work` module at call time (`bd.show` / `work._print_brief` etc.), so this
module never imports
`work` at load time — `work.py` re-exports these names and the cycle stays one-directional.
"""

from __future__ import annotations

import functools
import json
import tempfile
from dataclasses import replace
from pathlib import Path

import typer

from . import (
    bd,
    registry,
    selective_validation,
    validation_ledger,
    validation_records,
    work_group,
    work_logic,
    worktree,
)
from .config_consumer_ports import work_settings as config
from .modules.work.application import advisory_lane
from .work_logic import flag_rows
from .work_next import INFRA_TYPES

# ---- core payload (command + resource share the same producer) ---------------


def show_payload(cfg, entry, bead: str, branch: str, main) -> dict:
    """Core payload for ``ws work show --json`` and ``beadhive://work/show/{id}``.

    Returns ``{base, max_commits, commits, gates}`` — plus ``history_policy`` for an epic
    container branch.  The base is a 7-char abbreviated commit SHA, ``max_commits`` remains the
    configured leaf limit, commits are flagged rows for ``base..branch``, and gates include every
    gate touching the bead (``work_logic.gate_rows``: id, kind, open/resolved status, reason
    snippet — open first).  An epic policy reports its topology-derived effective limit and exact
    attribution errors without changing the configured limit.  Computed from read-only producers;
    returns an empty commits list and base string when the branch or integration base cannot be
    resolved.
    """
    integration = worktree.measuring_base(cfg, entry, bead)
    base = worktree.base_of(entry, branch, integration)
    rows = flag_rows(worktree.commit_rows(entry, base, branch)) if base else []
    payload = {
        "base": base[:7] if base else "",
        "max_commits": config.max_commits(cfg, entry),
        "commits": rows,
        "gates": work_logic.gate_rows(bead, main),
    }
    if base and branch.startswith(f"{worktree._BEAD_PREFIX}epic/"):
        payload["history_policy"] = work_logic.epic_history_policy(
            entry,
            main,
            bead,
            branch,
            base,
            config.max_commits(cfg, entry),
            config.integration_branch(cfg, entry),
        )
    return payload


# Typer option specs for the read-only render verbs (mirrors the lifecycle verbs' specs in
# work.py; kept local so the verbs live wholly in this module without an import cycle).
_HIVE = typer.Option("", "--hive", help="target hive (default: cwd's hive)")
_BEAD = typer.Argument(..., metavar="<id>", help="bead id")
_VIEW = typer.Option(["log"], "--view", help="log|sig|diff|stat (repeatable)")
_JSONOUT = typer.Option(False, "--json", help="machine rows + flags (refine input)")

_SIG_GLYPH = {"G": "✔", "U": "~", "B": "✗", "N": "·"}  # mirror tests/harness/render.py


def _row_notes(flags: dict) -> str:
    notes = []
    if flags["marker"]:
        notes.append("marker")
    if flags["fixup"]:
        notes.append(f"fixup→{flags['fixup']}")
    if flags["run"]:
        notes.append("run")
    return ("   " + " ".join(notes)) if notes else ""


def _render_log(rows, base, max_commits):
    flagged = sum(1 for r in rows if any(r["flags"].values()))
    typer.echo(f"{len(rows)} commits (base {base[:7]}), {flagged} flagged, max {max_commits}")
    for r in rows:
        typer.echo(
            f"{r['short']}  {r['date'][:10]}  {r['author']}  "
            f"{r['subject']}  ({len(r['files'])}f){_row_notes(r['flags'])}"
        )


def _render_sig(rows):
    for r in rows:
        glyph = _SIG_GLYPH.get(r["sig"], "?")
        signed = r["sig"] in ("G", "U") and r["signer"]
        who = f"{glyph}{r['signer']}" if signed else f"{glyph}unsigned"
        typer.echo(f"{r['short']}  {r['author']} <{r['email']}>  {who}  {r['subject']}")


def _render_stat(rows):
    from collections import Counter

    c = Counter(f for r in rows for f in r["files"])
    for fname, n in c.most_common():
        typer.echo(f"{n:>3}  {fname}")
    typer.echo(f"— {sum(c.values())} file-touches across {len(rows)} commits")


_GATE_GLYPH = {"open": "○", "resolved": "✓"}


def _render_gates(bead, main):
    """Compact gates section (bh-i371): EVERY gate touching the bead — kind (kickoff / review /
    security / ad-hoc), status, reason snippet, gate id — open ones first, resolved marked ✓ so
    the gate history stays visible. Silent when no gates touch the bead."""
    rows = work_logic.gate_rows(bead, main)
    if not rows:
        return
    n_open = sum(1 for r in rows if r["status"] == "open")
    typer.echo(f"gates: {len(rows)} ({n_open} open)")
    for r in rows:
        glyph = _GATE_GLYPH.get(r["status"], "?")
        typer.echo(f"  {glyph} {r['kind']} gate {r['id']}: {r['reason']}")


def advisory_warnings(entry, rev: str) -> list[str]:
    """Warning lines for non-green advisory remote runs of ``rev``'s exact tree.

    Advisory records never satisfy or refuse a gate (bh-euyxw3), so this only ever informs: any
    failure to read them is an empty list, never an error.  Only the exact tree counts, so a red
    run of an earlier revision never warns about the current one.  The per-key listings of
    ``bh work show`` and finish are :func:`advisory_show_lines` / :func:`advisory_finish_lines`.
    """
    try:
        tree = validation_ledger.tree_of(entry, rev) if rev else ""
        if not tree:
            return []
        records = validation_records.advisory_records(registry.hive_dir(entry), tree=tree)
        return validation_records.advisory_warning_lines(records, _refused_runs(entry, tree))
    except Exception:  # noqa: BLE001 — advisory evidence is informational, never a failure
        return []


def _refused_runs(entry, tree: str) -> set[str]:
    """The runs whose red a gate refused under ``on_remote_red: fail`` at ``tree`` (trust ADR
    Amendment RR.2), from the trust reports it recorded; empty when there are none."""
    from .modules.work.application import shadow_report

    root = validation_records._validation_root(registry.hive_dir(entry))
    return shadow_report.read_refused_runs(root, tree) if root is not None else set()


# ---- the advisory remote lane at submit, show and finish (bh-8uqmq8) ----------------------
#
# The composition of ``modules.work.application.advisory_lane``: the effective
# ``work.validation_remote`` section, the hive's git-private run records and advisory store, and
# the backend (built only when the lane is on).  Every function here is advisory: it prints, and
# never raises to the verb that called it.


def advisory_lane_config(cfg, entry):
    """The effective ``work.validation_remote`` (hive fields over global ones); raises
    ``ValueError`` when the merged section is invalid."""
    return advisory_lane.resolve_config(
        config.work_value(cfg, {}, "validation_remote", {}),
        config.work_value({}, entry, "validation_remote", {}),
    )


def _lane_backend(lane, main, workdir: Path):
    return lambda: advisory_lane.backend_for(lane, repo=Path(main), workdir=workdir)


def start_advisory_lane(
    cfg, entry, main, bead: str, branch: str, actor: str, *, members: tuple[str, ...] = ()
) -> None:
    """Submit's kick-off: push the advisory request for ``branch``'s commit and record the run.

    Disabled (the default): returns at once, no backend built, no remote call.  Enabled: one
    push of a validate ref (under ``ref_base``), no waiting.  Every failure is a warning line.
    ``members`` (a batch submit): the one run is recorded for each of them as well."""
    try:
        lane = advisory_lane_config(cfg, entry)
        if not lane.enabled:
            return
        integration = config.integration_branch(cfg, entry)
        commit = worktree._branch_sha(entry, branch)
        hive = registry.hive_dir(entry)
        runs_dir = validation_records.advisory_runs_dir(hive, create=True)
        tree = validation_ledger.tree_of(entry, commit) if commit else ""
        workdir = (runs_dir or Path(hive)) / "downloads"
        result = advisory_lane.kick_off(
            lane,
            bead=bead,
            commit=commit,
            tree=tree,
            requester=actor,
            runs_dir=runs_dir,
            backend=_lane_backend(lane, main, workdir),
            also_record=members,
            integration_branch=integration,
        )
        if result.run is not None:  # the push worked: the one moment the remote is known reachable
            pruned = advisory_lane.prune_if_due(
                lane,
                runs_dir=runs_dir,
                backend=_lane_backend(lane, main, workdir),
                integration_branch=integration,
            )
            result = replace(
                result,
                lines=(*result.lines, *pruned.lines),
                warnings=(*result.warnings, *pruned.warnings),
            )
    except Exception as exc:  # noqa: BLE001 — the lane never fails a submit
        typer.echo(f"⚠ advisory lane not started: {advisory_lane.failure_text(exc)}", err=True)
        return
    for line in result.lines:
        typer.echo(line)
    for line in result.warnings:
        typer.echo(line, err=True)


def _refreshed_run(lane, entry, main, bead: str):
    """The bead's recorded run, polled once (and its verdicts stored) while the lane is on."""
    hive = registry.hive_dir(entry)
    runs_dir = validation_records.advisory_runs_dir(hive)
    run = advisory_lane.load_run(runs_dir, bead)
    if run is None or run.ingested or lane is None or not lane.enabled:
        return run
    with tempfile.TemporaryDirectory(prefix="bh-advisory-") as scratch:
        return advisory_lane.refresh(
            run,
            backend=_lane_backend(lane, main, Path(scratch)),
            store=functools.partial(
                validation_records.ingest_advisory, hive, backend_name=run.ref.backend
            ),
            runs_dir=runs_dir,
            name=bead,
        )


def _lane_or_none(cfg, entry):
    try:
        return advisory_lane_config(cfg, entry)
    except ValueError:
        return None


def _bead_lines(lane, entry, main, bead: str, *, subject: str = ""):
    """``(run, lines)`` for one bead: its recorded run (refreshed) and a line per key."""
    run = _refreshed_run(lane, entry, main, bead)
    if run is None:
        return None, []
    records = validation_records.advisory_records(registry.hive_dir(entry), tree=run.ref.tree)
    lines = [("⚠ " if run.note else "· ") + advisory_lane.run_line(run)]
    lines += [
        advisory_lane.key_line(state, subject=subject)
        for state in advisory_lane.key_states(records, run)
    ]
    return run, lines


def advisory_show_lines(cfg, entry, main, bead: str, rev: str) -> list[str]:
    """``bh work show``: every advisory key result for the bead, with the run URL.

    With a run recorded by the bead's submit: that run (polled once while the lane is on), one
    line per configured key -- pass, red, pending or missing.  Without one: the stored results
    for ``rev``'s exact tree, one line per key (red ones are warnings).  Never raises."""
    try:
        tree = validation_ledger.tree_of(entry, rev) if rev else ""
        run, lines = _bead_lines(_lane_or_none(cfg, entry), entry, main, bead)
        if run is not None:
            if tree and tree != run.ref.tree:
                lines.append(
                    f"  (results are for the submitted commit {run.ref.commit[:12]}; the branch "
                    "has moved since)"
                )
            return lines
        if not tree:
            return []
        records = validation_records.advisory_records(registry.hive_dir(entry), tree=tree)
        return [
            advisory_lane.key_line(state) for state in advisory_lane.key_states(records, tree=tree)
        ]
    except Exception as exc:  # noqa: BLE001 — advisory evidence is informational, never a failure
        return [f"⚠ advisory results unavailable: {advisory_lane.failure_text(exc)}"]


def advisory_finish_lines(cfg, entry, main, epic: str, rev: str) -> list[str]:
    """Finish's preflight: the advisory state of every molecule bead and of the container tip.

    Each bead with a recorded run: polled once while the lane is on, one line per key (red and
    missing ones are warnings naming the key and the run URL).  While the lane is on, a bead or
    a bead with no result at all is one MISSING warning; a container tip never sent to the lane (the
    normal case: nothing pushes it) is one info line, not a warning.  Never raises; finish
    proceeds whatever this prints."""
    try:
        lane = _lane_or_none(cfg, entry)
        enabled = lane is not None and lane.enabled
        hive = registry.hive_dir(entry)
        lines: list[str] = []
        children = bd.children(epic, main, ["--all"]) or []
        for child in children:
            if str(child.get("issue_type") or "") in ("epic", *INFRA_TYPES):
                continue  # sub-epics and infra beads (gate, event) are never submitted
            bead = str(child.get("id") or "")
            if not bead:
                continue
            _run, mine = _bead_lines(lane, entry, main, bead, subject=bead)
            if not mine:
                records = validation_records.advisory_records(hive, bead=bead)
                mine = [
                    advisory_lane.key_line(state, subject=bead)
                    for state in advisory_lane.key_states(records)
                ]
            if not mine and enabled:
                mine = [advisory_lane.missing_line(bead, "no advisory run recorded for this bead")]
            lines += mine
        tree = validation_ledger.tree_of(entry, rev) if rev else ""
        if tree:
            records = validation_records.advisory_records(hive, tree=tree)
            tip = advisory_lane.key_states(records, tree=tree)
            subject = f"container tip {tree[:12]}"
            lines += [advisory_lane.key_line(state, subject=subject) for state in tip]
            if not tip and enabled:
                lines.append(advisory_lane.not_sent_line(subject))
        return lines
    except Exception as exc:  # noqa: BLE001 — advisory evidence is informational, never a failure
        return [f"⚠ advisory results unavailable: {advisory_lane.failure_text(exc)}"]


def _render_history_policy(policy: dict | None) -> None:
    if not policy:
        return
    verdict = "valid" if policy.get("valid") else "INVALID"
    typer.echo(
        "history policy: "
        f"{policy['kind']} ({verdict}) — effective max "
        f"{policy['effective_max_commits']}, configured leaf max "
        f"{policy['configured_max_commits']}; {policy['basis']}"
    )
    for error in policy.get("errors") or []:
        typer.echo(f"  ✗ {error}")


def _render_view(v, rows, base, max_commits, entry, branch):
    if v == "log":
        _render_log(rows, base, max_commits)
    elif v == "sig":
        _render_sig(rows)
    elif v == "diff":
        worktree.diff_range(entry, base, branch)
    elif v == "stat":
        _render_stat(rows)
    else:
        typer.echo(f"✗ unknown view: {v} (log|sig|diff|stat)", err=True)


# ---- review (PR-style walkthrough packet for the merger/reviewer) -----------


def _print_review_state(bead, main):
    state = bd.state(bead, "review", main) or "(none)"
    open_review, _resolved = work_logic.review_gates(bead, main)
    gate = "open (not approved)" if open_review else "resolved/none"
    typer.echo(f"\n## Review state\n  review={state}  gate={gate}")
    _render_gates(bead, main)  # every gate touching the bead, not just the review one (bh-i371)


def _review_molecule_intent(cfg, entry, epic, main):
    """Epic brief + each child's acceptance criteria — the intent a molecule land is judged by."""
    from . import work  # lazy: bd seam lives in work.py; avoids an import cycle

    work._print_brief(cfg, entry, epic, bd.show(epic, main))
    # --all so landed (closed) children show too — the reviewer judges the molecule against every
    # child's acceptance, not just the ones still in flight.
    children = bd.children(epic, main, ["--all"])
    if not isinstance(children, list):
        typer.echo("\n⚠ could not list molecule children", err=True)
        return
    kids = [c for c in children if str(c.get("issue_type", "")) not in ("epic", "gate")]
    typer.echo(f"\n## Molecule children ({len(kids)})")
    for c in kids:
        acc = work._first(c, "acceptance_criteria", "acceptance") or "(no acceptance criteria)"
        typer.echo(f"\n- {c.get('id')} · {c.get('status')} · {c.get('title', '')}\n    {acc}")


# ---- read-only render verbs (registered onto work.app from work.py) ---------


#: The historical parameter names ``show`` keeps behind the catalog's (``--json``).
CLI_ALIASES = {"as_json": "json_out"}


def show(
    bead: str = _BEAD,
    view: list[str] = _VIEW,
    json_out: bool = _JSONOUT,
    hive: str = _HIVE,
):
    # The advisory remote lane (bh-8uqmq8): show polls the bead's recorded run once and reads
    # the advisory records stored locally; it never mutates the branch, bd or a gate.
    """Render a bead branch's local history (base..branch) from several perspectives — plus a
    gates section listing every gate touching the bead — so an agent can judge how noisy it is
    before submit/merge. With the advisory lane on, also lists each key's remote result and run
    URL. Read-only; always exits 0."""
    cfg = config.load()
    entry, main, _target, branch = worktree.locate(cfg, hive, bead)
    with work_logic.gates_read_ahead(bead, main):  # overlaps the bead lookups below
        _show_located(cfg, entry, main, bead, branch, view, json_out)


def _show_located(cfg, entry, main, bead: str, branch: str, view: list[str], json_out: bool):
    if json_out:
        typer.echo(json.dumps(show_payload(cfg, entry, bead, branch, main)))
        return
    integration = worktree.measuring_base(cfg, entry, bead)
    base = worktree.base_of(entry, branch, integration)
    rows = flag_rows(worktree.commit_rows(entry, base, branch)) if base else []
    policy = (
        work_logic.epic_history_policy(
            entry,
            main,
            bead,
            branch,
            base,
            config.max_commits(cfg, entry),
            worktree.integration_base(entry, bead, config.integration_branch(cfg, entry)),
        )
        if base and branch.startswith(f"{worktree._BEAD_PREFIX}epic/")
        else None
    )
    if not base:
        typer.echo(f"✗ cannot compare {branch} against {integration} (present locally?)", err=True)
    elif not rows:
        typer.echo(f"no commits over {base[:7]}")
    else:
        _render_history_policy(policy)
        for v in view:
            limit = (
                int(policy["effective_max_commits"]) if policy else config.max_commits(cfg, entry)
            )
            _render_view(v, rows, base, limit, entry, branch)
    _render_gates(bead, main)  # gates exist independent of local history — render either way
    for line in advisory_show_lines(cfg, entry, main, bead, branch):
        typer.echo(line)


def _legacy_review(
    bead: str = _BEAD,
    run_validate: bool = typer.Option(False, "--run", help="run validate_cmd from clean checkout"),
    demo: bool = typer.Option(False, "--demo", help="run demo_cmd from a clean checkout"),
    fresh: bool = typer.Option(
        True,
        "--fresh/--no-fresh",
        help="run validation fresh (default — reviewers expect a real run); --no-fresh may "
        "reuse a recorded green verdict for this exact sha + command (bh-dfx0)",
    ),
    view: list[str] = _VIEW,
    hive: str = _HIVE,
):
    """Assemble a PR-style review packet for an approved branch: intent (epic/bead brief + child
    acceptance + review state), the change (commits/diff/stat against the integration target), and
    optionally validation + feature-demo output run from a pristine checkout. Read-only re: bd/git
    state. Molecule-aware: an epic `<id>` with a `wt/bead/epic/<id>` container branch reviews the
    whole molecule against its integration target; otherwise it reviews the leaf bead branch
    `wt/bead/issue/<id>`. Validation defaults to a FRESH clean-checkout run; `--no-fresh` is the
    explicit opt-in to reuse a recorded green verdict from the validation ledger (bh-dfx0). The
    demo always runs fresh — its output is the point."""
    from . import work  # lazy: bd seam (_print_brief / _show) lives in work.py; avoids a cycle

    cfg = config.load()
    entry, main, _target, bead_branch = worktree.locate(cfg, hive, bead)
    mol_branch = f"{worktree._BEAD_PREFIX}epic/{bead}"
    integration = worktree.measuring_base(cfg, entry, bead)
    # A batch member's work lives on the ONE shared wt/batch/<group> branch, never on the
    # never-advanced wt/bead/issue/<id> `locate` resolves above — the same redirect
    # work_group.py's submit_group/merge_group (and work._batch_worktree for resume/check)
    # already apply (bh-c3nf). Checked first: a batch member has no meaningful bead_branch.
    grp = work_group.batch_label(bd.show(bead, main))
    molecule = False
    if grp:
        # worktree.locate applies the wt/ prefix — this is the same resolution
        # work_group.py's submit_group/merge_group already use for the shared branch.
        branch = worktree.locate(cfg, hive, branch=f"{work_group.BATCH_PREFIX}{grp}")[3]
        if not worktree._branch_exists(main, branch):
            typer.echo(
                f"✗ {bead} is a batch member (batch:{grp}) but no {branch} branch exists — "
                "nothing to review",
                err=True,
            )
            raise typer.Exit(1)
        work._print_brief(cfg, entry, bead, bd.show(bead, main))
    elif worktree._branch_exists(main, mol_branch):
        branch = mol_branch
        molecule = True
        _review_molecule_intent(cfg, entry, bead, main)
    elif worktree._branch_exists(main, bead_branch):
        branch = bead_branch
        work._print_brief(cfg, entry, bead, bd.show(bead, main))
    else:
        typer.echo(f"✗ no {mol_branch} or {bead_branch} branch — nothing to review", err=True)
        return
    _print_review_state(bead, main)

    # change packet
    base = worktree.base_of(entry, branch, integration)
    rows = []
    if not base:
        typer.echo(f"\n✗ cannot compare {branch} against {integration} (present?)", err=True)
    else:
        rows = flag_rows(worktree.commit_rows(entry, base, branch))
        if not rows:
            typer.echo(f"\nno commits over {base[:7]}")
        else:
            typer.echo(f"\n## Change ({branch} vs {integration})")
            policy = (
                work_logic.epic_history_policy(
                    entry,
                    main,
                    bead,
                    branch,
                    base,
                    config.max_commits(cfg, entry),
                    worktree.integration_base(entry, bead, config.integration_branch(cfg, entry)),
                )
                if molecule
                else None
            )
            _render_history_policy(policy)
            for v in view:
                limit = (
                    int(policy["effective_max_commits"])
                    if policy
                    else config.max_commits(cfg, entry)
                )
                _render_view(v, rows, base, limit, entry, branch)

    # execution (pristine checkout — never depends on dirty local state). REFUSE rather than
    # validate/demo a branch with no confirmed commits over its base (bh-87ktb): the old code
    # printed "no commits over {base}" and fell straight through to clean_checkout anyway,
    # producing a green run against a tree that never contained the change under review.
    if (run_validate or demo) and not rows:
        typer.echo(
            f"\n✗ refusing to validate/demo {branch} — no commits confirmed over "
            f"{integration} (bh-87ktb)",
            err=True,
        )
        raise typer.Exit(1)
    if run_validate:
        cmd = config.validate_cmd(cfg, entry)
        typer.echo(f"\n## Validation ({cmd})")
        if selective_validation.configured(cfg, entry):
            from .validation_key_runner import CheckoutKeyRunner

            rc = selective_validation.run(
                entry,
                cfg,
                base_rev=base,
                head_rev=branch,
                phase="review",
                legacy_cmd=cmd,
                repo_path=str(worktree.clone_for_branch(entry, branch)),
                target_ref=branch,
                runner=CheckoutKeyRunner(
                    worktree, entry, branch, reuse=not fresh, target_ref=branch
                ),
            )
        else:
            rc = worktree.clean_checkout(entry, branch, cmd, reuse=not fresh, target_ref=branch)
        if getattr(rc, "bypassed", False):
            typer.echo("— validate BYPASSED")
        else:
            typer.echo(f"— validate exit {rc}")
    if demo:
        cmd = config.demo_cmd(cfg, entry)
        if cmd:
            typer.echo(f"\n## Demo ({cmd})")
            typer.echo(f"— demo exit {worktree.clean_checkout(entry, branch, cmd, phase='demo')}")
        else:
            typer.echo("\n## Demo\n  no demo_cmd configured (set work.demo_cmd)")


def review(
    bead: str = _BEAD,
    run_validate: bool = typer.Option(False, "--run", help="run validate_cmd from clean checkout"),
    demo: bool = typer.Option(False, "--demo", help="run demo_cmd from a clean checkout"),
    fresh: bool = typer.Option(
        True,
        "--fresh/--no-fresh",
        help="run validation fresh (default); --no-fresh may reuse an exact recorded verdict",
    ),
    view: list[str] = _VIEW,
    hive: str = _HIVE,
):
    return _legacy_review(bead, run_validate, demo, fresh, list(view), hive)


review.__doc__ = _legacy_review.__doc__
