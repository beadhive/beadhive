"""Measuring verbs use origin/<integration_branch> in shared mode (bh-vx6qni.3).

Every remote is a scratch bare repo under tmp_path; nothing touches a real origin. Each test
names the outcome-table row it asserts. Read verbs never fetch (``shared_fetch`` is made to raise
in the fixture that models a read)."""

from __future__ import annotations

import pytest
import typer
from tests.test_worktree import _ensure_hive, _git, _gitout

from beadhive import work, work_refine, work_show, worktree
from beadhive.worktree import SharedFetch

N_BEHIND = 12  # more than the default max_commits (10): a false budget refusal is observable


def _bare_origin(tmp_path, repo):
    bare = tmp_path / "origin.git"
    _git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    _git("remote", "add", "origin", str(bare), cwd=repo)
    _git("push", "-q", "origin", "main", cwd=repo)
    return bare


def _push_from_other_frame(tmp_path, bare, count, tag="up"):
    other = tmp_path / f"other-{tag}"
    _git("clone", "-q", str(bare), str(other), cwd=tmp_path)
    _git("config", "user.email", "o@example.com", cwd=other)
    _git("config", "user.name", "o", cwd=other)
    for i in range(count):
        (other / f"{tag}{i}.txt").write_text("x")
        _git("add", "-A", cwd=other)
        _git("commit", "-qm", f"feat(up): {tag} {i}", cwd=other)
    _git("push", "-q", "origin", "main", cwd=other)
    return _gitout("rev-parse", "HEAD", cwd=other)


def _bead_commit(target, name="own.txt"):
    (target / name).write_text("mine")
    _git("add", "-A", cwd=target)
    _git("commit", "-qm", "feat(own): the bead's work", cwd=target)


def _no_fetch(monkeypatch):
    """Make any fetch fail the test (scoped by the caller's monkeypatch)."""

    def boom(cfg, entry):  # pragma: no cover - only runs on a regression
        raise AssertionError("a read verb must not fetch")

    monkeypatch.setattr(worktree, "shared_fetch", boom)


class Frame:
    """A shared-mode hive whose bead forked from origin/main while local main lags."""

    def __init__(self, tmp_path, monkeypatch, *, behind=N_BEHIND):
        monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)
        self.cfg, self.entry, self.repo = _ensure_hive(tmp_path, monkeypatch)
        self.bare = _bare_origin(tmp_path, self.repo)
        self.tip = _push_from_other_frame(tmp_path, self.bare, behind) if behind else ""
        _, self.target, self.branch = worktree.ensure(self.cfg, "mr", "mr-1")  # fetches + forks
        _bead_commit(self.target)
        if not behind:
            self.tip = _gitout("rev-parse", "origin/main", cwd=self.repo)

    def catch_up_local_main(self):
        _git("merge", "-q", "--ff-only", "origin/main", cwd=self.repo)


@pytest.fixture
def frame(tmp_path, monkeypatch):
    return Frame(tmp_path, monkeypatch)


def _numbers(f, monkeypatch):
    """The measurements every listed verb reports for ``f``'s bead, read-only (no fetch)."""
    with monkeypatch.context() as m:
        return _read(f, m)


def _read(f, monkeypatch):
    _no_fetch(monkeypatch)
    monkeypatch.setattr(work_show.work_logic, "gate_rows", lambda bead, main: [])
    base = worktree.measuring_base(f.cfg, f.entry, "mr-1")
    budget = worktree.history(f.entry, f.branch, base, first_parent=True)
    selective = worktree.measuring_base(f.cfg, f.entry, "mr-1", fork_of=f.branch)
    shown = work_show.show_payload(f.cfg, f.entry, "mr-1", f.branch, f.repo)
    refine = work_refine.impl__resolve_refine_base(work, f.cfg, f.entry, "mr-1", f.branch)
    rows = [r["subject"] for r in worktree.commit_rows(f.entry, refine, f.branch)]
    return {
        "budget": budget,
        "selective_changed": _gitout("diff", "--name-only", selective, f.branch, cwd=f.repo),
        "show_base": shown["base"],
        "show_subjects": [r["subject"] for r in shown["commits"]],
        "refine_base": refine[:7],
        "refine_subjects": rows,
    }


