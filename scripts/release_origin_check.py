#!/usr/bin/env python3
"""``just release``'s shared-integration origin check (bh-ox5obz): print the verdict, exit 0 when
clear (also for a hive not in shared mode, which fetches nothing) and 1 when refused.

Usage: scripts/release_origin_check.py [hive [push-remote]]; a push-remote that differs from the
shared remote is refused in shared mode. Deliberately a script and not a ``bh`` verb: a new
verb or flag changes the published operation catalog. It runs this tree's own code, so an older
installed ``bh`` cannot skip the check. See :mod:`beadhive.release_origin`."""

from __future__ import annotations

import sys

from beadhive import release


def main() -> int:
    args = sys.argv[1:]
    verdict = release.origin_verdict(
        args[0] if args else "", args[1] if len(args) > 1 and args[1] else None
    )
    if verdict.detail:
        print(verdict.detail, file=sys.stdout if verdict.ok else sys.stderr)
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
