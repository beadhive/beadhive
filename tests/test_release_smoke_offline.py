"""The release smoke runs offline from the lock, so it passes on a cold runner inside the
validator fence and still fails a broken wheel for the right reason (bh-l3b2y8, bh-3rag90.3).

The planted projects run the real ``scripts/release-smoke.sh`` -- build included -- against a
cold, empty uv cache: nothing they need is fetched, so a pass here never leans on a warm host.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts" / "release-smoke.sh"

needs_uv = pytest.mark.skipif(shutil.which("uv") is None, reason="uv required")
needs_hatchling = pytest.mark.skipif(
    importlib.util.find_spec("hatchling") is None,
    reason="the smoke builds with the running env's hatchling (--no-build-isolation)",
)


def _recipe_lines() -> list[str]:
    lines = (ROOT / "justfile").read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("release-smoke-check:"))
    body: list[str] = []
    for ln in lines[start + 1 :]:
        if not ln.startswith("    "):
            break
        body.append(ln.strip())
    return body


def _script_body() -> str:
    """The script below its header comment, continuation lines joined."""
    text = SCRIPT.read_text(encoding="utf-8").replace("\\\n", " ")
    return text.split("set -euo pipefail", 1)[1]


def _script_uv_steps() -> list[str]:
    """Every uv invocation in the script body, comments and progress lines dropped."""
    steps = []
    for line in _script_body().splitlines():
        code = line.split("#", 1)[0]
        if code.lstrip().startswith("echo "):
            continue
        match = re.search(r"(?:^|[\s(])(uv\s+\S+.*)", code)
        if match:
            steps.append(match.group(1).rstrip(' )"'))
    return steps


@pytest.mark.reads_repo(paths=["justfile"])
def test_recipe_runs_the_offline_smoke_script() -> None:
    assert _recipe_lines() == [
        "./scripts/release-smoke.sh . dist/release-smoke beadhive bh --version"
    ]


@pytest.mark.reads_repo(paths=["scripts/release-smoke.sh"])
def test_every_smoke_uv_step_is_offline_and_installs_from_the_lock() -> None:
    steps = _script_uv_steps()
    verbs = [" ".join(step.split()[1:3]) for step in steps]
    assert verbs == [
        "python find",
        "build --no-build-isolation",
        "sync --locked",
        "pip install",
        "pip check",
    ], steps
    for step in steps:
        assert "--offline" in step, step
    # No index resolve at all: a cold runner has no cached index pages (bh-3rag90.3).
    assert "--with" not in _script_body()
    assert "--no-install-workspace" in steps[2]
    assert "--no-default-groups" in steps[2]
    assert "--no-deps" in steps[3]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")


def _plant(
    root: Path,
    *,
    depends_on_member: bool = False,
    init: str = "def main() -> None:\n    print('planted-cli-ok')\n",
    backend: str = "hatchling.build",
) -> Path:
    """A workspace shaped like this repo's: root ``plantedpkg`` and an unpublished member."""
    project = root / "planted"
    deps = '["plantedmember"]' if depends_on_member else "[]"
    _write(
        project / "pyproject.toml",
        f"""
        [project]
        name = "plantedpkg"
        version = "1.0"
        requires-python = ">=3.11"
        dependencies = {deps}

        [project.scripts]
        planted-cli = "plantedpkg:main"

        [build-system]
        requires = ["hatchling"]
        build-backend = "{backend}"

        [tool.uv.workspace]
        members = ["member"]

        [tool.uv.sources]
        plantedmember = {{ workspace = true }}
        """,
    )
    (project / "src" / "plantedpkg").mkdir(parents=True)
    (project / "src" / "plantedpkg" / "__init__.py").write_text(init, encoding="utf-8")
    _write(
        project / "member" / "pyproject.toml",
        """
        [project]
        name = "plantedmember"
        version = "1.0"
        requires-python = ">=3.11"

        [build-system]
        requires = ["hatchling"]
        build-backend = "hatchling.build"
        """,
    )
    (project / "member" / "src" / "plantedmember").mkdir(parents=True)
    (project / "member" / "src" / "plantedmember" / "__init__.py").write_text("", encoding="utf-8")
    return project


