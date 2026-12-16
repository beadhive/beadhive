"""``bh host runtime adopt`` / ``unadopt`` (bh-2x5kma; docs/HOST-RUNTIME.md, "Adoption").

Scratch trees only: ``$BH_HOME``, the unit directories, ``<bin>`` and ``~/.local/bin`` all live
under ``tmp_path``; ``systemctl`` and ``launchctl`` are a recording fixture, never run. Staging
and ``bh-host-launch switch`` are seams: the fake stage seals a release with dummy entry points,
the fake switch makes the first pointer and bootstraps the launcher as the native one does.

The ``system`` platform is the factory's shape (bh-8vm3zf): the daemon runs only from a planted
system unit in a scratch "/etc/systemd/system", and ``sudo -n`` is a planted fake (:class:`Root`)
that runs the file commands on the scratch tree. No test runs the real sudo or systemctl.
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
ACCOUNT = "agent"  # the invoking account a planted system unit's User= names
SYSTEM_UNIT = "beadhive-host.service"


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


class Root(Commands):
    """A planted ``sudo -n``: records every call and runs ``install``, ``rm`` and ``rmdir`` on
    the scratch tree; ``systemctl`` answers 0 unless told otherwise. ``denied`` answers like
    sudo with no NOPASSWD rule. Anything not through ``sudo -n`` fails."""

    def __init__(self, answers=None):
        super().__init__(answers)
        self.denied = False

    def __call__(self, argv: list[str], *, timeout: float = 5.0):
        del timeout
        self.calls.append(tuple(argv))
        if tuple(argv[:2]) != ("sudo", "-n"):
            return subprocess.CompletedProcess(argv, 1, "", "not run through sudo -n")
        if self.denied:
            return subprocess.CompletedProcess(argv, 1, "", "sudo: a password is required")
        if tuple(argv) in self.answers:
            return subprocess.CompletedProcess(argv, *self.answers[tuple(argv)])
        command = argv[2:]
        if command[0] == "install":
            source, dest = Path(command[-2]), Path(command[-1])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(source.read_bytes())
            dest.chmod(0o644)
        elif command[0] == "rm":
            Path(command[-1]).unlink(missing_ok=True)
        elif command[0] == "rmdir":
            Path(command[-1]).rmdir()
        return subprocess.CompletedProcess(argv, 0, "", "")

    def systemctl(self) -> list[tuple[str, ...]]:
        return [call[2:] for call in self.calls if call[2:3] == ("systemctl",)]


class Host:
    """One scratch host: ``$BH_HOME``, unit dirs, ``<bin>``, ``~/.local/bin``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str):
        self.root = tmp_path
        self.home = tmp_path / "bh-home"
        self.home.mkdir(parents=True)
        self.user_home = tmp_path / "user"
        self.user_home.mkdir()
        monkeypatch.setenv("HOME", str(self.user_home))
        monkeypatch.setenv("BH_HOME", str(self.home))
        monkeypatch.delenv("GIT_WORKSPACE", raising=False)
        monkeypatch.delenv("BEADHIVE_INSTALL_DIR", raising=False)
        self.platform = platform
        self.unit_dir = tmp_path / ("LaunchAgents" if platform == "launchd" else "systemd-user")
        # The scratch "/etc/systemd/system": empty (absent) unless the platform is "system".
        self.system_dir = tmp_path / "systemd-system"
        self.sudo = Root()
        self.bin_dir = self.home / "bin"
        # The pre-adopt install (a uv tool environment) the legacy unit and links name.
        self.uv_tool = tmp_path / "uv-tool" / "beadhive" / "bin"
        self.uv_tool.mkdir(parents=True)
        for name in NAMES:
            (self.uv_tool / name).write_text(f"#!/bin/sh\n# uv tool {name}\n")
        self.local_bin = self.user_home / ".local" / "bin"
        self.key = host_daemon.DaemonKey("uid:1234", str(self.home.resolve()), "host-1")
        self.commands_answers = {
            ("loginctl", "show-user", "1234", "-p", "Linger", "--value"): (0, "yes\n", ""),
            ("systemctl", "--user", "show-environment"): (0, "HOME=/x\n", ""),
        }
        self.commands = Commands(dict(self.commands_answers))
        self.frame = False
        # The fake catalog's answer at staging, and the fake measurement the frame reports for
        # the running release (bh-dvcc4f.6). The fake stage seals ``"1" * 64``.
        self.verified = False
        self.running = "sha256:" + "1" * 64
        self.measured: list[str] = []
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
            "daemon_binary": binary or str(self.uv_tool / "bh-host-daemon"),
        }
        if self.platform == "launchd":
            return daemon_platform.LaunchAgentSupervisorBackend(agent_dir=self.unit_dir, **common)
        return daemon_platform.SystemdUserSupervisorBackend(unit_dir=self.unit_dir, **common)

    def system_backend(self, unit: str, launcher: str | None, bin_dir: str | None):
        return host_runtime_adopt.SystemUnitDropIn(
            unit,
            staging=self.home / "adopt",
            unit_dir=self.system_dir,
            launcher=launcher,
            unit_bin_dir=bin_dir,
            run=self.sudo,
        )

    def unit_path(self) -> Path:
        if self.platform == "system":
            return self.system_dir / f"{SYSTEM_UNIT}.d" / host_runtime_adopt.DROP_IN_NAME
        return self.backend().path(self.key)

    def plant_system_unit(
        self, *, bh_home: str | None = None, user: str | None = ACCOUNT, dropins: bool = True
    ) -> Path:
        """The factory's beadhive-host.service shape: User=, BH_HOME, the program through
        ~/.local/bin, Restart=on-failure, a root ExecStartPre, and an operator drop-in."""
        self.system_dir.mkdir(exist_ok=True)
        path = self.system_dir / SYSTEM_UNIT
        lines = [
            "[Unit]",
            "Description=Beadhive unified host daemon",
            "[Service]",
            "Type=simple",
            *([f"User={user}"] if user else []),
            f"Environment=BH_HOME={bh_home if bh_home is not None else self.home}",
            "Environment=BH_CONFIG=/etc/beadhive/config.yaml",
            "ExecStartPre=+/usr/local/sbin/beadhive-verifier-install",
            f"ExecStart={self.local_bin}/bh-host-daemon",
            "Restart=on-failure",
            "RestartSec=3s",
            "ProtectSystem=strict",
            "[Install]",
            "WantedBy=multi-user.target",
        ]
        path.write_text("\n".join(lines) + "\n")
        if dropins:
            directory = self.system_dir / f"{SYSTEM_UNIT}.d"
            directory.mkdir(exist_ok=True)
            (directory / "10-bd-path.conf").write_text(
                "[Service]\nEnvironment=PATH=/opt/bd/bin:/usr/bin:/bin\n"
            )
        return path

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
            "artifact_verified": self.verified,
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

    def running_digest(self) -> str:
        self.measured.append(self.running)
        return self.running

    def seams(self) -> host_runtime_adopt.Seams:
        return host_runtime_adopt.Seams(
            key=self.key,
            backend=lambda launcher, bin_dir: self.backend(launcher, bin_dir),
            frame=self.frame,
            running_version=VERSION,
            running_digest=self.running_digest,
            stage=self.stage,
            launch=self.launch,
            bin_dir=self.bin_dir,
            local_bin=self.local_bin,
            clock=lambda: 1_796_000_000.0,
            system_unit_dir=self.system_dir,
            system_backend=self.system_backend,
            account=ACCOUNT,
        )

    # -- the "before" picture ---------------------------------------------------------------

    def legacy(self) -> None:
        """A host as today: a plain daemon unit, uv-tool links in ~/.local/bin, and a real
        standalone shim at <bin>/bh. On the "system" platform the daemon unit is the planted
        system unit instead, and no per-user unit exists."""
        if self.platform == "system":
            self.plant_system_unit()
        else:
            self.backend().install(self.key)
        self.local_bin.mkdir(parents=True)
        for name in ("bh", "bh-mcp", "bh-host-daemon"):
            os.symlink(str(self.uv_tool / name), self.local_bin / name)
        self.bin_dir.mkdir()
        (self.bin_dir / "bh").write_bytes(b"standalone shim")

    def picture(self) -> dict[str, object]:
        """Every file, link and directory under the unit dirs, <bin> and ~/.local/bin."""
        out: dict[str, object] = {}
        for directory in (self.unit_dir, self.system_dir, self.bin_dir, self.local_bin):
            if not directory.exists():
                continue
            for path in sorted(directory.rglob("*")):
                if path.is_symlink():
                    out[str(path)] = ("link", os.readlink(path))
                elif path.is_dir():
                    out[str(path)] = ("dir",)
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
        assert os.readlink(host.local_bin / f"{name}.pre-adopt") == str(host.uv_tool / name)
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


