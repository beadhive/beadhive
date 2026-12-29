"""``bh hq restore`` (native level) and ``bh hq prune-aggregate`` keep a copy first (bh-hpe1z1).

Both destroy HQ data: the restore overwrites the live store in place, the prune deletes beads.
Each now saves what it is about to destroy, and does nothing if it cannot.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer

from beadhive import backup, hq, hq_restore, native_backup

# ---- hq restore, native level ---------------------------------------------------------------


class _Engine:
    def __init__(self, calls):
        self.calls = calls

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

    def take(cfg, hive_dir, **kw):
        calls.append(("snapshot", hive_dir, kw))
        result.set_dir.mkdir(exist_ok=True)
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
    assert snapshot[2]["slug"] == "local/factory/hq"
    text = "\n".join(out.actions)
    assert f"pre-restore snapshot of the live store: {native.result.set_dir}" in text
    assert f"backup restore {native.result.set_dir} --hq --confirm local/factory/hq" in text
    assert stat.S_IMODE(native.result.set_dir.stat().st_mode) == 0o700


def test_a_failed_snapshot_overwrites_nothing_and_says_so(native):
    native.result.ok, native.result.errors = False, ["JSONL export failed: disk full"]

    out = _restore(native, dry_run=False, confirm=True)

    assert not out.ok
    assert "restore" not in native.calls
    text = "\n".join(out.actions)
    assert "nothing was overwritten: JSONL export failed: disk full" in text
    assert f"bd -C {native.live} backup restore {native.chosen.native} --force" in text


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
            Path(args[-1]).write_text("".join(json.dumps(r) + "\n" for r in state.records))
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
    assert f"copy of what is deleted: {copy} (with 2 HQ bead(s)" in capsys.readouterr().out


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
