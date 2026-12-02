"""A bh-plugin/1 plugin that serves ``worktree.manager@1`` with today's native provider.

The whole plugin is the SDK, the provider class that already serves the port in process
(``NativeGitWorktreeManager``, unchanged) and the port's description. Installed as
``<plugin root>/<id>/<executable>`` beside its ``manifest.json`` (the installer prepends the
interpreter's shebang line), it is what ``docs/CONFIGURATION.md`` calls an out-of-process plugin.

``PORT`` is imported from the host module for now: the description of ``worktree.manager@1``
has no home outside it yet (bh-yogyfo, open question).
"""

import subprocess
import sys
from pathlib import Path
from typing import Any

from beadhive.modules.worktrees.process_manager import WORKTREE_MANAGER_PORT as PORT
from beadhive_plugin_sdk import PluginServer, ServedPort, serve_stdio
from beadhive_worktrees import NativeGitWorktreeManager


def run_git(argv: list[str], *, check: bool = False, capture: bool = True) -> Any:
    del capture
    return subprocess.run(argv, check=check, capture_output=True, text=True)


def build() -> PluginServer:
    manifest = Path(__file__).resolve().parent / "manifest.json"
    return PluginServer(
        plugin_id=manifest.parent.name,
        plugin_version="1.0.0",
        manifest=manifest,
        capabilities={PORT.ref: ServedPort(PORT, NativeGitWorktreeManager(run_git))},
    )


if __name__ == "__main__":
    sys.exit(serve_stdio(build()))
