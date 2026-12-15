"""Release-smoke runs offline, so it matches inside the validator fence (bh-l3b2y8)."""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def _smoke_lines() -> list[str]:
    lines = (ROOT / "justfile").read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("release-smoke-check:"))
    body: list[str] = []
    for ln in lines[start + 1 :]:
        if not ln.startswith("    "):
            break
        body.append(ln.strip())
    return body


@pytest.mark.reads_repo(paths=["justfile"])
def test_every_smoke_uv_step_is_offline() -> None:
    uv_steps = [ln for ln in _smoke_lines() if ln.startswith("uv ")]
    assert len(uv_steps) == 3
    for step in uv_steps:
        assert "--offline" in step, step
    assert "--no-build-isolation" in uv_steps[0]


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv required")
def test_offline_install_of_a_broken_wheel_fails(tmp_path: Path) -> None:
    wheel = tmp_path / "brokenpkg-1.0-py3-none-any.whl"
    meta = (
        "Metadata-Version: 2.1\nName: brokenpkg\nVersion: 1.0\n"
        "Requires-Dist: bh-l3b2y8-no-such-dist-xyz\n"
    )
    wheel_meta = "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("brokenpkg/__init__.py", "")
        z.writestr("brokenpkg-1.0.dist-info/METADATA", meta)
        z.writestr("brokenpkg-1.0.dist-info/WHEEL", wheel_meta)
        z.writestr("brokenpkg-1.0.dist-info/RECORD", "")
    proc = subprocess.run(
        [
            "uv",
            "run",
            "--offline",
            "--isolated",
            "--no-project",
            "--with",
            str(wheel),
            "python",
            "-c",
            "import brokenpkg",
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=120,
        check=False,
    )
    assert proc.returncode != 0
