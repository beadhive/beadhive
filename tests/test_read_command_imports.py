"""``bh hive list``, ``hive status``, ``config get`` and ``work show`` run on their own one-command
trees (bh-d7nh7b, bh-jll5jw, bh-1a2rcn): what each command may load, the startup config read they
keep, and that both trees bind them the same way.

The import pins run the real entry point in a subprocess on a disposable hive. Output parity
across kinds of host is in ``test_cli_fastpath_leaves.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click import Context
from typer.main import get_command

from beadhive import cli, cli_entrypoint, cli_fastpath, cli_root, config_store, log
from test_work import hive

pytestmark = [
    pytest.mark.reads_host(kinds=["proc", "sys", "git-global"]),
    pytest.mark.reads_repo(paths=["packages/*/src/**", "src/beadhive/**"]),  # the subprocesses
]

__all__ = ["hive"]  # the shared fixture, re-exported for pytest

ROOT = Path(__file__).resolve().parents[1]

#: What none of these commands uses: the rest of the command tree and these.
UNUSED = (
    "beadhive.cli",
    "beadhive.host_cli",
    "beadhive.backfill_cli",
    "beadhive.plan",
    "beadhive.work",
    "beadhive.work_intake",
    "beadhive.dispatch_hive_run",
    "beadhive.daemon_contract",
    "beadhive_hq_storage_dolt._schema",  # loaded by the config read on a central-HQ host only
)

_RAN = """
import json, sys
from beadhive.cli_entrypoint import main
sys.argv = ["bh", *{argv!r}]
code = None
try:
    main()
except SystemExit as exc:
    code = exc.code
loaded = sorted(m for m in {modules!r} if m in sys.modules)
ours = sorted(m for m in sys.modules if m.startswith("beadhive"))
print(json.dumps({{"code": code or 0, "loaded": loaded, "ours": ours}}))
"""


#: The one-command trees.
LEAVES = [
    ["hive", "list"],
    ["hive", "status"],
    ["config", "get", "providers"],
    ["work", "show", "mr-1"],
]

#: The most ``beadhive*`` modules each may load on the fixture hive, about 5 % above the count
#: when set: :data:`UNUSED` names a few, this holds back everything else. Raise a ceiling only for
#: a module the command really needs.
CEILINGS = {"hive list": 236, "hive status": 236, "config get": 110, "work show": 267}


@pytest.mark.parametrize("argv", LEAVES, ids=lambda argv: " ".join(argv[:2]))
def test_a_command_loads_nothing_it_does_not_use(hive, tmp_path, monkeypatch, argv):
    # `work show` reads its branches' validation records, whose storage schema comes with them
    unused = UNUSED[:-1] if argv[0] == "work" else UNUSED
    bin_dir = tmp_path / "read-bin"
    bin_dir.mkdir()
    (bin_dir / "bd").write_text('#!/bin/sh\necho "[]"\n')
    (bin_dir / "bd").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")

    result = subprocess.run(
        [sys.executable, "-c", _RAN.format(argv=argv, modules=list(unused))],
        cwd=hive.main,
        capture_output=True,
        text=True,
        timeout=180,
    )

    lines = result.stdout.strip().splitlines()
    assert lines, result.stderr
    outcome = json.loads(lines[-1])
    ours = outcome.pop("ours")
    assert outcome == {"code": 0, "loaded": []}, result.stderr
    name = " ".join(argv[:2])
    assert len(ours) <= CEILINGS[name], (
        f"`bh {name}` loaded {len(ours)} beadhive modules, over its ceiling of "
        f"{CEILINGS[name]}. Find the new import with "
        f"`python -X importtime -c 'from beadhive.cli_entrypoint import main; main()' "
        f"{' '.join(argv)}`. Loaded now: {' '.join(ours)}"
    )


class _Memo:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def __enter__(self):
        self.events.append("memo")

    def __exit__(self, *exc):
        return None


@pytest.mark.parametrize("argv", LEAVES, ids=lambda argv: " ".join(argv[:2]))
def test_a_leaf_runs_after_the_startup_config_reads(monkeypatch, argv):
    """A host whose config the full tree refuses is refused here too: logging, then the strict
    snapshot, both inside the process memo and before the command."""
    events: list[str] = []
    monkeypatch.setattr(config_store, "process_load_memo", lambda: _Memo(events))
    monkeypatch.setattr(log, "ensure_configured", lambda: events.append("logging"))
    monkeypatch.setattr(cli_root, "strict_config_snapshot", lambda: events.append("snapshot"))
    monkeypatch.setattr(cli, "main", lambda: events.append("full"))
    monkeypatch.setattr(
        cli_root,
        "run",
        lambda app: events.append("+".join(group.name for group in app.registered_groups)),
    )
    monkeypatch.setattr(cli_entrypoint.sys, "argv", ["bh", *argv])

    cli_entrypoint.main()

    assert events == ["memo", "logging", "snapshot", argv[0]]


@pytest.mark.parametrize("argv", LEAVES, ids=lambda argv: " ".join(argv[:2]))
def test_a_leaf_is_bound_the_same_on_its_own_tree(argv):
    group, name = argv[:2]

    def bound(app):
        command = get_command(app).commands[group].commands[name]
        ctx = Context(command, info_name=name)
        return (
            [(p.name, tuple(p.opts), str(p.type), p.default, p.help) for p in command.params],
            command.get_help(ctx),
        )

    assert bound(cli_fastpath.app_for(argv)) == bound(cli.app)


@pytest.mark.parametrize(
    "argv, fast",
    [
        (["hive", "list"], True),
        (["hive", "list", "--json", "--limit", "3"], True),
        (["hive", "status", "--json"], True),
        (["config", "get", "providers", "--scope", "fleet"], True),
        (["work", "show", "bh-1", "--json"], True),
        (["hive", "list", "--help"], False),
        (["hive", "status", "-h"], False),
        (["config", "get", "--help"], False),
        (["hive", "ready"], False),
        (["hive"], False),
        (["config", "set", "a", "b"], False),
        (["config"], False),
        (["--hive", "x", "hive", "list"], False),
        (["--hive", "x", "config", "get", "providers"], False),
    ],
)
def test_only_the_leaf_itself_takes_its_own_tree(argv, fast):
    assert (cli_fastpath.app_for(argv) is not None) is fast


@pytest.mark.parametrize(
    "argv, alone",
    [
        (["work", "show", "bh-1"], True),
        (["work", "show", "--help"], False),
        (["work", "show", "bh-1", "-h"], False),
        (["work", "issue", "bh-1"], False),
    ],
)
def test_only_work_show_itself_leaves_the_work_group_out(argv, alone):
    commands = get_command(cli_fastpath.app_for(argv)).commands["work"].commands
    assert (list(commands) == ["show"]) is alone
