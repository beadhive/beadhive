"""THROWAWAY spike artifact (bh-dv4eo): turn finished runs into the walls and overhead tables.

Not product code; nothing on main imports it. Client side, read-only on GitHub:

  python3 analyze.py remote <out.json> <run_id>=<verdict_dir> [...]
      per job: queue (job created -> started), checkout, cache restore, setup (toolchain + git +
      bubblewrap), uv sync, fence, cache save, test (the run step; the verdict's own wall is the
      command alone), artifact upload, post/cleanup, and the job's total; the run's created ->
      completed span; cache hits; and, per sharded key, the JUnit count reconciliation (sum of the
      shard case counts == the collect job's selected count, every shard non-vacuous).

  python3 analyze.py local <out.json> <git_dir> [since_iso]
      per attest key: the walls of completed green `just attest-<key>` runs recorded in
      <git_dir>/bh/validation/runs/*/manifest.json (finished_at - started_at), with count, median,
      p10, p90 and the most recent run. Read-only.

  python3 analyze.py disjoint <dir_with_junit-*_subdirs>
      proves the shards of one set are pairwise disjoint and their union has no duplicates, from
      each job's junit-keys.txt.gz.
"""

# ruff: noqa: E501

from __future__ import annotations

import collections
import datetime as dt
import gzip
import json
import statistics
import subprocess
import sys
from pathlib import Path

REPO = "beadhive/beadhive"


def ts(value: str | None) -> float | None:
    if not value:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def span(step: dict) -> float:
    start, end = ts(step.get("started_at")), ts(step.get("completed_at"))
    return round(end - start, 1) if start is not None and end is not None else 0.0


def classify(name: str) -> str:
    lowered = name.lower()
    if lowered.startswith("post ") or lowered in {"complete job", "set up job"}:
        return "runner" if lowered in {"set up job", "complete job"} else "post"
    if "checkout" in lowered:
        return "checkout"
    if "actions/cache/restore" in lowered or lowered.startswith("run actions/cache/restore"):
        return "restore"
    if "actions/cache/save" in lowered:
        return "save"
    if "upload-artifact" in lowered:
        return "upload"
    if lowered.startswith("install pinned toolchain"):
        return "setup"
    if lowered.startswith("uv sync"):
        return "uv_sync"
    if lowered.startswith("enable the fence"):
        return "fence"
    if lowered.startswith("prepare"):
        return "prepare"
    if lowered.startswith("run "):
        return "test"
    return "other"


def slug(job_name: str) -> str:
    """The matrix slug (the verdict's label) for a job name: plan.py's label -> slug rule."""
    key, _, rest = job_name.partition(" ")
    if rest == "collect":
        return f"{key}-collect"
    if "/" in rest:
        group, _, shards = rest.partition("/")
        return f"{key}-s{group}of{shards}"
    return key


