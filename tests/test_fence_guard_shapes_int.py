"""Every statement shape against the product write guard, per measured Dolt (bh-i9pfdm).

Promoted from ``bh-rvznw``'s scratch probes (``docs/spikes/bh-rvznw-write-guard-dolt-2.7.md``
Evidence 1, "Addendum: bh-i9pfdm"), so a Dolt that regresses any of them fails the canary, not
only the CLI ``INSERT`` / ``UPDATE`` / ``DELETE`` that :func:`harness.trigger_canary.
check_guard_marks` covers:

* the nine shapes of :func:`harness.trigger_canary.guard_shapes` (single and multi-row
  ``INSERT``, ``UPDATE``, ``DELETE``, ``INSERT ... SELECT``, ``REPLACE``, ``INSERT ... ON
  DUPLICATE KEY UPDATE``, an ``UPDATE`` matching no row, and ``labels``), under autocommit and
  inside ``BEGIN ... COMMIT``, on the Dolt CLI and through a private ``sql-server`` session;
  a non-writer's run is refused with the guard's SIGNAL and leaves no row and no mark (a
  row-less ``UPDATE`` is accepted and writes nothing), and a writer's run leaves
  :func:`~harness.trigger_canary.expected_marks` marks for the installed profile;
* on the session, a client that ignores the refusal, writes an unguarded row in the same
  transaction and ``COMMIT``\\ s anyway, and ``dolt_force_transaction_commit``;
* the guarded/unguarded split over all 14 ``GUARDED_TABLES`` and the trigger inventory;
* the wrong-profile cross-check: every engine check that reads the installed profile, handed
  the contrary profile, must fail (so each such check discriminates on at least one of its
  per-version assertions; it does not show that every single assertion does).

Each test runs its whole matrix and names every failing case, not just the first. Every store
is disposable under ``tmp_path``: Dolt CLI repos with their own ``HOME`` / ``DOLT_ROOT_PATH``,
and one owned ``sql-server`` (:class:`beadhive_hq_storage_dolt.contract.DoltSqlServer`).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import test_fence_data_int as data
import test_fence_trigger_canary_int as canary
from beadhive import fence_schema as fs
from beadhive_hq_storage_dolt.contract import DoltSqlServer
from harness import trigger_canary as tc
from test_fence_data_int import _node, _repo

pymysql = pytest.importorskip("pymysql")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.fence_canary,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None, reason="bd/dolt not installed"
    ),
]

WRITER, OTHER, EPOCH = "A", "B", 7
MODES = (("autocommit", False), ("transaction", True))


def _fail_listing(problems: list[str], what: str) -> None:
    tc.expect(not problems, what, f"{len(problems)} case(s): " + "; ".join(problems))


# --------------------------------------------------------------------------------------------
# Engines: the same matrix on the Dolt CLI and on one sql-server session


class _Cli:
    """A product-guarded Dolt CLI repo (the embedded-mode engine)."""

    name = "cli"

    def __init__(self, root: Path, db: str, ident: str):
        self.repo = _repo(root, db)
        node = _node(self.repo)
        node.install(WRITER, EPOCH)
        node.provision_ident(ident)

    def ident(self, frame: str) -> None:
        self.repo.ok("sql", stdin=fs.render_script(fs.ident_statements(frame)))

    def write(self, stmt: str) -> None:
        self.repo.ok("sql", "-q", stmt)

    def attempt(self, stmt: str, txn: bool) -> str | None:
        """Run ``stmt``; the refusal text, or ``None`` when accepted."""
        script = f"begin;\n{stmt};\ncommit;\n" if txn else f"{stmt};\n"
        return tc.refusal(self.repo.sql(script))

    def value(self, query: str) -> object:
        return json.dumps(self.repo.rows(query), sort_keys=True)

    def marks(self) -> int:
        return self.repo.count("select count(*) from bh_write_mark")


class _Session:
    """One ``sql-server`` session on a product-guarded database (the server-mode engine). In a
    transaction a refused statement is followed, on the SAME session, by an unguarded write and
    ``COMMIT``: a client that ignores the error must still land nothing of the refused one."""

    def __init__(self, server: DoltSqlServer, db: str, name: str = "sql-server"):
        self.name = name
        self.conn = server.connect(db)
        self.cur = self.conn.cursor()

    @classmethod
    def provisioned(cls, server: DoltSqlServer, db: str, ident: str) -> _Session:
        """A new database with the bd stand-in tables and the product install, as ``ident``."""
        root = server.connect()
        try:
            root.cursor().execute(f"create database {db}")
        finally:
            root.close()
        session = cls(server, db)
        for stmt in data._STUBS.split(";\n"):
            session.cur.execute(stmt.strip().rstrip(";"))
        session.cur.execute("call dolt_commit('-Am', 'bd schema stand-in')")
        for stmt in fs.install_statements(seed=(WRITER, EPOCH, "r0")):
            session.cur.execute(stmt)
        session.cur.execute(f"call dolt_commit('-Am', {fs.quote(fs.INSTALL_COMMIT_MESSAGE)})")
        session.ident(ident)
        return session

    def ident(self, frame: str) -> None:
        for stmt in fs.ident_statements(frame):
            self.cur.execute(stmt)

    def write(self, stmt: str) -> None:
        self.cur.execute(stmt)

    def attempt(self, stmt: str, txn: bool, after: str = "") -> str | None:
        error = None
        if txn:
            self.cur.execute("begin")
        try:
            self.cur.execute(stmt)
        except pymysql.MySQLError as exc:
            error = str(exc)
        if txn:
            if after:
                self.cur.execute(after)
            self.cur.execute("commit")
        return error

    def value(self, query: str) -> object:
        self.cur.execute(query)
        return repr(self.cur.fetchall())

    def marks(self) -> int:
        self.cur.execute("select count(*) from bh_write_mark")
        return int(self.cur.fetchone()[0])


@pytest.fixture
def server(tmp_path):
    with DoltSqlServer(tmp_path / "srv", pymysql.connect, hold_slot=False) as srv:
        yield srv


# --------------------------------------------------------------------------------------------
# The matrices


def _nonwriter_matrix(engine) -> list[str]:
    """Run every shape as a non-writer in both transaction modes; one message per wrong case."""
    problems: list[str] = []
    for mode, txn in MODES:
        for index, shape in enumerate(tc.guard_shapes(f"n{mode[0]}")):
            case = f"{engine.name} {mode} {shape.label}"
            if shape.setup:
                engine.ident(WRITER)
                for stmt in shape.setup:
                    engine.write(stmt)
                engine.ident(OTHER)
            marks, rows = engine.marks(), engine.value(tc.SHAPE_DIGEST)
            if isinstance(engine, _Session):
                after = f"replace into metadata values ('after-{mode}-{index}', 'x')"
                error = engine.attempt(shape.sql, txn, after=after)
            else:
                error = engine.attempt(shape.sql, txn)
            if shape.fires:
                if error is None or fs.GUARD_REFUSAL not in error:
                    problems.append(f"{case}: not refused by the guard ({error or 'accepted'})")
            elif error is not None:
                problems.append(f"{case}: a row-less statement was refused ({error})")
            if engine.marks() != marks:
                problems.append(f"{case}: left {engine.marks() - marks} marks")
            if engine.value(tc.SHAPE_DIGEST) != rows:
                problems.append(f"{case}: changed issues/labels rows")
    return problems


def _writer_matrix(engine, profile: tc.DoltProfile) -> list[str]:
    """Run every shape as the writer in both modes; marks per :func:`expected_marks`."""
    problems: list[str] = []
    for mode, txn in MODES:
        for shape in tc.guard_shapes(f"w{mode[0]}"):
            case = f"{engine.name} {mode} {shape.label}"
            for stmt in shape.setup:
                engine.write(stmt)
            marks = engine.marks()
            error = engine.attempt(shape.sql, txn)
            want = tc.expected_marks(profile, shape.fires)
            got = engine.marks() - marks
            if error is not None:
                problems.append(f"{case}: the writer was refused ({error})")
            elif got != want:
                problems.append(f"{case}: {got} marks, expected {want} on {profile.name}")
    epochs = engine.value("select distinct epoch from bh_write_mark")
    if epochs != engine.value(f"select {EPOCH} as epoch"):
        problems.append(f"{engine.name}: marks not all at the writer's epoch ({epochs})")
    return problems


def test_cli_non_writer_is_refused_on_every_shape_and_leaves_nothing(tmp_path):
    _fail_listing(
        _nonwriter_matrix(_Cli(tmp_path, "n", OTHER)),
        "the guard refuses a non-writer's every guarded statement shape on the Dolt CLI and the "
        "refusal leaves no row and no mark",
    )


def test_cli_writer_marks_every_shape_per_the_installed_profile(tmp_path):
    _fail_listing(
        _writer_matrix(_Cli(tmp_path, "w", WRITER), tc.installed_dolt_profile()),
        "every accepted writer statement shape leaves the installed profile's marks on the CLI",
    )


@pytest.mark.dolt_server
def test_session_matrix_holds_on_a_sql_server(server):
    """Both matrices on one private sql-server, then ``dolt_force_transaction_commit``: forcing
    the commit past errors must not let a refused statement's rows or marks land."""
    profile = tc.installed_dolt_profile()
    problems = _writer_matrix(_Session.provisioned(server, "w", WRITER), profile)
    problems += _nonwriter_matrix(_Session.provisioned(server, "n", OTHER))

    forced = _Session(server, "n", name="sql-server forced-commit")
    forced.cur.execute("set @@dolt_force_transaction_commit = 1")
    insert = tc.guard_shapes("fc")[1].sql
    for mode, txn in MODES:
        marks = forced.marks()
        error = forced.attempt(insert.replace("fci", f"fc{mode[0]}"), txn)
        if error is None or fs.GUARD_REFUSAL not in error:
            problems.append(f"forced-commit {mode}: not refused ({error or 'accepted'})")
        if forced.marks() != marks:
            problems.append(f"forced-commit {mode}: left {forced.marks() - marks} marks")
    if forced.value("select count(*) from issues where id like 'fc%'") != repr(((0,),)):
        problems.append("forced-commit: refused rows landed")
    _fail_listing(
        problems,
        "the guard's refusals, rollback and marks hold through a sql-server session (refused "
        "statement then COMMIT, dolt_force_transaction_commit)",
    )


