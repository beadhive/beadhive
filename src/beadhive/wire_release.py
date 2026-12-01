"""The wire release this payload implements, readable without importing the CLI (bh-5mopq5).

``docs/schemas/wire`` is outside the wheel, so an installed payload could not say which wire
release its operation catalog was published as. The wheel build (``scripts/hatch_build.py``)
therefore stamps ``beadhive/wire_release.json`` from ``latest`` in
``docs/schemas/wire/index.json`` as it stands at build time. The Rust shim's version check reads
this as an independent value from the package version (ADR Decision 6, "Gap M1 must close").

Machine-readable path, stable for the shim::

    python -m beadhive.wire_release        # one JSON object on stdout

    {"format_version": 1, "wire_release": "2.38.0", "deprecated": false,
     "index_sha256": "<hex digest of index.json at build time>"}

The same object is the file ``beadhive/wire_release.json`` inside the installed package, which a
caller may read directly (no Python start-up). This module is stdlib-only and imports nothing
else from ``beadhive``, so it adds nothing to ``bh --version`` (which never imports it) and is
cheap to run. In a source checkout, where no stamped file exists, the record is derived from the
checkout's ``index.json``.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

FORMAT_VERSION = 1
STAMP_NAME = "wire_release.json"
INDEX_RELATIVE = Path("docs") / "schemas" / "wire" / "index.json"


def record_from_index(index_path: Path) -> dict[str, object]:
    """The wire-release record for the ``index.json`` at *index_path*."""
    raw = index_path.read_bytes()
    index = json.loads(raw)
    latest = index["latest"]
    entry = next((r for r in index["releases"] if r["version"] == latest), None)
    if entry is None:
        raise ValueError(f"{index_path}: latest {latest!r} has no entry in releases")
    return {
        "format_version": FORMAT_VERSION,
        "wire_release": latest,
        "deprecated": bool(entry.get("deprecated", False)),
        "index_sha256": hashlib.sha256(raw).hexdigest(),
    }


def record() -> dict[str, object]:
    """The record for this install: the stamped file, else the source checkout's index."""
    here = Path(__file__).resolve().parent
    stamp = here / STAMP_NAME
    if stamp.is_file():
        return json.loads(stamp.read_text(encoding="utf-8"))
    return record_from_index(here.parents[1] / INDEX_RELATIVE)


def main() -> int:
    json.dump(record(), sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
