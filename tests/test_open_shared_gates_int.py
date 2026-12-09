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
import subprocess

import pytest
import typer
from typer.testing import CliRunner

from beadhive import (
    bd,
    cli,
    config_store,
    engine,
    frame_merge,
    git_linkage,
    host,
    hq_trust_profile,
    work,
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

#: bd's top-level hash id on the fixture hive: ``fx-`` and at least three base-36 characters. A
#: hash id can legitimately be all digits (``fx-711``), so the shape cannot demand a letter; a
#: counter id is a short number, and two replicas' counters would collide (asserted distinct).
HASH_ID = re.compile(r"fx-[0-9a-z]{3,}")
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
      validate_cmd: "true"
      review_gate: human
      integration_branch: main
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
        m.setenv("BH_WORKTREES", str(frame.dir / "wts"))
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


# ---- bh work end to end off the writer (amendments 1 and 2) ----------------------------------


def _bh(*args: str):
    return CliRunner().invoke(cli.app, list(args))


def _commit(frame, bead: str, name: str, subject: str) -> str:
    tree = frame.dir / "wts" / "frames" / frame.name / "hive" / bead
    (tree / name).write_text(f"{name}\n")
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
    subprocess.run(["git", "commit", "-qm", subject], cwd=tree, check=True)
    out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree, check=True, capture_output=True)
    return out.stdout.decode().strip()


def _json(frame, *args: str):
    out = frame.bd(*args, "--json").check().stdout
    return json.loads(out[min(i for i in (out.find("["), out.find("{")) if i >= 0) :])


def _open_review_gates(frame, bead: str) -> list[dict]:
    rows = _json(frame, "gate", "list", "--all", "--limit", "0")
    return [
        g
        for g in rows
        if g.get("status") == "open"
        and bd.names_bead(g.get("description"), bead)
        and work_logic.is_review_gate_desc(str(g.get("description") or ""))
    ]


def _labels(frame, bead: str) -> list[str]:
    row = _json(frame, "show", bead)
    return list((row[0] if isinstance(row, list) else row).get("labels") or [])


def _state_events(frame, bead: str) -> list[str]:
    """The review values the bead's ``bh:state-event`` comments record, oldest first."""
    comments = _json(frame, "comments", bead)
    return [
        str(c["text"]).split("\n", 1)[0].split("=", 1)[1]
        for c in comments
        if str(c.get("text") or "").startswith("bh:state-event review=")
    ]


def _event_children(node, bead: str) -> list[str]:
    return [r["id"] for r in node.query(f"SELECT id FROM issues WHERE id LIKE '{bead}.%'")]


