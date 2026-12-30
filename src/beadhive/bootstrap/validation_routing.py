"""The routing executor's edge: build a gate's router from config, and the orphan/ingest pass.

``modules.work.application.validation_router.ValidationRouter`` is the executor; it reads
nothing itself.  This module is where it meets the world (routing ADR D1-D9, bh-71xzhx):

* **Off is off.**  :func:`gate_router` answers ``None`` -- having built nothing, opened no
  ledger and sent nothing -- unless the hive's EFFECTIVE ``work.validation_routing`` (its own
  section merged over the global one, then this host's one-way ``enabled: false``) is enabled.
* **Refused at use, never guessed.**  An enabled section that does not validate, whose
  ``problems()`` are not empty, or whose static route check fails (routing ADR D4) is a
  :class:`RoutingRefused`: the gate exits 2 before any key runs, printing every reason.
* **The trust seam** is the hive's ``ConfiguredTrustPolicy``
  (:func:`~.attested_validation.trust_policy_for_hive`), one per gate, recording into the
  hive's attested store: an accepted remote key persists there and nowhere else.
* **The route ledger** is ``<git-private>/validation/routes``.  Every gate starts with an
  orphan pass (:func:`reclaim_routes`): a released or orphaned request whose run is terminal is
  fetched and its verdicts stored as ADVISORY records (``ingest_advisory`` with the entry's
  name); for a ``shadow`` request whose entry's trust mode is ``shadow`` or ``accept`` the seam
  also evaluates every check and writes a trust report (never an attested record: a shadow
  never counts).  That is the evidence the shadow agreement report (bh-dc5ova) reads.  A
  ``finish-exact`` shadow request (trust ADR Amendment S1B) goes through the seam's shadow
  evaluation instead: F1 against the entry's own M, P and C with purpose ``shadow``, the TTL as
  of the run's completion and the ingest lag recorded.  A ``release-exact`` shadow request
  (Amendment RX) takes the same path, with R1 against the entry's own R and release label.
* **Backends** are built per remote entry by :data:`backend_for` (tests swap it for
  ``FakeRemoteBackend``); health is each backend's local ``probe()``.
* **Shardability is the candidate's recipe** (bh-ep351k): every key an enabled entry shards is
  checked by :func:`recipe_shardability` -- the candidate tree's ``justfile``, expanded with the
  shard runner's rule -- and a key it cannot shard is refused before any key runs.

Legacy modules are never imported here: ``selective_validation`` passes what it owns (the
hive's trust settings, the advisory store, the catalog, the duration history).
"""

from __future__ import annotations

import contextlib
import copy
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

from ..modules.config.application import validation_routing as routing_config
from ..modules.config.application.resolution import deep_merge
from ..modules.config.contracts import GhActionsRoutingBackend, ValidationRoutingConfig
from ..modules.work.application.advisory_lane import prune_if_due
from ..modules.work.application.attested_store import AttestedStore
from ..modules.work.application.remote_backend_gh import SeedPins
from ..modules.work.application.remote_backend_routed import (
    EntryPushConfig,
    budget_left,
    routed_gh_backend,
)
from ..modules.work.application.route_ledger import (
    IngestDeferred,
    LedgerEntry,
    Reclaimed,
    RouteLedger,
    attest_checked,
    producer_problem,
)
from ..modules.work.application.trust_policy import EXACT_COLUMNS, ConfiguredTrustPolicy
from ..modules.work.application.validation_router import (
    Candidate,
    GateKey,
    Pacing,
    RouterIO,
    ValidationRouter,
    finish_exact_pending,
)
from ..modules.work.application.validation_routing import (
    Durations,
    RecipeUnavailable,
    aggregate_key,
    shard_problems,
    shardable_keys,
    sharded_keys,
)
from ..modules.work.contracts.remote_backend import KeyRequest, RemoteBackend, RemoteVerdict
from ..modules.work.contracts.trust_seam import (
    COLUMNS,
    Accepted,
    FinishCandidate,
    RemoteResult,
)
from ..modules.work.domain.landing_boundary import landing_boundary
from ..modules.work.domain.remote_attestation import command_hash
from .attested_validation import HiveTrustSettings, trust_policy_for_hive

