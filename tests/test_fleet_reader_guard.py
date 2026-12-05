"""bh-3n5p1h: publishing a new fleet key checks the live readers' own versions."""

from __future__ import annotations

import pytest

from beadhive import fleet_reader_guard as guard

MODE = guard.MODE_ENV


def _readers(*pairs):
    return lambda: list(pairs)


def test_reader_below_a_known_minimum_is_refused():
    verdict = guard.check(
        "work.state_push",
        publisher="0.44.3",
        readers=_readers(("unit dev.beadhive.heartbeat.plist", "0.42.5"), ("frame f1", "0.44.3")),
        environ={},
    )
    assert verdict.refusal is not None
    assert "dev.beadhive.heartbeat.plist on 0.42.5" in verdict.refusal
    assert "0.42.6" in verdict.refusal and "frame f1" not in verdict.refusal


def test_warn_mode_publishes_with_a_warning_and_off_skips():
    readers = _readers(("process heartbeat-beat", "0.42.5"))
    warned = guard.check(
        "work.state_push", publisher="0.44.3", readers=readers, environ={MODE: "warn"}
    )
    assert warned.refusal is None and "0.42.5" in warned.warnings[0]
    off = guard.check("work.state_push", publisher="0.44.3", readers=readers, environ={MODE: "off"})
    assert off == guard.Verdict(None, ())


def test_unknown_reader_versions_are_never_a_refusal():
    verdict = guard.check(
        "work.state_push",
        publisher="0.44.3",
        readers=_readers(("fleet frames", None), ("frame f2", "garbage")),
        environ={},
    )
    assert verdict == guard.Verdict(None, ())


def test_unlisted_key_warns_about_readers_older_than_the_publisher():
    readers = _readers(("frame f1", "0.44.2"), ("frame f2", "0.44.3"))
    verdict = guard.check("work.brand_new", publisher="0.44.3", readers=readers, environ={})
    assert verdict.refusal is None
    (warning,) = verdict.warnings
    assert "frame f1 on 0.44.2" in warning and "frame f2" not in warning


def test_minimum_matches_the_longest_prefix(monkeypatch):
    monkeypatch.setitem(guard.KEY_MIN_READER, "work", "0.10.0")
    assert guard.minimum_for("work.state_push") == "0.42.6"
    assert guard.minimum_for("work.other") == "0.10.0"
    assert guard.minimum_for("hq.route") is None


@pytest.fixture
def stale_unit(monkeypatch):
    monkeypatch.delenv(MODE, raising=False)
    monkeypatch.setattr(guard, "fleet_readers", lambda: [])
    monkeypatch.setattr(
        guard, "local_readers", lambda: [("unit dev.beadhive.heartbeat.plist", "0.42.5")]
    )


def test_preflight_refuses_a_new_key_for_a_stale_local_unit(stale_unit):
    refusal, warnings = guard.preflight("work.state_push", "background")
    assert refusal is not None and "dev.beadhive.heartbeat.plist" in refusal
    assert warnings == []
    # A per-hive override reads the same key.
    assert guard.preflight("hives.bh.work.state_push", "sync")[0] is not None


def test_preflight_checks_every_leaf_of_a_mapping_value(monkeypatch, stale_unit):
    monkeypatch.setenv(MODE, "warn")
    refusal, warnings = guard.preflight("work", {"state_push": "background", "x": {"y": 1}})
    assert refusal is None and len(warnings) == 2


def test_preflight_off_reads_no_readers(monkeypatch):
    monkeypatch.setenv(MODE, "off")
    monkeypatch.setattr(guard, "local_readers", lambda: pytest.fail("off reads nothing"))
    assert guard.preflight("work.state_push", "sync") == (None, [])


def test_cli_preflight_refuses_a_new_fleet_key(monkeypatch, stale_unit, capsys):
    import typer

    from beadhive import cli

    monkeypatch.setattr(cli, "_fleet_key_exists", lambda _key: False)
    with pytest.raises(typer.Exit) as exited:
        cli._fleet_reader_preflight("work.state_push", "background", False, "fleet")
    assert exited.value.exit_code == 1
    assert "dev.beadhive.heartbeat.plist on 0.42.5" in capsys.readouterr().err
    # Host scope, and a key the fleet document already has, never run it.
    monkeypatch.setattr(guard, "local_readers", lambda: pytest.fail("not new to the fleet"))
    cli._fleet_reader_preflight("work.state_push", "background", False, "host")
    monkeypatch.setattr(cli, "_fleet_key_exists", lambda _key: True)
    cli._fleet_reader_preflight("work.state_push", "background", False, "fleet")


def test_setting_an_existing_parent_cannot_carry_a_new_key_past_the_guard(
    monkeypatch, stale_unit, capsys
):
    """Review repro: the fleet document holds only ``work.max_commits``; setting ``work`` to a
    mapping that adds ``state_push`` must be refused like setting the leaf itself."""
    import typer

    from beadhive import cli

    present = {"work", "work.max_commits"}
    monkeypatch.setattr(cli, "_fleet_key_exists", lambda key: key in present)
    raw = '{"max_commits": 9, "state_push": "background"}'
    with pytest.raises(typer.Exit) as exited:
        cli._fleet_reader_preflight("work", raw, True, "fleet")
    assert exited.value.exit_code == 1
    err = capsys.readouterr().err
    assert "work.state_push" in err and "dev.beadhive.heartbeat.plist on 0.42.5" in err
    # Only leaves already present: nothing new, nothing read.
    monkeypatch.setattr(guard, "local_readers", lambda: pytest.fail("nothing new"))
    cli._fleet_reader_preflight("work", '{"max_commits": 9}', True, "fleet")


_FLEET_READERS = guard.fleet_readers  # the real one; the root conftest stubs it per test


def test_fleet_readers_read_each_frames_attested_release(monkeypatch):
    from beadhive import local_only_rollout

    state = {
        "frames": {
            "f1": {"active": {"receipt": {}}, "candidate": None},
            "f2": {"active": {"receipt": {"lease": {"release": {"id": "0.42.5"}}}}},
        }
    }
    evidence = {("f1", "active"): "0.44.3"}
    monkeypatch.setattr(local_only_rollout, "measured_frames", lambda: (state, evidence))
    assert _FLEET_READERS() == [("frame f1 (active)", "0.44.3"), ("frame f2 (active)", "0.42.5")]
    monkeypatch.setattr(local_only_rollout, "measured_frames", lambda: None)
    assert _FLEET_READERS() == []

    def unreadable():
        raise RuntimeError("authority unreadable")

    monkeypatch.setattr(local_only_rollout, "measured_frames", unreadable)
    assert _FLEET_READERS() == [("fleet frames", None)]
