"""``bh host`` — the operator-facing surface for the fleet roster AND the host lease
(bh-ytbb.5, extended by bh-ytbb.13, bh-salu, bh-twc8.1, bh-twc8.2).

``init``/``list``/``show`` (bh-ytbb.5) are over the ``hosts/<host_id>.yaml`` manifests
bh-ytbb.3 defined in Factory HQ (:mod:`beadhive.hosts`): ``init`` mints/writes THIS host's
own manifest, ``list`` renders every manifest in HQ, ``show`` details one.

``lease adopt``/``lease release`` (bh-ytbb.13, regrouped by bh-onm1) are the operator verbs over
the **host lease** (:mod:`beadhive.host_lease`, :mod:`beadhive.host_adopt`) — the CLI's first
wiring of those already-landed primitives. ``adopt`` becomes primary for a hive (two-phase: the
hive's own epoch fence first, then HQ's lease — :mod:`beadhive.host_adopt`). ``release`` yields
THIS host's own lease for one hive; ``release --all`` does every hive this host currently holds
in one pass — the lease-bookkeeping half of ``docs/CONTROL-PLANE.md``'s
pack-up-before-host-switch ritual (the data half stays ``bh hive sync-remote --all``).

They live under a ``lease`` subgroup because their OBJECT is a lease, not the host: every other
``bh host`` verb acts on this machine's own existence in the fleet, while these act on a
renewable, time-bounded claim over a hive. Flat, ``host release`` sat three rows from
``host retire`` and read as its milder synonym, when in fact one is reversible and the other
terminal — and ``host adopt <hive>`` silently took a HIVE argument in a group whose every other
verb takes a host_id or nothing. See the verb model in
``docs/design/cli-mcp-naming-conventions-adr.md`` §5b-i. The flat spellings stay registered as
hidden aliases.

``rm`` (bh-salu; spelled ``remove`` until bh-2v6d) drops a manifest from HQ — ``host_id``
is minted once by ``bh config init`` and never regenerated or synced
(:mod:`beadhive.host`'s module docstring), so a wiped-and-rebuilt host comes back under a
DIFFERENT identity and its old manifest never goes away on its own. Deliberately gated so it
cannot silently evict a live machine — see :func:`rm_cmd`.

``list`` is ALSO the visibility answer for lease state — per-hive held/expiring/free, with
holder, via ``--lease-hive`` (deliberately not the reserved ``--hive`` — see :func:`list_cmd`).
bh-ytbb.5 built :func:`render_table` generic FOR exactly this
(already-assembled row dicts + a ``(row key, header)`` column spec, rather than reaching into
a :class:`HostManifest` itself) so this extension adds a ``lease`` key to rows built the SAME
way and an extended column spec, without restructuring :func:`render_table` or
:func:`list_payload`. bh-salu reuses the SAME seam again for a ``STALE`` column (see
:func:`_stale_after`) rather than a third bespoke rendering path.

No ``last_seen``/``updated_at`` field exists on the manifest schema — bh-ytbb.3 deliberately
left it off (open question flagged for this exact bead). Rather than re-touch that landed
schema, "last-seen" here is derived from the manifest FILE's mtime (:func:`_last_seen`): it
IS a ref on disk, so reading its mtime keeps the "reading refs, not running a daemon" framing
intact with zero schema change.

``provision`` (bh-twc8.1, :mod:`beadhive.host_provision`) mechanizes the whole hand-assembled
new-host adoption path — ``setup check`` -> ``config init`` -> ``git workspace update`` ->
``hq.remote`` -> ``hq clone`` -> ``host init`` -> per-hive bead sync -> permission fix -> a
verifying gate — as
one idempotent, resumable verb. This module's own :func:`ensure_manifest` is the extraction
``host_provision``'s ``host init`` step reuses (the exact ``init`` mechanics, no CLI layer);
the command itself just wraps :func:`beadhive.host_provision.provision`.
"""

from __future__ import annotations

import asyncio
import json
import platform
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer

from . import (
    agent_run_summary_reader,
    config,
    dispatch_hive_run,
    dispatch_log,
    dispatch_loop_owner,
    dispatch_status,
    dispatch_supervisor,
    git_identity,
    gitref,
    guard,
    host,
    host_adopt,
    host_fence,
    host_heartbeat,
    host_lease,
    hq,
    jsonout,
    otel,
    registry,
    self_placement,
)
from . import fleet_roster as hosts
from .heartbeat_report import register as _register_heartbeat_reports

app = typer.Typer(
    no_args_is_help=True,
    help=f"{config.BINARY_ALIAS} fleet roster: this host's manifest in Factory HQ.",
)


_register_heartbeat_reports(app)


def daemon_setup_advisories() -> list[dict[str, str]]:
    """Supply daemon diagnostics to setup without reversing setup's import boundary."""
    from . import daemon_supervisor

    return daemon_supervisor.setup_advisories()


# `bh host lease <verb>` (bh-onm1). The lease verbs act on a HIVE LEASE, not on the host — a
# different object from every other `bh host` verb, and a different axis from the removal
# vocabulary (see the verb model in docs/design/cli-mcp-naming-conventions-adr.md §5b-i).
# Flat `bh host adopt|release|packup` stay registered as hidden aliases so landed scripts and
# docs keep working; `packup` is `release --all` under convention 1 (fan-out is a flag).
lease_app = typer.Typer(
    no_args_is_help=True,
    help="hive leases THIS host holds — the renewable claim, not the host itself.",
)
app.add_typer(lease_app, name="lease")

# `bh host dispatch <verb>` (bh-e7r9q.5) — the operator surface for UNATTENDED dispatch: a
# supervised, restart-on-crash `bh host dispatch run --hive <hive>` per hive, installed via
# `beadhive.dispatch_supervisor`. Sibling of `lease` for the same reason `host adopt` and
# `host dispatch enable` are adjacent in the naming ADR: enable REQUIRES a held lease, so the
# precondition is visible as a nearby command rather than an opaque error.
dispatch_app = typer.Typer(
    no_args_is_help=True,
    help="unattended dispatch supervision — enable/disable/status/logs/runs per hive.",
)
app.add_typer(dispatch_app, name="dispatch")

# `bh host daemon` is the local singleton network runtime.  Keep its implementation import
# lazy: ordinary host/CLI and MCP-stdio paths must remain daemon-independent and must not import
# Starlette/Uvicorn merely because this command group is registered.
daemon_app = typer.Typer(
    no_args_is_help=True,
    help="the explicitly configured singleton Beadhive host daemon",
)
app.add_typer(daemon_app, name="daemon")

# `bh host beads <verb>` (bh-bwnys.4) — the host runtime's ownership of ONE supervised loopback
# `bd serve` per server-mode hive (docs/spikes/bh-ie41e.5-bd-serve-adoption-decision.md). Hive-
# scoped like `host dispatch` (`--hive`, cwd default); `--all` only on the aggregate `status`
# read. Implementation in `beadhive.host_beads`, which resolves the Beads client lazily.
beads_app = typer.Typer(
    no_args_is_help=True,
    help="the supervised Beads API service (bd serve): one per server-mode hive, loopback only.",
)
app.add_typer(beads_app, name="beads")

# `bh host runtime <verb>` (bh-vukgy5; host runtime ADR, docs/HOST-RUNTIME.md) — the release
# store under $BH_HOME: `stage` builds and seals releases/<v> (Python); status, switch, confirm,
# rollback and prune are thin wrappers over `$BH_HOME/launcher/bh-host-launch` (Rust ADR A13),
# deleted when the native-ownership table routes them natively; `launcher-restore` (bh-luz16s) is
# Python so it works when the launcher cannot start. `adopt` / `unadopt` (bh-2x5kma) move the
# daemon unit onto the launcher and back. `bh host release` is taken by the hidden lease alias,
# hence `runtime`.
runtime_app = typer.Typer(
    no_args_is_help=True,
    help=(
        "this host's release store: stage a release, switch current, confirm, roll back, "
        "prune, restore the previous launcher, adopt or unadopt the daemon unit."
    ),
)
app.add_typer(runtime_app, name="runtime")

# `bh host quiesce on|off|status` (bh-d1d87j) — host quiet mode: one state file under the bh home
# that `bh work check|submit|merge|finish` and the `just attest` recipes refuse to start under,
# while runs already in flight finish. Implementation in
# `beadhive.modules.work.application.host_quiesce`.
quiesce_app = typer.Typer(
    no_args_is_help=True,
    help="host quiet mode: refuse new validation (check, submit, merge, finish, attest) here.",
)
app.add_typer(quiesce_app, name="quiesce")


_cli_telemetry_initializer: Callable[[], None] | None = None
_cli_command_instrumenter: Callable[..., None] | None = None


def configure_cli_telemetry(
    initializer: Callable[[], None],
    instrumenter: Callable[..., None],
) -> None:
    """Inject root-CLI telemetry without coupling the host command module back to ``cli``."""
    global _cli_telemetry_initializer, _cli_command_instrumenter
    _cli_telemetry_initializer = initializer
    _cli_command_instrumenter = instrumenter


def _init_deferred_cli_telemetry(ctx: typer.Context) -> None:
    """Complete root telemetry deferral for every ``host`` command except daemon ``serve``."""
    if _cli_telemetry_initializer is not None:
        _cli_telemetry_initializer()
    if _cli_command_instrumenter is not None:
        _cli_command_instrumenter(ctx, command_name="host")


