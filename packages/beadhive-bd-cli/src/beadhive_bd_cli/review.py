"""The review cohort's ``bd`` ports (bh-bwnys.1; moved out of the root shell by bh-o3xuf).

Beads 1.3 has no gate lookup/resolve route and no state-dimension route, so
:class:`beadhive_core.ReviewCommands`' ``GateOperations`` and ``StateOperations`` ports are always
served over ``bd`` — ``work.gate.lookup`` / ``work.gate.resolve`` and ``work.state.update``.
"""

from __future__ import annotations

import datetime
from typing import Any

from bd_api_v0_client.models import IssueDetails
from beadhive_core import Gate, GateLookupFailed, GateResolveFailed, StateUpdateFailed

from .transport import BdTransport, err_line, names_bead

__all__ = ["CliGateOperations", "CliReviewSession", "CliStateLabels", "CliStateOperations"]


class CliGateOperations:
    """``GateOperations`` over the named ``work.gate.lookup`` / ``work.gate.resolve`` routes.

    Lookup is the same ``bd gate list --limit 0 --all`` read the review-gate selector has always
    used (``--limit 0`` defeats bd's 50-row window, bh-pwi2), narrowed with the anchored
    :func:`~beadhive_bd_cli.transport.names_bead` match (bh-1vvdp). Unlike that selector, a failed
    read raises instead of reading as "no gates", so approve and bounce fail closed on it.
    """

    def __init__(self, bd: BdTransport, main: Any) -> None:
        self._bd = bd
        self._main = main

    def gates_for(self, bead: str) -> list[Gate]:
        rows = self._bd.json(["gate", "list", "--limit", "0", "--all"], self._main)
        if not isinstance(rows, list):
            raise GateLookupFailed("`bd gate list` failed or returned no JSON list")
        return [
            Gate(
                id=str(row.get("id") or ""),
                status=str(row.get("status") or ""),
                description=str(row.get("description") or ""),
                reason=str(row.get("reason") or ""),
                await_type=str(row.get("await_type") or ""),
                close_reason=str(row.get("close_reason") or ""),
                created_at=str(row.get("created_at") or ""),
            )
            for row in rows
            if isinstance(row, dict) and names_bead(row.get("description"), bead)
        ]

    def resolve(self, gate_id: str, *, reason: str, actor: str) -> None:
        args = ["gate", "resolve", gate_id, "--reason", reason]
        result = self._bd.run(args, self._main, actor=actor)
        if result.returncode != 0:
            raise GateResolveFailed(gate_id, result.returncode, err_line(result))


class CliStateOperations:
    """``StateOperations`` over the named ``work.state.update`` route (``bd set-state``)."""

    def __init__(self, bd: BdTransport, main: Any) -> None:
        self._bd = bd
        self._main = main

    def set_state(self, bead: str, dimension: str, value: str, *, reason: str, actor: str) -> None:
        args = ["set-state", bead, f"{dimension}={value}", "--reason", reason]
        result = self._bd.run(args, self._main, actor=actor)
        if result.returncode != 0:
            raise StateUpdateFailed(result.returncode, err_line(result))


class CliStateLabels:
    """``StateLabels`` over ``bd``: the label cache and comment writes
    :class:`beadhive_core.CommentEventStates` records a transition with when ``bd set-state``'s
    child event bead may not be written (bh-vx6qni.4). Streamed like :class:`CliStateOperations`,
    so a refusal reads the same."""

    def __init__(self, bd: BdTransport, main: Any) -> None:
        self._bd = bd
        self._main = main

    def labels(self, bead: str) -> list[str]:
        data = self._bd.json(["show", bead], self._main)
        row = data[0] if isinstance(data, list) and data else data
        if not isinstance(row, dict):
            raise StateUpdateFailed(1, f"could not read {bead}'s labels")
        return [str(label) for label in row.get("labels") or ()]

    def add_label(self, bead: str, label: str, *, actor: str) -> None:
        self._write(["label", "add", bead, label], actor)

    def remove_label(self, bead: str, label: str, *, actor: str) -> None:
        self._write(["label", "remove", bead, label], actor)

    def add_comment(self, bead: str, text: str, *, actor: str) -> None:
        self._write(["comments", "add", bead, text], actor)

    def _write(self, args: list[str], actor: str) -> None:
        result = self._bd.run(args, self._main, actor=actor)
        if result.returncode != 0:
            raise StateUpdateFailed(result.returncode, err_line(result))


class CliReviewSession:
    """The three issue operations :class:`beadhive_core.ReviewCommands` makes through a Beads
    session (``get_issue``, ``update_issue`` for the stale review-label cleanup, ``add_comment``
    for the bounce feedback), served over ``bd`` — the named ``bd`` route of the review cohort
    when ``work.beads.route`` selects it (bh-vx6qni.6).

    It is its own context manager so it drops in where a negotiated ``BeadsSession`` goes. Every
    write is a ``bd`` invocation through the transport, so the open allow-list, the readiness
    warning and the counted event apply to it; a failure raises :class:`RuntimeError`, which the
    core reports as a failed write."""

    def __init__(self, bd: BdTransport, main: Any) -> None:
        self._bd = bd
        self._main = main

    def __enter__(self) -> CliReviewSession:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get_issue(self, bead: str) -> IssueDetails:
        data = self._bd.json(["show", bead], self._main)
        row = data[0] if isinstance(data, list) and data else data
        if not isinstance(row, dict) or not row:
            raise RuntimeError(f"`bd show {bead}` returned no issue")
        epoch = datetime.datetime.fromtimestamp(0, datetime.UTC)
        return IssueDetails(
            id=str(row.get("id") or bead),
            title=str(row.get("title") or ""),
            priority=int(row.get("priority") or 0),
            created_at=epoch,
            updated_at=epoch,
            revision="0",
            status=str(row.get("status") or ""),
            assignee=str(row.get("assignee") or ""),
            labels=[str(label) for label in row.get("labels") or ()],
            close_reason=str(row.get("close_reason") or ""),
        )

    def update_issue(self, bead: str, request: Any) -> None:
        for label in request.patch.remove_labels or ():
            self._write(["label", "remove", bead, str(label)], request.actor)

    def add_comment(self, bead: str, request: Any) -> None:
        self._write(["comments", "add", bead, request.text], request.author)

    def _write(self, args: list[str], actor: Any) -> None:
        result = self._bd.run(args, self._main, actor=str(actor or ""))
        if result.returncode != 0:
            raise RuntimeError(err_line(result) or f"`bd {' '.join(args[:2])}` failed")
