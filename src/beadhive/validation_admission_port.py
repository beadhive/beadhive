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
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path

from . import validation_admission as _flock
from .modules.work.contracts.validation_admission import Permit, ValidationAdmission

__all__ = [
    "Permit",
    "ValidationAdmission",
    "admission",
    "host_slots_at",
    "remote_placement",
    "use_admission",
]

_DEFAULT: ValidationAdmission = _flock.FlockHostSlots()
_override: ValidationAdmission | None = None

#: Identities a remote placement of this process holds, each with the thread that took it.
_held: dict[tuple[str, str, str], int] = {}
_held_guard = threading.Lock()


def _adapter() -> ValidationAdmission:
    return _DEFAULT if _override is None else _override


def admission() -> ValidationAdmission:
    """The adapter in force for this process: the flock host slots unless one is swapped in.

    While a :func:`remote_placement` is held, the adapter is answered wrapped so that its held
    identities are not locked again (module docstring)."""
    adapter = _adapter()
    return _HeldIdentities(adapter) if _held else adapter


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

    Caveat: the held-identity bypass is process-wide (``_held`` is module state), so every
    thread of the process skips the lock of a held identity.  That is fine for one gate per CLI
    process; it is not a per-gate isolation boundary for several gates in one process.
    """
    identity = _identity(hive, tree, command_hash)
    with _held_guard:
        if _held.get(identity) == threading.get_ident():
            raise RuntimeError(f"this thread already holds the remote placement of {identity}")
    with _adapter().identity_lock(hive, tree, command_hash):
        with _held_guard:
            _held[identity] = threading.get_ident()
        try:
            yield
        finally:
            with _held_guard:
                _held.pop(identity, None)


class _HeldIdentities:
    """``adapter`` with the identities this process's remote placements hold already taken."""

    def __init__(self, adapter: ValidationAdmission) -> None:
        self._adapter = adapter

    def configured_slots(self, cfg, entry=None) -> int:
        return self._adapter.configured_slots(cfg, entry)

    def host_slot(self, cfg, entry=None, *, phase: str = "validation"):
        return self._adapter.host_slot(cfg, entry, phase=phase)

    def identity_lock(
        self, hive: str | Path, tree: str, command_hash: str
    ) -> AbstractContextManager[None]:
        if _identity(hive, tree, command_hash) in _held:
            return nullcontext()
        return self._adapter.identity_lock(hive, tree, command_hash)
