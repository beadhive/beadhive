"""`ws hive ready` — read-only AGF readiness verdict + breakdown.

Required core-AGF checks fail the command (exit 1); optional integrations are shown but
never fail. With otel disabled (the test default) observaloop is N/A — no live probe runs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer

from beadhive import config, daemon_supervisor, hive, hive_ready, registry
from beadhive.backfill_coverage import state_path
from beadhive_backfill.coverage import (
    CoverageReport,
    CoverageSettings,
    Ratio,
    write_coverage_cache,
)
from harness.world import git


@pytest.fixture(autouse=True)
def _os_temp_elsewhere(tmp_path, monkeypatch):
    """The sandbox-grant logic keys off whether the root is under the OS temp dir (bh-uwlsw).
    pytest's tmp_path lives under it, so point the OS temp dir at a sibling directory: these
    tests exercise roots OUTSIDE it unless a test opts back in."""
    other = tmp_path / "_os_temp"
    other.mkdir()
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(other))


def _make_repo(world, *, org="myorg", repo="myrepo"):
    main = world.ws_root / "github" / org / repo
    main.mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=main)
    (main / ".beads").mkdir()
    world.chdir(main)
    return main


def _register(
    world, *, org="myorg", repo="myrepo", prefix="mr", kind="personal", furnish="", hq=True
):
    cfg = config.load()
    entry = {"provider": "github", "org": org, "repo": repo, "prefix": prefix, "kind": kind}
    if furnish:
        entry["furnish"] = furnish
    cfg.setdefault("managed_repos", []).append(entry)
    if hq:
        # A registered escalation parent (kind=hq); optional (bh-73dtoo).
        cfg["managed_repos"].append(
            {
                "provider": "local",
                "org": "factory",
                "repo": "hq",
                "prefix": "hq",
                "kind": "hq",
            }
        )
    config.save(cfg)


def _fake_plugin(world):
    """Point BH_PLUGIN_DIR at a minimal plugin tree — the plugin is no longer vendored in-repo
    (beadhive/claude-plugin is canonical), so tests supply their own skills/agents source."""
    root = world.tmp / "fake-plugin"
    (root / "skills" / "demo-skill").mkdir(parents=True)
    (root / "skills" / "demo-skill" / "SKILL.md").write_text("skill\n")
    (root / "agents").mkdir()
    (root / "agents" / "developer.md").write_text("agent\n")
    world._monkeypatch.setenv("BH_PLUGIN_DIR", str(root))
    return root


def _install_plugin(world, name="bh"):
    """Record *name* as an installed Claude Code plugin under the synthetic ``$BH_CLAUDE_HOME``.

    A DIFFERENT thing from :func:`_fake_plugin`, and the distinction is the point of bh-nvv66:
    that one supplies the plugin's own skills/agents TREE (``$BH_PLUGIN_DIR``); this one writes
    the harness's REGISTRY saying the plugin is installed at all
    (``<claude_home>/plugins/installed_plugins.json``, read by ``hive._is_plugin_installed``).

    In plugin mode the skills and agents checks are satisfied by that registry alone, so a
    zero-footprint hive is ready with no tracked furniture — which is what
    :func:`test_zero_footprint_hive_is_ready_without_repo_files` asserts. That read used to go to
    the operator's real ``~/.claude``, so the test passed on the author's machine and failed in
    the fence, in CI, and on any fresh host. conftest's ``_sandbox_claude_home`` now seeds an
    EMPTY registry for every test, so an install has to be stated here to exist."""
    plugins = config.claude_home() / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    (plugins / "installed_plugins.json").write_text(
        json.dumps({"plugins": {f"{name}@beadhive": {"scope": "user"}}})
    )
    return plugins


def _make_ready(world, *, hq=True):
    """Fully-set-up core-AGF hive: registered (furnished) + claude settings + skills + agents."""
    _fake_plugin(world)
    main = _make_repo(world)
    _register(world, hq=hq)
    (main / ".claude").mkdir()
    (main / ".claude" / "settings.json").write_text("{}\n")
    # one real bundled skill name so the skills check resolves
    name = next(p.name for p in config.skills_src().iterdir() if p.is_dir())
    (main / "skills" / name).mkdir(parents=True)
    # one real bundled agent def so the agents check resolves
    agent_name = next(p.name for p in config.agents_src().iterdir() if p.suffix == ".md")
    (main / ".claude" / "agents").mkdir(parents=True)
    (main / ".claude" / "agents" / agent_name).write_text("agent\n")
    return main


def _run(verbose=False):
    """Call run_check, returning the typer.Exit code (0 ready / 1 not)."""
    with pytest.raises(typer.Exit) as exc:
        hive_ready.run_check(verbose)
    return exc.value.exit_code


def test_unregistered_repo_not_ready(world, capsys):
    _make_repo(world)  # git repo but never `hive init`ed

    assert _run() == 1
    out = capsys.readouterr().out
    assert "not ready" in out


def test_fully_set_up_hive_is_ready(world, capsys):
    _make_ready(world)

    assert _run() == 0
    assert "ready for AGF" in capsys.readouterr().out


def test_missing_required_fails(world):
    main = _make_ready(world)
    # A furnished hive (missing `furnish` key + non-fork kind infers "full") requires the
    # tracked claude settings.
    (main / ".claude" / "settings.json").unlink()

    assert _run() == 1


def test_zero_footprint_hive_is_ready_without_repo_files(world):
    """A declared zero-footprint hive is green with no tracked furniture at all — because the
    PLUGIN supplies the skills and agents (bh-nvv66). The install is stated here rather than
    inherited from whoever runs the suite; without it this asserted nothing about the product and
    everything about the developer's laptop."""
    _fake_plugin(world)
    _install_plugin(world)
    _make_repo(world)
    _register(world, furnish="none")

    assert _run() == 0


def test_zero_footprint_hive_is_not_ready_when_the_plugin_is_not_installed(world, capsys):
    """The other side of the seam, and the one that proves the check still CHECKS something.

    A zero-footprint hive has no tracked skills/ or .claude/agents/ to fall back on, so with no
    plugin installed the skills and agents required checks must FAIL. Pinning both directions is
    what stops the previous state recurring — a check whose verdict was a function of the
    operator's own machine could not distinguish these two cases at all."""
    _fake_plugin(world)
    _make_repo(world)
    _register(world, furnish="none")

    assert _run() == 1
    out = capsys.readouterr().out
    assert "not ready" in out


def test_no_hq_leaves_the_hive_ready_and_says_none_is_needed(world, capsys):
    """One machine needs no HQ (bh-73dtoo): the line is green and suggests no command."""
    _make_ready(world, hq=False)

    assert _run(verbose=True) == 0
    out = capsys.readouterr().out
    assert "✓ escalation parent" in out and "none is needed on one machine" in out
    assert "hq init" not in out


