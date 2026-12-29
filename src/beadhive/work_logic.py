"""Shared helpers for `ws work` — the typer-free building blocks split out of `work.py`.

Two groups live here: the pure `show`/`refine` machinery (conventional-commit regex + squash-plan
validation / todo-construction / digest-message) that touches no git/bd/typer/config, AND the small
lifecycle guard/seam helpers (`_guard_open` / `_guard_not_other` / `review_gates` /
`open_gate_lines` / `_history_ok` /
`_stamp`) that DO touch bd/typer/config/identity. The guards moved here so `work_group` can reach
them without importing `work` (breaking the module<->module cycle). `work.py` re-exports every name
here, so callers and tests keep importing them as `ws.work.<name>`.
"""

from __future__ import annotations

import contextlib
import importlib
import re
import shlex

import typer

from beadhive_worktrees import audit_refresh_tree, parse_refresh_trailers

from . import adopt, bd, bd_cli, git_linkage, identity, store_locator, worktree
from .config_consumer_ports import work_settings as config

# Conventional-commit subject — type(scope)!: summary. Used by the submit cleanliness guard.
_CONVENTIONAL = re.compile(
    r"^(feat|fix|refactor|docs|test|chore|perf|ci|build|style|revert|bump)(\([^)]+\))?!?: .+"
)

# fixup!/squash! autosquash markers (git's own --autosquash trigger prefixes).
_MARKER = re.compile(r"^(fixup|squash)! ")

# Integration bubbles written by the three lifecycle merge paths.  An epic may contain many
# commits, but its own first-parent spine is made only of these no-ff bubbles; all other commits
# must be attributable to the linked direct child named by the bubble.
_INTEGRATION_BUBBLE = re.compile(r"^chore\(merge\): (bead|molecule|batch) (.+)$")

# Recovery may need to compose an already-reviewed epic over a parent workstream that advanced
# independently.  The safe shape is deliberately directional: parent/root first, reviewed epic
# second.  It is infrastructure around the epic's existing child bubbles, never a substitute for
# auditing them.
_COMPOSITION_BUBBLE = re.compile(r"^chore\(merge\): compose (.+) onto (.+)$")

# A container refresh is infrastructure topology, not an integration of a reviewed child. The
# explicit branch and upstream names let the audit prove that narrow exception structurally.
_REFRESH_BUBBLE = re.compile(r"^chore\(merge\): refresh (\S+) from (\S+)$")
_REFRESH_PREFIX = "chore(merge): refresh"
#: The spine-audit error an un-refreshed container raises at finish (bh-d7bncq names the repair).
SPINE_LEAVES_RANGE = "first-parent spine leaves the review range"


def _gates():
    """The one gate classifier (:mod:`beadhive_core.gates`), loaded on first use: this module is
    on every ``bh work`` start path, the core is not."""
    return importlib.import_module("beadhive_core.gates")


def gate_class(gate) -> str:
    """The classifier's kind for one gate row. Holds come before review, everywhere."""
    return _gates().classify_gate(
        str(gate.get("description") or ""),
        reason=str(gate.get("reason") or ""),
        await_type=str(gate.get("await_type") or ""),
    )


def is_review_gate_desc(desc: str, await_type: str = "") -> bool:
    """True iff the whole of `desc` is a review reason bh writes (:mod:`beadhive_core.gates`) on
    a gate of a review type. A gate reasoned "review the plan", or one with more text after the
    sha, is not one. A row in hand goes to `gate_class`."""
    return gate_class({"description": desc, "await_type": await_type}) == "review"


def review_gate_sha(desc: str) -> str:
    """The exact submitted revision a review reason names, or ``""``. The text alone: callers
    hand it gates `review_gates` already selected."""
    return _gates().review_gate_sha(desc)


def resolved_review_gate_sha(desc: str, cwd) -> str:
    """Resolve a gate's full or legacy-short marker to one unambiguous commit.

    ``rev-parse --verify`` rejects missing and ambiguous abbreviations. The marker parser admits
    hex only, so no gate text can become revision syntax beyond the commit peel appended here.
    """
    marker = review_gate_sha(desc)
    if not marker:
        return ""
    result = worktree._run_git(
        ["git", "-C", str(cwd), "rev-parse", "--verify", "-q", f"{marker}^{{commit}}"],
        check=False,
        capture=True,
    )
    resolved = (result.stdout or "").strip().lower()
    return resolved if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", resolved) else ""


def is_approved_review_gate(gate: dict) -> bool:
    """True only for a review gate affirmatively closed by approval policy."""
    return str(gate.get("close_reason") or "").strip().lower().startswith("approved")


def standing_approval(gates: list[dict]) -> dict:
    """The newest of a bead's resolved review ``gates`` that approval closed, or ``{}``. Only that
    one stands: an older one approved a version that a later submit replaced."""
    from . import work_next

    approved = work_next.chronological_rows(g for g in gates if is_approved_review_gate(g))
    return dict(approved[-1]) if approved else {}


# ---- release-hint reconcile (bh-k2j8.5) -------------------------------------
# A submit-time, NON-BLOCKING cross-check: the planner's `release:` hint (breaking|feature|fix)
# vs what the branch actually landed. A `release:feature`/`release:fix` bead that ships a breaking
# commit is a hint the plan drifted from reality — warn so the label (or the commit) gets fixed
# before the release-order machinery (release_order.py) reads a stale hint. Never a hard failure.

# A breaking-change subject: a conventional `type(scope)!:` with the `!` bang before the colon.
_BREAKING_SUBJECT = re.compile(r"^[a-z]+(\([^)]*\))?!:", re.IGNORECASE)
# A `BREAKING CHANGE:` / `BREAKING-CHANGE:` footer (conventional-commit spec), any line of the body.
_BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE:", re.IGNORECASE | re.MULTILINE)


def release_hint(data) -> str:
    """The `<value>` of a bead's `release:<value>` label ('' if it carries none). Mirrors
    `work_group.batch_label`'s label-scan shape."""
    for lbl in (data or {}).get("labels", []) or []:
        s = str(lbl)
        if s.startswith("release:"):
            return s[len("release:") :]
    return ""


def commit_is_breaking(message: str) -> bool:
    """True iff a conventional-commit `message` (subject + body) declares a breaking change — a
    `!` bang before the subject's colon (e.g. `feat!:`, `fix(api)!:`) or a `BREAKING CHANGE:`
    footer in the body."""
    if not message:
        return False
    subject = message.splitlines()[0]
    if _BREAKING_SUBJECT.match(subject):
        return True
    return bool(_BREAKING_FOOTER.search(message))


def reconcile_release_hint(hint: str, messages: list[str]) -> str | None:
    """Compare a bead's `release:` hint against its branch commits; return a warning string when a
    non-breaking hint (`feature`/`fix`) lands a breaking commit, else None. Advisory only — the
    caller emits it as a warning, never a submit failure (bh-k2j8.5 acceptance)."""
    if hint not in ("feature", "fix"):
        return None  # `breaking` already matches; absent/unknown hints opt out
    if any(commit_is_breaking(m) for m in messages):
        return (
            f"release:{hint} hint but the branch lands a breaking commit "
            f"(feat!/BREAKING CHANGE) — reconcile the release: label or the commit type"
        )
    return None


def opt_str(value) -> str:
    """Normalize an optional string flag to a plain str. The lifecycle verbs are Typer commands
    AND called directly (tests / future MCP); an unpassed Typer option arrives as its OptionInfo
    sentinel, not the value, so coerce anything that isn't a str to ''. Via the CLI Typer always
    passes a real str, so this only smooths the direct-call path — keeping a new opt-in flag from
    churning every existing call site."""
    return value if isinstance(value, str) else ""


def _type_scope(subject: str) -> str | None:
    """The conventional `type(scope)` prefix of a subject (drops the `!` and everything from
    `:` on), or None if it isn't a conventional subject. Used to spot adjacent same-kind runs."""
    if not _CONVENTIONAL.match(subject):
        return None
    return subject.split(":", 1)[0].rstrip("!")


def _append_flagged_row(i, row, rows, fixup, out) -> None:
    """Compute this row's `run` flag (shares a conventional type(scope) with the immediately
    previous row) and append the flagged copy onto `out` — the per-row tail of `flag_rows`'s
    loop, pulled out to shrink its CCN (bh-3oq2.5)."""
    run = bool(
        i > 0 and (ts := _type_scope(row["subject"])) and _type_scope(rows[i - 1]["subject"]) == ts
    )
    flags = {"marker": bool(_MARKER.match(row["subject"])), "fixup": fixup, "run": run}
    out.append({**row, "flags": flags})


def flag_rows(rows: list[dict]) -> list[dict]:
    """Annotate each row with noise `flags` (signals, not decisions — no semantic grouping):
    marker  — subject is a fixup!/squash! commit;
    fixup   — short sha of the nearest EARLIER row whose files are a superset of this row's
              (non-empty) files (a likely fold target), else None;
    run     — this row shares a conventional type(scope) with the immediately previous row."""
    out: list[dict] = []
    for i, row in enumerate(rows):
        files = set(row.get("files") or [])
        fixup = None
        if files:
            for j in range(i - 1, -1, -1):
                earlier = set(rows[j].get("files") or [])
                if earlier and files <= earlier:
                    fixup = rows[j]["short"]
                    break
        _append_flagged_row(i, row, rows, fixup, out)
    return out


def _resolve_sha(rows: list[dict], h: str) -> str | None:
    """Map a short/long hash to the full sha of a row in range, or None if it isn't in range."""
    for r in rows:
        if h and (r["sha"] == h or r["short"] == h or r["sha"].startswith(h)):
            return r["sha"]
    return None


def _resolve_fold_shas(g: dict, gi: int, rows: list[dict], errors: list[str]) -> list[str]:
    """Full shas for a group's `fold` list, appending an error per hash not in range — the
    per-group fold-resolution slice of `validate_plan`, pulled out to shrink its CCN
    (bh-3oq2.5)."""
    folds: list[str] = []
    for fr in g.get("fold") or []:
        fs = _resolve_sha(rows, fr)
        if not fs:
            errors.append(f"group {gi}: fold {fr!r} is not a commit in range")
        else:
            folds.append(fs)
    return folds


