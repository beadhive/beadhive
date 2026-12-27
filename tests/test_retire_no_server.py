"""``hive retire`` and ``reclaim`` on a clone with its own Beads store (bh-n12eax): the check
starts no Dolt server, the clone's own running one is stopped, and no other is ever signalled."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from beadhive import retire, safety
from beadhive.adapters import dolt_offline, process_tree
from beadhive.cli import app
from test_archive_prune_keeps import _clone, _prune, adir
from test_hive_reclaim import _make_clone, _register

__all__ = ["adir"]  # fixture, re-exported for pytest

_READS_PROC = pytest.mark.reads_host(kinds=["proc"])


@pytest.fixture
def fake_server():
    """Start a process that reads as ``dolt sql-server`` in a folder; it runs until signalled or
    teardown.  *deaf* ignores SIGTERM."""
    started = []

    def start(folder: Path, *args: str, deaf: bool = False) -> subprocess.Popen:
        folder.mkdir(parents=True, exist_ok=True)
        script = ("trap '' TERM; " if deaf else "") + "echo ready; read line"
        process = subprocess.Popen(
            ["dolt", "-c", script, "sql-server", *args],
            executable="/bin/bash",
            cwd=folder,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        started.append(process)
        assert process.stdout.readline() == b"ready\n"
        return process

    yield start
    for process in started:
        process.communicate(b"\n", timeout=30)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += 10


def _reclaim(*args: str):
    result = CliRunner().invoke(app, ["hive", "reclaim", "mr", *args])
    return result.exit_code, result.output


@_READS_PROC
def test_only_a_server_running_inside_the_clone_is_its_own(fake_server, tmp_path):
    clone, shared = tmp_path / "clone", tmp_path / "shared-server"
    (tmp_path / "linked").symlink_to(clone)
    mine = fake_server(clone / ".beads" / "dolt").pid
    fake_server(shared / "dolt")
    fake_server(tmp_path / "clone-other" / ".beads" / "dolt")
    named = fake_server(tmp_path / "elsewhere", f"--data-dir={clone}/.beads/dolt").pid

    for spelled in (clone, tmp_path / "linked"):
        found = dolt_offline.servers(spelled, shared)
        assert (found.inside, found.pointed, found.unknown) == ((mine,), (named,), "")
    assert not dolt_offline.servers(tmp_path / "nothing", shared)


@_READS_PROC
def test_a_shared_server_kept_inside_the_clone_is_never_its_own(fake_server, tmp_path):
    pid = fake_server(tmp_path / "clone" / "shared" / "dolt").pid

    found = dolt_offline.servers(tmp_path / "clone", tmp_path / "clone" / "shared")

    assert (found.inside, found.pointed) == ((), (pid,))


@pytest.mark.parametrize("listed", [None, [(7, ["dolt", "sql-server"], None)]])
def test_what_cannot_be_read_is_could_not_tell(tmp_path, monkeypatch, listed):
    monkeypatch.setattr(dolt_offline, "_processes", lambda: listed)
    clone = tmp_path / "clone"
    assert not dolt_offline.servers(clone, tmp_path / "shared")  # no store to serve

    (clone / ".beads" / "dolt").mkdir(parents=True)

    assert dolt_offline.servers(clone, tmp_path / "shared").unknown


def test_an_unread_server_with_its_data_elsewhere_is_not_the_clones(tmp_path, monkeypatch):
    (tmp_path / "clone" / ".beads" / "dolt").mkdir(parents=True)
    argv = ["dolt", "sql-server", f"--data-dir={tmp_path}/other"]
    monkeypatch.setattr(dolt_offline, "_processes", lambda: [(7, argv, None)])

    assert not dolt_offline.servers(tmp_path / "clone", tmp_path / "shared")


def test_without_proc_ps_lists_and_lsof_places(monkeypatch):
    answers = {
        "ps": "  7 /usr/bin/dolt sql-server -P 1\n  8 dolt sql-server\n  9 vim sql-server\n",
        "lsof": "p7\nfcwd\nn/somewhere\n",
    }
    monkeypatch.setattr(dolt_offline, "_output", lambda command: answers[command[0]])

    assert [(pid, cwd) for pid, _argv, cwd in dolt_offline._ps_processes()] == [
        (7, "/somewhere"),
        (8, None),
    ]


@_READS_PROC
@pytest.mark.parametrize("verb", ["retire", "reclaim"])
def test_the_clones_own_server_is_stopped_and_the_run_goes_through(world, fake_server, verb):
    clone, _remote = _make_clone()
    _register()
    server = fake_server(clone / ".git" / "served")

    result = CliRunner().invoke(app, ["hive", verb, "mr"])

    assert result.exit_code == 0, result.output
    assert f"stopped the clone's own (pid {server.pid})" in result.output
    assert server.wait(timeout=30) != 0
    assert not clone.exists()


@_READS_PROC
def test_a_dry_run_and_a_refused_run_stop_nothing(world, fake_server):
    clone, _remote = _make_clone()
    _register()
    server = fake_server(clone / ".git" / "served")

    code, output = _reclaim("--dry-run")
    assert code == 0, output
    assert f"would stop the clone's own (pid {server.pid})" in output

    (clone / "file.txt").write_text("not committed")
    code, output = _reclaim()
    assert code == 1, output
    assert server.poll() is None and clone.exists()


@_READS_PROC
def test_a_server_elsewhere_that_names_the_clone_refuses_and_lives(world, fake_server, tmp_path):
    clone, _remote = _make_clone()
    _register()
    server = fake_server(tmp_path / "outside", f"--data-dir={clone}/.beads/dolt")

    code, output = _reclaim("--confirm")

    assert code == 1, output
    assert f"(pid {server.pid})" in output and "nothing was removed or changed" in output
    assert server.poll() is None and clone.exists()


@_READS_PROC
def test_a_server_that_does_not_stop_refuses(world, fake_server, monkeypatch):
    clone, _remote = _make_clone()
    _register()
    server = fake_server(clone / ".git" / "served", deaf=True)
    monkeypatch.setattr(process_tree, "SystemClock", _Clock)

    with pytest.raises(typer.Exit):
        retire.reclaim_hive("mr")

    assert server.poll() is None and clone.exists()


def test_could_not_tell_refuses_until_confirm(world, monkeypatch):
    clone, _remote = _make_clone()
    _register()
    (clone / ".beads" / "dolt").mkdir(parents=True)
    (clone / ".git" / "info" / "exclude").write_text(".beads/\n")
    monkeypatch.setattr(dolt_offline, "_processes", lambda: None)
    monkeypatch.setattr(safety, "_bd_dolt_status_payload", lambda _path: None)

    code, output = _reclaim()
    assert code == 1, output
    assert "could not tell whether a Dolt server runs on it" in output and clone.exists()

    code, output = _reclaim("--confirm")
    assert code == 0, output
    assert "could not tell" in output and not clone.exists()


@_READS_PROC
def test_prune_keeps_an_archive_with_a_server_and_discard_leaves_it_running(adir, fake_server):
    clone = _clone(adir, "served")
    server = fake_server(clone / ".git" / "served")

    kept = _prune()
    assert kept.exit_code == 1, kept.output
    assert f"(pid {server.pid}), which bh does not stop" in kept.output and clone.exists()

    discarded = _prune("--discard")
    assert discarded.exit_code == 0, discarded.output
    assert f"(pid {server.pid}), which bh does not stop" in discarded.output
    assert server.poll() is None and not clone.exists()


@pytest.mark.parametrize("answer", [True, False, None], ids=["remote", "no-remote", "unread"])
def test_a_store_in_the_clone_is_never_asked_of_bd(world, monkeypatch, answer):
    clone, _remote = _make_clone()
    (clone / ".beads" / "dolt").mkdir(parents=True)
    (clone / ".git" / "info" / "exclude").write_text(".beads/\n")

    def never(_path):
        raise AssertionError("bd would start a server in the clone")

    monkeypatch.setattr(safety, "_bd_dolt_status_payload", lambda _path: {})
    monkeypatch.setattr(safety, "_bd_has_dolt_remote", never)
    monkeypatch.setattr(dolt_offline, "has_remote", lambda _clone: answer)

    result = safety.assess_retire(clone)

    assert result.verdict == safety.RetireVerdict.NEEDS_BACKUP
    said = {True: "has a remote configured", False: "no remote configured", None: "not be read"}
    assert said[answer] in " ".join(result.reasons)


@pytest.mark.parametrize("broken", ["no-dolt", "unreadable"])
def test_a_store_that_cannot_be_read_answers_nothing(tmp_path, monkeypatch, broken):
    database = tmp_path / ".beads" / "dolt" / "zz" / ".dolt"
    database.mkdir(parents=True)
    if broken == "no-dolt":
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))

    assert dolt_offline.has_remote(tmp_path) is None
