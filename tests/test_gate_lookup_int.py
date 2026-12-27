"""The narrowed gate query against a real bd: the rows ``bd gate list`` would give (bh-s0g8rw)."""

from __future__ import annotations

import json
import shutil

import pytest

from beadhive_bd_cli.gates import candidate_gates
from beadhive_bd_cli.transport import SubprocessBd, names_bead
from harness import dolt_containers
from harness.beads import bd, bd_json, own_store_env

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed"),
]

#: ``gate list`` keys the query does not read; no reader of a gate uses them.
UNREAD = {
    "ephemeral",
    "is_template",
    "labels",
    "no_history",
    "pinned",
    "storage_class",
    "wisp_type",
}


class _Recording(SubprocessBd):
    """The real transport, noting each command, so a fallback cannot pass for the query."""

    calls: list[str]

    def json(self, args, cwd, *, strict=False):
        self.calls.append(args[0])
        return super().json(args, cwd, strict=strict)


def _new(repo, *args: str) -> str:
    return json.loads(bd("create", *args, "--json", cwd=repo, capture=True).stdout)["id"]


def _gate(repo, *args: str) -> str:
    out = bd("gate", "create", *args, "--json", cwd=repo, capture=True).stdout
    return json.loads(out)["id"]


def _named(rows: list, bead: str) -> list:
    return [row for row in rows if names_bead(row.get("description"), bead)]


def test_the_query_returns_the_listings_rows_in_its_order(tmp_path):
    if reason := dolt_containers.unavailable_reason():
        pytest.skip(reason)
    dolt_containers.init_server(tmp_path, "gl")
    reader = _Recording(env=own_store_env())

    def check(bead: str) -> list:
        for resolved in (False, True):
            listing = bd_json(
                "gate", "list", "--limit", "0", *(["--all"] if resolved else []), cwd=tmp_path
            )
            reader.calls = []
            rows = candidate_gates(reader, bead, tmp_path, include_resolved=resolved)
            assert reader.calls == ["sql"], "the query was not answered"
            expected = [
                {k: v for k, v in row.items() if k not in UNREAD} for row in _named(listing, bead)
            ]
            assert _named(rows, bead) == expected
        return expected

    bead = _new(tmp_path, "work")
    assert check(bead) == []

    # Seen by the read that follows the write.
    blocking = _gate(tmp_path, "--blocks", bead, "--reason", "bh:review " + "a" * 40)
    assert [g["id"] for g in check(bead)] == [blocking]
    resolved = _gate(
        tmp_path, "--blocks", bead, "--type", "gh:pr", "--await-id", "7", "--timeout", "1h"
    )
    bd("gate", "resolve", resolved, "--reason", "approved by rev/x", cwd=tmp_path)
    bd("update", resolved, "--metadata", '{"k": [1]}', cwd=tmp_path)
    bd("gate", "add-waiter", blocking, "dev/a", cwd=tmp_path)

    # No dependency edge (a batch member, an epic), both planes, another priority, a sibling id.
    edgeless = _new(tmp_path, "--type", "gate", "-p", "0", "batch", "-d", f"review x {bead} y")
    wisp = _new(tmp_path, "--type", "gate", "--ephemeral", "wisp", "-d", f"Gate for {bead} (wisp)")
    working = _new(tmp_path, "--type", "gate", "-p", "3", "busy", "-d", f"blocking {bead.upper()}")
    bd("update", working, "--status", "in_progress", cwd=tmp_path)
    sibling = _new(tmp_path, "--type", "gate", "other", "-d", f"blocking {bead}0")

    found = [g["id"] for g in check(bead)]
    assert set(found) == {blocking, resolved, edgeless, wisp, working}
    assert sibling not in found
    assert [g["id"] for g in check(f"{bead}0")] == [sibling]

    # One id on both planes: the listing filters each table first, then the wisp wins.
    bd(
        "sql",
        "INSERT INTO wisps (id, title, description, design, acceptance_criteria, notes, status, "
        f"issue_type) VALUES ('{blocking}', 't', 'elsewhere', '', '', '', 'closed', 'gate')",
        cwd=tmp_path,
    )
    check(bead)
    assert blocking in [
        g["id"] for g in candidate_gates(reader, bead, tmp_path, include_resolved=False)
    ]
