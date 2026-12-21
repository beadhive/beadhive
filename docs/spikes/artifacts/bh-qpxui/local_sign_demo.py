#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-qpxui): local sign-then-verify of a verdict with a throwaway key.

Not product code; nothing on main imports or calls it. Phase A of the spike: no GitHub run, no
OIDC, nothing uploaded anywhere. It plays the key-based trust root (a runner-held or
operator-held cosign key, the shape a gitea-act backend would need because Gitea has no OIDC
issuer for Sigstore keyless signing):

1. builds two simulated shard outputs (JUnit + shard.json) and runs write_verdict.py on them
   against a REAL tree of the given git repo;
2. generates a throwaway cosign key pair (dummy password, private keys deleted at the end),
   writes an empty signing config, and signs the verdict bytes with `cosign sign-blob`;
3. verifies with verify_verdict.py cosign-key, on the genuine verdict and on a set of
   tampered, forged and policy-violating variants, each with the outcome it expects.

Every cosign call runs under `unshare -rn`: with no network a misconfigured signing config can
only fail, never upload to a public transparency log. The script refuses to run without it.

Usage: local_sign_demo.py --cosign PATH --work NEW_EMPTY_DIR --git-dir REPO [--candidate SHA]
Exit 0 when every case matched its expectation; 1 otherwise.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEY = "hq-storage"
COMMAND = "just attest-hq-storage"
GITEA_WORKFLOW = ".gitea/workflows/verdict.yaml"
# A planted dummy, not a secret: it only wraps throwaway keys that are deleted at the end.
DUMMY_PASSWORD = "planted-dummy-not-a-secret"

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="3" failures="{f}" errors="0" skipped="0">
<testcase classname="tests.hq_storage.test_a" name="test_one" time="0.01"/>
<testcase classname="tests.hq_storage.test_a" name="test_two" time="0.01"/>
<testcase classname="tests.hq_storage.test_b" name="test_shard_{n}" time="0.02">{body}</testcase>
</testsuite></testsuites>
"""


def git(git_dir: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(git_dir), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def cosign(binary: str, cwd: Path, *args: str) -> None:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(cwd), "COSIGN_PASSWORD": DUMMY_PASSWORD}
    subprocess.run(
        ["unshare", "-rn", binary, *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def make_shards(root: Path, rc: int, fence: str) -> None:
    for n in (1, 2):
        shard = root / f"shard-{KEY}-{n}"
        (shard / "reports").mkdir(parents=True)
        failing = rc != 0 and n == 2
        body = '<failure message="simulated"/>' if failing else ""
        (shard / "reports" / "junit.xml").write_text(JUNIT.format(f=int(failing), n=n, body=body))
        claims = {
            "rc": rc if n == 2 else 0,
            "fence_state": fence,
            "fence_mechanism": "sysctl",
            "image_os": "simulated",
            "image_version": "simulated",
        }
        (shard / "shard.json").write_text(json.dumps(claims))


def build_verdict(
    work: Path, name: str, candidate: str, git_dir: Path, rc: int, fence: str
) -> Path:
    shards, out = work / f"{name}-shards", work / name
    make_shards(shards, rc, fence)
    env = dict(os.environ)
    env.update(
        {
            "GITHUB_REPOSITORY": "beadhive/beadhive",
            "GITHUB_WORKFLOW_REF": f"beadhive/beadhive/{GITEA_WORKFLOW}@refs/heads/main",
            "GITHUB_WORKFLOW_SHA": candidate,
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_RUN_ID": "simulated",
            "GITHUB_RUN_ATTEMPT": "1",
            "RUNNER_ENVIRONMENT": "self-hosted",
            "RUNNER_OS": "Linux",
            "RUNNER_ARCH": "X64",
        }
    )
    argv = [
        sys.executable,
        "-I",
        str(HERE / "write_verdict.py"),
        "--shards",
        str(shards),
        "--candidate",
        candidate,
        "--key",
        KEY,
        "--command",
        COMMAND,
        "--backend",
        "gitea-act",
        "--out-dir",
        str(out),
        "--git-dir",
        str(git_dir),
        "--expect-shards",
        "2",
    ]
    subprocess.run(argv, check=True, env=env, capture_output=True, text=True)
    return out / "verdict.json"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cosign", required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--git-dir", type=Path, required=True)
    parser.add_argument("--candidate")
    args = parser.parse_args(argv[1:])
    if shutil.which("unshare") is None:
        print("unshare missing; refusing to sign with network access")
        return 1
    work = args.work
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        print(f"{work} is not empty; refusing")
        return 1
    candidate = args.candidate or git(args.git_dir, "rev-parse", "HEAD")
    tree = git(args.git_dir, "rev-parse", f"{candidate}^{{tree}}")
    parent_tree = git(args.git_dir, "rev-parse", f"{candidate}~1^{{tree}}")
    expect_hash = hashlib.sha256(COMMAND.encode()).hexdigest()[:16]
    print(f"candidate {candidate}\ntree      {tree}\nkey {KEY}  cmd_hash {expect_hash}")

    keys = work / "keys"
    keys.mkdir()
    cosign(args.cosign, keys, "generate-key-pair", "--output-key-prefix", "signer")
    cosign(args.cosign, keys, "generate-key-pair", "--output-key-prefix", "attacker")
    cosign(args.cosign, keys, "signing-config", "create", "--out", "no-services.json")
    services = json.loads((keys / "no-services.json").read_text())
    print(f"signing config (no Fulcio, no Rekor, no TSA): {json.dumps(services)}")

    def sign(verdict: Path, who: str = "signer") -> Path:
        bundle = verdict.with_suffix(f".{who}.bundle.json")
        cosign(
            args.cosign,
            keys,
            "sign-blob",
            str(verdict),
            "--key",
            f"{who}.key",
            "--signing-config",
            "no-services.json",
            "--bundle",
            str(bundle),
            "--yes",
        )
        return bundle

    genuine = build_verdict(work, "genuine", candidate, args.git_dir, 0, "fenced")
    bundle = sign(genuine)
    junit = genuine.parent / "merged-junit.xml"
    print(f"verdict sha256 {hashlib.sha256(genuine.read_bytes()).hexdigest()}")
    print(f"bundle keys {sorted(json.loads(bundle.read_text())['verificationMaterial'])}")

    tampered = work / "tampered" / "verdict.json"
    tampered.parent.mkdir()
    tampered.write_text(genuine.read_text().replace(tree, parent_tree))
    forged = work / "forged" / "verdict.json"
    forged.parent.mkdir()
    forged.write_text(genuine.read_text())
    forged_bundle = sign(forged, "attacker")
    missing = work / "missing-fence" / "verdict.json"
    missing.parent.mkdir()
    data = json.loads(genuine.read_text())
    del data["fence"]
    missing.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    missing_bundle = sign(missing)
    red = build_verdict(work, "red", candidate, args.git_dir, 1, "fenced")
    red_bundle = sign(red)
    unfenced = build_verdict(work, "unfenced", candidate, args.git_dir, 0, "unfenced")
    unfenced_bundle = sign(unfenced)
    broken = work / "broken-sig.bundle.json"
    data = json.loads(bundle.read_text())
    sig = data["messageSignature"]["signature"]
    data["messageSignature"]["signature"] = sig[:-8] + ("A" if sig[-8] != "A" else "B") + sig[-7:]
    broken.write_text(json.dumps(data))
    bad_junit = work / "tampered-junit.xml"
    bad_junit.write_bytes(junit.read_bytes().replace(b"test_one", b"test_0ne"))

    surprises = 0

    def case(
        label: str,
        want_ok: bool,
        verdict: Path,
        bundle_path: Path,
        pubkey: str = "signer",
        tree_: str = tree,
        chash: str = expect_hash,
        junit_: Path = junit,
    ) -> None:
        nonlocal surprises
        argv = [
            sys.executable,
            "-I",
            str(HERE / "verify_verdict.py"),
            "cosign-key",
            "--cosign",
            args.cosign,
            "--pubkey",
            str(keys / f"{pubkey}.pub"),
            "--verdict",
            str(verdict),
            "--bundle",
            str(bundle_path),
            "--expect-tree",
            tree_,
            "--expect-key",
            KEY,
            "--expect-cmd-hash",
            chash,
            "--expect-junit",
            str(junit_),
        ]
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
        got_ok = proc.returncode == 0
        surprises += got_ok != want_ok
        mark = "as expected" if got_ok == want_ok else "SURPRISE"
        print(f"{label}\n    -> {'PASS' if got_ok else 'FAIL'} (rc={proc.returncode}) {mark}")
        for line in proc.stdout.splitlines():
            if "FAIL" in line:
                print(f"      | {line.strip()}")

    print("-- sign-then-verify transcript (trust root: pinned throwaway cosign key, no tlog)")
    case("L1 genuine verdict, pinned key, expected tree/key/cmd_hash/junit", True, genuine, bundle)
    case(
        "L2 tampered verdict (tree rewritten to the parent commit's tree)", False, tampered, bundle
    )
    case(
        "L3 genuine verdict checked against a different local tree",
        False,
        genuine,
        bundle,
        tree_=parent_tree,
    )
    case(
        "L4 genuine verdict, local command drifted (cmd_hash differs)",
        False,
        genuine,
        bundle,
        chash=hashlib.sha256(b"just attest-hq-storage --x").hexdigest()[:16],
    )
    case(
        "L5 genuine verdict verified with the attacker's public key",
        False,
        genuine,
        bundle,
        pubkey="attacker",
    )
    case("L6 forged verdict signed by the attacker's key", False, forged, forged_bundle)
    case("L7 bundle signature bytes altered", False, genuine, broken)
    case("L8 merged JUnit altered after signing", False, genuine, bundle, junit_=bad_junit)
    case("L9 validly signed verdict with the fence field removed", False, missing, missing_bundle)
    case(
        "L10 validly signed RED verdict (shard rc 1, one failure)",
        False,
        red,
        red_bundle,
        junit_=red.parent / "merged-junit.xml",
    )
    case(
        "L11 validly signed verdict from an UNFENCED run",
        False,
        unfenced,
        unfenced_bundle,
        junit_=unfenced.parent / "merged-junit.xml",
    )
    for private in keys.glob("*.key"):
        private.unlink()
    print(f"private keys deleted; surprises: {surprises}")
    return 1 if surprises else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
