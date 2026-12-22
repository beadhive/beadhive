#!/usr/bin/env python3
"""``just bump``'s gate of the bump tree B under ``release-exact`` (trust ADR Amendment RX, RX.5
and RX.7).

Usage: scripts/release_bump_gate.py [--hive HIVE] [--gate CMD]

Exit 0 when it took over B's gate: B's local gate runs in the background (a keys-path
``bh release attest --if-needed``, awaited by ``just release``) and B's own ``release-exact`` run
was fired beside it.  Under step 2 (RX.6, the entry's own ``release_push`` switch) exit 0 means
only B's ``release-exact`` run was started: B's local gate did NOT run, and ``just release`` runs,
before the push, the release keys that run does not prove (``scripts/release_push_gate.py
prepare``).  Either way, firing B's run takes this frame's release lane (bh-7yqvzp,
``scripts/release_lane.py``) until the release push ends.  Any other exit -- 4 when
``release-exact`` is not configured, which prints nothing and reads nothing past the config --
means ``just bump`` runs today's foreground ``bh release attest --if-needed``, so a failure here
is never a skipped gate.

A script and not a ``bh`` flag: a new verb or flag changes the published operation catalog.
It runs this tree's own code.  See :func:`beadhive.release.bump_tree_gate`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from beadhive import release

#: B's own release-exact run: this tree's remote-attest script (RX.7).
REMOTE = Path(__file__).resolve().with_name("release_attest_remote.py")
#: The release lane's keeper (bh-7yqvzp): this tree's release-lane script.
LANE = Path(__file__).resolve().with_name("release_lane.py")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_bump_gate.py")
    parser.add_argument("--hive", default="")
    parser.add_argument("--gate", default="")
    args = parser.parse_args(argv)
    return release.bump_tree_gate(
        args.hive,
        args.gate,
        remote_argv=[sys.executable, str(REMOTE)],
        lane_argv=[sys.executable, str(LANE)],
    )


if __name__ == "__main__":
    raise SystemExit(main())
