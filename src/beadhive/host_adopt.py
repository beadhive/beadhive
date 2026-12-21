"""Adopt: legacy fence-first (bh-ytbb.8), or placement-first on a cut-over hive (bh-4c7p4).

A hive whose data carries ``bh_writer`` (cut over to the in-data epoch fence) is adopted
placement first, then by an idempotent data step 2, keeping ``refs/bh/epoch`` in lockstep while
it exists — :mod:`beadhive.writer_adopt`, ADR ``hive-writer-partitioning-adr.md`` §2. Every other
hive (Φ1, the default) takes the legacy two-phase path below UNCHANGED. Which one applies is
decided by the hive's data alone ("data is the switch", condition 12), read through the
:class:`~beadhive_hq_storage.HiveFence` port. The default adapter (M1, ``bh-uz46l``,
:func:`beadhive.fence_data.resolve_cut_over`, via :mod:`beadhive.fence_data_port`) answers only
for a hive whose data carries ``bh_writer``, so the coexistence path is dormant until a hive's
data switches it on.

Legacy: two-phase, fail-closed adopt — fence first, lease second (bh-ytbb.8).

Becoming a hive's primary touches **two remotes**: the hive's own (where the epoch fence
lives, :mod:`beadhive.host_fence`) and Factory HQ (where the host lease lives,
:mod:`beadhive.host_lease`). No git operation is atomic across two remotes, so adopt cannot
be made atomic. What *can* be chosen is the order — and the order is the safety property.

See ``docs/design/multi-host-model-adr.md``, Amendment 1 §2 ("Adopt now touches two remotes
and cannot be atomic across them, so it is ordered fence first, lease second").

Naming note (Amendment 1 §5): "lease" here is always the **host lease** (host ↔ hive), never
``bd``'s *worker* lease (worker ↔ issue).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from beadhive_hq_storage import (
    Absent,
    Applied,
    InvalidRequest,
    LookupOutcome,
    NotConfirmed,
    OperationId,
    Outcome,
    Unknown,
)

from . import (
    failover_reclaim,
    fence_data_port,
    gitref,
    host_fence,
    host_lease,
    log,
    writer_adopt,
)
from .host_fence import EpochFence
from .host_lease import HostLease, HostLeaseRejected
from .writer_adopt import (  # re-exported: callers catch these from here
    AdoptError,
    AdoptIncomplete,
    AdoptLost,
    EpochRefLost,
    HiveFence,
    PlacementLost,
)

__all__ = [
    "AdoptError",
    "AdoptHalfDone",
    "AdoptIncomplete",
    "AdoptLost",
    "AdoptOutcome",
    "EpochRefLost",
    "HiveNotCloned",
    "PlacementLost",
    "ReplicaNotLevel",
    "adopt",
    "fence_data_for",
    "set_fence_data_resolver",
]


class HiveNotCloned(AdoptError):
    """This host does not carry the hive it was asked to adopt (bh-1atj).

    A PRECONDITION, refused before either remote is touched. Adopting a hive you do not have is
    never right: the lease is fleet-visible, other hosts then defer to a host that cannot serve
    it, and recovering means a forced takeover somebody has to notice is needed. Measured on
    beadhive-factory 2026-08-05, where it surfaced instead as ``[Errno 2] No such file or
    directory`` out of a ``git ls-remote`` deep in phase 0 — a benign accident of ordering,
    not the guard working."""


class AdoptHalfDone(AdoptError):
    """The fence was installed but the lease was NOT recorded.

    This is the *designed* failure state, not a corruption: with the fence held by this host
    and no lease naming it, **nobody** may write — this host's own ``guard_primary`` refuses
    it (no lease), and every other host's fence CAS now fails against the new epoch. Recover
    by re-adopting; never by hand-editing refs."""


@dataclass(frozen=True)
class AdoptOutcome:
    """A completed two-phase adopt."""

    epoch: int
    fence_sha: str  # the `<held>` value subsequent fenced pushes must present
    lease: HostLease
    #: Set when the hive is cut over and the placement-first path ran (bh-4c7p4).
    coexistence: writer_adopt.CoexistenceOutcome | None = None


# ---- the data switch (M1 seam) ---------------------------------------------------------------

#: ``(prefix, hive_dir) -> HiveFence | None``. The registry lives in
#: :mod:`beadhive.fence_data_port` (bh-12hev) so the write guard can read it without importing
#: adopt; these two names are the stable surface M1 registers through.
FenceDataResolver = fence_data_port.FenceDataResolver


def set_fence_data_resolver(resolver: FenceDataResolver | None) -> None:
    """Override the in-data fence adapter; ``None`` restores the registered default (M1)."""
    fence_data_port.set_fence_data_resolver(resolver)


def fence_data_for(prefix: str, hive_dir: Path) -> HiveFence | None:
    """The hive's :class:`~beadhive_hq_storage.HiveFence`, or ``None`` (legacy / dormant)."""
    return fence_data_port.fence_data_for(prefix, hive_dir)