__all__ = [
    "ROUTES_DIR",
    "Candidate",
    "GateKey",
    "RoutingRefused",
    "backend_for",
    "cancel_predicted",
    "configured_shard_problems",
    "finish_in_flight",
    "gate_router",
    "nested_request",
    "predicted_runs",
    "recipe_shardability",
    "reclaim_routes",
    "routing_table",
    "unnamed_bead_health",
]

#: The route ledger's directory under the hive's ``<git-private>/validation``.
ROUTES_DIR = "routes"
_DOWNLOADS_DIR = "route-downloads"
#: Per-entry prune stamps live under ``<validation>/route-prune/<entry name>/``.
_PRUNE_DIR = "route-prune"
_DAY = 86400.0

#: The executor's clock and sleeper when the caller passes none (looked up at call time, so a
#: test can replace them; the gate's poll loop never sleeps on the wall clock in a test).
monotonic_clock: Callable[[], float] = time.monotonic
pause: Callable[[float], None] = time.sleep

#: ``backend_for(entry, repo=, workdir=, integration_branch=)``: the one construction seam of a
#: remote entry's backend (tests replace it with a ``FakeRemoteBackend`` factory).
backend_for: Callable[..., RemoteBackend] = routed_gh_backend

#: ``store_advisory(verdict, junit_paths, backend_name)``: ``validation_records.ingest_advisory``
#: bound to the hive (``selective_validation`` passes it; this module imports no legacy code).
AdvisoryStore = Callable[[dict, list, str], object]


def nested_request(environ: Mapping[str, str] | None = None) -> bool:
    """Is this gate a nested request served from its parent's broker grant (routing ADR D2)?

    Such a request is never routed.  The broker's lease variable is looked up here, at the
    composition edge, so ``selective_validation`` names no broker package (bh-6l46wa.6)."""
    from beadhive_validation_broker import LEASE_ENV

    return bool((os.environ if environ is None else environ).get(LEASE_ENV))


@dataclass(frozen=True)
class RoutingRefused:
    """The gate's routing configuration is refused at use (exit 2, before any key runs)."""

    problems: tuple[str, ...]


def routing_table(
    cfg: Mapping | None, entry: Mapping | None, *, host_work: Mapping | None = None
) -> ValidationRoutingConfig:
    """The hive's effective ``work.validation_routing``; raises ``ValueError`` (pydantic's
    ``ValidationError``) when it does not validate."""
    return routing_config.effective_routing(_work(cfg), _work(entry) or None, host_work=host_work)


def _work(document) -> Mapping:
    work = document.get("work") if isinstance(document, Mapping) else None
    return work if isinstance(work, Mapping) else {}


def _remote_entries(table: ValidationRoutingConfig) -> list[GhActionsRoutingBackend]:
    return [b for b in table.enabled_backends() if isinstance(b, GhActionsRoutingBackend)]


def _backends(
    table: ValidationRoutingConfig, settings: HiveTrustSettings, root: Path
) -> tuple[dict[str, RemoteBackend], dict[str, str | None]]:
    backends: dict[str, RemoteBackend] = {}
    health: dict[str, str | None] = {}
    for backend in _remote_entries(table):
        try:
            port = backend_for(
                backend,
                repo=settings.repo,
                workdir=root / _DOWNLOADS_DIR,
                integration_branch=settings.integration_branch,
            )
        except (ValueError, OSError) as exc:
            health[backend.name] = f"backend unavailable: {type(exc).__name__}"
            continue
        backends[backend.name] = port
        probe = getattr(port, "probe", None)
        try:
            health[backend.name] = probe() if callable(probe) else None
        except Exception as exc:  # noqa: BLE001 -- a probe that raises is unhealthy
            health[backend.name] = f"health probe failed: {type(exc).__name__}"
    return backends, health


def _signs(policy: ConfiguredTrustPolicy) -> Callable[[str], bool]:
    """Whether a request on entry ``name`` asks the workflow to sign: its trust mode is
    ``shadow`` or ``accept`` (trust ADR section 8, "sign only what may be consumed")."""

    def signs(name: str) -> bool:
        rule = policy.trust.get(name)
        return not policy.problems and rule is not None and rule.mode in ("shadow", "accept")

    return signs