def validate_plan(plan: dict, rows: list[dict]) -> tuple[bool, list[str], list[dict]]:
    """(ok, errors, resolved_groups). Each resolved group uses full shas:
    {keep, fold:[...], subject, body, date}. Errors name the offending hashes; on any error the
    caller must refuse BEFORE creating a backup or touching git."""
    errors: list[str] = []
    resolved: list[dict] = []
    seen: dict[str, int] = {}  # full sha -> first group index that owns it
    by_sha = {str(row.get("sha") or ""): row for row in rows}
    for gi, g in enumerate(plan.get("groups") or []):
        keep_raw = g.get("keep")
        keep = _resolve_sha(rows, keep_raw) if keep_raw else None
        if not keep:
            errors.append(f"group {gi}: keep {keep_raw!r} is not a commit in range")
        folds = _resolve_fold_shas(g, gi, rows, errors)
        if keep and len(by_sha.get(keep, {}).get("parents") or []) > 1:
            errors.append(
                f"group {gi}: keep {str(keep_raw)!r} is a merge commit; refine cannot "
                "rewrite reviewed merge topology"
            )
        for raw, sha in zip(g.get("fold") or [], folds, strict=False):
            if len(by_sha.get(sha, {}).get("parents") or []) > 1:
                errors.append(
                    f"group {gi}: fold {str(raw)!r} is a merge commit; refine cannot "
                    "rewrite reviewed merge topology"
                )
        if keep and keep in set(folds):  # set: O(1) membership, not an O(n) list scan
            errors.append(f"group {gi}: keep {keep_raw!r} also appears in its own fold")
        for sha in dict.fromkeys([keep, *folds]):  # unique within group
            if sha is None:
                continue
            if sha in seen:
                errors.append(f"commit {sha[:8]} appears in more than one group")
            else:
                seen[sha] = gi
        if keep:
            resolved.append(
                {
                    "keep": keep,
                    "fold": folds,
                    "subject": g.get("subject"),
                    "body": g.get("body"),
                    "date": g.get("date") or "keep",
                }
            )
    return (not errors, errors, resolved)


def _landed_child(data: dict) -> bool:
    """Whether a direct child reached one of the lifecycle's code-landing dispositions."""
    if str(data.get("status") or "") != "closed":
        return False
    reason = str(data.get("close_reason") or "")
    return (
        reason == "merged" or reason == "molecule landed" or reason.startswith("merged in batch ")
    )


def _direct_work_children(epic: str, main) -> tuple[list[dict], list[str]]:
    """One authoritative direct-child snapshot, excluding infrastructure rows and report children.

    A report child is decided by its role (binding + ``intake:`` disposition), never by an
    ``origin:`` label: an accepted-in-place report or an ``origin:backfill`` bead is work
    (bh-l1m3p, absorbing bh-c5nhv)."""
    rows = bd.children(epic, main, ["--include-infra", "--all"])
    if not isinstance(rows, list):
        return [], [f"cannot read direct children for {epic}"]
    children = [
        row
        for row in rows
        if str(row.get("issue_type") or "") not in ("gate", "molecule")
        and not adopt.is_report_child(row)
    ]
    return children, []


def _reviewed_subtree_commits(child: dict, main, seen=None) -> tuple[set[str], list[str]]:
    """Collect durable commit provenance from a child and its reviewed epic descendants."""
    seen = set() if seen is None else seen
    bead = str(child.get("id") or "")
    commits = set(git_linkage.commits_from_data(child))
    if not bead or bead in seen or str(child.get("issue_type") or "") != "epic":
        return commits, []
    seen.add(bead)
    descendants, errors = _direct_work_children(bead, main)
    for descendant in descendants:
        if not _landed_child(descendant):
            continue
        nested_commits, nested_errors = _reviewed_subtree_commits(descendant, main, seen)
        commits.update(nested_commits)
        errors.extend(nested_errors)
    return commits, errors


def _canonical_bubble_subjects(child: dict) -> set[str]:
    """The exact lifecycle bubble subjects a landed direct child may have been integrated under."""
    bead = str(child.get("id") or "")
    if str(child.get("issue_type") or "") == "epic":
        return {f"chore(merge): molecule {bead}"}
    subjects = {f"chore(merge): bead {bead}"}
    for label in child.get("labels") or []:
        label = str(label)
        if label.startswith("batch:") and len(label) > len("batch:"):
            subjects.add(f"chore(merge): batch {label[len('batch:') :]}")
    return subjects


def _landed_bubble_on_base(entry, child: dict, base: str) -> bool:
    """Prove a landed direct child's canonical lifecycle bubble is already in this epic's base.

    Covers the three bubble kinds (molecule, bead, batch).  The proof is structural and fails
    closed: the child must carry a landed disposition, one of its own recorded commits must be an
    ancestor of ``base``, that commit must be a two-parent merge whose subject is exactly the
    canonical subject naming this child (or, for a batch member, the batch label it carries), and
    the merge must have brought the child's work in through its second parent
    (:func:`_bubble_carries_child_commits`).
    """
    if not _landed_child(child):
        return False
    subjects = _canonical_bubble_subjects(child)
    linked = git_linkage.commits_from_data(child)
    for sha in linked:
        if not _is_ancestor_of(entry, sha, base):
            continue
        rows = worktree.commit_rows(entry, f"{sha}^", sha)
        bubble = next(
            (
                row
                for row in rows
                if str(row.get("sha") or "") == sha
                and str(row.get("subject") or "") in subjects
                and len(row.get("parents") or []) == 2
            ),
            None,
        )
        if bubble is not None and _bubble_carries_child_commits(entry, bubble, linked, base):
            return True
    return False


def _linked_work_commits(entry, linked: list[str], bubble_sha: str) -> list[str]:
    """The child's linked non-merge commits whose objects still exist (the bubble excluded).

    ``git.commits`` is append-only, so it also holds identities that were later superseded
    (pre-refine and pre-rebase SHAs); those are classified by the caller.  A commit whose object
    is gone cannot be classified at all and is skipped.  A root commit (no first parent to range
    from) still exists and counts as work, so it can only ever tighten the proof.
    """
    own: list[str] = []
    for commit in linked:
        if not commit or commit == bubble_sha:
            continue
        rows = worktree.commit_rows(entry, f"{commit}^", commit)
        row = next((r for r in rows if str(r.get("sha") or "") == commit), None)
        if row is None:
            if _is_ancestor_of(entry, commit, commit):
                own.append(commit)
            continue
        if len(row.get("parents") or []) <= 1:
            own.append(commit)
    return own


def _bubble_carries_child_commits(entry, bubble: dict, linked: list[str], base: str) -> bool:
    """The child's own work must arrive through the bubble's second parent, never its first.

    A reversed merge (the work as first parent, the prior base as second) has the canonical
    subject and two parents but did not integrate the child into the base.  The child's linked
    non-merge commits split three ways against the bubble's parents:

    * reachable from the FIRST parent: the work was already in the base side before this merge
      (a reversed or repeated integration) -- refuse outright;
    * reachable from the SECOND parent only: carried by this bubble -- one suffices;
    * reachable from NEITHER: a superseded identity (pre-refine / pre-rebase SHA recorded at an
      earlier submit) -- ignored, it proves nothing either way.

    When no linked commit is carried (the child links only the bubble, or only superseded
    identities), there is no commit-level proof, so the bubble's own position must stand in for
    it: the second parent must introduce something the first lacks, and the bubble must sit on
    ``base``'s first-parent chain, where a lifecycle ``--no-ff`` land onto that base puts it.
    """
    sha = str(bubble.get("sha") or "")
    first, second = (str(parent) for parent in bubble.get("parents") or [])
    own = _linked_work_commits(entry, linked, sha)
    if any(_is_ancestor_of(entry, commit, first) for commit in own):
        return False
    if any(_is_ancestor_of(entry, commit, second) for commit in own):
        return True
    return not _is_ancestor_of(entry, second, first) and _on_first_parent_chain(entry, sha, base)


def _on_first_parent_chain(entry, sha: str, base: str) -> bool:
    """``sha`` is on ``base``'s own first-parent line; every unreadable path fails closed.

    Walks first parents from ``base`` through ``sha^..base``: a commit on the chain is reached
    before the walk leaves that range, any other commit never is.
    """
    tip = worktree.base_of(entry, base, base)
    if not sha or not tip:
        return False
    rows = worktree.commit_rows(entry, f"{sha}^", tip)
    first_parent = {str(row.get("sha") or ""): str((row.get("parents") or [""])[0]) for row in rows}
    current, seen = tip, set()
    while current in first_parent and current not in seen:
        if current == sha:
            return True
        seen.add(current)
        current = first_parent[current]
    return False


def _first_parent_spine(
    rows: list[dict],
    branch_sha: str,
    base: str,
    *,
    ancestor_boundary=None,
) -> tuple[list[dict], list[str]]:
    """Oldest-first rows on ``branch``'s own spine, or an exact structural error.

    ``ancestor_boundary`` is a deliberately narrow reviewed-side escape hatch.  A range such as
    ``integration_base..reviewed_tip`` excludes every ancestor of the integration base, even when
    the reviewed tip reaches that exact base through a non-first-parent merge.  In that shape the
    reviewed side's first-parent line legitimately stops at the first excluded ancestor.  Callers
    which opt in must prove that boundary against the exact integration base; ordinary outer
    spines retain the strict requirement to reach ``base`` itself.
    """
    by_sha = {str(row.get("sha") or ""): row for row in rows}
    newest_first: list[dict] = []
    seen: set[str] = set()
    cursor = branch_sha
    while cursor and cursor != base:
        if cursor in seen:
            return [], [f"first-parent cycle at {cursor[:8]}"]
        seen.add(cursor)
        row = by_sha.get(cursor)
        if not row:
            if ancestor_boundary is not None and ancestor_boundary(cursor):
                return list(reversed(newest_first)), []
            return [], [f"{SPINE_LEAVES_RANGE} at {cursor[:8]}"]
        newest_first.append(row)
        parents = row.get("parents") or []
        if not parents:
            return [], [f"first-parent spine ends before base at {cursor[:8]}"]
        cursor = str(parents[0])
    if cursor != base:
        return [], [f"cannot connect first-parent spine to base {base[:8]}"]
    return list(reversed(newest_first)), []


def _reviewed_side_spine(
    entry, rows: list[dict], branch_sha: str, integration_base: str
) -> tuple[list[dict], list[str]]:
    """Walk only reviewed-side range rows, accepting one proven excluded ancestor boundary."""

    return _first_parent_spine(
        rows,
        branch_sha,
        integration_base,
        ancestor_boundary=lambda boundary: (
            worktree.base_of(entry, boundary, integration_base) == boundary
        ),
    )


def _is_ancestor_of(entry, ancestor: str, ref: str) -> bool:
    """Prove that ``ancestor`` remains reachable from ``ref``; unreadable refs fail closed."""
    return bool(ancestor and ref and worktree.base_of(entry, ancestor, ref) == ancestor)


def _is_upstream_ancestral(entry, sha: str, upstream: str) -> bool:
    """`sha` is reachable from `upstream` — or, on a shared-integration hive, from the fetched
    `origin/<upstream>` a shared refresh merges (bh-fk2xdd), which may be ahead of local main."""
    if _is_ancestor_of(entry, sha, upstream):
        return True
    cfg = config.load()
    if not (sha and worktree.shared_integration_active(cfg, entry)):
        return False
    remote = f"{worktree.shared_remote(cfg, entry)}/{upstream}"
    return worktree.base_of(entry, sha, remote) == sha


