"""Build the pinned rust-anything crate inside a bubblewrap fence (spike bh-y2pzwq).

The crate and its dependency sources are downloaded first, outside the fence, by
`cargo fetch --locked` into `work/cargo-home` (a download runs no third-party code). The build is
the first step that runs third-party code (dependency build scripts such as the tree-sitter
grammars' `cc` builds), so it runs fenced with the same shape as `scripts/hermetic.sh`:
read-only host root, tmpfs `/tmp` and `$HOME`, no network (`--unshare-all`), its own PID
namespace, `--die-with-parent`. Two binds are added that the repository's fence does not need:

* the pinned Rust toolchain, READ-ONLY (it lives under `$HOME`, which the tmpfs hides), and
* this spike's `work/` directory, read-write, for `CARGO_HOME`, the sources and `target/`.

Nothing else under `$HOME` is visible, so the build cannot read or change agent configuration,
SSH keys or hive state. Usage:

    python3 docs/spikes/scripts/bh-y2pzwq/build_fenced.py

Writes `work/tool/bin/rust-anything` and prints its sha256.

    python3 docs/spikes/scripts/bh-y2pzwq/build_fenced.py front-door

builds the scratch front door `app front-door --no-check` scaffolded under
`work/front-door-scratch/rust/app` (its dependencies fetched beforehand with `cargo fetch`).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = HERE / "work"
VERSION = "5.1.0"
SRC = WORK / "tool-src" / f"rust-anything-{VERSION}"
TOOLCHAIN = Path.home() / ".rustup" / "toolchains" / "1.97.1-x86_64-unknown-linux-gnu"


def _fence_args(chdir: Path) -> list[str]:
    home = str(Path.home())
    return [
        "bwrap",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        home,
        "--ro-bind",
        str(TOOLCHAIN),
        str(TOOLCHAIN),
        "--bind",
        str(WORK),
        str(WORK),
        "--unshare-all",
        "--die-with-parent",
        "--setenv",
        "HOME",
        home,
        "--setenv",
        "CARGO_HOME",
        str(WORK / "cargo-home"),
        "--setenv",
        "PATH",
        f"{TOOLCHAIN / 'bin'}:/usr/bin:/bin",
        "--setenv",
        "BH_HERMETIC_FENCE",
        "1",
        "--chdir",
        str(chdir),
    ]


def front_door() -> int:
    app = WORK / "front-door-scratch" / "rust" / "app"
    cmd = ["cargo", "build", "--release", "--offline", "-j", "4"]
    return subprocess.run([*_fence_args(app), *cmd], check=False).returncode


def main() -> int:
    if sys.argv[1:] == ["front-door"]:
        return front_door()
    if not SRC.is_dir():
        print(f"missing {SRC}; extract the verified .crate first", file=sys.stderr)
        return 2
    target = WORK / "target"
    target.mkdir(exist_ok=True)
    cmd = ["cargo", "build", "--release", "--locked", "--offline", "-j", "4"]
    args = [*_fence_args(SRC), *cmd, "--target-dir", str(target)]
    rc = subprocess.run(args, check=False).returncode
    if rc != 0:
        return rc
    built = target / "release" / "rust-anything"
    dest = WORK / "tool" / "bin" / "rust-anything"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, dest)
    os.chmod(dest, 0o755)
    print(f"{hashlib.sha256(dest.read_bytes()).hexdigest()}  {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
