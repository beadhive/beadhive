"""ws — workspace beads CLI (per-repo hives + workspace hydration)."""

import time as _time

#: Taken before any other module of the package can load, so a source file changed after this
#: moment may not be the code this process runs (bh-kynhns).
IMPORTED_NS = _time.time_ns()
