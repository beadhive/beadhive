"""Every validation caller passes an explicit ``target_ref`` (trust ADR section 6, bh-nrfte2).

One pin per caller: ``check`` / ``review`` / ``submit`` (single and ``--group``) pass their own
branch; the standalone merge, the batch merge, union, ``postland`` and ``finish`` (molecule) pass
the base they land or validate on; ``push-main`` and ``release`` pass the integration branch.
Each pin holds twice under the selective evaluator: the ``target_ref`` ``selective_validation.run``
itself receives (the boundary read filter's input) and the one its key runner hands
``clean_checkout``.  ``target_ref`` also reaches the exact-tree reuse lookup.
Doubles only: no checkout runs, no config is read.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import (
    work_group,
    work_merge,
    work_show,
    work_submission,
    worktree_merge,
    worktree_verify,
)

BASE = "wt/bead/epic/bh-box"
BRANCH = "wt/bead/issue/bh-x"


class _Spy:
    """A worktree double recording every clean_checkout and the evaluator's runner calls."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        #: The ``target_ref`` each ``selective_validation.run`` call itself received.
        self.run_refs: list[str | None] = []

    def clean_checkout(self, entry, ref, cmd, **kwargs):
        self.calls.append({"ref": ref, **kwargs})
        return 0

    def clone_for_branch(self, entry, branch):
        return Path("/nowhere")


def _selective(spy: _Spy, configured: bool):
    def run(entry, cfg, *, runner, target_ref=None, **_kw):
        spy.run_refs.append(target_ref)
        return runner("key-cmd")

    return SimpleNamespace(configured=lambda *_a: configured, run=run)


def _assert_run_refs(spy: _Spy, configured: bool, expected: str) -> None:
    """Under the selective evaluator, ``run()`` itself got ``expected`` (not only its runner);
    on the legacy arm ``run()`` is never called."""
    assert spy.run_refs == ([expected] if configured else [])


def _api(spy: _Spy, configured: bool):
    return SimpleNamespace(
        worktree=spy,
        selective_validation=_selective(spy, configured),
        config=SimpleNamespace(
            validate_cmd=lambda *a, **k: "cmd",
            gate_model=lambda *a: "keys",
            validation_bypass_enabled=lambda *a: False,
            integration_branch=lambda *a: "main",
        ),
        otel=SimpleNamespace(
            count_validation=lambda *a, **k: None, record_validation_duration=lambda *a: None
        ),
        typer=SimpleNamespace(echo=lambda *a, **k: None, Exit=SystemExit),
        time=SimpleNamespace(perf_counter=lambda: 0),
        RETRYABLE_VALIDATION_EXIT=75,
        _vres=lambda rc: "pass",
        _hive=lambda entry: "hive",
        validation_records=SimpleNamespace(running_runs=lambda *a, **k: []),
        validation_ledger=SimpleNamespace(tree_of=lambda *a: "t", cmd_hash=lambda c: c),
        registry=SimpleNamespace(hive_dir=lambda entry: "/hive"),
    )


@pytest.mark.parametrize("configured", [False, True])
def test_standalone_merge_passes_its_base(configured):
    spy = _Spy()
    work_merge._postland_bead_rc(_api(spy, configured), {}, {}, "/m", BASE, "pre", "bh-x", False)
    assert [c["target_ref"] for c in spy.calls] == [BASE]
    _assert_run_refs(spy, configured, BASE)


@pytest.mark.parametrize("configured", [False, True])
def test_postland_passes_its_base(configured):
    spy = _Spy()
    api = _api(spy, configured)
    work_merge._postland_molecule_rc(api, {}, {}, BASE, "conservative", False, "bh-e", "mol")
    assert [c["target_ref"] for c in spy.calls] == [BASE]
    _assert_run_refs(spy, configured, BASE)


@pytest.mark.parametrize("configured", [False, True])
def test_finish_molecule_validation_passes_the_base_it_lands_on(configured):
    spy = _Spy()
    api = _api(spy, configured)
    work_merge.impl__validate_molecule_checkout(
        api, {}, "wt/bead/epic/bh-e", {}, "relaxed", target_ref="main"
    )
    assert [c["target_ref"] for c in spy.calls] == ["main"]
    _assert_run_refs(spy, configured, "main")


def test_union_passes_its_base():
    spy = _Spy()
    validate = work_merge._union_key_validator(_api(spy, True), {}, {})
    validate("pre", "head", BASE)
    assert [c["target_ref"] for c in spy.calls] == [BASE]
    _assert_run_refs(spy, True, BASE)


