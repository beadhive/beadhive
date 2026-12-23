"""The flake's channel bundles and `--verify-bh` (release-channels ADR Decisions 2-3; bh-6wfosk.3).

`packages.<system>.stable` and `.latest` each carry the Rust `bh` stamped with the output's name and
that channel's toolchain. `scripts/check-channel-toolchain.py --verify-bh` builds `.#<channel>` at
the tag and checks its `bh`, its stamp and its `bd`; a tag from before the bundles still builds
`.#bh`. The real builds run in `checks.<system>.channel-bundles` and in the release workflows;
these tests pin the flake's structure and the check's decisions.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check-channel-toolchain.py"
SPEC = importlib.util.spec_from_file_location("channel_toolchain_bundles", SCRIPT)
assert SPEC and SPEC.loader
POLICY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLICY)

CHANNELS = ("stable", "latest")
SHA = "a" * 40


def _flake() -> str:
    return POLICY._nix_code((ROOT / "flake.nix").read_text())


@pytest.mark.reads_repo(paths=["flake.nix"])
def test_the_flake_has_both_bundles_each_stamped_with_its_own_name() -> None:
    assert POLICY.channel_bundles(_flake(), "flake.nix") == set(CHANNELS)


@pytest.mark.reads_repo(paths=["flake.nix"])
def test_each_bundle_carries_the_stamped_native_bh_and_a_toolchain() -> None:
    flake = _flake()
    bundle = re.search(
        r"channelBundleFor\s*=\s*channel:\s*toolchain:\s*pkgs:(.*?)\n\s*\};", flake, re.S
    )
    assert bundle, "channelBundleFor is missing"
    assert "bhNativeWith { releaseChannel = channel; } pkgs" in bundle.group(1)
    assert "++ toolchain" in bundle.group(1)
    # The stamp is written into the installed package, where install_plane reads it.
    assert 'beadhive/RELEASE_CHANNEL"' in (ROOT / "flake.nix").read_text()
    # bh-native and packages.bh stay unstamped: only the channel outputs stamp.
    assert re.search(r"bhNativeFor\s*=\s*bhNativeWith\s*\{\s*\}\s*;", flake)
    assert re.search(r"bh-native\s*=\s*bhNativeFor pkgs;", flake)


@pytest.mark.reads_repo(paths=["flake.nix"])
def test_default_stays_the_toolchain_without_bh() -> None:
    """ADR OD6 (a): `#default` is the stable toolchain a profile upgrades, not a bundle."""
    default = re.search(r"\n\s*default\s*=\s*(.*?);\n", _flake(), re.S)
    assert default and "channelBundleFor" not in default.group(1)


@pytest.mark.reads_repo(paths=["flake.nix"])
def test_the_flake_checks_both_bundles_offline() -> None:
    flake = _flake()
    assert "channel-bundles = pkgs.runCommand" in flake
    assert '[ "stable" "latest" ]' in flake


@pytest.mark.parametrize(
    ("text", "error"),
    [
        (
            '  stable = channelBundleFor "latest" x;\n  latest = channelBundleFor "latest" x;\n',
            "own",
        ),
        ('  stable = channelBundleFor "stable" x;\n', "none for latest"),
        ('  beta = channelBundleFor "beta" x;\n', "own name"),
        (
            '  stable = channelBundleFor "stable" x;\n  stable = channelBundleFor "stable" y;\n'
            '  latest = channelBundleFor "latest" x;\n',
            "twice",
        ),
    ],
)
def test_a_wrong_bundle_set_is_refused(text: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        POLICY.channel_bundles(text, "candidate")


def test_a_flake_before_the_bundles_has_none() -> None:
    assert POLICY.channel_bundles("  default = pkgs.buildEnv { };\n", "v0.49.8") == set()


def _bundle(tmp_path: Path, *, omit: str = "") -> Path:
    package = tmp_path / "bundle"
    (package / "bin").mkdir(parents=True)
    for name in ("bh", "bh-host-daemon", "beadhive-frame-bridge", "bd"):
        if name != omit:
            (package / "bin" / name).touch()
    return package


class _Fake:
    """`subprocess.run` for a tag at 0.51.0 whose bundle answers as configured."""

    def __init__(
        self, package: Path, *, flake: str, stamp: str, bd: str = "1.3.4", measured: str = ""
    ) -> None:
        self.package, self.flake, self.stamp, self.bd = package, flake, stamp, bd
        self.measured = measured  # the release-measurement check's stderr; non-empty fails it
        self.calls: list[tuple[list[str], dict[str, str] | None]] = []

    def read(self, root: Path, ref: str, path: str) -> str:
        return self.flake if path == "flake.nix" else '[project]\nversion = "0.51.0"'

    def run(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        env = kwargs.get("env")
        self.calls.append((argv, env if isinstance(env, dict) else None))
        if argv[0] == "git":
            out = SHA
        elif argv[:2] == ["nix", "eval"]:
            out = "x86_64-linux"
        elif argv[0] == "nix" and argv[-1].endswith(".release-measurement"):
            return subprocess.CompletedProcess(argv, int(bool(self.measured)), "", self.measured)
        elif argv[0] == "nix":
            out = str(self.package)
        elif argv[0].endswith("/bd"):
            out = f"bd version {self.bd} (7ef2fd05e)"
        elif argv[1:] == ["--version", "--json"]:
            out = json.dumps(
                {
                    "version": "0.51.0",
                    "release_channel": self.stamp if self.stamp in CHANNELS else None,
                    "release_channel_stamp": "stamped" if self.stamp in CHANNELS else "unknown",
                    "release_channel_raw": self.stamp,
                }
            )
        else:
            out = "0.51.0"
        return subprocess.CompletedProcess(argv, 0, out + "\n", "")


BUNDLED = '  stable = channelBundleFor "stable" x;\n  latest = channelBundleFor "latest" x;\n'


def _patch(monkeypatch: pytest.MonkeyPatch, fake: _Fake) -> None:
    monkeypatch.setattr(POLICY, "_read", fake.read)
    monkeypatch.setattr(POLICY.subprocess, "run", fake.run)


@pytest.mark.parametrize("channel", CHANNELS)
def test_verify_bh_builds_and_checks_the_channel_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    fake = _Fake(_bundle(tmp_path), flake=BUNDLED, stamp=channel)
    _patch(monkeypatch, fake)
    assert POLICY.verify_bh(tmp_path, "v0.51.0", channel=channel, beads="1.3.4") == "0.51.0"
    build = next(argv for argv, _ in fake.calls if argv[0] == "nix")
    assert build[:4] == ["nix", "build", "--no-link", "--print-out-paths"]
    assert build[-1] == f"git+file://{tmp_path}?rev={SHA}#{channel}"
    ran = [(argv[1:], env) for argv, env in fake.calls if argv[0].startswith(str(fake.package))]
    assert [argv for argv, _ in ran] == [["--version"], ["--version", "--json"], ["--version"]]
    # Only the bundle is on PATH, with a scratch HOME: the bundle must stand on its own.
    for _, env in ran:
        assert env is not None and env["PATH"] == str(fake.package / "bin")
        assert set(env) == {"PATH", "HOME"}


MEASURED = BUNDLED + "  release-measurement = pkgs.runCommand x;\n"


@pytest.mark.parametrize("channel", CHANNELS)
def test_verify_bh_builds_the_release_measurement_check_when_the_tag_defines_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    fake = _Fake(_bundle(tmp_path), flake=MEASURED, stamp=channel)
    _patch(monkeypatch, fake)
    assert POLICY.verify_bh(tmp_path, "v0.51.0", channel=channel, beads="1.3.4") == "0.51.0"
    assert fake.calls[-1][0] == [
        "nix",
        "build",
        "--no-link",
        f"git+file://{tmp_path}?rev={SHA}#checks.x86_64-linux.release-measurement",
    ]


def test_verify_bh_of_a_tag_without_the_check_does_not_build_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _Fake(_bundle(tmp_path), flake=BUNDLED, stamp="latest")
    _patch(monkeypatch, fake)
    POLICY.verify_bh(tmp_path, "v0.51.0", channel="latest", beads="1.3.4")
    assert not [argv for argv, _ in fake.calls if "release-measurement" in argv[-1]]


def test_verify_bh_refuses_a_bundle_that_measures_another_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = "beadhive/assets/guides/setup/scripts/preflight.sh"
    stderr = (
        "packages.latest: measures a different release than beadhive-0.51.0-py3-none-any.whl\n"
        f"  {script}: installed bytes differ from the wheel's\n"
    )
    _patch(monkeypatch, _Fake(_bundle(tmp_path), flake=MEASURED, stamp="latest", measured=stderr))
    with pytest.raises(ValueError, match="release-measurement failed") as refused:
        POLICY.verify_bh(tmp_path, "v0.51.0", channel="latest", beads="1.3.4")
    assert f"{script}: installed bytes differ" in str(refused.value)


@pytest.mark.reads_repo(paths=["flake.nix"])
def test_the_flake_holds_every_beadhive_output_to_the_wheels_measurement() -> None:
    """bh-ppkfrd: no shebang patching of the beadhive package, and a check that proves it."""
    flake = _flake()
    assert POLICY._RELEASE_MEASUREMENT.search(flake)
    assert re.search(
        r"beadhive = prev\.beadhive\.overrideAttrs.*?dontPatchShebangs = true;", flake, re.S
    )
    check = re.search(r"release-measurement = let(.*?)\n\s*\);", flake, re.S)
    assert check, "the release-measurement check is missing"
    assert "./scripts/release-parity.py" in check.group(1)
    assert "self.packages.${system}.bh.beadhiveWheel" in check.group(1)
    for output in ("bh", "bh-native", "stable", "latest"):
        assert re.search(rf"\n\s*{output} = self\.packages\.\$\{{system\}}\.", check.group(1))


def test_verify_bh_refuses_a_bundle_stamped_for_the_other_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, _Fake(_bundle(tmp_path), flake=BUNDLED, stamp="latest"))
    with pytest.raises(ValueError, match="stamped 'latest', expected 'stable'"):
        POLICY.verify_bh(tmp_path, "v0.51.0", channel="stable", beads="1.3.4")


def test_verify_bh_refuses_an_unstamped_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, _Fake(_bundle(tmp_path), flake=BUNDLED, stamp=""))
    with pytest.raises(ValueError, match="expected 'latest'"):
        POLICY.verify_bh(tmp_path, "v0.51.0", channel="latest", beads="1.3.4")


def test_verify_bh_refuses_a_bundle_whose_bd_is_not_the_checked_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch(monkeypatch, _Fake(_bundle(tmp_path), flake=BUNDLED, stamp="stable", bd="1.4.0"))
    with pytest.raises(ValueError, match="bd reports 1.4.0, expected 1.3.4"):
        POLICY.verify_bh(tmp_path, "v0.51.0", channel="stable", beads="1.3.4")


@pytest.mark.parametrize("missing", ["bh", "bd", "bh-host-daemon"])
def test_verify_bh_refuses_a_bundle_missing_an_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _patch(monkeypatch, _Fake(_bundle(tmp_path, omit=missing), flake=BUNDLED, stamp="stable"))
    with pytest.raises(ValueError, match=f"packages.stable omits {missing}"):
        POLICY.verify_bh(tmp_path, "v0.51.0", channel="stable", beads="1.3.4")


def test_verify_bh_of_a_tag_before_the_bundles_builds_packages_bh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _Fake(_bundle(tmp_path), flake="  default = pkgs.buildEnv { };\n", stamp="stable")
    _patch(monkeypatch, fake)
    assert POLICY.verify_bh(tmp_path, "v0.49.8", channel="stable", beads="1.3.4") == "0.51.0"
    build = next(argv for argv, _ in fake.calls if argv[0] == "nix")
    assert build[-1].endswith("#bh")


def test_the_cli_verifies_the_named_channels_bundle_with_the_checked_bd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr(POLICY, "check", lambda root, ref, *, channel: "1.3.4")

    def verify(root: Path, ref: str, *, channel: str | None, beads: str | None) -> str:
        seen.update(ref=ref, channel=channel, beads=beads)
        return "0.51.0"

    monkeypatch.setattr(POLICY, "verify_bh", verify)
    monkeypatch.setattr(
        "sys.argv",
        ["check-channel-toolchain.py", "--ref", "v0.51.0", "--channel", "latest", "--verify-bh"],
    )
    assert POLICY.main() == 0
    assert seen == {"ref": "v0.51.0", "channel": "latest", "beads": "1.3.4"}
