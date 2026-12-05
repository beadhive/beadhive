"""bh-jq2d7v prototype plugin: the built-in native Git ``worktree.manager@1`` provider, served
out of process over bh-plugin/1.

The port object is the real ``beadhive_worktrees.NativeGitWorktreeManager``; only the process
boundary is new. Run by the host as ``<python> plugin_worktree_native.py``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from bhplugin_sdk import PluginServer, ServedCapability  # noqa: E402
from slots import WORKTREE_MANAGER_METHODS, WORKTREE_MANAGER_REF, error_to_json  # noqa: E402

from beadhive_worktrees.adapters.native_git import NativeGitWorktreeManager  # noqa: E402


def run_git(argv, *, check=False, capture=True):
    """The same shape as beadhive.worktree._run_git: run, capture text, never raise on rc."""

    return subprocess.run(argv, check=check, capture_output=True, text=True)


def build() -> PluginServer:
    manager = NativeGitWorktreeManager(run_git)
    server = PluginServer(
        plugin_id="spike-worktree-native",
        plugin_version="0.1.0",
        manifest_path=HERE / "manifests" / "spike-worktree-native.json",
    )
    server.capabilities[WORKTREE_MANAGER_REF] = ServedCapability(
        ref=WORKTREE_MANAGER_REF,
        port=manager,
        methods=WORKTREE_MANAGER_METHODS,
        attributes={
            "binds": list(manager.binds),
            "remove_releases_bindings": manager.remove_releases_bindings,
        },
        error_to_json=error_to_json,
    )
    created: list[str] = []
    server.subscriptions["spike-worktree-native.note-created"] = lambda event, context: (
        created.append(context["worktree_id"])
    )
    return server


if __name__ == "__main__":
    raise SystemExit(build().serve())
