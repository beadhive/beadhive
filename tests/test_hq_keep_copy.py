"""``bh hq restore`` (native level) and ``bh hq prune-aggregate`` keep a copy first (bh-hpe1z1).

Both destroy HQ data: the restore overwrites the live store in place, the prune deletes beads.
Each now saves what it is about to destroy, and does nothing if it cannot.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer

from beadhive import backup, engine, hq, hq_restore, native_backup

# ---- hq restore, native level ---------------------------------------------------------------


class _Engine:
    project = "one"  # the identity the restored store reports

    def __init__(self, calls):
        self.calls = calls

    def query_rows(self, cwd, sql):
        return [{"value": self.project}]

    def backup_restore(self, cwd, source, *, actor=""):
        self.calls.append("restore")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


@pytest.fixture
def native(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    live = tmp_path / "hq"
    (live / ".beads").mkdir(parents=True)
    calls: list = []
    result = native_backup.SnapshotResult(ok=True, set_dir=tmp_path / "set")
    result.manifest = {"fingerprint": {"components": {"project_id": "one"}}}

    def take(cfg, hive_dir, **kw):
        calls.append(("snapshot", hive_dir, kw))
        return result

    monkeypatch.setattr(hq_restore.config, "hq_dir", lambda: live)
    monkeypatch.setattr(hq_restore.engine, "get_engine", lambda cfg: _Engine(calls))
    monkeypatch.setattr(native_backup, "take_snapshot", take)
    saved = tmp_path / "bhhome" / "backups" / "hq" / "2026-08-01"
    chosen = hq_restore.BackupSet(saved, native=saved / "dolt-native")
    return SimpleNamespace(live=live, calls=calls, result=result, chosen=chosen)


def _restore(native, **kw):
    return hq_restore.restore({}, native.chosen, **kw)


def test_the_live_store_is_snapshotted_before_it_is_overwritten(native):
    out = _restore(native, dry_run=False, confirm=True)

    assert out.ok
    snapshot, restored = native.calls
    assert restored == "restore"
    assert snapshot[1] == native.live
    assert snapshot[2]["purpose"] == "pre-restore" and snapshot[2]["allow_empty"]
    assert snapshot[2]["owner_only"]
    assert snapshot[2]["slug"] == "local/factory/hq"
    text = "\n".join(out.actions)
    assert f"pre-restore snapshot of the live store: {native.result.set_dir}" in text
    assert f"backup restore {native.result.set_dir} --hq --confirm local/factory/hq" in text


def test_a_set_of_another_project_is_brought_back_with_bds_own_command(native, monkeypatch):
    """``backup restore`` refuses it (PROJECT IDENTITY MISMATCH), so it is not what is printed."""
    monkeypatch.setattr(_Engine, "project", "the old HQ")

    out = _restore(native, dry_run=False, confirm=True)

    text = "\n".join(out.actions)
    assert f"bd -C {native.live} backup restore {native.result.set_dir}/dolt-native --force" in text
    assert "--hq" not in text


def test_a_failed_snapshot_overwrites_nothing_and_says_so(native):
    native.result.ok, native.result.errors = False, ["JSONL export failed: disk full"]

    out = _restore(native, dry_run=False, confirm=True)

    assert not out.ok
    assert "restore" not in native.calls
    text = "\n".join(out.actions)
    assert "JSONL export failed: disk full\nnothing was changed" in text
    assert "solve that reason" in text and "bd -C" not in text


def test_a_store_being_written_to_is_never_answered_with_an_overwrite(native):
    native.result.ok, native.result.source_moved = False, True
    native.result.errors = ["source changed during the snapshot: issues"]
    native.chosen.jsonl = native.chosen.directory / "issues.jsonl"

    text = "\n".join(_restore(native, dry_run=False, confirm=True).actions)

    assert "something is writing to HQ: stop it, then run this restore again" in text
    assert "bd -C" not in text and "rebuild" not in text.lower()
    assert "restore" not in native.calls


def test_a_failed_snapshot_prints_the_reason_and_only_points_at_the_rebuild(native):
    native.result.ok, native.result.errors = False, ["registry unreadable: remotes: denied"]

    lines = _restore(native, dry_run=False, confirm=True).actions

    failed = lines.index(
        "✗ pre-restore snapshot of the live store failed: registry unreadable: remotes: denied"
    )
    changed, solve, pointer = lines[failed + 1 :]
    assert changed == "nothing was changed" and "run this restore again" in solve
    assert "docs/HQ.md#rebuild-an-hq-that-does-not-open" in pointer
    assert not any("move" in line or "--level jsonl" in line for line in lines[failed:])


def test_the_snapshot_folder_is_private_before_anything_is_written(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    modes = []

    def write(path):
        modes.append(stat.S_IMODE(path.parent.stat().st_mode))
        raise OSError("stop at the first write")

    monkeypatch.setattr(
        native_backup.registry_snapshot,
        "capture",
        lambda *a, **kw: SimpleNamespace(write=write),
    )
    res = native_backup.take_snapshot(
        {},
        tmp_path,
        slug="local/factory/hq",
        prefix="hq",
        engine=object(),
        tool_versions=dict,
        owner_only=True,
    )

    assert modes == [0o700] and not res.ok


@pytest.mark.parametrize("kw", [{"dry_run": True}, {"dry_run": False, "confirm": False}])
def test_the_plan_names_the_loss_and_the_copy_and_touches_nothing(native, kw):
    out = _restore(native, **kw)

    assert native.calls == []
    text = "\n".join(out.actions)
    assert "lost from the live store: every bead, edit and Dolt commit" in text
    assert "since 2026-08-01 was taken" in text
    assert str(backup.migrate_hive_root("local/factory/hq", {})) in text


def test_with_no_hq_store_there_is_nothing_to_snapshot(native):
    (native.live / ".beads").rmdir()

    assert _restore(native, dry_run=False, confirm=True).ok
    assert native.calls == ["restore"]


# ---- hq prune-aggregate ---------------------------------------------------------------------


def _issue(key, **extra):
    return {"_type": "issue", "id": key, "title": key, **extra}


RECORDS = [
    _issue("zz-d1", description="edited only on HQ"),
    _issue("zz-d10", description="another derived bead"),
    _issue("hq-n1", description="see zz-d1."),
    _issue("hq-n2", dependencies=[{"depends_on_id": "zz-d10"}]),
    _issue("hq-n3", description="zz-d1x, azz-d1 and zz-d1.2 are not it"),
    {"_type": "memory", "key": "k", "value": "v"},
]


@pytest.fixture
def pruning(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    state = SimpleNamespace(deleted=[], records=list(RECORDS), export_code=0)

    def bd(args, cwd):
        if args[0] == "export":
            lines = (json.dumps(r, ensure_ascii=False) + "\n" for r in state.records)
            Path(args[-1]).write_text("".join(lines), encoding="utf-8")
            return SimpleNamespace(returncode=state.export_code, stdout="", stderr="no room")
        assert args[0] == "delete"
        state.deleted.append((args[1:-1], sorted(backup.hq_root().glob("pruned-*.jsonl"))))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hq, "_bd", bd)
    monkeypatch.setattr(hq, "_hq_dir_or_exit", lambda: tmp_path)
    monkeypatch.setattr(
        hq, "hive_derived_ids", lambda d: [] if state.deleted else ["zz-d1", "zz-d10"]
    )
    return state


def _copies() -> list[Path]:
    return sorted(backup.hq_root().glob("*"))


def test_prune_writes_what_it_deletes_before_deleting(pruning, capsys):
    hq.prune_aggregate(confirm=True)

    ((ids, present_at_delete),) = pruning.deleted
    (copy,) = _copies()
    assert ids == ["zz-d1", "zz-d10"] and present_at_delete == [copy]
    assert [json.loads(line) for line in copy.read_text().splitlines()] == RECORDS[:4]
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    out = capsys.readouterr().out
    assert f"copy of what is deleted: {copy} (with 2 HQ bead(s)" in out
    assert "overwrites any newer edit to the beads in the copy" in out


def test_a_line_separator_in_a_beads_text_does_not_block_the_prune(pruning):
    pruning.records[0] = _issue("zz-d1", description="one\x85two\u2028three")

    hq.prune_aggregate(confirm=True)

    (copy,) = _copies()
    assert json.loads(copy.read_text().split("\n")[0]) == pruning.records[0]


def test_the_scratch_of_a_killed_prune_is_removed_and_a_live_ones_is_not(pruning, monkeypatch):
    def kill(pid, signal):
        if pid == 1001:
            raise ProcessLookupError

    monkeypatch.setattr(os, "kill", kill)
    root = backup.hq_root()
    for name in (".pruning-1001-aa", ".pruning-1002-bb", ".pruning-notes"):
        (root / name).mkdir(parents=True)

    hq.prune_aggregate(confirm=True)

    left = {p.name for p in root.iterdir() if p.is_dir()}
    assert left == {".pruning-1002-bb", ".pruning-notes"}


def test_the_copy_survives_the_hq_backup_retention(pruning):
    hq.prune_aggregate(confirm=True)
    (copy,) = _copies()
    for name in ("2030-01-01T000000Z", "2030-01-02T000000Z"):
        (backup.hq_root() / name).mkdir()

    backup.prune_hq_backups({}, keep=1)

    assert copy.is_file()


@pytest.mark.parametrize("broken", ["command", "incomplete", "unwritable"])
def test_prune_deletes_nothing_when_the_copy_fails(pruning, capsys, broken):
    if broken == "command":
        pruning.export_code = 1
    elif broken == "incomplete":
        pruning.records = RECORDS[1:]
    else:
        backup.hq_root().parent.mkdir(parents=True)
        backup.hq_root().write_text("a file where the directory goes")

    with pytest.raises(typer.Exit):
        hq.prune_aggregate(confirm=True)

    assert pruning.deleted == []
    assert "nothing was deleted" in capsys.readouterr().err
    if broken != "unwritable":
        assert _copies() == []  # no half copy either


@pytest.mark.parametrize("kw", [{"dry_run": True}, {}])
def test_the_prune_preview_names_every_bead_and_where_the_copy_goes(pruning, capsys, kw):
    hq.prune_aggregate(**kw)

    out = capsys.readouterr().out
    assert "Would delete: zz-d1, zz-d10" in out
    assert f"pruned-*.jsonl file in {backup.hq_root()}" in out
    assert pruning.deleted == [] and _copies() == []


def test_bds_reason_on_stdout_is_not_reduced_to_an_exit_code(tmp_path, monkeypatch):
    """``bd sql --json`` reports a stopped server on stdout; "exit 1" tells a person nothing."""
    said = SimpleNamespace(returncode=1, stdout='{\n  "error": "server unreachable"\n}', stderr="")
    bd_engine = engine.BdEngine()
    monkeypatch.setattr(bd_engine, "invoke", lambda *a, **kw: said)

    assert bd_engine.read_registry(tmp_path).error == "remotes: server unreachable"
