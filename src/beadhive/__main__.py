"""``python -m beadhive`` is the ``bh`` command: how the Rust front door runs it (ADR A12).

The Rust ``bh`` never executes a ``bh`` console script; it runs ``<python> -P -m beadhive``,
which lands here and enters the console script's own composition root.
"""

from __future__ import annotations

if __name__ == "__main__":
    from beadhive.bootstrap import run_as_console_script
    from beadhive.bootstrap.cli import main as console_script_main

    run_as_console_script("bh", console_script_main)
