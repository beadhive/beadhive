#!/usr/bin/env python3
"""Render the deterministic public transport projection inventory.

The output is a gitignored local file (generated-artifacts ADR, Amendment 1): nothing commits or
reads it. ``contract_release.py`` renders the inventory in memory, and
``tests/test_transport_inventory.py`` renders it fresh and validates it against the committed
schema.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from beadhive.transport_inventory import document

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / ".bh" / "generated" / "transport-projection-inventory-v1.json"


def rendered() -> str:
    return json.dumps(document(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=TARGET)
    args = parser.parse_args(argv)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered(), encoding="utf-8")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