@pytest.mark.parametrize(
    "hq",
    [
        {"remote": "acme/our-hq"},
        {"sql": {"enabled": True}},
        {"route": "api", "api": {"url": "https://hq.example.invalid"}},
    ],
    ids=["hq.remote", "sql", "api"],
)
def test_a_configured_hq_that_is_not_here_still_fails(world, hq):
    """Green is only for a machine nothing points at an HQ (bh-73dtoo)."""
    check = hive_ready._escalation_parent_check({"hq": hq, "managed_repos": []})

    assert (check.required, check.state) == (True, "missing")
    assert "hq clone" in check.detail and "docs/JOIN-HQ.md" in check.detail
    assert "hq init" not in check.detail


@pytest.mark.parametrize("cfg", [{}, {"hq": {}}, {"hq": {"mode": "git", "remote": ""}}])
def test_an_unset_hq_needs_no_parent(world, cfg):
    check = hive_ready._escalation_parent_check({**cfg, "managed_repos": []})

    assert (check.required, check.state) == (False, "ok")
    assert "none is needed" in check.detail


@pytest.mark.parametrize(
    "left, fix, not_fix",
    [
        ((".git", ".beads"), "hq init", "hq clone"),  # fleet.yaml and its kind=hq entry gone
        (("fleet.yaml",), "hq init", "hq clone"),  # only the registration is left to redo
        ((), "hq clone", "hq init"),  # the whole folder gone, its pre-push backups stayed
    ],
    ids=["fleet-yaml-gone", "entry-gone", "folder-gone"],
)
def test_a_lost_local_hq_still_fails(world, tmp_path, monkeypatch, left, fix, not_fix):
    """An HQ that was here is not "no HQ", even with no hq.* setting (bh-73dtoo)."""
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bh-home"))
    monkeypatch.setenv("BH_HQ", str(tmp_path / "lost-hq"))
    for name in left:
        (tmp_path / "lost-hq" / name).mkdir(parents=True)
    if not left:
        (tmp_path / "bh-home" / "backups" / "hq").mkdir(parents=True)

    check = hive_ready._escalation_parent_check({"managed_repos": []})

    assert (check.required, check.state) == (True, "missing")
    assert fix in check.detail and not_fix not in check.detail
    if not left:  # nothing saved an address, so the advice has to give the way to set one
        assert "config set hq.remote" in check.detail


def test_an_empty_hq_folder_is_no_hq(world, tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HQ", str(tmp_path / "empty-hq"))
    (tmp_path / "empty-hq").mkdir()

    check = hive_ready._escalation_parent_check({"managed_repos": []})

    assert (check.required, check.state) == (False, "ok")


def test_an_hq_that_cannot_be_read_is_not_no_hq(world, tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HQ", str(tmp_path / "locked-hq"))
    real = os.stat

    def _stat(path, *args, **kwargs):
        if "locked-hq" in str(path):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _stat)

    assert config.hq_configured({"managed_repos": []})


def test_the_advice_for_an_unreadable_hq_folder_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HQ", str(tmp_path / "locked-hq"))
    (tmp_path / "locked-hq").mkdir()

    def _refuse(self):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "iterdir", _refuse)

    what, run = config.hq_recovery({"hq": {"remote": "acme/our-hq"}})

    assert what and "hq clone" in run


def test_hq_escalation_parent_check_line_ok(world, capsys):
    """With a registered HQ the line is green and names it."""
    _make_ready(world)

    assert _run(verbose=True) == 0
    out = capsys.readouterr().out
    assert "✓ escalation parent" in out and "HQ registered" in out


def test_prime_md_presence_warns_but_never_fails(world, capsys):
    main = _make_ready(world)
    (main / ".beads" / "PRIME.md").write_text("legacy\n")

    assert _run(verbose=True) == 0  # warn-level only
    assert "deprecated" in capsys.readouterr().out


def test_bd_claude_block_presence_warns_but_never_fails(world, capsys):
    main = _make_ready(world)
    (main / "CLAUDE.md").write_text(
        "<!-- BEGIN BEADS INTEGRATION v:1 profile:full hash:6cd5cc61 -->\nstale\n"
    )

    assert _run(verbose=True) == 0  # warn-level only
    assert "BEADS INTEGRATION block present" in capsys.readouterr().out


def test_verbose_breakdown_sections_and_optional_na(world, capsys):
    _make_ready(world)

    assert _run(verbose=True) == 0
    out = capsys.readouterr().out
    assert "# Required" in out and "# Optional" in out
    assert "✓ hive registered" in out
    # otel off → observaloop is N/A (-), never probed; hints absent → optional •
    assert "- observaloop profile" in out
    assert "• AGENTS.md hint" in out


def test_otel_enabled_sdk_missing_fails_readiness(world, capsys, monkeypatch):
    """otel.enabled=true but the SDK isn't importable → required check fails the gate
    (bh-vy4t9): the config asserts a capability the binary doesn't have."""
    from beadhive import otel

    _make_ready(world)
    cfg = config.load()
    cfg.setdefault("otel", {})["enabled"] = True
    config.save(cfg)
    monkeypatch.setattr(otel, "sdk_importable", lambda: False)

    assert _run(verbose=True) == 1
    out = capsys.readouterr().out
    assert "✗ otel SDK" in out
    assert "beadhive[otel]" in out


def test_otel_enabled_sdk_present_still_ready(world, capsys, monkeypatch):
    """otel.enabled=true with the SDK importable → the required check passes."""
    from beadhive import otel

    _make_ready(world)
    cfg = config.load()
    cfg.setdefault("otel", {})["enabled"] = True
    config.save(cfg)
    monkeypatch.setattr(otel, "sdk_importable", lambda: True)

    assert _run(verbose=True) == 0
    assert "✓ otel SDK" in capsys.readouterr().out


def test_cli_exit_codes(world):
    from typer.testing import CliRunner

    from beadhive.cli import app

    _make_ready(world)
    assert CliRunner().invoke(app, ["hive", "ready"]).exit_code == 0

    (world.ws_root / "github" / "myorg" / "myrepo" / ".claude" / "settings.json").unlink()
    assert CliRunner().invoke(app, ["hive", "ready"]).exit_code == 1


# ---------------------------------------------------------------------------
# Generic plugin readiness line (bead .8) — orca is N/A when disabled,
# ok/missing (live list_repos probe) when enabled.
# ---------------------------------------------------------------------------


from beadhive import hive_ready as _rr  # noqa: E402
from beadhive import orca  # noqa: E402

_ENTRY = {"provider": "github", "org": "acme", "repo": "api", "prefix": "a-api"}


