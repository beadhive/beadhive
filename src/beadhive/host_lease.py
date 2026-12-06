"""The **host lease** — ``refs/bh/lease/<prefix>`` in the Factory HQ repo (bh-ytbb.6).

The coordination half of the multi-host write model
(``docs/design/multi-host-model-adr.md``, Amendment 1 §§1–2): *who should be primary for a
hive, with a TTL*. It is bookkeeping and scheduling — ``bh host list``, handoff, expiry — and
it is deliberately **not** remote write authority. Managed publication re-reads and
CAS-reserves the epoch fence beside the hive's data (:mod:`beadhive.host_fence`) before bd,
then verifies the exact ticket afterward. Per Amendment 1's refinement of Limitation 6, a
lease read is only a *reading with an as-of*. Current bd makes the fence/data sequence
non-atomic, so doctor exposes the residual window rather than claiming the lease makes a write
safe.

Why HQ and not the hive's own remote: a contrib repo or a fork's upstream is not the
operator's to write, so a per-hive primary ref cannot exist for a whole class of hives ``bh``
supports. HQ (``<owner>/beadhive-hq``) is the operator's by construction, so the lease
centralizes there, keyed by hive prefix (Amendment 1 §1).

**Vocabulary — host lease vs worker lease** (Amendment 1 §5). ``bd`` owns a *worker* lease:
``lease_expires_at`` on an issue, ``bd heartbeat`` / ``bd reclaim``, and the
``Lease: expires in 4 mins`` line ``bh work issue`` prints. This module's lease is a **host**
lease: host ↔ hive, not worker ↔ issue. Nothing here reads or writes bd's. Names in this
module say ``host_lease`` / ``HostLease`` rather than a bare ``lease`` for exactly that
reason, and any user-facing string qualifies it ("host lease") wherever both could appear.

All four operations are compare-and-swap through :mod:`beadhive.gitref`, which is what keeps
the HQ remote a linearization point:

===========  ===========================================================================
adopt        CAS from expired-or-absent(-or-tombstone), ``epoch + 1``. A loser is
             **rejected**, never silently retried.
renew        CAS from its own value, SAME epoch, a new ``expires_at``.
release      CAS from its own value to a tombstone (``host_id: ""``) that PRESERVES the
             epoch — see :func:`release`.
takeover     CAS from an *unexpired* value; requires ``force=True`` and logs loudly.
===========  ===========================================================================

Record shape (the acceptance bar's exact five fields, and nothing else — a tombstone is the
same shape with an empty ``host_id``)::

    {"host_id": str, "label": str, "epoch": int, "adopted_at": iso8601Z, "expires_at": iso8601Z}

Typer-free: every failure is an exception a CLI layer maps to an exit code.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from . import gitref, log
from .host_lease_contracts import (
    LEASE_REF_ROOT as LEASE_REF_ROOT,
)
from .host_lease_contracts import (
    HostLease as HostLease,
)
from .host_lease_contracts import (
    _parse_stamp,
)
from .host_lease_contracts import (
    lease_ref as lease_ref,
)
from .host_lease_contracts import (
    now_stamp as now_stamp,
)

# ``refs/bh/lease/<prefix>`` — outside ``refs/heads/*`` and outside ``refs/dolt/*``, so it
# never participates in a branch merge or a Dolt merge (Decision 2's "the ref lives outside
# refs/dolt/data" property, restated for HQ's own store).


# ISO-8601 UTC, matching claim_authority.py / metadata.py's stamp format.


# Amendment 1 §3 defaults: renew every 5 min, TTL 30 min. These are the *code* defaults behind
# the `host.lease.renew_interval` / `host.lease.ttl` config keys (config_schema.HostLeaseConfig)
# — declared there as the fleet-wide contract, restated here so this module is usable without a
# loaded config (tests, and the pure-logic callers below).
DEFAULT_RENEW_INTERVAL = 300.0  # seconds (5 min)
DEFAULT_TTL = 1800.0  # seconds (30 min)

# Amendment 1 §3: the TTL trade-off is answered by a host's ROLE, not by a better number. The
# configured `host.lease.ttl` is the baseline for a `transient` machine (one that comes and goes
# for a task and releases on exit — the ADR's own 30 min figure); an always-on `executor`
# multiplies it for long stable tenure, so a machine going away costs a bounded staleness window
# instead of stalling the fleet. A `viewer` never becomes primary at all (:func:`ttl_for_role`
# raises), which is the closed set's whole point. Role vocabulary: `hosts.HOST_ROLES`.
ROLE_TTL_SCALE: dict[str, float] = {
    "executor": 4.0,  # always-on, owns repos: 30 min baseline -> 2 h tenure
    "transient": 1.0,  # comes and goes for a task: the configured baseline as-is
}


class HostLeaseError(RuntimeError):
    """A host-lease operation could not be completed. Typer-free; the CLI maps it to exit 1."""


class HostLeaseRejected(HostLeaseError):
    """A compare-and-swap lost, or the operation was refused on the current lease's state.

    Raised — never swallowed into a retry loop. "The loser is rejected, not silently retried"
    is an acceptance criterion, not a style preference: a retry converts a detected race into
    an undetected one, and the whole point of routing adopt through a CAS is that exactly one
    caller learns it won."""


def held_refusal(prefix: str, lease: HostLease, *, at: float | None = None) -> str:
    """The operator-facing refusal for adopting `prefix` while `lease` names another host.

    When the lease's recorded expiry has passed but expiry is only a failover hint here
    (signed or session liveness: :attr:`HostLease.advisory_expiry`), the plain "wait for it to
    expire" advice is wrong and reads like a bug (bh-rlzab). Say instead why the past expiry
    does not free the hive (writer-partitioning ADR §4: time triggers reassignment, it never
    ends a tenure) and what does."""
    head = f"{prefix} is held by another host — host lease: {lease.describe()}.\n"
    force = "force a takeover (dangerous: `--force` is how split-brain happens — ADR Limitation 3)."
    if not lease.hint_elapsed(at):
        return head + f"  Wait for it to expire, have that host release it, or {force}"
    return head + (
        "  Its recorded expiry has passed, but on this HQ expiry is only a failover hint "
        "(signed/session liveness; writer-partitioning ADR §4: time triggers reassignment, it "
        "never ends a tenure), so a past expiry does not free the hive and waiting will not "
        "help.\n"
        "  Adopt takes it without --force only when the holder is provably gone: authenticated "
        "stale liveness evidence older than host.lease.evict_after_s, or a quarantined or "
        f"retired holder (`bh host quarantine` / `bh host frame-retire`). Otherwise have that "
        f"host release it, have the director place this frame (`bh hq placement place {prefix} "
        f"--frame <frame> --expected-revision <R>`), or {force}"
    )


def ttl_for_role(role: str | Iterable[str], base_ttl: float = DEFAULT_TTL) -> float:
    """The lease TTL a host in `role` should take, from the configured `base_ttl`
    (``host.lease.ttl``) scaled by :data:`ROLE_TTL_SCALE`.

    `role` is one role or a composable role set (``host.roles``, bh-t1xwp); a set takes its
    highest-tenure role (:func:`beadhive.host_roles.tenure_role`), so ``[operator, executor]``
    holds an executor's tenure.

    Raises :class:`HostLeaseRejected` for a role that is never placed — ``viewer`` (*never
    primary* by definition), and ``planner`` / ``operator`` / ``director`` (they author or
    administer, they hold no placement tenure) — so the refusal belongs here (at the point
    tenure is computed) rather than as a check every call site has to remember. An unknown role
    falls back to the unscaled baseline: a manifest from a newer bh must not silently get an
    infinite tenure.

    Deprecated role spellings resolve first (:func:`beadhive.hosts.canonical_role`), so a host
    still registered as `worker` in HQ is refused as the `viewer` it now is rather than falling
    through the unknown-role branch and being handed a tenure it must never have."""
    from . import host_roles

    role = host_roles.resolve_tenure_role(role)
    if role == "viewer":
        raise HostLeaseRejected(
            "this host's role is `viewer` — a viewer never becomes primary, by definition "
            "(docs/design/multi-host-model-adr.md, Amendment 1 §3). It reads, navigates and "
            "indexes locally; it does not claim, submit or merge.\n"
            "  To let this host own work, set its role in the HQ manifest first: "
            "`bh host init --role executor --force` (always-on, owns repos) or "
            "`--role transient` (comes and goes for a task)."
        )
    if role in host_roles.ROLE_BUNDLES and not host_roles.placed(role):
        raise HostLeaseRejected(
            f"this host's role set holds no placement tenure (highest-tenure role `{role}`): "
            "only `executor` and `transient` are placed (trust-profiles ADR section 1).\n"
            "  To let this host own work, add a placed role to its set: "
            f"`bh host init --role {role},executor --force`."
        )
    return base_ttl * ROLE_TTL_SCALE.get(role, 1.0)


#: Planes whose hive lease and manifests are central HQ's (the SQL plane, or the hq-service
#: plane of an ``hq.route: api`` host, bh-h9dn1), not a Git HQ clone's.
_CENTRAL_BACKENDS = frozenset({"sql", "api"})


def _central(plane) -> bool:
    return getattr(plane, "config_backend", None) in _CENTRAL_BACKENDS


def _frame_plane(cwd):
    from . import host, hosts
    from .hq_control_plane import control_plane

    selected_sql = host.sql_hq_selected()
    host_config_present, enrolled = host.frame_binding()
    try:
        identity = host.host_id()
    except FileNotFoundError:
        if selected_sql:
            raise HostLeaseRejected(
                "AUTHORITY_NOT_READY: SQL frame has no local host identity"
            ) from None
        if enrolled:
            raise HostLeaseRejected("enrolled frame has no local host identity") from None
        return None
    if not host_config_present:
        if selected_sql:
            raise HostLeaseRejected("AUTHORITY_NOT_READY: SQL frame binding absent")
        # Historical raw recovery has no selector yet, but a declared Git frame
        # still requires the protected plane rather than a legacy lease.
        try:
            raw = hosts.load(cwd, identity)
        except FileNotFoundError:
            return None
        return control_plane(cwd) if raw.frame_id else None

    plane = control_plane(cwd)
    if selected_sql and not _central(plane):
        raise HostLeaseRejected("AUTHORITY_NOT_READY: SQL control-plane binding unavailable")
    try:
        manifest = plane.load_host_manifest(identity)
    except FileNotFoundError as exc:
        if _central(plane) and not plane.verified_manifest_absence(exc):
            raise
        if _central(plane):
            raise HostLeaseRejected(
                "AUTHORITY_NOT_READY: SQL host has no committed host manifest"
            ) from None
        if enrolled:
            raise HostLeaseRejected("enrolled frame has no committed host manifest") from None
        return None
    if enrolled and not manifest.frame_id:
        raise HostLeaseRejected("enrolled frame has no committed frame binding")
    if manifest.frame_id:
        return plane
    if _central(plane):
        raise HostLeaseRejected("AUTHORITY_NOT_READY: SQL host has no bound runtime frame")
    return None


def _read(remote: str, prefix: str, *, cwd: Path) -> tuple[str, HostLease | None]:
    """``(sha, lease)`` currently at HQ for `prefix`; ``("", None)`` when never adopted."""
    if plane := _frame_plane(cwd):
        return plane.read_hive_lease_record(prefix)
    sha, record = gitref.read_remote(remote, lease_ref(prefix), cwd=cwd)
    if record is None:
        return "", None
    return sha, HostLease.from_record(record)


@dataclass(frozen=True)
class LeaseOutcome:
    """A won CAS: the record now at HQ, its blob sha (the value the NEXT CAS must expect),
    and what it replaced."""

    lease: HostLease
    sha: str
    previous: HostLease | None


def _cas_or_reject(
    remote, prefix, lease, *, expected, cwd, previous, what, force=False, at=None
) -> LeaseOutcome:
    """CAS `lease` into HQ or raise :class:`HostLeaseRejected` carrying git's own message."""
    if what in {"adopt", "renew"}:
        from . import frame_eligibility

        frame_eligibility.require_eligible(lease.host_id, {"prefix": prefix}, hq_dir=cwd, at=at)
        if (
            what == "adopt"
            and previous is not None
            and previous.host_id != lease.host_id
            and not previous.is_expired(at)
            and not force
            and not frame_eligibility.evictable(previous.host_id, hq_dir=cwd, at=at)
        ):
            raise HostLeaseRejected("incumbent no longer evictable before host-lease CAS")
    if plane := _frame_plane(cwd):
        sha = plane.publish_hive_lease(
            prefix, lease, expected=expected, operation=what, force=force
        )
        return LeaseOutcome(lease=lease, sha=sha, previous=previous)
    result = gitref.cas(remote, lease_ref(prefix), lease.to_record(), expected=expected, cwd=cwd)
    if not result.ok:
        raise HostLeaseRejected(
            f"host-lease {what} for {prefix} was rejected — another host won the race "
            f"(the HQ ref moved out from under this CAS). Re-read and decide again; this is "
            f"NOT retried automatically.\n  git: {result.detail}"
        )
    return LeaseOutcome(lease=lease, sha=result.sha, previous=previous)


