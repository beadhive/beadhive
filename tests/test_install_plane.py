"""`install_plane` — which plane this bh runs under, and what upgrading it means there (bh-jmw0).

The defect: doctor emitted `uv tool install --force 'beadhive[otel]'` unconditionally, from three
call sites. The TOOL was right — bh comes from uv on every plane — but the advice was not:

  * it dropped the version pin `just local-install` derives from the tag (scripts/release-pin.sh),
    so following it moved a provisioned host off the pin install.sh established;
  * it named one step of that plane's TWO, since flake.lock pins the toolchain separately;
  * inside the image it described a repair the next `docker compose up` discards.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beadhive import install_plane


@pytest.fixture
def outside_container(monkeypatch):
    """Neutralise the container marker so filesystem-driven cases are what is under test."""
    monkeypatch.delenv("BH_IN_CONTAINER", raising=False)


# ---- detection ------------------------------------------------------------------------------


def test_the_container_marker_wins_over_every_filesystem_tell(monkeypatch, tmp_path):
    """Order is policy: nothing done inside the image survives, whatever the filesystem says, so
    the container answer must not be reachable-around by an editable checkout or a nix profile."""
    monkeypatch.setenv("BH_IN_CONTAINER", "1")
    profile = tmp_path / ".nix-profile" / "bin"
    profile.mkdir(parents=True)

    assert install_plane.detect(package_dir=tmp_path / "src" / "beadhive", profile_bin=profile) == (
        install_plane.CONTAINER
    )


def test_a_source_checkout_is_editable_even_on_a_provisioned_host(outside_container, tmp_path):
    """A host can be both. Once bh runs from source, HOW it originally got there stops mattering:
    the upgrade is to edit the checkout."""
    profile = tmp_path / ".nix-profile" / "bin"
    profile.mkdir(parents=True)

    plane = install_plane.detect(package_dir=tmp_path / "src" / "beadhive", profile_bin=profile)

    assert plane == install_plane.EDITABLE


def test_a_nix_toolchain_profile_means_provisioned(outside_container, tmp_path, monkeypatch):
    """The tell that separates a provisioned host from an ad-hoc PyPI install: `just
    local-install` step 1 creates the toolchain profile, an ad-hoc `uv tool install` never does."""
    monkeypatch.setattr(install_plane, "_is_editable", lambda package_dir=None: False)
    profile = tmp_path / ".nix-profile" / "bin"
    profile.mkdir(parents=True)

    assert install_plane.detect(profile_bin=profile) == install_plane.PROVISIONED


def test_no_toolchain_profile_means_an_ad_hoc_pypi_install(
    outside_container, tmp_path, monkeypatch
):
    monkeypatch.setattr(install_plane, "_is_editable", lambda package_dir=None: False)

    assert install_plane.detect(profile_bin=tmp_path / "absent") == install_plane.PYPI


# ---- what upgrading MEANS, per plane ---------------------------------------------------------


def test_a_provisioned_upgrade_names_both_halves_and_keeps_the_pin():
    """The defect in one assertion: the old hint was one unpinned command. flake.lock and the
    release pin move independently, so the toolchain half cannot go unsaid, and an unpinned
    reinstall silently moves the host off the version its tag established."""
    steps = install_plane.upgrade_steps(install_plane.PROVISIONED, pin="0.8.0")

    assert steps == ["nix profile upgrade --all", "uv tool install --force 'beadhive[otel]==0.8.0'"]


def test_an_unknown_pin_yields_an_honest_unpinned_command():
    """bh cannot preserve a pin it was not given. Emitting the command unpinned is honest;
    inventing a version here would make this module the second place a version is written down,
    which is exactly what scripts/release-pin.sh exists to prevent."""
    steps = install_plane.upgrade_steps(install_plane.PROVISIONED)

    assert steps[-1] == "uv tool install --force 'beadhive[otel]'"


def test_a_container_is_never_told_to_reinstall():
    assert install_plane.upgrade_steps(install_plane.CONTAINER) == []

    described = "\n".join(install_plane.describe(install_plane.CONTAINER))
    assert "uv tool install" not in described
    assert "rebuild the image" in described


def test_the_pypi_path_is_told_to_move_off():
    """bh-xl9udo: uv tool, pipx and pip are no longer the path forward, so the advice is how to
    leave, never how to upgrade in place."""
    described = "\n".join(install_plane.describe(install_plane.PYPI))

    assert "move off" in described
    assert "uv tool upgrade" not in described
    assert "brew install beadhive/tap/beadhive" in described
    assert "uv tool uninstall beadhive" in described
    assert "release pointer" in described
    command = described.index("otherwise: uv tool uninstall")
    assert described.index("NEVER uv tool uninstall on a host that adopted") < command
    assert described.index("do NOT uninstall") < command
    assert "~/Library/LaunchAgents" in described
    assert "bh-mcp" in described and "bh host runtime adopt" in described


@pytest.mark.parametrize("plane", [install_plane.NATIVE, install_plane.FLAKE])
def test_a_moved_host_is_never_told_to_move_or_to_use_uv_tool(plane):
    described = "\n".join(install_plane.describe(plane))

    assert described.startswith("upgrade:")
    assert "move off" not in described
    assert "uv tool" not in described


def test_a_stamped_native_payload_and_a_nix_store_package_are_not_pypi(
    installed_not_editable, tmp_path
):
    env = tmp_path / "payload" / "0.54.9"
    pkg = env / "lib" / "python3.12" / "site-packages" / "beadhive"
    pkg.mkdir(parents=True)
    profile = tmp_path / "profile"
    profile.mkdir()

    absent = tmp_path / "absent"
    assert install_plane.detect(package_dir=pkg, profile_bin=absent) == install_plane.PYPI
    (env / ".bh-stamp").write_text("{}")
    for bin_dir in (absent, profile):
        assert install_plane.detect(package_dir=pkg, profile_bin=bin_dir) == install_plane.NATIVE

    store = Path("/nix/store/x-beadhive/lib/python3.12/site-packages/beadhive")
    assert install_plane.detect(package_dir=store, profile_bin=absent) == install_plane.FLAKE


def test_an_undetermined_plane_lists_candidates_instead_of_guessing():
    """A wrong guess the operator cannot see is the defect being removed. They know which host
    they are on; bh does not have to."""
    described = "\n".join(install_plane.describe(install_plane.UNKNOWN, pin="0.8.0"))

    assert "could not determine" in described
    assert "nix profile upgrade --all" in described  # the provisioned candidate
    assert "brew install beadhive/tap/beadhive" in described  # the pypi candidate
    assert "uninstall beadhive" not in described
    assert "just install" in described  # the editable candidate


def test_an_editable_checkout_is_upgraded_by_its_own_checkout():
    assert install_plane.upgrade_steps(install_plane.EDITABLE) == ["just install"]


# ---- the release-pointer plane (bh-h530od) ---------------------------------------------------
#
# The fixture mirrors the factory's adopted layout: `~/.local/bin/bh -> ~/.beadhive/bin/bh ->
# ~/.beadhive/current/bin/bh`, `~/.beadhive -> /data/.../beadhive`, `current -> releases/0.54.5`,
# and the running package at `releases/0.54.5/lib/python3.12/site-packages/beadhive`. Everything
# lives under tmp_path; nothing reads the real host.


def _adopted_home(tmp_path, *, version="0.54.5", seal=True, current=True):
    """A fake BH_HOME with one staged release, the `current` pointer and the bin link chain.
    Returns (home, the running package dir as the resolved path the process would see)."""
    home = tmp_path / "data" / "beadhive"
    release = home / "releases" / version
    pkg = release / "lib" / "python3.12" / "site-packages" / "beadhive"
    pkg.mkdir(parents=True)
    (release / "bin").mkdir()
    (release / "bin" / "bh").write_text("#!/bin/sh\n")
    if seal:
        (release / ".bh-release").write_text(json.dumps({"format": 1, "version": version}))
    if current:
        (home / "current").symlink_to(f"releases/{version}")
    (home / "bin").mkdir()
    (home / "bin" / "bh").symlink_to(home / "current" / "bin" / "bh")
    dot = tmp_path / "user" / ".beadhive"
    dot.parent.mkdir(parents=True)
    dot.symlink_to(home)
    local_bin = tmp_path / "user" / ".local" / "bin"
    local_bin.mkdir(parents=True)
    (local_bin / "bh").symlink_to(dot / "bin" / "bh")
    return home, pkg.resolve()


@pytest.fixture
def installed_not_editable(outside_container, monkeypatch):
    """The test env's own beadhive is an editable install; pin that tell off so the filesystem
    layout under tmp_path is what is under test."""
    monkeypatch.setattr(install_plane, "_is_editable", lambda package_dir=None: False)


def test_the_fixture_resolves_like_the_factory(tmp_path):
    """Guard on the fixture itself: the PATH `bh` resolves under releases/<v>, as on the host."""
    home, _pkg = _adopted_home(tmp_path)
    bh = tmp_path / "user" / ".local" / "bin" / "bh"

    assert bh.resolve() == (home / "releases" / "0.54.5" / "bin" / "bh").resolve()


def test_an_adopted_host_is_the_release_pointer_even_with_a_nix_profile(
    installed_not_editable, tmp_path
):
    """The factory has both. The nix answer there upgrades a uv env nothing runs, so the release
    pointer must be decided before PROVISIONED."""
    _home, pkg = _adopted_home(tmp_path)
    profile = tmp_path / ".nix-profile" / "bin"
    profile.mkdir(parents=True)

    assert install_plane.detect(package_dir=pkg, profile_bin=profile) == (
        install_plane.RELEASE_POINTER
    )


def test_the_running_release_need_not_be_current(installed_not_editable, tmp_path):
    """Mid-switch, an older process still runs releases/<old> while `current` names <new>. The
    upgrade verbs are the same either way, so this is still the release pointer."""
    home, pkg = _adopted_home(tmp_path, version="0.54.4")
    newer = home / "releases" / "0.54.5"
    newer.mkdir()
    (newer / ".bh-release").write_text(json.dumps({"format": 1, "version": "0.54.5"}))
    (home / "current").unlink()
    (home / "current").symlink_to("releases/0.54.5")

    pointer = install_plane.release_pointer(pkg)

    assert pointer is not None
    assert (pointer.release, pointer.current) == ("0.54.4", "0.54.5")
    assert install_plane.detect(package_dir=pkg, profile_bin=tmp_path / "absent") == (
        install_plane.RELEASE_POINTER
    )


@pytest.mark.parametrize(
    ("seal", "current", "why"),
    [
        (False, True, "an unsealed release is never run by the launcher: a host mid-stage"),
        (True, False, "no `current` pointer: staged but not adopted"),
    ],
)
def test_half_a_release_pointer_is_unknown_not_a_guess(
    installed_not_editable, tmp_path, seal, current, why
):
    _home, pkg = _adopted_home(tmp_path, seal=seal, current=current)
    profile = tmp_path / ".nix-profile" / "bin"
    profile.mkdir(parents=True)

    assert install_plane.detect(package_dir=pkg, profile_bin=profile) == install_plane.UNKNOWN, why


def test_a_releases_dir_without_a_version_is_not_the_release_pointer(
    installed_not_editable, tmp_path
):
    """The factory's BH_HOME also carries `releases/beadhive-0.25.4`-style archives from before
    the pointer; a package under one of those is not an adopted bh."""
    pkg = tmp_path / "home" / "releases" / "beadhive-0.25.4" / "lib" / "beadhive"
    pkg.mkdir(parents=True)

    assert install_plane.release_pointer(pkg) is None
    assert install_plane.detect(package_dir=pkg, profile_bin=tmp_path / "absent") == (
        install_plane.PYPI
    )


def test_release_pointer_steps_are_stage_switch_confirm_at_the_target():
    steps = install_plane.upgrade_steps(install_plane.RELEASE_POINTER, pin="0.55.0")

    assert steps == [
        "bh host runtime stage 0.55.0",
        "bh host runtime switch 0.55.0",
        "bh host runtime confirm",
    ]


def test_release_pointer_steps_without_a_pin_name_the_slot_not_a_version():
    """Stage and switch take a version, so the slot stays visible rather than going unpinned."""
    steps = install_plane.upgrade_steps(install_plane.RELEASE_POINTER)

    assert steps[0] == "bh host runtime stage <version>"
    assert steps[1] == "bh host runtime switch <version>"


def test_a_frame_switches_through_the_launcher_with_rollout(tmp_path):
    """`bh host runtime switch` exits 5 on a frame (runbook 8.3), so the frame's switch is the
    launcher's, against this host's BH_HOME."""
    home = tmp_path / "data" / "beadhive"

    steps = install_plane.upgrade_steps(
        install_plane.RELEASE_POINTER, pin="0.55.0", frame=True, home=home
    )

    assert steps == [
        "bh host runtime stage 0.55.0",
        f"BH_HOME={home} {home}/launcher/bh-host-launch switch 0.55.0 --rollout",
        "bh host runtime confirm",
    ]


def test_release_pointer_advice_names_the_rollback_and_never_uv():
    described = "\n".join(
        install_plane.describe(install_plane.RELEASE_POINTER, pin="0.55.0", frame=False)
    )

    assert "bh host runtime stage 0.55.0" in described
    assert "bh host runtime switch 0.55.0" in described
    assert "bh host runtime confirm" in described
    assert "bh host runtime rollback" in described
    assert "uv tool" not in described
    assert "--rollout" not in described  # a non-frame host is not sent down the frame path


def test_frame_advice_takes_the_frame_out_of_service_and_names_its_rollback(tmp_path):
    home = tmp_path / "data" / "beadhive"

    described = "\n".join(
        install_plane.describe(install_plane.RELEASE_POINTER, pin="0.55.0", frame=True, home=home)
    )

    assert f"{home}/launcher/bh-host-launch switch 0.55.0 --rollout" in described
    assert "cordon" in described
    assert "rollback --rollout --reason operator-rollback" in described
    assert "8.3" in described
    assert "bh host runtime switch 0.55.0" not in described  # exits 5 on a frame


def test_an_unknown_frame_gives_both_switch_forms_with_their_condition():
    described = "\n".join(
        install_plane.describe(install_plane.RELEASE_POINTER, pin="0.55.0", frame=None)
    )

    assert "bh host runtime switch 0.55.0" in described
    assert "if this host is a frame" in described
    assert '"$BH_HOME"/launcher/bh-host-launch switch 0.55.0 --rollout' in described


def test_an_undetermined_plane_lists_the_release_pointer_with_its_condition():
    lines = install_plane.describe(install_plane.UNKNOWN, pin="0.8.0")
    described = "\n".join(lines)

    assert "bh host runtime stage 0.8.0" in described
    assert "releases/<v> through `current`" in described
    for plane in (
        install_plane.RELEASE_POINTER,
        install_plane.PROVISIONED,
        install_plane.PYPI,
        install_plane.EDITABLE,
    ):
        assert install_plane.CONDITIONS[plane] in described


@pytest.mark.parametrize(
    ("plane", "expected"),
    [
        (install_plane.EDITABLE, ["upgrade: just install"]),
        (
            install_plane.PROVISIONED,
            [
                "upgrade (both steps — the toolchain and bh are pinned separately):",
                "           nix profile upgrade --all",
                "           uv tool install --force 'beadhive[otel]==0.8.0'",
            ],
        ),
        (
            install_plane.PYPI,
            list(install_plane.MOVE_OFF_PYPI),
        ),
    ],
)
def test_the_other_planes_advice_is_unchanged(plane, expected):
    """bh-h530od adds a plane; it must not move a byte of anyone else's advice."""
    assert install_plane.describe(plane, pin="0.8.0") == expected


