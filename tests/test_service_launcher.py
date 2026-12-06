"""bh-3n5p1h / bh-nopyf: generated units run bh through a stable path, never a versioned one."""

from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path

import pytest

from beadhive import daemon_platform, role, service_launcher
from beadhive import heartbeat_sender as sender

VERSIONED = "beadhive-9.9.9"


@pytest.fixture
def layout(tmp_path, monkeypatch):
    """A per-release virtualenv (``releases/beadhive-9.9.9``) reached through a stable
    ``local-bin`` of symlinks, the way ``~/.local/bin/bh`` reaches it, running as ``bh``."""
    release = tmp_path / "releases" / VERSIONED
    release_bin = release / "bin"
    release_bin.mkdir(parents=True)
    for name in ("python", "bh", "bh-host-daemon"):
        (release_bin / name).write_text("#!/bin/sh\n")
        (release_bin / name).chmod(0o755)
    stable = tmp_path / "local-bin"
    stable.mkdir()
    for name in ("bh", "bh-host-daemon"):
        (stable / name).symlink_to(release_bin / name)
    for name in (service_launcher.BIN_DIR_ENV, service_launcher.PATH_EXTRA_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", f"/home/op/.local/state/fnm_multishells/123_456/bin:{stable}")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BH_HOME", str(tmp_path / "home" / ".beadhive"))
    monkeypatch.setattr(sys, "executable", str(release_bin / "python"))
    monkeypatch.setattr(sys, "prefix", str(release))
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "heartbeat_sender.py")])
    return stable, release


def _unit_text(platform: str) -> str:
    if platform == "launchd":
        return "".join(
            repr(plistlib.loads(unit.content)) for unit in sender.units(platform, None, None)
        )
    return "".join(unit.content.decode() for unit in sender.units(platform, None, None))


@pytest.mark.parametrize("platform", ["systemd", "launchd"])
def test_regenerated_heartbeat_units_name_the_stable_entry_point(layout, platform):
    stable, _release = layout
    text = _unit_text(platform)
    assert VERSIONED not in text, "a versioned interpreter or install path was written"
    assert sys.executable not in text
    assert "fnm_multishells" not in text, "the installing shell's PATH leaked (bh-nopyf)"
    assert str(stable / "bh") in text
    if platform == "launchd":
        payloads = sender.launchd_payloads()
        beat = payloads[f"{sender.LAUNCHD_BEAT}.plist"]
        assert beat["ProgramArguments"] == [
            str(stable / "bh"),
            "_service",
            "heartbeat-sender",
            "beat",
        ]
        assert beat["EnvironmentVariables"]["PATH"].split(os.pathsep)[0] == str(stable)


def test_argv0_entry_point_wins_and_is_not_resolved(layout, monkeypatch):
    stable, _release = layout
    monkeypatch.setattr(sys, "argv", [str(stable / "bh"), "host", "daemon", "install"])
    found = service_launcher.entry("bh-host-daemon", which=lambda _name: None)
    assert found == service_launcher.Entry(str(stable / "bh-host-daemon"), "argv0")


def test_path_entry_from_another_install_is_not_used(layout, tmp_path, capsys):
    other = tmp_path / "other" / "bh"
    other.parent.mkdir()
    other.write_text("#!/bin/sh\n")
    assert service_launcher.entry("bh", which=lambda _name: str(other)) is None
    # The last resort is the install's own bin, and saying so on stderr.
    service_launcher._WARNED.clear()
    argv = service_launcher.service_argv("heartbeat-sender", which=lambda _name: str(other))
    assert argv[0] == str(Path(sys.executable).with_name("bh"))
    assert "no stable entry point found" in capsys.readouterr().err


def test_rust_front_door_on_path_is_stable(layout, tmp_path):
    shim_dir = tmp_path / "shim-bin"
    shim_dir.mkdir()
    (shim_dir / "bh").write_bytes(b"\x7fELF" + b"\0" * 60)
    found = service_launcher.entry("bh", which=lambda _name: str(shim_dir / "bh"))
    assert found == service_launcher.Entry(str(shim_dir / "bh"), "path")


