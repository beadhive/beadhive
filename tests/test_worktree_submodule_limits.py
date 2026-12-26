"""What the submodule check must not hold, what it must, and what its messages offer
(bh-wdb4f6)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import typer

from beadhive import precious, retire, worktree
from test_hive_retire import _add_managed_worktree, _make_clone, _register
from test_removal_discard import OPERATIONS, _claimed, beads
from test_work import _git, fakebd, hive
from test_worktree_precious_removal import DUMMY, _minted_host_identity
from test_worktree_submodules import (
    FILE_ALLOWED,
    SUB,
    _add_submodule,
    _commit_in,
    _commit_on_a_local_branch,
    _identify,
    _landing,
    _paste,
    _plain,
    _sha,
    _upstream,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

# fixtures, re-exported for pytest
__all__ = ["_minted_host_identity", "beads", "fakebd", "hive"]


def _tree(hive, fakebd):
    return _claimed(hive, fakebd, lambda tree: None)


def _held(tree):
    return worktree.removal_loss(worktree.config.load(), _entry(), tree)


def _entry():
    return worktree._resolve_entry(worktree.config.load(), "myrepo")


def _bare(tree) -> Path:
    return tree.parent.parent / f"remotes-{tree.name}" / "sub.git"


def _publish(tree, *, tag="") -> str:
    """Another clone pushes a commit to the submodule's remote, on a tag only or on ``main``."""
    other = _bare(tree).parent / f"other-{tag or 'main'}"
    if not other.exists():
        _git("clone", "-q", str(_bare(tree)), str(other), cwd=tree)
        _identify(other)
    sha = _commit_in(other, f"{tag or 'main'}-{len(list(other.iterdir()))}.txt")
    if tag:
        _git("tag", "-a", "-m", "release", tag, cwd=other)
    _git("push", "-q", "origin", tag or "main", cwd=other)
    return sha


def _by_url(tree) -> None:
    """git takes a depth from a URL only, not from a path."""
    _git("remote", "set-url", "origin", _bare(tree).as_uri(), cwd=tree / SUB)


def _shallow_behind_the_tip(tree) -> None:
    sub = tree / SUB
    _by_url(tree)
    _git("fetch", "-q", "--depth=1", "origin", cwd=sub)
    _publish(tree)
    _publish(tree)
    _git("fetch", "-q", "--depth=1", "origin", cwd=sub)
    assert _sha(sub) not in _git("rev-list", "--remotes", cwd=sub).stdout


def _tag_fetched(tree) -> None:
    sha = _publish(tree, tag="v1")
    _git("fetch", "-q", "--tags", "origin", cwd=tree / SUB)
    assert sha not in _git("rev-list", "--remotes", cwd=tree / SUB).stdout


def _tag_pinned(tree) -> None:
    _tag_fetched(tree)
    _git("checkout", "-q", "--detach", "v1", cwd=tree / SUB)
    _git("commit", "-q", "-am", "chore: pin the release", cwd=tree)


@pytest.mark.parametrize("leave", [_shallow_behind_the_tip, _tag_fetched, _tag_pinned])
def test_what_came_from_the_remote_holds_nothing(hive, fakebd, leave):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)

    leave(tree)

    assert not _held(tree)
    worktree.remove("myrepo", tree.name, True)
    assert not tree.exists()


@pytest.mark.parametrize("path", ["lib/objects", "lib/HEAD", "objects", "HEAD/sub"])
def test_a_submodule_path_that_looks_like_a_store_holds_nothing(hive, fakebd, path):
    tree = _tree(hive, fakebd)
    _add_submodule(tree, path=path)

    assert not _held(tree)
    sha = _commit_in(tree / path)
    _git("checkout", "-q", "--detach", "origin/main", cwd=tree / path)
    assert [loose.sha for loose in _held(tree).commits] == [sha]


def _commit_on_the_shallow_end(tree):
    _shallow_behind_the_tip(tree)
    return _commit_on_a_local_branch(tree)


def test_a_commit_on_a_shallow_end_is_held(hive, fakebd):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)

    sha = _commit_on_the_shallow_end(tree)

    assert [loose.sha for loose in _held(tree).commits] == [sha]


# -- a tag counts as the remote's only in a store with no sign of work -----------------------


