"""Note that code from outside bh's own distributions is about to enter the process (bh-f5v5o4).

``bh`` freezes what loading built (``beadhive.kernel.startup_gc``), so interpreter shutdown does
not finalize those objects: an unclosed file that a module global holds loses its buffer. bh's
own code was audited for that and third-party code cannot be, so whoever imports a module named
by a plugin registry calls :func:`note_import` first. For an outside module the objects are
unfrozen again at exit, whether it is loaded while ``bh`` loads or late, inside a command.
"""

from __future__ import annotations

import atexit
import gc

__all__ = ["OWN", "note_import"]

#: The top-level modules of bh's own distributions.
OWN = frozenset(
    {
        "bd_api_v0_client",
        "beadhive",
        "beadhive_backfill",
        "beadhive_bd_cli",
        "beadhive_beadlog_xtdb",
        "beadhive_beads_client",
        "beadhive_core",
        "beadhive_gascity",
        "beadhive_hq_storage",
        "beadhive_hq_storage_dolt",
        "beadhive_plugin_sdk",
        "beadhive_plugins",
        "beadhive_tracker_github",
        "beadhive_validation_broker",
        "beadhive_worktrees",
        "beadlog",
        "beadlog_sources",
        "beadlog_xtdb",
    }
)

_noted = False


def note_import(target: str) -> None:
    """``target`` (``module`` or ``module:attribute``; empty when unknown) is about to be
    imported. Unless it is bh's own, unfreeze at exit."""
    global _noted
    if not _noted and target.partition(":")[0].strip().partition(".")[0] not in OWN:
        _noted = True
        atexit.register(gc.unfreeze)
