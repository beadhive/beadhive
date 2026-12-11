"""scripts/brew-bottle.py: a Homebrew bottle is the dist archive's `bh`, repacked (bh-3tjsnq).

Synthetic archives (a fake ELF / Mach-O header and the archive's metafiles), so the repack's
contract is pinned without building or running Homebrew: the keg layout and its multicall
links, a receipt Homebrew pours without relocating, reproducible bytes, the bottle tag per
target, refusals for anything an archive should not hold, and the formula data the tap renders.
The pour itself was proved with Homebrew 7.0.18 on bh-3tjsnq.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import re
import struct
import sys
import tarfile
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "brew-bottle.py"
_spec = importlib.util.spec_from_file_location("brew_bottle", SCRIPT)
assert _spec is not None and _spec.loader is not None
bb = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bb  # dataclasses resolve the module by name while it executes
_spec.loader.exec_module(bb)

VERSION = "0.43.0"
MTIME = 1_796_286_154
META = {"LICENSE": b"MIT License\n", "README.md": b"# beadhive\n", "CHANGELOG.md": b"## 0.43.0\n"}


def _elf(machine: int, extra: bytes = b"") -> bytes:
    return b"\x7fELF\x02\x01\x01" + b"\x00" * 11 + struct.pack("<H", machine) + b"\x00" * 64 + extra


def _macho(cpu: int = 0x0100000C) -> bytes:
    return b"\xcf\xfa\xed\xfe" + struct.pack("<I", cpu) + b"\x00" * 64


BINARIES = {
    "x86_64-unknown-linux-gnu": _elf(62),
    "aarch64-unknown-linux-gnu": _elf(183),
    "aarch64-apple-darwin": _macho(),
}


def _archive(
    tmp_path: Path,
    target: str = "x86_64-unknown-linux-gnu",
    *,
    binary: bytes | None = None,
    files: dict[str, bytes] | None = None,
    mode: int = 0o755,
    extra: list[tarfile.TarInfo] | None = None,
    name: str | None = None,
) -> Path:
    top = f"beadhive-{target}"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:xz") as tar:
        info = tarfile.TarInfo(top)
        info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, MTIME
        tar.addfile(info)
        content = {"bh": BINARIES[target] if binary is None else binary, **(files or META)}
        for base, data in content.items():
            info = tarfile.TarInfo(f"{top}/{base}")
            info.size, info.mtime = len(data), MTIME - 5
            info.mode = mode if base == "bh" else 0o644
            tar.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tar.addfile(info, io.BytesIO(b"x" * info.size) if info.isfile() else None)
    path = tmp_path / (name or f"{top}.tar.xz")
    path.write_bytes(raw.getvalue())
    return path


def _members(bottle: Path) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(bottle, "r:gz") as tar:
        return {m.name: m for m in tar.getmembers()}


def _read(bottle: Path, name: str) -> bytes:
    with tarfile.open(bottle, "r:gz") as tar:
        member = tar.extractfile(name)
        assert member is not None
        return member.read()


def _bottle(tmp_path: Path, target: str = "x86_64-unknown-linux-gnu", **kw: object) -> dict:
    archive = _archive(tmp_path, target, **kw)  # type: ignore[arg-type]
    described = bb.bottle(archive, target, VERSION, tmp_path / "out")
    return json.loads(described.read_text())


def test_the_keg_is_bh_its_multicall_links_the_metafiles_and_a_receipt(tmp_path: Path) -> None:
    described = _bottle(tmp_path)
    bottle = tmp_path / "out" / "beadhive-0.43.0.x86_64_linux.bottle.tar.gz"
    assert described["filename"] == bottle.name
    keg = "beadhive/0.43.0"
    members = _members(bottle)
    assert sorted(members) == sorted(
        [keg, f"{keg}/bin", f"{keg}/bin/bh", f"{keg}/INSTALL_RECEIPT.json"]
        + [f"{keg}/bin/{link}" for link in bb.LINKS]
        + [f"{keg}/{name}" for name in META]
    )
    assert list(members) == sorted(members)  # sorted, as a reproducible tar is
    assert _read(bottle, f"{keg}/bin/bh") == BINARIES["x86_64-unknown-linux-gnu"]
    assert members[f"{keg}/bin/bh"].mode == 0o555  # as Homebrew's cleaner leaves it
    for link in bb.LINKS:
        assert members[f"{keg}/bin/{link}"].issym()
        assert members[f"{keg}/bin/{link}"].linkname == "bh"  # relative: pours anywhere
    for name, data in META.items():
        assert _read(bottle, f"{keg}/{name}") == data
        assert members[f"{keg}/{name}"].mode == 0o644
    for member in members.values():
        assert (member.uid, member.gid, member.uname, member.gname) == (0, 0, "", "")
        assert member.mtime == MTIME  # the archive's newest entry, not the clock


def test_the_receipt_pours_without_relocation(tmp_path: Path) -> None:
    _bottle(tmp_path)
    bottle = tmp_path / "out" / "beadhive-0.43.0.x86_64_linux.bottle.tar.gz"
    tab = json.loads(_read(bottle, "beadhive/0.43.0/INSTALL_RECEIPT.json"))
    assert tab["built_as_bottle"] is True
    assert tab["poured_from_bottle"] is False
    assert tab["changed_files"] == []  # no placeholders to replace
    assert tab["source_modified_time"] == MTIME
    assert tab["source"]["versions"]["stable"] == VERSION
    assert tab["arch"] == "x86_64"
    # Linux skips relocating an :any_skip_relocation bottle only for receipts from 5.1.15 on.
    homebrew = tuple(int(part) for part in tab["homebrew_version"].split("."))
    assert homebrew >= (5, 1, 15)


def test_the_bottle_is_reproducible_and_its_json_describes_it(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    first = json.loads(
        bb.bottle(archive, "x86_64-unknown-linux-gnu", VERSION, tmp_path / "a").read_text()
    )
    second = json.loads(
        bb.bottle(archive, "x86_64-unknown-linux-gnu", VERSION, tmp_path / "b").read_text()
    )
    a = (tmp_path / "a" / first["filename"]).read_bytes()
    b = (tmp_path / "b" / second["filename"]).read_bytes()
    assert a == b
    assert a[4:8] == b"\x00\x00\x00\x00"  # gzip header mtime
    assert first == second
    assert first == {
        "formula": "beadhive",
        "version": VERSION,
        "target": "x86_64-unknown-linux-gnu",
        "tag": "x86_64_linux",
        "cellar": "any_skip_relocation",
        "filename": "beadhive-0.43.0.x86_64_linux.bottle.tar.gz",
        "sha256": hashlib.sha256(a).hexdigest(),
        "archive": archive.name,
        "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    }
    assert not list((tmp_path / "a").glob("*.partial"))
    gzip.decompress(a)  # a valid gzip stream


@pytest.mark.parametrize(
    ("target", "tag", "arch"),
    [
        ("x86_64-unknown-linux-gnu", "x86_64_linux", "x86_64"),
        ("aarch64-unknown-linux-gnu", "arm64_linux", "arm64"),
        ("aarch64-apple-darwin", "arm64_sonoma", "arm64"),
    ],
)
def test_each_release_target_has_its_bottle_tag(
    tmp_path: Path, target: str, tag: str, arch: str
) -> None:
    described = _bottle(tmp_path, target)
    assert described["tag"] == tag
    assert described["filename"] == f"beadhive-{VERSION}.{tag}.bottle.tar.gz"
    tab = json.loads(
        _read(tmp_path / "out" / described["filename"], "beadhive/0.43.0/INSTALL_RECEIPT.json")
    )
    assert tab["arch"] == arch


def test_the_targets_are_the_release_targets_and_macos_is_arm64_only() -> None:
    assert sorted(bb.TARGETS) == [
        "aarch64-apple-darwin",
        "aarch64-unknown-linux-gnu",
        "x86_64-unknown-linux-gnu",
    ]
    assert [t.tag for t in bb.TARGETS.values()] == ["arm64_sonoma", "arm64_linux", "x86_64_linux"]
    assert not any(t.tag.startswith(("sonoma", "sequoia", "tahoe")) for t in bb.TARGETS.values())


def test_the_release_artifact_set_names_the_same_bottles() -> None:
    """The release attests and uploads exactly the bottles this script writes."""
    from beadhive.release_artifacts import BOTTLE_TAGS, TARGETS, expected_artifacts

    assert set(TARGETS) == set(bb.TARGETS)
    assert BOTTLE_TAGS == {t.triple: t.tag for t in bb.TARGETS.values()}
    bottles = sorted(a.pattern for a in expected_artifacts("0.43.0") if a.kind == "shim-bottle")
    assert bottles == sorted(bb.bottle_filename("0.43.0", t.tag) for t in bb.TARGETS.values())


@pytest.mark.reads_repo(paths=["crates/beadhive/src/lib.rs", "pyproject.toml"])
def test_the_links_are_the_shims_multicall_names_and_the_projects_scripts() -> None:
    """One binary, five names: the links, the shim's ENTRIES and pyproject's scripts agree."""
    lib = (ROOT / "crates" / "beadhive" / "src" / "lib.rs").read_text(encoding="utf-8")
    table = re.search(r"pub const ENTRIES: \[\(&str, &str\); \d+\] = \[(.*?)\];", lib, re.DOTALL)
    assert table is not None
    shim_names = re.findall(r'\("([^"]+)", "[^"]+"\)', table.group(1))
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "scripts"
    ]
    assert bb.BINARY == "bh"
    assert sorted([bb.BINARY, *bb.LINKS]) == sorted(shim_names) == sorted(scripts)


@pytest.mark.parametrize(
    ("target", "binary", "message"),
    [
        ("x86_64-unknown-linux-gnu", _elf(183), "machine 183"),
        ("aarch64-unknown-linux-gnu", _elf(62), "machine 62"),
        ("x86_64-unknown-linux-gnu", _macho(), "not an ELF"),
        ("aarch64-apple-darwin", _elf(183), "not a 64-bit Mach-O"),
        ("aarch64-apple-darwin", _macho(0x01000007), "not arm64"),
        ("x86_64-unknown-linux-gnu", _elf(62, b"/opt/homebrew/lib\x00"), "/opt/homebrew"),
        ("x86_64-unknown-linux-gnu", _elf(62, b"@@HOMEBREW_PREFIX@@\x00"), "@@HOMEBREW_"),
    ],
)
def test_a_binary_that_does_not_fit_is_refused(
    tmp_path: Path, target: str, binary: bytes, message: str
) -> None:
    with pytest.raises(bb.BottleError, match=re.escape(message)):
        _bottle(tmp_path, target, binary=binary)
    assert not (tmp_path / "out").exists()


def _entry(name: str, kind: bytes = tarfile.REGTYPE, size: int = 1) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    if kind == tarfile.REGTYPE:
        info.size = size
    else:
        info.linkname = "bh"
    return info


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ([_entry("beadhive-x86_64-unknown-linux-gnu/install.sh")], "unexpected file 'install.sh'"),
        ([_entry("beadhive-x86_64-unknown-linux-gnu/lib/x.so")], "unexpected archive entry"),
        ([_entry("../escape")], "unexpected archive entry"),
        ([_entry("other/bh")], "unexpected archive entry"),
        (
            [_entry("beadhive-x86_64-unknown-linux-gnu/LICENSE.link", tarfile.SYMTYPE)],
            "not a regular",
        ),
    ],
)
def test_an_archive_with_anything_unexpected_is_refused(
    tmp_path: Path, extra: list[tarfile.TarInfo], message: str
) -> None:
    with pytest.raises(bb.BottleError, match=re.escape(message)):
        _bottle(tmp_path, extra=extra)


def test_an_archive_without_an_executable_bh_is_refused(tmp_path: Path) -> None:
    with pytest.raises(bb.BottleError, match="is not executable"):
        _bottle(tmp_path, mode=0o644)
    empty = tmp_path / "empty"
    empty.mkdir()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:xz") as tar:
        info = tarfile.TarInfo("beadhive-x86_64-unknown-linux-gnu/LICENSE")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    (empty / "beadhive-x86_64-unknown-linux-gnu.tar.xz").write_bytes(raw.getvalue())
    with pytest.raises(bb.BottleError, match="has no beadhive-x86_64-unknown-linux-gnu/bh"):
        bb.bottle(
            empty / "beadhive-x86_64-unknown-linux-gnu.tar.xz",
            "x86_64-unknown-linux-gnu",
            VERSION,
            tmp_path / "out",
        )


def test_the_archive_name_target_and_version_are_checked(tmp_path: Path) -> None:
    wrong = _archive(tmp_path, name="beadhive-aarch64-unknown-linux-gnu.tar.xz")
    with pytest.raises(bb.BottleError, match="is not beadhive-x86_64-unknown-linux-gnu.tar.xz"):
        bb.bottle(wrong, "x86_64-unknown-linux-gnu", VERSION, tmp_path / "out")
    archive = _archive(tmp_path)
    with pytest.raises(bb.BottleError, match="unknown target"):
        bb.bottle(archive, "x86_64-apple-darwin", VERSION, tmp_path / "out")
    with pytest.raises(bb.BottleError, match="not a release version"):
        bb.bottle(archive, "x86_64-unknown-linux-gnu", "v0.43.0", tmp_path / "out")


def _all_bottles(tmp_path: Path) -> list[Path]:
    out = tmp_path / "bottles"
    return [bb.bottle(_archive(tmp_path, target), target, VERSION, out) for target in bb.TARGETS]


def _checksums(tmp_path: Path, override: dict[str, str] | None = None) -> Path:
    """The release's sha256.sum for the archives `_all_bottles` made, as dist writes it."""
    lines = [
        f"{hashlib.sha256((tmp_path / f'beadhive-{t}.tar.xz').read_bytes()).hexdigest()} "
        f"*beadhive-{t}.tar.xz"
        for t in bb.TARGETS
    ]
    for name, sha in (override or {}).items():
        lines = [line for line in lines if not line.endswith(name)] + [f"{sha}  {name}"]
    path = tmp_path / "sha256.sum"
    path.write_text("\n".join([*lines, f"{'0' * 64} *beadhive-installer.sh"]) + "\n")
    return path