def refuse_local_only(prefix: str, host_id: str) -> None:
    """Only a local-only hive's owning host may adopt (or take over) its lease (bh-sj2bf R5).

    A forced takeover is refused as well, with no override: the hive's data does not exist on
    any other host, so a takeover could only lead to a fresh mint."""
    from . import frame_eligibility

    refusal = frame_eligibility.local_only_lease_refusal(prefix, host_id)
    if refusal:
        raise HostLeaseRejected(refusal)


#: The HQ planes that never take a forced hive-lease request (bh-lnd5t). hq-service decides
#: every request unforced (``lease/decide.go`` refuses ``force != false``) and
#: :meth:`~beadhive.hq_control_plane.ApiControlPlane.publish_hive_lease` refuses ``force=True``,
#: so a ``--force`` on such a host can only fail late, after the epoch fence may have moved.
FORCELESS_BACKENDS = frozenset({"api"})


def force_unsupported_refusal(prefix: str) -> str:
    """Why ``bh host lease adopt <prefix> --force`` cannot help on an ``hq.route: api`` host,
    and the recovery that does work there."""
    return (
        f"{prefix}: --force cannot take over a host lease on hq.route api — hq-service decides "
        "every hive-lease request unforced and refuses a forced one, so a forced takeover is "
        "not possible on this route. Nothing was changed.\n"
        "  If the holder is dead or a retired incarnation: retire or quarantine it "
        "(`bh host frame-retire plan <frame>` / `bh host quarantine plan <frame>`, then the "
        "verb's `apply`), and re-run `bh host lease adopt "
        f"{prefix}` WITHOUT --force: adopt takes a retired or quarantined holder's lease "
        "unforced.\n"
        f"  If the holder is alive: run `bh host lease release {prefix}` on it, or run the "
        "write there."
    )


