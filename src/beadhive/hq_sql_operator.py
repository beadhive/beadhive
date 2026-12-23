"""Separately credentialed operator publication of protected SQL authority.

All account/table DDL and grants are explicit server-local provisioning.  This
writer only checks a preprovisioned principal/inbox and publishes signed
authority with an original committed HEAD CAS.  It never runs in a frame.

Storage (bh-xnn5p): every statement, ``DOLT_ADD`` and ``DOLT_COMMIT`` is the HQ storage port's
Dolt adapter's (:class:`beadhive_hq_storage_dolt.HqRuntimeStatements` through
:func:`beadhive.hq_storage_composition.runtime_statements`). The authority publication is an
``AS OF``-verified CAS of the committed ``hq_authority`` row plus the registry and floor seed in
ONE Dolt commit, so it keeps its own connection on that Dolt-only surface; this module holds no
SQL.
"""

from __future__ import annotations

import hashlib
import json
import time

from . import hq_authority_enforce
from . import hq_authority_guard as guard
from .dolt_server_version import refuse_unsupported_dolt_version
from .hq_hive_policy import project_hive_policies
from .hq_sql_runtime import (
    SqlRuntimeAuthority,
    SqlRuntimeCapabilityMissing,
    SqlRuntimeFloorRefusal,
    SqlRuntimeVersionMismatch,
)
from .hq_sql_runtime_schema import (
    evidence_table,
    inbox_table,
    routed_to_inbox,
    session_table,
)
from .hq_sql_signatures import (
    canonical,
    sign_authority,
    sql_principal,
    verify_authority,
    verify_heartbeat,
)
from .hq_sql_transport import FnoxBroker, SqlTransportError, connect
from .hq_storage_composition import runtime_statements

#: Heartbeat rows deleted per statement (and per commit) by ``prune_inbox``.
PRUNE_BATCH = 500


class SqlOperatorError(ValueError):
    """Protected operator authority publication is unavailable or conflicted."""


class AuthorityPublicationUnknown(SqlOperatorError):
    def __init__(self, expected_revision: str):
        self.expected_revision = expected_revision
        super().__init__(
            "authority commit acknowledgment unknown against original revision " + expected_revision
        )


