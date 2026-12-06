"""The artifact set a release publishes (ADR A12, bh-3f1xw5)."""

from __future__ import annotations

from beadhive.release_artifacts import TARGETS, expected_artifacts


def _by_kind(version: str, kind: str):
    return [a for a in expected_artifacts(version) if a.kind == kind]


def test_one_pure_wheel_one_sdist_and_three_of_each_per_target_artifact() -> None:
    arts = expected_artifacts("1.2.3")
    assert [a.kind for a in arts].count("wheel-pure") == 1
    assert [a.kind for a in arts].count("sdist") == 1
    assert sorted(a.target for a in arts if a.kind == "wheel") == sorted(TARGETS)
    assert sorted(a.target for a in arts if a.kind == "shim-archive") == sorted(TARGETS)


def test_targets_are_the_three_supported_ones_and_not_intel_macos() -> None:
    assert set(TARGETS) == {
        "x86_64-unknown-linux-gnu",
        "aarch64-unknown-linux-gnu",
        "aarch64-apple-darwin",
    }


def test_platform_wheels_match_any_manylinux_level_but_only_their_architecture() -> None:
    wheels = {a.target: a for a in _by_kind("1.2.3", "wheel")}
    x86 = wheels["x86_64-unknown-linux-gnu"]
    arm = wheels["aarch64-unknown-linux-gnu"]
    mac = wheels["aarch64-apple-darwin"]
    assert x86.matches("beadhive-1.2.3-py3-none-manylinux_2_28_x86_64.whl")
    assert x86.matches("beadhive-1.2.3-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl")
    assert not x86.matches("beadhive-1.2.3-py3-none-manylinux_2_28_aarch64.whl")
    assert arm.matches("beadhive-1.2.3-py3-none-manylinux_2_28_aarch64.whl")
    assert mac.matches("beadhive-1.2.3-py3-none-macosx_11_0_arm64.whl")
    assert not mac.matches("beadhive-1.2.3-py3-none-macosx_10_12_x86_64.whl")


def test_names_carry_the_version_and_the_wheel_does_not_match_another_version() -> None:
    pure = _by_kind("1.2.3", "wheel-pure")[0]
    assert pure.matches("beadhive-1.2.3-py3-none-any.whl")
    assert not pure.matches("beadhive-1.2.4-py3-none-any.whl")
    assert _by_kind("1.2.3", "sdist")[0].pattern == "beadhive-1.2.3.tar.gz"


def test_shim_archives_follow_cargo_dist_naming_without_a_version() -> None:
    names = {a.pattern for a in _by_kind("1.2.3", "shim-archive")}
    assert "beadhive-x86_64-unknown-linux-gnu.tar.xz" in names
    assert not any("1.2.3" in n for n in names)


def test_the_github_release_carries_the_installer_and_the_checksum_list_once() -> None:
    arts = expected_artifacts("1.2.3")
    assert [a.pattern for a in arts if a.kind == "shim-installer"] == ["beadhive-installer.sh"]
    assert [a.pattern for a in arts if a.kind == "shim-checksums"] == ["sha256.sum"]
    assert len(arts) == 13


def test_the_github_release_carries_one_homebrew_bottle_per_target() -> None:
    bottles = {a.target: a for a in _by_kind("1.2.3", "shim-bottle")}
    assert set(bottles) == set(TARGETS)
    assert (
        bottles["x86_64-unknown-linux-gnu"].pattern == "beadhive-1.2.3.x86_64_linux.bottle.tar.gz"
    )
    assert (
        bottles["aarch64-unknown-linux-gnu"].pattern == "beadhive-1.2.3.arm64_linux.bottle.tar.gz"
    )
    assert bottles["aarch64-apple-darwin"].pattern == "beadhive-1.2.3.arm64_sonoma.bottle.tar.gz"
    sdist = _by_kind("1.2.3", "sdist")[0]
    assert not any(sdist.matches(b.pattern) for b in bottles.values())
