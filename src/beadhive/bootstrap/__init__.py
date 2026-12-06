"""Installed process composition roots.

Only these modules are named by console-script metadata.  Reusable transport behavior remains
in adapters and compatibility modules; bootstrap owns selection and process lifecycle only.

The Rust ``bh`` front door (``crates/beadhive``) runs the same roots BY MODULE, never through a
console script (ADR amendment A12): ``python -P -m beadhive`` for ``bh`` and ``python -P -m
<root>`` for the others.  :func:`run_as_console_script` makes such a run indistinguishable from
the console script's.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from typing import NoReturn

#: The Rust shim's loop guard (``crates/beadhive``): set to the shim's pid just before it execs
#: the payload, so a shim that finds its own pid there knows it exec'd itself.
SHIM_LOOP_GUARD = "BH_SHIM_EXEC_PID"

#: The path the Rust shim was started as (``crates/beadhive``, ``ARGV0_VAR``), so a module run
#: can put it back into ``sys.argv[0]``.
SHIM_ARGV0 = "BH_SHIM_ARGV0"

#: What the console-script wrapper strips from ``sys.argv[0]`` (pip's and uv's both).
_SCRIPT_SUFFIX = re.compile(r"(-script\.pyw|\.exe)?$")


def drop_shim_loop_guard() -> None:
    """Unset the shim's loop guard at payload startup (bh-dtlxfa, F2 from bh-42b8ob's review).

    Left set, it would reach every child of the payload: a payload that re-execs ``bh`` in the
    same process, or a ``bh`` started as pid N in a new pid namespace, would be refused as a
    shim that exec'd itself. Dropping it here keeps the guard to shim-to-shim hops only.
    """
    os.environ.pop(SHIM_LOOP_GUARD, None)


def run_as_console_script(name: str, entry: Callable[[], object]) -> NoReturn:
    """Run *entry* as console script *name* would, from ``python -m``.

    Two things differ between ``python -m <root>`` and the console script, and both are put
    back before *entry* starts:

    * ``sys.argv[0]``: the module's file under ``-m``; the script's path for a console script,
      which ``bh`` re-execs (``release``, ``work backup``) and whose directory it puts on a
      harness's ``PATH`` (``role``). It becomes the path the shim was started as
      (:data:`SHIM_ARGV0`, unset here so no child inherits it), else *name*.
    * ``__main__``'s ``__spec__`` and ``__package__``: set under ``-m``, ``None`` in a script.
      Click and argparse read them to print ``python -m beadhive`` as the program name.

    So *entry* runs with ``__main__.__package__`` cleared and must not import relatively at
    call time; ``python -m beadhive`` imports ``beadhive.bootstrap.cli`` by its real name.
    """
    argv0 = os.environ.pop(SHIM_ARGV0, "") or name
    if sys.argv:
        sys.argv[0] = _SCRIPT_SUFFIX.sub("", argv0)
    else:
        sys.argv.append(_SCRIPT_SUFFIX.sub("", argv0))
    main_module = sys.modules.get("__main__")
    if main_module is not None:
        main_module.__spec__ = None
        main_module.__package__ = None
    sys.exit(entry())
