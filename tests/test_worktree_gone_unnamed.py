"""Four ways the work of a hand-deleted worktree could still go without a word (bh-qw1sgq):
with an archived clone, with a folder that comes back before a purge, with a ``--discard`` that
drops what no check named, and as a record judged empty that was not."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import typer

from beadhive import archive, retire, work, worktree, worktree_cleanup
from test_hive_retire import _add_managed_worktree, _make_clone, _register
from test_removal_discard import beads
from test_work import _git, fakebd, hive
from test_worktree_gone import (
    _nothing,
    _output,
    _record,
    _retired_world,
    _setting,
    _staged,
    seat,
)
from test_worktree_precious_removal import BEAD, _minted_host_identity
from test_worktree_submodules import _commit_in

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
def test_pruning_an_archive_names_its_held_record_before_it_goes(world, dry_run):
    _clone, tree = _retired_world(_staged)
    plan = retire.retire_hive("mr")
    kept = _archive_of(plan)
    said = []

    def announce(line):
        said.append((line, kept.is_dir()))

    archive.prune_archived(kept.parents[2], older_than_days=0, dry_run=dry_run, announce=announce)

    [(line, there)] = said
    assert str(tree) in line and "staged changes" in line and there
    assert kept.is_dir() is dry_run


def test_an_empty_record_is_not_named(world, beads, capsys):
    _retired_world(_nothing)

    plan = retire.retire_hive("mr")
    said = []
    archive.prune_archived(_archive_of(plan).parents[2], older_than_days=0, announce=said.append)

    assert "deleted worktree holds" not in _output(capsys) and said == []


# -- 2: a folder that is there again at the purge ----------------------------------------------


def _appears_before_the_purge(monkeypatch, clone, plant):
    check = retire._recheck_before_purge

    def appeared_then_checked(*args, **kwargs):
        plant(_add_managed_worktree(clone, "back", dirty=False))
        return check(*args, **kwargs)

    monkeypatch.setattr(retire, "_recheck_before_purge", appeared_then_checked)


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
