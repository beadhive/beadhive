"""scripts/release-parity.py: an install must measure the release its wheel folds to (bh-ppkfrd)."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import zipfile
from pathlib import Path

import pytest

from beadhive import release_measurement

ROOT = Path(__file__).resolve().parents[1]
# Loads the parity script, which loads release-manifest.py and the measurement module by path.
pytestmark = pytest.mark.reads_repo(
    paths=[
        "scripts/release-parity.py",
        "scripts/release-manifest.py",
        "src/beadhive/release_measurement.py",
    ]
)
SCRIPT = "beadhive/assets/guides/setup/scripts/preflight.sh"
FILES = {
    "beadhive/__init__.py": b"x = 1\n",
    SCRIPT: b"#!/bin/sh\necho ok\n",
    "beadhive-1.0.dist-info/METADATA": b"Name: beadhive\nVersion: 1.0\n",
}


def _script():
    spec = importlib.util.spec_from_file_location(
        "release_parity_script", ROOT / "scripts" / "release-parity.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wheel(tmp_path: Path) -> Path:
    path = tmp_path / "beadhive-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in FILES.items():
            zf.writestr(name, data)
    return path


def _install(tmp_path: Path, files: dict[str, bytes]) -> importlib.metadata.Distribution:
    site = tmp_path / "site"
    for name, data in files.items():
        target = site / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    record = "".join(f"{name},,\n" for name in files)
    (site / "beadhive-1.0.dist-info" / "RECORD").write_text(record)
    return importlib.metadata.PathDistribution(site / "beadhive-1.0.dist-info")


def _digest(distribution: importlib.metadata.Distribution) -> str:
    return release_measurement.measure_distribution(distribution)[0]


def test_an_install_of_the_wheels_bytes_is_at_parity(tmp_path: Path) -> None:
    dist = _install(tmp_path, FILES)

    expected, problems = _script().parity(_wheel(tmp_path), _digest(dist), dist)

    assert problems == []
    assert expected == release_measurement.fold_digest(FILES.items())[0]


def test_a_patched_shebang_is_named_and_fails(tmp_path: Path) -> None:
    patched = dict(FILES, **{SCRIPT: b"#!/nix/store/0000-bash-5.3p15/bin/sh\necho ok\n"})
    dist = _install(tmp_path, patched)

    _, problems = _script().parity(_wheel(tmp_path), _digest(dist), dist)

    assert problems[0].startswith("installed_release() sha256:")
    assert problems[1:] == [f"{SCRIPT}: installed bytes differ from the wheel's"]


def test_missing_and_extra_members_are_named(tmp_path: Path) -> None:
    files = {name: data for name, data in FILES.items() if name != SCRIPT}
    files["beadhive/extra.py"] = b"z = 3\n"
    dist = _install(tmp_path, files)

    _, problems = _script().parity(_wheel(tmp_path), _digest(dist), dist)

    assert problems[1:] == [
        f"{SCRIPT}: in the wheel, not installed",
        "beadhive/extra.py: installed, not in the wheel",
    ]


def test_main_reports_parity_and_divergence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wheel = _wheel(tmp_path)
    good = _install(tmp_path / "good", FILES)
    bad = _install(tmp_path / "bad", dict(FILES, **{SCRIPT: b"#!/bin/bash\n"}))
    metadata = release_measurement.importlib.metadata

    monkeypatch.setattr(metadata, "distribution", lambda _: good)
    assert _script().main(["--label", "packages.latest", str(wheel)]) == 0
    assert capsys.readouterr().out.startswith("packages.latest: installed_release() sha256:")

    monkeypatch.setattr(metadata, "distribution", lambda _: bad)
    assert _script().main(["--label", "packages.latest", str(wheel)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("packages.latest: measures a different release than " + wheel.name)
    assert f"{SCRIPT}: installed bytes differ from the wheel's" in err
