#!/usr/bin/env python3
"""THROWAWAY spike measurement driver (bh-b7lqh1). Evidence only: nothing here is a test.

Runs one command in its own session with a private ``TMPDIR`` and a run marker in its
environment, samples the run's memory, and reports what the run left behind::

    measure.py --label NAME --tmpdir /tmp/bh-b7lqh1-NAME [--kill-after-servers N] -- cmd...

* Wall: monotonic seconds from spawn to exit (or to the SIGKILL).
* Memory, every --interval seconds: the summed RSS and PSS of every host process that is a
  descendant of the run OR carries the run marker (``BH_SPIKE_RUN``) in its environment (so
  detached ``dolt sql-server`` / ``bd serve`` / ``bd db-proxy-child`` count), plus the summed
  cgroup ``memory.current`` of every testcontainers container. Peak = max over samples.
* ``--kill-after-seconds S``: SIGKILL the run's process group S seconds in (mid-run), as below.
* ``--kill-after-servers N``: once N or more Dolt servers (host ``sql-server`` processes or
  containers) are alive together, SIGKILL the run's whole process group (the pytest main process
  and every xdist worker; what a watchdog or a tree kill does). Then wait up to --reap-wait
  seconds for testcontainers' Ryuk to remove the containers, recording when they were gone.
* After exit: ``du`` of the private TMPDIR, the marker/descendant processes still alive (pid +
  argv[0..2]), and the testcontainers containers still present.

Prints one JSON object. It never signals a process it did not start except through the run's own
process group.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

MARKER = "BH_SPIKE_RUN"
TC_FILTER = "label=org.testcontainers.lang"
#: The label tc_dolt_plugin puts on its Dolt containers only (Ryuk does not carry it).
DOLT_FILTER = "label=bh-spike=b7lqh1"


def _children_map() -> dict[int, list[int]]:
    kids: dict[int, list[int]] = {}
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            stat = Path(f"/proc/{entry.name}/stat").read_text()
        except OSError:
            continue
        ppid = int(stat.rsplit(")", 1)[1].split()[1])
        kids.setdefault(ppid, []).append(int(entry.name))
    return kids


def _has_marker(pid: int, token: bytes) -> bool:
    try:
        return token in Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return False


def members(root: int, token: bytes) -> set[int]:
    kids = _children_map()
    found: set[int] = set()
    stack = [root]
    while stack:
        pid = stack.pop()
        if pid in found:
            continue
        found.add(pid)
        stack.extend(kids.get(pid, ()))
    for entry in os.scandir("/proc"):
        if (
            entry.name.isdigit()
            and int(entry.name) not in found
            and _has_marker(int(entry.name), token)
        ):
            found.add(int(entry.name))
            stack = [int(entry.name)]
            while stack:
                pid = stack.pop()
                for kid in kids.get(pid, ()):
                    if kid not in found:
                        found.add(kid)
                        stack.append(kid)
    return found


def _mem_kb(pid: int) -> tuple[int, int]:
    rss = pss = 0
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith("Rss:"):
                rss = int(line.split()[1])
            elif line.startswith("Pss:"):
                pss = int(line.split()[1])
    except (OSError, ValueError):
        pass
    return rss, pss


def _argv(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        return [a.decode(errors="replace") for a in raw]
    except OSError:
        return []


def _is_sql_server(argv: list[str]) -> bool:
    return "sql-server" in argv


def containers(label_filter: str = TC_FILTER) -> list[str]:
    out = subprocess.run(
        ["docker", "ps", "-a", "-q", "--no-trunc", "--filter", label_filter],
        capture_output=True,
        text=True,
        check=False,
    )
    return [line for line in out.stdout.split() if line]


def container_mem(cid: str) -> int:
    try:
        return int(
            Path(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope/memory.current").read_text()
        )
    except (OSError, ValueError):
        return 0


def describe(pids: set[int]) -> list[dict]:
    rows = []
    for pid in sorted(pids):
        argv = _argv(pid)
        if argv:
            rows.append({"pid": pid, "argv": [Path(argv[0]).name, *argv[1:3]]})
    return rows


def du_kb(path: Path) -> int:
    if not path.exists():
        return 0
    out = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, check=False)
    return int(out.stdout.split()[0]) if out.stdout else -1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True)
    parser.add_argument("--tmpdir", required=True, type=Path)
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--kill-after-servers", type=int, default=0)
    parser.add_argument("--kill-after-seconds", type=float, default=0.0)
    parser.add_argument(
        "--kill-when", default="", help="SIGKILL once a member's argv contains this"
    )
    parser.add_argument(
        "--linger",
        type=float,
        default=0.0,
        help="after the reap wait, wait this long more and list survivors again",
    )
    parser.add_argument("--reap-wait", type=float, default=90.0)
    parser.add_argument("--log", type=Path)
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
    args.tmpdir.mkdir(parents=True, exist_ok=False)
    run_id = f"{args.label}-{os.getpid()}"
    token = f"{MARKER}={run_id}".encode()
    env = {**os.environ, "TMPDIR": str(args.tmpdir), MARKER: run_id}
    before = set(containers())
    log = open(args.log or os.devnull, "w")  # noqa: SIM115
    start = time.monotonic()
    proc = subprocess.Popen(
        cmd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
    )
    peak = {
        "host_rss_kb": 0,
        "host_pss_kb": 0,
        "container_bytes": 0,
        "total_mb": 0.0,
        "host_procs": 0,
        "servers": 0,
        "containers": 0,
        "dolt_containers": 0,
    }
    peak_kinds: dict[str, int] = {}
    killed_at = None
    while proc.poll() is None:
        pids = members(proc.pid, token)
        rss = pss = servers = 0
        seen_trigger = False
        kinds: dict[str, int] = {}
        for pid in pids:
            r, p = _mem_kb(pid)
            rss += r
            pss += p
            argv = _argv(pid)
            servers += _is_sql_server(argv)
            seen_trigger = seen_trigger or bool(args.kill_when and args.kill_when in " ".join(argv))
            if argv and Path(argv[0]).name in ("bd", "dolt"):
                kind = " ".join([Path(argv[0]).name, *argv[1:2]])
                kinds[kind] = kinds.get(kind, 0) + 1
        for kind, count in kinds.items():
            peak_kinds[kind] = max(peak_kinds.get(kind, 0), count)
        tc = [c for c in containers() if c not in before]
        cmem = sum(container_mem(c) for c in tc)
        # the plugin's own label, so Ryuk (one per xdist worker) is never counted as a server
        dolt_containers = len([c for c in containers(DOLT_FILTER) if c not in before])
        total = rss / 1024 + cmem / 1048576
        if total > peak["total_mb"]:
            peak.update(
                host_rss_kb=rss, host_pss_kb=pss, container_bytes=cmem, total_mb=round(total, 1)
            )
        peak["host_procs"] = max(peak["host_procs"], len(pids))
        peak["servers"] = max(peak["servers"], servers)
        peak["containers"] = max(peak["containers"], len(tc))
        peak["dolt_containers"] = max(peak["dolt_containers"], dolt_containers)
        due = args.kill_after_seconds and time.monotonic() - start >= args.kill_after_seconds
        if (
            due
            or seen_trigger
            or (args.kill_after_servers and (servers + dolt_containers) >= args.kill_after_servers)
        ):
            os.killpg(proc.pid, signal.SIGKILL)
            killed_at = time.monotonic()
            break
        time.sleep(args.interval)
    rc = proc.wait()
    wall = (killed_at or time.monotonic()) - start
    result = {
        "label": args.label,
        "cmd": " ".join(cmd),
        "rc": rc,
        "wall_s": round(wall, 1),
        "killed": killed_at is not None,
        "peak": peak,
        "peak_bd_dolt_processes": dict(sorted(peak_kinds.items())),
    }
    if killed_at is not None:
        result["left_at_kill"] = {
            "processes": describe(members(proc.pid, token) - {proc.pid}),
            "containers": len([c for c in containers() if c not in before]),
        }
        gone_after = None
        while time.monotonic() - killed_at < args.reap_wait:
            if not [c for c in containers() if c not in before]:
                gone_after = round(time.monotonic() - killed_at, 1)
                break
            time.sleep(1.0)
        result["containers_gone_after_s"] = gone_after
    if killed_at is not None and args.linger:
        time.sleep(args.linger)
        result["left_after_linger"] = {
            "seconds_after_kill": round(time.monotonic() - killed_at, 1),
            "processes": describe(members(proc.pid, token) - {proc.pid}),
        }
    result["left_after"] = {
        "processes": describe(members(proc.pid, token) - {proc.pid}),
        "containers": [c[:12] for c in containers() if c not in before],
        "tmpdir_kb": du_kb(args.tmpdir),
        "tmpdir_top": sorted(p.name for p in args.tmpdir.iterdir()) if args.tmpdir.exists() else [],
    }
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
