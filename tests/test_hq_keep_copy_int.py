"""The two losses of bh-hpe1z1 on a REAL planted HQ store, and the copy that undoes each."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import backup, engine, hq, hq_restore, native_backup
from beadhive.run import run
from harness.beads import own_store_env, skip_if_no_bd
from harness.world import free_port, reap_dolt_server
from test_hq_backup_server_mode_int import (  # noqa: F401 - the two fixtures
    _create_bead,
    _init_server_store,
    _titles,
    own_store_process_env,
    owned_stores,
)

pytestmark = [pytest.mark.integration, pytest.mark.dolt_server, skip_if_no_bd]


def _bd(path, *args) -> str:
    cmd = ["bd", "-C", str(path), *args]
    return run(cmd, check=True, capture=True, env=own_store_env()).stdout or ""


def _records(path) -> dict:
    rows = map(json.loads, _bd(path, "export", "--all").splitlines())
    return {r["id"]: r for r in rows if r.get("_type") == "issue"}


def test_a_restore_into_a_live_hq_can_be_undone(tmp_path, monkeypatch, owned_stores):  # noqa: F811
    live, fresh = owned_stores
    _init_server_store(live, "hq")
    _create_bead(live, "in the backup")
    saved = tmp_path / "set" / "2026-01-01T000000Z"
    saved.mkdir(parents=True)
    assert hq._backup_dolt_native(live, saved, {}, dry_run=False).verified
    _create_bead(live, "written after the backup")
    monkeypatch.setattr(hq_restore.config, "hq_dir", lambda: live)
    chosen = hq_restore.BackupSet(saved, native=saved / "dolt-native")

    out = hq_restore.restore({}, chosen, dry_run=False, confirm=True)

    assert out.ok, out.actions
    assert _titles(live) == {"in the backup"}  # the loss
    (shot,) = backup.migrate_hive_root("local/factory/hq", {}).iterdir()
    back = native_backup.restore_set(
        {},
        live,
        shot,
        slug="local/factory/hq",
        engine=engine.get_engine({}),
        dry_run=False,
        confirm="local/factory/hq",
    )
    assert back.ok, back.problems
    assert _titles(live) == {"in the backup", "written after the backup"}

    # an HQ with no bead yet, what a restore is often run into, still restores
    _init_server_store(fresh, "hq")
    monkeypatch.setattr(hq_restore.config, "hq_dir", lambda: fresh)
    out = hq_restore.restore({}, chosen, dry_run=False, confirm=True)
    assert out.ok, out.actions
    assert _titles(fresh) == {"in the backup"}


def test_a_pruned_bead_and_the_hq_text_it_rewrote_come_back(monkeypatch, owned_stores):  # noqa: F811
    live, _ = owned_stores
    _init_server_store(live, "hq")
    _bd(live, "create", "native", "--id", "hq-n1", "-d", "see zz-d1 for detail")
    _bd(live, "create", "derived", "--id", "zz-d1", "--force", "-d", "edited only on HQ")
    _bd(live, "comment", "zz-d1", "a comment on the copy")
    _bd(live, "dep", "add", "hq-n1", "zz-d1")
    monkeypatch.setattr(hq, "_hq_dir_or_exit", lambda: live)

    hq.prune_aggregate(confirm=True)

    after = _records(live)
    assert set(after) == {"hq-n1"}
    assert after["hq-n1"]["description"] != "see zz-d1 for detail"  # the delete rewrote it
    (copy,) = backup.hq_root().glob("pruned-*.jsonl")
    _bd(live, "import", "--allow-stale", str(copy))
    back = _records(live)
    assert back["zz-d1"]["description"] == "edited only on HQ"
    assert [c["text"] for c in back["zz-d1"]["comments"]] == ["a comment on the copy"]
    assert back["hq-n1"]["description"] == "see zz-d1 for detail"
    assert [d["depends_on_id"] for d in back["hq-n1"]["dependencies"]] == ["zz-d1"]


# ---- the printed commands, run as printed, on an HQ made by `bh hq init` --------------------


@pytest.fixture
def hosts(tmp_path, monkeypatch):
    """``hosts(name)`` makes (or returns to) a host with its own HQ and shared server."""
    made: dict = {}
    monkeypatch.chdir(tmp_path)  # outside any checkout, as an operator recovering HQ may be
    monkeypatch.setenv("BD_NON_INTERACTIVE", "1")
    monkeypatch.delenv("BH_HQ", raising=False)

    def use(name: str):
        host = made.get(name)
        new = host is None
        if new:
            host = made[name] = SimpleNamespace(
                home=tmp_path / name, server=tmp_path / f"{name}-server", port=free_port()
            )
        monkeypatch.setenv("BH_HOME", str(host.home))
        monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(host.server))
        monkeypatch.setenv("BEADS_DOLT_SERVER_PORT", str(host.port))
        if new:
            _bh("config", "init")
            _bh("hq", "init")
        return host

    yield use
    for host in made.values():
        reap_dolt_server(host.server)


def _sh(argv, *, ok=True) -> str:
    if argv[0] == "bh":
        argv = [sys.executable, "-m", "beadhive", *argv[1:]]
    res = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    assert (res.returncode == 0) is ok, f"{argv}\n{res.stdout}\n{res.stderr}"
    return res.stdout


def _bh(*args, ok=True) -> str:
    return _sh(["bh", *args], ok=ok)


def _hq_titles() -> set[str]:
    return {row["title"] for row in json.loads(_bh("hq", "bd", "list", "--json"))}


def _take_set(host) -> Path:
    """A pre-push set of the host's HQ, as `hq init` takes one before its first push."""
    saved = host.home / "backups" / "hq" / "2026-01-01T000000Z"
    saved.mkdir(parents=True)
    assert hq._backup_dolt_native(host.home / "hq", saved, {}, dry_run=False).verified
    assert hq._backup_jsonl(host.home / "hq", saved, {}, dry_run=False).verified
    return saved


