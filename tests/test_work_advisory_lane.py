"""The advisory remote lane through the work verbs: submit, show, finish (bh-8uqmq8).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``.  The remote backend is ALWAYS
``FakeRemoteBackend`` (bh-ggzzgt.3), swapped in at ``advisory_lane.backend_for``; nothing here
pushes, calls ``gh`` or reaches the network.  What is pinned:

* lane on: submit returns after the local keys with the run started and recorded, not waited
  for; a backend failure is a warning and the submit still succeeds;
* lane off (the default): submit behaves as before and never builds a backend;
* ``submit --group``: one run for the shared batch commit, recorded for every member;
* ``bh work show`` lists every key with the run URL once the run reports;
* finish warns, naming the key and the run URL, on a red result, warns on missing results,
  skips infra children (event, gate), and lands the molecule all the same.
"""

from __future__ import annotations

import pytest

from beadhive import config_store, registry, validation_records, work
from beadhive.modules.work.application import advisory_lane
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.contracts.remote_backend import RemoteBackendError
from test_work import (
    CONFIG_YAML,
    _claim_and_commit_batch,
    _commit,
    _git,
    _minted_host_identity,
    _mol_branch,
    _wt,
    _wt_of,
    fakebd,
    hive,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

# the shared fixtures (and the autouse host identity), re-exported for pytest
__all__ = ["_minted_host_identity", "fakebd", "hive"]

REPOSITORY = "example/example"
LANE_YAML = CONFIG_YAML.replace(
    "  identity:",
    "  validation_remote:\n"
    "    enabled: true\n"
    f"    repository: {REPOSITORY}\n"
    "    keys: [unit, stateful]\n"
    "    shards: {stateful: 2}\n"
    "  identity:",
)


@pytest.fixture
def lane(hive, monkeypatch, tmp_path):
    """Turn the lane on for the hive and route every backend build to one shared fake."""
    hive.cfg_path.write_text(LANE_YAML)
    config_store.clear_load_cache()
    fake = FakeRemoteBackend(workdir=tmp_path / "fake-remote", repository=REPOSITORY)
    builds = []

    def backend_for(config, *, repo, workdir):
        builds.append(config)
        return fake

    monkeypatch.setattr(advisory_lane, "backend_for", backend_for)
    fake.builds = builds
    return fake


def _runs_dir(hive):
    return validation_records.advisory_runs_dir(hive.main)


def _submit(hive, fakebd, bead):
    fakebd.seed(bead, title="t")
    work.claim(bead=bead, as_="", hive="myrepo")
    _commit(_wt(hive, bead), "feat: the change")
    work.submit(bead=bead, hive="myrepo")


def test_submit_with_the_lane_on_starts_the_run_records_it_and_does_not_wait(
    hive, fakebd, lane, capsys
):
    _submit(hive, fakebd, "mr-1")

    cap = capsys.readouterr()
    out = cap.out
    assert "✓ submitted mr-1" in out
    assert fakebd.states["mr-1"]["review"] == "pending"
    run = advisory_lane.load_run(_runs_dir(hive), "mr-1")
    assert run is not None and run.state == "queued" and not run.ingested
    sha = _git("rev-parse", "wt/bead/issue/mr-1", cwd=hive.main).stdout.strip()
    assert run.ref.commit == sha and run.ref.ref == f"refs/heads/bh/validate/mr-1-{sha[:12]}"
    assert [(k.key, k.shards) for k in run.keys] == [("unit", 1), ("stateful", 2)]
    # Started, not waited for: the fake has not even created the run.
    assert lane.poll(run.ref).run.run_id is None
    assert f"advisory lane: pushed {run.ref.ref}" in out
    # The kick-off comes after the local gate: the submit line is printed first.
    assert out.index("✓ submitted mr-1") < out.index("advisory lane: pushed")


def test_submit_with_the_lane_off_never_builds_a_backend(hive, fakebd, monkeypatch, capsys):
    def no_backend(*_a, **_k):
        raise AssertionError("the lane is off: no backend may be built")

    monkeypatch.setattr(advisory_lane, "backend_for", no_backend)
    _submit(hive, fakebd, "mr-2")

    captured = capsys.readouterr()
    assert "✓ submitted mr-2" in captured.out
    assert "advisory" not in captured.out + captured.err
    assert fakebd.states["mr-2"]["review"] == "pending"
    runs = _runs_dir(hive)
    assert runs is None or not runs.exists()


def test_a_failing_push_is_a_warning_and_the_submit_still_succeeds(
    hive, fakebd, lane, monkeypatch, capsys
):
    def submit(request):
        raise RemoteBackendError("git push failed (128): could not resolve host")

    monkeypatch.setattr(lane, "submit", submit)
    _submit(hive, fakebd, "mr-3")

    captured = capsys.readouterr()
    assert "✓ submitted mr-3" in captured.out
    assert "⚠ advisory lane not started: git push failed" in captured.err
    assert fakebd.states["mr-3"]["review"] == "pending"
    assert advisory_lane.load_run(_runs_dir(hive), "mr-3") is None


def test_group_submit_starts_one_run_for_the_shared_commit_and_records_every_member(
    hive, fakebd, lane, capsys
):
    _claim_and_commit_batch(hive, fakebd)
    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    out = capsys.readouterr().out
    assert "✓ submitted batch samefile" in out
    assert out.index("✓ submitted batch") < out.index("advisory lane: pushed")
    # One push; the second backend build is the once-a-day prune after it.
    assert len(lane.builds) == 2 and lane.prune_calls == 1
    assert out.count("advisory lane: pushed") == 1
    sha = _git("rev-parse", "wt/batch/samefile", cwd=hive.main).stdout.strip()
    runs = _runs_dir(hive)
    first, second = (advisory_lane.load_run(runs, m) for m in ("mr-1.1", "mr-1.2"))
    assert first == second and first.ref.commit == sha
    assert first.ref.ref == f"refs/heads/bh/validate/mr-1.1-{sha[:12]}"

    # Each member's copy is refreshed on its own: show for the second member ingests the run.
    lane.complete(first.ref)
    work.show(bead="mr-1.2", view=["log"], json_out=False, hive="myrepo")
    rows = [r for r in capsys.readouterr().out.splitlines() if r.lstrip().startswith("advisory")]
    assert len(rows) == 2 and all(": PASS" in row for row in rows)
    assert advisory_lane.load_run(runs, "mr-1.2").ingested


def test_show_lists_each_key_with_the_run_url(hive, fakebd, lane, capsys):
    _submit(hive, fakebd, "mr-4")
    run = advisory_lane.load_run(_runs_dir(hive), "mr-4")
    capsys.readouterr()

    work.show(bead="mr-4", view=["log"], json_out=False, hive="myrepo")
    pending = [row for row in capsys.readouterr().out.splitlines() if "advisory" in row]
    assert pending == [
        f"  advisory unit: PENDING (run queued) — {run.ref.ref}",
        f"  advisory stateful: PENDING (0/2 shards in; run queued) — {run.ref.ref}",
    ]

    lane.complete(run.ref)
    work.show(bead="mr-4", view=["log"], json_out=False, hive="myrepo")
    out = capsys.readouterr().out
    done = advisory_lane.load_run(_runs_dir(hive), "mr-4")
    url = done.ref.run_url
    assert done.ingested and url and f"remote lane run for mr-4 @ {run.ref.commit[:12]}" in out
    rows = [row for row in out.splitlines() if row.lstrip().startswith("advisory")]
    assert [row.split(":")[0].strip() for row in rows] == ["advisory unit", "advisory stateful"]
    assert all(": PASS" in row and url in row for row in rows)
    stored = validation_records.advisory_records(hive.main, bead="mr-4")
    assert {(r["key"], r["shard"]["index"]) for r in stored} == {
        ("unit", 1),
        ("stateful", 1),
        ("stateful", 2),
    }


def test_show_redacts_an_unexpected_failure(hive, fakebd, lane, monkeypatch, capsys):
    _submit(hive, fakebd, "mr-5")
    capsys.readouterr()

    def broken(*_a, **_k):
        raise RuntimeError("fetch https://user:planted-dummy@example.invalid/x failed")

    monkeypatch.setattr(advisory_lane, "load_run", broken)
    work.show(bead="mr-5", view=["log"], json_out=False, hive="myrepo")

    out = capsys.readouterr().out
    assert "⚠ advisory results unavailable: fetch https://***@example.invalid/x failed" in out
    assert "planted-dummy" not in out


def _lane_molecule(hive, fakebd, epic="mr-9"):
    _mol_branch(hive, epic)
    fakebd.seed(epic, title="epic")
    children = (f"{epic}.1", f"{epic}.2")
    for bid in children:
        fakebd.seed(bid, title="t", parent=epic)
        work.claim(bead=bid, as_="", hive="myrepo")
        _commit(_wt_of(hive, bid), f"feat: {bid}", fname=f"{registry.sanitize(bid)}.txt")
        work.submit(bead=bid, hive="myrepo")
        fakebd.approve(bid)
        work.merge(bead=bid, hive="myrepo", rm=False, molecule=False)
    fakebd.beads[epic]["issue_type"] = "epic"
    return children


def test_finish_warns_on_a_red_and_a_missing_result_and_still_lands(hive, fakebd, lane, capsys):
    lane.failing = frozenset({"stateful-2-of-2"})
    first, second = _lane_molecule(hive, fakebd)
    runs = _runs_dir(hive)
    # The first bead's run completes red; the second bead's run record is lost (missing).
    lane.complete(advisory_lane.load_run(runs, first).ref)
    (runs / f"{second}.json").unlink()
    # Infra children are never submitted, so they get no advisory line (not even MISSING).
    infra = {"mr-9.ev": "event", "mr-9.gt": "gate"}
    for bid, kind in infra.items():
        fakebd.seed(bid, title=kind, parent="mr-9", issue_type=kind, status="closed")
    capsys.readouterr()

    work.finish(epic="mr-9", hive="myrepo")

    captured = capsys.readouterr()
    warnings = [row for row in captured.err.splitlines() if row.startswith("⚠ advisory")]
    url = advisory_lane.load_run(runs, first).ref.run_url
    [red] = [row for row in warnings if row.startswith("⚠ advisory stateful: FAIL")]
    assert url in red and f"[{first}]" in red and "red: 2" in red
    assert any(row.startswith(f"⚠ advisory [{second}]: MISSING") for row in warnings)
    # The container tip was never pushed: that is the normal case, an info line and no warning.
    assert not any("container tip" in row for row in warnings)
    [tip] = [row for row in captured.out.splitlines() if "container tip" in row]
    assert tip.startswith("· ") and "not sent to the advisory lane" in tip
    assert "MISSING" not in tip
    assert not any(bid in captured.out + captured.err for bid in infra)
    assert f"  advisory unit: PASS (0 failed, 0 errors, 0 skipped of 1) — {url} [{first}]" in (
        captured.out
    )
    # Finish behaviour is otherwise unchanged: the molecule lands and the epic closes.
    assert fakebd.beads["mr-9"]["status"] == "closed"
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-9"
    )


