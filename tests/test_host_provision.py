"""`bh host provision` — the ordered, idempotent, resumable new-host adoption path (bh-twc8.1).

Covers the acceptance bar directly:
  * each step PROBES before acting, so a re-run against any partial state is safe and reports
    done/skipped/would/failed rather than mutating blindly;
  * `host.yaml` is never clobbered/reminted (config.scaffold_home's contract, reused here);
  * `hq.remote` is stated (config or answers file) or asked for with the SAME prompt `bh hq
    clone` uses, never derived (bh-m9qdh8);
  * `--dry-run` never mutates (no writes, no subprocess calls, no prompts);
  * the verifying gate (`status`/`_step_verify`) fails when the host isn't actually usable;
  * the `.beads` 0700 permission fix runs as part of the flow;
  * one step raising never aborts the rest of the pipeline (`provision`'s per-step try/except);
  * the fleet/host config-partition conflict a freshly-templated config.yaml collides into the
    moment a real fleet.yaml lands (`hq clone`) is reconciled automatically, via a rewrite that
    sidesteps a real ruamel round-trip bug (deleting the LAST key of a nested mapping corrupts
    the file) rather than triggering it.

The autouse `_sandbox_bh_home` fixture (tests/conftest.py) isolates `BH_HOME` per test (and
seeds a minimal starter `config.yaml`), so every test below runs against a throwaway home —
never the operator's real `~/.beadhive`. Tests needing `$GIT_WORKSPACE` / real hive dirs use the
`world` fixture, matching test_hive_ready.py's convention.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

from beadhive import config, host, host_provision, hosts, registry
from beadhive.cli import app
from harness.world import git

runner = CliRunner()


@pytest.fixture
def gh_calls(tmp_path, monkeypatch):
    """A ``gh`` on PATH that only records that it was asked."""
    bin_dir, log = tmp_path / "gh-bin", tmp_path / "gh-calls"
    bin_dir.mkdir()
    log.write_text("")
    (bin_dir / "gh").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\necho someone\n')
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


class _Res:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


# ---- module shape --------------------------------------------------------------


def test_plan_has_one_name_per_step_and_every_glyph_status_is_mapped():
    assert len(host_provision.PLAN) == 13
    assert host_provision.PLAN[-1] == "adopt"
    # bh-1kzc: the gate provision used to require out of band is now its own first step.
    assert host_provision.PLAN[0] == "setup check"
    # bh-ijd4: `git identity` CANNOT run before HQ lands — the operator's name/email arrive with
    # the clone, which is why `config init` (owner of the per-host signing key) cannot own it.
    assert host_provision.PLAN.index("git identity") > host_provision.PLAN.index("hq clone")
    assert set(host_provision.GLYPH) == {"done", "skipped", "would", "failed"}


# ---- step 1: config init --------------------------------------------------------


def test_config_init_writes_on_a_fresh_home():
    result = host_provision._step_config_init(dry_run=False)

    assert result.status == "done"
    assert host.path().exists()
    assert config.config_path().exists()


def test_config_init_skips_once_already_scaffolded():
    host_provision._step_config_init(dry_run=False)

    result = host_provision._step_config_init(dry_run=False)

    assert result.status == "skipped"


def test_config_init_dry_run_never_writes_host_yaml():
    result = host_provision._step_config_init(dry_run=True)

    assert result.status == "would"
    assert not host.path().exists()  # zero mutation


def test_config_init_never_reminits_an_existing_host_id():
    host_provision._step_config_init(dry_run=False)
    original = host.host_id()

    host_provision._step_config_init(dry_run=False)  # a second, "resumed" run

    assert host.host_id() == original


# ---- step 2: git workspace update -----------------------------------------------


def test_git_workspace_update_skips_when_no_sources_present(world):
    """bh-hsus.4: git-workspace has no `enabled` flag any more (it's a required dep) — the
    only way this step skips (once a config.yaml exists) is no workspace*.toml sources."""
    result = host_provision._step_git_workspace_update(dry_run=False)

    assert result.status == "skipped"
    assert "workspace" in result.detail


def _enable_git_workspace_with_source(world):
    (world.ws_root / "workspace.toml").write_text('[[provider]]\nprovider = "github"\n')


def _git_repo(root: Path, rel: str) -> None:
    (root / rel / ".git").mkdir(parents=True)


def _fake_workspace_run(listed: list[str], calls: list, *, lock_rc=0, update_rc=0):
    """A ``run`` double for the git-workspace step: ``git workspace --workspace <stage> lock``
    writes a lockfile naming *listed* into the STAGE it was pointed at (as the real child does);
    a bare ``git workspace update`` returns *update_rc*. Every call is recorded."""

    def fake(cmd, **k):
        calls.append(list(cmd))
        if cmd[:3] == ["git", "workspace", "--workspace"] and cmd[-1] == "lock":
            if lock_rc:
                return _Res(lock_rc, "", "provider query failed")
            body = "".join(f'[[repo]]\npath = "{p}"\nurl = "x"\n' for p in listed)
            (Path(cmd[3]) / "workspace-lock.toml").write_text(body)
            return _Res(0)
        if cmd == ["git", "workspace", "update"]:
            return _Res(update_rc, "", "boom" if update_rc else "")
        return _Res(1)

    return fake


def _updates(calls):
    return [c for c in calls if c == ["git", "workspace", "update"]]


def test_git_workspace_update_dry_run_lists_the_exact_repos_and_never_touches_the_root(
    world, monkeypatch
):
    """bh-8nla1l: the plan names what the update would clone — not just "would run" — and the
    only child it runs is the provider lock, in a private staging directory."""
    _enable_git_workspace_with_source(world)
    _git_repo(world.ws_root, "github/acme/kept")
    before = sorted(p.relative_to(world.ws_root) for p in world.ws_root.rglob("*"))
    calls = []
    monkeypatch.setattr(
        host_provision,
        "run",
        _fake_workspace_run(["github/acme/kept", "github/acme/new-a", "github/acme/new-b"], calls),
    )

    result = host_provision._step_git_workspace_update(dry_run=True)

    assert result.status == "would"
    assert "clone 2, archive candidates 0, keep 1" in result.detail
    assert "clone:   github/acme/new-a" in result.detail
    assert "clone:   github/acme/new-b" in result.detail
    assert _updates(calls) == []
    assert all(Path(c[3]).resolve() != world.ws_root.resolve() for c in calls)
    assert sorted(p.relative_to(world.ws_root) for p in world.ws_root.rglob("*")) == before


@pytest.mark.parametrize("dry_run", [True, False])
def test_git_workspace_update_refuses_archive_candidates_without_allow_archive(
    world, monkeypatch, dry_run
):
    """The reported workstation: repos on disk the provider list does not name. Neither a dry
    run nor a live one plans to run the update over them; both list every one."""
    _enable_git_workspace_with_source(world)
    for rel in ("contrib/me/beads", "contrib/me/observaloop", "github/acme/kept"):
        _git_repo(world.ws_root, rel)
    calls = []
    monkeypatch.setattr(
        host_provision, "run", _fake_workspace_run(["github/acme/kept", "github/acme/new"], calls)
    )

    result = host_provision._step_git_workspace_update(dry_run=dry_run)

    assert result.status == "skipped"
    assert "NOT run" in result.detail and "--allow-archive" in result.detail
    assert "archive: contrib/me/beads" in result.detail
    assert "archive: contrib/me/observaloop" in result.detail
    assert "clone:   github/acme/new" in result.detail
    assert "archive: github/acme/kept" not in result.detail
    assert _updates(calls) == []
    assert (world.ws_root / "contrib/me/beads/.git").is_dir()  # nothing moved


def test_git_workspace_update_runs_over_archive_candidates_only_with_allow_archive(
    world, monkeypatch
):
    _enable_git_workspace_with_source(world)
    _git_repo(world.ws_root, "contrib/me/beads")
    calls = []
    monkeypatch.setattr(host_provision, "run", _fake_workspace_run([], calls))

    planned = host_provision._step_git_workspace_update(dry_run=True, allow_archive=True)
    assert planned.status == "would"
    assert "archive: contrib/me/beads" in planned.detail
    assert _updates(calls) == []

    result = host_provision._step_git_workspace_update(dry_run=False, allow_archive=True)

    assert result.status == "done"
    assert "archive: contrib/me/beads" in result.detail
    assert len(_updates(calls)) == 1


def test_git_workspace_update_fails_when_its_plan_cannot_be_computed(world, monkeypatch):
    """An update whose effect nobody could list does not run."""
    _enable_git_workspace_with_source(world)
    calls = []
    monkeypatch.setattr(host_provision, "run", _fake_workspace_run([], calls, lock_rc=1))

    result = host_provision._step_git_workspace_update(dry_run=False)

    assert result.status == "failed"
    assert "provider query failed" in result.detail
    assert _updates(calls) == []


def test_git_workspace_update_runs_and_reports_done(world, monkeypatch):
    _enable_git_workspace_with_source(world)
    calls = []
    monkeypatch.setattr(host_provision, "run", _fake_workspace_run(["github/acme/r"], calls))

    result = host_provision._step_git_workspace_update(dry_run=False)

    assert result.status == "done"
    assert "clone:   github/acme/r" in result.detail
    assert len(_updates(calls)) == 1


def test_git_workspace_update_reports_failed_on_nonzero_exit(world, monkeypatch):
    _enable_git_workspace_with_source(world)
    monkeypatch.setattr(host_provision, "run", _fake_workspace_run([], [], update_rc=1))

    result = host_provision._step_git_workspace_update(dry_run=False)

    assert result.status == "failed"
    assert "boom" in result.detail


# ---- step 3: hq.remote -----------------------------------------------------------


def test_hq_remote_skips_when_already_explicitly_set():
    cfg = config.load()
    cfg["hq"] = {"remote": "acme/beadhive-hq"}
    config.save(cfg)

    result = host_provision._step_hq_remote(dry_run=False)

    assert result.status == "skipped"
    assert "acme/beadhive-hq" in result.detail


def test_hq_remote_dry_run_never_prompts_or_persists(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("must not prompt under --dry-run")

    monkeypatch.setattr(host_provision.hq.typer, "prompt", boom)

    for address, text in (("acme/our-hq", "acme/our-hq"), ("", "would ask")):
        result = host_provision._step_hq_remote(dry_run=True, address=address)
        assert result.status == "would" and text in result.detail
    assert host_provision.config.hq_cfg(config.load()).get("remote") in (None, "")


def test_hq_remote_persists_the_stated_address():
    result = host_provision._step_hq_remote(dry_run=False, address="acme/our-hq")

    assert result.status == "done"
    assert config.hq_cfg(config.load())["remote"] == "acme/our-hq"


def test_hq_remote_failed_without_an_address(gh_calls):
    result = host_provision._step_hq_remote(dry_run=False)

    assert result.status == "failed" and "config set hq.remote" in result.detail
    assert gh_calls.read_text() == ""


# ---- reconciliation: the fleet/host config-partition collision -----------------


def test_delete_leaf_pruning_empty_removes_a_wholly_emptied_section():
    node = {"worktrees": {"a": 1, "b": 2}, "other": {"x": 1}}

    config._delete_leaf_pruning_empty(node, "worktrees.a")
    assert node == {"worktrees": {"b": 2}, "other": {"x": 1}}  # sibling survives, section stays

    config._delete_leaf_pruning_empty(node, "worktrees.b")
    assert node == {"other": {"x": 1}}  # last child gone -> the whole section is pruned


def test_delete_leaf_pruning_empty_prunes_multiple_ancestor_levels():
    node = {"dimensions": {"component": {"description": "x"}, "size": {"values": []}}}

    config._delete_leaf_pruning_empty(node, "dimensions.component.description")

    # "component" had exactly one leaf -> it AND then (were dimensions now empty) dimensions
    # itself would prune; "size" survives so only "component" disappears here.
    assert node == {"dimensions": {"size": {"values": []}}}


def _write_conflicting_host_config():
    """A host config carrying a mix of FLEET-classified keys (some of which fully occupy a
    nested section, so pruning it away is exercised too) and a HOST-classified key that must
    survive reconciliation untouched."""
    config.save(
        {
            "schema_version": 1,
            "providers": ["github"],
            "exclude": {"orgs": [], "repos": []},  # both children FLEET -> the whole section prunes
            "otel": {"enabled": False},  # HOST-classified -> must survive
        }
    )


def test_reconcile_after_clone_drops_fleet_keys_and_config_loads_cleanly():
    _write_conflicting_host_config()
    config.hq_dir().mkdir(parents=True, exist_ok=True)
    config.fleet_path().write_text('schema_version: 1\ndelimiter: ":"\nmanaged_repos: []\n')

    dropped = host_provision._reconcile_host_config_after_clone()

    assert set(dropped) >= {"schema_version", "providers", "exclude.orgs", "exclude.repos"}
    cfg = config.load()  # must not raise ConfigError anymore
    assert cfg["schema_version"] == 1  # now sourced from fleet.yaml, not the stale host copy
    host_cfg = config.load_host()
    assert "exclude" not in host_cfg  # the whole now-empty section was pruned
    assert host_cfg["otel"] == {"enabled": False}  # host-classified — never touched


def test_reconcile_after_clone_is_a_noop_without_a_fleet_yaml():
    _write_conflicting_host_config()  # would conflict IF a fleet.yaml existed — none does yet

    dropped = host_provision._reconcile_host_config_after_clone()

    assert dropped == []
    assert config.load_host()["schema_version"] == 1  # left completely untouched


def test_reconcile_after_clone_is_a_noop_when_config_already_loads_cleanly(monkeypatch):
    """A host config that does NOT conflict with the real fleet.yaml (e.g. one that never set
    any fleet-shaped key at all) must be left byte-for-byte alone — reconciliation is gated on
    `config.load()` actually raising, never a speculative rewrite."""
    config.save({"otel": {"enabled": False}})
    config.hq_dir().mkdir(parents=True, exist_ok=True)
    config.fleet_path().write_text('schema_version: 1\ndelimiter: ":"\nmanaged_repos: []\n')
    before = config.config_path().read_text()

    dropped = host_provision._reconcile_host_config_after_clone()

    assert dropped == []
    assert config.config_path().read_text() == before


def test_reconcile_after_clone_degrades_when_host_config_is_absent():
    config.config_path().unlink()

    assert host_provision._reconcile_host_config_after_clone() == []


# ---- step 4: hq clone -------------------------------------------------------------


def test_hq_clone_skips_and_reconciles_when_hq_already_present(monkeypatch):
    host_provision._step_config_init(dry_run=False)
    config.hq_dir().mkdir(parents=True, exist_ok=True)
    config.fleet_path().write_text('schema_version: 1\ndelimiter: ":"\nmanaged_repos: []\n')
    called = []
    monkeypatch.setattr(host_provision.hq, "clone", lambda **k: called.append(k))

    result = host_provision._step_hq_clone(dry_run=False)

    assert result.status == "skipped"
    assert called == []  # never re-clones an already-present HQ
    config.load()  # reconciled -> loads cleanly


def test_hq_clone_skips_when_no_address_is_set(gh_calls):
    result = host_provision._step_hq_clone(dry_run=False)

    assert result.status == "skipped"
    assert "hq.remote" in result.detail
    assert gh_calls.read_text() == ""


def test_hq_clone_dry_run_makes_no_clone_call(monkeypatch):
    cfg = config.load()
    cfg["hq"] = {"remote": "acme/beadhive-hq"}
    config.save(cfg)
    called = []
    monkeypatch.setattr(host_provision.hq, "clone", lambda **k: called.append(k))

    result = host_provision._step_hq_clone(dry_run=True)

    assert result.status == "would"
    assert called == []


def test_hq_clone_done_reconciles_after_a_successful_clone(monkeypatch):
    host_provision._step_config_init(dry_run=False)
    cfg = config.load()
    cfg["hq"] = {"remote": "acme/beadhive-hq"}
    config.save(cfg)

    def fake_clone(**kwargs):
        assert kwargs.get("auto") is True  # never re-prompts — the remote is already resolved
        config.hq_dir().mkdir(parents=True, exist_ok=True)
        config.fleet_path().write_text('schema_version: 1\ndelimiter: ":"\nmanaged_repos: []\n')

    monkeypatch.setattr(host_provision.hq, "clone", fake_clone)

    result = host_provision._step_hq_clone(dry_run=False)

    assert result.status == "done"
    assert "reconciled" in result.detail
    config.load()  # loads cleanly post-clone


def test_hq_clone_reports_failed_on_hq_exit(monkeypatch):
    cfg = config.load()
    cfg["hq"] = {"remote": "acme/beadhive-hq"}
    config.save(cfg)

    def fake_clone(**kwargs):
        raise typer.Exit(1)

    monkeypatch.setattr(host_provision.hq, "clone", fake_clone)

    result = host_provision._step_hq_clone(dry_run=False)

    assert result.status == "failed"


# ---- step 5: host init -------------------------------------------------------------


def test_host_init_skips_without_a_host_identity():
    result = host_provision._step_host_init(role="viewer", force=False, dry_run=False)

    assert result.status == "skipped"
    assert "identity" in result.detail


def test_host_init_skips_without_a_local_hq():
    host_provision._step_config_init(dry_run=False)

    result = host_provision._step_host_init(role="viewer", force=False, dry_run=False)

    assert result.status == "skipped"
    assert "HQ" in result.detail or "hq" in result.detail


def _with_host_and_hq():
    host_provision._step_config_init(dry_run=False)
    config.hq_dir().mkdir(parents=True, exist_ok=True)
    (config.hq_dir() / ".beads").mkdir(parents=True, exist_ok=True)


def test_host_init_writes_a_manifest():
    _with_host_and_hq()

    result = host_provision._step_host_init(role="viewer", force=False, dry_run=False)

    assert result.status == "done"
    manifest = hosts.load(config.hq_dir(), host.host_id())
    assert manifest.role == "viewer"


def test_host_init_skips_an_existing_manifest_without_force():
    _with_host_and_hq()
    host_provision._step_host_init(role="viewer", force=False, dry_run=False)

    result = host_provision._step_host_init(role="executor", force=False, dry_run=False)

    assert result.status == "skipped"
    manifest = hosts.load(config.hq_dir(), host.host_id())
    assert manifest.role == "viewer"  # untouched — never clobbered


def test_host_init_dry_run_writes_nothing():
    _with_host_and_hq()

    result = host_provision._step_host_init(role="viewer", force=False, dry_run=True)

    assert result.status == "would"
    assert not hosts.manifest_path(config.hq_dir(), host.host_id()).exists()


# ---- step 6: bead sync -------------------------------------------------------------


def test_bead_sync_skips_without_a_local_hq():
    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "skipped"


def test_bead_sync_skips_when_no_hive_clones_present_on_disk(world):
    config.hq_dir().mkdir(parents=True, exist_ok=True)
    cfg = config.load()
    cfg.setdefault("managed_repos", []).append(
        {"provider": "github", "org": "acme", "repo": "app", "prefix": "app", "kind": "personal"}
    )
    config.save(cfg)  # registered, but never cloned to disk

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "skipped"


def _register_present_hive(world, *, prefix="app", repo="app", state="ready"):
    """A registered hive whose clone is on disk, in one of the three bead-store states
    `_step_bead_sync` distinguishes (bh-fxw6): `ready` (a local database — sync it),
    `unbootstrapped` (published config, no database — bootstrap first), `unpublished` (nothing
    committed upstream to bootstrap FROM)."""
    config.hq_dir().mkdir(parents=True, exist_ok=True)
    cfg = config.load()
    entry = {
        "provider": "github",
        "org": "acme",
        "repo": repo,
        "prefix": prefix,
        "kind": "personal",
    }
    cfg.setdefault("managed_repos", []).append(entry)
    config.save(cfg)
    hive_dir = registry.hive_dir(entry)
    beads = hive_dir / ".beads"
    beads.mkdir(parents=True, exist_ok=True)
    if state != "unpublished":
        # What the clone actually carries: bd's committed metadata, naming the mode and the
        # database — the host knows both and still had no store (the beadhive-factory state).
        (beads / "metadata.json").write_text('{"dolt_mode": "embedded", "dolt_database": "beads"}')
    if state == "ready":
        (beads / "embeddeddolt" / "beads" / ".dolt").mkdir(parents=True, exist_ok=True)
    return hive_dir


def test_bead_sync_dry_run_makes_no_sync_call(world, monkeypatch):
    _register_present_hive(world)
    _fake_engine(monkeypatch)
    calls = []
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: calls.append(k) or [])

    result = host_provision._step_bead_sync(dry_run=True)

    assert result.status == "would"
    # The ONLY call is the read-only federation-status seam (bh-vyklw), never a live sync.
    assert calls == [{"hive_ids": ["app"], "dry_run": True}]


class _StatusEngine:
    """Federation-status plus the read-only store open probe, which answers for every hive
    (store classification, bh-oj5bw, calls them ready). Any mutating verb is a test failure
    (zero mutation)."""

    def __init__(self, statuses):
        self.statuses = statuses
        self.mutations: list[str] = []

    def invoke(self, args, **_kw):
        assert "--readonly" in args
        return _Res(0, "[]")

    def federation_status(self, path, timeout=None):
        return self.statuses[Path(path).name]

    def sync_state(self, *a, **k):
        self.mutations.append("sync_state")
        raise AssertionError("dry run must not sync")

    def bootstrap(self, *a, **k):
        self.mutations.append("bootstrap")
        raise AssertionError("dry run must not bootstrap")


_AUTOSTART = "Dolt could not satisfy its auto-start path"
_BOOTSTRAP = "the store required bd bootstrap"


def _use_status_engine(monkeypatch, statuses):
    eng = _StatusEngine(statuses)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    monkeypatch.setattr(host_provision.hive_sync.engine, "get_engine", lambda _cfg=None: eng)
    return eng


def test_bead_sync_dry_run_reports_unverifiable_hives_individually(world, monkeypatch, capsys):
    """bh-vyklw: the beadhive-factory measurement — one auto-start and three bootstrap-required
    diagnostics. The dry run used to say `would sync` for all of them."""
    from beadhive.engine import FederationStatus

    names = {"cp": _AUTOSTART, "infra": _BOOTSTRAP, "run": _BOOTSTRAP, "agf": _BOOTSTRAP}
    for name in names:
        _register_present_hive(world, prefix=name, repo=name)
    eng = _use_status_engine(
        monkeypatch, {n: FederationStatus(ok=False, error=e) for n, e in names.items()}
    )

    result = host_provision._step_bead_sync(dry_run=True)

    captured = capsys.readouterr()
    assert result.status == "failed"
    assert result.detail.startswith("4/4 hive(s) unverifiable")
    assert "per-hive reasons printed above" in result.detail
    for name, error in names.items():
        assert f"acme/{name}" in result.detail
        assert f"unknown ({error})" in captured.out
    assert eng.mutations == []


def test_bead_sync_dry_run_skips_pull_only_hives_like_the_live_pass(world, monkeypatch):
    """bh-vyklw: live `_live_pass` skips a pull-only hive as non-offending, so the preview
    must not probe it (an unverifiable pull-only hive would otherwise fail the dry run)."""
    from beadhive.engine import FederationStatus

    _register_present_hive(world, prefix="up", repo="up")
    _register_present_hive(world, prefix="app", repo="app")
    cfg = config.load()
    for entry in cfg["managed_repos"]:
        if entry["prefix"] == "up":
            entry["contribution"] = "pull"
    config.save(cfg)
    _use_status_engine(
        monkeypatch,
        {"up": FederationStatus(ok=False, error=_BOOTSTRAP), "app": FederationStatus(ok=True)},
    )

    result = host_provision._step_bead_sync(dry_run=True)

    assert result.status == "would"


def test_bead_sync_dry_run_no_peer_is_a_successful_noop(world, monkeypatch):
    from beadhive.engine import FederationStatus

    _register_present_hive(world, prefix="app", repo="app")
    eng = _use_status_engine(monkeypatch, {"app": FederationStatus(ok=True, peers=())})

    result = host_provision._step_bead_sync(dry_run=True)

    assert result.status == "would"
    assert eng.mutations == []


def test_bead_sync_dry_run_honours_answers_file_selection(world, monkeypatch):
    from beadhive.engine import FederationStatus

    _register_present_hive(world, prefix="a", repo="a")
    _register_present_hive(world, prefix="b", repo="b")
    _use_status_engine(
        monkeypatch,
        {"a": FederationStatus(ok=True), "b": FederationStatus(ok=False, error=_BOOTSTRAP)},
    )

    result = host_provision._step_bead_sync(dry_run=True, hives=["a"])

    assert result.status == "would"  # the unselected, unverifiable hive is not assessed


def test_bead_sync_dry_run_unbootstrapped_hive_is_planned_not_probed(world, monkeypatch):
    _register_present_hive(world, state="unbootstrapped")
    calls = []
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: calls.append(k) or [])
    eng = _fake_engine(monkeypatch)

    result = host_provision._step_bead_sync(dry_run=True)

    assert result.status == "would"
    assert "would bootstrap first" in result.detail
    assert calls == [] and eng.calls == []


def test_bead_sync_done_when_every_hive_syncs_clean(world, monkeypatch):
    _register_present_hive(world)
    _fake_engine(monkeypatch)
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: [])

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "done"


def test_bead_sync_failed_when_a_hive_is_offending(world, monkeypatch):
    _register_present_hive(world, prefix="app")
    _fake_engine(monkeypatch)
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: ["app"])

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "failed"
    assert "app" in result.detail


# ---- step 6, bh-fxw6: a new host has no database to SYNC — bootstrap first ------------


#: bd's own `bootstrap --dry-run --json` plan for a clone whose origin publishes a store.
_SYNC_PLAN = {
    "action": "sync",
    "reason": "Found Dolt data on git origin (refs/dolt/data) — will clone from origin",
    "has_existing": False,
}


class _FakeEngine:
    """An embedded-mode engine: the read-only open answers once a database exists, and
    `bootstrap_plan` answers with bd's plan. Records every call so tests can prove the probes
    were read-only and bootstrap ran only where it should."""

    def __init__(self, returncode=0, stderr="", plan=None):
        self.calls: list[str] = []
        self.probes: list[tuple[str, ...]] = []
        self._res = _Res(returncode, "", stderr)
        self.plan = _SYNC_PLAN if plan is None else plan

    def invoke(self, args, **kwargs):
        self.probes.append(tuple(args))
        return _Res(0, "[]")

    def bootstrap_plan(self, cwd, *, env=None, timeout=0):
        self.probes.append(("bootstrap", "--dry-run", "--json"))
        return _Res(0, json.dumps(self.plan))

    def bootstrap(self, cwd, *, env=None):
        self.calls.append(str(cwd))
        if self._res.returncode == 0:
            db = Path(cwd) / ".beads" / "embeddeddolt" / "beads" / ".dolt"
            db.mkdir(parents=True, exist_ok=True)
        return self._res


def _fake_engine(monkeypatch, returncode=0, stderr=""):
    eng = _FakeEngine(returncode, stderr)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    return eng


def test_bead_sync_bootstraps_a_cloned_hive_with_no_local_database(world, monkeypatch):
    """THE beadhive-factory sequence: clone present, `.beads` committed, no database. Step 7
    drove `bd federation sync` — state movement between two EXISTING databases — and reported
    `2/2 hive(s) failed` while `bd list` said "no beads database found"."""
    hive_dir = _register_present_hive(world, state="unbootstrapped")
    eng = _fake_engine(monkeypatch)
    synced: list[str] = []
    monkeypatch.setattr(
        host_provision.hive_sync, "hive_sync", lambda **k: synced.append(k["hive_id"]) or []
    )

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "done", result.detail
    assert eng.calls == [str(hive_dir)]  # Engine.bootstrap, not a hand-rolled refs/dolt/data fetch
    assert synced == ["app"]  # and THEN synced
    assert host_provision._store_state(hive_dir) == host_provision.STORE_READY


def test_bead_sync_does_not_claim_it_synced_what_it_only_left_alone(world, monkeypatch):
    """bh-s0wj. `hive_sync` returns only an OFFENDING list, so this step knows nothing FAILED and
    cannot know anything MOVED. It used to answer "synced 1 hive(s): app" one line under a
    per-hive line saying "no federation peers — nothing to sync", which after bh-libi is the
    correct state for every hive in this fleet: zero were synced.

    Same shape as bh-1atj (a summary overstating what happened) but on the SUCCESS path, where
    nobody reads twice."""
    _register_present_hive(world, state="ready")
    _fake_engine(monkeypatch)
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: [])

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "done"
    assert "synced" not in result.detail, f"claims more than it knows: {result.detail}"
    assert "up to date" in result.detail
    assert "app" in result.detail  # still names the hives — quieter, not vaguer


def test_bead_sync_failure_still_names_what_went_wrong(world, monkeypatch):
    """The failure path keeps its precision: softening the success wording must not soften this,
    which is the line an operator acts on."""
    _register_present_hive(world, state="ready")
    _fake_engine(monkeypatch)
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: ["app: boom"])

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "failed"
    assert "app: boom" in result.detail


def test_bead_sync_does_not_bootstrap_a_host_that_already_has_a_database(world, monkeypatch):
    """Idempotent: still a no-op on re-run, which the step already promises."""
    _register_present_hive(world, state="ready")
    eng = _fake_engine(monkeypatch)
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: [])

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "done", result.detail
    assert eng.calls == []


def test_a_failed_bootstrap_is_reported_and_that_hive_is_not_synced(world, monkeypatch):
    _register_present_hive(world, state="unbootstrapped")
    _fake_engine(monkeypatch, returncode=1, stderr="dial tcp: connection refused")
    synced: list[str] = []
    monkeypatch.setattr(
        host_provision.hive_sync, "hive_sync", lambda **k: synced.append(k["hive_id"]) or []
    )

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "failed"
    assert "bootstrap" in result.detail
    assert synced == []  # syncing a store that failed to hydrate can only fail twice


def test_a_hive_with_no_committed_beads_is_reported_distinctly(world, monkeypatch):
    """'never published' is a fact about the ORIGIN repo, not this host — measured on
    github/briancripe/nvidia-hackathon, whose `.beads` is untracked upstream. bd's error there
    is "no beads project found", which is a different diagnosis from "no beads database
    found" and must not be flattened into a sync failure."""
    _register_present_hive(world, prefix="nvhack", state="unpublished")
    eng = _fake_engine(monkeypatch)
    # VERIFIED unpublished: the origin answered, without refs/dolt/data (bh-oj5bw).
    monkeypatch.setattr(host_provision, "run", lambda *_a, **_kw: _Res(0, ""))
    monkeypatch.setattr(
        host_provision.hive_sync, "hive_sync", lambda **k: pytest.fail("nothing to sync")
    )

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "skipped"
    assert "never published" in result.detail
    assert "nvhack" in result.detail
    assert eng.calls == []


def test_bead_sync_dry_run_names_what_it_would_bootstrap_and_mutates_nothing(world, monkeypatch):
    hive_dir = _register_present_hive(world, state="unbootstrapped")
    eng = _fake_engine(monkeypatch)
    monkeypatch.setattr(
        host_provision.hive_sync, "hive_sync", lambda **k: pytest.fail("dry run must not sync")
    )

    result = host_provision._step_bead_sync(dry_run=True)

    assert result.status == "would"
    assert "bootstrap" in result.detail
    assert eng.calls == []
    assert host_provision._store_state(hive_dir) == host_provision.STORE_UNBOOTSTRAPPED


# ---- step 7: fix permissions --------------------------------------------------------


def test_fix_permissions_skips_with_no_beads_dirs_present():
    result = host_provision._step_fix_permissions(dry_run=False)

    assert result.status == "skipped"


def test_fix_permissions_chmods_a_wrong_mode_dir():
    beads = config.hq_dir() / ".beads"
    beads.mkdir(parents=True)
    beads.chmod(0o750)

    result = host_provision._step_fix_permissions(dry_run=False)

    assert result.status == "done"
    assert stat.S_IMODE(beads.stat().st_mode) == 0o700


def test_fix_permissions_skips_when_already_0700():
    beads = config.hq_dir() / ".beads"
    beads.mkdir(parents=True)
    beads.chmod(0o700)

    result = host_provision._step_fix_permissions(dry_run=False)

    assert result.status == "skipped"


def test_fix_permissions_dry_run_never_chmods():
    beads = config.hq_dir() / ".beads"
    beads.mkdir(parents=True)
    beads.chmod(0o750)

    result = host_provision._step_fix_permissions(dry_run=True)

    assert result.status == "would"
    assert stat.S_IMODE(beads.stat().st_mode) == 0o750  # untouched


# ---- step 7.5: harness plugin (bh-tx2hp) --------------------------------------------


def test_harness_plugin_skips_for_a_role_that_never_runs_a_seat():
    result = host_provision._step_harness_plugin(role="viewer", dry_run=False)

    assert result.status == "skipped"
    assert "never runs a seat" in result.detail


def test_harness_plugin_skips_when_claude_cli_is_absent(monkeypatch):
    monkeypatch.setattr(host_provision.shutil, "which", lambda _cmd: None)

    result = host_provision._step_harness_plugin(role="executor", dry_run=False)

    assert result.status == "skipped"
    assert "no `claude` CLI" in result.detail


def test_harness_plugin_skips_when_already_installed(monkeypatch):
    monkeypatch.setattr(host_provision.shutil, "which", lambda _cmd: "/usr/bin/claude")
    monkeypatch.setattr(host_provision, "_is_plugin_installed", lambda _plugin: True)
    calls = []
    monkeypatch.setattr(host_provision, "_install_plugin_claude", lambda *a, **k: calls.append(1))

    result = host_provision._step_harness_plugin(role="transient", dry_run=False)

    assert result.status == "skipped"
    assert "already installed" in result.detail
    assert calls == []


def test_harness_plugin_dry_run_never_installs(monkeypatch):
    monkeypatch.setattr(host_provision.shutil, "which", lambda _cmd: "/usr/bin/claude")
    monkeypatch.setattr(host_provision, "_is_plugin_installed", lambda _plugin: False)
    calls = []
    monkeypatch.setattr(host_provision, "_install_plugin_claude", lambda *a, **k: calls.append(1))

    result = host_provision._step_harness_plugin(role="executor", dry_run=True)

    assert result.status == "would"
    assert calls == []


def test_harness_plugin_installs_and_reports_done(monkeypatch):
    monkeypatch.setattr(host_provision.shutil, "which", lambda _cmd: "/usr/bin/claude")
    monkeypatch.setattr(host_provision, "_is_plugin_installed", lambda _plugin: False)
    calls = []
    monkeypatch.setattr(host_provision, "_install_plugin_claude", lambda *a, **k: calls.append(1))

    result = host_provision._step_harness_plugin(role="executor", dry_run=False)

    assert result.status == "done"
    assert calls == [1]


def test_harness_plugin_reports_failed_rather_than_raising(monkeypatch):
    monkeypatch.setattr(host_provision.shutil, "which", lambda _cmd: "/usr/bin/claude")
    monkeypatch.setattr(host_provision, "_is_plugin_installed", lambda _plugin: False)

    def boom(*_a, **_k):
        raise RuntimeError("marketplace add failed")

    monkeypatch.setattr(host_provision, "_install_plugin_claude", boom)

    result = host_provision._step_harness_plugin(role="executor", dry_run=False)

    assert result.status == "failed"
    assert "marketplace add failed" in result.detail


# ---- step 8: verify / status --------------------------------------------------------


def test_status_reports_the_right_checks_failing_on_a_bare_home():
    """No `bh host provision` has run at all yet — only the pieces the autouse fixture's own
    starter config.yaml happens to satisfy (config.yaml exists; it loads cleanly with no
    fleet.yaml around; there are no `.beads` dirs yet to have wrong permissions) are green."""
    checks = host_provision.status()
    by_label = {c.label: c for c in checks}

    assert by_label.keys() == {
        "host identity",
        "config.yaml",
        "config loads cleanly",
        "HQ local store",
        "HQ remote wired",
        "registered in HQ roster",
        "git identity",
        ".beads permissions",
        "no zombie dolt server",
    }
    assert not by_label["host identity"].ok
    # bh-ijd4: the measured VM state — an empty global git config, so no commit here could be
    # attributed at all. Loud at the gate rather than discovered at the first refused commit.
    assert not by_label["git identity"].ok
    assert "user.name" in by_label["git identity"].detail
    assert by_label["config.yaml"].ok  # the fixture's own starter config.yaml
    assert by_label["config loads cleanly"].ok  # no fleet.yaml yet -> nothing to conflict with
    assert not by_label["HQ local store"].ok
    assert not by_label["HQ remote wired"].ok
    assert not by_label["registered in HQ roster"].ok
    assert by_label[".beads permissions"].ok  # vacuously true — no `.beads` dirs exist yet


# ---- provisioning idempotence w.r.t. the dolt server (bh-hqmcl) ------------------------------
#
# The orphan on beadhive-factory SURVIVED A DELIBERATE HOST WIPE AND REINSTALL — started
# 2026-08-05, still LISTENing on 127.0.0.1:3308 with its datadir unlinked underneath it — and
# re-provisioning silently adopted it, because every liveness answer bh had was a port answering.


def test_provisioning_refuses_to_call_a_host_usable_while_a_zombie_serves_it(monkeypatch):
    from beadhive import dolt_health

    monkeypatch.setattr(
        dolt_health,
        "zombies",
        lambda servers=None: [
            dolt_health.RunningServer(
                pid=8080,
                datadir="/home/bees/.beads/shared-server/dolt",
                datadir_exists=False,
                config_path="/home/bees/.beads/shared-server/dolt-server-config.yaml",
                role="shared",
            )
        ],
    )

    check = next(c for c in host_provision.status() if c.label == "no zombie dolt server")

    assert not check.ok
    assert "8080" in check.detail
    assert "NO LONGER EXISTS" in check.detail
    # …and it says WHY the port answering is not evidence, which is the whole trap.
    assert "healthy" in check.detail


def test_re_provisioning_over_a_SOUND_server_stays_green(monkeypatch):
    """The other half of "adopts or replaces rather than leaving an orphan": a live, sound
    server is adopted exactly as before. A check that fired on every healthy host would be
    switched off within a week, taking the zombie detection with it."""
    from beadhive import dolt_health

    monkeypatch.setattr(
        dolt_health,
        "running_servers",
        lambda: [dolt_health.RunningServer(1, "/live", True, "", "shared")],
    )

    check = next(c for c in host_provision.status() if c.label == "no zombie dolt server")

    assert check.ok
    assert "no server on a deleted datadir" in check.detail


def test_status_surfaces_a_config_conflict_by_name():
    host_provision._step_config_init(dry_run=False)
    config.hq_dir().mkdir(parents=True, exist_ok=True)
    config.fleet_path().write_text('schema_version: 1\ndelimiter: ":"\nmanaged_repos: []\n')
    # deliberately do NOT reconcile — this is what an interrupted / dry-run-only host looks like

    checks = host_provision.status()

    conflict = next(c for c in checks if c.label == "config loads cleanly")
    assert not conflict.ok
    assert "fleet-only" in conflict.detail


def test_verify_done_once_fully_provisioned(monkeypatch):
    _fully_wired_host(monkeypatch, role="viewer")

    result = host_provision._step_verify()

    assert result.status == "done", result.detail


# ---- step 8, bh-1atj: verify's false green + the skip chain ---------------------------


_NVHACK = (
    "  - provider: github\n"
    "    org: briancripe\n"
    "    repo: nvidia-hackathon\n"
    "    prefix: nvhack\n"
    "    kind: personal\n"
)


def _fully_wired_host(monkeypatch, *, role="executor", fleet_hives=""):
    """Everything `status()` checks, green — the beadhive-factory state at step 9, where every
    one of those checks passed on a host carrying zero hive clones.

    `fleet_hives` registers hives in FLEET config (where they belong), not the host config: a
    host config carrying `managed_repos` alongside a real fleet.yaml is the partition conflict
    `_reconcile_host_config_after_clone` exists to clear, and it would fail `verify` for an
    unrelated reason."""
    # This helper promises a fully green host, including the host-global Dolt inventory. Do
    # not let a real server from another xdist worker (or the developer's machine) leak into
    # that synthetic state; production status() and its zombie-specific tests stay real.
    monkeypatch.setattr(host_provision.dolt_health, "zombies", lambda servers=None: [])
    host_provision._step_config_init(dry_run=False)
    cfg = config.load()
    cfg["hq"] = {"remote": "acme/beadhive-hq"}
    config.save(cfg)

    def fake_clone(**kwargs):
        hq = config.hq_dir()
        (hq / ".beads").mkdir(parents=True, exist_ok=True)
        (hq / ".git").mkdir(parents=True, exist_ok=True)  # `_require_hq_dir` looks for this
        config.fleet_path().write_text(
            'schema_version: 1\ndelimiter: ":"\n'
            # bh-ijd4: the operator's name/email are FLEET truth and arrive WITH the clone —
            # which is the whole reason `git identity` cannot be folded into `config init`.
            "work:\n  identity:\n    name: Fleet Op\n    email: op@example.com\n"
            "managed_repos:" + (f"\n{fleet_hives}" if fleet_hives else " []\n")
        )

    monkeypatch.setattr(host_provision.hq, "clone", fake_clone)
    monkeypatch.setattr(
        host_provision,
        "run",
        lambda cmd, **k: (
            _Res(0, "git@github.com:acme/beadhive-hq.git\n") if "remote" in cmd else _Res(1)
        ),
    )
    host_provision._step_hq_clone(dry_run=False)
    # bh-ijd4: identity is part of "fully wired" now. The key is forced absent so the fixture
    # describes ONE host state rather than varying with whether the machine running the suite
    # happens to have an ~/.ssh key — signing is reported, not required, for usability.
    monkeypatch.setattr(host_provision.git_identity.host, "discover_signing_key", lambda: "")
    host_provision._step_git_identity(dry_run=False)
    host_provision._step_host_init(role=role, force=False, dry_run=False)
    host_provision._step_fix_permissions(dry_run=False)


def test_fully_wired_host_fixture_isolated_from_ambient_zombie_inventory(monkeypatch):
    ambient_calls = []

    def ambient_zombies(servers=None):
        ambient_calls.append(servers)
        return [
            host_provision.dolt_health.RunningServer(
                pid=9191,
                datadir="/tmp/unrelated-deleted-store",
                datadir_exists=False,
                config_path="/tmp/unrelated-dolt-server-config.yaml",
                role="shared",
            )
        ]

    monkeypatch.setattr(host_provision.dolt_health, "zombies", ambient_zombies)

    _fully_wired_host(monkeypatch, role="viewer")
    result = host_provision._step_verify()

    assert result.status == "done", result.detail
    assert ambient_calls == []


def test_verify_does_not_claim_usable_on_a_host_with_zero_hive_clones(world, monkeypatch):
    """VERBATIM from beadhive-factory, 2026-08-05:

        9. ✓ verify — host is fully provisioned and usable
        10. ✗ adopt — nvhack: [Errno 2] No such file or directory: ...

    Both statements four lines apart, in the same output. The verdict is now scoped to what
    `status()` actually checked."""
    _fully_wired_host(monkeypatch)

    result = host_provision._step_verify()

    assert result.status == "done", result.detail
    assert "fully provisioned and usable" not in result.detail
    assert "NO hive clones" in result.detail


def test_verify_claims_usable_once_the_host_carries_a_hive(world, monkeypatch):
    _fully_wired_host(monkeypatch, fleet_hives=_NVHACK)
    (registry.hive_dir(config.load()["managed_repos"][0]) / ".beads").mkdir(parents=True)
    host_provision._step_fix_permissions(dry_run=False)

    result = host_provision._step_verify()

    assert result.status == "done", result.detail
    assert "fully provisioned and usable" in result.detail


# ---- a `git workspace update` held for archive candidates (bh-8nla1l) ---------------------


def _held_update_result():
    """The real step's held result, over a workspace carrying one repo no provider lists."""
    return host_provision.StepResult(
        "git workspace update",
        "skipped",
        "NOT run: 1 repo(s) on disk are not in the provider list ...",
        reason=host_provision.ARCHIVE_HOLD,
    )


def test_the_held_step_carries_the_machine_readable_reason(world, monkeypatch):
    _enable_git_workspace_with_source(world)
    _git_repo(world.ws_root, "contrib/me/beads")
    monkeypatch.setattr(host_provision, "run", _fake_workspace_run([], []))

    result = host_provision._step_git_workspace_update(dry_run=False)

    assert result.reason == host_provision.ARCHIVE_HOLD
    assert host_provision.held_update([result]) is result
    allowed = host_provision._step_git_workspace_update(dry_run=True, allow_archive=True)
    assert host_provision.held_update([allowed]) is None


def test_verify_after_a_held_update_claims_neither_usable_nor_a_failure(world, monkeypatch):
    """The wiring is fine (no failure), but the repos the update would clone are missing: the
    verdict says so and names --allow-archive instead of claiming `usable`."""
    _fully_wired_host(monkeypatch, fleet_hives=_NVHACK)
    (registry.hive_dir(config.load()["managed_repos"][0]) / ".beads").mkdir(parents=True)
    host_provision._step_fix_permissions(dry_run=False)
    assert "fully provisioned and usable" in host_provision._step_verify().detail  # baseline

    result = host_provision._step_verify(prior=[_held_update_result()])

    assert result.status == "done", result.detail
    assert "fully provisioned and usable" not in result.detail
    assert "`usable` is not claimed" in result.detail
    assert "did NOT run (archive candidates" in result.detail
    assert "--allow-archive" in result.detail


def test_verify_after_a_held_update_on_a_host_with_no_clones_says_why(world, monkeypatch):
    """Without the note this read "carries NO hive clones (<root> is empty of them)", which is
    false on a workstation full of repos the provider list does not name."""
    _fully_wired_host(monkeypatch)

    result = host_provision._step_verify(prior=[_held_update_result()])

    assert result.status == "done", result.detail
    assert "is empty of them" not in result.detail
    assert "0 hive clone(s) present" in result.detail
    assert "--allow-archive" in result.detail


def test_a_failing_verify_after_a_held_update_still_names_it(monkeypatch):
    result = host_provision._step_verify(prior=[_held_update_result()])  # bare home: fails

    assert result.status == "failed"
    assert "host identity" in result.detail
    assert "--allow-archive" in result.detail


def test_provision_threads_a_held_update_into_bead_sync_and_verify(monkeypatch):
    _save_address()
    """End to end through :func:`provision`: the real bead sync and verify run after a held
    update and both say why the hives are missing."""
    held = _held_update_result()
    for func_name, plan_name in zip(_STEP_FUNCS, host_provision.PLAN, strict=True):
        if func_name in {"_step_bead_sync", "_step_verify"}:
            continue
        result = (
            held
            if plan_name == "git workspace update"
            else host_provision.StepResult(plan_name, "skipped")
        )
        monkeypatch.setattr(host_provision, func_name, lambda *_a, _r=result, **_k: _r)
    host_provision._step_config_init(dry_run=False)
    config.hq_dir().mkdir(parents=True, exist_ok=True)

    by_name = {r.name: r for r in host_provision.provision(role="viewer")}

    assert by_name["bead sync"].status == "skipped"
    assert "no hive clones present on disk yet" in by_name["bead sync"].detail
    assert host_provision.HELD_UPDATE_NOTE in by_name["bead sync"].detail
    assert host_provision.HELD_UPDATE_NOTE in by_name["verify"].detail


def test_cli_after_a_held_update_warns_instead_of_an_all_clear(monkeypatch):
    def fake_provision(**kwargs):
        return [
            _held_update_result(),
            host_provision.StepResult("verify", "done", "`usable` is not claimed"),
        ]

    monkeypatch.setattr(host_provision, "provision", fake_provision)

    result = runner.invoke(app, ["host", "provision", "--role", "viewer", "--auto"])

    assert result.exit_code == 0, result.output
    assert "host fully provisioned" not in result.output
    assert "provisioned EXCEPT `git workspace update`" in result.output
    assert "--allow-archive" in result.output


def test_a_skip_chain_cannot_end_with_a_host_taking_a_lease(world, monkeypatch):
    """The beadhive-factory sequence: no workspace*.toml anywhere, so `git workspace update`
    skips, `bead sync` then skips for want of clones, and `adopt` is requested anyway.

    The fail-closed guard in `_step_adopt` does not catch this — it tests `status == "failed"`
    and both of those were "skipped", which is the CORRECT status for each in isolation. That
    distinction stays intact (asserted below); what stops the lease is adopt's own precondition.
    """
    _fully_wired_host(monkeypatch, fleet_hives=_NVHACK)

    ws = host_provision._step_git_workspace_update(dry_run=False)
    sync = host_provision._step_bead_sync(dry_run=False)
    verify = host_provision._step_verify()
    adopt = host_provision._step_adopt(adopt=["nvhack"], dry_run=False, prior=[ws, sync, verify])

    assert ws.status == "skipped"  # the skip-vs-fail distinction is NOT collapsed
    assert sync.status == "skipped"
    assert adopt.status == "failed"
    assert "does not carry the hive" in adopt.detail  # a precondition, not an Errno 2
    assert "No such file or directory" not in adopt.detail


def test_the_fail_closed_guard_on_a_prior_FAILURE_is_unchanged(world):
    """Regression bound: skips are still not blanket-promoted to failures, and a real prior
    failure still adopts NOTHING."""
    prior = [host_provision.StepResult("bead sync", "failed", "boom")]

    result = host_provision._step_adopt(adopt=["nvhack"], dry_run=False, prior=prior)

    assert result.status == "skipped"
    assert "adopting NOTHING" in result.detail


# ---- orchestration: provision() -----------------------------------------------------


def _save_address(address="acme/our-hq"):
    cfg = config.load()
    cfg["hq"] = {"remote": address}
    config.save(cfg)


_STEP_FUNCS = (
    "_step_setup_check",
    "_step_config_init",
    # `git workspace update` runs AFTER `hq clone` (bh-28ha): the provider list arrives with HQ.
    "_step_hq_remote",
    "_step_hq_clone",
    "_step_git_identity",
    "_step_git_workspace_update",
    "_step_host_init",
    "_step_bead_sync",
    "_step_fix_permissions",
    "_step_harness_plugin",
    "_step_verify",
    "_step_hq_publish",
    "_step_adopt",
)


def test_provision_runs_every_step_in_plan_order(monkeypatch):
    _save_address()
    order = []
    for func_name, plan_name in zip(_STEP_FUNCS, host_provision.PLAN, strict=True):

        def fake_step(*_a, _name=plan_name, **_k):
            order.append(_name)
            return host_provision.StepResult(_name, "skipped")

        monkeypatch.setattr(host_provision, func_name, fake_step)

    results = host_provision.provision(role="viewer")

    assert order == list(host_provision.PLAN)
    assert [r.name for r in results] == list(host_provision.PLAN)


def test_provision_survives_one_step_raising(monkeypatch):
    _save_address()
    from beadhive import setup as setup_mod

    # Build a complete host using this file's existing local fakes. The orchestration run below
    # therefore exercises every real step wrapper without probing dependencies, cloning HQ,
    # updating the git workspace, syncing beads, or consulting the ambient Dolt inventory.
    monkeypatch.setattr(setup_mod, "is_setup_complete", lambda: True)
    _fully_wired_host(monkeypatch, role="viewer")

    def boom(**k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(host_provision, "_step_host_init", boom)

    results = host_provision.provision(role="viewer")

    by_name = {r.name: r for r in results}
    assert by_name["host init"].status == "failed"
    assert "kaboom" in by_name["host init"].detail
    assert by_name["verify"].status == "done"  # a later step ran and returned its exact verdict


# ---- CLI wiring --------------------------------------------------------------------


def test_cli_rejects_an_unknown_role():
    result = runner.invoke(app, ["host", "provision", "--role", "super-admin"])

    assert result.exit_code == 1
    assert "--role must be one of" in result.output


def test_cli_dry_run_prints_the_ordered_plan_and_exits_zero():
    _save_address()
    result = runner.invoke(app, ["host", "provision", "--role", "viewer", "--dry-run", "--auto"])

    assert result.exit_code == 0, result.output
    assert "DRY-RUN" in result.output
    for name in host_provision.PLAN:
        assert name in result.output
    assert not host.path().exists()  # zero mutation


def test_cli_dry_run_exits_one_when_a_step_failed_but_keeps_all_output(monkeypatch):
    """bh-vyklw: a failed bead-sync preflight must fail the dry run, not just print."""
    results = [
        host_provision.StepResult("config init", "would", "would write"),
        host_provision.StepResult("bead sync", "failed", "1/1 hive(s) unverifiable: acme/app"),
        host_provision.StepResult("verify", "would"),
    ]
    monkeypatch.setattr(host_provision, "provision", lambda **kwargs: results)

    result = runner.invoke(app, ["host", "provision", "--role", "viewer", "--dry-run", "--auto"])

    assert result.exit_code == 1
    for name in ("config init", "bead sync", "verify", "unverifiable", "no changes made"):
        assert name in result.output


def test_cli_dry_run_ignores_a_failed_verify_on_an_unprovisioned_host(monkeypatch):
    results = [host_provision.StepResult("verify", "failed", "host identity: missing")]
    monkeypatch.setattr(host_provision, "provision", lambda **kwargs: results)

    result = runner.invoke(app, ["host", "provision", "--role", "viewer", "--dry-run", "--auto"])

    assert result.exit_code == 0, result.output


def test_cli_dry_run_exits_zero_when_no_step_failed(monkeypatch):
    results = [host_provision.StepResult("bead sync", "would", "would sync 1 hive(s): app")]
    monkeypatch.setattr(host_provision, "provision", lambda **kwargs: results)

    result = runner.invoke(app, ["host", "provision", "--role", "viewer", "--dry-run", "--auto"])

    assert result.exit_code == 0, result.output


def test_cli_passes_allow_archive_through_and_defaults_it_off(monkeypatch):
    seen = []

    def fake_provision(**kwargs):
        seen.append(kwargs["allow_archive"])
        return [host_provision.StepResult("verify", "done")]

    monkeypatch.setattr(host_provision, "provision", fake_provision)

    for argv, expected in ((["--auto"], False), (["--auto", "--allow-archive"], True)):
        result = runner.invoke(app, ["host", "provision", "--role", "viewer", *argv])
        assert result.exit_code == 0, result.output
        assert seen.pop() is expected


def test_push_help_says_it_adds_a_step_and_names_the_standalone_verb():
    """bh-8nla1l: the old help ("publish only this host's manifest to HQ") read as a narrow
    mode; --push adds the final publish step and every other step still runs."""
    import inspect

    from beadhive import host_cli

    params = inspect.signature(host_cli.provision_cmd).parameters
    text = params["push"].default.help
    assert "only this host" not in text
    assert "every other step still runs" in text
    assert "bh hq publish-registration" in text
    assert "--allow-archive" in params["allow_archive"].default.param_decls


def test_provision_threads_allow_archive_into_the_workspace_step(monkeypatch):
    _save_address()
    seen = {}
    for func_name, plan_name in zip(_STEP_FUNCS, host_provision.PLAN, strict=True):

        def fake_step(*_a, _name=plan_name, **k):
            if _name == "git workspace update":
                seen.update(k)
            return host_provision.StepResult(_name, "skipped")

        monkeypatch.setattr(host_provision, func_name, fake_step)

    host_provision.provision(role="viewer")
    assert seen["allow_archive"] is False
    host_provision.provision(role="viewer", allow_archive=True)
    assert seen["allow_archive"] is True


def test_cli_exits_nonzero_when_a_step_fails(monkeypatch):
    def fake_provision(**kwargs):
        return [host_provision.StepResult("config init", "failed", "boom")]

    monkeypatch.setattr(host_provision, "provision", fake_provision)

    result = runner.invoke(app, ["host", "provision", "--role", "viewer", "--auto"])

    assert result.exit_code == 1
    assert "incomplete" in result.output


def test_cli_exits_zero_when_every_step_succeeds(monkeypatch):
    def fake_provision(**kwargs):
        return [host_provision.StepResult(n, "done") for n in host_provision.PLAN]

    monkeypatch.setattr(host_provision, "provision", fake_provision)

    result = runner.invoke(app, ["host", "provision", "--role", "viewer", "--auto"])

    assert result.exit_code == 0, result.output
    assert "fully provisioned" in result.output


# ---- bh-1kzc: the setup gate must not block provision or any zero-mutation preview ---------


def test_setup_gate_exempts_the_verb_that_performs_the_setup_check(monkeypatch):
    """`host provision` runs `bh setup check` as PLAN[0], so gating it behind that check is a
    deadlock: the verb that performs the check could never run on the fresh host that needs it."""
    from beadhive import cli

    assert "provision" in cli._SETUP_GATE_ALLOW_VERBS["host"]
    # Scoped to the verb, not the group — every other `host` verb stays gated.
    assert "host" not in cli._SETUP_GATE_ALLOW


def test_dry_run_is_informational_and_never_gated(monkeypatch):
    """A preview that mutates nothing is the safest thing a new operator can run, and was the
    first thing they were refused (bh-1kzc). Before the fix the only route to it was
    BH_SKIP_SETUP_CHECK=1 — a bypass the error message itself labels debug-only."""
    from beadhive import cli

    class _Ctx:
        resilient_parsing = False

    monkeypatch.setattr(cli.sys, "argv", ["bh", "host", "provision", "--role", "viewer"])
    assert cli._is_help_or_completion_invocation(_Ctx()) is False

    monkeypatch.setattr(
        cli.sys, "argv", ["bh", "host", "provision", "--role", "viewer", "--dry-run"]
    )
    assert cli._is_help_or_completion_invocation(_Ctx()) is True


def test_setup_check_step_skips_a_passing_cache_without_probing(monkeypatch):
    """The already-provisioned case must not re-probe: this step exists for the fresh host."""
    from beadhive import setup as setup_mod

    probed: list[int] = []
    monkeypatch.setattr(setup_mod, "is_setup_complete", lambda: True)
    monkeypatch.setattr(setup_mod, "run_check", lambda: probed.append(1))
    result = host_provision._step_setup_check(dry_run=False)
    assert result.status == "skipped"
    assert probed == [], "must not probe when the cache already passes"


def test_setup_check_step_reports_failure_rather_than_aborting(monkeypatch):
    """`run_check` exits non-zero on a missing dep. That exit must become a failed STEP, so the
    later steps — especially the verifying gate — still report honestly."""
    from beadhive import setup as setup_mod

    def _exiting_check():
        raise SystemExit(1)

    monkeypatch.setattr(setup_mod, "is_setup_complete", lambda: False)
    monkeypatch.setattr(setup_mod, "run_check", _exiting_check)
    result = host_provision._step_setup_check(dry_run=False)
    assert result.status == "failed"


# ---- bh-q160.2: adopt runs LAST, and only on a clean run -----------------------------------


def test_adopt_is_the_final_step():
    """Adoption follows verified registration publication, so a failed publication cannot
    take a primary lease. Both fleet-visible steps follow verification."""
    assert host_provision.PLAN[-1] == "adopt"
    assert host_provision.PLAN[-2] == "hq publish"
    assert host_provision.PLAN[-3] == "verify"


def test_adopt_does_nothing_when_the_answers_file_asks_for_nothing():
    result = host_provision._step_adopt(adopt=[], dry_run=False, prior=[])
    assert result.status == "skipped"


def test_a_failure_anywhere_earlier_leaves_zero_leases_adopted(monkeypatch):
    """A half-provisioned host that grabbed primary is worse than one that failed cleanly: the
    lease is fleet-visible, and other hosts would defer to a host that does not work."""
    monkeypatch.setattr(
        host_provision.host_cli,
        "adopt_one",
        lambda *a, **k: pytest.fail("must not adopt after an earlier failure"),
    )
    prior = [host_provision.StepResult("verify", "failed", "not usable")]
    result = host_provision._step_adopt(adopt=["bh"], dry_run=False, prior=prior)
    assert result.status == "skipped"
    assert "verify" in result.detail


def test_adopt_dry_run_names_the_hives_without_touching_them(monkeypatch):
    monkeypatch.setattr(
        host_provision.host_cli,
        "adopt_one",
        lambda *a, **k: pytest.fail("dry-run must not adopt"),
    )
    result = host_provision._step_adopt(adopt=["bh", "other"], dry_run=True, prior=[])
    assert result.status == "would"
    assert "bh" in result.detail and "other" in result.detail


def test_a_refused_hive_reports_the_ones_already_adopted(monkeypatch):
    """host_adopt.adopt is itself two-phase per hive, so each adoption either happened
    completely or not at all — but the operator still needs to know where it stopped."""
    done = []

    def _adopt(prefix, **_k):
        if prefix == "second":
            raise RuntimeError("lease held elsewhere")
        done.append(prefix)

    monkeypatch.setattr(host_provision.host_cli, "adopt_one", _adopt)
    result = host_provision._step_adopt(adopt=["first", "second"], dry_run=False, prior=[])
    assert result.status == "failed"
    assert "first" in result.detail and "lease held elsewhere" in result.detail


# ---- bh-22z70: a gitignored .beads is not an unpublished store ----------------
#
# `.beads/` is gitignored by default — bd ships that `.gitignore` itself — so a fresh clone of
# a well-published hive has NO `.beads` at all. _store_state used to read that absence as
# "the origin never published one", so provisioning skipped the bootstrap and the new host was
# left with no store and `bd` saying "no beads database found", with no signal that a working
# verb was never attempted. Measured on github/briancripe/nvidia-hackathon: no tracked .beads,
# origin carries refs/dolt/data, and `bd bootstrap` hydrated it in one command.


def _clone_without_beads(tmp_path, name="fresh"):
    """A hive clone as git actually delivers one when .beads/ is gitignored: no .beads dir."""
    d = tmp_path / name
    d.mkdir(parents=True)
    return d


def _origin(monkeypatch, returncode=0, stdout="", stderr=""):
    calls: list[tuple] = []

    def fake_run(args, **kwargs):
        calls.append(tuple(args))
        return _Res(returncode, stdout, stderr)

    monkeypatch.setattr(host_provision, "run", fake_run)
    return calls


def test_a_clone_with_no_beads_is_BOOTSTRAPPABLE_when_the_origin_publishes_one(
    tmp_path, monkeypatch
):
    """The nvhack case, and the whole bug: absent locally, present on the origin."""
    _origin(monkeypatch, stdout="abc123\trefs/dolt/data\n")
    assert host_provision._store_state(_clone_without_beads(tmp_path)) == (
        host_provision.STORE_UNBOOTSTRAPPED
    )


def test_a_clone_with_no_beads_is_UNPUBLISHED_when_the_origin_has_nothing(tmp_path, monkeypatch):
    """The fix must not make every hive look bootstrappable — a genuinely unpublished hive
    still has to classify as such, or provisioning would attempt a bootstrap that cannot work."""
    _origin(monkeypatch)
    assert host_provision._store_state(_clone_without_beads(tmp_path)) == (
        host_provision.STORE_UNPUBLISHED
    )


def test_the_origin_is_not_consulted_when_a_local_store_already_answers(tmp_path, monkeypatch):
    """One `git ls-remote`, and only on the branch that would otherwise be wrong. A hive whose
    local store OPENS must not pay a network round trip per provisioning run."""
    monkeypatch.setattr(
        host_provision, "run", lambda *_a, **_k: pytest.fail("origin consulted despite a store")
    )
    _fake_engine(monkeypatch)
    d = _clone_without_beads(tmp_path, "has-beads")
    (d / ".beads").mkdir()
    (d / ".beads" / "metadata.json").write_text('{"dolt_mode": "embedded"}')
    (d / ".beads" / "embeddeddolt" / "has-beads" / ".dolt").mkdir(parents=True)

    assert host_provision._store_state(d) == host_provision.STORE_READY


def test_an_unreachable_origin_is_neither_published_nor_unpublished(tmp_path):
    """A clone with no origin at all (git errors) is UNREACHABLE (bh-oj5bw): never a store we
    would bootstrap, and never "unpublished", which would send the operator to publish a store
    that may well exist."""
    probe = host_provision._classify_store(_clone_without_beads(tmp_path, "no-origin"))
    assert probe.state == host_provision.STORE_UNREACHABLE
    assert "ls-remote" in probe.detail


@pytest.mark.parametrize("via_answers", [False, True])
def test_cli_forwards_opt_in_publication(monkeypatch, tmp_path, via_answers):
    calls = []

    def fake_provision(**kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(host_provision, "provision", fake_provision)
    args = ["host", "provision", "--auto"]
    if via_answers:
        answers = tmp_path / "answers.yaml"
        answers.write_text("role: viewer\nhq.push: true\n")
        args += ["--answers", str(answers)]
    else:
        args += ["--role", "viewer", "--push"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert calls[0]["push"] is True


# ---- bh-oj5bw: directory presence is not database usability ---------------------------------
#
# Measured on beadhive-factory, 2026-08-28: three shared-server hives carried a non-empty
# `.beads` AND an on-disk `store_locator.database_dir`, so `_store_state` called them ready. The
# dry run said only "would sync"; the live run handed them to federation sync, which failed with
# bd's "Run bd bootstrap to recover from the remote or confirm what bootstrap will do with
# --dry-run". The server could not open the named databases. Every probe below is mocked.

#: (org, repo, prefix) of the three measured bootstrap-required hives.
_MEASURED = (
    ("agentguides", "infra", "ag-infra"),
    ("agentguides", "runtime", "ag-run"),
    ("briancripe", "agentic-git-flow", "agf"),
)

#: bd's own open failure for a server database it cannot find (storage/dolt/errors.go).
_NOT_FOUND = (
    'Error: database "{db}" not found on Dolt server at 127.0.0.1:3308\n\n'
    "Tip: sync.remote is configured (git+ssh://git@github.com/{org}/{repo}.git).\n"
    "Run bd bootstrap to recover from the remote or confirm what bootstrap will do with --dry-run."
)


#: bd 1.3.4's own open failure for a server-mode hive whose Dolt server is not running, with
#: auto-start off — captured verbatim from a real stopped server (127.0.0.1:39417).
_SERVER_DOWN = (
    "Warning: /x/.beads has permissions 0775 (recommended: 0700). Run: chmod 700 /x/.beads\n"
    "Error: failed to open database: Dolt server unreachable at 127.0.0.1:39417: dial tcp "
    "127.0.0.1:39417: connect: connection refused\n\n"
    "Dolt server auto-start is disabled (dolt.auto-start: false).\n"
    "Start the server manually:\n  bd dolt start\n"
)
#: ... and `bd bootstrap --dry-run --json` against the same stopped server (exit 1, no plan).
_PLAN_SERVER_DOWN = (
    "Error: failed to reconcile shared-server metadata: dial tcp 127.0.0.1:39417: connect: "
    "connection refused\n"
)


class _ServerEngine:
    """A shared-server engine. Hives in ``missing`` fail to open with ``error`` (bd's
    bootstrap-required diagnostic by default) until bootstrapped. Every call lands in ``events``
    so tests can check order, and every probe's ``(kind, env, forward)`` lands in ``envs`` so
    tests can check what a dry run allowed bd to do.

    ``stopped`` models a server that is not running: every open fails with bd's server-down
    error unless bd was allowed to auto-start it (``env`` is None — the live probe), which then
    brings it up for good."""

    def __init__(
        self, events: list, *, missing=(), error=None, plan=None, bootstrap_rc=0, stopped=False
    ):
        self.events = events
        self.envs: list[tuple[str, dict | None, bool | None]] = []
        self.missing = {str(d) for d in missing}
        self.error = error
        self.plan = _SYNC_PLAN if plan is None else plan
        self.bootstrap_rc = bootstrap_rc
        self.stopped = stopped

    def _autostart(self, env) -> bool:
        if self.stopped and (env is None or env.get("BEADS_DOLT_AUTO_START") != "0"):
            self.stopped = False
            self.events.append(("server-start", ""))
        return not self.stopped

    def invoke(self, args, *, cwd, env, forward=None, **_kw):
        assert args == ["list", "--json", "--limit", "1", "--readonly"]
        self.envs.append(("open", env, forward))
        self.events.append(("open", Path(cwd).name))
        if not self._autostart(env):
            return _Res(1, "", _SERVER_DOWN)
        if str(cwd) in self.missing:
            if isinstance(self.error, Exception):
                raise self.error
            meta = json.loads((Path(cwd) / ".beads" / "metadata.json").read_text())
            default = _NOT_FOUND.format(db=meta["dolt_database"], org="o", repo=Path(cwd).name)
            return _Res(*(self.error or (1, "", default)))
        return _Res(0, "[]")

    def bootstrap_plan(self, cwd, *, env, timeout):
        assert timeout == host_provision.BOOTSTRAP_PLAN_TIMEOUT
        self.envs.append(("plan", env, None))
        self.events.append(("plan", Path(cwd).name))
        if not self._autostart(env):
            return _Res(1, "", _PLAN_SERVER_DOWN)
        plan = self.plan(cwd) if callable(self.plan) else self.plan
        return _Res(0, plan if isinstance(plan, str) else json.dumps(plan))

    def bootstrap(self, cwd, *, env=None):
        self.events.append(("bootstrap", Path(cwd).name))
        if self.bootstrap_rc == 0:
            self.missing.discard(str(cwd))
        return _Res(self.bootstrap_rc, "", "dial tcp: connection refused")


def _server_hive(world, monkeypatch, *, org, repo, prefix, mode="server", db_present=True):
    """A registered, cloned hive bound to the shared server, whose database directory is on
    disk — exactly the residue the old classifier read as proof of a usable database."""
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(world.tmp / "shared-server"))
    config.hq_dir().mkdir(parents=True, exist_ok=True)
    cfg = config.load()
    entry = {"provider": "github", "org": org, "repo": repo, "prefix": prefix, "kind": "personal"}
    cfg.setdefault("managed_repos", []).append(entry)
    config.save(cfg)
    hive_dir = registry.hive_dir(entry)
    beads = hive_dir / ".beads"
    beads.mkdir(parents=True, exist_ok=True)
    database = prefix.replace("-", "_")
    (beads / "metadata.json").write_text(json.dumps({"dolt_mode": mode, "dolt_database": database}))
    if db_present:
        database_dir = host_provision.store_locator.database_dir(hive_dir)
        (database_dir / ".dolt").mkdir(parents=True, exist_ok=True)
    return hive_dir


def _measured(world, monkeypatch):
    return [
        _server_hive(world, monkeypatch, org=org, repo=repo, prefix=prefix)
        for org, repo, prefix in _MEASURED
    ]


def _tree(*roots: Path) -> list[str]:
    return sorted(str(p) for root in roots for p in root.rglob("*"))


def _record_sync(monkeypatch, events):
    """Live syncs land as ``("sync", prefix)``; the dry run's read-only peer status pass
    (bh-vyklw) as ``("status", prefixes)``."""

    def hive_sync(*, hive_id=None, hive_ids=None, dry_run=False, **_k):
        events.append(("status", tuple(hive_ids)) if dry_run else ("sync", hive_id))
        return []

    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", hive_sync)


def test_the_three_measured_hives_are_bootstrap_required_not_ready(world, monkeypatch):
    dirs = _measured(world, monkeypatch)
    events: list = []
    monkeypatch.setattr(
        host_provision.engine,
        "get_engine",
        lambda _cfg=None: _ServerEngine(events, missing=dirs),
    )

    for hive_dir in dirs:
        assert (host_provision.store_locator.database_dir(hive_dir) / ".dolt").is_dir()
        probe = host_provision._classify_store(hive_dir)
        assert probe.state == host_provision.STORE_UNBOOTSTRAPPED, probe
        assert "will clone from origin" in probe.detail  # bd's own plan, not a guess


def test_dry_run_says_would_bootstrap_per_hive_and_mutates_nothing(world, monkeypatch):
    dirs = _measured(world, monkeypatch)
    events: list = []
    eng = _ServerEngine(events, missing=dirs)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    monkeypatch.setattr(
        host_provision.hive_sync, "hive_sync", lambda **_k: pytest.fail("dry run must not sync")
    )
    shared = host_provision.store_locator.server_store_dir()
    before = _tree(shared, *dirs)

    result = host_provision._step_bead_sync(dry_run=True)

    assert result.status == "would", result.detail
    assert "would bootstrap first" in result.detail
    for _org, _repo, prefix in _MEASURED:
        assert f"would-bootstrap {prefix}:" in result.detail
    assert [e for e in events if e[0] == "bootstrap"] == []
    assert {e[0] for e in events} == {"open", "plan"}  # read-only probes only
    # Every probe forbade a server start and the engine's re-pointing forward path.
    assert all(env["BEADS_DOLT_AUTO_START"] == "0" for _k, env, _f in eng.envs)
    assert {forward for kind, _e, forward in eng.envs if kind == "open"} == {False}
    # Nothing under the shared-server root or the clones changed. (A real bd read also drops its
    # gitignored gate locks; this mocked engine writes nothing, so that is not asserted here.)
    assert _tree(shared, *dirs) == before


def test_live_run_bootstraps_each_recoverable_store_once_then_syncs(world, monkeypatch):
    dirs = _measured(world, monkeypatch)
    events: list = []
    eng = _ServerEngine(events, missing=dirs)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _record_sync(monkeypatch, events)

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "done", result.detail
    assert "bootstrapped 3" in result.detail
    # Live probes run with bd's ordinary environment and forward path (auto-start allowed).
    assert {(env, forward) for _k, env, forward in eng.envs} == {(None, None)}
    bootstraps = [name for kind, name in events if kind == "bootstrap"]
    assert sorted(bootstraps) == sorted(d.name for d in dirs)  # each exactly once
    for hive_dir, (_o, _r, prefix) in zip(dirs, _MEASURED, strict=True):
        assert events.index(("bootstrap", hive_dir.name)) < events.index(("sync", prefix))

    # Idempotent: the re-run finds every store ready, bootstraps nothing, and only syncs.
    events.clear()
    again = host_provision._step_bead_sync(dry_run=False)
    assert again.status == "done", again.detail
    assert [e for e in events if e[0] in ("bootstrap", "plan")] == []
    assert sorted(name for kind, name in events if kind == "sync") == sorted(
        p for *_x, p in _MEASURED
    )


@pytest.mark.parametrize("mode", ["server", "embedded"])
def test_a_genuinely_ready_store_is_never_bootstrapped(world, monkeypatch, mode):
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app", mode=mode)
    events: list = []
    monkeypatch.setattr(
        host_provision.engine, "get_engine", lambda _cfg=None: _ServerEngine(events)
    )
    _record_sync(monkeypatch, events)

    assert host_provision._store_state(hive_dir) == host_provision.STORE_READY
    assert host_provision._step_bead_sync(dry_run=False).status == "done"
    assert ("bootstrap", hive_dir.name) not in events
    assert ("sync", "app") in events


def test_server_mode_asks_the_engine_even_when_no_database_dir_is_on_disk(world, monkeypatch):
    """The server may serve another datadir (or another host): the filesystem proves neither
    presence nor absence, so a store that opens is ready whatever the local directory says."""
    hive_dir = _server_hive(
        world, monkeypatch, org="acme", repo="app", prefix="app", db_present=False
    )
    events: list = []
    monkeypatch.setattr(
        host_provision.engine, "get_engine", lambda _cfg=None: _ServerEngine(events)
    )

    assert host_provision._store_state(hive_dir) == host_provision.STORE_READY
    assert events == [("open", hive_dir.name)]


def test_an_embedded_store_that_will_not_open_is_never_bootstrapped_over(world, monkeypatch):
    """Mode difference: an existing EMBEDDED database lives inside the clone, so bootstrap is
    never the remedy for one that will not open — even when bd's text names bootstrap."""
    hive_dir = _server_hive(
        world, monkeypatch, org="acme", repo="app", prefix="app", mode="embedded"
    )
    events: list = []
    eng = _ServerEngine(events, missing=[hive_dir], error=(1, "", "no beads database found"))
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _record_sync(monkeypatch, events)

    probe = host_provision._classify_store(hive_dir)
    assert probe.state == host_provision.STORE_UNOPENABLE
    assert "embedded database cannot be opened" in probe.detail
    result = host_provision._step_bead_sync(dry_run=False)
    assert result.status == "failed"
    assert "blocked: app unopenable" in result.detail
    assert [e for e in events if e[0] in ("plan", "bootstrap", "sync")] == []


def test_an_embedded_hive_with_no_database_follows_bds_bootstrap_plan(world, monkeypatch):
    hive_dir = _server_hive(
        world, monkeypatch, org="acme", repo="app", prefix="app", mode="embedded", db_present=False
    )
    events: list = []
    monkeypatch.setattr(
        host_provision.engine, "get_engine", lambda _cfg=None: _ServerEngine(events)
    )

    assert host_provision._store_state(hive_dir) == host_provision.STORE_UNBOOTSTRAPPED
    assert events == [("plan", hive_dir.name)]  # the filesystem proved absence; no open probe


def test_a_server_open_failure_bd_does_not_tie_to_bootstrap_is_unopenable(world, monkeypatch):
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    events: list = []
    denied = (1, "", "Error 1045 (28000): Access denied for user 'beads'@'localhost'")
    eng = _ServerEngine(events, missing=[hive_dir], error=denied)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)

    probe = host_provision._classify_store(hive_dir)
    assert probe.state == host_provision.STORE_UNOPENABLE
    assert "Access denied" in probe.detail
    assert ("plan", hive_dir.name) not in events


# ---- bh-oj5bw round 2: a stopped Dolt server is not an unopenable database -------------------


def test_a_stopped_server_is_server_down_in_a_dry_run_with_the_start_advice(world, monkeypatch):
    """bd's real "Dolt server unreachable … auto-start is disabled … bd dolt start": the remedy
    is starting the server, so it is neither unopenable nor bootstrap-required, and the dry run
    (which never starts one) says exactly that."""
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    events: list = []
    eng = _ServerEngine(events, stopped=True)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _record_sync(monkeypatch, events)

    probe = host_provision._classify_store(hive_dir)

    assert probe.state == host_provision.STORE_SERVER_DOWN, probe
    assert "a dry run never starts one" in probe.detail
    assert f"`bd dolt start` in {hive_dir}" in probe.detail
    assert "Dolt server unreachable at 127.0.0.1:39417" in probe.detail  # bd's own evidence
    assert "permissions" not in probe.detail  # bd's advisory nag is not the failure
    dry = host_provision._step_bead_sync(dry_run=True)
    assert dry.status == "failed"
    assert "blocked: app server-down:" in dry.detail
    assert [e for e in events if e[0] in ("server-start", "plan", "bootstrap", "sync")] == []


def test_a_live_run_lets_bd_auto_start_a_stopped_server_and_proceeds(world, monkeypatch):
    """A fresh host's stopped server must not block the LIVE run: the live probe lets bd
    auto-start it (as the bootstrap and sync that follow would), then classifies normally."""
    _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    events: list = []
    eng = _ServerEngine(events, stopped=True)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _record_sync(monkeypatch, events)

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "done", result.detail
    assert events == [("open", "app"), ("server-start", ""), ("sync", "app")]


def test_a_live_run_whose_server_will_not_start_is_server_down_not_unopenable(world, monkeypatch):
    """dolt.auto-start off (or a failed start): the live run names the stopped server too."""
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    events: list = []
    eng = _ServerEngine(events, missing=[hive_dir], error=(1, "", _SERVER_DOWN))
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _record_sync(monkeypatch, events)

    probe = host_provision._classify_store(hive_dir, live=True)
    assert probe.state == host_provision.STORE_SERVER_DOWN
    assert "bd did not start it" in probe.detail
    live = host_provision._step_bead_sync(dry_run=False)
    assert live.status == "failed"
    assert "blocked: app server-down:" in live.detail
    assert [e for e in events if e[0] in ("plan", "bootstrap", "sync")] == []


def test_a_bootstrap_plan_against_a_stopped_server_is_server_down(world, monkeypatch):
    """An unbound hive goes straight to bd's plan; bd's plan against a stopped server exits 1
    with "connect: connection refused" and no JSON — the same server-down, not indeterminate."""
    hive_dir = _server_hive(
        world, monkeypatch, org="acme", repo="app", prefix="app", db_present=False
    )
    (hive_dir / ".beads" / "metadata.json").unlink()
    (hive_dir / ".beads" / "config.yaml").write_text("x: 1\n")
    eng = _ServerEngine([], stopped=True)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)

    probe = host_provision._classify_store(hive_dir)

    assert probe.state == host_provision.STORE_SERVER_DOWN, probe
    assert "failed to reconcile shared-server metadata" in probe.detail


def test_a_failed_bootstrap_plan_surfaces_bds_own_error_as_indeterminate(world, monkeypatch):
    """A non-zero plan that is not server-down is indeterminate with bd's text in the detail,
    not a JSON-parse complaint."""
    hive_dir = _server_hive(
        world, monkeypatch, org="acme", repo="app", prefix="app", db_present=False
    )
    (hive_dir / ".beads" / "metadata.json").unlink()
    (hive_dir / ".beads" / "config.yaml").write_text("x: 1\n")
    eng = _ServerEngine([])
    eng.bootstrap_plan = lambda cwd, *, env, timeout: _Res(
        1, "", "Error: permission denied reading .beads/dolt\n"
    )
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)

    probe = host_provision._classify_store(hive_dir)

    assert probe.state == host_provision.STORE_INDETERMINATE, probe
    assert "Error: permission denied reading .beads/dolt" in probe.detail
    assert "Expecting value" not in probe.detail


