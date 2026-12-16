"""`bh-mcp` / `bh mcp serve` — a FastMCP stdio server exposing bh as MCP tools.

Scaffold built the `FastMCP("bh")` instance + the graceful
absent-`fastmcp` path. This bead wires the *complex-input*
commands as `@mcp.tool` wrappers over the existing Typer-free core fns — the ones
whose value over the CLI is structured I/O (typed specs / squash plans in, JSON
previews + validation problems out), so an MCP client never marshals YAML temp
files or scrapes CLI strings:

  * `plan_check` — validate a molecule spec (structured) → {valid, problems,
                   warnings, missing_acceptance, stubbed_acceptance,
                   acceptance_problems} (the acceptance block feeds the planner
                   skill's drafting modes; 'STUB:' acceptance ⇒ warning).
  * `plan_file`  — file a molecule spec (structured, no temp YAML) → epic/counts,
                   or a structured preview under `dry_run`.
  * `work_refine`— squash local checkpoint noise via a structured plan (or
                   autosquash / since) → the refine report.
  * `bd_create`  — batch-create beads (identity triplet auto-applied) → created ids.

The control-plane verbs join the same surface — they earn their
slot by returning structured results the superintendent session can act on directly:

  * `config_set`  — delta-apply one dotted config key (value carries complex JSON via
                    the jpp4.1 `--json` path) → {ok, problems, old, new}.
  * `hive_add`     — register a provider/org/repo triplet (registry-only, no cwd / no
                    `bd init`) → {prefix, kind, registered}.
  * `hive_onboard` — the headline multi-step: clone-if-absent → hive.init → hub.sync →
                    {cloned, registered, prefix, synced, warnings[]}.
  * `hive_status` — the richer status view → {candidates[], collisions[], violations[],
                    hives[]} (reuses hive.status_payload; backs `bh hive status`).

Simple / bulk CLI-only commands are deliberately NOT exposed — they carry no
structured-I/O advantage over the shell.  Intentionally CLI-only even within the
control plane: `config get` (a single scalar read), `hive rm` (destructive), `bh sync`,
`bh doctor`.  Core exceptions (`MoleculeError`, `PlanError`, `WorkError`, and the
config/hive failure modes) map to FastMCP `ToolError`s so the client sees a clean,
actionable message instead of a stack trace.

`fastmcp` is imported lazily inside `build_server` so that `import beadhive.mcp` — and
therefore the `bh mcp serve` subcommand registration in the CLI — is always safe
even when the optional `[mcp]` extra isn't installed.

## Registering bh with Claude Code

Wire the bh stdio server into every Claude session at user scope with a single
command (run once, persists across projects and hives):

    claude mcp add bh --scope user -- bh mcp serve

After registration, each Claude Code session sees the bh control-plane MCP tools:
`hive_onboard`, `hive_add`, `config_set`, `hive_status`, `hive_list`, `plan_check`.

The `bh mcp install` CLI verb automates this step and handles the `claude` binary
being absent with a clear error. Run `bh mcp install --help` for details.
"""

from __future__ import annotations

import functools
import inspect
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import (
    alerts,
    bd,
    bd_cli,
    config,
    doctor,
    hive_services,
    hub,
    log,
    molecule,
    otel,
    plan,
    registry,
    survey,
    toolchain,
    triage,
    validate,
    work,
    work_show,
    worktree,
)
from .identity import resolve_actor, workspace_root
from .kernel import operations as operation_catalog
from .modules.hives import (
    HiveIdentity,
    HiveListRequest,
    HiveStatusRequest,
    OnboardHiveRequest,
    RegisterHiveRequest,
)


def install_hint() -> str:
    """Hint shown when fastmcp can't be imported — a broken install, since fastmcp is a core
    dependency of bh. One function so the console-script (`bh-mcp`) and `bh mcp serve` surface
    the same text.

    A FUNCTION, not the module constant it used to be (bh-jmw0): the repair depends on how bh was
    installed, which is not knowable at import time. The constant hardcoded
    `uv tool install --force 'beadhive[otel]'`, which drops the version pin a provisioned host was
    installed at, names one step of that plane's two, and inside the image describes a repair the
    next `docker compose up` discards. This was the THIRD site carrying that same string — fixing
    doctor's two and leaving this one is how bh-tccp became the fifth instance of its shape.
    """
    from . import install_plane  # lazy: keeps `bh-mcp`'s import path thin

    lines = install_plane.describe(install_plane.detect())
    return "\n".join(
        [
            "the bh MCP server needs 'fastmcp', a core dependency of bh that isn't importable —",
            "  your install looks broken.",
            *(f"  {line}" for line in lines),
        ]
    )


class MCPUnavailable(RuntimeError):
    """Raised when the MCP server is requested but `fastmcp` can't be imported.

    Carries the install hint as its message so callers can print it verbatim.
    """


# Populated by `build_server` on the (lazy) fastmcp import so the `ctx: Context` tool
# annotations — stringified by `from __future__ import annotations` — resolve against module
# globals when FastMCP introspects each tool's schema. Kept None until then so `import beadhive.mcp`
# stays safe even on a broken install missing fastmcp (the lazy-import contract in the docstring).
Context = None


# ---- structured-payload builders (pure; no fastmcp / no bd) ------------------


def _preview_payload(spec: dict, cwd) -> dict:
    """A structured `plan_file --dry-run` preview: epic + issues (topo order, labels,
    deps) + roots. Reuses plan's ordering/label helpers so it never drifts from what
    `file` would actually create. Makes NO bd calls (side-effect-free)."""
    epic = spec["epic"]
    issues = spec["issues"]
    ordered = []
    for issue in plan._topo_order(issues):
        labels = plan._issue_labels(issue, cwd)
        ordered.append(
            {
                "handle": issue["handle"],
                "title": issue["title"],
                "type": str(issue.get("type") or "task"),
                "labels": labels[1] if labels else "",
                "deps": list(issue.get("deps") or []),
            }
        )
    return {
        "dry_run": True,
        "epic": {"title": epic.get("title")},
        "issues": ordered,
        "roots": [r["handle"] for r in plan._roots(issues)],
    }


def _observe_mcp_error(tool: str, exc: BaseException) -> None:
    """Observe an *unhandled* exception escaping an MCP tool body (the boundary error step).

    Logs a structlog ``mcp_tool_error`` line (always, even otel-off), records the exception on the
    active span (ERROR status, no-op when off), and bumps the ``bh.errors`` counter (no-op when
    off). The clean ``ToolError`` surface is raised by the caller. Already-mapped ``ToolError``s
    (the jnv contract — invalid spec, PlanError, WorkError) are *expected* and never reach here, so
    they're surfaced unchanged and not counted as boundary errors."""
    log.get_logger(__name__).error(
        "mcp_tool_error", tool=tool, error_type=type(exc).__name__, error=str(exc)
    )
    otel.record_exception(exc)
    otel.count_error("mcp", type(exc).__name__)


# ---- server ------------------------------------------------------------------


# ---- MCP measured envelope + registrars (module-level; wired in build_server) ---------------

# Populated by build_server on the lazy fastmcp import (like Context) so the module-level tool /
# resource register functions can map genuine errors onto fastmcp's error types at call time.
ToolError = None
ResourceError = None


