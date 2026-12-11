"""Immutable Development Frame Bridge handoff guardrails."""

from __future__ import annotations

import configparser
import os
import pwd
import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


@pytest.mark.reads_repo(paths=["deploy/systemd/beadhive-frame-bridge-dev.service.example"])
def test_frame_bridge_service_is_capability_free_and_loopback_network_only() -> None:
    unit = (ROOT / "deploy/systemd/beadhive-frame-bridge-dev.service.example").read_text(
        encoding="utf-8"
    )
    assert "CapabilityBoundingSet=\n" in unit
    assert "IPAddressDeny=any" in unit
    assert "IPAddressAllow=localhost" in unit
    assert "NoNewPrivileges=true" in unit


@pytest.mark.reads_repo(paths=["pyproject.toml", "docs/FRAME_BRIDGE_V1.md"])
def test_frame_bridge_is_the_only_core_bridge_process_command() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = project["project"]["scripts"]
    target = "beadhive.bootstrap.frame_bridge:main"
    assert scripts["beadhive-frame-bridge"] == target
    assert "beadhive-gateway" not in scripts

    contract = (ROOT / "docs/FRAME_BRIDGE_V1.md").read_text(encoding="utf-8")
    assert "multi-frame" in contract
    assert "**Beadhive Gateway**" in contract
    assert "sibling `beadhive-gateway` repository" in contract


def _real_user_uv_env() -> dict[str, str]:
    """Point uv at the real user's cache; the suite isolates HOME, which hides it.

    `uv build --offline` resolves the build backend from the cache only, so under the
    isolated HOME it cannot see the warm cache and fails with exit 2.
    """
    env = dict(os.environ)
    if "UV_CACHE_DIR" not in env:
        real_home = pwd.getpwuid(os.getuid()).pw_dir
        env["UV_CACHE_DIR"] = str(Path(real_home) / ".cache" / "uv")
    return env


@pytest.mark.skipif(shutil.which("uv") is None, reason="wheel build needs the uv binary")
# The uv build child reads more of the checkout than declared; the guard audits only this process.
@pytest.mark.reads_repo(paths=["pyproject.toml", "src/beadhive/**"])
def test_wheel_contains_only_the_frame_bridge_core_entry_point(tmp_path: Path) -> None:
    """Prove the installed artifact, not only the source manifest, carries the rename."""
    output = tmp_path / "dist"
    result = subprocess.run(
        ["uv", "build", "--offline", "--wheel", "--out-dir", str(output)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=_real_user_uv_env(),
    )
    if result.returncode != 0 and "was not found in the cache" in result.stderr:
        pytest.skip(
            "offline wheel build needs the build backend (hatchling) in the real user's "
            "uv cache; warm it once with a networked `uv build`"
        )
    assert result.returncode == 0, result.stderr
    (wheel,) = output.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        shipped = set(archive.namelist())
        (entry_points_path,) = (
            path for path in shipped if path.endswith(".dist-info/entry_points.txt")
        )
        parser = configparser.ConfigParser()
        parser.read_string(archive.read(entry_points_path).decode())

    assert {
        "beadhive/bootstrap/frame_bridge.py",
        "beadhive/frame_bridge.py",
        "beadhive/frame_bridge_runtime.py",
    } <= shipped
    assert "beadhive/remote_gateway.py" not in shipped
    assert "beadhive/remote_gateway_runtime.py" not in shipped
    assert parser["console_scripts"]["beadhive-frame-bridge"] == (
        "beadhive.bootstrap.frame_bridge:main"
    )
    assert "beadhive-gateway" not in parser["console_scripts"]


@pytest.mark.reads_repo(paths=["src/beadhive/frame_bridge_runtime.py"])
def test_legacy_gateway_modules_and_environment_aliases_are_absent() -> None:
    assert not (ROOT / "src/beadhive/remote_gateway.py").exists()
    assert not (ROOT / "src/beadhive/remote_gateway_runtime.py").exists()

    runtime = (ROOT / "src/beadhive/frame_bridge_runtime.py").read_text(encoding="utf-8")
    assert "BEADHIVE_GATEWAY_JWKS_FILE" not in runtime
    assert "BEADHIVE_GATEWAY_SUBJECTS_FILE" not in runtime


def test_gateway_wire_identifiers_survive_the_component_rename() -> None:
    from beadhive import frame_bridge, gateway_read

    assert frame_bridge.CONTRACT_VERSION == "gateway.v1"
    assert gateway_read.CONTRACT_VERSION == "gateway.read.v1"
    assert frame_bridge.DEVELOPMENT_ISSUER == "https://rapid-snail-6758.clerk.accounts.dev"
