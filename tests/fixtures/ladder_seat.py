#!/usr/bin/env python3
"""A stand-in seat for the seat manager's stop ladder (bh-gp4mf). Standard library only.

It speaks the settled role-binary argv and plays one of ``LADDER_MODE``:

- ``done``: print a ``done`` SeatRun and exit 0;
- ``honor``: hang until the out-of-band control request arrives on stdin, then print a killed-run
  envelope (``terminal_reason: interrupted``) and exit 1; SIGTERM prints a ``sigterm`` envelope
  and exits 143;
- ``ignore``: hang, log every stdin line to ``LADDER_SEEN`` and act on none of them; SIGTERM
  prints a ``sigterm`` envelope and exits 143;
- ``stubborn``: hang, ignore stdin AND SIGTERM, so only a SIGKILL ends it.

Environment: ``LADDER_READY`` (written once the handlers are in place, so a test waits on a file,
not a clock), ``LADDER_SEEN``, ``LADDER_STARTS`` (one line per start, with the session id),
``LADDER_GRANDCHILD`` (a path: start a long-sleeping child in the seat's group and write its pid
there, so a test can check the reaper got it), ``LADDER_DELAY`` (seconds the ``done`` mode
waits before it prints, for a hand-run demo; the tests leave it unset). It never records
anything anywhere else.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import signal
import subprocess
import sys
import time

CONTROL = '"subtype": "interrupt"'


def _envelope(session_id: str, reason: str) -> str:
    return json.dumps(
        {"session_id": session_id, "cost_usd": 0.01, "usage": {}, "terminal_reason": reason}
    )


def _append(path: str | None, line: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    for flag in ("--workspace", "--bead", "--instructions", "--session_id", "--model"):
        parser.add_argument(flag, default="")
    parser.add_argument("--input-format", default="")
    parser.add_argument("--bundle", default="")
    args, _ = parser.parse_known_args()
    mode = os.environ.get("LADDER_MODE", "done")
    _append(os.environ.get("LADDER_STARTS"), args.session_id)

    grandchild = os.environ.get("LADDER_GRANDCHILD")
    if grandchild:
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(600)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _append(grandchild, str(child.pid))

    if mode == "done":
        time.sleep(float(os.environ.get("LADDER_DELAY") or 0))
        print(
            json.dumps(
                {
                    "outcome": {"status": "done", "summary": "ladder seat", "bead_id": args.bead},
                    "session_id": args.session_id,
                    "cost_usd": 0.02,
                    "usage": {},
                    "packs": [],
                }
            ),
            flush=True,
        )
        return 0

    terminated = {"flag": False}

    def on_term(_signum, _frame):
        terminated["flag"] = True

    signal.signal(signal.SIGTERM, signal.SIG_IGN if mode == "stubborn" else on_term)
    _append(os.environ.get("LADDER_READY"), str(os.getpid()))
    seen = os.environ.get("LADDER_SEEN")
    while True:
        if terminated["flag"]:
            print(_envelope(args.session_id, "sigterm"), flush=True)
            return 143
        ready, _, _ = select.select([sys.stdin], [], [], 0.05)
        if ready:
            line = sys.stdin.readline()
            if not line:  # stdin closed; keep hanging, a closed pipe is not a stop
                time.sleep(0.05)
                continue
            _append(seen, line.strip())
            if mode == "honor" and CONTROL in line:
                print(_envelope(args.session_id, "interrupted"), flush=True)
                return 1


if __name__ == "__main__":
    raise SystemExit(main())