def refuse_unsupported_force(prefix: str, *, cwd: Path) -> None:
    """Refuse ``force`` up front on an HQ plane that never takes a forced request (bh-lnd5t).

    Called before anything is read or written, so the refusal is early and names the recovery
    instead of surfacing as the plane's late, generic "requires bound unforced operation"."""
    plane = _frame_plane(cwd)
    if getattr(plane, "config_backend", None) in FORCELESS_BACKENDS:
        raise HostLeaseRejected(force_unsupported_refusal(prefix))


def adopt(
    remote: str,
    prefix: str,
    *,
    host_id: str,
    label: str,
    cwd: Path,
    ttl: float = DEFAULT_TTL,
    at: float | None = None,
    force: bool = False,
    epoch: int | None = None,
    expected: str | None = None,
) -> LeaseOutcome:
    """Become the recorded primary for `prefix`: CAS the HQ lease from expired-or-absent to a
    fresh record at ``epoch + 1``.

    `expected` pins the CAS to the record the caller already read (its sha, or
    :data:`gitref.ABSENT`): the placement-first coexistence adopt (:mod:`beadhive.writer_adopt`)
    derives its epoch from that read, so placement moving in between is a lost CAS, raised as
    :class:`HostLeaseRejected` before anything is written and never retried with the same
    expectation (ADR condition 5). ``None`` keeps the read-then-CAS behaviour.

    `epoch` overrides that computation. The two-phase adopt (:mod:`beadhive.host_adopt`) needs
    it: the fence is installed FIRST and the lease has to record the SAME generation the fence
    already carries, so it cannot re-derive the number from HQ alone. Left ``None`` — every
    other caller — the behaviour is exactly ``previous + 1``.

    The epoch **always** advances, including when this host re-adopts its own live lease —
    that is what makes bh-ytbb.8's half-state (fence set, lease unrecorded) recoverable by
    simply re-adopting: a fresh epoch invalidates every token minted under the old one, so
    replaying a stale fence cannot resurrect a write right.

    Refuses (:class:`HostLeaseRejected`) when another host holds an UNEXPIRED lease; that case
    is :func:`takeover`'s, and it needs `force`. `force=True` here is exactly that escape
    hatch (see :func:`takeover`, which is the spelling call sites should use).

    `force` is decided BEFORE `expected` (bh-lnd5t): a forced adopt whose expectation is stale
    re-reads placement and CASes against that fresh record, so it reaches the takeover branch
    instead of failing exactly like the unforced call. It still loses when the fresh record is
    already at or past `epoch` (a real concurrent adopt), and the CAS still loses to any change
    after the re-read. On a plane that takes no forced request (``hq.route: api``,
    :data:`FORCELESS_BACKENDS`) `force` is refused before anything is read.

    Raises :class:`beadhive.gitref.RemoteUnreachable` when HQ cannot be read — adopting needs
    the remote by construction (Limitation 1), and guessing offline is the one thing this
    design must never do."""
    from . import frame_eligibility

    frame_eligibility.require_eligible(host_id, {"prefix": prefix}, hq_dir=cwd, at=at)
    refuse_local_only(prefix, host_id)
    if force:
        refuse_unsupported_force(prefix, cwd=cwd)
    sha, current = _read(remote, prefix, cwd=cwd)
    if expected is not None and sha != expected:
        if not force or (epoch is not None and current is not None and current.epoch >= epoch):
            raise HostLeaseRejected(
                f"host-lease adopt for {prefix} lost: placement moved since it was read "
                f"(now {current.describe() if current is not None else 'absent'}). Re-read and "
                f"decide again; this is NOT retried with the same expectation."
            )
        # --force is the dead-host escape hatch (bh-lnd5t): the caller's expectation is stale,
        # so take it from THIS fresh read instead of failing like the unforced call. Still
        # fail-closed where it matters: a placement that moved to this adopt's epoch or past
        # it is a real concurrent adopt and lost above, and the CAS below expects the fresh
        # sha, so any change after this read still loses.
        log.get_logger(__name__).warning(
            "host_lease_forced_reread",
            hive_prefix=prefix,
            stale_expectation=expected,
            fresh_expectation=sha,
            holder=current.host_id if current is not None else "",
            holder_epoch=current.epoch if current is not None else 0,
            epoch=epoch,
            reason=(
                "FORCED adopt over a stale placement expectation — re-read placement and "
                "CAS against the fresh record (the epoch still has to advance past it)"
            ),
        )
    if current is not None and not current.is_expired(at) and current.host_id != host_id:
        if not force and not frame_eligibility.evictable(current.host_id, hq_dir=cwd, at=at):
            raise HostLeaseRejected(held_refusal(prefix, current, at=at))
        log.get_logger(__name__).warning(
            "host_lease_forced_takeover",
            hive_prefix=prefix,
            from_host=current.host_id,
            from_label=current.label,
            from_epoch=current.epoch,
            expires_at=current.expires_at,
            to_host=host_id,
            reason=(
                "FORCED takeover of an UNEXPIRED host lease — the other host may still "
                "believe it is primary until its fence CAS fails (ADR Limitation 3)"
            ),
        )
    started = at if at is not None else time.time()
    lease = HostLease(
        host_id=host_id,
        label=label,
        epoch=epoch if epoch is not None else (current.epoch if current is not None else 0) + 1,
        adopted_at=now_stamp(started),
        expires_at=now_stamp(started + ttl),
    )
    return _cas_or_reject(
        remote,
        prefix,
        lease,
        expected=sha or gitref.ABSENT,
        cwd=cwd,
        previous=current,
        what="adopt",
        force=force,
        at=at,
    )


