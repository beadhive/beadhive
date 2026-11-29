"""Dolt storage-semantics contracts for the SQL HQ and the hive fence, per measured Dolt version,
folded into the Dolt adapter's suite (bh-br1cd; origin: bh-3nfbn, spikes bh-wtsrc, bh-sieai and
bh-uhx2r; made version-aware in bh-9adc1).

Permanent, real-Dolt contracts about what the server itself guarantees, independent of any Python
adapter: grants confine a frame principal, operator triggers stamp server UTC, trigger-body DML is
invoker-checked, host-pinned accounts refuse a leaked password, which logins can set server
globals, and renewal rows leave no history. ``beadhive_hq_storage_dolt`` relies on every one of
them (its stamping triggers, its ignored ``hq_live_*`` tables, its fence bump), so they run here,
beside the adapter's contract suite, and nowhere else.
``docs/spikes/bh-wtsrc-receiver-removal-liveness.md`` records the evidence and the "Retired to
permanent suites" table; ``docs/spikes/bh-2uwj1-dolt-latest-stable.md`` the per-version findings.

Versions: every test runs only on a Dolt in :data:`MEASURED_DOLT_SEMANTICS` and fails (never
skips) on any other, so a new Dolt cannot borrow a neighbour's expectations. Where a behaviour
differs by version, the test asserts each measured version's behaviour, not the oldest one's.

Layout, so sibling beads can extend it (add a new section; reuse the helpers, do not copy them):

1. Owned, isolated server and SQL helpers (``_isolated_server``, ``_connect``, ``_sql``).
2. Operator-provisioned schema (``_provision``): ``hq_grant`` plus per-frame session/evidence
   tables, triggers and principals.
3. Contract sections, one ``# ---`` block each:
   * grants (``frame_grant``), triggers (``operator_trigger``, ``trigger_body``), accounts
     (``host_pinned``), globals (``set_globals``), history (``session_rows``) -- bh-3nfbn;
   * epoch-fence engine contracts on one server (forced globals, ALL grant) -- bh-uhx2r;
   * write-guard engine contracts (merge/pull/cherry-pick/revert never fire the guard's
     triggers; Dolt CLI, no server) -- bh-sieai.

Every server is owned by the test (:class:`beadhive_hq_storage_dolt.contract.DoltSqlServer`: its
own ``DOLT_ROOT_PATH``, ``HOME``, port and one ``BH_DOLT_SLOTS`` slot). Some probes deliberately
run ``SET GLOBAL`` / ``SET PERSIST`` as an unprivileged frame principal (accepted on 2.3.5) and as
root; the isolated root keeps the persisted value inside ``tmp_path`` and out of the operator's
``~/.dolt/config_global.json``.
No contract waits on wall time: the renewal-latency samples of the original spike stay in its
evidence record, not in a gate.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from beadhive_hq_storage_dolt.contract import DoltSqlServer

pymysql = pytest.importorskip("pymysql")

pytestmark = [pytest.mark.integration, pytest.mark.dolt_server]

DB = "hq_live"
PASSWORD = "fixture-only"


@dataclass(frozen=True)
class DoltSemantics:
    """What one measured Dolt version does where the contracts below differ by version."""

    #: ``SET GLOBAL`` / ``SET PERSIST`` need ``SUPER`` (error 1227), even for a login with ``ALL``
    #: on the database. ``False``: any login may run them, whatever its grants (bh-wtsrc E4).
    globals_need_super: bool


#: Dolt versions this whole file has been run on, with their measured differences. This is the
#: evidence set for these contracts, not the support statement
#: (``beadhive.dolt_server_version.SUPPORTED_DOLT_SERVER_VERSIONS``). Add a version only after
#: running this file on it and reading every failure (bh-2uwj1). 2.4.2 (globals open) and 2.6.2
#: (globals need SUPER) were probed for the globals row alone, not for this file, so they are
#: absent; nothing in 2.5.x was measured.
MEASURED_DOLT_SEMANTICS: dict[str, DoltSemantics] = {
    "2.3.5": DoltSemantics(globals_need_super=False),
    "2.7.7": DoltSemantics(globals_need_super=True),
}

#: Statements that change a server-wide setting, in the order bh-wtsrc E4 measured them.
GLOBAL_SETS = (
    "SET GLOBAL max_connections = 1",
    "SET GLOBAL read_only = 1",
    "SET GLOBAL dolt_force_transaction_commit = 1",
    "SET GLOBAL dolt_transaction_commit = 1",
    "SET GLOBAL time_zone = '+14:00'",
    "SET GLOBAL sql_mode = ''",
)
OBSERVE_GLOBALS = (
    "SELECT @@global.max_connections, @@global.read_only, "
    "@@global.dolt_force_transaction_commit, @@global.dolt_transaction_commit, "
    "@@global.time_zone"
)


# --- owned, isolated server ---------------------------------------------------------------------


@contextmanager
def _isolated_server(tmp_path: Path):
    """Start an owned dolt sql-server whose global config lives under *tmp_path* only."""
    if shutil.which("dolt") is None:
        pytest.skip("dolt binary unavailable")
    with DoltSqlServer(tmp_path, pymysql.connect) as server:
        _semantics(_connect(server.port))  # refuse an unmeasured Dolt before any contract runs
        yield server.port, tmp_path / "dolt-root"


def _measured(version: object) -> DoltSemantics:
    """The measured semantics of Dolt *version*; a hard failure (not a skip) for any other."""
    semantics = MEASURED_DOLT_SEMANTICS.get(version) if isinstance(version, str) else None
    if semantics is None:
        pytest.fail(
            f"Dolt {version!r} is not a version these contracts were measured on "
            f"({', '.join(sorted(MEASURED_DOLT_SEMANTICS))}). Run this file on it, read every "
            "failure and add it to MEASURED_DOLT_SEMANTICS; never assume a neighbour's behaviour.",
            pytrace=False,
        )
    return semantics


def _semantics(connection) -> DoltSemantics:
    """The measured semantics of the server behind *connection* (see :func:`_measured`)."""
    return _measured(_sql(connection, "SELECT DOLT_VERSION()")[0][0])


def _connect(port, user="root", password="", database=None, bind_address=None):
    return pymysql.connect(
        host="127.0.0.1",
        bind_address=bind_address,
        port=port,
        user=user,
        password=password,
        database=database,
        autocommit=True,
        connect_timeout=5,
        read_timeout=15,
        write_timeout=15,
    )


def _sql(connection, statement, args=None):
    with connection.cursor() as cursor:
        cursor.execute(statement, args)
        return cursor.fetchall()


def _refusal(connection, statement) -> tuple[int, str]:
    """Run *statement* and return the server's (error code, refusal text); fail if accepted."""
    try:
        _sql(connection, statement)
    except pymysql.MySQLError as exc:
        return exc.args[0], str(exc.args[-1])
    raise AssertionError(f"frame principal was allowed: {statement}")


