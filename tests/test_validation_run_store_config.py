"""``work.validation_run_store``: the host-scoped key choosing the run-record store adapter.

The key (bh-p65vt6) picks ``filesystem`` (the default, the manifest scan) or ``sqlite`` (the
verified SQLite index over the same manifests) at the one composition point,
``validation_records.run_store_at``. A throwaway ``BH_HOME`` holds the host and fleet documents;
no git, no clock.

| Case | Expected | Tests |
|---|---|---|
| default | filesystem | ``test_the_key_defaults_to_filesystem`` |
| placement | host partition; host set works; fleet set refused; HOST layer only |
  ``test_the_key_is_host_*``, ``test_a_fleet_*``, ``test_an_unreadable_*`` |
| value | only ``filesystem`` / ``sqlite`` accepted | ``test_an_unknown_adapter_is_refused`` |
| composition | ``run_store_at`` picks the adapter from the key, re-read when the file changes |
  ``test_run_store_at_*`` |
"""

from __future__ import annotations

import pytest

from beadhive import config, config_partition, validation_records
from beadhive.modules.work.adapters.run_store_fs import FilesystemRunStore
from beadhive.modules.work.adapters.run_store_index import SqliteIndexRunStore
from beadhive.modules.work.contracts.run_store import RunQuery

KEY = "work.validation_run_store"

FLEET_YAML = """\
schema_version: 1
delimiter: ':'
providers: [github]
managed_repos: []
exclude:
  orgs: []
  repos: []
work:
  validate_cmd: just check
"""


@pytest.fixture
def bh_home(tmp_path, monkeypatch):
    home = tmp_path / "bh-home"
    (home / "hq").mkdir(parents=True)
    monkeypatch.setenv("BH_HOME", str(home))
    for var in ("BH_CONFIG", "WS_CONFIG", "BH_HQ", "WS_HQ"):
        monkeypatch.delenv(var, raising=False)
    (home / "hq" / "fleet.yaml").write_text(FLEET_YAML)
    (home / "config.yaml").write_text("otel:\n  enabled: false\n")
    return home


def test_the_key_defaults_to_filesystem(bh_home):
    assert config.validation_run_store({}) == "filesystem"
    assert config.validation_run_store({"work": {}}) == "filesystem"
    assert config.validation_run_store() == "filesystem"
    assert validation_records.run_store_adapter() == "filesystem"


def test_the_key_is_host_partitioned_and_the_rest_of_work_stays_fleet():
    assert config_partition.partition_of(KEY) == config_partition.HOST
    assert KEY in config_partition.HOST_KEYS
    assert config_partition.partition_of("work.validate_cmd") == config_partition.FLEET


def test_the_key_is_host_set_and_read_from_the_host_document(bh_home):
    res = config.set_value(KEY, "sqlite", scope=config.SCOPE_HOST)

    assert res["ok"] is True, res
    assert "validation_run_store: sqlite" in (bh_home / "config.yaml").read_text()
    assert "validation_run_store" not in (bh_home / "hq" / "fleet.yaml").read_text()
    assert config.validation_run_store() == "sqlite"


def test_a_fleet_scope_set_of_the_key_is_refused(bh_home):
    res = config.set_value(KEY, "sqlite", scope=config.SCOPE_FLEET)

    assert res["ok"] is False
    assert "host-owned" in res["problems"][0]["message"]
    assert "validation_run_store" not in (bh_home / "hq" / "fleet.yaml").read_text()


def test_a_fleet_layer_value_is_never_read():
    """Only the HOST document is read: a per-hive or merged-view value never switches a frame."""
    fleet_shaped = {"managed_repos": [{"prefix": "mr", "work": {"validation_run_store": "sqlite"}}]}
    assert config.validation_run_store(fleet_shaped) == "filesystem"


def test_an_unreadable_host_document_reads_filesystem(bh_home, monkeypatch):
    def broken():
        raise config.ConfigError("planted: host configuration YAML syntax invalid")

    (bh_home / "config.yaml").write_text("work:\n  validation_run_store: sqlite\n")
    monkeypatch.setattr(config, "load_host", broken)

    assert config.validation_run_store() == "filesystem"


def test_an_unknown_adapter_is_refused(bh_home):
    res = config.set_value(KEY, "postgres", scope=config.SCOPE_HOST)

    assert res["ok"] is False
    assert "validation_run_store" not in (bh_home / "config.yaml").read_text()


def test_run_store_at_follows_the_key_and_rereads_a_changed_file(bh_home, tmp_path):
    root = tmp_path / "validation"
    assert type(validation_records.run_store_at(root)) is FilesystemRunStore

    (bh_home / "config.yaml").write_text("work:\n  validation_run_store: sqlite\n")
    store = validation_records.run_store_at(root)
    assert isinstance(store, SqliteIndexRunStore)
    assert store.index_path == root / "index" / "runs.sqlite3"

    (bh_home / "config.yaml").write_text("work:\n  validation_run_store: filesystem\n")
    assert type(validation_records.run_store_at(root)) is FilesystemRunStore


def test_run_store_at_an_explicit_adapter_wins(bh_home, tmp_path):
    root = tmp_path / "validation"
    assert isinstance(validation_records.run_store_at(root, adapter="sqlite"), SqliteIndexRunStore)


def test_rebuild_run_index_reads_the_hives_manifests(tmp_path, monkeypatch):
    root = tmp_path / "validation"
    monkeypatch.setattr(validation_records, "_validation_root", lambda hive, create=False: root)
    FilesystemRunStore(root).write_manifest(
        {"schema": 1, "run_id": "run-a", "tree": "t", "command_hash": "h", "lifecycle": "completed"}
    )

    assert validation_records.rebuild_run_index(tmp_path) == 1
    store = validation_records.run_store_at(root, adapter="sqlite")
    assert [run["run_id"] for run in store.runs(RunQuery(tree="t"))] == ["run-a"]
    assert store.verify() == []
