"""The gates that may name ONE bead, read without listing every gate (bh-s0g8rw).

Gate identity is description-based, so finding a bead's gates used to mean ``bd gate list`` over
the whole hive, which costs more with every gate the hive has ever had. :func:`candidate_gates`
asks the store for the gates whose description contains the id instead. The query only narrows:
the caller's :func:`~beadhive_bd_cli.transport.names_bead` still decides every row.

**This and** :mod:`beadhive_bd_cli.swarms` **are the places that know bd's tables.** The query
mirrors how bd 1.4.0 to 1.4.2 picks the rows of ``gate list`` (``issueops.ListGates``): gate type
on both planes (``issues`` and
``wisps``, the wisp record winning a shared id), closed rows dropped without ``--all``, templates
and pinned rows kept, ordered by priority, newest first, then id.

A gate missed is worse than a slow command, so every doubt (a failed or timed-out query, an
embedded store, a missing column, another shape) is answered by the listing itself.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

from .transport import _ID_CHARS, BdTransport

__all__ = ["candidate_gates", "listed_gates", "query_args"]

#: The columns read, in ``UNION`` order: what a ``gate list`` row carries that a reader of gates
#: may use. Labels live in another table and are not read.
_COLUMNS = (
    "id",
    "title",
    "description",
    "status",
    "priority",
    "issue_type",
    "assignee",
    "owner",
    "created_by",
    "created_at",
    "updated_at",
    "started_at",
    "closed_at",
    "close_reason",
    "metadata",
    "await_type",
    "await_id",
    "timeout_ns",
    "waiters",
)

#: A row every answer must carry, so that no gates and no answer cannot look alike.
_ANSWERED = "#answered"

_STORED_TIME = re.compile(r"(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)Z?")

#: Keys ``gate list`` prints even when empty (the others are ``omitempty``).
_ALWAYS = frozenset({"id", "title", "priority", "created_at", "updated_at"})


def candidate_gates(bd: BdTransport, bead: Any, cwd: Any, *, include_resolved: bool) -> Any:
    """Gate rows that include every gate naming ``bead``, shaped as ``bd gate list --json`` rows.

    On any doubt the whole listing is read instead (:func:`listed_gates`), so ``None`` means the
    gates could not be read at all."""
    rows = _narrowed(bd, str(bead), cwd, include_resolved)
    if rows is not None:
        return rows
    return listed_gates(bd, cwd, include_resolved=include_resolved)


def listed_gates(bd: BdTransport, cwd: Any, *, include_resolved: bool) -> list[dict] | None:
    """``bd gate list``, or ``None`` when it could not be read (bh-ya4lu5): a failed or timed-out
    command, an answer that is empty, cut off or not JSON, or rows that are not gates.

    ``[]`` is a read that found no gate, spelled ``[]`` or ``null`` by bd. A caller that guards
    on an open gate must not take ``None`` for it."""
    args = ["gate", "list", "--limit", "0"]
    if include_resolved:
        args.append("--all")
    try:
        result = bd.run([*args, "--json"], cwd, capture=True)
        if result.returncode != 0:
            # Optional on a transport: only one that can say why a run failed has it. Root's
            # raises here for an absent bd under strict reads, which is never "no gates".
            if failed := getattr(bd, "failed_read", None):
                failed(result, cwd)
            return None
        rows = json.loads(result.stdout or "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if rows is None:
        return []
    if not isinstance(rows, list) or not all(_is_gate_row(row) for row in rows):
        return None
    return rows


def _is_gate_row(row: Any) -> bool:
    return isinstance(row, dict) and all(
        isinstance(row.get(name), str) and row[name] for name in ("id", "status")
    )


def _query(bead: str, include_resolved: bool) -> str:
    # ``bead`` is made of id characters only (no quote, backslash or wildcard), and INSTR
    # has no pattern language, so nothing needs escaping.
    listed = "issue_type = 'gate'" + ("" if include_resolved else " AND status <> 'closed'")
    where = f"{listed} AND INSTR(LOWER(description), '{bead.lower()}') > 0"
    columns = ", ".join(_COLUMNS)
    marker = ", ".join(
        f"'{_ANSWERED}' AS id" if name == "id" else f"NULL AS {name}" for name in _COLUMNS
    )
    return (
        f"SELECT {columns} FROM issues WHERE {where} AND id NOT IN "
        f"(SELECT id FROM wisps WHERE {listed}) "
        f"UNION ALL SELECT {columns} FROM wisps WHERE {where} "
        f"UNION ALL SELECT {marker} "
        "ORDER BY priority, created_at DESC, id"
    )


def query_args(bead: str, include_resolved: bool) -> list[str] | None:
    """The ``bd`` arguments of the narrow query, ``None`` for an id that cannot be queried."""
    if not re.fullmatch(f"[{_ID_CHARS}]+", bead):
        return None
    return ["sql", _query(bead, include_resolved)]


def _narrowed(bd: BdTransport, bead: str, cwd: Any, include_resolved: bool) -> list[dict] | None:
    """The queried rows, or ``None`` when the answer cannot be trusted."""
    args = query_args(bead, include_resolved)
    if args is None:
        return None
    try:
        answer = bd.json(args, cwd)
        if not isinstance(answer, list):
            return None
        if not all(isinstance(row, dict) and set(row) == set(_COLUMNS) for row in answer):
            return None
        gates = [row for row in answer if row["id"] != _ANSWERED]
        if len(gates) != len(answer) - 1:
            return None
        return [_as_listed(row) for row in gates]
    except Exception:  # noqa: BLE001 - every doubt goes to the listing
        return None


def _time(value: Any) -> str:
    """A stored (UTC) time as ``gate list`` prints it; ``bd sql`` prints either spelling."""
    found = _STORED_TIME.fullmatch(value) if isinstance(value, str) else None
    if not found:
        raise ValueError("gate row with another time shape")
    return f"{found[1]}T{found[2]}Z"


def _as_listed(row: dict) -> dict:
    """``row`` with the keys and value types of a ``gate list`` row. Raises on another shape."""
    for name in ("id", "status", "description"):
        if not isinstance(row[name], str) or not row[name]:
            raise ValueError(f"gate row without a {name}")
    listed = {
        name: row[name] for name in _COLUMNS if name in _ALWAYS or row[name] not in (None, "")
    }
    listed["priority"] = int(listed["priority"])
    for name in ("created_at", "updated_at"):
        listed[name] = _time(listed[name])
    for name in ("started_at", "closed_at"):
        if name in listed:
            listed[name] = _time(listed[name])
    timeout = int(listed.pop("timeout_ns", 0))
    if timeout:
        listed["timeout"] = timeout
    for name in ("metadata", "waiters"):
        value = listed.get(name)
        if isinstance(value, str):
            value = json.loads(value)
        if value:
            listed[name] = value
        else:
            listed.pop(name, None)
    return listed