@app.callback()
def _host_root(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand != "daemon":
        _init_deferred_cli_telemetry(ctx)


@daemon_app.callback()
def _daemon_root(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand != "serve":
        _init_deferred_cli_telemetry(ctx)


_AS_JSON = typer.Option(False, "--json", help="machine payload (as_json)")
_FORCE = typer.Option(False, "-f", "--force", help="overwrite an existing manifest")
_REMOTE_ONLY_HIVE = typer.Option(
    None,
    "--remote-only-hive",
    help="hive prefix intentionally not cloned on this host (repeatable; use with --force)",
)
_HIVE_ARG = typer.Argument(
    ..., metavar="<hive>", help="hive id — prefix / org/repo / full triplet (see `bh hive list`)"
)
_HIVE_ARG_OPT = typer.Argument(
    None, metavar="[<hive>]", help="hive id — omit only with --all (see `bh hive list`)"
)
_ALL_HELD = typer.Option(False, "--all", help="every hive THIS host currently holds")

# ---- `bh host dispatch` flags — validated against docs/design/cli-mcp-naming-conventions-adr.md:
# `--hive` is hive-scoped (defaults to cwd's hive, no short flag), `--all` is a legitimate
# AGGREGATE READ on `status` and FORBIDDEN on the per-entity mutations `enable`/`disable`.
_DISPATCH_HIVE = typer.Option("", "--hive", help="hive id (defaults to cwd's hive)")
_DISPATCH_ALL_STATUS = typer.Option(False, "--all", help="every hive on this host (status only)")
# `enable`/`disable` DECLARE NO `--all`. An option advertised in `--help` whose own help text
# says it is invalid is worse than the refusal it was trying to be friendly about: Typer's
# built-in "No such option: --all" is unambiguous, arrives before any work is done, and cannot
# drift out of sync with the handler. `tests/test_host_cli.py` asserts that Typer error.
_DISPATCH_LOGS_LINES = typer.Option(
    200,
    "-n",
    "--limit",
    help="how many recent records to show",
)


# ---- `bh host daemon` ---------------------------------------------------------


@daemon_app.command("serve", help="run the configured foreground host daemon")
def daemon_serve(
    listener_host: str | None = typer.Option(
        None, "--host", help="override configured literal listener address"
    ),
    listener_port: int | None = typer.Option(
        None, "--port", help="override configured listener TCP port"
    ),
    shutdown_budget: float | None = typer.Option(
        None,
        "--shutdown-budget",
        min=0.001,
        help="override configured finite graceful-shutdown budget in seconds",
    ),
) -> None:
    from . import daemon_state_broker, host_daemon
    from .daemon_config import DaemonConfigurationError

    try:
        host_daemon.serve(
            listener_host=listener_host,
            listener_port=listener_port,
            shutdown_budget=shutdown_budget,
            state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host,
        )
    except (host_daemon.DaemonError, DaemonConfigurationError) as exc:
        # Named, with its remedy (e.g. a missing verifier's provisioning recipe, bh-resac).
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from exc


@daemon_app.command("status", help="verify singleton, host, and daemon-incarnation identity")
def daemon_status_cmd(
    as_json: bool = typer.Option(False, "--json", help="machine-readable status payload"),
) -> None:
    from . import daemon_supervisor

    try:
        status = daemon_supervisor.daemon_service_status()
    except (
        daemon_supervisor.SupervisorError,
        FileNotFoundError,
        KeyError,
        ValueError,
    ) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from exc
    payload = status.payload()
    if as_json:
        typer.echo(json.dumps(payload, sort_keys=True))
    else:
        typer.echo(f"{status.state}: {status.readiness.detail}")
        typer.echo(
            f"  singleton: {'held' if status.local.running else 'free'}; "
            f"control: {'verified' if status.local.verified else status.local.state}"
        )
        if status.listener.host is not None:
            reachability = "reachable" if status.listener.reachable else "unverified"
            typer.echo(
                f"  listener: {status.listener.host}:{status.listener.port} ({reachability})"
            )
        identity = payload["identity"]
        typer.echo(f"  expected host: {identity['expected_host_id']}")
        typer.echo(f"  reported host: {identity['reported_host_id'] or 'unavailable'}")
        typer.echo(f"  expected instance: {identity['expected_instance_id'] or 'unavailable'}")
        typer.echo(f"  reported instance: {identity['reported_instance_id'] or 'unavailable'}")
        readiness = payload["readiness"]
        typer.echo(
            f"  readiness: {readiness['state']}; acceptingWork={readiness['accepting_work']}; "
            f"authenticated={readiness['authenticated']}; "
            f"reason={readiness['reason_code'] or 'none'}; retryable={readiness['retryable']}"
        )
        typer.echo("  dependencies:")
        for dependency in readiness["dependencies"]:
            typer.echo(
                f"    {dependency['name']}: {dependency['status']} "
                f"(reason: {dependency['reason_code'] or 'none'})"
            )
        typer.echo(
            f"  supervisor: {status.supervisor.backend} "
            f"({status.supervisor.capability}) — {status.supervisor.detail}"
        )
        if status.supervisor.handoff:
            typer.echo(f"  lifecycle handoff: {status.supervisor.handoff}")
        typer.echo(f"  logs: {status.supervisor.logs_command}")


def _daemon_lifecycle(action: str, *, as_json: bool) -> None:
    """Run one explicit daemon lifecycle mutation through the per-key supervisor seam."""
    from . import daemon_supervisor

    try:
        state = daemon_supervisor.run_lifecycle(action)  # type: ignore[arg-type]
    except (
        daemon_supervisor.SupervisorError,
        FileNotFoundError,
        KeyError,
        ValueError,
    ) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from exc
    payload = state.payload()
    if as_json:
        typer.echo(json.dumps(payload, sort_keys=True))
    else:
        typer.echo(f"{action}: {state.detail}")


@daemon_app.command(
    "install",
    help="request install from a managing backend; detect-only backends fail explicitly",
)
def daemon_install(
    as_json: bool = typer.Option(False, "--json", help="machine-readable supervisor state"),
) -> None:
    _daemon_lifecycle("install", as_json=as_json)


@daemon_app.command(
    "start",
    help="request idempotent start from a managing backend; detect-only backends fail",
)
def daemon_start(
    as_json: bool = typer.Option(False, "--json", help="machine-readable supervisor state"),
) -> None:
    _daemon_lifecycle("start", as_json=as_json)


@daemon_app.command(
    "stop",
    help="request idempotent stop from a managing backend; detect-only backends fail",
)
def daemon_stop(
    as_json: bool = typer.Option(False, "--json", help="machine-readable supervisor state"),
) -> None:
    _daemon_lifecycle("stop", as_json=as_json)


@daemon_app.command("remove", hidden=True)
@daemon_app.command(
    "rm",
    help="request removal from a managing backend; detect-only backends fail explicitly",
)
def daemon_remove(
    as_json: bool = typer.Option(False, "--json", help="machine-readable supervisor state"),
) -> None:
    _daemon_lifecycle("remove", as_json=as_json)


# ---- `bh host beads` ----------------------------------------------------------

_BEADS_HIVE = typer.Option("", "--hive", help="hive id (defaults to cwd's hive)")


def _beads_spec(hive: str):
    """The hive's service spec, or a clean ``✗`` exit for a hive this path cannot serve."""
    from . import host_beads

    try:
        return host_beads.spec_for_hive(config.load(), hive)
    except (host_beads.HiveNotServable, KeyError, ValueError) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None


def _beads_fail(exc: Exception) -> typer.Exit:
    typer.echo(f"✗ {exc}", err=True)
    return typer.Exit(1)


def _echo_ladder(hive: str, spec, service, exc: Exception) -> None:
    """Print the recovery ladder after a refused start, naming the failed check."""
    from . import host_beads

    try:
        current = service.status(spec)
        state, detail = current.state, current.detail
    except Exception:  # noqa: BLE001 — diagnosis must never mask the refusal itself
        state, detail = "", ""
    if state == "running":
        return
    typer.echo("recover with:", err=True)
    for line in host_beads.remediation_ladder(hive, state, detail):
        typer.echo(line, err=True)


def _beads_record_line(record) -> str:
    return (
        f"{record.url} (pid {record.pid}, bd {record.bd_version or '?'}, "
        f"supervisor {record.supervisor}, since {record.started_at})"
    )


@beads_app.command("start", help="start the hive's bd serve if not already verified running.")
@otel.trace_verb("host.beads.start")
def beads_start_cmd(hive: str = _BEADS_HIVE, as_json: bool = _AS_JSON) -> None:
    """Idempotent: a verified running service is reported, never duplicated. The service is
    detached (it outlives this command); ``bh host beads stop`` ends it. Readiness is proven by
    the same context negotiation every client performs before the record is published."""
    from . import host_beads

    spec = _beads_spec(hive)
    service = host_beads.service_module()
    try:
        outcome = service.start(spec)
    except (service.ServiceError, OSError, ValueError) as exc:
        failed = _beads_fail(exc)
        _echo_ladder(spec.workspace, spec, service, exc)
        raise failed from None
    if as_json:
        jsonout.emit(
            {
                "hive": spec.workspace,
                "started": outcome.started,
                "readiness_seconds": round(outcome.readiness_seconds, 3),
                "record": outcome.record.payload(),
            }
        )
        return
    if outcome.started:
        typer.echo(
            f"✓ bd serve for {spec.workspace} ready in {outcome.readiness_seconds:.2f}s at "
            f"{_beads_record_line(outcome.record)}"
        )
    else:
        typer.echo(
            f"✓ bd serve for {spec.workspace} already running at "
            f"{_beads_record_line(outcome.record)}"
        )


@beads_app.command("stop", help="SIGTERM the hive's bd serve and retract its endpoint record.")
@otel.trace_verb("host.beads.stop")
def beads_stop_cmd(hive: str = _BEADS_HIVE, as_json: bool = _AS_JSON) -> None:
    """Idempotent. A service kept alive by the host daemon is refused with the command that
    releases it (``disable``); a foreground ``run`` supervisor is signalled instead of its child
    so it does not restart it."""
    from . import host_beads

    spec = _beads_spec(hive)
    service = host_beads.service_module()
    try:
        outcome = service.stop(spec)
    except service.ServiceOwned as exc:
        typer.echo(
            f"✗ {exc}; release it with `{config.BINARY_ALIAS} host beads disable "
            f"--hive {spec.workspace}`",
            err=True,
        )
        raise typer.Exit(1) from None
    except (service.ServiceError, OSError) as exc:
        raise _beads_fail(exc) from None
    if as_json:
        jsonout.emit(
            {
                "hive": spec.workspace,
                "state_before": outcome.state_before,
                "pid": outcome.pid,
                "signalled": outcome.signalled,
                "detail": outcome.detail,
            }
        )
        return
    typer.echo(f"✓ {spec.workspace}: {outcome.detail}")


@beads_app.command(
    "status", help="absent / stale / mismatch / unready / running (context-verified) per hive."
)
@otel.trace_verb("host.beads.status")
def beads_status_cmd(
    hive: str = _BEADS_HIVE,
    all_hives: bool = typer.Option(
        False, "--all", help="every hive with a published service or intent (status only)"
    ),
    as_json: bool = _AS_JSON,
) -> None:
    """Exit 0 only when every reported service is verified running; 1 otherwise, so scripts
    and health checks can gate on it."""
    from . import host_beads

    cfg = config.load()
    if all_hives:
        hives = list(host_beads.iter_published(host_beads.runtime_root()))
    else:
        try:
            hives = [host_beads.locate(cfg, hive)[1]]
        except (host_beads.HiveNotServable, KeyError, ValueError) as exc:
            raise _beads_fail(exc) from None
    rows: list[dict] = []
    for key in hives:
        try:
            spec = host_beads.spec_for_hive(cfg, key)
        except (host_beads.HiveNotServable, KeyError, ValueError) as exc:
            rows.append({"hive": key, "state": "unservable", "detail": str(exc), "record": None})
            continue
        current = host_beads.service_module().status(spec)
        supervision = host_beads.supervision_status(spec)
        payload = current.payload()
        if supervision and current.state != "running":
            payload["detail"] = (
                f"{payload['detail']}; daemon {supervision['state']}: {supervision['detail']}"
            )
        rows.append(
            {
                "hive": key,
                "supervised_by_daemon": host_beads.is_enabled(spec),
                "supervision": supervision,
                **payload,
            }
        )
    healthy = bool(rows) and all(row["state"] == "running" for row in rows)
    if as_json:
        jsonout.emit({"hives": rows} if all_hives else rows[0])
    elif not rows:
        typer.echo("(no Beads API services published on this host)")
    else:
        for row in rows:
            supervised = " [daemon-supervised]" if row.get("supervised_by_daemon") else ""
            typer.echo(f"{row['hive']:40} {row['state']:10} {row['detail']}{supervised}")
            if row["state"] != "running" and row["state"] != "unservable":
                typer.echo(f"  start it with `{host_beads.start_command(row['hive'])}`")
                if row["state"] in ("stale", "mismatch", "unready"):
                    for line in host_beads.remediation_ladder(
                        row["hive"], row["state"], row["detail"]
                    ):
                        typer.echo(line)
    if not healthy:
        raise typer.Exit(1)


@beads_app.command(
    "run", help="foreground supervisor: keep the hive's bd serve alive until SIGTERM."
)
@otel.trace_verb("host.beads.run")
def beads_run_cmd(hive: str = _BEADS_HIVE) -> None:
    """The owner shape any service manager can run as its main process: starts (or adopts) the
    service, restarts it with bounded exponential backoff after a crash, gives up after five
    consecutive failures (exit 1), and on SIGTERM/SIGINT/SIGHUP stops its child gracefully and
    retracts the endpoint record (exit 0)."""
    import signal
    import threading

    from . import host_beads

    spec = _beads_spec(hive)
    service = host_beads.service_module()
    supervisor = service.ServiceSupervisor(spec, kind="foreground")
    stopping = threading.Event()

    def _request_stop(_signum, _frame) -> None:
        stopping.set()

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, _request_stop)
    last = ""
    try:
        while not stopping.is_set():
            snapshot = supervisor.tick()
            if snapshot.detail != last:
                typer.echo(f"{spec.workspace}: {snapshot.state} — {snapshot.detail}", err=True)
                last = snapshot.detail
            if snapshot.state == "failed":
                raise typer.Exit(1)
            stopping.wait(1.0)
    finally:
        supervisor.shutdown()
    typer.echo(f"{spec.workspace}: stopped", err=True)


@beads_app.command(
    "enable", help="have the host daemon supervise the hive's bd serve (durable intent)."
)
@otel.trace_verb("host.beads.enable")
def beads_enable_cmd(hive: str = _BEADS_HIVE, as_json: bool = _AS_JSON) -> None:
    """Idempotent. A running host daemon picks the intent up within seconds and starts (or
    adopts) the service as its child, restarting it with bounded backoff; a daemon started later
    honors it at startup. No ``--all``: switching services on fleet-wide is a per-hive choice."""
    from . import host_beads

    spec = _beads_spec(hive)
    intent = host_beads.enable(spec)
    if as_json:
        jsonout.emit({"hive": spec.workspace, "enabled": True, "intent": str(intent)})
        return
    typer.echo(f"✓ host daemon will supervise bd serve for {spec.workspace} ({intent})")


@beads_app.command("disable", help="withdraw host-daemon supervision; the daemon stops it.")
@otel.trace_verb("host.beads.disable")
def beads_disable_cmd(hive: str = _BEADS_HIVE, as_json: bool = _AS_JSON) -> None:
    """Idempotent. A running daemon stops its child (SIGTERM) on its next pass."""
    from . import host_beads

    spec = _beads_spec(hive)
    existed = host_beads.disable(spec)
    if as_json:
        jsonout.emit({"hive": spec.workspace, "enabled": False, "changed": existed})
        return
    typer.echo(
        f"✓ host daemon supervision {'withdrawn' if existed else 'was not enabled'} for "
        f"{spec.workspace}"
    )


# ---- local machine facts -----------------------------------------------------


def _local_os_arch() -> tuple[str, str]:
    """``(os, arch)`` derived from the running Python's ``platform`` info — lowercased to
    match the manifest schema's own examples (``darwin``/``linux``/``windows``,
    ``arm64``/``x86_64``)."""
    return platform.system().lower(), platform.machine().lower()


def _last_seen(path: Path) -> str:
    """Human-facing "last-seen" for one manifest: its FILE mtime — local-zone ISO-8601,
    seconds precision (matches :mod:`beadhive.worktree`'s validation-verdict timestamp
    convention). Never a schema field; see module docstring."""
    if config.fleet_sql_selected():
        return "unknown"  # a committed document has no local file mtime
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")


def _stale_after(cfg: dict) -> float:
    """Seconds after which a manifest's last-seen mtime reads as "stale" (``bh host list``'s
    STALE column) or blocks ``bh host rm`` without ``--force`` (the target is plausibly
    still alive): the LONGEST tenure any host role's lease can hold —
    ``host.lease.ttl`` (default 1800s) scaled by the biggest entry in
    :data:`beadhive.host_lease.ROLE_TTL_SCALE` (``executor``'s 4x ⇒ 7200s/2h by
    default). One number shared by both surfaces, rather than two independently-tuned
    thresholds that could disagree about what "recent" means."""
    return config.host_lease_ttl(cfg) * max(host_lease.ROLE_TTL_SCALE.values())


def _is_stale(path: Path, threshold: float, *, at: float | None = None) -> bool:
    """Whether ``path`` (a manifest file) hasn't been touched more recently than
    ``threshold`` seconds ago."""
    if config.fleet_sql_selected():
        return True  # no local mtime is evidence of liveness
    now = at if at is not None else time.time()
    return (now - path.stat().st_mtime) > threshold


# ---- roster: enumerate + render -----------------------------------------------


def iter_manifests(hq_dir: Path) -> list[tuple[hosts.HostManifest, Path]]:
    """Every manifest under ``hq_dir``'s ``hosts/`` dir (glob ``*.yaml``), loaded +
    validated, paired with its own path (:func:`_last_seen` reads its mtime). Sorted by
    ``host_id`` for a stable rendering order. A malformed manifest is skipped — with a
    warning on stderr — rather than aborting the whole roster read; one broken host must
    not black out visibility into every other one."""
    out: list[tuple[hosts.HostManifest, Path]] = []
    for p in hosts.manifest_paths(hq_dir):
        try:
            out.append((hosts.load(hq_dir, p.stem), p))
        except hosts.ManifestError as exc:
            typer.echo(f"⚠ skipping {p}: {exc}", err=True)
    return out


def manifest_row(
    manifest: hosts.HostManifest, path: Path, *, stale: bool = False, last_seen: str | None = None
) -> dict[str, object]:
    """One roster row's base fields. A dict, not a tuple/dataclass, on purpose: a later
    caller (bh-ytbb.13) builds its OWN rows the same way — this manifest-only dict plus an
    extra lease-state key — and passes an extended column spec to :func:`render_table`
    without this function or that one changing shape. ``stale`` (bh-salu) is precomputed by
    the caller (:func:`list_payload`) against :func:`_stale_after`'s shared threshold, so this
    function stays a pure dict-builder with no config/clock dependency of its own."""
    return {
        "host_id": manifest.host_id,
        "label": manifest.label,
        "role": manifest.role,
        "frame_id": manifest.frame_id,
        "state": manifest.state,
        "release": manifest.release.model_dump(mode="json") if manifest.release else None,
        "capabilities": (
            manifest.capabilities.model_dump(mode="json") if manifest.capabilities else None
        ),
        "last_seen": _last_seen(path) if last_seen is None else last_seen,
        "stale": "stale" if stale else "",
    }


# The column spec `list` renders today. Exported so a later caller can extend it
# (`(*BASE_COLUMNS, ("lease", "LEASE"))`) instead of hard-coding a fresh tuple.
BASE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("host_id", "HOST_ID"),
    ("label", "LABEL"),
    ("role", "ROLE"),
    ("frame_id", "FRAME_ID"),
    ("state", "STATE"),
    ("release", "RELEASE"),
    ("capabilities", "CAPABILITIES"),
    ("last_seen", "LAST_SEEN"),
    ("stale", "STALE"),
    ("heartbeat_status", "HEARTBEAT"),
    ("heartbeat_verified", "VERIFIED"),
    ("heartbeat_age", "BEAT_AGE"),
    ("heartbeat_age_basis", "AGE_BASIS"),
    ("heartbeat_candidate", "CANDIDATE"),
    ("liveness_source", "LIVENESS"),
)


def render_table(rows: Sequence[dict[str, object]], columns: Sequence[tuple[str, str]]) -> str:
    """Render already-assembled row dicts against a ``(row key, header)`` column spec as a
    padded plain-text table. Generic on purpose — the seam a later caller (bh-ytbb.13) uses
    to add a lease-state column: it builds rows + an extended `columns` tuple and calls this
    same function, never reaching into a :class:`HostManifest` here. Missing keys render
    blank rather than raising, so a heterogeneous row set (e.g. some hosts have no lease
    row yet) still renders."""
    if not rows:
        return "(no hosts registered)"

    def _cell(value: object) -> str:
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, separators=(",", ":"))
        return str(value)

    widths = {
        key: max(len(header), *(len(_cell(row.get(key))) for row in rows))
        for key, header in columns
    }

    def _line(values: dict[str, object]) -> str:
        return "  ".join(f"{_cell(values.get(key)):<{widths[key]}}" for key, _h in columns)

    lines = [_line(dict(columns))]
    lines.extend(_line(row) for row in rows)
    return "\n".join(lines)


# ---- verbs ---------------------------------------------------------------------


class FrameManifestError(ValueError):
    """A frame role lacks an explicit input its manifest needs; the message names the key."""


def frame_manifest_fields(*, instance_ref: str = "", arch: str) -> dict[str, object]:
    """The frame-only manifest fields open admission requires (``hq_open_admission.request``).

    ``{}`` when this host has no ``host.frame_id`` (not a frame). Otherwise: ``frame_id`` from
    ``host.frame_id``, ``instance_ref`` from the flag else ``host.instance_ref`` (never inferred),
    ``release`` from :func:`release_measurement.installed_release` (the heartbeat's source), and
    ``capabilities`` from the explicit ``host.frame.capabilities.*`` keys plus the machine's
    `arch`, and ``beadyard_id`` from ``hq.beadyard_id`` (required on the api
    route, as :func:`beadhive.hq_port.configured_route` resolves it).
    Anything missing is refused naming its key."""
    frame_id = host.enrolled_frame_id()
    if not frame_id:
        return {}
    try:
        settings = config.load_host()
    except FileNotFoundError:
        settings = {}
    section = settings.get("host") or {}
    ref = (instance_ref or str(section.get("instance_ref") or "")).strip()
    if not ref:
        raise FrameManifestError(
            "this host is a frame (host.frame_id is set) but has no instance identity: set "
            "host.instance_ref in the HOST config or pass --instance-ref"
        )
    declared = ((section.get("frame") or {}).get("capabilities")) or {}
    missing = [
        f"host.frame.capabilities.{key}"
        for key in ("isolation", "trust_zone", "harnesses", "max_sessions")
        if declared.get(key) is None
    ]
    if missing:
        raise FrameManifestError(
            "this host is a frame (host.frame_id is set) but its capabilities are not "
            f"declared: set {', '.join(missing)} in the HOST config"
        )
    from .host_manifest_contracts import FrameCapabilities, FrameRelease
    from .release_measurement import installed_release

    try:
        measured = installed_release()
    except Exception as exc:  # editable install / no package files: cannot attest a release
        raise FrameManifestError(f"cannot measure the installed release: {exc}") from exc
    hq_section = settings.get("hq") or {}
    beadyard_id = str(hq_section.get("beadyard_id") or "")
    from .hq_port import configured_route

    if not beadyard_id and configured_route(settings) == "api":
        raise FrameManifestError(
            "this frame is on the api HQ route (BH_HQ_ROUTE, hq.route or hq.mode: api) but "
            "hq.beadyard_id is not set: the manifest must bind the HQ instance (set "
            "hq.beadyard_id in the HOST config)"
        )
    return {
        **({"beadyard_id": beadyard_id} if beadyard_id else {}),
        "frame_id": frame_id,
        "instance_ref": ref,
        "release": FrameRelease(**measured),
        "capabilities": FrameCapabilities(arch=arch, **{k: declared[k] for k in declared}),
    }


