#!/usr/bin/env python3
# ruff: noqa: E501, S603
"""bh-bevbqq throwaway: time and probe the three options on a planted factory-like world.

Drives, in one planted world (world.py) with the planted hq-service (stub_hq_service.py):

* the real Python CLI of this checkout (`.venv/bin/bh config get work.max_commits`), with the
  cross-process cache off (every call a live trusted read) and on (hits and re-seeding reads);
* proto-reader `get` (option b: answer from the Python-written native entry);
* proto-reader `live-io` (the I/O floor of options a and c), with the floor on tmpfs and on disk;
* the stale-answer scenarios: what Python and the native reader answer after each input moves.

Prints JSON with timings (ms) and verdict words. The planted answer is a planted integer
(`work.max_commits`); it is compared, never a real value. Nothing outside WORLD and DISK_DIR is
read or written; the real ~/.beadhive is never touched.

usage: bench.py WORLD DISK_DIR PROTO_BIN > results/bench.json
  WORLD     short path (the unix socket lives in it)
  DISK_DIR  a disk-backed scratch directory for the on-disk floor variant
"""

import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
BH = ROOT / ".venv" / "bin" / "bh"
PY = ROOT / ".venv" / "bin" / "python"
WORLD, DISK, PROTO = (Path(a).resolve() for a in sys.argv[1:4])
SOCK = WORLD / "hq.sock"
STAMP = WORLD / "payload" / ".bh-stamp"
CONFIG = WORLD / "home" / "config.yaml"
FLOOR = WORLD / "home" / "state" / "api-floor.json"
CACHE = WORLD / "home" / "state" / "hq-effective-config"
STUB: subprocess.Popen | None = None


def world_env(**extra) -> dict:
    env = json.loads(
        subprocess.check_output([sys.executable, str(HERE / "world.py"), "env", str(WORLD)])
    )
    env.update(extra)
    return env


def hits() -> int:
    path = Path(str(SOCK) + ".hits")
    return sum(json.loads(path.read_text()).values()) if path.exists() else 0


def start_stub(max_commits: int = 3) -> None:
    global STUB
    if STUB is not None:
        STUB.send_signal(signal.SIGTERM)
        STUB.wait()
    fleet = WORLD / "service-fleet.yaml"
    text = fleet.read_text()
    text = text.replace("max_commits: 3", f"max_commits: {max_commits}").replace(
        "max_commits: 5", f"max_commits: {max_commits}"
    )
    fleet.write_text(text)
    # A fresh stub counts from zero: drop the previous one's counter so `hits()` stays monotonic.
    Path(str(SOCK) + ".hits").unlink(missing_ok=True)
    STUB = subprocess.Popen(
        [sys.executable, str(HERE / "stub_hq_service.py"), str(SOCK), str(fleet)]
    )
    for _ in range(100):
        if SOCK.exists():
            return
        time.sleep(0.05)
    raise SystemExit("stub did not start")


def run(argv, env) -> tuple[float, int, str, str]:
    started = time.perf_counter()
    done = subprocess.run(argv, env=env, capture_output=True, text=True)
    return (time.perf_counter() - started) * 1000, done.returncode, done.stdout.strip(), done.stderr


def stats(samples: list[float]) -> dict:
    if not samples:
        return {"n": 0}
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        "min_ms": round(ordered[0], 2),
        "median_ms": round(statistics.median(ordered), 2),
        "p90_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))], 2),
        "max_ms": round(ordered[-1], 2),
    }


def python_get(env) -> tuple[float, int, str, bool, list[str]]:
    before = hits()
    ms, rc, out, err = run([str(BH), "config", "get", "work.max_commits"], env)
    lines = [line for line in err.splitlines() if line and not line.startswith("{")]
    return ms, rc, out, hits() == before, lines


def write_entry(env) -> str:
    out = subprocess.check_output(
        [str(PY), str(HERE / "write_native_entry.py"), str(STAMP)], env=env, text=True
    )
    return json.loads(out.strip().splitlines()[-1])["verdict"]


def native_get(env) -> tuple[float, int, str, str]:
    ms, rc, out, err = run([str(PROTO), "get", str(STAMP), "work.max_commits"], env)
    reason = err.strip().splitlines()[-1].removeprefix("delegate: ") if rc == 3 else "answered"
    return ms, rc, out, reason


def plant() -> None:
    subprocess.check_call([sys.executable, str(HERE / "world.py"), "plant", str(WORLD)])
    STAMP.parent.mkdir(parents=True, exist_ok=True)
    STAMP.write_text("format=1\npackage=0.0.0-planted\nhash=sha256:" + "1" * 64 + "\n")


