"""Integration (bh-vx6qni.4): non-writer frames under ``open`` + ``work.integration.mode:
shared`` open review gates and link commits, and the writer's frame-ref merge takes them.

Real bd (embedded) and the real Dolt CLI on the multi-frame fixture the frame-ref merge tests use
(:mod:`harness.writer_fencing`, bh-xwy5x / bh-sfp9o.5): a writer ``w`` and replicas ``a`` and
``b``, every ``HOME``, ``DOLT_ROOT_PATH``, ``BH_HOME`` and data dir under ``tmp_path``, one bare
``git+file://`` hive remote. Each replica acts in-process with its own scratch ``BH_HOME`` and
config (``hive.write_policy: open``, ``work.integration.mode: shared``) under the ``open`` trust
profile with trusted authority, and writes through the lifecycle's own seams
(:func:`beadhive.work_logic.ensure_review_gate`, :func:`beadhive.git_linkage.record_commits`)
and the product engine's open decision, then publishes to its frame ref with
``BdEngine.push_state``. The writer runs nothing until it returns and merges the frame refs.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil

import pytest
import typer

from beadhive import (
    config_store,
    engine,
    frame_merge,
    git_linkage,
    host,
    hq_trust_profile,
    work_logic,
    write_policy,
)
from harness.writer_fencing import BD_EMBEDDED, Cluster
from test_frame_merge_int import Clock, _create, _node, _replica

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None or shutil.which("git") is None,
        reason="bd/dolt/git not installed",
    ),
]

#: bd's top-level hash id on the fixture hive: ``fx-`` and base-36 characters, not a counter.
HASH_ID = re.compile(r"fx-[0-9a-z]*[a-z][0-9a-z]*")
SHA_A = "a" * 40
SHA_B = "b" * 40


def _config(frame: str) -> str:
    return f"""providers: [github]
managed_repos:
  - provider: frames
    org: {frame}
    repo: hive
    prefix: fx
    kind: personal
    hive:
      write_policy: open
    work:
      review_gate: human
      integration:
        mode: shared
      beads:
        route: cli
