"""Unit tests for ws.setup — probe table, cache I/O, gate logic.

Covers:
- Gate allow-list: setup / config / doctor pass without a cache
- Gate deny: all other verbs are blocked when cache is absent or setup==false
- BH_SKIP_SETUP_CHECK=1 (or the deprecated WS_SKIP_SETUP_CHECK=1) bypass overrides every deny
- Gate allow: verbs pass after a successful setup cache is written
- probe_one: found/not-found branches (shutil.which stub)
- probe_tools: aggregates the probe table correctly
- Cache read/write round-trip
- run_check: writes cache=true on all-found, cache=false + exit 1 on missing
- run_show: renders cached state, exits 1 when cache absent
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from beadhive import host_cli
from beadhive import setup as setup_mod
from beadhive.cli import app

runner = CliRunner()


# ---- fixtures ----------------------------------------------------------------


@pytest.fixture()
def ws_home(tmp_path, monkeypatch):
    """Redirect ~/.beadhive to tmp_path so no real home-dir state is read/written, and run from
    tmp_path: `setup check` probes the hive at the process cwd (`dolt_server_advisory`), which
    must be a temp tree, never the checkout (bh-7ztjdv)."""
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture()
def passing_cache(ws_home):
    """Write a setup==true cache into the tmp ws home."""
    state = {
        "setup": True,
        "checked_at": "2024-01-01T00:00:00+00:00",
        "os": "Darwin",
        "backend": "jsonl",
        "tools": {
            "git-workspace": {"found": True, "version": "git-workspace 0.6.0"},
            "gh": {"found": True, "version": "gh version 2.42.0"},
            "bd": {"found": True, "version": "bd 0.1.0"},
            "dolt": {"found": True, "version": "dolt 1.0.0"},
            "colima": {"found": True, "version": "colima 0.6.0"},
        },
    }
    (ws_home / "setup-state.json").write_text(json.dumps(state))
    return ws_home


@pytest.fixture()
def failing_cache(ws_home):
    """Write a setup==false cache into the tmp ws home."""
    state = {
        "setup": False,
        "checked_at": "2024-01-01T00:00:00+00:00",
        "os": "Darwin",
        "backend": "jsonl",
        "tools": {
            "git-workspace": {"found": False, "version": None},
            "gh": {"found": True, "version": "gh version 2.42.0"},
            "bd": {"found": True, "version": "bd 0.1.0"},
            "dolt": {"found": False, "version": None},
            "colima": {"found": False, "version": None},
        },
    }
    (ws_home / "setup-state.json").write_text(json.dumps(state))
    return ws_home


def _clear_setup_env(monkeypatch):
    monkeypatch.delenv("BH_SKIP_SETUP_CHECK", raising=False)
    monkeypatch.delenv("WS_SKIP_SETUP_CHECK", raising=False)


# ---- gate: allow-list -------------------------------------------------------


@pytest.mark.parametrize("verb", ["setup", "config", "doctor", "harness"])
def test_gate_allows_exempt_verbs_without_cache(verb, ws_home, monkeypatch):
    """setup / config / doctor / harness pass even when no cache exists.

    `harness` joined with bh-pc2a.36: the image deliberately ships no proprietary harness, so
    installing one is part of GETTING set up. Gating the only verb that fixes "no harness"
    behind a check the user has not run yet puts a step in front of the flow it exists to
    smooth — and `harness list` is a pure read."""
    _clear_setup_env(monkeypatch)
    # Patch config.load to avoid FileNotFoundError on the config file
    monkeypatch.setattr("beadhive.config.config_path", lambda: ws_home / "config.yaml")
    # We only test that the gate doesn't fire — invoke with --help so the sub-app
    # terminates cleanly without needing a real bd/git environment.
    result = runner.invoke(app, [verb, "--help"])
    # The gate must NOT inject "requires setup" messaging
    assert "requires setup" not in result.output
    assert "requires setup" not in (result.output or "")


def test_gate_allows_none_subcommand(ws_home, monkeypatch):
    """When ctx.invoked_subcommand is None (no subcommand), gate is bypassed."""
    _clear_setup_env(monkeypatch)
    # No subcommand → root help (no_args_is_help=True means help is shown, not an error)
    result = runner.invoke(app, [])
    assert "requires setup" not in result.output


# ---- gate: deny -------------------------------------------------------------


@pytest.mark.parametrize("verb", ["sync", "report-target", "role"])
def test_gate_denies_when_cache_absent(verb, ws_home, monkeypatch):
    """Arbitrary verbs are blocked with a clear message when no cache exists."""
    _clear_setup_env(monkeypatch)
    monkeypatch.setattr("beadhive.config.config_path", lambda: ws_home / "config.yaml")
    result = runner.invoke(app, [verb])
    assert result.exit_code == 1
    assert "bh setup check" in result.output


def test_gate_denies_when_cache_setup_false(failing_cache, monkeypatch):
    """A setup==false cache still blocks other verbs."""
    _clear_setup_env(monkeypatch)
    monkeypatch.setattr("beadhive.config.config_path", lambda: failing_cache / "config.yaml")
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 1
    assert "bh setup check" in result.output


# ---- gate: bypass -----------------------------------------------------------


def test_gate_bypass_env_var(ws_home, monkeypatch):
    """BH_SKIP_SETUP_CHECK=1 lets any verb through even without a cache."""
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    monkeypatch.setattr("beadhive.config.config_path", lambda: ws_home / "config.yaml")
    # role --help is a benign invocation that exits cleanly when bypass is active
    result = runner.invoke(app, ["role", "--help"])
    assert "requires setup" not in result.output


def test_gate_bypass_legacy_env_var(ws_home, monkeypatch):
    """The deprecated WS_SKIP_SETUP_CHECK=1 still bypasses (no BH_SKIP_SETUP_CHECK set)."""
    monkeypatch.delenv("BH_SKIP_SETUP_CHECK", raising=False)
    monkeypatch.setenv("WS_SKIP_SETUP_CHECK", "1")
    monkeypatch.setattr("beadhive.config.config_path", lambda: ws_home / "config.yaml")
    result = runner.invoke(app, ["role", "--help"])
    assert "requires setup" not in result.output


def test_gate_bypass_env_var_unrecognized_value_does_not_bypass(ws_home, monkeypatch):
    """An unrecognized token does NOT bypass the gate."""
    _clear_setup_env(monkeypatch)
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "maybe")
    monkeypatch.setattr("beadhive.config.config_path", lambda: ws_home / "config.yaml")
    result = runner.invoke(app, ["sync"])
    # gate should still fire (value is not a recognized truthy token)
    assert result.exit_code == 1
    assert "bh setup check" in result.output


# ---- gate: allow after passing setup ----------------------------------------


def test_gate_allows_after_passing_setup(passing_cache, monkeypatch):
    """Any verb is allowed once setup==true cache is present."""
    _clear_setup_env(monkeypatch)
    monkeypatch.setattr("beadhive.config.config_path", lambda: passing_cache / "config.yaml")
    # role --help succeeds (gate passes, sub-command shows help)
    result = runner.invoke(app, ["role", "--help"])
    assert "requires setup" not in result.output
    assert result.exit_code == 0


# ---- is_setup_complete -------------------------------------------------------


def test_is_setup_complete_no_cache(ws_home):
    assert setup_mod.is_setup_complete() is False


def test_is_setup_complete_true_cache(passing_cache):
    assert setup_mod.is_setup_complete() is True


def test_is_setup_complete_false_cache(failing_cache):
    assert setup_mod.is_setup_complete() is False


def test_is_setup_complete_corrupt_cache(ws_home):
    (ws_home / "setup-state.json").write_text("not-json{{{")
    assert setup_mod.is_setup_complete() is False


# ---- probe_one --------------------------------------------------------------


def test_probe_one_not_found(monkeypatch):
    """probe_one returns found=False when shutil.which returns None."""
    monkeypatch.setattr(setup_mod.shutil, "which", lambda _: None)
    result = setup_mod.probe_one("gh", "gh", ["gh", "--version"])
    assert result == {"found": False, "version": None}


def test_probe_one_found_with_version(monkeypatch):
    """probe_one captures the first line of stdout as the version string."""
    import subprocess

    monkeypatch.setattr(setup_mod.shutil, "which", lambda _: "/usr/bin/gh")
    fake = subprocess.CompletedProcess(
        args=["gh", "--version"], returncode=0, stdout="gh version 2.42.0\nextra", stderr=""
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: fake)
    result = setup_mod.probe_one("gh", "gh", ["gh", "--version"])
    assert result["found"] is True
    assert result["version"] == "gh version 2.42.0"


def test_probe_one_found_but_version_cmd_fails(monkeypatch):
    """Binary is present but version cmd fails → found=True, version=None."""
    import subprocess

    monkeypatch.setattr(setup_mod.shutil, "which", lambda _: "/usr/bin/dolt")
    fake = subprocess.CompletedProcess(
        args=["dolt", "version"], returncode=1, stdout="", stderr="error"
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: fake)
    result = setup_mod.probe_one("dolt", "dolt", ["dolt", "version"])
    # returncode != 0 but binary was found; version is parsed from combined output
    assert result["found"] is True


def test_probe_one_file_not_found_exception(monkeypatch):
    """FileNotFoundError from subprocess.run → found=False."""
    import subprocess

    monkeypatch.setattr(setup_mod.shutil, "which", lambda _: "/usr/bin/colima")

    def _raise_fnf(*a, **kw):
        raise FileNotFoundError()

    monkeypatch.setattr(subprocess, "run", _raise_fnf)
    result = setup_mod.probe_one("colima", "colima", ["colima", "--version"])
    assert result == {"found": True, "version": None}  # which found it, subprocess raised


def test_probe_one_timeout(monkeypatch):
    """subprocess.TimeoutExpired → found=True (binary present), version=None."""
    import subprocess

    monkeypatch.setattr(setup_mod.shutil, "which", lambda _: "/usr/bin/dolt")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd="dolt", timeout=5)),
    )
    result = setup_mod.probe_one("dolt", "dolt", ["dolt", "version"])
    assert result["found"] is True
    assert result["version"] is None


# ---- probe_tools ------------------------------------------------------------


def test_probe_tools_returns_all_table_names(ws_home, monkeypatch):
    """probe_tools() returns a key for every entry in PROBE_TABLE (no backend → no runtime)."""
    monkeypatch.setattr(
        setup_mod, "probe_one", lambda name, wb, vcmd: {"found": True, "version": "1.0"}
    )
    results = setup_mod.probe_tools()
    expected_names = {name for name, _, _ in setup_mod.PROBE_TABLE}
    assert set(results.keys()) == expected_names
    assert "colima" not in results


@pytest.mark.parametrize(
    ("backend", "runtime"),
    [("colima", "colima"), ("docker", "docker"), ("podman", "podman")],
)
def test_probe_tools_adds_runtime_for_backend(backend, runtime, ws_home, monkeypatch):
    """dolt.backend selects which container runtime is probed."""
    (ws_home / "config.yaml").write_text(f"dolt:\n  backend: {backend}\n")
    monkeypatch.setattr(
        setup_mod, "probe_one", lambda name, wb, vcmd: {"found": True, "version": "1.0"}
    )
    results = setup_mod.probe_tools()
    assert runtime in results
    other_runtimes = {"colima", "docker", "podman"} - {runtime}
    assert not other_runtimes & set(results)


def test_probe_tools_backend_none_skips_runtime(ws_home, monkeypatch):
    """backend: none (seat syncing over git+ssh) probes no container runtime."""
    (ws_home / "config.yaml").write_text("dolt:\n  backend: none\n")
    monkeypatch.setattr(
        setup_mod, "probe_one", lambda name, wb, vcmd: {"found": True, "version": "1.0"}
    )
    results = setup_mod.probe_tools()
    assert not {"colima", "docker", "podman"} & set(results)
    assert set(results) == {name for name, _, _ in setup_mod.PROBE_TABLE}


# ---- cache read/write -------------------------------------------------------


def test_cache_round_trip(ws_home):
    """_write_cache + read_cache is a lossless round-trip."""
    tools = {
        "gh": {"found": True, "version": "gh 2.0"},
        "bd": {"found": False, "version": None},
    }
    setup_mod._write_cache(tools, success=False)
    cache = setup_mod.read_cache()
    assert cache is not None
    assert cache["setup"] is False
    assert cache["tools"]["gh"] == {"found": True, "version": "gh 2.0"}
    assert cache["tools"]["bd"] == {"found": False, "version": None}
    assert "os" in cache
    assert "backend" in cache
    assert "checked_at" in cache


def test_cache_setup_true_on_success(ws_home):
    setup_mod._write_cache({"gh": {"found": True, "version": "x"}}, success=True)
    assert setup_mod.read_cache()["setup"] is True


def test_cache_missing_returns_none(ws_home):
    assert setup_mod.read_cache() is None


# ---- unsupported platform: Intel macOS -----------------------------------------


@pytest.mark.parametrize(
    ("system", "machine", "supported"),
    [
        ("Darwin", "x86_64", False),
        ("Darwin", "AMD64", False),
        ("Darwin", "arm64", True),
        ("Linux", "x86_64", True),
        ("Linux", "aarch64", True),
    ],
)
def test_platform_support_matrix(system, machine, supported):
    result = setup_mod.platform_support(system, machine, translated=False)
    assert result["supported"] is supported
    assert (result["reason"] is None) is supported
    if not supported:
        assert "Intel macOS" in result["reason"]
        assert "Apple Silicon" in result["reason"]


def test_platform_support_rosetta_has_distinct_reason():
    result = setup_mod.platform_support("Darwin", "x86_64", translated=True)
    assert result["supported"] is False
    assert result["rosetta"] is True
    assert "Rosetta" in result["reason"]
    assert "arm64" in result["reason"]
    native = setup_mod.platform_support("Darwin", "x86_64", translated=False)
    assert native["rosetta"] is False
    assert "Intel macOS" in native["reason"]


def test_platform_support_unknown_arch_is_not_refused():
    """supported means "not known to be unsupported": an empty arch is not Intel macOS."""
    assert setup_mod.platform_support("Darwin", "")["supported"] is True


def test_unsupported_platform_is_cached_and_gate_and_show_name_it(ws_home, monkeypatch, capsys):
    _intel_mac(monkeypatch)
    monkeypatch.setattr(setup_mod, "_running_under_rosetta", lambda: False)
    with pytest.raises(typer.Exit):
        setup_mod.run_check()
    capsys.readouterr()
    cache = setup_mod.read_cache()
    assert cache["platform"]["supported"] is False
    assert "Intel macOS" in setup_mod.unsupported_platform_reason()
    setup_mod.run_show()
    assert "unsupported platform: Intel macOS" in capsys.readouterr().out
    _clear_setup_env(monkeypatch)
    monkeypatch.setattr("beadhive.config.config_path", lambda: ws_home / "config.yaml")
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 1
    assert "cannot run on this platform" in result.output
    assert "Intel macOS" in result.output
    assert "requires setup" not in result.output


def test_stale_unsupported_cache_falls_back_to_the_setup_check_advice(ws_home, monkeypatch, capsys):
    """A Rosetta refusal is cached; after the user runs natively the gate says to re-run check."""
    _intel_mac(monkeypatch)
    monkeypatch.setattr(setup_mod, "_running_under_rosetta", lambda: True)
    with pytest.raises(typer.Exit):
        setup_mod.run_check()
    capsys.readouterr()
    assert "Rosetta" in setup_mod.unsupported_platform_reason()
    # Now running natively on arm64: the cached verdict is stale.
    monkeypatch.setattr(setup_mod.platform, "machine", lambda: "arm64")
    assert setup_mod.unsupported_platform_reason() is None
    _clear_setup_env(monkeypatch)
    monkeypatch.setattr("beadhive.config.config_path", lambda: ws_home / "config.yaml")
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 1
    assert "requires setup" in result.output
    assert "bh setup check" in result.output
    assert "Rosetta" not in result.output


def test_unsupported_gate_message_says_to_rerun_check(ws_home, monkeypatch, capsys):
    _intel_mac(monkeypatch)
    with pytest.raises(typer.Exit):
        setup_mod.run_check()
    capsys.readouterr()
    _clear_setup_env(monkeypatch)
    monkeypatch.setattr("beadhive.config.config_path", lambda: ws_home / "config.yaml")
    result = runner.invoke(app, ["sync"])
    assert "re-run `bh setup check`" in result.output


def test_unsupported_platform_reason_none_when_supported(passing_cache):
    assert setup_mod.unsupported_platform_reason() is None


def _intel_mac(monkeypatch):
    """Every tool found, platform simulated as Intel macOS (never the host's)."""
    all_found = {n: {"found": True, "version": "1.0"} for n, _, _ in setup_mod.PROBE_TABLE}
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: all_found)
    monkeypatch.setattr(setup_mod.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(setup_mod.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(setup_mod, "_running_under_rosetta", lambda: False)


def test_run_check_intel_macos_exits_1_with_message(ws_home, monkeypatch, capsys):
    """All tools present, Intel macOS: exit 1, stderr names the platform, cache is incomplete."""
    _intel_mac(monkeypatch)
    with pytest.raises(typer.Exit) as exc_info:
        setup_mod.run_check()
    assert exc_info.value.exit_code == 1
    captured = capsys.readouterr()
    assert "unsupported platform" in captured.err
    assert "setup complete" not in captured.out
    assert setup_mod.is_setup_complete() is False


def test_run_check_intel_macos_json(ws_home, monkeypatch, capsys):
    """--json: exit 1, platform.supported false with a reason, satisfied false, tools untouched."""
    _intel_mac(monkeypatch)
    with pytest.raises(typer.Exit) as exc_info:
        setup_mod.run_check(as_json=True)
    assert exc_info.value.exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["platform"]["supported"] is False
    assert "Intel macOS" in payload["platform"]["reason"]
    assert payload["satisfied"] is False
    assert payload["missing"] == []


def test_run_check_apple_silicon_passes(ws_home, monkeypatch, capsys):
    _intel_mac(monkeypatch)
    monkeypatch.setattr(setup_mod.platform, "machine", lambda: "arm64")
    setup_mod.run_check(as_json=True)
    payload = json.loads(capsys.readouterr().out)
    assert payload["platform"]["supported"] is True
    assert payload["satisfied"] is True


# ---- run_check CLI command --------------------------------------------------


def test_run_check_all_found_exits_0(ws_home, monkeypatch, capsys):
    """run_check exits 0 and writes setup==true when all tools are found."""
    all_found = {n: {"found": True, "version": "1.0"} for n, _, _ in setup_mod.PROBE_TABLE}
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: all_found)
    setup_mod.run_check()
    out = capsys.readouterr().out
    assert "setup complete" in out
    assert setup_mod.is_setup_complete() is True


def test_run_check_missing_exits_1(ws_home, monkeypatch, capsys):
    """run_check exits 1 and writes setup==false when a tool is missing."""
    tools: dict = {name: {"found": True, "version": "1.0"} for name, _, _ in setup_mod.PROBE_TABLE}
    tools["git-workspace"] = {"found": False, "version": None}
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: tools)

    with pytest.raises(typer.Exit) as exc_info:
        setup_mod.run_check()
    assert exc_info.value.exit_code == 1
    assert setup_mod.is_setup_complete() is False
    out = capsys.readouterr().out
    assert "git-workspace" in out


