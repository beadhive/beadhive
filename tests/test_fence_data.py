"""The product fence adapter with fakes (bh-uz46l): install, guard check, identity, data switch.

The same paths on the pinned Dolt/bd are in ``tests/test_fence_data_int.py``.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from beadhive import fence_data as fd
from beadhive import fence_data_port, host_adopt, writer_adopt
from beadhive import fence_schema as fs


class FakeEngine:
    """Just enough of a Dolt node to drive :class:`fd.FenceNode` without an engine."""

    def __init__(
        self, *, triggers=None, procedure=False, writer=None, ignore=(False, False), tables=()
    ):
        self.triggers = set(triggers or ())
        #: the fs.GUARDED_IF_PRESENT tables the store has (none: a schema v66 store)
        self.tables = set(tables)
        self.procedure = procedure
        self.writer = writer
        self.ignore_head, self.ignore_work = ignore
        self.status: list[str] = []
        self.executed: list[list[str]] = []
        self.commits: list[str] = []
        self.complete_on_install = True

    @property
    def store(self):
        return "fake"

    def query(self, sql):
        s = sql.lower()
        if "information_schema.tables" in s and "table_name in (" in s:
            # fs.PRESENT_TABLES_QUERY, or the Dolt adapter's table_guards read
            asked = set(re.findall(r"'(\w+)'", s.split("table_name in (", 1)[1]))
            return [{"TABLE_NAME": t} for t in sorted(self.tables & asked)]
        if "information_schema.tables" in s:
            return [{"n": int(self.writer is not None)}]
        if "information_schema.triggers" in s:
            return [{"TRIGGER_NAME": t} for t in sorted(self.triggers)]
        if "information_schema.routines" in s:
            return [{"ROUTINE_NAME": fs.GUARD_PROCEDURE}] if self.procedure else []
        if "from bh_writer" in s:
            if self.writer is None:
                raise fd.SqlFailed("table not found: bh_writer")
            frame, epoch = self.writer
            return [{"frame": frame, "epoch": epoch, "revision": "r"}]
        if "dolt_ignore as of 'head'" in s:
            return [{"ignored": 1}] if self.ignore_head else []
        if "from dolt_ignore" in s:
            return [{"ignored": 1}] if self.ignore_work else []
        if "dolt_status" in s:
            return [{"table_name": t} for t in self.status]
        raise AssertionError(f"unexpected query {sql}")

    def execute(self, statements):
        self.executed.append(list(statements))
        joined = " ".join(statements).lower()
        if "insert into bh_writer values" in joined:
            seed = statements[
                [s.lower().startswith("insert into bh_writer") for s in statements].index(True)
            ]
            frame = seed.split("'")[1]
            epoch = int(seed.split(",")[2])
            self.writer = (frame, epoch)
        if "create procedure" in joined and self.complete_on_install:
            self.procedure = True
            self.triggers |= set(re.findall(r"create trigger (\w+)", joined))
        if "replace into dolt_ignore" in joined:
            self.ignore_work = True

    def commit(self, message):
        self.commits.append(message)
        self.ignore_head = self.ignore_work
        return True

    def fetch(self):
        pass

    def reset_to_remote(self):
        pass

    def push(self):
        return True


# ---- guard report ------------------------------------------------------------------------


def test_guard_report_counts_only_the_expected_triggers():
    names = fs.trigger_names()
    full = fd.GuardReport(present=frozenset(names), procedure=True)
    assert full.complete and full.count == full.total == 44
    short = fd.GuardReport(present=frozenset(names[1:]) | {"bh_guard_bogus_ins"}, procedure=True)
    assert short.count == 43 and short.total == 44 and not short.complete
    assert short.missing == (names[0],) and short.extra == ("bh_guard_bogus_ins",)
    assert "43 of 44" in short.describe()
    assert not fd.GuardReport(present=frozenset(names), procedure=False).complete


def test_a_node_short_of_44_refuses_to_act_as_writer():
    engine = FakeEngine(triggers=fs.trigger_names()[:-1], procedure=True, writer=("a", 1))
    node = fd.FenceNode(engine)
    report = node.guard_conformance()  # the port's view, through the composed Dolt adapter
    missing = tuple(fs.trigger_names()[-1:])
    assert (report.expected, report.present, report.missing) == (44, 43, missing)
    with pytest.raises(fd.GuardIncomplete, match="43 of 44"):
        node.require_writer_ready()


def test_a_v74_node_expects_the_v74_tables_triggers_too():
    """bh-h4a82k.6: the expected set follows the node's own tables. A v66 node that bd 1.4
    migrated keeps its 44 but is now short of the 12 on the v74 tables: it refuses to act as
    writer, through the port's conformance and the node's own report alike."""
    v74 = fs.GUARDED_IF_PRESENT
    engine = FakeEngine(triggers=fs.trigger_names(), procedure=True, writer=("a", 1), tables=v74)
    node = fd.FenceNode(engine)
    report = node.guard_report()
    assert report.tables == frozenset(v74) and report.expected_count == 56
    assert (report.count, report.total, len(report.missing), report.complete) == (44, 44, 12, False)
    assert "44 of 56" in report.describe()
    port = node.guard_conformance()
    assert (port.expected, port.present, port.missing) == (56, 44, report.missing)
    with pytest.raises(fd.GuardIncomplete, match="44 of 56.*bh_guard_epoch_minted_addresses_ins"):
        node.require_writer_ready()
    engine.triggers = set(fs.trigger_names(v74))
    assert node.guard_report().complete and node.guard_conformance().missing == ()


def test_a_v66_node_is_unchanged():
    engine = FakeEngine(triggers=fs.trigger_names(), procedure=True, writer=("a", 1))
    node = fd.FenceNode(engine)
    report = node.require_writer_ready()
    assert (report.tables, report.expected_count, report.count) == (frozenset(), 44, 44)
    assert report.expected == tuple(fs.trigger_names())
    assert node.guard_conformance().expected == 44


# ---- install -----------------------------------------------------------------------------


def test_first_install_seeds_then_reinstall_only_rebuilds_the_guard():
    engine = FakeEngine()
    node = fd.FenceNode(engine)
    first = node.install("a", 7, revision="r7")
    assert first.seeded and first.writer == writer_adopt.WriterRow("a", 7, "r")
    assert first.guard.complete
    assert engine.executed[0] == fs.install_statements(("a", 7, "r7"))
    assert engine.commits == [fs.INSTALL_COMMIT_MESSAGE]

    again = node.install("z", 99)
    assert not again.seeded and again.writer.frame == "a" and again.writer.epoch == 7
    assert engine.executed[1] == fs.install_statements(None)


def test_install_reads_the_store_and_guards_the_v74_tables_it_has():
    """A first install on a v74 store and a re-install on a migrated one both guard the v74
    tables, because the install reads the store's tables first."""
    v74 = fs.GUARDED_IF_PRESENT
    engine = FakeEngine(tables=v74)
    first = fd.FenceNode(engine).install("a", 7, revision="r7")
    assert engine.executed[0] == fs.install_statements(("a", 7, "r7"), v74)
    assert first.guard.complete and first.guard.total == 56

    migrated = FakeEngine()
    node = fd.FenceNode(migrated)
    assert node.install("a", 7).guard.total == 44
    migrated.tables = set(v74)  # bd 1.4 migrates the store: v74 tables, no triggers on them
    assert not node.guard_report().complete
    again = node.install("z", 99)
    assert migrated.executed[-1] == fs.install_statements(None, v74)
    assert again.guard.complete and again.guard.total == 56 and not again.seeded


