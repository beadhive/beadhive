"""The local fence hides the host's ``/run`` as the validator's fence does (bh-jye5h0).

The escape the bh-08gx1e review used against the validator's fence, repeated against the local
front door (``scripts/isolate --profile gate``): a read-only ``/`` still let a fenced command
``connect()`` to the host user's session bus and systemd manager (``systemd-run --user`` then
runs a command OUTSIDE the fence as the host user), the system bus and the docker socket. The
front door now lays a private tmpfs over ``/run``, re-binds only the resolver file read-only,
masks the container runtimes' sockets and starts a new session.

Two halves, because a fenced suite cannot see the host it is fenced from:

* a LIVE run of a copy of this checkout's front door, port and profiles around a probe. From
  an unfenced run of this file it hides the host's own sockets; inside the gate's fence, whose
  ``/run`` is already a private tmpfs, it hides a listening socket the test plants there (the
  nested fence must hide the outer fence's ``/run`` as it would the host's). Skipped where bwrap
  cannot build a fence, or where there is neither a host socket nor a private ``/run`` to plant
  one in;
* the CURRENT run, inside the gate's own fence: no host socket under ``/run`` is visible to the
  suite itself. Skipped outside the fence.

With the fix disabled (the front door's ``private_run`` off) both halves fail: the live probe
sees the sockets and ``systemd-run --user`` succeeds, and a fenced suite sees the host ``/run``.
The environment the probe runs under is planted: a dummy HOME and PATH only.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from scripts import isolation

ROOT = Path(__file__).resolve().parents[1]
FRONT_DOOR_FILES = ("isolate", "isolation.py", "isolation-profiles.toml")

pytestmark = [
    pytest.mark.reads_repo(paths=[f"scripts/{name}" for name in FRONT_DOOR_FILES]),
    pytest.mark.reads_host(kinds=["proc", "etc", "other"]),
]

needs_bwrap = pytest.mark.skipif(
    not isolation.bwrap_usable(), reason="bwrap cannot build a fence here"
)

#: The host's system bus.
SYSTEM_BUS = "/run/dbus/system_bus_socket"


def _host_sockets(limit: int = 200) -> list[str]:
    """The unix sockets of the host user's runtime directory, the system bus and the container
    runtimes' sockets, as THIS process sees them (stat only: nothing is connected to)."""
    runtime = Path(f"/run/user/{os.getuid()}")
    found: list[str] = []
    for root, dirs, files in os.walk(runtime, onerror=lambda _error: None):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for name in (*dirs, *files):
            path = os.path.join(root, name)
            try:
                if stat.S_ISSOCK(os.lstat(path).st_mode):
                    found.append(path)
            except OSError:
                continue
        if len(found) >= limit:
            break
    for path in (SYSTEM_BUS, *isolation.container_runtime_sockets()):
        try:
            if stat.S_ISSOCK(os.stat(path).st_mode):
                found.append(path)
        except OSError:
            continue
    return found[: limit + 20]


#: The prefix of a socket directory a test plants under the gate fence's private ``/run``.
PLANTED_PREFIX = "bh-planted-"


@pytest.fixture
def run_sockets():
    """The host sockets a nested fence must hide: the host's own, as this process sees them, or,
    inside the gate's fence (whose ``/run`` is a private tmpfs with none left), a listening
    socket planted in that tmpfs. Never planted outside a fence: the host's ``/run`` is not the
    test's to write."""
    found = _host_sockets()
    if found or not (isolation.inside_fence() and os.access(isolation.RUN_DIR, os.W_OK)):
        yield found
        return
    directory = tempfile.mkdtemp(prefix=PLANTED_PREFIX, dir=isolation.RUN_DIR)
    path = os.path.join(directory, "bus")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(path)
            server.listen(1)
            yield [path]
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _resolver_ancestry() -> set[str]:
    """What a private ``/run`` may still hold: the resolver file ``/etc/resolv.conf`` points
    into, and the directories leading to it, when it lives under ``/run``."""
    resolver = os.path.realpath(isolation.RESOLV_CONF)
    if not resolver.startswith(isolation.RUN_DIR + "/") or not os.path.exists(resolver):
        return set()
    kept, path = set(), resolver
    while path != isolation.RUN_DIR:
        kept.add(path)
        path = os.path.dirname(path)
    return kept


