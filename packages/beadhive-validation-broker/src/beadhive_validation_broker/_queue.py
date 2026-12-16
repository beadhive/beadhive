"""A read-only view of a broker's queue and grants (``bh-1473w0``).

A key waiting in :meth:`~beadhive_validation_broker.LocalEngine.wait_grant` used to say nothing:
the install-docs finish of 2026-12-15 waited about 70 minutes, parked on a memory shortfall, and
only ``py-spy`` showed why. This module is what makes such a wait visible.

* :class:`QueueSnapshot` is what :meth:`LocalEngine.snapshot` answers: the queued jobs with what
  each needs and how long it has waited, the running grants with their owners, and the host free
  amounts from the engine's *last* probe. Reading it never probes and never admits.
* :class:`QueuePublisher` writes one engine's snapshot to a host directory, one JSON file per
  process. The local engine lives inside one ``bh`` process, so this is how another process
  (``bh doctor --section validation_broker``, the status view) sees every engine on the host.
  :func:`read_published` reads them back and skips files whose owner is gone.
* :func:`wait_lines` and :func:`queue_lines` render them: need against free, the short
  dimensions, and who holds the grants (job, bead and pid).

Stdlib only; time, liveness and the directory are parameters, so tests own all three.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ._roots import ROOT_POOL_PREFIX
from ._types import BrakeLevel, Capacity, Owner, PriorityClass

__all__ = [
    "PublishedQueue",
    "QueuePublisher",
    "QueueSnapshot",
    "QueuedJob",
    "RunningGrant",
    "format_bytes",
    "format_capacity",
    "format_duration",
    "queue_lines",
    "read_published",
    "shortfall",
    "wait_lines",
]

#: Bumped when the published file's shape changes; a reader skips any other version.
FORMAT_VERSION = 1


# ---- the snapshot ------------------------------------------------------------------------


def _capacity_dict(capacity: Capacity) -> dict:
    return {
        "cpu": capacity.cpu,
        "memory_bytes": capacity.memory_bytes,
        "pools": dict(capacity.pools),
    }


def _capacity(data: Mapping) -> Capacity:
    pools = {str(k): int(v) for k, v in dict(data.get("pools") or {}).items()}
    return Capacity(float(data["cpu"]), int(data["memory_bytes"]), pools)


def _owner_dict(owner: Owner) -> dict:
    return {"pid": owner.pid, "start_token": owner.start_token, "host": owner.host}


def _owner(data: Mapping) -> Owner:
    return Owner(int(data["pid"]), data.get("start_token"), data.get("host"))


@dataclass(frozen=True)
class QueuedJob:
    """A top-level job still waiting for its grant."""

    job_id: str
    group: str
    owner: Owner
    priority: PriorityClass
    need: Capacity  # the minimum reservation (cpu_min, memory, pools)
    waited_s: float
    key: str | None = None
    subject: str | None = None  # what the job validates (a bead id or ref), for people
    disk_bytes: int = 0

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "group": self.group,
            "owner": _owner_dict(self.owner),
            "priority": int(self.priority),
            "need": _capacity_dict(self.need),
            "waited_s": self.waited_s,
            "key": self.key,
            "subject": self.subject,
            "disk_bytes": self.disk_bytes,
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> QueuedJob:
        return cls(
            job_id=str(data["job_id"]),
            group=str(data["group"]),
            owner=_owner(data["owner"]),
            priority=PriorityClass(int(data["priority"])),
            need=_capacity(data["need"]),
            waited_s=float(data["waited_s"]),
            key=data.get("key"),
            subject=data.get("subject"),
            disk_bytes=int(data.get("disk_bytes") or 0),
        )


@dataclass(frozen=True)
class RunningGrant:
    """A granted lease and who holds it."""

    job_id: str
    group: str
    owner: Owner
    lease_id: str
    amounts: Capacity
    held_s: float
    key: str | None = None
    subject: str | None = None
    root: str | None = None
    parent_lease: str | None = None  # set for a nested lease, carved from its parent's grant

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "group": self.group,
            "owner": _owner_dict(self.owner),
            "lease_id": self.lease_id,
            "amounts": _capacity_dict(self.amounts),
            "held_s": self.held_s,
            "key": self.key,
            "subject": self.subject,
            "root": self.root,
            "parent_lease": self.parent_lease,
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> RunningGrant:
        return cls(
            job_id=str(data["job_id"]),
            group=str(data["group"]),
            owner=_owner(data["owner"]),
            lease_id=str(data["lease_id"]),
            amounts=_capacity(data["amounts"]),
            held_s=float(data["held_s"]),
            key=data.get("key"),
            subject=data.get("subject"),
            root=data.get("root"),
            parent_lease=data.get("parent_lease"),
        )


@dataclass(frozen=True)
class QueueSnapshot:
    """One engine's queue and grants at a point in time.

    ``free`` is ``min(budget, measured - floor) - in use`` from the engine's last probe (``None``
    before the first one); ``measured`` is that probe's raw reading.
    """

    backend: str
    budget: Capacity
    floor: Capacity
    in_use: Capacity
    free: Capacity | None
    measured: Capacity | None = None
    brake: BrakeLevel = BrakeLevel.GREEN
    queued: tuple[QueuedJob, ...] = ()
    running: tuple[RunningGrant, ...] = ()
    probe_error: str | None = None

    def queued_job(self, job_id: str) -> QueuedJob | None:
        return next((job for job in self.queued if job.job_id == job_id), None)

    def holders(self) -> tuple[RunningGrant, ...]:
        """The top-level grants: what the host budget is spent on."""
        return tuple(grant for grant in self.running if grant.parent_lease is None)

    def to_dict(self) -> dict:
        return {
            "backend": self.backend,
            "budget": _capacity_dict(self.budget),
            "floor": _capacity_dict(self.floor),
            "in_use": _capacity_dict(self.in_use),
            "free": None if self.free is None else _capacity_dict(self.free),
            "measured": None if self.measured is None else _capacity_dict(self.measured),
            "brake": self.brake.name,
            "queued": [job.to_dict() for job in self.queued],
            "running": [grant.to_dict() for grant in self.running],
            "probe_error": self.probe_error,
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> QueueSnapshot:
        free, measured = data.get("free"), data.get("measured")
        return cls(
            backend=str(data["backend"]),
            budget=_capacity(data["budget"]),
            floor=_capacity(data["floor"]),
            in_use=_capacity(data["in_use"]),
            free=None if free is None else _capacity(free),
            measured=None if measured is None else _capacity(measured),
            brake=BrakeLevel[str(data.get("brake", "GREEN"))],
            queued=tuple(QueuedJob.from_dict(job) for job in data.get("queued") or ()),
            running=tuple(RunningGrant.from_dict(grant) for grant in data.get("running") or ()),
            probe_error=data.get("probe_error"),
        )


# ---- publication across processes ------------------------------------------------------


@dataclass(frozen=True)
class PublishedQueue:
    """One process's published snapshot, as :func:`read_published` found it."""

    owner: Owner
    published_at: float  # wall-clock seconds (time.time) when it was written
    snapshot: QueueSnapshot
    path: str = ""

    def to_dict(self) -> dict:
        return {
            "owner": _owner_dict(self.owner),
            "published_at": self.published_at,
            "snapshot": self.snapshot.to_dict(),
            "path": self.path,
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> PublishedQueue:
        return cls(
            owner=_owner(data["owner"]),
            published_at=float(data["published_at"]),
            snapshot=QueueSnapshot.from_dict(data["snapshot"]),
            path=str(data.get("path") or ""),
        )


def _read_file(path: Path) -> PublishedQueue | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("format") != FORMAT_VERSION:
            return None
        return PublishedQueue(
            owner=_owner(data["owner"]),
            published_at=float(data["published_at"]),
            snapshot=QueueSnapshot.from_dict(data["snapshot"]),
            path=str(path),
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None  # half-written, foreign or from another version: not a live engine


def read_published(
    directory: Path | str,
    *,
    owner_alive: Callable[[Owner], bool],
    exclude_pid: int | None = None,
) -> list[PublishedQueue]:
    """Every live engine's published snapshot under ``directory``, oldest owner pid first.

    A file whose owner ``owner_alive`` reports dead, or that cannot be read, is skipped (never
    deleted: this is the read-only path). ``exclude_pid`` drops the caller's own file.
    """
    root = Path(directory)
    if not root.is_dir():
        return []
    found: list[PublishedQueue] = []
    for path in sorted(root.glob("*.json")):
        published = _read_file(path)
        if published is None or published.owner.pid == exclude_pid:
            continue
        if not owner_alive(published.owner):
            continue
        found.append(published)
    return sorted(found, key=lambda p: p.owner.pid)


class QueuePublisher:
    """Write one engine's snapshots to ``directory/<pid>.json`` (an engine's ``observer``).

    Each write replaces the file atomically. The first write also removes files whose owner is
    dead, so a killed run's file does not linger. Failures are swallowed: visibility must never
    break validation.
    """

    def __init__(
        self,
        directory: Path | str,
        owner: Owner,
        *,
        owner_alive: Callable[[Owner], bool],
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory = Path(directory)
        self.owner = owner
        self.path = self.directory / f"{owner.pid}.json"
        self._owner_alive = owner_alive
        self._wall_clock = wall_clock
        self._pruned = False

    def __call__(self, snapshot: QueueSnapshot) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            if not self._pruned:
                self._pruned = True
                self._prune()
            body = {
                "format": FORMAT_VERSION,
                "owner": _owner_dict(self.owner),
                "published_at": self._wall_clock(),
                "snapshot": snapshot.to_dict(),
            }
            scratch = self.path.with_name(f".{self.path.name}.tmp")
            scratch.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
            os.replace(scratch, self.path)
        except OSError:
            pass

    def remove(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()

    def _prune(self) -> None:
        for path in self.directory.glob("*.json"):
            if path == self.path:
                continue
            published = _read_file(path)
            if published is not None and not self._owner_alive(published.owner):
                with contextlib.suppress(OSError):
                    path.unlink()


# ---- rendering ---------------------------------------------------------------------------


def format_bytes(n: int | float | None) -> str:
    if n is None:
        return "?"
    value = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(value) < 1024 or unit == "GiB":
            return f"{value:.0f} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")  # pragma: no cover


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def _cpu(value: float) -> str:
    return f"{value:g}"


def _pool_label(name: str) -> str:
    if name.startswith(ROOT_POOL_PREFIX):
        return f"disk on {name[len(ROOT_POOL_PREFIX) :]}"
    return name


def format_capacity(capacity: Capacity, *, pools: Iterable[str] | None = None) -> str:
    """``cpu 8, memory 16.0 GiB, dolt-servers 16`` (only ``pools`` when given)."""
    parts = [f"cpu {_cpu(capacity.cpu)}", f"memory {format_bytes(capacity.memory_bytes)}"]
    names = sorted(capacity.pools) if pools is None else list(pools)
    for name in names:
        amount = capacity.pools.get(name, 0)
        shown = format_bytes(amount) if name.startswith(ROOT_POOL_PREFIX) else str(amount)
        parts.append(f"{_pool_label(name)} {shown}")
    return ", ".join(parts)


def shortfall(need: Capacity, free: Capacity) -> list[str]:
    """The dimensions ``need`` does not fit in ``free``: ``cpu``, ``memory``, pool names."""
    short = []
    if need.cpu > free.cpu + 1e-9:
        short.append("cpu")
    if need.memory_bytes > free.memory_bytes:
        short.append("memory")
    for name, amount in sorted(need.pools.items()):
        if amount > free.pools.get(name, 0):
            short.append(_pool_label(name))
    return short


def _ownership(job_id: str, subject: str | None, owner: Owner) -> str:
    detail = [f"bead {subject}"] if subject else []
    return ", ".join([*detail, f"job {job_id}", f"pid {owner.pid}"])


def _who(job_id: str, key: str | None, subject: str | None, owner: Owner) -> str:
    return f"{key or job_id} ({_ownership(job_id, subject, owner)})"


def _holder(grant: RunningGrant) -> str:
    return (
        f"{_who(grant.job_id, grant.key, grant.subject, grant.owner)} holds "
        f"{format_capacity(grant.amounts)} for {format_duration(grant.held_s)}"
    )


def _probe_text(snapshot: QueueSnapshot) -> str:
    measured = snapshot.measured
    if measured is None:
        return ""
    return (
        f" (last probe: {format_bytes(measured.memory_bytes)} available, "
        f"floor {format_bytes(snapshot.floor.memory_bytes)})"
    )


def wait_lines(
    job_id: str,
    snapshot: QueueSnapshot,
    *,
    waited_s: float,
    peers: Sequence[PublishedQueue] = (),
    hint: str | None = None,
) -> list[str]:
    """What a waiting key prints: need, free and short dimensions, and who holds the grants.

    ``peers`` are other processes' published snapshots: their grants hold the same host too.
    ``hint`` (the likely cause, when the caller can name one) is the last line.
    """
    job = snapshot.queued_job(job_id)
    name = (job.key if job is not None else None) or job_id
    head = f"  → validation broker: {name} has waited {format_duration(waited_s)} for a local grant"
    if job is None:
        return [f"{head} (no longer queued)"]
    lines = [f"{head} ({_ownership(job.job_id, job.subject, job.owner)})"]
    pools = sorted(job.need.pools)
    need = format_capacity(job.need, pools=pools)
    if job.disk_bytes:
        need += f", disk {format_bytes(job.disk_bytes)}"
    lines.append(f"    needs: {need}")
    if snapshot.probe_error:
        lines.append(f"    free: unknown, the host probe failed ({snapshot.probe_error})")
    elif snapshot.free is None:
        lines.append("    free: unknown, the host has not been probed yet")
    else:
        short = shortfall(job.need, snapshot.free)
        why = f"; short: {', '.join(short)}" if short else "; it fits now and waits its turn"
        free = format_capacity(snapshot.free, pools=pools)
        lines.append(f"    free: {free}{_probe_text(snapshot)}{why}")
    if snapshot.brake is not BrakeLevel.GREEN:
        lines.append(f"    brake: {snapshot.brake.name} (admission is held back)")
    holders = list(snapshot.holders())
    for peer in peers:
        holders += list(peer.snapshot.holders())
    if holders:
        for grant in holders:
            lines.append(f"    held by: {_holder(grant)}")
    else:
        lines.append("    held by: no grant is running: the host itself is short")
    ahead = [other for other in snapshot.queued if other.job_id != job_id]
    if ahead:
        names = ", ".join(other.key or other.job_id for other in ahead)
        lines.append(f"    also queued here: {names}")
    if hint:
        lines.append(f"    {hint}")
    return lines


def queue_lines(
    published: Sequence[PublishedQueue],
    *,
    now: float | None = None,
    hint: Callable[[QueuedJob, QueueSnapshot], str | None] | None = None,
) -> list[str]:
    """Every live engine's queue and running grants, for doctor and the status view.

    ``hint`` may name a likely cause per queued job (for example stale RAM-backed scratch).
    """
    if not published:
        return ["no local validation broker engine is running on this host"]
    lines: list[str] = []
    for entry in published:
        snap = entry.snapshot
        age = "" if now is None else f", published {format_duration(now - entry.published_at)} ago"
        free = "unknown" if snap.free is None else format_capacity(snap.free)
        lines.append(f"engine pid {entry.owner.pid}{age}: free {free}{_probe_text(snap)}")
        if snap.brake is not BrakeLevel.GREEN:
            lines.append(f"  brake: {snap.brake.name}")
        if snap.probe_error:
            lines.append(f"  host probe failed: {snap.probe_error}")
        for grant in snap.running:
            nested = f" (nested in {grant.parent_lease})" if grant.parent_lease else ""
            lines.append(f"  running: {_holder(grant)}{nested}")
        for job in snap.queued:
            short = "" if snap.free is None else ", ".join(shortfall(job.need, snap.free))
            why = f"; short: {short}" if short else ""
            lines.append(
                f"  queued: {_who(job.job_id, job.key, job.subject, job.owner)} needs "
                f"{format_capacity(job.need)}, waiting {format_duration(job.waited_s)}{why}"
            )
            cause = hint(job, snap) if hint is not None else None
            if cause:
                lines.append(f"    {cause}")
        if not snap.running and not snap.queued:
            lines.append("  idle: nothing queued or running")
    return lines