@pytest.mark.parametrize("verified", [False, True])
def test_a_frame_refuses_the_unverified_launcher_flag_before_anything(host, verified):
    host.legacy()
    host.frame = True
    host.verified = verified
    before = host.picture()

    with pytest.raises(host_runtime_adopt.AdoptRefused) as refused:
        host_runtime_adopt.adopt(host.home, host.seams(), allow_unverified_launcher=True)

    message = str(refused.value)
    assert "frame" in message
    assert "per-artifact catalog rows" in message
    assert "artifact_verified: true" in message
    assert host.staged == [] and host.launched == [] and host.measured == []
    assert host.picture() == before
    assert not (host.home / "releases").exists()


def test_a_frame_with_no_current_stages_then_refuses_an_unverified_seal(host):
    """bh-dvcc4f.6: the running version is staged first, then the frame check reads the
    **staged** seal and refuses it before the first pointer."""
    host.legacy()
    host.frame = True
    before = host.picture()

    with pytest.raises(host_runtime_adopt.AdoptRefused) as refused:
        host_runtime_adopt.adopt(host.home, host.seams())

    message = str(refused.value)
    assert f"staged seal of {VERSION}" in message
    assert "per-artifact catalog rows" in message
    assert "artifact_verified: true" in message
    assert host.staged == [VERSION]
    assert host.launched == [] and host.measured == []
    assert not os.path.lexists(host.home / "current")
    assert not (host.home / "adopt").exists()
    assert host.picture() == before
    seal = host_runtime_reader.read_seal(host.home, VERSION)
    assert seal is not None and "allow_unverified_launcher" not in seal


@pytest.mark.parametrize(
    "running",
    ["sha256:" + "f" * 64, "f" * 64, "", "sha256:"],
    ids=["other-release", "bare-other", "empty", "prefix-only"],
)
def test_a_frame_with_no_current_refuses_a_digest_mismatch_before_the_switch(host, running):
    """ADR "Migration from today's layout" step 2: the staged release's measured digest must
    equal the one the frame reports, so no identity changes."""
    host.legacy()
    host.frame = True
    host.verified = True
    host.running = running
    before = host.picture()

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="measured digest") as refused:
        host_runtime_adopt.adopt(host.home, host.seams())

    assert "identity" in str(refused.value)
    assert host.staged == [VERSION] and host.measured == [running]
    assert host.launched == []
    assert not os.path.lexists(host.home / "current")
    assert not (host.home / "launcher").exists()
    assert not (host.home / "adopt").exists()
    assert host.picture() == before


@pytest.mark.parametrize("running", ["sha256:" + "1" * 64, "1" * 64], ids=["prefixed", "bare"])
def test_a_frame_with_no_current_adopts_a_verified_seal_with_the_running_digest(host, running):
    """The seal stores bare hex and the measurement ``sha256:<hex>``: compared unprefixed."""
    host.legacy()
    host.frame = True
    host.verified = True
    host.running = running

    result = host_runtime_adopt.adopt(host.home, host.seams())

    assert result.action == "adopted" and result.release == VERSION
    assert host.staged == [VERSION] and len(host.measured) == 1
    assert host.launched == [("switch", (VERSION,))]
    assert os.readlink(host.home / "current") == f"releases/{VERSION}"
    seal = host_runtime_reader.read_seal(host.home, VERSION)
    assert seal is not None and "allow_unverified_launcher" not in seal


def test_a_frame_with_a_verified_current_needs_no_running_digest(host):
    """The digest check guards the first pointer only: a frame that already has ``current``
    (a repair, or a pointer the rollout made) adopts ``current``'s release as it is."""
    host.verified = True
    host.stage(VERSION)
    os.symlink(f"releases/{VERSION}", host.home / "current")
    host.legacy()
    host.frame = True
    host.running = "sha256:" + "f" * 64

    result = host_runtime_adopt.adopt(host.home, host.seams())

    assert result.action == "adopted"
    assert host.launched == [] and host.measured == []


def test_a_frame_refuses_an_unverified_current(host):
    host.stage(VERSION)
    os.symlink(f"releases/{VERSION}", host.home / "current")
    host.legacy()
    host.frame = True
    before = host.picture()

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="per-artifact catalog rows"):
        host_runtime_adopt.adopt(host.home, host.seams())

    assert host.staged == [VERSION] and host.launched == [] and host.measured == []
    assert host.picture() == before
    assert not (host.home / "adopt").exists()


def test_the_default_running_digest_refuses_when_the_release_cannot_be_measured(monkeypatch):
    from beadhive import release_measurement

    def unmeasurable():
        raise OSError("planted: no RECORD")

    monkeypatch.setattr(release_measurement, "installed_release", unmeasurable)
    with pytest.raises(host_runtime_adopt.AdoptRefused, match="measured digest cannot be read"):
        host_runtime_adopt._running_digest()

    monkeypatch.setattr(
        release_measurement, "installed_release", lambda: {"id": "x", "digest": "sha256:ab"}
    )
    assert host_runtime_adopt._running_digest() == "sha256:ab"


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


def test_adopt_keeps_an_existing_launcher(host):
    host.stage(VERSION)
    os.symlink(f"releases/{VERSION}", host.home / "current")
    (host.home / "launcher").mkdir()
    (host.home / "launcher" / "bh-host-launch").write_bytes(b"older launcher")

    result = _adopt(host)

    assert (host.home / "launcher" / "bh-host-launch").read_bytes() == b"older launcher"
    assert not (host.home / "launcher" / "bh-host-launch.previous").exists()
    assert any("kept as it is" in note for note in result.notes)


def test_adopt_repair_never_undoes_a_launcher_restore(host):
    from beadhive import host_runtime_launcher

    host.legacy()
    _adopt(host)
    launcher = host.home / "launcher" / "bh-host-launch"
    previous = host.home / "launcher" / "bh-host-launch.previous"
    previous.write_bytes(b"the launcher before a bad promotion")
    launcher.write_bytes(b"a bad promoted launcher")

    host_runtime_launcher.restore(host.home)
    assert launcher.read_bytes() == b"the launcher before a bad promotion"
    _overwrite_like_an_older_bh(host)
    _adopt(host)  # the repair doctor recommends

    assert launcher.read_bytes() == b"the launcher before a bad promotion"
    assert host_runtime_adopt.unit_warnings(host.home) == []


def test_launcher_install_rechecks_the_pointer_under_the_lock(host):
    host.stage(VERSION)
    host.stage("0.45.1")
    os.symlink("releases/0.45.1", host.home / "current")
    with pytest.raises(host_runtime_adopt.AdoptRefused, match="moved while adopting"):
        host_runtime_adopt.install_launcher(host.home, VERSION)
    assert not (host.home / "launcher" / "bh-host-launch").exists()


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
    kickstart = ("launchctl", "kickstart", target)  # no -k right after a fresh bootstrap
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


# ---------------------------------------------------------------- interrupted adopt (bounce 1)


class Faults:
    """Fails the *fail_at*-th write adopt makes (``None``: count only)."""

    def __init__(self, fail_at: int | None = None):
        self.n = 0
        self.fail_at = fail_at

    def tick(self, what: str) -> None:
        self.n += 1
        if self.n == self.fail_at:
            raise OSError(f"injected failure #{self.n} at {what}")


_WRITES = (
    (os, "rename"),
    (os, "replace"),
    (os, "symlink"),
    (os, "unlink"),
    (shutil, "copy"),
    (shutil, "copy2"),
    (Path, "mkdir"),
    (Path, "write_bytes"),
    (Path, "write_text"),
    (Path, "unlink"),
)

_MUTATING = {"daemon-reload", "enable", "try-restart", "bootstrap", "bootout", "kickstart"}
_ROOT_MUTATING = _MUTATING | {"install", "rm", "rmdir"}


