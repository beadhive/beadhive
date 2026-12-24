"""The reservation of a test server's port (bh-6eihwy); no Dolt needed."""

from __future__ import annotations

import errno
import itertools
import socket
from pathlib import Path

import pytest

from beadhive_hq_storage_dolt import server_ports


def _listen(port: int, *, reuse: bool) -> None:
    with socket.socket() as server:
        if reuse:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", port))
        server.listen()


def test_a_reserved_port_is_refused_to_others_and_open_to_a_go_style_listener() -> None:
    with server_ports.reserve_server_port() as hold:
        port = hold.getsockname()[1]
        with pytest.raises(OSError) as refused:
            _listen(port, reuse=False)
        assert refused.value.errno == errno.EADDRINUSE
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", port))
        _listen(port, reuse=True)  # what Dolt does


def test_a_reserved_port_is_not_reserved_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    with server_ports.reserve_server_port() as first:
        port = first.getsockname()[1]
        again = itertools.count(server_ports.SERVER_PORTS.index(port))
        monkeypatch.setattr(server_ports, "_attempts", again)
        with server_ports.reserve_server_port() as second:
            assert second.getsockname()[1] != port


def test_the_kernel_never_hands_out_a_server_port() -> None:
    setting = Path("/proc/sys/net/ipv4/ip_local_port_range")
    if not setting.exists():
        pytest.skip("reads Linux's ephemeral range")
    low, high = map(int, setting.read_text().split())
    ports = server_ports.SERVER_PORTS
    assert high < ports.start or low >= ports.stop, f"ephemeral ports {low}-{high} overlap {ports}"
