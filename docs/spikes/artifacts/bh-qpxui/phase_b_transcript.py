#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-qpxui): verify beadhive's OWN signed verdict offline (phase B).

Not product code; nothing on main imports or calls it. Input is the `signed-verdict` artifact of
one run of the spike-branch copy of `qpxui-verdict-sign.yaml` (a push run on spike/gha-probe):
`verdict.json`, `merged-junit.xml` and `verdict.sigstore.jsonl`. Every case goes through
`verify_verdict.py gh`, which runs `gh attestation verify --bundle` under `unshare -rn` (no
network) against a pinned trusted_root.jsonl, then applies the verdict policy. Tampered copies
are written to a fresh temporary directory; the downloaded files are only read.

Each case states the outcome it expects; the script exits 1 if any case surprises.

Usage: phase_b_transcript.py --gh PATH --dir DIR --trusted-root F --git-dir D --candidate SHA
  DIR holds the downloaded signed-verdict artifact; --git-dir must contain the candidate commit
  and its parent (the expected tree is resolved from git, never read from the verdict).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = "beadhive/beadhive"
REPO_ID = "1297186619"
WORKFLOW = ".github/workflows/qpxui-verdict-sign.yaml"
SCRATCH_REF = "refs/heads/spike/gha-probe"
MAIN_REF = "refs/heads/main"
KEY = "hq-storage"
COMMAND = "just attest-hq-storage"
TTL_HOURS = "720"


def git(git_dir: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(git_dir), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def verify(args: argparse.Namespace, verdict: Path, tree: str, **pins: str) -> tuple[int, str]:
    argv = [
        sys.executable,
        "-I",
        str(HERE / "verify_verdict.py"),
        "gh",
        "--gh",
        args.gh,
        "--verdict",
        str(verdict),
        "--bundle",
        str(args.dir / "verdict.sigstore.jsonl"),
        "--trusted-root",
        str(args.trusted_root),
        "--repo",
        REPO,
        "--workflow-path",
        WORKFLOW,
        "--ref",
        pins.get("ref", SCRATCH_REF),
        "--trigger",
        pins.get("trigger", "push"),
        "--repo-id",
        REPO_ID,
        "--max-age-hours",
        TTL_HOURS,
        "--expect-tree",
        tree,
        "--expect-key",
        KEY,
        "--expect-cmd-hash",
        hashlib.sha256(COMMAND.encode()).hexdigest()[:16],
        "--expect-junit",
        str(args.dir / "merged-junit.xml"),
        "--git-dir",
        str(args.git_dir),
    ]
    if "blob" in pins:
        argv += ["--workflow-blob", pins["blob"]]
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    failed = [line.strip() for line in proc.stdout.splitlines() if line.lstrip().startswith("FAIL")]
    return proc.returncode, "; ".join(failed)[:220] or proc.stdout.strip().splitlines()[-1]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gh", required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--trusted-root", type=Path, required=True)
    parser.add_argument("--git-dir", type=Path, required=True)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args(argv[1:])

    tree = git(args.git_dir, "rev-parse", f"{args.candidate}^{{tree}}")
    parent_tree = git(args.git_dir, "rev-parse", f"{args.candidate}^^{{tree}}")
    blob = git(args.git_dir, "rev-parse", f"{args.candidate}:{WORKFLOW}")
    genuine = args.dir / "verdict.json"
    print(f"candidate {args.candidate} tree {tree}; workflow blob {blob}")
    for name in ("verdict.json", "merged-junit.xml", "verdict.sigstore.jsonl"):
        print(f"  sha256 {hashlib.sha256((args.dir / name).read_bytes()).hexdigest()}  {name}")

    with tempfile.TemporaryDirectory() as tmp:
        tampered = Path(tmp) / "verdict.json"
        data = json.loads(genuine.read_text())
        data["candidate"]["tree"] = parent_tree
        tampered.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        cases = [
            ("B1 genuine, pinned to the scratch ref, trigger push", "PASS", genuine, tree, {}),
            (
                "B2 genuine + workflow-blob allow-list (blob at buildSignerDigest)",
                "PASS",
                genuine,
                tree,
                {"blob": blob},
            ),
            (
                "B3 production pins: @refs/heads/main, trigger workflow_dispatch",
                "FAIL",
                genuine,
                tree,
                {"ref": MAIN_REF, "trigger": "workflow_dispatch"},
            ),
            (
                "B4 production ref only (@refs/heads/main), trigger push",
                "FAIL",
                genuine,
                tree,
                {"ref": MAIN_REF},
            ),
            (
                "B5 scratch ref, trigger workflow_dispatch",
                "FAIL",
                genuine,
                tree,
                {"trigger": "workflow_dispatch"},
            ),
            (
                "B6 tampered verdict: tree rewritten to the parent's tree",
                "FAIL",
                tampered,
                parent_tree,
                {},
            ),
            (
                "B7 genuine verdict, checked against another tree (parent's)",
                "FAIL",
                genuine,
                parent_tree,
                {},
            ),
            (
                "B8 workflow-blob allow-list holds another blob",
                "FAIL",
                genuine,
                tree,
                {"blob": "0" * 40},
            ),
        ]
        surprises = 0
        for label, want, verdict, expect_tree, pins in cases:
            rc, detail = verify(args, verdict, expect_tree, **pins)
            got = "PASS" if rc == 0 else "FAIL"
            surprises += got != want
            mark = "ok  " if got == want else "SURPRISE"
            print(f"{mark} {label}: expected {want}, got {got} (rc={rc}) {detail}")
    print(f"surprises: {surprises}")
    return 1 if surprises else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
