"""scripts/release-assets.py: a release attests and publishes exactly its artifacts (bh-lnjw6p).

`check` is what the release workflow's attest, verify and publish paths trust to have every family
present (all or nothing, ADR A12); `auditwheel` is N2's second opinion on a Linux wheel's tag.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release-assets.py"
_spec = importlib.util.spec_from_file_location("release_assets", SCRIPT)
assert _spec is not None and _spec.loader is not None
ra = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = ra
_spec.loader.exec_module(ra)

RELEASE = [
    "beadhive-1.2.3-py3-none-any.whl",
    "beadhive-1.2.3-py3-none-manylinux_2_34_x86_64.whl",
    "beadhive-1.2.3-py3-none-manylinux_2_34_aarch64.whl",
    "beadhive-1.2.3-py3-none-macosx_11_0_arm64.whl",
    "beadhive-1.2.3.tar.gz",
    "beadhive-x86_64-unknown-linux-gnu.tar.xz",
    "beadhive-aarch64-unknown-linux-gnu.tar.xz",
    "beadhive-aarch64-apple-darwin.tar.xz",
    "beadhive-installer.sh",
    "sha256.sum",
    "beadhive-1.2.3.x86_64_linux.bottle.tar.gz",
    "beadhive-1.2.3.arm64_linux.bottle.tar.gz",
    "beadhive-1.2.3.arm64_sonoma.bottle.tar.gz",
]


def _tree(tmp_path: Path, names: list[str]) -> Path:
    root = tmp_path / "release"
    for i, name in enumerate(names):
        # Artifacts arrive from several workflow artifacts; nesting must not matter.
        path = root / f"part{i % 3}" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    return root


def test_the_full_set_matches_one_file_per_artifact(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        [
            *RELEASE,
            # cargo-dist's sidecars ride along and are not release assets.
            "x86_64-unknown-linux-gnu-dist-manifest.json",
            "beadhive-x86_64-unknown-linux-gnu.tar.xz.sha256",
            # brew-bottle.py's per-bottle description and the tap's formula data.
            "beadhive-1.2.3.x86_64_linux.bottle.json",
            "formula-data.json",
        ],
    )
    files = sorted(p for p in root.rglob("*") if p.is_file())
    matched = ra.match_release("1.2.3", files)
    assert sorted(p.name for p in matched.values()) == sorted(RELEASE)


@pytest.mark.parametrize(
    ("names", "message"),
    [
        ([n for n in RELEASE if "aarch64-apple" not in n], "missing beadhive-aarch64-apple"),
        ([n for n in RELEASE if "macosx" not in n], "missing beadhive-1.2.3-py3-none-macosx_"),
        ([n for n in RELEASE if n != "beadhive-installer.sh"], "missing beadhive-installer.sh"),
        (
            [*RELEASE, "beadhive-1.2.3-py3-none-manylinux_2_39_x86_64.whl"],
            "2 files match beadhive-1.2.3-py3-none-manylinux",
        ),
        ([*RELEASE, "beadhive-1.2.2-py3-none-any.whl"], "unexpected beadhive-1.2.2-py3"),
        ([*RELEASE, "source.tar.gz"], "unexpected source.tar.gz"),
        ([n for n in RELEASE if "arm64_linux" not in n], "missing beadhive-1.2.3.arm64_linux"),
        (
            [*RELEASE, "beadhive-1.2.3.arm64_sequoia.bottle.tar.gz"],
            "unexpected beadhive-1.2.3.arm64_sequoia.bottle.tar.gz",
        ),
    ],
)
def test_a_gap_a_double_or_a_stray_is_refused(
    names: list[str], message: str, tmp_path: Path
) -> None:
    files = sorted(p for p in _tree(tmp_path, names).rglob("*") if p.is_file())
    with pytest.raises(ra.AssetError, match=message):
        ra.match_release("1.2.3", files)


def test_the_cli_prints_the_paths_for_the_attest_and_verify_loops(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, RELEASE)
    assert ra.main(["check", "--version", "1.2.3", "--paths", str(root)]) == 0
    printed = capsys.readouterr().out.split()
    assert sorted(Path(p).name for p in printed) == sorted(RELEASE)
    assert printed == sorted(printed)
    assert ra.main(["check", "--version", "9.9.9", str(root)]) == 1
    assert "release-assets: missing beadhive-9.9.9-py3-none-any.whl" in capsys.readouterr().err


# The text auditwheel 6.8.2 printed for the manylinux_2_34 container build (bh-lnjw6p), wrapped.
REPORT = """beadhive-0.43.0-py3-none-manylinux_2_34_x86_64.whl is consistent with
the following platform tag: "manylinux_2_34_x86_64".

The wheel references external versioned symbols in these
system-provided shared libraries: libgcc_s.so.1 with versions
{'GCC_3.0'}, libc.so.6 with versions {'GLIBC_2.34', 'GLIBC_2.2.5'}
"""


def test_auditwheel_agreeing_or_older_passes_and_newer_or_foreign_fails() -> None:
    assert ra.check_auditwheel(REPORT, "manylinux_2_34_x86_64") == "manylinux_2_34_x86_64"
    older = REPORT.replace('"manylinux_2_34_x86_64"', '"manylinux_2_17_x86_64"')
    assert ra.check_auditwheel(older, "manylinux_2_34_x86_64") == "manylinux_2_17_x86_64"
    newer = REPORT.replace('"manylinux_2_34_x86_64"', '"manylinux_2_39_x86_64"')
    with pytest.raises(ra.AssetError, match="newer than the wheel's manylinux_2_34_x86_64"):
        ra.check_auditwheel(newer, "manylinux_2_34_x86_64")
    with pytest.raises(ra.AssetError, match="not a aarch64 tag"):
        ra.check_auditwheel(REPORT, "manylinux_2_34_aarch64")
    with pytest.raises(ra.AssetError, match="did not report"):
        ra.check_auditwheel("This does not look like a platform wheel", "manylinux_2_34_x86_64")
