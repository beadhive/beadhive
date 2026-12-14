#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-qpxui): verify a signed remote verdict offline, fail closed.

Not product code; nothing on main imports or calls it. Two layers, and BOTH must pass:

1. Signature and signer identity, by trust root:
   - `gh`: Sigstore keyless (GitHub Actions OIDC -> Fulcio cert, Rekor entry). Runs
     `gh attestation verify --bundle` with every identity pin EXACT (never `--signer-workflow`,
     which gh turns into a prefix regex that accepts any ref and any path extension), then
     re-checks the parsed certificate itself, and requires a transparency-log timestamp.
   - `cosign-key`: a pinned public key (a runner-held or operator-held key; no OIDC issuer, no
     transparency log). Runs `cosign verify-blob --key`; the key is the whole identity.
2. Verdict policy: the signed file must name the tree, key and command hash the caller expects,
   be green, be fenced, and (gh only) agree with the certificate about the workflow commit, ref,
   run, trigger and runner. Any missing or mistyped field FAILS; nothing defaults to a pass.

Both verifiers run inside `unshare -rn` (no network) unless --allow-network is given, so the
check is offline by construction: gh reads a pinned trusted_root.jsonl snapshot, cosign needs
none. If `unshare` is unavailable the run FAILS rather than silently going online.

Exit 0 only when every check passed; 1 on any failed check; 2 on usage errors.

Usage:
  verify_verdict.py gh --gh PATH --verdict F --bundle F --trusted-root F --repo OWNER/NAME
      --workflow-path .github/workflows/X.yaml --ref refs/heads/main
      --trigger workflow_dispatch --repo-id N --max-age-hours H
      (--identity-only | --expect-tree T --expect-key K --expect-cmd-hash H)
      [--expect-junit F] [--git-dir D --workflow-blob SHA1]
  verify_verdict.py cosign-key --cosign PATH --pubkey F --verdict F --bundle F
      --expect-tree T --expect-key K --expect-cmd-hash H [--expect-junit F]
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

OIDC_ISSUER = "https://token.actions.githubusercontent.com"
SLSA_V1 = "https://slsa.dev/provenance/v1"
SCHEMA = "beadhive.spike.validation-verdict/v0"
ACCEPTED_FENCE = {"fenced", "n/a(no-hermetic-leg)"}


class Report:
    def __init__(self) -> None:
        self.failed = 0
        self.passed = 0

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        print(f"  {'ok  ' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}")
        if ok:
            self.passed += 1
        else:
            self.failed += 1
        return ok


def offline(argv: list[str], allow_network: bool) -> list[str]:
    if allow_network:
        return argv
    unshare = shutil.which("unshare")
    if unshare is None:
        raise RuntimeError("unshare not found; refusing to verify with network access")
    return [unshare, "-rn", *argv]