"""


@contextlib.contextmanager
def _as_frame(cluster, frame, monkeypatch):
    """This process becomes `frame`: its env, a scratch BH_HOME and config, and a minted frame
    id under the ``open`` trust profile (trusted authority). Yields the frame id."""
    home = frame.dir / "bh"
    home.mkdir(exist_ok=True)
    config = home / "config.yaml"
    if not config.exists():
        config.write_text(_config(frame.name))
    with monkeypatch.context() as m:
        for key, value in frame.env.items():
            m.setenv(key, value)
        m.setenv("BH_HOME", str(home))
        m.setenv("BH_CONFIG", str(config))
        m.setenv("GIT_WORKSPACE", str(cluster.root))
        m.setenv("BH_HQ_AUTHORITY_MODE", "trusted")
        m.chdir(frame.hive)
        config_store.clear_load_cache()
        write_policy.reset_warned()
        host.mint_if_needed()
        hq_trust_profile.record("open")
        yield host.host_id()
    config_store.clear_load_cache()
    write_policy.reset_warned()


def _review(frame, bead: str, sha: str) -> None:
    """What ``bh work submit`` writes for the review: the gate, then the commit linkage."""
    work_logic.ensure_review_gate(frame.hive, bead, sha, "human")
    git_linkage.record_commits(bead, frame.hive, [sha])


def _publish(frame) -> None:
    published = engine.BdEngine().push_state(frame.hive, message=f"bh: {frame.name} sync")
    assert published.returncode == 0, published.stderr


def _gates(node, bead: str) -> list[dict]:
    rows = node.query("SELECT id, description FROM issues WHERE issue_type = 'gate' ORDER BY id")
    return [
        row
        for row in rows
        if work_logic.is_review_gate_desc(str(row["description"]))
        and f"blocking {bead}\n" in str(row["description"])
    ]


def _row(node, bead: str) -> dict:
    return node.query(f"SELECT priority, metadata FROM issues WHERE id = '{bead}'")[0]


def _linked(node, bead: str) -> list[str]:
    return json.loads((_row(node, bead)["metadata"] or {}).get(git_linkage.METADATA_KEY, "[]"))


def _merge(cluster, writer, tmp_path, frames: list[str]) -> dict:
    """Merge `frames` in the given order — never ``list_frames`` order, which sorts the fresh
    frame ids and so would make which frame merges first (and which conflicts) a coin flip."""
    ctx = frame_merge.WriterContext(cluster.prefix, writer, "w")
    outcomes = frame_merge.merge_hive(
        ctx, frames=frames, now=Clock(), path=tmp_path / "frame-merge.json"
    )
    return {outcome.frame: outcome for outcome in outcomes}


def test_review_gates_and_commit_linkage_from_two_frames_merge_on_the_writer(
    tmp_path, monkeypatch, capsys
):
    names = ("w", "a", "b")
    with Cluster(tmp_path / "cluster", [(n, BD_EMBEDDED) for n in names]) as cluster:
        w, a, b = (cluster[n] for n in names)
        x, y = _create(w, "bead x"), _create(w, "bead y")
        epoch = cluster.hq.place("w").epoch
        writer = _node(w)
        writer.install("w", epoch)
        writer.provision_ident("w")
        w.push().check()
        _replica(a)
        _replica(b)

        # -- the writer is offline; a and b each open a review gate on X, a links its commit --
        with _as_frame(cluster, a, monkeypatch) as frame_a:
            _review(a, x, SHA_A)
            _publish(a)
        err = capsys.readouterr().err
        assert err.count("Accepted merge risk") == 1  # one readiness warning for the command
        with _as_frame(cluster, b, monkeypatch) as frame_b:
            work_logic.ensure_review_gate(b.hive, x, SHA_B, "human")
            _publish(b)

        # Each landed on its own replica under a hash id, and only on its frame ref.
        [gate_a], [gate_b] = _gates(_node(a), x), _gates(_node(b), x)
        assert HASH_ID.fullmatch(gate_a["id"]) and HASH_ID.fullmatch(gate_b["id"])
        assert gate_a["id"] != gate_b["id"]
        assert _linked(_node(a), x) == [SHA_A]
        assert {frame_a, frame_b} <= set(frame_merge.list_frames(writer))
        assert _gates(writer, x) == [] and _linked(writer, x) == []

        # -- the writer returns, re-prioritises X itself, then merges both frame refs --
        w.bd("update", x, "--priority", "0").check()
        merged = _merge(cluster, writer, tmp_path, [frame_a, frame_b])
        for frame in (frame_a, frame_b):
            assert merged[frame].status == frame_merge.Status.MERGED, merged[frame].describe()
            assert merged[frame].conflicts == ()
        assert x in merged[frame_a].cell_merged  # a's linkage cell beside w's priority cell
        assert {g["id"] for g in _gates(writer, x)} == {gate_a["id"], gate_b["id"]}
        assert _row(writer, x)["priority"] == 0 and _linked(writer, x) == [SHA_A]

        # -- the same cell changed on two frames: the second merge stops, nothing is forced --
        for frame, sha in ((a, SHA_A), (b, SHA_B)):
            frame.pull().check()
            with _as_frame(cluster, frame, monkeypatch):
                git_linkage.record_commits(y, frame.hive, [sha])
                _publish(frame)
        merged = _merge(cluster, writer, tmp_path, [frame_a, frame_b])
        assert merged[frame_a].status == frame_merge.Status.MERGED, merged[frame_a].describe()
        held = merged[frame_b]
        assert held.status == frame_merge.Status.CONFLICT
        [row] = held.conflicts
        assert (row.table, row.bead) == ("issues", y)
        assert "metadata" in row.main and "metadata" in row.frame
        assert "held unmerged" in held.describe()
        assert _linked(writer, y) == [SHA_A]  # main keeps its side; b's waits on its ref

        # -- counter ids collide across replicas: a review gate is refused before bd runs --
        a.bd("config", "set", write_policy.ID_MODE_KEY, write_policy.COUNTER_IDS).check()
        with _as_frame(cluster, a, monkeypatch), pytest.raises(typer.Exit):
            work_logic.ensure_review_gate(a.hive, y, SHA_A, "human")
        err = capsys.readouterr().err
        assert "issue_id_mode is counter" in err and "bh-xwy5x" in err
        assert _gates(_node(a), y) == []
