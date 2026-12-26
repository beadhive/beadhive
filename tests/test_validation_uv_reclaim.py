"""uv cache workspace-build reclaim (bh-kybeap).

Everything runs against a scratch ``UV_CACHE_DIR`` under ``tmp_path`` or a fake runner, a scratch
slot root and an injected uv-process scan; the real uv cache, the host's validation slots and its
process table are never touched (the root conftest also sets ``BH_VALIDATION_UV_RECLAIM=0``).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import validation_disk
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


@pytest.mark.reads_repo(paths=["pyproject.toml", "packages"])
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


@pytest.fixture
def armed(tmp_path, monkeypatch):
    """A reclaim that WOULD run: low disk, scratch cache, scratch slot root, quiet host, not CI."""
    for name in (
        "BH_VALIDATION_UV_RECLAIM",
        "BH_VALIDATION_DISK_FLOOR",
        reclaim.LOCKS_ENV,
        reclaim.INTERVAL_ENV,
        reclaim.MIN_FREED_ENV,
        "CI",
        "GITHUB_ACTIONS",
    ):
        monkeypatch.delenv(name, raising=False)
    slots = tmp_path / "slots"
    slots.mkdir()
    return {
        "paths": _ws(tmp_path),
        "root": tmp_path,
        "slot_root": slots,
        "uv_processes": lambda: [],
    }


def _never(argv, timeout):
    raise AssertionError(f"uv cache clean must not run: {argv}")


@contextlib.contextmanager
def _held(path: Path):
    """Hold ``path`` exclusively from a separate open file description, as another run would."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def test_trigger_only_below_threshold(armed):
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    assert reclaim.maybe_reclaim({}, statvfs=_fake(100 * GIB), runner=runner, **armed) is None
    assert calls == []
    rec = reclaim.maybe_reclaim({}, statvfs=_fake(5 * GIB), runner=runner, **armed)
    assert rec["status"] == "ok" and rec["packages"] == ["root"] and len(calls) == 1


def test_disabled_by_config_and_env(armed, monkeypatch):
    cfg = {"work": {"validation_uv_reclaim": {"enabled": False}}}
    assert reclaim.maybe_reclaim(cfg, runner=_never, statvfs=_fake(GIB), **armed) is None
    monkeypatch.setenv("BH_VALIDATION_UV_RECLAIM", "0")
    assert reclaim.maybe_reclaim({}, runner=_never, statvfs=_fake(GIB), **armed) is None


