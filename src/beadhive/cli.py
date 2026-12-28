"""ws CLI — Typer app wiring the operation groups together.

Surface: bd / git (passthrough + -a/-r routing) · hive · labels · sync · hub · dolt · doctor
· backup · config · setup.
Heavy lifting is delegated to bd / dolt / git / gh / docker; ws encodes the
orchestration, registry/validation logic, and path-derived identity.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Annotated

import typer
from typer.core import TyperGroup

from . import (
    backfill_cli,
    bd_passthrough_cli,
    checkpoint,
    cli_plugin_mounts,
    cli_root,
    complexity_backfill,
    config,
    dep_cli,
    dolt,
    host_cli,
    hq_authority_cli,
    hq_placement_cli,
    hq_release_catalog_cli,
    identity,
    jsonout,
    otel,
    plan,
    plugins,
    registry,
    release,
    stream_cli,
    toolchain,
    validate,
    work,
)
from . import bd as bd_mod
from .adapters.cli.declarations import parent_declarations as _parent_declarations
from .adapters.cli.tree import project_cli_tree as _project_cli_tree
from .cli_root import (  # re-exported: the historical cli._root surface (bh-lwz8a)
    _LONG_LIVED_VERBS,  # noqa: F401
    _SETUP_GATE_ALLOW,  # noqa: F401
    _SETUP_GATE_ALLOW_VERBS,  # noqa: F401
    _announce_authority_enforcement,  # noqa: F401
    _enforce_setup_gate,  # noqa: F401
    _exception_group_leaves,  # noqa: F401
    _handle_cli_error,  # noqa: F401
    _init_telemetry_best_effort,
    _instrument_command_entry,
    _is_help_invocation,  # noqa: F401
    _is_help_or_completion_invocation,  # noqa: F401
    _migrate_hive_keys_best_effort,  # noqa: F401
    _migrate_home_best_effort,  # noqa: F401
    _outcome_from_exc,  # noqa: F401
    _resolve_hive_routing_mode,  # noqa: F401
    _root,
    _version,  # noqa: F401
)
from .modules.config import contracts as config_schema
from .plugin_runtime_catalog import PLUGIN_RUNTIME_CATALOG
from .run import run

app = typer.Typer(no_args_is_help=True, help="Workspace CLI.")

# Help panels — the plane model's 6-panel lifecycle ordering (naming-conventions ADR §5a).
PLANNING_PANEL = "Planning plane"
INTEGRATION_PANEL = "Integration plane"
HIVE_PANEL = "Hive"
FLEET_PANEL = "Fleet / HQ"
ADMIN_PANEL = "Admin / infra"
PASSTHROUGH_PANEL = "Passthrough"

hive_app = typer.Typer(no_args_is_help=True, help="Onboard repos as beads hives.")
label_app = typer.Typer(no_args_is_help=True, help="Registry: validate / sync / docs.")
wt_app = typer.Typer(no_args_is_help=True, help="Managed worktrees.")
dolt_app = typer.Typer(no_args_is_help=True, help="Optional Dolt SQL server.")
otel_app = typer.Typer(no_args_is_help=True, help="Local LGTM stack (grafana/otel-lgtm).")
plugin_app = typer.Typer(no_args_is_help=True, help="External-tool integrations (orca, ...).")
config_app = typer.Typer(no_args_is_help=True, help=f"{config.BINARY_ALIAS} config.")
mcp_app = typer.Typer(
    no_args_is_help=True,
    help=(
        f"Model Context Protocol server (fastmcp is a core dependency of "
        f"{config.BINARY_ALIAS}).\n\n"
        "Register with Claude Code at user scope (run once):\n\n"
        f"  claude mcp add {config.BINARY_ALIAS} --scope user -- "
        f"{config.BINARY_ALIAS} mcp serve\n\n"
        f"Or use the convenience verb: {config.BINARY_ALIAS} mcp install"
    ),
)
alerts_app = typer.Typer(no_args_is_help=True, help="Active agent-steering alerts.")
hq_app = typer.Typer(
    no_args_is_help=True, help="Factory HQ: the durable central store (kind=hq singleton)."
)
setup_app = typer.Typer(no_args_is_help=True, help="Post-install dependency check + cached gate.")
hq_app.command("authority")(otel.trace_verb("hq.authority")(hq_authority_cli.authority_cmd))
# Operator/director placement verb (bh-16347.5; documented since bh-vl0r3): the director CAS
# that verified/attested fleets place through, and the director fallback a trusted fleet's
# self-placement refusal prints. Runbook: docs/design/hq-placement-runbook.md.
hq_app.command(
    "placement",
    help="director placement: show, seed, place, release, check or policy for a hive's "
    "placement row (the director CAS; dry run unless --confirm). Runbook: "
    "docs/design/hq-placement-runbook.md.",
)(otel.trace_verb("hq.placement")(hq_placement_cli.placement_cmd))
# Hidden signed release catalog (bh-vfrem.4): import/verify/revoke, behind beadhive[release-verify].
hq_app.command("release-catalog", hidden=True)(
    otel.trace_verb("hq.release-catalog")(hq_release_catalog_cli.release_catalog_cmd)
)
harness_app = typer.Typer(
    no_args_is_help=True,
    help="Aliases onto `bh dep`, filtered to agent harnesses (bh-hsus.6).",
)
contrib_app = typer.Typer(
    no_args_is_help=True,
    help="Contribution plane: the contributor seat's outbound editor (upstream issues).",
)
contrib_profile_app = typer.Typer(
    no_args_is_help=True,
    help="Contribution dossier: build/show an external upstream's contribution profile (go/no-go).",
)

app.add_typer(setup_app, name="setup", rich_help_panel=ADMIN_PANEL)
app.add_typer(dep_cli.app, name="dep", rich_help_panel=ADMIN_PANEL)
# `harness` is now a FILTER over `bh dep`, not a noun of its own — kept because bh-q160.3's
# acceptance and the documented adoption sequences name it (bh-hsus.6). Hidden from the panels so
# the help lists one surface, not two.
app.add_typer(harness_app, name="harness", hidden=True)
app.add_typer(contrib_app, name="contrib", rich_help_panel=INTEGRATION_PANEL)
app.add_typer(hive_app, name="hive", rich_help_panel=HIVE_PANEL)
app.add_typer(hq_app, name="hq", rich_help_panel=FLEET_PANEL)
app.add_typer(host_cli.app, name="host", rich_help_panel=FLEET_PANEL)
app.add_typer(label_app, name="label", rich_help_panel=HIVE_PANEL)
app.add_typer(toolchain.app, name="toolchain", rich_help_panel=HIVE_PANEL)
app.add_typer(wt_app, name="worktree", rich_help_panel=INTEGRATION_PANEL)
app.add_typer(wt_app, name="wt", hidden=True)  # `bh wt` alias (hidden to avoid dup in help)
app.add_typer(work.app, name="work", rich_help_panel=INTEGRATION_PANEL)
app.add_typer(plan.app, name="plan", rich_help_panel=PLANNING_PANEL)
app.add_typer(release.app, name="release", rich_help_panel=INTEGRATION_PANEL)
app.add_typer(checkpoint.app, name="checkpoint", rich_help_panel=INTEGRATION_PANEL)
app.add_typer(alerts_app, name="alerts", rich_help_panel=FLEET_PANEL)
app.add_typer(backfill_cli.app, name="backfill", rich_help_panel=HIVE_PANEL)
# The flat leaf is published wire surface (backfill-platform ADR, Consequences): the same command
# as `bh backfill complexity`, so both produce identical plans, audits and output.
app.command(
    "backfill-complexity",
    rich_help_panel=HIVE_PANEL,
    help="preview/apply a hash-gated full-corpus complexity-label migration",
)(complexity_backfill.command)
app.command(
    "stream",
    rich_help_panel=FLEET_PANEL,
    help="stream backend-neutral bead state as snapshot-first NDJSON frames",
)(stream_cli.command)
app.add_typer(dolt_app, name="dolt", hidden=True)  # deprecation-track: off all panels
app.add_typer(otel_app, name="otel", hidden=True)  # deprecation-track: off all panels
app.add_typer(plugin_app, name="plugin", rich_help_panel=ADMIN_PANEL)
app.add_typer(config_app, name="config", rich_help_panel=ADMIN_PANEL)
app.add_typer(mcp_app, name="mcp", rich_help_panel=ADMIN_PANEL)
hive_app.add_typer(contrib_profile_app, name="contrib-profile")


def _plugin_config_snapshot() -> dict:
    """Load optional-plugin policy once; a pre-setup host retains the legacy CLI inventory."""

    return cli_root.strict_config_snapshot()


# Mount each selected plugin's own Typer sub-app: `bh plugin <name> …` (e.g.
# `bh plugin orca sync`).  The outer adapter snapshots canonical policy once; static registry
# inventory alone cannot make a disabled command executable.
_PLUGIN_CONFIG = _plugin_config_snapshot()
if cli_plugin_mounts.deferred():
    # A verb that never touches a plugin group (bh-fxmuta): no plugin module is imported.
    _PLUGIN_MOUNTS: tuple[plugins.CliMount, ...] = ()
    _MANIFEST_COMMANDS: tuple[str, ...] = ()
else:
    _PLUGIN_MOUNTS = plugins.cli_mounts(_PLUGIN_CONFIG, None)
    for _mount in _PLUGIN_MOUNTS:
        plugin_app.add_typer(_mount.app, name=_mount.plugin_id)
    for _mount in plugins.projected_cli_mounts(_PLUGIN_CONFIG, None):
        plugin_app.add_typer(_mount.app, name=_mount.plugin_id)
    _MANIFEST_COMMANDS = plugins.projected_cli_commands(_PLUGIN_CONFIG, None)
_CATALOG_PARENTS = {row.path for row in _parent_declarations()}
app._bh_manifest_commands = frozenset(_MANIFEST_COMMANDS)
app._bh_manifest_parents = frozenset(
    " ".join(parts[:index])
    for command in _MANIFEST_COMMANDS
    for parts in (command.split(),)
    for index in range(1, len(parts))
    if " ".join(parts[:index]) not in _CATALOG_PARENTS
)


def _canonically_disabled_optional_plugins(cfg: dict) -> frozenset[str]:
    """Return optional plugin ids explicitly disabled by canonical kernel policy."""

    kernel = cfg.get("plugin_kernel", {})
    enabled = kernel.get("enabled", {}) if isinstance(kernel, dict) else {}
    return frozenset(
        entry.plugin_id
        for entry in PLUGIN_RUNTIME_CATALOG
        if isinstance(enabled, dict) and enabled.get(entry.plugin_id) is False
    )


# git-workspace is a required dep (deps.py, required=ALWAYS), not an optional plugin — it has
# no `enabled` flag to loop over, so it is not in plugins.registry() (bh-hsus.4). It is however
# the one dep with a real `bh plugin`-shaped surface, so `bh plugin git-workspace groups`
# mounts here explicitly instead — same `bh plugin <name>` mount point, one dep-owned exception.
if not cli_plugin_mounts.deferred():
    from . import gitworkspace_plugin

    plugin_app.add_typer(gitworkspace_plugin.cli, name="git-workspace")

# Module-level singleton for the repeatable `--plugin` option — an inline `list[str]` default
# would trip ruff B008 (mutable-literal in a default call); shared by hive init + hive onboard.
_PLUGIN_OPT = typer.Option(
    [],
    "--plugin",
    help="enable a plugin integration for this hive (repeatable), e.g. --plugin orca. "
    "Runs the plugin's onboard hook regardless of its config flag.",
)

# Shared hive-id positional for the contribution-plane verbs (module singleton — same idiom as
# _PLUGIN_OPT; a typer.Argument default cannot be re-inlined per-command without B008).
_CONTRIB_HIVE_ARG = typer.Argument(
    ..., metavar="HIVE", help="external hive (prefix / triplet / org-repo)"
)


# ---- root callback ----------------------------------------------------------
# The root callback and its helpers live in cli_root (bh-lwz8a), shared verbatim with the
# import-lazy intake fast path (cli_fastpath); re-exported here for the historical surface.

host_cli.configure_cli_telemetry(_init_telemetry_best_effort, _instrument_command_entry)
app.callback()(_root)


# ---- workspace --------------------------------------------------------------


def _resolve_role_bead_hive(cfg, bead: str, hive: str = "", *, verify: bool = True) -> dict:
    """Resolve a role launch bead and render typed discovery failures for the CLI."""
    resolution = registry.resolve_bead_hive(cfg, bead, hive, verify=verify)
    if resolution.found:
        return resolution.entry
    if resolution.ambiguous:
        candidates = ", ".join(registry.hive_key(entry) for entry in resolution.candidates)
        typer.echo(
            f"✗ bead {bead!r} is present in multiple hives: {candidates} — pass --hive",
            err=True,
        )
    else:
        suffix = f" in hive {hive!r}" if hive else ""
        typer.echo(f"✗ bead not found: {bead!r}{suffix}", err=True)
    raise typer.Exit(1)


def _resolve_attached_role_profile(
    seat: str,
    harness: str,
    bead: str,
    *,
    available_seats: tuple[str, ...] | None = None,
    current_seat: str | None = None,
    model: str | None = None,
    effort: str | None = None,
):
    """Resolve an attached role request before any workspace or backend mutation.

    The attached path may claim ``bead`` in :func:`_apply_role_workspace`, so its portable
    launch contract must be fully constructed and resolved first.  Returning the immutable
    resolved profile also lets the routing and native layers consume the exact preflight result
    instead of reparsing caller-controlled strings after the claim.
    """
    from . import role as role_mod

    cfg = config.load()
    resolved_harness = harness or config.harness_name(cfg)
    try:
        generic_profile = role_mod.build_launch_profile(
            seat,
            harness=resolved_harness,
            managed_bead=bool(bead),
            bead=bead or None,
            available_seats=available_seats,
            model=model,
            effort=effort,
        )
        return role_mod.resolve_launch_profile(generic_profile, current_seat=current_seat)
    except ValueError as exc:
        typer.echo(f"✗ invalid agent launch profile: {exc}", err=True)
        raise typer.Exit(1) from None


def _apply_role_workspace(bead: str, hive: str) -> None:
    """``bh role <seat> [--bead <id>] [--hive <hive>]``'s workspace resolution (bh-6t49w.4):
    changes bh's own cwd to the resolved workspace BEFORE ``hitch_plugin.route`` execs a seat,
    so the launched process (native or hitch — both inherit bh's cwd) lands there for either
    backend. Composes bh's EXISTING pieces as an explicit two-step sequence, not a new resolver
    or a ``wt_create`` hook (see ``hitch_plugin``'s module docstring for why that hook was
    rejected for this exact use case):

    - ``registry.resolve_hive`` — the flexible bead-prefix / triplet / org-repo / bare-repo
      resolver ``bh work claim --hive`` already uses — for hive resolution.
    - ``bh work claim`` + ``worktree.locate`` for bead attachment.

    Lives here (not in ``hitch_plugin``/``role``) because both of those sit on the static import
    path FROM ``publish_export`` (via ``plugins``/``bd``) TO the cross-hive aggregates
    (``hub``/``hq``, reached through ``work``) that path must never reach — see
    ``docs/design/publish-boundary-adr.md`` and ``tests/test_publish_boundary.py``. ``cli.py`` is
    never imported by anything on that path, so resolving+claiming here (where ``work`` and
    ``registry`` are already module-level imports) can freely use ``bh work claim`` without
    widening that boundary.

    - neither given -> no-op (unchanged default: launch from cwd).
    - ``--hive`` only -> chdir to that hive's root, no bead.
    - ``--bead`` only -> resolve the exact bead through registered prefixes, then exact
      read-only store lookup when necessary.
    - both given -> verify that exact bead exists in the explicit hive, then claim/attach its
      worktree."""
    if not bead and not hive:
        return

    cfg = config.load()
    if not bead:
        hive_entry = registry.resolve_hive(cfg, hive)
        os.chdir(registry.hive_dir(hive_entry))
        return

    bead_entry = _resolve_role_bead_hive(cfg, bead, hive)
    hive_id = registry.hive_key(bead_entry)
    from . import worktree

    work.claim(bead=bead, as_="", group="", collapse="", hive=hive_id)
    _entry, _main, target, _branch = worktree.locate(cfg, hive_id, bead=bead)
    os.chdir(target)


def _role_instructions(seat: str, bead: str, task: str) -> str:
    """The unattended run's brief. Deliberately a POINTER, not a restated task (bh-6t49w.6):
    the same shape `LocalLoop._default_instructions` already writes — carry only what the
    contract needs and let the seat read the bead's own brief through `bh work brief`, which is
    the live spec. A restatement here would be a second, immediately-stale copy of it.

    ``--task`` is therefore OPTIONAL when ``--bead`` is given; when present it is appended as an
    extra section, so it adds to (or overrides, by being the more specific instruction) the
    pointer rather than replacing the bead as the source of truth."""
    lines = [f"# {seat} — {bead or 'ad-hoc run'}", ""]
    if bead:
        lines += [
            f"Bead: {bead}",
            "",
            f"Read this bead's own brief — `{config.BINARY_ALIAS} work brief {bead}` — it is the",
            f"spec, and nothing is restated here. Drive it through `{config.BINARY_ALIAS} work`",
            "per your seat prompt. Commit after every step: the branch is the checkpoint, and a",
            "restart re-dispatches a fresh turn against this same worktree rather than resuming a",
            "dead session.",
        ]
    if task:
        lines += ["", "## Task", "", task]
    return "\n".join(lines) + "\n"


def _role_dispatch_dir() -> Path:
    """Scratch for headless `bh role` runs — instructions + detached logs. Under bh's own home,
    NOT the worktree: a detached seat outlives this process, and dropping files into the bead's
    checkout would show up as dirty tree in the very branch the seat is about to commit."""
    d = config.home() / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _refuse_bead_sink(*, bead: str, detached: bool, backend: str) -> None:
    """``--outcome-sink bead`` needs a bead to write on and a bh process that outlives the seat
    and holds its stdout. Refuse every other shape before any workspace is claimed."""
    reason = ""
    if not bead:
        reason = "--outcome-sink bead needs --bead <id> (the record is written on that bead)"
    elif detached:
        reason = (
            "--outcome-sink bead cannot detach: the foreground bh process holds the seat's "
            "stdout and writes the record when it exits"
        )
    elif backend == "hitch":
        reason = "--outcome-sink bead needs a seat binary that emits SeatRun; hitch does not"
    if reason:
        typer.echo(f"✗ outcome_sink_unavailable: {reason}", err=True)
        raise typer.Exit(1)


def _run_forwarding_stdout(argv: list[str], *, env: dict[str, str]) -> tuple[int, str]:
    """Run ``argv`` in the foreground, forwarding its stdout live while also keeping it. stderr
    is inherited untouched, so only the seat's stdout (the SeatRun channel) is captured."""
    import subprocess

    from .run import child_env

    chunks: list[bytes] = []
    out = getattr(sys.stdout, "buffer", None)
    proc = subprocess.Popen(  # noqa: S603 — argv is built, never shell-interpreted
        argv, cwd=os.getcwd(), env=child_env(env), stdout=subprocess.PIPE
    )
    assert proc.stdout is not None
    for chunk in iter(lambda: proc.stdout.read1(65536), b""):
        chunks.append(chunk)
        if out is not None:
            out.write(chunk)
            out.flush()
        else:
            sys.stdout.write(chunk.decode("utf-8", errors="replace"))
            sys.stdout.flush()
    proc.stdout.close()
    return proc.wait(), b"".join(chunks).decode("utf-8", errors="replace")


def _write_bead_outcome(
    entry, bead: str, session_id: str, stdout: str, exit_code: int | None
) -> bool:
    """Write one finished seat run's record to ``bh.outcome.<session_id>`` on ``bead`` as the
    workspace's stamped seat identity. ``False`` (with the reason on stderr) when bd refused."""
    from . import identity, outcome

    actor = identity.resolve_actor(cwd=os.getcwd())
    try:
        result = outcome.write(
            bead,
            session_id,
            stdout,
            exit_code=exit_code,
            cwd=registry.hive_dir(entry),
            actor=actor,
        )
    except outcome.OutcomeWriteError as exc:
        typer.echo(f"✗ outcome_sink_write_failed: {exc}", err=True)
        return False
    if not result.written:
        typer.echo(f"⚠ {result.key} on {bead}: {result.detail}; left unchanged", err=True)
        return True
    recorded = result.document.get("session_id")
    if recorded != session_id:
        typer.echo(
            f"⚠ {result.key} on {bead}: the seat reported session {recorded!r}, so readers "
            "will ignore this record",
            err=True,
        )
    typer.echo(f"→ outcome: wrote {result.key} on {bead} as {actor}", err=True)
    return True


def _role_headless(
    seat: str,
    harness: str,
    task: str,
    detached: bool,
    bead: str,
    hive: str,
    no_hitch: bool,
    baml_required: bool,
    *,
    available_seats: tuple[str, ...] | None = None,
    current_seat: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    outcome_sink: str = "stdout",
    session_id: str = "",
):
    """`bh role <seat> --task/-d`'s launch (bh-6t49w.6). Suitability is decided FIRST, before
    any workspace resolution, so an attached-only seat refuses immediately instead of claiming
    a bead's worktree on the way to a launch that was never going to happen.

    ``outcome_sink="bead"`` (gas-city-runtime-seam-adr Decision 2) additionally writes the
    seat's SeatRun line to the bead's ``bh.outcome.<session_id>`` metadata once it exits, as the
    seat's stamped identity; see :mod:`beadhive.outcome`. The default ``stdout`` path is
    unchanged."""
    import subprocess
    import uuid

    from . import hitch_plugin, localloop, role_execution
    from . import role as role_mod
    from .run import child_env

    cfg = config.load()
    resolved_harness = harness or config.harness_name(cfg)
    try:
        generic_profile = role_mod.build_launch_profile(
            seat,
            harness=resolved_harness,
            managed_bead=bool(bead),
            bead=bead or None,
            available_seats=available_seats,
            model=model,
            effort=effort,
        )
        resolved_profile = role_mod.resolve_launch_profile(
            generic_profile, current_seat=current_seat
        )
        seat = resolved_profile.current_seat
        plan = role_execution.resolve_headless_plan(
            seat,
            resolved_harness,
            cfg,
            explicit_harness=bool(harness),
            baml_required=baml_required,
            no_hitch=no_hitch,
        )
        launch_receipt = role_mod.AgentLaunchReceipt.from_resolved(
            resolved_profile
        ).model_dump_json()
    except role_execution.RoleLaunchRefused as exc:
        typer.echo(f"✗ {exc.code}: {exc.detail}", err=True)
        raise typer.Exit(1) from None
    except ValueError as exc:
        typer.echo(f"✗ invalid agent launch profile: {exc}", err=True)
        raise typer.Exit(1) from None
    if detached and plan.artifact is not None:
        typer.echo(
            "✗ detached_baml_supervision_unavailable: qualified BAML roles require the "
            "foreground bh process owner",
            err=True,
        )
        raise typer.Exit(1)
    if not bead and not task:
        typer.echo(
            "✗ a headless run needs something to do — pass --bead <id> (the seat reads its "
            "brief) and/or --task '<what to do>'",
            err=True,
        )
        raise typer.Exit(1)
    bead_sink = outcome_sink == "bead"
    if bead_sink:
        _refuse_bead_sink(bead=bead, detached=detached, backend=plan.backend)

    _apply_role_workspace(bead, hive)
    instructions = _role_instructions(seat, bead, task)
    typer.echo(f"→ {seat}: headless via {plan.backend} — {plan.detail}", err=True)

    if plan.backend == "hitch":
        # hitch has no instructions-file flag; the SAME pointer travels as its --task string.
        with hitch_plugin.scoped_launch_receipt(launch_receipt):
            code = hitch_plugin.up(
                resolved_harness,
                seat,
                cfg,
                workspace=os.getcwd(),
                task=instructions,
                detached=detached,
                role_=seat,
            )
        if code != 0:
            raise typer.Exit(code)
        return

    entry = registry.entry_for_dir(cfg, Path.cwd())
    stem = bead or seat
    path = _role_dispatch_dir() / f"{stem}.role-{seat}.md"
    path.write_text(instructions, encoding="utf-8")
    qualified = plan.artifact
    command = str(qualified.binary) if qualified else config.dispatch_seat_command(cfg, entry)
    bundle = "" if qualified else config.dispatch_seat_bundle(cfg, entry)
    if bead_sink and entry is None:
        typer.echo(
            "✗ outcome_sink_unavailable: --outcome-sink bead needs a registered hive workspace",
            err=True,
        )
        raise typer.Exit(1)
    seat_process_id = f"seat-{uuid.uuid4()}"
    provider_continuation = session_id or f"provider-{uuid.uuid4()}"
    argv = list(
        localloop.seat_argv(
            command,
            seat,
            workspace=os.getcwd(),
            bead=bead,
            instructions=str(path),
            session_id=provider_continuation,
            bundle=bundle,
        )
    )
    launch_env = child_env()
    launch_env["BH_AGENT_LAUNCH_RECEIPT"] = launch_receipt
    if qualified is not None:
        if entry is None:
            typer.echo("✗ launch_context_unavailable: workspace is not a registered hive", err=True)
            raise typer.Exit(1)
        journal = role_execution.create_role_journal(
            qualified, hive=registry.hive_key(entry), bead=bead
        )
        if journal.run_id == provider_continuation:
            # The values come from independent UUID mints, but keep the contract constructive:
            # even an injected deterministic UUID source cannot collapse the two identities.
            provider_continuation = f"provider-{provider_continuation}"
            session_index = argv.index("--session_id") + 1
            argv[session_index] = provider_continuation
        context = json.dumps(
            {
                "version": "beadhive.run-journal/v1",
                "run_id": journal.run_id,
                "hive": registry.hive_key(entry),
                "bead": bead or None,
                "driver": plan.driver,
                "provider": qualified.provider,
                "manifest_digest": qualified.manifest_digest,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        argv += [
            "--outer_attempt_id",
            journal.run_id,
            "--journal_context",
            context,
            "--artifact_path",
            str(qualified.binary),
            "--artifact_manifest",
            str(qualified.manifest_path),
        ]
        launch_env = journal.child_env(launch_env)
    if not detached:
        sink_kwargs: dict = {}
        if bead_sink:
            # Late-bound: the qualified path above may have re-minted provider_continuation.
            sink_kwargs["outcome_writer"] = lambda stdout, code: _write_bead_outcome(
                entry, bead, provider_continuation, stdout, code
            )
        if qualified is not None:
            from . import role_process

            raise typer.Exit(
                role_process.run_foreground(
                    argv,
                    cwd=Path.cwd(),
                    env=launch_env,
                    journal=journal,
                    bead=bead,
                    role=seat,
                    seat_process_id=seat_process_id,
                    provider_continuation=provider_continuation,
                    **sink_kwargs,
                )
            )
        if bead_sink:
            code, stdout = _run_forwarding_stdout(argv, env=launch_env)
            if not sink_kwargs["outcome_writer"](stdout, code):
                raise typer.Exit(1)
            raise typer.Exit(code)
        raise typer.Exit(run(argv, check=False, capture=False, env=launch_env).returncode)

    log_path = _role_dispatch_dir() / f"{stem}.role-{seat}.log"
    with log_path.open("ab") as sink:
        proc = subprocess.Popen(  # noqa: S603 — argv is built, never shell-interpreted
            argv,
            cwd=os.getcwd(),
            env=launch_env,
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    typer.echo(f"→ {seat}: detached pid {proc.pid}, log {log_path}", err=True)


def _role_explain(
    seat: str,
    harness: str,
    no_hitch: bool,
    bead: str,
    hive: str,
    task: str,
    detached: bool,
    baml_required: bool = False,
    *,
    available_seats: tuple[str, ...] | None = None,
    current_seat: str | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> None:
    """Emit the complete redacted, versioned execution plan without writes or subprocesses."""
    if not seat:
        typer.echo("✗ --explain needs a seat (e.g. `bh role developer --explain`)", err=True)
        raise typer.Exit(1)
    from . import role as role_mod
    from . import role_execution, worktree

    cfg = config.load()
    resolved_harness = harness or config.harness_name(cfg)
    try:
        generic_profile = role_mod.build_launch_profile(
            seat,
            harness=resolved_harness,
            managed_bead=bool(bead),
            bead=bead or None,
            available_seats=available_seats,
            model=model,
            effort=effort,
        )
        resolved_profile = role_mod.resolve_launch_profile(
            generic_profile, current_seat=current_seat
        )
    except ValueError as exc:
        typer.echo(f"✗ invalid agent launch profile: {exc}", err=True)
        raise typer.Exit(1) from None
    workspace = Path.cwd().resolve()
    entry = registry.entry_for_path(cfg, workspace)
    if entry is None:
        for candidate in cfg.get("managed_repos", []) or []:
            try:
                workspace.relative_to(registry.hive_dir(candidate).resolve())
            except (ValueError, OSError):
                continue
            entry = candidate
            break
    if bead:
        bead_entry = _resolve_role_bead_hive(cfg, bead, hive, verify=False)
        entry = bead_entry
        workspace = worktree.wt_dir(bead_entry, bead)
    elif hive:
        entry = registry.resolve_hive(cfg, hive)
        workspace = registry.hive_dir(entry)
    hive_id = registry.hive_key(entry) if entry is not None else None
    report = role_execution.explain_report(
        seat=seat,
        harness=resolved_harness,
        cfg=cfg,
        entry=entry,
        hive=hive_id,
        workspace=str(workspace),
        bead=bead,
        detached=detached,
        task_provided=bool(task),
        explicit_harness=bool(harness),
        baml_required=baml_required,
        no_hitch=no_hitch,
    )
    report["agent_launch_profile"] = {
        "request": generic_profile.model_dump(mode="json"),
        "resolved": resolved_profile.model_dump(mode="json"),
    }
    jsonout.emit(report)


@app.command(
    "role",
    rich_help_panel=FLEET_PANEL,
    help=f"launch claude in a seat role (e.g. `{config.BINARY_ALIAS} role developer`); "
    "no arg → list seats.",
)
def role_cmd(
    name: str = typer.Argument("", help="seat role to launch (e.g. developer, dispatcher)"),
    harness: str = typer.Option(
        "", "--harness", help="harness to exec (claude|codex|opencode); overrides config."
    ),
    no_hitch: bool = typer.Option(
        False,
        "--no-hitch",
        help="force the native backend even when hitch (if enabled) would otherwise apply.",
    ),
    baml_required: bool = typer.Option(
        False,
        "--baml-required",
        help="require an exact provider-qualified BAML artifact; never fall back to direct Hitch.",
    ),
    seats: bool = typer.Option(
        False,
        "--seats",
        help=(
            "with no seat given, run the full per-seat `hitch profile preflight` check "
            "(~2.7s, 7 seats) in the listing; the default listing only checks which backend "
            "would be picked, cheaply (bh-gqfrm)"
        ),
    ),
    bead: str = typer.Option(
        "",
        "--bead",
        help="claim/attach this bead's worktree and launch with it as the workspace "
        "(hive defaults to the bead's own leading prefix).",
    ),
    hive: str = typer.Option(
        "", "--hive", help="launch at this hive's root, no bead (see hive_match)."
    ),
    task: str = typer.Option(
        "",
        "--task",
        help="run unattended with this task. OPTIONAL alongside --bead — the seat is pointed "
        "at the bead's own brief; --task only adds to or overrides that.",
    ),
    detached: bool = typer.Option(
        False, "-d", "--detached", help="detach the unattended run (implies headless)."
    ),
    explain: bool = typer.Option(
        False,
        "--explain",
        "--dry-run",
        help="print the complete redacted, versioned JSON execution plan and exit; no process, "
        "journal, dispatch artifact, or --bead worktree claim.",
    ),
    available_seat: list[str] | None = typer.Option(  # noqa: B008 - Typer declaration
        None,
        "--available-seat",
        help="seat authorized for this profile; repeat to permit guarded switching.",
    ),
    current_seat: str = typer.Option(
        "", "--current-seat", help="launch as this authorized seat instead of the initial seat."
    ),
    model: str = typer.Option("", "--model", help="allowlisted harness model selection."),
    effort: str = typer.Option("", "--effort", help="allowlisted harness reasoning effort."),
    outcome_sink: str = typer.Option(
        "stdout",
        "--outcome-sink",
        help="where the seat's SeatRun goes: stdout (default, unchanged) or bead — also write it "
        "to the --bead's bh.outcome.<session_id> metadata (implies a foreground headless run).",
    ),
    session_id: str = typer.Option(
        "",
        "--session-id",
        help="session id to pass the seat (and key a bead outcome record on); minted when unset.",
    ),
):
    from . import hitch_plugin

    if outcome_sink not in ("stdout", "bead"):
        typer.echo(f"✗ --outcome-sink must be stdout or bead, got {outcome_sink!r}", err=True)
        raise typer.Exit(1)
    if not name:
        launch_only_flags = [
            flag
            for flag, present in (
                ("--bead", bool(bead)),
                ("--hive", bool(hive)),
                ("--available-seat", bool(available_seat)),
                ("--current-seat", bool(current_seat)),
                ("--model", bool(model)),
                ("--effort", bool(effort)),
                ("--outcome-sink", outcome_sink != "stdout"),
                ("--session-id", bool(session_id)),
            )
            if present
        ]
        if launch_only_flags:
            rendered = ", ".join(launch_only_flags)
            typer.echo(f"✗ a seat is required when using launch options: {rendered}", err=True)
            raise typer.Exit(1)

    if explain:
        _role_explain(
            name,
            harness,
            no_hitch,
            bead,
            hive,
            task,
            detached,
            baml_required,
            available_seats=tuple(available_seat) if available_seat else None,
            current_seat=current_seat or None,
            model=model or None,
            effort=effort or None,
        )
        return

    if task or detached or outcome_sink == "bead":
        sink_kwargs: dict = {}
        if outcome_sink != "stdout" or session_id:
            sink_kwargs = {"outcome_sink": outcome_sink, "session_id": session_id}
        _role_headless(
            name,
            harness,
            task,
            detached,
            bead,
            hive,
            no_hitch,
            baml_required,
            available_seats=tuple(available_seat) if available_seat else None,
            current_seat=current_seat or None,
            model=model or None,
            effort=effort or None,
            **sink_kwargs,
        )
        return

    if session_id:
        typer.echo("✗ --session-id applies to a headless --task/-d launch", err=True)
        raise typer.Exit(1)

    if baml_required:
        typer.echo(
            "✗ --baml-required applies to a headless --task/-d launch (or --explain)", err=True
        )
        raise typer.Exit(1)

    # A bare ``bh role`` is the read-only seat listing. Keep it entirely outside the workspace
    # path, even though ``_apply_role_workspace("", "")`` is currently a no-op: calling a
    # mutation-owning seam at all makes the listing's safety depend on that implementation detail.
    if not name:
        hitch_plugin.route(
            "",
            harness=harness or None,
            no_hitch=no_hitch,
            full_seats=seats,
            managed_bead=False,
            bead=None,
            available_seats=None,
            current_seat=None,
            model=None,
            effort=None,
            resolved_profile=None,
        )
        return

    # Every actual attached launch completes portable profile preflight before the workspace
    # helper can chdir or claim a bead.
    resolved_profile = _resolve_attached_role_profile(
        name,
        harness,
        bead,
        available_seats=tuple(available_seat) if available_seat else None,
        current_seat=current_seat or None,
        model=model or None,
        effort=effort or None,
    )
    _apply_role_workspace(bead, hive)
    hitch_plugin.route(
        name,
        harness=harness or None,
        no_hitch=no_hitch,
        full_seats=seats,
        managed_bead=bool(bead),
        bead=bead or None,
        available_seats=tuple(available_seat) if available_seat else None,
        current_seat=current_seat or None,
        model=model or None,
        effort=effort or None,
        resolved_profile=resolved_profile,
    )


@app.command("statusline", hidden=True, help="print role/hive statusline from stdin JSON (TUI).")
def statusline_cmd():
    from . import role as role_mod

    role_mod.statusline()


@app.command(
    "sync",
    rich_help_panel=FLEET_PANEL,
    help="build/refresh the hub: add every registered hive (clone-cache uncloned ones) + sync.",
)
def sync_cmd():
    from . import hub

    if hub.sync():  # genuine add/sync failures propagate as a non-zero exit
        raise typer.Exit(1)


@app.command(
    "hub",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    add_help_option=False,
    rich_help_panel=FLEET_PANEL,
    help="query the hub — this host's derived cross-hive aggregate. "
    f"`{config.BINARY_ALIAS} hub bd ready` for work anywhere; "
    f"`{config.BINARY_ALIAS} hub intake` for the fleet-wide untriaged inbox. "
    f"(`{config.BINARY_ALIAS} hq bd` is HQ's OWN store, a different thing — see docs/HQ.md.)",
)
def hub_cmd(ctx: typer.Context):
    # UN-DEPRECATED by bh-89wxf.2. It was an alias for `bh hq` back when both names resolved to
    # one store; they are two stores with two jobs now, and this is the cross-hive one.
    from . import hub

    args = ctx.args
    # allow either `ws hub bd ready` or `ws hub ready`
    if args and args[0] == "bd":
        args = args[1:]
    # `ws hub intake` → the superintendent's fleet-wide untriaged-intake inbox (a filtered read).
    if args and args[0] == "intake":
        hub.intake(args[1:])
        return
    hub.query(args, label="hub")


@hq_app.command(
    "init",
    help="stand up an HQ store on this machine. Optional: one machine needs no HQ. It stays "
    "local, with no network use, unless hq.remote is set or --create is passed; then its layout "
    "is written and pushed to that remote. Re-running once the remote is wired is a clean no-op. "
    "--create makes the remote (private, empty) when it does not exist yet, suggesting "
    "<your gh login>/beadhive-hq when hq.remote is unset. --dry-run previews with no writes.",
)
def hq_init(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="preview the pre-push backup plan; no writes"
    ),
    auto: bool = typer.Option(
        False, "--auto", help="do not prompt (CI/headless); never adds a remote by itself"
    ),
    create: bool = typer.Option(
        False,
        "--create",
        help="create hq.remote as a private, empty repo when it does not exist",
    ),
):
    from . import hq

    hq.init(dry_run=dry_run, auto=auto, create=create)


@hq_app.command(
    "push",
    help="publish HQ to its wired remote: the git half (fleet.yaml/workspace.toml/hosts/) and "
    "the Dolt half (HQ's own hq-prefixed beads), reporting what moved on each. Idempotent — "
    "'nothing to push' when there's nothing new. The repeatable counterpart to `hq init`'s "
    "one-shot first push. It does NOT refresh any aggregate: that is the hub's, it is derived "
    "and per-host, and `bh sync` owns it.",
)
def hq_push(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="preview what would be pushed; no writes"
    ),
):
    from . import hq

    hq.push(dry_run=dry_run)


@hq_app.command(
    "publish-registration",
    help="publish ONLY this host's current-incarnation registration to HQ — the step a "
    "beadyard-bound `bh host adopt` refused bound_registration_required needs. Needs this "
    "host's identity, config and (Git/SQL HQ) its `bh host init` manifest; runs no git "
    "workspace update, bead sync or adopt. --dry-run prints the plan and writes nothing.",
)
def hq_publish_registration(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print the plan; publish and write nothing"
    ),
):
    from . import hq

    try:
        hq.publish_registration(dry_run=dry_run)
    except (ValueError, OSError, hq.HostPublicationError) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None


@hq_app.command(
    "prune-aggregate",
    help="MIGRATION (bh-89wxf.2): delete the hive-derived beads a pre-split HQ accumulated, so "
    "HQ's Dolt database carries only its own hq-prefixed beads. Safe — every one of them is a "
    "derived copy that lives in its own hive; rebuild the cross-hive view with `bh sync`.",
)
def hq_prune_aggregate(
    dry_run: bool = typer.Option(False, "--dry-run", help="list what would be deleted; no writes"),
    confirm: bool = typer.Option(False, "--confirm", help="actually delete them"),
):
    from . import hq

    hq.prune_aggregate(dry_run=dry_run, confirm=confirm)


@hq_app.command(
    "status",
    help="read-only ahead/behind report for HQ against its wired remote, for BOTH the git half "
    "(main) and the Dolt half (bead state).",
)
def hq_status(
    as_json: bool = typer.Option(
        False,
        "--json",
        help="emit the versioned authoritative HQ identity/status projection",
    ),
):
    from . import hq

    hq.status(as_json=as_json)


@hq_app.command(
    "why",
    help="read-only: walk the layers that decide a write on <hive> from this host (config, "
    "forward, capability predicates, hive lease, writer fence) and print the first that refuses "
    "with the one command that fixes it. Exits 1 when a layer refuses.",
)
def hq_why_cmd(
    hive: str = typer.Argument(..., help="the hive (prefix, name or triplet)"),
    capability: str = typer.Option(
        "publish",
        "--capability",
        "-c",
        help="the write capability to explain: author, claim, execute or publish",
    ),
    as_json: bool = typer.Option(False, "--json", help="emit the decision as JSON"),
):
    # Lazy: `bh hq why --help` must not load config or reach HQ (bh-o01m6).
    from . import capabilities, hq_why

    if capability not in capabilities.WRITE_CAPABILITIES:
        typer.echo(
            f"✗ --capability must be one of {', '.join(capabilities.WRITE_CAPABILITIES)} "
            f"(got {capability!r})",
            err=True,
        )
        raise typer.Exit(2)
    report = hq_why.walk(hq_why.WhyContext(hive, capability))
    if as_json:
        jsonout.emit(report.as_dict())
    else:
        typer.echo(hq_why.render(report))
    if not report.allowed:
        raise typer.Exit(1)


@hq_app.command(
    "migrate",
    help="plan or explicitly switch HQ configuration authority between signed Git and Dolt",
)
def hq_migrate_cmd(
    to: str = typer.Option(..., "--to", help="dolt-server or git"),
    dry_run: bool = typer.Option(False, "--dry-run", help="inspect only; never publish or switch"),
    confirm: bool = typer.Option(False, "--confirm", help="authorize the reviewed transition"),
    intent: str = typer.Option("", "--intent", help="private durable transition receipt"),
    mirror_journal: str = typer.Option("", "--mirror-journal"),
    operator_key: str = typer.Option("", "--operator-key"),
    suspension_artifact: str = typer.Option("", "--suspension-artifact"),
    suspension_signature: str = typer.Option("", "--suspension-signature"),
    expected_sql_revision: str = typer.Option("", "--expected-sql-revision"),
    expected_git_revision: str = typer.Option("", "--expected-git-revision"),
):
    from .hq_migrate_cli import migrate_cmd

    migrate_cmd(
        to,
        dry_run=dry_run,
        confirm=confirm,
        intent=Path(intent) if intent else None,
        mirror_journal=Path(mirror_journal) if mirror_journal else None,
        operator_key=Path(operator_key) if operator_key else None,
        suspension_artifact=Path(suspension_artifact) if suspension_artifact else None,
        suspension_signature=Path(suspension_signature) if suspension_signature else None,
        expected_sql_revision=expected_sql_revision,
        expected_git_revision=expected_git_revision,
    )


@hq_app.command(
    "beadyard",
    help="inspect the canonical HQ instance ID or explicitly adopt a legacy HQ at an "
    "observed original revision; config-only Dolt inspection needs no Git HQ checkout.",
)
def hq_beadyard_cmd(
    as_json: bool = typer.Option(False, "--json", help="emit backend, state, ID and revision"),
):
    from . import hq_beadyard

    try:
        result = hq_beadyard.inspect()
    except hq_beadyard.BeadyardOperationError as exc:
        typer.echo(f"HQ beadyard identity unavailable: {exc}", err=True)
        raise typer.Exit(1) from None
    except Exception:
        typer.echo("HQ beadyard identity authority unavailable", err=True)
        raise typer.Exit(1) from None
    _render_beadyard(result, as_json=as_json)


@hq_app.command(
    "beadyard-adopt",
    help="explicitly bind a legacy HQ using an observed original revision and operator custody",
)
def hq_beadyard_adopt_cmd(
    expected_revision: str = typer.Option(
        ..., "--expected-revision", help="exact revision shown by inspection"
    ),
    confirm: bool = typer.Option(False, "--confirm", help="confirm legacy identity adoption"),
    operator_key: str = typer.Option("", "--operator-key", help="Git main SSH commit signing key"),
    as_json: bool = typer.Option(False, "--json", help="emit backend, state, ID and revision"),
):
    from . import hq_beadyard

    if not confirm:
        typer.echo("HQ identity adoption requires --confirm", err=True)
        raise typer.Exit(1)
    try:
        result = hq_beadyard.adopt_legacy(
            expected_revision=expected_revision,
            operator_key=Path(operator_key) if operator_key else None,
        )
    except hq_beadyard.BeadyardOperationError as exc:
        typer.echo(f"HQ beadyard identity adoption failed: {exc}", err=True)
        raise typer.Exit(1) from None
    except Exception:
        typer.echo("HQ beadyard identity adoption authority unavailable", err=True)
        raise typer.Exit(1) from None
    _render_beadyard(result, as_json=as_json)


@hq_app.command(
    "beadyard-policy-refresh",
    help="explicitly refresh protected Git hive config-head pins after exact identity adoption",
)
def hq_beadyard_policy_refresh_cmd(
    expected_policy_digest: str = typer.Option(..., "--expected-policy-digest"),
    expected_config_head: str = typer.Option(..., "--expected-config-head"),
    expected_config_parent: str = typer.Option(..., "--expected-config-parent"),
    anchor: Annotated[
        list[Path], typer.Option("--anchor", help="repeat for every protected anchor")
    ] = ...,
    operator_anchor: Annotated[Path, typer.Option("--operator-anchor")] = ...,
    confirm: bool = typer.Option(False, "--confirm"),
):
    from . import hq_beadyard_policy

    if not confirm:
        typer.echo("protected policy refresh requires --confirm", err=True)
        raise typer.Exit(1)
    try:
        digest = hq_beadyard_policy.refresh_after_adoption(
            config.hq_dir(),
            expected_policy_digest=expected_policy_digest,
            expected_config_head=expected_config_head,
            expected_config_parent=expected_config_parent,
            anchors=tuple(anchor),
            operator_anchor=operator_anchor,
        )
    except hq_beadyard_policy.PolicyRefreshError as exc:
        typer.echo(f"protected HQ policy refresh refused: {exc}", err=True)
        raise typer.Exit(1) from None
    except Exception:
        typer.echo("protected HQ policy refresh unavailable or conflicted", err=True)
        raise typer.Exit(1) from None
    typer.echo(json.dumps({"policy_digest": digest}, sort_keys=True))


def _render_beadyard(result, *, as_json: bool) -> None:
    payload = {
        "backend": result.backend,
        "state": result.state,
        "beadyard_id": result.beadyard_id,
        "revision": result.revision,
    }
    if as_json:
        typer.echo(json.dumps(payload, sort_keys=True))
    else:
        typer.echo(
            f"HQ beadyard: {result.state} ({result.backend}); "
            f"id={result.beadyard_id or '-'} revision={result.revision or '-'}"
        )


@hq_app.command(
    "clone",
    help="bootstrap a host with no local HQ: clone main + hydrate bead state from the "
    "configured hq.remote, so `hq bd ready` works afterward. A terminal is asked when it is "
    "unset; no address is ever guessed. Refuses if the local HQ already exists.",
)
def hq_clone(
    auto: bool = typer.Option(
        False, "--auto", help="never prompt (CI/headless); hq.remote must already be set"
    ),
):
    from . import hq

    hq.clone(auto=auto)


@hq_app.command(
    "restore",
    help="restore HQ from a pre-push backup: --list shows what exists; --level tar replaces "
    "the Dolt store, --level jsonl upserts the portable export (works with no readable "
    "store). --dry-run previews; a real restore needs --confirm.",
)
def hq_restore_cmd(
    list_only: bool = typer.Option(False, "--list", help="list available backups and exit"),
    from_dir: str = typer.Option(
        "", "--from", help="restore from this backup directory (default: newest)"
    ),
    level: str = typer.Option(
        "auto", "--level", help="auto | tar | jsonl (auto prefers tar, falls back to jsonl)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="preview the plan; no writes"),
    confirm: bool = typer.Option(
        False, "--confirm", help="proceed with a real restore, overwriting live HQ data"
    ),
):
    from pathlib import Path as _Path

    from . import config, hq_restore

    cfg = config.load()
    sets = hq_restore.list_backups(cfg)
    if list_only:
        hq_restore.echo_backups(sets)
        return
    if not sets:
        hq_restore.echo_backups(sets)
        raise typer.Exit(1)
    if from_dir:
        wanted = _Path(from_dir).expanduser()
        chosen = next((s for s in sets if s.directory == wanted or s.label == from_dir), None)
        if chosen is None:
            typer.echo(f"✗ no backup at {from_dir} — try --list", err=True)
            raise typer.Exit(1)
    else:
        chosen = sets[0]
    typer.echo(f"hq restore: {chosen.directory}")
    out = hq_restore.restore(cfg, chosen, level=level, dry_run=dry_run, confirm=confirm)
    hq_restore.echo_result(out)
    if not out.ok:
        raise typer.Exit(1)


@hq_app.command(
    "intake",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    add_help_option=False,
    help="HQ's OWN untriaged inbox (escalations filed by `bh escalate`). For the fleet-wide "
    f"cross-hive view use `{config.BINARY_ALIAS} hub intake` — bh-89wxf.2 stopped one verb "
    "carrying both scopes.",
)
def hq_intake_cmd(ctx: typer.Context):
    from . import hq

    hq.intake(ctx.args)


@hq_app.command(
    "bd",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    add_help_option=False,
    help="run a bd command against HQ's OWN store (authoritative hq-prefixed beads), "
    f"e.g. `{config.BINARY_ALIAS} hq bd ready`. The cross-hive view is "
    f"`{config.BINARY_ALIAS} hub bd`.",
)
def hq_bd_cmd(ctx: typer.Context):
    from . import hq

    hq.passthrough(ctx.args)


@app.command(
    "report",
    rich_help_panel=FLEET_PANEL,
    help="file a bug/feature/chore into a hive we own; lands as untriaged intake for triage.",
)
def report_cmd(
    hive: str = typer.Argument(
        ..., metavar="HIVE", help="target hive (prefix / triplet / org-repo)"
    ),
    title: str = typer.Argument(..., metavar="TITLE", help="report title"),
    report_type: str = typer.Option(
        "bug", "--type", "-t", metavar="TYPE", help="report type: bug | feature | chore"
    ),
    as_actor: str = typer.Option(
        "", "--as", metavar="ACTOR", help="reporting seat/human (stamped as bd --actor)"
    ),
    description: str = typer.Option(
        "", "--description", "-m", help="report body/description (or piped via stdin)"
    ),
):
    from . import report as report_mod
    from .identity import resolve_actor

    actor = resolve_actor(as_actor)
    if not description and not sys.stdin.isatty():
        description = sys.stdin.read()
    code, error, new_id = report_mod.file_report(
        hive, title, report_type, actor, description=description
    )
    if error:
        typer.echo(f"✗ {error}", err=True)
        raise typer.Exit(code)
    typer.echo(f"✓ filed {new_id} into '{hive}' as intake ({report_type}) — reported by {actor}")
    # Dedup on ENTRY: surface likely dupes so a colliding feature request is caught before it
    # buries the queue (the triage side runs the same `bd find-duplicates` pass). Best-effort.
    for pair in report_mod.entry_dupes(hive, new_id):
        other = (
            pair.get("issue_b_id") if pair.get("issue_a_id") == new_id else pair.get("issue_a_id")
        )
        typer.echo(f"  ⚠ likely duplicate of {other} — triage may reject/reroute this")


@app.command(
    "report-target",
    rich_help_panel=FLEET_PANEL,
    help=f"emit {config.BINARY_ALIAS}'s own report-channel descriptor "
    f"(where to file {config.BINARY_ALIAS} issues).",
)
def report_target_cmd(
    as_json: bool = typer.Option(
        False, "--json", help="emit a machine-readable JSON discovery document"
    ),
):
    from . import report_target as rt_mod

    raise typer.Exit(rt_mod.emit(as_json=as_json))


@app.command(
    "escalate",
    rich_help_panel=FLEET_PANEL,
    help=(
        "fire-and-forget escalation to HQ: name a tool problem, hand it up, and never block."
        " Without an HQ it files nothing, says so and names what to do instead."
    ),
)
def escalate_cmd(
    title: str = typer.Argument(..., metavar="TITLE", help="short description of the problem"),
    tool: str = typer.Option(
        "", "--tool", metavar="TOOL", help="name of the tool or verb that triggered the escalation"
    ),
    as_seat: str = typer.Option(
        "",
        "--as",
        metavar="SEAT",
        help="raiser's seat/crew (e.g. crew/dev1); defaults to $BH_DEV",
    ),
):
    from . import escalate as escalate_mod
    from .identity import resolve_actor

    seat = resolve_actor(as_seat)
    code, error, new_id = escalate_mod.file_escalation(title, tool=tool, seat=seat)
    if error:
        typer.echo(f"✗ {error}", err=True)
    if code:
        raise typer.Exit(code)  # without an HQ there is no error line: the warning says it all
    tool_note = f" [tool: {tool}]" if tool else ""
    typer.echo(f"✓ escalated {new_id} to HQ as intake:untriaged{tool_note} — raised by {seat}")


# ---- contribution plane: dossier + outbound editor --------------------------


@contrib_profile_app.command(
    "build",
    help="build/refresh the contribution dossier for an external upstream and store it "
    "(four layers → explicit go/no-go + authorship strategy).",
)
def contrib_profile_build(
    hive: str = _CONTRIB_HIVE_ARG,
):
    from . import contributor

    dossier = contributor.build_dossier(hive)
    contributor.store_dossier(dossier)
    typer.echo(contributor.render_dossier(dossier))


@contrib_profile_app.command(
    "show",
    help="render the stored contribution dossier for an external upstream (build it if absent).",
)
def contrib_profile_show(
    hive: str = _CONTRIB_HIVE_ARG,
    as_json: bool = typer.Option(False, "--json", help="emit the dossier as JSON"),
):
    import json
    from dataclasses import asdict

    from . import config as config_mod
    from . import contributor, registry

    entry = registry.resolve_hive(config_mod.load(), hive)
    dossier = contributor.load_dossier(registry.hive_key(entry))
    if dossier is None:
        typer.echo(
            f"✗ no stored dossier for '{hive}' — run "
            f"`{config.BINARY_ALIAS} hive contrib-profile build {hive}`",
            err=True,
        )
        raise typer.Exit(1)
    if as_json:
        typer.echo(json.dumps(asdict(dossier)))
        return
    stale = contributor.is_stale(dossier)
    typer.echo(contributor.render_dossier(dossier))
    if stale:
        typer.echo(
            f"\n⚠ dossier is stale — refresh with "
            f"`{config.BINARY_ALIAS} hive contrib-profile build {hive}`"
        )


@contrib_app.command(
    "outbound",
    help="the contributor's outbound editor: list the external hive's outbound:pending queue and "
    "the bd find-duplicates pairs touching it (aggregate related items before publish).",
)
def contrib_outbound(
    hive: str = _CONTRIB_HIVE_ARG,
    as_json: bool = typer.Option(False, "--json", help="emit {rows, dupes} as JSON"),
):
    import json

    from . import config as config_mod
    from . import contributor, registry, report

    cfg = config_mod.load()
    entry = registry.resolve_hive(cfg, hive)
    target, _pushed = report._target(cfg, entry)
    if target is None:
        typer.echo(
            f"✗ external hive '{hive}' is not cloned and has no remote beads data to read", err=True
        )
        raise typer.Exit(1)
    payload = contributor.outbound_queue(target)
    rows, dupes = payload["rows"], payload["dupes"]
    if as_json:
        typer.echo(json.dumps(payload))
        return
    if not rows:
        typer.echo(f"✓ no outbound:pending candidates for '{hive}' — the queue is clear")
        return
    typer.echo(f"outbound:pending for '{hive}': {len(rows)}")
    for r in rows:
        note = _dupe_note(dupes, r.get("id"))
        typer.echo(f"  {r.get('id')}  [{r.get('issue_type', '?')}]  {r.get('title', '')}{note}")
    typer.echo(
        f"  curate, then `{config.BINARY_ALIAS} contrib publish {hive} <id>`: it shows what would "
        "be made public and waits for a person to approve it; run it again to send"
    )


def _dupe_note(pairs, bead_id) -> str:
    """A ' ⚠ likely dup of <ids>' suffix for a bead the dedupe pass flags ('' when none)."""
    others = []
    for p in pairs:
        if p.get("issue_a_id") == bead_id:
            others.append(p.get("issue_b_id"))
        elif p.get("issue_b_id") == bead_id:
            others.append(p.get("issue_a_id"))
    others = [o for o in others if o]
    return f"  ⚠ likely dup of {', '.join(others)}" if others else ""


@contrib_app.command(
    "publish",
    help="file ONE curated outbound bead as a new public GitHub issue. The first run shows the "
    "exact title, text and labels, opens the approval for them and stops; after a person "
    "approves, running it again sends them, once. Updating an issue isn't supported yet. "
    "Refuses a non-contributor seat.",
)
def contrib_publish(
    hive: str = _CONTRIB_HIVE_ARG,
    bead: str = typer.Argument(..., metavar="BEAD", help="the outbound:pending bead to file"),
    external_ref: str = typer.Option(
        "", "--external-ref", metavar="GH_REF", help="refused: bh sets the reference itself"
    ),
    as_seat: str = typer.Option(
        "", "--as", metavar="SEAT", help="contributor seat (contrib/<name>); defaults to $BH_DEV"
    ),
):
    from . import config as config_mod
    from . import contributor, registry, report
    from .identity import resolve_actor

    cfg = config_mod.load()
    entry = registry.resolve_hive(cfg, hive)
    target, _pushed = report._target(cfg, entry)
    if target is None:
        typer.echo(
            f"✗ external hive '{hive}' is not cloned and has no remote beads data to read", err=True
        )
        raise typer.Exit(1)
    actor = resolve_actor(as_seat)
    code, error, message = contributor.publish(target, bead, actor, external_ref=external_ref)
    if error:
        typer.echo(f"✗ {error}", err=True)
        raise typer.Exit(code)
    typer.echo(message)


# ---- bd / git (passthrough) -------------------------------------------------


# One handler and registration for this tree and the `bd` fast path (bh-zlsng).
bd_passthrough = bd_passthrough_cli.register(app, rich_help_panel=PASSTHROUGH_PANEL)


@app.command(
    "git",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    add_help_option=False,
    rich_help_panel=PASSTHROUGH_PANEL,
    help="Passthrough to git (incl. git workspace). "
    f"`{config.BINARY_ALIAS} git workspace --help` → git-workspace.",
)
def git_passthrough(ctx: typer.Context):
    if not config.git_pass_enabled():
        otel.count_passthrough("git", allowed=False)
        typer.echo(
            f"✗ `{config.BINARY_ALIAS} git` passthrough is disabled "
            "(passthrough.git_enabled=false).\n"
            "  Set BH_GIT_PASS_ENABLED=1 (or BH_DEBUG=1) to override.",
            err=True,
        )
        raise typer.Exit(1)
    otel.count_passthrough("git", allowed=True)
    from . import git as git_mod

    mode, target = ctx.obj or ("cwd", None)
    git_mod.passthrough(mode, target, ctx.args)


# ---- hive --------------------------------------------------------------------

# ponytail: hive_init (13 params) and hive_onboard (15) are Repowise primitive-obsession
# findings, deferred rather than collapsed into a params dataclass. Each parameter is a
# distinct Typer CLI flag with its own --help text; Typer binds flags 1:1 to function
# parameters, so a dataclass wrapper wouldn't shrink the flag surface — it would add an
# indirection layer (build the dataclass from the individual Typer-bound args, then unpack it
# again to call hive.init/hive.onboard) for zero reduction in what the user types or what the
# signature exposes. The real duplication between the two commands — the plugin-mode
# --claude/--skills guard — IS extracted below, which is the actual mechanical win available
# here without restructuring the Typer wiring itself.


def _reject_claude_skills_conflict_in_plugin_mode(claude: bool, skills: bool) -> None:
    """`hive init`/`hive onboard` shared guard: in plugin mode, --skills is incompatible with
    --claude (the plugin already vends skills, so a separate local copy is redundant). Exits 1
    with a clear message on the conflict; a no-op otherwise."""
    if not (claude and skills):
        return
    try:
        cfg = config.load()
    except Exception:
        cfg = {}
    if config.claude_source(cfg) == "plugin":
        typer.echo(
            "✗ --claude --skills conflict: in plugin mode the agf plugin already vends "
            "skills — drop --skills (or set claude.source: copy in ~/.beadhive/config.yaml to "
            "use the legacy copy path).",
            err=True,
        )
        raise typer.Exit(1)


def _reject_global_without_claude_or_codex(global_grant: bool, claude: bool, codex: bool) -> None:
    """`hive init`/`hive onboard` shared guard: --global is a modifier on --claude/--codex, not
    a standalone flag — bare `--global` with neither would silently do nothing."""
    if global_grant and not (claude or codex):
        typer.echo(
            "✗ --global needs --claude and/or --codex — it's a modifier on those grants, not "
            "a standalone flag.",
            err=True,
        )
        raise typer.Exit(1)


@hive_app.command("init")
def hive_init(
    furnish: bool = typer.Option(
        None,
        "--furnish/--no-furnish",
        help="declare tracked in-repo AGF furniture (scaffolding committed to history) — an "
        "ownership-gated, per-hive opt-in; default is zero-footprint (nothing tracked, "
        "nothing committed). --claude/--agents/--skills imply --furnish.",
    ),
    claude: bool = typer.Option(
        False,
        "--claude",
        help="install .claude/ settings: shared settings.json (SessionStart hook + "
        "bd-remember deny) + a host-local settings.local.json sandbox grant for this "
        "hive's worktree subtree",
    ),
    skills: bool = typer.Option(
        False,
        "--skills",
        help="copy bundled role skills into ./skills; with --claude also symlink .claude/skills",
    ),
    observaloop: bool = typer.Option(
        False,
        "--observaloop",
        help="stand up this hive's observaloop profile (ensure+up) and apply the "
        f"{config.BINARY_ALIAS} Grafana telemetry dashboard; best-effort — warns + continues "
        "when observaloop/docker/the visualizer is absent or otel is off",
    ),
    agents: bool = typer.Option(
        False,
        "--agents",
        help="install an AGENTS.md AGF hint stanza (points harnesses at `bh hive ready`); "
        "with --claude the same stanza is added to CLAUDE.md. Non-destructive "
        "(managed marked block); -f refreshes an existing block",
    ),
    opencode: bool = typer.Option(
        False,
        "--opencode",
        help="furnish for OpenCode: opencode.json (bh MCP server + permission rules "
        "auto-allowing read-only bd/bh + bh-mcp calls), translated seat agent defs under "
        ".opencode/agents/, a global skills install (~/.config/opencode/skills/), the "
        "bd-steer plugin under .opencode/plugins/ (steers raw `bd` to `bh bd`), and the "
        "AGENTS.md AGF hint stanza",
    ),
    codex: bool = typer.Option(
        False,
        "--codex",
        help="write a project-local, git-excluded Codex sandbox grant (.codex/config.toml, "
        "[sandbox_workspace_write].writable_roots) covering this hive's own worktree "
        "subtree — the Codex-native twin of --claude's settings.local.json grant",
    ),
    global_grant: bool = typer.Option(
        False,
        "--global",
        help="modifier on --claude/--codex: grant the WHOLE shared worktrees_root() (every "
        "hive's worktrees, not just this one) in the harness's GLOBAL config instead of this "
        "hive's own subtree — ~/.claude/settings.json for --claude, ~/.codex/config.toml for "
        "--codex. One-time, coarser-grained, opt-in; broader blast radius than the per-hive "
        "grant, which stays the default. Requires --claude and/or --codex.",
    ),
    force: bool = typer.Option(
        False,
        "-f",
        "--force",
        help="re-register an already-configured hive (re-classify kind; the registered "
        "prefix is preserved) and overwrite existing skills instead of "
        "preserving/skipping them",
    ),
    kind: str = typer.Option("", help="override: org-native|personal|prototype|fork|external"),
    prefix: str = typer.Option("", help="override the derived prefix"),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="required to init a fork or to change a registered prefix (orphans bead IDs)",
    ),
    plugin: list[str] = _PLUGIN_OPT,
    dry_run: bool = typer.Option(False, "--dry-run", help="print plan, change nothing"),
    skip_check: str = typer.Option(
        "",
        "--skip-check",
        help="comma-separated preflight check id(s) to downgrade from failure to warning "
        "(overridable checks only, e.g. dirty-tree,on-default-branch); ids show under --dry-run",
    ),
):
    from . import hive

    _reject_claude_skills_conflict_in_plugin_mode(claude, skills)
    _reject_global_without_claude_or_codex(global_grant, claude, codex)

    hive.init(
        furnish=furnish,
        claude=claude,
        skills=skills,
        observaloop=observaloop,
        agents=agents,
        opencode=opencode,
        codex=codex,
        global_grant=global_grant,
        plugins=plugin,
        force=force,
        kind=kind,
        prefix=prefix,
        yes=yes,
        dry_run=dry_run,
        skip_check=skip_check,
    )


@hive_app.command("add", help="register a hive from a provider/org/repo triplet (no cwd/bd init).")
def hive_add(
    hive_id: str = typer.Argument(..., metavar="PROVIDER/ORG/REPO"),
    prefix: str = typer.Option("", help="override the derived prefix"),
    kind: str = typer.Option("", help="org-native|personal|prototype|fork|external"),
    upstream: str = typer.Option("", help="upstream org/repo (for forks)"),
):
    from . import hive_services
    from .modules.hives import RegisterHiveRequest

    identity = hive_services.identity_from_legacy_triplet(hive_id)
    hive_services.hive_lifecycle_service().register(
        RegisterHiveRequest(identity, prefix=prefix, kind=kind, upstream=upstream)
    )


@hive_app.command(
    "rm",
    help="FLEET-WIDE: unregister a hive by id (registry-only; leaves .beads/repo intact). "
    "managed_repos is shared fleet truth, so this drops the hive for every host, not just "
    "this one — for a host-local drop that keeps the hive registered, see `bh hive reclaim`. "
    "Requires --confirm; --dry-run previews with zero mutation.",
)
def hive_rm(
    hive_id: str = typer.Argument(..., metavar="HIVE_ID"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print what would be unregistered and change nothing"
    ),
    confirm: bool = typer.Option(
        False, "--confirm", help="proceed with the FLEET-WIDE unregister (every host loses it)"
    ),
):
    from . import hive

    hive.rm(hive_id, dry_run=dry_run, confirm=confirm)


@hive_app.command(
    "retire",
    help="FLEET-WIDE: guarded teardown of a hive: assess → (backup|consent) → worktree "
    "teardown → soft-archive the clone → unregister. The unregister step drops managed_repos "
    "fleet-wide (every host loses this hive), even though the clone/worktree teardown only "
    "affects this host — for a host-local-only drop that leaves the hive registered for the "
    "fleet, use `bh hive reclaim` instead. Refuses to lose unbacked work without --backup or "
    "--confirm. --dry-run previews the full plan with zero mutation; --purge hard-deletes the "
    "clone instead of archiving it (still gated).",
)
def hive_retire(
    hive_id: str = typer.Argument(..., metavar="HIVE_ID"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print the full plan and change nothing (default-safe)"
    ),
    backup: bool = typer.Option(
        False, "--backup", help="snapshot unpushed/dirty work to durable wip branches first"
    ),
    confirm: bool = typer.Option(
        False, "--confirm", help="proceed past the safety gate, explicitly accepting data loss"
    ),
    purge: bool = typer.Option(
        False, "--purge", help="hard-delete the clone instead of soft-archiving it (still gated)"
    ),
    discard: bool = typer.Option(
        False,
        "--discard",
        help="delete the files the refusal listed, and any other such file there when this "
        "runs (they may exist nowhere else); "
        "--confirm does not imply it",
    ),
):
    from . import hive_services
    from .modules.hives import RetireHiveRequest, RetireScope

    result = hive_services.hive_lifecycle_service().retire(
        RetireHiveRequest(
            hive_id,
            scope=RetireScope.FLEET,
            dry_run=dry_run,
            backup=backup,
            confirm=confirm,
            purge=purge,
            discard=discard,
        )
    )
    _render_retire_result(result)
    if not result.successful:
        raise typer.Exit(1)


@hive_app.command(
    "reclaim",
    help="HOST-LOCAL: guarded teardown of a hive's clone/worktrees on THIS host only — "
    "identical assess → (backup|consent) → worktree teardown → soft-archive the clone as "
    "`bh hive retire`, but never unregisters: managed_repos (and every other host's copy) is "
    "left untouched, so the hive stays registered for the fleet. Use this when only this "
    "host no longer wants a local copy. Refuses to lose unbacked work without --backup or "
    "--confirm. --dry-run previews the full plan with zero mutation; --purge hard-deletes the "
    "clone instead of archiving it (still gated).",
)
def hive_reclaim(
    hive_id: str = typer.Argument(..., metavar="HIVE_ID"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print the full plan and change nothing (default-safe)"
    ),
    backup: bool = typer.Option(
        False, "--backup", help="snapshot unpushed/dirty work to durable wip branches first"
    ),
    confirm: bool = typer.Option(
        False, "--confirm", help="proceed past the safety gate, explicitly accepting data loss"
    ),
    purge: bool = typer.Option(
        False, "--purge", help="hard-delete the clone instead of soft-archiving it (still gated)"
    ),
    discard: bool = typer.Option(
        False,
        "--discard",
        help="delete the files the refusal listed, and any other such file there when this "
        "runs (they may exist nowhere else); "
        "--confirm does not imply it",
    ),
):
    from . import hive_services
    from .modules.hives import RetireHiveRequest, RetireScope

    result = hive_services.hive_lifecycle_service().retire(
        RetireHiveRequest(
            hive_id,
            scope=RetireScope.HOST,
            dry_run=dry_run,
            backup=backup,
            confirm=confirm,
            purge=purge,
            discard=discard,
        )
    )
    _render_retire_result(result)
    if not result.successful:
        raise typer.Exit(1)


def _render_retire_result(result) -> None:
    for event in result.events:
        typer.echo(_retire_event_text(result, event), err=event.error)


def _retire_event_text(result, event) -> str:
    """Project semantic retirement facts into the established CLI text."""

    facts = event.facts
    action = "retire" if result.scope.value == "fleet" else "reclaim"
    prefix = "DRY-RUN " if result.dry_run else ""
    code = event.code
    if code == "operation":
        return f"{prefix}{action} {facts['identity']}"
    if code == "clone":
        return f"  clone: {facts['path']}"
    if code == "scope":
        return (
            "  scope: host-local — managed_repos is untouched; "
            f"{facts['identity']} stays registered for the fleet"
        )
    if code == "clone_missing":
        return f"✗ clone path does not exist: {facts['path']}"
    if code == "assessment":
        return f"  assess: {facts['verdict']}"
    if code in {"assessment_reason", "backup_reason", "dirty_worktree", "failed_worktree"}:
        return f"    - {facts['reason']}"
    if code == "worktree_removed":
        verb = "would remove" if result.dry_run else "removed"
        return f"  worktree: {verb} {facts['path']}"
    if code == "unique_files":
        return f"✗ refusing: {facts['path']}: {facts['reason']}"
    if code == "cannot_remove":
        return f"✗ refusing: {facts['path']}: {facts['reason']}; nothing was removed or changed"
    if code == "server_refused":
        return f"✗ refusing: {facts['path']}: {facts['reason']}"
    if code == "server_would_stop":
        return f"  dolt server: would stop the clone's own ({facts['pids']})"
    if code == "server_stopped":
        return f"  dolt server: stopped the clone's own ({facts['pids']})"
    if code == "server_unknown":
        return f"  dolt server: could not tell ({facts['reason']}); --confirm accepts that"
    if code == "discard_hint":
        return (
            "  nothing was removed or changed; save what you need, or delete it with: "
            f"`{facts['command']}`"
        )
    if code == "discarded":
        verb = "would discard" if result.dry_run else "discarded"
        return f"  {verb} from {facts['path']}: {facts['files']}"
    if code == "held_record":
        return (
            f"  ⚠ {facts['holds']}; it goes into {facts['archive']} with the clone, where "
            f"`{config.BINARY_ALIAS} hive archive prune` keeps such an archive"
        )
    if code == "changed_since_assessed":
        return f"✗ refusing: {facts['path']} changed since it was assessed; it was kept"
    if code == "purge":
        verb = "would rm -rf" if result.dry_run else "rm -rf"
        return f"  purge: {verb} {facts['path']}"
    if code == "archive":
        verb = "would move" if result.dry_run else "moved"
        return f"  archive: {verb} {facts['source']} → {facts['destination']}"
    if code == "archive_exists":
        return f"✗ archive destination already exists: {facts['path']}"
    if code == "unregister":
        return (
            f"  unregister: would drop {facts['identity']} from the registry "
            "(fleet-wide — every host loses this hive)"
        )
    if code == "registry_retained":
        return f"  registry: left untouched — {facts['identity']} remains registered for the fleet"
    if code == "plugin_preview":
        return f"  plugin {facts['plugin']}: would notify of retire (manual removal)"
    if code == "plugin_failed":
        return f"  plugin {facts['plugin']}: notify failed ({facts['reason']})"
    if code == "complete":
        return "✓ dry-run complete — nothing changed" if result.dry_run else f"✓ {action} complete"
    if code == "backup_failed":
        return f"✗ backup failed: {facts['reason']}"
    if code == "nothing_deleted":
        return "  nothing was deleted — resolve the error and retry"
    if code == "backup_incomplete_accepted":
        return "  backup: incomplete — --confirm accepts the remaining loss"
    if code == "backup_unsafe":
        return "✗ refusing: backup did not make the repository safe:"
    if code == "confirm_hint":
        hints = {
            "remaining_loss": "  pass --confirm to accept the remaining loss",
            "blocked": "  pass --confirm to override and proceed anyway",
            "teardown": "  resolve the failure, or pass --confirm to proceed anyway",
        }
        return hints[facts["kind"]]
    if code == "backup_skipped":
        return "  backup: skipped — --confirm accepts the data loss"
    if code == "unbacked_work":
        return "✗ refusing: repository has unbacked work that would be lost"
    if code == "backup_hint":
        return (
            "  pass --backup to snapshot it durably, or --confirm to accept the loss"
            if facts["subject"] == "repository"
            else "  pass --backup to snapshot them, or --confirm to accept the loss"
        )
    if code == "blocked_overridden":
        return "  assess: BLOCKED overridden by --confirm"
    if code == "assessment_blocked":
        return "✗ refusing: assessment is BLOCKED (see reasons above)"
    if code == "dirty_worktree_accepted":
        return f"  worktree: keeping dirty {facts['path']} — --confirm accepts the loss"
    if code == "dirty_worktrees":
        return "✗ refusing: dirty worktrees hold unbacked work:"
    if code == "teardown_failed_accepted":
        return f"  worktree: FAILED to remove {facts['path']} — --confirm proceeds anyway"
    if code == "teardown_failed":
        return "✗ refusing: worktree teardown failed (live worktrees remain):"
    if code == "backup":
        verb = "would back up" if result.dry_run else "backed up"
        return f"  backup: {verb} {facts['label']} {facts['path']}"
    if code == "backup_action":
        return f"    · {facts['action']}"
    raise ValueError(f"unknown retirement event: {code}")


# ---- hive sync: remotes (bd dolt push/pull) + peers (bd federation sync) -----------------
#
# bh-ummb9: one sync verb, two subcommands, because bd's two mechanisms are exactly inverted
# in capability (remotes: push/pull, no bidirectional-in-one-call; federation: bidirectional
# `sync`, no single-direction verb) — see docs/design/hive-sync-unification-molecule.yaml for
# the full rationale.
#
# COMPOSITION NOTE (bh-ummb9.1, checked before building anything else): a plain
# `typer.Typer(invoke_without_command=True)` + callback does NOT compose with a positional
# `[HIVE]...` argument on that callback — Click's Group parses its own declared params
# (greedily, `nargs=-1`) before it ever looks for a subcommand name, so `bh hive sync remotes`
# gets swallowed whole as `hive=["remotes"]` instead of dispatching to the `remotes` command
# (verified interactively: with the positional argument present, `sync remotes --all` prints
# the *default* callback's output, never `remotes`'s). Flag-only groups don't hit this — only
# the plural positional argument does, which the "no subcommand = remotes, HIVE... allowed
# bare" shape requires. `DefaultGroup` below is the documented fallback made to work in-tree
# rather than the uglier bare-forwarding one: it strips its own positional Arguments out of
# `self.params` for exactly one parse when the first token names a real subcommand
# (`remotes`/`peers`), so Click's normal dispatch takes over; any other first token (a hive
# name, `--all`, nothing) falls through to the callback exactly as before. Known limitation
# inherited from `nargs=-1` generally (put flags before positional hives:
# `sync --dry-run myhive`, not `sync myhive --dry-run` — the latter also swallows `--dry-run`
# as a second hive name, same as any other Click command with a trailing variadic argument).
class DefaultGroup(TyperGroup):
    def parse_args(self, ctx: typer.Context, args: list[str]) -> list[str]:
        if args and args[0] in self.commands:
            saved = self.params
            self.params = [p for p in saved if getattr(p, "param_type_name", "") != "argument"]
            try:
                return super().parse_args(ctx, args)
            finally:
                self.params = saved
        return super().parse_args(ctx, args)


sync_app = typer.Typer(
    invoke_without_command=True,
    cls=DefaultGroup,
    help="bead-state sync: `remotes` (bd dolt push/pull) or `peers` (bd federation sync). "
    "No subcommand = remotes, the common case.",
)


def _hive_args_ok(hive: list[str], all_hives: bool) -> bool:
    """Exactly one of positional HIVE(s) or --all — same "pick a target" rule both verbs
    have always enforced, extended to the now-plural HIVE... form."""
    return bool(hive) != all_hives


def _pull_push_flags(pull: bool, push: bool) -> tuple[bool, bool]:
    """`--pull`/`--push` are mutually exclusive; absence of both means both (pull-then-push —
    the actual pull-first sequencing is bh-ummb9.2's job, this only routes the flags)."""
    if pull and push:
        typer.echo("✗ --pull and --push are mutually exclusive", err=True)
        raise typer.Exit(1)
    if not pull and not push:
        return True, True
    return pull, push


def _backfill_after_sync(plan) -> None:
    """The ``sync`` trigger of ``backfill.continuous``: a no-op unless the hive enabled it, and
    it never fails the sync (a problem is a warning)."""
    pulled = list(getattr(plan, "pulled", ()) or ())
    if not pulled:
        return
    try:
        cfg = config.load()
        from .backfill_effective import continuous_may_run

        if not continuous_may_run(cfg):
            return  # off by default (host block and every hive overlay): nothing imported
        from . import backfill_cli, backfill_continuous

        hives = []
        for hive_id in pulled:
            entry = registry.resolve_hive(cfg, hive_id)
            if entry is not None:
                ref = str(config.integration_branch(cfg, entry))
                hives.append((entry, Path(registry.hive_dir_for(cfg, hive_id)), ref))
        backfill_continuous.after_sync(cfg, config.home(), backfill_cli, hives)
    except Exception as exc:  # noqa: BLE001 - the sync has pulled; this is bookkeeping
        typer.echo(f"⚠ continuous backfill did not run (the sync is unaffected): {exc}", err=True)


def _run_sync_remotes(
    hive: list[str],
    all_hives: bool,
    remote: str | None,
    pull: bool,
    push: bool,
    dry_run: bool,
    force: bool,
    verbose: bool = False,
) -> None:
    from . import sync_remote

    if not _hive_args_ok(hive, all_hives):
        typer.echo("✗ pass one or more HIVE, or --all", err=True)
        raise typer.Exit(1)
    do_pull, do_push = _pull_push_flags(pull, push)

    plan = sync_remote.sync_remote(
        dry_run=dry_run,
        verbose=verbose,
        hive_ids=list(hive) if hive else None,
        pull=do_pull,
        push=do_push,
        remote=remote or "",
        force=force,
        # An explicit --push is an explicit flush (bh-kptl2v): a hive whose hive.sync loop is its
        # single pusher waits for that push; the default pull-then-push only requests one.
        pusher=sync_remote.PUSHER_AWAIT if push else sync_remote.PUSHER_REQUEST,
    )
    if do_pull and not dry_run:
        _backfill_after_sync(plan)
    if plan.offending:
        raise typer.Exit(1)


def _run_sync_peers(
    hive: list[str],
    all_hives: bool,
    peer: str | None,
    strategy: str | None,
    dry_run: bool,
    as_json: bool = False,
) -> None:
    from . import hive_sync

    if not _hive_args_ok(hive, all_hives):
        typer.echo("✗ pass one or more HIVE, or --all", err=True)
        raise typer.Exit(1)
    if strategy and strategy not in hive_sync.STRATEGIES:
        typer.echo(f"✗ --strategy must be ours|theirs (got {strategy!r})", err=True)
        raise typer.Exit(1)
    if as_json and not dry_run:
        typer.echo("✗ --json is read-only and requires --dry-run", err=True)
        raise typer.Exit(1)

    offending = hive_sync.hive_sync(
        hive_ids=list(hive) if hive else None,
        peer=peer,
        strategy=strategy,
        dry_run=dry_run,
        as_json=as_json,
    )
    if offending:
        raise typer.Exit(1)


_HIVE_ARG = typer.Argument(
    None, metavar="[HIVE]...", help="one or more registered hives (prefix / triplet / org/repo)"
)
_ALL_OPT = typer.Option(
    False,
    "--all",
    help="target every registered hive (HQ excluded; remote-only hives are reported and skipped)",
)
_DRY_RUN_OPT = typer.Option(False, "--dry-run", help="print the plan and change nothing")


@sync_app.callback(invoke_without_command=True)
def sync_default(
    ctx: typer.Context,
    hive: list[str] = _HIVE_ARG,
    all_hives: bool = _ALL_OPT,
    remote: str = typer.Option(
        None, "--remote", help="target a named dolt remote instead of every configured one"
    ),
    pull: bool = typer.Option(False, "--pull", help="pull only (skip push)"),
    push: bool = typer.Option(False, "--push", help="push only (skip pull)"),
    dry_run: bool = _DRY_RUN_OPT,
    force: bool = typer.Option(False, "--force", help="bd dolt push --force"),
):
    """No subcommand = `remotes`, the common case: pull then push every targeted hive's dolt
    remote(s)."""
    if ctx.invoked_subcommand is not None:
        return
    _run_sync_remotes(hive, all_hives, remote, pull, push, dry_run, force)


@sync_app.command(
    "remotes",
    help="bd dolt push/pull with a hive's dolt remote(s). Default (no --pull/--push): pull "
    "then push. --dry-run reports only, zero mutation.",
)
def sync_remotes_cmd(
    hive: list[str] = _HIVE_ARG,
    all_hives: bool = _ALL_OPT,
    remote: str = typer.Option(
        None, "--remote", help="target a named dolt remote instead of every configured one"
    ),
    pull: bool = typer.Option(False, "--pull", help="pull only (skip push)"),
    push: bool = typer.Option(False, "--push", help="push only (skip pull)"),
    dry_run: bool = _DRY_RUN_OPT,
    force: bool = typer.Option(False, "--force", help="bd dolt push --force"),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="for hives classified unpushed-dolt (embedded engine, dolt_status 'unknown'), "
        "also print a bounded list of recently-updated beads as approximate context.",
    ),
):
    _run_sync_remotes(hive, all_hives, remote, pull, push, dry_run, force, verbose)


@sync_app.command(
    "peers",
    help="bidirectional bead-state sync with a hive's federation peer(s) (bd federation sync): "
    "pull + push authoritative dolt state in one step, pausing on conflicts (re-run with "
    "--strategy ours|theirs). No --pull/--push — bd exposes no single-direction peer verb.",
)
def sync_peers_cmd(
    hive: list[str] = _HIVE_ARG,
    all_hives: bool = _ALL_OPT,
    peer: str = typer.Option(None, "--peer", help="target a named federation peer, or 'all'"),
    strategy: str = typer.Option(
        None,
        "--strategy",
        help="conflict resolution: ours|theirs (omit → pause and report conflicted tables)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="read-only: perform a timeout-bounded remote observation and sync nothing",
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="with --dry-run, emit versioned revision comparisons; never performs sync mutation",
    ),
):
    _run_sync_peers(hive, all_hives, peer, strategy, dry_run, as_json)


hive_app.add_typer(sync_app, name="sync", rich_help_panel=HIVE_PANEL)


@hive_app.command(
    "flush",
    help="ask the hive.sync single pusher (hive.sync.single_pusher) to push this hive's bead "
    "state now; --wait blocks until that push lands and exits 1 when it fails or times out. "
    "With the key off the hive's verbs push inline and there is nothing to flush.",
)
def hive_flush(
    hive_id: str = typer.Argument("", help="hive to flush (default: the hive owning cwd)"),
    wait: bool = typer.Option(
        False, "--wait", help="block until the pusher's push of it lands (or fails)"
    ),
    timeout: int = typer.Option(
        1800, "--timeout", min=1, help="seconds --wait waits before exiting 1"
    ),
):
    from . import state_pusher

    try:
        cfg = config.load()
    except FileNotFoundError:
        # No bh config: no hive can have hive.sync.single_pusher on, so nothing waits for a
        # pusher (`just push` / `just release` call this before git connects).
        cfg = {}
    code = state_pusher.flush_cmd(cfg, hive_id, wait=wait, timeout_s=float(timeout))
    if code:
        raise typer.Exit(code)


def _run_hive_remote(
    hive: list[str], all_hives: bool, reconcile: bool, dry_run: bool, as_json: bool
) -> None:
    import json as _json

    from . import dolt_remote_reconcile

    if not _hive_args_ok(hive or [], all_hives):
        typer.echo("✗ pass one or more HIVE, or --all", err=True)
        raise typer.Exit(1)
    preview = dry_run or not reconcile
    try:
        reports = dolt_remote_reconcile.reconcile(
            list(hive or []) or None, dry_run=preview, cfg=config.load()
        )
    except (KeyError, ValueError) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    title = "reconcile" if reconcile or dry_run else "status"
    if as_json:
        payload = dolt_remote_reconcile.to_json(reports, dry_run=preview)
        typer.echo(_json.dumps(payload, indent=2))
    else:
        for line in dolt_remote_reconcile.render(reports, dry_run=preview, title=title):
            typer.echo(line)
    if any(report.failing for report in reports):
        raise typer.Exit(1)


class RemoteGroup(DefaultGroup):
    """`DefaultGroup` for `hive remote`, whose legacy form took options AFTER the hives
    (`hive remote ac-api --reconcile --json`). A Click group stops option parsing at the first
    positional; when the first token is not a subcommand this group instead parses exactly like
    the plain command it used to be (interspersed options allowed)."""

    def parse_args(self, ctx: typer.Context, args: list[str]) -> list[str]:
        if not (args and args[0] in self.commands):
            ctx.allow_interspersed_args = True
        return super().parse_args(ctx, args)


remote_app = typer.Typer(
    invoke_without_command=True,
    cls=RemoteGroup,
    help="hive remotes: `sync` a tracker store (pull the tracker, push its Dolt replica). "
    "Without a subcommand, `bh hive remote [HIVE]... [--reconcile]` compares each hive's "
    "HQ-declared Dolt remote with bd's registration, exactly as before.",
)


# COMPATIBILITY (bh-31rf7): `hive remote` used to be a plain command taking `[HIVE]...`. It is
# now a group so `hive remote sync` can exist, and it reuses `DefaultGroup` (see the long note at
# `hive sync`): when the first token names a real subcommand (`sync`) Click dispatches to it;
# any other first token (a hive id, `--all`, an option, nothing) falls through to this callback
# with the original signature, so `bh hive remote [HIVE]... [--all] [--reconcile] [--dry-run]
# [--json]` behaves byte-for-byte as before. The callback is catalogued as the operation
# `hive.remote` (its path is unchanged, so wire consumers see no change); the tree adapter binds
# it as the group default (adapters/cli/declarations.GROUP_DEFAULT_COMMANDS).
@remote_app.callback(
    invoke_without_command=True,
    help="compare each hive's HQ-declared Dolt remote (managed_repos[].dolt_remote) with bd's "
    "registration. Read-only unless --reconcile, which installs a MISSING registration "
    "(idempotent) and never replaces, removes, pushes or pulls. Subcommand: `sync`.",
)
def hive_remote(
    ctx: typer.Context,
    hive: list[str] = _HIVE_ARG,
    all_hives: bool = _ALL_OPT,
    reconcile: bool = typer.Option(
        False, "--reconcile", help="install a missing HQ-declared registration"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="with --reconcile: report the exact mutation, change nothing"
    ),
    as_json: bool = typer.Option(False, "--json", help="emit the versioned report"),
):
    if ctx.invoked_subcommand is not None:
        return
    _run_hive_remote(hive, all_hives, reconcile, dry_run, as_json)


@remote_app.command(
    "sync",
    help="sync one TRACKER store (e.g. the public GitHub-Issues store): pull from the tracker "
    "(authoritative), then fast-forward push the store to its Git Dolt replica "
    "(refs/dolt/data). --pull-only stops after the pull. --force-with-lease <old-sha> --confirm "
    "is the one-time compare-and-swap REPLACEMENT of a non-fast-forward replica (review it first "
    "with --dry-run; moves no branch or tag; there is no bare --force). Internal stores keep "
    "`bh hive sync remotes`.",
)
def hive_remote_sync(
    hive_id: str = typer.Argument(..., metavar="HIVE", help="the hive whose store to sync"),
    store: str = typer.Option(
        ..., "--store", help="the tracker store (its prefix, or `public`) to sync"
    ),
    pull_only: bool = typer.Option(
        False, "--pull-only", help="pull from the tracker only; push nothing"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="name what would happen, write nothing"),
    as_json: bool = typer.Option(False, "--json", help="emit the versioned report"),
    force_with_lease: str = typer.Option(
        "",
        "--force-with-lease",
        help="REPLACE the replica's refs/dolt/data iff it is still this full SHA (off by default)",
    ),
    confirm: bool = typer.Option(
        False, "--confirm", help="with --force-with-lease: confirm the destructive replacement"
    ),
):
    from . import github_projection, github_repull, public_publish, store_target, tracker_sync

    cfg = config.load()
    entry = registry.resolve_hive(cfg, hive_id)
    try:
        overlap = None if force_with_lease else github_repull.for_config(cfg, entry, config.home())
        report = tracker_sync.sync(
            entry,
            store,
            cfg=cfg,
            pull_only=pull_only,
            dry_run=dry_run,
            force_with_lease=force_with_lease,
            confirmed=confirm,
            overlap_repull=overlap,
        )
    except (
        github_repull.RepullUnavailable,
        tracker_sync.TrackerSyncError,
        public_publish.PublishError,
        github_projection.ProjectionError,
        store_target.StoreResolutionError,
    ) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    if as_json:
        jsonout.emit(tracker_sync.payload(report))
    else:
        for line in tracker_sync.render(report):
            typer.echo(line)
    if not report.ok:
        raise typer.Exit(1)


hive_app.add_typer(remote_app, name="remote", rich_help_panel=HIVE_PANEL)


@hive_app.command(
    "project-issues",
    help="DEPRECATED alias of `bh hive remote sync HIVE --store <tracker store> --pull-only`: "
    "pull one hive's GitHub Issues into its configured PUBLIC bead store "
    "(`bd github sync --pull-only`; GitHub is authoritative). Never pushes to GitHub, never "
    "touches the internal store; refuses a hive without a pull-only github-issues public store. "
    "Credentials stay ambient (GITHUB_TOKEN / GH_TOKEN / gh auth) and are never printed.",
)
def hive_project_issues(
    hive_id: str = typer.Argument(..., metavar="HIVE", help="the hive whose issues to project"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="show what would be imported or updated, write nothing"
    ),
    as_json: bool = typer.Option(False, "--json", help="emit the versioned report"),
):
    from . import github_projection, github_repull, jsonout, store_target

    typer.echo(
        "note: `bh hive project-issues` is deprecated; use "
        "`bh hive remote sync HIVE --store <tracker store> --pull-only`",
        err=True,
    )
    cfg = config.load()
    entry = registry.resolve_hive(cfg, hive_id)
    try:
        report = github_projection.project(
            entry,
            dry_run=dry_run,
            commit_after_pull=github_projection.commit_after_pull_enabled(cfg),
            overlap_repull=github_repull.for_config(cfg, entry, config.home()),
        )
    except (
        github_repull.RepullUnavailable,
        github_projection.ProjectionError,
        store_target.StoreResolutionError,
    ) as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    if as_json:
        jsonout.emit(github_projection.payload(report))
    else:
        for line in github_projection.render(report):
            typer.echo(line)
    if not report.ok:
        raise typer.Exit(1)


@hive_app.command(
    "sync-remote",
    hidden=True,
    help="DEPRECATED — alias for `bh hive sync remotes --push`. Kept working, never removed "
    "without notice.",
)
def hive_sync_remote(
    all_hives: bool = typer.Option(
        False, "--all", help="required today (single-hive targeting is a future extension)"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print the per-hive plan and change nothing (default-safe)"
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="for hives classified unpushed-dolt (embedded engine, dolt_status 'unknown'), "
        "also print a bounded list of recently-updated beads (bd list --updated-after, last "
        "24h) as approximate context — not a precise unpushed diff. Default output unchanged.",
    ),
):
    typer.echo(
        "⚠ `hive sync-remote` is deprecated — use `hive sync remotes --push` instead", err=True
    )
    if not all_hives:
        typer.echo("✗ pass --all (sync-remote targets the whole fleet)", err=True)
        raise typer.Exit(1)
    _run_sync_remotes([], all_hives, None, False, True, dry_run, False, verbose)


@hive_app.command(
    "onboard",
    help="onboard a hive end-to-end: clone it down (if --clone-url and absent), run hive init in "
    "the target, then sync this hive into the hub (fleet-wide aggregation deferred to the "
    "background by default — see --hub-sync). Works for an already-local folder or a remote repo. "
    "Re-onboarding a registered furnished hive only REPORTS tracked scaffolding drift (no edit, no "
    "commit); set BH_ONBOARD_REPAIR_FOOTPRINT=1 to apply and commit the repair.",
)
def hive_onboard(
    hive_id: str = typer.Argument(..., metavar="PROVIDER/ORG/REPO"),
    clone_url: str = typer.Option(
        "", "--clone-url", help="clone URL — used only when the target dir is absent"
    ),
    furnish: bool = typer.Option(
        None,
        "--furnish/--no-furnish",
        help="declare tracked in-repo AGF furniture (see `hive init`); default zero-footprint",
    ),
    claude: bool = typer.Option(
        False, "--claude", help="install .claude/ settings + sandbox grant (see `hive init`)"
    ),
    skills: bool = typer.Option(
        False, "--skills", help="copy bundled role skills into ./skills (see `hive init`)"
    ),
    observaloop: bool = typer.Option(
        False, "--observaloop", help="stand up this hive's observaloop profile (see `hive init`)"
    ),
    agents: bool = typer.Option(
        False, "--agents", help="install an AGENTS.md AGF hint stanza (see `hive init`)"
    ),
    opencode: bool = typer.Option(
        False, "--opencode", help="furnish for OpenCode (see `hive init`)"
    ),
    codex: bool = typer.Option(
        False, "--codex", help="write a project-local Codex sandbox grant (see `hive init`)"
    ),
    global_grant: bool = typer.Option(
        False,
        "--global",
        help="modifier on --claude/--codex: grant the whole shared worktrees_root() in the "
        "harness's GLOBAL config instead of this hive's own subtree (see `hive init`)",
    ),
    force: bool = typer.Option(
        False, "-f", "--force", help="re-register an already-configured hive (see `hive init`)"
    ),
    kind: str = typer.Option("", help="override: org-native|personal|prototype|fork|external"),
    prefix: str = typer.Option("", help="override the derived prefix"),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="required to init a fork or to change a registered prefix (orphans bead IDs)",
    ),
    plugin: list[str] = _PLUGIN_OPT,
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print the preflight plan (every check id) and change nothing"
    ),
    skip_check: str = typer.Option(
        "",
        "--skip-check",
        help="comma-separated preflight check id(s) to downgrade from failure to warning "
        "(overridable checks only, e.g. dirty-tree,on-default-branch); ids show under --dry-run",
    ),
    hub_sync: bool = typer.Option(
        None,
        "--hub-sync/--no-hub-sync",
        help="fleet-wide hub aggregation after onboarding this hive (bh-d5jhc.1): default runs "
        "it in the background (best-effort, never blocks — this hive's own export still lands "
        "synchronously); --hub-sync waits for the full fleet-wide sync to complete; --no-hub-sync "
        "skips the hub entirely",
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="emit the versioned onboarding result as JSON (bh progress is carried in text)",
    ),
    local_only: bool = typer.Option(
        False,
        "--local-only",
        help="register this hive local-only to this host (reason opt-in): its bead database is "
        "never published (sync.remote is unset even with push access) and only this host may "
        "lease or claim it; first onboard only (see docs/HIVES.md)",
    ),
    allow_unknown_readers: bool = typer.Option(
        False,
        "--allow-unknown-readers",
        help="local-only rollout floor: waive frames whose release is unknown; a frame below "
        "the minimum local-only reader release can never be waived",
    ),
):
    from . import hive, hive_services, jsonout
    from .modules.hives import OnboardHiveRequest

    transcript: list[str] = []
    capture = hive._capture_onboard_transcript(transcript) if as_json else contextlib.nullcontext()
    result = None
    exit_code = 0
    with capture:
        try:
            _reject_claude_skills_conflict_in_plugin_mode(claude, skills)
            _reject_global_without_claude_or_codex(global_grant, claude, codex)
            request = OnboardHiveRequest(
                hive_services.identity_from_legacy_triplet(hive_id),
                clone_url=clone_url,
                furnish=furnish,
                claude=claude,
                skills=skills,
                observaloop=observaloop,
                agents=agents,
                opencode=opencode,
                codex=codex,
                global_grant=global_grant,
                plugins=tuple(plugin),
                force=force,
                kind=kind,
                prefix=prefix,
                yes=yes,
                dry_run=dry_run,
                skip_check=skip_check,
                hub_sync=hub_sync,
                local_only=local_only,
                allow_unknown_readers=allow_unknown_readers,
            )
            result = hive_services.hive_lifecycle_service().onboard(request)
            _render_onboard_result(result)
            if not result.successful:
                raise typer.Exit(1)
        except typer.Exit as exc:
            if not as_json:
                raise
            exit_code = int(exc.exit_code or 0)
        except ValueError as exc:
            if not as_json:
                raise
            typer.echo(f"✗ invalid hive identity: {exc}", err=True)
            exit_code = 1
    if as_json:
        jsonout.emit(
            _onboard_payload(
                result,
                transcript[0],
                hive_id=hive_id,
                dry_run=dry_run,
                exit_code=exit_code,
            )
        )
        if exit_code:
            raise typer.Exit(exit_code)