def _run(sub, *commands) -> None:
    for command in commands:
        _git(*command.split(), cwd=sub)


def _write(sub, name, text="planted\n") -> None:
    (sub / name).write_text(text)
    _git("add", name, cwd=sub)


def _commit_as(subject):
    def make(sub):
        _write(sub, "work.txt")
        _git("commit", "-q", "-m", subject, cwd=sub)

    return make


def _from_a_side_branch(command):
    """A commit made on a branch, brought over by *command*, and the branch deleted."""

    def make(sub):
        _run(sub, "checkout -q -b side")
        _commit_as("side work")(sub)
        _run(sub, "checkout -q --detach origin/main", "commit -q --allow-empty -m base")
        _run(sub, command, "checkout -q --detach", "branch -q -D side")

    return make


def _commit_then(*commands):
    def make(sub):
        _commit_as("work")(sub)
        _run(sub, *commands)

    return make


def _amend(sub):
    _commit_as("work")(sub)
    _run(sub, "commit -q --amend -m again")


def _by_am(sub):
    _commit_as("work")(sub)
    patch = sub.parent.parent / f"{sub.name}.patch"
    patch.write_text(_git("format-patch", "-1", "--stdout", cwd=sub).stdout)
    _run(sub, "reset -q --hard origin/main", f"am -q {patch}")


def _by_pull(how):
    def make(sub):
        _run(sub, "checkout -q -b other")
        _commit_as("theirs")(sub)
        _run(sub, "checkout -q --detach origin/main")
        _write(sub, "mine.txt")
        _run(sub, "commit -q -m mine", f"pull -q {how} . other", "branch -q -D other")

    return make


#: ways to make a commit in the submodule; each is then held by the tag ``v9`` alone
MADE_HERE = {
    "commit": _commit_as("work"),
    "subject-like-a-finish": _commit_as("fix(finish): planted"),
    "subject-like-a-start": _commit_as("fix(start): planted"),
    "subject-like-fast-forward": _commit_as("Fast-forward"),
    "subject-like-a-checkout": _commit_as("checkout: planted"),
    "subject-like-a-clone": _commit_as("clone: planted"),
    "amend": _amend,
    "orphan": lambda sub: (
        _run(sub, "checkout -q --orphan new"),
        _commit_as("root")(sub),
        _run(sub, "checkout -q --detach", "branch -q -D new"),
    ),
    "merge": _from_a_side_branch("merge -q --no-ff side"),
    "squash": lambda sub: (
        _from_a_side_branch("merge -q --squash side")(sub),
        _run(sub, "commit -q -m squashed"),
    ),
    "cherry-pick": _from_a_side_branch("cherry-pick side"),
    "revert": _commit_then("revert --no-edit HEAD"),
    "rebase": _from_a_side_branch("rebase -q HEAD side"),
    "am": _by_am,
    "pull-merge": _by_pull("--no-rebase --no-edit"),
    "pull-rebase": _by_pull("--rebase"),
    "reset-away-and-back": _commit_then("reset -q --hard HEAD~1", "reset -q --hard HEAD@{1}"),
    "on-a-deleted-branch": _from_a_side_branch("checkout -q side"),
}


@pytest.mark.parametrize("way", list(MADE_HERE))
def test_a_commit_that_only_a_tag_holds_is_held_and_the_tag_named(hive, fakebd, way):
    tree = _tree(hive, fakebd)
    sub = _add_submodule(tree)
    _run(sub, "checkout -q --detach origin/main")

    MADE_HERE[way](sub)
    sha = _sha(sub)
    _run(sub, "tag v9", "checkout -q --detach origin/main")

    loss = _held(tree)
    assert [loose.sha for loose in loss.commits] == [sha]
    assert f"only the tag v9 holds this commit ({sha}); if the tag came" in loss.describe()


def _upstream_tag(sub) -> str:
    tree = sub.parents[len(Path(SUB).parts) - 1]
    sha = _publish(tree, tag="v1")
    _run(sub, "fetch -q --tags origin")
    return sha


def _cloned_and_checked_out(sub):
    _run(sub, "checkout -q --detach v1", "checkout -q -b mine", "checkout -q main")
    _run(sub, "switch -q --detach origin/main", "branch -q again")


