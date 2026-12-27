"""Universal pytest registration with no environment or runtime initialization.

The watchdog is runner infrastructure and is always present.  Stateful fixtures are a
compatibility layer for the native suite: a selective sandbox opts out by excluding the
``stateful_fixtures`` module from its declared inputs.  Decide that topology here, while pytest
is importing its root conftest, so plugin hooks and xdist workers observe the same registration.
"""

from __future__ import annotations

import contextlib
import os
import uuid
from importlib.util import find_spec

import pytest

_plugins = [
    "harness.watchdog_diagnostics",
    "harness.perf_marker",
    "harness.schedule_telemetry",
    "harness.worksteal_pack",
    "harness.collection_prefilter",
    # bh-063kta: inert unless BH_DATA_READ_GUARD=report|enforce (no audit hook when off).
    "harness.data_read_guard",
]
if find_spec("stateful_fixtures") is not None:
    _plugins.append("stateful_fixtures")
pytest_plugins = tuple(_plugins)


def pytest_configure(config: pytest.Config) -> None:
    """``BH_TEST_BD`` (the bd test lane, bh-2jtgy2): make that binary the ``bd`` on PATH for this
    process and everything it spawns; unset, nothing changes. An unusable value stops the run."""
    from harness import bd_binary

    try:
        bd_binary.activate()
    except bd_binary.BdTestBinaryUnusable as exc:
        raise pytest.UsageError(str(exc)) from None


@pytest.fixture(autouse=True)
def _outer_broker_environment_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Root tests never depend on whether the outer gate ran under slots or the local engine, or
    with fail-fast: the broker's engine selector, lease, every grant variable and the caller's
    fail-fast opt-in are removed from the process (a test that needs one sets it itself)."""
    for name in list(os.environ):
        if name.startswith("BH_GRANT_") or name in {
            "BH_VALIDATION_FAIL_FAST",
            "BH_VALIDATION_BROKER_ENGINE",
            "BH_VALIDATION_LEASE",
        }:
            monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_host_path_duplicate_scan(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the duplicate-`bh` scan off the host PATH so no test depends on what is installed
    (bh-ej1845). tests/test_path_duplicates.py opts out and plants its own files."""
    if request.module.__name__.endswith("test_path_duplicates"):
        return
    from beadhive import path_duplicates

    monkeypatch.setattr(path_duplicates, "detect_on_path", lambda *a, **k: path_duplicates.Report())


@pytest.fixture(autouse=True)
def _no_host_process_version_scan(monkeypatch: pytest.MonkeyPatch, tmp_path_factory) -> None:
    """Keep the stale-process scan (bh-3n5p1h) off this host's real units, process records and
    HQ: ``bh doctor`` / ``bh host eligible`` and a fleet ``config set`` read none of them in a
    test. Records follow ``BH_HOME`` when a test sets it; tests of the scan pass their own dirs."""
    from pathlib import Path

    from beadhive import fleet_reader_guard, process_versions

    # Unnumbered unique name: a numbered mktemp scans the whole per-worker basetemp (bh-hqjpo3).
    scratch = tmp_path_factory.mktemp(f"process-versions-{uuid.uuid4().hex[:12]}", numbered=False)
    monkeypatch.setattr(process_versions, "_systemd_dir", lambda: scratch / "systemd")
    monkeypatch.setattr(process_versions, "_launchd_dir", lambda: scratch / "LaunchAgents")
    monkeypatch.setattr(process_versions, "_system_dir", lambda: scratch / "system")
    monkeypatch.setattr(
        process_versions,
        "_default_home",
        lambda: Path(os.environ["BH_HOME"]) if os.environ.get("BH_HOME") else scratch / "home",
    )
    monkeypatch.setattr(fleet_reader_guard, "fleet_readers", lambda: [])
    monkeypatch.setattr(fleet_reader_guard, "switches", lambda: [])


#: The modules that test remembered config validation (bh-kynhns). Each declares that it reads
#: ``src/beadhive/**``.
_REMEMBERED_VALIDATION_MODULES = ("test_config_load_cache", "test_config_validation_verdicts")


