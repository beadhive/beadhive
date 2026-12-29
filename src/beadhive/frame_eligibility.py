"""Frame intake policy and protected HQ composition; legacy hosts retain their lease policy."""

from __future__ import annotations

import importlib
import math
import os
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from . import hosts
from .host_heartbeat_core import VerifiedObservation
from .hq_authority_enforce import AuthorityEnforcementError, content_waived
from .hq_authority_enforce import enforced as authority_enforced
from .hq_sql_transport import hq_unreachable


class EligibilityError(ValueError):
    """A frame cannot accept new work under the selected authority."""


class LeaseHeldElsewhere(EligibilityError):
    """:func:`require_intake`'s lease half refused: the frame is eligible, but another frame holds
    the hive lease (:func:`held_elsewhere`). The ``open`` write policy under
    ``work.integration.mode: shared`` waives exactly this refusal
    (:func:`beadhive.guard.require_capability`, bh-ktyvw6). No lease at all, or a released one,
    refuses with the plain :class:`EligibilityError`: nothing waives it."""


def held_elsewhere(lease, identity) -> bool:
    """Whether `lease` exists and names a holder other than `identity`: the one lease refusal
    ``open`` + ``work.integration.mode: shared`` waives (bh-ktyvw6). ``False`` for no lease at
    all, for a released (tombstone) lease, and for a lease that names no holder at all, which
    stay refused everywhere."""
    holder = getattr(lease, "host_id", None) if lease is not None else None
    return bool(holder) and not lease.held_by(identity)


# Transitional operator escape while the heartbeat/receiver model is removed (bh-qlgmm):
# ``advisory`` keeps publishing and verifying heartbeats but stops a stale or missing beat
# from fencing the frame. Every other eligibility predicate still fails closed.
HEARTBEAT_ENV = "BH_FRAME_HEARTBEAT"
HEARTBEAT_MODES = ("required", "advisory")


#: Logged (never raised) when ``BH_FRAME_HEARTBEAT`` is set on a frame whose data has switched
#: it onto server-stamped session rows (bh-owqdg): the escape no longer applies there.
HEARTBEAT_IGNORED = "ignored: session liveness"


def session_carrier(observation) -> bool:
    """Whether an observation is the data-switched session-row carrier (bh-owqdg)."""
    return getattr(observation, "carrier", "") == "session"


def heartbeat_mode() -> str:
    raw = os.environ.get(HEARTBEAT_ENV, "required").strip() or "required"
    if raw not in HEARTBEAT_MODES:
        raise EligibilityError(
            f"{HEARTBEAT_ENV} must be 'required' or 'advisory' (got {raw[:32]!r})"
        )
    return raw


#: The write capabilities that keep every frame-eligibility predicate when no trust profile is
#: learned (the default ``verified``): ``claim``, as on main (bh-sfp9o.6). The resolved profile
#: supplies its own set (:meth:`beadhive.trust_profiles.ResolvedProfile.full_intake`).
FULL_INTAKE_DEFAULT: frozenset[str] = frozenset({"claim"})


