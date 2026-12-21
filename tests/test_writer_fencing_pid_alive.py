"""``pid_alive`` must call a SIGKILLed, exiting process dead (bh-iyiad2).

The writer-fencing harness decides a killed frame is gone with ``pid_alive``. A killed process
whose parent is slow to reap it is a zombie -- and ``kill(pid, 0)`` still succeeds on a zombie --
so ``pid_alive`` consults ``/proc/<pid>/stat``. The flake: the zombie is reaped by init *between*
the ``kill(pid, 0)`` and the ``/proc`` read, the read fails ``FileNotFoundError``, and the helper
treated "could not read" as "alive". These tests make that interleaving deterministic.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys

import pytest

from harness import writer_fencing
from harness.writer_fencing import pid_alive

needs_proc = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")


def _spawn() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])


@needs_proc
def test_a_live_process_is_alive() -> None:
    proc = _spawn()
    try:
        assert pid_alive(proc.pid)
    finally:
        proc.kill()
        proc.wait()


@needs_proc
def test_a_killed_unreaped_child_is_dead() -> None:
    proc = _spawn()
    os.kill(proc.pid, signal.SIGKILL)
    # Block until it has exited WITHOUT reaping it: it stays a zombie, on which kill(pid, 0)
    # still succeeds.
    os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
    os.kill(proc.pid, 0)
    assert not pid_alive(proc.pid)
    proc.wait()


@needs_proc
def test_a_zombie_reaped_between_the_signal_probe_and_the_proc_read_is_dead(monkeypatch) -> None:
    """kill(pid, 0) succeeded (the zombie existed) and the reaper then removed it before
    ``/proc/<pid>/stat`` was read: gone, not alive."""
    proc = _spawn()
    proc.kill()
    proc.wait()  # reaped: /proc/<pid> is gone
    assert not os.path.exists(f"/proc/{proc.pid}")
    real_kill = os.kill
    monkeypatch.setattr(
        writer_fencing.os,
        "kill",
        lambda pid, sig: None if (pid, sig) == (proc.pid, 0) else real_kill(pid, sig),
    )
    assert not pid_alive(proc.pid)


@needs_proc
@pytest.mark.parametrize("state", ["Z", "X", "x"])
def test_a_process_in_a_dead_state_is_dead_even_though_kill_succeeds(monkeypatch, state) -> None:
    """A SIGKILLed multithreaded process (a Go ``dolt sql-server``) passes through ``X (dead)`` on
    its way out of /proc; the kernel still accepts ``kill(pid, 0)`` then. That is the observed
    flake: ``/proc/<pid>/stat`` read ``1344120 (dolt) X 0 -1 -1 ...``; ``pid_alive`` said alive."""
    proc = _spawn()
    try:
        real_path = writer_fencing.Path

        class FakeStatPath(type(real_path())):
            def read_text(self, *args, **kwargs):
                if str(self) == f"/proc/{proc.pid}/stat":
                    return f"{proc.pid} (do (lt)) {state} 0 -1 -1 0 -1 4228108"
                return super().read_text(*args, **kwargs)

        monkeypatch.setattr(writer_fencing, "Path", FakeStatPath)
        assert not pid_alive(proc.pid)
    finally:
        proc.kill()
        proc.wait()


def test_a_live_process_is_alive_where_there_is_no_proc(monkeypatch) -> None:
    """On macOS there is no procfs: ``/proc/<pid>/stat`` raises FileNotFoundError for a LIVE
    process, which must not be mistaken for "reaped mid-probe". Runs on every platform."""
    real_path = writer_fencing.Path

    class NoProcPath(type(real_path())):
        def read_text(self, *args, **kwargs):
            if str(self).startswith("/proc/"):
                raise FileNotFoundError(str(self))
            return super().read_text(*args, **kwargs)

        def exists(self, *args, **kwargs):
            if str(self).startswith("/proc"):
                return False
            return super().exists(*args, **kwargs)

    monkeypatch.setattr(writer_fencing, "Path", NoProcPath)
    assert pid_alive(os.getpid())