def test_run_check_refreshes_existing_cache(ws_home, monkeypatch):
    """Re-running run_check overwrites a stale cache."""
    # Write an old failing cache
    setup_mod._write_cache({"old": {"found": False, "version": None}}, success=False)
    assert setup_mod.is_setup_complete() is False

    all_found = {n: {"found": True, "version": "1.0"} for n, _, _ in setup_mod.PROBE_TABLE}
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: all_found)
    setup_mod.run_check()
    assert setup_mod.is_setup_complete() is True


# ---- run_show CLI command ---------------------------------------------------


def test_run_show_no_cache_exits_1(ws_home, capsys):
    """run_show exits 1 when no cache exists."""
    with pytest.raises(typer.Exit) as exc_info:
        setup_mod.run_show()
    assert exc_info.value.exit_code == 1


def test_run_show_renders_cache(passing_cache, capsys):
    """run_show renders the cached state without re-probing."""
    setup_mod.run_show()
    out = capsys.readouterr().out
    assert "complete" in out
    assert "Darwin" in out
    assert "git-workspace" in out


# ---- dolt_server_advisory (bh-areg.3) ----------------------------------------
# Advisory only, copying `dolt_fix_advisory`'s shape exactly: `setup check` probes for
# BINARIES, not a moving operational fact, so a down server must never fail the gate.