@dataclass(frozen=True)
class EligibilityFacts:
    observation: VerifiedObservation
    desired: dict
    dispatch_enabled: bool = True
    available: bool = True
    at: float | None = None
    heartbeat_advisory: bool = False
    # BH_HQ_AUTHORITY_ENFORCE=false (UNSUPPORTED, dev-only, bh-6pqul): authority-derived
    # predicates are satisfied-with-warning; identity and heartbeat predicates are not.
    authority_waived: bool = False
    # The fleet trust profile's capability ceiling (trust-profiles ADR section 2, bh-bc2rj):
    # capabilities removed from the frame's role-set union. ``None`` removes nothing.
    ceiling: object = None
    # Capabilities the profile grants regardless of roles (``open``: ``admin`` with HQ write
    # access), applied before the ceiling.
    grants: frozenset[str] = frozenset()
    # Extra frame predicates per capability (``attested``: ``author`` needs a fresh heartbeat).
    capability_adds: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Write capabilities that keep every predicate under the profile (main's full checks).
    # The default (no profile, ``verified``) keeps ``claim`` there; ``open`` and ``trusted``
    # narrow it (bh-sfp9o.6, ADR section 10 rollout step 1).
    full_intake: frozenset[str] = FULL_INTAKE_DEFAULT
    # The admission rule's attestation (bh-sfp9o.4): fresh authenticated heartbeats a grant
    # needs before ``admitted_active`` holds (``attested``: three; else none), and the streak
    # the observed beat carries (:func:`beadhive.hq_admission.attested_beats`).
    attestation_required: int = 0
    attested_beats: int = 0

    @property
    def attested(self) -> bool:
        return self.attested_beats >= self.attestation_required


def _admitted_active(desired: dict, facts: EligibilityFacts) -> bool:
    """``admitted_active``: the record is declared and ACTIVE and, under ``attested``, its grant
    has counted its fresh authenticated heartbeats."""
    return desired.get("state") == "active" and desired.get("declared") is True and facts.attested


# Predicates whose failure ``BH_HQ_AUTHORITY_ENFORCE=false`` waives. Each is either wholly
# authority-derived or is re-evaluated below with only its authority-derived conjunct dropped.
AUTHORITY_PREDICATES = (
    "authority_available",
    "admitted_active",
    "not_cordoned",
    "reviewed_admission_or_emergency",
    "current_frame_incarnation",
    "beadyard_binding",
    "release_matches",
    "conformance_pass",
    "capabilities_match_admission",
)


@dataclass(frozen=True)
class EligibilityDecision:
    predicates: tuple[tuple[str, bool], ...]
    waived: tuple[str, ...] = ()
    enforcement_disabled: bool = False
    # The admitted session/evidence stamps on a data-switched frame (bh-owqdg); recorded in the
    # claim record at claim time. Empty on every other carrier. Not part of ``as_dict``.
    admission: tuple[tuple[str, object], ...] = ()
    # The frame's effective capability set (role-set union, then ceiling; bh-t1xwp). When set,
    # :meth:`for_capability` decides ``executor_role`` as membership of the asked capability.
    # ``None`` on a decision built without a frame role set. Not part of ``as_dict``.
    granted: frozenset[str] | None = None
    # The trust profile's extra predicates per capability (bh-bc2rj), consulted by
    # :meth:`for_capability`. Not part of ``as_dict``.
    capability_adds: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Capabilities :meth:`for_capability` does not narrow: they keep the full decision, as
    # main decides every write (bh-sfp9o.6). Not part of ``as_dict``.
    full_intake: frozenset[str] = FULL_INTAKE_DEFAULT

    @property
    def allowed(self):
        return all(value for _, value in self.predicates)

    @property
    def reason(self):
        return ", ".join(name for name, value in self.predicates if not value) or "eligible"

    def as_dict(self):
        payload = {
            "eligible": self.allowed,
            "predicates": dict(self.predicates),
            "reason": self.reason,
        }
        if self.enforcement_disabled:
            payload["enforcement"] = "disabled"
            payload["waived"] = list(self.waived)
        return payload

    def for_capability(self, capability: str | None) -> EligibilityDecision:
        """This decision narrowed to the predicates `capability` consults (bh-b3ebg).

        ``None`` keeps every predicate (full intake). Only the fourteen known frame predicates
        a capability does not consult are dropped; any other predicate in the decision (a
        lease-holder check, an adapter's refusal) is kept, and a short-circuit decision that
        did not evaluate all fourteen (authority unavailable, a foreign beadyard pin) is
        returned whole, so narrowing can never turn a refusal into an allow.

        The one predicate narrowing re-decides is ``executor_role``: with the frame's effective
        capability set recorded (:attr:`granted`, bh-t1xwp) it becomes "`capability` is in the
        set", so a ``planner`` that cannot ``execute`` still holds ``author``, and an
        ``operator`` holds ``author`` but not ``claim``.

        A capability in :attr:`full_intake` consults every predicate, main's full checks, with
        only ``executor_role`` re-decided as above (for every real role bundle that is main's
        answer: a role holding ``claim`` holds ``execute``). With no trust profile
        (``verified``) that is ``claim``; ``author`` is narrowed under every profile (ADR
        section 10, rollout step 1), and ``claim`` only where the profile lets it go on without
        fresh execution state (``open``, ``trusted``)."""
        if capability is None:
            return self
        from . import capabilities

        known = set(capabilities.FRAME_PREDICATES)
        consulted = (
            known
            if capability in self.full_intake
            else set(capabilities.frame_predicates(capability, adds=self.capability_adds))
        )
        if not known <= {name for name, _ in self.predicates}:
            return self
        keep = tuple(
            (
                name,
                capability in self.granted
                if name == ROLE_PREDICATE and self.granted is not None
                else value,
            )
            for name, value in self.predicates
            if name not in known or name in consulted
        )
        return EligibilityDecision(
            keep,
            tuple(name for name in self.waived if name not in known or name in consulted),
            self.enforcement_disabled,
            self.admission,
            self.granted,
            self.capability_adds,
            self.full_intake,
        )


#: The role predicate: set membership of the asked capability in the frame's effective set.
ROLE_PREDICATE = "executor_role"


def granted_capabilities(frame, facts: EligibilityFacts) -> frozenset[str]:
    """`frame`'s effective capability set: its role-set union, then the profile's ceiling
    (trust-profiles ADR section 1, bh-t1xwp)."""
    from . import host_roles

    ceiling = facts.ceiling if facts.ceiling is not None else host_roles.NO_CEILING
    roles = getattr(frame, "roles", None) or frame.role
    effective = host_roles.effective_capabilities(roles, host_roles.NO_CEILING) | facts.grants
    return effective - frozenset(ceiling(effective))


def _role_holds(granted: frozenset[str]) -> bool:
    """``executor_role`` for full intake, which asks for ``execute``; a narrowed decision
    re-asks for its own capability (:meth:`EligibilityDecision.for_capability`). A legacy
    ``viewer`` holds nothing, ``executor`` / ``transient`` hold ``execute``: the pre-bh-t1xwp
    answer."""
    from .capabilities import EXECUTE

    return EXECUTE in granted


def _waive_authority(frame, facts, caps, predicates):
    """Re-evaluate authority-derived predicates without their desired/authority conjuncts.

    Only used when ``BH_HQ_AUTHORITY_ENFORCE=false``. Identity comparisons between the frame
    manifest and its own signed lease are kept; comparisons against the operator's desired
    state, grant or policy are dropped. Returns the relaxed predicates and the waived names.
    On the session carrier the frame-side facts are the evidence row's own values.
    """
    beat = facts.observation
    lease = beat.lease
    if session_carrier(beat):
        relaxed_session = {
            "current_frame_incarnation": beat.session_epoch_matches,
            "beadyard_binding": True,
            "release_matches": frame.release is not None
            and (
                # Waived mode drops the policy conjunct as it drops the desired-release one.
                "release_policy" in facts.desired
                or beat.evidence_release.get("digest") == frame.release.model_dump().get("digest")
            ),
            "conformance_pass": beat.evidence_status == "conformant",
        }
    relaxed = {
        "authority_available": True,
        "admitted_active": True,
        "not_cordoned": True,
        "reviewed_admission_or_emergency": True,
        "current_frame_incarnation": lease is not None
        and lease.frame_id == frame.frame_id
        and lease.holderIdentity == frame.host_id
        and lease.instance_ref == frame.instance_ref,
        "beadyard_binding": lease is not None and frame.beadyard_id == lease.beadyard_id,
        "release_matches": lease is not None
        and frame.release is not None
        and (
            "release_policy" in facts.desired
            or lease.release.model_dump() == frame.release.model_dump()
        ),
        "conformance_pass": lease is not None
        and lease.conformance.status == "conformant"
        and all(check.status != "fail" for check in lease.conformance.checks),
        "capabilities_match_admission": bool(caps),
    }
    if session_carrier(beat):
        relaxed.update(relaxed_session)
    result, waived = [], []
    for name, value in predicates:
        if not value and name in AUTHORITY_PREDICATES and relaxed[name]:
            value = True
            waived.append(name)
        result.append((name, value))
    if waived:
        from .hq_authority_enforce import ENFORCE_ENV

        print(
            f"⚠ {ENFORCE_ENV}=false: frame {frame.frame_id} authority predicates waived "
            f"({', '.join(waived)}) — UNSUPPORTED, not enforced",
            file=sys.stderr,
        )
    return tuple(result), tuple(waived)


def _local_only_owner(hive, frame) -> bool:
    """A local-only hive (bh-sj2bf) may be leased or claimed only by its owning host."""
    from . import registry

    return not registry.local_only_blocks(hive if isinstance(hive, dict) else {}, frame.host_id)


def _hive_compatible(hive, caps) -> bool:
    requires = hive.get("requires", {}) if isinstance(hive, dict) else None
    compatible = isinstance(requires, dict)
    if compatible:
        for key, value in requires.items():
            if key == "harnesses":
                match = (
                    isinstance(value, list)
                    and all(isinstance(item, str) for item in value)
                    and all(item in caps.get("harnesses", []) for item in value)
                )
            elif key == "harness":
                match = isinstance(value, str) and value in caps.get("harnesses", [])
            elif key == "max_sessions":
                match = type(value) is int and value > 0 and caps.get(key, 0) >= value
            else:
                match = (
                    key in {"isolation", "trust_zone", "arch"}
                    and type(value) is str
                    and caps.get(key) == value
                )
            compatible = compatible and match
    return compatible


def _eligible_session(frame, hive, facts) -> EligibilityDecision:
    """Candidate eligibility on the data-switched session carrier (bh-owqdg, ADR §5).

    ``authenticated_fresh_heartbeat``, ``conformance_pass`` and ``release_matches`` come from
    the one eligibility statement (server clock, operator TTLs). The frame-side conjuncts the
    statement cannot see — the committed manifest's identity and release — are ANDed here.
    ``BH_FRAME_HEARTBEAT`` is never consulted: a stale session is not waivable.
    """
    from . import hq_authority_guard as guard
    from .frame_emergency import audit, locally_active

    beat, desired = facts.observation, facts.desired
    authority = desired.get("authority", {})
    caps = frame.capabilities.model_dump() if frame.capabilities else {}
    record = {
        "desired": desired,
        "authority": authority,
        "state": desired.get("state"),
        "cordoned": desired.get("cordoned"),
    }
    if "emergency" in desired:
        record["emergency"] = desired["emergency"]
    emergency = locally_active(
        record, hive.get("prefix"), facts.at if facts.at is not None else time.time()
    )
    # The emergency path still needs an authenticated, current-incarnation session row.
    trusted_emergency = bool(
        emergency and facts.available and beat.session_epoch_matches and not beat.candidate
    )
    if trusted_emergency:
        audit("eligibility-use-attempt", record, prefix=hive.get("prefix"))
    release = frame.release.model_dump() if frame.release is not None else None
    granted = granted_capabilities(frame, facts)
    decision = EligibilityDecision(
        (
            ("authority_available", facts.available),
            ("admitted_active", _admitted_active(desired, facts)),
            ("not_cordoned", desired.get("cordoned") is False),
            (
                "reviewed_admission_or_emergency",
                not guard.emergency_review_required(record) or trusted_emergency,
            ),
            (
                "current_frame_incarnation",
                beat.session_epoch_matches
                and not beat.candidate
                and authority.get("frame_id", frame.frame_id) == frame.frame_id
                and authority.get("holder_identity") == frame.host_id
                and authority.get("instance_ref") == frame.instance_ref,
            ),
            (
                "beadyard_binding",
                frame.beadyard_id == authority.get("beadyard_id"),
            ),
            (
                "authenticated_fresh_heartbeat",
                bool(beat.authenticated_fresh_heartbeat or trusted_emergency),
            ),
            (
                "release_matches",
                bool(beat.release_matches)
                and release is not None
                and _manifest_release_ok(release, desired, beat),
            ),
            ("conformance_pass", bool(trusted_emergency or beat.conformance_pass)),
            ("capabilities_match_admission", bool(caps) and caps == desired.get("caps")),
            ("hive_requirements", _hive_compatible(hive, caps)),
            ("local_only_owner", _local_only_owner(hive, frame)),
            (ROLE_PREDICATE, _role_holds(granted)),
            (
                "available_capacity",
                type(caps.get("max_sessions")) is int and caps["max_sessions"] > 0,
            ),
            ("dispatch_enabled", facts.dispatch_enabled is True),
        ),
        admission=tuple(sorted(beat.stamps().items())),
        granted=granted,
        capability_adds=facts.capability_adds,
        full_intake=facts.full_intake,
    )
    if not facts.authority_waived:
        return decision
    predicates, waived_authority = _waive_authority(frame, facts, caps, decision.predicates)
    return EligibilityDecision(
        predicates,
        waived_authority,
        enforcement_disabled=True,
        admission=decision.admission,
        granted=granted,
        capability_adds=facts.capability_adds,
        full_intake=facts.full_intake,
    )


def _manifest_release_ok(release, desired, beat) -> bool:
    """Session carrier: the manifest release is the grant's reference exactly (an exact pin), or,
    under a ``release_policy``, either that reference or itself admitted (ADR section 4)."""
    if release == desired.get("release"):
        return True
    if "release_policy" not in desired:
        return False
    from .release_policy import admits

    return admits(release, desired, getattr(beat, "manifest_release_catalog_row", None))


def _signed_release_matches(lease, frame, desired, beat) -> bool:
    """The beat's, the manifest's and the grant's release agree (an exact pin), or, under a
    ``release_policy``, both the beat's and the manifest's release are admitted (ADR section 4)."""
    if lease is None or frame.release is None:
        return False
    if "release_policy" not in desired:
        return lease.release.model_dump() == frame.release.model_dump() == desired.get("release")
    from .release_policy import admits

    row = getattr(beat, "release_catalog_row", None)
    return admits(lease.release.model_dump(), desired, row) and (
        frame.release.model_dump() == desired.get("release")
        or admits(frame.release.model_dump(), desired, row)
    )


def eligible(frame: hosts.HostManifest, hive: dict, facts: EligibilityFacts) -> EligibilityDecision:
    """Candidate eligibility, independent of current hive-primary lease ownership.

    Heartbeat TTL is exclusive, matching the authenticated observer's existing boundary.
    Desired state comes from protected HQ, never the mutable inventory's lifecycle fields.
    """
    beat, desired = facts.observation, facts.desired
    if session_carrier(beat):
        return _eligible_session(frame, hive, facts)
    lease = beat.lease
    age = beat.age_seconds
    caps = frame.capabilities.model_dump() if frame.capabilities else {}
    compatible = _hive_compatible(hive, caps)
    granted = granted_capabilities(frame, facts)
    fresh = (
        beat.verified
        and beat.fresh
        and not beat.candidate
        and lease is not None
        and type(age) in (int, float)
        and math.isfinite(age)
        and 0 <= age < lease.leaseDurationSeconds
    )
    from . import hq_authority_guard as guard

    record = {
        "desired": desired,
        "authority": desired.get("authority", {}),
        "state": desired.get("state"),
        "cordoned": desired.get("cordoned"),
    }
    if "emergency" in desired:
        record["emergency"] = desired["emergency"]
    from .frame_emergency import locally_active

    emergency = locally_active(
        record, hive.get("prefix"), facts.at if facts.at is not None else time.time()
    )
    trusted_emergency = (
        emergency
        and facts.available
        and beat.verified
        and lease is not None
        and not beat.candidate
        and type(age) in (int, float)
        and math.isfinite(age)
        and age >= 0
        and lease.key_id == record["authority"].get("key_fingerprint")
        and lease.epoch == record["authority"].get("epoch")
        and lease.audience == record["authority"].get("audience")
        and lease.config_revision == record["authority"].get("config_revision")
    )
    waived = not fresh and not trusted_emergency and facts.heartbeat_advisory
    if waived:
        print(
            f"⚠ {HEARTBEAT_ENV}=advisory: frame {frame.frame_id} heartbeat is not fresh "
            f"(status {beat.status!r}, age {age!r}s) — waived, not fenced",
            file=sys.stderr,
        )
    if trusted_emergency:
        from .frame_emergency import audit

        audit("eligibility-use-attempt", record, prefix=hive.get("prefix"))
    decision = EligibilityDecision(
        (
            ("authority_available", facts.available),
            ("admitted_active", _admitted_active(desired, facts)),
            ("not_cordoned", desired.get("cordoned") is False),
            (
                "reviewed_admission_or_emergency",
                not guard.emergency_review_required(record) or bool(trusted_emergency),
            ),
            (
                "current_frame_incarnation",
                lease is not None
                and lease.frame_id == frame.frame_id
                and lease.holderIdentity == frame.host_id
                and lease.instance_ref == frame.instance_ref
                and desired.get("authority", {}).get("holder_identity") == frame.host_id
                and desired.get("authority", {}).get("instance_ref") == frame.instance_ref,
            ),
            (
                "beadyard_binding",
                lease is not None
                and frame.beadyard_id
                == lease.beadyard_id
                == desired.get("authority", {}).get("beadyard_id"),
            ),
            ("authenticated_fresh_heartbeat", bool(fresh or trusted_emergency or waived)),
            ("release_matches", _signed_release_matches(lease, frame, desired, beat)),
            (
                "conformance_pass",
                bool(trusted_emergency)
                or lease is not None
                and lease.conformance.status == "conformant"
                and lease.conformance.profile == desired.get("profile")
                and all(check.status != "fail" for check in lease.conformance.checks),
            ),
            ("capabilities_match_admission", bool(caps) and caps == desired.get("caps")),
            ("hive_requirements", compatible),
            ("local_only_owner", _local_only_owner(hive, frame)),
            (ROLE_PREDICATE, _role_holds(granted)),
            (
                "available_capacity",
                type(caps.get("max_sessions")) is int and caps["max_sessions"] > 0,
            ),
            ("dispatch_enabled", facts.dispatch_enabled is True),
        ),
        granted=granted,
        capability_adds=facts.capability_adds,
        full_intake=facts.full_intake,
    )
    if not facts.authority_waived:
        return decision
    predicates, waived_authority = _waive_authority(frame, facts, caps, decision.predicates)
    return EligibilityDecision(
        predicates,
        waived_authority,
        enforcement_disabled=True,
        granted=granted,
        capability_adds=facts.capability_adds,
        full_intake=facts.full_intake,
    )


def _heartbeat_advisory(observation, frame) -> bool:
    """``BH_FRAME_HEARTBEAT=advisory`` — except on a data-switched frame, where the variable is a
    logged no-op (bh-owqdg): session rows are renewed independently of measurement."""
    if session_carrier(observation):
        if os.environ.get(HEARTBEAT_ENV, "").strip():
            message = (
                f"{HEARTBEAT_ENV} {HEARTBEAT_IGNORED} "
                f"(frame {getattr(frame, 'frame_id', '')} renews a server-stamped session row)"
            )
            print(f"⚠ {message}", file=sys.stderr)
        return False
    return heartbeat_mode() == "advisory"


def load_facts(frame, *, hq_dir, cfg=None, at=None, prefix=None):
    """Read through the selected provider, rejecting a changed policy around observation.

    `prefix` (optional) names the hive, so a data-switched SQL read also reports whether
    placement names this frame (``current_hive_lease_holder``, recorded with the claim).

    Only a failed eligibility read is ``authority-unavailable``. A failed read of the hive's
    lease row alone fails just ``current_hive_lease_holder`` (closed) on the plane's
    observation, never every authority predicate (bh-5i27m)."""
    from . import config
    from .hq_control_plane import control_plane

    settings = cfg if cfg is not None else config.load_host()
    enabled = settings.get("host", {}).get("dispatch", {}).get("enabled", True)
    # Parsed before any read: an invalid value errors rather than silently enforcing. Trusted
    # mode (bh-mk97e) verifies less in the read itself but waives no predicate: only the
    # deprecated BH_HQ_AUTHORITY_ENFORCE=false keeps the 0.23 content waiver.
    waived = content_waived()
    if at is not None and (type(at) not in (int, float) or not math.isfinite(at)):
        return EligibilityFacts(VerifiedObservation("invalid-clock"), {}, enabled, False)
    try:
        plane = control_plane(hq_dir)
        if prefix is not None and getattr(plane, "session_liveness_reader", False) is True:
            _revision, desired, observation = plane.read_eligibility(frame, now=at, prefix=prefix)
        else:
            _revision, desired, observation = plane.read_eligibility(frame, now=at)
        # Resolved after the read: the read is what learns the fleet's trust profile.
        return EligibilityFacts(
            observation,
            desired,
            enabled,
            True,
            at,
            _heartbeat_advisory(observation, frame),
            waived,
            **_profile_facts(settings, observation=observation),
        )
    except AuthorityEnforcementError:
        raise
    except (ValueError, OSError, RuntimeError) as exc:
        _note_read_failure(exc)
        return EligibilityFacts(
            VerifiedObservation("authority-unavailable"),
            {},
            enabled,
            False,
            authority_waived=waived,
            **_profile_facts(settings),
        )


def _profile_facts(settings, *, observation=None) -> dict:
    """The fleet trust profile's ceiling, grants and per-capability predicates for
    :class:`EligibilityFacts` (trust-profiles ADR section 2, bh-bc2rj), and, under an admission
    rule that attests (``attested``), the fresh-heartbeat streak this read's observation carries
    (bh-sfp9o.4; stateless, :func:`beadhive.hq_admission.attested_beats`)."""
    from . import hq_admission, hq_authority_enforce, hq_trust_profile, trust_profiles

    try:
        profile = hq_authority_enforce.trust_profile(settings)
    except Exception:  # noqa: BLE001 - any doubt resolves the default profile's policy
        profile = trust_profiles.resolve(None)
    policy = hq_trust_profile.capability_policy(profile, settings)
    required = hq_admission.rule(profile).attestation_beats
    if not required:
        return policy
    count = hq_admission.attested_beats(observation) if observation is not None else 0
    return {**policy, "attestation_required": required, "attested_beats": count}


_READ_FAILURES: ContextVar[list | None] = ContextVar("bh_eligibility_read_failures", default=None)


@contextmanager
def read_failures():
    """Collect the errors an eligibility decision inside this block turned into
    ``authority_available: False``, for a caller that must tell an unreachable HQ from a
    refusing one (bh-mmmplz). The decision itself is unchanged. A block inside another
    hands its errors on to the outer one."""
    outer = _READ_FAILURES.get()
    found: list[BaseException] = []
    token = _READ_FAILURES.set(found)
    try:
        yield found
    finally:
        _READ_FAILURES.reset(token)
        if outer is not None:
            outer.extend(found)


def _note_read_failure(exc: BaseException) -> None:
    found = _READ_FAILURES.get()
    if found is not None:
        found.append(exc)


def _cached_standing_refusal(host_cfg, identity: str) -> str:
    """The frame predicate this host's elected-tenure cache already records as refused for
    this frame, or ``""``."""
    from . import capabilities, hq_tenure_cache

    # The cached predicates that are about this frame itself, not about one hive.
    standing = set(capabilities.frame_predicates(capabilities.AUTHOR))
    standing -= {"authority_available", "local_only_owner"}
    record = hq_tenure_cache._current(hq_tenure_cache.load(), host_cfg)
    for hive in (record.hives if record is not None else {}).values():
        if hive.host_id == identity:
            for name, held in hive.capabilities.get(capabilities.AUTHOR, ()):
                if name in standing and not held:
                    return name
    return ""


def outage_refusal(capability: str, identity: str) -> tuple[str, str]:
    """With HQ unreachable, the trust profile's own lapse rule, as ``(refusal, warning)``:
    why `capability` does not continue, or the warning to print when it continues after tenure
    lapses."""
    from . import config, hq_authority_enforce, hq_tenure_cache

    host_cfg = config.load_host()
    refused = _cached_standing_refusal(host_cfg, identity)
    if refused:
        return f"HQ is unreachable and this frame's last known standing refused {refused}", ""
    profile = hq_authority_enforce.trust_profile(host_cfg)
    policy = hq_tenure_cache.current_policy(host_cfg, profile=profile)
    if not policy.allows_offline(capability, lapsed=True):
        return f"HQ is unreachable, and `{capability}` stops there under {profile.name}", ""
    return "", (
        f"⚠ HQ is unreachable: writing without this frame's standing ({profile.name} profile)."
    )


def decision_for(host_id, hive=None, *, hq_dir=None, cfg=None, at=None):
    """None denotes an unbound legacy host; a declared binding always fails closed."""
    from . import config
    from .hq_control_plane import control_plane

    try:
        bootstrap = config.load_host()
    except FileNotFoundError:
        # Historical raw lease recovery has no host config. A declared frame manifest below
        # still enters protected authority checks; malformed/unreadable config never falls back.
        bootstrap = {}
        missing_host_config = True
    else:
        missing_host_config = False
    settings = cfg if cfg is not None else bootstrap
    root = Path(hq_dir) if hq_dir is not None else config.hq_dir()
    binding = bootstrap.get("hq", {})
    # Configuration storage alone does not enroll a legacy executor as a frame.
    enrolled = bool(bootstrap.get("host", {}).get("frame_id"))
    if anchor := binding.get("authority_anchor"):
        try:
            # Operator/observer bootstrap access does not enroll an executor.
            from .hq_control_plane import verified_anchor_role

            role = verified_anchor_role(root, anchor)
            enrolled = enrolled or role not in {"operator", "observer"}
        except (OSError, ValueError, AttributeError):
            enrolled = True
    plane = None
    try:
        # Raw legacy recovery can have a Git manifest before host config exists.
        # Once HOST exists, selecting the plane must succeed before absence can
        # count as a legacy host.
        if not missing_host_config:
            plane = control_plane(root)
        frame = hosts.load(root, host_id) if plane is None else plane.load_host_manifest(host_id)
    except FileNotFoundError as exc:
        if plane is not None and getattr(plane, "config_backend", None) in ("sql", "api"):
            if not plane.verified_manifest_absence(exc):
                _note_read_failure(exc)
                return EligibilityDecision((("authority_available", False),))
        elif plane is None and not missing_host_config:
            return EligibilityDecision((("authority_available", False),))
        if not enrolled:
            return None
        return EligibilityDecision((("authority_available", False),))
    except (ValueError, OSError, RuntimeError) as exc:
        _note_read_failure(exc)
        return EligibilityDecision((("authority_available", False),))
    if not frame.frame_id:
        if not enrolled:
            return None
        return EligibilityDecision((("authority_available", False),))
    # A frame's HOST bootstrap pin is independent of whichever HQ remote is
    # selected today. Without this equality a same-named foreign HQ whose own
    # signed documents agree with each other could replace the whole read.
    if binding.get("beadyard_id") != frame.beadyard_id:
        return EligibilityDecision((("beadyard_binding", False),))
    prefix = (hive or {}).get("prefix") if isinstance(hive, dict) else None
    facts = load_facts(
        frame,
        hq_dir=root,
        cfg=settings,
        at=at,
        **({"prefix": prefix} if isinstance(prefix, str) and prefix else {}),
    )
    return eligible(frame, hive or {}, facts)


def local_only_lease_refusal(prefix, host_id):
    """Why ``host_id`` may not adopt or take over ``prefix``'s lease because the hive is
    local-only to another host (bh-sj2bf R5), or None. Applied directly by the lease paths so an
    unbound legacy host, for which no eligibility predicate runs, is refused too.

    Fails CLOSED: a catalog that cannot be read refuses the adopt/takeover, since an unreadable
    catalog could be hiding a local-only marker (bh-sj2bf review). A catalog that reads fine but
    has no entry for ``prefix`` is not a refusal (an unregistered hive carries no marker)."""
    from . import config, registry

    try:
        entry = next(
            (e for e in registry.hives(config.load()) if str(e.get("prefix", "")) == prefix),
            None,
        )
    except Exception as exc:  # noqa: BLE001 — fail closed, see docstring
        return (
            f"cannot read the hive catalog to check whether {prefix} is local-only to another "
            f"host ({type(exc).__name__}: {exc}); refusing to adopt or take over its lease"
        )
    return registry.local_only_refusal(entry, host_id)


def _catalog_entry(prefix):
    from . import config, registry

    try:
        return registry.resolve_hive(config.load(), prefix)
    except (ValueError, KeyError, FileNotFoundError):
        raise EligibilityError("frame ineligible: hive_catalog_available") from None


def require_eligible(host_id, hive=None, *, capability=None, **kwargs):
    """The decision for `host_id`, raising :class:`EligibilityError` when it refuses.

    `capability` (a :mod:`beadhive.capabilities` name) narrows the decision to the predicates
    that capability consults; ``None`` evaluates every predicate.

    With a capability, the elected-tenure cache (:mod:`beadhive.hq_tenure_cache`, bh-ofszz)
    answers first: the host daemon's current ``author`` / ``claim`` decision for the hive is
    used without an HQ read (never under ``attested``, whose boundary rereads HQ every time),
    and a live read that finds HQ unreachable (:func:`hq_unreachable`, never a failed login or
    another answer) falls back to the cached decision under the profile's tenure and lapse
    rules."""
    decision = _tenure_decision(host_id, hive, capability, kwargs, offline=False)
    unused = ""
    if decision is None:
        # A bare ``{"prefix": ...}`` is decided against its catalog entry, with ONE decision and
        # so one authority read (bh-a6cm3). This used to take a full decision against the bare
        # prefix first, only to learn whether the host is a legacy one (None), and then discard
        # it for a second decision against the entry with the same frame, prefix, clock and
        # authority. Resolving the catalog first is equivalent: decision_for returns None for a
        # legacy host whatever the hive. Only when the catalog cannot be resolved does the
        # original order run, so a legacy host still never consults it and a bound frame raises
        # exactly as before.
        if hive and set(hive) == {"prefix"}:
            try:
                entry = _catalog_entry(hive["prefix"])
            except Exception:  # noqa: BLE001 - re-raised below, in the original order
                decision = decision_for(host_id, hive, **kwargs)
                if decision is None:
                    return None
                entry = _catalog_entry(hive["prefix"])
            hive = entry
        with read_failures() as failed:
            decision = decision_for(host_id, hive, **kwargs)
        if decision is not None:
            decision = decision.for_capability(capability)
        if decision is not None and not decision.allowed:
            from .hq_tenure_cache import authority_unavailable

            if authority_unavailable(decision):
                # The cache stands in only for an HQ that was not reached (bh-h1gt9d).
                if failed and all(map(hq_unreachable, failed)):
                    decision = _tenure_decision(
                        host_id, hive, capability, kwargs, offline=True
                    ) or (decision)
                elif failed:
                    unused = _cache_unused(kwargs)
    if decision is not None and not decision.allowed:
        raise EligibilityError(f"frame {host_id} ineligible: {decision.reason}{unused}")
    return decision


def _cache_unused(kwargs) -> str:
    """What to add to a refusal on a host that runs the elected-tenure cache, when HQ could
    not be read and was not proven unreachable."""
    from . import config, hq_tenure_cache

    if kwargs.get("at") is not None or kwargs.get("hq_dir"):
        return ""
    try:
        host_cfg = config.load_host()
    except (FileNotFoundError, ValueError, OSError):
        return ""
    sql = (host_cfg.get("hq") or {}).get("sql") or {}
    if sql.get("enabled") is not True or not hq_tenure_cache.enabled(host_cfg):
        return ""
    return (
        " (HQ was not proven unreachable, so the cached decision does not apply; check this "
        f"host's HQ login, database and certificate with `{config.BINARY_ALIAS} doctor`)"
    )


def _tenure_decision(host_id, hive, capability, kwargs, *, offline):
    """The elected-tenure cache's decision for `capability` on `hive`, or ``None`` (read
    live). Only for this host's own capability-narrowed read: an explicit clock or HQ
    directory (a test, a recovery read) always reads live."""
    prefix = hive.get("prefix") if isinstance(hive, dict) else None
    if capability is None or not prefix or kwargs.get("at") is not None or kwargs.get("hq_dir"):
        return None
    from . import config, hq_tenure_cache

    try:
        host_cfg = config.load_host()
    except (FileNotFoundError, ValueError, OSError):
        return None
    sql = (host_cfg.get("hq") or {}).get("sql") or {}
    if sql.get("enabled") is not True:
        return None
    read = hq_tenure_cache.offline_decision if offline else hq_tenure_cache.cached_decision
    predicates = read(host_id, str(prefix), capability, host_cfg)
    return None if predicates is None else EligibilityDecision(predicates)


def require_local(hive="", *, cfg=None, hive_dir=None, capability=None):
    from . import config, host, registry

    try:
        identity = host.host_id()
    except FileNotFoundError:
        identity = ""
    settings = cfg if cfg is not None else config.load()
    entry = None
    try:
        directory = hive_dir if hive_dir is not None else registry.hive_dir_for(settings, hive)
        entry = registry.entry_for_dir(settings, directory)
    except (ValueError, KeyError, FileNotFoundError, RuntimeError):
        pass
    decision = require_eligible(identity, entry or {}, cfg=settings, capability=capability)
    if decision is not None and entry is None:
        raise EligibilityError("frame ineligible: hive_catalog_available")
    return decision


def authority_plane(hq_dir=None):
    """The HQ control plane this host reads incarnation authority through (the same plane
    :func:`evictable` reads). For callers that render authority state in a message, e.g. the
    write guard's refusal (bh-uhfec); building it may read config and fail."""
    from .hq_control_plane import control_plane

    return control_plane(hq_dir)


def evictable(host_id, *, hq_dir, at=None, evict_after_s=None):
    """Only authenticated stale evidence or protected quarantine/retirement permits eviction.

    Unavailable authority, parked/draining state, drift or a dispatch preference cannot
    justify seizing a live incumbent's lease. Retirement has no watch-state by design.
    """
    from . import config
    from .hq_control_plane import control_plane

    if evict_after_s is None:
        evict_after_s = (
            config.load_host().get("host", {}).get("lease", {}).get("evict_after_s", 900)
        )
    if (
        type(evict_after_s) not in (int, float)
        or not math.isfinite(evict_after_s)
        or evict_after_s <= 0
    ):
        return False
    if at is not None and (type(at) not in (int, float) or not math.isfinite(at)):
        return False
    try:
        plane = control_plane(hq_dir)
        status = plane.eligibility_authority_status()
        # Public status carries incarnation state and identity; no local mtime authority.
        expiry = status.get("state", {}).get("expires_at")
        clock = time.time() if at is None else at
        if (
            status.get("authority_ready") is not True
            or type(expiry) not in (int, float)
            or not math.isfinite(expiry)
            # Trusted mode (bh-mk97e): an expired authority still names retirement/quarantine.
            or clock >= expiry
            and authority_enforced()
        ):
            return False
        records = status.get("state", {}).get("frames", {})
        matching = [
            record
            for entry in records.values()
            for record in (entry.get("active"), entry.get("candidate"), *entry.get("retired", []))
            if record and record.get("authority", {}).get("holder_identity") == host_id
        ]
        current = [record for record in matching if record.get("state") != "retired"]
        if len(current) > 1:
            return False
        if current:
            if current[0].get("state") == "quarantined":
                return True
            from .hq_authority_guard import emergency_active

            scope = current[0].get("emergency", {}).get("prefix")
            if emergency_active(current[0], scope, clock):
                return False
        elif len(matching) == 1 and matching[0].get("state") == "retired":
            return True
    except (ValueError, OSError, RuntimeError):
        pass
    try:
        frame = control_plane(hq_dir).load_host_manifest(host_id)
        if not frame.frame_id:
            return False
        facts = load_facts(frame, hq_dir=hq_dir, at=at)
        beat = facts.observation
        return (
            facts.available
            and beat.status == "stale"
            and beat.verified
            and not beat.candidate
            and type(beat.age_seconds) in (int, float)
            and math.isfinite(beat.age_seconds)
            and beat.age_seconds > evict_after_s
        )
    except (ValueError, OSError, RuntimeError):
        return False


def local_intake_decision(hive="", *, cfg=None, hive_dir=None, legacy_primary=None):
    """Public dispatch adapter seam: candidate policy plus live hive lease ownership."""
    try:
        decision = require_local(hive, cfg=cfg, hive_dir=hive_dir)
        if decision is None and legacy_primary is None:
            return EligibilityDecision((("legacy_primary_reader_available", False),))
        primary = (
            authoritative_primary(hive, cfg=cfg, hive_dir=hive_dir)
            if decision is not None
            else legacy_primary(hive, cfg=cfg, hive_dir=hive_dir)
        )
        held = primary is not None and primary[2] is not None and primary[2].held_by(primary[1])
        if decision is None:
            return EligibilityDecision((("legacy_primary", primary is None or held),))
        return EligibilityDecision((*decision.predicates, ("current_hive_lease_holder", held)))
    except EligibilityError as exc:
        return EligibilityDecision(((str(exc), False),))


def authoritative_primary(hive="", *, cfg=None, hive_dir=None):
    """Frame operation ownership uses current remote lease, never unsigned cache."""
    from . import config, host, registry
    from .hq_control_plane import control_plane

    settings = cfg if cfg is not None else config.load()
    directory = hive_dir if hive_dir is not None else registry.hive_dir_for(settings, hive)
    entry = registry.entry_for_dir(settings, directory)
    if not entry or not entry.get("prefix"):
        raise EligibilityError("frame ineligible: hive_catalog_available")
    try:
        lease = control_plane(config.hq_dir()).read_hive_lease(
            str(entry["prefix"]), holder_identity=host.host_id()
        )
    except (ValueError, OSError, RuntimeError) as exc:
        raise EligibilityError("frame ineligible: authoritative_hive_lease_available") from exc
    return str(entry["prefix"]), host.host_id(), lease


def incumbent_primary(hive="", *, cfg=None, hive_dir=None):
    """Read a bound incumbent lease for finishing work, without new-intake policy.

    Draining and heartbeat staleness stop new claims, but do not change the
    protected lease generation on which an existing claim was minted.
    """
    from . import config, host, registry
    from .hq_control_plane import control_plane

    settings = cfg if cfg is not None else config.load()
    if hive and hive_dir is None:
        entry = registry.resolve_hive(settings, hive)
    else:
        directory = hive_dir if hive_dir is not None else registry.hive_dir_for(settings, hive)
        entry = registry.entry_for_dir(settings, directory)
    if not entry or not entry.get("prefix"):
        raise EligibilityError("frame ineligible: hive_catalog_available")
    identity = host.host_id()
    plane = control_plane(config.hq_dir())
    if getattr(plane, "config_backend", None) not in ("sql", "api"):
        raise EligibilityError("frame ineligible: AUTHORITY_NOT_READY")
    try:
        _revision, lease = plane.read_hive_lease_record(
            str(entry["prefix"]), incumbent_identity=identity
        )
    except (ValueError, OSError, RuntimeError) as exc:
        raise EligibilityError("frame ineligible: authoritative_hive_lease_available") from exc
    if lease is None:
        raise EligibilityError("frame ineligible: current_hive_lease_holder")
    return str(entry["prefix"]), identity, lease


#: The admission stamps of this process's most recent successful claim-time reread
#: (:func:`require_intake`), consumed by the claim record (bh-owqdg; replaces T15 audit).
_ADMISSION: dict = {}


def last_admission(*, consume: bool = True) -> dict:
    """The stamps the last :func:`require_intake` admitted on a data-switched frame, or ``{}``.

    One CLI process admits then records one claim, so a process-local hand-off is enough; it
    is consumed on read so a later claim never inherits an earlier admission."""
    stamps = dict(_ADMISSION)
    if consume:
        _ADMISSION.clear()
    return stamps


#: The authoritative primary the most recent :func:`require_intake` of THIS thread read and found
#: held, with that call's sequence number and its ``(hive, hive_dir)`` arguments (bh-25fvb):
#: ``guard.guard_primary`` asks for it right after its own call, instead of reading the same
#: lease again (about 1 s on the factory).
_PRIMARY = threading.local()


def intake_calls() -> int:
    """How many :func:`require_intake` calls this thread has begun (:func:`admitted_primary`)."""
    return getattr(_PRIMARY, "calls", 0)


def admitted_primary(hive="", *, hive_dir=None, after: int):
    """The ``(prefix, identity, lease)`` that the ONE :func:`require_intake` call begun after
    :func:`intake_calls` read ``after`` admitted, for exactly this ``hive`` / ``hive_dir``;
    consumed. ``None`` for anything else (no such call, another call since, other arguments, or
    a legacy host), and the caller then reads :func:`authoritative_primary` itself."""
    held = getattr(_PRIMARY, "value", None)
    _PRIMARY.value = None
    if held is None or held[0] != after + 1 or held[1] != (hive, hive_dir):
        return None
    return held[2]


def require_intake(hive="", *, cfg=None, hive_dir=None, capability=None):
    """Refuse unless this frame may write `hive` now: its eligibility, then the hive lease.

    `capability` narrows eligibility to the predicates that capability consults
    (:func:`beadhive.capabilities.frame_predicates`); ``None`` evaluates all of them. Write
    verbs reach this only through :func:`beadhive.guard.require_capability`. The lease holder
    check is the fenced write policy and applies to every capability."""
    from .hq_authority_expiry import warn_if_expiring

    warn_if_expiring()
    _ADMISSION.clear()
    _PRIMARY.calls = call = intake_calls() + 1
    _PRIMARY.value = None
    decision = require_local(hive, cfg=cfg, hive_dir=hive_dir, capability=capability)
    if decision is not None:
        primary = authoritative_primary(hive, cfg=cfg, hive_dir=hive_dir)
        _prefix, identity, lease = primary
        if lease is None or not lease.held_by(identity):
            refusal = LeaseHeldElsewhere if held_elsewhere(lease, identity) else EligibilityError
            raise refusal("frame ineligible: current_hive_lease_holder")
        # Ownership reads cannot mask a concurrent admission or receipt revocation.
        decision = require_local(hive, cfg=cfg, hive_dir=hive_dir, capability=capability)
        if decision is not None and decision.admission:
            _ADMISSION.update(decision.admission)
            _ADMISSION["admitted_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        _PRIMARY.value = (call, (hive, hive_dir), primary)
    return decision


def require_eligibility(hive="", *, cfg=None, hive_dir=None, capability=None):
    """:func:`require_intake` without its hive-lease half: this frame's eligibility for
    `capability` only, recording the admission stamps the claim record carries exactly as
    :func:`require_intake` does.

    For the ``open`` write policy's non-writer allow on a hive that runs
    ``work.integration.mode: shared`` (bh-ktyvw6), where the writer holds the lease by design;
    reached only through :mod:`beadhive.guard`, which decides when it applies."""
    from .hq_authority_expiry import warn_if_expiring

    warn_if_expiring()
    _ADMISSION.clear()
    decision = require_local(hive, cfg=cfg, hive_dir=hive_dir, capability=capability)
    if decision is not None and decision.admission:
        _ADMISSION.update(decision.admission)
        _ADMISSION["admitted_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return decision


class GuardedClaimSession:
    """Recheck immediately at each API write, after candidate reads/negotiation.

    `capability` is the one the verb that opened the session asked for: ``bh work next``
    claims as part of dispatch, so it rechecks ``execute``."""

    def __init__(self, session, main, capability="execute"):
        self.session, self.main, self.capability = session, main, capability

    def __getattr__(self, name):
        return getattr(self.session, name)

    def _recheck(self):
        # The guard's recheck (bh-ktyvw6): open + work.integration.mode shared waives the lease
        # half for a non-writer; every other policy and mode is :func:`require_intake`.
        importlib.import_module("beadhive.guard").require_capability(
            self.capability, hive_dir=self.main
        )

    def claim_issue(self, *args, **kwargs):
        self._recheck()
        return self.session.claim_issue(*args, **kwargs)

    def claim_next(self, *args, **kwargs):
        self._recheck()
        return self.session.claim_next(*args, **kwargs)
