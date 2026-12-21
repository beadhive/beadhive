#!/usr/bin/env python3
"""Fail when an installed beadhive measures a different release than the wheel it came from.

Run by an install's own interpreter (the flake's ``release-measurement`` check runs it with each
bundle env's ``python``). It compares two digests of one release:

* ``installed_release()`` of the beadhive importable here, the digest a frame's heartbeat
  reports and HQ looks up in the release catalog;
* ``scripts/release-manifest.py``'s fold of the wheel, the digest the catalog records.

Both use the same ``beadhive-tree-sha256-v1`` fold, so they differ only when an installer
changed packaged bytes (bh-ppkfrd: Nix's patchShebangs rewrote five ``#!/bin/sh`` scripts). On
a mismatch it names the files that differ and exits 1. It never adjusts the measurement.

    python scripts/release-parity.py --label packages.latest dist/beadhive-0.54.1-py3-none-any.whl
"""

from __future__ import annotations

import argparse
import functools
import importlib.metadata
import importlib.util
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


@functools.cache
def _manifest():
    # Load by path: the sibling script is not a module on sys.path in an installed env.
    spec = importlib.util.spec_from_file_location("_release_manifest", HERE / "release-manifest.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def differing_members(wheel_path: Path, distribution: importlib.metadata.Distribution) -> list[str]:
    """Measured member names whose installed bytes are missing, extra or not the wheel's."""
    measured_member = _manifest()._measurement().measured_member
    with zipfile.ZipFile(wheel_path) as wheel:
        packed = {
            info.filename: wheel.read(info)
            for info in wheel.infolist()
            if not info.is_dir() and measured_member(info.filename)
        }
    installed = {}
    for item in distribution.files or []:
        name = str(item)
        path = distribution.locate_file(item)
        if measured_member(name) and path.is_file():
            installed[name] = path.read_bytes()
    problems = []
    for name in sorted(set(packed) | set(installed)):
        if name not in installed:
            problems.append(f"{name}: in the wheel, not installed")
        elif name not in packed:
            problems.append(f"{name}: installed, not in the wheel")
        elif installed[name] != packed[name]:
            problems.append(f"{name}: installed bytes differ from the wheel's")
    return problems


def parity(
    wheel_path: Path, installed_digest: str, distribution: importlib.metadata.Distribution
) -> tuple[str, list[str]]:
    """``(wheel digest, problems)``; no problems means the install measures as the wheel."""
    expected = str(_manifest().build_manifest(wheel_path, commit="")["measured_digest"])
    if installed_digest == expected:
        return expected, []
    problems = [f"installed_release() {installed_digest} != wheel fold {expected}"]
    return expected, problems + differing_members(wheel_path, distribution)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("wheel", type=Path, help="the beadhive wheel the catalog measures")
    parser.add_argument("--label", default="beadhive", help="install name used in messages")
    args = parser.parse_args(argv)

    from beadhive.release_measurement import installed_release

    installed = installed_release()["digest"]
    expected, problems = parity(args.wheel, installed, importlib.metadata.distribution("beadhive"))
    if problems:
        sys.stderr.write(f"{args.label}: measures a different release than {args.wheel.name}\n")
        sys.stderr.writelines(f"  {problem}\n" for problem in problems)
        return 1
    sys.stdout.write(f"{args.label}: installed_release() {installed} == wheel fold {expected}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
