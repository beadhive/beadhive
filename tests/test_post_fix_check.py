"""bh-ecmmo.1 — `BH_CHECK_POST_FIX=1 bh work check`: rerun only the previous full-red failures.

The binding hazard is that a *partial* pass is mistaken for a whole-suite verdict, so the
attestation tests try to write/reuse a verdict after a subset pass rather than reading call
graphs. Drives the REAL `work.check` with REAL shell commands (bh never invokes a runner).
"""

from __future__ import annotations

import json

import pytest

from beadhive import post_fix_check, validation_ledger, validation_records, worktree
from harness.validation_state import pointer as verdict_pointer
from test_converge import _calls, _check, _full_runner, _git, _hive, _junit, _name, _subset

pytestmark = pytest.mark.reads_host(kinds=["proc", "git-global"])

_BEAD, _BRANCH = "mr-1", "b"


def _full_red(
    tmp_path, monkeypatch, entry, repo, *, failed=("test_a", "test_b"), passed=("test_ok",)
):
    """A full red check at tree A (no validate_subset, so converge does not run)."""
    xml = tmp_path / "red.xml"
    xml.write_text(_junit(passed=passed, failed=failed))
    cmd = _full_runner(xml, 1)
    assert _check(monkeypatch, entry, repo, {"work": {"validate_cmd": cmd}}) == 1
    return cmd


def _edit(repo, text="fixed"):
    (repo / "fix.txt").write_text(text)
    _git("add", "fix.txt", cwd=repo)
    _git("commit", "-qm", "fix: edit", cwd=repo)


def _post_fix(monkeypatch, entry, repo, cfg):
    monkeypatch.setattr(validation_ledger, "_SEALED", False)
    monkeypatch.setenv(post_fix_check.ENV_VAR, "1")
    return _check(monkeypatch, entry, repo, cfg)


def test_selects_exactly_the_failures_and_omits_prior_passes(tmp_path, monkeypatch, capsys):
    entry, repo = _hive(tmp_path, monkeypatch)
    cmd = _full_red(tmp_path, monkeypatch, entry, repo)
    source_tree = validation_ledger.tree_of(entry, worktree.head_full_sha(repo))
    _edit(repo)
    tmpl, calls = _subset(tmp_path, [_junit(passed=["test_a", "test_b"])])
    capsys.readouterr()

    rc = _post_fix(
        monkeypatch, entry, repo, {"work": {"validate_cmd": cmd, "validate_subset": tmpl}}
    )

    assert _calls(calls) == [[_name("test_a"), _name("test_b")]]  # test_ok is omitted
    assert rc == post_fix_check.PARTIAL_PASS_EXIT
    out = capsys.readouterr().out
    assert "PARTIAL developer check" in out and "NOT a whole-suite pass" in out
    assert source_tree in out and _BEAD in out and _BRANCH in out
    new_tree = validation_ledger.tree_of(entry, worktree.head_full_sha(repo))
    assert f"current tree: {new_tree}" in out and _name("test_a") in out
    note = json.loads((repo / post_fix_check.RECORD_REL / _BEAD / "latest.json").read_text())
    assert note["partial"] is True and note["attestable"] is False
    assert note["source_tree"] == source_tree and note["current_tree"] == new_tree
    assert note["selected"] == [_name("test_a"), _name("test_b")]


def test_a_failing_subset_exits_with_its_own_code(tmp_path, monkeypatch):
    entry, repo = _hive(tmp_path, monkeypatch)
    cmd = _full_red(tmp_path, monkeypatch, entry, repo)
    _edit(repo)
    tmpl, _ = _subset(tmp_path, [_junit(passed=["test_a"], failed=["test_b"])])
    assert (
        _post_fix(
            monkeypatch, entry, repo, {"work": {"validate_cmd": cmd, "validate_subset": tmpl}}
        )
        == 1
    )


