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

Rate limit (bh-1o3o4b): a low disk that a clean cannot lift back over ``trigger_free`` would
otherwise repeat the clean at every admission.  Each clean records, per cache directory, when it
ran and how many bytes of free space it gained (``$BH_HOME/validation/uv-reclaim.json``).  Within
``BH_VALIDATION_UV_RECLAIM_INTERVAL`` seconds (default 6 h; ``0`` turns the limit off) of that
record the cache is skipped while there is room to spare.  The room needed is the
``work.validation_disk`` floor of the cache's own filesystem (the default floor when none is set),
plus, when that clean gained at least ``BH_VALIDATION_UV_RECLAIM_MIN_FREED`` (default ``1G``), as
much again as it gained: a clean needs a quiet host, so one worth having is not put off until the
run that needs it is refused.  A missing, unreadable, malformed or future-dated record is ignored.

Configuration is ``work.validation_uv_reclaim``; ``BH_VALIDATION_UV_RECLAIM=0`` disables it for
one invocation.  The runner, ``statvfs``, the repo root, the slot root, the process scan, the
clock, the record's path and the filesystem identity of a path are injectable.
"""

from __future__ import annotations

import contextlib
import fcntl
import glob
import json
import math
import os
import subprocess
import tempfile
import time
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
#: Seconds a clean suppresses the next one of the same cache; ``0`` turns the limit off.
INTERVAL_ENV = "BH_VALIDATION_UV_RECLAIM_INTERVAL"
DEFAULT_INTERVAL_SECONDS = 6 * 3600
#: A clean that gained at least this much is worth repeating early, when room runs short.
MIN_FREED_ENV = "BH_VALIDATION_UV_RECLAIM_MIN_FREED"
DEFAULT_MIN_FREED = "1G"
#: Record statuses of a clean that ran.
RECORDED = frozenset({"ok", "failed", "timeout"})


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


def interval_seconds() -> float:
    """The rate-limit interval; an unusable override turns the limit off (costs a clean only)."""
    raw = os.environ.get(INTERVAL_ENV, "").strip()
    if not raw:
        return DEFAULT_INTERVAL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return 0
    return value if math.isfinite(value) and value > 0 else 0


def _min_freed(total: int) -> int:
    """The worth-repeating yield; an unusable override reads as the default."""
    raw = os.environ.get(MIN_FREED_ENV, "").strip() or DEFAULT_MIN_FREED
    try:
        return validation_memory.parse_size(raw, total)
    except ValueError:
        return validation_memory.parse_size(DEFAULT_MIN_FREED, total)


def _device(path: Path) -> int:
    return os.stat(validation_disk._existing(path)).st_dev


def _cache_floor(
    cfg: dict,
    paths: Mapping[str, Path],
    cache_dir: Path,
    total: int,
    device: Callable[[Path], object],
) -> int:
    """The ``work.validation_disk`` floor on ``cache_dir``'s filesystem: below it a run is refused.

    The largest floor of the targets there; a target that cannot be located counts.  With no
    floor in force the default one still says when the disk is too full to leave alone."""
    policy = validation_disk.settings(cfg)
    floors = []
    if policy.enabled:
        here = device(cache_dir)
        for target in validation_disk.TARGETS:
            path = policy.paths.get(target) or paths.get(target)
            if path is None:
                continue
            with contextlib.suppress(OSError):
                if device(Path(path)) != here:
                    continue
            floor = policy.floors.get(target, policy.floor)
            floors.append(validation_memory.parse_size(floor, total))
    default = validation_memory.parse_size(validation_disk.DiskSettings.floor, total)
    return max(floors, default=0) or default


def read_records(path: Path) -> dict:
    """The per-cache clean records; a missing, unreadable or malformed file reads as none."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def recent_clean(records: Mapping, cache_dir: Path, *, now: float, interval: float):
    """``(age_seconds, freed_bytes, status)`` of a usable record inside the interval."""
    entry = records.get(str(cache_dir))
    if not isinstance(entry, dict):
        return None
    values = (entry.get("cleaned_at"), entry.get("freed_bytes"))
    status = entry.get("status")
    if not isinstance(status, str) or status not in RECORDED:
        return None
    # Bounded: a huge integer would overflow the arithmetic below on every admission.
    if not all(type(v) in (int, float) and 0 <= v < 1e18 for v in values):
        return None
    age = now - values[0]
    return (age, int(values[1]), status) if 0 <= age < interval else None


