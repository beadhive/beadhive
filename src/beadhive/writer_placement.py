"""Writer placements across incarnations: who holds a hive, and what recovers it (bh-7e01c).

A hive's **writer placement** is its HQ host lease (``refs/bh/lease/<prefix>`` on Git HQ, the
protected lease row on SQL/api HQ). It names one **incarnation** — a ``host_id`` — never a
frame, so a frame that moves to a new incarnation (a new ``BH_HOME``, a route cut-over that
re-joins) leaves every placement on the OLD ``host_id``. Nothing in the join or the retirement
moved or released them, which is how ``hl`` ended up with its writer on a retired incarnation
whose home existed on no host.

This module is the read side shared by the operations that change incarnations:

* :func:`held_by` — which hives' placements name any of a set of incarnations;
* :func:`incarnation_status` — the authority's state of one incarnation (``active``,
  ``retired`` or ``unknown``) and when it was last seen;
* :func:`recovery` — the verb that recovers a placement held by an incarnation in that state.

It never writes. Carrying or releasing a placement stays the ordinary two-phase, fail-closed
adopt run by the NEW holder (:func:`beadhive.host_adopt.adopt`): a retired or quarantined holder
is evictable, so ``bh host lease adopt <hive>`` takes its placement without ``--force``
(:func:`beadhive.frame_eligibility.evictable`). A placement cannot be released on the old
incarnation's behalf: release is a CAS from the holder's own record, by design.

Every read here is best-effort and bounded to the operation that asked: a failure is reported
(``unreadable`` / ``"unknown"``), never raised into the join, the retirement or a refusal.

Import-free on purpose: the write guard renders its refusal from here, so this module takes the
HQ plane and the hive targets from its caller and imports nothing of bh's own — it adds no edge
to the reviewed import-cycle snapshot (``docs/design/import-boundary-exceptions.toml``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

#: The CLI name the recovery verbs are spelled with (as :func:`beadhive.host_lease.held_refusal`).
BINARY = "bh"

#: The incarnation states (``hq_authority_guard`` records) whose holder cannot come back.
RETIRED_STATES = frozenset({"retired"})
#: States whose holder is barred from intake by the authority; adopt evicts it unforced.
EVICTABLE_STATES = frozenset({"retired", "quarantined"})


@dataclass(frozen=True)
class IncarnationStatus:
    """One incarnation as the HQ authority records it, for an operator-facing message."""

    host_id: str
    #: The authority's record state (``active``, ``pending``, ``draining``, ``quarantined``,
    #: ``retired``, ...), or ``"unknown"`` when no record names this incarnation or HQ could
    #: not be read.
    state: str = "unknown"
    frame_id: str = ""
    #: When the incarnation last renewed (its signed beat or session row), else ``"unknown"``.
    last_seen: str = "unknown"

    @property
    def category(self) -> str:
        """``active``, ``retired`` or ``unknown`` — the three cases a recovery differs on."""
        if self.state == "unknown":
            return "unknown"
        return "retired" if self.state in RETIRED_STATES else "active"

    def describe(self) -> str:
        frame = f" of frame {self.frame_id}" if self.frame_id else ""
        detail = "" if self.state == self.category else f" ({self.state})"
        return (
            f"incarnation {self.host_id}{frame} is {self.category}{detail} in the HQ authority, "
            f"last seen {self.last_seen}"
        )


def _state_records(state):
    """``(frame, record)`` for every incarnation record in authority `state` (the shape
    :func:`beadhive.hq_authority_guard.records` walks: active, candidate, then retired)."""
    out = []
    for frame, entry in ((state or {}).get("frames") or {}).items():
        for record in (entry.get("active"), entry.get("candidate"), *(entry.get("retired") or [])):
            if record is not None:
                out.append((frame, record))
    return out


def _records(plane):
    status = plane.eligibility_authority_status()
    return _state_records((status or {}).get("state"))


def _last_seen(plane, host_id: str) -> str:
    manifest = plane.load_host_manifest(host_id)
    observation = plane.observe(manifest)
    if getattr(observation, "carrier", "") == "session":
        seen = getattr(observation, "renewed_at", "") or ""
    else:
        lease = getattr(observation, "lease", None)
        seen = getattr(lease, "renewTime", "") if lease is not None else ""
    return str(seen) if seen else "unknown"


def incarnation_status(host_id: str, *, plane) -> IncarnationStatus:
    """The authority's view of incarnation `host_id` through `plane` (a callable returning
    the plane is accepted too, so building it counts as a read). Never raises: any failure is
    ``"unknown"`` (state) or ``"unknown"`` (last seen), so a refusal can always be printed."""
    if not host_id:
        return IncarnationStatus(host_id="")
    try:
        if callable(plane) and not hasattr(plane, "eligibility_authority_status"):
            plane = plane()
        matching = [
            (frame, record)
            for frame, record in _records(plane)
            if (record.get("authority") or {}).get("holder_identity") == host_id
        ]
    except Exception:  # noqa: BLE001 - a status line for a message; never fails the caller
        return IncarnationStatus(host_id=host_id)
    if not matching:
        return IncarnationStatus(host_id=host_id)
    live = [pair for pair in matching if pair[1].get("state") not in RETIRED_STATES]
    frame, record = (live or matching)[0]
    try:
        seen = _last_seen(plane, host_id)
    except Exception:  # noqa: BLE001 - a retired incarnation often has no manifest left
        seen = "unknown"
    return IncarnationStatus(
        host_id=host_id, state=str(record.get("state") or "unknown"), frame_id=frame, last_seen=seen
    )


def prior_incarnations(state, host_id: str) -> dict[str, IncarnationStatus]:
    """Every OTHER incarnation of `host_id`'s frame recorded in authority `state`, by
    ``host_id``.

    Empty when `host_id` has no record yet (the frame is read from the records naming it) or
    `state` is malformed: a join reports nothing rather than guessing a frame."""
    try:
        records = _state_records(state)
    except Exception:  # noqa: BLE001 - reported as "nothing found", never fails the join
        return {}
    frames = {
        frame
        for frame, record in records
        if (record.get("authority") or {}).get("holder_identity") == host_id
    }
    prior: dict[str, IncarnationStatus] = {}
    for frame, record in records:
        holder = (record.get("authority") or {}).get("holder_identity") or ""
        if frame in frames and holder and holder != host_id and holder not in prior:
            prior[holder] = IncarnationStatus(
                host_id=holder, state=str(record.get("state") or "unknown"), frame_id=frame
            )
    return prior


@dataclass(frozen=True)
class HeldPlacement:
    prefix: str
    holder: str
    epoch: int


def failure_detail(exc: BaseException) -> str:
    """An operator-safe name for a read failure: the exception CLASS only. The message is
    dropped on purpose — a git or HTTP error can carry the HQ remote URL with credentials
    embedded (``https://user:token@host/...``), and these lines go to stderr and verb output."""
    return f"{type(exc).__name__} (detail withheld: it may name a credentialed remote)"


def held_by(
    holders, *, plane, targets: Iterable
) -> tuple[list[HeldPlacement], list[tuple[str, str]]]:
    """``(placements, unreadable)``: every hive in `targets` (``registry.all_hive_targets``'s
    ``(prefix, dir)`` pairs) whose placement names one of `holders`, plus ``(prefix, detail)``
    for each hive whose placement could not be read (``detail`` is :func:`failure_detail`'s).

    Reads each placement UNQUALIFIED (``read_hive_lease_record(prefix)``): a holder-qualified
    read hides exactly the stale incumbent this looks for. A tombstone names nobody."""
    holders = {h for h in holders if h}
    if not holders:
        return [], []
    found: list[HeldPlacement] = []
    unreadable: list[tuple[str, str]] = []
    for prefix, _hive_dir in targets:
        try:
            _token, lease = plane.read_hive_lease_record(prefix)
        except Exception as exc:  # noqa: BLE001 - reported per hive, never silently skipped
            unreadable.append((prefix, failure_detail(exc)))
            continue
        if lease is not None and not lease.is_tombstone and lease.host_id in holders:
            found.append(HeldPlacement(prefix=prefix, holder=lease.host_id, epoch=lease.epoch))
    return found, unreadable


def recovery(prefix: str, status: IncarnationStatus, *, new_holder: str = "") -> str:
    """The verb that moves `prefix`'s placement off `status`'s incarnation, for its state."""
    adopt = f"`{BINARY} host lease adopt {prefix}`"
    where = f" on {new_holder}" if new_holder else " on the host that should write it"
    frame = status.frame_id or "<frame>"
    retire = f"`{BINARY} host frame-retire plan {frame}`, then its `apply`"
    if status.state in EVICTABLE_STATES:
        return (
            f"run {adopt}{where} — a {status.state} holder's placement is taken by a plain, "
            "unforced adopt"
        )
    if status.category == "active":
        return (
            f"if {status.host_id} is alive, run the write there or have it run "
            f"`{BINARY} host lease release {prefix}`; if it is gone, retire it ({retire}, or "
            f"`{BINARY} host quarantine`), then run {adopt}{where}"
        )
    return (
        f"no HQ authority record names {status.host_id or 'the holder'}: check "
        f"`{BINARY} host list --lease-hive {prefix}`; if that incarnation is gone, have the "
        f"operator retire or quarantine it, then run {adopt}{where}"
    )


def handover_lines(
    placements: list[HeldPlacement],
    statuses: dict[str, IncarnationStatus],
    *,
    new_holder: str = "",
) -> list[str]:
    """One operator-facing line per placement still on an old incarnation."""
    lines = []
    for held in placements:
        status = statuses.get(held.holder) or IncarnationStatus(host_id=held.holder)
        lines.append(
            f"writer placement for {held.prefix} still names {held.holder} at epoch "
            f"{held.epoch} ({status.category}"
            f"{'' if status.state == status.category else ', ' + status.state}) — "
            f"{recovery(held.prefix, status, new_holder=new_holder)}"
        )
    return lines


def as_records(
    placements: list[HeldPlacement],
    statuses: dict[str, IncarnationStatus],
    *,
    new_holder: str = "",
) -> list[dict]:
    """The JSON form of :func:`handover_lines` (for ``--json``-style verb output)."""
    out = []
    for held in placements:
        status = statuses.get(held.holder) or IncarnationStatus(host_id=held.holder)
        out.append(
            {
                "hive": held.prefix,
                "holder": held.holder,
                "epoch": held.epoch,
                "holder_state": status.state,
                "recovery": recovery(held.prefix, status, new_holder=new_holder),
            }
        )
    return out