#: ``HqLeaseUnknown.reason`` -> the port's ``Unknown.reason``.
_LEASE_UNKNOWN_REASONS = {"deadline": "deadline", "transport": "transport"}


def _bound(store_prefix: str, prefix: str) -> None:
    """A root placement adapter serves exactly the hive it was built for."""
    if prefix != store_prefix:
        raise InvalidRequest(f"placement store for {store_prefix!r} asked about {prefix!r}")


class _LeasePlacement:
    """The HQ host lease as the coexistence adopt's
    :class:`~beadhive_hq_storage.PlacementStore` (git HQ: ``refs/bh/lease/<prefix>``; SQL HQ:
    the protected lease row through the frame plane). Every CAS writes a new record, so the CAS
    token is always rewritten (condition 5).

    Outcomes (bh-xxkf7.4): a recorded lease is ``Applied`` at its new sha. Every
    :class:`~beadhive.host_lease.HostLeaseRejected` — a lost race and the authority's refusal
    alike, both before anything is written — raises :class:`PlacementLost` with host_lease's
    own text, exactly as before. An ``HqLeaseUnknown`` (the signed proposal may have been
    accepted) is ``Unknown``; it is kept in :attr:`unknown`, because the lease plane has no
    witness of the port's operation id, so :meth:`lookup` is always ``NotConfirmed`` and
    :func:`_adopt_cut_over` re-raises the original. Never re-issued."""

    def __init__(self, *, remote, prefix, cwd, label, ttl, at, force, pinned=None):
        self._remote, self._prefix, self._cwd = remote, prefix, Path(cwd)
        self._label, self._ttl, self._at, self._force = label, ttl, at, force
        self._pinned = pinned
        self.lease: HostLease | None = None
        self.outcome: host_lease.LeaseOutcome | None = None
        self.unknown: Exception | None = None

    def read(self, prefix: str) -> writer_adopt.PlacementView | None:
        _bound(self._prefix, prefix)
        sha, lease = host_lease.read_record(self._remote, self._prefix, cwd=self._cwd)
        pinned, self._pinned = self._pinned, None
        if pinned is not None and (sha or "") != pinned:
            raise PlacementLost(_moved(self._prefix, lease))
        self.lease = lease
        if lease is None:
            return None
        return writer_adopt.PlacementView(frame=lease.host_id, epoch=lease.epoch, token=sha)

    def compare_and_set(
        self,
        prefix: str,
        frame: str,
        epoch: int,
        *,
        expected: writer_adopt.PlacementView | Absent,
        cause: str,
        operation: OperationId,
    ) -> Outcome:
        _bound(self._prefix, prefix)
        absent = isinstance(expected, Absent)
        try:
            outcome = host_lease.adopt(
                self._remote,
                self._prefix,
                host_id=frame,
                label=self._label,
                cwd=self._cwd,
                ttl=self._ttl,
                at=self._at,
                force=self._force,
                epoch=epoch,
                expected=gitref.ABSENT if absent else expected.token,
            )
        except HostLeaseRejected as exc:
            raise PlacementLost(str(exc)) from exc
        except Exception as exc:
            if not _lease_unknown(exc):
                raise
            self.unknown = exc
            return Unknown(
                operation,
                expected if absent else expected.token,
                _LEASE_UNKNOWN_REASONS.get(getattr(exc, "reason", ""), "commit"),
            )
        self.outcome, self.lease = outcome, outcome.lease
        return Applied(outcome.sha, operation)

    def lookup(self, prefix: str, operation: OperationId) -> LookupOutcome:
        _bound(self._prefix, prefix)
        return NotConfirmed(operation)