def renew(
    remote: str,
    prefix: str,
    *,
    host_id: str,
    cwd: Path,
    ttl: float = DEFAULT_TTL,
    at: float | None = None,
) -> LeaseOutcome:
    """Extend this host's own lease: CAS from its own value to the SAME epoch with a new
    ``expires_at``.

    The epoch deliberately does not move — a renewal is not a handoff, and bumping it would
    invalidate this host's own outstanding fence token (bh-ytbb.7) on every heartbeat.

    A lease that has already lapsed is still renewable, and that is safe rather than sloppy:
    the CAS is *from this host's own blob sha*, so if any other host adopted in the meantime
    the ref has moved and the renewal is rejected. The expiry is what invites a takeover; the
    CAS is what prevents one from being overwritten. A late renewal is logged so a chronically
    lapsing renewer is visible."""
    from . import frame_eligibility

    frame_decision = frame_eligibility.require_eligible(
        host_id, {"prefix": prefix}, hq_dir=cwd, at=at
    )
    sha, current = _read(remote, prefix, cwd=cwd)
    if current is None:
        raise HostLeaseRejected(
            f"no host lease recorded for {prefix} — nothing to renew (adopt first)"
        )
    if current.host_id != host_id:
        raise HostLeaseRejected(
            f"cannot renew {prefix}: this host does not hold it — host lease: {current.describe()}"
        )
    if frame_decision is not None and current.is_expired(at):
        raise HostLeaseRejected("frame ineligible: current_hive_lease_holder")
    if current.is_expired(at):
        log.get_logger(__name__).warning(
            "host_lease_renew_after_expiry",
            hive_prefix=prefix,
            host_id=host_id,
            expired_at=current.expires_at,
            reason=(
                "renewing a lapsed host lease — safe (the CAS is from our own value, so a "
                "takeover would reject it) but it means the renew interval is not keeping up"
            ),
        )
    started = at if at is not None else time.time()
    lease = HostLease(
        host_id=current.host_id,
        label=current.label,
        epoch=current.epoch,  # SAME epoch: a renewal is not a handoff
        adopted_at=current.adopted_at,
        expires_at=now_stamp(started + ttl),
    )
    return _cas_or_reject(
        remote, prefix, lease, expected=sha, cwd=cwd, previous=current, what="renew"
    )


