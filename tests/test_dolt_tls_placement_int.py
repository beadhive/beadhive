"""Where Dolt accepts ``REQUIRE SSL``, and what a TLS listener enforces (bh-6q7g3).

bh creates every TLS-only SQL account with ``CREATE USER … IDENTIFIED … REQUIRE SSL``
(``beadhive_hq_storage_dolt._capabilities``, ``_incarnation``, ``_release_catalog``,
``beadhive.hive_forward``) and, because Dolt cannot add the requirement to an existing account,
recreates an account that lacks it (``replace=True``, "cannot add in place"). Its provisioning
check (``hq_sql_session_provision.check_provisioning``) demands ``REQUIRE SSL`` on every account
unless ``@@require_secure_transport`` reads on. Those choices rest on the engine facts below,
measured on Dolt 2.3.5 and 2.7.7 (identical on both), against one owned TLS ``dolt sql-server``
under ``tmp_path`` (never a live HQ or hive):

* ``REQUIRE SSL`` is accepted after the ``IDENTIFIED`` clause (password or native hash), and
  such an account refuses a plaintext login and accepts a TLS one;
* ``ALTER USER … REQUIRE SSL`` and ``GRANT … REQUIRE SSL`` are syntax errors and leave the
  account without the requirement (hence recreate, not alter);
* changing the password with ``ALTER USER … IDENTIFIED WITH mysql_native_password AS …`` keeps
  the requirement (``set_password`` does not silently drop TLS);
* a listener with ``require_secure_transport: true`` refuses plaintext for every account, root
  included, yet ``@@require_secure_transport`` still reads ``0`` there, so bh's check cannot see
  it and keeps demanding ``REQUIRE SSL`` per account (fail-closed).

Versions: a Dolt not in :data:`MEASURED_TLS_PLACEMENT` fails (the version check never skips):
run this file on it, read every failure, then add it. A host without ``dolt`` or ``openssl``
does skip. Every case is checked and every mismatch listed.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import ssl
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pymysql
import pytest

from harness.world import dolt_server_slot, free_port

pytestmark = [pytest.mark.integration, pytest.mark.dolt_server]

PASSWORD = "fixture-only"
NATIVE_HASH = "*" + hashlib.sha1(hashlib.sha1(PASSWORD.encode()).digest()).hexdigest().upper()
SYNTAX = "syntax error"


@dataclass(frozen=True)
class Placement:
    """Statements run in order; each outcome is ``"ok"`` or the start of the error text."""

    label: str
    account: str
    statements: tuple[str, ...]
    outcomes: tuple[str, ...]
    #: ``mysql.user.ssl_type`` afterwards: ``ANY`` is ``REQUIRE SSL``, ``""`` none, ``None`` no row.
    ssl_type: str | None


BY = f"IDENTIFIED BY '{PASSWORD}'"
HASHED = f"IDENTIFIED WITH mysql_native_password AS '{NATIVE_HASH}'"


def _user(name: str) -> str:
    return f"'{name}'@'%'"


PLACEMENTS: tuple[Placement, ...] = (
    Placement(
        "create, password, require ssl",
        "p_create",
        (f"CREATE USER {_user('p_create')} {BY} REQUIRE SSL",),
        ("ok",),
        "ANY",
    ),
    Placement(
        "create, native hash, require ssl",
        "p_native",
        (f"CREATE USER {_user('p_native')} {HASHED} REQUIRE SSL",),
        ("ok",),
        "ANY",
    ),
    Placement(
        "create, require ssl before identified",
        "p_order",
        (f"CREATE USER {_user('p_order')} REQUIRE SSL {BY}",),
        (SYNTAX,),
        None,
    ),
    Placement(
        "alter user adds require ssl",
        "p_alter",
        (f"CREATE USER {_user('p_alter')} {BY}", f"ALTER USER {_user('p_alter')} REQUIRE SSL"),
        ("ok", SYNTAX),
        "",
    ),
    Placement(
        "grant adds require ssl",
        "p_grant",
        (
            f"CREATE USER {_user('p_grant')} {BY}",
            f"GRANT SELECT ON *.* TO {_user('p_grant')} REQUIRE SSL",
        ),
        ("ok", SYNTAX),
        "",
    ),
    Placement(
        "drop and recreate with require ssl",
        "p_replace",
        (
            f"CREATE USER {_user('p_replace')} {BY}",
            f"DROP USER {_user('p_replace')}",
            f"CREATE USER {_user('p_replace')} {BY} REQUIRE SSL",
        ),
        ("ok", "ok", "ok"),
        "ANY",
    ),
    Placement(
        "password change by native hash keeps require ssl",
        "p_repass",
        (
            f"CREATE USER {_user('p_repass')} IDENTIFIED BY 'before-change' REQUIRE SSL",
            f"ALTER USER {_user('p_repass')} {HASHED}",
        ),
        ("ok", "ok"),
        "ANY",
    ),
)

#: MySQL error codes a refused login gets, as measured on both versions. A refusal for any other
#: reason (2003: nothing listening, a TLS handshake error) is not the engine enforcing TLS.
ACCESS_DENIED = 1045  # a REQUIRE SSL account logging in without TLS
INSECURE_TRANSPORT = 1105  # any login in plaintext to a require_secure_transport listener

#: Accounts whose login is then tried in plaintext and over TLS: ``"ok"`` or the refusal code.
LOGINS = {
    "p_create": (ACCESS_DENIED, "ok"),
    "p_native": (ACCESS_DENIED, "ok"),
    "p_alter": ("ok", "ok"),
    "p_replace": (ACCESS_DENIED, "ok"),
    "p_repass": (ACCESS_DENIED, "ok"),
}

#: Dolt versions this file was run on. Both measured identically (bh-6q7g3, 2026-11-29).
MEASURED_TLS_PLACEMENT = frozenset({"2.3.5", "2.7.7"})


def _openssl(directory: Path, *args: str) -> None:
    subprocess.run(
        ["openssl", *args], cwd=directory, check=True, timeout=20,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip


def _certs(directory: Path) -> None:
    _openssl(
        directory, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key",
        "-out", "ca.crt", "-days", "2", "-subj", "/CN=fixture-ca",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
    )  # fmt: skip
    _openssl(
        directory, "req", "-newkey", "rsa:2048", "-nodes", "-keyout", "server.key",
        "-out", "server.csr", "-subj", "/CN=localhost",
    )  # fmt: skip
    (directory / "server.ext").write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n"
    )
    _openssl(
        directory, "x509", "-req", "-in", "server.csr", "-CA", "ca.crt", "-CAkey", "ca.key",
        "-CAcreateserial", "-out", "server.crt", "-days", "2", "-extfile", "server.ext",
    )  # fmt: skip


@contextmanager
def _server(tmp_path: Path, *, require_tls: bool):
    """One owned TLS-capable sql-server whose global config lives under *tmp_path* only."""
    dolt = shutil.which("dolt")
    if dolt is None or shutil.which("openssl") is None:
        pytest.skip("dolt or openssl unavailable")
    _certs(tmp_path)
    root, home, data = tmp_path / "dolt-root", tmp_path / "home", tmp_path / "data"
    (root / ".dolt").mkdir(parents=True)
    home.mkdir()
    data.mkdir()
    (root / ".dolt" / "config_global.json").write_text(
        json.dumps({"user.name": "fixture", "user.email": "fixture@fixture.invalid",
                    "versioncheck.disabled": "true", "metrics.disabled": "true"})
    )  # fmt: skip
    port = free_port()
    (tmp_path / "server.yaml").write_text(
        f"data_dir: {data}\nlistener:\n  host: 127.0.0.1\n  port: {port}\n"
        f"  tls_key: {tmp_path / 'server.key'}\n  tls_cert: {tmp_path / 'server.crt'}\n"
        f"  require_secure_transport: {'true' if require_tls else 'false'}\n"
    )
    env = {**os.environ, "DOLT_ROOT_PATH": str(root), "HOME": str(home)}
    with dolt_server_slot(test_id="dolt-tls-placement"):
        with (tmp_path / "server.log").open("w") as log:
            server = subprocess.Popen(
                [dolt, "sql-server", "--config", str(tmp_path / "server.yaml")],
                cwd=tmp_path, env=env, stdout=log, stderr=subprocess.STDOUT,
            )  # fmt: skip
        try:
            end = time.monotonic() + 30
            while True:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    if server.poll() is not None or time.monotonic() >= end:
                        raise AssertionError("owned Dolt server failed to start") from None
                    time.sleep(0.1)
            yield port
        finally:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=15)


def _connect(port: int, tmp_path: Path, *, user="root", password="", tls: bool):
    context = ssl.create_default_context(cafile=str(tmp_path / "ca.crt")) if tls else None
    return pymysql.connect(
        host="127.0.0.1", port=port, user=user, password=password, ssl=context,
        autocommit=True, connect_timeout=5, read_timeout=15, write_timeout=15,
    )  # fmt: skip


def _login(port: int, tmp_path: Path, *, user: str, password: str, tls: bool) -> str | int:
    """``"ok"`` for a working session, else the MySQL error code of the refusal."""
    try:
        connection = _connect(port, tmp_path, user=user, password=password, tls=tls)
    except pymysql.err.MySQLError as exc:
        return exc.args[0] if exc.args and isinstance(exc.args[0], int) else repr(exc)
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    connection.close()
    return "ok"


def _reachable(port: int) -> bool:
    """Control: the endpoint the plaintext logins are sent to accepts TCP connections."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


