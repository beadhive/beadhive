#!/usr/bin/env python3
"""Install the wheels `just wheels` built and prove them (bh-jvgomt.3, ADR A12).

For the platform wheel and the pure wheel in turn, `uv tool install` it into a scratch uv tool
directory (UV_TOOL_DIR / UV_TOOL_BIN_DIR under --scratch, never the real ones) with a scratch HOME
and BH_HOME, then:

* the installed `bh` is the Rust binary (platform) or the Python console script (pure);
* `bh --version`, help, `bh config path` and reads of a scaffolded scratch config run, and the
  platform wheel's Rust `bh` leaves no `$BH_HOME/payload` behind (no stamp, per-version
  directory, lock or uv: the wheel channel);
* `bh-mcp` starts and ends on a closed stdin;
* PARITY: every command's exit code, stdout and stderr are the same from both wheels, once the
  scratch path and log timestamps are normalised.

Then, offered both wheels at once (`--find-links`), `uv pip install` and `pip download` must
choose the platform wheel.

Slow and networked (uv resolves the dependencies from the index; the uv cache and managed
Pythons are reused read-mostly). Children get a CONSTRUCTED environment, never a copy of this
one. Exits non-zero on the first failed proof; writes the transcript to <scratch>/smoke.log.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

#: The read commands compared between the two wheels (after `bh config init`).
PARITY = [
    ["bh", "--version"],
    ["bh", "--help"],
    ["bh", "work", "--help"],
    ["bh", "config", "path"],
    ["bh", "config", "get", "delimiter"],
    ["bh", "config", "get", "worktrees"],
    ["bh", "config", "get", "otel.enabled"],
    ["bh", "no-such-verb"],
    ["beadlog", "--help"],
    ["bh-host-daemon", "--help"],
    ["beadhive-frame-bridge", "--help"],
]

_TIMESTAMP = re.compile(r'"timestamp": "[^"]*"')
_EXECUTABLE_MAGIC = (b"\x7fELF", b"\xcf\xfa\xed\xfe")


class SmokeError(Exception):
    """A proof failed."""


class Log:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lines: list[str] = []

    def __call__(self, text: str) -> None:
        print(text, flush=True)
        self.lines.append(text)
        self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


def _uv() -> str:
    uv = shutil.which("uv")
    if uv is None:
        raise SmokeError("uv is not on PATH")
    return uv


def _probe(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def _memory_backed(path: Path) -> bool:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    out = subprocess.run(
        ["stat", "-f", "-c", "%T", str(probe)], capture_output=True, text=True, check=False
    )
    return out.returncode == 0 and out.stdout.strip() in {"tmpfs", "ramfs"}


def _find_wheels(wheels: Path) -> tuple[Path, Path, str]:
    pure = sorted(wheels.glob("beadhive-*-py3-none-any.whl"))
    platform = [w for w in sorted(wheels.glob("beadhive-*-py3-none-*.whl")) if w not in pure]
    if len(pure) != 1 or len(platform) != 1:
        raise SmokeError(f"want one pure and one platform wheel in {wheels}: {pure} {platform}")
    version = pure[0].name.split("-")[1]
    if platform[0].name.split("-")[1] != version:
        raise SmokeError(f"the wheels' versions differ: {pure[0].name} {platform[0].name}")
    return pure[0], platform[0], version


def _env(root: Path, uv_cache: str, uv_python: str) -> dict[str, str]:
    home = root / "home"
    return {
        "PATH": f"{root / 'bin'}:/usr/bin:/bin",
        "HOME": str(home),
        "BH_HOME": str(home / ".beadhive"),
        "UV_TOOL_DIR": str(root / "tools"),
        "UV_TOOL_BIN_DIR": str(root / "bin"),
        "UV_CACHE_DIR": uv_cache,
        "UV_PYTHON_INSTALL_DIR": uv_python,
        "NO_COLOR": "1",
        "COLUMNS": "100",
        "TERM": "dumb",
        "LANG": "C.UTF-8",
    }


def _run(argv: list[str], env: dict[str, str], cwd: Path, timeout: int = 300) -> dict:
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
    return {"rc": out.returncode, "stdout": out.stdout, "stderr": out.stderr}


def _normalised(result: dict, root: Path) -> dict:
    def clean(text: str) -> str:
        return _TIMESTAMP.sub('"timestamp": "<ts>"', text.replace(str(root), "<SCRATCH>"))

    return {
        "rc": result["rc"],
        "stdout": clean(result["stdout"]),
        "stderr": clean(result["stderr"]),
    }


def _install_and_prove(
    kind: str, wheel: Path, scratch: Path, uv: str, uv_cache: str, uv_python: str, log: Log
) -> dict[str, dict]:
    root = scratch / kind
    shutil.rmtree(root, ignore_errors=True)
    (root / "home").mkdir(parents=True)
    env = _env(root, uv_cache, uv_python)
    log(f"== {kind}: uv tool install {wheel.name}")
    installed = _run([uv, "tool", "install", "--python", "3.12", str(wheel)], env, root, 900)
    if installed["rc"] != 0:
        raise SmokeError(f"{kind}: uv tool install failed:\n{installed['stderr']}")
    for line in installed["stderr"].splitlines():
        if line.startswith("Installed") and "executables" in line:
            log(f"{kind}: {line}")
    bh = root / "bin" / "bh"
    real = bh.resolve()
    magic = real.read_bytes()[:4]
    is_native = magic in _EXECUTABLE_MAGIC
    log(f"{kind}: bin/bh -> {real.relative_to(root)} ({'native' if is_native else magic!r})")
    if is_native != (kind == "platform"):
        raise SmokeError(f"{kind}: bin/bh is {'' if is_native else 'not '}the Rust binary")

    home = root / "home"
    init = _run(["bh", "config", "init"], env, home)
    if init["rc"] != 0:
        raise SmokeError(f"{kind}: bh config init failed: {init['stderr']}")
    results: dict[str, dict] = {}
    for argv in PARITY:
        result = _run(argv, env, home)
        results[" ".join(argv)] = _normalised(result, root)
        log(f"{kind}: {' '.join(argv):42} rc={result['rc']}")
    if results["bh --version"]["rc"] != 0:
        raise SmokeError(f"{kind}: bh --version failed: {results['bh --version']}")
    mcp = _run(["bh-mcp", "--help"], env, home, timeout=120)
    log(f"{kind}: bh-mcp --help (stdin closed)                rc={mcp['rc']}")
    if mcp["rc"] != 0:
        raise SmokeError(f"{kind}: bh-mcp failed: {mcp['stderr'][-2000:]}")
    payload = Path(env["BH_HOME"]) / "payload"
    log(f"{kind}: $BH_HOME/payload exists: {payload.exists()}")
    if payload.exists():
        raise SmokeError(f"{kind}: the standalone bootstrapper ran ({payload})")
    return results


def _prefers_platform(
    pure: Path, platform: Path, version: str, scratch: Path, uv: str, uv_cache: str, log: Log
) -> None:
    root = scratch / "prefer"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    offered = root / "offered"
    offered.mkdir()
    for wheel in (pure, platform):
        shutil.copy2(wheel, offered / wheel.name)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "UV_CACHE_DIR": uv_cache}
    venv = root / "venv"
    made = _run([uv, "venv", "--seed", "--python", "3.12", str(venv)], env, root)
    if made["rc"] != 0:
        raise SmokeError(f"uv venv failed: {made['stderr']}")
    python = venv / "bin" / "python"
    want = f"beadhive=={version}"
    picked = _run(
        [uv, "pip", "install", "--python", str(python), "--no-deps", "--no-index",
         "--find-links", str(offered), want],
        env, root,
    )  # fmt: skip
    if picked["rc"] != 0:
        raise SmokeError(f"uv pip install failed: {picked['stderr']}")
    wheel_files = list(
        (venv / "lib").glob(f"python3.*/site-packages/beadhive-{version}.dist-info/WHEEL")
    )
    tags = [t for t in wheel_files[0].read_text().splitlines() if t.startswith("Tag:")]
    log(f"prefer: uv pip install from both installed {tags}")
    if tags != [f"Tag: {platform.name.removesuffix('.whl').split('-', 2)[2]}"]:
        raise SmokeError(f"uv chose the pure wheel: {tags}")
    downloads = root / "pip-download"
    pip = _run(
        [str(python), "-m", "pip", "download", "--no-deps", "--no-index", "--find-links",
         str(offered), "-d", str(downloads), want],
        env, root,
    )  # fmt: skip
    if pip["rc"] != 0:
        raise SmokeError(f"pip download failed: {pip['stderr']}")
    chosen = sorted(p.name for p in downloads.iterdir())
    log(f"prefer: pip download from both chose {chosen}")
    if chosen != [platform.name]:
        raise SmokeError(f"pip chose {chosen}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--wheels", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args(argv)
    scratch = args.scratch.resolve()
    if _memory_backed(scratch):
        print(f"wheel-smoke: {scratch} is memory-backed; use a directory on disk", file=sys.stderr)
        return 2
    scratch.mkdir(parents=True, exist_ok=True)
    log = Log(scratch / "smoke.log")
    try:
        pure, platform, version = _find_wheels(args.wheels.resolve())
        log(f"wheels: {pure.name}  {platform.name}")
        with zipfile.ZipFile(platform) as whl:
            if f"beadhive-{version}.data/scripts/bh" not in whl.namelist():
                raise SmokeError(f"{platform.name} carries no Rust bh")
        uv = _uv()
        uv_cache, uv_python = _probe(uv, "cache", "dir"), _probe(uv, "python", "dir")
        got = {
            kind: _install_and_prove(kind, wheel, scratch, uv, uv_cache, uv_python, log)
            for kind, wheel in (("platform", platform), ("pure", pure))
        }
        differ = [cmd for cmd in got["platform"] if got["platform"][cmd] != got["pure"][cmd]]
        for cmd in differ:
            both = json.dumps([got["platform"][cmd], got["pure"][cmd]], indent=1)
            log(f"PARITY FAILED: {cmd}\n{both}")
        if differ:
            raise SmokeError(f"{len(differ)} of {len(PARITY)} commands differ between the wheels")
        log(f"parity: all {len(PARITY)} commands identical (rc, stdout, stderr)")
        _prefers_platform(pure, platform, version, scratch, uv, uv_cache, log)
    except (SmokeError, subprocess.SubprocessError, OSError) as exc:
        log(f"wheel-smoke: FAILED: {exc}")
        return 1
    log("wheel-smoke: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
