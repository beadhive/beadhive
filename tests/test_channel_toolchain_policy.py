"""Release channels refuse tags with an obsolete or ambiguous Beads toolchain."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check-channel-toolchain.py"
SPEC = importlib.util.spec_from_file_location("channel_toolchain_policy", SCRIPT)
assert SPEC and SPEC.loader
POLICY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLICY)


def _candidate(tmp_path: Path, *, metadata: object, flake_version: str = "1.3.4") -> Path:
    (tmp_path / "docker").mkdir()
    (tmp_path / "docker" / "toolchain-metadata.json").write_text(json.dumps(metadata))
    (tmp_path / "flake.nix").write_text(
        'beadsReleaseAssets = { x86_64-linux.asset = "beads_'
        f'{flake_version}_linux_amd64.tar.gz"; }};\n'
        "beadsRelease = pkgs: let release = {}; in pkgs.stdenvNoCC.mkDerivation {\n"
        '  pname = "beads";\n'
        f'  version = "{flake_version}";\n'
        '  src = pkgs.fetchurl { url = "https://github.com/gastownhall/beads/releases/download/'
        f'v{flake_version}/${{release.asset}}"; }};\n'
        "};\n"
        'doltReleaseCommit = "unused";\n'
        "toolchainFor = pkgs: [\n"
        "  (beadsRelease pkgs)\n"
        "];\n"
    )
    return tmp_path


@pytest.mark.reads_repo(paths=["docker/toolchain-metadata.json", "flake.nix"])
def test_current_release_candidate_is_channel_eligible() -> None:
    assert POLICY.check(ROOT, channel="stable") == "1.3.4"
    assert POLICY.check(ROOT, channel="latest") == "1.3.4"


@pytest.mark.parametrize("version", ["1.2.99", "1.3.4-rc.1", "dev", ""])
def test_old_prerelease_or_malformed_beads_is_refused(tmp_path: Path, version: str) -> None:
    root = _candidate(tmp_path, metadata=[{"name": "bd", "package": "beads", "version": version}])
    with pytest.raises(ValueError):
        POLICY.check(root, channel="latest")


def test_metadata_must_agree_with_the_flake(tmp_path: Path) -> None:
    root = _candidate(
        tmp_path,
        metadata=[{"name": "bd", "package": "beads", "version": "1.3.5"}],
        flake_version="1.3.4",
    )
    with pytest.raises(ValueError, match="disagrees"):
        POLICY.check(root, channel="latest")


def test_artifact_and_toolchain_are_bound_to_the_qualified_derivation(tmp_path: Path) -> None:
    root = _candidate(
        tmp_path,
        metadata=[{"name": "bd", "package": "beads", "version": "1.3.4"}],
    )
    flake = (root / "flake.nix").read_text()
    (root / "flake.nix").write_text(flake.replace("beads_1.3.4_", "beads_1.2.0_"))
    with pytest.raises(ValueError, match="assets"):
        POLICY.check(root, channel="latest")

    (root / "flake.nix").write_text(flake.replace("(beadsRelease pkgs)", "pkgs.beads"))
    with pytest.raises(ValueError, match="toolchain"):
        POLICY.check(root, channel="latest")


def test_comments_and_strings_cannot_spoof_structural_binding(tmp_path: Path) -> None:
    root = _candidate(
        tmp_path,
        metadata=[{"name": "bd", "package": "beads", "version": "1.3.4"}],
    )
    valid = (root / "flake.nix").read_text()
    expected_url = (
        'url = "https://github.com/gastownhall/beads/releases/download/v1.3.4/${release.asset}";'
    )
    stale_url = expected_url.replace("v1.3.4", "v1.2.0")
    (root / "flake.nix").write_text(valid.replace(expected_url, f"{stale_url} # {expected_url}"))
    with pytest.raises(ValueError, match="URL"):
        POLICY.check(root, channel="latest")

    active_asset = 'asset = "beads_1.3.4_linux_amd64.tar.gz";'
    stale_asset = 'asset = "beads_1.2.0_linux_amd64.tar.gz";'
    (root / "flake.nix").write_text(
        valid.replace(active_asset, f"{stale_asset} /* {active_asset} */")
    )
    with pytest.raises(ValueError, match="assets"):
        POLICY.check(root, channel="latest")

    (root / "flake.nix").write_text(
        valid.replace("(beadsRelease pkgs)", "pkgs.beads # (beadsRelease pkgs)")
    )
    with pytest.raises(ValueError, match="toolchain"):
        POLICY.check(root, channel="latest")


def test_ref_reads_the_tag_tree_instead_of_the_working_tree(tmp_path: Path) -> None:
    root = _candidate(
        tmp_path,
        metadata=[{"name": "bd", "package": "beads", "version": "1.3.4"}],
    )
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True
    )
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(root), "add", "flake.nix", "docker/toolchain-metadata.json"], check=True
    )
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "eligible"], check=True)
    subprocess.run(["git", "-C", str(root), "tag", "eligible"], check=True)
    (root / "docker" / "toolchain-metadata.json").write_text("[]")

    assert POLICY.check(root, "eligible", channel="stable") == "1.3.4"


@pytest.mark.parametrize(
    "metadata",
    [[], [{"name": "dolt", "package": "dolt", "version": "2.3.5"}]],
)
def test_missing_beads_row_is_refused(tmp_path: Path, metadata: object) -> None:
    root = _candidate(tmp_path, metadata=metadata)
    with pytest.raises(ValueError, match="exactly one bd"):
        POLICY.check(root, channel="latest")


def test_tagged_nix_bh_must_exist_and_match_project_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "package"
    (package / "bin").mkdir(parents=True)
    for name in ("bh", "bh-host-daemon", "beadhive-frame-bridge"):
        (package / "bin" / name).touch()
    monkeypatch.setattr(POLICY, "_read", lambda root, ref, path: '[project]\nversion = "0.20.2"')
    observed: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        observed.append(argv)
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 0, "a" * 40 + "\n", "")
        if argv[0] == "nix":
            return subprocess.CompletedProcess(argv, 0, str(package) + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "0.20.2\n", "")

    monkeypatch.setattr(POLICY.subprocess, "run", run)
    assert POLICY.verify_bh(tmp_path, "v0.20.2") == "0.20.2"
    assert observed[1][0:4] == ["nix", "build", "--no-link", "--print-out-paths"]
    assert observed[1][-1].endswith("?rev=" + "a" * 40 + "#bh")

    (package / "bin" / "bh-host-daemon").unlink()
    with pytest.raises(ValueError, match="omits bh-host-daemon"):
        POLICY.verify_bh(tmp_path, "v0.20.2")
    (package / "bin" / "bh-host-daemon").touch()

    def wrong_version(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        result = run(argv, **kwargs)
        if argv[0] == str(package / "bin" / "bh"):
            return subprocess.CompletedProcess(argv, 0, "0.20.1\n", "")
        return result

    monkeypatch.setattr(POLICY.subprocess, "run", wrong_version)
    with pytest.raises(ValueError, match="reports '0.20.1'"):
        POLICY.verify_bh(tmp_path, "v0.20.2")


def _channel_candidate(tmp_path: Path, version: str) -> Path:
    return _candidate(
        tmp_path,
        metadata=[{"name": "bd", "package": "beads", "version": version}],
        flake_version=version,
    )


@pytest.mark.parametrize(
    ("channel", "version", "eligible"),
    [
        # The global floor is 1.3.4 (release-channels ADR, OD5) on both channels.
        ("stable", "1.3.0", False),
        ("stable", "1.3.3", False),
        ("stable", "1.3.4", True),
        ("stable", "1.3.10", True),
        # stable never takes bd 1.4.x (Decision 2).
        ("stable", "1.4.0", False),
        ("stable", "2.0.0", False),
        ("latest", "1.3.0", False),
        ("latest", "1.3.3", False),
        ("latest", "1.3.4", True),
        # latest's 1.4.0 rules are bh-6u4a3q's; until then it takes anything at the floor or above.
        ("latest", "1.4.0", True),
        ("latest", "2.0.0", True),
    ],
)
def test_each_channel_applies_its_own_bd_floors(
    tmp_path: Path, channel: str, version: str, eligible: bool
) -> None:
    root = _channel_candidate(tmp_path, version)
    if eligible:
        assert POLICY.check(root, channel=channel) == version
    else:
        with pytest.raises(ValueError, match=f"{channel} channel"):
            POLICY.check(root, channel=channel)


def test_an_unknown_channel_is_refused(tmp_path: Path) -> None:
    root = _channel_candidate(tmp_path, "1.3.4")
    with pytest.raises(ValueError, match="unknown release channel"):
        POLICY.check(root, channel="beta")


def test_the_cli_requires_a_channel_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _channel_candidate(tmp_path, "1.4.0")
    monkeypatch.setattr("sys.argv", ["check-channel-toolchain.py", "--root", str(root)])
    with pytest.raises(SystemExit) as missing:
        POLICY.main()
    assert missing.value.code == 2
    assert "--channel" in capsys.readouterr().err

    monkeypatch.setattr(
        "sys.argv", ["check-channel-toolchain.py", "--root", str(root), "--channel", "stable"]
    )
    assert POLICY.main() == 1
    assert "not allowed on the stable channel" in capsys.readouterr().err

    monkeypatch.setattr(
        "sys.argv", ["check-channel-toolchain.py", "--root", str(root), "--channel", "latest"]
    )
    assert POLICY.main() == 0
    assert capsys.readouterr().out == "latest channel toolchain eligible: Beads 1.4.0 (>= 1.3.4)\n"