@dataclass(frozen=True)
class _ToolBinding:
    """One validated catalog projection bound to its FastMCP adapter handler."""

    operation: str
    name: str
    parameters: tuple[str, ...]
    composes: tuple[str, ...]
    handler: Callable[..., Any]


@dataclass(frozen=True)
class _ResourceBinding:
    """One validated catalog resource projection bound to its adapter handler."""

    operation: str
    uri: str
    parameters: tuple[str, ...]
    handler: Callable[..., Any]
    options: dict[str, Any]


@dataclass
class _HandlerBindings:
    """Explicit application-handler catalog consumed by the FastMCP composition root.

    Handler declarations identify canonical operations only.  Names, URIs, public signatures,
    privilege policy, composite constituents, and invalidations remain owned by
    :mod:`operation_catalog` and are joined exactly once by :func:`_registration_plan`.
    """

    tools: dict[str, Callable[..., Any]] = field(default_factory=dict)
    resources: dict[str, tuple[Callable[..., Any], dict[str, Any]]] = field(default_factory=dict)

    def tool(self, operation: str):
        def bind(fn):
            if operation in self.tools:
                raise operation_catalog.MCPProjectionError(
                    f"duplicate MCP tool handler for {operation!r}"
                )
            self.tools[operation] = fn
            return fn

        return bind

    def resource(self, operation: str, **options):
        def bind(fn):
            if operation in self.resources:
                raise operation_catalog.MCPProjectionError(
                    f"duplicate MCP resource handler for {operation!r}"
                )
            self.resources[operation] = (fn, options)
            return fn

        return bind


def _registration_plan(bindings: _HandlerBindings):
    """Join explicit handlers to one safe catalog snapshot and reject any drift."""
    tool_projections = operation_catalog.mcp_tool_projections()
    resource_projections = operation_catalog.mcp_resource_projections()
    composites = operation_catalog.mcp_tool_composites()
    missing_tools = set(tool_projections) - set(bindings.tools)
    missing_resources = set(resource_projections) - set(bindings.resources)
    stale_tools = set(bindings.tools) - set(tool_projections)
    stale_resources = set(bindings.resources) - set(resource_projections)
    if missing_tools or missing_resources or stale_tools or stale_resources:
        raise operation_catalog.MCPProjectionError(
            "MCP catalog/handler bindings differ: "
            f"missing tools={sorted(missing_tools)}, "
            f"missing resources={sorted(missing_resources)}, "
            f"stale tools={sorted(stale_tools)}, stale resources={sorted(stale_resources)}"
        )
    tools = tuple(
        _ToolBinding(
            operation=operation,
            name=projection[0],
            parameters=projection[1],
            composes=composites.get(operation, ()),
            handler=bindings.tools[operation],
        )
        for operation, projection in tool_projections.items()
    )
    resources = tuple(
        _ResourceBinding(
            operation=operation,
            uri=projection[0],
            parameters=projection[1],
            handler=bindings.resources[operation][0],
            options=bindings.resources[operation][1],
        )
        for operation, projection in resource_projections.items()
    )
    return tools, resources


def _measured(fn, *, span_name, record, name, expected_exc, mapper, register):
    """Wrap *fn* in the shared timing / outcome / error envelope, then register it via *register*.

    Times the call, tags the outcome ok/error, records a counter + latency histogram via
    ``record(name, outcome, seconds)``, and maps a genuine unhandled error to a clean client error
    via ``mapper`` (an already-mapped ``expected_exc`` surfaces unchanged — still outcome=error, no
    second observe). ``record`` runs in a ``finally`` so it fires on every path. Handles an async
    *fn* (a mutating tool awaiting a notify) and a sync *fn* (reads / computes + every resource)
    with the SAME try/except/finally shape. No-op + zero overhead when otel is off. The single
    envelope behind ``_measured_tool`` / ``_measured_resource`` (was the near-identical sync+async
    wrapper bodies)."""
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def _wrapper(*args, **kwargs):
            _start = time.monotonic()
            _outcome = "ok"
            with otel.span(span_name):
                try:
                    return await fn(*args, **kwargs)
                except expected_exc:
                    _outcome = "error"
                    raise
                except Exception as exc:
                    _outcome = "error"
                    raise mapper(exc) from exc
                finally:
                    record(name, _outcome, time.monotonic() - _start)

        return register(_wrapper)

    @functools.wraps(fn)
    def _wrapper(*args, **kwargs):
        _start = time.monotonic()
        _outcome = "ok"
        with otel.span(span_name):
            try:
                return fn(*args, **kwargs)
            except expected_exc:
                _outcome = "error"
                raise
            except Exception as exc:
                _outcome = "error"
                raise mapper(exc) from exc
            finally:
                record(name, _outcome, time.monotonic() - _start)

    return register(_wrapper)


def _project_tool_signature(fn, parameter_names: tuple[str, ...]) -> inspect.Signature:
    """Project a handler signature to the catalog's public parameters plus internal Context.

    Types, defaults, and behavior remain on the application handler.  The catalog decides which
    of those parameters cross the MCP boundary and in what order.  A missing catalog parameter or
    omitted required handler parameter fails startup instead of publishing an undialable schema.
    """
    signature = inspect.signature(fn)
    parameters = signature.parameters
    missing = [name for name in parameter_names if name not in parameters]
    if missing:
        raise operation_catalog.MCPProjectionError(
            f"handler {fn.__name__!r} lacks catalog MCP parameters: {missing}"
        )
    internal = [parameter for parameter in parameters.values() if parameter.name == "ctx"]
    unprojected_required = [
        parameter.name
        for parameter in parameters.values()
        if parameter.name not in parameter_names
        and parameter.name != "ctx"
        and parameter.default is inspect.Parameter.empty
    ]
    if unprojected_required:
        raise operation_catalog.MCPProjectionError(
            f"handler {fn.__name__!r} has required parameters absent from MCP: "
            f"{unprojected_required}"
        )
    projected = [parameters[name] for name in parameter_names]
    return signature.replace(parameters=[*projected, *internal])


def _measured_tool(mcp, binding: _ToolBinding):
    """Register *fn* through one catalog-allowlisted MCP tool projection.

    The catalog generates the public tool name and parameter signature; *fn* remains the behavior
    source. A genuine error is observed (log + span ERROR + counter) and mapped to a clean
    ``ToolError`` so the client never sees a traceback. An async *fn* keeps an async wrapper (the
    notify is awaited inside the same envelope).

    Tools read bd STRICTLY, exactly as resources do (:func:`_strict_bd_reads`) — bh-fzh4h fixed the
    resource half and left the tool half on the old contract, where `plan_file` reached
    `plan.file_molecule`'s `bd.json` calls and got the None that means "no such bead". There is no
    tool-side equivalent of ``beadhive://doctor``'s exemption: no tool exists to diagnose a broken
    seat, so strictness is unconditional here and a tool added later inherits it."""
    operation_name = binding.operation
    tool_name = binding.name
    parameter_names = binding.parameters
    fn = binding.handler
    projected_signature = _project_tool_signature(fn, parameter_names)

    def _mapper(exc):
        _observe_mcp_error(tool_name, exc)
        return ToolError(f"{tool_name} failed: {type(exc).__name__}: {exc}")

    def _register(wrapper):
        wrapper.__signature__ = projected_signature
        wrapper.bh_catalog_operation = operation_name
        wrapper.bh_catalog_parameters = parameter_names
        wrapper.bh_catalog_composes = binding.composes
        wrapper.bh_model_safe_errors = True
        return mcp.tool(name=tool_name)(wrapper)

    return _measured(
        _strict_bd_reads(fn),
        span_name=f"{otel.GEN_AI_OP_EXECUTE_TOOL} {tool_name}",
        record=otel.record_mcp_invocation,
        name=tool_name,
        expected_exc=ToolError,
        mapper=_mapper,
        register=_register,
    )