def test_plugin_line_na_when_orca_disabled(world, monkeypatch):
    # orca's own flag off → orca_enabled False → N/A (never probed).
    monkeypatch.setattr(config, "orca_enabled", lambda cfg, e=None: False)
    checks = _rr._plugin_checks({}, _ENTRY)
    line = next(c for c in checks if c.label == "orca")
    assert line.state == "na"
    assert line.detail == "disabled"


def test_plugin_line_ok_when_registered(world, monkeypatch):
    monkeypatch.setattr(config, "orca_enabled", lambda cfg, e=None: True)
    clone = Path(orca.workspace_root()) / "github" / "acme" / "api"
    monkeypatch.setattr(orca, "list_repos", lambda cfg=None: [{"path": str(clone)}])
    line = next(c for c in _rr._plugin_checks({}, _ENTRY) if c.label == "orca")
    assert line.state == "ok"
    assert line.detail == "registered"


def test_plugin_line_missing_when_not_registered(world, monkeypatch):
    monkeypatch.setattr(config, "orca_enabled", lambda cfg, e=None: True)
    monkeypatch.setattr(orca, "list_repos", lambda cfg=None: [])
    line = next(c for c in _rr._plugin_checks({}, _ENTRY) if c.label == "orca")
    assert line.state == "missing"


# ---------------------------------------------------------------------------
# validate_cmd nudge (bh-l44i, reworked): unconfigured + RESOLVED-test-free warns; a named
# override (even a compile-only one), a resolved test-runner, or anything unresolvable
# (no justfile, non-`just` command) stays ok. See validate_probe / test_validate_probe.py for
# the resolution itself — these pin the Check wiring on top of it.
# ---------------------------------------------------------------------------

# Same shape as this repo's own justfile: `check` transitively reaches a real test runner.
_TESTED_JUSTFILE = "check: lint test\n\nlint:\n    ruff check\n\ntest:\n    uv run pytest\n"
# `check` never reaches anything test-shaped — genuinely compile-only.
_COMPILE_ONLY_JUSTFILE = "check: lint typecheck\n\nlint:\n    ruff check\n\ntypecheck:\n    mypy\n"


def test_validate_cmd_check_warns_on_unconfigured_resolved_test_free_default(tmp_path):
    (tmp_path / "justfile").write_text(_COMPILE_ONLY_JUSTFILE)
    line = _rr._validate_cmd_check({}, {}, tmp_path)
    assert line.state == "warn"
    assert "just check" in line.detail
    assert "does not look like it runs tests" in line.detail


def test_validate_cmd_check_ok_when_explicitly_configured(tmp_path):
    cfg = {"work": {"validate_cmd": "just check"}}  # same text, but a deliberate choice
    (tmp_path / "justfile").write_text(_COMPILE_ONLY_JUSTFILE)  # would warn if it were consulted
    line = _rr._validate_cmd_check(cfg, {}, tmp_path)
    assert line.state == "ok"
    assert "configured" in line.detail


def test_validate_cmd_check_ok_when_default_resolves_to_tests(tmp_path):
    (tmp_path / "justfile").write_text(_TESTED_JUSTFILE)
    line = _rr._validate_cmd_check({}, {}, tmp_path)
    assert line.state == "ok"
    assert "runs tests" in line.detail


def test_validate_cmd_check_ok_when_default_looks_like_tests_directly(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config, "validate_cmd", lambda cfg, e, phase=None, main_gate=False: "just test"
    )
    line = _rr._validate_cmd_check({}, {}, tmp_path)
    assert line.state == "ok"


def test_validate_cmd_check_ok_when_unresolvable(tmp_path):
    """PINNED (bh-l44i rework): no justfile at all -> can't resolve -> never warn. An
    unconfirmed guess ("compile-only") is exactly the false-positive this rework removes."""
    line = _rr._validate_cmd_check({}, {}, tmp_path)
    assert line.state == "ok"


def test_scan_includes_validate_cmd_line_ok_when_resolved_to_tests(world, monkeypatch):
    """PINNED (bh-l44i rework acceptance): `just check` with a justfile whose `check` recipe
    transitively runs pytest — this repo's own dominant shape — must NOT warn."""
    main = _make_ready(world)
    (main / "justfile").write_text(_TESTED_JUSTFILE)
    cfg = config.load()
    entry = {
        "provider": "github",
        "org": "myorg",
        "repo": "myrepo",
        "prefix": "mr",
        "kind": "personal",
    }
    checks = hive_ready.scan(cfg, ("github", "myorg", "myrepo"), entry, main)
    line = next(c for c in checks if c.label == "validate_cmd")
    assert line.state == "ok"


def test_scan_includes_validate_cmd_line_warns_when_resolved_test_free(world, monkeypatch):
    main = _make_ready(world)
    (main / "justfile").write_text(_COMPILE_ONLY_JUSTFILE)
    cfg = config.load()
    entry = {
        "provider": "github",
        "org": "myorg",
        "repo": "myrepo",
        "prefix": "mr",
        "kind": "personal",
    }
    checks = hive_ready.scan(cfg, ("github", "myorg", "myrepo"), entry, main)
    line = next(c for c in checks if c.label == "validate_cmd")
    assert line.state == "warn"


def test_scan_includes_validate_cmd_line_ok_when_no_justfile(world, monkeypatch):
    """No justfile at all (the un-augmented `_make_ready` fixture) -> unresolvable -> ok, not
    warn — this is the exact fleet-wide false positive the coordinator flagged."""
    main = _make_ready(world)
    cfg = config.load()
    entry = {
        "provider": "github",
        "org": "myorg",
        "repo": "myrepo",
        "prefix": "mr",
        "kind": "personal",
    }
    checks = hive_ready.scan(cfg, ("github", "myorg", "myrepo"), entry, main)
    line = next(c for c in checks if c.label == "validate_cmd")
    assert line.state == "ok"


def test_scan_includes_orca_line(world, monkeypatch):
    main = _make_ready(world)
    monkeypatch.setattr(config, "orca_enabled", lambda cfg, e=None: False)
    cfg = config.load()
    entry = {
        "provider": "github",
        "org": "myorg",
        "repo": "myrepo",
        "prefix": "mr",
        "kind": "personal",
    }
    checks = hive_ready.scan(cfg, ("github", "myorg", "myrepo"), entry, main)
    assert any(c.label == "orca" for c in checks)


# ---- codex sandbox reachability (bh-rpzaj) ------------------------------------
# Advisory only — never fails the gate — since bh has no Codex-equivalent grant file to write
# (unlike `_grant_check`'s Claude `.claude/settings.local.json`): this line surfaces whether a
# persistent worktree root is even reachable by Codex's own DEFAULT sandbox ahead of time.

_CODEX_ENTRY = {
    "provider": "github",
    "org": "myorg",
    "repo": "myrepo",
    "prefix": "mr",
    "kind": "personal",
}


