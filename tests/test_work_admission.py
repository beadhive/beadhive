"""bh-1v6c71: opt-in memory admission for ``bh work claim`` / ``assign`` (injected readers only)."""

from __future__ import annotations

import pytest
import typer

from beadhive import validation_memory as vm
from beadhive import work, work_lifecycle
from beadhive.modules.work.domain import agent_admission as work_admission

GIB = 1024**3
TOTAL = 40 * GIB


def _refusal(policy, read):
    return work_admission.refusal(policy, read, vm.parse_size, vm._human)


def _reader(available: int, shmem: int = 0):
    return lambda: {"MemTotal": TOTAL, "MemAvailable": available, "Shmem": shmem}


def _cfg(**admission):
    return {"work": {"agent_admission": {"enabled": True, **admission}}}


def test_off_by_default_never_reads_memory():
    def boom():
        raise AssertionError("must not read meminfo when off")

    assert _refusal(work_admission.settings({}), boom) is None
    assert _refusal(work_admission.settings({"work": {}}), boom) is None


def test_below_floor_is_refused_with_the_numbers():
    policy = work_admission.settings(_cfg(floor="8G"))
    text = _refusal(policy, _reader(2 * GIB))
    assert text is not None
    assert "2.0G" in text and "8.0G" in text and "40.0G" in text


def test_above_floor_is_unchanged():
    policy = work_admission.settings(_cfg(floor="8G"))
    assert _refusal(policy, _reader(9 * GIB)) is None


def test_percentage_floor_resolves_against_total():
    policy = work_admission.settings(_cfg(floor="25%"))
    assert _refusal(policy, _reader(9 * GIB)) is not None  # 10G floor
    assert _refusal(policy, _reader(11 * GIB)) is None


def test_tmpfs_share_over_cap_is_refused_even_with_free_memory():
    policy = work_admission.settings(_cfg(floor="1G", tmpfs_max="4G"))
    text = _refusal(policy, _reader(30 * GIB, shmem=6 * GIB))
    assert text is not None and "6.0G" in text and "4.0G" in text
    assert _refusal(policy, _reader(30 * GIB, shmem=3 * GIB)) is None


def test_unreadable_meminfo_is_never_a_refusal():
    policy = work_admission.settings(_cfg(floor="8G", tmpfs_max="1G"))
    assert _refusal(policy, lambda: {}) is None


def test_floor_none_disables_the_floor():
    policy = work_admission.settings(_cfg(floor="none"))
    assert _refusal(policy, _reader(0)) is None


@pytest.mark.parametrize("verb", ["claim", "assign"])
def test_verbs_refuse_before_touching_anything(monkeypatch, capsys, verb):
    monkeypatch.setattr(
        work_lifecycle.agent_admission,
        "settings",
        lambda _cfg: work_admission.AdmissionSettings(True, "8G"),
    )
    monkeypatch.setattr(vm, "read_meminfo", _reader(GIB))
    monkeypatch.setattr(work.guard, "guard_capability", lambda *a, **k: None)
    monkeypatch.setattr(
        work.worktree, "locate", lambda *a, **k: pytest.fail("refusal must precede provisioning")
    )
    with pytest.raises(typer.Exit) as exited:
        if verb == "claim":
            work_lifecycle.claim("bh-x", "dev/a", "", "", "bh", False, False)
        else:
            work_lifecycle.assign("bh-x", "a", "dev/a", "bh", False, False)
    assert exited.value.exit_code == 1
    assert "memory admission refused" in capsys.readouterr().err