def _refused(connection, statement) -> str:
    """Run *statement* and return the server's refusal text; fail if it was accepted."""
    return _refusal(connection, statement)[1]


def _refused_for_lack_of_super(connection, statement) -> None:
    """*statement* is refused as a privilege error (1227, ``SUPER``), not for any other reason."""
    code, text = _refusal(connection, statement)
    assert code == 1227 and "SUPER" in text, (statement, code, text)


# --- operator-provisioned schema ---------------------------------------------------------------


def _session_ddl(frame: str) -> tuple[str, ...]:
    """One server-stamped session row and one evidence row per frame principal.

    The operator-owned BEFORE triggers overwrite every frame-supplied timestamp with
    UTC_TIMESTAMP(6), so neither a literal, a session/global time_zone nor SET timestamp can move
    a renewal or measurement.  Triggers only assign NEW.* columns: they write no other table.
    """
    return (
        f"CREATE TABLE frame_{frame}_session (id TINYINT PRIMARY KEY CHECK (id = 1), "
        "epoch BIGINT UNSIGNED NOT NULL, renewed_at DATETIME(6) NOT NULL)",
        f"CREATE TRIGGER frame_{frame}_session_ins BEFORE INSERT ON frame_{frame}_session "
        "FOR EACH ROW SET NEW.renewed_at = UTC_TIMESTAMP(6)",
        f"CREATE TRIGGER frame_{frame}_session_upd BEFORE UPDATE ON frame_{frame}_session "
        "FOR EACH ROW SET NEW.renewed_at = UTC_TIMESTAMP(6)",
        f"INSERT INTO frame_{frame}_session (id, epoch, renewed_at) VALUES (1, 1, '1970-01-02')",
        f"CREATE TABLE frame_{frame}_evidence (id TINYINT PRIMARY KEY CHECK (id = 1), "
        "release_digest VARCHAR(80) NOT NULL, profile VARCHAR(64) NOT NULL, "
        "status VARCHAR(32) NOT NULL, measured_at DATETIME(6) NOT NULL)",
        f"CREATE TRIGGER frame_{frame}_evidence_ins BEFORE INSERT ON frame_{frame}_evidence "
        "FOR EACH ROW SET NEW.measured_at = UTC_TIMESTAMP(6)",
        f"CREATE TRIGGER frame_{frame}_evidence_upd BEFORE UPDATE ON frame_{frame}_evidence "
        "FOR EACH ROW SET NEW.measured_at = UTC_TIMESTAMP(6)",
        f"INSERT INTO frame_{frame}_evidence VALUES (1, 'none', 'none', 'unknown', '1970-01-02')",
        f"CREATE USER frame_{frame}@'%' IDENTIFIED BY '{PASSWORD}'",
        # Liveness: renew only (UPDATE).  Evidence: replace own row only.  Authority: read only.
        f"GRANT SELECT, UPDATE ON {DB}.frame_{frame}_session TO frame_{frame}@'%'",
        f"GRANT SELECT, UPDATE ON {DB}.frame_{frame}_evidence TO frame_{frame}@'%'",
        f"GRANT SELECT ON {DB}.hq_grant TO frame_{frame}@'%'",
    )


def _provision(port, frames=("a", "b"), *, session_ttl_ms=300_000, evidence_ttl_ms=900_000):
    root = _connect(port)
    _sql(root, f"CREATE DATABASE {DB}")
    _sql(root, f"USE {DB}")
    # Ignore rules are committed before any live table exists (bh-v0k3i ordering).
    _sql(root, "INSERT INTO dolt_ignore VALUES ('frame_%', TRUE)")
    _sql(
        root,
        "CREATE TABLE hq_grant (frame_id VARCHAR(64) PRIMARY KEY, state VARCHAR(16) NOT NULL, "
        "epoch BIGINT UNSIGNED NOT NULL, release_digest VARCHAR(80) NOT NULL, "
        "profile VARCHAR(64) NOT NULL, session_ttl_ms INT UNSIGNED NOT NULL, "
        "evidence_ttl_ms INT UNSIGNED NOT NULL)",
    )
    for frame in frames:
        _sql(
            root,
            "INSERT INTO hq_grant VALUES (%s,'active',1,%s,'factory',%s,%s)",
            (frame, "sha256:" + "1" * 64, session_ttl_ms, evidence_ttl_ms),
        )
    _sql(root, "CALL DOLT_ADD('hq_grant','dolt_ignore')")
    _sql(root, "CALL DOLT_COMMIT('-m','operator grants and ignore policy')")
    for frame in frames:
        for statement in _session_ddl(frame):
            _sql(root, statement)
    # Dispatcher/reader principal: SELECT only.
    _sql(root, f"CREATE USER reader@'%' IDENTIFIED BY '{PASSWORD}'")
    _sql(root, f"GRANT SELECT ON {DB}.* TO reader@'%'")
    return root