def _lease_unknown(exc: BaseException) -> bool:
    """``HqLeaseUnknown`` (bh-ktw0o), by shape: the signed proposal WAS submitted and only its
    acknowledgment is unknown. The same test the legacy phase 2 makes."""
    return bool(getattr(exc, "request_id", None)) and hasattr(exc, "expected_revision")


class _GitEpochRef:
    """``refs/bh/epoch`` on the hive remote, CASed by ``host_fence.install_fence``."""

    def __init__(self, *, remote, cwd):
        self._remote, self._cwd = remote, Path(cwd)

    def read(self) -> writer_adopt.RefView | None:
        sha, fence = host_fence.read_fence(self._remote, cwd=self._cwd)
        if fence is None:
            return None
        return writer_adopt.RefView(frame=fence.host_id, epoch=fence.epoch, sha=sha)

    def cas(self, frame, epoch, *, expected):
        sha = host_fence.install_fence(
            self._remote,
            EpochFence(epoch=epoch, host_id=frame),
            expected=expected.sha,
            cwd=self._cwd,
        )
        return writer_adopt.RefView(frame=frame, epoch=epoch, sha=sha)


def _moved(prefix: str, lease: HostLease | None) -> str:
    now = lease.describe() if lease is not None else "absent"
    return (
        f"{prefix}: placement moved since the self-placement decision read it (now {now}); "
        "nothing was changed — another frame won the placement CAS. Re-run the adopt to decide "
        "again; it is not retried with the same expectation."
    )


def _next_epoch(fence: EpochFence | None, lease: HostLease | None) -> int:
    """One past the highest generation EITHER object has seen.

    Taking the max of the two — rather than ``lease.epoch + 1`` — is what makes the half-state
    recoverable. After a crash between the phases the fence is at N+1 while the lease is still
    at N; deriving from the lease alone would mint N+1 again, colliding with the orphaned
    fence's own generation and making a stale token indistinguishable from a fresh one. The
    sequence must be monotonic across BOTH objects, so recovery lands on N+2."""
    highest = max(
        fence.epoch if fence is not None else 0,
        lease.epoch if lease is not None else 0,
    )
    return highest + 1


def _require_hive_policy(prefix: str, hq_cwd: Path) -> None:
    """Fail an SQL-HQ adopt closed, pre-mutation, when `prefix` has no signed hive policy."""
    plane = host_lease._frame_plane(hq_cwd)
    if getattr(plane, "config_backend", None) != "sql":
        return
    check = getattr(plane, "require_hive_policy", None)
    if check is None:
        return
    try:
        check(prefix)
    except ValueError as exc:
        raise HostLeaseRejected(f"{prefix}: adopt refused before the fence moved — {exc}") from None


class ReplicaNotLevel(AdoptError):
    """This frame is not the writer and its local ``main`` carries a commit bd did not make on
    its own (bh-cwyj6s). Refused before either remote is touched; nothing was reset."""


def _level_replica(prefix: str, hive_cwd: Path) -> None:
    """:func:`beadhive.fence_orphan.level_before_adopt`, its refusal as an adopt error; any
    other pull failure is logged and the adopt goes on (it reads the remote itself)."""
    from . import fence_orphan  # lazy: adopt's import graph stays as it was

    try:
        problem = fence_orphan.level_before_adopt(hive_cwd)
    except fence_orphan.ReplicaRefused as exc:
        raise ReplicaNotLevel(f"{prefix}: adopt refused before the fence moved.\n{exc}") from exc
    except Exception as exc:  # noqa: BLE001 - an undecidable level never blocks the adopt
        problem = f"{type(exc).__name__}: {str(exc)[:300]}"
    if problem:
        log.get_logger(__name__).warning(
            "adopt_replica_level_failed", hive_prefix=prefix, error=problem
        )


