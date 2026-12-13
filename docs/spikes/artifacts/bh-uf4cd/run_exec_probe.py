#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-uf4cd): run gitea-act-probe.yaml locally with `gitea-runner exec`.

Not product code; nothing on main imports or calls it. It needs no Gitea server: `exec` plans the
workflow itself and serves its own artifact and cache endpoints on this host.

What it does, in order, for each probe variant it is asked for:

1. builds a scratch git repo OUTSIDE this checkout: `.gitea/workflows/gitea-act-probe.yaml` (a
   copy of the workflow next to this file) plus this tree's own `scripts/hermetic.sh`, unchanged;
2. refuses to start unless field 2 of /proc/loadavg (the 5-minute load) is at or below --max-load;
3. snapshots the docker container, network and volume ids, runs one bounded `exec` (`timeout`),
   and snapshots them again;
4. removes, by EXACT id, only what is new since the snapshot AND carries the runner's
   `GITEA-ACTIONS-TASK-` (or `gitea-runner-`) name prefix, so a container another process
   started meanwhile is never touched; anything else new is reported, not removed. New images
   are reported too, and removed by the operator of the probe, by id;
5. writes the transcript and a JSON summary under --out.

The job containers never get the host's Docker socket (`--container-daemon-socket -`).

Usage:
  run_exec_probe.py --runner PATH --image IMAGE --scratch DIR --out DIR VARIANT [VARIANT ...]
Variants: docker-default docker-unconfined docker-seccomp-only docker-apparmor-only
          docker-seccomp-apparmor docker-privileged host artifacts artifacts-gitea-url cache
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TREE = HERE.parents[3]
WORKFLOW = HERE / "gitea-act-probe.yaml"
TASK_PREFIX = "GITEA-ACTIONS-TASK-"
# The runner also keeps a downloaded Node.js in a docker volume named gitea-runner-node-v<version>.
RUNNER_PREFIX = "gitea-runner-"

# Each variant: the job to plan (`-j`, which also plans its `needs:`) and the extra exec flags.
UNCONFINED = (
    "--security-opt seccomp=unconfined --security-opt apparmor=unconfined"
    " --security-opt systempaths=unconfined"
)
VARIANTS: dict[str, tuple[str, list[str]]] = {
    "docker-default": ("fence", []),
    "docker-unconfined": ("fence", ["--container-opts", UNCONFINED]),
    # Which of the three relaxations is the one bwrap needs?
    "docker-seccomp-only": ("fence", ["--container-opts", "--security-opt seccomp=unconfined"]),
    "docker-apparmor-only": ("fence", ["--container-opts", "--security-opt apparmor=unconfined"]),
    "docker-seccomp-apparmor": (
        "fence",
        [
            "--container-opts",
            "--security-opt seccomp=unconfined --security-opt apparmor=unconfined",
        ],
    ),
    "docker-privileged": ("fence", ["--privileged"]),
    "host": ("fence", ["@host"]),
    "artifacts": ("artifact-download", []),
    # As on a real runner: GITHUB_SERVER_URL is the Gitea instance, so @actions/artifact's isGhes()
    # is true and only the runner's toolkit patch (act/runner/patch_actions.go) lets v4+ upload.
    "artifacts-gitea-url": ("artifact-download", ["--gitea-instance", "https://gitea.invalid"]),
    "cache": ("cache-restore", []),
}


def load5() -> float:
    return float(Path("/proc/loadavg").read_text().split()[1])


def docker_ids(kind: str) -> dict[str, str]:
    """Map id -> name for every container / network / volume the daemon knows."""
    if kind == "container":
        cmd = ["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}"]
    elif kind == "network":
        cmd = ["docker", "network", "ls", "--no-trunc", "--format", "{{.ID}} {{.Name}}"]
    elif kind == "image":
        cmd = ["docker", "images", "--no-trunc", "--format", "{{.ID}} {{.Repository}}:{{.Tag}}"]
    else:
        cmd = ["docker", "volume", "ls", "--format", "{{.Name}} {{.Name}}"]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60).stdout
    pairs = (line.split(" ", 1) for line in out.splitlines() if line.strip())
    return {pair[0]: pair[1] for pair in pairs}


