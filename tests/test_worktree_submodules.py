"""What only a submodule holds is not removed with its worktree (bh-wdb4f6): a commit its
remote does not have, an uncommitted change and an ignored or untracked file worth keeping."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import typer

from beadhive import precious, work, worktree
from beadhive.modules.work.adapters import tracked_edits
from test_hive_retire import _add_managed_worktree, _make_clone, _register
from test_removal_discard import OPERATIONS, _abandon, _claimed, _released, beads
from test_work import (
    _TEMPLATE_EPIC,
    _commit,
    _git,
    _start_and_land_children,
    _wt,
    fakebd,
    hive,
)
from test_worktree_loose_commits import _stopped_rebase_with_autostash
from test_worktree_precious_removal import BEAD, DUMMY, _ignore, _minted_host_identity

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

# fixtures, re-exported for pytest
__all__ = ["_minted_host_identity", "beads", "fakebd", "hive"]

SUB = "lib/sub"
FILE_ALLOWED = ("-c", "protocol.file.allow=always")  # the "remotes" here are local folders


def _sha(tree, name="HEAD") -> str:
    return _git("rev-parse", name, cwd=tree).stdout.strip()


def _identify(repo) -> None:
    for key, value in (("user.name", "t"), ("user.email", "t@example.invalid")):
        _git("config", key, value, cwd=repo)
    _git("config", "commit.gpgsign", "false", cwd=repo)


def _commit_in(repo, name="work.txt", text="planted\n") -> str:
    (repo / name).write_text(text)
    _git("add", name, cwd=repo)
    _git("commit", "-q", "-m", f"add {name}", cwd=repo)
    return _sha(repo)


def _upstream(folder: Path, name: str, nested: Path | None = None) -> Path:
    """A bare repository holding one commit, the "remote" of a submodule."""
    seed, bare = folder / f"{name}-seed", folder / f"{name}.git"
    _git("init", "-q", "-b", "main", str(seed), cwd=folder)
    _identify(seed)
    (seed / ".gitignore").write_text(".env\n")
    _git("add", ".gitignore", cwd=seed)
    _git("commit", "-q", "-m", "seed", cwd=seed)
    if nested is not None:
        _git(*FILE_ALLOWED, "submodule", "add", "-q", str(nested), "inner", cwd=seed)
        _git("commit", "-q", "-m", "nest", cwd=seed)
    _git("clone", "-q", "--bare", str(seed), str(bare), cwd=folder)
    return bare


def _add_submodule(tree, *, nested=False, path=SUB) -> Path:
    """A submodule at *path*, committed and initialized: its store is under the
    worktree's own git folder, and its remote has everything."""
    folder = tree.parent.parent / f"remotes-{tree.name}"
    folder.mkdir(parents=True, exist_ok=True)
    inner = _upstream(folder, "inner") if nested else None
    upstream = _upstream(folder, "sub", inner)
    _git(*FILE_ALLOWED, "submodule", "add", "-q", str(upstream), path, cwd=tree)
    _git("commit", "-q", "-m", "feat: add the submodule", cwd=tree)
    _git(*FILE_ALLOWED, "submodule", "update", "-q", "--init", "--recursive", cwd=tree)
    sub = tree / path
    _identify(sub)
    if nested:
        _identify(sub / "inner")
    return sub


# -- a row is what the superproject commits (before review) and what is then left only in the
# submodule.  The second part, or else the first, returns what the message must name. -----------


def _detached_commit(tree):
    sub = tree / SUB
    _git("checkout", "-q", "--detach", cwd=sub)
    return _commit_in(sub)


def _commit_on_a_local_branch(tree):
    """Not checked out, so the superproject and the submodule are both clean."""
    sub = tree / SUB
    _git("checkout", "-q", "-b", "side", cwd=sub)
    sha = _commit_in(sub)
    _git("checkout", "-q", "main", cwd=sub)
    return sha


