"""`bh host provision` — the ordered, idempotent, resumable new-host adoption path (bh-twc8.1).

Covers the acceptance bar directly:
  * each step PROBES before acting, so a re-run against any partial state is safe and reports
    done/skipped/would/failed rather than mutating blindly;
  * `host.yaml` is never clobbered/reminted (config.scaffold_home's contract, reused here);
  * `hq.remote` is resolved via the SAME `hq._confirm_remote` prompt `bh hq init`/`clone` use
    (bh-mw97), never a parallel implementation;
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

import stat
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from beadhive import config, host, host_provision, hosts, registry
from beadhive.cli import app

runner = CliRunner()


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

    result = host_provision._step_hq_remote(auto=True, dry_run=False)

    assert result.status == "skipped"
    assert "acme/beadhive-hq" in result.detail


def test_hq_remote_dry_run_never_prompts_or_persists(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("must not prompt under --dry-run")

    monkeypatch.setattr(host_provision.hq.typer, "prompt", boom)
    monkeypatch.setattr(
        host_provision.config, "hq_remote", lambda cfg=None, cwd=None: "acme/beadhive-hq"
    )

    result = host_provision._step_hq_remote(auto=False, dry_run=True)

    assert result.status == "would"
    assert host_provision.config.hq_cfg(config.load()).get("remote") in (None, "")


def test_hq_remote_auto_resolves_and_persists(monkeypatch):
    monkeypatch.setattr(host_provision.hq, "_confirm_remote", lambda cfg, auto: "acme/beadhive-hq")

    result = host_provision._step_hq_remote(auto=True, dry_run=False)

    assert result.status == "done"
    assert config.hq_cfg(config.load())["remote"] == "acme/beadhive-hq"


def test_hq_remote_failed_when_unresolvable(monkeypatch):
    monkeypatch.setattr(host_provision.hq, "_confirm_remote", lambda cfg, auto: "")

    result = host_provision._step_hq_remote(auto=True, dry_run=False)

    assert result.status == "failed"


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


def test_hq_clone_skips_when_remote_unresolved(monkeypatch):
    # Force an unresolvable derivation regardless of the real machine's `gh` login state —
    # otherwise this would silently attempt a REAL clone on any dev box with `gh` authenticated.
    monkeypatch.setattr(host_provision.config, "hq_remote", lambda cfg=None, cwd=None: "")

    result = host_provision._step_hq_clone(dry_run=False)

    assert result.status == "skipped"
    assert "hq.remote" in result.detail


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
        (beads / "embeddeddolt" / "beads").mkdir(parents=True, exist_ok=True)
    return hive_dir


def test_bead_sync_dry_run_makes_no_sync_call(world, monkeypatch):
    _register_present_hive(world)
    calls = []
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: calls.append(k) or [])

    result = host_provision._step_bead_sync(dry_run=True)

    assert result.status == "would"
    # The ONLY call is the read-only federation-status seam (bh-vyklw), never a live sync.
    assert calls == [{"hive_ids": ["app"], "dry_run": True}]


class _StatusEngine:
    """Federation-status only. Any mutating verb is a test failure (zero mutation)."""

    def __init__(self, statuses):
        self.statuses = statuses
        self.mutations: list[str] = []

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
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: [])

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "done"


def test_bead_sync_failed_when_a_hive_is_offending(world, monkeypatch):
    _register_present_hive(world, prefix="app")
    monkeypatch.setattr(host_provision.hive_sync, "hive_sync", lambda **k: ["app"])

    result = host_provision._step_bead_sync(dry_run=False)

    assert result.status == "failed"
    assert "app" in result.detail


# ---- step 6, bh-fxw6: a new host has no database to SYNC — bootstrap first ------------


class _FakeEngine:
    def __init__(self, returncode=0, stderr=""):
        self.calls: list[str] = []
        self._res = _Res(returncode, "", stderr)

    def bootstrap(self, cwd, *, env=None):
        self.calls.append(str(cwd))
        (Path(cwd) / ".beads" / "embeddeddolt" / "beads").mkdir(parents=True, exist_ok=True)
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


def test_a_clone_with_no_beads_is_BOOTSTRAPPABLE_when_the_origin_publishes_one(
    tmp_path, monkeypatch
):
    """The nvhack case, and the whole bug: absent locally, present on the origin."""
    monkeypatch.setattr(host_provision, "_origin_publishes_store", lambda _d: True)
    assert host_provision._store_state(_clone_without_beads(tmp_path)) == (
        host_provision.STORE_UNBOOTSTRAPPED
    )


def test_a_clone_with_no_beads_is_UNPUBLISHED_when_the_origin_has_nothing(tmp_path, monkeypatch):
    """The fix must not make every hive look bootstrappable — a genuinely unpublished hive
    still has to classify as such, or provisioning would attempt a bootstrap that cannot work."""
    monkeypatch.setattr(host_provision, "_origin_publishes_store", lambda _d: False)
    assert host_provision._store_state(_clone_without_beads(tmp_path)) == (
        host_provision.STORE_UNPUBLISHED
    )


def test_the_origin_is_not_consulted_when_a_local_store_already_answers(tmp_path, monkeypatch):
    """One `git ls-remote`, and only on the branch that would otherwise be wrong. A hive with
    a local .beads must not pay a network round trip per provisioning run."""
    monkeypatch.setattr(
        host_provision,
        "_origin_publishes_store",
        lambda _d: pytest.fail("origin consulted despite a local .beads"),
    )
    d = _clone_without_beads(tmp_path, "has-beads")
    (d / ".beads").mkdir()
    (d / ".beads" / "config.yaml").write_text("x: 1\n")

    assert host_provision._store_state(d) == host_provision.STORE_UNBOOTSTRAPPED


def test_an_unreachable_origin_does_not_claim_a_store_exists(tmp_path):
    """`_origin_publishes_store` must fail closed: a clone with no origin at all (git errors)
    reports False, so we skip rather than attempt a bootstrap we cannot know will work."""
    d = _clone_without_beads(tmp_path, "no-origin")
    assert host_provision._origin_publishes_store(d) is False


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
