"""`bh bd` sends nothing to GitHub (bh-iumi37): the one door is `bh contrib publish`, which asks
for the human's approval. Other trackers are as before. bd is never run for real here; the push
is whatever `_run_one` would have been handed, and it is only recorded."""

from __future__ import annotations

import ast
import shutil
import subprocess
from pathlib import Path

import click
import pytest
import typer
from typer.testing import CliRunner

from beadhive import bd, bd_cli, guard, hq, hub, mcp
from beadhive.cli import app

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
    # an unknown flag first: bd then pairs what follows its own way, and runs push or sync
    ["--push-only", "--actor", "github", "sync", "dev/x"],
    ["--dry-run", "--actor", "github", "push", "dev/x", "bh-1"],
    ["--dry-run", "--mem-profile", "github", "push", "/tmp/none", "bh-1"],
    ["--parent", "--db", "github", "sync", "x"],
    ["--issues", "-C", "github", "sync", "."],
    # --help beside anything else is not the help form: a value flag takes it as its value
    ["github", "sync", "--parent", "--help"],
    ["github", "push", "tt-1", "--help"],
    ["github", "push", "--help=false"],
    ["--actor", "x", "github", "push", "--help"],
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
    *[["github", sub, h] for sub in ("push", "sync") for h in ("--help", "-h")],
    # bd reads `--flag=github` as one unknown flag, so `push` is no command to it
    ["--flag=github", "push"],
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


#: Every command that takes free arguments (undeclared ones, or a list), and what keeps one from
#: pushing to GitHub. A new one fails a test below until it is entered here.
FREE_ARGUMENT_COMMANDS = {
    "bd": "guard_bd",
    "hq bd": "guard_bd",
    "hq intake": "guard_bd, through hq.query",
    "hub": "guard_hub: reads and hydration only",
    "work ready": "bd's verb is fixed: ready",
    "work issue": "bd's verb is fixed: show",
    "work list": "bd's verb is fixed: list",
    "git": "runs git, not bd",
    "toolchain exec": "runs any program, bd among them: not guarded",
    "checkpoint run": "runs any program, bd among them: not guarded",
    "plan adopt": "bead ids, each placed after a fixed bd verb",
    "hive sync": "hive names",
    "hive sync remotes": "hive names",
    "hive sync peers": "hive names",
    "hive remote": "hive names",
    "worktree local-reclaim": "paths",
    "wt local-reclaim": "paths",
}
#: The same for the MCP tools that take a list of strings as arguments.
FREE_ARGUMENT_TOOLS = {"toolchain.exec": "runs any program, bd among them: not guarded"}


def _takes_free_arguments(command) -> bool:
    settings = command.context_settings
    if settings.get("allow_extra_args") or settings.get("ignore_unknown_options"):
        return True
    # a group allows extra args by click's default: those are its subcommand's
    if not hasattr(command, "list_commands"):
        if command.allow_extra_args or command.ignore_unknown_options:
            return True
    return any(p.param_type_name == "argument" and p.nargs == -1 for p in command.params)


def test_every_command_taking_free_arguments_is_listed():
    found = set()

    def walk(command, path):
        if _takes_free_arguments(command):
            found.add(path)
        if hasattr(command, "list_commands"):
            ctx = click.Context(command)
            for name in command.list_commands(ctx):
                walk(command.get_command(ctx, name), f"{path} {name}".strip())

    walk(typer.main.get_command(app), "")
    assert found == set(FREE_ARGUMENT_COMMANDS)


@pytest.mark.reads_repo("src/beadhive/mcp.py")
def test_every_tool_taking_a_list_of_arguments_is_listed():
    found = set()
    source = Path(mcp.__file__).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call) and getattr(decorator.func, "id", "") == "tool":
                if any(
                    arg.arg in ("args", "argv", "extra_args", "extra")
                    for arg in [*node.args.args, *node.args.kwonlyargs]
                ):
                    found.add(ast.literal_eval(decorator.args[0]))
    assert found == set(FREE_ARGUMENT_TOOLS)


@pytest.fixture
def spawned(monkeypatch):
    """The argv vectors `bh hq bd` and `bh hub bd` would have spawned bd with."""
    seen: list[list[str]] = []
    monkeypatch.setattr(hub, "bounded_bd", lambda store, args, **_: seen.append(list(args)))
    return seen


@pytest.mark.parametrize("seat", ["dev/a", "contrib/a"])
@pytest.mark.parametrize("args", REFUSED, ids=" ".join)
def test_hq_bd_sends_nothing_upstream(spawned, monkeypatch, args, seat):
    monkeypatch.setenv("BH_DEV", seat)
    with pytest.raises(typer.Exit):
        hq.query(list(args))
    assert spawned == []


@pytest.mark.parametrize(
    "line",
    [
        ["hq", "bd", "github", "push", "bh-1"],
        ["hq", "bd", "-C", "/x/hive", "github", "sync"],
        ["hq", "bd", "--", "github", "push"],
        ["hub", "bd", "github", "push", "bh-1"],
        ["hub", "github", "sync"],
    ],
    ids=" ".join,
)
def test_the_other_stores_refuse_from_the_command_line(spawned, monkeypatch, line):
    monkeypatch.setenv("BH_DEV", "dev/a")  # or the actor is read from git
    assert CliRunner().invoke(app, line).exit_code == 1
    assert spawned == []


def test_hq_bd_still_runs_everything_else(spawned, monkeypatch):
    monkeypatch.setenv("BH_DEV", "dev/a")
    for args in (["create", "x"], ["update", "hq-1"], ["github", "pull"], ["jira", "push"]):
        hq.query(args)
    hq.intake(["--json"])
    assert [a[0] for a in spawned] == ["create", "update", "github", "jira", "list"]


def test_the_work_reads_put_their_verb_first():
    sent: list[list[str]] = []

    class Bd:
        def run(self, argv, cwd, **_):
            sent.append(argv)

    package = bd_cli.package()
    package.reads.ready(Bd(), "/x", ["github", "push"])
    routes = package.routes.CliRoutes(Bd(), "/x")
    routes.presentation_show("github", ["push"])
    routes.presentation_list(["github", "push"])
    assert [argv[0] for argv in sent] == ["ready", "show", "list"]