def _refresh_identity_errors(entry, row: dict, branch: str, upstream: str) -> list[str]:
    """Validate one claimed container-refresh merge without treating it as child provenance."""
    sha = str(row.get("sha") or "")
    short = str(row.get("short") or sha[:8])
    subject = str(row.get("subject") or "")
    expected = f"chore(merge): refresh {branch} from {upstream}"
    match = _REFRESH_BUBBLE.fullmatch(subject)
    if match is None:
        return [
            f"unsafe container refresh {short} has invalid subject {subject!r}; "
            f"expected {expected!r}"
        ]

    named_branch, named_upstream = match.groups()
    errors = []
    if named_branch != branch:
        errors.append(
            f"unsafe container refresh {short} names container {named_branch}, expected {branch}"
        )
    if named_upstream != upstream:
        errors.append(
            f"unsafe container refresh {short} names upstream {named_upstream}, expected {upstream}"
        )

    parents = [str(value) for value in (row.get("parents") or [])]
    if len(parents) != 2:
        errors.append(f"unsafe container refresh {short} must have exactly two parents")
        return errors

    # A real non-FF `git merge <upstream>` records the diverged container line first and an
    # upstream-ancestral second parent. The first check also rejects reversed parents.
    if _is_ancestor_of(entry, parents[0], upstream):
        errors.append(
            f"unsafe container refresh {short} must keep the prior container as first parent"
        )
    if not _is_upstream_ancestral(entry, parents[1], upstream):
        errors.append(
            f"unsafe container refresh {short} must use an upstream-ancestral second parent"
        )
    return errors + _refresh_tree_errors(entry, sha, short, parents)


def _refresh_tree_errors(entry, sha: str, short: str, parents: list[str]) -> list[str]:
    """The refresh-bubble trailer and tree audit (generated-artifacts ADR A1.11); both refuse.

    The bubble's tree must equal ``git merge-tree --write-tree <parent1> <parent2>`` at every
    path no trailer names, and every path that re-merge conflicts on must be named. A
    ``Bh-Regenerated: <entry> <path>`` trailer is valid only inside that entry's globs in the
    hive's CURRENT config; a ``Bh-Retired: <path>`` only for a retired generated path the tree no
    longer holds. A hand resolution or hand edit committed under the canonical subject is
    therefore refused: a reviewed reconcile child is the only way to resolve a hand-written
    conflict."""
    remerge = worktree.refresh_remerge(entry, sha, parents[0], parents[1])
    if remerge is None:
        return [f"unsafe container refresh {short}: cannot re-merge its parents to audit its tree"]
    entries = config.regenerate_entries(None, entry)
    return audit_refresh_tree(
        short,
        parse_refresh_trailers(remerge.trailers),
        differing=remerge.differing,
        conflicted=remerge.conflicted,
        entry_globs={item.name: list(item.paths) for item in entries},
        retired_paths=worktree.RETIRED_GENERATED_PATHS,
        present=remerge.present,
    )


def _container_refresh_errors(entry, branch: str, upstream: str) -> list[str]:
    """Reject malformed refresh bubbles before the next child is dispatched.

    ``epic_history_policy`` performs this audit at finish, but a hand-made refresh can otherwise
    sit unnoticed while later children are provisioned against it. Keep this early guard narrow:
    it checks refresh-shaped rows on the container's first-parent spine and leaves the complete
    reviewed-child topology audit to submit/finish.
    """
    base = worktree.base_of(entry, branch, upstream)
    branch_sha = worktree._branch_sha(entry, branch)
    if not base or not branch_sha:
        return []
    rows = worktree.commit_rows(entry, base, branch)
    spine, errors = _first_parent_spine(
        rows,
        branch_sha,
        base,
        ancestor_boundary=lambda boundary: _is_ancestor_of(entry, boundary, upstream),
    )
    if errors:
        return []
    candidates = []
    for row in spine:
        parents = [str(parent) for parent in (row.get("parents") or [])]
        subject = str(row.get("subject") or "")
        refresh_shape = (
            len(parents) == 2
            and _is_ancestor_of(entry, parents[1], upstream)
            and not _is_ancestor_of(entry, parents[0], upstream)
        )
        if subject.startswith(_REFRESH_PREFIX) or refresh_shape:
            candidates.append(row)
    return [
        error
        for row in candidates
        for error in _refresh_identity_errors(entry, row, branch, upstream)
    ]


def refreshed_from(entry, sha: str, branch: str, upstream: str) -> str:
    """The commit of ``branch`` that a clean refresh from ``upstream`` turned into ``sha``; ``""``
    when ``sha`` is not such a refresh, by the same audit that guards every container."""
    row = next((r for r in worktree.commit_rows(entry, f"{sha}^", sha) if r.get("sha") == sha), {})
    if not str(row.get("subject") or "").startswith(_REFRESH_PREFIX):
        return ""
    return "" if _refresh_identity_errors(entry, row, branch, upstream) else row["parents"][0]


def guard_container_refresh(entry, branch: str, integration: str, *, action: str) -> None:
    """Refuse a lifecycle operation that would build on an unsafe epic-container refresh.

    ``assign``/``claim`` normally refresh a container before a child forks, but a manual merge can
    still be added after that child (or batch) was dispatched.  Every lifecycle boundary that is
    about to provision from or land into a container calls this same guard, so malformed topology
    cannot survive until the much later epic-finish audit.
    """
    prefix = f"{worktree._BEAD_PREFIX}epic/"
    if not branch.startswith(prefix):
        return
    epic = branch[len(prefix) :]
    upstream = worktree.integration_base(entry, epic, integration)
    errors = _container_refresh_errors(entry, branch, upstream)
    if not errors:
        return
    typer.echo(
        f"✗ refusing to {action} with an unsafe container refresh:\n  "
        + "\n  ".join(errors)
        + "\n  Use the lifecycle refresh performed by `bh work assign` / `bh work claim`; "
        "do not merge upstream into the container by hand.",
        err=True,
    )
    raise typer.Exit(1)


def _first_parent_spine_with_refreshes(
    entry,
    rows: list[dict],
    branch_sha: str,
    base: str,
    branch: str,
    upstream: str,
) -> tuple[list[dict], set[str], list[str]]:
    """Allow an old first-parent boundary only behind an explicit proven refresh."""
    strict_spine, strict_errors = _first_parent_spine(rows, branch_sha, base)
    if not strict_errors:
        candidates = [
            row for row in strict_spine if str(row.get("subject") or "").startswith(_REFRESH_PREFIX)
        ]
        verdicts = [
            (row, _refresh_identity_errors(entry, row, branch, upstream)) for row in candidates
        ]
        return (
            strict_spine,
            {str(row.get("sha") or "") for row, row_errors in verdicts if not row_errors},
            [error for _row, row_errors in verdicts for error in row_errors],
        )

    permissive_spine, permissive_errors = _first_parent_spine(
        rows,
        branch_sha,
        base,
        ancestor_boundary=lambda boundary: _is_ancestor_of(entry, boundary, upstream),
    )
    if permissive_errors:
        return strict_spine, set(), strict_errors

    candidates = [
        row for row in permissive_spine if str(row.get("subject") or "").startswith(_REFRESH_PREFIX)
    ]
    if not candidates:
        return strict_spine, set(), strict_errors
    verdicts = [(row, _refresh_identity_errors(entry, row, branch, upstream)) for row in candidates]
    return (
        permissive_spine,
        {str(row.get("sha") or "") for row, row_errors in verdicts if not row_errors},
        [error for _row, row_errors in verdicts for error in row_errors],
    )


def _batch_members(group: str, merge_sha: str, children: list[dict]) -> list[dict]:
    """Direct members actually recorded against this particular batch bubble."""
    label = f"batch:{group}"
    return [
        child
        for child in children
        if label in (child.get("labels") or [])
        and merge_sha in git_linkage.commits_from_data(child)
        and _landed_child(child)
    ]


def _composition_identity_errors(row: dict, epic: str, target: str) -> list[str]:
    """Validate the two identities named by one syntactically canonical composition wrapper."""
    subject = str(row.get("subject") or "")
    match = _COMPOSITION_BUBBLE.fullmatch(subject)
    if match is None:
        return []

    sha = str(row.get("sha") or "")
    short = str(row.get("short") or sha[:8])
    composed_epic, composed_parent = match.groups()
    errors = []
    if composed_epic != epic:
        errors.append(
            f"composition wrapper {short} names {composed_epic}, expected current epic {epic}"
        )
    if not target:
        errors.append(
            f"composition wrapper {short} cannot resolve the integration target of {epic}"
        )
    elif composed_parent != target:
        errors.append(
            f"composition wrapper {short} names parent {composed_parent}, expected {target}"
        )
    return errors


def _reversed_composition_wrappers(rows: list[dict], branch_sha: str, base: str) -> list[dict]:
    """Find reversed wrappers on the outer first-parent path, including below suffix merges.

    A reversed wrapper cannot connect to ``base`` through parent one, so
    :func:`_first_parent_spine` necessarily fails before the ordinary wrapper audit can inspect
    it.  Walk only rows actually reached from the branch tip and recognize an integration base
    among the non-first parents.  The caller distinguishes an exact two-parent reversal from a
    malformed parent count.  This is diagnostic discovery only; every discovered topology is
    rejected.
    """
    by_sha = {str(row.get("sha") or ""): row for row in rows}
    wrappers: list[dict] = []
    cursor = branch_sha
    seen: set[str] = set()
    while cursor and cursor != base and cursor not in seen:
        seen.add(cursor)
        row = by_sha.get(cursor)
        if row is None:
            break
        parents = [str(value) for value in (row.get("parents") or [])]
        if (
            _COMPOSITION_BUBBLE.fullmatch(str(row.get("subject") or ""))
            and parents
            and parents[0] != base
            and base in parents[1:]
        ):
            wrappers.append(row)
        if not parents:
            break
        cursor = parents[0]
    return wrappers


