"""The routing executor: one gate's keys across the routing table (routing ADR D4, D6, D7).

``selective_validation._run`` calls this only behind ``work.validation_routing.enabled``; off,
nothing here is built and the gate is today's byte for byte (routing ADR D1).  The pure router
(:mod:`.validation_routing`) decides one key at a time; this module owns everything around it,
with every effect injected (:class:`RouterIO`): the route ledger, the remote backends, the trust
seam, the clock, the sleeper and the console.

Per gate (:meth:`ValidationRouter.start`, then :class:`RoutedGate`):

1. **Static check** (:meth:`ValidationRouter.static_problems`): every key the gate runs must have
   an entry that may take it as a gate job at every column its phase can reach; otherwise the
   gate refuses before any key runs (exit 2).
2. **Route** every pending key at the gate's column (``landing_boundary``'s answer, computed
   once by the caller), charging each decision -- a shadow's too -- before the next.  A key with
   no route is ``75``, loudly, with every entry's reason.
3. **Dispatch remote gate keys first**, one request per remote entry.  A push or dispatch that
   fails is a **pre-execution 75**: the entry joins the key's ``excluded`` set and the key is
   routed again (to any type) within ``retry_unknown``; once that budget is spent it is routed
   with every remote excluded.  A ``main-with-input`` dispatch that GitHub ACCEPTED but whose
   run cannot be found or verified (``RemoteRunUnobserved``) may have run: it is a
   post-execution 75 instead (every remote excluded, the request kept in the ledger).
4. **Shadows**: one advisory request per shadow entry, never waited on, never retried, pushed
   through the backend's ``submit_shadow`` (its own ref namespace, ``<ref_prefix>shadow/``) and,
   on a ``main-with-input`` entry, dispatched with ``purpose=shadow`` (its own concurrency
   group), so a shadow and a gate run of one bead never overwrite or cancel each other
   (bh-gbbdbz; it replaces review carry-over (b)'s rule that held such a shadow back).  A
   backend without ``submit_shadow`` gets no shadow.  A shadow of the same tree already in the
   ledger on that entry is not sent twice.
5. The caller runs the **local keys** by today's loop; a local ``75`` re-runs on the same entry
   within the same ``retry_unknown`` budget (:meth:`RoutedGate.retry_local`).
6. :meth:`RoutedGate.finish` **polls** the remote gate runs (non-blocking polls, injected
   pacing).  Not found within ``find_within``, still in GitHub's queue past the entry's
   ``queue_timeout`` (wall-clock from the dispatch, bh-1ny163), running past its ``timeout``
   (counted from when the run is first seen started; cancelled where the backend can, else
   abandoned), not fetchable, ``unknown``, ``red`` or a trust answer that is advisory, or a run
   the backend refuses as not this request's (``RemoteRunUnobserved``: never cancelled): a
   **post-execution 75** (or a remote red), handled the same way -- the key is
   routed again with **every** remote excluded and its local run is its result.  It never moves
   to another remote.  Only a pass that the trust seam accepts (:func:`attest_checked`) makes a
   key ``0``, and that result is written to no local ``runs/``, ``verdicts/`` or ``carried/``
   record: the attested store is the seam's (D4 invariant).
7. :meth:`RoutedGate.close` releases what the gate no longer waits on, so a later
   :meth:`~.route_ledger.RouteLedger.reclaim` pass ingests it into the advisory store.

**A release run left in the queue (bh-1ny163).**  At ``release-exact`` a run still queued past
``queue_timeout`` is NOT cancelled: it is released ``abandoned`` (reclaim never cancels it) and
kept in :attr:`RoutedGate.left` as a :class:`LeftRun`, which the caller records.  A later process
re-observes it by its run id: :meth:`ValidationRouter.adopt` puts the request back in the ledger
under its own name and :meth:`RoutedGate.observe` polls it once -- complete, its keys go through
the same trust seam as any gate run; not yet, it is released again and stays left.

**Admission (routing ADR item 8, bh-nzyd59).**  A remote gate placement holds identity locks and
never a host slot.  Before its first remote dispatch a gate takes, through
``RouterIO.hold_identity``, the identity lock of EVERY key it validates, in ``cmd_hash`` order
and all at once, and holds them until :meth:`RoutedGate.close`.  All of them, not only the remote
keys, so the gate never waits for one identity while holding another: two gates of one tree
whose keys split differently between remote and local would otherwise each hold what the other's
local run waits for.  A key that then runs locally (a local placement of a mixed gate, or a
remote one that falls back) takes only its host slot: the admission port answers its identity
as already held.  A gate that places nothing remote takes nothing here (today's admission).

**The release lane (bh-7yqvzp).**  Before its first remote dispatch (a gate request or a
shadow), and before it takes any identity lock, a gate passes ``RouterIO.admit_release`` its
own commit (``Candidate.commit``).  While a release is in flight on this frame that call waits
(in arrival order, the wait said on the console) and returns when the lane clears; every gate
of the release commit itself goes at once -- its ``release-exact`` run and its own local release
gate (``bh release attest``, which carries no release commit) alike.  A gate waiting
there is neither rerouted to a local entry nor dropped: its routing stands and it dispatches
once admitted.  The default admits at once (no lane).

Nothing here reads config, the environment, git or a clock of its own.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from beadhive.modules.config.contracts import (
    GhActionsRoutingBackend,
    LocalRoutingBackend,
    ValidationRoutingConfig,
)

from ..contracts.remote_backend import (
    RemoteBackend,
    RemoteBackendError,
    RemoteCancelUnsupported,
    RemoteRunUnobserved,
    RemoteVerdict,
    RunRef,
)
from ..contracts.trust_seam import (
    Accepted,
    Column,
    FinishCandidate,
    RemoteResult,
    TrustPolicy,
)
from ..domain import remote_red
from ..domain.remote_validation import KeyRequest, RemoteRequest
from .route_ledger import (
    CancelState,
    LedgerEntry,
    RouteLedger,
    attest_checked,
    gate_result_checked,
    producer_problem,
)
from .validation_routing import (
    AT_CAPACITY,
    Durations,
    NoRoute,
    Observation,
    Route,
    RouteJob,
    aggregate_key,
    entry_for,
    jobs_for,
    route,
    static_problems,
)

__all__ = [
    "MAIN_WITH_INPUT",
    "UNKNOWN",
    "Candidate",
    "Dispatcher",
    "GateKey",
    "LeftRun",
    "Pacing",
    "RoutedGate",
    "RouterIO",
    "ValidationRouter",
    "finish_exact_pending",
]

#: Exit 75: UNKNOWN (blocks a required key, tolerated for an optional one).
UNKNOWN = 75
MAIN_WITH_INPUT = "main-with-input"
_FINISH: Column = "finish"
_FINISH_EXACT: Column = "finish-exact"
_RELEASE_EXACT: Column = "release-exact"

RoutingEntry = LocalRoutingBackend | GhActionsRoutingBackend


@dataclass(frozen=True)
class GateKey:
    """One pending key: its name, the local catalog's ``cmd_hash`` of its command (never read
    from a verdict), whether it is required, and whether its recipe may be sharded."""

    name: str
    cmd_hash: str
    required: bool = True
    shardable: bool = True


@dataclass(frozen=True)
class Candidate:
    """What the gate validates: the candidate commit C and its tree (from local git), the bead
    a remote request is named for, and who asked."""

    tree: str
    commit: str
    bead: str
    requester: str = "bh"
    #: Trust ADR Amendment S1B: the finish candidate's M, P and C (``commit`` is then M and
    #: ``bead`` the epic).  ``None`` -- every gate but a top-level finish -- changes nothing.
    finish: FinishCandidate | None = None
    #: Trust ADR Amendment RX: the release commit R of a ``release-exact`` run (``commit`` is
    #: then R and ``bead`` R's release label).  ``None`` -- every other gate -- changes nothing.
    release: str | None = None


@dataclass(frozen=True)
class Pacing:
    """How :meth:`RoutedGate.finish` paces its polls (the landed ``PollPolicy`` defaults):
    first wait, growth factor, cap, how long an accepted request may stay unseen, and how
    many consecutive failed polls end a run as ``75``."""

    first_delay: float = 10.0
    factor: float = 1.5
    max_delay: float = 60.0
    find_within: float = 300.0
    max_poll_errors: int = 3


class Dispatcher(Protocol):
    """A backend that can dispatch a ``main-with-input`` run of a pushed request; ``purpose``
    (``gate`` or ``shadow``) keys the run's concurrency group, and ``seed=`` (passed only when
    the entry pins one) is its seed pins."""

    def dispatch(
        self, ref: RunRef, *, corr: str, sign: bool, purpose: str = "gate", **seed: object
    ) -> RunRef: ...


SignedMaterial = Callable[[RemoteBackend, RunRef, str], tuple[Mapping | None, Path | None]]


def _read_file(path: Path) -> bytes | None:
    try:
        return Path(path).read_bytes()
    except OSError:
        return None


def _no_signed_material(
    backend: RemoteBackend, ref: RunRef, key: str
) -> tuple[Mapping | None, Path | None]:
    fetch = getattr(backend, "signed_material", None)
    if not callable(fetch):
        return None, None
    try:
        return fetch(ref, key)
    except (RemoteBackendError, OSError):
        return None, None  # no signed material: the result is unsigned and runs locally


@dataclass
class RouterIO:
    """Every effect the executor has (module docstring).

    ``backends`` maps each enabled REMOTE entry name to its backend; ``health`` maps an entry
    name to a value-free probe reason (``None``/absent: healthy); ``local_queued`` an entry
    name to the engine's queued count; ``signs(name)`` whether a request on that entry asks
    the workflow to sign (its trust mode is ``shadow`` or ``accept``); ``seed(name)`` the
    entry's seed pins for the dispatch (``remote_backend_gh.SeedPins``), or ``None`` when it
    pins no ``seed_identity`` (trust ADR Amendment LC); ``signed_material``
    fetches a run's key attestation and bundle; ``new_corr`` mints a correlation id.
    """

    backends: Mapping[str, RemoteBackend]
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    echo: Callable[[str], None]
    warn: Callable[[str], None]
    health: Mapping[str, str | None] = field(default_factory=dict)
    local_queued: Mapping[str, int] = field(default_factory=dict)
    signs: Callable[[str], bool] = lambda _name: False
    seed: Callable[[str], object | None] = lambda _name: None
    signed_material: SignedMaterial = _no_signed_material
    #: Keeps one shadow evaluation's report (a ``trust_policy.TrustReport``: an evidence key's,
    #: Amendment S1B step 3; or a decided red's refused under ``fail``, Amendment RR.2); the
    #: default keeps nothing.
    record_report: Callable[[object], None] = lambda _report: None
    #: ``store_shards(entry name, verdicts)``: a decided red's shard verdicts into the advisory
    #: store, as reclaim's ingest stores a shadow's (Amendment RR, delta 3).  Default: nothing.
    store_shards: Callable[[str, Sequence[RemoteVerdict]], None] = lambda _name, _verdicts: None
    #: Reads one downloaded file (a shard's ``verdict-v2`` or JUnit report) for the decided-red
    #: check (Amendment RR, items 4 and 7); ``None`` when it cannot be read.
    read: Callable[[Path], bytes | None] = _read_file
    new_corr: Callable[[], str] = lambda: str(uuid.uuid4())
    pacing: Pacing = field(default_factory=Pacing)
    #: ``hold_identity(tree, cmd_hash)``: the admission port's remote placement of one key's
    #: identity -- its identity lock, never a host slot (module docstring).  Default: nothing.
    hold_identity: Callable[[str, str], contextlib.AbstractContextManager[object]] = (
        lambda _tree, _cmd_hash: contextlib.nullcontext()
    )
    #: ``admit_release(commit)``: the release lane's admission (module docstring) -- returns
    #: once this frame's remote dispatches may go; ``commit`` is the gate's own commit
    #: (``Candidate.commit``; ``None`` when unknown).  Default: admitted at once.
    admit_release: Callable[[str | None], object] = lambda _commit: None


@dataclass
class _Remote:
    """One open remote gate request: its entry, ledger record, keys and deadlines."""

    backend: RoutingEntry
    entry: LedgerEntry
    keys: dict[str, int]  # key -> shards (the GATE keys: the ones ``attest`` decides)
    started: float
    errors: int = 0
    #: Amendment S1B step 3: keys that ride in this gate run only as evidence (key -> shards).
    #: They run locally anyway; their results are recorded by the shadow evaluation, never
    #: passed to ``attest`` and never re-routed.
    evidence: dict[str, int] = field(default_factory=dict)
    #: When a poll first saw the run started (the ``timeout`` counts from it), bh-1ny163.
    running_since: float | None = None
    #: Whether the gate said once that the run waits in the queue.
    announced: bool = False
    #: Amendment PE.4, a ``finish`` gate only: when the gate stops waiting, on the router's
    #: clock, counted from before the dispatch.  ``None``: no such bound.
    wait_until: float | None = None


@dataclass(frozen=True)
class LeftRun:
    """A ``release-exact`` gate run the gate stopped waiting on while it was still queued, left
    running for a later re-observe by its run id (bh-1ny163): the ledger entry as it was, its
    gate keys and evidence keys with their shard counts, and why it was left.  JSON both ways,
    so the caller can keep it beside the release."""

    entry: LedgerEntry
    keys: Mapping[str, int]
    evidence: Mapping[str, int]
    reason: str = ""

    @property
    def run_id(self) -> int | None:
        return self.entry.ref.run_id

    def to_json(self) -> dict:
        return {
            "run_id": self.run_id,
            "entry": self.entry.to_json(),
            "keys": dict(self.keys),
            "evidence": dict(self.evidence),
            "reason": self.reason,
        }

    @classmethod
    def from_json(cls, data: Mapping) -> LeftRun:
        """Raises ``ValueError`` (or ``KeyError`` / ``TypeError``) on a malformed record."""
        entry = LedgerEntry.from_json(data["entry"])
        keys, evidence = data["keys"], data.get("evidence") or {}
        if not isinstance(keys, Mapping) or not isinstance(evidence, Mapping):
            raise ValueError("malformed left run")
        if entry.ref.run_id is None or entry.corr is None or data.get("run_id") != entry.ref.run_id:
            raise ValueError("a left run records its run id and correlation id")
        return cls(
            entry=entry,
            keys={str(k): int(v) for k, v in keys.items()},
            evidence={str(k): int(v) for k, v in evidence.items()},
            reason=str(data.get("reason") or ""),
        )


def finish_exact_pending(
    ledger: RouteLedger, trust: TrustPolicy, table: ValidationRoutingConfig, bead: str
) -> bool:
    """The shadow-suppression rule's scope (Amendment S1B, 1b.3 step 3): the ledger still holds
    an entry for ``bead``, open or released, with boundary ``finish-exact`` on a
    ``main-with-input`` routing entry, and ``finish-exact`` is in that entry's ``shadow_at`` or
    ``accept_at``.  ``False`` for a trust seam that cannot say (nothing configured)."""
    configured = getattr(trust, "finish_exact_configured", None)
    if not callable(configured) or not bead:
        return False
    routed = {b.name: entry_for(b) for b in table.enabled_backends() if b.is_remote}
    return any(configured(e.name) for e in ledger.finish_exact_entries(bead, routed))


class ValidationRouter:
    """The executor for one hive and one gate column (module docstring)."""

    def __init__(
        self,
        table: ValidationRoutingConfig,
        trust: TrustPolicy,
        ledger: RouteLedger,
        io: RouterIO,
        *,
        boundary: Column,
        durations: Durations | None = None,
        shardable: Collection[str] | None = None,
    ) -> None:
        self.table = table
        self.trust = trust
        self.ledger = ledger
        self.io = io
        self.boundary = boundary
        self.durations = durations or Durations()
        #: Seconds of ``merge_wait_seconds`` already spent before the merge slot (PE.4).
        self.waited = 0.0
        #: The remote entries a send-ahead may dispatch to (PE.4); ``None``: any.  A key routed
        #: elsewhere is placed local, so it is not sent.
        self.send_only_to: Collection[str] | None = None
        #: The catalog fact (bh-ep351k): the keys whose ``attest-<key>`` recipe the shard runner
        #: can shard (:func:`~.validation_routing.shardable_keys`), answered for every key an
        #: entry shards, not only this gate's.  ``None`` (no recipe source) falls back to each
        #: :class:`GateKey`'s own ``shardable`` flag.
        self.shardable = None if shardable is None else frozenset(shardable)

    def is_shardable(self, key: GateKey) -> bool:
        """Whether ``key`` may be sharded: the catalog fact when the router has one."""
        return key.shardable if self.shardable is None else key.name in self.shardable

    def static_problems(
        self, phase: str, keys: Sequence[GateKey], *, integration_branch: str
    ) -> list[str]:
        """The routing configuration errors for this gate's keys (routing ADR D4, row 1)."""
        shardable = (
            [key.name for key in keys if key.shardable]
            if self.shardable is None
            else self.shardable
        )
        return static_problems(
            self.table,
            self.trust,
            {phase: [key.name for key in keys]},
            shardable=shardable,
            integration_branch=integration_branch,
        )

    def observation(self) -> Observation:
        health = {name: reason for name, reason in self.io.health.items() if reason is not None}
        return self.ledger.observation(self.table, health=health, local_queued=self.io.local_queued)

    def start(
        self, keys: Sequence[GateKey], candidate: Candidate, *, shadows: bool = True
    ) -> RoutedGate:
        """Route ``keys``, dispatch the remote ones and the shadows; see :class:`RoutedGate`.

        Anything raised part-way (a backend bug, ``KeyboardInterrupt``) closes the gate before
        it propagates: every remote gate run already dispatched is cancelled where the backend
        can and released, every shadow sent is released, so no run leaks unrecorded."""
        gate = RoutedGate(self, keys, candidate)
        try:
            gate._place_all()
            if shadows:
                gate._send_shadows()
        except BaseException:
            with contextlib.suppress(Exception):  # the original error is the one to report
                gate.close()
            raise
        return gate

    def adopt(
        self, keys: Sequence[GateKey], candidate: Candidate, left: LeftRun
    ) -> RoutedGate | str:
        """A gate that waits on ``left``, a run an earlier gate of this candidate dispatched and
        stopped waiting on (bh-1ny163), instead of dispatching a new one; or why it cannot.

        The run must be a ``main-with-input`` gate request of this candidate at this gate's
        column, on an entry still enabled here, its keys among ``keys``.  The ledger entry is
        written back under this process (``open``; its cancel record kept, so reclaim never
        cancels it) and the backend is told the title the run must show
        (``expect_dispatched``).  Nothing is dispatched; :meth:`RoutedGate.observe` polls it."""
        entry = left.entry
        backend = next(
            (b for b in self.table.enabled_backends() if b.name == entry.name and b.is_remote),
            None,
        )
        port = self.io.backends.get(entry.name)
        if (
            not isinstance(backend, GhActionsRoutingBackend)
            or backend.dispatch_shape != MAIN_WITH_INPUT
            or port is None
        ):
            return f"{entry.name} is not an enabled main-with-input entry here"
        if (entry.purpose, entry.boundary) != ("gate", self.boundary):
            return f"run {left.run_id} is a {entry.purpose} run at {entry.boundary}"
        if (entry.ref.bead, entry.ref.commit, entry.ref.tree) != (
            candidate.bead,
            candidate.commit,
            candidate.tree,
        ):
            return f"run {left.run_id} was dispatched for {entry.ref.bead}, not {candidate.bead}"
        names = {key.name for key in keys}
        unknown = sorted(set(left.keys) - names)
        if unknown or not left.keys:
            return f"run {left.run_id} carries keys this gate does not run: {unknown}"
        restored = self.ledger.restore(entry)
        expect = getattr(port, "expect_dispatched", None)
        if callable(expect) and entry.corr is not None and entry.ref.run_id is not None:
            expect(entry.ref.run_id, entry.corr)
        gate = RoutedGate(self, keys, candidate)
        gate.evidence_keys.update(left.evidence)
        gate.remote.append(
            _Remote(
                backend,
                restored,
                dict(left.keys),
                self.io.clock(),
                evidence=dict(left.evidence),
            )
        )
        return gate


