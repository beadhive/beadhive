"""The route ledger, capacity, orphan handling, circuit breaker and producer cross-check.

Routing ADR D6 and D7 (failure-mode rows 2, 9-13, 16, 18, 27).  The router
(:mod:`.validation_routing`) is pure; everything it must not do lives here: one JSON file per
open remote request under ``<root>/<backend>/<job>.json`` (``<root>`` is
``<git-private>/validation/routes``), host-wide, written atomically under one ``flock``.

* **Ledger.**  :meth:`RouteLedger.open` records a request's :class:`RunRef`, entry type,
  purpose, owner (pid + start token of the requesting ``bh``), keys and job count;
  :meth:`RouteLedger.close` deletes it.  :meth:`RouteLedger.in_flight` is the router's capacity
  input: the jobs of the requests that still hold backend capacity, per entry, shard and collect
  jobs included (:attr:`LedgerEntry.holds_capacity`).  A released request whose run was never
  observed holds none, so it can never fill an entry for good.
* **Capacity skips.**  :meth:`RouteLedger.record_capacity_skip` keeps the last ``at capacity
  N/M`` reason per entry in ``<root>/.capacity-skips.json``, where ``bh doctor``'s
  ``validation_routing`` section reads it (:func:`read_capacity_skips`); a gate's stderr is
  otherwise the only place a skip shows.
* **Circuit breaker.**  :meth:`RouteLedger.record_outcome` counts consecutive exit-75 results
  per remote entry; ``unhealthy_after`` of them mark the entry unhealthy for ``cooldown_s``.
  A pass, a genuine red and an advisory-only trust answer all show the backend worked, so they
  reset the count and never advance it.  After the cooldown the entry is healthy again with a
  fresh count.
* **Observation.**  :meth:`RouteLedger.observation` builds the router's
  :class:`~.validation_routing.Observation` from the persisted state plus the caller's own
  health probes (cached ``health_ttl_s`` by :class:`HealthCache`) and engine queue counts.
* **Orphans.**  :meth:`RouteLedger.reclaim` walks the ledger: an open entry whose owner is dead,
  or a released one (timeout, run not found, fail-fast), has its gate run cancelled through
  ``RemoteBackend.cancel`` (a backend that cannot cancel is recorded ``abandoned``); a shadow is
  left to finish.  Once a run is terminal its results go to the ``ingest`` callback (the
  advisory store, never the gate) and the entry is deleted, so nothing leaks across restarts.
  An entry older than ``max_age_s`` whose run never became terminal is dropped.  A released
  ``main-with-input`` entry whose run was never observed (no run id) is looked up by its
  correlation id ONCE its dispatch window has passed: found, it carries on as above (ingested
  once terminal); not found, it is ``retired`` with the reason recorded, instead of waiting for
  ``max_age_s``.
* **Producer cross-check.**  :func:`producer_problem` / :func:`attest_checked` compare a signed
  attestation's ``producer.backend`` / ``producer.type`` with the ledger entry BEFORE the trust
  seam's verifier runs; a mismatch is an ``Advisory`` (a post-execution 75, an identity failure).
* **Finish-exact** (trust ADR Amendment S1B).  An entry may record a finish candidate's M, P and
  C (:class:`LedgerEntry`); :meth:`RouteLedger.finish_exact_entries` is the scoped query of the
  shadow-suppression rule (1b.3 step 3), and :func:`attest_checked` keeps a verdict from moving
  into or out of ``finish-exact`` (F2) and hands the seam the entry's facts there (F1).

All clocks, process probes and backends are injected; nothing reads the environment.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from beadhive.modules.config.contracts import ValidationRoutingConfig

from ..contracts.remote_backend import (
    RemoteBackend,
    RemoteBackendError,
    RemoteCancelUnsupported,
    RemoteRunNotComplete,
    RemoteVerdict,
    RunRef,
)
from ..contracts.trust_seam import (
    Advisory,
    BackendEntry,
    Column,
    FinishCandidate,
    LedgerFacts,
    RemoteResult,
    TrustDecision,
    TrustPolicy,
)
from ..domain.remote_validation import is_object_id
from .validation_routing import Observation

__all__ = [
    "BREAKER_FILE",
    "CAPACITY_SKIPS_FILE",
    "DISPATCH_WINDOW_S",
    "CancelState",
    "HealthCache",
    "LedgerEntry",
    "Outcome",
    "Owner",
    "Reclaimed",
    "RouteLedger",
    "attest_checked",
    "current_owner",
    "gate_result_checked",
    "owner_alive",
    "owner_verifiable",
    "producer_problem",
    "read_capacity_skips",
    "run_binding_problem",
]

Purpose = Literal["gate", "shadow"]
#: A remote's contribution to the breaker: ``ok``, ``red`` and ``advisory`` show the backend
#: worked (reset); ``unknown`` is a counted exit 75 (pre- or post-execution).
Outcome = Literal["ok", "red", "advisory", "unknown"]
CancelState = Literal["none", "cancelled", "abandoned"]

BREAKER_FILE = ".breaker.json"
#: The last capacity skip per routing entry, beside the per-entry directories.
CAPACITY_SKIPS_FILE = ".capacity-skips.json"
#: How long after it was opened a never-observed dispatch may still show up in a run lookup,
#: for a backend that does not say (``dispatch_window_s``): reclaim looks it up only after this.
DISPATCH_WINDOW_S = 900.0
_LOCK_FILE = ".lock"
#: The exact-tree finish column (trust ADR Amendment S1B, 1b.1).
FINISH_EXACT = "finish-exact"
RELEASE_EXACT = "release-exact"
_EXACT_COLUMNS = (FINISH_EXACT, RELEASE_EXACT)
#: The dispatch shape whose requests a ``finish-exact`` entry can be (Amendment S1B, F1).
_MAIN_WITH_INPUT = "main-with-input"


# --- owners ------------------------------------------------------------------------------


class IngestDeferred(Exception):
    """:meth:`RouteLedger.reclaim`'s ``ingest`` could not read what it needs of a finished run:
    the entry is kept for a later pass, until ``max_age_s``."""


@dataclass(frozen=True)
class Owner:
    """The requesting ``bh``: its pid and a start token that survives pid reuse."""

    pid: int
    start: str

    def to_json(self) -> dict:
        return {"pid": self.pid, "start": self.start}

    @classmethod
    def from_json(cls, data: Mapping) -> Owner:
        return cls(pid=int(data["pid"]), start=str(data["start"]))


_UNAVAILABLE = "unavailable"


def _start_token(pid: int) -> str:
    """A token that differs when ``pid`` is reused: Linux ``/proc`` starttime, else (macOS and
    other BSDs) ``ps -o lstart=``.  ``unavailable`` when neither can be read."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        return f"linux:{raw[raw.rfind(')') + 2 :].split()[19]}"
    except (OSError, IndexError):
        pass
    try:
        done = subprocess.run(  # noqa: S603 -- fixed argv, integer pid
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return _UNAVAILABLE
    started = " ".join(done.stdout.split())
    return f"ps:{started}" if done.returncode == 0 and started else _UNAVAILABLE


def current_owner() -> Owner:
    return Owner(pid=os.getpid(), start=_start_token(os.getpid()))


def owner_alive(owner: Owner) -> bool:
    """Whether ``owner`` is still running: the pid exists and, where a start token can be read
    on both sides, it matches (a reused pid is a different process)."""
    try:
        os.kill(owner.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # exists, owned by someone else
    now = _start_token(owner.pid)
    return _UNAVAILABLE in (now, owner.start) or now == owner.start


def owner_verifiable(owner: Owner) -> bool:
    """Whether :func:`owner_alive` could compare start tokens for ``owner``.  When it cannot, a
    live pid might be a reused one, so ``reclaim`` lets ``max_age_s`` expire such an entry
    instead of trusting the pid for ever."""
    return _UNAVAILABLE not in (owner.start, _start_token(owner.pid))


# --- entries -----------------------------------------------------------------------------


def _ref_json(ref: RunRef) -> dict:
    return {
        "backend": ref.backend,
        "repository": ref.repository,
        "ref": ref.ref,
        "head_sha": ref.head_sha,
        "commit": ref.commit,
        "tree": ref.tree,
        "bead": ref.bead,
        "run_id": ref.run_id,
        "run_attempt": ref.run_attempt,
    }


@dataclass(frozen=True)
class LedgerEntry:
    """One open remote request.  ``ref.backend`` is the routing entry's name.

    ``state`` is ``open`` (its owner is running it) or ``released`` (the gate stopped waiting:
    timeout, run not found, fail-fast; the run is kept only to cancel and ingest it).
    ``cancel`` records what happened to a gate run an orphan pass or a release stopped.
    ``corr`` is the correlation id a ``main-with-input`` request was dispatched with (the trust
    seam binds the signed ``request.corr`` to it) and ``boundary`` the gate's column; both are
    optional (``None`` for a request that has neither), added by bh-71xzhx.

    ``merge`` / ``parent`` / ``container`` are a ``finish-exact`` request's M, P and C (trust ADR
    Amendment S1B, F1): all three or none, each an object id.  They are serialised under a
    ``candidate`` object only when set, so every other entry's file is exactly what it was, and
    an entry written before them still reads (as ``None``).
    """

    job: str
    ref: RunRef
    type: str
    purpose: Purpose
    owner: Owner
    keys: tuple[str, ...]
    jobs: int
    opened_at: float
    state: Literal["open", "released"] = "open"
    reason: str = ""
    cancel: CancelState = "none"
    corr: str | None = None
    boundary: str | None = None
    merge: str | None = None
    parent: str | None = None
    container: str | None = None
    #: A request sent at submit for a predicted merge tree (trust ADR Amendment PE.4): released
    #: and ``abandoned`` at once, and attested when an orphan pass ingests it.  Serialised only
    #: when set.
    predicted: bool = False
    #: The shard count each key was asked for, as ``(key, count)``: what the ingest of a
    #: predicted request checks the fetched shards against.  Serialised with ``predicted``.
    shards: tuple[tuple[str, int], ...] = ()

    def __post_init__(self) -> None:
        parts = (self.merge, self.parent, self.container)
        if any(part is not None for part in parts) and not all(is_object_id(p) for p in parts):
            raise ValueError("a ledger entry records M, P and C together, as object ids")

    @property
    def name(self) -> str:
        return self.ref.backend

    @property
    def observed(self) -> bool:
        """Whether the run behind this request was ever found (the ledger holds its run id)."""
        return self.ref.run_id is not None

    @property
    def holds_capacity(self) -> bool:
        """Whether this request still occupies its backend's capacity.

        An ``open`` request does: its owner is waiting on it, whether or not its run has been
        found yet (a ``candidate-ref`` run is found by polling).  A ``released`` one does only
        while its run can still be running: the run was observed (it has a run id) and no cancel
        was sent for it -- a released shadow keeps running until reclaim sees it terminal.  A
        released request whose run was never observed holds nothing the ledger can account for:
        counting it would fill the entry until the ``max_age_s`` prune.  One sent ahead does
        hold its jobs without a run id: its dispatch timed out and may have been accepted, and
        reclaim retires it after its dispatch window."""
        if self.state == "open":
            return True
        return (self.observed or self.predicted) and self.cancel != "cancelled"

    @property
    def facts(self) -> LedgerFacts:
        """What the trust seam's F1 reads of this entry (:class:`LedgerFacts`)."""
        return LedgerFacts(
            boundary=self.boundary,
            purpose=self.purpose,
            bead=self.ref.bead,
            merge=self.merge,
            parent=self.parent,
            container=self.container,
        )

    def to_json(self) -> dict:
        data = self._base_json()
        if self.merge is not None:
            data["candidate"] = {
                "merge": self.merge,
                "parent": self.parent,
                "container": self.container,
            }
        if self.predicted:
            data["predicted"] = True
            data["shards"] = dict(self.shards)
        return data

    def _base_json(self) -> dict:
        return {
            "job": self.job,
            "ref": _ref_json(self.ref),
            "type": self.type,
            "purpose": self.purpose,
            "owner": self.owner.to_json(),
            "keys": list(self.keys),
            "jobs": self.jobs,
            "opened_at": self.opened_at,
            "state": self.state,
            "reason": self.reason,
            "cancel": self.cancel,
            "corr": self.corr,
            "boundary": self.boundary,
        }

    @classmethod
    def from_json(cls, data: Mapping) -> LedgerEntry:
        purpose = data["purpose"]
        state = data["state"]
        cancel = data["cancel"]
        if purpose not in ("gate", "shadow") or state not in ("open", "released"):
            raise ValueError("malformed ledger entry")
        if cancel not in ("none", "cancelled", "abandoned"):
            raise ValueError("malformed ledger entry")
        corr, boundary = data.get("corr"), data.get("boundary")
        if not isinstance(corr, str | None) or not isinstance(boundary, str | None):
            raise ValueError("malformed ledger entry")
        candidate = data.get("candidate")
        if candidate is not None and not isinstance(candidate, Mapping):
            raise ValueError("malformed ledger entry")
        merge, parent, container = (
            (candidate.get("merge"), candidate.get("parent"), candidate.get("container"))
            if candidate is not None
            else (None, None, None)
        )
        return cls(
            job=str(data["job"]),
            ref=RunRef(**data["ref"]),
            type=str(data["type"]),
            purpose=purpose,
            owner=Owner.from_json(data["owner"]),
            keys=tuple(str(k) for k in data["keys"]),
            jobs=int(data["jobs"]),
            opened_at=float(data["opened_at"]),
            state=state,
            reason=str(data["reason"]),
            cancel=cancel,
            corr=corr,
            boundary=boundary,
            merge=merge,
            parent=parent,
            container=container,
            predicted=data.get("predicted") is True,
            shards=tuple(
                (key, count)
                for key, count in (data.get("shards") or {}).items()
                if isinstance(count, int) and not isinstance(count, bool)
            ),
        )


@dataclass(frozen=True)
class Reclaimed:
    """What one :meth:`RouteLedger.reclaim` pass did to one entry.

    ``action``: ``ingested`` (terminal, results handed to ``ingest``, entry removed),
    ``closed`` (terminal with nothing to ingest, removed), ``pending`` (still running; kept),
    ``expired`` (older than ``max_age_s``, removed), ``retired`` (released, its run never
    observed and not found by its correlation id after the dispatch window; removed, ``note``
    says why), ``discarded`` (unreadable file, removed), ``skipped`` (owner alive, nothing to
    do).  ``cancel`` is what the pass did to the run.
    """

    job: str
    name: str
    action: Literal["ingested", "closed", "pending", "expired", "retired", "discarded", "skipped"]
    cancel: CancelState = "none"
    note: str = ""
    #: Which read of a ``pending`` run failed: ``"poll"``, ``"fetch"`` or ``""``.
    error: str = ""


class HealthCache:
    """A TTL cache of backend health probes (``health_ttl_s``): a probe returns ``None`` for
    healthy or a value-free reason.  In memory, per process; the clock is injected."""

    def __init__(self, ttl_s: float, now: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl_s
        self._now = now
        self._seen: dict[str, tuple[float, str | None]] = {}

    def check(self, name: str, probe: Callable[[], str | None]) -> str | None:
        at = self._now()
        hit = self._seen.get(name)
        if hit is not None and at - hit[0] < self._ttl:
            return hit[1]
        try:
            reason = probe()
        except Exception as exc:  # noqa: BLE001 -- a probe that raises is unhealthy
            reason = f"health probe failed: {type(exc).__name__}"
        self._seen[name] = (at, reason)
        return reason


# --- the ledger --------------------------------------------------------------------------


class RouteLedger:
    """``<root>/<backend>/<job>.json`` plus the per-backend breaker, host-wide and locked."""

    def __init__(
        self,
        root: Path,
        *,
        now: Callable[[], float] = time.time,
        owner: Callable[[], Owner] = current_owner,
        alive: Callable[[Owner], bool] = owner_alive,
        verifiable: Callable[[Owner], bool] = owner_verifiable,
    ) -> None:
        self.root = Path(root)
        self._now = now
        self._owner = owner
        self._alive = alive
        self._verifiable = verifiable

    # -- storage ---------------------------------------------------------------------------

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / _LOCK_FILE, "a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def _path(self, name: str, job: str) -> Path:
        return self.root / name / f"{job}.json"

    @staticmethod
    def _write(path: Path, payload: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".w.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return sorted(
            p for p in self.root.glob("*/*.json") if not p.name.startswith(".") and p.is_file()
        )

    def _read(self, path: Path) -> LedgerEntry | None:
        try:
            return LedgerEntry.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    # -- the ledger proper -----------------------------------------------------------------

    @staticmethod
    def job_id(ref: RunRef, purpose: Purpose) -> str:
        return f"{ref.bead}-{ref.head_sha[:12]}-{purpose}"

    def open(
        self,
        ref: RunRef,
        *,
        type: str,
        purpose: Purpose,
        keys: Iterable[str],
        jobs: int,
        corr: str | None = None,
        boundary: str | None = None,
        candidate: FinishCandidate | None = None,
    ) -> LedgerEntry:
        """Record a request just submitted (the requesting process is its owner).  ``corr`` and
        ``boundary`` are kept for a later ingest (see :class:`LedgerEntry`).  ``candidate`` is
        a ``finish-exact`` request's M, P and C; it needs ``boundary`` ``finish-exact`` and the
        epic as the ref's bead (F1 matches both)."""
        if jobs < 1:
            raise ValueError("a ledger entry charges at least one job")
        if candidate is not None and (boundary != FINISH_EXACT or candidate.epic != ref.bead):
            raise ValueError("a finish candidate is recorded only at finish-exact, for its epic")
        entry = LedgerEntry(
            job=self.job_id(ref, purpose),
            ref=ref,
            type=type,
            purpose=purpose,
            owner=self._owner(),
            keys=tuple(keys),
            jobs=jobs,
            opened_at=self._now(),
            corr=corr,
            boundary=boundary,
            merge=candidate.merge if candidate is not None else None,
            parent=candidate.parent if candidate is not None else None,
            container=candidate.container if candidate is not None else None,
        )
        with self._locked():
            self._write(self._path(entry.name, entry.job), entry.to_json())
        return entry

    def entries(self, name: str | None = None) -> list[LedgerEntry]:
        """Every readable entry (optionally one backend's), oldest first.  Reading never
        creates the ledger: with no ledger directory there is nothing in flight."""
        if not self.root.is_dir():
            return []
        with self._locked():
            found = [e for p in self._files() if (e := self._read(p)) is not None]
        found = [e for e in found if name is None or e.name == name]
        return sorted(found, key=lambda e: (e.opened_at, e.job))

    def finish_exact_entries(
        self, bead: str, routed: Mapping[str, BackendEntry]
    ) -> list[LedgerEntry]:
        """The entries still in the ledger for ``bead``, open or released, whose boundary is
        ``finish-exact``, on a ``main-with-input`` routing entry (Amendment S1B, 1b.3 step 3).

        **Scope.**  A ledger entry records its routing entry's name and type but not its
        dispatch shape, so the shape is DERIVED FROM THE ROUTING TABLE: ``routed`` is the
        hive's enabled routing entries by name (``trust_policy.ConfiguredTrustPolicy.routed``),
        and an entry counts only when its name is routed there with dispatch
        ``main-with-input`` and the same type.  An entry whose routing entry is gone, renamed to
        another type or reshaped is outside the scope.  Whether ``finish-exact`` is in that
        entry's ``shadow_at`` or ``accept_at`` (the rule's second half) is the trust seam's
        (``ConfiguredTrustPolicy.finish_exact_configured``).  Oldest first."""
        found = []
        for entry in self.entries():
            routing = routed.get(entry.name)
            if (
                entry.ref.bead == bead
                and entry.boundary == FINISH_EXACT
                and routing is not None
                and routing.dispatch_shape == _MAIN_WITH_INPUT
                and routing.type == entry.type
            ):
                found.append(entry)
        return found

    def find(self, ref: RunRef, purpose: Purpose | None = None) -> LedgerEntry | None:
        """The entry for ``ref``'s request (ignoring which attempt/run was found).  ``purpose``
        selects the gate or the shadow entry; without it the gate entry wins."""
        for wanted in (purpose,) if purpose else ("gate", "shadow"):
            entry = self._read(self._path(ref.backend, self.job_id(ref, wanted)))
            if entry is not None and entry.ref.same_request(ref):
                return entry
        return None

    def _fresh(self, entry: LedgerEntry) -> LedgerEntry | None:
        """The entry as stored now (call under the lock): a caller's copy may be stale."""
        return self._read(self._path(entry.name, entry.job))

    def update_ref(self, entry: LedgerEntry, ref: RunRef) -> LedgerEntry:
        """Keep the enriched ``ref`` (the run id once found) on ``entry``.  Applied to the stored
        entry under the lock, so a concurrent release or cancel record is never overwritten.  A
        no-op when the entry is already gone (closed or reclaimed by another process)."""
        with self._locked():
            fresh = self._fresh(entry)
            if fresh is None:
                return replace(entry, ref=ref)  # gone: nothing to persist
            updated = replace(fresh, ref=ref)
            self._write(self._path(entry.name, entry.job), updated.to_json())
        return updated

    def release(self, entry: LedgerEntry, reason: str, cancel: CancelState = "none") -> LedgerEntry:
        """The gate stopped waiting (timeout, run not found, fail-fast): keep the ``RunRef`` so a
        later pass can ingest the run's results (never into the gate).  Applied to the stored
        entry under the lock: an already recorded cancel is kept, never reset to ``none``, and
        an entry already gone (closed or reclaimed elsewhere) is a silent no-op."""
        with self._locked():
            fresh = self._fresh(entry)
            if fresh is None:
                return replace(entry, state="released", reason=reason, cancel=cancel)
            updated = replace(
                fresh,
                state="released",
                reason=reason if fresh.state == "open" else fresh.reason or reason,
                cancel=cancel if cancel != "none" else fresh.cancel,
            )
            self._write(self._path(entry.name, entry.job), updated.to_json())
        return updated

    def hand_off(self, entry: LedgerEntry, shards: Mapping[str, int]) -> LedgerEntry:
        """Release a request sent ahead of its gate (Amendment PE.4): nobody waits on it, no
        orphan pass cancels it, and the pass that sees it terminal attests it."""
        with self._locked():
            fresh = self._fresh(entry) or entry
            updated = replace(
                fresh,
                state="released",
                reason="sent ahead for a predicted merge tree",
                cancel="abandoned",
                predicted=True,
                shards=tuple(sorted(shards.items())),
            )
            self._write(self._path(entry.name, entry.job), updated.to_json())
        return updated

    def predicted(self, bead: str) -> list[LedgerEntry]:
        """The requests sent ahead for ``bead`` still in the ledger."""
        return [e for e in self.entries() if e.predicted and e.ref.bead == bead]

    def drop_predicted(
        self, bead: str, backends: Mapping[str, RemoteBackend], *, keep_tree: str = ""
    ) -> int:
        """Cancel ``bead``'s requests sent ahead, but those of ``keep_tree``, and delete their
        validate refs; how many were stopped.  **No request is forgotten here and nothing is
        fetched:** a run may already have finished red, so each stays for the orphan pass,
        which ingests what it ran and then removes it.  A cancel that fails leaves ``cancel``
        ``none``, and that pass cancels it."""
        stopped = 0
        for found in self.predicted(bead):
            if found.cancel == "cancelled" or (keep_tree and found.ref.tree == keep_tree):
                continue
            path = self._path(found.name, found.job)
            with self._entry_lock(path) as mine:
                if not mine:
                    continue  # being ingested now
                backend = backends.get(found.name)
                lookup = getattr(backend, "find_dispatched", None)
                if not found.observed and found.corr is not None and callable(lookup):
                    with contextlib.suppress(RemoteBackendError):
                        seen = lookup(found.ref, corr=found.corr)
                        if seen is not None:
                            found = self.update_ref(found, seen)
                state: CancelState = "none"
                if backend is not None:
                    try:
                        with contextlib.suppress(RemoteCancelUnsupported):
                            backend.cancel(found.ref)
                        state = "cancelled"
                    except RemoteBackendError:
                        state = "none"
                with self._locked():
                    fresh = self._fresh(found)
                    if fresh is None:
                        continue
                    self._write(path, replace(fresh, cancel=state).to_json())
                # The ref goes either way: a run not yet visible then has nothing to check out.
                delete = getattr(backend, "delete", None)
                if callable(delete):
                    with contextlib.suppress(RemoteBackendError):
                        delete(found.ref)
                stopped += state == "cancelled"
        return stopped

    def restore(self, entry: LedgerEntry) -> LedgerEntry:
        """Write ``entry`` back as this process's ``open`` request (bh-1ny163): a run an earlier
        gate left, re-observed by its run id.  Its ref, keys, correlation id, column and cancel
        record are kept (an ``abandoned`` run is never cancelled by reclaim); the owner, state
        and reason are this process's.  Replaces whatever the ledger holds under its job."""
        restored = replace(entry, owner=self._owner(), state="open", reason="")
        with self._locked():
            self._write(self._path(restored.name, restored.job), restored.to_json())
        return restored

    def close(self, entry: LedgerEntry) -> None:
        with self._locked():
            self._path(entry.name, entry.job).unlink(missing_ok=True)

    def in_flight(self) -> dict[str, int]:
        """Jobs per entry name of the requests that still hold backend capacity (the router's
        capacity input; :attr:`LedgerEntry.holds_capacity`).  A released request whose run was
        never observed, or was cancelled, is not counted: it stays in the ledger only for
        reclaim, never as load."""
        load: dict[str, int] = {}
        for entry in self.entries():
            if entry.holds_capacity:
                load[entry.name] = load.get(entry.name, 0) + entry.jobs
        return load

    # -- capacity skips --------------------------------------------------------------------

    def record_capacity_skip(self, name: str, reason: str, *, key: str) -> None:
        """Keep ``reason`` (``at capacity N/M``) as entry ``name``'s last capacity skip, with
        the key it turned away and when, for ``bh doctor`` (:func:`read_capacity_skips`)."""
        with self._locked():
            skips = read_capacity_skips(self.root)
            skips[name] = {"reason": reason, "key": key, "at": self._now()}
            self._write(self.root / CAPACITY_SKIPS_FILE, skips)

    # -- circuit breaker -------------------------------------------------------------------

    def _breaker_path(self, name: str) -> Path:
        return self.root / name / BREAKER_FILE

    def _breaker(self, name: str) -> dict:
        try:
            data = json.loads(self._breaker_path(name).read_text(encoding="utf-8"))
            return {"consecutive": int(data["consecutive"]), "until": float(data["until"])}
        except (OSError, ValueError, KeyError, TypeError):
            return {"consecutive": 0, "until": 0.0}

    def record_outcome(self, name: str, outcome: Outcome, table: ValidationRoutingConfig) -> None:
        """Count one result of remote entry ``name`` (routing ADR D6): ``unknown`` advances the
        consecutive count and, at ``unhealthy_after``, opens the breaker for ``cooldown_s``;
        any other outcome resets it."""
        with self._locked():
            state = self._breaker(name)
            at = self._now()
            if state["until"] and at >= state["until"]:
                state = {"consecutive": 0, "until": 0.0}  # cooldown over: a fresh count
            if outcome == "unknown":
                state["consecutive"] += 1
                if state["consecutive"] >= table.unhealthy_after and not state["until"]:
                    state["until"] = at + table.cooldown_s
            else:
                state = {"consecutive": 0, "until": 0.0}
            self._write(self._breaker_path(name), state)

    def breaker_reason(self, name: str) -> str | None:
        """Why ``name`` is unhealthy by the breaker (value-free), or ``None``."""
        state = self._breaker(name)
        at = self._now()
        if state["until"] and at < state["until"]:
            return (
                f"circuit open after {state['consecutive']} consecutive exit-75 results; "
                f"retry in {state['until'] - at:.0f}s"
            )
        return None

    # -- observation -----------------------------------------------------------------------

    def observation(
        self,
        table: ValidationRoutingConfig,
        *,
        health: Mapping[str, str | None] | None = None,
        local_queued: Mapping[str, int] | None = None,
    ) -> Observation:
        """The router's snapshot: breaker-open and probe-unhealthy remotes (``health`` maps an
        entry name to a probe reason or ``None``), the ledger's in-flight job counts for
        remotes and the engine's queued count for ``local`` entries."""
        unhealthy: dict[str, str] = {}
        in_flight = self.in_flight()
        for backend in table.enabled_backends():
            if not backend.is_remote:
                in_flight[backend.name] = (local_queued or {}).get(backend.name, 0)
                continue
            reason = self.breaker_reason(backend.name) or (health or {}).get(backend.name)
            if reason:
                unhealthy[backend.name] = reason
        return Observation(unhealthy=unhealthy, in_flight=in_flight)

    # -- orphans ---------------------------------------------------------------------------

    def reclaim(
        self,
        backends: Mapping[str, RemoteBackend],
        ingest: Callable[[LedgerEntry, list[RemoteVerdict]], object],
        *,
        max_age_s: float,
    ) -> list[Reclaimed]:
        """One orphan pass over the whole ledger (routing ADR D7, row 18).

        For each entry that is released or whose owner is dead: cancel a ``gate`` run once
        (``cancelled``, or ``abandoned`` when the backend cannot cancel; a shadow is never
        cancelled), poll it, and once terminal fetch its verdicts, hand them to ``ingest`` (the
        advisory store) and delete the entry.  Never raises: a backend failure leaves the entry
        for the next pass.  An entry older than ``max_age_s`` whose backend is gone or whose
        run never terminates is dropped, so the ledger cannot leak.

        A never-observed dispatch (no run id, a correlation id, a backend that can look a run
        up by it: ``find_dispatched``) is left alone until its dispatch window has passed
        (the backend's ``dispatch_window_s``, else :data:`DISPATCH_WINDOW_S`), then looked up
        once: found, it carries on as an observed run; not found, it is ``retired``."""
        results: list[Reclaimed] = []
        if not self.root.is_dir():
            return results  # no ledger yet: nothing to reclaim, and nothing is created
        with self._locked():
            files = self._files()
        for path in files:
            entry = self._read(path)
            if entry is None:
                with self._locked():
                    if self._read(path) is None:  # still unreadable under the lock
                        path.unlink(missing_ok=True)
                results.append(Reclaimed(path.stem, path.parent.name, "discarded"))
                continue
            results.append(self._reclaim_entry(path, backends, ingest, max_age_s))
        return results

    @contextlib.contextmanager
    def _entry_lock(self, path: Path) -> Iterator[bool]:
        """A non-blocking per-entry lock (``.<job>.lock`` beside the entry).  The cancel, poll,
        ingest and delete of one entry are one critical section, so two processes running an
        orphan pass cannot both cancel or both ingest it; the loser sees ``False`` and skips.
        The ledger-wide lock is NOT held across the network calls."""
        lock = path.with_name(f".{path.stem}.lock")
        with open(lock, "a+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
                if not path.exists():
                    lock.unlink(missing_ok=True)

    def _reclaim_entry(
        self,
        path: Path,
        backends: Mapping[str, RemoteBackend],
        ingest: Callable[[LedgerEntry, list[RemoteVerdict]], object],
        max_age_s: float,
    ) -> Reclaimed:
        with self._entry_lock(path) as mine:
            if not mine:
                return Reclaimed(path.stem, path.parent.name, "skipped", note="being reclaimed")
            with self._locked():
                entry = self._read(path)  # re-read: another process may have finished it
            if entry is None:
                return Reclaimed(path.stem, path.parent.name, "skipped", note="already gone")
            if entry.state == "open" and self._alive(entry.owner):
                # A live pid whose start token cannot be compared might be a reused pid (no
                # token off Linux/macOS): trust it only until max_age_s, then treat as dead.
                unverified = not self._verifiable(entry.owner)
                if not (unverified and self._now() - entry.opened_at > max_age_s):
                    return Reclaimed(entry.job, entry.name, "skipped")
            return self._reclaim_one(entry, backends.get(entry.name), ingest, max_age_s)

    def _reclaim_one(
        self,
        entry: LedgerEntry,
        backend: RemoteBackend | None,
        ingest: Callable[[LedgerEntry, list[RemoteVerdict]], object],
        max_age_s: float,
    ) -> Reclaimed:
        expired = self._now() - entry.opened_at > max_age_s
        if entry.state == "open":
            entry = self.release(entry, "its requesting process died")
        if backend is None:
            return (
                self._drop(entry, "expired", "no backend for this entry")
                if expired
                else (
                    Reclaimed(
                        entry.job, entry.name, "pending", entry.cancel, "no backend for entry"
                    )
                )
            )
        lookup = getattr(backend, "find_dispatched", None)
        if not entry.observed and entry.corr is not None and callable(lookup):
            found = self._observe(entry, backend, lookup, expired)
            if isinstance(found, Reclaimed):
                return found
            entry = found
        note = ""
        if entry.purpose == "gate" and entry.cancel == "none":
            try:
                backend.cancel(entry.ref)
                entry = self.release(entry, entry.reason, "cancelled")
            except RemoteCancelUnsupported:
                entry = self.release(entry, entry.reason, "abandoned")
            except RemoteBackendError as exc:
                note = f"cancel failed: {type(exc).__name__}"
        reading = "poll"
        try:
            status = backend.poll(entry.ref)
            entry = self.update_ref(entry, status.run)
            if status.state != "completed":
                if expired:
                    return self._drop(entry, "expired", "run never became terminal")
                return Reclaimed(entry.job, entry.name, "pending", entry.cancel, note)
            reading = "fetch"
            verdicts = backend.fetch(status.run)
        except RemoteRunNotComplete:
            return Reclaimed(entry.job, entry.name, "pending", entry.cancel, note)
        except RemoteBackendError as exc:
            if expired:
                return self._drop(entry, "expired", f"{type(exc).__name__}")
            return Reclaimed(
                entry.job,
                entry.name,
                "pending",
                entry.cancel,
                note or type(exc).__name__,
                error=reading,
            )
        if verdicts or entry.predicted:  # a run sent ahead that returned nothing counts too
            try:
                ingest(entry, verdicts)
            except IngestDeferred as exc:
                if expired:
                    return self._drop(entry, "expired", f"not ingested: {exc}")
                return Reclaimed(
                    entry.job, entry.name, "pending", entry.cancel, str(exc)[:300], error="fetch"
                )
        self.close(entry)
        return Reclaimed(entry.job, entry.name, "ingested" if verdicts else "closed", entry.cancel)

    def _observe(
        self,
        entry: LedgerEntry,
        backend: RemoteBackend,
        lookup: Callable[..., RunRef | None],
        expired: bool,
    ) -> LedgerEntry | Reclaimed:
        """The never-observed ``entry`` with the run its correlation id names, or what this
        pass did instead: ``pending`` inside the dispatch window or on a failed lookup,
        ``retired`` when the one lookup finds no run (``expired`` past ``max_age_s``)."""
        window = getattr(backend, "dispatch_window_s", DISPATCH_WINDOW_S)
        early = self._now() - entry.opened_at <= window
        # A run sent ahead was never looked for (PE.4): look now, retire only after the window.
        if early and not entry.predicted:
            return Reclaimed(
                entry.job, entry.name, "pending", entry.cancel, "inside its dispatch window"
            )
        try:
            found = lookup(entry.ref, corr=entry.corr)
        except RemoteBackendError as exc:
            if expired:
                return self._drop(entry, "expired", type(exc).__name__)
            return Reclaimed(
                entry.job,
                entry.name,
                "pending",
                entry.cancel,
                f"lookup: {type(exc).__name__}",
                error="poll",
            )
        if found is None and early:
            return Reclaimed(
                entry.job, entry.name, "pending", entry.cancel, "inside its dispatch window"
            )
        if found is None:
            return self._drop(
                entry,
                "retired",
                f"never observed: no run for correlation id {entry.corr} after its "
                f"{window:.0f}s dispatch window ({entry.reason or 'released'})",
            )
        return self.update_ref(entry, found)

    def _drop(
        self, entry: LedgerEntry, action: Literal["expired", "retired"], note: str
    ) -> Reclaimed:
        self.close(entry)
        return Reclaimed(entry.job, entry.name, action, entry.cancel, note[:300])


def read_capacity_skips(root: Path) -> dict[str, dict]:
    """The last capacity skip per entry name under ledger ``root`` (``{name: {"reason", "key",
    "at"}}``, ``at`` epoch seconds); empty when none was recorded or the file is unreadable.
    Read-only: never creates the ledger."""
    try:
        data = json.loads((Path(root) / CAPACITY_SKIPS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(name): {
            "reason": str(skip.get("reason", "")),
            "key": str(skip.get("key", "")),
            "at": float(skip["at"]) if isinstance(skip.get("at"), int | float) else 0.0,
        }
        for name, skip in data.items()
        if isinstance(skip, dict)
    }


# --- producer cross-check (trust ADR; routing ADR D7 row 13) -------------------------------


_ECHO_MAX = 40


def _echo(value: object) -> str:
    """A bounded repr of an attacker-controlled attestation field, safe to put in a reason."""
    text = repr(value)
    return text if len(text) <= _ECHO_MAX else f"{text[: _ECHO_MAX - 3]}..."


def producer_problem(entry: LedgerEntry | None, attestation: Mapping | None) -> str | None:
    """Why a signed attestation's ``producer`` does not match the ledger entry, or ``None``.

    An unsigned result (``attestation is None``) has no producer to compare.  A signed one with
    no ledger entry for its run is refused: the client never routed it."""
    if attestation is None:
        return None
    if entry is None:
        return "no route ledger entry for this run"
    producer = attestation.get("producer")
    if not isinstance(producer, Mapping):
        return "the attestation names no producer"
    if producer.get("backend") != entry.name:
        return (
            f"producer.backend {_echo(producer.get('backend'))} is not the routed entry "
            f"{entry.name!r}"
        )
    if producer.get("type") != entry.type:
        return f"producer.type {_echo(producer.get('type'))} is not the routed type {entry.type!r}"
    return None


def run_binding_problem(entry: LedgerEntry, ref: RunRef) -> str | None:
    """Why ``ref`` is not the run ``entry`` recorded, or ``None``: both must name the same run
    id and attempt, and the ledger must have found the run."""
    if entry.ref.run_id is None or entry.ref.run_attempt is None:
        return "the route ledger never recorded the run"
    if (entry.ref.run_id, entry.ref.run_attempt) != (ref.run_id, ref.run_attempt):
        return (
            f"the result names run {_echo(ref.run_id)} attempt {_echo(ref.run_attempt)}, not the "
            f"route ledger's run {entry.ref.run_id} attempt {entry.ref.run_attempt}"
        )
    return None


def gate_result_checked(
    ledger: RouteLedger,
    entry: BackendEntry,
    boundary: Column,
    result: RemoteResult,
    *,
    require_entry: bool = False,
) -> tuple[RemoteResult, Advisory | None]:
    """Every step :func:`attest_checked` takes before the seam, shared with the remote-red path
    (trust ADR Amendment RR, item 1) so the two cannot drift: ``(result, None)`` when the run is
    the gate's own -- ``result`` carrying the ledger entry's facts at an exact column, which the
    ``candidate`` check reads -- else ``(result, Advisory)`` naming the refusal.

    ``require_entry`` (the red path) also refuses a result with no ``gate`` ledger entry, which
    the green path leaves to the seam for an unsigned result (the seam refuses it anyway)."""
    found = ledger.find(result.ref, purpose="gate")
    if require_entry and found is None:
        return result, Advisory("identity refused: no route ledger gate entry for this run")
    problem = producer_problem(found, result.attestation)
    if (
        problem is None
        and found is not None
        and (found.name, found.type) != (entry.name, entry.type)
    ):
        problem = f"the ledger routed {found.name!r}, not {entry.name!r}"
    if problem is None and found is not None and result.attestation is not None:
        problem = run_binding_problem(found, result.ref)
    if problem is not None:
        return result, Advisory(f"identity refused: {problem}")
    if found is not None and (found.boundary in _EXACT_COLUMNS or boundary in _EXACT_COLUMNS):
        if found.boundary != boundary:
            return result, Advisory(
                f"S1B F2 / RX R2: a run dispatched for {found.boundary or 'no column'} never "
                f"counts at {boundary}; no verdict moves into or out of {FINISH_EXACT} or "
                f"{RELEASE_EXACT}"
            )
    if boundary in _EXACT_COLUMNS:
        result = replace(result, ledger=found.facts if found is not None else None)
    return result, None


def attest_checked(
    ledger: RouteLedger,
    policy: TrustPolicy,
    entry: BackendEntry,
    key: str,
    boundary: Column,
    tree: str,
    cmd_hash: str,
    result: RemoteResult,
) -> TrustDecision:
    """``policy.attest`` behind the producer cross-check: a mismatch (or a routed ``entry`` that
    is not the ledger's) is an identity refusal -- ``Advisory`` -- and the verifier never runs.
    Only the ``gate`` entry is consulted: attestation feeds the gate; a shadow's results go to
    the advisory store through ``reclaim``/``ingest``, never through ``attest``.

    Run binding (``bh-1f99cy``): for a signed result the ledger entry must hold the same run
    (``run_id`` and ``run_attempt``) as ``result.ref``, so the run the seam binds the signed
    ``workflow`` to is the one this client recorded.  The caller keeps the ledger current with
    ``update_ref`` after its last poll, before it calls this.

    ``finish-exact`` (Amendment S1B): F2 -- a run dispatched for ``finish-exact`` is attested
    at no other column, and a run dispatched for another column (or recorded with no column)
    is never attested at ``finish-exact`` -- is an ``Advisory`` here, before the seam.  At
    ``finish-exact`` the gate entry's :class:`LedgerFacts` ride on the result for F1.  At every
    other column with a non-``finish-exact`` entry nothing here changes.  These steps are
    :func:`gate_result_checked`'s."""
    result, refused = gate_result_checked(ledger, entry, boundary, result)
    if refused is not None:
        return refused
    return policy.attest(entry, key, boundary, tree, cmd_hash, result)
