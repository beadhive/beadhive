"""The ``bh bd`` command: one handler and one registration for both command trees (bh-zlsng).

The full command tree (:mod:`beadhive.cli`) and the import-lazy ``bd`` fast path
(:mod:`beadhive.cli_fastpath`) both register the command through :func:`register`, so the
passthrough gate, its telemetry and the hand-off to :func:`beadhive.bd.passthrough` (hive
routing, the publish / host-lease / writer-fence / wisp-cleanup guards, ``create`` / ``import``
labelling and the store-sized ``dolt push|pull`` timeouts) exist once. Keep this module's imports
light: it is on the fast path.
"""

from __future__ import annotations

import typer

from . import bd as bd_mod
from . import otel
from .config_consumer_ports import work_settings as config

NAME = "bd"

#: The help panel the full tree lists the command under.
PANEL = "Passthrough"

HELP = (
    "Passthrough to bd; `bd create` auto-applies provider/org/repo "
    "(`create --json <path>|-` takes a whole bead as one document — no prose through the shell)."
)


def bd_passthrough(ctx: typer.Context):
    if not config.bd_pass_enabled():
        otel.count_passthrough("bd", allowed=False)
        typer.echo(
            f"✗ `{config.BINARY_ALIAS} bd` passthrough is disabled "
            "(default off; passthrough.bd_enabled).\n"
            f"  Read beads with `{config.BINARY_ALIAS} work ready|issue|list`; "
            f"file plans with `{config.BINARY_ALIAS} plan file`;\n"
            f"  drive beads with `{config.BINARY_ALIAS} work`. "
            "Set BH_BD_PASS_ENABLED=1 (or BH_DEBUG=1) to override.",
            err=True,
        )
        raise typer.Exit(1)
    otel.count_passthrough("bd", allowed=True)
    mode, target = ctx.obj or ("cwd", None)
    bd_mod.passthrough(mode, target, ctx.args)


def register(app: typer.Typer, *, rich_help_panel: str | None = PANEL):
    """Register ``bd`` on *app* (a root app) and return the handler. Both trees then rebind it
    from its catalog declaration (:func:`beadhive.adapters.cli.tree.project_cli_leaf` /
    ``project_cli_tree``)."""
    return app.command(
        NAME,
        context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
        add_help_option=False,
        rich_help_panel=rich_help_panel,
        help=HELP,
    )(bd_passthrough)
