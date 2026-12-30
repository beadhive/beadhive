"""Focused contracts for the effective-config read caches: the process-local memo, and the
cross-process cache at the config_store seam (bh-jnx6ag, bh-qrsec).

A process that read and verified the committed HQ snapshot live leaves the effective config it
derived for the next process on the host. The cross-process tests below pin when that entry may
be served and when it must not be: every mismatch, every doubtful file and every change in what
was verified is a miss that runs the full live read again and rewrites the entry. One process is
one ``config.load()`` there (outside ``process_load_memo`` nothing else is reused between
calls), and the clock is faked; nothing sleeps.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import beadhive
from beadhive import (
    config,
    config_publish_signal,
    config_refresh,
    config_store,
    host_roles,
    hq_control_plane,
    hq_document_validation,
)
from beadhive.hq_sql_config import SqlConfigUnavailable
from beadhive.modules.config.adapters import validation_verdicts
from beadhive.modules.config.domain.ports import FleetConfigDocument, FleetConfigSnapshot

# The remembered validation passes fingerprint the validator by the content of the beadhive
# modules in use, so a live trusted SQL read here reads the source.
pytestmark = pytest.mark.reads_repo(paths=["src/beadhive/**"])


def _write_layers(home: Path) -> tuple[Path, Path]:
    host = home / "config.yaml"
    fleet = home / "hq" / "fleet.yaml"
    fleet.parent.mkdir(parents=True)
    host.write_text("otel:\n  enabled: false\n")
    fleet.write_text("work:\n  validate_cmd: focused\n")
    return host, fleet


def test_repeated_load_parses_each_unchanged_layer_once(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    _write_layers(tmp_path)
    config_store.clear_load_cache()
    original = config_store.load_path
    calls: list[Path] = []

    def counted(api, path, *, missing_ok=False):
        calls.append(path)
        return original(api, path, missing_ok=missing_ok)

    monkeypatch.setattr(config_store, "load_path", counted)
    assert config.load() == config.load()
    assert calls == [config.config_path(), config.fleet_path()]


def test_concurrent_first_legacy_load_parses_each_layer_once(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    _write_layers(tmp_path)
    config_store.clear_load_cache()
    original = config_store.load_path
    calls: list[Path] = []
    ready = threading.Barrier(3)
    values = []

    def counted(api, path, *, missing_ok=False):
        calls.append(path)
        return original(api, path, missing_ok=missing_ok)

    def load_together():
        ready.wait()
        values.append(config.load())

    monkeypatch.setattr(config_store, "load_path", counted)
    workers = [threading.Thread(target=load_together) for _ in range(2)]
    for worker in workers:
        worker.start()
    ready.wait()
    for worker in workers:
        worker.join(timeout=5)
        assert not worker.is_alive()
    assert values[0] == values[1]
    assert calls == [config.config_path(), config.fleet_path()]


def test_caller_mutation_cannot_corrupt_the_cached_view(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    _write_layers(tmp_path)
    config_store.clear_load_cache()

    first = config.load()
    first["otel"]["enabled"] = True

    assert config.load()["otel"]["enabled"] is False


def test_external_host_and_fleet_edits_are_observed(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    host, fleet = _write_layers(tmp_path)
    config_store.clear_load_cache()
    assert config.load()["work"]["validate_cmd"] == "focused"

    host.write_text("otel:\n  enabled: true\n")
    fleet.write_text("work:\n  validate_cmd: changed\n")
    # Defend the contract even on filesystems whose timestamp granularity is coarse.
    os.utime(host, ns=(host.stat().st_atime_ns, host.stat().st_mtime_ns + 1))
    os.utime(fleet, ns=(fleet.stat().st_atime_ns, fleet.stat().st_mtime_ns + 1))

    loaded = config.load()
    assert loaded["otel"]["enabled"] is True
    assert loaded["work"]["validate_cmd"] == "changed"


def test_set_then_load_observes_the_in_process_mutation(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    _write_layers(tmp_path)
    config_store.clear_load_cache()
    assert config.load()["otel"]["enabled"] is False

    result = config.set_value("otel.enabled", "true")

    assert result["ok"] is True
    assert config.load()["otel"]["enabled"] is True


def test_explicit_sql_host_switch_ignores_local_fleet_and_never_memoizes_outage(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    host = config.config_path()
    fleet = config.fleet_path()
    fleet.parent.mkdir(parents=True)
    binding = {
        "enabled": True,
        "reader": {
            "host": "sql.example.test",
            "database": "beadhive_hq_config",
            "user": "reader",
            "server_name": "sql.example.test",
            "ca_file": str(tmp_path / "ca.pem"),
            "credential": {
                "config_path": str(tmp_path / "fnox.toml"),
                "profile": "test",
                "key": "SQL_READER",
            },
        },
        "floor_path": str(tmp_path / "floor.json"),
        "backend_identity": "fixture",
        "generation": "fixture-generation",
        "initial_revision": "a" * 32,
    }

    def set_host(enabled):
        host.write_text(json.dumps({"hq": {"sql": {**binding, "enabled": enabled}}}))

    config_store.clear_load_cache()
    set_host(True)
    calls = []
    unavailable = False

    def sql_snapshot(*, bootstrap):
        assert bootstrap["sql"]["enabled"] is True
        calls.append("read")
        if unavailable:
            raise hq_control_plane.ControlPlaneError("committed SQL config unavailable")
        return None, SimpleNamespace(
            documents=(
                FleetConfigDocument(
                    "fleet.yaml", "hq:\n  mode: dolt-server\nwork:\n  validate_cmd: central\n"
                ),
            )
        )

    monkeypatch.setattr(hq_control_plane, "attach_fleet_config", sql_snapshot)
    assert config.load()["work"]["validate_cmd"] == "central"  # absent local checkout
    fleet.write_text("[malformed YAML")
    assert config.load()["work"]["validate_cmd"] == "central"
    assert len(calls) == 2  # authenticated SQL is read again, never filesystem-memoized
    unavailable = True
    with pytest.raises(hq_control_plane.ControlPlaneError, match="SQL config unavailable"):
        config.load()
    unavailable = False
    with monkeypatch.context() as local:
        load_path = config_store.load_path

        def unreadable_fleet(api, path, *, missing_ok=False):
            if path == fleet:
                raise PermissionError("optional local fleet unreadable")
            return load_path(api, path, missing_ok=missing_ok)

        local.setattr(config_store, "load_path", unreadable_fleet)
        signature = config_store._file_signature

        def unreadable_signature(path):
            if path == fleet:
                raise PermissionError("optional local fleet stat denied")
            return signature(path)

        local.setattr(
            config_store,
            "_file_signature",
            unreadable_signature,
        )
        assert config.load()["work"]["validate_cmd"] == "central"  # unreadable local fleet

    set_host(False)
    with pytest.raises(config.ConfigError, match="fleet configuration YAML syntax invalid"):
        config.load()  # disabled selector does not ignore malformed local fleet
    fleet.write_text("work:\n  validate_cmd: local\n")
    assert config.load()["work"]["validate_cmd"] == "local"
    before = len(calls)
    assert config.load()["work"]["validate_cmd"] == "local"
    assert len(calls) == before
    set_host(True)
    assert config.load()["work"]["validate_cmd"] == "central"
    set_host("false")
    with pytest.raises(config.ConfigError, match="hq.sql.enabled: schema_type"):
        config.load()


@pytest.mark.parametrize("enabled", [True, "false"])
def test_diagnostic_raw_host_with_sql_selected_never_reads_local_git_mirror(
    tmp_path, monkeypatch, enabled
):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    host = config.config_path()
    host.parent.mkdir(parents=True, exist_ok=True)
    host.write_text(json.dumps({"hq": {"sql": {"enabled": enabled}}, "unknown_core": 1}))
    original_load_path = config_store.load_path

    def local_mirror_forbidden(api, path, *, missing_ok=False):
        if path == config.fleet_path():
            raise AssertionError("selected SQL diagnostics consulted local Git mirror")
        return original_load_path(api, path, missing_ok=missing_ok)

    monkeypatch.setattr(config_store, "load_path", local_mirror_forbidden)
    with pytest.raises(config.ConfigError, match="schema_additionalProperties"):
        config.load()
    raw = config.load_raw_for_diagnostics()
    assert raw["hq"]["sql"]["enabled"] == enabled
    assert raw["unknown_core"] == 1


# ---- the cross-process effective-config cache (bh-jnx6ag) ----------------------------------

SHARED_FLEET = "hq:\n  mode: dolt-server\n"
START = 1_000_000.0
VALID_FOR = 30.0


class FloorStore:
    """A committed store whose every live read advances the restore floor, like the SQL store's
    ``_check_floor`` and the api verifier's ``_check_floor`` do."""

    def __init__(self, floor_path: Path, clock):
        self.floor_path, self.clock = floor_path, clock
        self.revision, self.documents, self.reads = (
            1,
            (FleetConfigDocument("fleet.yaml", SHARED_FLEET),),
            0,
        )
        #: Seconds before the read a served snapshot was verified (a cache served it when > 0).
        self.served_age = 0.0

    @property
    def head(self) -> str:
        return f"{self.revision:032d}"

    def write_floor(self, sequence: int | None = None) -> None:
        body = json.dumps(
            {
                "backend": "fixture",
                "generation": "fixture-generation",
                "sequence": self.revision if sequence is None else sequence,
                "head": self.head,
            },
            sort_keys=True,
        )
        fd = os.open(self.floor_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(body)

    def load_snapshot(self):
        self.reads += 1
        self.write_floor()
        fetched = self.clock() - self.served_age
        return FleetConfigSnapshot(
            "sql:fixture",
            self.head,
            "fixture-generation",
            fetched,
            fetched + VALID_FOR,
            self.documents,
        )

    def publish(self, content: str) -> None:
        self.documents = (FleetConfigDocument("fleet.yaml", content),)
        self.revision += 1


def _sql_host(tmp_path: Path) -> dict:
    return {
        "hq": {
            "sql": {
                "enabled": True,
                "reader": {
                    "host": "sql.example.test",
                    "database": "beadhive_hq_config",
                    "user": "reader",
                    "server_name": "sql.example.test",
                    "ca_file": str(tmp_path / "ca.pem"),
                    "credential": {
                        "config_path": str(tmp_path / "fnox.toml"),
                        "profile": "test",
                        "key": "SQL_READER",
                    },
                },
                "floor_path": str(tmp_path / "floor.json"),
                "backend_identity": "fixture",
                "generation": "fixture-generation",
                "initial_revision": "a" * 32,
            },
        }
    }


@pytest.fixture
def now(monkeypatch):
    clock = [START]
    monkeypatch.setattr(config_store, "_wall_clock", lambda: clock[0])
    return clock


@pytest.fixture
def host(tmp_path, monkeypatch, now):
    """A SQL-selected HOST whose committed reads go to a :class:`FloorStore`."""
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    for name in (config_store.SHARED_EFFECTIVE_ENV, "BH_HQ_TENURE_CACHE", "BH_HQ_ROUTE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")  # the only mode that reuses
    # Later than any file time, so a fresh checkout cannot look replaced under this process.
    monkeypatch.setattr(beadhive, "IMPORTED_NS", time.time_ns() + 3_600_000_000_000)
    document = _sql_host(tmp_path)
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(document))
    store = FloorStore(tmp_path / "floor.json", lambda: now[0])
    store.write_floor()  # this host has verified revision 1 before
    monkeypatch.setattr(
        config_store, "_sql_attachment", lambda api, host=None, **_: (store, store.load_snapshot())
    )
    config_store.clear_load_cache()
    yield store, path, document
    config_store.clear_load_cache()