def adopt(
    *,
    prefix: str,
    hive_remote: str,
    hq_remote: str,
    hive_cwd: Path,
    hq_cwd: Path,
    host_id: str,
    label: str,
    ttl: float = host_lease.DEFAULT_TTL,
    force: bool = False,
    at: float | None = None,
    fence_data: HiveFence | None = None,
    step2_attempts: int | None = None,
    failover: bool | None = None,
    expected_placement: str | None = None,
) -> AdoptOutcome:
    """Become primary for `prefix`: CAS the hive-side epoch **fence** first, then record the
    **lease** in HQ — or, on a hive whose data is cut over, placement first then data.

    CUT-OVER HIVES (bh-4c7p4). When `fence_data` (default: :func:`fence_data_for`) reports a
    ``bh_writer`` on the remote head, the order inverts to placement first, ``refs/bh/epoch``
    in lockstep while it exists, then :func:`beadhive.writer_adopt.run_step2`. See
    :func:`beadhive.writer_adopt.coexistence_adopt`; its half-state is "adopt incomplete"
    (:class:`AdoptIncomplete`), recovered by re-running this adopt. When the hive's fence adapter
    also reads claims and policy (:class:`beadhive.failover_reclaim.ReclaimData`), a FAILOVER
    adopt reclaims the dead frame's claims in the bump commit per the hive's
    ``bh.reclaim.failover.mode`` (M3, M14 D5a); ``failover`` overrides the kind read from the
    displaced placement (a released one is a planned handoff). On a director-placed hive the
    kind is the cause the director wrote in the placement CAS (bh-16347.6:
    :attr:`beadhive.hq_sql_placement.PlacementRecord.failover`), unknown — so no reclaim —
    for a row that carries none. Everything below describes
    the legacy path, which every other hive keeps unchanged.

    ORDERING IS LOAD-BEARING — DO NOT "SIMPLIFY" IT TO LEASE-FIRST.
    ================================================================
    The reverse ordering (record the lease, then set the fence) is **unsafe and is rejected**.
    Both orders have the same crash window; they differ in what the window leaves behind:

      * fence → lease (this code). A crash in between leaves the fence set and the lease
        unrecorded. This host cannot write — ``guard_primary`` consults the LEASE, which does
        not name it. No other host can write either — their fence CAS now expects a superseded
        value. Net: **nobody** may write. Fail-closed, and one re-adopt clears it.
      * lease → fence (rejected). A crash in between leaves the lease naming this host while
        the fence still authorizes the PREVIOUS one. Two hosts each believe they may write:
        the new one because the lease says so, the old one because the fence still says so.
        That is split-brain — precisely the ``beads#4796`` failure this molecule exists to
        prevent (two hosts allocating the same child id, then an unresolvable PK collision on
        the next pull, with sync blocked indefinitely and heavy manual recovery).

    The asymmetry is that the fence is *enforcement* and the lease is *bookkeeping*. Setting
    enforcement before bookkeeping can only ever over-restrict; the reverse can under-restrict,
    and an under-restriction here is unrecoverable data corruption rather than an inconvenience.

    Raises :class:`AdoptHalfDone` when phase 2 fails after phase 1 succeeded (recover by
    re-adopting), :class:`beadhive.host_fence.FenceRejected` when another host won the fence,
    and :class:`beadhive.host_lease.HostLeaseRejected` when the HQ lease is held and `force`
    was not given. Never rolls the fence back on a phase-2 failure: a rollback would hand the
    write right back to a host this adopt has already superseded.

    Raises :class:`HiveNotCloned` when `hive_cwd` is not a clone on this host — see the
    precondition below.

    SELF-PLACEMENT (bh-vl0r3). `expected_placement` pins the adopt to the placement revision a
    :mod:`beadhive.self_placement` decision read (``""``: never placed). When placement has
    moved since, the adopt raises :class:`PlacementLost` before anything is written, so of two
    frames self-placing on one hive from the same read exactly one wins. ``None`` reads
    placement afresh, as before."""
    from . import frame_eligibility

    frame_eligibility.require_eligible(host_id, {"prefix": prefix}, hq_dir=hq_cwd, at=at)
    # bh-sj2bf R5: a legacy host runs no eligibility predicate — refuse a non-owner of a
    # local-only hive here, before the fence moves (no --force override).
    host_lease.refuse_local_only(prefix, host_id)
    # bh-lnd5t: a plane that takes no forced hive-lease request (hq.route api) refuses --force
    # here, before either remote is touched — never after the legacy fence moved (a half-done
    # adopt that burned an epoch on a lease that could never be forced).
    if force:
        host_lease.refuse_unsupported_force(prefix, cwd=hq_cwd)

    # ---- precondition: this host must actually CARRY the hive (bh-1atj) --------------
    # BEFORE phase 0, so a host with nothing on it cannot reach either CAS. A skip chain
    # (`git workspace update` skipped -> `bead sync` skipped) leaves exactly that host, and
    # `_step_adopt`'s fail-closed guard does not catch it: skips are not failures, and that
    # distinction is load-bearing elsewhere. This is the narrower fix — the precondition adopt
    # actually needs, stated as one, rather than promoting every skip to a failure.
    if not (Path(hive_cwd) / ".git").exists():
        raise HiveNotCloned(
            f"{prefix}: no clone at {hive_cwd} — this host does not carry the hive.\n"
            f"  Adopting it would take a fleet-visible lease this host cannot honour. Clone it "
            f"first (`git workspace update`), then adopt."
        )

    # ---- precondition: a replica adopts level with the remote (bh-cwyj6s) ------------
    # A frame that is not the writer yet must not take the role carrying bd's stale
    # auto-commit / pull-merge: it is kept on a dated branch and main reset to the remote.
    # A commit that is not bd's own refuses the adopt here, before either remote is touched.
    _level_replica(prefix, Path(hive_cwd))

    # ---- director placement (dolt-server HQ, bh-a94qw): the director placed first -----
    # A director-written placement row owns who should write: this frame neither CASes HQ
    # nor evicts anyone (frame-side ``evictable`` is not the placement path there); it only
    # carries the placed epoch into the hive (the fence, and on a cut-over hive step 2).
    placed = _director_placement(prefix, hq_cwd)
    if placed is not None:
        return _adopt_director_placed(
            placed,
            prefix=prefix,
            hive_remote=hive_remote,
            hive_cwd=hive_cwd,
            hq_cwd=hq_cwd,
            host_id=host_id,
            fence_data=fence_data,
            attempts=step2_attempts,
            failover=failover,
        )

    # ---- phase 0: read both sides (free — reads are never gated) --------------------
    fence_sha, fence = host_fence.read_fence(hive_remote, cwd=hive_cwd)
    if expected_placement is None:
        lease = host_lease.read(hq_remote, prefix, cwd=hq_cwd)
    else:  # a self-placement: the read must still be the revision its decision was made on
        lease_sha, lease = host_lease.read_record(hq_remote, prefix, cwd=hq_cwd)
        if (lease_sha or "") != expected_placement:
            raise PlacementLost(_moved(prefix, lease))

    # Refuse a live foreign lease BEFORE touching either remote, so the common "someone else
    # has it" case costs nothing and leaves no half-state at all.
    evict = (
        lease is not None
        and not lease.is_tombstone
        and not lease.is_expired(at)
        and lease.host_id != host_id
        and frame_eligibility.evictable(lease.host_id, hq_dir=hq_cwd, at=at)
    )
    if (
        lease is not None
        and not lease.is_expired(at)
        and lease.host_id != host_id
        and not force
        and not evict
    ):
        raise HostLeaseRejected(host_lease.held_refusal(prefix, lease, at=at))

    epoch = _next_epoch(fence, lease)

    # A SQL HQ accepts a hive lease only for a prefix in the operator-signed hive policy.
    # Refuse here, before the fence moves, rather than strand the hive one epoch further on a
    # lease that can never be accepted (bh-qv8ig: agent-hitch burned epochs 18-21 this way).
    _require_hive_policy(prefix, hq_cwd)

    # Recheck after the remote reads, immediately before the first mutation.
    frame_eligibility.require_eligible(host_id, {"prefix": prefix}, hq_dir=hq_cwd, at=at)
    if evict and not force and not frame_eligibility.evictable(lease.host_id, hq_dir=hq_cwd, at=at):
        raise HostLeaseRejected("incumbent eviction authority changed")

    # ---- the data switch: a cut-over hive is adopted placement first (bh-4c7p4) -------
    data = fence_data if fence_data is not None else fence_data_for(prefix, Path(hive_cwd))
    if data is not None:
        try:
            return _adopt_cut_over(
                data,
                prefix=prefix,
                hive_remote=hive_remote,
                hq_remote=hq_remote,
                hive_cwd=hive_cwd,
                hq_cwd=hq_cwd,
                host_id=host_id,
                label=label,
                ttl=ttl,
                force=force,
                at=at,
                attempts=step2_attempts,
                failover=failover,
                pinned=expected_placement,
            )
        except writer_adopt.NotCutOver:
            pass  # no bh_writer on the remote head (Φ1): legacy adopt, nothing was written
    # ---- phase 1: ENFORCEMENT (hive remote) -----------------------------------------
    # The fence CAS expects the value phase 0 read: of two frames adopting from the same read,
    # the second loses here (FenceRejected) with nothing moved.
    held = host_fence.install_fence(
        hive_remote,
        EpochFence(epoch=epoch, host_id=host_id),
        expected=fence_sha,
        cwd=hive_cwd,
    )

    # ---- phase 2: BOOKKEEPING (HQ) ---------------------------------------------------
    try:
        outcome = host_lease.adopt(
            hq_remote,
            prefix,
            host_id=host_id,
            label=label,
            cwd=hq_cwd,
            ttl=ttl,
            at=at,
            force=force,
            epoch=epoch,  # the SAME generation the fence already carries
        )
    except Exception as exc:  # noqa: BLE001 — every phase-2 failure lands in the same state
        log.get_logger(__name__).warning(
            "host_adopt_half_done",
            hive_prefix=prefix,
            host_id=host_id,
            epoch=epoch,
            reason=(
                "fence installed but the HQ host lease was not recorded — fail-closed by "
                "design (nobody may write); recover by re-adopting, never by ref surgery"
            ),
            error=str(exc),
        )
        if _lease_unknown(exc):
            # HqLeaseUnknown (bh-ktw0o): the signed proposal WAS submitted; only its
            # acknowledgment is unknown. Name the request so the operator reads it back
            # instead of re-adopting, which would advance the fence epoch again.
            raise AdoptHalfDone(
                f"adopted the epoch fence for {prefix} (epoch {epoch}) and the signed HQ lease "
                f"proposal was submitted, but its acknowledgment is UNKNOWN: {exc}\n"
                f"  Persisted: remote fence = yes (epoch {epoch}); HQ proposal = committed "
                f"(request {exc.request_id}, digest sha256:{exc.request_sha256}, original CAS "
                f"revision {exc.expected_revision}); HQ lease = not yet confirmed.\n"
                f"  Fail-closed: NO host may write {prefix} until the lease is recorded.\n"
                f"  Do NOT re-run adopt yet — each re-run advances the fence epoch again. First "
                f"read back with `bh host list --lease-hive {prefix}` (read-only) and look for "
                f"request {exc.request_id} in the receiver's result. If the lease now names "
                f"this host at epoch {epoch}, it was accepted; if the receiver rejected it or "
                f"stays silent, the receiver/placement owner must act, and only then re-adopt "
                f"(no manual ref surgery)."
            ) from exc
        raise AdoptHalfDone(
            f"adopted the epoch fence for {prefix} (epoch {epoch}) but failed to record the "
            f"host lease in HQ: {exc}\n"
            f"  This is fail-closed: NO host may write {prefix} until an adopt completes. "
            f"Re-run adopt once HQ is reachable — it recovers from exactly this state and "
            f"needs no manual ref surgery."
        ) from exc

    host_lease.cache(prefix, outcome, cwd=hq_cwd)
    return AdoptOutcome(epoch=epoch, fence_sha=held, lease=outcome.lease)