def _stash(tree):
    """Two entries; the older one is only in the stash's log."""
    sub = tree / SUB
    for text in ("older edit\n", "newer edit\n"):
        (sub / ".gitignore").write_text(text)
        _git("stash", "push", "-q", cwd=sub)
    return _sha(sub, "stash@{1}")


def _autostash(tree):
    """A rebase stopped inside the submodule: ``git status`` shows nothing there."""
    return _stopped_rebase_with_autostash(tree / SUB)


def _nested_commit(tree):
    inner = tree / SUB / "inner"
    _git("checkout", "-q", "-b", "side", cwd=inner)
    sha = _commit_in(inner)
    _git("checkout", "-q", "--detach", "main", cwd=inner)
    return sha


def _removed_from_the_index(tree):
    _add_submodule(tree)
    sha = _commit_on_a_local_branch(tree)
    _git("rm", "-q", "-f", SUB, cwd=tree)
    _git("commit", "-q", "-m", "refactor: drop the submodule", cwd=tree)
    assert not (tree / SUB).exists()
    return sha


def _embedded(tree):
    """A repository with its own ``.git`` folder, added to the superproject as it is."""
    folder = tree.parent.parent / f"remotes-{tree.name}"
    folder.mkdir(parents=True, exist_ok=True)
    upstream = _upstream(folder, "sub")
    _git("clone", "-q", str(upstream), SUB, cwd=tree)
    sub = tree / SUB
    _identify(sub)
    _git("add", SUB, cwd=tree)
    _git("commit", "-q", "-m", "feat: embed a repository", cwd=tree)
    assert (sub / ".git").is_dir()
    return _commit_on_a_local_branch(tree)


def _ignored_file(tree):
    (tree / SUB / ".env").write_text(DUMMY)
    return f"{SUB}/.env"


def _untracked_file(tree):
    (tree / SUB / "notes.txt").write_text(DUMMY)
    return f"{SUB}/notes.txt"


def _uncommitted_change(tree):
    (tree / SUB / ".gitignore").write_text("planted edit\n")
    return SUB


def _nested_ignored_file(tree):
    (tree / SUB / "inner" / ".env").write_text(DUMMY)
    return f"{SUB}/inner/.env"


def _cannot_be_read(tree):
    (tree / SUB / ".git").write_text("gitdir: /nowhere/planted\n")
    return SUB


def _leave_files(folder: Path, count: int = 2) -> str:
    """Files nothing has a copy of; returns the first one's name."""
    for number in range(count):
        (folder / f"n{number:02}.txt").write_text(f"planted {number}\n")
    return "n00.txt"


def _deinitialized_with_files(tree, count=2):
    _git("submodule", "deinit", "-q", "-f", SUB, cwd=tree)
    return f"{SUB}/{_leave_files(tree / SUB, count)}"


def _deinitialized_with_many_files(tree):
    return _deinitialized_with_files(tree, 25)


def _lost_dot_git(tree):
    (tree / SUB / ".git").unlink()
    return f"{SUB}/{_leave_files(tree / SUB)}"


def _nested_lost_dot_git(tree):
    (tree / SUB / "inner" / ".git").unlink()
    return f"{SUB}/inner/{_leave_files(tree / SUB / 'inner')}"


def _moved_pointer(tree):
    """Pushed, so only the superproject's record of it is missing."""
    _commit_in(tree / SUB)
    _git("push", "-q", "origin", "main", cwd=tree / SUB)
    return f"{SUB} (submodule commit that is not committed)"


def _staged_without_a_checkout(tree):
    """Staged, then deinitialized: the folder is empty and only the store's index has it."""
    (tree / SUB / "staged.txt").write_text("planted\n")
    _git("add", "staged.txt", cwd=tree / SUB)
    _git("submodule", "deinit", "-q", "-f", SUB, cwd=tree)
    assert _is_clean(tree) and not any((tree / SUB).iterdir())
    return SUB


def _is_clean(tree) -> bool:
    return not _git("status", "--porcelain", cwd=tree).stdout.strip()


