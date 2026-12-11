#!/usr/bin/env python3
"""The native-ownership switch audit log is append-only (Rust ADR Decision 9 rule 8; bh-fplzbl).

``tests/oracle/native-audit.ndjson`` records every move of an operation between Python and Rust.
``crates/beadhive/build.rs`` already refuses a table the log does not replay to (so a table
change without its entry fails the build). What a build cannot see is an OLD line being edited,
reordered or dropped while the log stays self-consistent. This script closes that gap from git:
for every commit that touched the log, the log of its first parent must be a byte prefix of the
log at that commit, and the working-tree log must extend the log at ``HEAD``. No base branch is
needed, so the check cannot pick a wrong one.

Fails closed (ADR rule 4): a missing or unreadable log, a git that cannot be run, a checkout that
is not a git repository, and a SHALLOW checkout (its truncated history could hide the edit) are
failures, not passes. ``cargo package`` tarballs carry no git history and this script is not
packaged; the build-time replay check is what protects them.

``python3 scripts/check_native_audit.py [--root DIR]`` exits 1 and names each violation.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = "tests/oracle/native-audit.ndjson"


class Undeterminable(Exception):
    """A step the check needs could not run (reported as a failure)."""


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    except OSError as exc:
        raise Undeterminable(f"cannot run git: {exc}") from exc


def _git_ok(root: Path, *args: str) -> bytes:
    done = _git(root, *args)
    if done.returncode != 0:
        detail = done.stderr.decode(errors="replace").strip()
        raise Undeterminable(f"git {' '.join(args)} failed: {detail}")
    return done.stdout


def _blob(root: Path, rev: str) -> bytes | None:
    """The log at ``rev``, or ``None`` when ``rev`` has no such file."""
    done = _git(root, "cat-file", "blob", f"{rev}:{LOG}")
    if done.returncode == 0:
        return done.stdout
    probe = _git(root, "cat-file", "-e", rev)
    if probe.returncode != 0:
        raise Undeterminable(f"cannot read commit {rev}")
    if _git(root, "ls-tree", rev, "--", LOG).stdout.strip():
        raise Undeterminable(f"cannot read {LOG} at {rev}")
    return None


def violations(root: Path) -> list[str]:
    """Every way the log at ``root`` is not an append-only extension of its own history."""
    path = root / LOG
    try:
        current = path.read_bytes()
    except OSError as exc:
        return [f"{LOG} cannot be read: {exc}"]
    try:
        if _git_ok(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
            return [
                "the checkout is shallow (or git cannot say); the log's history is incomplete, "
                "so an edited old line could go unseen. Fetch the full history"
            ]
        found: list[str] = []
        listing = _git_ok(root, "log", "--full-history", "--format=%H %P", "--", LOG)
        for row in listing.decode().splitlines():
            commit, _, parents = row.partition(" ")
            after = _blob(root, commit)
            parent = parents.split(" ")[0] if parents else ""
            before = _blob(root, parent) if parent else None
            if after is None:
                if before is not None:
                    found.append(f"{commit[:12]} deletes {LOG}")
                continue
            if before is not None and not after.startswith(before):
                found.append(
                    f"{commit[:12]} changes or removes an existing line of {LOG}; "
                    "the log is append-only"
                )
        head = _blob(root, "HEAD")
        if head is not None and not current.startswith(head):
            found.append(f"the working-tree {LOG} changes or removes a line committed at HEAD")
        return found
    except Undeterminable as exc:
        return [f"cannot determine whether {LOG} is append-only: {exc}"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args()
    problems = violations(args.root)
    for problem in problems:
        print(f"check-native-audit: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("native-audit.ndjson is append-only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
