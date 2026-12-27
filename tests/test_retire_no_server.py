"""``hive retire`` and ``reclaim`` on a clone with its own Beads store (bh-n12eax): the check
starts no Dolt server, the clone's own running one is stopped, and no other is ever signalled."""

from __future__ import annotations

import errno
import os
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
def fake_server(tmp_path_factory):
    """Start a process whose command line is ``dolt sql-server <args>``, running in a folder until
    signalled or teardown.  *deaf* ignores SIGTERM.  It is bash under that name: ``BASH_ENV`` does
    the waiting, before bash would look for a script called ``sql-server``."""
    scripts, started = tmp_path_factory.mktemp("fake-server"), []

    def start(
        folder: Path, *args: str, deaf: bool = False, opens: Path | None = None
    ) -> subprocess.Popen:
        folder.mkdir(parents=True, exist_ok=True)
        script = scripts / f"{len(started)}.sh"
        trap = "trap '' TERM\n" if deaf else ""
        held = f"exec 9<'{opens}'\n" if opens else ""
        script.write_text(f"{trap}{held}echo ready\nread line\nexit 0\n")
        process = subprocess.Popen(
            ["dolt", "sql-server", *args],
            executable="/bin/bash",
            cwd=folder,
            env={**os.environ, "BASH_ENV": str(script)},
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


@pytest.mark.parametrize("listed", [None, [(7, ["dolt", "sql-server"], None, os.getuid())]])
def test_what_cannot_be_read_is_could_not_tell(tmp_path, monkeypatch, listed):
    monkeypatch.setattr(dolt_offline, "_processes", lambda: listed)
    clone = tmp_path / "clone"
    assert not dolt_offline.servers(clone, tmp_path / "shared")  # no store to serve

    (clone / ".beads" / "dolt").mkdir(parents=True)

    assert dolt_offline.servers(clone, tmp_path / "shared").unknown


def test_an_unread_server_with_its_data_elsewhere_is_not_the_clones(tmp_path, monkeypatch):
    (tmp_path / "clone" / ".beads" / "dolt").mkdir(parents=True)
    argv = ["dolt", "sql-server", f"--data-dir={tmp_path}/other"]
    monkeypatch.setattr(dolt_offline, "_processes", lambda: [(7, argv, None, os.getuid())])

    assert not dolt_offline.servers(tmp_path / "clone", tmp_path / "shared")


def test_without_proc_ps_lists_and_lsof_places(monkeypatch):
    answers = {
        "ps": " 7 500 /usr/bin/dolt sql-server -P 1\n 8 0 dolt sql-server\n 9 0 vim sql-server\n",
        "lsof": "p7\nfcwd\nn/somewhere\n",
    }
    monkeypatch.setattr(dolt_offline, "_output", lambda command: answers[command[0]])

    assert [(pid, cwd, uid) for pid, _argv, cwd, uid in dolt_offline._ps_processes()] == [
        (7, "/somewhere", 500),
        (8, None, 0),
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


def _served(tmp_path: Path, monkeypatch, *args: str) -> tuple[str, str]:
    """How a server run in ``clone/.beads/dolt`` with *args* is judged, and the unknown note."""
    cwd = tmp_path / "clone" / ".beads" / "dolt"
    argv = ["dolt", "sql-server", *args]
    listed = [(999999999, argv, str(cwd), os.getuid())]
    monkeypatch.setattr(dolt_offline, "_processes", lambda: listed)
    monkeypatch.setattr(dolt_offline, "_ended", lambda _pid: False)  # there is no such process
    found = dolt_offline.servers(tmp_path / "clone", tmp_path / "shared")
    judged = "own" if found.inside else "pointed" if found.pointed else ""
    return judged or ("unknown" if found.unknown else "elsewhere"), found.unknown


_OTHER = "{tmp}/other/.beads/dolt"


@pytest.mark.parametrize(
    ("args", "judged"),
    [
        ((), "own"),
        (("-P", "3306", "-l", "debug", "--readonly", "--host=127.0.0.1"), "own"),
        (("--data-dir=sub",), "own"),
        ((f"--data-dir={_OTHER}",), "elsewhere"),
        (("--data-dir", _OTHER), "elsewhere"),
        (("--data-dir", "../../../other/.beads/dolt"), "elsewhere"),
        (("--multi-db-dir", _OTHER), "elsewhere"),
        (("--data-dir={tmp}/shared/dolt",), "elsewhere"),
        (("--data-dir=.", f"--data-dir={_OTHER}"), "pointed"),
        ((f"--doltcfg-dir={_OTHER}",), "pointed"),
        (("-data-dir", _OTHER), "unknown"),
        (("--data-dir",), "unknown"),
        (("--profile=planted",), "unknown"),
        (("--config", "missing.yaml"), "unknown"),
    ],
)
def test_every_folder_a_server_names_decides_whose_it_is(tmp_path, monkeypatch, args, judged):
    (tmp_path / "clone" / ".beads" / "dolt" / "sub").mkdir(parents=True)
    spelled = [arg.format(tmp=tmp_path) for arg in args]

    assert _served(tmp_path, monkeypatch, *spelled)[0] == judged


@pytest.mark.parametrize(
    ("text", "judged"),
    [
        ("log_level: warning\ncfg_dir: {tmp}/clone/.beads/dolt/.doltcfg\n", "own"),
        ("", "own"),
        ("data_dir: {tmp}/other\n", "elsewhere"),
        ("data_dir: ../../../other\n", "elsewhere"),
        ("cfg_dir: {tmp}/other\n", "pointed"),
        ("data_dir: ${{PLANTED}}\n", "unknown"),
        ("data_dir: [unclosed\n", "unknown"),
        ("- a list\n", "unknown"),
        ("data_dir: 7\n", "unknown"),
    ],
)
def test_the_config_file_decides_too(tmp_path, monkeypatch, text, judged):
    (tmp_path / "clone" / ".beads" / "dolt").mkdir(parents=True)
    (tmp_path / "server.yaml").write_text(text.format(tmp=tmp_path))

    assert _served(tmp_path, monkeypatch, f"--config={tmp_path}/server.yaml")[0] == judged


def test_a_database_linked_in_from_outside_is_never_the_clones_own(tmp_path, monkeypatch):
    (tmp_path / "clone" / ".beads" / "dolt").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    (tmp_path / "clone" / ".beads" / "dolt" / "zz").symlink_to(tmp_path / "other")

    assert _served(tmp_path, monkeypatch)[0] == "pointed"


@_READS_PROC
@pytest.mark.parametrize("spelled", ["equals", "apart", "relative", "shared"])
def test_a_server_started_in_the_clone_for_data_elsewhere_survives(
    world, fake_server, tmp_path, monkeypatch, spelled
):
    clone, _remote = _make_clone()
    _register()
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(tmp_path / "shared-server"))
    folder = "shared-server/dolt" if spelled == "shared" else "other/.beads/dolt"
    data = tmp_path / folder
    data.mkdir(parents=True)
    served = clone / ".git" / "served"
    served.mkdir()
    args = {
        "equals": [f"--data-dir={data}"],
        "apart": ["--data-dir", str(data)],
        "relative": ["--data-dir", os.path.relpath(data, served)],
        "shared": ["--data-dir", str(data)],
    }[spelled]
    server = fake_server(served, *args)

    code, output = _reclaim()

    assert code == 0, output
    assert "dolt server" not in output and server.poll() is None and not clone.exists()


@_READS_PROC
def test_a_nested_clones_server_is_stopped_and_its_store_named(world, fake_server):
    clone, _remote = _make_clone()
    _register()
    nested = clone / ".git" / "nested"
    (nested / ".git").mkdir(parents=True)
    server = fake_server(nested / ".beads" / "dolt")

    code, output = _reclaim()

    assert code == 0, output
    assert f"(pid {server.pid} (store of .git/nested))" in output
    assert server.wait(timeout=30) != 0


@_READS_PROC
def test_a_pid_given_to_another_process_is_not_signalled(world, fake_server, monkeypatch):
    clone, _remote = _make_clone()
    _register()
    server = fake_server(clone / ".git" / "served")
    looks = iter(range(100))
    monkeypatch.setattr(dolt_offline, "started", lambda _pid: str(next(looks)))
    monkeypatch.setattr(process_tree, "SystemClock", _Clock)

    code, output = _reclaim()

    assert code == 1, output
    assert "did not stop" in output and server.poll() is None and clone.exists()


def test_lsof_is_looked_for_in_sbin_too(monkeypatch):
    def output(command):
        if command[0] == "lsof":
            raise FileNotFoundError
        return f"{command[0]} ran"

    monkeypatch.setattr(dolt_offline, "_output", output)

    assert dolt_offline._lsof("-v") == "/usr/sbin/lsof ran"


def test_ps_reads_a_dolt_path_with_spaces(monkeypatch):
    answers = {
        "ps": " 7 500 /Users/a b/my tools/dolt sql-server -P 1\n"
        " 8 500 /opt/dolt --data-dir=/x sql-server\n 9 500 grep /usr/bin/dolt sql-server\n",
        "lsof": "",
    }
    monkeypatch.setattr(dolt_offline, "_output", lambda command: answers[command[0]])

    assert [(pid, argv[0]) for pid, argv, _cwd, _uid in dolt_offline._ps_processes()] == [
        (7, "/Users/a b/my tools/dolt"),
        (8, "/opt/dolt"),
    ]


_CONTAINER = ["dolt", "sql-server", "--host=0.0.0.0", "--port=3306"]


@pytest.mark.parametrize(
    ("args", "other_user", "judged"),
    [
        ([], True, "elsewhere"),
        ([], False, "unknown"),
        (["--data-dir={clone}/.beads/dolt"], True, "pointed"),
        (["--config={tmp}/server.yaml"], True, "pointed"),
        (["--surprise={clone}/.beads/dolt"], True, "pointed"),
    ],
    ids=["another-users", "ours", "names-the-clone", "its-config-does", "unknown-option-does"],
)
def test_another_users_unread_server_counts_only_if_it_names_the_clone(
    tmp_path, monkeypatch, args, other_user, judged
):
    clone = tmp_path / "clone"
    (clone / ".beads" / "dolt").mkdir(parents=True)
    (tmp_path / "server.yaml").write_text(f"data_dir: {clone}/.beads/dolt\n")
    argv = _CONTAINER + [arg.format(clone=clone, tmp=tmp_path) for arg in args]
    uid = os.getuid() + 1 if other_user else os.getuid()
    monkeypatch.setattr(dolt_offline, "_processes", lambda: [(999999999, argv, None, uid)])

    found = dolt_offline.servers(clone, tmp_path / "shared")

    said = "pointed" if found.pointed else "unknown" if found.unknown else "elsewhere"
    assert (said, found.inside) == (judged, ())


@_READS_PROC
@pytest.mark.parametrize("error", [errno.ENOSYS, errno.EPERM], ids=["old-kernel", "sandbox"])
def test_without_a_pidfd_the_server_is_still_stopped(world, fake_server, monkeypatch, error):
    clone, _remote = _make_clone()
    _register()
    server = fake_server(clone / ".git" / "served")

    def refused(_pid, _flags=0):
        raise OSError(error, os.strerror(error))

    monkeypatch.setattr(os, "pidfd_open", refused, raising=False)

    code, output = _reclaim()

    assert code == 0, output
    assert server.wait(timeout=30) != 0


def _database_file(folder: Path) -> Path:
    path = folder / "noms" / "manifest"
    path.parent.mkdir(parents=True)
    path.write_text("planted-dummy-value")
    return path


@_READS_PROC
@pytest.mark.parametrize("how", ["dolt-linked-out", "config-rewritten"])
def test_a_server_holding_a_database_outside_is_never_signalled(world, fake_server, tmp_path, how):
    clone, _remote = _make_clone()
    _register()
    data = clone / ".git" / "served"
    args = []
    if how == "dolt-linked-out":
        held = _database_file(tmp_path / "other" / ".dolt")
        (data / "zz").mkdir(parents=True)
        (data / "zz" / ".dolt").symlink_to(tmp_path / "other" / ".dolt")
        held = data / "zz" / ".dolt" / "noms" / "manifest"
    else:  # the file says the clone, the server was started on something else
        held = _database_file(tmp_path / "other" / ".dolt")
        (tmp_path / "server.yaml").write_text(f"data_dir: {data}\n")
        args = [f"--config={tmp_path}/server.yaml"]
    server = fake_server(data, *args, opens=held)

    code, output = _reclaim("--confirm")

    assert code == 1, output
    assert f"(pid {server.pid})" in output and server.poll() is None and clone.exists()


@_READS_PROC
def test_a_server_holding_the_clones_database_refuses_whatever_its_file_says(fake_server, tmp_path):
    held = _database_file(tmp_path / "clone" / ".beads" / "dolt" / "zz" / ".dolt")
    (tmp_path / "server.yaml").write_text(f"data_dir: {tmp_path}/other\n")
    pid = fake_server(tmp_path / "outside", f"--config={tmp_path}/server.yaml", opens=held).pid

    found = dolt_offline.servers(tmp_path / "clone", tmp_path / "shared")

    assert (found.inside, found.pointed) == ((), (pid,))


@_READS_PROC
@pytest.mark.parametrize("state", ["living", "zombie", "gone"])
def test_a_server_that_ended_after_the_listing_is_not_could_not_tell(
    fake_server, tmp_path, monkeypatch, state
):
    clone = tmp_path / "clone"
    server = fake_server(clone / ".beads" / "dolt")
    listed = [(server.pid, ["dolt", "sql-server"], str(clone / ".beads" / "dolt"), os.getuid())]
    monkeypatch.setattr(dolt_offline, "_processes", lambda: listed)
    monkeypatch.setattr(dolt_offline, "_open_files", lambda _pid: None)
    if state != "living":
        server.kill()
        os.waitid(os.P_PID, server.pid, os.WEXITED | os.WNOWAIT)  # ended, not yet collected
    if state == "gone":
        server.wait(timeout=30)

    found = dolt_offline.servers(clone, tmp_path / "shared")

    assert (found.inside, found.pointed) == ((), ())
    assert bool(found.unknown) is (state == "living")
