"""Explicit stateful fixtures for the existing integration-shaped test closure.

This compatibility plugin is loaded by the side-effect-free root conftest only when the module
is owned by the test sandbox, and every fixture in it is lazy.  Native validation always owns
the module.  A qualified pure-unit sandbox may exclude it, removing the stateful fixture edge
entirely while keeping plugin registration static and early.
``pytest_collection_modifyitems`` is the compatibility inventory that requests the aggregate
scope for existing test locations.  New pure unit tests live under ``tests/unit`` and must name
any stateful scope they need instead of inheriting one accidentally.
"""

from __future__ import annotations

import getpass
import importlib.abc
import importlib.metadata
import os
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from harness import duration_order
from harness.dolt_root import seed_dolt_root
from harness.isolation_port import isolation

if TYPE_CHECKING:
    from harness.world import World


# Checked compatibility inventory.  Existing flat tests still exercise composition and adapters,
# so they explicitly receive the aggregate scope here while pure module tests graduate into the
# ``tests/unit`` subtree without it.  Narrow a consumer by moving it into that subtree and naming
# only the concern fixtures it actually needs.
STATEFUL_CONSUMER_ROOTS = ("tests/",)
PURE_CONSUMER_ROOTS = ("tests/unit/",)
# Host/HQ modules additionally arm the real-home guard (bh-7zu86): they are the tests that can
# reach a live host lease or HQ control plane if the BH_HOME/HOME sandbox is ever dropped.
REAL_HOME_GUARDED_MODULES = ("test_host", "test_hq")


class RealHomeEscape(BaseException):
    """A guarded test resolved the operator's REAL home, host.yaml or HQ settings (bh-7zu86).

    A ``BaseException`` so production code's broad ``except Exception`` fallbacks cannot swallow
    it and carry on against live state; every raise is also recorded and re-checked at teardown.
    """


def _operator_roots() -> tuple[Path, ...]:
    """The operator's real state locations, captured when pytest imports this plugin — before
    any per-test sandbox exists. Inside the hermetic fence HOME is already a private tmpfs, so
    only the Beadhive homes beneath it are claimed there."""
    env = os.environ
    roots = [Path(os.path.expanduser("~/.beadhive")), Path(os.path.expanduser("~/.ws"))]
    if not isolation.inside_fence(env) and env.get("HOME"):
        roots.append(Path(env["HOME"]))
    for name in (
        "BH_HOME",
        "WS_HOME",
        "BH_CONFIG",
        "WS_CONFIG",
        "BH_HQ",
        "WS_HQ",
        "BH_HUB",
        "WS_HUB",
        "BH_HQ_OPERATOR_SETTINGS",
    ):
        if env.get(name):
            roots.append(Path(env[name]).expanduser())
    return tuple(dict.fromkeys(roots))


_OPERATOR_ROOTS = _operator_roots()
# HOME exactly as the run was started with it (the fence's tmpfs under bwrap), captured before any
# per-test redirect. Tests of the fence itself assert on this, not on the per-test HOME.
AMBIENT_HOME = os.environ.get("HOME", "")


def _shared_uv_cache_dir(env: dict[str, str] | None = None) -> str:
    """The uv cache this run resolved before any per-test HOME redirect.

    ``UV_CACHE_DIR`` as the fence (or the caller) set it; otherwise uv's own default from the
    environment as it stands now: ``$XDG_CACHE_HOME/uv``, else ``$HOME/.cache/uv``.
    """
    env = os.environ if env is None else env
    if env.get("UV_CACHE_DIR"):
        return env["UV_CACHE_DIR"]
    xdg = env.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path(env.get("HOME") or os.path.expanduser("~")) / ".cache"
    return str(base / "uv")


class _RealHomeGuard:
    """Process-wide tripwire on every resolver of operator state, armed per guarded test.

    The wrappers are installed ONCE, directly (not through any test's ``monkeypatch``), so a test
    calling ``monkeypatch.undo()`` — the bh-7zu86 escape — cannot remove them. Each wrapper checks
    the resolved path BEFORE returning it, so an escape raises before any read or write of it.
    Paths under pytest's own tmp root are always allowed (TMPDIR may live under the real HOME).
    """

    def __init__(self, roots: tuple[Path, ...]):
        self.roots = roots
        self.allowed: Path | None = None
        self.escapes: list[str] = []
        self.installed = False

    @property
    def armed(self) -> bool:
        return self.allowed is not None

    def check(self, what: str, path) -> None:
        if not self.armed or path is None:
            return
        target = Path(os.path.abspath(Path(path).expanduser()))
        allowed = self.allowed
        if target == allowed or allowed in target.parents:
            return
        for root in self.roots:
            root = Path(os.path.abspath(root))
            if target == root or root in target.parents:
                message = f"{what} resolved operator state {target} (under {root})"
                self.escapes.append(message)
                raise RealHomeEscape(message)

    def install(self) -> None:
        if self.installed:
            return
        from beadhive import config_paths, hq_operator_settings

        guard = self

        def wrap_path(module, name):
            real = getattr(module, name)

            def guarded(*args, **kwargs):
                result = real(*args, **kwargs)
                guard.check(f"{module.__name__}.{name}()", result)
                return result

            guarded.__wrapped__ = real
            setattr(module, name, guarded)

        for name in ("home", "config_path", "named_home"):
            wrap_path(config_paths, name)

        real_load = hq_operator_settings.load_settings

        def guarded_load(path, *args, **kwargs):
            guard.check("hq_operator_settings.load_settings()", path)
            return real_load(path, *args, **kwargs)

        guarded_load.__wrapped__ = real_load
        hq_operator_settings.load_settings = guarded_load

        real_home = Path.home.__func__

        def guarded_home(cls):
            result = real_home(cls)
            guard.check("Path.home()", result)
            return result

        Path.home = classmethod(guarded_home)

        from beadhive import config, home_migration

        real_migrate = home_migration.migrate_home_if_needed

        def guarded_migrate(*args, **kwargs):
            # The `~/.ws` -> `~/.beadhive` move works on the default homes whenever BH_HOME is
            # unset; resolving the home first trips the guard before any move or rmtree.
            config.home()
            return real_migrate(*args, **kwargs)

        guarded_migrate.__wrapped__ = real_migrate
        home_migration.migrate_home_if_needed = guarded_migrate
        self.installed = True


