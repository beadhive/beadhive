"""Regression coverage for the hermetic installed/current parity probe."""

from __future__ import annotations

import asyncio
import importlib.util
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "demo_live_ingress_matrix.py"
SPEC = importlib.util.spec_from_file_location("demo_live_ingress_matrix", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
demo_live_ingress_matrix = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(demo_live_ingress_matrix)


@pytest.mark.integration
def test_parity_does_not_require_venv_or_ensurepip(tmp_path) -> None:
    real_python = sys.executable
    python_without_venv = tmp_path / "python-without-venv"
    python_without_venv.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-m" ] && '
        '{ [ "$2" = "venv" ] || [ "$2" = "ensurepip" ]; }; then\n'
        '  echo "venv/ensurepip unavailable" >&2\n'
        "  exit 86\n"
        "fi\n"
        f'exec {shlex.quote(real_python)} "$@"\n'
    )
    python_without_venv.chmod(0o755)
    for module in ("venv", "ensurepip"):
        unavailable = subprocess.run(
            [python_without_venv, "-m", module, tmp_path / "must-not-exist"],
            capture_output=True,
            text=True,
        )
        assert unavailable.returncode == 86
        assert "venv/ensurepip unavailable" in unavailable.stderr

    parity_root = tmp_path / "parity"
    parity_root.mkdir()
    result = demo_live_ingress_matrix.parity(
        parity_root, python_executable=str(python_without_venv)
    )

    assert result["commit_sha"]
    assert result["feature_probes"] == [
        "work-loop-baml-required",
        "role-baml-required",
    ]
    assert result["install_method"].startswith("manual isolated bin/site")
    assert not (tmp_path / "must-not-exist").exists()


@pytest.mark.reads_repo(paths=["pyproject.toml"])
def test_wheel_packages_cover_backfill_libraries_and_the_vendored_plugin_extras() -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    names = {Path(p).name for p in demo_live_ingress_matrix.wheel_packages(pyproject)}

    assert {"beadhive", "beadlog", "beadlog_sources", "beadhive_backfill"} <= names
    # bh-lrs9v: the github/xtdb plugin packages ship in the wheel (the extras add only psycopg /
    # githubkit), so the installed-parity site must carry them too.
    assert {"beadhive_tracker_github", "beadhive_beadlog_xtdb", "beadlog_xtdb"} <= names


@pytest.mark.parametrize(
    "variant",
    [{}, {"cancel": True}, {"degraded": True}],
    ids=["harvest", "cancel", "degraded-journal"],
)
def test_work_attempt_drives_one_seat_through_the_loops_runtime_seam(tmp_path, variant) -> None:
    """bh-udk65 guard. bh-03rvd reshaped `loop.in_flight` (opaque `InFlight` handles) and this
    demo broke unnoticed: the per-bead gate never runs the ~1-minute demos key. Running the
    SHIPPED `work_attempt` cells here — each a few hundred milliseconds against a fixture seat —
    puts every seam the demo reads (`in_flight`, `runtime.run_for`, `runtime.cancel`, the run
    journal) in the ordinary suite, with the demo's own assertions as the oracle."""
    (tmp_path / "instructions.md").write_text("fixture")
    artifact = demo_live_ingress_matrix.fixture(tmp_path, "codex")

    result = asyncio.run(
        demo_live_ingress_matrix.work_attempt(tmp_path, artifact, "guard", **variant)
    )

    assert result["run_id"]
    if variant.get("cancel"):
        assert result["cancelled"] is True
    else:
        assert result["final_seat_runs"] == 1
