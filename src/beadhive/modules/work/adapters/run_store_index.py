"""SQLite index run-record store: an opt-in :class:`RunRecordStore` wrapping the filesystem one.

The filesystem adapter answers :meth:`~RunRecordStore.runs` and :meth:`~RunRecordStore.latest_run`
by listing and reading every manifest below ``runs/`` (21.5k of them on the factory, December
2026). This adapter keeps a derived index of each manifest's lookup fields in one SQLite file
and answers those two lookups from it; every other operation is the wrapped store's, unchanged.
Chosen by the host-scoped ``work.validation_run_store`` key (``sqlite``; the default stays
``filesystem``) in ``validation_records.run_store_at``, the one composition point (bh-p65vt6).

**The manifests stay the truth and the audit trail.** Writes go to the wrapped store first and
only then to the index, in the same call; a write the index cannot take is dropped, never
raised, because the verification below repairs it. Nothing here deletes, moves or rewrites a
manifest: the adapter and :meth:`SqliteIndexRunStore.rebuild` only *read* the ``runs/`` layout
(``open`` for reading, ``fstat``, ``scandir``), and every file they write is the index's own.

**Every answer is verified before it is returned.** One lookup:

1. *Whole-store freshness.* The ``runs/`` directory is listed (names only, no ``stat``; about
   17 ms for 21.5k entries) and its fingerprint (entry count and a digest of the sorted names)
   is compared with the one the index last reconciled against. A mismatch means the store
   gained or lost run directories the index has not seen, for example runs written by an older
   bh that has no index, so the index reads the new manifests and drops rows whose directory
   is gone (a released claim) before it answers.
2. *Unsettled runs.* A row whose run is not settled (lifecycle neither ``completed`` nor
   ``abandoned``, a directory without a readable manifest yet, or a field the index cannot
   store) is re-checked against :class:`ManifestIdentity` on every lookup and re-read when it
   changed. A settled run's lookup fields never change: the only manifest rewrites after a run
   ends attach summary, priority, memory and artifact metadata (``validation_records``), so a
   settled row is current for selection even when an older bh rewrote its manifest.
3. *Candidates.* The rows matching the query are selected in one read transaction, only while
   the index still records this lookup's listing and holds one row per listed directory (else
   the lookup is taken again, and the row count also exposes a lost row). Each candidate's
   manifest is
   opened, ``fstat``-ed and parsed; its identity must equal the row's, else the row is stale
   and is repaired and the lookup is taken again. The returned manifests are the files' current
   contents, filtered by :meth:`RunQuery.matches` exactly as the scan filters them.

A missing, truncated, unreadable or foreign index answers through the wrapped scan, and is
repaired: a missing or empty index is built from the manifests by step 1, a corrupt one is
removed under an exclusive lock and rebuilt. A query the index cannot answer exactly (a
``RunQuery`` with no constraint, a non-string or unencodable value, or one that selects most of
the store) is the wrapped store's too, so the answer is always the filesystem adapter's.

**Concurrency.** Several bh processes write at once. The index is in WAL mode with a busy
timeout; every row write re-reads the manifest inside the index's own write transaction, so the
last transaction to commit always records the manifest current when it read it, and upserts are
idempotent. A ``.lock`` file beside the index is held shared by every connection and exclusively
only while a corrupt index is removed, so no process ever opens a new index beside an old WAL.

Creating the schema takes turns on a second file, ``.create.lock`` (bh-4a4new): SQLite answers
``PRAGMA journal_mode = WAL`` with ``SQLITE_BUSY`` at once, without the busy timeout, while
another connection holds the new file's write lock. Only a connection that finds no schema takes
it, and it looks again once it has the turn. The order is always ``.lock`` then ``.create.lock``
and ``.lock`` is never upgraded in place, so the two cannot deadlock: removal wants only
``.lock``, and whoever holds the turn already has its shared ``.lock`` and wants no other flock.

Stdlib only (``sqlite3``, ``fcntl``); it never resolves a hive and never reads a clock.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..contracts.run_store import QUERY_FIELDS, ManifestIdentity, RunQuery, RunRecordStore
from ..domain.run_records import run_order_key
from .run_store_fs import MANIFEST_NAME, control_runs_dir

INDEX_DIRNAME = "index"
INDEX_NAME = "runs.sqlite3"
#: Bumped whenever the table layout changes; an index of another version is rebuilt. Version 2
#: stores the manifest identity as decimal TEXT (version 1's INTEGER columns overflowed on an
#: identity int of 2**63 or more, such as a large inode on some filesystems).
SCHEMA_VERSION = "2"
#: How long one SQLite statement of a write or a rebuild waits on another process's write lock.
BUSY_TIMEOUT_MS = 5000
#: The same for a lookup, which has the scan to fall back on: the first statement that waits this
#: long ends the lookup.
LOOKUP_BUSY_TIMEOUT_MS = 250
#: Lifecycles after which a run's lookup fields never change again.
SETTLED_LIFECYCLES = frozenset({"completed", "abandoned"})
#: Lookups re-taken after repairing stale candidates before the scan answers instead.
LOOKUP_ATTEMPTS = 3
#: A query selecting more than this many rows AND more than half the store is the scan's: the
#: wrapped adapter's own scope cache reads a broad answer faster than one ``open`` per row.
BROAD_QUERY_ROWS = 256

_INDEXED, _PENDING, _OPAQUE = "indexed", "pending", "opaque"
#: SQLite primary result codes that mean the file is not a usable database (rebuild it).
_CORRUPT_CODES = frozenset({11, 26})  # SQLITE_CORRUPT, SQLITE_NOTADB

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS runs ("
    " run_id TEXT PRIMARY KEY,"
    " state TEXT NOT NULL,"
    " settled INTEGER NOT NULL,"
    + "".join(f" {field} TEXT," for field in QUERY_FIELDS)
    # The identity is decimal TEXT, not INTEGER: SQLite integers are signed 64-bit, and an
    # ``st_dev`` / ``st_ino`` may not fit. The same ``str`` mapping is stored and compared.
    + " device TEXT, inode TEXT, mtime_ns TEXT, ctime_ns TEXT, size TEXT)",
    "CREATE INDEX IF NOT EXISTS runs_by_key ON runs (command_hash, tree)",
    "CREATE INDEX IF NOT EXISTS runs_by_lifecycle ON runs (lifecycle)",
    "CREATE INDEX IF NOT EXISTS runs_by_bead ON runs (bead)",
    "CREATE INDEX IF NOT EXISTS runs_unsettled ON runs (settled) WHERE settled = 0",
)
_IDENTITY = ("device", "inode", "mtime_ns", "ctime_ns", "size")
_IDENTITY_COLUMNS = ", ".join(_IDENTITY)
_COLUMNS = ("run_id", "state", "settled", *QUERY_FIELDS, *_IDENTITY)
_UPSERT = (
    f"INSERT INTO runs ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' for _ in _COLUMNS)}) "
    "ON CONFLICT (run_id) DO UPDATE SET "
    + ", ".join(f"{column} = excluded.{column}" for column in _COLUMNS[1:])
)
_INSERT_ABSENT = (
    f"INSERT OR IGNORE INTO runs ({', '.join(_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _COLUMNS)})"
)


def default_index_path(validation_root: Path) -> Path:
    """Where the index lives for a store: beside the manifests it derives from."""
    return Path(validation_root) / INDEX_DIRNAME / INDEX_NAME


class IndexUnusable(Exception):
    """The index file exists but is not this adapter's index (corrupt, foreign or old)."""