def release(
    remote: str,
    prefix: str,
    *,
    host_id: str,
    cwd: Path,
    at: float | None = None,
) -> LeaseOutcome:
    """Yield this host's lease: CAS from its own value to a **tombstone**.

    A tombstone is the same five-field record with an empty ``host_id`` and an already-elapsed
    ``expires_at`` — NOT a deleted ref. Deleting would drop the epoch, and the next adopt
    would restart the counter, making a fence token minted under the old epoch valid again.
    The tombstone carries the epoch forward so the monotonic sequence survives every handoff;
    that is the entire reason release is a write rather than a delete."""
    sha, current = _read(remote, prefix, cwd=cwd)
    if current is None:
        raise HostLeaseRejected(f"no host lease recorded for {prefix} — nothing to release")
    if current.is_tombstone:
        raise HostLeaseRejected(
            f"{prefix}'s host lease is already released (epoch {current.epoch})"
        )
    if current.host_id != host_id:
        raise HostLeaseRejected(
            f"cannot release {prefix}: this host does not hold it — host lease: "
            f"{current.describe()}"
        )
    tombstone = HostLease(
        host_id="",
        label="",
        epoch=current.epoch,  # preserved: the epoch sequence must never restart
        adopted_at=current.adopted_at,
        expires_at=now_stamp(at if at is not None else time.time()),
    )
    return _cas_or_reject(
        remote, prefix, tombstone, expected=sha, cwd=cwd, previous=current, what="release"
    )


