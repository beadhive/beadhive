"""Contain a test ``bd serve`` and everything it starts to the life of the test process that
spawned it (bh-pi6b33; the named gap in the isolation-fence retirement ADR, section 1).

``bd serve`` is a host process even when Dolt runs in a container, and it fork+execs a detached
``bd db-proxy-child`` (its own session, ``--idle-timeout -1ns``) that outlives the service. A test
worker killed with ``SIGKILL`` runs no teardown, so the pair (about 190 MB) stayed alive; Ryuk
sees containers only, and a pid-file sweep is ruled out.

On Linux :func:`wrap` returns a tiny shim that runs the real ``bd`` under :func:`main`, a
supervisor between the test process and ``bd serve``:

* it watches the PROCESS that spawned it through a pidfd, not a parent-death signal: a
  ``PR_SET_PDEATHSIG`` fires when the spawning THREAD exits, and a test may start its service
  lazily from a worker thread (``harness.hive``'s first-session hook), which would kill a
  healthy service mid-test;
* it is a child subreaper (``PR_SET_CHILD_SUBREAPER``), so the detached proxy, which ``setsid``
  cannot take out of its ancestry, is reparented to it, not to init, when ``bd serve`` exits;
* when its parent dies, or it is sent ``SIGTERM``/``SIGINT``/``SIGHUP`` (how
  :func:`beadhive_beads_client.service.stop` stops the recorded pid), it stops ``bd serve``, then
  every orphan left with it, by pid: they are its own children, so no pid can have been recycled;
* ``bd serve`` itself carries ``PR_SET_PDEATHSIG`` (``SIGTERM``) on the supervisor, the one
  residual: a supervisor that is itself ``SIGKILL``-ed still takes ``bd serve`` with it, but the
  proxy is then orphaned to init as before (the upstream ask on bh-pi6b33 covers it).

The shim is transparent: the real ``bd`` gets the same arguments, standard streams and
environment, and the shim exits with its status, so a record's ``bd_executable`` still works as a
``bd``. Everywhere else (macOS has neither pidfds nor subreapers) :func:`wrap` returns ``bd``
unchanged and the service is stopped at teardown only.

This file runs as a script under ``python -I`` (standard library only, no ``harness`` import).
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import select
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

#: ``prctl(2)`` options (``<linux/prctl.h>``).
PR_SET_PDEATHSIG, PR_SET_CHILD_SUBREAPER = 1, 36
#: What the supervisor passes on to ``bd serve`` as a request to stop.
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
#: How long ``bd serve``, then its orphans, get to exit on ``SIGTERM`` before ``SIGKILL``. Their
#: sum stays under ``ServiceSpec.stop_seconds`` (22 s), so ``service.stop`` never has to kill
#: the supervisor itself (which would orphan the proxy).
SERVE_GRACE_SECONDS, ORPHAN_GRACE_SECONDS = 10.0, 5.0
#: The shim's name, inside the directory the caller owns.
SHIM_NAME = "bd-contained"


def supported() -> bool:
    """Whether this host can contain a service: Linux with ``pidfd_open``."""
    return sys.platform == "linux" and hasattr(os, "pidfd_open")


def wrap(bd: str | os.PathLike[str], directory: Path) -> Path:
    """The executable a test should start ``bd serve`` through: a shim in ``directory`` (a
    directory the test owns, created ``0700`` if missing) that runs ``bd`` under :func:`main`,
    or ``bd`` itself where containment is not :func:`supported`."""
    bd = Path(bd)
    if not supported():
        return bd
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    shim = directory / SHIM_NAME
    command = shlex.join([sys.executable, "-I", str(Path(__file__).resolve()), str(bd)])
    shim.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
    shim.chmod(0o700)
    return shim


def _prctl(option: int, value: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _children() -> list[int]:
    """This process's live and unreaped children: its one task's ``children`` list, or, on a
    kernel without ``CONFIG_PROC_CHILDREN``, every ``/proc/<pid>/stat`` whose parent it is."""
    me = os.getpid()
    with contextlib.suppress(FileNotFoundError):
        return [int(pid) for pid in Path(f"/proc/{me}/task/{me}/children").read_text().split()]
    children = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            with contextlib.suppress(OSError, ValueError, IndexError):
                # ``pid (comm) state ppid ...``: comm may hold spaces, so split after its ``)``
                if int(entry.joinpath("stat").read_text().rpartition(")")[2].split()[1]) == me:
                    children.append(int(entry.name))
    return children


def _exit_status(status: int) -> int:
    """A shell's exit code for a ``waitpid`` status: the code, or ``128 + signal``."""
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return os.WEXITSTATUS(status)


