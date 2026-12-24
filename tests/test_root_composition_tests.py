from __future__ import annotations

from pathlib import Path

import pytest
from scripts.root_composition_tests import (
    PACKAGE_TESTS,
    PROBE_TESTS,
    UnsafeRootCompositionPath,
    contract_tests,
    selected_tests,
    stateful_only,
    validate,
)


@pytest.mark.reads_repo(paths=["tests/contracts/**"])
def test_each_package_selection_includes_contracts_and_its_registered_tests() -> None:
    contracts = set(contract_tests())
    assert contracts
    for package, registered in PACKAGE_TESTS.items():
        selected = set(selected_tests(package))
        assert contracts <= selected, package
        assert set(registered) <= selected, package


def test_pinned_root_package_membership_sets_stay_registered() -> None:
    # Reads PACKAGE_TESTS only. The import scan (direct_package_tests) is covered by
    # `scripts/root_composition_tests.py --validate-only` in the stateful recipe.
    assert "beadhive-pants" not in PACKAGE_TESTS  # removed with the package (bh-l9c12c)
    assert {
        "tests/test_bd_cli.py",
        "tests/test_bd_cli_boundary.py",
        "tests/test_beads_routing.py",
        "tests/test_guard_primary.py",
        "tests/test_merge_slot.py",
    } <= set(PACKAGE_TESTS["beadhive-bd-cli"])


def test_unregistered_direct_root_package_dependent_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "packages" / "beadhive-example"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text(
        '[project]\nname = "beadhive-example"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/beadhive_example"]\n'
    )
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_consumer.py").write_text("import beadhive_example\n")
    monkeypatch.setattr("scripts.root_composition_tests.PACKAGE_TESTS", {"beadhive-example": ()})

    with pytest.raises(SystemExit, match="direct root dependents lack PACKAGE_TESTS coverage"):
        validate(tmp_path)


@pytest.mark.parametrize(
    "packages_value",
    ('"src/beadhive_example"', "[]", "[1]"),
)
def test_malformed_wheel_packages_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, packages_value: str
) -> None:
    package = tmp_path / "packages" / "beadhive-example"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text(
        '[project]\nname = "beadhive-example"\n'
        f"[tool.hatch.build.targets.wheel]\npackages = {packages_value}\n"
    )
    (tmp_path / "tests").mkdir()
    monkeypatch.setattr("scripts.root_composition_tests.PACKAGE_TESTS", {"beadhive-example": ()})

    with pytest.raises(SystemExit, match="wheel.packages must be a non-empty list of paths"):
        validate(tmp_path)


@pytest.mark.reads_repo(paths=["tests/contracts/**"])
def test_registered_test_path_rejects_shell_unsafe_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(PACKAGE_TESTS, "unsafe-package", ("tests/unsafe name.py",))

    with pytest.raises(UnsafeRootCompositionPath, match="unsafe for shell expansion"):
        selected_tests("unsafe-package")


def test_discovered_contract_path_rejects_shell_unsafe_names(tmp_path: Path) -> None:
    contracts = tmp_path / "tests" / "contracts"
    contracts.mkdir(parents=True)
    (contracts / "test_unsafe name.py").write_text("def test_placeholder(): pass\n")

    with pytest.raises(UnsafeRootCompositionPath, match="unsafe for shell expansion"):
        selected_tests(root=tmp_path)


@pytest.mark.reads_repo(paths=["tests/contracts/**"])
def test_stateful_only_drops_registered_root_composition_tests() -> None:
    """`just stateful-probe` names its paths, which pytest never `--ignore`s (bh-k4g7z0)."""
    registered = selected_tests()[0]
    assert registered not in PROBE_TESTS
    assert stateful_only([registered, "tests/test_private_path_policy.py"]) == (
        "tests/test_private_path_policy.py",
    )
    with pytest.raises(UnsafeRootCompositionPath):
        stateful_only(["tests/test_$(x).py"])


@pytest.mark.reads_repo(paths=["tests/contracts/**"])
def test_stateful_only_keeps_the_raw_bd_boundary_and_its_lane_still_runs_it() -> None:
    """The probe runs the boundary test at check; root-composition runs it as before (bh-bw4s3b)."""
    boundary = "tests/test_bd_cli_boundary.py"

    assert stateful_only([boundary, "tests/test_bd_cli.py"]) == (boundary,)
    assert boundary in selected_tests()
    assert boundary in selected_tests("beadhive-bd-cli")