def _director_placement(prefix: str, hq_cwd: Path):
    """The hive's director-written SQL placement row, or ``None`` (git HQ, legacy plane, an
    unseeded or receiver-written row). Read-only; an unreadable row refuses the adopt."""
    plane = host_lease._frame_plane(hq_cwd)
    if getattr(plane, "config_backend", None) != "sql":
        return None
    read = getattr(plane, "read_placement", None)
    if read is None:
        return None
    try:
        placed = read(prefix)
    except ValueError as exc:
        raise HostLeaseRejected(f"{prefix}: adopt refused before the fence moved — {exc}") from None
    return placed if placed is not None and placed.director else None


class _DirectorPlacement:
    """SQL director placement as the coexistence adopt's
    :class:`~beadhive_hq_storage.PlacementStore`.

    Reads the live row through the frame's SELECT grant. The frame cannot CAS it: a
    ``compare_and_set`` means the adopt could not resume at the placed epoch, which is the
    director's call, so it refuses with :class:`PlacementLost` before anything is written. It
    never returns an outcome, so :meth:`lookup` has nothing to confirm (``NotConfirmed``).

    ``pinned`` is the revision the adopt took its kind (the placement cause) from: the adopt's
    first read must still be that row, so the kind always belongs to the placement it resumes
    (bh-16347.6). A moved row refuses before anything is written; re-run the adopt."""

    def __init__(self, plane, prefix: str, *, pinned: str | None = None):
        self._plane, self._prefix, self._pinned = plane, prefix, pinned

    def read(self, prefix: str) -> writer_adopt.PlacementView | None:
        _bound(self._prefix, prefix)
        placed = self._plane.read_placement(self._prefix)
        pinned, self._pinned = self._pinned, None
        if pinned is not None and (placed is None or placed.revision != pinned):
            raise PlacementLost(
                f"PLACEMENT: hive {self._prefix}'s placement moved while the adopt was reading "
                "it; nothing was changed — re-run the adopt"
            )
        if placed is None:
            return None
        lease = placed.lease
        return writer_adopt.PlacementView(
            frame=lease.host_id, epoch=lease.epoch, token=placed.revision
        )

    def compare_and_set(
        self,
        prefix: str,
        frame: str,
        epoch: int,
        *,
        expected: writer_adopt.PlacementView | Absent,
        cause: str,
        operation: OperationId,
    ) -> Outcome:
        _bound(self._prefix, prefix)
        seen = None if isinstance(expected, Absent) else expected
        raise PlacementLost(
            f"PLACEMENT: hive {self._prefix} is director-placed "
            f"({seen.frame if seen else 'unplaced'}@{seen.epoch if seen else 0}) "
            f"and its data cannot converge at that epoch; a frame cannot re-place itself in "
            f"dolt-server HQ — ask the director to place {frame} at epoch {epoch} or higher"
        )

    def lookup(self, prefix: str, operation: OperationId) -> LookupOutcome:
        _bound(self._prefix, prefix)
        return NotConfirmed(operation)


