"""A store whose remote lags its local head (bh-ilm1ey): fakes, injected clock, temp dirs."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from beadhive import config, hq, remote_behind, state_push, state_unpublished
from beadhive.remote_behind import Probe

UTC = datetime.UTC
NOW = datetime.datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
STORE = "a" * 16


def fake(status, ahead=0, reason=""):
    return lambda path, *, fetch: Probe(status, ahead, reason)


def ok_line(days_ago):
    at = (NOW - datetime.timedelta(days=days_ago)).isoformat(timespec="seconds")
    return f"{at} pid=1 ✓ state pushed in 1.0s for /x (m) waited=0.0s store={STORE}"


@pytest.fixture
def log(tmp_path):
    def write(*lines):
        path = tmp_path / "state-push.log"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    return write


FETCH = {"hive": {"sync": {"behind_fetch": True}}}


def run(cfg, probe_fn, log_path, pending=None):
    return remote_behind.evaluate(
        cfg,
        label="github/o/r",
        store=STORE,
        path=Path("/nowhere"),
        now=NOW,
        pending=pending or {},
        log=log_path,
        probe_fn=probe_fn,
    )


def test_commits_older_than_threshold_warn_with_count_and_age(log):
    found = run(FETCH, fake("ahead", 3), log(ok_line(9)))
    assert found is not None
    assert found.line() == "3 commits unpushed, last push 9.0 days ago"


def test_commits_under_the_age_threshold_are_quiet(log):
    assert run(FETCH, fake("ahead", 3), log(ok_line(0.1))) is None


def test_commit_count_alone_warns(log):
    found = run(FETCH, fake("ahead", 20), log(ok_line(0.1)))
    assert found is not None and found.commits == 20


def test_in_sync_store_reports_nothing(log):
    assert run(FETCH, fake("clean"), log(ok_line(30))) is None


def test_pending_marker_ages_a_store_with_unknown_count(log):
    since = NOW - datetime.timedelta(days=3)
    found = run({}, fake("unknown"), log(ok_line(30)), pending={STORE: since})
    assert found is not None
    assert found.line() == "unknown commits unpushed, last push 3.0 days ago"


def test_fetch_off_and_nothing_pending_does_not_probe(log):
    def boom(path, *, fetch):
        raise AssertionError("probed")

    assert run({}, boom, log(ok_line(30))) is None


def test_unknown_with_nothing_pending_is_quiet(log):
    assert run(FETCH, fake("unknown"), log(ok_line(30))) is None


def test_off_disables(log):
    cfg = {"hive": {"sync": {"behind_after": "off", "behind_fetch": True}}}
    assert run(cfg, fake("ahead", 99), log(ok_line(30))) is None


def test_thresholds_defaults_and_overrides():
    assert remote_behind.thresholds({}) == (86400.0, 20, False)
    cfg = {"hive": {"sync": {"behind_after": "2h", "behind_commits": 5, "behind_fetch": True}}}
    assert remote_behind.thresholds(cfg) == (7200.0, 5, True)
    assert remote_behind.thresholds({"hive": {"sync": {"behind_after": "junk"}}})[0] == 86400.0


def test_last_success_picks_the_newest_push_for_the_store():
    other = ok_line(1).replace(STORE, "b" * 16)
    assert state_unpublished.last_success([ok_line(5), ok_line(2), other], STORE) == (
        NOW - datetime.timedelta(days=2)
    )
    assert state_unpublished.last_success([], STORE) is None


@pytest.fixture
def sql_hq(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "fleet_sql_selected", lambda: True)
    monkeypatch.setattr(config, "hq_dir", lambda: tmp_path)
    monkeypatch.setattr(
        config,
        "fleet_snapshot",
        lambda: type("S", (), {"commit_revision": "r1"})(),
    )
    monkeypatch.setattr(hq, "local_readiness", lambda d: "ready")
    monkeypatch.setattr(state_push, "store_key", lambda d: STORE)
    monkeypatch.setattr(state_unpublished, "read_pending", lambda *a, **k: {})
    return tmp_path


def dry_run(monkeypatch, capsys, status, ahead=0, reason=""):
    monkeypatch.setattr(remote_behind, "probe", lambda p, *, fetch: Probe(status, ahead, reason))
    hq.push(dry_run=True)
    return capsys.readouterr().out


def test_sql_dry_run_reports_pending_commits(sql_hq, monkeypatch, capsys):
    assert "would publish HQ-origin Beads state (4 commit(s) pending)" in dry_run(
        monkeypatch, capsys, "ahead", 4
    )


def test_sql_dry_run_says_nothing_pending_when_in_sync(sql_hq, monkeypatch, capsys):
    assert "nothing pending" in dry_run(monkeypatch, capsys, "clean")


def test_sql_dry_run_says_it_cannot_tell(sql_hq, monkeypatch, capsys):
    out = dry_run(monkeypatch, capsys, "unknown", reason="peer unreachable")
    assert "cannot tell whether anything is pending" in out and "peer unreachable" in out


def test_sql_dry_run_honours_a_flush_pending_marker(sql_hq, monkeypatch, capsys):
    monkeypatch.setattr(state_unpublished, "read_pending", lambda *a, **k: {STORE: NOW})
    assert "a flush is pending" in dry_run(monkeypatch, capsys, "unknown")


# ---- surfaces: doctor warn path, hive ready check, marker roundtrip (bh-ilm1ey) ----------------


def _behind(commits=3):
    return remote_behind.Behind(
        store=STORE, commits=commits, since=NOW - datetime.timedelta(days=4), now=NOW
    )


def test_doctor_section_warns_for_hq_store_that_is_behind(tmp_path, monkeypatch, capsys):
    from beadhive import doctor, registry

    (tmp_path / ".beads").mkdir()
    monkeypatch.setattr(registry, "hives", lambda cfg: [])
    monkeypatch.setattr(config, "hq_dir", lambda: tmp_path)
    monkeypatch.setattr(remote_behind, "evaluate", lambda cfg, **kw: _behind())

    rows = doctor._data_remote_behind({})
    assert [r["store"] for r in rows] == ["HQ"]
    assert rows[0]["commits"] == 3

    doctor._render_remote_behind(rows)
    out = capsys.readouterr().out
    assert "remote behind local (1)" in out
    assert "HQ: 3 commits unpushed, last push 4.0 days ago" in out


def test_doctor_section_is_silent_when_in_sync(tmp_path, monkeypatch, capsys):
    from beadhive import doctor, registry

    (tmp_path / ".beads").mkdir()
    monkeypatch.setattr(registry, "hives", lambda cfg: [])
    monkeypatch.setattr(config, "hq_dir", lambda: tmp_path)
    monkeypatch.setattr(remote_behind, "evaluate", lambda cfg, **kw: None)

    rows = doctor._data_remote_behind({})
    assert rows == []
    doctor._render_remote_behind(rows)
    assert capsys.readouterr().out == ""


def test_hive_ready_remote_behind_check_warns_and_is_na_when_in_sync(tmp_path, monkeypatch):
    from beadhive import hive_ready

    monkeypatch.setattr(remote_behind, "evaluate", lambda cfg, **kw: _behind(5))
    warn = hive_ready._remote_behind_check({}, tmp_path)
    assert (warn.label, warn.required, warn.state) == ("remote behind", False, "warn")
    assert "5 commits unpushed" in warn.detail

    monkeypatch.setattr(remote_behind, "evaluate", lambda cfg, **kw: None)
    quiet = hive_ready._remote_behind_check({}, tmp_path)
    assert quiet.state == "na"


def test_note_unpushed_marker_roundtrips_through_read_pending(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    locks = tmp_path / "locks"
    locks.mkdir()
    first = state_push.note_unpushed(store, now=1_000_000.0, locks=locks)
    state_push.note_unpushed(store, now=1_000_500.0, locks=locks)

    pending = state_unpublished.read_pending(locks)
    key = state_push.store_key(store)
    assert set(pending) == {key}
    assert pending[key] == datetime.datetime.fromtimestamp(first, tz=UTC)