def test_install_that_leaves_the_guard_short_raises():
    engine = FakeEngine()
    engine.complete_on_install = False
    with pytest.raises(fd.GuardIncomplete):
        fd.FenceNode(engine).install("a", 1)


# ---- identity ----------------------------------------------------------------------------


def test_ident_provisioning_refuses_until_the_ignore_row_is_committed():
    engine = FakeEngine(ignore=(False, True))  # in the working set, not yet on HEAD
    node = fd.FenceNode(engine)
    with pytest.raises(fd.IdentNotIgnored, match="not committed on HEAD"):
        node.provision_ident("a")
    assert engine.executed == []
    engine.ignore_head = True
    node.provision_ident("a", "replica")
    assert engine.executed == [fs.ident_statements("a", "replica")]


def test_ident_that_shows_in_dolt_status_is_refused():
    engine = FakeEngine(ignore=(True, True))
    engine.status = [fs.LOCAL_IDENT_TABLE]
    with pytest.raises(fd.IdentStaged):
        fd.FenceNode(engine).provision_ident("a")


# ---- the HiveFence port ------------------------------------------------------------------


def test_node_implements_the_adopt_and_reclaim_ports():
    from beadhive import failover_reclaim
    from beadhive_hq_storage import HiveFence
    from beadhive_hq_storage_dolt import DoltHiveFence

    node = fd.FenceNode(FakeEngine())
    assert isinstance(node, failover_reclaim.ReclaimData)
    assert isinstance(node, HiveFence)  # the resolver answers the port (hq-storage-port-adr §6)
    assert isinstance(node.fence, DoltHiveFence) and node.fence.engine is node.engine
    # the legacy node operations moved onto the Dolt-only capabilities (bh-3kl1k)
    for method in ("history_max_epoch", "push_main"):
        assert not hasattr(node, method)
    from beadhive_hq_storage_dolt import DoltAccounts, DoltHistory, DoltMerge

    assert isinstance(node.capability(DoltHistory), DoltHistory)
    assert isinstance(node.capability(DoltMerge), DoltMerge)
    assert node.capability(DoltAccounts) is None  # a server login's, never a fence's
    assert not hasattr(node, "trigger_count")
    assert node.writer() is None


