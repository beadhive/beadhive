"""The advisory lane's submit/show/finish glue (bh-8uqmq8), against ``FakeRemoteBackend`` only.

No test here reaches git, ``gh`` or the network: the backend is the in-memory fake of
bh-ggzzgt.3, so a run advances only when a test calls ``advance`` / ``complete``.
"""

from __future__ import annotations

import json
import subprocess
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
    assert run.ref.ref == f"refs/heads/validate/bh-x1-{COMMIT[:12]}"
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
