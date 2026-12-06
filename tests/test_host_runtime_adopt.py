"""``bh host runtime adopt`` / ``unadopt`` (bh-2x5kma; docs/HOST-RUNTIME.md, "Adoption").

Scratch trees only: ``$BH_HOME``, the unit directories, ``<bin>`` and ``~/.local/bin`` all live
under ``tmp_path``; ``systemctl`` and ``launchctl`` are a recording fixture, never run. Staging
and ``bh-host-launch switch`` are seams: the fake stage seals a release with dummy entry points,
the fake switch makes the first pointer and bootstraps the launcher as the native one does.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import (
    daemon_platform,
    daemon_supervisor,
    doctor,
    host_cli,
    host_daemon,
    host_runtime_adopt,
    host_runtime_reader,
    process_versions,
)

VERSION = "0.45.0"
NAMES = host_runtime_adopt.ENTRY_NAMES


class Commands:
    """Records every service-manager call; answers 0 unless told otherwise."""

    def __init__(self, answers: dict[tuple[str, ...], tuple[int, str, str]] | None = None):
        self.answers = answers or {}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: list[str], *, timeout: float = 5.0):
        del timeout
        self.calls.append(tuple(argv))
        code, out, err = self.answers.get(tuple(argv), (0, "", ""))
        return subprocess.CompletedProcess(argv, code, out, err)


class Host:
    """One scratch host: ``$BH_HOME``, unit dirs, ``<bin>``, ``~/.local/bin``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str):
        self.root = tmp_path
        self.home = tmp_path / "bh-home"
        self.home.mkdir()
        self.user_home = tmp_path / "user"
        self.user_home.mkdir()
        monkeypatch.setenv("HOME", str(self.user_home))
        monkeypatch.setenv("BH_HOME", str(self.home))
        monkeypatch.delenv("GIT_WORKSPACE", raising=False)
        monkeypatch.delenv("BEADHIVE_INSTALL_DIR", raising=False)
        self.platform = platform
        self.unit_dir = tmp_path / ("LaunchAgents" if platform == "launchd" else "systemd-user")
        self.bin_dir = self.home / "bin"
        self.local_bin = self.user_home / ".local" / "bin"
        self.key = host_daemon.DaemonKey("uid:1234", str(self.home.resolve()), "host-1")
        self.commands = Commands(
            {
                ("loginctl", "show-user", "1234", "-p", "Linger", "--value"): (0, "yes\n", ""),
                ("systemctl", "--user", "show-environment"): (0, "HOME=/x\n", ""),
            }
        )
        self.frame = False
        self.staged: list[str] = []
        self.launched: list[tuple[str, tuple[str, ...]]] = []

    # -- backends ---------------------------------------------------------------------------

    def backend(self, launcher: str | None = None, bin_dir: str | None = None, *, binary=None):
        common = {
            "uid": 1234,
            "shutdown_budget": 10.0,
            "run": self.commands,
            "launcher": launcher,
            "unit_bin_dir": bin_dir,
            "daemon_binary": binary or "/opt/uv-tool/beadhive/bin/bh-host-daemon",
        }
        if self.platform == "launchd":
            return daemon_platform.LaunchAgentSupervisorBackend(agent_dir=self.unit_dir, **common)
        return daemon_platform.SystemdUserSupervisorBackend(unit_dir=self.unit_dir, **common)

    def unit_path(self) -> Path:
        return self.backend().path(self.key)

    # -- seams ------------------------------------------------------------------------------

    def stage(self, version: str) -> None:
        self.staged.append(version)
        release = self.home / "releases" / version
        (release / "bin").mkdir(parents=True, exist_ok=True)
        (release / "bin" / "bh").write_bytes(b"\x7fELF dummy shim " + version.encode())
        for name in NAMES[1:]:
            (release / "bin" / name).write_text(f"#!/bin/sh\n# {name} {version}\n")
        seal = {
            "format": 1,
            "version": version,
            "wire_release": "2.42.0",
            "measured_digest": "1" * 64,
            "artifact_sha256": "2" * 64,
            "target": "x86_64-unknown-linux-gnu",
            "artifact_verified": False,
            "extras": [],
            "catalog_row": None,
            "sealed_at": "2026-12-06T00:00:00Z",
        }
        (release / ".bh-release").write_text(json.dumps(seal))

    def launch(self, subcommand: str, args, target):
        self.launched.append((subcommand, tuple(args)))
        assert subcommand == "switch"
        (version,) = args
        os.symlink(f"releases/{version}", self.home / "current")
        launcher = self.home / "launcher"
        launcher.mkdir(exist_ok=True)
        shutil.copy(self.home / "releases" / version / "bin" / "bh", launcher / "bh-host-launch")
        return 0, ""

    def seams(self) -> host_runtime_adopt.Seams:
        return host_runtime_adopt.Seams(
            key=self.key,
            backend=lambda launcher, bin_dir: self.backend(launcher, bin_dir),
            frame=self.frame,
            running_version=VERSION,
            stage=self.stage,
            launch=self.launch,
            bin_dir=self.bin_dir,
            local_bin=self.local_bin,
            clock=lambda: 1_796_000_000.0,
        )

    # -- the "before" picture ---------------------------------------------------------------

    def legacy(self) -> None:
        """A host as today: a plain daemon unit, uv-tool links in ~/.local/bin, and a real
        standalone shim at <bin>/bh."""
        self.backend().install(self.key)
        self.local_bin.mkdir(parents=True)
        for name in ("bh", "bh-mcp", "bh-host-daemon"):
            os.symlink(f"/opt/uv-tool/beadhive/bin/{name}", self.local_bin / name)
        self.bin_dir.mkdir()
        (self.bin_dir / "bh").write_bytes(b"standalone shim")

    def picture(self) -> dict[str, object]:
        """Every file and link under the unit dir, <bin> and ~/.local/bin."""
        out: dict[str, object] = {}
        for directory in (self.unit_dir, self.bin_dir, self.local_bin):
            if not directory.exists():
                continue
            for path in sorted(directory.iterdir()):
                if path.is_symlink():
                    out[str(path)] = ("link", os.readlink(path))
                else:
                    out[str(path)] = ("file", path.read_bytes())
        return out


