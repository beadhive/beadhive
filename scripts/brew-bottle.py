#!/usr/bin/env python3
"""Repack a standalone `bh` dist archive into a Homebrew bottle (bh-3tjsnq; ADR A6, A12).

ADR amendment A6 replaces the tap's from-source virtualenv formula with real bottles, and A12
says what they carry: the STANDALONE shim, which installs its payload on first run with a uv at
or above 0.12.1 (the formula declares `depends_on "uv"`). The bh-jq2kyn dry run poured a bottle
made by `brew install --build-bottle` + `brew bottle` from the cargo-dist archive. This script
writes the same keg straight from the archive, with no Homebrew and no per-macOS runner, so one
Linux job can bottle every target in seconds:

    brew-bottle.py bottle --archive beadhive-x86_64-unknown-linux-gnu.tar.xz \\
        --target x86_64-unknown-linux-gnu --version 0.43.0 --out bottles/
    release=https://github.com/beadhive/beadhive/releases/download/v0.43.0
    brew-bottle.py manifest --root-url "$release" --asset-url-base "$release" \\
        --checksums sha256.sum bottles/*.bottle.json > formula-data.json

`bottle` writes `beadhive-<version>.<tag>.bottle.tar.gz` (the single-dash name `brew install`
requests from a plain `root_url`) and a `.bottle.json` beside it. `manifest` joins the three
targets' JSON, and the release's checksum list (which must list each archive with the hash the
bottle was made from), into the formula data the tap's bump renders (`--bottle-block` prints the
formula's `bottle do` block instead). The formula's own `url` is that checksum list: Homebrew
allows a per-platform URL only as a resource, so each archive is the `shim` resource of its
platform.

The keg is exactly what the formula's own `install` makes from the same archive (its `shim`
resource), so a pour and an install without a bottle cannot differ:

* `bin/bh`, and `bin/<name> -> bh` for the shim's other multicall names (`ENTRIES` in
  crates/beadhive/src/lib.rs: the name it is invoked as picks the payload module it runs), so
  every console script the old virtualenv formula installed is still on PATH;
* the archive's metafiles (LICENSE, README.md, CHANGELOG.md) at the keg root, as Homebrew
  installs them;
* `bin/bh` mode 0555, as Homebrew's cleaner leaves it;
* an `INSTALL_RECEIPT.json` like `brew bottle`'s: built as a bottle, nothing to relocate.

**Bottle tags.** `x86_64_linux` and `arm64_linux`, and one macOS tag, `arm64_sonoma`. Homebrew
pours a macOS bottle on its own release and every later one (it falls back to the newest older
tag of the same architecture), so a single tag covers Sonoma onward; the binary itself runs on
macOS 11 (Rust's floor, `MACOSX_DEPLOYMENT_TARGET`). Sonoma is the oldest arm64 tag homebrew-core
still bottles and one below the oldest macOS Homebrew supports (15 in Homebrew 7.0); Big Sur, the
binary's real floor, is scheduled for removal from Homebrew (September 2027), which would strand
a `arm64_big_sur` bottle. Intel macOS has no bottle and no install (A2, bh-wtk4pb).

**Cellar** is `:any_skip_relocation`: the binary names no Homebrew prefix (checked here), so
Homebrew pours it anywhere without patching. On Linux that needs a receipt from Homebrew 5.1.15
or later, so the receipt names the version this layout was verified against.

Every archive is untrusted input: one top directory `beadhive-<target>/`, regular files only,
the expected names only, and a binary for the target's architecture.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import struct
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path

#: The tap formula the bottles are for (`brew install beadhive/tap/beadhive`).
FORMULA = "beadhive"

#: The executable in the archive and the keg.
BINARY = "bh"

#: The shim's other multicall names, each a `bin/` link to `bh` (crates/beadhive/src/lib.rs
#: `ENTRIES`; tests/test_brew_bottle.py holds the two together, and both to pyproject's
#: `[project.scripts]`).
LINKS = ("bh-mcp", "bh-host-daemon", "beadlog", "beadhive-frame-bridge")

#: The archive's files Homebrew installs at the keg root (its `Metafiles.copy?`).
METAFILES = ("CHANGELOG.md", "LICENSE", "README.md")

#: `:any_skip_relocation`: pour anywhere, rewrite nothing.
CELLAR = "any_skip_relocation"

#: The Homebrew version the receipt claims. Linux pours `:any_skip_relocation` without
#: relocating only for receipts from 5.1.15 or later; 7.0.18 is the one this was proved on.
RECEIPT_HOMEBREW_VERSION = "7.0.18"

#: Strings a relocatable keg must not contain: Homebrew's prefixes and its placeholders.
_HOMEBREW_MARKERS = (
    b"/opt/homebrew",
    b"/home/linuxbrew/.linuxbrew",
    b"/usr/local/Cellar",
    b"/usr/local/Homebrew",
    b"@@HOMEBREW_",
)

_ELF_MACHINE = {"x86_64": 62, "aarch64": 183}
_MACHO_CPU_ARM64 = 0x0100000C
_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:[-.+][0-9A-Za-z.+-]+)?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
#: A URL the formula can quote as is: no quotes, backslashes, spaces or `#{`.
_URL = re.compile(r"^(?:https|file)://[A-Za-z0-9._~:/?&=%+@-]+$")


class BottleError(Exception):
    """The inputs cannot make a correct bottle, or the bottles a correct manifest."""


@dataclass(frozen=True)
class Target:
    """A release target and the Homebrew bottle tag its archive is poured under."""

    triple: str
    tag: str
    os: str
    arch: str


#: In the order a `bottle do` block lists them: macOS first, as `brew bottle --merge` writes.
TARGETS = {
    "aarch64-apple-darwin": Target("aarch64-apple-darwin", "arm64_sonoma", "macos", "arm64"),
    "aarch64-unknown-linux-gnu": Target(
        "aarch64-unknown-linux-gnu", "arm64_linux", "linux", "aarch64"
    ),
    "x86_64-unknown-linux-gnu": Target(
        "x86_64-unknown-linux-gnu", "x86_64_linux", "linux", "x86_64"
    ),
}


@dataclass(frozen=True)
class Archive:
    """What a dist archive holds that the keg takes: the binary, metafiles, a timestamp."""

    binary: bytes
    metafiles: dict[str, bytes]
    mtime: int
    sha256: str


def check_binary(binary: bytes, target: Target) -> None:
    """Refuse a binary that is not an executable for *target*, or that names a Homebrew path."""
    if target.os == "linux":
        if binary[:4] != b"\x7fELF" or len(binary) < 20:
            raise BottleError(f"bh is not an ELF executable, as {target.triple} needs")
        order = "<" if binary[5] == 1 else ">"
        (machine,) = struct.unpack(f"{order}H", binary[18:20])
        if machine != _ELF_MACHINE[target.arch]:
            raise BottleError(f"bh is an ELF for machine {machine}, not {target.arch}")
    else:
        if binary[:4] != b"\xcf\xfa\xed\xfe" or len(binary) < 8:
            raise BottleError(f"bh is not a 64-bit Mach-O executable, as {target.triple} needs")
        (cpu,) = struct.unpack("<I", binary[4:8])
        if cpu != _MACHO_CPU_ARM64:
            raise BottleError(f"bh is a Mach-O for CPU {cpu:#x}, not arm64")
    for marker in _HOMEBREW_MARKERS:
        if marker in binary:
            raise BottleError(
                f"bh contains {marker.decode()!r}: a {CELLAR} bottle must name no Homebrew path"
            )


def read_archive(path: Path, target: Target) -> Archive:
    """Read *path*, a `beadhive-<target>.tar.xz` dist archive, refusing anything unexpected."""
    expected_name = f"{FORMULA}-{target.triple}.tar.xz"
    if path.name != expected_name:
        raise BottleError(f"{path.name} is not {expected_name}")
    raw = path.read_bytes()
    top = f"{FORMULA}-{target.triple}"
    files: dict[str, tuple[bytes, int]] = {}
    newest = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:xz") as tar:
        for member in tar.getmembers():
            name = member.name.rstrip("/")
            if name == top and member.isdir():
                newest = max(newest, int(member.mtime))
                continue
            head, _, base = name.partition("/")
            if head != top or not base or "/" in base:
                raise BottleError(f"unexpected archive entry {member.name!r}; want {top}/<file>")
            if not member.isfile():
                raise BottleError(f"archive entry {member.name!r} is not a regular file")
            if base not in (BINARY, *METAFILES):
                raise BottleError(f"unexpected file {base!r} in {path.name}")
            extracted = tar.extractfile(member)
            assert extracted is not None  # a regular file always extracts
            files[base] = (extracted.read(), member.mode)
            newest = max(newest, int(member.mtime))
    if BINARY not in files:
        raise BottleError(f"{path.name} has no {top}/{BINARY}")
    binary, mode = files.pop(BINARY)
    if not mode & 0o100:
        raise BottleError(f"{top}/{BINARY} is not executable")
    check_binary(binary, target)
    return Archive(
        binary=binary,
        metafiles={name: data for name, (data, _) in files.items()},
        mtime=newest,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def receipt(version: str, target: Target, mtime: int) -> bytes:
    """The keg's INSTALL_RECEIPT.json: a bottle with nothing to relocate."""
    tab = {
        "homebrew_version": RECEIPT_HOMEBREW_VERSION,
        "used_options": [],
        "unused_options": [],
        "built_as_bottle": True,
        "poured_from_bottle": False,
        "installed_as_dependency": False,
        "installed_on_request": False,
        "changed_files": [],
        "time": None,
        "source_modified_time": mtime,
        "runtime_dependencies": [],
        "arch": "x86_64" if target.arch == "x86_64" else "arm64",
        "source": {"spec": "stable", "versions": {"stable": version, "version_scheme": 0}},
    }
    return (json.dumps(tab, indent=2, sort_keys=True) + "\n").encode()


