"""Four ways the work of a hand-deleted worktree could still go without a word (bh-qw1sgq):
with an archived clone, with a folder that comes back before a purge, with a ``--discard`` that
drops what no check named, and as a record judged empty that was not."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from beadhive import archive, precious, retire, work, worktree, worktree_cleanup
from beadhive.cli import app
from test_hive_retire import _add_managed_worktree, _make_clone, _register
from test_removal_discard import beads
from test_work import _git, fakebd, hive
from test_worktree_gone import (
    _gone,
    _nothing,
    _output,
    _record,
    _retired_world,
    _setting,
    _staged,
    seat,
)
from test_worktree_precious_removal import BEAD, _minted_host_identity
from test_worktree_submodules import SUB, _add_submodule, _commit_in

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

# fixtures, re-exported for pytest
__all__ = ["_minted_host_identity", "beads", "fakebd", "hive", "seat"]


# -- 1: an archived clone ----------------------------------------------------------------------


def _archive_of(plan) -> Path:
    return Path(plan.archived_to)


@pytest.mark.parametrize("command", [retire.retire_hive, retire.reclaim_hive])
def test_archiving_names_a_held_record(world, capsys, command):
    _clone, tree = _retired_world(_staged)

    plan = command("mr")

    said = _output(capsys)
    assert str(tree) in said and "staged changes" in said
    assert str(_archive_of(plan)) in said and "archive prune" in said


def test_a_dry_run_names_a_held_record(world, capsys):
    _clone, tree = _retired_world(_staged)

    retire.retire_hive("mr", dry_run=True)

    said = _output(capsys)
    assert str(tree) in said and "staged changes" in said


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
def test_pruning_keeps_an_archive_with_a_held_record(world, beads, dry_run):
    _clone, tree = _retired_world(_staged)
    plan = retire.retire_hive("mr")
    kept = _archive_of(plan)

    result = archive.prune_archived(kept.parents[2], cfg={}, older_than_days=0, dry_run=dry_run)

    [held] = result.kept
    assert str(tree) in " ".join(held.holds) and "staged changes" in " ".join(held.holds)
    assert kept.is_dir() and result.removed == []


def test_an_empty_record_is_not_named(world, beads, capsys):
    _retired_world(_nothing)

    plan = retire.retire_hive("mr")
    said = []
    archive.prune_archived(
        _archive_of(plan).parents[2], cfg={}, older_than_days=0, announce=said.append
    )

    assert "deleted worktree holds" not in _output(capsys) and said == []


def test_the_archive_prune_command_keeps_and_names_a_held_record(world):
    _clone, tree = _retired_world(_staged)
    plan = retire.retire_hive("mr")

    result = CliRunner().invoke(app, ["hive", "archive", "prune", "--all-ages"])

    assert result.exit_code == 1, result.output
    assert str(tree) in result.output and "prune --all-ages --discard" in result.output
    assert _archive_of(plan).is_dir()


# -- 2: a folder that is there again at the purge ----------------------------------------------


def _appears_before_the_purge(monkeypatch, clone, plant):
    check = retire._recheck_before_purge

    def appeared_then_checked(*args, **kwargs):
        plant(_add_managed_worktree(clone, "back", dirty=False))
        return check(*args, **kwargs)

    monkeypatch.setattr(retire, "_recheck_before_purge", appeared_then_checked)


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
def test_purge_names_a_record_whose_folder_went_after_the_first_listing(
    world, beads, capsys, monkeypatch, dry_run
):
    clone, _remote = _make_clone()
    _register()
    tree = _add_managed_worktree(clone, "held", dirty=False)
    _git("push", "-q", "-u", "origin", "wt/held", cwd=clone)
    gate = retire._gate_dirty_worktrees

    def gone_then_gated(*args, **kwargs):
        _gone(tree, _staged)
        return gate(*args, **kwargs)

    monkeypatch.setattr(retire, "_gate_dirty_worktrees", gone_then_gated)

    plan = retire.retire_hive("mr", purge=True, discard=True, dry_run=dry_run)

    named = [event.facts["path"] for event in plan.events if event.code == "discarded"]
    assert str(tree) in named and clone.exists() is dry_run
    assert "discard" in _output(capsys)


@pytest.mark.parametrize("discard", [False, True], ids=["plain", "discard"])
def test_a_dirty_worktree_that_appears_before_the_purge_stops_it(world, capsys, discard):
    clone, _remote = _make_clone()
    _register()
    with pytest.MonkeyPatch.context() as patch:
        _appears_before_the_purge(patch, clone, _staged)
        with pytest.raises(typer.Exit):
            retire.retire_hive("mr", purge=True, discard=discard)

    assert clone.exists() and "back" in _output(capsys)


def test_confirm_still_purges_a_dirty_worktree(world):
    clone, _remote = _make_clone()
    _register()
    with pytest.MonkeyPatch.context() as patch:
        _appears_before_the_purge(patch, clone, _staged)
        assert retire.retire_hive("mr", purge=True, confirm=True).purged


def test_backup_still_purges_the_worktree_it_snapshotted(world, beads):
    clone, _remote = _make_clone()
    _register()
    _add_managed_worktree(clone, "held", dirty=True)
    _git("push", "-q", "-u", "origin", "wt/held", cwd=clone)

    assert retire.retire_hive("mr", purge=True, backup=True).purged and not clone.exists()


def test_backup_covers_what_it_had_to_leave_behind(world, beads, monkeypatch):
    clone, _remote = _make_clone()
    _register()
    _add_managed_worktree(clone, "held", dirty=True)
    _git("push", "-q", "-u", "origin", "wt/held", cwd=clone)
    monkeypatch.setattr(retire, "_backup_path", lambda *_args, **_kwargs: None)

    assert retire.retire_hive("mr", purge=True, backup=True).purged and not clone.exists()


def _detached_work(tree):
    _git("checkout", "-q", "--detach", cwd=tree)
    _commit_in(tree)


def test_a_clean_worktree_holding_a_commit_that_appears_stops_the_purge(world, capsys):
    clone, _remote = _make_clone()
    _register()
    with pytest.MonkeyPatch.context() as patch:
        _appears_before_the_purge(patch, clone, _detached_work)
        with pytest.raises(typer.Exit):
            retire.retire_hive("mr", purge=True)

    assert clone.exists() and "back" in _output(capsys)


# -- 3: --discard gives up only what was named -------------------------------------------------


def _there_while_judged(monkeypatch, name, tree):
    """The folder of *tree* is back only while the function *name* of ``worktree`` looks."""
    aside = tree.parent / "aside"
    os.rename(tree, aside)
    judge = getattr(worktree, name)

    def judged(*args, **kwargs):
        os.rename(aside, tree)
        try:
            return judge(*args, **kwargs)
        finally:
            os.rename(tree, aside)

    monkeypatch.setattr(worktree, name, judged)


def test_abandon_discard_keeps_a_record_no_check_named(hive, seat, fakebd):
    hive.monkeypatch.setenv("BH_DEV", fakebd.beads[BEAD]["assignee"])
    work.abandon(bead=BEAD, hive="myrepo", rm=False, discard=False)
    record = _record(seat)
    _setting(seat)  # no check of a live worktree names it
    _there_while_judged(hive.monkeypatch, "removal_loss", seat)

    with pytest.raises(typer.Exit):
        work.abandon(bead=BEAD, hive="myrepo", rm=True, discard=True)

    assert (record / "config.worktree").is_file()


def test_rm_discard_keeps_a_record_no_check_named(hive, seat):
    record = _record(seat)
    _setting(seat)
    aside = seat.parent / "aside"
    os.rename(seat, aside)
    judge = worktree_cleanup._removal_loss

    def judged(*args, **kwargs):
        os.rename(aside, seat)
        try:
            return judge(*args, **kwargs)
        finally:
            os.rename(seat, aside)

    hive.monkeypatch.setattr(worktree_cleanup, "_removal_loss", judged)

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", BEAD, force=True, discard=True)

    assert (record / "config.worktree").is_file()


# -- 4: records that were judged empty ---------------------------------------------------------


def _notes_merge(tree):
    for ref, text in (("refs/notes/commits", "ours"), ("refs/notes/other", "theirs")):
        _git("notes", f"--ref={ref}", "add", "-f", "-m", text, "HEAD", cwd=tree)
    with pytest.raises(subprocess.CalledProcessError):
        _git("notes", "merge", "other", cwd=tree)


def _unreached_commit(tree) -> str:
    _commit_in(tree)
    sha = _git("rev-parse", "HEAD", cwd=tree).stdout.strip()
    _git("reset", "-q", "--hard", "HEAD~1", cwd=tree)
    return sha


def _hand_made_ref(tree):
    _git("update-ref", "MY_HEAD", _unreached_commit(tree), cwd=tree)


def _submodule_linked_worktree(tree):
    _add_submodule(tree)
    linked = tree.parent / "sub-linked"
    _git("worktree", "add", "-q", "--detach", str(linked), cwd=tree / SUB)
    (linked / "only-here.txt").write_text("planted\n")
    _git("add", "only-here.txt", cwd=linked)


@pytest.mark.parametrize(
    "plant, named",
    [
        (_notes_merge, "operation in progress (NOTES_MERGE"),
        (_hand_made_ref, "MY_HEAD"),
        (_submodule_linked_worktree, "staged changes"),
    ],
    ids=["notes-merge", "hand-made-ref", "submodule-linked-worktree"],
)
def test_a_record_with_work_is_held(hive, seat, plant, named):
    _gone(seat, plant)

    [gone] = precious.gone_worktrees(hive.main)
    holds = precious.record_holds(gone)

    assert named in " ".join(holds.found)


def _notes_merge_aborted(tree):
    _notes_merge(tree)
    _git("notes", "merge", "--abort", cwd=tree)


def _notes_merge_committed(tree):
    _notes_merge(tree)
    gitdir = _record(tree)
    for conflicted in (gitdir / "NOTES_MERGE_WORKTREE").iterdir():
        conflicted.write_text("settled\n")
    _git("notes", "merge", "--commit", cwd=tree)


def _refs_git_leaves(tree):
    sha = _unreached_commit(tree)  # ``reset`` leaves ORIG_HEAD on it
    _git("update-ref", "REBASE_HEAD", sha, cwd=tree)
    _git("fetch", "-q", ".", "HEAD", cwd=tree)


def _resolved_merge_and_rebase(tree):
    """Real conflicts, settled: git leaves ``AUTO_MERGE`` and ``REBASE_HEAD`` behind."""

    def write(text):
        (tree / "both.txt").write_text(text)
        _git("add", "both.txt", cwd=tree)
        _git("commit", "-q", "-m", text.strip(), cwd=tree)

    branch = _git("branch", "--show-current", cwd=tree).stdout.strip()
    _git("checkout", "-q", "-b", "side", cwd=tree)
    write("theirs\n")
    _git("checkout", "-q", branch, cwd=tree)
    write("ours\n")
    start = _git("rev-parse", "HEAD", cwd=tree).stdout.strip()
    for command, onward in (("merge", ("commit",)), ("rebase", ("rebase", "--continue"))):
        _git("reset", "-q", "--hard", start, cwd=tree)
        with pytest.raises(subprocess.CalledProcessError):
            _git(command, "side", cwd=tree)
        (tree / "both.txt").write_text(f"settled by {command}\n")
        _git("add", "both.txt", cwd=tree)
        _git("-c", "core.editor=true", *onward, cwd=tree)


def _a_message_that_is_an_object_id(tree):
    _git("commit", "-q", "--allow-empty", "-m", _unreached_commit(tree), cwd=tree)


def _ref_a_branch_reaches(tree):
    _git("update-ref", "MY_HEAD", "HEAD", cwd=tree)


@pytest.mark.parametrize(
    "plant",
    [
        _notes_merge_aborted,
        _notes_merge_committed,
        _refs_git_leaves,
        _resolved_merge_and_rebase,
        _ref_a_branch_reaches,
        _a_message_that_is_an_object_id,
    ],
    ids=[
        "notes-aborted",
        "notes-committed",
        "refs-left",
        "settled",
        "ref-a-branch-reaches",
        "message",
    ],
)
def test_what_is_left_after_normal_work_does_not_hold(hive, seat, plant):
    _gone(seat, plant)

    [gone] = precious.gone_worktrees(hive.main)

    assert not precious.record_holds(gone)


def _reftable(tmp_path):
    main, tree = tmp_path / "m", tmp_path / "w"
    _git("init", "-q", "--ref-format=reftable", "-b", "main", str(main), cwd=tmp_path)
    _git("config", "user.name", "t", cwd=main)
    _git("config", "user.email", "t@example.invalid", cwd=main)
    _git("commit", "-qm", "i", "--allow-empty", cwd=main)
    _git("worktree", "add", "-q", "-b", "wt/a", str(tree), cwd=main)
    return main, tree


@pytest.mark.parametrize("ref", ["CHERRY_PICK_HEAD", "REVERT_HEAD", "MY_HEAD"])
def test_a_reftable_record_with_a_root_ref_is_held(tmp_path, ref):
    main, tree = _reftable(tmp_path)
    sha = _git("commit-tree", "-m", "only here", "HEAD^{tree}", cwd=tree).stdout.strip()
    _git("update-ref", ref, sha, cwd=tree)
    shutil.rmtree(tree)

    [gone] = precious.gone_worktrees(main)

    assert ref in " ".join(precious.record_holds(gone).found)


def test_a_plain_reftable_record_does_not_hold(tmp_path):
    main, tree = _reftable(tmp_path)
    _git("commit", "-qm", "two", "--allow-empty", cwd=tree)
    _git("reset", "-q", "--hard", "HEAD~1", cwd=tree)
    shutil.rmtree(tree)

    [gone] = precious.gone_worktrees(main)

    assert not precious.record_holds(gone)
