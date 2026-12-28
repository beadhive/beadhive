"""A fresh home gets from ``bh config init`` to ``bh work ready`` with no HQ (bh-73dtoo).

The real CLI in its own process, against a real ``bd`` on a real local store. The environment is
built from scratch, so nothing of the host (no config, no token, no ``BEADS_*``, no HQ) reaches it,
and the shared Dolt server is this test's own, on a free port.
"""

from __future__ import annotations

import os
import re
import shlex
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


#: The only lines that may mention an HQ to someone who has none: they say none is needed.
_NO_HQ_INFORMATION = (
    "no HQ — none is needed on one machine",
    "no HQ — not recorded",
    "• ran hq-parent",  # onboard naming its step, which printed the line above
)


def _hq_advice(output: str) -> list[str]:
    return [
        line.strip()
        for line in output.splitlines()
        if re.search(r"\bhq\b|hq[-_.]|\bhq\s", line, re.I)
        and not any(allowed in line for allowed in _NO_HQ_INFORMATION)
    ]


def test_a_fresh_home_reaches_bh_work_ready_without_an_hq(fresh_home):
    env, repo, gh_calls = fresh_home
    bh_home = Path(env["BH_HOME"])

    first = _bh(env, repo, "config", "init")
    first += _bh(env, repo, "setup", "check", exits=(0, 1))  # this bare host may lack a tool
    onboarded = _bh(env, repo, "hive", "onboard", "github/acme/widget", "--prefix", "widget")
    synced = _bh(env, repo, "sync")
    listed = _bh(env, repo, "work", "ready")
    # exit 1 allowed: this bare machine has no plugin and no git-workspace; only the HQ line matters
    verbose = _bh(env, repo, "hive", "ready", "-v", exits=(0, 1))

    escalated = _bh(env, repo, "escalate", "bd gate list hangs", exits=(1,))  # nothing filed
    assert _hq_advice(escalated) == [], escalated
    assert "NOT filed" in escalated and "hq init" not in escalated
    assert "✗" not in escalated
    printed = escalated[escalated.index("bh report ") : escalated.index("\n  Carry on")]
    command = shlex.split(printed)
    filed = _bh(env, repo, *command[1:])  # the command it names works here as printed

    assert "✓ filed widget-" in filed
    report = _bh(env, repo, "doctor", exits=(0, 1))
    as_json = _bh(env, repo, "doctor", "--json", exits=(0, 1))

    assert (found := _hq_advice(first + onboarded + synced + listed + verbose + report)) == [], (
        "\n".join(found)
    )
    assert "# HQ route" not in report and "# HQ trust profile" not in report
    # no section in JSON either (its build time is still listed under timings)
    assert not re.search(r'"(hq_route|trust_profile)": \{', as_json)
    assert "none is needed on one machine" in onboarded
    assert "hq init" not in onboarded + verbose
    assert "✓ escalation parent" in verbose
    assert "none is needed on one machine" in verbose
    assert (repo / ".beads").is_dir()  # a real store, on this machine
    assert not (bh_home / "hq").exists()  # nothing made an HQ along the way
    assert not (bh_home / "backups" / "hq").exists()  # nor anything that reads as a lost one
    assert not git("remote", cwd=repo).stdout.strip()
    asked = gh_calls.read_text().splitlines()
    # read-only questions about this repo and gh itself; nothing is created, and no HQ is looked up
    assert all(c == "--version" or c.startswith("repo view acme/widget ") for c in asked), asked
