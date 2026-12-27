"""One bead's gates by a query instead of the listing (bh-s0g8rw): every doubt is the listing."""

from __future__ import annotations

import json
import sqlite3
import subprocess

import pytest

from beadhive import work_logic
from beadhive_bd_cli import CliGateOperations, CliRoutes
from beadhive_core import GateLookupFailed

#: What the query selects, and the row every answer carries (spelled out: a column that changes
#: has to be changed here too).
COLUMNS = (
    "id title description status priority issue_type assignee owner created_by created_at "
    "updated_at started_at closed_at close_reason metadata await_type await_id timeout_ns waiters"
).split()
ANSWERED = "#answered"


def _row(gate: str, description: str, **values) -> dict:
    row = dict.fromkeys(COLUMNS)
    row.update(
        id=gate,
        title="Gate",
        description=description,
        status="open",
        priority=1,
        issue_type="gate",
        created_at="2026-01-02 03:04:05",
        updated_at="2026-01-02T03:04:05Z",
        metadata="{}",
        timeout_ns=0,
        close_reason="",
    )
    row.update(values)
    return row


def _marker() -> dict:
    return {**dict.fromkeys(COLUMNS), "id": ANSWERED}


class _Bd:
    """A transport answering the query with ``sql`` and the listing with ``listing``."""

    def __init__(self, sql=None, listing=None):
        self.sql, self.listing, self.calls = sql, listing, []

    def json(self, args, cwd, *, strict=False):
        self.calls.append(list(args))
        answer = self.sql if args[0] == "sql" else self.listing
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def run(self, args, cwd, **_kwargs):
        """The listing, read raw; ``None`` is a failed command."""
        self.calls.append([a for a in args if a != "--json"])
        if isinstance(self.listing, BaseException):
            raise self.listing
        failed = self.listing is None
        out = "" if failed else json.dumps(self.listing)
        return subprocess.CompletedProcess(args, int(failed), out, "")


LISTED = [{"id": "g-listed", "status": "open", "description": "blocking x.1"}]


def test_answered_query_is_shaped_like_the_listing_and_skips_it():
    bd = _Bd(
        sql=[
            _row(
                "g1",
                "blocking x.1",
                timeout_ns=60,
                waiters='["a"]',
                metadata='{"k": 1}',
                closed_at="2026-01-03 00:00:00",
            ),
            _marker(),
        ]
    )
    [gate] = CliRoutes(bd, "/hive").gates_naming("x.1", include_resolved=True)
    assert gate == {
        "id": "g1",
        "title": "Gate",
        "description": "blocking x.1",
        "status": "open",
        "priority": 1,
        "issue_type": "gate",
        "created_at": "2026-01-02T03:04:05Z",
        "updated_at": "2026-01-02T03:04:05Z",
        "closed_at": "2026-01-03T00:00:00Z",
        "metadata": {"k": 1},
        "timeout": 60,
        "waiters": ["a"],
    }
    assert [call[0] for call in bd.calls] == ["sql"]


def test_answered_with_no_gates_does_not_list():
    bd = _Bd(sql=[_marker()], listing=LISTED)
    assert CliRoutes(bd, "/hive").gates_naming("x.1") == []
    assert len(bd.calls) == 1


def _without(name: str) -> dict:
    row = _row("g1", "blocking x.1")
    del row[name]
    return row


@pytest.mark.parametrize(
    "answer",
    [
        None,  # failed, timed out (status 124) or unparseable: the transport's answer
        TimeoutError("slow"),
        OSError("no bd"),
        {"error": "'bd sql' is not yet supported in embedded mode"},
        [],  # no marker: not an answer to this query
        [_row("g1", "blocking x.1")],
        [_marker(), _marker()],
        [_without("close_reason"), _marker()],
        [{**_row("g1", "blocking x.1"), "extra": 1}, _marker()],
        ["row", _marker()],
        [_row("g1", "blocking x.1", status=None), _marker()],
        [_row("g1", "blocking x.1", created_at="yesterday"), _marker()],
        [_row("g1", "blocking x.1", metadata="{"), _marker()],
    ],
)
def test_every_doubt_is_answered_by_the_listing(answer):
    bd = _Bd(sql=answer, listing=LISTED)
    assert CliRoutes(bd, "/hive").gates_naming("x.1", include_resolved=True) == LISTED
    assert bd.calls[-1] == ["gate", "list", "--limit", "0", "--all"]