def _seed(policy: ConfiguredTrustPolicy) -> Callable[[str], SeedPins | None]:
    """The seed pins a dispatch on entry ``name`` sends (trust ADR Amendment LC): its
    ``pins.seed_identity`` and ``pins.trusted_root_sha256`` when it pins both and the trust
    section has no problem; ``None`` otherwise, so the workflow's legs run cold (LC.5)."""

    def seed(name: str) -> SeedPins | None:
        rule = policy.trust.get(name)
        if policy.problems or rule is None:
            return None
        pins = rule.pins
        if not pins.seed_identity or not pins.trusted_root_sha256:
            return None
        return SeedPins(pins.seed_identity, pins.trusted_root_sha256)

    return seed


def _max_age(table: ValidationRoutingConfig) -> float:
    days = [b.prune_after_days for b in _remote_entries(table)]
    return (max(days) if days else 7) * _DAY


def _ingest(
    policy: ConfiguredTrustPolicy,
    store: AttestedStore,
    store_advisory: AdvisoryStore,
    catalog: Mapping[str, str],
    backends: Mapping[str, RemoteBackend],
    echo: Callable[[str], None],
    ledger: RouteLedger,
    table: ValidationRoutingConfig,
) -> Callable[[LedgerEntry, list[RemoteVerdict]], None]:
    """The reclaim pass's ``ingest``: advisory records, then a shadow's trust reports, or the
    acceptance of a request sent ahead (Amendment PE.4)."""

    def ingest(entry: LedgerEntry, verdicts: list[RemoteVerdict]) -> None:
        stored = 0
        for verdict in verdicts:
            try:
                store_advisory(dict(verdict.verdict), list(verdict.junit_paths), entry.name)
                stored += 1
            except Exception as exc:  # noqa: BLE001 -- one bad verdict never hides the rest
                echo(f"  · {entry.name}: advisory verdict not stored: {type(exc).__name__}")
        reports = _shadow_reports(policy, store, catalog, backends, entry, verdicts, echo)
        if entry.predicted:
            _attest_ahead(policy, ledger, table, catalog, backends, entry, verdicts, echo)
        echo(
            f"  · {entry.purpose} results of {', '.join(entry.keys)} from {entry.name} "
            f"(run {entry.ref.run_id}) ingested: {stored} advisory record(s), "
            f"{reports} trust report(s)"
        )

    return ingest


def _attest_ahead(
    policy: ConfiguredTrustPolicy,
    ledger: RouteLedger,
    table: ValidationRoutingConfig,
    catalog: Mapping[str, str],
    backends: Mapping[str, RemoteBackend],
    entry: LedgerEntry,
    verdicts: list[RemoteVerdict],
    echo: Callable[[str], None],
) -> None:
    """A run nobody waited for, sent for a predicted merge tree: each key goes through the seam
    at ``finish`` as the merge's own gate would take it, so an accepted one is kept in the
    attested store under the run's tree, and a red one as a report that bars it.  As the
    watched path, a key whose shards do not aggregate (another count than asked for) is not
    offered to the seam, and the circuit breaker is told the run's worst outcome.  The run's
    validate ref is deleted.  A key whose signed material cannot be read now (a failed
    download) raises :class:`IngestDeferred` once every key was tried: nothing is closed,
    counted or deleted until a later pass reads them all."""
    routed = policy.routed.get(entry.name)
    port = backends.get(entry.name)
    if routed is None or port is None or entry.boundary != "finish":
        return
    lands = copy.copy(policy)
    lands.lands_one_bead = True
    fetch = getattr(port, "signed_material", None)
    shards = dict(entry.shards)
    outcomes: list[str] = []
    unread: list[str] = []
    for key in entry.keys:
        command = catalog.get(key)
        if command is None or key not in shards:
            continue
        aggregate = aggregate_key(entry.ref, KeyRequest(key, shards[key]), verdicts)
        if aggregate.outcome == "unknown":
            outcomes.append("unknown")
            echo(f"  · {key} of a run sent ahead: no whole result ({aggregate.reasons[0]})"[:300])
            continue
        try:
            attestation, bundle = fetch(entry.ref, key) if callable(fetch) else (None, None)
            result = RemoteResult(
                ref=entry.ref,
                verdicts=tuple(verdicts),
                attestation=attestation,
                bundle=bundle if attestation is not None else None,
                corr=entry.corr,
            )
            decision = attest_checked(
                ledger,
                lands,
                routed,
                key,
                "finish",
                entry.ref.tree,
                command_hash(command),
                result,
            )
        except Exception as exc:  # noqa: BLE001 -- unattested is the safe answer
            unread.append(f"{key}: {type(exc).__name__}")
            echo(f"  · {key} of a run sent ahead: not attested yet ({type(exc).__name__})"[:300])
            continue
        accepted = isinstance(decision, Accepted)
        outcomes.append("red" if aggregate.outcome == "red" else "ok" if accepted else "advisory")
        verdict = "accepted" if accepted else "not accepted"
        echo(f"  · {key} of a run sent ahead on {entry.name}: {verdict}")
    if unread:
        raise IngestDeferred(", ".join(unread))
    worst = next((o for o in ("ok", "red", "advisory") if o in outcomes), "unknown")
    # A run we cancelled says nothing about the backend unless it had already answered.
    if worst != "unknown" or entry.cancel != "cancelled":
        ledger.record_outcome(entry.name, worst, table)  # type: ignore[arg-type]
    delete = getattr(port, "delete", None)
    if callable(delete):
        with contextlib.suppress(Exception):  # the entry's prune removes it later
            delete(entry.ref)


