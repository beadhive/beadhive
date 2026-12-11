"""bh-xma5bg: no test reaches the checkout through the process cwd.

pytest starts in the checkout. Product ``git`` given no ``cwd=`` and no ``-C`` resolves its
repository from the process cwd, and that is by design, not a bug to remove:
``identity.resolve_actor``, ``identity.workspace_identity``, ``setup.dolt_server_advisory`` and
``backup._hive_slug`` answer for the directory the operator runs ``bh`` in, and the generic
``run.run`` passes ``cwd=None`` through to ``subprocess`` (inherit). Children started without a
cwd (``bh``, ``python -m beadhive``, the validation and seat watchdogs) inherit it the same way.
So the fix is in the fixtures: ``World``, ``test_work``'s ``hive`` and ``tmp_cwd`` make the test's
temp tree the process cwd. These tests pin that contract.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from beadhive import identity


def _git(*args, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_world_runs_in_its_temp_tree(world):
    assert Path.cwd().resolve() == world.tmp.resolve()


def test_tmp_cwd_runs_in_the_tests_temp_tree(tmp_cwd, tmp_path):
    assert tmp_cwd == tmp_path
    assert Path.cwd().resolve() == tmp_path.resolve()


def test_product_git_without_a_cwd_answers_for_the_process_cwd(tmp_cwd, monkeypatch):
    """The justified no-cwd call: ``resolve_actor`` reads ``git config user.name`` wherever bh
    stands. In the pinned temp tree (no repository) it falls back to ``$USER``; moved into a
    repository, it reads that repository's identity, so the checkout's own config is never
    consulted while a test holds the cwd."""
    for name in ("BH_DEV", "WS_DEV", "WS_CREW"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_cwd / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.setenv("USER", "fallback-user")
    # Stop git's repository discovery at the temp tree: a repository above it (the basetemp
    # can sit under one) must not answer for the $USER fallback.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_cwd.parent))

    assert identity.resolve_actor() == "fallback-user"

    repo = tmp_cwd / "repo"
    _git("init", "-q", str(repo), cwd=tmp_cwd)
    _git("config", "user.name", "Temp Dev", cwd=repo)
    monkeypatch.chdir(repo)
    assert identity.resolve_actor() == "Temp Dev"