class _Marker:
    state = "forwarding"


def _forwarded_checkout(monkeypatch, *, refused=False):
    """A forwarded checkout whose CACHED marker is read; re-pointing it is a test failure."""
    monkeypatch.setattr(host_provision.hive_forward, "read_marker", lambda _d: _Marker())
    monkeypatch.setattr(host_provision.write_policy, "ignores_forwarding", lambda _d: False)
    monkeypatch.setattr(
        host_provision.hive_forward,
        "ensure_current",
        lambda *_a, **_k: pytest.fail("a dry run must not re-point the forward marker"),
    )

    def bd_env(_hive_dir, base=None):
        if refused:
            raise host_provision.hive_forward.ForwardRefused("app: forwarding refused (stale)")
        return {**base, "BEADS_DOLT_SERVER_HOST": "primary.example"}

    monkeypatch.setattr(host_provision.hive_forward, "bd_env", bd_env)


def test_a_dry_run_probes_a_forwarded_checkout_from_its_cached_marker(world, monkeypatch):
    """`ensure_current` may preflight a moved placement and REWRITE the marker, so the dry run
    never takes the engine's forward path: it layers the cached marker read-only instead."""
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    _forwarded_checkout(monkeypatch)
    eng = _ServerEngine([])
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)

    assert host_provision._classify_store(hive_dir).state == host_provision.STORE_READY
    [(kind, env, forward)] = eng.envs
    assert (kind, forward) == ("open", False)
    assert env["BEADS_DOLT_SERVER_HOST"] == "primary.example"
    assert env["BEADS_DOLT_AUTO_START"] == "0"