def _fetched_again(sub):
    _publish(sub.parents[1])
    _run(sub, "fetch -q origin")  # writes logs/refs/remotes, which say nothing of work here


#: what leaves the store without a sign of work
NO_WORK = {"fetched-again": _fetched_again, "checkouts-and-branches": _cloned_and_checked_out}

#: signs of work that make nothing: an upstream tag is then held too
SIGNS = {
    "a-reset": lambda sub: _run(sub, "reset -q --hard HEAD"),
    "a-branch-moved": lambda sub: _run(sub, "branch -q other v1", "branch -q -f other HEAD"),
    "another-worktree": lambda sub: _run(sub, "worktree add -q --detach ../../../planted-wt"),
    "a-stash-ref": lambda sub: _run(sub, "update-ref refs/stash HEAD"),
    "no-clone-entry": lambda sub: _forget_the_clone(sub),
    "no-head-log": lambda sub: (_store(sub) / "logs" / "HEAD").unlink(),
}


def _store(sub) -> Path:
    return Path(_git("rev-parse", "--absolute-git-dir", cwd=sub).stdout.strip())


def _forget_the_clone(sub):
    log = _store(sub) / "logs" / "HEAD"
    _run(sub, "checkout -q --detach origin/main")
    log.write_text("".join(log.read_text().splitlines(keepends=True)[1:]))


@pytest.mark.parametrize("way", list(NO_WORK))
def test_an_upstream_tag_holds_nothing_in_a_store_with_no_sign_of_work(hive, fakebd, way):
    tree = _tree(hive, fakebd)
    sub = _add_submodule(tree)
    _upstream_tag(sub)

    NO_WORK[way](sub)

    assert not _held(tree).commits


@pytest.mark.parametrize("way", list(SIGNS))
def test_any_sign_of_work_holds_what_only_a_tag_reaches(hive, fakebd, way):
    tree = _tree(hive, fakebd)
    sub = _add_submodule(tree)
    sha = _upstream_tag(sub)

    SIGNS[way](sub)

    loss = _held(tree)
    assert sha in [loose.sha for loose in loss.commits]
    assert f"only the tag v1 holds this commit ({sha})" in loss.describe()


# -- what the message offers ----------------------------------------------------------------


def _single_branch(tree):
    ref = "+refs/heads/main:refs/remotes/origin/main"
    _git("config", "remote.origin.fetch", ref, cwd=tree / SUB)


def _commands(tree) -> tuple[str, str, str]:
    """The message, the copy on this machine and the push to the remote (or ``""``)."""
    message = _held(tree).describe()
    printed = message.split("`")[1::2]
    push = next((part for part in printed if " update-ref " in part), "")
    (copy,) = [part for part in printed if part != push]
    return message, copy, push


@pytest.mark.parametrize("clone", [_shallow_behind_the_tip, _single_branch])
def test_the_printed_push_releases_a_shallow_or_single_branch_clone(hive, fakebd, clone):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    clone(tree)
    _commit_on_a_local_branch(tree)

    _message, _copy, push = _commands(tree)
    _paste(push, tree.parent)

    assert not _held(tree)


def test_a_moved_pointer_takes_the_release_out_of_both_commands(hive, fakebd):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    _commit_in(tree / SUB)  # at HEAD, so the superproject's pointer moved

    message, copy, push = _commands(tree)

    dropped = "(then --discard is still needed; it drops only what else is listed here)"
    assert f"`{copy}` {dropped}" in message and f"`{push}` {dropped}" in message
    assert "releases the worktree" not in message


def test_a_long_list_is_cut_only_where_no_discard_is_offered(hive, fakebd):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    for number in range(25):
        (tree / SUB / f"n{number:02}.txt").write_text(f"planted {number}\\n")

    loss = _held(tree)

    assert "n24.txt" in loss.describe()
    assert "n24.txt" not in loss.describe(20)
    more = "and 5 more (`bh worktree status` prints all but edits hidden from git status)"
    assert more in loss.describe(20)


