"""Removing a worktree keeps edits that ``git status`` does not show (bh-0vrrr3).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``. A file marked assume-unchanged or
skip-worktree can be edited without ``git status`` saying so, and ``git worktree remove`` then
deletes the edit. Every planted file holds a dummy value.

| Outcome | Test |
|---|---|
| A bead merge keeps the tree and names the file | ``*_a_merge_*`` |
| A group merge does | ``*_group_merge_*`` |
| ``finish``, ``prune``, ``worktree rm`` do | ``*_finish_*``, ``*_prune_*``, ``*_rm_*`` |
| ``abandon --rm`` does, and changes nothing | ``*_abandon_*`` |
| ``hive retire`` and ``reclaim`` do, for a worktree and a purged clone | ``*_hive_teardown_*`` |
| ``worktree local-reclaim`` does | ``*_local_reclaim_*`` |
| Marked and unedited, or skip-worktree and absent, or sparse: removed | ``*_nothing_edited_*`` |
| No git setting or conversion holds an untouched tree or hides an edit | ``*_setting_*`` |
"""

from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import typer

from beadhive import host, work, worktree
from beadhive import worktree_local_reclaim as lr
from beadhive.modules.work.adapters import tracked_edits
from test_removal_discard import OPERATIONS, _hive_with_trees, _untouched, beads
from test_work import _TEMPLATE_EPIC, _git, _submit_and_approve_batch, _wt, fakebd, hive
from test_worktree_local_reclaim import FakeTmpfs, git_env
from test_worktree_local_reclaim import hive as reclaim_hive_tree
from test_worktree_precious_removal import BEAD, DUMMY, _bead, _epic

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["beads", "fakebd", "git_env", "hive", "reclaim_hive_tree"]

MARKS = ["assume-unchanged", "skip-worktree"]


def _way_on(mark: str, words: str) -> str:
    """The command a refusal that ``git status`` cannot explain says to go on with."""
    return f"`git update-index --no-{mark} -- {words}`"


@pytest.fixture(autouse=True)
def _minted_host_identity(monkeypatch):
    host.mint_if_needed()
    for key in [k for k in os.environ if k.startswith("GIT_") and k != "GIT_WORKSPACE"]:
        monkeypatch.delenv(key)


def _mark(tree: Path, mark: str, path: str) -> None:
    _git("update-index", f"--{mark}", path, cwd=tree)


def _hide_edit(tree: Path, mark: str, path: str) -> None:
    """Mark ``path`` and edit it; ``git status`` must be silent, or the case proves nothing."""
    _mark(tree, mark, path)
    (tree / path).write_text(DUMMY)
    assert not _git("status", "--porcelain", cwd=tree).stdout.strip()


def _kept(tree: Path, output: str, path: str) -> None:
    assert (tree / path).read_text() == DUMMY, output
    assert f"{path} (edited, hidden from git status)" in output, output
    assert DUMMY.strip() not in output


def _output(capsys) -> str:
    captured = capsys.readouterr()
    return captured.out + captured.err


@pytest.mark.parametrize("mark", MARKS)
def test_a_merge_keeps_a_hidden_edit(hive, fakebd, capsys, mark):
    tree = _bead(hive, fakebd)
    _hide_edit(tree, mark, "change.txt")
    capsys.readouterr()

    # ``--rm`` unset: ``worktrees.reclaim_on_merge`` decides, and it is on by default
    work.merge(bead=BEAD, hive="myrepo", rm=None, molecule=False)

    assert fakebd.beads[BEAD]["status"] == "closed"
    output = _output(capsys)
    _kept(tree, output, "change.txt")
    assert f"worktree rm {BEAD} --hive mr --discard" in output


@pytest.mark.parametrize("mark", MARKS)
def test_a_group_merge_keeps_a_hidden_edit(hive, fakebd, capsys, mark):
    tree = _submit_and_approve_batch(hive, fakebd)
    _hide_edit(tree, mark, "a.txt")
    capsys.readouterr()

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo", rm=None, molecule=False)

    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    _kept(tree, _output(capsys), "a.txt")