def test_codex_sandbox_check_na_for_ephemeral_worktrees(world, capsys, monkeypatch):
    _make_ready(world)  # default config: worktrees.ephemeral omitted -> True
    # the effective root (the harness's isolated one) is under the OS temp dir: always reachable
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(world.tmp))

    assert _run(verbose=True) == 0
    assert "- codex sandbox" in capsys.readouterr().out


def test_codex_sandbox_check_na_when_root_is_under_os_temp(world, monkeypatch):
    main = _make_ready(world)
    monkeypatch.delenv("BH_WORKTREES", raising=False)  # let worktrees.path drive the root
    cfg = config.load()
    cfg["worktrees"] = {"ephemeral": False, "path": str(world.tmp / "wt")}
    config.save(cfg)
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(world.tmp))

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "codex sandbox"]
    assert line.state == "na"
    assert line.required is False


def _macos_default(world, monkeypatch):
    """Simulate macOS on Linux by injection: darwin host, OS temp elsewhere, DEFAULT config
    (worktrees.ephemeral unset -> true), so the effective root is the disk root (bh-uwlsw)."""
    from beadhive import config_paths

    main = _make_ready(world)
    monkeypatch.delenv("BH_WORKTREES", raising=False)
    monkeypatch.delenv("WS_WORKTREES", raising=False)
    monkeypatch.setattr(config_paths, "host_platform", lambda: "darwin")
    monkeypatch.setattr(config_paths, "statfs_type", lambda _p: None)
    cfg = config.load()
    cfg["worktrees"] = {"path": str(world.tmp / "disk-wt")}  # ephemeral omitted: default true
    config.save(cfg)
    assert config.worktrees_ephemeral(config.load()) is True
    assert config.worktrees_root_needs_grant(config.load()) is True
    return main


def test_macos_default_ephemeral_codex_sandbox_is_not_na(world, monkeypatch):
    main = _macos_default(world, monkeypatch)
    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "codex sandbox"]
    assert line.state == "off"  # the disk root is outside the sandbox and has no grant
    assert "worktrees.ephemeral: true" not in line.detail  # no hint to flip an already-on knob


def test_macos_default_ephemeral_codex_sandbox_ok_after_grant(world, monkeypatch):
    main = _macos_default(world, monkeypatch)
    hive._install_codex_sandbox_grant(config.load(), "github", "myorg", "myrepo", base=main)
    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "codex sandbox"]
    assert line.state == "ok"


def test_macos_legacy_temp_root_needs_no_separate_grant(world, monkeypatch):
    """A legacy in-use $TMPDIR root is under the OS temp dir the sandbox already makes
    writable, so covering the primary (disk) root is sufficient."""
    from beadhive import config_paths

    _macos_default(world, monkeypatch)
    os_temp = Path(config.tempfile.gettempdir())
    (os_temp / "bh-worktrees" / "github" / "o" / "r" / "bh-old").mkdir(parents=True)
    legacy = config.legacy_temp_root(config.load())
    assert legacy is not None and config_paths.under_os_temp(legacy)


def test_codex_sandbox_check_off_when_persistent_root_is_unreachable(world, monkeypatch):
    """bh-rpzaj: a persistent `worktrees.path` outside cwd/$TMPDIR reports 'off' with an exact
    remediation — the reported readiness must not look green for a Codex workflow when the
    configured worktree root is unavailable to Codex's default sandbox."""
    main = _make_ready(world)
    monkeypatch.delenv("BH_WORKTREES", raising=False)  # let worktrees.path drive the root
    cfg = config.load()
    outside = "/definitely-not-cwd-or-tmp/beadhive/worktrees"
    cfg["worktrees"] = {"ephemeral": False, "path": outside}
    config.save(cfg)

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "codex sandbox"]
    assert line.state == "off"
    assert line.required is False  # advisory — never fails the gate
    assert outside in line.detail
    assert "--add-dir" in line.detail


def test_codex_sandbox_check_ok_when_current_grant_present(world, monkeypatch):
    """bh-odulu: a second ok path — `bh hive init --codex`'s grant flips this green even when
    the root is outside cwd/$TMPDIR, since the grant is what makes it reachable."""
    main = _make_ready(world)
    monkeypatch.delenv("BH_WORKTREES", raising=False)
    cfg = config.load()
    outside = "/definitely-not-cwd-or-tmp/beadhive/worktrees"
    cfg["worktrees"] = {"ephemeral": False, "path": outside}
    config.save(cfg)
    hive._install_codex_sandbox_grant(config.load(), "github", "myorg", "myrepo", main)

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "codex sandbox"]
    assert line.state == "ok"
    assert line.required is False
    assert "current grant" in line.detail


def test_codex_sandbox_check_off_when_grant_is_stale(world, monkeypatch):
    """A grant written for an OLD root (before a worktrees.path move) must not read as ok —
    same staleness rule as Claude's `_grant_check`."""
    main = _make_ready(world)
    monkeypatch.delenv("BH_WORKTREES", raising=False)
    cfg = config.load()
    old_root = "/definitely-not-cwd-or-tmp/beadhive/old-worktrees"
    cfg["worktrees"] = {"ephemeral": False, "path": old_root}
    config.save(cfg)
    hive._install_codex_sandbox_grant(config.load(), "github", "myorg", "myrepo", main)

    # Root moves — the grant on disk now names a stale path.
    new_root = "/definitely-not-cwd-or-tmp/beadhive/new-worktrees"
    cfg = config.load()
    cfg["worktrees"] = {"ephemeral": False, "path": new_root}
    config.save(cfg)

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "codex sandbox"]
    assert line.state == "off"
    assert line.required is False
    assert "stale" in line.detail
    assert "-f" in line.detail


def test_codex_sandbox_check_ok_when_only_global_grant_present(world, monkeypatch):
    """bh-n0m7n: a THIRD ok path — a global grant satisfies the check for a hive with no
    per-hive entry of its own."""
    main = _make_ready(world)
    monkeypatch.delenv("BH_WORKTREES", raising=False)
    cfg = config.load()
    outside = "/definitely-not-cwd-or-tmp/beadhive/worktrees"
    cfg["worktrees"] = {"ephemeral": False, "path": outside}
    config.save(cfg)
    hive._install_global_codex_sandbox_grant(config.load())

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "codex sandbox"]
    assert line.state == "ok"
    assert "global grant" in line.detail