def takeover(
    remote: str,
    prefix: str,
    *,
    host_id: str,
    label: str,
    cwd: Path,
    ttl: float = DEFAULT_TTL,
    at: float | None = None,
    force: bool = False,
) -> LeaseOutcome:
    """Take `prefix` from another host. Identical to :func:`adopt` except that seizing an
    UNEXPIRED lease requires `force` — and when forced, logs loudly before doing it.

    ADR Limitation 3 states the trade honestly: the escape hatch must exist (a dead host with
    an unexpired lease would otherwise block the fleet until expiry) and using it is exactly
    how split-brain happens. Mitigation is loud logging and escalation, not prevention — so
    the refusal without `force` and the warning with it are both load-bearing."""
    return adopt(remote, prefix, host_id=host_id, label=label, cwd=cwd, ttl=ttl, at=at, force=force)


def read_record(remote: str, prefix: str, *, cwd: Path) -> tuple[str, HostLease | None]:
    """``(sha, lease)`` at HQ for `prefix` — :func:`read` plus the CAS token a caller that
    derives a decision from the read must present (``("", None)`` when never adopted)."""
    return _read(remote, prefix, cwd=cwd)


def read(remote: str, prefix: str, *, cwd: Path) -> HostLease | None:
    """The lease currently recorded at HQ for `prefix`, or ``None`` when never adopted.
    A *reading with an as-of* (Amendment 1's sharpened Limitation 6), not a truth: by the time
    a caller acts on it, another host may have CASed it. Managed publication independently
    reserves the remote fence; current bd prevents that reservation from being atomic with
    its data push, so neither this read nor the fence claims absolute safety."""
    _sha, lease = _read(remote, prefix, cwd=cwd)
    return lease