@pytest.mark.parametrize("mark", MARKS)
def test_a_finish_keeps_a_hidden_edit(hive, fakebd, capsys, mark):
    seat = _epic(hive, fakebd)
    path = _git("ls-files", cwd=seat).stdout.splitlines()[0]
    _hide_edit(seat, mark, path)
    capsys.readouterr()

    work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")

    assert fakebd.beads[_TEMPLATE_EPIC]["status"] == "closed"
    _kept(seat, _output(capsys), path)


@pytest.mark.parametrize("mark", MARKS)
def test_a_prune_keeps_a_hidden_edit(hive, fakebd, capsys, mark):
    tree = _bead(hive, fakebd)
    _hide_edit(tree, mark, "change.txt")
    work.merge(bead=BEAD, hive="myrepo", rm=False, molecule=False)
    capsys.readouterr()

    worktree.prune(hive="myrepo")

    _kept(tree, _output(capsys), "change.txt")


@pytest.mark.parametrize("force", [False, True], ids=["plain", "force"])
def test_a_worktree_rm_keeps_a_hidden_edit_until_discard(hive, fakebd, capsys, force):
    tree = _bead(hive, fakebd)
    _hide_edit(tree, "assume-unchanged", "change.txt")
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", BEAD, force)

    _kept(tree, _output(capsys), "change.txt")
    worktree.remove("myrepo", BEAD, force, discard=True)
    assert not tree.exists()


@pytest.mark.parametrize("mark", MARKS)
def test_an_abandon_rm_keeps_a_hidden_edit(hive, fakebd, capsys, monkeypatch, mark):
    fakebd.seed(BEAD, title="t")
    work.claim(bead=BEAD, as_="", hive="myrepo")
    tree = _wt(hive, BEAD)
    path = _git("ls-files", cwd=tree).stdout.splitlines()[0]
    _hide_edit(tree, mark, path)
    monkeypatch.setenv("BH_DEV", fakebd.beads[BEAD]["assignee"])
    work.abandon(bead=BEAD, hive="myrepo", rm=False, discard=False)
    before = dict(fakebd.beads[BEAD])
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.abandon(bead=BEAD, hive="myrepo", rm=True, discard=False)

    assert fakebd.beads[BEAD] == before
    _kept(tree, _output(capsys), path)


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
@pytest.mark.parametrize("where", ["worktree", "purged-clone"])
def test_a_hive_teardown_keeps_a_hidden_edit(world, beads, capsys, operation, where):
    clone, clean, tree = _hive_with_trees(lambda t: None)
    target = tree if where == "worktree" else clone
    path = _git("ls-files", cwd=target).stdout.splitlines()[0]
    _hide_edit(target, "assume-unchanged", path)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        OPERATIONS[operation]("mr", purge=where == "purged-clone")

    _untouched(clone, clean, tree)
    _kept(target, _output(capsys), path)


def _reclaim(hive, *extra):
    out = io.StringIO()
    argv = ["--root", str(hive.root), "--json", *extra]
    lr.main(argv, ports=FakeTmpfs(hive).ports(), out=out, err=io.StringIO())
    return {Path(row["path"]).name: row for row in json.loads(out.getvalue())["targets"]}


@pytest.mark.parametrize("mark", MARKS)
def test_a_local_reclaim_keeps_a_hidden_edit(reclaim_hive_tree, mark):
    tree = reclaim_hive_tree.leaves["landed-a"]
    _hide_edit(tree, mark, "README")

    rows = _reclaim(reclaim_hive_tree)

    assert (tree / "README").read_text() == DUMMY
    assert rows["landed-a"]["status"] == lr.KEPT and "dirty" in rows["landed-a"]["reasons"]
    assert "README" in rows["landed-a"]["detail"]
    assert rows["landed-b"]["status"] == lr.REMOVED


# -- the detection itself ------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path, git_env):
    root = tmp_path / "repo"
    root.mkdir()
    _git("init", "-q", cwd=root)
    # the gate's isolated home has no identity to inherit
    _git("config", "user.name", "Test", cwd=root)
    _git("config", "user.email", "test@example.invalid", cwd=root)
    for name in ("app.cfg", "dir/in.txt", "out/side.txt"):
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_bytes(b"one\ntwo\n")
    _git("add", ".", cwd=root)
    _git("commit", "-qm", "base", cwd=root)
    return root


def _sparse(repo, *extra):
    _git("sparse-checkout", "set", "--cone", *extra, "dir", cwd=repo)
    assert not (repo / "out" / "side.txt").exists()