class _Supervisor:
    def __init__(self, bd: str, args: list[str]) -> None:
        self.parent = os.getppid()
        self.parent_fd = os.pidfd_open(self.parent)
        self.wake_read, wake_write = os.pipe()
        os.set_blocking(self.wake_read, False)
        os.set_blocking(wake_write, False)
        signal.set_wakeup_fd(wake_write)
        self.requested: list[int] = []
        for number in STOP_SIGNALS:
            signal.signal(number, lambda number, _frame: self.requested.append(number))
        signal.signal(signal.SIGCHLD, lambda _number, _frame: None)  # wakes the poll
        _prctl(PR_SET_CHILD_SUBREAPER, 1)
        self.serve = self._spawn(bd, args)
        self.status: int | None = None

    def _spawn(self, bd: str, args: list[str]) -> int:
        me = os.getpid()

        def die_with_the_supervisor() -> None:
            _prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
            if os.getppid() != me:  # the supervisor died before the signal was armed
                os._exit(128 + signal.SIGTERM)

        process = subprocess.Popen(  # noqa: S603 - the caller's own bd, its own arguments
            [bd, *args],
            close_fds=True,
            preexec_fn=die_with_the_supervisor,  # noqa: PLW1509 - single-threaded here
            restore_signals=True,
        )
        # Reaped below with waitpid, never through Popen: forget it so it never waits itself.
        process.returncode = 0
        return process.pid

    def _reap(self) -> None:
        """Collect every exited child; record ``bd serve``'s status when it is one of them."""
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            if pid == self.serve:
                self.status = status

    def _drain(self) -> None:
        with contextlib.suppress(BlockingIOError):
            while os.read(self.wake_read, 512):
                pass

    def _wait(self, poller: select.poll, deadline: float | None) -> bool:
        """Wait for an event (a signal, a child's exit, the parent's death); False on deadline."""
        timeout = None if deadline is None else max(0.0, deadline - time.monotonic()) * 1000
        events = poller.poll(timeout)
        for fd, _mask in events:
            if fd == self.parent_fd:
                poller.unregister(fd)
                self.requested.append(signal.SIGTERM)
            else:
                self._drain()
        return bool(events) or deadline is None

    def run(self) -> int:
        poller = select.poll()
        poller.register(self.wake_read, select.POLLIN)
        poller.register(self.parent_fd, select.POLLIN)
        if os.getppid() != self.parent:  # it died before the pidfd was opened
            self.requested.append(signal.SIGTERM)
        deadline: float | None = None
        while True:
            self._reap()
            if self.status is not None:
                break
            requested, self.requested = self.requested, []
            for number in requested:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(self.serve, number)
                if deadline is None:
                    deadline = time.monotonic() + SERVE_GRACE_SECONDS
            if not self._wait(poller, deadline):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(self.serve, signal.SIGKILL)
                deadline = None  # SIGKILL needs no budget: its exit is the next event
        self._stop_orphans(poller)
        return _exit_status(self.status)

    def _stop_orphans(self, poller: select.poll) -> None:
        """Stop whatever ``bd serve`` left behind (reparented here): ``SIGTERM``, then
        ``SIGKILL`` after :data:`ORPHAN_GRACE_SECONDS`, until no child is left."""
        with contextlib.suppress(KeyError):
            poller.unregister(self.parent_fd)  # dead or alive, the orphans go now
        deadline = time.monotonic() + ORPHAN_GRACE_SECONDS
        signalled: dict[int, int] = {}
        while True:
            self._reap()
            orphans = _children()
            if not orphans:
                return
            number = signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL
            for pid in orphans:
                if signalled.get(pid) != number:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, number)
                    signalled[pid] = number
            self._wait(poller, deadline if number == signal.SIGTERM else None)


def main(argv: list[str]) -> int:
    """``bd_contain.py <bd> <bd arguments...>``: run ``bd`` contained; exit with its status."""
    if len(argv) < 2:
        print(f"usage: {argv[0]} <bd> [arguments...]", file=sys.stderr)
        return 2
    return _Supervisor(argv[1], argv[2:]).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
