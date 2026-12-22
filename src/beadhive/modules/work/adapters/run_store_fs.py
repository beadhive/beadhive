"""Filesystem run-record store: the default :class:`RunRecordStore` adapter.

The opt-in SQLite index adapter (``run_store_index``, bh-p65vt6) wraps this one and only reads
the layout below; every manifest is still written here.

The layout below one hive's ``<git-private>/validation`` root is the audit trail every bh version
reads, so this adapter owns it exactly as it was before the port existed (bh-987m0n pins the
bytes in ``tests/test_run_store_layout_golden.py``)::

    runs/<run-id>/manifest.json     one manifest per execution, replaced atomically
    active/<run-id>.json            derived liveness pointer for a running run
    uses/<use-id>.json              one gate decision each, created exclusively
    bypasses/<bypass-id>.json       one bypass decision each, created exclusively
    verdicts/**.json                the derived verdict index (validation_ledger writes it)
    .verdict-transaction.lock       the publication lock

Raw artifacts live apart, under the repo-private ``.bh/validation/runs/<run-id>/`` (or a
configured absolute root); :func:`artifact_runs_dir` and :func:`allocate_artifacts` own that
layout. Every other module reaches these files through this adapter's store or layout helpers
(``tests/unit/modules/work/test_run_store_boundary.py``).

The adapter depends only on the standard library, the work module's port and ordering policy,
and the state module's typed validation record; it never resolves a hive (the composition in
``validation_records.run_store`` passes the resolved root in).
"""

from __future__ import annotations

import json
import os
import secrets
import stat
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ...state import ValidationRecord, ValidationRecordService
from ..contracts.run_store import ManifestIdentity, RunQuery
from ..domain.run_records import run_order_key

RUNS_DIRNAME = "runs"
MANIFEST_NAME = "manifest.json"
ACTIVE_DIRNAME = "active"
USES_DIRNAME = "uses"
BYPASSES_DIRNAME = "bypasses"
VERDICTS_DIRNAME = "verdicts"
TRANSACTION_LOCK_NAME = ".verdict-transaction.lock"

_VERDICT_LOCKS_GUARD = threading.Lock()
_VERDICT_LOCKS: dict[str, threading.RLock] = {}

#: Parsed run manifests, keyed by path and validated against the file's identity, while a
#: :func:`manifest_cache` scope is open; ``None`` (the default) re-reads every manifest.
_MANIFEST_CACHE: dict[str, tuple[tuple[int, int, int, int, int], dict]] | None = None
_MANIFEST_CACHE_GUARD = threading.Lock()
_MANIFEST_CACHE_DEPTH = 0


# ---- layout ----------------------------------------------------------------------------------


def control_runs_dir(validation_root: Path) -> Path:
    """The manifests directory below one hive's git-private ``validation`` root."""
    return Path(validation_root) / RUNS_DIRNAME


def manifest_path(validation_root: Path, run_id: str) -> Path:
    return control_runs_dir(validation_root) / run_id / MANIFEST_NAME


def artifact_runs_dir(repo_private_root: Path) -> Path:
    """The default raw-artifact root below the repo-private ``.bh`` root."""
    return Path(repo_private_root) / "validation" / RUNS_DIRNAME


def allocate_artifacts(artifact_root: Path, run_id: str) -> dict | None:
    """Create one fresh, empty raw-artifact directory for a run, or safely miss."""
    directory = Path(artifact_root) / run_id
    reports = directory / "reports"
    try:
        reports.mkdir(parents=True, exist_ok=False)
    except (FileExistsError, OSError):
        return None
    return {
        "directory": str(directory),
        "reports": str(reports),
        "gate_log": str(directory / "gate.log"),
    }


# ---- primitives ------------------------------------------------------------------------------