def _reversed_composition_spine(
    entry,
    rows: list[dict],
    branch_sha: str,
    base: str,
    wrapper: dict,
    epic: str,
    composition_target: str,
) -> tuple[list[dict], set[str], list[str]]:
    """Audit both reviewed sides of a rejected reversed composition boundary."""
    sha = str(wrapper.get("sha") or "")
    short = str(wrapper.get("short") or sha[:8])
    parents = [str(value) for value in (wrapper.get("parents") or [])]

    errors = _composition_identity_errors(wrapper, epic, composition_target)
    if not errors:
        if len(parents) != 2:
            errors.append(f"composition wrapper {short} must have exactly two parents")
        else:
            errors.append(
                f"composition wrapper {short} must use the exact integration base as first parent"
            )

    suffix_spine, suffix_errors = _first_parent_spine(rows, branch_sha, sha)
    errors.extend(suffix_errors)

    nested_base = worktree.base_of(entry, parents[0], base)
    if not nested_base:
        errors.append(f"composition wrapper {short} has no merge base between its parents")
        return suffix_spine, {sha}, errors
    nested_rows = worktree.commit_rows(entry, nested_base, parents[0])
    if not nested_rows:
        errors.append(f"composition wrapper {short} has an empty reviewed side")
        return suffix_spine, {sha}, errors
    nested_spine, nested_errors = _first_parent_spine(nested_rows, parents[0], nested_base)
    if nested_errors:
        errors.extend(
            f"composition wrapper {short} has invalid reviewed-side topology: {error}"
            for error in nested_errors
        )
        return suffix_spine, {sha}, errors

    nested_wrappers = [
        str(row.get("short") or str(row.get("sha") or "")[:8])
        for row in nested_spine
        if _COMPOSITION_BUBBLE.fullmatch(str(row.get("subject") or ""))
    ]
    if nested_wrappers:
        errors.append(
            f"composition wrapper {short} has stacked reviewed-side wrapper(s): "
            + ", ".join(nested_wrappers)
        )
        return suffix_spine, {sha}, errors

    outer_shas = {str(row.get("sha") or "") for row in rows if row.get("sha")}
    nested_shas = {str(row.get("sha") or "") for row in nested_rows if row.get("sha")}
    if not (nested_shas | {sha}) <= outer_shas:
        errors.append(f"composition wrapper {short} reviewed side leaves the outer review range")
        return suffix_spine, {sha}, errors
    return [*nested_spine, *suffix_spine], {sha}, errors


def _reviewed_epic_spine(
    entry,
    rows: list[dict],
    branch_sha: str,
    base: str,
    epic: str,
    composition_target: str,
    branch: str,
    refresh_upstream: str,
) -> tuple[list[dict], set[str], list[str]]:
    """Return the child-integration spine behind one explicit root-first composition wrapper.

    Ordinary assembled epics return their existing spine unchanged.  A composition is accepted
    only when exactly one wrapper is the oldest commit on the outer first-parent spine, names the
    current epic and its canonical composition target, and uses the canonical integration base as
    parent one.  Nested epics target their exact bd parent; parentless top-level epics target the
    configured integration branch.
    Parent two is then audited from its merge-base with parent one.  Newer outer rows remain on
    the returned spine so the normal child-integration audit accounts their reviewed suffix.
    Neither nested nor suffix history gets a subject-only allowance: the caller still proves
    every introduced commit through durable direct-child linkage.
    """
    # A reversed canonical wrapper cannot reach ``base`` by following parent one, so the generic
    # first-parent walk below would otherwise hide the more useful trust-boundary diagnostic.
    # Inspect the actual outer path before that walk, including a wrapper buried below ordinary
    # reviewed suffix merges.  This is never an allowance: every recognized shape returns an
    # error, while wrappers off the outer path remain subject to the normal provenance audit.
    reversed_wrappers = _reversed_composition_wrappers(rows, branch_sha, base)
    if len(reversed_wrappers) > 1:
        shorts = ", ".join(
            str(row.get("short") or str(row.get("sha") or "")[:8]) for row in reversed_wrappers
        )
        return (
            [],
            set(),
            [f"composition wrapper appears more than once on the epic spine: {shorts}"],
        )
    if reversed_wrappers:
        wrapper = reversed_wrappers[0]
        return _reversed_composition_spine(
            entry, rows, branch_sha, base, wrapper, epic, composition_target
        )

    spine, refresh_topology, errors = _first_parent_spine_with_refreshes(
        entry, rows, branch_sha, base, branch, refresh_upstream
    )
    if errors:
        return spine, refresh_topology, errors

    wrappers = [
        (index, row)
        for index, row in enumerate(spine)
        if _COMPOSITION_BUBBLE.fullmatch(str(row.get("subject") or ""))
    ]
    if not wrappers:
        return spine, refresh_topology, errors
    if len(wrappers) != 1:
        shorts = ", ".join(
            str(row.get("short") or str(row.get("sha") or "")[:8]) for _, row in wrappers
        )
        return (
            [],
            refresh_topology,
            [f"composition wrapper appears more than once on the epic spine: {shorts}"],
        )

    wrapper_index, wrapper = wrappers[0]
    if wrapper_index != 0:
        short = str(wrapper.get("short") or str(wrapper.get("sha") or "")[:8])
        return (
            [],
            refresh_topology,
            [f"composition wrapper {short} must be the oldest epic boundary row"],
        )

    subject = str(wrapper.get("subject") or "")
    match = _COMPOSITION_BUBBLE.fullmatch(subject)
    assert match is not None

    sha = str(wrapper.get("sha") or "")
    short = str(wrapper.get("short") or sha[:8])
    parents = [str(value) for value in (wrapper.get("parents") or [])]
    if len(parents) != 2:
        return [], refresh_topology, [f"composition wrapper {short} must have exactly two parents"]
    errors.extend(_composition_identity_errors(wrapper, epic, composition_target))
    if parents[0] != base:
        errors.append(
            f"composition wrapper {short} must use the exact integration base as first parent"
        )
    if errors:
        return [], refresh_topology, errors

    nested_base = worktree.base_of(entry, parents[1], parents[0])
    if not nested_base:
        return (
            [],
            refresh_topology,
            [f"composition wrapper {short} has no merge base between its parents"],
        )
    nested_rows = worktree.commit_rows(entry, nested_base, parents[1])
    if not nested_rows:
        return [], refresh_topology, [f"composition wrapper {short} has an empty reviewed side"]
    nested_spine, nested_errors = _reviewed_side_spine(entry, nested_rows, parents[1], nested_base)
    if nested_errors:
        return (
            [],
            refresh_topology,
            [
                f"composition wrapper {short} has invalid reviewed-side topology: {error}"
                for error in nested_errors
            ],
        )

    nested_wrappers = [
        str(row.get("short") or str(row.get("sha") or "")[:8])
        for row in nested_spine
        if _COMPOSITION_BUBBLE.fullmatch(str(row.get("subject") or ""))
    ]
    if nested_wrappers:
        return (
            [],
            refresh_topology,
            [
                f"composition wrapper {short} has stacked reviewed-side wrapper(s): "
                + ", ".join(nested_wrappers)
            ],
        )

    outer_shas = {str(row.get("sha") or "") for row in rows if row.get("sha")}
    nested_shas = {str(row.get("sha") or "") for row in nested_rows if row.get("sha")}
    if not (nested_shas | {sha}) <= outer_shas:
        return (
            [],
            refresh_topology,
            [f"composition wrapper {short} reviewed side leaves the outer review range"],
        )
    return [*nested_spine, *spine[1:]], {sha} | refresh_topology, []


def epic_history_policy(
    entry,
    main,
    epic: str,
    branch: str,
    base: str,
    max_commits: int,
    integration_branch: str,
) -> dict:
    """Audit an assembled epic without flattening its reviewed child graph.

    ``max_commits`` remains the unchanged leaf budget.  Epic capacity is instead the exact union
    of commits already linked to landed direct children and reachable in ``base..branch``. For a
    direct child epic, linkage includes the recursively reviewed descendant tree because its
    nested leaf bubbles are part of the parent integration. A canonical child land bubble
    (molecule, bead or batch) already reachable from ``base`` is also accepted as
    pre-integrated. The numeric allowance
    therefore cannot admit noise: every introduced commit must be linked, and the epic's own
    first-parent spine must consist solely of lifecycle no-ff bubbles that name those direct
    children. Child/batch limits were enforced at their own submit+merge boundaries; this guard
    preserves their graph and verifies the durable provenance they recorded there.
    """
    # Submit/finish historically pass the integration ref (for example ``main``), while show
    # passes its already-resolved merge base.  Canonicalize both forms before walking parent SHAs;
    # comparing an actual parent SHA to the literal ref name would make a valid spine appear to
    # leave the range at its base commit.
    base = worktree.base_of(entry, branch, base)
    rows = worktree.commit_rows(entry, base, branch)
    range_shas = {str(row.get("sha") or "") for row in rows if row.get("sha")}
    children, errors = _direct_work_children(epic, main)
    direct = {str(child.get("id") or ""): child for child in children if child.get("id")}
    linked_by_child = {}
    for child_id, child in direct.items():
        reviewed_commits, subtree_errors = _reviewed_subtree_commits(child, main)
        linked_by_child[child_id] = reviewed_commits & range_shas
        errors.extend(subtree_errors)
    branch_sha = worktree._branch_sha(entry, branch)
    epic_data = bd.show(epic, main) or {}
    parent = str(epic_data.get("parent") or "")
    composition_target = parent or integration_branch
    refresh_upstream = worktree.integration_base(entry, epic, integration_branch)
    spine, topology_commits, spine_errors = _reviewed_epic_spine(
        entry, rows, branch_sha, base, epic, composition_target, branch, refresh_upstream
    )
    errors.extend(spine_errors)
    unsafe_refresh = any(error.startswith("unsafe container refresh") for error in spine_errors)
    accounted: set[str] = set(topology_commits)
    integrated: set[str] = set()

    for row in spine:
        sha = str(row.get("sha") or "")
        short = str(row.get("short") or sha[:8])
        parents = [str(parent) for parent in (row.get("parents") or [])]
        subject = str(row.get("subject") or "")
        if subject.startswith(_REFRESH_PREFIX):
            # Proven refresh SHAs are topology commits; malformed refreshes already have a
            # direct trust-boundary error. Neither form is a direct-child integration.
            continue
        if len(parents) != 2:
            errors.append(
                f"unaccounted direct epic commit {short} {subject!r}; expected a lifecycle "
                "no-ff child integration bubble"
            )
            continue
        match = _INTEGRATION_BUBBLE.fullmatch(subject)
        if not match:
            errors.append(
                f"unaccounted epic merge {short} {subject!r}; expected chore(merge) naming "
                "a direct child integration"
            )
            continue
        kind, name = match.groups()
        members: list[dict]
        if kind == "batch":
            members = _batch_members(name, sha, children)
            if not members:
                errors.append(
                    f"batch bubble {short} names {name!r} but no landed direct child links "
                    "that merge commit"
                )
                continue
        else:
            child = direct.get(name)
            expected_epic = kind == "molecule"
            if child is None:
                errors.append(f"{kind} bubble {short} names non-child {name}")
                continue
            if (str(child.get("issue_type") or "") == "epic") != expected_epic:
                errors.append(f"{kind} bubble {short} has the wrong child type for {name}")
                continue
            members = [child]

        member_ids = {str(member.get("id") or "") for member in members}
        if integrated & member_ids:
            repeated = ", ".join(sorted(integrated & member_ids))
            errors.append(f"direct child integrated more than once: {repeated}")
            continue
        # A reviewed child may itself have absorbed commits which are already part of the exact
        # integration base.  Those commits are outside this epic's review range by definition;
        # require linkage only for the commits this composition actually introduces.
        introduced = (set(worktree.commit_shas(entry, parents[1], parents[0])) | {sha}) & range_shas
        linked = set().union(*(linked_by_child.get(member_id, set()) for member_id in member_ids))
        missing = introduced - linked
        if missing:
            errors.append(
                f"{kind} integration {short} for {', '.join(sorted(member_ids))} has "
                f"{len(missing)} commit(s) not linked to those reviewed direct children"
            )
            continue
        if not all(_landed_child(member) for member in members):
            errors.append(
                f"{kind} integration {short} names a direct child without a landed disposition"
            )
            continue
        integrated.update(member_ids)
        accounted.update(introduced)

    landed = {child_id for child_id, child in direct.items() if _landed_child(child)}
    already_in_base = {
        child_id for child_id, child in direct.items() if _landed_bubble_on_base(entry, child, base)
    }
    repeated_in_base = already_in_base & integrated
    if repeated_in_base:
        errors.append(
            "direct child integrated more than once: " + ", ".join(sorted(repeated_in_base))
        )
    integrated.update(already_in_base)
    missing_integrations = landed - integrated
    if missing_integrations and not unsafe_refresh:
        errors.append(
            "landed direct child missing a reviewed lifecycle integration: "
            + ", ".join(sorted(missing_integrations))
        )
    if topology_commits and not integrated and not unsafe_refresh:
        errors.append("composition wrapper contains no proven landed direct-child integration")

    unaccounted = range_shas - accounted
    if unaccounted and not unsafe_refresh and not any("unaccounted" in error for error in errors):
        examples = [
            f"{row.get('short')} {row.get('subject')}"
            for row in rows
            if row.get("sha") in unaccounted
        ][:4]
        errors.append(
            f"{len(unaccounted)} unaccounted commit(s) outside reviewed direct-child linkage: "
            + "; ".join(examples)
        )
    effective = len(accounted)
    count = len(range_shas)
    if count > effective and not errors:
        errors.append(f"{count} commits exceed the linked epic allowance {effective}")
    provenance = "linked/topology" if topology_commits else "linked"
    basis = (
        f"{effective} {provenance} commit(s) from "
        f"{len(integrated)} reviewed direct-child integration(s)"
    )
    return {
        "kind": "epic-reviewed-topology",
        "configured_max_commits": max_commits,
        "effective_max_commits": effective,
        "direct_children": len(children),
        "integrated_children": len(integrated),
        "basis": basis,
        "valid": not errors,
        "errors": errors,
    }


