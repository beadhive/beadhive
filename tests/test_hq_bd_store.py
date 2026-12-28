"""``bh hq bd`` stays on the HQ store (bh-mmmplz): no spelling of another one reaches bd."""

from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest
from typer.testing import CliRunner

from beadhive import guard, hq, hub, route
from beadhive.adapters import bd_store_selectors
from beadhive.cli import app

#: Every command shape, read and write.
COMMANDS = {
    "list": ["list"],
    "show": ["show", "hq-1"],
    "create": ["create", "x"],
    "update": ["update", "hq-1", "--claim"],
    "close": ["close", "hq-1"],
}

#: Every spelling that selects another store.
ELSEWHERE = [
    ["-C", "/x/hive"],
    ["-C/x/hive"],
    ["-C=/x/hive"],
    ["-qC", "/x/hive"],
    ["-qC/x/hive"],
    ["-vqC/x/hive"],
    ["--directory", "/x/hive"],
    ["--directory=/x/hive"],
    ["--db", "/x/hive/.beads"],
    ["--db=/x/hive/.beads"],
    ["--database", "other"],
    ["--database=other"],
    ["--global"],
    ["--global=true"],
    ["--repo", "/x/hive"],
    ["--server-host", "10.0.0.1"],
    ["--shared-server"],
]


@pytest.fixture
def spawned(tmp_path, monkeypatch):
    """A planted HQ store, and what would have been run against it."""
    store = tmp_path / "hq"
    (store / ".beads").mkdir(parents=True)
    monkeypatch.setenv("BH_HQ", str(store))
    monkeypatch.setenv("BH_DEV", "dev/a")
    seen: list[dict] = []
    monkeypatch.setattr(
        hub, "bounded_bd", lambda _store, args, **kw: seen.append({"args": list(args), **kw})
    )
    return seen


#: The reviews' cases: each got past an earlier version of the rules. click takes the first
#: ``--``, so a line that needs one for bd writes two.
REVIEWED = [
    ["edit", "hq-1", "--title", "-C", "/x"],
    ["edit", "hq-1", "--description", "--db", "/x"],
    ["--cpu-profile", "--db", "/x", "update", "hq-1"],
    ["create", "x", "-d", "-C is broken"],
    ["", "connect", "http://x"],
    ["-", "connect", "http://x"],
    ["--cpu-profile", "connect", "http://x"],
    ["--allow-plaintext", "--actor", "connect", "dev/x", "http://x"],
    ["dolt", "", "set", "database", "other"],
    ["--cpu-profile", "dolt", "set", "database", "other"],
    ["", "sql", "delete from other.issues"],
    ["sql", "delete from 2hive.issues"],
    ["sql", "delete from `2hive`.issues"],
    ["sql", "delete from `x!`.issues"],
    ["sql", "delete from `\u00e9a`.issues"],
    ["sql", "select 1 as `'`; delete from other.issues; select 1 as `'`"],
    ["sql", "delete from issues where id = '\\' ; delete from other.issues; -- '"],
    ["config", "set", "dolt.shared-server", "true"],
    ["config", "unset", "dolt.shared-server"],
    ["config", "set", "routing.default", "/x"],
    ["config", "set-many", "jira.url=x", "routing.mode=auto"],
    ["init", "--prefix", "x"],
    ["repo", "add", "/x/hive"],
    ["doctor", "/x/hive", "--fix"],
    ["gate", "create", "--type", "gh:pr", "--repo", "/x/hive"],
    ["gate", "create", "--type", "human", "--repo", "owner/repo"],
    ["create", "x", "--repo", "owner/repo"],
    ["sql", "--", "--", "-- x\ndelete from other.issues"],
    ["sql", "select 1", "--", "--", "-- x\ndelete from other.issues"],
    ["dolt", "--update-config", "--actor", "set", "dev/x", "database", "other"],
    ["config", "--force-git-tracked", "--actor", "set", "dev/x", "dolt.shared-server", "true"],
    ["sql", "delete from `2hive`.issues"],
    ["sql", "update issues as `'`, other.issues as `'x` set other.title = 'y'"],
    ["sql", "select `a`; delete from other.issues"],
    ["sql", "delete from issues /*! , other.issues */"],
    ["sql", "select 1 // '\n; delete from other.issues -- '"],
    ["sql", "select 'a\\' ; delete from other.issues; -- '"],
    ["sql", "delete from\n-- '\nother.issues"],
    ["sql", "delete from other/* ' */.issues"],
    ["sql", "select 1 //* x\n; update other.issues set title='CHANGED' -- */"],
    ["sql", ";#update other.issues set title='VIA2'"],
    ["repo", "--no-git", "--actor", "add", "dev/x", "/x/hive"],
    ["doctor", "--output", "-o", "/other", "--fix"],
    ["doctor", "--actor", "--output", "/other", "--fix"],
    ["doctor", "-vo", "-o", "/other", "--fix"],
]


