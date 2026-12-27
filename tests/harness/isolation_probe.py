"""Isolation contract kit: adapters, the capability registry, and the in-fence probe (bh-0c4pvq).

Two halves in one file, because the probe has to run on both sides of the boundary:

* **Host side** (imported by ``tests/test_isolation_contract.py``): the guarantee registry
  (:data:`CAPABILITIES`, guarantee id -> capability name), the adapters the kit is parametrized
  over (:data:`ADAPTERS`: the ``hermetic.sh`` shim, and the ``scripts/isolate`` front door with
  ``BH_ISOLATION=bwrap`` and with ``BH_ISOLATION=none``), and process helpers for the lifetime
  guarantees (readiness handshakes on a pipe, descendant trees, pidfd waits).
* **Fence side** (``python tests/harness/isolation_probe.py <probe> ...``): a stdlib-only probe
  that reports what it can see from inside the fence as one ``PROBE {json}`` line. It reports
  environment variable NAMES only, plus values for the non-secret names in
  :data:`SAFE_ENV_VALUE_NAMES`; it never prints any other environment value.

A test asks for a guarantee by id (:func:`require`); an adapter that does not provide the
guarantee's capability skips it by capability name, never by a platform guess. An adapter's
capabilities come from the isolation port itself (``scripts/isolation.py``, bh-q41n0z): the
guarantee ids its runner declares, mapped to names here, so the kit checks what the port claims.

No test in the kit sleeps. Readiness is a line on the probe's stdout that the host blocks on;
process death is a pidfd becoming readable. Every timeout here is a hang guard, never the thing
that makes a test pass.
"""

from __future__ import annotations

import errno
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

PROBE = Path(__file__).resolve()
REPO = PROBE.parents[2]
HERMETIC_SH = REPO / "scripts" / "hermetic.sh"
ISOLATE = REPO / "scripts" / "isolate"
# Everything a checkout needs to fence itself (the shim, the front door, the port, the profiles).
# The fence takes its checkout from its own location (G20), so a synthetic checkout gets a copy.
FENCE_FILES = (
    "scripts/hermetic.sh",
    "scripts/isolate",
    "scripts/isolation.py",
    "scripts/isolation-profiles.toml",
)

# Hang guards only. A healthy fence spawns in tens of milliseconds; these bound a wedged run so it
# fails by name instead of stalling the lane.
HANG_GUARD_SECONDS = 120.0

# The probe prints values for these names only. Everything else is reported by name.
SAFE_ENV_VALUE_NAMES = ("HOME", "TMPDIR", "XDG_RUNTIME_DIR", "BH_HERMETIC_FENCE")

# Guarantee id -> capability name. The ids and wording follow the analyst inventory for epic
# bh-6wwwg3 (scripts/hermetic.sh as of 2026-12-12), except G17: it was "every name passes except
# BH_VALIDATION_FAIL_FAST" and is now "only the profile's allow-list passes, the fence variables
# are set" (bh-6lzzdj), hence its name. An adapter advertises the capability names it provides;
# the kit skips the rest by name.
CAPABILITIES: dict[str, str] = {
    "G1": "fs.host-root-readonly",
    "G2": "fs.checkout-writable",
    "G3": "fs.checkout-git-and-beads-readonly",
    "G4": "fs.worktree-common-dir-readonly",
    "G5": "home.fresh-tmpfs",
    "G6": "toolchain.readonly-rebind",
    "G7": "cache.writable",
    "G8": "tmp.private-tmpfs",
    "G9": "tmpdir.private-scratch",
    "G10": "reports.writable",
    "G11": "net.loopback-only",
    "G12": "lifetime.pid-namespace-reaps-on-exit",
    "G13": "lifetime.die-with-parent",
    "G14": "signals.group-teardown",
    "G15": "scratch.removed-on-trappable-exit",
    "G16": "exit.passthrough",
    "G17": "env.allow-list",
    "G18": "unfenced.opt-out-warns",
    "G19": "unfenced.missing-runtime-warns",
    "G20": "checkout.from-script-location",
    "G21": "ns.fresh-dev-proc-ipc-uts",
}


class UnknownGuarantee(KeyError):
    """A test asked for a guarantee id the registry does not define."""