class SqlRuntimeOperator:
    def __init__(self, settings, *, broker=None, clock=time.time):
        from .hq_sql_guard import guard_sql_open

        guard_sql_open("SqlRuntimeOperator")
        self.settings = settings
        self.broker = broker or FnoxBroker()
        self.clock = clock
        self.authority = SqlRuntimeAuthority(settings, broker=self.broker, clock=clock)

    def _open(self, *, deadline=None):
        binding = self.settings.get("authority_writer")
        if not binding or self.settings.get("runtime") is not None:
            raise SqlOperatorError("separate authority writer capability unavailable")
        if deadline is None:
            deadline = time.monotonic() + binding["operation_timeout"]
        if time.monotonic() >= deadline:
            raise SqlOperatorError("authority writer deadline exceeded")
        try:
            return connect(binding, self.broker, deadline=deadline), deadline
        except SqlTransportError:
            raise SqlOperatorError("verified authority writer connection unavailable") from None

    @staticmethod
    def principal_for(authority) -> str:
        """Stable SQL account for one incarnation across its HQ-ID binding."""
        return sql_principal(authority)

    def _identity(self, cursor):
        binding = self.settings["authority_writer"]
        user, database, branch, version = runtime_statements(cursor).identity()
        if (
            not user.startswith(binding["user"] + "@")
            or database != binding["database"]
            or branch != "main"
        ):
            raise SqlOperatorError("authority writer principal or endpoint mismatch")
        refuse_unsupported_dolt_version(
            version, SqlOperatorError, "authority writer principal or endpoint mismatch"
        )

    def load(self, *, deadline=None):
        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                sql.begin()
                head = sql.head()
                state, crossref, policies = self.authority.verified_state_at(
                    sql, head, deadline=deadline, allow_expired=True
                )
            connection.rollback()
            return head, state, crossref, policies
        except SqlOperatorError:
            raise
        except SqlRuntimeCapabilityMissing as error:
            # A named privilege gap (bh-aprgo), still a refusal; never an outage guess.
            raise SqlOperatorError(
                f"protected authority writer read unavailable: {error}"
            ) from None
        except (SqlRuntimeFloorRefusal, SqlRuntimeVersionMismatch) as error:
            # A restore-floor refusal is a finding, not an outage (bh-a0wem): its fixed text
            # names heads, sequences and changed tables, never rows or secrets, and points at
            # the native recovery procedure the operator needs.
            raise SqlOperatorError(str(error)) from None
        except Exception:
            raise SqlOperatorError("protected authority writer read unavailable") from None
        finally:
            connection.close()

    def head_signature(self, revision: str, *, deadline=None):
        """The signature verdict of the authority row AS OF `revision`, read through the
        authority writer (:meth:`SqlRuntimeAuthority.signature_report_at`). Read-only."""
        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                sql.begin()
                report = self.authority.signature_report_at(sql, revision)
            connection.rollback()
            return report
        finally:
            connection.close()

    def evidence(self, frame: str, holder_identity: str, *, expected_revision: str, deadline=None):
        """Read protected registration and consecutive accepted observer receipts."""
        from .host_manifest_contracts import HostManifest

        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                sql.begin()
                head = sql.head()
                if head != expected_revision:
                    raise SqlOperatorError("protected authority changed before observation")
                state, _crossref, _policies = self.authority.verified_state_at(
                    sql, head, deadline=deadline, allow_expired=True
                )
                entry = state.get("frames", {}).get(frame)
                matching = [
                    record
                    for record in ((entry or {}).get("active"), (entry or {}).get("candidate"))
                    if record is not None
                    and record["authority"]["holder_identity"] == holder_identity
                ]
                if len(matching) != 1:
                    raise SqlOperatorError("granted observation incarnation unavailable")
                record = matching[0]
                authority = record["authority"]
                registration_row = sql.registration_record(
                    frame, holder_identity, authority["instance_ref"], authority["epoch"]
                )
                registration = None
                if registration_row is not None:
                    if registration_row[4] != authority["key_fingerprint"]:
                        raise SqlOperatorError("registration signer differs from grant")
                    registration = HostManifest.model_validate_json(registration_row[2])
                    # The registration's release is what the frame ran when it registered; it
                    # is never refreshed, so it is returned for the caller to judge, not
                    # refused here: ordinary admit still requires it to equal the grant's,
                    # emergency admission judges the running release instead (bh-4y946b).
                    if (
                        registration.frame_id != frame
                        or registration.host_id != holder_identity
                        or registration.instance_ref != authority["instance_ref"]
                        or registration.beadyard_id != authority.get("beadyard_id")
                        or registration.release is None
                        or registration.capabilities is None
                        or registration.capabilities.model_dump() != record["desired"]["caps"]
                    ):
                        raise SqlOperatorError("registration differs from desired grant")
                floor = sql.floor(frame, holder_identity, authority["epoch"])
                receipts = []
                if floor is not None and floor[0] > 0:
                    for (
                        sequence,
                        digest,
                        first_seen,
                        body,
                        envelope_body,
                        signer,
                    ) in sql.latest_receipts(frame, holder_identity, authority["epoch"]):
                        if isinstance(envelope_body, bytes):
                            envelope_body = envelope_body.decode()
                        lease, verified_digest = verify_heartbeat(
                            json.loads(envelope_body),
                            granted_public_key=record["public_key"],
                        )
                        if (
                            digest != verified_digest
                            or canonical(lease.model_dump(mode="json", exclude_none=True))
                            != (body.encode() if isinstance(body, str) else body)
                            or signer != authority["key_fingerprint"]
                            or lease.seq != sequence
                            or lease.frame_id != frame
                            or lease.holderIdentity != holder_identity
                            or lease.instance_ref != authority["instance_ref"]
                            or lease.epoch != authority["epoch"]
                            or lease.key_id != signer
                            or lease.audience != authority["audience"]
                            or lease.config_revision != authority["config_revision"]
                        ):
                            raise SqlOperatorError("protected accepted receipt identity invalid")
                        if lease.beadyard_id != authority.get("beadyard_id"):
                            # Earlier signed v1 beats remain in protected history
                            # after binding. They never count toward a new bound
                            # admission streak, and the latest floor must already
                            # be a verified beat for the current HQ identity.
                            if not (
                                authority.get("beadyard_id") is not None
                                and lease.beadyard_id is None
                                and receipts
                                and receipts[0][0] == floor[0]
                                and receipts[0][3].beadyard_id == authority["beadyard_id"]
                                and sequence < floor[0]
                            ):
                                raise SqlOperatorError(
                                    "protected accepted receipt identity invalid"
                                )
                            continue
                        receipts.append((sequence, digest, first_seen, lease))
                    if not receipts or (receipts[0][0], receipts[0][1], receipts[0][2]) != floor:
                        raise SqlOperatorError("protected accepted receipt floor mismatch")
                public = sql.public_observation(frame, holder_identity, authority["epoch"])
                if (
                    bool(public) != bool(receipts)
                    or public
                    and (
                        public[0] != floor[0]
                        or public[1] != floor[1]
                        or public[2] != floor[2] + receipts[0][3].leaseDurationSeconds
                        or public[5] != authority["key_fingerprint"]
                    )
                ):
                    raise SqlOperatorError("public observation differs from protected receipt")
                if public:
                    public_body = public[3].encode() if isinstance(public[3], str) else public[3]
                    public_envelope = (
                        public[4].decode() if isinstance(public[4], bytes) else public[4]
                    )
                    public_lease, public_digest = verify_heartbeat(
                        json.loads(public_envelope),
                        granted_public_key=record["public_key"],
                    )
                    if (
                        public_digest != public[1]
                        or public_lease != receipts[0][3]
                        or public_body
                        != canonical(public_lease.model_dump(mode="json", exclude_none=True))
                    ):
                        raise SqlOperatorError("public observation signed envelope invalid")
            connection.rollback()
            self.authority.fresh_runtime_head_fence(head, deadline=deadline)
            # A subsequent lifecycle publication rereads the same original HEAD;
            # private receipt changes remain protected and are checked again there.
            return record, registration, receipts
        except SqlOperatorError:
            raise
        except Exception:
            raise SqlOperatorError("protected observer evidence unavailable") from None
        finally:
            connection.close()

    def session_evidence(
        self, frame: str, holder_identity: str, *, expected_revision: str, deadline=None
    ):
        """The session-row liveness of one granted incarnation, or ``None`` (bh-r70zoy).

        A data-switched frame (bh-owqdg) is live by its server-stamped session row and has no
        accepted receipts, so emergency admission reads this instead. In one transaction, AS OF
        the verified authority head (``expected_revision`` must still be it, and is fenced
        again after the read): the committed registry route for the grant's frame and epoch,
        the one eligibility statement over that route's session and evidence rows
        (:func:`beadhive.hq_sql_session.read_eligibility`, exact release pin) and the
        ``config_revision`` values the committed hive policies bind. Returns
        :class:`~beadhive.hq_sql_session.SessionEvidence` facts for the caller to judge;
        ``None`` when no registry route names the grant's frame and epoch or that incarnation
        has no session tables (legacy liveness). Several routes for the one frame and epoch,
        or half-provisioned tables, are refused."""
        from .hq_sql_runtime import PrincipalBinding
        from .hq_sql_session import (
            SessionError,
            SessionEvidence,
            incarnation_switch,
            read_eligibility,
        )

        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                sql.begin()
                head = sql.head()
                if head != expected_revision:
                    raise SqlOperatorError("protected authority changed before observation")
                state, _crossref, policies = self.authority.verified_state_at(
                    sql, head, deadline=deadline, allow_expired=True
                )
                entry = state.get("frames", {}).get(frame) or {}
                matching = [
                    (slot, entry.get(slot))
                    for slot in ("active", "candidate")
                    if entry.get(slot) is not None
                    and entry[slot]["authority"]["holder_identity"] == holder_identity
                ]
                if len(matching) != 1:
                    raise SqlOperatorError("granted observation incarnation unavailable")
                slot, record = matching[0]
                authority, desired = record["authority"], record["desired"]
                # Selected by frame and epoch only: the holder, instance and key the route
                # names are compared to the grant by the caller, so a foreign route is refused
                # by name rather than silently not found.
                routes = [
                    PrincipalBinding(*row)
                    for row in sql.routes_for_frame_at(head, frame)
                    if row[4] == authority["epoch"]
                ]
                if len(routes) > 1:
                    raise SqlOperatorError("session route ambiguous: several registry routes")
                route = routes[0] if routes else None
                observation = None
                try:
                    if (
                        route is not None
                        and incarnation_switch(sql, route.principal, route.epoch) is not None
                    ):
                        observation = read_eligibility(
                            sql,
                            head=head,
                            principal=route.principal,
                            epoch=route.epoch,
                            desired_release_digest=str(
                                (desired.get("release") or {}).get("digest", "")
                            ),
                            desired_profile=str(desired.get("profile", "")),
                            candidate=slot == "candidate",
                        )
                except SessionError as exc:
                    raise SqlOperatorError(f"session liveness unavailable: {exc}") from None
            connection.rollback()
            if observation is None:
                return None
            self.authority.fresh_runtime_head_fence(head, deadline=deadline)
            return SessionEvidence(
                authority_head=head,
                principal=route.principal,
                frame_id=route.frame_id,
                holder_identity=route.holder_identity,
                instance_ref=route.instance_ref,
                epoch=route.epoch,
                signer_fingerprint=route.signer_fingerprint,
                observation=observation,
                config_revisions=frozenset(
                    policy.get("config_revision") for policy in (policies or {}).values()
                ),
            )
        except SqlOperatorError:
            raise
        except Exception:
            raise SqlOperatorError("protected session liveness unavailable") from None
        finally:
            connection.close()

    def attested_releases(self, state: dict, *, expected_revision: str, deadline=None) -> dict:
        """The release each frame attests on the carrier this HQ uses: ``{(frame, slot): id}``.

        Read through the same verified paths eligibility uses, AS OF the verified runtime head
        (``expected_revision`` must still be the head, and is fenced again after the read):

        * session evidence: the incarnation's evidence row, accepted only for the grant's
          current epoch, only once measured, and only while fresh by the committed
          ``evidence_ttl_s`` (the frame account alone can write it);
        * signed liveness: the newest heartbeat in the frame's inbox that verifies against the
          grant's key and binds to the exact committed incarnation
          (:func:`beadhive.hq_sql_runtime.newest_signed_heartbeat`);
        * a service route (renewing through hq-service, no signed inbox): the newest accepted
          beat on the incarnation's floor, verified as :meth:`evidence` verifies receipts.

        A frame with no such evidence for its current epoch is simply absent: stale,
        stale-epoch, unmeasured, unverifiable or missing evidence never counts as a known
        release.
        """
        from .hq_sql_runtime import PrincipalBinding

        connection, deadline = self._open(deadline=deadline)
        found = {}
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                sql.begin()
                head = sql.head()
                if head != expected_revision:
                    raise SqlOperatorError("protected authority changed before observation")
                for frame, entry in sorted((state.get("frames") or {}).items()):
                    for slot in ("active", "candidate"):
                        record = (entry or {}).get(slot)
                        if record is None:
                            continue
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
                            continue
                        route = routes[0]
                        release = self._carrier_release(
                            sql,
                            route,
                            record,
                            now=self.clock(),
                            head=head,
                        )
                        if release is not None:
                            found[(frame, slot)] = release
            connection.rollback()
            self.authority.fresh_runtime_head_fence(head, deadline=deadline)
            return found
        except SqlOperatorError:
            raise
        except Exception:
            raise SqlOperatorError("attested release evidence unavailable") from None
        finally:
            connection.close()

    @staticmethod
    def _carrier_release(sql, route, record, *, now, head=None):
        """The release one grant attests on its carrier, or ``None`` (unknown).

        Three carriers, each bound to the exact committed incarnation (bh-gq3um, bh-61i4p):

        * session evidence, only when its row is for the grant's epoch, measured, AND fresh by
          the committed ``hq_liveness_policy`` ``evidence_ttl_s``, aged by the server's clock
          (:func:`_evidence_fresh`). A stale row (for example one left behind after a frame
          moved to hq-service) never wins; the next carrier is consulted instead, so an older
          accepted signed beat of the same incarnation can then attest the release;
        * the newest signed heartbeat in the incarnation's own inbox;
        * on a service route (no signed inbox: it renews through hq-service), the newest
          ACCEPTED beat: the ``hq_live_receipts`` row on the ``hq_live_floors`` floor, verified
          against the grant's key and bound to the incarnation (:func:`_accepted_beat_release`).
        """
        from .hq_sql_runtime import newest_signed_heartbeat

        epoch = record["authority"]["epoch"]
        session, evidence = (
            session_table(route.principal, epoch),
            evidence_table(route.principal, epoch),
        )
        present = sql.tables_present((session, evidence))
        if present == {session, evidence}:
            row = sql.evidence_release(evidence)
            if (
                row is not None
                and row[0] == epoch
                and row[1]
                and row[4] is not None  # measured: the seeded row is unmeasured (NULL stamp)
                and len(row) > 5
                and _evidence_fresh(sql, row[5], head=head)
            ):
                return str(row[1])
        if routed_to_inbox(route.inbox_table, route.principal, route.epoch):
            beat = newest_signed_heartbeat(
                sql.inbox_heartbeats(route.inbox_table), route, record, now=now
            )
            if beat is not None:
                release = json.loads(beat[3]).get("release")
                if isinstance(release, dict) and release.get("id"):
                    return str(release["id"])
            return None
        return _accepted_beat_release(sql, route, record)

    def publish(
        self,
        state: dict,
        *,
        expected_revision: str,
        operator_key: str = "",
        provisioned_route=None,
        release_upgrade=None,
        deadline=None,
        authority_signer=None,
    ) -> str:
        """Sign current canonical catalog projection and exact authority CAS.

        Without *operator_key* in trusted mode (bh-l4q0s) the row carries the unsigned marker
        :data:`beadhive.hq_authority_enforce.UNSIGNED_SIGNATURE` instead of a signature.

        *authority_signer* (the HQ port's keyless contract, bh-v3dyp) replaces *operator_key*:
        it receives the canonical record and returns the signature (or the unsigned marker), so
        the key never crosses the port."""
        if not isinstance(expected_revision, str) or not expected_revision:
            raise SqlOperatorError("original authority revision required")
        connection, deadline = self._open(deadline=deadline)
        crossed_commit = False
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                sql.begin()
                head = sql.head()
                if head != expected_revision:
                    raise SqlOperatorError("original authority revision changed")
                if sql.dirty():
                    raise SqlOperatorError("runtime committed working tree is dirty")
                current, _crossref, _policies = self.authority.verified_state_at(
                    sql, head, deadline=deadline, allow_expired=True
                )
                if (
                    not isinstance(state, dict)
                    or state.get("generation") != current["generation"]
                    or state.get("revision") != current["revision"] + 1
                    or state.get("issued_at", -1) < current["issued_at"]
                    or state.get("issued_at", -1) > self.clock() + 30
                    or state.get("expires_at", 0) <= self.clock()
                ):
                    raise SqlOperatorError("new authority sequence, time or generation invalid")
                guard.validate_state(state)
                if current["domain"] == guard.DOMAIN_V2 and state["domain"] != guard.DOMAIN_V2:
                    raise SqlOperatorError("bound authority carrier cannot downgrade")
                if (
                    current["domain"] == guard.DOMAIN
                    and state["domain"] == guard.DOMAIN_V2
                    and any(
                        entry["active"] is not None or entry["candidate"] is not None
                        for entry in current["frames"].values()
                    )
                ):
                    guard.validate_legacy_binding_transition(
                        current, state, trusted_now=self.clock()
                    )
                snapshot = self.authority.load_latest_config_at(sql, deadline=deadline)
                from .frame_release_upgrade import preserve_history, validate_publication

                if release_upgrade is None:
                    preserve_history(current, state)
                else:
                    validate_publication(
                        current,
                        state,
                        head,
                        snapshot,
                        release_upgrade,
                        provisioned_route,
                        now=self.clock(),
                    )
                bound_ids = {
                    record["authority"].get("beadyard_id")
                    for _, record in guard.records(state)
                    if record["authority"].get("beadyard_id") is not None
                }
                if bound_ids and bound_ids != {snapshot.beadyard_id}:
                    raise SqlOperatorError("authority belongs to a different beadyard")
                policies = project_hive_policies(
                    snapshot, valid_until=state["expires_at"], now=self.clock()
                )
                crossref = (
                    snapshot.backend_identity,
                    snapshot.generation,
                    snapshot.commit_revision,
                )
                if provisioned_route is not None:
                    principal, frame_id, holder, instance, epoch, signer = provisioned_route
                    table = self._provisioned_table(sql, principal, epoch)
                    if (
                        release_upgrade is not None
                        and release_upgrade["request"].get("route") == "session"
                        and table != session_table(principal, epoch)
                    ):
                        # The reviewed legacy-inbox -> session transition (bh-ct91o) lands
                        # only on the provisioned session route, never on an inbox.
                        raise SqlOperatorError(
                            "reviewed session route transition requires the provisioned "
                            "session/evidence tables and no inbox at the new epoch"
                        )
                    if release_upgrade is not None and table == session_table(principal, epoch):
                        self._validate_session_route(sql, principal, epoch)
                    sql.insert_route((principal, frame_id, holder, instance, epoch, table, signer))
                    sql.insert_floor_seed(frame_id, holder, epoch)
                body = canonical(state, limit=4 * 1024 * 1024)
                policy_body = canonical(policies, limit=4 * 1024 * 1024)
                signed = {
                    "backend_identity": self.settings["runtime_backend_identity"],
                    "generation": self.settings["runtime_generation"],
                    "revision": state["revision"],
                    "config_backend": crossref[0],
                    "config_generation": crossref[1],
                    "config_head": crossref[2],
                    "state": state,
                    "hive_policies": policies,
                }
                if authority_signer is not None:
                    signature = authority_signer(signed)
                    if signature == hq_authority_enforce.UNSIGNED_SIGNATURE:
                        # Same fence as the key-less path: the unsigned marker is written only
                        # on a trusted host, never because a signer returned it.
                        if not hq_authority_enforce.trusted():
                            raise SqlOperatorError("mutation requires separate --operator-key")
                    else:
                        verify_authority(
                            signed,
                            signature,
                            granted_public_key=self.settings["runtime_operator_public_key"],
                        )
                elif operator_key:
                    signature = sign_authority(signed, signing_key=operator_key)
                    verify_authority(
                        signed,
                        signature,
                        granted_public_key=self.settings["runtime_operator_public_key"],
                    )
                elif hq_authority_enforce.trusted():
                    # Key-less trusted publication (bh-l4q0s): the unsigned marker, accepted
                    # only by trusted frames; signed frames refuse it fail-closed.
                    signature = hq_authority_enforce.UNSIGNED_SIGNATURE
                else:
                    raise SqlOperatorError("mutation requires separate --operator-key")
                written = sql.update_authority(
                    (
                        state["revision"],
                        *crossref,
                        body,
                        hashlib.sha256(body).hexdigest(),
                        policy_body,
                        hashlib.sha256(policy_body).hexdigest(),
                        signature,
                        current["revision"],
                        _crossref[2],
                    )
                )
                if written != 1:
                    raise SqlOperatorError("protected authority row CAS conflict")
                if time.monotonic() >= deadline:
                    raise SqlOperatorError("authority writer deadline exceeded")
                self.authority.fresh_config_head_fence(crossref[2], deadline=deadline)
                self.authority.fresh_runtime_head_fence(head, deadline=deadline)
                sql.stage_authority()
                crossed_commit = True
                signed_label = (
                    "unsigned (trusted)"
                    if signature == hq_authority_enforce.UNSIGNED_SIGNATURE
                    else "signed"
                )
                committed = sql.commit_authority(
                    f"HQ {signed_label} authority {state['revision']}",
                    "HQ operator <hq-operator@localhost>",
                )
                if not committed or not isinstance(committed[0], str):
                    raise AuthorityPublicationUnknown(expected_revision)
                new_head = committed[0]
            connection.commit()
            verify_head, verify_state, verify_ref, verify_policies = self.load(deadline=deadline)
            if (
                verify_head != new_head
                or verify_state != state
                or verify_ref != crossref
                or verify_policies != policies
            ):
                raise AuthorityPublicationUnknown(expected_revision)
            return new_head
        except SqlOperatorError:
            if not crossed_commit:
                connection.rollback()
                raise
            raise AuthorityPublicationUnknown(expected_revision) from None
        except SqlRuntimeVersionMismatch as error:
            # An older binding facing newer authority state (bh-jc6zo): name it, never the
            # generic "unavailable". Before the commit nothing was written.
            if not crossed_commit:
                connection.rollback()
                raise SqlOperatorError(str(error)) from None
            raise AuthorityPublicationUnknown(expected_revision) from None
        except Exception:
            if not crossed_commit:
                connection.rollback()
                raise SqlOperatorError("protected authority publication unavailable") from None
            raise AuthorityPublicationUnknown(expected_revision) from None
        finally:
            connection.close()

    def _validate_session_route(self, sql, principal, epoch):
        """Re-check the provisioned session route, naming why it cannot (bh-t759y).

        Drift and a missing inspection privilege both refuse before any write; neither may
        surface as the publisher's generic "publication unavailable"."""
        from .hq_sql_capabilities import denied, session_inspection
        from .hq_sql_session import SessionError
        from .hq_sql_session_provision import validate_incarnation

        database = self.settings["authority_writer"]["database"]
        try:
            validate_incarnation(sql, principal, epoch, database=database)
        except SessionError as error:
            missing = session_inspection(sql, database)
            if missing:
                raise SqlOperatorError(_inspection_refusal(missing)) from None
            raise SqlOperatorError(f"reviewed session route invalid: {error}") from None
        except Exception as error:
            if denied(error):
                raise SqlOperatorError(
                    _inspection_refusal(session_inspection(sql, database))
                ) from None
            raise

    def preflight(self, *, route, deadline=None) -> dict:
        """Redacted capability report of this binding for the reviewed route (bh-aprgo).

        Read-only: probes reads and its own privilege rows; never writes or commits."""
        from .hq_sql_capabilities import CapabilityProbeError, report

        connection, _deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                head = sql.head()
                return report(
                    sql,
                    database=self.settings["authority_writer"]["database"],
                    config_database=(self.settings.get("reader") or {}).get("database"),
                    head=head,
                    route=route,
                )
        except SqlOperatorError:
            raise
        except CapabilityProbeError as error:
            raise SqlOperatorError(str(error)) from None
        except Exception:
            raise SqlOperatorError("operator capability preflight unavailable") from None
        finally:
            connection.close()

    @staticmethod
    def _provisioned_table(cursor, principal: str, epoch: int) -> str:
        """The registry ``inbox_table`` for a new incarnation, chosen by what the operator
        provisioned (data is the switch, bh-owqdg): its signed inbox when one exists (legacy, or
        Φ3 dual-write beside session tables), else its session table when both session and
        evidence tables exist (session-only). Anything else is refused."""
        inbox = inbox_table(principal, epoch)
        session, evidence = session_table(principal, epoch), evidence_table(principal, epoch)
        present = runtime_statements(cursor).tables_present((inbox, session, evidence))
        if inbox in present:
            return inbox
        if {session, evidence} <= present:
            return session
        raise SqlOperatorError("preprovisioned frame inbox or session tables missing")

    def describe_release_route(
        self, principal, epoch, frame, *, target_route=None, incarnation=None, deadline=None
    ):
        """Report the actual new route, or inherit the incumbent's provisioning family.

        ``target_route="session"`` is the reviewed legacy-inbox -> session transition
        (bh-ct91o): an unprovisioned next epoch then reports the session family.

        ``incarnation`` (the current grant's authority, for ``release-upgrade check``) reports
        the principal REGISTERED for that incarnation (frame, holder, instance, epoch, key)
        instead of ``principal`` when exactly one registry row matches: after a frame rebind
        on the direct-SQL route (bh-hdx4c7) the grant derives another name than the one its
        account and tables were provisioned under."""
        connection, _deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                ambiguous = None
                if incarnation is not None:
                    registered = {
                        str(row[0])
                        for row in sql.routes_for_frame_at(sql.head(), frame)
                        if row[2] == incarnation["holder_identity"]
                        and row[3] == incarnation["instance_ref"]
                        and row[4] == epoch
                        and row[6] == incarnation["key_fingerprint"]
                    }
                    if len(registered) == 1:
                        principal = registered.pop()
                    elif len(registered) > 1:
                        # Ambiguous: keep the safe derived-principal fallback, but report it. Only a
                        # hand-edited registry reaches this; the shipped schema's UNIQUE
                        # incarnation key makes it unreachable.
                        ambiguous = sorted(registered)
                inbox = inbox_table(principal, epoch)
                session, evidence = (
                    session_table(principal, epoch),
                    evidence_table(principal, epoch),
                )
                present = sql.tables_present((inbox, session, evidence))
                incomplete = (
                    bool(present & {session, evidence}) and not {session, evidence} <= present
                )
                table = (
                    inbox
                    if inbox in present
                    else session
                    if present & {session, evidence}
                    else None
                )
                prior = sql.latest_route_for_frame(frame)
                incumbent = (
                    "session"
                    if prior and prior[2] == session_table(prior[0], prior[1])
                    else "inbox"
                )
                if table is None:
                    table = (
                        session if incumbent == "session" or target_route == "session" else inbox
                    )
                report = {
                    "incumbent_route": incumbent if prior else None,
                    "principal": principal,
                    "inbox_table": table,
                    "route": "session" if table == session else "inbox",
                    "session_table": session if table == session else None,
                    "evidence_table": evidence if table == session else None,
                    "provisioned": table in present and not incomplete,
                    "provisioning_incomplete": incomplete,
                }
                if ambiguous:
                    # Additive: present only when several registry rows matched the incarnation,
                    # so ``principal`` is the derived fallback, not a registered name.
                    report["ambiguous_registered_principals"] = ambiguous
                return report
        finally:
            connection.close()

    def provision_release_route(
        self, route, *, expected_revision, frame_address, password, deadline=None
    ):
        """Server-local, resumable provisioning; never publishes authority or receipts."""
        from .hq_sql_session_provision import resume_incarnation

        principal, _frame, _holder, _instance, epoch, _signer = route
        database = self.settings["authority_writer"]["database"]
        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                head = sql.head()
                if head != expected_revision:
                    raise SqlOperatorError(
                        "original authority revision changed before provisioning"
                    )
                self.authority.verified_state_at(sql, head, deadline=deadline, allow_expired=True)
                resume_incarnation(
                    sql,
                    principal,
                    epoch,
                    frame_address=frame_address,
                    password=password,
                    database=database,
                )
                account = f"'{principal}'@'{frame_address}'"
                # Read-only, database-wide (bh-aprgo): the frame's restore floor re-verifies
                # later provisioning commits with DOLT_DIFF_SUMMARY, which Dolt authorizes only
                # with SELECT on every table. The frame still writes only its own two rows.
                sql.grant_select_database(database, account)
                config_database = self.settings["reader"]["database"]
                for table in ("hq_config_meta", "hq_config_documents", "hq_config_publications"):
                    sql.grant_select(config_database, table, account)
                result = sql.head()
                self.authority.verified_state_at(sql, result, deadline=deadline, allow_expired=True)
                return result
        except (SqlOperatorError, ValueError):
            raise
        except Exception as error:
            from .hq_sql_capabilities import denied, provisioning

            if denied(error):
                try:
                    missing = provisioning(
                        sql, database, (self.settings.get("reader") or {}).get("database")
                    )
                except Exception:  # noqa: BLE001 - the denial is still the finding
                    missing = []
                named = "; ".join(str(item) for item in missing) or (
                    "a privilege the provisioning preflight does not check"
                )
                raise SqlOperatorError(
                    f"session provisioning denied ({named}); grant it to the server-local "
                    "binding (docs/HQ.md#runtime-sql-privileges) and resume with the same "
                    "reviewed plan through the CLI. Partial objects are kept for that resume; "
                    "the authority is unchanged"
                ) from None
            raise SqlOperatorError(
                "session provisioning unavailable; use a server-local operator binding with "
                "DDL, CREATE USER and GRANT privileges, then replan/resume through the CLI"
            ) from None
        finally:
            connection.close()

    def provision_release_catalog(self, *, deadline=None):
        """One-time, server-local, idempotent: create and commit the empty release catalog table
        (bh-vfrem). Runs on the ``authority_writer`` binding of a server-local administrative
        operator-settings file (the same one session provisioning needs). Returns
        ``{"created": bool, "head": <runtime head>}``; the authority is unchanged and both the
        original and the resulting heads must verify (the restore floor accepts the one-time
        creation commit)."""
        from .hq_sql_session_provision import provision_release_catalog

        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                before = sql.head()
                self.authority.verified_state_at(sql, before, deadline=deadline, allow_expired=True)
                created = provision_release_catalog(cursor)
                after = sql.head()
                self.authority.verified_state_at(sql, after, deadline=deadline, allow_expired=True)
                return {"created": created, "head": after}
        except (SqlOperatorError, ValueError):
            raise
        except Exception as error:
            from .hq_sql_capabilities import denied

            if denied(error):
                raise SqlOperatorError(
                    "release catalog provisioning denied; use the server-local binding with "
                    "CREATE and DOLT_ADD/DOLT_COMMIT (docs/HQ.md#runtime-sql-privileges)"
                ) from None
            raise SqlOperatorError("release catalog provisioning unavailable") from None
        finally:
            connection.close()

    def prune_inbox(self, frame: str, *, retention_s: float, dry_run=False, deadline=None):
        """Delete expired signed-mode heartbeat rows from a frame's inboxes (bh-ce886).

        Runs only with the operator's ``authority_writer`` credential, which the operator
        grants ``SELECT, DELETE`` on each inbox table. Frames gain no DELETE. Which rows go
        is decided by :func:`beadhive.hq_sql_inbox_retention.plan_prune`; an inbox whose
        incarnation is no longer in the signed authority is skipped, never emptied blind.
        """
        from .hq_sql_inbox_retention import plan_prune
        from .hq_sql_runtime import PrincipalBinding

        if not isinstance(frame, str) or not frame:
            raise SqlOperatorError("prune requires a frame identity")
        connection, deadline = self._open(deadline=deadline)
        try:
            with connection.cursor() as cursor:
                sql = runtime_statements(cursor)
                self._identity(sql)
                sql.begin()
                head = sql.head()
                state, _crossref, _policies = self.authority.verified_state_at(
                    sql, head, deadline=deadline, allow_expired=True
                )
                routes = [PrincipalBinding(*row) for row in sql.routes_for_frame_at(head, frame)]
                if not routes:
                    raise SqlOperatorError("frame has no provisioned inbox")
                records = [record for identity, record in guard.records(state) if identity == frame]
                now = self.clock()
                inboxes, complete = [], True
                for route in sorted(routes, key=lambda item: item.epoch):
                    if route.inbox_table == session_table(route.principal, route.epoch):
                        inboxes.append(
                            {
                                "inbox": route.inbox_table,
                                "epoch": route.epoch,
                                "skipped": "session-only incarnation",
                            }
                        )
                        continue
                    if not routed_to_inbox(route.inbox_table, route.principal, route.epoch):
                        raise SqlOperatorError("protected principal table routing invalid")
                    matching = [
                        record
                        for record in records
                        if record["authority"]["holder_identity"] == route.holder_identity
                        and record["authority"]["instance_ref"] == route.instance_ref
                        and record["authority"]["epoch"] == route.epoch
                        and record["authority"]["key_fingerprint"] == route.signer_fingerprint
                    ]
                    summary = {"inbox": route.inbox_table, "epoch": route.epoch}
                    if len(matching) != 1:
                        inboxes.append({**summary, "skipped": "incarnation not in authority"})
                        continue
                    plan = plan_prune(
                        sql.inbox_heartbeat_ids(route.inbox_table),
                        route,
                        matching[0]["public_key"],
                        now=now,
                        retention_s=retention_s,
                    )
                    deleted = 0
                    if not dry_run:
                        # Each batch commits on its own: a deadline stops between batches with
                        # the progress kept, so a large first backlog drains over reruns.
                        for start in range(0, len(plan.delete), PRUNE_BATCH):
                            if time.monotonic() >= deadline:
                                complete = False
                                break
                            batch = plan.delete[start : start + PRUNE_BATCH]
                            sql.delete_inbox_heartbeats(route.inbox_table, tuple(batch))
                            connection.commit()
                            deleted += len(batch)
                    if dry_run:
                        counts = {"would_delete": len(plan.delete), "retained": plan.retained}
                    else:
                        left = plan.retained + len(plan.delete) - deleted
                        counts = {"deleted": deleted, "retained": left}
                    inboxes.append(
                        {
                            **summary,
                            **counts,
                            "unparseable": plan.unparseable,
                            "newest_verified": plan.newest_verified,
                        }
                    )
                    if not complete:
                        break
            connection.rollback()
            return {
                "frame": frame,
                "dry_run": bool(dry_run),
                "complete": complete,
                "retention_s": retention_s,
                "inboxes": inboxes,
            }
        except SqlOperatorError:
            connection.rollback()
            raise
        except Exception:
            connection.rollback()
            raise SqlOperatorError("inbox prune unavailable") from None
        finally:
            connection.close()