RELEASE = "https://github.com/beadhive/beadhive/releases/download/v0.43.0"


def test_the_manifest_is_the_formula_data_for_every_target(tmp_path: Path) -> None:
    jsons = _all_bottles(tmp_path)
    checksums = _checksums(tmp_path)
    data = bb.manifest(list(reversed(jsons)), RELEASE + "/", RELEASE, checksums)
    described = {d["target"]: d for d in (json.loads(p.read_text()) for p in jsons)}
    assert data == {
        "formula": "beadhive",
        "version": VERSION,
        "root_url": RELEASE,
        "cellar": "any_skip_relocation",
        "bottles": {t.tag: described[t.triple]["sha256"] for t in bb.TARGETS.values()},
        "checksums": {
            "url": f"{RELEASE}/sha256.sum",
            "sha256": hashlib.sha256(checksums.read_bytes()).hexdigest(),
        },
        "archives": {
            t.triple: {
                "url": f"{RELEASE}/beadhive-{t.triple}.tar.xz",
                "sha256": described[t.triple]["archive_sha256"],
            }
            for t in bb.TARGETS.values()
        },
    }
    assert list(data["bottles"]) == ["arm64_sonoma", "arm64_linux", "x86_64_linux"]


def test_the_bottle_block_lists_every_tag_under_the_root_url(tmp_path: Path) -> None:
    data = bb.manifest(_all_bottles(tmp_path), RELEASE, RELEASE, _checksums(tmp_path))
    block = bb.bottle_block(data)
    sha = data["bottles"]
    assert block == (
        "  bottle do\n"
        f'    root_url "{RELEASE}"\n'
        f'    sha256 cellar: :any_skip_relocation, arm64_sonoma: "{sha["arm64_sonoma"]}"\n'
        f'    sha256 cellar: :any_skip_relocation, arm64_linux:  "{sha["arm64_linux"]}"\n'
        f'    sha256 cellar: :any_skip_relocation, x86_64_linux: "{sha["x86_64_linux"]}"\n'
        "  end\n"
    )


