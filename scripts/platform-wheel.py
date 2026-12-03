#!/usr/bin/env python3
"""Make a `beadhive` platform wheel from the pure wheel and a built Rust `bh` (bh-jvgomt.3).

ADR amendment A12: one version publishes a pure `py3-none-any` wheel (the Python `bh`) and a
platform wheel per release target that carries the Rust front door as the `bh` executable.
This script derives a platform wheel from the pure one by REPACKING it:

* every file of the pure wheel is copied byte for byte (same names, contents, timestamps and
  permissions), so the payload in each platform wheel is provably the pure wheel's;
* the binary is added as `<name>-<version>.data/scripts/bh`, which installers put in the
  environment's `bin/` (`Scripts\\` on Windows) with its execute bit;
* `bh` is dropped from `entry_points.txt` `[console_scripts]` (the other four entry points stay
  Python console scripts), `WHEEL` gets `Root-Is-Purelib: false` and the platform tag, and
  `RECORD` is rewritten with the new hashes.

Why a repack and not maturin or a hatch build hook (recorded on bh-jvgomt.3 and in ADR A12):
hatchling stays the only build backend, so the pure wheel and the sdist are exactly what they
were; nothing depends on hatchling internals; and each release runner needs only its own
`dist build` output plus the one pure wheel, never a Python build of its own.

The binary is checked against the target before it is packed: an ELF or Mach-O of the target's
architecture, on Linux a glibc requirement no newer than the tag claims, and on macOS a minimum
macOS (the Mach-O's LC_BUILD_VERSION `minos`) no newer than the tag claims. Without
`--platform-tag` the Linux tag is `manylinux_2_<N>` for the newer of the release baseline
(2.34) and what the binary needs, so a local build on a newer glibc is tagged honestly; the
macOS tag is `macosx_<N>_0` for the newer of 11.0 and the binary's minimum.

    platform-wheel.py --wheel dist/beadhive-0.43.0-py3-none-any.whl \\
        --shim target/release/bh --target x86_64-unknown-linux-gnu --out dist/
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import re
import struct
import sys
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: The glibc baseline the Linux release targets are built for (A12: manylinux, glibc 2.34).
GLIBC_BASELINE = (2, 34)

#: The console script the binary replaces.
SCRIPT = "bh"

_ELF_MACHINE = {"x86_64": 62, "aarch64": 183}
_MACHO_CPU_ARM64 = 0x0100000C
_MACHO_HEADER = 32  # mach_header_64
_LC_VERSION_MIN_MACOSX = 0x24  # {cmd, cmdsize, version, sdk}
_LC_BUILD_VERSION = 0x32  # {cmd, cmdsize, platform, minos, sdk, ntools}
_GLIBC = re.compile(rb"GLIBC_(\d+)\.(\d+)(?:\.\d+)?\x00")
_PURE_WHEEL = re.compile(r"^(?P<name>[^-]+)-(?P<version>[^-]+)-py3-none-any\.whl$")


class RepackError(Exception):
    """The inputs cannot make a correct platform wheel."""


@dataclass(frozen=True)
class Target:
    """A release target: its CPU, its OS family and the wheel platform tag's form."""

    triple: str
    arch: str
    os: str


TARGETS = {
    "x86_64-unknown-linux-gnu": Target("x86_64-unknown-linux-gnu", "x86_64", "linux"),
    "aarch64-unknown-linux-gnu": Target("aarch64-unknown-linux-gnu", "aarch64", "linux"),
    "aarch64-apple-darwin": Target("aarch64-apple-darwin", "arm64", "macos"),
}

#: Rust's minimum macOS for aarch64-apple-darwin, and so the wheel's.
MACOS_MINIMUM = (11, 0)


def glibc_needed(binary: bytes) -> tuple[int, int] | None:
    """The newest `GLIBC_x.y` symbol version the binary names, or None for none.

    A scan of the version-needs strings, not a full ELF parse: a stray match can only RAISE the
    result, so a tag computed from it is never too old.
    """
    versions = [(int(m.group(1)), int(m.group(2))) for m in _GLIBC.finditer(binary)]
    return max(versions) if versions else None


def macos_needed(binary: bytes) -> tuple[int, int] | None:
    """The minimum macOS a 64-bit little-endian Mach-O declares, or None when it declares none.

    Walks the load commands for LC_BUILD_VERSION's `minos` (what current linkers write) or the
    older LC_VERSION_MIN_MACOSX's `version`; both encode X.Y.Z as nibbles `xxxx.yy.zz`.
    """
    if len(binary) < _MACHO_HEADER:
        return None
    ncmds, sizeofcmds = struct.unpack_from("<II", binary, 16)
    offset, end = _MACHO_HEADER, min(_MACHO_HEADER + sizeofcmds, len(binary))
    for _ in range(ncmds):
        if offset + 8 > end:
            break
        cmd, size = struct.unpack_from("<II", binary, offset)
        field = {_LC_BUILD_VERSION: 12, _LC_VERSION_MIN_MACOSX: 8}.get(cmd)
        if field is not None and offset + field + 4 <= end:
            (version,) = struct.unpack_from("<I", binary, offset + field)
            return version >> 16, (version >> 8) & 0xFF
        if size < 8:
            break
        offset += size
    return None