@pytest.fixture()
def dolt_repo(tmp_path):
    """A real git repo (so `git rev-parse --show-toplevel` resolves) with a `.beads/` dir."""
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".beads").mkdir()
    return tmp_path


def _write_dolt_metadata(hive_dir, **fields):
    (hive_dir / ".beads" / "metadata.json").write_text(json.dumps(fields))


def test_dolt_server_advisory_none_outside_a_git_repo(tmp_path, monkeypatch):
    monkeypatch.delenv("BEADS_DOLT_SHARED_SERVER", raising=False)
    assert setup_mod.dolt_server_advisory(cwd=tmp_path) is None


def test_dolt_server_advisory_none_for_embedded_hive(dolt_repo, monkeypatch):
    """No new noise for users who never migrate (bh-areg.3's own acceptance bar)."""
    _write_dolt_metadata(dolt_repo, dolt_mode="embedded")
    monkeypatch.delenv("BEADS_DOLT_SHARED_SERVER", raising=False)

    assert setup_mod.dolt_server_advisory(cwd=dolt_repo) is None


def test_dolt_server_advisory_none_when_reachable(dolt_repo, monkeypatch):
    _write_dolt_metadata(dolt_repo, dolt_mode="server")
    monkeypatch.setattr(
        setup_mod.dolt_health,
        "probe_shared_server",
        lambda **k: setup_mod.dolt_health.ProbeResult(True, "127.0.0.1:3308 reachable"),
    )

    assert setup_mod.dolt_server_advisory(cwd=dolt_repo) is None


