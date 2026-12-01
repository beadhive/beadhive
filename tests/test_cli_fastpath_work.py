"""``bh work <verb>`` composes only the ``work`` group (bh-bpi6ws).

Every ``work`` leaf runs on :func:`beadhive.cli_fastpath.build_work_app`: the root callback plus
:data:`beadhive.work.app`, the same group object the full tree mounts. These tests pin structure,
never a timing: which modules a real process loads (in a subprocess, so this session's imports
cannot mask them), that both trees carry the same leaves with the same parameters, callbacks and
byte-identical help, which argv selects the tree, and that the full tree's startup config reads
still happen first. Wall-time numbers belong to the quiet-host perf suite, not here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from beadhive import cli, cli_entrypoint, cli_fastpath, cli_root, config_store

ROOT = Path(__file__).resolve().parents[1]

#: The subsystems the bead names: none is needed to compose (or run) a ``bh work`` leaf.
HEAVY = (
    "beadhive.alerts",
    "beadhive.doctor",
    "beadhive.hitch_plugin",
    "beadhive.run_journal",
    "beadhive.host_cli",
    "beadhive.hq_document_validation",
)

#: The rest of the full command tree a ``bh work`` process must not load either.
UNRELATED = (
    "beadhive.cli",
    "beadhive.backfill_cli",
    "beadhive.plan",
    "beadhive.release",
    "beadhive.checkpoint",
    "beadhive.toolchain",
    "beadhive.herdr_views",
)


def _env(home: Path) -> dict[str, str]:
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "src"),
        "HOME": str(home),
        "BH_HOME": str(home / ".beadhive"),
        "BH_SKIP_SETUP_CHECK": "1",
        "COLUMNS": "120",
    }
    return {k: v for k, v in env.items() if not (k.startswith("_") and k.endswith("_COMPLETE"))}


def _python(script: str, home: Path) -> dict:
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=home,
        env=_env(home),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    lines = result.stdout.strip().splitlines()
    assert lines, result.stderr
    return json.loads(lines[-1])


# ---- the acceptance guard: what composing (and running) `bh work issue` loads ------------------

_COMPOSED = """
import json, sys
from beadhive import cli_entrypoint, config_store  # what the entry point holds before composing
from beadhive import cli_fastpath
app = cli_fastpath.app_for(["work", "issue", "bh-x"])
modules = {modules!r}
loaded = sorted(m for m in modules if m in sys.modules)
print(json.dumps({{"fast": app is not None, "loaded": loaded}}))
"""


def test_composing_the_work_issue_tree_loads_none_of_the_heavy_subsystems(tmp_path):
    outcome = _python(_COMPOSED.format(modules=[*HEAVY, *UNRELATED]), tmp_path)

    assert outcome == {"fast": True, "loaded": []}


_RAN = """
import json, sys
from beadhive.cli_entrypoint import main
sys.argv = ["bh", *{argv!r}]
code = None
try:
    main()
except SystemExit as exc:
    code = exc.code
modules = {modules!r}
print(json.dumps({{"code": code, "loaded": sorted(m for m in modules if m in sys.modules),
                  "fastpath": "beadhive.cli_fastpath" in sys.modules}}))