def _macos_tag_version(needed: tuple[int, int]) -> tuple[int, int]:
    """The oldest wheel-tag macOS that covers *needed*: from macOS 11 on, installers only offer
    `macosx_<major>_0` tags, so 11.3 needs `macosx_12_0`."""
    major, minor = max(needed, MACOS_MINIMUM)
    if major >= 11 and minor:
        return major + 1, 0
    return major, minor


def check_binary(binary: bytes, target: Target) -> None:
    """Refuse a binary that is not an executable for *target*."""
    if target.os == "linux":
        if binary[:4] != b"\x7fELF" or len(binary) < 20:
            raise RepackError(f"the shim is not an ELF executable, as {target.triple} needs")
        order = "<" if binary[5] == 1 else ">"
        (machine,) = struct.unpack(f"{order}H", binary[18:20])
        if machine != _ELF_MACHINE[target.arch]:
            raise RepackError(
                f"the shim is an ELF for machine {machine}, not {target.arch} ({target.triple})"
            )
        return
    if binary[:4] != b"\xcf\xfa\xed\xfe" or len(binary) < 8:
        raise RepackError(f"the shim is not a 64-bit Mach-O executable, as {target.triple} needs")
    (cpu,) = struct.unpack("<I", binary[4:8])
    if cpu != _MACHO_CPU_ARM64:
        raise RepackError(f"the shim is a Mach-O for CPU {cpu:#x}, not arm64 ({target.triple})")


def platform_tag(binary: bytes, target: Target, explicit: str | None) -> str:
    """The wheel platform tag for *binary* on *target*: *explicit*, checked, or computed."""
    if target.os == "macos":
        needed_macos = macos_needed(binary) or MACOS_MINIMUM
        if explicit is None:
            major, minor = _macos_tag_version(needed_macos)
            return f"macosx_{major}_{minor}_{target.arch}"
        found = re.fullmatch(rf"macosx_(\d+)_(\d+)_{target.arch}", explicit)
        if found is None:
            raise RepackError(f"{explicit} is not a macOS {target.arch} platform tag")
        if needed_macos > (int(found.group(1)), int(found.group(2))):
            raise RepackError(
                f"the shim needs macOS {needed_macos[0]}.{needed_macos[1]}, newer than "
                f"{explicit} promises; set MACOSX_DEPLOYMENT_TARGET or tag it honestly"
            )
        return explicit
    needed = glibc_needed(binary) or GLIBC_BASELINE
    if explicit is None:
        major, minor = max(needed, GLIBC_BASELINE)
        return f"manylinux_{major}_{minor}_{target.arch}"
    match = re.fullmatch(rf"manylinux_(\d+)_(\d+)_{target.arch}", explicit)
    if match is None:
        raise RepackError(f"{explicit} is not a manylinux {target.arch} platform tag")
    claimed = (int(match.group(1)), int(match.group(2)))
    if needed > claimed:
        raise RepackError(
            f"the shim needs glibc {needed[0]}.{needed[1]}, newer than {explicit} promises; "
            "build it on an older glibc (a manylinux container) or tag it honestly"
        )
    return explicit


def cargo_version(cargo_toml: Path) -> str:
    """The crate version: `[workspace.package] version`, which the shim embeds."""
    data = tomllib.loads(cargo_toml.read_text(encoding="utf-8"))
    version = data.get("workspace", {}).get("package", {}).get("version")
    if not isinstance(version, str):
        raise RepackError(f"{cargo_toml} has no [workspace.package] version")
    return version


