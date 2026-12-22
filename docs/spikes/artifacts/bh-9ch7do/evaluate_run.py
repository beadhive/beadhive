#!/usr/bin/env python3
"""Spike bh-9ch7do: would the factory's trust seam accept a finished phase-2 run's keys?

    uv run --frozen python docs/spikes/artifacts/bh-9ch7do/evaluate_run.py \\
        --run-id <id> --corr <uuid> --ref refs/heads/bh/validate/<bead>-<12 hex> \\
        --wrapper <W> --commit <C> --bead <bead> --workdir <disk scratch> \\
        [--draft draft-routing.json] [--key docs ...] [--column submit --column merge] \\
        [--json out.json]

The same code the router runs when a remote gate run completes (``ValidationRouter._completed``
and ``bootstrap.validation_routing._shadow_reports``): the production backend for the hive's
``gh-actions`` entry fetches the run's shard verdicts (``fetch``) and each key's signed
``attestation-<key>.json`` and bundle (``signed_material``); ``aggregate_key`` folds the shards;
and the trust seam built for hive ``bh`` from this host's loaded config
(``trust_policy_for_hive``, ``record=False``) evaluates every check (``evaluate``) at each column.
With ``--draft``, the hive's ``work.validation_routing`` is replaced IN MEMORY by the draft
before the seam is built (nothing is written: no config, no attested record, no trust report).

``cmd_hash`` is the local catalog's (``command_hash('just attest-<key>')``), exactly as a gate
binds it.  Reads the network (``gh run download``) into ``--workdir`` only.
"""

from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path

from beadhive import config
from beadhive.bootstrap.attested_validation import trust_policy_for_hive
from beadhive.bootstrap.validation_routing import routing_table
from beadhive.modules.config.contracts import GhActionsRoutingBackend
from beadhive.modules.work.application.remote_backend_routed import routed_gh_backend
from beadhive.modules.work.application.validation_routing import aggregate_key, entry_for
from beadhive.modules.work.contracts.remote_backend import RunRef
from beadhive.modules.work.contracts.trust_seam import RemoteResult
from beadhive.modules.work.domain.remote_attestation import command_hash
from beadhive.modules.work.domain.remote_validation import KeyRequest
from beadhive.selective_validation import hive_trust_settings

HIVE_PREFIX = "bh"


def hive_config(draft: Path | None) -> tuple[dict, dict]:
    """(cfg, entry) for hive ``bh``: the loaded config, with the draft routing swapped in."""
    cfg = copy.deepcopy(config.load() or {})
    repos = cfg.get("managed_repos") or []
    index = next(i for i, e in enumerate(repos) if e.get("prefix") == HIVE_PREFIX)
    if draft is not None:
        repos[index].setdefault("work", {})["validation_routing"] = json.loads(draft.read_text())
    return cfg, repos[index]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--run-attempt", type=int, default=1)
    parser.add_argument("--corr", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--wrapper", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--bead", required=True)
    parser.add_argument("--repository", default="beadhive/beadhive")
    parser.add_argument("--workdir", type=Path, required=True)
    parser.add_argument("--draft", type=Path)
    parser.add_argument("--key", action="append", default=[])
    parser.add_argument("--column", action="append", default=[])
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    keys = args.key or ["docs", "packages", "bd-cli", "hq-storage", "demos"]
    columns = args.column or ["submit", "merge"]

    cfg, entry = hive_config(args.draft)
    settings = hive_trust_settings(cfg, entry, create=False)
    policy = trust_policy_for_hive(cfg, entry, settings, record=False)
    table = routing_table(cfg, entry)
    backend = next(b for b in table.enabled_backends() if isinstance(b, GhActionsRoutingBackend))
    port = routed_gh_backend(
        backend,
        repo=settings.repo,
        workdir=args.workdir,
        integration_branch=settings.integration_branch,
    )
    tree = subprocess.run(
        ["git", "-C", str(settings.repo), "rev-parse", f"{args.commit}^{{tree}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    ref = RunRef(
        backend=backend.name,
        repository=args.repository,
        ref=args.ref,
        head_sha=args.wrapper,
        commit=args.commit,
        tree=tree,
        bead=args.bead,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
    )
    verdicts = tuple(port.fetch(ref))
    out: dict = {"run_id": args.run_id, "tree": tree, "draft": str(args.draft), "keys": {}}
    for key in keys:
        aggregate = aggregate_key(ref, KeyRequest(key, 1), verdicts)
        attestation, bundle = port.signed_material(ref, key)
        result = RemoteResult(
            ref=ref,
            verdicts=verdicts,
            attestation=attestation,
            bundle=bundle if attestation is not None else None,
            corr=args.corr,
        )
        cmd_hash = command_hash(f"just attest-{key}")
        row: dict = {
            "aggregate": aggregate.outcome,
            "aggregate_reasons": list(aggregate.reasons),
            "cmd_hash": cmd_hash,
            "signed_cmd_hash": (attestation or {}).get("cmd_hash"),
            "fence": (attestation or {}).get("fence", {}).get("state"),
            "fence_mechanisms": (attestation or {}).get("fence", {}).get("mechanisms"),
            "junit": (attestation or {}).get("junit"),
            "columns": {},
        }
        fence = f"{row['fence']} {row['fence_mechanisms']}"
        print(f"== {key}: shards {aggregate.outcome}; fence {fence}")
        for column in columns:
            report = policy.evaluate(entry_for(backend), key, column, tree, cmd_hash, result)
            if report is None:
                print(f"   {column}: trust mode off, nothing evaluated")
                row["columns"][column] = None
                continue
            failed = [(c.name, c.detail) for c in report.checks if not c.ok]
            row["columns"][column] = {
                "accepted": report.accepted,
                "checks": [[c.name, c.ok, c.detail] for c in report.checks],
            }
            verdict = "ACCEPTED" if report.accepted else f"advisory: {report.reason}"
            print(f"   {column}: {verdict}")
            for name, detail in failed:
                print(f"      x {name}: {detail}")
        out["keys"][key] = row
    if args.json:
        args.json.write_text(json.dumps(out, indent=1, default=str) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
