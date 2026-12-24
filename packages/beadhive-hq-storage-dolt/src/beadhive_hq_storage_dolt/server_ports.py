"""Reserve the port for a ``dolt sql-server`` this process starts itself (bh-6eihwy).

The number has to be chosen before the server runs, because Dolt cannot pick its own (2.7 refuses
port 0). Binding port 0, closing the socket and reusing the number leaves it free until Dolt
listens. Here a socket stays bound to it instead, so there is no free moment:

* The bind is exclusive: any other process, xdist worker or worktree gets ``EADDRINUSE``. Only
  then does the socket set ``SO_REUSEADDR``. It never listens, so Linux lets a server that sets
  the option (every Go listener, so Dolt) listen beside it, and Dolt's own "already in use" check,
  a connect, is refused until then.
* The range lies outside the ephemeral one (Linux 32768+, macOS 49152+), so the kernel never
  hands the number to a process that asked for any free port and listens on it later, which
  such a process could do beside the hold.

The one process that could still take the port is one GIVEN this very number that sets
``SO_REUSEADDR``; nothing hands the number out.

This repeats ``free_port`` of root's ``tests/harness/world.py`` (bh-mnmq26) on purpose: a package
must not depend on the ``tests/`` tree, and pointing that harness here would make nearly every
root test depend on this adapter. The two cannot give out the same port: the exclusive bind
decides, within one process too.
"""

from __future__ import annotations

import errno
import itertools
import os
import socket

__all__ = ["SERVER_PORTS", "reserve_server_port"]

SERVER_PORTS = range(20000, 30000)
_attempts = itertools.count(os.getpid() * 1009)  # neighbouring workers scan different stretches


def reserve_server_port() -> socket.socket:
    """A socket holding a free port of :data:`SERVER_PORTS` (``getsockname()[1]``). Keep it open
    until the server listens on the port, then close it."""
    for _ in SERVER_PORTS:
        port = SERVER_PORTS[next(_attempts) % len(SERVER_PORTS)]
        hold = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            hold.bind(("", port))
        except OSError as exc:
            hold.close()
            if exc.errno != errno.EADDRINUSE:
                raise
            continue
        hold.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return hold
    raise RuntimeError(f"every server port in {SERVER_PORTS} is taken")
