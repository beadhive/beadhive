"""scripts/sync-crate-vendor.py: the crate's vendored build inputs equal the repo's (bh-ajspqt)."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(paths=["**"])

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sync-crate-vendor.py"


def _tree(tmp_path: Path) -> Path:
    (tmp_path / "crates" / "beadhive").mkdir(parents=True)
    wire = tmp_path / "docs" / "schemas" / "wire"
    (wire / "v1.0.0").mkdir(parents=True)
    (wire / "index.json").write_text(json.dumps({"latest": "1.0.0", "releases": []}))
    (wire / "v1.0.0" / "operation-catalog-v1.json").write_text('{"operations": []}')
    (wire / "v1.0.0" / "operation-catalog-v1.schema.json").write_text('{"type": "object"}')
    (tmp_path / "tests" / "oracle").mkdir(parents=True)
    (tmp_path / "tests" / "oracle" / "native-owned.json").write_text('{"native": []}')
    (tmp_path / "tests" / "oracle" / "native-audit.ndjson").write_text("")
    (tmp_path / "src" / "beadhive" / "assets").mkdir(parents=True)
    (tmp_path / "src" / "beadhive" / "assets" / "AGF-hint.md").write_text("## AGF\n")
    return tmp_path


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_missing_copies_fail_then_sync_fixes(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    failed = _run(root, "--check")
    assert failed.returncode == 1
    assert "vendor/wire/index.json is missing" in failed.stderr
    assert _run(root, "--sync").returncode == 0
    assert _run(root, "--check").returncode == 0


def test_drift_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _run(root, "--sync")
    (root / "tests" / "oracle" / "native-owned.json").write_text('{"native": ["x"]}')
    failed = _run(root, "--check")
    assert failed.returncode == 1
    assert "native-owned.json differs" in failed.stderr


def test_the_agf_hint_drift_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _run(root, "--sync")
    (root / "src" / "beadhive" / "assets" / "AGF-hint.md").write_text("## changed\n")
    failed = _run(root, "--check")
    assert failed.returncode == 1
    assert "vendor/assets/AGF-hint.md differs" in failed.stderr


def test_new_wire_release_drifts_and_sync_drops_the_stale_catalog(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _run(root, "--sync")
    wire = root / "docs" / "schemas" / "wire"
    (wire / "v1.1.0").mkdir()
    (wire / "v1.1.0" / "operation-catalog-v1.json").write_text('{"operations": [1]}')
    (wire / "v1.1.0" / "operation-catalog-v1.schema.json").write_text('{"type": "object"}')
    (wire / "index.json").write_text(json.dumps({"latest": "1.1.0", "releases": []}))
    assert _run(root, "--check").returncode == 1
    assert _run(root, "--sync").returncode == 0
    vendor = root / "crates" / "beadhive" / "vendor" / "wire"
    assert not (vendor / "v1.0.0").exists()
    assert (vendor / "v1.1.0" / "operation-catalog-v1.json").is_file()
    assert (vendor / "v1.1.0" / "operation-catalog-v1.schema.json").is_file()


def test_schema_drift_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _run(root, "--sync")
    schema = root / "docs" / "schemas" / "wire" / "v1.0.0" / "operation-catalog-v1.schema.json"
    schema.write_text('{"type": "array"}')
    failed = _run(root, "--check")
    assert failed.returncode == 1
    assert "operation-catalog-v1.schema.json differs" in failed.stderr


def test_repo_is_in_sync_and_publishing_stays_off() -> None:
    assert _run(ROOT, "--check").returncode == 0
    manifest = tomllib.loads((ROOT / "crates" / "beadhive" / "Cargo.toml").read_text())
    assert manifest["package"]["publish"] is False
