"""Integration (bh-sfp9o.5): the writer merges ``open``-policy frame refs without ``--strategy``.

Real bd (embedded) and the real Dolt CLI on the bh-eybn7 fixture (:mod:`harness.writer_fencing`):
a writer ``a`` and three replicas, every ``HOME``, ``DOLT_ROOT_PATH`` and data dir under
``tmp_path``, one bare ``git+file://`` hive remote, no ``dolt sql-server``.

Each replica runs under the ``branch`` guard role (what the ``open`` policy provisions,
bh-sxhnq), writes with bd and publishes its ``main`` to ``refs/dolt/frame/<id>`` with the
product's publisher. Replicas ``b`` and ``c`` both claim bead ``X`` and both reprioritise bead
``Y``; ``d`` only labels ``Y``. The writer merges every frame ref it lists on the remote:

* ``b`` lands as a sanctioned ``bh: merge frame/b`` merge commit;
* ``c`` is held unmerged — its conflicting rows are recorded, and ``X`` is a double claim
  naming both holders — while ``d`` still lands after it;
* the operator's resolve refuses without a side, records one bead's side, and completes the
  merge once both beads have one: ``X`` takes the frame's claim, ``Y`` keeps main's priority;
* ``b`` and ``e`` each create a different bead under one explicit id: ``e``'s ref is held as an
  id collision naming both beads, and resolve refuses either side (``bh-xwy5x`` condition 3).

``main``'s clone-local ``metadata.clone_id`` survives every merge (condition 2).
"""

from __future__ import annotations

import json
import shutil
from collections import Counter

import pytest

from beadhive import fence_data, frame_merge
from beadhive import write_policy_publish as publish
from harness.writer_fencing import BD_EMBEDDED, BD_SERVER, DOLT_CLI, Cluster

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None or shutil.which("git") is None,
        reason="bd/dolt/git not installed",
    ),
]


class Clock:
    def __init__(self, at: float = 1_000.0):
        self.at = at

    def __call__(self) -> float:
        self.at += 1.0
        return self.at


def _create(frame, title: str) -> str:
    out = frame.bd("create", "--title", title, "-t", "task", "-p", "2", "--json").check().stdout
    return json.loads(out[out.index("{") :])["id"]


def _node(frame) -> fence_data.FenceNode:
    return fence_data.FenceNode(fence_data.DoltCliEngine(frame.dolt_dir, env=frame.env))


def _replica(frame) -> fence_data.FenceNode:
    frame.pull().check()
    node = _node(frame)
    node.provision_ident(frame.name, "branch")
    return node


def _publish(frame, node) -> None:
    assert publish.publish(frame.hive, frame.name, node=node) == f"refs/dolt/frame/{frame.name}"


def _issue(node, bead: str) -> dict:
    rows = node.query(f"SELECT assignee, status, priority FROM issues WHERE id = '{bead}'")
    return rows[0]


def _clone_id(node) -> str:
    return node.query("SELECT value FROM metadata WHERE `key` = 'clone_id'")[0]["value"]