def test_finish_warns_on_a_red_container_tip_run_and_still_lands(
    hive, fakebd, lane, monkeypatch, capsys
):
    _lane_molecule(hive, fakebd)
    real = validation_records.advisory_records
    url = "https://example.invalid/runs/42"

    def records(hive_dir, **kw):
        if kw.get("tree") and "bead" not in kw:
            return [
                {
                    "key": "unit",
                    "tree": kw["tree"],
                    "shard": {"index": 1, "count": 1},
                    "outcome": "fail",
                    "run_url": url,
                }
            ]
        return real(hive_dir, **kw)

    monkeypatch.setattr(validation_records, "advisory_records", records)
    capsys.readouterr()

    work.finish(epic="mr-9", hive="myrepo")

    captured = capsys.readouterr()
    [tip] = [row for row in captured.err.splitlines() if "container tip" in row]
    assert tip.startswith("⚠ advisory unit: FAIL") and url in tip
    assert fakebd.beads["mr-9"]["status"] == "closed"


def test_submit_prunes_once_a_day_and_a_prune_failure_never_fails_the_submit(
    hive, fakebd, lane, capsys
):
    lane.prune_error = "ls-remote timed out"
    _submit(hive, fakebd, "mr-1")
    assert lane.prune_calls == 1
    assert "could not prune validate refs" in capsys.readouterr().err
    assert fakebd.beads["mr-1"]["status"] != "closed"
    _submit(hive, fakebd, "mr-2")  # inside the interval: stamped, so no second prune
    assert lane.prune_calls == 1
