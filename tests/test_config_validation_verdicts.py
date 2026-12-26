"""Validation passes remembered across processes (bh-kynhns).

The ``config.load`` side is in ``tests/test_config_load_cache.py``.

The "process" here is one :func:`remembering` block with the in-process memos dropped.  A
"planted" pass is a record claiming that bad input passed: it shows which checks can never be
skipped, because they still refuse.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import beadhive
from beadhive import config_store, host_roles, hq_document_validation, hq_sql_config
from beadhive.hq_document_validation import DocumentValidationError
from beadhive.hq_sql_config import SqlConfigError, SqlFleetConfigRevisionStore
from beadhive.modules.config.adapters import validation_verdicts
from beadhive.modules.config.domain.ports import FleetConfigDocument

# The remembered validation passes fingerprint the validator by the content of the beadhive
# modules in use, so a live trusted SQL read here reads the source.
pytestmark = pytest.mark.reads_repo(paths=["src/beadhive/**"])

FLEET = "hq:\n  mode: dolt-server\n"
DOCUMENTS = (FleetConfigDocument("fleet.yaml", FLEET),)
HEAD = "b" * 32
HOUR_NS = 3_600_000_000_000


def _after_every_file() -> int:
    """A process start later than any file time, so a fresh checkout cannot look replaced."""
    return time.time_ns() + HOUR_NS


def _remembering(directory: Path, identity: str = "i" * 64, **overrides):
    return validation_verdicts.remembering(
        directory,
        identity,
        read=config_store._owner_only_bytes,
        write=config_store._write_shared,
        **{
            "started_ns": _after_every_file(),
            "installed": directory.parent,
            "package": Path(beadhive.PACKAGE_DIR),
            "warnings": lambda: 0,
            **overrides,
        },
    )


def _drop_process_memos() -> None:
    hq_sql_config._VALID_CARRIERS.clear()
    hq_document_validation._validated_snapshots.clear()
    with config_store._sql_effective_lock:
        config_store._sql_effective.clear()
    config_store.clear_load_cache()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    for name in (config_store.SHARED_EFFECTIVE_ENV, "BH_HQ_TENURE_CACHE", "BH_HQ_ROUTE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")
    monkeypatch.setattr(beadhive, "IMPORTED_NS", _after_every_file())
    _drop_process_memos()
    yield tmp_path
    _drop_process_memos()


def _directory(home: Path) -> Path:
    return home / "state" / validation_verdicts.DIRECTORY


def _entry(home: Path) -> Path:
    entries = sorted(_directory(home).glob("*.json"))
    assert len(entries) == 1, [(p.name, p.read_text()[:300]) for p in entries]
    (entry,) = entries
    return entry


@pytest.fixture
def validated(monkeypatch):
    """The paths the per-document validator was actually run on."""
    seen: list[str] = []
    real = hq_document_validation.validate_document

    def spy(path, content):
        seen.append(path)
        real(path, content)

    monkeypatch.setattr(hq_document_validation, "validate_document", spy)
    return seen


def _read(documents=DOCUMENTS) -> None:
    """What one process's live read does to the documents."""
    _drop_process_memos()
    with config_store._remembered_validation():
        hq_sql_config._validate_carrier(documents, version=1)
        hq_document_validation.validate_documents_memoized(documents)


# ---- what is remembered ----------------------------------------------------------------------


def test_the_same_bytes_are_validated_once_across_processes(home, validated):
    _read()
    _read()
    assert validated == ["fleet.yaml"]
    entry = _entry(home)
    assert entry.stat().st_mode & 0o777 == 0o600
    assert entry.parent.stat().st_mode & 0o777 == 0o700
    body = json.loads(entry.read_text())
    assert set(body["passed"]) == {"carrier", "documents"}
    assert "dolt-server" not in entry.read_text()  # digests and source names only
    assert {"hq_document_validation.py", "modules/config/contracts.py"} <= set(body["sources"])


@pytest.mark.parametrize(
    "documents",
    [
        (FleetConfigDocument("fleet.yaml", FLEET + "# one byte more\n"),),
        (*DOCUMENTS, FleetConfigDocument("workspace.toml", "")),
        (*DOCUMENTS, FleetConfigDocument("workspace-b.toml", "")),
    ],
    ids=["content", "another document", "the same content under another name"],
)
def test_a_changed_document_set_is_validated_again(home, validated, documents):
    _read((*DOCUMENTS, FleetConfigDocument("workspace.toml", "")))
    validated.clear()
    _read(documents)
    changed = [d.path for d in documents] != ["fleet.yaml", "workspace.toml"]
    assert bool(validated) is (changed or documents[0].content != FLEET)


