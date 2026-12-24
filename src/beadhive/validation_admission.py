"""Host-wide admission and exact-identity serialization for validation runs: the flock adapter.

:class:`FlockHostSlots` is the only production adapter of the validation-admission port
(:mod:`beadhive.modules.work.contracts.validation_admission`, bh-62a5yj): a counting semaphore
of ``flock``-ed files under :func:`slot_root`, sized by ``BH_VALIDATION_SLOTS`` or
``work.validation_slots``, plus one ``flock`` per hive/tree/command identity.  Callers reach it
through :func:`beadhive.validation_admission_port.admission`, never by importing this module.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import time
from pathlib import Path

import platformdirs
import typer

from . import otel, validation_disk, validation_memory, validation_records, validation_uv_reclaim
from .modules.work.contracts.validation_admission import IdentityBusy, Permit, Refusal

__all__ = [
    "FlockHostSlots",
    "IdentityBusy",
    "Permit",
    "Refusal",
    "admission_refusal",
    "configured_slots",
    "host_slot",
    "identity_lock",
    "slot_root",
]


def _admit_memory(cfg: dict) -> dict:
    """Wait (holding at most the permit already acquired) for the MemAvailable floor.

    Never acquires a slot itself, so it cannot nest admission.  A timeout refuses to start the
    run with the retryable exit 75 rather than launching into memory pressure.
    """
    try:
        return validation_memory.wait_for_floor(validation_memory.settings(cfg), echo=typer.echo)
    except validation_memory.MemoryAdmissionTimeout as exc:
        typer.echo(
            f"✗ validation not started: {exc}. Free memory or tune "
            "work.validation_memory.admission_floor (BH_VALIDATION_MEMORY_FLOOR=0 skips it).",
            err=True,
        )
        raise typer.Exit(75) from None


def _admit_disk(cfg: dict) -> dict:
    """Refuse to start, exit 2, when a filesystem a run writes is below its free-space floor."""
    # Free the uv cache's per-tree workspace builds first when the cache filesystem is low
    # (bh-kybeap), so a recoverable shortage is reclaimed rather than refused.  Only on a quiet
    # host: every slot here is taken for the clean, and a held one defers it (bh-55z75u.3).
    reclaim = validation_uv_reclaim.maybe_reclaim(
        cfg, statvfs=_statvfs, slot_root=slot_root(), echo=lambda line: typer.echo(line, err=True)
    )
    try:
        record = validation_disk.admit(cfg, statvfs=_statvfs)
        if reclaim is not None:
            record["uv_reclaim"] = reclaim
        return record
    except validation_disk.DiskFloorBreach as exc:
        refusal = _disk_refusal(exc)
        typer.echo(refusal.message, err=True)
        raise typer.Exit(refusal.exit_code) from None


def _disk_refusal(exc: validation_disk.DiskFloorBreach) -> Refusal:
    return Refusal(
        f"✗ validation not started: {exc}. {validation_disk.hint()} Tune "
        "work.validation_disk (BH_VALIDATION_DISK_FLOOR=0 skips it).",
        2,
    )


def admission_refusal(cfg: dict, entry=None) -> Refusal | None:
    """What :func:`host_slot` would refuse with right now, or None (bh-fb9e9r).

    Covers every refusal that needs no wait: a filesystem below its floor and a setting that does
    not parse. The uv cache is reclaimed first, exactly as :func:`host_slot` does, so a shortage
    it can clear is not reported. A full slot only queues, and the memory floor refuses only after
    a wait, so neither is a refusal yet.
    """
    try:
        validation_uv_reclaim.maybe_reclaim(
            cfg,
            statvfs=_statvfs,
            slot_root=slot_root(),
            echo=lambda line: typer.echo(line, err=True),
        )
        validation_disk.admit(cfg, statvfs=_statvfs)
        configured_slots(cfg, entry)
        validation_memory.settings(cfg)
    except validation_disk.DiskFloorBreach as exc:
        return _disk_refusal(exc)
    except ValueError as exc:
        return Refusal(f"✗ validation not started: {exc}", 2)
    return None


def _statvfs(path: str):
    """Indirection so tests inject a fake disk without touching the real ones."""
    return os.statvfs(path)


def slot_root() -> Path:
    """A user/host-scoped root, deliberately unrelated to a hive or TMPDIR."""
    override = os.environ.get("BH_VALIDATION_SLOT_ROOT")
    if override:
        return Path(override)
    return Path(platformdirs.user_cache_dir("beadhive")) / "validation-slots"


def configured_slots(cfg: dict, entry=None) -> int:
    """Resolve one host capacity; hive-local entry overlays are intentionally ignored."""
    raw = os.environ.get("BH_VALIDATION_SLOTS")
    if raw is None:
        work = cfg.get("work") if isinstance(cfg, dict) else None
        raw = work.get("validation_slots", 1) if isinstance(work, dict) else 1
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("validation slots must be a non-negative integer") from exc
    if value < 0:
        raise ValueError("validation slots must be a non-negative integer")
    return value


def _attributes(entry, phase: str) -> dict[str, str]:
    """The deliberately bounded admission metric dimensions."""
    return {
        "bh.hive": str((entry or {}).get("prefix") or ""),
        "bh.work.phase": phase,
    }


@contextlib.contextmanager
def host_slot(cfg: dict, entry=None, *, phase: str = "validation", root: Path | None = None):
    """Block until one counting-semaphore permit is held; zero disables admission.

    Once a permit is held (or admission is disabled), admission also waits for host
    ``MemAvailable`` to reach ``work.validation_memory.admission_floor`` and records that wait
    on the permit (bh-jg7fy).  The wait never acquires a second permit.

    The lock files are stable kernel-lock rendezvous points, not ownership records.  Queue and
    admission facts are emitted through the existing telemetry surface and the authoritative
    execution/use records; no parallel scheduler state is introduced here.
    """
    from .hq_authority_expiry import warn_if_expiring

    warn_if_expiring()  # before the gate starts, so a long gate is not fenced mid-run
    disk = _admit_disk(cfg)  # before any slot or wait: a full disk never queues
    slots = configured_slots(cfg, entry)
    if slots == 0:
        permit = Permit(-1, 0.0, _admit_memory(cfg), validation_records.load_snapshot(), disk)
        otel.record_validation_queue_wait(0.0, _attributes(entry, phase))
        otel.count_validation_admitted(_attributes(entry, phase))
        typer.echo("  → validation admission disabled; executing without a host slot")
        yield permit
        return
    root = slot_root() if root is None else Path(root)
    root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    announced = False
    while True:
        for index in range(slots):
            handle = (root / f"slot-{index}").open("a+")
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                handle.close()
                continue
            try:
                queue_seconds = time.monotonic() - started
                permit = Permit(
                    index,
                    queue_seconds,
                    _admit_memory(cfg),
                    validation_records.load_snapshot(),
                    disk,
                )
                attrs = _attributes(entry, phase)
                otel.record_validation_queue_wait(permit.queue_seconds, attrs)
                otel.count_validation_admitted(attrs)
                memory_wait = (permit.memory or {}).get("wait_seconds") or 0.0
                waited = f" and {memory_wait:.1f}s for memory" if memory_wait else ""
                typer.echo(
                    f"  → validation admitted to host slot {index + 1}/{slots} "
                    f"after {permit.queue_seconds:.3f}s{waited}; executing"
                )
                yield permit
                return
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()
        if not announced:
            typer.echo(f"  → queued for validation slot (host capacity {slots})")
            announced = True
        time.sleep(0.05)


@contextlib.contextmanager
def identity_lock(
    hive: str | Path,
    tree: str,
    command_hash: str,
    *,
    root: Path | None = None,
    blocking: bool = True,
):
    """Serialize one hive/tree/command identity without consuming a host permit.

    ``blocking=False`` never waits: entering raises :class:`IdentityBusy` when any other open
    file description (this process's included) holds the identity's lock."""
    lock_root = (slot_root() / "identities") if root is None else Path(root)
    lock_root.mkdir(parents=True, exist_ok=True)
    hive_key = str(Path(hive).resolve())
    key = hashlib.sha256(f"{hive_key}\0{tree}\0{command_hash}".encode()).hexdigest()
    handle = (lock_root / key).open("a+")
    mode = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
    try:
        try:
            fcntl.flock(handle.fileno(), mode)
        except BlockingIOError:
            raise IdentityBusy(f"identity {key[:12]} is held") from None
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


class FlockHostSlots:
    """The validation-admission port over today's file-lock host slots.

    ``root`` (default: :func:`slot_root`, resolved per call) holds the ``slot-<n>`` permit files;
    identity locks live under ``<root>/identities``.  Every method calls this module's functions
    by name at call time, so the adapter is exactly today's behaviour.
    """

    def __init__(self, root: Path | None = None) -> None:
        self._root = None if root is None else Path(root)

    def configured_slots(self, cfg, entry=None) -> int:
        return configured_slots(cfg, entry)

    def host_slot(self, cfg, entry=None, *, phase: str = "validation"):
        if self._root is None:
            return host_slot(cfg, entry, phase=phase)
        return host_slot(cfg, entry, phase=phase, root=self._root)

    def refusal(self, cfg, entry=None) -> Refusal | None:
        return admission_refusal(cfg, entry)

    def identity_lock(self, hive: str | Path, tree: str, command_hash: str, *, blocking=True):
        wait = {} if blocking else {"blocking": False}
        if self._root is None:
            return identity_lock(hive, tree, command_hash, **wait)
        return identity_lock(hive, tree, command_hash, root=self._root / "identities", **wait)
