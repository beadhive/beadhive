"""The CLI claim route refuses a bd older than the atomic ``--claim`` (bh-rwjxt)."""

from __future__ import annotations

import pytest

from beadhive import bd_floor, bd_version


def _no_probe(_hive):  # a probe that must not run
    raise AssertionError("the store schema must not be probed here")


def _schema(version):
    return lambda _hive: version


@pytest.mark.parametrize(
    "line",
    [
        "bd version 1.3.4 (abc123)",
        "bd version 1.3.4",
        "bd version 1.3.4 (7ef2fd05e)",
        "bd version 1.3.10",
        "bd version 1.4.0",
        "bd version 1.4.0 (98652e20e)",
        "bd version 1.4.1",
        "bd version 1.10.0",
        "bd version 2.0.0",
    ],
)
def test_supported_release_passes_without_a_store(line):
    """The floor is the 1.3 line (never 1.4.0 globally): no hive, no probe, nothing refused."""
    bd_floor.require_atomic_claim(line)


@pytest.mark.parametrize(
    "line",
    [
        "bd version 1.2.2",
        "bd version 1.1.0",
        "bd version 0.63.3",
        "bd version 1.2.9 (abc123)",
        # The global floor is 1.3.4 (release-channels ADR, OD5): 1.3.0 to 1.3.3 are refused too.
        "bd version 1.3.0",
        "bd version 1.3.0 (abc123)",
        "bd version 1.3.3",
    ],
)
def test_old_release_is_refused_with_the_floor_in_the_message(line):
    with pytest.raises(
        bd_floor.BdTooOldError, match=r"too old.*supports bd 1\.3\.4 or newer"
    ) as caught:
        bd_floor.require_atomic_claim(line, "/hive", store_schema=_no_probe)
    assert bd_version.RELEASED_BD_ADVICE in str(caught.value)


def test_the_floor_is_the_1_3_line_and_the_migrated_store_is_the_1_4_line():
    assert bd_floor.MIN_ATOMIC_CLAIM_BD == (1, 3, 4)
    assert bd_floor.MIGRATED_STORE_SCHEMA == 74
    assert bd_floor.MIN_BD_FOR_MIGRATED_STORE == (1, 4, 0)


# The outcome table (bh-evydg6), store schema x bd. The channel is not an input: both toolchains
# ship the same bh, and the store decides.
@pytest.mark.parametrize(
    ("line", "schema", "refused"),
    [
        ("bd version 1.3.4 (7ef2fd05e)", 66, False),  # rows 1, 2: a 1.3.x bd on a v66 store works
        ("bd version 1.3.10", 66, False),
        ("bd version 1.3.4 (7ef2fd05e)", 74, True),  # rows 3, 4: refused by name
        ("bd version 1.3.10", 74, True),
        ("bd version 1.3.4 (7ef2fd05e)", 75, True),  # a store past v74 is as unreadable
        ("bd version 1.4.0 (98652e20e)", 74, False),  # rows 5, 6
        ("bd version 1.4.1", 74, False),
        ("bd version 1.4.0 (98652e20e)", 66, False),  # row 7: bd's own refusal stands, bh allows
        ("bd version 1.3.4 (7ef2fd05e)", None, False),  # row 8: unprobeable, cannot judge
    ],
)
def test_the_store_decides_whether_a_1_3_bd_may_claim(line, schema, refused):
    if refused:
        with pytest.raises(bd_floor.BdTooOldError) as caught:
            bd_floor.require_atomic_claim(line, "/hive", store_schema=_schema(schema))
        message = str(caught.value)
        shown = line.split()[2]
        # names the bd, the store schema, the minimum bd and the advice
        assert f"bd {shown}" in message
        assert f"schema v{schema}" in message
        assert "minimum bd for this store is 1.4.0" in message
        # bh-qnsuoj: a user already on 1.3.4 is told 1.4.0 or newer, never "a released bd 1.3.x"
        assert message.endswith("Upgrade to bd 1.4.0 or newer.")
        assert "1.3.x" in message and "released bd 1.3.x" not in message
    else:
        bd_floor.require_atomic_claim(line, "/hive", store_schema=_schema(schema))


@pytest.mark.parametrize(
    "line", ["bd version 1.4.0 (98652e20e)", "bd version 1.4.2", "bd version 1.3.4 (dev)", ""]
)
def test_the_store_is_only_probed_for_a_tagged_release_below_1_4(line):
    """Cost and rule: a 1.4+ bd opens a v74 store, and an untagged bd cannot be judged."""
    bd_floor.require_atomic_claim(line, "/hive", store_schema=_no_probe)