def test_a_dry_run_reports_a_refused_forward_marker_without_running_bd(world, monkeypatch):
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    _forwarded_checkout(monkeypatch, refused=True)
    eng = _ServerEngine([])
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)

    probe = host_provision._classify_store(hive_dir)

    assert probe.state == host_provision.STORE_INDETERMINATE
    assert "forwarding refused" in probe.detail
    assert eng.envs == []


def test_a_live_probe_keeps_the_engines_forward_path(world, monkeypatch):
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    _forwarded_checkout(monkeypatch)
    eng = _ServerEngine([])
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)

    assert host_provision._classify_store(hive_dir, live=True).state == host_provision.STORE_READY
    assert eng.envs == [("open", None, None)]


_BLOCKED_REMOTE = {
    "action": "none",
    "reason": 'could not verify refs/dolt/data on sync.remote "git+ssh://x": exit 128',
    "blocked": True,
    "blocked_remote": "git+ssh://x",
    "has_existing": False,
}


@pytest.mark.parametrize(
    ("plan", "origin_rc", "state", "evidence"),
    [
        (_SYNC_PLAN, 0, host_provision.STORE_UNBOOTSTRAPPED, "will clone from origin"),
        (
            {"action": "restore", "reason": "Backup files found — will restore from b"},
            0,
            host_provision.STORE_UNBOOTSTRAPPED,
            "will restore",
        ),
        (_BLOCKED_REMOTE, 0, host_provision.STORE_UNREACHABLE, "could not verify"),
        (
            {"action": "none", "reason": "Could not verify existing server database ag: EOF"},
            0,
            host_provision.STORE_UNOPENABLE,
            "Could not verify existing server database",
        ),
        (
            {"action": "none", "reason": "Database x already exists", "has_existing": True},
            0,
            host_provision.STORE_UNOPENABLE,
            "bootstrap cannot fix this",
        ),
        (
            {"action": "init", "reason": "fresh", "sync_remote": "git+ssh://x"},
            0,
            host_provision.STORE_UNPUBLISHED,
            "no Dolt data yet",
        ),
        ({"action": "init", "reason": "fresh"}, 0, host_provision.STORE_UNPUBLISHED, "origin"),
        ({"action": "init", "reason": "fresh"}, 128, host_provision.STORE_UNREACHABLE, "origin"),
        ("not json", 0, host_provision.STORE_INDETERMINATE, "gave no plan"),
        ({"action": "teleport"}, 0, host_provision.STORE_INDETERMINATE, "unrecognised"),
    ],
)
def test_bootstrap_plan_outcomes_stay_distinct(
    world, monkeypatch, plan, origin_rc, state, evidence
):
    """Unpublished, unreachable, unopenable and indeterminate each keep their own state and an
    actionable line; only a plan that hydrates a database is called recoverable."""
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    events: list = []
    eng = _ServerEngine(events, missing=[hive_dir], plan=plan)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _origin(monkeypatch, returncode=origin_rc, stderr="fatal: unreachable")

    probe = host_provision._classify_store(hive_dir)

    assert probe.state == state, probe
    assert evidence in probe.detail