def test_codex_sandbox_check_stale_per_hive_grant_not_rescued_by_global(world, monkeypatch):
    """A stale per-hive grant shadows the global one at runtime (see hive.py's empirical
    addendum) — a valid global grant must not paper over it in the check."""
    main = _make_ready(world)
    monkeypatch.delenv("BH_WORKTREES", raising=False)
    cfg = config.load()
    old_root = "/definitely-not-cwd-or-tmp/beadhive/old-worktrees"
    cfg["worktrees"] = {"ephemeral": False, "path": old_root}
    config.save(cfg)
    hive._install_codex_sandbox_grant(config.load(), "github", "myorg", "myrepo", main)

    new_root = "/definitely-not-cwd-or-tmp/beadhive/new-worktrees"
    cfg = config.load()
    cfg["worktrees"] = {"ephemeral": False, "path": new_root}
    config.save(cfg)
    hive._install_global_codex_sandbox_grant(config.load())  # valid, current global grant

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "codex sandbox"]
    assert line.state == "off"  # stale per-hive grant, not rescued by the global one
    assert "stale" in line.detail


# ---- Claude sandbox grant check (`_grant_check`) -----------------------------


def test_grant_check_ok_when_per_hive_grant_current(world):
    main = _make_ready(world)
    cfg = config.load()
    cfg["worktrees"] = {"ephemeral": False, "path": str(world.tmp / "wt")}
    config.save(cfg)
    hive._install_sandbox_grant(config.load(), "github", "myorg", "myrepo", main)

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "sandbox grant"]
    assert line.state == "ok"


def test_grant_check_off_when_no_grant_at_all(world):
    main = _make_ready(world)

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "sandbox grant"]
    assert line.state == "off"
    assert "no grant" in line.detail


def test_grant_check_ok_when_only_global_grant_present(world):
    """bh-n0m7n: a global grant satisfies the check for a hive with no per-hive entry."""
    main = _make_ready(world)
    cfg = config.load()
    cfg["worktrees"] = {"ephemeral": False, "path": str(world.tmp / "wt")}
    config.save(cfg)
    hive._install_global_sandbox_grant(config.load())

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "sandbox grant"]
    assert line.state == "ok"
    assert "global grant" in line.detail


def test_grant_check_per_hive_and_global_coexist_ok(world):
    main = _make_ready(world)
    cfg = config.load()
    cfg["worktrees"] = {"ephemeral": False, "path": str(world.tmp / "wt")}
    config.save(cfg)
    hive._install_sandbox_grant(config.load(), "github", "myorg", "myrepo", main)
    hive._install_global_sandbox_grant(config.load())

    checks = hive_ready.scan(config.load(), ("github", "myorg", "myrepo"), _CODEX_ENTRY, main)
    (line,) = [c for c in checks if c.label == "sandbox grant"]
    assert line.state == "ok"


# ---- dolt server check (bh-areg.3) -------------------------------------------
# Advisory only (never `missing`/required — never flips the gate's exit code), copying
# `dolt_fix_advisory`'s "informs without blocking" shape per this bead's own DESIGN note: a
# down server is an operational fact that changes hour to hour, not a structural AGF-setup gap.


def _write_dolt_metadata(hive_dir, **fields):
    (hive_dir / ".beads").mkdir(parents=True, exist_ok=True)
    (hive_dir / ".beads" / "metadata.json").write_text(json.dumps(fields))


def test_dolt_server_check_na_for_embedded(tmp_path, monkeypatch):
    """The common case today: embedded mode has no liveness question — 'na', never a probe."""
    _write_dolt_metadata(tmp_path, dolt_mode="embedded")
    monkeypatch.delenv("BEADS_DOLT_SHARED_SERVER", raising=False)

    check = hive_ready._dolt_server_check(tmp_path)

    assert check.state == "na"
    assert check.required is False


def test_dolt_server_check_na_when_no_metadata_at_all(tmp_path, monkeypatch):
    monkeypatch.delenv("BEADS_DOLT_SHARED_SERVER", raising=False)

    check = hive_ready._dolt_server_check(tmp_path)

    assert check.state == "na"


def test_dolt_server_check_ok_when_reachable(tmp_path, monkeypatch):
    _write_dolt_metadata(tmp_path, dolt_mode="server")
    monkeypatch.setattr(
        hive_ready.dolt_health,
        "probe_shared_server",
        lambda **k: hive_ready.dolt_health.ProbeResult(True, "127.0.0.1:3308 reachable"),
    )

    check = hive_ready._dolt_server_check(tmp_path)

    assert check.state == "ok"
    assert check.required is False


def test_dolt_server_check_warns_never_fails_when_unreachable(tmp_path, monkeypatch):
    """Down is real and worth showing, but must never block `bh hive ready`'s exit code —
    it's an operational fact bh does not own (no daemon in the dolt lifecycle path)."""
    _write_dolt_metadata(tmp_path, dolt_mode="server")
    monkeypatch.setattr(
        hive_ready.dolt_health,
        "probe_shared_server",
        lambda **k: hive_ready.dolt_health.ProbeResult(
            False, "127.0.0.1:3308 refused the connection — nothing listening"
        ),
    )

    check = hive_ready._dolt_server_check(tmp_path)

    assert check.state == "warn"
    assert check.required is False
    assert "bd dolt start" in check.detail


def test_dolt_server_check_warns_on_engine_metadata_mismatch(tmp_path, monkeypatch):
    _write_dolt_metadata(tmp_path, dolt_mode="embedded")
    monkeypatch.setenv("BEADS_DOLT_SHARED_SERVER", "1")

    check = hive_ready._dolt_server_check(tmp_path)

    assert check.state == "warn"
    assert check.required is False
    assert "embedded" in check.detail


def test_scan_includes_dolt_server_line(world, monkeypatch):
    """End to end through `scan()`: an unmigrated (embedded) hive's line is 'na', never
    required — the gate's exit code is unaffected."""
    main = _make_ready(world)
    cfg = config.load()
    entry = {
        "provider": "github",
        "org": "myorg",
        "repo": "myrepo",
        "prefix": "mr",
        "kind": "personal",
    }
    checks = hive_ready.scan(cfg, ("github", "myorg", "myrepo"), entry, main)
    line = next(c for c in checks if c.label == "dolt server")
    assert line.state == "na"
    assert line.required is False


def test_host_daemon_check_is_na_when_not_configured(monkeypatch):
    monkeypatch.setattr(daemon_supervisor, "configured", lambda cfg: False)
    check = hive_ready._host_daemon_check({})
    assert check == hive_ready.Check(
        "host daemon", False, "na", "disabled (host.daemon.enabled=false)"
    )


def test_host_daemon_unavailable_warns_but_never_blocks_hive_readiness(monkeypatch):
    monkeypatch.setattr(daemon_supervisor, "configured", lambda cfg: True)
    monkeypatch.setattr(
        daemon_supervisor,
        "daemon_service_status",
        lambda: SimpleNamespace(
            healthy=False,
            state="listener-unreachable",
            readiness=SimpleNamespace(detail="connection refused"),
            payload=lambda: {"readiness": {"detail": "connection refused"}},
            supervisor=SimpleNamespace(
                start_command="bh host daemon start", supported=True, handoff=None
            ),
        ),
    )

    check = hive_ready._host_daemon_check({})

    assert check.state == "warn"
    assert check.required is False
    assert "connection refused" in check.detail
    assert "bh host daemon start" in check.detail


