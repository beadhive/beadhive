#!/usr/bin/env python3
"""Fast-forward ``main`` to an attested-green staging tip (bh-8a4yr5): ``just promote-staging``.

Usage: ``promote-staging.py [HIVE]``. Exit 0 on a promotion (or nothing to promote), 1 on any
refusal. See :mod:`beadhive.work_promote`.
"""

from __future__ import annotations

import sys

from beadhive import config, registry, work_promote


def main(argv: list[str]) -> int:
    cfg = config.load()
    hive = argv[0] if argv else ""
    entry = registry.resolve_hive(cfg, hive) if hive else registry.current_hive(cfg)
    if not entry:
        print(f"✗ no managed hive for {hive or 'cwd'}", file=sys.stderr)
        return 1
    result = work_promote.promote(cfg, entry)
    print(
        ("✓ " if result.ok else "✗ ") + result.detail, file=sys.stdout if result.ok else sys.stderr
    )
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
