"""Stand-in seat binary for the runtime conformance kit. Standard library only.

The kit hands a runtime ``<python> seat.py --hive <dir>`` as its ``bh-{role}`` seat command, so
this file speaks the settled role-binary argv (``--workspace --bead --instructions --session_id``)
and has to run in any interpreter, with no beadhive import. It plays one seat turn:

1. note the start in the hive (``starts/<bead>.log``) so the kit can count dispatches;
2. wait until the kit releases the turn (``release/<session_id>``), so ``observe()`` has a real
   ``running`` window to be checked in;
3. print ONE SeatRun JSON line on stdout and exit 0.

Like a real seat it only prints. It records nothing: no bead metadata, claim, status or label.
Getting the result to ``observe()`` is the runtime's job (hold the pipe and classify it, or
record it through the outcome sink).

``--conformance-turn <turn>`` (the kit appends it to the seat command for the checks that need
it) scripts how the turn ends, one of :data:`TURNS`: print ``done`` (the default) or
``blocked`` and exit 0, or print nothing and exit non-zero, exit 0, or die on SIGKILL.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path

SEAT_SCRIPT_NAME = "seat.py"

TURN_FLAG = "--conformance-turn"
TURN_DONE = "done"
TURN_BLOCKED = "blocked"
TURN_EXIT_NONZERO = "exit-nonzero"
TURN_EXIT_SILENT = "exit-silent"
TURN_SIGNAL = "signal"
TURNS = (TURN_DONE, TURN_BLOCKED, TURN_EXIT_NONZERO, TURN_EXIT_SILENT, TURN_SIGNAL)
#: The exit code of the ``exit-nonzero`` turn.
CRASH_EXIT_CODE = 1


def seat_run_line(bead: str, session_id: str, status: str = TURN_DONE) -> str:
    return json.dumps(
        {
            "outcome": {"status": status, "summary": "conformance turn", "bead_id": bead},
            "session_id": session_id,
            "cost_usd": 0.0,
            "usage": {},
            "packs": [],
        }
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hive", required=True)
    parser.add_argument(TURN_FLAG, dest="turn", choices=TURNS, default=TURN_DONE)
    parser.add_argument("--workspace", default="")
    parser.add_argument("--bead", required=True)
    parser.add_argument("--instructions", default="")
    parser.add_argument("--session_id", required=True)
    parser.add_argument("--model", default="")
    parser.add_argument("--bundle", default="")
    parser.add_argument("--input-format", default="")
    args, _unknown = parser.parse_known_args(argv)
    hive = Path(args.hive)

    starts = hive / "starts"
    starts.mkdir(parents=True, exist_ok=True)
    with (starts / f"{args.bead}.log").open("a", encoding="utf-8") as log:
        log.write(args.session_id + "\n")

    release = hive / "release" / args.session_id
    deadline = time.monotonic() + 120
    while not release.exists():
        if time.monotonic() > deadline:
            return 3
        time.sleep(0.02)

    if args.turn == TURN_SIGNAL:
        os.kill(os.getpid(), signal.SIGKILL)
    if args.turn == TURN_EXIT_NONZERO:
        return CRASH_EXIT_CODE
    if args.turn == TURN_EXIT_SILENT:
        return 0

    sys.stdout.write(seat_run_line(args.bead, args.session_id, args.turn) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