def test_node_sync_failure_is_data_unreachable_and_the_ports_unavailable():
    from beadhive_hq_storage import StorageUnavailable

    class Unreachable(FakeEngine):
        def fetch(self):
            raise fd.SqlFailed("dolt fetch: could not read from remote repository")

    node = fd.FenceNode(Unreachable(writer=("a", 1)))
    with pytest.raises(writer_adopt.DataUnreachable, match="could not read from remote") as exc:
        node.sync_to_remote()
    assert isinstance(exc.value, StorageUnavailable)


def test_push_maps_a_rejection_to_false_and_anything_else_to_unreachable(monkeypatch, tmp_path):
    outputs = iter(
        [
            subprocess.CompletedProcess([], 0, "", ""),
            subprocess.CompletedProcess([], 1, "", "! [rejected] main -> main (non-fast-forward)"),
            subprocess.CompletedProcess([], 1, "", "could not read from remote repository"),
        ]
    )
    monkeypatch.setattr(fd, "run", lambda *a, **k: next(outputs))
    engine = fd.DoltCliEngine(tmp_path)
    assert engine.push() is True
    assert engine.push() is False
    with pytest.raises(writer_adopt.DataUnreachable):
        engine.push()


# ---- server mode: one `bd sql` per batch (bh-94yupe) -------------------------------------


def _bd_recorder(monkeypatch, rc: int = 0, err: str = ""):
    calls: list[list[str]] = []

    def fake_run(cmd, **_):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, rc, "", err)

    monkeypatch.setattr(fd, "run", fake_run)
    return calls


def test_server_execute_sends_the_whole_batch_as_one_bd_sql(monkeypatch, tmp_path):
    calls = _bd_recorder(monkeypatch)
    engine = fd.BdServerEngine(tmp_path)
    install = fs.install_statements(("a", 1, "r1"))
    engine.execute(install)
    assert len(calls) == 1
    assert calls[0][:4] == ["bd", "-C", str(tmp_path), "sql"]
    assert calls[0][4] == "; ".join(install)  # trigger bodies ride intact, ';' and all
    engine.execute([])
    engine.execute_session([])
    assert len(calls) == 1  # an empty batch makes no call


def test_server_execute_session_no_longer_refuses_a_semicolon(monkeypatch, tmp_path):
    calls = _bd_recorder(monkeypatch)
    body = fs.guard_statements(("issues",))[3]  # a trigger body: `begin ...; ...; end`
    assert body.startswith("CREATE TRIGGER") and ";" in body
    fd.BdServerEngine(tmp_path).execute_session(["SET @x = 'a;b'", body])
    assert calls == [["bd", "-C", str(tmp_path), "sql", f"SET @x = 'a;b'; {body}"]]