def _strict_bd_reads(fn):
    """Wrap *fn* so EVERY bd read it reaches is strict — however indirectly it is reached.

    An agent reading a resource never sees the server's stderr, so bd's None-on-failure contract
    handed it a plausible EMPTY result where the truth is "the binary is gone" (bh-8x452). Passing
    ``strict=True`` at each call site fixed only the resources that call ``bd.json`` / ``bd.show``
    DIRECTLY; the five that reach bd through ``triage.intake_payload`` / ``triage.find_dupes`` /
    ``work_show.show_payload`` / ``work.schedule_payload`` / ``worktree.status_rows`` never saw the
    flag and kept returning ``{"rows": [], "dupes": []}``, ``[]``, a full worktree classification
    derived from empty statuses, and — worst — a bead with NO GATES (bh-fzh4h).

    So strictness is applied HERE, once, to the SURFACE rather than to call sites: inside
    ``bd.strict_reads()`` an absent binary raises ``BinaryMissing`` at whatever depth the read
    happens, and the measured envelope maps it to a ``ResourceError`` naming the binary. A resource
    added LATER inherits that without anyone remembering to plumb a flag through a new call chain —
    the property per-call plumbing could not have, and the reason it produced this bead twice.

    The wrapper carries ``bh_strict_bd = True``. ``functools.wraps`` copies ``__dict__`` outward, so
    the flag survives onto the measured wrapper fastmcp registers, which is what lets a test assert
    the property over EVERY registered resource rather than over a remembered list.
    """
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def _async_strict(*args, **kwargs):
            with bd.strict_reads():
                return await fn(*args, **kwargs)

        _async_strict.bh_strict_bd = True
        return _async_strict

    @functools.wraps(fn)
    def _strict(*args, **kwargs):
        with bd.strict_reads():
            return fn(*args, **kwargs)

    _strict.bh_strict_bd = True
    return _strict


def _measured_resource(mcp, binding: _ResourceBinding):
    """Register *fn* through a catalog resource projection and the shared measured envelope.

    Defaults ``mime_type="application/json"`` + read-only / idempotent
    annotations; a genuine error maps to a clean ``ResourceError``; the metric is tagged with the
    URI (distinct
    ``bh.mcp.resource`` namespace). Resource handlers stay sync.

    Every resource also reads bd STRICTLY (:func:`_strict_bd_reads`), so an absent bd reaches the
    agent as an error naming the binary rather than an empty-but-plausible payload. ``strict_bd``
    opts one resource out of that, for the only case where raising is the wrong answer — see
    ``beadhive://doctor``."""
    operation_name = binding.operation
    uri = binding.uri
    parameter_names = binding.parameters
    fn = binding.handler
    kw = dict(binding.options)
    kw.setdefault("mime_type", "application/json")
    kw.setdefault("annotations", {"readOnlyHint": True, "idempotentHint": True})
    strict_bd = kw.pop("strict_bd", True)

    def _decorator(fn):
        resource_name = fn.__name__
        projected_signature = _project_tool_signature(fn, parameter_names)

        def _mapper(exc):
            _observe_mcp_error(resource_name, exc)
            return ResourceError(f"{resource_name} failed: {type(exc).__name__}: {exc}")

        def _register(wrapper):
            wrapper.__signature__ = projected_signature
            wrapper.bh_catalog_operation = operation_name
            wrapper.bh_catalog_parameters = parameter_names
            wrapper.bh_model_safe_errors = True
            return mcp.resource(uri, **kw)(wrapper)

        return _measured(
            _strict_bd_reads(fn) if strict_bd else fn,
            span_name=f"{otel.GEN_AI_OP_READ_RESOURCE} {uri}",
            record=otel.record_mcp_resource_invocation,
            name=uri,
            expected_exc=ResourceError,
            mapper=_mapper,
            register=_register,
        )

    return _decorator(fn)


async def _notify_updated(ctx, uris) -> None:
    """Emit an MCP ``resources/updated`` notification for each URI in *uris*.

    The headline value beyond pull: a mutating tool calls this after it changes state
    so subscribed clients know to re-read the invalidated resources. *uris* is the
    hardcoded invalidation list for that mutation (a plain ``beadhive://…`` string per URI;
    pydantic's ``AnyUrl`` may normalize a host-only URI to a trailing slash on the wire).
    Uses FastMCP's ``Context.send_notification`` with ``ResourceUpdatedNotification``
    (verified against fastmcp 3.4.x). Notifications fire ONLY on MCP-driven mutations —
    out-of-process CLI changes don't notify (see docs/MCP.md). Sends nothing for an empty
    list.
    """
    from mcp.types import ResourceUpdatedNotification, ResourceUpdatedNotificationParams

    for uri in uris:
        await ctx.send_notification(
            ResourceUpdatedNotification(params=ResourceUpdatedNotificationParams(uri=uri))
        )


_ALERTS_URI = operation_catalog.mcp_resource_projection("alerts.show")[0]
_alerts_fingerprint: str | None = None


def _mutation_notification_uris(operation_name: str, **parameters) -> tuple[str, ...]:
    """Generate unconditional invalidations; alerts retain their change-only behavior below."""
    return tuple(
        uri
        for uri in operation_catalog.mcp_notification_uris(operation_name, **parameters)
        if uri != _ALERTS_URI
    )


def _observe_alerts(rows: list[dict] | None = None) -> bool:
    """Remember the resource state and say whether it changed since its last read.

    A subscription has no value before the client has read its initial state.  Recording
    that read gives subsequent MCP mutations a precise, cheap comparison and avoids
    sending spurious ``resources/updated`` notifications.
    """
    global _alerts_fingerprint
    rows = alerts.active() if rows is None else rows
    current = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    changed = _alerts_fingerprint is not None and current != _alerts_fingerprint
    _alerts_fingerprint = current
    return changed


async def _notify_alerts_if_changed(ctx) -> None:
    """Notify subscribers only when a successful MCP mutation changed alerts."""
    if _observe_alerts():
        await _notify_updated(ctx, [_ALERTS_URI])


def _require_triplet(tool: str, provider: str, org: str, repo: str) -> None:
    """Map an empty triplet field to a clean ToolError (the hive cores echo + `typer.Exit`
    on a bad triplet, which would otherwise surface as an opaque boundary error)."""
    for name, val in (("provider", provider), ("org", org), ("repo", repo)):
        if not str(val).strip():
            raise ToolError(f"{tool}: '{name}' is required")


