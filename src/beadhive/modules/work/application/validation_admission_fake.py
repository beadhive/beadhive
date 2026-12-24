"""An in-memory :class:`ValidationAdmission` for tests (bh-62a5yj): no files, no clock, no env.

:class:`InMemoryAdmission` keeps the port's contract with a counting semaphore and one lock per
identity, all in-process.  Its capacity is the ``slots`` it was built with; it reads neither
``cfg`` nor ``BH_VALIDATION_SLOTS`` (resolving those is the flock adapter's job).  Every enter and
exit is appended to :attr:`InMemoryAdmission.events` in order, so a test can assert lock ordering
and "no second permit" without patching a real adapter.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..contracts.validation_admission import IdentityBusy, Permit, Refusal

__all__ = ["InMemoryAdmission"]


class InMemoryAdmission:
    """A :class:`~..contracts.validation_admission.ValidationAdmission` held in memory."""

    def __init__(self, slots: int = 1) -> None:
        if slots < 0:
            raise ValueError("validation slots must be a non-negative integer")
        self.slots = slots
        #: What :meth:`refusal` answers; a test sets it to make the host refuse up front.
        self.refuses: Refusal | None = None
        #: ``(event, detail)`` in the order they happened: ``host-enter``/``host-exit`` carry
        #: ``(phase, slot)``, ``identity-enter``/``identity-exit`` carry the identity key, and so
        #: does ``identity-busy``: a non-blocking ``identity_lock`` that found it held.
        self.events: list[tuple[str, Any]] = []
        self._state = threading.Condition()
        self._held: set[int] = set()
        self._identities: dict[tuple[str, str, str], threading.Lock] = {}

    @property
    def held(self) -> int:
        """How many host permits are held right now."""
        with self._state:
            return len(self._held)

    def configured_slots(self, cfg: Mapping[str, Any], entry: Any = None) -> int:
        return self.slots

    @contextmanager
    def host_slot(
        self, cfg: Mapping[str, Any], entry: Any = None, *, phase: str = "validation"
    ) -> Iterator[Permit]:
        if self.slots == 0:
            self._record("host-enter", (phase, -1))
            try:
                yield Permit(-1, 0.0)
            finally:
                self._record("host-exit", (phase, -1))
            return
        with self._state:
            while len(self._held) >= self.slots:
                self._state.wait()
            index = min(set(range(self.slots)) - self._held)
            self._held.add(index)
            self.events.append(("host-enter", (phase, index)))
        try:
            yield Permit(index, 0.0)
        finally:
            with self._state:
                self._held.discard(index)
                self.events.append(("host-exit", (phase, index)))
                self._state.notify_all()

    def refusal(self, cfg: Mapping[str, Any], entry: Any = None) -> Refusal | None:
        return self.refuses

    @contextmanager
    def identity_lock(
        self, hive: str | Path, tree: str, command_hash: str, *, blocking: bool = True
    ) -> Iterator[None]:
        key = (str(hive), tree, command_hash)
        with self._state:
            lock = self._identities.setdefault(key, threading.Lock())
        if not lock.acquire(blocking=blocking):
            self._record("identity-busy", key)
            raise IdentityBusy(f"identity {key} is held")
        try:
            self._record("identity-enter", key)
            try:
                yield
            finally:
                self._record("identity-exit", key)
        finally:
            lock.release()

    def _record(self, event: str, detail: Any) -> None:
        with self._state:
            self.events.append((event, detail))
