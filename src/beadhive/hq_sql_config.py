"""Committed, ordered fleet configuration in the dedicated Dolt config database.

Publication and its ambiguous-commit recovery go through the HQ storage port (bh-x7xtc,
``docs/design/hq-storage-port-adr.md``): :func:`publish_documents` is one
``CommittedHistory.publish`` of a :func:`publication_changes` change set, and
:func:`confirmed_publication` is ``lookup_publication`` by the immutable publication UUID. The
Dolt adapter (``beadhive_hq_storage_dolt.DoltConfigHistory``, composed by
:func:`beadhive.hq_storage_composition.config_history`) owns those statements. Root keeps the
domain: document validation, beadyard identity, storage version, the host floor, and the
committed reads that verify a head (they still run root SQL on a reader cursor, because
``hq_sql_runtime``'s combined read hands its own cursor to :meth:`committed_snapshot_at`).

Strict recovery (ADR section 2, rule 4): ``Unknown`` is ``PublicationUnknown`` carrying the
ORIGINAL publication UUID and parent. ``NotConfirmed`` never authorises reissuing it, minting a
new UUID, or retrying against a refreshed parent. Initial seeding into the empty schema
(:meth:`SqlFleetConfigRevisionStore.initialize_snapshot`) is the separate bh-4shu3 contract.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import tomllib
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ruamel.yaml import YAML

from beadhive_hq_storage import (
    Applied,
    ChangeSet,
    CommittedHistory,
    Confirmed,
    Conflict,
    IntegrityViolation,
    InvalidRequest,
    NotProvisioned,
    OperationId,
    Revision,
    StorageError,
    Unknown,
)

from . import config_publish_signal
from .beadyard_identity import (
    DOCUMENT_PATH,
    BeadyardIdentityError,
    parse_document,
    validate_publication_identity,
)
from .dolt_server_version import refuse_unsupported_dolt_version
from .hq_document_validation import (
    FLEET_JSON_PATH,
    DocumentValidationError,
    check_publication_plugin_settings,
    validate_documents,
    validate_documents_memoized,
    validate_repair_carrier,
    with_fleet_json,
)
from .hq_sql_deadline import flock_until
from .hq_sql_transport import FnoxBroker, SqlTransportError, connect, hq_judged
from .hq_storage_composition import runtime_statements
from .modules.config.adapters import validation_verdicts
from .modules.config.domain.ports import (
    FleetConfigDocument,
    FleetConfigSnapshot,
    RawFleetConfigRevision,
    ordered_documents_digest,
)

TABLES = ("hq_config_meta", "hq_config_documents", "hq_config_publications")
_SCHEMA_COLUMNS = {
    "hq_config_meta": (
        ("singleton_id", "tinyint"),
        ("schema_version", "int"),
        ("backend_identity", "varchar(128)"),
        ("generation", "varchar(128)"),
        ("publication_sequence", "bigint unsigned"),
        ("publication_id", "char(36)"),
        ("documents_sha256", "char(64)"),
        ("document_count", "int unsigned"),
        ("initial_attempt_nonce", "char(36)"),
    ),
    "hq_config_documents": (
        ("path", "varchar(512)"),
        ("ordinal", "int unsigned"),
        ("kind", "varchar(32)"),
        ("content", "longblob"),
        ("content_sha256", "char(64)"),
    ),
    "hq_config_publications": (
        ("publication_id", "char(36)"),
        ("publication_sequence", "bigint unsigned"),
        ("generation", "varchar(128)"),
        ("expected_parent_revision", "varchar(128)"),
        ("documents_sha256", "char(64)"),
        ("document_count", "int unsigned"),
    ),
}
_SCHEMA_UNIQUE = {
    ("hq_config_meta", "singleton_id"),
    ("hq_config_documents", "path"),
    ("hq_config_documents", "ordinal"),
    ("hq_config_publications", "publication_id"),
    ("hq_config_publications", "publication_sequence"),
}
MAX_BYTES = 4 * 1024 * 1024
#: Verified documents of immutable earlier config commits (see ``committed_snapshot_at``).
_COMMITTED_CACHE: dict[tuple, tuple] = {}
_COMMITTED_CACHE_LIMIT = 16
PATH = re.compile(
    r"beadyard\.json|fleet\.yaml|fleet\.json|workspace(?:-[A-Za-z0-9_-]+)?\.toml|allowed_signers|"
    r"hosts/[A-Za-z0-9_-]+\.yaml|"
    r"hives/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.yaml"
)


class SqlConfigError(ValueError):
    """Committed configuration unavailable, inconsistent, or conflicted."""


class SqlConfigUnavailable(SqlConfigError):
    """The verified config reader could not be reached or answered (transient, bh-kjxe9).

    Only this subclass is retried and only it may degrade to a cached verified snapshot (the
    bounded-age hive-local copy, or the elected-tenure cache of :mod:`beadhive.hq_tenure_cache`
    where it is on). Verification refusals (rollback, fork, schema, identity, digest) stay
    plain :class:`SqlConfigError` and fail closed at once.
    """


class SqlConfigDocumentInvalid(SqlConfigError):
    """The committed documents were READ and their content is refused: schema, syntax, host-only
    values, or a secret in committed config. A verdict on the config itself (``config validate``
    exit 1), unlike the plain :class:`SqlConfigError` storage and integrity refusals (rollback,
    fork, digest, identity, size, carrier shape), which say nothing about the config's content."""


#: Bounded retry of a transient config read (bh-kjxe9): attempts in total, first backoff.
#: The backoff doubles per retry (0.25 s, then 0.5 s), so a dead reader costs at most
#: 0.75 s of sleep on top of the per-attempt connection deadline.
CONFIG_READ_ATTEMPTS = 3
CONFIG_READ_BACKOFF_S = 0.25
#: Process-level degraded snapshot per pinned binding: once a hive-local read has fallen back,
#: later reads in the same command reuse it until its age bound instead of retrying again.
_DEGRADED: dict[tuple, FleetConfigSnapshot] = {}
_degraded_warned: set[tuple] = set()


class SqlConfigDeadline(SqlConfigError):
    """The caller's deadline was spent before the config write was sent; nothing was written."""


def _require_time(deadline) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise SqlConfigDeadline("HQ config operation deadline exceeded before the write")


class PublicationUnknown(SqlConfigError):
    """DOLT_COMMIT may have succeeded; recover by immutable publication ID.

    The port's ``Unknown`` for a config publication. ``reason`` is its ``Unknown.reason``
    (``deadline`` / ``transport`` / ``commit``) when the port reported one, else ``None`` (the
    commit acknowledged but its readback failed)."""

    def __init__(self, publication_id: str, expected_revision: str, reason: str | None = None):
        self.publication_id = publication_id
        self.expected_revision = expected_revision
        self.reason = reason
        super().__init__(
            "configuration publication acknowledgment unknown; recover exact "
            f"publication {publication_id} against original parent {expected_revision}"
        )


@dataclass(frozen=True)
class PublicationRecovery:
    """A committed witness for the exact original publication, not a new CAS."""

    publication_id: str
    expected_revision: str
    observed_head: str
    publication_sequence: int
    documents_sha256: str


@dataclass(frozen=True)
class InitialSeedReceipt:
    """The original immutable first config commit, distinct from current HEAD."""

    publication_id: str
    expected_schema_parent: str
    committed_revision: str
    observed_head: str
    backend_identity: str
    generation: str
    documents_sha256: str
    document_count: int
    beadyard_id: str


@dataclass(frozen=True)
class InitialDestination:
    """Authenticated read-only preflight; neither a reservation nor authority."""

    schema_revision: str
    empty: bool
    backend_identity: str
    generation: str


