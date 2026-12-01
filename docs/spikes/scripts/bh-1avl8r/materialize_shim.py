"""Copies the shim sources (stored as .md because the impact map owns only .py/.md/.json)
into work/shim/ as a buildable cargo project and prints the build commands (bh-1avl8r)."""

import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[3]
DEST = HERE / "work" / "shim"
INDEX = json.dumps(str(REPO / "docs/schemas/wire/index.json"))

for src in (HERE / "shim").rglob("*.md"):
    out = DEST / src.relative_to(HERE / "shim").with_suffix("")
    out.parent.mkdir(parents=True, exist_ok=True)
    text = src.read_text().split("\n```", 1)[1].split("\n", 1)[1].rsplit("\n```", 1)[0] + "\n"
    if out.name == "build.rs":
        text = text.replace(
            'root.join("../../../../schemas/wire/index.json")', f"PathBuf::from({INDEX})"
        )
    out.write_text(text)
build = f"CARGO_TARGET_DIR={HERE}/target/shim cargo build --release -j 2"
print(f"materialised {DEST}")
print(f"online : {build} --manifest-path {DEST}/Cargo.toml")
print("offline: the same with BHSHIM_BUNDLE=<work/offline-bundle.tar.gz from make_bundle.py>")
print("other payload version: BHSHIM_PKG_VERSION=0.42.4")