def test_host_daemon_detect_only_handoff_warns_without_claiming_lifecycle(monkeypatch):
    monkeypatch.setattr(daemon_supervisor, "configured", lambda cfg: True)
    monkeypatch.setattr(
        daemon_supervisor,
        "daemon_service_status",
        lambda: SimpleNamespace(
            healthy=False,
            state="stopped",
            readiness=SimpleNamespace(detail="daemon is stopped"),
            payload=lambda: {"readiness": {"detail": "daemon is stopped"}},
            supervisor=SimpleNamespace(
                start_command="must not be rendered",
                supported=False,
                handoff="platform lifecycle management is owned by bh-q0lol.14",
            ),
        ),
    )

    check = hive_ready._host_daemon_check({})

    assert check.state == "warn"
    assert "bh-q0lol.14" in check.detail
    assert "must not be rendered" not in check.detail


# ---------------------------------------------------------------------------
# tracker adapter rows (T2 of the tracker.adapter ADR): informational, one per bound store.
# ---------------------------------------------------------------------------

_TRACKER_TOKEN = "ghp_" + "A1b2C3d4E5" * 4
_TRACKER_ON = {
    "enabled": True,
    "read": {"issues": {"enabled": True}, "comments": {"enabled": False}},
}


def _tracker_manifest_source():
    """A TEST-ONLY manifest source: the real package manifest ships separately."""
    from beadhive.kernel.plugins import (
        BuiltInManifestSource,
        ManifestDocument,
        ManifestProvenance,
    )

    doc = {
        "capabilities": {"provides": [{"api_version": 1, "id": "tracker.adapter"}]},
        "compatibility": {
            "beadhive": {"maximum_exclusive": "1.0.0", "minimum_inclusive": "0.15.0"},
            "plugin_kernel": {"maximum_exclusive": "2.0.0", "minimum_inclusive": "1.0.0"},
        },
        "configuration": {
            "legacy_namespaces": [],
            "namespace": "plugins.tracker-github",
            "schema_artifact": None,
        },
        "lifecycle": {"subscriptions": []},
        "manifest_version": 1,
        "plugin_id": "tracker-github",
        "plugin_version": "1.0.0",
        "presentation": {"cli": []},
        "security": {"credentials": [], "executables": [], "permissions": []},
    }
    return BuiltInManifestSource(
        (ManifestDocument(ManifestProvenance("test-only", "t.json"), json.dumps(doc).encode()),)
    )


def _bind_tracker(world, monkeypatch, *, plugins=None, installed=True):
    """Bind the current hive's public store to the tracker adapter, optionally switching the
    plugin on, with a test-only manifest source standing in for the package."""
    from beadhive.bootstrap import tracker as tracker_module

    cfg = config.load()
    entry = next(e for e in cfg["managed_repos"] if e["repo"] == "myrepo")
    entry["stores"] = {
        "internal": {"remote": "widget-private"},
        "public": {
            "prefix": "mrpub",
            "path": str(world.tmp / "stores" / "public"),
            "remote": "git-origin",
            "source": "github-issues",
            "adapter": "tracker-github",
        },
    }
    if plugins is not None:
        cfg["plugins"] = plugins
    config.save(cfg)
    from beadhive.kernel.plugins import BuiltInManifestSource

    source = _tracker_manifest_source() if installed else BuiltInManifestSource(())
    monkeypatch.setattr(tracker_module, "builtin_manifest_source", lambda: source)


def _tracker_lines(world):
    result = hive_ready.probe_readiness()
    return result, [c for c in result.checks if c.label == "tracker adapter"]


def test_a_hive_with_no_binding_shows_no_tracker_row_and_builds_no_composition(world, monkeypatch):
    from beadhive.bootstrap import tracker as tracker_module

    def forbidden(**_kwargs):
        raise AssertionError("an unbound hive must not build the tracker composition")

    monkeypatch.setattr(tracker_module, "compose_tracker_category", forbidden)
    _make_ready(world)

    result, lines = _tracker_lines(world)

    assert lines == []
    assert result.ready is True


def test_a_bound_store_with_the_plugin_disabled_is_one_na_row_and_changes_nothing(
    world, monkeypatch
):
    _make_ready(world)
    baseline = hive_ready.probe_readiness()
    _bind_tracker(world, monkeypatch)  # plugins.tracker-github absent: off

    result, lines = _tracker_lines(world)

    (line,) = lines
    assert (line.required, line.state) == (False, "na")
    assert "disabled" in line.detail and line.detail.startswith("public:")
    # Conformance is unaffected: same verdict and the same set of required checks as unbound.
    assert result.ready is baseline.ready is True
    required = [(c.label, c.state) for c in result.checks if c.required]
    assert required == [(c.label, c.state) for c in baseline.checks if c.required]
    others = [c for c in result.checks if c.label != "tracker adapter"]
    assert [(c.label, c.required, c.state) for c in others] == [
        (c.label, c.required, c.state) for c in baseline.checks
    ]


def test_a_bound_store_whose_plugin_is_not_installed_is_an_off_row_naming_the_extra(
    world, monkeypatch
):
    _make_ready(world)
    _bind_tracker(world, monkeypatch, installed=False)

    result, (line,) = _tracker_lines(world)

    assert (line.required, line.state) == (False, "off")
    assert "beadhive[github]" in line.detail
    assert result.ready is True


def test_a_ready_row_names_the_bound_repository_and_never_fails_the_gate(
    world, monkeypatch, capsys
):
    _make_ready(world)
    _bind_tracker(world, monkeypatch, plugins={"tracker-github": _TRACKER_ON})

    result, (line,) = _tracker_lines(world)

    assert (line.required, line.state) == (False, "ok")
    assert "myorg/myrepo" in line.detail and "issues.read" in line.detail
    assert _run(verbose=True) == 0
    assert "tracker adapter" in capsys.readouterr().out


def test_every_problem_row_stays_a_non_required_warning(world, monkeypatch):
    _make_ready(world)
    # Enabled but the package is absent: the strongest row the ADR allows (R9 error once on).
    _bind_tracker(world, monkeypatch, plugins={"tracker-github": _TRACKER_ON}, installed=False)

    result, (line,) = _tracker_lines(world)

    assert (line.required, line.state) == (False, "warn")
    assert result.ready is True
    assert _run() == 0


def test_the_tracker_row_carries_no_credential(world, monkeypatch, capsys):
    monkeypatch.setenv("GH_TOKEN", _TRACKER_TOKEN)
    monkeypatch.setenv("GITHUB_TOKEN", _TRACKER_TOKEN)
    _make_ready(world)
    _bind_tracker(world, monkeypatch, plugins={"tracker-github": _TRACKER_ON})

    assert _run(verbose=True) == 0
    out = capsys.readouterr().out
    assert "tracker adapter" in out
    assert _TRACKER_TOKEN not in out
    payload = hive_ready.ready_payload(True)
    assert _TRACKER_TOKEN not in json.dumps(payload)


