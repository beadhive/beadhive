"""Operator-authorized bounded emergency admission and visible structured audit."""

from __future__ import annotations

import copy
import math

from . import hq_authority_guard as guard


def audit(event, record, *, prefix=None, revision=None):
    import structlog

    grant = record["emergency"]
    structlog.get_logger(__name__).warning(
        "frame_emergency_admission",
        action=event,
        frame_id=record["authority"]["frame_id"],
        holder_identity=record["authority"]["holder_identity"],
        prefix=prefix or grant["prefix"],
        reason=grant["reason"],
        expires_at=grant["expires_at"],
        original_revision=grant["original_revision"],
        revision=revision,
    )


#: The identity fields a signed heartbeat receipt binds (:func:`_require_beat`), each mapped
#: to where a data-switched SQL frame's server-stamped session row binds it instead
#: (bh-r70zoy). The session row is an ``UPDATE`` stamped by the HQ server in its own runtime
#: database by the one account provisioned for the incarnation, so its identity is the
#: committed registry route that owns the table, read AS OF the same verified authority head
#: as the grant. A receipt field missing here has no session-row equivalent and is refused
#: by name (:func:`_require_session`), never skipped.
SESSION_ROW_EQUIVALENTS = {
    "frame_id": "registry route frame_id",
    "holderIdentity": "registry route holder_identity",
    "instance_ref": "registry route instance_ref",
    "beadyard_id": "signed registration beadyard_id",
    "key_id": "registry route signer_fingerprint",
    "epoch": "registry route and session row epoch",
    "audience": "session read at the grant's own authority head",
    "config_revision": "committed hive policies at that head",
}


def authorize(
    record,
    *,
    prefix,
    reason,
    duration,
    revision,
    now,
    registration,
    beat,
    execution_digest,
    session=None,
):
    """Caller verified signed registration/receipt and original revision/host/release CAS.

    The liveness evidence is the verified heartbeat receipt ``beat`` when there is one. A
    data-switched SQL frame has none: its ``session``
    (:class:`~beadhive.hq_sql_session.SessionEvidence`) is judged instead, binding the same
    identity (:data:`SESSION_ROW_EQUIVALENTS`), and must be fresh and carry a current
    measured release."""
    if (
        type(duration) not in (int, float)
        or not math.isfinite(duration)
        or not 0 < duration <= 1800
        or record["state"] not in {"pending", "active"}
        or record["cordoned"]
        or not record["desired"]["declared"]
        or registration is None
        or (beat is None and session is None)
    ):
        raise ValueError("emergency admission requires declared uncordoned live grant and evidence")
    authority, desired = record["authority"], record["desired"]
    if authority.get("beadyard_id") is None:
        raise ValueError("emergency admission requires canonical HQ binding")
    expiry = authority["candidate_expires_at"]
    if expiry is not None and now >= expiry:
        raise ValueError("emergency admission cannot revive expired candidate authority")
    _require_registration(registration, authority, desired)
    if beat is not None:
        _require_beat(beat, authority)
        running = beat.release.model_dump()
    else:
        running = _require_session(session, authority, revision)
    # The release the frame runs is its verified beat's measured release, as the eligibility
    # predicate ``release_matches`` reads it (on the session carrier: its evidence row's). The
    # registration's release is what the frame ran when it registered and is never refreshed,
    # so it is informational here (bh-4y946b).
    if running != desired["release"]:
        raise ValueError(
            "emergency admission release mismatch: the frame runs "
            f"{describe_release(running)} but its grant names "
            f"{describe_release(desired['release'])}"
        )
    record["state"] = "active"
    record["authority"]["candidate_expires_at"] = None
    record["emergency"] = {
        "domain": "beadhive/emergency-admission/v1",
        "prefix": prefix,
        "reason": reason,
        "issued_at": now,
        "expires_at": now + duration,
        "revoked_at": None,
        "authority": copy.deepcopy(authority),
        "release": copy.deepcopy(desired["release"]),
        "original_revision": revision,
        # Expiry/revocation never turns an emergency admission into normal admission.
        "review_required": True,
        "execution_digest": execution_digest,
    }
    guard.validate_emergency(record, now)


def describe_release(release):
    """``<id> (<digest>)`` for a ``{id, digest}`` release, for refusal messages."""
    if not isinstance(release, dict):
        return repr(release)
    return f"{release.get('id')} ({release.get('digest')})"


def _require_registration(registration, authority, desired):
    """The signed registration names exactly the granted incarnation and its capabilities.

    Every identity field is compared; the refusal names the first that differs."""
    expected = {
        "frame_id": authority["frame_id"],
        "host_id": authority["holder_identity"],
        "instance_ref": authority["instance_ref"],
        "beadyard_id": authority["beadyard_id"],
    }
    for field, value in expected.items():
        if getattr(registration, field) != value:
            raise ValueError(f"emergency admission identity mismatch: registration {field}")
    if (
        registration.capabilities is None
        or registration.capabilities.model_dump() != desired["caps"]
    ):
        raise ValueError("emergency admission capabilities mismatch: registration capabilities")