"""


def test_running_work_issue_never_loads_the_rest_of_the_tree(tmp_path):
    """A real run goes through the startup config reads, the root callback and the handler,
    whatever its outcome on an unconfigured host. Validating a config document may load
    ``hq_document_validation`` (that is the config read's own work); nothing else heavy loads."""
    modules = [m for m in (*HEAVY, *UNRELATED) if m != "beadhive.hq_document_validation"]
    outcome = _python(_RAN.format(argv=["work", "issue", "bh-x"], modules=modules), tmp_path)

    assert outcome["fastpath"] is True
    assert outcome["loaded"] == []


@pytest.mark.parametrize(
    "argv",
    [["work", "--help"], ["work", "triage", "--help"], ["--hive", "x", "work", "issue", "--help"]],
    ids=" ".join,
)
def test_group_help_and_root_options_still_compose_the_full_tree(tmp_path, argv):
    """Whatever the outcome (an unknown ``--hive`` fails here on either tree), the full tree
    composed it."""
    outcome = _python(_RAN.format(argv=argv, modules=["beadhive.cli"]), tmp_path)

    assert outcome["loaded"] == ["beadhive.cli"]


# ---- both trees carry the same `work` leaves ---------------------------------------------------

_LEAVES = """
import inspect, json, sys
from typer.main import get_command
from typer.testing import CliRunner

if {fast!r}:
    from beadhive import cli_fastpath
    app = cli_fastpath.build_work_app()
    assert "beadhive.cli" not in sys.modules
else:
    from beadhive import cli
    app = cli.app


def leaves(command, path):
    for name, child in command.commands.items():
        if getattr(child, "commands", None) is not None:
            yield from leaves(child, (*path, name))
        else:
            yield " ".join((*path, name)), child


def param(p):
    return [p.name, p.opts, p.secondary_opts, p.required, repr(p.default), p.multiple, p.nargs,
            repr(p.type), getattr(p, "hidden", False), getattr(p, "help", None)]


runner = CliRunner()
out = {{}}
for path, leaf in leaves(get_command(app).commands["work"], ("work",)):
    argv = [*path.split(), "--help"]
    sys.argv = ["bh", *argv]
    shown = runner.invoke(app, argv, prog_name="bh")
    callback = inspect.unwrap(leaf.callback)
    out[path] = {{
        "params": [param(p) for p in leaf.params],
        "hidden": leaf.hidden,
        "context": {{k: v for k, v in leaf.context_settings.items()}},
        "callback": f"{{callback.__module__}}.{{callback.__qualname__}}",
        "otel": getattr(leaf.callback, "__otel_verb__", None),
        "help": shown.stdout,
        "exit": shown.exit_code,
    }}
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def both_trees(tmp_path_factory):
    """Each tree's ``work`` leaves, dumped from its own fresh process: in this session the full
    tree's projection has already re-registered :data:`beadhive.work.app` in place, so only a
    process that never imports :mod:`beadhive.cli` shows what the fast path really mounts."""
    home = tmp_path_factory.mktemp("work-leaves")
    return _python(_LEAVES.format(fast=True), home), _python(_LEAVES.format(fast=False), home)


def test_fast_tree_carries_exactly_the_catalog_work_leaves_of_the_full_tree(both_trees):
    fast, full = both_trees

    assert set(fast) == set(full) == set(cli_fastpath.work_leaf_paths())


def test_every_work_leaf_is_bound_identically_on_both_trees(both_trees):
    fast, full = both_trees

    for path, leaf in fast.items():
        twin = full[path]
        for key in ("params", "hidden", "context", "callback", "otel"):
            assert leaf[key] == twin[key], (path, key)
        assert leaf["otel"], path  # each leaf keeps its catalog span on either tree


def test_every_work_leaf_help_is_byte_identical_on_both_trees(both_trees):
    fast, full = both_trees

    for path, leaf in fast.items():
        assert leaf["exit"] == full[path]["exit"] == 0, path
        assert leaf["help"] == full[path]["help"], path


def test_the_work_group_is_the_one_the_full_tree_mounts():
    from typer.main import get_command

    from beadhive import work

    fast = cli_fastpath.build_work_app()
    (mounted,) = fast.registered_groups

    assert mounted.typer_instance is work.app
    assert fast.registered_callback.callback is cli_root._root
    full = get_command(cli.app).commands["work"]
    assert (mounted.hidden, mounted.rich_help_panel) == (full.hidden, full.rich_help_panel)


# ---- selection --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "selected"),
    [
        (["work", "issue", "bh-x"], True),
        (["work", "issue", "bh-x", "--json"], True),
        (["work", "claim", "--help"], True),  # a leaf renders its own help, identically
        (["work", "triage", "apply", "--dry-run"], True),
        (["work", "validation", "reindex"], True),
        (["work", "triage"], False),  # a group, not a leaf
        (["work", "triage", "--help"], False),
        (["work", "--help"], False),
        (["work"], False),
        (["work", "nope"], False),  # not a catalog leaf: the full tree reports it
        (["work", "-x", "issue"], False),
        (["--hive", "x", "work", "issue", "bh-x"], False),  # a root option
        (["work", "outbox", "send", "ob1_x"], False),  # the intake tree's own leaf
        (["plan", "show", "x"], False),
        ([], False),
    ],
)
def test_selects_work(argv, selected):
    assert cli_fastpath.selects_work(argv) is selected


def test_intake_leaves_keep_their_own_smaller_tree():
    from beadhive import work

    app = cli_fastpath.app_for(["work", "outbox", "send", "ob1_x"])

    assert app is not None
    assert [group.name for group in app.registered_groups] == ["work"]
    assert app.registered_groups[0].typer_instance is not work.app


# ---- the entry point -------------------------------------------------------------------------


class _Recorder:
    def __init__(self, entered: list[str]) -> None:
        self.entered = entered

    def __enter__(self):
        self.entered.append("memo")

    def __exit__(self, *exc):
        return None


def test_the_entrypoint_runs_a_work_leaf_on_the_work_tree_after_the_startup_reads(monkeypatch):
    """Inside the process memo, the full tree's startup config reads (logging, then the strict
    snapshot) happen before the leaf runs, in that order, on the ``work``-only tree."""
    from beadhive import log

    events: list[str] = []
    monkeypatch.setattr(config_store, "process_load_memo", lambda: _Recorder(events))
    monkeypatch.setattr(log, "ensure_configured", lambda: events.append("logging"))
    monkeypatch.setattr(cli_root, "strict_config_snapshot", lambda: events.append("snapshot"))
    monkeypatch.setattr(cli, "main", lambda: events.append("full"))
    monkeypatch.setattr(
        cli_root,
        "run",
        lambda app: events.append("+".join(group.name for group in app.registered_groups)),
    )
    monkeypatch.setattr(cli_entrypoint.sys, "argv", ["bh", "work", "issue", "bh-x"])

    cli_entrypoint.main()

    assert events == ["memo", "logging", "snapshot", "work"]


def test_shell_completion_never_takes_the_work_tree(monkeypatch):
    ran: list[str] = []
    monkeypatch.setenv("_BH_COMPLETE", "bash_complete")
    monkeypatch.setattr(cli, "main", lambda: ran.append("full"))
    monkeypatch.setattr(cli_root, "run", lambda app: ran.append("fast"))
    monkeypatch.setattr(cli_entrypoint.sys, "argv", ["bh", "work", "issue", "bh-x"])

    cli_entrypoint.main()

    assert ran == ["full"]