# ---- row: local (not shared) -> byte-identical, measure against local main -----------------------


def test_local_mode_measures_against_local_main_and_never_fetches(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: False)
    _bare_origin(tmp_path, repo)
    _no_fetch(monkeypatch)
    for kwargs in ({}, {"fetch": True}, {"strict": True}):
        assert worktree.measuring_base(cfg, entry, "mr-1", **kwargs) == "main"
    # fork_of narrows to the fork point in local mode too (bh-fectxl): here, main itself.
    fork = worktree.measuring_base(cfg, entry, "mr-1", fork_of="main")
    assert fork == _gitout("rev-parse", "main", cwd=repo)
    assert worktree.preview(cfg, "mr", bead="mr-1")["start_point"] == "main"


def test_local_mode_ignores_a_present_tracking_ref(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: False)
    bare = _bare_origin(tmp_path, repo)
    _push_from_other_frame(tmp_path, bare, 2)
    _git("fetch", "-q", "origin", cwd=repo)
    assert worktree.measuring_base(cfg, entry, "mr-1") == "main"


def test_a_nested_container_base_is_local_and_unchanged_in_shared_mode(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)
    _bare_origin(tmp_path, repo)
    _git("branch", "wt/bead/epic/mr-e", cwd=repo)
    assert worktree.measuring_base(cfg, entry, "mr-e.1") == "wt/bead/epic/mr-e"


# ---- row: shared, present, equal -> same numbers as today ---------------------------------------


def test_shared_equal_local_main_measures_the_same_as_local_main(tmp_path, monkeypatch):
    f = Frame(tmp_path, monkeypatch, behind=0)
    assert worktree.measuring_base(f.cfg, f.entry, "mr-1") == "origin/main"
    nums = _numbers(f, monkeypatch)
    assert nums["budget"] == (1, ["feat(own): the bead's work"])
    assert nums["show_subjects"] == ["feat(own): the bead's work"]
    assert nums["selective_changed"] == "own.txt"


# ---- row: shared, present, local behind -> counts only the bead's commits ------------------------


def test_submit_budget_counts_only_the_beads_commits_when_local_main_is_behind(frame, monkeypatch):
    assert _gitout("rev-parse", "main", cwd=frame.repo) != frame.tip
    base = worktree.measuring_base(frame.cfg, frame.entry, "mr-1", fetch=True, strict=True)
    assert base == "origin/main"
    assert worktree.history(frame.entry, frame.branch, base, first_parent=True)[0] == 1
    # the old measurement (local main) counts the other frames' commits too: a false refusal
    assert worktree.history(frame.entry, frame.branch, "main", first_parent=True)[0] == N_BEHIND + 1
    # and the real submit guard accepts it
    assert work._guard_submit_ready(frame.entry, frame.target, frame.branch, "mr-1", frame.cfg, {})


def test_selective_validation_base_is_the_fork_point_and_changed_paths_are_the_beads(
    frame, monkeypatch
):
    base = worktree.measuring_base(frame.cfg, frame.entry, "mr-1", fork_of=frame.branch)
    assert base == frame.tip  # merge-base with origin/main
    assert _gitout("diff", "--name-only", base, frame.branch, cwd=frame.repo) == "own.txt"
    # a tree diff against LOCAL main would name every file the other frames pushed
    stale = _gitout("diff", "--name-only", "main", frame.branch, cwd=frame.repo).split()
    assert "own.txt" in stale and len(stale) == N_BEHIND + 1


