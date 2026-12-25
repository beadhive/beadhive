"""Integration-boundary merge tiers for ws-managed worktrees.

The `--no-ff` merge and its bounded conflict-recovery ladder (rebase-then-retry → union driver)
that the merger drives. Split out of `worktree.py` so the merge path sits in its own file from
the naming / path-resolution / init / ops surface — the contending feature beads touch different
files. `worktree.py` re-exports every public name here, so callers and tests keep importing them
as `ws.worktree.<name>`.

The lower-level git/worktree helpers these tiers compose (``_run_git``, ``is_clean``,
``current_branch``, ``clean_checkout``, ``reset_hard``, ``backup_branch``, ``_session_id``,
``rebase_onto``, ``rebase_abort``) stay in ``worktree`` and are reached through the module
(``worktree.<helper>``) at call time, so there is no import cycle at load.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from beadhive_worktrees import (
    all_union_eligible,
    is_zero_delta_rebase,
    parse_conflict_paths,
    union_attributes_text,
)

from . import registry, worktree


class MergePreconditionError(RuntimeError):
    """The integration workspace cannot start a merge; no content was compared."""


class UnionStandsRed(RuntimeError):
    """A union merge validated red, and undoing it could discard work it did not make."""

    def __init__(self, returncode: int, issue: str) -> None:
        super().__init__(issue)
        self.returncode = returncode


class BranchMoved(RuntimeError):
    """The branch left the commit the caller checked, so merging it would land unchecked work."""


class BeadWorktreeBusy(MergePreconditionError):
    """The bead's own worktree holds work that the replay, or undoing it, could discard. ``back``
    is the command that puts the branch back where a replay was left standing."""

    def __init__(self, issue: str, back: str = "") -> None:
        super().__init__(issue)
        self.back = back


def merge_workspace_issue(main: Path, base: str, branch: str, *, replay: bool = False) -> str:
    """Describe workspace changes that would make checkout or merge unsafe.

    Check the index and tracked files separately from operator-owned untracked files. An
    untracked file is safe when checkout of `base` and merge of `branch` would leave it
    alone. Ask Git for the merge result tree: a stale branch may contain unchanged paths
    Git will not restore, while directory rename inference may write paths absent from the
    branch's own tree.
    Keep this preflight ahead of validation and let Git make the final merge decision under
    the merge slot.

    ``replay`` asks the same of a rebase of `branch` onto `base`, which also writes what its
    commits touch on the way.
    """
    git = _reader(main)
    status = git("status", "--porcelain=v1", "-z", "--untracked-files=no")
    if status.returncode != 0:
        return f"cannot inspect tracked changes in {main}: {(status.stderr or '').strip()}"
    if status.stdout:
        paths = [part for part in status.stdout.split("\0") if part]
        return "tracked changes block the merge: " + ", ".join(paths[:10])
    return _operator_file_issue(main, base, branch, replay=replay)


def _reader(clone: Path):
    """Read-only git in ``clone``. It takes no optional lock, so the index there stays as it is."""
    return lambda *args: worktree._run_git(
        ["git", "--no-optional-locks", "-C", str(clone), *args], check=False, capture=True
    )


#: For git on a copy of an index: write a whole one that marks nothing assume-unchanged by itself,
#: and name every file that is not as git left it, also where the conversion drops the difference.
_COPY_SETTINGS = (
    "core.splitIndex=false",
    "core.ignoreStat=false",
    "core.quotePath=true",
    "diff.autoRefreshIndex=false",
)


def _edit_issue(clone: Path, wrote: str, back: str) -> str:
    """The changes to tracked files in ``clone`` that a hard reset to ``back`` would discard, where
    git itself last wrote the tree ``wrote``; ``""`` for none (bh-ktxadq).

    ``git status`` is wrong about that both ways. It is silent about a file marked
    assume-unchanged, which a reset overwrites all the same: ask a copy of the index without the
    marks. And it reports a file whose content does not survive the conversion back from disk (line
    endings, a clean filter), though nobody touched it: such a file is no edit while it is exactly
    what git writes for ``wrote``, or will write for ``back``. Nor is a submodule: git moves its
    pointer only, and :func:`worktree.reset_hard` leaves alone what is checked out in it."""
    failed = f"cannot inspect tracked changes in {clone}"
    where = _reader(clone)("rev-parse", "--path-format=absolute", "--git-path", "index")
    try:
        with tempfile.TemporaryDirectory(prefix="bh-edits-") as scratch:
            index = Path(scratch) / "index"
            # With its time: git compares the content of a file that is not older than the index.
            shutil.copy2((where.stdout or "").rstrip("\n"), index)
            paths, error = _edited_paths(clone, wrote, back, index)
    except OSError as exc:
        return f"{failed}: {exc}"
    if error:
        return f"{failed}: {error.strip()}"
    return "tracked changes: " + ", ".join(paths[:10]) if paths else ""


def _edited_paths(clone: Path, wrote: str, back: str, index: Path) -> tuple[list[str], str]:
    """The paths of :func:`_edit_issue`, or what git said when it failed. ``index`` is the copy."""
    settings = [word for setting in _COPY_SETTINGS for word in ("-c", setting)]

    def git(*args, index=index, **kwargs):
        return worktree.run(
            ["git", "-C", str(clone), *settings, *args],
            env=worktree._rebase_env(GIT_INDEX_FILE=str(index)),
            check=False,
            capture=True,
            **kwargs,
        )

    marks = git("ls-files", "-v")  # quoted names, which --stdin reads back
    if marks.returncode != 0:
        return [], marks.stderr or "git ls-files failed"
    hidden = [line[2:] for line in marks.stdout.split("\n") if line[:1].islower()]
    if hidden:
        shown = git(
            "update-index", "--no-assume-unchanged", "--stdin", text_input="\n".join(hidden) + "\n"
        )
        if shown.returncode != 0:
            return [], shown.stderr or "git update-index failed"

    # At a conflict git writes the tree AUTO_MERGE and leaves its conflicted paths unmerged.
    merged = ["--diff-filter=u"] if wrote == "AUTO_MERGE" else []
    on_disk = git("diff", "--no-renames", "--name-only", "-z", wrote, "--")
    in_index = git("diff", "--cached", "--no-renames", "--name-only", "-z", *merged, wrote, "--")
    if on_disk.returncode != 0 or in_index.returncode != 0:
        return [], on_disk.stderr or in_index.stderr or "git diff failed"
    staged = set(in_index.stdout.split("\0")) - {""}
    suspects = set(on_disk.stdout.split("\0")) - {""} - staged
    if suspects:
        # Where ``back`` has files instead of the submodule, they would be written into it.
        links = _submodules(git("ls-tree", "-r", "-z", back).stdout)
        suspects -= {path for path in suspects & links if _is_directory(clone / path)}
    # Git leaves a file alone that is the same in both trees, even where their attributes differ.
    for tree, attributes in ((wrote, ()), (back, (f"--attr-source={back}",))):
        if not suspects:
            break
        with tempfile.TemporaryDirectory(dir=index.parent) as written:
            # A path that git cannot write is missing there, so it stays an edit.
            scratch = index.with_name("tree")
            git("read-tree", tree, index=scratch)
            names = "".join(f"{path}\0" for path in sorted(suspects))
            write = ("checkout-index", "-z", "--stdin", f"--prefix={written}/")
            git(*attributes, *write, index=scratch, text_input=names)
            suspects = {path for path in suspects if not _same_file(clone, Path(written), path)}
    return sorted(staged | suspects), ""


def _submodules(listed: str) -> set[str]:
    """The paths of the submodules in the output of ``git ls-tree -r -z``."""
    lines = listed.split("\0")
    return {line.partition("\t")[2] for line in lines if line.startswith("160000 ")}


def _is_directory(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _same_file(clone: Path, written: Path, path: str) -> bool:
    """Is ``path`` in ``clone`` the file, or the symbolic link, that ``written`` has there?"""
    mine, other = clone / path, written / path
    try:
        if mine.parent.resolve() != clone.resolve() / Path(path).parent:
            return False  # reached through a link, so it is not at that path
        modes = mine.lstat().st_mode, other.lstat().st_mode
        if all(map(stat.S_ISLNK, modes)):
            return os.readlink(mine) == os.readlink(other)
        if not all(map(stat.S_ISREG, modes)) or (modes[0] ^ modes[1]) & stat.S_IXUSR:
            return False
        return mine.read_bytes() == other.read_bytes()
    except OSError:
        return False


def _operator_file_issue(main: Path, base: str, branch: str, *, replay: bool = False) -> str:
    """The untracked and ignored files half of :func:`merge_workspace_issue`."""
    git = _reader(main)
    untracked = git("ls-files", "--others", "--exclude-standard", "-z")
    ignored = git("ls-files", "--others", "--ignored", "--exclude-standard", "-z")
    if untracked.returncode != 0 or ignored.returncode != 0:
        return f"cannot inspect operator files in {main}"
    # A repository inside this one is a single entry, with a slash at the end.
    listed_paths = f"{untracked.stdout or ''}\0{ignored.stdout or ''}".split("\0")
    repositories = {path.rstrip("/") for path in listed_paths if path.endswith("/")}
    local_paths = {path.rstrip("/") for path in listed_paths} - {""}
    if not local_paths:
        return ""

    base_tree = git("ls-tree", "-r", "-z", base)
    merged = git("merge-tree", "--write-tree", base, branch)
    tree = (merged.stdout or "").splitlines()[:1]
    if (
        base_tree.returncode != 0
        or merged.returncode not in (0, 1)
        or not tree
        or not re.fullmatch(r"[0-9a-f]{40,64}", tree[0])
    ):
        return f"cannot inspect incoming paths for {branch} onto {base}"
    changed = git("diff", "--name-only", "-z", base, tree[0])
    result_tree = git("ls-tree", "-r", "--name-only", "-z", tree[0])
    if changed.returncode != 0 or result_tree.returncode != 0:
        return f"cannot inspect incoming paths for {branch} onto {base}"
    result_paths = set((result_tree.stdout or "").split("\0"))
    base_paths = {line.partition("\t")[2] for line in (base_tree.stdout or "").split("\0")}
    incoming_paths = set((changed.stdout or "").split("\0")) & result_paths
    if replay:
        touched = git("log", "--format=", "--name-only", "-z", f"{base}..{branch}")
        if touched.returncode != 0:
            return f"cannot inspect incoming paths for {branch} onto {base}"
        incoming_paths |= set((touched.stdout or "").split("\0"))
    # Git leaves the checkout of a submodule behind that a tree does without, and writes nothing
    # into it where `base` has the submodule. It is in the way only of anything else there.
    left_behind = (repositories & _submodules(base_tree.stdout or "")) - incoming_paths
    incoming_paths |= base_paths
    incoming_paths.discard("")
    sorted_incoming = sorted(incoming_paths)

    def collides(local: str) -> bool:
        if local in incoming_paths and local not in left_behind:
            return True
        parts = local.split("/")
        if any("/".join(parts[:index]) in incoming_paths for index in range(1, len(parts))):
            return True
        prefix = local + "/"
        index = bisect_left(sorted_incoming, prefix)
        return index < len(sorted_incoming) and sorted_incoming[index].startswith(prefix)

    collisions = sorted(local for local in local_paths if collides(local))
    if collisions:
        return "untracked path collides with the incoming merge: " + ", ".join(collisions[:10])
    return ""


def merged_tip(clone: Path, base: str, pre: str) -> str:
    """The merge a land has just put on ``base``: its tip, when that sits directly on ``pre``.
    ``""`` when it does not, so something else landed too. Read it right after the merge; it is
    what :func:`undo_issue` compares the tip with later."""
    tip = _ref_sha(clone, base)
    return tip if pre and _ref_sha(clone, f"{tip}^1") == pre else ""


def undo_issue(clone: Path, branch: str, made: str, back: str) -> str:
    """Why ``git reset --hard back`` in ``clone`` could discard work the land did not make
    (bh-fb9e9r); ``""`` when all it undoes is the land's own move of ``branch`` to ``made``.

    A validation runs for minutes between the two, and others can commit or edit meanwhile. So
    ``branch`` must still be at ``made`` and checked out in ``clone``, with no uncommitted change
    (:func:`_edit_issue`) and no operator file on a path of ``back``."""
    tip = _ref_sha(clone, branch)
    if not (made and back) or tip != made:
        return f"{branch} is at {tip[:12] or 'an unreadable tip'}, which this land did not make"
    if worktree.current_branch(clone) != branch:
        return f"{clone} no longer has {branch} checked out"
    issue = _edit_issue(clone, made, back) or _operator_file_issue(clone, back, made)
    return f"{clone} holds uncommitted work ({issue})" if issue else ""


#: The reflog line of a finished rebase, after its action (``worktree.MERGE_REPLAY``).
_REPLAYED = re.compile(r"(?P<action>.+) \(finish\): \S+ onto (?P<onto>[0-9a-f]{40})")


def _authored(main: Path, onto: str, tip: str) -> Counter:
    """Who wrote what, and when, in ``onto..tip``. A replay keeps all of it for every commit."""
    log = worktree._run_git(
        ["git", "-C", str(main), "log", "--format=%an%x1f%ae%x1f%at%x1f%s", f"{onto}..{tip}"],
        check=False,
        capture=True,
    )
    return Counter((log.stdout or "").splitlines())


def replayed_from(main: Path, branch: str, made: str) -> str:
    """The commit that a merge's own replay (:func:`try_merge_rebase`) turned into ``made``; ``""``
    when no replay made it, or when it also holds a commit the replay did not start from.

    The proof is the reflog line git writes as it moves ``branch``, so it survives an interrupted
    merge. A rebase by hand, or an expired line, proves nothing."""
    log = worktree._run_git(
        ["git", "-C", str(main), "log", "-g", "--format=%H %gs", f"refs/heads/{branch}", "--"],
        check=False,
        capture=True,
    )
    moves = [line.partition(" ")[::2] for line in (log.stdout or "").splitlines()]
    for (sha, said), (before, _said) in zip(moves, moves[1:], strict=False):
        replay = _REPLAYED.fullmatch(said)
        if sha != made or replay is None or replay.group("action") != worktree.MERGE_REPLAY:
            continue
        onto = replay.group("onto")
        if not _authored(main, onto, made) - _authored(main, onto, before):
            return before
    return ""


def _unseen(issue: str, then: str) -> str:
    """What helps where ``issue`` names a file only because git has not looked into it since its
    time changed: ``git status`` does look, and notes that it is as before."""
    if "tracked changes: " not in issue:
        return ""
    return f". If you see no edits there, run git status in that worktree and {then}"


def _guard_replay(target: Path, branch: str, base: str, tip: str) -> None:
    """Refuse a replay of ``branch`` in ``target`` while that worktree holds uncommitted work, or
    cannot be read (bh-ktxadq): git will not rebase over edits, and what follows a failed rebase
    would discard them. A worktree that is gone holds none."""
    if not target.exists():
        return
    top = (_reader(target)("rev-parse", "--show-toplevel").stdout or "").rstrip("\n")
    if not top or Path(top).resolve() != target.resolve():
        raise BeadWorktreeBusy(
            f"the merge conflicts, so {branch} has to be replayed onto {base} in its worktree, "
            f"but the directory {target} is no git worktree any more. Nothing was changed there. "
            "Save what you want to keep of it, then delete the directory"
        )
    issue = undo_issue(target, branch, tip, tip)
    if not issue:
        found = merge_workspace_issue(target, base, tip, replay=True)
        issue = f"{target} holds uncommitted work ({found})" if found else ""
    if issue:
        raise BeadWorktreeBusy(
            f"the merge conflicts, so {branch} has to be replayed onto {base} in its worktree, "
            f"and {issue}. Nothing was changed there. Commit or remove the edits in {target} "
            "(move an untracked file away; finish or abort a rebase)"
            f"{_unseen(issue, 'merge again')}"
        )


def _stopped_replay_issue(target: Path, base: str, tip: str) -> str:
    """What ``git rebase --abort`` in ``target`` would discard besides the stopped replay itself.

    Git records the tree it wrote at a conflict, markers included, as ``AUTO_MERGE``. Without one
    it stopped before it wrote anything, and what the replay made is all in ``HEAD``."""
    wrote = "AUTO_MERGE" if _ref_sha(target, "AUTO_MERGE") else "HEAD"
    issue = _edit_issue(target, wrote, tip)
    if issue:
        return f"it holds uncommitted work ({issue})"
    if _authored(target, base, "HEAD") - _authored(target, base, tip):
        return "it holds a commit made there meanwhile"
    return _operator_file_issue(target, tip, tip)


def _end_stopped_replay(main: Path, target: Path, branch: str, base: str, tip: str) -> None:
    """After a rebase that failed: ``branch`` and ``target`` back as they were at ``tip``, or
    :class:`BeadWorktreeBusy` with everything left there.

    The branch itself moves only when a rebase finishes, so an abort is all there is to undo. A
    rebase that git refused to start left nothing, but what it refused over is still there."""
    if not target.exists():
        return
    stopped = worktree.current_branch(target) != branch
    if stopped:
        issue = _stopped_replay_issue(target, base, tip)
        if not issue:
            worktree.rebase_abort(target)
            if worktree.current_branch(target) != branch:
                issue = "git could not abort it"
        if issue:
            raise BeadWorktreeBusy(
                f"the replay of {branch} onto {base} stopped in {target}, and {issue}. It is left "
                f"there as it is, with {branch} still at {tip}{_unseen(issue, 'go on')}. Save what "
                "you want to keep, then end the replay, which discards the rest: "
                f"git -C {target} rebase --abort"
            )
    _guard_unmoved(main, branch, tip)
    if not stopped:
        _guard_replay(target, branch, base, tip)


def _undo_replay(target: Path, branch: str, made: str, tip: str, why: str) -> None:
    """Put ``branch`` back from its finished replay ``made`` to ``tip``; when that could discard
    anything else (:func:`undo_issue`), leave it all and raise :class:`BeadWorktreeBusy`."""
    issue = undo_issue(target, branch, made, tip)
    if not issue and worktree.reset_hard(target, tip) != 0:
        issue = "git could not reset it"
    if issue:
        raise BeadWorktreeBusy(
            f"{why}, and its replay is not undone: {issue}. {branch} is left at "
            f"{_ref_sha(target, branch)}, not at {tip}. Commit or remove the edits in {target}"
            f"{_unseen(issue, 'go on')}",
            back=f"git -C {target} -c submodule.recurse=false reset --keep {tip}",
        )


def _guard_unmoved(main: Path, branch: str, tip: str) -> None:
    now = _ref_sha(main, branch)
    if now != tip:
        raise BranchMoved(
            f"{branch} moved from {tip} to {now or 'an unreadable commit'} while the merge was "
            f"under way; it is left at {now[:12]}"
        )


def merge_command(
    cwd, branch, *, name="", email="", signing_key="", sign=False, message=""
) -> list[str]:
    """The integration-boundary ``--no-ff`` merge command, run in ``cwd``: the ``-c`` settings,
    the identity, the signing and the message every land uses.  :func:`merge_no_ff` (the real
    land, in the clone that has the base checked out) and :func:`scratch_merge_no_ff` (the
    exact-tree finish's candidate M, trust ADR Amendment S1B step 2) both build their merge here,
    so the two cannot drift: the same inputs give the same tree (S5)."""
    # Disable rerere: an integration-boundary merge must be deterministic — `_run_git` scrubs
    # GIT_CONFIG_GLOBAL so git falls back to the user's ~/.gitconfig, and a developer's rerere
    # cache could silently replay a stale resolution over a real conflict. We want a clean merge
    # or an explicit conflict (which then drives the rebase-retry), never a ghost resolution.
    cmd = ["git", "-C", str(cwd), "-c", "rerere.enabled=false"]
    if name:
        cmd += ["-c", f"user.name={name}"]
    if email:
        cmd += ["-c", f"user.email={email}"]
    if signing_key:
        cmd += [
            "-c",
            "gpg.format=ssh",
            "-c",
            f"user.signingkey={os.path.expanduser(signing_key)}",
            "-c",
            f"commit.gpgsign={'true' if sign else 'false'}",
        ]
    cmd += ["merge", "--no-ff", "-m", message or f"chore(merge): {branch}", branch]
    return cmd


def _abort_merge(cwd, output: str) -> None:
    """After a failed merge in ``cwd``: abort it, and raise :class:`MergePreconditionError` when
    it left no unmerged path (not a content conflict; reviewed work must not be bounced)."""
    unresolved = worktree._run_git(
        ["git", "-C", str(cwd), "diff", "--name-only", "--diff-filter=U"],
        check=False,
        capture=True,
    )
    worktree._run_git(["git", "-C", str(cwd), "merge", "--abort"], check=False, capture=True)
    if unresolved.returncode != 0 or not (unresolved.stdout or "").strip():
        raise MergePreconditionError(output)


def merge_no_ff(entry, branch, base, *, name="", email="", signing_key="", sign=False, message=""):
    """Integration-boundary merge: bring `branch` onto `base` in the hive's main clone with a
    real merge commit (`--no-ff`) — history preserved, never squashed. Checks out `base` first
    (refusing if the clone is dirty, so we never merge over someone's uncommitted work). Pass
    identity/signing overrides for an agent-mode merger; omit them to inherit the clone's git
    config (supervised). On content conflict the merge is aborted, leaving the clone clean and
    returning (rc, output). A dirty workspace, checkout refusal, or merge failure without
    unmerged paths raises MergePreconditionError; callers must not bounce reviewed work for it.

    Runs in the worktree that has `base` checked out (`clone_for_branch`): the main clone for a
    top-level land onto `main`, or the coordinator seat for a merge onto a container branch (which
    lives there, not the main clone) — see xn3o.6."""
    main = worktree.clone_for_branch(entry, base)
    issue = merge_workspace_issue(main, base, branch)
    if issue:
        raise MergePreconditionError(f"main clone {main} cannot merge: {issue}")
    if worktree.current_branch(main) != base:
        co = worktree._run_git(
            ["git", "-C", str(main), "checkout", base], check=False, capture=True
        )
        if co.returncode != 0:
            raise MergePreconditionError((co.stdout or "") + (co.stderr or ""))
    cmd = merge_command(
        main,
        branch,
        name=name,
        email=email,
        signing_key=signing_key,
        sign=sign,
        message=message,
    )
    res = worktree._run_git(cmd, check=False, capture=True)
    output = (res.stdout or "") + (res.stderr or "")
    if res.returncode != 0:
        _abort_merge(main, output)
    return res.returncode, output


@dataclass(frozen=True)
class ScratchMerge:
    """A scratch ``--no-ff`` merge (:func:`scratch_merge_no_ff`): its exit code and output, and
    on success the merge commit, its tree and its two parents (``""`` otherwise)."""

    returncode: int
    output: str
    commit: str = ""
    tree: str = ""
    parent: str = ""
    container: str = ""


def scratch_merge_no_ff(
    entry, branch, parent, *, name="", email="", signing_key="", sign=False, message=""
) -> ScratchMerge:
    """Build the ``--no-ff`` merge of ``branch`` onto the commit ``parent`` WITHOUT moving any
    branch: in a scratch worktree detached at ``parent`` (a marked ``verify-*`` checkout, removed
    on return), with :func:`merge_command` -- the land's own command -- so the result is the
    commit :func:`merge_no_ff` would write on the same inputs, up to its timestamps (trust ADR
    Amendment S1B step 2).  Never touches the main clone's checkout or any ref.

    A content conflict is aborted and returned (``returncode`` non-zero, no commit); a scratch
    checkout that cannot be made, or a merge failure with no unmerged path, raises
    :class:`MergePreconditionError` (reviewed work is never bounced for it).  A merge that makes
    no commit (``branch`` already in ``parent``) also raises it: there is no candidate."""
    main = registry.hive_dir(entry)
    tmp, rc = worktree._prepare_verify_worktree(main, entry, parent, "finish-exact")
    if tmp is None:
        raise MergePreconditionError(f"no scratch checkout of {parent[:12]} (exit {rc})")
    try:
        cmd = merge_command(
            tmp,
            branch,
            name=name,
            email=email,
            signing_key=signing_key,
            sign=sign,
            message=message,
        )
        res = worktree._run_git(cmd, check=False, capture=True)
        output = (res.stdout or "") + (res.stderr or "")
        if res.returncode != 0:
            _abort_merge(tmp, output)
            return ScratchMerge(res.returncode, output)
        commit = _ref_sha(tmp, "HEAD")
        tree = _ref_sha(tmp, "HEAD^{tree}")
        first, second = _ref_sha(tmp, "HEAD^1"), _ref_sha(tmp, "HEAD^2")
        if not (commit and tree and second) or first != _ref_sha(tmp, f"{parent}^{{commit}}"):
            raise MergePreconditionError(
                f"the scratch merge of {branch} onto {parent[:12]} made no merge commit"
            )
        return ScratchMerge(0, output, commit, tree, first, second)
    finally:
        worktree._run_git(
            ["git", "-C", str(main), "worktree", "remove", "--force", str(tmp)], check=False
        )
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        worktree._remove_verify_marker(tmp, marker_root=worktree._verify_marker_root(main))


def _ref_sha(main: Path, ref: str) -> str:
    """Full sha of `ref` in the hive's main clone ('' if it can't be resolved)."""
    res = worktree._run_git(["git", "-C", str(main), "rev-parse", ref], check=False, capture=True)
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def merge_conflict_paths(entry, branch, base) -> tuple[list[str], str]:
    """Run a NON-aborting `--no-ff` merge of `branch` into `base` purely to enumerate the
    conflicted paths (`git diff --name-only --diff-filter=U`) BEFORE aborting it — so a caller
    can decide whether every conflicted path is union-eligible. Always leaves the base clone
    clean on `base` (aborts the probe merge). Returns (conflicted_paths, output)."""
    main = worktree.clone_for_branch(entry, base)
    if worktree.current_branch(main) != base:
        worktree._run_git(["git", "-C", str(main), "checkout", base], check=False, capture=True)
    res = worktree._run_git(
        [
            "git",
            "-C",
            str(main),
            "-c",
            "rerere.enabled=false",
            "merge",
            "--no-ff",
            "--no-commit",
            branch,
        ],
        check=False,
        capture=True,
    )
    ures = worktree._run_git(
        ["git", "-C", str(main), "diff", "--name-only", "--diff-filter=U"],
        check=False,
        capture=True,
    )
    # Parsing is `beadhive_worktrees.parse_conflict_paths` (bh-qdezo.8, moved verbatim); the
    # probe merge and its abort are git-plumbing mechanics that stay here.
    paths = parse_conflict_paths(ures.stdout or "")
    worktree._run_git(["git", "-C", str(main), "merge", "--abort"], check=False, capture=True)
    return paths, (res.stdout or "") + (res.stderr or "")


def _all_union_eligible(paths, union_globs) -> bool:
    """True iff EVERY path matches at least one glob in `union_globs` (fnmatch). An empty
    `paths` is not eligible — there is nothing for the union driver to resolve.

    Thin forwarding wrapper: the algorithm itself is
    ``beadhive_worktrees.all_union_eligible`` (bh-qdezo.8, moved verbatim). Kept as a private
    module-level name since callers/tests still reach it as ``worktree_merge._all_union_eligible``.
    """
    return all_union_eligible(paths, union_globs)


def merge_with_union(entry, branch, base, union_globs, **idkw) -> tuple[int, str]:
    """`merge_no_ff` with git's built-in `union` merge driver activated for `union_globs` via a
    TRANSIENT `.git/info/attributes` in the main clone (`<glob> merge=union` lines). The attribute
    file is always removed — or, if one pre-existed, restored byte-for-byte — in a finally, so we
    never clobber a hand-maintained info/attributes. (rc, output) from the merge."""
    main = registry.hive_dir(entry)
    info = main / ".git" / "info"
    info.mkdir(parents=True, exist_ok=True)
    attrs = info / "attributes"
    had = attrs.exists()
    saved = attrs.read_text() if had else None
    try:
        # Rendering is `beadhive_worktrees.union_attributes_text` (bh-qdezo.8, moved
        # verbatim); writing the transient file and the merge itself stay git-plumbing mechanics.
        attrs.write_text(union_attributes_text(union_globs))
        return merge_no_ff(entry, branch, base, **idkw)
    finally:
        if had:
            attrs.write_text(saved or "")
        else:
            attrs.unlink(missing_ok=True)


def _try_union_tier(
    entry, branch, base, union_globs, validate_cmd, idkw, union_validate=None
) -> tuple[int, str, str]:
    """The bounded union tier. Precondition: the main clone is clean on `base` and the bead
    branch sits at its pre-merge tip. Returns (rc, out, how):
      - ("union") only when EVERY conflicted path is whitelisted, the union-driver merge lands,
        AND mandatory re-validation (clean_checkout with validate_cmd) passes.
      - ("conflict") on any other outcome, with the integration branch hard reset to its pre-union
        tip and the bead branch where it was — work is never lost.
    A validation that is red or refused undoes the union merge only while that discards nothing
    else (`undo_issue`). Otherwise the merge stands: red raises `UnionStandsRed`, and a refusal
    propagates as it is. Neither the bead branch nor its worktree is ever reset: this tier does not
    touch them. Nor is `base` after a union merge that failed: `merge_no_ff` aborted it already.
    A no-op (returns conflict immediately) when `union_globs` is empty."""
    if not union_globs:
        return 1, "", "conflict"
    main = worktree.clone_for_branch(entry, base)  # reset `base` where it lives (seat or clone)
    paths, dout = merge_conflict_paths(entry, branch, base)
    if not _all_union_eligible(paths, union_globs):
        return 1, dout, "conflict"

    pre_union = _ref_sha(main, base)  # snapshot integration tip to roll back to on failure
    rc, out = merge_with_union(entry, branch, base, union_globs, **idkw)
    if rc != 0:
        return rc, dout + out, "conflict"

    made = merged_tip(main, base, pre_union)
    vrc = 0
    try:
        if union_validate is not None:
            # Key model: the evaluator runs only the keys the union result invalidates, carrying
            # the rest from the pre-union tip; red resets exactly as the command path does.
            vrc = union_validate(pre_union, base, base)
        elif validate_cmd:
            vrc = worktree.clean_checkout(entry, base, validate_cmd, phase="union", target_ref=base)
    except Exception:
        # Refused before it started: no verdict, so no union result lands either (bh-fb9e9r). An
        # interrupt has already released the merge slot, so it resets nothing; the re-run finds
        # the unproven union merge and owes its validation.
        if not undo_issue(main, base, made, pre_union):
            worktree.reset_hard(main, pre_union)
        raise
    if vrc != 0:
        issue = undo_issue(main, base, made, pre_union)
        if issue:
            raise UnionStandsRed(vrc, issue)
        worktree.reset_hard(main, pre_union)  # never land a union result that fails validation
        return vrc, dout + out, "conflict"
    return 0, dout + out, "union"


def try_merge_rebase(
    entry,
    branch,
    base,
    target: Path,
    *,
    name="",
    email="",
    signing_key="",
    sign=False,
    message="",
    union_globs: tuple[str, ...] = (),
    validate_cmd: str = "",
    union_validate=None,
    tip: str = "",
) -> tuple[int, str, str]:
    """Integration merge with a bounded **rebase-then-retry** conflict recovery and an optional
    **bounded union tier**, returning (rc, output, how) where how ∈ {"clean", "rebased", "union"}
    on success.

    Strategy — recover the file-coupled-but-DAG-parallel case where the bead merely needs to
    *replay on a newer base* instead of being hand-serialized:
      1. Try a plain `--no-ff` merge. Clean → done (how="clean"), behaviour unchanged.
      2. On conflict the first merge already aborted (main left clean on `base`). Snapshot the
         bead branch behind a backup ref (like `refine` does), then `git rebase <base>` the bead
         branch in its worktree to replay its commits onto the newer base, and retry the merge.
         A clean retry with at least one replayed commit → done (how="rebased"). If Git drops
         every commit as already applied, restore the reviewed branch and fail closed: there is
         no distinct history left from which a child integration bubble could be created.
      3. **Union tier** (only when `union_globs` is non-empty): the rebase path did not resolve, so
         probe the conflicted paths from a non-aborting `--no-ff` merge. IFF *every* conflicted
         path matches a glob in `union_globs` (fnmatch), retry the merge with git's built-in
         `union` driver applied via a transient `.git/info/attributes` (keeps both sides of an
         append-only file), then run MANDATORY re-validation of the merged integration tip from a
         clean checkout (`validate_cmd`). Only a union merge that lands AND validates returns
         (0, out, "union"). Any path outside the whitelist, a union merge that still conflicts, or
         a failed re-validation hard-resets the integration branch to its pre-union tip, restores
         the bead branch from the backup ref, and falls through to the bounce.
      4. Otherwise it's a *real* conflict: restore the bead branch to its pre-rebase tip from the
         backup ref and surface a non-zero failure so the merger bounces it for rework. Work is
         never dropped — neither the integration branch nor the bead branch is left mutated.

    Steps 2-4 never discard uncommitted work in the bead's worktree (bh-ktxadq). The replay does
    not start over any, and one that finds some later is left as it is: both raise
    :class:`BeadWorktreeBusy`, with nothing landed and no verdict on the reviewed work. A plain
    merge (step 1) does not touch that worktree, so it lands whatever is being edited there.

    What replay actually fixes: a 3-way `--no-ff` merge resolves conflicts against the *old*
    merge-base, so a sibling's already-landed change (e.g. two coupled beads that both added the
    same import / boilerplate line, or a bead forked off a stale base) collides spuriously.
    Rebasing replays the bead's commits one-by-one onto the current tip — git may drop individual
    already-applied patches while retaining and landing the bead's unique work cleanly. It must
    not drop the entire reviewed range and then close the child without a bubble. The union tier
    catches the narrower append-only case (two beads each appending a different line at a
    whitelisted file's EOF) that no replay order resolves, while re-validation guards against
    landing a union-merged result that doesn't actually build/test.

    `target` is the bead branch's worktree (where the branch is checked out) — the rebase runs
    there since a branch can only be rebased where it lives. `union_globs` defaults to empty
    (union disabled ⇒ behaviour identical to before). Identity/signing kwargs match
    `merge_no_ff`.

    `tip` is the commit of `branch` the caller checked (its review approved it): then that commit,
    or the bead's own replay of it, is what every step merges, never whatever the branch has become
    meanwhile. A branch that left it raises :class:`BranchMoved` with nothing landed and the branch
    where it is. Empty merges the branch as it is."""
    idkw = dict(name=name, email=email, signing_key=signing_key, sign=sign, message=message)
    main = registry.hive_dir(entry)
    if tip:
        _guard_unmoved(main, branch, tip)
    checked = tip or branch
    rc, out = merge_no_ff(entry, checked, base, **idkw)
    if rc == 0:
        return 0, out, "clean"

    # Conflict: main is already aborted/clean on `base`. Snapshot, rebase, retry.
    if tip:
        _guard_unmoved(main, branch, tip)
    start = tip or _ref_sha(main, branch)
    _guard_replay(target, branch, base, start)
    worktree.backup_branch(entry, branch, worktree._session_id(), label="premerge")
    rrc, rout = worktree.rebase_onto(target, base)
    if rrc != 0:
        _end_stopped_replay(main, target, branch, base, start)
        urc, uout, uhow = _try_union_tier(
            entry, checked, base, union_globs, validate_cmd, idkw, union_validate
        )
        if uhow == "union":
            return urc, out + rout + uout, "union"
        return rrc, out + rout + uout, "conflict"

    # Git may report a successful rebase after dropping every reviewed patch because equivalent
    # content is already present on the newer base.  A subsequent `merge --no-ff` then says
    # "Already up to date" and creates no child integration bubble at all.  Treat that as a
    # conflict-shaped, recoverable bounce: the merger cannot close a child whose reviewed history
    # has no distinct commit left to attribute, and must restore the submitted branch unchanged.
    # Recognising the drop-everything outcome is `beadhive_worktrees.is_zero_delta_rebase`
    # (bh-qdezo.8, moved verbatim); reading the commit shas is git-plumbing mechanics.
    replayed = _ref_sha(main, branch)
    made = replayed if replayed_from(main, branch, replayed) == start else ""
    if is_zero_delta_rebase(worktree.commit_shas(entry, replayed, base)):
        why = (
            "zero-delta rebase dropped every reviewed child commit as already applied; "
            "refusing to close without an attributable no-ff integration bubble"
        )
        _undo_replay(target, branch, made, start, why)
        return 1, f"{out}{rout}\n{why}", "conflict"

    # The replay moved whatever the branch held when it began, and also a commit made in its
    # worktree while it ran. Only a replay of the checked commit alone may land.
    if tip and not made:
        raise BranchMoved(
            f"{branch} got other commits than {tip} while the merge replayed it; it is left "
            f"at {replayed[:12]}"
        )

    try:
        rc2, out2 = merge_no_ff(entry, replayed if tip else branch, base, **idkw)
    except MergePreconditionError as exc:
        _undo_replay(target, branch, made, start, str(exc).strip())
        raise
    if rc2 != 0:
        _undo_replay(target, branch, made, start, f"the replayed {branch} still conflicts")
        urc, uout, uhow = _try_union_tier(
            entry, checked, base, union_globs, validate_cmd, idkw, union_validate
        )
        if uhow == "union":
            return urc, out + rout + out2 + uout, "union"
        return rc2, out + rout + out2 + uout, "conflict"
    return 0, out2, "rebased"