# Modules the SERVE path imports lazily — inside a request rather than at startup. Warmed by
# `_warm_serve_path_imports` before the server serves anything. See that function for why.
_SERVE_PATH_DEFERRED = (
    # fastmcp defers this one into EVERY component invocation: `Tool.run`, `Resource.read`,
    # `ResourceTemplate.read` (x2) and `Prompt.render` each do
    # `from fastmcp.server.tasks.routing import check_background_task` at call time. One missing
    # file therefore takes out the whole tool AND resource surface at once.
    "fastmcp.server.tasks.routing",
    "fastmcp.server.tasks.capabilities",  # deferred by `low_level` on initialize
    "fastmcp.server.tasks.elicitation",  # deferred by `Context.elicit`
    # ours, and the same shape: `_notify_updated` (every mutating tool) and the intake resource.
    "mcp.types",
    "beadhive.state",
    # --- bh-doz0n: the residual 13, measured rather than guessed -----------------------------
    # Nine of ours fire from ONE resource, `beadhive://doctor` — doctor_payload's own lazy
    # imports plus the ones it reaches through guard / hitch_plugin / install_plane / config.
    # Each carries a stated reason at its call site (cycle, or keeping a hot module import-light),
    # so warming is the right lever there and hoisting is not: see `_warm_serve_path_imports`.
    "beadhive.compose",  # install_plane.detect, via doctor's legacy-install plane
    "beadhive.config_partition",  # config.fleet_override_violations, on every config.load()
    "beadhive.dispatch_status",  # doctor._data_dispatch; pulls dispatch_log + _supervisor
    "beadhive.git_identity",  # doctor._disarmed_signing_gate_warnings
    "beadhive.host_lease",  # guard.primary_state, via doctor's not-primary warning
    "beadhive.setup",  # doctor._bd_dolt_fix_warnings (setup<->deps cycle: must stay deferred)
    # fastmcp's own three, deferred inside its request path the same way `tasks.routing` was.
    "fastmcp.apps.app",
    "fastmcp.server.providers.addressing",
    "fastmcp.server.providers.prefab_synthesis",
)


def _warm_serve_path_imports() -> None:
    """Import, at startup, every module the serve path would otherwise import mid-request.

    THE INCIDENT (2026-08-15/16). Every `bd_create` call against a long-lived `bh-mcp` failed
    with `No module named 'fastmcp.server.tasks.routing'` for 18h, while a freshly launched
    server was fine. The server process had been started on 2026-08-08 from a
    `~/.local/share/uv/tools/beadhive` env built on python3.13; a later `uv tool install`
    rebuilt that env on python3.11, which DELETES `lib/python3.13/` outright. Everything the
    process had already imported stayed resident and kept working — but fastmcp imports
    `tasks.routing` lazily, inside `Tool.run`, so the first tool call after the upgrade went to
    the filesystem for a tree that no longer existed. With MCP tools unusable, beads got filed
    through `bh bd create` on the command line instead, and markdown backticks in the prose were
    command substitution: `just push` and `just bump` ran.

    So the fault is not a version skew or a missing dependency — the module ships in every
    fastmcp in our range. It is that a deferred import makes a long-lived stdio server's code
    only PARTIALLY resident, while the environment underneath it is not stable: `uv tool
    install`, `uv sync` and a container rebuild all replace it in place. A process that serves
    the code it was started with is fine and expected; a process that serves *some* of it and
    404s the rest halfway through a session is not.

    Warming is not `except ImportError: pass` — nothing is caught. A genuinely missing module
    raises HERE, at startup, where the failure is visible and the server refuses to serve, rather
    than on some tool call hours later. Cost is a few already-installed imports.

    WHAT THE LIST COVERS, AND WHAT IT DELIBERATELY DOES NOT (bh-doz0n). The first cut warmed the
    shared spine only; snapshotting `sys.modules` around a full surface exercise after
    `build_server()` still found 19 modules importing mid-request — 10 ours. Measured, in a fresh
    process, after `build_server()` (~1150 ms):

        all 13 warmed together                          103 ms
        of which structlog's FIRST get_logger call        ~100 ms
        the 13 module bodies, once structlog is up       ~20 ms  (config_partition 15, wt_status 2)

    So the headline number is not the modules — it is structlog configuring itself the first time
    any module body calls `log.get_logger`, a cost this process pays on its first log line either
    way. Warming moves it to startup rather than adding it. Individually every module is 0.3-4 ms
    except `config_partition` (15 ms), which `config.load()` triggers on the first request anyway.
    That is cheap enough to warm all of them, which is what the list above does.

    TWO WERE HOISTED INSTEAD, because warming a lazy import is a workaround and moving it is a fix:

      * `beadhive.wt_status` — `worktree.py` imported it inside four function bodies. The module
        imports NOTHING but stdlib, so there was no cycle to break and no cost to defer; it is now
        a plain module-scope import in `worktree`, which is resident at startup. Zero runtime cost
        and nothing to remember on the next lazy call site.
      * `beadhive.role` — `hitch_plugin.seat_reports` reached into it for one private helper.
        `role` imports only `deps` + `run`, both already resident. Hoisted to module scope.

    The other eight kept their `from . import x` inside a function because the call site states a
    reason that still holds: `setup` <-> `deps` is a real cycle (deps derives its probe tables from
    setup), and `compose` / `host_lease` / `config_partition` are deferred to keep `install_plane`,
    `guard` and `config` — imported by nearly everything — import-light for the CLI paths that
    never touch them. Hoisting those trades this server's problem for a slower `bh` binary.

    SIX ARE STILL NOT WARMED, on purpose: `_strptime`, `encodings.idna`, `stringprep`,
    `anyio._backends[._asyncio]`, `ruamel.yaml.mergevalue`. Every one is a lazy import made BY
    stdlib or a vendored library inside its own code (`time.strptime`, the idna codec, anyio's
    backend dispatch, ruamel's resolver) — not by ours. Warming them means naming another project's
    private internals in our startup path and re-deriving the list on every dependency bump, to
    close a window that only opens when the interpreter's own tree has been deleted underneath a
    running process. That is the whack-a-mole this bead's design warned against; the root condition
    is bh-x55ux.6's to detect.
    """
    import importlib

    for name in _SERVE_PATH_DEFERRED:
        importlib.import_module(name)


def build_server():
    """Construct and return the bh `FastMCP` server with the complex-input tools wired.

    Raises `MCPUnavailable` (with an install hint) if the `fastmcp` extra is absent.
    Tools return structured (JSON-able) dicts; core exceptions map to `ToolError`s so
    the client gets a clean message rather than a stack trace.
    """
    # Alert subscriptions are scoped to this MCP server instance.  A fresh server must not
    # inherit a baseline observed by a previous in-process server/test session.
    global _alerts_fingerprint
    _alerts_fingerprint = None

    # `Context` binds the module global (declared here) so the stringified `ctx: Context` tool
    # annotations resolve against module globals when FastMCP introspects the schema; the other
    # imports stay local to build_server (still lazy).
    global Context, ToolError, ResourceError
    try:
        from fastmcp import Context, FastMCP
        from fastmcp.exceptions import ResourceError, ToolError
    except ImportError as exc:  # ModuleNotFoundError is a subclass
        raise MCPUnavailable(install_hint()) from exc

    _warm_serve_path_imports()

    mcp = FastMCP(config.BINARY_ALIAS)
    bindings = _handler_bindings()
    tool_plan, resource_plan = _registration_plan(bindings)
    for binding in tool_plan:
        _measured_tool(mcp, binding)
    for binding in resource_plan:
        _measured_resource(mcp, binding)
    return mcp


