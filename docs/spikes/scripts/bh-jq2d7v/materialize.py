"""Rebuild the bh-jq2d7v Rust/WIT sources (stored as ``<name>.md`` because the native impact map
owns only ``.py``, ``.md`` and ``.json`` under docs/spikes/scripts/) as buildable projects.

    python3 materialize.py [DEST]        # default DEST: $TMPDIR/bh-jq2d7v-work

Each ``rust/**/<file>.md`` holds exactly one fenced block; it is written to ``DEST/<file>``.
Build commands are printed; keep cargo at ``-j 4`` and put ``target/`` outside the repo.
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent


def main() -> None:
    default = pathlib.Path(os.environ.get("TMPDIR", tempfile.gettempdir())) / "bh-jq2d7v-work"
    dest = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else default
    for src in sorted((HERE / "rust").rglob("*.md")):
        out = dest / src.relative_to(HERE / "rust").with_suffix("")
        out.parent.mkdir(parents=True, exist_ok=True)
        body = src.read_text().split("\n```", 1)[1].split("\n", 1)[1].rsplit("\n```", 1)[0]
        out.write_text(body + "\n")
        print(f"wrote {out}")
    target = dest / "target"
    for project in ("host-stdio", "host-wasm"):
        manifest = dest / project / "Cargo.toml"
        build = f"CARGO_TARGET_DIR={target} cargo build --release -j 4"
        print(f"build: {build} --manifest-path {manifest}")


if __name__ == "__main__":
    main()
