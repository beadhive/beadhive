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

Safety (bh-55z75u.3): ``uv cache clean`` must not race another uv user of the cache (an xdist
suite, a ``uv run``, a sync).  The reclaim therefore runs ONLY while the host is quiet, and holds
it quiet for the clean:

* every host validation slot lock (``<slot root>/slot-*``) and every configured lane lock
  (``quiesce_locks`` plus ``BH_VALIDATION_UV_RECLAIM_LOCKS``, ``os.pathsep``-separated) is taken
  exclusively and non-blocking, and held until the clean ends.  A run that starts meanwhile
  queues on its slot; one held lock skips the reclaim with a log line.  A lock held by this run's
  own launcher (a lane wrapper) skips it too: the holder cannot be told apart from a peer;
* on Linux, no other ``uv``/``uvx`` process of this user may be running (this process's own
  ancestors excepted);
* it never runs on CI (``CI`` or ``GITHUB_ACTIONS`` set): a runner is single-use;
* a cache whose own lock is held is skipped (:func:`cache_in_use`).  uv holds its cache lock
  shared for the whole life of every reader, ``uv run`` included, and ``uv cache clean`` waits for
  every holder.  A bh run started under ``uv run`` (``just release``, ``just bump``) holds the
  default cache itself, so its own clean of that cache waited out ``UV_LOCK_TIMEOUT`` (300 s) and
  then failed, once per quiet admission (bh-5ctrpz).

The co-located durable cache verify checkouts link from when the XDG cache is on another
filesystem (``$BH_HOME/framework-cache/uv``, bh-uy9pes) is reclaimed on the same terms, against
its own filesystem's free space.

Configuration is ``work.validation_uv_reclaim``; ``BH_VALIDATION_UV_RECLAIM=0`` disables it for
one invocation.  The runner, ``statvfs``, the repo root, the slot root and the process scan are
injectable.
"""

from __future__ import annotations

import contextlib
import fcntl
import glob
import os
import subprocess
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import cache_locality, validation_disk, validation_memory

Runner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]

#: Extra lock files that must be free for a reclaim, one invocation (``os.pathsep``-separated).
LOCKS_ENV = "BH_VALIDATION_UV_RECLAIM_LOCKS"
#: Process names that use the uv cache.
UV_PROCESS_NAMES = frozenset({"uv", "uvx"})
#: The lock file uv takes in its cache directory: shared by every reader for its whole life,
#: exclusive for ``uv cache clean``.
UV_CACHE_LOCK = ".lock"


@dataclass(frozen=True)
class ReclaimSettings:
    enabled: bool = True
    trigger_free: str = "30G"
    timeout_seconds: int = 600
    extra_packages: tuple[str, ...] = field(default_factory=tuple)
    quiesce_locks: tuple[str, ...] = field(default_factory=tuple)


def settings(cfg: dict) -> ReclaimSettings:
    """Resolve ``work.validation_uv_reclaim`` plus the ``BH_VALIDATION_UV_RECLAIM`` override."""
    work = cfg.get("work") if isinstance(cfg, dict) else None
    raw = work.get("validation_uv_reclaim", {}) if isinstance(work, dict) else {}
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ValueError("work.validation_uv_reclaim must be a mapping")
    known = {"enabled", "trigger_free", "timeout_seconds", "extra_packages", "quiesce_locks"}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(
            "unknown work.validation_uv_reclaim setting(s): " + ", ".join(sorted(unknown))
        )
    resolved = ReclaimSettings(
        enabled=validation_memory._bool(raw.get("enabled", True), source="uv reclaim enabled"),
        trigger_free=str(raw.get("trigger_free", ReclaimSettings.trigger_free)),
        timeout_seconds=int(raw.get("timeout_seconds", ReclaimSettings.timeout_seconds)),
        extra_packages=tuple(str(p) for p in raw.get("extra_packages") or ()),
        quiesce_locks=(
            *(str(p) for p in raw.get("quiesce_locks") or ()),
            *(p for p in os.environ.get(LOCKS_ENV, "").split(os.pathsep) if p.strip()),
        ),
    )
    if os.environ.get("BH_VALIDATION_UV_RECLAIM", "").strip().lower() in {"0", "off", "false"}:
        resolved = replace(resolved, enabled=False)
    if on_ci():
        resolved = replace(resolved, enabled=False)
    validation_memory.parse_size(resolved.trigger_free, 1)  # fail fast on a malformed value
    return resolved


def on_ci(env: Mapping[str, str] | None = None) -> bool:
    """A CI runner: ``CI`` or ``GITHUB_ACTIONS`` set to anything but an explicit false."""
    env = os.environ if env is None else env
    return any(
        env.get(name, "").strip().lower() not in {"", "0", "false", "no", "off"}
        for name in ("CI", "GITHUB_ACTIONS")
    )


def _ancestors() -> set[int]:
    """This process and its ancestors (Linux ``/proc``; just this pid elsewhere)."""
    pids, pid = set(), os.getpid()
    while pid > 0 and pid not in pids:
        pids.add(pid)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return pids


def other_uv_processes() -> list[int]:
    """Pids of this user's ``uv``/``uvx`` processes other than this process's ancestors.

    Linux only (``/proc``); elsewhere it finds none and the locks are the only guard.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    mine, uid, found = _ancestors(), os.getuid(), []
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) in mine:
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if comm in UV_PROCESS_NAMES:
            found.append(int(entry.name))
    return sorted(found)