def bottle_filename(version: str, tag: str) -> str:
    """The file name `brew install` requests from a plain (not GitHub Packages) `root_url`."""
    return f"{FORMULA}-{version}.{tag}.bottle.tar.gz"


def keg_tar(archive: Archive, version: str, target: Target) -> bytes:
    """The bottle: `beadhive/<version>/...` as a reproducible gzipped PAX tar."""
    keg = f"{FORMULA}/{version}"
    entries: list[tuple[str, str, bytes | str, int]] = [
        (keg, "dir", b"", 0o755),
        (f"{keg}/bin", "dir", b"", 0o755),
        # 0555, as Homebrew's cleaner leaves an installed executable (and so a `brew bottle` keg).
        (f"{keg}/bin/{BINARY}", "file", archive.binary, 0o555),
        (f"{keg}/INSTALL_RECEIPT.json", "file", receipt(version, target, archive.mtime), 0o644),
    ]
    entries += [(f"{keg}/bin/{link}", "link", BINARY, 0o755) for link in LINKS]
    entries += [(f"{keg}/{name}", "file", data, 0o644) for name, data in archive.metafiles.items()]

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, kind, content, mode in sorted(entries, key=lambda e: e[0]):
            info = tarfile.TarInfo(name)
            info.mtime = archive.mtime
            info.mode = mode
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = str(content)
                tar.addfile(info)
            else:
                assert isinstance(content, bytes)
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
    packed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=packed, mtime=0, compresslevel=9) as gz:
        gz.write(raw.getvalue())
    return packed.getvalue()