def _require_measured(connection) -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT dolt_version()")
        (version,) = cursor.fetchone()
    if version not in MEASURED_TLS_PLACEMENT:
        pytest.fail(
            f"Dolt {version!r} is not a version these TLS facts were measured on "
            f"({', '.join(sorted(MEASURED_TLS_PLACEMENT))}). Run this file on it, read every "
            "failure and add it to MEASURED_TLS_PLACEMENT; never assume a neighbour's behaviour.",
            pytrace=False,
        )
    return version


def _outcome(cursor, statement: str) -> str:
    try:
        cursor.execute(statement)
    except pymysql.err.MySQLError as exc:
        return str(exc.args[-1])
    return "ok"


def test_require_ssl_is_accepted_only_after_identified_and_is_enforced_on_login(tmp_path):
    with _server(tmp_path, require_tls=False) as port:
        root = _connect(port, tmp_path, tls=True)
        version = _require_measured(root)
        mismatches = []
        with root.cursor() as cursor:
            for case in PLACEMENTS:
                got = tuple(_outcome(cursor, statement) for statement in case.statements)
                if any(not g.startswith(e) for g, e in zip(got, case.outcomes, strict=True)):
                    mismatches.append(f"{case.label}: statements {got}, expected {case.outcomes}")
                cursor.execute("SELECT ssl_type FROM mysql.user WHERE user = %s", (case.account,))
                row = cursor.fetchone()
                seen = None if row is None else (row[0] or "")
                if seen != case.ssl_type:
                    mismatches.append(
                        f"{case.label}: ssl_type {seen!r}, expected {case.ssl_type!r}"
                    )
        root.close()
        if not _reachable(port):
            mismatches.append(f"control: port {port} is not reachable")
        for account, expected in LOGINS.items():
            seen = tuple(
                _login(port, tmp_path, user=account, password=PASSWORD, tls=mode)
                for mode in (False, True)
            )
            if seen != expected:
                mismatches.append(f"{account}: login (plaintext, TLS) {seen}, expected {expected}")
        assert not mismatches, f"Dolt {version}:\n" + "\n".join(mismatches)


