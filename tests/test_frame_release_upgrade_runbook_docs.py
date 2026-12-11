"""Pin the documented active-rotation sequence of the frame release upgrade runbook.

bh-6ogc3: step 1 must not ask for a heartbeat-report from the new environment.
bh-gj9le: provision advances the runtime HEAD, so the operator must check, re-plan at the
post-provision head, review and only then apply; the pre-provision plan is never applied.
"""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(paths=["docs/design/frame-release-upgrade-runbook.md"])

RUNBOOK = Path(__file__).resolve().parents[1] / "docs/design/frame-release-upgrade-runbook.md"


def _active_section() -> str:
    text = RUNBOOK.read_text()
    start = text.index("## Active frame release rotation")
    end = text.index("\n## ", start + 1)
    return text[start:end]


def _step(section: str, number: int) -> str:
    match = re.search(rf"^{number}\. \*\*.*?(?=^\d+\. \*\*|\Z)", section, re.S | re.M)
    assert match, f"active rotation step {number} missing"
    return match[0]


def test_step_one_does_not_run_heartbeat_report_from_the_new_environment():
    step = _step(_active_section(), 1)
    assert "Do **not** run `bh host heartbeat-report`" in step
    assert "bh host release-upgrade check" in step
    assert "heartbeat-report --free-sessions 0" not in step


def test_provision_precedes_check_replan_review_apply():
    section = _active_section()
    step6, step7 = _step(section, 6), _step(section, 7)
    step6, step7 = " ".join(step6.split()), " ".join(step7.split())
    assert "advances the runtime HEAD" in step6
    order = [
        step7.index(marker)
        for marker in (
            "bh host release-upgrade check",
            "Re-run `plan`",
            "Review the re-plan",
            "run action `apply` with the re-plan",
        )
    ]
    assert order == sorted(order)
    assert "--expected-revision <post-provision-head>" in step7
    assert "<re-plan-digest>" in step7


def test_pre_provision_plan_is_never_applied_with_the_same_arguments():
    text = RUNBOOK.read_text()
    assert "same arguments" not in text
    assert "Repeat the same plan arguments" not in text
    assert "<reviewed-plan-digest> --operator-key" not in _active_section()
