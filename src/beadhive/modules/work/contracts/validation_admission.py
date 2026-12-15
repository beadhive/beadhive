"""The validation-admission port (bh-62a5yj): host permits and exact-identity serialization.

A :class:`ValidationAdmission` answers three things for the validation lifecycle, and no others:

* ``configured_slots(cfg, entry)`` is the host's capacity: how many permits ``host_slot`` can
  hand out at once.  ``0`` disables admission, so ``host_slot`` admits every caller at once.
* ``host_slot(cfg, entry, phase=...)`` is a context manager that blocks until one host permit
  is held, yields its :class:`Permit`, and releases the permit on exit.
* ``identity_lock(hive, tree, command_hash)`` is a context manager that serializes one
  hive/tree/command identity WITHOUT taking a host permit.

Three ordering rules belong to the contract, because the callers rely on them:

* **Identity before host.**  A caller that needs both takes the identity lock first, so
  followers of the same key wait without holding scarce capacity.
* **No nested permit.**  A caller already running under a permit (``bh work check`` holding one
  across its whole lifecycle) takes the identity lock only, never a second ``host_slot``: two
  parallel checks that each held one of two permits would otherwise wait for each other forever
  (bh-cesc7).
* **A remote placement holds identity, never a host slot** (bh-nzyd59, routing ADR item 8).  A
  gate key placed on a remote backend holds its identity lock for the placement's lifetime and
  no permit.  If the key falls back to a local run it takes ``host_slot`` before running and
  never re-enters the identity lock it already holds.  The seam's ``remote_placement`` holds
  the lock through ``identity_lock``, so every adapter keeps this rule without a new method.

The only production adapter is today's file-lock host slots, ``FlockHostSlots`` in the root
module ``beadhive.validation_admission``; ``beadhive.validation_admission_port`` selects it
and is the only module that imports it.  The in-memory adapter for tests is
:class:`~beadhive.modules.work.application.validation_admission_fake.InMemoryAdmission`.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

__all__ = ["Permit", "ValidationAdmission"]


@dataclass(frozen=True)
class Permit:
    """One held host permit and the admission facts recorded when it was granted."""

    #: The permit's index, ``0..slots-1``; ``-1`` when admission is disabled (no permit held).
    slot: int
    queue_seconds: float
    #: The MemAvailable admission-floor record (bh-jg7fy); None only for hand-built permits.
    memory: dict | None = None
    #: The 1- and 5-minute host load average when the permit was granted.
    load: dict | None = None
    #: The free-disk floor record (bh-0mif2a); None only for hand-built permits.
    disk: dict | None = None

    @property
    def wait_seconds(self) -> float:
        """Queue wait plus any memory-floor wait: command start to admission."""
        return self.queue_seconds + float((self.memory or {}).get("wait_seconds") or 0.0)


@runtime_checkable
class ValidationAdmission(Protocol):
    """Host admission for validation runs; see the module docstring for the contract."""

    def configured_slots(self, cfg: Mapping[str, Any], entry: Any = None) -> int:
        """The host capacity; hive-local entry overlays never change it."""
        ...

    def host_slot(
        self, cfg: Mapping[str, Any], entry: Any = None, *, phase: str = "validation"
    ) -> AbstractContextManager[Permit]:
        """Block until one host permit is held; yield it and release it on exit."""
        ...

    def identity_lock(
        self, hive: str | Path, tree: str, command_hash: str
    ) -> AbstractContextManager[None]:
        """Serialize one hive/tree/command identity without consuming a host permit."""
        ...