def test_frame_refs_merge_without_strategy_and_conflicts_wait_for_the_operator(tmp_path):
    names = ("a", "b", "c", "d", "e")
    with Cluster(tmp_path / "cluster", [(n, BD_EMBEDDED) for n in names]) as cluster:
        a, b, c, d, e = (cluster[n] for n in names)
        dup = f"{cluster.prefix}-dup"
        x, y = _create(a, "claimed twice"), _create(a, "reprioritised twice")
        epoch = cluster.hq.place("a").epoch
        writer = _node(a)
        writer.install("a", epoch)
        writer.provision_ident("a")
        a.push().check()
        clone_id = _clone_id(writer)

        for frame, priority in ((b, "1"), (c, "3")):
            node = _replica(frame)
            frame.bd("update", x, "--claim").check()
            frame.bd("update", y, "--priority", priority).check()
            frame.bd("comments", "add", x, f"note from {frame.name}").check()
            if frame is b:
                b.bd("create", "--id", dup, "--title", "from b", "-t", "task").check()
            _publish(frame, node)
        node_d = _replica(d)
        d.bd("label", "add", y, "from-d").check()
        _publish(d, node_d)
        node_e = _replica(e)
        e.bd("create", "--id", dup, "--title", "from e", "-t", "task").check()
        _publish(e, node_e)

        state = tmp_path / "state" / "frame-merge.json"
        ctx = frame_merge.WriterContext(cluster.prefix, writer, "a")
        clock = Clock()
        assert frame_merge.list_frames(writer) == ["b", "c", "d", "e"]
        outcomes = {o.frame: o for o in frame_merge.merge_hive(ctx, now=clock, path=state)}

        # b lands, sanctioned for the fence audit; c is held; d still lands after it.
        assert outcomes["b"].status == frame_merge.Status.MERGED, outcomes["b"].error
        assert outcomes["d"].status == frame_merge.Status.MERGED, outcomes["d"].error
        held = outcomes["c"]
        assert held.status == frame_merge.Status.CONFLICT
        assert set(held.subjects) == {x, y}
        rows = {(row.table, row.bead): row for row in held.conflicts}
        assert rows[("issues", x)].main["assignee"] == "b"
        assert rows[("issues", x)].frame["assignee"] == "c"
        assert (rows[("issues", y)].main["priority"], rows[("issues", y)].frame["priority"]) == (
            1,
            3,
        )
        [claim] = held.double_claims
        assert (claim.bead, claim.holders, claim.frame) == (x, ("b", "c"), "c")
        log = writer.query("SELECT message FROM dolt_log LIMIT 2")
        assert {row["message"].split(" from ")[0] for row in log} == {
            "bh: merge frame/b",
            "bh: merge frame/d",
        }
        assert _issue(writer, x)["assignee"] == "b"
        labels = writer.query(f"SELECT label FROM labels WHERE issue_id = '{y}'")
        assert {r["label"] for r in labels} == {"from-d"}
        assert _clone_id(writer) == clone_id
        assert not writer.query("SELECT * FROM dolt_status")

        # An id collision is held and never resolved by taking a side.
        collided = outcomes["e"]
        assert collided.status == frame_merge.Status.CONFLICT
        [row] = collided.collisions
        assert (row.bead, row.main["title"], row.frame["title"]) == (dup, "from b", "from e")
        assert not collided.double_claims
        for take in ("main", "frame"):
            with pytest.raises(frame_merge.FrameMergeRefused, match="id collision on .*-dup"):
                frame_merge.resolve(ctx, "e", dup, take, now=clock, path=state)
        titles = writer.query(f"SELECT title FROM issues WHERE id = '{dup}'")
        assert [t["title"] for t in titles] == ["from b"]

        # Reported per hive and frame for bh doctor and bh hq why.
        doctor = frame_merge.doctor_data(path=state)
        assert doctor["level"] == "warn" and doctor["held"] == 2
        text, detail = frame_merge.why_summary(cluster.prefix, path=state)
        assert "refs/dolt/frame/c" in text and x in text and "claimed twice" in text
        assert [item["frame"] for item in detail] == ["c", "e"]

        # The operator resolves per bead; never without a side.
        head = frame_merge._hashof(writer, "main")
        with pytest.raises(frame_merge.FrameMergeRefused, match="explicit side"):
            frame_merge.resolve(ctx, "c", x, None, now=clock, path=state)
        pending = frame_merge.resolve(ctx, "c", x, "frame", now=clock, path=state)
        assert pending.status == frame_merge.Status.CONFLICT and pending.unresolved == (y,)
        assert frame_merge._hashof(writer, "main") == head  # nothing merged yet
        done = frame_merge.resolve(ctx, "c", y, "main", now=clock, path=state)
        assert done.status == frame_merge.Status.MERGED, done.error
        assert done.resolutions == {x: "frame", y: "main"}
        assert _issue(writer, x)["assignee"] == "c"
        assert _issue(writer, y)["priority"] == 1
        notes = {r["text"] for r in writer.query(f"SELECT text FROM comments WHERE issue_id='{x}'")}
        assert notes == {"note from b", "note from c"}
        assert _clone_id(writer) == clone_id
        assert frame_merge.doctor_data(path=state)["held"] == 1  # only e's collision is left
        assert [o["frame"] for o in frame_merge.why_summary(cluster.prefix, path=state)[1]] == ["e"]

        # Merged refs are up to date on the next pass; the collision stays held.
        again = {o.frame: o.status for o in frame_merge.merge_hive(ctx, now=clock, path=state)}
        assert again == {
            "b": frame_merge.Status.UP_TO_DATE,
            "c": frame_merge.Status.UP_TO_DATE,
            "d": frame_merge.Status.UP_TO_DATE,
            "e": frame_merge.Status.CONFLICT,
        }


