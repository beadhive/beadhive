"""bh-7wp2y — the session-scoped backstop that reaps dolt sql-servers a teardown never reached.

`harness.world.reap_dolt_server` is a fixture finalizer, and a finalizer does not run when the
pytest process is killed mid-suite: six consecutive sessions each left the same slow real-server
tests running, against tmp dirs pytest had already deleted. So this tests the backstop that lives
OUTSIDE any test's lifecycle, and — more importantly — tests that it cannot reach anything it
should not.

Uses a stand-in `dolt` executable (a shell script that sleeps) rather than a real dolt: the sweep
selects on argv and on whether the `--config` path still exists, and neither of those needs a real
server. No `bd`, no dolt, no ports.
"""

from __future__ import annotations

import contextlib
import getpass
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from harness.readiness import ReadyFifo, wait_pid_gone
from harness.world import orphaned_dolt_servers, sweep_orphaned_dolt_servers


@pytest.fixture
def fake_dolt(tmp_path):
    """A `dolt` on disk that sleeps, so it can be found by argv and killed like the real one."""
    binary = tmp_path / "bin" / "dolt"
    binary.parent.mkdir(parents=True)
    # NOT `exec sleep`: exec replaces the process image, and with it the argv the sweep selects on.
    binary.write_text("#!/bin/sh\nsleep 120\n")
    binary.chmod(0o755)
    started: list[subprocess.Popen] = []

    def _start(config_path):
        proc = subprocess.Popen([str(binary), "sql-server", "--config", str(config_path)])
        started.append(proc)
        _wait_until_visible(proc.pid)
        return proc

    _start.binary = binary
    yield _start
    for proc in started:
        with contextlib.suppress(OSError):
            os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


def _wait_until_visible(pid: int, timeout: float = 5.0) -> None:
    """`ps` can lag a fresh fork by a beat; poll rather than sleep a guessed constant."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = subprocess.run(["ps", "-p", str(pid)], capture_output=True, text=True)
        if str(pid) in (res.stdout or ""):
            return
        time.sleep(0.05)
    raise TimeoutError(f"pid {pid} never appeared in ps")


def _config(tmp_path, name: str):
    """A server dir holding a config file, shaped like the one bd writes."""
    server_dir = tmp_path / name
    server_dir.mkdir(parents=True)
    cfg = server_dir / "dolt-server-config.yaml"
    cfg.write_text("listener:\n  port: 3308\n")
    return cfg


@pytest.fixture
def isolated_sweep_root():
    """A nested pytest root that a concurrent outer controller cannot sweep.

    The stateful suite's controllers all sweep the shared ``pytest-of-<user>`` root.  A nested
    proof rooted anywhere below it therefore exposes its deliberately orphaned fake server to
    every sibling controller.  Put the nested proof beside that shared root so only the nested
    controller's explicitly scoped sweep can see it.
    """
    # Use the hermetic run's TMPDIR directly.  Under xdist a worker's basetemp is
    # ``pytest-of-<user>/pytest-N/popen-gwN``; deriving a parent from that path puts the proof
    # back inside the controller's global ``pytest-of-<user>`` sweep root.
    with tempfile.TemporaryDirectory(
        prefix="bh-dolt-sweep-proof-", dir=tempfile.gettempdir()
    ) as root:
        yield Path(root)


def test_nested_sweep_root_is_outside_controller_sweep_root(isolated_sweep_root):
    """Identify the controller root without consulting the worker's tmp-path hierarchy.

    This mirrors the production controller's no-``--basetemp`` calculation.  In an xdist worker,
    the old fixture put its directory directly below this root and this assertion failed.
    """
    controller_sweep_root = Path(tempfile.gettempdir()) / f"pytest-of-{getpass.getuser()}"

    assert not isolated_sweep_root.is_relative_to(controller_sweep_root)


def test_a_server_whose_config_dir_was_deleted_is_orphaned(tmp_path, fake_dolt):
    """The observed pathology exactly: a live server pointing at a pytest tmp dir that pytest's
    retention policy has already removed."""
    cfg = _config(tmp_path, "gone")
    proc = fake_dolt(cfg)
    shutil.rmtree(cfg.parent)

    found = orphaned_dolt_servers(tmp_path)

    assert proc.pid in [pid for pid, _cfg in found]


def test_a_server_whose_config_still_exists_is_left_alone(tmp_path, fake_dolt):
    """This is what keeps the sweep off a run currently IN FLIGHT — a live session's config is
    still on disk, so it is never a candidate. The limit is deliberate, not incidental."""
    cfg = _config(tmp_path, "live")
    proc = fake_dolt(cfg)

    assert proc.pid not in [pid for pid, _cfg in orphaned_dolt_servers(tmp_path)]


def test_a_server_outside_the_tmp_root_is_never_a_candidate(tmp_path, fake_dolt):
    """The operator's own servers (~/.beads/shared-server, ~/.beadhive/cache/<hive>/.beads) live
    outside the pytest tmp tree. A `pkill -f "dolt sql-server"` would take them with it; scoping
    to the caller's own root is what makes this safe to run unattended at session start."""
    outside = tmp_path / "outside"
    cfg = _config(outside, "operators-real-server")
    proc = fake_dolt(cfg)
    shutil.rmtree(cfg.parent)

    found = orphaned_dolt_servers(tmp_path / "pytest-root")

    assert found == []
    assert proc.poll() is None  # still running, untouched