def _onboard_check_text(check) -> str:
    glyph = "✓" if check.ok else ("⚠" if check.skipped else "✗")
    detail = f"  {check.detail}" if check.detail else ""
    return f"  {glyph} {check.id} ({check.label}){detail}"


def _render_onboard_result(result) -> None:
    if not result.successful:
        typer.echo("✗ onboarding preflight failed:", err=True)
        failures = [check for check in result.checks if not check.ok and not check.skipped]
        for check in failures:
            typer.echo(f"  ✗ {check.id}: {check.detail}", err=True)
        overridable = [check.id for check in failures if check.overridable]
        if overridable:
            typer.echo(f"  override with --skip-check {','.join(overridable)}", err=True)
        return
    tag = "DRY-RUN " if result.dry_run else ""
    lines = [f"{tag}onboard {result.target}"]
    lines.extend(_onboard_check_text(check) for check in result.checks)
    verb = "would run" if result.dry_run else "ran"
    lines.extend(f"  • {verb} {step}" for step in result.steps)
    lines.extend(f"  ⚠ {warning}" for warning in result.warnings)
    typer.echo("\n".join(lines) + "\n", nl=False)
    if not result.dry_run:
        typer.echo(f"✓ hive '{result.prefix}' ready ({result.kind}).")


def _onboard_payload(
    result,
    text: str,
    *,
    hive_id: str = "",
    dry_run: bool = False,
    exit_code: int = 0,
) -> dict:
    from . import jsonout

    if result is not None:
        hive_id = result.identity.canonical_id
        dry_run = result.dry_run
    checks = result.checks if result is not None else ()
    return jsonout.envelope(
        "hive onboard",
        jsonout.HIVE_ONBOARD_SCHEMA,
        {
            "success": exit_code == 0 and result is not None and result.successful,
            "exit_code": exit_code,
            "hive": hive_id,
            "target": result.target if result is not None else "",
            "dry_run": dry_run,
            "cloned": result.cloned if result is not None else False,
            "checks": [
                {
                    "id": check.id,
                    "label": check.label,
                    "ok": check.ok,
                    "detail": check.detail,
                    "overridable": check.overridable,
                    "skipped": check.skipped,
                    "text": _onboard_check_text(check),
                }
                for check in checks
            ],
            "steps": list(result.steps) if result is not None else [],
            "registered": result.registered if result is not None else False,
            "installers": list(result.installers) if result is not None else [],
            "hub_synced": result.synced if result is not None else False,
            "warnings": list(result.warnings) if result is not None else [],
            "text": text,
        },
    )


