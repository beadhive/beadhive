"""A worker's daemons are stopped when the worker exits, however it exits (bh-k02fo2).

The factory found a ``dolt sql-server``, ``bd serve`` and ``bd db-proxy-child`` from the per-worker
``ApiBdHive`` template and a ``bh-git-broker.py`` from the signed-HQ fixture alive hours after
their workers were gone: both were stopped only by a fixture teardown the dying worker never
reached. Each case here runs a stand-in worker in its own process: it starts a fake daemon in its
own session through the real registration path, then either fails (an uncaught exception) or is
sent ``SIGTERM`` as the watchdog does; the daemon must be gone either way.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from harness.readiness import wait_pid_gone

pytestmark = [
    pytest.mark.reads_repo(paths=["**"]),
    pytest.mark.skipif(os.name != "posix", reason="sessions and SIGTERM are POSIX"),
]

TESTS = Path(__file__).resolve().parent

#: The fake daemon: ready once it has printed a line; the default SIGTERM ends it.
DAEMON = "import signal; print('armed', flush=True)\nwhile True:\n    signal.pause()\n"

#: The fake Git broker: binds its endpoint (a plain file is enough for ``start_broker``) and waits.
BROKER = (
    "import signal, sys\nfrom pathlib import Path\nPath(sys.argv[3]).touch()\n"
    "while True:\n    signal.pause()\n"
)

#: The stand-in worker: ``kind`` picks the registration path, ``mode`` how the worker ends.
WORKER = """\
import os, signal, subprocess, sys, types
from pathlib import Path
kind, mode, scratch = sys.argv[1], sys.argv[2], Path(sys.argv[3])
daemon_script = scratch / "daemon.py"

def start_daemon():
    daemon = subprocess.Popen(
        [sys.executable, str(daemon_script)], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    assert daemon.stdout.readline().startswith("armed")
    return daemon

if kind == "registry":
    from harness import worker_exit
    daemon = start_daemon()
    worker_exit.stop_process_at_exit(daemon)
    pid = daemon.pid
elif kind == "discarded":
    from harness import worker_exit
    daemon = start_daemon()
    worker_exit.discard(worker_exit.stop_process_at_exit(daemon))
    pid = daemon.pid
elif kind == "bd_hive":
    # The real shared_bd_hive with a fake ApiBdHive whose "servers" are one daemon.
    class ApiBdHive:
        def __init__(self, root):
            self.daemon = start_daemon()

        def close(self):
            if self.daemon.poll() is None:
                self.daemon.terminate()
            self.daemon.wait()

    sys.modules["harness.bd_serve"] = types.SimpleNamespace(ApiBdHive=ApiBdHive)

    class Factory:
        def mktemp(self, name):
            path = scratch / name
            path.mkdir()
            return path

    from harness.integration_templates import shared_bd_hive
    pid = shared_bd_hive(Factory()).daemon.pid
elif kind == "broker":
    import test_hq_authority_backend as backend
    remote = scratch / "hq.git"
    remote.mkdir()
    (remote / "bh-git-broker.py").write_text((scratch / "broker.py").read_text())
    process = backend._PreparedHq.start_broker(remote, scratch / "git.sock", scratch / "log")
    pid = process.pid
else:
    raise SystemExit(f"unknown kind {kind}")

print(pid, flush=True)
if mode == "fail":
    raise RuntimeError("the worker's session failed")
while True:  # until the test's SIGTERM
    signal.pause()
"""


def _run_worker(tmp_path: Path, kind: str, mode: str) -> tuple[int, int, str]:
    """Run the stand-in worker; returns (daemon pid, worker exit status, worker stderr)."""
    (tmp_path / "daemon.py").write_text(DAEMON)
    (tmp_path / "broker.py").write_text(BROKER)
    worker = subprocess.Popen(
        [sys.executable, "-c", WORKER, kind, mode, str(tmp_path)],
        cwd=TESTS,
        env={**os.environ, "PYTHONPATH": str(TESTS)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = worker.stdout.readline().strip()
        if not line:
            _, stderr = worker.communicate(timeout=60)
            pytest.fail(f"the stand-in worker did not start its daemon:\n{stderr}")
        pid = int(line)
        if mode == "sigterm":
            worker.send_signal(signal.SIGTERM)
        _, stderr = worker.communicate(timeout=60)
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.communicate()
    return pid, worker.returncode, stderr


def _kill(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


@pytest.mark.parametrize("kind", ["registry", "bd_hive", "broker"])
@pytest.mark.parametrize("mode", ["fail", "sigterm"])
def test_a_worker_s_daemon_is_stopped_when_the_worker_exits(tmp_path, kind, mode) -> None:
    pid, status, stderr = _run_worker(tmp_path, kind, mode)
    try:
        assert wait_pid_gone(pid, 30.0), f"the {kind} daemon outlived its worker ({mode})"
    finally:
        _kill(pid)  # only if the assertion failed: the daemon is this test's own
    if mode == "fail":
        assert status == 1 and "the worker's session failed" in stderr, stderr
    else:  # the signal still ends the worker, and its status says so
        assert status == -signal.SIGTERM, stderr


def test_a_discarded_callback_is_not_run(tmp_path) -> None:
    pid, status, _ = _run_worker(tmp_path, "discarded", "fail")
    try:
        assert status == 1
        os.kill(pid, 0)  # still running: its owner said it had stopped it itself
    finally:
        _kill(pid)
        wait_pid_gone(pid, 30.0)