def plan_from_since(rows: list[dict]) -> dict:
    """`--since` sugar: fold everything after the first commit in `rows` (ref..tip) into it."""
    if not rows:
        return {"groups": []}
    return {"groups": [{"keep": rows[0]["sha"], "fold": [r["sha"] for r in rows[1:]]}]}


def auto_message(keep_row: dict, fold_rows: list[dict]) -> tuple[str, str]:
    """Mode-b digest message: subject = keep's subject; body = `- <folded subject>` bullets
    (fixup!/squash! prefixes stripped, empties dropped)."""
    bullets = [f"- {s}" for s in (_MARKER.sub("", r["subject"]).strip() for r in fold_rows) if s]
    return keep_row["subject"], "\n".join(bullets)


def _digest_date(keep_row: dict, fold_rows: list[dict], g: dict) -> str:
    """The resolved `date_iso` for a group's amend: 'last' ⇒ the max author date across keep +
    folds, an explicit override ⇒ itself, else '' (keep the keep's author date). Pulled out of
    `_digest_message` to shrink its CCN (bh-3oq2.5)."""
    date = g.get("date") or "keep"
    date_iso = ""
    if date == "last":
        date_iso = max((r["date"] for r in [keep_row, *fold_rows]), default="")
    elif date not in ("", "keep"):
        date_iso = date
    return date_iso


def _digest_message(keep_row: dict, fold_rows: list[dict], g: dict) -> tuple[str | None, str]:
    """(message_or_None, date_iso) for a group's amend. message None ⇒ keep the existing message
    (no -m); date_iso '' ⇒ keep the keep's author date."""
    subject = g.get("subject") or keep_row["subject"]
    body = g.get("body")
    if body is None:
        _, body = auto_message(keep_row, fold_rows)
    date_iso = _digest_date(keep_row, fold_rows, g)
    subject_changed = bool(g.get("subject")) and g["subject"] != keep_row["subject"]
    if subject_changed or body:
        return (subject if not body else f"{subject}\n\n{body}"), date_iso
    return None, date_iso


def _amend_line(message: str | None, date_iso: str = "") -> str:
    """An `exec git commit --amend …` rebase-todo line. Multi-line messages are emitted via a
    `printf` command substitution so the exec stays ONE physical todo line (a literal newline
    would split the todo and break the rebase). message None ⇒ --no-edit (date-only amend)."""
    parts = ["git", "commit", "--amend"]
    if message is None:
        parts.append("--no-edit")
    else:
        printf_args = " ".join(shlex.quote(ln) for ln in message.split("\n"))
        parts += ["-m", f"\"$(printf '%s\\n' {printf_args})\""]
    if date_iso:
        parts.append(f"--date={shlex.quote(date_iso)}")
    return "exec " + " ".join(parts)


def build_todo(rows: list[dict], groups: list[dict]) -> list[str]:
    """Rebase todo from resolved groups. Each fold is reordered to sit directly under its keep
    as `fixup`; a message/date override appends an `exec git commit --amend`. Commits in no
    group pass through as `pick`. Contiguous folds = no real reorder = conflict-free."""
    by_sha = {r["sha"]: r for r in rows}
    keep_of = {g["keep"]: g for g in groups}
    fold_set = {fs for g in groups for fs in g["fold"]}
    lines: list[str] = []
    for r in rows:
        sha = r["sha"]
        if sha in fold_set:
            continue  # emitted as a fixup under its keep
        if sha not in keep_of:
            lines.append(f"pick {sha}")
            continue
        g = keep_of[sha]
        lines.append(f"pick {sha}")
        fold_rows = [by_sha[fs] for fs in g["fold"] if fs in by_sha]
        lines += [f"fixup {fr['sha']}" for fr in fold_rows]
        msg, date_iso = _digest_message(by_sha[sha], fold_rows, g)
        if msg is not None or date_iso:
            lines.append(_amend_line(msg, date_iso))
    return lines


def _simulate(rows: list[dict], groups: list[dict]) -> list[str]:
    """The would-be subject list after applying `groups`: folds dropped, keeps (with override
    subjects) and passthroughs in place. Used by --dry-run (no git writes)."""
    fold_set = {fs for g in groups for fs in g["fold"]}
    keep_of = {g["keep"]: g for g in groups}
    result = []
    for r in rows:
        if r["sha"] in fold_set:
            continue
        g = keep_of.get(r["sha"])
        result.append((g.get("subject") if g else None) or r["subject"])
    return result


# ---- lifecycle guard / seam helpers (shared with work_group; formerly work.py privates) -----


def gate_listing(cwd, bead: str = "") -> list[dict] | None:
    """Every gate of the hive, open and resolved, or None when the read fails. A verb that asks
    about several things reads this once and passes it as `rows`; a None passed on makes each
    selector read for itself. A verb about one `bead` names it: the rows then only have to hold
    that bead's gates, which costs far less than the listing (bh-s0g8rw)."""
    routes = bd_cli.routes(cwd)
    if bead:
        return routes.gates_naming(bead, include_resolved=True)
    return routes.listed_gates(include_resolved=True)


def _bead_gates(bead, cwd, include_resolved=False, *, rows=None) -> list[dict]:
    """:func:`read_bead_gates`, with an unreadable list read as no gates: for showing and
    reporting. A guard must not use it — it would pass whatever gate it could not see."""
    return read_bead_gates(bead, cwd, include_resolved, rows=rows) or []


def refuse_unread_gates(subject, outcome: str = "nothing was landed and no bead was changed"):
    """Refuse because `subject`'s gates could not be read (bh-ya4lu5): an open security or review
    gate may be among them."""
    typer.echo(
        f"✗ {subject}: could not read its gates (the gate query and `bd gate list` failed or "
        f"answered nothing readable), so {outcome}; retrying is safe",
        err=True,
    )
    raise typer.Exit(1)


def read_bead_gates(bead, cwd, include_resolved=False, *, rows=None) -> list[dict] | None:
    """All bd gates whose description names `bead`. Identity is DESCRIPTION-based (matches
    `bd gate create --blocks <bead>` at submit), so a dep-less gate — e.g. on an epic, which
    can't carry a blocks edge — is still found. ``None`` when the gates could not be read,
    ``[]`` only when they were read and there is none.
    `--limit 0` defeats bd's default 50-result window, which silently drops older gates
    (bh-pwi2: an open review gate aged out of the window and approve couldn't see it).
    The name match is ANCHORED via `bd.names_bead` — an unanchored substring made `<epic>.1`
    the owner of `<epic>.10`'s gates (bh-1vvdp)."""
    if rows is None:
        gates = bd_cli.routes(cwd).gates_naming(bead, include_resolved=include_resolved)
    else:
        gates = [
            g
            for g in rows
            if include_resolved or (isinstance(g, dict) and str(g.get("status")) == "open")
        ]
    if not isinstance(gates, list):
        return None
    return [g for g in gates if isinstance(g, dict) and bd.names_bead(g.get("description"), bead)]


def review_gates(bead, cwd, *, rows=None) -> tuple[list[dict], list[dict]]:
    """The canonical review-gate selector (bh-c3il): EVERY review gate (`gate_class`) for
    `bead`, split ``(open, resolved)``. Submit
    consults it to reuse/supersede, approve resolves the whole open set, and the flow metrics
    read it — ONE selector, so the verbs can never disagree about which gates count."""
    matches = [
        g
        for g in _bead_gates(bead, cwd, include_resolved=True, rows=rows)
        if gate_class(g) == "review"
    ]
    open_ = [g for g in matches if str(g.get("status")) == "open"]
    resolved = [g for g in matches if str(g.get("status")) != "open"]
    return open_, resolved


def review_sha(bead, cwd) -> str:
    """The revision under review: the newest open review gate's sha, else the newest resolved
    one's, else ``""``. Context for a comment-recorded review event (bh-vx6qni.4), whose
    approve / bounce reason names no sha."""
    from . import work_next

    open_, resolved = review_gates(bead, cwd)
    for gates in (open_, resolved):
        newest = work_next.chronological_rows(gates)
        if newest:
            return review_gate_sha(str(newest[-1].get("description") or ""))
    return ""