def test_a_failure_inside_a_server_batch_raises_naming_the_whole_batch(monkeypatch, tmp_path):
    _bd_recorder(monkeypatch, rc=1, err="Error 1146: table not found: nope")
    engine = fd.BdServerEngine(tmp_path)
    with pytest.raises(
        fd.SqlFailed, match=r"batch of 3 statements .*may have run.*table not found"
    ):
        engine.execute(["CREATE TABLE t (id INT)", "INSERT INTO nope VALUES (1)", "SELECT 1"])
    with pytest.raises(fd.SqlFailed, match=r"batch of 2 statements"):
        engine.execute_session(["SET @a = 1", "INSERT INTO nope VALUES (1)"])
    with pytest.raises(fd.SqlFailed, match=r"statement 'INSERT INTO nope': Error 1146"):
        engine.execute(["INSERT INTO nope VALUES (1)"])


def test_a_batch_past_the_argv_limit_is_split_in_order(monkeypatch, tmp_path):
    calls = _bd_recorder(monkeypatch)
    monkeypatch.setattr(fd, "_BATCH_MAX_BYTES", 30)
    statements = ["INSERT INTO t VALUES (1)", "INSERT INTO t VALUES (2)", "x" * 50, "SELECT 1"]
    fd.BdServerEngine(tmp_path).execute(statements)
    assert [c[4] for c in calls] == statements  # each run fits alone; order kept
    calls.clear()
    monkeypatch.setattr(fd, "_BATCH_MAX_BYTES", 60)
    fd.BdServerEngine(tmp_path).execute(statements)
    assert [c[4] for c in calls] == ["; ".join(statements[:2]), "; ".join(statements[2:])]


def test_a_failed_chunk_stops_the_later_chunks(monkeypatch, tmp_path):
    calls = _bd_recorder(monkeypatch, rc=1, err="boom")
    monkeypatch.setattr(fd, "_BATCH_MAX_BYTES", 30)
    with pytest.raises(fd.SqlFailed, match="boom"):
        fd.BdServerEngine(tmp_path).execute(["INSERT INTO t VALUES (1)"] * 3)
    assert len(calls) == 1


def test_a_statement_over_the_argv_limit_is_sql_failed_with_nothing_sent(monkeypatch, tmp_path):
    """exec refuses one argv string over MAX_ARG_STRLEN with E2BIG (an OSError); every caller
    (frame_merge's session batch included) catches only SqlFailed, so it must be that."""
    calls = _bd_recorder(monkeypatch)
    engine = fd.BdServerEngine(tmp_path)
    huge = "INSERT INTO t VALUES ('" + "x" * (fd._ARG_MAX_BYTES) + "')"
    with pytest.raises(fd.SqlFailed, match=r"over the \d+-byte argv limit; nothing was sent"):
        engine.execute([huge])
    with pytest.raises(fd.SqlFailed, match=r"batch of 2 statements .*argv limit"):
        engine.execute_session(["SET @a = 1", huge])  # a session batch is never split
    assert calls == []


def test_an_oversize_statement_after_smaller_ones_sends_nothing(monkeypatch, tmp_path):
    """The oversize statement lands in a later chunk of its own; every chunk is size-checked
    before the first is sent, so the earlier chunks never run and "nothing was sent" holds."""
    calls = _bd_recorder(monkeypatch)
    huge = "INSERT INTO t VALUES ('" + "x" * (140 * 1024) + "')"
    assert len(fd._chunks(["SELECT 1", huge])) == 2
    with pytest.raises(fd.SqlFailed, match=r"statement 'INSERT INTO t' .*nothing was sent"):
        fd.BdServerEngine(tmp_path).execute(["SELECT 1", huge])
    assert calls == []


def test_an_e2big_exec_is_sql_failed_and_other_os_errors_pass(monkeypatch, tmp_path):
    import errno

    def refuse(code):
        def fake_run(cmd, **_):
            raise OSError(code, os.strerror(code))

        return fake_run

    engine = fd.BdServerEngine(tmp_path)
    monkeypatch.setattr(fd, "run", refuse(errno.E2BIG))
    with pytest.raises(fd.SqlFailed, match="not sent"):
        engine.execute(["SELECT 1"])
    monkeypatch.setattr(fd, "run", refuse(errno.EACCES))
    with pytest.raises(PermissionError):
        engine.execute(["SELECT 1"])


#: A planted dummy ``mysql_native_password`` hash (never a real credential).
_DUMMY_HASH = "*" + "D00DFEEDC0FFEE" * 2 + "0123456789AB"