def read_cached(prefix: str, *, cwd: Path) -> HostLease | None:
    """The lease as this host last saw it, from the LOCAL ref in `cwd` — no network.

    The hot-path read: per Amendment 1 §4 an established primary must keep working with HQ
    unreachable, so ``guard_primary`` consults this rather than paying an HQ round-trip on
    every write verb."""
    _sha, record = gitref.read_local(lease_ref(prefix), cwd=cwd)
    if record is None:
        return None
    try:
        return HostLease.from_record(record)
    except ValueError:
        return None


def cache(prefix: str, outcome: LeaseOutcome, *, cwd: Path) -> None:
    """Mirror a Git CAS locally; SQL's protected lease is read through its authority.

    A selected SQL host may have no HQ Git checkout at all. Writing a local Git
    ref after its protected lease CAS would turn a successful adopt/release into
    an apparent failure and leave the caller unable to resume safely.
    """
    from . import host

    if host.sql_hq_selected():
        return
    gitref.set_local(lease_ref(prefix), outcome.sha, cwd=cwd)


def refresh_cached(remote: str, prefix: str, *, cwd: Path) -> HostLease | None:
    """Re-read HQ's lease for `prefix` over the network and mirror it into the LOCAL ref;
    returns the fresh lease, or ``None`` when HQ holds none (and then the stale local ref is
    DELETED, since "no lease at HQ" means nothing was ever adopted).

    The cache's only other writer is :func:`cache`, i.e. this host's own won CAS — so a host
    that never held the lease has no way to learn it moved, which is the bh-sks7f lockout (a
    cached lease naming a wiped host, expired 17h, refusing writes forever with no self-heal).

    Deliberately NOT on the hot path: ``guard.guard_primary`` calls this only once it is
    already about to refuse, so the allow path stays local-only per Amendment 1 §4. Propagates
    :class:`gitref.RemoteUnreachable` — an offline host keeps its cached answer."""
    sha, lease = _read(remote, prefix, cwd=cwd)
    if lease is None:
        gitref.delete_local(lease_ref(prefix), cwd=cwd)
    else:
        gitref.set_local(lease_ref(prefix), sha, cwd=cwd)
    return lease


# ---- liveness renewal (legacy hives only) + fleet-visible lease state (bh-ytbb.11, bh-12hev)
#
# ADR Amendment 1 §3 put lease renewal in a loop that runs only while workers are active, and
# :func:`renew_if_due` is that loop's body: the dispatch loop's ``HostLeaseKeeper`` and the
# gated write verbs (``guard.guard_primary``) call it opportunistically. "An idle host lets its
# lease lapse, which is the desired handoff, not a bug."
#
# Since bh-12hev (writer-partitioning ADR §4, "Time triggers reassignment; it never gates a
# write") the renewal no longer protects any write: ``expires_at`` is a failover HINT in every
# HQ mode and :meth:`HostLease.held_by` never consults it. What renewal still buys, on a hive
# NOT yet cut over to the in-data ``bh_writer`` fence, is a truthful liveness hint — a live
# primary's lease keeps getting pushed out, so another host's plain ``bh host adopt`` cannot
# take it ~ttl after the last adopt. That stays until placement moves (M8). A cut-over hive
# does not renew (its writer is decided by data), and signed-mode SQL HQ does not renew (its
# liveness is the signed heartbeat). Renewal is best-effort everywhere: any failure is logged
# and swallowed, and never blocks or refuses a write.


def lease_state(
    lease: HostLease | None,
    *,
    at: float | None = None,
    renew_interval: float = DEFAULT_RENEW_INTERVAL,
) -> str:
    """Classify `lease` into the three states ``bh host list`` reports (bh-ytbb.13):

    * ``"free"``     — absent, a tombstone, or already expired: nobody currently holds it.
    * ``"expiring"`` — live, but within ONE `renew_interval` of its own `expires_at`.
    * ``"held"``     — live, with more than a `renew_interval` of runway left.

    The SAME boundary :func:`renew_if_due` uses to decide whether a liveness renewal is due.
    Reporting only (bh-12hev): ``expires_at`` is a failover hint, so "free" and "expiring"
    describe what a failover observer may act on, never whether the holder may still write."""
    if lease is None or lease.is_expired(at):
        return "free"
    if lease.advisory_expiry:
        return "held"  # signed liveness: expiry is a hint, the holder is not "expiring"
    clock = at if at is not None else time.time()
    remaining = _parse_stamp(lease.expires_at) - clock
    return "expiring" if remaining <= renew_interval else "held"