def test_every_guarded_table_refuses_a_non_writer_and_the_split_holds(tmp_path):
    """All 14 ``GUARDED_TABLES`` refuse a non-writer; ``child_counters`` and ``metadata`` accept,
    including bd's migration-0011 multi-table ``DELETE``; the trigger inventory is 3 per guarded
    table plus one monotonic trigger on each fence table, and nothing else."""
    engine = _Cli(tmp_path, "s", OTHER)
    problems = []
    for table in fs.GUARDED_TABLES:
        stmt = (
            tc.ISSUE_INSERT.format(id="sp1")
            if table == "issues"
            else f"insert into `{table}` (id, v) values ('sp1', 'v')"
        )
        error = engine.attempt(stmt, txn=False)
        if error is None or fs.GUARD_REFUSAL not in error:
            problems.append(f"{table}: not refused ({error or 'accepted'})")
    for label, stmt in (
        ("child_counters", "insert into child_counters values ('p', 1)"),
        ("metadata", "insert into metadata values ('clone_id', 'b')"),
        (
            "child_counters multi-table delete",
            "delete cc from child_counters cc join issues i on i.id = cc.parent_id",
        ),
    ):
        error = engine.attempt(stmt, txn=False)
        if error is not None:
            problems.append(f"{label}: an unguarded write was refused ({error})")
    inventory = {
        row["t"]: int(row["n"])
        for row in engine.repo.rows(
            "select event_object_table t, count(*) n from information_schema.triggers "
            "where trigger_schema = database() group by event_object_table"
        )
    }
    want = {t: 3 for t in fs.GUARDED_TABLES} | {"bh_writer": 1, "bh_epoch_live": 1}
    if inventory != want:
        problems.append(f"trigger inventory {inventory}, expected {want}")
    _fail_listing(problems, "the guarded/unguarded table split")