@dataclass(frozen=True, slots=True)
class _Row:
    """One ``runs/`` directory as the index records it."""

    run_id: str
    state: str
    settled: bool
    fields: tuple[str | None, ...]
    identity: ManifestIdentity | None

    def values(self) -> tuple:
        recorded = _identity_text(self.identity)
        return (self.run_id, self.state, int(self.settled), *self.fields, *recorded)


@dataclass(frozen=True, slots=True)
class Discrepancy:
    """One way the index disagrees with the manifests (:meth:`SqliteIndexRunStore.verify`)."""

    run_id: str
    #: ``unindexed`` (a directory with no row), ``orphaned`` (a row with no directory),
    #: ``stale`` (a row whose lookup fields differ from its manifest's) or ``outdated`` (fields
    #: right, identity old: a settled manifest's metadata was rewritten without the index; the
    #: row is re-read the next time it answers a lookup).
    problem: str


def _identity_of(st: os.stat_result) -> ManifestIdentity:
    return ManifestIdentity(st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _identity_text(identity: ManifestIdentity | None) -> tuple[str | None, ...]:
    """The identity as the index stores it: exact decimal text, whatever the ints' size."""
    if identity is None:
        return (None,) * len(_IDENTITY)
    return tuple(str(getattr(identity, field)) for field in _IDENTITY)


def _identity_from(values: Iterable[object]) -> ManifestIdentity | None:
    """The identity a row recorded; ``None`` (never equal to a file's) when absent or garbled."""
    device, inode, mtime_ns, ctime_ns, size = values
    if device is None:
        return None
    try:
        return ManifestIdentity(int(device), int(inode), int(mtime_ns), int(ctime_ns), int(size))
    except (TypeError, ValueError):  # a hand-edited row: it reads as stale and is repaired
        return None


def _storable(value: object) -> bool:
    """Whether ``value`` binds to SQLite TEXT and compares there exactly as Python compares it."""
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate from a JSON escape
        return False
    return True


def _row_for(run_id: str, manifest: Mapping[str, object] | None, identity) -> _Row:
    """The index row for one directory: its manifest (or ``None``) at ``identity``."""
    if manifest is None:
        return _Row(run_id, _PENDING, False, (None,) * len(QUERY_FIELDS), identity)
    raw = [manifest.get(field) for field in QUERY_FIELDS]
    # A non-string value equals no query string, exactly as NULL matches no ``=``; a string
    # SQLite cannot hold makes the row a candidate for every query (filtered on the manifest).
    if any(isinstance(value, str) and not _storable(value) for value in raw):
        return _Row(run_id, _OPAQUE, False, (None,) * len(QUERY_FIELDS), identity)
    fields = tuple(value if isinstance(value, str) else None for value in raw)
    settled = manifest.get("lifecycle") in SETTLED_LIFECYCLES
    return _Row(run_id, _INDEXED, settled, fields, identity)


def _is_corrupt(exc: sqlite3.Error) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return isinstance(code, int) and (code & 0xFF) in _CORRUPT_CODES


@dataclass(frozen=True, slots=True)
class DriftSample:
    """Result of :meth:`SqliteIndexRunStore.sample_drift`: a bounded, read-only comparison."""

    #: Run directories on disk and rows in the index (both full counts, names only).
    on_disk: int
    indexed: int
    #: How many rows had their manifest re-read and compared (at most the requested limit).
    sampled: int
    #: Every disagreement found: all unindexed and orphaned names, plus the sampled mismatches.
    discrepancies: tuple[Discrepancy, ...]

    @property
    def consistent(self) -> bool:
        return not self.discrepancies


def stride_sample(run_ids: list[str], limit: int) -> list[str]:
    """Deterministic default sampler: ``limit`` evenly spaced ids from the sorted ``run_ids``."""
    if limit <= 0:
        return []
    if len(run_ids) <= limit:
        return list(run_ids)
    step = len(run_ids) / limit
    return [run_ids[int(i * step)] for i in range(limit)]


class SqliteIndexRunStore:
    """The filesystem store with an SQLite index over its manifests (see the module docstring)."""

    def __init__(
        self,
        inner: RunRecordStore,
        *,
        validation_root: Path,
        index_path: Path | None = None,
    ) -> None:
        self.inner = inner
        self.root = Path(validation_root)
        self.index_path = (
            Path(index_path) if index_path is not None else default_index_path(self.root)
        )

    # ---- delegated operations ----------------------------------------------------------------

    @property
    def runs_dir(self) -> Path:
        return control_runs_dir(self.root)

    def transaction(self):
        return self.inner.transaction()

    def claim_run(self, run_id: str) -> bool | None:
        return self.inner.claim_run(run_id)

    def release_run(self, run_id: str) -> None:
        self.inner.release_run(run_id)

    def read_run(self, run_id: str) -> dict | None:
        return self.inner.read_run(run_id)

    def has_runs(self) -> bool:
        return self.inner.has_runs()

    def manifest_identity(self, run_id: str) -> ManifestIdentity | None:
        return self.inner.manifest_identity(run_id)

    def mark_active(self, run_id: str) -> None:
        self.inner.mark_active(run_id)

    def clear_active(self, run_id: str) -> None:
        self.inner.clear_active(run_id)

    def migrate_legacy_active(self) -> int:
        return self.inner.migrate_legacy_active()

    def record_use(self, value: Mapping[str, object]) -> dict | None:
        return self.inner.record_use(value)

    def record_bypass(self, value: Mapping[str, object]) -> dict | None:
        return self.inner.record_bypass(value)

    def verdict_run_ids(self) -> set[str] | None:
        return self.inner.verdict_run_ids()

    # ---- writes: the manifest first, then the index -------------------------------------------

    def write_manifest(self, manifest: Mapping[str, object]) -> None:
        self.inner.write_manifest(manifest)
        self._index((str(manifest["run_id"]),))

    def import_manifest(self, manifest: Mapping[str, object]) -> bool:
        written = self.inner.import_manifest(manifest)
        if written:
            self._index((str(manifest["run_id"]),))
        return written

    def _index(self, run_ids: Iterable[str]) -> None:
        """Record the runs' current manifests; best effort (verification repairs a miss)."""
        try:
            with self._connect() as db:
                self._upsert_current(db, run_ids)
        except sqlite3.Error as exc:
            if _is_corrupt(exc):
                self._reset(blocking=False)
        except (OSError, OverflowError, IndexUnusable):
            # OverflowError: a value sqlite3 cannot bind. The manifest has landed; the row is
            # dropped and the next lookup's verification (or the scan) answers for it.
            pass

    # ---- lookups -----------------------------------------------------------------------------

    def runs(self, query: RunQuery | None = None) -> list[dict]:
        found = self._lookup(query)
        return self.inner.runs(query) if found is None else found

    def latest_run(self, query: RunQuery) -> dict | None:
        found = self._lookup(query)
        if found is None:
            return self.inner.latest_run(query)
        return max(found, key=run_order_key, default=None)

    def _lookup(self, query: RunQuery | None) -> list[dict] | None:
        """The verified answer from the index, or ``None`` when the scan must answer."""
        where = _where(query)
        if where is None:
            return None
        for repaired in (False, True):
            try:
                with self._connect(LOOKUP_BUSY_TIMEOUT_MS) as db:
                    return self._answer(db, query, where)
            except sqlite3.Error as exc:
                if repaired or not _is_corrupt(exc) or not self._reset(blocking=False):
                    return None
            except IndexUnusable:
                if repaired or not self._reset(blocking=False):
                    return None
            except (OSError, OverflowError):  # OverflowError: a value sqlite3 cannot bind
                return None
        return None

    def _answer(self, db: sqlite3.Connection, query, where) -> list[dict] | None:
        clause, params = where
        for _ in range(LOOKUP_ATTEMPTS):
            names = self._listing()
            if names is None:
                return None
            if not self._reconcile(db, names):
                return None
            self._refresh_unsettled(db)
            with _reading(db):
                # One snapshot: another process may have reconciled an older listing, or
                # changed rows, since this one did.
                if not self._current(db, names):
                    continue
                rows = db.execute(
                    f"SELECT run_id, {_IDENTITY_COLUMNS} FROM runs WHERE "
                    f"(state = '{_INDEXED}' AND {clause}) OR state = '{_OPAQUE}' ORDER BY run_id",
                    params,
                ).fetchall()
            if len(rows) > BROAD_QUERY_ROWS and 2 * len(rows) > len(names):
                return None
            found: list[dict] = []
            stale: list[str] = []
            for run_id, *identity in rows:
                current, manifest = self._read(run_id)
                if manifest is None or current != _identity_from(identity):
                    stale.append(run_id)
                elif query.matches(manifest):
                    found.append(manifest)
            if not stale:
                return found
            self._upsert_current(db, stale)
        return None

    # ---- freshness ---------------------------------------------------------------------------

    def _listing(self) -> list[str] | None:
        """Every run directory's name, sorted as the scan sorts them; ``None`` when unreadable."""
        try:
            with os.scandir(self.runs_dir) as entries:
                return sorted(entry.name for entry in entries if entry.is_dir())
        except FileNotFoundError:
            return []
        except OSError:
            return None

    @staticmethod
    def _fingerprint(names: list[str]) -> str | None:
        try:
            joined = "\0".join(names).encode("utf-8")
        except UnicodeEncodeError:  # an undecodable directory name: the scan answers
            return None
        return f"{len(names)}:{hashlib.blake2b(joined, digest_size=16).hexdigest()}"

    def _current(self, db: sqlite3.Connection, names: list[str]) -> bool:
        """Whether the index was last reconciled to ``names`` and still has that many rows."""
        (count,) = db.execute("SELECT COUNT(*) FROM runs").fetchone()
        return count == len(names) and _meta(db, "listing") == self._fingerprint(names)

    def _reconcile(self, db: sqlite3.Connection, names: list[str]) -> bool:
        """Make the index cover ``names``: read unseen runs, drop rows of vanished directories.

        ``False`` when a name cannot be indexed (the scan answers). The unseen manifests are
        read before the write transaction, so a first build does not hold the write lock while
        it reads the whole store; inside it, the set is recomputed, so a row another process
        dropped meanwhile is read again rather than lost. ``names`` was listed before the
        transaction, so a row outside it is dropped only if its directory is really gone: it may
        be a run another process added since. The recorded fingerprint is that of ``names``."""
        fingerprint = self._fingerprint(names)
        if fingerprint is None:
            return False
        if self._current(db, names):
            return True
        known = {run_id for (run_id,) in db.execute("SELECT run_id FROM runs")}
        listed = set(names)
        unseen = {name: self._row(name) for name in names if name not in known}
        with _writing(db):
            known = {run_id for (run_id,) in db.execute("SELECT run_id FROM runs")}
            gone = [(r,) for r in known - listed if not os.path.isdir(self.runs_dir / r)]
            db.executemany("DELETE FROM runs WHERE run_id = ?", gone)
            db.executemany(
                _INSERT_ABSENT,
                [(unseen.get(name) or self._row(name)).values() for name in sorted(listed - known)],
            )
            _set_meta(db, "listing", fingerprint)
        return True

    def _refresh_unsettled(self, db: sqlite3.Connection) -> None:
        """Re-read every unsettled row whose manifest identity changed since it was indexed."""
        changed = [
            run_id
            for run_id, *identity in db.execute(
                f"SELECT run_id, {_IDENTITY_COLUMNS} FROM runs WHERE settled = 0"
            ).fetchall()
            if self._stat(run_id) != _identity_from(identity)
        ]
        if changed:
            self._upsert_current(db, changed)

    def _upsert_current(self, db: sqlite3.Connection, run_ids: Iterable[str]) -> None:
        """Record each run's manifest as read *inside* the write transaction (last commit wins
        with the then-current manifest, so concurrent writers converge)."""
        with _writing(db):
            for run_id in run_ids:
                if os.path.isdir(self.runs_dir / run_id):
                    db.execute(_UPSERT, self._row(run_id).values())
                else:
                    db.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))

    # ---- reading manifests (read-only) -------------------------------------------------------

    def _manifest(self, run_id: str) -> str:
        return os.path.join(self.runs_dir, run_id, MANIFEST_NAME)

    def _stat(self, run_id: str) -> ManifestIdentity | None:
        try:
            st = os.stat(self._manifest(run_id))
        except OSError:
            return None
        return _identity_of(st) if stat.S_ISREG(st.st_mode) else None

    def _read(self, run_id: str) -> tuple[ManifestIdentity | None, dict | None]:
        """The manifest and the identity of exactly the version read; the scan's acceptance
        rules (a regular file holding a JSON object for this run, decoded as ``read_text``
        decodes it). A file with unusable content still reports its identity, so it is re-read
        only once it changes. A failed read (``OSError``, such as too many open files) says
        nothing about the content and reports no identity, so the next check reads it again. A
        special file is never opened (the scan skips it too)."""
        path = self._manifest(run_id)
        identity = self._stat(run_id)
        if identity is None:
            return None, None
        try:
            with open(path) as stream:
                st = os.fstat(stream.fileno())
                if not stat.S_ISREG(st.st_mode):
                    return None, None
                identity = _identity_of(st)
                text = stream.read()
        except OSError:
            return None, None
        except ValueError:
            return identity, None
        try:
            value = json.loads(text)
        except ValueError:
            return identity, None
        if not isinstance(value, dict) or value.get("run_id") != run_id:
            return identity, None
        return identity, value

    def _row(self, run_id: str) -> _Row:
        identity, manifest = self._read(run_id)
        return _row_for(run_id, manifest, identity)

    # ---- the index file ----------------------------------------------------------------------

    @property
    def _lock_path(self) -> Path:
        return self.index_path.with_name(self.index_path.name + ".lock")

    @contextmanager
    def _connect(self, busy_ms: int = BUSY_TIMEOUT_MS) -> Iterator[sqlite3.Connection]:
        import fcntl

        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH)
            db = sqlite3.connect(self.index_path, timeout=busy_ms / 1000, isolation_level=None)
            try:
                db.execute(f"PRAGMA busy_timeout = {busy_ms}")
                # A derived cache: WAL's NORMAL sync never corrupts it, at worst it loses the
                # last commits on power loss, which verification and reconcile then redo.
                db.execute("PRAGMA synchronous = NORMAL")
                if not _has_schema(db):  # an existing index goes on without another lock
                    with self._creation_turn():
                        _ensure_schema(db)
                yield db
            finally:
                db.close()

    @contextmanager
    def _creation_turn(self) -> Iterator[None]:
        """Wait until no other connection is creating this index's schema (under ``.lock``)."""
        import fcntl

        with open(self.index_path.with_name(self.index_path.name + ".create.lock"), "a+") as turn:
            fcntl.flock(turn.fileno(), fcntl.LOCK_EX)
            yield

    def _reset(self, *, blocking: bool) -> bool:
        """Remove the index files under the exclusive lock; whether they were removed."""
        import fcntl

        try:
            self.index_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._lock_path, "a+") as lock:
                flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
                try:
                    fcntl.flock(lock.fileno(), flags)
                except OSError:
                    return False
                for suffix in ("", "-wal", "-shm"):
                    Path(f"{self.index_path}{suffix}").unlink(missing_ok=True)
        except OSError:
            return False
        return True

    # ---- maintenance -------------------------------------------------------------------------

    def rebuild(self) -> int:
        """Recreate the index from the manifests (read only); how many runs it indexed.

        Raises :class:`OSError` when the index cannot be removed or the store cannot be listed,
        and :class:`sqlite3.Error` when the new index cannot be written."""
        if not self._reset(blocking=True):
            raise OSError(f"cannot remove the run index at {self.index_path}")
        names = self._listing()
        if names is None:
            raise OSError(f"cannot list {self.runs_dir}")
        with self._connect() as db:
            if not self._reconcile(db, names):
                raise OSError(f"a run directory name below {self.runs_dir} cannot be indexed")
            (count,) = db.execute(
                f"SELECT COUNT(*) FROM runs WHERE state != '{_PENDING}'"
            ).fetchone()
        return int(count)

    def verify(self) -> list[Discrepancy]:
        """Every disagreement between the index and the manifests, read without repairing.

        A deep check (one ``open`` per run) for doctor and tests: an unindexed directory, a row
        with no directory, and a row whose recorded identity or fields differ from its manifest.
        """
        names = self._listing()
        if names is None:
            raise OSError(f"cannot list {self.runs_dir}")
        with self._connect() as db:
            recorded = {
                row[0]: row
                for row in db.execute(f"SELECT {', '.join(_COLUMNS)} FROM runs").fetchall()
            }
        found: list[Discrepancy] = []
        for name in names:
            row = recorded.pop(name, None)
            if row is None:
                found.append(Discrepancy(name, "unindexed"))
            elif (current := self._row(name).values()) != tuple(row):
                same_fields = current[: -len(_IDENTITY)] == tuple(row)[: -len(_IDENTITY)]
                found.append(Discrepancy(name, "outdated" if same_fields else "stale"))
        found.extend(Discrepancy(run_id, "orphaned") for run_id in sorted(recorded))
        return found

    def sample_drift(
        self,
        *,
        limit: int,
        pick: Callable[[list[str], int], Iterable[str]] = stride_sample,
    ) -> DriftSample | None:
        """A cheap, read-only drift check; ``None`` when no usable index file exists.

        Unlike :meth:`verify` this never creates, repairs or locks the index: it opens an
        existing file read only, compares the run directory names (one ``scandir``) with the
        indexed ids (every unindexed or orphaned name is reported), and re-reads at most
        ``limit`` manifests, chosen by ``pick(sorted_common_ids, limit)`` (deterministic by
        default), against their rows. Manifests are only opened for reading.
        """
        if not self.index_path.is_file():
            return None
        names = self._listing()
        if names is None:
            raise OSError(f"cannot list {self.runs_dir}")
        try:
            db = sqlite3.connect(
                f"file:{self.index_path}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_MS / 1000
            )
        except sqlite3.Error:
            return None
        try:
            if _meta(db, "schema") != SCHEMA_VERSION:
                return None
            recorded = {
                row[0]: tuple(row)
                for row in db.execute(f"SELECT {', '.join(_COLUMNS)} FROM runs").fetchall()
            }
        except sqlite3.Error:
            return None
        finally:
            db.close()
        on_disk = set(names)
        found = [Discrepancy(n, "unindexed") for n in names if n not in recorded]
        found += [Discrepancy(r, "orphaned") for r in sorted(recorded) if r not in on_disk]
        common = [n for n in names if n in recorded]
        chosen = list(pick(common, limit))[: max(limit, 0)]
        for name in chosen:
            if (current := self._row(name).values()) != recorded[name]:
                same = current[: -len(_IDENTITY)] == recorded[name][: -len(_IDENTITY)]
                found.append(Discrepancy(name, "outdated" if same else "stale"))
        return DriftSample(len(names), len(recorded), len(chosen), tuple(found))