class RoutedGate:
    """One gate in flight: what runs locally, what runs remotely, and what is already decided."""

    def __init__(
        self, router: ValidationRouter, keys: Sequence[GateKey], candidate: Candidate
    ) -> None:
        self.router = router
        self.candidate = candidate
        self.keys = {key.name: key for key in keys}
        self.obs = router.observation()
        self.local: list[str] = []
        self.results: dict[str, int] = {}
        self.remote: list[_Remote] = []
        self.shadows: list[LedgerEntry] = []
        self.shadow_routes: dict[str, RoutingEntry] = {}
        self.attempts: dict[str, int] = dict.fromkeys(self.keys, 0)
        self.excluded: dict[str, set[str]] = {name: set() for name in self.keys}
        self.rerouted: list[str] = []
        #: Keys whose remote request may have run (an accepted but unobserved dispatch): they
        #: are routed with every remote excluded, without spending ``retry_unknown``.
        self.post_execution: set[str] = set()
        #: Amendment S1B step 3: keys sent as EVIDENCE in a gate request (they also run
        #: locally), and whether each one's shadow evaluation was recorded at return time.
        #: Gate-key results live in ``results`` / ``finish()``; these never do.
        self.evidence_keys: set[str] = set()
        self.evidence_recorded: dict[str, bool] = {}
        #: The identity locks this gate holds once it places a key remote (module docstring).
        self.identities: contextlib.ExitStack | None = None
        #: ``release-exact`` gate runs left queued for a later re-observe (bh-1ny163).
        self.left: list[LeftRun] = []
        #: Inside :meth:`observe`: a poll or fetch that fails keeps the run left (bh-8bqi9a).
        self.observing = False
        #: Whether the release lane has admitted this gate's remote dispatches (bh-7yqvzp).
        self.lane_admitted = False
        #: Amendment RR: the caller's hook on a red decided under ``fail`` (``finish``'s
        #: ``on_red``), so its fail-fast takes effect inside the wait.
        self.on_red: Callable[[str, int], None] = lambda _name, _rc: None

    # ---- helpers -------------------------------------------------------------------------

    @property
    def table(self) -> ValidationRoutingConfig:
        return self.router.table

    @property
    def io(self) -> RouterIO:
        return self.router.io

    def _remote_names(self) -> frozenset[str]:
        return frozenset(b.name for b in self.table.backends if b.is_remote)

    def _route(self, name: str, *, every_remote: bool = False) -> Route | NoRoute:
        key = self.keys[name]
        excluded = self._remote_names() if every_remote else frozenset(self.excluded[name])
        job = RouteJob(
            key=name,
            boundary=self.router.boundary,
            cmd_hash=key.cmd_hash,
            excluded=excluded,
            shardable=self.router.is_shardable(key),
        )
        decision = _route_one(job, self.router, self.obs)
        self._record_capacity_skips(name, decision)
        return decision

    def _record_capacity_skips(self, name: str, decision: Route | NoRoute) -> None:
        """Persist each ``at capacity N/M`` skip of this placement for ``bh doctor`` (the
        gate's stderr is otherwise the only place it shows).  Best effort: a ledger that
        cannot be written never changes the placement."""
        for skip in decision.skipped:
            if skip.reason.startswith(AT_CAPACITY):
                with contextlib.suppress(OSError):
                    self.router.ledger.record_capacity_skip(
                        skip.name, f"{skip.name}: {skip.reason}", key=name
                    )

    @property
    def _finishing(self) -> bool:
        """A ``finish-exact`` gate with its candidate (Amendment S1B): the only gate whose
        requests carry M, P and C and whose gate run carries evidence keys."""
        return self.candidate.finish is not None and self.router.boundary == _FINISH_EXACT

    @property
    def _exact(self) -> bool:
        """A gate at an exact column with its own candidate: a finish (M, P, C at
        ``finish-exact``) or a release run (R at ``release-exact``, Amendment RX, RX.3 step 1).
        Only such a gate's run carries evidence keys."""
        return self._finishing or (
            self.candidate.release is not None
            and self.candidate.release == self.candidate.commit
            and self.router.boundary == _RELEASE_EXACT
        )

    def _evidence_for(self, backend: RoutingEntry) -> list[str]:
        """The keys that ride in ``backend``'s gate request as evidence (Amendment S1B step 3):
        keys placed locally whose advisory shadow this entry would have taken -- admitted by its
        ``accepts.keys`` but not counted by trust.  Only an exact gate (a finish, or a release
        run: Amendment RX names every admitted release key in R's request), only a
        ``main-with-input`` entry; otherwise none (today's request, byte for byte)."""
        if not self._exact or backend.dispatch_shape != MAIN_WITH_INPUT:
            return []
        return [
            name
            for name in self.local
            if name not in self.evidence_keys
            and name in self.shadow_routes
            and self.shadow_routes[name].name == backend.name
        ]

    def _charge(self, backend: RoutingEntry, key: str) -> None:
        if backend.is_remote:
            self.obs = self.obs.charged(backend.name, jobs_for(backend, key))

    def _no_route(self, name: str, decision: NoRoute) -> None:
        self.io.warn(f"  ? {name}: no routing entry can take it now — {decision.explain()}")
        self.results[name] = UNKNOWN

    # ---- placement (steps 2-3) -----------------------------------------------------------

    def _place_all(self) -> None:
        pending = list(self.keys)
        while pending:
            by_backend: dict[str, list[str]] = {}
            entries: dict[str, RoutingEntry] = {}
            for name in pending:
                spent = self.attempts[name] > self.table.retry_unknown
                decision = self._route(name, every_remote=spent or name in self.post_execution)
                if isinstance(decision, NoRoute):
                    self._no_route(name, decision)
                    continue
                self._charge(decision.backend, name)
                if decision.shadow is not None and name not in self.shadow_routes:
                    self.shadow_routes[name] = decision.shadow
                    self._charge(decision.shadow, name)
                only = self.router.send_only_to
                if not decision.backend.is_remote or (
                    only is not None and decision.backend.name not in only
                ):
                    self.local.append(name)
                    continue
                by_backend.setdefault(decision.backend.name, []).append(name)
                entries[decision.backend.name] = decision.backend
            pending = []
            if by_backend:
                self._admit_release()
                self._hold_identities()
            for backend_name, names in by_backend.items():
                failed, ran = self._dispatch_gate(
                    entries[backend_name], names, self._evidence_for(entries[backend_name])
                )
                for name in failed:
                    self.excluded[name].add(backend_name)
                    if ran:
                        self.post_execution.add(name)
                    else:
                        self.attempts[name] += 1
                pending.extend(failed)

    def _admit_release(self) -> None:
        """Wait, once per gate and before any identity lock or remote dispatch, for this
        frame's release lane (module docstring): a gate of the release commit goes at once."""
        if self.lane_admitted:
            return
        self.io.admit_release(self.candidate.commit or None)
        self.lane_admitted = True

    def _hold_identities(self) -> None:
        """Take every key's identity lock, once, in ``cmd_hash`` order (module docstring).

        Evidence keys (Amendment S1B step 3) need no lock of their own beyond this: they are
        remote placements of keys the entry admits but trust does not count, and the
        conservative reading of the admission rule is that ANY remote-dispatched key holds its
        identity.  Every evidence key is drawn from ``self.local``, a subset of ``self.keys``,
        so its ``cmd_hash`` is already in the sorted set below: a finish-exact gate that ships
        evidence holds its identity in the same single, ``cmd_hash``-ordered acquisition,
        before the first remote dispatch (evidence only ever rides in a gate request), and
        releases it in :meth:`close` like every other key."""
        if self.identities is not None:
            return
        held = contextlib.ExitStack()
        try:
            for cmd_hash in sorted({key.cmd_hash for key in self.keys.values()}):
                held.enter_context(self.io.hold_identity(self.candidate.tree, cmd_hash))
        except BaseException:
            held.close()
            raise
        self.identities = held

    def _request(
        self, backend: RoutingEntry, names: Sequence[str], evidence: Sequence[str] = ()
    ) -> RemoteRequest:
        assert isinstance(backend, GhActionsRoutingBackend)
        names = (*names, *evidence)
        return RemoteRequest(
            tree=self.candidate.tree,
            commit=self.candidate.commit,
            bead=self.candidate.bead,
            requester=self.candidate.requester,
            keys=tuple(KeyRequest(name, backend.shard_count(name)) for name in names),
            max_parallel=backend.max_parallel,
        )

    def _submit(
        self,
        backend: RoutingEntry,
        names: Sequence[str],
        purpose: str,
        evidence: Sequence[str] = (),
    ) -> tuple[LedgerEntry | None, str]:
        """Push (and for main-with-input dispatch) one request; ``(ledger entry, "")`` or
        ``(None, why)`` on a pre-execution failure (the validate ref is deleted).  A dispatch
        that was accepted but whose run is unobserved -- or whose run the ledger cannot record
        (an ``OSError``) -- raises :class:`RemoteRunUnobserved` with the ledger entry released
        (kept for a later advisory ingest).  Anything else raised once the request is in the
        ledger (a backend bug, ``KeyboardInterrupt``) cancels the run where the backend can and
        releases the entry before it propagates."""
        port = self.io.backends.get(backend.name)
        if port is None:
            return None, "no backend is configured for this entry"
        ref: RunRef | None = None
        entry: LedgerEntry | None = None
        found: RunRef | None = None
        try:
            request = self._request(backend, names, evidence)
            ref = _push(port, request, purpose)
            corr = self.io.new_corr() if backend.dispatch_shape == MAIN_WITH_INPUT else None
            entry = self.router.ledger.open(
                ref,
                type=backend.type,
                purpose=purpose,  # type: ignore[arg-type]
                keys=(*names, *evidence),
                jobs=sum(jobs_for(backend, name) for name in (*names, *evidence)),
                corr=corr,
                boundary=self.router.boundary,
                candidate=self.candidate.finish if self._finishing else None,
            )
            if corr is not None:
                dispatch = getattr(port, "dispatch", None)
                if self.router.send_only_to is not None:  # a send-ahead looks for no run
                    dispatch = getattr(port, "dispatch_only", dispatch)
                if not callable(dispatch):
                    raise RemoteBackendError(
                        f"{backend.name} cannot dispatch a main-with-input run"
                    )
                seed = self.io.seed(backend.name)
                try:
                    found = dispatch(
                        ref,
                        corr=corr,
                        sign=bool(self.io.signs(backend.name)),
                        purpose=purpose,
                        **({"seed": seed} if seed is not None else {}),
                    )
                except RemoteRunUnobserved as exc:
                    why = f"dispatched, but its run is unobserved: {exc}"[:300]
                    with contextlib.suppress(OSError):
                        self.router.ledger.release(entry, why)
                    raise RemoteRunUnobserved(why) from None
                try:
                    entry = self.router.ledger.update_ref(entry, found)
                except OSError as exc:
                    # GitHub accepted the dispatch: the run may be running.  Post-execution.
                    why = (
                        f"dispatched (run {found.run_id}), but the route ledger cannot record "
                        f"it: {type(exc).__name__}"
                    )[:300]
                    with contextlib.suppress(OSError):
                        self.router.ledger.release(entry, why)
                    raise RemoteRunUnobserved(why) from None
            return entry, ""
        except RemoteRunUnobserved:
            raise
        except (RemoteBackendError, ValueError, OSError) as exc:
            if entry is not None:
                self.router.ledger.close(entry)
            if ref is not None:
                _delete_ref(port, ref)
            return None, f"{type(exc).__name__}: {exc}"[:300]
        except BaseException as exc:
            with contextlib.suppress(Exception):  # the original error is the one to report
                self._abandon(port, ref, entry, found, exc)
            raise

    def _abandon(
        self,
        port: RemoteBackend,
        ref: RunRef | None,
        entry: LedgerEntry | None,
        found: RunRef | None,
        exc: BaseException,
    ) -> None:
        """Best effort while ``exc`` propagates out of :meth:`_submit`: a request already in
        the ledger is cancelled where the backend can and released (a later reclaim pass
        ingests it); one pushed but never recorded has its validate ref deleted."""
        if entry is None:
            if ref is not None:
                _delete_ref(port, ref)
            return
        why = f"the gate stopped while sending this request ({type(exc).__name__})"
        self.router.ledger.release(entry, why, _cancel_ref(port, found or entry.ref))

    def _charge_failure(self, name: str) -> None:
        """Count a request that did not get out against ``name``'s breaker -- but not one of a
        send-ahead (PE.4): it runs on a short time budget at submit, and its failures must not
        close the entry to the gates that wait."""
        if self.router.send_only_to is None:
            self.router.ledger.record_outcome(name, "unknown", self.table)

    def _dispatch_gate(
        self, backend: RoutingEntry, names: list[str], evidence: Sequence[str] = ()
    ) -> tuple[list[str], bool]:
        """Dispatch one remote gate request: ``(keys to route again, may have run)``.  A
        pre-execution 75 routes them again (``retry_unknown``); an accepted but unobserved
        dispatch is a post-execution 75: every remote excluded.  ``evidence`` keys ride in the
        request but are never part of the returned (re-routable) gate keys."""
        wait_until = self._wait_until(backend)
        try:
            entry, why = self._submit(backend, names, "gate", evidence)
        except RemoteRunUnobserved as exc:
            self._charge_failure(backend.name)
            self.io.warn(
                f"  ? {', '.join(names)}: post-execution exit 75 on {backend.name} ({exc}); "
                "running locally"
            )
            return names, True
        if entry is None:
            self._charge_failure(backend.name)
            self.io.warn(
                f"  ? {', '.join(names)}: pre-execution exit 75 on {backend.name} ({why}); "
                "routing again"
            )
            return names, False
        shards = {name: backend.shard_count(name) for name in names}  # type: ignore[union-attr]
        extra = {name: backend.shard_count(name) for name in evidence}  # type: ignore[union-attr]
        self.evidence_keys.update(evidence)
        self.remote.append(
            _Remote(
                backend,
                entry,
                shards,
                self.io.clock(),
                evidence=extra,
                wait_until=wait_until,
            )
        )
        self.io.echo(
            f"  → {', '.join(names)}: routed to {backend.name} ({entry.ref.ref} @ "
            f"{entry.ref.head_sha[:12]}); the gate waits for its result"
        )
        return [], False

    def _wait_until(self, backend: RoutingEntry) -> float | None:
        """At ``finish`` (the merge of one bead, which waits holding the merge slot): the
        entry's ``merge_wait_seconds`` from now (Amendment PE.4); ``None`` elsewhere."""
        if self.router.boundary != _FINISH:
            return None
        ask = getattr(self.router.trust, "merge_wait_seconds", None)
        seconds = ask(backend.name) if callable(ask) else None
        if seconds is None:
            return None
        # What the merge already waited before its slot (PE.4) counts against the same bound.
        return self.io.clock() + max(0.0, seconds - self.router.waited)

    def hand_off(self) -> list[str]:
        """Leave every remote gate request running for a later orphan pass to attest (Amendment
        PE.4, sent ahead at submit); the keys they carry.  :meth:`close` then cancels none."""
        sent: list[str] = []
        for remote in list(self.remote):
            self.router.ledger.hand_off(remote.entry, remote.keys)
            self.remote.remove(remote)
            sent.extend(remote.keys)
        return sent

    # ---- shadows (step 4) ----------------------------------------------------------------

    def _shadow_suppressed(self) -> bool:
        """Amendment S1B, 1b.3 step 3: no advisory shadow for this bead while the ledger holds
        a ``finish-exact`` entry for it on a ``main-with-input`` entry that lists ``finish-exact``
        in ``shadow_at`` or ``accept_at`` (the per-bead dispatch group would cancel M's run).
        Outside that scope -- including every gate with no finish-exact configured -- ``False``."""
        return finish_exact_pending(
            self.router.ledger, self.router.trust, self.table, self.candidate.bead
        )

    def _send_shadows(self) -> None:
        by_backend: dict[str, list[str]] = {}
        entries: dict[str, RoutingEntry] = {}
        if self.shadow_routes and self._shadow_suppressed():
            self.io.echo(
                "  · advisory shadows suppressed: a finish-exact request for this bead is in "
                "the route ledger"
            )
            return
        for name, target in self.shadow_routes.items():
            if name in self.evidence_keys:
                continue  # it rides in the gate request as evidence (step 3)
            by_backend.setdefault(target.name, []).append(name)
            entries[target.name] = target
        for backend_name, names in by_backend.items():
            target = entries[backend_name]
            in_ledger = self.router.ledger.entries()
            if any(
                e.purpose == "shadow"
                and e.name == backend_name
                and e.ref.bead == self.candidate.bead
                and e.ref.tree == self.candidate.tree
                for e in in_ledger
            ):
                self.io.echo(
                    f"  · advisory shadow on {backend_name}: one for this tree is already in flight"
                )
                continue
            self._admit_release()
            try:
                entry, why = self._submit(target, names, "shadow")
            except RemoteRunUnobserved as exc:
                self.io.warn(f"  · advisory shadow on {backend_name}: {exc}")
                continue
            if entry is None:
                self.router.ledger.record_outcome(backend_name, "unknown", self.table)
                self.io.warn(f"  · advisory shadow on {backend_name} not sent: {why}")
                continue
            self.shadows.append(entry)
            self.io.echo(
                f"  · advisory shadow of {', '.join(names)} sent to {backend_name} "
                f"({entry.ref.ref}); not waiting (advisory only)"
            )

    # ---- local runs (step 5) -------------------------------------------------------------

    def retry_local(self, name: str, rc: int, run: Callable[[], int]) -> int:
        """A local ``75`` re-runs on the same entry while the key's ``retry_unknown`` budget
        lasts (routing ADR D7); any other result, or a spent budget, is returned as is."""
        while rc == UNKNOWN and self.attempts.get(name, 0) < self.table.retry_unknown:
            self.attempts[name] = self.attempts.get(name, 0) + 1
            self.io.warn(f"  ? {name}: exit 75 on a local entry; retrying it there")
            rc = run()
        return rc

    # ---- remote results (step 6) ---------------------------------------------------------

    def finish(
        self,
        run_local: Callable[[str], int],
        *,
        stopped: Callable[[], bool] = lambda: False,
        on_red: Callable[[str, int], None] | None = None,
        run_group: Callable[[list[str]], Mapping[str, int | None]] | None = None,
    ) -> dict[str, int | None]:
        """Wait for every remote gate request, re-routing to a local entry what does not end
        green-and-accepted.  Returns every remote or re-routed key's result (``None``: not run,
        fail-fast).  ``run_local(name)`` runs one key on a local entry (and echoes it).

        ``on_red(name, rc)`` is called, inside the wait, for each red decided under
        ``on_remote_red: fail`` (Amendment RR.2): the caller sets its fail-fast there, so
        ``stopped`` answers at once and no key re-routed to a local entry runs after the gate is
        known red.  Under ``local`` it is never called.

        ``run_group(names)``, when given and more than one key was re-routed, runs keys side by
        side on a local entry and returns the results of those it took (``None``: not run,
        fail-fast); ``run_local`` runs the rest afterwards, one at a time."""
        if on_red is not None:
            self.on_red = on_red
        out: dict[str, int | None] = {}
        delay = self.io.pacing.first_delay
        while self.remote:
            if stopped():
                for remote in self.remote:
                    out.update(dict.fromkeys(remote.keys))
                self.cancel("fail-fast")
                break
            still: list[_Remote] = []
            for remote in self.remote:
                decided = self._poll(remote)
                if decided is None:
                    still.append(remote)
                    continue
                for name, rc in decided.items():
                    if rc is None:
                        self.rerouted.append(name)
                    else:
                        out[name] = rc
            self.remote = still
            if self.remote and not stopped():  # a red decided under fail stops at once
                bounds = [r.wait_until for r in self.remote if r.wait_until is not None]
                left = min(bounds) - self.io.clock() if bounds else delay
                self.io.sleep(max(0.0, min(delay, left)))
                delay = min(delay * self.io.pacing.factor, self.io.pacing.max_delay)
        grouped: Mapping[str, int | None] = {}
        decisions: dict[str, Route | NoRoute] = {}
        if run_group is not None and len(self.rerouted) > 1 and not stopped():
            decisions = {name: self._route(name, every_remote=True) for name in self.rerouted}
            placed = [n for n, decision in decisions.items() if not isinstance(decision, NoRoute)]
            if len(placed) > 1:
                grouped = run_group(placed)
        for name in self.rerouted:
            if name in grouped:
                rc = grouped[name]
                out[name] = (
                    rc if rc is None else self.retry_local(name, rc, lambda n=name: run_local(n))
                )
                continue
            if stopped():
                out[name] = None
                continue
            decision = decisions.get(name)
            if decision is None:
                decision = self._route(name, every_remote=True)
            if isinstance(decision, NoRoute):
                self._no_route(name, decision)
                out[name] = UNKNOWN
                continue
            rc = run_local(name)
            out[name] = self.retry_local(name, rc, lambda n=name: run_local(n))
        return out

    def _poll(self, remote: _Remote) -> dict[str, int | None] | None:
        """One poll of ``remote``: ``None`` while it is running, else each key's result
        (``None`` = route again with every remote excluded).

        Three wall-clock bounds, none of them a poll count (bh-1ny163): a run not found within
        ``find_within``; a found run still in the queue past the entry's ``queue_timeout``
        (from the dispatch); a started run past its ``timeout`` (from when a poll first saw it
        started).  A run the backend refuses as not this request's is given up at once and
        never cancelled."""
        port = self.io.backends[remote.backend.name]
        now = self.io.clock()
        elapsed = now - remote.started
        try:
            status = port.poll(remote.entry.ref)
        except RemoteRunUnobserved as exc:
            return self._refuse_foreign(remote, str(exc))
        except (RemoteBackendError, OSError) as exc:
            why = f"polling failed: {type(exc).__name__}"
            if self.observing:  # one poll, no later one to retry on: keep the run left
                return self._keep(remote, why)
            remote.errors += 1
            if remote.errors < self.io.pacing.max_poll_errors:
                return None
            return self._give_up(remote, why, "unknown")
        remote.errors = 0
        remote.entry = self.router.ledger.update_ref(remote.entry, status.run)
        if status.completed:
            return self._completed(remote, port)
        if remote.wait_until is not None and now >= remote.wait_until:
            # Not the remote's failure: the breaker is left alone.
            why = "the merge stopped waiting (merge_wait_seconds)"
            return self._give_up(remote, why, None)
        if status.run.run_id is None:
            if elapsed >= self.io.pacing.find_within:
                return self._give_up(remote, f"run not found within {elapsed:.0f}s", "unknown")
        elif status.state == "queued" and remote.running_since is None:
            return self._queued(remote, status.run, elapsed)
        elif remote.running_since is None:
            remote.running_since = now
        ran = now - (remote.started if remote.running_since is None else remote.running_since)
        timeout = getattr(remote.backend, "timeout_seconds", None)
        if timeout is not None and ran >= timeout:
            return self._give_up(remote, f"run exceeded its timeout ({timeout}s)", "unknown")
        return None

    def _queued(self, remote: _Remote, run: RunRef, elapsed: float) -> dict[str, int | None] | None:
        """A found run still in GitHub's queue: waited on until the entry's ``queue_timeout``
        (wall-clock since the dispatch), then given up with the elapsed time and the run id.  At
        ``release-exact`` it is left running for a later re-observe (:class:`LeftRun`)."""
        budget = getattr(remote.backend, "queue_timeout_seconds", None)
        if budget is None or elapsed < budget:
            if not remote.announced:
                remote.announced = True
                self.io.echo(
                    f"  · run {run.run_id} on {remote.backend.name} is queued (not started); "
                    f"waiting up to {budget}s for it"
                )
            return None
        why = f"run {run.run_id} still queued after {elapsed:.0f}s (queue_timeout {budget}s)"
        if self.router.boundary != _RELEASE_EXACT:
            return self._give_up(remote, why, "unknown")
        why += "; left running: re-observe it by its run id"
        decided = self._give_up(remote, why, "unknown", cancel="abandoned")
        self._leave(remote, why)
        return decided

    def _leave(self, remote: _Remote, why: str) -> None:
        """Keep ``remote`` in :attr:`left` as its ledger entry now reads: released and
        ``abandoned``, so a re-observe that dies part-way is never cancelled by reclaim."""
        entry = replace(remote.entry, state="released", reason=why, cancel="abandoned")
        self.left.append(LeftRun(entry, dict(remote.keys), dict(remote.evidence), why))

    def _refuse_foreign(self, remote: _Remote, why: str) -> dict[str, int | None]:
        """The run the dispatch found turned out not to be this request's (it started under
        another title): never cancelled and never waited on, and the ledger forgets its run id,
        so a reclaim pass looks the request's own run up by its correlation id (as for a
        dispatch whose run was never observed)."""
        ref = remote.entry.ref
        unpinned = replace(ref, run_id=None, run_attempt=None)
        remote.entry = self.router.ledger.update_ref(remote.entry, unpinned)
        return self._give_up(remote, f"run refused: {why}"[:300], "unknown", cancel="none")

    def _give_up(
        self, remote: _Remote, why: str, outcome: str | None, *, cancel: CancelState | None = None
    ) -> dict[str, int | None]:
        """A post-execution 75: cancel where possible (``cancel`` given: that record instead,
        no cancel sent), keep the ref for a later ingest.  ``outcome`` ``None`` records none."""
        if cancel is None:
            cancel = self._cancel_one(remote)
        self.router.ledger.release(remote.entry, why, cancel)
        if outcome is not None:
            self.router.ledger.record_outcome(remote.backend.name, outcome, self.table)  # type: ignore[arg-type]
        names = ", ".join(remote.keys)
        self.io.warn(
            f"  ? {names}: post-execution exit 75 on {remote.backend.name} ({why}); running locally"
        )
        return dict.fromkeys(remote.keys)

    def _cancel_one(self, remote: _Remote) -> str:
        port = self.io.backends.get(remote.backend.name)
        if port is None:
            return "abandoned"
        return _cancel_ref(port, remote.entry.ref)

    def _completed(self, remote: _Remote, port: RemoteBackend) -> dict[str, int | None]:
        ref = remote.entry.ref
        try:
            verdicts = tuple(port.fetch(ref))
        except RemoteBackendError as exc:
            why = f"results cannot be fetched: {type(exc).__name__}"
            if self.observing:
                return self._keep(remote, why)
            return self._give_up(remote, why, "unknown")
        entry = entry_for(remote.backend)
        out: dict[str, int | None] = {}
        outcomes: list[str] = []
        self._record_evidence(remote, port, verdicts)
        self._keep_reds(remote, verdicts)
        for name, shards in remote.keys.items():
            aggregate = aggregate_key(ref, KeyRequest(name, shards), verdicts)
            if aggregate.outcome == "red":
                outcomes.append("red")
                out[name] = self._remote_red(remote, port, name, verdicts, aggregate.reasons)
                continue
            if aggregate.outcome != "pass":
                outcomes.append("unknown")
                reasons = (*_refusals(port, ref, name), *aggregate.reasons)
                self.io.warn(
                    f"  ? {name}: post-execution exit 75 on {remote.backend.name} "
                    f"({'; '.join(reasons)[:200]}); running locally"
                )
                out[name] = None
                continue
            attestation, bundle = self.io.signed_material(port, ref, name)
            result = RemoteResult(
                ref=ref,
                verdicts=verdicts,
                attestation=attestation,
                bundle=bundle if attestation is not None else None,
                corr=remote.entry.corr,
            )
            decision = attest_checked(
                self.router.ledger,
                self.router.trust,
                entry,
                name,
                self.router.boundary,
                ref.tree,
                self.keys[name].cmd_hash,
                result,
            )
            if isinstance(decision, Accepted):
                outcomes.append("ok")
                self.io.echo(
                    f"  ✓ {name}: remote green on {remote.backend.name} (run {ref.run_id}), "
                    f"accepted at {self.router.boundary}; not recorded in the local ledger"
                )
                out[name] = 0
                continue
            outcomes.append("advisory")
            self.io.warn(
                f"  ? {name}: remote green on {remote.backend.name} is advisory "
                f"({decision.reason}); running locally"
            )
            out[name] = None
        worst = next((o for o in ("ok", "red", "advisory") if o in outcomes), "unknown")
        self.router.ledger.record_outcome(remote.backend.name, worst, self.table)  # type: ignore[arg-type]
        self.router.ledger.close(remote.entry)
        return out

    # ---- a remote red (trust ADR Amendment RR) -------------------------------------------

    def _red_policy(self, remote: _Remote, name: str) -> str:
        """The resolved remote-red policy for (entry, key); ``local`` at ``release-exact``
        (RR.4: never consulted there), at ``finish`` (PE.4: the local run decides) and for a
        seam that cannot say."""
        if self.router.boundary in (_RELEASE_EXACT, _FINISH):
            return "local"
        policy = getattr(self.router.trust, "remote_red_policy", None)
        if not callable(policy):
            return "local"
        answer = policy(remote.backend.name, name)
        return answer if answer in ("local", "fail") else "local"

    def _remote_red(
        self,
        remote: _Remote,
        port: RemoteBackend,
        name: str,
        verdicts: tuple,
        reasons: Sequence[str],
    ) -> int | None:
        """A remote red of gate key ``name``: ``None`` (re-route it with every remote excluded,
        today's path) unless the policy is ``fail`` and the red is decided, when the result is
        its signed exit code and the key runs nowhere else (Amendment RR.2)."""
        backend = remote.backend.name
        why = "; ".join(reasons)[:200]
        policy = self._red_policy(remote, name)
        if policy == "local":
            self.io.warn(
                f"  ✗ {name}: remote red on {backend} ({why}); a remote red never blocks — "
                "running locally"
            )
            return None
        try:
            reading, report = self._read_red(remote, port, name, verdicts)
        except Exception as exc:  # noqa: BLE001 -- an evaluation that fails decides nothing
            reading = remote_red.RedReading.no(
                "2", f"the red could not be evaluated ({type(exc).__name__})"
            )
            report = None
        if not reading.decided or reading.exit_code is None:
            self.io.warn(
                f"  ✗ {name}: remote red on {backend} ({why}); not a decided red (item "
                f"{reading.item}: {reading.why[:200]}), so on_remote_red {policy} does not apply "
                "— running locally"
            )
            return None
        ref = remote.entry.ref
        self._record_red(remote, name, verdicts, report, policy)
        shards = ", ".join(reading.failing_shards)
        tests = (
            f"; failing tests: {remote_red.failing_tests_line(reading.failing_tests)}"
            if reading.failing_tests
            else ""
        )
        self.io.warn(
            f"  ✗ {name}: decided remote red on {backend}, run {ref.run_id} ({ref.run_url}): "
            f"exit {reading.exit_code} in {shards}{tests}; on_remote_red {policy}: the gate "
            "fails, no local run"
        )
        self.on_red(name, reading.exit_code)
        return reading.exit_code

    def _read_red(
        self, remote: _Remote, port: RemoteBackend, name: str, verdicts: tuple
    ) -> tuple[remote_red.RedReading, object | None]:
        """The nine items of a decided red, in order (Amendment RR, "Terms added"), with the
        trust report item 2 read (``None`` before it).  A leg-split key is not decided before
        item 1; the seam's evaluation records nothing (``evaluate``, never ``attest``)."""
        if name in remote_red.LEG_SPLIT_KEYS:
            return remote_red.RedReading.no(
                "leg-split", f"{name} is a leg-split key: its legs are folded into one verdict"
            ), None
        ref = remote.entry.ref
        attestation, bundle = self.io.signed_material(port, ref, name)
        result = RemoteResult(
            ref=ref,
            verdicts=verdicts,
            attestation=attestation,
            bundle=bundle if attestation is not None else None,
            corr=remote.entry.corr,
        )
        entry = entry_for(remote.backend)
        boundary = self.router.boundary
        result, refused = gate_result_checked(
            self.router.ledger, entry, boundary, result, require_entry=True
        )
        if refused is not None:
            return remote_red.RedReading.no("1", refused.reason), None
        evaluate = getattr(self.router.trust, "evaluate", None)
        if not callable(evaluate):
            return remote_red.RedReading.no("2", "the trust seam cannot evaluate a red"), None
        report = evaluate(entry, name, boundary, ref.tree, self.keys[name].cmd_hash, result)
        problem = _report_problem(report, name, ref, verdicts)
        if problem is not None:
            return remote_red.RedReading.no("2", problem), report
        document = report.verified.attestation  # type: ignore[union-attr]
        materials = [
            remote_red.ShardMaterial(
                label=verdict.shard.label,
                index=verdict.shard.index,
                count=verdict.shard.count,
                verdict=verdict.verdict,
                problems=tuple(verdict.problems),
                verdict_v2=self.io.read(verdict.verdict_v2) if verdict.verdict_v2 else None,
                reports={
                    path.name: data
                    for path in verdict.junit_paths
                    if (data := self.io.read(path)) is not None
                },
            )
            for verdict in verdicts
            if verdict.shard.key == name
        ]
        return remote_red.decide(document, name, materials), report

    def _record_red(
        self, remote: _Remote, name: str, verdicts: tuple, report: object, policy: str
    ) -> None:
        """Keep a decided red refused under ``policy``: its trust report naming the policy, and
        its shard verdicts in the advisory store, so the shadow report reads it as red
        (Amendment RR, delta 3).  Best effort: a record that cannot be written never turns a
        decided red green -- it is said, and the gate still fails."""
        try:
            self.io.record_report(replace(report, remote_red_policy=policy))  # type: ignore[type-var]
            self.io.store_shards(remote.backend.name, [v for v in verdicts if v.shard.key == name])
        except Exception as exc:  # noqa: BLE001 -- see the docstring
            self.io.warn(
                f"  · {name}: the decided red's record was not written ({type(exc).__name__})"
            )

    def _keep_reds(self, remote: _Remote, verdicts: tuple) -> None:
        """Where the entry shares results (trust ADR Amendment PE), keep the shard records of
        every key of this run with a shard that did not pass, under either ``on_remote_red``:
        a shared result is refused beside them.  Gate and evidence keys alike.  An entry that
        does not share stores nothing here."""
        shares = getattr(self.router.trust, "shares", None)
        entry = entry_for(remote.backend)
        if not callable(shares) or not any(shares(entry, column) for column in ("submit", "merge")):
            return
        red = {
            verdict.shard.key
            for verdict in verdicts
            if verdict.problems or verdict.verdict.get("outcome") != "pass"
        }
        red.update(
            name
            for name, shards in remote.keys.items()
            if aggregate_key(remote.entry.ref, KeyRequest(name, shards), verdicts).outcome == "red"
        )
        if red:
            self.io.store_shards(remote.backend.name, [v for v in verdicts if v.shard.key in red])

    def _record_evidence(self, remote: _Remote, port: RemoteBackend, verdicts: tuple) -> None:
        """Record the evidence keys of a returned run through the seam's shadow evaluation
        (ledger purpose ``gate``; Amendment S1B step 3), never through ``attest`` and never
        re-routed: they already run locally.  Their results are kept apart from the gate keys'
        (:attr:`evidence_recorded`).  A seam without the evaluation records nothing.

        Evidence is advisory: any error recording one key (an unexpected seam or ledger error
        included) records nothing for it -- fail closed -- and never stops the gate keys'
        results being decided (``_completed`` goes on)."""
        if not remote.evidence:
            return
        evaluate = getattr(self.router.trust, "shadow_evaluate", None)
        found: LedgerEntry | None = None
        try:
            found = self.router.ledger.find(remote.entry.ref, purpose="gate")
        except Exception as exc:  # noqa: BLE001 -- see the docstring
            self.io.warn(
                f"  · evidence not recorded: the ledger cannot be read ({type(exc).__name__})"
            )
            evaluate = None
        for name in remote.evidence:
            self.evidence_recorded[name] = False
            if not callable(evaluate):
                continue
            try:
                self._record_one_evidence(remote, port, verdicts, name, found, evaluate)
            except Exception as exc:  # noqa: BLE001 -- see the docstring
                self.io.warn(f"  · evidence {name}: report not recorded: {type(exc).__name__}")

    def _record_one_evidence(
        self,
        remote: _Remote,
        port: RemoteBackend,
        verdicts: tuple,
        name: str,
        found: LedgerEntry | None,
        evaluate: Callable[..., object],
    ) -> None:
        ref = remote.entry.ref
        attestation, bundle = self.io.signed_material(port, ref, name)
        problem = producer_problem(found, attestation)
        if problem is not None:
            self.io.warn(f"  · evidence {name}: identity refused: {problem}")
            return
        result = RemoteResult(
            ref=ref,
            verdicts=verdicts,
            attestation=attestation,
            bundle=bundle if attestation is not None else None,
            corr=remote.entry.corr,
            ledger=found.facts if found is not None else None,
        )
        report = evaluate(
            entry_for(remote.backend),
            name,
            self.router.boundary,
            ref.tree,
            self.keys[name].cmd_hash,
            result,
            purpose="gate",
        )
        if report is not None:
            self.io.record_report(report)
            self.evidence_recorded[name] = True
            self.io.echo(
                f"  · {name}: remote evidence on {remote.backend.name} recorded "
                "(shadow evaluation); it runs locally"
            )

    def observe(self) -> dict[str, int | None]:
        """ONE poll of every adopted run (:meth:`ValidationRouter.adopt`), never a wait: a
        completed run's keys as :meth:`finish` decides them (``0`` accepted, ``None`` not), and
        ``None`` for each key of a run not complete yet -- released again, never cancelled, and
        kept in :attr:`left`.  A run whose poll or result fetch fails is kept in :attr:`left`
        the same way (bh-8bqi9a): one failed read never drops a run a later re-observe can
        still ingest.  Nothing runs locally here."""
        out: dict[str, int | None] = {}
        self.observing = True
        try:
            for remote in self.remote:
                decided = self._poll(remote)
                if decided is None:
                    decided = self._keep(remote, "not complete yet")
                out.update(decided)
        finally:
            self.observing = False
        self.remote = []
        return out

    def _keep(self, remote: _Remote, why: str) -> dict[str, int | None]:
        """An adopted run :meth:`observe` cannot decide now: released again, never cancelled,
        and kept in :attr:`left` for a later re-observe; ``None`` for each of its keys."""
        why = f"run {remote.entry.ref.run_id} {why}; left for a later re-observe"
        self.router.ledger.release(remote.entry, why, "abandoned")
        self._leave(remote, why)
        self.io.warn(f"  ? {', '.join(remote.keys)}: {why}")
        return dict.fromkeys(remote.keys)

    # ---- fail-fast and close (step 7) ----------------------------------------------------

    def cancel(self, reason: str) -> None:
        """Fail-fast: cancel every open remote gate run of this gate (where the backend can)
        and release its ledger entry; the gate reads none of their results."""
        for remote in self.remote:
            cancel = self._cancel_one(remote)
            self.router.ledger.release(remote.entry, reason, cancel)
        if self.remote:
            self.io.warn(
                f"  · {len(self.remote)} remote gate run(s) stopped: {reason} (results ignored)"
            )
        self.remote = []

    def close(self) -> None:
        """Release what the gate does not wait on: every shadow (a later reclaim pass ingests
        it once terminal) and, after an error, any remote gate run still open; then the identity
        locks the gate holds."""
        try:
            for entry in self.shadows:
                self.router.ledger.release(entry, "advisory shadow: the gate does not wait on it")
            self.shadows = []
            if self.remote:
                self.cancel("the gate ended before its remote runs")
        finally:
            if self.identities is not None:
                held, self.identities = self.identities, None
                held.close()


