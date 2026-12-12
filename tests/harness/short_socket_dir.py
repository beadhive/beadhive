"""A short directory for AF_UNIX socket paths (bh-qdeecs).

``sun_path`` holds at most 107 bytes, but pytest's ``tmp_path`` nests under
``$TMPDIR/pytest-of-<user>/pytest-N/popen-gwN/<test>/...`` and overflows on hosts whose temp base
is long (a CI runner's broker socket was 123 bytes, so the Git broker failed to start). Any
harness that binds a Unix socket takes its directory from here instead of from ``tmp_path``.
The base is the fixed ``/tmp`` rather than ``tempfile.gettempdir()`` so the length never
depends on the host's ``TMPDIR``.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

#: Fixed short base: independent of the host's TMPDIR / pytest --basetemp.
SHORT_BASE = "/tmp"
#: AF_UNIX ``sun_path`` capacity on Linux is 108 bytes including the NUL terminator.
SUN_PATH_LIMIT = 108


def short_socket_dir(prefix: str = "bh") -> Path:
    """A fresh private directory under :data:`SHORT_BASE`, removed at interpreter exit."""
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=SHORT_BASE))
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


def short_socket_path(name: str = "s.sock", prefix: str = "bh") -> Path:
    """A socket path in a fresh short directory; asserts it fits ``sun_path``."""
    path = short_socket_dir(prefix) / name
    assert len(bytes(path)) < SUN_PATH_LIMIT, path
    return path
