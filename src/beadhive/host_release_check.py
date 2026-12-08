"""``bh host release-check``: would this frame's current grant admit a release? (bh-vw6x2)

Asked **before** a frame is switched to another release: a grant that does not admit the new
release lets every build, copy and switch step pass and then refuses each beat, so the frame's
session lapses. A false ``admitted`` is the dangerous answer, so only one path produces it and
everything else, including every failed read, exits non-zero with its own reason.

No rule lives here. The authority is read exactly as the beat reads it (this host's SQL frame
runtime, or on ``hq.route: api`` :class:`~beadhive.hq_frame_grant.ApiFrameAuthority`), and the
verdict is :mod:`beadhive.heartbeat_report`'s own ``require_local_holder``,
``require_release_admitted`` and ``require_committed_manifest``, the functions ``generate``
calls. The one thing added is *naming* the release: a beat measures ``{id, digest}``, while a
caller may give only one half, which the signed catalog completes before the rule judges it.

Nothing is sent or published: no beat, session renewal, evidence or HQ write, and
``installed_release()`` is never called. Like every verified authority read, it may advance
this host's local restore floor and learned fleet authority mode.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import typer
from packaging.version import InvalidVersion, Version

from . import heartbeat_report, host, hq_authority_enforce, jsonout
from .hq_port import HqRefused, configured_route
from .release_policy import POLICY_CATALOG, POLICY_FORMAT

COMMAND = "host release-check"
#: Version of the ``bh host release-check --json`` contract (:mod:`beadhive.jsonout`).
SCHEMA_VERSION = 1

ADMITTED, REFUSED, UNDETERMINED = "admitted", "refused", "undetermined"
#: 2 is left to the CLI's own usage errors.
EXIT_CODES = {ADMITTED: 0, REFUSED: 1, UNDETERMINED: 3}

#: Definite verdicts: the grant was read and would not admit this release on this frame.
REFUSED_REASONS = (
    "pin_mismatch",
    "digest_required",
    "release_not_catalogued",
    "outside_release_policy",
    "ambiguous_digest",
    "identity_mismatch",
    "manifest_unavailable",
    "manifest_mismatch",
    "no_current_grant",
    "unprovisioned_principal",
    "grant_retired",
)
#: No verdict: something could not be read or verified. Never a reason to switch.
UNDETERMINED_REASONS = (
    "configuration_unavailable",
    "unsupported_hq",
    "authority_unavailable",
    "authority_unverified",
    "authority_refused",
    "unknown_catalog",
    "unsupported_policy",
    "catalog_unavailable",
    "manifest_unreadable",
    "check_failed",
)

#: What an ``admitted`` answer does not establish (``not_proven`` in ``--json``).
NOT_PROVEN = (
    "later state: the grant, committed manifest or catalog can change after this read",
    "artifact identity: the switched install must measure this digest and report this "
    "version; nothing was built or measured here",
    "the target release's rule: the running bh judged this, not the release being switched to",
    "the rest of the beat: hive readiness and other conformance checks, session capacity, the "
    "signing key, session renewal, transport and the receiver's or hq-service's acceptance",
    "catalog provenance: the catalog row's Sigstore bundle is not re-verified here",
    "authority signature and expiry when authority.mode is trusted",
)

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

#: hq-service verdicts on this frame's grant itself, and the reason each is reported as.
_GRANT_REFUSALS = {
    "no_current_grant": "no_current_grant",
    "unknown_frame": "no_current_grant",
    "unprovisioned_principal": "unprovisioned_principal",
    "identity_mismatch": "identity_mismatch",
    "grant_retired": "grant_retired",
}
#: Refusals that mean the served authority did not verify.
_UNVERIFIED = frozenset(
    {"authority_signature", "restore_floor", "authority_failed", "authority_unbound"}
)

_DETAILS = {
    "digest_required": (
        "the grant is an exact pin on a measured digest, which a version does not name; pass "
        "the digest of the artifact to be installed"
    ),
    "release_not_catalogued": "the release catalog has no entry for this release",
    "ambiguous_digest": (
        "more than one catalogued version has this digest; pass the version with --digest"
    ),
    "identity_mismatch": "local host identity differs from the current grant",
    "manifest_unavailable": "this host has no committed host manifest",
    "manifest_mismatch": (
        "the committed host manifest does not match the current grant, or names a release the "
        "grant does not admit; the beat would be refused whatever is installed"
    ),
    "no_current_grant": "this frame has no active grant",
    "unprovisioned_principal": "the grant has no registry route",
    "grant_retired": "this frame's grant is retired",
    "configuration_unavailable": "this host's configuration or identity could not be read",
    "unsupported_hq": (
        "this host has no SQL frame runtime and hq.route is not api, so no beat admission "
        "applies that could be checked"
    ),
    "authority_unavailable": "the frame authority could not be read or verified",
    "authority_unverified": "the served authority did not verify (signature or restore floor)",
    "authority_refused": "HQ refused the authority read",
    "unknown_catalog": "the grant's release policy names a catalog this bh does not know",
    "unsupported_policy": "the grant's release policy has a format this bh does not know",
    "catalog_unavailable": "the release catalog could not be read at the verified head",
    "manifest_unreadable": "the committed host manifest could not be read",
    "check_failed": "the check failed before reaching a verdict",
}


@dataclass(frozen=True)
class Requested:
    """The release the caller named: its text, and the version and digest it gives."""

    text: str
    version: str | None
    digest: str | None


def parse_release(release: str, digest: str = "") -> Requested:
    """``<version|digest>`` with an optional ``--digest``. :class:`ValueError` for a digest
    that is not ``sha256:<64 hex>``, two positional/option digests, or a version not in the
    canonical form an installed distribution reports."""
    if digest and not _DIGEST.fullmatch(digest):
        raise ValueError("--digest must be sha256: followed by 64 lowercase hex digits")
    if release.startswith("sha256:"):
        if not _DIGEST.fullmatch(release):
            raise ValueError("a digest must be sha256: followed by 64 lowercase hex digits")
        if digest:
            raise ValueError("--digest goes with a version, not with a second digest")
        return Requested(release, None, release)
    try:
        canonical = str(Version(release))
    except InvalidVersion:
        raise ValueError(
            "expected a release version (for example 0.41.0) or sha256:<64 hex>"
        ) from None
    if canonical != release:
        raise ValueError(f"write the version as an install reports it: {canonical}")
    return Requested(release, release, digest or None)


class _Verdict(Exception):
    """Ends the check with one non-admitted outcome and fixed, secret-free detail."""

    def __init__(self, outcome: str, reason: str, detail: str = ""):
        super().__init__(reason)
        self.outcome, self.reason = outcome, reason
        self.detail = detail or _DETAILS[reason]


def _refused(reason: str, detail: str = "") -> _Verdict:
    return _Verdict(REFUSED, reason, detail)


def _undetermined(reason: str) -> _Verdict:
    return _Verdict(UNDETERMINED, reason)


def _authority_verdict(exc: Exception) -> _Verdict:
    """Classify a failed authority read by exception class and hq-service code only: transport
    and config exception text may carry credential references."""
    from .hq_sql_runtime import SqlRuntimeFloorRefusal

    if isinstance(exc, HqRefused):
        if exc.code in _GRANT_REFUSALS:
            return _refused(_GRANT_REFUSALS[exc.code])
        return _undetermined(
            "authority_unverified" if exc.code in _UNVERIFIED else "authority_refused"
        )
    if isinstance(exc, SqlRuntimeFloorRefusal):
        return _undetermined("authority_unverified")
    return _undetermined("authority_unavailable")


def _frame_authority(facts: dict) -> tuple[Any, str]:
    """``(authority, local host id)``: the object the beat is generated from on this host's
    route. Records the route in *facts*."""
    try:
        host_config = heartbeat_report.host_config()
        route = configured_route(host_config)
        facts["route"] = route
        local_id = host.host_id()
        if route == "api":
            from .hq_frame_grant import ApiFrameAuthority
            from .hq_service_adapter import select_hq_port

            frame = str((host_config.get("host") or {}).get("frame_id") or "")
            if not frame:
                raise _undetermined("configuration_unavailable")
            return ApiFrameAuthority(select_hq_port(host_config), frame), local_id
        plane = heartbeat_report.sql_plane()
    except _Verdict:
        raise
    except Exception:
        raise _undetermined("configuration_unavailable") from None
    if plane is None:
        raise _undetermined("unsupported_hq")
    return plane, local_id


def _from_catalog(read):
    """Run one catalog read; any failure is ``catalog_unavailable``, never an absent row."""
    try:
        return read()
    except Exception:
        raise _undetermined("catalog_unavailable") from None


def _named_by_catalog(requested: Requested, rows: list) -> tuple[str, str]:
    """The ``(version, digest)`` a lone version or digest names in the catalog *rows*.

    This only completes the release; the beat's rule then judges it on its own row read. A
    version with no usable active digest still goes to the rule, which refuses it."""
    try:
        if requested.version is not None:
            mine = [row for row in rows if row["version"] == requested.version]
            if not mine:
                raise _refused("release_not_catalogued")
            revoked = {row["measured_digest"] for row in mine if row["status"] == "revoked"}
            active = {row["measured_digest"] for row in mine if row["status"] == "active"}
            candidates = sorted(active - revoked) or sorted(
                {row["measured_digest"] for row in mine}
            )
            return requested.version, str(candidates[0])
        versions = sorted(
            {str(row["version"]) for row in rows if row["measured_digest"] == requested.digest}
        )
    except (KeyError, TypeError):
        raise _undetermined("catalog_unavailable") from None
    if not versions:
        raise _refused("release_not_catalogued")
    if len(versions) > 1:
        raise _refused("ambiguous_digest")
    return versions[0], str(requested.digest)


def _evaluate(requested: Requested, facts: dict) -> str:
    """Return the admitted detail, or raise the :class:`_Verdict` that stops the check."""
    plane, local_id = _frame_authority(facts)
    try:
        head, _, route, _, record, snapshot, *_ = plane._runtime_authority().read_frame_composite()
        authority, desired = record["authority"], record["desired"]
        policy = desired.get("release_policy")
        facts["authority"] = {"head": str(head), "mode": hq_authority_enforce.mode()}
        facts["grant"] = {
            "frame_id": route.frame_id,
            "epoch": route.epoch,
            "state": record["state"],
            "basis": "pin" if policy is None else "release_policy",
            "release": dict(desired["release"]),
            "release_policy": None if policy is None else dict(policy),
        }
    except Exception as exc:
        raise _authority_verdict(exc) from None
    if record["state"] == "retired":
        raise _refused("grant_retired")
    if policy is not None:
        if policy.get("catalog") != POLICY_CATALOG:
            raise _undetermined("unknown_catalog")
        if policy.get("format") != POLICY_FORMAT:
            raise _undetermined("unsupported_policy")
    try:
        heartbeat_report.require_local_holder(route, local_id)
    except heartbeat_report.AdmissionRefused as exc:
        raise _refused(exc.reason_code) from None

    version, digest = requested.version, requested.digest
    if policy is None:
        if digest is None:
            raise _refused("digest_required")
    elif version is None or digest is None:
        rows = _from_catalog(
            lambda: plane._runtime_authority().read_release_catalog_listing(head, policy["catalog"])
        )
        version, digest = _named_by_catalog(requested, rows)
    facts["release"].update(id=version, digest=digest, id_checked=policy is not None)

    reader = heartbeat_report.catalog_row_reader(plane, head)

    def read_row(catalog: str, release: Mapping) -> Any:
        return _from_catalog(lambda: reader(catalog, release))

    try:
        # An exact pin reads only the digest, so an unnamed version is never consulted.
        row = heartbeat_report.require_release_admitted(
            {"id": version or "", "digest": digest}, desired, read_row
        )
        facts["catalog_row"] = None if row is None else dict(row)
    except heartbeat_report.AdmissionRefused as exc:
        if policy is None:
            raise _refused(
                exc.reason_code,
                f"the grant pins digest {desired['release']['digest']}; this release differs "
                "and needs an operator release upgrade",
            ) from None
        if exc.catalog_row is None:
            raise _refused("release_not_catalogued") from None
        facts["catalog_row"] = dict(exc.catalog_row)
        raise _refused(
            exc.reason_code,
            f"release {version} is outside the granted release policy {policy['spec']} or is "
            "not an active catalogued release",
        ) from None

    try:
        heartbeat_report.require_committed_manifest(
            snapshot, local_id, route, authority, desired, read_row
        )
    except _Verdict:
        raise
    except heartbeat_report.AdmissionRefused as exc:
        raise _refused(exc.reason_code) from None
    except Exception:
        raise _undetermined("manifest_unreadable") from None

    if policy is None:
        return (
            "the digest equals the grant's exact pin (the version, if given, is not part of "
            "that rule)"
        )
    return f"release {version} is an active catalogued release inside {policy['spec']}"


def artifact_listing(catalog: str) -> list[dict]:
    """Every row of one catalog namespace (a per-artifact namespace for ``host runtime stage``),
    read through this frame's authority; raises on any failure (the caller degrades)."""
    plane, _ = _frame_authority({})
    head = plane._runtime_authority().read_frame_composite()[0]
    return plane._runtime_authority().read_release_catalog_listing(head, catalog)