def _env(tmp_path: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("UV_") and k not in {"VIRTUAL_ENV", "PYTHONPATH"}
    }
    env["UV_CACHE_DIR"] = str(tmp_path / "cold-uv-cache")  # empty, like a fresh runner's
    env["UV_PYTHON"] = sys.executable  # this env's hatchling builds (--no-build-isolation)
    env["UV_NO_CONFIG"] = "1"
    env["UV_LINK_MODE"] = "copy"
    return env


def _lock(project: Path, env: dict[str, str]) -> None:
    subprocess.run(
        ["uv", "lock", "--offline"],
        cwd=project,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _smoke(project: Path, tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    # Run a copy from tmp_path: starting the script in the checkout counts as a ** read.  The
    # copy is the one declared read (scripts/release-smoke.sh); the script takes everything else
    # (the planted project, out dir) as arguments and never reads the checkout.
    script = tmp_path / "release-smoke.sh"
    shutil.copy2(SCRIPT, script)
    return subprocess.run(
        [str(script), str(project), str(tmp_path / "out"), "plantedpkg", "planted-cli"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _reached(proc: subprocess.CompletedProcess[str], step: str) -> bool:
    return f"release-smoke: {step}" in proc.stderr


@needs_uv
@needs_hatchling
@pytest.mark.reads_repo(paths=["scripts/release-smoke.sh"])
def test_a_sound_wheel_passes_from_a_cold_cache(tmp_path: Path) -> None:
    """The control: without it, every failure below could be the harness, not the wheel."""
    env = _env(tmp_path)
    project = _plant(tmp_path)
    _lock(project, env)
    proc = _smoke(project, tmp_path, env)
    assert proc.returncode == 0, proc.stderr
    assert "Successfully built" in proc.stderr
    assert "All installed packages are compatible" in proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("planted-cli-ok")


@needs_uv
@needs_hatchling
@pytest.mark.reads_repo(paths=["scripts/release-smoke.sh"])
def test_a_wheel_needing_an_unpublished_workspace_member_fails_the_dependency_check(
    tmp_path: Path,
) -> None:
    """The v0.18.0 shape (bh-mxjoy): the build and the locked sync both pass, and the wheel's
    Requires-Dist on the member is what fails, as not installed."""
    env = _env(tmp_path)
    project = _plant(tmp_path, depends_on_member=True)
    _lock(project, env)
    proc = _smoke(project, tmp_path, env)
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert "Successfully built" in proc.stderr
    assert _reached(proc, "every Requires-Dist met")
    assert "The package `plantedpkg` requires `plantedmember`, but it's not installed" in out
    assert not _reached(proc, "import plantedpkg")
    assert "network" not in out.lower()  # an offline cache miss would be the wrong reason


@needs_uv
@needs_hatchling
@pytest.mark.reads_repo(paths=["scripts/release-smoke.sh"])
def test_a_wheel_that_cannot_import_fails_the_import_step(tmp_path: Path) -> None:
    env = _env(tmp_path)
    project = _plant(tmp_path, init="import bh_3rag90_missing_module\n\ndef main() -> None: ...\n")
    _lock(project, env)
    proc = _smoke(project, tmp_path, env)
    assert proc.returncode != 0
    assert "All installed packages are compatible" in proc.stdout + proc.stderr
    assert _reached(proc, "import plantedpkg")
    assert "ModuleNotFoundError: No module named 'bh_3rag90_missing_module'" in proc.stderr
    assert not _reached(proc, "planted-cli")


@needs_uv
@needs_hatchling
@pytest.mark.reads_repo(paths=["scripts/release-smoke.sh"])
def test_a_project_that_cannot_build_offline_fails_the_build_step(tmp_path: Path) -> None:
    """The build is in scope: without isolation no backend is downloaded, so a backend the
    synced env does not hold fails the build itself, before anything is installed."""
    env = _env(tmp_path)
    project = _plant(tmp_path, backend="bh_3rag90_no_such_backend")
    proc = _smoke(project, tmp_path, env)
    assert proc.returncode != 0
    assert _reached(proc, "build")
    assert "bh_3rag90_no_such_backend" in proc.stderr
    assert not _reached(proc, "runtime closure")
    assert not list((tmp_path / "out").glob("*.whl"))