@pytest.fixture(params=["systemd", "launchd"])
def host(request, tmp_path, monkeypatch) -> Host:
    return Host(tmp_path, monkeypatch, request.param)


def _adopt(h: Host, **kwargs) -> host_runtime_adopt.Result:
    return host_runtime_adopt.adopt(h.home, h.seams(), allow_unverified_launcher=True, **kwargs)


# ---------------------------------------------------------------- the rendered units


def test_systemd_launcher_unit_restarts_always_and_names_the_bin_dir(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "systemd")
    launcher = str(h.home / "launcher" / "bh-host-launch")
    h.backend(launcher, str(h.bin_dir)).install(h.key)
    text = h.unit_path().read_text()

    assert f"ExecStart={launcher}\n" in text
    # Restart=always, never on-failure: after the gate's own rollback the daemon exits 75 and
    # the launcher may end by SIGTERM, which systemd counts as clean (ADR Decision 4).
    assert "\nRestart=always\n" in text
    assert "on-failure" not in text
    assert f'Environment="BH_UNIT_BIN_DIR={h.bin_dir}"' in text
    assert "KillMode=control-group" in text
    data = h.unit_path().read_bytes()
    assert daemon_platform.unit_launcher_fronted(h.unit_path(), data)
    assert daemon_platform.unit_restarts_unconditionally(h.unit_path(), data)


def test_launchd_launcher_agent_keeps_alive_unconditionally(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "launchd")
    launcher = str(h.home / "launcher" / "bh-host-launch")
    h.backend(launcher, str(h.bin_dir)).install(h.key)
    payload = plistlib.loads(h.unit_path().read_bytes())

    assert payload["ProgramArguments"] == [launcher]
    # KeepAlive true, never {SuccessfulExit: false}: a clean exit must be restarted too.
    assert payload["KeepAlive"] is True
    assert payload["EnvironmentVariables"]["BH_UNIT_BIN_DIR"] == str(h.bin_dir)
    data = h.unit_path().read_bytes()
    assert daemon_platform.unit_launcher_fronted(h.unit_path(), data)
    assert daemon_platform.unit_restarts_unconditionally(h.unit_path(), data)