def test_a_subset_pass_cannot_reach_the_attestation_path(tmp_path, monkeypatch):
    entry, repo = _hive(tmp_path, monkeypatch)
    cmd = _full_red(tmp_path, monkeypatch, entry, repo)
    _edit(repo)
    sha = worktree.head_full_sha(repo)
    tmpl, _ = _subset(tmp_path, [_junit(passed=["test_a", "test_b"])])
    cfg = {"work": {"validate_cmd": cmd, "validate_subset": tmpl}}

    assert _post_fix(monkeypatch, entry, repo, cfg) == post_fix_check.PARTIAL_PASS_EXIT
    assert validation_ledger._SEALED is True, "the ledger was not sealed before the subset ran"

    validation_ledger.record(entry, sha, cmd, 0)  # the laundering attempt, made explicit
    assert validation_ledger.green_verdict(entry, sha, cmd) is None
    assert not verdict_pointer(entry, sha, cmd).exists()
    tree = validation_ledger.tree_of(entry, sha)
    greens = [
        r
        for r in validation_records.matching_runs(
            repo, tree=tree, command_hash=validation_ledger.cmd_hash(cmd)
        )
        if validation_records.is_qualifying_green(r)
    ]
    assert greens == [], "a subset pass produced a qualifying green run record"


@pytest.mark.parametrize(
    "case", ["no_prior", "same_tree", "other_bead", "other_branch", "dirty", "cmd_changed"]
)
def test_unavailable_or_mismatched_evidence_never_names_cases(tmp_path, monkeypatch, case):
    entry, repo = _hive(tmp_path, monkeypatch)
    cmd = "true"
    if case != "no_prior":
        cmd = _full_red(tmp_path, monkeypatch, entry, repo)
    if case == "cmd_changed":
        cmd += " --changed"
    if case != "same_tree":
        _edit(repo)
    tree = validation_ledger.tree_of(entry, worktree.head_full_sha(repo))
    bead = "mr-2" if case == "other_bead" else _BEAD
    branch = "zzz" if case == "other_branch" else _BRANCH
    sel = post_fix_check.select(
        entry, repo, bead=bead, branch=branch, current_tree=tree, command=cmd
    )
    if case != "dirty":  # a dirty tree is refused by run_post_fix, below
        assert isinstance(sel, post_fix_check.Fallback), sel
    tmpl, calls = _subset(tmp_path, [_junit(passed=["test_a", "test_b"])])
    cfg = {"work": {"validate_subset": tmpl}}
    # the command-level entry point refuses too, and returns None (= run the full check)
    got = post_fix_check.run_post_fix(
        entry,
        cfg,
        repo,
        repo,
        bead=bead,
        branch=branch,
        sha="" if case == "dirty" else worktree.head_full_sha(repo),
        tree=tree,
        command=cmd,
    )
    assert got is None
    assert _calls(calls) == [], "bh guessed a subset without evidence"
    assert validation_ledger._SEALED is False, "a fallback was sealed out of attesting"


def test_fallback_is_visible_and_runs_the_full_check(tmp_path, monkeypatch, capsys):
    """No `work.validate_subset` ⇒ the ordinary full (red) check runs and says why."""
    entry, repo = _hive(tmp_path, monkeypatch)
    cmd = _full_red(tmp_path, monkeypatch, entry, repo)
    _edit(repo)
    capsys.readouterr()
    assert _post_fix(monkeypatch, entry, repo, {"work": {"validate_cmd": cmd}}) == 1
    out = capsys.readouterr().out
    assert "post-fix check unavailable" in out and "FULL check" in out
    assert "gate output" in out, "the ordinary full check did not run"


def test_malformed_prior_report_is_never_guessed(tmp_path, monkeypatch):
    entry, repo = _hive(tmp_path, monkeypatch)
    cmd = _full_red(tmp_path, monkeypatch, entry, repo)
    sha = worktree.head_full_sha(repo)
    summary = next((repo / ".bh/validation/runs/.summary").iterdir()) / "results.json"
    data = json.loads(summary.read_text())
    data["runs"][-1]["cases"] = data["runs"][-1]["cases"][:1]  # incomplete vs counts
    summary.write_text(json.dumps(data))
    _edit(repo)
    tree = validation_ledger.tree_of(entry, worktree.head_full_sha(repo))
    sel = post_fix_check.select(
        entry, repo, bead=_BEAD, branch=_BRANCH, current_tree=tree, command=cmd
    )
    assert isinstance(sel, post_fix_check.Fallback) and "incomplete" in sel.reason
    summary.write_text("not json")
    sel = post_fix_check.select(
        entry, repo, bead=_BEAD, branch=_BRANCH, current_tree=tree, command=cmd
    )
    assert isinstance(sel, post_fix_check.Fallback)
    assert sha  # tree A existed
