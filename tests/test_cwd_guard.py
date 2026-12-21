"""The cwd-leak guard (bh-df0ni0.4) catches a changed cwd and restores it."""

from __future__ import annotations

import os
from pathlib import Path

from conftest import check_cwd_unchanged


def test_guard_reports_and_restores_a_planted_leak(tmp_path: Path) -> None:
    before = os.getcwd()
    try:
        os.chdir(tmp_path)
        message = check_cwd_unchanged(before)
        assert message is not None and "leaked a changed cwd" in message
        assert os.getcwd() == before
    finally:
        os.chdir(before)


def test_guard_is_silent_when_cwd_is_unchanged() -> None:
    assert check_cwd_unchanged(os.getcwd()) is None