def ensure_manifest(
    *,
    role: str,
    roles: list[str] | None = None,
    label: str = "",
    identity_kind: str = "none",
    identity_value: str = "",
    remote_only_hives: list[str] | None = None,
    force: bool = False,
    instance_ref: str = "",
) -> tuple[Path, bool]:
    """Mint/write THIS host's own manifest into HQ — the core ``bh host init`` drives, extracted
    so a second caller (``bh host provision`` — bh-twc8.1) can reuse the identical no-clobber
    semantics as its own step without going through the CLI layer.

    ``host_id``/`os`/`arch` come from the local machine (:mod:`beadhive.host` + ``platform``);
    `role`/identity are the caller's explicit choice (no default role — asymmetric TTL renewal
    reads it, so a silent guess would be wrong more often than it's right). Refuses to overwrite
    an existing manifest unless `force`. Callers own `role`/`identity_kind` validation against
    :data:`hosts.ROLE_NAMES` / :data:`hosts.IDENTITY_MECHANISM_KINDS` — this assumes both are
    already-valid members. `roles` (bh-t1xwp) records a composable role set; `role` is then
    one of its members (the set's highest-tenure role, as `bh host init` passes it).

    A frame role (``host.frame_id`` set) also carries the fields open admission needs; see
    :func:`frame_manifest_fields`. Its missing inputs are refused (:class:`FrameManifestError`)
    before anything is written. A host with no ``host.frame_id`` is unchanged.

    Returns ``(path, wrote)`` — ``wrote=False`` when an existing manifest was left completely
    untouched (`path` is still the manifest's location either way)."""
    from contextlib import nullcontext

    transaction = (
        config._write_transaction(config.SCOPE_FLEET)
        if config.fleet_sql_selected()
        else nullcontext()
    )
    with transaction:
        hq_dir = config.hq_dir()
        hid = host.host_id()
        target = hosts.manifest_path(hq_dir, hid)
        existing = hosts.load(hq_dir, hid) if hosts.exists(hq_dir, hid) else None
        if existing is not None and not force:
            return target, False

        os_name, arch = _local_os_arch()
        frame_fields = frame_manifest_fields(instance_ref=instance_ref, arch=arch)
        manifest = hosts.HostManifest(
            **frame_fields,
            host_id=hid,
            label=label or host.label(),
            os=os_name,
            arch=arch,
            role=role,
            roles=list(roles) if roles else None,
            identity=hosts.IdentityMechanism(kind=identity_kind, value=identity_value),
            remote_only_hives=(
                list(remote_only_hives)
                if remote_only_hives is not None
                else (list(existing.remote_only_hives) if existing is not None else [])
            ),
        )
        written = hosts.save(hq_dir, manifest)
        return written, True


@app.command("init", help="mint/write THIS host's own manifest into HQ (hosts/<host_id>.yaml).")
@otel.trace_verb("host.init")
def init_cmd(
    role: str = typer.Option(
        ...,
        "--role",
        help=(
            f"host role, or a comma-separated role set (host.roles): each one of "
            f"{list(hosts.ROLE_NAMES)}"
        ),
    ),
    label: str = typer.Option(
        "", "--label", help="override the manifest label (default: host.yaml's label)"
    ),
    identity_kind: str = typer.Option(
        "none",
        "--identity-kind",
        help=f"identity mechanism kind: one of {list(hosts.IDENTITY_MECHANISM_KINDS)}",
    ),
    identity_value: str = typer.Option(
        "", "--identity-value", help="the identity mechanism's concrete value"
    ),
    remote_only_hive: list[str] | None = _REMOTE_ONLY_HIVE,
    force: bool = _FORCE,
    instance_ref: str = typer.Option(
        "",
        "--instance-ref",
        help="substrate-owned instance identity for a frame (overrides host.instance_ref)",
    ),
):
    """CLI wrapper over :func:`ensure_manifest`: validates ``--role``/``--identity-kind``
    against their closed sets, then mints/writes — refuses to overwrite an existing manifest
    unless ``--force``, matching ``bh config init``'s templated-file idiom.

    A deprecated role spelling is RESOLVED (with a warning) rather than refused: an operator
    re-running a command from a v0.8.0 runbook should land on the right role, not on a "must be
    one of" list that does not contain the word they were told to type (bh-7ztwe)."""
    from . import host_roles

    names = [hosts.canonical_role(name.strip()) for name in role.split(",") if name.strip()]
    unknown = [name for name in names if name not in hosts.ROLE_NAMES]
    if not names or unknown:
        typer.echo(
            f"✗ --role must be one of {list(hosts.ROLE_NAMES)}, or a comma-separated set of "
            f"them (got {role!r})",
            err=True,
        )
        raise typer.Exit(1)
    role_set = list(host_roles.role_set(names))
    role = host_roles.tenure_role(role_set)
    if identity_kind not in hosts.IDENTITY_MECHANISM_KINDS:
        typer.echo(
            f"✗ --identity-kind must be one of {list(hosts.IDENTITY_MECHANISM_KINDS)} "
            f"(got {identity_kind!r})",
            err=True,
        )
        raise typer.Exit(1)

    try:
        target, wrote = ensure_manifest(
            role=role,
            roles=role_set if len(role_set) > 1 else None,
            label=label,
            identity_kind=identity_kind,
            identity_value=identity_value,
            remote_only_hives=remote_only_hive,
            force=force,
            instance_ref=instance_ref,
        )
    except FrameManifestError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    if not wrote:
        typer.echo(f"skip {target} (exists) — use --force to overwrite")
        return
    if hosts.api_route():
        # The publish result, not the local path: the next snapshot refresh replaces that
        # file, and a PUT lands in the served config only after an operator rebind (bh-e4aou).
        host_id = host.host_id()
        if hosts.served(host_id):
            typer.echo(f"✓ published {host_id} to HQ; the manifest is served")
        else:
            typer.echo(
                f"✓ published {host_id} to HQ; pending a rebind — the manifest is not served "
                f"until an operator publishes it with the rebind: copy {target} to the operator "
                f"host and run `bh hq authority publish-manifest --manifest <that file> --plan`, "
                "then the same with --confirm"
            )
        return
    typer.echo(f"✓ wrote {target}")


@app.command(
    "identity",
    help="fill THIS host's git identity gaps (name/email/signing key) from bh's config.",
)
@otel.trace_verb("host.identity")
def identity_cmd(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print what would be filled; write nothing"
    ),
):
    """Marry the two halves of this host's git identity (bh-ijd4) — the per-host signing key
    from ``host.yaml`` and the operator's name/email from bh's config (which ``fleet.yaml``
    publishes fleet-wide) — into the host's GLOBAL git config, and enroll this host's PUBLIC
    key in HQ's ``allowed_signers``.

    Standalone as well as a provisioning step because a host can be set up without ever being
    provisioned: someone installs bh and works in a clone directly, and that host would
    otherwise keep the same empty git config forever with nothing to fix it.

    There is deliberately NO ``--force``. Every write is a gap-fill; a value git already
    carries is always kept. A host with a working human identity is left byte-identical."""
    fills = git_identity.establish(dry_run=dry_run)
    for f in fills:
        glyph = {
            git_identity.SET: "✓",
            git_identity.KEPT: "•",
            git_identity.WOULD: "→",
            git_identity.UNRESOLVED: "✗",
        }.get(f.action, "?")
        suffix = f"  ({f.detail})" if f.detail else ""
        typer.echo(f"{glyph} {f.key} = {f.value or '(none)'}{suffix}")
    ok, summary = git_identity.summary()
    typer.echo(("✓ " if ok else "✗ ") + summary)
    if not ok and not dry_run:
        raise typer.Exit(1)


def list_payload(hq_dir: Path, cfg: dict | None = None) -> list[dict[str, object]]:
    """The rows :func:`render_table` renders for ``list`` — the JSON payload shape too.
    Split out from the command so tests (and a future MCP resource) can call it directly.
    Signed observation freshness drives frame rows. Legacy manifests without a heartbeat
    use the configured mtime threshold, explicitly labeled legacy-mtime."""
    cfg = cfg if cfg is not None else config.load()
    threshold = _stale_after(cfg)
    now = time.time()
    rows = []
    for manifest, path in iter_manifests(hq_dir):
        observation = host_heartbeat.observe(hq_dir, manifest, now=now)
        legacy = not manifest.frame_id and observation.status == "absent"
        # A data-switched SQL frame (bh-owqdg) is live by its server-stamped session row.
        session = getattr(observation, "carrier", "") == "session"
        seen = (
            observation.renewed_at
            if session
            else (observation.lease.renewTime if observation.lease else "")
        )
        row = manifest_row(
            manifest,
            path,
            stale=(_is_stale(path, threshold, at=now) if legacy else not observation.fresh),
            last_seen=None if legacy else seen,
        )
        row.update(
            heartbeat_status=observation.status,
            heartbeat_verified=observation.verified,
            heartbeat_age=observation.age_seconds,
            heartbeat_age_basis=observation.age_basis,
            heartbeat_candidate=observation.candidate,
            liveness_source=(
                "legacy-mtime" if legacy else "session-row" if session else "signed-heartbeat"
            ),
        )
        if not legacy:
            row["last_seen"] = seen
        rows.append(row)
    return rows


# The column spec `list --lease-hive` renders — BASE_COLUMNS plus the lease-state column
# bh-ytbb.13 appends, per the render_table seam bh-ytbb.5 built for exactly this.
LEASE_COLUMNS: tuple[tuple[str, str], ...] = (*BASE_COLUMNS, ("lease", "LEASE"))


def with_lease_state(
    rows: list[dict[str, object]], prefix: str, lease: host_lease.HostLease | None, state: str
) -> tuple[list[dict[str, object]], str]:
    """`rows` (as :func:`list_payload` built them) enriched with a ``lease`` key on the
    HOLDER's row only, plus a one-line human summary — a fully ``"free"`` lease leaves no
    row visibly different at all (nobody is `held`), so the summary is what actually says so.

    A NEW list, never a mutation of `rows` in place (bh-ytbb.5's own rows are reused
    unmodified for every other hive). When the holder has no manifest in the roster (adopted
    without ever running ``bh host init``), a synthesized row is appended so "with holder" is
    never silently dropped — :func:`render_table` already renders a heterogeneous row set
    (some keys missing on some rows) without raising."""
    if lease is None or state == "free":
        return rows, f"lease ({prefix}): free"
    holder = lease.host_id
    enriched = [dict(row, lease=state) if row.get("host_id") == holder else row for row in rows]
    if not any(row.get("host_id") == holder for row in rows):
        enriched = [
            *enriched,
            {"host_id": holder, "label": lease.label, "role": "", "last_seen": "", "lease": state},
        ]
    summary = (
        f"lease ({prefix}): {state} — held by {holder} ({lease.label}), expires {lease.expires_at}"
    )
    return enriched, summary


_HEARTBEAT_RECORD = typer.Argument(
    ..., help="JSON observation record; authority is separately operator owned"
)


@app.command("heartbeat", help="publish a signed, bounded observation for this host")
def heartbeat_cmd(
    record: Path = _HEARTBEAT_RECORD,
    as_json: bool = _AS_JSON,
) -> None:
    """Publish caller-observed runtime facts; never mint admission or authority."""
    try:
        lease = host_heartbeat.HeartbeatLease.model_validate_json(record.read_text())
        if lease.holderIdentity != host.host_id():
            raise host_heartbeat.HeartbeatError("heartbeat holder must be this host")
        key = host.signing_key()
        if not key:
            raise host_heartbeat.HeartbeatError("no recorded host signing key")
        from .hq_control_plane import control_plane

        plane = control_plane(config.hq_dir())
        reference = plane.heartbeat_reference(lease)
        sha = plane.heartbeat(lease, signing_key=key)
    except (ValueError, OSError, RuntimeError) as exc:
        typer.echo(f"heartbeat refused: {exc}", err=True)
        raise typer.Exit(1) from exc
    if as_json:
        typer.echo(json.dumps({"sha": sha, "ref": reference}))
    else:
        typer.echo(f"published heartbeat {sha}")


@app.command(
    "list",
    help="render every host manifest in HQ (label, role, last-seen, stale); "
    "--lease-hive adds lease state.",
)
@otel.trace_verb("host.list")
def list_cmd(
    as_json: bool = _AS_JSON,
    lease_hive: str = typer.Option(
        "",
        "--lease-hive",
        help="scope a LEASE column to one hive's held/expiring/free state",
    ),
):
    """Every ``hosts/<host_id>.yaml`` manifest in Factory HQ, one row per host. Reads refs
    with bounded signed heartbeat verification against HQ authority. Legacy hosts with
    no heartbeat retain explicitly labeled manifest-mtime observations.

    Deliberately ``--lease-hive``, NOT the reserved ``--hive`` (cli-mcp-naming-conventions-adr
    §5d/§5d-i): the ADR's ``--hive`` means "target ONE hive, default the cwd's" and is scoped
    to hive-scoped commands (``work``/``plan``/``worktree``) — ``host`` is a Fleet/HQ command,
    explicitly listed among those ``--hive`` does NOT apply to, and this flag has no
    cwd-resolution default (omit it and NOTHING changes beyond the STALE column bh-salu
    added to the base case). A same-spelled ``--hive`` here would silently imply the wrong
    semantics.

    Without ``--lease-hive``, the base columns are HOST_ID/LABEL/ROLE/LAST_SEEN/STALE — the
    same shape bh-ytbb.5 shipped, plus bh-salu's STALE marker so an orphaned manifest from a
    wiped/rebuilt host (see :mod:`beadhive.host_cli`'s module docstring) is identifiable
    without cross-referencing by hand. With ``--lease-hive``, a live HQ read (this command is a
    reporting surface, not the hot-path write guard — see ``guard_primary`` for why THAT path
    stays cache-only) fetches the named hive's current lease and adds a
    LEASE column via :func:`with_lease_state`."""
    hq_dir = config.hq_dir()
    cfg = config.load()
    rows = list_payload(hq_dir, cfg)
    columns = BASE_COLUMNS
    summary = ""
    if lease_hive:
        entry = registry.resolve_hive(cfg, lease_hive)
        prefix = str(entry["prefix"])
        try:
            lease = host_lease.read("origin", prefix, cwd=hq_dir)
        except gitref.RemoteUnreachable as exc:
            typer.echo(f"✗ could not read {prefix}'s lease — HQ unreachable: {exc}", err=True)
            raise typer.Exit(1) from None
        state = host_lease.lease_state(lease, renew_interval=config.host_lease_renew_interval(cfg))
        rows, summary = with_lease_state(rows, prefix, lease, state)
        columns = LEASE_COLUMNS
    if as_json:
        import json as json_mod

        typer.echo(json_mod.dumps(rows, indent=2))
        return
    if summary:
        typer.echo(summary)
    typer.echo(render_table(rows, columns))