class UnknownIsolationAdapter(KeyError):
    """A name that matches no adapter in :data:`ADAPTERS`."""


def capability(gid: str) -> str:
    try:
        return CAPABILITIES[gid]
    except KeyError:
        raise UnknownGuarantee(f"no isolation guarantee {gid!r} in the registry") from None


# ---- the caller's git redirects -----------------------------------------------------------------

# Every variable that can point git at a repository other than the one a command names: the
# repository-redirect names, plus every command-scope ``GIT_CONFIG_*`` transport (``-c`` payloads
# and ``GIT_CONFIG_COUNT``/``KEY_n``/``VALUE_n``, which can inject ``core.bare``/``core.worktree``).
# The isolated ``GIT_CONFIG_GLOBAL``/``GIT_CONFIG_SYSTEM`` files are kept. An unfenced outer run
# started by git (a hook in a linked worktree exports an absolute ``GIT_DIR``) would otherwise
# aim the kit's own git setup (and ``tests/test_hermetic_fence.py``'s) at the caller's repository:
# the bh-njdxk signature.
#
# Copied from ``tests/harness/world.py`` (``_GIT_REPOSITORY_ENV``, ``_is_git_repository_env``),
# not imported: ``harness.world`` is the integration harness (``beadhive.host``,
# ``beadhive.run``, the dolt root seeder), and this kit's import closure stays at
# ``harness.isolation_probe``. Keep the two sets in step.
GIT_REPOSITORY_ENV = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_CONFIG",
        "GIT_DIR",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_GRAFT_FILE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_INTERNAL_SUPER_PREFIX",
        "GIT_NAMESPACE",
        "GIT_NO_REPLACE_OBJECTS",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_QUARANTINE_PATH",
        "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE",
        "GIT_WORK_TREE",
    }
)


def is_git_repository_env(key: str) -> bool:
    return key in GIT_REPOSITORY_ENV or (
        key.startswith("GIT_CONFIG_") and key not in {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"}
    )


def without_git_redirects(base: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in base.items() if not is_git_repository_env(key)}


# ---- adapters ---------------------------------------------------------------------------------


class IsolationAdapter(Protocol):
    """What the kit needs from an isolation runner. The port bead's adapters satisfy this."""

    name: str
    # Environment variable the runner sets inside the fence, and its value.
    fence_marker: tuple[str, str]
    # Glob (relative to the caller's TMPDIR) of the per-run scratch directory.
    scratch_glob: str
    # Substrings the loud warning carries, per degraded mode ("opt-out", "missing-runtime").
    warnings: Mapping[str, tuple[str, ...]]

    def capabilities(self, env: Mapping[str, str] | None = None) -> frozenset[str]: ...

    def unavailable_reason(self, env: Mapping[str, str] | None = None) -> str: ...

    def argv(self, command: Sequence[str], *, checkout: Path | None = None) -> list[str]: ...

    def fenced_env(self, base: Mapping[str, str]) -> dict[str, str]: ...

    def degraded_env(self, mode: str, base: Mapping[str, str], scratch: Path) -> dict[str, str]: ...


def install_fence(checkout: Path) -> None:
    """Copy :data:`FENCE_FILES` into *checkout* (missing ones only), so the fence it runs is
    this tree's fence with *checkout* as the checkout under test."""
    for rel in FENCE_FILES:
        target = Path(checkout) / rel
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, target)


def _port():
    """The isolation port, imported lazily: the fence side of this file runs on a bare
    interpreter inside synthetic checkouts and must stay stdlib-only."""
    from scripts import isolation

    return isolation


def _names(ids: Iterable[str]) -> frozenset[str]:
    return frozenset(capability(gid) for gid in ids)


def _bwrap_on(env: Mapping[str, str] | None) -> bool:
    path = (env if env is not None else os.environ).get("PATH", os.defpath)
    return shutil.which("bwrap", path=path) is not None


