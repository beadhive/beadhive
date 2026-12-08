"""Two-frame end to end for ``open`` + ``work.integration.mode: shared`` (bh-gh7nqp).

The whole loop on the bh-xwy5x multi-frame fixture (:mod:`harness.writer_fencing`): real bd
(embedded), real Dolt, real git, with a writer ``w`` and two non-writer replicas ``a`` and ``b``.
Every ``HOME``, ``DOLT_ROOT_PATH``, ``BH_HOME`` and worktree root is under ``tmp_path`` and the
one bare remote (``cluster.remote``) is both the hive's Dolt remote and the git origin the frames
integrate through, so nothing here touches a real origin or config. Each replica acts in-process
under the ``open`` trust profile with ``work.beads.route: cli``; the writer is offline (runs
nothing) until the point the test brings it back and merges the frame refs in an explicit order
(frame ids are random, so ``list_frames`` order would be a coin flip).

The races are deterministic: frame B's whole ``bh work merge`` runs inside frame A's land, just
before A's lease push (a wrapper over ``worktree.shared_push``) — no sleeps, no clocks.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from beadhive import double_claims, frame_merge, identity, registry, worktree
from beadhive.config_consumer_ports import work_settings as work_config
from harness.writer_fencing import BD_EMBEDDED, Cluster
from test_frame_merge_int import Clock, _create, _node, _replica
from test_open_shared_gates_int import (
    _as_frame as _single_frame,
)
from test_open_shared_gates_int import (
    _bh,
    _config,
    _json,
    _labels,
    _open_review_gates,
    _publish,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None or shutil.which("git") is None,
        reason="bd/dolt/git not installed",
    ),
]

REVIEWER = "rev/zed"


@contextlib.contextmanager
def _as_frame(cluster, frame, monkeypatch):
    """:func:`_single_frame`, plus the per-process ``workspace_identity`` memo dropped on each
    switch (a real ``bh`` verb is one process per frame; here one process plays every frame)."""
    identity.workspace_identity.cache_clear()
    with _single_frame(cluster, frame, monkeypatch) as frame_id:
        yield frame_id
    identity.workspace_identity.cache_clear()


def _git(frame, *args: str, cwd: Path | None = None) -> str:
    env = {**os.environ, **frame.env}
    out = subprocess.run(
        ["git", *args], cwd=cwd or frame.hive, check=True, capture_output=True, text=True, env=env
    )
    return out.stdout.strip()


def _bare(cluster, *args: str) -> str:
    out = subprocess.run(
        ["git", "--git-dir", str(cluster.remote.path), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def _remote_main(cluster) -> str:
    return _bare(cluster, "rev-parse", "refs/heads/main")


def _remote_files(cluster) -> set[str]:
    return set(_bare(cluster, "ls-tree", "-r", "--name-only", "refs/heads/main").split())


def _is_ancestor(cluster, older: str, newer: str) -> bool:
    res = subprocess.run(
        ["git", "--git-dir", str(cluster.remote.path), "merge-base", "--is-ancestor", older, newer]
    )
    return res.returncode == 0


def _tree(frame, bead: str) -> Path:
    return frame.dir / "wts" / "frames" / frame.name / "hive" / bead


def _write_commit(frame, bead: str, name: str, content: str, subject: str) -> str:
    tree = _tree(frame, bead)
    (tree / name).write_text(content)
    _git(frame, "add", "-A", cwd=tree)
    _git(frame, "commit", "-qm", subject, cwd=tree)
    return _git(frame, "rev-parse", "HEAD", cwd=tree)


def _status(frame, bead: str) -> str:
    row = _json(frame, "show", bead)
    return str((row[0] if isinstance(row, list) else row).get("status"))


def _writer_status(writer, bead: str) -> str:
    return str(writer.query(f"SELECT status FROM issues WHERE id = '{bead}'")[0]["status"])


@contextlib.contextmanager
def _boot(tmp_path, titles: tuple[str, ...], *, b_max_commits: int | None = None):
    """A writer ``w`` and replicas ``a`` / ``b`` with beads `titles` (yielded as ids), the writer
    then offline. A replica bootstraps zero-footprint like a real frame: ``.beads/`` excluded and
    its git ``main`` equal to ``origin/main``."""
    names = ("w", "a", "b")
    with Cluster(tmp_path / "cluster", [(n, BD_EMBEDDED) for n in names]) as cluster:
        w, a, b = (cluster[n] for n in names)
        beads = [_create(w, title) for title in titles]
        w.bd("config", "set", "bh.pairing.secret_scan.enabled", "false").check()
        writer = _node(w)
        writer.install("w", cluster.hq.place("w").epoch)
        writer.provision_ident("w")
        w.push().check()
        for frame in (a, b):
            _replica(frame)
            _git(frame, "reset", "-q", "origin/main")
            with open(frame.hive / ".git" / "info" / "exclude", "a") as fh:
                fh.write("\n.beads/\n")
            home = frame.dir / "bh"
            home.mkdir(exist_ok=True)
            text = _config(frame.name)
            if frame is b and b_max_commits is not None:
                text = text.replace(
                    "    work:\n", f"    work:\n      max_commits: {b_max_commits}\n", 1
                )
            (home / "config.yaml").write_text(text)
        yield cluster, w, a, b, writer, beads


def _develop_and_approve(frame, bead: str, name: str, content: str, subject: str) -> str:
    claimed = _bh("work", "claim", bead, "--as", f"dev/{frame.name}")
    assert claimed.exit_code == 0, claimed.output
    sha = _write_commit(frame, bead, name, content, subject)
    submitted = _bh("work", "submit", bead, "--as", f"dev/{frame.name}")
    assert submitted.exit_code == 0, submitted.output
    approved = _bh("work", "approve", bead, "--as", REVIEWER)
    assert approved.exit_code == 0, approved.output
    return sha


def _merge_frames(cluster, writer, w, tmp_path, monkeypatch, frames: list[str]) -> dict:
    """The writer returns and merges `frames` in the given order; the double-claim ledger goes to
    a scratch BH_HOME."""
    with monkeypatch.context() as m:
        for key, value in w.env.items():
            m.setenv(key, value)
        m.setenv("BH_HOME", str(tmp_path / "writer-home"))
        ctx = frame_merge.WriterContext(cluster.prefix, writer, "w", w.hive)
        outcomes = frame_merge.merge_hive(
            ctx, frames=frames, now=Clock(), path=tmp_path / "frame-merge.json"
        )
    return {outcome.frame: outcome for outcome in outcomes}


def test_disjoint_beads_land_concurrently_writer_offline_then_merge_state(tmp_path, monkeypatch):
    """Rows: frames A and B claim disjoint beads, develop, submit and land concurrently (B's land
    runs inside A's, before A's push) — both commits reach origin main and nothing is forced;
    with the writer offline both frames landed code and the writer holds no closure; when it
    returns, both frame refs merge cleanly and both beads are closed on it."""
    with _boot(tmp_path, ("bead x", "bead y")) as (cluster, w, a, b, writer, beads):
        x, y = beads
        tip0 = _remote_main(cluster)
        with _as_frame(cluster, b, monkeypatch) as frame_b:
            sha_b = _develop_and_approve(b, y, "b.txt", "b\n", "feat(b): frame b work")
        with _as_frame(cluster, a, monkeypatch) as frame_a:
            sha_a = _develop_and_approve(a, x, "a.txt", "a\n", "feat(a): frame a work")
            landed_b: list[str] = []
            racing: list[bool] = []
            real_push = worktree.shared_push

            def race(cfg, entry, sha, expected):
                if not landed_b and not racing:  # B's whole land, before A's lease push
                    racing.append(True)  # B's own land passes through this wrapper: once only
                    with _as_frame(cluster, b, monkeypatch):
                        merged_b = _bh("work", "merge", y)
                        assert merged_b.exit_code == 0, merged_b.output
                    landed_b.append(_remote_main(cluster))
                return real_push(cfg, entry, sha, expected)

            with monkeypatch.context() as m:
                m.setattr(worktree, "shared_push", race)
                merged_a = _bh("work", "merge", x)
            assert merged_a.exit_code == 0, merged_a.output
            assert "after 1 lost race(s)" in merged_a.output
            assert "double claims" in " ".join(merged_a.output.split())  # shared merge-risk warning
            assert _status(a, x) == "closed"
        with _as_frame(cluster, b, monkeypatch):
            assert _status(b, y) == "closed"
            _publish(b)
        with _as_frame(cluster, a, monkeypatch):
            _publish(a)

        # both commits are on origin main, B's land was never rewritten, A's landed on top of it
        final = _remote_main(cluster)
        assert landed_b and landed_b[0] != tip0 and final != landed_b[0]
        assert _is_ancestor(cluster, tip0, landed_b[0]) and _is_ancestor(
            cluster, landed_b[0], final
        )
        assert {"a.txt", "b.txt"} <= _remote_files(cluster)
        assert _is_ancestor(cluster, sha_b, final) and _is_ancestor(cluster, sha_a, final)

        # writer offline: no closure reached it; it returns and merges a then b
        assert _writer_status(writer, x) != "closed" and _writer_status(writer, y) != "closed"
        merged = _merge_frames(cluster, writer, w, tmp_path, monkeypatch, [frame_a, frame_b])
        for frame in (frame_a, frame_b):
            assert merged[frame].status == frame_merge.Status.MERGED, merged[frame].describe()
            assert merged[frame].conflicts == ()
        assert _writer_status(writer, x) == "closed" and _writer_status(writer, y) == "closed"


def test_overlapping_edits_bounce_the_second_land_with_the_conflicting_paths(tmp_path, monkeypatch):
    """Rows: overlapping edits make the second land bounce with the conflicting paths; the
    remote stays at the first land's tip and the bounced bead stays unclosed."""
    with _boot(tmp_path, ("bead x", "bead y")) as (cluster, w, a, b, writer, beads):
        x, y = beads
        with _as_frame(cluster, a, monkeypatch):
            _develop_and_approve(a, x, "shared.txt", "from a\n", "feat(a): frame a edits shared")
        with _as_frame(cluster, b, monkeypatch):
            _develop_and_approve(b, y, "shared.txt", "from b\n", "feat(b): frame b edits shared")
        with _as_frame(cluster, a, monkeypatch):
            merged_a = _bh("work", "merge", x)
            assert merged_a.exit_code == 0, merged_a.output
        landed = _remote_main(cluster)
        with _as_frame(cluster, b, monkeypatch):
            bounced = _bh("work", "merge", y)
            assert bounced.exit_code != 0
            assert "shared.txt" in bounced.output, bounced.output
            assert _status(b, y) != "closed"
            # the bounce is recorded on the bead with the conflicting path
            assert "merge conflict" in _json(b, "show", y)[0]["notes"]
            # and ends review:changes-requested through the state port (bh-aeyuyi.2); the merge
            # output says "bounced" only because the write landed
            labels = _json(b, "show", y)[0]["labels"]
            assert "review:changes-requested" in labels and "review:approved" not in labels
            assert f"bounced {y} to review=changes-requested" in bounced.output
        assert _remote_main(cluster) == landed  # nothing forced, nothing half-landed
        assert _bare(cluster, "show", "refs/heads/main:shared.txt") == "from a"


