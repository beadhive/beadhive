"""``bh work ready``, ``bh work show`` and ``bh hive list`` load only what they use, and ``work
show`` asks each git question once (bh-d7nh7b).

The import pins run the real entry point in a subprocess on a disposable hive, with a ``bd`` on
``PATH`` that answers every question with an empty list.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
from click import Context
from typer.main import get_command

from beadhive import cli, cli_fastpath, identity, private_paths, work_show
from test_work import fakebd, hive

pytestmark = [
    pytest.mark.reads_host(kinds=["proc", "sys", "git-global"]),
    pytest.mark.reads_repo(paths=["packages/*/src/**", "src/beadhive/**"]),  # the subprocesses
]

__all__ = ["fakebd", "hive"]  # the shared fixtures, re-exported for pytest

ROOT = Path(__file__).resolve().parents[1]

#: What none of the three commands uses.
UNUSED = (
    "beadhive.dispatch_hive_run",
    "beadhive.daemon_contract",
    "beadhive.work_intake",
    "beadhive_hq_storage_dolt._schema",
)

#: ``hive list`` needs no command tree but its own.
FULL_TREE = ("beadhive.cli", "beadhive.host_cli", "beadhive.backfill_cli", "beadhive.plan")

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


@pytest.mark.parametrize(
    "argv, unused",
    [
        (["work", "ready"], UNUSED),
        (["work", "show", "mr-1"], UNUSED),
        (["hive", "list"], (*UNUSED, *FULL_TREE)),
    ],
    ids=["work ready", "work show", "hive list"],
)
def test_a_read_command_loads_nothing_it_does_not_use(hive, tmp_path, monkeypatch, argv, unused):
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
    assert json.loads(lines[-1]) == {"code": 0, "loaded": []}, result.stderr


def test_work_show_asks_each_git_question_once(hive, fakebd, monkeypatch, capsys):
    asked: list[tuple[str, ...]] = []
    spawn = subprocess.Popen.__init__

    def record(self, args, *a, **kw):
        if args[0] == "git":
            where = os.path.abspath(kw.get("cwd") or os.getcwd())
            words = list(args[1:])
            if words[0] == "-C":
                where, words = words[1], words[2:]
            asked.append((where, *map(str, words)))
        spawn(self, args, *a, **kw)

    monkeypatch.chdir(hive.main)
    identity.workspace_identity.cache_clear()
    monkeypatch.setattr(subprocess.Popen, "__init__", record)

    work_show.show(bead="mr-1", view=[], json_out=False, hive="")

    repeated = {question: n for question, n in Counter(asked).items() if n > 1}
    assert not repeated, repeated
    assert sum("--git-common-dir" in q for q in asked) == 1, asked  # it was asked at all
    assert private_paths._ASKED.get() is None  # nothing kept after the command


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