@pytest.mark.parametrize("extra", [(), ("--sparse-index",)], ids=["full-index", "sparse-index"])
def test_a_sparse_checkout_with_nothing_edited_is_not_held(repo, extra):
    _sparse(repo, *extra)

    assert tracked_edits.hidden_edits(repo) == []


@pytest.mark.parametrize("mark", MARKS)
def test_a_marked_file_with_nothing_edited_or_absent_is_not_held(repo, mark):
    _mark(repo, mark, "app.cfg")
    assert tracked_edits.hidden_edits(repo) == []
    os.utime(repo / "app.cfg", ns=(1, 1))  # touched, the same content
    assert tracked_edits.hidden_edits(repo) == []
    (repo / "app.cfg").unlink()  # nothing there for a removal to delete
    assert tracked_edits.hidden_edits(repo) == []


def test_a_marked_file_written_into_a_sparse_checkout_is_named(repo):
    """Git itself drops the mark from such a file unless told files are expected there."""
    _sparse(repo)
    _git("config", "sparse.expectFilesOutsideOfPatterns", "true", cwd=repo)
    (repo / "out").mkdir()
    (repo / "out" / "side.txt").write_text(DUMMY)

    assert tracked_edits.hidden_edits(repo) == ["out/side.txt"]


def _lying_fsmonitor(repo):
    """A monitor that reports nothing changed, ever."""
    hook = repo / ".git" / "fsmonitor-quiet"
    hook.write_text("#!/bin/sh\nprintf 'token\\0'\n")
    hook.chmod(0o755)
    _git("config", "core.fsmonitor", str(hook), cwd=repo)


def _clean_filter(repo):
    """A clean filter whose round trip changes the bytes: the file differs, nobody touched it."""
    _git("config", "filter.up.clean", "tr a-z A-Z", cwd=repo)
    _git("config", "filter.up.smudge", "cat", cwd=repo)
    (repo / ".git" / "info" / "attributes").write_text("app.cfg filter=up\n")


def _crlf(repo):
    _git("config", "core.autocrlf", "true", cwd=repo)
    (repo / "app.cfg").unlink()
    _git("checkout", "--", "app.cfg", cwd=repo)
    assert b"\r\n" in (repo / "app.cfg").read_bytes()


SETTINGS = {
    "plain": lambda repo: None,
    "fsmonitor": _lying_fsmonitor,
    "untracked-cache": lambda repo: _git("config", "core.untrackedCache", "true", cwd=repo),
    "ignore-stat": lambda repo: _git("config", "core.ignoreStat", "true", cwd=repo),
    "crlf": _crlf,
    "clean-filter": _clean_filter,
}


@pytest.mark.parametrize("mark", MARKS)
@pytest.mark.parametrize("setting", list(SETTINGS))
def test_no_setting_holds_an_untouched_tree_or_hides_an_edit(repo, mark, setting):
    SETTINGS[setting](repo)
    _git("status", cwd=repo)  # lets the setting write what it keeps in the index
    _mark(repo, mark, "app.cfg")

    assert tracked_edits.hidden_edits(repo) == []

    (repo / "app.cfg").write_text(DUMMY)
    assert tracked_edits.hidden_edits(repo) == ["app.cfg"]


@pytest.mark.parametrize("mark", MARKS)
def test_a_same_size_edit_in_the_setting_of_a_racy_index_is_named(repo, mark):
    """The edit keeps the size and the time, and the index is no newer than the file: only the
    content tells. ``core.trustctime`` off takes away the one other sign."""
    _git("config", "core.trustctime", "false", cwd=repo)
    stamp = 1_700_000_000_000_000_000  # long past, so only the index's own time makes it racy
    os.utime(repo / "app.cfg", ns=(stamp, stamp))
    _git("update-index", "--refresh", cwd=repo)
    _mark(repo, mark, "app.cfg")
    os.utime(repo / ".git" / "index", ns=(stamp, stamp))
    (repo / "app.cfg").write_bytes(b"two\none\n")
    os.utime(repo / "app.cfg", ns=(stamp, stamp))

    assert tracked_edits.hidden_edits(repo) == ["app.cfg"]