@pytest.mark.parametrize(
    ("name", "value"), [("CI", "true"), ("CI", "1"), ("GITHUB_ACTIONS", "true")]
)
def test_never_on_ci(armed, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert not reclaim.settings({}).enabled
    assert reclaim.maybe_reclaim({}, runner=_never, statvfs=_fake(GIB), **armed) is None


def test_explicit_false_ci_is_not_ci():
    assert not reclaim.on_ci({"CI": "false", "GITHUB_ACTIONS": ""})
    assert reclaim.on_ci({"CI": "true"}) and reclaim.on_ci({"GITHUB_ACTIONS": "true"})


def test_the_suite_never_reclaims_for_real(monkeypatch):
    """The root conftest's baseline: every test, and every child it starts, has it off."""
    assert os.environ.get("BH_VALIDATION_UV_RECLAIM") == "0"
    assert not reclaim.settings({}).enabled


def test_refuses_while_a_host_validation_slot_is_held(armed):
    lines: list[str] = []
    slot = armed["slot_root"] / "slot-1"
    with _held(slot):
        rec = reclaim.maybe_reclaim(
            {}, statvfs=_fake(GIB), runner=_never, echo=lines.append, **armed
        )
    assert rec["status"] == "deferred" and str(slot) in rec["note"], rec
    assert len(lines) == 1 and "uv cache reclaim skipped" in lines[0] and str(slot) in lines[0]


@pytest.mark.parametrize("via", ["config", "env"])
def test_refuses_while_a_lane_lock_is_held(armed, monkeypatch, tmp_path, via):
    lane = tmp_path / "lanes" / "validation.light.lock.2"
    other = tmp_path / "lanes" / "validation.lock"
    cfg: dict = {}
    if via == "config":
        cfg = {"work": {"validation_uv_reclaim": {"quiesce_locks": [str(other), str(lane)]}}}
    else:
        monkeypatch.setenv(reclaim.LOCKS_ENV, os.pathsep.join([str(other), str(lane)]))
    lines: list[str] = []
    with _held(lane):
        rec = reclaim.maybe_reclaim(
            cfg, statvfs=_fake(GIB), runner=_never, echo=lines.append, **armed
        )
    assert rec["status"] == "deferred" and str(lane) in rec["note"], rec
    assert lines and str(lane) in lines[0]
    # The free lock taken before the busy one was released again: nothing is left held.
    with other.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_refuses_while_another_uv_process_runs(armed):
    lines: list[str] = []
    armed["uv_processes"] = lambda: [4242]
    rec = reclaim.maybe_reclaim({}, statvfs=_fake(GIB), runner=_never, echo=lines.append, **armed)
    assert rec["status"] == "deferred" and "4242" in rec["note"], rec
    assert lines and "4242" in lines[0]


def test_every_lock_is_held_exclusively_during_the_clean_and_released_after(armed, tmp_path):
    slots = [armed["slot_root"] / f"slot-{i}" for i in range(2)]
    for slot in slots:
        slot.touch()
    lane = tmp_path / "validation.light.lock"
    cfg = {"work": {"validation_uv_reclaim": {"quiesce_locks": [str(lane)]}}}
    seen: list[bool] = []

    def runner(argv, timeout):
        for path in (*slots, lane):  # a run starting now could take none of them
            with path.open("a+") as handle:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    seen.append(True)
                else:
                    seen.append(False)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rec = reclaim.maybe_reclaim(cfg, statvfs=_fake(GIB), runner=runner, **armed)
    assert rec["status"] == "ok" and seen == [True, True, True], (rec, seen)
    for path in (*slots, lane):
        with path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_lock_in_a_missing_directory_cannot_be_held(tmp_path):
    with reclaim.quiesced([tmp_path / "absent" / "validation.lock"]) as busy:
        assert busy is None
    assert not (tmp_path / "absent").exists()


@pytest.mark.reads_host(kinds=["proc", "other"])  # /proc itself is "other"
def test_the_process_scan_never_counts_this_process_or_its_ancestors():
    mine = reclaim._ancestors()
    assert os.getpid() in mine
    if Path("/proc").is_dir():
        assert os.getppid() in mine
    assert not set(reclaim.other_uv_processes()) & mine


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


def test_a_managed_colocated_cache_is_reclaimed_on_the_same_terms(armed, tmp_path):
    """bh-uy9pes: the co-located durable cache verify checkouts link from is reclaimed too."""
    managed = tmp_path / "bh-home" / "framework-cache" / "uv"
    managed.mkdir(parents=True)
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rec = reclaim.maybe_reclaim(
        {}, statvfs=_fake(5 * GIB), runner=runner, managed_caches=[managed], **armed
    )

    assert [argv[argv.index("--cache-dir") + 1] for argv in calls] == [
        os.path.realpath(armed["paths"]["uv_cache"]),
        os.path.realpath(managed),
    ]
    assert rec["status"] == "ok" and len(rec["caches"]) == 2
    assert all(c["free_before_bytes"] == 5 * GIB for c in rec["caches"])


def test_a_managed_cache_on_a_roomy_filesystem_is_left_alone(armed, tmp_path):
    managed = tmp_path / "roomy" / "uv"
    managed.mkdir(parents=True)
    calls = []

    def statvfs(path):
        free = 100 * GIB if path.startswith(str(tmp_path / "roomy")) else 5 * GIB
        return SimpleNamespace(f_frsize=1, f_blocks=200 * GIB, f_bavail=free)

    def runner(argv, timeout):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rec = reclaim.maybe_reclaim(
        {}, statvfs=statvfs, runner=runner, managed_caches=[managed], **armed
    )

    assert len(calls) == 1 and str(managed) not in calls[0]
    assert rec["status"] == "ok" and "caches" not in rec


# --- a cache this run's own `uv run` holds (bh-5ctrpz) -------------------------------------------


@contextlib.contextmanager
def _read_by_uv(cache: Path):
    """Hold ``cache``'s lock SHARED from another open file description, as a live `uv run` does."""
    with (cache / reclaim.UV_CACHE_LOCK).open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
        yield


def test_the_cache_probe_sees_a_reader_and_leaves_no_lock_behind(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    assert not reclaim.cache_in_use(cache)  # no lock file: no uv has used it
    (cache / reclaim.UV_CACHE_LOCK).touch()
    assert not reclaim.cache_in_use(cache)
    with _read_by_uv(cache):
        assert reclaim.cache_in_use(cache)
    assert not reclaim.cache_in_use(cache)
    with (cache / reclaim.UV_CACHE_LOCK).open("a+") as handle:  # the probe dropped its own lock
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_cache_a_running_uv_holds_is_skipped_instead_of_waited_on(armed):
    """`just release` runs bh under `uv run`, which holds the default cache for its whole life:
    `uv cache clean` of it waited out UV_LOCK_TIMEOUT for its own ancestor (bh-5ctrpz)."""
    cache = armed["paths"]["uv_cache"]
    lines: list[str] = []
    with _read_by_uv(cache):
        rec = reclaim.maybe_reclaim(
            {}, statvfs=_fake(GIB), runner=_never, echo=lines.append, **armed
        )
    assert rec["status"] == "deferred" and "is in use" in rec["note"], rec
    assert rec["cache_dir"] == str(cache) and rec["free_before_bytes"] == GIB
    assert len(lines) == 1 and "uv cache reclaim skipped" in lines[0] and str(cache) in lines[0]


def test_only_the_held_cache_is_skipped_and_a_free_one_is_still_reclaimed(armed, tmp_path):
    managed = tmp_path / "bh-home" / "framework-cache" / "uv"
    managed.mkdir(parents=True)
    held = os.path.realpath(armed["paths"]["uv_cache"])
    calls = []

    def runner(argv, timeout):
        calls.append(argv[argv.index("--cache-dir") + 1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rec = reclaim.maybe_reclaim(
        {},
        statvfs=_fake(5 * GIB),
        runner=runner,
        managed_caches=[managed],
        cache_busy=lambda cache: str(cache) == held,
        **armed,
    )

    assert calls == [os.path.realpath(managed)]
    assert [c["status"] for c in rec["caches"]] == ["deferred", "ok"]
    assert rec["status"] == "deferred"


# --- rate limit by last clean time and bytes freed (bh-1o3o4b) -----------------------------------

HOUR = 3600
NOW = 1_000_000.0


class _Disk:
    """A fake cache filesystem and clock: each clean gains ``gain`` bytes of free space."""

    def __init__(self, free: int = 11 * GIB, gain: int = 0, status: int = 0, hang: bool = False):
        self.free, self.gain, self.status, self.now, self.cleans = free, gain, status, NOW, []
        self.hang = hang
        self.lines: list[str] = []

    def statvfs(self, path):
        return SimpleNamespace(f_frsize=1, f_blocks=200 * GIB, f_bavail=self.free)

    def runner(self, argv, timeout):
        self.cleans.append(argv[argv.index("--cache-dir") + 1])
        if self.hang:
            raise subprocess.TimeoutExpired(argv, timeout)
        self.free += self.gain
        return SimpleNamespace(returncode=self.status, stdout="", stderr="")

    def admit(self, armed, state, cfg=None, **extra):
        return reclaim.maybe_reclaim(
            cfg or {},
            statvfs=self.statvfs,
            runner=self.runner,
            clock=lambda: self.now,
            state_path=state,
            echo=self.lines.append,
            **{**armed, **extra},
        )


@pytest.fixture
def state(tmp_path):
    return tmp_path / "bh-home" / "validation" / "uv-reclaim.json"


@pytest.mark.parametrize(("gain", "low"), [(5 * GIB, False), (GIB // 10, True)])
def test_a_recent_clean_is_not_repeated_and_says_why(armed, state, gain, low):
    disk = _Disk(gain=gain)
    first = disk.admit(armed, state)  # no record: cleans
    assert first["status"] == "ok" and first["freed_bytes"] == gain
    disk.now += 5 * HOUR
    again = disk.admit(armed, state)
    assert again["status"] == "skipped" and len(disk.cleans) == 1, again
    assert ("under 1.0G" in again["note"]) is low and "300 min ago" in again["note"]
    assert disk.lines == [f"  → uv cache reclaim skipped: {again['note']}"]


@pytest.mark.parametrize("gain", [0, 5 * GIB])
def test_an_old_clean_is_repeated(armed, state, gain):
    disk = _Disk(gain=gain)
    disk.admit(armed, state)
    disk.now += 6 * HOUR
    assert disk.admit(armed, state)["status"] == "ok" and len(disk.cleans) == 2


@pytest.mark.parametrize(
    ("kwargs", "status", "ended"),
    [({"status": 1}, "failed", "failed"), ({"hang": True}, "timeout", "timed out")],
)
def test_a_failed_clean_is_rate_limited_and_not_called_a_clean(armed, state, kwargs, status, ended):
    disk = _Disk(**kwargs)
    assert disk.admit(armed, state)["status"] == status
    again = disk.admit(armed, state)
    assert again["status"] == "skipped" and len(disk.cleans) == 1
    assert f"had a clean 0 min ago that {ended}" in again["note"]
    assert "freed" not in again["note"] and "was cleaned" not in again["note"]


def _entry(armed, **entry) -> str:
    return json.dumps({os.path.realpath(armed["paths"]["uv_cache"]): entry})


@pytest.mark.parametrize(
    "text",
    [
        b"",
        b"{not json",
        b"\xff\xfe",
        b"[1]",
        b"[" * 100_000,
        {"cleaned_at": "soon", "freed_bytes": 0, "status": "ok"},
        {"cleaned_at": NOW, "status": "ok"},
        {"cleaned_at": NOW, "freed_bytes": -1, "status": "ok"},
        {"cleaned_at": NOW, "freed_bytes": float("inf"), "status": "ok"},
        {"cleaned_at": float("nan"), "freed_bytes": 0, "status": "ok"},
        {"cleaned_at": True, "freed_bytes": 0, "status": "ok"},
        {"cleaned_at": 10**400, "freed_bytes": 0, "status": "ok"},
        {"cleaned_at": NOW, "freed_bytes": 10**400, "status": "ok"},
        {"cleaned_at": NOW + 1, "freed_bytes": 0, "status": "ok"},  # in the future
        {"cleaned_at": NOW, "freed_bytes": 0},
        {"cleaned_at": NOW, "freed_bytes": 0, "status": ["ok"]},
        {"cleaned_at": NOW, "freed_bytes": 0, "status": "deferred"},
    ],
)
def test_a_bad_record_costs_a_clean_never_a_skip(armed, state, text):
    state.parent.mkdir(parents=True)
    state.write_bytes(text if isinstance(text, bytes) else _entry(armed, **text).encode())
    disk = _Disk()
    assert disk.admit(armed, state)["status"] == "ok" and len(disk.cleans) == 1
    assert disk.admit(armed, state)["status"] == "skipped"  # and the record is repaired


def test_a_record_that_cannot_be_read_or_written_costs_a_clean(armed, state):
    state.mkdir(parents=True)  # a directory where the file should be
    disk = _Disk()
    assert disk.admit(armed, state)["status"] == "ok"
    assert disk.admit(armed, state)["status"] == "ok" and len(disk.cleans) == 2
    assert list(state.parent.iterdir()) == [state]  # no staging left behind


def test_a_record_for_another_cache_folder_does_not_apply(armed, state, tmp_path):
    other = tmp_path / "other-cache"
    other.mkdir()
    disk = _Disk()
    disk.admit(armed, state, paths={"uv_cache": other})
    assert disk.admit(armed, state)["status"] == "ok" and len(disk.cleans) == 2
    # Both folders are remembered: neither is cleaned again.
    assert disk.admit(armed, state, paths={"uv_cache": other})["status"] == "skipped"
    assert disk.admit(armed, state)["status"] == "skipped"


@pytest.mark.parametrize(
    ("free", "cfg"),
    [
        (9 * GIB, {}),
        (11 * GIB, {"work": {"validation_disk": {"floor": "12G"}}}),
        (11 * GIB, {"work": {"validation_disk": {"floors": {"uv_cache": "12G"}}}}),
    ],
)
def test_below_a_disk_floor_the_record_is_ignored(armed, state, free, cfg):
    disk = _Disk(free=free)
    disk.admit(armed, state, cfg)
    assert disk.admit(armed, state, cfg)["status"] == "ok" and len(disk.cleans) == 2


def test_a_second_process_reads_the_record_the_first_wrote_under_the_locks(armed, state):
    (armed["slot_root"] / "slot-0").touch()
    disk = _Disk()
    peers = []

    def runner(argv, timeout):
        peers.append(_Disk().admit(armed, state))  # arrives during the clean
        return disk.runner(argv, timeout)

    reclaim.maybe_reclaim(
        {}, statvfs=disk.statvfs, runner=runner, clock=lambda: NOW, state_path=state, **armed
    )
    assert [p["status"] for p in peers] == ["deferred"]
    assert disk.admit(armed, state)["status"] == "skipped" and len(disk.cleans) == 1


def test_a_deferred_reclaim_records_nothing(armed, state):
    disk = _Disk()
    assert disk.admit(armed, state, uv_processes=lambda: [4242])["status"] == "deferred"
    assert disk.admit(armed, state, cache_busy=lambda cache: True)["status"] == "deferred"
    assert not state.exists()


@pytest.mark.parametrize(
    ("interval", "statuses"),
    [("60", ["skipped", "ok"]), ("0", ["ok", "ok"]), ("soon", ["ok", "ok"])],
)
def test_the_interval_override(armed, state, monkeypatch, interval, statuses):
    monkeypatch.setenv(reclaim.INTERVAL_ENV, interval)
    disk = _Disk()
    disk.admit(armed, state)
    seen = []
    for step in (59, 1):
        disk.now += step
        seen.append(disk.admit(armed, state)["status"])
    assert seen == statuses


@pytest.mark.parametrize(("value", "low"), [("8G", True), ("1G", False), ("junk", False)])
def test_the_min_freed_override(armed, state, monkeypatch, value, low):
    monkeypatch.setenv(reclaim.MIN_FREED_ENV, value)
    disk = _Disk(gain=5 * GIB)
    disk.admit(armed, state)
    assert ("under" in disk.admit(armed, state)["note"]) is low


def test_the_record_lives_under_bh_home_by_default(armed, tmp_path):
    armed["paths"]["bh_home"] = tmp_path / "bh-home"
    disk = _Disk()
    disk.admit(armed, None)
    record = tmp_path / "bh-home" / "validation" / "uv-reclaim.json"
    assert list(json.loads(record.read_text(encoding="utf-8"))) == disk.cleans


def test_an_unmeasured_clean_still_reports_ok_and_is_not_remembered(armed, state):
    disk = _Disk()
    real = disk.statvfs

    def statvfs(path):
        if disk.cleans:
            raise OSError("gone")
        return real(path)

    disk.statvfs = statvfs
    assert disk.admit(armed, state)["status"] == "ok" and not state.exists()


def test_a_productive_clean_is_repeated_before_a_later_run_would_be_refused(armed, state):
    """Finish 1 frees 5G; finish 2 is quiet at 10.2G; finish 3 finds a slot held."""
    slot = armed["slot_root"] / "slot-0"
    slot.touch()
    disk = _Disk(free=11 * GIB, gain=5 * GIB)
    disk.admit(armed, state)
    assert disk.free == 16 * GIB
    disk.now += HOUR
    disk.free, disk.gain = int(10.2 * GIB), 3 * GIB
    assert disk.admit(armed, state)["status"] == "ok" and len(disk.cleans) == 2
    disk.free -= GIB // 2  # run 2 writes, and holds its slot
    with _held(slot):
        assert disk.admit(armed, state)["status"] == "deferred"
    validation_disk.admit(
        {},
        statvfs=disk.statvfs,
        paths=dict.fromkeys(validation_disk.TARGETS, armed["paths"]["uv_cache"]),
    )  # raises DiskFloorBreach if finish 3 were refused


@pytest.mark.parametrize(
    ("gain", "free", "status"),
    [
        (5 * GIB, 15 * GIB, "skipped"),
        (5 * GIB, 15 * GIB - 1, "ok"),
        (GIB, 11 * GIB - 1, "ok"),
        (GIB - 1, 10 * GIB, "skipped"),  # a low yield is honoured down to the floor
        (GIB - 1, 10 * GIB - 1, "ok"),
    ],
)
def test_the_room_a_skip_needs_grows_with_a_productive_yield(armed, state, gain, free, status):
    disk = _Disk(gain=gain)
    disk.admit(armed, state)
    disk.free = free
    assert disk.admit(armed, state)["status"] == status


def test_the_min_freed_override_decides_what_is_productive(armed, state, monkeypatch):
    disk = _Disk(gain=5 * GIB)
    disk.admit(armed, state)
    disk.free = 11 * GIB
    monkeypatch.setenv(reclaim.MIN_FREED_ENV, "8G")
    assert disk.admit(armed, state)["status"] == "skipped"
    monkeypatch.delenv(reclaim.MIN_FREED_ENV)
    assert disk.admit(armed, state)["status"] == "ok"


@pytest.mark.parametrize("via", ["env", "disabled", "zero"])
def test_without_a_disk_floor_the_default_one_still_applies(armed, state, monkeypatch, via):
    cfg: dict = {}
    if via == "env":
        monkeypatch.setenv("BH_VALIDATION_DISK_FLOOR", "0")
    else:
        off = {"enabled": False} if via == "disabled" else {"floor": "none"}
        cfg = {"work": {"validation_disk": off}}
    disk = _Disk(free=9 * GIB)
    disk.admit(armed, state, cfg)
    assert disk.admit(armed, state, cfg)["status"] == "ok" and len(disk.cleans) == 2
    disk.free = 11 * GIB
    assert disk.admit(armed, state, cfg)["status"] == "skipped"


@pytest.mark.parametrize(("tmp_device", "status"), [("tmpfs", "skipped"), ("disk", "ok")])
def test_only_floors_on_the_caches_own_filesystem_apply(armed, state, tmp_path, tmp_device, status):
    ram = tmp_path / "ram"
    armed["paths"]["tmpdir"] = ram
    cfg = {"work": {"validation_disk": {"floors": {"tmpdir": "50G"}}}}
    device = lambda path: tmp_device if path == ram else "disk"  # noqa: E731
    disk = _Disk()
    disk.admit(armed, state, cfg, device=device)
    assert disk.admit(armed, state, cfg, device=device)["status"] == status


@pytest.mark.parametrize("second", ["failed", "deferred"])
def test_a_skip_does_not_hide_a_worse_second_cache(armed, state, tmp_path, second):
    managed = tmp_path / "bh-home" / "framework-cache" / "uv"
    managed.mkdir(parents=True)
    disk = _Disk()
    disk.admit(armed, state)  # only the default cache has a record
    disk.status = 1
    busy = os.path.realpath(managed) if second == "deferred" else None
    rec = disk.admit(
        armed, state, managed_caches=[managed], cache_busy=lambda cache: str(cache) == busy
    )
    assert [c["status"] for c in rec["caches"]] == ["skipped", second]
    assert rec["status"] == second


def test_the_record_is_replaced_whole_never_rewritten_in_place(tmp_path):
    """A reader of the old file keeps the old, complete record: a plain write would change it."""
    state, seen = tmp_path / "uv-reclaim.json", tmp_path / "open-by-a-reader"
    reclaim.write_record(state, tmp_path / "a", now=NOW, freed=0, status="ok")
    before = state.read_text(encoding="utf-8")
    os.link(state, seen)
    reclaim.write_record(state, tmp_path / "b", now=NOW, freed=0, status="ok")
    assert seen.read_text(encoding="utf-8") == before
    assert set(reclaim.read_records(state)) == {str(tmp_path / "a"), str(tmp_path / "b")}