def main() -> None:
    plant()
    start_stub(3)
    env = world_env()
    out: dict = {
        "world": "planted trusted+api host, 12 fleet hives, HQ checkout dir and learned fleet default present (R4, R5, R6)"
    }

    # Python, cache off: every call is a live trusted read (two GETs + floor custody + merge + validate).
    live = [python_get(world_env(BH_HQ_CONFIG_CACHE="off")) for _ in range(8)]
    out["python_cache_off"] = {
        **stats([s[0] for s in live]),
        "answers_planted_value": all(s[2] == "3" for s in live),
        "all_live": all(not s[3] for s in live),
    }
    # Python, cache on: classify each call by whether the stub saw a request.
    plant()
    cached = [python_get(env) for _ in range(14)]
    out["python_cache_on_hit"] = stats([s[0] for s in cached if s[3]])
    out["python_cache_on_live"] = stats([s[0] for s in cached if not s[3]])
    out["python_stderr_lines"] = sorted({line for s in cached for line in s[4]})

    # Option (b): the native reader, right after Python seeded and wrote the native entry.
    plant()
    python_get(env)
    out["writer_verdict"] = write_entry(env)
    native = [native_get(env) for _ in range(200)]
    out["native_hit"] = {
        **stats([s[0] for s in native if s[1] == 0]),
        "answers_planted_value": all(s[2] == "3" for s in native if s[1] == 0),
        "delegated": sorted({s[3] for s in native if s[1] != 0}),
    }
    _, _, _, err = run([str(PROTO), "get", str(STAMP), "work.max_commits"], env)
    py_banner = python_get(env)[4]
    out["native_stderr_equals_python"] = err.splitlines() == py_banner
    CONFIG.write_text(CONFIG.read_text() + "# touched\n")
    miss = [native_get(env) for _ in range(50)]
    out["native_miss_decision"] = {
        **stats([s[0] for s in miss]),
        "reasons": sorted({s[3] for s in miss}),
    }

    # Options (a)/(c): the live-read I/O floor (no YAML parse, merge, validation or signature).
    plant()
    io = []
    for _ in range(50):
        done = subprocess.run(
            [str(PROTO), "live-io", str(SOCK), str(FLOOR)], env=env, capture_output=True, text=True
        )
        io.append(json.loads(done.stdout))
    out["live_io_tmpfs"] = {
        k.replace("_us", "_ms"): round(statistics.median(r[k] for r in io) / 1000, 3) for k in io[0]
    }
    DISK.mkdir(parents=True, exist_ok=True)
    disk_floor = DISK / "api-floor.json"
    shutil.copy(FLOOR, disk_floor)
    os.chmod(disk_floor, 0o600)
    io = []
    for _ in range(50):
        done = subprocess.run(
            [str(PROTO), "live-io", str(SOCK), str(disk_floor)],
            env=env,
            capture_output=True,
            text=True,
        )
        io.append(json.loads(done.stdout))
    out["live_io_disk_floor"] = {
        k.replace("_us", "_ms"): round(statistics.median(r[k] for r in io) / 1000, 3) for k in io[0]
    }
    out["live_io_unit"] = "ms (median of 50)"

    # The cache's `code` key: can native recompute Python's `_code_identity` byte for byte?
    probe_py = (
        "import json, sysconfig, time; from beadhive import config_store as c; "
        "t = time.perf_counter(); code = c._code_identity(); ms = (time.perf_counter() - t) * 1000; "
        "import beadhive, pathlib; "
        "print(json.dumps({'code': code, 'ms': ms, 'pkg': str(pathlib.Path(beadhive.__file__).resolve().parent), "
        "'purelib': sysconfig.get_paths()['purelib']}))"
    )
    py_code = json.loads(
        subprocess.check_output([str(PY), "-c", probe_py], env=env, text=True)
        .strip()
        .splitlines()[-1]
    )
    native_codes = [
        json.loads(
            subprocess.check_output(
                [str(PROTO), "code-identity", py_code["pkg"], py_code["purelib"]], text=True
            )
        )
        for _ in range(20)
    ]
    out["code_identity"] = {
        "native_equals_python": all(n["code"] == py_code["code"] for n in native_codes),
        "py_files": native_codes[0]["py_files"],
        "python_in_process_ms": round(py_code["ms"], 2),
        "native_walk_median_ms": round(
            statistics.median(n["elapsed_us"] for n in native_codes) / 1000, 2
        ),
    }

    # Stale-answer scenarios: (python answer, python served from cache, native verdict).
    scenarios = {}

    def fresh() -> None:
        plant()
        start_stub(3)
        python_get(env)
        write_entry(env)

    def probe(name, native_env=None) -> None:
        ms, rc, value, reason = native_get(native_env or env)
        _, prc, pvalue, phit, _ = python_get(env)
        scenarios[name] = {
            "native": reason if rc else f"answered:{value}",
            "python": f"{'cache' if phit else 'live'}:{pvalue if prc == 0 else 'error'}",
        }

    fresh()
    probe("baseline")
    fresh()
    start_stub(5)  # a fleet publish from ANOTHER host: the service now serves max_commits 5
    probe("remote-publish-inside-window")
    fresh()
    start_stub(5)
    for path in CACHE.glob("*.json"):  # what the window's end means: no entry is valid any more
        entry = json.loads(path.read_text())
        if "fetched_at" in entry:
            entry["fetched_at"] -= 60
            entry["valid_until"] -= 60
            path.write_text(json.dumps(entry, separators=(",", ":")))
    probe("remote-publish-after-window")
    fresh()
    CONFIG.write_text(CONFIG.read_text() + "# touched\n")
    probe("host-config-edited")
    fresh()
    FLOOR.write_text(
        json.dumps({"backend": "", "generation": "", "sequence": 1, "head": "a" * 40}) + "\n"
    )
    os.chmod(FLOOR, 0o600)
    probe("restore-floor-rewritten")
    fresh()
    state = WORLD / "home" / "state" / "hq-fleet-authority-mode.json"
    state.write_text(json.dumps({"mode": "signed", "via": "api"}))
    probe("learned-fleet-default-changed")
    fresh()
    probe("authority-mode-env-signed", world_env(BH_HQ_AUTHORITY_MODE="signed"))
    fresh()
    STAMP.write_text("format=1\npackage=0.0.1-planted\nhash=sha256:" + "2" * 64 + "\n")
    probe("payload-release-changed")
    fresh()
    subprocess.check_call(
        [str(PY), "-c", "from beadhive import config_store; config_store._drop_shared_effective()"],
        env=env,
    )
    probe("same-host-config-write-drops-entries")
    fresh()
    probe("other-BH_CONFIG", world_env(BH_CONFIG=str(CONFIG) + ".other"))
    out["stale_scenarios"] = scenarios
    print(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False))


try:
    main()
finally:
    if STUB is not None:
        STUB.send_signal(signal.SIGTERM)
