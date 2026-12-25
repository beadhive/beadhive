"""The claim's pull-skip proof on a real, disposable Dolt store (bh-izfwlg).

A ``dolt`` store with a ``file://`` remote under ``tmp_path``; the writer row and the HQ lease
are fakes, the head read, the record and the push are real. A restore is a copy of the store
directory put back, which tells nothing to remove the record: the record alone must refuse.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from beadhive import engine, fence_data, fence_data_port, registry, work
from beadhive.modules.work.adapters import state_pull
from beadhive.modules.work.application import state_pull as proof
from harness.writer_fencing import BD_SERVER, Cluster

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("dolt") is None, reason="dolt not installed"),
]

ME = "frame-me"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    monkeypatch.setenv("DOLT_ROOT_PATH", str(tmp_path / "doltroot"))
    monkeypatch.setattr(registry, "entry_for_dir", lambda cfg, main: {"prefix": "mr"})
    hive = tmp_path / "hive"
    db = hive / ".beads" / "embeddeddolt" / "mr"
    db.mkdir(parents=True)
    (hive / ".beads" / "metadata.json").write_text(
        json.dumps({"dolt_mode": "embedded", "dolt_database": "mr"})
    )
    (tmp_path / "doltroot").mkdir()
    (tmp_path / "bhhome").mkdir()
    (tmp_path / "bhhome" / "config.yaml").write_text("{}\n")
    (tmp_path / "remote").mkdir()

    def dolt(*args, check=True):
        return subprocess.run(["dolt", *args], cwd=db, check=check, capture_output=True, text=True)

    dolt("config", "--global", "--add", "user.name", "t")
    dolt("config", "--global", "--add", "user.email", "t@t.invalid")
    dolt("init")
    dolt("remote", "add", "origin", f"file://{tmp_path / 'remote'}")
    dolt("sql", "-q", "CREATE TABLE t (i INT PRIMARY KEY)")
    dolt("add", "-A")
    dolt("commit", "-m", "schema")
    dolt("push", "origin", "main")
    monkeypatch.setattr(
        fence_data_port, "fence_data_for", lambda _p, main: fence_data.node_for(main)
    )
    reads = proof.Reads(
        writer=lambda cfg, main: proof.Writer("mr", ME, 7, "rev-7"),
        head=state_pull.local_head,
        lease=lambda prefix: ("lease-7", ME, 7),
        boot=lambda: "boot-1",
    )

    def claim() -> bool:
        """One claim refresh; returns whether it pulled."""
        gate = state_pull.gate({}, hive, reads=reads)
        if gate.skip:
            return False
        dolt("pull", "origin", "main")
        gate.succeeded()
        return True

    def write(row: int) -> None:
        dolt("sql", "-q", f"INSERT INTO t VALUES ({row})")
        dolt("add", "-A")
        dolt("commit", "-m", f"row {row}")

    def push(backend=None) -> int:
        """The managed push, with ``bd dolt push`` replaced by the real ``dolt push``."""
        backend = backend or engine.BdEngine()

        def run(args, cwd, **_kwargs):
            done = dolt("push", "origin", "main", check=False)
            return subprocess.CompletedProcess(args, done.returncode, done.stdout, done.stderr)

        monkeypatch.setattr(backend, "_state_call", run)
        return backend.push_state(hive, commit=False).returncode

    def backup(name: str) -> None:
        shutil.copytree(db, tmp_path / name, symlinks=True)

    def restore(name: str) -> None:
        shutil.rmtree(db)
        shutil.copytree(tmp_path / name, db, symlinks=True)

    return SimpleNamespace(
        hive=hive, dolt=dolt, claim=claim, write=write, push=push, backup=backup, restore=restore
    )


def test_a_restore_to_between_the_pull_and_the_push_pulls(world):
    assert world.claim() is True
    world.write(1)
    assert world.push() == 0
    world.backup("between")
    world.write(2)
    assert world.push() == 0
    assert world.claim() is False

    world.restore("between")

    assert world.claim() is True


@pytest.mark.dolt_server
@pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed")
def test_bd_dolt_push_leaves_the_tracking_ref_naming_what_it_sent(tmp_path, monkeypatch):
    """What moving the record forward rests on, on a real server-mode store: without it every
    push would remove the record."""
    with Cluster(tmp_path / "cl", [("w", BD_SERVER)]) as cluster:
        w = cluster["w"]
        node = fence_data.FenceNode(
            fence_data.BdServerEngine(w.hive, env=engine.no_auto_push_env(w.env))
        )
        monkeypatch.setattr(fence_data_port, "fence_data_for", lambda _prefix, _main: node)
        before = state_pull.local_head(w.hive, "mr")
        w.create_issue("one").check()
        w.push().check()
        local = state_pull.local_head(w.hive, "mr")
        sent = state_pull.local_head(w.hive, "mr", local.head, proof.TRACKING)
    assert local.head != before.head
    assert sent.head == local.head and sent.descends
    assert local.remote


@pytest.mark.dolt_server
@pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed")
def test_a_raw_push_then_a_hard_reset_pulls_and_refuses_the_second_claim(tmp_path, monkeypatch):
    """Nothing told the record about that push, and the store still holds the record's head:
    only the tracking ref, left ahead of ``main``, shows the remote has more."""
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    (tmp_path / "bhhome").mkdir()
    (tmp_path / "bhhome" / "config.yaml").write_text("{}\n")
    monkeypatch.setattr(registry, "entry_for_dir", lambda cfg, main: {"prefix": "mr"})
    with Cluster(tmp_path / "cl", [("w", BD_SERVER)]) as cluster:
        w = cluster["w"]
        bead = json.loads(w.create_issue("contested").check().stdout)["id"]
        w.push().check()
        for key, value in engine.no_auto_push_env(w.env).items():
            monkeypatch.setenv(key, value)
        node = fence_data.FenceNode(
            fence_data.BdServerEngine(w.hive, env=engine.no_auto_push_env(w.env))
        )
        monkeypatch.setattr(fence_data_port, "fence_data_for", lambda _prefix, _main: node)
        reads = proof.Reads(
            writer=lambda cfg, main: proof.Writer("mr", ME, 7, "rev-7"),
            head=state_pull.local_head,
            lease=lambda prefix: ("lease-7", ME, 7),
            boot=lambda: "boot-1",
        )
        monkeypatch.setattr(state_pull, "live_reads", lambda seconds=0: reads)
        pulls: list[str] = []
        real_pull = engine.BdEngine.pull_state

        def pull_state(self, cwd, **kwargs):
            pulls.append(str(cwd))
            return real_pull(self, cwd, **kwargs)

        monkeypatch.setattr(engine.BdEngine, "pull_state", pull_state)

        def claim(actor: str):
            """The claim's refresh, then the claim itself."""
            work._pull_state({}, w.hive)
            return w.bd("update", bead, "--claim", "--actor", actor)

        work._pull_state({}, w.hive)
        before = state_pull.local_head(w.hive, "mr").head
        claim("dev/a").check()
        w.bd("dolt", "push").check()
        assert len(pulls) == 1  # A's claim skipped its pull
        w.sql(f"CALL DOLT_RESET('--hard', '{before}')").check()
        assert state_pull.local_head(w.hive, "mr", before).descends  # the record's head is here

        second = claim("dev/b")

        assert len(pulls) == 2
        assert second.returncode != 0, second.stdout
        assert json.loads(w.bd("show", bead, "--json").check().stdout)[0]["assignee"] == "dev/a"
