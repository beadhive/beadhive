#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-bevbqq throwaway: plant a factory-like trusted + api host in a scratch directory.

Everything lives under WORLD: a scratch HOME and BH_HOME, a host config.yaml with
`hq.route: api`, `hq.authority_mode: trusted`, a planted unix socket and restore floor (twelve planted
hives live in the service's fleet.yaml: managed_repos is fleet-only), an HQ checkout directory (inert on the api route) and a learned fleet-default
state file, which are the native loader's R4, R5 and R6 gates of bh-anuoy1. The service is
stub_hq_service.py. The real ~/.beadhive, the real HQ and every real secret are never read.

usage: world.py plant WORLD        create (or reset) the world
       world.py env WORLD          print the planted environment as JSON (planted paths only)
"""

import json
import os
import sys
from pathlib import Path

SERVICE_FLEET = (
    "schema_version: 1\n"
    "hq:\n  mode: dolt-server\n  trust_profile: trusted\n"
    "worktrees:\n  ephemeral: true\n"
    "work:\n  max_commits: 3\n"
    "managed_repos:\n"
    + "".join(
        f"  - prefix: p{i}\n    provider: github\n    org: planted\n    repo: repo{i}\n"
        for i in range(12)
    )
)
CHECKOUT_FLEET = "schema_version: 1\nhq:\n  mode: git\nwork:\n  max_commits: 99\n"


def paths(world: Path) -> dict:
    home = world / "home"
    return {
        "world": world,
        "home": home,
        "config": home / "config.yaml",
        "hq": home / "hq",
        "state": home / "state",
        "floor": home / "state" / "api-floor.json",
        "socket": world / "hq.sock",
        "fleet": world / "service-fleet.yaml",
    }


def host_text(p: dict) -> str:
    return (
        "hq:\n"
        "  route: api\n"
        "  authority_mode: trusted\n"
        "  api:\n"
        f"    unix_socket: {p['socket']}\n"
        f"    floor_path: {p['floor']}\n"
        f"    initial_revision: '{'a' * 40}'\n"
        "worktrees:\n"
        f"  path: {p['world'] / 'worktrees'}\n"
    )


def plant(world: Path) -> None:
    p = paths(world)
    p["state"].mkdir(parents=True, exist_ok=True)
    p["hq"].mkdir(parents=True, exist_ok=True)
    (p["hq"] / "fleet.yaml").write_text(CHECKOUT_FLEET)
    p["fleet"].write_text(SERVICE_FLEET)
    p["config"].write_text(host_text(p))
    p["floor"].write_text(
        json.dumps(
            {"backend": "", "generation": "", "sequence": 1, "head": "a" * 40}, sort_keys=True
        )
    )
    os.chmod(p["floor"], 0o600)
    # The learned fleet default (R5): what a trusted fleet leaves on every host.
    state = p["state"] / "hq-fleet-authority-mode.json"
    state.write_text(
        json.dumps(
            {"mode": "trusted", "config_head": "c" * 40, "via": "api", "learned_at": 0},
            sort_keys=True,
        )
    )
    os.chmod(state, 0o600)
    cache = p["state"] / "hq-effective-config"
    if cache.is_dir():
        for item in cache.iterdir():
            item.unlink()


def env(world: Path) -> dict:
    p = paths(world)
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TERM") if k in os.environ}
    return {
        **keep,
        "HOME": str(world),
        "BH_HOME": str(p["home"]),
        "BH_CONFIG": str(p["config"]),
    }


if __name__ == "__main__":
    verb, target = sys.argv[1], Path(sys.argv[2]).resolve()
    if verb == "plant":
        plant(target)
    elif verb == "env":
        print(json.dumps(env(target)))
