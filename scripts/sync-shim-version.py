#!/usr/bin/env python3
"""Verify the wheel and the Rust shim ship one version (ADR Decision 6, bh-vhh6cu).

`--check` fails on any mismatch among:

* `[project] version` in pyproject.toml (the wheel),
* `[workspace.package] version` in Cargo.toml (the crate, which every member inherits),
* the `beadhive` entry of Cargo.lock,
* the release tag, when one is supplied (`--tag`) or HEAD carries exactly one `v*` tag,

and checks the wire release the crate embeds: build.rs embeds `docs/schemas/wire/index.json`
`latest`, so `latest` must name a non-deprecated release with a catalog on disk, and, when a
built value is supplied (`--embedded-wire`), it must equal `latest`.

Without `--check` it rewrites Cargo.toml's workspace version and the Cargo.lock `beadhive` entry
to the pyproject version (the release hook uses this). Sync mode skips the HEAD-tag comparison:
the pre-bump hook runs while HEAD still carries the PREVIOUS release tag, so it is only compared
when `--tag` is given explicitly.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_WORKSPACE_VERSION = re.compile(r'^(version\s*=\s*)"[^"]*"', re.MULTILINE)


def _workspace_package_span(text: str) -> tuple[int, int]:
    """Start and end offsets of the `[workspace.package]` table body."""
    head = re.search(r"^\[workspace\.package\]\s*$", text, re.MULTILINE)
    if head is None:
        raise ValueError("Cargo.toml has no [workspace.package] table")
    tail = re.search(r"^\[", text[head.end() :], re.MULTILINE)
    return head.end(), head.end() + (tail.start() if tail else len(text) - head.end())


def cargo_version(root: Path) -> str:
    version = (
        tomllib.loads((root / "Cargo.toml").read_text()).get("workspace", {}).get("package", {})
    ).get("version")
    if not isinstance(version, str):
        raise ValueError("Cargo.toml has no [workspace.package] version")
    return version


def lock_version(root: Path) -> str | None:
    lock = root / "Cargo.lock"
    if not lock.is_file():
        return None
    for package in tomllib.loads(lock.read_text()).get("package", []):
        if package.get("name") == "beadhive":
            return str(package.get("version"))
    raise ValueError("Cargo.lock has no beadhive package")


def head_tag(root: Path) -> str | None:
    result = subprocess.run(
        ["git", "tag", "--points-at", "HEAD", "--list", "v*"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    tags = result.stdout.split() if result.returncode == 0 else []
    return tags[0] if len(tags) == 1 else None


def wire_problems(root: Path, embedded: str | None) -> list[str]:
    wire = root / "docs" / "schemas" / "wire"
    index = json.loads((wire / "index.json").read_text())
    latest = index.get("latest")
    entry = next((r for r in index.get("releases", []) if r.get("version") == latest), None)
    problems: list[str] = []
    if not isinstance(latest, str) or entry is None:
        return [f"wire index `latest` {latest!r} has no `releases` entry"]
    if entry.get("deprecated") is True:
        problems.append(f"wire index `latest` {latest} is deprecated")
    if not (wire / f"v{latest}" / "operation-catalog-v1.json").is_file():
        problems.append(f"wire release {latest} has no operation catalog on disk")
    if embedded is not None and embedded != latest:
        problems.append(f"crate embeds wire release {embedded}, index.json latest is {latest}")
    return problems


def check(root: Path, tag: str | None, embedded: str | None, *, head: bool = True) -> list[str]:
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    problems: list[str] = []
    crate = cargo_version(root)
    if crate != version:
        problems.append(f"Cargo.toml workspace version {crate} != pyproject version {version}")
    locked = lock_version(root)
    if locked is not None and locked != version:
        problems.append(f"Cargo.lock beadhive version {locked} != pyproject version {version}")
    # Sync mode runs in the pre-bump hook, when HEAD still carries the PREVIOUS release tag, so it
    # never falls back to the HEAD tag (`head=False`); the hook passes `--tag v$new` instead.
    tag = tag if tag is not None or not head else head_tag(root)
    if tag is not None and tag != f"v{version}":
        problems.append(f"tag {tag} != v{version} (pyproject version)")
    problems.extend(wire_problems(root, embedded))
    return problems


def sync(root: Path) -> None:
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    path = root / "Cargo.toml"
    text = path.read_text()
    start, end = _workspace_package_span(text)
    body = _WORKSPACE_VERSION.sub(lambda m: f'{m.group(1)}"{version}"', text[start:end], count=1)
    path.write_text(text[:start] + body + text[end:])
    # Refresh the lock offline: only the versions of the workspace members that inherit the
    # workspace version change (beadhive and the publish=false bd-api-v0-client-gen tool; see
    # release._cargo_bump_is_version_only).
    subprocess.run(["cargo", "update", "-p", "beadhive", "--offline"], cwd=root, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify without changing files")
    parser.add_argument(
        "--tag", help="release tag to require (--check default: a single v* tag on HEAD)"
    )
    parser.add_argument("--embedded-wire", help="wire release read from a built crate")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not (args.root / "Cargo.toml").is_file():
        print(
            f"sync-shim-version: no Cargo.toml under {args.root}; there is no crate version to "
            f"check or sync",
            file=sys.stderr,
        )
        return 1
    if not args.check:
        sync(args.root)
    problems = check(args.root, args.tag, args.embedded_wire, head=args.check)
    for problem in problems:
        print(f"sync-shim-version: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"wheel, crate and wire release agree (beadhive {cargo_version(args.root)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
