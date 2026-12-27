"""Every swarm with its epic and progress, read without asking ``bd`` once per swarm (bh-p09pbu).

``bd swarm list`` looks each swarm up on its own (its epic, the epic's dependents, then each
dependent's dependencies), which costs about a tenth of a second per swarm the hive has ever had.
:func:`swarm_list` asks the store for the same rows in one query.

**This mirrors bd 1.3.4 to 1.4.2** (``cmd/bd/swarm.go``: ``swarmListCmd``, ``getSwarmStatus``,
``getEpicChildren``), and with :mod:`beadhive_bd_cli.gates` is what knows bd's tables:

* A swarm is a row of ``issues`` or ``wisps`` with ``mol_type = 'swarm'``, closed ones included.
  Order: priority, newest first, then id.
* Its epic is the target of its ``relates-to`` edge, looked up in ``issues`` before ``wisps``.
  With no such row the id is kept and the title and counts are empty.
* The epic's children are the rows that hold a ``parent-child`` edge onto it in their own plane's
  table. All of them count, closed ones and nested epics included, and only direct ones.

A list cut short is worse than a slow command, so every doubt (a failed query, an embedded store,
a missing column, a row count that does not add up, an id stored on both planes, two epics for one
swarm) is answered by
``bd swarm list`` itself.
"""

from __future__ import annotations

import os
from typing import Any

from .transport import BdTransport

__all__ = ["swarm_list"]

#: The columns read, in ``UNION`` order.
_COLUMNS = (
    "id",
    "title",
    "status",
    "assignee",
    "priority",
    "created_at",
    "epic_id",
    "epic_found",
    "epic_title",
    "total",
    "completed",
    "active",
)

#: The row every answer must carry. Its ``total`` is the number of swarms the answer must hold,
#: and its ``completed`` the number of ids stored on both planes, which must be none: bd then picks
#: one record by rules these joins do not repeat.
_ANSWERED = "#answered"

_TARGET = "COALESCE(depends_on_issue_id, depends_on_wisp_id, depends_on_external)"

#: Each plane's rows and the table holding their edges.
_PLANES = (("issues", "dependencies", "FALSE"), ("wisps", "wisp_dependencies", "TRUE"))


def _query() -> str:
    # One plain join per plane: a ``NOT IN (SELECT id FROM wisps)`` here costs most of a second.
    swarms = " UNION ALL ".join(
        f"SELECT id, title, status, assignee, priority, created_at, {wisp} AS wisp_plane "
        f"FROM {table} WHERE mol_type = 'swarm'"
        for table, _edges, wisp in _PLANES
    )
    edges = " UNION ALL ".join(
        f"SELECT issue_id, {_TARGET} AS epic, {wisp} AS wisp_plane FROM {table} "
        "WHERE type = 'relates-to'"
        for _rows, table, wisp in _PLANES
    )
    children = " UNION ALL ".join(
        f"SELECT {rows}.id AS child, {_TARGET} AS epic, {rows}.status AS status "
        f"FROM {table} JOIN {rows} ON {rows}.id = {table}.issue_id "
        f"WHERE {table}.type = 'parent-child'"
        for rows, table, _wisp in _PLANES
    )
    counts = (
        "SELECT epic, COUNT(DISTINCT child) AS total, "
        "COUNT(DISTINCT CASE WHEN status = 'closed' THEN child END) AS completed, "
        "COUNT(DISTINCT CASE WHEN status = 'in_progress' THEN child END) AS active "
        f"FROM ({children}) AS children GROUP BY epic"
    )
    checks = {
        "id": f"'{_ANSWERED}'",
        "total": f"(SELECT COUNT(*) FROM ({swarms}) AS every)",
        "completed": "(SELECT COUNT(*) FROM wisps JOIN issues ON issues.id = wisps.id)",
    }
    marker = ", ".join(f"{checks.get(name, 'NULL')} AS {name}" for name in _COLUMNS)
    return (
        "SELECT s.id AS id, s.title AS title, s.status AS status, s.assignee AS assignee, "
        "s.priority AS priority, s.created_at AS created_at, r.epic AS epic_id, "
        "i.id IS NOT NULL OR w.id IS NOT NULL AS epic_found, "
        "CASE WHEN i.id IS NOT NULL THEN i.title ELSE w.title END AS epic_title, "
        "c.total AS total, c.completed AS completed, c.active AS active "
        f"FROM ({swarms}) AS s "
        f"LEFT JOIN ({edges}) AS r ON r.issue_id = s.id AND r.wisp_plane = s.wisp_plane "
        "LEFT JOIN issues AS i ON i.id = r.epic "
        "LEFT JOIN wisps AS w ON w.id = r.epic "
        f"LEFT JOIN ({counts}) AS c ON c.epic = r.epic "
        f"UNION ALL SELECT {marker} "
        "ORDER BY priority, created_at DESC, id"
    )


def _item(row: dict) -> dict:
    """One ``swarms`` entry, with bd's keys in bd's order (it prints them sorted)."""
    found = bool(int(row["epic_found"]))  # a text "0" is not found
    total, completed, active = (
        int(row[name] or 0) if found else 0 for name in ("total", "completed", "active")
    )
    progress = completed / total * 100 if total else 0.0
    return {
        "active_issues": active,
        "completed_issues": completed,
        "coordinator": row["assignee"] or "",
        "epic_id": row["epic_id"] or "",
        "epic_title": (row["epic_title"] or "") if found else "",
        "id": row["id"],
        # bd prints a whole percentage without a fraction, which reads back as an integer.
        "progress_percent": int(progress) if progress.is_integer() else progress,
        "status": row["status"] or "",
        "title": row["title"] or "",
        "total_issues": total,
    }


def _queried(bd: BdTransport, cwd: Any) -> dict | None:
    """``bd swarm list --json``'s payload from the store, or ``None`` when it cannot be trusted."""
    if os.environ.get("BD_JSON_ENVELOPE") == "1":  # bd wraps its payload differently then
        return None
    try:
        answer = bd.json(["sql", _query()], cwd)
        if not isinstance(answer, list):
            return None
        if not all(isinstance(row, dict) and set(row) == set(_COLUMNS) for row in answer):
            return None
        markers = [row for row in answer if row["id"] == _ANSWERED]
        rows = [row for row in answer if row["id"] != _ANSWERED]
        if len(markers) != 1:
            return None
        if int(markers[0]["total"]) != len(rows) or int(markers[0]["completed"]) != 0:
            return None
        if len({row["id"] for row in rows}) != len(rows):  # bd takes the first epic edge
            return None
        return {"schema_version": 1, "swarms": [_item(row) for row in rows]}
    except Exception:  # noqa: BLE001 - every doubt goes to bd
        return None


def swarm_list(bd: BdTransport, cwd: Any, *, strict: bool = False) -> Any:
    """``bd swarm list --json``'s payload, or ``None`` when it could not be read."""
    payload = _queried(bd, cwd)
    if payload is not None:
        return payload
    if strict:
        return bd.json(["swarm", "list"], cwd, strict=True)
    return bd.json(["swarm", "list"], cwd)