@pytest.fixture(autouse=True)
def _restore_writership(monkeypatch):
    monkeypatch.setattr(config_store, "_startup_writer", False)


def _load(*, command: bool = True) -> dict:
    """One ``bh`` process's effective-config read (its in-process derivation memo dropped).
    Without `command` it is a service: not a ``bh`` command, so it never writes the entry."""
    config_store._startup_writer = command
    with config_store._sql_effective_lock:
        config_store._sql_effective.clear()
    return config.load()


def _entries() -> list[Path]:
    directory = config.home() / "state" / config_store.SHARED_EFFECTIVE_DIR
    return sorted(
        p for p in directory.glob("*.json") if not p.name.startswith(("host-", "service-"))
    )


def _entry() -> Path:
    (entry,) = _entries()
    return entry


def test_a_second_process_on_the_same_revision_does_not_read_hq(host, now):
    store, _, _ = host
    first = _load()
    assert store.reads == 1
    entry = _entry()
    assert entry.stat().st_mode & 0o777 == 0o600
    assert entry.parent.stat().st_mode & 0o777 == 0o700
    now[0] += VALID_FOR - 1
    assert _load() == first
    assert store.reads == 1  # served from the entry: no committed read, no verification redo


def test_revision_change_misses_and_revalidates(host, now):
    """Another process read a newer revision (its live read advanced the floor): the entry
    names the old revision and is not served; the next read is live and reseeds."""
    store, _, _ = host
    _load()
    store.publish(SHARED_FLEET + "delimiter: /\n")
    store.write_floor()  # the other process's verified read of revision 2
    assert _load()["delimiter"] == "/"
    assert store.reads == 2
    assert json.loads(_entry().read_text())["revision"] == store.head
    assert _load()["delimiter"] == "/"
    assert store.reads == 2


def test_a_revision_published_elsewhere_is_learned_when_the_snapshot_validity_ends(host, now):
    store, _, _ = host
    _load()
    store.publish(SHARED_FLEET + "delimiter: /\n")  # no local read saw it: the floor is unchanged
    now[0] += VALID_FOR - 0.001
    assert "delimiter" not in _load()  # within the validity the store declared
    now[0] += 0.001
    assert _load()["delimiter"] == "/"
    assert store.reads == 2
    # That read moved the floor under itself, so it seeded nothing; the next read, on the
    # settled floor, seeds, and the one after is served.
    _load()
    _load()
    assert store.reads == 3


def test_a_read_that_moves_the_floor_seeds_nothing(tmp_path, monkeypatch, now):
    """A fresh host (no floor yet), or a concurrent reader moving the floor during this read:
    what this read derived may be older than the floor it would be keyed on."""
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    monkeypatch.delenv(config_store.SHARED_EFFECTIVE_ENV, raising=False)
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")
    (tmp_path / "config.yaml").write_text(json.dumps(_sql_host(tmp_path)))
    store = FloorStore(tmp_path / "floor.json", lambda: now[0])
    monkeypatch.setattr(
        config_store, "_sql_attachment", lambda api, host=None, **_: (store, store.load_snapshot())
    )
    config_store.clear_load_cache()
    try:
        _load()  # no floor before the read
        assert _entries() == []
        _load()
        _load()
        assert store.reads == 2
    finally:
        config_store.clear_load_cache()


def test_floor_raise_misses(host, now):
    store, _, _ = host
    _load()
    store.write_floor(sequence=store.revision + 1)
    _load()
    assert store.reads == 2


def test_host_layer_change_misses(host, now):
    store, path, document = host
    _load()
    document["hq"]["sql"]["cache_ttl"] = 60
    path.write_text(json.dumps(document))
    _load()
    assert store.reads == 2
    assert len(_entries()) == 2  # one entry per HOST layer


@pytest.mark.parametrize(
    "damage",
    [
        lambda entry: entry.write_text("{not json"),
        lambda entry: entry.write_text(json.dumps({"schema": 1})),
        lambda entry: entry.write_text(
            json.dumps(dict(json.loads(entry.read_text()), payload='{"forged":true}'))
        ),
        lambda entry: entry.write_text(
            json.dumps(dict(json.loads(entry.read_text()), valid_until=START + 10_000))
        ),
    ],
    ids=["corrupt", "truncated", "payload-digest", "validity-past-ceiling"],
)
def test_corrupt_entry_is_ignored_and_rewritten(host, now, damage):
    store, _, _ = host
    expected = _load()
    damage(_entry())
    assert _load() == expected
    assert "forged" not in _load()
    assert store.reads == 2  # the damaged entry was read live over, then rewritten and served
    assert json.loads(_entry().read_text())["payload"] == json.dumps(
        expected, separators=(",", ":")
    )


def test_group_or_world_readable_entry_is_ignored_and_rewritten(host, now):
    store, _, _ = host
    _load()
    _entry().chmod(0o644)
    _load()
    assert store.reads == 2
    assert _entry().stat().st_mode & 0o777 == 0o600
    _load()
    assert store.reads == 2


def _plant(entry: Path, payload: str) -> None:
    """Rewrite `entry` in place with `payload` and a matching ``payload_sha256``, so that the
    planted entry passes every content check: only file custody can reject it."""
    planted = dict(json.loads(entry.read_text()), payload=payload)
    planted["payload_sha256"] = config_store._digest_text(payload)
    entry.write_text(json.dumps(planted, separators=(",", ":")))


def test_planted_entry_with_matching_digest_is_served_when_custody_holds(host, now):
    """Control for the custody tests below: a planted payload with a recomputed digest is
    served when the file is ours, so only the custody check rejects it there."""
    store, _, _ = host
    _load()
    _plant(_entry(), '{"planted":true}')
    assert _load() == {"planted": True}
    assert store.reads == 1


def test_foreign_owned_entry_is_ignored_and_rewritten(host, now, monkeypatch):
    store, _, _ = host
    _load()
    entry = _entry()
    _plant(entry, '{"planted":true}')
    planted = entry.stat().st_ino
    real_fstat, real_uid = os.fstat, os.getuid()

    def foreign(fd, *args, **kwargs):
        info = real_fstat(fd, *args, **kwargs)
        if info.st_ino == planted:
            fields = list(info[:10])
            fields[4] = real_uid + 1  # st_uid: another user's file
            return os.stat_result(fields)
        return info

    monkeypatch.setattr(os, "fstat", foreign)
    assert "planted" not in _load()
    assert store.reads == 2
    monkeypatch.setattr(os, "fstat", real_fstat)
    assert "planted" not in json.loads(_entry().read_text())["payload"]  # rewritten, ours
    assert "planted" not in _load()
    assert store.reads == 2


def test_symlinked_entry_is_ignored_and_rewritten(host, now, tmp_path):
    """An entry path that is a symlink is never followed, even to an owner-only file of this
    uid whose content passes every check."""
    store, _, _ = host
    _load()
    entry = _entry()
    _plant(entry, '{"planted":true}')
    target = tmp_path / "planted-entry.json"
    target.write_bytes(entry.read_bytes())
    target.chmod(0o600)
    entry.unlink()
    entry.symlink_to(target)
    assert "planted" not in _load()
    assert store.reads == 2
    assert not _entry().is_symlink()  # replaced by a regular file of our own
    assert "planted" not in json.loads(_entry().read_text())["payload"]
    assert "planted" not in _load()
    assert store.reads == 2


def test_foreign_owned_or_loose_floor_disables_reuse(host, now):
    store, _, _ = host
    _load()
    Path(store.floor_path).chmod(0o644)  # the SQL store itself refuses this custody
    _load()
    _load()
    assert store.reads == 3


def test_signed_authority_mode_keeps_one_live_verified_read_per_process(host, now, monkeypatch):
    """Signed mode verifies the operator signature on every read and allows no cached stand-in
    for a live read (bh-kjxe9): it neither reads nor writes an entry, and an entry a trusted
    read left is never served to it."""
    store, _, _ = host
    _load()  # trusted: seeds
    seeded = _entry().read_bytes()
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "signed")
    _load()
    _load()
    assert store.reads == 3
    assert _entry().read_bytes() == seeded
    assert json.loads(seeded)["authority_mode"] == "trusted"
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")
    _load()
    assert store.reads == 3  # back in trusted mode, on the same floor: served


def test_a_snapshot_not_verified_by_this_read_never_seeds(host, now):
    """A snapshot some cache served (elected tenure, degraded hive-local) was verified earlier,
    not by this read: it is never written for other processes."""
    store, _, _ = host
    store.served_age = 5.0
    _load()
    _load()
    assert store.reads == 2
    assert _entries() == []


def test_no_restore_floor_means_no_reuse(tmp_path, monkeypatch, now):
    """An api host without ``hq.api.floor_path`` (no response verifier, nothing to key the
    verified revision on) keeps one live read per process."""
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    monkeypatch.delenv(config_store.SHARED_EFFECTIVE_ENV, raising=False)
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")
    (tmp_path / "config.yaml").write_text(
        json.dumps({"hq": {"route": "api", "api": {"url": "https://hq.test"}}})
    )
    store = FloorStore(tmp_path / "unused-floor.json", lambda: now[0])
    monkeypatch.setattr(
        config_store, "_sql_attachment", lambda api, host=None, **_: (store, store.load_snapshot())
    )
    config_store.clear_load_cache()
    _load()
    _load()
    assert store.reads == 2
    assert _entries() == []