@hive_app.command(
    "list", help="list registered hives; --available lists discoverable repos not yet registered."
)
def hive_list(
    available: bool = typer.Option(
        False,
        "--available",
        help="list discoverable-but-unregistered repos (diffs git-workspace's tracked repos "
        "from workspace-lock.toml against the registry — zero API calls)",
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="emit a versioned, bounded registered-hive identity page as JSON",
    ),
    limit: int = typer.Option(
        50,
        "--limit",
        min=1,
        max=200,
        help="maximum registered hives returned by --json (1-200)",
    ),
    cursor: str = typer.Option(
        "", "--cursor", help="opaque next_cursor from an earlier --json response"
    ),
):
    from . import hive_services, jsonout
    from .modules.hives import HiveListRequest

    if available and as_json:
        raise typer.BadParameter("--json currently describes registered hives, not --available")
    if not as_json and (limit != 50 or cursor):
        raise typer.BadParameter("--limit and --cursor require --json")
    result = hive_services.hive_lifecycle_service().list(
        HiveListRequest(
            available=available,
            limit=limit,
            cursor=cursor or None,
        )
    )
    if as_json:
        if result.diagnostics:
            diagnostic = result.diagnostics[0]
            jsonout.emit(
                jsonout.envelope(
                    "hive list",
                    1,
                    {"error": {"code": diagnostic.code, "detail": diagnostic.detail}},
                )
            )
            raise typer.Exit(1)
        assert result.page is not None
        page = result.page
        jsonout.emit(
            jsonout.envelope(
                "hive list",
                1,
                {
                    "source_revision": page.source_revision,
                    "generated_at": page.generated_at,
                    "freshness": {
                        "state": page.freshness_state,
                        "as_of": page.freshness_as_of,
                    },
                    "coverage": {
                        "state": page.coverage_state,
                        "reason": page.coverage_reason,
                    },
                    "hives": list(page.hives),
                    "returned": len(page.hives),
                    "total": page.total,
                    "limit": page.limit,
                    "truncated": page.truncated,
                    "next_cursor": page.next_cursor,
                    "warnings": [
                        {"code": item.code, "detail": item.detail} for item in page.diagnostics
                    ],
                },
            )
        )
        return
    rows = result.discovery.candidates if available else result.discovery.registered
    if not rows:
        message = (
            "# No unregistered repos — every tracked repo is already a hive."
            if available
            else "# No registered hives."
        )
        typer.echo(message)
        return
    if available:
        typer.echo(
            f"# Available to register ({len(rows)}) — "
            f"run '{config.BINARY_ALIAS} hive add <provider/org/repo>'"
        )
    else:
        typer.echo(f"# Registered hives ({len(rows)})")
    for row in rows:
        typer.echo(f"  {row}")