def test_union_command_tier_passes_its_base(monkeypatch):
    spy = _Spy()
    monkeypatch.setattr(worktree_merge, "worktree", spy, raising=False)
    monkeypatch.setattr(worktree_merge, "_all_union_eligible", lambda *a: True)
    monkeypatch.setattr(worktree_merge, "merge_conflict_paths", lambda *a: (["a"], ""))
    monkeypatch.setattr(worktree_merge, "merge_with_union", lambda *a, **k: (0, ""))
    monkeypatch.setattr(worktree_merge, "_ref_sha", lambda *a: "sha")
    spy.clone_for_branch = lambda *a: Path("/m")
    worktree_merge._try_union_tier({}, "br", BASE, Path("/t"), "bk", ["*.md"], "cmd", {})
    assert [c["target_ref"] for c in spy.calls if "target_ref" in c] == [BASE]


@pytest.mark.parametrize("phase,target", [("submit", "wt/batch/g"), ("merge", BASE)])
@pytest.mark.parametrize("configured", [False, True])
def test_batch_path_passes_its_target(monkeypatch, phase, target, configured):
    spy = _Spy()
    spy.is_clean = lambda p: True
    spy.head_full_sha = lambda p: "h"
    monkeypatch.setattr(work_group, "worktree", spy)
    monkeypatch.setattr(work_group, "selective_validation", _selective(spy, configured))
    monkeypatch.setattr(work_group, "config", SimpleNamespace(validate_cmd=lambda *a, **k: "cmd"))
    monkeypatch.setattr(work_group.validation_bypass, "enabled", lambda *a: False)
    rc = work_group._validate_group_checkout(
        {}, {}, "h", "b", Path("/"), phase=phase, reuse=phase == "merge", target_ref=target
    )
    assert rc == 0 and [c["target_ref"] for c in spy.calls] == [target]
    _assert_run_refs(spy, configured, target)


@pytest.mark.parametrize("configured", [False, True])
def test_submit_passes_its_own_branch(monkeypatch, configured):
    spy = _Spy()
    spy._branch_sha = lambda *a: "sha"
    spy.measuring_base = lambda *a, **k: "main"
    api = _api(spy, configured)
    monkeypatch.setattr(work_submission.validation_bypass, "enabled", lambda *a: False)
    work_submission.impl__validate_submit_checkout(api, {}, BRANCH, {}, bead="bh-x")
    assert [c["target_ref"] for c in spy.calls] == [BRANCH]
    _assert_run_refs(spy, configured, BRANCH)


def test_review_passes_its_own_branch(monkeypatch):
    spy = _Spy()
    spy.locate = lambda *a, **k: ({}, "/m", "/t", BRANCH)
    spy.measuring_base = lambda *a: "main"
    spy.base_of = lambda *a: "basesha"
    spy.commit_rows = lambda *a: ["row"]
    spy._branch_exists = lambda m, b: b == BRANCH
    spy._BEAD_PREFIX = "wt/bead/"
    for configured in (False, True):
        spy.calls.clear()
        monkeypatch.setattr(work_show, "worktree", spy)
        monkeypatch.setattr(work_show, "selective_validation", _selective(spy, configured))
        monkeypatch.setattr(
            work_show,
            "config",
            SimpleNamespace(
                load=lambda: {}, validate_cmd=lambda *a, **k: "cmd", max_commits=lambda *a: 5
            ),
        )
        monkeypatch.setattr(work_show.bd, "show", lambda *a, **k: {})
        monkeypatch.setattr(work_show.work_group, "batch_label", lambda d: "")
        monkeypatch.setattr(work_show, "flag_rows", lambda rows: rows)
        monkeypatch.setattr(work_show, "_render_view", lambda *a: None)
        monkeypatch.setattr(work_show, "_render_history_policy", lambda *a: None)
        monkeypatch.setattr(work_show, "_print_review_state", lambda *a: None)
        monkeypatch.setattr(work_show, "work_logic", SimpleNamespace(epic_history_policy=None))
        import beadhive.work as work_mod

        monkeypatch.setattr(work_mod, "_print_brief", lambda *a: None)
        monkeypatch.setattr(work_show.worktree, "locate", spy.locate)
        work_show._legacy_review("bh-x", True, False, True, ["log"], "")
        assert [c["target_ref"] for c in spy.calls] == [BRANCH]
        _assert_run_refs(spy, configured, BRANCH)