def test_the_sweep_actually_kills_what_it_reports(tmp_path, fake_dolt):
    """The backstop's whole job. Reports what it reaped so a run says out loud that it cleaned up
    after a previous one, rather than doing it silently."""
    cfg = _config(tmp_path, "gone")
    proc = fake_dolt(cfg)
    shutil.rmtree(cfg.parent)

    killed = sweep_orphaned_dolt_servers(tmp_path)

    assert proc.pid in [pid for pid, _cfg in killed]
    proc.wait(timeout=10)
    assert proc.poll() is not None


def test_a_narrow_COLUMNS_does_not_hide_the_orphan(tmp_path, fake_dolt, monkeypatch):
    """`ps` truncates each command line to $COLUMNS even when its output is a pipe, and pytest
    sets COLUMNS in its xdist workers — so the `--config <path>` this sweep keys on fell off the
    end of the line and the sweep found nothing while reporting success. Caught by these tests
    passing serially and failing under `-n auto`; pinned here because a backstop that silently
    no-ops is worse than no backstop."""
    monkeypatch.setenv("COLUMNS", "80")
    cfg = _config(tmp_path, "gone-under-a-narrow-terminal")
    proc = fake_dolt(cfg)
    shutil.rmtree(cfg.parent)

    assert proc.pid in [pid for pid, _cfg in orphaned_dolt_servers(tmp_path)]


def test_the_session_sweep_reaps_a_detached_orphan_without_any_pid_namespace(tmp_path):
    """bh-1e1b9k: the sweep is the backstop for a server nothing else will stop. A PID namespace
    (the bwrap fence) kills a leaked server when the run ends; the ``none`` adapter, macOS and a
    bare ``pytest`` have no such thing. So prove the sweep alone does it, on the exact leaked
    shape: a server detached from a launcher that has already exited (reparented, in its own
    session), whose config directory is gone.

    No sleeps: the server publishes its pid on a fifo once it is running (readiness handshake),
    and the end is a pidfd wait on that pid. The sweep is handed ``tmp_path`` as its root, so it
    can see nothing but this test's own process.
    """
    ready = ReadyFifo(tmp_path / "ready")
    binary = tmp_path / "bin" / "dolt"
    binary.parent.mkdir()
    binary.write_text(
        f"#!{sys.executable}\n"
        "import os, signal\n"
        f"open({str(ready.path)!r}, 'w').write(str(os.getpid()) + '\\n')\n"
        "signal.pause()\n"
    )
    binary.chmod(0o755)
    cfg = _config(tmp_path, "leaked")
    launcher = subprocess.run(
        ["sh", "-c", '"$@" </dev/null >/dev/null 2>&1 &', "launcher", str(binary), "sql-server",
         "--config", str(cfg)],
        start_new_session=True,
        check=False,
        timeout=60,
    )  # fmt: skip
    assert launcher.returncode == 0  # the launcher is gone; the server is nobody's child
    pid = ready.wait_pid()
    try:
        assert wait_pid_gone(pid, timeout=0) is False, "the server must be running before the sweep"
        shutil.rmtree(cfg.parent)

        killed = sweep_orphaned_dolt_servers(tmp_path)

        assert pid in [reaped for reaped, _cfg in killed]
        assert wait_pid_gone(pid, timeout=60), "the sweep reported the kill but the server lives"
    finally:
        # Never signal a pid already confirmed dead: the number may have been reused.
        if wait_pid_gone(pid, timeout=0) is False:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        ready.close()


