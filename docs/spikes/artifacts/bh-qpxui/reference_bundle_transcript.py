#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-qpxui): pin semantics of `gh attestation verify --bundle`, offline.

Not product code; nothing on main imports or calls it. Runs the real verifier against a REAL
third-party attestation: the SLSA provenance that cli/cli's default-branch workflow
(`.github/workflows/deployment.yml@refs/heads/trunk`, workflow_dispatch, github-hosted,
public-good Sigstore with a Rekor entry) signed for `gh_2.107.0_linux_amd64.tar.gz`. That is the
same shape as the verdict-signing design (dispatch from the default branch,
attest-build-provenance, public repo), so it shows how each pin behaves on genuine keyless
material before any beadhive verdict is signed. It says nothing about beadhive's own workflow.

Every call runs under `unshare -rn` (no network) with a pinned trusted_root.jsonl snapshot.
Each case states the outcome it expects; the script exits 1 if any case surprises.

Usage: reference_bundle_transcript.py --gh PATH --dir DIR
  DIR holds gh_2.107.0_linux_amd64.tar.gz, ref.slsa.bundle.json, trusted_root.jsonl.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARTIFACT = "gh_2.107.0_linux_amd64.tar.gz"
REPO = "cli/cli"
WORKFLOW = ".github/workflows/deployment.yml"
REF = "refs/heads/trunk"
IDENTITY = f"https://github.com/{REPO}/{WORKFLOW}@{REF}"
ISSUER = "https://token.actions.githubusercontent.com"
# Pins read from the certificate of this one bundle: the trigger and the numeric repository id.
TRIGGER = "workflow_dispatch"
REPO_ID = "212613049"
# The bundle was signed 2026-12-10; a 30-day TTL keeps the genuine case green for a while.
TTL_HOURS = "720"


def gh_case(gh: str, d: Path, artifact: Path, bundle: Path, *flags: str) -> tuple[int, str]:
    argv = ["unshare", "-rn", gh, "attestation", "verify", str(artifact), "--bundle", str(bundle)]
    proc = subprocess.run([*argv, *flags], capture_output=True, text=True, check=False)
    text = (proc.stderr or proc.stdout).strip().splitlines()
    return proc.returncode, (text[-1] if text else "")[:160]


