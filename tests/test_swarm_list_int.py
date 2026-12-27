"""The queried swarm list against a real bd: the payload ``bd swarm list --json`` gives
(bh-p09pbu)."""

from __future__ import annotations

import json
import shutil

import pytest

from beadhive_bd_cli.swarms import swarm_list
from beadhive_bd_cli.transport import SubprocessBd
from harness import dolt_containers
from harness.beads import bd, bd_json, own_store_env

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed"),
]


class _Recording(SubprocessBd):
    """The real transport, noting each command, so a fallback cannot pass for the query."""

    calls: list[str]

    def json(self, args, cwd, *, strict=False):
        self.calls.append(args[0])
        return super().json(args, cwd, strict=strict)


def _new(repo, *args: str) -> str:
    return json.loads(bd("create", *args, "--json", cwd=repo, capture=True).stdout)["id"]


def _swarm(repo, epic: str, *args: str) -> str:
    out = bd("swarm", "create", epic, *args, "--force", "--json", cwd=repo, capture=True).stdout
    return json.loads(out)["swarm_id"]


def test_the_query_returns_bds_swarm_list(tmp_path):
    if reason := dolt_containers.unavailable_reason():
        pytest.skip(reason)
    dolt_containers.init_server(tmp_path, "sw")
    reader = _Recording(env=own_store_env())

    def check(read: list[str] = ["sql"]) -> dict:  # noqa: B006 - never mutated
        theirs = bd_json("swarm", "list", cwd=tmp_path)
        reader.calls = []
        mine = swarm_list(reader, tmp_path)
        assert reader.calls == read
        # Keys, their order, value types and row order, as printed.
        assert json.dumps(mine) == json.dumps(theirs)
        return {row["id"]: row for row in mine["swarms"]}

    assert check() == {}

    epic = _new(tmp_path, "--type", "epic", "the epic", "-p", "1")
    done, busy, idle = (_new(tmp_path, t, "--parent", epic) for t in ("done", "busy", "idle"))
    nested = _new(tmp_path, "--type", "epic", "nested", "--parent", epic)
    deep = _new(tmp_path, "grandchild", "--parent", nested)
    stray = _new(tmp_path, "not a child")
    bd("dep", "add", idle, busy, cwd=tmp_path)  # blocked: still one of the total
    bd("dep", "add", stray, epic, "--type", "related", cwd=tmp_path)
    bd("close", done, deep, cwd=tmp_path)
    bd("update", busy, "--status", "in_progress", cwd=tmp_path)
    first = _swarm(tmp_path, epic, "--coordinator", "disp/a")

    row = check()[first]
    assert (row["completed_issues"], row["total_issues"], row["active_issues"]) == (1, 4, 1)

    # A nested epic's own swarm, a finished one (closed, 100%), an epic with no child, a swarm
    # with no epic edge, one tied to a bead that is gone, and other priorities.
    second = _swarm(tmp_path, nested)
    finished = _new(tmp_path, "--type", "epic", "finished", "-p", "0")
    bd("close", _new(tmp_path, "only", "--parent", finished), cwd=tmp_path)
    third = _swarm(tmp_path, finished)
    bd("close", third, "--force", cwd=tmp_path)
    bare = _new(tmp_path, "--type", "molecule", "--mol-type", "swarm", "no epic", "-p", "4")
    childless = _new(tmp_path, "--type", "epic", "childless")
    bd("dep", "add", bare, childless, "--type", "relates-to", cwd=tmp_path)
    lost = _new(tmp_path, "--type", "molecule", "--mol-type", "swarm", "lost")
    unlinked = _new(tmp_path, "--type", "molecule", "--mol-type", "swarm", "unlinked")
    gone = _new(tmp_path, "--type", "epic", "gone")
    bd("dep", "add", lost, gone, "--type", "relates-to", cwd=tmp_path)
    bd("sql", f"DELETE FROM issues WHERE id = '{gone}'", cwd=tmp_path)
    third_of_three = _new(tmp_path, "--type", "epic", "thirds")
    parts = [_new(tmp_path, f"part {n}", "--parent", third_of_three) for n in range(3)]
    bd("close", parts[0], cwd=tmp_path)
    partial = _swarm(tmp_path, third_of_three)

    rows = check()
    assert set(rows) == {first, second, third, bare, lost, unlinked, partial}
    assert rows[third]["status"] == "closed" and rows[third]["progress_percent"] == 100

    # Both planes: an ephemeral child, and an ephemeral swarm over an ephemeral epic.
    wisp_child = _new(tmp_path, "--ephemeral", "wisp child")
    bd("dep", "add", wisp_child, epic, "--type", "parent-child", cwd=tmp_path)
    wisp_epic = _new(tmp_path, "--type", "epic", "--ephemeral", "wisp epic")
    wisp_kid = _new(tmp_path, "--ephemeral", "wisp kid")
    bd("dep", "add", wisp_kid, wisp_epic, "--type", "parent-child", cwd=tmp_path)
    wisp_swarm = _new(
        tmp_path, "--type", "molecule", "--mol-type", "swarm", "--ephemeral", "wisp swarm"
    )
    bd("dep", "add", wisp_swarm, wisp_epic, "--type", "relates-to", cwd=tmp_path)

    rows = check()
    assert rows[first]["total_issues"] == 5

    # One id on both planes: bd picks a record by its own rules, so bd is asked.
    bd(
        "sql",
        "INSERT INTO wisps (id, title, description, design, acceptance_criteria, notes, status, "
        f"issue_type) VALUES ('{busy}', 't', '', '', '', '', 'closed', 'task')",
        cwd=tmp_path,
    )
    check(read=["sql", "swarm"])
    bd("sql", f"DELETE FROM wisps WHERE id = '{busy}'", cwd=tmp_path)

    # Two epics for one swarm: bd takes its first edge, so bd is asked.
    bd("dep", "add", bare, epic, "--type", "relates-to", cwd=tmp_path)
    check(read=["sql", "swarm"])