def atomic_json(path: Path, value: Mapping) -> None:
    """Replace ``path`` with ``value`` as one sorted JSON line, never exposing a torn file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(value, sort_keys=True) + "\n")
    os.replace(tmp, path)


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(16)}"


def _thread_verdict_lock(root: Path) -> threading.RLock:
    key = os.path.abspath(root)
    with _VERDICT_LOCKS_GUARD:
        return _VERDICT_LOCKS.setdefault(key, threading.RLock())


@contextmanager
def verdict_transaction(root: Path | None) -> Iterator[bool]:
    """Serialize manifest publication with reconstruction of the derived verdict index.

    The manifest directory is authoritative, but an atomic pointer replace alone cannot stop a
    rebuild from publishing a stale snapshot over a concurrently completed run.  Every
    production manifest writer and both pointer writers therefore share this validation-root
    transaction lock.  The in-process lock is required in addition to ``flock`` because
    same-process flock semantics vary across supported kernels.

    Lock failure remains best-effort ledger failure: callers withhold the record/pointer and run
    validation normally.  The persistent lock file contains no decision data and is not an
    additional index.
    """
    if root is None:
        yield False
        return
    lock_path = root / TRANSACTION_LOCK_NAME
    thread_lock = _thread_verdict_lock(root)
    with thread_lock:
        try:
            root.mkdir(parents=True, exist_ok=True)
            stream = lock_path.open("a+")
        except OSError:
            yield False
            return
        try:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


class _UtcClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class _SilentNotifier:
    def completed(self, operation: str, identity: str, observed_at: datetime) -> None:
        return None


class _ManifestWriter:
    """State-module storage that publishes one manifest inside the verdict transaction."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self, run_id: str) -> ValidationRecord | None:  # pragma: no cover - write-only
        raise RuntimeError("manifest writer is write-only")

    def latest(self, query) -> ValidationRecord | None:  # pragma: no cover - write-only
        raise RuntimeError("manifest writer is write-only")

    def write(self, record: ValidationRecord) -> ValidationRecord:
        # <validation>/runs/<run-id>/manifest.json -> <validation>
        try:
            root = self._path.parents[2]
        except IndexError:
            raise OSError("validation manifest path has no validation root") from None
        with verdict_transaction(root) as locked:
            if not locked:
                raise OSError("validation verdict transaction lock is unavailable")
            atomic_json(self._path, record.to_mapping())
        return record


def write_manifest_file(path: Path, value: Mapping) -> None:
    """Persist one typed run fact through the state service and verdict transaction."""
    ValidationRecordService(
        storage=_ManifestWriter(path), clock=_UtcClock(), notifier=_SilentNotifier()
    ).write(ValidationRecord.from_mapping(value))


def read_manifest(path: Path | None, expected_run_id: str) -> dict | None:
    """Read one already-resolved manifest while preserving identity validation.

    Directory queries resolve the canonical Git-private root once and call this helper for each
    child.  Keeping path resolution out of this loop avoids two Git subprocesses per manifest;
    requiring the directory's run id here preserves the public reader's fail-closed semantics.
    """
    if path is None or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("run_id") == expected_run_id else None


@contextmanager
def manifest_cache() -> Iterator[None]:
    """Reuse parsed run manifests across directory scans for the duration of the block.

    One selective validation looks up a verdict per key, and each lookup scans every retained
    manifest (12,712 of them on the factory, December 2026: about 1.5 s a scan and 17 scans
    per `bh work check`, bh-ez4hp4). Inside this scope a manifest is parsed once and reused
    while its file identity (device, inode, mtime, ctime, size) is unchanged. Manifests are
    only ever replaced atomically (`atomic_json`), so a rewrite always presents a new identity
    and is re-read; new run directories are always seen because the listing itself is never
    cached. Scoped rather than global so a long-lived process does not keep every manifest
    resident. Nested scopes share the outermost cache."""
    global _MANIFEST_CACHE, _MANIFEST_CACHE_DEPTH
    with _MANIFEST_CACHE_GUARD:
        _MANIFEST_CACHE_DEPTH += 1
        if _MANIFEST_CACHE is None:
            _MANIFEST_CACHE = {}
    try:
        yield
    finally:
        with _MANIFEST_CACHE_GUARD:
            _MANIFEST_CACHE_DEPTH -= 1
            if _MANIFEST_CACHE_DEPTH == 0:
                _MANIFEST_CACHE = None