def _hide_edit(repo, mark) -> None:
    """Mark a tracked file and edit it; no ``git status`` shows it."""
    _git("update-index", f"--{mark}", ".gitignore", cwd=repo)
    (repo / ".gitignore").write_text("planted hidden edit\n")
    assert _is_clean(repo)


def _hidden(mark, *, nested=False):
    def leave(tree):
        inner = ["inner"] if nested else []
        _hide_edit(tree.joinpath(SUB, *inner), mark)
        assert _is_clean(tree)
        return "/".join([SUB, *inner, ".gitignore"])

    return leave


def _marked_and_untouched(tree):
    _git("update-index", "--assume-unchanged", ".gitignore", cwd=tree / SUB)


def _sparse(tree):
    """A sparse checkout: the file is marked skip-worktree and is not there."""
    _git("sparse-checkout", "set", "--no-cone", "/nothing-of-that-name", cwd=tree / SUB)
    assert not (tree / SUB / ".gitignore").exists()
    assert _git("ls-files", "-v", cwd=tree / SUB).stdout.startswith("S ")


def _add_nested(tree):
    _add_submodule(tree, nested=True)


def _plain(tree):
    _add_submodule(tree)


def _nothing(tree):
    pass


COMMITS = {
    "detached-commit": (_plain, _detached_commit),
    "local-branch": (_plain, _commit_on_a_local_branch),
    "stash": (_plain, _stash),
    "rebase-autostash": (_plain, _autostash),
    "nested": (_add_nested, _nested_commit),
    "removed-from-the-index": (_removed_from_the_index, _nothing),
    "embedded": (_embedded, _nothing),
}
FILES = {
    "ignored": (_plain, _ignored_file),
    "untracked": (_plain, _untracked_file),
    "uncommitted": (_plain, _uncommitted_change),
    "nested-ignored": (_add_nested, _nested_ignored_file),
    "cannot-be-read": (_plain, _cannot_be_read),
    "hidden-assume-unchanged": (_plain, _hidden("assume-unchanged")),
    "hidden-skip-worktree": (_plain, _hidden("skip-worktree")),
    "nested-hidden-assume-unchanged": (_add_nested, _hidden("assume-unchanged", nested=True)),
    "nested-hidden-skip-worktree": (_add_nested, _hidden("skip-worktree", nested=True)),
    "deinitialized-with-files": (_plain, _deinitialized_with_files),
    "deinitialized-many-files": (_plain, _deinitialized_with_many_files),
    "lost-dot-git": (_plain, _lost_dot_git),
    "nested-lost-dot-git": (_add_nested, _nested_lost_dot_git),
    "moved-pointer": (_plain, _moved_pointer),
    "staged-without-checkout": (_plain, _staged_without_a_checkout),
}
HELD = COMMITS | FILES


def _arrange(tree, row) -> str:
    before, after = HELD[row]
    named = before(tree)
    return after(tree) or named


def _deinitialized(tree):
    _git("submodule", "deinit", "-q", "-f", SUB, cwd=tree)


def _also_in_the_main_clone(tree):
    """The same commit is in the main clone's store for this submodule, which stays."""
    sha = _commit_on_a_local_branch(tree)
    common = Path(_git("rev-parse", "--git-common-dir", cwd=tree).stdout.strip())
    twin = common / "modules" / SUB
    twin.parent.mkdir(parents=True, exist_ok=True)
    _git("clone", "-q", "--bare", str(tree / SUB), str(twin), cwd=tree)
    assert _git("cat-file", "-t", sha, cwd=twin).stdout.strip() == "commit"


AS_TODAY = {
    "pushed-and-clean": (_plain, _nothing),
    "not-initialized": (_plain, _deinitialized),
    "in-the-main-clone": (_plain, _also_in_the_main_clone),
    "no-submodule": (_nothing, _nothing),
    "marked-and-untouched": (_plain, _marked_and_untouched),
    "sparse-checkout": (_plain, _sparse),
}


