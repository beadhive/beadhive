"""The same against real bd server-mode stores (bh-n12eax): the reason is the one bd's own
listing gave, and assessing starts no server."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from beadhive import retire, safety, store_locator
from beadhive.adapters import dolt_offline
from harness.beads import own_store_env, skip_if_no_bd
from harness.world import reap_dolt_server
from test_archive_prune_beads_int import _bd, _no_remote, _pushed, _unpushed_bead
from test_hive_reclaim import _make_clone, _register
from test_work import _git

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dolt_server,
    pytest.mark.reads_host(kinds=["proc", "sys", "git-global"]),
    skip_if_no_bd,
    pytest.mark.skipif(shutil.which("dolt") is None, reason="dolt not installed"),
]


@pytest.fixture(autouse=True)
def _own_server(world, monkeypatch):
    """``safety`` asks bd under this process's environment: point it at the clone's own server."""
    own = own_store_env()
    for name in set(os.environ) - set(own):
        monkeypatch.delenv(name)
    monkeypatch.setenv("DOLT_ROOT_PATH", own["DOLT_ROOT_PATH"])


def _no_remote_left(clone, remote) -> None:
    _no_remote(clone, remote)
    for name in [r["name"] for r in _listed(clone)]:  # bd init takes one from git's origin
        _bd(clone, "dolt", "remote", "remove", name)


def _listed(clone) -> list[dict]:
    done = subprocess.run(
        ["bd", "dolt", "remote", "list", "--json"],
        cwd=clone,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
        env=own_store_env(),
    )
    return json.loads(done.stdout or "[]") or []


def _running(clone) -> tuple[int, ...]:
    return dolt_offline.servers(clone, store_locator.shared_server_dir()).inside


@pytest.mark.parametrize(
    "plant",
    [_pushed, _unpushed_bead, _no_remote_left],
    ids=["pushed", "unpushed-bead", "no-remote"],
)
def test_assessing_a_server_mode_clone_starts_no_server(world, tmp_path, plant):
    clone, _remote = _make_clone()
    try:
        _bd(
            clone,
            "init",
            "--server",
            "--prefix",
            "zz",
            "--non-interactive",
            "--quiet",
            env=own_store_env(),
        )
        plant(clone, tmp_path / "dolt-remote")
        had = safety._bd_has_dolt_remote(str(clone))  # bd's answer, which starts a server
        assert had is (plant is not _no_remote_left)
        assert _running(clone), "bd starts a server inside the clone, and it stays"
        # what a server holds open is evidence only if a real one holds its database open
        held = [f for pid in _running(clone) for f in dolt_offline._open_files(pid)]
        assert any("/.dolt/noms/" in f for f in held), held
        assert dolt_offline.has_remote(clone) is had
        _bd(clone, "dolt", "stop")
        assert _running(clone) == ()

        assert safety._bd_dolt_status_payload(str(clone)) is not None
        assert _running(clone) == (), "bd dolt status started a server"
        result = safety.assess_retire(clone)

        assert _running(clone) == (), "the assessment started a server"
        assert dolt_offline.has_remote(clone) is had
        assert result.verdict == safety.RetireVerdict.NEEDS_BACKUP
        said = "has a remote configured" if had else "no remote configured"
        assert said in " ".join(result.reasons)
    finally:
        reap_dolt_server(clone / ".beads")


@pytest.mark.parametrize(
    "run", [retire.retire_hive, retire.reclaim_hive], ids=["retire", "reclaim"]
)
def test_a_pushed_server_mode_hive_goes_in_one_run(world, tmp_path, capsys, run):
    clone, _remote = _make_clone()
    _register()
    try:
        _bd(
            clone,
            "init",
            "--server",
            "--prefix",
            "zz",
            "--non-interactive",
            "--quiet",
            env=own_store_env(),
        )
        _pushed(clone, tmp_path / "dolt-remote")
        _git("push", "-q", "origin", "main", cwd=clone)
        assert _running(clone), "the server bd started is still running"
        dest = retire._archive_dir(retire.config.load()) / "github" / "myorg" / "myrepo"

        # --confirm as before this change: bd's store is never proven pushed by the assessment
        plan = run("mr", confirm=True)

        assert "stopped the clone's own" in capsys.readouterr().out
        assert plan.archived_to == str(dest) and not clone.exists()
        assert _running(dest) == ()
    finally:
        reap_dolt_server(clone / ".beads")
        reap_dolt_server(retire._archive_dir(retire.config.load()) / "github/myorg/myrepo/.beads")
