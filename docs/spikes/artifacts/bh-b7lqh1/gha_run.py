#!/usr/bin/env python3
"""THROWAWAY spike driver (bh-b7lqh1): the measurement sequence the spike ran on the factory, for
a GitHub-hosted runner (``gha-tc-probe.yaml``) or any Linux host with bd, dolt, uv and Docker::

    gha_run.py <out-dir> [kills]

Writes one ``measure.py`` JSON per configuration into ``<out-dir>`` and prints a one-line summary
each. With ``kills``, only the per-worker SIGKILL is repeated at several points, each followed by
the Docker container events and the surviving containers' labels (the reap diagnosis).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLE = [
    "tests/test_intake_hold_int.py",
    "tests/test_intake_link_int.py",
    "tests/test_intake_milestones_int.py",
    "tests/test_intake_dimension_reset_int.py",
    "tests/test_intake_bead_store_int.py",
    "tests/test_store_target_scoping_int.py",
    "tests/test_backfill_bd_int.py",
    "tests/test_work_readiness_int.py",
]
TC_FILTER = "label=org.testcontainers.lang"


def sh(*cmd: str, check: bool = False) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True, check=check)
    return (done.stdout + done.stderr).strip()


def measure(out: Path, site: Path, label: str, shape: str, fenced: bool, *opts: str) -> None:
    pytest = ["uv", "run", "--frozen", "pytest"]
    if shape:
        pytest += ["-p", "tc_dolt_plugin"]
    pytest += ["-n", "4", "-m", "integration", *SAMPLE, "-q", "-p", "no:cacheprovider"]
    pre = ["./scripts/isolate", "--profile", "gate", "--"] if fenced else []
    tmpdir = Path(f"/tmp/bh-b7lqh1-{label}")
    env = {**os.environ, "BH_TEST_DOLT_CONTAINERS": shape, "PYTHONPATH": f"{HERE}:{site}"}
    with (out / f"{label}.json").open("w") as result:
        subprocess.run(
            [
                sys.executable,
                str(HERE / "measure.py"),
                "--label",
                label,
                "--tmpdir",
                str(tmpdir),
                "--log",
                str(out / f"{label}.log"),
                *opts,
                "--",
                *pre,
                *pytest,
            ],
            env=env,
            stdout=result,
            check=False,
        )
    d = json.loads((out / f"{label}.json").read_text())
    left = d["left_after"]
    print(
        d["label"],
        "rc",
        d["rc"],
        "wall",
        d["wall_s"],
        "peak_mb",
        d["peak"]["total_mb"],
        "host_rss_kb",
        d["peak"]["host_rss_kb"],
        "container_b",
        d["peak"]["container_bytes"],
        "left_procs",
        [p["argv"][:2] for p in left["processes"]],
        "left_containers",
        len(left["containers"]),
        "tmp_kb",
        left["tmpdir_kb"],
        "reaped_s",
        d.get("containers_gone_after_s"),
        flush=True,
    )
    log = (out / f"{label}.log").read_text().strip().splitlines()
    print(log[-1] if log else "(no log)", flush=True)
    if tmpdir.exists():
        subprocess.run(["chmod", "-R", "u+w", str(tmpdir)], check=False)
        shutil.rmtree(tmpdir, ignore_errors=True)


def kills(out: Path, site: Path) -> None:
    triggers = {
        "14s": ["--kill-after-seconds", "14"],
        "30s": ["--kill-after-seconds", "30"],
        "proxy": ["--kill-when", "db-proxy-child"],
        "60s": ["--kill-after-seconds", "60"],
    }
    for name, trigger in triggers.items():
        label = f"tc-per-worker-kill-{name}"
        events_path = out / f"{label}.events"
        with events_path.open("w") as sink:
            events = subprocess.Popen(
                [
                    "docker",
                    "events",
                    "--filter",
                    "type=container",
                    "--format",
                    "{{.TimeNano}} {{.Action}} {{.Actor.Attributes.image}} {{.Actor.ID}}",
                ],
                stdout=sink,
                stderr=subprocess.STDOUT,
            )
            try:
                measure(out, site, label, "per-worker", False, *trigger, "--reap-wait", "90")
            finally:
                events.terminate()
                events.wait()
        print(f"--- {label}: container events (action image count)")
        counts: dict[str, int] = {}
        for line in events_path.read_text().splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] in ("start", "die", "destroy"):
                counts[f"{parts[1]} {parts[2]}"] = counts.get(f"{parts[1]} {parts[2]}", 0) + 1
        for key, count in sorted(counts.items()):
            print(f"  {count} {key}")
        print(f"--- {label}: survivors")
        print(
            sh(
                "docker",
                "ps",
                "-a",
                "--filter",
                TC_FILTER,
                "--format",
                '{{.ID}} {{.Image}} {{.Status}} session={{.Label "org.testcontainers.session-id"}}',
            )
        )
        for cid in sh("docker", "ps", "-aq", "--filter", TC_FILTER).split():
            sh("docker", "rm", "-f", cid)


def main() -> int:
    out = Path(sys.argv[1])
    mode = sys.argv[2] if len(sys.argv) > 2 else ""
    out.mkdir(parents=True, exist_ok=True)
    site = out / "tc-site"
    sh(
        "uv",
        "pip",
        "install",
        "--quiet",
        "--target",
        str(site),
        "--no-deps",
        "testcontainers==4.15.0",
        check=True,
    )
    for image in ("dolthub/dolt-sql-server:2.7.7", "testcontainers/ryuk:0.8.1"):
        sh("docker", "pull", "-q", image, check=True)
    print(
        "host:",
        os.cpu_count(),
        "cpus;",
        sh("free", "-m").splitlines()[1],
        "; docker",
        sh("docker", "version", "--format", "{{.Server.Version}}"),
    )
    print("bd:", sh("bd", "--version"), "; dolt:", sh("dolt", "version").splitlines()[0])
    print(sh("df", "-h", "/tmp").splitlines()[-1], flush=True)
    if mode == "kills":
        kills(out, site)
        return 0
    measure(out, site, "base-unfenced", "", False)
    measure(out, site, "base-fenced", "", True)
    measure(out, site, "tc-per-worker", "per-worker", False)
    measure(out, site, "tc-per-store", "per-store", False)
    measure(
        out,
        site,
        "base-unfenced-kill",
        "",
        False,
        "--kill-when",
        "db-proxy-child",
        "--reap-wait",
        "5",
        "--linger",
        "60",
    )
    measure(
        out, site, "base-fenced-kill", "", True, "--kill-after-seconds", "50", "--reap-wait", "5"
    )
    measure(
        out,
        site,
        "tc-per-worker-kill",
        "per-worker",
        False,
        "--kill-when",
        "db-proxy-child",
        "--reap-wait",
        "90",
        "--linger",
        "60",
    )
    # what is still running from the killed runs (this runner is discarded anyway)
    for line in sh("ps", "-eo", "pid,etimes,args").splitlines():
        if "sql-server" in line or "db-proxy-child" in line or " serve --addr" in line:
            print(line[:160])
    # no Docker: the prototype must skip with the reason, never fall back to a host server
    env = {
        **os.environ,
        "DOCKER_HOST": "unix:///nonexistent.sock",
        "BH_TEST_DOLT_CONTAINERS": "per-worker",
        "PYTHONPATH": f"{HERE}:{site}",
    }
    done = subprocess.run(
        [
            "uv",
            "run",
            "--frozen",
            "pytest",
            "-p",
            "tc_dolt_plugin",
            "-n",
            "0",
            "-m",
            "integration",
            SAMPLE[0],
            "-q",
            "-rs",
            "-p",
            "no:cacheprovider",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    print("\n".join((done.stdout + done.stderr).strip().splitlines()[-4:]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
