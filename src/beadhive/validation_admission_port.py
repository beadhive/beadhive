"""The root's one access point to the validation-admission port (bh-62a5yj).

Every validation lifecycle reaches host admission through :func:`admission`, typed as the port
:class:`~beadhive.modules.work.contracts.validation_admission.ValidationAdmission`.  This is the
one place that names an adapter: today that is
:class:`beadhive.validation_admission.FlockHostSlots`, the file-lock host slots
(``BH_VALIDATION_SLOTS`` / ``work.validation_slots``), and no other module imports
:mod:`beadhive.validation_admission` (``tests/test_validation_admission_port.py`` holds that).
A later adapter (the validation broker, or a remote identity lock) is swapped in here instead
of at the call sites.

**Remote placements (bh-nzyd59, routing ADR item 8).**  :func:`remote_placement` holds one
identity lock for a gate key placed on a remote backend and never a host slot.  While this
process holds one, :func:`admission` answers the adapter wrapped so that ``identity_lock`` of a
held identity is already satisfied: a key that falls back to a local run takes its host slot
before running and never re-enters the identity it holds (a second ``flock`` of the same file
from this process would wait on itself forever).  With no placement held, :func:`admission`
answers the adapter itself, so a gate with no remote placement is admitted exactly as before.

**One lock order (bh-3rag90.4): identity before host slot.**  ``bh work check`` holds a host
permit across its whole lifecycle (:func:`hold_host_slot`, a :class:`HostPermit`), so it
cannot take the identities of its keys first.  :func:`hold_identities` is how such a gate takes
them: every identity at once, in ``command_hash`` order, without waiting while it holds the
permit.  When one is busy it releases what it took and gives its permit back
(:meth:`HostPermit.released`), waits for the identities, and takes a permit again: identity,
then host, as every other path (the reuse path, a remote placement and its local fallback).
It yields whether it waited, so the gate re-observes its keys before it dispatches them.

The order is asserted: while a thread holds a :class:`HostPermit`, :func:`admission` answers a
wrapper that raises :class:`LockOrderViolation` when that thread asks to WAIT for an identity
it does not hold, or for a second host permit (bh-cesc7), instead of deadlocking.  A thread that
holds no lifecycle permit is never refused anything.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from . import validation_admission as _flock
from .modules.work.contracts.validation_admission import (
    IdentityBusy,
    Permit,
    Refusal,
    ValidationAdmission,
)

__all__ = [
    "HostPermit",
    "IdentityBusy",
    "LockOrderViolation",
    "Permit",
    "Refusal",
    "ValidationAdmission",
    "admission",
    "held_host_permit",
    "hold_host_slot",
    "hold_identities",
    "host_slots_at",
    "remote_placement",
    "slot_root",
    "use_admission",
]

_DEFAULT: ValidationAdmission = _flock.FlockHostSlots()
_override: ValidationAdmission | None = None


class LockOrderViolation(RuntimeError):
    """A thread holding a lifecycle host permit asked to wait for an identity or a second permit.

    Raised instead of waiting, because the wait could deadlock against a gate that holds the
    identity and waits for the permit (bh-3rag90.4), or against itself (bh-cesc7)."""


@dataclass(frozen=True)
class _Hold:
    #: The thread that took the identity.
    thread: int
    #: True for a gate's :func:`hold_identities`, False for a :func:`remote_placement`.
    gate: bool


#: Identities this process holds through the seam (a remote placement or a gate's
#: :func:`hold_identities`), each with the thread that took it.
_held: dict[tuple[str, str, str], _Hold] = {}
_held_guard = threading.Lock()
#: ``_local.permits``: the :class:`HostPermit` leases the current thread holds, innermost last.
_local = threading.local()


def _adapter() -> ValidationAdmission:
    return _DEFAULT if _override is None else _override


def admission() -> ValidationAdmission:
    """The adapter in force for this process: the flock host slots unless one is swapped in.

    While this process holds an identity through the seam, or this thread holds a
    :class:`HostPermit`, the adapter is answered wrapped: held identities are not locked again,
    and the lock order is asserted (module docstring)."""
    adapter = _adapter()
    return _Ordered(adapter) if _held or _permits() else adapter


def slot_root() -> Path:
    """The host's validation slot directory (``BH_VALIDATION_SLOT_ROOT`` or the user cache).

    Host-scoped state beside the slots (the local broker's published queues, bh-1473w0) lives
    under it, so it follows the same override and the same sandbox in tests."""
    return _flock.slot_root()


def host_slots_at(root: Path) -> ValidationAdmission:
    """The default flock adapter with its lock files under ``root`` instead of the host root.

    For a caller that owns an isolated slot directory (the broker's slots engine and its tests).
    """
    return _flock.FlockHostSlots(root)


@contextmanager
def use_admission(adapter: ValidationAdmission) -> Iterator[ValidationAdmission]:
    """Make ``adapter`` the one :func:`admission` answers inside the block, then restore."""
    global _override
    previous = _override
    _override = adapter
    try:
        yield adapter
    finally:
        _override = previous


def _identity(hive: str | Path, tree: str, command_hash: str) -> tuple[str, str, str]:
    return str(Path(hive).resolve()), tree, command_hash


@contextmanager
def remote_placement(hive: str | Path, tree: str, command_hash: str) -> Iterator[None]:
    """Hold one hive/tree/command identity for a remote gate placement, and no host slot.

    Blocks while another placement or local run holds the identity (from any process), so two
    remote gates for one identity run one after the other.  The lock is the adapter's own
    identity lock, released on exit, or by the kernel with its descriptor when the owning
    process dies.  Inside the block, :func:`admission`'s ``identity_lock`` of this identity is
    already held for every thread of this process: a local fallback of the key takes only its
    host slot.  Entering it again from the thread that holds it is a caller bug and raises
    ``RuntimeError`` rather than waiting on itself.

    Inside a gate's :func:`hold_identities` of the same identity the placement takes nothing: the
    gate already holds it, before any host permit.

    Caveat: the held-identity bypass is process-wide (``_held`` is module state), so every
    thread of the process skips the lock of a held identity.  That is fine for one gate per CLI
    process; it is not a per-gate isolation boundary for several gates in one process.
    """
    identity = _identity(hive, tree, command_hash)
    with _held_guard:
        hold = _held.get(identity)
        if hold is not None and not hold.gate and hold.thread == threading.get_ident():
            raise RuntimeError(f"this thread already holds the remote placement of {identity}")
    if hold is not None and hold.gate:
        yield  # the gate placing it already holds the identity (hold_identities)
        return
    with _adapter().identity_lock(hive, tree, command_hash):
        with _held_guard:
            _held[identity] = _Hold(threading.get_ident(), gate=False)
        try:
            yield
        finally:
            with _held_guard:
                _held.pop(identity, None)


def _permits() -> list[HostPermit]:
    permits = getattr(_local, "permits", None)
    if permits is None:
        permits = _local.permits = []
    return permits


def held_host_permit() -> HostPermit | None:
    """The innermost lifecycle permit (:func:`hold_host_slot`) this thread holds, or None."""
    permits = _permits()
    return permits[-1] if permits else None


class HostPermit:
    """One host permit a gate holds across its lifecycle, which it can give back while it waits.

    Reads like the :class:`Permit` it currently holds (``slot``, ``queue_seconds``, ``memory``,
    ``load``, ``disk``, ``wait_seconds``), so a caller that records the admission of a run reads
    the permit in force when the run starts.  Made only by :func:`hold_host_slot`; only the
    thread that made it may give it back (:meth:`released`)."""

    def __init__(self, adapter: ValidationAdmission, cfg, entry, phase: str) -> None:
        self._adapter = adapter
        self._cfg = cfg
        self._entry = entry
        self.phase = phase
        self.owner = threading.get_ident()
        self._held: ExitStack | None = None
        self.permit: Permit | None = None
        #: How many times the gate gave its permit back to wait for an identity.
        self.releases = 0

    def _acquire(self) -> None:
        stack = ExitStack()
        self.permit = stack.enter_context(
            self._adapter.host_slot(self._cfg, self._entry, phase=self.phase)
        )
        self._held = stack

    def _release(self) -> None:
        held, self._held, self.permit = self._held, None, None
        if held is not None:
            held.close()

    @property
    def holding(self) -> bool:
        """Whether the permit is held right now (it is not while it is given back)."""
        return self._held is not None

    @contextmanager
    def released(self) -> Iterator[None]:
        """Give the permit back for the block, then take one again (identity before host).

        The permit is taken again only when the block completes: an exception (an interrupt
        while waiting) leaves it released, so unwinding never waits for capacity."""
        if threading.get_ident() != self.owner:
            raise LockOrderViolation(
                "a thread running under another thread's host permit cannot give it back to "
                "wait for an identity; the gate must hold its identities before it dispatches"
            )
        self._release()
        self.releases += 1
        yield
        self._acquire()

    def _current(self) -> Permit:
        if self.permit is None:
            raise RuntimeError("the host permit is not held")
        return self.permit

    @property
    def slot(self) -> int:
        return self._current().slot

    @property
    def queue_seconds(self) -> float:
        return self._current().queue_seconds

    @property
    def memory(self) -> dict | None:
        return self._current().memory

    @property
    def load(self) -> dict | None:
        return self._current().load

    @property
    def disk(self) -> dict | None:
        return self._current().disk

    @property
    def wait_seconds(self) -> float:
        return self._current().wait_seconds


@contextmanager
def hold_host_slot(cfg, entry=None, *, phase: str = "validation") -> Iterator[HostPermit]:
    """Hold one host permit across a gate's lifecycle (``bh work check``) as a :class:`HostPermit`.

    While it is held, this thread may not wait for an identity or take a second permit through
    :func:`admission` (:class:`LockOrderViolation`); its identities come from
    :func:`hold_identities`."""
    if held_host_permit() is not None:
        raise LockOrderViolation("this thread already holds a host permit (bh-cesc7)")
    lease = HostPermit(_adapter(), cfg, entry, phase)
    lease._acquire()
    _permits().append(lease)
    try:
        yield lease
    finally:
        _permits().remove(lease)
        lease._release()


@contextmanager
def hold_identities(
    hive: str | Path,
    tree: str,
    command_hashes: Iterable[str],
    *,
    permit: object | None = None,
) -> Iterator[bool]:
    """Hold every identity of one gate, in ``command_hash`` order; yield whether it waited.

    Identities this process already holds through the seam are skipped.  The rest are taken
    without waiting first.  If one is busy, the ones taken are released and the gate waits for
    all of them in order, holding no host permit while it waits: the lifecycle permit (``permit``
    when it is a :class:`HostPermit`, else the one this thread holds) is given back for the wait
    and taken again after it.  A thread running under another thread's permit cannot give it
    back: a busy identity there is a :class:`LockOrderViolation`, never a wait.

    Every other thread of this process then finds the identities held (:func:`admission`), so
    a side-by-side key or a remote placement of the gate takes nothing more."""
    lease = permit if isinstance(permit, HostPermit) else held_host_permit()
    keyed = [(hash_, _identity(hive, tree, hash_)) for hash_ in sorted(set(command_hashes))]
    wanted = [(hash_, key) for hash_, key in keyed if key not in _held]
    adapter = _adapter()
    stack = ExitStack()
    waited = False
    try:
        try:
            for hash_, _key in wanted:
                stack.enter_context(adapter.identity_lock(hive, tree, hash_, blocking=False))
        except IdentityBusy:
            stack.close()
            if lease is not None and lease.owner != threading.get_ident():
                raise LockOrderViolation(
                    f"identity {hash_[:12]} of tree {str(tree)[:12]} is busy and this thread "
                    "runs under another thread's host permit"
                ) from None
            waited = True
            with lease.released() if lease is not None else nullcontext():
                for hash_, _key in wanted:
                    stack.enter_context(adapter.identity_lock(hive, tree, hash_))
        with _held_guard:
            for _hash, key in wanted:
                _held[key] = _Hold(threading.get_ident(), gate=True)
        try:
            yield waited
        finally:
            with _held_guard:
                for _hash, key in wanted:
                    _held.pop(key, None)
    finally:
        stack.close()


class _Ordered:
    """``adapter`` with this process's held identities already taken and the order asserted."""

    def __init__(self, adapter: ValidationAdmission) -> None:
        self._adapter = adapter

    def configured_slots(self, cfg, entry=None) -> int:
        return self._adapter.configured_slots(cfg, entry)

    def host_slot(self, cfg, entry=None, *, phase: str = "validation"):
        if held_host_permit() is not None:
            raise LockOrderViolation(
                f"no nested permit: this thread holds a host permit and asked for another "
                f"({phase}, bh-cesc7)"
            )
        return self._adapter.host_slot(cfg, entry, phase=phase)

    def refusal(self, cfg, entry=None) -> Refusal | None:
        return self._adapter.refusal(cfg, entry)

    def identity_lock(
        self, hive: str | Path, tree: str, command_hash: str, *, blocking: bool = True
    ) -> AbstractContextManager[None]:
        if _identity(hive, tree, command_hash) in _held:
            return nullcontext()
        if blocking and held_host_permit() is not None:
            raise LockOrderViolation(
                "identity before host slot: this thread holds a host permit and asked to wait "
                f"for identity {command_hash[:12]} of tree {str(tree)[:12]}; take it with "
                "hold_identities before dispatching"
            )
        if blocking:
            return self._adapter.identity_lock(hive, tree, command_hash)
        return self._adapter.identity_lock(hive, tree, command_hash, blocking=False)
