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

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import config, config_publish_signal, config_store, hq_control_plane
from beadhive.modules.config.domain.ports import FleetConfigDocument, FleetConfigSnapshot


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


def _load() -> dict:
    """One ``bh`` process's effective-config read (its in-process derivation memo dropped)."""
    with config_store._sql_effective_lock:
        config_store._sql_effective.clear()
    return config.load()


def _entries() -> list[Path]:
    directory = config.home() / "state" / config_store.SHARED_EFFECTIVE_DIR
    return sorted(p for p in directory.glob("*.json") if not p.name.startswith("host-"))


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
