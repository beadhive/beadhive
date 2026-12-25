"""Git history, rewrite, and landing operations for managed worktrees.

The public compatibility surface stays in :mod:`beadhive.worktree`; implementations live
here and resolve patchable collaborators through that facade.
"""

from __future__ import annotations

import os
import re
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path

import typer

from . import (  # noqa: F401 - ghpr is a compatibility patch seam
    ghpr,
    git_linkage,
    registry,
    worktree_state_adapters,
)
from .config_consumer_ports import work_settings as config
from .run import retry_on_index_lock

UPSTREAM_REMOTE = "upstream"
BEAD_KINDS = ("epic", "issue")
_BEAD_PREFIX = "wt/bead/"
_ROW_RS = "\x1e"
_ROW_FS = "\x1f"
_ROW_FMT = _ROW_RS + _ROW_FS.join(["%H", "%h", "%P", "%an", "%ae", "%ad", "%G?", "%GS", "%s"])
_SAFETY_REF_RE = re.compile(
    r"^(?P<branch>wt/.+)\."
    r"(?P<label>refine|premerge)-"
    r"(?P<session>\d{8}T\d{6}Z(?:-[0-9A-Za-z]+)?)$"
)
_CANONICAL_BEAD_BRANCH_RE = re.compile(r"^wt/bead/(?:epic|issue)/(?P<bead>.+)$")


@dataclass(frozen=True)
class SafetyRef:
    """One exact, bh-owned recovery ref for a history-rewriting operation."""

    name: str
    branch: str
    bead_id: str
    label: str
    session: str
    sha: str


def _facade():
    from . import worktree

    return worktree


def _call_facade(name, *args, **kwargs):
    return getattr(_facade(), name)(*args, **kwargs)


def _run_git(*args, **kwargs):
    return _call_facade("_run_git", *args, **kwargs)


def history(*args, **kwargs):
    return _call_facade("history", *args, **kwargs)


def signature_status(*args, **kwargs):
    return _call_facade("signature_status", *args, **kwargs)


def commit_messages(*args, **kwargs):
    return _call_facade("commit_messages", *args, **kwargs)


def commit_shas(*args, **kwargs):
    return _call_facade("commit_shas", *args, **kwargs)


def push_branch(*args, **kwargs):
    return _call_facade("push_branch", *args, **kwargs)


def is_clean(*args, **kwargs):
    return _call_facade("is_clean", *args, **kwargs)


def dirty_paths(*args, **kwargs):
    return _call_facade("dirty_paths", *args, **kwargs)


def current_branch(*args, **kwargs):
    return _call_facade("current_branch", *args, **kwargs)


def head_sha(*args, **kwargs):
    return _call_facade("head_sha", *args, **kwargs)


def head_full_sha(*args, **kwargs):
    return _call_facade("head_full_sha", *args, **kwargs)


def base_of(*args, **kwargs):
    return _call_facade("base_of", *args, **kwargs)


def commit_rows(*args, **kwargs):
    return _call_facade("commit_rows", *args, **kwargs)


def backup_branch(*args, **kwargs):
    return _call_facade("backup_branch", *args, **kwargs)


def parse_safety_ref(*args, **kwargs):
    return _call_facade("parse_safety_ref", *args, **kwargs)


def safety_refs(*args, **kwargs):
    return _call_facade("safety_refs", *args, **kwargs)


def delete_safety_refs(*args, **kwargs):
    return _call_facade("delete_safety_refs", *args, **kwargs)


def _rebase_env(*args, **kwargs):
    return _call_facade("_rebase_env", *args, **kwargs)


def rebase_squash(*args, **kwargs):
    return _call_facade("rebase_squash", *args, **kwargs)


def rebase_autosquash(*args, **kwargs):
    return _call_facade("rebase_autosquash", *args, **kwargs)


def rebase_onto(*args, **kwargs):
    return _call_facade("rebase_onto", *args, **kwargs)


def rebase_abort(*args, **kwargs):
    return _call_facade("rebase_abort", *args, **kwargs)


def reset_hard(*args, **kwargs):
    return _call_facade("reset_hard", *args, **kwargs)


def safe_to_rewrite(*args, **kwargs):
    return _call_facade("safe_to_rewrite", *args, **kwargs)


def same_tree(*args, **kwargs):
    return _call_facade("same_tree", *args, **kwargs)


def is_merged(*args, **kwargs):
    return _call_facade("is_merged", *args, **kwargs)


