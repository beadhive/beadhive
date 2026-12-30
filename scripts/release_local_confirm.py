#!/usr/bin/env python3
"""``just release``'s optional local confirm, before the push (bh-wzlj6i, trust ADR Amendment
PE, PE.6).

Usage: scripts/release_local_confirm.py TAG [--hive HIVE] [--recheck]

With the host key ``release.local_confirm_keys`` unset (the default) it prints nothing and exits
0.  Set, it exits 0 only when every listed attest key holds a local green for the commit ``TAG``
names and ``TAG`` still names the integration branch's tip; any other end stops ``just release``
with nothing pushed.  ``--recheck`` asks the same again, running nothing, on the push line.  The
runs go in a child process group of their own, so an interrupt or a failure takes every one of
them down.

A script and not a ``bh`` flag: a new verb or flag changes the published operation catalog.
It runs this tree's own code.  See :func:`beadhive.release.release_local_confirm`."""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path

_STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
#: How long the child group has to record its runs as interrupted and remove its checkouts.
STOP_GRACE_SECONDS = 60.0


class _Stopped(BaseException):
    pass


def supervise(argv: list[str], *, grace: float = STOP_GRACE_SECONDS) -> int:
    """Run ``argv`` in its own session; its exit code, or ``128 + signal`` when this process is
    told to stop.  Stopped or failed, nothing of its group is left running.  Killed outright,
    the child is signalled by the kernel (``PDEATHSIG``)."""
    from beadhive.run import _die_with_parent

    caught: list[int] = []
    child = None

    def stop(signum, _frame):
        if caught:
            return
        caught.append(signum)
        if child is not None:  # while ``Popen`` runs, only note it: the child would be lost
            raise _Stopped(signum)

    previous = {sig: signal.signal(sig, stop) for sig in _STOP_SIGNALS}
    rc = 1
    try:
        child = subprocess.Popen(argv, preexec_fn=_die_with_parent)
        if caught:
            raise _Stopped(caught[0])
        rc = child.wait()
        return rc if rc >= 0 else 128 - rc
    except _Stopped as stopped:
        rc = 128 + stopped.args[0]
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=grace)
        return rc
    finally:
        if child is not None and rc != 0:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _leads_group() -> bool:
    return os.getpgrp() == os.getpid()


def _kill_group(*_args) -> None:
    os.killpg(os.getpgrp(), signal.SIGKILL)


def _interrupt(signum, _frame):
    """The worker's stop: pass it to every process of its group, then unwind.  The alarm is for
    a worker whose supervisor is gone and whose unwinding hangs."""
    for sig in _STOP_SIGNALS:
        signal.signal(sig, signal.SIG_IGN)
    if _leads_group():
        signal.signal(signal.SIGALRM, _kill_group)
        signal.alarm(int(STOP_GRACE_SECONDS))
        os.killpg(os.getpgrp(), signal.SIGTERM)
    raise KeyboardInterrupt(f"signal {signum}")


def _leave_venv() -> None:
    """Run the keys with the ``PATH`` a ``bh work check`` gives them, not ``uv run``'s venv."""
    venv = os.environ.pop("VIRTUAL_ENV", "")
    if venv:
        own = os.path.join(venv, "bin")
        parts = os.environ.get("PATH", "").split(os.pathsep)
        os.environ["PATH"] = os.pathsep.join(part for part in parts if part != own)


def _work(tag: str, hive: str) -> int:
    supervisor = os.getppid()
    for sig in _STOP_SIGNALS:
        signal.signal(sig, _interrupt)
    _leave_venv()
    try:
        from beadhive import config, release

        with config.process_load_memo():
            return release.release_local_confirm(tag, hive)
    except KeyboardInterrupt as exc:
        with contextlib.suppress(OSError):
            print(f"✗ release local confirm: interrupted ({exc})", file=sys.stderr, flush=True)
        # Nobody is left to sweep the group: a key that ignored SIGTERM ends here.
        if os.getppid() != supervisor and _leads_group():
            _kill_group()
        return 130


def _check(args) -> int:
    from beadhive import config_release

    if not config_release.release_local_confirm_keys():
        return 0
    if args.recheck:
        from beadhive import config, release

        with config.process_load_memo():
            return release.release_local_confirm_recheck(args.tag, args.hive)
    worker = [sys.executable, "-u", str(Path(__file__).resolve()), args.tag, "--run"]
    return supervise([*worker, "--hive", args.hive])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_local_confirm.py")
    parser.add_argument("tag")
    parser.add_argument("--hive", default="")
    parser.add_argument("--recheck", action="store_true", help="read only, just before the push")
    parser.add_argument("--run", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.run:
        return _work(args.tag, args.hive)
    try:
        rc = _check(args)
    except KeyboardInterrupt:
        rc = 130
    except Exception as exc:  # noqa: BLE001 -- an unreadable config refuses, without a traceback
        print(f"✗ release local confirm: {type(exc).__name__}: {exc}", file=sys.stderr)
        rc = 1
    if rc != 0:
        print(
            f"✗ release local confirm did not pass (exit {rc}): NOTHING WAS PUSHED.\n"
            "  `just release` again reuses the keys already green on this commit.\n"
            "  The bump is still local and fully reversible: bh release recover",
            file=sys.stderr,
        )
        with contextlib.suppress(Exception):
            from beadhive import release

            release.release_local_confirm_abandoned(args.tag, args.hive)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