def _faulty(monkeypatch, h: Host, faults: Faults):
    for owner, name in _WRITES:
        original = getattr(owner, name)

        def wrapper(*args, _original=original, _name=name, **kwargs):
            faults.tick(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)
    plain = h.commands

    class Failing(Commands):
        def __call__(self, argv, *, timeout: float = 5.0):
            if set(argv) & _MUTATING:
                faults.tick(" ".join(argv))
            return plain(argv, timeout=timeout)

    h.commands = Failing()
    root = h.sudo

    class FailingRoot(Root):
        def __call__(self, argv, *, timeout: float = 5.0):
            if set(argv) & _ROOT_MUTATING:
                faults.tick(" ".join(argv))
            return root(argv, timeout=timeout)

    h.sudo = FailingRoot()


def _normal(h: Host, picture: dict[str, object]) -> dict[str, object]:
    root = str(h.root)
    unit = daemon_supervisor.service_name(h.key)  # keyed on BH_HOME, so per host

    def norm(value):
        if isinstance(value, tuple):
            return tuple(norm(v) for v in value)
        if isinstance(value, bytes):
            return value.replace(root.encode(), b"<root>").replace(unit.encode(), b"<unit>")
        if isinstance(value, str):
            return value.replace(root, "<root>").replace(unit, "<unit>")
        return value

    return {norm(k): norm(v) for k, v in picture.items()}


def _interrupted(tmp_path, monkeypatch, platform: str, n: int | None, tag: str):
    h = Host(tmp_path / f"{tag}-{n}", monkeypatch, platform)
    h.legacy()
    before = h.picture()
    faults = Faults(n)
    with monkeypatch.context() as patched:
        _faulty(patched, h, faults)
        failed = None
        try:
            _adopt(h)
        except (OSError, host_runtime_adopt.AdoptRefused, daemon_supervisor.SupervisorError) as exc:
            failed = exc
    h.commands = Commands(h.commands_answers)
    h.sudo = Root()
    return h, before, faults, failed


@pytest.mark.parametrize("platform", ["systemd", "launchd", "system"])
def test_an_adopt_interrupted_at_any_write_is_finished_or_undone_exactly(
    tmp_path, monkeypatch, platform
):
    ref, _before, counted, failed = _interrupted(tmp_path, monkeypatch, platform, None, "ref")
    assert failed is None and counted.n > 10
    adopted = _normal(ref, ref.picture())

    for n in range(1, counted.n + 1):
        # (a) re-run adopt: the same adopted tree, then unadopt: the pre-adopt tree exactly.
        h, before, _faults, failed = _interrupted(tmp_path, monkeypatch, platform, n, "rerun")
        assert failed is not None, n
        _adopt(h)
        assert _normal(h, h.picture()) == adopted, (n, failed)
        host_runtime_adopt.unadopt(h.home, h.seams())
        assert h.picture() == before, (n, failed)
        _kept_after_unadopt(h, adopted_launcher=True)

        # (b) unadopt straight after the interruption: the pre-adopt tree exactly.
        h, before, _faults, failed = _interrupted(tmp_path, monkeypatch, platform, n, "undo")
        host_runtime_adopt.unadopt(h.home, h.seams())
        assert h.picture() == before, (n, failed)
        _kept_after_unadopt(h, adopted_launcher=False)


def _kept_after_unadopt(h: Host, *, adopted_launcher: bool) -> None:
    """unadopt removes adopt/ and keeps launcher/ and the seal as adopt left them."""
    assert not (h.home / "adopt").exists()
    launcher = h.home / "launcher" / "bh-host-launch"
    release_bh = h.home / "releases" / VERSION / "bin" / "bh"
    if adopted_launcher or launcher.exists():
        assert launcher.read_bytes() == release_bh.read_bytes()
    assert not (h.home / "launcher" / "bh-host-launch.previous").exists()
    seal = host_runtime_reader.read_seal(h.home, VERSION)
    if adopted_launcher:
        assert seal is not None and seal["allow_unverified_launcher"] is True
    if seal is not None:
        assert seal["artifact_verified"] is False and seal["measured_digest"] == "1" * 64


def test_interrupted_move_aside_keeps_a_symlink_original(host):
    """The record names the aside, the move never happened: the re-run moves it now."""
    host.legacy()
    host.stage(VERSION)
    os.symlink(f"releases/{VERSION}", host.home / "current")
    path = host.local_bin / "bh"
    record = {
        "format": 1,
        "adopted_at": "2026-12-06T00:00:00Z",
        "release": VERSION,
        "bin_dir": str(host.bin_dir),
        "local_bin": str(host.local_bin),
        "launcher": str(host.home / "launcher" / "bh-host-launch"),
        "unit": None,
        "links": [
            {"path": str(path), "target": str(host.bin_dir / "bh"), "aside": f"{path}.pre-adopt"},
            {
                "path": str(host.bin_dir / "bh"),
                "target": str(host.home / "current" / "bin" / "bh"),
                "aside": str(host.bin_dir / "bh.pre-adopt"),
            },
        ],
        "created_bin_dir": False,
    }
    (host.home / "adopt").mkdir()
    (host.home / "adopt" / "adopt.json").write_text(json.dumps(record))
    before = host.picture()

    _adopt(host)

    assert os.readlink(f"{path}.pre-adopt") == str(host.uv_tool / "bh")
    assert (host.bin_dir / "bh.pre-adopt").read_bytes() == b"standalone shim"
    host_runtime_adopt.unadopt(host.home, host.seams())
    assert host.picture() == before


# ---------------------------------------------------------------- repair reloads (bounce 2)


def test_a_repair_reloads_and_restarts_after_a_failed_reload(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "systemd")
    h.legacy()
    reload = ("systemctl", "--user", "daemon-reload")
    h.commands.answers[reload] = (1, "", "reload failed")
    with pytest.raises(daemon_supervisor.SupervisorError, match="reload failed"):
        _adopt(h)
    assert daemon_platform.unit_launcher_fronted(h.unit_path(), h.unit_path().read_bytes())

    del h.commands.answers[reload]
    h.commands.calls.clear()
    _adopt(h)

    unit = h.unit_path().name
    assert reload in h.commands.calls
    assert ("systemctl", "--user", "try-restart", unit) in h.commands.calls
    record = json.loads((h.home / "adopt" / "adopt.json").read_text())
    assert record["applied"] is True


def test_launchd_repair_reloads_an_unchanged_agent(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "launchd")
    _adopt(h)
    h.commands.calls.clear()
    _adopt(h)
    path = str(h.unit_path())
    assert ("launchctl", "bootout", "gui/1234", path) in h.commands.calls
    assert ("launchctl", "bootstrap", "gui/1234", path) in h.commands.calls


def test_a_fronted_agent_drops_a_kept_program_key(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "launchd")
    h.backend().install(h.key)
    payload = plistlib.loads(h.unit_path().read_bytes())
    payload["Program"] = "/opt/old/bh-host-daemon"
    h.unit_path().write_bytes(plistlib.dumps(payload))

    _adopt(h)

    adopted = plistlib.loads(h.unit_path().read_bytes())
    assert "Program" not in adopted
    assert adopted["ProgramArguments"] == [str(h.home / "launcher" / "bh-host-launch")]


# ---------------------------------------------------------------- unadopt preconditions (5, 6)


def test_unadopt_refuses_when_the_pre_adopt_program_is_gone_unless_forced(host):
    host.legacy()
    before = host.picture()
    _adopt(host)
    (host.uv_tool / "bh-host-daemon").unlink()
    adopted = host.picture()

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="bh-host-daemon") as refused:
        host_runtime_adopt.unadopt(host.home, host.seams())
    assert "--force" in str(refused.value)
    assert host.picture() == adopted  # nothing written

    result = host_runtime_adopt.unadopt(host.home, host.seams(), force=True)
    assert host.picture() == before
    assert any("missing" in note for note in result.notes)


def test_unadopt_refuses_when_a_link_target_is_gone(host):
    host.legacy()
    _adopt(host)
    (host.uv_tool / "bh-mcp").unlink()
    with pytest.raises(host_runtime_adopt.AdoptRefused, match="bh-mcp"):
        host_runtime_adopt.unadopt(host.home, host.seams())


