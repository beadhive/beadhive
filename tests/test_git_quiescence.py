"""Guard: test fixture repos never run background git maintenance (bh-at497f).

``git commit`` and friends otherwise spawn a detached ``gc --auto`` / ``maintenance run --auto``
that rewrites ``.git/objects`` while a fixture copies or removes it (bh-55z75u, bh-at497f).
"""

from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

import pytest

from harness import tree_templates
from harness.git_quiet import QUIET_GIT_SETTINGS, in_flight_maintenance, quiet_git_env
from harness.tree_templates import SnapshotMutated, TreeTemplates
from harness.world import World

EXPECTED = {"gc.auto": "0", "maintenance.auto": "false", "gc.autoDetach": "false"}


def _effective(repo: Path, env: dict[str, str], key: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "config", "--get", key],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _repo(tmp_path: Path, env: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True, capture_output=True)
    return repo


def test_the_quiet_settings_are_the_three_required():
    assert dict(QUIET_GIT_SETTINGS) == EXPECTED


def test_the_world_global_git_config_disables_auto_maintenance(tmp_path, monkeypatch):
    world = World(tmp_path / "w", monkeypatch)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(world.gitconfig), "GIT_CONFIG_NOSYSTEM": "1"}
    repo = _repo(tmp_path, env)

    for key, value in EXPECTED.items():
        assert _effective(repo, env, key) == value


def test_the_command_scope_env_disables_auto_maintenance(tmp_path):
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        **quiet_git_env(),
    }
    repo = _repo(tmp_path, env)

    for key, value in EXPECTED.items():
        assert _effective(repo, env, key) == value


def test_the_reclaim_fixture_and_anticheat_env_carry_the_settings(tmp_path, monkeypatch):
    from test_oracle_anticheat import GIT_ENV
    from test_worktree_local_reclaim import git_env as reclaim_git_env

    for key, value in quiet_git_env().items():
        assert GIT_ENV[key] == value

    # The reclaim fixture's global config is the one its template repos are built under.
    reclaim_git_env.__wrapped__(monkeypatch, tmp_path)
    env = dict(os.environ)
    repo = _repo(tmp_path, env)
    for key, value in EXPECTED.items():
        assert _effective(repo, env, key) == value


def _tree(tmp_path):
    store = TreeTemplates(tmp_path / "store")
    live = store.reset_live()
    objects = live / "repo" / ".git" / "objects"
    objects.mkdir(parents=True)
    return store, live, objects


def _maintenance_process(monkeypatch, running: bool):
    monkeypatch.setattr(
        tree_templates,
        "in_flight_maintenance",
        lambda root: in_flight_maintenance(root, running=lambda: running),
    )


def test_a_snapshot_is_refused_while_maintenance_genuinely_runs(tmp_path, monkeypatch):
    store, live, objects = _tree(tmp_path)
    (objects / "maintenance.lock").write_text("")
    _maintenance_process(monkeypatch, True)

    assert in_flight_maintenance(live, running=lambda: True) == [objects / "maintenance.lock"]
    with pytest.raises(SnapshotMutated):
        store.capture("busy")


def test_a_live_gc_pid_refuses_the_snapshot(tmp_path):
    store, live, _objects = _tree(tmp_path)
    (live / "repo" / ".git" / "gc.pid").write_text(f"{os.getpid()} {socket.gethostname()}\n")

    with pytest.raises(SnapshotMutated):
        store.capture("busy")


def test_stale_lock_files_are_not_maintenance(tmp_path, monkeypatch):
    """The release-flow shape (bh-rlgnua.5): leftover locks, no process, must still snapshot."""
    store, live, objects = _tree(tmp_path)
    dead = subprocess.Popen(["true"])
    dead.wait()  # reaped: its pid is dead
    (live / "repo" / ".git" / "gc.pid").write_text(f"{dead.pid} {socket.gethostname()}\n")
    (objects / "maintenance.lock").write_text("")
    _maintenance_process(monkeypatch, False)

    assert in_flight_maintenance(live, running=lambda: False) == []
    store.capture("quiet")
    assert "quiet" in store


def test_the_release_flow_hive_fixture_runs_git_quiet(tmp_path, tmp_path_factory, monkeypatch):
    """Every git in the release-flow fixture sees the quiet settings, not ambient config."""
    from test_release_flow import hive

    hive.__wrapped__(tmp_path, monkeypatch, tmp_path_factory)
    repo = tmp_path / "ws" / "github" / "myorg" / "myrepo"
    for key, value in EXPECTED.items():
        assert _effective(repo, dict(os.environ), key) == value
