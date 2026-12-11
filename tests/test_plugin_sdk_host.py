"""A plugin built on ``beadhive-plugin-sdk``, through the product host and the P1 fixtures.

bh-yogyfo.

``tests/fixtures/plugin_sdk/worktree_native_plugin.py`` is the whole plugin: the SDK, the
unchanged ``NativeGitWorktreeManager`` and the port description. Installed under the recorded
session's id and manifest, it is replayed over real stdio against the published fixture and
discovered and bound through both gates of the product host.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from beadhive.kernel.plugins import process_policy
from beadhive.kernel.plugins.process import ProcessManifestSource
from beadhive.kernel.plugins.process_policy import ProcessSelectionError
from beadhive.kernel.plugins.versions import PLUGIN_WIRE_RELEASE
from beadhive.modules.worktrees.process_manager import process_worktree_manager
from beadhive_plugins.worktree_slots import WorktreeManager
from beadhive_worktrees import NativeGitWorktreeManager
from beadhive_worktrees.domain import WorktreeHandle, WorktreeSpec

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "tests" / "fixtures" / "plugin_sdk" / "worktree_native_plugin.py"
PLUGIN_ID = "conformance-worktree-native"
WATCHDOG = 120.0  # a hang guard, never an assertion

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs the git binary")


def _script(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


REC = _script("record_plugin_conformance")
FIXTURES = json.loads(
    (ROOT / "docs" / "schemas" / "wire" / f"v{PLUGIN_WIRE_RELEASE}" / REC.FILENAME).read_text(
        encoding="utf-8"
    )
)
SESSION = next(case for case in FIXTURES["sessions"] if case["name"] == "worktree-manager-native")


def _install(root: Path) -> Path:
    """The sample, installed as the recorded session's plugin: its manifest bytes, its id."""
    if len(sys.executable) > 100:
        pytest.skip("the interpreter path is too long for a shebang line")
    manifest = json.loads(SESSION["setup"]["manifest_text"])
    directory = root / PLUGIN_ID
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(SESSION["setup"]["manifest_text"], encoding="utf-8")
    executable = directory / manifest["runtime"]["executable"]
    executable.write_text(f"#!{sys.executable}\n{SAMPLE.read_text(encoding='utf-8')}", "utf-8")
    executable.chmod(0o755)
    (directory / "manifest.json").chmod(0o644)
    directory.chmod(0o755)
    root.chmod(0o755)
    return directory


@pytest.fixture
def plugin_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "plugins"
    _install(root)
    monkeypatch.setenv(process_policy.PLUGIN_PATH_ENV, str(root))
    monkeypatch.setenv("BH_PLUGIN_HANDSHAKE_TIMEOUT", str(WATCHDOG))  # a hang guard
    yield root
    process_policy.POOL.close_all()


def _config(**kernel: Any) -> dict[str, Any]:
    section: dict[str, Any] = {
        "allow_external_entry_points": True,
        "enabled": {PLUGIN_ID: True},
        "capability_owners": {"worktree.manager@1": PLUGIN_ID},
    }
    section.update(kernel)
    return {"plugin_kernel": section}


def test_the_sample_serves_the_unchanged_native_provider() -> None:
    spec = importlib.util.spec_from_file_location("sdk_sample", SAMPLE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    served = module.ServedPort(module.PORT, module.NativeGitWorktreeManager(module.run_git))
    assert type(served.provider) is NativeGitWorktreeManager  # no wrapper, no subclass
    assert served.ref == "worktree.manager@1"
    assert served.methods() == ["create", "attach", "remove"]


def test_the_sample_replays_the_recorded_session_over_stdio(tmp_path: Path) -> None:
    """The P1 fixture, replayed against a plugin that is the SDK and nothing of the recorder."""
    scratch = tmp_path.resolve()
    directory = _install(scratch / "plugins")
    REC.build_repository(SESSION["setup"]["repository"], scratch / "repo")
    (scratch / "worktrees").mkdir()
    process = subprocess.Popen(
        [str(directory / PLUGIN_ID)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=REC.git_env(),
        cwd=scratch,
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        channel = REC.StdioChannel(process.stdout, process.stdin)
        assert REC.replay(SESSION, channel, scratch) == []
        process.stdin.close()  # EOF after the recorded shutdown: a clean exit
        assert process.wait(timeout=WATCHDOG) == 0
    finally:
        if process.poll() is None:
            process.kill()  # the one process this test started
            process.wait()
    effects = REC._replace_strings(REC._worktree_effects(scratch), str(scratch), "${ROOT}")
    assert effects == SESSION["effects"]


def test_the_sample_is_discovered_and_bound_through_both_gates(
    plugin_root: Path, tmp_path: Path
) -> None:
    main = tmp_path / "repo"
    REC.build_repository(REC.REPOSITORY, main)
    source = ProcessManifestSource([plugin_root], frozenset({PLUGIN_ID}))
    read = source.read(allow_external=True)
    assert [d.provenance.source_name for d in read.documents] == [PLUGIN_ID]
    assert process_policy.POOL._plugins == {}  # discovery started nothing

    manager = process_worktree_manager(_config())
    assert isinstance(manager, WorktreeManager)
    spec = WorktreeSpec(main, "wt/sdk", tmp_path / "wt-sdk", "main", "sdk")
    handle = manager.create(spec)
    assert handle == WorktreeHandle.of(spec)
    assert (tmp_path / "wt-sdk").is_dir()
    assert manager.remove(handle, False).handle == handle
    assert not (tmp_path / "wt-sdk").exists()


def test_the_sample_is_not_loaded_while_either_gate_is_closed(plugin_root: Path) -> None:
    for closed in (
        {"allow_external_entry_points": False},
        {"enabled": {PLUGIN_ID: False}},
        {"enabled": {}},
    ):
        with pytest.raises(ProcessSelectionError):
            process_worktree_manager(_config(**closed))
        assert process_policy.POOL._plugins == {}  # nothing was started