def test_a_double_claim_found_by_the_merge_is_commented_once_and_counted_once(
    tmp_path, monkeypatch
):
    """bh-s295ru: the real ``bd_commenter`` on the bh-eybn7 fixture's writer store, the ledger
    under a tmp BH_HOME. Every bd call runs against the cluster's scratch store: the process
    takes frame ``a``'s HOME / DOLT_ROOT_PATH / PATH and runs in ``a``'s tmp checkout."""
    from beadhive import double_claims

    names = ("a", "b", "c")
    with Cluster(tmp_path / "cluster", [(n, BD_EMBEDDED) for n in names]) as cluster:
        a, b, c = (cluster[n] for n in names)
        for key, value in a.env.items():
            monkeypatch.setenv(key, value)
        bh_home = tmp_path / "bh-home"
        monkeypatch.setenv("BH_HOME", str(bh_home))
        monkeypatch.chdir(a.hive)
        x = _create(a, "claimed twice")
        epoch = cluster.hq.place("a").epoch
        writer = _node(a)
        writer.install("a", epoch)
        writer.provision_ident("a")
        a.push().check()
        for frame in (b, c):
            node = _replica(frame)
            frame.bd("update", x, "--claim").check()
            _publish(frame, node)

        ctx = frame_merge.WriterContext(cluster.prefix, writer, "a", a.hive)
        state = tmp_path / "state" / "frame-merge.json"
        clock = Clock()
        outcomes = {o.frame: o for o in frame_merge.merge_hive(ctx, now=clock, path=state)}
        assert [claim.bead for claim in outcomes["c"].double_claims] == [x]

        def notes() -> list[str]:
            rows = writer.query(f"SELECT text FROM comments WHERE issue_id = '{x}'")
            return [r["text"] for r in rows if "double claim" in r["text"]]

        [note] = notes()
        assert "b on main" in note and "c on refs/dolt/frame/c" in note
        window = 7 * 86400
        assert double_claims.counts(window, now=clock) == {cluster.prefix: 1}

        frame_merge.merge_hive(ctx, now=clock, path=state)  # re-run: nothing new
        assert len(notes()) == 1
        assert double_claims.counts(window, now=clock) == {cluster.prefix: 1}