# --- contracts: grants, triggers, accounts, globals, history (bh-3nfbn) ---------------------


def test_frame_grant_confines_writes_to_its_own_session_and_evidence(tmp_path):
    with _isolated_server(tmp_path) as (port, _root):
        root = _provision(port)
        frame_a = _connect(port, "frame_a", PASSWORD, DB)

        _sql(frame_a, "UPDATE frame_a_session SET epoch = epoch WHERE id = 1")
        _sql(frame_a, "UPDATE frame_a_evidence SET status = 'conformant' WHERE id = 1")

        refusals = {
            statement: _refused(frame_a, statement)
            for statement in (
                # cross-frame rows
                "UPDATE frame_b_session SET epoch = 9 WHERE id = 1",
                "UPDATE frame_b_evidence SET status = 'non-conformant' WHERE id = 1",
                "SELECT * FROM frame_b_session",
                # authority
                "UPDATE hq_grant SET state = 'active'",
                "INSERT INTO hq_grant VALUES ('c','active',1,'x','factory',1,1)",
                "DELETE FROM hq_grant",
                # own rows: renew-only, no fresh rows, no deletion
                "INSERT INTO frame_a_session VALUES (1, 1, NOW())",
                "DELETE FROM frame_a_session",
                # schema and triggers
                "ALTER TABLE frame_a_session ADD COLUMN x INT",
                "DROP TABLE frame_b_session",
                "CREATE TABLE frame_c_session (id INT PRIMARY KEY)",
                "DROP TRIGGER frame_a_session_upd",
                "CREATE TRIGGER t BEFORE UPDATE ON frame_a_session FOR EACH ROW SET NEW.epoch = 9",
                # ignore policy, version control, privileges
                "INSERT INTO dolt_ignore VALUES ('hq_grant', TRUE)",
                "DELETE FROM dolt_ignore",
                "CALL DOLT_ADD('-A')",
                "CALL DOLT_COMMIT('-Am', 'frame commit')",
                "CALL DOLT_BRANCH('frame-branch')",
                "CALL DOLT_CHECKOUT('-b', 'frame-branch-2')",
                "CALL DOLT_RESET('--hard')",
                f"GRANT SELECT ON {DB}.frame_b_session TO frame_a@'%'",
                "CREATE USER intruder@'%'",
            )
        }
        assert all(refusals.values()), refusals
        # Each refusal must read "Access denied" / "command denied", which rules out a syntax
        # error or another non-privilege failure. It does not rule out a missing or mistyped
        # table: Dolt answers "Access denied" before it checks that the table exists.
        not_denied = {stmt: text for stmt, text in refusals.items() if "denied" not in text}
        assert not not_denied, not_denied
        print("GRANT_REFUSALS " + json.dumps(refusals))

        assert _sql(root, "SELECT epoch FROM frame_b_session") == ((1,),)
        assert _sql(root, "SELECT status FROM frame_b_evidence") == (("unknown",),)
        assert _sql(root, "SELECT COUNT(*) FROM hq_grant") == ((2,),)
        triggers = {row[0] for row in _sql(root, "SELECT name FROM dolt_schemas")}
        assert "frame_a_session_upd" in triggers