def _hex_runs(text: str) -> list[str]:
    import re

    return re.findall(r"[0-9A-Fa-f]{6,}", text)


def test_a_failed_batch_is_described_by_verb_never_by_literal(monkeypatch, tmp_path):
    _bd_recorder(monkeypatch, rc=1, err="Error 1396: Operation DROP USER failed")
    engine = fd.BdServerEngine(tmp_path)
    create = f"CREATE USER 'probe'@'%' IDENTIFIED WITH mysql_native_password AS '{_DUMMY_HASH}'"
    for batch in ([create], ["DROP USER 'probe'@'%'", create], [create, "SELECT 1"]):
        with pytest.raises(fd.SqlFailed) as failed:
            engine.execute(batch)
        message = str(failed.value).replace(str(tmp_path), "")
        assert "CREATE USER" in message and "probe" not in message
        assert _hex_runs(_DUMMY_HASH)[0] not in message and not _hex_runs(message)
    assert fd._verb("INSERT INTO zz_batch VALUES (1, 'a;b')") == "INSERT INTO zz_batch"
    assert fd._verb("CALL DOLT_MERGE('--no-ff', 'rev')") == "CALL DOLT_MERGE"
    assert fd._verb("SET @x = 'secret'") == "SET"
    assert fd._verb("UPDATE t SET v = 'secret'") == "UPDATE t SET"
    assert fd._verb("'leading literal'") == "?"


def test_a_timed_out_batch_never_echoes_its_statements(monkeypatch, tmp_path):
    def slow(cmd, **_):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(fd, "run", slow)
    create = f"CREATE USER 'probe'@'%' IDENTIFIED WITH mysql_native_password AS '{_DUMMY_HASH}'"
    with pytest.raises(fd.SqlFailed, match=r"^bd sql timed out") as failed:
        fd.BdServerEngine(tmp_path).execute([create])
    assert not _hex_runs(str(failed.value)) and "probe" not in str(failed.value)


def test_server_login_account_writes_run_as_one_unverified_batch(monkeypatch, tmp_path):
    """SQL accounts over a hive server login (``hive_server_capabilities(BdServerEngine)``) are
    the one batch writer that does not verify: create_user(replace=True), grant and revoke each
    send their whole batch as one ``bd sql``, so the statements after a failing one may have
    run; the failure still surfaces as SqlFailed, which is what the operator sees (benign:
    every account statement is one a retry converges on, see FenceEngine.execute)."""
    from beadhive.hq_storage_composition import hive_server_capabilities
    from beadhive_hq_storage_dolt import DoltAccounts, Revocation

    calls = _bd_recorder(monkeypatch, rc=1, err="Error 1396: Operation DROP USER failed")
    accounts = hive_server_capabilities(fd.BdServerEngine(tmp_path)).capability(DoltAccounts)
    with pytest.raises(
        fd.SqlFailed,
        match=r"batch of 2 statements \('DROP USER' \.\.\. "
        r"'CREATE USER'; statements after a failing one may have run\)",
    ):
        accounts.create_user("probe", "%", native_hash=_DUMMY_HASH, replace=True)
    (sent,) = [c[4] for c in calls]
    assert sent.startswith("DROP USER 'probe'@'%'; CREATE USER 'probe'@'%' IDENTIFIED WITH")
    calls.clear()
    with pytest.raises(fd.SqlFailed, match="batch of 2 statements"):
        accounts.grant("probe", "%", {"issues": ["SELECT"], "events": ["INSERT"]}, database="d")
    assert len(calls) == 1 and calls[0][4].count("GRANT ") == 2
    calls.clear()
    with pytest.raises(fd.SqlFailed, match="batch of 2 statements"):
        accounts.revoke(
            "probe",
            "%",
            [
                Revocation(
                    database="d",
                    table="issues",
                    privileges=frozenset({"SELECT"}),
                    grant_option=True,
                )
            ],
        )
    assert len(calls) == 1 and calls[0][4].startswith("REVOKE GRANT OPTION ON")


def test_a_batched_install_that_ran_past_a_failure_is_caught_by_the_guard_report():
    """bd exits 0 yet a statement in the batch did not land (the case rc cannot see): the
    install's guard-report check still refuses the node (bh-94yupe)."""

    class LostTrigger(FakeEngine):
        def execute(self, statements):
            super().execute(statements)
            self.triggers.discard(fs.trigger_names()[5])

    with pytest.raises(fd.GuardIncomplete, match="43 of 44"):
        fd.FenceNode(LostTrigger()).install("a", 1)


