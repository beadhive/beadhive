"""The release pointer rehearsal script refuses an unsafe scratch root before it writes anything
(bh-b88bh8).

``scripts/rehearse-release-pointer.sh`` stages real releases, adopts, switches and runs a daemon
under a scratch HOME and BH_HOME. Its guards are what keep that off the real account: these
tests hold the refusals that run before the first write. The rehearsal itself (network, uv,
minutes of installs) is not run here; its transcript is the committed evidence
(``docs/runbooks/release-pointer-rehearsal-2026-12.md``).
"""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "rehearse-release-pointer.sh"

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _rehearse(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # Run a copy outside the checkout: the guards under test read nothing else from it.
    copy = tmp_path / "script" / SCRIPT.name
    copy.parent.mkdir(exist_ok=True)
    shutil.copyfile(SCRIPT, copy)
    return subprocess.run(
        ["bash", str(copy), *args], capture_output=True, text=True, check=False, timeout=60
    )


@pytest.mark.reads_repo(paths=["scripts/rehearse-release-pointer.sh"])
@needs_bash
def test_refuses_a_wrong_argument_count(tmp_path: Path) -> None:
    result = _rehearse(tmp_path, "/only-one-argument")

    assert result.returncode == 1
    assert "usage:" in result.stderr


@pytest.mark.reads_repo(paths=["scripts/rehearse-release-pointer.sh"])
@needs_bash
def test_refuses_a_relative_root(tmp_path: Path) -> None:
    transcript = tmp_path / "transcript.md"

    result = _rehearse(tmp_path, "relative/root", str(transcript))

    assert result.returncode == 1
    assert "absolute" in result.stderr
    assert not transcript.exists()
    assert not Path("relative").exists()


@pytest.mark.reads_repo(paths=["scripts/rehearse-release-pointer.sh"])
@needs_bash
def test_refuses_a_root_that_contains_the_real_home(tmp_path: Path) -> None:
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if real_home == real_home.parent:
        pytest.skip("the account's home is /")
    transcript = tmp_path / "transcript.md"

    result = _rehearse(tmp_path, str(real_home.parent), str(transcript))

    assert result.returncode == 1
    assert "contains the real" in result.stderr
    assert not transcript.exists()


@pytest.mark.reads_repo(paths=["scripts/rehearse-release-pointer.sh"])
@needs_bash
def test_refuses_a_root_whose_run_directory_exists(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "run").mkdir(parents=True)
    marker = root / "run" / "kept"
    marker.write_text("an earlier rehearsal\n")
    transcript = tmp_path / "transcript.md"

    result = _rehearse(tmp_path, str(root), str(transcript))

    assert result.returncode == 1
    assert "for a fresh rehearsal" in result.stderr
    assert marker.read_text() == "an earlier rehearsal\n"
    assert sorted(p.name for p in root.iterdir()) == ["run"]
    assert not transcript.exists()