@pytest.mark.parametrize("flow", ["merge", "finish"])
def test_a_landing_names_every_file_before_it_offers_discard(hive, fakebd, capsys, flow):
    hidden: list[str] = []

    def leave(tree):
        for number in range(25):
            (tree / SUB / f"n{number:02}.txt").write_text(f"planted {number}\n")
        tracked = _git("ls-files", cwd=tree).stdout.splitlines()
        hidden.append(next(path for path in tracked if path not in (".gitmodules", SUB)))
        _git("update-index", "--assume-unchanged", hidden[0], cwd=tree)
        (tree / hidden[0]).write_text(DUMMY)

    _tree, _named, output = _landing(hive, fakebd, capsys, flow, (_plain, leave))

    names = [f"{SUB}/n{number:02}.txt" for number in range(25)]
    assert all(f"{name} (" in output for name in [*names, *hidden]), output
    assert f"{hidden[0]} (edited, hidden from git status)" in output, output
    assert "--discard" in output and " more (" not in output


def test_a_status_git_cannot_give_is_not_taken_for_clean(hive, fakebd):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    store = Path(_git("rev-parse", "--absolute-git-dir", cwd=tree).stdout.strip())
    (store / "index").write_text("planted junk\\n")

    assert not precious.clean_beside_submodules(tree)


def test_the_copy_on_this_machine_comes_first_and_says_what_it_releases(hive, fakebd):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    sha = _commit_on_a_local_branch(tree)

    message, copy, push = _commands(tree)

    assert message.index(copy) < message.index(push)
    assert f"`{copy}` (then --discard is still needed)" in message
    assert f"`{push}` (releases the worktree)" in message
    _paste(copy, tree.parent)
    assert _held(tree).commits  # the copy alone releases nothing
    bare = tree.parent / f"{tree.name}-{sha[:12]}.git"
    assert _git("cat-file", "-t", sha, cwd=bare).stdout.strip() == "commit"


def test_the_main_clones_store_takes_the_copy_and_releases(hive, fakebd):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    common = Path(_git("rev-parse", "--git-common-dir", cwd=tree).stdout.strip())
    shared = common / "modules" / SUB
    shared.parent.mkdir(parents=True)
    _git("clone", "-q", "--bare", str(_bare(tree)), str(shared), cwd=tree)
    _commit_on_a_local_branch(tree)
    _git("remote", "remove", "origin", cwd=tree / SUB)

    message, copy, push = _commands(tree)

    assert not push and str(shared) in copy
    assert f"`{copy}` (releases the worktree); it has no remote" in message
    _paste(copy, tree.parent)
    assert not _held(tree)


def test_origin_is_preferred_and_names_are_quoted_for_the_shell(hive, fakebd):
    tree = _tree(hive, fakebd)
    path = "lib/my sub; $(touch planted)"
    _add_submodule(tree, path=path)
    _git("remote", "add", "aaa", str(_bare(tree).parent / "nowhere.git"), cwd=tree / path)
    _git("checkout", "-q", "-b", "side", cwd=tree / path)
    sha = _commit_in(tree / path)
    _git("checkout", "-q", "main", cwd=tree / path)

    _message, copy, push = _commands(tree)

    assert " push origin " in push
    _paste(copy, tree.parent)
    _paste(push, tree.parent)
    assert not (tree.parent / "planted").exists() and not _held(tree)
    assert _git("cat-file", "-t", sha, cwd=_bare(tree)).stdout.strip() == "commit"


def test_control_characters_in_names_are_printed_escaped(hive, fakebd, capsys):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    (tree / SUB / "a\nb\x1b[2J.txt").write_text(DUMMY)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", tree.name)

    err = capsys.readouterr().err
    assert f"{SUB}/a\\nb\\x1b[2J.txt" in err and "\x1b" not in err


@pytest.mark.parametrize("dropped", [True, False], ids=["store-only", "checked-out"])
def test_a_store_name_that_is_not_utf8_does_not_stop_prune(hive, fakebd, capsys, dropped):
    tree = _tree(hive, fakebd)
    folder = tree.parent.parent / f"remotes-{tree.name}"
    folder.mkdir(parents=True)
    upstream = _upstream(folder, "sub")
    name = os.fsdecode(b"n\xff")
    add = ("submodule", "add", "-q", "--name", name, str(upstream), SUB)
    _git(*FILE_ALLOWED, *add, cwd=tree)
    _git("commit", "-q", "-m", "feat: add the submodule", cwd=tree)
    _identify(tree / SUB)
    sha = _commit_on_a_local_branch(tree)
    if dropped:  # only the store is left, so its name is all there is
        _git("rm", "-q", "-f", SUB, cwd=tree)
        _git("commit", "-q", "-m", "refactor: drop it", cwd=tree)

    message = _held(tree).describe()
    message.encode("utf-8")
    assert sha in message and ("n\\xff" if dropped else SUB) in message
    worktree.prune(hive="myrepo")

    assert tree.exists()
    (push,) = [part for part in message.split("`") if " update-ref " in part]
    _paste(push, tree.parent)
    assert not _held(tree)


