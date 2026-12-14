#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-anuoy1 prototype: watch the Python effective-config path on a planted trusted+api host.

Everything is planted in a scratch directory; the real ~/.beadhive, the real HQ and every real
secret are never read. The hq-service is replaced by a stub snapshot (one fleet.yaml document);
the rest (route selection, trusted mode, the merge, validation, the cross-process cache, the
banner) is the real code of this checkout.

usage: planted_effective_config.py SCENARIO WORLD_DIR      (run with the checkout's python)

SCENARIO is one of: seed (a live read), reuse (a second process), host-edit (a changed HOST
file), signed (authority mode signed), floor (a raised restore floor), expiry (clock past the
snapshot's validity), checkout (the HQ checkout fleet.yaml differs from the service snapshot).
Prints key NAMES and verdict words only, never a value.
"""

import json
import os
import sys
import time
from pathlib import Path

WORLD = Path(sys.argv[2]).resolve()
SCENARIO = sys.argv[1]
HOME = WORLD / "home"
HQ = HOME / "hq"
STATE = HOME / "state"
FLOOR = STATE / "api-floor.json"
CACHE = STATE / "hq-effective-config"

SERVICE_FLEET = "schema_version: 1\nhq:\n  mode: dolt-server\nworktrees:\n  ephemeral: true\nwork:\n  max_commits: 3\n"
CHECKOUT_FLEET = "schema_version: 1\nhq:\n  mode: git\nworktrees:\n  ephemeral: false\nwork:\n  max_commits: 99\n"
HOST = (
    "hq:\n  route: api\n  authority_mode: {mode}\n"
    "  api:\n    unix_socket: /planted/hq.sock\n    floor_path: {floor}\n"
    "worktrees:\n  path: /planted/worktrees\n"
)


def plant(mode: str = "trusted") -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    HQ.mkdir(parents=True, exist_ok=True)
    (HQ / "fleet.yaml").write_text(CHECKOUT_FLEET)
    (HOME / "config.yaml").write_text(HOST.format(mode=mode, floor=FLOOR))
    if not FLOOR.exists():
        FLOOR.write_text(json.dumps({"sequence": 1, "head": "h" * 40}))
    os.chmod(FLOOR, 0o600)


def main() -> None:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("BH_", "WS_"))}
    os.environ.clear()
    os.environ.update(clean)
    os.environ.update(BH_HOME=str(HOME), BH_CONFIG=str(HOME / "config.yaml"), BH_HQ=str(HQ))
    if SCENARIO == "seed":
        plant()
    elif SCENARIO == "host-edit":
        (HOME / "config.yaml").write_text(
            (HOME / "config.yaml").read_text() + "log:\n  level: info\n"
        )
    elif SCENARIO == "signed":
        os.environ["BH_HQ_AUTHORITY_MODE"] = "signed"
    elif SCENARIO == "floor":
        FLOOR.write_text(json.dumps({"sequence": 2, "head": "i" * 40}))
        os.chmod(FLOOR, 0o600)
    elif SCENARIO == "checkout":
        (HQ / "fleet.yaml").write_text(CHECKOUT_FLEET + "# touched\n")

    from beadhive import config, config_store, hq_authority_enforce, hq_control_plane
    from beadhive.modules.config.domain.ports import FleetConfigDocument, FleetConfigSnapshot

    live_reads = []

    def stub_attach(*_args, **_kwargs):
        live_reads.append(1)
        now = time.time()
        snapshot = FleetConfigSnapshot(
            "planted-backend",
            "r" * 40,
            "planted-gen",
            now,
            now + 30.0,
            (FleetConfigDocument("fleet.yaml", SERVICE_FLEET),),
        )
        return object(), snapshot

    hq_control_plane.attach_fleet_config = stub_attach
    if SCENARIO == "expiry":
        real = config_store._wall_clock
        config_store._wall_clock = lambda: real() + 120.0

    hq_authority_enforce.emit_banner()  # what cli_root._root does first
    try:
        cfg = config.load()
        verdict = "ok"
    except Exception as exc:  # noqa: BLE001 - name the class only
        cfg, verdict = {}, f"error:{type(exc).__name__}:{exc}"
    entries = sorted(p.name for p in CACHE.glob("*.json")) if CACHE.is_dir() else []
    shared = [p for p in entries if not p.startswith("host-")]
    out = {
        "scenario": SCENARIO,
        "verdict": verdict,
        "authority_mode": hq_authority_enforce.mode(),
        "live_snapshot_reads": len(live_reads),
        "served_from_shared_cache": verdict == "ok" and not live_reads,
        "effective_keys_from_service_fleet": sorted(k for k in ("worktrees", "work") if k in cfg),
        "work.max_commits_is_service_value": (cfg.get("work") or {}).get("max_commits") == 3,
        "worktrees.ephemeral": (cfg.get("worktrees") or {}).get("ephemeral"),
        "cache_dir_mode": oct(CACHE.stat().st_mode & 0o777) if CACHE.is_dir() else None,
        "cache_files": {
            "effective": len(shared),
            "host_verdict": len(entries) - len(shared),
        },
    }
    if shared:
        entry = json.loads((CACHE / shared[0]).read_text())
        out["entry_key_names"] = sorted(entry)
        out["entry_file_mode"] = oct((CACHE / shared[0]).stat().st_mode & 0o777)
        out["entry_validity_s"] = round(entry["valid_until"] - entry["fetched_at"], 1)
    print(json.dumps(out, sort_keys=True))


main()