@app.command("show", help="show one host's full manifest detail.")
@otel.trace_verb("host.show")
def show_cmd(
    host_id: str = typer.Argument(..., metavar="<host_id>", help="host_id from `bh host list`"),
    as_json: bool = _AS_JSON,
):
    """One host's manifest in full — every field ``bh host list``'s table doesn't have room
    for (identity mechanism, capacity, harnesses), plus the same file-mtime last-seen."""
    hq_dir = config.hq_dir()
    try:
        manifest = hosts.load(hq_dir, host_id)
    except FileNotFoundError:
        typer.echo(f"✗ no host manifest for {host_id!r} in HQ", err=True)
        raise typer.Exit(1) from None
    except hosts.ManifestError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None

    path = hosts.manifest_path(hq_dir, host_id)
    if as_json:
        import json as json_mod

        payload = manifest.model_dump(mode="json")
        payload["last_seen"] = _last_seen(path)
        typer.echo(json_mod.dumps(payload, indent=2))
        return

    typer.echo(f"host_id:    {manifest.host_id}")
    typer.echo(f"label:      {manifest.label}")
    typer.echo(f"role:       {manifest.role}")
    if manifest.roles is not None:
        typer.echo(f"roles:      {', '.join(manifest.roles)}")
    typer.echo(f"frame_id:   {manifest.frame_id or '(none)'}")
    typer.echo(f"state:      {manifest.state}")
    typer.echo(f"release:    {manifest.release.model_dump() if manifest.release else '(none)'}")
    typer.echo(
        f"capabilities: {manifest.capabilities.model_dump() if manifest.capabilities else '(none)'}"
    )
    typer.echo(f"instance_ref: {manifest.instance_ref or '(none)'}")
    typer.echo(f"os/arch:    {manifest.os}/{manifest.arch}")
    typer.echo(f"last_seen:  {_last_seen(path)}")
    typer.echo(f"identity:   {manifest.identity.kind} ({manifest.identity.value or '—'})")
    typer.echo(f"capacity:   {manifest.capacity or '(none)'}")
    typer.echo(f"harnesses:  {manifest.harnesses or '(none)'}")


# ---- adopt / release / packup: the host lease's operator verbs (bh-ytbb.13) ------------


def _require_hq_dir() -> Path:
    """Factory HQ's local clone, or a loud refusal — the lease lives there, so every write
    verb below is pointless without one (unlike `list`/`show`, which degrade gracefully to an
    empty roster)."""
    hq_dir = config.hq_dir()
    if config.fleet_sql_selected():
        # The returned path is only context for hive clones/local lease caches;
        # protected SQL config and runtime are selected independently. The
        # lease port must still deny AUTHORITY_NOT_READY when unbound.
        config.fleet_snapshot()
        return hq_dir
    if not (hq_dir / ".git").exists():
        typer.echo(
            f"✗ no Factory HQ clone at {hq_dir} — the host lease lives there.\n"
            f"  bootstrap one with `{config.BINARY_ALIAS} hq init` or "
            f"`{config.BINARY_ALIAS} hq clone`.",
            err=True,
        )
        raise typer.Exit(1)
    return hq_dir


def _roster_hq_dir() -> Path:
    """Selected config roster may be committed without a local HQ Git checkout."""
    if config.fleet_sql_selected():
        config.fleet_snapshot()  # qualify the selected attachment; errors cannot fall back to Git
        return config.hq_dir()
    return _require_hq_dir()


def _require_host_id() -> str:
    try:
        return host.host_id()
    except FileNotFoundError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None


def _this_host_id() -> str | None:
    """This machine's own ``host_id``, for `remove`'s self-removal gate (bh-salu) — ``None``
    when ``host.yaml`` hasn't been minted here yet. Unlike :func:`_require_host_id` (which
    `adopt`/`release`/`packup` genuinely cannot proceed without), a missing local identity is
    not an error for `remove`: it just means the target being removed cannot possibly be
    THIS host."""
    try:
        return host.host_id()
    except FileNotFoundError:
        return None


def _scan_leases(
    hq_dir: Path, cfg: dict, *, host_id: str
) -> tuple[list[tuple[str, host_lease.HostLease]], list[tuple[str, str]]]:
    """Every registered hive's host lease currently held (`held` or `expiring`, never `free`)
    by `host_id` — `(prefix, lease)` pairs — plus `(prefix, detail)` for any hive whose lease
    could not even be READ (HQ unreachable), reported rather than silently ignored. Shared by
    `packup_cmd` (releases everything found) and `remove_cmd` (bh-salu: refuses to remove a
    host that still holds one, unless `--force`)."""
    renew_interval = config.host_lease_renew_interval(cfg)
    selected_sql = config.fleet_sql_selected()
    plane = None
    if selected_sql:
        from .hq_control_plane import control_plane

        plane = control_plane(hq_dir)
    held: list[tuple[str, host_lease.HostLease]] = []
    unreadable: list[tuple[str, str]] = []
    for prefix, _hive_dir in registry.all_hive_targets(cfg):
        try:
            # A holder-filtered SQL read can hide a stale incumbent; release
            # enumeration needs the authenticated unfiltered protected record.
            lease = (
                plane.read_hive_lease_record(prefix)[1]
                if plane is not None
                else host_lease.read("origin", prefix, cwd=hq_dir)
            )
        except (gitref.RemoteUnreachable, ValueError) as exc:
            unreadable.append((prefix, str(exc)))
            continue
        if lease is None or lease.host_id != host_id:
            continue  # not this host_id's: nothing to act on
        if host_lease.lease_state(lease, renew_interval=renew_interval) == "free":
            continue  # already expired/tombstoned: nothing to act on
        held.append((prefix, lease))
    return held, unreadable


def _require_manifest(hq_dir: Path, host_id: str) -> hosts.HostManifest:
    """This host's OWN manifest — `adopt` needs its `role` to size the lease TTL
    (`host_lease.ttl_for_role`); a host with no manifest has never declared one, so there is
    nothing safe to derive tenure from."""
    try:
        if config.fleet_sql_selected():
            from .hq_control_plane import control_plane

            return control_plane(hq_dir).load_host_manifest(host_id)
        return hosts.load(hq_dir, host_id)
    except FileNotFoundError:
        typer.echo(
            f"✗ no manifest for this host ({host_id}) in HQ — adopting sizes its lease TTL "
            f"from this host's role.\n  run `{config.BINARY_ALIAS} host init --role <role>` "
            f"first.",
            err=True,
        )
        raise typer.Exit(1) from None
    except hosts.ManifestError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None


def adopt_one(hive: str, *, force: bool = False):
    """Become primary for *hive*, as a callable — the assembly `adopt_cmd` used to inline.

    Extracted for `host_provision`'s adopt step (bh-q160.2) so provisioning and the interactive
    verb cannot drift on the parts that matter: the role-derived TTL, and the two-phase
    fence-then-lease ordering inside `host_adopt.adopt`.

    Raises rather than exiting — a step needs to turn a refusal into a failed StepResult, and a
    `typer.Exit` from inside a provision run would abort the whole plan instead of reporting.
    """
    cfg = config.load()
    entry = registry.resolve_hive(cfg, hive)
    hq_dir = _require_hq_dir()
    host_id = _require_host_id()
    manifest = _require_manifest(hq_dir, host_id)
    ttl = host_lease.ttl_for_role(
        getattr(manifest, "roles", None) or manifest.role, config.host_lease_ttl(cfg)
    )
    prefix = str(entry["prefix"])
    decision = self_placement.evaluate(prefix, host_id=host_id, hq_dir=hq_dir)
    if not decision.allowed:
        raise host_lease.HostLeaseRejected(decision.message)
    return host_adopt.adopt(
        prefix=prefix,
        hive_remote="origin",
        hq_remote="origin",
        hive_cwd=registry.hive_dir(entry),
        hq_cwd=hq_dir,
        host_id=host_id,
        label=manifest.label,
        ttl=ttl,
        **_placement_kwargs(decision, force=force),
    )


def _placement_kwargs(decision, *, force: bool) -> dict:
    """What a :mod:`beadhive.self_placement` decision adds to the adopt: a self-placement is
    pinned to the placement revision it read (one winner of a concurrent pair), and a
    ``takeover`` CASes over the stale holder's unexpired record."""
    if decision.mode != self_placement.SELF:
        return {"force": force}
    return {"force": force or decision.takeover, "expected_placement": decision.revision}


_SELF_PLACED = {
    "seed": lambda d: (
        f"self-placed under the {d.profile} trust profile: seeded the never-placed "
        "placement, CAS and fence bump in one step"
    ),
    "place": lambda d: (
        f"self-placed under the {d.profile} trust profile: the previous placement "
        "was released or its tenure ended"
    ),
    "resume": lambda d: (
        f"self-placed under the {d.profile} trust profile: placement already named this host"
    ),
    "takeover": lambda d: (
        f"self-placed under the {d.profile} trust profile: {d.holder}'s session "
        f"was stale past failover_after (failover would have fired at {d.failover_at})"
    ),
    "evict": lambda d: f"self-placed under the {d.profile} trust profile: {d.holder} was evictable",
}


@lease_app.command(
    "adopt",
    help="become primary for <hive> — fence the hive's remote, then lease it in HQ; under the "
    "open/trusted trust profiles a frame self-places on a hive with no live writer session.",
)
@app.command("adopt", hidden=True)
@otel.trace_verb("host.adopt")
def adopt_cmd(
    hive: str = _HIVE_ARG,
    force: bool = typer.Option(
        False,
        "--force",
        help="seize an unexpired lease held by another host (dangerous — logged loudly). "
        "Works on Git and SQL HQ only: on hq.route api hq-service refuses every forced "
        "request, so --force is refused there up front — retire or quarantine a dead holder "
        "(`bh host frame-retire` / `bh host quarantine`) and adopt without --force instead.",
    ),
):
    """Become primary for `hive`: the two-phase, fail-closed adopt
    (:func:`beadhive.host_adopt.adopt`, bh-ytbb.8) — the hive's own epoch fence CAS first,
    then HQ's lease CAS second (never the reverse; see that function's docstring for why).
    This host's OWN manifest role sizes the lease TTL (:func:`beadhive.host_lease.ttl_for_role`)
    — a ``viewer`` role is refused before either remote is touched.

    Refuses an unexpired lease held by another host unless ``--force``. The escape hatch is
    real (a dead host would otherwise block the fleet until its lease's natural expiry) and
    using it is exactly how split-brain happens — a forced takeover is logged loudly at the
    primitive level (``host_lease.adopt``'s ``host_lease_forced_takeover`` warning); this
    command surfaces it, it never swallows it.

    ``--force`` cannot help on an ``hq.route: api`` host (bh-lnd5t): hq-service decides every
    hive-lease request unforced, so it is refused before either remote is touched, naming the
    recovery that works there (retire or quarantine the dead holder, then adopt unforced).

    Self-placement (bh-vl0r3): the ``place`` capability is checked first
    (:func:`beadhive.guard.guard_capability`, :mod:`beadhive.self_placement`). Under the
    ``open`` and ``trusted`` trust profiles (or ``hq.placement_mode: self``) a frame places
    itself on a hive with no live writer session in this one command — seeding a never-placed
    record, CASing placement at the revision it read and running the fence bump — and a live
    writer is refused naming the holder, when its tenure ends and when failover fires (with the
    director command under ``trusted``). Under ``verified`` / ``attested`` it refuses and prints
    the director command."""
    cfg = config.load()
    entry = registry.resolve_hive(cfg, hive)
    prefix = str(entry["prefix"])
    hive_dir = registry.hive_dir(entry)
    hq_dir = _require_hq_dir()
    host_id = _require_host_id()
    manifest = _require_manifest(hq_dir, host_id)

    try:
        ttl = host_lease.ttl_for_role(
            getattr(manifest, "roles", None) or manifest.role, config.host_lease_ttl(cfg)
        )
    except host_lease.HostLeaseRejected as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None

    decision = guard.guard_capability("place", prefix, cfg=cfg, verb="host lease adopt")
    try:
        outcome = host_adopt.adopt(
            prefix=prefix,
            hive_remote="origin",
            hq_remote="origin",
            hive_cwd=hive_dir,
            hq_cwd=hq_dir,
            host_id=host_id,
            label=manifest.label,
            ttl=ttl,
            **_placement_kwargs(decision, force=force),
        )
    except (
        host_lease.HostLeaseRejected,
        # AdoptError, not just AdoptHalfDone: it also covers HiveNotCloned, the precondition
        # bh-1atj added — an unhandled traceback is what that bead exists to stop.
        host_adopt.AdoptError,
        host_fence.FenceRejected,
    ) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None

    if outcome.coexistence is not None and outcome.coexistence.resumed:
        typer.echo(
            f"✓ adopted {prefix} — resumed the incomplete adopt at epoch {outcome.epoch} "
            "(placement already named this host; no new epoch minted)"
        )
    else:
        typer.echo(
            f"✓ adopted {prefix} — epoch {outcome.epoch}, expires {outcome.lease.expires_at}"
        )
    if decision.mode == self_placement.SELF:
        typer.echo(f"  {_SELF_PLACED[decision.action](decision)}")
    plan = outcome.coexistence.step2.reclaim if outcome.coexistence is not None else None
    for line in plan.describe() if plan is not None else ():
        typer.echo(f"  {line}")


@lease_app.command(
    "release",
    help="yield THIS host's lease for <hive> (a tombstone; epoch survives), or --all of them.",
)
@app.command("release", hidden=True)
@otel.trace_verb("host.release")
def release_cmd(hive: str = _HIVE_ARG_OPT, all_hives: bool = _ALL_HELD):
    """Yield this host's own lease for `hive` — CAS to a tombstone in HQ
    (:func:`beadhive.host_lease.release`, bh-ytbb.6). With ``--all``, does that for every hive
    this host currently holds (bh-onm1's absorption of the former ``packup`` verb — see
    :func:`_release_every_held`).

    Deliberately HQ-only, unlike `adopt`'s two-phase dance: releasing needs no other host's
    cooperation, and the epoch fence on the hive's own remote is left untouched on purpose.
    The NEXT `adopt` already resets enforcement from scratch — fence-first, with a fresh
    epoch that invalidates every prior token, regardless of what this host's now-vacated fence
    token still says in the meantime — so touching the fence here would either be a no-op or
    require inventing a "released but still fenced" state nothing else in this design checks
    for. Git mode mirrors the tombstone into its local cache immediately; SQL mode reads the
    protected current lease projection. This host's next guarded write refuses in either mode."""
    if all_hives == (hive is not None):
        typer.echo("✗ pass exactly one of <hive> or --all", err=True)
        raise typer.Exit(1)

    cfg = config.load()
    if all_hives:
        _release_every_held(cfg, _require_hq_dir(), _require_host_id())
        return

    entry = registry.resolve_hive(cfg, hive)
    prefix = str(entry["prefix"])
    hq_dir = _require_hq_dir()
    host_id = _require_host_id()
    flush_failure = flush_before_handover(cfg, prefix)
    if flush_failure:
        typer.echo(f"✗ {prefix}: {flush_failure}", err=True)
        raise typer.Exit(1)

    try:
        outcome = host_lease.release("origin", prefix, host_id=host_id, cwd=hq_dir)
    except host_lease.HostLeaseRejected as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None

    host_lease.cache(prefix, outcome, cwd=hq_dir)
    typer.echo(f"✓ released {prefix} (epoch {outcome.lease.epoch})")


# ---- provision: the whole new-host adoption path in one idempotent verb (bh-twc8.1) ----


