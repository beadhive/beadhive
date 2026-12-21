#!/usr/bin/env python3
"""Keep the crate's vendored build inputs equal to their repo sources (bh-ajspqt).

`crates/beadhive/build.rs` reads six files that live outside the crate directory, so
`cargo package` / `cargo publish` (which build from the packaged tarball) cannot see them:

* `docs/schemas/wire/index.json`
* `docs/schemas/wire/v<latest>/operation-catalog-v1.json` (the `latest` release of the index)
* `docs/schemas/wire/v<latest>/operation-catalog-v1.schema.json` (the build validates the
  catalog against it, bh-sywt02)
* `tests/oracle/native-owned.json`
* `tests/oracle/native-audit.ndjson` (the append-only switch audit log beside it, bh-fplzbl)
* `src/beadhive/assets/AGF-hint.md` (the AGF steering text `hive.context` prints; the build
  compiles it in the way it compiles the catalog, bh-26q57x)

They are copied under `crates/beadhive/vendor/` (see `vendored()` for the layout), and build.rs
prefers the in-crate copies.

* `--check` (default; run in `just architecture-structural-check`) fails when a vendored copy
  is missing or differs from its source, or a stale `v<other>` catalog is vendored.
* `--sync` rewrites the vendored copies from the sources. Run it whenever a wire release
  changes `index.json` / `latest` or the native-owned table changes (see docs/RELEASE-BUMP.md).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR = Path("crates") / "beadhive" / "vendor"


def vendored(root: Path) -> list[tuple[Path, Path]]:
    """(source, vendored copy) pairs, both absolute."""
    wire = root / "docs" / "schemas" / "wire"
    latest = json.loads((wire / "index.json").read_text())["latest"]
    vendor = root / VENDOR
    return [
        (wire / "index.json", vendor / "wire" / "index.json"),
        (
            wire / f"v{latest}" / "operation-catalog-v1.json",
            vendor / "wire" / f"v{latest}" / "operation-catalog-v1.json",
        ),
        (
            wire / f"v{latest}" / "operation-catalog-v1.schema.json",
            vendor / "wire" / f"v{latest}" / "operation-catalog-v1.schema.json",
        ),
        (root / "tests" / "oracle" / "native-owned.json", vendor / "native-owned.json"),
        (root / "tests" / "oracle" / "native-audit.ndjson", vendor / "native-audit.ndjson"),
        (
            root / "src" / "beadhive" / "assets" / "AGF-hint.md",
            vendor / "assets" / "AGF-hint.md",
        ),
    ]


def _vendor_files(root: Path) -> set[Path]:
    base = root / VENDOR
    return {p for p in base.rglob("*") if p.is_file()} if base.is_dir() else set()


def check(root: Path) -> list[str]:
    pairs = vendored(root)
    problems: list[str] = []
    for source, copy in pairs:
        rel = copy.relative_to(root)
        if not source.is_file():
            problems.append(f"source {source.relative_to(root)} is missing")
        elif not copy.is_file():
            problems.append(f"{rel} is missing")
        elif copy.read_bytes() != source.read_bytes():
            problems.append(f"{rel} differs from {source.relative_to(root)}")
    for stray in sorted(_vendor_files(root) - {copy for _, copy in pairs}):
        problems.append(f"{stray.relative_to(root)} is vendored but no longer a build.rs input")
    return problems


def sync(root: Path) -> None:
    pairs = vendored(root)
    base = root / VENDOR
    if base.is_dir():
        shutil.rmtree(base)
    for source, copy in pairs:
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, copy)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify without changing files")
    mode.add_argument("--sync", action="store_true", help="refresh the vendored copies")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not (args.root / "crates" / "beadhive").is_dir():
        print(f"sync-crate-vendor: no crates/beadhive under {args.root}", file=sys.stderr)
        return 1
    if args.sync:
        sync(args.root)
    problems = check(args.root)
    for problem in problems:
        print(f"sync-crate-vendor: {problem}", file=sys.stderr)
    if problems:
        print(
            "sync-crate-vendor: run `python3 scripts/sync-crate-vendor.py --sync`", file=sys.stderr
        )
        return 1
    print("crate vendor copies equal their repo sources")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