def _on_main(main, before) -> None:
    """What the superproject commits for a row, leaving no store in the main clone."""
    if before in (_nothing, _removed_from_the_index):
        return
    folder = main.parent / "remotes-main"
    folder.mkdir()
    if before is _embedded:
        upstream = _upstream(folder, "sub")
        _git("config", "remote.planted.url", str(upstream), cwd=main)
        _git("clone", "-q", str(upstream), SUB, cwd=main)
        _git("add", SUB, cwd=main)
    else:
        inner = _upstream(folder, "inner") if before is _add_nested else None
        upstream = _upstream(folder, "sub", inner)
        _git(*FILE_ALLOWED, "submodule", "add", "-q", str(upstream), SUB, cwd=main)
    _git("commit", "-q", "-m", "feat: add the submodule", cwd=main)
    if before is _embedded:
        shutil.rmtree(main / SUB)
        (main / SUB).mkdir()
    else:
        _git("submodule", "deinit", "-q", "-f", SUB, cwd=main)
        shutil.rmtree(main / ".git" / "modules")


def _in_worktree(tree, before) -> str:
    """Give the worktree its own copy of the submodule; returns a commit it must name."""
    if before is _nothing:
        return ""
    if before is _removed_from_the_index:  # the store a removed submodule leaves behind
        folder = tree.parent.parent / f"remotes-{tree.name}"
        folder.mkdir(parents=True)
        upstream = _upstream(folder, "sub")
        work_copy = folder / "copy"
        _git("clone", "-q", str(upstream), str(work_copy), cwd=folder)
        _identify(work_copy)
        sha = _commit_in(work_copy)
        own = Path(_git("rev-parse", "--absolute-git-dir", cwd=tree).stdout.strip())
        shutil.copytree(work_copy / ".git", own / "modules" / SUB)
        return sha
    if before is _embedded:
        upstream = _git("config", "remote.planted.url", cwd=tree).stdout.strip()
        _git("clone", "-q", upstream, SUB, cwd=tree)
        _identify(tree / SUB)
        return _commit_on_a_local_branch(tree)
    _git(*FILE_ALLOWED, "submodule", "update", "-q", "--init", "--recursive", cwd=tree)
    _identify(tree / SUB)
    if before is _add_nested:
        _identify(tree / SUB / "inner")
    return ""


def _landing(hive, fakebd, capsys, flow, row):
    """prune, merge or finish on a worktree that holds the row's submodule."""
    before, after = row
    _ignore(hive)
    _on_main(hive.main, before)
    if flow == "finish":
        bead = _TEMPLATE_EPIC
        tree = _start_and_land_children(hive, fakebd, count=1)
        work.submit(bead=bead, as_="disp/lead", hive="myrepo")
        fakebd.resolve_review(bead)
    else:
        bead = BEAD
        fakebd.seed(BEAD, title="t")
        work.claim(bead=BEAD, as_="", hive="myrepo")
        tree = _wt(hive, BEAD)
        _commit(tree, "feat: the change")
        work.submit(bead=BEAD, hive="myrepo")
        fakebd.approve(BEAD)
    named = []

    def leave_unsaved():
        named.append(_in_worktree(tree, before))
        named.append(after(tree))

    if flow == "prune":
        work.merge(bead=BEAD, hive="myrepo", rm=False, molecule=False)
        classify = worktree._prune_classify

        def classify_then_leave(*args):
            result = classify(*args)  # it arrives after the classification, as prune rescans
            leave_unsaved()
            return result

        hive.monkeypatch.setattr(worktree, "_prune_classify", classify_then_leave)
        run = lambda: worktree.prune(hive="myrepo")  # noqa: E731
    else:
        leave_unsaved()
        if flow == "finish":
            run = lambda: work.finish(epic=bead, hive="myrepo")  # noqa: E731
        else:
            run = lambda: work.merge(bead=BEAD, hive="myrepo", rm=True, molecule=False)  # noqa: E731
    capsys.readouterr()
    run()
    out = capsys.readouterr()
    assert fakebd.beads[bead]["status"] == "closed", out
    return tree, named[1] or named[0], out.out + out.err


