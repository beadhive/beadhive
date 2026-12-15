#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-bevbqq throwaway: the Python half of option (b), a digest-stamped native entry.

Run with the checkout's python, in a planted world's environment (world.py env). It runs the
real `config.load()` (a live read against stub_hq_service.py, or a hit on the existing
hq-effective-config entry), captures the exact banner the real `emit_banner` prints, and writes
`<home>/state/hq-effective-config/native-<key>.json` beside the Python entry, owner-only and
atomic, carrying what proto-reader's `get` checks: the payload identity (the shim's `.bh-stamp`
hash), the path-selecting environment, each input file's digest (or its absence), the snapshot's
own validity window, the merged payload and the stderr lines startup prints.

PLANTED: this checkout is an editable install, whose RECORD does not change when source does, so
the stamp is planted and `editable` is written false for the prototype only. A real writer
records `editable: true` for such an install and native never answers from it.

usage: write_native_entry.py STAMP_FILE        (prints key names and verdict words only)
"""

import hashlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

SCHEMA = "native-effective/1"
PATH_VARS = ("BH_HOME", "BH_CONFIG", "BH_HQ", "HOME")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def env_digest() -> str:
    text = "".join(f"{n}={os.environ[n]}\n" if n in os.environ else f"{n}\n" for n in PATH_VARS)
    return sha(text.encode())


def digest_input(path: Path, owner_only: bool) -> dict:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {"path": str(path), "owner_only": owner_only, "sha256": None}
    return {"path": str(path), "owner_only": owner_only, "sha256": sha(data)}


def main() -> None:
    stamp = Path(sys.argv[1])
    record = next(
        line.split(":", 1)[1]
        for line in stamp.read_text().splitlines()
        if line.startswith("hash=sha256:")
    )
    from beadhive import config, hq_authority_enforce

    host_path = config.config_path()
    floor_path = Path(config.load_host()["hq"]["api"]["floor_path"])
    fleet_state = config.hq_home() / "state" / hq_authority_enforce.FLEET_STATE
    # A real writer takes the input digests BEFORE the live read and re-checks them after it
    # (the `before` pattern of `_remember_shared_effective`); here they are taken after.
    banner = io.StringIO()
    hq_authority_enforce.emit_banner(stream=banner)
    config.load()
    cache = config.home() / "state" / "hq-effective-config"
    python_entries = sorted(
        (p for p in cache.glob("*.json") if not p.name.startswith(("host-", "native-"))),
        key=lambda p: p.stat().st_mtime_ns,
    )
    if not python_entries:
        print(json.dumps({"verdict": "no-python-entry"}))
        return
    v1 = json.loads(python_entries[-1].read_text())
    inputs = [
        digest_input(Path(host_path), owner_only=False),
        digest_input(floor_path, owner_only=True),
        digest_input(fleet_state, owner_only=False),
        digest_input(Path(os.path.expanduser("~/.ws")), owner_only=False),
    ]
    entry = {
        "schema": SCHEMA,
        "payload_record_sha256": record,
        "editable": False,  # PLANTED, see the module docstring
        "env_sha256": env_digest(),
        "route": v1["route"],
        "authority_mode": v1["authority_mode"],
        "revision": v1["revision"],
        "fetched_at": v1["fetched_at"],
        "valid_until": v1["valid_until"],
        "inputs": inputs,
        "payload": v1["payload"],
        "payload_sha256": v1["payload_sha256"],
        "stderr": banner.getvalue().splitlines(),
    }
    name = sha(f"{SCHEMA}|{record}|{env_digest()}".encode())[:32]
    fd, tmp = tempfile.mkstemp(dir=cache, prefix=".native-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(entry, handle, separators=(",", ":"))
    os.replace(tmp, cache / f"native-{name}.json")
    print(
        json.dumps(
            {
                "verdict": "written",
                "entry_keys": sorted(entry),
                "inputs": len(inputs),
                "stderr_lines": len(entry["stderr"]),
            }
        )
    )


main()