@app.command(
    "provision",
    help="run the whole new-host adoption path — setup check, config init, hq.remote, hq "
    "clone, git identity, git-workspace update, host init, per-hive bead sync, permission fix, "
    "harness plugin, verify, then (--push) hq publish and (answers file) adopt — "
    "idempotently, probing before each step. The git-workspace step lists the repos it would "
    "clone and those it would leave as archive candidates, and refuses the latter without "
    "--allow-archive.",
)
@otel.trace_verb("host.provision")
def provision_cmd(
    role: str = typer.Option(
        "", "--role", help=f"host role for `host init`: one of {list(hosts.HOST_ROLES)}"
    ),
    answers: str = typer.Option(
        "",
        "--answers",
        help="declarative plan (role, hq.remote, hq.push, hives, adopt) — for unattended installs.",
    ),
    auto: bool = typer.Option(
        False,
        "--auto",
        help="never prompt (CI/headless); hq.remote must be set in config or the answers file",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print the ordered plan; make no changes"
    ),
    force: bool = typer.Option(
        False,
        "-f",
        "--force",
        help="re-mint this host's manifest even if one is already registered "
        "(never re-mints host_id/host.yaml itself)",
    ),
    push: bool = typer.Option(
        False,
        "--push",
        help="also run the `hq publish` step: after the WHOLE provision above passes verify, "
        "publish this host's registration to HQ. It does not narrow the run — every other "
        "step still runs. To publish the registration on its own, use "
        "`bh hq publish-registration`.",
    ),
    allow_archive: bool = typer.Option(
        False,
        "--allow-archive",
        help="let `git workspace update` run even when repos on disk are not in the provider "
        "list (it leaves them as archive candidates). Without it the step lists them and "
        "does not run.",
    ),
):
    """Thin CLI wrapper over :func:`beadhive.host_provision.provision` — see that module's
    docstring for the full pipeline + the hard requirements it holds itself to (never clobber
    ``host.yaml``, confirm ``hq.remote`` interactively unless ``--auto``, zero-mutation
    ``--dry-run``, a verifying gate at the end). Lazy-imports ``host_provision`` (it imports
    this module back, for :func:`ensure_manifest`) so the two stay import-cycle-safe."""
    from . import host_answers, host_provision

    # VALIDATE THE FILE BEFORE ANY STEP RUNS. A typo'd key must not be discovered halfway
    # through a provision that has already written config and cloned HQ (bh-q160.2).
    plan = None
    if answers:
        if role:
            typer.echo("✗ pass --role OR --answers, not both — the file states the role.", err=True)
            raise typer.Exit(2)
        try:
            plan = host_answers.load(Path(answers))
        except host_answers.AnswersInvalid as exc:
            typer.echo(f"✗ {answers}: {exc}", err=True)
            raise typer.Exit(2) from None
        role = plan.role
    elif not role:
        typer.echo("✗ --role is required (or use --answers)", err=True)
        raise typer.Exit(2)

    if role not in hosts.HOST_ROLES:
        typer.echo(f"✗ --role must be one of {list(hosts.HOST_ROLES)} (got {role!r})", err=True)
        raise typer.Exit(1)

    tag = "DRY-RUN " if dry_run else ""
    typer.echo(f"{tag}{config.BINARY_ALIAS} host provision — ordered plan:")
    try:
        results = host_provision.provision(
            role=role,
            auto=auto or plan is not None,  # an answers file IS the answer — never prompt with one
            dry_run=dry_run,
            force_manifest=force,
            push=push or (plan.hq_push if plan else False),
            adopt=plan.adopt if plan else None,
            hives=plan.hives if plan else None,
            allow_archive=allow_archive,
            hq_remote=plan.hq_remote if plan else "",
        )
    except host_provision.HqAddressRefused as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(exc.code) from None
    for i, r in enumerate(results, start=1):
        tail = f" — {r.detail}" if r.detail else ""
        typer.echo(f"  {i}. {host_provision.GLYPH[r.status]} {r.name}{tail}")

    if dry_run:
        typer.echo("\nDRY-RUN — no changes made.")
        # bh-vyklw: a failed preflight exits 1. `verify` reports the CURRENT state, which is
        # expected to be unprovisioned before a real run, so it never fails a preview.
        if any(r.status == "failed" and r.name != "verify" for r in results):
            raise typer.Exit(1)
        return

    if any(r.status == "failed" for r in results):
        typer.echo("\n✗ provisioning incomplete — see the failed step(s) above.", err=True)
        raise typer.Exit(1)
    if host_provision.held_update(results) is not None:
        # bh-8nla1l: not a failure, but not an all-clear either.
        typer.echo(
            "\n⚠ provisioned EXCEPT `git workspace update`: repos on disk are not in the "
            "provider list (see that step). Review the list, then re-run with --allow-archive "
            "to clone the missing repos.",
            err=True,
        )
        return
    if config.fleet_sql_selected():
        typer.echo("\n✓ CONFIG_READY; Beads engine and runtime admission remain separate checks.")
    else:
        typer.echo("\n✓ host fully provisioned.")


def flush_before_handover(cfg, prefix: str) -> str:
    """Before this host yields `prefix`'s lease (``lease release``, ``--all``, host retire), the
    hive.sync single pusher flushes its bead state and this waits for the push (bh-kptl2v): once
    the lease is gone this host stops being the hive's pusher, and the next holder must adopt the
    state as it is here. Returns ``""`` to go ahead (flushed, or the key is off: nothing to
    flush), else why the release is refused (the lease is kept, so the state can still be
    published; fix the remote and run it again)."""
    from . import state_pusher

    try:
        flushed = state_pusher.flush_hive(cfg, prefix, wait=True)
    except Exception as exc:  # noqa: BLE001 - an unresolvable hive has no pusher to flush
        return "" if not state_pusher.hive_sync_settings.configured(cfg) else str(exc)
    if flushed.state == state_pusher.PUBLISHED:
        typer.echo(flushed.line())
    if flushed.ok:
        return ""
    return (
        f"bead state not flushed before handover, lease kept: {flushed.detail} "
        "(fix the push, then release again)"
    )


def _release_every_held(cfg: dict, hq_dir: Path, host_id: str) -> None:
    """Release every registered hive's lease THIS host currently holds — held or expiring,
    never a `free` one (nothing to release there). Mechanizes the lease-bookkeeping half of
    ``docs/CONTROL-PLANE.md``'s pack-up-before-host-switch ritual: `bh hive sync-remote --all`
    still does the DATA half (pushing every hive's unpushed branches/refs/dolt/data); this
    half's job is making sure the NEXT host's adopt never has to wait out a TTL it doesn't need.

    One hive's failure (a lost CAS race, or HQ going unreachable mid-pass) is reported and
    does not stop the rest — a partial pass still frees everything it safely could."""
    held, unreadable = _scan_leases(hq_dir, cfg, host_id=host_id)
    failed: list[tuple[str, str]] = [
        (prefix, f"could not read the lease (HQ unreachable): {detail}")
        for prefix, detail in unreadable
    ]

    released: list[str] = []
    for prefix, _lease in held:
        flush_failure = flush_before_handover(cfg, prefix)
        if flush_failure:
            failed.append((prefix, flush_failure))
            continue
        try:
            outcome = host_lease.release("origin", prefix, host_id=host_id, cwd=hq_dir)
        except host_lease.HostLeaseRejected as exc:
            failed.append((prefix, str(exc)))
            continue
        host_lease.cache(prefix, outcome, cwd=hq_dir)
        released.append(prefix)

    if released:
        typer.echo(f"✓ released {len(released)} hive(s): {', '.join(released)}")
    else:
        typer.echo("(nothing held on this host — no leases released)")
    for prefix, detail in failed:
        typer.echo(f"✗ {prefix}: {detail}", err=True)
    if failed:
        raise typer.Exit(1)


@app.command("packup", hidden=True)
@otel.trace_verb("host.packup")
def packup_cmd():
    """Deprecated spelling of `host lease release --all` (bh-onm1) — kept working, off the
    panels. Convention 1 makes fan-out a `--all` flag rather than its own verb name."""
    _release_every_held(config.load(), _require_hq_dir(), _require_host_id())


# ---- dispatch: bh host dispatch enable|disable|status|logs (bh-e7r9q.5) -----------------


def _ensure_lease_for_enable(hive: str, cfg: dict) -> tuple[bool, str]:
    """Verify (or adopt) the host lease before `enable` installs anything. Never starts a loop
    that will silently idle because the operator did not notice — a lease held elsewhere is a
    REFUSAL with the actionable next command, never a warning `enable` proceeds past."""
    if config.fleet_sql_selected():
        from . import frame_eligibility

        try:
            entry = registry.resolve_hive(cfg, hive)
            prefix = str(entry["prefix"])
            identity = _require_host_id()
            frame_eligibility.require_eligible(identity, entry, cfg=cfg, hq_dir=config.hq_dir())
            lease = host_lease.read("origin", prefix, cwd=config.hq_dir())
            state_info = prefix, identity, lease
        except (ValueError, OSError, RuntimeError, KeyError):
            return False, "AUTHORITY_NOT_READY: protected SQL admission or lease unavailable"
    else:
        state_info = guard.primary_state(hive, cfg=cfg)
    if state_info is None:
        # The multi-host model is not in force for this hive (no HQ clone / never adopted) —
        # single-host default. `dispatch_hive_run`'s NullLeaseKeeper agrees: `held=True` always.
        return True, "no host lease in force for this hive (single-host default)"
    _prefix, this_host, lease = state_info
    if lease is not None and lease.held_by(this_host):
        return True, f"lease already held — {lease.describe()}"
    if lease is None or lease.is_tombstone or lease.is_expired():
        try:
            outcome = adopt_one(hive)
        except (
            host_lease.HostLeaseRejected,
            host_adopt.AdoptError,
            host_fence.FenceRejected,
        ) as exc:
            return (
                False,
                f"could not adopt the lease for {hive}: {exc}. Run "
                f"`bh host lease adopt {hive}` and retry `bh host dispatch enable --hive {hive}`.",
            )
        return True, f"adopted lease — epoch {outcome.epoch}, expires {outcome.lease.expires_at}"
    return (
        False,
        f"lease held elsewhere ({lease.describe()}); run `bh host lease adopt {hive} --force` "
        f"to take over, then retry `bh host dispatch enable --hive {hive}`.",
    )


def _refuse_if_loop_delegated(verb: str, hive: str, cfg: dict, entry: dict) -> None:
    """Loop-owning verbs stand down when the hive declares `work.dispatch.loop: gc` (bh-njarn,
    ADR Decision 7): refuse BEFORE any lease is taken or any service is installed/started, with
    a message that names gc as the owner. Reads the shared stand-down predicate."""
    if dispatch_loop_owner.hive_delegated(cfg, entry):
        typer.echo(f"✗ {dispatch_loop_owner.refusal(verb, hive)}", err=True)
        raise typer.Exit(1)


def _dispatch_entry_raw(hive: str, cfg: dict):
    main = registry.hive_dir_for(cfg, hive)
    entry = registry.entry_for_dir(cfg, main) or {}
    resolved = hive or registry.hive_key(entry)  # FleetEntryError on a triplet-less entry
    return entry, resolved


def _dispatch_entry(hive: str, cfg: dict):
    """As `_dispatch_entry_raw`, but a triplet-less / unresolved entry is a clean exit 1, not a
    traceback (bh-p2ptn)."""
    try:
        entry, resolved = _dispatch_entry_raw(hive, cfg)
        dispatch_log.hive_slug(entry)  # every caller derives the slug; fail clean up front
        return entry, resolved
    except registry.FleetEntryError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc


@dispatch_app.command(
    "enable",
    help="verify/adopt the lease, install+start+persist unattended dispatch for a hive.",
)
@otel.trace_verb("host.dispatch.enable")
def dispatch_enable_cmd(
    hive: str = _DISPATCH_HIVE,
    as_json: bool = _AS_JSON,
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help=(
            "supervise a DECIDE-ONLY loop: every `bh work loop <epic>` this picker spawns "
            "runs `--dry-run` and exits after one pass, never claiming/provisioning/spawning/"
            "writing (bh-3xl60). Persists across restarts like any other `enable`."
        ),
    ),
    seat_binary: str = typer.Option(
        "",
        "--seat-binary",
        help=(
            "supervise a NO-OP HARNESS: every seat this picker's children spawn runs THIS "
            "binary instead of the configured role binary (bh-3xl60)."
        ),
    ),
):
    """Idempotent, like every other bh provisioning step: re-running `enable` converges a
    half-state (unit installed but stopped, started but not persisted) rather than erroring.

    Verifies this host holds `hive`'s lease — adopting it when it is free, refusing with the
    actionable next command when it is held elsewhere — THEN installs/starts/persists the
    supervisor backend (`beadhive.dispatch_supervisor`). Order matters: a loop enabled before
    the lease question is settled would start and immediately idle, which is correct behavior
    for the RUN process but a confusing first impression for `enable` itself.

    `--dry-run` / `--seat-binary` (bh-3xl60) are carried onto `bh host dispatch run --hive
    <hive>`'s own argv via a per-instance systemd drop-in
    (`bh-dispatch@<slug>.service.d/override.conf`) — the unattended path is where surprise is
    expensive, so both modes belong here too, not only on `bh work loop`. Re-running `enable`
    with neither flag converges the override away.

    There is deliberately NO `--all`: the naming ADR's flag table rules it out for per-entity
    mutations, and switching unattended dispatch on across nineteen hives in one keystroke is
    the command an operator would regret. It is not declared at all, so `--all` gets Typer's
    "No such option" rather than an advertised flag that refuses itself."""
    cfg = config.load()
    entry, resolved_hive = _dispatch_entry(hive, cfg)
    _refuse_if_loop_delegated("host dispatch enable", resolved_hive, cfg, entry)

    lease_ok, lease_msg = _ensure_lease_for_enable(resolved_hive, cfg)
    if not lease_ok:
        typer.echo(f"✗ {lease_msg}", err=True)
        raise typer.Exit(1)

    dispatch_log.ensure_sink_dir()
    slug = dispatch_log.hive_slug(entry)
    try:
        backend = dispatch_supervisor.get_supervisor_backend(cfg)
    except (NotImplementedError, ValueError) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    exec_argv: list[str] = []
    if dry_run:
        exec_argv.append("--dry-run")
    if seat_binary:
        exec_argv += ["--seat-binary", seat_binary]
    backend.enable(slug, exec_argv=exec_argv, env={})
    status = dispatch_status.compute_status(resolved_hive, cfg=cfg, backend=backend)
    if as_json:
        jsonout.emit(status.as_dict())
        return
    typer.echo(
        f"✓ dispatch enabled for {resolved_hive} — backend={backend.name} state={status.state}"
    )
    if dry_run:
        # LOWER BOUND, NOT A FORECAST (bh-3xl60 review) — see `bh work loop`'s banner: `reclaim`
        # is skipped under dry_run (it writes), so a real pass may free stale `in_progress`
        # beads back to ready and dispatch more than any decide-only pass showed.
        typer.echo(
            "  ⚠ DRY RUN — every dispatched pass will decide-only, never act. This is a LOWER "
            "BOUND: reclaim is skipped, so a real pass may dispatch more than shown here."
        )
    if seat_binary:
        typer.echo(f"  seats spawn {seat_binary!r} instead of the configured role binary.")
    typer.echo(f"  {lease_msg}")


@dispatch_app.command(
    "disable", help="stop and de-persist unattended dispatch for a hive. Destroys nothing."
)
@otel.trace_verb("host.dispatch.disable")
def dispatch_disable_cmd(
    hive: str = _DISPATCH_HIVE,
    as_json: bool = _AS_JSON,
):
    """Stops the supervised process and removes it from boot persistence. Never removes the
    clone, the worktrees, any bead, or the lease — `disable` is reversible; a later `enable`
    just starts it again. No `--all`, for the same reason as `enable` (see its docstring)."""
    cfg = config.load()
    entry, resolved_hive = _dispatch_entry(hive, cfg)
    slug = dispatch_log.hive_slug(entry)
    try:
        backend = dispatch_supervisor.get_supervisor_backend(cfg)
    except (NotImplementedError, ValueError) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    backend.disable(slug)
    status = dispatch_status.compute_status(resolved_hive, cfg=cfg, backend=backend)
    if as_json:
        jsonout.emit(status.as_dict())
        return
    typer.echo(
        f"✓ dispatch disabled for {resolved_hive} (nothing destroyed — state={status.state})"
    )


def _render_dispatch_status_row(status: dispatch_status.DispatchStatus) -> str:
    lease = "n/a" if not status.lease_in_force else ("held" if status.lease_held else "NOT held")
    return (
        f"{status.hive:40} {status.state:24} backend={status.backend:8} "
        f"lease={lease:9} seats_in_flight={status.seats_in_flight} "
        f"epics_in_flight={status.epics_in_flight} last_pass={status.last_pass_at or '—'}"
    )


