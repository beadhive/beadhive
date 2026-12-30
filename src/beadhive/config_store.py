"""Compatibility collaborators for canonical configuration persistence ports."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from io import StringIO
from pathlib import Path

from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError

from . import config_paths, config_publish_signal
from .adapters import userfile
from .modules.config.adapters import validation_verdicts
from .modules.config.adapters.yaml_store import RoundTripYamlStore, round_trip_yaml
from .modules.config.application.resolution import deep_merge
from .modules.config.domain.ports import ConfigScope, FleetConfigDocument

_mutation_lock = threading.RLock()
_load_cache_lock = threading.RLock()
_load_cache: dict[tuple[tuple, tuple], str] = {}
#: SQL effective-config derivations keyed by exact (fleet.yaml content digest, HOST JSON).
#: This memoizes pure parsing/validation only, never a snapshot: see ``_load_sql``.
_SQL_EFFECTIVE_MAX = 4
_sql_effective: OrderedDict[tuple[str, str], str] = OrderedDict()
_sql_effective_lock = threading.Lock()
#: The committed SQL fleet.yaml's validated mapping, keyed by its content digest (one entry).
_sql_fleet: dict[str, object] = {}


@dataclass(frozen=True)
class _FleetTransaction:
    sql_selected: bool
    binding_fingerprint: str
    store: object | None = None
    snapshot: object | None = None


_fleet_transaction: ContextVar[_FleetTransaction | None] = ContextVar(
    "fleet_transaction", default=None
)
_fleet_read_host: ContextVar[Mapping | None] = ContextVar("fleet_read_host", default=None)
#: Set for a command whose config reads only feed hive-local work (the ``bh bd`` passthrough);
#: only then may an ordinary SQL fleet read degrade to the cached verified snapshot (bh-kjxe9).
_hive_local_reads: ContextVar[bool] = ContextVar("hive_local_reads", default=False)


#: The per-invocation effective-config memo (``bh-pc9rf``): OPT-IN, entered by a one-shot CLI
#: verb (``cli_entrypoint.main`` before the command tree is imported, and ``cli._root``) and
#: never by a long-lived service. On a SQL-HQ host every ``load`` re-qualifies the committed
#: fleet snapshot (about 1.3 s); one ``bh work outbox show`` used to pay it 7 times. Inside the
#: scope the first successful load is reused while the HOST / Git-fleet file signatures still
#: match and it is younger than :data:`PROCESS_LOAD_TTL_SECONDS` (the backstop for a SQL fleet
#: change made by another process); an in-process write clears it (:func:`clear_load_cache`),
#: and leaving the outermost scope drops it, so nothing outlives the invocation or a test.
PROCESS_LOAD_TTL_SECONDS = 30.0

#: Injectable monotonic clock so the TTL is tested with a fake, never with sleeps.
_clock: Callable[[], float] = time.monotonic
_process_depth = 0
_process_entry: tuple[tuple, float, str] | None = None  # (key, loaded at, effective JSON)
#: The validated HOST document of the same scope, keyed by the file's signature (bh-25fvb): an
#: intake host check read and re-validated it about 10 times (0.6 s). Handed out as a copy.
_process_host: tuple[tuple, object] | None = None


@contextmanager
def process_load_memo() -> Iterator[None]:
    """Opt this invocation into one effective-config load (see :data:`PROCESS_LOAD_TTL_SECONDS`).
    Re-entrant; the memo is dropped when the outermost scope ends."""
    global _process_depth, _process_entry, _process_host
    with _load_cache_lock:
        _process_depth += 1
    try:
        yield
    finally:
        with _load_cache_lock:
            _process_depth -= 1
            if _process_depth <= 0:
                _process_depth, _process_entry, _process_host = 0, None, None


def _memoized(key: tuple | None) -> str | None:
    if key is None:
        return None
    with _load_cache_lock:
        entry = _process_entry if _process_depth > 0 else None
    if entry is None or entry[0] != key or _clock() - entry[1] >= PROCESS_LOAD_TTL_SECONDS:
        return None
    return entry[2]


def _memoize(key: tuple | None, loaded_at: float, payload: str) -> None:
    global _process_entry
    if key is None:
        return
    with _load_cache_lock:
        if _process_depth > 0:
            _process_entry = (key, loaded_at, payload)


@contextmanager
def hive_local_reads():
    """Mark the enclosed config reads as hive-local (see :data:`_hive_local_reads`)."""
    token = _hive_local_reads.set(True)
    try:
        yield
    finally:
        _hive_local_reads.reset(token)


def fleet_transaction_active() -> bool:
    active = _fleet_transaction.get()
    return active is not None and active.sql_selected


# Public compatibility seams. The adapter scopes access with ``yaml_lock``; its standalone
# default constructs one parser per operation.
yaml = round_trip_yaml()
yaml_lock = threading.Lock()


def _store(api) -> RoundTripYamlStore:
    return RoundTripYamlStore(
        path_for=lambda scope: (
            api.fleet_path() if scope == ConfigScope.FLEET else api.config_path()
        ),
        binary_alias=api.BINARY_ALIAS,
        yaml_factory=lambda: api._yaml,
        yaml_lock=api._yaml_lock,
        mutation_lock=_mutation_lock,
    )


def mutation(path: Path):
    store = RoundTripYamlStore(
        path_for=lambda _scope: path,
        yaml_factory=lambda: yaml,
        yaml_lock=yaml_lock,
        mutation_lock=_mutation_lock,
    )
    return store.transaction(ConfigScope.HOST)


def load_path(api, path: Path, *, missing_ok: bool = False):
    return _store(api).load_path(path, missing_ok=missing_ok)


def _validate_settings(api, document, *, scope: str) -> None:
    # Imported on first validation, not with this module: the process entry point enters
    # ``process_load_memo`` before any command tree is composed, and the validator's JSON Schema
    # and contract graph belong to the config read itself, not to that startup (bh-bpi6ws).
    from .hq_document_validation import DocumentValidationError, validate_settings_mapping

    # Preserve the canonical layer-qualified invalid/future version diagnostic
    # before the value-free raw-shape gate rejects the same document.
    api._assert_mutable_schema_version(document, scope)
    key = validation_verdicts.mapping_key(scope, document)
    if validation_verdicts.passed("settings", key):
        return
    try:
        validate_settings_mapping(document, scope=scope)
    except DocumentValidationError as exc:
        raise getattr(api, "ConfigError", ValueError)(str(exc)) from None
    validation_verdicts.record("settings", key)


def load_host_raw_for_repair(api):
    """Read opaque HOST YAML for an explicit editor/migration, never for admission."""
    return load_path(api, api.config_path())


def load_raw_for_diagnostics(api):
    """Read opaque local source for explicit diagnostics, never a usable view.

    A malformed HOST must not cause a diagnostic command to consult a selected
    SQL backend or treat a local Git mirror as its authority. This port is only
    used by ``config validate`` and the literal warning path after a usable
    read has already failed.
    """
    host = load_host_raw_for_repair(api)
    try:
        selected, _ = _validated_selection(api, host)
    except api.ConfigError:
        # A malformed selector does not authorize treating a local Git mirror
        # as the central source even for an explicit diagnostic.
        return host
    if selected:
        return host
    try:
        fleet = load_path(api, api.fleet_path(), missing_ok=True)
    except YAMLError:
        raise api.ConfigError("fleet configuration YAML syntax invalid") from None
    return deep_merge(fleet, host)


def load_host(api):
    """The validated HOST document. Inside :func:`process_load_memo` a document already read and
    validated is reused (a copy) while the file's signature still matches; outside it, and for
    any other file, it is read afresh."""
    signature = None
    if hasattr(api, "config_path"):
        try:
            signature = _file_signature(api.config_path())
        except OSError:
            signature = None
    with _load_cache_lock:
        entry = _process_host if _process_depth > 0 else None
    if signature is not None and entry is not None and entry[0] == signature:
        return deepcopy(entry[1])
    try:
        document = load_host_raw_for_repair(api)
    except YAMLError:
        raise api.ConfigError("host configuration YAML syntax invalid") from None
    # A byte-identical HOST this code already validated on this host is not re-validated by
    # every process (bh-jnx6ag): the check is a pure function of those bytes and this code.
    digest = _stable_host_digest(api, signature)
    if digest is None or not _host_validated(digest):
        _validate_settings(api, document, scope="host")
        if digest is not None:
            _remember_host_validated(digest)
    _remember_host(signature, document)
    return document


def _remember_host(signature: tuple | None, document) -> None:
    global _process_host
    if signature is None or signature[1:] == (None,):
        return
    with _load_cache_lock:
        if _process_depth > 0:
            _process_host = (signature, deepcopy(document))


def load_fleet_raw_for_repair(api):
    """Read local Git source for repair; SQL remains a qualified committed read."""
    if sql_selected(api):
        return load_fleet(api)
    return load_path(api, api.fleet_path(), missing_ok=True)


def _validated_selection(api, host) -> tuple[bool, str]:
    """Validate the HOST selector and pin the selected backend plus HQ identity.

    The central (non-Git) HQ is selected by ``hq.sql.enabled`` on a ``route: sql`` host, or by
    ``hq.route: api`` alone (bh-e437a): an api host reads committed config through the
    hq-service port and carries no ``hq.sql`` binding."""
    from .beadyard_identity import parse_id
    from .hq_port import HqRouteError, configured_route
    from .modules.config.contracts import HqApiConfig, HqSqlConfig

    error_type = getattr(api, "ConfigError", ValueError)
    try:
        route = configured_route(host)
    except HqRouteError as exc:
        raise error_type(str(exc)) from None
    try:
        hq = host.get("hq", {})
        sql = HqSqlConfig.model_validate(hq.get("sql", {}))
        mode = hq.get("mode", "git")
        selected = sql.enabled
        beadyard_id = hq.get("beadyard_id")
        if beadyard_id is not None:
            beadyard_id = parse_id(beadyard_id)
        if route == "api":
            binding = {
                "route": route,
                "api": HqApiConfig.model_validate(hq.get("api", {})).model_dump(mode="json"),
            }
        else:
            binding = {"sql": sql.model_dump(mode="json")} if selected else {}
        fingerprint = hashlib.sha256(
            json.dumps(
                {"mode": mode, "beadyard_id": beadyard_id, **binding},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    except (ValueError, TypeError, AttributeError):
        # Minimal facade collaborators also call this port; never leak Pydantic's
        # rejected values, even when they do not expose the public ConfigError.
        raise error_type("invalid SQL HOST bootstrap") from None
    if route == "api":
        if mode not in ("git", "dolt-server", "api"):
            raise error_type("unsupported HQ configuration mode")
        return True, fingerprint
    if mode not in ("git", "dolt-server") or (not selected and mode != "git"):
        raise error_type("unsupported HQ configuration mode")
    return selected, fingerprint


def sql_selected(api, host=None) -> bool:
    """The HOST switch alone selects the central HQ (``hq.sql.enabled``, or ``hq.route: api``);
    a mutation pins its original binding."""
    if host is None:
        try:
            host = api.load_host()
        except FileNotFoundError:
            host = CommentedMap()
    selected, fingerprint = _validated_selection(api, host)
    active = _fleet_transaction.get()
    if active is not None and (
        selected != active.sql_selected or fingerprint != active.binding_fingerprint
    ):
        raise api.ConfigError("selected HOST binding changed during fleet transaction")
    return selected


def _sql_attachment(api, host=None, *, hive_local=False):
    from .hq_control_plane import attach_fleet_config

    host = host if host is not None else api.load_host()
    # Pass the flag only when set, so the ordinary read keeps its exact original call shape.
    extra = {"hive_local": True} if hive_local else {}
    return attach_fleet_config(bootstrap=host.get("hq") or {}, **extra)


def _effective_sql_snapshot(api, host=None, *, hive_local=False):
    """The committed snapshot an ordinary effective read uses: the elected-tenure cache
    (:mod:`beadhive.hq_tenure_cache`, bh-ofszz), refreshed by the host daemon, falling back to
    one live per-process read that seeds it. Mutations, seeds, backend switches and readbacks
    keep calling :func:`_sql_attachment` directly: nothing that publishes reads the cache.

    With the cache off (:func:`beadhive.hq_tenure_cache.enabled`: no trust profile learned and
    no ``hq.tenure_cache`` set) this is exactly the live read, `hive_local` included. With it on,
    a hive-local read the cache cannot serve still gets the bounded-age degraded snapshot
    (bh-kjxe9); that snapshot never seeds the cache."""
    from . import hq_tenure_cache
    from .hq_sql_config import SqlConfigUnavailable

    host = host if host is not None else api.load_host()
    if not hq_tenure_cache.enabled(host):
        # main's exact call shapes: the flag is passed only when set
        if hive_local:
            return _sql_attachment(api, host, hive_local=True)[1]
        return _sql_attachment(api, host)[1]
    try:
        return hq_tenure_cache.read_snapshot(host, lambda: _sql_attachment(api, host)[1])
    except SqlConfigUnavailable:
        if not hive_local:
            raise
    # Outside the handler: the second read's error must not carry the first one's outage.
    return _sql_attachment(api, host, hive_local=True)[1]


def _fleet_document(api, snapshot):
    document = next((item for item in snapshot.documents if item.path == "fleet.yaml"), None)
    if document is None:
        raise api.ConfigError("committed SQL fleet document missing")
    with api._yaml_lock:
        fleet = api._yaml.load(StringIO(document.content))
    if not isinstance(fleet, Mapping):
        raise api.ConfigError("committed SQL fleet document invalid")
    _validate_settings(api, fleet, scope="fleet")
    if (fleet.get("hq") or {}).get("mode") != "dolt-server":
        raise api.ConfigError("committed HQ mode does not match SQL host binding")
    return fleet


def load_fleet(api):
    # A transaction must recheck the live binding; only an ordinary effective
    # read may reuse the HOST it just selected at the facade boundary.
    host = None if _fleet_transaction.get() is not None else _fleet_read_host.get()
    if not sql_selected(api, host):
        try:
            fleet = load_path(api, api.fleet_path(), missing_ok=True)
        except YAMLError:
            raise api.ConfigError("fleet configuration YAML syntax invalid") from None
        _validate_settings(api, fleet, scope="fleet")
        return fleet
    active = _fleet_transaction.get()
    if active is not None:
        return _fleet_document(api, active.snapshot)
    # Only an ordinary read outside any transaction, inside a hive-local command, may degrade
    # to main's bounded-age cached verified snapshot (bh-kjxe9).
    snapshot = _effective_sql_snapshot(api, host, hive_local=_hive_local_reads.get())
    # Like `_load_sql`'s derivation memo: a byte-identical committed fleet.yaml is parsed and
    # validated once per process (bh-ofszz); each caller gets its own copy to edit.
    document = next(
        (item for item in getattr(snapshot, "documents", ()) if item.path == "fleet.yaml"), None
    )
    key = (
        hashlib.sha256(document.content.encode("utf-8")).hexdigest()
        if document is not None and isinstance(document.content, str)
        else None
    )
    with _sql_effective_lock:
        fleet = _sql_fleet.get(key) if key is not None else None
    if fleet is None:
        fleet = _fleet_document(api, snapshot)
        if key is not None:
            with _sql_effective_lock:
                _sql_fleet.clear()
                _sql_fleet[key] = fleet
    return deepcopy(fleet)


def fleet_snapshot(api):
    """Return current committed SQL documents and their provenance."""
    if not sql_selected(api):
        return None
    active = _fleet_transaction.get()
    return active.snapshot if active is not None else _sql_attachment(api)[1]


def publish_fleet_document(api, path: str, content: str | None):
    """Replace/delete one committed document against the transaction's first head."""
    active = _fleet_transaction.get()
    if active is None or not active.sql_selected:
        raise api.ConfigError("SQL document publication requires an original-revision transaction")
    sql_selected(api)  # no document or file write after a HOST backend/binding switch
    store, snapshot = active.store, active.snapshot
    found = False
    documents = []
    for item in snapshot.documents:
        if item.path == path:
            found = True
            if content is not None:
                documents.append(FleetConfigDocument(path, content))
        else:
            documents.append(item)
    if content is not None and not found:
        documents.append(FleetConfigDocument(path, content))
    if content is None and not found:
        raise FileNotFoundError(path)
    published = store.publish_snapshot(tuple(documents), expected_revision=snapshot.commit_revision)
    _published_new_revision()
    return published


