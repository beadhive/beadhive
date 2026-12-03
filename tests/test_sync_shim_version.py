"""scripts/sync-shim-version.py --check: one version for the wheel and the crate (bh-vhh6cu)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync-shim-version.py"


def _tree(
    tmp_path: Path,
    *,
    pyproject: str = "0.43.0",
    cargo: str = "0.43.0",
    lock: str = "0.43.0",
    latest: str = "2.39.0",
    deprecated: bool = False,
    catalog: bool = True,
) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "beadhive"\nversion = "{pyproject}"\n'
    )
    (tmp_path / "Cargo.toml").write_text(
        f'[workspace]\nmembers = ["crates/beadhive"]\n\n[workspace.package]\n'
        f'version = "{cargo}"\nedition = "2021"\n'
    )
    (tmp_path / "Cargo.lock").write_text(
        f'[[package]]\nname = "dirs"\nversion = "6.0.0"\n\n'
        f'[[package]]\nname = "beadhive"\nversion = "{lock}"\n'
    )
    wire = tmp_path / "docs" / "schemas" / "wire"
    wire.mkdir(parents=True)
    (wire / "index.json").write_text(
        json.dumps({"latest": latest, "releases": [{"version": latest, "deprecated": deprecated}]})
    )
    if catalog:
        (wire / f"v{latest}").mkdir()
        (wire / f"v{latest}" / "operation-catalog-v1.json").write_text("{}")
    return tmp_path


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--check", "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_consistent_tree_passes(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path), "--tag", "v0.43.0", "--embedded-wire", "2.39.0")
    assert result.returncode == 0, result.stderr


def test_consistent_untagged_tree_passes(tmp_path: Path) -> None:
    assert _run(_tree(tmp_path)).returncode == 0


@pytest.mark.parametrize("field", ["cargo", "lock"])
def test_cargo_version_mismatch_fails(tmp_path: Path, field: str) -> None:
    result = _run(_tree(tmp_path, **{field: "0.42.6"}))
    assert result.returncode == 1
    assert "0.42.6" in result.stderr


def test_pyproject_mismatch_fails(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path, pyproject="0.44.0"))
    assert result.returncode == 1
    assert "0.44.0" in result.stderr


def test_tag_mismatch_fails(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path), "--tag", "v0.44.0")
    assert result.returncode == 1
    assert "v0.44.0" in result.stderr


def test_embedded_wire_mismatch_fails(tmp_path: Path) -> None:
    result = _run(_tree(tmp_path), "--embedded-wire", "2.38.0")
    assert result.returncode == 1
    assert "2.38.0" in result.stderr


@pytest.mark.parametrize("kwargs", [{"deprecated": True}, {"catalog": False}])
def test_unusable_latest_wire_release_fails(tmp_path: Path, kwargs: dict[str, bool]) -> None:
    assert _run(_tree(tmp_path, **kwargs)).returncode == 1
