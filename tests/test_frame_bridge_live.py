"""Hermetic real-process validation for host daemon to installed Frame Bridge."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

import pytest
from tests.harness import frame_bridge_live as live

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "harness" / "frame_bridge_live.py"

pytestmark = [pytest.mark.integration, pytest.mark.dolt_server]


linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="fixed listeners require a network namespace"
)


def _run_live(root: Path, *forced: str) -> str:
    """Run the real-process harness, check its report, and return how the reconnect went."""
    if shutil.which("unshare") is None or shutil.which("ip") is None:
        pytest.skip("network namespace tools are unavailable")
    # No timeout: every wait in the harness ends with the event it waits for or with the exit of
    # the process that owes it, so only a real hang is left, and pytest-timeout (the suite's
    # backstop) reports that with this child's inherited stderr, whose last line names the wait.
    completed = subprocess.run(
        [
            "unshare",
            "--user",
            "--map-root-user",
            "--net",
            sys.executable,
            str(HARNESS),
            str(root),
            str(Path(sys.executable).parent),
            *forced,
        ],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        check=False,
    )
    assert completed.returncode == 0, "see the harness's traceback and log tails on stderr"
    report = json.loads(completed.stdout.strip())
    (delivery,) = [item for item in report["coverage"] if item.startswith(live.RESUMED)]
    assert report == {
        "status": "ok",
        "contractVersion": "gateway.v1",
        "coverage": [
            delivery,
            "authenticated discovery",
            "credential failure",
            "health",
            "process/socket/credential/temp-state cleanup",
            "redacted snapshot",
            "revision-checked refresh",
            "secret redaction",
        ],
    }
    return delivery


@linux_only
def test_authenticated_daemon_to_installed_frame_bridge_real_process_path(tmp_path: Path) -> None:
    delivery = _run_live(tmp_path)
    if delivery != live.RESUMED:
        warnings.warn(f"this run did not prove same-epoch resume: {delivery}", stacklevel=1)


@linux_only
@pytest.mark.parametrize("answer", [live.CONTROL_EVENT, live.STALE_CURSOR])
def test_reconnect_recovers_by_resnapshot_after_a_failed_export(
    tmp_path: Path, answer: str
) -> None:
    """One forced ``bd export`` failure starts a new epoch; both legal answers to it recover."""
    assert _run_live(tmp_path, answer) == live.RECOVERED.format(answer)


def test_setup_budget_derives_from_shared_test_timeout() -> None:
    assert live.setup_budget_seconds({"BH_TEST_TIMEOUT_SECONDS": "2400"}) == 2400.0
    assert live.setup_budget_seconds({}) == live.DEFAULT_TEST_BUDGET_SECONDS
    assert live.setup_budget_seconds({"BH_TEST_TIMEOUT_SECONDS": "junk"}) == 900.0
    assert live.setup_budget_seconds({"BH_TEST_TIMEOUT_SECONDS": "0"}) == 900.0


def test_setup_step_timeout_reports_budget_diagnostic(tmp_path: Path) -> None:
    env = {"BH_TEST_TIMEOUT_SECONDS": "0.05", "PATH": "/usr/bin:/bin"}
    with pytest.raises(RuntimeError, match="shared test budget of 0.05s"):
        live._run("sleep", "5", cwd=tmp_path, env=env)
