"""G1 perf case (bh-knk293, ADR G1/A12): warm shim overhead over running the payload directly.

``@pytest.mark.perf``: deselected from every gate lane, run on a quiet host with
``BH_PERF_TESTS=1`` (or ``-m perf``); see ``tests/harness/perf_marker.py``. Nothing here asserts
timing outside that suite, and no unit test does.

It measures the Rust ``bh`` in BOTH channels against the payload's own interpreter in the same
environment, ``<env>/bin/python -P -m beadhive --version`` (what the shim execs):

* wheel: the platform wheel installed into a scratch ``uv tool`` directory;
* standalone: the same Rust binary copied outside any environment, with a warm
  ``$BH_HOME/payload/<version>`` installed once from the pure wheel (UV_FIND_LINKS).

Shim and direct runs are interleaved (so host drift hits both), after a warmup. The overhead is
``p50(shim) - p50(direct)`` and must stay at or below :data:`BUDGET_MS` (G1, about 20 ms).

Inputs come from ``just perf-g1`` (which builds the wheels), as the environment variables
``BH_G1_WHEELS`` (a directory holding the pure and the platform wheel) and ``BH_G1_SCRATCH`` (a new
or empty directory on disk, never tmpfs). Without them the case skips. Every child gets a
CONSTRUCTED environment with a scratch HOME, BH_HOME and uv cache; the real uv tool directory and
cache are never touched.
``BH_G1_UV_CACHE`` (an optional pre-warmed uv cache, then used offline), ``BH_G1_RUNS`` (default
30) and ``BH_G1_REPORT`` (a path for a JSON report) tune it.
"""

from __future__ import annotations

import json
import os
import pwd
import shutil
import statistics
import subprocess
import time
import zipfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.perf

BUDGET_MS = 20.0
WARMUP = 5


def _percentile(sorted_ms: list[float], q: float) -> float:
    index = min(len(sorted_ms) - 1, max(0, round(q * (len(sorted_ms) - 1))))
    return sorted_ms[index]