def on_first_parent_chain(*args, **kwargs):
    return _call_facade("on_first_parent_chain", *args, **kwargs)


def landed_via_merge(*args, **kwargs):
    return _call_facade("landed_via_merge", *args, **kwargs)


def _all_cherry_landed(*args, **kwargs):
    return _call_facade("_all_cherry_landed", *args, **kwargs)


def unlanded_reason(*args, **kwargs):
    return _call_facade("unlanded_reason", *args, **kwargs)


def bead_and_parent(*args, **kwargs):
    return _call_facade("bead_and_parent", *args, **kwargs)


def diff_range(*args, **kwargs):
    return _call_facade("diff_range", *args, **kwargs)


def log_range(*args, **kwargs):
    return _call_facade("log_range", *args, **kwargs)


def _ref_sha(*args, **kwargs):
    return _call_facade("_ref_sha", *args, **kwargs)


def _leaf(*args, **kwargs):
    return _call_facade("_leaf", *args, **kwargs)


def _bead_id_from_branch(*args, **kwargs):
    return _call_facade("_bead_id_from_branch", *args, **kwargs)


def _branch_exists(*args, **kwargs):
    return _call_facade("_branch_exists", *args, **kwargs)


def integration_base(*args, **kwargs):
    return _call_facade("integration_base", *args, **kwargs)


def run(*args, **kwargs):
    return _call_facade("run", *args, **kwargs)


