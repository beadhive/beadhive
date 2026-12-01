"""Hatch build hook: stamp the wire release into the wheel (bh-5mopq5).

Reads ``latest`` from ``docs/schemas/wire/index.json`` at build time (never a hard-coded value)
and ships it as ``beadhive/wire_release.json``; see :mod:`beadhive.wire_release`. A build from
a tree whose ``latest`` is missing or whose index is unreadable fails rather than shipping an
unstamped wheel.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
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

    _staging: Path | None = None

    def initialize(self, version: str, build_data: dict) -> None:
        # Hatchling builds an editable install as target "wheel" with version "editable"; stamping
        # it would let release_measurement.installed_release() attest an editable tree.
        if self.target_name != "wheel" or version == "editable":
            return
        root = Path(self.root)
        module = _wire_release_module(root)
        data = module.record_from_index(root / module.INDEX_RELATIVE)
        self._staging = Path(tempfile.mkdtemp(prefix="bh-wire-release-"))
        out = self._staging / module.STAMP_NAME
        out.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
        build_data["force_include"][str(out)] = f"beadhive/{module.STAMP_NAME}"

    def finalize(self, version: str, build_data: dict, artifact_path: str) -> None:
        if self._staging is not None:
            shutil.rmtree(self._staging, ignore_errors=True)
            self._staging = None