def test_dolt_server_advisory_warns_when_unreachable(dolt_repo, monkeypatch):
    _write_dolt_metadata(dolt_repo, dolt_mode="server")
    monkeypatch.setattr(
        setup_mod.dolt_health,
        "probe_shared_server",
        lambda **k: setup_mod.dolt_health.ProbeResult(
            False, "127.0.0.1:3308 refused the connection — nothing listening"
        ),
    )

    advisory = setup_mod.dolt_server_advisory(cwd=dolt_repo)

    assert advisory is not None
    assert "bd dolt start" in advisory
    assert "does not auto-start" in advisory or "fall back to embedded" in advisory


def test_dolt_server_advisory_warns_on_engine_metadata_mismatch(dolt_repo, monkeypatch):
    _write_dolt_metadata(dolt_repo, dolt_mode="embedded")
    monkeypatch.setenv("BEADS_DOLT_SHARED_SERVER", "1")

    advisory = setup_mod.dolt_server_advisory(cwd=dolt_repo)

    assert advisory is not None
    assert "embedded" in advisory


def test_setup_check_surfaces_the_dolt_server_advisory(ws_home, monkeypatch, capsys):
    """End to end through the command an operator actually runs — advisory, not a gate: setup
    still passes even though a server-mode hive's server is unreachable."""
    all_found = {n: {"found": True, "version": "1.0"} for n, _, _ in setup_mod.PROBE_TABLE}
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: all_found)
    monkeypatch.setattr(
        setup_mod,
        "dolt_server_advisory",
        lambda cwd=None: (
            "⚠ dolt shared server unreachable: 127.0.0.1:3308 refused\n    bd dolt start"
        ),
    )

    setup_mod.run_check()

    out = capsys.readouterr()
    assert "dolt shared server unreachable" in (out.out + out.err)
    assert "setup complete" in out.out  # advisory did not turn into a failure