def _beat_identity(authority):
    """What a verified heartbeat receipt must carry, field by field."""
    return {
        "frame_id": authority["frame_id"],
        "holderIdentity": authority["holder_identity"],
        "instance_ref": authority["instance_ref"],
        "beadyard_id": authority["beadyard_id"],
        "key_id": authority["key_fingerprint"],
        "epoch": authority["epoch"],
        "audience": authority["audience"],
        "config_revision": authority["config_revision"],
    }


def _require_beat(beat, authority):
    """The verified beat names exactly the granted incarnation; the refusal names the field."""
    for field, value in _beat_identity(authority).items():
        if getattr(beat, field) != value:
            raise ValueError(f"emergency admission identity mismatch: heartbeat {field}")


def _require_session(session, authority, revision):
    """Judge a session-row frame's liveness; return the release its evidence row measured.

    Binds every identity field a receipt binds (:data:`SESSION_ROW_EQUIVALENTS`; the
    beadyard through the signed registration, already compared), then requires the session
    row fresh by the HQ server's clock and committed TTL, and the evidence row for the
    grant's epoch, measured and fresh. Conformance stays waived, as on the receipt path."""
    missing = [field for field in _beat_identity(authority) if field not in SESSION_ROW_EQUIVALENTS]
    if missing:
        raise ValueError(
            "emergency admission identity unbound: the session row has no equivalent of the "
            f"heartbeat's {missing[0]}"
        )
    route = {
        "frame_id": authority["frame_id"],
        "holder_identity": authority["holder_identity"],
        "instance_ref": authority["instance_ref"],
        "signer_fingerprint": authority["key_fingerprint"],
        "epoch": authority["epoch"],
    }
    for field, value in route.items():
        if getattr(session, field) != value:
            raise ValueError(f"emergency admission identity mismatch: session route {field}")
    observation = session.observation
    if observation.session_epoch_matches is not True:
        raise ValueError("emergency admission identity mismatch: session row epoch")
    if session.authority_head != revision:
        raise ValueError(
            "emergency admission identity mismatch: session audience (read at another "
            "authority head)"
        )
    if authority["config_revision"] not in session.config_revisions:
        raise ValueError(
            "emergency admission identity mismatch: session config_revision (no committed "
            "hive policy binds the grant's)"
        )
    if observation.fresh is not True:
        raise ValueError(
            f"emergency admission requires a fresh session row: it is {observation.status} "
            f"(renewed {observation.renewed_at or 'never'}, age {observation.age_seconds} s, "
            f"ttl {observation.session_ttl_s} s)"
        )
    if observation.evidence_epoch_matches is not True:
        raise ValueError("emergency admission identity mismatch: session evidence epoch")
    if not observation.measured_at or observation.evidence_status == "unmeasured":
        raise ValueError("emergency admission requires a measured release: evidence unmeasured")
    age = observation.evidence_age_seconds
    if age is None or not age < observation.evidence_ttl_s:
        raise ValueError(
            "emergency admission requires a current measured release: evidence measured "
            f"{observation.measured_at}, age {age} s, ttl {observation.evidence_ttl_s} s"
        )
    return dict(observation.evidence_release)


def revoke(record, now):
    if "emergency" not in record or record["state"] not in {"pending", "active"}:
        raise ValueError("no revocable emergency admission")
    record["emergency"]["revoked_at"] = now
    # Admission remains review-required; ordinary admit performs the full evidence checks.


def status(record, now):
    grant = record.get("emergency")
    if grant is None:
        return None
    return {
        **grant,
        "status": "revoked"
        if grant["revoked_at"] is not None
        else "expired"
        if now >= grant["expires_at"]
        else "active",
    }


def cap_lease(record, prefix, lease, now):
    """Client convenience only; the trusted receiver independently enforces the cap."""
    from dataclasses import replace

    from .host_lease_contracts import _parse_stamp, now_stamp

    if guard.emergency_review_required(record):
        if not locally_active(record, prefix, now):
            raise ValueError("emergency authorization expired/revoked or out of scope")
        return replace(
            lease,
            expires_at=now_stamp(
                min(_parse_stamp(lease.expires_at), record["emergency"]["expires_at"])
            ),
        )
    return lease


def locally_active(record, prefix, now):
    """All local emergency use requires freshly measured executing package bytes."""
    if not guard.emergency_active(record, prefix, now):
        return False
    try:
        from . import release_measurement

        matched = (
            release_measurement.installed_release()["digest"]
            == record["emergency"]["execution_digest"]
        )
        if matched:
            audit("local-use-attempt", record, prefix=prefix)
        return matched
    except (ImportError, OSError, ValueError, RuntimeError, KeyError):
        return False
