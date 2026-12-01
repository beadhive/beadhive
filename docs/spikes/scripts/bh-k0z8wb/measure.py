#!/usr/bin/env python3
"""Measure what a Cargo workspace costs the gate: cold/warm/cross-worktree, with/without sccache.

Run on the factory with a prepared scratch directory (see the spike doc, Method):

    measure.py SCRATCH SUITE [--heavy]

SUITE is one of: baseline, sccache, gate, probe, disk. Results are appended as JSON lines to
SCRATCH/results-<suite>.jsonl and echoed as Markdown rows. Nothing here writes into the repo.
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

WT_ROOT = Path("/home/bees/.beadhive/worktrees")  # on /data, not tmpfs (/tmp is RAM)
JOBS = "4"


def tool_env(
    scratch: Path, *, sccache: bool, extra: dict[str, str] | None = None
) -> dict[str, str]:
    env = dict(os.environ)
    cargo_deny = next((scratch / "mise/installs").glob("aqua-*cargo-deny/latest/*/cargo-deny"))
    env.update(
        RUSTUP_HOME=str(scratch / "rustup"),
        CARGO_HOME=str(scratch / "cargo"),
        CARGO_BUILD_JOBS=JOBS,
        PATH=f"{scratch / 'cargo/bin'}:{cargo_deny.parent}:{env['PATH']}",
        SCCACHE_SERVER_PORT="4999",
        SCCACHE_DIR=str(scratch / "sccache-cache"),
        MISE_DATA_DIR=str(scratch / "mise"),
        MISE_CACHE_DIR=str(scratch / "mise-cache"),
    )
    # The justfile resolves sccache from PATH, then `mise which sccache` (the verify-checkout
    # case). Point mise at the scratch config only when sccache is wanted.
    if sccache:
        env["MISE_CONFIG_DIR"] = str(scratch / "mise-cfg")
    else:
        # The checkout's own .mise.toml pins sccache, so `mise which` would still find it through
        # the data dir. An empty data dir is what "mise has not installed it" looks like.
        env["MISE_CONFIG_DIR"] = str(scratch / "mise-cfg-empty")
        env["MISE_DATA_DIR"] = str(scratch / "mise-empty")
        (scratch / "mise-cfg-empty").mkdir(exist_ok=True)
        (scratch / "mise-empty").mkdir(exist_ok=True)
    for key in ("RUSTC_WRAPPER", "SCCACHE_BASEDIRS", "CARGO_INCREMENTAL"):
        env.pop(key, None)
    env.update(extra or {})
    return env


def sccache_bin(scratch: Path) -> str:
    return str(next((scratch / "mise/installs/sccache").glob("*/*/sccache")))


def timed(cmd: list[str], cwd: Path, env: dict[str, str]) -> dict[str, object]:
    """Run cmd, return wall seconds, exit code and the peak RSS of its largest descendant."""
    code = (
        "import resource,subprocess,sys,json;"
        "p=subprocess.run(sys.argv[1:]);"
        "print(json.dumps({'rc':p.returncode,'rss_kb':resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss}));"
        "sys.exit(0)"
    )
    start = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code, *cmd],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    wall = time.perf_counter() - start
    info = json.loads(proc.stdout.strip().splitlines()[-1])
    return {"wall_s": round(wall, 2), "rc": info["rc"], "peak_rss_mb": round(info["rss_kb"] / 1024)}


def dir_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def mb(n: int) -> float:
    return round(n / 1e6, 1)


def sccache_stats(scratch: Path, env: dict[str, str]) -> dict[str, object]:
    out = subprocess.run(
        [sccache_bin(scratch), "--show-stats", "--stats-format", "json"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    stats = json.loads(out.stdout)["stats"] if out.stdout.strip() else {}
    hits = sum(stats.get("cache_hits", {}).get("counts", {}).values())
    misses = sum(stats.get("cache_misses", {}).get("counts", {}).values())
    return {
        "requests": stats.get("compile_requests"),
        "executed": stats.get("requests_executed"),
        "hits": hits,
        "misses": misses,
        "not_cacheable": stats.get("requests_not_cacheable"),
        "hit_rate_of_cacheable": round(100 * hits / (hits + misses), 1) if hits + misses else None,
        "non_cacheable_reasons": stats.get("not_cached", {}),
    }


def sccache_reset(scratch: Path, env: dict[str, str], *, wipe: bool) -> None:
    binary = sccache_bin(scratch)
    subprocess.run([binary, "--stop-server"], env=env, capture_output=True, check=False)
    if wipe:
        shutil.rmtree(scratch / "sccache-cache", ignore_errors=True)
    subprocess.run([binary, "--start-server"], env=env, capture_output=True, check=False)
    subprocess.run([binary, "--zero-stats"], env=env, capture_output=True, check=False)


def fresh_copy(src: Path, dest: Path) -> Path:
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("target"))
    # A git checkout stamps every file with "now"; copytree keeps the old mtimes, which would let
    # cargo call a second worktree's sources fresh against a shared target dir.
    now = time.time()
    for root, dirs, files in os.walk(dest):
        for name in (*dirs, *files):
            os.utime(os.path.join(root, name), (now, now))
    return dest


def touch_tree(root: Path) -> None:
    """Re-stamp every source with "now", as a fresh git checkout of the same commit would."""
    now = time.time()
    for base, dirs, files in os.walk(root):
        if "target" in Path(base).relative_to(root).parts[:1]:
            continue
        for name in (*dirs, *files):
            os.utime(os.path.join(base, name), (now, now))


def leaf_edit(root: Path) -> None:
    lib = root / "crates/bh-wire/src/lib.rs"
    lib.write_text(lib.read_text() + "\n// edit\n", encoding="utf-8")


def emit(suite: str, scratch: Path, row: dict[str, object]) -> None:
    print(json.dumps(row))
    with (scratch / f"results-{suite}.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


def just(recipe: str, root: Path, env: dict[str, str]) -> dict[str, object]:
    return timed(["just", recipe], root, env)


def suite_baseline(scratch: Path, template: Path, label: str) -> None:
    """No sccache: cold, warm no-op, leaf edit, and a second worktree (nothing shared)."""
    env = tool_env(scratch, sccache=False)
    a = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-aaaa1")
    b = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-bbbb22-longer-name")
    for case, root, prep in (
        ("nosccache cold (worktree A)", a, None),
        ("nosccache warm, no change (A)", a, None),
        ("nosccache leaf edit (A)", a, leaf_edit),
        ("nosccache cold, second worktree B", b, None),
    ):
        if prep:
            prep(root)
        row = {
            "label": label,
            "case": case,
            **just("rust-test", root, env),
            "target_mb": mb(dir_bytes(root / "target")),
        }
        emit("baseline", scratch, row)
    shutil.rmtree(a, ignore_errors=True)
    shutil.rmtree(b, ignore_errors=True)


def suite_sccache(scratch: Path, template: Path, label: str) -> None:
    """With sccache via the justfile wiring: cold, wiped-target warm, cross-worktree, leaf edit."""
    env = tool_env(scratch, sccache=True)
    a = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-aaaa1")
    b = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-bbbb22-longer-name")
    sccache_reset(scratch, env, wipe=True)

    def step(case: str, root: Path) -> None:
        sccache_reset(scratch, env, wipe=False)  # zero stats, keep cache
        row = {"label": label, "case": case, **just("rust-test", root, env)}
        row["target_mb"] = mb(dir_bytes(root / "target"))
        row["cache_mb"] = mb(dir_bytes(scratch / "sccache-cache"))
        row["sccache"] = sccache_stats(scratch, env)
        emit("sccache", scratch, row)

    step("sccache cold cache, cold target (A)", a)
    shutil.rmtree(a / "target")
    step("sccache warm cache, target wiped (A, fresh verify checkout)", a)
    step("sccache warm, no change (A)", a)
    leaf_edit(a)
    step("sccache leaf edit (A)", a)
    step("sccache warm cache, other worktree B (basedirs on)", b)
    shutil.rmtree(a, ignore_errors=True)
    shutil.rmtree(b, ignore_errors=True)


def suite_basedirs(scratch: Path, template: Path, label: str) -> None:
    """Cross-worktree hit rate per cache-key variant, via cargo directly.

    BASEDIRS: ``none`` unset; ``logical`` the path as just sees it (keeps the /home/bees symlink);
    ``canonical`` the resolved path rustc reports (/data/bees/...). The extra variants change what
    leaks the checkout root into rustc output: ``debug0`` drops debuginfo, ``remap`` rewrites the
    root with --remap-path-prefix.
    """
    wrapper = sccache_bin(scratch)
    a = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-aaaa1")
    b = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-bbbb22-longer-name")
    variants = {
        "basedirs none": lambda root: {},
        "basedirs logical": lambda root: {"SCCACHE_BASEDIRS": str(root)},
        "basedirs canonical": lambda root: {"SCCACHE_BASEDIRS": str(root.resolve())},
        "canonical + debug=0": lambda root: {
            "SCCACHE_BASEDIRS": str(root.resolve()),
            "CARGO_PROFILE_DEV_DEBUG": "0",
        },
        "canonical + debug=line-tables-only": lambda root: {
            "SCCACHE_BASEDIRS": str(root.resolve()),
            "CARGO_PROFILE_DEV_DEBUG": "line-tables-only",
        },
        "same target path, basedirs none": lambda root: {"CARGO_TARGET_DIR": str(scratch / "tt")},
        "same target path, basedirs canonical": lambda root: {
            "SCCACHE_BASEDIRS": str(root.resolve()),
            "CARGO_TARGET_DIR": str(scratch / "tt"),
        },
        "canonical + remap-path-prefix": lambda root: {
            "SCCACHE_BASEDIRS": str(root.resolve()),
            "RUSTFLAGS": f"--remap-path-prefix={root.resolve()}=/bh",
        },
    }
    for mode, extra in variants.items():
        base_env = tool_env(
            scratch,
            sccache=False,
            extra={"RUSTC_WRAPPER": wrapper, "CARGO_INCREMENTAL": "0", "SCCACHE_CACHE_SIZE": "30G"},
        )
        sccache_reset(scratch, base_env, wipe=True)
        for name, root in (("A (cold cache)", a), ("B (other worktree)", b)):
            shutil.rmtree(root / "target", ignore_errors=True)
            shutil.rmtree(scratch / "tt", ignore_errors=True)
            env = {**base_env, **extra(root)}
            sccache_reset(scratch, env, wipe=False)
            row = {
                "label": label,
                "mode": mode,
                "case": name,
                **timed(["cargo", "test", "--workspace"], root, env),
            }
            row["target_mb"] = mb(dir_bytes(Path(env.get("CARGO_TARGET_DIR", root / "target"))))
            row["sccache"] = sccache_stats(scratch, env)
            emit("basedirs", scratch, row)
    shutil.rmtree(a, ignore_errors=True)
    shutil.rmtree(b, ignore_errors=True)


def suite_sharedtarget(scratch: Path, template: Path, label: str) -> None:
    """Alternative: one CARGO_TARGET_DIR at a fixed path for the gate, no sccache."""
    shared = scratch / "tt"
    shutil.rmtree(shared, ignore_errors=True)
    env = tool_env(scratch, sccache=False, extra={"CARGO_TARGET_DIR": str(shared)})
    a = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-aaaa1")
    b = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-bbbb22-longer-name")
    for case, root, prep in (
        ("shared target, worktree A cold", a, None),
        ("shared target, worktree B (different source path, same target)", b, touch_tree),
        ("shared target, B leaf edit", b, leaf_edit),
        ("shared target, A again after B's edit", a, touch_tree),
    ):
        if prep:
            prep(root)
        row = {
            "label": label,
            "case": case,
            **just("rust-test", root, env),
            "target_mb": mb(dir_bytes(shared)),
        }
        emit("sharedtarget", scratch, row)
    shutil.rmtree(a, ignore_errors=True)
    shutil.rmtree(b, ignore_errors=True)
    shutil.rmtree(shared, ignore_errors=True)


GATE_STEPS = ("rust-fmt-check", "rust-lint", "rust-test", "rust-deny")


def gate_row(scratch: Path, root: Path, env: dict[str, str], label: str, state: str) -> None:
    for recipe in GATE_STEPS:
        row = {"label": label, "state": state, "recipe": recipe, **just(recipe, root, env)}
        emit("gate", scratch, row)
    emit(
        "gate",
        scratch,
        {
            "label": label,
            "state": state,
            "recipe": "(target size)",
            "target_mb": mb(dir_bytes(root / "target")),
        },
    )


def suite_gate(scratch: Path, template: Path, label: str) -> None:
    """Per-recipe cost for a Rust-touching change in each cache state."""
    base = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-gate1")
    env_no = tool_env(scratch, sccache=False)
    env_sc = tool_env(scratch, sccache=True)
    # 1. without sccache
    gate_row(scratch, base, env_no, label, "nosccache cold target")
    gate_row(scratch, base, env_no, label, "nosccache warm target, no change")
    leaf_edit(base)
    gate_row(scratch, base, env_no, label, "nosccache warm target, leaf edit")
    # 2. with sccache
    shutil.rmtree(base / "target")
    sccache_reset(scratch, env_sc, wipe=True)
    gate_row(scratch, base, env_sc, label, "sccache cold cache, cold target")
    shutil.rmtree(base / "target")
    gate_row(scratch, base, env_sc, label, "sccache warm cache, wiped target (verify checkout)")
    gate_row(scratch, base, env_sc, label, "sccache warm target, no change")
    leaf_edit(base)
    gate_row(scratch, base, env_sc, label, "sccache warm target, leaf edit")
    emit("gate", scratch, {"label": label, "sccache_final": sccache_stats(scratch, env_sc)})
    shutil.rmtree(base, ignore_errors=True)


def suite_probe(scratch: Path, template: Path, label: str) -> None:
    """What the eager justfile backtick costs a Python-only `just` call, vs no wiring."""
    env = tool_env(scratch, sccache=False)
    root = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-probe")
    plain = root / "plain"
    plain.mkdir()
    (plain / "justfile").write_text("noop:\n    @true\n", encoding="utf-8")
    wired = root / "wired"
    wired.mkdir()
    text = (root / "justfile").read_text(encoding="utf-8")
    (wired / "justfile").write_text(text + "\nnoop:\n    @true\n", encoding="utf-8")

    def median_ms(cwd: Path, n: int = 30) -> float:
        samples = []
        for _ in range(n):
            start = time.perf_counter()
            subprocess.run(["just", "noop"], cwd=cwd, env=env, capture_output=True, check=False)
            samples.append((time.perf_counter() - start) * 1000)
        return round(statistics.median(samples), 1)

    emit("probe", scratch, {"case": "just noop, no wiring", "median_ms": median_ms(plain)})
    emit(
        "probe",
        scratch,
        {"case": "just noop, justfile with sccache backtick wiring", "median_ms": median_ms(wired)},
    )
    shutil.rmtree(root, ignore_errors=True)


def suite_disk(scratch: Path, template: Path, label: str) -> None:
    """target/ composition after a gate run, with and without incremental, plus release."""
    root = fresh_copy(template, WT_ROOT / "spike-k0z8wb-xwt" / "bh-disk1")
    env = tool_env(scratch, sccache=False)
    just("rust-lint", root, env)
    just("rust-test", root, env)
    emit(
        "disk",
        scratch,
        {
            "label": label,
            "case": "lint + test, incremental on",
            "target_mb": mb(dir_bytes(root / "target")),
            "debug_deps_mb": mb(dir_bytes(root / "target/debug/deps")),
            "debug_incremental_mb": mb(dir_bytes(root / "target/debug/incremental")),
            "debug_build_mb": mb(dir_bytes(root / "target/debug/build")),
        },
    )
    shutil.rmtree(root / "target")
    env2 = tool_env(scratch, sccache=False, extra={"CARGO_INCREMENTAL": "0"})
    just("rust-lint", root, env2)
    just("rust-test", root, env2)
    emit(
        "disk",
        scratch,
        {
            "label": label,
            "case": "lint + test, CARGO_INCREMENTAL=0",
            "target_mb": mb(dir_bytes(root / "target")),
            "debug_deps_mb": mb(dir_bytes(root / "target/debug/deps")),
        },
    )
    timed(["cargo", "build", "--release", "--workspace"], root, env2)
    emit(
        "disk",
        scratch,
        {
            "label": label,
            "case": "plus cargo build --release",
            "target_mb": mb(dir_bytes(root / "target")),
            "release_mb": mb(dir_bytes(root / "target/release")),
        },
    )
    shutil.rmtree(root, ignore_errors=True)


SUITES = {
    "baseline": suite_baseline,
    "sccache": suite_sccache,
    "basedirs": suite_basedirs,
    "sharedtarget": suite_sharedtarget,
    "gate": suite_gate,
    "probe": suite_probe,
    "disk": suite_disk,
}


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in SUITES:
        print(__doc__, file=sys.stderr)
        return 2
    scratch = Path(argv[0])
    template = scratch / ("ws-heavy" if "--heavy" in argv else "ws-base")
    load = os.getloadavg()[0]
    print(
        f"# load average {load:.1f}; scratch {scratch}; template {template.name}", file=sys.stderr
    )
    SUITES[argv[1]](scratch, template, template.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