def test_operator_trigger_stamps_server_utc_over_frame_literals_and_time_zone(tmp_path):
    """The operator's BEFORE triggers stamp UTC_TIMESTAMP(6) over a frame's literal, its session
    time_zone, SET timestamp and a global time_zone (frame-set on 2.3.5, root-set on 2.7.7 where
    the frame is refused it); the untriggered ``frame_a_naive`` shows each hole it closes."""
    with _isolated_server(tmp_path) as (port, _root):
        root = _provision(port)
        # Negative control: the same table shape without the trigger, stamped by the frame.
        _sql(
            root,
            "CREATE TABLE frame_a_naive (id TINYINT PRIMARY KEY, renewed_at DATETIME(6))",
        )
        _sql(root, "INSERT INTO frame_a_naive VALUES (1, UTC_TIMESTAMP(6))")
        _sql(root, f"GRANT SELECT, UPDATE ON {DB}.frame_a_naive TO frame_a@'%'")
        frame_a = _connect(port, "frame_a", PASSWORD, DB)

        def skew_s(table, column="renewed_at"):
            utc_now, stamped = _sql(root, f"SELECT UTC_TIMESTAMP(6), {column} FROM {table}")[0]
            return (stamped - utc_now).total_seconds()

        # 1. A literal from the frame is overwritten.
        _sql(frame_a, "UPDATE frame_a_session SET renewed_at = '2099-01-01' WHERE id = 1")
        assert abs(skew_s("frame_a_session")) < 5
        _sql(frame_a, "UPDATE frame_a_naive SET renewed_at = '2099-01-01' WHERE id = 1")
        assert skew_s("frame_a_naive") > 365 * 86400  # hole without the trigger

        # 2. Session time_zone: NOW() shifts, the trigger's UTC_TIMESTAMP does not.
        _sql(frame_a, "SET time_zone = '+14:00'")
        _sql(frame_a, "UPDATE frame_a_session SET epoch = epoch WHERE id = 1")
        assert abs(skew_s("frame_a_session")) < 5
        _sql(frame_a, "UPDATE frame_a_naive SET renewed_at = NOW(6) WHERE id = 1")
        assert skew_s("frame_a_naive") > 13 * 3600  # NOW() follows the frame's zone

        # 3. SET timestamp does not move the server clock either way: neither the trigger's
        #    stamp nor the frame's own NOW() (Dolt accepts the statement and ignores it on both
        #    measured versions, so this step pins that, rather than discriminating the trigger).
        _sql(frame_a, "SET timestamp = 2000000000")  # 2033-05-18
        _sql(frame_a, "UPDATE frame_a_session SET epoch = epoch WHERE id = 1")
        assert abs(skew_s("frame_a_session")) < 5
        _sql(frame_a, "UPDATE frame_a_naive SET renewed_at = NOW(6) WHERE id = 1")
        assert skew_s("frame_a_naive") < 86400  # the +14:00 zone of step 2, not 2033
        _sql(frame_a, "SET timestamp = DEFAULT")

        # 4. A no-op renewal still fires the BEFORE UPDATE trigger and advances renewed_at.
        #    The operator backdates the row with the trigger briefly dropped, so the check
        #    needs no wait: only the trigger can move it off the backdated value.
        _sql(root, "DROP TRIGGER frame_a_session_upd")
        _sql(root, "UPDATE frame_a_session SET renewed_at = '1970-01-02' WHERE id = 1")
        _sql(
            root,
            "CREATE TRIGGER frame_a_session_upd BEFORE UPDATE ON frame_a_session "
            "FOR EACH ROW SET NEW.renewed_at = UTC_TIMESTAMP(6)",
        )
        _sql(frame_a, "UPDATE frame_a_session SET epoch = epoch WHERE id = 1")
        assert abs(skew_s("frame_a_session")) < 5

        # 5. Even a GLOBAL time_zone does not move trigger-stamped UTC. Where any login may set
        #    globals (2.3.5) the frame sets it. Where SET GLOBAL needs SUPER (2.7.7) the frame is
        #    refused and root sets it instead, so the stamp is still measured under a global zone.
        if _semantics(root).globals_need_super:
            _refused_for_lack_of_super(frame_a, "SET GLOBAL time_zone = '+14:00'")
            assert _sql(root, "SELECT @@global.time_zone") != (("+14:00",),)
            _sql(root, "SET GLOBAL time_zone = '+14:00'")
        else:
            _sql(frame_a, "SET GLOBAL time_zone = '+14:00'")
        fresh = _connect(port, "frame_a", PASSWORD, DB)
        # The global reached the new session, and its NOW() follows it ...
        assert _sql(fresh, "SELECT @@session.time_zone") == (("+14:00",),)
        _sql(fresh, "UPDATE frame_a_naive SET renewed_at = NOW(6) WHERE id = 1")
        assert skew_s("frame_a_naive") > 13 * 3600
        # ... but not the trigger's UTC stamp.
        _sql(fresh, "UPDATE frame_a_session SET epoch = epoch WHERE id = 1")
        assert abs(skew_s("frame_a_session")) < 5
        _sql(root, "SET GLOBAL time_zone = 'SYSTEM'")

        # 6. Evidence measurement time is server-stamped the same way.
        _sql(frame_a, "UPDATE frame_a_evidence SET measured_at = '2099-01-01' WHERE id = 1")
        assert abs(skew_s("frame_a_evidence", "measured_at")) < 5


@pytest.mark.fence_canary  # ADR condition 9: re-run on every Dolt/bd pin bump (bh-p07dv)
def test_trigger_body_writes_run_with_the_invoking_frame_privileges(tmp_path):
    """Dolt (2.3.5 and 2.7.7) checks a trigger body's DML against the *invoker*, not the creator.

    So an operator trigger cannot be a write path for a frame, NEW.*-keyed cross-table writes
    reach only tables the frame could already write, and revoking (or dropping) the creator after
    the trigger exists changes nothing.  The only safe trigger body is ``SET NEW.<col> = ...``.
    """
    with _isolated_server(tmp_path) as (port, _root):
        root = _provision(port)
        _sql(root, "CREATE TABLE status_board (frame_id VARCHAR(16) PRIMARY KEY, n INT)")
        _sql(root, "INSERT INTO status_board VALUES ('a', 0), ('b', 0)")
        _sql(root, "CREATE TABLE frame_a_keyed (id TINYINT PRIMARY KEY, frame_id VARCHAR(16))")
        _sql(root, "INSERT INTO frame_a_keyed VALUES (1, 'a')")
        _sql(root, f"CREATE USER op@'%' IDENTIFIED BY '{PASSWORD}'")
        _sql(root, f"GRANT SELECT, INSERT, UPDATE, TRIGGER ON {DB}.* TO op@'%'")
        _sql(root, f"GRANT SELECT, UPDATE ON {DB}.frame_a_keyed TO frame_a@'%'")
        operator = _connect(port, "op", PASSWORD, DB)
        _sql(
            operator,
            "CREATE TRIGGER frame_a_keyed_board AFTER UPDATE ON frame_a_keyed FOR EACH ROW "
            "UPDATE status_board SET n = n + 1 WHERE frame_id = NEW.frame_id",
        )
        frame_a = _connect(port, "frame_a", PASSWORD, DB)

        # The frame lacks UPDATE on status_board, so its own-row UPDATE is refused outright.
        assert "status_board" in _refused(
            frame_a, "UPDATE frame_a_keyed SET frame_id = 'b' WHERE id = 1"
        )
        _sql(root, "REVOKE INSERT, UPDATE ON hq_live.* FROM op@'%'")
        assert "status_board" in _refused(frame_a, "UPDATE frame_a_keyed SET id = 1 WHERE id = 1")
        _sql(root, "DROP USER op@'%'")
        assert "status_board" in _refused(frame_a, "UPDATE frame_a_keyed SET id = 1 WHERE id = 1")
        assert _sql(root, "SELECT n FROM status_board ORDER BY frame_id") == ((0,), (0,))

        # Only once the frame itself may write the shared table does NEW.* retargeting reach
        # frame b's row: no reach beyond the frame's own grant.
        _sql(root, f"GRANT SELECT, UPDATE ON {DB}.status_board TO frame_a@'%'")
        retarget = _connect(port, "frame_a", PASSWORD, DB)
        _sql(retarget, "UPDATE frame_a_keyed SET frame_id = 'b' WHERE id = 1")
        assert _sql(root, "SELECT frame_id, n FROM status_board ORDER BY frame_id") == (
            ("a", 0),
            ("b", 1),
        )
        # Triggers are versioned schema (dolt_schemas), unlike the ignored session rows.
        assert ("dolt_schemas",) in _sql(root, "SELECT table_name FROM dolt_status")


