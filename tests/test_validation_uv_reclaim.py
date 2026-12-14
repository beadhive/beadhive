"""uv cache workspace-build reclaim (bh-kybeap).

Everything runs against a scratch ``UV_CACHE_DIR`` under ``tmp_path`` or a fake runner; the real
uv cache is never read or cleaned.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import validation_uv_reclaim as reclaim

REPO = Path(__file__).resolve().parent.parent
GIB = 1024**3
_META = "Metadata-Version: 2.1\nName: {name}\nVersion: 0.1\n"
_WHEEL = "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
BACKEND = (
    f"META = {_META!r}\n"
    f"WHEEL = {_WHEEL!r}\n"
    "import base64, hashlib, zipfile, pathlib\n"
    "def _wheel(d, name):\n"
    "    tag = f'{name}-0.1'\n"
    "    p = pathlib.Path(d) / f'{tag}-py3-none-any.whl'\n"
    "    di = f'{tag}.dist-info'\n"
    "    with zipfile.ZipFile(p, 'w') as z:\n"
    "        z.writestr(f'{name}/__init__.py', 'X = 1\\n')\n"
    "        z.writestr(f'{di}/METADATA', META.format(name=name))\n"
    "        z.writestr(f'{di}/WHEEL', WHEEL)\n"
    "        z.writestr(f'{di}/RECORD', '')\n"
    "    return p.name\n"
    "def get_requires_for_build_wheel(c=None): return []\n"
    "def build_wheel(d, c=None, m=None): return _wheel(d, NAME)\n"
    "NAME = pathlib.Path(__file__).parent.name\n"
)


@pytest.mark.reads_repo(paths=["pyproject.toml", "packages/*/pyproject.toml"])
def test_names_derive_from_pyproject_members():
    names = reclaim.workspace_packages(REPO)
    members = [
        tomllib.loads(p.read_text(encoding="utf-8"))["project"]["name"]
        for p in sorted((REPO / "packages").glob("*/pyproject.toml"))
    ]
    assert members, "the repo workspace should have members"
    assert "beadhive" in names
    missing = [m for m in members if m not in names]
    assert not missing, f"workspace members missing from the reclaim list: {missing}"


def test_new_member_is_picked_up_and_excluded_one_is_not(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "root"\n[tool.uv.workspace]\nmembers = ["packages/*"]\n'
        'exclude = ["packages/skip"]\n',
        encoding="utf-8",
    )
    for d, n in (("a", "pkg-a"), ("skip", "pkg-skip"), ("new", "pkg-new")):
        (tmp_path / "packages" / d).mkdir(parents=True)
        (tmp_path / "packages" / d / "pyproject.toml").write_text(
            f'[project]\nname = "{n}"\n', encoding="utf-8"
        )
    assert reclaim.workspace_packages(tmp_path, ["extra"]) == ["extra", "pkg-a", "pkg-new", "root"]
    assert reclaim.find_workspace_root(tmp_path / "packages" / "a") == tmp_path


def test_clean_command_never_forces_and_names_only_packages(tmp_path):
    seen: list = []

    def runner(argv, timeout):
        seen.append((list(argv), timeout))
        return SimpleNamespace(returncode=0, stdout="Removed 3 files", stderr="")

    rec = reclaim.clean(tmp_path, ["a", "b"], timeout=7, runner=runner)
    assert seen == [(["uv", "cache", "clean", "--cache-dir", str(tmp_path), "a", "b"], 7)]
    assert "--force" not in seen[0][0] and rec["status"] == "ok"


def test_clean_with_no_packages_never_runs(tmp_path):
    def runner(argv, timeout):
        raise AssertionError("must not run a bare (full) clean")

    assert reclaim.clean(tmp_path, [], runner=runner)["status"] == "skipped"


def test_lock_wait_timeout_is_reported_not_raised(tmp_path):
    def runner(argv, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    assert reclaim.clean(tmp_path, ["a"], runner=runner)["status"] == "timeout"


def _fake(free: int):
    return lambda path: SimpleNamespace(f_frsize=1, f_blocks=200 * GIB, f_bavail=free)


def _ws(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "root"\n[tool.uv.workspace]\nmembers = []\n', encoding="utf-8"
    )
    cache = tmp_path / "cache"
    cache.mkdir()
    return {"uv_cache": cache}


def test_trigger_only_below_threshold(tmp_path, monkeypatch):
    monkeypatch.delenv("BH_VALIDATION_UV_RECLAIM", raising=False)
    paths, calls = _ws(tmp_path), []

    def runner(argv, timeout):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    kw = {"paths": paths, "root": tmp_path, "runner": runner}
    assert reclaim.maybe_reclaim({}, statvfs=_fake(100 * GIB), **kw) is None
    assert calls == []
    rec = reclaim.maybe_reclaim({}, statvfs=_fake(5 * GIB), **kw)
    assert rec["status"] == "ok" and rec["packages"] == ["root"] and len(calls) == 1


def test_disabled_by_config_and_env(tmp_path, monkeypatch):
    kw = {"paths": _ws(tmp_path), "root": tmp_path, "statvfs": _fake(GIB)}

    def runner(argv, timeout):
        raise AssertionError("disabled")

    cfg = {"work": {"validation_uv_reclaim": {"enabled": False}}}
    assert reclaim.maybe_reclaim(cfg, runner=runner, **kw) is None
    monkeypatch.setenv("BH_VALIDATION_UV_RECLAIM", "0")
    assert reclaim.maybe_reclaim({}, runner=runner, **kw) is None


def test_unknown_setting_rejected():
    with pytest.raises(ValueError):
        reclaim.settings({"work": {"validation_uv_reclaim": {"bogus": 1}}})


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not installed")
def test_real_uv_removes_only_workspace_packages_and_venv_still_imports(tmp_path, monkeypatch):
    monkeypatch.delenv("BH_VALIDATION_UV_RECLAIM", raising=False)
    cache = tmp_path / "uvcache"
    monkeypatch.setenv("UV_CACHE_DIR", str(cache))
    monkeypatch.setenv("UV_NO_CONFIG", "1")
    names = ["wsone", "wstwo", "thirdparty"]
    for name in names:
        proj = tmp_path / "src" / name
        proj.mkdir(parents=True)
        (proj / "_backend.py").write_text(BACKEND, encoding="utf-8")
        (proj / "pyproject.toml").write_text(
            f'[project]\nname = "{name}"\nversion = "0.1"\n'
            '[build-system]\nrequires = []\nbuild-backend = "_backend"\nbackend-path = ["."]\n',
            encoding="utf-8",
        )
    venv = tmp_path / "venv"
    py = venv / "bin" / "python"
    subprocess.run(
        ["uv", "venv", "-q", "--python", sys.executable, str(venv)], check=True, timeout=120
    )
    for name in names:
        subprocess.run(
            ["uv", "pip", "install", "-q", "-p", str(py), str(tmp_path / "src" / name)],
            check=True,
            timeout=120,
        )

    def entries(pkg: str) -> list[Path]:
        return [p for p in cache.rglob("*") if pkg in p.name.lower() and p.is_file()]

    assert all(entries(n) for n in names), "scratch cache should hold every build"
    third_before = sorted(entries("thirdparty"))
    rec = reclaim.clean(cache, ["wsone", "wstwo"], timeout=120)
    assert rec["status"] == "ok", rec
    assert not entries("wsone") and not entries("wstwo")
    assert sorted(entries("thirdparty")) == third_before
    for name in names:  # the live venv's hard-linked copies are unaffected
        done = subprocess.run([str(py), "-c", f"import {name}"], capture_output=True, timeout=60)
        assert done.returncode == 0, done.stderr
