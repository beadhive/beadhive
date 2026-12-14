#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-qpxui): fold shard outputs into one verdict JSON for signing.

Not product code; nothing on main imports or calls it. It runs in the workflow's AGGREGATE job,
which never checks out or executes the candidate: it reads the shard artifacts as untrusted
data, derives the tree from git objects itself, merges the JUnit, and writes `verdict.json`,
the file the next step signs (attest-build-provenance with this file as the subject, or a
runner-held cosign key on a backend with no OIDC issuer).

What the aggregate job knows first-hand, and what it only relays:

- first-hand: the candidate commit and tree (`git rev-parse`, never a shard's word for it), the
  command and its hash, this run's workflow identity and runner facts (`GITHUB_*`, `ImageOS`,
  `ImageVersion`, `RUNNER_*`), and the digest of the merged JUnit it wrote itself;
- relayed: each shard's rc, fence state and JUnit. Shards ran candidate code, so these are the
  candidate's own claims about itself, exactly as a local run's exit code is. A shard can lie
  about ITS tree's result; it cannot change which tree the verdict names.

Usage:
  write_verdict.py --shards DIR --candidate SHA --key KEY --command CMD --backend NAME
                   --out-dir DIR [--git-dir DIR]

Each shard directory under --shards holds `shard.json` ({"rc", "fence_state",
"fence_mechanism", "image_os", "image_version"}) and `reports/*.xml`. A missing or unreadable
shard makes the verdict `fail` with a reason; it never makes it `pass`.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SCHEMA = "beadhive.spike.validation-verdict/v0"
SHA40 = re.compile(r"^[0-9a-f]{40}$")
# A shard file is data from a job that ran candidate code. Refuse DTDs outright rather than
# trusting the parser's entity limits.
FORBIDDEN_XML = (b"<!DOCTYPE", b"<!ENTITY")
MAX_REPORT_BYTES = 64 * 1024 * 1024


def cmd_hash(command: str) -> str:
    """Same derivation as beadhive.validation_ledger.cmd_hash (sha256, first 16 hex)."""
    return hashlib.sha256(command.encode()).hexdigest()[:16]


def git(git_dir: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(git_dir), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def resolve_tree(git_dir: Path, candidate: str) -> str:
    if not SHA40.match(candidate):
        raise SystemExit(f"candidate must be a 40-hex commit sha, got {candidate!r}")
    if git(git_dir, "cat-file", "-t", candidate) != "commit":
        raise SystemExit(f"{candidate} is not a commit object")
    return git(git_dir, "rev-parse", f"{candidate}^{{tree}}")


def read_shard(shard: Path) -> tuple[dict, list[ET.Element], list[str]]:
    """Return (claims, testsuite elements, problems) for one shard directory."""
    problems: list[str] = []
    try:
        claims = json.loads((shard / "shard.json").read_text())
        if not isinstance(claims, dict) or type(claims.get("rc")) is not int:
            raise ValueError("shard.json lacks an integer rc")
    except (OSError, ValueError) as exc:
        return {"rc": None}, [], [f"{shard.name}: unreadable shard.json ({exc})"]
    suites: list[ET.Element] = []
    for path in sorted((shard / "reports").glob("*.xml")):
        data = path.read_bytes()
        if len(data) > MAX_REPORT_BYTES or any(token in data for token in FORBIDDEN_XML):
            problems.append(f"{shard.name}/{path.name}: refused (size or DTD)")
            continue
        try:
            root = ET.fromstring(data)
        except ET.ParseError as exc:
            problems.append(f"{shard.name}/{path.name}: unparseable ({exc})")
            continue
        found = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
        for suite in found:
            suite.set("shard", shard.name)
        suites.extend(found)
    return claims, suites, problems


def tally(suites: list[ET.Element]) -> dict[str, int]:
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        for case in suite.iter("testcase"):
            counts["tests"] += 1
            tags = {child.tag for child in case}
            if "failure" in tags:
                counts["failures"] += 1
            elif "error" in tags:
                counts["errors"] += 1
            elif "skipped" in tags:
                counts["skipped"] += 1
    return counts


def env(name: str) -> str | None:
    value = os.environ.get(name)
    return value if value else None


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shards", type=Path, required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--command", required=True)
    parser.add_argument("--backend", required=True, choices=["gh-actions", "gitea-act", "local"])
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--git-dir", type=Path, default=Path.cwd())
    parser.add_argument("--expect-shards", type=int, default=1)
    args = parser.parse_args(argv[1:])

    tree = resolve_tree(args.git_dir, args.candidate)
    shard_dirs = (
        sorted(p for p in args.shards.iterdir() if p.is_dir()) if args.shards.is_dir() else []
    )
    problems: list[str] = []
    if len(shard_dirs) != args.expect_shards:
        problems.append(f"expected {args.expect_shards} shard(s), found {len(shard_dirs)}")

    shards: list[dict] = []
    suites: list[ET.Element] = []
    for shard in shard_dirs:
        claims, found, issues = read_shard(shard)
        problems.extend(issues)
        suites.extend(found)
        shards.append(
            {
                "name": shard.name,
                "rc": claims.get("rc"),
                "fence_state": claims.get("fence_state", "unknown"),
                "fence_mechanism": claims.get("fence_mechanism", "unknown"),
                "image_os": claims.get("image_os"),
                "image_version": claims.get("image_version"),
                "testsuites": len(found),
            }
        )

    merged = ET.Element("testsuites")
    for suite in suites:
        merged.append(suite)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    junit_path = args.out_dir / "merged-junit.xml"
    junit_bytes = ET.tostring(merged, encoding="utf-8", xml_declaration=True)
    junit_path.write_bytes(junit_bytes)
    counts = tally(suites)

    rcs = [s["rc"] for s in shards]
    rc = 0 if rcs and all(r == 0 for r in rcs) else 1
    fences = {s["fence_state"] for s in shards}
    fence_state = fences.pop() if len(fences) == 1 else "mixed"
    if problems or rc != 0 or counts["failures"] or counts["errors"]:
        result = "fail"
    elif counts["tests"] == 0 or counts["skipped"] == counts["tests"]:
        result = "vacuous"
    else:
        result = "pass"

    verdict = {
        "schema": SCHEMA,
        "backend": args.backend,
        "repo": env("GITHUB_REPOSITORY"),
        "candidate": {"commit": args.candidate, "tree": tree},
        "key": args.key,
        "command": args.command,
        "cmd_hash": cmd_hash(args.command),
        "rc": rc,
        "result": result,
        "problems": problems,
        "junit": {"sha256": hashlib.sha256(junit_bytes).hexdigest(), **counts},
        "fence": {"state": fence_state},
        "shards": shards,
        "runner": {
            "environment": env("RUNNER_ENVIRONMENT"),
            "os": env("RUNNER_OS"),
            "arch": env("RUNNER_ARCH"),
            "image_os": env("ImageOS"),
            "image_version": env("ImageVersion"),
        },
        "workflow": {
            "ref": env("GITHUB_WORKFLOW_REF"),
            "sha": env("GITHUB_WORKFLOW_SHA"),
            "event": env("GITHUB_EVENT_NAME"),
            "source_ref": env("GITHUB_REF"),
            "run_id": env("GITHUB_RUN_ID"),
            "run_attempt": env("GITHUB_RUN_ATTEMPT"),
        },
        "created_at": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    out = args.out_dir / "verdict.json"
    out.write_text(json.dumps(verdict, indent=2, sort_keys=True) + "\n")
    print(f"verdict {result} rc={rc} tree={tree} junit_sha256={verdict['junit']['sha256']}")
    print(f"wrote {out} and {junit_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