@dispatch_app.command(
    "status",
    help="supervised? running? lease held and expiring when? last pass? seats in flight?",
)
@otel.trace_verb("host.dispatch.status")
def dispatch_status_cmd(
    hive: str = _DISPATCH_HIVE,
    all_hives: bool = _DISPATCH_ALL_STATUS,
    as_json: bool = _AS_JSON,
):
    """The read that replaces SSH: an operator who cannot see what the loop is doing from their
    laptop will keep logging into the VM, and then the ergonomics gain of unattended dispatch is
    fiction. `--all` is a legitimate aggregate read here (unlike on `enable`/`disable`)."""
    cfg = config.load()
    if all_hives:
        rows = dispatch_status.compute_status_all(cfg)
        if as_json:
            jsonout.emit({"hives": [r.as_dict() for r in rows]})
            return
        if not rows:
            typer.echo("(no hives registered)")
            return
        for row in rows:
            typer.echo(_render_dispatch_status_row(row))
        return

    try:
        _entry, resolved_hive = _dispatch_entry_raw(hive, cfg)
        status = dispatch_status.compute_status(resolved_hive, cfg=cfg)
    except registry.FleetEntryError as exc:
        # bh-p2ptn: a triplet-less entry / unresolved cwd is an error ROW, not a traceback.
        err_row = dispatch_status.error_status(hive or "<unresolved hive>", exc)
        if as_json:
            jsonout.emit(err_row.as_dict())
        else:
            typer.echo(_render_dispatch_status_row(err_row))
            typer.echo(f"  {err_row.detail}")
        raise typer.Exit(1) from exc
    if as_json:
        jsonout.emit(status.as_dict())
        return
    typer.echo(_render_dispatch_status_row(status))
    if status.detail:
        typer.echo(f"  {status.detail}")
    if status.lease_expiring_soon:
        typer.echo(f"  ⚠ lease expiring soon ({status.lease_expires_at})")
    if status.last_escalation:
        typer.echo(f"  ⚠ last escalation: {status.last_escalation.get('reason', '')}")


@dispatch_app.command(
    "logs", help="backend-agnostic tail of the hive's ONE aggregate dispatch log."
)
@otel.trace_verb("host.dispatch.logs")
def dispatch_logs_cmd(
    hive: str = _DISPATCH_HIVE,
    lines: int = _DISPATCH_LOGS_LINES,
    as_json: bool = _AS_JSON,
):
    """Reads the structured JSONL sink every loop for this hive writes to
    (`beadhive.dispatch_log`) — never `journalctl`/`log show`/`docker logs`, so this command
    behaves identically under every supervision backend.

    The row-count flag is `-n/--limit`, the established spelling in this CLI and in `bd`
    (`work.py` even defines `_READY_LIMIT_FLAGS = {"-n", "--limit"}`); it is NOT `--lines`."""
    cfg = config.load()
    entry, _resolved_hive = _dispatch_entry(hive, cfg)
    path = dispatch_log.sink_path(cfg, entry)
    records = dispatch_log.tail_records(path, lines=lines)
    if as_json:
        jsonout.emit({"records": records})
        return
    if not records:
        typer.echo(f"(no dispatch log records yet — {path})")
        return
    for record in records:
        typer.echo(json.dumps(record, sort_keys=True))


def dispatch_runs_payload(hive: str, cfg: dict) -> dict:
    """Build the current host-local ``AgentRunSummary`` projection for one hive.

    The scope and exact sink path are data, not prose wrapped around the human renderer: an
    automated consumer must be unable to mistake this host's JSONL view for fleet-wide truth.
    Resolve the sink once here and pass it directly to the reader so the advertised path is
    necessarily the path that produced ``runs``.
    """
    entry, resolved_hive = _dispatch_entry(hive, cfg)
    path = dispatch_log.sink_path(cfg, entry)
    summaries = agent_run_summary_reader.read_from_sink(path)
    return {
        "scope": "host-local",
        "hive": resolved_hive,
        "sink_path": str(path),
        "runs": [asdict(summary) for summary in summaries],
    }


@dispatch_app.command(
    "runs",
    help="HOST-LOCAL current AgentRunSummary records projected from one hive's dispatch sink.",
)
@otel.trace_verb("host.dispatch.runs")
def dispatch_runs_cmd(
    hive: str = _DISPATCH_HIVE,
    as_json: bool = _AS_JSON,
):
    """Project dispatch JSONL into current agent-run states without implying fleet scope."""
    payload = dispatch_runs_payload(hive, config.load())
    if as_json:
        jsonout.emit(payload)
        return

    typer.echo(
        f"HOST-LOCAL AgentRunSummary view for {payload['hive']} — sink={payload['sink_path']}"
    )
    if not payload["runs"]:
        typer.echo("(no agent run records yet)")
        return
    for run in payload["runs"]:
        session = run["session_id"] or "—"
        owner = run["owner_seat"] or "—"
        typer.echo(
            f"{run['bead']:20} {session:36} {run['state']:10} "
            f"owner={owner} freshness={run['freshness']['state']}"
        )


@dispatch_app.command(
    "run",
    hidden=True,
    help="INTERNAL: the process a supervision backend starts. Not for interactive use.",
)
@otel.trace_verb("host.dispatch.run")
def dispatch_run_cmd(
    hive: str = typer.Option(..., "--hive", help="hive this loop supervises"),
    passes: int = typer.Option(0, "--passes", help="stop after N passes (0 = run forever)"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help=(
            "forward `--dry-run` to every `bh work loop <epic>` child this picker would "
            "spawn: each runs one decide-only pass and exits, never claiming/provisioning/"
            "spawning/writing (bh-3xl60)."
        ),
    ),
    seat_binary: str = typer.Option(
        "",
        "--seat-binary",
        help="forward `--seat-binary <path>` to every `bh work loop <epic>` child (bh-3xl60).",
    ),
):
    """The hive-level picker (`beadhive.dispatch_hive_run.HiveDispatchRun`) — what
    `bh-dispatch@<hive-slug>.service` (or the equivalent unit on another backend) actually runs.
    A human can run this directly for debugging, which is why it is `hidden`, not `internal`-only
    gated: hidden keeps it off `--help` without making it inaccessible."""
    cfg = config.load()
    try:
        driver = dispatch_hive_run.build_run(
            hive, cfg=cfg, dry_run=dry_run, seat_binary=seat_binary
        )
    except dispatch_loop_owner.LoopDelegatedError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    from . import log as log_mod

    log_mod.add_file_sink(str(driver.sink_path))
    asyncio.run(driver.run(max_passes=passes or None))


# ---- retire: guarded, host-local decommission of THIS host (bh-twc8.2) ----------------


@app.command(
    "retire",
    help="HOST-LOCAL: guarded decommission of THIS host — one SAFE/NEEDS_BACKUP/BLOCKED "
    "verdict folding every hive, managed worktree, held lease, and Factory HQ (both halves), "
    "then the guarded ordered teardown: release leases -> sync+push every hive (beads AND "
    "code) -> reclaim local clones/worktrees -> deregister this host's manifest -> push HQ. "
    "NEVER touches managed_repos/fleet registration — for that, see `bh hive retire`/"
    "`bh hive reclaim`. --dry-run previews the full ordered plan with zero mutation; --backup "
    "snapshots unpushed/dirty work first; --confirm accepts remaining risk and performs the "
    "teardown.",
)
@otel.trace_verb("host.retire")
def retire_cmd(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print the full ordered plan and change nothing (default-safe)"
    ),
    backup: bool = typer.Option(
        False, "--backup", help="snapshot unpushed/dirty work to durable wip branches first"
    ),
    confirm: bool = typer.Option(
        False, "--confirm", help="proceed past the safety gate, explicitly accepting data loss"
    ),
    purge: bool = typer.Option(
        False,
        "--purge",
        help="hard-delete each hive's clone instead of soft-archiving it (still gated)",
    ),
):
    """Thin CLI wrapper over :func:`beadhive.host_retire.retire` — see that module's docstring
    for the full order + the guardrail contract (a host must never lose bead state, its own
    identity, or a stuck lease without operator consent). Lazy-imports ``host_retire`` (it
    imports this module back, for :func:`_require_hq_dir`/:func:`_require_host_id`/
    :func:`_scan_leases`) so the two stay import-cycle-safe, matching :func:`provision_cmd`."""
    from . import host_retire

    results = host_retire.retire(dry_run=dry_run, backup=backup, confirm=confirm, purge=purge)
    if not dry_run and any(r.status == "failed" for r in results):
        raise typer.Exit(1)


def _frame_lifecycle(
    verb,
    action,
    frame_id,
    expected,
    expected_host_id,
    expected_release,
    operator_key,
    confirm,
    supersede,
    deadline,
    emergency_options=None,
    operator_settings=None,
):
    from . import hq_authority_enforce
    from .hq_operator_settings import select_plane

    try:
        # bh-siluj: an operator host that is also a frame carries hq.sql.runtime in its own
        # host.yaml, which the authority writer refuses. Select the plane exactly as
        # `bh hq authority` does: --operator-settings, else $BH_HQ_OPERATOR_SETTINGS, else
        # this host's config; hq.authority_mode follows the same file.
        with hq_authority_enforce.operator_settings(operator_settings):
            plane = select_plane(operator_settings)
            if verb == "retire" and action == "apply":
                # Before the write: what this retirement leaves on the incarnation (bh-7e01c).
                _warn_writer_placements(plane, expected_host_id, action)
            result = plane.lifecycle(
                verb,
                frame_id,
                action,
                expected=expected,
                expected_host_id=expected_host_id,
                expected_release=expected_release,
                operator_key=str(operator_key) if operator_key else "",
                confirm=confirm,
                supersede=supersede,
                deadline=deadline,
                **(emergency_options or {}),
            )
            if verb == "retire" and action != "apply":
                placements = _warn_writer_placements(plane, result.get("host_id", ""), action)
                if placements:
                    result["writer_placements"] = placements
        if verb == "emergency-admit" and action == "plan":
            try:
                from .heartbeat_report import installed_release

                result["local_execution_release"] = installed_release()
            except (ImportError, OSError, ValueError, RuntimeError):
                result["local_execution_release"] = None
            session_row = result.get("liveness_carrier") == "session"
            # A session-row frame has no signed beat: its liveness IS the server-stamped
            # session row, so its freshness is checked, never waived (bh-r70zoy).
            result["waived_predicates"] = (
                ["admission_review", "conformance"]
                if session_row
                else ["admission_review", "heartbeat_freshness", "conformance"]
            )
            result["mandatory_checks"] = [
                "current_authority",
                "exact_incarnation_and_signer",
                "running_release_and_registered_caps",
                *(["fresh_session_row_and_measured_release"] if session_row else []),
                "canonical_hq",
                "hive_scope_and_requirements",
                "dispatch_policy",
                "lease_exclusivity",
                "execution_digest",
            ]
        typer.echo(json.dumps(result, sort_keys=True))
    except (ValueError, OSError, RuntimeError) as exc:
        typer.echo(f"{verb} refused: {exc}", err=True)
        raise typer.Exit(1) from exc


def _warn_writer_placements(plane, holder: str, action: str) -> list[dict]:
    """Warn that retiring incarnation `holder` leaves hive writer placements on it (bh-7e01c).

    A retirement does not move or release a placement: it names a host_id, and only the new
    holder's own two-phase adopt moves it. Retiring is still allowed — it is what makes the
    placement adoptable without --force (a retired holder is evictable) — but it must not be
    silent, so the plan, the check and the apply each name every placement it leaves behind and
    the adopt that carries it over. Returns the placements as JSON records."""
    from . import writer_placement

    if not holder:
        return []
    try:
        placements, unreadable = writer_placement.held_by(
            {holder}, plane=plane, targets=registry.all_hive_targets(config.load())
        )
    except Exception as exc:  # noqa: BLE001 - advisory: never turns a retirement into a refusal
        typer.echo(
            f"⚠ could not check {holder}'s hive writer placements: "
            f"{writer_placement.failure_detail(exc)}",
            err=True,
        )
        return []
    status = writer_placement.IncarnationStatus(host_id=holder, state="retired")
    statuses = {holder: status}
    if placements:
        typer.echo(
            f"⚠ incarnation {holder} still holds {len(placements)} hive writer placement(s); "
            f"retiring it ({action}) does not move them — adopt each on its new holder:",
            err=True,
        )
        for line in writer_placement.handover_lines(placements, statuses):
            typer.echo(f"  {line}", err=True)
    for prefix, detail in unreadable:
        typer.echo(
            f"⚠ could not read {prefix}'s writer placement to check it is not on {holder}: "
            f"{detail}",
            err=True,
        )
    return writer_placement.as_records(placements, statuses)


def _lifecycle_command(verb: str, *, operation: str | None = None):
    operation = operation or verb

    def command(
        action: str = typer.Argument(..., help="plan, apply, or check"),
        frame_id: str = typer.Argument(...),
        expected: str = typer.Option("", "--expected-revision"),
        expected_host_id: str = typer.Option("", "--expected-host-id"),
        expected_release: str = typer.Option("", "--expected-release"),
        operator_key: Annotated[Path | None, typer.Option("--operator-key")] = None,
        confirm: bool = typer.Option(False, "--confirm"),
        supersede: bool = typer.Option(False, "--supersede"),
        deadline: float | None = typer.Option(
            None, "--deadline", help="drain deadline, Unix seconds"
        ),
        operator_settings: Annotated[
            str | None,
            typer.Option(
                "--operator-settings",
                help="operator settings file; overrides $BH_HQ_OPERATOR_SETTINGS",
            ),
        ] = None,
    ) -> None:
        _frame_lifecycle(
            verb,
            action,
            frame_id,
            expected,
            expected_host_id,
            expected_release,
            operator_key,
            confirm,
            supersede,
            deadline,
            operator_settings=operator_settings,
        )

    command.__name__ = f"{operation.replace('-', '_')}_cmd"
    command.__doc__ = (
        f"{verb.capitalize()} a declared frame using plan/apply/check and exact expected authority."
    )
    return otel.trace_verb(f"host.{operation}")(command)


for _verb in ("admit", "cordon", "drain", "park", "resume", "quarantine"):
    app.command(_verb)(_lifecycle_command(_verb))

app.command("frame-retire")(_lifecycle_command("retire", operation="frame-retire"))