def _register_config_probes(_mcp, tool, resource):
    """Config / probe / doctor read-only resources."""

    @resource("probe.health")
    def probe_health():
        """Probe resource: returns service health. Proves registration; exercised in tests."""
        return {"status": "ok", "service": "bh"}

    @resource("config.show")
    def config_resource():
        """Config resource: returns the resolved config dict via config.load()."""
        return config.load()

    @resource("config.get")
    def config_key_resource(key: str):
        """Config key resource: returns the value of a dotted config key via config.get_value().

        Returns {ok, problems, value}. The key may contain dots (dotted config path) and is
        passed straight through to config.get_value without modification.
        """
        return config.get_value(key)

    # ---- doctor plane: structured workspace diagnostics ----------------------
    @resource("doctor", strict_bd=False)
    def doctor_resource():
        """Resource: structured `bh doctor` diagnostics (same data the text render consumes).

        Returns doctor.doctor_payload() as JSON — the config/providers/orgs/hives overview plus
        the inventory, disk_usage, fleet_health, worktrees, molecules, mcp, seats (hitch seat
        runnability — null when hitch is disabled/absent), observability, and warnings sections.
        By default (`doctor.skip_sections`) ``warnings`` and ``writer_fence`` are empty and the
        payload's ``skipped_sections`` map says they were NOT checked; it is not a clean result.
        Read-only; `bh doctor` renders from the same data builders, so this payload never drifts
        from the human output. Zero mutation.

        THE ONE RESOURCE THAT MUST NOT READ bd STRICTLY (``strict_bd=False``). Every other
        resource raises on an absent bd, because an empty-but-plausible payload is a lie about the
        operator's data (bh-fzh4h). Doctor is the exception in the exact sense `bd.json`'s own
        docstring names — "callers must keep working — `bh doctor`'s whole job is reporting on a
        broken seat". An absent bd is precisely the diagnosis doctor exists to deliver, so raising
        here would replace the finding with the failure to make it: the caller asked what is
        broken and would be told only that something is. MEASURED (bh-fzh4h): wrapping every
        resource strictly without this opt-out makes doctor raise.

        Doctor reports an absent bd IN BAND today only in the sense that its bd-derived sections
        come back empty; its `warnings` list does not name the binary. That gap is real and is
        deliberately NOT fixed here — filed separately rather than smuggled into this bead.
        """
        return doctor.doctor_payload()

    @resource("alerts.show")
    def alerts_resource():
        """Resource: active normalized alerts for harness steering.

        A successful read becomes the subscription baseline used to emit
        ``resources/updated`` only when a later MCP mutation changes the alert set.
        """
        rows = alerts.active()
        _observe_alerts(rows)
        return rows


def _register_plan_tools(_mcp, tool, resource):
    """Planning + work tools: plan_check / plan_file / work_refine / bd_create."""

    @tool("plan.check")
    def plan_check(spec: dict) -> dict:
        """Validate a molecule spec passed as a structured object (no temp YAML file).

        Runs the same schema + closed-dimension checks as `bh plan check`; returns the
        validation problems as JSON. `valid` is true iff `problems` is empty. The payload includes
        normalized complexity decisions (tier/score/source/provenance) and also carries the
        structured acceptance block the planner skill's drafting modes
        consume: `missing_acceptance` / `stubbed_acceptance` id lists, per-record
        `acceptance_problems` ({id, field, severity, message}), and stub `warnings` —
        acceptance text starting 'STUB:' is visible debt (a warning, never an error).
        """
        decisions = plan.compile_complexity_labels(spec)
        problems = plan.validate_molecule(spec, config.load())
        summary = molecule.acceptance_summary(spec.get("issues"))
        return {
            "valid": not problems,
            "problems": problems,
            "complexity": [decision.as_dict() for decision in decisions],
            **summary,
        }

    @tool("plan.file")
    async def plan_file(
        spec: dict, hive: str = "", dry_run: bool = False, ctx: Context = None
    ) -> dict:
        """File a molecule spec (structured object, no temp YAML) into a beads swarm.

        Validates first (invalid → ToolError carrying the problems); then, unless
        `dry_run`, creates the epic + child issues (deps + identity-triplet labels) in
        dependency order, builds the swarm, and opens the kickoff gate — returning the
        new epic id + counts. `dry_run` returns a structured preview and files nothing.
        On a real file it emits `resources/updated` for `beadhive://work/ready` + `beadhive://plan/list`.
        """
        cfg = config.load()
        cwd = registry.hive_dir_for(cfg, hive)
        try:
            decisions = plan.compile_complexity_labels(spec)
            problems = plan.validate_molecule(spec, cfg)
            if problems:
                raise molecule.MoleculeError(problems)
        except molecule.MoleculeError as exc:
            raise ToolError("invalid molecule spec: " + "; ".join(exc.problems)) from exc

        if dry_run:
            return {
                **_preview_payload(spec, cwd),
                "complexity": [decision.as_dict() for decision in decisions],
            }

        try:
            result = plan.file_molecule(spec, cwd, resolve_actor("", "", cwd=cwd), cfg)
        except plan.PlanError as exc:
            raise ToolError(str(exc)) from exc
        await _notify_updated(ctx, _mutation_notification_uris("plan.file"))
        await _notify_alerts_if_changed(ctx)
        return {
            "epic_id": result.epic_id,
            "issue_count": result.issue_count,
            "root_count": result.root_count,
            "complexity": [decision.as_dict() for decision in decisions],
        }

    @tool("work.refine")
    def work_refine(
        bead: str,
        squash_plan: dict | None = None,
        autosquash: bool = False,
        since: str = "",
        hive: str = "",
        dry_run: bool = False,
    ) -> dict:
        """Squash a bead branch's local checkpoint noise into conventional digests.

        Exactly one input mode: `squash_plan` (a structured {groups:[{keep,fold,…}]}
        plan), `autosquash` (fold fixup!/squash! markers), or `since` (fold <ref>..tip).
        Safe rewrite — backup branch + byte-identical gate; on any failure the branch is
        restored and a ToolError carries the messages + backup branch. `dry_run` returns
        the would-be subjects without touching git.
        """
        cfg = config.load()
        tmp_path = ""
        try:
            if squash_plan is not None:
                # refine_branch reads the plan from a path/stdin; serialize the structured
                # plan to a short-lived temp JSON so we reuse that seam (vs. reimplementing).
                fd, tmp_path = tempfile.mkstemp(suffix=".json", prefix="bh-refine-")
                with os.fdopen(fd, "w") as fh:
                    json.dump(squash_plan, fh)
            try:
                result = work.refine_branch(
                    cfg,
                    hive=hive,
                    bead=bead,
                    plan=tmp_path,
                    autosquash=autosquash,
                    since=since,
                    dry_run=dry_run,
                )
            except work.WorkError as exc:
                msg = "; ".join(exc.messages)
                if exc.backup:
                    msg += f" (restored from backup branch {exc.backup})"
                raise ToolError(msg) from exc
        finally:
            if tmp_path:
                os.unlink(tmp_path)
        return {
            "base": result.base,
            "dry_run": result.dry_run,
            "subjects": result.subjects,
            "backup": result.backup,
            "branch": result.branch,
            "log": result.log,
        }

    @tool("bd.create")
    async def bd_create(issues: list[dict], hive: str = "", ctx: Context = None) -> dict:
        """Batch-create beads from structured items (identity triplet auto-applied).

        Each item: {title (required), type, priority, description, acceptance, design,
        parent, labels[], deps[]}. Forwards to `bd.create_items` (which appends the
        provider/org/repo triplet + enforces label validity per bead) — the SAME core
        `bh bd create --json` runs, so the two shell-free transports cannot drift apart. Any
        failure aborts with a ToolError naming the offending item(s); reports the created titles
        on success and emits `resources/updated` for `beadhive://work/ready` +
        `beadhive://work/intake`.
        """
        cfg = config.load()
        cwd = registry.hive_dir_for(cfg, hive)
        created, failures = bd.create_items(issues, cwd)
        if failures:
            raise ToolError("bd_create failed for: " + "; ".join(failures))
        await _notify_updated(ctx, _mutation_notification_uris("bd.create"))
        await _notify_alerts_if_changed(ctx)
        return {"created": created, "count": len(created)}