def test_selective_validation_base_ignores_commits_pushed_after_the_bead_forked(frame):
    _push_from_other_frame(frame.target.parent, frame.bare, 2, tag="late")
    _git("fetch", "-q", "origin", cwd=frame.repo)
    base = worktree.measuring_base(frame.cfg, frame.entry, "mr-1", fork_of=frame.branch)
    assert base == frame.tip
    assert _gitout("diff", "--name-only", base, frame.branch, cwd=frame.repo) == "own.txt"


def test_show_refine_and_preview_list_only_the_beads_commits_without_fetching(frame, monkeypatch):
    nums = _numbers(frame, monkeypatch)  # fetch raises inside: a read verb never fetches
    assert nums["show_subjects"] == ["feat(own): the bead's work"]
    assert nums["refine_subjects"] == ["feat(own): the bead's work"]
    assert nums["show_base"] == frame.tip[:7] == nums["refine_base"]
    preview = worktree.preview(frame.cfg, "mr", bead="mr-2")
    assert preview["start_point"] == "origin/main"


def test_epic_show_policy_still_receives_the_integration_branch_name(tmp_path, monkeypatch):
    """The epic audit's composition target is a branch NAME; the measuring ref never leaks in."""
    f = Frame(tmp_path, monkeypatch)
    seen = {}

    def policy(entry, main, bead, branch, base, limit, integration):
        seen["integration"] = integration
        return {}

    monkeypatch.setattr(work_show.work_logic, "epic_history_policy", policy)
    monkeypatch.setattr(work_show.work_logic, "gate_rows", lambda bead, main: [])
    _no_fetch(monkeypatch)
    _git("branch", "wt/bead/epic/mr-1", "origin/main", cwd=f.repo)
    work_show.show_payload(f.cfg, f.entry, "mr-1", "wt/bead/epic/mr-1", f.repo)
    assert seen["integration"] == "main"


# ---- row: acceptance — same numbers as on an up-to-date frame ------------------------------------


def test_a_lagging_frame_reports_the_same_numbers_as_an_up_to_date_frame(frame, monkeypatch):
    assert _gitout("rev-parse", "main", cwd=frame.repo) != frame.tip
    lagging = _numbers(frame, monkeypatch)
    frame.catch_up_local_main()  # the same bead, now on an up-to-date frame
    assert _gitout("rev-parse", "main", cwd=frame.repo) == frame.tip
    assert _numbers(frame, monkeypatch) == lagging
    assert lagging["budget"][0] == 1


# ---- row: _repoint_if_stale compares against origin/<b> ------------------------------------------


def test_repoint_if_stale_compares_against_origin_not_local_main(frame):
    # the bead has no commits of its own and origin moved on after it forked
    _git("reset", "-q", "--hard", "HEAD~1", cwd=frame.target)
    tip2 = _push_from_other_frame(frame.target.parent, frame.bare, 3, tag="later")
    _git("fetch", "-q", "origin", cwd=frame.repo)
    assert _gitout("rev-parse", "main", cwd=frame.repo) != tip2  # local main lags
    worktree._repoint_if_stale(
        frame.cfg, frame.entry, frame.repo, frame.branch, frame.target, "mr-1"
    )
    assert _gitout("rev-parse", "HEAD", cwd=frame.target) == tip2


def test_repoint_warning_names_origin_not_main(frame, capsys):
    _git("reset", "-q", "--hard", "HEAD~1", cwd=frame.repo / ".." / frame.target)
    _push_from_other_frame(frame.target.parent, frame.bare, 3, tag="later")
    _git("fetch", "-q", "origin", cwd=frame.repo)
    (frame.target / "dirty.txt").write_text("d")  # untracked → not clean → warning path
    worktree._repoint_if_stale(
        frame.cfg, frame.entry, frame.repo, frame.branch, frame.target, "mr-1"
    )
    err = capsys.readouterr().err
    assert "behind origin/main" in err and "behind main" not in err


# ---- row: local ahead of origin -> measure against origin/<b> (superset) -------------------------


