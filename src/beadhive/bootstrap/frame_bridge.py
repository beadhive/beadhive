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
