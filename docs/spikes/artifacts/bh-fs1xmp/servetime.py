# ruff: noqa
"""Read-only: time single requests to the live hive's bd serve, and its processes' CPU time.

Run with the installed release's python. Prints durations, CPU seconds, load and status codes."""

import json
import os
import statistics as st
import sys
import time

import httpx
from beadhive import config, fence_data, host_beads, registry

fence_data.register()
cfg = config.load()
main = registry.hive_dir_for(cfg, "bh")
entry = registry.entry_for_dir(cfg, main)
TICK = os.sysconf("SC_CLK_TCK")


def pids(*words):
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            argv = open(f"/proc/{p}/cmdline", "rb").read().split(b"\0")
        except OSError:
            continue
        line = b" ".join(argv)
        if all(w in line for w in words):
            yield int(p)


def cpu(ps):
    total = 0.0
    for p in ps:
        try:
            f = open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()
        except OSError:
            continue
        total += (int(f[11]) + int(f[12])) / TICK
    return total


with host_beads.resolve_session(main, entry=entry) as s:
    base = str(s._http.base_url).rstrip("/")
    port = base.rsplit(":", 1)[1].split("/")[0].encode()
    serve = [p for p in pids(b"bd", b"serve", b"beadhive") if p != os.getpid()]
    dolt = list(pids(b"sql-server", b"dolt-hive"))
    print(f"bd serve processes matched: {len(serve)}; shared dolt server processes: {len(dolt)}")
    for path in ("/healthz", "/v0/beads/context", "/v0/beads/ready?limit=1", "/v0/beads/config"):
        code = httpx.get(base + path, timeout=30, trust_env=False).status_code
        print(f"without a token {path.split('?')[0]} -> {code}")
    calls = {
        "healthz": lambda: s._http.get("/healthz"),
        "context": lambda: s._http.get("/v0/beads/context"),
        "ready limit=1": lambda: s._http.get("/v0/beads/ready", params={"limit": 1}),
        "get one issue": lambda: s._http.get("/v0/beads/issues/bh-fs1xmp"),
    }
    rows = []
    for name, call in calls.items():
        wall, sv, dv, load = [], [], [], []
        for _ in range(8):
            time.sleep(1.0)
            a, b = cpu(serve), cpu(dolt)
            load.append(os.getloadavg()[0])
            t = time.monotonic()
            code = call().status_code
            wall.append(time.monotonic() - t)
            sv.append(cpu(serve) - a)
            dv.append(cpu(dolt) - b)
            assert code == 200, code
            rows.append(
                {
                    "request": name,
                    "wall": round(wall[-1], 4),
                    "load": round(load[-1], 1),
                    "serve_cpu": round(sv[-1], 2),
                    "dolt_cpu": round(dv[-1], 2),
                }
            )
        a, b = cpu(serve), cpu(dolt)
        time.sleep(4.0)
        print(
            f"{name:14s} median={st.median(wall):.3f} min={min(wall):.3f} max={max(wall):.3f}"
            f" serve_cpu={st.median(sv):.2f} dolt_cpu={st.median(dv):.2f}"
            f" idle4s_serve={cpu(serve) - a:.2f} idle4s_dolt={cpu(dolt) - b:.2f}"
            f" load={min(load):.0f}-{max(load):.0f}"
        )
    if sys.argv[1:]:
        with open(sys.argv[1], "w") as fh:
            json.dump(rows, fh, indent=1)