#: The committed TTL bounds ``hq_liveness_policy`` accepts (1 s to 7 days); outside is refused.
_MAX_TTL_SECONDS = 7 * 24 * 3600


def _evidence_fresh(sql, age_us, *, head) -> bool:
    """Whether an evidence row is within the committed ``evidence_ttl_s``.

    ``age_us`` is the row's age by the HQ server's own clock, taken in the same read as the row
    (``TIMESTAMPDIFF(MICROSECOND, measured_at, UTC_TIMESTAMP(6))``, as the eligibility
    statement takes it), so an operator clock running behind cannot make a stale row fresh
    again (bh-uelcyl). The TTL is the operator's committed ``hq_liveness_policy`` row (``AS OF
    head`` when given); an absent, ambiguous or out-of-range policy, an unreadable age, or a
    stamp more than :data:`~beadhive.hq_sql_runtime.SIGNED_LIVENESS_SKEW_SECONDS` in the
    server's future is not fresh. The fake SQL adapter pins the server age in tests."""
    from .hq_sql_runtime import SIGNED_LIVENESS_SKEW_SECONDS

    if isinstance(age_us, bool):
        return False
    try:
        age = int(age_us)
    except (TypeError, ValueError):
        return False
    rows = list(sql.liveness_policy(at=head) or ())
    if len(rows) != 1:
        return False
    ttl = rows[0][1]
    if type(ttl) is not int or not 1 <= ttl <= _MAX_TTL_SECONDS:
        return False
    return -SIGNED_LIVENESS_SKEW_SECONDS * 1_000_000 <= age < ttl * 1_000_000


