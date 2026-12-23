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


def test_rust_is_opt_in_and_needs_the_real_service_suite() -> None:
    assert not lane.parse([]).rust
    assert lane.parse(["--rust"]).rust
    only = lane.parse(["--rust-only"])
    assert only.rust and only.suite == ["real-service"]
    with pytest.raises(SystemExit):
        lane.parse(["--rust", "--suite", "integration"])
    with pytest.raises(SystemExit):
        lane.parse(["--rust-only", "--suite", "fence-canary"])
    inside = lane.parse(["--inside", "real-service", "--rust-only", "--log-dir", "x"])
    assert inside.rust_only and inside.suite is None
    command = lane.inside_command("real-service", only, Path("logs"), "1.4.0")
    assert command[-1] == "--rust-only"
    assert "--rust-only" not in lane.inside_command("real-service", lane.parse([]), Path("l"), "v")


def test_rust_groups_run_each_built_binary_ignored_one_at_a_time() -> None:
    assert lane.rust_groups({}) == []
    env = {lane.RUST_TESTS_ENV: os.pathsep.join(["/b/real_service", ""])}
    assert lane.rust_groups(env) == [
        ("real-service-rust-real_service", ["/b/real_service", "--ignored", "--test-threads", "1"])
    ]


def test_the_rust_build_names_the_real_service_executable_only() -> None:
    command = lane.rust_build_command(Path("/repo"))
    assert command[:2] == ["bash", "-c"]
    assert "rust-env.sh" in command[2] and "--no-run" in command[2] and "--locked" in command[2]
    assert f"--test {lane.RUST_TEST}" in command[2]
    messages = "\n".join(
        [
            "not json",
            '{"reason": "compiler-artifact", "target": {"name": "bd_api_v0_real_service"}, '
            '"executable": "/t/debug/deps/bd_api_v0_real_service-1"}',
            '{"reason": "compiler-artifact", "target": {"name": "beadhive"}, "executable": null}',
            '{"reason": "build-finished", "success": true}',
        ]
    )
    assert lane.rust_test_executables(messages) == [Path("/t/debug/deps/bd_api_v0_real_service-1")]


def test_production_bd_walks_past_the_lane_test_binary(tmp_path: Path) -> None:
    """bh-qnsuoj: in the lane `bd` on PATH is the test binary; the 1.3.x one is still findable."""
    production = _fake_bd(tmp_path / "prod", "1.3.4")
    test = _fake_bd(tmp_path / "next", "1.4.0")
    env = {"PATH": os.pathsep.join([str(test.parent), str(production.parent)])}
    assert bd_binary.production_bd(env) == str(test)  # unset: plain PATH lookup
    env[bd_binary.TEST_BD_ENV] = str(test)
    assert bd_binary.production_bd(env) == str(production)
    only_test = {"PATH": str(test.parent), bd_binary.TEST_BD_ENV: str(test)}
    assert bd_binary.production_bd(only_test) is None
