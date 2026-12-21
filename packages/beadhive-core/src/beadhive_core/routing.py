"""The explicit operation-routing table built from the bh-97fo0.3 parity evidence.

Every named Beads operation Beadhive cares about — work, planning, gate, lease, heartbeat,
reclaim and merge-slot — is exactly one of four routes, taken verbatim from the classification
recorded in :func:`beadhive_beads_client.load_operation_matrix`:

* **api-ready** — a typed :class:`beadhive_beads_client.BeadsSession` method, proven against a
  real service. Selecting one checks the negotiated session's capabilities before any caller can
  reach the mutation.
* **cli-compatibility** / **administrative** — an explicit, named ``bd`` path. The table only
  names *why* (the matrix's ``reason``); it never executes the operation itself. Concurrency-
  sensitive coordination (lease, heartbeat, reclaim, merge-slot, gate) stays here because those
  guarantees come from the real service or the real ``bd`` binary, never from an in-memory
  stand-in.
* **denied** — outside the approved surface (``issues.delete``, ``issues.sweep``). Unroutable by
  either selector, regardless of capability.

**Capability-gated rows (bh-ubbsc9).** A ``cli-compatibility`` row may also carry
``api_ready_when`` — a capability token plus the session method that serves it — for an operation
a newer Beads release (1.4.0: ``issues.heartbeat``, ``issues.reclaim``, ``issues.batchGet``,
``blocked.list``, ``issues.advanceMolecule``) serves over HTTP while the supported floor (1.3.x)
does not. Its baseline route is still the named CLI path (:meth:`RoutingTable.route`,
:meth:`RoutingTable.select_cli`); :attr:`CompatibilityRoute.api` names the upgrade. Against a
negotiated session the route is resolved per server: :meth:`RoutingTable.select` answers the
:class:`ApiRoute` when the capability is advertised and the compatibility route when it is not, and
:meth:`RoutingTable.select_api` / :meth:`RoutingTable.call_api` raise
:class:`beadhive_beads_client.CliCompatibilityRequired` (before any request) on a server without
it. That error is not :class:`beadhive_beads_client.CapabilityMissing`: the session is fine, only
this operation takes its ``bd`` route there, so the caller selects that route for the operation
instead of treating the session as unavailable. Selecting by capability before the call is still
a pre-execution choice, never a retry of a sent request.

This is deliberately not a provider framework: there is no generic "backend" abstraction, no
runtime storage selection, and no automatic fallback from an API route to a CLI route. An
ambiguous HTTP write (:class:`beadhive_beads_client.IndeterminateWrite`) is reported by the
session for the caller to reconcile by reading; it is never quietly replayed here through
``bd``. A caller selects exactly one named route before it does anything else, and that
selection is observable so the chosen route can be attributed in telemetry.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from beadhive_beads_client import (
    BeadsSession,
    CapabilityMissing,
    CliCompatibilityRequired,
    load_operation_matrix,
)


class RouteKind(Enum):
    """The four classifications the bh-97fo0.3 matrix assigns; no fifth kind exists."""

    API_READY = "api-ready"
    CLI_COMPATIBILITY = "cli-compatibility"
    ADMINISTRATIVE = "administrative"
    DENIED = "denied"


@dataclass(frozen=True)
class ApiRoute:
    """A typed ``BeadsSession`` method, proven by real-service evidence."""

    name: str
    capability: str
    session_method: str
    evidence: str
    kind: RouteKind = field(default=RouteKind.API_READY, init=False)


@dataclass(frozen=True)
class CompatibilityRoute:
    """A named CLI path: ``cli-compatibility`` (unsupported/ambiguous over HTTP) or
    ``administrative`` (backup/migration/sync). The table carries only the named reason; the
    compatibility shell owns the actual ``bd`` invocation (see ``GateOperations`` /
    ``StateOperations`` in :mod:`beadhive_core.review` and their ``bh`` composition-seam
    implementations).

    ``api`` is the capability-gated upgrade a ``cli-compatibility`` row names in its matrix
    ``api_ready_when`` block (``None`` for every other row): the API route to take on a server
    advertising ``api.capability``. Only :meth:`RoutingTable.select` / ``select_api`` act on it.
    """

    name: str
    kind: RouteKind
    reason: str
    api: ApiRoute | None = None

    def __post_init__(self) -> None:
        if self.kind not in (RouteKind.CLI_COMPATIBILITY, RouteKind.ADMINISTRATIVE):
            raise ValueError(f"{self.name}: not a compatibility route ({self.kind})")
        if self.api is not None and self.kind is not RouteKind.CLI_COMPATIBILITY:
            raise ValueError(f"{self.name}: only a cli-compatibility row may be capability-gated")


@dataclass(frozen=True)
class DeniedRoute:
    """A destructive operation outside the approved surface. Never selectable."""

    name: str
    reason: str
    kind: RouteKind = field(default=RouteKind.DENIED, init=False)


Route = ApiRoute | CompatibilityRoute | DeniedRoute


class UnknownOperation(KeyError):
    """No row in the installed operation matrix names this operation."""


class OperationDenied(RuntimeError):
    """The operation is classified ``denied``; there is no route to select, ever."""

    def __init__(self, name: str, reason: str) -> None:
        self.name = name
        self.reason = reason
        super().__init__(f"{name} is denied: {reason}")


class RouteMismatch(RuntimeError):
    """The caller asked for a kind of route this operation does not have.

    Raised instead of silently returning the wrong route — e.g. asking ``select_cli`` for an
    api-ready operation, which would otherwise look like an unapproved HTTP-to-CLI fallback.
    """

    def __init__(self, name: str, wanted: str, actual: RouteKind) -> None:
        self.name = name
        self.wanted = wanted
        self.actual = actual
        super().__init__(f"{name} is {actual.value}, not {wanted}")


class RoutingObserver(Protocol):
    """Observability hook: notified with the operation and the route kind actually selected."""

    def selected(self, name: str, kind: str) -> None: ...


class NullRoutingObserver:
    def selected(self, name: str, kind: str) -> None:
        return None


def _build_route(row: Mapping[str, Any]) -> Route:
    name = str(row["name"])
    classification = RouteKind(str(row["classification"]))
    if classification is RouteKind.API_READY:
        return ApiRoute(
            name=name,
            capability=str(row["capability"]),
            session_method=str(row["session_method"]),
            evidence=str(row.get("evidence", "")),
        )
    if classification is RouteKind.DENIED:
        return DeniedRoute(name=name, reason=str(row.get("reason", "")))
    gate = row.get("api_ready_when")
    api = (
        None
        if gate is None
        else ApiRoute(
            name=name,
            capability=str(gate["capability"]),
            session_method=str(gate["session_method"]),
            evidence=str(gate.get("evidence", "")),
        )
    )
    return CompatibilityRoute(
        name=name, kind=classification, reason=str(row.get("reason", "")), api=api
    )


@dataclass(frozen=True)
class RoutingTable:
    """Every named operation, resolved to exactly one route.

    Built once from :func:`beadhive_beads_client.load_operation_matrix`; :func:`default_table`
    caches the singleton every caller should use. Construct one directly only to test against a
    fixture matrix (see ``test_core_routing_policy.py``).
    """

    _routes: Mapping[str, Route]

    @classmethod
    def from_matrix(cls, matrix: Mapping[str, Any] | None = None) -> RoutingTable:
        payload = matrix if matrix is not None else load_operation_matrix()
        routes = {str(row["name"]): _build_route(row) for row in payload["operations"]}
        return cls(routes)

    def names(self) -> frozenset[str]:
        return frozenset(self._routes)

    def route(self, name: str) -> Route:
        """Every in-scope operation has exactly one named route — look it up or fail loudly."""
        try:
            return self._routes[name]
        except KeyError:
            raise UnknownOperation(name) from None

    def select_api(
        self,
        name: str,
        capabilities: Collection[str],
        *,
        observer: RoutingObserver | None = None,
    ) -> ApiRoute:
        """The named ``BeadsSession`` method for ``name``, capability-checked before any write.

        Raises :class:`OperationDenied` for a denied operation, :class:`RouteMismatch` when
        ``name`` has no API route at all (a cli-compatibility row without ``api_ready_when``, or
        an administrative one — selecting it is a caller bug, not an ambiguous write), and
        :class:`beadhive_beads_client.CapabilityMissing` when an api-ready row's capability is not
        advertised. A capability-gated row answers its :attr:`CompatibilityRoute.api` when its
        capability is advertised and raises
        :class:`beadhive_beads_client.CliCompatibilityRequired` when it is not (its named ``bd``
        route is the one to take on that server). Every check happens before the caller can
        reach the session method, so an unsupported capability fails before any mutation.
        """
        route = self.route(name)
        if isinstance(route, DeniedRoute):
            raise OperationDenied(name, route.reason)
        if isinstance(route, CompatibilityRoute):
            if route.api is None:
                raise RouteMismatch(name, "api-ready", route.kind)
            if route.api.capability not in capabilities:
                raise CliCompatibilityRequired(
                    f"{name}: Beads does not advertise {route.api.capability}: {route.reason}",
                    capability=route.api.capability,
                )
            route = route.api
        elif route.capability not in capabilities:
            raise CapabilityMissing(f"Beads capability missing: {route.capability}")
        (observer or NullRoutingObserver()).selected(name, route.kind.value)
        return route

    def select(
        self,
        name: str,
        capabilities: Collection[str],
        *,
        observer: RoutingObserver | None = None,
    ) -> ApiRoute | CompatibilityRoute:
        """The route ``name`` takes against a server advertising ``capabilities``.

        * api-ready: the :class:`ApiRoute` (:class:`beadhive_beads_client.CapabilityMissing` when
          its capability is not advertised, exactly as :meth:`select_api`);
        * cli-compatibility with ``api_ready_when``: its :class:`ApiRoute` when the capability is
          advertised (a bd 1.4.0 server), else the :class:`CompatibilityRoute` (bd 1.3.x);
        * any other cli-compatibility or administrative row: its :class:`CompatibilityRoute`;
        * denied: :class:`OperationDenied`.

        The observer hears the kind actually selected. A caller that branches on the answer
        (``isinstance(route, ApiRoute)``) chooses before it sends anything; it never retries.
        """
        route = self.route(name)
        if isinstance(route, DeniedRoute):
            raise OperationDenied(name, route.reason)
        if isinstance(route, CompatibilityRoute) and (
            route.api is None or route.api.capability not in capabilities
        ):
            (observer or NullRoutingObserver()).selected(name, route.kind.value)
            return route
        return self.select_api(name, capabilities, observer=observer)

    def select_cli(
        self, name: str, *, observer: RoutingObserver | None = None
    ) -> CompatibilityRoute:
        """The named CLI-compatibility route for ``name`` (never administrative)."""
        return self._select_compatibility(name, RouteKind.CLI_COMPATIBILITY, observer)

    def select_administrative(
        self, name: str, *, observer: RoutingObserver | None = None
    ) -> CompatibilityRoute:
        """The named administrative route for ``name`` (backup, migration, sync)."""
        return self._select_compatibility(name, RouteKind.ADMINISTRATIVE, observer)

    def _select_compatibility(
        self, name: str, wanted: RouteKind, observer: RoutingObserver | None
    ) -> CompatibilityRoute:
        route = self.route(name)
        if isinstance(route, DeniedRoute):
            raise OperationDenied(name, route.reason)
        if not isinstance(route, CompatibilityRoute) or route.kind is not wanted:
            raise RouteMismatch(name, wanted.value, route.kind)
        (observer or NullRoutingObserver()).selected(name, route.kind.value)
        return route

    def call_api(
        self,
        session: BeadsSession,
        name: str,
        *args: object,
        observer: RoutingObserver | None = None,
        **kwargs: object,
    ) -> object:
        """Select ``name``'s api route against ``session``'s negotiated capabilities and call it.

        The one call point downstream lifecycle/planning cohorts use instead of constructing
        their own dispatch: the session method invoked is always the one the matrix names for
        ``name``, never chosen generically at runtime. A capability-gated row on a server without
        its capability raises :class:`beadhive_beads_client.CliCompatibilityRequired` here, before
        the session method is reached.
        """
        if session.context is None:
            raise RuntimeError("Beads session is not open")
        route = self.select_api(name, session.context.capabilities, observer=observer)
        method: Callable[..., object] = getattr(session, route.session_method)
        return method(*args, **kwargs)


_default_table: RoutingTable | None = None


def default_table() -> RoutingTable:
    """The routing table built from the installed operation matrix, cached process-wide."""
    global _default_table
    if _default_table is None:
        _default_table = RoutingTable.from_matrix()
    return _default_table


#: Concurrency-sensitive coordination operations that must never move to an api-ready route
#: without a deliberate, evidenced bead: their exclusivity/staleness guarantees come from the
#: real service or the real ``bd`` binary (see
#: ``packages/beadhive-bd-cli/tests/test_coordination_int.py`` and ``tests/test_merge_slot.py``),
#: never from an in-memory stand-in. ``test_core_routing_policy``
#: fails the day the installed matrix reclassifies any of these, or capability-gates one outside
#: :data:`CAPABILITY_GATED_COORDINATION`.
COORDINATION_OPERATIONS: tuple[str, ...] = (
    "work.gate.lookup",
    "work.gate.create",
    "work.gate.resolve",
    "work.lease.acquire",
    "work.lease.heartbeat",
    "work.lease.reclaim",
    "work.lease.release",
    "work.merge-slot.check",
    "work.merge-slot.create",
    "work.merge-slot.acquire",
    "work.merge-slot.release",
)

#: The coordination operations bh-ubbsc9 capability-gated deliberately: still cli-compatibility
#: (bd 1.3.x), the API route on a server advertising ``issues.heartbeat`` / ``issues.reclaim``
#: (bd 1.4.0), where the lease fence is the service's own (holder-fenced heartbeat, one-transaction
#: reclaim) rather than an in-memory stand-in.
CAPABILITY_GATED_COORDINATION: tuple[str, ...] = ("work.lease.heartbeat", "work.lease.reclaim")
