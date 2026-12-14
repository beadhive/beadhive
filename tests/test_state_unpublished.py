"""Unpublished bead state read from the push log (bh-aagebe): fakes and temp dirs only."""

from __future__ import annotations

import datetime

import pytest

from beadhive import cli_root, hive_ready, state_push, state_unpublished
from beadhive.modules.config.contracts import HiveSyncConfig

UTC = datetime.UTC
T0 = datetime.datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
STORE = "a" * 16
OTHER = "b" * 16


def ok(at, store=STORE):
    return f"{at} pid=1 ✓ state pushed in 1.0s for /x (m) waited=0.0s store={store}"


def bad(at, err="remote unreachable", store=STORE):
    return f"{at} pid=1 ⚠ state push failed after 2.0s for /x (m) waited=0.0s store={store}: {err}"


def stamp(minutes):
    return (T0 + datetime.timedelta(minutes=minutes)).isoformat(timespec="seconds")


def test_log_name_matches_the_pusher():
    assert state_unpublished.LOG_NAME == state_push.LOG_NAME


def test_a_failure_is_unpublished_since_the_first_failure_with_the_last_error():
    found = state_unpublished.find([bad(stamp(0), "first"), bad(stamp(5), "second")])
    assert [(u.store, u.since, u.error) for u in found] == [(STORE, T0, "second")]
    assert found[0].line() == "state unpublished since 2026-12-14T10:00:00+00:00 (second)"


def test_a_later_success_clears_it():
    assert state_unpublished.find([bad(stamp(0)), ok(stamp(3))]) == []


def test_a_failure_after_a_success_starts_a_new_streak():
    found = state_unpublished.find([bad(stamp(0)), ok(stamp(1)), bad(stamp(7))])
    assert found[0].since == T0 + datetime.timedelta(minutes=7)


def test_noise_lines_and_other_stores_are_ignored():
    lines = [
        "garbage",
        f"{stamp(0)} pid=2 ↷ state push for /x (m) coalesced",
        bad(stamp(1), store=OTHER),
    ]
    assert state_unpublished.find(lines, store=STORE) == []
    assert [u.store for u in state_unpublished.find(lines)] == [OTHER]


def test_pending_flush_is_reported_until_a_later_success():
    pending = {STORE: T0}
    assert state_unpublished.find([], pending=pending)[0].line().endswith("(flush pending)")
    assert state_unpublished.find([ok(stamp(1))], pending=pending) == []
    older = state_unpublished.find([bad(stamp(4), "boom")], pending=pending)[0]
    assert (older.since, older.error) == (T0, "boom")


def test_current_filters_by_age_and_reads_only_the_tail(tmp_path):
    log = tmp_path / "state-push.log"
    log.write_text("\n".join(["x" * 100] * 50 + [bad(stamp(0))]) + "\n", encoding="utf-8")
    now = T0 + datetime.timedelta(minutes=9)
    assert state_unpublished.current(log=log, older_than=600, now=now) == []
    assert len(state_unpublished.current(log=log, older_than=540, now=now)) == 1
    assert len(state_unpublished.current(log=log, older_than=0, now=now)) == 1
    assert state_unpublished.read_tail(tmp_path / "missing.log") == []
    assert state_unpublished.read_tail(log, limit=len(bad(stamp(0))) + 5)[-1] == bad(stamp(0))


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [
        ({}, 600.0),
        ({"hive": {"sync": {"auto_push": {"interval": "1m"}}}}, 120.0),
        ({"hive": {"sync": {"unpublished_after": "30m"}}}, 1800.0),
        ({"hive": {"sync": {"unpublished_after": "OFF"}}}, None),
        ({"hive": {"sync": {"unpublished_after": "soon"}}}, 600.0),
    ],
)
def test_threshold_defaults_to_two_push_intervals(cfg, expected):
    assert state_unpublished.threshold_seconds(cfg) == expected


def test_config_key_validates():
    assert HiveSyncConfig().unpublished_after is None
    assert HiveSyncConfig(unpublished_after="off").unpublished_after == "off"
    assert HiveSyncConfig(unpublished_after="15m").unpublished_after == "15m"
    with pytest.raises(ValueError):
        HiveSyncConfig(unpublished_after="0s")
    with pytest.raises(ValueError):
        HiveSyncConfig(unpublished_after="sometime")


