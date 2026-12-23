#!/usr/bin/env python3
"""This frame's release lane (bh-7yqvzp): while a release is in flight, the frame's other remote
validation dispatches wait for it, so B's own ``release-exact`` run never queues behind them.

Usage:
  scripts/release_lane.py keep SHA           the lane's keeper (started by ``just bump``)
  scripts/release_lane.py end [--rev REV] [--why TEXT]
  scripts/release_lane.py status

``keep`` owns the lane for the bump commit SHA until it is ended, or for at most
``release.lane_max_hold_seconds``; ``just bump`` starts it detached (``release_bump_gate.py``).
``end`` ends the lane when it is REV's commit's (``just release``'s trap after the push, or an
operator abandoning a release; no ``--rev``: whichever release holds it).  Exit 0 either way:
ending a lane that is not held is not an error.  ``status`` prints the lane (exit 0 held, 1 not).

A script and not a ``bh`` verb: a new verb or flag changes the published operation catalog.
It runs this tree's own code.  See :mod:`beadhive.modules.work.application.release_lane`."""

from __future__ import annotations

import argparse
import subprocess

from beadhive import release, selective_validation


def _commit(rev: str) -> str | None:
    found = subprocess.run(
        ["git", "rev-parse", "--verify", "-q", f"{rev}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return found.stdout.strip() or None if found.returncode == 0 else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_lane.py")
    verbs = parser.add_subparsers(dest="verb", required=True)
    keep = verbs.add_parser("keep")
    keep.add_argument("sha")
    end = verbs.add_parser("end")
    end.add_argument("--rev", default="")
    end.add_argument("--why", default="ended by hand (abandon)")
    verbs.add_parser("status")
    args = parser.parse_args(argv)
    if args.verb == "keep":
        print(f"release lane keeper for {args.sha[:12]}: {release.lane_keep(args.sha)}")
        return 0
    if args.verb == "end":
        sha = _commit(args.rev) if args.rev else None
        if args.rev and sha is None:
            print(f"· release lane: {args.rev} names no commit here; nothing was ended")
            return 0
        release.lane_end(sha, why=args.why)
        return 0
    lane = selective_validation.release_lane(enabled_only=False)
    hold = lane.held() if lane is not None else None
    if hold is None:
        print("· release lane: not held")
        return 1
    print(f"· release lane: held for release {hold.sha} by pid {hold.pid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