def test_host_pinned_principal_refuses_a_leaked_password_from_another_address(tmp_path):
    """Mitigation for the one new exposure: a SQL password leaked without the frame host.

    With the receiver, a stolen SQL password alone cannot forge liveness (the envelope needs the
    signing key).  Without it, the password is the liveness credential, so pin the account to
    the frame's address.  Loopback aliases stand in for two hosts.
    """
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.2", 0))
    except OSError:
        pytest.skip("no 127.0.0.2 loopback alias on this platform")
    with _isolated_server(tmp_path) as (port, _root):
        root = _provision(port)
        _sql(root, f"CREATE USER frame_p@'127.0.0.2' IDENTIFIED BY '{PASSWORD}'")
        _sql(root, f"GRANT SELECT, UPDATE ON {DB}.frame_a_session TO frame_p@'127.0.0.2'")
        with pytest.raises(pymysql.MySQLError) as refused:
            _connect(port, "frame_p", PASSWORD, DB, bind_address="127.0.0.1")
        assert refused.value.args[0] == 1045  # access denied
        pinned = _connect(port, "frame_p", PASSWORD, DB, bind_address="127.0.0.2")
        _sql(pinned, "UPDATE frame_a_session SET epoch = epoch WHERE id = 1")


def test_who_can_set_server_globals_and_persist_config(tmp_path):
    """Availability threat shared by the receiver design (bh-wtsrc E4), per measured version.

    2.3.5: globals are not privilege-checked, so any frame principal can ``SET GLOBAL`` and
    ``SET PERSIST``. 2.7.7: both need ``SUPER`` (error 1227) for a frame principal, a SELECT-only
    reader and a login with ``ALL`` on the database, and leave every global and the server's
    config untouched; a ``SUPER`` login (root) still sets them all and ``SET PERSIST`` still writes
    the server user's config, so the read-only root still matters for such a login. Every
    version: any login may still force ``dolt_force_transaction_commit`` for its own session.
    """
    with _isolated_server(tmp_path) as (port, dolt_root):
        root = _provision(port)
        frame_a = _connect(port, "frame_a", PASSWORD, DB)
        # SET PERSIST writes the server user's global Dolt config: here, the isolated root only.
        config = dolt_root / ".dolt" / "config_global.json"
        if not _semantics(root).globals_need_super:
            accepted = []
            for statement in GLOBAL_SETS:
                _sql(frame_a, statement)
                accepted.append(statement)
            observed = _sql(root, OBSERVE_GLOBALS)[0]
            assert observed == (1, 1, 1, 1, "+14:00")

            _sql(frame_a, "SET PERSIST max_connections = 777")
            assert json.loads(config.read_text())["sqlserver.global.max_connections"] == "777"
        else:
            reader = _connect(port, "reader", PASSWORD, DB)
            _sql(root, f"CREATE USER allp@'%' IDENTIFIED BY '{PASSWORD}'")
            _sql(root, f"GRANT ALL ON {DB}.* TO allp@'%'")
            all_on_db = _connect(port, "allp", PASSWORD, DB)
            before = _sql(root, OBSERVE_GLOBALS)[0]
            assert before[1:] == (0, 0, 0, "SYSTEM"), before
            for login in (frame_a, reader, all_on_db):
                for statement in (*GLOBAL_SETS, "SET PERSIST max_connections = 777"):
                    _refused_for_lack_of_super(login, statement)
            assert _sql(root, OBSERVE_GLOBALS)[0] == before
            persisted = json.loads(config.read_text()) if config.exists() else {}
            assert "sqlserver.global.max_connections" not in persisted, persisted

            # The same statements from a SUPER login: the exposure is narrowed, not gone.
            for statement in GLOBAL_SETS:
                _sql(root, statement)
            assert _sql(root, OBSERVE_GLOBALS)[0] == (1, 1, 1, 1, "+14:00")
            _sql(root, "SET PERSIST max_connections = 777")
            assert json.loads(config.read_text())["sqlserver.global.max_connections"] == "777"

        for statement in (
            "SET GLOBAL max_connections = 1000",
            "SET GLOBAL read_only = 0",
            "SET GLOBAL dolt_force_transaction_commit = 0",
            "SET GLOBAL dolt_transaction_commit = 0",
            "SET GLOBAL time_zone = 'SYSTEM'",
        ):
            _sql(root, statement)

        # Every version: no grant removes a login's session-level SET of the force variable
        # (the exposure the hardening doc says remains); it does not reach the global.
        for login in (frame_a, _connect(port, "reader", PASSWORD, DB)):
            _sql(login, "SET @@SESSION.dolt_force_transaction_commit = 1")
            seen = _sql(
                login,
                "SELECT @@SESSION.dolt_force_transaction_commit, "
                "@@GLOBAL.dolt_force_transaction_commit",
            )
            assert seen == ((1, 0),)


