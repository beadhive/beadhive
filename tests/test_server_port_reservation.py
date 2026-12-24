"""``harness.world.free_port`` RESERVES its port (bh-mnmq26).

It used to return a number and keep nothing, so whatever asked the kernel for a port next could be
given the same one before the test's Dolt server started (GitHub run 51435999184). Each case is
either a process that wants the port between the pick and the start, or the server the port is for.
Real bd and Dolt on a contested port: ``test_writer_fencing_fixture_int.py``.
"""

from __future__ import annotations

import contextlib
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from harness import world
from harness.writer_fencing import port_free


@pytest.fixture
def port():
    reserved = world.free_port()
    yield reserved
    world.release_port(reserved)


@contextlib.contextmanager
def _go_listener(port: int, *, dolt: bool = False):
    """Listen the way bd's port check does (Go's ``net.Listen`` sets ``SO_REUSEADDR``), or the way
    Dolt's server does (``SO_REUSEPORT`` as well)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if dolt:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        server.bind(("127.0.0.1", port))
        server.listen(1)
        yield server


@pytest.mark.parametrize("address", ["127.0.0.1", ""], ids=["loopback", "wildcard"])
def test_another_process_cannot_take_a_picked_port(port, address):
    take = f"import socket; socket.socket().bind(({address!r}, {port}))"
    other = subprocess.run([sys.executable, "-c", take], capture_output=True, text=True)
    assert other.returncode != 0, "another process took a port this one had picked"
    assert "Address already in use" in other.stderr


def test_the_kernel_never_hands_out_a_server_port(port):
    """The case a held socket cannot cover: a process that was given a free port, closed it and
    starts its server on the number later. bd does this for a store that owns its server."""
    assert port in world.SERVER_PORTS
    setting = Path("/proc/sys/net/ipv4/ip_local_port_range")
    if not setting.exists():
        pytest.skip("not Linux: the ephemeral range is the platform's fixed one")
    low, high = map(int, setting.read_text().split())
    ours = world.SERVER_PORTS
    assert low >= ours.stop or high < ours.start, (
        f"this host's ephemeral range {low}-{high} overlaps {ours}: an outgoing connection or a "
        "server on a port bd picked can take a test's port"
    )


def test_a_port_another_process_reserved_or_uses_is_passed_over(port, monkeypatch):
    used, free = world.free_port(), world.free_port()
    world.release_port(used)
    world.release_port(free)
    monkeypatch.setattr(world, "_candidates", iter([port, used, free]))
    with _go_listener(used):
        picked = world.free_port()
    world.release_port(picked)
    assert picked == free


def test_a_server_starts_and_restarts_on_its_reserved_port(port):
    for _ in range(2):
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", port))
        assert port_free(port)
        with _go_listener(port):  # bd's availability check, before it spawns Dolt
            pass
        with _go_listener(port, dolt=True):
            assert not port_free(port)
            with pytest.raises(OSError, match="in use"), _go_listener(port):
                pass
            socket.create_connection(("127.0.0.1", port)).close()


def test_a_released_port_is_anybodys(port):
    world.release_port(port)
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))


def test_no_port_left_is_an_error(port, monkeypatch):
    monkeypatch.setattr(world, "_candidates", iter([port]))
    with pytest.raises(RuntimeError, match="is taken"):
        world.free_port()