def test_a_check_that_cannot_run_raises(repo):
    _mark(repo, "assume-unchanged", "app.cfg")
    shutil.rmtree(repo / ".git" / "objects")

    with pytest.raises(Exception):  # noqa: B017 - any failure keeps the tree
        tracked_edits.hidden_edits(repo)


# -- a whole merge with nothing edited -----------------------------------------------------------


@pytest.mark.parametrize("state", [*MARKS, "sparse"])
def test_a_merge_removes_a_tree_with_nothing_edited(hive, fakebd, capsys, state):
    tree = _bead(hive, fakebd)
    if state == "sparse":
        _git("sparse-checkout", "set", "--no-cone", "/change.txt", cwd=tree)
        assert not (tree / "README.md").exists()
    else:
        _mark(tree, state, "change.txt")
        _mark(tree, state, "README.md")
        (tree / "README.md").unlink()  # absent: nothing there to lose

        _git("update-index", f"--no-{state}", "README.md", cwd=tree)
        _git("checkout", "--", "README.md", cwd=tree)
        _mark(tree, state, "README.md")
    capsys.readouterr()

    work.merge(bead=BEAD, hive="myrepo", rm=None, molecule=False)

    assert not tree.exists(), _output(capsys)


# -- writes that would overwrite a hidden edit (``is_clean`` alone let them) ----------------------


@pytest.fixture
def behind(repo):
    """``repo`` on ``work``, one commit behind ``main``, which left ``app.cfg`` alone: a reset to
    ``main`` overwrites a marked ``app.cfg`` without a word."""
    _git("checkout", "-qb", "work", cwd=repo)
    _git("checkout", "-qb", "ahead", cwd=repo)
    (repo / "dir" / "in.txt").write_text("three\n")
    _git("commit", "-qam", "more", cwd=repo)
    _git("checkout", "-q", "work", cwd=repo)
    _hide_edit(repo, "assume-unchanged", "app.cfg")
    return repo


def test_a_stale_child_with_a_hidden_edit_is_not_re_pointed(behind, monkeypatch, capsys):
    monkeypatch.setattr(worktree, "measuring_base", lambda *_a: "ahead")
    monkeypatch.setattr(worktree, "history", lambda *_a: (0, []))

    worktree._repoint_if_stale({}, {}, behind, "work", behind, "mr-1")

    assert (behind / "app.cfg").read_text() == DUMMY
    output = _output(capsys)
    assert _way_on("assume-unchanged", "app.cfg") in output


def test_a_seat_with_a_hidden_edit_is_not_refreshed(behind, monkeypatch, capsys):
    monkeypatch.setattr(worktree.registry, "hive_dir", lambda _entry: behind)
    monkeypatch.setattr(worktree, "clone_for_branch", lambda *_a: behind)

    outcome = worktree.refresh_container({}, "work", "ahead")

    assert outcome.status == "dirty" and "app.cfg" in outcome.detail
    assert _way_on("assume-unchanged", "app.cfg") in outcome.detail
    assert (behind / "app.cfg").read_text() == DUMMY
    assert (behind / "dir" / "in.txt").read_bytes() == b"one\ntwo\n"


def test_a_refine_refuses_a_hidden_edit(hive, fakebd, capsys):
    tree = _bead(hive, fakebd)
    _hide_edit(tree, "assume-unchanged", "change.txt")
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.refine(bead=BEAD, plan="", autosquash=True, since="", dry_run=False, hive="myrepo")

    output = _output(capsys)
    assert _way_on("assume-unchanged", "change.txt") in output


# -- the commands that say how to go on -----------------------------------------------------------


@pytest.mark.parametrize(
    "marked",
    [("assume-unchanged",), ("skip-worktree",), ("assume-unchanged", "skip-worktree")],
    ids="+".join,
)
@pytest.mark.parametrize("name", ["plain.cfg", "-dash.cfg", "two words; $(no).cfg", "*.cfg"])
def test_the_printed_commands_show_the_edit_to_git(repo, name, marked):
    (repo / name).write_bytes(b"one\n")
    _git("add", "--", f":(literal){name}", cwd=repo)
    _git("commit", "-qm", "a name", cwd=repo)
    for mark in marked:
        _git("update-index", f"--{mark}", "--", name, cwd=repo)
    (repo / name).write_text(DUMMY)

    note = worktree.hidden_edit_note(repo)

    assert "names are relative to the worktree root" in note
    commands = note.split("`")[1::2]
    assert commands == [_way_on(mark, shlex.quote(name)).strip("`") for mark in marked]
    for command in commands:
        subprocess.run(command, shell=True, cwd=repo, check=True)
    assert _git("status", "--porcelain", "-z", cwd=repo).stdout == f" M {name}\0"