def gh_jobs(run_id: str) -> list[dict]:
    out = subprocess.run(
        [
            "gh",
            "api",
            "--paginate",
            f"repos/{REPO}/actions/runs/{run_id}/jobs?per_page=100",
            "--jq",
            ".jobs[]",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def gh_run(run_id: str) -> dict:
    out = subprocess.run(
        ["gh", "api", f"repos/{REPO}/actions/runs/{run_id}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)


def remote(out: Path, pairs: list[str]) -> None:
    result = {"runs": []}
    for pair in pairs:
        run_id, _, vdir = pair.partition("=")
        run = gh_run(run_id)
        verdicts = {}
        for path in Path(vdir).glob("*/verdict.json"):
            v = json.loads(path.read_text())
            verdicts[v.get("label") or v["key"]] = v
        jobs = []
        for job in gh_jobs(run_id):
            phases = collections.Counter()
            for step in job.get("steps", []):
                phases[classify(step["name"])] += span(step)
            v = verdicts.get(slug(job["name"]))
            jobs.append(
                {
                    "name": job["name"],
                    "conclusion": job["conclusion"],
                    "runner": job.get("runner_name"),
                    "created": job.get("created_at"),
                    "queue_s": round(
                        (ts(job.get("started_at")) or 0) - (ts(job.get("created_at")) or 0), 1
                    ),
                    "job_s": round(
                        (ts(job.get("completed_at")) or 0) - (ts(job.get("started_at")) or 0), 1
                    ),
                    "phases": dict(phases),
                    "verdict": None
                    if v is None
                    else {
                        "result": v["result"],
                        "rc": v["rc"],
                        "wall_s": v["wall_s"],
                        "cache": v["cache"],
                        "setup": v["setup"],
                        "cpu": v["runner"]["cpu"],
                        "image": v["runner"]["image"],
                        "fence": v["fence"]["state"],
                        "cmd_hash": v["cmd_hash"],
                        "tree": v["tree"],
                        "junit": {
                            k: v["junit"].get(k)
                            for k in ("tests", "passed", "failed", "errors", "skipped")
                        },
                        "sub_runs": v["junit"]["sub_runs"],
                        "collected": v.get("collected"),
                        "split": v.get("split"),
                        "shard": v["shard"],
                        "key": v["key"],
                        "mode": v["mode"],
                    },
                }
            )
        created, updated = ts(run["created_at"]), ts(run["updated_at"])
        recon = reconcile([j["verdict"] for j in jobs if j["verdict"]])
        result["runs"].append(
            {
                "id": run_id,
                "event": run["event"],
                "name": run["display_title"],
                "conclusion": run["conclusion"],
                "created": run["created_at"],
                "run_started": run.get("run_started_at"),
                "updated": run["updated_at"],
                "span_s": round((updated or 0) - (created or 0), 1),
                "jobs": jobs,
                "reconciliation": recon,
            }
        )
    out.write_text(json.dumps(result, indent=1, sort_keys=True))
    for run in result["runs"]:
        print(
            f"run {run['id']} {run['event']} {run['name']} {run['conclusion']} span {run['span_s']} s"
        )
        for job in sorted(run["jobs"], key=lambda j: j["name"]):
            v = job["verdict"] or {}
            p = job["phases"]
            print(
                f"  {job['name']:24} {job['conclusion'] or '-':9} q={job['queue_s']:>6} job={job['job_s']:>7} "
                f"co={p.get('checkout', 0):>5} rs={p.get('restore', 0):>5} setup={p.get('setup', 0):>6} uv={p.get('uv_sync', 0):>5} "
                f"fence={p.get('fence', 0):>5} sv={p.get('save', 0):>5} test={p.get('test', 0):>7} up={p.get('upload', 0):>5} "
                f"post={p.get('post', 0) + p.get('runner', 0):>5} wall={v.get('wall_s', '-')} {v.get('result', '-')} "
                f"cache={v.get('cache')} tests={(v.get('junit') or {}).get('tests')}"
            )
        for line in run["reconciliation"]:
            print("  RECON", json.dumps(line, sort_keys=True))


def reconcile(verdicts: list[dict]) -> list[dict]:
    collect = {v["key"]: v["collected"] for v in verdicts if v["mode"] == "collect"}
    sets = collections.defaultdict(list)
    for v in verdicts:
        if v["mode"] == "run" and v["shard"]["of"] > 1:
            sets[(v["key"], v["shard"]["of"])].append(v)
    lines = []
    for (key, n), members in sorted(sets.items()):
        groups = sorted(m["shard"]["group"] for m in members)
        counts = {m["shard"]["group"]: m["junit"]["tests"] for m in members}
        total = sum(counts.values())
        selected = (collect.get(key) or {}).get("selected")
        vacuous = [
            m["shard"]["group"]
            for m in members
            if any(r["vacuous"] for r in m["sub_runs"]) or not m["sub_runs"]
        ]
        lines.append(
            {
                "key": key,
                "shards": n,
                "groups_seen": groups,
                "complete": groups == list(range(1, n + 1)),
                "per_shard_tests": counts,
                "sum": total,
                "collected_selected": selected,
                "reconciles": selected is not None
                and total == selected
                and groups == list(range(1, n + 1)),
                "vacuous_shards": vacuous,
                "walls": {m["shard"]["group"]: m["wall_s"] for m in members},
                "max_wall": max(m["wall_s"] for m in members),
                "estimated": {
                    m["shard"]["group"]: (m["split"] or [{}])[0].get("estimated_s") for m in members
                },
            }
        )
    return lines


def local(out: Path, git_dir: str, since: str | None) -> None:
    walls = collections.defaultdict(list)
    for path in Path(git_dir, "bh", "validation", "runs").glob("*/manifest.json"):
        try:
            m = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        cmd = m.get("command") or ""
        if (
            not cmd.startswith("just attest-")
            or m.get("exit_code") != 0
            or m.get("verdict") != "green"
        ):
            continue
        start, end = ts(m.get("started_at")), ts(m.get("finished_at"))
        if start is None or end is None or (since and m["started_at"] < since):
            continue
        walls[cmd.removeprefix("just attest-")].append(
            (
                m["started_at"],
                round(end - start, 1),
                m.get("command_hash"),
                ((m.get("summary") or {}).get("counts") or {}).get("tests"),
            )
        )
    result = {}
    for key, rows in sorted(walls.items()):
        values = sorted(r[1] for r in rows)
        deciles = statistics.quantiles(values, n=10) if len(values) >= 2 else [values[0]] * 9
        latest = max(rows)
        result[key] = {
            "n": len(values),
            "median": round(statistics.median(values), 1),
            "p10": round(deciles[0], 1),
            "p90": round(deciles[-1], 1),
            "latest": {"started": latest[0], "wall_s": latest[1], "tests": latest[3]},
            "cmd_hash": rows[0][2],
        }
        print(
            f"{key:24} n={len(values):5} median={result[key]['median']:>8} p10={result[key]['p10']:>8} p90={result[key]['p90']:>8} latest={latest[1]} ({latest[0][:16]}, tests={latest[3]}) hash={rows[0][2]}"
        )
    out.write_text(json.dumps(result, indent=1, sort_keys=True))


def disjoint(root: Path) -> None:
    seen: dict[str, str] = {}
    dupes = 0
    for path in sorted(root.glob("*/junit-keys.txt.gz")):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            keys = [line for line in fh.read().splitlines() if line]
        for key in keys:
            if key in seen:
                dupes += 1
            seen[key] = path.parent.name
        print(f"{path.parent.name}: {len(keys)} cases")
    print(f"union {len(seen)} distinct cases; {dupes} duplicate(s) across shards")


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "remote":
        remote(Path(sys.argv[2]), sys.argv[3:])
    elif mode == "local":
        local(Path(sys.argv[2]), sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None)
    elif mode == "disjoint":
        disjoint(Path(sys.argv[2]))
    else:
        raise SystemExit(__doc__)