# --------------------------------------------------------------------------------------------
# Wrong-profile cross-check: each check discriminates on at least one per-version assertion


def _session_matrix(tmp_path):
    with DoltSqlServer(tmp_path / "srv", pymysql.connect, hold_slot=False) as srv:
        test_session_matrix_holds_on_a_sql_server(srv)


@pytest.mark.parametrize(
    "check",
    [
        canary.test_guard_marks_every_writer_statement_once_and_refusal_rolls_it_back,
        canary.test_r5_dolt_trigger_bugs_still_behave_as_the_guard_assumes,
        canary.test_datetime6_minus_interval_drops_fractional_seconds,
        pytest.param(
            canary.test_r5_commit_ancestors_where_on_a_merge_head_fails_max1row_on_sql_server,
            marks=pytest.mark.dolt_server,
        ),
        data.test_product_guard_marks_every_writer_statement_once_and_refuses_a_non_writer,
        test_cli_writer_marks_every_shape_per_the_installed_profile,
        pytest.param(_session_matrix, marks=pytest.mark.dolt_server),
    ],
    ids=lambda f: f.__name__.removeprefix("test_")[:48],
)
def test_each_engine_check_fails_under_the_contrary_profile(tmp_path, monkeypatch, check):
    """Each check that reads the installed profile, handed :func:`contrary_profile` (every
    measured behaviour flipped), must fail. Every field flips at once, so this shows each check
    has at least one per-version assertion that tells the two apart, not that each assertion
    does."""
    contrary = tc.contrary_profile(tc.installed_dolt_profile())
    monkeypatch.setattr(tc, "installed_dolt_profile", lambda: contrary)
    # The failure must be a profile-dependent expectation (its message names the profile), not
    # some unrelated break that would make this pass vacuously.
    with pytest.raises(tc.AssumptionBroken, match="contrary of"):
        check(tmp_path)
