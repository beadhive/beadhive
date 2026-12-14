"""The root's one access point to the validation-admission port (bh-62a5yj).

Every validation lifecycle reaches host admission through :func:`admission`, typed as the port
:class:`~beadhive.modules.work.contracts.validation_admission.ValidationAdmission`.  This is the
one place that names an adapter: today that is
:class:`beadhive.validation_admission.FlockHostSlots`, the file-lock host slots
(``BH_VALIDATION_SLOTS`` / ``work.validation_slots``), and no other module imports
:mod:`beadhive.validation_admission` (``tests/test_validation_admission_port.py`` holds that).
A later adapter (the validation broker, or a remote identity lock) is swapped in here instead
of at the call sites.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import validation_admission as _flock
from .modules.work.contracts.validation_admission import Permit, ValidationAdmission

__all__ = [
    "Permit",
    "ValidationAdmission",
    "admission",
    "host_slots_at",
    "use_admission",
]

_DEFAULT: ValidationAdmission = _flock.FlockHostSlots()
_override: ValidationAdmission | None = None


def admission() -> ValidationAdmission:
    """The adapter in force for this process: the flock host slots unless one is swapped in."""
    return _DEFAULT if _override is None else _override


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
