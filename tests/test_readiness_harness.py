"""Unit coverage for the readiness helpers in tests/harness/readiness.py."""

from __future__ import annotations

import errno
import os
import subprocess
import sys

import pytest

from harness import readiness
from harness.isolation_probe import PidWatch
from harness.readiness import ReadyFifo, wait_pid_gone


def test_fifo_delivers_lines_from_a_real_child(tmp_path):
    fifo = ReadyFifo(tmp_path / "ready.fifo")
    code = "import sys; open(sys.argv[1], 'w').write('4242\\n')"
    subprocess.run([sys.executable, "-c", code, str(fifo.path)], check=True, timeout=30)
    assert fifo.wait_pid() == 4242


def test_fifo_times_out_loudly_when_nothing_writes(tmp_path):
    fifo = ReadyFifo(tmp_path / "ready.fifo")
    with pytest.raises(AssertionError, match="readiness line"):
        fifo.wait(timeout=0.2)


def test_wait_pid_gone_blocks_until_exit():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    assert not wait_pid_gone(proc.pid, 0.2)
    proc.kill()
    proc.wait()
    assert wait_pid_gone(proc.pid, 5)


@pytest.fixture
def pidfd_einval(monkeypatch):
    """``pidfd_open`` answers as Linux does while a process is being reaped."""

    def refuse(pid, flags=0):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))

    monkeypatch.setattr(readiness.os, "pidfd_open", refuse, raising=False)


def _reaped_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_einval_for_a_process_that_is_gone_means_gone(pidfd_einval):
    pid = _reaped_pid()
    assert wait_pid_gone(pid, 0)
    watch = PidWatch([pid])
    assert watch.alive() == []


def test_einval_for_a_living_process_is_not_gone(pidfd_einval):
    assert not wait_pid_gone(os.getpid(), 0)
    with pytest.raises(OSError, match=os.strerror(errno.EINVAL)):
        PidWatch([os.getpid()])


def test_einval_for_a_living_process_keeps_waiting_within_the_same_limit(monkeypatch, pidfd_einval):
    waits = []
    monkeypatch.setattr(readiness, "_wait_gone_portable", lambda *args: waits.append(args) or False)
    assert not wait_pid_gone(os.getpid(), 7.5)
    assert waits == [(os.getpid(), 7.5)]
