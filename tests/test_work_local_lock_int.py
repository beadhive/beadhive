"""bh-vx6qni.5 acceptance on the real-bd embedded fixture: a non-writer frame under
``hive.write_policy: open`` + ``work.integration.mode: shared`` runs ``bh work merge`` of an
approved bead with NO bd merge-slot write and lands it through the compare-and-swap push.

Every HOME / DOLT_ROOT_PATH / BH_HOME / data dir and every bare remote lives under ``tmp_path``
(``harness.writer_fencing.Cluster``); nothing real is touched. The claim / submit / approve setup
runs with the engine's replica-ident refusal bypassed (those verbs are other beads' surface: the
fixture only needs the approved bead); the merge phase runs with it live, so a refused write
fails the test.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import (
    bd as bd_mod,
)
from beadhive import (
    cli,
    config_store,
    engine,
    fence_data,
    host,
    hq_trust_profile,
    work_review,
    write_policy,
)
from harness.writer_fencing import BD_EMBEDDED, Cluster
from test_frame_merge_int import _create, _node, _replica

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dolt_server,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None, reason="bd/dolt not installed"
    ),
]

_CONFIG = """providers: [github]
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
    home = frame.dir / "bh"
    home.mkdir(exist_ok=True)
    config = home / "config.yaml"
    config.write_text(_CONFIG.format(frame=frame.name))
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
        yield home
    config_store.clear_load_cache()
    write_policy.reset_warned()


def _bh(*args):
    result = CliRunner().invoke(cli.app, list(args))
    return result


def _fake_session(monkeypatch):
    """The Beads-API session approve uses, emulated with the equivalent bd writes."""

    def factory(main, entry):
        class Fake:
            def get_issue(self, bead):
                data = bd_mod.json(["show", bead], main)
                row = data[0] if isinstance(data, list) else data
                return types.SimpleNamespace(
                    status=row.get("status", ""),
                    assignee=row.get("assignee", "") or "",
                    labels=row.get("labels") or [],
                    revision=None,
                )

            def update_issue(self, bead, request):
                args = ["update", bead]
                for label in list(getattr(request.patch, "remove_labels", None) or []):
                    args += ["--remove-label", label]
                bd_mod.run(args, main, capture=True)

            def add_comment(self, bead, request):
                bd_mod.run(["comments", "add", bead, request.text], main, capture=True)

        return contextlib.nullcontext(Fake())

    monkeypatch.setattr(work_review, "session_factory", factory)


def test_non_writer_shared_merge_takes_no_bd_merge_slot_and_lands_through_the_cas_push(
    real_home_guard, legacy_stateful_test_scope, tmp_path, monkeypatch
):
    with Cluster(tmp_path / "cluster", [(n, BD_EMBEDDED) for n in ("w", "a")]) as cluster:
        w, a = cluster["w"], cluster["a"]
        x = _create(w, "bead x")
        w.bd("config", "set", "bh.pairing.secret_scan.enabled", "false").check()
        writer = _node(w)
        writer.install("w", cluster.hq.place("w").epoch)
        writer.provision_ident("w")
        w.push().check()
        _replica(a)
        # a real frame bootstraps zero-footprint: .beads/ excluded, main = origin/main
        env = {**os.environ, **a.env}
        subprocess.run(["git", "reset", "-q", "origin/main"], cwd=a.hive, check=True, env=env)
        with open(a.hive / ".git" / "info" / "exclude", "a") as fh:
            fh.write("\n.beads/\n")
        _fake_session(monkeypatch)

        real_refusal = engine._replica_ident_refusal
        state = {"bypass": True, "procs": [], "refusals": []}

        def refusal(cwd, args):
            out = real_refusal(cwd, args)
            if out and state["bypass"]:
                return fence_data.ensure_replica_ident(Path(cwd), role="branch")
            if out:
                state["refusals"].append(list(map(str, args)))
            return out

        monkeypatch.setattr(engine, "_replica_ident_refusal", refusal)
        real_popen = subprocess.Popen

        class Spy(real_popen):
            def __init__(self, args, *pa, **kw):
                argv = [str(t) for t in (args if isinstance(args, (list, tuple)) else [args])]
                if not state["bypass"] and argv and os.path.basename(argv[0]) == "bd":
                    state["procs"].append(argv[1:])
                super().__init__(args, *pa, **kw)

        monkeypatch.setattr(subprocess, "Popen", Spy)

        with _as_frame(cluster, a, monkeypatch) as home:
            assert _bh("work", "claim", x, "--as", "dev/a").exit_code == 0
            tree = next(p for p in (a.dir / "wts").rglob("*") if p.is_dir() and p.name == x)
            (tree / "a.txt").write_text("a\n")
            subprocess.run(["git", "add", "-A"], cwd=tree, check=True, env=env)
            subprocess.run(
                ["git", "commit", "-qm", "feat(a): frame a work"], cwd=tree, check=True, env=env
            )
            assert _bh("work", "submit", x, "--as", "dev/a").exit_code == 0
            assert _bh("work", "approve", x, "--as", "rev/zed").exit_code == 0

            state["bypass"] = False
            result = _bh("work", "merge", x)

            assert result.exit_code == 0, result.output
            slot = [argv for argv in state["procs"] if "merge-slot" in argv]
            assert slot == []  # no bd merge-slot write, not even a check
            # `gate list` and the `--set-metadata git.commits` linkage are bh-vx6qni.4's (write
            # audit); the slot and swarm verbs are this bead's, and none was refused
            assert [r for r in state["refusals"] if r[0] in ("merge-slot", "swarm")] == []
            local_tip = subprocess.run(
                ["git", "rev-parse", "main"], cwd=a.hive, capture_output=True, text=True, env=env
            ).stdout.strip()
            remote = subprocess.run(
                ["git", "ls-remote", "origin", "refs/heads/main"],
                cwd=a.hive,
                capture_output=True,
                text=True,
                env=env,
            ).stdout.split()[0]
            assert remote == local_tip != ""
            assert (home / "state" / "merge-lock-fx.lock").exists()
            shown = json.loads(a.bd("show", x, "--json").check().stdout)
            row = shown[0] if isinstance(shown, list) else shown
            assert row["status"] == "closed"
