"""The validation-admission port (bh-62a5yj): host permits and exact-identity serialization.

A :class:`ValidationAdmission` answers four things for the validation lifecycle, and no others:

* ``configured_slots(cfg, entry)`` is the host's capacity: how many permits ``host_slot`` can
  hand out at once.  ``0`` disables admission, so ``host_slot`` admits every caller at once.
* ``host_slot(cfg, entry, phase=...)`` is a context manager that blocks until one host permit
  is held, yields its :class:`Permit`, and releases the permit on exit.
* ``refusal(cfg, entry)`` says, without waiting and without taking a permit, whether
  ``host_slot`` would refuse outright right now (bh-fb9e9r). ``None`` promises nothing: the
  host can change before the permit is asked for, and a wait may still end in a refusal.
* ``identity_lock(hive, tree, command_hash, blocking=True)`` is a context manager that
  serializes one hive/tree/command identity WITHOUT taking a host permit.  With
  ``blocking=False`` it never waits: entering it raises :class:`IdentityBusy` when another
  holder has the identity.

**One lock order (bh-3rag90.4): an identity lock always comes before a host permit.**  No
caller ever WAITS for an identity while it holds a host permit.  Every path keeps it:

* **Identity before host.**  A caller that needs both takes the identity lock first, so
  followers of the same key wait without holding scarce capacity (the reuse path of
  ``clean_checkout``: submit, merge, finish, land).
* **No nested permit.**  A caller already running under a permit (``bh work check`` holding one
  across its whole lifecycle) never takes a second ``host_slot``: two parallel checks that each
  held one of two permits would otherwise wait for each other forever (bh-cesc7).
* **A gate under a lifecycle permit takes its identities without waiting, or gives the permit
  back while it waits.**  ``bh work check`` holds its permit before it knows which keys it
  runs, so it cannot take their identities first.  Before it dispatches anything it takes every
  identity it will run, in ``command_hash`` order, with ``blocking=False``.  If one is busy it
  releases what it took, releases its permit, waits for the identities in the same order, and
  only then takes a permit again: from the host's view that is identity, then host.  A gate
  that waited re-observes its keys before it dispatches, so it reuses the verdict the other
  gate just wrote instead of acting on the routing snapshot it took before the wait.  Every
  key of the gate (sequential, side by side, a remote placement and its local fallback) then
  finds its identity already held.
* **A remote placement holds identity, never a host slot** (bh-nzyd59, routing ADR item 8).  A
  gate key placed on a remote backend holds its identity lock for the placement's lifetime and
  no permit.  If the key falls back to a local run it takes ``host_slot`` before running and
  never re-enters the identity lock it already holds.  The seam's ``remote_placement`` holds
  the lock through ``identity_lock``, so every adapter keeps this rule without a new method.

The root seam asserts the order at run time: a thread holding a lifecycle permit that asks to
wait for an identity, or for a second permit, gets ``LockOrderViolation`` instead of a
deadlock (``beadhive.validation_admission_port``).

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

__all__ = ["IdentityBusy", "Permit", "Refusal", "ValidationAdmission"]


class IdentityBusy(RuntimeError):
    """A non-blocking ``identity_lock`` found the identity held by another holder."""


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


@dataclass(frozen=True)
class Refusal:
    """Why ``host_slot`` would refuse to admit a run right now, and the exit code it would use."""

    message: str
    exit_code: int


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

    def refusal(self, cfg: Mapping[str, Any], entry: Any = None) -> Refusal | None:
        """The refusal ``host_slot`` would raise right now, or None; waits for nothing."""
        ...

    def identity_lock(
        self, hive: str | Path, tree: str, command_hash: str, *, blocking: bool = True
    ) -> AbstractContextManager[None]:
        """Serialize one hive/tree/command identity without consuming a host permit.

        ``blocking=False`` never waits: entering raises :class:`IdentityBusy` when the identity
        is held elsewhere."""
        ...