def test_plain_units_keep_their_conditional_policy_and_are_not_fronted(host):
    host.backend().install(host.key)
    data = host.unit_path().read_bytes()
    assert not daemon_platform.unit_launcher_fronted(host.unit_path(), data)
    assert not daemon_platform.unit_restarts_unconditionally(host.unit_path(), data)


def test_restart_policy_reads_the_last_systemd_value(tmp_path):
    path = tmp_path / "x.service"
    assert not daemon_platform.unit_restarts_unconditionally(
        path, b"[Service]\nRestart=always\nRestart=on-failure\n"
    )
    assert daemon_platform.unit_restarts_unconditionally(
        path, b"[Service]\nRestart=on-failure\nRestart=always\n"
    )
    plist = tmp_path / "x.plist"
    keep_dict = plistlib.dumps({"KeepAlive": {"SuccessfulExit": False}})
    assert not daemon_platform.unit_restarts_unconditionally(plist, keep_dict)


# ---------------------------------------------------------------- install refuses


def test_install_refuses_a_launcher_fronted_unit(host):
    host.legacy()
    _adopt(host)
    before = host.unit_path().read_bytes()
    calls = len(host.commands.calls)

    with pytest.raises(daemon_platform.LauncherFrontedUnit, match="bh host runtime adopt"):
        host.backend().install(host.key)

    assert host.unit_path().read_bytes() == before
    mutating = {"daemon-reload", "enable", "try-restart", "bootstrap", "bootout", "kickstart"}
    assert not any(set(call) & mutating for call in host.commands.calls[calls:])


def test_install_verb_reports_the_refusal_and_exits_1(host, monkeypatch):
    host.legacy()
    _adopt(host)
    monkeypatch.setattr(daemon_supervisor, "get_supervisor_backend", lambda: host.backend())
    monkeypatch.setattr(
        "beadhive.daemon_local_state.current_daemon_key", lambda: host.key, raising=True
    )

    result = CliRunner().invoke(host_cli.app, ["daemon", "install"])

    assert result.exit_code == 1
    assert "release-pointer launcher" in result.output


# ---------------------------------------------------------------- the round trip


def test_adopt_then_unadopt_round_trips_units_and_links(host):
    host.legacy()
    before = host.picture()

    result = _adopt(host)

    home = host.home
    assert result.action == "adopted" and result.release == VERSION
    assert os.readlink(home / "current") == f"releases/{VERSION}"
    assert (home / "launcher" / "bh-host-launch").read_bytes() == (
        home / "releases" / VERSION / "bin" / "bh"
    ).read_bytes()
    for name in NAMES:
        assert os.readlink(host.bin_dir / name) == str(home / "current" / "bin" / name)
    assert (host.bin_dir / "bh.pre-adopt").read_bytes() == b"standalone shim"
    for name in ("bh", "bh-mcp", "bh-host-daemon"):
        assert os.readlink(host.local_bin / name) == str(host.bin_dir / name)
        assert os.readlink(host.local_bin / f"{name}.pre-adopt") == (
            f"/opt/uv-tool/beadhive/bin/{name}"
        )
    # Only the links that existed are re-pointed in ~/.local/bin.
    assert not os.path.lexists(host.local_bin / "beadlog")
    data = host.unit_path().read_bytes()
    assert daemon_platform.unit_launcher_fronted(host.unit_path(), data)
    assert daemon_platform.unit_restarts_unconditionally(host.unit_path(), data)
    assert host.staged == [VERSION]
    assert host.launched == [("switch", (VERSION,))]

    undone = host_runtime_adopt.unadopt(home, host.seams())

    assert undone.action == "unadopted"
    assert host.picture() == before
    assert not (home / "adopt").exists()
    # current, releases/ and launcher/ stay: Python never writes current.
    assert os.readlink(home / "current") == f"releases/{VERSION}"