def write_record(path: Path, cache_dir: Path, *, now: float, freed: int, status: str) -> None:
    """Record one clean, atomically; a failure only means the next admission cleans again."""
    records = read_records(path)
    records[str(cache_dir)] = {"cleaned_at": now, "freed_bytes": freed, "status": status}
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent, prefix=".uv-reclaim-") as scratch:
            staged = Path(scratch) / path.name
            staged.write_text(json.dumps(records), encoding="utf-8")
            os.replace(staged, path)


def _size(value: int) -> str:
    return f"{value / 1024**3:.1f}G"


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
    clock: Callable[[], float] = time.time,
    state_path: Path | None = None,
    device: Callable[[Path], object] = _device,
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

    A cache cleaned within the rate-limit interval, with room to spare (see the module
    docstring), is skipped with a ``skipped`` record and one ``echo`` line.  ``state_path`` holds
    those records; by default it is under the ``bh_home`` path, and without either nothing is
    remembered.
    """
    try:
        policy = settings(cfg)
        if not policy.enabled:
            return None
        resolved = validation_disk.default_paths(cfg) if paths is None else paths
        if managed_caches is None:
            managed_caches = cache_locality.colocated_caches("uv") if paths is None else ()
        if state_path is None and "bh_home" in resolved:
            state_path = resolved["bh_home"] / "validation" / "uv-reclaim.json"
        due: list[tuple[Path, int, int]] = []
        for cache_dir in dict.fromkeys(
            Path(os.path.realpath(p)) for p in (resolved["uv_cache"], *managed_caches)
        ):
            probe = validation_disk._existing(cache_dir)
            st = statvfs(str(probe))
            total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
            trigger = validation_memory.parse_size(policy.trigger_free, total)
            if trigger and free < trigger and cache_dir.is_dir():
                due.append((cache_dir, free, total))
        if not due:
            return None
        free = min(free for _cache, free, _total in due)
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
            interval = interval_seconds()
            for cache_dir, cache_free, total in due:
                # Read under the locks, so a clean a peer just finished counts.
                recent = None
                if state_path is not None:
                    recent = recent_clean(
                        read_records(state_path), cache_dir, now=clock(), interval=interval
                    )
                if recent is not None:
                    needed = _cache_floor(cfg, resolved, cache_dir, total, device)
                    if recent[1] >= _min_freed(total):
                        needed += recent[1]
                    if cache_free < needed:
                        recent = None
                if recent is not None:
                    age, freed, status = recent
                    ago, limit = f"{age / 60:.0f} min ago", f"{interval / 60:.0f} min"
                    if status == "ok":
                        low = ""
                        if freed < _min_freed(total):
                            low = f", under {_size(_min_freed(total))}"
                        did = f"was cleaned {ago} and freed {_size(freed)}{low}"
                    else:
                        ended = "timed out" if status == "timeout" else "failed"
                        did = f"had a clean {ago} that {ended}"
                    note = f"the uv cache {cache_dir} {did}; next after {limit}"
                    if echo is not None:
                        echo(f"  → uv cache reclaim skipped: {note}")
                    record = {
                        "packages": list(packages or policy.extra_packages),
                        "cache_dir": str(cache_dir),
                        "status": "skipped",
                        "note": note,
                    }
                elif cache_busy(cache_dir):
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
                    # "skipped" and "unavailable" ran no uv: nothing to rate-limit.
                    if state_path is not None and record["status"] in RECORDED:
                        with contextlib.suppress(OSError):  # unmeasured: not remembered
                            st = statvfs(str(validation_disk._existing(cache_dir)))
                            freed = max(0, st.f_bavail * st.f_frsize - cache_free)
                            record["freed_bytes"] = freed
                            write_record(
                                state_path,
                                cache_dir,
                                now=clock(),
                                freed=freed,
                                status=record["status"],
                            )
                record["free_before_bytes"] = cache_free
                records.append(record)
        if len(records) == 1:
            return records[0]
        # A failure outranks a deferral, which outranks a rate-limit skip.
        rank = {"ok": 0, "skipped": 1, "deferred": 2}
        worst = max((r["status"] for r in records), key=lambda s: rank.get(s, 3))
        return {"status": worst, "caches": records}
    except Exception as exc:  # reclaim is best-effort; admission must still decide on the floor
        return {"status": "error", "note": f"{type(exc).__name__}: {exc}"}
