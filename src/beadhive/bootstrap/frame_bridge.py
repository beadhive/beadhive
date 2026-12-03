"""Installed Beadhive Frame Bridge composition root."""

from __future__ import annotations

import argparse

from .. import frame_bridge_runtime
from . import drop_shim_loop_guard


def main() -> None:
    """Compose and run the loopback Frame Bridge for one sealed DEV network profile."""
    drop_shim_loop_guard()
    argparse.ArgumentParser(description="Run the Beadhive Frame Bridge").parse_args()
    frame_bridge_runtime.main()


if __name__ == "__main__":
    # `python -P -m beadhive.bootstrap.frame_bridge`: how the Rust front door runs
    # `beadhive-frame-bridge` (ADR A12).
    # This module's own ``main``: it holds no state or classes of its own, and imports nothing
    # relatively once running, so its ``__main__`` copy is as good as the imported one.
    from beadhive.bootstrap import run_as_console_script

    run_as_console_script("beadhive-frame-bridge", main)