def check(requested: Requested) -> dict:
    """The versioned ``--json`` payload; every key is always present."""
    facts: dict = {
        "release": {
            "requested": requested.text,
            "id": requested.version,
            "digest": requested.digest,
            "id_checked": False,
        },
        "route": None,
        "authority": None,
        "grant": None,
        "catalog_row": None,
    }
    try:
        detail = _evaluate(requested, facts)
        outcome, reason = ADMITTED, ADMITTED
    except _Verdict as verdict:
        outcome, reason, detail = verdict.outcome, verdict.reason, verdict.detail
    except Exception:
        outcome, reason = UNDETERMINED, "check_failed"
        detail = _DETAILS[reason]
    return jsonout.envelope(
        COMMAND,
        SCHEMA_VERSION,
        {
            "admitted": outcome == ADMITTED,
            "outcome": outcome,
            "reason": reason,
            "detail": detail,
            **facts,
            "not_proven": list(NOT_PROVEN),
        },
    )


def render(payload: Mapping) -> str:
    """The one human line (plus where it was judged, when an authority was read)."""
    head = f"{payload['outcome']}"
    if not payload["admitted"]:
        head += f" ({payload['reason']})"
    lines = [f"{head}: {payload['release']['requested']}: {payload['detail']}"]
    grant, authority = payload["grant"], payload["authority"]
    if grant and authority:
        lines.append(
            f"  frame {grant['frame_id']} epoch {grant['epoch']}, {grant['basis']} grant, "
            f"route {payload['route']}, authority {authority['mode']} at {authority['head']}"
        )
    if payload["admitted"]:
        lines.append("  admission only: see docs/FRAME-FLEET-MEMBERSHIP.md for what is not proven")
    return "\n".join(lines)


def run(release: str, *, digest: str = "", as_json: bool = False) -> int:
    """Print the verdict and return its exit code (:data:`EXIT_CODES`). A malformed release
    is a CLI usage error (exit 2)."""
    try:
        requested = parse_release(release, digest)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    payload = check(requested)
    if as_json:
        jsonout.emit(payload)
    else:
        typer.echo(render(payload), err=not payload["admitted"])
    return EXIT_CODES[payload["outcome"]]
