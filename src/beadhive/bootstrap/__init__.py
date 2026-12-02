"""Installed process composition roots.

Only these modules are named by console-script metadata.  Reusable transport behavior remains
in adapters and compatibility modules; bootstrap owns selection and process lifecycle only.
"""

from __future__ import annotations

import os

#: The Rust shim's loop guard (``crates/beadhive``): set to the shim's pid just before it execs
#: the payload, so a shim that finds its own pid there knows it exec'd itself.
SHIM_LOOP_GUARD = "BH_SHIM_EXEC_PID"


def drop_shim_loop_guard() -> None:
    """Unset the shim's loop guard at payload startup (bh-dtlxfa, F2 from bh-42b8ob's review).

    Left set, it would reach every child of the payload: a payload that re-execs ``bh`` in the
    same process, or a ``bh`` started as pid N in a new pid namespace, would be refused as a
    shim that exec'd itself. Dropping it here keeps the guard to shim-to-shim hops only.
    """
    os.environ.pop(SHIM_LOOP_GUARD, None)
