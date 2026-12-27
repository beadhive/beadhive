"""A fresh home gets from ``bh config init`` to ``bh work ready`` with no HQ (bh-73dtoo).

The real CLI in its own process, against a real ``bd`` on a real local store. The environment is
built from scratch, so nothing of the host (no config, no token, no ``BEADS_*``, no HQ) reaches it,
and the shared Dolt server is this test's own, on a free port.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.beads import skip_if_no_bd
from harness.world import free_port, git, reap_dolt_server

pytestmark = [pytest.mark.integration, pytest.mark.dolt_server, skip_if_no_bd]


@pytest.fixture
def fresh_home(tmp_path):
    """A new user's machine: an empty home, a git identity, one repo, and a stand-in ``gh`` that
    records every call, answers the push-access question and fails anything else."""
    home, workspace, bin_dir = tmp_path / "home", tmp_path / "workspace", tmp_path / "bin"
    for path in (home, workspace, bin_dir, tmp_path / "tmp"):
        path.mkdir()
    gh_calls = tmp_path / "gh-calls"
    (bin_dir / "gh").write_text(
        f'#!/bin/sh\necho "$@" >> {gh_calls}\n'
        'case "$*" in *viewerPermission*) echo \'{"viewerPermission": "ADMIN"}\' ;; '
        "*) exit 1 ;; esac\n"
    )
    (bin_dir / "gh").chmod(0o755)
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[user]\n\tname = New User\n\temail = new@example.invalid\n")
    server_dir = tmp_path / "shared-server"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "TMPDIR": str(tmp_path / "tmp"),
        "BH_HOME": str(home / ".beadhive"),
        "GIT_WORKSPACE": str(workspace),
        "GIT_CONFIG_GLOBAL": str(gitconfig),
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "BD_NON_INTERACTIVE": "1",
        "BH_SKIP_SETUP_CHECK": "1",  # the host's toolchain is not what is under test
        "BEADS_SHARED_SERVER_DIR": str(server_dir),
        "BEADS_DOLT_SERVER_PORT": str(free_port()),
    }
    repo = workspace / "github" / "acme" / "widget"
    repo.mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=repo)
    (repo / "README.md").write_text("widget\n")
    git("add", ".", cwd=repo)
    git(
        "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "init", cwd=repo
    )
    try:
        yield env, repo, gh_calls
    finally:
        reap_dolt_server(server_dir)


def _bh(env: dict[str, str], cwd: Path, *args: str, exits: tuple[int, ...] = (0,)) -> str:
    result = subprocess.run(
        [sys.executable, "-c", "from beadhive.cli_entrypoint import main; main()", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        stdin=subprocess.DEVNULL,
    )
    output = result.stdout + result.stderr
    assert result.returncode in exits, f"bh {' '.join(args)} exited {result.returncode}:\n{output}"
    return output


def test_a_fresh_home_reaches_bh_work_ready_without_an_hq(fresh_home):
    env, repo, gh_calls = fresh_home
    bh_home = Path(env["BH_HOME"])

    _bh(env, repo, "config", "init")
    onboarded = _bh(env, repo, "hive", "onboard", "github/acme/widget", "--prefix", "widget")
    _bh(env, repo, "work", "ready")
    # exit 1 allowed: this bare machine has no plugin and no git-workspace; only the HQ line matters
    verbose = _bh(env, repo, "hive", "ready", "-v", exits=(0, 1))

    assert "none is needed on one machine" in onboarded
    assert "hq init" not in onboarded + verbose
    assert "✓ escalation parent" in verbose
    assert "none is needed on one machine" in verbose
    assert (repo / ".beads").is_dir()  # a real store, on this machine
    assert not (bh_home / "hq").exists()  # nothing made an HQ along the way
    assert not git("remote", cwd=repo).stdout.strip()
    asked = gh_calls.read_text().splitlines()
    assert all(call.startswith("repo view acme/widget") for call in asked), asked
