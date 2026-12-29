"""The ``bh config get`` command, and what the other ``config`` verbs share with it (bh-jll5jw).

The full command tree (:mod:`beadhive.cli`) and the import-lazy fast path
(:mod:`beadhive.cli_fastpath`) both register the command through :func:`register`. Keep this
module's imports light: it is on the fast path.
"""

from __future__ import annotations

import typer

from .config_consumer_ports import config_read_settings as config

NAME = "get"

HELP = f"read a dotted config key (e.g. `{config.BINARY_ALIAS} config get otel.enabled`)."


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
    res = _read_key(key, _resolve_scope(scope))
    if not res["ok"]:
        _echo_problems(res["problems"])
        raise typer.Exit(1)
    _echo_value(res["value"])


def _read_key(key: str, scope: str | None) -> dict:
    """``config.get_value``; when HQ cannot be read, a key this host's own document sets is
    still answered from it, with the reason on stderr (bh-h1gt9d). The host document is what
    has to be read to repair the HQ binding."""
    try:
        return config.get_value(key, scope=scope)
    except Exception as exc:
        from .hq_sql_config import SqlConfigUnavailable

        if scope is not None or not isinstance(exc, SqlConfigUnavailable):
            raise
        res = config.get_value(key, scope=config.SCOPE_HOST)
        if not res["ok"]:
            raise
        typer.echo(f"⚠ showing this host's own value: {exc}", err=True)
        return res


def register(group: typer.Typer):
    """Register ``get`` on *group* (the ``config`` app) and return the handler. Both trees then
    rebind it from its catalog declaration."""
    return group.command(NAME, help=HELP)(config_get)