def test_unadopt_with_no_prior_unit_removes_the_adopted_one(host):
    before = host.picture()
    _adopt(host)
    assert host.unit_path().exists()

    host_runtime_adopt.unadopt(host.home, host.seams())

    assert not host.unit_path().exists()
    assert host.picture() == before
    assert not host.bin_dir.exists()  # adopt created it, and it is empty again


def test_adopt_is_idempotent(host):
    host.legacy()
    _adopt(host)
    first = host.picture()
    record = json.loads((host.home / "adopt" / "adopt.json").read_text())

    _adopt(host)

    assert host.picture() == first
    again = json.loads((host.home / "adopt" / "adopt.json").read_text())
    assert again["links"] == record["links"] and again["unit"] == record["unit"]
    assert host.launched == [("switch", (VERSION,))]  # current already existed the 2nd time


def test_unadopt_on_a_host_that_never_adopted_is_a_no_op(host):
    assert host_runtime_adopt.unadopt(host.home, host.seams()).action == "not-adopted"


def test_unadopt_leaves_a_link_a_human_changed(host):
    host.legacy()
    _adopt(host)
    os.unlink(host.local_bin / "bh")
    os.symlink("/somewhere/else/bh", host.local_bin / "bh")

    result = host_runtime_adopt.unadopt(host.home, host.seams())

    assert os.readlink(host.local_bin / "bh") == "/somewhere/else/bh"
    assert any("changed since adopt" in note for note in result.notes)


# ---------------------------------------------------------------- the launcher rule and frames


def test_adopt_without_the_flag_refuses_an_unverified_seal_before_any_pointer(host):
    host.legacy()
    before = host.picture()

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="--allow-unverified-launcher"):
        host_runtime_adopt.adopt(host.home, host.seams())

    assert host.picture() == before
    assert not os.path.lexists(host.home / "current")
    assert not (host.home / "adopt").exists()


def test_the_flag_is_recorded_in_the_seal(host):
    _adopt(host)
    seal = host_runtime_reader.read_seal(host.home, VERSION)
    assert seal is not None
    assert seal["allow_unverified_launcher"] is True
    assert seal["artifact_verified"] is False
    assert host_runtime_adopt.admits_launcher(seal, frame=False)
    assert not host_runtime_adopt.admits_launcher(seal, frame=True)


@pytest.mark.parametrize("flag", [False, True])
def test_a_frame_refuses_naming_the_catalog_prerequisite(host, flag):
    host.legacy()
    host.frame = True
    before = host.picture()

    with pytest.raises(host_runtime_adopt.AdoptRefused) as refused:
        host_runtime_adopt.adopt(host.home, host.seams(), allow_unverified_launcher=flag)

    message = str(refused.value)
    assert "frame" in message
    assert "per-artifact catalog rows" in message
    assert "artifact_verified: true" in message
    assert host.staged == [] and host.launched == []
    assert host.picture() == before
    assert not (host.home / "releases").exists()


def test_adopt_refuses_during_an_unconfirmed_switch(host):
    host.stage("0.44.0")
    host.stage(VERSION)
    os.symlink(f"releases/{VERSION}", host.home / "current")
    record = {
        "format": 1,
        "nonce": "a" * 32,
        "from": "0.44.0",
        "to": VERSION,
        "started_at": "2026-12-06T00:00:00Z",
        "gate_s": 600,
        "attempt": {"n": 1, "ready": None},
        "failures": 0,
        "state": "pending",
        "reason": None,
    }
    (host.home / "switch.json").write_text(json.dumps(record))

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="unconfirmed"):
        _adopt(host)


def test_adopt_uses_an_existing_current_without_staging(host):
    host.stage("0.44.9")
    os.symlink("releases/0.44.9", host.home / "current")

    result = _adopt(host)

    assert result.release == "0.44.9"
    assert host.staged == ["0.44.9"]  # only this test's own setup
    assert host.launched == []
    # No bootstrap launcher existed: adopt installed it from current's bin/bh.
    assert (host.home / "launcher" / "bh-host-launch").read_bytes() == (
        host.home / "releases" / "0.44.9" / "bin" / "bh"
    ).read_bytes()


