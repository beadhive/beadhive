"""scripts/platform-wheel.py: a platform wheel is the pure wheel plus the Rust `bh` (bh-jvgomt.3).

Synthetic inputs (a tiny pure wheel, a fake ELF / Mach-O header), so the repack's contract is
pinned without building anything: every pure-wheel file is carried byte for byte, the binary
becomes `<dist>.data/scripts/bh` with its execute bit, `bh` leaves the console scripts while the
others stay, WHEEL and RECORD are a valid platform wheel's, and a binary that does not fit the
target is refused. The real build and install are `just wheels` / `just wheels-smoke`.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import importlib.util
import io
import struct
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "platform-wheel.py"
_spec = importlib.util.spec_from_file_location("platform_wheel", SCRIPT)
assert _spec is not None and _spec.loader is not None
pw = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = pw  # dataclasses resolve the module by name while it executes
_spec.loader.exec_module(pw)

DIST = "beadhive-0.43.0.dist-info"
ENTRY_POINTS = """[console_scripts]
beadlog = beadlog_sources.cli:main
bh = beadhive.bootstrap.cli:main
bh-mcp = beadhive.bootstrap.mcp:main

[beadlog.readers]
bh = beadlog_sources.docs_reader:DocsReader
"""


def _elf(machine: int, *glibc: str) -> bytes:
    header = b"\x7fELF\x02\x01\x01" + b"\x00" * 11 + struct.pack("<H", machine)
    return header + b"\x00" * 64 + b"".join(f"GLIBC_{v}".encode() + b"\x00" for v in glibc)


def _macho(cpu: int) -> bytes:
    return b"\xcf\xfa\xed\xfe" + struct.pack("<I", cpu) + b"\x00" * 64


def _macho_min(major: int, minor: int, *, build_version: bool = True) -> bytes:
    """An arm64 Mach-O whose one load command declares minimum macOS `major.minor`."""
    version = (major << 16) | (minor << 8)
    if build_version:  # LC_BUILD_VERSION {cmd, cmdsize, platform=macOS, minos, sdk, ntools}
        command = struct.pack("<IIIIII", 0x32, 24, 1, version, version, 0)
    else:  # LC_VERSION_MIN_MACOSX {cmd, cmdsize, version, sdk}
        command = struct.pack("<IIII", 0x24, 16, version, version)
    header = b"\xcf\xfa\xed\xfe" + struct.pack("<IIIIIII", 0x0100000C, 0, 2, 1, len(command), 0, 0)
    return header + command + b"\x00" * 16


def _pure_wheel(tmp_path: Path, version: str = "0.43.0", entry_points: str = ENTRY_POINTS) -> Path:
    dist = f"beadhive-{version}.dist-info"
    files = {
        "beadhive/__init__.py": b'"""ws."""\n',
        "beadhive/__main__.py": b"# python -m beadhive\n",
        f"{dist}/METADATA": f"Metadata-Version: 2.4\nName: beadhive\nVersion: {version}\n".encode(),
        f"{dist}/WHEEL": b"Wheel-Version: 1.0\nGenerator: hatchling 1.33.0\n"
        b"Root-Is-Purelib: true\nTag: py3-none-any\n",
        f"{dist}/entry_points.txt": entry_points.encode(),
    }
    path = tmp_path / "in" / f"beadhive-{version}-py3-none-any.whl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as whl:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 2, 2, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            whl.writestr(info, data)
        whl.writestr(zipfile.ZipInfo(f"{dist}/RECORD", (2020, 2, 2, 0, 0, 0)), b"")
    return path


def _cargo(tmp_path: Path, version: str = "0.43.0") -> Path:
    path = tmp_path / "Cargo.toml"
    path.write_text(f'[workspace.package]\nversion = "{version}"\n')
    return path


def _shim(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "bh"
    path.write_bytes(data)
    return path


def _repack(tmp_path: Path, shim: bytes, target: str = "x86_64-unknown-linux-gnu", **kw) -> Path:
    wheel = kw.pop("wheel", None) or _pure_wheel(tmp_path)
    return pw.repack(
        wheel, _shim(tmp_path, shim), target, tmp_path / "out", cargo_toml=_cargo(tmp_path), **kw
    )


def test_the_platform_wheel_is_the_pure_wheel_plus_the_binary_as_bh(tmp_path: Path) -> None:
    binary = _elf(62, "2.2.5", "2.34")
    built = _repack(tmp_path, binary)
    assert built.name == "beadhive-0.43.0-py3-none-manylinux_2_34_x86_64.whl"
    pure = zipfile.ZipFile(_pure_wheel(tmp_path))
    plat = zipfile.ZipFile(built)
    changed = {f"{DIST}/WHEEL", f"{DIST}/entry_points.txt", f"{DIST}/RECORD"}
    for info in pure.infolist():
        if info.filename not in changed:
            copy = plat.getinfo(info.filename)
            assert plat.read(copy) == pure.read(info), info.filename
            assert (copy.date_time, copy.external_attr) == (info.date_time, info.external_attr)
    assert set(plat.namelist()) - set(pure.namelist()) == {"beadhive-0.43.0.data/scripts/bh"}

    script = plat.getinfo("beadhive-0.43.0.data/scripts/bh")
    assert plat.read(script) == binary
    assert script.external_attr >> 16 == 0o100755
    assert plat.read(f"{DIST}/WHEEL").decode() == (
        "Wheel-Version: 1.0\nGenerator: hatchling 1.33.0\n"
        "Root-Is-Purelib: false\nTag: py3-none-manylinux_2_34_x86_64\n"
    )
    entry_points = plat.read(f"{DIST}/entry_points.txt").decode()
    # Only the console script goes; a `bh` in another group stays.
    assert entry_points == ENTRY_POINTS.replace("bh = beadhive.bootstrap.cli:main\n", "")
    # The dist-info is last, RECORD last of all.
    assert plat.namelist()[-1] == f"{DIST}/RECORD"


def test_record_covers_every_file_with_its_hash_and_size(tmp_path: Path) -> None:
    built = zipfile.ZipFile(_repack(tmp_path, _elf(62, "2.17")))
    rows = list(csv.reader(io.StringIO(built.read(f"{DIST}/RECORD").decode())))
    assert {row[0] for row in rows} == set(built.namelist())
    for name, digest, size in rows:
        if name == f"{DIST}/RECORD":
            assert (digest, size) == ("", "")
            continue
        data = built.read(name)
        want = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        assert (digest, int(size)) == (f"sha256={want}", len(data)), name


def test_the_linux_tag_is_never_older_than_the_glibc_the_binary_needs(tmp_path: Path) -> None:
    newer = _elf(62, "2.34", "2.39")
    assert _repack(tmp_path, newer).name.endswith("-manylinux_2_39_x86_64.whl")
    with pytest.raises(pw.RepackError, match="needs glibc 2.39"):
        _repack(tmp_path, newer, platform="manylinux_2_34_x86_64")
    older = _elf(183, "2.17")
    built = _repack(
        tmp_path, older, target="aarch64-unknown-linux-gnu", platform="manylinux_2_34_aarch64"
    )
    assert built.name.endswith("-manylinux_2_34_aarch64.whl")


def test_macos_gets_the_arm64_tag(tmp_path: Path) -> None:
    built = _repack(tmp_path, _macho(0x0100000C), target="aarch64-apple-darwin")
    assert built.name == "beadhive-0.43.0-py3-none-macosx_11_0_arm64.whl"


def test_the_macos_tag_is_never_older_than_the_minimum_macos_the_binary_declares(
    tmp_path: Path,
) -> None:
    # Rust's default for aarch64-apple-darwin, as the release builds it.
    eleven = _macho_min(11, 0)
    assert pw.macos_needed(eleven) == (11, 0)
    built = _repack(tmp_path, eleven, target="aarch64-apple-darwin", platform="macosx_11_0_arm64")
    assert built.name.endswith("-macosx_11_0_arm64.whl")
    # A newer deployment target is tagged honestly by default, and refused under an older tag.
    thirteen = _macho_min(13, 0)
    built = _repack(tmp_path, thirteen, target="aarch64-apple-darwin")
    assert built.name.endswith("-macosx_13_0_arm64.whl")
    with pytest.raises(pw.RepackError, match="needs macOS 13.0, newer than macosx_11_0_arm64"):
        _repack(tmp_path, thirteen, target="aarch64-apple-darwin", platform="macosx_11_0_arm64")
    # From 11 on installers only offer X_0 tags, so 11.3 needs macosx_12_0.
    built = _repack(tmp_path, _macho_min(11, 3), target="aarch64-apple-darwin")
    assert built.name.endswith("-macosx_12_0_arm64.whl")
    # The older load command is read too.
    assert pw.macos_needed(_macho_min(12, 0, build_version=False)) == (12, 0)
    # No load command: the Rust minimum.
    assert pw.macos_needed(_macho(0x0100000C)) is None


@pytest.mark.parametrize(
    ("binary", "target", "message"),
    [
        (_elf(183), "x86_64-unknown-linux-gnu", "machine 183, not x86_64"),
        (b"#!/usr/bin/env python\n", "x86_64-unknown-linux-gnu", "not an ELF"),
        (_elf(62), "aarch64-apple-darwin", "not a 64-bit Mach-O"),
        (_macho(0x01000007), "aarch64-apple-darwin", "not arm64"),
    ],
)
def test_a_binary_for_another_target_is_refused(
    binary: bytes, target: str, message: str, tmp_path: Path
) -> None:
    with pytest.raises(pw.RepackError, match=message):
        _repack(tmp_path, binary, target=target)


def test_the_wheel_and_the_crate_must_be_one_version(tmp_path: Path) -> None:
    other = _pure_wheel(tmp_path, version="0.42.0")
    with pytest.raises(pw.RepackError, match="the shim's crate is 0.43.0"):
        _repack(tmp_path, _elf(62), wheel=other)
    # A stamped local build (bh-7hacm) is the same version.
    local = _pure_wheel(tmp_path, version="0.43.0+local.g1234567")
    built = _repack(tmp_path, _elf(62), wheel=local)
    assert built.name == "beadhive-0.43.0+local.g1234567-py3-none-manylinux_2_34_x86_64.whl"


def test_a_wheel_without_a_bh_console_script_is_refused(tmp_path: Path) -> None:
    wheel = _pure_wheel(tmp_path, entry_points="[console_scripts]\nbh-mcp = m:main\n")
    with pytest.raises(pw.RepackError, match="no `bh` console script"):
        _repack(tmp_path, _elf(62), wheel=wheel)


def test_the_cli_reports_a_refusal_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = pw.main(
        [
            "--wheel",
            str(_pure_wheel(tmp_path)),
            "--shim",
            str(_shim(tmp_path, _elf(183))),
            "--target",
            "x86_64-unknown-linux-gnu",
            "--out",
            str(tmp_path / "out"),
            "--cargo-toml",
            str(_cargo(tmp_path)),
        ]
    )
    assert code == 1
    assert capsys.readouterr().err.startswith("platform-wheel: the shim is an ELF for machine 183")
