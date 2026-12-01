"""Rebuilds the bh-jq2kyn dry-run tree under a target checkout (bh-jq2kyn spike).

Usage: python3 materialize_dryrun.py <dest-checkout>   # a checkout of a THROWAWAY branch

It writes, at their real paths: the root Cargo.toml, dist-workspace.toml,
crates/bhshim/{Cargo.toml,build.rs,src/main.rs} and .github/workflows/spike-shim-dry-run.yml.
The crate sources come from the bh-1avl8r prototype (docs/spikes/scripts/bh-1avl8r/shim/*.md) with
the three edits the release dry run needed, applied textually below. Never run this on a branch
that can merge to main: it creates a root Cargo.toml and a .github/ workflow.
"""

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
PROTO = HERE.parent / "bh-1avl8r" / "shim"


def fenced(path: pathlib.Path) -> str:
    return path.read_text().split("\n```", 1)[1].split("\n", 1)[1].rsplit("\n```", 1)[0] + "\n"


def put(dest: pathlib.Path, rel: str, text: str) -> None:
    out = dest / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)


def main() -> None:
    dest = pathlib.Path(sys.argv[1]).resolve()
    for name, rel in [
        ("spike-shim-dry-run.yml.md", ".github/workflows/spike-shim-dry-run.yml"),
        ("dist-workspace.toml.md", "dist-workspace.toml"),
        ("workspace-Cargo.toml.md", "Cargo.toml"),
        ("bhshim-Cargo.toml.md", "crates/bhshim/Cargo.toml"),
    ]:
        put(dest, rel, fenced(HERE / name))
    build = fenced(PROTO / "build.rs.md")
    # The wire index is two levels up from crates/bhshim, not four.
    old_index = '"../../../../schemas/wire/index.json"'
    build = build.replace(old_index, '"../../docs/schemas/wire/index.json"')
    put(dest, "crates/bhshim/build.rs", build)
    main_rs = fenced(PROTO / "src" / "main.rs.md")
    old = "        let from_tty = unsafe { (*info).si_code } == libc::SI_KERNEL;\n"
    new = (
        "        let code = unsafe { (*info).si_code };\n"
        '        #[cfg(target_os = "linux")]\n'
        "        let from_tty = code == libc::SI_KERNEL;\n"
        '        #[cfg(not(target_os = "linux"))]\n'
        "        let from_tty = code != 0x10001; // SI_USER on Darwin; libc omits it there\n"
    )
    if old not in main_rs:
        raise SystemExit("prototype main.rs changed: the SI_KERNEL line is gone")
    put(dest, "crates/bhshim/src/main.rs", main_rs.replace(old, new))
    print(f"materialised the dry-run tree in {dest}")


main()
