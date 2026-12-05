"""Installed FastMCP stdio composition root."""

from __future__ import annotations

from .. import mcp
from . import drop_shim_loop_guard


def main() -> int:
    """Compose and run the stdio server with its bounded telemetry lifecycle."""
    drop_shim_loop_guard()
    return mcp.main()


if __name__ == "__main__":
    # `python -P -m beadhive.bootstrap.mcp`: how the Rust front door runs `bh-mcp` (ADR A12).
    # This module's own ``main``: it holds no state or classes of its own, and imports nothing
    # relatively once running, so its ``__main__`` copy is as good as the imported one.
    from beadhive.bootstrap import run_as_console_script

    run_as_console_script("bh-mcp", main)