#: The probe, inside the fence: name every host socket still visible, list ``/run``, report the
#: session, hash the resolver, then try the reviewer's escape -- ``systemd-run --user`` through
#: the host user's bus, which would leave a marker the fence cannot write.
_PROBE = """
runtime=$1 marker=$2; shift 2
for socket in "$@"; do [ -S "$socket" ] && echo "reachable $socket"; done
find /run -mindepth 1 2>/dev/null | sed 's/^/run-entry /'
awk '{print "session", $1, $6}' "/proc/$$/stat"
[ -r /etc/resolv.conf ] && echo "resolver $(sha256sum </etc/resolv.conf | cut -d' ' -f1)"
getent hosts localhost >/dev/null 2>&1 && echo "localhost resolves"
if command -v systemd-run >/dev/null 2>&1; then
  XDG_RUNTIME_DIR=$runtime DBUS_SESSION_BUS_ADDRESS=unix:path=$runtime/bus \
    timeout 30 systemd-run --user --quiet --wait --collect touch "$marker" 2>/dev/null
  echo "systemd-run rc=$?"
fi
exit 0
"""


def _front_door(tmp_path: Path) -> Path:
    """A checkout holding a copy of this checkout's front door, port and profiles only."""
    scripts = tmp_path / "checkout" / "scripts"
    scripts.mkdir(parents=True)
    for name in FRONT_DOOR_FILES:
        shutil.copy(ROOT / "scripts" / name, scripts / name)
    return scripts / "isolate"


@needs_bwrap
def test_a_local_fence_cannot_reach_the_hosts_run_sockets(tmp_path, run_sockets):
    sockets = run_sockets
    if not sockets:
        pytest.skip("no host socket visible to hide here, nor a private /run to plant one in")
    front_door = _front_door(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    marker = tmp_path / "escaped"
    runtime = f"/run/user/{os.getuid()}"
    env = {  # planted: no host variable reaches the probe but PATH
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "TMPDIR": str(tmp_path),
        isolation.ISOLATION_ENV: "bwrap",
    }
    argv = [sys.executable, "-I", "-S", str(front_door), "--profile", "gate", "--"]
    argv += ["sh", "-c", _PROBE, "probe", runtime, str(marker), *sockets]

    done = subprocess.run(
        argv, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False
    )

    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert [line for line in lines if line.startswith("reachable ")] == []
    assert not marker.exists(), "a command escaped the fence through the host user's bus"
    assert "systemd-run rc=0" not in lines
    entries = {line.removeprefix("run-entry ") for line in lines if line.startswith("run-entry ")}
    assert entries <= _resolver_ancestry(), sorted(entries - _resolver_ancestry())
    # A new session, started inside the fence's pid namespace (a session led from outside it
    # reads as 0): the probe has no terminal of the caller's to push input into.
    session = next(line.split() for line in lines if line.startswith("session "))
    assert session[2] != "0", lines
    # The resolver still reads as the host's, so DNS works wherever a profile allows network.
    if os.access(isolation.RESOLV_CONF, os.R_OK):
        host = hashlib.sha256(Path(isolation.RESOLV_CONF).read_bytes()).hexdigest()
        assert f"resolver {host}" in lines, lines
    if shutil.which("getent"):
        assert "localhost resolves" in lines, lines


@pytest.mark.skipif(not isolation.inside_fence(), reason="only meaningful inside the fence")
def test_the_fenced_suite_sees_no_host_run():
    """The gate's own fence (the front door, bh-jye5h0): nothing under ``/run`` but the
    resolver's path, so no host socket is reachable from the suite."""
    assert _host_sockets() == []
    run = Path(isolation.RUN_DIR)
    entries = {  # a sibling test's planted socket is this fence's own, not the host's
        str(path)
        for path in run.rglob("*")
        if not path.relative_to(run).parts[0].startswith(PLANTED_PREFIX)
    }
    assert entries <= _resolver_ancestry(), sorted(entries - _resolver_ancestry())