def _gate_opened_despite_dep_refusal(bead, sha, cwd) -> bool:
    """True iff `bd gate create` opened the review gate but exited non-zero on the blocking dep.
    bd creates the gate bead BEFORE wiring the dep and refuses blocks edges onto epics ("epics
    can only block other epics", beads 1.1.0), so a molecule submit lands here with the gate
    already open. The review lifecycle matches gates by description (`review_gates` / `approve`),
    never by the dep edge, and an in_progress epic is not scheduler-picked — the missing edge only
    costs `bd ready` exclusion. Matching THIS submit's sha keeps a stale gate from an earlier submit
    from false-positiving."""
    open_review, _resolved = review_gates(bead, cwd)
    return any(_names_revision(g, sha) for g in open_review)


def _names_revision(gate, sha) -> bool:
    return review_gate_sha(str(gate.get("description") or "")).startswith(sha)


def _resolve_stale_review_gates(main, stale: list[dict], sha: str) -> None:
    """Resolve every OPEN review gate in `stale` (open for a DIFFERENT sha than this submit) as
    'superseded by resubmit <sha>' — the self-healing half of `ensure_review_gate`'s idempotency
    (bh-c3il), pulled out to shrink its CCN and isolate the per-gate `bd` subprocess spawn in its
    own named seam (bh-3oq2.5). `bd gate resolve` takes exactly one gate id, so this is still one
    spawn per stale gate — normally 0 or 1 — not a batched call. Raises `typer.Exit(1)` on a bd
    failure, echoing the submit-context error."""
    for old in stale:
        old_id = str(old.get("id") or "")
        res = bd_cli.routes(main).gate_resolve(old_id, reason=f"superseded by resubmit {sha}")
        if res.returncode != 0:
            typer.echo(
                f"✗ failed to resolve superseded review gate {old_id} — not submitted",
                err=True,
            )
            raise typer.Exit(1)
        typer.echo(f"• resolved stale review gate {old_id} (superseded by resubmit {sha})")


def refuse_unsubmittable(
    bead, sha, cwd, gate_type, *, left: str = "nothing was submitted or changed"
) -> list[dict]:
    """Refuse a submit that could not open an honest review gate: one naming no commit, one of a
    type that never counts, or one that cannot see the gates it may have to supersede. Returns
    the gates it read, so the decision is taken on those. `left` says what the refusal leaves."""
    types = _gates().REVIEW_GATE_TYPES
    if not sha:
        why = f"the commit to submit could not be read — {left}"
    elif gate_type not in types:
        why = (
            f"work.review_gate is {gate_type!r}, which would open a gate that never counts as a "
            f"review; set one of {', '.join(types)} — {left}"
        )
    else:
        rows = read_bead_gates(bead, cwd, include_resolved=True)
        if rows is None:
            refuse_unread_gates(bead, left)
        return rows
    typer.echo(f"✗ {bead}: {why}", err=True)
    raise typer.Exit(1)


def ensure_review_gate(main, bead, sha, gate_type, reason="", await_id="", done="") -> bool:
    """Open — or reuse / supersede — the review gate for `bead` at `sha`. Returns True iff an
    existing open gate for this EXACT sha was reused (no new gate created). Idempotent (bh-c3il):
    an open review gate of `gate_type` naming `sha` is reused; every other open review gate (a
    different sha or type) is superseded
    (resolved) before exactly ONE fresh gate is created, which also self-heals duplicates left by
    older submits. The shared gate seam for single-bead `submit` and batch `submit_group`, so both
    open the gate identically. `reason` defaults to `bh:review <sha>`; batch submit passes a reason
    naming every member (the sha stays directly after the marker so the gate-marker regex matches).
    `await_id` is the condition an out-of-process gate waits on — the PR number for `gh:pr`
    (bh-srb1r): it is passed as `--await-id` so `bd gate check` can resolve the gate when the PR
    merges, and a same-sha gate is only reused when it already waits on that same id (a gate left
    without one by an older submit is superseded instead, so it can never strand the bead).
    Holds are never touched: `gate_class` tests them before review. Raises `typer.Exit(1)` on a
    bd failure or a `refuse_unsubmittable` refusal, echoing the submit-context error; `done` says
    what the submit had already done by then."""
    left = "no review gate was opened or closed and the bead was not marked submitted"
    rows = refuse_unsubmittable(
        bead, sha, main, gate_type, left=f"{left}; {done}" if done else left
    )
    reason = reason or f"bh:review {sha}"
    open_review, _resolved = review_gates(bead, main, rows=rows)

    def _current(g) -> bool:
        if not _names_revision(g, sha) or str(g.get("await_type") or "human") != gate_type:
            return False
        return not await_id or str(g.get("await_id") or "") == await_id

    reuse = [g for g in open_review if _current(g)]
    stale = [g for g in open_review if not _current(g)]
    _resolve_stale_review_gates(main, stale, sha)
    if reuse:
        typer.echo(f"• review gate {reuse[0].get('id')} already open for {sha} — reusing it")
        return True
    g = bd_cli.routes(main).gate_create(bead, gate_type, reason, await_id=await_id)
    if g.returncode != 0 and not _gate_opened_despite_dep_refusal(bead, sha, main):
        # Honest about what was written (bh-vx6qni.4): only the superseded gates, if any.
        superseded = ", ".join(str(g.get("id") or "?") for g in stale)
        written = f"; superseded review gate(s) {superseded} stay resolved" if stale else ""
        typer.echo(f"✗ failed to open review gate — not submitted{written}", err=True)
        raise typer.Exit(1)
    if g.returncode != 0:
        typer.echo(
            "· review gate opened without a blocking dep (bd refuses blocks edges onto epics)"
        )
    return False


def _gate_kind(gate) -> str:
    """'review' | 'security' | 'release-hold' | 'intake-hold' | 'kickoff' | 'other': the shared
    classifier's answer (`gate_class`), with the two kinds no refusal line or show row words
    differently (a PR landing gate, a publication gate) folded into 'other'."""
    kind = gate_class(gate)
    return "other" if kind in ("pr-merge", "publish") else kind


def _gate_reason(gate) -> str:
    """The `reason: …` tail of a gate description (first line, trimmed) — enough for a human
    to identify an unclassified gate in a refusal message."""
    desc = str(gate.get("description") or "")
    idx = desc.lower().find("reason: ")
    snippet = desc[idx + len("reason: ") :] if idx >= 0 else desc
    first = snippet.strip().splitlines()[0] if snippet.strip() else ""
    return first[:60]


def gate_rows(bead, cwd) -> list[dict]:
    """Every gate touching `bead` — open AND resolved — as ``{id, kind, status, reason}`` rows,
    open ones first (stable within each group). Kind comes from the canonical classifier
    (`_gate_kind`, bh-c3il); an unclassified gate surfaces as ``ad-hoc``. This is the at-a-glance
    gate view `work show` renders and the show payload exposes (bh-i371). Empty list on a bd
    read failure."""
    rows = [
        {
            "id": str(g.get("id") or "?"),
            "kind": "ad-hoc" if (kind := _gate_kind(g)) == "other" else kind,
            "status": "open" if str(g.get("status")) == "open" else "resolved",
            "reason": _gate_reason(g),
        }
        for g in _bead_gates(bead, cwd, include_resolved=True)
    ]
    return sorted(rows, key=lambda r: r["status"] != "open")  # stable: open first, order kept


@contextlib.contextmanager
def gates_read_ahead(bead, main):
    """Start the gate query :func:`gate_rows` makes, so the block's other reads overlap it
    (bh-1a2rcn). Only against a shared server, where two ``bd`` reads at once are ordinary: an
    embedded store admits one process, and a forwarded checkout may move its forward before a
    read, which two reads must not do at once. Elsewhere the query runs where it always did."""
    importlib.import_module("beadhive.guard")  # the engine's imports, before the thread starts
    forward = importlib.import_module("beadhive.hive_forward")
    args = importlib.import_module("beadhive_bd_cli.gates").query_args(str(bead), True)
    shared = store_locator.dolt_mode(main) == "server" and forward.read_marker(main) is None
    if args is None or not shared:
        yield
        return
    with bd.reading_ahead(args, main):
        yield


#: The epic a kickoff gate's reason names (`kickoff <epic>`); the gate blocks a root, not the epic.
_KICKOFF_EPIC = re.compile(r"^kickoff ([\w-]+(?:\.[\w-]+)*)")


#: The bead an ``bd gate create --blocks`` gate blocks, from the header bd writes.
_BLOCKED = re.compile(r"\A[^\n]* blocking ([\w.-]+)\n")


def is_own_pr_merge_gate(gate) -> bool:
    """True for the gate a `landing: pr` merge opened itself, which its re-run gets past. Its
    type and its whole reason must match: other wording that mentions ``pr-merge`` is someone
    else's gate and blocks."""
    return gate_class(gate) == "pr-merge"


def _bd_line(rest: str) -> str:
    return f"`BH_BD_PASS_ENABLED=1 {config.BINARY_ALIAS} bd {rest}`"


def _blocked_by(g: dict, bead) -> str:
    """The bead gate `g` blocks, which is not always the one its text was found by."""
    found = _BLOCKED.match(str(g.get("description") or ""))
    return found[1] if found else str(bead)


def _review_way_out(g: dict, bead) -> str:
    waits = str(g.get("await_type") or "human")
    if waits == "human":
        return f"not approved yet — `{config.BINARY_ALIAS} work approve {bead}`"
    if waits == "gh:pr":
        return f"waits on its PR — once merged, `{config.BINARY_ALIAS} work land {bead}`"
    return f"waits on a {waits} condition — once met, {_bd_line('gate check')}"


def report_open_gates(bead, cwd) -> None:
    """Name, in one line, the gates still open on a bead that was just closed because its code
    had already landed. A report only: it never refuses and never changes the exit code."""
    try:
        gates = read_bead_gates(bead, cwd)
    except Exception:  # noqa: BLE001 - the close is done; a failed report must not fail the verb
        gates = None
    if gates is None:
        typer.echo(f"⚠ {bead} is closed; its gates could not be read", err=True)
        return
    named = [
        f"{g.get('id', '?')} ({_gate_kind(g)}: {_gate_reason(g)})"
        for g in gates
        if str(g.get("status")) == "open"
    ]
    if named:
        typer.echo(f"⚠ {bead} is closed with open gate(s): {', '.join(named)}", err=True)


