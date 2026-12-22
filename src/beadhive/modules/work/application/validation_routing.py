"""The pure validation router (routing ADR D4-D6 and D8): route, static_problems, aggregate_key.

``route`` picks, for ONE key of a gate, the first enabled routing entry (priority order) that
may take it as a ``gate`` job or a ``shadow`` job; ``static_problems`` is the config-load, doctor
and pre-gate check that every gated key has a ``local`` (or otherwise counting) entry at every
column its phase can reach; ``aggregate_key`` turns the verdicts one remote run returned for one
key into one outcome (``pass`` | ``red`` | ``unknown``) -- necessary for a green, never
sufficient: the trust seam decides at return time (D4).

Everything here is a pure function of its arguments: no clock, no file, no git, no network, no
environment.  The caller (the executor and route ledger, bead bh-b311ps) observes the world and
passes snapshots in: :class:`Observation` (health, in-flight counts), :class:`Durations`, the
``TrustPolicy`` of the seam, and the catalog facts (:func:`is_shardable`).

Placement: the routing ADR names ``domain/validation_routing.py``, but the router imports the
config module's public routing models and the work trust-seam contract, and the import-boundary
check forbids a domain module from importing either.  An ``application`` module may import both,
so the pure router lives here; the pure column rule it calls stays in
``domain/landing_boundary``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from beadhive.modules.config.contracts import (
    GhActionsRoutingBackend,
    LocalRoutingBackend,
    ValidationRoutingConfig,
)

from ..contracts.remote_backend import RemoteVerdict, RunRef, verdict_identity_problem
from ..contracts.trust_seam import BackendEntry, Column, TrustPolicy
from ..domain.advisory_verdict import AdvisoryInputError, counts_problem, parse_advisory_verdict
from ..domain.landing_boundary import landing_boundary
from ..domain.remote_validation import KeyRequest

__all__ = [
    "AT_CAPACITY",
    "PYTEST_LINE_MARKER",
    "Durations",
    "KeyAggregate",
    "NoRoute",
    "Observation",
    "RecipeUnavailable",
    "Route",
    "RouteJob",
    "Skipped",
    "aggregate_key",
    "entry_for",
    "expand_recipe",
    "first_eligible",
    "is_shardable",
    "jobs_for",
    "reachable_columns",
    "route",
    "shard_problems",
    "shardable_keys",
    "sharded_keys",
    "static_problems",
]

Purpose = Literal["gate", "shadow"]
RoutingEntry = LocalRoutingBackend | GhActionsRoutingBackend

#: A key is shardable on a remote only if its recipe has exactly one line with this marker (the
#: landed shard plugin's precondition, ``scripts/validate_runner.py``; routing ADR D2, D8).
PYTEST_LINE_MARKER = "scripts/pytest_with_report.py"


#: The recipe the runner shards for a key: ``scripts/validate_runner.py`` runs ``attest-<key>``.
ATTEST_RECIPE_PREFIX = "attest-"
#: A bare ``just <recipe>`` line, which the runner expands in place (``validate_runner._JUST_CALL``,
#: the same pattern: a line it would not expand is a command line here too).
_JUST_CALL = re.compile(r"^just ([A-Za-z0-9_-]+)$")
#: Deeper than any real recipe chain; a cycle stops here instead of recursing forever.
_MAX_EXPANSION_DEPTH = 32


class RecipeUnavailable(Exception):
    """A key's recipe cannot be expanded (the dry run failed, or the chain never ends).

    The key is then not shardable: the router never assumes a shard split it cannot see."""


def is_shardable(recipe_lines: Iterable[str]) -> bool:
    """Whether a key's expanded recipe has exactly one ``pytest_with_report.py`` line."""
    return sum(1 for line in recipe_lines if PYTEST_LINE_MARKER in line) == 1