def test_the_manifest_refuses_a_partial_or_mixed_release(tmp_path: Path) -> None:
    jsons = _all_bottles(tmp_path)
    checksums = _checksums(tmp_path)
    with pytest.raises(bb.BottleError, match="no bottle for aarch64-apple-darwin"):
        bb.manifest(jsons[1:], RELEASE, RELEASE, checksums)
    with pytest.raises(bb.BottleError, match="two bottles for"):
        bb.manifest([*jsons, jsons[0]], RELEASE, RELEASE, checksums)
    other = json.loads(jsons[0].read_text())
    other["version"] = "0.43.1"
    jsons[0].write_text(json.dumps(other))
    with pytest.raises(bb.BottleError, match="different versions"):
        bb.manifest(jsons, RELEASE, RELEASE, checksums)


def test_the_checksum_list_must_name_the_archives_the_bottles_came_from(tmp_path: Path) -> None:
    jsons = _all_bottles(tmp_path)
    name = "beadhive-aarch64-unknown-linux-gnu.tar.xz"
    stale = _checksums(tmp_path, {name: "f" * 64})
    with pytest.raises(bb.BottleError, match=f"lists {name} as f{{64}}, but its bottle"):
        bb.manifest(jsons, RELEASE, RELEASE, stale)
    stale.write_text(stale.read_text().replace(name, "renamed.tar.xz"))
    with pytest.raises(bb.BottleError, match=f"lists {name} as None"):
        bb.manifest(jsons, RELEASE, RELEASE, stale)
    stale.write_text("not a checksum list\n")
    with pytest.raises(bb.BottleError, match="not a checksum line"):
        bb.manifest(jsons, RELEASE, RELEASE, stale)