def test_a_changed_validator_source_never_trusts_an_old_pass(tmp_path, monkeypatch):
    source = tmp_path / "package" / "rules.py"
    source.parent.mkdir()
    source.write_text("STRICT = False\n")
    monkeypatch.setattr(validation_verdicts, "_module_files", lambda: [str(source)])
    block = lambda: _remembering(tmp_path / "v", package=source.parent)  # noqa: E731
    with block():
        validation_verdicts.record("documents", "key")
    with block():
        assert validation_verdicts.passed("documents", "key")
    before = source.stat()
    source.write_text("STRICT = True \n")  # same size, and the same mtime below
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    with block():
        assert not validation_verdicts.passed("documents", "key")


@pytest.mark.parametrize("what", ["HOME", "code identity"])
def test_what_else_validation_depends_on_is_in_the_key(home, validated, monkeypatch, what):
    _read()
    if what == "HOME":  # validators expand "~"
        monkeypatch.setenv("HOME", str(home / "elsewhere"))
    else:
        monkeypatch.setattr(config_store, "_code_identity", lambda: "another-build")
    _read()
    assert validated == ["fleet.yaml", "fleet.yaml"]
    assert len(list(_directory(home).glob("*.json"))) == 2  # side by side, neither evicted


@pytest.mark.parametrize(
    "written",
    ["~bob/x", "~1abc/x", '"\\x7Ebob/x"', '"\\u007Ebob/x"', '"\\U0000007ebob/x"'],
)
def test_a_path_in_another_users_home_is_not_remembered(home, written):
    with config_store._remembered_validation():
        documents = (FleetConfigDocument("fleet.yaml", f"path: {written}\n"),)
        assert validation_verdicts.documents_key(documents) is None
        assert validation_verdicts.mapping_key("fleet", {"path": "~bob/x"}) is None
        assert validation_verdicts.mapping_key("fleet", {"a": None, "p": "~/x"}) is not None


def test_the_settings_key_keeps_types_and_scope(home):
    with config_store._remembered_validation():
        key = validation_verdicts.mapping_key
        keys = [key("host", {"a": v}) for v in (1, True, 1.0, "1", None)]
        keys += [key("fleet", {"a": 1}), key("host", {1: 1}), key("host", {"1": 1})]
        assert len(set(keys)) == len(keys)
        assert key("host", {"a": object()}) is None


def test_a_failure_is_never_remembered(home, validated):
    bad = (*DOCUMENTS, FleetConfigDocument("workspace.toml", "provider = 3\n"))
    for _ in range(2):
        with pytest.raises(DocumentValidationError):
            _read(bad)
    assert validated == ["fleet.yaml", "workspace.toml"] * 2
    assert "documents" not in json.loads(_entry(home).read_text())["passed"]


def test_a_remembered_pass_is_not_promoted_into_the_process_memos(home, validated):
    _read()
    _read()  # remembered from the record, documents and carrier alike
    assert not hq_sql_config._VALID_CARRIERS
    assert not hq_document_validation._validated_snapshots
    validated.clear()
    hq_document_validation.validate_documents_memoized(DOCUMENTS)  # a publisher, same process
    assert validated == ["fleet.yaml"]


def test_documents_whose_check_warned_are_not_remembered(home, validated, monkeypatch):
    """``deprecated_host_role`` would otherwise be said by the first process only."""
    spy = hq_document_validation.validate_document

    def warns(path, content):
        host_roles.canonical_role("worker")
        spy(path, content)

    monkeypatch.setattr(hq_document_validation, "validate_document", warns)
    _read()
    _read()
    assert validated == ["fleet.yaml", "fleet.yaml"]
    assert "documents" not in json.loads(_entry(home).read_text())["passed"]


