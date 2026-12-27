"""``bh plan status`` costs the same bd calls for any number of molecules (bh-p09pbu)."""

from __future__ import annotations

import json
import subprocess

import pytest

from beadhive import bd, plan, registry

#: The query's answer as the store prints it: its columns, and the row that counts the swarms.
COLUMNS = ("id", "title", "status", "assignee", "priority", "created_at", "epic_id")
COLUMNS += ("epic_found", "epic_title", "total", "completed", "active")


def _rows(swarms: int) -> list[dict]:
    rows = [dict.fromkeys(COLUMNS) | {"id": "#answered", "total": swarms, "completed": 0}]
    for n in range(swarms):
        row = dict.fromkeys(COLUMNS) | {"id": f"bh-s{n}", "epic_id": f"bh-e{n}"}
        rows.append(row | {"epic_found": 1, "epic_title": f"epic {n}", "total": 2, "completed": 1})
    return rows


@pytest.mark.parametrize("swarms", [1, 500])
def test_plan_status_asks_bd_the_same_for_any_number_of_swarms(
    monkeypatch, tmp_path, capsys, swarms
):
    calls = []

    def run(args, cwd, *_args, **_kwargs):
        calls.append(args[0])
        out = _rows(swarms) if args[0] == "sql" else []
        return subprocess.CompletedProcess(args, 0, json.dumps(out), "")

    monkeypatch.setattr(bd, "run", run)
    (tmp_path / "config.yaml").write_text("providers: [github]\n")
    monkeypatch.setenv("BH_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(registry, "hive_dir_for", lambda cfg, hive: tmp_path)

    plan.status(epic=None, hive="")

    assert calls == ["sql", "list"]  # the swarms, then their kickoff states
    out = capsys.readouterr().out.splitlines()
    assert len(out) == swarms and out[0] == "  bh-e0  epic 0  1/2  kickoff=—"
