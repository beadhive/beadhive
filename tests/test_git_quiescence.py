"""Guard: test fixture repos never run background git maintenance (bh-at497f).

``git commit`` and friends otherwise spawn a detached ``gc --auto`` / ``maintenance run --auto``
that rewrites ``.git/objects`` while a fixture copies or removes it (bh-55z75u, bh-at497f).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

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


def test_a_snapshot_is_refused_while_maintenance_holds_a_lock(tmp_path):
    store = TreeTemplates(tmp_path / "store")
    live = store.reset_live()
    objects = live / "repo" / ".git" / "objects"
    objects.mkdir(parents=True)
    (objects / "maintenance.lock").write_text("")

    assert in_flight_maintenance(live) == [objects / "maintenance.lock"]
    with pytest.raises(SnapshotMutated):
        store.capture("busy")
