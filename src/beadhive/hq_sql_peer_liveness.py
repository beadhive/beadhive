"""Another frame's liveness, read by a SQL-route host from hq-service's rows (bh-gq3um).

A SQL-route host's own eligibility comes from its authenticated principal's composite. ``bh host
list`` also shows every OTHER frame, and frames that renew through hq-service keep their liveness
in ``hq_live_incarnations`` (one row per registered ``(principal, epoch)``, server-stamped
``renewed_at``), judged against ``hq_live_liveness_policy``. Both are ``hq_live_*`` tables of the
runtime database that every documented runtime account already reads with ``SELECT ON
<runtime>.*`` (docs/HQ.md#runtime-sql-privileges); nothing here writes or needs a new grant.

This module is the pure half: the observation shape :func:`beadhive.host_cli.list_payload` and
:mod:`beadhive.writer_placement` read, and the one freshness rule, which mirrors hq-service's
``judge`` (``store/liveness.go``): fresh iff ``0 <= now - renewed_at < session_ttl_s``, with
``now`` the reader's clock (so a test pins it) and a stamp up to
:data:`~beadhive.hq_sql_runtime.SIGNED_LIVENESS_SKEW_SECONDS` in the reader's future tolerated as
age zero, as the signed-beat reader tolerates clock skew between hosts. A never-renewed row is
``missing``; an absent policy or a TTL outside 1 s to 7 days is refused
(:class:`~beadhive.hq_sql_runtime.SqlRuntimeError`), never clamped.

The observation is display liveness only: it carries no eligibility predicates and is never used
to admit a write.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

#: The TTL bounds hq-service's ``hq_live_liveness_policy`` CHECKs enforce (1 s to 7 days).
MAX_TTL_SECONDS = 7 * 24 * 3600

#: ``age_basis`` of a peer observation: hq-service's server-stamped liveness row.
AGE_BASIS = "hq-service-liveness-row"


@dataclass(frozen=True)
class PeerLivenessObservation:
    """One other frame's liveness as hq-service records it. Duck-compatible with the session
    observations ``bh host list`` renders (``carrier == "session"``, ``renewed_at``)."""

    status: str
    fresh: bool
    age_seconds: float | None
    renewed_at: str
    session_ttl_s: int
    principal: str
    epoch: int
    candidate: bool = False
    verified: bool = True
    lease: None = None
    reason: str = ""
    age_basis: str = AGE_BASIS
    carrier: str = "session"
    sha: str = ""


def _iso(stamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def _seconds(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def session_ttl(policy) -> int:
    """``session_ttl_s`` of a ``(session_ttl_s, evidence_ttl_s)`` policy row, validated."""
    from .hq_sql_runtime import SqlRuntimeError

    if policy is None:
        raise SqlRuntimeError("hq-service liveness policy unavailable")
    ttl = policy[0]
    if type(ttl) is not int or not 1 <= ttl <= MAX_TTL_SECONDS:
        raise SqlRuntimeError("hq-service session TTL is outside 1 s to 7 days")
    return ttl


def judge(
    row, policy, *, now: float, principal: str, epoch: int, candidate: bool = False
) -> PeerLivenessObservation:
    """The observation of one ``hq_live_incarnations`` row ``(renewed_at, ...)`` at ``now``."""
    from .hq_sql_runtime import SIGNED_LIVENESS_SKEW_SECONDS

    ttl = session_ttl(policy)
    common = {"session_ttl_s": ttl, "principal": principal, "epoch": epoch, "candidate": candidate}
    renewed = _seconds(row[0]) if row is not None else None
    if renewed is None:
        return PeerLivenessObservation(
            status="missing",
            fresh=False,
            age_seconds=None,
            renewed_at="",
            reason="incarnation never renewed through hq-service",
            **common,
        )
    age = now - renewed
    if -SIGNED_LIVENESS_SKEW_SECONDS <= age < 0:
        age = 0.0
    fresh = 0 <= age < ttl
    return PeerLivenessObservation(
        status="fresh" if fresh else "stale",
        fresh=fresh,
        age_seconds=age,
        renewed_at=_iso(renewed),
        **common,
    )