@pytest.mark.parametrize("bead", ["", "x'; DROP TABLE issues; --", "x%", "x\\", "a b", "é-1"])
def test_an_id_with_other_characters_is_never_put_in_a_query(bead):
    bd = _Bd(sql=[_marker()], listing=LISTED)
    CliRoutes(bd, "/hive").gates_naming(bead)
    assert bd.calls == [["gate", "list", "--limit", "0"]]


def test_only_open_gates_are_asked_for_without_include_resolved():
    for resolved in (False, True):
        bd = _Bd(sql=[_marker()])
        CliRoutes(bd, "/hive").gates_naming("Bh-A_b.1", include_resolved=resolved)
        query = bd.calls[0][1]
        assert ("status <> 'closed'" in query) is not resolved
        assert "'bh-a_b.1'" in query and "LIKE" not in query


@pytest.mark.parametrize(
    ("status", "kind", "include_resolved", "found"),
    [
        ("closed", "gate", False, "open"),  # the listing drops the wisp: the issues row stands
        ("open", "task", False, "open"),
        ("open", "task", True, "open"),
        ("closed", "gate", True, None),  # the listed wisp wins, and it names nothing
        ("open", "gate", False, None),
    ],
)
def test_a_wisp_of_the_same_id_hides_a_gate_only_when_it_is_listed_itself(
    status, kind, include_resolved, found
):
    """The query run for real (sqlite reads this SQL) against the two tables."""
    bd = _Bd(sql=[_marker()])
    CliRoutes(bd, "/hive").gates_naming("x.1", include_resolved=include_resolved)
    db = sqlite3.connect(":memory:")
    for table, values in (
        ("issues", _row("g1", "blocking x.1", status="open")),
        ("wisps", _row("g1", "elsewhere", status=status, issue_type=kind)),
    ):
        db.execute(f"CREATE TABLE {table} ({', '.join(COLUMNS)})")
        marks = ", ".join("?" for _ in COLUMNS)
        db.execute(f"INSERT INTO {table} VALUES ({marks})", [values[name] for name in COLUMNS])
    status_at, id_at = COLUMNS.index("status"), COLUMNS.index("id")
    rows = [r for r in db.execute(bd.calls[0][1]) if r[id_at] != ANSWERED]
    assert [r[status_at] for r in rows] == ([found] if found else [])


def test_the_anchored_match_still_decides_what_the_query_returns():
    rows = [_row("g1", "blocking x.1\n"), _row("g10", "blocking x.10\n"), _marker()]
    assert [g.id for g in CliGateOperations(_Bd(sql=rows), "/hive").gates_for("x.1")] == ["g1"]


def test_a_failed_listing_still_refuses(monkeypatch):
    with pytest.raises(GateLookupFailed):
        CliGateOperations(_Bd(), "/hive").gates_for("x.1")
    monkeypatch.setattr(work_logic.bd, "json", lambda *_a, **_k: None)
    monkeypatch.setattr(
        work_logic.bd, "run", lambda args, *_a, **_k: subprocess.CompletedProcess(args, 1, "", "")
    )
    assert work_logic.read_bead_gates("x.1", "/hive", include_resolved=True) is None
    assert work_logic._bead_gates("x.1", "/hive", include_resolved=True) == []
    assert work_logic.gate_listing("/hive", "x.1") is None


def test_both_readers_take_the_query(monkeypatch):
    rows = [_row("g1", "blocking x.1\n"), _marker()]
    calls = []

    def answer(args, cwd, **_kw):
        calls.append(args[0])
        return json.loads(json.dumps(rows))

    monkeypatch.setattr(work_logic.bd, "json", answer)
    assert [g["id"] for g in work_logic._bead_gates("x.1", "/hive")] == ["g1"]
    assert [g["id"] for g in work_logic.gate_listing("/hive", "x.1")] == ["g1"]
    assert calls == ["sql", "sql"]