def test_unadopt_refuses_a_missing_backup_by_name(host):
    host.legacy()
    _adopt(host)
    record = json.loads((host.home / "adopt" / "adopt.json").read_text())
    Path(record["unit"]["backup"]).unlink()
    with pytest.raises(host_runtime_adopt.AdoptRefused, match="backup .* is missing"):
        host_runtime_adopt.unadopt(host.home, host.seams(), force=True)


def test_unadopt_restores_the_unit_before_the_links(host, monkeypatch):
    host.legacy()
    _adopt(host)
    order: list[str] = []
    real_link = host_runtime_adopt._unadopt_link
    monkeypatch.setattr(
        host_runtime_adopt,
        "_unadopt_link",
        lambda entry, notes: (order.append("link"), real_link(entry, notes)),
    )
    backend = host.backend()
    real_apply = backend.apply_unit

    def apply_unit(key, content, *, force=False):
        order.append("unit")
        return real_apply(key, content, force=force)

    real_restart = backend.restart

    def restart(key):
        order.append("restart")
        return real_restart(key)

    backend.apply_unit = apply_unit
    backend.restart = restart
    seams = host.seams()
    seams.backend = lambda launcher, bin_dir: backend
    host_runtime_adopt.unadopt(host.home, seams)
    assert order[0] == "unit" and order[-1] == "restart"
    assert set(order[1:-1]) == {"link"}


def test_the_last_restart_runs_the_pre_adopt_program(host):
    """A pre-adopt unit that runs ~/.local/bin/bh-host-daemon: at unadopt's last restart that
    link is already back on the pre-adopt install, not adopt's link to current."""
    host.local_bin.mkdir(parents=True)
    for name in ("bh", "bh-host-daemon"):
        os.symlink(str(host.uv_tool / name), host.local_bin / name)
    program = host.local_bin / "bh-host-daemon"
    host.backend(binary=str(program)).install(host.key)
    before = host.picture()
    _adopt(host)
    assert os.path.realpath(program) != os.path.realpath(host.uv_tool / "bh-host-daemon")

    restarts: list[str] = []
    plain = host.commands

    class Watching(Commands):
        def __call__(self, argv, *, timeout: float = 5.0):
            if "try-restart" in argv or ("kickstart" in argv and "-k" in argv):
                restarts.append(os.path.realpath(program))
            return plain(argv, timeout=timeout)

    host.commands = Watching()
    host_runtime_adopt.unadopt(host.home, host.seams())

    assert restarts, "unadopt restarted nothing"
    assert restarts[-1] == os.path.realpath(host.uv_tool / "bh-host-daemon")
    host.commands = plain
    assert host.picture() == before


def test_cli_unadopt_force_flag(host, monkeypatch):
    host.legacy()
    _adopt(host)
    (host.uv_tool / "bh-host-daemon").unlink()
    monkeypatch.setattr(host_runtime_adopt, "default_seams", lambda home, wheel=None: host.seams())
    refused = CliRunner().invoke(host_cli.app, ["runtime", "unadopt"])
    assert refused.exit_code == 1 and "--force" in refused.output
    forced = CliRunner().invoke(host_cli.app, ["runtime", "unadopt", "--force", "--json"])
    assert forced.exit_code == 0, forced.output


def test_systemd_program_strips_exec_prefixes_and_bare_names_are_not_missing(host):
    for prefix in ("-", "@", "+", "!", "!!", ":", "-@"):
        text = f"[Service]\nExecStart={prefix}/opt/x/bh-host-daemon --flag\n"
        assert daemon_platform.systemd_program(text) == "/opt/x/bh-host-daemon", prefix
    host.legacy()
    _adopt(host)
    record = json.loads((host.home / "adopt" / "adopt.json").read_text())
    Path(record["unit"]["backup"]).write_text("[Service]\nExecStart=-bh-host-daemon\n")
    assert host_runtime_adopt.missing_for_unadopt(host.home, record) == []


def test_a_lost_record_never_deletes_the_unit_backup(host):
    host.legacy()
    _adopt(host)
    record = host.home / "adopt" / "adopt.json"
    backup = json.loads(record.read_text())["unit"]["backup"]
    record.unlink()

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="units"):
        host_runtime_adopt.unadopt(host.home, host.seams())

    assert Path(backup).is_file()


def test_a_record_less_adopt_dir_of_temporaries_is_removed(host):
    leftover = host.home / "adopt"
    leftover.mkdir()
    (leftover / "adopt.json.abc123_x").write_text("{")
    assert host_runtime_adopt.unadopt(host.home, host.seams()).action == "not-adopted"
    assert not leftover.exists()


def test_cli_unadopt_refuses_a_record_less_adopt_dir_with_units(host, monkeypatch):
    (host.home / "adopt" / "units").mkdir(parents=True)
    (host.home / "adopt" / "units" / "x.service").write_text("[Service]\n")
    result = CliRunner().invoke(host_cli.app, ["runtime", "unadopt"])
    assert result.exit_code == 1 and "units" in result.output
    assert (host.home / "adopt" / "units" / "x.service").exists()


@pytest.mark.parametrize("name", ["adopt.json.bak", "adopt.json.abc123", "adopt.json.ABCDEFGH"])
def test_unadopt_refuses_a_hand_made_record_copy(host, name):
    leftover = host.home / "adopt"
    leftover.mkdir()
    (leftover / name).write_text("{}")
    with pytest.raises(host_runtime_adopt.AdoptRefused, match=name):
        host_runtime_adopt.unadopt(host.home, host.seams())
    assert (leftover / name).exists()


def test_unadopt_refuses_a_directory_with_the_temporary_prefix(host):
    leftover = host.home / "adopt"
    (leftover / "adopt.json.abc123_x").mkdir(parents=True)
    with pytest.raises(host_runtime_adopt.AdoptRefused):
        host_runtime_adopt.unadopt(host.home, host.seams())
    assert (leftover / "adopt.json.abc123_x").is_dir()


def _flag_current(host, allow: bool) -> None:
    seal_path = host.home / "releases" / VERSION / ".bh-release"
    seal = json.loads(seal_path.read_text())
    seal["allow_unverified_launcher"] = allow
    seal_path.write_text(json.dumps(seal))


def test_doctor_repair_advice_names_the_flag_when_the_seal_carries_it(host):
    host.legacy()
    _adopt(host)
    host.unit_path().unlink()
    plain = host_runtime_adopt.unit_warnings(host.home)
    assert plain and "bh host runtime adopt --allow-unverified-launcher" in plain[0]
    _flag_current(host, False)
    (warning,) = host_runtime_adopt.unit_warnings(host.home)
    assert "--allow-unverified-launcher" not in warning
    assert "`bh host runtime adopt`" in warning


@pytest.mark.skipif(_built_bh() is None, reason="set BH_HOST_LAUNCH_BIN to a built bh")
@pytest.mark.parametrize("frame_at_stage", [False, True])
def test_real_stage_switch_confirm_on_an_adopted_host(tmp_path, monkeypatch, frame_at_stage):
    """A real ``stage`` after adopt: non-frame carries the flag and the real confirm promotes
    the new launcher; frame at stage adds no flag and promotion is skipped."""
    import test_host_runtime_stage as ts
    from beadhive import host_runtime_stage as stage_mod

    built = _built_bh()
    assert built is not None
    h = Host(tmp_path, monkeypatch, "systemd")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(h.root / "xdg"))
    monkeypatch.delenv("BH_CONFIG", raising=False)
    h.legacy()

    def adopt_stage(version: str) -> None:
        h.stage(version)
        shutil.copy(built, h.home / "releases" / version / "bin" / "bh")

    seams = h.seams()
    seams.stage = adopt_stage
    seams.launch = host_runtime_adopt._launch(h.home)
    host_runtime_adopt.adopt(h.home, seams, allow_unverified_launcher=True)

    next_bytes = built.read_bytes() + b"\0next"
    installer = ts.FakeInstaller()
    plain_install = installer.install

    def install(env, requirement):
        plain_install(env, requirement)
        (env / "bin" / "bh").write_bytes(next_bytes)
        (env / "bin" / "bh").chmod(0o755)
        for name in NAMES[1:]:
            entry = env / "bin" / name
            if not entry.exists():
                entry.write_text("#!/bin/sh\n")
                entry.chmod(0o755)

    installer.install = install
    wheel = ts.make_wheel(tmp_path / "wheels", "0.46.0")

    def fetch(version, dest):
        copy = dest / wheel.name
        copy.write_bytes(wheel.read_bytes())
        return copy

    stage_seams = stage_mod.Seams(
        catalog=lambda v: stage_mod.CatalogAnswer(None),
        fetch=fetch,
        installer=installer,
        config_check=lambda d: 0,
        disk_free=lambda p: 10**12,
        clock=lambda: 1.8e9,
        contract_since=None,
        frame=lambda: frame_at_stage,
    )
    stage_mod.stage(h.home, "0.46.0", stage_seams, warn=lambda line: None)
    seal = json.loads((h.home / "releases" / "0.46.0" / ".bh-release").read_text())

    launch = host_runtime_adopt._launch(h.home)
    assert launch("switch", ["0.46.0"], "0.46.0")[0] == 0
    nonce = json.loads((h.home / "switch.json").read_text())["nonce"]
    assert launch("confirm", ["--nonce", nonce, "--state", "pending"], None)[0] == 0
    promoted = (h.home / "launcher" / "bh-host-launch").read_bytes() == next_bytes
    if frame_at_stage:
        assert "allow_unverified_launcher" not in seal
        assert not promoted
    else:
        assert seal["allow_unverified_launcher"] is True
        assert promoted