def test_init_plan_despite_a_published_origin_is_indeterminate(world, monkeypatch):
    """bd would mint an EMPTY store while the origin says one is published — never bootstrap."""
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    eng = _ServerEngine([], missing=[hive_dir], plan={"action": "init", "reason": "fresh"})
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _origin(monkeypatch, stdout="abc\trefs/dolt/data\n")

    assert host_provision._store_state(hive_dir) == host_provision.STORE_INDETERMINATE


@pytest.mark.parametrize(
    "error", [(124, "", "bd list timed out after 15s"), OSError("bd: not found")]
)
def test_an_open_probe_that_gives_no_answer_is_indeterminate(world, monkeypatch, error):
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    eng = _ServerEngine([], missing=[hive_dir], error=error)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)

    probe = host_provision._classify_store(hive_dir)
    assert probe.state == host_provision.STORE_INDETERMINATE
    assert "re-run" in probe.detail


def test_a_blocked_hive_is_named_and_never_synced_while_the_rest_proceed(world, monkeypatch):
    """The boundary with peer preflight: classification hands `hive_sync` only stores it called
    ready (or verified after bootstrap); a blocked hive never reaches it, in either mode."""
    blocked = _server_hive(world, monkeypatch, org="acme", repo="down", prefix="down")
    _server_hive(world, monkeypatch, org="acme", repo="up", prefix="up")
    events: list = []
    eng = _ServerEngine(events, missing=[blocked], plan=_BLOCKED_REMOTE)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _record_sync(monkeypatch, events)

    dry = host_provision._step_bead_sync(dry_run=True)
    assert dry.status == "failed"
    assert "blocked: down unreachable: bootstrap blocked: could not verify" in dry.detail
    assert [e for e in events if e[0] in ("sync", "bootstrap")] == []
    # The dry run's peer preflight (bh-vyklw) asks only about the hive classification READY.
    assert [e for e in events if e[0] == "status"] == [("status", ("up",))]

    live = host_provision._step_bead_sync(dry_run=False)
    assert live.status == "failed"
    assert "1 hive(s) up to date: up; 1 hive(s) blocked" in live.detail
    assert [e for e in events if e[0] in ("sync", "bootstrap")] == [("sync", "up")]


