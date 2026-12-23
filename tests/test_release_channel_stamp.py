"""The release-channel stamp bh reads (release-channels ADR Decision 3; bh-6wfosk.3).

The flake's channel outputs write `stable` or `latest` to `beadhive/RELEASE_CHANNEL`; every other
build is unstamped, and a stamp naming anything else is unknown (treated as unstamped, reported by
`bh doctor`). `bh --version --json` and the doctor Install section show it. Both stamped shapes,
`stable` and `latest`, are exercised through every reader.
"""

from __future__ import annotations

import functools
import importlib.metadata
import json
from pathlib import Path

import pytest

from beadhive import cli_entrypoint, doctor, install_plane

CHANNELS = ("stable", "latest")


def _package(tmp_path: Path, stamp: str | bytes | None) -> Path:
    package = tmp_path / "beadhive"
    package.mkdir()
    if isinstance(stamp, bytes):
        (package / install_plane.RELEASE_CHANNEL_STAMP).write_bytes(stamp)
    elif stamp is not None:
        (package / install_plane.RELEASE_CHANNEL_STAMP).write_text(stamp)
    return package


def _stamp_at(monkeypatch: pytest.MonkeyPatch, package: Path) -> None:
    real = install_plane.release_channel
    monkeypatch.setattr(
        install_plane, "release_channel", functools.partial(real, package_dir=package)
    )


@pytest.mark.parametrize("channel", CHANNELS)
def test_a_stamped_build_reports_its_channel(tmp_path: Path, channel: str) -> None:
    # The flake writes the word and a newline (`printf '%s\n'`).
    info = install_plane.release_channel(_package(tmp_path, f"{channel}\n"))
    assert info == {
        "release_channel": channel,
        "release_channel_stamp": install_plane.STAMPED,
        "release_channel_raw": channel,
    }
    assert install_plane.describe_release_channel(info) == f"release channel: {channel}"


def test_a_build_without_the_stamp_is_unstamped(tmp_path: Path) -> None:
    info = install_plane.release_channel(_package(tmp_path, None))
    assert info == {
        "release_channel": None,
        "release_channel_stamp": install_plane.UNSTAMPED,
        "release_channel_raw": None,
    }
    assert "unstamped" in install_plane.describe_release_channel(info)


@pytest.mark.parametrize("raw", ["beta", "Stable", "stable latest", ""])
def test_an_unknown_stamp_counts_as_unstamped_and_is_named(tmp_path: Path, raw: str) -> None:
    info = install_plane.release_channel(_package(tmp_path, raw))
    assert info["release_channel"] is None
    assert info["release_channel_stamp"] == install_plane.UNKNOWN_STAMP
    assert info["release_channel_raw"] == raw.strip()
    line = install_plane.describe_release_channel(info)
    assert line.startswith("⚠")
    assert repr(raw.strip()) in line
    assert "treated as unstamped" in line


def test_an_unreadable_stamp_is_unknown_and_never_raises(tmp_path: Path) -> None:
    info = install_plane.release_channel(_package(tmp_path, b"\xff\xfe"))
    assert info["release_channel"] is None
    assert info["release_channel_stamp"] == install_plane.UNKNOWN_STAMP
    assert info["release_channel_raw"] == "<unreadable: UnicodeDecodeError>"


@pytest.mark.reads_repo(paths=["src/beadhive/RELEASE_CHANNEL"])
def test_the_source_tree_carries_no_stamp() -> None:
    """Only the flake's channel outputs stamp; a checkout or a wheel built from it is unstamped."""
    assert not (Path(install_plane.__file__).parent / install_plane.RELEASE_CHANNEL_STAMP).exists()
    assert install_plane.release_channel()["release_channel_stamp"] == install_plane.UNSTAMPED


def test_the_channel_is_not_configurable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Decision 3: no environment variable or config key sets the channel."""
    for name in ("BH_RELEASE_CHANNEL", "RELEASE_CHANNEL", "BEADHIVE_RELEASE_CHANNEL"):
        monkeypatch.setenv(name, "stable")
    monkeypatch.chdir(tmp_path)
    (tmp_path / install_plane.RELEASE_CHANNEL_STAMP).write_text("stable\n")
    assert install_plane.release_channel(_package(tmp_path, None))["release_channel"] is None


def _run_entrypoint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str
) -> str:
    monkeypatch.setattr(cli_entrypoint.sys, "argv", ["bh", *argv])
    cli_entrypoint.main()
    return capsys.readouterr().out


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("argv", [("--version", "--json"), ("--json", "--version"), ("-V", "-j")])
def test_version_json_carries_the_stamp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    channel: str,
    argv: tuple[str, ...],
) -> None:
    _stamp_at(monkeypatch, _package(tmp_path, f"{channel}\n"))
    out = json.loads(_run_entrypoint(monkeypatch, capsys, *argv))
    assert out == {
        "version": importlib.metadata.version("beadhive"),
        "release_channel": channel,
        "release_channel_stamp": "stamped",
        "release_channel_raw": channel,
    }


def test_version_json_of_an_unstamped_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stamp_at(monkeypatch, _package(tmp_path, None))
    out = json.loads(_run_entrypoint(monkeypatch, capsys, "--version", "--json"))
    assert out["release_channel"] is None
    assert out["release_channel_stamp"] == "unstamped"


def test_the_bare_version_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`bh --version` stays the one line the native `bh` and release checks compare."""
    _stamp_at(monkeypatch, _package(tmp_path, "stable\n"))
    out = _run_entrypoint(monkeypatch, capsys, "--version")
    assert out == importlib.metadata.version("beadhive") + "\n"


def test_a_json_flag_after_a_subcommand_is_not_the_version_json() -> None:
    assert cli_entrypoint._root_version_json(["--version", "--json"]) is True
    assert cli_entrypoint._root_version_json(["--version", "doctor", "--json"]) is False
    assert cli_entrypoint._root_version_json(["--version", "--", "--json"]) is False


@pytest.mark.parametrize("channel", CHANNELS)
def test_doctor_install_section_shows_the_channel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    channel: str,
) -> None:
    package = _package(tmp_path, f"{channel}\n")
    _stamp_at(monkeypatch, package)
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: package)
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: None)
    data = doctor._data_install({})
    assert data["release_channel"] == channel
    assert data["release_channel_stamp"] == "stamped"
    doctor._render_install(data)
    assert f"  release channel: {channel}\n" in capsys.readouterr().out


def test_doctor_reports_an_unknown_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    package = _package(tmp_path, "nightly\n")
    _stamp_at(monkeypatch, package)
    monkeypatch.setattr(doctor, "_running_pkg_dir", lambda: package)
    monkeypatch.setattr(doctor, "_source_pkg_dir", lambda cfg: None)
    data = doctor._data_install({})
    assert data["release_channel"] is None
    assert data["release_channel_stamp"] == "unknown"
    doctor._render_install(data)
    out = capsys.readouterr().out
    assert "⚠ release channel stamp 'nightly'" in out