def bottle(archive_path: Path, target_triple: str, version: str, out_dir: Path) -> Path:
    """Write *archive_path*'s bottle and its `.bottle.json` into *out_dir*; returns the JSON."""
    if target_triple not in TARGETS:
        raise BottleError(f"unknown target {target_triple}; one of {', '.join(sorted(TARGETS))}")
    if not _VERSION.match(version):
        raise BottleError(f"{version!r} is not a release version")
    target = TARGETS[target_triple]
    archive = read_archive(archive_path, target)
    data = keg_tar(archive, version, target)

    out_dir.mkdir(parents=True, exist_ok=True)
    name = bottle_filename(version, target.tag)
    path = out_dir / name
    partial = path.with_name(name + ".partial")
    partial.write_bytes(data)
    partial.replace(path)
    described = {
        "formula": FORMULA,
        "version": version,
        "target": target.triple,
        "tag": target.tag,
        "cellar": CELLAR,
        "filename": name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "archive": archive_path.name,
        "archive_sha256": archive.sha256,
    }
    json_path = out_dir / f"{FORMULA}-{version}.{target.tag}.bottle.json"
    json_path.write_text(json.dumps(described, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return json_path


def listed_checksums(text: str) -> dict[str, str]:
    """A `sha256sum` list (`<hex>  <name>` or `<hex> *<name>`) as name -> hash."""
    listed: dict[str, str] = {}
    for line in text.splitlines():
        found = re.fullmatch(r"([0-9a-f]{64}) [ *](\S+)", line.strip())
        if found is None:
            if line.strip():
                raise BottleError(f"not a checksum line: {line!r}")
            continue
        listed[found.group(2)] = found.group(1)
    return listed


def manifest(
    bottle_jsons: list[Path], root_url: str, asset_url_base: str, checksums: Path
) -> dict[str, object]:
    """The formula data for one release: every target's bottle and archive, checked whole."""
    described = [json.loads(p.read_text(encoding="utf-8")) for p in bottle_jsons]
    versions = {d.get("version") for d in described}
    if len(versions) != 1:
        raise BottleError(f"the bottles are for different versions: {sorted(map(str, versions))}")
    (version,) = versions
    if not _VERSION.match(str(version)):
        raise BottleError(f"{version!r} is not a release version")
    by_target: dict[str, dict[str, str]] = {}
    for d in described:
        target = TARGETS.get(str(d.get("target")))
        if target is None or d.get("tag") != target.tag:
            raise BottleError(
                f"bottle {d.get('filename')} has target/tag {d.get('target')}/{d.get('tag')}"
            )
        if d.get("formula") != FORMULA or d.get("cellar") != CELLAR:
            raise BottleError(f"bottle {d.get('filename')} is not a {FORMULA} {CELLAR} bottle")
        for key in ("sha256", "archive_sha256"):
            if not _SHA256.match(str(d.get(key))):
                raise BottleError(f"bottle {d.get('filename')} has no valid {key}")
        if target.triple in by_target:
            raise BottleError(f"two bottles for {target.triple}")
        by_target[target.triple] = d
    missing = sorted(set(TARGETS) - set(by_target))
    if missing:
        raise BottleError(f"no bottle for {', '.join(missing)}: a release bottles every target")
    for url in (root_url, asset_url_base):
        if not _URL.match(url):
            raise BottleError(
                f"{url!r} is not a plain https:// (or, for a local proof, file://) URL"
            )
    checksums_raw = checksums.read_bytes()
    listed = listed_checksums(checksums_raw.decode("utf-8"))
    for triple, d in by_target.items():
        name = f"{FORMULA}-{triple}.tar.xz"
        if listed.get(name) != d["archive_sha256"]:
            raise BottleError(
                f"{checksums.name} lists {name} as {listed.get(name)}, but its bottle was made "
                f"from {d['archive_sha256']}"
            )
    base = asset_url_base.rstrip("/")
    return {
        "formula": FORMULA,
        "version": version,
        "root_url": root_url.rstrip("/"),
        "cellar": CELLAR,
        "bottles": {t.tag: by_target[t.triple]["sha256"] for t in TARGETS.values()},
        "checksums": {
            "url": f"{base}/sha256.sum",
            "sha256": hashlib.sha256(checksums_raw).hexdigest(),
        },
        "archives": {
            t.triple: {
                "url": f"{base}/{FORMULA}-{t.triple}.tar.xz",
                "sha256": by_target[t.triple]["archive_sha256"],
            }
            for t in TARGETS.values()
        },
    }


def bottle_block(data: dict[str, object]) -> str:
    """The formula's `bottle do` block for *data* (a `manifest`)."""
    bottles = data["bottles"]
    assert isinstance(bottles, dict)
    width = max(len(tag) for tag in bottles) + 1
    lines = ["  bottle do", f'    root_url "{data["root_url"]}"']
    for tag, sha in bottles.items():
        lines.append(f'    sha256 cellar: :{data["cellar"]}, {f"{tag}:":<{width}} "{sha}"')
    lines.append("  end")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("bottle", help="repack one dist archive into a bottle")
    make.add_argument("--archive", type=Path, required=True, help="beadhive-<target>.tar.xz")
    make.add_argument("--target", required=True, choices=sorted(TARGETS))
    make.add_argument("--version", required=True, help="the release version (no leading v)")
    make.add_argument("--out", type=Path, required=True, help="directory for the bottle")
    joined = sub.add_parser("manifest", help="join every target's bottle JSON into formula data")
    joined.add_argument("bottles", type=Path, nargs="+", help="the .bottle.json files")
    joined.add_argument("--root-url", required=True, help="where the bottles are downloaded from")
    joined.add_argument(
        "--asset-url-base",
        required=True,
        help="where beadhive-<target>.tar.xz and sha256.sum are downloaded from",
    )
    joined.add_argument("--checksums", type=Path, required=True, help="the release's sha256.sum")
    joined.add_argument("--bottle-block", action="store_true", help="print the `bottle do` block")
    args = parser.parse_args(argv)
    try:
        if args.command == "bottle":
            print(bottle(args.archive, args.target, args.version, args.out))
            return 0
        data = manifest(args.bottles, args.root_url, args.asset_url_base, args.checksums)
    except (
        BottleError,
        OSError,
        UnicodeDecodeError,
        tarfile.TarError,
        json.JSONDecodeError,
        KeyError,
    ) as exc:
        print(f"brew-bottle: {exc}", file=sys.stderr)
        return 1
    if args.bottle_block:
        sys.stdout.write(bottle_block(data))
    else:
        print(json.dumps(data, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