def lock_files(slot_root: Path, extra: Sequence[str] = ()) -> list[Path]:
    """Every lock that must be free: the host slots that exist, then the configured lane locks."""
    slots = sorted(slot_root.glob("slot-*")) if slot_root.is_dir() else []
    return [*slots, *(Path(p).expanduser() for p in extra)]


@contextlib.contextmanager
def quiesced(locks: Sequence[Path]) -> Iterator[Path | None]:
    """Hold every lock exclusively for the block; yields the first busy lock, else ``None``.

    Non-blocking: a busy lock releases whatever was taken and yields it at once.  A lock file
    whose directory does not exist cannot be held by anyone and is skipped.
    """
    held: list[int] = []
    busy: Path | None = None
    try:
        for path in locks:
            if not path.parent.is_dir():
                continue
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                busy = path
                break
            held.append(fd)
        if busy is not None:
            for fd in held:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
            held = []
        yield busy
    finally:
        for fd in held:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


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


def cache_in_use(cache_dir: Path) -> bool:
    """Whether a running uv holds ``cache_dir``'s lock, so ``uv cache clean`` would wait on it.

    A non-blocking exclusive ``flock`` on the cache's lock file, dropped at once: it fails while
    any uv process (this run's own ``uv run`` ancestor included) holds the lock shared.  No lock
    file means no uv has used the cache.  Any other doubt reads as in use: a skipped clean only
    costs disk, a blocked one costs the run its lock wait."""
    try:
        fd = os.open(cache_dir / UV_CACHE_LOCK, os.O_RDONLY)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def maybe_reclaim(
    cfg: dict,
    *,
    slot_root: Path,
    statvfs: Callable[[str], os.statvfs_result] = os.statvfs,
    paths: Mapping[str, Path] | None = None,
    root: Path | None = None,
    runner: Runner = _run,
    uv_processes: Callable[[], Sequence[int]] = other_uv_processes,
    echo: Callable[[str], None] | None = None,
    managed_caches: Sequence[Path] | None = None,
    cache_busy: Callable[[Path], bool] = cache_in_use,
) -> dict | None:
    """Reclaim when the uv cache filesystem has less than ``trigger_free``; never raises.

    ``slot_root`` is the host validation slot directory (``validation_admission.slot_root()``).
    Only on a quiet host (see the module docstring): a held slot or lane lock, or another uv
    process, skips the reclaim with a ``deferred`` record and one ``echo`` line.  Returns the
    reclaim record, or ``None`` when disabled (CI included) or not needed.

    ``managed_caches`` are further uv caches to reclaim on the same terms, each against its own
    filesystem's free space; by default (live ``paths`` only) the co-located durable cache that
    verify checkouts use when the XDG cache is on another filesystem (bh-uy9pes).  With more
    than one cache due, the record lists each under ``caches``.

    ``cache_busy(cache_dir)`` (default :func:`cache_in_use`) skips one due cache whose lock a
    running uv holds, with a ``deferred`` record and one ``echo`` line, instead of letting
    ``uv cache clean`` wait for it.
    """
    try:
        policy = settings(cfg)
        if not policy.enabled:
            return None
        resolved = validation_disk.default_paths(cfg) if paths is None else paths
        if managed_caches is None:
            managed_caches = cache_locality.colocated_caches("uv") if paths is None else ()
        due: list[tuple[Path, int]] = []
        for cache_dir in dict.fromkeys(
            Path(os.path.realpath(p)) for p in (resolved["uv_cache"], *managed_caches)
        ):
            probe = validation_disk._existing(cache_dir)
            st = statvfs(str(probe))
            total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
            trigger = validation_memory.parse_size(policy.trigger_free, total)
            if trigger and free < trigger and cache_dir.is_dir():
                due.append((cache_dir, free))
        if not due:
            return None
        free = min(free for _cache, free in due)
        ws_root = root or find_workspace_root(Path.cwd())
        if ws_root is None and not policy.extra_packages:
            return {"status": "skipped", "note": "not inside a uv workspace"}
        packages = workspace_packages(ws_root, policy.extra_packages) if ws_root else []
        with quiesced(lock_files(slot_root, policy.quiesce_locks)) as busy:
            note = None
            if busy is not None:
                note = f"{busy} is held (another validation run or lane may be using uv)"
            elif others := list(uv_processes()):
                shown = ", ".join(str(p) for p in others[:5])
                note = f"other uv processes are running (pid {shown})"
            if note is not None:
                if echo is not None:
                    echo(f"  → uv cache reclaim skipped: {note}; it runs on a quiet host")
                return {"status": "deferred", "note": note, "free_before_bytes": free}
            records = []
            for cache_dir, cache_free in due:
                if cache_busy(cache_dir):
                    note = f"the uv cache {cache_dir} is in use (a running uv holds its lock)"
                    if echo is not None:
                        echo(f"  → uv cache reclaim skipped: {note}; it runs on a quiet host")
                    record = {
                        "packages": list(packages or policy.extra_packages),
                        "cache_dir": str(cache_dir),
                        "status": "deferred",
                        "note": note,
                    }
                else:
                    record = clean(
                        cache_dir,
                        packages or policy.extra_packages,
                        timeout=policy.timeout_seconds,
                        runner=runner,
                    )
                record["free_before_bytes"] = cache_free
                records.append(record)
        if len(records) == 1:
            return records[0]
        failed = [r["status"] for r in records if r["status"] != "ok"]
        return {"status": failed[0] if failed else "ok", "caches": records}
    except Exception as exc:  # reclaim is best-effort; admission must still decide on the floor
        return {"status": "error", "note": f"{type(exc).__name__}: {exc}"}