@hive_app.command(
    "status",
    help="fleet health: prefix collisions, required-org violations, unregistered candidates, "
    "and the registered-hive table (--hive narrows to one hive).",
)
def hive_status(
    hive_id: str = typer.Option(
        "", "--hive", help="narrow the hive table to one hive (default: all)"
    ),
    as_json: bool = typer.Option(False, "--json", help="emit the status payload as JSON"),
):
    from . import hive_services
    from .modules.hives import HiveStatusRequest

    result = hive_services.hive_lifecycle_service().status(HiveStatusRequest(hive_id))
    payload = {
        "candidates": list(result.candidates),
        "collisions": list(result.collisions),
        "violations": list(result.violations),
        "hives": list(result.hives),
    }
    if as_json:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    hives = payload["hives"]
    typer.echo(f"# Registered hives ({len(hives)})")
    for row in hives:
        extra = row["kind"]
        if row.get("upstream"):
            extra += f", fork of {row['upstream']}"
        typer.echo(f"  {row['prefix']:<12} {row['provider']}/{row['org']}/{row['repo']} ({extra})")
    typer.echo(f"\n# Prefix collisions ({len(payload['collisions'])})")
    for collision in payload["collisions"]:
        typer.echo(f"  {collision['prefix']}: {', '.join(collision['hives'])}")
    typer.echo(f"\n# Required-org prefix violations ({len(payload['violations'])})")
    for violation in payload["violations"]:
        typer.echo(f"  {violation}")
    typer.echo(f"\n# Unregistered candidates ({len(payload['candidates'])})")
    for candidate in payload["candidates"]:
        typer.echo(f"  {candidate}")


