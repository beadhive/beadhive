#!/usr/bin/env python3
"""``just release``'s shared-integration origin check (bh-ox5obz): print the verdict, exit 0 when
clear (also for a hive not in shared mode, which fetches nothing) and 1 when refused.

Usage: scripts/release_origin_check.py [hive]. Deliberately a script and not a ``bh`` verb: a new
verb or flag changes the published operation catalog. It runs this tree's own code, so an older
installed ``bh`` cannot skip the check. See :mod:`beadhive.release_origin`."""

from __future__ import annotations

import sys

from beadhive import release


def main() -> int:
    verdict = release.origin_verdict(sys.argv[1] if len(sys.argv) > 1 else "")
    if verdict.detail:
        print(verdict.detail, file=sys.stdout if verdict.ok else sys.stderr)
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