_REAL_HOME_GUARD = _RealHomeGuard(_OPERATOR_ROOTS)


def _interleave_dolt_items(items, slots):
    """Keep ready work behind every bounded wave of real-server tests."""
    if slots <= 0:
        return list(items)
    marked = [item for item in items if item.get_closest_marker("dolt_server") is not None]
    ordinary = [item for item in items if item.get_closest_marker("dolt_server") is None]
    if not marked or not ordinary:
        return list(items)
    scheduled = []
    while marked or ordinary:
        scheduled.extend(marked[:slots])
        del marked[:slots]
        scheduled.extend(ordinary[:slots])
        del ordinary[:slots]
    return scheduled


def pytest_collection_modifyitems(config, items):
    """Attach the inventoried compatibility scope, leaving pure-unit collection untouched."""
    for item in items:
        relative = item.path.relative_to(config.rootpath).as_posix()
        if relative.startswith(PURE_CONSUMER_ROOTS):
            item.fixturenames.insert(0, "pure_test_scope")
            continue
        if relative.startswith(STATEFUL_CONSUMER_ROOTS):
            # Compatibility defaults must establish their empty baseline before an explicit
            # ``world`` or per-test fixture overrides it, matching pytest's former autouse order.
            item.fixturenames.insert(0, "legacy_stateful_test_scope")
            if item.path.name.startswith(REAL_HOME_GUARDED_MODULES):
                # First of all, so it arms before (and disarms after) every monkeypatch.
                item.fixturenames.insert(0, "real_home_guard")
    # Longest-first (opt out: BH_TEST_DURATION_ORDER=0), then the Dolt interleave, which only
    # slices by marker and so preserves this relative order within each class.
    items[:] = duration_order.apply(items)
    slots = int(os.environ.get("BH_DOLT_SLOTS", "8"))
    items[:] = _interleave_dolt_items(items, slots)


def sandbox_dir(tmp_path_factory: pytest.TempPathFactory, name: str) -> Path:
    """Allocate one per-test sandbox directory in O(1) (bh-hqjpo3).

    ``mktemp(name)`` defaults to ``numbered=True``, which ``scandir``s the whole per-worker
    basetemp on every call, so each allocation costs more the more tests the worker has run.
    A unique unnumbered name never scans: the uuid keeps every test and xdist worker isolated
    (the basetemp is per-worker already) and the directory still lives under pytest's basetemp,
    so its retention policy applies unchanged.
    """
    return tmp_path_factory.mktemp(f"{name}-{uuid.uuid4().hex[:12]}", numbered=False)