def expand_recipe(recipe: str, dry_run: Callable[[str], str], *, _depth: int = 0) -> list[str]:
    """``recipe``'s command lines as the shard runner sees them (bh-ep351k).

    The rule is ``scripts/validate_runner.expand``'s, so routing and the runner agree on what a
    key runs: ``dry_run(recipe)`` is the recipe's ``just --dry-run`` listing (dependencies
    first); blank and ``#`` lines are dropped, and a bare ``just <recipe>`` line is replaced by
    that recipe's own expansion.  ``dry_run`` raising :class:`RecipeUnavailable` propagates.
    """
    if _depth > _MAX_EXPANSION_DEPTH:
        raise RecipeUnavailable(f"recipe chain deeper than {_MAX_EXPANSION_DEPTH} at {recipe!r}")
    lines: list[str] = []
    for raw in dry_run(recipe).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        call = _JUST_CALL.match(line)
        if call:
            lines.extend(expand_recipe(call.group(1), dry_run, _depth=_depth + 1))
        else:
            lines.append(line)
    return lines


def sharded_keys(table: ValidationRoutingConfig) -> frozenset[str]:
    """The keys some ENABLED gh-actions entry shards (``shards`` > 1): the only keys whose
    shardability the router ever consults."""
    return frozenset(
        key
        for entry in table.enabled_backends()
        if isinstance(entry, GhActionsRoutingBackend)
        for key, count in entry.shards.items()
        if count > 1
    )


def shardable_keys(keys: Iterable[str], dry_run: Callable[[str], str]) -> frozenset[str]:
    """Which of ``keys`` the shard runner can shard: ``attest-<key>`` expands
    (:func:`expand_recipe`) to exactly one ``pytest_with_report.py`` line (:func:`is_shardable`).

    Sharding appends the shard selection to that one line and changes nothing else, so the
    shards' union is the unsharded selection; with no line or several there is no sound split.
    A key whose recipe cannot be expanded is not shardable (fail closed).
    """
    found: set[str] = set()
    for key in keys:
        try:
            lines = expand_recipe(f"{ATTEST_RECIPE_PREFIX}{key}", dry_run)
        except RecipeUnavailable:
            continue
        if is_shardable(lines):
            found.add(key)
    return frozenset(found)


def entry_for(backend: RoutingEntry) -> BackendEntry:
    """What the router passes the trust seam for ``backend`` (routing ADR D10)."""
    return BackendEntry(name=backend.name, type=backend.type, dispatch_shape=backend.dispatch_shape)


def jobs_for(backend: RoutingEntry, key: str) -> int:
    """Jobs ``key`` charges ``backend``: ``shards + 1`` (the collect job) when sharded, else 1."""
    if isinstance(backend, GhActionsRoutingBackend):
        shards = backend.shard_count(key)
        return shards + 1 if shards > 1 else 1
    return 1


@dataclass(frozen=True)
class RouteJob:
    """One key to place.  ``boundary`` is :func:`landing_boundary`'s answer, never a phase.

    ``excluded`` is a set of entry names the key must not go to (the executor excludes every
    remote entry when it re-routes after a post-execution 75; local entries never enter it).
    ``cmd_hash`` is the key's command hash in the local catalog (the history lookup key);
    ``shardable`` is :func:`is_shardable` for the key's recipe.
    """

    key: str
    boundary: Column
    purpose: Purpose = "gate"
    cmd_hash: str | None = None
    excluded: frozenset[str] = frozenset()
    shardable: bool = True


