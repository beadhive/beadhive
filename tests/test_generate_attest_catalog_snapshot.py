from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/generate_attest_catalog_snapshot.py"


def _run(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "VIRTUAL_ENV")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.reads_repo(paths=["**"])
def test_check_is_hermetic_and_reads_only_tracked_files(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    result = _run(home, "--check")

    assert result.returncode == 0, result.stderr
    assert "matches the tracked catalog" in result.stdout
    assert not (home / ".beadhive").exists()


@pytest.mark.reads_repo(paths=["**"])
def test_compare_live_states_it_does_not_gate(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    result = _run(home, "--compare-live")

    # No live config here, so the report cannot read it; the flag is still on-request only.
    assert "does not gate" in result.stdout or "cannot read the live catalog" in result.stderr