# -- advisory link coverage (docs/BACKFILL.md "Coverage"): warns, never fails -------------------

_COV_REFRESH = "bh backfill coverage --refresh"


def _enable_coverage(world, main, ratios=None):
    cfg = config.load()
    cfg["backfill"] = {"coverage": {"enabled": True}}
    config.save(cfg)
    if ratios is None:
        return
    entry = registry.find_entry(config.load(), "github", "myorg", "myrepo")
    write_coverage_cache(
        state_path(entry, main, config.home()),
        CoverageReport(
            computed_at="2026-11-01T00:00:00Z",
            inputs_hash="sha256:" + "0" * 64,
            group=None,
            settings=CoverageSettings(),
            beads=Ratio(*ratios),
            commits=Ratio(*ratios),
            docs=Ratio(*ratios),
        ),
    )


def _checks():
    result = hive_ready.probe_readiness()
    return result, {c.label: c for c in result.checks}


def test_coverage_check_off_by_default_adds_no_line(world) -> None:
    _make_ready(world)
    result, checks = _checks()
    assert result.ready and "link coverage" not in checks


def test_low_coverage_ratios_warn_but_never_fail_readiness(world) -> None:
    main = _make_ready(world)
    _enable_coverage(world, main, ratios=(1, 10))

    result, checks = _checks()

    assert result.ready is True
    assert (checks["link coverage"].required, checks["link coverage"].state) == (False, "warn")
    assert "10.0% (1/10) !" in checks["link coverage"].detail


def test_missing_coverage_cache_hints_at_refresh_and_never_fails_readiness(world) -> None:
    main = _make_ready(world)
    _enable_coverage(world, main)

    result, checks = _checks()

    assert result.ready is True
    assert checks["link coverage"].state == "off"
    assert "never computed" in checks["link coverage"].detail
    assert _COV_REFRESH in checks["link coverage"].detail


def test_probe_readiness_ignores_process_cwd_for_repo_files(world):
    """Probing two hives from a third directory resolves .beads and .claude/settings.json
    against each probed repo, not the process cwd (bh-9grrq)."""
    _fake_plugin(world)
    _install_plugin(world)
    full = world.ws_root / "github" / "myorg" / "full"
    bare = world.ws_root / "github" / "myorg" / "bare"
    for repo in (full, bare):
        repo.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=repo)
    (full / ".beads").mkdir()
    (full / ".claude").mkdir()
    (full / ".claude" / "settings.json").write_text("{}\n")
    _register(world, repo="full", prefix="fl", furnish="full")
    _register(world, repo="bare", prefix="br", furnish="full", hq=False)
    elsewhere = world.ws_root / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / ".beads").mkdir()  # a decoy that must not satisfy either probe
    world.chdir(elsewhere)

    def states(result):
        return {c.label: c.state for c in result.checks}

    full_states = states(hive_ready.probe_readiness(cwd=full))
    bare_states = states(hive_ready.probe_readiness(cwd=bare))
    assert full_states["beads initialized"] == "ok"
    assert full_states["claude settings"] == "ok"
    assert bare_states["beads initialized"] != "ok"
    assert bare_states["claude settings"] != "ok"


def test_probe_readiness_resolves_bundled_skills_and_agents_against_probed_root(world):
    """Copy mode: the local skills/ and .claude/agents/ are looked up under the probed repo,
    not the process cwd (bh-9grrq). Plugin mode would return early before either helper."""
    _fake_plugin(world)
    full = world.ws_root / "github" / "myorg" / "full"
    bare = world.ws_root / "github" / "myorg" / "bare"
    for repo in (full, bare):
        repo.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=repo)
    (full / "skills" / "demo-skill").mkdir(parents=True)
    (full / ".claude" / "agents").mkdir(parents=True)
    (full / ".claude" / "agents" / "developer.md").write_text("agent\n")
    _register(world, repo="full", prefix="fl", furnish="full")
    _register(world, repo="bare", prefix="br", furnish="full", hq=False)
    cfg = config.load()
    cfg["claude"] = {"source": "copy"}
    config.save(cfg)
    elsewhere = world.ws_root / "elsewhere"
    # Decoy cwd that holds the files: pre-fix code would find them here for BOTH probes.
    (elsewhere / "skills" / "demo-skill").mkdir(parents=True)
    (elsewhere / ".claude" / "agents").mkdir(parents=True)
    (elsewhere / ".claude" / "agents" / "developer.md").write_text("agent\n")
    world.chdir(elsewhere)

    def states(result):
        return {c.label: c.state for c in result.checks}

    full_states = states(hive_ready.probe_readiness(cwd=full))
    bare_states = states(hive_ready.probe_readiness(cwd=bare))
    for label in ("skills", "agents"):
        assert full_states[label] == "ok", label
        assert bare_states[label] != "ok", label


def test_hive_ready_never_consults_doctor_sections(world, monkeypatch, capsys):
    """bh-d6vmbm: the doctor skip list must not change `hive ready` — it neither collects the
    doctor payload nor depends on the two sections the doctor now skips."""
    from beadhive import doctor

    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise AssertionError("hive ready must not run doctor sections")

    for name in ("_collect", "doctor_payload", "_data_warnings", "_data_writer_fence"):
        monkeypatch.setattr(doctor, name, boom)
    _make_ready(world)

    assert _run() == 0
    assert "ready for AGF" in capsys.readouterr().out
    assert calls["n"] == 0


# ---- dolt remote (bh-l0mdoq) -------------------------------------------------------------
# A required line that reuses dolt_remote_reconcile.reconcile_hive read-only. A fake Engine
# stands in for `bd dolt remote list`; any mutation it is asked for fails the test.

HQ_URL = "s3://acme-beads/beads/myrepo"
STALE_URL = "git+ssh://git@github.com/myorg/myrepo.git"


class _RemoteEngine:
    def __init__(self, remotes=None, list_ok=True):
        self.remotes = dict(remotes or {})
        self.list_ok = list_ok
        self.mutations: list[str] = []

    def list_remotes(self, cwd):
        from beadhive import engine

        if not self.list_ok:
            return engine.RemoteListing(ok=False, error="timeout")
        rows = tuple(engine.DoltRemoteEntry(n, u) for n, u in self.remotes.items())
        return engine.RemoteListing(ok=True, remotes=rows)

    def __getattr__(self, item):  # add/remove/replace/push/pull/fetch/reset: never reached
        self.mutations.append(item)
        raise AttributeError(item)


