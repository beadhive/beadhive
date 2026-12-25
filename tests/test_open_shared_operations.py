"""``open`` + ``work.integration.mode: shared``: the bd writes a non-writer may make to submit,
review and land (bh-vx6qni.4) — review-gate create, gate resolve and commit linkage.

One test (or parametrized test) per row of the bead's outcome table; the frame-ref merge rows
are also proved against real bd and Dolt in ``tests/test_open_shared_gates_int.py``. Fakes only:
bd records its calls and never runs, no hive, no network; this host's ``host.yaml``, trust
profile and readiness log are scratch, and no clock is read.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from beadhive import (
    bd,
    engine,
    fence_data,
    frame_eligibility,
    frame_merge,
    git_linkage,
    guard,
    trust_profiles,
    write_policy,
)
from beadhive.frame_merge import Status
from beadhive.writer_adopt import WriterRow
from test_frame_merge import FakeNode, _merge, writer  # noqa: F401 - the writer fixture

PREFIX = "os"
ME = "frame-me"
WRITER = "frame-w"
SHA = "0123abc"

#: What the lifecycle runs, by row (``beadhive_bd_cli`` routes).
REVIEW_GATE = [
    "gate",
    "create",
    "--blocks",
    "os-1",
    "--type",
    "human",
    "--reason",
    f"bh:review {SHA}",
]
GATE_RESOLVE = ["gate", "resolve", "os-g1", "--reason", "approved"]
LINKAGE = ["update", "os-1", "--set-metadata", f'git.commits=["{SHA}"]']
SHARED_WRITES = {"review-gate": REVIEW_GATE, "gate-resolve": GATE_RESOLVE, "linkage": LINKAGE}

HELD = write_policy.OffPrimary(PREFIX, WRITER, ME, True)
HELD_LEASE = write_policy.OffPrimary(PREFIX, WRITER, ME, False)
#: A released lease (a tombstone names nobody) / a ``bh_writer`` that names no frame.
RELEASED = write_policy.OffPrimary(PREFIX, "", ME, False)
UNNAMED = write_policy.OffPrimary(PREFIX, "", ME, True)

TODAY = (
    "is outside the operations open allows off the primary "
    "(comment, label, note, status, dependency, claim, close)"
)


def _policy(name: str) -> write_policy.EffectivePolicy:
    return write_policy.EffectivePolicy(name=name, profile="open", resolved=name, hive=PREFIX)


def _entry(mode: str | None) -> dict:
    entry: dict = {"prefix": PREFIX}
    if mode is not None:
        entry["work"] = {"integration": {"mode": mode}}
    return entry


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    write_policy.reset_warned()
    fence_data.reset_probe_cache()
    events = tmp_path / "readiness.jsonl"
    monkeypatch.setattr(write_policy, "_events_path", lambda: events)
    monkeypatch.setattr(write_policy, "_host_settings", dict)
    monkeypatch.setattr(write_policy, "_fleet_settings", dict)
    monkeypatch.setattr(write_policy, "_safe_cfg", dict)
    monkeypatch.setattr(
        write_policy, "trust_profile", lambda *_a, **_k: trust_profiles.resolve("open")
    )
    yield events
    write_policy.reset_warned()
    fence_data.reset_probe_cache()


@pytest.fixture
def replica(tmp_path, monkeypatch):
    """A non-writer replica: ``set(policy, mode, where)`` picks its open context (``None``: this
    host is the writer). bd records its calls and never runs; the hive's ``issue_id_mode`` is
    bd's default (hash ids) unless a test sets ``id_mode``."""
    hive = tmp_path / "hive"
    hive.mkdir()
    subprocess.run(["git", "init", "-q", str(hive)], check=True)
    calls, roles = [], []
    state = {"id_mode": ""}
    monkeypatch.setattr(
        bd,
        "_run",
        lambda cmd, **k: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    monkeypatch.setattr(engine, "_id_mode", lambda _cwd: state["id_mode"])
    monkeypatch.setattr(
        fence_data, "ensure_replica_ident", lambda d, **k: roles.append(k.get("role")) or None
    )

    def set_replica(policy="open", mode="shared", where=HELD):
        open_write = (
            write_policy.OpenWrite(_policy(policy), where, _entry(mode))
            if where is not None and policy == "open"
            else None
        )
        monkeypatch.setattr(write_policy, "open_write", lambda *_a, **_k: open_write)
        return hive

    set_replica.calls, set_replica.roles, set_replica.state = calls, roles, state
    return set_replica


def _invoke(hive: Path, args):
    return engine.BdEngine().invoke(args, cwd=hive, capture=True)


# ---- the operations -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "kind"),
    [
        (REVIEW_GATE, "review-gate"),
        (["gate", "create", "--blocks=os-1", "--reason=bh:review 0123abcdef"], "review-gate"),
        (["gate", "create", "--blocks", "os-1", "--reason", "review 0123abc"], "review-gate"),
        (["gate", "create", "--blocks", "os-1", "--reason", "kickoff os-9"], "other"),
        (["gate", "create", "--blocks", "os-1", "--reason", "security: hold"], "other"),
        (["gate", "create", "--type", "human", "--reason", f"bh:review {SHA}"], "other"),
        (GATE_RESOLVE, "gate-resolve"),
        (["gate", "resolve", "os-g1"], "gate-resolve"),
        (["gate", "list"], "other"),
        (LINKAGE, "commit-linkage"),
        (["update", "os-1", f'--set-metadata=git.commits=["{SHA}"]', "--json"], "commit-linkage"),
        (["update", "os-1", "--set-metadata", f"git.landed_tip={SHA}"], "commit-linkage"),
        (["update", "os-1", "--set-metadata", "bh.outcome.s1=x"], "other"),
        (["update", "os-1", "--set-metadata", "git.commits=[]", "--status", "open"], "other"),
        (["update", "os-1", "--set-metadata", "git.commits=[]", "--set-metadata", "x=1"], "other"),
        (["update", "os-1", "--metadata", '{"git.commits": "[]"}'], "other"),
        (["update", "os-1", "--title", "t"], "other"),
    ],
)
def test_classify_the_shared_operations(args, kind):
    assert write_policy.classify(args).kind == kind


