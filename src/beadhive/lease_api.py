"""``work.lease.heartbeat`` / ``work.lease.reclaim`` over the Beads API when the server has the
capability (bh-ey29oo), else ``None`` so the caller takes the existing ``bd`` path.

The two rows are ``cli-compatibility`` with an ``api_ready_when`` gate
(``issues.heartbeat`` / ``issues.reclaim``, Beads 1.4.0+): the route is selected per server by
``RoutingTable.select`` before anything is sent, never by catching a failed call and retrying
through ``bd``. A write whose response was lost is :class:`IndeterminateWrite`, reported as a
failed result and NEVER replayed through ``bd``. Neither capability is ever in a session's
required set, so a 1.3 server opens the same session and simply selects the CLI route.

Results are the ``beadhive_bd_cli.coordination`` result types, so a caller cannot tell the
routes apart. ``beadhive_core`` / ``beadhive_beads_client`` are resolved lazily by name.
"""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import beads_routing, coordination, dispatch_state, log

_LOGGER_NAME = "beadhive.lease_api"


def _client() -> Any:
    return importlib.import_module("beadhive_beads_client")


def _models() -> Any:
    return importlib.import_module("bd_api_v0_client.models")


def _core() -> Any:
    return importlib.import_module("beadhive_core")


def _api_session(main: Path, entry: Any) -> Any:
    """An open-able session, or ``None`` after the route allowed the CLI path."""
    return dispatch_state.session_factory(main, entry)


def _problem_text(exc: Any) -> str:
    problem = exc.problem
    detail = getattr(problem, "detail", "") or ""
    return f"{problem.code}: {detail}" if detail else str(exc)


def _attempt(main: Path, entry: Any, name: str, call: Any, failed: Any) -> Any:
    """Run ``call(session, route_name)`` over the API when the server selects it.

    Returns ``None`` for "take the CLI path": no capable session (when the hive's route allows
    it) or a server without the capability. ``failed(error)`` builds the result for a refusal or
    an unknown write outcome.
    """
    core, client = _core(), _client()
    try:
        with _api_session(main, entry) as session:
            route = core.default_table().select(name, session.context.capabilities)
            if not isinstance(route, core.ApiRoute):
                return None
            try:
                return call(session)
            except client.CliCompatibilityRequired:
                return None
            except client.IndeterminateWrite:
                return failed(
                    f"{name}: outcome unknown — the write may have committed; read the bead "
                    "before retrying (never replayed through bd)"
                )
            except client.ServiceProblem as exc:
                return failed(_problem_text(exc))
    except dispatch_state._route_fallback_errors(core) as exc:
        beads_routing.allow_cli_route(entry, exc)
    except beads_routing.unavailable_errors() as exc:
        beads_routing.allow_cli_route(entry, exc)
    log.get_logger(_LOGGER_NAME).info("lease_route_fallback", operation=name)
    return None


def heartbeat(main: Path, entry: Any, bead: str, *, actor: str = "") -> Any:
    """Refresh ``bead``'s lease: over the API with the capability, else ``bd heartbeat``."""

    def call(session: Any) -> Any:
        body = _models().HeartbeatIssueRequest(actor=actor)
        _core().default_table().call_api(session, "work.lease.heartbeat", bead, body)
        return coordination.HeartbeatResult(ok=True)

    outcome = _attempt(
        main,
        entry,
        "work.lease.heartbeat",
        call,
        lambda error: coordination.HeartbeatResult(ok=False, error=error),
    )
    return outcome if outcome is not None else coordination.heartbeat(main, bead, actor=actor)


def reclaim(
    main: Path,
    entry: Any,
    *,
    ids: Sequence[str] | None = None,
    assignee: Sequence[str] | None = None,
    label: Sequence[str] | None = None,
    label_any: Sequence[str] | None = None,
    exclude_label: Sequence[str] | None = None,
    older_than: str | None = None,
    any_replica: bool = False,
    actor: str = "",
) -> Any:
    """Revert stale leases: over the API with the capability, else ``bd reclaim``.

    ``older_than`` is a ``bd`` duration string with no API spelling here, so a caller passing it
    always takes the CLI path."""

    def cli() -> Any:
        return coordination.reclaim(
            main,
            actor=actor,
            older_than=older_than,
            label=list(label) if label else None,
            label_any=list(label_any) if label_any else None,
            exclude_label=list(exclude_label) if exclude_label else None,
            assignee=list(assignee) if assignee else None,
            ids=list(ids) if ids else None,
            any_replica=any_replica,
        )

    if older_than is not None:
        return cli()
    results = coordination

    def call(session: Any) -> Any:
        fields: dict[str, Any] = {}
        for member, value in (
            ("ids", ids),
            ("assignees", assignee),
            ("labels", label),
            ("labels_any", label_any),
            ("exclude_labels", exclude_label),
        ):
            if value:
                fields[member] = list(value)
        if any_replica:
            fields["any_replica"] = True
        body = _models().ReclaimIssuesRequest(actor=actor, **fields)
        answer = _core().default_table().call_api(session, "work.lease.reclaim", body)
        reclaimed = tuple(
            results.ReclaimedIssue(id=str(r.id), previous_owner=str(r.previous_owner or ""))
            for r in answer.reclaimed
        )
        return results.ReclaimResult(ok=True, count=len(reclaimed), reclaimed=reclaimed)

    outcome = _attempt(
        main,
        entry,
        "work.lease.reclaim",
        call,
        lambda error: results.ReclaimResult(ok=False, error=error),
    )
    return outcome if outcome is not None else cli()