def test_fleet_transaction_reads_its_own_snapshot_and_never_writes(host, now):
    store, _, _ = host
    _load()
    before = _entry().read_bytes()
    store.publish(SHARED_FLEET + "delimiter: /\n")
    with config_store.fleet_mutation(config._facade()):
        assert config.load()["delimiter"] == "/"
    assert _entry().read_bytes() == before


def test_a_publish_on_this_host_drops_every_entry(host, now):
    store, _, _ = host
    _load()
    config_publish_signal.published()
    assert _entries() == []
    _load()
    assert store.reads == 2


def test_opt_out_reads_and_writes_nothing(host, now, monkeypatch):
    store, _, _ = host
    monkeypatch.setenv(config_store.SHARED_EFFECTIVE_ENV, "off")
    _load()
    _load()
    assert store.reads == 2
    assert not (config.home() / "state" / config_store.SHARED_EFFECTIVE_DIR).exists()


def test_code_identity_change_misses(host, now, monkeypatch):
    store, _, _ = host
    _load()
    monkeypatch.setattr(config_store, "_code_identity_memo", ["another-build"])
    _load()
    assert store.reads == 2


def test_the_api_route_uses_the_same_cache(tmp_path, monkeypatch, now):
    """``hq.route: api`` reaches the same seam; its restore floor is ``hq.api.floor_path``
    (written by the hq-service response verifier on every verified read)."""
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    monkeypatch.delenv(config_store.SHARED_EFFECTIVE_ENV, raising=False)
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")
    floor = tmp_path / "api-floor.json"
    (tmp_path / "config.yaml").write_text(
        json.dumps(
            {"hq": {"route": "api", "api": {"url": "https://hq.test", "floor_path": str(floor)}}}
        )
    )
    store = FloorStore(floor, lambda: now[0])
    store.write_floor()
    monkeypatch.setattr(
        config_store, "_sql_attachment", lambda api, host=None, **_: (store, store.load_snapshot())
    )
    config_store.clear_load_cache()
    try:
        first = _load()
        assert _load() == first
        assert store.reads == 1
        assert json.loads(_entry().read_text())["route"] == "api"
        store.write_floor(sequence=store.revision + 1)  # the verifier saw a newer authority
        _load()
        assert store.reads == 2
    finally:
        config_store.clear_load_cache()


def test_byte_identical_host_is_validated_once_per_code(host, now, monkeypatch):
    """The HOST schema check is a pure function of the bytes and this code: a later process does
    not redo it for the same bytes, and any other bytes (or an invalid HOST) are checked."""
    _, path, document = host
    checked = []
    validate = config_store._validate_settings

    def counting(api, doc, *, scope):
        if scope == "host":
            checked.append(1)
        return validate(api, doc, scope=scope)

    monkeypatch.setattr(config_store, "_validate_settings", counting)
    config.load_host()
    config.load_host()
    assert len(checked) == 1
    document["hq"]["sql"]["cache_ttl"] = 60
    path.write_text(json.dumps(document))
    config.load_host()
    assert len(checked) == 2
    path.write_text(json.dumps({"no_such_section": {}}))
    for _ in range(2):
        with pytest.raises(config.ConfigError):
            config.load_host()
    assert len(checked) == 4  # an invalid HOST earns no verdict


# ---- schema 2: the native fields of the entry (bh-dxg2hd) ---------------------------------------
#
# The entry also carries what a native reader re-checks before it answers without Python
# (``config_store.SHARED_EFFECTIVE_SCHEMA_DOC``). These tests pin the writer on a trusted
# ``hq.route: api`` host: every field present and exact, a native input that moves under the live
# read marks the entry stale, and ``signed`` still writes nothing.

NATIVE_FIELDS = {
    "host_path",
    "host_sha256",
    "env_sha256",
    "inputs",
    "editable",
    "stderr",
    "nudges",
    "stale",
}
PYTHON_FIELDS = {
    "schema",
    "code",
    "route",
    "host",
    "authority_mode",
    "floor_path",
    "floor",
    "revision",
    "fetched_at",
    "valid_until",
    "payload",
    "payload_sha256",
}