def renew_if_due(
    remote: str,
    prefix: str,
    *,
    host_id: str,
    cwd: Path,
    ttl: float = DEFAULT_TTL,
    renew_interval: float = DEFAULT_RENEW_INTERVAL,
    at: float | None = None,
    hive_dir: Path | None = None,
) -> LeaseOutcome | None:
    """Best-effort LIVENESS renewal of `prefix`'s host lease on a legacy hive (bh-12hev).

    Expiry never gates a write (:meth:`HostLease.held_by` is clock-free), so this keeps
    ``expires_at`` a truthful liveness hint for failover observers and nothing more. A no-op
    returning ``None`` when:

    * the hive is cut over — `hive_dir` is given and its in-data fence adapter
      (:func:`beadhive.fence_data_port.fence_data_for`) reports a ``bh_writer`` row (or cannot
      be read: possibly cut over, so leave the hint alone); the data decides who writes;
    * signed-mode SQL HQ (``hq.sql.liveness: signed``): the signed heartbeat is the liveness;
    * the local cache names no lease, or another host's;
    * the cached lease is not within `renew_interval` of its ``expires_at`` (no HQ round trip
      merely to check the clock).

    Otherwise attempts a REAL renew (HQ round trip + CAS) and returns its
    :class:`LeaseOutcome`. ANY failure — HQ unreachable, the CAS lost to a takeover, a control
    plane or config error — is LOGGED and SWALLOWED, returning ``None``: a liveness refresh
    must never block, crash or refuse the write it piggybacks on."""
    try:
        return _renew_if_due(
            remote,
            prefix,
            host_id=host_id,
            cwd=cwd,
            ttl=ttl,
            renew_interval=renew_interval,
            at=at,
            hive_dir=hive_dir,
        )
    except Exception as exc:  # noqa: BLE001 - best-effort liveness hint; never fails a write
        log.get_logger(__name__).warning(
            "host_lease_renew_if_due_failed",
            hive_prefix=prefix,
            host_id=host_id,
            error_type=type(exc).__name__,
            error=str(exc),
            reason=(
                "a best-effort liveness renewal failed (HQ unreachable, the CAS lost to a "
                "takeover, or a control-plane error) and was swallowed; expires_at is only a "
                "failover hint and never gates a write (bh-12hev), so nothing is refused"
            ),
        )
        return None


def _hive_cut_over(prefix: str, hive_dir: Path | None) -> bool:
    """Whether `hive_dir`'s data carries ``bh_writer`` (unreadable counts as cut over)."""
    if hive_dir is None:
        return False
    from . import fence_data_port

    data = fence_data_port.fence_data_for(prefix, hive_dir)
    if data is None:
        return False
    try:
        return data.writer() is not None
    except Exception:  # noqa: BLE001 - may be cut over; never renew a hint the data may own
        return True


def _renew_if_due(
    remote: str,
    prefix: str,
    *,
    host_id: str,
    cwd: Path,
    ttl: float,
    renew_interval: float,
    at: float | None,
    hive_dir: Path | None,
) -> LeaseOutcome | None:
    if _hive_cut_over(prefix, hive_dir):
        return None  # cut-over hive: bh_writer decides; no lease liveness renewal
    from . import host
    from .hq_control_plane import control_plane

    if host.sql_hq_selected() and getattr(control_plane(cwd), "signed_liveness", False):
        # hq.sql.liveness (or $BH_HQ_SQL_LIVENESS): signed — a holder's liveness is its signed
        # heartbeat, not expires_at, so no receiver round trip at all. Selecting the plane is
        # local config validation only.
        return None
    clock = at if at is not None else time.time()
    plane = _frame_plane(cwd)
    cached = (
        plane.read_hive_lease(prefix, holder_identity=host_id)
        if plane
        else read_cached(prefix, cwd=cwd)
    )
    if cached is None or cached.host_id != host_id:
        return None  # nothing of ours locally to renew
    if clock < _parse_stamp(cached.expires_at) - renew_interval:
        return None  # not due yet — no HQ round trip within the interval
    outcome = renew(remote, prefix, host_id=host_id, cwd=cwd, ttl=ttl, at=at if plane else clock)
    cache(prefix, outcome, cwd=cwd)
    return outcome