def _append_gate_line(g: dict, bead, lines: list[str]) -> None:
    """Append one classified refusal line for open gate `g` onto `lines` — the per-gate
    kind/wording tail of `open_gate_lines`'s loop, pulled out to shrink its CCN (bh-3oq2.5)."""
    gid = str(g.get("id") or "?")
    kind = _gate_kind(g)
    if kind == "review":
        lines.append(f"  - review gate {gid}: {_review_way_out(g, bead)}")
    elif kind == "security":
        lines.append(
            f"  - security gate {gid}: needs a warden — "
            f"`{config.BINARY_ALIAS} work approve {bead} --as warden/<name>`"
        )
    elif kind == "release-hold":
        lines.append(
            f"  - release-hold gate {gid}: needs a releaser — "
            f"`{config.BINARY_ALIAS} work approve {bead} --as releaser/<name>`"
        )
    elif kind == "intake-hold":
        lines.append(
            f"  - intake-hold gate {gid}: held report — no seat approves it; "
            "only the intake module's close resolves it: if the report is to be turned down, "
            f"`{config.BINARY_ALIAS} work reject {_blocked_by(g, bead)} --reason <why>`"
        )
    elif kind == "kickoff" and (epic := _KICKOFF_EPIC.search(_gate_reason(g))):
        lines.append(
            f"  - kickoff gate {gid}: kickoff not approved — "
            f"`{config.BINARY_ALIAS} plan approve {epic[1]}`"
        )
    else:
        lines.append(f"  - {kind} gate {gid}: {_gate_reason(g)} — {_by_hand(g, gid)}")


def _by_hand(g: dict, gid: str) -> str:
    """How a gate no verb closes is cleared, and why one that reads like a gate of bh's is not
    one."""
    read = f"read it ({_bd_line(f'show {gid}')})"
    resolve = _bd_line(f"gate resolve {gid}")
    described = str(g.get("description") or "")
    if _gates().unmarked_security(described, str(g.get("reason") or "")):
        # Meant as a security gate but not marked as one, so no seat's approve finds it.
        # No ready-to-paste command: whoever meets this line is rarely the warden.
        return (
            "looks like a security gate but lacks the `security:` marker, so no `work approve` "
            f"closes it — a warden {read} and then closes it by hand through `bd`'s gate commands"
        )
    way = f"{read}; once what it waits for is done, {resolve}"
    if _gates().reads_like_review(described):
        way = (
            "not a review gate (its reason is not exactly what `work submit` writes), so no "
            f"`work approve` closes it — {way}"
        )
    return way


def open_gate_lines(bead, cwd, own_pr_merge=False, *, rows=None) -> list[str]:
    """One refusal line per OPEN gate blocking `bead`, classified by kind, so the merger sees
    WHY the merge is blocked and who clears it: review (not approved — `work approve`),
    security (needs a warden), anything else by id + reason snippet. Empty when nothing blocks.
    Deliberately BROAD — ANY open gate counts, not just review: that breadth is what lets the
    warden's `security:*` gate block the merge in parallel with review (do not narrow it).
    `own_pr_merge` is the one explicit opt-out, for the caller that owns and re-drives the pr
    landing: that path's own gate (`is_own_pr_merge_gate`) must not block its idempotent
    re-run."""
    gates = read_bead_gates(bead, cwd, rows=rows)
    if gates is None:
        refuse_unread_gates(bead)
    lines = []
    for g in gates:
        if str(g.get("status")) != "open":
            continue
        if own_pr_merge and is_own_pr_merge_gate(g):
            continue
        _append_gate_line(g, bead, lines)
    return lines


def _guard_open(data, bead):
    if data is None:
        typer.echo(f"✗ no such bead: {bead}", err=True)
        raise typer.Exit(1)
    if str(data.get("status", "")) == "closed":
        typer.echo(f"✗ bead {bead} is closed", err=True)
        raise typer.Exit(1)


def _guard_not_held_report(bead, cwd, *, verb="claimed"):
    """Refuse a bead that carries an open `intake-hold:` gate: a bound external report is never
    work (external-intake-module-adr.md section 7). Defence in depth behind the gate itself, which
    keeps the bead out of `bd ready`, and behind the seat policy, which lets no seat resolve it:
    a direct `bh work claim <report>` must still say why it will not take it. One gate read, and
    silent for every bead without a hold (so every bead of a hive that never imported one)."""
    from . import guard  # lazy: keep this module's import surface minimal

    gates = read_bead_gates(bead, cwd)
    if gates is None:
        refuse_unread_gates(bead, f"nothing was {verb} or changed")
    holds = [g for g in gates if str(g.get("status")) == "open" and guard.is_intake_hold_gate(g)]
    if not holds:
        return
    typer.echo(
        f"✗ {bead} is an external report held by {holds[0].get('id', '?')} "
        f"({guard.INTAKE_HOLD_GATE_MARKER}) — a report is never work and cannot be {verb}.\n"
        f"  Triage it instead (`{config.BINARY_ALIAS} work intake`, accept or reject); "
        "the work it asks for is a separate bead.",
        err=True,
    )
    raise typer.Exit(1)


def _guard_not_other(data, actor, bead):
    """Refuse if assigned to a *different* actor — `bd --claim` would otherwise steal it."""
    cur = str(data.get("assignee") or "")
    if cur and cur != actor:
        typer.echo(f"✗ bead {bead} assigned to {cur} (not {actor}) — refusing to steal", err=True)
        raise typer.Exit(1)


def _guard_holds_claim(data, actor, bead):
    """Refuse unless *actor* currently holds the claim. Stricter than `_guard_not_other`:
    an abandoned (assignee None) or reassigned bead is refused, not silently adopted — so a
    submit from an agent whose claim was released can't open a review gate on an unowned bead."""
    cur = str(data.get("assignee") or "")
    if cur != actor:
        held = f"held by {cur}" if cur else "not currently claimed"
        typer.echo(
            f"✗ bead {bead} is {held} — {actor} no longer holds the claim; "
            "not submitting (re-claim it first)",
            err=True,
        )
        raise typer.Exit(1)


def open_blockers(data) -> list[str]:
    """Ids of the open ``blocks`` dependencies in a `bd show` payload (`dependencies[]` rows carry
    the blocker's own `status` and a `dependency_type`). `parent-child` and every other edge kind
    never count, nor does a closed blocker (a resolved gate included)."""
    out = []
    for dep in (data or {}).get("dependencies") or []:
        if not isinstance(dep, dict) or str(dep.get("dependency_type") or "") != "blocks":
            continue
        if str(dep.get("status") or "") != "closed":
            out.append(str(dep.get("id") or "?"))
    return out


def close_merged_outcome(bead, main, reason, data=None) -> tuple[bool, list[str]]:
    """:func:`close_merged` plus WHY it did not close: ``(closed, open_blockers)``. A non-empty
    blocker list means the bead was deliberately KEPT OPEN (merged-but-open): bd refuses to close
    past an open ``blocks`` dependency and bh never answers that with ``--force``. A note naming
    the blockers is written on the bead; the caller reports it. ``(False, [])`` is a genuine
    close failure."""
    fresh = bd.show(bead, main)
    if fresh is None:
        fresh = data
    blockers = open_blockers(fresh)
    if blockers:
        try:
            bd_cli.routes(main).issue_note(
                bead,
                f"merged but kept open: blocked by open {', '.join(blockers)} "
                f"({reason}); re-run the merge/finish verb once they close",
            )
        except Exception:  # noqa: BLE001 - the output line still names the blockers
            pass
        return False, blockers
    return close_merged(bead, main, reason, data=fresh), []


def kept_open_line(bead, blockers) -> str:
    """The one-line account of a merged-but-kept-open bead (the blocker names are load-bearing)."""
    return (
        f"⚠ {bead} is merged but KEPT OPEN: blocked by open {', '.join(blockers)} "
        "(bd refuses to close past an open blocker; bh does not --force it). "
        "Re-run the same merge/finish once the blocker closes."
    )


def close_merged(bead, main, reason, data=None) -> bool:
    """Close `bead` after a successful merge/land — AS THE BEAD'S ASSIGNEE, not as the merging
    actor (bh-r8el). In the normal dispatcher/merger flow the seat that did the work
    (`dev/<name>`) is never the same identity as the human/agent performing the merge, so `bd
    close`'s own assignee-vs-actor guard ("cannot close: assignee is X, actor is Y") refuses by
    construction — not a genuine authorization conflict, just the wrong actor asking on the
    assignee's behalf. Retries once as the resolved assignee before ever reaching for `--force`
    (`bd close --force` was the manual workaround every merge needed; this makes the common
    case not need it at all — the fallback stays for the genuine edge case: no assignee to
    close as, or the assignee-scoped attempt still fails for some other reason, e.g. a pinned
    bead). `--force` is never used to close past an open ``blocks`` dependency (bh-4scqlp): a
    bead with one stays open and this returns False — use :func:`close_merged_outcome` to tell
    that apart from a close failure. `data` reuses an already-fetched `bd show` payload; omit it
    to fetch it here. Returns whether the bead is actually closed — callers must report exactly
    this outcome and never assume success (bh-3nuo)."""
    if data is None:
        data = bd.show(bead, main)
    if open_blockers(data):
        return False
    assignee = str((data or {}).get("assignee") or "").strip()
    if assignee:
        res = bd_cli.routes(main).issue_close(bead, reason=reason, actor=assignee)
        if res.returncode == 0:
            return True
    return bd_cli.routes(main).issue_close(bead, reason=reason, force=True).returncode == 0


def record_merge_conflict(entry, branch, base, main, bead_ids, action) -> str:
    """The conflicted-path list of :func:`record_merge_conflict_outcome` (callers whose message
    does not depend on whether the bounce was recorded)."""
    return record_merge_conflict_outcome(entry, branch, base, main, bead_ids, action)[0]


def bounce_text(bead_ids, bounced, dest="review=changes-requested") -> str:
    """The merge message's account of the bounce: it says "bounced" only when the state write
    landed; otherwise it says the bead is still approved and names the by-hand verb."""
    ids = ", ".join(bead_ids)
    if bounced:
        return f"bounced {ids} to {dest}"
    return (
        f"could not record the bounce, so {ids} is still approved "
        f"(run `{config.BINARY_ALIAS} work bounce {bead_ids[0]}`)"
    )


def record_merge_conflict_outcome(entry, branch, base, main, bead_ids, action) -> tuple[str, bool]:
    """Escalate a merge conflict to RECORDED, ROUTABLE bd state instead of leaving the outcome
    as only an agent's printed transcript (bh-2p6w): the merger seat has no write authority to
    hand-resolve a conflict (`docs/design/roles-rbac-matrix.md` — merger is "not implement"),
    so a genuine conflict must always come back to a developer, and the escalation needs to be
    state a dispatcher can find and act on — not prose only the merger's own terminal saw.
    Probes the conflicted paths (`merge_conflict_paths` is diagnostic-only and always leaves the
    clone clean, so this is safe to call after the real merge already aborted), then appends a
    note and bounces every id in `bead_ids` to `review=changes-requested` with the paths and a
    concrete resume instruction baked into the reason. Best-effort: a note/state write failure
    here must never mask (or replace) the merge failure the caller is already raising. Returns
    ``(conflicted-path list, every bounce recorded)`` for the caller's own error message."""
    paths, _out = worktree.merge_conflict_paths(entry, branch, base)
    where = ", ".join(paths) if paths else "unresolved (see merge output above)"
    reason = f"{action} conflict onto {base} — resolve: {where}"
    bounced = True
    for bead in bead_ids:
        routes = bd_cli.routes(main)
        routes.issue_note(bead, f"{action} conflict: rebase onto {base} and resolve — {where}")
        bounced = bounce_review_state(main, bead, reason) and bounced
    return where, bounced


