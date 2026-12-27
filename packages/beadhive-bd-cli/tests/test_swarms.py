"""The queried swarm list is used only when it can be trusted; otherwise ``bd swarm list``."""

from __future__ import annotations

from pathlib import Path

import pytest

from beadhive_bd_cli.swarms import _ANSWERED, _COLUMNS, swarm_list

LISTED = {"schema_version": 1, "swarms": [{"id": "asked-bd"}]}


def _row(id_: str, **values) -> dict:
    row = dict.fromkeys(_COLUMNS) | {"id": id_, "title": "Swarm: e", "status": "open"}
    return row | {"epic_id": "bh-e", "epic_found": 1, "epic_title": "e"} | values


def _marker(total: int) -> dict:
    return dict.fromkeys(_COLUMNS) | {"id": _ANSWERED, "total": total, "completed": 0}


class _Bd:
    """``bd`` answering the query with ``rows`` (raising it, if it is an exception)."""

    def __init__(self, rows) -> None:
        self.rows = rows
        self.calls: list[tuple[str, bool]] = []

    def json(self, args, cwd, *, strict=False):
        self.calls.append((args[0], strict))
        if args[0] != "sql":
            return LISTED
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows


@pytest.mark.parametrize("swarms", [0, 1, 500])
def test_one_call_however_many_swarms(swarms):
    bd = _Bd([_marker(swarms), *(_row(f"bh-{n}", total=4, completed=1) for n in range(swarms))])

    payload = swarm_list(bd, Path("/hive"))

    assert [call for call, _ in bd.calls] == ["sql"]
    assert payload["schema_version"] == 1 and len(payload["swarms"]) == swarms


def test_an_item_reads_as_bds_does():
    rows = [
        _marker(4),
        _row("bh-1", assignee="disp/a", total=4, completed=4, active=0),
        _row("bh-2", total=3, completed=1, active=2),
        _row("bh-3", epic_found=0, epic_title=None, total=9, completed=9),  # its epic is gone
        _row("bh-4", epic_found="0", total=9),  # the same, with the flag as text
    ]

    first, second, third, fourth = swarm_list(_Bd(rows), Path("/hive"))["swarms"]

    assert list(first) == sorted(first)
    assert (first["coordinator"], first["progress_percent"]) == ("disp/a", 100)
    assert isinstance(first["progress_percent"], int)
    assert second["progress_percent"] == 1 / 3 * 100 and second["active_issues"] == 2
    assert (third["epic_id"], third["epic_title"], third["total_issues"]) == ("bh-e", "", 0)
    assert (fourth["epic_title"], fourth["total_issues"]) == ("", 0)


DOUBTS = {
    "failed": None,
    "raised": RuntimeError("boom"),
    "not-rows": {"error": "table not found: wisps"},
    "no-marker": [],
    "cut-short": [_marker(2), _row("bh-1")],
    "two-markers": [_marker(0), _marker(0)],
    "other-columns": [_marker(0) | {"extra": 1}],
    "two-epics-for-one-swarm": [_marker(2), _row("bh-1"), _row("bh-1", epic_id="bh-f")],
    "an-id-on-both-planes": [_marker(1) | {"completed": 1}, _row("bh-1")],
    "count-not-a-number": [_marker(1), _row("bh-1", total="many")],
}


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("rows", DOUBTS.values(), ids=DOUBTS)
def test_every_doubt_is_answered_by_bd(rows, strict):
    bd = _Bd(rows)

    assert swarm_list(bd, Path("/hive"), strict=strict) == LISTED
    assert bd.calls == [("sql", False), ("swarm", strict)]


def test_bds_envelope_is_left_to_bd(monkeypatch):
    monkeypatch.setenv("BD_JSON_ENVELOPE", "1")
    bd = _Bd([_marker(0)])

    assert swarm_list(bd, Path("/hive")) == LISTED
    assert [call for call, _ in bd.calls] == ["swarm"]