# ---- read-only reads for a caller that only reads (bh-6kjvwd) -------------------------------

_Q = "SELECT frame FROM bh_writer WHERE id = 1"
_RO = ["bd", "-C", "{hive}", "--readonly", "sql", "--json", _Q]
_RW = ["bd", "-C", "{hive}", "sql", "--json", _Q]


@pytest.mark.parametrize(
    ("read_only", "outcomes", "sent", "answer"),
    [
        (False, [(0, '[{"frame": "rw"}]')], [_RW], [{"frame": "rw"}]),
        (True, [(0, '[{"frame": "ro"}]')], [_RO], [{"frame": "ro"}]),
        (True, [(1, "refused"), (0, '[{"frame": "rw"}]')], [_RO, _RW], [{"frame": "rw"}]),
        (True, [(1, "refused"), (1, "Error 1146: table not found")], [_RO, _RW], "table not found"),
    ],
    ids=["plain", "read-only", "read-only-refused-falls-back", "both-fail-raises-plain-error"],
)
def test_a_read_only_query_falls_back_to_the_plain_call(
    monkeypatch, tmp_path, read_only, outcomes, sent, answer
):
    calls: list[list[str]] = []
    replies = iter(outcomes)

    def fake_run(cmd, **_):
        calls.append(list(cmd))
        rc, out = next(replies)
        return subprocess.CompletedProcess(cmd, rc, out if rc == 0 else "", "" if rc == 0 else out)

    monkeypatch.setattr(fd, "run", fake_run)
    node = fd.FenceNode(fd.BdServerEngine(tmp_path))
    node = fd.read_only(node) if read_only else node
    if isinstance(answer, str):
        with pytest.raises(fd.SqlFailed, match=answer):
            node.query(_Q)
    else:
        assert node.query(_Q) == answer
    assert calls == [[str(tmp_path) if a == "{hive}" else a for a in c] for c in sent]


def test_a_read_only_node_keeps_its_engine_settings_and_fetches_read_write(monkeypatch, tmp_path):
    calls = _bd_recorder(monkeypatch)
    db = tmp_path / "db"
    plain = fd.FenceNode(
        fd.BdServerEngine(tmp_path, remote="up", env={"K": "v"}, timeout=7.0, db_dir=db),
        remote="up",
        branch="trunk",
    )
    node = fd.read_only(plain)
    engine = node.engine
    assert isinstance(engine, fd.BdServerEngine) and engine.readonly_reads
    assert not plain.engine.readonly_reads  # the caller's node is untouched
    assert (engine.hive_dir, engine.remote, engine.env, engine.timeout, engine.store) == (
        tmp_path,
        "up",
        {"K": "v"},
        7.0,
        db,
    )
    assert (node.remote, node.branch) == ("up", "trunk")
    assert fd.read_only(node) is node
    node.fetch()  # a CALL: never through --readonly
    assert calls == [["bd", "-C", str(tmp_path), "sql", "CALL DOLT_FETCH('up')"]]


@pytest.mark.parametrize("engine", [None, fd.DoltCliEngine(Path("/nowhere"))], ids=["fake", "cli"])
def test_only_a_server_mode_node_gets_read_only_reads(engine):
    node = fd.FenceNode(engine)  # type: ignore[arg-type]
    assert fd.read_only(node) is node


def test_a_timed_out_read_only_query_never_echoes_its_statement(monkeypatch, tmp_path):
    def slow(cmd, **_):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(fd, "run", slow)
    with pytest.raises(fd.SqlFailed, match=r"^bd sql timed out") as failed:
        fd.read_only(fd.FenceNode(fd.BdServerEngine(tmp_path))).query("SELECT 'secret'")
    assert "secret" not in str(failed.value)


# ---- the data switch ---------------------------------------------------------------------


def _hive(tmp_path, mode="embedded"):
    hive = tmp_path / "hive"
    (hive / ".beads").mkdir(parents=True)
    (hive / ".beads" / "metadata.json").write_text(
        json.dumps({"dolt_mode": mode, "dolt_database": "fx"})
    )
    noms = hive / ".beads" / "embeddeddolt" / "fx" / ".dolt" / "noms"
    noms.mkdir(parents=True)
    (noms / "manifest").write_text("1")
    return hive, noms


