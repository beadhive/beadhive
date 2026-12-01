"""The wheel carries the wire release it implements (bh-5mopq5).

Structure only, never a timing: the record is derived from ``latest`` in the live
``docs/schemas/wire/index.json`` (not a hard-coded release), the build hook stamps it into the
wheel's data, the installed-package reader prefers the stamp, the module path prints it, and
``bh --version`` still never loads the module.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from beadhive import wire_release

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "docs" / "schemas" / "wire" / "index.json"


def _hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "_bh_hatch_build", ROOT / "scripts" / "hatch_build.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_record_reads_latest_from_the_live_index() -> None:
    index = json.loads(INDEX.read_text())
    got = wire_release.record_from_index(INDEX)
    assert got["wire_release"] == index["latest"]
    assert got["format_version"] == 1
    assert got["index_sha256"] == hashlib.sha256(INDEX.read_bytes()).hexdigest()
    assert got["deprecated"] is False


def test_record_follows_a_changed_latest(tmp_path: Path) -> None:
    index = json.loads(INDEX.read_text())
    index["releases"].append({"version": "99.0.0", "major": 99, "manifest": "v99.0.0/release.json"})
    index["latest"] = "99.0.0"
    fake = tmp_path / "index.json"
    fake.write_text(json.dumps(index))
    assert wire_release.record_from_index(fake)["wire_release"] == "99.0.0"


def test_source_checkout_falls_back_to_the_index() -> None:
    assert wire_release.record() == wire_release.record_from_index(INDEX)


def test_stamped_file_is_preferred(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stamped = {
        "format_version": 1,
        "wire_release": "7.7.7",
        "deprecated": False,
        "index_sha256": "x",
    }
    (tmp_path / wire_release.STAMP_NAME).write_text(json.dumps(stamped))
    monkeypatch.setattr(wire_release, "__file__", str(tmp_path / "wire_release.py"))
    assert wire_release.record() == stamped


def test_build_hook_stamps_the_wheel(monkeypatch: pytest.MonkeyPatch) -> None:
    hook_cls = _hook().WireReleaseHook
    monkeypatch.setattr(hook_cls, "root", property(lambda self: str(ROOT)))
    monkeypatch.setattr(hook_cls, "target_name", property(lambda self: "wheel"))
    build_data: dict = {"force_include": {}}
    object.__new__(hook_cls).initialize("0.0.0", build_data)
    ((source, dest),) = build_data["force_include"].items()
    assert dest == "beadhive/wire_release.json"
    assert json.loads(Path(source).read_text()) == wire_release.record_from_index(INDEX)


def test_module_path_prints_one_json_object() -> None:
    out = subprocess.run(
        [sys.executable, "-m", "beadhive.wire_release"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert json.loads(out) == wire_release.record()


def test_version_fast_path_never_loads_the_stamp_module() -> None:
    code = (
        "import sys, beadhive.bootstrap.cli, beadhive.cli_entrypoint;"
        "print('beadhive.wire_release' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    ).stdout
    assert out.strip() == "False"
