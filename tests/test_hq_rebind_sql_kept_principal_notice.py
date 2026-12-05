"""An applied SQL-only-fleet frame rebind tells the operator the frame kept its provisioned
principal (bh-witi14). Fakes only; no network, no wall clock."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from beadhive import hq_operator_settings
from beadhive.cli import app


class _Plane:
    authority_max_duration_s = None

    def __init__(self, moves):
        self.last_kept_principal_moves = moves

    def renew(self, *, expected, operator_key, duration, ceiling, frame=None):
        return "rev1"


def _rebind(monkeypatch, moves, *extra):
    monkeypatch.setattr(hq_operator_settings, "select_plane", lambda _s=None: _Plane(moves))
    monkeypatch.delenv("BH_HQ_AUTHORITY_MAX_DURATION", raising=False)
    monkeypatch.delenv("BH_HQ_OPERATOR_SETTINGS", raising=False)
    return CliRunner().invoke(
        app, ["hq", "authority", "rebind", "--confirm", "--operator-key", "k", *extra]
    )


def test_a_kept_principal_move_prints_the_stderr_reminder(monkeypatch):
    moves = [{"slot": "active", "principal_before": "a", "principal_after": "b"}]
    result = _rebind(monkeypatch, moves, "--frame", "frame-0")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout.splitlines()[-1]) == {"revision": "rev1"}
    assert "keeps its provisioned principal" in result.stderr
    assert "active a -> b" in result.stderr
    assert "hq.route: api only against hq-service v0.1.9 or later" in result.stderr
    assert "keeps its provisioned" not in result.stdout


@pytest.mark.parametrize(("moves", "extra"), [([], ("--frame", "frame-0")), ([{"slot": "x"}], ())])
def test_no_reminder_without_a_move_or_without_a_frame(monkeypatch, moves, extra):
    result = _rebind(monkeypatch, moves, *extra)
    assert result.exit_code == 0, result.output
    assert "provisioned principal" not in result.stderr