#: The checks a decided red's report may fail (Amendment RR, item 2): only the outcome's.
_RED_CHECKS = frozenset({"green", "shard-verdicts"})


def _report_problem(report: object, key: str, ref: RunRef, verdicts: tuple) -> str | None:
    """Item 2 of a decided red: why the trust report fails on more than the outcome, or
    ``None``.  Every expected return-time check must hold except ``green`` and
    ``shard-verdicts``, and the latter only because the fetched shards aggregate to ``red``."""
    if report is None:
        return "the entry's trust mode is off: nothing was evaluated"
    for check_name in report.expected_names:  # type: ignore[attr-defined]
        check = report.check(check_name)  # type: ignore[attr-defined]
        if check is None:
            return f"check {check_name} was not evaluated"
        if not check.ok and check_name not in _RED_CHECKS:
            return f"condition {check.condition} ({check_name}): {check.detail}"
    verified = report.verified  # type: ignore[attr-defined]
    if verified is None:
        return "the attestation was not verified"
    try:
        count = verified.attestation["shards"]["count"]
    except (KeyError, TypeError):
        return "the attestation is malformed"
    mine = [verdict for verdict in verdicts if verdict.shard.key == key]
    if not mine:
        return "no shard verdict of the key was fetched"
    if any(verdict.shard.count != count for verdict in mine):
        return f"a fetched shard was planned for another count than {count}"
    if aggregate_key(ref, KeyRequest(key, count), mine).outcome != "red":
        return "the fetched shards do not aggregate to red"
    return None