@dataclass(frozen=True)
class Observation:
    """A snapshot of the world the router never reads itself (routing ADR D4's ``obs``).

    ``unhealthy`` maps an entry name to a value-free reason (absent means healthy).
    ``in_flight`` maps an entry name to its load: for a remote the jobs of open requests (shard
    and collect jobs, host-wide, from the route ledger); for a ``local`` entry the engine's
    queued count.  The host brake has no sensor in v1 (``accepts.host_brake`` is refused by the
    schema), so no brake reading is modelled.
    """

    unhealthy: Mapping[str, str] = field(default_factory=dict)
    in_flight: Mapping[str, int] = field(default_factory=dict)

    def charged(self, name: str, jobs: int) -> Observation:
        """This snapshot with ``jobs`` more charged to ``name`` (the executor routes a gate's
        keys one at a time and charges each decision, a shadow's too, before the next)."""
        load = dict(self.in_flight)
        load[name] = load.get(name, 0) + jobs
        return Observation(unhealthy=self.unhealthy, in_flight=load)


@dataclass(frozen=True)
class Durations:
    """Expected-wall sources (routing ADR D5): ``history`` maps ``cmd_hash`` to the median of
    the command's newest 20 real local runs; ``declared`` maps a key to its
    ``work.attest.keys[].resources.expected_s``.  Never the built-in seed table."""

    history: Mapping[str, float] = field(default_factory=dict)
    declared: Mapping[str, float] = field(default_factory=dict)

    def expected(self, job: RouteJob) -> float | None:
        if job.cmd_hash is not None and job.cmd_hash in self.history:
            return self.history[job.cmd_hash]
        return self.declared.get(job.key)


@dataclass(frozen=True)
class Skipped:
    """One entry the router passed over, and why (printed loud on a ``NoRoute``)."""

    name: str
    reason: str


@dataclass(frozen=True)
class Route:
    """The decision: ``backend`` takes the key with ``shards`` shards (1 = unsharded).

    ``shadow`` is, for a gate job under ``advisory_shadow``, the first healthy remote entry
    with capacity that the trust seam stopped (``would_route``): at most one per key.
    """

    backend: RoutingEntry
    shards: int
    shadow: RoutingEntry | None = None
    skipped: tuple[Skipped, ...] = ()

    @property
    def entry(self) -> BackendEntry:
        return entry_for(self.backend)

    def jobs(self, key: str) -> int:
        return jobs_for(self.backend, key)


@dataclass(frozen=True)
class NoRoute:
    """No entry can take the key: loud, with every entry and its reason (the key's result is
    75, routing ADR D7)."""

    skipped: tuple[Skipped, ...] = ()

    def explain(self) -> str:
        return "; ".join(f"{s.name}: {s.reason}" for s in self.skipped) or "no enabled entry"


def _static_skip(backend: RoutingEntry, job: RouteJob) -> str | None:
    if backend.name in job.excluded:
        return "excluded for this key"
    if not backend.accepts.admits(job.key):
        return "accepts.keys does not admit the key"
    if (
        isinstance(backend, GhActionsRoutingBackend)
        and backend.shard_count(job.key) > 1
        and not job.shardable
    ):
        return f"the key is not shardable (needs exactly one {PYTEST_LINE_MARKER} line)"
    return None


def _duration_skip(backend: RoutingEntry, expected: float | None) -> str | None:
    limit = backend.accepts.max_expected_s
    if limit is None:
        return None
    if expected is None:
        if backend.accepts.unknown_duration == "match":
            return None
        return "expected duration unknown (unknown_duration: skip)"
    if expected > limit:
        return f"expected wall {expected:g}s exceeds max_expected_s {limit:g}s"
    return None


#: How a capacity skip's reason starts (``at capacity N/M``), so a caller can tell it apart.
AT_CAPACITY = "at capacity"


def _at_capacity(backend: RoutingEntry, obs: Observation, key: str) -> str | None:
    """Why ``backend`` has no room for ``key`` -- ``at capacity N/M``, its in-flight load N of
    its limit M (plus the jobs the key needs, for a remote) -- or ``None`` when it has room."""
    load = obs.in_flight.get(backend.name, 0)
    if isinstance(backend, GhActionsRoutingBackend):
        need = jobs_for(backend, key)
        if load + need > backend.max_parallel:
            return f"{AT_CAPACITY} {load}/{backend.max_parallel} (the key needs {need})"
        return None
    if backend.max_queued is not None and load >= backend.max_queued:
        return f"{AT_CAPACITY} {load}/{backend.max_queued}"
    return None


