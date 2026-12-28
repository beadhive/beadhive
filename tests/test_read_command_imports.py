"""``bh hive list`` runs on its own one-command tree (bh-d7nh7b): what it loads, the startup
config read it keeps, and that both trees bind the command the same way.

The import pin runs the real entry point in a subprocess on a disposable hive.
"""

from __future__ import annotations

import json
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

#: What ``hive list`` does not use: the rest of the command tree and these.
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
print(json.dumps({{"code": code or 0, "loaded": loaded}}))
"""


def test_hive_list_loads_nothing_it_does_not_use(hive, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")

    result = subprocess.run(
        [sys.executable, "-c", _RAN.format(argv=["hive", "list"], modules=list(UNUSED))],
        cwd=hive.main,
        capture_output=True,
        text=True,
        timeout=180,
    )

    lines = result.stdout.strip().splitlines()
    assert lines, result.stderr
    assert json.loads(lines[-1]) == {"code": 0, "loaded": []}, result.stderr


class _Memo:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def __enter__(self):
        self.events.append("memo")

    def __exit__(self, *exc):
        return None


def test_hive_list_runs_after_the_startup_config_reads(monkeypatch):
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
    monkeypatch.setattr(cli_entrypoint.sys, "argv", ["bh", "hive", "list"])

    cli_entrypoint.main()

    assert events == ["memo", "logging", "snapshot", "hive"]


def test_hive_list_is_bound_the_same_on_its_own_tree(tmp_path):
    def bound(app):
        hive_group = get_command(app).commands["hive"]
        command = hive_group.commands["list"]
        ctx = Context(command, info_name="list")
        return (
            [(p.name, tuple(p.opts), str(p.type), p.default, p.help) for p in command.params],
            command.get_help(ctx),
        )

    assert bound(cli_fastpath.build_hive_list_app()) == bound(cli.app)


@pytest.mark.parametrize(
    "argv, fast",
    [
        (["hive", "list"], True),
        (["hive", "list", "--json", "--limit", "3"], True),
        (["hive", "list", "--help"], False),
        (["hive", "ready"], False),
        (["--hive", "x", "hive", "list"], False),
    ],
)
def test_only_hive_list_itself_takes_its_own_tree(argv, fast):
    assert cli_fastpath.selects_hive_list(argv) is fast