def test_a_failed_peer_preflight_keeps_the_would_bootstrap_lines(world, monkeypatch):
    """A ready hive whose peer status is unverifiable fails the preview (bh-vyklw); a store the
    live run would recover is still named per hive (bh-oj5bw)."""
    recover = _server_hive(world, monkeypatch, org="acme", repo="new", prefix="new")
    _server_hive(world, monkeypatch, org="acme", repo="up", prefix="up")
    eng = _ServerEngine([], missing=[recover])
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    monkeypatch.setattr(
        host_provision.hive_sync, "hive_sync", lambda *, hive_ids, dry_run: list(hive_ids)
    )

    dry = host_provision._step_bead_sync(dry_run=True)

    assert dry.status == "failed"
    assert "1/1 hive(s) unverifiable: up" in dry.detail
    assert "would-bootstrap new: Found Dolt data on git origin" in dry.detail


def test_a_bootstrap_that_leaves_the_store_unusable_is_reported_not_synced(world, monkeypatch):
    """Bootstrap ONCE, then re-probe: a store the bootstrap did not make usable is named with
    its state and never handed to sync, and the step does not retry it."""
    hive_dir = _server_hive(world, monkeypatch, org="acme", repo="app", prefix="app")
    events: list = []
    eng = _ServerEngine(events, missing=[hive_dir])
    eng.bootstrap = lambda cwd, *, env=None: events.append(("bootstrap", cwd.name)) or _Res(0)
    monkeypatch.setattr(host_provision.engine, "get_engine", lambda _cfg=None: eng)
    _record_sync(monkeypatch, events)

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "failed"
    assert "app (bootstrap: still unbootstrapped" in result.detail
    assert [e for e in events if e[0] in ("bootstrap", "sync")] == [("bootstrap", "app")]


