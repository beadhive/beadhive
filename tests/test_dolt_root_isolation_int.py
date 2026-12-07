"""bh-m3bp1q: bd/dolt's global config must not be shared state across parallel workers.

Under `scripts/hermetic.sh` every xdist worker shares one tmpfs `$HOME`, so
`$HOME/.dolt/config_global.json` is shared mutable state. The 0.45.0 attest failure ("empty ident
name not allowed" from `bd init`) is consistent with a race on that file, but the exact
interleaving is UNCONFIRMED (a reviewer found bd writes the identity only when `user.name` is
missing, and saw no torn reads; a first-writer clobber while the file is missing is likelier).
Isolation is the fix either way: every test gets its own Dolt root with an identity seeded.

The repros are deterministic: they plant an empty file at the shared `$HOME` location and prove
bd never touches it, rather than racing a writer.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from harness.beads import embedded_env, skip_if_no_bd
from harness.world import git

integration = pytest.mark.integration
needs_server = (pytest.mark.integration, pytest.mark.dolt_server, skip_if_no_bd)


def _bd_init(repo: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    repo.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=repo)
    return subprocess.run(
        ["bd", "init", *args, "--non-interactive", "--prefix", "zz"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _corrupt_home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    (home / ".dolt").mkdir(parents=True)
    (home / ".dolt" / "config_global.json").write_text("")  # an unusable shared file
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return home / ".dolt" / "config_global.json"


@integration
def test_sandbox_root_is_private_and_seeded(tmp_path_factory):
    root = Path(os.environ["DOLT_ROOT_PATH"])
    assert root.is_relative_to(tmp_path_factory.getbasetemp())
    cfg = json.loads((root / ".dolt" / "config_global.json").read_text())
    assert cfg["user.name"] and cfg["user.email"]


@integration
def test_embedded_env_never_falls_back_to_shared_home(monkeypatch):
    """Import-time `SubprocessBd(env=embedded_env())` users (the intake tests) run before any
    fixture, so `embedded_env` itself must carry a private root."""
    monkeypatch.delenv("DOLT_ROOT_PATH", raising=False)
    root = Path(embedded_env()["DOLT_ROOT_PATH"])
    assert root != Path.home()
    assert json.loads((root / ".dolt" / "config_global.json").read_text())["user.name"]


@needs_server[0]
@needs_server[1]
@needs_server[2]
@pytest.mark.usefixtures("_sandbox_dolt_root")
def test_bd_init_survives_corrupt_shared_home_config(tmp_path, monkeypatch):
    shared = _corrupt_home(tmp_path, monkeypatch)
    done = _bd_init(tmp_path / "repo", os.environ.copy(), "--shared-server")
    assert done.returncode == 0, done.stdout + done.stderr
    assert shared.read_text() == ""  # the shared file was never read or rewritten


@needs_server[0]
@needs_server[1]
@needs_server[2]
def test_world_bd_init_survives_corrupt_shared_home_config(world, tmp_path, monkeypatch):
    """`World` scrubs every `DOLT_*` var; it must re-point DOLT_ROOT_PATH at a private root."""
    root = Path(os.environ["DOLT_ROOT_PATH"])
    assert root == world.dolt_root
    shared = _corrupt_home(tmp_path, monkeypatch)
    done = _bd_init(tmp_path / "repo", os.environ.copy(), "--shared-server")
    assert done.returncode == 0, done.stdout + done.stderr
    assert shared.read_text() == ""