@hive_app.command(
    "migrate",
    help="upgrade already-onboarded managed repos onto the current bh command name: rewrite "
    "AGENTS.md/CLAUDE.md AGF hint + marker, .claude/settings.json hooks, .claude/agents/, "
    "legacy .beads/PRIME.md, and bundled skills/. Idempotent; --dry-run shows the diff and "
    "changes nothing.",
)
def hive_migrate(
    hive_id: str = typer.Argument("", help="hive id to migrate (default: every registered hive)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="show the diff, change nothing"),
):
    from . import hive_migrate as hive_migrate_mod

    hive_migrate_mod.migrate(dry_run=dry_run, hive_id=hive_id)


@hive_app.command(
    "migrate-storage",
    help="move a hive off bd's legacy embedded Dolt engine onto the fleet's shared-server mode: "
    "per hive, back up (verified) -> migrate -> verify -> report; fleet-wide (no HIVE_ID), "
    "resumable and per-hive isolated, Factory HQ migrated last. NOT `hive migrate` (that is the "
    "legacy command-name migration) — this is a Dolt storage-mode move. Idempotent; --dry-run "
    "reports sizes and target paths and changes nothing; a real run needs --confirm.",
)
def hive_migrate_storage(
    hive_id: str = typer.Argument(
        "", help="hive id to migrate (default: every registered hive, HQ last)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="preview sizes/targets, change nothing"),
    confirm: bool = typer.Option(
        False, "--confirm", help="required to apply a real (non-dry-run) migration"
    ),
    keep_pre_migrate: bool = typer.Option(
        False,
        "--keep-pre-migrate",
        help="keep the moved-aside embedded store for an in-place rollback instead of removing "
        "it once verification passes (the verified backup set under $BH_HOME/backups/migrate/ "
        "is kept either way)",
    ),
):
    from . import storage_migrate

    storage_migrate.migrate(
        hive_id, dry_run=dry_run, confirm=confirm, keep_pre_migrate=keep_pre_migrate
    )


@hive_app.command(
    "repair",
    help="reconcile ONE piece of hive/host config drift — pass exactly one of --prefix / "
    "--node-id / --role / --server-database: (--prefix) detect the registry prefix vs. the "
    "beads-DB issue prefix, migrate the DB (bd rename-prefix), update the registry in place; "
    "(--node-id) set this HOST's node_id (~/.config/bd/config.yaml) from bh's own host "
    "identity; (--role) set the hive's beads.role (git config) from its registry kind; "
    "(--server-database) record the shared-server database name a server-mode hive already "
    "resolves, so it stops being re-derived; (--local-only) record an existing unpublished "
    "registration as local-only to this host (reason migrated, or external), on the host that "
    "holds its store. Idempotent; --yes required to mutate, --dry-run to preview.",
)
def hive_repair_cmd(
    prefix: str = typer.Option("", "--prefix", help="target canonical prefix (no trailing hyphen)"),
    node_id: bool = typer.Option(
        False, "--node-id", help="set this host's bd node_id from bh's host identity"
    ),
    role: bool = typer.Option(
        False, "--role", help="set the hive's beads.role from its registered kind"
    ),
    server_database: bool = typer.Option(
        False,
        "--server-database",
        help="record dolt_server_database from the name this server-mode hive already resolves "
        "(no-op for an embedded hive)",
    ),
    hive: str = typer.Option("", "--hive", help="target hive (default: cwd's hive)"),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="required to apply a change (a prefix change orphans no bead IDs — bd "
        "rename-prefix rewrites every issue's id in place, but any prefix cached elsewhere goes "
        "stale); no prompt so this stays agent-drivable",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="print the detect/preview and change nothing"
    ),
    local_only: bool = typer.Option(
        False,
        "--local-only",
        help="record an existing unpublished registration as local-only to this host "
        "(refuses when another host holds an unexpired lease or the entry names another owner)",
    ),
    allow_unknown_readers: bool = typer.Option(
        False,
        "--allow-unknown-readers",
        help="--local-only rollout floor: waive frames whose release is unknown; a frame below "
        "the minimum local-only reader release can never be waived",
    ),
):
    from . import hive_local_only, hive_repair

    if local_only:
        hive_local_only.repair_cli(
            hive,
            other_modes=[bool(prefix), node_id, role, server_database],
            yes=yes,
            dry_run=dry_run,
            allow_unknown_readers=allow_unknown_readers,
        )
        return
    hive_repair.repair(
        hive=hive,
        prefix=prefix,
        node_id=node_id,
        role=role,
        server_database=server_database,
        yes=yes,
        dry_run=dry_run,
    )


@hive_app.command(
    "replicate",
    help="publish a local-only hive's bead database and clear its local_only marker — owner "
    "host only, needs confirmed push access; refuses an external hive or an origin that already "
    "carries refs/dolt/data. Publish first, flip second: any failure leaves it local-only.",
)
def hive_replicate_cmd(
    hive_id: str = typer.Argument(..., metavar="HIVE", help="hive prefix or provider/org/repo"),
    already_published: bool = typer.Option(
        False,
        "--already-published",
        help="origin already carries this hive's refs/dolt/data: restore the beads remote and "
        "clear the local-only marker without publishing",
    ),
):
    from . import hive_local_only

    hive_local_only.replicate_cli(hive_id, already_published=already_published)


@hive_app.command("ready", help="check whether this repo is set up for AGF (read-only).")
def hive_ready(
    verbose: bool = typer.Option(
        False, "-v", "--verbose", help="show the per-line-item breakdown (required + optional)"
    ),
    as_json: bool = typer.Option(
        False, "--json", help="emit the versioned readiness result as JSON"
    ),
):
    from . import hive_ready as ready

    ready.run_check(verbose, as_json=as_json)


@hive_app.command("context", hidden=True)
def hive_context(
    hook_json: bool = typer.Option(
        False,
        "--hook-json",
        help="wrap the context in the SessionStart hook JSON envelope (Claude Code)",
    ),
):
    """Registry-driven AGF steering payload for session hooks (read-only, local, no network).

    Inside a registered hive: prints the AGF steering text (the hint-stanza body + this hive's
    prefix/kind/footprint), or with --hook-json the SessionStart hook envelope. Outside a hive
    or in an unregistered repo: prints nothing and exits 0 — a hook consumer must never break
    a session start, so ANY failure here is silent success."""
    import json as _json

    from . import hive

    try:
        payload = hive.agf_context()
    except Exception:  # noqa: BLE001 - hook safety: never break a session start
        raise typer.Exit(0) from None
    if payload is None:
        raise typer.Exit(0)
    if hook_json:
        typer.echo(
            _json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "additionalContext": payload["text"],
                    }
                }
            )
        )
    else:
        typer.echo(payload["text"])


@hive_app.command("check-push-fence", hidden=True)
def hive_check_push_fence(
    hive_dir: str = typer.Option(
        ..., "--hive-dir", help="the hive directory the hook script baked in at install time"
    ),
):
    """The pre-push fence hook's actual decision (bh-ytbb.12) — shelled out to from the
    `pre-push` git hook `prepush.install_for_hive` furnishes, never called directly by an
    operator. Reads `stdin` for git's own protocol only inasmuch as the hook script already
    filtered on it (a refs/dolt/data push); this command's own job is solely
    `prepush.check_fence`'s local-only primary/not-primary decision.

    Kept (hidden) for the hook scripts already installed in the wild — including transport-repo
    copies in other hives — which call it by name. `hive hook pre-push` is the entrypoint new
    callers should use; both reuse the same :func:`prepush.check_fence`."""
    from . import prepush

    ok, detail = prepush.check_fence(Path(hive_dir))
    if ok:
        raise typer.Exit(0)
    typer.echo(detail, err=True)
    raise typer.Exit(1)


# ---- hive fence: the hidden, temporary per-hive cutover verb (bh-oarxp) -----------------
# Documented ONLY in docs/design/hive-writer-cutover-runbook.md (ADR hive-writer-partitioning
# Decision 3); hidden from `bh --help`, `bh hive --help` and the CLI reference, and removed (E1)
# once every hive is cut over. Operator-invoked on the current holder; nothing auto-cuts-over.

_FENCE_ACTIONS = ("cutover", "status", "repair", "rollback", "orphans", "orphan-merge")


@hive_app.command("fence", hidden=True)
def hive_fence(
    action: str = typer.Argument(
        ..., metavar="ACTION", help="cutover | status | repair | rollback | orphans | orphan-merge"
    ),
    hive_id: str = typer.Argument(..., metavar="HIVE_ID", help="the hive to act on"),
    others_published: bool = typer.Option(
        False,
        "--others-published",
        help="cutover only: attest that no OTHER host holds unpublished commits for the hive",
    ),
    branch: str = typer.Option(
        "",
        "--branch",
        help="orphan-merge only: the frame/<id>/orphan-<epoch>-<n> branch to merge",
    ),
    as_json: bool = typer.Option(False, "--json", help="emit the record / status as JSON"),
):
    """TEMPORARY operator verb — see docs/design/hive-writer-cutover-runbook.md.

    cutover: cut HIVE_ID over to the in-data epoch fence on this host, its current holder
    (C1-C6).

    status: read-only — epoch, cutover commit, refs/bh/epoch, fence_audit, trigger count.

    repair: on the writer of a cut-over hive, re-run the idempotent fence install so the node
    carries every trigger its schema calls for (a store bd 1.4 migrated: 44 -> 56). Never
    resets, seeds or pushes; refuses a replica and a hive that is not cut over.

    rollback: roll HIVE_ID back to the legacy fence (R1-R5); on a replica of a rolled-back
    hive, drop its identity (R5).

    orphans: read-only — the orphan branches superseded frames diverted to, not yet merged.

    orphan-merge: on the writer, merge --branch in one SQL session that re-stamps its marks at
    the live epoch, then publish it through the managed push (bh-4z3oz)."""
    from . import hive_fence_cli

    if action not in _FENCE_ACTIONS:
        typer.echo(
            f"✗ unknown action {action!r} (expected one of {', '.join(_FENCE_ACTIONS)})", err=True
        )
        raise typer.Exit(2)
    if others_published and action != "cutover":
        typer.echo("✗ --others-published applies to cutover only", err=True)
        raise typer.Exit(2)
    if bool(branch) != (action == "orphan-merge"):
        typer.echo("✗ orphan-merge needs --branch, and --branch applies to it only", err=True)
        raise typer.Exit(2)
    entry = registry.resolve_hive(config.load(), hive_id)
    prefix, hive_dir = str(entry["prefix"]), registry.hive_dir(entry)
    if action == "cutover":
        hive_fence_cli.impl_cutover(
            prefix, hive_dir, others_published=others_published, as_json=as_json
        )
    elif action == "status":
        hive_fence_cli.impl_status(prefix, hive_dir, as_json=as_json)
    elif action == "repair":
        hive_fence_cli.impl_repair(prefix, hive_dir, as_json=as_json)
    elif action == "orphans":
        hive_fence_cli.impl_orphans(prefix, hive_dir, as_json=as_json)
    elif action == "orphan-merge":
        hive_fence_cli.impl_orphan_merge(prefix, hive_dir, branch=branch, as_json=as_json)
    else:
        hive_fence_cli.impl_rollback(prefix, hive_dir, as_json=as_json)


# ---- hive forward: the hidden operator verb for the option A forward path (bh-g7dlo) ------
# Documented ONLY in docs/FORWARD-WRITE-PATH.md (ADR hive-writer-partitioning §3, condition 16).
# Opt-in per frame on both sides: host.forward.serve.enabled (primary), host.forward.enabled
# (forwarder).


@hive_app.command("forward", hidden=True)
def hive_forward_cmd(
    action: str = typer.Argument(
        ...,
        metavar="ACTION",
        help="provision | revoke | check | quiesce (primary); point | stop | status (forwarder)",
    ),
    hive_id: str = typer.Argument(..., metavar="HIVE_ID", help="the hive to act on"),
    account: str = typer.Option(
        "",
        "--account",
        help="provision/revoke: the forwarder account '<principal>'@'<frame address>'",
    ),
    password_stdin: bool = typer.Option(
        False,
        "--password-stdin",
        help="provision: read the new account's password from stdin (else BH_FORWARD_NEW_PASSWORD)",
    ),
    as_json: bool = typer.Option(False, "--json", help="emit the result as JSON"),
):
    """OPERATOR verb — see docs/FORWARD-WRITE-PATH.md.

    Primary side (host.forward.serve.enabled): provision / revoke a per-frame host-pinned TLS
    forwarder account with table-scoped grants; check the watched globals, the read-only
    DOLT_ROOT_PATH and grant conformance; quiesce (kill) forwarder sessions.

    Forwarder side (host.forward.enabled): point bh's bd for HIVE_ID at the placed primary's
    hive server (refused, failing closed, when that primary is not the writer); stop; status."""
    from . import hive_forward_cli

    if action not in hive_forward_cli.ACTIONS:
        typer.echo(
            f"✗ unknown action {action!r} (expected one of {', '.join(hive_forward_cli.ACTIONS)})",
            err=True,
        )
        raise typer.Exit(2)
    if (account or password_stdin) and action not in ("provision", "revoke"):
        typer.echo("✗ --account / --password-stdin apply to provision and revoke only", err=True)
        raise typer.Exit(2)
    cfg = config.load()
    entry = registry.resolve_hive(cfg, hive_id)
    hive_forward_cli.run(
        action,
        cfg=cfg,
        entry=entry,
        hive_dir=registry.hive_dir(entry),
        account=account,
        password_stdin=password_stdin,
        as_json=as_json,
        hq_dir=str(config.hq_dir()),
    )


# ---- hive frames: merge open-policy frame refs into main (bh-sfp9o.5) ----------------------
# Trust-profiles ADR section 4, "Merging frame refs"; documented in docs/HQ.md (write policies).


@hive_app.command("frames", hidden=True)
def hive_frames_cmd(
    action: str = typer.Argument(..., metavar="ACTION", help="status | merge | resolve"),
    hive_id: str = typer.Argument(..., metavar="HIVE_ID", help="the hive to act on"),
    frame: str = typer.Option(
        "", "--frame", help="merge: only this frame's ref; resolve: the frame whose ref conflicts"
    ),
    bead: str = typer.Option(
        "", "--bead", help="resolve: the recorded conflicting bead (or <table>:<key> row)"
    ),
    take: str = typer.Option(
        "", "--take", help="resolve: main (keep main's rows) | frame (take the frame's rows)"
    ),
    as_json: bool = typer.Option(False, "--json", help="emit the outcomes as JSON"),
):
    """OPERATOR verb — the writer merges open-policy frame refs (refs/dolt/frame/<id>).

    status: read-only — the recorded merge outcome per frame ref.

    merge: on the writer, merge every published frame ref (or --frame) into local main without
    --strategy. A conflicting ref is held unmerged and its rows recorded; the others merge.

    resolve: on the writer, take main's or the frame's side for one recorded conflicting
    --bead of --frame; the merge completes once every recorded bead has a side. Refused
    without --take."""
    from . import hive_frames_cli

    if action not in hive_frames_cli.ACTIONS:
        typer.echo(
            f"✗ unknown action {action!r} (expected one of {', '.join(hive_frames_cli.ACTIONS)})",
            err=True,
        )
        raise typer.Exit(2)
    if (bead or take) and action != "resolve":
        typer.echo("✗ --bead / --take apply to resolve only", err=True)
        raise typer.Exit(2)
    cfg = config.load()
    entry = registry.resolve_hive(cfg, hive_id)
    hive_frames_cli.run(
        action,
        cfg=cfg,
        entry=entry,
        hive_dir=registry.hive_dir(entry),
        frame=frame,
        bead=bead,
        take=take,
        as_json=as_json,
    )


# ---- hive hook: git-hook entrypoints for an external dispatcher (bh-smcj) -----

hive_hook_app = typer.Typer(
    no_args_is_help=True,
    help="git-hook entrypoints — call these from your own dispatcher (lefthook, a plain "
    f".git/hooks file, anything). {config.BINARY_ALIAS} does not install hook files.",
)
hive_app.add_typer(hive_hook_app, name="hook")


@hive_hook_app.command(
    "install",
    help="OPT-IN compatibility: install the pre-push fence shim. Current bd disables "
    "transport hooks, so this is diagnostic and not enforcement.",
)
def hive_hook_install(
    hive_id: str = typer.Argument(
        None, metavar="[HIVE_ID]", help="hive to install for (default: the hive owning cwd)"
    ),
):
    """Install the `pre-push` fence shim for one hive — explicitly, never as a side effect
    (bh-smcj, docs/design/hooks-as-functionality-adr.md).

    Onboarding used to do this for every hive automatically. It no longer does, for two
    reasons. First, bh installing hook files behind your back is what that ADR forbids —
    it fights whatever dispatcher you actually use, and loses silently (`_write_hook` leaves a
    foreign `pre-push` alone and reports `"skipped (custom hook present)"`, which nobody
    reads). Second, and decisively: this hook is not enforcement. Current bd invokes its
    transport Git with ``core.hooksPath=/dev/null``, so the hook does not run for a bd data
    push. Managed bh publication instead performs a sequenced remote fence CAS before bd plus
    postflight verification; raw bd bypasses that boundary and doctor exposes the limitation.

    It stays available because the location that matters cannot be reached any other way: with
    bd's embedded engine, `bd dolt push` runs `git push` from a HIDDEN bare repo nested under
    `.beads/embeddeddolt/`, created lazily at a content-hash path. No dispatcher will ever be
    installed there, so this verb preserves the compatibility entrypoint for a future/upstream
    transport that permits hooks. The shim it writes holds no logic — it execs
    `bh hive hook pre-push <hive>`.

    Re-run it after the first `bd dolt push` on a fresh hive: the transport repo does not exist
    until then, so an earlier run has nothing to install into (and says so by omission)."""
    from . import prepush

    cfg = config.load()
    hive = hive_id or ""
    entry = registry.resolve_hive(cfg, hive) if hive else registry.current_hive(cfg)
    if entry is None:
        typer.echo("✗ cwd belongs to no managed hive — pass a HIVE_ID or run inside one.", err=True)
        raise typer.Exit(1)

    statuses = prepush.install_for_hive(registry.hive_dir(entry), str(entry["prefix"]))
    if not statuses:
        typer.echo(
            "• nothing to install into yet — no hooks dir found. With bd's embedded engine the "
            "transport repo appears on the first `bd dolt push`; re-run this after that."
        )
        return
    for line in statuses:
        typer.echo(f"✓ {line}")