def test_no_hive_means_no_probe():
    bd_floor.require_atomic_claim("bd version 1.3.4 (7ef2fd05e)", None, store_schema=_no_probe)


def test_an_unreadable_store_is_not_judged(monkeypatch, tmp_path):
    from beadhive import dolt_health

    def broken(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(dolt_health, "probe_raw_schema_version", broken)
    assert bd_floor._store_schema(tmp_path) is None
    bd_floor.require_atomic_claim("bd version 1.3.4 (7ef2fd05e)", tmp_path)


def test_the_default_probe_reads_the_hives_real_schema_version(monkeypatch, tmp_path):
    from beadhive import dolt_health, store_locator

    seen = {}

    def probe(hive, *, dolt_mode):
        seen["call"] = (hive, dolt_mode)
        return dolt_health.SchemaProbeResult(74, "fake")

    monkeypatch.setattr(dolt_health, "probe_raw_schema_version", probe)
    monkeypatch.setattr(store_locator, "dolt_mode", lambda hive: "server")
    with pytest.raises(bd_floor.BdTooOldError, match=r"schema v74"):
        bd_floor.require_atomic_claim("bd version 1.3.4 (7ef2fd05e)", tmp_path)
    assert seen["call"] == (tmp_path, "server")


@pytest.mark.parametrize(
    "line",
    [
        "",
        None,
        "bd version HEAD-af076b6",
        "garbage",
        "bd version 1.3.0 (dev)",
        "bd version 1.1.0 (dev)",
        "bd version 1.3.0-rc.1",
        "bd version 1.2.0-rc.2",
        "bd version 1.2.0 (HEAD-af076b6)",
        "bd version 1.2.0.dev0",
    ],
)
def test_unjudgeable_version_is_allowed(line, monkeypatch):
    from beadhive import dolt_health

    monkeypatch.setattr(dolt_health, "_local_bd_version_string", lambda: line)
    bd_floor.require_atomic_claim(line)
    bd_floor.require_atomic_claim()


def test_guarded_lease_refuses_an_old_bd_before_the_claim_write(monkeypatch, tmp_path):
    from beadhive import frame_eligibility, work_lifecycle

    class Leases:
        called = False

        def acquire(self, bead, *, actor):
            Leases.called = True

    monkeypatch.setattr(frame_eligibility, "require_intake", lambda **k: None)
    from beadhive import dolt_health

    monkeypatch.setattr(dolt_health, "_local_bd_version_string", lambda: "bd version 1.2.0")
    with pytest.raises(bd_floor.BdTooOldError):
        work_lifecycle.GuardedFrameLease(Leases(), tmp_path).acquire("bh-1", actor="dev/a")
    assert Leases.called is False


def test_guarded_lease_refuses_a_1_3_bd_on_a_migrated_store_before_the_claim_write(
    monkeypatch, tmp_path
):
    from beadhive import dolt_health, frame_eligibility, store_locator, work_lifecycle

    class Leases:
        called = False

        def acquire(self, bead, *, actor):
            Leases.called = True

    monkeypatch.setattr(frame_eligibility, "require_intake", lambda **k: None)
    monkeypatch.setattr(dolt_health, "_local_bd_version_string", lambda: "bd version 1.3.4 (x)")
    monkeypatch.setattr(store_locator, "dolt_mode", lambda hive: "server")
    schema = {"v": 74}
    monkeypatch.setattr(
        dolt_health,
        "probe_raw_schema_version",
        lambda hive, *, dolt_mode: dolt_health.SchemaProbeResult(schema["v"], "fake"),
    )
    lease = work_lifecycle.GuardedFrameLease(Leases(), tmp_path)
    with pytest.raises(bd_floor.BdTooOldError, match=r"schema v74"):
        lease.acquire("bh-1", actor="dev/a")
    assert Leases.called is False

    schema["v"] = 66  # the same bd on an unmigrated store claims normally
    lease.acquire("bh-1", actor="dev/a")
    assert Leases.called is True


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("bd version 1.3.0", (1, 3, 0)),
        ("bd version 1.3.0 (abc123)", (1, 3, 0)),
        ("bd version 1.3.0 (dev)", None),
        ("bd version 1.3.0-rc.1", None),
        ("bd version 1.3.0 (rc1)", None),
        ("bd version HEAD-af076b6", None),
        ("bd version 1.3", None),
        ("", None),
        (None, None),
    ],
)
def test_shared_parse_rule_matches_setup(line, expected):
    from beadhive import bd_version, setup

    assert bd_version.tagged_release(line) == expected
    assert setup._bd_release_tuple(line) == expected
