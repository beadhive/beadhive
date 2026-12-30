"""Top-level adapter selecting the API-first ``approve`` / ``bounce`` handlers (bh-bwnys.1).

The one composition seam for this cohort: it resolves the shell-owned inputs (config, hive,
actor, operator policy), opens a verified Beads v1.3 session for the hive, supplies the
``beadhive_core`` ports over the named ``bd`` CLI routes (``beadhive-bd-cli``'s
``CliGateOperations`` / ``CliStateOperations``, resolved lazily by name through
:mod:`beadhive.bd_cli`, bh-o3xuf), and renders the
core's operator notices. It never starts ``bd serve``: the session comes from the hive's one
supervised service (``bh host beads``, :mod:`beadhive.host_beads`). ``beadhive_core`` is
resolved lazily by name — ``src/beadhive`` never imports a workspace package statically
(``scripts/check_package_imports.py``).
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import typer

from . import bd_cli, beads_routing, host_beads, identity, log, otel, worktree, write_policy
from .config_consumer_ports import work_settings as config
from .modules.work.application import predispatch
from .work_logic import opt_str

_CORE_MODULE = "beadhive_core"


def _core() -> Any:
    return importlib.import_module(_CORE_MODULE)


class TelemetryReviewObserver:
    """Map core review notifications onto the existing OTel counters and structured log."""

    def transition(self, name: str, attributes: Mapping[str, str]) -> None:
        otel.count_bead_transition(name, dict(attributes))

    def self_review_advised(self, *, bead: str, actor: str, author: str, policy: str) -> None:
        log.get_logger("beadhive.work").warning(
            "reviewer_cross_seat_self_review",
            bead=bead,
            actor=actor,
            author=author,
            policy=policy,
            reason="approver authored the bead (rubber-stamp risk); advise warns, hard "
            "(default) blocks",
        )


def hive_session(main: Path, entry: Any) -> Any:
    """An unopened session against the hive's one supervised Beads service (``bh host beads``).

    Never starts ``bd serve``: an absent or stale service raises the client's
    ``ServiceUnavailable`` (whose message names ``bh host beads start --hive <hive>``), which
    the core reports fail-closed; a hive that cannot be served at all is mapped likewise.
    """
    try:
        return host_beads.resolve_session(main, _core().REVIEW_CAPABILITIES, entry=entry)
    except host_beads.HiveNotServable as exc:
        raise _core().SessionUnavailable(str(exc)) from exc


#: The session seam: ``(main, entry)`` -> an unopened ``BeadsSession``. Tests substitute a
#: transport-fixture session here; production resolves the hive's supervised service.
session_factory: Callable[[Path, Any], Any] = hive_session


#: Appended to the fail-closed refusal under the default ``api`` route: how the hive opts in.
_API_ONLY_HINT = (
    f" ({beads_routing.CONFIG_KEY} is {beads_routing.ROUTE_API!r}, so the bd route is not "
    f"selected; set it to {beads_routing.ROUTE_API_CLI_FALLBACK!r} or "
    f"{beads_routing.ROUTE_CLI!r} for this hive to run it through bd)"
)


class _RouteSession:
    """The review session of a hive whose route still allows the API (not ``cli``).

    The API session is entered first, before the first Beads operation. When none opens — an
    error that means "no capable session" — ``api+cli-fallback`` selects the ``bd`` route for
    the whole command (never a retry: once the API session is entered, a failing call is the
    core's to report) and ``api`` fails closed as before, naming how to opt in."""

    def __init__(self, main: Path, entry: Any, *, fallback: bool) -> None:
        self._main = main
        self._entry = entry
        self._fallback = fallback
        self._active: Any = None
        self._reads: Any = None

    def __enter__(self) -> Any:
        try:
            manager = session_factory(self._main, self._entry)
            session = manager.__enter__()
        except beads_routing.unavailable_errors() as exc:
            if not self._fallback:
                raise _core().SessionUnavailable(f"{exc}{_API_ONLY_HINT}") from exc
            log.get_logger("beadhive.work").info(
                "route_selected", operation="work.review", route="cli", detail=str(exc)
            )
            manager = bd_cli.review_session(self._main)
            session = manager.__enter__()
        else:  # the API session is held: the command's own bead/config reads ride it (bh-6jtufc)
            self._reads = beads_routing.bind_session(self._main, session)
            self._reads.__enter__()
        self._active = manager
        return session

    def __exit__(self, *exc: object) -> bool | None:
        if self._reads is not None:
            reads, self._reads = self._reads, None
            reads.__exit__(None, None, None)
        return self._active.__exit__(*exc)


def open_session(main: Path, entry: Any) -> Any:
    """The review session for ``entry``'s hive, selected by ``work.beads.route`` (bh-vx6qni.6).

    ``api`` (default): the supervised service only, failing closed. ``cli``: the ``bd`` route,
    without resolving the service. ``api+cli-fallback``: the API when a session opens, else the
    ``bd`` route for the whole command. Decided before the first Beads operation."""
    mode = beads_routing.route(entry)
    if mode == beads_routing.ROUTE_CLI:
        return bd_cli.review_session(main)
    return _RouteSession(main, entry, fallback=mode == beads_routing.ROUTE_API_CLI_FALLBACK)


def review_commands(main: Path, cfg: Any, entry: Any) -> Any:
    core = _core()
    policy = core.ReviewPolicy(
        cli_name=config.BINARY_ALIAS,
        self_review=config.dispatch_reviewer_cross_seat(cfg, entry),
        record_approval=write_policy.records_state_as_comment(main),
        shared_state=write_policy.runs_shared(main),
    )
    return core.ReviewCommands(
        lambda: open_session(main, entry),
        bd_cli.gate_operations(main),
        bd_cli.state_operations(main),
        observer=TelemetryReviewObserver(),
        policy=policy,
    )


def _render(notices: Any) -> None:
    for notice in notices:
        typer.echo(notice.text, err=notice.error)


def _dispatch(bead: str, as_: str, hive: str, command: Callable[[Any, str], Any]) -> tuple:
    otel.set_bead(bead)
    cfg = config.load()
    entry, main, _target, _branch = worktree.locate(cfg, hive, bead)
    actor = identity.resolve_actor(as_, config.work_identity(cfg, entry)["name"] or "")
    try:
        outcome = command(review_commands(main, cfg, entry), actor)
    except _core().ReviewFailed as failure:
        _render(failure.notices)
        raise typer.Exit(failure.exit_code) from failure
    _render(outcome.notices)
    return cfg, entry, main


@host_beads.command_sessions()
def approve(bead: str, as_: str, hive: str) -> None:
    _dispatch(bead, as_, hive, lambda commands, actor: commands.approve(bead, actor))


@host_beads.command_sessions()
def bounce(bead: str, message: str, as_: str, hive: str) -> None:
    reason = opt_str(message).strip()
    cfg, entry, main = _dispatch(
        bead, as_, hive, lambda commands, actor: commands.bounce(bead, actor, reason)
    )
    if predispatch.configured(cfg):  # runs sent ahead for the bounced tip are stopped (PE.4)
        work = importlib.import_module("beadhive.work")
        predispatch.cancel(work, cfg, entry, main, bead, why="the bead was bounced")
