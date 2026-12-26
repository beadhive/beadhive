"""Keep the garbage collector off while the ``bh`` command line loads (bh-f5v5o4).

Importing the command tree allocates many objects that live as long as the process, so the
collector walks them again and again for nothing. The console entry point pauses it, and
:func:`resume`, called just before the command runs, freezes what was built and switches it on
again. Only that entry point pauses: a service, a test or an importer keeps the collector as it
is, and :func:`resume` does nothing for them. ``BH_STARTUP_GC=off`` keeps it on throughout.

A frozen object is never collected, not even at exit: an unclosed file that a module global holds
loses its buffer. That is where the time is saved (unfreezing at exit gave nearly all of it back),
so the freeze stays through exit while only bh's own code is loaded; a plugin from outside bh is
unfrozen again at exit (``beadhive_plugins.outside_code``).
"""

from __future__ import annotations

import gc
import os

ENV = "BH_STARTUP_GC"
_paused = False


def pause() -> None:
    """Switch the collector off until :func:`resume`, unless it is off already or opted out."""
    global _paused
    if os.environ.get(ENV, "").strip().lower() in ("0", "off", "false", "no"):
        return
    if gc.isenabled():
        _paused = True
        gc.disable()


def cancel() -> None:
    """Undo :func:`pause` for a process that will run as a service: nothing is set aside."""
    global _paused
    if _paused:
        _paused = False
        gc.enable()


def resume() -> None:
    """Undo :func:`pause`: set what loading built aside, then collect again. Safe to call twice."""
    global _paused
    if _paused:
        _paused = False
        gc.freeze()
        gc.enable()