def _record_hash(data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return f"sha256={digest.decode('ascii')}"


def _without_console_script(text: str, name: str) -> str:
    """*text* (an `entry_points.txt`) without console script *name*; refuses when absent."""
    out: list[str] = []
    section = ""
    dropped = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
        elif section == "console_scripts" and stripped.partition("=")[0].strip() == name:
            dropped = True
            continue
        out.append(line)
    if not dropped:
        raise RepackError(f"the pure wheel has no `{name}` console script to replace")
    return "".join(out)


def _platform_wheel_file(text: str, tag: str) -> str:
    """*text* (a `WHEEL`) as a platform wheel's: not purelib, one platform tag."""
    lines = text.splitlines()
    tags = [line for line in lines if line.startswith("Tag:")]
    if tags != ["Tag: py3-none-any"]:
        raise RepackError(f"the pure wheel's WHEEL tags are {tags}, not exactly py3-none-any")
    out: list[str] = []
    for line in lines:
        if line.startswith("Root-Is-Purelib:"):
            out.append("Root-Is-Purelib: false")
        elif line.startswith("Tag:"):
            out.append(f"Tag: py3-none-{tag}")
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def repack(
    wheel: Path,
    shim: Path,
    target: str,
    out_dir: Path,
    *,
    platform: str | None = None,
    cargo_toml: Path | None = None,
) -> Path:
    """Write the platform wheel for *target* into *out_dir*; returns its path."""
    found = _PURE_WHEEL.match(wheel.name)
    if found is None:
        raise RepackError(f"{wheel.name} is not a pure py3-none-any wheel")
    name, version = found.group("name"), found.group("version")
    if target not in TARGETS:
        raise RepackError(f"unknown target {target}; one of {', '.join(sorted(TARGETS))}")
    crate = cargo_version(cargo_toml or ROOT / "Cargo.toml")
    if version.split("+", 1)[0] != crate:
        raise RepackError(f"the wheel is {name} {version}, the shim's crate is {crate}")
    binary = shim.read_bytes()
    spec = TARGETS[target]
    check_binary(binary, spec)
    tag = platform_tag(binary, spec, platform)

    dist_info = f"{name}-{version}.dist-info/"
    script = f"{name}-{version}.data/scripts/{SCRIPT}"
    payload: list[tuple[zipfile.ZipInfo, bytes]] = []
    metadata: list[tuple[zipfile.ZipInfo, bytes]] = []
    record_info: zipfile.ZipInfo | None = None
    with zipfile.ZipFile(wheel) as pure:
        for info in pure.infolist():
            data = pure.read(info)
            if info.filename.startswith(f"{name}-{version}.data/scripts/"):
                raise RepackError(f"the pure wheel already ships a script: {info.filename}")
            if not info.filename.startswith(dist_info):
                payload.append((info, data))
            elif info.filename == f"{dist_info}RECORD":
                record_info = info
            elif info.filename == f"{dist_info}WHEEL":
                metadata.append((info, _platform_wheel_file(data.decode(), tag).encode()))
            elif info.filename == f"{dist_info}entry_points.txt":
                metadata.append((info, _without_console_script(data.decode(), SCRIPT).encode()))
            else:
                metadata.append((info, data))
    if record_info is None:
        raise RepackError(f"{wheel.name} has no {dist_info}RECORD")
    if not any(info.filename == f"{dist_info}entry_points.txt" for info, _ in metadata):
        raise RepackError(f"the pure wheel has no `{SCRIPT}` console script to replace")

    executable = zipfile.ZipInfo(script, date_time=record_info.date_time)
    executable.compress_type = zipfile.ZIP_DEFLATED
    executable.external_attr = (0o100755 & 0xFFFF) << 16
    entries = [*payload, (executable, binary), *metadata]

    record = io.StringIO()
    writer = csv.writer(record, lineterminator="\n")
    for info, data in entries:
        writer.writerow([info.filename, _record_hash(data), len(data)])
    writer.writerow([record_info.filename, "", ""])

    out_dir.mkdir(parents=True, exist_ok=True)
    target_path = out_dir / f"{name}-{version}-py3-none-{tag}.whl"
    partial = target_path.with_name(target_path.name + ".partial")
    with zipfile.ZipFile(partial, "w") as out:
        for info, data in entries:
            out.writestr(info, data)
        out.writestr(record_info, record.getvalue().encode())
    partial.replace(target_path)
    return target_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--wheel", type=Path, required=True, help="the pure py3-none-any wheel")
    parser.add_argument("--shim", type=Path, required=True, help="the built Rust bh")
    parser.add_argument("--target", required=True, choices=sorted(TARGETS))
    parser.add_argument("--out", type=Path, required=True, help="directory for the new wheel")
    parser.add_argument("--platform-tag", help="the wheel platform tag (default: computed)")
    parser.add_argument("--cargo-toml", type=Path, help="the workspace Cargo.toml (default: repo)")
    args = parser.parse_args(argv)
    try:
        built = repack(
            args.wheel,
            args.shim,
            args.target,
            args.out,
            platform=args.platform_tag,
            cargo_toml=args.cargo_toml,
        )
    except (RepackError, OSError, zipfile.BadZipFile) as exc:
        print(f"platform-wheel: {exc}", file=sys.stderr)
        return 1
    tag = built.name.rsplit("-", 1)[-1].removesuffix(".whl")
    linux = re.fullmatch(r"manylinux_(\d+)_(\d+)_.*", tag)
    if linux and (int(linux.group(1)), int(linux.group(2))) > GLIBC_BASELINE:
        print(
            f"platform-wheel: note: tagged {tag}, newer than the release baseline "
            f"manylinux_{GLIBC_BASELINE[0]}_{GLIBC_BASELINE[1]}: this host's glibc built it",
            file=sys.stderr,
        )
    print(built)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