def _accepted_beat_release(sql, route, record) -> str | None:
    """The release of the newest accepted beat of one incarnation, or ``None``.

    hq-service accepts a service route's beats into ``hq_live_receipts`` and advances
    ``hq_live_floors`` in the same transaction. The beat counts only when it is the receipt on
    the floor (sequence, digest and first-seen), its envelope verifies against the grant's key
    with that digest and stored lease body, and its lease binds the exact committed
    incarnation: frame, holder, instance, epoch and key from the registry route, audience,
    config revision and beadyard from the grant (hq-service ``readHeartbeat`` + ``beatMatches``).
    Anything else is unknown, never an error: the receipt rows are not this reader's to trust.
    """
    authority = record["authority"]
    frame, holder, epoch = route.frame_id, route.holder_identity, route.epoch
    floor = sql.floor(frame, holder, epoch)
    if floor is None or floor[0] < 1 or floor[2] is None:
        return None
    for sequence, digest, first_seen, body, envelope_body, signer in (
        sql.latest_receipts(frame, holder, epoch) or ()
    ):
        if (sequence, digest) != (floor[0], floor[1]):
            continue
        if first_seen != floor[2]:
            return None
        try:
            if isinstance(envelope_body, (bytes, bytearray, memoryview)):
                envelope_body = bytes(envelope_body).decode()
            lease, verified_digest = verify_heartbeat(
                json.loads(envelope_body), granted_public_key=record["public_key"]
            )
        except (ValueError, TypeError, KeyError):
            return None
        if isinstance(body, str):
            body = body.encode()
        elif isinstance(body, (bytearray, memoryview)):
            body = bytes(body)
        if (
            verified_digest != digest
            or canonical(lease.model_dump(mode="json", exclude_none=True)) != body
            or signer != authority["key_fingerprint"]
            or lease.seq != sequence
            or lease.frame_id != frame
            or lease.holderIdentity != holder
            or lease.instance_ref != route.instance_ref
            or lease.epoch != epoch
            or lease.key_id != route.signer_fingerprint
            or lease.audience != authority["audience"]
            or lease.config_revision != authority["config_revision"]
            or lease.beadyard_id != authority.get("beadyard_id")
        ):
            return None
        release = lease.model_dump(mode="json").get("release")
        if isinstance(release, dict) and release.get("id"):
            return str(release["id"])
        return None
    return None


def _inspection_refusal(missing) -> str:
    named = "; ".join(str(item) for item in missing) or "a session inspection privilege"
    return (
        "this authority writer cannot inspect the provisioned session route ("
        + named
        + "). Run apply with the server-local administrative --operator-settings used for "
        "provision (docs/design/frame-release-upgrade-runbook.md), or grant the listed "
        "read capabilities; the authority is unchanged"
    )