def _adopt_director_placed(
    placed,
    *,
    prefix: str,
    hive_remote: str,
    hive_cwd: Path,
    hq_cwd: Path,
    host_id: str,
    fence_data: HiveFence | None,
    attempts: int | None,
    failover: bool | None,
) -> AdoptOutcome:
    """Carry a director placement into the hive (bh-a94qw): placement first, then data.

    Legacy hive: install ``refs/bh/epoch`` at exactly the placed epoch, so the row's epoch
    equals the fence (the 0.22.8 reader binds the row to it). Cut-over hive: the coexistence
    adopt resumes at the placed epoch (ref in lockstep, then step 2). Idempotent; never
    publishes a frame proposal and never moves placement.

    The adopt kind is ``failover`` when given, else the cause the director wrote with this
    placement (bh-16347.6): a failover placement runs M3's reclaim in the bump, a planned one
    applies nothing, a row without a cause (older director) is unknown and writes nothing."""
    lease = placed.lease
    if lease.is_tombstone or lease.host_id != host_id:
        raise HostLeaseRejected(
            f"PLACEMENT: hive {prefix} is placed by the director ({placed.describe()}), not to "
            f"{host_id}; a frame cannot place itself in dolt-server HQ. Ask the director or "
            "operator to place this frame, then adopt. Nothing was changed."
        )
    data = fence_data if fence_data is not None else fence_data_for(prefix, Path(hive_cwd))
    if data is not None:
        plane = host_lease._frame_plane(hq_cwd)
        try:
            kind = failover if failover is not None else placed.failover
            result = writer_adopt.coexistence_adopt(
                data,
                _DirectorPlacement(plane, prefix, pinned=placed.revision),
                _GitEpochRef(remote=hive_remote, cwd=hive_cwd),
                prefix=prefix,
                frame=host_id,
                attempts=attempts,
                reclaim=failover_reclaim.for_fence_data(data, cwd=Path(hive_cwd)),
                failover=kind,
            )
        except writer_adopt.NotCutOver:
            pass  # legacy hive (Φ1): carry the placed epoch into refs/bh/epoch below
        else:
            return AdoptOutcome(
                epoch=result.epoch,
                fence_sha=result.ref.sha if result.ref is not None else "",
                lease=lease,
                coexistence=result,
            )
    fence_sha, fence = host_fence.read_fence(hive_remote, cwd=hive_cwd)
    if fence is not None and (fence.epoch, fence.host_id) == (lease.epoch, host_id):
        return AdoptOutcome(epoch=lease.epoch, fence_sha=fence_sha, lease=lease)
    if fence is not None and fence.epoch >= lease.epoch:
        raise HostLeaseRejected(
            f"PLACEMENT: hive {prefix}'s refs/bh/epoch is at {fence.epoch} "
            f"({fence.host_id or 'released'}), not below the placed epoch {lease.epoch}; the "
            f"director must re-place it at epoch {fence.epoch + 1} or higher. Nothing was changed."
        )
    held = host_fence.install_fence(
        hive_remote,
        EpochFence(epoch=lease.epoch, host_id=host_id),
        expected=fence_sha,
        cwd=hive_cwd,
    )
    return AdoptOutcome(epoch=lease.epoch, fence_sha=held, lease=lease)


