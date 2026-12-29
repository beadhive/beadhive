"""The two losses of bh-hpe1z1 on a REAL planted HQ store, and the copy that undoes each."""

from __future__ import annotations

import json

import pytest

from beadhive import backup, engine, hq, hq_restore, native_backup
from beadhive.run import run
from harness.beads import own_store_env, skip_if_no_bd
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
