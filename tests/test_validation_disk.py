"""Free-disk admission floor for validation runs (bh-0mif2a).

Every disk reading is an injected fake ``statvfs`` over paths under ``tmp_path``; the real disks
are never read and nothing is deleted.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer

from beadhive import validation_admission, validation_disk

GIB = 1024**3


def _fake(free_by_prefix: dict[str, int], default: int = 100 * GIB):
    """A statvfs whose free space is chosen by the longest matching path prefix."""

    def statvfs(path: str):
        free = default
        for prefix in sorted(free_by_prefix, key=len):
            if path.startswith(prefix):
                free = free_by_prefix[prefix]
        return SimpleNamespace(f_frsize=1, f_blocks=200 * GIB, f_bavail=free)

    return statvfs


@pytest.fixture
def paths(tmp_path: Path) -> dict[str, Path]:
    out = {name: tmp_path / name for name in validation_disk.TARGETS}
    for p in out.values():
        p.mkdir()
    return out


def test_all_above_floor_is_unchanged(paths):
    record = validation_disk.check(validation_disk.DiskSettings(), paths, statvfs=_fake({}))
    assert record["breaches"] == []
    assert {t["target"] for t in record["targets"]} == set(validation_disk.TARGETS)


@pytest.mark.parametrize("target", validation_disk.TARGETS)
def test_each_target_breach_names_path_and_free_space(paths, target):
    fake = _fake({str(paths[target]): 3 * GIB})
    with pytest.raises(validation_disk.DiskFloorBreach) as err:
        validation_disk.check(validation_disk.DiskSettings(), paths, statvfs=fake)
    message = str(err.value)
    assert target in message and str(paths[target]) in message
    assert "3.0G free" in message and "10.0G floor" in message


def test_per_target_floor_and_path_override(paths, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    policy = validation_disk.DiskSettings(
        floors={"tmpdir": "1G"}, paths={"uv_cache": str(elsewhere)}
    )
    fake = _fake({str(paths["tmpdir"]): 2 * GIB, str(elsewhere): GIB})
    with pytest.raises(validation_disk.DiskFloorBreach) as err:
        validation_disk.check(policy, paths, statvfs=fake)
    assert [b["target"] for b in err.value.record["breaches"]] == ["uv_cache"]


def test_missing_path_measures_its_existing_parent(paths, tmp_path):
    paths["worktree"] = tmp_path / "not" / "yet" / "created"
    fake = _fake({str(tmp_path): 1 * GIB})
    with pytest.raises(validation_disk.DiskFloorBreach):
        validation_disk.check(validation_disk.DiskSettings(), paths, statvfs=fake)


def test_disabled_and_zero_floor_skip(paths):
    fake = _fake({}, default=0)
    assert (
        validation_disk.check(validation_disk.DiskSettings(enabled=False), paths)["targets"] == []
    )
    assert (
        validation_disk.check(validation_disk.DiskSettings(floor="0"), paths, statvfs=fake)[
            "breaches"
        ]
        == []
    )


def test_percentage_floor_uses_filesystem_total(paths):
    fake = _fake({}, default=5 * GIB)  # 5G free of 200G total
    with pytest.raises(validation_disk.DiskFloorBreach):
        validation_disk.check(validation_disk.DiskSettings(floor="10%"), paths, statvfs=fake)


def test_settings_defaults_config_and_env(monkeypatch):
    monkeypatch.delenv("BH_VALIDATION_DISK_FLOOR", raising=False)
    assert validation_disk.settings({}).floor == "10G"
    cfg = {"work": {"validation_disk": {"floor": "2G", "floors": {"tmpdir": "1G"}}}}
    assert validation_disk.settings(cfg).floor == "2G"
    monkeypatch.setenv("BH_VALIDATION_DISK_FLOOR", "0")
    assert validation_disk.settings(cfg).floor == "0"
    monkeypatch.delenv("BH_VALIDATION_DISK_FLOOR")
    with pytest.raises(ValueError):
        validation_disk.settings({"work": {"validation_disk": {"bogus": 1}}})
    with pytest.raises(ValueError):
        validation_disk.settings({"work": {"validation_disk": {"floors": {"nope": "1G"}}}})


def _admission(monkeypatch, paths, free):
    monkeypatch.delenv("BH_VALIDATION_DISK_FLOOR", raising=False)
    monkeypatch.setenv("BH_VALIDATION_MEMORY_FLOOR", "0")
    monkeypatch.setattr(validation_disk, "default_paths", lambda cfg=None: paths)
    monkeypatch.setattr(validation_admission, "_statvfs", _fake(free))


def test_host_slot_refuses_with_exit_2_before_starting(monkeypatch, paths, tmp_path, capsys):
    _admission(monkeypatch, paths, {str(paths["uv_cache"]): 2 * GIB})
    ran = []
    with pytest.raises(typer.Exit) as err:
        with validation_admission.host_slot({}, root=tmp_path / "slots"):
            ran.append(True)
    assert err.value.exit_code == 2 and not ran
    captured = capsys.readouterr().err
    assert "validation not started" in captured and str(paths["uv_cache"]) in captured
    assert "2.0G free" in captured and "uv cache clean" in captured


def test_a_refusal_is_known_before_asking_for_a_slot(monkeypatch, paths, tmp_path, capsys):
    """bh-fb9e9r: the same words and exit code ``host_slot`` would refuse with, without waiting
    for a slot or printing them; None on an admitting host, even with every slot taken."""
    _admission(monkeypatch, paths, {str(paths["uv_cache"]): 2 * GIB})
    refusal = validation_admission.FlockHostSlots(tmp_path / "slots").refusal({})
    assert refusal is not None and refusal.exit_code == 2
    assert capsys.readouterr().err == ""
    with pytest.raises(typer.Exit):
        with validation_admission.host_slot({}, root=tmp_path / "slots"):
            pass
    assert capsys.readouterr().err.strip() == refusal.message

    _admission(monkeypatch, paths, {})
    slots = validation_admission.FlockHostSlots(tmp_path / "slots")
    with slots.host_slot({"work": {"validation_slots": 1}}):
        assert slots.refusal({"work": {"validation_slots": 1}}) is None


def test_a_setting_that_does_not_parse_is_a_refusal(monkeypatch, paths):
    _admission(monkeypatch, paths, {})
    monkeypatch.delenv("BH_VALIDATION_SLOTS", raising=False)
    refusal = validation_admission.admission_refusal({"work": {"validation_slots": "many"}})
    assert refusal is not None and "non-negative integer" in refusal.message


def test_host_slot_above_floor_admits_and_records_disk(monkeypatch, paths, tmp_path):
    _admission(monkeypatch, paths, {})
    with validation_admission.host_slot({}, root=tmp_path / "slots") as permit:
        assert permit.disk["breaches"] == []
    with validation_admission.host_slot(
        {"work": {"validation_slots": 0}}, root=tmp_path / "slots"
    ) as permit:
        assert permit.disk["breaches"] == []


def test_refuses_even_with_admission_disabled(monkeypatch, paths, tmp_path):
    _admission(monkeypatch, paths, {str(paths["tmpdir"]): GIB})
    with pytest.raises(typer.Exit) as err:
        with validation_admission.host_slot({"work": {"validation_slots": 0}}):
            pass
    assert err.value.exit_code == 2
    assert os.environ.get("BH_VALIDATION_DISK_FLOOR") is None
