"""Optional Gas City runtime for `bh work loop` (`work.runtime: gascity`, bh-1kvun).

`bh` loads it by name through the `beadhive.runtimes` entry point; nothing in core bh imports it.
See README.md for how to enable it, what was tested and what was not.
"""

from __future__ import annotations

__all__ = ["DISTRIBUTION", "RUNTIME_NAME"]

DISTRIBUTION = "beadhive-gascity"
RUNTIME_NAME = "gascity"
