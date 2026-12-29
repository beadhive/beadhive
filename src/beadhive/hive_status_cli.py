"""The ``bh hive status`` command: one handler and one registration for both command trees
(bh-jll5jw).

The full command tree (:mod:`beadhive.cli`) and the import-lazy fast path
(:mod:`beadhive.cli_fastpath`) both register the command through :func:`register`. Keep this
module's imports light: it is on the fast path.
"""

from __future__ import annotations

import json

import typer

NAME = "status"

HELP = (
    "fleet health: prefix collisions, required-org violations, unregistered candidates, "
    "and the registered-hive table (--hive narrows to one hive)."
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


def register(group: typer.Typer):
    """Register ``status`` on *group* (the ``hive`` app) and return the handler. Both trees then
    rebind it from its catalog declaration."""
    return group.command(NAME, help=HELP)(hive_status)