def _remote_world(monkeypatch, remotes, *, writer=None, list_ok=True):
    """Install a fake engine; `writer` names another frame (this host is a replica) or None
    (this host is the writer)."""
    from beadhive import dolt_remote_reconcile, engine, write_policy

    fake = _RemoteEngine(remotes, list_ok=list_ok)
    monkeypatch.setattr(engine, "get_engine", lambda *a, **k: fake)
    monkeypatch.setattr(dolt_remote_reconcile, "_leased", lambda cfg, entry: False)
    where = (
        None
        if writer is None
        else write_policy.OffPrimary("mr", writer, "this-frame", cut_over=True)
    )
    monkeypatch.setattr(write_policy, "off_primary", lambda **k: where)
    return fake


def _with_descriptor(url=HQ_URL):
    cfg = config.load()
    entry = next(e for e in cfg["managed_repos"] if e["prefix"] == "mr")
    entry["dolt_remote"] = {"url": url, "name": "origin"}
    config.save(cfg)


def _remote_line(world):
    cfg = config.load()
    entry = registry.find_entry(cfg, "github", "myorg", "myrepo")
    root = world.ws_root / "github" / "myorg" / "myrepo"
    return hive_ready._dolt_remote_check(cfg, entry, root)


def test_dolt_remote_mismatch_fails_hive_ready(world, monkeypatch, capsys):
    _make_ready(world)
    _with_descriptor()
    fake = _remote_world(monkeypatch, {"origin": STALE_URL})

    assert _run(verbose=True) == 1
    out = capsys.readouterr().out
    assert "✗ dolt remote" in out and "not ready for AGF" in out
    assert fake.mutations == []  # read-only: nothing repointed


def test_dolt_remote_in_sync_is_a_required_ok_line(world, monkeypatch, capsys):
    _make_ready(world)
    _with_descriptor()
    _remote_world(monkeypatch, {"origin": HQ_URL})

    assert _run() == 0
    line = _remote_line(world)
    assert (line.required, line.state) == (True, "ok")


def test_dolt_remote_hint_on_a_replica_is_repoint_fetch_reset(world, monkeypatch):
    _make_ready(world)
    _with_descriptor()
    fake = _remote_world(monkeypatch, {"origin": STALE_URL}, writer="writer-frame")

    line = _remote_line(world)
    assert (line.required, line.state) == (True, "missing")
    assert "writer-frame" in line.detail
    assert f"bd dolt remote remove origin` then `bd dolt remote add origin {HQ_URL}" in line.detail
    assert "DOLT_FETCH('origin')" in line.detail
    assert "DOLT_RESET('--hard', 'origin/main')" in line.detail
    lowered = line.detail.lower()
    for forbidden in ("bootstrap", "pull", "merge", "migration"):
        assert forbidden not in lowered, forbidden
    assert fake.mutations == []


def test_dolt_remote_hint_on_the_writer_keeps_the_migration_wording(world, monkeypatch):
    _make_ready(world)
    _with_descriptor()
    _remote_world(monkeypatch, {"origin": STALE_URL}, writer=None)

    line = _remote_line(world)
    assert (line.required, line.state) == (True, "missing")
    assert "moving a corpus is a migration (bh-ksmt0)" in line.detail
    assert "DOLT_RESET" not in line.detail and "DOLT_FETCH" not in line.detail


def test_dolt_remote_unreadable_fence_keeps_the_writer_wording(world, monkeypatch):
    from beadhive import guard, write_policy

    _make_ready(world)
    _with_descriptor()
    _remote_world(monkeypatch, {"origin": STALE_URL})

    def unreadable(**_k):
        raise guard.WriterUnreadable("mr: cannot read the local bh_writer")

    monkeypatch.setattr(write_policy, "off_primary", unreadable)
    line = _remote_line(world)
    assert line.state == "missing" and "migration (bh-ksmt0)" in line.detail
    assert "DOLT_RESET" not in line.detail


def test_dolt_remote_not_applicable_without_a_descriptor(world, monkeypatch, capsys):
    _make_ready(world)
    fake = _remote_world(monkeypatch, {"origin": STALE_URL})

    assert _run() == 0
    line = _remote_line(world)
    assert (line.required, line.state) == (False, "na")
    assert fake.mutations == []


def test_dolt_remote_not_applicable_without_a_local_store(world, monkeypatch):
    _make_ready(world)
    _with_descriptor()
    _remote_world(monkeypatch, {"origin": STALE_URL})
    (world.ws_root / "github" / "myorg" / "myrepo" / ".beads").rmdir()

    line = _remote_line(world)
    assert (line.required, line.state) == (False, "na")


def test_dolt_remote_missing_registration_and_unreadable_listing_only_warn(world, monkeypatch):
    _make_ready(world)
    _with_descriptor()
    fake = _remote_world(monkeypatch, {})
    line = _remote_line(world)
    assert (line.required, line.state) == (False, "warn")
    assert "--reconcile" in line.detail and fake.mutations == []

    _remote_world(monkeypatch, {"origin": STALE_URL}, list_ok=False)
    line = _remote_line(world)
    assert (line.required, line.state) == (False, "warn")


def test_dolt_remote_name_mismatch_is_a_required_failure(world, monkeypatch):
    _make_ready(world)
    _with_descriptor()
    _remote_world(monkeypatch, {"hq": HQ_URL})

    line = _remote_line(world)
    assert (line.required, line.state) == (True, "missing")
    assert line.detail.startswith("name-mismatch")


def _unupgraded_store(monkeypatch):
    from beadhive import dolt_health

    asked = []

    def advise(root):
        asked.append(root)
        return "the store needs an upgrade"

    monkeypatch.setattr(dolt_health, "store_upgrade_advice", advise)
    return asked


def test_bh_hive_ready_reads_the_store_for_an_upgrade(world, monkeypatch, capsys):
    main = _make_ready(world)
    asked = _unupgraded_store(monkeypatch)

    with pytest.raises(typer.Exit):
        hive_ready.run_check(cwd=main)

    assert "the store needs an upgrade" in capsys.readouterr().out
    assert len(asked) == 1


def test_the_heartbeat_readiness_probe_never_reads_the_store_for_an_upgrade(world, monkeypatch):
    """The heartbeat wants ``.ready`` alone; that read can take many seconds (bh-63drij)."""
    from beadhive import bd, heartbeat_report

    main = _make_ready(world)
    asked = _unupgraded_store(monkeypatch)
    pinged = SimpleNamespace(returncode=0, stdout='{"status": "ok"}')
    monkeypatch.setattr(registry, "hive_dir", lambda _entry: main)
    monkeypatch.setattr(bd, "routes", lambda _d: SimpleNamespace(database_ping=lambda **_k: pinged))
    monkeypatch.chdir(main)

    assert heartbeat_report.hive_ready({"prefix": "zf"}) is True
    assert asked == []
