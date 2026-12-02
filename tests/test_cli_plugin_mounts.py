"""A non-plugin command composes no plugin module (bh-fxmuta); ``bh plugin ...`` still does.

Deterministic import-set checks only, each in a fresh interpreter under a minimal planted
environment: no timing, no real home directory, no ambient secrets.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from beadhive import cli_plugin_mounts
from beadhive.adapters.cli.declarations import command_declarations, parent_declarations

ROOT = Path(__file__).resolve().parents[1]

#: Every module a plugin's CLI group owns; none may be imported by a non-plugin command.
PLUGIN_MODULES = (
    "beadhive.orca",
    "beadhive.observaloop",
    "beadhive.hitch_plugin",
    "beadhive.herdr_plugin",
    "beadhive.repowise_plugin",
    "beadhive.tracker_github_plugin",
    "beadhive.beadlog_xtdb_plugin",
    "beadhive.gitworkspace_plugin",
    "beadhive_pants",
)

_RUN = """
import json, sys
sys.argv = ["bh", *json.loads(sys.argv[1])]
from beadhive.cli_entrypoint import main
try:
    main()
except SystemExit:
    pass
print(json.dumps(sorted(sys.modules)), file=sys.stderr)
"""


def _run(argv: list[str], home: Path) -> tuple[subprocess.CompletedProcess[str], set[str]]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "GH_TOKEN": "planted-dummy-not-a-secret",
        "BH_SKIP_SETUP_CHECK": "1",
    }
    result = subprocess.run(
        [sys.executable, "-c", _RUN, json.dumps(argv)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,  # hang guard only
    )
    modules = json.loads(result.stderr.strip().splitlines()[-1])
    return result, set(modules)


def _plugin_modules(modules: set[str]) -> set[str]:
    return {
        name
        for name in modules
        if any(name == root or name.startswith(root + ".") for root in PLUGIN_MODULES)
    }


@pytest.mark.parametrize("argv", [["config", "path"], ["worktree", "list", "--help"]])
def test_a_non_plugin_command_imports_no_plugin_module(argv: list[str], tmp_path: Path) -> None:
    result, modules = _run(argv, tmp_path)

    assert "beadhive.cli" in modules, result.stderr[-400:]  # the full tree was composed
    assert _plugin_modules(modules) == set()


def test_root_version_and_work_leaves_never_composed_plugin_groups(tmp_path: Path) -> None:
    _, version = _run(["--version"], tmp_path)
    assert "beadhive.cli" not in version
    assert "beadhive.cli_plugin_mounts" not in version
    assert _plugin_modules(version) == set()

    _, work = _run(["work", "issue", "bh-nonexistent"], tmp_path)
    assert "beadhive.cli" not in work  # the work fast path, not the full tree
    assert "beadhive.cli_plugin_mounts" not in work
    assert _plugin_modules(work) == set()


def test_plugin_commands_still_compose_every_plugin_group(tmp_path: Path) -> None:
    result, modules = _run(["plugin", "orca", "--help"], tmp_path)

    assert "orca repo-registry integration" in result.stdout
    assert {"beadhive.orca", "beadhive.gitworkspace_plugin"} <= modules
    assert "beadhive.cli_plugin_mounts" in modules


def test_root_help_and_a_root_option_before_plugin_keep_the_plugin_groups(tmp_path: Path) -> None:
    for argv in (["--help"], ["--hive", "x", "plugin", "orca", "--help"]):
        _, modules = _run(argv, tmp_path)
        assert "beadhive.orca" in modules, argv


def test_deferred_tree_has_no_plugin_groups_and_the_default_tree_has_all(tmp_path: Path) -> None:
    script = """
import json, sys
from beadhive import cli_plugin_mounts
if sys.argv[1] == "defer":
    cli_plugin_mounts.defer()
from beadhive import cli
(plugin,) = [g for g in cli.app.registered_groups if g.name == "plugin"]
print(json.dumps(sorted(g.name for g in plugin.typer_instance.registered_groups)))
"""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}
    names = {}
    for mode in ("defer", "default"):
        result = subprocess.run(
            [sys.executable, "-c", script, mode],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=True,
        )
        names[mode] = json.loads(result.stdout.strip().splitlines()[-1])

    assert names["defer"] == []
    assert names["default"] == sorted(cli_plugin_mounts.PLUGIN_GROUP_IDS)


def test_plugin_group_ids_cover_every_catalog_plugin_subtree() -> None:
    mountable = set(cli_plugin_mounts.PLUGIN_GROUP_IDS)
    catalog_owners = {
        row.path.split()[1]
        for row in (*command_declarations(), *parent_declarations())
        if row.path.startswith("plugin ") and len(row.path.split()) >= 2
    }

    assert catalog_owners <= mountable


@pytest.mark.parametrize(
    ("verb", "needs"),
    [("", True), ("plugin", True), ("doctor", False), ("config", False), ("hive", False)],
)
def test_only_a_plugin_or_verbless_invocation_needs_the_groups(verb: str, needs: bool) -> None:
    assert cli_plugin_mounts.verb_needs_plugin_groups(verb) is needs


def test_shell_completion_still_lists_the_plugin_groups(tmp_path: Path) -> None:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "_BH_COMPLETE": "complete_bash",
        "COMP_WORDS": "bh plugin ",
        "COMP_CWORD": "2",
    }
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            'import sys; sys.argv = ["bh"]; from beadhive.cli_entrypoint import main; main()',
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,  # hang guard only
    )

    offered = {line.split(",", 1)[-1] for line in result.stdout.splitlines()}
    assert {"orca", "herdr", "git-workspace"} <= offered, result.stdout + result.stderr[-300:]
