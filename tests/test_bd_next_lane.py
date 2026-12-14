"""The bd test lane's harness seam and driver (bh-2jtgy2): no network, no real bd, no store."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from scripts import test_bd_next as lane

from harness import bd_binary

# The lane reads its pin from the manifest and names real test files.
pytestmark = pytest.mark.reads_repo(paths=["scripts/toolchain.toml", "tests/**"])


def _fake_bd(directory: Path, version: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "bd"
    path.write_text(f"#!/bin/sh\necho 'bd version {version} (fake)'\n")
    path.chmod(0o755)
    return path


def test_unset_means_the_production_bd_on_path(tmp_path: Path) -> None:
    production = _fake_bd(tmp_path / "prod", "1.3.4")
    env = {"PATH": str(production.parent)}
    assert bd_binary.configured(env) is None
    assert bd_binary.activate(env) is None and env["PATH"] == str(production.parent)
    assert bd_binary.bd_executable(env) == str(production)


def test_activate_puts_the_test_binary_first_on_path(tmp_path: Path) -> None:
    production = _fake_bd(tmp_path / "prod", "1.3.4")
    test = _fake_bd(tmp_path / "lib" / "bd-test-1.4.0", "1.4.0")
    env = {"PATH": str(production.parent), bd_binary.TEST_BD_ENV: str(test)}
    assert bd_binary.bd_executable(env) == str(test)
    assert bd_binary.activate(env) == test
    found = shutil.which("bd", path=env["PATH"])
    assert found is not None and Path(found).resolve() == test.resolve()
    before = env["PATH"]
    assert bd_binary.activate(env) == test and env["PATH"] == before  # idempotent (xdist workers)


@pytest.mark.parametrize("value", ["relative/bd", "/nonexistent/bd"])
def test_an_unusable_test_binary_is_refused_never_replaced(value: str) -> None:
    with pytest.raises(bd_binary.BdTestBinaryUnusable):
        bd_binary.activate({"PATH": os.defpath, bd_binary.TEST_BD_ENV: value})


def test_the_lane_reads_its_binary_from_the_manifest_entry(tmp_path: Path) -> None:
    tool = lane.manifest_tool()
    assert tool["version"] == "1.4.0"
    default = lane.default_binary(tool, {"BH_TEST_BD_PREFIX": str(tmp_path)})
    assert default == tmp_path / "bd-test-1.4.0" / "bd"
    with pytest.raises(lane.LaneError, match="install_toolchain.py --tool bd-test"):
        lane.resolve_binary(tool, {"BH_TEST_BD_PREFIX": str(tmp_path)})
    _fake_bd(default.parent, "1.4.0")
    assert lane.resolve_binary(tool, {"BH_TEST_BD_PREFIX": str(tmp_path)}) == default
    assert lane.version_matches(lane.bd_version(default), "1.4.0")
    assert not lane.version_matches("bd version 1.4.01", "1.4.0")


def test_the_inside_half_refuses_to_run_unfenced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lane, "port_refuses", lambda port: True)
    monkeypatch.setattr(lane, "LIVE_DATA_DIRS", ())
    problems = lane.isolation_problems({"BH_TEST_BD_LIVE_PORTS": "3308"})
    assert any("BH_HERMETIC_FENCE" in p for p in problems)
    monkeypatch.setattr(lane, "port_refuses", lambda port: port != 3308)
    problems = lane.isolation_problems({"BH_HERMETIC_FENCE": "1"})
    assert problems == ["127.0.0.1:3308 (a live Dolt server port) accepts connections"]
    problems = lane.isolation_problems({"BH_HERMETIC_FENCE": "1", "BD_ALLOW_MIGRATE": "1"})
    assert any("BD_ALLOW_MIGRATE" in p for p in problems)
    args = lane.parse(["--inside", "real-service", "--log-dir", "x"])
    monkeypatch.delenv("BH_HERMETIC_FENCE", raising=False)
    with pytest.raises(lane.LaneError, match="refusing to run outside"):
        lane.run_inside(args)


def test_suites_select_real_bd_tests_and_cap_workers() -> None:
    groups = dict(lane.pytest_groups("real-service", "core"))
    assert all("real_service" in argv for argv in groups.values())
    core = dict(lane.pytest_groups("integration", "core"))["integration-root"]
    assert set(lane.INTEGRATION_CORE) <= set(core) and "tests" not in core
    assert dict(lane.pytest_groups("integration", "all"))["integration-root"][0] == "tests"
    assert "fence_canary" in dict(lane.pytest_groups("fence-canary", "core"))["fence-canary"]
    for path in lane.INTEGRATION_CORE:
        assert (lane.ROOT / path).is_file(), path
    with pytest.raises(SystemExit):
        lane.parse(["--workers", "5"])
