"""One process-start policy for the test harness.

``spawn`` is the ordinary policy on every platform.  It never clones pytest-xdist's
multithreaded worker and forces process tests to use importable top-level targets plus
serializable inputs.  A test that truly needs POSIX fork semantics must call
``isolated_fork_context`` and run outside xdist; the normal gate has a separate serial phase for
that reviewed marker.

``wait_for_signal`` is the parent side of a cross-process handshake: it returns when a child
signals on a pipe or when a watched child exits first, so the outcome is decided by the child and
never by a wall-clock deadline racing a slow spawn on a loaded host.
"""

from __future__ import annotations

import multiprocessing
import multiprocessing.connection
import os
import select
import sys
import threading
from collections.abc import Mapping
from multiprocessing.connection import Connection
from multiprocessing.context import BaseContext
from multiprocessing.process import BaseProcess


class UnsafeProcessStart(RuntimeError):
    """The requested process start mode is unsafe in the current test runner."""


def process_context() -> BaseContext:
    """Return the cross-platform context for ordinary real-process tests."""
    return multiprocessing.get_context("spawn")


def isolated_fork_context() -> BaseContext:
    """Return POSIX fork only for a reviewed test running outside pytest-xdist."""
    if os.environ.get("PYTEST_XDIST_WORKER"):
        raise UnsafeProcessStart("fork-isolated tests must not run inside a pytest-xdist worker")
    if threading.active_count() != 1:
        raise UnsafeProcessStart("fork-isolated tests require a single-threaded parent process")
    if sys.platform not in {"darwin", "linux"}:
        raise UnsafeProcessStart(f"fork-isolated tests are unsupported on {sys.platform}")
    return multiprocessing.get_context("fork")


def wait_for_signal(signal: Connection, *processes: BaseProcess) -> bool:
    """Block until a message arrives on *signal* or one of *processes* exits; True iff signalled.

    Both releases are definite events, so there is no deadline to race: a child that is slow to
    start is simply waited for, and a child that dies before signalling makes this return False
    at once (fail closed).  A message that arrived before its sender exited still counts.  A
    child that neither signals nor exits is a real hang, left to the suite's pytest-timeout
    backstop and the gate watchdog.  The message is consumed so the pipe can be reused.
    """
    ready = multiprocessing.connection.wait([signal, *(p.sentinel for p in processes)])
    if signal not in ready and not signal.poll():
        return False
    try:
        signal.recv()
    except EOFError:
        return False
    return True


def watch_exits(pids: Mapping[str, int]) -> dict[str, int]:
    """A pidfd per named live process (Linux), for :func:`wait_all_exited`. Open them while every
    process is known to be alive, so a pid recycled after its exit is never watched."""
    return {name: os.pidfd_open(pid) for name, pid in pids.items()}


def wait_all_exited(watched: Mapping[str, int]) -> None:
    """Block until every process :func:`watch_exits` opened has fully exited, then close the
    pidfds.  A pidfd polls readable only once the whole thread group is gone; there is no
    deadline, so a process that never exits is a real leak left to the pytest-timeout backstop."""
    poller = select.poll()
    left = set(watched.values())
    try:
        for fd in left:
            poller.register(fd, select.POLLIN)
        while left:
            for fd, _mask in poller.poll():
                poller.unregister(fd)
                left.discard(fd)
    finally:
        for fd in watched.values():
            os.close(fd)