def test_explicit_bin_dir_wins(layout, monkeypatch):
    monkeypatch.setenv(service_launcher.BIN_DIR_ENV, "/srv/bh/current/bin")
    assert service_launcher.entry("bh") == service_launcher.Entry("/srv/bh/current/bin/bh", "env")
    assert service_launcher.service_argv("heartbeat-sender") == [
        "/srv/bh/current/bin/bh",
        "_service",
        "heartbeat-sender",
    ]


def test_explicit_python_keeps_the_legacy_form():
    assert service_launcher.service_argv("heartbeat-sender", python="/x/python") == [
        "/x/python",
        "-m",
        "beadhive.heartbeat_sender",
    ]


def test_unit_path_is_deterministic_with_explicit_extras():
    environ = {service_launcher.PATH_EXTRA_ENV: os.pathsep.join(["/opt/tools", "", "/usr/bin"])}
    linux = service_launcher.unit_path("/stable", environ=environ, platform="linux")
    assert linux.split(os.pathsep) == [
        "/stable",
        "/opt/tools",
        "/usr/bin",
        "/usr/local/bin",
        "/bin",
    ]
    mac = service_launcher.unit_path("/stable", environ={}, platform="darwin")
    assert mac.split(os.pathsep)[:2] == ["/stable", "/opt/homebrew/bin"]


def test_daemon_binary_is_the_stable_entry_point(layout, monkeypatch):
    stable, _release = layout
    monkeypatch.setattr(sys, "argv", [str(stable / "bh"), "host", "daemon", "install"])
    assert daemon_platform._default_daemon_argv() == [str(stable / "bh-host-daemon")]


@pytest.mark.parametrize("started_as", ["stable-bh", "python-m"])
def test_mac_release_env_with_only_a_bh_link_runs_the_daemon_through_it(
    layout, monkeypatch, capsys, started_as
):
    """macOS release env: ``~/.local/bin`` links only ``bh`` into a versioned env that also has
    ``bh-host-daemon``. The daemon unit must not name the versioned one (bh-3n5p1h review)."""
    stable, release = layout
    (stable / "bh-host-daemon").unlink()
    if started_as == "stable-bh":
        monkeypatch.setattr(sys, "argv", [str(stable / "bh"), "host", "daemon", "install"])
    argv = daemon_platform._default_daemon_argv()
    assert argv == [str(stable / "bh"), "_service", "host-daemon"]
    assert not any(VERSIONED in part for part in argv)
    assert "no stable entry point" not in capsys.readouterr().err


def test_service_verb_runs_the_host_daemon_without_arguments(monkeypatch, capsys):
    from beadhive import host_daemon_entrypoint

    started = []
    monkeypatch.setattr(host_daemon_entrypoint, "main", lambda: started.append(True))
    assert service_launcher.run_service(["host-daemon"]) == 0
    assert started == [True]
    assert service_launcher.run_service(["host-daemon", "--port", "1"]) == 2
    assert started == [True]


def test_role_bin_dir_is_not_resolved(layout, monkeypatch):
    stable, _release = layout
    monkeypatch.setattr(sys, "argv", [str(stable / "bh")])
    assert role._bh_bin_dir() == stable


def test_service_verb_runs_the_module_and_records_its_version(layout, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(sender, "main", lambda argv: calls.append(argv) or 0)
    assert service_launcher.run_service(["heartbeat-sender", "beat"]) == 0
    assert calls == [["beat"]]
    records = Path(os.environ["BH_HOME"]) / "processes" / "heartbeat-beat.json"
    assert records.is_file()
    assert service_launcher.run_service(["nope"]) == 2
    assert "heartbeat-sender" in capsys.readouterr().err


def test_entrypoint_selects_the_service_verb_before_the_command_tree(monkeypatch):
    from beadhive import cli_entrypoint

    seen = []
    monkeypatch.setattr(service_launcher, "run_service", lambda argv: seen.append(argv) or 3)
    monkeypatch.setattr(sys, "argv", ["bh", "_service", "heartbeat-sender", "status"])
    with pytest.raises(SystemExit) as exited:
        cli_entrypoint.main()
    assert exited.value.code == 3
    assert seen == [["heartbeat-sender", "status"]]