@app.command("release-upgrade")
@otel.trace_verb("host.release-upgrade")
def release_upgrade_cmd(
    action: str = typer.Argument(
        ...,
        help="prepare-config, plan, provision, apply or check; a SQL incarnation release rotation",
    ),
    frame_id: str = typer.Argument(...),
    expected: str = typer.Option("", "--expected-revision"),
    expected_host_id: str = typer.Option("", "--expected-host-id"),
    expected_epoch: int = typer.Option(-1, "--expected-epoch"),
    expected_release: str = typer.Option("", "--expected-release"),
    expected_config_head: str = typer.Option("", "--expected-config-head"),
    release_id: str = typer.Option("", "--release-id"),
    release_digest: str = typer.Option("", "--release-digest"),
    profile: str = typer.Option("", "--profile"),
    config_revision: str = typer.Option("", "--config-revision"),
    expires_at: float = typer.Option(
        0,
        "--candidate-expires-at",
        help="pending: candidate expiry; active: reviewed plan expiry (Unix seconds, <= 24h)",
    ),
    plan_sha256: str = typer.Option("", "--plan-sha256"),
    operator_key: Annotated[Path | None, typer.Option("--operator-key")] = None,
    confirm: bool = typer.Option(False, "--confirm"),
    operator_settings: Annotated[
        str | None,
        typer.Option(
            "--operator-settings",
            help="operator settings file; overrides $BH_HQ_OPERATOR_SETTINGS",
        ),
    ] = None,
    frame_address: str = typer.Option(
        "", "--frame-address", help="provision: pinned frame SQL account address"
    ),
    password_stdin: bool = typer.Option(
        False, "--password-stdin", help="provision: read new frame account password from stdin"
    ),
    target_route: str = typer.Option(
        "",
        "--target-route",
        help="session: reviewed legacy-inbox to session-row transition at the next epoch "
        "(repeat it on prepare-config, plan, provision and apply)",
    ),
):
    """Review a release rotation of a pending or active SQL frame, preserving identity.

    A pending candidate still needs normal admission. An active incarnation stays
    admitted at a new epoch and principal; fresh signed evidence on the new digest
    is required before it is eligible again, and its hive lease renews unchanged.
    """
    from . import hq_authority_enforce
    from .hq_control_plane import SqlControlPlane
    from .hq_operator_settings import select_plane

    # hq.authority_mode (key-less trusted apply, bh-l4q0s) follows the same settings file.
    try:
        with hq_authority_enforce.operator_settings(operator_settings):
            plane = select_plane(operator_settings)
            if not isinstance(plane, SqlControlPlane):
                raise ValueError("release-upgrade requires the protected SQL control plane")
            result = plane.release_upgrade(
                frame_id,
                action,
                request={
                    "expected_revision": expected,
                    "host_id": expected_host_id,
                    "epoch": expected_epoch,
                    "old_release": expected_release,
                    "config_head": expected_config_head,
                    "release": {"id": release_id, "digest": release_digest},
                    "profile": profile,
                    "config_revision": config_revision,
                    "expires_at": expires_at,
                    **({"route": target_route} if target_route else {}),
                },
                plan_sha256=plan_sha256,
                operator_key=str(operator_key) if operator_key else "",
                confirm=confirm,
                frame_address=frame_address,
                password=sys.stdin.readline().rstrip("\r\n")
                if action == "provision" and password_stdin
                else "",
            )
            typer.echo(json.dumps(result, sort_keys=True))
    except (ValueError, OSError, RuntimeError) as exc:
        typer.echo(f"release-upgrade refused: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command("emergency-admit")
@otel.trace_verb("host.emergency-admit")
def emergency_admit_cmd(
    action: str = typer.Argument(..., help="plan, apply, or check"),
    frame_id: str = typer.Argument(...),
    hive: str = typer.Option("", "--hive"),
    reason: str = typer.Option("", "--reason"),
    duration: int = typer.Option(600, "--duration", help="seconds, maximum 1800"),
    execution_digest: str = typer.Option("", "--execution-digest"),
    expected: str = typer.Option("", "--expected-revision"),
    expected_host_id: str = typer.Option("", "--expected-host-id"),
    expected_release: str = typer.Option("", "--expected-release"),
    operator_key: Annotated[Path | None, typer.Option("--operator-key")] = None,
    confirm: bool = typer.Option(False, "--confirm"),
    operator_settings: Annotated[
        str | None,
        typer.Option(
            "--operator-settings",
            help="operator settings file; overrides $BH_HQ_OPERATOR_SETTINGS",
        ),
    ] = None,
) -> None:
    """Authorize one hive for at most 30 minutes using separate protected operator authority."""
    _frame_lifecycle(
        "emergency-admit",
        action,
        frame_id,
        expected,
        expected_host_id,
        expected_release,
        operator_key,
        confirm,
        False,
        None,
        {
            "emergency_prefix": hive,
            "emergency_reason": reason,
            "emergency_duration": duration,
            "execution_digest": execution_digest,
        },
        operator_settings=operator_settings,
    )


app.command("emergency-revoke")(_lifecycle_command("emergency-revoke"))


# ---- remove: drop an orphaned manifest from HQ (bh-salu) ------------------------------


@app.command(
    "rm",
    help="FLEET-WIDE: unregister <host_id>'s manifest from HQ (registry-only; touches no "
    "clone, worktree, or history). Gated against evicting a live host or removing THIS one "
    "by accident. Requires --confirm; --dry-run previews with zero mutation.",
)
@otel.trace_verb("host.rm")
@hosts.original_revision
def rm_cmd(
    host_id: str = typer.Argument(..., metavar="<host_id>", help="host_id from `bh host list`"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print what would be unregistered and change nothing"
    ),
    confirm: bool = typer.Option(
        False, "--confirm", help="proceed with the FLEET-WIDE unregister of <host_id>"
    ),
    force: bool = typer.Option(
        False,
        "-f",
        "--force",
        help="release any live host lease(s) held by <host_id> first, and remove even when "
        "last-seen looks recent",
    ),
):
    """Drop ``hosts/<host_id>.yaml`` from Factory HQ and commit the removal — the verb bh-salu
    adds because none existed: ``host_id`` is minted once by ``bh config init`` and never
    regenerated or synced (:mod:`beadhive.host`'s module docstring), so a machine that gets
    wiped and rebuilt comes back under a DIFFERENT identity, and its old manifest would
    otherwise sit in HQ forever with no way to clear it (short of hand-editing
    ``hosts/<host_id>.yaml`` out of the clone).

    GATED on three independent axes, so it can never silently evict a live machine:

    * **live leases** — refused when ``host_id`` holds a live (unexpired) host lease for ANY
      registered hive; each is named, with a pointer at ``host lease release``.
      ``--force`` releases every one first (:func:`beadhive.host_lease.release`), then removes.
    * **recent last-seen** — refused when the manifest's own mtime (the same "last-seen" `list`
      shows) is more recent than :func:`_stale_after`'s threshold — the host is plausibly still
      alive even if it holds no lease right now. ``--force`` bypasses this too.
    * **intent** — refused without ``--confirm`` (bh-gbcw), the same gate `hive rm` carries,
      for the same reason: this is FLEET-WIDE registry truth. ``--confirm`` also covers the
      self-removal case that used to need its own ``--yes``; the two flags asked the same
      question ("do you mean it?") at different scopes, so bh-gbcw collapsed them into the
      one spelling the rest of the surface uses. ``--confirm`` does NOT bypass the live-lease
      or recency gates above — those are ``--force``'s job, and a self-removal of a live host
      still needs both.

    ``--dry-run`` reports the same verdict and the exact removal plan with zero mutation.
    """
    if dry_run and confirm:
        typer.echo("✗ pass one of --dry-run or --confirm, not both", err=True)
        raise typer.Exit(1)

    hq_dir = _roster_hq_dir()
    try:
        manifest = hosts.load(hq_dir, host_id)
    except FileNotFoundError:
        if not (force and hosts.api_route()):
            hint = (
                " (published but not yet served? pass --force to withdraw it by id)"
                if hosts.api_route()
                else ""
            )
            typer.echo(f"✗ no host manifest for {host_id!r} in HQ{hint}", err=True)
            raise typer.Exit(1) from None
        # route=api: a manifest published but pending a rebind is not in the served snapshot,
        # yet the host-bound DELETE by id withdraws it (bh-e4aou).
        manifest = None
        typer.echo(f"• {host_id} is not in the served snapshot; withdrawing the published manifest")
    except hosts.ManifestError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None

    is_self = host_id == _this_host_id()
    cfg = config.load()
    held, unreadable = _scan_leases(hq_dir, cfg, host_id=host_id)
    for prefix, detail in unreadable:
        typer.echo(f"⚠ could not check {prefix}'s host lease — HQ unreachable: {detail}", err=True)

    if held and not force:
        named = ", ".join(f"{prefix} (expires {lease.expires_at})" for prefix, lease in held)
        typer.echo(
            f"✗ {host_id} still holds live host lease(s): {named}\n"
            f"  release them first (`{config.BINARY_ALIAS} host lease release <hive>` run from "
            f"that host, or `{config.BINARY_ALIAS} host lease release --all`), or pass --force "
            f"to release them and remove anyway.",
            err=True,
        )
        raise typer.Exit(1)

    path = hosts.manifest_path(hq_dir, host_id)
    if (config.fleet_sql_selected() or not _is_stale(path, _stale_after(cfg))) and not force:
        typer.echo(
            f"✗ {host_id} was last seen {_last_seen(path)} — recently enough it is plausibly "
            f"still alive; pass --force to remove anyway.",
            err=True,
        )
        raise typer.Exit(1)

    if dry_run or not confirm:
        self_note = " (THIS host's own manifest)" if is_self else ""
        typer.echo(f"{'DRY-RUN ' if dry_run else ''}would unregister {host_id}{self_note}:")
        typer.echo(f"  - drop {hosts.manifest_path(hq_dir, host_id)} from HQ")
        for prefix, _lease in held:
            typer.echo(f"  - release {prefix}'s lease first (--force)")
        typer.echo("  - leaves every clone, worktree, and all history untouched")
        if dry_run:
            typer.echo("\nDRY-RUN — no changes made.")
            return
        typer.echo(
            f"\n✗ refusing without --confirm — this is FLEET-WIDE registry truth"
            f"{' and it is your own roster entry' if is_self else ''}.",
            err=True,
        )
        raise typer.Exit(1)

    for prefix, _lease in held:
        try:
            outcome = host_lease.release("origin", prefix, host_id=host_id, cwd=hq_dir)
        except host_lease.HostLeaseRejected as exc:
            typer.echo(f"✗ could not release {prefix}'s lease for {host_id}: {exc}", err=True)
            raise typer.Exit(1) from None
        host_lease.cache(prefix, outcome, cwd=hq_dir)
        typer.echo(f"  ✓ released {prefix} (was held by {host_id})")

    removed = hosts.remove(hq_dir, host_id)
    if not config.fleet_sql_selected():
        hq._commit_if_dirty(hq_dir, f"chore(host): remove {host_id} ({manifest.label})")
    typer.echo(f"✓ removed {removed}")


def _hive_policy_predicate(payload, hq_dir, prefix, identity):
    """Add ``hive_policy_bound`` on SQL HQ (bh-2chzr): the frame's grant ``config_revision``
    must equal the hive's signed frame-policy revision, or adopt refuses. It used to surface
    only as adopt's refusal while every listed predicate passed. Git HQ: not reported."""
    from .hq_control_plane import control_plane

    try:
        plane = control_plane(hq_dir)
        if getattr(plane, "config_backend", None) not in ("sql", "api"):
            return
        binding = plane.hive_policy_binding(prefix, holder_identity=identity)
    except (ValueError, OSError, RuntimeError, AttributeError) as exc:
        # Unreadable is ineligible, but say why (bh-n0ttm). A control-plane refusal is a
        # composed message without credentials or driver text; anything else is named only
        # by its class, since arbitrary exception text may carry paths or connection detail.
        from .hq_control_plane import ControlPlaneError

        reason = str(exc) if isinstance(exc, ControlPlaneError) else type(exc).__name__
        binding = {"prefix": prefix, "bound": False, "error": reason}
    bound = binding.get("bound") is True
    payload["predicates"]["hive_policy_bound"] = bound
    payload["hive_policy_binding"] = binding
    if not bound:
        payload["eligible"] = False
        payload["reason"] += ", hive_policy_bound"


@app.command("release-check")
def release_check_cmd(
    release: str = typer.Argument(
        ..., metavar="<version|digest>", help="release version, or sha256:<64 hex> measured digest"
    ),
    digest: str = typer.Option(
        "", "--digest", help="measured digest of the artifact to install, with a version"
    ),
    as_json: bool = _AS_JSON,
):
    """Read-only: would this frame's current grant admit a release? Exit 0 only if admitted.

    Ask before switching a frame. Applies the frame beat's own admission rule (exact digest
    pin, or release_policy plus an active release-catalog row at the verified authority head,
    and the committed host manifest) on hq.route sql or api. Sends and publishes nothing; the
    installed release is not consulted.

    An exact pin needs a digest. A lone version or digest is completed from the catalog only
    under a release policy; give both (VERSION --digest D) to judge the exact artifact.

    Exit codes: 0 admitted; 1 refused (the grant would not admit it); 2 usage error;
    3 undetermined (configuration, authority, catalog or manifest could not be read or
    verified). Switch only on 0. Admission does not prove that the beat will succeed.
    """
    from . import host_release_check

    raise typer.Exit(host_release_check.run(release, digest=digest, as_json=as_json))


@app.command("eligible", help="explain frame eligibility and optional hive lease ownership")
def eligible_cmd(
    identity: str = typer.Argument("", help="host or frame ID; defaults to this host"),
    hive: str = typer.Option("", "--hive", help="hive whose requirements are checked"),
    as_json: bool = _AS_JSON,
):
    from . import frame_eligibility

    cfg = config.load()
    identity = identity or _require_host_id()
    hq_dir = config.hq_dir()
    matching = [m.host_id for m, _ in iter_manifests(hq_dir) if m.frame_id == identity]
    if matching:
        if len(matching) != 1:
            typer.echo("ambiguous frame incarnation; specify host ID", err=True)
            raise typer.Exit(1)
        identity = matching[0]
    entry = registry.resolve_hive(cfg, hive) if hive else {}
    decision = frame_eligibility.decision_for(identity, entry, hq_dir=hq_dir, cfg=cfg)
    payload = (
        decision.as_dict()
        if decision
        else {
            "eligible": True,
            "predicates": {"legacy_lease_policy": True},
            "reason": "legacy lease policy",
        }
    )
    held = None
    if hive:
        payload["candidate_eligible"] = payload["eligible"]
        try:
            if decision is not None:
                from .hq_control_plane import control_plane

                lease = control_plane(hq_dir).read_hive_lease(
                    str(entry["prefix"]), holder_identity=identity
                )
            else:
                lease = host_lease.read("origin", str(entry["prefix"]), cwd=hq_dir)
            held = bool(lease and lease.held_by(identity))
        except (ValueError, OSError, RuntimeError):
            held = False
        payload["predicates"]["current_hive_lease_holder"] = held
        payload["eligible"] = payload["eligible"] and held
        if not held:
            payload["reason"] += ", current_hive_lease_holder"
        if decision is not None:
            _hive_policy_predicate(payload, hq_dir, str(entry["prefix"]), identity)
    if identity == _this_host_id():
        # A unit or process on an older release than this CLI is what fails conformance and
        # rejects newer fleet config while `bh --version` looks current (bh-3n5p1h). Named,
        # not a predicate: eligibility itself is the HQ's verdict.
        from . import process_versions

        payload["stale_processes"] = process_versions.stale_warnings()
    payload["capabilities"] = capability_decisions(decision, held)
    # BH_HQ_AUTHORITY_ENFORCE=false (UNSUPPORTED, bh-6pqul) marks each waived predicate.
    waived = set(payload.get("waived", ()))
    if as_json:
        typer.echo(json.dumps(payload))
    else:
        typer.echo(
            render_table(
                [
                    {
                        "predicate": key,
                        "result": "waived" if key in waived else "pass" if value else "fail",
                    }
                    for key, value in payload["predicates"].items()
                ],
                (("predicate", "PREDICATE"), ("result", "RESULT")),
            )
        )
        typer.echo("")
        typer.echo(
            render_table(
                [
                    {
                        "capability": name,
                        "result": "allow" if row["allowed"] else "refuse",
                        "reason": row["reason"],
                        "deferred": ", ".join(row.get("deferred", {})),
                    }
                    for name, row in payload["capabilities"].items()
                ],
                (
                    ("capability", "CAPABILITY"),
                    ("result", "RESULT"),
                    ("reason", "REASON"),
                    ("deferred", "DECIDED ELSEWHERE"),
                ),
            )
        )
    if not as_json:
        for line in payload.get("stale_processes") or ():
            typer.echo(f"⚠ {line}", err=True)
    binding = payload.get("hive_policy_binding") or {}
    if not as_json and binding.get("bound") is False and binding.get("repair"):
        typer.echo(
            f"hive_policy_bound: policy config revision {binding.get('policy_config_revision')}, "
            f"grant {binding.get('grant_config_revision')} (slot {binding.get('slot')}); "
            f"repair: {binding['repair']}",
            err=True,
        )
        if binding.get("repair_caveat"):
            # bh-vjfwrc / bh-hdx4c7 / bh-fkuzyn: what the repair does to the frame's SQL
            # principal depends on the route and the service (kept by hq-service v0.1.9,
            # carried with a Gateway re-point by v0.1.8; on SQL refused unless
            # BH_HQ_REBIND_SQL_ONLY_FLEET=1, which keeps the provisioned principal).
            typer.echo(f"  caution: {binding['repair_caveat']}", err=True)
    if not payload["eligible"]:
        raise typer.Exit(1)


def capability_decisions(decision, held: bool | None) -> dict:
    """`bh host eligible`'s per-capability report (trust-profiles ADR section 1, bh-b3ebg).

    For each capability in :data:`beadhive.capabilities.REGISTRY`: whether the frame's
    predicates for THAT capability hold, the predicates consulted, and — under ``deferred`` —
    the predicates another layer decides (the in-data writer fence, the placement CAS, HQ write
    access). `held` is the hive-lease reading when ``--hive`` was given (``None`` otherwise);
    under the ``fenced`` write policy every bead-write capability also needs it.
    `decision` ``None`` is an unenrolled host under the legacy lease policy."""
    from . import capabilities

    report = {}
    for name in capabilities.REGISTRY:
        if decision is None:
            row = {
                "allowed": True,
                "predicates": {"legacy_lease_policy": True},
                "reason": "legacy lease policy",
            }
        else:
            narrowed = decision.for_capability(name).as_dict()
            row = {
                "allowed": narrowed.pop("eligible"),
                "predicates": narrowed.pop("predicates"),
                **narrowed,
            }
        if held is not None and name in capabilities.WRITE_CAPABILITIES:
            row["predicates"]["current_hive_lease_holder"] = held
            if not held:
                row["allowed"] = False
                row["reason"] = (
                    "current_hive_lease_holder"
                    if row["reason"] in ("eligible", "legacy lease policy")
                    else f"{row['reason']}, current_hive_lease_holder"
                )
        deferred = {
            predicate: capabilities.LAYER_PREDICATES[predicate]
            for predicate in capabilities.layer_predicates(name)
        }
        if deferred:
            row["deferred"] = deferred
        report[name] = row
    return report


# ---------------------------------------------------------------- bh host runtime (bh-vukgy5)

_RT_NONCE = typer.Option(
    None, "--nonce", help="compare-and-set: act only if switch.json still has this nonce"
)
_RT_STATE = typer.Option(
    None, "--state", help="compare-and-set: act only if switch.json is still in this state"
)

_RT_REFERENCE = typer.Option(
    [],
    "--reference-release",
    help="a release to keep (repeatable); a frame refuses without its grant's reference",
)
_RT_EXTRA = typer.Option(
    [], "--extra", help="a pip extra to add to those carried from current (repeatable)"
)
_RT_WHEEL = typer.Option(
    None, "--wheel", help="install this local platform wheel instead of fetching it from PyPI"
)


def _runtime_home() -> Path:
    from . import host_runtime_reader

    return host_runtime_reader.default_home()


def _runtime_delegate(subcommand: str, args: list[str], *, target: str | None = None) -> None:
    from . import host_runtime_verbs

    raise typer.Exit(host_runtime_verbs.delegate(_runtime_home(), subcommand, args, target=target))


@contextmanager
def _runtime_quiet(verb: str, *, as_json: bool):
    """Hold host quiet mode for an adopt or switch (bh-d1d87j; docs/HOST-RUNTIME.md,
    "Quiet mode during adopt and switch"):
    no new check, submit, merge, finish or attest starts while the release pointer moves. Runs
    already in flight are not waited for and not interrupted. Quiet this verb set is cleared when
    it ends, however it ends; quiet that was already on (the operator's) is left on. A state file
    that cannot be written refuses the verb (exit 1) before it changes anything."""
    from .modules.work.application import host_quiesce

    stack = ExitStack()
    try:
        owned = stack.enter_context(host_quiesce.held(verb))
    except OSError as exc:
        reason = f"cannot set host quiet mode: {exc}"
        if as_json:
            jsonout.emit({"ok": False, "action": "refused", "reason": reason})
        else:
            typer.echo(f"{verb} refused: {reason}", err=True)
        raise typer.Exit(1) from None
    if owned is not None and not as_json:
        typer.echo(
            f"  quiet on for {verb}: no new check, submit, merge, finish or attest starts here "
            "until it ends; runs in flight finish",
            err=True,
        )
    with stack:
        yield owned


@runtime_app.command("status")
def runtime_status_cmd(as_json: bool = _AS_JSON):
    """current, previous, the switch record and every release (runs bh-host-launch status).

    A record that is ahead of the pointers is first repaired by `bh-host-launch reconcile`.
    Exit codes are bh-host-launch's (docs/HOST-RUNTIME.md).
    """
    from . import host_runtime_verbs

    raise typer.Exit(host_runtime_verbs.status(_runtime_home(), as_json=as_json))


@runtime_app.command("switch")
def runtime_switch_cmd(
    version: str = typer.Argument(..., metavar="<version>", help="a staged (sealed) release"),
    nonce: str | None = _RT_NONCE,
    state: str | None = _RT_STATE,
    as_json: bool = _AS_JSON,
):
    """Point current at releases/<version> (runs bh-host-launch switch; refused on a frame).

    The first switch on a host creates current and is not rollback-able. Exit codes: 0 done,
    1 refused, 2 usage, 3 compare-and-set conflict, 5 frame host, 74 file error.
    """
    from . import host_runtime_verbs

    args = host_runtime_verbs.switch_args(version, nonce=nonce, state=state, as_json=as_json)
    with _runtime_quiet("host runtime switch", as_json=as_json):
        _runtime_delegate("switch", args, target=version)


@runtime_app.command("confirm")
def runtime_confirm_cmd(
    nonce: str | None = _RT_NONCE,
    state: str | None = _RT_STATE,
    as_json: bool = _AS_JSON,
):
    """Confirm a pending or held switch by hand (runs bh-host-launch confirm).

    Records confirmed and moves previous to from. Exit codes are bh-host-launch's.
    """
    from . import host_runtime_verbs

    _runtime_delegate(
        "confirm", host_runtime_verbs.confirm_args(nonce=nonce, state=state, as_json=as_json)
    )


@runtime_app.command("rollback")
def runtime_rollback_cmd(
    reason: str | None = typer.Option(
        None, "--reason", help="kebab-case reason recorded (default operator-rollback)"
    ),
    check_timeout: int | None = typer.Option(
        None, "--check-timeout", help="seconds for from's bh config validate (default 120)"
    ),
    nonce: str | None = _RT_NONCE,
    state: str | None = _RT_STATE,
    as_json: bool = _AS_JSON,
):
    """Roll an unconfirmed switch back to from (runs bh-host-launch rollback).

    Exit codes: 0 done, 1 refused, 3 conflict, 4 refused by from's config check (now held,
    rollback-refused), 5 frame host, 74 file error.
    """
    from . import host_runtime_verbs

    _runtime_delegate(
        "rollback",
        host_runtime_verbs.rollback_args(
            reason=reason, check_timeout=check_timeout, nonce=nonce, state=state, as_json=as_json
        ),
    )


@runtime_app.command("prune")
def runtime_prune_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="report what would be deleted"),
    reference_release: list[str] = _RT_REFERENCE,
    as_json: bool = _AS_JSON,
):
    """Delete unprotected, unused releases beyond runtime.json keep (runs bh-host-launch prune)."""
    from . import host_runtime_verbs

    _runtime_delegate(
        "prune",
        host_runtime_verbs.prune_args(
            dry_run=dry_run, references=reference_release, as_json=as_json
        ),
    )