def _store_shards(
    store_advisory: AdvisoryStore, warn: Callable[[str], None]
) -> Callable[[str, Sequence[RemoteVerdict]], None]:
    """``RouterIO.store_shards``: a decided red's shard verdicts into the advisory store under
    ``fail`` (trust ADR Amendment RR, delta 3), as reclaim's ingest stores a shadow's."""

    def store(name: str, verdicts: Sequence[RemoteVerdict]) -> None:
        for verdict in verdicts:
            try:
                store_advisory(dict(verdict.verdict), list(verdict.junit_paths), name)
            except Exception as exc:  # noqa: BLE001 -- one bad verdict never hides the rest
                warn(f"  · {name}: advisory verdict not stored: {type(exc).__name__}")

    return store


def _shadow_reports(
    policy: ConfiguredTrustPolicy,
    store: AttestedStore,
    catalog: Mapping[str, str],
    backends: Mapping[str, RemoteBackend],
    entry: LedgerEntry,
    verdicts: list[RemoteVerdict],
    echo: Callable[[str], None],
) -> int:
    """For a ``shadow`` request: the seam's every-check report per key, written to the trust
    reports (``evaluate``, never ``attest``: a shadow is never an attested record)."""
    routed = policy.routed.get(entry.name)
    if entry.purpose != "shadow" or routed is None or entry.boundary not in COLUMNS:
        return 0
    port = backends.get(entry.name)
    fetch = getattr(port, "signed_material", None)
    written = 0
    for key in entry.keys:
        command = catalog.get(key)
        if command is None:
            continue  # the key left the local catalog: there is no local cmd_hash to bind
        attestation, bundle = None, None
        if callable(fetch):
            try:
                attestation, bundle = fetch(entry.ref, key)
            except Exception:  # noqa: BLE001 -- an unreadable artifact is an unsigned result
                attestation, bundle = None, None
        problem = producer_problem(entry, attestation)
        if problem is not None:
            echo(f"  · shadow {key} on {entry.name}: identity refused: {problem}")
            continue
        # Both exact columns keep the ledger facts their candidate check reads: a release-exact
        # shadow run (Amendment RX) is evaluated against its own R, as a finish-exact one is.
        exact = entry.boundary in EXACT_COLUMNS
        result = RemoteResult(
            ref=entry.ref,
            verdicts=tuple(verdicts),
            attestation=attestation,
            bundle=bundle if attestation is not None else None,
            corr=entry.corr,
            ledger=entry.facts if exact else None,
        )
        try:
            args = (routed, key, entry.boundary, entry.ref.tree, command_hash(command), result)
            report = (
                policy.shadow_evaluate(*args, purpose="shadow") if exact else policy.evaluate(*args)
            )
            if report is not None:
                store.write_report(report)
                written += 1
        except (OSError, ValueError, TypeError) as exc:
            echo(f"  · shadow {key} on {entry.name}: trust report not written: {exc}"[:300])
    return written


def _ledger_parts(
    cfg,
    entry,
    settings: HiveTrustSettings,
    table: ValidationRoutingConfig,
    *,
    now: Callable[[], float] | None = None,
    lands_bead: bool = False,
):
    root = settings.validation_root
    assert root is not None
    ledger = RouteLedger(root / ROUTES_DIR, **({"now": now} if now is not None else {}))
    policy = trust_policy_for_hive(cfg, entry, settings, lands_bead=lands_bead)
    backends, health = _backends(table, settings, root)
    return ledger, policy, backends, health