def impl__run_git(args, **kw):
    """Run git with ambient GIT_DIR / GIT_INDEX_FILE / GIT_WORK_TREE scrubbed, so our explicit
    `-C <repo>` always wins (those env vars override -C, and a git hook exports them — without
    this, `ws wt …` invoked inside a hook would operate on the wrong repo).

    Every worktree mutation (worktree add/remove, branch -d, reset --hard, push, rebase) funnels
    through here, so this is also where the ``.git/index.lock`` retry is generalized (bh-i6o7): a
    detached ``git maintenance run --auto`` spawned by an earlier commit can transiently hold the
    index, and a mutation racing it must retry, not fail. ``run`` is passed to the retry so the
    per-module subprocess seam tests fake stays intact."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return retry_on_index_lock(run, args, env=env, **kw)


def impl_history(entry, branch, base, first_parent=False):
    """(count, [subjects]) for commits on `branch` not reachable from `base`.
    (-1, []) when the range can't be computed (e.g. base missing).

    ``first_parent=True`` (bh-sl7w0, the leaf history budget): a refresh merge of the
    integration branch brings upstream's already-reviewed commits in via the second parent.
    Those are not the child's own history, so they count neither against ``max_commits`` nor
    the conventional-subject check. The merge commit itself sits on the first-parent line and
    is still counted and subject-checked."""
    main = registry.hive_dir(entry)
    rng = f"{base}..{branch}"
    fp = ["--first-parent"] if first_parent else []
    cres = _run_git(
        ["git", "-C", str(main), "rev-list", *fp, "--count", rng],
        check=False,
        capture=True,
    )
    if cres.returncode != 0:
        return -1, []
    count = int((cres.stdout or "0").strip() or "0")
    lres = _run_git(
        ["git", "-C", str(main), "log", *fp, "--format=%s", rng],
        check=False,
        capture=True,
    )
    subjects = [s for s in (lres.stdout or "").splitlines() if s.strip()]
    return count, subjects


def impl_signature_status(entry, branch, base) -> list[tuple[str, str, str]]:
    """`(short_sha, status, subject)` for EVERY commit on `branch` not reachable from `base`,
    newest first — the merge gate's input (bh-ijd4).

    `status` is git's own `%G?` verdict, one character per commit, in ONE call rather than a
    `git verify-commit` per commit: `G` good+trusted, `U` good but the key is not in
    `allowed_signers`, `B` bad, `X`/`Y`/`R` expired/expired-key/revoked, `E` uncheckable, `N`
    none. Only `G` means a signature bh can actually stand behind — and note a *correctly
    signed* commit still reports `N` when `gpg.ssh.allowedSignersFile` is unset, or `U` when it
    points at a missing file (measured, git 2.54), which is why the gate's config description
    insists on that file being real. `[]` when the range can't be computed, matching
    :func:`history`'s `-1` sentinel — the caller must treat that as a refusal, not as "clean"."""
    main = registry.hive_dir(entry)
    res = _run_git(
        ["git", "-C", str(main), "log", "--format=%h%x00%G?%x00%s", f"{base}..{branch}"],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        return []
    rows = []
    for line in (res.stdout or "").splitlines():
        parts = line.split("\0")
        if len(parts) == 3 and parts[0]:
            rows.append((parts[0], parts[1] or "N", parts[2]))
    return rows


def impl_commit_messages(entry, branch, base) -> list[str]:
    """Full commit messages (`%B` — subject + body) for commits on `branch` not reachable from
    `base`, newest first; [] when the range can't be computed. The subject-only `history()` view
    drops the body, so the submit-time release-hint reconcile (which reads `BREAKING CHANGE:`
    footers) reads messages here. NUL-delimited so multi-line bodies split cleanly."""
    main = registry.hive_dir(entry)
    rng = f"{base}..{branch}"
    res = _run_git(
        ["git", "-C", str(main), "log", "--format=%B%x00", rng], check=False, capture=True
    )
    if res.returncode != 0:
        return []
    return [m.strip() for m in (res.stdout or "").split("\x00") if m.strip()]


def impl_commit_shas(entry, branch, base) -> list[str]:
    """Full 40-char SHAs for every commit on `branch` not reachable from `base`, OLDEST FIRST —
    the order the `git.commits` bead↔commit linkage contract requires
    (docs/design/bead-commit-linkage-contract.md: "append-only, oldest-observed-first"). `[]`
    when the range can't be computed (e.g. base missing), matching `history()`'s failure mode."""
    main = registry.hive_dir(entry)
    rng = f"{base}..{branch}"
    res = _run_git(
        ["git", "-C", str(main), "rev-list", "--reverse", rng], check=False, capture=True
    )
    if res.returncode != 0:
        return []
    return [s for s in (res.stdout or "").splitlines() if s.strip()]


def impl_push_branch(entry, branch, remote="origin") -> int:
    """Push `branch` to `remote` (same name both ends). Returns git's exit code.

    Refuses outright when `remote` is `upstream` — external hives fork-and-PR (`origin` is our
    fork, the only remote we ever own write access to); `upstream` stays pull-only until a
    dedicated PR verb consumes it deliberately."""
    if remote == UPSTREAM_REMOTE:
        typer.echo(
            "✗ refusing to push to 'upstream' — external hives are pull-only; "
            "push to 'origin' (the fork) instead",
            err=True,
        )
        return 1
    main = registry.hive_dir(entry)
    return _run_git(
        ["git", "-C", str(main), "push", remote, f"{branch}:{branch}"], check=False
    ).returncode


def impl_is_clean(target: Path) -> bool:
    """True iff the worktree at `target` has no staged/unstaged/untracked changes."""
    res = _run_git(["git", "-C", str(target), "status", "--porcelain"], check=False, capture=True)
    return res.returncode == 0 and not (res.stdout or "").strip()


def impl_dirty_paths(target: Path) -> list[str]:
    """The ``git status --porcelain`` lines for `target` — what :func:`is_clean` said no to.

    Exists so a refusal can NAME the offending files instead of guessing at them (bh-bj219).
    The merge gate used to advise adding ``.beads/`` to .gitignore; on a repo whose churn was
    ``.beads.gate.lock`` at the REPO ROOT that advice was both wrong (no ``.beads/`` rule
    covers it) and actively harmful (it would also have ignored the tracked
    ``.beads/config.yaml``)."""
    res = _run_git(["git", "-C", str(target), "status", "--porcelain"], check=False, capture=True)
    if res.returncode != 0:
        return []
    return [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]


def impl_current_branch(target: Path) -> str:
    """The checked-out branch name in `target` ('' if detached / on error)."""
    res = _run_git(
        ["git", "-C", str(target), "rev-parse", "--abbrev-ref", "HEAD"], check=False, capture=True
    )
    name = (res.stdout or "").strip() if res.returncode == 0 else ""
    return "" if name == "HEAD" else name


def impl_head_sha(target: Path) -> str:
    """Short HEAD sha in `target` ('' on error)."""
    res = _run_git(
        ["git", "-C", str(target), "rev-parse", "--short", "HEAD"], check=False, capture=True
    )
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def impl_head_full_sha(target: Path) -> str:
    """Full HEAD sha in `target` ('' on error) — the validation-ledger key format (bh-i0p1.4).
    Distinct from `head_sha` above (short, display-only): the ledger's `(sha, cmd_hash)` key is
    always the FULL sha (see `clean_checkout`'s `_branch_sha`), so a caller recording against the
    ledger must use this, not the short form, or the key silently never matches."""
    res = _run_git(["git", "-C", str(target), "rev-parse", "HEAD"], check=False, capture=True)
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def impl_base_of(entry, branch, integration) -> str:
    """The fork point `git merge-base <integration> <branch>` — base..branch is the bead's
    local history. '' if it can't be computed (e.g. integration branch missing locally)."""
    main = registry.hive_dir(entry)
    res = _run_git(
        ["git", "-C", str(main), "merge-base", integration, branch], check=False, capture=True
    )
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def impl_commit_rows(entry, base, branch) -> list[dict]:
    """Oldest→newest commits in base..branch. Each row: {sha, short, parents, author, email,
    date (author date, iso-strict), subject, files, sig (G/U/B/N), signer}. [] on error."""
    main = registry.hive_dir(entry)
    res = _run_git(
        [
            "git",
            "-C",
            str(main),
            "log",
            f"{base}..{branch}",
            "--reverse",
            "--date=iso-strict",
            "--name-only",
            f"--format={_ROW_FMT}",
        ],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        return []
    rows = []
    for chunk in (res.stdout or "").split(_ROW_RS):
        chunk = chunk.strip("\n")
        if not chunk:
            continue
        lines = chunk.split("\n")
        f = lines[0].split(_ROW_FS)
        if len(f) < 9:
            continue
        sha, short, parents, an, ae, ad, sig, signer, subj = f[:9]
        rows.append(
            {
                "sha": sha,
                "short": short,
                "parents": parents.split(),
                "author": an,
                "email": ae,
                "date": ad,
                "subject": subj,
                "files": [ln for ln in lines[1:] if ln.strip()],
                "sig": sig,
                "signer": signer,
            }
        )
    return rows


def impl_backup_branch(entry, branch, ts: str, label: str = "refine") -> str:
    """Create the safety branch `<branch>.<label>-<ts>` at `branch`'s tip; return its name.
    Caller supplies `ts` (ws runtime may stamp time freely). `label` distinguishes the operation
    (refine vs. premerge rebase) so concurrent safety refs never collide."""
    main = registry.hive_dir(entry)
    name = f"{branch}.{label}-{ts}"
    res = _run_git(["git", "-C", str(main), "branch", name, branch], check=False, capture=True)
    if res.returncode != 0:
        typer.echo(f"✗ could not create backup branch {name}: {res.stderr or res.stdout}", err=True)
        raise typer.Exit(1)
    return name


def impl_parse_safety_ref(name: str, sha: str = "") -> SafetyRef | None:
    """Parse only the exact namespace minted by :func:`backup_branch`.

    Similar-looking user branches deliberately fail closed: lifecycle cleanup must never infer
    ownership from a loose ``'.refine-' in name`` test.
    """
    match = _SAFETY_REF_RE.fullmatch(name)
    if match is None:
        return None
    branch = match.group("branch")
    bead_match = _CANONICAL_BEAD_BRANCH_RE.fullmatch(branch)
    return SafetyRef(
        name=name,
        branch=branch,
        bead_id=bead_match.group("bead") if bead_match is not None else "",
        label=match.group("label"),
        session=match.group("session"),
        sha=sha,
    )


def impl_safety_refs(
    entry,
    branch: str = "",
    labels: tuple[str, ...] = ("refine", "premerge"),
) -> list[SafetyRef]:
    """List parsed safety refs, optionally narrowed to one exact owner branch and label set."""
    main = registry.hive_dir(entry)
    res = _run_git(
        [
            "git",
            "-C",
            str(main),
            "for-each-ref",
            "--format=%(refname:short)%09%(objectname)",
            "refs/heads/wt/",
        ],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        return []
    wanted = frozenset(labels)
    found: list[SafetyRef] = []
    for line in (res.stdout or "").splitlines():
        name, sep, sha = line.partition("\t")
        if not sep:
            continue
        ref = impl_parse_safety_ref(name, sha)
        if ref is None or (branch and ref.branch != branch) or ref.label not in wanted:
            continue
        found.append(ref)
    return sorted(found, key=lambda ref: (ref.branch, ref.label, ref.session, ref.name))


def impl_delete_safety_refs(
    entry,
    branch: str,
    *,
    labels: tuple[str, ...] = ("refine", "premerge"),
    keep: tuple[str, ...] = (),
) -> tuple[list[str], list[str]]:
    """Atomically delete exact owned refs for ``branch``; return ``(deleted, failed)``.

    Every ``update-ref -d`` supplies the SHA observed by :func:`safety_refs`. If another process
    moves a ref between the list and delete, git refuses rather than deleting changed recovery
    state. Repeating the call is therefore both idempotent and concurrency-safe.
    """
    kept = frozenset(keep)
    deleted: list[str] = []
    failed: list[str] = []
    main = registry.hive_dir(entry)
    for ref in impl_safety_refs(entry, branch, labels):
        if ref.name in kept:
            continue
        res = _run_git(
            [
                "git",
                "-C",
                str(main),
                "update-ref",
                "-d",
                f"refs/heads/{ref.name}",
                ref.sha,
            ],
            check=False,
            capture=True,
        )
        (deleted if res.returncode == 0 else failed).append(ref.name)
    return deleted, failed


def impl__rebase_env(**extra) -> dict:
    """git env with the dir-pointing GIT_* scrubbed (so `-C` wins) plus our editor overrides —
    `_run_git` can't be reused here because it scrubs ALL GIT_* incl. the ones we must set."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(extra)
    return env


def impl_rebase_squash(target_wt, base, todo_lines) -> tuple[int, str]:
    """Run `git rebase -i <base>` in the WORKTREE (the branch is checked out there) with a
    non-interactive sequence editor that overwrites git's todo with `todo_lines`. GIT_EDITOR is
    pinned to a no-op too (fixup/exec need no editor) so nothing can block. (rc, combined out)."""
    with tempfile.NamedTemporaryFile("w", suffix=".gittodo", delete=False) as f:
        f.write("\n".join(todo_lines) + "\n")
        todo_path = f.name
    env = _rebase_env(GIT_SEQUENCE_EDITOR=f"cp {shlex.quote(todo_path)}", GIT_EDITOR="true")
    try:
        res = run(
            ["git", "-C", str(target_wt), "rebase", "-i", base],
            env=env,
            check=False,
            capture=True,
        )
    finally:
        os.unlink(todo_path)
    return res.returncode, (res.stdout or "") + (res.stderr or "")


def impl_rebase_autosquash(target_wt, base) -> tuple[int, str]:
    """`git rebase -i --autosquash <base>` with no-op editors: git auto-builds the todo placing
    each `fixup!`/`squash!` after its target, and `true` accepts it unedited. (rc, combined)."""
    env = _rebase_env(GIT_SEQUENCE_EDITOR="true", GIT_EDITOR="true")
    res = run(
        ["git", "-C", str(target_wt), "rebase", "-i", "--autosquash", base],
        env=env,
        check=False,
        capture=True,
    )
    return res.returncode, (res.stdout or "") + (res.stderr or "")


#: What a merge's own replay writes in the reflog of the branch it moves, so that a later run can
#: tell that replay from a rebase made by hand (``worktree_merge.replayed_from``).
MERGE_REPLAY = "bh merge replay"


def impl_rebase_onto(target_wt, base) -> tuple[int, str]:
    """Plain `git rebase <base>` in the worktree (the branch is checked out there) — replay the
    branch's commits onto a newer base. Used by `try_merge_rebase`'s conflict recovery; a clean
    replay needs no editor, and on conflict git stops non-zero so the caller can abort. (rc, out)"""
    # rerere off for the same reason as merge_no_ff: don't let a cached resolution mask a real
    # replay conflict. Cherry-pick de-duplication (the actual replay win) is independent of rerere.
    # The other settings: a rebase over edits is refused, never stashed; the merge backend records
    # the tree it stopped at, which tells an edit from its own work; no other branch moves along.
    # `_run_git` scrubs every GIT_*, so the reflog action needs the env seam; same index retry.
    settings = (
        "rerere.enabled=false",
        "rebase.autoStash=false",
        "rebase.backend=merge",
        "rebase.updateRefs=false",
    )
    options = [word for setting in settings for word in ("-c", setting)]
    res = retry_on_index_lock(
        run,
        ["git", "-C", str(target_wt), *options, "rebase", str(base)],
        env=_rebase_env(GIT_REFLOG_ACTION=MERGE_REPLAY),
        check=False,
        capture=True,
    )
    return res.returncode, (res.stdout or "") + (res.stderr or "")


def impl_rebase_abort(target_wt) -> None:
    """Best-effort `git rebase --abort` (no-op if no rebase is in progress)."""
    _run_git(["git", "-C", str(target_wt), "rebase", "--abort"], check=False, capture=True)


def impl_reset_hard(target_wt, ref, *, submodules=False) -> int:
    """`git reset --hard <ref>` in the worktree. Returns git's exit code. What is checked out in a
    submodule stays as it is: a merge or a rebase does not touch it, so undoing one must not either.
    With ``submodules`` the operator's ``submodule.recurse`` decides."""
    keep = [] if submodules else ["-c", "submodule.recurse=false"]
    return _run_git(
        ["git", "-C", str(target_wt), *keep, "reset", "--hard", ref], check=False, capture=True
    ).returncode


def impl_safe_to_rewrite(clone, branch) -> bool:
    """True iff `branch` may be `reset --hard` without rewriting shared/published history: any
    branch with no configured upstream (not pushed). A private container integration branch
    (`wt/bead/epic/<id>`, any tier) is local/unpushed → safe, so an intermediate tier land rolls
    back losslessly. A pushed integration branch (e.g. `main` tracking `origin/main`) is NOT safe —
    a red landing there must be fixed forward, not rewritten."""
    return (
        _run_git(
            ["git", "-C", str(clone), "rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}"],
            check=False,
            capture=True,
        ).returncode
        != 0
    )


def impl_same_tree(entry, a, b) -> bool:
    """True iff refs `a` and `b` have byte-identical trees — the refine safety gate."""
    main = registry.hive_dir(entry)
    return _run_git(["git", "-C", str(main), "diff", "--quiet", a, b], check=False).returncode == 0


def impl_is_merged(entry, branch: str, base: str) -> bool:
    """True iff every commit on `branch` is already reachable from `base`.

    Uses ``git merge-base --is-ancestor branch base`` which exits 0 when ``branch`` is an
    ancestor of ``base`` (i.e. all its commits are included in ``base``).  This is the
    merge-ancestry primitive that the worktree SAFE classifier depends on — the only call that
    performs a real git ancestry check rather than inferring merged-ness from bead status.
    """
    main = registry.hive_dir(entry)
    return (
        _run_git(
            ["git", "-C", str(main), "merge-base", "--is-ancestor", branch, base],
            check=False,
        ).returncode
        == 0
    )


def impl_on_first_parent_chain(entry, branch: str, base: str) -> bool:
    """True iff ``branch``'s tip sits on ``base``'s own first-parent line.

    This is what separates a branch that was NEVER IMPLEMENTED from one that ALREADY LANDED, and
    :func:`is_merged` cannot tell them apart alone: a freshly-claimed branch points AT the base
    tip, and a commit is trivially its own ancestor, so ``merge-base --is-ancestor`` answers
    "merged" for work that does not exist (bh-lvqs).

    A ``--no-ff`` land — the only kind bh performs — puts the bead's commits on a side branch
    reachable from the base only through a merge commit's SECOND parent, so a landed tip is NOT on
    the first-parent chain; a fork point, by construction, is. Were a branch ever fast-forwarded
    in, its commits would sit on the chain and this returns True, so the caller treats it as
    not-landed and takes the ordinary refusal — a false negative that bounces rather than silently
    closing a bead, which is the safe direction to be wrong in.
    """
    main = registry.hive_dir(entry)
    # EVERY FAILURE PATH RETURNS True, and the direction is deliberate. This function is consumed
    # negated (`landed_via_merge` = is_merged AND NOT this), so True means "treat as NOT landed"
    # and the caller takes the ordinary refusal. A git call we could not read must never be the
    # reason a bead gets closed as already-merged: refusing a merge is recoverable in one command,
    # silently closing unlanded work is not.
    tip = _run_git(["git", "-C", str(main), "rev-parse", branch], check=False, capture=True)
    if tip.returncode != 0:
        return True
    sha = (tip.stdout or "").strip()
    if not sha:
        return True
    chain = _run_git(
        ["git", "-C", str(main), "rev-list", "--first-parent", base], check=False, capture=True
    )
    if chain.returncode != 0:
        return True
    return sha in (chain.stdout or "").split()


def impl_landed_via_merge(entry, branch: str, base: str) -> bool:
    """True when ``branch``'s commits reached ``base`` BY BEING MERGED into it.

    THE DISTINCTION THIS DRAWS IS THE WHOLE OF bh-lvqs. "Zero commits over base" has two causes the
    merge verbs used to collapse into one message: work never implemented, and work that ALREADY
    LANDED. They demand opposite responses — bounce for rework versus reconcile the bookkeeping —
    and merge was giving the first answer to the second case, telling an operator to "bounce back
    for self-refine" about code already on the integration branch. Acting on that means re-doing
    landed work.

    Both halves are required. :func:`is_merged` alone says True for a never-implemented branch,
    because a freshly-claimed branch points AT the base tip and a commit is its own ancestor —
    closing those as landed would silently mark unwritten work done, which is worse than the bug
    being fixed. :func:`on_first_parent_chain` supplies the other half.

    Lives here, beside the two ancestry primitives it composes, so both the bead path (``work``)
    and the batch path (``work_group``) can reach it — ``work_group`` cannot import ``work``.
    """
    return is_merged(entry, branch, base) and not on_first_parent_chain(entry, branch, base)


def impl__all_cherry_landed(entry, branch: str, parent: str) -> bool:
    """True iff every unique commit on ``branch`` (not in ``parent``) is already present
    in ``parent`` by patch-id equivalence.

    Uses ``git cherry <parent> <branch>``: commits marked ``-`` are already in parent
    (patch-id equivalent from a rebase or cherry-pick); commits marked ``+`` are not.
    Returns ``True`` when all unique commits are ``-`` or there are no unique commits.
    Returns ``False`` on git failure (conservative — prefer UNMERGED over a false positive).

    ``git cherry`` skips merge commits, whose own edits it therefore cannot vouch for: any
    merge commit among the unique ones returns ``False``.

    Limitation: pure squash-merges (N commits collapsed to one) cannot be detected here
    because the squashed commit will not patch-id-match the individual originals; see
    :func:`unlanded_reason`.
    """
    main = registry.hive_dir(entry)
    merges = _run_git(
        ["git", "-C", str(main), "rev-list", "--merges", "-n1", f"{parent}..{branch}"],
        check=False,
        capture=True,
    )
    if merges.returncode != 0 or (merges.stdout or "").strip():
        return False
    res = _run_git(
        ["git", "-C", str(main), "cherry", parent, branch],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        return False
    lines = [ln for ln in (res.stdout or "").splitlines() if ln.strip()]
    # Empty output → branch adds no unique commits (already covered).
    # All "-" lines → every commit already in parent by patch-id.
    return all(ln.startswith("- ") for ln in lines) if lines else True


def _merged_as(main: Path, tip: str, linked: list[str]) -> bool:
    """True iff one of the ``linked`` commits is the merge that landed ``tip``: its second parent.

    An ancestor of a linked commit is not enough, because submit links a branch's own commits. A
    merge commit that no longer exists proves nothing."""
    shas = [sha for sha in linked if re.fullmatch(r"[0-9a-f]{40}", sha)]
    if not shas:
        return False
    res = _run_git(
        ["git", "-C", str(main), "rev-list", "--no-walk", "--parents", "--ignore-missing", *shas],
        check=False,
        capture=True,
    )
    rows = (res.stdout or "").splitlines() if res.returncode == 0 else []
    return any(row.split()[2:3] == [tip] for row in rows)


def impl_unlanded_reason(entry, branch: str, parent: str, close_reason: str = "") -> str:
    """Why the tip of a closed, non-ancestor ``branch`` is not proven to have landed, or "".

    Runs ONLY after the ``is_merged`` ancestor check returned ``False``. A close reason proves
    that the branch landed, not that its present tip did: a commit made afterwards exists nowhere
    else (bh-h6qhet). So each check is about the tip, cheapest first:

    1. **Its merge**: a commit linked to the bead merged exactly this tip.
    2. **``mark-landed``** recorded exactly this tip.
    3. **Patch-id** (``git cherry``): every commit is already in ``parent``, as after a rebase.
    4. **Merged GitHub PR** (network, last): the PR from this branch contained the tip.

    The first two are records of the past, so they count only while the bead is closed as landed:
    a merge can be reset away and a mark can be a mistake, and the bead then closed otherwise.

    A git or ``gh`` failure leaves the tip unproven."""
    main = registry.hive_dir(entry)
    tip = _ref_sha(main, f"refs/heads/{branch}")
    bead = _bead_id_from_branch(branch)
    if tip and bead and close_reason in _facade()._LANDED_REASONS:
        data = worktree_state_adapters.BEAD_STATE_LOOKUP.show(bead, main)
        if git_linkage.landed_tip_from_data(data) == tip or _merged_as(
            main, tip, git_linkage.commits_from_data(data)
        ):
            return ""
    if tip and _all_cherry_landed(entry, branch, parent):
        return ""
    in_pr = worktree_state_adapters.MERGE_EVIDENCE.merged_pr_commits(entry, branch)
    if tip and tip in (in_pr or ()):
        return ""
    why = (
        f"holds commits not shown to have landed on {parent}"
        if in_pr is not None
        else "GitHub could not be checked for its merged pull request, and nothing else shows "
        f"that its commits landed on {parent}"
    )
    bh, hive = config.BINARY_ALIAS, entry.get("prefix", "")
    return (
        f"{why} (tip {tip[:12] or 'unreadable'}); if they did, `{bh} worktree mark-landed "
        f"{bead or branch} --hive {hive}`; to discard the worktree, `{bh} worktree rm "
        f"{_leaf(branch)} --hive {hive} --force`"
    )


def impl__record_landed_tip(bead: str, main: Path, branch: str) -> str:
    """Record ``branch``'s present tip on ``bead`` as landed and return it; "" without a branch.
    Exits when the write fails: ``prune`` would otherwise keep the worktree unexplained."""
    tip = _ref_sha(main, f"refs/heads/{branch}")
    if not tip:
        return ""
    try:
        git_linkage.record_landed_tip(bead, main, tip)
    except Exception as exc:  # noqa: BLE001 - every failure means prune keeps the worktree
        typer.echo(
            f"✗ could not record {tip} as landed for {bead}: {exc} — `prune` would keep "
            "the worktree; run this again",
            err=True,
        )
        raise typer.Exit(1) from None
    return tip


def impl_bead_and_parent(
    entry, path: str, integration: str, branch: str = ""
) -> tuple[str | None, str]:
    """Map a managed worktree path to ``(bead_id | None, parent_branch)``.

    The bead id is parsed from the real ``wt/bead/<type>/<id>`` branch ref (the ``branch``
    argument from ``managed()``'s row) via :func:`_bead_id_from_branch`, which strips the
    ``wt/bead/<type>/`` prefix.  This is the primary path: the actual ref preserves dots and other
    characters that the sanitized directory leaf loses (e.g. wt/bead/issue/
    vs. the dashed leaf -1).

    When ``branch`` is not supplied (legacy callers), the function falls back to reconstructing
    the branch from the directory leaf, probing each ``wt/bead/<type>/<leaf>`` namespace.

    The parent branch is resolved via :func:`integration_base`: the nearest started container
    ancestor (a parent epic/workstream branch ``wt/bead/epic/<parent>``) up the id chain, else
    ``integration``.
    """
    if branch:
        # Primary path: parse the bead id from the real branch ref supplied by managed().
        # This preserves dots that the sanitized directory leaf converts to dashes.
        bead_id: str | None = _bead_id_from_branch(branch)
    else:
        # Fallback for callers that do not supply the branch ref (legacy / no-op path).
        base = config.root_containing(path) or config.worktrees_root()
        rel = Path(path).resolve().relative_to(base)
        leaf = rel.parts[-1] if len(rel.parts) >= 4 else ""
        main = registry.hive_dir(entry)
        bead_id = None
        if leaf:
            for t in BEAD_KINDS:
                if _branch_exists(main, f"{_BEAD_PREFIX}{t}/{leaf}"):
                    bead_id = leaf
                    break

    parent = integration_base(entry, bead_id, integration) if bead_id else integration
    return bead_id, parent


def impl_diff_range(entry, base, branch) -> int:
    """Stream `git diff base..branch` to stdout (the net change). Returns git's exit code."""
    main = registry.hive_dir(entry)
    return _run_git(["git", "-C", str(main), "diff", f"{base}..{branch}"], check=False).returncode


def impl_log_range(entry, base, branch) -> str:
    """`git log --oneline base..branch` (oldest→newest) — the post-refine digest summary."""
    main = registry.hive_dir(entry)
    res = _run_git(
        [
            "git",
            "-C",
            str(main),
            "log",
            "--reverse",
            "--format=%h %ad %s",
            "--date=short",
            f"{base}..{branch}",
        ],
        check=False,
        capture=True,
    )
    return (res.stdout or "") if res.returncode == 0 else ""