def _where(query: RunQuery | None) -> tuple[str, tuple[str, ...]] | None:
    """The SQL filter equivalent to ``query``, or ``None`` when only the scan is exact."""
    if not isinstance(query, RunQuery):
        return None
    wanted = [(field, getattr(query, field)) for field in QUERY_FIELDS]
    wanted = [(field, value) for field, value in wanted if value is not None]
    if not wanted or not all(_storable(value) for _field, value in wanted):
        return None
    return " AND ".join(f"{field} = ?" for field, _ in wanted), tuple(v for _f, v in wanted)


def _has_schema(db: sqlite3.Connection) -> bool:
    """Whether the index holds this version's schema; :class:`IndexUnusable` for another's."""
    try:
        version = _meta(db, "schema")
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return False
    if version is not None and version != SCHEMA_VERSION:
        raise IndexUnusable(f"run index schema {version!r}, expected {SCHEMA_VERSION!r}")
    return version is not None


def _ensure_schema(db: sqlite3.Connection) -> None:
    """Create the schema unless the previous creation turn already did."""
    if _has_schema(db):
        return
    if db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchone()[
        0
    ] and not _has_table(db, "meta"):
        raise IndexUnusable("the run index file holds foreign tables")
    db.execute("PRAGMA journal_mode = WAL")
    with _writing(db):
        for statement in _SCHEMA:
            db.execute(statement)
        db.execute(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema', ?)", (SCHEMA_VERSION,)
        )
    if _meta(db, "schema") != SCHEMA_VERSION:
        raise IndexUnusable("run index schema changed underneath")


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def _meta(db: sqlite3.Connection, key: str) -> str | None:
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row is not None else None


def _set_meta(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


@contextmanager
def _writing(db: sqlite3.Connection) -> Iterator[None]:
    """One ``BEGIN IMMEDIATE`` write transaction (autocommit connection)."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


@contextmanager
def _reading(db: sqlite3.Connection) -> Iterator[None]:
    """One read transaction: every statement inside sees the same snapshot."""
    db.execute("BEGIN")
    try:
        yield
    finally:
        db.execute("COMMIT")