def reclaim_routes(
    cfg,
    entry,
    settings: HiveTrustSettings,
    *,
    store_advisory: AdvisoryStore,
    catalog: Mapping[str, str],
    echo: Callable[[str], None],
    host_work: Mapping | None = None,
) -> list[Reclaimed]:
    """One orphan/ingest pass over the hive's route ledger (no gate needed); ``[]`` when
    routing is off, invalid, or the hive has no validation root.  Never raises."""
    try:
        table = routing_table(cfg, entry, host_work=host_work)
        if not table.enabled or settings.validation_root is None:
            return []
        ledger, policy, backends, _health = _ledger_parts(cfg, entry, settings, table)
        return _reclaim(ledger, policy, settings, table, backends, store_advisory, catalog, echo)
    except Exception as exc:  # noqa: BLE001 -- the pass is advisory housekeeping
        echo(f"  · route ledger pass skipped: {type(exc).__name__}: {exc}"[:300])
        return []


def _reclaim(ledger, policy, settings, table, backends, store_advisory, catalog, echo):
    assert settings.validation_root is not None
    store = AttestedStore(settings.validation_root)
    ingest = _ingest(policy, store, store_advisory, catalog, backends, echo, ledger, table)
    return ledger.reclaim(backends, ingest, max_age_s=_max_age(table))


def predicted_runs(cfg, entry, settings: HiveTrustSettings, bead: str, *, host_work=None) -> list:
    """The requests sent ahead for ``bead`` still in the hive's route ledger."""
    root = settings.validation_root
    return [] if root is None else RouteLedger(root / ROUTES_DIR).predicted(bead)


def cancel_predicted(
    cfg,
    entry,
    settings: HiveTrustSettings,
    bead: str,
    *,
    keep_tree: str = "",
    host_work: Mapping | None = None,
) -> int:
    """Cancel ``bead``'s requests sent ahead (but those of ``keep_tree``); how many stopped."""
    if not predicted_runs(cfg, entry, settings, bead):
        return 0
    table = routing_table(cfg, entry, host_work=host_work)
    ledger, _policy, backends, _health = _ledger_parts(cfg, entry, settings, table)
    return ledger.drop_predicted(bead, backends, keep_tree=keep_tree)