def test_the_same_bead_claimed_on_both_replicas_warns_and_is_reported_after_the_writer_merge(
    tmp_path, monkeypatch
):
    """Rows: the same bead claimed on both replicas warns where it is visible (each claim prints
    the open-mode write-policy warning) and succeeds on both (the shared merge-risk warning naming
    double claims is printed by ``work merge``); after the writer
    merges the frame refs it is reported on the bead as a double claim naming both holders."""
    with _boot(tmp_path, ("bead x",)) as (cluster, w, a, b, writer, beads):
        [x] = beads
        frames = {}
        for frame in (a, b):
            with _as_frame(cluster, frame, monkeypatch) as frames[frame.name]:
                claimed = _bh("work", "claim", x, "--as", f"dev/{frame.name}")
                assert claimed.exit_code == 0, claimed.output
                # a claim is open-mode only: the shared merge-risk warning (naming double claims)
                # is printed by `work merge`, asserted in the disjoint-land test
                assert "write policy open" in claimed.output
                assert _json(frame, "show", x)[0]["assignee"] == f"dev/{frame.name}"
                _publish(frame)

        merged = _merge_frames(
            cluster, writer, w, tmp_path, monkeypatch, [frames["a"], frames["b"]]
        )
        assert merged[frames["a"]].status == frame_merge.Status.MERGED
        held = merged[frames["b"]]
        assert held.status == frame_merge.Status.CONFLICT
        assert [claim.bead for claim in held.double_claims] == [x]
        rows = writer.query(f"SELECT text FROM comments WHERE issue_id = '{x}'")
        [note] = [r["text"] for r in rows if "double claim" in r["text"]]
        assert f"double claim on {x}" in note
        assert "main" in note and f"refs/dolt/frame/{frames['b']}" in note
        with monkeypatch.context() as m:
            m.setenv("BH_HOME", str(tmp_path / "writer-home"))
            assert double_claims.counts(7 * 86400, now=Clock()) == {cluster.prefix: 1}