def test_banner_shows_past_the_threshold_and_clears_after_a_push(tmp_path):
    log = tmp_path / "state-push.log"
    log.write_text(bad(stamp(0)) + "\n", encoding="utf-8")
    soon, later = T0 + datetime.timedelta(minutes=5), T0 + datetime.timedelta(minutes=11)
    assert state_unpublished.banner({}, log=log, now=soon) is None
    shown = state_unpublished.banner({}, log=log, now=later)
    assert shown == "⚠ state unpublished since 2026-12-14T10:00:00+00:00 (remote unreachable)"
    off = {"hive": {"sync": {"unpublished_after": "off"}}}
    assert state_unpublished.banner(off, log=log, now=later) is None
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(ok(stamp(12)) + "\n")
    assert state_unpublished.banner({}, log=log, now=later) is None


class _Ctx:
    invoked_subcommand = "work"


def _banner_run(monkeypatch, capsys, argv, *, subcommand="work", help_only=False):
    ctx = _Ctx()
    ctx.invoked_subcommand = subcommand
    monkeypatch.setattr(cli_root.sys, "argv", ["bh", *argv])
    monkeypatch.setattr(cli_root, "_is_help_or_completion_invocation", lambda c: help_only)
    monkeypatch.setattr(cli_root.config, "load", lambda: {})
    monkeypatch.setattr(
        state_unpublished, "banner", lambda cfg, **kw: "⚠ state unpublished since T (boom)"
    )
    cli_root._warn_unpublished_state_best_effort(ctx)
    return capsys.readouterr()


def test_verb_banner_goes_to_stderr_only(monkeypatch, capsys):
    out = _banner_run(monkeypatch, capsys, ["work", "ready"])
    assert out.out == ""
    assert out.err == "⚠ state unpublished since T (boom)\n"


@pytest.mark.parametrize(
    ("argv", "sub", "help_only"),
    [
        (["work", "ready", "--json"], "work", False),
        (["work", "list", "-q"], "work", False),
        (["work", "--help"], "work", True),
        (["doctor"], "doctor", False),
        (["mcp"], "mcp", False),
    ],
)
def test_verb_banner_is_silent_for_machine_help_and_serving_output(
    monkeypatch, capsys, argv, sub, help_only
):
    out = _banner_run(monkeypatch, capsys, argv, subcommand=sub, help_only=help_only)
    assert (out.out, out.err) == ("", "")


def test_hive_ready_check_reports_unpublished_state_and_never_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(state_push, "store_key", lambda cwd: STORE)
    log = tmp_path / "state-push.log"
    monkeypatch.setattr(state_unpublished, "default_log_path", lambda: log)
    assert hive_ready._state_published_check(tmp_path).state == "na"
    log.write_text(bad(stamp(0)) + "\n", encoding="utf-8")
    check = hive_ready._state_published_check(tmp_path)
    assert (check.required, check.state) == (False, "warn")
    assert check.detail.startswith("state unpublished since 2026-12-14T10:00:00+00:00")
    log.write_text(bad(stamp(0)) + "\n" + ok(stamp(1)) + "\n", encoding="utf-8")
    assert hive_ready._state_published_check(tmp_path).state == "na"


def test_doctor_section_lists_and_clears(tmp_path, monkeypatch, capsys):
    from beadhive import doctor

    log = tmp_path / "state-push.log"
    monkeypatch.setattr(state_unpublished, "default_log_path", lambda: log)
    monkeypatch.setattr(doctor.registry, "hives", lambda cfg: [])
    log.write_text(bad(stamp(0), "no route") + "\n", encoding="utf-8")
    rows = doctor._data_state_unpublished({})
    doctor._render_state_unpublished(rows)
    text = capsys.readouterr().out
    assert "bead state not published (1)" in text
    assert "state unpublished since 2026-12-14T10:00:00+00:00 (no route)" in text
    log.write_text(log.read_text(encoding="utf-8") + ok(stamp(1)) + "\n", encoding="utf-8")
    assert doctor._data_state_unpublished({}) == []
    doctor._render_state_unpublished([])
    assert capsys.readouterr().out == ""