def test_session_rows_leave_no_history(tmp_path):
    with _isolated_server(tmp_path) as (port, _root):
        root = _provision(port)
        frame_a = _connect(port, "frame_a", PASSWORD, DB)
        head = _sql(root, "SELECT DOLT_HASHOF('HEAD')")[0][0]

        for _ in range(20):
            _sql(frame_a, "UPDATE frame_a_session SET epoch = epoch WHERE id = 1")
        for _ in range(5):
            connection = _connect(port, "frame_a", PASSWORD, DB)
            _sql(connection, "UPDATE frame_a_session SET epoch = epoch WHERE id = 1")
            connection.close()

        # 25 renewals: no Dolt commit, no staged or unstaged change, and an operator's
        # `-Am` commit cannot sweep the ignored rows into history.
        assert _sql(root, "SELECT DOLT_HASHOF('HEAD')")[0][0] == head
        pending = _sql(root, "SELECT table_name FROM dolt_status WHERE table_name LIKE 'frame_%'")
        assert pending == ()
        _sql(root, "UPDATE hq_grant SET evidence_ttl_ms = evidence_ttl_ms WHERE frame_id = 'a'")
        _sql(root, "INSERT INTO hq_grant VALUES ('c','pending',1,'x','factory',1,1)")
        _sql(root, "CALL DOLT_COMMIT('-Am', 'operator grant change')")
        changed = {
            row[0]
            for row in _sql(
                root, "SELECT table_name FROM dolt_diff WHERE commit_hash = DOLT_HASHOF('HEAD')"
            )
        }
        assert changed and not any(name.startswith("frame_") for name in changed), changed


# --- contracts: write-guard engine semantics (bh-sieai; origin: spike bh-sieai) ---------------
#
# A storage contract about Dolt itself: a BEFORE trigger is a *statement* guard.  Version-control
# operations that move rows between commits (pull-merge, branch merge, cherry-pick, revert) never
# fire it.  That is what lets an epoch bump arrive on a stale replica, and it is also why the
# guard stops raw bd but not an actor who can write a non-``main`` branch.  These tests drive the
# Dolt CLI directly (no server, no bd) with the product-shaped guard below (root's
# ``tests/harness/write_guard.guard_ddl`` for one table; this package cannot import root tests).

GUARD_REFUSAL = "bh-guard: this replica is not the bh_writer for main"


def _guard_ddl(tables: tuple[str, ...]) -> str:
    """The write guard as one ``delimiter //`` script: fence tables, the identity procedure,
    and an inline-mark-then-CALL trigger per table and event."""
    parts = [
        "create table if not exists bh_writer (id int primary key, frame varchar(64), "
        "epoch bigint);",
        "create table if not exists bh_write_mark "
        "(id varchar(36) primary key, epoch bigint, tbl varchar(64));",
        "insert ignore into dolt_ignore values ('bh_local_%', 1);",
        "delimiter //",
        "drop procedure if exists bh_guard_check//",
        "create procedure bh_guard_check()\nbegin\n  declare w varchar(64);\n"
        "  declare me varchar(64);\n  declare r varchar(16);\n"
        "  select frame into w from bh_writer where id = 1;\n"
        "  select frame, role into me, r from bh_local_ident where id = 1;\n"
        "  if coalesce(r, '') <> 'branch' and (w is null or me is null or w <> me) then\n"
        f"    signal sqlstate '45000' set message_text = '{GUARD_REFUSAL}';\n"
        "  end if;\nend//",
    ]
    for table in tables:
        for event in ("insert", "update", "delete"):
            name = f"bh_guard_{table}_{event[:3]}"
            parts.append(
                f"drop trigger if exists {name}//\n"
                f"create trigger {name} before {event} on `{table}` for each row\n"
                "begin\n  declare e bigint;\n"
                "  if coalesce(active_branch(), 'main') = 'main' then\n"
                "    select epoch into e from bh_writer where id = 1;\n"
                f"    insert into bh_write_mark (id, epoch, tbl) values (uuid(), e, '{table}');\n"
                "    call bh_guard_check();\n"
                "  end if;\nend//"
            )
    parts.append("delimiter ;")
    return "\n".join(parts) + "\n"


ISSUE_INSERT = (
    "insert into issues (id, title, description, design, acceptance_criteria, notes) "
    "values ('{id}', '{id}', '', '', '', '')"
)


