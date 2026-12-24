"""``DoltSqlServer`` keeps the port it picked until its server listens (bh-6eihwy), on real Dolt."""

from __future__ import annotations

import errno
import socket
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from beadhive_hq_storage_dolt.contract import DoltSqlServer

pymysql = pytest.importorskip("pymysql")

pytestmark = [pytest.mark.integration, pytest.mark.dolt_server]


@contextmanager
def _intruder_before_dolt(
    monkeypatch: pytest.MonkeyPatch, server: DoltSqlServer, *, reuse: bool
) -> Iterator[list[str]]:
    """Another socket tries to listen on ``server``'s port at the one moment that matters: the
    port is picked and Dolt has not started. A socket that got it keeps it. Yields what happened."""
    outcome: list[str] = []
    start = subprocess.Popen

    with socket.socket() as intruder:
        if reuse:
            intruder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        def take_the_port_then_start(args, **kwargs):
            if "sql-server" in args:
                try:
                    intruder.bind(("127.0.0.1", server.port))
                    intruder.listen()
                    outcome.append("taken")
                except OSError as exc:
                    outcome.append(errno.errorcode[exc.errno])
            return start(args, **kwargs)

        monkeypatch.setattr(subprocess, "Popen", take_the_port_then_start)
        yield outcome


def test_the_picked_port_cannot_be_taken_before_dolt_listens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = DoltSqlServer(tmp_path, pymysql.connect, hold_slot=False)
    failure = None
    with _intruder_before_dolt(monkeypatch, server, reuse=False) as outcome:
        try:
            with server:
                assert server.sql(None, "SELECT 1") == [(1,)]
        except RuntimeError as exc:
            failure = exc

    assert outcome == ["EADDRINUSE"], f"another socket got port {server.port}; then: {failure}"
    assert failure is None


def test_a_server_that_cannot_start_fails_with_dolts_own_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = DoltSqlServer(tmp_path, pymysql.connect, hold_slot=False)
    # The one way still open to the port: be given its number and set SO_REUSEADDR.
    with _intruder_before_dolt(monkeypatch, server, reuse=True) as outcome:
        with pytest.raises(RuntimeError) as failed, server:
            pass

    assert outcome == ["taken"]
    assert f"Port {server.port} already in use." in str(failed.value)