def test_a_non_writer_drives_review_off_the_writer_and_the_writer_merges_it(tmp_path, monkeypatch):
    """Rows: writer offline — ``bh work submit`` end to end; review state off the writer as a
    label swap plus a comment event (no set-state, no child event bead); gate list / show as
    reads (an intake-hold gate refuses claim and merge); a resubmit leaves exactly one open
    review gate; a submit refused midway leaves no orphan open gate and says what it wrote; and
    the writer's frame-ref merge takes the gates, labels, comments and linkage cleanly."""
    names = ("w", "a")
    with Cluster(tmp_path / "cluster", [(n, BD_EMBEDDED) for n in names]) as cluster:
        w, a = (cluster[n] for n in names)
        x, y, z = _create(w, "bead x"), _create(w, "bead y"), _create(w, "report z")
        reason = "intake-hold: bound report"
        w.bd("gate", "create", "--blocks", z, "--type", "human", "--reason", reason).check()
        epoch = cluster.hq.place("w").epoch
        writer = _node(w)
        writer.install("w", epoch)
        writer.provision_ident("w")
        w.push().check()
        _replica(a)

        # -- the writer is offline from here on: frame a drives x through review --
        with _as_frame(cluster, a, monkeypatch) as frame_id:
            # gate list is a read: the intake hold is seen and refuses the claim and the merge
            held = _bh("work", "claim", z, "--as", "dev/a")
            assert held.exit_code != 0 and "intake-hold" in held.output, held.output
            with pytest.raises(typer.Exit):
                work._guard_bead_merge_gates(z, a.hive, False)

            assert _bh("work", "claim", x, "--as", "dev/a").exit_code == 0
            sha1 = _commit(a, x, "a.txt", "feat(a): frame a work")
            submitted = _bh("work", "submit", x, "--as", "dev/a")
            assert submitted.exit_code == 0, submitted.output
            assert submitted.output.count("Accepted merge risk") == 1
            [gate1] = _open_review_gates(a, x)
            assert HASH_ID.fullmatch(gate1["id"]) and f"review {sha1[:7]}" in gate1["description"]
            assert "review:pending" in _labels(a, x) and _state_events(a, x) == ["pending"]

            bounced = _bh("work", "bounce", x, "-m", "add a test", "--as", "rev/zed")
            assert bounced.exit_code == 0, bounced.output
            assert "review:changes-requested" in _labels(a, x)
            assert "review:pending" not in _labels(a, x)
            assert _state_events(a, x) == ["pending", "changes-requested"]
            assert _open_review_gates(a, x) == []

            resumed = _bh("work", "resume", x, "--as", "dev/a")
            assert resumed.exit_code == 0, resumed.output
            sha2 = _commit(a, x, "b.txt", "test(a): cover frame a work")
            resubmitted = _bh("work", "submit", x, "--as", "dev/a")
            assert resubmitted.exit_code == 0, resubmitted.output
            [gate2] = _open_review_gates(a, x)  # exactly one open review gate
            assert gate2["id"] != gate1["id"] and f"review {sha2[:7]}" in gate2["description"]
            assert _labels(a, x).count("review:pending") == 1
            assert "review:changes-requested" not in _labels(a, x)
            assert _state_events(a, x) == ["pending", "changes-requested", "pending"]
            assert _event_children(_node(a), x) == []  # no set-state, no child event bead
            linked = json.loads(_json(a, "show", x)[0]["metadata"][git_linkage.METADATA_KEY])
            assert {sha1, sha2} <= set(linked)

            # -- a submit refused midway: the review state is refused after its gate opened --
            assert _bh("work", "claim", y, "--as", "dev/a").exit_code == 0
            _commit(a, y, "c.txt", "feat(c): frame a work on y")
            with monkeypatch.context() as m:
                m.setattr(write_policy, "records_state_as_comment", lambda *_a, **_k: False)
                refused = _bh("work", "submit", y, "--as", "dev/a")
            assert refused.exit_code != 0
            assert "nothing submitted" not in refused.output
            assert "failed to set review state — not submitted" in refused.output
            assert "resolved again — no open review gate is left" in refused.output
            assert _open_review_gates(a, y) == []
            assert git_linkage.read_commits(y, a.hive) == []
            assert not any(label.startswith("review:") for label in _labels(a, y))

        assert frame_id in frame_merge.list_frames(writer)
        assert _open_review_gates(w, x) == [] and _state_events(w, x) == []

        # -- the writer returns, re-prioritises x itself, then merges the frame ref --
        w.bd("update", x, "--priority", "0").check()
        [outcome] = frame_merge.merge_hive(
            frame_merge.WriterContext(cluster.prefix, writer, "w"),
            now=Clock(),
            path=tmp_path / "frame-merge.json",
        )
        assert outcome.status == frame_merge.Status.MERGED, outcome.describe()
        assert outcome.conflicts == ()
        assert [g["id"] for g in _open_review_gates(w, x)] == [gate2["id"]]
        assert "review:pending" in _labels(w, x)
        assert _state_events(w, x) == ["pending", "changes-requested", "pending"]
        assert _event_children(writer, x) == []
        assert _row(writer, x)["priority"] == 0 and {sha1, sha2} <= set(_linked(writer, x))