def _printed_undo(out: str) -> list[str]:
    (line,) = [line for line in out.splitlines() if "to undo: " in line]
    return shlex.split(line.split("to undo: ", 1)[1])


def test_the_printed_undo_of_a_restore_runs_as_printed(hosts):
    host = hosts("one")
    _bh("hq", "bd", "create", "in the backup")
    saved = _take_set(host)
    _bh("hq", "bd", "create", "written after the backup")

    undo = _printed_undo(_bh("hq", "restore", "--from", str(saved), "--confirm"))

    assert _hq_titles() == {"in the backup"}
    assert undo[:3] == ["bh", "backup", "restore"]
    _sh(undo)
    assert _hq_titles() == {"in the backup", "written after the backup"}


def test_the_printed_undo_on_a_re_made_hq_runs_as_printed(hosts):
    """The usual recovery: `hq init` again, then restore the old HQ. The replaced store is another
    project, which `bh backup restore` refuses, so bd's own command is printed."""
    old = hosts("old")
    _bh("hq", "bd", "create", "from the old HQ")
    saved = _take_set(old)
    new = hosts("new")
    _bh("hq", "bd", "create", "written on the new HQ")
    copied = shutil.copytree(saved, new.home / "backups" / "hq" / saved.name)

    out = _bh("hq", "restore", "--from", str(copied), "--confirm")

    undo = _printed_undo(out)
    assert _hq_titles() == {"from the old HQ"}
    assert undo[0] == "bd"
    shot = Path(undo[-2]).parent
    refused = subprocess.run(
        [sys.executable, "-m", "beadhive", "backup", "restore", str(shot), "--hq", "--confirm"]
        + ["local/factory/hq"],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert refused.returncode and "PROJECT IDENTITY MISMATCH" in refused.stdout + refused.stderr
    _sh(undo)
    assert _hq_titles() == {"written on the new HQ"}


def _other_hive(tmp_path) -> list[str]:
    """A second hive on the host's shared server; returns the command that lists it."""
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=other, check=True)
    init = ["bd", "init", "--prefix", "zz", "--shared-server", "--skip-agents", "--skip-hooks"]
    subprocess.run([*init, "--non-interactive"], cwd=other, check=True, capture_output=True)
    _sh(["bd", "-C", str(other), "create", "theirs"])
    return ["bd", "-C", str(other), "list"]


def _documented_rebuild() -> tuple[list[str], list[str]]:
    """The commands and the folders of the numbered steps in docs/HQ.md, as written there."""
    text = (Path(__file__).parents[1] / "docs" / "HQ.md").read_text()
    section = text.split("### Rebuild an HQ that does not open", 1)[1].split("\n## ", 1)[0]
    steps = section[section.index("\n1. ") :]
    commands = re.findall(r"`((?:bd|bh) [^`]+)`", steps)
    folders = re.findall(r"`(\.beads/|\$BEADS_SHARED_SERVER_DIR/[^`]+)`", steps)
    return commands, folders


@pytest.mark.reads_repo(paths=["docs/HQ.md"])
def test_the_documented_rebuild_works_on_a_running_server(hosts, tmp_path):
    host = hosts("one")
    theirs = _other_hive(tmp_path)
    _bh("hq", "bd", "create", "in the backup")
    saved = _take_set(host)
    database = host.server / "dolt" / "hq"
    reap_dolt_server(host.server)
    (database / ".dolt" / "repo_state.json").rename(tmp_path / "repo_state.json")
    _sh(["bd", *theirs[1:3], "dolt", "start"])  # the server answers; HQ does not open
    _sh(theirs)
    _bh("hq", "bd", "list", ok=False)
    out = _bh("hq", "restore", "--from", str(saved), "--confirm", ok=False)
    assert "nothing was changed" in out and "docs/HQ.md" in out, out

    (stop, *restores), (beads, folder) = _documented_rebuild()

    assert stop == "bd dolt stop" and len(restores) == 2
    _sh(["bd", "-C", str(host.home / "hq"), *stop.split()[1:]])
    (host.home / "hq" / beads).rename(host.home / "beads.aside")
    assert Path(os.path.expandvars(folder)) == database
    database.rename(host.home / "database.aside")
    for command in restores:
        _sh(shlex.split(command.replace("<set>", shlex.quote(str(saved)))))
    assert _hq_titles() == {"in the backup"}
    assert "theirs" in _sh(theirs)


def test_a_healthy_store_that_bd_refuses_gets_no_rebuild_advice(hosts):
    host = hosts("one")
    _bh("hq", "bd", "create", "in the backup")
    saved = _take_set(host)
    newer = "INSERT INTO schema_migrations (version) VALUES (9999)"  # a later bd's store
    _sh(["bd", "-C", str(host.home / "hq"), "sql", newer])

    out = _bh("hq", "restore", "--from", str(saved), "--confirm", ok=False)

    assert "schema" in out.lower() and "nothing was changed" in out, out
    assert "docs/HQ.md" in out
    assert "move aside" not in out and "--level jsonl" not in out
