"""SQLite index run-record store (bh-p65vt6): the scan's answers, verified and repaired.

Module-internal: only the work module is imported, and a plain temporary directory stands in for
the git-private validation root. The "older bh" that writes manifests without the index is the
filesystem adapter itself. No clock is read and nothing sleeps: the property test is driven by
Hypothesis with no deadline, and the cross-process test asserts only the final state.
"""

from __future__ import annotations

import errno
import fcntl
import itertools
import json
import os
import sqlite3
import threading
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from beadhive.modules.work.adapters import run_store_index
from beadhive.modules.work.adapters.run_store_fs import FilesystemRunStore, manifest_path
from beadhive.modules.work.adapters.run_store_index import Discrepancy, SqliteIndexRunStore
from beadhive.modules.work.contracts.run_store import RunQuery
from harness.processes import process_context


def _index(root: Path, index_path: Path | None = None) -> SqliteIndexRunStore:
    return SqliteIndexRunStore(
        FilesystemRunStore(root), validation_root=root, index_path=index_path
    )


def _manifest(run_id: str, **fields) -> dict:
    value = {
        "schema": 1,
        "run_id": run_id,
        "bead": "bh-x",
        "phase": "submit",
        "branch": "wt/bead/issue/bh-x",
        "tree": "tree",
        "command_hash": "hash",
        "lifecycle": "completed",
        "verdict": "green",
        "exit_code": 0,
        "signal": None,
        "reason": None,
        "started_at": "2026-12-20T00:00:00+00:00",
        "finished_at": "2026-12-20T00:00:01+00:00",
    }
    value.update(fields)
    return value


#: The query shapes production callers make (validation_records), plus the single fields.
CALLER_QUERIES = (
    RunQuery(command_hash="hash", tree="tree", lifecycle="completed"),  # completed_run
    RunQuery(command_hash="hash", tree="tree"),  # matching_runs / latest_run
    RunQuery(command_hash="hash"),  # green_trees
    RunQuery(lifecycle="completed"),  # command_durations
    RunQuery(lifecycle="running", bead="bh-x", tree="tree"),  # running_runs
    RunQuery(lifecycle="running"),
    RunQuery(phase="check"),
    RunQuery(branch="other"),
    RunQuery(tree="absent"),
)


def _same(fs: FilesystemRunStore, index: SqliteIndexRunStore, queries=CALLER_QUERIES) -> None:
    for query in queries:
        assert index.runs(query) == fs.runs(query), query
        assert index.latest_run(query) == fs.latest_run(query), query


@pytest.fixture
def root(tmp_path) -> Path:
    return tmp_path / "validation"


def _db(store: SqliteIndexRunStore) -> sqlite3.Connection:
    return sqlite3.connect(store.index_path)


def _row_count(store: SqliteIndexRunStore) -> int:
    with _db(store) as db:
        return db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]


# ---- correctness: every lookup is the filesystem adapter's -----------------------------------

_TREES = st.sampled_from(["t1", "t2", 7, None])
_HASHES = st.sampled_from(["h1", "h2"])
_LIFECYCLES = st.sampled_from(["running", "completed", "abandoned"])
_BEADS = st.sampled_from(["b1", "b2", None])
_TIMES = st.sampled_from([None, "2026-12-20T00:00:01+00:00", "2026-12-20T00:00:05+00:00"])
_RUN = st.integers(min_value=0, max_value=7)
_WRITER = st.sampled_from(["index-a", "index-b", "older-bh"])

_FIELDS = st.fixed_dictionaries(
    {
        "tree": _TREES,
        "command_hash": _HASHES,
        "lifecycle": _LIFECYCLES,
        "bead": _BEADS,
        "phase": st.sampled_from(["submit", "check", "legacy-ledger-import"]),
        "finished_at": _TIMES,
    }
)
_QUERY = st.builds(
    RunQuery,
    command_hash=st.sampled_from([None, "h1", "h2"]),
    tree=st.sampled_from([None, "t1", "t2"]),
    lifecycle=st.sampled_from([None, "running", "completed", "abandoned"]),
    bead=st.sampled_from([None, "b1"]),
    phase=st.sampled_from([None, "submit"]),
)
_OPS = st.lists(
    st.one_of(
        st.tuples(st.just("write"), _WRITER, _RUN, _FIELDS),
        st.tuples(st.just("annotate"), _WRITER, _RUN, st.integers(0, 3)),
        st.tuples(st.just("claim"), _RUN),
        st.tuples(st.just("release"), _RUN),
        st.tuples(st.just("garble"), _RUN),
        st.tuples(st.just("query"), _QUERY),
    ),
    min_size=1,
    max_size=40,
)
_EXAMPLES = itertools.count()