@hive_hook_app.command(
    "pre-push",
    help="git pre-push: refuse a refs/dolt/data push when this host is not primary. Reads "
    "git's ref list on stdin; exit 0 allows, non-zero refuses.",
)
def hive_hook_pre_push(
    hive_id: str = typer.Argument(
        None, metavar="[HIVE_ID]", help="hive to fence (default: the hive owning cwd)"
    ),
):
    """The whole `pre-push` hook contract in one verb (bh-smcj,
    docs/design/hooks-as-functionality-adr.md) — stdin protocol, ref filter, and exit
    semantics together, so a dispatcher never has to know which refs matter. It pipes git's
    stdin in and honors the exit code; that is the entire integration.

    This replaces generating a shell script. `prepush.hook_script` built the same filter as a
    string and installed it, which meant any second dispatcher had to transcribe the
    `refs/dolt/data` check into a copy free to drift — and a copy that gets it wrong fails
    silently in both directions (fence every ordinary push, or never fence at all).

    The hive is resolved at RUN time (`registry.hive_dir_for`: the argument, else the hive
    owning cwd), not baked in at install time the way the generated script's absolute
    `hive_dir` was — so moving or re-cloning a hive cannot leave a hook pointing at a path
    that no longer exists.

    Fails OPEN for "nothing to fence" (no `refs/dolt/data` in the push, cwd is no managed hive,
    the multi-host model was never adopted) and CLOSED only for a real not-primary verdict —
    the same `prepush.check_fence` predicate `bh work`'s write verbs use."""
    from . import host_fence, prepush

    # git's pre-push protocol, one line per ref: "<local_ref> <sha> <remote_ref> <sha>".
    # isatty guards a by-hand invocation with no pipe, which would otherwise block on read().
    lines = [] if sys.stdin.isatty() else [ln for ln in sys.stdin.read().splitlines() if ln.strip()]
    if not lines and not sys.stdin.isatty():
        # A real push always sends at least one line. Empty almost always means the dispatcher
        # did not forward stdin (lefthook's `use_stdin: true`), which would silently disable
        # the fence -- say so rather than allow quietly.
        typer.echo(
            f"⚠ {config.BINARY_ALIAS} hive hook pre-push got no ref list on stdin — "
            f"the fence cannot run. Does your hook forward stdin?",
            err=True,
        )
    if not any(ln.split()[:1] == [host_fence.DATA_REF] for ln in lines):
        raise typer.Exit(0)

    ok, detail = prepush.check_fence(registry.hive_dir_for(config.load(), hive_id or ""))
    if ok:
        raise typer.Exit(0)
    typer.echo(detail, err=True)
    raise typer.Exit(1)


@hive_hook_app.command(
    "push-main",
    help="git pre-push (integration branch): exit 0 when a fresh green `push-main` verdict "
    "exists for REV's exact tree, or when the hive's audited emergency validation bypass is "
    "active. Every other outcome is non-zero and means run the full gate.",
)
def hive_hook_push_main(
    rev: str = typer.Argument(
        ..., metavar="REV", help="the sha being pushed (git's `local_sha` for the main ref)"
    ),
    gate: str = typer.Option(
        "",
        "--gate",
        metavar="CMD",
        help="REQUIRED: the command the caller runs on a miss; `work.validate.push-main` must "
        "resolve to exactly this or the lookup refuses (a phase naming a weaker command is not "
        "a verdict about this gate)",
    ),
    hive_id: str = typer.Option(
        "", "--hive", metavar="HIVE_ID", help="hive to consult (default: the hive owning cwd)"
    ),
):
    """The attested-green lookup for the outermost, most expensive gate (bh-ku9n9.5,
    `docs/design/attested-green-adr.md`) — the whole hook contract in a verb, so the hook file
    stays one line and cannot drift from bh's own notion of the gate (bh-smcj,
    `docs/design/hooks-as-functionality-adr.md`).

    Exit 0 normally says a real, confirming run already exercised the exact tree this push would
    land under the exact command this gate would otherwise run, recently enough to trust. The
    explicit emergency validation bypass is the only other exit-0 path; it prints `BYPASSED`,
    writes a durable audit record, and creates no attestation. **Non-zero is not an error — it is
    the normal answer**, and it means the caller runs
    the full gate inline exactly as it did before this verb existed. A miss, a stale entry, a
    red or malformed record, an unconfigured `work.validate.push-main`, a phase that names a
    different command, no hive, no clone, an unresolvable rev, a corrupt config, an exception of
    any kind: all non-zero. **No path here treats a missing or unreadable attestation as a
    pass** — the worst case of consulting it is the behaviour you already had.

    WHAT THIS DOES NOT SOLVE: the miss path still runs the full ~371s gate inside the push,
    holding a connection git opened before the hook started, so the SSH keepalive from bh-53o8f
    (`just push` / `scripts/push-main.sh`) remains required. This makes that path rarer, not
    safe to run bare."""
    from . import prepush

    # `--gate` is required, not merely conventional (bh-ku9n9.19, item 8): an EMPTY gate_cmd
    # makes `push_main_cmd` skip its command-equality check entirely (it stays permissive there
    # for `release.py`'s own optional `--gate`), so a hive configuring `push-main: "true"` could
    # earn an exit 0 from a caller that forgot to name its own command. Refusing here removes
    # that path rather than relying on the only in-repo caller (`scripts/main-push-gate.sh`)
    # always passing one.
    if not gate:
        typer.echo("✗ --gate is required — name the command this gate runs on a miss", err=True)
        raise typer.Exit(1)

    ok, detail = prepush.check_push_main(rev, hive_id=hive_id, gate_cmd=gate)
    if not ok:
        typer.echo(detail, err=True)
        ok, detail = prepush.run_missing_keys(rev, hive_id=hive_id, gate_cmd=gate)
        if not ok and not detail:
            raise typer.Exit(1)  # legacy / not opted in: nothing more to say, the gate runs
    typer.echo(detail, err=not ok)
    raise typer.Exit(0 if ok else 1)


@hive_app.command(
    "survey",
    help="fleet table for onboarding triage: one row per on-disk repo (read-only).",
)
def hive_survey(
    available: bool = typer.Option(
        False,
        "--available",
        help="show only unregistered candidate repos "
        f"(those not yet `{config.BINARY_ALIAS} hive add`ed)",
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="emit machine-readable JSON (one object per repo)",
    ),
    sort: str = typer.Option(
        "",
        "--sort",
        help="sort rows by: disk | age | difficulty",
        show_default=False,
    ),
):
    from . import survey as survey_mod

    survey_mod.survey(available=available, json_out=as_json, sort=sort)


@hive_app.command("classify", help="classify a repo (helper).")
def hive_classify(provider: str, org: str, repo: str):
    typer.echo(registry.classify(provider, org, repo))


@hive_app.command("prefix", help="suggest a prefix for a repo (helper).")
def hive_prefix(provider: str, org: str, repo: str, kind: str = typer.Argument("")):
    # No KIND → classify and resolve it the way onboard does, so the helper reports the
    # prefix onboard will actually register instead of the bare-if-unique fallback (bh-skbo).
    resolved, _upstream = registry.resolve_kind(
        registry.classify(provider, org, repo) if not kind else "", kind
    )
    pref, warns = registry.derive_prefix(provider, org, repo, resolved)
    for w in warns:
        typer.echo(w, err=True)
    typer.echo(pref)


@hive_app.command(
    "enable",
    help="set <feature>.enabled = true on the hive's managed_repos entry (default: cwd's hive).",
)
def hive_enable(
    feature: str = typer.Argument(..., help="feature name, e.g. observaloop"),
    hive_id: str = typer.Argument("", help="hive id (default: cwd's hive)"),
):
    from . import worktree as wt_mod

    cfg = config.load_host()  # read-modify-write: save() must only persist host-owned content
    entry = wt_mod._resolve_entry(cfg, hive_id)
    res = config.set_hive_feature_flag(entry, feature, True)
    _echo_problems(res["problems"])
    if not res["ok"]:
        raise typer.Exit(1)
    prefix = str(entry.get("prefix", hive_id))
    config.save(cfg)
    typer.echo(f"✓ {prefix}: {feature}.enabled = true")


@hive_app.command(
    "disable",
    help="set <feature>.enabled = false on the hive's managed_repos entry (default: cwd's hive).",
)
def hive_disable(
    feature: str = typer.Argument(..., help="feature name, e.g. observaloop"),
    hive_id: str = typer.Argument("", help="hive id (default: cwd's hive)"),
):
    from . import worktree as wt_mod

    cfg = config.load_host()  # read-modify-write: save() must only persist host-owned content
    entry = wt_mod._resolve_entry(cfg, hive_id)
    res = config.set_hive_feature_flag(entry, feature, False)
    _echo_problems(res["problems"])
    if not res["ok"]:
        raise typer.Exit(1)
    prefix = str(entry.get("prefix", hive_id))
    config.save(cfg)
    typer.echo(f"✓ {prefix}: {feature}.enabled = false")


# ---- hive policy: per-hive switches held in the hive's own Dolt data (M14 D8/D11) ------------


def _policy_value_text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return '""' if value == "" else str(value)


@hive_app.command(
    "policy",
    help="per-hive policy held in the hive's own data (bd config rows `bh.*`): state/work "
    "pairing and reclaim switches, all opt-in and off by default. ACTION: list | get KEY | "
    "set KEY VALUE | unset KEY (set/unset are writer-only).",
)
def hive_policy(
    action: str = typer.Argument("list", help="list | get | set | unset"),
    key: str = typer.Argument("", help="policy key, e.g. pairing.enabled"),
    value: str = typer.Argument("", help="new value for set (validated; never clamped)"),
    hive_id: str = typer.Option("", "--hive", help="hive id (default: cwd's hive)"),
    as_json: bool = typer.Option(False, "--json", help="machine-readable list rows"),
):
    from . import guard
    from . import work_pairing_policy as policy_mod
    from . import worktree as wt_mod

    if action not in ("list", "get", "set", "unset"):
        typer.echo(f"✗ unknown action {action!r} (list | get | set | unset)", err=True)
        raise typer.Exit(1)
    if action != "list" and key not in policy_mod.KEYS:
        typer.echo(
            f"✗ unknown or missing policy key {key!r} (known: {', '.join(policy_mod.KEYS)})",
            err=True,
        )
        raise typer.Exit(1)
    cfg = config.load()
    main = registry.hive_dir(wt_mod._resolve_entry(cfg, hive_id))
    if action == "list":
        rows = policy_mod.rows(policy_mod.read(main))
        if as_json:
            typer.echo(json.dumps(rows, indent=2))
            return
        for row in rows:
            line = f"{row['key']} = {_policy_value_text(row['value'])}  ({row['source']})"
            if row.get("refused"):
                line += f"  ⚠ refused {row['refused']['raw']!r}: {row['refused']['reason']}"
            typer.echo(line)
        return
    if action == "get":
        typer.echo(_policy_value_text(policy_mod.read(main).get(key)))
        return
    guard.guard_capability("author", hive_id, cfg=cfg, verb=f"hive policy {action}")
    actor = identity.resolve_actor("", "")
    try:
        if action == "set":
            stored = policy_mod.write(main, key, value, actor=actor)
            typer.echo(f"✓ {policy_mod.PREFIX}{key} = {stored}")
        else:
            policy_mod.unset(main, key, actor=actor)
            typer.echo(
                f"✓ {policy_mod.PREFIX}{key} unset (default {policy_mod.KEYS[key].default!r})"
            )
    except policy_mod.PolicyError as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None


# ---- hive archive ------------------------------------------------------------

archive_app = typer.Typer(
    no_args_is_help=True,
    help="Inspect and reclaim the soft-archive graveyard "
    f"({config.BINARY_ALIAS} hive retire destinations).",
)
hive_app.add_typer(archive_app, name="archive")


@archive_app.command("list", help="list archived repos with age and size.")
def archive_list(
    as_json: bool = typer.Option(False, "--json", help="emit machine-readable JSON"),
):
    """List every ``<provider>/<org>/<repo>`` clone under ``archive.dir``.

    Shows age (days since archived, based on dir mtime) and size for each entry, plus a
    total. ``--json`` emits one object per repo with typed fields (age_days, size_bytes).
    """
    import json as json_mod

    from . import archive as archive_mod
    from .safety import format_bytes

    adir = config.archive_dir()
    repos = archive_mod.list_archived(adir)

    if as_json:
        out = [
            {
                "triplet": r.triplet,
                "age_days": r.age_days,
                "size_bytes": r.size_bytes,
            }
            for r in repos
        ]
        typer.echo(json_mod.dumps(out, indent=2))
        return

    if not repos:
        typer.echo(f"archive: {adir} (empty)")
        return

    total_bytes = sum(r.size_bytes for r in repos)
    col_w = max(len(r.triplet) for r in repos)
    typer.echo(f"archive: {adir}")
    typer.echo(f"  {'REPO':<{col_w}}  {'AGE':>8}  SIZE")
    for r in repos:
        age_label = f"{r.age_days:.0f}d"
        typer.echo(f"  {r.triplet:<{col_w}}  {age_label:>8}  {format_bytes(r.size_bytes)}")
    typer.echo(f"\n  total: {format_bytes(total_bytes)} across {len(repos)} repo(s)")


def _parse_older_than(value: str) -> float:
    """Parse an ``--older-than`` value like ``30d`` or ``30`` into a float (days)."""
    v = str(value).strip()
    if v.endswith("d"):
        v = v[:-1]
    try:
        return float(v)
    except ValueError as exc:
        raise typer.BadParameter(f"expected N or Nd (e.g. 30 or 30d), got {value!r}") from exc


def _echo_prune_plan(adir: str, all_repos: bool, days: float, dry_run: bool) -> None:
    """Announce the prune plan (repos affected + threshold) before mutating anything."""
    tag = "DRY-RUN " if dry_run else ""
    if all_repos:
        typer.echo(f"{tag}prune: removing ALL archived repos under {adir}")
    else:
        typer.echo(f"{tag}prune: removing repos archived more than {days:.0f}d ago under {adir}")


def _report_prune_result(result, adir: str, cfg, dry_run: bool, flags: str) -> None:
    """Print per-repo removal lines + the reclaimed/would-reclaim total; on a real (non-dry-run)
    prune, also invalidate the now-purged repos' metadata cache entries."""
    from . import archive as archive_mod
    from .safety import format_bytes

    if not result.removed and not result.kept:
        typer.echo("  nothing to prune")
        return

    for triplet in result.removed:
        verb = "would remove" if dry_run else "removed"
        typer.echo(f"  {verb}: {triplet}")
    for kept in result.kept:
        verb = "would keep" if dry_run else "kept"
        typer.echo(f"  {verb}: {kept.triplet} ({format_bytes(kept.size_bytes)})")
        for line in [*kept.holds, *kept.notes]:
            typer.echo(f"      {line}")

    if not result.removed:
        pass
    elif dry_run:
        total = sum(
            r.size_bytes for r in archive_mod.list_archived(adir) if r.triplet in result.removed
        )
        typer.echo(f"\n  Would reclaim {format_bytes(total)} across {len(result.removed)} repo(s)")
    else:
        from . import metadata

        for triplet in result.removed:  # drop any lingering entry for a now-purged repo
            metadata.invalidate(cfg, triplet, reload=False)
        n = len(result.removed)
        typer.echo(f"\nReclaimed {format_bytes(result.reclaimed_bytes)} across {n} repo(s)")

    if result.kept:
        verb = "would be kept" if dry_run else "kept"
        typer.echo(
            f"\n✗ {len(result.kept)} archive(s) {verb}; save what you need from {adir}, "
            f"or delete them with: `{config.BINARY_ALIAS} hive archive prune{flags} --discard`",
            err=True,
        )
        raise typer.Exit(1)


@archive_app.command("prune", help="remove archived repos older than a threshold.")
def archive_prune(
    older_than: str = typer.Option(
        "",
        "--older-than",
        help="remove repos archived more than N days ago (e.g. 30 or 30d); "
        "default: archive.window_days from config",
    ),
    all_repos: bool = typer.Option(
        False, "--all-ages", help="remove every archived repo regardless of age"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="preview what would be removed, mutating nothing"
    ),
    discard: bool = typer.Option(
        False,
        "--discard",
        help="also delete archives that hold work found nowhere else, or cannot be checked",
    ),
):
    """Docker-``system-prune``-style reclamation of the archive graveyard.

    By default, removes archived repos whose age >= ``--older-than`` (defaulting to
    ``archive.window_days``, itself defaulting to 30 days). ``--all-ages`` removes every archived
    repo. ``--dry-run`` previews the plan without mutating anything.

    An archive that holds files, commits or stashes found nowhere else, or whose check cannot
    finish, is kept and named; the others are still pruned and the command exits 1. ``--discard``
    deletes those too, naming what goes first.

    Reports total bytes reclaimed (e.g. ``Reclaimed 1.2 GB across 3 repos``).
    """
    from . import archive as archive_mod

    cfg = config.load()
    adir = config.archive_dir(cfg)

    if older_than:
        days = _parse_older_than(older_than)
    else:
        days = float(config.archive_window_days(cfg))

    _echo_prune_plan(adir, all_repos, days, dry_run)

    verb = "would delete" if dry_run else "deleting"
    result = archive_mod.prune_archived(
        adir,
        cfg=cfg,
        older_than_days=days,
        remove_all=all_repos,
        dry_run=dry_run,
        discard=discard,
        announce=lambda line: typer.echo(f"  ⚠ {verb} with {line}"),
    )

    flags = f" --older-than {older_than}" if older_than else ""
    flags += " --all-ages" if all_repos else ""
    flags += " --dry-run" if dry_run else ""
    _report_prune_result(result, adir, cfg, dry_run, flags)


# ---- worktree ---------------------------------------------------------------
# `ws worktree …` (short form: `ws wt`, registered as a hidden alias above).
# --hive/--bead/--branch are command-local: the global -a/-r routing flags apply only
# to the `bd`/`git` passthrough, not here.


@wt_app.command("add", help="create a managed worktree (off the hive's HEAD) + run init ops.")
def wt_add(
    hive: str = typer.Option("", "--hive", help="target hive (default: cwd's hive)"),
    bead: str = typer.Option("", "--bead", help="branch bead/<id>, leaf <id>"),
    branch: str = typer.Option("", "--branch", help="literal branch name (leaf = last segment)"),
    dry_run: bool = typer.Option(
        False, "--dry-run", "--preview", help="print plan, change nothing"
    ),
    as_json: bool = typer.Option(
        False, "--json", help="emit the preview (or created result) as machine-readable JSON"
    ),
):
    from . import worktree

    worktree.add(hive=hive, bead=bead, branch=branch, dry_run=dry_run, as_json=as_json)


@wt_app.command(
    "list", help=f"list {config.BINARY_ALIAS}-managed worktrees (prefix / branch / path)."
)
def wt_list(
    as_json: bool = typer.Option(False, "--json", help="emit the versioned worktree inventory"),
    hive: str = typer.Option("", "--hive", help="limit JSON inventory to one exact hive"),
    state: str = typer.Option("", "--state", help="limit JSON inventory to one worktree state"),
    limit: int = typer.Option(50, "--limit", min=1, max=200, help="maximum JSON rows returned"),
    cursor: str | None = typer.Option(None, "--cursor", help="opaque JSON inventory cursor"),
):
    from . import worktree

    machine_options = bool(hive or state or cursor or limit != 50)
    if machine_options and not as_json:
        typer.echo("\u2717 --hive/--state/--limit/--cursor require --json", err=True)
        raise typer.Exit(2)
    worktree.list_cmd(
        as_json=as_json,
        hive=hive,
        states=(state,) if state else (),
        limit=limit,
        cursor=cursor,
    )


@wt_app.command("path", help="print the absolute path of a managed worktree (for scripts).")
def wt_path(
    ref: str = typer.Argument("", help="bead id, branch, or leaf"),
    bead: str = typer.Option("", "--bead", help="resolve by bead id"),
    hive: str = typer.Option("", "--hive", help="target hive (default: cwd's hive)"),
):
    from . import worktree

    target = bead or ref
    if not target:
        typer.echo("✗ give a <ref> or --bead <id>", err=True)
        raise typer.Exit(1)
    worktree.path_of(hive, target)


@wt_app.command("init", help="re-run init ops on an existing managed worktree.")
def wt_init(path: str):
    from . import worktree

    worktree.init_existing(path)


@wt_app.command("rm", help="remove one managed worktree.")
def wt_rm(
    ref: str = typer.Argument("", help="bead id, branch, or leaf"),
    bead: str = typer.Option("", "--bead", help="resolve by bead id"),
    hive: str = typer.Option("", "--hive", help="target hive (default: cwd's hive)"),
    force: bool = typer.Option(False, "-f", "--force", help="remove even if dirty"),
    as_json: bool = typer.Option(False, "--json", help="emit {op, hive, path, removed} as JSON"),
    discard: bool = typer.Option(
        False,
        "--discard",
        help="delete the files the refusal listed, and any other such file there when this "
        "runs (they may exist nowhere else); "
        "--force does not imply it",
    ),
):
    from . import worktree

    target = bead or ref
    if not target:
        typer.echo("✗ give a <ref> or --bead <id>", err=True)
        raise typer.Exit(1)
    worktree.remove(hive, target, force=force, as_json=as_json, discard=discard)


@wt_app.command(
    "rebind",
    help=(
        "repair presentation-binding gaps: re-bind worktrees through `herdr worktree open "
        "--path` and close orphaned `(deleted)` Herdr workspaces."
    ),
)
def wt_rebind(
    ref: str = typer.Argument("", help="bead id, branch, or leaf (default: every bound worktree)"),
    bead: str = typer.Option("", "--bead", help="resolve by bead id"),
    hive: str = typer.Option("", "--hive", help="target hive (default: cwd's hive or all hives)"),
    session: str = typer.Option("", "--session", help="Herdr session (default: the recorded one)"),
    as_json: bool = typer.Option(False, "--json", help="emit {op, rebound, closed, failed} JSON"),
):
    from . import worktree

    worktree.rebind(hive=hive, ref=bead or ref, session=session, as_json=as_json)


@wt_app.command(
    "status",
    help=(
        "show per-worktree classification (SAFE / ACTIVE / DIRTY / …) for one hive or all hives."
        " Repopulates fresh metadata before classifying — the pre-flight never uses stale data."
    ),
)
def wt_status(
    hive: str = typer.Option("", "--hive", help="target hive (default: cwd's hive or all hives)"),
    as_json: bool = typer.Option(
        False, "--json", help="emit JSON; local-safe uses a measured report"
    ),
    local_safe: bool = typer.Option(False, "--local-safe", help="local proof only; never read HQ"),
    root: list[str] | None = typer.Option(None, "--root", help="local-safe worktree roots"),  # noqa: B008
    repo: list[str] | None = typer.Option(None, "--repo", help="local-safe Git repositories"),  # noqa: B008
    base: list[str] | None = typer.Option(None, "--base", help="local-safe landing base refs"),  # noqa: B008
    targets_from: str = typer.Option("", "--targets-from", help="local-safe candidate file"),
):
    if local_safe:
        _wt_local_safe("status", hive, root, repo, base, targets_from, True, as_json)
        return
    if root or repo or base or targets_from:
        raise typer.BadParameter("recovery options require --local-safe")
    from . import worktree

    worktree.status_cmd(hive=hive, as_json=as_json)


@wt_app.command("prune", help="remove SAFE managed worktrees; --local-safe works without HQ.")
def wt_prune(
    hive: str = typer.Option("", "--hive", help="limit to one hive"),
    local_safe: bool = typer.Option(False, "--local-safe", help="local proof only; never read HQ"),
    root: list[str] | None = typer.Option(None, "--root", help="local-safe worktree roots"),  # noqa: B008
    repo: list[str] | None = typer.Option(None, "--repo", help="local-safe Git repositories"),  # noqa: B008
    base: list[str] | None = typer.Option(None, "--base", help="local-safe landing base refs"),  # noqa: B008
    targets_from: str = typer.Option("", "--targets-from", help="local-safe candidate file"),
    dry_run: bool = typer.Option(False, "--dry-run", help="local-safe preview; remove nothing"),
    as_json: bool = typer.Option(False, "--json", help="local-safe measured JSON report"),
):
    if local_safe:
        _wt_local_safe("prune", hive, root, repo, base, targets_from, dry_run, as_json)
        return
    if root or repo or base or targets_from or dry_run or as_json:
        raise typer.BadParameter("recovery options require --local-safe")
    from . import worktree

    worktree.prune(hive=hive)