def _register_hive_tools(_mcp, tool, resource):
    """Hive lifecycle tools + hive status/survey resources."""

    @tool("hive.list")
    def hive_list() -> dict:
        """List discoverable-but-unregistered repos under the known providers/orgs.

        Diffs git-workspace's tracked repos (read from `workspace-lock.toml` — already
        fetched, ZERO API calls) against the registered hives, returning
        `{candidates:[...], registered:[...]}` as `provider/org/repo` triplets. `candidates`
        are repos you could `bh hive add`; `registered` are the hives already in the registry.
        Backs `bh hive list --available`.
        """
        result = hive_services.hive_lifecycle_service().list(HiveListRequest(available=True))
        return {
            "candidates": list(result.discovery.candidates),
            "registered": list(result.discovery.registered),
        }

    @resource("hive.list")
    def hive_list_resource():
        """Resource: discoverable-but-unregistered repos (same payload as hive_list tool).

        Returns {candidates:[...], registered:[...]} as provider/org/repo triplets — a
        lock-file diff against the registered hives, zero API calls. Dual-exposed so
        tool-only clients remain unaffected.
        """
        result = hive_services.hive_lifecycle_service().list(HiveListRequest(available=True))
        return {
            "candidates": list(result.discovery.candidates),
            "registered": list(result.discovery.registered),
        }

    @tool("config.set")
    async def config_set(
        key: str,
        value: str | int | float | bool | list | dict,
        type: str = "",
        ctx: Context = None,
    ) -> dict:
        """Delta-apply one dotted config key to ~/.beadhive/config.yaml (the jpp4.1 core).

        Sets a single `key` per call; `value` carries the new value (a scalar, or a full
        list/map for structured keys). `type` is an optional coercion hint: `"json"` treats a
        string `value` as JSON source, `"string"` forces a literal string (no true/int
        coercion); omitted, a string gets the CLI's friendly coercion (`true|false`→bool,
        digits→int) while a non-string `value` round-trips exactly. Returns the core's
        `{ok, problems, old, new}` — a validation error (e.g. a bad `otel.protocol`) comes back
        as `ok=false` with `problems`, writing nothing, rather than raising. On a successful
        write it emits `resources/updated` for `beadhive://config` + `beadhive://config/{key}`.
        """
        if type == "json":
            raw, as_json = (value if isinstance(value, str) else json.dumps(value)), True
        elif type == "string":
            raw, as_json = json.dumps(str(value)), True
        elif isinstance(value, str):
            raw, as_json = value, False
        else:
            raw, as_json = json.dumps(value), True
        result = config.set_value(key, raw, as_json=as_json)
        if result.get("ok"):
            await _notify_updated(ctx, _mutation_notification_uris("config.set", key=key))
            await _notify_alerts_if_changed(ctx)
        return result

    @tool("hive.add")
    async def hive_add(
        provider: str,
        org: str,
        repo: str,
        prefix: str = "",
        kind: str = "",
        upstream: str = "",
        ctx: Context = None,
    ) -> dict:
        """Register a `provider/org/repo` triplet as a hive — registry-only (jpp4.2 `hive.add`).

        No cwd required and no `bd init` (the repo may be uncloned); when `prefix` is blank it is
        derived from the org code + repo. Returns the effective `{prefix, kind, registered}` read
        back from the registry. Use `bh hive rm` (CLI-only, destructive) to unregister. Emits
        `resources/updated` for `beadhive://hive/status`, `beadhive://hive/list`, `beadhive://hive/survey`.
        """
        _require_triplet("hive_add", provider, org, repo)
        result = hive_services.hive_lifecycle_service().register(
            RegisterHiveRequest(
                HiveIdentity(provider, org, repo),
                prefix=prefix,
                kind=kind,
                upstream=upstream,
            )
        )
        await _notify_updated(ctx, _mutation_notification_uris("hive.add"))
        await _notify_alerts_if_changed(ctx)
        return {
            "prefix": result.prefix,
            "kind": result.kind,
            "registered": result.registered,
        }

    @tool("hive.onboard")
    async def hive_onboard(
        provider: str,
        org: str,
        repo: str,
        clone_url: str = "",
        furnish: bool | None = None,
        claude: bool = False,
        skills: bool = False,
        observaloop: bool = False,
        ctx: Context = None,
    ) -> dict:
        """Onboard a hive end-to-end (the headline multi-step — jpp4.3 `hive.onboard`).

        Resolves `target = $GIT_WORKSPACE/provider/org/repo`; clones it down when absent and a
        `clone_url` is given (absent + no url → ToolError), runs the full `hive init` against the
        target, then syncs the hub. Default is ZERO-footprint (nothing tracked, nothing
        committed); `furnish=true` declares tracked in-repo AGF furniture (ownership-gated),
        and `claude`/`skills` imply it. Returns `{cloned, registered, prefix, synced,
        warnings[]}` and emits `resources/updated` for `beadhive://hive/status`,
        `beadhive://hive/list`, `beadhive://hive/survey`.
        """
        _require_triplet("hive_onboard", provider, org, repo)
        target = Path(workspace_root()) / provider / org / repo
        pre_exists = target.exists()
        if not pre_exists and not clone_url:
            raise ToolError(
                f"hive_onboard: {target} does not exist — pass clone_url to clone it down first"
            )
        result = hive_services.hive_lifecycle_service(
            workspace_root_resolver=workspace_root
        ).onboard(
            OnboardHiveRequest(
                HiveIdentity(provider, org, repo),
                clone_url=clone_url,
                furnish=furnish,
                claude=claude,
                skills=skills,
                observaloop=observaloop,
            )
        )
        await _notify_updated(ctx, _mutation_notification_uris("hive.onboard"))
        await _notify_alerts_if_changed(ctx)
        return {
            "cloned": result.cloned or not pre_exists,
            "registered": result.registered,
            "prefix": result.prefix,
            "synced": result.synced,
            "warnings": list(result.warnings),
        }

    @tool("hive.status")
    def hive_status() -> dict:
        """Richer workspace status view — fleet health (backs `bh hive status`).

        Returns `{candidates[], collisions[], violations[], hives[]}`: `candidates` are tracked-
        but-unregistered repos (zero-API lock-file diff, via `hive.available`); `collisions` are
        prefixes claimed by more than one hive; `violations` are required-org hives whose prefix
        breaks the `<code>-` convention; `hives` are the registered hives. The structured superset
        of `hive_list` — call that for just the add candidates.
        """
        result = hive_services.hive_lifecycle_service().status(HiveStatusRequest())
        return {
            "candidates": list(result.candidates),
            "collisions": list(result.collisions),
            "violations": list(result.violations),
            "hives": list(result.hives),
        }

    @resource("hive.status")
    def hive_status_resource():
        """Resource: richer workspace status view (same payload as hive_status tool).

        Returns {candidates[], collisions[], violations[], hives[]}: candidates are
        tracked-but-unregistered repos; collisions are prefixes claimed by more than one
        hive; violations are required-org hives whose prefix breaks the `<code>-` convention;
        hives are the registered hives. Dual-exposed so tool-only clients remain unaffected.
        """
        result = hive_services.hive_lifecycle_service().status(HiveStatusRequest())
        return {
            "candidates": list(result.candidates),
            "collisions": list(result.collisions),
            "violations": list(result.violations),
            "hives": list(result.hives),
        }

    @resource("hive.survey")
    def hives_survey_resource():
        """Resource: fleet onboarding table, one row per on-disk repo.

        Returns survey.collect_rows(cfg) as JSON — the same payload the survey
        command renders, but structured for MCP clients. Read-only; zero mutation.
        """
        return survey.collect_rows(config.load())