class _CountedServer(fence_data.BdServerEngine):
    """The product server engine, counting its ``bd`` processes (a fetcher copy shares the
    list)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls: list[tuple[str, ...]] = []

    def _bd(self, *args: str):
        self.calls.append(args)
        return super()._bd(*args)


def _server_writer_pass(root, monkeypatch, *, held: bool) -> dict:
    """One ``merge_hive`` pass plus the operator's resolve on a ``bd-server`` writer ``w``
    (bd's own ``dolt sql-server``) with ``BH_FENCE_HELD_SESSION`` on or off: replica ``b``
    lands, ``c`` (the same two beads) is held, ``d`` lands after it, then the operator takes
    ``c``'s claim and main's priority. Returns everything the writer ends with, bead ids
    replaced by their role, plus the bd processes the writer's engine ran (by subcommand).

    An embedded frame ``f`` founds the fixture; the replicas are Dolt CLI clones writing raw
    SQL (an embedded bd clone cannot pull what a server-mode bd wrote on top of another
    embedded init)."""
    kinds = [("f", BD_EMBEDDED), ("w", BD_SERVER), *((n, DOLT_CLI) for n in "bcd")]
    with Cluster(root, kinds) as cluster:
        w, b, c, d = (cluster[n] for n in "wbcd")
        x, y = _create(w, "claimed twice"), _create(w, "reprioritised twice")
        role = {x: "X", y: "Y"}
        monkeypatch.delenv(fence_data.HELD_SESSION_ENV, raising=False)
        fence_data.reset_held_sessions()
        setup = fence_data.FenceNode(fence_data.BdServerEngine(w.hive, env=w.env))
        setup.install("w", cluster.hq.place("w").epoch)
        setup.provision_ident("w")
        w.push().check()
        for frame, statements in (
            (b, [f"UPDATE issues SET assignee = 'b' WHERE id = '{x}'"]),
            (c, [f"UPDATE issues SET assignee = 'c' WHERE id = '{x}'"]),
            (d, [f"INSERT INTO labels (issue_id, label) VALUES ('{y}', 'from-d')"]),
        ):
            node = _replica(frame)
            if frame is not d:
                priority = 1 if frame is b else 3
                statements.append(f"UPDATE issues SET priority = {priority} WHERE id = '{y}'")
            node.engine.execute(statements)
            assert node.engine.commit(f"replica {frame.name}")
            _publish(frame, node)

        if held:
            monkeypatch.setenv(fence_data.HELD_SESSION_ENV, "1")
        fence_data.reset_held_sessions()
        try:
            engine = _CountedServer(w.hive, env=w.env)
            writer = fence_data.FenceNode(engine)
            assert (engine.held_session() is not None) is held
            ctx = frame_merge.WriterContext(cluster.prefix, writer, "w")
            state, clock, comments = root / "frame-merge.json", Clock(), []
            ledger = root / "double-claims.json"
            outcomes = frame_merge.merge_hive(
                ctx,
                frames=["b", "c", "d"],
                now=clock,
                path=state,
                comment=lambda bead, text: comments.append(role[bead]),
                ledger=ledger,
            )
            done = [
                frame_merge.resolve(ctx, "c", x, "frame", now=clock, path=state),
                frame_merge.resolve(ctx, "c", y, "main", now=clock, path=state),
            ]
            result = {
                "outcomes": [
                    (o.frame, o.status, sorted(role[s] for s in o.subjects), bool(o.error))
                    for o in outcomes + done
                ],
                "claims": [
                    (role[k.bead], k.holders, k.frame) for o in outcomes for k in o.double_claims
                ],
                "comments": comments,
                "issues": {role[i]: _issue(writer, i) for i in (x, y)},
                "labels": writer.query(f"SELECT label FROM labels WHERE issue_id = '{y}'"),
                "log": [
                    r["message"].split(" from ")[0]
                    for r in writer.query("SELECT message FROM dolt_log LIMIT 4")
                ],
                "status": writer.query("SELECT * FROM dolt_status"),
                "writer": writer.query("SELECT frame FROM bh_writer"),  # revision: per install
                "guard": writer.guard_report().complete,
            }
            measured = {
                # by subcommand only, never statement text
                "bd": dict(
                    Counter(" ".join(a[:1] if a[0] == "sql" else a[:2]) for a in engine.calls)
                ),
                "connects": engine.held_session().connects if held else 0,
            }
            return {"result": result, "measured": measured}
        finally:
            fence_data.reset_held_sessions()


@pytest.mark.dolt_server
def test_a_server_mode_writer_merges_frame_refs_alike_over_the_held_session(tmp_path, monkeypatch):
    """bh-a0ijl6: on a ``bd-server`` writer, ``merge_hive``'s session batch (``SET
    @@autocommit = 0``, ``dolt_force_transaction_commit``, ``DOLT_MERGE``, ``DOLT_COMMIT``) and
    its fetches, reads and resets run over the held session with ``BH_FENCE_HELD_SESSION`` on,
    and the writer ends exactly as with the switch off (``bd sql``). With it on, the only bd
    processes left are ``bd dolt commit``."""
    via_bd = _server_writer_pass(tmp_path / "off", monkeypatch, held=False)
    via_held = _server_writer_pass(tmp_path / "on", monkeypatch, held=True)
    off, on = via_bd["result"], via_held["result"]
    assert off["outcomes"] == [
        ("b", frame_merge.Status.MERGED, [], False),
        ("c", frame_merge.Status.CONFLICT, ["X", "Y"], False),
        ("d", frame_merge.Status.MERGED, [], False),
        ("c", frame_merge.Status.CONFLICT, ["X", "Y"], False),
        ("c", frame_merge.Status.MERGED, [], False),
    ], off["outcomes"]
    assert off["issues"]["X"]["assignee"] == "c" and off["issues"]["Y"]["priority"] == 1
    for key, value in off.items():
        assert on[key] == value, f"{key}: bd sql {value!r}\nheld {on[key]!r}"
    assert via_bd["measured"]["bd"].get("sql", 0) > 0, via_bd["measured"]
    assert set(via_held["measured"]["bd"]) <= {"dolt commit"}, via_held["measured"]
    # the held connection plus one of its own per merge session batch (b, d, c's resolve)
    assert via_held["measured"]["connects"] == 4, via_held["measured"]