def _wt_local_safe(mode, hive, roots, repos, bases, targets_from, dry_run, as_json):
    if hive:
        raise typer.BadParameter("--local-safe uses --root/--repo paths; --hive needs HQ")
    from . import worktree_local_reclaim

    argv = [
        *(arg for value in roots or [] for arg in ("--root", value)),
        *(arg for value in repos or [] for arg in ("--repo", value)),
        *(arg for value in bases or [] for arg in ("--base", value)),
        *(["--targets-from", targets_from] if targets_from else []),
        *(["--dry-run"] if dry_run else []),
        *(["--json"] if as_json else []),
    ]
    raise typer.Exit(worktree_local_reclaim.main(argv, mode=mode))


@wt_app.command(
    "local-reclaim",
    help=(
        "HQ-independent, fail-closed space reclamation for partial degradation: removes only "
        "clean, unlocked, unused, provably landed worktrees, judged from local Git/process "
        "state alone (never reads HQ or runtime config). Reports per-target results, reclaimed "
        "bytes and tmpfs usage before/after. The installed `bh` runs it before loading this CLI."
    ),
)
def wt_local_reclaim(
    paths: list[str] | None = typer.Argument(  # noqa: B008 - Typer declaration
        None, help="worktree directories to remove (bead ids need HQ; use paths)"
    ),
    root: list[str] | None = typer.Option(  # noqa: B008 - Typer declaration
        None, "--root", help="scan a worktree root for leaves (default: the worktree roots)"
    ),
    repo: list[str] | None = typer.Option(  # noqa: B008 - Typer declaration
        None, "--repo", help="consider this repository's wt/* linked worktrees"
    ),
    targets_from: str = typer.Option(
        "", "--targets-from", help="read candidate paths from FILE ('-' = stdin)"
    ),
    base: list[str] | None = typer.Option(  # noqa: B008 - Typer declaration
        None, "--base", help="landing base ref (default: main, master, origin/main|master)"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", "--preview", help="classify and measure only; remove nothing"
    ),
    strict_process_scan: bool = typer.Option(
        False,
        "--strict-process-scan",
        help="keep every target when any of your own processes is hidden by the kernel",
    ),
    as_json: bool = typer.Option(False, "--json", help="emit the structured result as JSON"),
):
    # bh-o01m6: same stdlib-only implementation the import-lazy entrypoint dispatches to.
    from . import worktree_local_reclaim

    argv = [
        *(paths or []),
        *(arg for value in root or [] for arg in ("--root", value)),
        *(arg for value in repo or [] for arg in ("--repo", value)),
        *(arg for value in base or [] for arg in ("--base", value)),
        *(["--targets-from", targets_from] if targets_from else []),
        *(["--dry-run"] if dry_run else []),
        *(["--strict-process-scan"] if strict_process_scan else []),
        *(["--json"] if as_json else []),
    ]
    raise typer.Exit(worktree_local_reclaim.main(argv))


@wt_app.command(
    "mark-landed",
    help=(
        "operator escape hatch: assert that a branch's present commit landed out of band — record "
        "it on the bead and stamp close_reason 'merged', so `prune` reaps its seat/branch; also "
        "releases an already-landed bead's kept worktree. Prefer `work land` when a PR exists."
    ),
)
def wt_mark_landed(
    ref: str = typer.Argument(..., help="bead id or wt/bead/<type>/<id> branch"),
    hive: str = typer.Option("", "--hive", help="target hive (default: cwd's hive)"),
):
    from . import worktree

    # The acting identity is the resolved seat ($BH_DEV / work.identity / git); `--as` is not on
    # the published wire catalog and wire compat rejects a new parameter on a published verb.
    worktree.mark_landed(hive, ref)


@wt_app.command(
    "mark-abandoned",
    help=(
        "record an authoritative non-landing disposition; optionally link the bead that "
        "retains or supersedes this branch"
    ),
)
def wt_mark_abandoned(
    ref: str = typer.Argument(..., help="bead id or wt/bead/<type>/<id> branch"),
    reason: str = typer.Option(..., "--reason", help="pivot, superseded, or obsolete"),
    retained_for: str = typer.Option(
        "", "--retained-for", help="bead that will consume the retained branch"
    ),
    superseded_by: str = typer.Option(
        "", "--superseded-by", help="replacement bead whose content supersedes this branch"
    ),
    hive: str = typer.Option("", "--hive", help="target hive (default: cwd's hive)"),
):
    from . import worktree

    worktree.mark_abandoned(
        hive,
        ref,
        reason,
        retained_for=retained_for,
        superseded_by=superseded_by,
    )


# ---- labels (registry) ------------------------------------------------------


@label_app.command("validate", help="lint the hive/workspace DB against the registry.")
def labels_validate(
    enforce: bool = typer.Option(False, "--enforce", help="fail on any violation (default)"),
    advisory: bool = typer.Option(False, "--advisory", help="report only, always exit 0"),
):
    mode = "advisory" if advisory and not enforce else "enforce"
    validate.validate(mode)


@label_app.command("sync", help="reconcile registry vs git-workspace.")
def labels_sync():
    registry.repos_sync()


@label_app.command("report", help="usage report per dimension.")
def labels_report():
    registry.report()


@label_app.command("allowed", help="print the allowed label set.")
def labels_allowed():
    registry.allowed()


@label_app.command("docs", help="regenerate ~/.beadhive/labels.md from config.")
def labels_docs():
    from . import intake_services  # the projected label table (intake.external.labels)

    registry.docs(sections=(intake_services.projected_label_lines,))


# ---- dolt -------------------------------------------------------------------


@dolt_app.command("up", help="start the container backend + compose + provision.")
def dolt_up():
    dolt.up()


@dolt_app.command("provision", help="wait for the app user + grant privileges.")
def dolt_provision():
    dolt.provision()


@dolt_app.command("down")
def dolt_down():
    dolt.down()


@dolt_app.command("logs")
def dolt_logs():
    dolt.logs()


@dolt_app.command("ps")
def dolt_ps():
    dolt.ps()


@dolt_app.command("sql")
def dolt_sql():
    dolt.sql()


# ---- otel -------------------------------------------------------------------


@otel_app.command("up", help="start grafana/otel-lgtm (Grafana + Collector + Loki/Tempo/Mimir).")
def otel_up():
    from . import otel_lgtm

    otel_lgtm.up()


@otel_app.command("down", help="stop the otel-lgtm stack.")
def otel_down():
    from . import otel_lgtm

    otel_lgtm.down()


@otel_app.command("logs", help="stream otel-lgtm container logs.")
def otel_logs():
    from . import otel_lgtm

    otel_lgtm.logs()


@otel_app.command("ps", help="show otel-lgtm service status.")
def otel_ps():
    from . import otel_lgtm

    otel_lgtm.ps()


@otel_app.command("enable", help="set otel.enabled = true in config.")
def otel_enable():
    res = config.set_value("otel.enabled", "true")
    _echo_problems(res["problems"])
    if not res["ok"]:
        raise typer.Exit(1)
    typer.echo("✓ otel.enabled = true")


@otel_app.command("disable", help="set otel.enabled = false in config.")
def otel_disable():
    res = config.set_value("otel.enabled", "false")
    _echo_problems(res["problems"])
    if not res["ok"]:
        raise typer.Exit(1)
    typer.echo("✓ otel.enabled = false")


@otel_app.command("endpoint", help="set otel.endpoint <url> in config.")
def otel_endpoint_cmd(
    url: str = typer.Argument(..., help="OTLP collector endpoint URL"),
):
    res = config.set_value("otel.endpoint", url)
    _echo_problems(res["problems"])
    if not res["ok"]:
        raise typer.Exit(1)
    typer.echo(f"✓ otel.endpoint = {url!r}")


# ---- config -----------------------------------------------------------------


@config_app.command("path", help="print the resolved config path.")
def config_path_cmd():
    typer.echo(config.config_path())


@config_app.command("show", help="pretty-print the resolved config (the doctor overview + extras).")
def config_show():
    from . import doctor

    doctor.show()


@config_app.command("init", help="scaffold ~/.beadhive from bundled templates.")
def config_init(
    force: bool = typer.Option(False, "-f", "--force", help="overwrite existing files"),
):
    # host.yaml is identity, not template output: minted exactly once and never rewritten,
    # not even by --force (see beadhive.host module docstring) — config.scaffold_home()
    # never re-mints it regardless of `force`.
    for dst, wrote in config.scaffold_home(force=force):
        typer.echo(f"wrote {dst}" if wrote else f"skip {dst} (exists)")

    # bh-managed workspace root (bh-cgcg.2): internal (the default) is created + seeded here
    # so `git workspace update` has a tree to run against — re-running against an already
    # provisioned root is a no-op (`ensure_seeded` never touches an existing workspace*.toml).
    # External mode is left untouched: its root + workspace*.toml already exist and are the
    # user's, not bh's, to write — nothing is written under the internal root in that case.
    from . import gitworkspace

    ws_root = Path(identity.workspace_root())
    if identity.workspace_mode(str(ws_root)) == "internal":
        if gitworkspace.ensure_seeded(ws_root):
            typer.echo(f"wrote {ws_root} (seeded workspace.toml)")
        else:
            typer.echo(f"skip {ws_root} (already seeded)")
    else:
        found = ", ".join(str(p) for p in gitworkspace.config_paths(config.load()))
        typer.echo(f"external workspace: {ws_root} ({found or 'no workspace*.toml found'})")

    typer.echo(f"✓ edit {config.config_path()} and copy .env.example → .env")


@config_app.command(
    "split",
    help="one-time migration: split an existing flat config.yaml into fleet.yaml + a "
    "reduced host config.yaml, per the fleet/host partition. Idempotent; backs up the "
    "original to config.yaml.bak first; --dry-run previews the split with zero mutation.",
)
def config_split(
    dry_run: bool = typer.Option(False, "--dry-run", help="preview the split; no writes"),
):
    from . import config_split_migration

    config_split_migration.split_flat_config(dry_run=dry_run)


@config_app.command(
    "schema",
    help="dump every known config key (dotted path, type, default, description).",
)
def config_schema_cmd(as_json: bool = typer.Option(False, "--json", help="machine payload")):
    fields = config_schema.iter_schema_fields()
    if as_json:
        from .modules.config.application.schema_artifacts import legacy_schema_rows

        typer.echo(json.dumps(legacy_schema_rows(), indent=2))
        return
    path_width = max(len(f.path) for f in fields)
    type_width = max(len(f.type) for f in fields)
    default_width = max(len(f.default) for f in fields)
    for f in fields:
        row = f"{f.path:<{path_width}}  {f.type:<{type_width}}  {f.default:<{default_width}}"
        typer.echo(f"{row}  {f.description}" if f.description else row)


#: `config validate` exit-code contract (ADR host-runtime-release-pointer Decision 13): 0 passes,
#: 1 is a schema refusal ONLY, 75 (EX_TEMPFAIL) is a load/transport failure or a missing config
#: (nothing was validated), 70 (EX_SOFTWARE) is an uncaught internal error. Scoped to validate.
VALIDATE_EXIT_INCONCLUSIVE = 75
VALIDATE_EXIT_INTERNAL = 70


def _load_failure_types() -> tuple[type[BaseException], ...]:
    # One list with the host daemon's load-inconclusive (host runtime ADR Decision 5).
    from .host_runtime_gate import load_failure_types

    return load_failure_types()


def _load_config_or_exit():
    """Return (usable or diagnostic-only source, rejection) for config validate."""
    try:
        return config.load(), None
    except FileNotFoundError:
        # No config to refuse: inconclusive (75), not a schema refusal (1).
        typer.echo(
            f"no config found — scaffold it with `{config.BINARY_ALIAS} config init`.", err=True
        )
        raise typer.Exit(VALIDATE_EXIT_INCONCLUSIVE) from None
    except config.ConfigError as exc:
        # Validation is an explicit repair-only diagnostic. A rejected source
        # cannot become a usable settings view, but its raw keys must remain
        # available for actionable typo/rename/version messages.
        from ruamel.yaml.error import YAMLError

        try:
            return config.load_raw_for_diagnostics(), str(exc)
        except (YAMLError, OSError, config.ConfigError):
            # The original usable-read rejection is already value-free. A
            # second failed parse/inspection must not expose raw YAML content.
            typer.echo(f"✗ {exc}", err=True)
            raise typer.Exit(1) from None


def _print_fix_prompt(cv, cfg) -> None:
    """`--fix`: print the paste-ready agentic-update prompt, or a no-op confirmation when the
    config is already current."""
    prompt = cv.agentic_update_prompt(cfg)
    if prompt is None:
        typer.echo(f"✓ config is already at schema v{cv.SCHEMA_VERSION} — nothing to fix.")
        return
    typer.echo(prompt)


def _report_validation_problems(cv, cfg, problems) -> None:
    """Print validation problems + the ws→bh rename table + a paste-ready agentic-update offer
    for a stale config, then exit 1 on any error-level problem (0 when only warnings)."""
    _echo_problems(problems)
    if cv.renamed_keys_present(cfg):
        typer.echo("\nws → bh renames:", err=True)
        for line in cv.renamed_key_table():
            typer.echo(line, err=True)

    offer = cv.agentic_update_prompt(cfg)
    if offer is not None:
        typer.echo(
            f"\n─ stale config — paste this to a coding agent to update it "
            f"(or run `{config.BINARY_ALIAS} config validate --fix`): ─",
            err=True,
        )
        typer.echo(offer, err=True)

    raise typer.Exit(1 if config._has_errors(problems) else 0)


@config_app.command("validate", help="validate the resolved config against the schema.")
def config_validate(
    fix: bool = typer.Option(
        False,
        "--fix",
        help="print a paste-ready prompt for a coding agent to update a stale config "
        "to the current schema (no auto-write).",
    ),
):
    """Run the schema validator over the resolved config: print problems plus the legacy-name
    migration table, exit 1 on any error (a wrong-type value or an unknown/renamed key), else 0.
    Exit 75 = config could not be loaded (HQ/SQL outage, I/O error, no config file): inconclusive.
    Exit 70 = unexpected internal error: inconclusive. Exit 1 is a schema refusal only.
    When the config is stale (missing/old schema_version or a renamed key), append a paste-ready
    agentic-update offer. `--fix` prints just that prompt. A missing config file prints
    `bh config init` guidance rather than a traceback."""
    try:
        _run_config_validate(fix)
    except typer.Exit:
        raise
    except _schema_refusal_type() as exc:
        # A SQL-route document refusal is a schema refusal, same as ConfigError (exit 1).
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from None
    except _load_failure_types() as exc:
        typer.echo(
            f"config could not be loaded ({_failure_detail(exc)}); validation is inconclusive.",
            err=True,
        )
        raise typer.Exit(VALIDATE_EXIT_INCONCLUSIVE) from None
    except Exception as exc:  # noqa: BLE001 - contract: never a bare traceback/exit 1
        typer.echo(
            f"config validation failed unexpectedly ({type(exc).__name__}); inconclusive.",
            err=True,
        )
        raise typer.Exit(VALIDATE_EXIT_INTERNAL) from None


def _schema_refusal_type() -> type[BaseException]:
    from .hq_sql_config import SqlConfigDocumentInvalid

    return SqlConfigDocumentInvalid


def _failure_detail(exc: BaseException) -> str:
    """Value-free detail for an inconclusive load: layer, class, plus an errno name or a refusal
    code (never message text)."""
    import errno
    import re

    from .hq_control_plane import ControlPlaneError
    from .hq_port import HqError, HqRefused
    from .hq_sql_config import SqlConfigError

    if isinstance(exc, SqlConfigError):
        layer = "SQL config"
    elif isinstance(exc, (HqError, ControlPlaneError)):
        layer = "HQ plane"
    else:
        layer = "config file I/O"
    detail = f"{layer}: {type(exc).__name__}"
    if isinstance(exc, OSError) and exc.errno in errno.errorcode:
        detail += f", {errno.errorcode[exc.errno]}"
    code = getattr(exc, "code", None) if isinstance(exc, HqRefused) else None
    if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
        detail += f": {code}"
    return detail


def _host_layer_or_empty():
    """This host's own document (host.yaml) for the routing off switch; ``{}`` when unreadable
    (a host.yaml problem is reported by the load above, not here)."""
    try:
        return config.load_host() or {}
    except Exception:  # noqa: BLE001 - no readable host layer: no host off switch
        return {}


def _run_config_validate(fix: bool) -> None:
    from . import config_validate as cv

    cfg, rejection = _load_config_or_exit()

    if fix:
        _print_fix_prompt(cv, cfg)
        if rejection is not None:
            typer.echo(f"✗ {rejection}", err=True)
            raise typer.Exit(1)
        return

    problems = (
        cv.validate_config(cfg)
        + cv.plugin_settings_problems(cfg)
        + cv.validation_routing_problems(cfg, host=_host_layer_or_empty())
        + cv.validation_routing_shard_problems(cfg, host=_host_layer_or_empty())
    )
    if rejection is not None:
        problems.append(config._problem("error", rejection))
    if not problems:
        typer.echo(f"✓ config is valid (schema v{cv.SCHEMA_VERSION}).")
        return

    _report_validation_problems(cv, cfg, problems)


def _echo_value(value) -> None:
    """Print a config value for `config get`: bools as true/false, scalars verbatim, lists/maps
    as compact JSON so the output round-trips back through `config set --json`."""
    if isinstance(value, bool):
        typer.echo("true" if value else "false")
    elif isinstance(value, (str, int, float)):
        typer.echo(str(value))
    else:
        import json

        typer.echo(json.dumps(value, default=str))


def _echo_problems(problems) -> None:
    """Surface validation problems on stderr — `error` (rejects) and `warning` (proceeds)."""
    for p in problems:
        mark = "✗" if p["level"] == "error" else "⚠"
        typer.echo(f"{mark} {p['message']}", err=True)


#: --scope values `config get/set/unset` accept — mirrors `config.SCOPE_FLEET`/`SCOPE_HOST`.
_SCOPE_HELP = "fleet|host — read/write the named layer instead of the merged/default view"


def _resolve_scope(scope: str) -> str | None:
    """Validate a `--scope` option: "" (unset) passes through as None; anything other than
    `fleet`/`host` exits 1 with a clear message instead of silently misrouting the read/write."""
    if not scope:
        return None
    if scope not in (config.SCOPE_FLEET, config.SCOPE_HOST):
        typer.echo(
            f"✗ --scope must be '{config.SCOPE_FLEET}' or '{config.SCOPE_HOST}', got {scope!r}",
            err=True,
        )
        raise typer.Exit(1)
    return scope


@config_app.command(
    "get",
    help=f"read a dotted config key (e.g. `{config.BINARY_ALIAS} config get otel.enabled`).",
)
def config_get(
    key: str = typer.Argument(..., help="dotted.key path into the config"),
    scope: str = typer.Option("", "--scope", help=_SCOPE_HELP + " (default: merged view)"),
    hive: str = typer.Option(
        "",
        "--hive",
        help="read the value as this hive (id or registered prefix) sees it, with its "
        "per-hive overlay applied; the layer it came from is named on stderr",
    ),
):
    if hive:
        if scope:
            typer.echo("✗ --hive and --scope cannot be combined", err=True)
            raise typer.Exit(1)
        from . import backfill_effective

        try:
            view, layer = backfill_effective.effective_view(
                config.load(), hive, config._split_key(key)
            )
        except backfill_effective.BackfillHiveError as exc:
            typer.echo(f"✗ {exc}", err=True)
            raise typer.Exit(1) from None
        res = config.get_value(key, cfg=view)
        if not res["ok"]:
            _echo_problems(res["problems"])
            raise typer.Exit(1)
        _echo_value(res["value"])
        typer.echo(f"layer: {layer}", err=True)
        return
    res = config.get_value(key, scope=_resolve_scope(scope))
    if not res["ok"]:
        _echo_problems(res["problems"])
        raise typer.Exit(1)
    _echo_value(res["value"])


def _fleet_key_exists(key: str) -> bool:
    """Whether the fleet document already carries ``key`` (unreadable counts as present:
    ``set_value`` reports an unusable fleet document itself)."""
    try:
        return bool(config.get_value(key, scope=config.SCOPE_FLEET)["ok"])
    except Exception:  # noqa: BLE001
        return True


def _fleet_key_value(key: str):
    """The fleet document's current value of ``key``; ``None`` when absent or unreadable."""
    try:
        res = config.get_value(key, scope=config.SCOPE_FLEET)
        return res["value"] if res["ok"] else None
    except Exception:  # noqa: BLE001
        return None


def _fleet_reader_preflight(key: str, raw: str, as_json: bool, scope: str | None) -> None:
    """Refuse (or warn about) any key the write makes NEW to the fleet document while a live
    reader runs a release that would reject it (bh-3n5p1h, :mod:`beadhive.fleet_reader_guard`)."""
    parts = config._split_key(key)
    hive_override = scope is None and len(parts) > 2 and parts[0] == "hives"
    if scope != config.SCOPE_FLEET and not hive_override:
        return
    from . import fleet_reader_guard

    try:
        value = config.coerce_value(raw, as_json)
    except ValueError:
        return  # set_value reports the unparseable value itself
    # Leaf by leaf: a parent that already exists must not carry a new key past the guard.
    refusal, warnings = fleet_reader_guard.preflight(
        key, value, exists=_fleet_key_exists, current=_fleet_key_value
    )
    for warning in warnings:
        typer.echo(f"⚠ {warning}", err=True)
    if refusal is not None:
        typer.echo(f"✗ {refusal}", err=True)
        raise typer.Exit(1)


@config_app.command("set", help="set a dotted config key (bool/int coercion; --json for maps).")
def config_set(
    key: str = typer.Argument(..., help="dotted.key path into the config"),
    value: str = typer.Argument(..., help="value (true|false→bool, integer→int, else string)"),
    as_json: bool = typer.Option(False, "--json", help="parse value as JSON (lists/maps/literals)"),
    scope: str = typer.Option("", "--scope", help=_SCOPE_HELP + " (default: host)"),
):
    resolved = _resolve_scope(scope)
    _fleet_reader_preflight(key, value, as_json, resolved)
    res = config.set_value(key, value, as_json=as_json, scope=resolved)
    _echo_problems(res["problems"])
    if not res["ok"]:
        raise typer.Exit(1)
    typer.echo(f"✓ {key} = {res['new']!r}")


@config_app.command(
    "unset",
    help=f"delete a dotted config key (e.g. `{config.BINARY_ALIAS} config unset otel`).",
)
def config_unset(
    key: str = typer.Argument(..., help="dotted.key path into the config"),
    scope: str = typer.Option("", "--scope", help=_SCOPE_HELP + " (default: host)"),
):
    res = config.unset_value(key, scope=_resolve_scope(scope))
    if not res["ok"]:
        _echo_problems(res["problems"])
        raise typer.Exit(1)
    typer.echo(f"✓ unset {key}")


# ---- mcp ---------------------------------------------------------------------
# FastMCP stdio server (fastmcp is a core dependency of ws). ws.mcp imports fastmcp lazily, so
# wiring this subcommand never drags it into the main CLI import path.

#: The name used to register the server with Claude Code (the `<name>` arg passed
#: to `claude mcp add`). Kept as a constant so tests and the help text never drift.
MCP_SERVER_NAME = config.BINARY_ALIAS

#: The Claude Code MCP scope applied by default when running `bh mcp install`.
MCP_DEFAULT_SCOPE = "user"


def _build_claude_mcp_add_cmd(scope: str = MCP_DEFAULT_SCOPE) -> list[str]:
    """Return the argv list for `claude mcp add bh --scope <scope> -- bh mcp serve`.

    Pure (no I/O, no side effects): the install command calls this once and passes the
    result to subprocess so tests can assert the exact command without spawning a process.
    """
    return [
        "claude",
        "mcp",
        "add",
        MCP_SERVER_NAME,
        "--scope",
        scope,
        "--",
        config.BINARY_ALIAS,
        "mcp",
        "serve",
    ]


@mcp_app.command(
    "serve",
    help=f"run the {config.BINARY_ALIAS} MCP server over stdio "
    f"(fastmcp is a core dependency of {config.BINARY_ALIAS}).",
)
def mcp_serve():
    from . import mcp as mcp_mod

    try:
        mcp_mod.serve()
    except mcp_mod.MCPUnavailable as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from exc