def test_adopt_keeps_a_replaced_launcher_as_previous(host):
    host.stage(VERSION)
    os.symlink(f"releases/{VERSION}", host.home / "current")
    (host.home / "launcher").mkdir()
    (host.home / "launcher" / "bh-host-launch").write_bytes(b"older launcher")

    _adopt(host)

    assert (host.home / "launcher" / "bh-host-launch.previous").read_bytes() == b"older launcher"


# ---------------------------------------------------------------- doctor and repair


def _overwrite_like_an_older_bh(h: Host) -> None:
    """What an older binary's `bh host daemon install` writes: a plain unit over the adopted
    one (it cannot know about adoption)."""
    plain = h.backend()
    path = h.unit_path()
    if h.platform == "launchd":
        path.write_bytes(plistlib.dumps(plain._payload(h.key), fmt=plistlib.FMT_XML))
    else:
        path.write_text(plain._unit_text(h.key))


def test_doctor_flags_an_overwritten_unit_and_adopt_repairs_it(host):
    host.legacy()
    pre_adopt_unit = host.unit_path().read_bytes()
    _adopt(host)
    assert host_runtime_adopt.unit_warnings(host.home) == []
    assert doctor._adopted_unit_warnings() == []

    _overwrite_like_an_older_bh(host)

    (warning,) = doctor._adopted_unit_warnings()
    assert "no longer runs the launcher" in warning
    assert "bh host runtime adopt" in warning

    _adopt(host)

    assert doctor._adopted_unit_warnings() == []
    data = host.unit_path().read_bytes()
    assert daemon_platform.unit_launcher_fronted(host.unit_path(), data)
    # The repair did not replace the pre-adopt backup with the older binary's unit.
    host_runtime_adopt.unadopt(host.home, host.seams())
    assert host.unit_path().read_bytes() == pre_adopt_unit


def test_doctor_flags_a_fronted_unit_that_restarts_conditionally(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "systemd")
    _adopt(h)
    path = h.unit_path()
    path.write_text(path.read_text().replace("Restart=always", "Restart=on-failure"))

    (warning,) = host_runtime_adopt.unit_warnings(h.home)
    assert "does not restart unconditionally" in warning


def test_doctor_flags_a_missing_unit_and_is_quiet_without_adoption(host):
    assert host_runtime_adopt.unit_warnings(host.home) == []
    _adopt(host)
    host.unit_path().unlink()
    (warning,) = host_runtime_adopt.unit_warnings(host.home)
    assert "is missing" in warning


def test_doctor_layout_knows_the_runtime_entries():
    for name in ("releases", "current", "previous", "switch.json", "launcher", "bin", "adopt"):
        assert name in doctor._KNOWN_HOME_ENTRIES


# ---------------------------------------------------------------- launchd stop/start


def test_launchd_fronted_stop_boots_out_and_start_bootstraps(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "launchd")
    launcher = str(h.home / "launcher" / "bh-host-launch")
    backend = h.backend(launcher, str(h.bin_dir))
    backend.install(h.key)
    path = str(h.unit_path())
    label = f"dev.beadhive.{daemon_supervisor.service_name(h.key)}"
    target = f"gui/1234/{label}"
    h.commands.calls.clear()

    backend.stop(h.key)
    assert ("launchctl", "bootout", "gui/1234", path) in h.commands.calls
    assert not any(call[1] == "kill" for call in h.commands.calls)

    h.commands.answers[("launchctl", "print", target)] = (113, "", "not found")
    h.commands.calls.clear()
    backend.start(h.key)
    bootstrap = ("launchctl", "bootstrap", "gui/1234", path)
    kickstart = ("launchctl", "kickstart", "-k", target)
    assert h.commands.calls.index(bootstrap) < h.commands.calls.index(kickstart)