def gate_router(
    cfg,
    entry,
    *,
    phase: str,
    target_ref: str | None,
    settings: Callable[[], HiveTrustSettings],
    keys: Sequence[GateKey],
    catalog: Mapping[str, str],
    store_advisory: AdvisoryStore,
    durations: Durations,
    echo: Callable[[str], None],
    warn: Callable[[str], None],
    host_work: Mapping | None = None,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
    pacing: Pacing | None = None,
    ledger_now: Callable[[], float] | None = None,
    candidate: FinishCandidate | None = None,
    hold_identity: Callable[[str, str], AbstractContextManager[object]] | None = None,
    recipe_shardability: Callable[[Collection[str]], frozenset[str]] | None = None,
    release_commit: str | None = None,
    admit_release: Callable[[str | None], object] | None = None,
    lands_bead: bool = False,
) -> ValidationRouter | RoutingRefused | None:
    """This gate's router, a refusal, or ``None`` (routing off: nothing built, nothing read
    beyond the routing section).  ``keys`` are the keys the gate may run (for the static
    check); ``catalog`` maps every active key to its command.  ``candidate`` is a top-level
    finish's M, P and C (trust ADR Amendment S1B): it sets the gate's column
    (``landing_boundary``'s rows 1a and 1b); ``None`` is every other gate, unchanged.
    ``release_commit`` is a release run's R (trust ADR Amendment RX): with phase ``release``
    onto the integration branch it sets the column ``release-exact`` (row 1c).  A gate has one
    candidate: passing both is refused.
    ``hold_identity(tree, cmd_hash)`` is the admission port's remote placement for this hive
    (routing ADR item 8), passed by ``selective_validation`` since this module imports no root
    code.  ``recipe_shardability(keys)`` answers which of the keys the enabled entries shard the
    candidate's recipes can shard (:func:`recipe_shardability`); without it no sharded key is
    shardable, so a ``shards`` entry above 1 is refused (fail closed).
    ``admit_release(commit)`` is this frame's release-lane admission (bh-7yqvzp), passed by
    ``selective_validation``; ``None`` admits every dispatch at once.
    ``lands_bead`` marks the merge of one bead (trust ADR Amendment PE.4), the only gate whose
    keys may go remote at ``finish``."""
    try:
        table = routing_table(cfg, entry, host_work=host_work)
    except ValueError:
        return RoutingRefused(
            ("work.validation_routing does not validate (see bh config validate)",)
        )
    if not table.enabled:
        return None
    if candidate is not None and release_commit is not None:
        return RoutingRefused(("a gate has one candidate: a finish's M or a release's R",))
    remote = deep_merge(
        dict(_work(cfg).get(routing_config.REMOTE_KEY) or {}),
        dict(_work(entry).get(routing_config.REMOTE_KEY) or {}),
    )
    problems = table.problems(
        validation_remote_enabled=remote.get("enabled") is True,
        catalog=list(catalog),
        integration_branch=routing_config.integration_branch_of(_work(cfg), _work(entry)),
    )
    if problems:
        return RoutingRefused(tuple(problems))
    hive = settings()
    if hive.validation_root is None:
        warn("  ! validation routing: this hive has no git-private directory; running unrouted")
        return None
    ledger, policy, backends, health = _ledger_parts(
        cfg, entry, hive, table, now=ledger_now, lands_bead=lands_bead
    )
    io = RouterIO(
        backends=backends,
        clock=clock or monotonic_clock,
        sleep=sleep or pause,
        echo=echo,
        warn=warn,
        health=health,
        signs=_signs(policy),
        seed=_seed(policy),
        pacing=pacing or Pacing(),
        record_report=AttestedStore(hive.validation_root).write_report,
        store_shards=_store_shards(store_advisory, warn),
        **({"hold_identity": hold_identity} if hold_identity is not None else {}),
        **({"admit_release": admit_release} if admit_release is not None else {}),
    )
    boundary = landing_boundary(
        phase,
        target_ref,
        hive.integration_branch,
        candidate=candidate.merge if candidate is not None else release_commit,
    )
    sharded = sharded_keys(table)
    shardable = recipe_shardability(sharded) if sharded and recipe_shardability else frozenset()
    router = ValidationRouter(
        table,
        policy,
        ledger,
        io,
        boundary=boundary,
        durations=durations,
        shardable=shardable,
    )
    refused = router.static_problems(phase, keys, integration_branch=hive.integration_branch)
    if refused:
        return RoutingRefused(tuple(refused))
    # A send-ahead's short time budget is for its send: a pass cut off by it would close
    # entries and delete refs on a call that never ran, so a gate that waits does them.
    if budget_left() is None:
        _reclaim(ledger, policy, hive, table, backends, store_advisory, catalog, echo)
        _prune_entries(table, backends, hive.validation_root, echo, warn)
    return router


def finish_in_flight(
    cfg,
    entry,
    epic: str,
    settings: Callable[[], HiveTrustSettings],
    *,
    host_work: Mapping | None = None,
) -> bool:
    """Whether a ``finish-exact`` request for ``epic`` is still in the route ledger under the
    shadow-suppression rule's scope (Amendment S1B, 1b.3 step 3): a second finish of the same
    epic then builds no candidate.  ``False`` when routing is off or the hive has no validation
    root (no ledger entry can exist).  Raises on an unreadable input: the caller fails closed."""
    table = routing_table(cfg, entry, host_work=host_work)
    if not table.enabled:
        return False
    hive = settings()
    if hive.validation_root is None:
        return False
    ledger = RouteLedger(hive.validation_root / ROUTES_DIR)
    policy = trust_policy_for_hive(cfg, entry, hive, record=False)
    return finish_exact_pending(ledger, policy, table, epic)


#: Bound on one ``just --dry-run`` (a listing, never a run of the recipe).
_DRY_RUN_TIMEOUT_S = 60


