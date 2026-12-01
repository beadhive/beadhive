"""bh-jq2d7v option (b) guest: a Python plugin compiled to a WASM component with componentize-py.

It exports the ``bh:plugin/port`` interface (``rust/host-wasm/wit/plugin.wit.md``): one
bh-plugin/1 JSON-RPC request string in, one response string out. It bundles the *same* port
code the stdio plugins serve (beadhive_worktrees' native Git manager, beadlog_sources' docs
reader) to answer one question by experiment: can today's plugins run unchanged inside a WASI
sandbox? Build (paths are the repo's package sources):

    componentize-py -d <wit dir> -w plugin componentize app -o plugin.wasm \
        -p <this dir> -p packages/beadlog-sources/src -p packages/beadlog/src \
        -p packages/beadhive-worktrees/src -p packages/beadhive-plugins/src
"""

from __future__ import annotations

import encodings
import importlib
import json
import pkgutil
import subprocess
from pathlib import Path

from wit_world import exports

from beadhive_worktrees.adapters.native_git import NativeGitWorktreeManager
from beadhive_worktrees.domain import WorktreeSpec
from beadlog_sources.docs_reader import DocsReader
from beadlog_sources.readers import ReadRequest

# componentize-py snapshots the interpreter after importing this module, so a codec the code
# looks up lazily later (``bytes.decode("utf-16-be")``) is missing unless imported here. The first
# build missed exactly that (finding recorded in the spike doc); import every codec up front.
for _codec in pkgutil.iter_modules(encodings.__path__):
    try:
        importlib.import_module(f"encodings.{_codec.name}")
    except ImportError:
        pass


def _run_git(argv, *, check=False, capture=True):
    return subprocess.run(argv, check=check, capture_output=True, text=True)


def _attempt(fn):
    try:
        return {"ok": True, "value": fn()}
    except BaseException as exc:  # noqa: BLE001 - the experiment records what fails and how
        return {"ok": False, "kind": type(exc).__name__, "message": str(exc)[:300]}


class Port(exports.Port):
    def call(self, request: str) -> str:
        msg = json.loads(request)
        method, params = msg["method"], msg.get("params") or {}
        if method == "ping":
            result = params
        elif method == "experiment/subprocess":
            result = _attempt(lambda: _run_git(["git", "--version"]).stdout)
        elif method == "experiment/worktree-create":
            spec = WorktreeSpec(Path("/repo"), "wasm-b", Path("/repo-wt"), "main", "")
            manager = NativeGitWorktreeManager(_run_git)
            result = _attempt(lambda: repr(manager.create(spec)))
        elif method == "experiment/docs-read":
            options = params.get("options", {})
            result = _attempt(
                lambda: len(list(DocsReader().read(ReadRequest(Path(params["root"]), options))))
            )
        else:
            return json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "error": {"code": -32601, "message": method},
                }
            )
        return json.dumps({"jsonrpc": "2.0", "id": msg.get("id"), "result": result})