def test_a_tls_only_listener_refuses_plaintext_for_everyone_but_does_not_report_it(tmp_path):
    with _server(tmp_path, require_tls=True) as port:
        root = _connect(port, tmp_path, tls=True)
        version = _require_measured(root)
        with root.cursor() as cursor:
            cursor.execute("SELECT @@require_secure_transport")
            (reported,) = cursor.fetchone()
            cursor.execute(f"CREATE USER 'plain_ok'@'%' IDENTIFIED BY '{PASSWORD}'")
        root.close()
        seen = {
            "control: endpoint reachable": _reachable(port),
            "root plaintext": _login(port, tmp_path, user="root", password="", tls=False),
            "root TLS": _login(port, tmp_path, user="root", password="", tls=True),
            "no-REQUIRE-SSL account plaintext": _login(
                port, tmp_path, user="plain_ok", password=PASSWORD, tls=False
            ),
            "no-REQUIRE-SSL account TLS": _login(
                port, tmp_path, user="plain_ok", password=PASSWORD, tls=True
            ),
            "@@require_secure_transport": reported,
        }
        expected = {
            "control: endpoint reachable": True,
            "root plaintext": INSECURE_TRANSPORT,
            "root TLS": "ok",
            "no-REQUIRE-SSL account plaintext": INSECURE_TRANSPORT,
            "no-REQUIRE-SSL account TLS": "ok",
            "@@require_secure_transport": 0,
        }
        assert seen == expected, f"Dolt {version}: {seen}"
