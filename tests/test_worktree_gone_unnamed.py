"""Four ways the work of a hand-deleted worktree could still go without a word (bh-qw1sgq):
with an archived clone, with a folder that comes back before a purge, with a ``--discard`` that
drops what no check named, and as a record judged empty that was not."""

from __future__ import annotations

from pathlib import Path

import pytest

from beadhive import archive, retire
from test_removal_discard import beads
from test_work import fakebd, hive
from test_worktree_gone import (
    _nothing,
    _output,
    _retired_world,
    _staged,
    seat,
)
from test_worktree_precious_removal import _minted_host_identity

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