def _no_runtime_path(base: Mapping[str, str], scratch: Path, tools: Sequence[str]) -> str:
    """A PATH holding only *tools* plus ``python3`` (the front door's interpreter), so ``bwrap``
    is not resolvable however the host is set up."""
    bindir = Path(scratch) / "no-bwrap-bin"
    bindir.mkdir(parents=True, exist_ok=True)
    found = {tool: shutil.which(tool, path=base.get("PATH", os.defpath)) for tool in tools}
    found["python3"] = os.path.realpath(sys.executable)
    for tool, where in found.items():
        if where is None:
            raise FileNotFoundError(f"{tool} is not on PATH; cannot build the no-bwrap PATH")
        link = bindir / tool
        if not link.exists():
            link.symlink_to(where)
    if shutil.which("bwrap", path=str(bindir)) is not None:
        raise AssertionError(f"the simulated PATH {bindir} still resolves bwrap")
    return str(bindir)


@dataclass(frozen=True)
class HermeticShAdapter:
    """``scripts/hermetic.sh``: bubblewrap when ``bwrap`` is on PATH, loudly unfenced otherwise.

    The fence capabilities are claimed exactly when the wrapper will fence: ``bwrap`` resolves on
    the PATH it runs with. That is the front door's default selection, so a host
    where bwrap is present but broken FAILS the kit instead of skipping it.
    """

    name: str = "hermetic.sh-bwrap"
    wrapper: Path = HERMETIC_SH
    fence_marker: tuple[str, str] = ("BH_HERMETIC_FENCE", "1")
    scratch_glob: str = "bh-hermetic-*"
    warnings: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "opt-out": ("DISABLED", "BH_HERMETIC=0"),
            "missing-runtime": ("bubblewrap (bwrap) is not on PATH", "UNFENCED"),
        }
    )

    def capabilities(self, env: Mapping[str, str] | None = None) -> frozenset[str]:
        """The shim is the front door's default selection: the port's bwrap adapter when bwrap
        is on PATH, its none adapter otherwise; the selection guarantees hold either way."""
        port = _port()
        runner = port.BWRAP_GUARANTEES if _bwrap_on(env) else port.NONE_GUARANTEES
        return _names(runner | port.SELECTION_GUARANTEES)

    def unavailable_reason(self, env: Mapping[str, str] | None = None) -> str:
        if not _bwrap_on(env):
            return "bwrap is not on PATH, so scripts/hermetic.sh runs unfenced"
        return ""

    def argv(self, command: Sequence[str], *, checkout: Path | None = None) -> list[str]:
        """The shim takes its checkout from its own location (G20), so a synthetic checkout gets
        its own copy of the fence (:func:`install_fence`)."""
        wrapper = self.wrapper
        if checkout is not None:
            install_fence(checkout)
            wrapper = Path(checkout) / "scripts" / self.wrapper.name
        return [str(wrapper), *command]

    def fenced_env(self, base: Mapping[str, str]) -> dict[str, str]:
        """*base* without the caller's own opt-outs and adapter choice (so a fence test fences
        through the default selection) and without the marker an enclosing fence set (so a test
        sees only what this run sets)."""
        env = dict(base)
        env.pop("BH_HERMETIC", None)
        env.pop("BH_ISOLATION", None)
        env.pop(self.fence_marker[0], None)
        return env

    def degraded_env(self, mode: str, base: Mapping[str, str], scratch: Path) -> dict[str, str]:
        """The environment that drives the shim down an unfenced path.

        ``opt-out`` is ``BH_HERMETIC=0``. ``missing-runtime`` simulates a host without bwrap:
        PATH becomes a directory holding only what the shim needs before the front door decides
        (``bash`` for its ``env bash`` shebang, ``dirname`` for its checkout, ``python3`` for the
        front door), so ``bwrap`` is not resolvable however the host is set up.
        """
        env = dict(base)
        env.pop("BH_ISOLATION", None)
        if mode == "opt-out":
            env["BH_HERMETIC"] = "0"
            return env
        if mode == "missing-runtime":
            env.pop("BH_HERMETIC", None)
            env["PATH"] = _no_runtime_path(base, scratch, ("bash", "dirname"))
            return env
        raise ValueError(f"unknown degraded mode {mode!r} for {self.name}")