def _adopt_cut_over(
    data: HiveFence,
    *,
    prefix: str,
    hive_remote: str,
    hq_remote: str,
    hive_cwd: Path,
    hq_cwd: Path,
    host_id: str,
    label: str,
    ttl: float,
    force: bool,
    at: float | None,
    attempts: int | None,
    failover: bool | None = None,
    pinned: str | None = None,
) -> AdoptOutcome:
    """Placement-first coexistence adopt on a cut-over hive (bh-4c7p4).

    The placement record is cached locally the moment its CAS is won, so this host's own
    ``bh doctor`` sees an "adopt incomplete" it left behind even with HQ unreachable."""
    placement = _LeasePlacement(
        remote=hq_remote,
        prefix=prefix,
        cwd=hq_cwd,
        label=label,
        ttl=ttl,
        at=at,
        force=force,
        pinned=pinned,
    )
    ref = _GitEpochRef(remote=hive_remote, cwd=hive_cwd)

    def cache_placed(_view: writer_adopt.PlacementView) -> None:
        if placement.outcome is not None:
            host_lease.cache(prefix, placement.outcome, cwd=hq_cwd)

    try:
        result = writer_adopt.coexistence_adopt(
            data,
            placement,
            ref,
            prefix=prefix,
            frame=host_id,
            attempts=attempts,
            on_placed=cache_placed,
            reclaim=failover_reclaim.for_fence_data(data, cwd=Path(hive_cwd)),
            failover=failover,
        )
    except writer_adopt.PlacementUnknown:
        if placement.unknown is None:
            raise
        # The lease plane cannot confirm the port's operation id: surface the plane's own
        # HqLeaseUnknown (request id, digest, original revision), as before bh-xxkf7.4.
        raise placement.unknown from None
    if placement.outcome is None:  # resumed: placement already named us; mirror what we read
        host_lease.cache(
            prefix,
            host_lease.LeaseOutcome(
                lease=placement.lease, sha=result.placement.token, previous=None
            ),
            cwd=hq_cwd,
        )
    assert placement.lease is not None
    return AdoptOutcome(
        epoch=result.epoch,
        fence_sha=result.ref.sha if result.ref is not None else "",
        lease=placement.lease,
        coexistence=result,
    )
