"""Stop a test worker's long-lived daemons when the worker exits, however it exits (bh-k02fo2).

A session- or worker-scoped resource that runs a daemon (the conformance ``ApiBdHive``'s ``dolt
sql-server`` and ``bd serve``, the signed-HQ fixture's ``bh-git-broker.py``) used to be stopped
only by its fixture's teardown. A worker that never reaches teardown -- ``SIGTERM`` from
``scripts/test-watchdog.py`` on a timeout, a ``SIGHUP``, an interpreter exit past a crashed
session -- left the daemon running with ``ppid`` 1.

:func:`at_exit` registers a stop callback that runs, once, on the first of:

* normal interpreter exit (:mod:`atexit`), so a failed session or test still stops it;
* ``SIGTERM`` or ``SIGHUP`` to the worker: every callback runs, then the signal's previous
  disposition takes over (the default one re-delivers the signal, so the worker still dies of it
  and its exit status says so);
* :func:`discard` when the owner has stopped the resource itself.

Callbacks run only in the process that registered them, never in a forked child. Each callback
stops its own resource by pid; nothing here signals anything itself.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import signal
import subprocess
import threading
from collections.abc import Callable, Hashable
from types import FrameType
from typing import Any

__all__ = ["at_exit", "discard", "run_all", "stop_process_at_exit"]

#: Signals that end a worker and run the registered callbacks first.
EXIT_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)
)

_lock = threading.RLock()
_callbacks: dict[Hashable, tuple[int, Callable[[], None]]] = {}
_installed_pid: int | None = None
_previous: dict[int, Any] = {}


def at_exit(callback: Callable[[], None], *, key: Hashable | None = None) -> Hashable:
    """Run ``callback`` when this process exits (see the module docstring). Returns its key."""
    key = callback if key is None else key
    with _lock:
        _callbacks[key] = (os.getpid(), callback)
        _install()
    return key


def discard(key: Hashable) -> None:
    """Forget ``key``'s callback without running it: its owner stopped the resource."""
    with _lock:
        _callbacks.pop(key, None)


def run_all() -> None:
    """Run (and forget) every callback this process registered; one failing does not stop the
    rest."""
    with _lock:
        mine = [
            (key, callback) for key, (pid, callback) in _callbacks.items() if pid == os.getpid()
        ]
        for key, _ in mine:
            _callbacks.pop(key, None)
    for _, callback in reversed(mine):  # last started, first stopped
        with contextlib.suppress(Exception):
            callback()


def stop_process_at_exit(process: subprocess.Popen[Any], *, wait: float = 5.0) -> Hashable:
    """Terminate ``process`` (then kill it after ``wait`` seconds) at exit; keyed by itself."""

    def stop() -> None:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    return at_exit(stop, key=process)


def _on_signal(signum: int, frame: FrameType | None) -> None:
    run_all()
    previous = _previous.get(signum, signal.SIG_DFL)
    if callable(previous):
        previous(signum, frame)
        return
    if previous == signal.SIG_IGN:
        return
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _install() -> None:
    """Hook :mod:`atexit` and the exit signals once per process (a forked child re-hooks)."""
    global _installed_pid
    if _installed_pid == os.getpid():
        return
    _installed_pid = os.getpid()
    atexit.register(run_all)
    if threading.current_thread() is not threading.main_thread():
        return  # signal handlers can only be set from the main thread; atexit still holds
    for signum in EXIT_SIGNALS:
        current = signal.getsignal(signum)
        if current is _on_signal or current == signal.SIG_IGN or current is None:
            continue  # already hooked, deliberately ignored, or not set from Python
        with contextlib.suppress(OSError, ValueError):
            signal.signal(signum, _on_signal)
            _previous[signum] = current