def verifier_case(
    gh: str,
    d: Path,
    artifact: Path,
    bundle: Path,
    ref: str = REF,
    path: str = WORKFLOW,
    trigger: str = TRIGGER,
    repo_id: str = REPO_ID,
    ttl: str = TTL_HOURS,
) -> tuple[int, str]:
    argv = [
        sys.executable,
        "-I",
        str(HERE / "verify_verdict.py"),
        "gh",
        "--gh",
        gh,
        "--verdict",
        str(artifact),
        "--bundle",
        str(bundle),
        "--trusted-root",
        str(d / "trusted_root.jsonl"),
        "--repo",
        REPO,
        "--workflow-path",
        path,
        "--ref",
        ref,
        "--trigger",
        trigger,
        "--repo-id",
        repo_id,
        "--max-age-hours",
        ttl,
        "--identity-only",
    ]
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    fails = [line.strip() for line in proc.stdout.splitlines() if line.strip().startswith("FAIL")]
    return proc.returncode, " | ".join(fails)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gh", required=True)
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args(argv[1:])
    if shutil.which("unshare") is None:
        print("unshare missing; refusing to run online")
        return 1
    d = args.dir
    work = d / "transcript-work"
    work.mkdir(exist_ok=True)
    artifact, bundle, root = d / ARTIFACT, d / "ref.slsa.bundle.json", d / "trusted_root.jsonl"

    tampered = work / ARTIFACT
    tampered.write_bytes(artifact.read_bytes() + b"\0")
    no_tlog = work / "no-tlog.bundle.json"
    data = json.loads(bundle.read_text())
    data["verificationMaterial"].pop("tlogEntries", None)
    no_tlog.write_text(json.dumps(data))

    pinned = [
        "--repo",
        REPO,
        "--cert-identity",
        IDENTITY,
        "--cert-oidc-issuer",
        ISSUER,
        "--source-ref",
        REF,
        "--deny-self-hosted-runners",
    ]
    root_flag = ["--custom-trusted-root", str(root)]
    surprises = 0

    def expect(label: str, want_ok: bool, outcome: tuple[int, str]) -> None:
        nonlocal surprises
        rc, detail = outcome
        got_ok = rc == 0
        mark = "as expected" if got_ok == want_ok else "SURPRISE"
        surprises += got_ok != want_ok
        print(f"{label}\n    -> {'PASS' if got_ok else 'FAIL'} (rc={rc}) {mark}  {detail}")

    print(f"artifact {ARTIFACT}; signer {IDENTITY}")
    expect(
        "R1 genuine artifact, verifier with exact pins",
        True,
        verifier_case(args.gh, d, artifact, bundle),
    )
    expect(
        "R2 pin a different ref (refs/heads/spike/gha-probe)",
        False,
        verifier_case(args.gh, d, artifact, bundle, ref="refs/heads/spike/gha-probe"),
    )
    expect(
        "R3 pin a different workflow path (.github/workflows/other.yml)",
        False,
        verifier_case(args.gh, d, artifact, bundle, path=".github/workflows/other.yml"),
    )
    expect(
        "R4 tampered artifact (one byte appended), exact pins",
        False,
        verifier_case(args.gh, d, tampered, bundle),
    )
    expect(
        "R5 pin trigger push (a run from another event on the same ref and path)",
        False,
        verifier_case(args.gh, d, artifact, bundle, trigger="push"),
    )
    expect(
        "R6 pin a different numeric repository id (renamed or re-registered name)",
        False,
        verifier_case(args.gh, d, artifact, bundle, repo_id="1297186619"),
    )
    expect(
        "R7 TTL of 1 h on a bundle signed days ago (stale verdict)",
        False,
        verifier_case(args.gh, d, artifact, bundle, ttl="1"),
    )
    main_ref = ["--source-ref", "refs/heads/main"]
    expect(
        "R8 raw gh: exact identity but --source-ref refs/heads/main",
        False,
        gh_case(args.gh, d, artifact, bundle, *pinned[:-3], *main_ref, *root_flag),
    )
    expect(
        "R9 raw gh: bundle with its Rekor tlog entry stripped",
        False,
        gh_case(args.gh, d, artifact, no_tlog, *pinned, *root_flag),
    )
    expect(
        "R10 raw gh: offline WITHOUT --custom-trusted-root",
        False,
        gh_case(args.gh, d, artifact, bundle, *pinned),
    )
    expect(
        "R11 raw gh: --repo beadhive/beadhive (wrong repo)",
        False,
        gh_case(args.gh, d, artifact, bundle, "--repo", "beadhive/beadhive", *root_flag),
    )
    print("-- why the verifier never uses --signer-workflow (prefix match, no ref pin):")
    rc, _ = gh_case(
        args.gh,
        d,
        artifact,
        bundle,
        "--repo",
        REPO,
        "--signer-workflow",
        f"{REPO}/{WORKFLOW}",
        *root_flag,
    )
    expect(
        "R12 raw gh: --signer-workflow cli/cli/.github/workflows/deployment.yml (no ref)",
        True,
        (rc, "passes: any ref of that path would"),
    )
    truncated = f"{REPO}/.github/workflows/deploy"
    rc, _ = gh_case(
        args.gh, d, artifact, bundle, "--repo", REPO, "--signer-workflow", truncated, *root_flag
    )
    expect(
        "R13 raw gh: --signer-workflow cli/cli/.github/workflows/deploy (truncated path)",
        True,
        (rc, "passes: prefix regex, so a sibling file deploy-x.yml would too"),
    )
    print(f"surprises: {surprises}")
    return 1 if surprises else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
