"""Read the separately protected, signed and committed SQL runtime authority.

This module owns no config publisher or frame signer.  It never provisions DDL or
uses a sender-owned inbox as an authority source.  Eligibility must additionally
join config and accepted observer evidence at its own qualified read boundary.

The one exception is ``hq.sql.liveness: signed``: the frame's own inbox then
supplies liveness *evidence* (never authority).  Each row is a heartbeat envelope
the frame signed with its granted key; only rows that verify against the committed
grant and bind to its exact incarnation are considered, and the newest signed
``renewTime`` wins.  See :func:`newest_signed_heartbeat`.

Storage (bh-xnn5p): every statement is the HQ storage port's Dolt adapter's
(:class:`beadhive_hq_storage_dolt.HqRuntimeStatements`, composed by
:func:`beadhive.hq_storage_composition.runtime_statements`). The ``AS OF`` history, ancestry
and schema-diff reads that verify the signed authority are Dolt-only (hq-storage-port-adr
section 4), so this module keeps its own connection, transaction and deadline and holds no SQL;
every method that takes a ``cursor`` also takes that statement surface.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import hq_authority_enforce
from . import hq_authority_guard as guard
from .dolt_server_version import refuse_unsupported_dolt_version
from .hq_hive_policy import project_hive_policies, validate_sql_hive_policies
from .hq_sql_deadline import flock_until
from .hq_sql_runtime_schema import inbox_table, routed_table_valid, routed_to_inbox
from .hq_sql_signatures import (
    SqlSignatureError,
    authority_signature_report,
    canonical,
    verify_authority,
    verify_heartbeat,
)
from .hq_sql_transport import FnoxBroker, SqlTransportError, connect
from .hq_storage_composition import runtime_statements

#: A signed ``renewTime`` up to this far ahead of the reader's clock still counts (its age
#: clamps to zero); anything further ahead is skipped. Same window the receiver applies.
SIGNED_LIVENESS_SKEW_SECONDS = 30
#: Inbox payload ceiling, matching the receiver's heartbeat size bound.
_MAX_HEARTBEAT_BYTES = 65536


class SqlRuntimeError(ValueError):
    """The protected runtime binding is absent, stale, inconsistent or inaccessible."""


class SqlRuntimeDeadline(SqlRuntimeError):
    """The operation budget ran out (before or during a read/open) — not evidence of an outage."""


class SqlRuntimeUnavailable(SqlRuntimeError):
    """A connection/credential/transport failure with budget still remaining."""


class SqlRuntimeCapabilityMissing(SqlRuntimeError):
    """This account lacks a read privilege the restore-floor verification needs (bh-aprgo).

    Fail-closed like every floor refusal; the message names the grant, never the account."""


class SqlRuntimeFloorRefusal(SqlRuntimeError):
    """A restore floor refused the head: rollback, fork or amended authority (bh-a0wem).

    The message names heads, sequences, the reason and changed tables, never row contents or
    credentials, and points at :data:`FLOOR_RECOVERY_DOC`, so callers may show it verbatim."""


class SqlRuntimeVersionMismatch(SqlRuntimeError):
    """The authority state was written by a newer ``bh`` than the one reading it (bh-jc6zo).

    Raised when the stored schema, carrier domain or envelope fields are newer than this
    release understands. The text names this ``bh`` and what the state carries, never row
    contents, and tells the operator to upgrade the binding; callers may show it verbatim."""


def _running_version() -> str:
    try:
        return importlib.metadata.version("beadhive")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def version_mismatch(detail: str) -> SqlRuntimeVersionMismatch:
    return SqlRuntimeVersionMismatch(
        f"HQ authority version mismatch: the authority state was written by a newer bh than "
        f"this binding's bh {_running_version()} ({detail}); upgrade the server-local operator "
        f"binding to at least the fleet release floor and retry; see {FLOOR_RECOVERY_DOC}"
    )


def check_state_compatible(state) -> None:
    """Refuse state this ``bh`` predates with a version-mismatch reason, before validation
    would reject it with the generic "invalid authority envelope"."""
    if not isinstance(state, dict):
        return
    domain = state.get("domain")
    if isinstance(domain, str) and domain not in (guard.DOMAIN, guard.DOMAIN_V2):
        prefix, _, number = domain.rpartition("/v")
        if prefix == guard.DOMAIN.rpartition("/v")[0] and number.isdigit():
            raise version_mismatch(
                f"it carries authority carrier {domain}; this bh understands "
                f"{guard.DOMAIN} and {guard.DOMAIN_V2}"
            )
    known = {"domain", "generation", "revision", "issued_at", "expires_at", "frames"}
    if (extra := set(state) - known) and known <= set(state):
        raise version_mismatch(
            f"it carries authority fields this bh does not know: {sorted(extra)}"
        )


class _ProvisioningRefusal(SqlRuntimeError):
    """One same-sequence transition is not reviewed provisioning; ``str`` is the reason."""


#: The message every same-sequence refusal starts with (tests and operators match on it).
AMENDED_REFUSAL = "HQ runtime rollback or amended authority detected"
#: Where an operator finds the recovery procedure for a refused restore floor (bh-lso8w).
FLOOR_RECOVERY_DOC = "docs/HQ.md#restore-floor-recovery"
#: ``DOLT_DIFF_SUMMARY`` rows a same-sequence transition may show. Stamp triggers live in
#: ``dolt_schemas``; the one-time liveness schema adds the ``frame_*`` ignore rule and creates
#: ``hq_liveness_policy`` (bh-lso8w). Anything else, including a later policy edit, refuses.
_SCHEMA_CHANGES = frozenset(
    {
        ("dolt_schemas", "dolt_schemas", "modified", 1, 0),
        ("", "dolt_schemas", "added", 1, 1),
    }
)
_IGNORE_CHANGES = frozenset(
    {
        ("dolt_ignore", "dolt_ignore", "modified", 1, 0),
        ("", "dolt_ignore", "added", 1, 1),
    }
)
_POLICY_ADDED = ("", "hq_liveness_policy", "added", 1, 1)
#: The release catalog (bh-vfrem.4). A same-sequence commit whose ONLY diff is one of these is
#: reviewed: rows appended to the existing table (``DOLT_DIFF_SUMMARY`` cannot tell an append
#: from an edit or a delete, so the row-level diff must be all ``added``), or the one-time
#: creation of the empty table with exactly the reviewed columns (``data_change`` is 0 for an
#: empty table; a pre-filled one shows 1 and refuses). Mixed with any other change, or with an
#: edited or deleted row, it refuses like any other unreviewed change.
_CATALOG_ROWS = ("hq_release_catalog", "hq_release_catalog", "modified", 1, 0)
_CATALOG_CREATED = ("", "hq_release_catalog", "added", 0, 1)
_POLICY_COLUMNS = ["singleton_id", "session_ttl_s", "evidence_ttl_s"]


class SessionOnlyIncarnation(SqlRuntimeError):
    """The incarnation is routed to its session table and has no signed inbox (bh-owqdg)."""


class InboxUnknown(SqlRuntimeError):
    """A frame evidence COMMIT may have succeeded; inspect its immutable request ID."""

    def __init__(self, request_id: str, payload_sha256: str):
        self.request_id = request_id
        self.payload_sha256 = payload_sha256
        super().__init__(f"HQ frame evidence acknowledgment unknown for request {request_id}")


@dataclass(frozen=True)
class PrincipalBinding:
    principal: str
    frame_id: str
    holder_identity: str
    instance_ref: str
    epoch: int
    inbox_table: str
    signer_fingerprint: str


#: Process-level override for ``hq.sql.liveness``. It lets a newer bh run in signed mode
#: beside an older install sharing the same HOST file (whose strict schema would reject the
#: new key). Set, it wins over the config key; an unknown value is an error, never a fallback.
LIVENESS_ENV = "BH_HQ_SQL_LIVENESS"
LIVENESS_MODES = ("receiver", "signed")


def liveness_mode(settings) -> str:
    """Resolve the frame liveness mode: ``$BH_HQ_SQL_LIVENESS`` > ``hq.sql.liveness``."""
    raw = os.environ.get(LIVENESS_ENV)
    if raw is not None:
        if raw not in LIVENESS_MODES:
            raise SqlRuntimeError(
                f"{LIVENESS_ENV} must be 'receiver' or 'signed' (got {raw[:32]!r}); "
                "unset it to use hq.sql.liveness"
            )
        return raw
    value = (settings or {}).get("liveness", "receiver")
    if value not in LIVENESS_MODES:
        raise SqlRuntimeError("hq.sql.liveness must be 'receiver' or 'signed'")
    return value


def signed_liveness(settings) -> bool:
    """Whether this HOST selected signed liveness (env override first, then config)."""
    return liveness_mode(settings) == "signed"


#: How a hive lease is accepted under signed liveness (bh-qv8ig, the 0.22.x bridge until the
#: receiver leaves this path in 0.23). ``proposal`` (the default once liveness is ``signed``):
#: readers resolve the holder from the frame's own signed hive-lease proposals bound to the
#: hive's current ``refs/bh/epoch`` fence — no receiver acknowledgment is awaited. ``receiver``
#: restores the 0.22.7 behavior (only the receiver's protected lease row counts). Ignored, but
#: still validated, in ``receiver`` liveness mode, which is always receiver-accepted.
HIVE_LEASE_ENV = "BH_HQ_SQL_HIVE_LEASE"
HIVE_LEASE_MODES = ("proposal", "receiver")

#: Upper bound on distinct authority revisions examined for one prefix at one fence epoch.
#: Each costs two reads; more than this at a single epoch is not a real adopt history.
MAX_PROPOSAL_REVISIONS = 32


def hive_lease_mode(settings) -> str:
    """Resolve hive-lease acceptance: ``$BH_HQ_SQL_HIVE_LEASE`` within signed liveness."""
    raw = os.environ.get(HIVE_LEASE_ENV)
    if raw is not None and raw not in HIVE_LEASE_MODES:
        raise SqlRuntimeError(
            f"{HIVE_LEASE_ENV} must be 'proposal' or 'receiver' (got {raw[:32]!r}); "
            "unset it for the default"
        )
    if not signed_liveness(settings):
        return "receiver"
    return raw or "proposal"


def signed_hive_lease(settings) -> bool:
    """Whether hive leases are accepted from signed proposals (no receiver acknowledgment)."""
    return hive_lease_mode(settings) == "proposal"


@dataclass(frozen=True)
class HiveLeaseEvidence:
    """Raw, unverified inputs for :func:`beadhive.hq_signed_hive_lease.resolve`.

    ``rows`` are this frame's own ``kind='hive_lease'`` inbox rows that *claim* the requested
    prefix and fence epoch; ``policies_at`` maps each claimed authority revision to the
    operator-signed hive policies in force there (``None`` when not verifiable or not in the
    current history); ``registration_signer`` is the signer of a receiver-accepted
    registration result for this exact incarnation, if any.
    """

    rows: tuple
    policies_at: dict
    registration_signer: str | None


def _payload_bytes(value):
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, str):
        value = value.encode()
    return value if isinstance(value, bytes) else None


def newest_signed_heartbeat(rows, route: PrincipalBinding, record: dict, *, now: float):
    """Pick the newest authentic heartbeat in the frame's own inbox.

    ``rows`` are ``(payload,)`` tuples of ``kind='heartbeat'`` inbox rows. A row counts only
    when its canonical envelope verifies against the grant's public key AND its lease binds to
    the exact committed incarnation (frame, holder, instance, epoch, key, audience, config
    revision, beadyard). Malformed, foreign-key, wrong-epoch or wrong-frame rows are skipped,
    never raised: the inbox is sender-written, so one bad row must not mask a good one.

    Candidates are ordered by their *claimed* ``(renewTime, seq)`` and verified newest-first,
    so the first one that verifies is the greatest signed ``renewTime`` — an older valid
    envelope can never outrank a newer one, and a forged "newer" row just costs one failed
    verification. A ``renewTime`` more than :data:`SIGNED_LIVENESS_SKEW_SECONDS` ahead of the
    reader's clock is skipped. The client-supplied ``created_at`` column is never consulted.

    Returns the same 6-tuple shape as an ``hq_live_public_observations`` row —
    ``(sequence, digest, accepted_until, lease_json, envelope_json, signer)`` with
    ``accepted_until = renewTime + leaseDurationSeconds`` — or ``None`` when nothing verifies.
    """
    from .hq_framelease_contracts import HeartbeatLease

    authority = record["authority"]
    expected = (
        route.frame_id,
        route.holder_identity,
        route.instance_ref,
        route.epoch,
        route.signer_fingerprint,
        authority["audience"],
        authority["config_revision"],
        authority.get("beadyard_id"),
    )
    candidates = []
    for row in rows:
        body = _payload_bytes(row[0] if isinstance(row, (tuple, list)) else row)
        if body is None or len(body) > _MAX_HEARTBEAT_BYTES:
            continue
        try:
            envelope = json.loads(body)
            if body != canonical(envelope):
                continue
            spec = envelope["spec"]
            claimed = HeartbeatLease.model_validate(
                {key: value for key, value in spec.items() if key != "signature"}
            )
            observed = claimed.observed_at
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        if observed - now > SIGNED_LIVENESS_SKEW_SECONDS:
            continue
        candidates.append((observed, claimed.seq, body, envelope))
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _observed, _seq, body, envelope in candidates:
        try:
            lease, digest = verify_heartbeat(envelope, granted_public_key=record["public_key"])
        except (ValueError, TypeError, KeyError):
            continue
        if (
            lease.frame_id,
            lease.holderIdentity,
            lease.instance_ref,
            lease.epoch,
            lease.key_id,
            lease.audience,
            lease.config_revision,
            lease.beadyard_id,
        ) != expected:
            continue
        return (
            lease.seq,
            digest,
            lease.observed_at + lease.leaseDurationSeconds,
            canonical(lease.model_dump(mode="json", exclude_none=True)),
            body,
            route.signer_fingerprint,
        )
    return None


def _ascii(value):
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytes):
        return value.decode("ascii")
    if isinstance(value, str):
        return value
    raise SqlRuntimeError("runtime authority encoding invalid")


class _DeadlineCursor:
    """A cursor whose every statement is refused before and after it once ``deadline`` (a
    ``time.monotonic()`` instant) has passed."""

    def __init__(self, cursor, deadline):
        self._cursor, self._deadline = cursor, deadline

    def _check(self):
        if time.monotonic() >= self._deadline:
            raise SqlRuntimeError("HQ runtime operation deadline exceeded")

    def execute(self, sql, params=None):
        self._check()
        result = self._cursor.execute(sql, params)
        self._check()
        return result

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class SqlRuntimeAuthority:
    """One authenticated committed authority read with a durable HOST restore floor."""

    def __init__(self, settings, *, broker=None, clock=time.time):
        self.settings = settings
        self.broker = broker or FnoxBroker()
        self.clock = clock

    def _open(self, *, deadline=None):
        binding = self.settings.get("runtime")
        if not binding:
            raise SqlRuntimeError("AUTHORITY_NOT_READY: runtime binding unavailable")
        own_deadline = time.monotonic() + binding["operation_timeout"]
        deadline = min(deadline, own_deadline) if deadline is not None else own_deadline
        if time.monotonic() >= deadline:
            raise SqlRuntimeDeadline("HQ runtime operation deadline exceeded")
        try:
            return connect(binding, self.broker, deadline=deadline), deadline
        except SqlTransportError as exc:
            # A connect that ran out of the operation budget is deadline exhaustion, never a
            # claim that HQ is unreachable (bh-ktw0o). The transport message is a fixed,
            # secret-free string; only its deadline classification is consulted here.
            if time.monotonic() >= deadline or "deadline" in str(exc):
                raise SqlRuntimeDeadline("HQ runtime operation deadline exceeded") from None
            raise SqlRuntimeUnavailable("verified HQ runtime connection unavailable") from None

    def read_release_catalog_row(self, head: str, catalog: str, measured: dict, *, deadline=None):
        """The catalog row :func:`beadhive.release_policy.admits` judges for a signed beat's
        measured release (bh-vfrem.6), read ``AS OF head``: the runtime head the composite
        already verified, so a dirty working set is never visible. The same pinned-identity
        check as the composite guards the connection. ``None`` when the digest is unknown."""
        from .release_policy import catalog_row_for

        def read(sql):
            rows = sql.release_catalog_rows(head, catalog, measured.get("digest", ""))
            return catalog_row_for(rows, catalog, measured)

        return self._catalog_read(read, deadline=deadline)

    def read_release_catalog_listing(self, head: str, catalog: str, *, deadline=None) -> list[dict]:
        """Every row of ``catalog`` ``AS OF head`` as column mappings. ``bh host
        release-check`` uses it only to find which release a bare version or digest names; the
        verdict is still judged on :meth:`read_release_catalog_row`."""

        def read(sql):
            rows, columns = sql.catalog_at(head)
            listed = [dict(zip(columns, row, strict=True)) for row in rows]
            return [row for row in listed if row["catalog"] == catalog]

        return self._catalog_read(read, deadline=deadline)

    def _catalog_read(self, read, *, deadline=None):
        binding = self.settings["runtime"]
        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                user, database, branch, version = sql.identity()
                if (
                    not user.startswith(binding["user"] + "@")
                    or database != binding["database"]
                    or branch != "main"
                ):
                    raise SqlRuntimeError("release catalog endpoint identity mismatch")
                refuse_unsupported_dolt_version(
                    version, SqlRuntimeError, "release catalog endpoint identity mismatch"
                )
                return read(sql)
        except SqlRuntimeError:
            raise
        except Exception:
            raise SqlRuntimeError("release catalog unavailable") from None
        finally:
            connection.close()

    def _check_floor(self, cursor, backend, generation, sequence, head, *, deadline=None):
        settings = self.settings
        if (
            backend != settings["runtime_backend_identity"]
            or generation != settings["runtime_generation"]
            or sequence < 1
        ):
            raise SqlRuntimeError("HQ runtime trust pin or authority generation changed")
        path = Path(settings["runtime_floor_path"])
        if not path.is_absolute() or path.is_symlink():
            raise SqlRuntimeError("HQ runtime floor custody invalid")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with lock_path.open("a+b") as lock:
            try:
                flock_until(lock, deadline or time.monotonic() + 15)
            except TimeoutError:
                raise SqlRuntimeError("HQ runtime floor custody wait exceeded deadline") from None
            if path.exists():
                if path.stat().st_mode & 0o077:
                    raise SqlRuntimeError("HQ runtime floor custody changed")
                try:
                    prior = json.loads(path.read_text())
                    if prior["backend"] != backend or prior["generation"] != generation:
                        raise SqlRuntimeError("HQ runtime floor binding changed")
                    previous_sequence, previous_head = prior["sequence"], prior["head"]
                except (OSError, ValueError, TypeError, KeyError):
                    raise SqlRuntimeError("HQ runtime floor unavailable") from None
            else:
                previous_sequence, previous_head = 1, settings["runtime_initial_revision"]
            if sequence < previous_sequence:
                raise SqlRuntimeFloorRefusal(
                    f"{AMENDED_REFUSAL}: authority sequence {sequence} at head {head[:12]} is "
                    f"below restore floor sequence {previous_sequence} at {previous_head[:12]}; "
                    f"see {FLOOR_RECOVERY_DOC}"
                )
            if head != previous_head:
                if runtime_statements(cursor).has_ancestor(head, previous_head) != 1:
                    raise SqlRuntimeFloorRefusal(
                        f"HQ runtime history fork detected: head {head[:12]} does not descend "
                        f"from restore floor {previous_head[:12]}; see {FLOOR_RECOVERY_DOC}"
                    )
                if sequence == previous_sequence:
                    self._verify_provisioning_descendant(cursor, previous_head, head)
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

    def _verify_provisioning_descendant(self, cursor, previous_head, head):
        """:meth:`_check_provisioning_descendant`, naming a missing read privilege (bh-aprgo).

        A denied read still refuses the floor; it only stops masquerading as an outage."""
        from .hq_sql_capabilities import denied

        try:
            self._check_provisioning_descendant(cursor, previous_head, head)
        except SqlRuntimeError:
            raise
        except Exception as error:
            if not denied(error):
                raise
            try:
                database = runtime_statements(cursor).session_identity()[1]
            except Exception:  # noqa: BLE001 - only the message's database name is lost
                database = None
            database = database or "<runtime database>"
            raise SqlRuntimeCapabilityMissing(
                "HQ runtime restore-floor verification denied: verifying a provisioning commit "
                f"needs SELECT ON `{database}`.* (two-argument DOLT_DIFF_SUMMARY checks every "
                "table, including incarnation tables provisioned later; dolt_ignore and "
                "hq_liveness_policy history are read too). This is a privilege gap, not "
                "evidence of rollback; see docs/HQ.md#runtime-sql-privileges"
            ) from None

    def _check_provisioning_descendant(self, cursor, previous_head, head):
        """Accept only reviewed session provisioning at an unchanged authority sequence.

        Two kinds of first-parent transition qualify. The one-time liveness schema
        (:func:`beadhive.hq_sql_session_provision.provision_liveness_schema`) adds exactly the
        ``frame_*`` ignore rule and creates ``hq_liveness_policy`` with one valid row, so a
        floor taken before an HQ was first provisioned for session rows stays connected
        (bh-lso8w). After it, a transition may only add immutable session/evidence
        timestamp-trigger pairs. Incarnation rows are ignored by Dolt; their triggers are
        committed separately before the reviewed authority cutover. A pair's epoch is either
        an existing frame's next epoch (``epoch_floor + 1``) or, for a new frame's first
        incarnation, epoch 0 (bh-a0wem). Neither the authority, registry, an existing policy
        or ignore rule, nor existing schema may change at the same authority sequence.
        Additions cannot target an existing registered or authorized incarnation; canonical
        unused pairs are inert structure, not an authorization proof. Commit messages and
        working-table contents supply no part of this proof.

        A refusal names the offending commit, the reason and the tables changed since the
        floor, never row contents, so an operator can recover natively
        (:data:`FLOOR_RECOVERY_DOC`).
        """
        from .hq_framelease_contracts import ObservationAuthority
        from .hq_sql_signatures import sql_principal

        sql = runtime_statements(cursor)
        _backend, _generation, _sequence, _crossref, state, _policies = self._signed_authority_at(
            sql, previous_head
        )
        epochs = {entry["epoch_floor"] + 1 for entry in state["frames"].values()}
        reserved = set()
        for _identity, record in guard.records(state):
            for existing in (
                record,
                *(item["record"] for item in record.get("release_upgrade_history", [])),
            ):
                authority = ObservationAuthority(**existing["authority"])
                reserved.add((sql_principal(authority), authority.epoch))
        # ``reserved`` holds the names the grants DERIVE now. After a frame rebind on the
        # direct-SQL route (``BH_HQ_REBIND_SQL_ONLY_FLEET``, bh-hdx4c7) a frame's provisioned
        # principal differs from its derived one and so is not in it; it stays protected
        # because it is registered, and :meth:`_check_provisioning_commit` refuses any registered
        # incarnation (``registered_at``) whatever the grant derives.
        # A new frame has no entry until its first admission, which treats the missing floor
        # as -1 and grants epoch 0, while its triggers are committed before that cutover
        # (bh-a0wem). A principal hashes one incarnation's authority, so it cannot be tied to
        # a frame before the record exists: epoch 0 is allowed only for a principal that no
        # current or archived record names. The registry check below still refuses a
        # registered one.
        known = frozenset(principal for principal, _epoch in reserved)
        # Check every first-parent transition, so an unsafe edit followed by its
        # reversal cannot hide behind a safe endpoint diff. Merges and an excessive
        # unobserved provisioning history refuse rather than widen the exception.
        tip = head
        for _ in range(64):
            parents = sql.first_parents(head)
            if len(parents) != 1 or parents[0][1] != 0 or not parents[0][0]:
                raise self._amended(
                    sql, previous_head, tip, f"commit {head[:12]} is a merge or has no parent"
                )
            parent = parents[0][0]
            try:
                SqlRuntimeAuthority._check_provisioning_commit(
                    sql, parent, head, epochs=epochs, reserved=reserved, known=known
                )
            except _ProvisioningRefusal as refusal:
                raise self._amended(
                    sql, previous_head, tip, f"commit {head[:12]} {refusal}"
                ) from None
            if parent == previous_head:
                return
            head = parent
        raise self._amended(
            sql, previous_head, tip, "more than 64 same-sequence commits follow the floor"
        )

    @staticmethod
    def _amended(sql, floor, head, reason) -> SqlRuntimeFloorRefusal:
        """The refusal for a same-sequence descendant, with native recovery diagnostics."""
        try:
            changed = sorted({row[1] or row[0] for row in sql.diff_summary(floor, head)})
            since = ", ".join(changed) or "nothing"
        except Exception:  # noqa: BLE001 - the diagnostic is optional, the refusal is not
            since = "unavailable"
        return SqlRuntimeFloorRefusal(
            f"{AMENDED_REFUSAL}: head {head[:12]} keeps the authority sequence of restore floor "
            f"{floor[:12]} and descends from it, but {reason}; tables changed since the floor: "
            f"{since}. Only reviewed session provisioning may share an authority sequence; "
            f"see {FLOOR_RECOVERY_DOC}"
        )

    @staticmethod
    def _check_liveness_schema(sql, previous_head, head):
        """The one-time liveness schema: exactly the ``frame_*`` rule and one policy row."""
        before = sorted(tuple(row) for row in sql.ignore_all_at(previous_head))
        after = sorted(tuple(row) for row in sql.ignore_all_at(head))
        if any(row[0] == "frame_*" for row in before):
            raise _ProvisioningRefusal("re-adds the frame_* ignore rule or liveness policy")
        if after != sorted([*before, ("frame_*", 1)]):
            raise _ProvisioningRefusal("changes dolt_ignore beyond adding the frame_* rule")
        rows, columns = sql.policy_table_at(head)
        if columns != _POLICY_COLUMNS or len(rows) != 1 or rows[0][0] != 1:
            raise _ProvisioningRefusal("creates a liveness policy that is not one singleton row")
        from .hq_sql_session import SessionError, _policy

        try:
            _policy([tuple(rows[0][1:])])
        except SessionError:
            raise _ProvisioningRefusal("creates a liveness policy outside its TTL bounds") from None

    @staticmethod
    def _check_catalog_append(sql, previous_head, head):
        """Only appended rows: any edited or deleted catalog row refuses (bh-vfrem.4)."""
        kinds = {row[0] for row in sql.catalog_diff_types(previous_head, head)}
        if kinds != {"added"}:
            raise _ProvisioningRefusal(
                "edits or deletes hq_release_catalog rows (the catalog is append-only)"
            )

    @staticmethod
    def _check_catalog_created(sql, head):
        """The one-time creation: an empty table with exactly the reviewed columns."""
        from beadhive_hq_storage_dolt import CATALOG_COLUMNS

        rows, columns = sql.catalog_at(head)
        if rows or columns != list(CATALOG_COLUMNS):
            raise _ProvisioningRefusal(
                "creates hq_release_catalog with rows or with columns other than the reviewed ones"
            )

    @staticmethod
    def _liveness_committed(sql, revision) -> bool:
        """Whether `revision` already has the ``frame_*`` rule and a valid liveness policy."""
        from .hq_sql_session import SessionError, _policy

        if [tuple(row) for row in sql.ignore_rows_at(revision)] != [("frame_*", 1)]:
            return False
        try:
            _policy(sql.liveness_policy(at=revision))
        except SessionError:
            return False
        return True

    @staticmethod
    def _check_provisioning_commit(cursor, previous_head, head, *, epochs, reserved, known):
        from .hq_sql_session import evidence_ddl, session_ddl

        sql = runtime_statements(cursor)
        changes = {tuple(row) for row in sql.diff_summary(previous_head, head)}
        if changes == {_CATALOG_ROWS}:
            SqlRuntimeAuthority._check_catalog_append(sql, previous_head, head)
            return
        if changes == {_CATALOG_CREATED}:
            SqlRuntimeAuthority._check_catalog_created(sql, head)
            return
        schema = changes & _SCHEMA_CHANGES
        ignore = changes & _IGNORE_CHANGES
        policy = changes & {_POLICY_ADDED}
        unexpected = changes - schema - ignore - policy
        if unexpected or not changes or len(schema) > 1 or len(ignore) > 1:
            names = sorted({row[1] or row[0] for row in unexpected or changes})
            raise _ProvisioningRefusal(
                "changes tables outside reviewed session provisioning ("
                + (", ".join(names) or "no tables")
                + ")"
            )
        if ignore or policy:
            if not (ignore and policy):
                raise _ProvisioningRefusal(
                    "edits the frame_* ignore rule or liveness policy outside the one-time "
                    "liveness schema provisioning"
                )
            SqlRuntimeAuthority._check_liveness_schema(sql, previous_head, head)
        elif not SqlRuntimeAuthority._liveness_committed(sql, previous_head):
            raise _ProvisioningRefusal(
                "adds stamp triggers before the frame_* ignore rule and liveness policy are "
                "committed"
            )
        if not schema:
            return
        refusal = "adds schema that is not a canonical session/evidence stamp-trigger pair"
        snapshots = []
        for revision in (previous_head, head):
            rows, columns = sql.schemas_at(revision)
            if len(rows) > 4096 or columns != [
                "type",
                "name",
                "fragment",
                "extra",
                "sql_mode",
            ]:
                raise _ProvisioningRefusal(refusal)
            snapshots.append({(row[0], row[1]): tuple(row[2:]) for row in rows})
        before, after = snapshots
        if any(after.get(key) != fragment for key, fragment in before.items()):
            raise _ProvisioningRefusal("rewrites or removes an existing schema fragment")
        added = {key: fragment for key, fragment in after.items() if key not in before}
        if not added or len(added) > 128:
            raise _ProvisioningRefusal(refusal)
        incarnations = set()
        for (kind, name), (fragment, extra, sql_mode) in added.items():
            try:
                metadata = json.loads(extra)
            except (ValueError, TypeError):
                raise _ProvisioningRefusal(refusal) from None
            if (
                not isinstance(metadata, dict)
                or set(metadata) != {"CreatedAt"}
                or type(metadata["CreatedAt"]) is not int
                or metadata["CreatedAt"] < 0
                or not isinstance(sql_mode, str)
                or len(sql_mode) > 256
                or not re.fullmatch(r"[A-Z_,]*", sql_mode)
            ):
                raise _ProvisioningRefusal(refusal)
            match = re.fullmatch(
                r"frame_([a-z][a-z0-9_]{0,30})_([0-9]{1,10})_(session|evidence)_stamp", name
            )
            if kind != "trigger" or match is None:
                raise _ProvisioningRefusal(refusal)
            principal, epoch_text, route = match.groups()
            epoch = int(epoch_text)
            if (
                (epoch not in epochs and (epoch != 0 or principal in known))
                or not re.fullmatch(r"frame_[0-9a-f]{20}", principal)
                or (principal, epoch) in reserved
            ):
                raise _ProvisioningRefusal(
                    "adds stamp triggers for an incarnation that is not an unauthorized next or "
                    "first (epoch 0) epoch"
                )
            expected = (session_ddl if route == "session" else evidence_ddl)(principal, epoch)[1]
            if fragment != expected:
                raise _ProvisioningRefusal(refusal)
            incarnations.add((principal, epoch))
        for principal, epoch in incarnations:
            if not all(
                ("trigger", f"frame_{principal}_{epoch}_{route}_stamp") in added
                for route in ("session", "evidence")
            ):
                raise _ProvisioningRefusal("adds an incomplete session/evidence trigger pair")
        # At most 128 added rows form at most 64 complete pairs. Read only these
        # targets from the protected parent registry, whose contents cannot change
        # in a verified transition. Historical registry size is not a trust limit.
        if sql.registered_at(previous_head, sorted(incarnations)):
            raise _ProvisioningRefusal("adds stamp triggers for an already registered incarnation")

    #: How far back fleet-default discovery walks for the newest operator-signed authority.
    DISCOVERY_DEPTH = 64

    def _discover_fleet_default(self, cursor, head) -> None:
        """Learn the fleet default from the newest OPERATOR-SIGNED authority behind `head`.

        Runs when a signed/inherit process meets an unsigned record (bh-taa04.3): a frame that
        joined after the fleet went trusted never saw the signed rebind that raised the
        default. Walks first-parent history (bounded by :attr:`DISCOVERY_DEPTH`) to the newest
        row that verifies under the pinned operator key, reads the config head it is bound to,
        and learns that head's ``hq.default_authority_mode`` as operator-authorised. Any doubt
        learns nothing (the caller then refuses as before).
        """
        try:
            sql = runtime_statements(cursor)
            for depth in range(1, self.DISCOVERY_DEPTH + 1):
                revision = f"{head}~{depth}"
                row = sql.authority_signature_at(revision)
                if row is None:
                    return
                if hq_authority_enforce.unsigned_signature(row[0]):
                    continue
                backend, generation, _sequence, crossref, _state, _policies = (
                    self._signed_authority_at(sql, revision, verify=True)
                )
                if (
                    backend != self.settings["runtime_backend_identity"]
                    or generation != self.settings["runtime_generation"]
                ):
                    return
                snapshot = self._committed_config_at(sql, crossref)
                hq_authority_enforce.observe_fleet_default(
                    snapshot, authorised=True, via="sql-discovery"
                )
                return
        except Exception:  # noqa: BLE001 - discovery only ever adds an authorised fact
            return

    def _committed_config_at(self, cursor, crossref):
        """The verified committed config snapshot an authority row is bound to."""
        from .hq_sql_config import SqlFleetConfigRevisionStore

        config_database = self.settings["reader"]["database"]
        runtime_database = (
            self.settings.get("observer")
            or self.settings.get("runtime")
            or self.settings.get("authority_writer")
        )["database"]
        store = SqlFleetConfigRevisionStore(self.settings, broker=self.broker, clock=self.clock)
        sql = runtime_statements(cursor)
        sql.use(config_database)
        try:
            snapshot = store.committed_snapshot_at(sql, crossref[2])
        finally:
            sql.use(runtime_database)
        if (snapshot.backend_identity, snapshot.generation) != tuple(crossref[:2]):
            raise SqlRuntimeError("HQ config and authority publications are not bound")
        return snapshot

    def _signed_authority_at(self, cursor, head, *, verify=None):
        """Read one ``hq_authority`` row AS OF `head` and verify its bytes and operator signature.

        Returns ``(backend, generation, sequence, crossref, state, policies)``. No expiry,
        replay-floor or policy-freshness judgement is made here; callers add those.

        Trusted mode (bh-mk97e) checks the digests and canonical bytes but not the operator
        signature, and accepts the unsigned marker
        (:data:`beadhive.hq_authority_enforce.UNSIGNED_SIGNATURE`); signed mode rejects that
        marker fail-closed with an actionable message.
        """
        sql = runtime_statements(cursor)
        rows = sql.authority_at(head)
        if len(rows) != 1:
            raise SqlRuntimeError("protected HQ runtime authority missing or duplicated")
        (
            singleton,
            schema,
            backend,
            generation,
            sequence,
            config_backend,
            config_generation,
            config_head,
            encoded,
            digest,
            policy_encoded,
            policy_digest,
            signature,
        ) = rows[0]
        if singleton == 1 and type(schema) is int and schema > 1:
            raise version_mismatch(f"it carries runtime schema {schema}; this bh understands 1")
        if singleton != 1 or schema != 1 or not config_head:
            raise SqlRuntimeError("protected HQ runtime metadata invalid")
        if isinstance(encoded, memoryview):
            encoded = encoded.tobytes()
        if isinstance(encoded, str):
            encoded = encoded.encode()
        if not isinstance(encoded, bytes) or len(encoded) > 4 * 1024 * 1024:
            raise SqlRuntimeError("protected HQ runtime state size invalid")
        if hashlib.sha256(encoded).hexdigest() != digest:
            raise SqlRuntimeError("protected HQ runtime state digest mismatch")
        if isinstance(policy_encoded, memoryview):
            policy_encoded = policy_encoded.tobytes()
        if isinstance(policy_encoded, str):
            policy_encoded = policy_encoded.encode()
        if (
            not isinstance(policy_encoded, bytes)
            or len(policy_encoded) > 4 * 1024 * 1024
            or hashlib.sha256(policy_encoded).hexdigest() != policy_digest
        ):
            raise SqlRuntimeError("protected HQ hive policy digest or size invalid")
        state = json.loads(encoded)
        policies = json.loads(policy_encoded)
        if encoded != canonical(state, limit=4 * 1024 * 1024):
            raise SqlRuntimeError("protected HQ runtime state is not canonical")
        if policy_encoded != canonical(policies, limit=4 * 1024 * 1024):
            raise SqlRuntimeError("protected HQ hive policy is not canonical")
        signed = {
            "backend_identity": backend,
            "generation": generation,
            "revision": sequence,
            "config_backend": config_backend,
            "config_generation": config_generation,
            "config_head": config_head,
            "state": state,
            "hive_policies": policies,
        }
        if verify is None and hq_authority_enforce.enforced():
            if hq_authority_enforce.unsigned_signature(signature) and (
                hq_authority_enforce.discoverable()
            ):
                self._discover_fleet_default(sql, head)
            verify = hq_authority_enforce.enforced()
        if verify:
            if hq_authority_enforce.unsigned_signature(signature):
                raise SqlRuntimeError(
                    hq_authority_enforce.unsigned_refusal("protected HQ runtime authority")
                )
            verify_authority(
                signed,
                _ascii(signature),
                granted_public_key=self.settings["runtime_operator_public_key"],
            )
        return (
            backend,
            generation,
            sequence,
            (config_backend, config_generation, config_head),
            state,
            policies,
        )

    def signed_policies_at(self, cursor, head, revision):
        """The operator-signed hive policies in force at an earlier authority `revision`.

        ``None`` unless `revision` is a well-formed commit in `head`'s history whose
        authority row verifies under the pinned operator key, backend and generation. Used
        by signed hive-lease acceptance (:mod:`beadhive.hq_signed_hive_lease`) to require
        that a proposal's prefix was authorized *when the frame signed it*, so a proposal
        that the receiver would have rejected can never be replayed into a lease later.
        """
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-v]{32}", revision):
            return None
        try:
            sql = runtime_statements(cursor)
            if revision != head and sql.has_ancestor(head, revision) != 1:
                return None
            backend, generation, _sequence, _crossref, _state, policies = self._signed_authority_at(
                sql, revision
            )
        except (SqlSignatureError, SqlRuntimeError, ValueError, TypeError, KeyError):
            return None
        if (
            backend != self.settings["runtime_backend_identity"]
            or generation != self.settings["runtime_generation"]
            or not isinstance(policies, dict)
        ):
            return None
        return policies

    def verified_state_at(self, cursor, head, *, deadline=None, allow_expired=False):
        """Verify exact authority bytes on an already-owned SQL transaction.

        Trusted mode (bh-mk97e) skips the signature (see :meth:`_signed_authority_at`) and
        every expiry judgement; the replay floor and the generation/revision consistency hold.
        """
        try:
            hq_authority_enforce.require_fleet_compatible()
        except hq_authority_enforce.AuthorityModeConflict as exc:
            raise SqlRuntimeError(str(exc)) from None
        sql = runtime_statements(cursor)
        backend, generation, sequence, crossref, state, policies = self._signed_authority_at(
            sql, head
        )
        # Resolved after the read: discovery may just have learned a trusted fleet default.
        trusted = hq_authority_enforce.trusted()
        allow_expired = allow_expired or trusted
        config_head = crossref[2]
        check_state_compatible(state)
        guard.validate_state(state)
        validate_sql_hive_policies(
            policies, config_head=config_head, now=self.clock(), require_fresh=False
        )
        if not trusted and any(
            policy["valid_until"] > state["expires_at"] for policy in policies.values()
        ):
            raise SqlRuntimeError("protected hive policy exceeds signed authority expiry")
        now = self.clock()
        if (
            state["generation"] != generation
            or state["revision"] != sequence
            or now < state["issued_at"] - 30
            or now >= state["expires_at"]
            and not allow_expired
        ):
            raise SqlRuntimeError("protected HQ runtime authority expired or inconsistent")
        self._check_floor(sql, backend, generation, sequence, head, deadline=deadline)
        return state, crossref, policies

    def load_config_at(self, cursor, crossref, *, policies=None, valid_until=None, deadline=None):
        """Read committed config through the same physical cross-database transaction.

        The authority-bound snapshot; see :meth:`bound_config_at` (without `policies` and
        `valid_until` only an exactly cross-referenced head is accepted).
        """
        return self.bound_config_at(
            cursor, crossref, policies=policies, valid_until=valid_until, deadline=deadline
        )[0]

    def bound_config_at(self, cursor, crossref, *, policies=None, valid_until=None, deadline=None):
        """``(snapshot, current_head)`` for the authority-bound config, on the pinned cursor.

        A split config/authority publication is rejected by exact protected backend,
        generation and HEAD cross-reference, except that a later head H1 is tolerated
        (bh-u67ve) when it descends from the signed head H0 and
        :func:`beadhive.hq_hive_policy.config_head_tolerated` holds for the signed
        `policies` (an unrelated ``fleet.yaml`` edit). The returned snapshot is always the
        H0-bound one, so callers keep comparing the signed projection against it unchanged;
        `current_head` is the head actually read, which the caller's fresh config fence
        must pin. Callers still perform a fresh authoritative reread at their
        dispatch/claim point.

        Trusted mode (bh-mk97e) has no head binding: the latest committed config is returned
        whatever head the authority names (callers skip their projection comparison via
        :func:`beadhive.hq_authority_enforce.enforced`).
        """
        current = self.load_latest_config_at(cursor, deadline=deadline)
        signed = hq_authority_enforce.enforced()
        if (
            current.backend_identity,
            current.generation,
            current.commit_revision,
        ) == crossref or not signed:
            # Signed: `current` IS the operator-bound head, so its fleet default is authorised.
            # Trusted: unbound, so only a lowering (or an already-learned trusted) is taken.
            hq_authority_enforce.observe_fleet_default(current, authorised=signed, via="sql")
            return current, current.commit_revision
        bound = None
        if policies is not None and valid_until is not None:
            bound = self._tolerated_bound_config(cursor, crossref, current, policies, valid_until)
        if bound is None:
            raise SqlRuntimeError("HQ config and authority publications are not bound")
        # Tolerated H1 carries the same fleet default as the signed H0 (it is frame-relevant),
        # and an equal or STRICTER trust profile, which is learned from H1 (lowering, bh-bc2rj).
        hq_authority_enforce.observe_fleet_default(bound, authorised=True, via="sql")
        from . import hq_trust_profile

        hq_trust_profile.observe(current, authorised=False, via="sql")
        return bound, current.commit_revision

    def _tolerated_bound_config(self, cursor, crossref, current, policies, valid_until):
        """The verified H0 snapshot iff the moved head H1 is tolerated, else ``None``."""
        from .hq_sql_config import SqlFleetConfigRevisionStore

        config_database = self.settings["reader"]["database"]
        runtime_database = (
            self.settings.get("observer")
            or self.settings.get("runtime")
            or self.settings.get("authority_writer")
        )["database"]
        store = SqlFleetConfigRevisionStore(self.settings, broker=self.broker, clock=self.clock)
        sql = runtime_statements(cursor)
        sql.use(config_database)
        try:
            return store.tolerated_bound_at(
                sql, crossref, current, policies, valid_until=valid_until, now=self.clock()
            )
        finally:
            sql.use(runtime_database)

    def load_latest_config_at(self, cursor, *, deadline=None):
        """Operator-only refresh may read the new config head before authority catches up."""
        from .hq_sql_config import SqlFleetConfigRevisionStore

        observer = (
            self.settings.get("observer")
            or self.settings.get("runtime")
            or self.settings.get("authority_writer")
        )
        config = self.settings.get("reader")
        if (
            not observer
            or not config
            or any(
                observer.get(key, "required" if key == "tls_mode" else "")
                != config.get(key, "required" if key == "tls_mode" else "")
                for key in (
                    ("host", "port", "tls_mode", "server_name", "ca_file")
                    if config.get("tls_mode", "required") == "required"
                    else ("host", "port", "tls_mode")
                )
            )
        ):
            raise SqlRuntimeError("HQ config and runtime SQL endpoint or transport policy mismatch")
        config_database = config["database"]
        runtime_database = observer["database"]
        if (
            not all(
                re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name)
                for name in (config_database, runtime_database)
            )
            or config_database == runtime_database
        ):
            raise SqlRuntimeError("HQ config/runtime database separation invalid")
        store = SqlFleetConfigRevisionStore(self.settings, broker=self.broker, clock=self.clock)
        sql = runtime_statements(cursor)
        sql.use(config_database)
        try:
            config_head = sql.head()
            snapshot = store._snapshot(sql, config_head, deadline=deadline)
        finally:
            sql.use(runtime_database)
        return snapshot

    def fresh_config_head_fence(self, expected_head: str, *, deadline: float) -> None:
        """Outside the pinned snapshot, reject a completed config publication.

        This is a fresh authoritative reread point, not a claim of atomicity
        between a later config commit and this runtime transaction's COMMIT.
        Every later dispatch/claim must perform its own current eligibility read.
        """
        observer = (
            self.settings.get("observer")
            or self.settings.get("runtime")
            or self.settings.get("authority_writer")
        )
        config = self.settings.get("reader")
        if (
            not observer
            or not config
            or any(
                observer.get(key, "required" if key == "tls_mode" else "")
                != config.get(key, "required" if key == "tls_mode" else "")
                for key in (
                    ("host", "port", "tls_mode", "server_name", "ca_file")
                    if config.get("tls_mode", "required") == "required"
                    else ("host", "port", "tls_mode")
                )
            )
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", config["database"])
        ):
            raise SqlRuntimeError("fresh config fence endpoint mismatch")
        if time.monotonic() >= deadline:
            raise SqlRuntimeError("fresh config fence deadline exceeded")
        try:
            connection = connect(observer, self.broker, deadline=deadline)
            try:
                with connection.cursor() as cursor:
                    sql = runtime_statements(cursor)
                    user, database, branch, version = sql.identity()
                    if (
                        not user.startswith(observer["user"] + "@")
                        or database != observer["database"]
                        or branch != "main"
                    ):
                        raise SqlRuntimeError("fresh config fence observer mismatch")
                    refuse_unsupported_dolt_version(
                        version, SqlRuntimeError, "fresh config fence observer mismatch"
                    )
                    sql.use(config["database"])
                    if sql.head() != expected_head or time.monotonic() >= deadline:
                        raise SqlRuntimeError("fresh config head differs from protected projection")
            finally:
                connection.close()
        except SqlRuntimeError:
            raise
        except Exception:
            raise SqlRuntimeError("fresh authoritative config reread unavailable") from None

    def fresh_runtime_head_fence(self, expected_head: str, *, deadline: float) -> None:
        """Reject a completed authority commit after the pinned receiver read."""
        observer = (
            self.settings.get("observer")
            or self.settings.get("runtime")
            or self.settings.get("authority_writer")
        )
        if not observer:
            raise SqlRuntimeError("fresh runtime observer unavailable")
        if time.monotonic() >= deadline:
            raise SqlRuntimeError("fresh runtime fence deadline exceeded")
        try:
            connection = connect(observer, self.broker, deadline=deadline)
            try:
                with connection.cursor() as cursor:
                    sql = runtime_statements(cursor)
                    user, database, branch, version = sql.identity()
                    if (
                        not user.startswith(observer["user"] + "@")
                        or database != observer["database"]
                        or branch != "main"
                    ):
                        raise SqlRuntimeError("fresh runtime observer endpoint mismatch")
                    refuse_unsupported_dolt_version(
                        version, SqlRuntimeError, "fresh runtime observer endpoint mismatch"
                    )
                    if sql.head() != expected_head or time.monotonic() >= deadline:
                        raise SqlRuntimeError("fresh authority head changed before acceptance")
            finally:
                connection.close()
        except SqlRuntimeError:
            raise
        except Exception:
            raise SqlRuntimeError("fresh authoritative runtime reread unavailable") from None

    def fresh_public_observation_fence(
        self, route: PrincipalBinding, expected, *, deadline: float
    ) -> None:
        """Reject a completed later observer receipt without exposing its private floor."""
        binding = self.settings.get("runtime")
        if not binding or time.monotonic() >= deadline:
            raise SqlRuntimeError("fresh public observation fence unavailable")
        try:
            connection = connect(binding, self.broker, deadline=deadline)
            try:
                with connection.cursor() as cursor:
                    sql = runtime_statements(cursor)
                    user, database, branch, version = sql.identity()
                    if (
                        not user.startswith(route.principal + "@")
                        or database != binding["database"]
                        or branch != "main"
                    ):
                        raise SqlRuntimeError("fresh public observation principal mismatch")
                    refuse_unsupported_dolt_version(
                        version, SqlRuntimeError, "fresh public observation principal mismatch"
                    )
                    current = sql.public_observation(
                        route.frame_id, route.holder_identity, route.epoch
                    )
                    if current != expected or time.monotonic() >= deadline:
                        raise SqlRuntimeError("accepted observer receipt changed during read")
            finally:
                connection.close()
        except SqlRuntimeError:
            raise
        except Exception:
            raise SqlRuntimeError("fresh public observation reread unavailable") from None

    def fresh_hive_lease_fence(self, prefix: str, expected, *, deadline: float) -> None:
        binding = self.settings.get("runtime")
        if not binding or time.monotonic() >= deadline:
            raise SqlRuntimeError("fresh hive lease fence unavailable")
        try:
            connection = connect(binding, self.broker, deadline=deadline)
            try:
                with connection.cursor() as cursor:
                    sql = runtime_statements(cursor)
                    user, database, branch, version = sql.identity()
                    if (
                        not user.startswith(binding["user"] + "@")
                        or database != binding["database"]
                        or branch != "main"
                    ):
                        raise SqlRuntimeError("fresh hive lease principal mismatch")
                    refuse_unsupported_dolt_version(
                        version, SqlRuntimeError, "fresh hive lease principal mismatch"
                    )
                    if sql.hive_lease(prefix) != expected or time.monotonic() >= deadline:
                        raise SqlRuntimeError("protected hive lease changed during read")
            finally:
                connection.close()
        except SqlRuntimeError:
            raise
        except Exception:
            raise SqlRuntimeError("fresh hive lease reread unavailable") from None

    def read_frame_composite(
        self,
        *,
        prefix: str | None = None,
        deadline=None,
        enforce=None,
        hive_lease_epoch: int | None = None,
        session_liveness: bool = False,
        session_prefix: str | None = None,
    ):
        """Read current config, grant, observer projection and optional hive lease together.

        The caller separately applies candidate/holder eligibility to these
        authenticated facts.  An outside-snapshot head reread fences completed
        publication before the result is returned.

        With ``hq.sql.liveness: signed`` the observation slot is instead the newest
        verified heartbeat from the frame's own inbox (:func:`newest_signed_heartbeat`),
        in the same 6-tuple shape, and the public-observation reread fence is skipped.

        ``enforce`` defaults to this process's authority mode (signed). ``enforce=False``
        (trusted, bh-mk97e) accepts expired or unsigned authority and a config head that the
        authority does not cross-reference: the latest committed config is read, the signed
        policy projection is not compared to it, and the config fence pins the head actually
        read. The replay floor, the principal route and the incarnation match are verified
        exactly as when enforcing.

        ``hive_lease_epoch`` (signed hive-lease mode, with `prefix`) additionally gathers
        :class:`HiveLeaseEvidence` for that prefix at that fence epoch from the frame's own
        inbox, in the same transaction, and appends it after the optional session observation.

        ``session_liveness`` (bh-owqdg, ADR §5) asks for the data-switched reader and appends one
        element (before any hive-lease evidence): when this incarnation's session/evidence
        tables exist, a :class:`beadhive.hq_sql_session.SessionObservation` from the one
        eligibility statement
        (run in this same transaction, ``AS OF`` this head), and the inbox/public observation
        is then neither read nor fenced (the observation slot is ``None``); otherwise ``None``
        and the legacy observation as above. The switch is table existence only.
        ``session_prefix`` names the hive whose placement row feeds the statement's
        ``current_hive_lease_holder``; unlike `prefix` it reads no lease row and adds no fence.
        """
        if enforce is None:
            enforce = hq_authority_enforce.enforced()
        signed = signed_liveness(self.settings)
        connection, deadline = self._open(deadline=deadline)
        try:
            binding = self.settings["runtime"]
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                user, database, branch, version = sql.identity()
                if (
                    not user.startswith(binding["user"] + "@")
                    or database != binding["database"]
                    or branch != "main"
                ):
                    raise SqlRuntimeError("frame composite endpoint identity mismatch")
                refuse_unsupported_dolt_version(
                    version, SqlRuntimeError, "frame composite endpoint identity mismatch"
                )
                principal = user.split("@", 1)[0]
                sql.begin()
                head = sql.head()
                state, crossref, policies = self.verified_state_at(
                    sql, head, deadline=deadline, allow_expired=not enforce
                )
                rows = sql.route_at(head, principal)
                if len(rows) != 1:
                    raise SqlRuntimeError("frame composite principal not provisioned")
                route = PrincipalBinding(*rows[0])
                if not routed_table_valid(route.inbox_table, principal, route.epoch):
                    raise SqlRuntimeError("frame composite table routing invalid")
                entry = state.get("frames", {}).get(route.frame_id)
                matches = [
                    (slot, record)
                    for slot, record in (
                        ("active", (entry or {}).get("active")),
                        ("candidate", (entry or {}).get("candidate")),
                    )
                    if record is not None
                    and record["authority"]["holder_identity"] == route.holder_identity
                    and record["authority"]["instance_ref"] == route.instance_ref
                    and record["authority"]["epoch"] == route.epoch
                    and record["authority"]["key_fingerprint"] == route.signer_fingerprint
                ]
                if len(matches) != 1 or matches[0][1]["state"] == "retired":
                    raise SqlRuntimeError("frame composite incarnation unavailable")
                slot, record = matches[0]
                if enforce:
                    snapshot, config_head = self.bound_config_at(
                        sql,
                        crossref,
                        policies=policies,
                        valid_until=state["expires_at"],
                        deadline=deadline,
                    )
                    projected = project_hive_policies(
                        snapshot, valid_until=state["expires_at"], now=self.clock()
                    )
                    if projected != policies:
                        raise SqlRuntimeError(
                            "frame composite policy differs from canonical catalog"
                        )
                else:
                    snapshot = self.load_latest_config_at(sql, deadline=deadline)
                    config_head = snapshot.commit_revision
                session = None
                if session_liveness:
                    if session_prefix is not None and (
                        not isinstance(session_prefix, str)
                        or not re.fullmatch(r"[a-z][a-z0-9-]*", session_prefix)
                    ):
                        raise SqlRuntimeError("invalid hive lease prefix")
                    session = self._session_observation(
                        sql, head, route, slot, record, prefix=session_prefix
                    )
                has_inbox = routed_to_inbox(route.inbox_table, principal, route.epoch)
                if session is not None or signed and not has_inbox:
                    # Switched (bh-owqdg): server-stamped session rows are the liveness
                    # carrier; the signed inbox is dual-written for 0.22.x readers only, and a
                    # session-only incarnation has none to read.
                    observation = None
                elif signed:
                    # Signed liveness: this frame's own inbox (route-derived identifier,
                    # never sender-named), verified at read time. No receiver projection.
                    observation = newest_signed_heartbeat(
                        sql.inbox_heartbeats(route.inbox_table), route, record, now=self.clock()
                    )
                else:
                    observation = sql.public_observation(
                        route.frame_id, route.holder_identity, route.epoch
                    )
                if observation is not None and observation[5] != route.signer_fingerprint:
                    raise SqlRuntimeError("public observation signer differs from grant")
                lease_row = None
                if prefix is not None:
                    if not isinstance(prefix, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", prefix):
                        raise SqlRuntimeError("invalid hive lease prefix")
                    lease_row = sql.hive_lease(prefix)
                evidence = None
                if prefix is not None and hive_lease_epoch is not None:
                    evidence = self._hive_lease_evidence(sql, head, route, prefix, hive_lease_epoch)
                if time.monotonic() >= deadline:
                    raise SqlRuntimeError("frame composite deadline exceeded")
            connection.rollback()
            self.fresh_config_head_fence(config_head, deadline=deadline)
            self.fresh_runtime_head_fence(head, deadline=deadline)
            if not signed and session is None:
                # A session-only incarnation reads (and fences) an absent receiver row.
                self.fresh_public_observation_fence(route, observation, deadline=deadline)
            if prefix is not None:
                self.fresh_hive_lease_fence(prefix, lease_row, deadline=deadline)
            result = (head, state, route, slot, record, snapshot, policies, observation, lease_row)
            if session_liveness:
                result = (*result, session)
            return result if evidence is None else (*result, evidence)
        except SqlRuntimeError:
            raise
        except Exception:
            raise SqlRuntimeError("qualified frame composite unavailable") from None
        finally:
            connection.close()

    def read_peer_liveness(
        self, frame: str, holder_identity: str, instance_ref: str, *, deadline=None, enforce=None
    ):
        """Another frame's hq-service liveness, AS OF the verified authority head (bh-gq3um).

        Returns ``None`` when the grant's registry route is this host's OWN principal: the
        caller then keeps the full eligibility composite for itself. Otherwise
        ``(route, slot, record, row, policy)``: the frame's one current (active or candidate,
        not retired) grant for ``holder_identity`` and ``instance_ref``, its one registry route
        (holder, instance, epoch and key all match, as ``SqlRuntimeOperator.attested_releases``
        finds it), and hq-service's ``hq_live_incarnations`` and ``hq_live_liveness_policy``
        rows for that route (each ``None`` when absent).

        Read-only, through the frame's existing ``SELECT ON <runtime>.*``; the same identity
        pin, restore floor and head fence as :meth:`read_frame_composite`."""
        if enforce is None:
            enforce = hq_authority_enforce.enforced()
        connection, deadline = self._open(deadline=deadline)
        try:
            binding = self.settings["runtime"]
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                user, database, branch, version = sql.identity()
                if (
                    not user.startswith(binding["user"] + "@")
                    or database != binding["database"]
                    or branch != "main"
                ):
                    raise SqlRuntimeError("peer liveness endpoint identity mismatch")
                refuse_unsupported_dolt_version(
                    version, SqlRuntimeError, "peer liveness endpoint identity mismatch"
                )
                own = user.split("@", 1)[0]
                sql.begin()
                head = sql.head()
                state, _crossref, _policies = self.verified_state_at(
                    sql, head, deadline=deadline, allow_expired=not enforce
                )
                entry = (state.get("frames") or {}).get(frame) or {}
                matches = [
                    (slot, entry[slot])
                    for slot in ("active", "candidate")
                    if entry.get(slot) is not None
                    and entry[slot]["authority"]["holder_identity"] == holder_identity
                    and entry[slot]["authority"]["instance_ref"] == instance_ref
                ]
                if len(matches) != 1 or matches[0][1]["state"] == "retired":
                    raise SqlRuntimeError("peer frame has no current grant for this manifest")
                slot, record = matches[0]
                authority = record["authority"]
                routes = [
                    PrincipalBinding(*row)
                    for row in sql.routes_for_frame_at(head, frame)
                    if row[2] == authority["holder_identity"]
                    and row[3] == authority["instance_ref"]
                    and row[4] == authority["epoch"]
                    and row[6] == authority["key_fingerprint"]
                ]
                if len(routes) != 1:
                    raise SqlRuntimeError("peer frame registry route unavailable")
                route = routes[0]
                if route.principal == own:
                    connection.rollback()
                    return None
                live, policy = None, None
                present = sql.tables_present(("hq_live_incarnations", "hq_live_liveness_policy"))
                if "hq_live_incarnations" in present:
                    live = sql.live_incarnation(route.principal, route.epoch)
                if "hq_live_liveness_policy" in present:
                    policy = sql.live_liveness_policy()
                if time.monotonic() >= deadline:
                    raise SqlRuntimeError("peer liveness deadline exceeded")
            connection.rollback()
            self.fresh_runtime_head_fence(head, deadline=deadline)
            return route, slot, record, live, policy
        except SqlRuntimeError:
            raise
        except Exception:
            raise SqlRuntimeError("peer frame liveness unavailable") from None
        finally:
            connection.close()

    @staticmethod
    def _session_observation(cursor, head, route, slot, record, *, prefix=None):
        """The data switch: ``None`` unless this incarnation's session tables exist, else the
        one-statement eligibility read (:func:`beadhive.hq_sql_session.read_eligibility`)."""
        from .hq_sql_session import SessionError, incarnation_switch, read_eligibility

        try:
            cursor = runtime_statements(cursor)
            if incarnation_switch(cursor, route.principal, route.epoch) is None:
                return None
            desired = record.get("desired", {})
            return read_eligibility(
                cursor,
                head=head,
                principal=route.principal,
                epoch=route.epoch,
                desired_release_digest=str((desired.get("release") or {}).get("digest", "")),
                desired_profile=str(desired.get("profile", "")),
                prefix=prefix,
                candidate=slot == "candidate",
                desired_release=desired.get("release"),
                release_policy=desired.get("release_policy"),
            )
        except SessionError as exc:
            raise SqlRuntimeError(f"session liveness unavailable: {exc}") from None

    def _hive_lease_evidence(self, cursor, head, route, prefix, epoch) -> HiveLeaseEvidence:
        """Collect this frame's proposals claiming `prefix` at fence `epoch` (unverified).

        The inbox is sender-written, so this only *pre-filters* on the claimed prefix and
        lease epoch to bound the work; every row is fully verified by the resolver. The
        route-derived inbox identifier is never sender-named.
        """
        if type(epoch) is not int or epoch < 1:
            raise SqlRuntimeError("invalid hive lease fence epoch")
        if not routed_to_inbox(route.inbox_table, route.principal, route.epoch):
            return HiveLeaseEvidence((), {}, None)
        sql = runtime_statements(cursor)
        rows, revisions = [], set()
        for request_id, payload, payload_sha in sql.inbox_proposals(route.inbox_table):
            body = _payload_bytes(payload)
            if body is None or len(body) > _MAX_HEARTBEAT_BYTES:
                continue
            try:
                request = json.loads(body)["request"]
                claimed = (request["prefix"], request["lease"]["epoch"])
                revision = request["authority_revision"]
            except (ValueError, TypeError, KeyError):
                continue
            if claimed != (prefix, epoch) or not isinstance(revision, str):
                continue
            rows.append((request_id, body, payload_sha))
            revisions.add(revision)
        if len(revisions) > MAX_PROPOSAL_REVISIONS:
            raise SqlRuntimeError("too many signed hive lease proposals at one fence epoch")
        policies_at = {
            revision: self.signed_policies_at(sql, head, revision) for revision in sorted(revisions)
        }
        # The receiver's protected acceptance witness for this incarnation's registration,
        # through the frame's own grants (its inbox and the public results table): a result
        # binds the exact payload digest, so a rewritten inbox row cannot borrow it.
        registration = sql.registration_witness(
            route.inbox_table,
            (
                route.principal,
                route.frame_id,
                route.holder_identity,
                route.instance_ref,
                route.epoch,
                route.signer_fingerprint,
            ),
        )
        return HiveLeaseEvidence(
            tuple(rows), policies_at, registration[0] if registration else None
        )

    def _require_runtime_identity(self, sql):
        binding = self.settings["runtime"]
        principal, database, branch, version = sql.identity()
        if (
            not principal.startswith(binding["user"] + "@")
            or database != binding["database"]
            or branch != "main"
        ):
            raise SqlRuntimeError("HQ runtime principal, database, branch or version mismatch")
        refuse_unsupported_dolt_version(
            version, SqlRuntimeError, "HQ runtime principal, database, branch or version mismatch"
        )

    def signature_report_at(self, cursor, revision):
        """The signature verdict of the authority row AS OF `revision`, in either authority
        mode (:func:`beadhive.hq_sql_signatures.authority_signature_report`): the check is
        :meth:`_signed_authority_at` with ``verify=True``, never the mode's waiver of it."""
        sql = runtime_statements(cursor)
        row = sql.authority_signature_at(revision)
        return authority_signature_report(
            row[0] if row else None,
            public_key=self.settings.get("runtime_operator_public_key"),
            verify=lambda: self._signed_authority_at(sql, revision, verify=True),
        )

    def head_signature(self, revision, *, deadline=None):
        """:meth:`signature_report_at` on this frame's own read connection."""
        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                timed = runtime_statements(_DeadlineCursor(cursor, deadline))
                self._require_runtime_identity(timed)
                timed.begin()
                report = self.signature_report_at(timed, revision)
            connection.rollback()
            return report
        finally:
            connection.close()

    def load_state(self, *, deadline=None, allow_expired=False):
        """Return (authority commit, validated state, exact config cross-reference)."""
        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                timed = runtime_statements(_DeadlineCursor(cursor, deadline))
                self._require_runtime_identity(timed)
                timed.begin()
                head = timed.head()
                state, crossref, policies = self.verified_state_at(
                    cursor, head, deadline=deadline, allow_expired=allow_expired
                )
            connection.rollback()
            return head, state, crossref, policies
        except SqlRuntimeError:
            raise
        except (SqlSignatureError, ValueError, TypeError, KeyError):
            raise SqlRuntimeError("protected HQ runtime authority invalid") from None
        except Exception:
            raise SqlRuntimeError("protected HQ runtime authority unavailable") from None
        finally:
            connection.close()

    def load_frame_binding(self, *, expected_head: str | None, deadline=None) -> PrincipalBinding:
        """Resolve a frame's table from the *authenticated* principal and committed registry.

        ``expected_head=None`` reads the route at the current head without pinning it: only for
        a routing question asked before any authority read (the beat's session-only probe,
        bh-t8qw0), never for a write that must be fenced to the authority it verified.
        """
        connection, deadline = self._open(deadline=deadline)
        try:
            binding = self.settings["runtime"]
            with connection.cursor() as cursor:
                if time.monotonic() >= deadline:
                    raise SqlRuntimeError("HQ runtime operation deadline exceeded")
                sql = runtime_statements(cursor)
                principal, database, branch, version = sql.identity()
                if (
                    not principal.startswith(binding["user"] + "@")
                    or database != binding["database"]
                    or branch != "main"
                ):
                    raise SqlRuntimeError("HQ frame principal or runtime endpoint mismatch")
                refuse_unsupported_dolt_version(
                    version, SqlRuntimeError, "HQ frame principal or runtime endpoint mismatch"
                )
                principal_name = principal.split("@", 1)[0]
                sql.begin()
                head = sql.head()
                if expected_head is not None and head != expected_head:
                    raise SqlRuntimeError("HQ authority changed during frame binding")
                rows = sql.route_at(head, principal_name)
                if len(rows) != 1:
                    raise SqlRuntimeError("authenticated frame principal is not provisioned")
                selected = PrincipalBinding(*rows[0])
                if not routed_table_valid(selected.inbox_table, principal_name, selected.epoch):
                    raise SqlRuntimeError("protected frame table routing changed")
            connection.rollback()
            if time.monotonic() >= deadline:
                raise SqlRuntimeError("HQ runtime operation deadline exceeded")
            return selected
        except SqlRuntimeError:
            raise
        except Exception:
            raise SqlRuntimeError("protected frame routing unavailable") from None
        finally:
            connection.close()

    def publish_inbox(
        self,
        kind: str,
        payload: dict,
        *,
        binding: PrincipalBinding,
        expected_head: str,
        request_id: str | None = None,
        deadline=None,
    ) -> tuple[str, str]:
        """Publish only into the authenticated principal's operator-routed live table."""
        if kind not in {"heartbeat", "registration", "hive_lease"}:
            raise SqlRuntimeError("unsupported frame evidence domain")
        if routed_table_valid(binding.inbox_table, binding.principal, binding.epoch) and not (
            routed_to_inbox(binding.inbox_table, binding.principal, binding.epoch)
        ):
            raise SessionOnlyIncarnation("session-only incarnation has no signed inbox")
        if binding.inbox_table != inbox_table(binding.principal, binding.epoch):
            raise SqlRuntimeError("frame inbox identifier changed")
        body = canonical(payload)
        digest = hashlib.sha256(body).hexdigest()
        request_id = request_id or str(uuid.uuid4())
        try:
            if str(uuid.UUID(request_id)) != request_id:
                raise ValueError()
        except (TypeError, ValueError):
            raise SqlRuntimeError("invalid immutable frame request ID") from None
        connection, deadline = self._open(deadline=deadline)
        crossed_commit = False
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                principal, database, branch, version = sql.identity()
                expected = self.settings["runtime"]
                if (
                    principal.split("@", 1)[0] != binding.principal
                    or not principal.startswith(expected["user"] + "@")
                    or database != expected["database"]
                    or branch != "main"
                ):
                    raise SqlRuntimeError("frame inbox principal or endpoint mismatch")
                refuse_unsupported_dolt_version(
                    version, SqlRuntimeError, "frame inbox principal or endpoint mismatch"
                )
                sql.begin()
                if sql.head() != expected_head:
                    raise SqlRuntimeError("HQ authority changed before evidence publication")
                if time.monotonic() >= deadline:
                    raise SqlRuntimeError("HQ runtime operation deadline exceeded")
                sql.insert_inbox(
                    binding.inbox_table, (request_id, kind, body, digest, self.clock())
                )
                crossed_commit = True
                connection.commit()
            if time.monotonic() >= deadline:
                raise InboxUnknown(request_id, digest)
            return request_id, "sha256:" + digest
        except InboxUnknown:
            raise
        except SqlRuntimeError:
            if not crossed_commit:
                connection.rollback()
                raise
            raise InboxUnknown(request_id, digest) from None
        except Exception:
            if not crossed_commit:
                connection.rollback()
                raise SqlRuntimeError("frame evidence publication failed") from None
            raise InboxUnknown(request_id, digest) from None
        finally:
            connection.close()

    def read_public_result(
        self,
        request_id: str,
        *,
        request_sha256: str,
        principal: PrincipalBinding,
        audience: str,
        expected_revision: str,
        deadline=None,
    ) -> tuple[str, str | None] | None:
        """Read an accepted/rejected public result without private receipt/floor access."""
        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                user, database, branch, version = sql.identity()
                binding = self.settings["runtime"]
                if (
                    user.split("@", 1)[0] != principal.principal
                    or not user.startswith(binding["user"] + "@")
                    or database != binding["database"]
                    or branch != "main"
                ):
                    raise SqlRuntimeError("public result principal or endpoint mismatch")
                refuse_unsupported_dolt_version(
                    version, SqlRuntimeError, "public result principal or endpoint mismatch"
                )
                row = sql.result(request_id)
                if row is None:
                    if time.monotonic() >= deadline:
                        raise SqlRuntimeDeadline("public result deadline exceeded")
                    return None
                if row[:9] != (
                    request_sha256,
                    principal.principal,
                    principal.frame_id,
                    principal.holder_identity,
                    principal.instance_ref,
                    principal.epoch,
                    audience,
                    principal.signer_fingerprint,
                    expected_revision,
                ):
                    raise SqlRuntimeError("public result does not match original signed request")
                if row[10] in {"accepted", "rejected"} and time.monotonic() >= deadline:
                    raise SqlRuntimeDeadline("public result state invalid or deadline exceeded")
                if row[10] not in {"accepted", "rejected"}:
                    raise SqlRuntimeError("public result state invalid or deadline exceeded")
                return row[10], row[9]
        except SqlRuntimeError:
            raise
        except Exception:
            if time.monotonic() >= deadline:
                raise SqlRuntimeDeadline("public result deadline exceeded") from None
            raise SqlRuntimeUnavailable("public result unavailable") from None
        finally:
            connection.close()