@dataclass(frozen=True)
class IsolateAdapter:
    """``scripts/isolate --profile gate -- cmd`` with ``BH_ISOLATION=<isolation>``.

    ``bwrap`` claims the port's bwrap guarantees exactly when bwrap is on PATH (an explicit
    ``BH_ISOLATION=bwrap`` without it fails closed, leaving only the selection guarantees), so a
    present-but-broken bwrap fails the kit instead of skipping it. ``none`` claims what the
    port's none adapter declares. Both get the selection guarantees (G18, G19), which their
    degraded modes drive through the front door: ``opt-out`` is the adapter's own way to turn the
    fence off (the ``BH_HERMETIC=0`` migration alias for ``bwrap``; ``BH_ISOLATION=none`` itself
    for ``none``), and ``missing-runtime`` is the default selection on a host without bwrap.
    """

    name: str
    isolation: str
    profile: str = "gate"
    wrapper: Path = ISOLATE
    fence_marker: tuple[str, str] = ("BH_HERMETIC_FENCE", "1")
    scratch_glob: str = "bh-hermetic-*"
    warnings: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def capabilities(self, env: Mapping[str, str] | None = None) -> frozenset[str]:
        port = _port()
        if self.isolation == "none":
            return _names(port.NONE_GUARANTEES | port.SELECTION_GUARANTEES)
        if self.isolation == "bwrap" and _bwrap_on(env):
            return _names(port.BWRAP_GUARANTEES | port.SELECTION_GUARANTEES)
        return _names(port.SELECTION_GUARANTEES)

    def unavailable_reason(self, env: Mapping[str, str] | None = None) -> str:
        if self.isolation == "none":
            return "BH_ISOLATION=none supervises the command in the caller's cwd, unfenced"
        if not _bwrap_on(env):
            return "bwrap is not on PATH, so BH_ISOLATION=bwrap fails closed"
        return ""

    def argv(self, command: Sequence[str], *, checkout: Path | None = None) -> list[str]:
        wrapper = self.wrapper
        if checkout is not None:
            install_fence(checkout)
            wrapper = Path(checkout) / "scripts" / self.wrapper.name
        return [str(wrapper), "--profile", self.profile, "--", *command]

    def fenced_env(self, base: Mapping[str, str]) -> dict[str, str]:
        env = dict(base)
        env.pop("BH_HERMETIC", None)
        env.pop(self.fence_marker[0], None)
        env["BH_ISOLATION"] = self.isolation
        return env

    def degraded_env(self, mode: str, base: Mapping[str, str], scratch: Path) -> dict[str, str]:
        env = dict(base)
        if mode == "opt-out":
            if self.isolation == "none":
                env["BH_ISOLATION"] = "none"
            else:
                env.pop("BH_ISOLATION", None)
                env["BH_HERMETIC"] = "0"
            return env
        if mode == "missing-runtime":
            env.pop("BH_ISOLATION", None)
            env.pop("BH_HERMETIC", None)
            env["PATH"] = _no_runtime_path(base, scratch, ())
            return env
        raise ValueError(f"unknown degraded mode {mode!r} for {self.name}")


_MISSING_RUNTIME_WARNING = ("bubblewrap (bwrap) is not on PATH", "UNFENCED")

ADAPTERS: dict[str, IsolationAdapter] = {
    a.name: a
    for a in (
        HermeticShAdapter(),
        IsolateAdapter(
            name="isolate-bwrap",
            isolation="bwrap",
            warnings={
                "opt-out": ("DISABLED", "BH_HERMETIC=0"),
                "missing-runtime": _MISSING_RUNTIME_WARNING,
            },
        ),
        IsolateAdapter(
            name="isolate-none",
            isolation="none",
            warnings={
                "opt-out": ("DISABLED", "BH_ISOLATION=none"),
                "missing-runtime": _MISSING_RUNTIME_WARNING,
            },
        ),
    )
}


def adapter_named(name: str) -> IsolationAdapter:
    try:
        return ADAPTERS[name]
    except KeyError:
        known = ", ".join(sorted(ADAPTERS))
        raise UnknownIsolationAdapter(f"no isolation adapter {name!r} (known: {known})") from None


def require(adapter: IsolationAdapter, gid: str, env: Mapping[str, str] | None = None) -> None:
    """Skip the calling test unless *adapter* provides guarantee *gid*'s capability."""
    import pytest

    wanted = capability(gid)
    if wanted not in adapter.capabilities(env):
        why = adapter.unavailable_reason(env)
        pytest.skip(f"{adapter.name} does not provide {wanted} ({gid}){': ' + why if why else ''}")