def _register_read_resources(_mcp, tool, resource):
    """Read-only resources: labels / worktrees / work / plans / hq planes."""
    # ---- labels plane -----------------------------------------------------------

    @resource("label.validate")
    def labels_validation_resource():
        """Resource: label validation findings as structured data (labels plane).

        Returns {has_violations, required_violations, issue_problems, db_ok}:
        has_violations is True iff any finding (registry or per-issue);
        required_violations are required-org prefix violations (registry.required_violations);
        issue_problems are per-bead label problems (validate._issue_checks);
        db_ok is False when bd is unreachable (per-issue checks were skipped).
        Assembled from validate.* + registry.required_violations; no new lint logic.
        """
        cfg = config.load()
        cwd = registry.hive_dir_for(cfg, hive="")
        issue_problems, db_ok = validate._issue_checks(cfg, cwd)
        rv = registry.required_violations(cfg)
        return {
            "has_violations": validate.has_violations(cfg, cwd),
            "required_violations": rv,
            "issue_problems": issue_problems,
            "db_ok": db_ok,
        }

    # ---- worktrees plane --------------------------------------------------------

    @resource("worktree.list")
    def worktrees_resource():
        """Resource: per-worktree classification status for all managed hives.

        Returns the same ``WtStatus`` list that ``bh worktree status --json`` emits,
        via the Typer-free ``worktree.status_rows()`` core — SAFE / ACTIVE / DIRTY /
        REVIEW / UNMERGED / LANDED_REBASED / RETAINED / SUPERSEDED / STALE /
        DETACHED / MERGED_ORPHAN / ABANDONED.
        Hub-scoped (all managed hives); zero mutation, read-only.
        """
        return [s.as_dict() for s in worktree.status_rows()]

    # ---- work plane -------------------------------------------------------------

    @resource("work.ready")
    def work_ready_resource():
        """Resource: ready (unblocked, dependency-ordered) beads for the current hive.

        Returns the same JSON as `bh work ready --json` via bd.json(["ready"], cwd) — the
        coordinator's most re-read dashboard. Resolves the hive cwd via registry.hive_dir_for so it
        targets the same directory the work.ready verb does. Returns an empty list when bd
        reports no ready beads or exits non-zero.
        """
        cfg = config.load()
        cwd = registry.hive_dir_for(cfg, hive="")
        return bd_cli.ready_rows(cwd) or []

    @resource("work.intake")
    def work_intake_resource():
        """Resource: untriaged intake inbox payload (same as `bh work intake --json`).

        Returns {rows, dupes}: rows are the open untriaged intake beads; dupes are the
        likely-duplicate pairs (mechanical dedup via `bd find-duplicates`). Changes as
        reports arrive — high pull, high signal.
        """
        cwd = registry.hive_dir_for(config.load(), "")
        return triage.intake_payload(cwd)

    @resource("work.intake-dupes")
    def work_intake_dupes_resource():
        """Resource: duplicate-pair candidates scoped to the current hive's intake queue.

        Returns the subset of mechanical-dedup pairs (via triage.find_dupes /
        triage.dupes_touching) where at least one side is an open intake bead — the
        same data the beadhive://work/intake 'dupes' field carries, exposed separately so
        clients can poll it cheaply without re-fetching the full intake rows. Returns
        an empty list when bd reports no pairs or exits non-zero.
        """
        cfg = config.load()
        cwd = registry.hive_dir_for(cfg, hive="")
        pairs = triage.find_dupes(cwd)
        rows = triage.list_intake(cwd)
        ids = [r.get("id") for r in rows]
        return triage.dupes_touching(pairs, ids)

    @resource("work.issue")
    def work_issue_resource(id: str):
        """Resource: single-bead lookup by id (template resource).

        Returns the normalized bead dict via bd.show — resolves bd's object-or-1-list
        shape. Returns None when the bead is not found. Resolves cwd via registry.hive_dir_for
        so it targets the same hive as the sibling work resources.
        """
        cwd = registry.hive_dir_for(config.load(), hive="")
        return bd.show(id, cwd, strict=True)

    @resource("work.show")
    def work_show_resource(id: str):
        """Resource: bead branch local history payload (template resource).

        Returns the same ``{base, max_commits, commits, gates}`` payload as
        ``bh work show --json`` via ``work_show.show_payload`` — the base commit SHA
        (7-char abbreviated), the configured commit limit, the flagged commit rows for
        ``base..branch`` of the named bead, and every gate touching the bead (id, kind,
        open/resolved status, reason snippet — open first). Resolves the hive via
        ``worktree.locate`` (hive="" → cwd default). Returns an empty commits list when
        the branch or integration base cannot be resolved.
        """
        cfg = config.load()
        entry, main, _target, branch = worktree.locate(cfg, "", id)
        return work_show.show_payload(cfg, entry, id, branch, main)

    @resource("work.schedule")
    def work_schedule_resource(epic: str):
        """Resource: cost-model dispatch plan for a molecule (template resource).

        Returns the same ``{groups, singletons, coordinators, max_depth}`` payload as
        ``bh work schedule --json`` via ``work.schedule_payload`` — groups are enriched
        with ``model`` (max tier across members) and coordinators carry their
        ``dispatch`` string.  Resolves the hive via ``worktree.locate`` (hive="" → cwd
        default).  Raises a ``ResourceError`` when the epic is not found in this hive.
        """
        cfg = config.load()
        entry, main, _target, _branch = worktree.locate(cfg, "", epic)
        try:
            return work.schedule_payload(epic, cfg, entry, main)
        except ValueError as exc:
            raise ResourceError(str(exc)) from exc

    # ---- plans plane ---------------------------------------------------------

    @resource("plan.list")
    def plans_resource():
        """Resource: swarm list for the current hive (planning-plane molecule list).

        Returns the same JSON as `bd swarm list --json` via bd.json(["swarm", "list"], cwd)
        — the coordinator's molecule dashboard. Resolves cwd via registry.hive_dir_for so it
        targets the same hive directory the plan verbs use. Returns None when bd exits
        non-zero or the output is not valid JSON.
        """
        cwd = registry.hive_dir_for(config.load(), hive="")
        return bd_cli.routes(cwd).swarm_list(strict=True)

    @resource("plan.status")
    def plan_resource(ref: str):
        """Resource: single molecule status by swarm ref (template resource).

        Returns the same JSON as `bd swarm status <ref> --json` via
        bd.json(["swarm", "status", ref], cwd). Resolves cwd via registry.hive_dir_for so it
        targets the same hive directory the plan verbs use. Returns None when the swarm
        ref is not found or bd exits non-zero.
        """
        cwd = registry.hive_dir_for(config.load(), hive="")
        return bd_cli.routes(cwd).swarm_status(ref, strict=True)

    # ---- hq plane ---------------------------------------------------------------

    @resource("hq.intake")
    def hq_intake_resource():
        """Resource: fleet-wide untriaged intake inbox, aggregated across the hub.

        Reads THE HUB (hub.hub_target) — this host's derived cross-hive aggregate. Since
        bh-89wxf.2 that is unconditionally the hub, never HQ: HQ holds only its own
        hq-prefixed beads, so a fleet-wide inbox read there would see one hive's worth.
        Returns the open intake:untriaged beads as a list via bd.json, or an empty list
        when the hub is absent or unavailable, rather than raising.
        """
        from .state import INTAKE_UNTRIAGED

        hub_dir, _prefix = hub.hub_target()
        if not (hub_dir / ".beads").is_dir():
            return []
        return (
            bd_cli.routes(hub_dir).issue_list(
                label=INTAKE_UNTRIAGED, status="open", strict=True, label_first=True
            )
            or []
        )


