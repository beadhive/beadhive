"""The advisory lane's submit/show/finish glue (bh-8uqmq8), against ``FakeRemoteBackend`` only.

No test here reaches git, ``gh`` or the network: the backend is the in-memory fake of
bh-ggzzgt.3, so a run advances only when a test calls ``advance`` / ``complete``.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from beadhive import validation_records
from beadhive.modules.work.application import advisory_lane
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.contracts.remote_backend import RemoteBackendError

COMMIT = "c" * 40
TREE = "a" * 40
REPOSITORY = "example/example"
NOW = "2026-12-13T00:00:00Z"


def _lane(**overrides) -> advisory_lane.RemoteValidationConfig:
    section = {
        "enabled": True,
        "repository": REPOSITORY,
        "keys": ["unit", "stateful"],
        "shards": {"stateful": 2},
    }
    section.update(overrides)
    return advisory_lane.resolve_config({}, section)


class _Spy:
    """A backend factory that counts calls and hands out one shared fake."""

    def __init__(self, fake):
        self.fake = fake
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.fake


def _kick(tmp_path, lane, factory):
    return advisory_lane.kick_off(
        lane,
        bead="bh-x1",
        commit=COMMIT,
        tree=TREE,
        requester="dev/test",
        runs_dir=tmp_path / "runs",
        backend=factory,
        now=lambda: NOW,
    )


def _store(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    stored = []

    def store(verdict, junit):
        stored.append(verdict)
        return validation_records.ingest_advisory(repo, verdict, junit)

    return repo, stored, store


def test_resolve_config_merges_the_hive_fields_over_the_global_ones():
    lane = advisory_lane.resolve_config(
        {"repository": REPOSITORY, "keys": ["unit"]}, {"enabled": True, "keys": ["stateful"]}
    )
    assert (lane.enabled, lane.repository, lane.keys) == (True, REPOSITORY, ["stateful"])
    assert advisory_lane.resolve_config(None, None).enabled is False


def test_kick_off_disabled_builds_no_backend_and_records_nothing(tmp_path):
    spy = _Spy(FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY))
    result = _kick(tmp_path, _lane(enabled=False), spy)
    assert result == advisory_lane.LaneResult()
    assert spy.calls == 0
    assert not (tmp_path / "runs").exists()


def test_kick_off_enabled_pushes_once_records_the_run_and_does_not_wait(tmp_path):
    fake = FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY)
    spy = _Spy(fake)
    result = _kick(tmp_path, _lane(), spy)

    assert spy.calls == 1 and result.warnings == ()
    run = result.run
    assert run is not None and run.state == "queued" and not run.ingested
    assert run.ref.ref == f"refs/heads/bh/validate/bh-x1-{COMMIT[:12]}"
    assert [(item.key, item.shards) for item in run.keys] == [("unit", 1), ("stateful", 2)]
    # Not waited for: the fake's run has not even been created yet.
    assert fake.poll(run.ref).state == "queued" and fake.poll(run.ref).run.run_id is None
    saved = json.loads((tmp_path / "runs" / "bh-x1.json").read_text())
    assert saved["ref"]["head_sha"] == run.ref.head_sha and saved["submitted_at"] == NOW
    assert advisory_lane.load_run(tmp_path / "runs", "bh-x1") == run
    [line] = result.lines
    assert run.ref.ref in line and "not waiting" in line


@pytest.mark.parametrize("error", [OSError("disk full"), TypeError("not serializable")])
def test_kick_off_after_a_push_never_says_not_started_when_the_record_fails(
    tmp_path, monkeypatch, error
):
    def broken_save(runs_dir, run, **_kw):
        raise error

    monkeypatch.setattr(advisory_lane, "save_run", broken_save)
    result = _kick(tmp_path, _lane(), _Spy(FakeRemoteBackend(workdir=tmp_path / "fake")))

    assert result.run is not None
    [line] = result.lines
    assert line.startswith("· advisory lane: pushed")
    [warning] = result.warnings
    assert f"pushed {result.run.ref.ref}, but the run record was not saved" in warning
    assert str(error) in warning and "not started" not in warning


@pytest.mark.parametrize(
    ("overrides", "why"),
    [
        ({"repository": ""}, "repository is not set"),
        ({"keys": []}, "keys is empty"),
    ],
)
def test_kick_off_with_an_unusable_section_warns_and_calls_nothing(tmp_path, overrides, why):
    spy = _Spy(FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY))
    result = _kick(tmp_path, _lane(**overrides), spy)
    assert spy.calls == 0 and result.run is None
    [warning] = result.warnings
    assert warning.startswith("⚠ advisory lane not started") and why in warning


def test_kick_off_turns_a_push_failure_into_a_warning(tmp_path):
    class Broken:
        name = "gh-actions"

        def submit(self, request):
            raise RemoteBackendError("push to https://user:planted-dummy@github.com failed")

    result = _kick(tmp_path, _lane(), lambda: Broken())
    assert result.run is None
    [warning] = result.warnings
    assert "push to" in warning and "planted-dummy" not in warning  # userinfo redacted
    assert not (tmp_path / "runs" / "bh-x1.json").exists()


def test_kick_off_refuses_a_request_that_does_not_validate_before_pushing(tmp_path):
    spy = _Spy(FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY))
    result = advisory_lane.kick_off(
        _lane(),
        bead="bh-x1",
        commit="",  # an unresolvable commit
        tree=TREE,
        requester="dev/test",
        runs_dir=tmp_path / "runs",
        backend=spy,
    )
    assert spy.calls == 0 and result.run is None and len(result.warnings) == 1


def test_refresh_polls_once_then_ingests_the_completed_run(tmp_path):
    fake = FakeRemoteBackend(
        workdir=tmp_path / "fake", repository=REPOSITORY, failing=frozenset({"stateful-2-of-2"})
    )
    run = _kick(tmp_path, _lane(), _Spy(fake)).run
    _repo, stored, store = _store(tmp_path)

    queued = advisory_lane.refresh(
        run, backend=lambda: fake, store=store, runs_dir=tmp_path / "runs"
    )
    assert queued.state == "queued" and not queued.ingested and stored == []
    states = {s.key: s.state for s in advisory_lane.key_states([], queued)}
    assert states == {"unit": "pending", "stateful": "pending"}

    fake.complete(queued.ref)
    done = advisory_lane.refresh(
        queued, backend=lambda: fake, store=store, runs_dir=tmp_path / "runs"
    )
    assert done.state == "completed" and done.conclusion == "failure" and done.ingested
    assert done.ref.run_id is not None and done.location.endswith(f"/runs/{done.ref.run_id}")
    assert len(stored) == 3  # unit + two stateful shards
    assert advisory_lane.load_run(tmp_path / "runs", "bh-x1") == done
    # Ingested: a further refresh calls nothing.
    assert advisory_lane.refresh(done, backend=lambda: None, store=store) is done


def test_refresh_never_raises_and_keeps_the_run(tmp_path):
    fake = FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY)
    run = _kick(tmp_path, _lane(), _Spy(fake)).run

    def boom():
        raise RemoteBackendError("gh run list failed (1): HTTP 502")

    after = advisory_lane.refresh(run, backend=boom, store=lambda *a: None)
    assert after.ref == run.ref and not after.ingested
    assert "could not refresh" in after.note and "HTTP 502" in after.note


def _record(key, index=1, count=1, outcome="pass", tree=TREE, failed=0):
    return {
        "kind": "advisory",
        "schema": 1,
        "tree": tree,
        "key": key,
        "shard": {"index": index, "count": count},
        "run_url": "https://github.com/example/example/actions/runs/7",
        "junit": {"tests": 3, "failed": failed, "errors": 0, "skipped": 0},
        "outcome": outcome,
    }


def test_key_states_per_key_worst_shard_wins_with_pending_and_missing(tmp_path):
    run = _kick(
        tmp_path,
        _lane(keys=["unit", "stateful", "docs"]),
        _Spy(FakeRemoteBackend(workdir=tmp_path / "f", repository=REPOSITORY)),
    ).run
    records = [
        _record("unit"),
        _record("stateful", 1, 2),
        _record("stateful", 2, 2, outcome="fail", failed=1),
        _record("unit", tree="b" * 40, outcome="fail"),  # another tree: ignored
    ]
    states = {s.key: s for s in advisory_lane.key_states(records, run)}
    assert states["unit"].state == "pass"
    assert states["stateful"].state == "fail" and states["stateful"].red_shards == (2,)
    assert states["docs"].state == "pending"
    done = advisory_lane.SubmittedRun(run.ref, run.keys, NOW, state="completed")
    assert {s.key: s.state for s in advisory_lane.key_states(records, done)}["docs"] == "missing"


def test_key_line_names_the_key_and_run_url_and_warns_only_when_red():
    url = "https://github.com/example/example/actions/runs/7"
    red = advisory_lane.key_line(advisory_lane.KeyState("stateful", "fail", url), subject="bh-x1")
    assert red.startswith("⚠ advisory stateful: FAIL") and url in red and "[bh-x1]" in red
    green = advisory_lane.key_line(advisory_lane.KeyState("unit", "pass", url))
    assert green.startswith("  advisory unit: PASS") and url in green and "⚠" not in green
    missing = advisory_lane.key_line(advisory_lane.KeyState("docs", "missing", url))
    assert missing.startswith("⚠ advisory docs: MISSING")


def test_load_run_ignores_a_malformed_record(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "bh-x1.json").write_text("{not json")
    assert advisory_lane.load_run(runs, "bh-x1") is None
    assert advisory_lane.load_run(None, "bh-x1") is None
    assert advisory_lane.load_run(Path(tmp_path / "absent"), "bh-x1") is None


# ---- bounded calls (bh-og176l) ------------------------------------------------------------


def test_timeout_config_fields_have_documented_defaults():
    lane = _lane()
    assert (lane.git_timeout_seconds, lane.push_timeout_seconds, lane.gh_timeout_seconds) == (
        60,
        300,
        120,
    )
    assert _lane(gh_timeout_seconds=5).gh_timeout_seconds == 5


def _hanging_run(monkeypatch, calls):
    def run(cmd, **kw):
        calls.append((cmd, kw.get("timeout")))
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", run)


def test_a_hanging_gh_times_out_within_the_configured_bound_and_the_run_stays_pending(
    tmp_path, monkeypatch
):
    lane = _lane(gh_timeout_seconds=7, git_timeout_seconds=3)
    fake = FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY)
    run = _kick(tmp_path, lane, _Spy(fake)).run
    calls: list = []
    _hanging_run(monkeypatch, calls)
    real = advisory_lane.backend_for(lane, repo=tmp_path, workdir=tmp_path / "dl")
    out = advisory_lane.refresh(run, backend=lambda: real, store=lambda *_: None)
    assert not out.ingested and out.state == run.state
    assert "timed out after 7s" in out.note
    assert calls and all(bound == 7 for _cmd, bound in calls)


def test_a_hanging_git_is_bounded_per_verb_and_surfaces_as_a_failed_result(tmp_path, monkeypatch):
    lane = _lane(git_timeout_seconds=3, push_timeout_seconds=11)
    real = advisory_lane.backend_for(lane, repo=tmp_path, workdir=tmp_path / "dl")
    calls: list = []
    _hanging_run(monkeypatch, calls)
    pushed = real.git(["push", "x"], cwd=tmp_path)
    listed = real.git(["ls-remote", "x"], cwd=tmp_path)
    assert (pushed.returncode, listed.returncode) == (124, 124)
    assert "timed out after 11s" in pushed.stderr and "timed out after 3s" in listed.stderr
    assert [bound for _cmd, bound in calls] == [11, 3]


def test_a_push_that_times_out_is_a_warning_and_not_started(tmp_path, monkeypatch):
    lane = _lane(push_timeout_seconds=2)
    real = advisory_lane.backend_for(lane, repo=tmp_path, workdir=tmp_path / "dl")
    _hanging_run(monkeypatch, [])
    result = _kick(tmp_path, lane, lambda: real)
    assert (
        result.run is None and result.warnings and "advisory lane not started" in result.warnings[0]
    )


# ---- automatic prune (bh-12tjl7) ----------------------------------------------------------

DAY = timedelta(days=1)
T0 = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _prune_world(tmp_path, **overrides):
    clock = {"now": T0}
    fake = FakeRemoteBackend(
        workdir=tmp_path / "fake", repository=REPOSITORY, clock=lambda: clock["now"]
    )
    stale = "refs/heads/bh/validate/bh-old-aaaaaaaaaaaa"
    shadow = "refs/heads/bh/validate/shadow/bh-sh-cccccccccccc"
    fresh = "refs/heads/bh/validate/bh-new-bbbbbbbbbbbb"
    outside = [
        "refs/heads/main",
        "refs/heads/wt/bead/bh-x",
        "refs/tags/v1",
        "refs/heads/bh/validated/x",
        "refs/heads/bh/validate/shadow/not-a-validate-name",
        # Legacy-base refs the one-window sweep must never take (not an exact lane name).
        "refs/heads/validate/free-form",
        "refs/heads/validate/shadow/bh-s-dddddddddddd",
    ]
    fake.remote_refs[stale] = T0 - 8 * DAY
    fake.remote_refs[shadow] = T0 - 8 * DAY
    fake.remote_refs[fresh] = T0 - DAY
    for ref in outside:
        fake.remote_refs[ref] = T0 - 400 * DAY  # ancient, still never touched
    return clock, fake, stale, fresh, outside


def _prune(tmp_path, clock, fake, lane=None):
    return advisory_lane.prune_if_due(
        lane or _lane(),
        runs_dir=tmp_path / "runs",
        backend=lambda: fake,
        now=lambda: clock["now"],
    )


def test_prune_deletes_only_expired_validate_refs_and_never_one_outside_the_prefix(tmp_path):
    clock, fake, stale, fresh, outside = _prune_world(tmp_path)
    result = _prune(tmp_path, clock, fake)
    assert "pruned 2" in result.lines[0] and not result.warnings
    assert set(fake.remote_refs) == {fresh, *outside}


def test_the_legacy_sweep_runs_for_one_prune_window_after_the_first_prune_then_stops(tmp_path):
    """bh-am7yv4: refs the lane pushed under the legacy base before the upgrade are swept by
    the automatic prune for ``prune_after_days`` after its first run, then never again."""
    clock, fake, stale, fresh, outside = _prune_world(tmp_path)
    stranded = "refs/heads/validate/bh-legacy-cccccccccccc"
    fake.remote_refs[stranded] = T0 - DAY  # young: the sweep does not wait for it to expire
    result = _prune(tmp_path, clock, fake)
    assert "pruned 3" in result.lines[0] and fake.legacy_sweeps == 1
    assert set(fake.remote_refs) == {fresh, *outside}
    assert (tmp_path / "runs" / advisory_lane.LEGACY_SWEEP_STAMP).is_file()
    # Still inside the window (6 days after the first prune): a late legacy ref is swept.
    late = "refs/heads/validate/bh-late-dddddddddddd"
    fake.remote_refs[late] = T0 + 5 * DAY
    clock["now"] = T0 + 6 * DAY
    _prune(tmp_path, clock, fake)
    assert late not in fake.remote_refs and fake.legacy_sweeps == 2
    # Past the window: the sweep stops; the expiry prune of the base carries on.
    after = "refs/heads/validate/bh-after-eeeeeeeeeeee"
    fake.remote_refs[after] = T0 + 6 * DAY
    clock["now"] = T0 + 7 * DAY
    _prune(tmp_path, clock, fake)
    assert after in fake.remote_refs and fake.legacy_sweeps == 2 and fake.prune_calls == 3
    assert set(outside) <= set(fake.remote_refs)


def test_a_second_prune_within_a_day_is_a_no_op_and_the_next_day_runs(tmp_path):
    clock, fake, stale, fresh, outside = _prune_world(tmp_path)
    _prune(tmp_path, clock, fake)
    clock["now"] = T0 + timedelta(hours=23)
    again = _prune(tmp_path, clock, fake)
    assert fake.prune_calls == 1 and again == advisory_lane.LaneResult()
    clock["now"] = T0 + DAY
    _prune(tmp_path, clock, fake)
    assert fake.prune_calls == 2
    assert _lane(prune_interval_hours=48).prune_interval_hours == 48


def test_prune_failure_is_a_warning_only_and_still_rate_limited(tmp_path):
    clock, fake, *_ = _prune_world(tmp_path)
    fake.prune_error = "ls-remote timed out"
    result = _prune(tmp_path, clock, fake)
    assert len(result.warnings) == 1 and "could not prune" in result.warnings[0]
    assert "timed out" in result.warnings[0]
    _prune(tmp_path, clock, fake)
    assert fake.prune_calls == 1  # the stamp holds back the retry until the next interval


def test_prune_is_a_no_op_when_disabled_or_without_a_runs_dir(tmp_path):
    clock, fake, *_ = _prune_world(tmp_path)
    off = _lane(enabled=False)
    assert _prune(tmp_path, clock, fake, off) == advisory_lane.LaneResult()
    none = advisory_lane.prune_if_due(_lane(), runs_dir=None, backend=lambda: fake)
    assert none == advisory_lane.LaneResult() and fake.prune_calls == 0