@pytest.fixture(autouse=True)
def _remembered_config_validation_off(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A config load on a trusted host would otherwise hash every loaded ``beadhive`` source to
    key the passes it remembers (bh-ggqwql): each such test would read ``src/beadhive/**`` as
    data, and declaring that would select it on every source change. Every check runs instead,
    as on a signed host."""
    if request.module.__name__.rpartition(".")[2] in _REMEMBERED_VALIDATION_MODULES:
        return
    from beadhive.modules.config.adapters import validation_verdicts

    monkeypatch.setattr(
        validation_verdicts, "remembering", lambda *a, **k: contextlib.nullcontext()
    )


_DOCTOR_MODULES = ("test_doctor", "test_machine_json", "test_mcp_doctor_resource")


@pytest.fixture(autouse=True)
def _doctor_plugin_root_off_the_checkout(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path_factory
) -> None:
    """Doctor tests never read the checkout's gitignored ``.mcp.json`` (bh-vk36yr): the plugin
    root falls back to the source checkout, so a primary checkout's local file would be read.
    ``BH_PLUGIN_DIR`` points it at an empty scratch directory, so results are identical with and
    without a local ``.mcp.json``. A test that sets ``BH_PLUGIN_DIR`` itself overrides this."""
    if not request.module.__name__.rpartition(".")[2].startswith(_DOCTOR_MODULES):
        return
    monkeypatch.setenv(
        "BH_PLUGIN_DIR", str(tmp_path_factory.mktemp("doctor-plugin-root", numbered=True))
    )


@pytest.fixture(autouse=True)
def _conformance_remeasure_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hives-ready remeasure (bh-7akxs) never retries or waits in a test by default; a test of
    the retry sets the env itself and injects a fake sleeper."""
    monkeypatch.setenv("BH_CONFORMANCE_RETRIES", "0")
    monkeypatch.setenv("BH_CONFORMANCE_RETRY_DELAY", "0")


@pytest.fixture(autouse=True)
def _uv_reclaim_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test, and no child a test starts, runs a real ``uv cache clean`` from admission
    (bh-55z75u.3): a clean racing the suite's own uv users breaks them. Tests of the reclaim
    remove this and inject a runner, a scratch cache and a scratch slot root."""
    monkeypatch.setenv("BH_VALIDATION_UV_RECLAIM", "0")


_CWD_BEFORE = pytest.StashKey[str]()


def check_cwd_unchanged(before: str) -> str | None:
    """Restore the process cwd to ``before`` and return a message when a test had changed it
    (bh-df0ni0.4). Restoring first keeps one leak from cascading into every later test."""
    try:
        after = os.getcwd()
    except FileNotFoundError:
        after = "<deleted directory>"
    if after == before:
        return None
    os.chdir(before)
    return f"test leaked a changed cwd: {before} -> {after} (use monkeypatch.chdir)"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item):
    """Record the cwd before any fixture runs, so a leak is judged after every fixture (a
    ``monkeypatch.chdir`` included) has torn down, whatever the fixture ordering."""
    item.stash[_CWD_BEFORE] = os.getcwd()
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem):
    """Fail the test that leaves the process cwd changed, so a leak cannot surface later as an
    unrelated cwd-relative failure in the same xdist worker."""
    try:
        return (yield)
    finally:
        before = item.stash.get(_CWD_BEFORE, None)
        leak = check_cwd_unchanged(before) if before else None
        if leak:
            pytest.fail(leak, pytrace=False)


@pytest.fixture
def tmp_cwd(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Make the test's ``tmp_path`` the process cwd (bh-xma5bg) and return it.

    pytest starts in the checkout, so anything that inherits the cwd works on the operator's
    real clone: product ``git`` run without ``cwd=``/``-C``, and every child started without a
    cwd (``bh``, ``python -m beadhive``, the validation and seat watchdogs). ``World`` and
    ``test_work``'s ``hive`` pin their own temp tree; a module whose tests start such children
    from a bare ``tmp_path`` requests this (usually through a module autouse fixture)."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture(scope="session")
def _outbox_state_home(tmp_path_factory: pytest.TempPathFactory):
    return tmp_path_factory.mktemp("xdg-state")


@pytest.fixture(autouse=True)
def _outbox_pacer_off_the_wall_clock(monkeypatch: pytest.MonkeyPatch, _outbox_state_home) -> None:
    """The outbox write pacer (bh-eqtxv) never waits on real time or writes the real host-level
    ledger in a test: ``XDG_STATE_HOME`` points at a scratch directory, and the pacing seam
    (``beadhive.outbox_pacing``, a standard-library module, so patching it costs nothing) gives
    fake clocks over a fresh memory ledger, whether or not the composition root is imported yet.
    A test of the real runtime or of the file ledger uses its own."""
    monkeypatch.setenv("XDG_STATE_HOME", str(_outbox_state_home))
    from beadhive import outbox_pacing

    built: list = []  # one fake host per test, shared by its commands

    def fake_runtime():
        # imported only when a pacer is built, so no test loads the intake module through here
        if not built:
            from beadhive.testing.intake.pacing import FakePacerClock, MemoryWriteLedger

            clock, ledger = FakePacerClock(), MemoryWriteLedger()
            built.append(
                outbox_pacing.PacingRuntime(
                    clock.monotonic, clock.wall, clock.wait, lambda _host: ledger
                )
            )
        return built[0]

    monkeypatch.setattr(outbox_pacing, "runtime", fake_runtime)


#: The signed-HQ backend fixture (real SSH-signed pre-receive guard, git broker process and frame
#: sandbox). The process boundary is what its tests prove, so they run in the integration lane
#: (bh-100df). Matched by defining module, since ``backend`` is also a parametrize name elsewhere;
#: the module is imported both as ``tests.<name>`` and ``<name>``.
_SIGNED_HQ_BACKEND_MODULE = "test_hq_authority_backend"


def _requests_signed_hq_backend(item: pytest.Item) -> bool:
    info = getattr(item, "_fixtureinfo", None)
    defs = info.name2fixturedefs.get("backend") if info is not None else None
    if not defs:
        return False
    module = getattr(defs[-1].func, "__module__", "")
    return module.rpartition(".")[2] == _SIGNED_HQ_BACKEND_MODULE


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if _requests_signed_hq_backend(item):
            item.add_marker(pytest.mark.integration)