# ---------------------------------------------------------------- review round 2


def test_unadopt_refuses_a_hand_made_complete_record_copy(host):
    leftover = host.home / "adopt"
    leftover.mkdir()
    record = {"format": host_runtime_adopt.RECORD_FORMAT, "links": [], "unit": None}
    (leftover / "adopt.json.20261206").write_text(json.dumps(record))
    with pytest.raises(host_runtime_adopt.AdoptRefused, match="adopt.json.20261206"):
        host_runtime_adopt.unadopt(host.home, host.seams())
    assert (leftover / "adopt.json.20261206").exists()


@pytest.mark.parametrize("frame", [False, True])
def test_doctor_names_the_flag_only_on_a_non_frame_host(host, monkeypatch, frame):
    host.legacy()
    _adopt(host)
    host.unit_path().unlink()
    monkeypatch.setattr(host_runtime_adopt, "_frame", lambda: frame)
    (warning,) = host_runtime_adopt.unit_warnings(host.home)
    assert ("--allow-unverified-launcher" in warning) is (not frame)


def test_the_default_stage_seams_treat_a_host_as_a_frame_unless_proven_otherwise():
    from beadhive import host_runtime_stage as stage_mod

    plain = stage_mod.Seams(
        catalog=None,
        fetch=None,
        installer=None,
        config_check=None,  # type: ignore[arg-type]
    )
    assert plain.frame() is True


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("host:\n  frame_id: f-1\n", True),
        ("host: [unclosed\n", True),
        ("bogus_key: 1\n", True),
        ("host: null\n", True),
        ("unreadable", True),
        (None, False),
    ],
)
def test_default_stage_seams_frame_is_fail_closed(tmp_path, monkeypatch, content, expected):
    from beadhive import host_runtime_stage as stage_mod

    scratch = tmp_path / "bhhome"
    scratch.mkdir()
    monkeypatch.setenv("BH_HOME", str(scratch))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    path = tmp_path / "cfg" / "config.yaml"
    path.parent.mkdir()
    monkeypatch.setenv("BH_CONFIG", str(path))
    if content == "unreadable":
        path.write_text("host:\n  frame_id: f-1\n")
        path.chmod(0)
    elif content is not None:
        path.write_text(content)
    try:
        assert stage_mod.default_seams().frame() is expected
    finally:
        if content == "unreadable":
            path.chmod(0o600)


def _dropin(h: Host, name: str, body: str) -> Path:
    directory = h.unit_path().with_name(h.unit_path().name + ".d")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body)
    return path


@pytest.mark.parametrize("setting", ["ExecStart=/bin/other", "Restart=on-failure"])
def test_adopt_refuses_a_later_dropin_override_and_doctor_warns(tmp_path, monkeypatch, setting):
    h = Host(tmp_path, monkeypatch, "systemd")
    h.legacy()
    late = _dropin(h, "95-local.conf", f"[Service]\n{setting}\n")
    _dropin(h, "10-early.conf", "[Service]\nRestart=no\n")  # sorts before: harmless
    before = h.commands.calls[:]

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="95-local.conf") as exc:
        _adopt(h)
    assert "10-early" not in str(exc.value)
    assert not any("try-restart" in c or "enable" in c for c in h.commands.calls[len(before) :])

    late.unlink()
    _adopt(h)
    assert host_runtime_adopt.unit_warnings(h.home) == []
    late = _dropin(h, "95-local.conf", f"[Service]\n{setting}\n")
    (warning,) = host_runtime_adopt.unit_warnings(h.home)
    assert str(late) in warning


def test_adopt_ignores_later_dropins_that_leave_the_launcher_settings(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "systemd")
    _dropin(h, "95-env.conf", "[Service]\n# ExecStart=/x\nEnvironment=A=b\n")
    _adopt(h)
    assert host_runtime_adopt.unit_warnings(h.home) == []


@pytest.mark.parametrize("root", ["/usr/lib/systemd/user", "/run/systemd/user"])
def test_vendor_units_are_refused_by_name(root):
    unit = Path(root) / "bh-host-daemon.service"
    problem = host_runtime_adopt.vendor_unit_problem(unit)
    assert problem is not None and str(unit) in problem and root.rsplit("/", 1)[0] in problem
    assert (
        host_runtime_adopt.vendor_unit_problem(Path("/home/u/.config/systemd/user/x.service"))
        is None
    )


def test_adopt_refuses_a_vendor_unit_and_doctor_warns(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "systemd")
    _adopt(h)
    vendor = tmp_path / "usr" / "lib" / "systemd" / "user" / "x.service"
    monkeypatch.setattr(
        host_runtime_adopt, "_VENDOR_UNIT_ROOTS", (str(tmp_path / "usr/lib/systemd"),)
    )
    seams = h.seams()
    seams.backend = lambda launcher, bin_dir: _VendorPath(h.backend(launcher, bin_dir), vendor)
    with pytest.raises(host_runtime_adopt.AdoptRefused, match="x.service"):
        host_runtime_adopt.adopt(h.home, seams, allow_unverified_launcher=True)
    record = host_runtime_adopt.read_record(h.home)
    record["unit"]["path"] = str(vendor)
    host_runtime_adopt._write_record(h.home, record)
    (warning,) = host_runtime_adopt.unit_warnings(h.home)
    assert "x.service" in warning


class _VendorPath:
    def __init__(self, inner, path):
        self._inner = inner
        self._path = path

    def path(self, key):
        return self._path

    def __getattr__(self, name):
        return getattr(self._inner, name)


# ---------------------------------------------------------------- a system unit (bh-8vm3zf)


@pytest.fixture
def system(tmp_path, monkeypatch) -> Host:
    return Host(tmp_path, monkeypatch, "system")


def _nothing_written(h: Host, before: dict[str, object]) -> None:
    assert h.picture() == before
    assert not os.path.lexists(h.home / "current")
    assert not (h.home / "adopt").exists()
    assert not (h.home / "launcher").exists()
    assert h.staged == [] and h.launched == []