@pytest.fixture(autouse=True)
def _fresh_probe_cache():
    fd.reset_probe_cache()
    yield
    fd.reset_probe_cache()


def test_a_hive_without_a_local_store_is_legacy_without_a_subprocess(monkeypatch, tmp_path):
    monkeypatch.setattr(fd, "run", lambda *a, **k: pytest.fail("no subprocess for a legacy hive"))
    assert fd.resolve_cut_over("fx", tmp_path) is None
    (tmp_path / ".beads").mkdir()
    (tmp_path / ".beads" / "metadata.json").write_text(json.dumps({"dolt_mode": "embedded"}))
    assert fd.resolve_cut_over("fx", tmp_path) is None  # embedded mode, no store directory


def test_only_a_hive_whose_data_carries_bh_writer_gets_the_adapter(monkeypatch, tmp_path):
    hive, noms = _hive(tmp_path)
    answers = iter([False, True])
    calls = []

    def probe(self):
        calls.append(1)
        return next(answers)

    monkeypatch.setattr(fd.FenceNode, "is_cut_over", probe)
    assert fd.resolve_cut_over("fx", hive) is None
    assert fd.resolve_cut_over("fx", hive) is None  # memoised: same store fingerprint
    assert len(calls) == 1
    (noms / "journal").write_text("write")  # the store moved (a pull brought the cutover)
    node = fd.resolve_cut_over("fx", hive)
    assert isinstance(node, fd.FenceNode) and len(calls) == 2
    assert isinstance(node.engine, fd.DoltCliEngine)
    assert node.engine.db_dir == hive / ".beads" / "embeddeddolt" / "fx"


def test_a_failing_probe_is_legacy_unless_the_store_was_seen_cut_over(monkeypatch, tmp_path):
    hive, noms = _hive(tmp_path)

    def broken(self):
        raise fd.SqlFailed("dolt exploded")

    monkeypatch.setattr(fd.FenceNode, "is_cut_over", broken)
    assert fd.resolve_cut_over("fx", hive) is None  # never seen cut over: today's behaviour
    monkeypatch.setattr(fd.FenceNode, "is_cut_over", lambda self: True)
    (noms / "journal").write_text("1")
    assert fd.resolve_cut_over("fx", hive) is not None
    monkeypatch.setattr(fd.FenceNode, "is_cut_over", broken)
    (noms / "journal").write_text("22")
    os.utime(noms / "journal", ns=(1, 1))
    assert fd.resolve_cut_over("fx", hive) is not None  # fails CLOSED through the node's reads


def test_server_mode_uses_bd_and_unknown_mode_is_legacy(tmp_path, monkeypatch):
    hive, _ = _hive(tmp_path, mode="server")
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(tmp_path / "shared"))
    engine = fd.engine_for(hive)
    assert isinstance(engine, fd.BdServerEngine) and engine.hive_dir == hive
    (hive / ".beads" / "metadata.json").write_text(json.dumps({"dolt_mode": "weird"}))
    assert fd.engine_for(hive) is None


def test_importing_fence_data_registers_the_product_default_idempotently(tmp_path):
    assert fence_data_port.default_resolver() is fd.resolve_cut_over
    fd.register()
    fd.register()
    assert fence_data_port.default_resolver() is fd.resolve_cut_over
    assert host_adopt.fence_data_for("fx", tmp_path) is None  # no store: legacy
    host_adopt.set_fence_data_resolver(lambda _p, _d: "custom")
    try:
        fd.register()  # a re-registration never clobbers an explicit override
        assert fence_data_port.fence_data_for("fx", tmp_path) == "custom"
    finally:
        host_adopt.set_fence_data_resolver(None)
    assert fence_data_port._fence_data_resolver is fd.resolve_cut_over  # None: the default


