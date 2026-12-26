"""ws — workspace beads CLI (per-repo hives + workspace hydration)."""

import os as _os
import time as _time

#: Taken before any other module of the package can load, so a source file changed after this
#: moment may not be the code this process runs (bh-kynhns).
IMPORTED_NS = _time.time_ns()
#: The folder this package was loaded from, links resolved now: an install reached through a
#: link that is switched later must not be taken for the one in memory (bh-kynhns).
PACKAGE_DIR = _os.path.realpath(_os.path.dirname(__file__))