@pytest.mark.parametrize("line", REVIEWED, ids=" ".join)
def test_the_reviewed_cases_are_refused(spawned, line):
    result = _run(*line)

    assert result.exit_code == 1, result.output
    assert spawned == []


@pytest.mark.parametrize(
    "statement",
    [
        "select 1 //* x\n; update other.issues set title='CHANGED' -- */",
        ";#update other.issues set title='VIA2'",
        "select 1 -- a comment",
    ],
)
def test_a_statement_with_a_comment_is_no_read(statement):
    assert not guard._is_hq_read(["sql", statement])


def test_a_refused_dash_text_says_how_to_write_it(spawned):
    assert "--description=" in _run("create", "x", "-d", "-C is broken").output


@pytest.mark.skipif(shutil.which("bd") is None, reason="no bd binary to compare with")
def test_the_rules_agree_with_bd_help(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "BEADS_DOLT_AUTO_START": "0"}

    def usage(*command):
        done = subprocess.run(
            ["bd", *command, "--help"], env=env, capture_output=True, text=True, check=True
        )
        assert f"bd {' '.join(command)}".strip() in done.stdout, command
        return done.stdout

    flags = re.findall(r"^\s+(?:-\w, )?\s*(--[\w-]+)", usage(), re.M)
    selectors = {"--db", "--database", "--directory", "--global"}
    assert selectors <= set(flags)
    for flag in flags:
        refused = bd_store_selectors.store_selection([flag], []) == flag
        assert refused == (flag in selectors), flag
    listed = set(re.findall(r"^  ([\w-]+) {2,}\S", usage(), re.M))
    assert {"create", "dolt", "sql"} <= listed
    absent = {"connect", "versions"} - listed  # new in bd 1.4.0
    refused = ("connect", "init", "dolt set", "repo add", "config set", "config unset")
    for command in (*map(str.split, refused), ["config", "set-many"], *guard._HQ_READS):
        if command[0] not in absent:
            usage(*command)
    commands = ("create", "update", "list", "close", "delete", "edit", "ready", "show")
    for text in [usage(*c.split()) for c in (*commands, "gate create", "dep add")]:
        for letter, value in re.findall(r"^\s+-(\w), --[\w-]+( \w+)?", text, re.M):
            assert value or letter not in bd_store_selectors._VALUE_SHORTS, letter
    assert "--repo" in usage("create")
    assert "gh:pr" in usage("gate", "create")


def _selection(args):
    return bd_store_selectors.store_selection(args, guard.bd_command_words(args))


def _run(*line):
    return CliRunner().invoke(app, ["hq", "bd", *line])


@pytest.mark.parametrize("place", ["before", "after"])
@pytest.mark.parametrize("flag", ELSEWHERE, ids=" ".join)
@pytest.mark.parametrize("command", COMMANDS)
def test_another_store_is_refused(spawned, command, flag, place):
    line = COMMANDS[command]
    result = _run(*flag, *line) if place == "before" else _run(*line, *flag)

    assert result.exit_code == 1, result.output
    assert "HQ store only" in result.output
    assert "bh --hive <hive> bd" in result.output
    assert spawned == []


@pytest.mark.parametrize(
    "line",
    [
        ["connect", "http://elsewhere"],
        ["dolt", "set", "database", "other"],
        ["sql", "UPDATE other.issues SET title='x'"],
        ["sql", "delete from `other`.`issues`"],
        ["sql", "USE other"],
        ["sql", "use other; delete from issues"],
        ["sql", "delete from issues; delete from other.issues"],
        ["sql", "delete from /* x */ other . issues"],
        ["sql", "create database other"],
        ["sql", "drop table issues"],
        ["sql", "call dolt_clone('file:///x')"],
        ["sql", "prepare s from 'delete from other.issues'"],
        ["sql", "with a as (select 1) delete from other.issues"],
        ["sql", "select 1 into outfile '/x'"],
        ["--json", "sql", "update other.issues set title='x'"],
        ["--dolt-auto-commit", "on", "connect", "http://elsewhere"],
        ["--dolt-auto-commit", "on", "dolt", "set", "database", "other"],
    ],
    ids=" ".join,
)
def test_commands_that_reach_another_store_are_refused(spawned, line):
    result = _run(*line)

    assert result.exit_code == 1, result.output
    assert spawned == []


