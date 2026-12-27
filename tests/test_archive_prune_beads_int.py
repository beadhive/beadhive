"""``bh hive archive prune`` on a clone with its own Beads store (bh-67gav6): deleted once the
store's files show a remote has all of it, kept otherwise, and no server is started to ask."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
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


def _bd(clone: Path, *args: str, env: dict[str, str] | None = None) -> None:
    env = own_store_env() if env is None else env
    done = subprocess.run(
        ["bd", *args], cwd=clone, capture_output=True, text=True, timeout=120, env=env
    )
    assert done.returncode == 0, f"bd {' '.join(args)}\n{done.stdout}{done.stderr}"


def _pushed(clone: Path, remote: Path) -> None:
    _bd(clone, "create", "planted")
    _bd(clone, "dolt", "remote", "add", "origin", f"file://{remote}")
    _bd(clone, "dolt", "push")


def _unpushed_bead(clone: Path, remote: Path) -> None:
    _pushed(clone, remote)
    _bd(clone, "create", "planted, never pushed")


def _remote_gone(clone: Path, remote: Path) -> None:
    _pushed(clone, remote)
    remote.rename(remote.with_name("moved-away"))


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
        (_remote_gone, "was not counted: it is inside the clone or not there now"),
        (_stray_file, "holds more than databases: .beads/dolt/notes"),
    ],
    ids=["pushed", "unpushed-bead", "no-remote", "remote-gone", "stray-file"],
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


def _remote_in_clone_by_git_file(clone: Path, _remote: Path) -> None:
    inner = clone / ".git" / "inner.git"  # no scan looks in there: only the address can tell
    _git("init", "-q", "--bare", str(inner), cwd=clone)
    _git("push", "-q", str(inner), "main", cwd=clone)
    _bd(clone, "create", "planted")
    _bd(clone, "dolt", "remote", "add", "origin", f"git+file://{inner}")
    _bd(clone, "dolt", "push")


def _remote_in_clone_through_a_link(clone: Path, remote: Path) -> None:
    (clone / ".git" / "dolt-remote").mkdir()
    remote.symlink_to(clone / ".git" / "dolt-remote")
    _pushed(clone, remote)


def _root_database_with_content(clone: Path, remote: Path) -> None:
    _pushed(clone, remote)
    _bd(clone, "dolt", "stop")
    subprocess.run(
        ["dolt", "sql", "-q", "create table planted (id int primary key)"],
        cwd=clone / ".beads" / "dolt",
        check=True,
        capture_output=True,
        env=own_store_env(),
        timeout=120,
    )


@pytest.mark.parametrize(
    ("plant", "said"),
    [
        (_remote_in_clone_by_git_file, "branch main has changes no remote has"),
        (_remote_in_clone_through_a_link, "branch main has changes no remote has"),
        (_root_database_with_content, "the folder is a database with content of its own"),
    ],
    ids=["git-file-remote-inside", "linked-remote-inside", "root-database"],
)
def test_a_copy_that_goes_with_the_clone_is_no_remote(adir, tmp_path, plant, said):
    clone = _clone(adir, "beads")
    try:
        _bd(clone, "init", "--server", "--prefix", "zz", "--non-interactive", "--quiet")
        _git("push", "-q", "origin", "main", cwd=clone)
        plant(clone, tmp_path / "dolt-remote")
        subprocess.run(
            ["bd", "dolt", "stop"], cwd=clone, capture_output=True, env=own_store_env(), timeout=120
        )
        _git("push", "-q", "origin", "main", cwd=clone)

        result = _prune()

        assert result.exit_code == 1, result.output
        assert said in result.output and clone.is_dir()
    finally:
        reap_dolt_server(clone / ".beads")


def test_a_server_that_still_runs_keeps_its_archive_and_discard_leaves_it_running(adir, tmp_path):
    clone = _clone(adir, "beads")
    server = 0
    try:
        _bd(clone, "init", "--server", "--prefix", "zz", "--non-interactive", "--quiet")
        _pushed(clone, tmp_path / "dolt-remote")
        _git("push", "-q", "origin", "main", cwd=clone)
        server = int((clone / ".beads" / "dolt-server.pid").read_text())
        os.kill(server, 0)  # still there: dolt answers through it

        kept = _prune()

        assert kept.exit_code == 1, kept.output
        assert f"(pid {server}), which bh does not stop" in kept.output and clone.exists()
        assert "no remote has" not in kept.output  # the store itself is shown to be pushed

        discarded = _prune("--discard")

        assert discarded.exit_code == 0, discarded.output
        assert f"(pid {server})" in discarded.output and not clone.exists()
        os.kill(server, 0)  # named, and left running
    finally:
        if server:
            with contextlib.suppress(ProcessLookupError):
                os.kill(server, signal.SIGTERM)
        reap_dolt_server(clone / ".beads")


def test_a_pushed_embedded_store_is_deleted(adir, tmp_path):
    clone = _clone(adir, "embedded")
    _bd(clone, "init", "--prefix", "zz", "--non-interactive", "--quiet")
    _pushed(clone, tmp_path / "dolt-remote")
    assert (clone / ".beads" / "embeddeddolt").is_dir()
    _git("push", "-q", "origin", "main", cwd=clone)

    result = _prune()

    assert result.exit_code == 0, result.output
    assert not clone.exists()


@pytest.mark.parametrize(
    "url",
    [
        "git+file://planteduser:PLANTEDPASS@nas/share.git",
        "git+file://planteduser:A@B/PLANTEDSECRET@nas/share.git",
    ],
    ids=["ordinary", "slash-after-at"],
)
def test_no_part_of_a_remote_address_is_printed(adir, url):
    clone = _clone(adir, "beads")
    try:
        _bd(clone, "init", "--server", "--prefix", "zz", "--non-interactive", "--quiet")
        _bd(clone, "create", "planted")
        _bd(clone, "dolt", "stop")
        _git("push", "-q", "origin", "main", cwd=clone)
        database = clone / ".beads" / "dolt" / "zz"
        subprocess.run(
            ["dolt", "remote", "add", "nas", url],
            cwd=database,
            check=True,
            capture_output=True,
            env=own_store_env(),
            timeout=120,
        )

        kept = _prune()
        discarded = _prune("--discard", "--dry-run")

        for result in (kept, discarded):
            said = result.output
            assert "remote nas was not counted: it is inside the clone or not there now" in said
            assert f"(see `dolt remote -v` in {database})" in said
            for part in ("planteduser", "PLANTED", "A@B", "share.git", "@nas", "git+file"):
                assert part not in said, part
        assert kept.exit_code == 1 and discarded.exit_code == 0
    finally:
        reap_dolt_server(clone / ".beads")