def _register_toolchain_surface(_mcp, tool, resource):
    """Toolchain plane (bh-d0kb, knowledge-only): list/show resources + the exec tool.

    The resources share the CLI's payload producers (toolchain.list_payload /
    show_payload) so `bh toolchain … --json` and the MCP shape never drift. They exist so
    an agent can DISCOVER a repo's entrypoints and SUGGEST config (validate_cmd, init
    rules) to the operator — bh never applies a template's suggestions automatically.
    """

    @resource("toolchain.list")
    def toolchain_list_resource():
        """Resource: declared toolchains + the effective template registry.

        Returns the same {declared, registry} payload as `bh toolchain list --json` via
        toolchain.list_payload — declared names (per-hive entry for cwd's hive > global
        worktrees.toolchain) and the registry (shipped built-ins overlaid with
        worktrees.toolchains). Knowledge-only metadata; zero mutation.
        """
        cfg = config.load()
        return toolchain.list_payload(cfg, registry.current_hive(cfg) or {})

    @resource("toolchain.show")
    def toolchain_show_resource(name: str):
        """Resource: one toolchain's entrypoint listing + suggestions (template resource).

        Returns the same payload as `bh toolchain show <name> --json` via
        toolchain.show_payload — runs the template's read-only entrypoints_cmd in the
        current hive's main clone and bundles {name, entrypoints_cmd, entrypoints,
        exit_code, suggestions:{init, validate_cmd}}. The suggestions are what an agent
        proposes to the operator, never applied by bh. Unknown name raises cleanly.
        """
        cfg = config.load()
        return toolchain.show_payload(cfg, name, registry.hive_dir_for(cfg, hive=""))

    @tool("toolchain.exec")
    def toolchain_exec(argv: list[str], hive: str = "") -> dict:
        """Invoke an entrypoint in the hive's main clone (backs `bh toolchain exec -- …`).

        Runs `argv` through bh's run() seam with the hive's main clone as cwd (`hive`
        selects a hive; blank targets cwd's hive) and returns {exit_code, stdout,
        stderr}. Refuses an empty argv. The exec seam for entrypoints an agent discovered
        via beadhive://toolchain/show/{name}.
        """
        cfg = config.load()
        try:
            res = toolchain.exec_entrypoint(argv, registry.hive_dir_for(cfg, hive), capture=True)
        except toolchain.ToolchainError as exc:
            raise ToolError(str(exc)) from exc
        return {
            "exit_code": res.returncode,
            "stdout": res.stdout or "",
            "stderr": res.stderr or "",
        }


def _handler_bindings() -> _HandlerBindings:
    """Collect the explicit operation-to-handler declarations without touching FastMCP.

    The declaration providers group related adapter bodies for readability; they cannot choose
    transport names, schemas, privilege, composites, or invalidations.  Construction consumes
    this one catalog and joins it to the canonical projections in :func:`_registration_plan`.
    """
    bindings = _HandlerBindings()
    for declare in (
        _register_config_probes,
        _register_plan_tools,
        _register_hive_tools,
        _register_read_resources,
        _register_toolchain_surface,
    ):
        declare(None, bindings.tool, bindings.resource)
    return bindings


def serve() -> None:
    """Run the bh MCP server over stdio (blocking). Raises `MCPUnavailable` if absent."""
    build_server().run()


def _init_stdio_telemetry_best_effort() -> dict:
    """Own generic telemetry for the standalone ``bh-mcp`` process.

    ``bh mcp serve`` enters through the CLI callback and calls :func:`serve` directly, so it keeps
    the CLI's existing provider ownership.  Only the installed console script calls :func:`main`
    and takes this path.  As with CLI telemetry, configuration and the worktree environment overlay
    are best-effort and can never prevent the stdio server from starting.
    """
    cfg: dict = {}
    try:
        cfg = config.load()
        from . import observaloop_env

        observaloop_env.load_worktree_env(cfg)
        otel.init(cfg)
    except Exception:
        pass
    return cfg


def _shutdown_stdio_telemetry_best_effort(cfg: dict) -> None:
    """Flush the standalone stdio provider within its configured finite budget."""
    timeout_seconds = 2.0
    try:
        timeout_seconds = config.otel_flush_timeout(cfg)
    except Exception:
        pass
    try:
        otel.shutdown(timeout_seconds=timeout_seconds)
    except Exception:
        pass


def main() -> int:
    """`bh-mcp` console-script entrypoint. Returns an exit code (0 ok, 1 unavailable)."""
    from . import fence_data

    fence_data.register()  # the product in-data fence resolver, before any guard path (bh-uz46l)
    cfg = _init_stdio_telemetry_best_effort()
    try:
        try:
            serve()
        except MCPUnavailable as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        return 0
    finally:
        _shutdown_stdio_telemetry_best_effort(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