@pytest.mark.parametrize(
    "line",
    [
        ["list", "--status", "open", "--json"],
        ["show", "hq-1"],
        ["ready", "-n", "5"],
        ["dep", "tree", "hq-1"],
        ["sql", "select * from other.issues where title = 'a.b'"],
        ["sql", "--csv", "show databases"],
        ["sql", "update issues set title = 'see other.issues' where id = 'hq-1'"],
        ["sql", "call dolt_commit('-m', 'x')"],
        ["create", "x", "--description=- Check -C and --db"],
        ["create", "x", "--description=-C is broken"],
        ["gate", "create", "--type", "gh:pr", "--repo", "owner/repo"],
        ["gate", "create", "--type=gh:run", "--repo=github.com/owner/repo"],
        ["search", "sql", "drop table"],
        ["delete", "sql", "show x", "--force"],
        ["doctor", "--fix"],
        ["config", "set", "dolt.auto-commit", "on"],
        ["config", "unset", "routing.default"],
        ["sql", "update issues set priority = 1.5"],
        ["create", "x", "-tCHORE"],
        ["comments", "add", "hq-1", "run bd -C elsewhere"],
        ["migrate", "legacy-sqlite", "--source-db", "/x"],
        ["dolt", "push"],
        ["sql", "select `key`, `value` from config"],
        ["sql", "select * from issues where title like '%\\_%'"],
        ["sql", "select '-- # /* //' from issues;"],
        ["sql", "update `issues` set `title` = 'x' where id = 'hq-1'"],
        ["doctor", "-vo", "f.json"],
        ["doctor", "--check", "artifacts"],
        ["doctor", "--output", "f.json"],
        ["doctor", "-o", "f.json"],
    ],
    ids=" ".join,
)
def test_what_stays_on_hq_runs_unchanged(spawned, line):
    result = _run(*line)

    assert result.exit_code == 0, result.output
    assert [call["args"] for call in spawned] == [line]


@pytest.mark.parametrize("flag", ["-d", "--priority"])
def test_a_double_dash_taken_as_a_value_does_not_end_the_options(flag):
    args = ["create", "x", flag, "--", "--db", "/x"]

    assert _selection(args) == "--db"


def test_after_the_end_of_options_a_flag_is_text():
    assert _selection(["comments", "add", "hq-1", "--", "-C", "/x"]) == ""


@pytest.mark.parametrize("flag", sorted(route._INLINE_FLAGS))
def test_a_routing_flag_after_the_command_is_refused_as_in_bh_bd(spawned, flag):
    result = _run(flag, "other", "list")

    assert result.exit_code == 1
    assert "routing flags go before the subcommand" in result.output
    assert spawned == []


def test_the_database_variables_are_not_passed_on_and_the_address_ones_are(spawned, monkeypatch):
    for name in [*bd_store_selectors.STORE_ENV, *bd_store_selectors.ROUTING_ENV]:
        monkeypatch.setenv(name, "planted")

    result = _run("list")

    assert result.exit_code == 0, result.output
    assert set(spawned[0]["drop_env"]) == bd_store_selectors.STORE_ENV
    assert spawned[0]["set_env"] == bd_store_selectors.ROUTING_ENV
    assert "planted" not in result.output
    assert not {"BEADS_DOLT_SERVER_HOST", "BEADS_DOLT_SERVER_PORT"} & bd_store_selectors.STORE_ENV


@pytest.mark.parametrize("name", sorted(bd_store_selectors.STORE_ENV))
def test_the_child_does_not_inherit_a_database_variable(tmp_path, monkeypatch, name):
    (tmp_path / ".beads").mkdir()
    monkeypatch.setenv(name, "planted")
    monkeypatch.setenv("BEADS_DOLT_SERVER_HOST", "planted-host")
    environments: list[dict] = []

    class Done:
        returncode = 0

    monkeypatch.setattr(hub, "run_bounded", lambda _cmd, **kw: environments.append(kw) or Done())
    monkeypatch.setattr(hub, "aggregate_slot_dir", lambda: tmp_path / "slots")

    hub.bounded_bd(tmp_path, ["list"], label="hq", missing_hint="", drop_env={name})

    assert name not in environments[0]["env"]
    assert environments[0]["env"]["BEADS_DOLT_SERVER_HOST"] == "planted-host"


def test_the_child_gets_the_fixed_routing_values(tmp_path, monkeypatch):
    (tmp_path / ".beads").mkdir()
    for name in bd_store_selectors.ROUTING_ENV:
        monkeypatch.setenv(name, "planted")
    environments: list[dict] = []

    class Done:
        returncode = 0

    monkeypatch.setattr(hub, "run_bounded", lambda _cmd, **kw: environments.append(kw) or Done())
    monkeypatch.setattr(hub, "aggregate_slot_dir", lambda: tmp_path / "slots")

    hub.bounded_bd(
        tmp_path, ["list"], label="hq", missing_hint="", set_env=bd_store_selectors.ROUTING_ENV
    )

    assert bd_store_selectors.ROUTING_ENV.items() <= environments[0]["env"].items()


def test_hq_intake_and_other_callers_of_query_are_unchanged(spawned, monkeypatch):
    monkeypatch.setenv("BD_DB", "planted")

    result = CliRunner().invoke(app, ["hq", "intake", "--json", "--db", "/x"])
    hq.query(["update", "hq-1", "-C", "/x"])

    assert result.exit_code == 0, result.output
    assert spawned[0]["args"][-3:] == ["--json", "--db", "/x"]
    assert spawned[0]["drop_env"] == ()
    assert spawned[1]["args"] == ["update", "hq-1", "-C", "/x"]
