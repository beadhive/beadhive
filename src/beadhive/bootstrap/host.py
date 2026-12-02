"""Installed operator-API and host-daemon composition root."""

from __future__ import annotations

import argparse

from .. import host_daemon_entrypoint
from . import drop_shim_loop_guard


def main() -> None:
    """Compose and run the one daemon-owned HTTP/MCP listener."""
    drop_shim_loop_guard()
    argparse.ArgumentParser(description="Run the Beadhive host daemon").parse_args()
    host_daemon_entrypoint.main()