@pytest.mark.parametrize("flow", ["merge", "finish", "prune"])
@pytest.mark.parametrize("row", list(HELD))
def test_a_landing_keeps_a_worktree_for_what_its_submodule_holds(hive, fakebd, capsys, flow, row):
    tree, named, output = _landing(hive, fakebd, capsys, flow, HELD[row])

    assert tree.exists(), output
    assert named in output, output
    if row in COMMITS:
        assert "no remote branch" in output and "the submodule " in output, output


@pytest.mark.parametrize("flow", ["merge", "finish"])
@pytest.mark.parametrize("row", list(AS_TODAY))
def test_a_landing_removes_a_worktree_whose_submodules_hold_nothing(
    hive, fakebd, capsys, flow, row
):
    tree, _, output = _landing(hive, fakebd, capsys, flow, AS_TODAY[row])

    assert not tree.exists(), output


def _paste(command, cwd):
    pasted = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True)
    assert pasted.returncode == 0, pasted.stderr


@pytest.mark.parametrize("flow", ["merge", "finish"])
@pytest.mark.parametrize("row", list(COMMITS))
def test_the_printed_commands_save_the_commits_and_release_the_worktree(
    hive, fakebd, capsys, flow, row
):
    tree, sha, output = _landing(hive, fakebd, capsys, flow, HELD[row])
    printed = output.split("`")
    (save,) = [part for part in printed if part.startswith("git ") and " update-ref " in part]
    rm = next(part for part in printed if part.startswith("bh worktree rm"))
    assert sha in save
    # a commit at the submodule's HEAD also moved the pointer, which the superproject never got
    assert ("--discard" in rm) == (HELD[row][1] is _detached_commit)

    _paste(save, tree.parent)

    assert not precious.submodule_commits(tree)
    worktree.remove("myrepo", tree.name, "--force" in rm, discard="--discard" in rm)
    assert not tree.exists()


def test_a_submodule_without_a_remote_is_saved_beside_the_worktree(hive, fakebd, capsys):
    def local_only(tree):
        sha = _commit_on_a_local_branch(tree)
        _git("remote", "remove", "origin", cwd=tree / SUB)
        return sha

    tree, sha, output = _landing(hive, fakebd, capsys, "merge", (_plain, local_only))

    assert "it has no remote" in output and "--discard" in output, output
    (save,) = [part for part in output.split("`") if part.startswith("git init")]
    _paste(save, tree.parent)
    bare = tree.parent / f"{tree.name}-{sha[:12]}.git"
    assert _git("cat-file", "-t", sha, cwd=bare).stdout.strip() == "commit"


# -- the commands that refuse ---------------------------------------------------------------


def _objects(repo, *roots) -> set[str]:
    listed = _git("rev-list", "--objects", "--all", *roots, cwd=repo).stdout
    return {line.split()[0] for line in listed.splitlines()}


def _moved(tree) -> set[str]:
    def status(ignore):
        args = ("status", "--porcelain", "-z", f"--ignore-submodules={ignore}")
        return set(filter(None, _git(*args, cwd=tree).stdout.split("\0")))

    return {record[3:] for record in status("dirty") - status("all")}


