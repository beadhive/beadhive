"""Installed CLI composition root."""

from __future__ import annotations

from . import drop_shim_loop_guard


def main() -> None:
    """Enter the CLI through its import-lazy process boundary."""
    drop_shim_loop_guard()
    from ..cli_entrypoint import main as cli_main

    cli_main()
