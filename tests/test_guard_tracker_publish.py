"""`bh bd` sends nothing to an upstream tracker (bh-iumi37): the one door is
`bh contrib publish`, which asks for the human's approval. bd is never run for real here; the
push is whatever `_run_one` would have been handed, and it is only recorded."""

from __future__ import annotations

import shutil
import subprocess

import pytest
import typer

from beadhive import bd, guard

TRACKERS = ("github", "gitlab", "jira", "linear", "ado", "notion")

#: Every spelling that sends something upstream, or cannot be told from one that does.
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
    ["jira", "--parent", "x", "sync"],
    ["github", "x", "sync"],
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
    *[[t, "push", "tt-1"] for t in TRACKERS],
    *[[t, "sync"] for t in TRACKERS],
    *[[t, "a-new-subcommand"] for t in TRACKERS],
    ["gitlab", "sync", "--push-only"],
    ["gitlab", "sync", "--pull-only=false"],
    ["gitlab", "sync", "--pull-only", "--push-only"],
    ["gitlab", "sync", "--pull-only", "--pull-only=false"],
    ["gitlab", "sync", "--parent", "--pull-only"],  # `--pull-only` is --parent's value
    ["gitlab", "sync", "--actor", "--pull-only"],  # ... or --actor's
    ["gitlab", "sync", "--", "--pull-only"],
    ["gitlab", "sync", "--pull"],  # not gitlab's flag
    ["jira", "sync", "--push"],
    ["jira", "sync", "--pull", "--push"],
    ["jira", "sync", "--pul"],
    ["linear", "sync", "--pull-if-stale"],  # says nothing about pushing
    ["ado", "sync", "--pull-only", "--unknown"],
]

#: What sends no bead upstream and keeps working, for every seat.
ALLOWED = [
    *[[t, "pull"] for t in TRACKERS],
    *[[t, "pull", "gh-1", "--dry-run"] for t in TRACKERS],
    *[[t, "status"] for t in TRACKERS],
    *[[t] for t in TRACKERS],
    ["github", "repos"],
    ["gitlab", "projects"],
    ["ado", "projects"],
    ["linear", "teams"],
    ["notion", "connect", "--url", "u"],
    ["notion", "init"],
    ["github", "--help"],
    ["gitlab", "sync", "--pull-only"],
    ["gitlab", "sync", "--pull-only", "--prefer-gitlab", "--dry-run", "--json"],
    ["ado", "sync", "--pull-only", "--prefer-ado"],
    ["jira", "sync", "--pull"],
    ["linear", "sync", "--pull", "--relations", "--pull-if-stale"],
    ["notion", "sync", "--pull", "--prefer-notion"],
    ["--actor", "x", "jira", "sync", "--pull"],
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
    assert "contrib publish" in capsys.readouterr().err


@pytest.mark.parametrize("args", ALLOWED, ids=" ".join)
def test_reads_and_pulls_still_run(ran, monkeypatch, args):
    monkeypatch.setenv("BH_DEV", "dev/a")
    bd.passthrough("cwd", None, list(args))
    assert ran == [args]


def test_a_tracker_without_a_gate_says_so():
    said = guard.publish_refusal(["jira", "push", "tt-1"], "contrib/a")
    assert "no approval gate for jira" in said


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