def _sha(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def api_host(tmp_path, monkeypatch, now):
    """A trusted ``hq.route: api`` HOST whose verified reads go to a :class:`FloorStore`."""
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in (
        config_store.SHARED_EFFECTIVE_ENV,
        "BH_HQ_TENURE_CACHE",
        "BH_HQ_ROUTE",
        "BH_CONFIG",
        "BH_HQ",
        "BH_HQ_OPERATOR_SETTINGS",
        "BH_HQ_AUTHORITY_ENFORCE",
        *config_store.SHARED_EFFECTIVE_REFUSING_ENV,
        *config_store.off_spelling_env(),
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")
    monkeypatch.setattr(config_store, "_nudge_count", 0)
    monkeypatch.setattr(config_store, "_entry_in_use", None)
    floor = tmp_path / "api-floor.json"
    path = tmp_path / "config.yaml"
    path.write_text(
        json.dumps(
            {"hq": {"route": "api", "api": {"url": "https://hq.test", "floor_path": str(floor)}}}
        )
    )
    store = FloorStore(floor, lambda: now[0])
    store.write_floor()
    monkeypatch.setattr(
        config_store, "_sql_attachment", lambda api, host=None, **_: (store, store.load_snapshot())
    )
    config_store.clear_load_cache()
    yield store, path
    config_store.clear_load_cache()


def _entry_json() -> dict:
    return json.loads(_entry().read_text())


def test_trusted_api_read_writes_schema_2_with_every_native_field(api_host, tmp_path):
    from beadhive import hq_authority_enforce

    store, path = api_host
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    (state / "hq-fleet-trust-profile.json").write_text('{"profile": "trusted"}')
    payload = _load()
    entry = _entry_json()
    assert set(entry) == PYTHON_FIELDS | NATIVE_FIELDS
    assert entry["schema"] == config_store.SHARED_EFFECTIVE_SCHEMA == 2
    assert entry["route"] == "api" and entry["authority_mode"] == "trusted"
    assert entry["payload"] == json.dumps(payload, separators=(",", ":"))
    assert entry["stale"] is False
    assert entry["host_path"] == str(path)
    assert entry["host_sha256"] == _sha(path.read_bytes())
    expected_env = "".join(
        f"{name}={os.environ[name]}\n" if name in os.environ else f"{name}\n"
        for name in config_store.SHARED_EFFECTIVE_SELECTING_ENV
    )
    assert entry["env_sha256"] == _sha(expected_env.encode())
    assert entry["inputs"] == [
        {
            "name": "fleet_authority_mode",
            "path": str(config.hq_home() / "state" / "hq-fleet-authority-mode.json"),
            "sha256": None,
        },
        {
            "name": "fleet_trust_profile",
            "path": str(state / "hq-fleet-trust-profile.json"),
            "sha256": _sha(b'{"profile": "trusted"}'),
        },
        {
            "name": "fleet_admission_policy",
            "path": str(state / "hq-fleet-admission-policy.json"),
            "sha256": None,
        },
    ]
    assert isinstance(entry["editable"], bool)
    assert entry["stderr"] == [hq_authority_enforce.TRUSTED_BANNER]
    assert entry["nudges"] is None  # unknown until the CLI root records it: a native miss
    # Owner-only, a regular file, and the only entry: no sidecar beside it.
    assert _entry().stat().st_mode & 0o777 == 0o600
    assert not _entry().is_symlink()
    assert _entry().parent.stat().st_mode & 0o777 == 0o700
    assert store.reads == 1


@pytest.mark.parametrize("name", config_store.SHARED_EFFECTIVE_SELECTING_ENV)
def test_the_env_digest_covers_every_selecting_variable(api_host, monkeypatch, name):
    monkeypatch.delenv(name, raising=False)
    unset = config_store._selecting_env_digest()
    monkeypatch.setenv(name, "")  # set but empty is not unset
    empty = config_store._selecting_env_digest()
    monkeypatch.setenv(name, "/planted")
    assert len({unset, empty, config_store._selecting_env_digest()}) == 3


def test_the_env_digest_names_the_route_and_authority_variables():
    from beadhive import hq_authority_enforce, hq_port, hq_trust_profile

    assert {
        hq_port.ROUTE_ENV,
        hq_authority_enforce.MODE_ENV,
        hq_authority_enforce.ENFORCE_ENV,
        hq_trust_profile.OPERATOR_SETTINGS_ENV,
        config_store.SHARED_EFFECTIVE_ENV,
    } <= set(config_store.SHARED_EFFECTIVE_SELECTING_ENV)


def _trusted_settings(tmp_path) -> str:
    settings = tmp_path / "operator-settings.yaml"
    settings.write_text("hq:\n  authority_mode: trusted\n")
    return str(settings)


def _write_under_route(monkeypatch, tmp_path):
    monkeypatch.setenv("BH_HQ_ROUTE", "api")
    return "BH_HQ_ROUTE"


def _write_under_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")
    return "BH_HQ_AUTHORITY_MODE"


def _write_under_enforce(monkeypatch, tmp_path):
    from beadhive import hq_authority_enforce

    monkeypatch.delenv("BH_HQ_AUTHORITY_MODE")
    monkeypatch.setenv("BH_HQ_AUTHORITY_ENFORCE", "false")
    monkeypatch.setattr(hq_authority_enforce, "_deprecation_emitted", True)
    return "BH_HQ_AUTHORITY_ENFORCE"


def _write_under_cache_on(monkeypatch, tmp_path):
    monkeypatch.setenv(config_store.SHARED_EFFECTIVE_ENV, "on")
    return config_store.SHARED_EFFECTIVE_ENV


@pytest.mark.parametrize(
    "write_under",
    [_write_under_route, _write_under_mode, _write_under_enforce, _write_under_cache_on],
    ids=["route", "authority-mode", "authority-enforce", "config-cache"],
)
def test_an_entry_written_under_a_selecting_variable_never_matches_a_reader_without_it(
    api_host, monkeypatch, tmp_path, write_under
):
    """The writer resolves the route or the authority mode from the variable; a native reader
    without it would resolve otherwise, so the entry's env digest is not the reader's."""
    from beadhive import hq_authority_enforce

    hq_authority_enforce.reset_cache()
    name = write_under(monkeypatch, tmp_path)
    _load()
    entry = _entry_json()
    assert entry["stale"] is False
    assert entry["env_sha256"] == config_store._selecting_env_digest()
    monkeypatch.delenv(name)
    assert entry["env_sha256"] != config_store._selecting_env_digest()


def test_a_trusted_mode_writer_leaves_a_signed_reader_no_matching_entry(api_host, monkeypatch):
    """The fixture's writer runs under ``BH_HQ_AUTHORITY_MODE=trusted``; without it this host
    (no pin, nothing learned) is ``signed``, prints no banner and must reuse nothing."""
    from beadhive import hq_authority_enforce

    _load()
    entry = _entry_json()
    monkeypatch.delenv("BH_HQ_AUTHORITY_MODE")
    hq_authority_enforce.reset_cache()
    assert hq_authority_enforce.mode() == "signed"
    assert entry["env_sha256"] != config_store._selecting_env_digest()


def test_an_in_process_operator_settings_override_marks_the_entry_stale(api_host, tmp_path):
    """``--operator-settings`` resolves the mode for one operator verb; no environment a reader
    could match names it."""
    from beadhive import hq_authority_enforce

    with hq_authority_enforce.operator_settings(_trusted_settings(tmp_path)):
        _load()
    assert _entry_json()["stale"] is True


def test_an_operator_settings_file_flipped_to_signed_leaves_no_answerable_entry(
    api_host, monkeypatch, tmp_path
):
    """``$BH_HQ_OPERATOR_SETTINGS`` names a file whose ``hq.authority_mode`` sets the mode; the
    env digest carries only its path. A writer and a reader sharing the variable share that
    digest, so the file flipping ``trusted`` -> ``signed`` after the write must still leave the
    reader nothing to answer from: the entry is ``stale`` from the start."""
    from beadhive import hq_authority_enforce

    settings = Path(_trusted_settings(tmp_path))
    monkeypatch.delenv("BH_HQ_AUTHORITY_MODE")
    monkeypatch.setenv("BH_HQ_OPERATOR_SETTINGS", str(settings))
    hq_authority_enforce.reset_cache()
    assert hq_authority_enforce.mode() == "trusted"
    _load()
    config_store.note_startup_nudges()
    entry = _entry_json()
    assert entry["stale"] is True
    settings.write_text("hq:\n  authority_mode: signed\n")
    # A fresh process under the same environment (same path, so the same env digest a reader
    # would compute): Python resolves signed and reuses nothing; the entry, stale with no
    # digests to match, gives a native reader nothing to answer from either.
    hq_authority_enforce.reset_cache()
    assert hq_authority_enforce.mode() == "signed"
    assert config_store._shared_key(config.load_host()) is None
    entry = _entry_json()
    assert entry["stale"] is True
    assert entry["env_sha256"] is None and entry["inputs"] == []
    assert entry["host_path"] is None and entry["host_sha256"] is None


def test_an_empty_operator_settings_variable_names_no_file(api_host, monkeypatch):
    """Python treats ``BH_HQ_OPERATOR_SETTINGS=`` as unset (no file resolves the mode): the entry
    stays answerable, and only a reader with the same empty value matches its env digest."""
    monkeypatch.setenv("BH_HQ_OPERATOR_SETTINGS", "")
    _load()
    entry = _entry_json()
    assert entry["stale"] is False
    monkeypatch.delenv("BH_HQ_OPERATOR_SETTINGS")
    assert entry["env_sha256"] != config_store._selecting_env_digest()


@pytest.mark.parametrize("value", ["0", "off", " OFF ", "False", "no\n"])
def test_a_reader_with_the_cache_turned_off_never_matches_an_entry(api_host, monkeypatch, value):
    """``BH_HQ_CONFIG_CACHE`` off (``0``/``off``/``false``/``no``, stripped, any case) makes
    Python read live: a native reader refuses on the documented rule, and the env digest
    carries the variable, so the entry never matches such a reader either."""
    store, _ = api_host
    _load()
    config_store.note_startup_nudges()
    entry = _entry_json()
    assert entry["stale"] is False and entry["nudges"] == 0
    monkeypatch.setenv(config_store.SHARED_EFFECTIVE_ENV, value)
    # The documented reader refusal rule is exactly Python's switch.
    assert value.strip().lower() in ("0", "off", "false", "no")
    assert config_store._shared_enabled() is False
    assert config_store._shared_effective(config.load_host()) == (None, None)
    assert entry["env_sha256"] != config_store._selecting_env_digest()
    _load()
    assert store.reads == 2  # Python read live


def test_no_entry_is_written_into_a_directory_others_can_enter(api_host, tmp_path):
    store, _ = api_host
    directory = tmp_path / "state" / config_store.SHARED_EFFECTIVE_DIR
    directory.mkdir(parents=True)
    directory.chmod(0o750)
    _load()
    assert _entries() == []
    _load()
    assert store.reads == 2  # every read stays live


@pytest.mark.parametrize(
    "move",
    [
        lambda path, home: path.write_text(path.read_text() + "\n# a comment\n"),
        # The env pin keeps the mode trusted (Python's key holds); the learned file still moved.
        lambda path, home: (home / "state" / "hq-fleet-authority-mode.json").write_text(
            '{"mode": "trusted", "via": "", "config_head": "", "learned_at": 0}'
        ),
        lambda path, home: (home / "state" / "hq-fleet-trust-profile.json").write_text(
            '{"profile": "trusted"}'
        ),
        lambda path, home: (home / "state" / "hq-fleet-admission-policy.json").write_text(
            '{"value": "open"}'
        ),
    ],
    ids=[
        "host-bytes",
        "learned-authority-mode",
        "learned-trust-profile",
        "learned-admission-policy",
    ],
)
def test_a_native_input_that_moves_under_the_read_marks_the_entry_stale(
    api_host, tmp_path, monkeypatch, move
):
    """Python's key holds (the HOST mapping, the floor), so Python still seeds and serves the
    entry; the native digests taken before the read differ from the ones after it, so the entry
    is marked stale and a native reader never answers from it."""
    store, path = api_host
    (tmp_path / "state").mkdir(exist_ok=True)
    live = store.load_snapshot

    def moving():
        snapshot = live()
        move(path, tmp_path)
        return snapshot

    monkeypatch.setattr(store, "load_snapshot", moving)
    _load()
    entry = _entry_json()
    assert entry["schema"] == 2
    assert entry["stale"] is True


def test_the_next_read_on_settled_inputs_reseeds_a_fresh_entry(api_host, monkeypatch, now):
    store, path = api_host
    live = store.load_snapshot
    moved = []

    def moving_once():
        snapshot = live()
        if not moved:
            moved.append(1)
            path.write_text(path.read_text() + "\n# a comment\n")
        return snapshot

    monkeypatch.setattr(store, "load_snapshot", moving_once)
    _load()
    assert _entry_json()["stale"] is True
    now[0] += VALID_FOR  # the stale entry's window ends: the next read is live and reseeds
    _load()
    assert store.reads == 2
    entry = _entry_json()
    assert entry["stale"] is False
    assert entry["host_sha256"] == _sha(path.read_bytes())


def test_host_bytes_that_parse_to_another_mapping_mark_the_entry_stale(api_host, monkeypatch):
    """The payload was derived from the HOST mapping parsed before the read; bytes that no longer
    parse to it (an edit before the native digests were taken) must not stand for it."""
    monkeypatch.setattr(config_store, "_host_bytes_parse_to", lambda path, digest: False)
    _load()
    assert _entry_json()["stale"] is True


def test_a_moved_floor_still_writes_no_entry_on_the_api_route(api_host, monkeypatch):
    store, _ = api_host
    live = store.load_snapshot

    def raising_floor():
        snapshot = live()
        store.write_floor(sequence=store.revision + 7)
        return snapshot

    monkeypatch.setattr(store, "load_snapshot", raising_floor)
    _load()
    assert _entries() == []


def test_signed_api_host_writes_and_reads_no_entry(api_host, monkeypatch):
    store, _ = api_host
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "signed")
    _load()
    _load()
    assert store.reads == 2
    assert _entries() == []  # (the HOST verdict file is mode-independent, as before)


def test_startup_nudges_are_recorded_on_the_entry_this_process_used(api_host, now):
    store, _ = api_host
    _load()
    assert _entry_json()["nudges"] is None  # mid-startup: a native miss
    config_store.note_startup_nudges()  # no diagnostic: the true count is 0, recorded
    assert _entry_json()["nudges"] == 0
    config._warning("config.test_nudge")
    config_store.note_startup_nudges()
    entry = _entry_json()
    assert entry["nudges"] == 1
    assert entry["stale"] is False
    # Still the same verified read: served to the next process, window unchanged.
    assert _load() and store.reads == 1


def test_a_writer_with_a_startup_nudge_never_leaves_an_answerable_window(api_host):
    """Between the write and the CLI root's note the entry says ``null``, never ``0``."""
    _load()
    assert _entry_json()["nudges"] is None
    config._warning("config.test_nudge")
    config_store.note_startup_nudges()
    assert _entry_json()["nudges"] == 1


def test_startup_nudges_leave_an_entry_another_process_rewrote(api_host):
    _load()
    rewritten = dict(_entry_json(), revision="another-process")
    _entry().write_text(json.dumps(rewritten, separators=(",", ":")))
    config._warning("config.test_nudge")
    config_store.note_startup_nudges()
    assert _entry_json() == rewritten


def test_a_served_entry_is_the_one_startup_nudges_are_recorded_on(api_host, monkeypatch):
    store, _ = api_host
    _load()
    config_store.note_startup_nudges()  # the writer records 0
    monkeypatch.setattr(config_store, "_entry_in_use", None)  # another process: served, not seeded
    _load()
    assert store.reads == 1
    config._warning("config.test_nudge")
    config_store.note_startup_nudges()
    assert _entry_json()["nudges"] == 1


def test_a_served_process_never_fills_in_a_null_count(api_host, monkeypatch):
    """Only the writer knows its own count; a served process may run in another environment."""
    store, _ = api_host
    _load()
    monkeypatch.setattr(config_store, "_entry_in_use", None)  # another process: served, not seeded
    _load()
    assert store.reads == 1
    config_store.note_startup_nudges()
    assert _entry_json()["nudges"] is None


def test_a_learned_mode_swapped_within_one_mtime_tick_writes_no_entry(api_host, monkeypatch):
    """The memoized mode is keyed on the learned file's mtime. A swap to ``signed`` that keeps
    the mtime, after the key was taken but before the native digests were, leaves both digests
    alike; the after-read key re-resolves the mode from the file and writes nothing."""
    from beadhive import hq_authority_enforce

    monkeypatch.delenv("BH_HQ_AUTHORITY_MODE")
    state = Path(hq_authority_enforce._fleet_state_path())
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"mode": "trusted", "via": "", "config_head": "", "learned_at": 0}))
    stamp = state.stat()
    hq_authority_enforce.reset_cache()
    assert hq_authority_enforce.mode() == "trusted"  # memoized, as startup's banner does
    real_inputs = config_store._native_inputs
    swapped = []

    def swap_then_digest():
        if not swapped:
            swapped.append(1)
            state.write_text(
                json.dumps({"mode": "signed", "via": "", "config_head": "", "learned_at": 0})
            )
            os.utime(state, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return real_inputs()

    monkeypatch.setattr(config_store, "_native_inputs", swap_then_digest)
    _load()
    assert swapped
    assert _entries() == []
    assert hq_authority_enforce.mode() == "signed"


def test_the_host_verdict_file_keeps_schema_1(api_host):
    _load()
    directory = config.home() / "state" / config_store.SHARED_EFFECTIVE_DIR
    verdicts = list(directory.glob("host-*.json"))
    assert verdicts
    for verdict in verdicts:
        assert json.loads(verdict.read_text())["schema"] == config_store.SHARED_HOST_VERDICT_SCHEMA
        assert config_store.SHARED_HOST_VERDICT_SCHEMA == 1


def test_a_schema_1_entry_is_a_miss_and_is_rewritten_as_schema_2(api_host):
    store, _ = api_host
    _load()
    old = {k: v for k, v in _entry_json().items() if k not in NATIVE_FIELDS}
    _entry().write_text(json.dumps(dict(old, schema=1), separators=(",", ":")))
    _load()
    assert store.reads == 2
    assert _entry_json()["schema"] == 2


def test_a_drop_removes_the_whole_entry(api_host):
    _load()
    config_publish_signal.published()
    directory = config.home() / "state" / config_store.SHARED_EFFECTIVE_DIR
    assert list(directory.glob("*.json")) == []


def _native_refuses() -> bool:
    """``SHARED_EFFECTIVE_SCHEMA_DOC``'s outright refusals, read from this environment only:
    another spelling of an exact-case name (any value), the cache turned off, or any legacy
    ``WS_*`` alias, compared case-insensitively, set to a non-empty value."""
    exact = {name.lower(): name for name in config_store.SHARED_EFFECTIVE_EXACT_CASE_ENV}
    legacy = {name.lower() for name in config_store.SHARED_EFFECTIVE_REFUSING_ENV}
    cache = os.environ.get(config_store.SHARED_EFFECTIVE_ENV)
    return (
        any(name.lower() in exact and name != exact[name.lower()] for name in os.environ)
        or (cache is not None and cache.strip().lower() in ("0", "off", "false", "no"))
        or any(value and name.lower() in legacy for name, value in os.environ.items())
    )


def _native_answerable(entry: dict) -> bool:
    """A reader following ``SHARED_EFFECTIVE_SCHEMA_DOC``: no outright refusal, then the entry's
    own checks (:func:`_native_entry_matches`)."""
    return not _native_refuses() and _native_entry_matches(entry)


def _native_entry_matches(entry: dict) -> bool:
    """A reader's native checks on one entry: not stale, ``0`` nudges, telemetry off in the
    payload, the same selecting environment, then the HOST file and every input at the paths the
    entry NAMES (never re-derived from the environment) still at their digests."""

    def digest(path: str) -> str | None:
        try:
            return _sha(Path(path).read_bytes())
        except FileNotFoundError:
            return None

    return (
        entry["stale"] is False
        and entry["nudges"] == 0
        and entry["route"] == "api"
        and (json.loads(entry["payload"]).get("otel") or {}).get("enabled") in (None, False)
        and entry["env_sha256"] == config_store._selecting_env_digest()
        and Path(entry["host_path"]).is_absolute()
        and entry["host_sha256"] == digest(entry["host_path"])
        and all(item["sha256"] == digest(item["path"]) for item in entry["inputs"])
    )


def test_an_empty_bh_config_falls_back_to_ws_config_and_the_entry_names_that_file(
    api_host, monkeypatch, tmp_path
):
    """Python ignores an EMPTY ``BH_CONFIG`` and reads ``WS_CONFIG`` (``config_paths.Env``,
    ``env_ignore_empty``), without the deprecation nudge (that fires only when ``BH_CONFIG`` is
    unset). The entry names the file Python read, so a reader's checks digest that file, not
    ``<home>/config.yaml``: an edit to it after the write fails them. (A reader under a non-empty
    ``WS_CONFIG`` also refuses outright, like under every legacy alias.)"""
    from beadhive import hq_authority_enforce

    _, path = api_host
    selected = tmp_path / "selected.yaml"
    selected.write_bytes(path.read_bytes())
    monkeypatch.setenv("BH_CONFIG", "")
    monkeypatch.setenv("WS_CONFIG", str(selected))
    hq_authority_enforce.reset_cache()
    assert config.config_path() == selected
    _load()
    config_store.note_startup_nudges()
    entry = _entry_json()
    assert entry["host_path"] == str(selected)
    assert entry["nudges"] == 0  # no deprecation nudge: BH_CONFIG is set (if empty)
    assert _native_entry_matches(entry)
    assert not _native_answerable(entry)  # WS_CONFIG is non-empty: refused outright
    document = json.loads(selected.read_text())
    document["work"] = {"max_commits": 9}
    selected.write_text(json.dumps(document))
    assert path.read_bytes() != selected.read_bytes()
    assert not _native_entry_matches(_entry_json())


def test_a_relative_host_path_marks_the_entry_stale(api_host, monkeypatch, tmp_path):
    """A relative ``BH_CONFIG`` resolves against the working directory, which no digest
    carries."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BH_CONFIG", "config.yaml")
    _load()
    entry = _entry_json()
    assert entry["stale"] is True
    assert entry["host_path"] is None


def _counted_writer() -> None:
    """A CLI process that reads live, writes the entry and records its count."""
    config_store._entry_in_use, config_store._nudge_count = None, 0
    _load()
    config_store.note_startup_nudges()


def _service_load() -> dict:
    """A fresh service process (a timer unit, the daemon, MCP) reading the config."""
    config_store._entry_in_use, config_store._nudge_count = None, 0
    return _load(command=False)


@pytest.mark.parametrize("before", ["absent", "expired", "counted"])
def test_a_service_leaves_the_entry_and_the_next_command_counts_one(api_host, now, before):
    store, _ = api_host
    if before != "absent":
        _counted_writer()
        if before == "expired":
            now[0] += VALID_FOR
    was = [path.read_bytes() for path in _entries()]
    _service_load()
    config_store.note_startup_nudges()  # never reached by a service; must not write either way
    assert [path.read_bytes() for path in _entries()] == was
    _counted_writer()
    assert _native_answerable(_entry_json())
    assert _entry_json()["valid_until"] > now[0]


def test_the_extra_live_reads_of_a_minute_of_timer_activity(api_host, now):
    """``beadhive-heartbeat`` and ``beadhive-session-renew`` run once a minute, together;
    ``-heartbeat-conformance`` every fifth; each loads the config several times. A command
    follows within the window: it cannot use what a service read, so it reads once itself."""
    store, _ = api_host

    def minute(services: int) -> int:
        now[0] += 60
        before = store.reads
        for _ in range(services):
            _become_a_service()
            for _ in range(5):
                config.load()
        _counted_writer()
        return store.reads - before

    assert (minute(2), minute(3)) == (2, 2)  # one for the services, one for the command


def _become_a_service() -> None:
    """A fresh service process: not a ``bh`` command, so it may not write the command's entry."""
    config_store._entry_in_use, config_store._nudge_count = None, 0
    config_store._startup_writer = False
    with config_store._sql_effective_lock:
        config_store._sql_effective.clear()


def _service_entries() -> list[Path]:
    directory = config.home() / "state" / config_store.SHARED_EFFECTIVE_DIR
    return sorted(directory.glob("service-*.json"))


@pytest.mark.parametrize("fixture", ["api_host", "host"], ids=["api", "sql"])
def test_a_service_reads_hq_once_for_many_loads(request, fixture):
    """A beat or a renewal: one process, many loads, as many live reads as on main (one)."""
    store = request.getfixturevalue(fixture)[0]
    _become_a_service()
    for _ in range(10):
        config.load()
    assert store.reads == 1 and _entries() == []


def test_a_conformance_run_reads_hq_once(api_host):
    from beadhive import heartbeat_report

    store, _ = api_host
    hives = "".join(
        f"- provider: github\n  org: planted\n  repo: r{n}\n  prefix: p{n}\n  kind: org-native\n"
        for n in range(5)
    )
    store.publish(SHARED_FLEET + "managed_repos:\n" + hives)
    store.write_floor()
    _become_a_service()
    heartbeat_report.measure_conformance(caps={}, host_id="planted")
    assert store.reads == 1 and _entries() == []


def test_a_command_after_its_startup_reads_hq_once_per_window(api_host, now):
    """A long ``bh host`` or ``bh work`` process: once the window ends, one live read serves its
    later loads, as on main, and the command's entry is not rewritten."""
    store, _ = api_host
    _counted_writer()
    was = _entry().read_bytes()
    now[0] += VALID_FOR
    for _ in range(5):
        config.load()
    assert store.reads == 2 and _entry().read_bytes() == was


def test_a_publish_reaches_a_service_when_it_did_before(api_host, now):
    """A revision this host has verified is seen at the next load; one it has not, when the
    window ends."""
    store, _ = api_host
    _become_a_service()
    first = config.load()
    store.publish(SHARED_FLEET + "delimiter: /\n")
    assert config.load() == first and store.reads == 1
    store.write_floor()  # another process verified revision 2
    assert config.load()["delimiter"] == "/" and store.reads == 2
    store.publish(SHARED_FLEET + "delimiter: ':'\n")
    now[0] += VALID_FOR
    assert config.load()["delimiter"] == ":" and store.reads == 3


def test_a_service_is_served_the_newest_of_both_entries(api_host, now):
    store, _ = api_host
    _become_a_service()
    config.load()
    now[0] += 10
    _counted_writer()  # its own read: the service's is not the command's
    now[0] += VALID_FOR - 5  # the service's read has expired, the command's has not
    _become_a_service()
    config.load()
    assert store.reads == 2


@pytest.mark.parametrize("earlier", ["command", "service"])
def test_a_clock_stepping_back_costs_a_service_one_read(api_host, now, earlier):
    """A file read after "now" cannot be served: it must not win the choice between the two."""
    store, _ = api_host
    if earlier == "command":
        _counted_writer()
    else:
        _become_a_service()
        config.load()
    now[0] -= 3600
    store.publish(SHARED_FLEET + "delimiter: /\n")
    store.write_floor()  # verified by another process: the next live read can be kept
    _become_a_service()
    assert [config.load()["delimiter"] for _ in range(10)] == ["/"] * 10
    assert store.reads == 2


def test_a_command_in_startup_never_uses_a_services_read(api_host):
    store, _ = api_host
    _become_a_service()
    config.load()
    assert _entries() == [] and len(_service_entries()) == 1
    _counted_writer()
    assert store.reads == 2 and _native_answerable(_entry_json())
    config_store.clear_load_cache()  # a publish or config write on this host drops both
    assert _entries() == [] and _service_entries() == []


@pytest.mark.parametrize(
    "argv, writes",
    [
        (["config", "get", "hq.mode"], True),
        (["host", "status"], True),
        (["mcp", "serve"], True),  # one counted entry at startup, nothing afterwards
        (["work", "--help"], False),
        (["host", "provision", "--dry-run"], False),
        (["_service", "beadhive.heartbeat_sender", "beat"], False),
    ],
)
def test_the_bh_entry_point_declares_who_may_write(monkeypatch, argv, writes):
    import sys

    from beadhive import cli, cli_entrypoint, cli_fastpath, service_launcher

    monkeypatch.setattr(sys, "argv", ["bh", *argv])
    monkeypatch.setattr(cli, "main", lambda: None)
    monkeypatch.setattr(cli_fastpath, "app_for", lambda argv: None)
    monkeypatch.setattr(service_launcher, "run_service", lambda argv: 0)
    with contextlib.suppress(SystemExit):
        cli_entrypoint.main()
    assert config_store._startup_writer is writes


def _fresh_cli_process() -> None:
    """A new ``bh`` process: no in-process memo, entry in use, nudge count or authority memo."""
    from beadhive import hq_authority_enforce

    with config_store._load_cache_lock:
        config_store._load_cache.clear()
        config_store._process_entry = config_store._process_host = None
    with config_store._sql_effective_lock:
        config_store._sql_effective.clear()
        config_store._sql_fleet.clear()
    hq_authority_enforce.reset_cache()
    config_store._entry_in_use = None
    config_store._nudge_count = 0
    config_store.declare_startup_writer()


def _run_cli(monkeypatch, argv: list[str]):
    """One ``bh <argv>`` process that writes the entry: its import-time config read, then the
    CLI root (``cli_root._root``) and the verb, with ``sys.argv`` as the root reads it."""
    import sys

    from typer.testing import CliRunner

    from beadhive import cli

    for entry in _entries():
        entry.unlink()
    monkeypatch.setattr(sys, "argv", ["bh", *argv])
    _fresh_cli_process()
    config.load()  # the import-time read (``strict_config_snapshot``): it writes the entry
    assert _entry_json()["nudges"] is None
    return CliRunner().invoke(cli.app, argv)


@pytest.mark.parametrize("current", [False, True], ids=["one-nudge", "no-nudge"])
def test_a_normal_cli_writer_records_its_true_startup_count(api_host, monkeypatch, current):
    """The CLI root's own config reads re-serve the entry the import-time read wrote; the
    process stays its writer and records its true count, ``0`` included. (A fleet without a
    current ``schema_version`` draws the stale-schema nudge.)"""
    from beadhive.modules.config.contracts import SCHEMA_VERSION

    store, _ = api_host
    if current:
        # Same revision, so the floor holds and the import-time read seeds the entry.
        store.documents = (
            FleetConfigDocument("fleet.yaml", f"schema_version: {SCHEMA_VERSION}\n{SHARED_FLEET}"),
        )
    result = _run_cli(monkeypatch, ["config", "get", "hq.mode"])
    assert result.exit_code == 0, result.output
    entry = _entry_json()
    assert entry["nudges"] == config_store._nudge_count
    if not current:
        assert entry["nudges"] >= 1  # the stale-schema nudge: a native miss
        assert not _native_answerable(entry)
    else:
        assert entry["nudges"] == 0
        assert _native_answerable(entry)


@pytest.mark.parametrize(
    "argv",
    [
        ["config", "get", "--help"],
        ["config", "get", "-h"],
        ["config", "get", "hq.mode", "--dry-run"],
    ],
    ids=["help", "h", "dry-run"],
)
def test_a_cli_writer_that_skipped_startup_diagnostics_records_no_count(
    api_host, monkeypatch, argv
):
    """``--help``/``-h``/``--dry-run`` make the CLI root skip its config diagnostics; Python
    would print them on a full invocation, so the entry stays ``null`` (a native miss)."""
    _run_cli(monkeypatch, argv)
    entry = _entry_json()
    assert entry["nudges"] is None
    assert not _native_answerable(entry)


@pytest.mark.parametrize(
    "bh_home, ws_home",
    [(None, None), ("", None), (None, ""), ("", "")],
    ids=["unset", "bh-empty", "ws-empty", "both-empty"],
)
def test_the_ws_home_rule_treats_an_empty_home_variable_as_unset(
    monkeypatch, tmp_path, bh_home, ws_home
):
    """The documented ``~/.ws`` refusal reads ``BH_HOME``/``WS_HOME`` as Python's migration guard
    does (``config._env("home") is None``): set-but-empty is unset. Both default homes point into
    this test's directory and no cache fixture runs, so nothing here can reach the real home."""
    monkeypatch.setattr(config, "_DEFAULT_HOME_NEW", tmp_path / ".beadhive")
    monkeypatch.setattr(config, "_DEFAULT_HOME_OLD", tmp_path / ".ws")
    monkeypatch.setenv("HOME", str(tmp_path))
    for name, value in (("BH_HOME", bh_home), ("WS_HOME", ws_home)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert config._env("home") is None
    assert config.home() == tmp_path / ".beadhive"


# ---- legacy ``WS_*`` aliases, and the rest of startup after the diagnostics (bh-dxg2hd) ----


def _env_alias_pairs() -> list[tuple[str, str, str]]:
    """``(field, current name, legacy alias)`` of every ``config_paths.Env`` field with one."""
    from beadhive import config_paths

    pairs = []
    for field, info in config_paths.Env.model_fields.items():
        choices = getattr(info.validation_alias, "choices", ())
        pairs.extend((field, str(choices[0]), str(alias)) for alias in choices[1:])
    return pairs


@pytest.mark.parametrize(
    "field, current, alias", _env_alias_pairs(), ids=[pair[2] for pair in _env_alias_pairs()]
)
def test_every_alias_that_draws_a_deprecation_nudge_is_a_native_refusal(
    monkeypatch, tmp_path, field, current, alias
):
    """Drift guard: each alias that makes a read print ``deprecated_env_var`` is one a native
    reader refuses under. No cache fixture runs and the value is a path in this test's
    directory, so nothing here reaches a real home."""
    monkeypatch.delenv(current, raising=False)
    monkeypatch.setenv(alias, str(tmp_path / "planted"))
    monkeypatch.setattr(config_store, "_nudge_count", 0)
    assert config._env(field) == str(tmp_path / "planted")
    assert config_store._nudge_count == 1
    assert alias in config_store.SHARED_EFFECTIVE_REFUSING_ENV


@pytest.mark.reads_repo(paths=["src/beadhive/**", "docs/HQ.md"])
def test_the_refusal_list_covers_every_legacy_name_and_both_contracts_name_it():
    """Every ``WS_*`` name the package reads anywhere (``config_paths.Env`` or a direct
    ``os.environ`` read, such as the seat identity's) is on the derived list, and the schema doc
    and ``docs/HQ.md`` each spell out the whole list."""
    import re

    import beadhive

    root = Path(beadhive.__file__).parent
    used = {
        name
        for source in root.rglob("*.py")
        for name in re.findall(r"\bWS_[A-Z][A-Z0-9_]*\b", source.read_text(encoding="utf-8"))
    }
    listed = set(config_store.SHARED_EFFECTIVE_REFUSING_ENV)
    assert len(listed) == len(config_store.SHARED_EFFECTIVE_REFUSING_ENV)
    assert {"WS_SKIP_SETUP_CHECK", "WS_WORKTREES", "WS_DEV", "WS_CREW"} <= listed
    assert used <= listed, sorted(used - listed)
    hq_doc = (root.parents[1] / "docs" / "HQ.md").read_text(encoding="utf-8")
    for name in config_store.SHARED_EFFECTIVE_REFUSING_ENV:
        assert f"``{name}``" in config_store.SHARED_EFFECTIVE_SCHEMA_DOC, name
        assert f"`{name}`" in hq_doc, name


@pytest.mark.parametrize(
    "alias, value",
    [("WS_SKIP_SETUP_CHECK", "1"), ("WS_WORKTREES", "worktrees")],
    ids=["setup-gate", "telemetry-start"],
)
def test_a_legacy_alias_read_after_the_diagnostics_is_counted_and_refused(
    api_host, monkeypatch, tmp_path, alias, value
):
    """The setup gate (``WS_SKIP_SETUP_CHECK``) and telemetry start-up's worktree-root lookup
    (``WS_WORKTREES``) read their alias AFTER the CLI root's config diagnostics. A writer without
    the alias records ``0``; a reader under it still matches every digest (neither alias is in
    ``env_sha256``), so it refuses outright. And a writer under it now counts that warning: the
    root records its count as startup's last step."""
    from beadhive.modules.config.contracts import SCHEMA_VERSION

    store, _ = api_host
    store.documents = (
        FleetConfigDocument("fleet.yaml", f"schema_version: {SCHEMA_VERSION}\n{SHARED_FLEET}"),
    )
    planted = value if value == "1" else str(tmp_path / value)
    monkeypatch.delenv("BH_" + alias.removeprefix("WS_"), raising=False)
    argv = ["config", "get", "hq.mode"]

    result = _run_cli(monkeypatch, argv)
    assert result.exit_code == 0, result.output
    assert "deprecated_env_var" not in result.output
    assert _entry_json()["nudges"] == 0
    assert _native_answerable(_entry_json())

    monkeypatch.setenv(alias, planted)
    assert _native_entry_matches(_entry_json())
    assert not _native_answerable(_entry_json())

    result = _run_cli(monkeypatch, argv)
    assert result.exit_code == 0, result.output
    assert "deprecated_env_var" in result.output and alias in result.output
    entry = _entry_json()
    assert entry["nudges"] == config_store._nudge_count >= 1
    assert not _native_entry_matches(entry)


@pytest.mark.reads_repo(paths=["src/beadhive/**", "docs/HQ.md"])
def test_the_setup_gate_rule_names_the_gate_allow_list_and_its_state_file(monkeypatch, tmp_path):
    """The documented setup-gate refusal is the gate's own: the same allow-list, and the state
    file at ``<home>/setup-state.json``. A planted home only; no cache fixture runs."""
    from beadhive import cli_root, setup

    monkeypatch.setenv("BH_HOME", str(tmp_path))
    assert setup.setup_state_path() == config.home() / "setup-state.json"
    doc = " ".join(config_store.SHARED_EFFECTIVE_SCHEMA_DOC.split())
    assert "``<home>/setup-state.json``" in doc
    hq_doc = " ".join((Path(cli_root.__file__).parents[2] / "docs" / "HQ.md").read_text().split())
    assert "`<home>/setup-state.json`" in hq_doc
    for verb in cli_root._SETUP_GATE_ALLOW:
        assert f"``{verb}``" in doc, verb
        assert f"`{verb}`" in hq_doc, verb


@pytest.mark.parametrize(
    "otel",
    [None, {}, {"enabled": None}, {"enabled": False}, {"enabled": True}, {"enabled": 1}],
    ids=["absent", "empty", "null", "false", "true", "one"],
)
def test_the_telemetry_rule_refuses_wherever_python_would_start_telemetry(otel):
    """The documented rule (answer only when the payload's ``otel.enabled`` is absent, ``false``
    or ``null``) refuses at least wherever ``config.otel_enabled`` of that payload is true, the
    gate of telemetry start-up and its install-hint warning."""
    payload = {} if otel is None else {"otel": otel}
    answers = (payload.get("otel") or {}).get("enabled") in (None, False)
    assert not (answers and config.otel_enabled(payload))


# ---- names ``config_paths.Env`` matches case-insensitively (bh-dxg2hd) ----------------------


def test_env_matches_names_case_insensitively_and_every_alias_is_exact_case_only(
    monkeypatch, tmp_path
):
    """Drift guard: ``config_paths.Env`` is a pydantic-settings model that matches its names
    case-insensitively (``bh_config`` is the HOST file to Python), so the exact-case list holds
    every one of its aliases and every digested ``BH_*`` name, and not ``HOME`` (read exact-case
    by ``os.path.expanduser``). A path in this test's directory only; no cache fixture runs."""
    from beadhive import config_paths

    assert config_paths.Env.model_config.get("case_sensitive", False) is False
    monkeypatch.delenv("BH_CONFIG", raising=False)
    monkeypatch.delenv("WS_CONFIG", raising=False)
    monkeypatch.setenv("bh_config", str(tmp_path / "planted.yaml"))
    assert config._env("config") == str(tmp_path / "planted.yaml")
    every_alias = {
        str(name)
        for info in config_paths.Env.model_fields.values()
        for name in info.validation_alias.choices
    }
    exact = config_store.SHARED_EFFECTIVE_EXACT_CASE_ENV
    assert len(set(exact)) == len(exact)
    assert set(exact) == every_alias | {
        name for name in config_store.SHARED_EFFECTIVE_SELECTING_ENV if name.startswith("BH_")
    }
    assert "HOME" not in exact
    assert all(name == name.upper() for name in exact)


def test_off_spellings_are_found_by_python_lower_casing_whatever_their_value():
    environ = {
        "BH_HOME": "/a",
        "bh_home": "",
        "Bh_Config": "/b",
        "ws_config": "/c",
        "BH_WORKTREES": "/d",  # KELVIN SIGN: ``str.lower`` makes it ``bh_worktrees``
        "bh_hq_authority_mode": "trusted",
        "home": "/e",
        "BH_WORK__MAX_COMMITS": "7",
    }
    assert config_store.off_spelling_env(environ) == sorted(
        ["bh_home", "Bh_Config", "ws_config", "BH_WORKTREES", "bh_hq_authority_mode"]
    )
    assert config_store.off_spelling_env({"BH_HOME": "/a", "WS_DEV": "x", "HOME": "/h"}) == []


@pytest.mark.reads_repo(paths=["src/beadhive/**", "docs/HQ.md"])
def test_both_contracts_name_every_exact_case_name_and_the_native_gate():
    import beadhive

    hq_doc = (Path(beadhive.__file__).parents[2] / "docs" / "HQ.md").read_text()
    doc = config_store.SHARED_EFFECTIVE_SCHEMA_DOC
    for name in config_store.SHARED_EFFECTIVE_EXACT_CASE_ENV:
        assert f"``{name}``" in doc, name
        assert f"`{name}`" in hq_doc, name
    flat_doc, flat_hq = " ".join(doc.split()), " ".join(hq_doc.split())
    assert "CASE-INSENSITIVELY" in flat_doc and "case-insensitively" in flat_hq
    for text, tick in ((flat_doc, "``"), (flat_hq, "`")):
        assert f"{tick}crates/beadhive/src/native/env.rs{tick}" in text
        assert "startup_doubt" in text


def _write_answerable_entry(api_host, monkeypatch) -> dict:
    from beadhive.modules.config.contracts import SCHEMA_VERSION

    store, _ = api_host
    store.documents = (
        FleetConfigDocument("fleet.yaml", f"schema_version: {SCHEMA_VERSION}\n{SHARED_FLEET}"),
    )
    result = _run_cli(monkeypatch, ["config", "get", "hq.mode"])
    assert result.exit_code == 0, result.output
    entry = _entry_json()
    assert _native_answerable(entry)
    return entry


@pytest.mark.parametrize("name", ["bh_config", "Bh_Config", "ws_config"])
def test_another_spelling_of_the_host_file_variable_is_refused_and_marks_a_writer_stale(
    api_host, monkeypatch, tmp_path, name
):
    """Python honours ``bh_config``/``Bh_Config``/``ws_config`` (no deprecation warning for the
    lower-case alias) as the HOST file; ``env_sha256`` does not move, so the entry still matches
    every digest and only the off-spelling refusal stops a reader. A writer under one marks its
    entry stale."""
    _, path = api_host
    entry = _write_answerable_entry(api_host, monkeypatch)
    other = tmp_path / "other.yaml"
    document = json.loads(path.read_text())
    document["log"] = {"level": "error"}
    other.write_text(json.dumps(document))
    monkeypatch.setenv(name, str(other))
    assert config.config_path() == other != Path(entry["host_path"])
    assert _native_entry_matches(entry)
    assert not _native_answerable(entry)

    for stale in _entries():
        stale.unlink()
    _fresh_cli_process()
    _load()
    (written,) = [json.loads(item.read_text()) for item in _entries()]
    assert written["stale"] is True


def test_a_lower_case_home_variable_beside_the_upper_case_one_is_refused(
    api_host, monkeypatch, tmp_path
):
    """With both ``BH_HOME`` and ``bh_home`` set Python takes whichever the environment lists
    last (here ``bh_home``): another home. The reader looks under ``BH_HOME``, where the entry
    still matches every digest, so the off-spelling refusal is what stops it. Both homes are in
    this test's directory."""
    _, path = api_host
    entry = _write_answerable_entry(api_host, monkeypatch)
    other = tmp_path / "other-home"
    other.mkdir()
    (other / "config.yaml").write_text(path.read_text().replace("hq.test", "hq-other.test"))
    monkeypatch.setenv("bh_home", str(other))
    assert os.environ["BH_HOME"] == str(tmp_path)
    assert config.home() == other
    assert _native_entry_matches(entry)
    assert not _native_answerable(entry)


@pytest.mark.reads_repo(paths=["src/beadhive/**", "docs/HQ.md"])
def test_both_contracts_name_the_telemetry_overlays_startup_loads_into_the_environment(
    monkeypatch, tmp_path
):
    """Startup's per-worktree telemetry overlay sets any ``KEY=VALUE`` it holds (a legacy alias, a
    ``BH_*`` setting) in Python's own environment, so both contracts make a reader refuse on the
    exact overlay files. A planted file and planted names only."""
    import beadhive
    from beadhive import observaloop_env

    for name in ("WS_DEV", "BH_HQ_ROUTE"):
        monkeypatch.delenv(name, raising=False)
    overlay = tmp_path / "otel.env"
    overlay.write_text("WS_DEV=dev/planted\nBH_HQ_ROUTE=sql\n")
    try:
        observaloop_env._apply_env(overlay)
        assert os.environ["WS_DEV"] == "dev/planted" and os.environ["BH_HQ_ROUTE"] == "sql"
    finally:  # set behind monkeypatch's back: drop them here, it restores any original
        os.environ.pop("WS_DEV", None)
        os.environ.pop("BH_HQ_ROUTE", None)
    hq_doc = (Path(beadhive.__file__).parents[2] / "docs" / "HQ.md").read_text()
    for rel in (observaloop_env._ENV_REL, observaloop_env._LEGACY_ENV_REL):
        assert f"``{rel.as_posix()}``" in config_store.SHARED_EFFECTIVE_SCHEMA_DOC, rel
        assert f"`{rel.as_posix()}`" in hq_doc, rel


# ---- validation passes remembered across processes (bh-kynhns) -----------------------------


@pytest.fixture
def settings_checks(monkeypatch):
    """The scopes validated inside a remembering read (the HOST file has its own record)."""
    seen: list[str] = []
    real = hq_document_validation.validate_settings_mapping

    def spy(mapping, *, scope):
        if validation_verdicts._active.get() is not None:
            seen.append(scope)
        real(mapping, scope=scope)

    monkeypatch.setattr(hq_document_validation, "validate_settings_mapping", spy)
    return seen


def _miss(now, checks) -> list[str]:
    """One process's read after the effective-config entry has expired."""
    now[0] += VALID_FOR
    checks.clear()
    _load()
    return list(checks)


def test_a_miss_reuses_settings_passes_until_an_input_changes(host, now, settings_checks):
    store, path, document = host
    assert _miss(now, settings_checks) == ["fleet", "host"]  # fleet settings, then the merge
    assert _miss(now, settings_checks) == []
    assert store.reads == 2  # HQ is still read on every miss
    store.publish(SHARED_FLEET + "delimiter: /\n")
    assert _miss(now, settings_checks) == ["fleet", "host"]
    assert _miss(now, settings_checks) == []
    path.write_text(json.dumps({**document, "work": {"validation_slots": 3}}))
    assert _miss(now, settings_checks) == ["host"]  # the merge alone


def test_an_invalid_merge_is_never_remembered(host, now, settings_checks):
    store, _, _ = host
    store.publish(SHARED_FLEET + "unknown_core: 1\n")
    for _ in range(2):
        with pytest.raises(config.ConfigError, match="schema_additionalProperties"):
            _miss(now, settings_checks)
        assert settings_checks == ["fleet"]


def test_a_fleet_only_host_override_is_refused_despite_a_warm_record(host, now):
    _, path, document = host
    _load()
    override = {**document, "delimiter": "-"}
    with config_store._remembered_validation():  # plant: the merge with the override "passed"
        merged = config_store.deep_merge({"hq": {"mode": "dolt-server"}}, override)
        validation_verdicts.record("settings", validation_verdicts.mapping_key("host", merged))
    path.write_text(json.dumps(override))
    for _ in range(2):
        now[0] += VALID_FOR
        with pytest.raises(config.ConfigError, match="fleet-only"):
            _load()


def test_a_fleet_transaction_read_validates_live_despite_a_warm_record(host, monkeypatch):
    seen: list[str] = []
    real = hq_document_validation.validate_settings_mapping

    def spy(mapping, *, scope):
        seen.append(scope)
        real(mapping, scope=scope)

    monkeypatch.setattr(hq_document_validation, "validate_settings_mapping", spy)
    _load()  # records the fleet settings and the merge
    seen.clear()
    with config_store._sql_effective_lock:
        config_store._sql_effective.clear()
    with config_store.fleet_mutation(config._facade()):
        config.load()
    assert "fleet" in seen and "host" in seen


def test_merged_settings_whose_check_warned_are_not_remembered(host, now, monkeypatch):
    seen: list[str] = []
    real = hq_document_validation.validate_settings_mapping

    def warns(mapping, *, scope):
        seen.append(scope)
        host_roles.canonical_role("worker")  # as a deprecated role in the config would
        real(mapping, scope=scope)

    monkeypatch.setattr(hq_document_validation, "validate_settings_mapping", warns)
    assert {"fleet", "host"} <= set(_miss(now, seen))
    assert {"fleet", "host"} <= set(_miss(now, seen))  # neither was taken from the record


def test_the_schema_version_guard_is_not_behind_the_record(host):
    document = {"schema_version": 999}
    with config_store._remembered_validation():
        key = validation_verdicts.mapping_key("fleet", document)
        validation_verdicts.record("settings", key)
    with config_store._remembered_validation():
        assert validation_verdicts.passed("settings", key)
        with pytest.raises(config.ConfigError, match="schema_version|newer|upgrade"):
            config_store._validate_settings(config._facade(), document, scope="fleet")


# ---- the daemon's refresh ahead of expiry (bh-73lptm) -------------------------------------


@pytest.fixture
def refresh(monkeypatch):
    """This process as the refresh child; undone after the test."""
    monkeypatch.setattr(config_store, "_refresh", None)
    return config_store.request_refresh


def _startup() -> dict:
    """A command's whole startup: the config read, then the CLI root's last step."""
    loaded = _load()
    config_store.note_startup_nudges()
    return loaded


def _fetched_at() -> float:
    return json.loads(_entry().read_text())["fetched_at"]


def test_a_refresh_reads_hq_although_the_entry_is_young(host, now, refresh):
    store, _, _ = host
    _load()
    now[0] += 1
    result = refresh()
    _startup()
    assert store.reads == 2
    assert result.read and result.valid_until == now[0] + VALID_FOR
    assert _fetched_at() == now[0]
    _load()  # the rest of the refresh's own startup, and every later command: served
    assert store.reads == 2


def test_a_refreshed_entry_lasts_no_longer_than_any_other(host, now, refresh):
    store, _, _ = host
    refresh()
    _startup()
    now[0] += VALID_FOR
    _load()
    assert store.reads == 2


def test_a_publish_during_the_refreshs_read_is_not_undone(host, now, refresh, monkeypatch):
    store, _, _ = host
    _load()

    def published_mid_read(api, host=None, **_):
        snapshot = store.load_snapshot()
        config_publish_signal.published()  # this host publishes after the read, before the write
        return store, snapshot

    monkeypatch.setattr(config_store, "_sql_attachment", published_mid_read)
    result = refresh()
    _startup()
    assert result.read and result.valid_until is None
    assert _entries() == []


def test_a_publish_after_a_refresh_still_drops_the_entry(host, now, refresh):
    refresh()
    _startup()
    config_publish_signal.published()
    assert _entries() == []


def test_a_publish_on_a_host_that_never_refreshed_adds_no_file(host, now):
    _load()
    config_publish_signal.published()
    assert not (_shared_state() / config_store.REFRESH_EPOCH).exists()


def test_a_refresh_that_moves_the_floor_writes_nothing(host, now, refresh):
    store, _, _ = host
    _load()
    before = _entry().read_bytes()
    store.publish(SHARED_FLEET + "delimiter: /\n")  # elsewhere: no local drop
    result = refresh()
    assert _startup()["delimiter"] == "/"
    assert result.read and result.valid_until is None
    assert _entry().read_bytes() == before  # the old floor's: no reader serves it


def test_a_refresh_writes_once_at_the_end_of_startup_with_the_count(
    host, now, refresh, monkeypatch
):
    """Never a second write after a check (a publication between them would be undone), and no
    moment without a count, when a native reader falls back."""
    monkeypatch.setattr(config_store, "_nudge_count", 0)
    store, _, _ = host
    _startup()
    before = _entry().read_bytes()
    written, write = [], config_store._write_shared

    def recorded(path, entry):
        written.append((path, entry["nudges"]))
        return write(path, entry)

    monkeypatch.setattr(config_store, "_write_shared", recorded)
    now[0] += 1
    refresh()
    _load()
    config_store.count_nudge()  # a later startup diagnostic
    _load()  # served from what was just read
    assert store.reads == 2 and written == [] and _entry().read_bytes() == before
    config_store.note_startup_nudges()
    config_store.note_startup_nudges()
    assert written == [(_entry(), 1)]


def test_a_publish_between_the_refreshs_read_and_write_is_not_undone(host, now, refresh):
    _startup()
    result = refresh()
    _load()
    config_publish_signal.published()
    config_store.note_startup_nudges()
    assert result.read and result.valid_until is None
    assert _entries() == []


def test_a_floor_moved_between_the_refreshs_read_and_write_writes_nothing(host, now, refresh):
    store, _, _ = host
    _startup()
    before = _entry().read_bytes()
    result = refresh()
    _load()
    store.publish(SHARED_FLEET + "delimiter: /\n")  # elsewhere: no local drop
    store.write_floor()  # and another process verified it
    config_store.note_startup_nudges()
    assert result.read and result.valid_until is None
    assert _entry().read_bytes() == before


@pytest.mark.parametrize("failure", [OSError(28, "planted: no space"), 0])
def test_a_publish_that_cannot_mark_still_drops_everything(
    host, now, refresh, monkeypatch, failure
):
    """A marker that cannot be written (or only in part) goes with the entries, so a refresh
    that read before the publication still writes nothing."""
    _startup()
    result = refresh()
    _load()

    def pwrite(*_):
        if isinstance(failure, OSError):
            raise failure
        return failure

    with monkeypatch.context() as patched:
        patched.setattr(config_store.os, "pwrite", pwrite)
        config_publish_signal.published()
    assert _entries() == []
    assert not (_shared_state() / config_store.REFRESH_EPOCH).exists()
    config_store.note_startup_nudges()
    assert result.valid_until is None and _entries() == []


def test_a_marker_deleted_while_its_lock_is_awaited_is_no_marker(tmp_path, monkeypatch):
    import fcntl

    marker = tmp_path / config_store.REFRESH_EPOCH
    marker.write_bytes(b"planted")
    lock = fcntl.flock

    def dropped_first(fd, operation):
        marker.unlink()
        lock(fd, operation)

    monkeypatch.setattr(fcntl, "flock", dropped_first)
    with config_store._refresh_epoch(tmp_path, create=False) as fd:
        assert fd is None


@pytest.mark.parametrize(("ttl", "applicable"), [(14, False), (15, True)])
def test_a_refresh_needs_an_entry_that_lasts_long_enough(host, ttl, applicable):
    document = copy.deepcopy(config.load_host())
    document["hq"]["sql"]["cache_ttl"] = ttl
    assert config_store.refresh_applicable(document) is applicable


def test_a_refresh_that_cannot_read_leaves_the_old_entry(host, now, refresh, monkeypatch):
    _load()
    before = _entry().read_bytes()

    def down(api, host=None, **_):
        raise SqlConfigUnavailable("planted outage")

    monkeypatch.setattr(config_store, "_sql_attachment", down)
    result = refresh()
    with pytest.raises(SqlConfigUnavailable):
        _load()
    assert not result.read and result.valid_until is None
    assert _entry().read_bytes() == before


def _shared_state() -> Path:
    return config.home() / "state" / config_store.SHARED_EFFECTIVE_DIR


def test_the_refresh_verb_reports_what_it_wrote(host, now, refresh, capfd):
    store, _, _ = host

    def command():
        os.write(1, b"the command's own output\n")  # discarded, at the descriptor
        _startup()

    assert config_refresh.run_refresh(command) == config_refresh.WRITTEN
    assert capfd.readouterr().out == f"config-refresh: written {now[0] + VALID_FOR:.3f}\n"


def test_the_refresh_verb_reports_a_failed_read(host, now, refresh, capfd):
    def command():
        raise SystemExit(1)

    assert config_refresh.run_refresh(command) == config_refresh.FAILED
    assert capfd.readouterr().out == "config-refresh: failed\n"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BH_HQ_AUTHORITY_MODE", "signed"),
        ("BH_HQ_CONFIG_CACHE", "off"),
        ("BH_HQ_TENURE_CACHE", "on"),
        ("BH_HQ_ROUTE", "api"),
    ],
)
def test_the_refresh_verb_reads_nothing_where_no_entry_helps(
    host, now, refresh, monkeypatch, capfd, name, value
):
    monkeypatch.setenv(name, value)
    ran = []
    assert config_refresh.run_refresh(lambda: ran.append(1)) == config_refresh.NOT_APPLICABLE
    assert ran == [] and host[0].reads == 0


def test_the_refresh_verb_reads_nothing_without_an_hq(tmp_path, monkeypatch, capfd):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    ran = []
    assert config_refresh.run_refresh(lambda: ran.append(1)) == config_refresh.NOT_APPLICABLE
    (tmp_path / "config.yaml").write_text("otel:\n  enabled: false\n")
    assert config_refresh.run_refresh(lambda: ran.append(1)) == config_refresh.NOT_APPLICABLE
    assert ran == []