# -- file modes -----------------------------------------------------------------------------------


@pytest.mark.parametrize("mark", MARKS)
def test_a_mode_change_on_a_marked_file_is_named(repo, mark):
    _mark(repo, mark, "app.cfg")
    (repo / "app.cfg").chmod(0o755)

    assert tracked_edits.hidden_edits(repo) == ["app.cfg"]


@pytest.mark.parametrize("mark", MARKS)
def test_a_lost_exec_bit_is_no_edit_where_git_ignores_modes(repo, mark):
    (repo / "app.cfg").chmod(0o755)
    _git("commit", "-qam", "executable", cwd=repo)
    _git("config", "core.fileMode", "false", cwd=repo)
    _mark(repo, mark, "app.cfg")
    (repo / "app.cfg").chmod(0o644)
    os.utime(repo / "app.cfg", ns=(1, 1))  # stat differs, so git has to look at the file again

    assert tracked_edits.hidden_edits(repo) == []

    (repo / "app.cfg").write_text(DUMMY)
    assert tracked_edits.hidden_edits(repo) == ["app.cfg"]


# -- a check that cannot answer keeps the tree -----------------------------------------------------


def _broken(monkeypatch):
    def cannot(*_args, **_kwargs):
        raise OSError("planted failure")

    monkeypatch.setattr(tracked_edits, "hidden_edits", cannot)


def test_a_merge_keeps_a_tree_whose_marked_files_cannot_be_checked(
    hive, fakebd, capsys, monkeypatch
):
    tree = _bead(hive, fakebd)
    _broken(monkeypatch)
    capsys.readouterr()

    work.merge(bead=BEAD, hive="myrepo", rm=None, molecule=False)

    assert tree.exists()
    assert "could not be checked (OSError)" in _output(capsys)


def test_a_local_reclaim_keeps_a_tree_whose_marked_files_cannot_be_checked(
    reclaim_hive_tree, monkeypatch
):
    _broken(monkeypatch)

    rows = _reclaim(reclaim_hive_tree)

    assert rows["landed-a"]["status"] == lr.KEPT and "ambiguous" in rows["landed-a"]["reasons"]
    assert "planted failure" in rows["landed-a"]["detail"]
    assert reclaim_hive_tree.leaves["landed-a"].exists()


def test_a_stale_child_that_cannot_be_checked_is_not_re_pointed(behind, monkeypatch, capsys):
    monkeypatch.setattr(worktree, "measuring_base", lambda *_a: "ahead")
    monkeypatch.setattr(worktree, "history", lambda *_a: (0, []))
    _broken(monkeypatch)

    worktree._repoint_if_stale({}, {}, behind, "work", behind, "mr-1")

    assert (behind / "dir" / "in.txt").read_bytes() == b"one\ntwo\n"
    assert "could not be checked (OSError)" in _output(capsys)


def test_a_comparison_that_fails_raises(repo, monkeypatch):
    _mark(repo, "assume-unchanged", "app.cfg")
    monkeypatch.setattr(tracked_edits, "edited_paths", lambda *_a, **_k: ([], "planted failure"))

    with pytest.raises(OSError, match="planted failure"):
        tracked_edits.hidden_edits(repo)


@pytest.mark.parametrize("mark", MARKS)
def test_a_lost_exec_bit_holds_a_write_where_git_ignores_modes(repo, mark):
    """git writes the file again with the mode of the tree, so the change would be lost."""
    (repo / "app.cfg").chmod(0o755)
    _git("commit", "-qam", "executable", cwd=repo)
    _git("config", "core.fileMode", "false", cwd=repo)
    _mark(repo, mark, "app.cfg")
    (repo / "app.cfg").chmod(0o644)
    os.utime(repo / "app.cfg", ns=(1, 1))

    assert _way_on(mark, "app.cfg") in worktree.hidden_edit_note(repo)
    assert tracked_edits.hidden_edits(repo) == []  # a removal heeds core.fileMode
