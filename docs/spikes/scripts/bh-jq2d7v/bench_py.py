"""bh-jq2d7v: parity checks and latency of bh-plugin/1 against today's in-process calls, from the
Python host (the M1–M4 shape). Run with the repo's venv python:

    .venv/bin/python docs/spikes/scripts/bh-jq2d7v/bench_py.py [--quick] [--out FILE]

Prints one JSON document (and writes it with --out). Scratch git repos go under $TMPDIR.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE))

from host_py import (  # noqa: E402
    PluginProcess,
    ProcessManifestSource,
    RemoteSourceReader,
    python_plugin,
    remote_worktree_manager_binding,
)
from plugin_worktree_native import run_git  # noqa: E402

from beadhive.kernel.plugins import (  # noqa: E402
    BEADHIVE_COMPATIBILITY_VERSION,
    PLUGIN_KERNEL_VERSION,
    builtin_manifest_source,
    discover_plugins,
)
from beadhive_plugins import bind_application_port  # noqa: E402
from beadhive_plugins.worktree_slots import WORKTREE_MANAGER  # noqa: E402
from beadhive_worktrees.adapters.native_git import NativeGitWorktreeManager  # noqa: E402
from beadhive_worktrees.contracts.ports import WORKTREE_MANAGER_KEY  # noqa: E402
from beadhive_worktrees.domain import (  # noqa: E402
    WorktreeHandle,
    WorktreeManagerError,
    WorktreeSpec,
)
from beadlog_sources.evidence import Artifact  # noqa: E402
from beadlog_sources.readers import ReadRequest, discover_readers, load_reader  # noqa: E402

WT = python_plugin("plugin_worktree_native.py", "spike-worktree-native.json")
RD = python_plugin("plugin_beadlog_readers.py", "spike-beadlog-readers.json")


def stats(samples_ns: list[int]) -> dict[str, float]:
    ms = sorted(s / 1e6 for s in samples_ns)

    def pct(q: float) -> float:
        return round(ms[min(len(ms) - 1, int(round(q * (len(ms) - 1))))], 4)

    return {"n": len(ms), "p50_ms": pct(0.5), "p95_ms": pct(0.95), "min_ms": round(ms[0], 4)}


def scratch_repo(root: Path) -> Path:
    main = root / "main"
    main.mkdir()
    for argv in (
        ["git", "init", "-q", "-b", "main", str(main)],
        [
            "git",
            "-C",
            str(main),
            "-c",
            "user.name=s",
            "-c",
            "user.email=s@x",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
        ],
    ):
        subprocess.run(argv, check=True)
    return main


def git_version() -> str:
    out = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout
    return out.split()[2].split(".windows")[0]


def parity(main: Path, tmp: Path) -> dict[str, object]:
    """Discovery and binding through the real kernel; same results and errors as in-process."""

    discovery = discover_plugins(
        [builtin_manifest_source(), ProcessManifestSource([WT, RD])],
        config={"allow_external_entry_points": True},
        beadhive_version=BEADHIVE_COMPATIBILITY_VERSION,
        kernel_version=PLUGIN_KERNEL_VERSION,
        host_executables={"git": git_version()},
    )
    owner = discovery.owner_of(WORKTREE_MANAGER)
    plugin = PluginProcess(WT)
    init = plugin.start()
    port = bind_application_port(
        WORKTREE_MANAGER_KEY, discovery, [remote_worktree_manager_binding(owner, plugin)]
    )
    local = NativeGitWorktreeManager(run_git)
    out: dict[str, object] = {
        "discovery_errors": [d.render() for d in discovery.errors],
        "selected_owner": owner,
        "bound_type": type(port).__name__,
        "attributes_equal": (port.binds, port.remove_releases_bindings)
        == (local.binds, local.remove_releases_bindings),
        "initialize": init,
    }
    # Same spec through both, then the same failing spec (branch already exists) through both.
    results = {}
    for name, mgr in (("local", local), ("remote", port)):
        spec = WorktreeSpec(main, f"b-{name}", tmp / f"wt-{name}", "main", f"id-{name}")
        handle = mgr.create(spec)
        removed = mgr.remove(handle, False)
        try:
            mgr.create(WorktreeSpec(main, "main", tmp / f"bad-{name}", "", ""))
            err = None
        except WorktreeManagerError as exc:
            err = (type(exc).__name__, exc.returncode, str(exc.path).replace(name, "X"))
        results[name] = {
            "handle_is_spec_handle": handle == WorktreeHandle.of(spec),
            "removed_handle_equal": removed.handle == handle and removed.gaps == (),
            "error": err,
        }
    out["results"] = {k: {x: y for x, y in v.items() if x != "error"} for k, v in results.items()}
    out["error_local"] = results["local"]["error"]
    out["error_remote"] = results["remote"]["error"]
    out["error_identity_equal"] = results["local"]["error"] == results["remote"]["error"]
    out["lifecycle_deliver"] = plugin.request(
        "lifecycle/deliver",
        {
            "subscription_id": "spike-worktree-native.note-created",
            "event": "worktree.created",
            "context": {"hive_id": "h", "worktree_id": "w", "correlation_id": "c"},
        },
    )
    out["exit_code"] = plugin.close()
    return out


def bench_ping(n: int) -> dict[str, object]:
    plugin = PluginProcess(WT)
    plugin.start()
    small = []
    for _ in range(n):
        t = time.perf_counter_ns()
        plugin.request("ping", {})
        small.append(time.perf_counter_ns() - t)
    blob = {"blob": "x" * 65536}
    big = []
    for _ in range(max(50, n // 10)):
        t = time.perf_counter_ns()
        plugin.request("ping", blob)
        big.append(time.perf_counter_ns() - t)
    plugin.close()

    def noop(x):
        return x

    inproc = []
    for _ in range(n):
        t = time.perf_counter_ns()
        noop({})
        inproc.append(time.perf_counter_ns() - t)
    return {
        "inprocess_noop_call": stats(inproc),
        "oop_ping_empty": stats(small),
        "oop_ping_64KiB": stats(big),
    }


def bench_worktree_cycle(main: Path, tmp: Path, n: int) -> dict[str, object]:
    """create + remove of a real linked worktree, interleaved local/remote each round."""

    plugin = PluginProcess(WT)
    plugin.start()
    from host_py import RemoteWorktreeManager

    remote = RemoteWorktreeManager(plugin)
    local = NativeGitWorktreeManager(run_git)
    samples: dict[str, list[int]] = {"local": [], "remote": []}
    for i in range(n):
        for name, mgr in (("local", local), ("remote", remote)):
            spec = WorktreeSpec(main, f"c-{name}-{i}", tmp / f"c-{name}-{i}", "main", "")
            t = time.perf_counter_ns()
            mgr.remove(mgr.create(spec), False)
            samples[name].append(time.perf_counter_ns() - t)
    plugin.close()
    loc, rem = stats(samples["local"]), stats(samples["remote"])
    return {
        "inprocess_create_remove": loc,
        "oop_create_remove": rem,
        "added_p50_ms_per_cycle_2_calls": round(rem["p50_ms"] - loc["p50_ms"], 3),
    }


def bench_spawn(n: int) -> dict[str, object]:
    out = {}
    for label, inst in (("worktree_plugin", WT), ("readers_plugin", RD)):
        samples = []
        for _ in range(n):
            t = time.perf_counter_ns()
            plugin = PluginProcess(inst)
            plugin.start()
            samples.append(time.perf_counter_ns() - t)
            plugin.close()
        out[f"spawn_initialize_{label}"] = stats(samples)
    samples = []
    for _ in range(n):  # the interpreter floor: python -c pass
        t = time.perf_counter_ns()
        subprocess.run([sys.executable, "-c", "pass"], check=True)
        samples.append(time.perf_counter_ns() - t)
    out["python_c_pass"] = stats(samples)
    return out


def bench_reader(name: str, rounds: int) -> dict[str, object]:
    options = {"namespaces": "bh,hq"}
    request = ReadRequest(REPO, options)
    local_reader = load_reader(discover_readers()[name])
    plugin = PluginProcess(RD)
    plugin.start()
    remote_reader = RemoteSourceReader(plugin, name)
    loc, rem = [], []
    local_json = remote_json = None
    for _ in range(rounds):
        t = time.perf_counter_ns()
        la = list(local_reader.read(request))
        loc.append(time.perf_counter_ns() - t)
        t = time.perf_counter_ns()
        ra = list(remote_reader.read(request))
        rem.append(time.perf_counter_ns() - t)
        local_json = [a.to_json() for a in la]
        remote_json = [a.to_json() for a in ra]
    hdr_equal = remote_reader.header_options(options) == local_reader.header_options(options)
    plugin.close()
    wire = sum(len(json.dumps(x, separators=(",", ":"))) for x in remote_json)
    a, b = stats(loc), stats(rem)
    # The codec alone, in one process: what any boundary that copies records must pay in Python
    # (encode on the plugin side, decode + id re-verification on the host side).
    t = time.perf_counter_ns()
    lines = [json.dumps(a.to_json(), separators=(",", ":")) for a in la]
    encode_ms = (time.perf_counter_ns() - t) / 1e6
    t = time.perf_counter_ns()
    for line in lines:
        Artifact.from_json(json.loads(line))
    decode_ms = (time.perf_counter_ns() - t) / 1e6
    return {
        "codec_encode_ms": round(encode_ms, 1),
        "codec_decode_verify_ms": round(decode_ms, 1),
        "artifacts": len(local_json),
        "wire_bytes": wire,
        "artifacts_equal": local_json == remote_json,
        "header_options_equal": hdr_equal,
        "inprocess_read": a,
        "oop_read": b,
        "added_p50_ms": round(b["p50_ms"] - a["p50_ms"], 2),
        "added_us_per_artifact": round((b["p50_ms"] - a["p50_ms"]) * 1000 / len(local_json), 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args()
    q = args.quick
    result: dict[str, object] = {
        "load_start": os.getloadavg(),
        "python": sys.version.split()[0],
        "host": "python (today's payload shape)",
    }
    with tempfile.TemporaryDirectory(prefix="bh-jq2d7v-") as d:
        tmp = Path(d)
        main_repo = scratch_repo(tmp)
        result["parity"] = parity(main_repo, tmp)
        result["ping"] = bench_ping(200 if q else 5000)
        result["worktree"] = bench_worktree_cycle(main_repo, tmp, 10 if q else 100)
        result["spawn"] = bench_spawn(5 if q else 30)
        result["reader_docs"] = bench_reader("docs", 2 if q else 7)
        result["reader_git"] = bench_reader("git", 1 if q else 5)
    result["load_end"] = os.getloadavg()
    text = json.dumps(result, indent=1, default=str)
    if args.out:
        Path(args.out).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
