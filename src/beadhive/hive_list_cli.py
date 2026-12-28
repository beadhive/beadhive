"""The ``bh hive list`` command: one handler and one registration for both command trees
(bh-d7nh7b).

The full command tree (:mod:`beadhive.cli`) and the import-lazy ``hive list`` fast path
(:mod:`beadhive.cli_fastpath`) both register the command through :func:`register`. Keep this
module's imports light: it is on the fast path.
"""

from __future__ import annotations

import typer

from .config_consumer_ports import daemon_settings as config

NAME = "list"

HELP = "list registered hives; --available lists discoverable repos not yet registered."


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


def register(group: typer.Typer):
    """Register ``list`` on *group* (the ``hive`` app) and return the handler. Both trees then
    rebind it from its catalog declaration."""
    return group.command(NAME, help=HELP)(hive_list)
