"""`bh bd` sends nothing to GitHub (bh-iumi37): the one door is `bh contrib publish`, which asks
for the human's approval. Other trackers are as before. bd is never run for real here; the push
is whatever `_run_one` would have been handed, and it is only recorded."""

from __future__ import annotations

import shutil
import subprocess

import pytest
import typer

from beadhive import bd, guard

#: The trackers the guard leaves alone.
OTHERS = ("gitlab", "jira", "linear", "ado", "notion")

#: Every spelling that sends something to GitHub, or cannot be told from one that does.
REFUSED = [
    ["github", "push", "--issues", "tt-1"],
    ["github", "push", "--issues=tt-1"],
    ["github", "push", "tt-1"],
    ["github", "push"],
    ["github", "push", "tt-1", "--dry-run"],
    ["github", "sync"],
    ["github", "sync", "--push-only"],
    ["github", "sync", "--push-only", "--issues", "tt-1"],
    ["github", "sync", "--pull-only"],  # as before: a public store's own pull is not this door
    # a flag between the tracker and the subcommand: cobra takes `x` as its value and still
    # runs `sync`, so bh may not read `x` as the subcommand
    ["github", "--parent", "x", "sync"],
    ["github", "--issues", "tt-1", "push"],
    ["github", "--push-only", "x", "sync"],
    ["github", "x", "sync"],
    ["github", "a-new-subcommand"],
    ["github", "--", "push"],
    ["github", "", "push", "tt-1"],
    ["github", " ", "push"],
    ["github", "--actor", "ops/a", "push", "tt-1"],
    ["-C", "/x", "github", "push", "tt-1"],
    ["--actor=x", "github", "sync"],
    ["--parent", "x", "github", "sync"],
    ["--bogus", "x", "github", "push", "tt-1"],
    ["--", "github", "push"],
    ["", "github", "sync"],
]

#: Other trackers, every spelling: not gated, as before.
UNCHANGED = [
    *[[t, "push", "tt-1"] for t in OTHERS],
    *[[t, "push", "--issues", "tt-1"] for t in OTHERS],
    *[[t, "sync"] for t in OTHERS],
    *[[t, "sync", "--push-only"] for t in OTHERS],
    *[[t, "a-new-subcommand"] for t in OTHERS],
    *[[t, "--parent", "x", "sync"] for t in OTHERS],
    *[["--actor", "x", t, "sync"] for t in OTHERS],
    *[["--bogus", "x", t, "push"] for t in OTHERS],
    ["jira", "push", "github"],
]

#: What sends no bead to GitHub and keeps working, for every seat.
ALLOWED = [
    ["github", "pull"],
    ["github", "pull", "gh-1", "--dry-run"],
    ["github", "status"],
    ["github", "repos"],
    ["github"],
    ["github", "--help"],
    # not tracker commands at all
    ["list"],
    ["create", "github"],
    ["help", "github", "push"],
]


@pytest.fixture
def ran(monkeypatch):
    """The argv vectors the passthrough would have handed to bd."""
    seen: list[list[str]] = []
    monkeypatch.setattr(bd.route, "targets", lambda cfg, mode, target: [])
    monkeypatch.setattr(bd.route, "fan_out", lambda targets, one: one("", "/x"))
    monkeypatch.setattr(bd.route, "invalidate_targets", lambda cfg, targets: None)
    monkeypatch.setattr(bd, "_run_one", lambda args, cwd, cfg: seen.append(list(args)) or 0)
    return seen


@pytest.mark.parametrize("seat", ["dev/a", "contrib/a"])
@pytest.mark.parametrize("args", REFUSED, ids=" ".join)
def test_the_passthrough_sends_nothing_upstream(ran, monkeypatch, capsys, args, seat):
    monkeypatch.setenv("BH_DEV", seat)
    with pytest.raises(typer.Exit) as refused:
        bd.passthrough("cwd", None, list(args))
    assert (refused.value.exit_code, ran) == (1, [])
    said = capsys.readouterr().err
    assert "contrib publish" in said
    assert "push --issues" not in said


@pytest.mark.parametrize("seat", ["dev/a", "contrib/a"])
@pytest.mark.parametrize("args", UNCHANGED, ids=" ".join)
def test_other_trackers_are_unchanged(ran, monkeypatch, args, seat):
    monkeypatch.setenv("BH_DEV", seat)
    bd.passthrough("cwd", None, list(args))
    assert ran == [args]


@pytest.mark.parametrize("args", ALLOWED, ids=" ".join)
def test_reads_and_pulls_still_run(ran, monkeypatch, args):
    monkeypatch.setenv("BH_DEV", "dev/a")
    bd.passthrough("cwd", None, list(args))
    assert ran == [args]


def test_one_line_in_the_table_gates_another_tracker(monkeypatch):
    monkeypatch.setitem(guard._GATED_TRACKERS, "jira", "--pull")
    for args in (["jira", "push", "tt-1"], ["jira", "sync"], ["jira", "--parent", "x", "sync"]):
        assert "no approval gate for jira" in guard.publish_refusal(args, "contrib/a")
    for args in (
        ["jira", "pull"],
        ["jira", "sync", "--pull"],
        ["jira", "sync", "--pull", "--prefer-jira", "--dry-run"],
    ):
        assert guard.publish_refusal(args, "contrib/a") is None
    for flags in (
        ["--pull", "--push"],
        ["--pull=false"],
        ["--parent", "--pull"],  # `--pull` is --parent's value
        ["--", "--pull"],
        ["--pull-if-stale"],  # says nothing about pushing
    ):
        assert guard.publish_refusal(["jira", "sync", *flags], "contrib/a") is not None


@pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed")
def test_bd_runs_sync_behind_a_flag_and_its_value(tmp_path):
    """The reason the word after the tracker must be a known one: bd's own parser. `--help`
    stops it before anything is opened or sent."""
    done = subprocess.run(
        ["bd", "github", "--parent", "x", "sync", "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "bd github sync [flags]" in done.stdout