def _unsaved(tree, main) -> tuple[dict, dict]:
    """What only this worktree has: files whose content neither the superproject's clone nor a
    submodule's remote holds, moved submodule pointers, and the commits of its stores that they
    do not hold."""
    saved = _objects(main)
    for remote in (tree.parent.parent / f"remotes-{tree.name}").glob("*.git"):
        saved |= _objects(remote)
    files = {}
    for path in tree.rglob("*"):
        if ".git" in path.parts or path.is_symlink() or not path.is_file():
            continue
        blob = _git("hash-object", "--no-filters", str(path), cwd=main).stdout.strip()
        if blob not in saved:
            files[path.relative_to(tree).as_posix()] = blob
    files |= dict.fromkeys(_moved(tree))  # no content to be held by a commit
    own = Path(_git("rev-parse", "--absolute-git-dir", cwd=tree).stdout.strip())
    stores = {head.parent for head in (own / "modules").rglob("HEAD") if head.parent.name != "logs"}
    stores = {store for store in stores if (store / "objects").is_dir()}
    stores |= {dot for dot in tree.rglob(".git") if dot.is_dir()}
    commits = {}  # by commit, what it reaches, the content it holds, and its submodule
    for store in stores:
        inside = store.parent if store.is_relative_to(tree) else store
        name = inside.relative_to(tree if store.is_relative_to(tree) else own / "modules")
        at = (f"--git-dir={store}", f"--work-tree={store}")
        roots = ["HEAD"]
        if (store / "logs" / "refs" / "stash").is_file():
            roots += _git(*at, "log", "-g", "--format=%H", "refs/stash", cwd=main).stdout.split()
        for sha in _git(*at, "rev-list", "--all", *roots, cwd=main).stdout.split():
            if sha not in saved:
                reached = set(_git(*at, "rev-list", sha, cwd=main).stdout.split())
                held = set(_git(*at, "ls-tree", "-r", sha, cwd=main).stdout.split())
                commits[sha] = (reached, held, name.as_posix().replace("/modules/", "/"))
    return files, commits


def _all_named(refusal: str, files, commits) -> None:
    """Nothing that is gone may be missing from the refusal."""
    named = set(re.findall(r"\b[0-9a-f]{40}\b", refusal)) & set(commits)
    reached = set().union(*(commits[sha][0] for sha in named))
    in_named_commits = set().union(*(commits[sha][1] for sha in named))
    unread = set(re.findall(r"[:,] ([^ ,]+) \(submodule that cannot be read", refusal))

    def excused(path: str) -> bool:
        return any(path == folder or path.startswith(f"{folder}/") for folder in unread)

    for path, blob in files.items():
        if blob in in_named_commits or excused(path):
            continue  # the named commit holds it, or its submodule is named as a whole
        assert re.search(rf"[:,] {re.escape(path)} \(", refusal), (path, refusal[-2000:])
    for sha, (_reached, _held, name) in commits.items():
        assert sha in reached or excused(name), (sha, refusal[-2000:])


def _refused_then_discarded(capsys, run, tree, named, main):
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        run(discard=False)
    captured = capsys.readouterr()
    assert tree.exists() and named in captured.out + captured.err, captured
    gone = _unsaved(tree, main)
    run(discard=True)
    assert not tree.exists()
    _all_named(captured.out + captured.err, *gone)


@pytest.mark.parametrize("row", list(HELD))
def test_abandon_rm_refuses_for_a_submodule_until_discarded(hive, fakebd, capsys, monkeypatch, row):
    tree = _released(hive, fakebd, monkeypatch)
    named = _arrange(tree, row)
    fakebd.states.pop(BEAD, None)

    run = lambda discard: _abandon(discard=discard)  # noqa: E731
    _refused_then_discarded(capsys, run, tree, named, hive.main)


@pytest.mark.parametrize("row", list(HELD))
def test_the_rm_command_printed_by_a_refusal_works(hive, fakebd, capsys, row):
    tree = _claimed(hive, fakebd, lambda t: None)
    named = _arrange(tree, row)
    capsys.readouterr()

    # a tree git cannot read at all is refused one step earlier, which --force gets past
    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", tree.name, row == "cannot-be-read")

    err = capsys.readouterr().err
    assert tree.exists() and named in err, err
    command = next(part for part in err.split("`") if "--discard" in part and "rm " in part)
    gone = _unsaved(tree, hive.main)
    worktree.remove("myrepo", tree.name, "--force" in command, discard=True)
    assert not tree.exists()
    _all_named(err, *gone)


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
@pytest.mark.parametrize("row", list(HELD))
def test_hive_teardown_refuses_for_a_submodule_until_discarded(
    world, beads, capsys, operation, row
):
    clone, _remote = _make_clone()
    _register()
    tree = _add_managed_worktree(clone, "held", dirty=False)
    named = _arrange(tree, row)
    _git("push", "-q", "-u", "origin", "wt/held", cwd=tree)  # the gate has nothing else to say

    def teardown(discard):
        OPERATIONS[operation]("mr", discard=discard)

    if row == "cannot-be-read":  # git cannot say what the tree is: it stays, --discard or not
        for discard in (False, True):
            capsys.readouterr()
            with pytest.raises(typer.Exit):
                teardown(discard)
            assert tree.exists()
        return
    _refused_then_discarded(capsys, teardown, tree, named, clone)