def _read_cached_manifest(
    path: str, expected_run_id: str, cache: dict[str, tuple[tuple[int, int, int, int, int], dict]]
) -> dict | None:
    """`read_manifest` through the scope cache; a fresh top-level copy on every call."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    identity = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    hit = cache.get(path)
    if hit is None or hit[0] != identity:
        value = read_manifest(Path(path), expected_run_id)
        if value is None:
            cache.pop(path, None)
            return None
        hit = cache[path] = (identity, value)
    value = hit[1]
    return dict(value) if value.get("run_id") == expected_run_id else None


def read_run_directory(directory: Path | None) -> list[dict]:
    """Read every authoritative manifest below an already-resolved runs directory."""
    if directory is None or not directory.is_dir():
        return []
    cache = _MANIFEST_CACHE
    if cache is None:
        return [
            value
            for child in sorted(directory.iterdir(), key=lambda path: path.name)
            if child.is_dir()
            and (value := read_manifest(child / MANIFEST_NAME, child.name)) is not None
        ]
    return [
        value
        for child in sorted(os.scandir(directory), key=lambda entry: entry.name)
        if child.is_dir()
        and (
            value := _read_cached_manifest(
                os.path.join(child.path, MANIFEST_NAME), child.name, cache
            )
        )
        is not None
    ]


def _create_exclusive(path: Path, value: Mapping) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.write("\n")


# ---- the store -------------------------------------------------------------------------------


class FilesystemRunStore:
    """A directory of manifests below one hive's git-private ``validation`` root."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    @property
    def runs_dir(self) -> Path:
        return control_runs_dir(self.root)

    def manifest_path(self, run_id: str) -> Path:
        return manifest_path(self.root, run_id)

    def transaction(self):
        return verdict_transaction(self.root)

    def claim_run(self, run_id: str) -> bool | None:
        try:
            (self.runs_dir / run_id).mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            return False
        except OSError:
            return None
        return True

    def release_run(self, run_id: str) -> None:
        try:
            (self.runs_dir / run_id).rmdir()
        except OSError:
            pass

    def write_manifest(self, manifest: Mapping[str, object]) -> None:
        write_manifest_file(self.manifest_path(str(manifest["run_id"])), manifest)

    def import_manifest(self, manifest: Mapping[str, object]) -> bool:
        path = self.manifest_path(str(manifest["run_id"]))
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            return False
        write_manifest_file(path, manifest)
        return True

    def read_run(self, run_id: str) -> dict | None:
        return read_manifest(self.manifest_path(run_id), run_id)

    def has_runs(self) -> bool:
        return self.runs_dir.is_dir()

    def runs(self, query: RunQuery | None = None) -> list[dict]:
        found = read_run_directory(self.runs_dir)
        return found if query is None else [value for value in found if query.matches(value)]

    def latest_run(self, query: RunQuery) -> dict | None:
        return max(self.runs(query), key=run_order_key, default=None)

    def manifest_identity(self, run_id: str) -> ManifestIdentity | None:
        try:
            st = os.stat(self.manifest_path(run_id))
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        return ManifestIdentity(st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)

    def mark_active(self, run_id: str) -> None:
        # Derived, reconstructable pointer.  It contains identity only, never lifecycle truth.
        atomic_json(self.root / ACTIVE_DIRNAME / f"{run_id}.json", {"schema": 1, "run_id": run_id})

    def clear_active(self, run_id: str) -> None:
        (self.root / ACTIVE_DIRNAME / f"{run_id}.json").unlink(missing_ok=True)

    def migrate_legacy_active(self) -> int:
        """Import 0.15.1 worktree-keyed markers as derived pointers only.

        A marker is linked only when its embedded ``run_id`` names a running manifest with
        matching ownership.  Otherwise it is ignored: active pointers can never manufacture or
        contradict authoritative lifecycle state.
        """
        active = self.root / ACTIVE_DIRNAME
        if not active.is_dir():
            return 0
        migrated = 0
        for path in list(active.iterdir()):
            if not path.is_file():
                continue
            try:
                value = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            run_id = value.get("run_id") if isinstance(value, dict) else None
            if not isinstance(run_id, str) or path.name == f"{run_id}.json":
                continue
            manifest = self.read_run(run_id)
            if manifest is None or manifest.get("lifecycle") != "running":
                continue
            owner = manifest.get("owner", {})
            if any(
                value.get(k) != owner.get(target)
                for k, target in (("host", "host"), ("pid", "pid"), ("pid_start", "start_token"))
            ):
                continue
            try:
                self.mark_active(run_id)
                path.unlink()
            except OSError:
                continue
            migrated += 1
        return migrated

    def record_use(self, value: Mapping[str, object]) -> dict | None:
        for _ in range(16):
            use_id = new_id("use")
            path = self.root / USES_DIRNAME / f"{use_id}.json"
            if path.exists():
                continue
            record = {"use_id": use_id, **value}
            try:
                # Exclusive create prevents the vanishingly unlikely id collision from overwriting.
                _create_exclusive(path, record)
            except FileExistsError:
                continue
            except OSError:
                return None
            return record
        return None

    def record_bypass(self, value: Mapping[str, object]) -> dict | None:
        for _ in range(16):
            bypass_id = new_id("bypass")
            path = self.root / BYPASSES_DIRNAME / f"{bypass_id}.json"
            record = {"schema": 1, "bypass_id": bypass_id, "status": "BYPASSED", **value}
            try:
                _create_exclusive(path, record)
            except FileExistsError:
                continue
            except OSError:
                return None
            return record
        return None

    def verdict_run_ids(self) -> set[str] | None:
        """Read canonical verdict pointers; malformed pointers fail retention closed."""
        verdicts = self.root / VERDICTS_DIRNAME
        if not verdicts.is_dir():
            return set()
        referenced: set[str] = set()
        for path in verdicts.rglob("*.json"):
            try:
                value = json.loads(path.read_text())
            except (OSError, ValueError):
                return None
            run_id = value.get("run_id") if isinstance(value, dict) else None
            if not isinstance(run_id, str) or not run_id:
                return None
            referenced.add(run_id)
        return referenced
