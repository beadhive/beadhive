"""Hatch build hook: stamp the wire release into the wheel (bh-5mopq5).

Reads ``latest`` from ``docs/schemas/wire/index.json`` at build time (never a hard-coded value)
and ships it as ``beadhive/wire_release.json``; see :mod:`beadhive.wire_release`. A build from
a tree whose ``latest`` is missing or whose index is unreadable fails rather than shipping an
unstamped wheel.
"""

from __future__ import annotations

import importlib.util
import json
import tempfile
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


def _wire_release_module(root: Path):
    path = root / "src" / "beadhive" / "wire_release.py"
    spec = importlib.util.spec_from_file_location("_bh_wire_release", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WireReleaseHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        if self.target_name != "wheel":
            return
        root = Path(self.root)
        module = _wire_release_module(root)
        data = module.record_from_index(root / module.INDEX_RELATIVE)
        out = Path(tempfile.mkdtemp(prefix="bh-wire-release-")) / module.STAMP_NAME
        out.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
        build_data["force_include"][str(out)] = f"beadhive/{module.STAMP_NAME}"