def first_eligible(
    job: RouteJob, table: ValidationRoutingConfig, durations: Durations
) -> tuple[RoutingEntry | None, tuple[Skipped, ...]]:
    """The entry :func:`route` would try first for ``job`` on static facts alone: the first
    enabled entry, in priority order, that neither the static checks nor the expected-duration
    limit skip, with every entry skipped before it (``None`` when every entry is).  Health,
    capacity and trust are runtime facts it does not read.  Pure (bh-xx29pj)."""
    expected = durations.expected(job)
    skipped: list[Skipped] = []
    for backend in table.enabled_backends():
        reason = _static_skip(backend, job) or _duration_skip(backend, expected)
        if reason is None:
            return backend, tuple(skipped)
        skipped.append(Skipped(backend.name, reason))
    return None, tuple(skipped)


def route(
    job: RouteJob,
    table: ValidationRoutingConfig,
    obs: Observation,
    trust: TrustPolicy,
    durations: Durations,
) -> Route | NoRoute:
    """Place one key: the first enabled entry, in priority order, that is statically eligible,
    short enough, healthy, has capacity and (for a gate job) that the trust seam counts.

    A shadow job only targets remote entries and never consults trust.  For a gate job, the
    first healthy remote entry with capacity that trust stopped is remembered as ``shadow``
    (when ``advisory_shadow``), whichever entry finally takes the key.  Pure.
    """
    expected = durations.expected(job)
    skipped: list[Skipped] = []
    would_route: RoutingEntry | None = None
    for backend in table.enabled_backends():
        reason = _static_skip(backend, job) or _duration_skip(backend, expected)
        if reason:
            skipped.append(Skipped(backend.name, reason))
            continue
        if job.purpose == "shadow" and not backend.is_remote:
            skipped.append(Skipped(backend.name, "a shadow only targets remote backends"))
            continue
        if backend.name in obs.unhealthy:
            skipped.append(Skipped(backend.name, obs.unhealthy[backend.name]))
            continue
        full = _at_capacity(backend, obs, job.key)
        if full:
            skipped.append(Skipped(backend.name, full))
            continue
        if job.purpose == "gate" and not trust.counts(entry_for(backend), job.key, job.boundary):
            if backend.is_remote and would_route is None:
                would_route = backend
            skipped.append(Skipped(backend.name, f"verdicts are advisory at {job.boundary}"))
            continue
        shards = backend.shard_count(job.key) if isinstance(backend, GhActionsRoutingBackend) else 1
        shadow = would_route if table.advisory_shadow else None
        return Route(backend=backend, shards=shards, shadow=shadow, skipped=tuple(skipped))
    return NoRoute(tuple(skipped))


# --- static route check (D4) -------------------------------------------------------------

_INTEGRATION = "refs/heads/main"
_CONTAINER = "refs/heads/wt/bead/epic/x"
_BEAD = "refs/heads/wt/bead/issue/x"
_BATCH = "refs/heads/wt/batch/x"
_OTHER = "refs/heads/other"
_TAG = "refs/tags/v1"


#: Any object id: :func:`reachable_columns` only asks whether a candidate changes the column.
_PLACEHOLDER_CANDIDATE = "0" * 40

#: Column order of :func:`reachable_columns`; a test fails when a ``Column`` value is missing.
COLUMN_ORDER: tuple[Column, ...] = (
    "submit",
    "merge",
    "molecule",
    "union",
    "postland",
    "finish",
    "finish-exact",
    "release-exact",
)


