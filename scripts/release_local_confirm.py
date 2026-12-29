#!/usr/bin/env python3
"""``just release``'s optional local confirm, before the push (bh-wzlj6i, trust ADR Amendment
PE, PE.6).

Usage: scripts/release_local_confirm.py TAG [--hive HIVE]

With the host key ``release.local_confirm_keys`` unset (the default) it prints nothing and exits
0.  Set, it exits 0 only when every listed attest key holds a local green for the commit ``TAG``
names; any other end stops ``just release`` with nothing pushed.  The runs go in a child process
group of their own, so an interrupt or a failure takes every one of them down.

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

from beadhive import config, release

_STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
#: How long the child group has to record its runs as interrupted and remove its checkouts.
STOP_GRACE_SECONDS = 60.0


class _Stopped(BaseException):
    pass


def supervise(argv: list[str], *, grace: float = STOP_GRACE_SECONDS) -> int:
    """Run ``argv`` in its own process group; its exit code, or ``128 + signal`` when this
    process is told to stop.  Stopped or failed, nothing of the group is left running."""

    def stop(signum, _frame):
        for sig in _STOP_SIGNALS:
            signal.signal(sig, signal.SIG_IGN)
        raise _Stopped(signum)

    previous = {sig: signal.signal(sig, stop) for sig in _STOP_SIGNALS}
    child = None
    rc = 1
    try:
        child = subprocess.Popen(argv, start_new_session=True)
        rc = child.wait()
        return rc if rc >= 0 else 128 - rc
    except _Stopped as stopped:
        rc = 128 + stopped.args[0]
        if child is not None:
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


def _interrupt(signum, _frame):
    signal.signal(signum, signal.SIG_IGN)
    raise KeyboardInterrupt(f"signal {signum}")


def _leave_venv() -> None:
    """Run the keys with the ``PATH`` a ``bh work check`` gives them, not ``uv run``'s venv."""
    venv = os.environ.pop("VIRTUAL_ENV", "")
    if venv:
        own = os.path.join(venv, "bin")
        parts = os.environ.get("PATH", "").split(os.pathsep)
        os.environ["PATH"] = os.pathsep.join(part for part in parts if part != own)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_local_confirm.py")
    parser.add_argument("tag")
    parser.add_argument("--hive", default="")
    parser.add_argument("--run", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.run:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, _interrupt)
        _leave_venv()
        try:
            with config.process_load_memo():
                return release.release_local_confirm(args.tag, args.hive)
        except KeyboardInterrupt as exc:
            print(f"✗ release local confirm: interrupted ({exc})", file=sys.stderr)
            return 130
    if not config.release_local_confirm_keys():
        return 0
    worker = [sys.executable, "-u", str(Path(__file__).resolve()), args.tag, "--run"]
    rc = supervise([*worker, "--hive", args.hive])
    if rc != 0:
        print(
            f"✗ release local confirm did not pass (exit {rc}): NOTHING WAS PUSHED.\n"
            "  The bump is still local and fully reversible: "
            f"{config.BINARY_ALIAS} release recover",
            file=sys.stderr,
        )
        release.release_local_confirm_abandoned(args.tag, args.hive)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