def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def first_line(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return lines[-1][:200] if lines else ""


def get(obj: object, *path: str) -> object:
    for part in path:
        if not isinstance(obj, dict) or part not in obj:
            return None
        obj = obj[part]
    return obj


def age_hours(stamp: object) -> float | None:
    if not isinstance(stamp, str):
        return None
    try:
        when = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
    except ValueError:
        return None
    return (datetime.datetime.now(datetime.UTC) - when).total_seconds() / 3600


def verify_gh(args: argparse.Namespace, report: Report) -> dict | None:
    """Layer 1 for the GitHub trust root. Returns the parsed certificate, or None."""
    identity = f"https://github.com/{args.repo}/{args.workflow_path}@{args.ref}"
    argv = [
        args.gh,
        "attestation",
        "verify",
        str(args.verdict),
        "--bundle",
        str(args.bundle),
        "--custom-trusted-root",
        str(args.trusted_root),
        "--repo",
        args.repo,
        "--cert-identity",
        identity,
        "--cert-oidc-issuer",
        OIDC_ISSUER,
        "--source-ref",
        args.ref,
        "--predicate-type",
        args.predicate_type,
        "--deny-self-hosted-runners",
        "--format",
        "json",
    ]
    proc = run(offline(argv, args.allow_network))
    if not report.check(
        "gh attestation verify (pinned)",
        proc.returncode == 0,
        f"rc={proc.returncode} {first_line(proc.stderr)}",
    ):
        return None
    try:
        results = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        report.check("gh json output", False, str(exc))
        return None
    if not report.check("exactly one verified attestation", len(results) == 1, str(len(results))):
        return None
    result = results[0].get("verificationResult", {})
    cert = get(result, "signature", "certificate") or {}
    report.check(
        "cert SAN == pinned identity",
        cert.get("subjectAlternativeName") == identity,
        str(cert.get("subjectAlternativeName")),
    )
    report.check("cert buildSignerURI == pinned identity", cert.get("buildSignerURI") == identity)
    report.check("cert OIDC issuer", cert.get("issuer") == OIDC_ISSUER, str(cert.get("issuer")))
    report.check(
        "cert source ref == pinned ref",
        cert.get("sourceRepositoryRef") == args.ref,
        str(cert.get("sourceRepositoryRef")),
    )
    report.check(
        "cert runner is github-hosted",
        cert.get("runnerEnvironment") == "github-hosted",
        str(cert.get("runnerEnvironment")),
    )
    report.check(
        "cert trigger == pinned trigger",
        cert.get("buildTrigger") == args.trigger,
        str(cert.get("buildTrigger")),
    )
    # Names can be renamed or re-registered; the numeric id cannot (GitHub offline-verify docs).
    report.check(
        "cert repository id == pinned id",
        cert.get("sourceRepositoryIdentifier") == args.repo_id,
        str(cert.get("sourceRepositoryIdentifier")),
    )
    stamps = result.get("verifiedTimestamps") or []
    tlog = [s for s in stamps if s.get("type") == "Tlog"]
    report.check(
        "transparency-log timestamp present",
        bool(tlog),
        json.dumps([s.get("type") for s in stamps]),
    )
    ages = [age_hours(s.get("timestamp")) for s in tlog]
    report.check(
        f"signed within the TTL ({args.max_age_hours} h)",
        bool(ages) and all(a is not None and 0 <= a <= args.max_age_hours for a in ages),
        ", ".join("?" if a is None else f"{a:.1f} h ago" for a in ages),
    )
    digest = hashlib.sha256(args.verdict.read_bytes()).hexdigest()
    subjects = get(result, "statement", "subject") or []
    report.check(
        "statement subject digest == sha256(verdict file)",
        any(get(s, "digest", "sha256") == digest for s in subjects),
        digest[:16],
    )
    if args.workflow_blob:
        signer = str(cert.get("buildSignerDigest"))
        blob = run(["git", "-C", str(args.git_dir), "rev-parse", f"{signer}:{args.workflow_path}"])
        report.check(
            "signer workflow blob == pinned blob",
            blob.returncode == 0 and blob.stdout.strip() == args.workflow_blob,
            blob.stdout.strip() or first_line(blob.stderr),
        )
    return cert


def verify_cosign(args: argparse.Namespace, report: Report) -> bool:
    """Layer 1 for a key trust root: signature over the verdict bytes, by the pinned key."""
    argv = [
        args.cosign,
        "verify-blob",
        str(args.verdict),
        "--key",
        str(args.pubkey),
        "--bundle",
        str(args.bundle),
        # This trust root has no transparency log; the pinned key is the whole identity.
        "--insecure-ignore-tlog",
    ]
    proc = run(offline(argv, args.allow_network))
    return report.check(
        "cosign verify-blob (pinned key)",
        proc.returncode == 0,
        f"rc={proc.returncode} {first_line(proc.stderr)}",
    )


def same(a: object, b: object) -> bool:
    """Equal AND present: two missing fields must never agree into a pass."""
    return a is not None and a == b


def typed(verdict: dict, path: tuple[str, ...], kind: type) -> object:
    value = get(verdict, *path)
    return value if type(value) is kind else None


def verify_policy(args: argparse.Namespace, cert: dict | None, report: Report) -> None:
    """Layer 2: what the signed verdict says, against what the caller expects."""
    try:
        verdict = json.loads(args.verdict.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        report.check("verdict parses", False, str(exc))
        return
    if not report.check("verdict is an object", isinstance(verdict, dict)):
        return
    report.check("schema", verdict.get("schema") == SCHEMA, str(verdict.get("schema")))
    tree = typed(verdict, ("candidate", "tree"), str)
    report.check("tree == expected", tree is not None and tree == args.expect_tree, str(tree))
    key = typed(verdict, ("key",), str)
    report.check("key == expected", key is not None and key == args.expect_key, str(key))
    chash = typed(verdict, ("cmd_hash",), str)
    report.check(
        "cmd_hash == expected", chash is not None and chash == args.expect_cmd_hash, str(chash)
    )
    rc = typed(verdict, ("rc",), int)
    report.check("rc == 0", rc == 0, str(rc))
    report.check("result == pass", same(verdict.get("result"), "pass"), str(verdict.get("result")))
    report.check(
        "no aggregation problems",
        verdict.get("problems") == [],
        json.dumps(verdict.get("problems")),
    )
    fence = typed(verdict, ("fence", "state"), str)
    report.check("fence state accepted", fence in ACCEPTED_FENCE, str(fence))
    if args.expect_junit:
        want = hashlib.sha256(args.expect_junit.read_bytes()).hexdigest()
        got = typed(verdict, ("junit", "sha256"), str)
        report.check("junit sha256 == merged junit file", got == want, str(got)[:16])
    if cert is None:
        return
    # gh only: the verdict's self-description must agree with the unforgeable certificate.
    report.check("verdict repo == pinned repo", same(verdict.get("repo"), args.repo))
    want_ref = f"{args.repo}/{args.workflow_path}@{args.ref}"
    report.check(
        "verdict workflow.ref == cert",
        same(get(verdict, "workflow", "ref"), want_ref),
        str(get(verdict, "workflow", "ref")),
    )
    report.check(
        "verdict workflow.sha == cert buildSignerDigest",
        same(get(verdict, "workflow", "sha"), cert.get("buildSignerDigest")),
    )
    report.check(
        "verdict source_ref == cert sourceRepositoryRef",
        same(get(verdict, "workflow", "source_ref"), cert.get("sourceRepositoryRef")),
    )
    run_uri = (
        f"https://github.com/{args.repo}/actions/runs/"
        f"{get(verdict, 'workflow', 'run_id')}/attempts/{get(verdict, 'workflow', 'run_attempt')}"
    )
    report.check(
        "verdict run == cert runInvocationURI",
        same(cert.get("runInvocationURI"), run_uri),
        str(cert.get("runInvocationURI")),
    )
    report.check(
        "verdict workflow.event == cert trigger",
        same(get(verdict, "workflow", "event"), cert.get("buildTrigger")),
    )
    report.check(
        "verdict runner env == cert",
        same(get(verdict, "runner", "environment"), cert.get("runnerEnvironment")),
    )


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    for name in ("gh", "cosign-key"):
        p = sub.add_parser(name)
        p.add_argument("--verdict", type=Path, required=True)
        p.add_argument("--bundle", type=Path, required=True)
        p.add_argument("--expect-tree")
        p.add_argument("--expect-key")
        p.add_argument("--expect-cmd-hash")
        p.add_argument("--expect-junit", type=Path)
        p.add_argument("--allow-network", action="store_true")
    gh = sub.choices["gh"]
    gh.add_argument("--gh", required=True)
    gh.add_argument("--trusted-root", type=Path, required=True)
    gh.add_argument("--repo", required=True)
    gh.add_argument("--workflow-path", required=True)
    gh.add_argument("--ref", required=True)
    gh.add_argument("--trigger", required=True, help="e.g. workflow_dispatch")
    gh.add_argument("--repo-id", required=True, help="numeric repository id")
    gh.add_argument("--max-age-hours", type=float, required=True, help="verdict TTL")
    gh.add_argument("--predicate-type", default=SLSA_V1)
    gh.add_argument("--identity-only", action="store_true")
    gh.add_argument("--git-dir", type=Path, default=Path.cwd())
    gh.add_argument("--workflow-blob")
    ck = sub.choices["cosign-key"]
    ck.add_argument("--cosign", required=True)
    ck.add_argument("--pubkey", type=Path, required=True)
    args = parser.parse_args(argv[1:])
    if args.mode == "gh" and not args.ref.startswith("refs/"):
        parser.error("--ref must be a full ref such as refs/heads/main")
    if not getattr(args, "identity_only", False):
        missing = [
            f for f in ("expect_tree", "expect_key", "expect_cmd_hash") if not getattr(args, f)
        ]
        if missing:
            parser.error(f"missing {', '.join('--' + m.replace('_', '-') for m in missing)}")
    return args


def main(argv: list[str]) -> int:
    args = parse(argv)
    report = Report()
    print(f"verify {args.mode}: {args.verdict.name}")
    try:
        if args.mode == "gh":
            cert = verify_gh(args, report)
            if not args.identity_only:
                verify_policy(args, cert, report)
        else:
            if verify_cosign(args, report):
                verify_policy(args, None, report)
    except Exception as exc:  # fail closed on anything unexpected
        report.check("verifier ran to completion", False, f"{type(exc).__name__}: {exc}")
    if report.failed == 0 and report.passed > 0:
        print("RESULT: VERIFIED")
        return 0
    print(f"RESULT: VERIFY FAILED ({report.failed} check(s))")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