# ---- running the probe through an adapter -----------------------------------------------------


@dataclass(frozen=True)
class ProbeRun:
    returncode: int
    facts: dict
    stdout: str
    stderr: str


def probe_command(probe: str, *args: str, checkout: Path | None = None) -> list[str]:
    """The probe's argv. The interpreter is the resolved base Python, not the checkout's
    ``.venv`` shim: the probe is stdlib-only, and a fence whose tmpfs HOME hides the real
    checkout (a synthetic *checkout* when the suite itself runs fenced) must still find it. For
    the same reason a synthetic checkout gets its own copy of the probe."""
    script = PROBE
    if checkout is not None:
        script = Path(checkout) / "scripts" / PROBE.name
        if not script.exists():
            script.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(PROBE, script)
    return [os.path.realpath(sys.executable), str(script), probe, *args]


def parse_facts(stdout: str) -> dict:
    for line in reversed(stdout.splitlines()):
        if line.startswith("PROBE "):
            return json.loads(line[len("PROBE ") :])
    return {}


def run_probe(
    adapter: IsolationAdapter,
    probe: str,
    *args: str,
    env: Mapping[str, str],
    checkout: Path | None = None,
    cwd: Path | None = None,
) -> ProbeRun:
    result = subprocess.run(
        adapter.argv(probe_command(probe, *args, checkout=checkout), checkout=checkout),
        env=dict(env),
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=HANG_GUARD_SECONDS,
        check=False,
    )
    return ProbeRun(result.returncode, parse_facts(result.stdout), result.stdout, result.stderr)


