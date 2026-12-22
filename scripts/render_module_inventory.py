#!/usr/bin/env python3
"""Render the deterministic module inventory (Rust ADR A14, item 6).

The inventory is not committed (generated-artifacts ADR, Amendment 1): this script writes a
gitignored local copy, and the claim-time overlap warning builds it in process
(``beadhive.open_overlap``). ``--check`` keeps the invariant that matters, with no byte
comparison and no write: the build succeeds (every tracked ``.py`` / ``.rs`` file under
``src/``, ``packages/`` and ``crates/`` maps to exactly one module) and the document validates
against the committed schema.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from beadhive.module_inventory import InventoryError, build_inventory, render

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / ".bh" / "generated" / "module-inventory-v1.json"
SCHEMA = ROOT / "docs" / "design" / "module-inventory-v1.schema.json"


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
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail unless the inventory is total and schema-valid; writes nothing",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        text = rendered()
    except InventoryError as error:
        parser.error(str(error))
    if args.check:
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        try:
            Draft202012Validator(schema).validate(json.loads(text))
        except ValidationError as error:
            parser.error(f"the module inventory does not match {SCHEMA.name}: {error.message}")
        return 0
    output = args.output or TARGET
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