# -- what --discard may not take ------------------------------------------------------------


def _superproject_edit_beside_submodule_work(tree) -> Path:
    _add_submodule(tree)
    _commit_on_a_local_branch(tree)
    edited = tree / ".gitmodules"
    edited.write_text(edited.read_text() + "# planted\n")
    return edited


def test_rm_discard_does_not_force_past_an_uncommitted_change(hive, fakebd, capsys):
    tree = _tree(hive, fakebd)
    edited = _superproject_edit_beside_submodule_work(tree)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", tree.name, discard=True)

    assert edited.read_text().endswith("# planted\n")


def test_rm_names_the_change_that_force_would_take(hive, fakebd, capsys):
    tree = _tree(hive, fakebd)
    _superproject_edit_beside_submodule_work(tree)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", tree.name)

    err = capsys.readouterr().err
    assert ".gitmodules (" in err and "--force --discard" in err


def test_untracked_files_a_config_hides_are_not_forced_away(hive, fakebd, capsys):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    _commit_on_a_local_branch(tree)
    _git("config", "status.showUntrackedFiles", "no", cwd=tree)
    (tree / "notes.txt").write_text(DUMMY)

    assert not precious.clean_beside_submodules(tree)


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_teardown_keeps_a_dirty_worktree_beside_submodule_work(world, beads, capsys, operation):
    clone, _remote = _make_clone()
    _register()
    tree = _add_managed_worktree(clone, "held", dirty=False)
    edited = _superproject_edit_beside_submodule_work(tree)
    _git("push", "-q", "-u", "origin", "wt/held", cwd=tree)

    assert retire.teardown_worktrees("mr", dry_run=True, discard=True).dirty == [str(tree)]
    with pytest.raises(typer.Exit):
        OPERATIONS[operation]("mr", discard=True)

    assert edited.read_text().endswith("# planted\n")


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_teardown_names_the_way_past_a_submodule_git_cannot_read(world, beads, capsys, operation):
    clone, _remote = _make_clone()
    _register()
    tree = _add_managed_worktree(clone, "held", dirty=False)
    _add_submodule(tree)
    (tree / SUB / ".git").write_text("gitdir: /nowhere/planted\n")
    _git("push", "-q", "-u", "origin", "wt/held", cwd=tree)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        OPERATIONS[operation]("mr", discard=False)

    captured = capsys.readouterr()
    output = captured.out + captured.err
    way = f"worktree rm {tree.name} --hive mr --force --discard"
    assert way in output and f"hive {operation} mr --discard" not in output, output
    worktree.remove("mr", tree.name, True, discard=True)
    OPERATIONS[operation]("mr", discard=False)
    assert not clone.exists()


# -- the list of submodules, and a .git that cannot be read ---------------------------------


def test_the_list_of_submodules_follows_the_index(hive, fakebd):
    tree = _tree(hive, fakebd)
    assert precious._links(tree) == ()

    _add_submodule(tree)
    assert precious._links(tree) == (SUB,)

    _git("rm", "-q", "-f", SUB, cwd=tree)
    assert precious._links(tree) == ()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_a_submodule_whose_dot_git_cannot_be_read_is_held(hive, fakebd):
    tree = _tree(hive, fakebd)
    _add_submodule(tree)
    pointer = tree / SUB / ".git"
    pointer.chmod(0)
    try:
        assert "submodule" in _held(tree).describe()
    finally:
        pointer.chmod(0o644)


def test_a_git_pointer_that_names_nothing_is_not_taken_for_a_folder(tmp_path):
    (tmp_path / ".git").write_text("gitdir:\n")

    with pytest.raises(ValueError, match="points nowhere"):
        precious._git_folder(tmp_path)
