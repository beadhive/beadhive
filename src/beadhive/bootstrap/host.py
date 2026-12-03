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


if __name__ == "__main__":
    # `python -P -m beadhive.bootstrap.host`: how the Rust front door runs `bh-host-daemon`
    # (ADR A12).
    # This module's own ``main``: it holds no state or classes of its own, and imports nothing
    # relatively once running, so its ``__main__`` copy is as good as the imported one.
    from beadhive.bootstrap import run_as_console_script

    run_as_console_script("bh-host-daemon", main)