def test_a_lagging_frame_submits_a_bead_measured_only_on_its_own_commits(tmp_path, monkeypatch):
    """Rows (bh-vx6qni.3): frame A lands, then frame B (local main still behind origin) claims a
    bead, which forks at origin's tip, not B's stale local main. Its history budget (max_commits
    1, so one foreign land would refuse it), selective validation base and ``work show`` must
    cover only its own commit: the measuring base is the fork point (the landed tip)."""
    with _boot(tmp_path, ("bead x", "bead y"), b_max_commits=1) as (
        cluster,
        w,
        a,
        b,
        writer,
        beads,
    ):
        x, y = beads
        tip0 = _remote_main(cluster)
        with _as_frame(cluster, a, monkeypatch):
            _develop_and_approve(a, x, "a.txt", "a\n", "feat(a): frame a work")
            assert _bh("work", "merge", x).exit_code == 0
        landed = _remote_main(cluster)
        assert landed != tip0

        with _as_frame(cluster, b, monkeypatch):
            assert _bh("work", "claim", y, "--as", "dev/b").exit_code == 0  # forks at landed
            assert _git(b, "rev-parse", "main") == tip0  # B's local main is behind origin
            _write_commit(b, y, "b.txt", "b\n", "feat(b): frame b work")
            submitted = _bh("work", "submit", y, "--as", "dev/b")
            assert submitted.exit_code == 0, submitted.output  # max_commits 1: no foreign land

            cfg = work_config.load()
            entry = registry.current_hive(cfg)
            branch = f"wt/bead/issue/{y}"
            base = worktree.measuring_base(cfg, entry, y, fork_of=branch)  # selective validation
            assert _git(b, "rev-parse", base) == landed
            assert _git(b, "diff", "--name-only", base, branch) == "b.txt"

            shown = _bh("work", "show", y, "--json")
            assert shown.exit_code == 0, shown.output
            payload = json.loads(shown.output.strip().splitlines()[-1])
            assert payload["base"] == landed[:7]
            assert [c["subject"] for c in payload["commits"]] == ["feat(b): frame b work"]
            assert _git(b, "rev-parse", "main") == tip0  # measuring did not move local main
            assert "review:pending" in _labels(b, y) and len(_open_review_gates(b, y)) == 1