def recipe_shardability(repo: str, rev: str) -> Callable[[Collection[str]], frozenset[str]]:
    """Which keys the shard runner can shard at ``rev``: :func:`shardable_keys` over the
    ``justfile`` of that commit (``git show <rev>:justfile``), dry-run in a scratch directory.

    The candidate's tree, not the working directory's: the remote runner expands the
    candidate's ``attest-<key>``.  A dry run only lists commands, so a copy of the justfile
    is enough; nothing starts in the checkout.  No justfile, or a dry run that fails, makes the
    key not shardable (fail closed)."""

    def answer(keys: Collection[str]) -> frozenset[str]:
        text = _justfile_at(repo, rev)
        return frozenset() if text is None else _shardable_in(text, keys)

    return answer


def configured_shard_problems(
    cfg: Mapping | None, entry: Mapping | None, repo: str, *, host_work: Mapping | None = None
) -> list[str] | None:
    """The shard refusals every gate of the hive would print (bh-ep351k), checked before any
    gate runs: :func:`~.validation_routing.shard_problems` over the hive's effective routing,
    with the keys it shards judged by :func:`recipe_shardability`'s rule against the
    ``justfile`` at the tip of the hive's ``integration_branch`` in ``repo`` (the tree every
    candidate forks from).

    ``[]`` when routing is off or does not validate (schema validation reports that), or no
    enabled entry shards a key.  ``None`` when the check cannot run on this host -- no
    ``just`` on ``PATH``, or no readable justfile at that branch in ``repo`` -- because a
    missing checkout is not a configuration error; the gate still refuses at use."""
    try:
        table = routing_table(cfg, entry, host_work=host_work)
    except ValueError:
        return []
    sharded = sharded_keys(table) if table.enabled else frozenset()
    if not sharded:
        return []
    if shutil.which("just") is None:
        return None
    branch = routing_config.integration_branch_of(_work(cfg), _work(entry) or None)
    text = _justfile_at(repo, branch)
    if text is None:
        return None
    return shard_problems(table, _shardable_in(text, sharded))


def _justfile_at(repo: str, rev: str) -> str | None:
    """``git show <rev>:justfile`` in ``repo``, or ``None`` when it cannot be read."""
    try:
        shown = subprocess.run(  # noqa: S603
            ["git", "-C", repo, "show", f"{rev}:justfile"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            timeout=_DRY_RUN_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return shown.stdout if shown.returncode == 0 else None


def _shardable_in(text: str, keys: Collection[str]) -> frozenset[str]:
    """:func:`shardable_keys` over a justfile's ``text``, dry-run from a scratch copy."""
    with tempfile.TemporaryDirectory(prefix="bh-shardable-") as scratch:
        justfile = Path(scratch) / "justfile"
        justfile.write_text(text, encoding="utf-8")
        return shardable_keys(keys, lambda recipe: _just_dry_run(justfile, recipe))


def _just_dry_run(justfile: Path, recipe: str) -> str:
    """``just --dry-run recipe``'s listing (just prints it on stderr), or RecipeUnavailable."""
    try:
        done = subprocess.run(  # noqa: S603
            ["just", "--justfile", str(justfile), "--dry-run", recipe],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            cwd=justfile.parent,
            timeout=_DRY_RUN_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RecipeUnavailable(f"just --dry-run {recipe}: {type(exc).__name__}") from exc
    if done.returncode != 0:
        raise RecipeUnavailable(f"just --dry-run {recipe} exited {done.returncode}")
    return done.stderr


def _prune_entries(table, backends, root: Path, echo, warn) -> None:
    """Prune each remote entry's expired validate refs, at most once per its
    ``prune_interval_hours`` (the advisory lane's stamp mechanism, one stamp per entry).  Never
    raises: a failure is a warning, and the gate carries on."""
    for entry in _remote_entries(table):
        port = backends.get(entry.name)
        if port is None:
            continue
        try:
            result = prune_if_due(
                EntryPushConfig(entry),  # type: ignore[arg-type]
                runs_dir=root / _PRUNE_DIR / entry.name,
                backend=lambda port=port: port,
            )
        except Exception as exc:  # noqa: BLE001 -- pruning is housekeeping
            warn(f"  ! validation routing: could not prune {entry.name}: {type(exc).__name__}")
            continue
        for line in result.lines:
            echo(line)
        for line in result.warnings:
            warn(line)


def unnamed_bead_health(router: ValidationRouter, reason: str) -> None:
    """Mark every remote entry unhealthy for this gate (no bead can name its request)."""
    router.io.health = {
        **router.io.health,
        **{b.name: reason for b in router.table.enabled_backends() if b.is_remote},
    }