@pytest.mark.parametrize(
    "url",
    ["http://example.com/v0.43.0", 'https://example.com/"; system "x', "https://e.com/#{x}", "x"],
)
def test_the_manifest_refuses_a_url_the_formula_cannot_quote(tmp_path: Path, url: str) -> None:
    jsons = _all_bottles(tmp_path)
    checksums = _checksums(tmp_path)
    with pytest.raises(bb.BottleError, match="not a plain https://"):
        bb.manifest(jsons, url, RELEASE, checksums)
    with pytest.raises(bb.BottleError, match="not a plain https://"):
        bb.manifest(jsons, RELEASE, url, checksums)


def test_the_cli_bottles_joins_and_reports_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "bottles"
    for target in bb.TARGETS:
        archive = _archive(tmp_path, target)
        args = ["bottle", "--archive", str(archive), "--target", target, "--version", VERSION]
        assert bb.main([*args, "--out", str(out)]) == 0
    printed = capsys.readouterr().out.split()
    assert sorted(Path(p).name for p in printed) == sorted(
        f"beadhive-{VERSION}.{t.tag}.bottle.json" for t in bb.TARGETS.values()
    )
    jsons = [str(p) for p in sorted(out.glob("*.bottle.json"))]
    urls = ["--root-url", RELEASE, "--asset-url-base", RELEASE]
    urls += ["--checksums", str(_checksums(tmp_path))]
    assert bb.main(["manifest", *jsons, *urls]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == VERSION
    assert bb.main(["manifest", *jsons, *urls, "--bottle-block"]) == 0
    assert capsys.readouterr().out.startswith("  bottle do\n")
    assert bb.main(["manifest", *jsons[1:], *urls]) == 1
    assert "brew-bottle: no bottle for" in capsys.readouterr().err