@mcp_app.command(
    "install",
    help=(
        f"Wire the {config.BINARY_ALIAS} MCP server into Claude Code "
        "(runs once, persists across hives).\n\n"
        f"Shells out to: claude mcp add {config.BINARY_ALIAS} --scope user "
        f"-- {config.BINARY_ALIAS} mcp serve\n\n"
        f"After registration, every Claude Code session sees the {config.BINARY_ALIAS} "
        "control-plane tools:\n"
        "hive_onboard, hive_add, config_set, hive_status, hive_list, plan_check."
    ),
)
def mcp_install(
    scope: str = typer.Option(
        MCP_DEFAULT_SCOPE,
        help="Claude Code MCP scope. Use 'user' (default) for all projects, 'local' for CWD only.",
    ),
):
    """Register the bh MCP server with Claude Code at the given scope.

    Equivalent to running manually:

        claude mcp add bh --scope user -- bh mcp serve

    Exits with an error and prints the manual command when the `claude` binary is not on PATH.
    """
    import subprocess

    claude_bin = shutil.which("claude")
    cmd = _build_claude_mcp_add_cmd(scope)

    if claude_bin is None:
        manual = " ".join(cmd)
        typer.echo(
            "✗ 'claude' binary not found on PATH — install Claude Code first.\n"
            f"  Once installed, run manually:\n\n    {manual}",
            err=True,
        )
        raise typer.Exit(1)

    # ponytail: blocking subprocess.run is intentional here, not a hot-path deferral candidate
    # — `mcp install` is a one-shot interactive admin verb a human runs once per machine, and the
    # command's own success/failure message (below) depends on `claude mcp add`'s exit code, so
    # the call has to be synchronous regardless.
    result = subprocess.run(cmd, check=False)  # noqa: S603
    if result.returncode != 0:
        typer.echo(f"✗ 'claude mcp add' exited {result.returncode}", err=True)
        raise typer.Exit(result.returncode)
    typer.echo(f"✓ {config.BINARY_ALIAS} MCP server registered with Claude Code (scope={scope}).")


# ---- setup ------------------------------------------------------------------


@setup_app.command("check", help=f"probe post-{config.BINARY_ALIAS} deps and cache the result.")
def setup_check(
    as_json: bool = typer.Option(
        False, "--json", help="emit the structured, schema-versioned check result as JSON"
    ),
):
    """`--json` (bh-0olv9.2) emits `setup.check_payload`: per-tool presence, version,
    satisfied/unsatisfied and the per-tool REMEDY, plus the advisories — on stdout with nothing
    interleaved. Same probe, same cache write, same exit code as the text render, because the
    text render is this same object echoed rather than a second assembly of it."""
    from . import setup as setup_mod

    setup_mod.run_check(
        as_json=as_json,
        daemon_advisories=host_cli.daemon_setup_advisories,
    )


@setup_app.command("show", help="report cached setup status without re-probing.")
def setup_show():
    from . import setup as setup_mod

    setup_mod.run_show()


@setup_app.command(
    "guide",
    help="export the bundled setup Guide to ~/.beadhive/guides/setup/, then hand it to your "
    "harness — or walk it here with --wizard.",
)
def setup_guide_cmd(
    wizard: bool = typer.Option(
        False, "--wizard", help="walk the exported steps interactively in this terminal"
    ),
    handoff: bool = typer.Option(
        False, "--handoff", help="export + print the walk instruction only; never prompt"
    ),
    force: bool = typer.Option(
        False, "-f", "--force", help="overwrite exported files that differ from the bundled copy"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="report what would be exported, change nothing"
    ),
):
    """WHY THIS LIVES UNDER `setup` (bh-0olv9.6) — the same call `setup toolchain` made
    (bh-vmdq.7): `setup` already owns the probe that REPORTS the gap (`setup check`), so it owns
    the thing that closes it. `bh dep` is a table surface over individual tools; a guided walk is
    not a dep row.

    Export is idempotent and never silently clobbers: a file you edited is left alone and named
    in the report, with `--force` as the way to take the bundled copy instead.

    The default hands off rather than guessing at your harness — see `setup_guide`'s module
    docstring for why Guide-awareness is not probed. `--wizard` forces the CLI fallback, whose
    step list is DERIVED from the exported `steps/` files, never hardcoded here.
    """
    from . import setup_guide as guide_mod

    if wizard and handoff:
        typer.echo("✗ --wizard and --handoff are opposite branches — pass at most one.", err=True)
        raise typer.Exit(2)
    guide_mod.run_guide(wizard_mode=wizard, handoff_mode=handoff, force=force, dry_run=dry_run)


@setup_app.command(
    "toolchain",
    help="install the pinned toolchain (bd, dolt, gh, git-workspace) via nix — no checkout needed.",
)
def setup_toolchain(
    dry_run: bool = typer.Option(False, "--dry-run", help="print the command, change nothing"),
):
    """WHY THIS LIVES UNDER `setup` AND NOT `dep` (bh-vmdq.7).

    It IS a real choice between two commands — `bh dep` ships in this same release with
    list/show/install/auth. The decision rests on what each one owns:

    `bh dep` is PER-DEP and deliberately does not install infra. All four infra rows
    (git-workspace, gh, bd, dolt) carry no install route on purpose, because there is no
    universal per-tool command for them and putting that branch inside the table is what ADR
    Decision 5 forbids — the bh-tccp bug family (five instances) came from exactly that
    knowledge leaking into per-row prose. Giving those rows an install route here would be that
    change by another name.

    The toolchain is not four installs; it is ONE nix invocation that places all four at once,
    pinned together by flake.lock. That is a statement about machine readiness, which is
    `setup`'s concern — and `setup check` is already the verb that reports the gap, so remedy
    belongs beside the thing that names it.

    THIS DOES NOT MAKE `bh` AN INSTALLER OF INFRA DEPS. It shells out to nix and nothing else:
    no per-tool install commands, no platform branch, no `install.cmd` rows for the four infra
    deps. ADR Decision 5's no-platform-branching property is untouched — the nix profile stays
    the mechanism and `bh` only invokes it. That distinction is the whole reason the dependency
    table is not the place for this.

    NIX ITSELF IS NOT INSTALLED HERE, and cannot be: it needs root (and on macOS creates an APFS
    volume), which is a human step on any machine with hardware-token sudo or a corporate policy
    against daemon installs. This refuses with a pointer rather than pretending otherwise.
    """
    import shutil

    from . import setup as setup_mod

    if shutil.which("nix") is None:
        typer.echo("nix not found — it is a prerequisite, not something bh installs.")
        typer.echo("  Installing nix needs root; see INSTALL.md's managed path.")
        raise typer.Exit(1)

    cmd = setup_mod.toolchain_install_cmd()
    if dry_run:
        typer.echo(" ".join(cmd))
        return
    rc = setup_mod.install_toolchain(cmd)
    raise typer.Exit(rc)


# ---- `bh harness …` — thin aliases onto `bh dep` (bh-hsus.6) -----------------
#
# "harness" is a FILTER over the dep table (`kind == "harness"`), not a noun of its own: the verb
# had to probe `gh`, which runs no seat and is not a harness. These three survive because
# bh-q160.3's acceptance and the documented adoption sequences name them, and each one is a
# CALL into `dep_cli` rather than a second implementation — there is no path by which the alias
# and the canonical verb can drift apart.


@harness_app.command("list", help="alias: `bh dep list --kind harness`.")
def harness_list():
    dep_cli.ls(kind="harness", missing=False)


@harness_app.command("auth", help="alias: `bh dep auth [<name>] [--check]`.")
def harness_auth(
    name: str = typer.Argument("", help="probe one row only (gh|claude|codex)"),
    check: bool = typer.Option(
        False, "--check", help="exit non-zero when the host is not usable (CI/headless gate)."
    ),
):
    dep_cli.auth(name=name, check=check)


@harness_app.command("install", help="alias: `bh dep install <name>`.")
def harness_install(
    name: str = typer.Argument(
        ..., help="harness to bootstrap (claude; codex names its own remedy)"
    ),
    version: str = typer.Option(
        "",
        "--version",
        help=(
            "install target (stable|latest|X.Y.Z); defaults to $BH_CLAUDE_CODE_VERSION if set. "
            "Pins ONLY this initial bootstrap — once claude is on PATH it owns its own version "
            "(`claude install <target>` / `claude update`, background auto-update on by default), "
            "and this flag has no further effect. It is never consulted for an already-installed "
            "harness, so it cannot fight that auto-update."
        ),
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="skip the proprietary-licence confirmation (for headless runs)."
    ),
):
    dep_cli.install(name=name, version=version, yes=yes)


# ---- top-level --------------------------------------------------------------


_DOCTOR_SECTION_OPT = typer.Option(
    [],
    "--section",
    help="run only this doctor section (repeatable); overrides doctor.skip_sections",
)


@app.command(
    "doctor",
    rich_help_panel=ADMIN_PANEL,
    help="status + diagnostics: providers, orgs, repo counts, warnings.",
)
def doctor_cmd(
    as_json: bool = typer.Option(
        False, "--json", help="emit the structured, schema-versioned diagnostics as JSON"
    ),
    verbose: bool = typer.Option(
        False, "-v", "--verbose", help="also print the per-section timings breakdown (bh-8nnh7)"
    ),
    seats: bool = typer.Option(
        False,
        "--seats",
        help=(
            "run the full per-seat `hitch profile preflight` check (~2.7s, 7 seats); the "
            "default report only checks that hitch itself is usable and says so (bh-gqfrm)"
        ),
    ),
    section: list[str] = _DOCTOR_SECTION_OPT,
    full: bool = typer.Option(
        False,
        "--full",
        help="run every section, including those in doctor.skip_sections (default: none)",
    ),
):
    """`--json` (bh-0olv9.2) emits `doctor.doctor_payload` — the same section-keyed object the
    text render is built from, and the same one the `beadhive://doctor` MCP resource serves.
    `--verbose` prints the per-section wall-clock timings under the text report; the JSON
    payload always carries them regardless of this flag. `--seats` opts into the full 7-seat
    hitch preflight fanout (bh-gqfrm) — the default Seats section skips it and says so.
    Sections listed in `doctor.skip_sections` (default: none) are skipped and reported as
    skipped; `--full` runs everything, `--section NAME` only NAME."""
    from . import doctor

    try:
        doctor.doctor(
            as_json=as_json, verbose=verbose, seats=seats, sections=list(section) or None, full=full
        )
    except doctor.UnknownSectionError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc


@alerts_app.command("show", help="render active agent-steering alerts.")
def alerts_show(
    as_json: bool = typer.Option(False, "--json", help="emit the normalized alert list as JSON"),
):
    """Print active alerts, or an explicit clean result when there are none."""
    from . import alerts

    rows = alerts.active()
    if as_json:
        jsonout.emit(rows)
        return
    if not rows:
        typer.echo("✓ no active alerts")
        return
    for row in rows:
        typer.echo(f"[{row['severity']}] {row['code']}: {row['message']}")
        typer.echo(f"  Remediation: {row['remediation']}")


# ---- backup (bh-cmqp.2, bh-5009a) --------------------------------------------
# Four roots, one boundary contract: docs/design/backup-retention-boundary-adr.md.
# `export`/`usage`/`reclaim`/`migrate-layout` — a real Typer group (not a bare command with
# subcommands bolted on): a positional `dest` argument and named subcommands are ambiguous
# together in Click's parser (confirmed empirically before choosing this shape over it —
# `bh backup usage` would silently export to a directory literally named "usage").
backup_app = typer.Typer(
    no_args_is_help=True,
    help="Backup roots: HQ pre-push snapshots, bd's own per-hive Dolt backup, the JSONL "
    "interchange mirror, and migrate-storage's pre-migration sets — see "
    "docs/design/backup-retention-boundary-adr.md for the boundary + retention policy "
    "behind each.",
)
app.add_typer(backup_app, name="backup", rich_help_panel=ADMIN_PANEL)


@backup_app.command("export", help="export issues to a JSONL mirror (was the bare `bh backup`).")
def backup_export(
    dest: str = typer.Argument(
        None,
        help="export destination (default: a fixed per-hive path under "
        "$BH_HOME/backups/mirrors/, independent of cwd — see `bh backup usage`)",
    ),
):
    """Ad hoc interchange snapshot — overwrites `issues.jsonl` in place each run (no history
    retained by design; pass an explicit `dest` for a series of dated copies, at which point
    keeping/pruning them is on you). NOT a restore source for `bh hq restore` or `bd backup
    restore` — see the ADR for why this is deliberately separate from those."""
    from . import backup as backup_mod

    out_dir = Path(dest) if dest else backup_mod.mirror_root()
    out_dir.mkdir(parents=True, exist_ok=True)
    bd_mod.run(["export", "-o", f"{out_dir}/issues.jsonl", "--all"], Path.cwd())
    typer.echo(f"exported → {out_dir}/issues.jsonl")


@backup_app.command("usage", help="disk usage + retention policy across every backup root.")
def backup_usage_cmd(
    as_json: bool = typer.Option(False, "--json", help="emit machine-readable JSON"),
):
    import json as json_mod

    from . import backup as backup_mod
    from .safety import format_bytes

    cfg = config.load()
    entries = backup_mod.usage_report(cfg)
    warning = backup_mod.total_warning(entries, cfg)

    if as_json:
        out = {
            "roots": [
                {
                    "root": e.root,
                    "label": e.label,
                    "path": str(e.path),
                    "size_bytes": e.size_bytes,
                    "detail": e.detail,
                }
                for e in entries
            ],
            "total_bytes": sum(e.size_bytes for e in entries),
            "warning": warning,
        }
        typer.echo(json_mod.dumps(out, indent=2))
        return

    typer.echo("Backup usage:")
    col_w = max(len(e.label) for e in entries)
    for e in entries:
        typer.echo(f"  {e.label:<{col_w}}  {format_bytes(e.size_bytes):>10}  {e.path}")
        typer.echo(f"  {'':<{col_w}}  {'':>10}  {e.detail}")
    total = sum(e.size_bytes for e in entries)
    typer.echo(f"\n  total: {format_bytes(total)} across {len(entries)} root(s)")
    if warning:
        typer.echo(f"  ⚠ {warning}")


@backup_app.command(
    "snapshot",
    help="take a restore-attested native snapshot of a hive: JSONL floor + native Dolt backup + "
    "registry + manifest, restored into a scratch database and fingerprint-matched before it "
    "reports success (bh-ksmt0.4). bd's single backup slot is always put back. --dry-run plans.",
)
def backup_snapshot_cmd(
    hive: str = typer.Option("", "--hive", help="hive to snapshot (default: cwd's hive)"),
    hq: bool = typer.Option(False, "--hq", help="snapshot the Factory HQ store"),
    dry_run: bool = typer.Option(False, "--dry-run", help="plan only; no writes"),
    as_json: bool = typer.Option(False, "--json", help="emit machine-readable JSON"),
):
    from .backup_cli import impl_snapshot

    impl_snapshot(config.load(), hive, hq, dry_run, as_json)


@backup_app.command(
    "list",
    help="list backup sets (native snapshots with their verification state, plus HQ pre-push "
    "sets). --hive narrows to one hive.",
)
def backup_list_cmd(
    hive: str = typer.Option("", "--hive", help="only this hive's sets"),
    as_json: bool = typer.Option(False, "--json", help="emit machine-readable JSON"),
):
    from .backup_cli import impl_list

    impl_list(config.load(), hive, as_json)


@backup_app.command(
    "verify",
    help="verify a snapshot set: manifest fitness, checksums, JSONL count; --restore-test also "
    "restores the native backup into a scratch database and compares the full fingerprint.",
)
def backup_verify_cmd(
    set_ref: str = typer.Argument(None, help="set directory or name (default: newest)"),
    hive: str = typer.Option("", "--hive", help="hive the set belongs to (default: cwd's hive)"),
    hq: bool = typer.Option(False, "--hq", help="the Factory HQ store"),
    restore_test: bool = typer.Option(
        False, "--restore-test", help="restore into a scratch database and compare fingerprints"
    ),
    as_json: bool = typer.Option(False, "--json", help="emit machine-readable JSON"),
):
    from .backup_cli import impl_verify

    impl_verify(config.load(), set_ref, hive, hq, restore_test, as_json)


@backup_app.command(
    "restore",
    help="restore a verified snapshot set over a hive's LIVE database. Never implicit: --dry-run "
    "previews; a real run needs --confirm <hive> (type the hive's name) and first takes a "
    "pre-restore snapshot of the live store (refused if that fails). The registry is "
    "re-applied and the result fingerprint-checked afterwards.",
)
def backup_restore_cmd(
    set_ref: str = typer.Argument(None, help="set directory or name (default: newest)"),
    hive: str = typer.Option("", "--hive", help="hive to restore (default: cwd's hive)"),
    hq: bool = typer.Option(False, "--hq", help="the Factory HQ store"),
    dry_run: bool = typer.Option(False, "--dry-run", help="preview the plan; no writes"),
    confirm: str = typer.Option(
        "", "--confirm", help="the hive's name (provider/org/repo), required to overwrite"
    ),
    as_json: bool = typer.Option(False, "--json", help="emit machine-readable JSON"),
    no_pre_restore_snapshot: bool = typer.Option(
        False,
        "--no-pre-restore-snapshot",
        help="restore WITHOUT a safety snapshot; accepted only when the live store is "
        "unreadable (nothing to save)",
    ),
):
    from .backup_cli import impl_restore

    impl_restore(
        config.load(), set_ref, hive, hq, dry_run, confirm, as_json, no_pre_restore_snapshot
    )


@backup_app.command(
    "migrate-layout",
    help="one-time relocation of pre-bh-5009a backup artifacts into $BH_HOME/backups/"
    "{hq,mirrors,migrate}/, and heal any hive left with a dangling/mis-pointed bd backup "
    "registration (bh-ypfnu). Reads work either way — this just stops `usage` reporting a "
    "legacy row. --dry-run previews (default), --confirm applies.",
)
def backup_migrate_layout_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="preview the moves; no writes"),
    confirm: bool = typer.Option(False, "--confirm", help="required to actually relocate"),
):
    from . import backup as backup_mod
    from .identity import resolve_actor
    from .safety import format_bytes

    cfg = config.load()
    preview = dry_run or not confirm
    result = backup_mod.migrate_layout(cfg, dry_run=preview, actor=resolve_actor("", ""))

    for msg in result.skipped:
        typer.echo(f"  ! skipped malformed fleet entry: {msg}", err=True)
    if not result.moves:
        typer.echo("nothing to relocate — every backup artifact is already in the current layout")
        if result.skipped:
            raise typer.Exit(1)
        return
    for m in result.moves:
        mark = "✗" if m.error else ("○" if preview else "✓")
        typer.echo(f"  {mark} [{m.kind}] {m.src} -> {m.dest}  ({format_bytes(m.size_bytes)})")
        if m.error:
            typer.echo(f"      {m.error}")
        elif m.how:
            typer.echo(f"      {m.how}")
    for note in result.notes:
        typer.echo(f"  note: {note}")
    verb = "would relocate" if preview else "relocated"
    typer.echo(f"\n  {verb} {len(result.moves)} set(s), {format_bytes(result.moved_bytes)}")
    if preview:
        typer.echo("  (preview — pass --confirm to apply)")
    if not result.ok and not (preview and not result.skipped and result.moves):
        raise typer.Exit(1)


@backup_app.command(
    "reclaim",
    help="apply each root's retention policy: --dry-run previews, --root narrows, --confirm "
    "is required to rotate the hive root or remove superseded caches.",
)
def backup_reclaim_cmd(
    root: str = typer.Option("all", "--root", help="cache | hq | hive | migrate | all"),
    hive_id: str = typer.Option(
        "", "--hive", help="hive for the hive root's rotate (default: cwd's hive)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="preview the plan; no writes"),
    confirm: bool = typer.Option(
        False,
        "--confirm",
        help="proceed with a real hive-root rotate, removal of superseded caches, or removal "
        "of a kept in-repo pre-migrate store",
    ),
    force: bool = typer.Option(
        False, "--force", help="rotate the hive root even under backup.hive_cap_mb"
    ),
):
    from . import backup as backup_mod
    from .safety import format_bytes
    from .wt_status import WtClassification

    if root not in ("cache", "hq", "hive", "migrate", "all"):
        typer.echo(f"✗ --root must be cache | hq | hive | migrate | all, got {root!r}", err=True)
        raise typer.Exit(1)
    cfg = config.load()

    if root in ("cache", "all"):
        preview = dry_run or not confirm
        cache = backup_mod.reclaim_cache_entries(cfg, dry_run=preview)
        for row in cache.entries:
            error = cache.errors.get(row.path, "")
            if error:
                mark = "✗"
            elif row.safe:
                mark = "○" if preview else "✓"
            else:
                mark = "-"
            typer.echo(
                f"cache: {mark} [{row.classification.value.upper()}] {row.hive}  "
                f"{format_bytes(row.size_bytes)}"
            )
            typer.echo(f"       {row.reason}; {row.path}")
            if error:
                typer.echo(f"       removal failed: {error}")

        superseded = [row for row in cache.entries if row.safe]
        retained = [row for row in cache.entries if row.classification is WtClassification.RETAINED]
        stale = [row for row in cache.entries if row.classification is WtClassification.STALE]
        action_count = len(superseded) if preview else len(cache.removed)
        verb = "would reclaim" if preview else "reclaimed"
        typer.echo(
            f"cache: {verb} {action_count} SUPERSEDED entr{('y' if action_count == 1 else 'ies')} "
            f"({format_bytes(cache.reclaimed_bytes)}); retain {len(retained)} only-copy "
            f"entr{('y' if len(retained) == 1 else 'ies')} "
            f"({format_bytes(sum(row.size_bytes for row in retained))}); "
            f"leave {len(stale)} STALE"
        )
        if preview:
            typer.echo("cache: preview only — pass --confirm to remove SUPERSEDED entries")
        if not cache.ok:
            raise typer.Exit(1)
        if root == "cache" and not dry_run and not confirm:
            raise typer.Exit(1)

    if root in ("hq", "all"):
        result = backup_mod.prune_hq_backups(cfg, dry_run=dry_run)
        verb = "would prune" if dry_run else "pruned"
        if result.removed:
            typer.echo(
                f"hq: {verb} {len(result.removed)} old set(s) "
                f"({format_bytes(result.reclaimed_bytes)}): {', '.join(result.removed)}"
            )
        else:
            typer.echo("hq: nothing to prune")

    if root in ("hive", "all"):
        hive_dir = registry.hive_dir_for(cfg, hive_id)
        rotate = backup_mod.rotate_hive_backup(
            hive_dir, cfg, dry_run=dry_run, confirm=confirm, force=force
        )
        for line in rotate.actions:
            typer.echo(f"hive ({hive_dir.name}): {line}")
        if rotate.rotated_to is not None:
            prune = backup_mod.prune_hive_rotated(hive_dir, cfg, dry_run=dry_run)
            if prune.removed:
                verb = "would prune" if dry_run else "pruned"
                typer.echo(
                    f"hive: {verb} {len(prune.removed)} old generation(s) "
                    f"({format_bytes(prune.reclaimed_bytes)})"
                )
        if not rotate.ok and not dry_run:
            raise typer.Exit(1)

    if root in ("migrate", "all"):
        prune = backup_mod.prune_migrate_backups(cfg=cfg, dry_run=dry_run)
        verb = "would prune" if dry_run else "pruned"
        if prune.removed:
            typer.echo(
                f"migrate: {verb} {len(prune.removed)} old set(s) "
                f"({format_bytes(prune.reclaimed_bytes)}): {', '.join(prune.removed)}"
            )
        else:
            typer.echo("migrate: nothing to prune")

        # The in-repo half. Gated behind --confirm even though the sets above are not: this
        # deletes a directory inside the operator's own working tree, which is a different kind
        # of blast radius from pruning bh's own artifact root.
        stores = backup_mod.pre_migrate_stores(cfg)
        if stores:
            preview = dry_run or not confirm
            removal = backup_mod.prune_pre_migrate_stores(cfg, dry_run=preview)
            verb = "would remove" if preview else "removed"
            typer.echo(
                f"migrate: {verb} {len(removal.removed)} in-repo pre-migrate store(s) "
                f"({format_bytes(removal.reclaimed_bytes)})"
            )
            for path in removal.removed:
                typer.echo(f"    {path}")
            if preview:
                typer.echo("    (pass --confirm to remove them)")


# Catalog declarations now own the assembled command/group identities.  The application modules
# above supplied handlers and CLI presentation metadata; this composition step rebinds the
# provisional Typer registrations in place so historical app identities remain compatible.
CLI_PROJECTION = _project_cli_tree(
    app,
    unavailable_optional_plugins=(
        cli_plugin_mounts.PLUGIN_GROUP_IDS
        if cli_plugin_mounts.deferred()
        else _canonically_disabled_optional_plugins(_PLUGIN_CONFIG)
    ),
)


def main():
    cli_root.run(app)


if __name__ == "__main__":
    main()
