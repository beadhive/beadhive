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
def test_compare_live_unreadable_config_still_informational_rc0(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    result = _run(home, "--compare-live")

    assert result.returncode == 0, result.stderr
    assert "does not gate" in result.stdout


def _compare_live_main(monkeypatch: pytest.MonkeyPatch, stub, *argv: str) -> tuple[int, str]:
    import contextlib
    import io

    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import generate_attest_catalog_snapshot as gen
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    monkeypatch.setattr(gen, "live_attest", stub)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = gen.main(list(argv))
    return rc, out.getvalue()


@pytest.mark.reads_repo(paths=["**"])
def test_compare_live_reports_stale_snapshot_without_gating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from beadhive.modules.config.contracts import AttestConfig

    stale = AttestConfig.model_validate({"drift_check": "x", "keys": []})
    rc, out = _compare_live_main(monkeypatch, lambda: stale, "--compare-live")

    assert rc == 0
    assert "does not gate" in out
    assert "differs from the live catalog" in out