class _DoltCli:
    """A Dolt CLI repo with its own HOME / DOLT_ROOT_PATH under *root*."""

    def __init__(self, root: Path, name: str):
        self.dir = root / name
        self.home = root / f"{name}-home"
        (self.home / ".dolt").mkdir(parents=True)
        (self.home / ".dolt" / "config_global.json").write_text(
            json.dumps(
                {"user.name": name, "user.email": f"{name}@x.invalid", "metrics.disabled": "true"}
            )
        )
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "DOLT_ROOT_PATH": str(self.home),
        }

    def run(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["dolt", *args],
            cwd=self.dir,
            env=self.env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def ok(self, *args: str, stdin: str | None = None) -> str:
        res = self.run(*args, stdin=stdin)
        assert res.returncode == 0, f"dolt {' '.join(args)}: {res.stdout}{res.stderr}"
        return res.stdout

    def rows(self, query: str) -> list[dict]:
        out = self.ok("sql", "-r", "json", "-q", query).strip()
        return json.loads(out).get("rows", []) if out else []

    def count(self, query: str) -> int:
        return int(next(iter(self.rows(query)[0].values())))


def _cli_refusal(res: subprocess.CompletedProcess) -> str:
    assert res.returncode != 0, f"write was accepted: {res.stdout}"
    return res.stdout + res.stderr


@pytest.mark.fence_canary  # ADR condition 9: re-run on every Dolt/bd pin bump (bh-p07dv)
def test_merge_cherry_pick_and_revert_do_not_fire_the_guard_on_the_dolt_cli(tmp_path):
    """A stale replica (identity B, writer A) still takes a true pull-merge, a local branch merge,
    a cherry-pick and a revert onto ``main``: none of them fires a trigger. The last three are
    also a guard bypass for anyone who can write a non-``main`` branch."""
    if shutil.which("dolt") is None:
        pytest.skip("dolt binary unavailable")
    remote = tmp_path / "remote"
    remote.mkdir()
    a, b = _DoltCli(tmp_path, "a"), _DoltCli(tmp_path, "b")
    a.dir.mkdir()
    a.ok("init", "-b", "main")
    _measured(a.rows("select dolt_version() v")[0]["v"])
    a.ok(
        "sql",
        "-q",
        "create table issues (id varchar(32) primary key, title text, description text, "
        "design text, acceptance_criteria text, notes text); "
        "create table scratch (id int primary key)",
    )
    a.ok("sql", stdin=_guard_ddl(("issues",)) + "insert into bh_writer values (1, 'A', 1);\n")
    a.ok("sql", "-q", "call dolt_commit('-Am', 'guard')")
    a.ok("remote", "add", "origin", f"file://{remote}")
    a.ok("push", "origin", "main")
    subprocess.run(
        ["dolt", "clone", f"file://{remote}", str(b.dir)],
        env=b.env,
        check=True,
        capture_output=True,
    )
    for repo, ident in ((a, "A"), (b, "B")):
        repo.ok(
            "sql",
            "-q",
            "create table bh_local_ident "
            "(id int primary key, frame varchar(64), role varchar(16)); "
            f"insert into bh_local_ident values (1, '{ident}', 'replica')",
        )
    # Writer A publishes two guarded writes; stale B diverges on an unguarded table.
    a.ok("sql", "-q", ISSUE_INSERT.format(id="w1"))
    a.ok("sql", "-q", "call dolt_commit('-Am', 'w1')")
    a.ok("sql", "-q", ISSUE_INSERT.format(id="w2"))
    a.ok("sql", "-q", "call dolt_commit('-Am', 'w2')")
    a.ok("push", "origin", "main")
    b.ok("sql", "-q", "insert into scratch values (1); call dolt_commit('-Am', 'b local')")
    assert GUARD_REFUSAL in _cli_refusal(b.run("sql", "-q", ISSUE_INSERT.format(id="b0")))

    b.ok("pull", "origin", "main")
    assert b.count("select count(*) from dolt_log where message like 'Merge%'") >= 1
    assert {r["id"] for r in b.rows("select id from issues")} == {"w1", "w2"}
    marks_after_pull = b.count("select count(*) from bh_write_mark")
    assert marks_after_pull == 2  # exactly A's two, none minted by the merge

    b.ok("checkout", "-b", "frame/b")
    b.ok("sql", "-q", ISSUE_INSERT.format(id="fb1") + "; call dolt_commit('-Am', 'fb1')")
    b.ok("sql", "-q", ISSUE_INSERT.format(id="fb2") + "; call dolt_commit('-Am', 'fb2')")
    fb1 = b.rows("select commit_hash h from dolt_log where message = 'fb1'")[0]["h"]
    b.ok("checkout", "main")
    b.ok("cherry-pick", fb1)
    b.ok("merge", "frame/b", "-m", "merge frame/b")
    w2 = b.rows("select commit_hash h from dolt_log where message = 'w2'")[0]["h"]
    b.ok("revert", w2)
    assert {r["id"] for r in b.rows("select id from issues")} == {"w1", "fb1", "fb2"}
    # No op minted a mark; the revert also took back the mark w2's commit carried.
    assert b.count("select count(*) from bh_write_mark") == marks_after_pull - 1
    # ... yet a direct write is still refused afterwards.
    assert GUARD_REFUSAL in _cli_refusal(b.run("sql", "-q", "delete from issues where id = 'fb1'"))


# --- contracts: epoch-fence engine semantics on one server (bh-uhx2r, folded from E1/E2) --------

FENCE_DB = "fence_epoch"
STALE_FORCE_GLOBALS = (
    "SET GLOBAL dolt_force_transaction_commit = 1",
    "SET GLOBAL dolt_transaction_commit = 1",
)


def _fence_database(port, name=FENCE_DB):
    """A minimal epoch fence on one server: ``bh_write_mark.epoch`` is an FK to the singleton
    ``bh_epoch_live``. Branch ``stale`` holds a mark at epoch 1; ``main`` has since bumped the live
    epoch to 2 and retired the old marks, so merging ``stale`` into ``main`` breaks the FK."""
    root = _connect(port)
    _sql(root, f"CREATE DATABASE {name}")
    _sql(root, f"USE {name}")
    _sql(
        root,
        "CREATE TABLE bh_epoch_live (id INT PRIMARY KEY, epoch BIGINT NOT NULL, UNIQUE (epoch))",
    )
    _sql(
        root,
        "CREATE TABLE bh_write_mark (id VARCHAR(64) PRIMARY KEY, epoch BIGINT NOT NULL, "
        "CONSTRAINT bh_write_mark_epoch FOREIGN KEY (epoch) REFERENCES bh_epoch_live (epoch))",
    )
    _sql(root, "INSERT INTO bh_epoch_live VALUES (1, 1)")
    _sql(root, "INSERT INTO bh_write_mark VALUES ('adopt-1', 1)")
    _sql(root, "CALL DOLT_COMMIT('-Am', 'epoch 1')")
    _sql(root, "CALL DOLT_BRANCH('stale')")
    _sql(root, "CALL DOLT_CHECKOUT('stale')")
    _sql(root, "INSERT INTO bh_write_mark VALUES ('late-write', 1)")
    _sql(root, "CALL DOLT_COMMIT('-Am', 'stale write at epoch 1')")
    _sql(root, "CALL DOLT_CHECKOUT('main')")
    _sql(root, "INSERT INTO bh_epoch_live VALUES (2, 2) ON DUPLICATE KEY UPDATE epoch = 2")
    _sql(root, "DELETE FROM bh_write_mark WHERE epoch < 2")
    _sql(root, "DELETE FROM bh_epoch_live WHERE id = 1")
    _sql(root, "INSERT INTO bh_write_mark VALUES ('adopt-2', 2)")
    _sql(root, "CALL DOLT_COMMIT('-Am', 'adopt epoch 2')")
    return root


def _stale_titles(conn):
    return {row[0] for row in _sql(conn, "SELECT id FROM bh_write_mark")}


def test_forced_globals_do_not_let_commit_land_an_fk_violating_merge(tmp_path):
    """bh-uhx2r E1: a login that can set the force globals server-wide (any login on 2.3.5, a
    ``SUPER`` login on 2.7.7; root here, so the same on both) cannot land a stale-epoch write: a
    new session that merges it still gets its FK violation, and the honest ``DOLT_COMMIT`` refuses
    it."""
    with _isolated_server(tmp_path) as (port, _root):
        root = _connect(port)
        # The allow-conflicts global is session-only (2.3.5 and 2.7.7): no server-wide setting.
        assert "SESSION variable" in _refused(root, "SET GLOBAL dolt_allow_commit_conflicts = 1")
        for case, globals_ in enumerate(((), STALE_FORCE_GLOBALS[:1], STALE_FORCE_GLOBALS)):
            name = f"{FENCE_DB}_{case}"
            setup = _fence_database(port, name)
            head = _sql(setup, "SELECT DOLT_HASHOF('main')")[0][0]
            for statement in globals_:
                _sql(root, statement)
            honest = _connect(port, database=name)  # a NEW session inherits the globals
            seen = _sql(honest, "SELECT @@dolt_force_transaction_commit, @@dolt_transaction_commit")
            assert seen[0] == (int(len(globals_) >= 1), int(len(globals_) == 2))
            if len(globals_) != 1:
                # Autocommit rolls the violating merge back (no force), or the merge itself is
                # refused under dolt_transaction_commit: either way nothing can be committed.
                _refused(honest, "CALL DOLT_MERGE('stale')")
            else:
                _sql(honest, "CALL DOLT_MERGE('stale')")
                violations = _sql(honest, "SELECT COUNT(*) FROM dolt_constraint_violations")[0][0]
                assert violations == 1
                _refused(honest, "CALL DOLT_COMMIT('-Am', 'merge stale')")
            # The row can sit in a working set at most: no commit made it into history.
            assert _sql(setup, "SELECT DOLT_HASHOF('main')")[0][0] == head
            honest.close()
            for statement in (
                "SET GLOBAL dolt_force_transaction_commit = 0",
                "SET GLOBAL dolt_transaction_commit = 0",
            ):
                _sql(root, statement)


def test_database_wide_all_grant_can_restamp_and_commit_a_stale_write(tmp_path):
    """bh-uhx2r E2: with no global at all, ``GRANT ALL`` on the database lets a login merge the
    stale write, re-stamp it at the live epoch, clear the violation and commit with session-level
    SET only. A DML-only login cannot run the merge (``DOLT_MERGE`` / ``DOLT_COMMIT`` need ALL).
    On 2.7.7 the same login is refused the global (1227), so the session-level path is the one
    left; on 2.3.5 it could take either."""
    with _isolated_server(tmp_path) as (port, _root):
        root = _fence_database(port)
        _sql(root, f"CREATE USER dml@'%' IDENTIFIED BY '{PASSWORD}'")
        _sql(root, f"GRANT SELECT, INSERT, UPDATE, DELETE ON {FENCE_DB}.* TO dml@'%'")
        _sql(root, f"CREATE USER allp@'%' IDENTIFIED BY '{PASSWORD}'")
        _sql(root, f"GRANT ALL ON {FENCE_DB}.* TO allp@'%'")

        dml = _connect(port, "dml", PASSWORD, FENCE_DB)
        _refused(dml, "CALL DOLT_MERGE('stale')")
        dml.close()

        attacker = _connect(port, "allp", PASSWORD, FENCE_DB)
        if _semantics(attacker).globals_need_super:
            _refused_for_lack_of_super(attacker, "SET GLOBAL dolt_force_transaction_commit = 1")
        assert _sql(attacker, "SELECT @@GLOBAL.dolt_force_transaction_commit")[0][0] == 0
        _sql(attacker, "SET @@SESSION.dolt_force_transaction_commit = 1")
        _sql(attacker, "CALL DOLT_MERGE('stale')")
        _sql(attacker, "SET @live = (SELECT epoch FROM bh_epoch_live)")
        _sql(attacker, "UPDATE bh_write_mark SET epoch = @live WHERE epoch <> @live")
        _sql(attacker, "DELETE FROM dolt_constraint_violations_bh_write_mark")
        _sql(attacker, "CALL DOLT_COMMIT('-Am', 'routine')")
        assert "late-write" in _stale_titles(attacker)
        assert _sql(attacker, "SELECT COUNT(*) FROM dolt_constraint_violations")[0][0] == 0
        attacker.close()