def reachable_columns(phase: str, integration_branch: str = "main") -> tuple[Column, ...]:
    """Every column ``phase`` can reach: :func:`landing_boundary` over each target a phase can
    have (the integration branch, a container, a bead or batch branch, another ref, a tag,
    none) and, for the integration branch, with a finish candidate (``finish-exact``), in column
    order, deduplicated."""
    targets: tuple[str | None, ...] = (
        integration_branch,
        _CONTAINER,
        _BEAD,
        _BATCH,
        _OTHER,
        _TAG,
        None,
    )
    seen = {landing_boundary(phase, target, integration_branch) for target in targets}
    # A candidate is what makes a ``molecule`` finish (Amendment S1B row 1a) or a ``release``
    # preflight (Amendment RX row 1c) onto the integration branch exact.  Only those rows are
    # added: row 1b answers ``finish`` for every other phase and target, which a candidate-less
    # enumeration already reaches where it can.
    with_candidate = landing_boundary(
        phase, integration_branch, integration_branch, candidate=_PLACEHOLDER_CANDIDATE
    )
    if with_candidate in ("finish-exact", "release-exact"):
        seen.add(with_candidate)
    return tuple(column for column in COLUMN_ORDER if column in seen)


def _ineligible(
    backend: RoutingEntry, key: str, column: Column, trust: TrustPolicy, shardable: bool
) -> str | None:
    if not backend.accepts.admits(key):
        return "accepts.keys does not admit the key"
    if (
        isinstance(backend, GhActionsRoutingBackend)
        and backend.shard_count(key) > 1
        and not shardable
    ):
        return f"the key is not shardable (needs exactly one {PYTEST_LINE_MARKER} line)"
    if not trust.counts(entry_for(backend), key, column):
        return f"verdicts are advisory at {column}"
    return None


def shard_problems(table: ValidationRoutingConfig, shardable: Collection[str]) -> list[str]:
    """Each key an enabled gh-actions entry shards (``shards`` > 1) that is not in ``shardable``
    (:func:`shardable_keys`): the shard half of :func:`static_problems`, which refuses every
    gate of the hive for it, whatever keys the gate runs (bh-ep351k).  ``bh config validate``
    and ``bh doctor`` report the same messages before an operator publishes the entry.  A
    routing section that is off has nothing to check."""
    if not table.enabled:
        return []
    found = set(shardable)
    return [
        f"entry {entry.name!r}: key {key!r} has {count} shards but is not shardable "
        f"(needs exactly one {PYTEST_LINE_MARKER} line)"
        for entry in table.enabled_backends()
        if isinstance(entry, GhActionsRoutingBackend)
        for key, count in sorted(entry.shards.items())
        if count > 1 and key not in found
    ]


def static_problems(
    table: ValidationRoutingConfig,
    trust: TrustPolicy,
    phase_keys: Mapping[str, Iterable[str]],
    *,
    shardable: Collection[str] = (),
    integration_branch: str = "main",
) -> list[str]:
    """The routing configuration errors of a gate, or an empty list (routing ADR D4, row 1).

    ``phase_keys`` maps each phase the effective gate profiles name to the active keys it
    selects; ``shardable`` is the keys with exactly one pytest line (:func:`shardable_keys`),
    and must answer for every key an entry shards, not only this gate's keys: a sharded key
    absent from it is refused.
    For every phase, key and column the phase can reach (:func:`reachable_columns`), some enabled
    entry must admit the key (``accepts.keys``), be able to shard it as configured and have
    ``trust.counts`` true.  Duration, health and capacity are dynamic and do not count.  A routing
    section that is off has nothing to check.  Messages name the key, the column and each
    entry's reason; deterministic (sorted).
    """
    if not table.enabled:
        return []
    entries = table.enabled_backends()
    shardable_keys = set(shardable)
    problems = shard_problems(table, shardable_keys)
    wanted: dict[tuple[str, Column], list[str]] = {}
    for phase in sorted(phase_keys):
        columns = reachable_columns(phase, integration_branch)
        for key in sorted(set(phase_keys[phase])):
            for column in columns:
                wanted.setdefault((key, column), []).append(phase)
    for (key, column), phases in sorted(wanted.items()):
        reasons = [
            (entry.name, reason)
            for entry in entries
            if (reason := _ineligible(entry, key, column, trust, key in shardable_keys))
        ]
        if len(reasons) == len(entries):
            detail = "; ".join(f"{name}: {why}" for name, why in reasons) or "no enabled entry"
            problems.append(
                f"key {key!r} at column {column} (phase {', '.join(sorted(set(phases)))}): no "
                f"enabled routing entry can take it as a gate job ({detail}); add a local "
                "entry that admits it"
            )
    return problems