def bounce_review_state(main, bead, reason, actor="") -> bool:
    """Record `review=changes-requested` on a bead a merge just bounced, through the state port
    (`bd_cli.state_operations`) so a non-writer frame under `open` + shared records it as a
    label swap + comment instead of a refused `bd set-state` child create (bh-vx6qni.7). The
    writer and every other policy keep `bd set-state`. Best-effort by contract: a failed write
    never raises (the caller is already raising the merge failure) but prints a loud `⚠` line
    saying the bead is STILL approved and must be bounced by hand. Returns whether it recorded."""
    try:
        # The writer's `bd set-state` keeps its pre-bh-vx6qni.7 argv (no `--actor`); only the
        # comment-event route stamps the resolved actor on the label swap and comment.
        as_comment = importlib.import_module("beadhive.write_policy").records_state_as_comment(main)
        bd_cli.state_operations(main).set_state(
            bead,
            "review",
            "changes-requested",
            reason=reason,
            actor=actor or (identity.resolve_actor() if as_comment else ""),
        )
    except Exception as exc:  # noqa: BLE001 - never mask the merge failure the caller raises
        typer.echo(
            f"⚠ could not record review=changes-requested on {bead} ({exc}) — it is STILL "
            f"marked approved; bounce it by hand: `{config.BINARY_ALIAS} work bounce {bead}`",
            err=True,
        )
        return False
    return True


def _history_ok(count, subjects, limit):
    """(ok, message) for submit's 'small set of conventional digests' guard."""
    if count < 0:
        return False, "cannot compare against the integration branch (is it present locally?)"
    if count == 0:
        return False, "no commits over the integration branch — nothing to submit"
    if count > limit:
        return False, (
            f"{count} commits over base (> {limit}) — self-refine into a few conventional "
            "digests before submitting"
        )
    bad = [s for s in subjects if not _CONVENTIONAL.match(s)]
    if bad:
        return False, "non-conventional commit subjects:\n  " + "\n  ".join(bad)
    return True, ""


#: The only `%G?` verdict the enforce-signing gate accepts: a good signature made by a key that
#: is in `allowed_signers`. Everything else — `U` (good but untrusted key), `B`, `X`, `Y`, `R`,
#: `E`, `N` — is a refusal, because each of them means bh cannot say who made the commit.
TRUSTED_SIGNATURE = "G"

#: What each `%G?` character means, for the refusal message. The operator has to be able to tell
#: "you never signed this" from "you signed it with a key nobody trusts yet" — those have
#: completely different fixes, and collapsing them into "unsigned" sends people the wrong way.
_SIGNATURE_MEANING = {
    "G": "good, trusted",
    "B": "BAD signature",
    "U": "signed, but the key is not in allowed_signers",
    "X": "good but EXPIRED signature",
    "Y": "good, made by an expired key",
    "R": "good, made by a REVOKED key",
    "E": "signature could not be checked",
    "N": "no signature (or no allowed_signers file to check it against)",
}


def _signing_ok(rows, branch, base):
    """(ok, message) for the merge-time enforce-signing gate — `rows` is
    :func:`beadhive.worktree.signature_status`'s `(sha, %G?, subject)` list for the whole merge
    range, NOT just the tip. Pure: the caller decides whether the gate is even on.

    Refuses LOUDLY and by name. A branch whose commits predate `work.enforce_signing` being
    turned on is refused exactly like any other — there is deliberately no date or ancestry
    grandfathering, because a commit's date is trivially rewritable and an exemption keyed off
    it would let precisely the unsigned commits this gate exists to stop onto the integration
    branch, unauditably. The message therefore names both ways out (re-sign, or turn the flag
    back off) rather than pretending it is a bug."""
    if not rows:
        return False, (
            f"cannot read signatures for {base}..{branch} — refusing to merge under "
            "work.enforce_signing rather than assume the range is signed"
        )
    offenders = [r for r in rows if r[1] != TRUSTED_SIGNATURE]
    if not offenders:
        return True, ""
    lines = [
        f"  {sha}  [{status}] {_SIGNATURE_MEANING.get(status, 'unknown verdict')}  {subject}"
        for sha, status, subject in offenders
    ]
    return False, (
        f"work.enforce_signing is ON and {len(offenders)} of {len(rows)} commit(s) in "
        f"{base}..{branch} are not verifiably signed:\n" + "\n".join(lines) + "\n"
        "  Every commit in the range must verify as G (good + key listed in allowed_signers).\n"
        "  There is no grandfathering for commits made before the flag was turned on: either\n"
        "  re-sign them (`git rebase --exec 'git commit --amend --no-edit -S' " + base + "`)\n"
        "  or set work.enforce_signing: false. If these commits ARE signed, this host has no\n"
        "  usable gpg.ssh.allowedsignersfile — run `bh host identity`."
    )


def parent_epic(bead, main, data=None) -> str:
    """The epic whose container a child dispatches into, or '' for a bead with no parent.

    Resolved from the bd parent-child link first (`bd show` -> `parent`): `bh plan file` molecules
    carry hash ids (`bh-ab12c`) whose only link to their epic is that field. A bead the link does
    not answer for falls back to the dotted-id convention (`<epic>.<n>` -> `<epic>`), so dotted
    children keep working when bd omits or cannot read the parent (bh-bd8hq). Pass `data` (an
    already-fetched `bd show` object) to skip the extra read."""
    if data is None:
        data = bd.show(bead, main)
    parent = str((data or {}).get("parent") or "").strip()
    if parent:
        return parent
    stem, sep, _ = bead.rpartition(".")
    return stem if sep else ""


def ensure_container(cfg, hive, epic, main) -> None:
    """Lazily open the epic's container branch (the coordinator seat `wt/bead/epic/<epic>`) and
    refresh it from its integration base, so a child worktree (or a collapsed batch) forks off the
    container, not `main`. Gated on the epic being `kickoff=approved` (a never-kicked-off epic keeps
    the fork-off-main behavior). Idempotent via `worktree.ensure`. Shared by per-bead claim/assign
    (via the parent-resolving wrapper `_maybe_open_molecule`) and the collapsed/group claim paths —
    but it does NOT claim the epic or stamp dispatcher identity; that stays `start`'s job
    (bh-n5z3.2). A refresh that cannot apply warns and dispatch proceeds from the stale base."""
    if bd.state(epic, "kickoff", main) != "approved":
        return
    refresh_epic_container(cfg, hive, epic, action="dispatch into the container")


def refresh_epic_container(cfg, hive, epic, *, action: str, warn: bool = True):
    """Open/re-attach `epic`'s container seat, guard its refresh history and refresh it.

    The ONE lifecycle refresh path: `ensure_container` (assign/claim, warn-and-proceed) and the
    explicit `bh work refresh` verb (bh-d7bncq, `warn=False`, refuses on anything but a clean
    refresh) both run it. Returns `(entry, container, upstream, outcome)` where `outcome` is the
    :class:`worktree.ContainerRefresh`; an unsafe hand-made refresh already on the spine refuses
    (exit 1) through :func:`guard_container_refresh` before anything is merged."""
    entry, _seat, container = worktree.ensure(cfg, hive, bead=epic, kind="epic")
    integration = config.integration_branch(cfg, entry)
    upstream = worktree.integration_base(entry, epic, integration)
    # Shared integration (bh-fk2xdd): a top-level container refreshes from the freshly fetched
    # origin tip, not a stale local main; the lifecycle subject still names `upstream`.
    source = (
        worktree.shared_remote_ref(cfg, entry)
        if upstream == integration and worktree.shared_integration_active(cfg, entry)
        else ""
    )
    guard_container_refresh(entry, container, integration, action=action)
    outcome = worktree.refresh_container(entry, container, upstream, source, warn=warn)
    return entry, container, upstream, outcome


def spine_refresh_hint(epic: str, errors: list[str]) -> str:
    """The next step an epic's submit/finish refusal names when its first-parent spine leaves the
    review range (bh-d7bncq): an un-refreshed container whose refresh conflicted and whose base
    a reviewed reconcile child absorbed instead. Empty for every other refusal."""
    if not any(SPINE_LEAVES_RANGE in error for error in errors):
        return ""
    return (
        f"\n  Next step: run `{config.BINARY_ALIAS} work refresh {epic}` to record the lifecycle "
        "container refresh the spine lacks (if it conflicts, land a reviewed reconcile child "
        "first)."
    )


def refresh_spine_verdict(entry, container: str, upstream: str, merge_ref: str):
    """Whether finish's first-parent spine audit accepts an up-to-date `container` (bh-d7bncq).

    Returns `("current", [])` when :func:`_first_parent_spine_with_refreshes` accepts it as is;
    `("absorbed", errors)` for the bh-aeyuyi shape — the container already contains `merge_ref`'s
    tip only through a child's merge, so its spine dips below the merge base to an
    upstream-ancestral fork point with no refresh bubble to justify it, and one canonical
    refresh bubble is exactly what finish lacks; else `("broken", errors)` — the spine is wrong
    in a way no refresh can repair."""
    base = worktree.base_of(entry, container, merge_ref)
    branch_sha = worktree._branch_sha(entry, container)
    if not base or not branch_sha:
        return "broken", [f"cannot resolve {container} against {merge_ref}"]
    rows = worktree.commit_rows(entry, base, container)
    _spine, _proven, errors = _first_parent_spine_with_refreshes(
        entry, rows, branch_sha, base, container, upstream
    )
    if not errors:
        return "current", []
    if any(error.startswith("unsafe container refresh") for error in errors):
        return "broken", errors
    _permissive, permissive_errors = _first_parent_spine(
        rows,
        branch_sha,
        base,
        ancestor_boundary=lambda boundary: _is_upstream_ancestral(entry, boundary, upstream),
    )
    return ("broken" if permissive_errors else "absorbed"), errors


def _stamp(cfg, entry, target, actor):
    """Stamp agent identity + signing into the worktree, unless supervised (inherit human)."""
    prof = config.work_identity(cfg, entry, actor)
    if prof["mode"] == "supervised":
        return
    identity.stamp(
        target,
        name=actor or prof["name"] or "",
        email=prof["email"] or "",
        signing_key=prof["signing_key"] or "",
        sign=prof["sign"],
    )