def test_target_ref_reaches_the_exact_tree_reuse_lookup(monkeypatch):
    seen: list[dict] = []

    def hit(entry, sha, cmd, **kwargs):
        seen.append(kwargs)
        return True

    monkeypatch.setattr(worktree_verify, "_reuse_verdict_hit", hit)
    monkeypatch.setattr(worktree_verify, "_branch_sha", lambda *a: "sha")
    monkeypatch.setattr(
        worktree_verify, "_host_slot", lambda *a: __import__("contextlib").nullcontext(None)
    )
    monkeypatch.setattr(worktree_verify.registry, "hive_dir", lambda e: Path("/hive"))
    monkeypatch.setattr(
        worktree_verify, "_impl_clean_checkout_scoped", worktree_verify._impl_clean_checkout_scoped
    )
    rc = worktree_verify._impl_clean_checkout_unadmitted(
        {}, "br", "cmd", cfg={}, reuse=True, target_ref=BASE
    )
    assert rc == 0 and seen[0]["target_ref"] == BASE


@pytest.mark.parametrize("grp,expected", [("", BRANCH), ("g", "wt/batch/g")])
def test_check_passes_its_own_branch_or_the_batch_branch(monkeypatch, tmp_path, grp, expected):
    from unittest import mock

    spy = _Spy()
    api = mock.MagicMock()
    api.worktree = mock.MagicMock()
    api.worktree.locate.return_value = ({}, "/m", tmp_path, BRANCH)
    api._batch_worktree.return_value = (grp, tmp_path if grp else None)
    api._checked_sha.return_value = "sha"
    api.selective_validation.configured.return_value = True
    api.selective_validation.run.side_effect = lambda *a, runner, **k: runner("key-cmd")
    api.worktree.clean_checkout = spy.clean_checkout
    api.validation_bypass = mock.MagicMock()
    monkeypatch.setattr(work_submission.validation_bypass, "maybe_record", lambda *a, **k: False)
    monkeypatch.setattr(work_submission.post_fix_check, "requested", lambda: False)
    monkeypatch.setattr(work_submission.work_backup, "checkpoint_worktree", lambda **k: None)
    work_submission._impl_check_unadmitted(api, "bh-x", "hive")
    assert [c["target_ref"] for c in spy.calls] == [expected]
    assert [c.kwargs["target_ref"] for c in api.selective_validation.run.call_args_list] == [
        expected
    ]


def test_finish_passes_the_base_it_lands_on_to_the_molecule_validation():
    """`impl__merge_molecule` (finish) hands ``base`` to the molecule validation, on both arms
    (its land half, ``_land_molecule``, holds today's validation since bh-g17egp)."""
    import ast
    import inspect

    tree = ast.parse(
        inspect.getsource(work_merge.impl__merge_molecule)
        + "\n"
        + inspect.getsource(work_merge._land_molecule)
    )
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "_validate_molecule_checkout"
    ]
    assert len(calls) == 2
    for call in calls:
        (kw,) = [k for k in call.keywords if k.arg == "target_ref"]
        assert ast.unparse(kw.value) == "base"


def test_the_work_facade_forwards_target_ref(monkeypatch):
    from beadhive import work

    seen = {}
    monkeypatch.setattr(
        work_merge,
        "impl__validate_molecule_checkout",
        lambda api, *a: seen.setdefault("args", a),
    )
    work._validate_molecule_checkout({}, "mol", {}, "relaxed", None, target_ref="main")
    assert seen["args"][-1] == "main"


@pytest.mark.reads_repo(paths=["src/beadhive/prepush.py", "src/beadhive/release.py"])
@pytest.mark.parametrize(
    "module,function",
    [("prepush", "run_missing_keys"), ("release", None)],
)
def test_push_main_and_release_pass_the_integration_branch(module, function):
    """``push-main`` and ``release`` validate a tree on the integration branch: each
    ``selective_validation.run`` call there names it explicitly (the ``finish`` column, which
    ``None`` would also give -- explicit, not a behaviour change)."""
    import ast
    import importlib
    import inspect

    mod = importlib.import_module(f"beadhive.{module}")
    source = inspect.getsource(getattr(mod, function) if function else mod)
    calls = [
        n
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Call) and ast.unparse(n.func) == "selective_validation.run"
    ]
    assert calls
    for call in calls:
        (kw,) = [k for k in call.keywords if k.arg == "target_ref"]
        assert ast.unparse(kw.value) == "config.integration_branch(cfg, entry)"