@pytest.fixture
def pure_test_scope(monkeypatch, request):
    """Fail pure tests at the missing dependency with the explicit scope they must request."""
    requested_scopes = set(request.fixturenames)
    import_scopes = {
        "beadhive.config": "config_test_scope",
        "beadhive.dolt": "dolt_test_scope",
        "beadhive.plugins": "plugin_test_scope",
        "beadhive.otel": "telemetry_test_scope",
        "beadhive.run": "runtime_test_scope",
    }
    guarded_imports = {
        prefix: scope for prefix, scope in import_scopes.items() if scope not in requested_scopes
    }

    class DiagnoseOuterLayer(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            for prefix, scope in guarded_imports.items():
                if fullname.startswith(prefix):
                    raise AssertionError(
                        f"pure test imported {fullname}; request the explicit {scope} fixture"
                    )
            return None

    def refuse(action: str, scope: str):
        def fail(*_args, **_kwargs):
            raise AssertionError(f"pure test attempted {action}; request {scope}")

        return fail

    finder = DiagnoseOuterLayer()
    sys.meta_path.insert(0, finder)
    if "config_test_scope" not in requested_scopes:
        monkeypatch.setattr(
            Path, "home", refuse("operator home/config access", "config_test_scope")
        )
    if "plugin_test_scope" not in requested_scopes:
        monkeypatch.setattr(
            importlib.metadata, "entry_points", refuse("plugin discovery", "plugin_test_scope")
        )
    if "dolt_test_scope" not in requested_scopes:
        monkeypatch.setattr(
            socket, "create_connection", refuse("Dolt/network access", "dolt_test_scope")
        )
    if "runtime_test_scope" not in requested_scopes:
        monkeypatch.setattr(subprocess, "Popen", refuse("process spawn", "runtime_test_scope"))
        monkeypatch.setattr(subprocess, "run", refuse("process spawn", "runtime_test_scope"))
        monkeypatch.setattr(os, "fork", refuse("process fork", "runtime_test_scope"))
        monkeypatch.setattr(
            threading.Thread, "start", refuse("runtime thread start", "runtime_test_scope")
        )
    yield
    if finder in sys.meta_path:
        sys.meta_path.remove(finder)


@pytest.fixture
def _reject_local_runtime_thread_leaks():
    """Name the owning test when a LocalRuntime forgets to close its private loop."""
    before = {thread for thread in threading.enumerate() if thread.is_alive()}
    yield
    leaked = [
        thread
        for thread in threading.enumerate()
        if thread.is_alive() and thread not in before and thread.name == "bh-local-runtime"
    ]
    assert not leaked, "LocalRuntime leaked private event-loop thread(s); call close()"


def _pytest_tmp_root(config):
    """The `pytest-of-<user>` root holding EVERY session's numbered tmp dir, ours included.

    `config._tmp_path_factory` only exists once the tmpdir plugin has configured, which is AFTER
    this conftest at session start (measured: `AttributeError` in `pytest_configure`, present by
    `pytest_unconfigure`), so the conventional location is reconstructed when it is absent. The
    root, not our own `pytest-N` dir: the point is to see the sessions that came BEFORE."""
    factory = getattr(config, "_tmp_path_factory", None)
    if factory is not None:
        return factory.getbasetemp().parent
    if getattr(config.option, "basetemp", None):
        return Path(config.option.basetemp).parent
    return Path(tempfile.gettempdir()) / f"pytest-of-{getpass.getuser()}"


def _sweep(config, when: str) -> None:
    """Reap orphaned dolt sql-servers under the pytest tmp root, and SAY what was reaped.

    Controller-only (`workerinput` is set on an xdist worker): the sweep is a session-level
    backstop, so running it 24 times under `-n auto` would be noise, and `pytest_configure` fires
    on the controller before any worker starts. Never fatal — a backstop that can fail a run it
    exists to protect is a worse trade than the leak."""
    from harness.world import sweep_orphaned_dolt_servers

    if hasattr(config, "workerinput"):
        return
    try:
        killed = sweep_orphaned_dolt_servers(_pytest_tmp_root(config))
    except Exception as exc:  # noqa: BLE001 — see the docstring: never fatal
        print(f"dolt sweep ({when}) skipped: {type(exc).__name__}: {exc}")
        return
    if killed:
        print(f"dolt sweep ({when}): reaped {len(killed)} orphaned sql-server(s)")
        for pid, cfg in killed:
            print(f"  pid {pid} -> {cfg} (config path no longer exists)")


def pytest_configure(config):
    """Run the prior-session Dolt backstop once on the xdist controller before workers start."""
    _sweep(config, "session start")
    if not hasattr(config, "workerinput") and "BH_DOLT_SLOT_EVENTS" not in os.environ:
        path = Path(tempfile.gettempdir()) / f"bh-dolt-slot-events-{os.getpid()}.jsonl"
        os.environ["BH_DOLT_SLOT_EVENTS"] = str(path)
        config._bh_dolt_slot_events_owned = path


def pytest_unconfigure(config):
    """Run the final Dolt backstop once on the xdist controller after workers finish."""
    _sweep(config, "session end")
    owned = getattr(config, "_bh_dolt_slot_events_owned", None)
    if owned is not None:
        owned.unlink(missing_ok=True)
        os.environ.pop("BH_DOLT_SLOT_EVENTS", None)


@pytest.fixture
def _bound_concurrent_dolt_servers(request):
    """A test marked `dolt_server` holds one of `MAX_CONCURRENT_DOLT_SERVER_TESTS` run-wide slots
    for its whole duration (bh-wa3ch).

    THE MARKER IS THE DECLARATION. `-n auto` is 24 workers for 54 integration tests here, and
    before this nothing bounded how many real sql-servers they stood up at once — measured at 16
    concurrent in an unbounded fenced run, with no lock, no xdist group and no ceiling. A test
    that starts a real server says so with `pytest.mark.dolt_server` (usually file-level, in
    `pytestmark`), and this autouse fixture is where that declaration turns into a bound. Every
    other test is untouched and pays nothing — `request.node.get_closest_marker` is a dict lookup.

    Deliberately NOT `--dist loadgroup` + `xdist_group`: that bounds only a run invoked with the
    flag, so a bare `pytest -n auto` or a single-file run would be unbounded again. The slot is a
    `flock`, so it binds every invocation and the kernel frees it if a worker dies."""
    from harness.world import MAX_CONCURRENT_DOLT_SERVER_TESTS, dolt_server_slot

    if request.node.get_closest_marker("dolt_server") is None:
        yield
        return
    with dolt_server_slot(MAX_CONCURRENT_DOLT_SERVER_TESTS, request.node.nodeid):
        yield


@pytest.fixture
def _sandbox_bh_home(tmp_path_factory, monkeypatch):
    """Every test gets an isolated `BH_HOME` so `config.home()` (and its one-time
    `~/.ws` -> `~/.beadhive` migration,) can NEVER resolve to — or mutate —
    the operator's real home directory. A test that merely imports `beadhive.config`, or
    invokes the CLI via `CliRunner`, must not be able to touch real state on the machine
    running the suite. Runs before every other fixture (defined first in this module).

    Uses `tmp_path_factory` (its own tmp root) rather than the test's own `tmp_path` — several
    tests scan/assert on the exact contents of their `tmp_path` (e.g. a directory-listing test),
    and a `bh-home` subdir nested inside it would show up as unexpected stray content.

    Also seeds a minimal `config.yaml` at the default path: a handful of tests call into a
    verb that loads config without setting up their own isolation (previously harmless only
    because it silently fell through to the *real* ~/.ws/config.yaml on a dev machine that
    happens to have one — exactly the kind of hidden real-state dependency this fixture exists
    to close off). Tests that need specific config content still set their own `BH_CONFIG` /
    `config.config_path` override, which simply wins over this default."""
    home = sandbox_dir(tmp_path_factory, "bh-home")
    monkeypatch.setenv("BH_HOME", str(home))
    monkeypatch.delenv("WS_HOME", raising=False)
    # `BH_HQ_SQL_LIVENESS` outranks `hq.sql.liveness` in every process that reads it. An operator
    # shell running signed mode exports it, and it used to flow through the fence into pytest and
    # its subprocesses, flipping receiver-mode tests to signed. Tests that exercise the override
    # set it explicitly via monkeypatch after this baseline.
    monkeypatch.delenv("BH_HQ_SQL_LIVENESS", raising=False)
    # `BH_FRAME_HEARTBEAT=advisory` (transitional, bh-qlgmm) waives heartbeat freshness for every
    # process that reads it. Same leak path as above: an operator shell exporting it must not flip
    # heartbeat-required tests. Tests exercising it set it explicitly via monkeypatch afterwards.
    monkeypatch.delenv("BH_FRAME_HEARTBEAT", raising=False)
    # `BH_HQ_AUTHORITY_ENFORCE=false` (UNSUPPORTED dev-only switch, bh-6pqul) waives HQ authority
    # expiry/binding/predicates and prints a banner on every command. A dev host's unit file or
    # shell exporting it must not turn fail-closed tests green or add stderr noise.
    monkeypatch.delenv("BH_HQ_AUTHORITY_ENFORCE", raising=False)
    # `BH_HQ_AUTHORITY_MODE=trusted` (bh-mk97e) skips operator signature/expiry/binding: an
    # operator shell running a trusted factory must not turn signed fail-closed tests green.
    monkeypatch.delenv("BH_HQ_AUTHORITY_MODE", raising=False)
    # An operator shell's own HQ binding/paths (bh-7zu86) must not leak in either: tests that
    # exercise them set their own after this baseline.
    for name in (
        "BH_HQ_OPERATOR_SETTINGS",
        "BH_CONFIG",
        "WS_CONFIG",
        "BH_HQ",
        "WS_HQ",
        "BH_HUB",
        "WS_HUB",
    ):
        monkeypatch.delenv(name, raising=False)
    # `bd` loads its own global config from HOME (and XDG_CONFIG_HOME), independently of
    # Beadhive's BH_HOME. Keep a developer's global Beads configuration from changing fixture
    # behavior, particularly embedded-vs-shared-server initialization.
    # Always a per-test HOME, fenced or not (bh-1e1b9k). The fence's own HOME is ONE tmpfs shared
    # by every xdist worker, so relying on it let workers race on one ~/.dolt (bh-m3bp1q). The
    # fresh HOME would also hide uv's default cache (it lives under HOME), so pin UV_CACHE_DIR to
    # whatever the run resolved BEFORE the redirect: the fence's rebound cache when it set one,
    # otherwise the account's shared cache. uv then never re-downloads into an empty cache.
    monkeypatch.setenv("UV_CACHE_DIR", _shared_uv_cache_dir())
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    # Same reasoning for the in-image component manifest: running the suite INSIDE a Beadhive
    # image must not change what `bh setup check` does under test. Point it at a path that does
    # not exist, so live probing stays the default everywhere; the manifest tests set their own.
    monkeypatch.setenv("BH_IMAGE_MANIFEST", str(home / "absent-image-manifest.json"))
    (home / "config.yaml").write_text(
        "schema_version: 1\n"
        "providers: [github]\n"
        "managed_repos: []\n"
        "exclude:\n"
        "  orgs: []\n"
        "  repos: []\n"
        "otel:\n"
        "  enabled: false\n"
        "  protocol: grpc\n"
    )


@pytest.fixture
def real_home_guard(tmp_path_factory):
    """Fail the test if it resolves the operator's real BH_HOME, HOME, host.yaml, HQ dir or HQ
    operator settings (bh-7zu86). Autouse for host/HQ modules via the collection hook above."""
    guard = _REAL_HOME_GUARD
    guard.install()
    guard.allowed = Path(os.path.abspath(tmp_path_factory.getbasetemp()))
    guard.escapes.clear()
    try:
        yield guard
    finally:
        escapes, guard.escapes = list(guard.escapes), []
        guard.allowed = None
    if escapes:
        pytest.fail("test escaped the BH_HOME/HOME sandbox:\n  " + "\n  ".join(escapes))


@pytest.fixture
def _sandbox_claude_home(tmp_path_factory, monkeypatch):
    """Every test gets an isolated ``$BH_CLAUDE_HOME`` (bh-nvv66) — the sibling hole to
    :func:`_sandbox_bh_home`, and the one that made a test's verdict depend on the DEVELOPER.

    ``hive._is_plugin_installed`` and ``hive._known_marketplace_path`` read Claude Code's own
    registries under ``~/.claude/plugins/``. Until this fixture, both went through ``Path.home()``
    with no override, so ``bh hive ready``'s skills and agents checks answered "is the bh plugin
    installed FOR THE PERSON RUNNING THE SUITE" — and
    ``test_zero_footprint_hive_is_ready_without_repo_files`` was green only because the machine it
    was written on happened to have it. Measured: that test fails inside the bubblewrap fence
    (tmpfs HOME), and would fail identically in CI, a container, or on a fresh host.

    Seeded EMPTY, so a test observes a machine with NO plugins installed by default. That is the
    honest default — the ambient case is the unusual one — and it means a test that needs an
    install says so by writing the registry itself (see ``tests/test_hive_ready.py``), which is
    also the only way that code path gets exercised deterministically at all."""
    monkeypatch.setenv("BH_CLAUDE_HOME", str(sandbox_dir(tmp_path_factory, "claude-home")))


@pytest.fixture
def _sandbox_codex_home(tmp_path_factory, monkeypatch):
    """Every test gets an isolated ``$BH_CODEX_HOME`` (bh-n0m7n) — the Codex sibling to
    :func:`_sandbox_claude_home`. `hive._install_global_codex_sandbox_grant` and
    `hive.global_codex_grant_is_current` read/write Codex's ambient ``~/.codex/config.toml``
    (`config.codex_home()`); without this, a test exercising the global grant would read or
    write the OPERATOR's real Codex config — including its `[projects."<path>"]` trust
    records — same real-state risk bh-nvv66 closed off for Claude."""
    monkeypatch.setenv("BH_CODEX_HOME", str(sandbox_dir(tmp_path_factory, "codex-home")))


@pytest.fixture
def _sandbox_global_git_config(tmp_path_factory, monkeypatch):
    """Every test gets an isolated ``$GIT_CONFIG_GLOBAL`` (bh-ijd4) — the third sibling to
    :func:`_sandbox_bh_home` and :func:`_sandbox_workspace_root`, and the one whose absence
    would be the most damaging.

    ``git_identity`` writes the host's GLOBAL git config (``git config --global user.name`` and
    friends). Without this fixture, any test that reaches ``host_provision.provision`` or
    ``bh host identity`` would run those writes against the *operator's own* ``~/.gitconfig`` —
    silently editing the identity every commit on the machine is authored and signed with.

    ``git_identity`` is gap-fill-only, so on a fully configured machine the damage is nil and
    the suite passes either way. That is precisely why this must be a fixture and not a habit:
    the failure only appears on a machine with a PARTIAL git identity, which is exactly the
    provisioned-host case the feature exists for.

    ``GIT_CONFIG_GLOBAL`` (not ``HOME``) is the lever, because it is surgical: it redirects
    only what ``--global`` reads and writes, leaving ``~/.ssh`` probing and every other
    home-relative lookup honest. It has no identity, so a test observes a bare host by default;
    its sole seed points ``core.excludesFile`` at an empty sibling file. Git otherwise falls back
    to the operator's ``$XDG_CONFIG_HOME/git/ignore`` independently of ``GIT_CONFIG_GLOBAL``,
    making hermetic fixture setup depend on personal ignore state (bh-idn2c). A test that wants
    existing identity or excludes writes them into this isolated file itself."""
    root = sandbox_dir(tmp_path_factory, "git-global")
    cfg = root / "gitconfig"
    excludes = root / "excludes"
    excludes.write_text("")
    cfg.write_text(f"[core]\n\texcludesFile = {excludes}\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))


@pytest.fixture
def _sandbox_workspace_root(tmp_path_factory, monkeypatch):
    """Every test gets an isolated ``$GIT_WORKSPACE`` (bh-myp0) — the sibling hole to
    :func:`_sandbox_bh_home`, and the more expensive one.

    ``identity.workspace_root()`` reads ``$GIT_WORKSPACE`` (default ``~/workspace``) and does
    NOT consult config. So ``metadata.refresh``, which recomputes "the full on-disk fleet" from
    that root, walked the operator's REAL workspace on every test that reached it — even with
    ``managed_repos: []``. Profiling one ``runner.invoke(app, ["doctor"])`` found 84 ×
    ``safety.scan`` taking 26s against 125 real repos on the dev machine that surfaced this.

    Three things wrong with that, only one of which is speed:

    * the suite did real (read-only) git work inside repos that have nothing to do with it —
      exactly what ``_sandbox_bh_home`` exists to prevent, one env var over;
    * runtime scaled with the *developer's* repo count, so CI with an empty workspace ran fast
      and the problem stayed invisible;
    * results were not reproducible between machines.

    Tests needing a populated workspace still build one and point at it — via their own
    ``monkeypatch.setenv``/``registry.workspace_root`` override, which runs after this autouse
    default and simply wins, the same way ``BH_CONFIG`` overrides the seeded config above."""
    root = sandbox_dir(tmp_path_factory, "git-workspace")
    monkeypatch.setenv("GIT_WORKSPACE", str(root))


@pytest.fixture
def _sandbox_worktree_root_override(monkeypatch):
    """Do not let the operator's worktree transport override enter a test.

    A gate launched from a non-default persistent root legitimately carries ``BH_WORKTREES`` so
    ``bh work check`` can locate its target.  That parent-only locator used to flow into pytest,
    outrank every test's legacy ``WS_WORKTREES`` sandbox, and route hundreds of fake lifecycle
    operations back to the operator's real root.  Individual tests remain free to set either
    spelling after this autouse baseline.
    """
    monkeypatch.delenv("BH_WORKTREES", raising=False)
    monkeypatch.delenv("WS_WORKTREES", raising=False)
    # bh-xzsdf: the suite's roots live under pytest's tmp_path, which is tmpfs on many hosts.
    # The RAM-backed-root refusal is production policy; the dedicated tests in
    # test_config_worktrees.py unset this to exercise it.
    monkeypatch.setenv("BH_WORKTREES_ALLOW_TMPFS", "1")


@pytest.fixture
def _sandbox_validation_host(tmp_path_factory, monkeypatch):
    """Give every test its own simulated validation host and admission semaphore.

    A clean-checkout gate legitimately holds a permit from the operator host while it runs this
    suite. Tests that exercise the real CLI must not contend with that outer permit: their host is
    a fixture, just like their BH_HOME, workspace, Git config, and shared Dolt server. Child
    processes inherit this per-test root, so real contention and owner-death tests still exercise
    production flock behavior inside their sandbox. Tests needing a particular root or capacity
    may explicitly override either variable after this baseline.
    """
    root = sandbox_dir(tmp_path_factory, "validation-host")
    monkeypatch.setenv("BH_VALIDATION_SLOT_ROOT", str(root))
    monkeypatch.delenv("BH_VALIDATION_SLOTS", raising=False)
    # The simulated host's admission must not wait on the real host's MemAvailable (bh-jg7fy):
    # the gate running this suite was already admitted against it.  Floor tests fake meminfo.
    monkeypatch.setenv("BH_VALIDATION_MEMORY_FLOOR", "0")
    monkeypatch.delenv("BH_VALIDATION_MEMORY", raising=False)
    # Likewise the free-disk floor (bh-0mif2a): never read the real disks; floor tests inject one.
    monkeypatch.setenv("BH_VALIDATION_DISK_FLOOR", "0")
    # And never run `uv cache clean` against the real cache (bh-kybeap).
    monkeypatch.setenv("BH_VALIDATION_UV_RECLAIM", "0")


@pytest.fixture
def _fresh_bd_version_memo():
    """`dolt_health._local_bd_version_string` is memoized for the process (bh-i6e5g: `bh doctor`
    spawned `bd --version` 12 times per run, 1.30 s of pure repetition). A process-lifetime memo
    is a shared mutable in a test *process*, so it is cleared per test — same argument as
    `_unsealed_ledger` below."""
    from beadhive import dolt_health

    memo = dolt_health._local_bd_version_string
    memo.cache_clear()
    yield
    # Clear the object this fixture observed even when the test replaces the module attribute.
    # The explicit monkeypatch fixture now outlives this concern scope by dependency, unlike the
    # former independent autouse ordering.
    memo.cache_clear()


@pytest.fixture
def _fresh_tenure_cache_memo():
    """`hq_tenure_cache` memoizes records and live snapshots per process, keyed by SQL binding
    (bh-ofszz). Its file lives under the per-test BH_HOME, but the memo outlives the test: a
    later test that reaches a binding with the same key would be served the earlier test's
    snapshot. Cleared per test, like the other process-lifetime caches here."""
    from beadhive import hq_tenure_cache

    hq_tenure_cache.reset()
    yield
    hq_tenure_cache.reset()


@pytest.fixture
def _clear_git_fact_caches():
    """Every test starts with the process-lifetime git-fact caches EMPTY (bh-z31lc).

    `identity.workspace_identity` and `gitauth._get_regexp` are `lru_cache`d because they fork
    git to read a fact that cannot change while one CLI verb runs. A test PROCESS is not one
    verb: it runs hundreds, each with its own monkeypatched `run` and its own tmp_path. Without
    this, a value cached under one test's fake git is served to the next test — which is not a
    hypothetical, it is how this fixture got written (two `test_gitauth` tests passed alone and
    failed in file order).

    Cleared here rather than in each test: the hazard belongs to the cache, not to whichever
    test happens to trip over it next.
    """
    from beadhive import gitauth, identity

    workspace_identity = identity.workspace_identity
    get_regexp = gitauth._get_regexp
    workspace_identity.cache_clear()
    get_regexp.cache_clear()
    yield
    workspace_identity.cache_clear()
    get_regexp.cache_clear()


@pytest.fixture
def _unsealed_ledger(monkeypatch):
    """Every test starts with the verdict ledger UNSEALED (bh-ku9n9.8).

    `validation_ledger.seal_subset_run` latches a process-global for the life of the process on
    purpose — a converged result must never become an attestation, and an un-clearable flag is
    what makes that structural rather than a convention. In a test *process* that is a shared
    mutable: one test that converges would otherwise silently stop every later test on the same
    xdist worker from recording a verdict, and which tests those are depends on the shard. So the
    latch is reset per test here, in the one place a reset is legitimate, rather than by giving
    production code a clear-the-seal function that exists only for tests."""
    from beadhive import validation_ledger

    monkeypatch.setattr(validation_ledger, "_SEALED", False)


@pytest.fixture
def _sandbox_shared_server(tmp_path_factory, monkeypatch):
    """Every test gets an isolated dolt shared-server target — the sibling hole to
    `_sandbox_bh_home`/`_sandbox_workspace_root` above, opened by bh-areg.7: a freshly-minted
    hive now defaults to `bd init --shared-server` / `bd bootstrap` with
    `BEADS_DOLT_SHARED_SERVER=1`, and bd resolves `BEADS_SHARED_SERVER_DIR`/
    `BEADS_DOLT_SERVER_PORT` from the ambient environment when unset — defaulting to
    `~/.beads/shared-server/` at the fixed port 3308, the OPERATOR'S REAL fleet server.
    Without this, any test that runs a real `bd init --shared-server`/`bd bootstrap` (e.g.
    `test_onboard_dag.py`, `test_hive_*.py` — hermetic in every OTHER respect, but never
    isolated from bd's own shared-server resolution before this bead added it) would connect
    to that real server and leave scratch databases on it — measured, not hypothetical: this
    is exactly what happened during this bead's own review cycle.

    A fresh reserved port per test also means concurrent `-n auto` workers, and a test run
    alongside a real fleet server already listening on 3308, never collide. Tests that need
    their OWN specific shared-server instance (the real-bd `integration` suite) still set
    their own `isolated_shared_server`-style fixture, which simply overrides this default the
    same way `BH_CONFIG` overrides `_sandbox_bh_home`'s seeded config."""
    from harness.world import free_port, reap_dolt_server, release_port

    port = free_port()
    shared = sandbox_dir(tmp_path_factory, "bh-shared-server")
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(shared))
    monkeypatch.setenv("BEADS_DOLT_SERVER_PORT", str(port))
    yield
    # Isolating the TARGET is only half of it (bh-cbou): a test that actually starts a server
    # here leaves it running, holding this port and this tmpdir after pytest deletes the dir
    # underneath it. Reaped for EVERY test, not just the real-bd ones, because this fixture is
    # autouse and so is the exposure — most tests never start one and the reap is then a no-op
    # statfile check. A finalizer, not a happy-path call, so a failing or interrupted test
    # cleans up too.
    reap_dolt_server(shared)
    release_port(port)


@pytest.fixture
def _sandbox_dolt_root(tmp_path_factory, monkeypatch):
    """Every test gets its OWN Dolt root with an identity seeded in it (bh-m3bp1q).

    bd and dolt keep their global config at ``$DOLT_ROOT_PATH/.dolt/config_global.json`` (default
    ``$HOME``). Under ``scripts/hermetic.sh`` every xdist worker shares ONE tmpfs ``$HOME``, so
    that file is shared mutable state across workers. The 0.45.0 attest failure ("empty ident
    name not allowed" from ``bd init``) is consistent with a race on it, but the exact
    interleaving is UNCONFIRMED: bd writes the identity only when ``user.name`` is missing, and
    no torn read was reproduced. The likelier shape is a first-writer clobber while the file is
    missing (embedded bd creating ``{}`` racing ``dolt config --add user.name``). Isolation is
    the fix regardless of which: a private, pre-seeded root. A test that needs its own root
    overrides ``DOLT_ROOT_PATH`` after this fixture."""
    root = seed_dolt_root(sandbox_dir(tmp_path_factory, "bh-dolt-root"))
    monkeypatch.setenv("DOLT_ROOT_PATH", str(root))


@pytest.fixture
def _telemetry_neutral_env(monkeypatch):
    """Scrub telemetry config from the process env for every test so results never depend on — nor
    are skewed by — the operator's otel setup. Without this, a parent ``ws`` running the suite as
    its clean-checkout validation leaks ``OTEL_EXPORTER_OTLP_ENDPOINT`` (the worktree overlay /
    self-heal endpoint) into the child, and any test reading the otel endpoint (e.g. doctor's
    observability section) would see the ambient value instead of its expected default/config one.
    Suite-wide hermeticity replaces per-test ``delenv`` scrubbing; tests that need a telemetry var
    set it explicitly via ``monkeypatch`` (which runs after this autouse fixture).

    Also reset otel's process-global ``_initialized`` state: a test that calls ``otel.init()``
    without tearing down would otherwise leak ``_initialized=True`` into later tests, making the
    otel-off no-op tests (which assume the default off state) fail only in the full suite."""
    from beadhive import otel

    for key in list(os.environ):
        if key.startswith("OTEL_") or key in ("WS_OBSERVALOOP_PROFILE", "BH_OBSERVALOOP_PROFILE"):
            monkeypatch.delenv(key, raising=False)
    otel.shutdown()  # reset any _initialized state leaked from a prior test
    # Bypass the setup gate for all tests unless they explicitly clear this env var.
    # test_setup.py tests that exercise the gate use monkeypatch.delenv to remove it.
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    monkeypatch.delenv("WS_SKIP_SETUP_CHECK", raising=False)


@pytest.fixture
def _logging_pipeline_keeps_caplogs_handler():
    """Stop ``log.configure()``'s one-time root-handler wipe from eating pytest's ``caplog``.

    ``log.configure()`` ends with ``root.handlers.clear()`` before installing bh's own handler,
    and runs **once per process** behind the ``log._configured`` guard. pytest's ``caplog``
    works by putting a ``LogCaptureHandler`` on that same root logger. So whichever test happens
    to be the first in its worker process to emit a bh diagnostic has its capture handler
    removed mid-test and sees ``caplog.records == []`` — while the record itself is plainly
    visible in that test's captured stderr.

    The failure is invisible until suite *composition* changes, because "which test is first"
    is decided by pytest-randomly's seed and xdist's distribution, not by anything in the test.
    It surfaced when bh-7daa6.6 added a test module and shifted the split; before that the two
    ``test_config.py`` schema-version tests happened to always land behind something that had
    already logged.

    Same class of process-global leak as ``_telemetry_neutral_env``'s ``otel.shutdown()`` above
    — and ``log.configure()``'s own docstring records a previous round of it (bh-lbcf, the
    pinned-stderr bug that "made a full-suite run fail a test that passed alone, because alone
    it *was* the first"). Fixed the same way: neutralize it per test rather than let suite
    composition decide.

    Done here rather than in ``pytest_configure`` deliberately: ``configure()`` reads bh config,
    and at ``pytest_configure`` time the ``BH_HOME`` sandbox above is not yet in place, so
    warming up there would read the operator's real ``config.yaml`` — precisely the real-state
    dependency this module exists to close off.

    The teardown closes the opposite leak (bh-518dc): a test that re-points the pipeline with
    ``log.configure(stream=buf)`` (``test_error_boundaries``' ``_log_buf``, among others) left
    bh's root handler pinned to that test's dead ``StringIO`` for the rest of the worker. Every
    later CLI diagnostic then vanished instead of reaching ``sys.stderr`` — and with it the
    per-record flush that pushed anything already buffered there (the TRUSTED banner, which
    ``emit_banner`` prints without flushing) out ahead of the command's stdout. Under CliRunner
    the banner then surfaced *after* the JSON line, so
    ``test_git_mode_command_raise_learn_join_cordon_and_keyless_raise`` failed only when such a
    test shared its xdist worker. Whatever a test does to bh's handlers, root level, or structlog
    configuration is put back to the pipeline it was handed.
    """
    import logging

    import structlog

    from beadhive import log

    root = logging.getLogger()
    before = list(root.handlers)
    log.get_logger("conftest-warmup")  # triggers the one-time configure(), if it has not run
    for handler in before:
        # Re-seat whatever the wipe took (pytest's, on the first test through here in a worker).
        # bh's own handler stays exactly where configure() put it — this restores, never reorders.
        if handler not in root.handlers:
            root.addHandler(handler)

    def owned(handler):
        return type(handler).__module__ == log.__name__

    pipeline = [handler for handler in root.handlers if owned(handler)]
    level = root.level
    structlog_config = structlog.get_config()
    configured = log._configured
    yield
    for handler in [h for h in root.handlers if owned(h) and h not in pipeline]:
        root.removeHandler(handler)
        handler.close()
    for index, handler in enumerate(pipeline):
        if handler not in root.handlers:
            root.handlers.insert(index, handler)
    root.setLevel(level)
    structlog.configure(**structlog_config)
    log._configured = configured


@pytest.fixture
def config_test_scope(_sandbox_bh_home, _fresh_tenure_cache_memo):
    """Request isolated Beadhive configuration and setup-check defaults."""


@pytest.fixture
def identity_test_scope(
    _sandbox_global_git_config,
    _sandbox_workspace_root,
    _clear_git_fact_caches,
):
    """Request isolated Git identity, workspace discovery, and identity caches."""


@pytest.fixture
def dolt_test_scope(
    _bound_concurrent_dolt_servers,
    _fresh_bd_version_memo,
    _sandbox_shared_server,
    _sandbox_dolt_root,
):
    """Request isolated and bounded Dolt access with deterministic cleanup."""


@pytest.fixture
def validation_test_scope(_sandbox_validation_host, _unsealed_ledger):
    """Request an isolated validation host and fresh attestation latch."""


@pytest.fixture
def telemetry_test_scope(_telemetry_neutral_env):
    """Request a neutral telemetry environment and process-global state."""


@pytest.fixture
def _finish_metadata_reloads(config_test_scope, monkeypatch):
    """Finish this test's real reload threads before restoring its config sandbox."""
    from time import monotonic

    from beadhive import metadata

    spawned = []
    original = metadata._spawn_reload

    def tracked(cfg, keys):
        thread = original(cfg, keys)
        spawned.append(thread)
        return thread

    monkeypatch.setattr(metadata, "_spawn_reload", tracked)
    yield
    deadline = monotonic() + 15
    for thread in spawned:
        thread.join(timeout=max(0, deadline - monotonic()))
    assert not any(thread.is_alive() for thread in spawned), (
        "metadata reload outlived its test sandbox after the 15-second cleanup deadline"
    )


@pytest.fixture
def runtime_test_scope(
    config_test_scope,
    _finish_metadata_reloads,
    _reject_local_runtime_thread_leaks,
    _sandbox_worktree_root_override,
    _logging_pipeline_keeps_caplogs_handler,
):
    """Request runtime leak checks, transport overrides, and logging capture isolation."""


@pytest.fixture
def plugin_test_scope(_sandbox_claude_home, _sandbox_codex_home):
    """Request empty, isolated Claude and Codex plugin registries."""


@pytest.fixture
def legacy_stateful_test_scope(
    config_test_scope,
    identity_test_scope,
    dolt_test_scope,
    validation_test_scope,
    telemetry_test_scope,
    runtime_test_scope,
    plugin_test_scope,
):
    """Compatibility scope for inventoried tests not yet graduated to pure unit scope."""


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    """A World, with its shared-server target reaped afterwards.

    The reap is normally a no-op statfile check twice over: a World inherits
    `_sandbox_shared_server`'s dir when that autouse fixture supplied one, and that fixture
    reaps it too. It matters for the case where a World minted its own (no autouse fixture in
    play) — a test that started a real dolt server would otherwise leave it holding a port and
    a tmpdir pytest has already deleted, the exact leak bh-cbou measured at 16 stray servers.
    """
    from harness.world import World, reap_dolt_server

    w = World(tmp_path, monkeypatch)
    yield w
    reap_dolt_server(w.shared_server)


@pytest.fixture
def fake_plugin(tmp_path, monkeypatch):
    """BH_PLUGIN_DIR → a minimal plugin tree (skills/ + agents/). The bh plugin is no longer
    vendored in this repo (beadhive/claude-plugin is canonical), so tests that need a real
    skills/agents source supply their own."""
    root = tmp_path / "fake-plugin"
    (root / "skills" / "demo-skill").mkdir(parents=True)
    (root / "skills" / "demo-skill" / "SKILL.md").write_text("skill\n")
    (root / "agents").mkdir()
    (root / "agents" / "developer.md").write_text("agent\n")
    monkeypatch.setenv("BH_PLUGIN_DIR", str(root))
    return root


@pytest.fixture(scope="session")
def cluster_pool(tmp_path_factory):
    """One :class:`harness.cluster_rewind.ClusterPool` per process (so per xdist worker):
    writer-fencing clusters and composed worlds built once per composition and rewound from a
    stopped-cluster template between tests (bh-i970d). ``BH_CLUSTER_REWIND=0`` makes every
    acquisition a fresh build; ``BH_CLUSTER_REWIND_GUARD=1`` fingerprints every restore."""
    from harness.cluster_rewind import ClusterPool, build

    pool = ClusterPool(tmp_path_factory.mktemp("rewind"), build)
    yield pool
    pool.close()


def _rewound(request, pool, keyer):
    """Acquire pooled targets for one test under its Dolt slot; park (or, for a test marked
    ``cluster_destructive``, discard) every one of them at teardown -- still under the slot, so
    no pooled sql-server runs outside the test that started it."""
    from harness.world import MAX_CONCURRENT_DOLT_SERVER_TESTS, dolt_server_slot

    destructive = request.node.get_closest_marker("cluster_destructive") is not None
    guard = True if request.node.get_closest_marker("cluster_guard") is not None else None
    used: list = []

    def get(*args, **options):
        key = keyer(*args, **options)
        target = pool.acquire(key, guard=guard)
        used.append(key)
        return target

    with dolt_server_slot(MAX_CONCURRENT_DOLT_SERVER_TESTS, request.node.nodeid):
        try:
            yield get
        finally:
            for key in dict.fromkeys(used):
                pool.release(key, destructive=destructive)


@pytest.fixture
def rewound_cluster(request, cluster_pool):
    """``rewound_cluster(frames, **Cluster options)`` -> a :class:`harness.writer_fencing.
    Cluster` in its post-build state, shared by every test of that composition on this worker."""
    from harness.cluster_rewind import cluster_key

    yield from _rewound(request, cluster_pool, cluster_key)


@pytest.fixture
def rewound_world(request, cluster_pool):
    """``rewound_world(frames, **composed_world options)`` -> a composed fencing ``World`` (HQ,
    fence and guard installed) in its post-build state; see :fixture:`rewound_cluster`."""
    from harness.cluster_rewind import world_key

    yield from _rewound(request, cluster_pool, world_key)


@pytest.fixture
def rewound_custom(request, cluster_pool):
    """``rewound_custom(factory, frames, **options)`` -> the target ``factory(root, frames,
    **options)`` builds (a context manager; see :func:`harness.cluster_rewind.custom_key`), pooled
    and rewound like :fixture:`rewound_cluster` (bh-jvgj6)."""
    from harness.cluster_rewind import custom_key

    yield from _rewound(request, cluster_pool, custom_key)