# ---- files replaced under a running process --------------------------------------------------


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A stand-in package and its installed distributions, with file times set by the test."""
    root = tmp_path / "package"
    installed = tmp_path / "installed"
    root.mkdir()
    installed.mkdir()
    (root / "rules.py").write_text("STRICT = False\n")
    changed: dict[Path, int] = {root / "rules.py": 1000 * HOUR_NS, installed: 1000 * HOUR_NS}
    monkeypatch.setattr(validation_verdicts, "_module_files", lambda: [str(root / "rules.py")])
    monkeypatch.setattr(validation_verdicts, "_changed_ns", changed.__getitem__)

    def process(started_hour: int):
        return _remembering(
            tmp_path / "v", started_ns=started_hour * HOUR_NS, installed=installed, package=root
        )

    return root / "rules.py", installed, changed, process


@pytest.mark.parametrize("replaced", ["a validator source", "an installed distribution"])
def test_a_process_older_than_a_replacement_records_and_trusts_nothing(tmp_path, package, replaced):
    source, installed, changed, process = package
    target = source if replaced == "a validator source" else installed
    # The old process starts at hour 1001; the files are replaced at hour 1002; its first
    # config read, which names the entry after the NEW code, comes after that.
    changed[target] = 1002 * HOUR_NS
    with process(1001):
        validation_verdicts.record("documents", "passed by the old validators")
    assert not list((tmp_path / "v").glob("*.json"))
    with process(1003):  # a new process records, and the old one does not take its word
        validation_verdicts.record("documents", "passed by the new validators")
    with process(1003):
        assert validation_verdicts.passed("documents", "passed by the new validators")
    with process(1001):
        assert not validation_verdicts.passed("documents", "passed by the new validators")


def test_file_times_come_from_the_newer_of_mtime_and_ctime(tmp_path):
    source = tmp_path / "rules.py"
    source.write_text("x\n")
    os.utime(source, ns=(1, 1))  # an installer that preserves an old mtime
    assert validation_verdicts._changed_ns(source) == source.stat().st_ctime_ns > 1


def test_the_entry_keeps_the_sources_an_earlier_writer_named(tmp_path, monkeypatch):
    root = tmp_path / "package"
    root.mkdir()
    (root / "a.py").write_text("A\n")
    (root / "b.py").write_text("B\n")
    for name in ("a.py", "b.py"):
        monkeypatch.setattr(
            validation_verdicts, "_module_files", lambda name=name: [str(root / name)]
        )
        with _remembering(tmp_path / "v", package=root):
            validation_verdicts.record("documents", name)
    (entry,) = (tmp_path / "v").glob("*.json")
    assert json.loads(entry.read_text())["sources"] == ["a.py", "b.py"]
    (root / "a.py").write_text("A changed\n")  # not loaded by the last writer, still covered
    with _remembering(tmp_path / "v", package=root):
        assert not validation_verdicts.passed("documents", "b.py")


def _release(root: Path, name: str) -> Path:
    package = root / name / "beadhive"
    package.mkdir(parents=True)
    (package / "rules.py").write_text(f"RELEASE = {name!r}\n")
    return package


def test_a_switched_install_link_records_and_trusts_nothing(tmp_path, monkeypatch):
    """A process started through ``current`` whose link moves before its first config read."""
    old = _release(tmp_path, "0.1")
    _release(tmp_path, "0.2")
    current = tmp_path / "current"
    current.symlink_to(tmp_path / "0.1")
    imported_as = str(current / "beadhive" / "rules.py")
    monkeypatch.setattr(validation_verdicts, "_module_files", lambda: [imported_as])
    block = lambda package: _remembering(tmp_path / "v", package=package)  # noqa: E731
    with block(old):
        validation_verdicts.record("documents", "before the switch")
        assert validation_verdicts._loaded_sources(old) == ["rules.py"]
    current.unlink()
    current.symlink_to(tmp_path / "0.2")
    (entry,) = (tmp_path / "v").glob("*.json")
    entry.unlink()
    with block(old):  # the folder pinned at import no longer matches what the link reaches
        validation_verdicts.record("documents", "passed by the old validators")
        assert not list((tmp_path / "v").glob("*.json"))
    with block(Path(os.path.realpath(current / "beadhive"))):  # a process of the new release
        validation_verdicts.record("documents", "new")
    with block(old):
        assert not validation_verdicts.passed("documents", "new")


@pytest.mark.parametrize("loaded", ["nothing", "a module from elsewhere"])
def test_no_record_without_a_source_or_with_a_module_outside_the_package(
    tmp_path, monkeypatch, loaded
):
    package = _release(tmp_path, "0.1")
    elsewhere = _release(tmp_path, "0.2")
    files = [] if loaded == "nothing" else [str(package / "rules.py"), str(elsewhere / "rules.py")]
    monkeypatch.setattr(validation_verdicts, "_module_files", lambda: files)
    with _remembering(tmp_path / "v", package=package):
        validation_verdicts.record("documents", "key")
    assert not list((tmp_path / "v").glob("*.json"))


@pytest.mark.parametrize("loaded", ["nothing", "a module from elsewhere"])
def test_an_entry_is_not_read_without_a_source_or_with_a_module_outside(
    tmp_path, monkeypatch, loaded
):
    package = _release(tmp_path, "0.1")
    elsewhere = _release(tmp_path, "0.2")
    monkeypatch.setattr(validation_verdicts, "_module_files", lambda: [str(package / "rules.py")])
    with _remembering(tmp_path / "v", package=package):
        validation_verdicts.record("documents", "key")
    (entry,) = (tmp_path / "v").glob("*.json")
    if loaded == "nothing":  # an entry naming no source vouches for nothing
        body = json.loads(entry.read_text())
        body |= {"sources": [], "sources_sha256": hashlib.sha256().hexdigest()}
        entry.write_text(json.dumps(body))
    else:
        monkeypatch.setattr(
            validation_verdicts, "_module_files", lambda: [str(elsewhere / "rules.py")]
        )
    with _remembering(tmp_path / "v", package=package):
        assert not validation_verdicts.passed("documents", "key")


@pytest.mark.parametrize("pinned", ["IMPORTED_NS", "PACKAGE_DIR"])
def test_the_live_read_passes_what_was_taken_at_import(home, monkeypatch, pinned):
    value = 1 if pinned == "IMPORTED_NS" else str(home / "another-install")
    monkeypatch.setattr(beadhive, pinned, value)
    with config_store._remembered_validation():
        validation_verdicts.record("documents", "key")
    assert not list(_directory(home).glob("*.json"))


# ---- what can never be skipped ---------------------------------------------------------------


def _plant(documents) -> None:
    with config_store._remembered_validation():
        key = validation_verdicts.documents_key(documents)
        validation_verdicts.record("carrier", key)
        validation_verdicts.record("documents", key)


@pytest.mark.parametrize(
    ("documents", "refusal"),
    [
        ((FleetConfigDocument("fleet.yaml", "hq:\n  sql:\n    enabled: true\n"),), "host-only"),
        ((*DOCUMENTS, FleetConfigDocument("fleet.json", '{"a":1}')), "projection_mismatch"),
        ((*DOCUMENTS, *DOCUMENTS), "duplicate"),
        ((FleetConfigDocument("workspace.toml", ""),), "fleet"),
    ],
    ids=["partition", "fleet.json against fleet.yaml", "duplicate path", "no fleet"],
)
def test_partition_and_cross_document_checks_refuse_despite_a_planted_pass(
    home, documents, refusal
):
    _plant(documents)
    with pytest.raises(ValueError, match=refusal):
        _read(documents)


class _Statements:
    """The committed rows of one HQ revision, as the storage adapter returns them."""

    def __init__(self, documents):
        self.rows = [
            (
                d.path,
                i,
                hq_sql_config._kind(d.path),
                d.content,
                hashlib.sha256(d.content.encode()).hexdigest(),
            )
            for i, d in enumerate(documents)
        ]
        self.digest = hq_sql_config._digest(documents)
        self.meta = (1, 1, "backend", "gen", 5, "pub", self.digest, len(documents))
        self.witness = (5, "gen", self.digest, len(documents))
        self.reads = 0

    def config_meta_at(self, head):
        self.reads += 1
        return [self.meta]

    def config_documents_at(self, head):
        return self.rows

    def config_witness_at(self, head, publication_id):
        return self.witness


def _snapshot(tmp_path, monkeypatch, sql, *, floor_sequence=5):
    floor = tmp_path / "floor.json"
    floor.write_text(
        json.dumps({"backend": "backend", "generation": "gen", "head": HEAD,
                    "sequence": floor_sequence})
    )  # fmt: skip
    floor.chmod(0o600)
    store = SqlFleetConfigRevisionStore(
        {"floor_path": str(floor), "backend_identity": "backend", "generation": "gen",
         "initial_revision": HEAD, "minimum_sequence": 1, "cache_ttl": 30,
         "reader": {"operation_timeout": 30}},
        broker=object(),
    )  # fmt: skip
    monkeypatch.setattr(hq_sql_config, "runtime_statements", lambda cursor: sql)
    _drop_process_memos()
    with config_store._remembered_validation():
        return store._snapshot(object(), HEAD)


def test_hashes_witness_and_floor_are_checked_on_every_read_with_a_warm_record(
    home, tmp_path, monkeypatch, validated
):
    sql = _Statements(DOCUMENTS)
    _snapshot(tmp_path, monkeypatch, sql)
    _snapshot(tmp_path, monkeypatch, sql)
    assert sql.reads == 2 and validated == ["fleet.yaml"]  # HQ asked twice, validated once
    with pytest.raises(SqlConfigError, match="rollback"):
        _snapshot(tmp_path, monkeypatch, sql, floor_sequence=6)
    for attribute, value, refusal in (
        ("witness", (5, "gen", "0" * 64, 1), "witness"),
        ("meta", (1, 1, "backend", "gen", 5, "pub", "0" * 64, 1), "digest"),
        ("rows", [(*sql.rows[0][:4], "0" * 64)], "hash"),
    ):
        tampered = _Statements(DOCUMENTS)
        setattr(tampered, attribute, value)
        with pytest.raises(SqlConfigError, match=refusal):
            _snapshot(tmp_path, monkeypatch, tampered)


BAD = (*DOCUMENTS, FleetConfigDocument("workspace.toml", "provider = 3\n"))


def test_publication_validates_live_despite_a_planted_pass(home):
    store = SqlFleetConfigRevisionStore({}, broker=object(), history=object())
    _plant(BAD)
    _plant(hq_document_validation.with_fleet_json(BAD))
    _drop_process_memos()
    with pytest.raises(SqlConfigError, match="workspace"):
        store.publish_snapshot(BAD, expected_revision=HEAD)


class _Cursor:
    def execute(self, statement, *args):
        self.statement = statement

    def fetchall(self):
        if "information_schema" in self.statement:
            return [(name,) for name in hq_sql_config.TABLES]
        return []


class _Connection:
    def rollback(self):
        pass

    def close(self):
        pass


def test_the_publication_base_read_validates_live_despite_a_planted_pass(home, monkeypatch):
    store = SqlFleetConfigRevisionStore(
        {"publisher": {"read_timeout": 30, "write_timeout": 30}}, broker=object()
    )
    sql = _Statements(BAD)
    monkeypatch.setattr(store, "_open", lambda role, **_: (_Connection(), None))
    monkeypatch.setattr(store, "_identity", lambda cursor, role: None)
    monkeypatch.setattr(store, "_head", lambda cursor: HEAD)
    monkeypatch.setattr(
        hq_sql_config, "_bounded_cursor", lambda *a, **k: contextlib.nullcontext(_Cursor())
    )
    monkeypatch.setattr(hq_sql_config, "runtime_statements", lambda cursor: sql)
    _plant(BAD)
    _drop_process_memos()
    with pytest.raises(hq_sql_config.SqlConfigDocumentInvalid, match="workspace"):
        store._publication_preflight(
            DOCUMENTS,
            expected_revision=HEAD,
            allow_invalid_previous=False,
            explicit_adoption=False,
        )
    assert sql.reads == 1


def test_the_storage_version_check_is_not_behind_the_record(home):
    _plant(DOCUMENTS)
    _drop_process_memos()
    with config_store._remembered_validation():
        with pytest.raises(SqlConfigError, match="storage version"):
            hq_sql_config._validate_carrier(DOCUMENTS, version=2)


def test_a_directory_of_another_owner_alone_means_full_validation(home, validated, monkeypatch):
    _read()
    directory = _directory(home)
    real = os.lstat

    def lstat(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if Path(path) == directory:
            fields = list(info)
            fields[4] += 1  # st_uid; the entry itself is still ours
            return os.stat_result(fields)
        return info

    monkeypatch.setattr(validation_verdicts.os, "lstat", lstat)
    _read()
    assert validated == ["fleet.yaml", "fleet.yaml"]


# ---- switches ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "value"),
    [(config_store.SHARED_EFFECTIVE_ENV, "off"), ("BH_HQ_AUTHORITY_MODE", "signed")],
)
def test_off_switch_and_other_modes_neither_read_nor_write(
    home, validated, monkeypatch, name, value
):
    _read()
    before = _entry(home).read_bytes()
    monkeypatch.setenv(name, value)
    _read()
    _read((FleetConfigDocument("fleet.yaml", FLEET + "# new\n"),))
    assert validated == ["fleet.yaml"] * 3
    assert _entry(home).read_bytes() == before


# ---- the file --------------------------------------------------------------------------------


def _damage(home: Path, monkeypatch, how: str) -> None:
    entry = _entry(home)
    body = json.loads(entry.read_text())
    if how == "missing":
        entry.unlink()
    elif how == "not json":
        entry.write_text("{")
    elif how == "not utf-8":
        entry.write_bytes(b"\xff\xfe")
    elif how == "oversized":
        entry.write_text(json.dumps({**body, "pad": "x" * validation_verdicts.MAX_BYTES}))
    elif how in ("schema", "identity"):
        entry.write_text(json.dumps({**body, how: "other"}))
    elif how == "a source outside the package":
        entry.write_text(json.dumps({**body, "sources": ["../x.py"]}))
    elif how == "passed is not lists":
        entry.write_text(json.dumps({**body, "passed": {"documents": "abc"}}))
    elif how == "group writable":
        entry.chmod(0o620)
    elif how == "world readable":
        entry.chmod(0o604)
    elif how == "loose directory":
        entry.parent.chmod(0o770)
    elif how == "symlink":
        real = home / "real.json"
        entry.rename(real)
        entry.symlink_to(real)
    elif how == "foreign owner":
        monkeypatch.setattr(os, "getuid", lambda: os.stat(entry).st_uid + 1)


@pytest.mark.parametrize(
    "how",
    [
        "missing", "not json", "not utf-8", "oversized", "schema", "identity",
        "a source outside the package", "passed is not lists", "group writable",
        "world readable", "loose directory", "symlink", "foreign owner",
    ],
)  # fmt: skip
def test_a_file_that_cannot_be_trusted_means_full_validation(home, validated, monkeypatch, how):
    _read()
    _damage(home, monkeypatch, how)
    _read()
    assert validated == ["fleet.yaml", "fleet.yaml"]


@pytest.mark.parametrize("how", ["a file where the directory goes", "read-only directory"])
def test_an_unwritable_store_is_never_an_error(home, validated, how):
    directory = _directory(home)
    directory.parent.mkdir(mode=0o700, exist_ok=True)
    if how == "read-only directory":
        directory.mkdir(mode=0o500)
    else:
        directory.write_text("")
    _read()
    _read()
    assert validated == ["fleet.yaml", "fleet.yaml"]


def test_the_entry_and_the_directory_stay_bounded(home):
    for index in range(validation_verdicts.MAX_KEYS + 3):
        with config_store._remembered_validation():
            validation_verdicts.record("documents", f"key-{index}")
    keys = json.loads(_entry(home).read_text())["passed"]["documents"]
    assert keys == [f"key-{i}" for i in range(3, validation_verdicts.MAX_KEYS + 3)]
    for index in range(config_store.SHARED_EFFECTIVE_MAX_ENTRIES + 3):
        with _remembering(_directory(home), hashlib.sha256(str(index).encode()).hexdigest()):
            validation_verdicts.record("documents", "key")
    assert len(list(_directory(home).iterdir())) == config_store.SHARED_EFFECTIVE_MAX_ENTRIES


def test_a_writer_that_lands_between_read_and_write_costs_one_validation_only(home):
    """Two processes at once: each replaces the file whole, so the last one wins and the record
    is never a mix."""

    def write_after_a_peer(path, entry):
        with config_store._remembered_validation():
            validation_verdicts.record("documents", "peer")
        config_store._write_shared(path, entry)

    with config_store._remembered_validation():
        validation_verdicts.record("documents", "first")
        inner = validation_verdicts._active.get()
        inner.write = write_after_a_peer
        validation_verdicts.record("documents", "second")
    with config_store._remembered_validation():
        assert validation_verdicts.passed("documents", "first")
        assert validation_verdicts.passed("documents", "second")
        assert not validation_verdicts.passed("documents", "peer")


def test_no_validator_reads_a_data_file_of_the_package():
    """The record hashes Python sources, so a schema kept in a data file would escape it."""
    script = """
import os, sys, beadhive
from beadhive import hq_document_validation as v
from beadhive.modules.config.domain.ports import FleetConfigDocument as D
root, opened = os.path.dirname(beadhive.__file__), []
sys.addaudithook(lambda e, a: e == "open" and isinstance(a[0], str) and opened.append(a[0]))
v.validate_documents((D("fleet.yaml", "hq:\\n  mode: dolt-server\\n"), D("workspace.toml", "")))
v.validate_settings_mapping({"delimiter": "/"}, scope="host")
print([p for p in opened if p.startswith(root) and not p.endswith((".py", ".pyc"))])
"""
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120, check=True
    )
    assert done.stdout.strip() == "[]"
