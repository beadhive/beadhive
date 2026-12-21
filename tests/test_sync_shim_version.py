"""scripts/sync-shim-version.py --check: one version for the wheel and the crate (bh-vhh6cu)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(paths=["**"])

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


def _fake_cargo(tmp_path: Path) -> dict[str, str]:
    """A `cargo` that only rewrites the beadhive lock entry, as `update -p beadhive` does."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cargo = bin_dir / "cargo"
    helper = tmp_path / "fake_cargo.py"
    helper.write_text(
        "import re, tomllib\n"
        'v = tomllib.load(open("pyproject.toml", "rb"))["project"]["version"]\n'
        'lock = open("Cargo.lock").read()\n'
        'pattern = re.compile(r\'(name = "beadhive"\\nversion = )"[^"]*"\')\n'
        "lock = pattern.sub(lambda m: f'{m.group(1)}\"{v}\"', lock)\n"
        'open("Cargo.lock", "w").write(lock)\n'
    )
    cargo.write_text(
        "#!/bin/sh\n"
        'test "$1 $2 $3 $4" = "update -p beadhive --offline" || exit 64\n'
        f"exec {sys.executable} {helper}\n"
    )
    cargo.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}


def _sync(root: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _git_tagged(root: Path, tag: str) -> None:
    for args in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *args], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@x",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "seed",
        ],
        cwd=root,
        check=True,
    )
    subprocess.run(["git", "-c", "tag.gpgsign=false", "tag", tag], cwd=root, check=True)


def test_sync_mode_rewrites_cargo_toml_and_lock(tmp_path: Path) -> None:
    root = _tree(tmp_path, pyproject="0.44.0", cargo="0.43.0", lock="0.43.0")
    result = _sync(root, _fake_cargo(tmp_path), "--tag", "v0.44.0")
    assert result.returncode == 0, result.stderr
    assert 'version = "0.44.0"\nedition = "2021"' in (root / "Cargo.toml").read_text()
    assert 'name = "beadhive"\nversion = "0.44.0"' in (root / "Cargo.lock").read_text()
    assert _run(root, "--tag", "v0.44.0").returncode == 0


def test_sync_mode_ignores_the_previous_release_tag_on_head(tmp_path: Path) -> None:
    """At pre-bump-hook time HEAD still carries the previous tag; sync must not compare to it."""
    root = _tree(tmp_path, pyproject="0.44.0", cargo="0.43.0", lock="0.43.0")
    _git_tagged(root, "v0.43.0")
    env = _fake_cargo(tmp_path)
    assert _sync(root, env, "--tag", "v0.44.0").returncode == 0
    # ...whereas a check on a tree whose HEAD carries a stale tag does fail.
    stale = _run(root)
    assert stale.returncode == 1
    assert "v0.43.0" in stale.stderr


def test_sync_mode_without_tag_does_not_read_the_head_tag(tmp_path: Path) -> None:
    """Pins `head=False`: with no `--tag` at all, HEAD's previous tag must still not be compared."""
    root = _tree(tmp_path, pyproject="0.44.0", cargo="0.43.0", lock="0.43.0")
    _git_tagged(root, "v0.43.0")
    result = _sync(root, _fake_cargo(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "v0.43.0" not in result.stderr


def test_missing_cargo_toml_is_a_clear_message_not_a_traceback(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "Cargo.toml").unlink()
    result = _run(root)
    assert result.returncode == 1
    assert "no Cargo.toml" in result.stderr
    assert "nothing to keep in sync" not in result.stderr
    assert "Traceback" not in result.stderr


def _release_files(root: Path) -> set[str]:
    import importlib.util

    scripts = root / "scripts"
    scripts.mkdir(exist_ok=True)
    source = SCRIPT.with_name("release_transaction.py")
    target = scripts / "release_transaction.py"
    target.write_text(source.read_text())
    spec = importlib.util.spec_from_file_location(f"rt_{abs(hash(root))}", target)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return set(module.RELEASE_FILES)


def test_release_files_include_cargo_only_when_a_workspace_exists(tmp_path: Path) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    assert not {"Cargo.toml", "Cargo.lock"} & _release_files(bare)
    with_cargo = tmp_path / "with-cargo"
    with_cargo.mkdir()
    (with_cargo / "Cargo.toml").write_text("")
    assert {"Cargo.toml", "Cargo.lock", "pyproject.toml", "uv.lock"} <= _release_files(with_cargo)