def test_local_main_ahead_of_origin_still_measures_against_origin(tmp_path, monkeypatch):
    f = Frame(tmp_path, monkeypatch)
    f.catch_up_local_main()
    (f.repo / "unpushed.txt").write_text("landed locally, never pushed")
    _git("add", "-A", cwd=f.repo)
    _git("commit", "-qm", "feat(local): unpushed landing", cwd=f.repo)
    nums = _numbers(f, monkeypatch)
    assert worktree.measuring_base(f.cfg, f.entry, "mr-1") == "origin/main"
    assert nums["show_base"] == f.tip[:7]
    assert nums["selective_changed"] == "own.txt"  # never narrower than origin: superset


# ---- row: submit fetch fails -> existing ref + one-line note -------------------------------------


def test_a_failed_submit_fetch_uses_the_existing_ref_with_a_note(frame, monkeypatch, capsys):
    monkeypatch.setattr(
        worktree,
        "shared_fetch",
        lambda cfg, entry: SharedFetch(False, "origin/main", detail="boom"),
    )
    base = worktree.measuring_base(frame.cfg, frame.entry, "mr-1", fetch=True, strict=True)
    assert base == "origin/main"
    err = capsys.readouterr().err
    assert [ln for ln in err.splitlines() if "not refreshed" in ln] == [
        "· origin/main not refreshed (fetch failed); measuring against the existing "
        "remote-tracking ref: boom"
    ]


def test_submit_fetches_before_measuring(frame):
    tip2 = _push_from_other_frame(frame.target.parent, frame.bare, 1, tag="after")
    assert _gitout("rev-parse", "origin/main", cwd=frame.repo) != tip2  # tracking ref is stale
    worktree.measuring_base(frame.cfg, frame.entry, "mr-1", fetch=True, strict=True)
    assert _gitout("rev-parse", "origin/main", cwd=frame.repo) == tip2


# ---- row: absent ref -----------------------------------------------------------


def _drop_tracking_ref(f, monkeypatch):
    _git("update-ref", "-d", "refs/remotes/origin/main", cwd=f.repo)
    monkeypatch.setattr(
        worktree, "shared_fetch", lambda cfg, entry: SharedFetch(False, "origin/main", detail="no")
    )


def test_submit_refuses_with_the_fix_when_the_tracking_ref_is_absent(frame, monkeypatch, capsys):
    _drop_tracking_ref(frame, monkeypatch)
    with pytest.raises(typer.Exit) as exc:
        work._guard_submit_ready(frame.entry, frame.target, frame.branch, "mr-1", frame.cfg, {})
    assert exc.value.exit_code == 1
    err = capsys.readouterr().err
    assert "origin/main is absent" in err
    assert "git fetch origin +refs/heads/main:refs/remotes/origin/main" in err
    assert "nothing was submitted" in err


def test_read_verbs_fall_back_to_local_main_with_a_warning_when_absent(frame, monkeypatch, capsys):
    _drop_tracking_ref(frame, monkeypatch)
    _no_fetch(monkeypatch)
    assert worktree.measuring_base(frame.cfg, frame.entry, "mr-1") == "main"
    assert worktree.preview(frame.cfg, "mr", bead="mr-2")["start_point"] == "main"
    monkeypatch.setattr(work_show.work_logic, "gate_rows", lambda bead, main: [])
    assert work_show.show_payload(frame.cfg, frame.entry, "mr-1", frame.branch, frame.repo)
    base = work_refine.impl__resolve_refine_base(work, frame.cfg, frame.entry, "mr-1", frame.branch)
    assert base
    err = capsys.readouterr().err
    assert err.count("origin/main is absent; measuring against local main") == 4


# ---- row: messages name origin/<b>, never "main" -------------------------------------------------


def test_container_refresh_warning_names_the_remote_ref(frame, capsys):
    _git("branch", "wt/bead/epic/mr-e", "main", cwd=frame.repo)
    worktree.refresh_container(frame.entry, "wt/bead/epic/mr-e", "main", source="origin/main")
    err = capsys.readouterr().err
    assert "behind origin/main" in err and "behind main" not in err