# ---- no address is ever guessed (bh-m9qdh8) ----------------------------------


def _record_steps(monkeypatch, *, keep=()) -> list:
    ran = []
    for func_name, plan_name in zip(_STEP_FUNCS, host_provision.PLAN, strict=True):
        if func_name in keep:
            continue

        def fake_step(*_a, _name=plan_name, **_k):
            ran.append(_name)
            return host_provision.StepResult(_name, "skipped")

        monkeypatch.setattr(host_provision, func_name, fake_step)
    return ran


def _terminal(monkeypatch, answer: str) -> list:
    asked = []

    def prompt(text, **kwargs):
        asked.append(kwargs.get("default"))
        return answer

    monkeypatch.setattr(host_provision.hq.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(host_provision.hq.typer, "prompt", prompt)
    return asked


def _local_hq(origin: str = "") -> None:
    hq_dir = config.hq_dir()
    hq_dir.mkdir(parents=True, exist_ok=True)
    git("init", "-q", cwd=hq_dir)
    if origin:
        git("remote", "add", "origin", origin, cwd=hq_dir)


@pytest.mark.parametrize(
    "kwargs", [{"auto": True}, {}, {"dry_run": True}, {"local": True, "auto": True}]
)
def test_provision_without_an_address_refuses_before_any_step(monkeypatch, gh_calls, kwargs):
    if kwargs.pop("local", False):
        _local_hq()  # an HQ with no origin states no address either
    ran = _record_steps(monkeypatch)

    with pytest.raises(host_provision.HqAddressRefused) as exc:
        host_provision.provision(role="viewer", **kwargs)

    assert exc.value.code == 1 and ran == []
    assert "config set hq.remote <owner>/<repo>" in str(exc.value)
    assert "answers file" in str(exc.value) and "someone" not in str(exc.value)
    assert gh_calls.read_text() == ""


def test_provision_on_a_terminal_asks_first_and_saves_the_answer(monkeypatch, gh_calls):
    asked = _terminal(monkeypatch, "acme/our-hq")
    ran = _record_steps(monkeypatch, keep=("_step_hq_remote",))

    host_provision.provision(role="viewer")

    assert asked == [""] and ran[0] == "setup check"
    assert config.hq_cfg(config.load())["remote"] == "acme/our-hq"
    assert gh_calls.read_text() == ""


def test_provision_uses_and_saves_the_answers_file_address(monkeypatch):
    _record_steps(monkeypatch, keep=("_step_hq_remote",))

    host_provision.provision(role="viewer", auto=True, hq_remote="acme/our-hq")

    assert config.hq_cfg(config.load())["remote"] == "acme/our-hq"


def test_provision_refuses_two_different_addresses(monkeypatch):
    _save_address("acme/one-hq")
    ran = _record_steps(monkeypatch)

    with pytest.raises(host_provision.HqAddressRefused) as exc:
        host_provision.provision(role="viewer", auto=True, hq_remote="acme/two-hq")

    assert exc.value.code == 2 and ran == []
    assert "acme/one-hq" in str(exc.value) and "acme/two-hq" in str(exc.value)


def test_provision_recognises_an_hq_already_here_with_an_origin(monkeypatch, gh_calls):
    _local_hq("https://bot:planted@example.invalid/acme/hq.git")
    _record_steps(monkeypatch, keep=("_step_hq_remote",))

    results = host_provision.provision(role="viewer", auto=True)

    step = next(r for r in results if r.name == "hq.remote")
    assert step.status == "skipped" and "example.invalid/acme/hq.git" in step.detail
    assert "planted" not in step.detail and gh_calls.read_text() == ""


@pytest.mark.parametrize(
    "hq_cfg",
    [{"route": "api", "api": {"url": "https://hq.example.invalid"}}, {"sql": {"enabled": True}}],
    ids=["api", "sql"],
)
def test_provision_never_asks_a_central_hq_host_for_an_address(monkeypatch, gh_calls, hq_cfg):
    monkeypatch.setattr(host_provision, "_cfg_or_none", lambda: {"hq": hq_cfg})
    monkeypatch.setenv("BH_HQ_ROUTE", "api")
    ran = _record_steps(monkeypatch)

    host_provision.provision(role="viewer", auto=True)

    assert len(ran) == len(host_provision.PLAN) and gh_calls.read_text() == ""


def test_cli_refusal_writes_nothing_and_says_how_to_set_the_address(gh_calls):
    before = config.config_path().read_bytes()

    result = runner.invoke(app, ["host", "provision", "--role", "viewer", "--auto"])

    assert result.exit_code == 1, result.output
    assert "config set hq.remote <owner>/<repo>" in result.output
    assert config.config_path().read_bytes() == before
    assert not host.path().exists() and not config.hq_dir().exists()
    assert gh_calls.read_text() == ""


def test_cli_hands_the_answers_file_address_to_provision(monkeypatch, tmp_path):
    seen = {}

    def fake_provision(**kwargs):
        seen.update(kwargs)
        return [host_provision.StepResult("verify", "done")]

    monkeypatch.setattr(host_provision, "provision", fake_provision)
    answers = tmp_path / "answers.yaml"
    answers.write_text("role: viewer\nhq.remote: acme/our-hq\n")

    result = runner.invoke(app, ["host", "provision", "--answers", str(answers)])

    assert result.exit_code == 0, result.output
    assert seen["hq_remote"] == "acme/our-hq"


_CREDENTIALED = "https://bot:PLANTED@example.invalid/acme/two"


def _files_holding(text: str) -> list:
    root = config.home()
    return [p for p in root.rglob("*") if p.is_file() and text.encode() in p.read_bytes()]


@pytest.mark.parametrize("saved", ["", "acme/one-hq"])
def test_a_credentialed_answers_address_is_refused_unprinted_and_unsaved(tmp_path, caplog, saved):
    if saved:
        _save_address(saved)
    answers = tmp_path / "answers.yaml"
    answers.write_text(f"role: viewer\nhq.remote: {_CREDENTIALED}\n")

    result = runner.invoke(app, ["host", "provision", "--answers", str(answers)])

    assert result.exit_code == 2, result.output
    assert "PLANTED" not in result.output + caplog.text
    assert _files_holding("PLANTED") == []


def test_a_credentialed_typed_address_is_refused_and_unsaved(monkeypatch):
    _terminal(monkeypatch, _CREDENTIALED)
    ran = _record_steps(monkeypatch)

    with pytest.raises(host_provision.HqAddressRefused) as exc:
        host_provision.provision(role="viewer")

    assert exc.value.code == 2 and ran == [] and "PLANTED" not in str(exc.value)


@pytest.mark.parametrize("dry_run", [True, False])
def test_no_line_about_a_saved_credentialed_address_prints_it(monkeypatch, dry_run):
    _save_address(_CREDENTIALED)

    def fake_clone(**_k):
        raise typer.Exit(1)

    monkeypatch.setattr(host_provision.hq, "clone", fake_clone)

    steps = [
        host_provision._step_hq_remote(dry_run=dry_run),
        host_provision._step_hq_clone(dry_run=dry_run),
    ]

    said = " ".join(step.detail for step in steps)
    assert "example.invalid/acme/two" in said and "PLANTED" not in said


@pytest.mark.parametrize(
    "origin, stated, same",
    [
        ("git@github.com:acme/our-hq.git", "acme/our-hq", True),
        ("https://github.com/Acme/Our-HQ", "acme/our-hq", True),
        ("git@github.com:acme/old-hq.git", "acme/our-hq", False),
        ("https://bot:PLANTED@example.invalid/acme/old.git", "acme/our-hq", False),
    ],
)
def test_the_answers_address_must_match_an_hq_already_here(monkeypatch, origin, stated, same):
    _local_hq(origin)
    ran = _record_steps(monkeypatch)

    if same:
        host_provision.provision(role="viewer", auto=True, hq_remote=stated)
        assert len(ran) == len(host_provision.PLAN)
        return
    with pytest.raises(host_provision.HqAddressRefused) as exc:
        host_provision.provision(role="viewer", auto=True, hq_remote=stated)

    assert exc.value.code == 2 and ran == []
    assert stated in str(exc.value) and "-hq" in str(exc.value)
    assert "PLANTED" not in str(exc.value)


def test_a_central_host_says_the_stated_address_is_not_used(monkeypatch, capsys):
    monkeypatch.setattr(host_provision, "_cfg_or_none", lambda: {"hq": {"mode": "dolt-server"}})
    _record_steps(monkeypatch)

    host_provision.provision(role="viewer", auto=True, hq_remote="acme/our-hq")

    assert "hq.remote is not used" in capsys.readouterr().out


def test_an_hq_whose_origin_cannot_be_read_is_named_as_the_cause(monkeypatch):
    _local_hq("git@github.com:acme/our-hq.git")
    (config.hq_dir() / ".git" / "HEAD").unlink()  # git refuses the repository, as for another owner
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(config.hq_dir().parent))
    ran = _record_steps(monkeypatch)

    with pytest.raises(host_provision.HqAddressRefused) as exc:
        host_provision.provision(role="viewer", auto=True)

    assert ran == [] and "origin cannot be read" in str(exc.value)
    assert "no HQ address is set" not in str(exc.value)