def _published_new_revision() -> None:
    """This host just moved HQ's committed revision: drop the elected-tenure cache record so
    every process on the host reads it afresh (a publisher elsewhere is learned at the next
    refresh; the reader's floor also keys the record), then the process-local memos."""
    from .hq_tenure_cache import invalidate

    invalidate()
    clear_load_cache()


@contextmanager
def fleet_mutation(api):
    active = _fleet_transaction.get()
    if active is not None:
        if active.sql_selected:
            raise api.ConfigError("nested fleet revision transaction")
        sql_selected(api)  # retain the original Git selection in nested legacy edits
        with mutation(api.fleet_path()):
            yield
        return
    try:
        host = api.load_host()
    except FileNotFoundError:
        host = CommentedMap()
    selected = sql_selected(api, host)
    _, fingerprint = _validated_selection(api, host)
    store, snapshot = _sql_attachment(api, host) if selected else (None, None)
    token = _fleet_transaction.set(_FleetTransaction(selected, fingerprint, store, snapshot))
    try:
        if selected:
            yield
        else:
            with mutation(api.fleet_path()):
                yield
    finally:
        _fleet_transaction.reset(token)


def _file_signature(path: Path) -> tuple:
    """Return the read-cache identity for a config path, including absence."""
    try:
        stat = path.stat()
    except FileNotFoundError:
        return (str(path), None)
    return (str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def clear_load_cache() -> None:
    """Invalidate the process-local effective-config memo after an in-process write."""
    global _process_entry, _process_host
    with _load_cache_lock:
        _load_cache.clear()
        _process_entry = _process_host = None
    with _sql_effective_lock:
        _sql_effective.clear()
        _sql_fleet.clear()
    _drop_shared_effective()  # a write on this host: no other process may reuse the old read
    from .hq_tenure_cache import reset

    reset()  # the tenure cache's per-process memo (its on-disk record is the daemon's)


config_publish_signal.subscribe(clear_load_cache)  # a direct store publish (bh-pc9rf)


def leaf_paths(node, prefix: str = ""):
    yield from (path for path, _ in leaf_items(node, prefix))


def leaf_items(node, prefix: str = ""):
    if isinstance(node, Mapping):
        for key, value in node.items():
            yield from leaf_items(value, f"{prefix}.{key}" if prefix else str(key))
    elif prefix:
        yield prefix, node


def fleet_override_violations(host) -> list[str]:
    from . import config_partition

    return [
        path
        for path, value in leaf_items(host)
        if config_partition.partition_of(path) == config_partition.FLEET
        and not config_partition.host_override_value_allowed(path, value)
    ]


def _load_uncached(api):
    try:
        host = api.load_host()
    except FileNotFoundError:
        fleet = _load_fleet_for_host(api, CommentedMap())
        if not fleet:
            raise
        return fleet, False
    if sql_selected(api, host):
        return host, True
    fleet = _load_fleet_for_host(api, host)
    if not fleet:
        return host, False
    api._reject_fleet_overrides(host)
    merged = api._deep_merge(fleet, host)
    _validate_settings(api, merged, scope="host")
    return merged, False


def _load_fleet_for_host(api, host):
    """Keep the public facade seam without parsing the already-selected HOST again."""
    token = _fleet_read_host.set(host)
    try:
        return api.load_fleet()
    finally:
        _fleet_read_host.reset(token)


def _load_sql(api, host) -> str:
    """Return the effective SQL-selected config as a JSON payload.

    ``host`` is the HOST mapping ``_load_uncached`` already parsed and passed through
    ``sql_selected`` (which also pins an active transaction's binding), so it is not re-read
    twice more here. The committed snapshot comes from the elected-tenure cache (bh-ofszz):
    the host daemon requalifies the revision, the rollback floor and the snapshot's validity on
    its refresh timer, and a command reads its record (or, with no current record, reads HQ
    once per process and seeds it). The pure derivation from the returned bytes (fleet.yaml
    parse + settings validation + merge, ~0.5 s) is memoized, keyed by the exact fleet.yaml
    content and HOST, so a byte-identical revision is not re-parsed by every seam of a long
    validation run (bh-931we).
    """
    active = _fleet_transaction.get()
    if active is not None:
        return _derive_sql(api, host, active.snapshot)
    shared, before = _shared_effective(host)
    if shared is not None:
        return shared
    read_started = _wall_clock()
    with _remembered_validation():
        snapshot = _effective_sql_snapshot(api, host)
        payload = _derive_sql(api, host, snapshot)
    _remember_shared_effective(host, snapshot, payload, read_started=read_started, before=before)
    return payload


@contextmanager
def _remembered_validation() -> Iterator[None]:
    """Reuse validation passes for this read, on the terms of the cross-process cache: a
    ``trusted`` host with :data:`SHARED_EFFECTIVE_ENV` not off.
    Anywhere else, and on any doubt, every check runs as before."""
    import sysconfig

    import beadhive

    from . import host_roles

    directory, identity = None, ""
    try:
        if _shared_enabled():
            from . import hq_authority_enforce

            state = _shared_dir()
            code = _code_identity()
            if state is not None and code and hq_authority_enforce.mode() == "trusted":
                directory = state.parent / validation_verdicts.DIRECTORY
                # HOME: validators expand "~" in paths.
                identity = _digest_text(json.dumps([code, os.path.expanduser("~"), "trusted"]))
    except Exception:  # noqa: BLE001 - any doubt: validate
        directory = None
    if directory is None:
        yield
        return
    with validation_verdicts.remembering(
        directory,
        identity,
        read=_owner_only_bytes,
        write=_write_shared,
        started_ns=beadhive.IMPORTED_NS,
        installed=Path(sysconfig.get_paths()["purelib"]),
        package=Path(beadhive.PACKAGE_DIR),
        warnings=lambda: host_roles.DEPRECATION_USES,
    ):
        yield


def _derive_sql(api, host, snapshot) -> str:
    """The effective JSON payload of `snapshot` under `host` (memoized on exact bytes)."""
    document = next((item for item in snapshot.documents if item.path == "fleet.yaml"), None)
    key = None
    if document is not None and isinstance(document.content, str):
        key = (
            hashlib.sha256(document.content.encode("utf-8")).hexdigest(),
            json.dumps(host, separators=(",", ":")),
        )
        with _sql_effective_lock:
            payload = _sql_effective.get(key)
            if payload is not None:
                _sql_effective.move_to_end(key)
                return payload
    fleet = _fleet_document(api, snapshot)
    api._reject_fleet_overrides(host)
    merged = api._deep_merge(fleet, host)
    _validate_settings(api, merged, scope="host")
    payload = json.dumps(merged, separators=(",", ":"))
    if key is not None:
        with _sql_effective_lock:
            _sql_effective[key] = payload
            while len(_sql_effective) > _SQL_EFFECTIVE_MAX:
                _sql_effective.popitem(last=False)
    return payload


# ---- the cross-process effective-config cache (bh-jnx6ag) -----------------------------------
#
# Every ``bh`` process used to read and verify the committed HQ snapshot from scratch (about
# 3.5 s of a ``bh bd show`` that ``bd`` answers in 0.4 s, bh-qrsec): the elected-tenure cache
# (bh-ofszz) is off on a host that never learned a trust profile, and the in-process memos
# (bh-931we, bh-pc9rf) die with the process. This cache lets the next process on the host reuse
# the effective config one process just derived from a snapshot it read *live and verified*
# (`_effective_sql_snapshot` → the store's ``load_snapshot``: document hashes, publication
# witness, rollback floor; on ``hq.route: api`` the signed-authority binding too).
#
# It sits at this seam, so both central routes use it. It is used only in ``trusted`` authority
# mode, the mode in which a cached verified snapshot may already stand in for a live read
# (``load_snapshot_or_cached``, bh-kjxe9) and in which no operator signature is verified; a
# ``signed`` host keeps one live, signature-verified read per command. An entry is served only
# while ALL of:
#
# * its owner-only regular file (this uid, no group/world bits, not a symlink) parses, carries
#   this schema and its payload digest;
# * the code identity, HQ route, HOST layer (the validated mapping's digest) and resolved
#   authority mode equal the current ones (a switch to ``signed`` never reuses an entry);
# * the host's restore floor (``hq.sql.floor_path`` / ``hq.api.floor_path``) is the same
#   owner-only file with the same bytes (a floor raise or a new verified revision misses);
# * the clock is inside the snapshot's own validity window — ``[fetched_at, valid_until)``,
#   ``hq.sql.cache_ttl`` / the api validity, and never past :data:`SHARED_EFFECTIVE_MAX_S`.
#   That is the window the store itself declared the snapshot valid for, and the bound the
#   in-process memo already accepts (:data:`PROCESS_LOAD_TTL_SECONDS`).
#
# Anything else is a miss: the full live read and every check run as before, and the entry is
# rewritten. Only a snapshot read live during this very call seeds an entry (a tenure-cache or
# degraded snapshot never does), and only with no fleet transaction active. A same-host publish
# or config write drops every entry (:func:`clear_load_cache`). ``BH_HQ_CONFIG_CACHE=off``
# turns the cache off (the variable is unset by default).
#
# Who writes the entry (bh-hoxky7.4): only a ``bh`` command still in its startup, the one
# process that can record the ``nudges`` count. ``cli_entrypoint`` declares it
# (:func:`declare_startup_writer`) unless argv can never count (``--help``/``-h``/``--dry-run``,
# completion), and :func:`note_startup_nudges` ends it. Every other process (the service
# modules, also through ``bh _service``; ``bh-host-daemon``; ``bh-mcp``; the frame bridge; any
# other module or library use; a command after its startup) writes a second file,
# ``service-<name>``, which a command in startup and a native reader never open: an entry they
# wrote would stay uncounted and leave native missing until it expired. Such a process reads
# whichever of the two files was read from HQ last, under the same checks, so it makes no more
# live reads than one shared file did.
#
# Schema 2 (bh-dxg2hd) also stamps each entry with what a NATIVE reader needs to answer from it
# without starting Python (M4 tier 1, option (b) of docs/spikes/bh-bevbqq-native-fleet-options.md).
# The contract is :data:`SHARED_EFFECTIVE_SCHEMA_DOC`; Python's own reader ignores those fields.

SHARED_EFFECTIVE_ENV = "BH_HQ_CONFIG_CACHE"
SHARED_EFFECTIVE_DIR = "hq-effective-config"
SHARED_EFFECTIVE_SCHEMA = 2
#: The per-code HOST verdict file (``host-<code[:32]>.json``) keeps its own schema: it carries no
#: payload, so a reader scanning for effective-config entries skips it on the schema alone.
SHARED_HOST_VERDICT_SCHEMA = 1
#: The variables that select which files a read uses (home, HOST file, HQ checkout, ``~``, and
#: their legacy ``WS_*`` aliases), how it resolves the HQ route and the authority mode, or
#: whether it may reuse an entry at all (:data:`SHARED_EFFECTIVE_ENV`), in the order
#: :func:`_selecting_env_digest` hashes them. A writer run under any of them never lets a reader
#: without it answer. A non-empty ``BH_HQ_OPERATOR_SETTINGS`` names a file whose CONTENT sets
#: the mode, so an entry written under one is also ``stale``.
SHARED_EFFECTIVE_SELECTING_ENV = (
    "BH_HOME",
    "WS_HOME",
    "BH_CONFIG",
    "WS_CONFIG",
    "BH_HQ",
    "WS_HQ",
    "HOME",
    "BH_HQ_ROUTE",
    "BH_HQ_AUTHORITY_MODE",
    "BH_HQ_AUTHORITY_ENFORCE",
    "BH_HQ_OPERATOR_SETTINGS",
    SHARED_EFFECTIVE_ENV,
)


def _env_aliases(*, deprecated_only: bool) -> tuple[str, ...]:
    """The aliases of :class:`config_paths.Env`, in field order: every one, or only the
    deprecated (non-first) ones. A deprecated alias set to a non-empty value can draw a
    deprecation diagnostic from whichever read resolves its field, at a point in the run no entry
    records, so a native reader refuses under each (:data:`SHARED_EFFECTIVE_SCHEMA_DOC`)."""
    names: list[str] = []
    for field in config_paths.Env.model_fields.values():
        choices = getattr(field.validation_alias, "choices", ())
        names.extend(str(name) for name in choices[1 if deprecated_only else 0 :])
    return tuple(names)


#: The legacy ``WS_*`` aliases under which a native reader refuses outright, derived from
#: :class:`config_paths.Env` so an alias is covered the moment it is declared there.
SHARED_EFFECTIVE_REFUSING_ENV = _env_aliases(deprecated_only=True)
#: The names a native reader accepts in their exact upper-case spelling only: every alias of
#: :class:`config_paths.Env` (pydantic-settings matches them case-insensitively, so ``bh_home``
#: or ``Bh_Config`` moves Python's home or HOST file while ``env_sha256``, which hashes the exact
#: names, does not move) and every digested ``BH_*`` name. ``HOME`` is not one: Python reads it
#: through ``os.path.expanduser``, exact-case. A variable whose name lower-cases (``str.lower``,
#: as pydantic-settings compares) to one of these, under any other spelling, is a refusal; an
#: entry written under one is ``stale`` (:data:`SHARED_EFFECTIVE_SCHEMA_DOC`).
SHARED_EFFECTIVE_EXACT_CASE_ENV = tuple(
    dict.fromkeys(
        (
            *_env_aliases(deprecated_only=False),
            *(name for name in SHARED_EFFECTIVE_SELECTING_ENV if name.startswith("BH_")),
        )
    )
)


def off_spelling_env(environ: Mapping[str, str] | None = None) -> list[str]:
    """The variables of `environ` (default ``os.environ``) set under a spelling of a
    :data:`SHARED_EFFECTIVE_EXACT_CASE_ENV` name other than its exact one, sorted."""
    exact = {name.lower(): name for name in SHARED_EFFECTIVE_EXACT_CASE_ENV}
    names = os.environ if environ is None else environ
    return sorted(name for name in names if name.lower() in exact and name != exact[name.lower()])


SHARED_EFFECTIVE_SCHEMA_DOC = r"""The schema 2 cross-process effective-config entry.

Path: ``<home>/state/hq-effective-config/<name>.json`` (see also
``docs/HQ.md#config-cache-schema-2``).

Precondition: a native reader runs only behind the native startup environment gate
(``crates/beadhive/src/native/env.rs``, ``Env::startup_doubt``), which hands the invocation to
Python on a variable set twice, shell completion, any ``PYTHON*`` variable, any ``WS_*`` variable
(compared ASCII upper-cased) and any ``BH_*`` name (compared ASCII upper-cased) other than the
exact spellings it allows. That gate owns the settings Python reads that no entry digests: it
passes through only the ones the native ports implement (``BH_DEBUG``, ``BH_DEV`` ...) and
delegates on the rest (``BH_WORK__*``, ``BH_HQ_TENURE_CACHE`` ...). The rules below are in
addition to it, never a replacement for it, and a reader without it may not answer from an
entry at all.

``<home>`` resolves as Python's ``config.home()`` does (``config_paths.Env``, a
pydantic-settings model that ignores EMPTY values and matches names CASE-INSENSITIVELY): the
first of ``BH_HOME``, ``WS_HOME`` that is set to a non-empty value, else ``~/.beadhive``. Only
the exact upper-case spellings count here, because the off-spelling refusal below has already
refused any other. Set-but-empty is unset there and in every other rule below that reads a
variable's value. ``~`` expands as Python's ``os.path.expanduser`` does: to ``$HOME`` whenever
``HOME`` is set, EVEN TO THE EMPTY STRING (``~/.ws`` is then ``/.ws``), and to the passwd
entry's home directory only when ``HOME`` is unset (unlike a reader that treats an empty
``HOME`` as unset); ``HOME`` itself is read exact-case. That directory location, the first
three outright refusals below and the ``~/.ws`` refusal (under ``stderr``) are the only places a
native reader interprets a variable itself: it never re-derives a file path from the
environment, it digests the paths the entry names, and only once ``env_sha256`` (which hashes
the raw values, empty or not) matched.

A native reader first refuses outright (reads no entry) when any variable is set, to any value
(empty included), under a spelling of one of the names below other than its exact upper-case
one: when the variable's name, lower-cased with Python's ``str.lower`` (as pydantic-settings
compares: U+212A KELVIN SIGN lower-cases to ``k``), equals one of these names lower-cased
and is not that name (:data:`SHARED_EFFECTIVE_EXACT_CASE_ENV`). The names are every alias of
``config_paths.Env`` and every ``BH_*`` name ``env_sha256`` digests: ``BH_HOME``, ``WS_HOME``,
``BH_CONFIG``, ``WS_CONFIG``, ``BH_HUB``, ``WS_HUB``, ``BH_HQ``, ``WS_HQ``, ``BH_CACHE``,
``WS_CACHE``, ``BH_WORKTREES``, ``WS_WORKTREES``, ``BH_DEBUG``, ``WS_DEBUG``,
``BH_BD_PASS_ENABLED``, ``WS_BD_PASS_ENABLED``, ``BH_GIT_PASS_ENABLED``,
``WS_GIT_PASS_ENABLED``, ``BH_SKIP_SETUP_CHECK``, ``WS_SKIP_SETUP_CHECK``,
``BH_IMAGE_MANIFEST``, ``BH_PLUGIN_DIR``, ``BH_OPENCODE_SKILLS_HOME``, ``BH_CLAUDE_HOME``,
``BH_CODEX_HOME``, ``BH_HARNESS``, ``BH_ROLE``, ``WS_ROLE``, ``BH_DEV``, ``WS_DEV``,
``BH_CREW``, ``WS_CREW``, ``BH_GENAI_MODEL``, ``WS_GENAI_MODEL``, ``BH_GENAI_SYSTEM``,
``WS_GENAI_SYSTEM``, ``BH_OBSERVALOOP_PROFILE``, ``WS_OBSERVALOOP_PROFILE``, ``BH_HQ_ROUTE``,
``BH_HQ_AUTHORITY_MODE``, ``BH_HQ_AUTHORITY_ENFORCE``, ``BH_HQ_OPERATOR_SETTINGS``,
``BH_HQ_CONFIG_CACHE``. Python honours ``bh_home``, ``Bh_Config`` or ``ws_config`` as the
home or the HOST file (and, with both ``BH_HOME`` and ``bh_home`` set, whichever the process
environment lists last), with no deprecation warning for a lower-case ``ws_*``, while
``env_sha256`` hashes the exact names only, so a reader under one would match an entry whose
files Python does not read. (Python reads the ``BH_HQ_*`` names exact-case, through
``os.environ``; a reader refuses under their other spellings anyway.) An entry written under
one is ``stale``.

It also refuses outright when ``BH_HQ_CONFIG_CACHE`` is off: its value, stripped and
lower-cased, is one of ``0``, ``off``, ``false``, ``no`` (unset or empty is on). Python then
reuses nothing and reads live. (No entry is written under one, and ``env_sha256`` carries the
variable, so such a reader never matches an entry anyway.)

And it refuses outright when any legacy ``WS_*`` alias of ``config_paths.Env``
(:data:`SHARED_EFFECTIVE_REFUSING_ENV`), compared case-insensitively (``str.lower``, as above),
is set to a non-empty value, whatever its ``BH_*`` name holds: ``WS_HOME``, ``WS_CONFIG``,
``WS_HUB``, ``WS_HQ``, ``WS_CACHE``, ``WS_WORKTREES``, ``WS_DEBUG``, ``WS_BD_PASS_ENABLED``,
``WS_GIT_PASS_ENABLED``, ``WS_SKIP_SETUP_CHECK``, ``WS_ROLE``, ``WS_DEV``, ``WS_CREW``,
``WS_GENAI_MODEL``, ``WS_GENAI_SYSTEM``, ``WS_OBSERVALOOP_PROFILE``. Python prints a deprecation
warning for each wherever its field is first read (the setup gate, telemetry start-up, the seat
identity, ...), and most of them are in no digest, so no entry can say whether a reader's run
would print one.

Finally it refuses outright when a per-worktree telemetry overlay, ``.bh/observability/otel.env``
or the legacy ``.bh/otel.env`` (``observaloop_env._ENV_REL``, ``_LEGACY_ENV_REL``), exists in
the working directory or any directory above it. Inside a managed worktree Python's startup
loads that file's ``KEY=VALUE`` lines into its own environment (a variable already set wins)
before the setup gate and every later read, so it can set any name these rules read, a legacy
alias or a ``BH_*`` setting, and its content is in no digest. (The ``bh bd`` port refuses on the
same files.)

``<name>`` is ``sha256(code + "|" + host)[:32]`` (hex): a native reader cannot compute it (it
digests the PARSED HOST mapping), so it scans the directory, which holds at most
:data:`SHARED_EFFECTIVE_MAX_ENTRIES` entries, skips every name that is not 32 hex digits plus
``.json`` (``host-*.json`` verdict files, ``.entry-*.tmp`` temporaries), and considers a file
only when it is an owner-only regular file (opened ``O_NOFOLLOW``, then ``fstat`` on the
descriptor: this uid, no group or world bits) that parses as a JSON object with ``schema == 2``.
Entries are ``0600``, written by temp file plus ``os.replace``, and only into a directory that is
this uid's with no group or world bits (``0700``): the writer creates it so and writes nothing
into one that is not. A native reader checks the directory the same way.

Python's fields (schema 1, unchanged; Python's reader checks every one of them):

* ``schema`` (int, ``2``).
* ``code`` (str): :func:`_code_identity`, the sha256 hex of ``"|".join(sorted(parts))`` (UTF-8),
  where ``parts`` is the resolved package directory, one ``"<path>:<st_size>:<st_mtime_ns>"``
  per ``*.py`` file below it (``os.scandir`` paths under that directory, ``lstat``; directories
  are not followed through symlinks and ``__pycache__`` is skipped), and
  ``"<realpath(purelib)>:<st_mtime_ns>"`` of the interpreter's ``purelib``. A native reader
  recomputes it from the payload the shim would exec, never from paths an entry names.
* ``route`` (str): the HQ route, ``"api"`` or ``"sql"``. A native reader holds it to the route
  the payload's ``hq`` section selects and, for ``"sql"``, also requires ``floor_path`` to be
  its ``hq.sql.floor_path`` and that floor's ``head`` to be ``revision``.
* ``host`` (str): sha256 hex of the validated HOST mapping as compact sorted-key JSON.
* ``authority_mode`` (str): always ``"trusted"`` (no entry is written or read under ``signed``).
* ``floor_path`` (str, absolute) and ``floor`` (str): the restore floor file and the sha256 hex
  of its bytes; the floor must be owner-only, like the entry.
* ``revision`` (str or null): the committed revision read.
* ``fetched_at``, ``valid_until`` (float, epoch seconds): served only while
  ``fetched_at <= now < valid_until`` and ``valid_until - fetched_at <= 300``.
* ``payload`` (str): the merged effective config, compact JSON; ``payload_sha256`` (str): the
  sha256 hex of its UTF-8 bytes.

Only a ``bh`` command still in its startup writes an entry (:func:`declare_startup_writer`).
Other processes keep theirs in ``service-<name>`` beside it, which is not an entry name.

The native fields (schema 2; in a ``stale`` entry a digest or path may be ``null`` and
``inputs`` empty):

* ``host_path`` (str, absolute): the HOST file the writer read, as Python's ``config_path()``
  resolved it: the first of ``BH_CONFIG``, ``WS_CONFIG`` set to a non-empty value (``~``
  expanded), else ``<home>/config.yaml``. A native reader digests THIS path; it never resolves
  the HOST file from the environment itself. The path is a function of the environment
  ``env_sha256`` covers, so a reader whose environment matched resolves the same file Python
  would. A relative path (a relative ``BH_CONFIG`` resolves against the working directory, which
  no digest carries) makes the entry ``stale``.
* ``host_sha256`` (str): sha256 hex of the bytes of the file at ``host_path`` (read through
  symlinks), stricter than ``host``: a comment edit is a native miss.
* ``env_sha256`` (str): sha256 hex of the selecting environment, one line per name of
  :data:`SHARED_EFFECTIVE_SELECTING_ENV` in that order: ``NAME=value\n`` when set (even to the
  empty string; the raw value bytes), ``NAME\n`` when unset. The names, in order: ``BH_HOME``,
  ``WS_HOME``, ``BH_CONFIG``, ``WS_CONFIG``, ``BH_HQ``, ``WS_HQ``, ``HOME``, ``BH_HQ_ROUTE``,
  ``BH_HQ_AUTHORITY_MODE``, ``BH_HQ_AUTHORITY_ENFORCE``, ``BH_HQ_OPERATOR_SETTINGS``,
  ``BH_HQ_CONFIG_CACHE``. They select the files read, resolve the route and the authority mode,
  or turn reuse off, so an entry written under, say, ``BH_HQ_AUTHORITY_MODE=trusted`` never
  matches a reader without it. The digest covers the operator settings file's PATH only, and
  that file's content (``hq.authority_mode``) sets the mode: an entry written while an operator
  settings file was in force (a non-empty ``BH_HQ_OPERATOR_SETTINGS``, or an operator verb's
  in-process ``--operator-settings``, which is not in the environment at all) is ``stale``.
  The digest reads each name in its exact upper-case spelling only; another spelling of a
  selecting name (``bh_config``) is the off-spelling refusal above, and an entry written under
  one is ``stale``.
* ``inputs`` (list): the other files the answer depends on, each
  ``{"name": str, "path": str, "sha256": str | null}`` (``null``: the file is absent). The
  names: ``fleet_authority_mode`` (``<hq_home>/state/hq-fleet-authority-mode.json``),
  ``fleet_trust_profile`` (``<home>/state/hq-fleet-trust-profile.json``) and
  ``fleet_admission_policy`` (``<home>/state/hq-fleet-admission-policy.json``). Each path is a
  function of the environment and the HOST bytes, so a reader may digest the named path only
  after ``env_sha256`` and ``host_sha256`` matched; it must digest every listed input and refuse
  an entry that lists an input it does not know.
* ``editable`` (bool): the payload package is not installed in ``purelib`` (an editable or dev
  checkout).
* ``stderr`` (list of str): the authority banner startup prints on stderr (the trusted banner,
  after the deprecation warning when ``BH_HQ_AUTHORITY_ENFORCE=false`` set the mode), each line
  without its newline, for every invocation that reaches the CLI root (``-V``/``--version``
  exits before it and prints none). Only that: the reader must still produce or refuse on its
  own the other startup output, which depends on more than this entry. Namely the
  unpublished-state line (``state_unpublished.banner``, printed unless ``--help``/``-h``/
  ``--dry-run``/``--json``/``-j``/``--quiet``/``-q`` is anywhere in argv, shell completion,
  ``doctor`` or a serving verb), and the pending ``~/.ws`` home migration (``BH_HOME`` and
  ``WS_HOME`` each unset OR EMPTY, as Python's ``config._env("home") is None``, while ``~/.ws``,
  with ``~`` expanded as above, is a directory): a native reader refuses there, since Python
  would move the home first. And the setup gate: for any verb other than ``setup``,
  ``config``, ``doctor``, ``harness`` and ``dep`` (``cli_root._SETUP_GATE_ALLOW``) a native
  reader refuses unless ``<home>/setup-state.json`` parses as a JSON object whose ``setup`` is
  ``true`` (Python would otherwise print the gate's refusal, or honour ``BH_SKIP_SETUP_CHECK``,
  which no digest carries). And telemetry: a native reader refuses unless the payload's
  ``otel.enabled`` is absent, ``false`` or ``null`` (Python would start OpenTelemetry, and warn
  on stderr when its SDK is not installed).
* ``nudges`` (int or null): the structured config diagnostics the writing process emitted
  (``config._warning``; they carry a timestamp, so no reader can reproduce them) through the end
  of its CLI root's startup. ``null`` until that writer's CLI root records the true count, ``0``
  included, as its LAST step (:func:`note_startup_nudges`), after the diagnostics, telemetry
  start-up and the setup gate, so every diagnostic startup emits is counted. The count depends
  on argv: an invocation with ``--help``, ``-h`` or ``--dry-run`` anywhere in argv, or shell
  completion, skips those diagnostics, so its CLI root records nothing and the entry stays
  ``null``. The writer stays the writer while it re-serves the exact bytes it wrote (its CLI
  root's own config reads do), so a full invocation records its count. A process the entry only
  served raises a recorded count to its own (a full invocation only) and never fills in a
  ``null``: its environment may differ from the writer's. ``null`` is a miss: a native reader
  answers only at ``0``.
* ``stale`` (bool): ``true`` when a native input moved between the digests taken BEFORE the live
  read and the ones taken after it, the HOST bytes no longer parse to the mapping the payload
  was derived from, the HOST path is relative, an operator settings file resolved the
  authority mode, or the writer's environment held another spelling of a
  :data:`SHARED_EFFECTIVE_EXACT_CASE_ENV` name. A native reader treats a stale entry as a
  miss; Python's reader ignores the native fields (its own key re-checks what it relies on). An
  input of Python's own key (the key fields or the floor) moving under the read writes no entry
  at all, as in schema 1.

Every entry is one file, so a prune (:func:`_prune_shared`) or a same-host drop
(:func:`_drop_shared_effective`) removes its native fields with it.
"""
#: Hard ceiling on one entry's reuse, whatever validity a snapshot names (``hq.sql.cache_ttl``'s
#: own maximum).
SHARED_EFFECTIVE_MAX_S = 300.0
#: Entries kept per host (one per code identity and HOST layer); the oldest are pruned.
SHARED_EFFECTIVE_MAX_ENTRIES = 16
#: HOST byte digests one code identity has validated (one verdict file per code identity).
SHARED_HOST_VERDICTS_MAX = 8
#: Injectable wall clock (snapshot validity is wall-clock); tests fake it, nothing sleeps.
_wall_clock: Callable[[], float] = time.time
_code_identity_memo: list[str] = []
#: Structured config diagnostics this process emitted (:func:`count_nudge`), and the entry this
#: process served or wrote: its path, exact bytes, and whether this process wrote it
#: (:func:`note_startup_nudges`).
_nudge_count = 0
_entry_in_use: tuple[Path, bytes, bool] | None = None
#: Whether this process is a ``bh`` command still in its startup: only then may it write the
#: entry (:func:`declare_startup_writer`, ended by :func:`note_startup_nudges`).
_startup_writer = False


def _shared_enabled() -> bool:
    value = os.environ.get(SHARED_EFFECTIVE_ENV, "").strip().lower()
    return value not in ("0", "off", "false", "no")


def _digest_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _code_identity() -> str:
    """The code an entry was derived with: every ``.py`` source file of this package (path,
    size, mtime) and the installed-distribution directory. A reinstall, an added or upgraded
    dependency and a checkout edit of a ``.py`` file all change it. Only ``.py`` files are
    hashed: a change confined to bundled data files (templates, JSON) does not change it.
    About 5 ms, once per process. ``""`` when it cannot be read: callers then reuse nothing."""
    if not _code_identity_memo:
        import sysconfig

        root = Path(__file__).resolve().parent
        parts, pending = [str(root)], [root]
        try:
            while pending:
                with os.scandir(pending.pop()) as entries:
                    for item in entries:
                        if item.is_dir(follow_symlinks=False):
                            if item.name != "__pycache__":
                                pending.append(Path(item.path))
                        elif item.name.endswith(".py"):
                            info = item.stat(follow_symlinks=False)
                            parts.append(f"{item.path}:{info.st_size}:{info.st_mtime_ns}")
            # Resolved: the same environment is named through symlinked paths too.
            purelib = os.path.realpath(sysconfig.get_paths()["purelib"])
            parts.append(f"{purelib}:{os.stat(purelib).st_mtime_ns}")
        except (OSError, KeyError):
            _code_identity_memo.append("")
        else:
            _code_identity_memo.append(_digest_text("|".join(sorted(parts))))
    return _code_identity_memo[0]


def _shared_dir() -> Path | None:
    try:
        # Resolved late, like the tenure cache: the facade imports this module.
        from importlib import import_module

        return import_module("beadhive.config").home() / "state" / SHARED_EFFECTIVE_DIR
    except Exception:  # noqa: BLE001 - no home: no cache
        return None


def _owner_only_bytes(path: Path) -> bytes | None:
    """`path`'s bytes iff it is a regular file of this uid with no group/world bits.

    Opened without following a final symlink (``O_NOFOLLOW``) and checked on the open
    descriptor (``fstat``), so the bytes returned are the bytes of the file that passed the
    check: a symlink or a swap between the check and the read is a miss, never a reuse."""
    import stat as _stat

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None  # missing, unreadable, or a symlink (ELOOP)
    try:
        info = os.fstat(fd)
        if (
            not _stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o077
            or (hasattr(os, "getuid") and info.st_uid != os.getuid())
        ):
            return None
        chunks = []
        while chunk := os.read(fd, 1 << 16):
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _shared_key(host) -> dict | None:
    """What an entry must match besides the floor and the clock, or ``None`` (no cache)."""
    from . import hq_authority_enforce
    from .hq_port import configured_route

    try:
        route = configured_route(host)
        hq = host.get("hq") or {}
        floor_path = (hq.get("api" if route == "api" else "sql") or {}).get("floor_path")
        if not isinstance(floor_path, str) or not Path(floor_path).is_absolute():
            return None  # no restore floor to key on: every read stays live
        mode = hq_authority_enforce.mode()
        if mode != "trusted":
            # Only where a cached verified snapshot may already stand in for a live read
            # (``load_snapshot_or_cached``, bh-kjxe9): a signed host keeps one live,
            # signature-verified read per command, exactly as before.
            return None
        code = _code_identity()
        if not code:
            return None
        key = {
            "code": code,
            "route": route,
            "host": _digest_text(json.dumps(host, sort_keys=True, separators=(",", ":"))),
            "authority_mode": mode,
            "floor_path": floor_path,
        }
    except Exception:  # noqa: BLE001 - any doubt is a miss, never a reuse
        return None
    return key


def _shared_path(key: Mapping) -> Path | None:
    directory = _shared_dir()
    if directory is None:
        return None
    return directory / f"{_digest_text(key['code'] + '|' + key['host'])[:32]}.json"


def _service_path(path: Path) -> Path:
    """Where a process that is not a command in startup keeps its read of the entry at `path`
    (bh-hoxky7.4). Not an entry name, so a native reader skips it; a same-host drop and the
    prune treat it like any other file here."""
    return path.with_name(f"service-{path.name}")


def _latest_entry(path: Path) -> tuple[Path, bytes | None]:
    """The entry this process reads, with its file. A command in startup reads only the entry
    at `path`: it may count it. Every other process also has :func:`_service_path` and takes
    whichever of the two was read from HQ last, as if both kinds still shared one file. A file
    read after now (the clock stepped back) cannot be served, so it never wins."""

    def fetched_at(raw: bytes) -> float:
        try:
            at = float(json.loads(raw)["fetched_at"])
        except (ValueError, KeyError, TypeError):
            return float("-inf")
        return at if at <= _wall_clock() else float("-inf")

    latest = path, _owner_only_bytes(path)
    if _startup_writer:
        return latest
    own = _service_path(path)
    raw = _owner_only_bytes(own)
    if raw is not None and (latest[1] is None or fetched_at(raw) > fetched_at(latest[1])):
        return own, raw
    return latest


# ---- the daemon's refresh ahead of expiry (bh-73lptm) ------------------------------------
#
# ``bh _config-refresh`` (:mod:`beadhive.config_refresh`) is a command startup that reads HQ live
# although an entry may still be young, so the next command finds one. It changes no reader rule.
# A publication on this host must not be undone by a refresh that read before it: the refresh
# notes :data:`REFRESH_EPOCH` before its read, :func:`_drop_shared_effective` renews it, and
# both hold its lock around what they do to the entries.

#: Not an entry name. It exists only on a host that ran a refresh.
REFRESH_EPOCH = "refresh-epoch"


@dataclass
class Refresh:
    """What one forced refresh of this process did."""

    #: A live, verified read reached the point of seeding the entry.
    read: bool = False
    #: The ``valid_until`` of the entry written, ``None`` while none was.
    valid_until: float | None = None
    #: :data:`REFRESH_EPOCH` as it was before the read.
    epoch: bytes | None = None
    #: The entry read and not yet written: :func:`note_startup_nudges` writes it, once.
    pending: tuple[Path, dict] | None = None


_refresh: Refresh | None = None

#: A shorter ``hq.sql.cache_ttl`` leaves no room to read again before the entry runs out.
MIN_REFRESHABLE_TTL_S = 15


def refreshing() -> bool:
    """Whether this process is the refresh child, not a command a user ran."""
    return _refresh is not None


def request_refresh() -> Refresh:
    """Make this process's next effective read live, and record what it did."""
    global _refresh
    _refresh = Refresh()
    return _refresh


def refresh_applicable(host) -> bool:
    """Whether this host has an entry to keep young: an SQL-route HQ in trusted mode, the
    cross-process cache on, a ``cache_ttl`` of :data:`MIN_REFRESHABLE_TTL_S` or more, and no
    elected-tenure cache (which serves reads without one)."""
    from . import hq_tenure_cache
    from .hq_port import configured_route

    hq = host.get("hq") or {}
    return bool(
        (hq.get("sql") or {}).get("enabled") is True
        and configured_route(host) == "sql"
        and _shared_enabled()
        and (hq.get("sql") or {}).get("cache_ttl", 30) >= MIN_REFRESHABLE_TTL_S
        and _shared_key(host) is not None
        and not hq_tenure_cache.enabled(host)
    )


@contextmanager
def _refresh_epoch(directory: Path, *, create: bool) -> Iterator[int | None]:
    """The locked descriptor of :data:`REFRESH_EPOCH`, ``None`` when it is absent and not to be
    created, or cannot be locked."""
    try:
        import fcntl

        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | (os.O_CREAT if create else 0)
        fd = os.open(directory / REFRESH_EPOCH, flags, 0o600)
    except (ImportError, OSError):
        yield None
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            linked = os.fstat(fd).st_nlink > 0  # a drop may delete it while this waits
        except OSError:
            yield None
        else:
            yield fd if linked else None
    finally:
        os.close(fd)


def _write_refreshed() -> None:
    """The refresh's one write, with startup's diagnostics already counted, and only while no
    publication on this host and no newer floor has passed its read. Both are checked under the
    marker's lock, which a drop takes too."""
    path, entry = _refresh.pending
    _refresh.pending = None
    with _refresh_epoch(path.parent, create=False) as fd:
        if fd is None or os.pread(fd, 64, 0) != _refresh.epoch:
            return
        floor = _owner_only_bytes(Path(entry["floor_path"]))
        if floor is None or hashlib.sha256(floor).hexdigest() != entry["floor"]:
            return
        if _write_shared(path, dict(entry, nudges=_nudge_count)) is not None:
            _refresh.valid_until = entry["valid_until"]


def _shared_effective(host) -> tuple[str | None, tuple | None]:
    """``(payload, before)``: the effective payload a recent verified read on this host left
    (``None``: miss), and what a seeding read must still find afterwards (``None``: nothing to
    key on, so no seeding)."""
    if not _shared_enabled():
        return None, None
    key = _shared_key(host)
    path = _shared_path(key) if key is not None else None
    if path is None:
        return None, None
    floor = _owner_only_bytes(Path(key["floor_path"]))
    if _refresh is None or _refresh.valid_until is not None:
        used, raw = _latest_entry(path)
    elif _refresh.pending is None:
        with _refresh_epoch(path.parent, create=True) as fd:
            _refresh.epoch = None if fd is None else os.pread(fd, 64, 0)
        return None, (key, floor, _native_inputs())
    else:  # the refresh's own later reads in its startup: what it just read
        used, raw = None, json.dumps(_refresh.pending[1]).encode("utf-8")
    if raw is None or floor is None:
        return None, (key, floor, _native_inputs())
    try:
        entry = json.loads(raw)
        payload = entry["payload"]
        fetched_at = float(entry["fetched_at"])
        valid_until = float(entry["valid_until"])
        matches = (
            entry["schema"] == SHARED_EFFECTIVE_SCHEMA
            and all(entry[name] == value for name, value in key.items())
            and entry["floor"] == hashlib.sha256(floor).hexdigest()
            and isinstance(payload, str)
            and entry["payload_sha256"] == _digest_text(payload)
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, (key, floor, _native_inputs())
    now = _wall_clock()
    if (
        not matches
        or valid_until - fetched_at > SHARED_EFFECTIVE_MAX_S
        or not fetched_at <= now < valid_until
    ):
        # Taken BEFORE the live read that follows, so the seeding read can tell whether a native
        # input moved under it (:func:`_remember_shared_effective`).
        return None, (key, floor, _native_inputs())
    if used == path:
        _use_entry(path, raw, wrote=False)
    return payload, (key, floor, None)


def _remember_shared_effective(
    host, snapshot, payload: str, *, read_started: float, before: tuple | None
) -> None:
    """Seed the entry from a snapshot this call read live and verified. Best effort.

    Only when nothing moved under the read: the same key (authority mode included) and the
    same restore-floor bytes before and after it. A read that moved the floor (a new revision,
    or a concurrent reader's) seeds nothing; the next read on the settled floor does.

    The entry is schema 2 (:data:`SHARED_EFFECTIVE_SCHEMA_DOC`): it also carries the native
    fields, taken before the read (`before`) and re-taken here. A native input that moved, or
    HOST bytes that no longer parse to `host`, still seeds the entry for Python (its key holds)
    but marks it ``stale``, which a native reader treats as a miss."""
    if before is None or not _shared_enabled():
        return
    fetched_at = getattr(snapshot, "fetched_at", None)
    valid_until = getattr(snapshot, "valid_until", None)
    revision = getattr(snapshot, "commit_revision", None)
    if not all(
        isinstance(value, int | float) and not isinstance(value, bool)
        for value in (fetched_at, valid_until)
    ):
        return
    if fetched_at < read_started:
        return  # served from a cache (tenure, degraded, in-process): not a fresh verification
    if _refresh is not None:
        _refresh.read = True
    valid_until = min(float(valid_until), float(fetched_at) + SHARED_EFFECTIVE_MAX_S)
    if not fetched_at <= _wall_clock() < valid_until:
        return
    # Re-resolve the authority mode from the files as they are now, not the per-process memo:
    # that memo is keyed on mtimes, so a learned-mode file swapped within the same mtime tick
    # would otherwise still read as the mode taken before the read.
    _forget_authority_memo()
    key = _shared_key(host)
    path = _shared_path(key) if key is not None else None
    if path is None:
        return
    floor = _owner_only_bytes(Path(key["floor_path"]))
    if floor is None or (key, floor) != tuple(before[:2]):
        return
    if key["route"] != "api":
        # The live read just advanced the floor to this revision; another head means a
        # concurrent newer read, and its own process seeds instead.
        try:
            if json.loads(floor).get("head") != revision:
                return
        except (ValueError, AttributeError):
            return
    entry = {
        **key,
        "schema": SHARED_EFFECTIVE_SCHEMA,
        "floor": hashlib.sha256(floor).hexdigest(),
        "revision": revision,
        "fetched_at": float(fetched_at),
        "valid_until": valid_until,
        "payload": payload,
        "payload_sha256": _digest_text(payload),
        **_native_fields(key, before[2] if len(before) > 2 else None),
    }
    if not _startup_writer:
        _write_shared(_service_path(path), entry)  # this process's own kind reads it back
        return
    if _refresh is not None and _refresh.valid_until is None:
        _refresh.pending = path, entry
        return
    written = _write_shared(path, entry)
    if written is not None:
        _use_entry(path, written, wrote=True)


def _forget_authority_memo() -> None:
    from . import hq_authority_enforce

    hq_authority_enforce.reset_cache()


def _file_digest(path: Path) -> str | None:
    """sha256 hex of `path`'s bytes (read through symlinks, as the payload reads them); ``None``
    when it is absent. Any other failure raises ``OSError``: doubt, never "absent"."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _selecting_env_digest() -> str:
    """``env_sha256`` of :data:`SHARED_EFFECTIVE_SCHEMA_DOC`: the raw bytes of each
    :data:`SHARED_EFFECTIVE_SELECTING_ENV` variable, in order."""
    environ = getattr(os, "environb", None)
    lines = []
    for name in SHARED_EFFECTIVE_SELECTING_ENV:
        if environ is not None:
            value = environ.get(name.encode())
        else:  # no byte environment (Windows): the text one
            text = os.environ.get(name)
            value = None if text is None else text.encode("utf-8", "surrogateescape")
        lines.append(name.encode() + (b"\n" if value is None else b"=" + value + b"\n"))
    return hashlib.sha256(b"".join(lines)).hexdigest()


def _native_input_paths() -> list[tuple[str, str]]:
    """``(name, path)`` of each native input file, in :data:`SHARED_EFFECTIVE_SCHEMA_DOC` order.
    Raises when a path cannot be resolved (the entry is then stale)."""
    from . import hq_authority_enforce, hq_trust_profile

    paths = [
        ("fleet_authority_mode", hq_authority_enforce._fleet_state_path()),
        ("fleet_trust_profile", hq_trust_profile._state_path()),
        ("fleet_admission_policy", hq_trust_profile._admission_path()),
    ]
    if not all(isinstance(path, str) and Path(path).is_absolute() for _, path in paths):
        raise ValueError("a native input path cannot be resolved")
    return paths


def _native_inputs() -> dict | None:
    """The digests a native reader re-checks, taken now; ``None`` when any cannot be taken, when
    an operator settings file (``--operator-settings`` or a non-empty
    ``$BH_HQ_OPERATOR_SETTINGS``) resolves the mode (its content sets the mode, and no digest a
    reader re-checks carries it), or when a selecting name is set under another spelling
    (:func:`off_spelling_env`: ``config_paths.Env`` honours ``bh_config``, ``env_sha256`` hashes
    only ``BH_CONFIG``)."""
    from importlib import import_module

    from . import hq_authority_enforce

    if hq_authority_enforce.settings_file() or off_spelling_env():
        return None
    try:
        host_path = Path(import_module("beadhive.config").config_path())
        if not host_path.is_absolute():
            # A relative ``$BH_CONFIG`` resolves against the working directory, which no
            # digest a reader re-checks carries.
            raise ValueError("the HOST file path is relative")
        inputs = [
            {"name": name, "path": path, "sha256": _file_digest(Path(path))}
            for name, path in _native_input_paths()
        ]
        return {
            "host_sha256": _file_digest(host_path),
            "host_path": str(host_path),
            "env_sha256": _selecting_env_digest(),
            "inputs": inputs,
        }
    except Exception:  # noqa: BLE001 - any doubt marks the entry stale, never answerable
        return None


def _host_bytes_parse_to(path: str, host_digest: str) -> bool:
    """Whether the HOST file's bytes now parse to the mapping whose digest is `host_digest`
    (``host`` of the key): the payload was derived from that mapping, so its byte digest may
    stand for it."""
    try:
        text = Path(path).read_bytes().decode("utf-8")
        document = round_trip_yaml().load(text) or CommentedMap()
        return _digest_text(json.dumps(document, sort_keys=True, separators=(",", ":"))) == (
            host_digest
        )
    except Exception:  # noqa: BLE001 - unparsable or unreadable: not the same mapping
        return False


def _editable_payload() -> bool:
    """Whether this package runs from outside the interpreter's ``purelib`` (an editable or dev
    checkout) rather than from an installed distribution."""
    import sysconfig

    try:
        root = Path(__file__).resolve().parent
        purelib = Path(os.path.realpath(sysconfig.get_paths()["purelib"]))
        return not root.is_relative_to(purelib)
    except (OSError, KeyError, ValueError):
        return True


def _startup_lines() -> list[str]:
    from . import hq_authority_enforce

    return hq_authority_enforce.banner_lines()


def _native_fields(key: Mapping, before: dict | None) -> dict:
    """The schema 2 native fields of an entry keyed on `key`: re-taken now, compared with the
    ones taken `before` the live read (``stale`` on any difference or doubt)."""
    after = _native_inputs()
    stale = before is None or after is None or after != before
    if not stale:
        stale = after["host_sha256"] is None or not _host_bytes_parse_to(
            after["host_path"], key["host"]
        )
    fields = after or {"host_sha256": None, "host_path": None, "env_sha256": None, "inputs": []}
    try:
        stderr = _startup_lines()
    except Exception:  # noqa: BLE001 - unknown startup output: not answerable natively
        stderr, stale = [], True
    return {
        **fields,
        "editable": _editable_payload(),
        "stderr": stderr,
        # Unknown until startup's diagnostics have run: a miss until the CLI root records it.
        "nudges": None,
        "stale": stale,
    }


def _use_entry(path: Path, raw: bytes, *, wrote: bool) -> None:
    """Remember the entry this process now uses. Serving the exact bytes this process wrote
    keeps it the writer (the CLI root's own config reads re-serve the entry the import-time
    read wrote), so the count :func:`note_startup_nudges` records is still its true one."""
    global _entry_in_use
    if not wrote and _entry_in_use == (path, raw, True):
        return
    _entry_in_use = (path, raw, wrote)


def count_nudge() -> None:
    """Count one structured config diagnostic (``config._warning``) this process emitted."""
    global _nudge_count
    _nudge_count += 1


def declare_startup_writer() -> None:
    """This process is a ``bh`` command starting up, whose CLI root will count its startup
    diagnostics: it may write the shared entry until :func:`note_startup_nudges`."""
    global _startup_writer
    _startup_writer = True


def note_startup_nudges() -> None:
    """Startup's config diagnostics have run (the CLI root, for a full invocation only: never
    ``--help``/``-h``/``--dry-run``/completion, which skip them): record ``nudges`` on the entry
    this process wrote or served, so a native reader never answers without lines Python printed.

    The process that wrote the entry records its true count, ``0`` included (until then the
    entry says ``null``, a native miss). A process the entry only served raises a recorded
    count to its own and never fills in a ``null``: its environment may differ from the
    writer's. Only while the entry still holds the exact bytes this process saw: a rewritten
    entry belongs to its own writer, and a dropped one is gone. Startup is over: this process
    writes no further entry (nothing could count it). Never raises.

    The refresh child writes its entry here instead, once, count included."""
    global _startup_writer
    _startup_writer = False
    if _refresh is not None:
        if _refresh.pending is not None:
            _write_refreshed()
        return
    used = _entry_in_use
    if used is None or not _shared_enabled():
        return
    path, raw, wrote = used
    try:
        entry = json.loads(raw)
        if entry.get("schema") != SHARED_EFFECTIVE_SCHEMA:
            return
        recorded = entry.get("nudges")
        if recorded is None:
            if not wrote:
                return
        elif not isinstance(recorded, int) or recorded >= _nudge_count:
            return
    except (ValueError, AttributeError):
        return
    if _owner_only_bytes(path) != raw:
        return
    written = _write_shared(path, dict(entry, nudges=_nudge_count))
    if written is not None:
        _use_entry(path, written, wrote=wrote)


def _write_shared(path: Path, entry: dict) -> bytes | None:
    """Write `entry` owner-only and atomically; the bytes written, or ``None``. Never raises."""
    import stat as _stat

    directory = path.parent
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.lstat(directory)
        if (
            not _stat.S_ISDIR(info.st_mode)
            or info.st_mode & 0o077
            or (hasattr(os, "getuid") and info.st_uid != os.getuid())
        ):
            # Owner-only (0700) and this uid's, or no entry: a directory others can enter is
            # no place to keep a verified read.
            return None
        fd, temporary = tempfile.mkstemp(dir=directory, prefix=".entry-", suffix=".tmp")
    except OSError:
        return None
    data = json.dumps(entry, separators=(",", ":")).encode("utf-8")
    try:
        with os.fdopen(fd, "wb") as handle:  # mkstemp: 0600, this uid
            handle.write(data)
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        return None
    _prune_shared(directory)
    return data


def _prune_shared(directory: Path) -> None:
    try:
        entries = sorted(
            (item.stat().st_mtime_ns, item.name, item)
            for item in directory.glob("*.json")
            if item.is_file()
        )
        for _, _, item in entries[:-SHARED_EFFECTIVE_MAX_ENTRIES]:
            item.unlink(missing_ok=True)
    except OSError:
        pass


def _stable_host_digest(api, signature: tuple | None) -> str | None:
    """The digest of the HOST bytes just parsed, iff the file's signature (taken before the
    parse) still holds after reading them: the digest then names exactly what was parsed."""
    if not _shared_enabled() or signature is None or signature[1:] == (None,):
        return None
    path = Path(signature[0])
    try:
        raw = path.read_bytes()
        if _file_signature(path) != signature:
            return None
    except OSError:
        return None
    return hashlib.sha256(raw).hexdigest()


def _host_verdict_path() -> Path | None:
    code = _code_identity()
    directory = _shared_dir() if code else None
    return None if directory is None else directory / f"host-{code[:32]}.json"


def _host_verdicts(path: Path) -> list[str]:
    raw = _owner_only_bytes(path)
    if raw is None:
        return []
    try:
        entry = json.loads(raw)
        if entry["schema"] != SHARED_HOST_VERDICT_SCHEMA or entry["code"] != _code_identity():
            return []
        return [str(item) for item in entry["validated"]][-SHARED_HOST_VERDICTS_MAX:]
    except (ValueError, KeyError, TypeError):
        return []


def _host_validated(digest: str) -> bool:
    """Whether this code already validated these exact HOST bytes on this host."""
    path = _host_verdict_path()
    return path is not None and digest in _host_verdicts(path)


def _remember_host_validated(digest: str) -> None:
    path = _host_verdict_path()
    if path is None:
        return
    validated = [item for item in _host_verdicts(path) if item != digest] + [digest]
    entry = {
        "schema": SHARED_HOST_VERDICT_SCHEMA,
        "code": _code_identity(),
        "validated": validated[-SHARED_HOST_VERDICTS_MAX:],
    }
    _write_shared(path, entry)


def _drop_shared_effective() -> None:
    """Forget every entry on this host (a same-host publish or config write). Never raises."""
    directory = _shared_dir()
    if directory is None:
        return
    with _refresh_epoch(directory, create=False) as fd:
        try:  # a refresh that read before this must not write after it
            marked = fd is not None and os.pwrite(fd, os.urandom(16), 0) == 16
        except OSError:
            marked = False
        if not marked:  # a refresh without a marker writes nothing
            with contextlib.suppress(OSError):
                (directory / REFRESH_EPOCH).unlink(missing_ok=True)
        try:
            for item in directory.glob("*.json"):
                item.unlink(missing_ok=True)
        except OSError:
            pass


def _layer_key(api) -> tuple | None:
    """The file signatures of the fleet and HOST layers (the filesystem memo's key)."""
    if not (hasattr(api, "fleet_path") and hasattr(api, "config_path")):
        return None
    try:
        return (_file_signature(api.fleet_path()), _file_signature(api.config_path()))
    except OSError:
        # An unreadable optional local fleet path cannot prevent the HOST
        # selector from choosing the authenticated SQL service.
        return None


def remembered_effective(api) -> dict | None:
    """The effective config this invocation already loaded (:func:`process_load_memo`), while it
    is still the one :func:`load` would reuse; ``None`` outside the scope or with nothing fresh.
    For diagnostics that would otherwise re-read a layer the load just qualified (bh-25fvb)."""
    if _fleet_transaction.get() is not None:
        return None
    key = _layer_key(api)
    remembered = _memoized((key, _hive_local_reads.get()) if key is not None else None)
    return json.loads(remembered) if remembered is not None else None


def load(api):
    """Load an isolated effective config; memoize unchanged filesystem layers only.

    The memo stores JSON rather than the mutable ``CommentedMap`` returned by ruamel.  Each
    caller gets a fresh plain mapping, so one request/thread cannot corrupt another caller's
    view. Path and stat metadata make Git filesystem edits self-invalidating; SQL reads
    always qualify a current committed snapshot. Comment-preserving mutations still use
    ``load_host`` / ``load_fleet`` directly.
    """
    if _fleet_transaction.get() is not None:
        prepared, selected = _load_uncached(api)
        return json.loads(_load_sql(api, prepared) if selected else json.dumps(prepared))
    # Filesystem memoization applies only to Git. An authenticated SQL read
    # must requalify its finite validity and committed revision on every call.
    key = _layer_key(api)
    # The invocation memo is keyed like the filesystem memo plus the hive-local read mode (a
    # hive-local read may be served a degraded snapshot no other read may reuse).
    invocation_key = (key, _hive_local_reads.get()) if key is not None else None
    loaded_at = _clock()
    remembered = _memoized(invocation_key)
    if remembered is not None:
        return json.loads(remembered)
    with _load_cache_lock:
        payload = _load_cache.get(key) if key is not None else None
        if payload is None:
            prepared, sql_enabled = _load_uncached(api)
            if not sql_enabled:
                payload = json.dumps(prepared, separators=(",", ":"))
            if payload is not None and key is not None:
                _load_cache.clear()  # only the current filesystem revision is useful
                _load_cache[key] = payload
    if payload is None:
        # No global effective-cache mutex is held during broker/SQL I/O.
        payload = _load_sql(api, prepared)
    _memoize(invocation_key, loaded_at, payload)
    return json.loads(payload)


def key_provenance(api) -> dict[str, str]:
    fleet_keys = set(api._leaf_paths(api.load_fleet()))
    try:
        host = api.load_host()
    except FileNotFoundError:
        host = CommentedMap()
    host_keys = set(api._leaf_paths(host))
    return {
        key: (
            api.PROVENANCE_OVERRIDE
            if key in fleet_keys and key in host_keys
            else api.PROVENANCE_HOST
            if key in host_keys
            else api.PROVENANCE_FLEET
        )
        for key in fleet_keys | host_keys
    }


def atomic_dump(api, data, path: Path) -> None:
    _store(api).save_path(data, path)


def save_host(api, data) -> None:
    api._guard_hq_registry_controller()
    _validate_settings(api, data, scope="host")
    if _fleet_transaction.get() is not None:
        sql_selected(api)  # reject a changed on-disk selector before HOST cleanup
    current_selected = sql_selected(api)
    proposed_selected = sql_selected(api, data)
    if current_selected and not proposed_selected:
        # Disabling the SQL selector is a config-authority transition, not an
        # ordinary HOST edit.  It needs the dedicated verified latest-export
        # procedure; otherwise any `bh config set hq.sql.enabled false` would
        # silently revive an older Git config head.
        raise api.ConfigError("SQL HQ rollback requires a verified latest-export transition")
    if proposed_selected:
        # A host switch is only persisted after a committed qualified readback.
        _fleet_document(api, _sql_attachment(api, data)[1])
    _store(api).save_document(ConfigScope.HOST, data)
    clear_load_cache()


def save_host_legacy_migration(api, data, *, original_bytes: bytes) -> None:
    """Repair only the explicit legacy key migration without a usable invalid read.

    The migration's raw input can contain removed core keys. Its result must be
    valid, and neither the selected backend nor its HOST binding may change.
    """
    api._guard_hq_registry_controller()
    _validate_settings(api, data, scope="host")
    path = api.config_path()
    with mutation(path):
        if path.read_bytes() != original_bytes:
            raise api.ConfigError("HOST changed during legacy key migration")
        current = api.load_host_raw_for_repair()
        selected, binding = _validated_selection(api, current)
        proposed_selected, proposed_binding = _validated_selection(api, data)
        if (selected, binding) != (proposed_selected, proposed_binding):
            raise api.ConfigError("HOST binding changed during legacy key migration")
        if selected:
            _fleet_document(api, _sql_attachment(api, data)[1])
        _store(api).save_document(ConfigScope.HOST, data)
    clear_load_cache()


def _restore_host_bytes(api, original: bytes, *, written: bytes) -> None:
    """Restore the exact prior HOST carrier only if our own write still owns it."""
    path = api.config_path()
    if path.read_bytes() != written:
        raise api.ConfigError("HOST changed during selector readback; manual recovery required")
    userfile.write_bytes(path, original, replaces=True)
    clear_load_cache()


def save_host_after_verified_seed(api, data, *, revision: str, beadyard_id: str) -> None:
    """Switch Git→SQL with exact committed readback or restore original HOST bytes."""
    from .beadyard_identity import identity_in_documents

    api._guard_hq_registry_controller()
    _validate_settings(api, data, scope="host")
    if _fleet_transaction.get() is not None:
        raise api.ConfigError("HQ seed switch cannot run inside a fleet transaction")
    with _store(api).transaction(ConfigScope.HOST):
        current = api.load_host()
        if sql_selected(api, current) or not sql_selected(api, data):
            raise api.ConfigError("HQ seed switch requires Git source and proposed SQL")
        original = api.config_path().read_bytes()
        before, proposed = deepcopy(dict(current)), deepcopy(dict(data))
        before_hq, proposed_hq = before.get("hq"), proposed.get("hq")
        if not isinstance(before_hq, dict) or not isinstance(proposed_hq, dict):
            raise api.ConfigError("HQ seed HOST selector invalid")
        before_hq.setdefault("sql", {})["enabled"] = True
        if before != proposed:
            raise api.ConfigError("HQ seed HOST edit contains unrelated changes")
        preflight = _sql_attachment(api, data)[1]
        if (
            preflight.commit_revision != revision
            or identity_in_documents(preflight.documents, required=True) != beadyard_id
        ):
            raise api.ConfigError("HQ seed committed revision or identity changed")
        _store(api).save_document(ConfigScope.HOST, data)
        written = api.config_path().read_bytes()
        clear_load_cache()
        try:
            readback = api.fleet_snapshot()
            if (
                api.load_host() != data
                or readback.commit_revision != revision
                or identity_in_documents(readback.documents, required=True) != beadyard_id
            ):
                raise api.ConfigError("HQ seed selector readback differs")
        except Exception:
            _restore_host_bytes(api, original, written=written)
            raise api.ConfigError(
                "HQ seed selector readback failed; original HOST restored"
            ) from None


def save_host_after_verified_export(api, data, receipt, mirror_plan) -> None:
    """Commit an explicit latest-authority rollback after live dual-backend proof.

    The Git adapter verifies its signed head and witness. The SQL adapter verifies
    its current protected head and local anti-rollback floor. A local HOST lock
    serializes this machine's writers; the operator must separately suspend all
    central SQL publishers before export and keep them suspended through switch.
    """
    from .hq_control_plane import attach_fleet_config
    from .hq_transition import (
        GitMirrorPlan,
        RollbackReceipt,
        TransitionError,
        receipt_for_export,
        verify_git_export_lineage,
        verify_git_mirror,
        verify_writer_suspension,
    )

    api._guard_hq_registry_controller()
    _validate_settings(api, data, scope="host")
    if _fleet_transaction.get() is not None:
        raise api.ConfigError("HQ rollback cannot run inside a fleet transaction")
    if not isinstance(receipt, RollbackReceipt):
        raise api.ConfigError("HQ rollback requires a typed latest-export receipt")
    if not isinstance(mirror_plan, GitMirrorPlan) or (
        mirror_plan.source_revision,
        mirror_plan.export_revision,
    ) != (receipt.source_revision, receipt.export_revision):
        raise api.ConfigError("HQ rollback requires a verified latest Git mirror plan")
    with _store(api).transaction(ConfigScope.HOST):
        current = api.load_host()
        if not sql_selected(api, current) or sql_selected(api, data):
            raise api.ConfigError("HQ rollback requires selected SQL and proposed Git")
        before, proposed = deepcopy(dict(current)), deepcopy(dict(data))
        before_hq, proposed_hq = before.get("hq"), proposed.get("hq")
        if not isinstance(before_hq, dict) or not isinstance(proposed_hq, dict):
            raise api.ConfigError("HQ rollback HOST selector invalid")
        if "mode" in before_hq:
            before_hq["mode"] = "git"
        before_hq.setdefault("sql", {})["enabled"] = False
        if before != proposed:
            raise api.ConfigError("HQ rollback HOST edit contains unrelated changes")
        original_bytes = api.config_path().read_bytes()

        def live_receipt():
            sql_snapshot = _sql_attachment(api, current)[1]
            git_bootstrap = {
                "mode": "git",
                "authority_anchor": current["hq"].get("authority_anchor"),
            }
            git_store, git_snapshot = attach_fleet_config(api.hq_dir(), bootstrap=git_bootstrap)
            verify_git_export_lineage(git_store, receipt)
            policy = git_store.plane._policy()
            verify_writer_suspension(
                receipt.suspension,
                operator_signers=policy["operator_signers"],
                ssh_keygen=policy["executables"]["ssh_keygen"]["path"],
            )
            verify_git_mirror(mirror_plan, git_snapshot.documents)
            return receipt_for_export(
                sql_snapshot,
                git_snapshot,
                original_host_bytes=original_bytes,
                proposed_host=data,
                suspension=receipt.suspension,
                export_expected_parent=receipt.export_expected_parent,
                export_publication_id=receipt.export_publication_id,
            )

        try:
            if live_receipt() != receipt:
                raise TransitionError("current SQL or signed Git export changed")
            _store(api).save_document(ConfigScope.HOST, data)
            clear_load_cache()
            if api.load_host() != data or live_receipt() != receipt:
                raise TransitionError("HQ rollback readback or authority changed")
            # The ordinary facade must see the signed Git export after selection.
            if api.load_fleet() != _fleet_document_git(api, receipt, current):
                raise TransitionError("HQ rollback public Git readback differs")
            from .modules.config.adapters.workspace_selection import selected_git_sources

            selected_paths = selected_git_sources(
                api.load(), root=api._workspace_root_for_transition(), hq_dir=api.hq_dir()
            )
            selected = tuple((path.name, path.read_text()) for path in selected_paths)
            expected_workspace = tuple(
                (item.path, item.content)
                for item in attach_fleet_config(
                    api.hq_dir(),
                    bootstrap={
                        "mode": "git",
                        "authority_anchor": current["hq"].get("authority_anchor"),
                    },
                )[1].documents
                if item.path == "workspace.toml"
                or (item.path.startswith("workspace-") and item.path.endswith(".toml"))
            )
            if selected != expected_workspace:
                raise TransitionError("HQ rollback public workspace resolver differs")
        except Exception as exc:
            # A post-save failure restores the original selected SQL bootstrap.
            # The external writer freeze is still required across this boundary.
            if api.config_path().read_bytes() != original_bytes:
                path = api.config_path()
                userfile.write_bytes(path, original_bytes, replaces=True)
                clear_load_cache()
            if isinstance(exc, TransitionError):
                raise api.ConfigError(str(exc)) from None
            raise api.ConfigError("HQ rollback verification unavailable") from None


def _fleet_document_git(api, receipt, previous_host):
    from .hq_control_plane import attach_fleet_config

    bootstrap = {"mode": "git", "authority_anchor": previous_host["hq"].get("authority_anchor")}
    snapshot = attach_fleet_config(api.hq_dir(), bootstrap=bootstrap)[1]
    if snapshot.commit_revision != receipt.export_revision:
        raise api.ConfigError("signed Git export head changed")
    document = next((item for item in snapshot.documents if item.path == "fleet.yaml"), None)
    if document is None:
        raise api.ConfigError("signed Git fleet document missing")
    with api._yaml_lock:
        return api._yaml.load(StringIO(document.content))


def save_fleet(api, data) -> None:
    _validate_settings(api, data, scope="fleet")
    if not sql_selected(api):
        _store(api).save_document(ConfigScope.FLEET, data)
        clear_load_cache()
        return
    active = _fleet_transaction.get()
    if active is None:
        raise api.ConfigError("SQL fleet publication requires an original-revision transaction")
    store, snapshot = active.store, active.snapshot
    stream = StringIO()
    with api._yaml_lock:
        api._yaml.dump(data, stream)
    documents = tuple(
        FleetConfigDocument(
            item.path, stream.getvalue() if item.path == "fleet.yaml" else item.content
        )
        for item in snapshot.documents
    )
    _fleet_document(api, replace(snapshot, documents=documents))
    published = store.publish_snapshot(documents, expected_revision=snapshot.commit_revision)
    _fleet_document(api, published)
    _published_new_revision()


def guard_hq_registry_controller(api) -> None:
    actor = api._env("dev") or api._env("crew") or ""
    api._guard_module().guard_controller_readonly(actor)


def reject_fleet_overrides(api, host) -> None:
    violations = api.fleet_override_violations(host)
    if not violations:
        return
    keys = "\n".join(f"  - {key}" for key in violations)
    fixes = "\n".join(f"    {api.BINARY_ALIAS} config unset {key}" for key in violations)
    raise api.ConfigError(
        f"host config {api.config_path()} overrides fleet-only key(s):\n{keys}\n"
        f"  these are fleet-wide truth and belong in {api.fleet_path()} — remove them from "
        f"the host config:\n{fixes}\n"
        "  (re-running `config set hq.route api` also strips them), or add the key to "
        "config_partition.FLEET_HOST_OVERRIDE_ALLOWLIST if a per-host override is genuinely "
        "intended."
    )


def reject_fleet_override_for_key(api, parts: list[str], value) -> None:
    if not api.load_fleet():
        return
    nested: dict = {}
    node = nested
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    api._reject_fleet_overrides(nested)


def reconcile_host_after_fleet(api) -> list[str]:
    try:
        api.load()
    except FileNotFoundError:
        return []
    except api.ConfigError:
        pass
    else:
        return []
    host = api.load_host()
    violations = api.fleet_override_violations(host)
    if not violations:
        return []
    for path in violations:
        api._delete_leaf_pruning_empty(host, path)
    api.save(host)
    return violations


def load_reconciling(api) -> dict:
    try:
        return api.load()
    except api.ConfigError:
        api.reconcile_host_after_fleet()
        return api.load()


__all__ = (
    "atomic_dump",
    "clear_load_cache",
    "deep_merge",
    "fleet_override_violations",
    "guard_hq_registry_controller",
    "key_provenance",
    "leaf_paths",
    "load",
    "load_path",
    "load_reconciling",
    "mutation",
    "reconcile_host_after_fleet",
    "reject_fleet_override_for_key",
    "reject_fleet_overrides",
    "save_fleet",
    "save_host",
    "yaml",
    "yaml_lock",
)