def test_advice_reads_home_and_frame_through_its_seams(installed_not_editable, tmp_path):
    """`advice` is the one entry point the printers use; on an adopted frame it spells the
    launcher against the detected BH_HOME. The frame probe is injected — no host config read."""
    home, pkg = _adopted_home(tmp_path)

    described = "\n".join(install_plane.advice(pin="0.55.0", package_dir=pkg, frame=lambda: True))

    assert f"{home.resolve()}/launcher/bh-host-launch switch 0.55.0 --rollout" in described


def test_advice_off_the_release_pointer_never_probes_the_frame(
    installed_not_editable, tmp_path, monkeypatch
):
    pkg = tmp_path / "site-packages" / "beadhive"
    pkg.mkdir(parents=True)
    monkeypatch.setattr(install_plane, "_NIX_PROFILE_BIN", tmp_path / "absent")

    def _no_probe():
        raise AssertionError("frame probed off the release-pointer plane")

    lines = install_plane.advice(package_dir=pkg, frame=_no_probe)

    assert lines == install_plane.describe(install_plane.PYPI)


def test_an_unreadable_host_config_means_could_not_tell(monkeypatch):
    from beadhive import host

    def _boom():
        raise OSError("host.yaml unreadable")

    monkeypatch.setattr(host, "frame_enrolled", _boom)

    assert install_plane._frame_enrolled() is None


@pytest.mark.parametrize("metadata", ["uv-receipt.toml", "pipx_metadata.json"])
def test_a_uv_or_pipx_env_is_pypi_even_with_a_nix_profile(
    installed_not_editable, tmp_path, metadata
):
    env, profile = tmp_path / "env", tmp_path / "profile"
    env.mkdir()
    profile.mkdir()
    pkg = env / "lib" / "python3.12" / "site-packages" / "beadhive"

    def plane():
        return install_plane.detect(package_dir=pkg, profile_bin=profile, prefix=env)

    assert plane() == install_plane.PROVISIONED
    (env / metadata).write_text("")
    assert plane() == install_plane.PYPI


@pytest.mark.parametrize(
    ("direct_url", "source"),
    [
        ('{"url": "file:///src/beadhive", "dir_info": {}}', True),
        ('{"url": "https://x/beadhive.whl", "archive_info": {}}', False),
        (None, False),
    ],
)
def test_a_just_install_source_build_is_not_told_to_move_off(monkeypatch, direct_url, source):
    import importlib.metadata as md

    class _Dist:
        def read_text(self, _name):
            return direct_url

    monkeypatch.setattr(md, "distribution", lambda _name: _Dist())
    assert install_plane._is_source_build() is source