def test_setup_check_silent_when_no_dolt_server_advisory(ws_home, monkeypatch, capsys):
    """No new noise for users who never migrate (bh-areg.3's own acceptance bar) — the ordinary
    `dolt` binary-probe line is untouched; only the NEW advisory text must be absent."""
    all_found = {n: {"found": True, "version": "1.0"} for n, _, _ in setup_mod.PROBE_TABLE}
    all_found["bd"]["version"] = "bd version 1.3.4"
    all_found["dolt"]["version"] = "dolt version 2.7.7"
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: all_found)
    monkeypatch.setattr(setup_mod, "dolt_server_advisory", lambda cwd=None: None)

    setup_mod.run_check()

    out = capsys.readouterr()
    combined = out.out + out.err
    assert "shared server" not in combined
    assert "⚠" not in combined


def test_setup_daemon_structural_gap_is_advisory_not_core_failure(ws_home, monkeypatch):
    all_found = {n: {"found": True, "version": "1.0"} for n, _, _ in setup_mod.PROBE_TABLE}
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: all_found)
    monkeypatch.setattr(setup_mod, "dolt_server_advisory", lambda cwd=None: None)

    def daemon_advisories():
        return [
            {
                "id": "host-daemon-structural",
                "category": "structural",
                "message": "daemon command is missing",
            }
        ]

    payload = setup_mod.check_payload(daemon_advisories=daemon_advisories)

    assert payload["satisfied"] is True
    assert payload["advisories"][-1]["category"] == "structural"