def test_a_system_unit_is_adopted_through_one_root_drop_in_and_unadopted_exactly(system):
    """The rehearsal's finding 1: no second (user) unit, the system unit itself runs the
    launcher, every root step goes through sudo -n, and unadopt restores the tree exactly."""
    system.legacy()
    base = (system.system_dir / SYSTEM_UNIT).read_bytes()
    before = system.picture()

    result = _adopt(system)

    assert result.action == "adopted" and result.unit == str(system.unit_path())
    assert not system.unit_dir.exists()  # no per-user unit, so no second daemon
    assert not any("--user" in call for call in system.commands.calls)
    assert (system.system_dir / SYSTEM_UNIT).read_bytes() == base
    text = system.unit_path().read_text()
    launcher = system.home / "launcher" / "bh-host-launch"
    assert f"\nExecStart=\nExecStart={launcher}\n" in text
    assert "\nRestart=always\n" in text
    assert f'Environment="BH_UNIT_BIN_DIR={system.bin_dir}"' in text
    data = system.unit_path().read_bytes()
    assert daemon_platform.unit_launcher_fronted(system.unit_path(), data)
    assert daemon_platform.unit_restarts_unconditionally(system.unit_path(), data)
    # The operator's own drop-in is kept.
    assert (system.unit_path().parent / "10-bd-path.conf").exists()
    assert all(call[:2] == ("sudo", "-n") for call in system.sudo.calls)
    assert system.sudo.systemctl() == [
        ("systemctl", "daemon-reload"),
        ("systemctl", "try-restart", SYSTEM_UNIT),
    ]
    record = json.loads((system.home / "adopt" / "adopt.json").read_text())
    assert record["unit"] == {
        "backend": "systemd-system",
        "path": str(system.unit_path()),
        "backup": None,
        "system_unit": SYSTEM_UNIT,
        "created_dir": False,
    }
    for name in ("bh", "bh-mcp", "bh-host-daemon"):
        assert os.readlink(system.local_bin / name) == str(system.bin_dir / name)
    assert host_runtime_adopt.unit_warnings(system.home) == []

    system.sudo.calls.clear()
    undone = host_runtime_adopt.unadopt(system.home, system.seams())

    assert undone.action == "unadopted"
    assert system.picture() == before
    assert not (system.home / "adopt").exists()
    commands = [call[2:] for call in system.sudo.calls]
    assert commands == [
        ("rm", "-f", "--", str(system.unit_path())),
        ("systemctl", "daemon-reload"),
        ("systemctl", "try-restart", SYSTEM_UNIT),  # once, after the links are back
    ]


def test_a_frame_with_a_system_unit_adopts_through_the_drop_in_and_adds_no_user_unit(system):
    """bh-dvcc4f.7: a frame whose daemon is the system unit takes the root drop-in path (the
    frame check settles the verified seal; the unit kind never reads ``frame``), so no
    per-user unit and no ``systemctl --user`` call can start a second daemon."""
    system.legacy()
    system.frame = True
    system.stage(VERSION)
    seal_path = system.home / "releases" / VERSION / ".bh-release"
    seal = json.loads(seal_path.read_text())
    seal["artifact_verified"] = True
    seal_path.write_text(json.dumps(seal))
    os.symlink(f"releases/{VERSION}", system.home / "current")
    base = (system.system_dir / SYSTEM_UNIT).read_bytes()

    result = host_runtime_adopt.adopt(system.home, system.seams())  # no unverified flag

    assert result.action == "adopted" and result.unit == str(system.unit_path())
    assert system.launched == []
    assert not system.unit_dir.exists()
    assert not any("--user" in call for call in system.commands.calls)
    assert (system.system_dir / SYSTEM_UNIT).read_bytes() == base
    assert daemon_platform.unit_launcher_fronted(
        system.unit_path(), system.unit_path().read_bytes()
    )
    record = json.loads((system.home / "adopt" / "adopt.json").read_text())
    assert record["unit"]["backend"] == "systemd-system"
    assert record["unit"]["system_unit"] == SYSTEM_UNIT
    assert all(call[:2] == ("sudo", "-n") for call in system.sudo.calls)


def test_a_drop_in_directory_adopt_created_is_removed_again(system):
    system.local_bin.mkdir(parents=True)
    os.symlink(str(system.uv_tool / "bh-host-daemon"), system.local_bin / "bh-host-daemon")
    system.plant_system_unit(dropins=False)
    before = system.picture()

    _adopt(system)
    record = json.loads((system.home / "adopt" / "adopt.json").read_text())
    assert record["unit"]["created_dir"] is True

    host_runtime_adopt.unadopt(system.home, system.seams())
    assert system.picture() == before
    assert ("rmdir", "--", str(system.unit_path().parent)) in [c[2:] for c in system.sudo.calls]


def test_a_system_unit_repair_reloads_and_restarts_once_more(system):
    system.legacy()
    _adopt(system)
    first = system.picture()
    system.sudo.calls.clear()

    _adopt(system)

    assert system.picture() == first
    assert not any(call[2] == "install" for call in system.sudo.calls)  # unchanged drop-in
    assert system.sudo.systemctl() == [
        ("systemctl", "daemon-reload"),
        ("systemctl", "try-restart", SYSTEM_UNIT),
    ]


def test_doctor_flags_a_missing_drop_in_and_adopt_repairs_it(system):
    system.legacy()
    _adopt(system)
    system.unit_path().unlink()

    (warning,) = host_runtime_adopt.unit_warnings(system.home)
    assert "is missing" in warning

    _adopt(system)
    assert host_runtime_adopt.unit_warnings(system.home) == []


@pytest.mark.parametrize(
    ("plant", "match"),
    [
        ({"bh_home": ""}, "does not set BH_HOME"),
        ({"bh_home": "%h/.beadhive"}, "uses a systemd specifier"),
        ({"user": None}, "as root, not as agent"),
        ({"user": "someone-else"}, "as someone-else, not as agent"),
    ],
)
def test_an_ambiguous_system_unit_refuses_before_any_write(system, plant, match):
    system.local_bin.mkdir(parents=True)
    os.symlink(str(system.uv_tool / "bh-host-daemon"), system.local_bin / "bh-host-daemon")
    system.plant_system_unit(**plant)
    before = system.picture()

    with pytest.raises(host_runtime_adopt.AdoptRefused, match=match):
        _adopt(system)

    _nothing_written(system, before)
    assert system.sudo.calls == [] and system.commands.calls == []


def test_sudo_without_a_nopasswd_rule_refuses_before_any_write(system):
    system.legacy()
    before = system.picture()
    system.sudo.denied = True

    with pytest.raises(daemon_supervisor.SupervisorUnavailableError, match="sudo -n"):
        _adopt(system)

    _nothing_written(system, before)
    assert [call[2:] for call in system.sudo.calls] == [("true",)]


def test_a_system_unit_for_another_bh_home_keeps_the_user_unit(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "systemd")
    h.legacy()
    h.plant_system_unit(bh_home="/var/lib/beadhive/host")

    _adopt(h)

    record = json.loads((h.home / "adopt" / "adopt.json").read_text())
    assert record["unit"]["backend"] == "systemd-user"
    assert h.sudo.calls == []


def test_a_user_unit_adoption_refuses_a_system_unit_that_appeared_since(tmp_path, monkeypatch):
    h = Host(tmp_path, monkeypatch, "systemd")
    h.legacy()
    before = h.picture()
    _adopt(h)
    h.plant_system_unit()

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="unadopt, then adopt"):
        _adopt(h)

    host_runtime_adopt.unadopt(h.home, h.seams())  # driven by the record, not by detection
    (h.system_dir / SYSTEM_UNIT).unlink()
    shutil.rmtree(h.system_dir / f"{SYSTEM_UNIT}.d")
    h.system_dir.rmdir()
    assert h.picture() == before


def test_unadopt_refuses_when_the_system_unit_is_gone_unless_forced(system):
    system.legacy()
    _adopt(system)
    (system.system_dir / SYSTEM_UNIT).unlink()

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="missing the system unit "):
        host_runtime_adopt.unadopt(system.home, system.seams())
    assert system.unit_path().exists()

    result = host_runtime_adopt.unadopt(system.home, system.seams(), force=True)
    assert any("restored although missing: the system unit" in n for n in result.notes)
    assert not system.unit_path().exists()


def test_a_linger_refusal_comes_before_any_write(tmp_path, monkeypatch):
    """The rehearsal's section 11: with linger off, adopt refused only at its unit step, after
    the first pointer, the launcher and the links."""
    h = Host(tmp_path, monkeypatch, "systemd")
    h.local_bin.mkdir(parents=True)
    os.symlink(str(h.uv_tool / "bh"), h.local_bin / "bh")
    h.commands.answers[("loginctl", "show-user", "1234", "-p", "Linger", "--value")] = (
        0,
        "no\n",
        "",
    )
    before = h.picture()

    with pytest.raises(daemon_supervisor.SupervisorUnavailableError, match="enable-linger"):
        _adopt(h)

    _nothing_written(h, before)


def test_a_record_naming_a_system_unit_without_a_name_is_refused(system):
    system.legacy()
    _adopt(system)
    path = system.home / "adopt" / "adopt.json"
    record = json.loads(path.read_text())
    record["unit"]["system_unit"] = "../evil"
    path.write_text(json.dumps(record))

    with pytest.raises(host_runtime_adopt.AdoptRefused, match="without a unit name"):
        host_runtime_adopt.unadopt(system.home, system.seams())
    (warning,) = host_runtime_adopt.unit_warnings(system.home)
    assert "without a unit name" in warning