def test_launchd_fronted_stop_is_idempotent_when_already_booted_out(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "launchd")
    backend = h.backend(str(h.home / "launcher" / "bh-host-launch"), str(h.bin_dir))
    backend.install(h.key)
    h.commands.answers[("launchctl", "bootout", "gui/1234", str(h.unit_path()))] = (
        3,
        "",
        "Boot-out failed: 3: No such process",
    )
    backend.stop(h.key)  # no SupervisorError


# ---------------------------------------------------------------- the CLI and versions


def test_cli_adopt_on_a_frame_exits_1_with_the_prerequisite(host, monkeypatch):
    host.frame = True
    monkeypatch.setattr(host_runtime_adopt, "default_seams", lambda home, wheel=None: host.seams())

    result = CliRunner().invoke(
        host_cli.app, ["runtime", "adopt", "--allow-unverified-launcher", "--json"]
    )

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["action"] == "refused"
    assert "per-artifact catalog rows" in payload["reason"]


def test_cli_adopt_and_unadopt_json(host, monkeypatch):
    monkeypatch.setattr(host_runtime_adopt, "default_seams", lambda home, wheel=None: host.seams())
    runner = CliRunner()

    adopted = runner.invoke(
        host_cli.app, ["runtime", "adopt", "--allow-unverified-launcher", "--json"]
    )
    assert adopted.exit_code == 0, adopted.output
    assert json.loads(adopted.output)["action"] == "adopted"

    undone = runner.invoke(host_cli.app, ["runtime", "unadopt", "--json"])
    assert undone.exit_code == 0, undone.output
    assert json.loads(undone.output)["action"] == "unadopted"

    again = runner.invoke(host_cli.app, ["runtime", "unadopt"])
    assert again.exit_code == 0 and "nothing to do" in again.output


def test_release_of_a_launcher_unit_is_currents(tmp_path):
    home = tmp_path / "home"
    site = home / "releases" / VERSION / "lib" / "python3.12" / "site-packages"
    (site / f"beadhive-{VERSION}.dist-info").mkdir(parents=True)
    (home / "releases" / VERSION / "bin").mkdir()
    (home / "releases" / VERSION / "bin" / "bh").write_text("shim")
    os.symlink(f"releases/{VERSION}", home / "current")
    (home / "launcher").mkdir()
    (home / "launcher" / "bh-host-launch").write_text("shim")

    assert process_versions.release_of(str(home / "launcher" / "bh-host-launch")) == VERSION


def _built_bh() -> Path | None:
    """A built ``bh`` named by ``BH_HOST_LAUNCH_BIN`` only (never a stale ``target/``)."""
    candidate = os.environ.get("BH_HOST_LAUNCH_BIN")
    return Path(candidate) if candidate and Path(candidate).is_file() else None


@pytest.mark.skipif(_built_bh() is None, reason="set BH_HOST_LAUNCH_BIN to a built bh")
def test_round_trip_with_the_real_first_pointer(host, monkeypatch):
    """The real ``bh-host-launch switch`` makes the first pointer and bootstraps the launcher
    from the staged release's ``bin/bh``; adopt then unadopt restores units and links."""
    built = _built_bh()
    assert built is not None
    monkeypatch.setenv("XDG_CONFIG_HOME", str(host.root / "xdg"))
    monkeypatch.delenv("BH_CONFIG", raising=False)
    host.legacy()
    before = host.picture()

    def stage(version: str) -> None:
        host.stage(version)
        shutil.copy(built, host.home / "releases" / version / "bin" / "bh")

    seams = host.seams()
    seams.stage = stage
    seams.launch = host_runtime_adopt._launch(host.home)

    result = host_runtime_adopt.adopt(host.home, seams, allow_unverified_launcher=True)

    assert result.release == VERSION
    assert os.readlink(host.home / "current") == f"releases/{VERSION}"
    assert (host.home / "launcher" / "bh-host-launch").read_bytes() == built.read_bytes()
    assert not (host.home / "switch.json").exists()  # the first pointer writes no record
    assert daemon_platform.unit_launcher_fronted(host.unit_path(), host.unit_path().read_bytes())

    host_runtime_adopt.unadopt(host.home, host.seams())
    assert host.picture() == before