@pytest.mark.parametrize(
    "row",
    [
        "local-branch",
        "removed-from-the-index",
        "ignored",
        "hidden-skip-worktree",
        "deinitialized-with-files",
        "lost-dot-git",
        "staged-without-checkout",
    ],
)
def test_purge_refuses_for_what_the_main_clones_submodules_hold(world, beads, capsys, row):
    clone, _remote = _make_clone()
    _register()
    named = _arrange(clone, row)
    _git("push", "-q", "origin", "main", cwd=clone)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        OPERATIONS["retire"]("mr", purge=True)

    captured = capsys.readouterr()
    assert clone.exists() and named in captured.out + captured.err, captured
    OPERATIONS["retire"]("mr", purge=True, discard=True, confirm=True)
    assert not clone.exists()


@pytest.mark.parametrize(
    "row",
    ["ignored", "hidden-assume-unchanged", "deinitialized-many-files", "staged-without-checkout"],
)
def test_status_shows_a_worktree_held_for_a_submodule_file(hive, fakebd, row):
    tree = _claimed(hive, fakebd, lambda t: None)
    named = _arrange(tree, row)

    (held,) = [r for r in worktree.status_rows(hive="myrepo") if r.bead_id == tree.name]

    assert named in [item.path for item in held.precious]


def test_a_nested_store_of_a_removed_submodule_is_asked_about(hive, fakebd, capsys):
    tree = _claimed(hive, fakebd, lambda t: None)
    _add_nested(tree)
    sha = _nested_commit(tree)
    _git("rm", "-q", "-f", SUB, cwd=tree)
    _git("commit", "-q", "-m", "refactor: drop the submodule", cwd=tree)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", tree.name)

    assert tree.exists() and sha in capsys.readouterr().err


def test_an_unreadable_submodule_is_held_when_the_superproject_ignores_it(hive, fakebd, capsys):
    """With ``ignore = all`` git never looks inside, so only this check can say so."""
    tree = _claimed(hive, fakebd, lambda t: None)
    _add_submodule(tree)
    _git("config", "-f", ".gitmodules", f"submodule.{SUB}.ignore", "all", cwd=tree)
    _git("commit", "-q", "-am", "chore: ignore the submodule", cwd=tree)
    store = Path(_git("rev-parse", "--absolute-git-dir", cwd=tree / SUB).stdout.strip())
    (store / "index").write_text("planted junk\n")
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", tree.name)

    assert tree.exists() and "submodule that cannot be read" in capsys.readouterr().err


def test_a_submodule_whose_marked_files_cannot_be_checked_is_held(
    hive, fakebd, capsys, monkeypatch
):
    tree = _claimed(hive, fakebd, lambda t: None)
    _add_submodule(tree)
    check = tracked_edits.hidden_edits

    def cannot_in_the_submodule(clone, **kwargs):
        if Path(clone).as_posix().endswith(SUB):
            raise OSError("planted failure")
        return check(clone, **kwargs)

    monkeypatch.setattr(tracked_edits, "hidden_edits", cannot_in_the_submodule)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", tree.name)

    assert tree.exists()
    assert "submodule that cannot be read: OSError" in capsys.readouterr().err
