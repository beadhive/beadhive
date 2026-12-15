#!/usr/bin/env python3
"""Verify one signed key attestation offline, with the production pins (GH1 runbook step 5, 7).

The same verifier the trust seam runs (``KeylessVerifier``), built from the GLOBAL
``work.validation_trust.<entry>`` of this host's loaded config: its pins and its
``validator_digests``, plus the trusted root installed at
``<bh home>/validation/trusted-roots/<sha256>.jsonl``.  Offline: it opens no network connection
and reads no credential.

    uv run python scripts/gh1_verify.py --entry gh-actions \\
        --attestation gh1/attestation-docs.json --bundle gh1/attestation.sigstore.jsonl \\
        --tree <tree> --key docs --cmd-hash <16 hex> --repo . --integration-branch main

Exit 0: verified (prints the signed time and the validator digest).  Exit 1: refused (prints the
refusal code and detail).  Exit 2: this tool could not run (no such entry, unreadable input).
The GH1 negative is the same command with ``--tree`` set to another tree: it must exit 1 with
the ``tree`` refusal.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

from beadhive import config
from beadhive.bootstrap.attested_validation import trusted_root_path
from beadhive.modules.config.application import validation_routing as routing_config
from beadhive.modules.work.application.keyless_verifier import KeylessVerifier
from beadhive.modules.work.contracts.attestation_verifier import VerificationRequest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--entry", required=True, help="the trust (and routing) entry name")
    parser.add_argument("--attestation", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--cmd-hash", required=True)
    parser.add_argument("--repo", required=True, type=Path, help="local clone with the validator")
    parser.add_argument("--integration-branch", default="main")
    parser.add_argument("--max-age-hours", type=float, default=24.0)
    args = parser.parse_args(argv)
    try:
        work = (config.load() or {}).get("work") or {}
        rule = routing_config.global_trust(work).get(args.entry)
        if rule is None:
            print(f"no work.validation_trust.{args.entry} in the global config", file=sys.stderr)
            return 2
        root = trusted_root_path(rule.pins.trusted_root_sha256, home=config.home())
        request = VerificationRequest(
            attestation=args.attestation.read_bytes(),
            bundle=args.bundle.read_bytes(),
            tree=args.tree,
            key=args.key,
            cmd_hash=args.cmd_hash,
            now=dt.datetime.now(dt.UTC),
            max_age=dt.timedelta(hours=args.max_age_hours),
        )
        trusted_root = root.read_bytes() if root is not None else b""
    except (OSError, ValueError) as exc:
        print(f"cannot run: {type(exc).__name__}: {exc}"[:300], file=sys.stderr)
        return 2
    verifier = KeylessVerifier.from_trust_config(
        args.entry,
        rule,
        trusted_root=trusted_root,
        repo=args.repo,
        integration_branch=args.integration_branch,
    )
    result = verifier.verify(request)
    if getattr(result, "verified", False):
        print(f"verified: signed at {result.signed_at.isoformat()}")  # type: ignore[union-attr]
        print(f"validator digest: {result.validator.digest}")  # type: ignore[union-attr]
        return 0
    print(f"refused: {result.reason}: {result.detail}")  # type: ignore[union-attr]
    return 1


if __name__ == "__main__":
    sys.exit(main())
