"""Free-disk admission floor for validation runs (bh-0mif2a).

A validation run writes to four filesystems: the worktree root, the uv cache (workspace-package
wheels are built there), ``BH_HOME`` and ``TMPDIR`` (often RAM).  Letting any of them fill turns
a green gate into a mid-run ENOSPC, so admission refuses to start - exit 2, naming the path and
its free space - when one is below its floor.

Everything is configurable under ``work.validation_disk`` (``floor`` for all, ``floors`` per
target, ``paths`` to relocate a target); ``BH_VALIDATION_DISK_FLOOR`` overrides the default floor
for one invocation, ``0``/``none`` disables.  ``statvfs`` is injectable; nothing here deletes.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import validation_memory

TARGETS = ("worktree", "uv_cache", "bh_home", "tmpdir")
_GIB = 1024**3
_HINT = (
    "Biggest reclaimable item is usually the uv cache's workspace-package builds "
    "(`uv cache clean <workspace packages>`, never a full clean) and stale worktrees."
)

StatVfs = Callable[[str], "os.statvfs_result"]


class DiskFloorBreach(RuntimeError):
    """A filesystem a validation run writes to is below its configured free-space floor."""

    def __init__(self, record: dict):
        self.record = record
        lines = [
            f"{b['target']} filesystem at {b['path']} has {_human(b['free_bytes'])} free, "
            f"below the {_human(b['floor_bytes'])} floor"
            for b in record["breaches"]
        ]
        super().__init__("; ".join(lines))


@dataclass(frozen=True)
class DiskSettings:
    enabled: bool = True
    floor: str = "10G"
    floors: Mapping[str, str] = field(default_factory=dict)
    paths: Mapping[str, str] = field(default_factory=dict)


def _human(value: object) -> str:
    if not isinstance(value, int) or isinstance(value, bool):
        return "unknown"
    return f"{value / _GIB:.1f}G"


def settings(cfg: dict) -> DiskSettings:
    """Resolve ``work.validation_disk`` plus the ``BH_VALIDATION_DISK_FLOOR`` override."""
    work = cfg.get("work") if isinstance(cfg, dict) else None
    raw = work.get("validation_disk", {}) if isinstance(work, dict) else {}
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("work.validation_disk must be a mapping")
    unknown = set(raw) - {"enabled", "floor", "floors", "paths"}
    if unknown:
        raise ValueError("unknown work.validation_disk setting(s): " + ", ".join(sorted(unknown)))
    resolved = DiskSettings(
        enabled=validation_memory._bool(raw.get("enabled", True), source="validation disk enabled"),
        floor=str(raw.get("floor", DiskSettings.floor)),
        floors={str(k): str(v) for k, v in (raw.get("floors") or {}).items()},
        paths={str(k): str(v) for k, v in (raw.get("paths") or {}).items()},
    )
    env = os.environ.get("BH_VALIDATION_DISK_FLOOR")
    if env is not None:
        resolved = replace(resolved, floor=env, floors={})
    for key in (*resolved.floors, *resolved.paths):
        if key not in TARGETS:
            raise ValueError(f"unknown validation disk target {key!r}; expected one of {TARGETS}")
    for value in (resolved.floor, *resolved.floors.values()):
        validation_memory.parse_size(value, 1)  # fail fast on a malformed value
    return resolved


def default_paths(cfg: dict | None = None) -> dict[str, Path]:
    """Where a validation run writes by default, one path per target."""
    # Deliberately not beadhive.config: this runs in admission and only needs the three roots.
    home = Path(os.environ.get("BH_HOME") or os.environ.get("WS_HOME") or "~/.beadhive")
    home = home.expanduser()
    worktrees = (cfg or {}).get("worktrees") if isinstance(cfg, dict) else None
    worktree = (
        os.environ.get("BH_WORKTREES")
        or (worktrees.get("path") if isinstance(worktrees, dict) else None)
        or home / "worktrees"
    )
    uv_cache = os.environ.get("UV_CACHE_DIR")
    if not uv_cache:
        import platformdirs

        uv_cache = platformdirs.user_cache_dir("uv")
    return {
        "worktree": Path(worktree).expanduser(),
        "uv_cache": Path(uv_cache),
        "bh_home": home,
        "tmpdir": Path(tempfile.gettempdir()),
    }


def _existing(path: Path) -> Path:
    """The nearest existing ancestor: a not-yet-created root lives on its parent's filesystem."""
    current = Path(os.path.abspath(path))
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def check(
    policy: DiskSettings,
    paths: Mapping[str, Path],
    *,
    statvfs: StatVfs = os.statvfs,
) -> dict:
    """Return the admission record; raise :class:`DiskFloorBreach` when any target is short."""
    record: dict = {"enabled": policy.enabled, "floor": policy.floor, "targets": [], "breaches": []}
    if not policy.enabled:
        return record
    for target in TARGETS:
        path = Path(policy.paths.get(target) or paths[target])
        floor_text = policy.floors.get(target, policy.floor)
        probe = _existing(path)
        try:
            st = statvfs(str(probe))
        except OSError:
            continue  # an unmeasurable filesystem is skipped, never a false refusal
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        floor = validation_memory.parse_size(floor_text, total)
        entry = {
            "target": target,
            "path": str(path),
            "free_bytes": free,
            "total_bytes": total,
            "floor_bytes": floor,
        }
        record["targets"].append(entry)
        if floor and free < floor:
            record["breaches"].append(entry)
    if record["breaches"]:
        raise DiskFloorBreach(record)
    return record


def admit(cfg: dict, *, statvfs: StatVfs = os.statvfs, paths: Mapping[str, Path] | None = None):
    """Check the configured floors for ``cfg``; the record for the permit, or raise."""
    policy = settings(cfg)
    if not policy.enabled:
        return check(policy, {})
    return check(policy, default_paths(cfg) if paths is None else paths, statvfs=statvfs)


def hint() -> str:
    return _HINT
