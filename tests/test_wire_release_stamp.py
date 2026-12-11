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


@pytest.mark.reads_repo(paths=["docs/schemas/wire/index.json"])
def test_record_reads_latest_from_the_live_index() -> None:
    index = json.loads(INDEX.read_text())
    got = wire_release.record_from_index(INDEX)
    assert got["wire_release"] == index["latest"]
    assert got["format_version"] == 1
    assert got["index_sha256"] == hashlib.sha256(INDEX.read_bytes()).hexdigest()
    assert got["deprecated"] is False


@pytest.mark.reads_repo(paths=["docs/schemas/wire/index.json"])
def test_record_follows_a_changed_latest(tmp_path: Path) -> None:
    index = json.loads(INDEX.read_text())
    index["releases"].append({"version": "99.0.0", "major": 99, "manifest": "v99.0.0/release.json"})
    index["latest"] = "99.0.0"
    fake = tmp_path / "index.json"
    fake.write_text(json.dumps(index))
    assert wire_release.record_from_index(fake)["wire_release"] == "99.0.0"


@pytest.mark.reads_repo(paths=["docs/schemas/wire/index.json"])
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


def _hook_instance(monkeypatch: pytest.MonkeyPatch, target: str = "wheel") -> object:
    hook_cls = _hook().WireReleaseHook
    monkeypatch.setattr(hook_cls, "root", property(lambda self: str(ROOT)))
    monkeypatch.setattr(hook_cls, "target_name", property(lambda self: target))
    return object.__new__(hook_cls)


@pytest.mark.reads_repo(paths=["docs/schemas/wire/index.json"])
def test_build_hook_stamps_the_wheel_and_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    hook = _hook_instance(monkeypatch)
    build_data: dict = {"force_include": {}}
    hook.initialize("0.0.0", build_data)
    ((source, dest),) = build_data["force_include"].items()
    assert dest == "beadhive/wire_release.json"
    assert json.loads(Path(source).read_text()) == wire_release.record_from_index(INDEX)
    hook.finalize("0.0.0", build_data, "x.whl")
    assert not Path(source).parent.exists()


def test_build_hook_leaves_editable_builds_unstamped(monkeypatch: pytest.MonkeyPatch) -> None:
    hook = _hook_instance(monkeypatch)
    build_data: dict = {"force_include": {}}
    hook.initialize("editable", build_data)
    assert build_data["force_include"] == {}
    hook.finalize("editable", build_data, "x.whl")


def test_installed_release_still_refuses_an_editable_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from beadhive import release_measurement
    from beadhive.hq_framelease_contracts import HeartbeatError

    class _Editable:
        version = "0.0.0"
        files = (Path("_beadhive.pth"), Path("beadhive-0.0.0.dist-info/METADATA"))

        def locate_file(self, item: Path) -> Path:
            return ROOT / "no-such-install" / item

    monkeypatch.setattr(
        release_measurement.importlib.metadata, "distribution", lambda n: _Editable()
    )
    with pytest.raises(HeartbeatError, match="editable installs cannot attest"):
        release_measurement.installed_release()


def test_record_names_a_latest_missing_from_releases(tmp_path: Path) -> None:
    fake = tmp_path / "index.json"
    fake.write_text(json.dumps({"latest": "9.9.9", "releases": []}))
    with pytest.raises(ValueError, match="9.9.9"):
        wire_release.record_from_index(fake)


@pytest.mark.reads_repo(paths=["docs/schemas/wire/index.json"])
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
        "import sys\n"
        "sys.argv = ['bh', '--version']\n"
        "from beadhive.cli_entrypoint import main\n"
        "try:\n"
        "    main()\n"
        "except SystemExit:\n"
        "    pass\n"
        "print('beadhive.wire_release' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    ).stdout
    assert out.strip().splitlines()[-1] == "False"
