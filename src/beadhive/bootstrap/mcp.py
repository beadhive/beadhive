"""Installed FastMCP stdio composition root."""

from __future__ import annotations

from .. import mcp
from . import drop_shim_loop_guard


def main() -> int:
    """Compose and run the stdio server with its bounded telemetry lifecycle."""
    drop_shim_loop_guard()
    return mcp.main()