def test_a_process_that_never_imports_fence_data_treats_every_hive_as_legacy(tmp_path):
    """The port's built-in default is "no adapter": without the product module loaded, adopt
    and the guard take the legacy path, whatever the hive's store holds."""
    hive, _ = _hive(tmp_path)
    code = (
        "import sys\n"
        "from beadhive import fence_data_port, guard, host_adopt, host_lease\n"
        "assert 'beadhive.fence_data' not in sys.modules, 'fence_data was imported'\n"
        f"print(fence_data_port.fence_data_for('fx', {str(hive)!r}),"
        f" host_adopt.fence_data_for('fx', {str(hive)!r}))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["None", "None"]


@pytest.mark.reads_repo(paths=["src/beadhive/fence_data_port.py"])
def test_the_port_stays_a_leaf_at_module_load():
    tree = ast.parse(Path(fence_data_port.__file__).read_text())
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert all(getattr(n, "level", 0) == 0 for n in top)
    assert not any("beadhive" in (getattr(n, "module", "") or "") for n in top)


# ---- a pulled replica's identity, provisioned on demand (bh-7yuny, bh-0tjiq) ----------------


class IdentNode:
    """A cut-over replica as :func:`fd.ensure_replica_ident` sees it."""

    def __init__(self, *, ident=None, writer=("p", 4)):
        self.engine = type("E", (), {"store": "fake"})()
        self._ident, self._writer = ident, writer
        self.provisioned: list[tuple[str, str]] = []
        self.refuse: Exception | None = None

    def ident(self):
        return self._ident

    def writer(self):
        return None if self._writer is None else writer_adopt.WriterRow(*self._writer, "r")

    def provision_ident(self, frame, role="replica"):
        if self.refuse is not None:
            raise self.refuse
        self.provisioned.append((frame, role))
        self._ident = (frame, role)


@pytest.fixture
def ident_node(monkeypatch):
    fd.reset_probe_cache()
    node = IdentNode()
    node.seen = []
    monkeypatch.setattr(fd, "resolve_cut_over", lambda _p, d: node.seen.append(d) or node)
    yield node
    fd.reset_probe_cache()


def test_a_fresh_replica_gets_its_identity_from_the_write_that_needs_it(
    tmp_path, ident_node, monkeypatch
):
    """No cutover verb, HQ clone or runtime frame: the hive's own data and host.yaml suffice."""
    from beadhive import host

    monkeypatch.setattr(host, "host_id", lambda: "op-mac")
    assert fd.ensure_replica_ident(tmp_path) is None
    assert ident_node.provisioned == [("op-mac", "replica")]
    assert fd.ensure_replica_ident(tmp_path) is None  # settled once per process
    assert ident_node.seen == [tmp_path]


def test_a_replica_identity_is_never_minted_for_the_writer_or_without_a_frame(
    tmp_path, ident_node, monkeypatch
):
    from beadhive import host

    monkeypatch.setattr(host, "host_id", lambda: "p")
    refusal = fd.ensure_replica_ident(tmp_path)
    assert refusal and "names this frame (p) as bh_writer" in refusal

    def no_identity():
        raise FileNotFoundError("host.yaml")

    monkeypatch.setattr(host, "host_id", no_identity)
    assert "no frame identity" in (fd.ensure_replica_ident(tmp_path) or "")

    monkeypatch.setattr(host, "host_id", lambda: "op-mac")
    ident_node.refuse = fd.IdentNotIgnored("the dolt_ignore row is not committed on HEAD")
    assert "not committed on HEAD" in (fd.ensure_replica_ident(tmp_path) or "")
    assert ident_node.provisioned == []


def test_a_legacy_hive_or_a_provisioned_replica_needs_nothing(tmp_path, ident_node, monkeypatch):
    ident_node._ident = ("op-mac", "replica")
    assert fd.ensure_replica_ident(tmp_path) is None and ident_node.provisioned == []
    fd.reset_probe_cache()
    monkeypatch.setattr(fd, "resolve_cut_over", lambda _p, _d: None)
    assert fd.ensure_replica_ident(tmp_path / "legacy") is None


def test_an_unreadable_identity_table_is_not_this_probes_call(tmp_path, ident_node, monkeypatch):
    """A replica whose identity table exists in another shape (or cannot be read) is left to bd
    and its guard: the probe never refuses a write on a read failure."""

    def unreadable():
        raise fd.SqlFailed('column "role" could not be found in any table in scope')

    monkeypatch.setattr(ident_node, "ident", unreadable)
    assert fd.ensure_replica_ident(tmp_path) is None
    assert ident_node.provisioned == []
