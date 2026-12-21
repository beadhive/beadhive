"""The held DB-API session for the fence engine (bh-a0ijl6), with a fake PyMySQL connection.

``BH_FENCE_HELD_SESSION`` off: :class:`fd.BdServerEngine` is the batched ``bd sql`` path,
unchanged. On: every SQL method goes over one held session; ``bd dolt commit`` and
``bd dolt push`` stay bd processes. The same paths on a real bd server are in
``tests/test_fence_data_int.py``. Every credential here is a planted dummy.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from beadhive import fence_data as fd
from beadhive import hive_forward, hive_sync_loop

#: Planted dummies, never real credentials.
_DUMMY_PASSWORD = "planted-dummy-pw-7Q2x"
_DUMMY_SECRET = "planted-dummy-literal-9Zk3"
_PROJECT = "proj-0000-dummy"
_DATABASE = "fx"


class FakeError(Exception):
    """A PyMySQL-shaped error: ``args == (code, message)``."""


class InterfaceError(Exception):
    pass


def _refused() -> FakeError:
    """A connect refused as PyMySQL raises it: 2003 keeping the socket error it wraps."""
    exc = FakeError(2003, "Can't connect to MySQL server")
    exc.original_exception = ConnectionRefusedError(111, "Connection refused")
    return exc


class FakeCursor:
    def __init__(self, conn: FakeConn):
        self.conn = conn
        self.description = None
        self._rows: list[tuple] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql: str):
        if self.conn.closed:
            raise InterfaceError(0, "closed")
        self.conn.server.statements.append((self.conn.ident, sql))
        answer = self.conn.server.answer(sql)
        if isinstance(answer, Exception):
            raise answer
        names, rows = answer
        self.description = [(n,) for n in names] if names else None
        self._rows = rows

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    def __init__(self, server: FakeServer, ident: int):
        self.server = server
        self.ident = ident
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def ping(self, reconnect=False):
        if self.closed or self.server.dead.get(self.ident):
            raise FakeError(2006, "MySQL server has gone away")

    def close(self):
        self.closed = True


class FakeServer:
    """One fake Dolt server. ``answers`` maps a statement prefix to ``(names, rows)`` or an
    exception; anything else answers no result set."""

    def __init__(self, *, database: str = _DATABASE, project: str = _PROJECT):
        self.database, self.project = database, project
        self.statements: list[tuple[int, str]] = []
        self.answers: dict[str, object] = {}
        self.connects: list[fd.ServerEndpoint] = []
        self.conns: list[FakeConn] = []
        self.dead: dict[int, bool] = {}
        self.refuse_connect: Exception | None = None

    def connect(self, endpoint: fd.ServerEndpoint, timeout: float) -> FakeConn:
        if self.refuse_connect is not None:
            raise self.refuse_connect
        self.connects.append(endpoint)
        conn = FakeConn(self, len(self.conns) + 1)
        self.conns.append(conn)
        return conn

    def answer(self, sql: str):
        if sql.startswith("SELECT database() AS db"):
            return ["db", "pid"], [(self.database, self.project)]
        for prefix, answer in self.answers.items():
            if sql.startswith(prefix):
                return answer
        return [], []

    def sent(self) -> list[str]:
        return [sql for _, sql in self.statements if not sql.startswith("SELECT database()")]


@pytest.fixture
def hive(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "hive"
    (root / ".beads").mkdir(parents=True)
    (root / ".beads" / "metadata.json").write_text(
        json.dumps({"dolt_mode": "server", "dolt_database": _DATABASE, "project_id": _PROJECT})
    )
    monkeypatch.setattr(hive_forward, "read_marker", lambda _hive: None)
    for name in (
        "BEADS_DOLT_SERVER_HOST",
        "BEADS_DOLT_SERVER_PORT",
        "BEADS_DOLT_SERVER_USER",
        "BEADS_DOLT_SERVER_DATABASE",
        "BEADS_DOLT_SERVER_TLS",
        "BEADS_DOLT_SERVER_SOCKET",
        "BEADS_DOLT_SHARED_SERVER",
        "BEADS_DOLT_CREDENTIAL_COMMAND",
        "BEADS_DOLT_PASSWORD",
        "BEADS_CREDENTIALS_FILE",
        "BEADS_SHARED_SERVER_DIR",
        fd.HELD_SESSION_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    fd.reset_held_sessions()
    yield root
    fd.reset_held_sessions()


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return {"HOME": str(home), "BEADS_DOLT_SERVER_PORT": "33061", **extra}


@pytest.fixture
def server(monkeypatch) -> FakeServer:
    fake = FakeServer()
    real = fd.held_session_for

    def held_session_for(hive_dir, env=None, *, timeout=fd.DEFAULT_TIMEOUT, connect=None):
        return real(hive_dir, env, timeout=timeout, connect=fake.connect)

    monkeypatch.setattr(fd, "held_session_for", held_session_for)
    return fake


@pytest.fixture
def bd_calls(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(cmd, **_):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "[]", "")

    monkeypatch.setattr(fd, "run", fake_run)
    return calls


@pytest.fixture
def logged(monkeypatch) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []

    class Recorder:
        def __getattr__(self, level):
            return lambda event, **kw: events.append((event, kw))

    monkeypatch.setattr(fd.log, "get_logger", lambda *_a, **_k: Recorder())
    return events


# ---- the switch ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "on"),
    [("", False), ("0", False), ("off", False), ("1", True), ("true", True), ("ON", True)],
)
def test_the_switch_reads_the_environment(value, on):
    assert fd.held_session_enabled({fd.HELD_SESSION_ENV: value}) is on
    assert fd.held_session_enabled({}) is False


def test_switch_off_is_the_batched_bd_path_and_never_resolves_a_session(
    hive, tmp_path, bd_calls, monkeypatch
):
    def refuse(*_a, **_k):
        raise AssertionError("the held session was consulted with the switch off")

    monkeypatch.setattr(fd, "held_session_for", refuse)
    monkeypatch.setattr(fd, "server_endpoint", refuse)
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    engine.query("SELECT 1")
    engine.execute(["INSERT INTO t VALUES (1)", "INSERT INTO t VALUES (2)"])
    engine.execute_session(["SET @a = 1", "SELECT @a"])
    engine.fetch()
    engine.push_branch("frame/x")
    assert engine.held_session() is None
    assert [c[3:] for c in bd_calls] == [
        ["sql", "--json", "SELECT 1"],
        ["sql", "INSERT INTO t VALUES (1); INSERT INTO t VALUES (2)"],
        ["sql", "SET @a = 1; SELECT @a"],
        ["sql", "CALL DOLT_FETCH('origin')"],
        ["sql", "CALL DOLT_PUSH('origin', 'main:frame/x')"],
    ]
    assert fd.held_query(hive, "SELECT 1") is None


# ---- switch on: every listed method over the held session -------------------------------------


def test_switch_on_routes_every_sql_method_through_one_held_session(
    hive, tmp_path, bd_calls, server, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    monkeypatch.setattr(hive_forward, "quiesce_before_reset", lambda *_a, **_k: [])
    server.answers["SELECT is_merging"] = (["is_merging"], [(1,)])
    server.answers["SELECT table_name FROM dolt_status"] = (["table_name"], [("issues",)])
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))

    assert engine.query("SELECT table_name FROM dolt_status") == [{"table_name": "issues"}]
    engine.execute(["INSERT INTO t VALUES (1)", "INSERT INTO t VALUES (2)"])
    engine.fetch()
    engine.reset_hard("origin/main")
    engine.push_branch("frame/x")
    engine.execute_session(["SET @a = 1", "UPDATE t SET v = @a"])
    assert engine.commit("bh: marks") is True
    assert engine.push() is True

    assert server.sent() == [
        "SELECT table_name FROM dolt_status",
        "INSERT INTO t VALUES (1)",
        "INSERT INTO t VALUES (2)",
        "CALL DOLT_FETCH('origin')",
        "SELECT is_merging FROM dolt_merge_status",
        "CALL DOLT_MERGE('--abort')",
        "CALL DOLT_RESET('--hard', 'origin/main')",
        "CALL DOLT_PUSH('origin', 'main:frame/x')",
        "SET @a = 1",
        "UPDATE t SET v = @a",
        "SELECT table_name FROM dolt_status",
    ]
    # commit and push stay bd processes; no `bd sql` at all
    assert [c[3:5] for c in bd_calls] == [["dolt", "commit"], ["dolt", "push"]]
    # one held connection; the session batch had its own, closed afterwards
    held = [conn for conn in server.conns if not conn.closed]
    assert len(server.conns) == 2 and len(held) == 1
    session_conn = server.conns[1]
    assert {sql for ident, sql in server.statements if ident == session_conn.ident} >= {
        "SET @a = 1",
        "UPDATE t SET v = @a",
    }
    endpoint = server.connects[0]
    assert (endpoint.host, endpoint.port, endpoint.user, endpoint.database) == (
        "127.0.0.1",
        33061,
        "root",
        _DATABASE,
    )


def test_engines_for_one_database_share_the_held_connection(hive, tmp_path, server, monkeypatch):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    first = fd.BdServerEngine(hive, env=_env(tmp_path))
    second = fd.BdServerEngine(hive, env=_env(tmp_path))
    first.query("SELECT 1")
    second.query("SELECT 2")
    assert first.held_session() is second.held_session()
    assert len(server.conns) == 1


def test_a_held_batch_stops_at_the_first_failure_and_names_it_by_verb(
    hive, tmp_path, server, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    server.answers["INSERT INTO nope"] = FakeError(1146, "table not found: nope")
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    with pytest.raises(
        fd.SqlFailed,
        match=r"statement 2 of 3 \('INSERT INTO nope'; the later ones were not run\): "
        r"Error 1146: table not found: nope",
    ) as failed:
        engine.execute(
            ["INSERT INTO t VALUES (1)", "INSERT INTO nope VALUES (1)", "INSERT INTO t VALUES (3)"]
        )
    assert "INSERT INTO t VALUES (3)" not in server.sent()
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    assert fd._missing_table(failed.value, "nope")  # callers' table-not-found check still holds
    with pytest.raises(fd.SqlFailed, match=r"^.*: statement 'INSERT INTO nope': Error 1146"):
        engine.execute(["INSERT INTO nope VALUES (1)"])


def test_fetch_and_push_branch_failures_are_data_unreachable(hive, tmp_path, server, monkeypatch):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    server.answers["CALL DOLT_FETCH"] = FakeError(1105, "could not reach the remote")
    server.answers["CALL DOLT_PUSH"] = FakeError(1105, "remote rejected")
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    with pytest.raises(fd.DataUnreachable, match="fetch origin via .*could not reach"):
        engine.fetch()
    with pytest.raises(fd.DataUnreachable, match="push main:frame/x via .*remote rejected"):
        engine.push_branch("frame/x")


def test_a_session_batch_never_leaks_its_session_state_into_the_held_connection(
    hive, tmp_path, server, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    server.answers["CALL DOLT_MERGE"] = FakeError(1105, "merge failed")
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    engine.query("SELECT 1")
    with pytest.raises(fd.SqlFailed, match=r"statement 2 of 3 \('CALL DOLT_MERGE'"):
        engine.execute_session(
            ["SET @@autocommit = 0", "CALL DOLT_MERGE('--no-ff', 'r')", "CALL DOLT_COMMIT('-Am')"]
        )
    held, isolated = server.conns
    assert isolated.closed and not held.closed
    assert all(ident == isolated.ident for ident, sql in server.statements if sql.startswith("SET"))
    assert "CALL DOLT_COMMIT('-Am')" not in server.sent()


def test_a_dropped_connection_is_reopened_and_never_re_runs_a_statement(
    hive, tmp_path, server, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    engine.query("SELECT 1")
    server.answers["INSERT INTO t"] = FakeError(2013, "Lost connection to MySQL server")
    with pytest.raises(fd.SqlFailed, match="Error 2013"):
        engine.execute(["INSERT INTO t VALUES (1)"])
    assert server.sent().count("INSERT INTO t VALUES (1)") == 1
    assert server.conns[0].closed  # a lost connection is dropped
    del server.answers["INSERT INTO t"]
    engine.query("SELECT 2")
    assert len(server.conns) == 2 and not server.conns[1].closed
    server.dead[2] = True  # gone between calls: the ping finds it, a new one is verified
    engine.query("SELECT 3")
    assert len(server.conns) == 3


def test_a_server_gone_before_anything_is_sent_hands_the_call_to_bd(
    hive, tmp_path, bd_calls, server, monkeypatch
):
    """bd may start the server itself, so a call whose held connect fails (nothing sent) goes
    through ``bd sql``; a statement the server already saw never does."""
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    engine.query("SELECT 1")
    server.dead[1] = True
    server.refuse_connect = _refused()
    engine.query("SELECT 2")
    engine.execute(["INSERT INTO t VALUES (1)"])
    engine.execute_session(["SET @a = 1", "SELECT @a"])
    assert [c[3:] for c in bd_calls] == [
        ["sql", "--json", "SELECT 2"],
        ["sql", "INSERT INTO t VALUES (1)"],
        ["sql", "SET @a = 1; SELECT @a"],
    ]
    server.refuse_connect = None
    engine.query("SELECT 3")
    assert len(bd_calls) == 3 and server.sent()[-1] == "SELECT 3"


# ---- when the held session does not apply ----------------------------------------------------


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({"BEADS_DOLT_SERVER_SOCKET": "/run/dolt.sock"}, "a unix socket"),
        ({"BEADS_DOLT_CREDENTIAL_COMMAND": "token-cmd"}, "a bd credential command"),
    ],
)
def test_an_endpoint_the_session_does_not_mirror_keeps_bd(hive, tmp_path, env, reason):
    assert fd.server_endpoint(hive, _env(tmp_path, **env)) == reason


@pytest.mark.parametrize(
    ("value", "on"),
    [
        *[(v, True) for v in ("1", "t", "T", "TRUE", "true", "True", True)],
        *[(v, False) for v in ("0", "f", "false", "yes", "on", "tRUE", " true", "", False)],
    ],
)
def test_tls_and_shared_flags_parse_as_bds_go_parsebool(value, on):
    assert fd._truthy(value) is on


def test_tls_connects_verified_like_bds_tls_true(hive, tmp_path, monkeypatch):
    import ssl

    import pymysql

    ca = tmp_path / "planted-ca.pem"
    env = _env(tmp_path, BEADS_DOLT_SERVER_TLS="1", SSL_CERT_FILE=str(ca))
    endpoint = fd.server_endpoint(hive, env)
    assert endpoint.tls and endpoint.ca_file == str(ca)
    assert fd.server_endpoint(hive, _env(tmp_path)).tls is False
    seen = {}
    monkeypatch.setattr(pymysql, "connect", lambda **kw: seen.update(kw) or object())
    monkeypatch.setattr(
        ssl, "create_default_context", lambda **kw: seen.setdefault("trust", kw) and "ctx"
    )
    fd.HeldSession(endpoint)._open()
    assert seen["ssl"] == "ctx" and seen["trust"] == {"cafile": str(ca), "capath": None}
    seen.clear()
    fd.HeldSession(fd.server_endpoint(hive, _env(tmp_path)))._open()
    assert seen["ssl"] is None and seen["autocommit"] is True


def test_a_forwarded_checkout_keeps_bd(hive, tmp_path, monkeypatch):
    monkeypatch.setattr(hive_forward, "read_marker", lambda _hive: object())
    assert fd.server_endpoint(hive, _env(tmp_path)) == "a forwarded checkout"


def test_bd_yaml_host_or_port_and_a_credentials_file_keep_bd(hive, tmp_path):
    env = _env(tmp_path)
    creds = Path(env["HOME"]) / ".config" / "beads" / "credentials"
    creds.parent.mkdir(parents=True)
    creds.write_text("[127.0.0.1:33061]\npassword = planted\n")
    assert fd.server_endpoint(hive, env) == "a bd credentials file"
    env["BEADS_DOLT_PASSWORD"] = _DUMMY_PASSWORD
    assert isinstance(fd.server_endpoint(hive, env), fd.ServerEndpoint)
    (hive / ".beads" / "config.yaml").write_text("dolt:\n  port: 4000\n")
    assert fd.server_endpoint(hive, env) == "a dolt.host or dolt.port in bd's config.yaml"


def test_no_project_id_keeps_bd(hive, tmp_path):
    (hive / ".beads" / "metadata.json").write_text(json.dumps({"dolt_mode": "server"}))
    assert "no project_id" in fd.server_endpoint(hive, _env(tmp_path))


def test_the_port_follows_bds_own_order(hive, tmp_path):
    env = _env(tmp_path)
    del env["BEADS_DOLT_SERVER_PORT"]
    assert "no server port" in fd.server_endpoint(hive, env)
    (hive / ".beads" / "dolt-server.port").write_text("41000\n")
    assert fd.server_endpoint(hive, env).port == 41000
    shared = tmp_path / "shared"
    shared.mkdir()
    env.update({"BEADS_DOLT_SHARED_SERVER": "1", "BEADS_SHARED_SERVER_DIR": str(shared)})
    assert fd.server_endpoint(hive, env).port == 3308  # shared mode: the shared server's port
    (shared / "dolt-server.port").write_text("42000")
    assert fd.server_endpoint(hive, env).port == 42000
    del env["BEADS_DOLT_SHARED_SERVER"]
    (hive / ".beads" / "config.yaml").write_text("dolt:\n    shared-server: true\n")
    assert fd.server_endpoint(hive, env).port == 42000
    env.update(
        {
            "BEADS_DOLT_SERVER_PORT": "43000",
            "BEADS_DOLT_SERVER_HOST": "10.0.0.9",
            "BEADS_DOLT_SERVER_USER": "bdlogin",
            "BEADS_DOLT_SERVER_DATABASE": "other",
        }
    )
    got = fd.server_endpoint(hive, env)
    assert (got.host, got.port, got.user, got.database) == ("10.0.0.9", 43000, "bdlogin", "other")


def test_another_database_answering_keeps_bd_and_is_checked_once(
    hive, tmp_path, bd_calls, server, logged, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    server.project = "some-other-project"
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    engine.query("SELECT 1")
    fd.BdServerEngine(hive, env=_env(tmp_path)).query("SELECT 2")
    assert [c[3:] for c in bd_calls] == [
        ["sql", "--json", "SELECT 1"],
        ["sql", "--json", "SELECT 2"],
    ]
    assert len(server.connects) == 1  # refused once, then remembered
    assert [e for e, _ in logged] == ["fence_held_session_off"]
    assert "not the one bd's metadata names" in logged[0][1]["reason"]


def test_a_refused_connect_keeps_bd_without_remembering(
    hive, tmp_path, bd_calls, server, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    server.refuse_connect = _refused()
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    engine.query("SELECT 1")
    assert [c[3] for c in bd_calls] == ["sql"]
    server.refuse_connect = None
    fd.BdServerEngine(hive, env=_env(tmp_path)).query("SELECT 2")
    assert len(bd_calls) == 1 and len(server.conns) == 1  # the server came up: held again


class _Clock:
    def __init__(self):
        self.at = 100.0

    def __call__(self) -> float:
        return self.at


@pytest.mark.parametrize("code", [1045, 1049, 2003])
def test_a_connect_failing_other_than_refused_backs_off_before_retrying(
    hive, tmp_path, bd_calls, server, monkeypatch, code
):
    """A wrong login, an unknown database or a connect timeout is not retried on every engine
    call: the held session stays off for :data:`fd._HELD_BACKOFF` seconds, then tries again."""
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    clock = _Clock()
    monkeypatch.setattr(fd, "_monotonic", clock)
    server.refuse_connect = FakeError(code, "planted failure")
    for n in range(3):
        fd.BdServerEngine(hive, env=_env(tmp_path)).query(f"SELECT {n}")
    assert len(bd_calls) == 3  # every call through bd
    clock.at += fd._HELD_BACKOFF - 1
    server.refuse_connect = None  # reachable again, but the backoff still holds
    fd.BdServerEngine(hive, env=_env(tmp_path)).query("SELECT 3")
    assert len(bd_calls) == 4 and not server.connects  # no connect attempt within the backoff
    clock.at += 2
    fd.BdServerEngine(hive, env=_env(tmp_path)).query("SELECT 4")
    assert len(bd_calls) == 4 and server.sent()[-1] == "SELECT 4"  # past it: held again


def test_a_reconnect_failing_other_than_refused_backs_off_too(
    hive, tmp_path, bd_calls, server, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    clock = _Clock()
    monkeypatch.setattr(fd, "_monotonic", clock)
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    engine.query("SELECT 1")
    server.dead[1] = True
    server.refuse_connect = FakeError(1045, "planted failure")
    engine.query("SELECT 2")
    server.refuse_connect = None  # back, but the backoff still holds
    engine.query("SELECT 3")
    engine.execute_session(["SET @a = 1", "SELECT @a"])
    assert [c[3:] for c in bd_calls] == [
        ["sql", "--json", "SELECT 2"],
        ["sql", "--json", "SELECT 3"],
        ["sql", "SET @a = 1; SELECT @a"],
    ]
    clock.at += fd._HELD_BACKOFF
    engine.query("SELECT 4")
    assert len(bd_calls) == 3 and server.sent()[-1] == "SELECT 4"


def test_first_use_connects_outside_the_global_lock_and_keeps_one_session(
    hive, tmp_path, server, monkeypatch
):
    """No connect runs under ``_held_lock`` (one hung server never stalls another hive's first
    use). Two first uses racing for one database end with one session; the loser's connection
    is closed."""
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    real_connect = server.connect
    nested = []

    def connect(endpoint, timeout):
        assert not fd._held_lock.locked(), "a connect ran under the global held-session lock"
        conn = real_connect(endpoint, timeout)
        if not nested:  # another first use for the same database lands meanwhile
            nested.append(None)
            nested[0] = fd.held_session_for(hive, _env(tmp_path))
        return conn

    monkeypatch.setattr(server, "connect", connect)
    session = fd.held_session_for(hive, _env(tmp_path))
    assert session is nested[0] and session._conn is server.conns[1]
    assert server.conns[0].closed and not server.conns[1].closed
    assert fd.held_session_for(hive, _env(tmp_path)) is session
    assert len(server.conns) == 2


# ---- secrets ---------------------------------------------------------------------------------


def test_no_credential_value_reaches_an_error_a_log_or_a_repr(
    hive, tmp_path, bd_calls, server, logged, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    env = _env(tmp_path, BEADS_DOLT_PASSWORD=_DUMMY_PASSWORD)
    statement = f"CREATE USER 'probe'@'%' IDENTIFIED BY '{_DUMMY_SECRET}'"
    server.answers["CREATE USER"] = FakeError(
        1064, f"syntax error at position 40 near 'IDENTIFIED BY '{_DUMMY_SECRET}''"
    )
    server.answers["ALTER USER"] = FakeError(
        1396, f"Operation ALTER USER failed: '{_DUMMY_SECRET}'"
    )
    engine = fd.BdServerEngine(hive, env=env)
    texts = []
    for batch in ([statement], ["SELECT 1", f"ALTER USER 'probe' IDENTIFIED BY '{_DUMMY_SECRET}'"]):
        with pytest.raises(fd.SqlFailed) as failed:
            engine.execute(batch)
        assert failed.value.__cause__ is None and failed.value.__suppress_context__
        texts.append(str(failed.value))
    session = engine.held_session()
    texts += [repr(session), repr(session.endpoint), str(session.endpoint)]
    # a refused connect, as the driver words it, is logged by class and code only
    fd.reset_held_sessions()
    server.refuse_connect = FakeError(
        1045, f"Access denied for user 'root' (using password: {_DUMMY_PASSWORD})"
    )
    fd.BdServerEngine(hive, env=env).query("SELECT 1")
    texts += [json.dumps(kw) for _, kw in logged]
    assert logged and logged[-1][1]["reason"] == "connect failed (FakeError 1045)"
    for text in texts:
        assert _DUMMY_PASSWORD not in text and _DUMMY_SECRET not in text, text
    assert "statement 'CREATE USER'" in texts[0] and "withheld" in texts[0]


# ---- values ----------------------------------------------------------------------------------


def test_values_come_back_as_bd_sql_json_renders_them(hive, tmp_path, server, monkeypatch):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    server.answers["SELECT * FROM v"] = (
        ["i", "f", "s", "b", "d", "ts", "day", "t", "n"],
        [
            (
                7,
                1.5,
                "x",
                b"bytes",
                Decimal("2.50"),
                dt.datetime(2026, 12, 10, 9, 8, 7, 500000),
                dt.date(2026, 12, 10),
                dt.timedelta(hours=26, minutes=3, seconds=4),
                None,
            )
        ],
    )
    rows = fd.BdServerEngine(hive, env=_env(tmp_path)).query("SELECT * FROM v")
    assert rows == [
        {
            "i": 7,
            "f": 1.5,
            "s": "x",
            "b": "bytes",
            "d": "2.50",
            "ts": "2026-12-10T09:08:07.5Z",
            "day": "2026-12-10T00:00:00Z",
            "t": "26:03:04",
            "n": None,
        }
    ]


def test_a_non_read_query_returns_no_rows_as_bd_sql_does(hive, tmp_path, server, monkeypatch):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    server.answers["CALL DOLT_HASHOF"] = (["h"], [("abc",)])
    engine = fd.BdServerEngine(hive, env=_env(tmp_path))
    assert engine.query("CALL DOLT_HASHOF('HEAD')") == []
    server.answers["  with x"] = (["h"], [("abc",)])
    assert engine.query("  with x AS (SELECT 1) SELECT 1") == [{"h": "abc"}]


# ---- the host daemon's hive.sync read --------------------------------------------------------


class _NoBd:
    def invoke(self, *_a, **_k):
        raise AssertionError("hive.sync read a bd sql while the held session applies")


def test_daemon_hive_sync_read_reuses_the_held_session(hive, tmp_path, server, monkeypatch):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    for key, value in _env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(hive_sync_loop, "_engine", lambda: _NoBd())
    server.answers["SELECT (SELECT COUNT(*) FROM dolt_log('remotes/origin"] = (
        ["ahead", "dirty"],
        [(2, 1)],
    )
    sync_hive = hive_sync_loop.SyncHive("fx", hive, None)
    route = hive_sync_loop.Route(hive_sync_loop.MAIN, hive_sync_loop.MAIN)
    assert hive_sync_loop.live_pending(sync_hive, route) == 3
    assert hive_sync_loop.live_pending(sync_hive, route) == 3  # the next tick
    fd.engine_for(hive).query("SELECT 1")  # a fence engine in the same process
    assert len(server.conns) == 1


def test_daemon_hive_sync_read_keeps_bd_with_the_switch_off(hive, tmp_path, monkeypatch):
    calls = []

    class Bd:
        def invoke(self, args, **_k):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, json.dumps([{"ahead": 1, "dirty": 0}]), "")

    monkeypatch.setattr(hive_sync_loop, "_engine", lambda: Bd())
    sync_hive = hive_sync_loop.SyncHive("fx", hive, None)
    route = hive_sync_loop.Route(hive_sync_loop.MAIN, hive_sync_loop.MAIN)
    assert hive_sync_loop.live_pending(sync_hive, route) == 1
    assert calls and calls[0][:2] == ["sql", "--json"]


def test_daemon_hive_sync_read_skips_a_remote_whose_held_read_fails(
    hive, tmp_path, server, monkeypatch
):
    monkeypatch.setenv(fd.HELD_SESSION_ENV, "1")
    for key, value in _env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(hive_sync_loop, "_engine", lambda: _NoBd())
    server.answers["SELECT (SELECT COUNT(*)"] = FakeError(1105, "branch not found: remotes/origin")
    sync_hive = hive_sync_loop.SyncHive("fx", hive, None)
    route = hive_sync_loop.Route(hive_sync_loop.MAIN, hive_sync_loop.MAIN)
    assert hive_sync_loop.live_pending(sync_hive, route) is None
