#!/usr/bin/env python3
"""Check a release's built files against the set it must publish (bh-lnjw6p, ADR A12).

Two checks the release workflow runs before anything is published:

* `check --version V DIR...` walks the directories and requires EXACTLY the files
  `beadhive.release_artifacts.expected_artifacts(V)` names: each expected artifact matched by one
  file, and no stray distribution (a `.whl`, `.tar.gz`, `.tar.xz`, `.sh` or `.sum` that matches
  nothing, say a second platform wheel at another manylinux level). Sidecars the build carries
  along (cargo-dist's `.json` manifests and per-archive `.sha256`) are ignored. With `--paths`
  it prints the matched paths, one per line and sorted, for the attest and verify loops.

* `auditwheel --tag manylinux_2_34_x86_64 REPORT` reads the text `auditwheel show` printed for a
  Linux platform wheel and requires the tag auditwheel computes from the binary's external
  symbol versions to be no newer than the wheel's tag, for the same architecture. This is the
  second opinion N2 asked for: platform-wheel.py scans only GLIBC_ symbol versions, auditwheel
  checks every library the binary links against its manylinux policy.

Stdlib only, and `release_artifacts.py` is loaded by path, so it runs without installing beadhive
(the release runners call it with a bare `python3`).
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: Files that look like a distribution or a release asset and so must be accounted for.
_DISTRIBUTION = re.compile(r".*(\.whl|\.tar\.gz|\.tar\.xz|\.sh|\.sum)$")
_CONSISTENT = re.compile(r'consistent with the following platform tag: "([^"]+)"')
_MANYLINUX = re.compile(r"manylinux_(\d+)_(\d+)_(\w+)")


class AssetError(Exception):
    """The files are not exactly the release's artifact set."""


def _artifacts_module():
    spec = importlib.util.spec_from_file_location(
        "_release_artifacts", ROOT / "src" / "beadhive" / "release_artifacts.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve the module by name while it executes
    spec.loader.exec_module(module)
    return module


def match_release(version: str, files: list[Path]) -> dict[str, Path]:
    """Map each expected artifact's pattern to its one file; raise on a gap, a double or a stray."""
    expected = _artifacts_module().expected_artifacts(version)
    found: dict[str, list[Path]] = {a.pattern: [] for a in expected}
    strays: list[str] = []
    for path in files:
        owners = [a.pattern for a in expected if a.matches(path.name)]
        if owners:
            for pattern in owners:
                found[pattern].append(path)
        elif _DISTRIBUTION.fullmatch(path.name):
            strays.append(path.name)
    problems = [f"missing {pattern}" for pattern, hits in found.items() if not hits]
    problems += [
        f"{len(hits)} files match {pattern}: {', '.join(sorted(p.name for p in hits))}"
        for pattern, hits in found.items()
        if len(hits) > 1
    ]
    problems += [f"unexpected {name}" for name in sorted(strays)]
    if problems:
        raise AssetError("; ".join(problems))
    return {pattern: hits[0] for pattern, hits in found.items()}


def check_auditwheel(report: str, tag: str) -> str:
    """The tag auditwheel reported, when it is no newer than *tag* and of the same architecture."""
    claimed = _MANYLINUX.fullmatch(tag)
    if claimed is None:
        raise AssetError(f"{tag} is not a manylinux_X_Y_<arch> tag")
    found = _CONSISTENT.search(" ".join(report.split()))
    if found is None:
        raise AssetError("auditwheel did not report a platform tag the wheel is consistent with")
    reported = _MANYLINUX.fullmatch(found.group(1))
    if reported is None or reported.group(3) != claimed.group(3):
        raise AssetError(f"auditwheel reports {found.group(1)}, not a {claimed.group(3)} tag")
    need = (int(reported.group(1)), int(reported.group(2)))
    if need > (int(claimed.group(1)), int(claimed.group(2))):
        raise AssetError(f"auditwheel reports {found.group(1)}, newer than the wheel's {tag}")
    return found.group(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="require exactly the release's artifact set")
    check.add_argument("--version", required=True)
    check.add_argument("--paths", action="store_true", help="print the matched paths")
    check.add_argument("dirs", nargs="+", type=Path)
    audit = sub.add_parser("auditwheel", help="check an `auditwheel show` report")
    audit.add_argument("--tag", required=True, help="the wheel's manylinux platform tag")
    audit.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "auditwheel":
            reported = check_auditwheel(args.report.read_text(encoding="utf-8"), args.tag)
            print(f"release-assets: auditwheel agrees: {reported} is no newer than {args.tag}")
            return 0
        files = sorted(p for d in args.dirs for p in d.rglob("*") if p.is_file())
        matched = match_release(args.version, files)
    except (AssetError, OSError) as exc:
        print(f"release-assets: {exc}", file=sys.stderr)
        return 1
    if args.paths:
        for path in sorted(matched.values()):
            print(path)
    else:
        for pattern, path in matched.items():
            print(f"{pattern:<55} {path}")
    print(
        f"release-assets: all {len(matched)} artifacts of {args.version} present", file=sys.stderr
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