def spawn_probe(
    adapter: IsolationAdapter, probe: str, *args: str, env: Mapping[str, str]
) -> subprocess.Popen:
    """Start a long-lived probe with pipes on stdin (its release) and stdout (its readiness)."""
    return subprocess.Popen(
        adapter.argv(probe_command(probe, *args)),
        env=dict(env),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


def read_ready(proc: subprocess.Popen, timeout: float = HANG_GUARD_SECONDS) -> dict:
    """Block until the probe prints its ``READY {json}`` line (readiness handshake, no polling)."""
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    poller = select.poll()
    poller.register(fd, select.POLLIN | select.POLLHUP)
    buffer = b""
    while b"\n" not in buffer:
        if not poller.poll(timeout * 1000):
            raise AssertionError(f"the fenced probe printed no READY line (got {buffer!r})")
        chunk = os.read(fd, 4096)
        if not chunk:
            raise AssertionError(f"the fenced probe exited before READY (got {buffer!r})")
        buffer += chunk
    line = buffer.split(b"\n", 1)[0].decode()
    if not line.startswith("READY "):
        raise AssertionError(f"unexpected handshake line from the fenced probe: {line!r}")
    return json.loads(line[len("READY ") :])


# ---- host-side process inspection (Linux /proc) -----------------------------------------------


def _argv(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode(errors="replace") for part in raw.split(b"\0") if part]


def pids_with_argv(token: str) -> list[int]:
    """Live pids with an argv element exactly equal to *token*."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and token in _argv(int(entry.name)):
            found.append(int(entry.name))
    return sorted(found)


def _parent(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return int(stat.rsplit(")", 1)[1].split()[1])


def descendants(root: int) -> list[int]:
    """Every live process below *root* in the host's process tree (not *root* itself)."""
    children: dict[int, list[int]] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            parent = _parent(int(entry.name))
            if parent is not None:
                children.setdefault(parent, []).append(int(entry.name))
    found, frontier = [], [root]
    while frontier:
        for child in children.get(frontier.pop(), []):
            found.append(child)
            frontier.append(child)
    return sorted(found)


class PidWatch:
    """pidfds held from before a kill, so pid reuse can never fake a death or a survivor."""

    def __init__(self, pids: Iterable[int]) -> None:
        from harness.readiness import open_pidfd  # host side only: the fence side is stdlib alone

        self.fds: dict[int, int] = {}
        for pid in pids:
            if (fd := open_pidfd(pid)) is not None:
                self.fds[pid] = fd

    def alive(self, timeout: float = 0.0) -> list[int]:
        """Pids still running once all have had up to *timeout* seconds, in total, to exit. That
        bound is a hang guard; ``0`` asks "are they already gone", with no wait at all."""
        deadline = time.monotonic() + timeout
        survivors = []
        for pid, fd in self.fds.items():
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            if not poller.poll(max(0.0, deadline - time.monotonic()) * 1000):
                survivors.append(pid)
        return survivors

    def kill_all(self) -> None:
        for fd in self.fds.values():
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                continue

    def close(self) -> None:
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()


def host_namespaces() -> dict[str, str]:
    return _namespaces("/proc/self/ns")


def scratch_dirs(adapter: IsolationAdapter, tmpdir: Path) -> list[Path]:
    return sorted(Path(tmpdir).glob(adapter.scratch_glob))


# ==== fence side: stdlib only below this line ==================================================


def _namespaces(root: str) -> dict[str, str]:
    found = {}
    for name in ("cgroup", "ipc", "mnt", "net", "pid", "user", "uts"):
        try:
            found[name] = os.readlink(f"{root}/{name}")
        except OSError:
            continue
    return found


def _mounts() -> list[list[str]]:
    try:
        lines = Path("/proc/self/mounts").read_text().splitlines()
    except OSError:
        return []
    table = []
    for line in lines:
        fields = line.split()
        if len(fields) >= 4:
            table.append([fields[1].replace("\\040", " "), fields[2], fields[3]])
    return table


def _errname(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno or 0, type(exc).__name__)


def _try_write(path: str) -> str:
    try:
        with open(path, "w") as handle:
            handle.write("isolation-probe\n")
    except OSError as exc:
        return _errname(exc)
    return "ok"


def _egress(target: str) -> str:
    host, _, port = target.rpartition(":")
    sock = socket.socket()
    sock.settimeout(HANG_GUARD_SECONDS)
    try:
        sock.connect((host, int(port)))
    except OSError as exc:
        return _errname(exc) if exc.errno else type(exc).__name__
    finally:
        sock.close()
    return "connected"


def _loopback() -> bool:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.socket() as client:
            client.settimeout(HANG_GUARD_SECONDS)
            client.connect(server.getsockname())
            accepted, _ = server.accept()
            accepted.close()
    return True


def _stat_dev(path: str) -> int | None:
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def _git_toplevel(directory: str) -> str:
    result = subprocess.run(
        ["git", "-C", directory, "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else f"error: {result.stderr.strip()}"


def _run(executable: str) -> dict:
    try:
        result = subprocess.run([executable], capture_output=True, text=True, check=False)
    except OSError as exc:
        return {"returncode": None, "error": _errname(exc)}
    return {"returncode": result.returncode, "stdout": result.stdout.strip()}


def _facts(args: list[str]) -> int:
    """``facts [--write P] [--write-in VAR] [--exists P] [--stat P] [--token T] [--egress H:P]
    [--loopback] [--git-toplevel D] [--run X] [--exit N]``: report what is visible, exit N."""
    env = os.environ
    report: dict = {
        "cwd": os.getcwd(),
        "env_names": sorted(env),
        "env": {name: env[name] for name in SAFE_ENV_VALUE_NAMES if name in env},
        "mounts": _mounts(),
        "ns": _namespaces("/proc/self/ns"),
        "proc1_ns": _namespaces("/proc/1/ns"),
        "dev": sorted(os.listdir("/dev")) if os.path.isdir("/dev") else [],
        "writes": {},
        "exists": {},
        "stat_dev": {},
        "token_pids": {},
        "run": {},
    }
    code = 0
    rest = list(args)
    while rest:
        flag = rest.pop(0)
        if flag == "--loopback":
            report["loopback"] = _loopback()
            continue
        value = rest.pop(0)
        if flag == "--write":
            report["writes"][value] = _try_write(value)
        elif flag == "--write-in":
            directory = env.get(value)
            target = os.path.join(directory, "isolation-probe") if directory else ""
            report["writes"]["$" + value] = _try_write(target) if target else "unset"
        elif flag == "--exists":
            report["exists"][value] = os.path.lexists(value)
        elif flag == "--stat":
            report["stat_dev"][value] = _stat_dev(value)
        elif flag == "--token":
            report["token_pids"][value] = _token_pids(value)
        elif flag == "--egress":
            report["egress"] = _egress(value)
        elif flag == "--git-toplevel":
            report["git_toplevel"] = _git_toplevel(value)
        elif flag == "--run":
            report["run"][value] = _run(value)
        elif flag == "--exit":
            code = int(value)
        else:
            print(f"isolation_probe: unknown facts flag {flag!r}", file=sys.stderr)
            return 64
    print("PROBE " + json.dumps(report), flush=True)
    return code


def _ancestry() -> set[int]:
    """This probe and every process above it: they carry the token in their own argv."""
    chain, pid = set(), os.getpid()
    while pid > 0 and pid not in chain:
        chain.add(pid)
        try:
            with open(f"/proc/{pid}/stat") as handle:
                pid = int(handle.read().rsplit(")", 1)[1].split()[1])
        except OSError:
            break
    return chain


def _token_pids(token: str) -> list[int]:
    """Visible pids, other than this probe's own ancestry, with *token* as an argv element."""
    if not os.path.isdir("/proc"):
        return []
    own = _ancestry()
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) in own:
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as handle:
                argv = handle.read().split(b"\0")
        except OSError:
            continue
        if token.encode() in argv:
            found.append(int(entry))
    return found


_COOPERATIVE = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def _daemon(args: list[str]) -> int:
    """``daemon <token> <fd>``: a loopback server that ignores INT/TERM/HUP, reports its port on
    fd, then blocks in accept() forever. Only something outside it can end it."""
    _token, fd = args[0], int(args[1])
    for value in _COOPERATIVE:
        signal.signal(value, signal.SIG_IGN)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    os.write(fd, f"{server.getsockname()[1]}\n".encode())
    os.close(fd)
    while True:
        connection, _ = server.accept()
        connection.close()


def _hold(args: list[str]) -> int:
    """``hold <token> [--ignore-signals]``: start a detached daemon (own session) whose argv
    carries ``<token>-daemon``, wait for it to listen, print ``READY {json}``, then block on stdin
    until EOF and exit 0. The host releases it by closing stdin, or kills the fence instead."""
    token = args[0]
    if "--ignore-signals" in args[1:]:
        for value in _COOPERATIVE:
            signal.signal(value, signal.SIG_IGN)
    read_end, write_end = os.pipe()
    daemon = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "daemon", f"{token}-daemon", str(write_end)],
        pass_fds=(write_end,),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    os.close(write_end)
    with os.fdopen(read_end) as ready:
        port = int(ready.readline())
    print(
        "READY " + json.dumps({"pid": os.getpid(), "daemon_pid": daemon.pid, "port": port}),
        flush=True,
    )
    sys.stdin.buffer.read()
    return 0


def _orphan(_args: list[str]) -> int:
    """``orphan``: leave an orphan behind, the way bwrap leaves its namespace pid 1 behind.

    Starts ``orphan-child``, waits until that child holds a pidfd on this process (it closes
    the readiness pipe), and exits 0. Every wait is a handshake; nothing here sleeps."""
    ready_r, ready_w = os.pipe()
    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "orphan-child", str(ready_w)],
        pass_fds=(ready_w,),
    )
    os.close(ready_w)
    os.read(ready_r, 1)
    return 0


def _orphan_child(args: list[str]) -> int:
    """``orphan-child <fd>``: wait for the parent's death (the kernel re-parents this process
    before it signals that death), print ``ORPHANED <new parent pid>``, block on stdin until
    EOF, print ``EXITING`` and exit 0."""
    parent = os.pidfd_open(os.getppid())
    os.close(int(args[0]))
    select.select([parent], [], [])
    print("ORPHANED", os.getppid(), flush=True)
    sys.stdin.buffer.read()
    print("EXITING", flush=True)
    return 0


def main(argv: list[str]) -> int:
    probes = {
        "facts": _facts,
        "hold": _hold,
        "daemon": _daemon,
        "orphan": _orphan,
        "orphan-child": _orphan_child,
    }
    if not argv or argv[0] not in probes:
        print(f"usage: isolation_probe.py {{{'|'.join(probes)}}} ...", file=sys.stderr)
        return 64
    return probes[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
