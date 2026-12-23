#!/usr/bin/env python3
"""Spike bh-9ch7do: prove a DRAFT ``hives.bh.work.validation_routing`` against the checks that
would refuse it, offline, without publishing or writing any config.

    TMPDIR=<disk scratch> uv run --frozen python docs/spikes/artifacts/bh-9ch7do/prove_routing.py \\
        --draft docs/spikes/artifacts/bh-9ch7do/draft-routing.json [--json out.json]

This host's loaded config (``config.load()``: the published fleet document plus this host's
layer) is deep-copied and hive ``bh``'s ``work.validation_routing`` is replaced IN MEMORY by the
draft.  Then, for the live config and for the draft, the same functions run that refuse a
routing config at each point it is read:

1. ``bh config validate``: ``config_validate.validate_config`` (schema),
   ``validation_routing_problems`` and ``validation_routing_shard_problems`` (the shard dry run
   against the justfile at the hive's integration branch) -- what ``_run_config_validate`` runs;
2. ``bh doctor``'s routing section: those plus ``_validate_trigger_problems`` and the notes;
3. the gate: ``bootstrap.validation_routing.routing_table`` (parse), ``table.problems`` and the
   router's ``static_problems`` for every phase's profile keys at every column that phase can
   reach (``reachable_columns``), with ``shardable`` from ``recipe_shardability`` at the
   integration branch -- what ``gate_router`` refuses with (exit 2 before any key runs);
4. the trust seam's static checks (``ConfiguredTrustPolicy.counts``) per key and column.

It also prints, per phase and column, which entry each profile key is placed on first (the
static part of the router's walk: ``accepts.keys``, shardability, trust; health, capacity and
duration are run-time facts) and how many jobs each phase charges the gh-actions entry against
its ``max_parallel``, charging keys in the gate's order as ``_place_all`` does and naming the
keys that would fall to the local catch-all by capacity with no other gate in flight.  Exit 0
when the draft has no problem that the live config does not have.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

from beadhive import config
from beadhive import config_validate as cv
from beadhive.bootstrap.attested_validation import trust_policy_for_hive
from beadhive.bootstrap.validation_routing import recipe_shardability, routing_table
from beadhive.config_work_settings import attest_config, gate_profile
from beadhive.doctor import _validate_trigger_problems
from beadhive.modules.config.application import validation_routing as routing_config
from beadhive.modules.config.contracts import GhActionsRoutingBackend
from beadhive.modules.work.application.validation_routing import (
    _ineligible,
    jobs_for,
    reachable_columns,
    sharded_keys,
    static_problems,
)
from beadhive.selective_validation import hive_trust_settings

HIVE_PREFIX = "bh"
PHASES = (
    "check",
    "review",
    "submit",
    "merge",
    "merge-main",
    "molecule",
    "union",
    "postland",
    "release",
    "push-main",
)


def _messages(problems) -> list[str]:
    return [p["message"] if isinstance(p, dict) else str(p) for p in problems]


def evaluate(cfg: dict, host: dict) -> dict:
    repos = cfg["managed_repos"]
    entry = next(e for e in repos if e.get("prefix") == HIVE_PREFIX)
    settings = hive_trust_settings(cfg, entry, create=False)
    policy = trust_policy_for_hive(cfg, entry, settings, record=False)
    table = routing_table(cfg, entry, host_work=host.get("work") or {})
    catalog = [key.name for key in attest_config(cfg, entry).keys if not key.is_disabled()]
    sharded = sharded_keys(table)
    shardable = recipe_shardability(str(settings.repo), settings.integration_branch)(sharded)
    remote_cfg = ((entry.get("work") or {}).get("validation_remote") or {}).get("enabled") is True
    out: dict = {
        "config_validate": _messages(
            cv.validate_config(cfg)
            + cv.validation_routing_problems(cfg, host=host)
            + cv.validation_routing_shard_problems(cfg, host=host)
        ),
        "doctor_problems_extra": list(_validate_trigger_problems(cfg, host)),
        "doctor_notes": list(cv.validation_routing_notes(cfg, host=host)),
        "table_problems": list(
            table.problems(
                validation_remote_enabled=remote_cfg,
                catalog=catalog,
                integration_branch=settings.integration_branch,
            )
        ),
        "shardable": sorted(shardable),
        "phases": {},
    }
    phase_keys = {phase: list(gate_profile(cfg, entry, phase) or catalog) for phase in PHASES}
    out["static_problems"] = static_problems(
        table,
        policy,
        phase_keys,
        shardable=shardable,
        integration_branch=settings.integration_branch,
    )
    entries = table.enabled_backends()
    for phase, keys in phase_keys.items():
        columns = {}
        for column in reachable_columns(phase, settings.integration_branch):
            placed = {}
            jobs = 0
            over = []
            for key in keys:
                first = next(
                    (
                        e
                        for e in entries
                        if _ineligible(e, key, column, policy, key in shardable) is None
                    ),
                    None,
                )
                placed[key] = first.name if first is not None else None
                if isinstance(first, GhActionsRoutingBackend):
                    need = jobs_for(first, key)
                    # The router's capacity skip (_at_capacity) with nothing else in flight,
                    # charging in the gate's key order (_place_all): past max_parallel the key
                    # goes on to the next entry, the local catch-all.
                    if jobs + need > first.max_parallel:
                        over.append(key)
                    else:
                        jobs += need
            columns[column] = {"placed": placed, "gh_jobs": jobs, "over_capacity": over}
        out["phases"][phase] = {"keys": keys, "columns": columns}
    gh = next((e for e in entries if isinstance(e, GhActionsRoutingBackend)), None)
    out["max_parallel"] = gh.max_parallel if gh is not None else None
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--draft", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    live = copy.deepcopy(config.load() or {})
    host = config.load_host() or {}
    draft = copy.deepcopy(live)
    hive = next(e for e in draft["managed_repos"] if e.get("prefix") == HIVE_PREFIX)
    hive.setdefault("work", {})["validation_routing"] = json.loads(args.draft.read_text())
    # The draft must parse as the routing contract before anything reads it.
    routing_config.effective_routing(live.get("work") or {}, hive["work"])
    results = {"live": evaluate(live, host), "draft": evaluate(draft, host)}
    new_problems = []
    for name in ("config_validate", "doctor_problems_extra", "table_problems", "static_problems"):
        before, after = set(results["live"][name]), results["draft"][name]
        fresh = [p for p in after if p not in before]
        new_problems += fresh
        print(f"{name}: live {len(before)}, draft {len(after)}, new in draft {len(fresh)}")
        for problem in after:
            print(f"   {'NEW ' if problem in fresh else ''}{problem}"[:400])
    print("doctor notes (draft):")
    for note in results["draft"]["doctor_notes"]:
        print(f"   {note}"[:300])
    print(f"shardable (draft): {results['draft']['shardable']}")
    print(f"gh-actions max_parallel: {results['draft']['max_parallel']}")
    for phase, data in results["draft"]["phases"].items():
        live_cols = results["live"]["phases"][phase]["columns"]
        for column, cell in data["columns"].items():
            moved = sorted(
                k for k, v in cell["placed"].items() if live_cols[column]["placed"].get(k) != v
            )
            print(
                f"{phase:10} {column:13} gh-actions jobs {live_cols[column]['gh_jobs']:2} -> "
                f"{cell['gh_jobs']:2}; local: "
                f"{sorted(k for k, v in cell['placed'].items() if v != 'gh-actions')}; "
                f"moved to gh-actions: {moved}"
                + (
                    f"; LOCAL BY CAPACITY (no other gate in flight): {cell['over_capacity']}"
                    if cell["over_capacity"]
                    else ""
                )
            )
    if args.json:
        args.json.write_text(json.dumps(results, indent=1, default=str) + "\n")
    verdict = "no new problem" if not new_problems else f"{len(new_problems)} new problem(s)"
    print("RESULT:", verdict)
    return 0 if not new_problems else 1


if __name__ == "__main__":
    sys.exit(main())