def test_the_linkage_keys_are_the_ones_the_lifecycle_writes():
    assert write_policy.COMMIT_LINKAGE_KEYS == (
        git_linkage.METADATA_KEY,
        git_linkage.LANDED_TIP_KEY,
    )


# ---- row: not open, or open + local; non-writer; any lease -> refused exactly as today ------


@pytest.mark.parametrize("write", sorted(SHARED_WRITES))
@pytest.mark.parametrize("mode", ["local", None])
def test_open_local_refuses_the_shared_writes_exactly_as_today(replica, mode, write):
    hive = replica("open", mode)
    args = SHARED_WRITES[write]
    result = _invoke(hive, args)
    assert result.returncode == 1 and replica.calls == []
    assert TODAY in result.stderr
    assert result.stderr == f"bh: {write_policy.open_refusal(args, HELD)}\n"  # the old text


@pytest.mark.parametrize("write", sorted(SHARED_WRITES))
@pytest.mark.parametrize("name", ["fenced", "forward"])
def test_any_other_policy_refuses_the_shared_writes_as_any_other_write(monkeypatch, name, write):
    """Under ``fenced`` / ``forward`` the engine has no open context: the passthrough guard
    refuses a non-writer's gate and linkage writes exactly as it refuses every other write,
    whatever the mode."""
    cut_over = (PREFIX, ME, WriterRow(WRITER, 4))
    monkeypatch.setattr(guard, "forward_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "writer_state", lambda *_a, **_k: cut_over)
    monkeypatch.setattr(write_policy, "for_dir", lambda *_a, **_k: _policy(name))
    cfg = {"managed_repos": [_entry("shared")]}
    refusal = guard.bd_write_refusal(SHARED_WRITES[write], "/x", cfg=cfg)
    assert refusal and refusal == guard.bd_write_refusal(["delete", "os-1"], "/x", cfg=cfg)
    assert refusal == guard.writer_refusal(cut_over)


# ---- row: any policy, the writer -> unchanged -----------------------------------------------


@pytest.mark.parametrize("policy", ["open", "fenced", "forward"])
@pytest.mark.parametrize("mode", ["shared", "local"])
def test_the_writer_runs_every_write_unchanged(replica, capsys, policy, mode):
    hive = replica(policy, mode, where=None)  # off_primary: None, this host is the writer
    for args in (*SHARED_WRITES.values(), ["create", "t"], ["update", "os-1", "--title", "t"]):
        assert _invoke(hive, args).returncode == 0
    assert len(replica.calls) == len(SHARED_WRITES) + 2
    assert replica.roles == ["replica"] * len(replica.calls)  # never the branch role
    assert "⚠" not in capsys.readouterr().err


# ---- rows: open + shared, a bound non-writer, the hive held by another frame ----------------


@pytest.mark.parametrize("where", [HELD, HELD_LEASE], ids=["cut-over", "lease-gated"])
def test_open_shared_lets_a_non_writer_open_a_review_gate_with_one_warning(
    replica, capsys, _isolated, where
):
    hive = replica("open", "shared", where)
    assert _invoke(hive, REVIEW_GATE).returncode == 0
    assert _invoke(hive, LINKAGE).returncode == 0  # same command: no second warning
    assert len(replica.calls) == 2 and replica.calls[0][-len(REVIEW_GATE) :] == REVIEW_GATE
    assert replica.roles == ["branch" if where.cut_over else "replica"] * 2
    err = capsys.readouterr().err
    assert err.count("⚠ os: write policy open with work.integration.mode shared") == 1
    assert "Accepted merge risk" in err and "refs/dolt/frame/frame-me" in err
    [event] = [json.loads(line) for line in _isolated.read_text().splitlines()]
    assert (event["integration"], event["verb"], event["writer"]) == ("shared", "bd gate", WRITER)


@pytest.mark.parametrize(
    ("id_mode", "why"),
    [("counter", "issue_id_mode is counter"), (None, "issue_id_mode cannot be read")],
)
def test_a_review_gate_needs_hash_ids(replica, id_mode, why):
    hive = replica("open", "shared")
    replica.state["id_mode"] = id_mode
    result = _invoke(hive, REVIEW_GATE)
    assert result.returncode == 1 and replica.calls == []
    assert why in result.stderr and "bh-xwy5x" in result.stderr
    assert "`bd gate create`" in result.stderr and f"hq why {PREFIX}" in result.stderr
    replica.state["id_mode"] = "hash"
    assert _invoke(hive, REVIEW_GATE).returncode == 0


@pytest.mark.parametrize(
    "args",
    [GATE_RESOLVE, ["gate", "resolve", "os-g1"]],
    ids=["approve-or-bounce", "superseded"],
)
def test_open_shared_lets_a_non_writer_resolve_a_gate(replica, args):
    hive = replica("open", "shared")
    assert _invoke(hive, args).returncode == 0
    assert replica.calls[0][-len(args) :] == args


@pytest.mark.parametrize(
    "args",
    [LINKAGE, ["update", "os-1", f'--set-metadata=git.commits=["{SHA}"]', "--json"]],
)
def test_open_shared_lets_a_non_writer_link_commits(replica, args):
    hive = replica("open", "shared")
    assert _invoke(hive, args).returncode == 0 and len(replica.calls) == 1


@pytest.mark.parametrize(
    ("args", "named"),
    [
        (["update", "os-1", "--set-metadata", "bh.outcome.s1=x"], "--set-metadata bh.outcome.s1"),
        (
            ["update", "os-1", "--set-metadata", "git.commits=[]", "--status", "open"],
            "--set-metadata with other fields",
        ),
        (["update", "os-1", "--metadata", "{}"], "bd update --metadata"),
        (["update", "os-1", "--title", "t"], "bd update --title"),
        (["update", "os-1", "--priority", "0"], "bd update --priority"),
        (["gate", "create", "--blocks", "os-1", "--reason", "kickoff os-9"], "bd gate create"),
    ],
)
def test_open_shared_refuses_any_other_metadata_key_or_update_field(replica, args, named):
    hive = replica("open", "shared")
    result = _invoke(hive, args)
    assert result.returncode == 1 and replica.calls == []
    assert named in result.stderr and TODAY in result.stderr


@pytest.mark.parametrize(
    ("args", "cited"),
    [
        (["create", "t"], "bh-xwy5x"),
        (["create", "t", "--type", "gate"], "bh-xwy5x"),
        (["create", "t", "--parent", "os-1"], "gastownhall/beads#4796"),
        (["create", "t", "--id", "os-1.3"], "gastownhall/beads#4796"),
    ],
)
def test_open_shared_still_refuses_top_level_and_child_create(replica, args, cited):
    hive = replica("open", "shared")
    result = _invoke(hive, args)
    assert result.returncode == 1 and replica.calls == []
    assert cited in result.stderr


# ---- row: open + shared, a non-writer, the lease missing or released -> refused -------------


@pytest.mark.parametrize("where", [RELEASED, UNNAMED], ids=["released-lease", "unnamed-writer"])
@pytest.mark.parametrize("write", sorted(SHARED_WRITES))
def test_open_shared_refuses_the_shared_writes_on_a_released_lease(replica, capsys, where, write):
    hive = replica("open", "shared", where)
    result = _invoke(hive, SHARED_WRITES[write])
    assert result.returncode == 1 and replica.calls == []
    assert "only while another frame holds the hive" in result.stderr
    assert "lease is missing or released" in result.stderr
    assert "⚠" not in capsys.readouterr().err


@pytest.mark.parametrize("write", sorted(SHARED_WRITES))
def test_open_shared_refuses_the_shared_writes_with_no_lease_at_all(monkeypatch, write):
    """No lease at all: the engine has no off-primary context (``off_primary`` is ``None``), and
    a bound frame's passthrough is refused by its eligibility's lease half, as under every mode
    (bh-ktyvw6). ``bh work submit`` is refused before it writes (``guard_capability``)."""
    monkeypatch.setattr(guard, "forward_marker", lambda *_a, **_k: None)
    monkeypatch.setattr(guard, "writer_state", lambda *_a, **_k: None)
    monkeypatch.setattr(write_policy, "for_dir", lambda *_a, **_k: _policy("open"))
    monkeypatch.setattr("beadhive.registry.entry_for_dir", lambda *_a, **_k: _entry("shared"))
    monkeypatch.setattr(
        frame_eligibility,
        "require_local",
        lambda *_a, **_k: frame_eligibility.EligibilityDecision((("not_cordoned", True),)),
    )
    monkeypatch.setattr(
        frame_eligibility, "authoritative_primary", lambda *_a, **_k: (PREFIX, ME, None)
    )
    monkeypatch.setattr("beadhive.hq_authority_expiry.warn_if_expiring", lambda *_a, **_k: None)
    cfg = {"managed_repos": [_entry("shared")]}
    refusal = guard.bd_write_refusal(SHARED_WRITES[write], "/x", cfg=cfg)
    assert "current_hive_lease_holder" in refusal


def test_shared_mode_follows_the_hives_integration_mode():
    write = write_policy.OpenWrite(_policy("open"), HELD, _entry("shared"))
    assert write_policy.shared_mode(write, cfg={})
    assert not write_policy.shared_mode(
        write_policy.OpenWrite(_policy("open"), HELD, _entry("local")), cfg={}
    )
    # shared under any other policy is inert
    assert not write_policy.shared_mode(
        write_policy.OpenWrite(_policy("fenced"), HELD, _entry("shared")), cfg={}
    )


def test_an_unresolvable_mode_is_local(replica, monkeypatch):
    hive = replica("open", "shared")

    def boom(*_a, **_k):
        raise RuntimeError("unreadable")

    monkeypatch.setattr("beadhive.integration_mode.for_entry", boom)
    result = _invoke(hive, REVIEW_GATE)
    assert result.returncode == 1 and TODAY in result.stderr


# ---- rows: the writer merges frame refs (fake node; real Dolt in the _int test) ------------


def _row(bead, **cells):
    """A both-modified ``issues`` preview row: `cells` maps column -> (base, ours, theirs)."""
    row = {"base_id": bead, "our_id": bead, "their_id": bead}
    row.update(our_diff_type="modified", their_diff_type="modified", dolt_conflict_id="x")
    for column, (base, ours, theirs) in cells.items():
        row.update({f"base_{column}": base, f"our_{column}": ours, f"their_{column}": theirs})
    return {"table": "issues", "row": row}


#: Every bd write moves these on its side.
BOOKKEEPING = {"updated_at": ("t0", "t2", "t1"), "row_lock": (1, 2, 3)}


def test_frame_gates_with_their_own_hash_ids_merge_without_a_conflict(writer):  # noqa: F811
    """Two frames' gates are new rows under different hash ids: no conflict at all."""
    outcome = _merge(FakeNode([]))
    assert outcome.status == Status.MERGED and outcome.conflicts == ()


def test_frame_metadata_beside_a_writer_change_of_another_column_merges_cleanly(
    writer,  # noqa: F811
):
    linked = {}, {}, {"git.commits": "[]"}
    node = FakeNode(
        [_row("os-1", metadata=linked, priority=(2, 0, 2), is_blocked=(0, 0, 1), **BOOKKEEPING)]
    )
    outcome = _merge(node)
    assert outcome.status == Status.MERGED, outcome.error
    assert outcome.conflicts == () and outcome.cell_merged == ("os-1",)
    [session] = node.engine.sessions
    where = "WHERE COALESCE(our_id, their_id, base_id) = 'os-1'"
    take = next(s for s in session if s.startswith("UPDATE dolt_conflicts_issues SET"))
    # the frame's cells, and its updated_at only when later; main keeps priority and row_lock
    assert take == (
        "UPDATE dolt_conflicts_issues SET `our_metadata` = `their_metadata`, "
        f"`our_is_blocked` = `their_is_blocked` {where}"
    )
    assert f"DELETE FROM dolt_conflicts_issues {where}" in session
    assert not any(s.startswith("UPDATE issues") for s in session)  # never DML on the table
    assert "--theirs" not in "\n".join(session) and "--strategy" not in "\n".join(session)
    assert frame_merge.FrameMergeOutcome.from_dict(outcome.as_dict()).cell_merged == ("os-1",)


def test_a_later_frame_updated_at_is_taken():
    row = _row("os-1", metadata=({}, {}, {"k": "v"}), updated_at=("t0", "t1", "t2"))["row"]
    columns = frame_merge._columns(row)
    assert frame_merge._cell_merge(row, columns) == (True, ("metadata", "updated_at"))


@pytest.mark.parametrize(
    "cells",
    [
        {"metadata": ({}, {"git.commits": '["a"]'}, {"git.commits": '["b"]'})},
        {"assignee": ("", "dev/a", "dev/b")},
    ],
    ids=["metadata", "assignee"],
)
def test_the_same_cell_changed_on_both_sides_stops_the_merge_and_is_reported(
    writer,  # noqa: F811
    cells,
):
    node = FakeNode([_row("os-1", **cells, **BOOKKEEPING)])
    outcome = _merge(node)
    assert outcome.status == Status.CONFLICT and node.engine.sessions == []  # nothing forced
    [row] = outcome.conflicts
    assert (row.bead, row.mergeable) == ("os-1", False) and outcome.cell_merged == ()
    assert "held unmerged" in outcome.describe()


def test_a_row_one_side_added_or_removed_never_merges_cell_by_cell():
    row = _row("os-1", priority=(2, 2, 1))["row"]
    row["our_diff_type"] = "removed"
    assert frame_merge._cell_merge(row, frame_merge._columns(row)) == (False, ())


def test_a_cell_merge_then_an_operator_side_resolves_in_order(writer):  # noqa: F811
    """A cell-merged row is resolved before the table's ``--theirs`` resolve, which would
    otherwise take the frame's whole row."""
    node = FakeNode(
        [
            _row("os-1", metadata=({}, {}, {"k": "v"}), **BOOKKEEPING),
            _row("os-2", assignee=("", "dev/a", "dev/b"), **BOOKKEEPING),
        ]
    )
    outcome = _merge(node, resolutions={"os-2": "frame"})
    assert outcome.status == Status.MERGED, outcome.error
    [session] = node.engine.sessions
    drop = "DELETE FROM dolt_conflicts_issues WHERE COALESCE(our_id, their_id, base_id) = 'os-1'"
    theirs = "CALL DOLT_CONFLICTS_RESOLVE('--theirs', 'issues')"
    assert session.index(drop) < session.index(theirs)


class _DependencyNode(FakeNode):
    """``dependencies`` holds one row per (bead, target): its primary key is both columns."""

    def query(self, sql):
        if "key_column_usage" in sql and "'dependencies'" in sql:
            return [{"c": "issue_id"}, {"c": "depends_on_id"}]
        return super().query(sql)


def _dependency(bead, target, **cells):
    row = {
        f"{side}_{column}": value
        for side in ("base", "our", "their")
        for column, value in (("issue_id", bead), ("depends_on_id", target))
    }
    row.update(our_diff_type="modified", their_diff_type="modified", dolt_conflict_id="x")
    for column, (base, ours, theirs) in cells.items():
        row.update({f"base_{column}": base, f"our_{column}": ours, f"their_{column}": theirs})
    return {"table": "dependencies", "row": row}


def test_a_cell_merge_addresses_each_row_by_its_primary_key_not_its_bead(writer):  # noqa: F811
    """Two rows of one bead merge cell by cell: each is written and dropped by its full primary
    key, so one row's frame cells never land on its sibling's conflict (N3)."""
    node = _DependencyNode(
        [
            _dependency("os-1", "os-2", type=("blocks", "blocks", "related"), note=("", "m", "")),
            _dependency("os-1", "os-3", type=("blocks", "parent", "blocks"), note=("", "", "f")),
        ]
    )
    outcome = _merge(node)
    assert outcome.status == Status.MERGED, outcome.error
    [session] = node.engine.sessions
    bead = "COALESCE(our_issue_id, their_issue_id, base_issue_id) = 'os-1'"
    target = "COALESCE(our_depends_on_id, their_depends_on_id, base_depends_on_id) = "
    to_2, to_3 = f"WHERE {bead} AND {target}'os-2'", f"WHERE {bead} AND {target}'os-3'"
    assert f"UPDATE dolt_conflicts_dependencies SET `our_type` = `their_type` {to_2}" in session
    assert f"UPDATE dolt_conflicts_dependencies SET `our_note` = `their_note` {to_3}" in session
    assert f"DELETE FROM dolt_conflicts_dependencies {to_2}" in session
    assert f"DELETE FROM dolt_conflicts_dependencies {to_3}" in session
    assert not any(s.endswith(f"WHERE {bead}") for s in session)  # never the bead alone


def test_a_cell_merge_addresses_a_key_value_containing_a_slash_by_the_full_key(writer):  # noqa: F811
    """A key value holding ``/`` no longer breaks the merge: each key component is its own
    comparison, so the row merges by its full key (bh-s3vh8r)."""
    node = _DependencyNode(
        [_dependency("os-1", "ext/os-2", type=("blocks", "blocks", "related"), **BOOKKEEPING)]
    )
    outcome = _merge(node)
    assert outcome.status == Status.MERGED, outcome.error
    [session] = node.engine.sessions
    where = (
        "WHERE COALESCE(our_issue_id, their_issue_id, base_issue_id) = 'os-1' AND "
        "COALESCE(our_depends_on_id, their_depends_on_id, base_depends_on_id) = 'ext/os-2'"
    )
    assert f"DELETE FROM dolt_conflicts_dependencies {where}" in session


def test_a_cell_merge_keeps_its_row_key_as_a_tuple_of_components():
    node = _DependencyNode([_dependency("os-1", "ext/os-2", type=("a", "a", "b"))])
    [row] = frame_merge.preview(node, "frame-c/main")
    assert row.row_key == ("os-1", "ext/os-2")


def test_a_cell_merge_refuses_a_row_whose_primary_key_was_not_read():
    row = frame_merge.ConflictRow("issues", "os-1", "os-1", {}, {}, mergeable=True)
    with pytest.raises(frame_merge.FrameMergeRefused, match="primary key was not read"):
        frame_merge._cell_merge_statements(FakeNode(), [row])


def test_a_cell_named_unsafely_is_never_merged():
    row = _row("os-1", **{"bad col": ({}, {}, {"k": 1})})["row"]
    assert frame_merge._cell_merge(row, frame_merge._columns(row)) == (False, ())


def test_the_engine_reads_the_id_mode_through_bd_config(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(
        bd, "json", lambda args, cwd, **_k: asked.append(args) or {"value": "counter"}
    )
    assert engine._id_mode(tmp_path) == "counter"
    monkeypatch.setattr(bd, "json", lambda *_a, **_k: None)
    assert engine._id_mode(tmp_path) is None
    assert asked == [["config", "get", "issue_id_mode"]]


def test_a_review_gate_refusal_names_the_operation():
    refusal = write_policy.counter_id_refusal(REVIEW_GATE, HELD, "counter")
    assert refusal.startswith(f"✗ {PREFIX}: write policy open")
    assert write_policy.counter_id_refusal(REVIEW_GATE, HELD, "") == ""
