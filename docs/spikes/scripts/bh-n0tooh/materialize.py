"""Extract the bh-n0tooh prototype sources into a buildable tree (bh-n0tooh spike).

The native impact map owns only ``.py``, ``.md`` and ``.json``, so the Rust sources, Cargo
manifests and YAML fixtures are stored as ``<name>.md`` files holding one fenced block each.
This writes ``<dest>/<relative path without .md>`` for every such file under ``yamlrt/``,
``judge/``, ``schemacheck/``, ``beadsgen/`` and ``fixtures/``, and copies the checked-in Beads
OpenAPI spec next to ``beadsgen/`` (progenitor reads it at compile time). Nothing is built
here. Pick a DEST outside the repo and off tmpfs (the four crates' ``target/`` reached 3 GiB),
build each crate with ``cargo build --release -j 4`` and delete ``target/`` afterwards.

    python3 materialize.py DEST
"""

from __future__ import annotations

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
TREES = ("yamlrt", "judge", "schemacheck", "beadsgen", "fixtures")
REPO = HERE.parents[3]
BEADS_SPEC = REPO / "packages/beadhive-beads-client/spec/openapi.v0.yaml"


def fenced(text: str) -> str:
    """The body of the first fenced block in ``text``."""
    body = text.split("\n```", 1)[1].split("\n", 1)[1]
    return body.rsplit("\n```", 1)[0] + "\n"


def materialize(dest: pathlib.Path) -> list[pathlib.Path]:
    written = []
    for tree in TREES:
        for src in sorted((HERE / tree).rglob("*.md")):
            out = dest / src.relative_to(HERE).with_suffix("")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(fenced(src.read_text()))
            written.append(out)
    spec = dest / "beadsgen" / BEADS_SPEC.name
    spec.write_bytes(BEADS_SPEC.read_bytes())
    written.append(spec)
    return written


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: materialize.py DEST")
    for path in materialize(pathlib.Path(sys.argv[1])):
        print(path)
