#!/usr/bin/env python3
"""Render the deterministic module inventory (Rust ADR A14, item 6)."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from beadhive.module_inventory import InventoryError, build_inventory, render

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "docs" / "design" / "module-inventory-v1.json"


def tracked_files(root: Path | None = None) -> list[str]:
    root = root or ROOT
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
    )
    return [path.decode() for path in result.stdout.split(b"\0") if path]


def rendered(root: Path | None = None) -> str:
    root = root or ROOT
    return render(build_inventory(root, tracked_files(root)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail when the artifact would change")
    args = parser.parse_args(argv)
    try:
        text = rendered()
    except InventoryError as error:
        parser.error(str(error))
    if args.check:
        if not TARGET.exists() or TARGET.read_text(encoding="utf-8") != text:
            parser.error(f"{TARGET.relative_to(ROOT)} is stale; render it without --check")
        return 0
    TARGET.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