def test_cli_adopt_and_unadopt_a_system_unit(system, monkeypatch):
    system.legacy()
    before = system.picture()
    monkeypatch.setattr(
        host_runtime_adopt, "default_seams", lambda home, wheel=None: system.seams()
    )
    runner = CliRunner()

    adopted = runner.invoke(host_cli.app, ["runtime", "adopt", "--allow-unverified-launcher"])
    assert adopted.exit_code == 0, adopted.output
    assert f"the system unit {SYSTEM_UNIT} runs the launcher" in adopted.output

    undone = runner.invoke(host_cli.app, ["runtime", "unadopt", "--json"])
    assert undone.exit_code == 0, undone.output
    assert system.picture() == before


def test_unit_settings_follow_systemd_precedence(tmp_path):
    unit_dir = tmp_path
    (unit_dir / SYSTEM_UNIT).write_text(
        "[Unit]\nDescription=x\nUser=ignored\n[Service]\nUser=one\n"
        'Environment="BH_HOME=/a" OTHER=1\nEnvironment=\n'
        "Environment=BH_HOME=/b\n"
    )
    drop = unit_dir / f"{SYSTEM_UNIT}.d"
    drop.mkdir()
    (drop / "20-user.conf").write_text("[Service]\nUser=two\n")
    # adopt's own drop-in never decides which unit this is.
    (drop / host_runtime_adopt.DROP_IN_NAME).write_text("[Service]\nEnvironment=BH_HOME=/z\n")
    assert host_runtime_adopt.system_unit_settings(unit_dir, SYSTEM_UNIT) == ("/b", "", "two")

    env = tmp_path / "env"
    env.write_text("SECRET_NAME=dummy\nexport BH_HOME='/c'\n")
    (drop / "30-env.conf").write_text(f"[Service]\nEnvironmentFile={env}\n")
    assert host_runtime_adopt.system_unit_settings(unit_dir, SYSTEM_UNIT)[0] == "/c"

    (drop / "40-env.conf").write_text(f"[Service]\nEnvironmentFile=-{tmp_path / 'absent'}\n")
    assert host_runtime_adopt.system_unit_settings(unit_dir, SYSTEM_UNIT)[0] == "/c"

    (drop / "50-env.conf").write_text(f"[Service]\nEnvironmentFile={tmp_path / 'absent'}\n")
    bh_home, why, _user = host_runtime_adopt.system_unit_settings(unit_dir, SYSTEM_UNIT)
    assert bh_home is None and "cannot be read" in why

    (drop / "50-env.conf").unlink()
    (drop / "60-unreadable.conf").mkdir()  # reading a directory fails like an unreadable file
    bh_home, why, _user = host_runtime_adopt.system_unit_settings(unit_dir, SYSTEM_UNIT)
    assert bh_home is None and "60-unreadable.conf cannot be read" in why


@pytest.mark.reads_repo(paths=["deploy/systemd/beadhive-host.service"])
def test_the_shipped_system_unit_is_recognised_when_it_runs_this_home(system):
    shipped = Path(__file__).resolve().parents[1] / "deploy" / "systemd" / SYSTEM_UNIT
    text = shipped.read_text()
    assert "Environment=BH_HOME=/var/lib/beadhive/host" in text and "User=bees" in text
    system.system_dir.mkdir()
    (system.system_dir / SYSTEM_UNIT).write_text(
        text.replace("/var/lib/beadhive/host", str(system.home)).replace(
            "User=bees", f"User={ACCOUNT}"
        )
    )
    assert host_runtime_adopt.system_unit_for(system.home, system.seams()) == SYSTEM_UNIT
    (system.system_dir / SYSTEM_UNIT).write_text(text)  # another BH_HOME: not this host's
    assert host_runtime_adopt.system_unit_for(system.home, system.seams()) is None


def test_planted_sudo_and_systemctl_end_to_end(system):
    """The real command runner, a planted ``sudo`` and ``systemctl`` on disk, and the real
    ``install``/``rm``/``rmdir`` on the scratch tree: the argv adopt builds works as written."""
    fakes = system.root / "fakes"
    fakes.mkdir()
    log = system.root / "root.log"
    sudo = fakes / "sudo"
    sudo.write_text(
        "#!/bin/sh\n"
        '[ "$1" = "-n" ] || { echo "sudo: expected -n" >&2; exit 1; }\n'
        "shift\n"
        f"printf '%s\\n' \"$*\" >> '{log}'\n"
        'exec "$@"\n'
    )
    systemctl = fakes / "systemctl"
    systemctl.write_text("#!/bin/sh\nexit 0\n")
    for fake in (sudo, systemctl):
        fake.chmod(0o755)

    def backend(unit, launcher, bin_dir):
        return host_runtime_adopt.SystemUnitDropIn(
            unit,
            staging=system.home / "adopt",
            unit_dir=system.system_dir,
            launcher=launcher,
            unit_bin_dir=bin_dir,
            sudo=(str(sudo), "-n"),
            systemctl=str(systemctl),
        )

    system.local_bin.mkdir(parents=True)
    os.symlink(str(system.uv_tool / "bh-host-daemon"), system.local_bin / "bh-host-daemon")
    system.plant_system_unit(dropins=False)
    before = system.picture()
    seams = system.seams()
    seams.system_backend = backend

    host_runtime_adopt.adopt(system.home, seams, allow_unverified_launcher=True)
    assert system.unit_path().stat().st_mode & 0o777 == 0o644
    assert daemon_platform.unit_launcher_fronted(
        system.unit_path(), system.unit_path().read_bytes()
    )
    assert not list((system.home / "adopt").glob(f".{host_runtime_adopt.DROP_IN_NAME}.*"))

    host_runtime_adopt.unadopt(system.home, seams)
    assert system.picture() == before
    lines = log.read_text().splitlines()
    assert lines[0] == "true"
    assert lines[1].startswith("install -D -m 0644 -T ")
    assert lines[-1] == f"{systemctl} try-restart {SYSTEM_UNIT}"
    assert f"rmdir -- {system.unit_path().parent}" in lines


# --------------------------------------------------------- a frame, the real launcher (bh-dvcc4f.8)

# The frame adoption rehearsal's native checks (docs/runbooks/frame-adoption-rehearsal-2026-12.md),
# kept as tests: the first pointer from a verified seal, `--rollout` through the real binary's
# argument parsing, and the launcher's start mode, which never declares a rollout. Each runs the
# built `bh` named by BH_HOST_LAUNCH_BIN on a scratch home; the daemons are planted scripts and
# the gate's wall clock is injected.

_CRASHING_DAEMON = """#!/bin/sh
# planted: log which release ran this daemon, then crash
echo "$(basename "$(dirname "$(dirname "$0")")")" >> "$BH_HOME/../daemon.log"
exit 3
"""
# A planted `bh` for a rollback's `from`: its `bh config validate` passes and runs no payload.
_VALIDATE_STUB = '#!/bin/sh\n[ "$1 $2" = "config validate" ] && exit 0\nexit 64\n'


def _real_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Host, Path]:
    """The factory's shape on a scratch home: a frame (``host.frame_id`` in
    ``$BH_HOME/config.yaml``, which the launcher reads), the daemon in a planted system unit,
    and a catalog that seals ``artifact_verified: true``. Staging copies the built ``bh``
    (plus a per-version tail, so a promotion is visible) and a planted crashing daemon."""
    built = _built_bh()
    assert built is not None
    h = Host(tmp_path, monkeypatch, "system")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(h.root / "xdg"))
    monkeypatch.delenv("BH_CONFIG", raising=False)
    monkeypatch.delenv("WS_CONFIG", raising=False)
    h.legacy()
    h.frame = True
    h.verified = True
    (h.home / "config.yaml").write_text("host:\n  frame_id: rehearsal-frame\n")
    plain = h.stage

    def stage(version: str) -> None:
        plain(version)
        bin_dir = h.home / "releases" / version / "bin"
        (bin_dir / "bh").write_bytes(built.read_bytes() + b"\0" + version.encode())
        (bin_dir / "bh-host-daemon").write_text(_CRASHING_DAEMON)
        for name in ("bh", "bh-host-daemon"):
            (bin_dir / name).chmod(0o755)

    h.stage = stage  # type: ignore[method-assign]
    return h, built


