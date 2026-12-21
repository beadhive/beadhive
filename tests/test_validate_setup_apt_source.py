"""No apt-get update in the validate setup can run with the Microsoft source present (bh-5res9t).

The Microsoft apt source answers 403 and fails every ``apt-get update`` that reads it.  The proof
cannot be a GHA run, so this pins the shape: the setup action drops the source in its first step
(before any other step, so before every apt step), no other step re-adds it, and the installer
drops it again before its own ``apt-get update``.  Network-free.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from scripts import install_toolchain as installer

ROOT = Path(__file__).resolve().parents[1]
ACTION_DIR = ROOT / ".github" / "actions" / "validate-setup"
DROP = ACTION_DIR / "drop-microsoft-apt-source.sh"


pytestmark = pytest.mark.reads_repo(paths=[".github/actions/validate-setup/**"])


def _steps() -> list[dict]:
    return yaml.safe_load((ACTION_DIR / "action.yml").read_text())["runs"]["steps"]


def test_drop_step_precedes_every_step_that_runs_apt() -> None:
    steps = _steps()
    assert "drop-microsoft-apt-source.sh" in steps[0]["run"]
    apt_steps = [i for i, s in enumerate(steps) if "apt-get" in s.get("run", "")]
    assert apt_steps, "the fence step runs apt-get; the scan is stale"
    assert all(i > 0 for i in apt_steps)
    for i, step in enumerate(steps):
        if i:
            assert "microsoft-prod" not in step.get("run", ""), step["name"]


def test_every_apt_get_update_in_the_action_is_after_the_drop() -> None:
    for path in ACTION_DIR.iterdir():
        if not path.is_file():  # a __pycache__ left by an import of git_prebuilt.py
            continue
        text = path.read_text()
        if path == DROP or "apt-get update" not in text:
            continue
        assert path.name == "action.yml", f"{path.name} runs apt-get update outside the drop step"


# Spawning a repo script reads the whole tree as far as the data-read guard can see (fail-closed).
@pytest.mark.reads_repo(paths=["**"])
def test_drop_script_removes_the_microsoft_sources_only(tmp_path: Path) -> None:
    for name in ("microsoft-prod.list", "microsoft-prod.sources", "ubuntu.sources"):
        (tmp_path / name).write_text("x")
    env = {"APT_SOURCES_DIR": str(tmp_path), "DROP_APT_SUDO": "", "PATH": "/usr/bin:/bin"}
    for _ in range(2):  # idempotent
        subprocess.run(["bash", str(DROP)], env=env, check=True)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ubuntu.sources"]


def test_installer_drops_the_source_before_its_apt_get_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []
    monkeypatch.setattr(installer, "drop_microsoft_apt_source", lambda **_: events.append("drop"))
    monkeypatch.setattr(installer.shutil, "which", lambda _name: "/usr/bin/apt-get")
    monkeypatch.setattr(
        installer, "apt_with_retry", lambda cmd, **_: events.append(" ".join(cmd[-3:]))
    )
    tool = {"version": "0", "apt_build_deps": ["gcc"]}
    with pytest.raises(FileNotFoundError):  # stops at the missing tarball, after the apt steps
        installer._install_git(tool, tmp_path / "missing.tar", tmp_path, tmp_path)
    assert events[0] == "drop"
    assert [e for e in events if "update" in e] and events.index("drop") < next(
        i for i, e in enumerate(events) if "update" in e
    )


def test_installer_drop_removes_the_files(tmp_path: Path) -> None:
    for name in installer.MICROSOFT_APT_SOURCES:
        (tmp_path / name).write_text("x")
    installer.drop_microsoft_apt_source(tmp_path, sudo=[])
    assert list(tmp_path.iterdir()) == []
