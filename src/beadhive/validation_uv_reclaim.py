"""Reclaim per-tree workspace-package builds from the uv cache (bh-kybeap).

Every worktree builds its own workspace-package wheels into the uv cache (new path/hash per
tree), so the cache grows without bound and ``uv cache prune`` never reclaims them.  A full
``uv cache clean`` would also drop third-party wheels and build backends.  This module runs
``uv cache clean <workspace package names>`` instead: only entries for the repo's own workspace
members are removed.  Live ``.venv`` directories hold hard-linked copies, so they keep importing.

The names are DERIVED from ``[tool.uv.workspace].members`` (plus the root project), never a
hand-kept list.  uv takes its own cache lock and waits for it; this module only bounds that wait
with a timeout, and never passes ``--force``.

Decision (bh-kybeap): reclaim after the fact rather than building members with caching disabled -
uv offers no per-package no-cache for path builds, and ``--no-cache`` would also refetch every
third-party wheel.  The reclaim runs from admission when the cache filesystem is running low
(``trigger_free``), so a healthy host pays nothing.

Configuration is ``work.validation_uv_reclaim``; ``BH_VALIDATION_UV_RECLAIM=0`` disables it for
one invocation.  The runner, ``statvfs`` and the repo root are injectable.
"""

from __future__ import annotations

import glob
import os
import subprocess
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import validation_disk, validation_memory

Runner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True)
class ReclaimSettings:
    enabled: bool = True
    trigger_free: str = "30G"
    timeout_seconds: int = 600
    extra_packages: tuple[str, ...] = field(default_factory=tuple)


def settings(cfg: dict) -> ReclaimSettings:
    """Resolve ``work.validation_uv_reclaim`` plus the ``BH_VALIDATION_UV_RECLAIM`` override."""
    work = cfg.get("work") if isinstance(cfg, dict) else None
    raw = work.get("validation_uv_reclaim", {}) if isinstance(work, dict) else {}
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ValueError("work.validation_uv_reclaim must be a mapping")
    unknown = set(raw) - {"enabled", "trigger_free", "timeout_seconds", "extra_packages"}
    if unknown:
        raise ValueError(
            "unknown work.validation_uv_reclaim setting(s): " + ", ".join(sorted(unknown))
        )
    resolved = ReclaimSettings(
        enabled=validation_memory._bool(raw.get("enabled", True), source="uv reclaim enabled"),
        trigger_free=str(raw.get("trigger_free", ReclaimSettings.trigger_free)),
        timeout_seconds=int(raw.get("timeout_seconds", ReclaimSettings.timeout_seconds)),
        extra_packages=tuple(str(p) for p in raw.get("extra_packages") or ()),
    )
    if os.environ.get("BH_VALIDATION_UV_RECLAIM", "").strip().lower() in {"0", "off", "false"}:
        resolved = replace(resolved, enabled=False)
    validation_memory.parse_size(resolved.trigger_free, 1)  # fail fast on a malformed value
    return resolved


def find_workspace_root(start: Path) -> Path | None:
    """The nearest ancestor whose pyproject declares ``[tool.uv.workspace]``."""
    for directory in (start, *start.parents):
        pyproject = directory / "pyproject.toml"
        if pyproject.is_file():
            try:
                data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            if "workspace" in (data.get("tool", {}).get("uv", {}) or {}):
                return directory
    return None


def _project_name(pyproject: Path) -> str | None:
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    name = data.get("project", {}).get("name")
    return name if isinstance(name, str) and name else None


def workspace_packages(root: Path, extra: Sequence[str] = ()) -> list[str]:
    """Package names of the root project and every ``[tool.uv.workspace].members`` entry."""
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    ws = data.get("tool", {}).get("uv", {}).get("workspace", {}) or {}
    excluded = {
        Path(match).resolve()
        for pattern in ws.get("exclude", [])
        for match in glob.glob(str(root / pattern))
    }
    names: set[str] = set()
    root_name = _project_name(root / "pyproject.toml")
    if root_name:
        names.add(root_name)
    for pattern in ws.get("members", []):
        for match in sorted(glob.glob(str(root / pattern))):
            member = Path(match)
            if member.resolve() in excluded:
                continue
            name = _project_name(member / "pyproject.toml")
            if name:
                names.add(name)
    names.update(extra)
    return sorted(names)


def _run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def clean(
    cache_dir: Path, packages: Sequence[str], *, timeout: float = 600, runner: Runner = _run
) -> dict:
    """``uv cache clean`` for exactly ``packages`` in ``cache_dir``; never ``--force``."""
    argv = ["uv", "cache", "clean", "--cache-dir", str(cache_dir), *packages]
    record: dict = {"packages": list(packages), "cache_dir": str(cache_dir)}
    if not packages:
        return {**record, "status": "skipped", "note": "no workspace packages"}
    try:
        done = runner(argv, timeout)
    except subprocess.TimeoutExpired:
        return {**record, "status": "timeout", "note": f"uv cache lock wait exceeded {timeout}s"}
    except OSError as exc:
        return {**record, "status": "unavailable", "note": str(exc)}
    status = "ok" if done.returncode == 0 else "failed"
    return {**record, "status": status, "output": (done.stdout or done.stderr or "").strip()}


def maybe_reclaim(
    cfg: dict,
    *,
    statvfs: Callable[[str], os.statvfs_result] = os.statvfs,
    paths: Mapping[str, Path] | None = None,
    root: Path | None = None,
    runner: Runner = _run,
) -> dict | None:
    """Reclaim when the uv cache filesystem has less than ``trigger_free``; never raises.

    Returns the reclaim record, or ``None`` when disabled or not needed.
    """
    try:
        policy = settings(cfg)
        if not policy.enabled:
            return None
        resolved = validation_disk.default_paths(cfg) if paths is None else paths
        cache_dir = Path(resolved["uv_cache"])
        probe = validation_disk._existing(cache_dir)
        st = statvfs(str(probe))
        total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
        trigger = validation_memory.parse_size(policy.trigger_free, total)
        if not trigger or free >= trigger or not cache_dir.is_dir():
            return None
        ws_root = root or find_workspace_root(Path.cwd())
        if ws_root is None and not policy.extra_packages:
            return {"status": "skipped", "note": "not inside a uv workspace"}
        packages = workspace_packages(ws_root, policy.extra_packages) if ws_root else []
        record = clean(
            cache_dir,
            packages or policy.extra_packages,
            timeout=policy.timeout_seconds,
            runner=runner,
        )
        record["free_before_bytes"] = free
        return record
    except Exception as exc:  # reclaim is best-effort; admission must still decide on the floor
        return {"status": "error", "note": f"{type(exc).__name__}: {exc}"}