def test_setup_daemon_runtime_readiness_is_a_distinct_advisory(ws_home, monkeypatch):
    all_found = {n: {"found": True, "version": "1.0"} for n, _, _ in setup_mod.PROBE_TABLE}
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: all_found)
    monkeypatch.setattr(setup_mod, "dolt_server_advisory", lambda cwd=None: None)

    def daemon_advisories():
        return [
            {
                "id": "host-daemon-readiness",
                "category": "readiness",
                "message": "daemon listener is unavailable",
            }
        ]

    payload = setup_mod.check_payload(daemon_advisories=daemon_advisories)

    assert payload["satisfied"] is True
    assert payload["advisories"][-1]["category"] == "readiness"


def test_setup_cli_supplies_daemon_advisories_without_setup_importing_daemon(ws_home, monkeypatch):
    all_found = {n: {"found": True, "version": "1.0"} for n, _, _ in setup_mod.PROBE_TABLE}
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: all_found)
    monkeypatch.setattr(setup_mod, "dolt_server_advisory", lambda cwd=None: None)
    monkeypatch.setattr(
        host_cli,
        "daemon_setup_advisories",
        lambda: [
            {
                "id": "host-daemon-readiness",
                "category": "readiness",
                "message": "daemon listener is unavailable",
            }
        ],
    )

    result = runner.invoke(app, ["setup", "check", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["advisories"][-1]["id"] == "host-daemon-readiness"


def test_host_provision_names_the_unsupported_platform(ws_home, monkeypatch):
    from beadhive import host_provision

    _intel_mac(monkeypatch)
    result = host_provision._step_setup_check(dry_run=False)
    assert result.status == "failed"
    assert "unsupported platform" in result.detail
    assert "missing dependencies" not in result.detail


# ---- bd/dolt version advisories (bh-66ul27) ----------------------------------
# One or more cases per acceptance row. Warnings only: `satisfied` and the exit code never move.


def _probe(monkeypatch, **versions):
    """Probe table stub: every tool found, bd/dolt at supported versions unless overridden.
    ``bd=MISSING`` marks a tool absent; ``bd=None`` is found with an unreadable version."""
    lines = {"bd": "bd version 1.3.4 (abc123)", "dolt": "dolt version 2.7.7", **versions}

    def probe(name, which_bin, version_cmd):
        line = lines.get(name, "v1")
        if line is MISSING:
            return {"found": False, "version": None}
        return {"found": True, "version": line}

    monkeypatch.setattr(setup_mod, "probe_one", probe)
    monkeypatch.setattr(setup_mod, "dolt_server_advisory", lambda cwd=None: None)


MISSING = object()


def _version_advisories(payload):
    ids = ("bd-below-floor", "bd-version-unknown", "dolt-")
    return {a["id"]: a["message"] for a in payload["advisories"] if a["id"].startswith(ids)}


@pytest.mark.parametrize("bd", ["1.3.4", "1.4.0 (98652e20e)", "1.4.2"])
def test_supported_bd_and_dolt_raise_no_warning(ws_home, monkeypatch, bd):
    _probe(monkeypatch, bd=f"bd version {bd}")
    assert _version_advisories(setup_mod.check_payload()) == {}


@pytest.mark.parametrize("bd", ["1.3.3", "1.3.0 (abc123)", "1.1.2"])
def test_bd_below_floor_warns_and_names_the_floor(ws_home, monkeypatch, capsys, bd):
    _probe(monkeypatch, bd=f"bd version {bd}")
    found = _version_advisories(setup_mod.check_payload())
    assert list(found) == ["bd-below-floor"]
    assert "1.3.4 or newer" in found["bd-below-floor"]

    setup_mod.run_check()  # a warning, not a failure
    out = capsys.readouterr()
    assert found["bd-below-floor"] in out.err
    assert "setup complete" in out.out


@pytest.mark.parametrize("dolt", ["2.8.4", "2.9.0", "2.4.1", "2.2.3", "2.7.8", "2.7.7-rc1"])
def test_unsupported_dolt_warns_and_names_the_supported_version(ws_home, monkeypatch, dolt):
    _probe(monkeypatch, dolt=f"dolt version {dolt}")
    payload = setup_mod.check_payload()
    found = _version_advisories(payload)
    assert list(found) == ["dolt-unsupported"]
    assert "supports Dolt 2.7.7" in found["dolt-unsupported"]
    assert payload["satisfied"] is True


def test_best_effort_dolt_says_best_effort_not_unsupported(ws_home, monkeypatch):
    _probe(monkeypatch, dolt="dolt version 2.3.5")
    found = _version_advisories(setup_mod.check_payload())
    assert list(found) == ["dolt-best-effort"]
    assert "best effort" in found["dolt-best-effort"]
    assert "not supported" not in found["dolt-best-effort"]
    assert "unsupported" not in found["dolt-best-effort"]


def test_missing_bd_and_dolt_keep_the_missing_tool_report(ws_home, monkeypatch):
    _probe(monkeypatch, bd=MISSING, dolt=MISSING)
    payload = setup_mod.check_payload()
    assert payload["missing"] == ["bd", "dolt"]
    assert payload["satisfied"] is False
    assert _version_advisories(payload) == {}


@pytest.mark.parametrize("line", [None, "", "segfault", "bd version 1.1.0 (dev)"])
def test_unreadable_version_says_it_could_not_check(ws_home, monkeypatch, capsys, line):
    _probe(monkeypatch, bd=line, dolt=line)
    found = _version_advisories(setup_mod.check_payload())
    assert sorted(found) == ["bd-version-unknown", "dolt-version-unknown"]
    assert all("could not check" in message for message in found.values())
    setup_mod.run_check()
    assert "setup complete" in capsys.readouterr().out


def test_undecodable_version_output_does_not_crash(monkeypatch, tmp_path):
    tool = tmp_path / "bd"
    tool.write_bytes(b"#!/bin/sh\nprintf '\\377\\376\\n'\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    probe = setup_mod.probe_one("bd", "bd", [str(tool)])
    assert probe["found"] is True
    found = setup_mod.version_advisories({"bd": probe})
    assert [a["id"] for a in found] == ["bd-version-unknown"]


def test_manifest_bare_versions_are_judged(ws_home):
    """An image manifest records `1.3.4`, not `bd version 1.3.4`."""
    good = {"bd": {"found": True, "version": "1.3.4"}, "dolt": {"found": True, "version": "2.7.7"}}
    old = {"bd": {"found": True, "version": "1.1.2"}, "dolt": {"found": True, "version": "2.2.3"}}
    assert setup_mod.version_advisories(good, from_manifest=True) == []
    ids = [a["id"] for a in setup_mod.version_advisories(old, from_manifest=True)]
    assert ids == ["bd-below-floor", "dolt-unsupported"]


_BD_DOLT_DOCS = [
    "README.md",
    "INSTALL.md",
    "docs/ONBOARDING.md",
    "src/beadhive/assets/guides/setup/steps/020-choose-route.md",
]


@pytest.mark.reads_repo(paths=_BD_DOLT_DOCS)
@pytest.mark.parametrize("path", _BD_DOLT_DOCS)
def test_install_docs_name_all_three_bd_dolt_choices(path):
    text = " ".join((Path(__file__).resolve().parents[1] / path).read_text().split())
    assert "Homebrew" in text
    assert re.search(r"own\W+`bd`\W+and\W+`dolt`\W+on\W+`PATH`", text)
    assert "Nix flake" in text
    assert "Nix is not required" in text


def test_setup_check_carries_the_unupgraded_store_advisory(ws_home, monkeypatch):
    _probe(monkeypatch)
    monkeypatch.setattr(setup_mod, "store_upgrade_advisory", lambda line: f"upgrade: {line}")
    found = {a["id"]: a["message"] for a in setup_mod.check_payload()["advisories"]}
    assert found["bd-store-not-upgraded"] == "upgrade: bd version 1.3.4 (abc123)"
