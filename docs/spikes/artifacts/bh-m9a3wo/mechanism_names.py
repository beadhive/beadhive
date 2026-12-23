#!/usr/bin/env python3
"""THROWAWAY spike check (bh-m9a3wo): does each spelling of a container mechanism survive every
layer that reads ``fence.mechanism``? Runs the product's own functions, read only:

* the port's proof writer (``scripts/isolation.py`` ``fence_proof``),
* the shard verdict writer's reader (``beadhive.bootstrap.remote_validation.fence_from_proof``),
* the shared name rule of the verdict and attestation schemas (``remote_validation.is_name``),
* the trust config's validator for ``fence_mechanisms``
  (``modules.config.contracts`` ``GhActionsTrust`` field validator, via pydantic).

``mechanism_names.py <checkout>``: prints one JSON line per spelling. Run with the checkout's
``src`` on ``PYTHONPATH`` (or under ``uv run``).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import container_adapter  # noqa: E402

SPELLINGS = ("container:docker", "container-docker", "container.docker", "sysctl")
CHECKS = {"flag": True, "home_hidden": True, "git_readonly": True, "network_closed": True}


def main(checkout: str) -> int:
    port = container_adapter.load_port(Path(checkout) / "scripts")
    from beadhive.bootstrap import remote_validation as rv
    from beadhive.modules.work.domain import remote_validation as contract

    try:
        from beadhive.modules.config import contracts as config_contracts

        trust_cls = next(
            getattr(config_contracts, name)
            for name in dir(config_contracts)
            if "fence_mechanisms" in getattr(getattr(config_contracts, name), "model_fields", {})
        )
    except (ImportError, StopIteration):
        trust_cls = None
    for spelling in SPELLINGS:
        proof = port.fence_proof("container", spelling, CHECKS)
        given = {"state": "fenced", "mechanism": spelling, "checks": CHECKS}
        verdict = rv.fence_from_proof(given)
        config = "n/a"
        if trust_cls is not None:
            # The field validator alone (the other fields of a trust entry are not under test).
            try:
                trust_cls._mechanisms([spelling])
                config = "accepted"
            except ValueError:
                config = "refused"
        print(
            json.dumps(
                {
                    "mechanism": spelling,
                    "port_proof": {"state": proof["state"], "mechanism": proof["mechanism"]},
                    "verdict_fence": {"state": verdict["state"], "mechanism": verdict["mechanism"]},
                    "schema_name_rule": contract.is_name(spelling),
                    "trust_config_fence_mechanisms": config,
                },
                sort_keys=True,
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