# --- shard aggregation (D8) --------------------------------------------------------------

Outcome = Literal["pass", "red", "unknown"]


@dataclass(frozen=True)
class KeyAggregate:
    """One outcome per key from a remote run.  ``pass`` is only a candidate for rc 0 (the trust
    seam decides); ``red`` is a genuine ``fail`` (re-routed to a local entry, never to another
    remote); ``unknown`` is a post-execution 75.  ``reasons`` say why for anything but a pass."""

    outcome: Outcome
    reasons: tuple[str, ...] = ()


def aggregate_key(
    ref: RunRef, request: KeyRequest, verdicts: Iterable[RemoteVerdict]
) -> KeyAggregate:
    """The key's single outcome from what ``RemoteBackend.fetch`` returned (routing ADR D8).

    Only this key's verdicts that pass :func:`verdict_identity_problem` against ``ref`` count;
    an identity-refused verdict never makes a red or a pass.

    * any identity-checked shard a genuine ``fail`` -> ``red`` (even when the set does not
      reconcile: ``unreconciled`` keeps a genuine fail);
    * else every shard ``1..request.shards`` present exactly once, each ``pass`` with no
      ``problems`` and at least one test counted -> ``pass``; a key in ``NON_PYTEST_KEYS`` whose
      verdict reports ``junit_expected: false`` has no counts and passes on its outcome alone
      (``counts_problem``; any other key without counts is ``unknown``);
    * anything else (a missing, duplicate or ``error`` shard, unreconciled counts, an identity
      refusal, a vacuous key) -> ``unknown``: a key that ran nothing proves nothing.
    """
    reasons: list[str] = []
    checked: list[tuple[int, int, dict, RemoteVerdict]] = []
    for fetched in verdicts:
        if fetched.shard.key != request.key:
            continue
        issue = verdict_identity_problem(ref, fetched.verdict)
        if issue is not None:
            reasons.append(f"shard {fetched.shard.label}: identity refused: {issue}")
            continue
        try:
            parsed = parse_advisory_verdict(dict(fetched.verdict))
        except AdvisoryInputError as exc:
            reasons.append(f"shard {fetched.shard.label}: {exc}")
            continue
        checked.append((parsed["shard"]["index"], parsed["shard"]["count"], parsed, fetched))
    reasons.extend(problem for *_, fetched in checked for problem in fetched.problems)
    if any(parsed["reported_outcome"] == "fail" for _i, _c, parsed, _f in checked):
        return KeyAggregate("red", tuple(reasons) or ("a shard failed",))
    seen: list[int] = []
    for index, count, parsed, _fetched in checked:
        if count != request.shards:
            reasons.append(f"shard {index}/{count} is not one of 1..{request.shards}")
            continue
        if index in seen:
            reasons.append(f"shard {index} was fetched twice")
        seen.append(index)
        if parsed["reported_outcome"] != "pass":
            reasons.append(f"shard {index} reported {parsed['reported_outcome']}")
        problem = counts_problem(parsed, request.key)
        if problem is not None:
            reasons.append(f"shard {index} {problem}")
    missing = [i for i in range(1, request.shards + 1) if i not in seen]
    if missing:
        reasons.append(f"missing shard(s) {', '.join(map(str, missing))}")
    if reasons:
        return KeyAggregate("unknown", tuple(reasons))
    return KeyAggregate("pass")