@pytest.fixture
def no_source_constants(monkeypatch):
    """Keep Hypothesis's source-literal mining out of the test (the data-read guard).

    Hypothesis mines literals from the source of every loaded non-site-packages module
    (``providers._get_local_constants``, cached under ``.hypothesis/constants/`` in the cwd).
    Its pytest plugin mines once at collection; the provider re-mines on the first draw for any
    module imported since, so this test would read the ``src/beadhive`` files the work module
    imports lazily. No setting switches that off: the test draws from the literals mined at
    collection only, and ``database=None`` keeps the example database out of the checkout too.
    """
    from hypothesis.internal.conjecture import providers

    monkeypatch.setattr(providers, "_get_local_constants", lambda: providers._local_constants)


# Hypothesis digests the test's own source; unless linecache already holds it, that is a read.
@pytest.mark.reads_repo(paths=["tests/unit/modules/work/test_run_store_index.py"])
@settings(
    max_examples=100,
    deadline=None,
    database=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(ops=_OPS)
def test_every_lookup_equals_the_filesystem_adapter_under_interleaved_writers(
    tmp_path, no_source_constants, ops
):
    """Two index writers and an older bh (no index) interleave writes, claims, releases and
    unreadable manifests; every lookup, after every step and at the end, is the scan's answer.

    Writes respect the run lifecycle (bh's writers' rule the index relies on): while a run is
    unsettled any field may change; once it is completed or abandoned only non-lookup metadata
    is rewritten."""
    root = tmp_path / f"example-{next(_EXAMPLES)}" / "validation"
    fs = FilesystemRunStore(root)
    writers = {"index-a": _index(root), "index-b": _index(root), "older-bh": fs}
    settled: dict[str, dict] = {}
    for op in ops:
        kind = op[0]
        if kind == "write":
            _kind, writer, number, fields = op
            run_id = f"run-{number}"
            if run_id in settled:
                manifest = {**settled[run_id], "summary": {"rewrite": True}}
            else:
                manifest = _manifest(run_id, **fields)
            writers[writer].write_manifest(manifest)
            if manifest["lifecycle"] in run_store_index.SETTLED_LIFECYCLES:
                settled[run_id] = manifest
        elif kind == "annotate":
            _kind, writer, number, value = op
            run_id = f"run-{number}"
            current = fs.read_run(run_id)
            if current is not None:
                writers[writer].write_manifest({**current, "summary": {"passed": value}})
        elif kind == "claim":
            fs.claim_run(f"run-{op[1]}")
        elif kind == "release":
            fs.release_run(f"run-{op[1]}")  # only an empty (manifest-less) claim goes away
        elif kind == "garble":
            run_id = f"run-{op[1]}"
            if fs.read_run(run_id) is None and (root / "runs" / run_id).is_dir():
                (root / "runs" / run_id / "manifest.json").write_text("{not json")
        else:
            query = op[1]
            assert writers["index-a"].runs(query) == fs.runs(query)
            assert writers["index-b"].latest_run(query) == fs.latest_run(query)
    _same(fs, writers["index-a"], CALLER_QUERIES + (RunQuery(command_hash="h1", tree="t1"),))
    # Settled metadata an older bh rewrote is refreshed when the row next answers; its lookup
    # fields are never wrong.
    assert {d.problem for d in writers["index-a"].verify()} <= {"outdated"}


def test_the_caller_query_shapes_answer_exactly_as_the_scan(root) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a", phase="check", branch="other"))
    index.write_manifest(_manifest("run-b", lifecycle="running", finished_at=None))
    index.write_manifest(_manifest("run-c", tree="t2"))
    index.write_manifest(_manifest("run-d", finished_at="2026-12-20T00:00:09+00:00"))
    index.write_manifest(
        _manifest("run-zz", phase="legacy-ledger-import", finished_at="2099-01-01T00:00:00+00:00")
    )

    _same(fs, index)
    assert index.latest_run(RunQuery(command_hash="hash", tree="tree"))["run_id"] == "run-d"
    assert [r["run_id"] for r in index.runs(RunQuery(command_hash="hash"))] == [
        "run-a",
        "run-b",
        "run-c",
        "run-d",
        "run-zz",
    ]


# ---- fail closed where the index cannot be exact ---------------------------------------------


def test_an_unconstrained_or_non_string_query_is_the_scans(root, monkeypatch) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    index.write_manifest(_manifest("run-b", tree=7))
    asked: list[object] = []
    scan = index.inner.runs
    monkeypatch.setattr(index.inner, "runs", lambda query=None: asked.append(query) or scan(query))

    for query in (None, RunQuery(), RunQuery(tree=7), RunQuery(tree="\ud800")):
        assert index.runs(query) == fs.runs(query)
    assert asked == [None, RunQuery(), RunQuery(tree=7), RunQuery(tree="\ud800")]


def test_a_field_sqlite_cannot_hold_is_matched_on_the_manifest(root) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    fs.write_manifest(_manifest("run-a", bead="\udcff"))  # a lone surrogate from a JSON escape
    index.write_manifest(_manifest("run-b"))

    _same(fs, index, CALLER_QUERIES + (RunQuery(bead="bh-x"),))
    assert [r["run_id"] for r in index.runs(RunQuery(tree="tree"))] == ["run-a", "run-b"]


def test_unreadable_and_foreign_manifests_are_skipped_as_the_scan_skips_them(root) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    (root / "runs" / "run-b").mkdir()
    (root / "runs" / "run-b" / "manifest.json").write_text("{not json")
    (root / "runs" / "run-c").mkdir()
    (root / "runs" / "run-c" / "manifest.json").write_text(json.dumps(_manifest("run-other")))
    (root / "runs" / "run-d").mkdir()  # a claim with no manifest yet
    (root / "runs" / "run-e").mkdir()
    os.mkfifo(root / "runs" / "run-e" / "manifest.json")  # never opened (it would block)
    (root / "runs" / "run-f").mkdir()
    (root / "runs" / "run-f" / "manifest.json").write_bytes(b"\xff\xfe not text")
    (root / "runs" / "stray.json").write_text("{}")  # not a run directory

    _same(fs, index)
    assert [r["run_id"] for r in index.runs(RunQuery(tree="tree"))] == ["run-a"]
    fs.write_manifest(_manifest("run-d"))  # the claim publishes; the index sees it
    _same(fs, index)
    assert index.verify() == []


def test_a_broad_query_is_answered_by_the_scan(root, monkeypatch) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    for number in range(4):
        index.write_manifest(_manifest(f"run-{number}"))
    monkeypatch.setattr(run_store_index, "BROAD_QUERY_ROWS", 2)
    asked: list[object] = []
    scan = index.inner.runs
    monkeypatch.setattr(index.inner, "runs", lambda query=None: asked.append(query) or scan(query))

    assert index.runs(RunQuery(lifecycle="completed")) == fs.runs(RunQuery(lifecycle="completed"))
    assert asked == [RunQuery(lifecycle="completed")]


# ---- a stale or missing index falls back to the scan and is repaired --------------------------


def test_a_deleted_index_is_rebuilt_from_the_manifests(root) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    index.write_manifest(_manifest("run-b", finished_at="2026-12-20T00:00:05+00:00"))
    for suffix in ("", "-wal", "-shm"):
        Path(f"{index.index_path}{suffix}").unlink(missing_ok=True)

    latest = index.latest_run(RunQuery(command_hash="hash", tree="tree"))

    assert latest == fs.latest_run(RunQuery(command_hash="hash", tree="tree"))
    assert latest["run_id"] == "run-b"
    assert index.index_path.is_file() and _row_count(index) == 2
    assert index.verify() == []


@pytest.mark.parametrize("damage", ["truncated", "garbage", "foreign", "old-schema"])
def test_a_corrupt_or_foreign_index_falls_back_and_is_rebuilt(root, damage) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    for number in range(40):
        index.write_manifest(_manifest(f"run-{number:02}", summary={"n": "x" * 200}))
    size = index.index_path.stat().st_size
    if damage == "truncated":
        with open(index.index_path, "r+b") as stream:
            stream.truncate(size // 2)
    elif damage == "garbage":
        index.index_path.write_bytes(b"not a database at all" * 64)
    elif damage == "foreign":
        index.index_path.unlink()
        with sqlite3.connect(index.index_path) as db:
            db.execute("CREATE TABLE someone_elses (x)")
    else:
        with _db(index) as db:
            db.execute("UPDATE meta SET value = '0' WHERE key = 'schema'")

    query = RunQuery(command_hash="hash", tree="tree")
    assert index.runs(query) == fs.runs(query)
    assert len(index.runs(query)) == 40
    with _db(index) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert _row_count(index) == 40 and index.verify() == []


def test_a_running_row_rewritten_by_an_older_bh_is_re_read(root) -> None:
    """The row says running; an older bh (no index) completed the run: the lookup sees it."""
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a", lifecycle="running", verdict="none", finished_at=None))
    index.write_manifest(_manifest("run-b", finished_at="2026-12-20T00:00:02+00:00"))
    assert index.runs(RunQuery(lifecycle="completed"))[0]["run_id"] == "run-b"

    fs.write_manifest(_manifest("run-a", finished_at="2026-12-20T00:00:09+00:00"))

    query = RunQuery(command_hash="hash", tree="tree", lifecycle="completed")
    assert index.latest_run(query)["run_id"] == "run-a"
    _same(fs, index)
    assert index.verify() == []


def test_a_row_older_than_its_settled_manifest_is_verified_and_repaired(root) -> None:
    """A settled run's metadata rewritten without the index: the answer is the current file."""
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    before = fs.manifest_identity("run-a")

    fs.write_manifest(_manifest("run-a", summary={"passed": 3}))

    assert fs.manifest_identity("run-a") != before
    assert index.verify() == [Discrepancy("run-a", "outdated")]
    assert index.latest_run(RunQuery(tree="tree"))["summary"] == {"passed": 3}
    _same(fs, index)
    assert index.verify() == []


def test_a_row_recording_another_version_is_never_returned(root) -> None:
    """A planted row whose identity is not the manifest's (a lost update) is repaired."""
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a", tree="t-old"))
    fs.write_manifest(_manifest("run-a", tree="t-new"))  # outside the lifecycle rule, on purpose
    with _db(index) as db:
        db.execute("UPDATE runs SET tree = 't-new', mtime_ns = mtime_ns - 1")

    assert index.runs(RunQuery(tree="t-new")) == fs.runs(RunQuery(tree="t-new"))
    assert index.verify() == []


#: Above SQLite's signed 64-bit integer range (some filesystems report such an inode / device).
_HIGH = 1 << 63


def test_an_identity_int_beyond_64_bits_signed_is_indexed_exactly(root, monkeypatch) -> None:
    """A large inode/device: the write succeeds, the index answers it, and verify agrees."""
    real = run_store_index._identity_of

    def high(st: os.stat_result):
        identity = real(st)
        return type(identity)(
            _HIGH + identity.device,
            (1 << 64) - 1 - identity.inode,
            identity.mtime_ns,
            identity.ctime_ns,
            identity.size,
        )

    monkeypatch.setattr(run_store_index, "_identity_of", high)
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    index.write_manifest(_manifest("run-b", lifecycle="running", finished_at=None))
    asked: list = []
    scan, latest = index.inner.runs, index.inner.latest_run
    monkeypatch.setattr(index.inner, "runs", lambda query=None: asked.append(query) or scan(query))
    monkeypatch.setattr(index.inner, "latest_run", lambda q: asked.append(q) or latest(q))

    _same(fs, index)
    assert [run["run_id"] for run in index.runs(RunQuery(tree="tree"))] == ["run-a", "run-b"]
    assert asked == []  # every lookup was answered by the index, not the scan
    with _db(index) as db:
        inodes = [int(inode) for (inode,) in db.execute("SELECT inode FROM runs")]
    assert inodes and all(inode >= _HIGH for inode in inodes)
    assert index.verify() == []


def test_a_value_sqlite_cannot_bind_drops_the_row_and_the_scan_answers(root, monkeypatch) -> None:
    """Defence in depth: an OverflowError from sqlite3 never fails a write or a lookup."""

    def unbindable(identity):
        return (None,) * 5 if identity is None else (1 << 64,) * 5

    monkeypatch.setattr(run_store_index, "_identity_text", unbindable)
    fs = FilesystemRunStore(root)
    index = _index(root)

    index.write_manifest(_manifest("run-a"))

    assert fs.read_run("run-a")["run_id"] == "run-a"
    _same(fs, index)
    assert not index.index_path.exists() or _row_count(index) == 0


def test_runs_written_by_an_older_bh_without_the_index_are_seen(root) -> None:
    """Whole-store freshness: a run directory the index never saw changes the listing."""
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    assert index.runs(RunQuery(tree="tree")) == fs.runs(RunQuery(tree="tree"))

    fs.write_manifest(_manifest("run-b", finished_at="2026-12-20T00:00:05+00:00"))
    assert index.verify() == [Discrepancy("run-b", "unindexed")]

    assert index.latest_run(RunQuery(command_hash="hash", tree="tree"))["run_id"] == "run-b"
    _same(fs, index)
    assert index.verify() == []


def test_a_released_claim_drops_its_row(root) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    fs.claim_run("run-b")
    _same(fs, index)
    assert _row_count(index) == 2

    fs.release_run("run-b")

    _same(fs, index)
    assert _row_count(index) == 1 and index.verify() == []


def test_an_index_that_cannot_be_opened_answers_through_the_scan(root, tmp_path) -> None:
    fs = FilesystemRunStore(root)
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("")
    index = _index(root, blocked / "runs.sqlite3")
    index.write_manifest(_manifest("run-a"))  # the manifest lands; the index write is dropped

    assert fs.read_run("run-a") is not None
    _same(fs, index)


# ---- a lookup racing another process (bh-oa40zv) -----------------------------------------------


def _green_then(root: Path) -> tuple[FilesystemRunStore, run_store_index.SqliteIndexRunStore]:
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    assert index.latest_run(RunQuery(tree="tree"))["run_id"] == "run-a"
    return fs, index


def _red() -> dict:
    return _manifest("run-b", verdict="red", exit_code=1, finished_at="2026-12-20T00:00:09+00:00")


def _newest(index) -> str:
    return index.latest_run(RunQuery(command_hash="hash", tree="tree"))["run_id"]


def test_a_red_added_after_the_listing_keeps_its_row_and_is_returned(root, monkeypatch) -> None:
    fs, index = _green_then(root)
    fs.write_manifest(_manifest("run-c", tree="other"))  # makes the lookup reconcile
    listing = index._listing

    def list_then_add_red():
        names = listing()
        monkeypatch.setattr(index, "_listing", listing)
        other = _index(root)
        other.write_manifest(_red())
        assert _newest(other) == "run-b"
        return names

    monkeypatch.setattr(index, "_listing", list_then_add_red)

    assert _newest(index) == "run-b"
    assert _row_count(index) == 3 and index.verify() == []


def _lose_the_red_row(index) -> None:
    with _db(index) as db:
        db.execute("DELETE FROM runs WHERE run_id = 'run-b'")


@pytest.mark.parametrize("disturbed", [1, run_store_index.LOOKUP_ATTEMPTS])
def test_a_row_removed_between_reconcile_and_select_is_not_answered_from(
    root, monkeypatch, disturbed
) -> None:
    """Retried once; disturbed on every attempt, the scan answers."""
    _fs, index = _green_then(root)
    index.write_manifest(_red())
    refresh, calls = index._refresh_unsettled, []

    def refresh_then_lose(db):
        refresh(db)
        calls.append(None)
        if len(calls) <= disturbed:
            _lose_the_red_row(index)

    monkeypatch.setattr(index, "_refresh_unsettled", refresh_then_lose)

    assert _newest(index) == "run-b"
    assert len(calls) == min(disturbed + 1, run_store_index.LOOKUP_ATTEMPTS)


def test_a_lost_row_is_noticed_while_the_names_are_unchanged(root) -> None:
    _fs, index = _green_then(root)
    index.write_manifest(_red())
    assert _newest(index) == "run-b"
    _lose_the_red_row(index)

    assert _newest(index) == "run-b"
    assert index.verify() == []


def test_a_locked_index_costs_a_lookup_the_short_wait_then_the_scan_answers(
    root, monkeypatch
) -> None:
    fs, index = _green_then(root)
    fs.write_manifest(_red())  # the lookup now needs the write lock
    assert run_store_index.LOOKUP_BUSY_TIMEOUT_MS < run_store_index.BUSY_TIMEOUT_MS
    monkeypatch.setattr(run_store_index, "LOOKUP_BUSY_TIMEOUT_MS", 0)
    real_connect, waits = sqlite3.connect, []
    holder = real_connect(index.index_path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")

    def connect(*args, **kwargs):
        waits.append(kwargs["timeout"])
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(run_store_index.sqlite3, "connect", connect)
    try:
        assert _newest(index) == "run-b"
    finally:
        holder.close()
    assert waits == [0]


@pytest.mark.parametrize("failures", [1, 2])
def test_a_manifest_read_that_failed_is_read_again(root, monkeypatch, failures) -> None:
    """One failed read must not hide a red run for good: the row is not taken as current."""
    fs, index = _green_then(root)
    fs.write_manifest(_red())
    manifest, failed = str(fs.manifest_path("run-b")), []

    def flaky_open(path, *args, **kwargs):
        if str(path) == manifest and len(failed) < failures:
            failed.append(path)
            raise OSError(errno.EMFILE, "planted: too many open files")
        return open(path, *args, **kwargs)

    monkeypatch.setattr(run_store_index, "open", flaky_open, raising=False)

    _newest(index)  # the lookup the failure lands in
    assert len(failed) == failures
    assert _newest(index) == "run-b"
    assert _newest(_index(root)) == "run-b"
    assert index.verify() == []


# ---- rebuild and the audit trail ---------------------------------------------------------------


def _snapshot(root: Path) -> dict[str, tuple]:
    """Every entry under ``runs/`` with its bytes and identity (a rewrite changes ctime/inode)."""
    found: dict[str, tuple] = {}
    for dirpath, dirnames, filenames in os.walk(root / "runs"):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            st = path.lstat()
            content = path.read_bytes() if path.is_file() else None
            found[str(path.relative_to(root))] = (
                content,
                st.st_ino,
                st.st_mode,
                st.st_mtime_ns,
                st.st_ctime_ns,
                st.st_size,
            )
    return found


def test_lookups_rebuild_and_repair_never_touch_a_manifest(root) -> None:
    fs = FilesystemRunStore(root)
    for number in range(12):
        fs.write_manifest(_manifest(f"run-{number:02}", tree=f"t{number % 3}"))
    (root / "runs" / "run-bad").mkdir()
    (root / "runs" / "run-bad" / "manifest.json").write_text("{not json")
    (root / "runs" / "run-claim").mkdir()
    before = _snapshot(root)
    index = _index(root)

    assert index.rebuild() == 12
    _same(fs, index)
    index.index_path.write_bytes(b"garbage" * 100)
    _same(fs, index)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{index.index_path}{suffix}").unlink(missing_ok=True)
    _same(fs, index)
    assert index.verify() == []
    assert index.rebuild() == 12

    assert _snapshot(root) == before
    assert not list((root / "runs").glob("**/*.tmp"))


def test_rebuild_recreates_the_index_from_the_manifests(root) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    fs.write_manifest(_manifest("run-b", lifecycle="running", finished_at=None))
    (root / "runs" / "run-c").mkdir()
    with _db(index) as db:
        db.execute("DELETE FROM runs")
        db.execute("INSERT INTO runs (run_id, state, settled) VALUES ('run-ghost', 'indexed', 1)")

    assert index.rebuild() == 2
    assert index.verify() == []
    with _db(index) as db:
        assert [r for (r,) in db.execute("SELECT run_id FROM runs ORDER BY run_id")] == [
            "run-a",
            "run-b",
            "run-c",
        ]


def test_verify_reports_each_kind_of_disagreement(root) -> None:
    fs = FilesystemRunStore(root)
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    index.write_manifest(_manifest("run-b"))
    fs.write_manifest(_manifest("run-c"))
    fs.write_manifest(_manifest("run-a", summary={"passed": 1}))
    with _db(index) as db:
        db.execute("INSERT INTO runs (run_id, state, settled) VALUES ('run-ghost', 'indexed', 1)")

    with _db(index) as db:
        db.execute("UPDATE runs SET tree = 'elsewhere' WHERE run_id = 'run-b'")

    assert index.verify() == [
        Discrepancy("run-a", "outdated"),
        Discrepancy("run-b", "stale"),
        Discrepancy("run-c", "unindexed"),
        Discrepancy("run-ghost", "orphaned"),
    ]


def test_the_index_is_in_wal_mode_beside_the_manifests(root) -> None:
    index = _index(root)
    index.write_manifest(_manifest("run-a"))

    assert index.index_path == root / "index" / "runs.sqlite3"
    assert manifest_path(root, "run-a").parent.parent == root / "runs"
    with _db(index) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)


# ---- concurrency: two processes writing the same key ------------------------------------------


def _write_same_key(root: str, writer: int, count: int, barrier) -> None:
    """CHILD PROCESS: write ``count`` runs of one (tree, command) key plus a shared run."""
    store = _index(Path(root))
    barrier.wait()
    for number in range(count):
        store.write_manifest(
            _manifest(
                f"run-{writer}-{number:03}", finished_at=f"2026-12-20T00:{number:02}:0{writer}"
            )
        )
        store.write_manifest(
            _manifest("run-shared", lifecycle="running", finished_at=None, summary={"w": writer})
        )


def test_two_processes_writing_the_same_key_leave_a_consistent_index(root) -> None:
    ctx = process_context()
    barrier = ctx.Barrier(2)
    count = 25
    children = [
        ctx.Process(target=_write_same_key, args=(str(root), writer, count, barrier))
        for writer in (1, 2)
    ]
    for child in children:
        child.start()
    for child in children:
        child.join()
    assert [child.exitcode for child in children] == [0, 0]

    fs = FilesystemRunStore(root)
    index = _index(root)
    assert index.verify() == []  # every row is its manifest's current version, before any lookup
    assert _row_count(index) == 2 * count + 1
    _same(fs, index)
    assert len(index.runs(RunQuery(command_hash="hash", tree="tree"))) == 2 * count + 1


@pytest.mark.usefixtures("runtime_test_scope")  # starts two threads
def test_a_write_waits_for_a_creator_holding_the_new_index_write_lock(root, monkeypatch) -> None:
    """Two writers meet while one is half way into WAL (bh-4a4new), forced by events.

    The first stops just before ``PRAGMA journal_mode = WAL`` holding the new file's write lock,
    as the switch itself does. SQLite refuses the other's switch at once, without the busy
    timeout, so it has to wait for its turn instead: it is released only after the second writer
    was seen to block on a file lock, or to give up."""
    holding, release, second_stopped = (threading.Event() for _ in range(3))
    refused: list[str] = []
    real_connect, real_flock = sqlite3.connect, fcntl.flock

    class Observed(sqlite3.Connection):
        def execute(self, sql, *args):
            first = threading.current_thread().name == "first"
            if first and sql == "PRAGMA journal_mode = WAL" and not holding.is_set():
                super().execute("BEGIN IMMEDIATE")
                holding.set()
                release.wait()
                super().execute("ROLLBACK")
            try:
                return super().execute(sql, *args)
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc):
                    refused.append(f"{sql}: {exc}")
                raise

    def flock(fd, operation):
        if threading.current_thread().name == "second" and not operation & fcntl.LOCK_NB:
            try:
                return real_flock(fd, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                second_stopped.set()
        return real_flock(fd, operation)

    monkeypatch.setattr(
        run_store_index.sqlite3,
        "connect",
        lambda *args, **kwargs: real_connect(*args, factory=Observed, **kwargs),
    )
    monkeypatch.setattr(fcntl, "flock", flock)

    def write(run_id: str, done: threading.Event) -> None:
        try:
            _index(root).write_manifest(_manifest(run_id))
        finally:
            done.set()

    first = threading.Thread(target=write, args=("run-first", holding), name="first")
    second = threading.Thread(target=write, args=("run-second", second_stopped), name="second")
    first.start()
    holding.wait()
    second.start()
    second_stopped.wait()
    release.set()
    first.join()
    second.join()

    assert (_index(root).verify(), refused) == ([], [])
    assert _row_count(_index(root)) == 2


def test_an_existing_index_opens_under_the_shared_lock_alone(root, monkeypatch) -> None:
    index = _index(root)
    index.write_manifest(_manifest("run-a"))
    taken: list[tuple[str, int]] = []
    real_flock = fcntl.flock
    lock_files = {path.stat().st_ino: path.name for path in index.index_path.parent.iterdir()}

    def flock(fd, operation):
        if name := lock_files.get(os.fstat(fd).st_ino):  # not the manifest store's own locks
            taken.append((name, operation))
        return real_flock(fd, operation)

    monkeypatch.setattr(fcntl, "flock", flock)

    index.write_manifest(_manifest("run-b"))
    assert [run["run_id"] for run in index.runs(RunQuery(tree="tree"))] == ["run-a", "run-b"]

    assert taken == [("runs.sqlite3.lock", fcntl.LOCK_SH)] * 2