_digest = ordered_documents_digest


def _publication_uuid(value: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except (TypeError, ValueError):
        raise SqlConfigError("immutable publication ID invalid") from None
    if parsed.version != 4 or str(parsed) != value:
        raise SqlConfigError("immutable publication ID invalid")
    return value


def _kind(path):
    if path == DOCUMENT_PATH:
        return "beadyard"
    if path == "fleet.yaml":
        return "fleet"
    if path == FLEET_JSON_PATH:
        return "fleet_json"
    if path.startswith("workspace"):
        return "workspace"
    if path == "allowed_signers":
        return "trust"
    if path.startswith("hosts/"):
        return "host"
    if path.startswith("hives/"):
        return "hive"
    raise SqlConfigError("unsupported configuration document path")


#: The carriers already proven valid, by (storage version, ordered document digest): the checks are
#: a pure function of those, and one intake host check re-qualified the same committed revision
#: 14 times, about 2 s of YAML parsing (bh-25fvb). Only a success is kept (the precedent is
#: ``validate_documents_memoized``, bh-931we); the reads, the digest, witness and floor checks
#: around it still run on every call. Bounded, oldest first out.
_VALID_CARRIERS: dict[tuple[object, str], None] = {}
_VALID_CARRIERS_MAX = 16
_valid_carriers_lock = threading.Lock()


def _validate_carrier(documents, *, version=None):
    """Mandatory SQL carrier, partition and secret checks, including for repair."""
    key = None
    if (
        isinstance(documents, tuple)
        and documents
        and all(
            isinstance(d, FleetConfigDocument)
            and isinstance(d.path, str)
            and isinstance(d.content, str)
            for d in documents
        )
    ):
        key = (version, ordered_documents_digest(documents))
        with _valid_carriers_lock:
            if key in _VALID_CARRIERS:
                return
    if _check_carrier(documents, version=version) is False:
        return  # per-document checks remembered from disk: not a live pass to memoize
    if key is not None:
        with _valid_carriers_lock:
            _VALID_CARRIERS[key] = None
            while len(_VALID_CARRIERS) > _VALID_CARRIERS_MAX:
                del _VALID_CARRIERS[next(iter(_VALID_CARRIERS))]


def _check_carrier(documents, *, version=None):
    if not isinstance(documents, tuple) or not documents:
        raise SqlConfigError("ordered configuration documents required")
    seen = set()
    size = 0
    for document in documents:
        if (
            not isinstance(document, FleetConfigDocument)
            or not isinstance(document.path, str)
            or not isinstance(document.content, str)
            or document.path in seen
        ):
            raise SqlConfigError("invalid or duplicate configuration document")
        if not PATH.fullmatch(document.path):
            # The PATH allow-list is release-dependent: a document kind this release does not
            # know (fleet.json was one, bh-vrqne) is a verdict on the config, not a storage fault.
            raise SqlConfigDocumentInvalid("configuration document path not recognized")
        seen.add(document.path)
        size += len(document.path.encode()) + len(document.content.encode())
        if size > MAX_BYTES:
            raise SqlConfigError("configuration snapshot exceeds size bound")
        if document.path == DOCUMENT_PATH:
            try:
                parse_document(document.content)
            except BeadyardIdentityError:
                raise SqlConfigError("beadyard identity document invalid") from None
    if "fleet.yaml" not in seen:
        raise SqlConfigError("fleet document required")
    if version is not None and (version == 1) == (DOCUMENT_PATH in seen):
        raise SqlConfigError("HQ config storage version and beadyard identity disagree")
    from .modules.config.application.partition import HOST, partition_of

    fleet = next(doc.content for doc in documents if doc.path == "fleet.yaml")
    try:
        parsed = YAML(typ="safe").load(fleet)
    except Exception:
        raise SqlConfigDocumentInvalid("fleet configuration syntax invalid") from None
    if not isinstance(parsed, dict):
        raise SqlConfigDocumentInvalid("fleet configuration must be a mapping")

    def leaves(node, prefix=""):
        if isinstance(node, dict):
            for key, value in node.items():
                path = f"{prefix}.{key}" if prefix else str(key)
                yield from leaves(value, path)
        elif prefix:
            yield prefix

    if any(partition_of(path) == HOST for path in leaves(parsed)):
        raise SqlConfigDocumentInvalid("host-only values cannot enter committed fleet config")
    # Everything above, the partition included, runs on every read. What follows looks at one
    # document at a time and is remembered for these exact bytes (bh-kynhns).
    key = validation_verdicts.documents_key(documents)
    if validation_verdicts.passed("carrier", key):
        return False
    for document in documents:
        if document.path == "fleet.yaml":
            source = parsed
        elif document.path.startswith("workspace"):
            try:
                source = tomllib.loads(document.content)
            except (ValueError, UnicodeError):
                raise SqlConfigDocumentInvalid("workspace configuration syntax invalid") from None
        elif document.path in ("allowed_signers", DOCUMENT_PATH, FLEET_JSON_PATH):
            continue  # fleet.json is cross-checked against fleet.yaml by validate_documents
        else:
            try:
                source = YAML(typ="safe").load(document.content)
            except Exception:
                raise SqlConfigDocumentInvalid("configuration document syntax invalid") from None
        if not isinstance(source, dict):
            raise SqlConfigDocumentInvalid("configuration document must be a mapping")

        def reject_secret_values(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if re.fullmatch(
                        r"(?i)(?:password|secret|token|api[_-]?key|private[_-]?key|credential)",
                        str(key),
                    ):
                        raise SqlConfigDocumentInvalid(
                            "secret value key cannot enter committed config"
                        )
                    reject_secret_values(value)
            elif isinstance(node, list):
                for value in node:
                    reject_secret_values(value)
            elif isinstance(node, str) and re.search(r"://[^/@\s]+:[^/@\s]+@", node):
                raise SqlConfigDocumentInvalid(
                    "credential-bearing URI cannot enter committed config"
                )

        reject_secret_values(source)
    validation_verdicts.record("carrier", key)
    return True


def _validate(documents):
    _validate_carrier(documents)
    try:
        validate_documents(documents)
    except DocumentValidationError as exc:
        raise SqlConfigDocumentInvalid(str(exc)) from None


def _check_plugin_settings(documents, previous=()):
    """The publication-only check of changed third-party plugin settings (never on read)."""
    try:
        check_publication_plugin_settings(documents, previous)
    except DocumentValidationError as exc:
        raise SqlConfigDocumentInvalid(str(exc)) from None


def _validated_with_fleet_json(documents):
    """Validate the caller's documents, then add ``fleet.json`` (bh-vrqne).

    Any incoming ``fleet.json`` is dropped first and regenerated, so a read-back snapshot
    republished after a ``fleet.yaml`` edit never carries a stale projection. The projection is
    built only AFTER ``_validate`` accepted the fleet: a refused fleet raises here with nothing
    derived, and the caller has written nothing.
    """
    typed = isinstance(documents, tuple) and all(
        isinstance(d, FleetConfigDocument) for d in documents
    )
    if typed:
        documents = tuple(d for d in documents if d.path != FLEET_JSON_PATH)
    _validate(documents)
    if not typed:
        return documents  # _validate refused it; only a stubbed validator reaches here
    try:
        return with_fleet_json(documents)
    except DocumentValidationError as exc:
        raise SqlConfigDocumentInvalid(str(exc)) from None


PUBLICATION_AUTHOR = "HQ operator <hq-operator@localhost>"
_SCHEMA_VERSION_DOCUMENT = "hq_config_meta/schema_version"
_DOCUMENT_PREFIX = "hq_config_documents/"


def publication_changes(documents, *, schema_version) -> ChangeSet:
    """The port change set of one config publication.

    ``ChangeSet.tables`` is exactly :data:`TABLES`, the explicit staging allowlist. The
    documents are the storage ``schema_version`` then every document's raw UTF-8 bytes in
    publication order, named ``<table>/<name>`` (``beadhive_hq_storage_dolt.config_change_set``
    encodes the same; ``tests/contracts/test_hq_storage_composition.py`` pins them equal)."""
    return ChangeSet(
        documents=(
            (_SCHEMA_VERSION_DOCUMENT, str(int(schema_version)).encode("ascii")),
            *(
                (_DOCUMENT_PREFIX + document.path, document.content.encode("utf-8"))
                for document in documents
            ),
        ),
        tables=frozenset(TABLES),
    )


def publish_documents(
    history: CommittedHistory,
    documents,
    *,
    schema_version,
    expected_revision,
    publication_id,
) -> str:
    """Publish once through the port and return the exact committed revision.

    ``Conflict`` is the publication CAS conflict. ``Unknown`` raises :class:`PublicationUnknown`
    with the ORIGINAL UUID and parent and is never reissued here (ADR section 2, rule 4). A
    refusal before anything was sent is a :class:`SqlConfigError`."""
    try:
        outcome = history.publish(
            publication_changes(documents, schema_version=schema_version),
            expected_head=Revision(expected_revision),
            operation=OperationId(publication_id),
            author=PUBLICATION_AUTHOR,
            message=f"HQ config publication {publication_id}",
        )
    except (NotProvisioned, IntegrityViolation) as exc:
        raise SqlConfigError(str(exc)) from None
    except (InvalidRequest, StorageError):
        raise SqlConfigError("configuration publication failed") from None
    if isinstance(outcome, Applied):
        return str(outcome.revision)
    if isinstance(outcome, Conflict):
        raise SqlConfigError("configuration publication CAS conflict")
    if isinstance(outcome, Unknown):
        raise PublicationUnknown(publication_id, expected_revision, outcome.reason)
    raise PublicationUnknown(publication_id, expected_revision)


def confirmed_publication(history: CommittedHistory, publication_id, *, expected_revision):
    """``lookup_publication`` of the exact original publication: the revision it is visible
    at when ``Confirmed``, else ``None``. ``None`` is only "no confirmed outcome now"; it never
    authorises a reissue, a new UUID, or a refreshed-parent retry."""
    try:
        outcome = history.lookup_publication(
            OperationId(publication_id), expected_head=Revision(expected_revision)
        )
    except StorageError:
        raise SqlConfigError("committed publication recovery unavailable") from None
    return str(outcome.revision) if isinstance(outcome, Confirmed) else None


def _recovery(publication_id, expected_revision, confirmed, head, rows, descends):
    """The recovery verdict from the port's lookup and the reader's witness rows.

    No witness row is ``None``. A witness against another parent is refused. A confirmed
    witness that the head descends from is the :class:`PublicationRecovery`. A witness row the
    port did not confirm (it landed between the two reads) is ``None``: still never a reissue.
    """
    if not rows:
        return None
    if len(rows) != 1 or rows[0][1] != expected_revision:
        raise SqlConfigError("committed publication identity or parent mismatch")
    if not descends:
        raise SqlConfigError("committed publication parent is not an ancestor")
    if confirmed is None:
        return None
    sequence, _, digest = rows[0]
    return PublicationRecovery(publication_id, expected_revision, head, sequence, digest)


def _warn_stderr(message: str) -> None:
    import sys

    print(message, file=sys.stderr)


class _BoundedCursor:
    def __init__(self, cursor, connection, deadline, timeout):
        self.cursor, self.connection = cursor, connection
        self.deadline, self.timeout = deadline, timeout

    def _check(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise SqlConfigError("HQ SQL operation deadline exceeded")
        self.connection._sock.settimeout(min(self.timeout, remaining))

    def execute(self, sql, params=None):
        self._check()
        result = self.cursor.execute(sql, params)
        self._check()
        return result

    def fetchone(self):
        self._check()
        return self.cursor.fetchone()

    def fetchall(self):
        self._check()
        return self.cursor.fetchall()

    @property
    def rowcount(self):
        return self.cursor.rowcount


@contextmanager
def _bounded_cursor(connection, deadline, timeout):
    with connection.cursor() as cursor:
        yield _BoundedCursor(cursor, connection, deadline, timeout)


class SqlFleetConfigRevisionStore:
    """One-connection AS OF read and original-parent Dolt publication CAS."""

    def __init__(self, settings, *, broker=None, clock=time.time, history=None, sleep=time.sleep):
        from .hq_sql_guard import guard_sql_open

        guard_sql_open("SqlFleetConfigRevisionStore")
        self.settings = settings
        self.broker = broker or FnoxBroker()
        self.clock = clock
        self.sleep = sleep
        self._history = history

    @property
    def history(self) -> CommittedHistory:
        """The port's ``CommittedHistory`` for publication and its recovery (bh-x7xtc)."""
        if self._history is None:
            from .hq_storage_composition import config_history

            self._history = config_history(self.settings, broker=self.broker)
        return self._history

    def _open(self, role, *, deadline=None):
        binding = self.settings.get(role)
        if not binding:
            raise SqlConfigError(f"HQ config {role} capability unavailable")
        own_deadline = time.monotonic() + binding["operation_timeout"]
        deadline = min(deadline, own_deadline) if deadline is not None else own_deadline
        if time.monotonic() >= deadline:
            raise SqlConfigError("HQ config operation deadline exceeded")
        try:
            return connect(binding, self.broker, deadline=deadline), deadline
        except SqlTransportError:
            raise SqlConfigUnavailable("verified HQ config connection unavailable") from None

    def endpoint(self, role="reader") -> str:
        """``<role> <host>:<port>`` of a binding: names where, never who (no user/secret)."""
        binding = self.settings.get(role) or {}
        return f"{role} {binding.get('host') or '?'}:{binding.get('port') or '?'}"

    @staticmethod
    def _head(cursor):
        head = runtime_statements(cursor).head()
        if not isinstance(head, str) or not head:
            raise SqlConfigError("committed HQ config head unavailable")
        return head

    @staticmethod
    def _schema_contract(cursor):
        """Pin the committed provisioning layout, including singleton CAS keys."""
        cursor.execute(
            "SELECT table_name,column_name,column_type,is_nullable,ordinal_position,"
            "collation_name "
            "FROM information_schema.columns WHERE table_schema=DATABASE() "
            "AND table_name IN ('hq_config_meta','hq_config_documents',"
            "'hq_config_publications') ORDER BY table_name,ordinal_position"
        )
        columns = {table: [] for table in TABLES}
        for table, name, kind, nullable, ordinal, collation in cursor.fetchall():
            columns[table].append((name, kind.lower(), nullable, ordinal, collation))
        for table, expected in _SCHEMA_COLUMNS.items():
            actual = columns[table]
            if [
                (name, kind, nullable, position) for name, kind, nullable, position, _ in actual
            ] != [(name, kind, "NO", index) for index, (name, kind) in enumerate(expected, 1)] or (
                table == "hq_config_documents" and actual[0][4] != "utf8mb4_bin"
            ):
                raise SqlConfigError("HQ config committed schema layout changed")
        cursor.execute(
            "SELECT table_name,index_name,column_name,non_unique,seq_in_index "
            "FROM information_schema.statistics WHERE table_schema=DATABASE() "
            "AND table_name IN ('hq_config_meta','hq_config_documents',"
            "'hq_config_publications')"
        )
        indexes = {}
        for table, index, name, non_unique, position in cursor.fetchall():
            indexes.setdefault((table, index), []).append((position, name, non_unique))
        unique = {
            (table, columns[0][1])
            for (table, _index), columns in indexes.items()
            if len(columns) == 1 and columns[0][0] == 1 and columns[0][2] == 0
        }
        if unique != _SCHEMA_UNIQUE:
            raise SqlConfigError("HQ config singleton/ordinal uniqueness changed")

    def _identity(self, cursor, role):
        binding = self.settings[role]
        cursor.execute("SELECT CURRENT_USER(),DATABASE(),ACTIVE_BRANCH(),DOLT_VERSION()")
        principal, database, branch, version = cursor.fetchone()
        if (
            not principal.startswith(binding["user"] + "@")
            or database != binding["database"]
            or branch != "main"
        ):
            raise SqlConfigError("HQ SQL principal, schema, branch or version mismatch")
        refuse_unsupported_dolt_version(
            version, SqlConfigError, "HQ SQL principal, schema, branch or version mismatch"
        )

    @staticmethod
    def _committed(cursor, head, *, validate_semantics=True):
        # Dolt accepts parameterized revision expressions with AS OF. All three
        # reads use the *captured* immutable hash, never a moving HEAD alias. The statements
        # are the HQ storage port's Dolt adapter's (bh-xnn5p), on the caller's transaction.
        sql = runtime_statements(cursor)
        rows = sql.config_meta_at(head)
        if len(rows) != 1:
            raise SqlConfigError("HQ config metadata missing or duplicated")
        (singleton, version, backend, generation, sequence, publication_id, digest, count) = rows[0]
        if (
            singleton != 1
            or version not in (1, 2, 3)
            or not backend
            or not generation
            or sequence < 1
        ):
            raise SqlConfigError("HQ config schema or authority metadata invalid")
        if version == 3:
            nonce_row = sql.config_nonce_at(head)
            if nonce_row is None:
                raise SqlConfigError("HQ config initial arbitration witness missing")
            try:
                _publication_uuid(nonce_row[0])
            except SqlConfigError:
                raise SqlConfigError("HQ config initial arbitration witness invalid") from None
        raw = sql.config_documents_at(head)
        documents = []
        for ordinal, (path, position, kind, content, content_sha) in enumerate(raw):
            if position != ordinal or kind != _kind(path):
                raise SqlConfigError("HQ config document order or kind invalid")
            if isinstance(content, memoryview):
                content = content.tobytes()
            if isinstance(content, str):
                content = content.encode("utf-8")
            if hashlib.sha256(content).hexdigest() != content_sha:
                raise SqlConfigError("HQ config document hash mismatch")
            try:
                documents.append(FleetConfigDocument(path, content.decode("utf-8")))
            except UnicodeError:
                raise SqlConfigError("HQ config document encoding invalid") from None
        documents = tuple(documents)
        _validate_carrier(documents, version=version)
        if validate_semantics:
            try:
                # Pure content validation: a byte-identical revision is not re-parsed. The
                # integrity, witness and floor checks around it still run on every read.
                validate_documents_memoized(documents)
            except DocumentValidationError as exc:
                raise SqlConfigDocumentInvalid(str(exc)) from None
        else:
            try:
                validate_repair_carrier(documents)
            except DocumentValidationError as exc:
                raise SqlConfigDocumentInvalid(str(exc)) from None
        if len(documents) != count or _digest(documents) != digest:
            raise SqlConfigError("HQ config publication digest mismatch")
        witness = sql.config_witness_at(head, publication_id)
        if witness != (sequence, generation, digest, count):
            raise SqlConfigError("HQ config publication witness mismatch")
        return backend, generation, sequence, documents, version

    def _snapshot(self, cursor, head, *, revision=None, deadline=None):
        if revision is not None and revision != head:
            raise SqlConfigError("requested configuration revision is no longer current")
        backend, generation, sequence, documents, _version = self._committed(cursor, head)
        self._check_floor(cursor, backend, generation, sequence, head, deadline=deadline)
        now = self.clock()
        return FleetConfigSnapshot(
            backend_identity="sql:" + backend,
            commit_revision=head,
            generation=generation,
            fetched_at=now,
            valid_until=now + self.settings["cache_ttl"],
            documents=documents,
        )

    def committed_snapshot_at(self, cursor, head):
        """Verify an *earlier* immutable config commit without touching the restore floor.

        Same document-hash, digest, witness and
        semantic checks as :meth:`_snapshot` and the same backend/generation trust pin, but no
        floor check: a head older than the floor is expected here (it is the head an
        authority was signed against), not a rollback. Callers must already have proven
        `head` is an ancestor of a floor-checked current head. The verified documents of a
        commit hash are immutable, so they are memoized per process.
        """
        settings = self.settings
        if not isinstance(head, str) or not re.fullmatch(r"[0-9a-v]{32}", head):
            raise SqlConfigError("HQ config revision invalid")
        if not settings.get("backend_identity") or not settings.get("generation"):
            raise SqlConfigError("HQ config host trust/generation pin unavailable")
        key = (settings["backend_identity"], settings["generation"], head)
        cached = _COMMITTED_CACHE.get(key)
        if cached is None:
            backend, generation, sequence, documents, _version = self._committed(cursor, head)
            if backend != settings["backend_identity"] or generation != settings["generation"]:
                raise SqlConfigError("HQ config host trust/generation pin unavailable")
            cached = (backend, generation, sequence, documents)
            if len(_COMMITTED_CACHE) >= _COMMITTED_CACHE_LIMIT:
                _COMMITTED_CACHE.pop(next(iter(_COMMITTED_CACHE)))
            _COMMITTED_CACHE[key] = cached
        backend, generation, _sequence, documents = cached
        now = self.clock()
        return FleetConfigSnapshot(
            backend_identity="sql:" + backend,
            commit_revision=head,
            generation=generation,
            fetched_at=now,
            valid_until=now + settings["cache_ttl"],
            documents=documents,
        )

    def tolerated_bound_at(self, cursor, crossref, current, policies, *, valid_until, now):
        """The verified authority-bound snapshot H0 iff `current` (H1) is tolerated, else None.

        `cursor` must be on the config database inside the caller's transaction, and
        `current` the floor-checked snapshot read there. Tolerated (bh-u67ve) means: same
        backend and generation, H1 descends from H0 (``HAS_ANCESTOR``), H0 re-verifies via
        :meth:`committed_snapshot_at`, and
        :func:`beadhive.hq_hive_policy.config_head_tolerated` holds for the signed `policies`.
        The one shared ancestry + content check behind the frame verifier, the receiver and
        the operator status/check/doctor/publish-notice surfaces (bh-3h6al). Any doubt is
        ``None`` (fail closed).
        """
        from .hq_hive_policy import config_head_tolerated

        try:
            backend, generation, bound_head = crossref
            if (
                (current.backend_identity, current.generation) != (backend, generation)
                or not isinstance(bound_head, str)
                or not re.fullmatch(r"[0-9a-v]{32}", bound_head)
            ):
                return None
            sql = runtime_statements(cursor)
            if sql.has_ancestor(current.commit_revision, bound_head) != 1:
                return None
            bound = self.committed_snapshot_at(sql, bound_head)
        except Exception:  # noqa: BLE001 - an unprovable H0 is "not bound": fail closed
            return None
        if (bound.backend_identity, bound.generation, bound.commit_revision) != tuple(crossref):
            return None
        if not config_head_tolerated(bound, current, policies, valid_until=valid_until, now=now):
            return None
        return bound

    def authority_binding(self, crossref, policies, *, expires_at, deadline=None):
        """``(bound, latest_head, bound_snapshot)`` for an operator-side authority read.

        `bound` is whether frames would accept the signed `crossref`/`policies` at the
        latest committed config head: an exact cross-reference, or a tolerated descendant
        (:meth:`tolerated_bound_at`). `bound_snapshot` is the authority-bound snapshot when
        bound, else ``None``. Reporting only: an expired authority is judged as of just
        before its expiry, so expiry and binding stay separate verdicts.
        """
        connection, deadline = self._open("reader", deadline=deadline)
        try:
            binding = self.settings["reader"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "reader")
                cursor.execute("START TRANSACTION")
                head = self._head(cursor)
                current = self._snapshot(cursor, head, deadline=deadline)
                if (current.backend_identity, current.generation, head) == tuple(crossref):
                    bound = current
                else:
                    bound = self.tolerated_bound_at(
                        cursor,
                        crossref,
                        current,
                        policies,
                        valid_until=expires_at,
                        now=min(self.clock(), expires_at - 1),
                    )
            connection.rollback()
            return bound is not None, head, bound
        finally:
            connection.close()

    def _check_floor(self, cursor, backend, generation, sequence, head, *, deadline=None):
        settings = self.settings
        if (
            not settings.get("floor_path")
            or not settings.get("backend_identity")
            or not settings.get("generation")
            or not settings.get("initial_revision")
            or backend != settings["backend_identity"]
            or generation != settings["generation"]
            or sequence < settings["minimum_sequence"]
        ):
            raise SqlConfigError("HQ config host trust/generation pin unavailable")
        path = Path(settings["floor_path"])
        if not path.is_absolute() or path.is_symlink():
            raise SqlConfigError("HQ config floor path must be protected absolute path")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with lock_path.open("a+b") as lock:
            try:
                flock_until(
                    lock, deadline or time.monotonic() + settings["reader"]["operation_timeout"]
                )
            except TimeoutError:
                raise SqlConfigError("HQ config floor custody wait exceeded deadline") from None
            if path.exists():
                if path.stat().st_mode & 0o077:
                    raise SqlConfigError("HQ config floor custody changed")
                try:
                    floor = json.loads(path.read_text())
                    prior_sequence = floor["sequence"]
                    prior_head = floor["head"]
                    if floor["generation"] != generation or floor["backend"] != backend:
                        raise SqlConfigError("HQ config generation or backend changed")
                except (OSError, ValueError, KeyError, TypeError):
                    raise SqlConfigError("HQ config floor unavailable") from None
            else:
                prior_sequence = settings["minimum_sequence"]
                prior_head = settings["initial_revision"]
            if sequence < prior_sequence or (sequence == prior_sequence and head != prior_head):
                raise SqlConfigError("HQ configuration rollback or amended head detected")
            if sequence > prior_sequence:
                sql = runtime_statements(cursor)
                if sql.has_ancestor(head, prior_head) != 1:
                    raise SqlConfigError("HQ configuration history fork detected")
                # The first new witness after the floor must name the exact prior
                # immutable commit. A gap without its witness is a fork/recovery event.
                row = sql.config_parent_at(head, prior_sequence + 1)
                if row is None or row[0] != prior_head:
                    raise SqlConfigError("HQ configuration publication ancestry changed")
            body = json.dumps(
                {"backend": backend, "generation": generation, "sequence": sequence, "head": head},
                sort_keys=True,
            )
            temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w") as handle:
                    handle.write(body)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, path)
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                temporary.unlink(missing_ok=True)

    def load_snapshot(self, *, revision=None, deadline=None):
        """Read and verify the current committed snapshot, retrying a transient outage.

        Only :class:`SqlConfigUnavailable` is retried, at most :data:`CONFIG_READ_ATTEMPTS`
        times with doubling backoff, never past the caller's `deadline`, and never after HQ
        judged the request (:func:`beadhive.hq_sql_transport.hq_judged`). The final error
        names the reader endpoint and how many attempts failed (bh-kjxe9).
        """
        delay = CONFIG_READ_BACKOFF_S
        attempt = 1
        while True:
            try:
                snapshot = self._load_snapshot_once(revision=revision, deadline=deadline)
            except SqlConfigUnavailable as exc:
                if (
                    attempt >= CONFIG_READ_ATTEMPTS
                    or hq_judged(exc)
                    or (deadline is not None and time.monotonic() + delay >= deadline)
                ):
                    raise SqlConfigUnavailable(
                        f"{exc} ({self.endpoint()}; failed {attempt} of "
                        f"{CONFIG_READ_ATTEMPTS} attempts)"
                    ) from None
                self.sleep(delay)
                attempt += 1
                delay *= 2
                continue
            self._remember(snapshot)
            return snapshot

    # ---- bounded-age verified snapshot cache (bh-kjxe9) ----------------------------------

    def _cache_path(self) -> Path | None:
        floor = self.settings.get("floor_path")
        if not floor or not Path(floor).is_absolute():
            return None
        path = Path(floor)
        return path.with_name(path.name + ".snapshot")

    def _degraded_key(self) -> tuple:
        settings = self.settings
        return (
            settings.get("backend_identity"),
            settings.get("generation"),
            settings.get("floor_path"),
        )

    def _remember(self, snapshot) -> None:
        """Persist the snapshot just verified against the floor, owner-only, best effort."""
        _DEGRADED.pop(self._degraded_key(), None)
        path = self._cache_path()
        if path is None:
            return
        body = json.dumps(
            {
                "backend_identity": snapshot.backend_identity,
                "generation": snapshot.generation,
                "head": snapshot.commit_revision,
                "fetched_at": snapshot.fetched_at,
                "digest": _digest(snapshot.documents),
                "documents": [[item.path, item.content] for item in snapshot.documents],
            },
            sort_keys=True,
        )
        temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(body)
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)

    def _cache_refusal(self, now) -> tuple[str | None, FleetConfigSnapshot | None]:
        """``(reason, snapshot)``: the cached snapshot iff it is within ``hq.sql.cache_ttl``
        and the local restore floor still names its exact head; else a fixed reason."""
        settings = self.settings
        path = self._cache_path()
        if path is None or not path.exists() or path.is_symlink():
            return "no cached verified snapshot", None
        floor_path = Path(settings["floor_path"])
        try:
            if path.stat().st_mode & 0o077 or floor_path.stat().st_mode & 0o077:
                return "cached snapshot custody changed", None
            cached = json.loads(path.read_text())
            floor = json.loads(floor_path.read_text())
            documents = tuple(FleetConfigDocument(p, c) for p, c in cached["documents"])
            fetched_at = float(cached["fetched_at"])
            head = cached["head"]
            backend = cached["backend_identity"]
            generation = cached["generation"]
            digest = cached["digest"]
        except (OSError, ValueError, KeyError, TypeError):
            return "cached snapshot unreadable", None
        if (
            backend != "sql:" + str(settings.get("backend_identity"))
            or generation != settings.get("generation")
            or (floor.get("backend"), floor.get("generation"))
            != (settings.get("backend_identity"), generation)
        ):
            return "cached snapshot belongs to another backend or generation", None
        if floor.get("head") != head:
            return "restore floor moved past the cached snapshot", None
        if _digest(documents) != digest:
            return "cached snapshot digest mismatch", None
        ttl = settings["cache_ttl"]
        if not fetched_at <= now < fetched_at + ttl:
            return f"cached snapshot older than hq.sql.cache_ttl ({ttl}s)", None
        return None, FleetConfigSnapshot(
            backend_identity=backend,
            commit_revision=head,
            generation=generation,
            fetched_at=fetched_at,
            valid_until=fetched_at + ttl,
            documents=documents,
        )

    def load_snapshot_or_cached(self, *, warn=None):
        """:meth:`load_snapshot`, degrading a transient outage to the cached verified snapshot.

        For hive-local reads only (the ``bh bd`` passthrough). The fallback needs **trusted**
        authority mode, a snapshot verified within ``hq.sql.cache_ttl``, and a local restore
        floor that still names that snapshot's head (same revision floor). Signed mode, a
        verification refusal, or a stale/absent/moved cache all fail closed. One warning is
        printed per process and binding.
        """
        from . import hq_authority_enforce as authority_mode

        key = self._degraded_key()
        now = self.clock()
        reused = _DEGRADED.get(key)
        if reused is not None and reused.fetched_at <= now < reused.valid_until:
            return reused
        try:
            return self.load_snapshot()
        except SqlConfigUnavailable as exc:
            if not authority_mode.trusted():
                raise SqlConfigUnavailable(
                    f"{exc}; no cached fallback in signed authority mode"
                ) from None
            reason, snapshot = self._cache_refusal(self.clock())
            if snapshot is None:
                raise SqlConfigUnavailable(f"{exc}; no cached fallback: {reason}") from None
            _DEGRADED[key] = snapshot
            if key not in _degraded_warned:
                _degraded_warned.add(key)
                age = max(0, int(self.clock() - snapshot.fetched_at))
                message = (
                    f"⚠ {exc}; using the cached verified HQ config "
                    f"{snapshot.commit_revision[:12]} ({age}s old, "
                    f"hq.sql.cache_ttl={self.settings['cache_ttl']}s) for this hive-local command"
                )
                (warn or _warn_stderr)(message)
            return snapshot

    def _load_snapshot_once(self, *, revision=None, deadline=None):
        connection, deadline = self._open("reader", deadline=deadline)
        try:
            binding = self.settings["reader"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "reader")
                cursor.execute("START TRANSACTION")
                head = self._head(cursor)
                snapshot = self._snapshot(cursor, head, revision=revision, deadline=deadline)
            connection.rollback()
            if time.monotonic() >= deadline:
                raise SqlConfigError("HQ config operation deadline exceeded")
            return snapshot
        except SqlConfigError:
            raise
        except Exception:
            raise SqlConfigUnavailable("committed HQ configuration unavailable") from None
        finally:
            connection.close()

    def inspect_initial_destination(self) -> InitialDestination:
        """Describe a clean committed v3 schema without manufacturing config."""
        connection, deadline = self._open("publisher")
        try:
            binding = self.settings["publisher"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "publisher")
                cursor.execute("START TRANSACTION")
                head = self._head(cursor)
                cursor.execute("SELECT * FROM dolt_status")
                if cursor.fetchall():
                    raise SqlConfigError("HQ config working tree is dirty")
                cursor.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema=DATABASE() AND table_type='BASE TABLE' "
                    "AND table_name NOT LIKE 'dolt\\_%' ORDER BY table_name"
                )
                if {row[0] for row in cursor.fetchall()} != set(TABLES):
                    raise SqlConfigError("HQ config schema table allowlist changed")
                self._schema_contract(cursor)
                counts = []
                for table in TABLES:
                    cursor.execute(f"SELECT COUNT(*) FROM {table} AS OF %s", (head,))
                    counts.append(cursor.fetchone()[0])
            connection.rollback()
            return InitialDestination(
                head,
                counts == [0, 0, 0],
                self.settings["backend_identity"],
                self.settings["generation"],
            )
        except SqlConfigError:
            raise
        except Exception:
            raise SqlConfigError("HQ config initial destination unavailable") from None
        finally:
            connection.close()

    def inspect_raw_for_repair(self):
        """Return authenticated raw bytes and original HEAD to a publisher only.

        Integrity, publication witness and HOST floor remain mandatory. Semantic
        validation is deferred solely for this explicit repair view; it cannot be
        used for settings, runtime authority, or admission.
        """
        connection, deadline = self._open("publisher")
        try:
            binding = self.settings["publisher"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "publisher")
                cursor.execute("START TRANSACTION")
                head = self._head(cursor)
                backend, generation, sequence, documents, _version = self._committed(
                    cursor, head, validate_semantics=False
                )
                self._check_floor(cursor, backend, generation, sequence, head, deadline=deadline)
            connection.rollback()
            return RawFleetConfigRevision(head, documents)
        except SqlConfigError:
            raise
        except Exception:
            raise SqlConfigError(
                "committed HQ configuration repair inspection unavailable"
            ) from None
        finally:
            connection.close()

    def recover_publication(self, publication_id, *, expected_revision, deadline=None):
        """Read committed current history for an uncertain original publication.

        None means no *confirmed* outcome on this branch; callers must not retry
        with a refreshed parent or UUID. A later valid publication may have
        advanced HEAD, so the returned witness is deliberately not a snapshot.

        The port's ``lookup_publication`` decides (by the immutable UUID against the ORIGINAL
        parent); the reader's floor-checked read then supplies the witness's sequence and
        digest and refuses a UUID witnessed against another parent.
        """
        try:
            if str(uuid.UUID(publication_id)) != publication_id:
                raise ValueError()
        except (TypeError, ValueError):
            raise SqlConfigError("immutable publication ID invalid") from None
        if not isinstance(expected_revision, str) or not expected_revision:
            raise SqlConfigError("original publication parent required")
        _require_time(deadline)
        confirmed = confirmed_publication(
            self.history, publication_id, expected_revision=expected_revision
        )
        bounded = {} if deadline is None else {"deadline": deadline}
        head, rows, descends = self._publication_witness(
            publication_id, expected_revision, **bounded
        )
        return _recovery(publication_id, expected_revision, confirmed, head, rows, descends)

    def _publication_witness(self, publication_id, expected_revision, *, deadline=None):
        """``(head, witness rows, head descends from the parent)`` at the floor-checked head."""
        connection, deadline = self._open("reader", deadline=deadline)
        try:
            binding = self.settings["reader"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "reader")
                cursor.execute("START TRANSACTION")
                head = self._head(cursor)
                self._snapshot(cursor, head, deadline=deadline)
                cursor.execute(
                    "SELECT publication_sequence,expected_parent_revision,"
                    "documents_sha256 FROM hq_config_publications AS OF %s "
                    "WHERE publication_id=%s",
                    (head, publication_id),
                )
                rows = tuple(tuple(row) for row in cursor.fetchall())
                descends = False
                if len(rows) == 1 and rows[0][1] == expected_revision:
                    cursor.execute("SELECT HAS_ANCESTOR(%s,%s)", (head, expected_revision))
                    descends = cursor.fetchone()[0] == 1
            connection.rollback()
            return head, rows, descends
        except SqlConfigError:
            raise
        except Exception:
            raise SqlConfigError("committed publication recovery unavailable") from None
        finally:
            connection.close()

    def initialize_snapshot(self, documents, *, expected_schema_parent, publication_id):
        """First publication against a committed, empty three-table schema.

        The caller must persist the UUID and exact source digest before entering
        this method. An ambiguous DOLT_COMMIT never authorizes a new UUID or a
        refreshed parent. Normal load remains unavailable until a verified seed
        commit has been installed as the host's initial floor.
        """
        documents = _validated_with_fleet_json(documents)
        _check_plugin_settings(documents)
        _publication_uuid(publication_id)
        if not isinstance(expected_schema_parent, str) or not expected_schema_parent:
            raise SqlConfigError("original schema parent required")
        try:
            owner = next(doc.content for doc in documents if doc.path == DOCUMENT_PATH)
            beadyard_id = parse_document(owner)
        except (StopIteration, BeadyardIdentityError):
            raise SqlConfigError("first publication requires canonical beadyard identity") from None
        backend = self.settings.get("backend_identity")
        generation = self.settings.get("generation")
        if not backend or not generation or self.settings.get("minimum_sequence") != 1:
            raise SqlConfigError("first publication backend/generation pin unavailable")
        _validate_carrier(documents, version=2)
        digest = _digest(documents)
        connection, deadline = self._open("publisher")
        crossed_commit = False
        try:
            binding = self.settings["publisher"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "publisher")
                cursor.execute("START TRANSACTION")
                head = self._head(cursor)
                if head != expected_schema_parent:
                    raise SqlConfigError("expected schema parent changed")
                cursor.execute("SELECT * FROM dolt_status")
                if cursor.fetchall():
                    raise SqlConfigError("HQ config working tree is dirty")
                cursor.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema=DATABASE() AND table_type='BASE TABLE' "
                    "AND table_name NOT LIKE 'dolt\\_%' ORDER BY table_name"
                )
                if {row[0] for row in cursor.fetchall()} != set(TABLES):
                    raise SqlConfigError("HQ config schema table allowlist changed")
                self._schema_contract(cursor)
                for table in TABLES:
                    cursor.execute(f"SELECT COUNT(*) FROM {table} AS OF %s", (head,))
                    if cursor.fetchone()[0] != 0:
                        raise SqlConfigError("HQ config destination is already initialized")
                # This absent-key INSERT is the first data write. Competing
                # sessions contend on the same PK; a preceding SELECT is no lock.
                cursor.execute(
                    "INSERT INTO hq_config_meta VALUES (1,3,%s,%s,1,%s,%s,%s,%s)",
                    (
                        backend,
                        generation,
                        publication_id,
                        digest,
                        len(documents),
                        str(uuid.uuid4()),
                    ),
                )
                if cursor.rowcount != 1:
                    raise SqlConfigError("first publication singleton conflict")
                for ordinal, document in enumerate(documents):
                    body = document.content.encode("utf-8")
                    cursor.execute(
                        "INSERT INTO hq_config_documents "
                        "(path,ordinal,kind,content,content_sha256) VALUES (%s,%s,%s,%s,%s)",
                        (
                            document.path,
                            ordinal,
                            _kind(document.path),
                            body,
                            hashlib.sha256(body).hexdigest(),
                        ),
                    )
                cursor.execute(
                    "INSERT INTO hq_config_publications VALUES (%s,1,%s,%s,%s,%s)",
                    (publication_id, generation, expected_schema_parent, digest, len(documents)),
                )
                cursor.execute(
                    "CALL DOLT_ADD('hq_config_meta','hq_config_documents','hq_config_publications')"
                )
                crossed_commit = True
                cursor.execute(
                    "CALL DOLT_COMMIT('-m',%s,'--author',%s)",
                    (
                        f"HQ config initial publication {publication_id}",
                        "HQ operator <hq-operator@localhost>",
                    ),
                )
                row = cursor.fetchone()
                if not row or not isinstance(row[0], str):
                    raise PublicationUnknown(publication_id, expected_schema_parent)
                committed = row[0]
            receipt = self._initial_receipt_at(
                committed,
                expected_schema_parent,
                publication_id,
                digest,
                len(documents),
                beadyard_id,
                deadline=deadline,
            )
            return receipt
        except SqlConfigError as exc:
            if not crossed_commit:
                connection.rollback()
                raise
            if isinstance(exc, PublicationUnknown):
                raise
            raise PublicationUnknown(publication_id, expected_schema_parent) from None
        except Exception as exc:
            if not crossed_commit:
                connection.rollback()
                if getattr(exc, "args", (None,))[0] in (1213, 1205, 1062):
                    raise SqlConfigError("first publication singleton conflict") from None
                raise SqlConfigError("first publication failed") from None
            raise PublicationUnknown(publication_id, expected_schema_parent) from None
        finally:
            connection.close()

    def _initial_receipt_at(
        self,
        committed,
        expected_parent,
        publication_id,
        digest,
        count,
        beadyard_id,
        *,
        deadline=None,
    ):
        connection, deadline = self._open("publisher", deadline=deadline)
        try:
            binding = self.settings["publisher"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "publisher")
                cursor.execute("START TRANSACTION")
                observed = self._head(cursor)
                if observed != committed:
                    cursor.execute("SELECT HAS_ANCESTOR(%s,%s)", (observed, committed))
                    if cursor.fetchone()[0] != 1:
                        raise SqlConfigError("initial publication is not current ancestry")
                backend, generation, sequence, documents, version = self._committed(
                    cursor, committed
                )
                if (
                    version != 3
                    or sequence != 1
                    or backend != self.settings["backend_identity"]
                    or generation != self.settings["generation"]
                    or len(documents) != count
                    or _digest(documents) != digest
                    or parse_document(
                        next(doc.content for doc in documents if doc.path == DOCUMENT_PATH)
                    )
                    != beadyard_id
                ):
                    raise SqlConfigError("initial publication immutable content mismatch")
                cursor.execute(
                    "SELECT expected_parent_revision FROM hq_config_publications AS OF %s "
                    "WHERE publication_id=%s",
                    (committed, publication_id),
                )
                row = cursor.fetchone()
                if row != (expected_parent,):
                    raise SqlConfigError("initial publication original parent mismatch")
                cursor.execute(
                    "SELECT commit_hash FROM dolt_log WHERE commit_hash=%s", (committed,)
                )
                if cursor.fetchone() != (committed,):
                    raise SqlConfigError("initial publication is not reachable on main")
                cursor.execute(
                    "SELECT parent_hash FROM dolt_commit_ancestors WHERE commit_hash=%s",
                    (committed,),
                )
                if cursor.fetchall() != ((expected_parent,),):
                    raise SqlConfigError("initial publication direct parent mismatch")
            connection.rollback()
            return InitialSeedReceipt(
                publication_id,
                expected_parent,
                committed,
                observed,
                backend,
                generation,
                digest,
                count,
                beadyard_id,
            )
        except SqlConfigError:
            raise
        except Exception:
            raise SqlConfigError("initial publication immutable receipt unavailable") from None
        finally:
            connection.close()

    def recover_initial_snapshot(
        self,
        *,
        publication_id,
        expected_schema_parent,
        documents_sha256,
        document_count,
        beadyard_id,
    ):
        """Resolve one original first commit after an uncertain acknowledgment.

        An unchanged publication row appears in history at every later commit;
        direct-parent evidence selects only the original first commit. Absence is
        not permission to retry with a new parent or publication identity.
        """
        _publication_uuid(publication_id)
        if (
            not isinstance(expected_schema_parent, str)
            or not expected_schema_parent
            or not isinstance(documents_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", documents_sha256)
            or type(document_count) is not int
            or document_count < 1
        ):
            raise SqlConfigError("initial publication intent invalid")
        try:
            from .beadyard_identity import parse_id

            parse_id(beadyard_id)
        except BeadyardIdentityError:
            raise SqlConfigError("initial publication beadyard identity invalid") from None
        connection, deadline = self._open("publisher")
        try:
            binding = self.settings["publisher"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "publisher")
                cursor.execute("START TRANSACTION")
                observed = self._head(cursor)
                # A fresh schema with no seed is a pending outcome, never a
                # usable configuration or a safe refreshed-parent retry.
                cursor.execute("SELECT COUNT(*) FROM hq_config_meta AS OF %s", (observed,))
                if cursor.fetchone()[0] == 0:
                    connection.rollback()
                    return None
                self._committed(cursor, observed)
                cursor.execute(
                    "SELECT h.commit_hash FROM dolt_history_hq_config_publications h "
                    "JOIN dolt_commit_ancestors a ON a.commit_hash=h.commit_hash "
                    "JOIN dolt_log l ON l.commit_hash=h.commit_hash "
                    "WHERE h.publication_id=%s AND h.publication_sequence=1 "
                    "AND h.generation=%s AND h.expected_parent_revision=%s "
                    "AND h.documents_sha256=%s AND h.document_count=%s "
                    "AND a.parent_hash=%s AND a.parent_index=0",
                    (
                        publication_id,
                        self.settings["generation"],
                        expected_schema_parent,
                        documents_sha256,
                        document_count,
                        expected_schema_parent,
                    ),
                )
                candidates = {row[0] for row in cursor.fetchall()}
                if len(candidates) > 1:
                    raise SqlConfigError("initial publication history is ambiguous")
                if not candidates:
                    connection.rollback()
                    return None
                committed = candidates.pop()
            connection.rollback()
            return self._initial_receipt_at(
                committed,
                expected_schema_parent,
                publication_id,
                documents_sha256,
                document_count,
                beadyard_id,
                deadline=deadline,
            )
        except SqlConfigError:
            raise
        except Exception:
            raise SqlConfigError("initial publication recovery unavailable") from None
        finally:
            connection.close()

    def publish_snapshot(
        self,
        documents,
        *,
        expected_revision,
        explicit_adoption=False,
        publication_id=None,
        deadline=None,
    ):
        """Publish once. A ``deadline`` (monotonic) spent before the write is sent raises
        :class:`SqlConfigDeadline`; once the write may have gone out the outcome is
        :class:`PublicationUnknown` (recover by ``recover_publication``)."""
        return self._publish_snapshot(
            documents,
            expected_revision=expected_revision,
            explicit_adoption=explicit_adoption,
            publication_id=publication_id,
            deadline=deadline,
        )

    def repair_snapshot(self, documents, *, expected_revision):
        """Replace a semantically invalid prior HEAD by its exact original CAS.

        The candidate is fully validated before any DML. Only the privileged
        publisher may inspect the invalid prior carrier; normal reads still deny.
        """
        return self._publish_snapshot(
            documents, expected_revision=expected_revision, allow_invalid_previous=True
        )

    def _publish_snapshot(self, documents, *, expected_revision, **kwargs):
        from . import hq_authority_fence_notice as notice

        probe = notice.probe_authority(self)
        try:  # the notice must judge the documents actually committed (with fleet.json)
            documents = _validated_with_fleet_json(documents)
        except Exception:  # noqa: BLE001 - the core refuses the invalid candidate itself
            pass
        notice.announce_before(probe, expected_revision, documents)
        try:
            published = self._publish_snapshot_core(
                documents, expected_revision=expected_revision, **kwargs
            )
        finally:
            config_publish_signal.published()  # seen by this process's next config load
        notice.announce_after(probe, published.commit_revision, documents)
        return published

    def _publish_snapshot_core(
        self,
        documents,
        *,
        expected_revision,
        allow_invalid_previous=False,
        explicit_adoption=False,
        publication_id=None,
        deadline=None,
    ):
        documents = _validated_with_fleet_json(documents)
        _require_time(deadline)
        if not isinstance(expected_revision, str) or not expected_revision:
            raise SqlConfigError("original expected configuration revision required")
        if publication_id is None:
            publication_id = str(uuid.uuid4())
        else:
            try:
                parsed_publication = uuid.UUID(publication_id)
            except (TypeError, ValueError):
                raise SqlConfigError("immutable publication ID invalid") from None
            if parsed_publication.version != 4 or str(parsed_publication) != publication_id:
                raise SqlConfigError("immutable publication ID invalid")
        bounded = {} if deadline is None else {"deadline": deadline}
        target_version = self._publication_preflight(
            documents,
            expected_revision=expected_revision,
            allow_invalid_previous=allow_invalid_previous,
            explicit_adoption=explicit_adoption,
            **bounded,
        )
        _require_time(deadline)
        committed_hash = publish_documents(
            self.history,
            documents,
            schema_version=target_version,
            expected_revision=expected_revision,
            publication_id=publication_id,
        )
        # DOLT_COMMIT commits the SQL transaction; rollback cannot undo it. A failed or
        # differing readback leaves the outcome uncertain: recover by the original UUID.
        try:
            snapshot = self.load_snapshot(revision=committed_hash, **bounded)
        except Exception:
            raise PublicationUnknown(publication_id, expected_revision) from None
        if snapshot.documents != documents:
            raise PublicationUnknown(publication_id, expected_revision)
        return snapshot

    def _publication_preflight(
        self,
        documents,
        *,
        expected_revision,
        allow_invalid_previous,
        explicit_adoption,
        deadline=None,
    ):
        """The publisher's read-only checks of the original parent; the storage version.

        Identity, the exact expected head, a clean working tree, the table allowlist, the
        committed (or, for repair, raw) previous carrier, beadyard identity, the version
        monotonicity and the host floor, all before the port publish is attempted. The port
        publish re-checks the head, the working tree and the allowlist in its own transaction.
        """
        connection, deadline = self._open("publisher", deadline=deadline)
        try:
            binding = self.settings["publisher"]
            timeout = min(binding["read_timeout"], binding["write_timeout"])
            with _bounded_cursor(connection, deadline, timeout) as cursor:
                self._identity(cursor, "publisher")
                cursor.execute("START TRANSACTION")
                head = self._head(cursor)
                if head != expected_revision:
                    raise SqlConfigError("expected configuration revision changed")
                # A trusted publisher has branch-wide staging power. Refuse a dirty
                # working tree instead of silently absorbing unrelated edits.
                cursor.execute("SELECT * FROM dolt_status")
                if cursor.fetchall():
                    raise SqlConfigError("HQ config working tree is dirty")
                cursor.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema=DATABASE() AND table_type='BASE TABLE' "
                    "AND table_name NOT LIKE 'dolt\\_%' ORDER BY table_name"
                )
                visible = {row[0] for row in cursor.fetchall()}
                if visible != set(TABLES):
                    raise SqlConfigError("HQ config schema table allowlist changed")
                backend, generation, sequence, previous_documents, previous_version = (
                    self._committed(cursor, head, validate_semantics=not allow_invalid_previous)
                )
                try:
                    proposed_id = validate_publication_identity(
                        previous_documents, documents, explicit_adoption=explicit_adoption
                    )
                except BeadyardIdentityError:
                    raise SqlConfigError("beadyard identity publication conflict") from None
                _check_plugin_settings(documents, previous_documents)
                target_version = max(previous_version, 2 if proposed_id is not None else 1)
                if target_version < previous_version:
                    raise SqlConfigError("HQ config storage version cannot regress")
                _validate_carrier(documents, version=target_version)
                self._check_floor(cursor, backend, generation, sequence, head, deadline=deadline)
            connection.rollback()
            return target_version
        except SqlConfigError:
            _quiet_rollback(connection)
            raise
        except Exception as exc:
            _quiet_rollback(connection)
            if getattr(exc, "args", (None,))[0] in (1213, 1205):
                raise SqlConfigError("configuration publication CAS conflict") from None
            raise SqlConfigError("configuration publication failed") from None
        finally:
            connection.close()


def _quiet_rollback(connection):
    try:
        connection.rollback()
    except Exception:  # noqa: BLE001, S110 - the read transaction is abandoned either way
        pass