@pytest.mark.parametrize(
    "saved, stated, origin",
    [
        ("acme/our-hq", "Acme/Our-HQ", "git@github.com:acme/our-hq.git"),
        ("acme/our-hq.git", "acme/our-hq", "git@github.com:acme/our-hq.git"),
        ("", "acme/our-hq", "git@github.com:acme/our-hq.git"),
        ("acme/our-hq", "acme/our-hq", "git@github.com:acme/moved-hq.git"),  # saved wins
    ],
    ids=["letter-case", "dot-git", "insteadof", "saved-over-origin"],
)
def test_a_rerun_of_a_finished_host_is_not_a_conflict(monkeypatch, tmp_path, saved, stated, origin):
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text('[url "git@github-work:"]\n\tinsteadOf = git@github.com:\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    if saved:
        _save_address(saved)
    _local_hq(origin)
    ran = _record_steps(monkeypatch)

    host_provision.provision(role="viewer", auto=True, hq_remote=stated)

    assert len(ran) == len(host_provision.PLAN)


@pytest.mark.parametrize("name", ["my hq", "h\u00fcb-hq"])
@pytest.mark.parametrize("saved", [False, True])
def test_a_local_path_matches_its_own_file_origin(monkeypatch, tmp_path, name, saved):
    remote = tmp_path / name
    if saved:
        _save_address(str(remote))
    _local_hq(remote.resolve().as_uri())
    ran = _record_steps(monkeypatch)

    host_provision.provision(role="viewer", auto=True, hq_remote=str(remote))

    assert len(ran) == len(host_provision.PLAN)


@pytest.mark.parametrize("saved", ["", "acme/our-hq"])
def test_another_repository_is_still_a_conflict(monkeypatch, saved):
    if saved:
        _save_address(saved)
    _local_hq("git@github.com:acme/our-hq.git")
    _record_steps(monkeypatch)

    with pytest.raises(host_provision.HqAddressRefused) as exc:
        host_provision.provision(role="viewer", auto=True, hq_remote="other/another")

    assert exc.value.code == 2


def test_the_origin_read_is_the_stored_one_and_still_redacted(monkeypatch, tmp_path):
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        '[url "https://alias.example.invalid/"]\n\tinsteadOf = https://example.invalid/\n'
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    _local_hq("https://bot:PLANTED@example.invalid/acme/hq.git")

    origin = host_provision.hq.hq_origin()

    assert "alias.example" not in origin
    assert "PLANTED" not in host_provision.hq.shown_address(origin)
