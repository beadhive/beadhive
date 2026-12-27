"""``bh hive archive prune`` on a clone with its own Beads store (bh-67gav6): deleted once the
store's files show a remote has all of it, kept otherwise, and no server is started to ask."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from harness.beads import own_store_env, skip_if_no_bd
from harness.world import reap_dolt_server
from test_archive_prune_keeps import _clone, _prune, adir
from test_work import _git

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dolt_server,
    pytest.mark.reads_host(kinds=["proc", "sys", "git-global"]),
    skip_if_no_bd,
    pytest.mark.skipif(shutil.which("dolt") is None, reason="dolt not installed"),
]

__all__ = ["adir"]  # fixture, re-exported for pytest


def _bd(clone: Path, *args: str) -> None:
    done = subprocess.run(
        ["bd", *args], cwd=clone, capture_output=True, text=True, timeout=120, env=own_store_env()
    )
    assert done.returncode == 0, f"bd {' '.join(args)}\n{done.stdout}{done.stderr}"


def _pushed(clone: Path, remote: Path) -> None:
    _bd(clone, "create", "planted")
    _bd(clone, "dolt", "remote", "add", "origin", f"file://{remote}")
    _bd(clone, "dolt", "push")


def _unpushed_bead(clone: Path, remote: Path) -> None:
    _pushed(clone, remote)
    _bd(clone, "create", "planted, never pushed")


def _no_remote(clone: Path, _remote: Path) -> None:
    _bd(clone, "create", "planted")


def _stray_file(clone: Path, remote: Path) -> None:
    _pushed(clone, remote)
    (clone / ".beads" / "dolt" / "notes").write_text("planted-dummy-value")


@pytest.mark.parametrize(
    ("plant", "said"),
    [
        (_pushed, None),
        (_unpushed_bead, "branch main has changes no remote has"),
        (_no_remote, "branch main has changes no remote has"),
        (_stray_file, "holds more than databases: .beads/dolt/notes"),
    ],
    ids=["pushed", "unpushed-bead", "no-remote", "stray-file"],
)
def test_an_archive_with_its_own_beads_store(adir, tmp_path, plant, said):
    clone = _clone(adir, "beads")
    try:
        _bd(clone, "init", "--server", "--prefix", "zz", "--non-interactive", "--quiet")
        plant(clone, tmp_path / "dolt-remote")
        _bd(clone, "dolt", "stop")
        # what bd init committed is pushed, so only the store is in question
        _git("push", "-q", "origin", "main", cwd=clone)

        result = _prune()

        output = result.output
        if said is None:
            assert result.exit_code == 0, output
            assert not clone.exists()
        else:
            assert result.exit_code == 1, output
            assert said in output and "planted-dummy-value" not in output
            assert not (clone / ".beads" / "dolt-server.pid").exists()  # no server was started
    finally:
        reap_dolt_server(clone / ".beads")