def test_a_non_writer_runs_submit_bounce_resume_resubmit_and_approve_over_the_bd_route(
    tmp_path, monkeypatch, capfd
):
    """bh-vx6qni.6: ``work.beads.route: cli`` on a non-writer frame under open + shared — no
    Beads service, no session substitute — runs the whole review loop through bd and the open
    allow-list: bounce records changes-requested (label swap + comment event + the feedback
    comment), resume sees it, the resubmit re-opens one gate, and approve resolves it and swaps
    the label to approved. No set-state, no child event bead, and the writer merges it cleanly."""
    names = ("w", "a")
    with Cluster(tmp_path / "cluster", [(n, BD_EMBEDDED) for n in names]) as cluster:
        w, a = (cluster[n] for n in names)
        x = _create(w, "bead x")
        epoch = cluster.hq.place("w").epoch
        writer = _node(w)
        writer.install("w", epoch)
        writer.provision_ident("w")
        w.push().check()
        _replica(a)

        with _as_frame(cluster, a, monkeypatch) as frame_id:
            assert _bh("work", "claim", x, "--as", "dev/a").exit_code == 0
            _commit(a, x, "a.txt", "feat(a): frame a work")
            submitted = _bh("work", "submit", x, "--as", "dev/a")
            assert submitted.exit_code == 0, submitted.output

            write_policy.reset_warned()  # each command is its own process: warn once per command
            bounced = _bh("work", "bounce", x, "-m", "add a test", "--as", "rev/zed")
            assert bounced.exit_code == 0, bounced.output
            assert bounced.output.count("Accepted merge risk") == 1
            assert _open_review_gates(a, x) == []
            assert "review:changes-requested" in _labels(a, x)
            assert "review:pending" not in _labels(a, x)
            comments = [str(c["text"]) for c in _json(a, "comments", x)]
            assert "changes requested by rev/zed: add a test" in comments

            capfd.readouterr()
            resumed = _bh("work", "resume", x, "--as", "dev/a")
            assert resumed.exit_code == 0, resumed.output
            # resume streams the bead's comments: it sees the bounce's feedback and state event
            streamed = capfd.readouterr().out
            assert "changes requested by rev/zed: add a test" in streamed
            _commit(a, x, "b.txt", "test(a): cover frame a work")
            resubmitted = _bh("work", "submit", x, "--as", "dev/a")
            assert resubmitted.exit_code == 0, resubmitted.output
            [gate] = _open_review_gates(a, x)

            write_policy.reset_warned()
            approved = _bh("work", "approve", x, "--as", "rev/zed")
            assert approved.exit_code == 0, approved.output
            assert f"resolved review gate(s) {gate['id']}" in approved.output
            assert approved.output.count("Accepted merge risk") == 1
            assert _open_review_gates(a, x) == []
            labels = _labels(a, x)
            assert "review:approved" in labels
            assert not {"review:pending", "review:changes-requested"} & set(labels)
            assert _state_events(a, x) == ["pending", "changes-requested", "pending", "approved"]
            assert _event_children(_node(a), x) == []  # no set-state, no child event bead
        assert frame_id in frame_merge.list_frames(writer)


def test_a_non_writer_merge_conflict_bounce_records_changes_requested_over_real_bd(
    tmp_path, monkeypatch
):
    """bh-vx6qni.7: a merge that bounces on a non-writer frame under open + shared records
    ``review:changes-requested`` through the state port. Real bd on the replica: the bead was
    approved, the conflict bounce (``record_merge_conflict``, the site ``work merge`` and
    ``work finish`` share; the git probe is stubbed to a fixed path list) swaps the label and
    writes a comment event, and the replica refuses nothing: no ``bd set-state`` child event
    bead, ``review:approved`` gone, the note recorded. Deterministic: no clocks, no retries."""
    names = ("w", "a")
    with Cluster(tmp_path / "cluster", [(n, BD_EMBEDDED) for n in names]) as cluster:
        w, a = (cluster[n] for n in names)
        x = _create(w, "bead x")
        epoch = cluster.hq.place("w").epoch
        writer = _node(w)
        writer.install("w", epoch)
        writer.provision_ident("w")
        w.push().check()
        _replica(a)

        with _as_frame(cluster, a, monkeypatch):
            assert _bh("work", "claim", x, "--as", "dev/a").exit_code == 0
            _commit(a, x, "a.txt", "feat(a): frame a work")
            assert _bh("work", "submit", x, "--as", "dev/a").exit_code == 0
            approved = _bh("work", "approve", x, "--as", "rev/zed")
            assert approved.exit_code == 0, approved.output
            assert "review:approved" in _labels(a, x)

            monkeypatch.setattr(
                work_logic.worktree, "merge_conflict_paths", lambda *_a: (["a.txt"], "")
            )
            where = work_logic.record_merge_conflict(
                None, f"wt/bead/issue/{x}", "main", a.hive, [x], "merge"
            )
            assert where == "a.txt"
            labels = _labels(a, x)
            assert "review:changes-requested" in labels and "review:approved" not in labels
            assert _state_events(a, x)[-1] == "changes-requested"
            assert _event_children(_node(a), x) == []  # no set-state, no child event bead
            notes = str(_json(a, "show", x)[0].get("notes") or "")
            assert "merge conflict: rebase onto main and resolve — a.txt" in notes