def _run(argv: list[str], env: dict[str, str], cwd: Path, timeout: int = 900) -> str:
    out = subprocess.run(
        argv,
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    assert out.returncode == 0, f"{argv}: rc={out.returncode}\n{out.stderr[-2000:]}"
    return out.stdout


def _once(argv: list[str], env: dict[str, str], cwd: Path) -> float:
    start = time.perf_counter_ns()
    subprocess.run(
        argv,
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    return (time.perf_counter_ns() - start) / 1e6


def _compare(
    shim: list[str], direct: list[str], env: dict[str, str], cwd: Path, runs: int
) -> dict[str, float]:
    for _ in range(WARMUP):
        _once(shim, env, cwd)
        _once(direct, env, cwd)
    shim_ms: list[float] = []
    direct_ms: list[float] = []
    for _ in range(runs):
        direct_ms.append(_once(direct, env, cwd))
        shim_ms.append(_once(shim, env, cwd))
    shim_ms.sort()
    direct_ms.sort()
    return {
        "runs": runs,
        "shim_p50_ms": statistics.median(shim_ms),
        "shim_p90_ms": _percentile(shim_ms, 0.9),
        "direct_p50_ms": statistics.median(direct_ms),
        "direct_p90_ms": _percentile(direct_ms, 0.9),
        "overhead_p50_ms": statistics.median(shim_ms) - statistics.median(direct_ms),
        "overhead_p90_ms": _percentile(shim_ms, 0.9) - _percentile(direct_ms, 0.9),
    }


@pytest.fixture(scope="module")
def g1() -> dict:
    wheels_var, scratch_var = os.environ.get("BH_G1_WHEELS"), os.environ.get("BH_G1_SCRATCH")
    if not wheels_var or not scratch_var:
        pytest.skip("set BH_G1_WHEELS and BH_G1_SCRATCH (just perf-g1 builds the wheels)")
    wheels, scratch = Path(wheels_var).resolve(), Path(scratch_var).resolve()
    pure = sorted(wheels.glob("beadhive-*-py3-none-any.whl"))
    platform = [w for w in sorted(wheels.glob("beadhive-*-py3-none-*.whl")) if w not in pure]
    if len(pure) != 1 or len(platform) != 1:
        pytest.fail(f"want one pure and one platform wheel in {wheels}: {pure} {platform}")
    version = pure[0].name.split("-")[1]
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    if scratch.exists() and any(scratch.iterdir()):
        pytest.fail(f"BH_G1_SCRATCH {scratch} is not empty; point it at a new or empty directory")
    scratch.mkdir(parents=True, exist_ok=True)
    # The suite's conftest points HOME at a scratch directory, so ask uv under the account's real
    # home for its managed Pythons, which are only READ (UV_PYTHON_DOWNLOADS=never). The uv cache
    # is never the account's: uv writes to it even offline. It lives under the scratch directory,
    # filled with network access during setup; only the warm runs are timed. BH_G1_UV_CACHE names
    # an optional pre-warmed cache, used as given and then with UV_OFFLINE.
    real = {**os.environ, "HOME": pwd.getpwuid(os.getuid()).pw_dir}
    pythons = _run([uv, "python", "dir"], real, wheels).strip()
    prewarmed = os.environ.get("BH_G1_UV_CACHE")
    cache = str(Path(prewarmed).resolve()) if prewarmed else str(scratch / "uv-cache")
    return {
        "uv": uv,
        "pure": pure[0],
        "platform": platform[0],
        "version": version,
        "scratch": scratch,
        "cache": cache,
        "offline": bool(prewarmed),
        "pythons": pythons,
        "runs": int(os.environ.get("BH_G1_RUNS", "30")),
        "report": {},
    }


def _base_env(root: Path, g1: dict) -> dict[str, str]:
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": f"{root / 'bin'}:{Path(g1['uv']).parent}:/usr/bin:/bin",
        "HOME": str(home),
        "BH_HOME": str(home / ".beadhive"),
        "UV_TOOL_DIR": str(root / "tools"),
        "UV_TOOL_BIN_DIR": str(root / "bin"),
        "UV_CACHE_DIR": g1["cache"],
        "UV_PYTHON_INSTALL_DIR": g1["pythons"],
        "UV_PYTHON_DOWNLOADS": "never",
        "NO_COLOR": "1",
        "LANG": "C.UTF-8",
    }
    if g1["offline"]:
        env["UV_OFFLINE"] = "1"
    return env


def _record(g1: dict, channel: str, result: dict[str, float]) -> None:
    g1["report"][channel] = result
    print(
        f"\nG1 {channel}: shim p50 {result['shim_p50_ms']:.1f} p90 {result['shim_p90_ms']:.1f} ms;"
        f" direct p50 {result['direct_p50_ms']:.1f} p90 {result['direct_p90_ms']:.1f} ms;"
        f" overhead p50 {result['overhead_p50_ms']:.1f} p90 {result['overhead_p90_ms']:.1f} ms"
        f" (n={result['runs']}, load {os.getloadavg()[0]:.2f})"
    )
    report = os.environ.get("BH_G1_REPORT")
    if report:
        Path(report).write_text(json.dumps(g1["report"], indent=2) + "\n", encoding="utf-8")


def test_g1_wheel_channel_warm_shim_overhead(g1: dict) -> None:
    root = g1["scratch"] / "wheel"
    env = _base_env(root, g1)
    _run([g1["uv"], "tool", "install", "--python", "3.12", str(g1["platform"])], env, root)
    shim = root / "bin" / "bh"
    tool_env = (root / "tools" / "beadhive").resolve()
    python = tool_env / "bin" / "python"
    assert not (Path(env["BH_HOME"]) / "payload").exists()
    result = _compare(
        [str(shim), "--version"],
        [str(python), "-P", "-m", "beadhive", "--version"],
        env,
        root / "home",
        g1["runs"],
    )
    assert not (Path(env["BH_HOME"]) / "payload").exists(), "the wheel channel ran the bootstrapper"
    _record(g1, "wheel", result)
    assert result["overhead_p50_ms"] <= BUDGET_MS, result


def test_g1_standalone_channel_warm_shim_overhead(g1: dict) -> None:
    root = g1["scratch"] / "standalone"
    env = _base_env(root, g1)
    offered = root / "offered"
    offered.mkdir(parents=True)
    shutil.copy2(g1["pure"], offered / g1["pure"].name)
    # The shim outside any environment: the platform wheel's binary in a plain directory.
    exe_dir = root / "shim"
    exe_dir.mkdir()
    shim = exe_dir / "bh"
    with zipfile.ZipFile(g1["platform"]) as whl:
        shim.write_bytes(whl.read(f"beadhive-{g1['version']}.data/scripts/bh"))
    shim.chmod(0o755)
    env["UV_FIND_LINKS"] = str(offered)
    # The cold run installs $BH_HOME/payload/<version> offline; every run after it is warm.
    _run([str(shim), "--version"], env, root / "home")
    payload_env = Path(env["BH_HOME"]) / "payload" / g1["version"]
    assert (payload_env / ".bh-stamp").exists(), "the cold run left no stamp"
    stamp = payload_env / ".bh-stamp"
    before = (stamp.stat().st_mtime_ns, stamp.stat().st_ino)
    result = _compare(
        [str(shim), "--version"],
        [str(payload_env / "bin" / "python"), "-P", "-m", "beadhive", "--version"],
        env,
        root / "home",
        g1["runs"],
    )
    after = (stamp.stat().st_mtime_ns, stamp.stat().st_ino)
    assert after == before, "a timed run rewrote the stamp: the runs were not all warm"
    _record(g1, "standalone", result)
    assert result["overhead_p50_ms"] <= BUDGET_MS, result