def _real_seams(h: Host) -> host_runtime_adopt.Seams:
    seams = h.seams()
    seams.launch = host_runtime_adopt._launch(h.home)
    return seams


def _launch_out(h: Host, *args: str) -> tuple[int, str]:
    found = host_runtime_reader.launcher_command(h.home)
    assert found is not None
    program, argv0 = found
    done = subprocess.run(
        [argv0, *args],
        executable=program,
        env={**os.environ, "BH_HOME": str(h.home)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def _switch_json(h: Host) -> dict:
    return json.loads((h.home / "switch.json").read_text())


@pytest.mark.skipif(_built_bh() is None, reason="set BH_HOST_LAUNCH_BIN to a built bh")
def test_a_frame_adopts_its_first_pointer_from_a_verified_seal_through_the_real_launcher(
    tmp_path, monkeypatch
):
    """Rehearsal section 6: no ``current``, no flag; adopt stages the running version, the real
    ``bh-host-launch switch`` makes the first pointer, and the system unit gets the drop-in."""
    h, _ = _real_frame(tmp_path, monkeypatch)
    base = (h.system_dir / SYSTEM_UNIT).read_bytes()

    result = host_runtime_adopt.adopt(h.home, _real_seams(h))

    assert result.action == "adopted" and result.release == VERSION
    assert h.staged == [VERSION]
    assert os.readlink(h.home / "current") == f"releases/{VERSION}"
    assert not (h.home / "switch.json").exists()  # the first pointer writes no record
    release_bh = (h.home / "releases" / VERSION / "bin" / "bh").read_bytes()
    assert (h.home / "launcher" / "bh-host-launch").read_bytes() == release_bh
    assert daemon_platform.unit_launcher_fronted(h.unit_path(), h.unit_path().read_bytes())
    assert (h.system_dir / SYSTEM_UNIT).read_bytes() == base
    assert not h.unit_dir.exists()  # no per-user unit beside the system unit
    code, out = _launch_out(h, "status")
    assert code == 0 and "frame     true" in out


@pytest.mark.skipif(_built_bh() is None, reason="set BH_HOST_LAUNCH_BIN to a built bh")
@pytest.mark.parametrize("rollout", [False, True])
def test_the_real_launcher_refuses_a_frame_first_pointer_from_an_unverified_seal(
    tmp_path, monkeypatch, rollout
):
    """Rehearsal section 7: ``--rollout`` never admits an unverified first pointer (exit 5)."""
    h, _ = _real_frame(tmp_path, monkeypatch)
    h.verified = False
    h.stage(VERSION)
    launch = host_runtime_adopt._launch(h.home)

    code, out = launch("switch", [VERSION, *(["--rollout"] if rollout else [])], VERSION)

    assert code == 5, out
    assert "artifact_verified: false" in out
    assert not os.path.lexists(h.home / "current")
    with pytest.raises(host_runtime_adopt.AdoptRefused, match="not artifact_verified: true"):
        host_runtime_adopt.adopt(h.home, _real_seams(h))
    assert not os.path.lexists(h.home / "current")


@pytest.mark.skipif(_built_bh() is None, reason="set BH_HOST_LAUNCH_BIN to a built bh")
def test_rollout_is_wired_end_to_end_through_the_real_launcher_on_a_frame(tmp_path, monkeypatch):
    """Rehearsal section 8, the slice 1 review's item (a): ``switch`` and ``rollback`` take
    ``--rollout``, every other subcommand refuses it as a usage error (exit 2), and without it
    a frame still exits 5, through the Python wrapper too. Then the gate holds the switch, the
    operator confirms, and a later switch is rolled back with ``--rollout``."""
    from beadhive import host_runtime_gate as gate
    from beadhive import host_runtime_verbs as verbs

    h, _ = _real_frame(tmp_path, monkeypatch)
    host_runtime_adopt.adopt(h.home, _real_seams(h))
    first, later = "0.46.0", "0.47.0"
    h.stage(first)

    for args in (
        ["confirm"],
        ["hold"],
        ["status"],
        ["reconcile"],
        ["prune"],
        ["ready", "ready", "--nonce", "n", "--attempt", "1"],
    ):
        code, out = _launch_out(h, *args, "--rollout")
        assert code == 2, (args, out)
        assert f"{args[0]} does not take --rollout" in out
    assert _launch_out(h, "switch", first)[0] == 5
    assert _launch_out(h, "rollback")[0] == 5
    wrapped = verbs.delegate(
        h.home,
        "switch",
        verbs.switch_args(first, nonce=None, state=None, as_json=False),
        runner=lambda argv, **kw: subprocess.run(argv, capture_output=True, **kw),
    )
    assert wrapped == 5  # `bh host runtime switch` passes no --rollout
    assert not (h.home / "switch.json").exists()
    assert os.readlink(h.home / "current") == f"releases/{VERSION}"

    code, out = _launch_out(h, "switch", first, "--rollout")
    assert code == 0, out
    assert _switch_json(h)["state"] == "pending"
    assert os.readlink(h.home / "current") == f"releases/{first}"

    # The gate on a frame: the beat leg is inconclusive, so at gate_s it holds (no rollback).
    context = gate.detect(h.home, prefix=h.home / "releases" / first)
    assert context is not None
    started = gate.parse_timestamp(context.record.started_at)
    clock = {"now": started + 1.0}
    runner = gate.GateRunner(
        context,
        launch=gate.Launch(h.home),
        is_ready=lambda: True,
        beat=gate.no_in_daemon_beat,
        wall=lambda: clock["now"],
        conformance_path=h.root / "no-conformance.json",
    )
    assert runner.tick().action == "wait"
    clock["now"] = started + context.record.gate_s
    held = runner.tick()
    assert (held.action, held.reason) == ("hold", "gate-timeout")
    assert (_switch_json(h)["state"], _switch_json(h)["reason"]) == ("held", "gate-timeout")

    confirmed = verbs.delegate(
        h.home,
        "confirm",
        verbs.confirm_args(nonce=None, state=None, as_json=False),
        runner=lambda argv, **kw: subprocess.run(argv, capture_output=True, **kw),
    )
    assert confirmed == 0
    assert _switch_json(h)["state"] == "confirmed"
    assert os.readlink(h.home / "previous") == f"releases/{VERSION}"
    first_bh = h.home / "releases" / first / "bin" / "bh"
    assert (h.home / "launcher" / "bh-host-launch").read_bytes() == first_bh.read_bytes()

    h.stage(later)
    assert _launch_out(h, "switch", later, "--rollout")[0] == 0
    first_bh.write_text(_VALIDATE_STUB)  # `from`'s config check; the launcher is a copy
    code, out = _launch_out(h, "rollback", "--rollout", "--reason", "operator-rollback")
    assert code == 0, out
    rec = _switch_json(h)
    assert (rec["state"], rec["reason"]) == ("rolled-back", "operator-rollback")
    assert os.readlink(h.home / "current") == f"releases/{first}"


@pytest.mark.skipif(_built_bh() is None, reason="set BH_HOST_LAUNCH_BIN to a built bh")
def test_the_real_launcher_start_mode_never_declares_a_rollout(tmp_path, monkeypatch):
    """The slice 1 review's item (b): the start mode builds its context with ``rollout``
    false, so on a frame its crash-loop rollback is refused and it runs ``current``."""
    h, _ = _real_frame(tmp_path, monkeypatch)
    host_runtime_adopt.adopt(h.home, _real_seams(h))
    target = "0.46.0"
    h.stage(target)
    assert _launch_out(h, "switch", target, "--rollout")[0] == 0
    (h.home / "runtime.json").write_text(json.dumps({"format": 1, "max_failures": 1}))

    code, out = _launch_out(h)  # no subcommand: the daemon unit's program

    assert code == 3, out  # the planted daemon's own exit, from `current`
    assert "failure 1 of 1" in out
    assert "no rollback" in out and "frame grant" in out and "running current" in out
    rec = _switch_json(h)
    assert (rec["state"], rec["failures"]) == ("pending", 1)
    assert os.readlink(h.home / "current") == f"releases/{target}"
    assert (h.root / "daemon.log").read_text().splitlines() == [target, target]