def test_the_sweep_is_a_no_op_when_there_is_nothing_to_reap(tmp_path):
    """Runs at every session start, so the empty case is the common one."""
    assert sweep_orphaned_dolt_servers(tmp_path) == []


def test_nested_sweep_root_is_hidden_from_concurrent_controller(isolated_sweep_root, fake_dolt):
    """A sibling stateful controller cannot consume the nested proof's fake orphan."""
    cfg = _config(isolated_sweep_root, "nested-proof")
    proc = fake_dolt(cfg)
    shutil.rmtree(cfg.parent)

    concurrent_root = Path(tempfile.gettempdir()) / f"pytest-of-{getpass.getuser()}"
    concurrent_candidates = orphaned_dolt_servers(concurrent_root)
    nested_candidates = orphaned_dolt_servers(isolated_sweep_root)

    assert proc.pid not in [pid for pid, _cfg in concurrent_candidates]
    assert proc.pid in [pid for pid, _cfg in nested_candidates]


def test_xdist_controller_reaps_prior_session_orphan_at_start(isolated_sweep_root, fake_dolt):
    """The plugin hook runs on the controller before xdist workers start."""
    cfg = _config(isolated_sweep_root, "prior-session")
    proc = fake_dolt(cfg)
    shutil.rmtree(cfg.parent)
    repo = Path(__file__).parents[1]

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-n",
            "2",
            "-q",
            "-s",
            "tests/unit/test_pure_module_independence.py::test_operation_catalog_import_has_no_ambient_or_runtime_dependencies",
            "--basetemp",
            str(isolated_sweep_root / "current-session"),
        ],
        cwd=repo,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "dolt sweep (session start): reaped 1 orphaned sql-server(s)" in result.stdout
    proc.wait(timeout=10)


def test_xdist_controller_reaps_worker_orphan_at_end(isolated_sweep_root, fake_dolt):
    """The plugin hook runs on the controller after xdist workers have stopped."""
    repo = Path(__file__).parents[1]
    pid_path = isolated_sweep_root / "worker-orphan.pid"
    child_test = isolated_sweep_root / "test_create_worker_orphan.py"
    child_test.write_text(
        """\
import os
import shutil
import subprocess
import time
from pathlib import Path

def test_create_worker_orphan(tmp_path):
    cfg = tmp_path / "server" / "dolt-server-config.yaml"
    cfg.parent.mkdir()
    cfg.write_text("listener:\\n  port: 3308\\n")
    proc = subprocess.Popen(
        [os.environ["BH_TEST_FAKE_DOLT"], "sql-server", "--config", str(cfg)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        seen = subprocess.run(["ps", "-p", str(proc.pid)], capture_output=True, text=True)
        if str(proc.pid) in seen.stdout:
            break
        time.sleep(0.05)
    else:
        raise AssertionError(f"worker orphan {proc.pid} never appeared in ps")
    Path(os.environ["BH_TEST_ORPHAN_PID"]).write_text(str(proc.pid))
    shutil.rmtree(cfg.parent)
"""
    )
    environment = dict(os.environ)
    environment["BH_TEST_FAKE_DOLT"] = str(fake_dolt.binary)
    environment["BH_TEST_ORPHAN_PID"] = str(pid_path)
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(repo / "tests"), str(repo / "src"), environment.get("PYTHONPATH", "")]
    )

    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "stateful_fixtures",
                "-n",
                "2",
                "-q",
                "-s",
                str(child_test),
                "--basetemp",
                str(isolated_sweep_root / "current-session"),
            ],
            cwd=repo,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "dolt sweep (session end): reaped 1 orphaned sql-server(s)" in result.stdout
    finally:
        if pid_path.is_file():
            with contextlib.suppress(OSError, ValueError):
                os.kill(int(pid_path.read_text()), signal.SIGKILL)