def _route_one(job: RouteJob, router: ValidationRouter, obs: Observation) -> Route | NoRoute:
    return route(job, router.table, obs, router.trust, router.durations)


def _refusals(port: RemoteBackend, ref: RunRef, key: str) -> tuple[str, ...]:
    """Why ``port``'s last fetch of ``ref`` refused ``key``'s verdicts, where it can say (the
    routed gh-actions backend): an identity refusal leaves only a missing shard otherwise."""
    refusals = getattr(port, "refusals", None)
    return tuple(refusals(ref, key)) if callable(refusals) else ()


def _cancel_ref(port: RemoteBackend, ref: RunRef) -> CancelState:
    """Ask ``port`` to stop ``ref``'s run: what the ledger records about it."""
    try:
        port.cancel(ref)
        return "cancelled"
    except RemoteCancelUnsupported:
        return "abandoned"
    except RemoteBackendError:
        return "none"


def _push(port: RemoteBackend, request: RemoteRequest, purpose: str) -> RunRef:
    """Push ``request`` for ``purpose``: a gate through ``submit``, a shadow through the
    backend's ``submit_shadow`` (its own ref namespace).  A backend without one gets no shadow:
    sharing the gate's ref would let either overwrite the other (bh-gbbdbz)."""
    if purpose == "gate":
        return port.submit(request)
    submit_shadow = getattr(port, "submit_shadow", None)
    if not callable(submit_shadow):
        raise RemoteBackendError("this backend cannot push a shadow apart from a gate request")
    return submit_shadow(request)


def _delete_ref(port: RemoteBackend, ref: RunRef) -> None:
    """Delete a pre-execution request's validate ref where the backend can (best effort)."""
    delete = getattr(port, "delete", None)
    if not callable(delete):
        return
    try:
        delete(ref)
    except RemoteBackendError:
        pass