def build_repo(scratch: Path) -> Path:
    repo = scratch / "probe-repo"
    if repo.exists():
        shutil.rmtree(repo)
    (repo / ".gitea" / "workflows").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copy2(WORKFLOW, repo / ".gitea" / "workflows" / WORKFLOW.name)
    shutil.copy2(TREE / "scripts" / "hermetic.sh", repo / "scripts" / "hermetic.sh")
    git = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=bh-uf4cd probe",
        "-c",
        "user.email=probe@invalid",
    ]
    git += ["-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "probe"], check=True)
    # exec derives GITHUB_REPOSITORY (owner/repo) from the origin URL; upload-artifact fails
    # without it. Give it an owner/repo URL on a reserved domain that can never be fetched.
    subprocess.run(
        [*git, "remote", "add", "origin", "https://gitea.invalid/bh-uf4cd/probe.git"], check=True
    )
    return repo


def run_variant(name: str, args: argparse.Namespace, repo: Path) -> dict[str, object]:
    job, extra = VARIANTS[name]
    image = args.image
    if extra == ["@host"]:
        image, extra = "-self-hosted", []
    artifact_dir = args.scratch / f"artifact-store-{name}"
    artifact_dir.mkdir(exist_ok=True)
    cmd = [
        "timeout",
        "--kill-after=30",
        str(args.timeout),
        str(args.runner),
        "exec",
        "-C",
        str(repo),
        "-W",
        ".gitea/workflows/",
        "-E",
        "workflow_dispatch",
        "-j",
        job,
        "--image",
        image,
        "--container-daemon-socket",
        "-",
        "--artifact-server-path",
        str(artifact_dir),
        "--env",
        f"PROBE_MODE={name}",
        *extra,
    ]
    kinds = ("container", "network", "volume", "image")
    before = {kind: docker_ids(kind) for kind in kinds}
    started = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    wall = round(time.monotonic() - started, 1)
    after = {kind: docker_ids(kind) for kind in kinds}
    new_images = [
        f"{ident} {label}"
        for ident, label in after["image"].items()
        if ident not in before["image"]
    ]

    removed: list[str] = []
    foreign: list[str] = []
    for kind in ("container", "network", "volume"):
        for ident, label in after[kind].items():
            if ident in before[kind]:
                continue
            if TASK_PREFIX in label or label.startswith(RUNNER_PREFIX):
                rm = {
                    "container": ["docker", "rm", "-f", ident],
                    "network": ["docker", "network", "rm", ident],
                    "volume": ["docker", "volume", "rm", ident],
                }[kind]
                subprocess.run(rm, check=False, capture_output=True, timeout=120)
                removed.append(f"{kind} {ident} {label}")
            else:
                foreign.append(f"{kind} {ident} {label}")

    transcript = args.out / f"{name}.log"
    transcript.write_text(
        f"$ {' '.join(cmd)}\n# rc={proc.returncode} wall={wall}s\n"
        f"===== stdout\n{proc.stdout}\n===== stderr\n{proc.stderr}\n"
    )
    stored = sorted(
        str(p.relative_to(artifact_dir)) for p in artifact_dir.rglob("*") if p.is_file()
    )
    return {
        "variant": name,
        "job": job,
        "rc": proc.returncode,
        "wall_s": wall,
        "fence_state": next(
            iter(re.findall(r"\| FENCE_STATE=(fenced|unfenced)$", proc.stdout, re.M)), None
        ),
        "artifact_store_files": stored,
        "removed_leftovers": removed,
        "new_but_not_ours": foreign,
        "new_images": new_images,
        "transcript": str(transcript),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--image", required=True, help="job image, pinned by digest")
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=600, help="seconds per exec run")
    parser.add_argument("--max-load", type=float, default=12.0)
    parser.add_argument("variants", nargs="+", choices=sorted(VARIANTS))
    args = parser.parse_args()
    args.scratch.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)

    repo = build_repo(args.scratch)
    results = []
    for name in args.variants:
        load = load5()
        if load > args.max_load:
            print(f"refusing {name}: load5 {load} > {args.max_load}", file=sys.stderr)
            results.append({"variant": name, "refused_load5": load})
            break
        result = run_variant(name, args, repo)
        result["load5_at_start"] = load
        results.append(result)
        print(json.dumps(result), flush=True)
    (args.out / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