@runtime_app.command("stage")
def runtime_stage_cmd(
    version: str = typer.Argument(..., metavar="<version>", help="the release to stage"),
    extra: list[str] = _RT_EXTRA,
    wheel: Path | None = _RT_WHEEL,
    as_json: bool = _AS_JSON,
):
    """Build releases/<version> in place with uv, verify it against the catalog, and seal it.

    Refuses on low disk (less than twice the previous release), a catalog or measured-digest
    mismatch, and a schema refusal from the release's own bh config validate. A release that
    is already sealed is a no-op. Exit 0 staged (or already staged), 1 refused.
    """
    from . import host_runtime_stage

    try:
        result = host_runtime_stage.stage(
            _runtime_home(),
            version,
            host_runtime_stage.default_seams(wheel=wheel),
            extras=extra,
        )
    except (host_runtime_stage.StageRefused, OSError) as exc:
        if as_json:
            jsonout.emit({"version": version, "outcome": "refused", "reason": str(exc)})
        else:
            typer.echo(f"stage refused: {exc}", err=True)
        raise typer.Exit(host_runtime_stage.EXIT_REFUSED) from None
    if as_json:
        jsonout.emit(result.as_dict())
    elif result.outcome == "already-staged":
        typer.echo(f"release {version} is already staged at {result.path}")
    else:
        typer.echo(f"staged release {version} at {result.path}")


@runtime_app.command("launcher-restore")
def runtime_launcher_restore_cmd(as_json: bool = _AS_JSON):
    """Put launcher/bh-host-launch.previous back as the launcher (when the launcher is broken).

    Python on purpose, so it works when the native launcher cannot start: copies .previous
    over launcher/bh-host-launch under switch.lock and records the switch's nonce in
    launcher/promoted, so the bad launcher is not promoted again until the next confirm.
    Writes nothing but launcher/. Exit 0 restored, 1 refused (nothing written).
    """
    from . import host_runtime_launcher

    try:
        result = host_runtime_launcher.restore(_runtime_home())
    except (host_runtime_launcher.RestoreRefused, OSError) as exc:
        if as_json:
            jsonout.emit({"ok": False, "action": "refused", "reason": str(exc)})
        else:
            typer.echo(f"launcher-restore refused: {exc}", err=True)
        raise typer.Exit(host_runtime_launcher.EXIT_REFUSED) from None
    if as_json:
        jsonout.emit(result.as_dict())
        return
    typer.echo(f"restored {result.launcher} from {result.restored_from}")
    if result.promoted:
        typer.echo(f"  launcher/promoted = {result.promoted} (the next confirm promotes again)")
    for note in result.notes:
        typer.echo(f"  {note}")


def _runtime_adopt_result(result, *, as_json: bool) -> None:
    if as_json:
        jsonout.emit(result.as_dict())
        return
    if result.action == "adopted":
        typer.echo(f"adopted release {result.release}: {result.unit} now runs the launcher")
    elif result.action == "unadopted":
        typer.echo(f"unadopted: {result.unit or 'no daemon unit'} restored")
    else:
        typer.echo("nothing to do: this host has not adopted the release pointer")
    for note in result.notes:
        typer.echo(f"  {note}")


def _runtime_adopt_refused(verb: str, exc: Exception, *, as_json: bool) -> None:
    from . import host_runtime_adopt

    if as_json:
        jsonout.emit({"ok": False, "action": "refused", "reason": str(exc)})
    else:
        typer.echo(f"{verb} refused: {exc}", err=True)
    raise typer.Exit(host_runtime_adopt.EXIT_REFUSED) from None


@runtime_app.command("adopt")
def runtime_adopt_cmd(
    allow_unverified_launcher: bool = typer.Option(
        False,
        "--allow-unverified-launcher",
        help=(
            "non-frame hosts only: adopt a launcher sealed artifact_verified: false (trusted on "
            "build provenance alone), recorded in the seal"
        ),
    ),
    wheel: Path | None = _RT_WHEEL,
    as_json: bool = _AS_JSON,
):
    """Move this host onto the release pointer: current, the <bin> and ~/.local/bin links, and
    the daemon unit run through the launcher (Restart=always / KeepAlive: true).

    Idempotent; a second run repairs a unit an older bh overwrote. A frame refuses until
    per-artifact catalog rows exist. Everything it replaces is kept for `unadopt`. Exit 0
    adopted, 1 refused.
    """
    from . import daemon_supervisor, host_runtime_adopt

    home = _runtime_home()
    try:
        with _runtime_quiet("host runtime adopt", as_json=as_json):
            seams = host_runtime_adopt.default_seams(home, wheel=wheel)
            result = host_runtime_adopt.adopt(
                home, seams, allow_unverified_launcher=allow_unverified_launcher
            )
    except (
        host_runtime_adopt.AdoptRefused,
        daemon_supervisor.SupervisorError,
        FileNotFoundError,
        KeyError,
        ValueError,
        OSError,
    ) as exc:
        _runtime_adopt_refused("adopt", exc, as_json=as_json)
        return
    _runtime_adopt_result(result, as_json=as_json)


@runtime_app.command("unadopt")
def runtime_unadopt_cmd(
    force: bool = typer.Option(
        False,
        "--force",
        help="restore even when the pre-adopt unit's program or a link target is gone",
    ),
    as_json: bool = _AS_JSON,
):
    """Reverse adopt: put the daemon unit, then the <bin> and ~/.local/bin links, back exactly
    as they were (the pre-adopt unit, or none). Keeps current, releases/ and launcher/.

    It restores the pre-adopt install and depends on it: it refuses, naming them, when the
    restored unit's program or a restored link's target no longer exists (--force restores
    anyway). Exit 0 done (or nothing to do), 1 refused.
    """
    from . import daemon_supervisor, host_runtime_adopt

    home = _runtime_home()
    try:
        if host_runtime_adopt.read_record(home) is None:
            result = host_runtime_adopt.not_adopted(home)
        else:
            result = host_runtime_adopt.unadopt(
                home, host_runtime_adopt.default_seams(home), force=force
            )
    except (
        host_runtime_adopt.AdoptRefused,
        daemon_supervisor.SupervisorError,
        FileNotFoundError,
        KeyError,
        ValueError,
        OSError,
    ) as exc:
        _runtime_adopt_refused("unadopt", exc, as_json=as_json)
        return
    _runtime_adopt_result(result, as_json=as_json)


# ---------------------------------------------------------------- bh host quiesce (bh-d1d87j)

_QUIESCE_AS = typer.Option(
    None, "--as", help="who is setting quiet (default $BH_DEV, else user@hostname)"
)


def _quiesce_in_flight() -> list[dict]:
    """In-flight validation runs on this host, from every registered hive's validation ledger."""
    from . import validation_records
    from .modules.work.application import host_quiesce

    try:
        cfg = config.load()
        hives = [
            (str(e.get("prefix") or registry.hive_key(e)), registry.hive_dir(e))
            for e in registry.hives(cfg)
        ]
    except Exception:  # noqa: BLE001 - status still reports quiet without a readable config
        return []
    return host_quiesce.in_flight(
        hives, host_id=host.host_id_or_none(), running=validation_records.running_runs
    )


def _quiesce_report(state, *, as_json: bool, note: str | None = None) -> None:
    from .modules.work.application import host_quiesce

    payload = host_quiesce.status_payload(state, _quiesce_in_flight())
    if as_json:
        jsonout.emit(payload)
        return
    if note:
        typer.echo(note)
    for line in host_quiesce.status_lines(payload):
        typer.echo(line)


@quiesce_app.command("on")
def quiesce_on_cmd(
    reason: str = typer.Option(..., "--reason", help="why, shown to every refused verb"),
    as_: str | None = _QUIESCE_AS,
    as_json: bool = _AS_JSON,
):
    """Make this host quiet: new `bh work check|submit|merge|finish` and `just attest` refuse.

    Runs already in flight finish; `bh host quiesce status` shows them draining. A second `on`
    replaces the reason and becomes the owner, so an adopt or switch that is holding quiet leaves
    it on when it ends. Exit 0 quiet, 1 the state file could not be written.
    """
    from .modules.work.application import host_quiesce

    path = host_quiesce.state_path()
    try:
        before, after = host_quiesce.set_quiet(
            path, reason=reason, set_by=host_quiesce.default_actor(as_)
        )
    except OSError as exc:
        typer.echo(f"✗ cannot write {path}: {exc}", err=True)
        raise typer.Exit(1) from None
    note = (
        f"quiet was already on (set by {before.set_by}); now owned by {after.set_by}"
        if before.quiet
        else None
    )
    _quiesce_report(after, as_json=as_json, note=note)


@quiesce_app.command("off")
def quiesce_off_cmd(as_: str | None = _QUIESCE_AS, as_json: bool = _AS_JSON):
    """End quiet mode on this host; check, submit, merge, finish and attest start again.

    Clears whoever set it, an adopt or switch included. Off already is a no-op. Exit 0 off, 1 the
    state file could not be written.
    """
    from .modules.work.application import host_quiesce

    path = host_quiesce.state_path()
    try:
        before, _cleared = host_quiesce.clear(path, cleared_by=host_quiesce.default_actor(as_))
    except OSError as exc:
        typer.echo(f"✗ cannot write {path}: {exc}", err=True)
        raise typer.Exit(1) from None
    note = None if before.quiet else "quiet was already off"
    _quiesce_report(host_quiesce.read_state(path), as_json=as_json, note=note)


@quiesce_app.command("status")
def quiesce_status_cmd(as_json: bool = _AS_JSON):
    """Show whether this host is quiet (reason, who, when) and the validation runs in flight.

    While quiet, runs in flight are reported as draining. Read-only; exit 0.
    """
    from .modules.work.application import host_quiesce

    _quiesce_report(host_quiesce.read_state(host_quiesce.state_path()), as_json=as_json)
