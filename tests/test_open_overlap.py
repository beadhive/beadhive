"""Claim-time overlap and double-claim reporting for ``open`` hives (bh-s295ru, D4).

Unit level, fakes only: no hive, no Dolt, no network, no real config; clocks are injected.
Every row of the bead's two outcome tables is one test below, named for its row.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import (
    double_claims,
    frame_merge,
    guard,
    module_inventory,
    open_overlap,
    work,
    write_policy,
)
from beadhive.failover_reclaim import Claim
from beadhive.frame_merge import ConflictRow, FrameMergeOutcome, Status
from test_work import fakebd, hive

#: The cache key hashes the grouping rules, so a test that loads the inventory reads their source.
_READS_RULES = pytest.mark.reads_repo(paths=["src/beadhive/module_inventory.py"])

__all__ = ["fakebd", "hive"]

HIVE = "fm"
ME = "frame-me"
INVENTORY = {
    "format_version": 1,
    "modules": [
        {"id": "modules/work", "owned_paths": ["src/beadhive/work.py", "src/beadhive/work_*.py"]},
        {"id": "modules/config", "owned_paths": ["src/beadhive/config.py"]},
        {"id": "kernel/daemon", "owned_paths": ["src/beadhive/kernel/daemon/**"]},
    ],
}


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A hive main clone whose in-process inventory build yields :data:`INVENTORY`."""
    hive_root = tmp_path / "hive"
    hive_root.mkdir()
    real = open_overlap.load_inventory

    def load(path):
        return INVENTORY if Path(path) == hive_root else real(path)

    monkeypatch.setattr(open_overlap, "load_inventory", load)
    return hive_root


def _claim(bead, frame, *labels, via_label=True):
    marks = [f"claim-frame:{frame}"] if via_label else []
    return Claim(bead, "someone", frozenset([*marks, *labels]))


def _run(root, labels, others=(), *, refresh_failure="", claims=None, bead="fm-1"):
    return open_overlap.lines(
        bead=bead,
        labels=labels,
        this_frame=ME,
        root=root,
        refresh_failure=refresh_failure,
        claims=claims or (lambda: list(others)),
    )


# ---- table 1: the claim-time overlap ---------------------------------------------------------


def _never():
    raise AssertionError("no claims are read when the policy is not open")


def test_not_open_prints_nothing_new(root):
    printed = []
    out = open_overlap.after_claim(
        {},
        root,
        "fm-1",
        ["path:src/beadhive/work.py"],
        echo=printed.append,
        is_open=False,
        claims=_never,
    )
    assert out == [] and printed == []


def test_not_open_by_real_policy_resolution_prints_nothing(hive, fakebd, monkeypatch):
    """A registered tmp hive under the default (non-open) policy: real resolution, no stubs."""
    monkeypatch.setenv("BH_HOME", str(hive.root / "bh-home"))
    cfg = work.config.load()
    assert write_policy.for_dir(hive.main, cfg).open is False
    printed = []
    out = open_overlap.after_claim(
        cfg, hive.main, "mr-1", ["path:x"], echo=printed.append, claims=_never
    )
    assert out == [] and printed == []


def test_open_no_footprint_is_one_line(root):
    out = _run(root, ["complexity:SIMPLE", "size:m"])
    assert len(out) == 1 and "fm-1: no footprint" in out[0] and "overlap not checked" in out[0]


def test_open_unmapped_labels_are_named_in_one_line(root):
    out = _run(root, ["path:docs/elsewhere.md", "component:nonesuch"])
    assert len(out) == 1
    assert "path:docs/elsewhere.md" in out[0] and "component:nonesuch" in out[0]
    assert "overlap not checked" in out[0]


def test_open_maps_and_no_other_claims_prints_nothing(root):
    assert _run(root, ["path:src/beadhive/work.py"], []) == []


def test_open_only_this_frames_own_claims_prints_nothing(root):
    own = _claim("fm-9", ME, "component:work")
    assert _run(root, ["component:work"], [own]) == []


def test_open_other_frame_overlap_warns_once_per_bead_and_names_all(root):
    other = _claim("fm-7", "frame-x", "path:src/beadhive/work_merge.py", "component:config")
    unrelated = _claim("fm-8", "frame-y", "path:src/beadhive/kernel/daemon/a.py")
    out = _run(root, ["component:work", "path:src/beadhive/config.py"], [other, unrelated])
    assert len(out) == 1
    assert "fm-7" in out[0] and "frame-x" in out[0] and "fm-1" in out[0]
    assert "modules/config, modules/work" in out[0] and "fm-8" not in out[0]


def test_open_two_other_beads_get_one_warning_each(root):
    claims = [_claim("fm-7", "fx", "component:work"), _claim("fm-6", "fy", "component:work")]
    out = _run(root, ["component:work"], claims)
    assert len(out) == 2 and "fm-6" in out[0] and "fm-7" in out[1]


def test_open_unpaired_claim_says_the_frame_is_unknown_and_names_the_assignee(root):
    other = Claim("fm-7", "dev/x", frozenset({"component:work"}))
    out = _run(root, ["component:work"], [other])
    assert len(out) == 1 and "frame unknown (assignee dev/x)" in out[0]


def test_open_pull_failure_is_one_skip_line_with_the_reason(root):
    def never():
        raise AssertionError("claims are not read after a failed pull")

    out = _run(root, ["component:work"], refresh_failure="no route to remote", claims=never)
    assert len(out) == 1 and "skipped" in out[0] and "no route to remote" in out[0]


def test_open_pull_timeout_is_one_skip_line(root):
    out = _run(root, [], refresh_failure="timed out")
    assert len(out) == 1 and "skipped" in out[0] and "timed out" in out[0]


def test_open_inventory_unbuildable_without_a_git_tree_is_one_skip_line(tmp_path, monkeypatch):
    # Stop git's upward search at tmp_path, so the result does not depend on where tmp sits.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    (tmp_path / "nowhere").mkdir()
    out = _run(tmp_path / "nowhere", ["component:work"])
    assert len(out) == 1 and "skipped" in out[0] and "inventory unavailable" in out[0]


def test_open_inventory_build_error_is_one_skip_line(root, monkeypatch):
    def fail(_root):
        raise module_inventory.InventoryError("the inventory is not total")

    monkeypatch.setattr(open_overlap, "load_inventory", fail)
    out = _run(root, ["component:work"])
    assert out == [
        "overlap check skipped: module inventory unavailable (the inventory is not total); "
        "the claim proceeds"
    ]


def test_the_claim_hook_prints_through_echo_and_never_raises(root):
    printed = []
    other = _claim("fm-7", "frame-x", "component:work")
    out = open_overlap.after_claim(
        {},
        root,
        "fm-1",
        ["component:work"],
        echo=printed.append,
        claims=lambda: [other],
        is_open=True,
        this_frame=ME,
    )
    assert printed == out and len(out) == 1

    def boom():
        raise RuntimeError("down")

    assert open_overlap.after_claim(
        {},
        root,
        "fm-1",
        ["component:work"],
        echo=printed.append,
        claims=boom,
        is_open=True,
        this_frame=ME,
    ) == ["overlap check skipped: other frames' claims unreadable (down); the claim proceeds"]


@pytest.mark.parametrize(
    ("name", "module"),
    [("work", "modules/work"), ("daemon", "kernel/daemon"), ("kernel/daemon", "kernel/daemon")],
)
def test_component_labels_map_to_modules_by_id_or_layer(name, module):
    assert open_overlap.modules_for([f"component:{name}"], INVENTORY) == ({module}, [])


# ---- the in-process inventory build and its tree-keyed cache (ADR Amendment 1, A1.9) ---------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c")


@pytest.fixture
def beadhive_tree(tmp_path):
    """A tiny main clone with the beadhive layout: one capability module and the flat root."""
    repo = tmp_path / "main"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(
        repo,
        {
            ".gitignore": "/.bh/generated/\n",
            "src/beadhive/__init__.py": "",
            "src/beadhive/work.py": "x = 1\n",
            "src/beadhive/modules/work/__init__.py": "",
        },
    )
    return repo


@pytest.fixture
def builds(monkeypatch):
    """Counts real ``build_inventory`` calls."""
    calls = []
    real = module_inventory.build_inventory

    def counted(root, tracked):
        calls.append(root)
        return real(root, tracked)

    monkeypatch.setattr(module_inventory, "build_inventory", counted)
    return calls


@_READS_RULES
def test_inventory_is_built_in_process_and_maps_the_labels(beadhive_tree, builds):
    out = _run(
        beadhive_tree,
        ["path:src/beadhive/modules/work/a.py"],
        [
            _claim("fm-7", "frame-x", "component:work"),
        ],
    )
    assert len(builds) == 1
    assert len(out) == 1 and "fm-7" in out[0] and "modules/work" in out[0]


@_READS_RULES
def test_inventory_cache_is_reused_for_the_same_tree(beadhive_tree, builds):
    first = open_overlap.load_inventory(beadhive_tree)
    key = json.loads((beadhive_tree / open_overlap.CACHE_KEY).read_text())
    assert key["tree"] == _git(beadhive_tree, "rev-parse", "HEAD^{tree}").strip()
    assert open_overlap.load_inventory(beadhive_tree) == first
    assert len(builds) == 1
    assert _git(beadhive_tree, "status", "--porcelain") == ""


def test_inventory_cache_is_not_written_where_git_does_not_ignore_it(beadhive_tree, builds):
    _git(beadhive_tree, "rm", "-q", ".gitignore")
    _git(
        beadhive_tree,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-qm",
        "c",
    )
    first = open_overlap.load_inventory(beadhive_tree)
    assert open_overlap.load_inventory(beadhive_tree) == first
    assert len(builds) == 2
    assert not (beadhive_tree / ".bh").exists()
    assert _git(beadhive_tree, "status", "--porcelain") == ""


@_READS_RULES
def test_inventory_cache_is_rebuilt_when_the_grouping_rules_change(
    beadhive_tree, builds, monkeypatch
):
    open_overlap.load_inventory(beadhive_tree)
    monkeypatch.setattr(open_overlap, "_rules_hash", lambda: "rules-of-an-upgraded-bh")
    open_overlap.load_inventory(beadhive_tree)
    open_overlap.load_inventory(beadhive_tree)
    assert len(builds) == 2
    key = json.loads((beadhive_tree / open_overlap.CACHE_KEY).read_text())
    assert key["rules"] == "rules-of-an-upgraded-bh"


@_READS_RULES
def test_inventory_cache_is_rebuilt_when_the_tree_moves(beadhive_tree, builds):
    open_overlap.load_inventory(beadhive_tree)
    _commit(beadhive_tree, {"src/beadhive/modules/plan/__init__.py": ""})
    rebuilt = open_overlap.load_inventory(beadhive_tree)
    assert len(builds) == 2
    assert "modules/plan" in {module["id"] for module in rebuilt["modules"]}


@_READS_RULES
@pytest.mark.parametrize("damage", ["key", "cache", "missing"])
def test_inventory_cache_damaged_or_missing_is_rebuilt(beadhive_tree, builds, damage):
    first = open_overlap.load_inventory(beadhive_tree)
    if damage == "key":
        (beadhive_tree / open_overlap.CACHE_KEY).write_text("{not json")
    elif damage == "cache":
        (beadhive_tree / open_overlap.CACHE).write_text('{"modules": []}\n')
    else:
        (beadhive_tree / open_overlap.CACHE).unlink()
    assert open_overlap.load_inventory(beadhive_tree) == first
    assert len(builds) == 2


@_READS_RULES
def test_inventory_cache_write_failure_is_ignored(beadhive_tree, builds, monkeypatch):
    def full(_path, _data):
        raise OSError("no space left on device")

    monkeypatch.setattr(open_overlap, "_write_atomic", full)
    first = open_overlap.load_inventory(beadhive_tree)
    assert open_overlap.load_inventory(beadhive_tree) == first
    assert len(builds) == 2


def test_cache_ignore_probe_timeout_is_ignored_and_the_check_still_runs(
    beadhive_tree, builds, monkeypatch
):
    real = subprocess.run

    def run(cmd, *args, **kwargs):
        if "check-ignore" in cmd:
            raise subprocess.TimeoutExpired(cmd, 60)
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(open_overlap.subprocess, "run", run)
    out = _run(
        beadhive_tree,
        ["path:src/beadhive/modules/work/a.py"],
        [_claim("fm-7", "frame-x", "component:work")],
    )
    assert len(out) == 1 and "fm-7" in out[0] and "inventory unavailable" not in out[0]
    assert not (beadhive_tree / ".bh").exists()


def test_cache_key_file_is_probed_for_ignore_like_the_cache(beadhive_tree, builds):
    (beadhive_tree / ".gitignore").write_text("/.bh/generated/module-inventory-v1.json\n")
    _git(beadhive_tree, "add", ".gitignore")
    open_overlap.load_inventory(beadhive_tree)
    assert not (beadhive_tree / ".bh").exists()


def test_no_footprint_skips_the_inventory_build(beadhive_tree, builds):
    out = _run(beadhive_tree, ["unrelated:label"], [])
    assert len(out) == 1 and "no footprint" in out[0]
    assert builds == []


def test_hive_without_the_beadhive_layout_is_skipped_without_a_build(tmp_path, builds):
    repo = tmp_path / "other"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, {"README.md": "other hive\n", "lib/tool.py": "x = 1\n"})
    out = _run(repo, ["path:lib/tool.py"])
    assert out == [
        "overlap check skipped: no module inventory for this hive (no src/beadhive layout); "
        "the claim proceeds"
    ]
    assert builds == [] and not (repo / ".bh").exists()


# ---- table 2: double claims found by the writer's frame-ref merge ----------------------------

NOW = 1_000_000.0
WINDOW = 7 * 86400


def _double(bead, main, frame_holder, frame):
    row = ConflictRow(
        "issues", bead, bead, {"assignee": main}, {"assignee": frame_holder}, "modified", "modified"
    )
    return row, frame_merge.double_claims([row], frame)[0]


def _outcome(frame, *claims):
    return FrameMergeOutcome(HIVE, frame, Status.CONFLICT, NOW, double_claims=tuple(claims))


class Posts:
    def __init__(self):
        self.posts = []

    def __call__(self, bead, text):
        self.posts.append((bead, text))


def _pass(tmp_path, outcomes, posts, at=NOW):
    ctx = frame_merge.WriterContext(HIVE, object(), "a")
    return frame_merge.report_double_claims(
        ctx, outcomes, comment=posts, now=lambda: at, ledger=tmp_path / "double-claims.json"
    )


def _count(tmp_path, at=NOW):
    return double_claims.counts(WINDOW, now=lambda: at, path=tmp_path / "double-claims.json")


def test_double_claim_by_two_frames_is_one_comment_and_one_count(tmp_path):
    _, claim = _double("fm-1", "frame-a", "frame-b", "b")
    posts = Posts()
    assert _pass(tmp_path, [_outcome("b", claim)], posts) == ["fm-1"]
    [(bead, text)] = posts.posts
    assert bead == "fm-1" and "frame-a" in text and "frame-b" in text
    assert _count(tmp_path) == {HIVE: 1}


def test_the_same_merge_seen_again_adds_no_comment_and_no_count(tmp_path):
    _, claim = _double("fm-1", "frame-a", "frame-b", "b")
    posts = Posts()
    _pass(tmp_path, [_outcome("b", claim)], posts)
    assert _pass(tmp_path, [_outcome("b", claim)], posts, at=NOW + 60) == []
    assert len(posts.posts) == 1 and _count(tmp_path, NOW + 60) == {HIVE: 1}


def test_three_frames_are_one_comment_naming_all_three_and_one_count(tmp_path):
    _, ab = _double("fm-1", "frame-a", "frame-b", "b")
    _, ac = _double("fm-1", "frame-a", "frame-c", "c")
    posts = Posts()
    assert _pass(tmp_path, [_outcome("b", ab), _outcome("c", ac)], posts) == ["fm-1"]
    [(_, text)] = posts.posts
    assert all(name in text for name in ("frame-a", "frame-b", "frame-c"))
    assert _count(tmp_path) == {HIVE: 1}


def test_a_double_claim_older_than_the_window_is_not_counted_but_its_comment_stays(tmp_path):
    _, claim = _double("fm-1", "frame-a", "frame-b", "b")
    posts = Posts()
    _pass(tmp_path, [_outcome("b", claim)], posts)
    later = NOW + WINDOW + 1
    assert _count(tmp_path, later) == {}
    assert len(posts.posts) == 1
    assert _pass(tmp_path, [_outcome("b", claim)], posts, at=later) == []  # still no new comment


def test_a_failed_comment_is_retried_not_ledgered(tmp_path):
    _, claim = _double("fm-1", "frame-a", "frame-b", "b")

    def down(_bead, _text):
        raise RuntimeError("bd down")

    assert _pass(tmp_path, [_outcome("b", claim)], down) == []
    assert _count(tmp_path) == {}
    posts = Posts()
    assert _pass(tmp_path, [_outcome("b", claim)], posts) == ["fm-1"]


def test_merge_hive_reports_the_double_claim_it_found(tmp_path, monkeypatch):
    """The bh-xwy5x fixture of tests/test_frame_merge.py: a held ref whose conflicting issue
    row carries two assignees."""
    row, claim = _double("fm-1", "frame-a", "frame-b", "b")
    held = FrameMergeOutcome(
        HIVE, "b", Status.CONFLICT, NOW, conflicts=(row,), double_claims=(claim,)
    )
    monkeypatch.setattr(frame_merge, "merge_frame", lambda *_a, **_k: held)
    posts = Posts()
    ctx = frame_merge.WriterContext(HIVE, object(), "a")
    frame_merge.merge_hive(
        ctx,
        now=lambda: NOW,
        path=tmp_path / "frame-merge.json",
        lister=lambda _n: ["b"],
        comment=posts,
        ledger=tmp_path / "double-claims.json",
    )
    assert [b for b, _ in posts.posts] == ["fm-1"] and _count(tmp_path) == {HIVE: 1}


def test_doctor_counts_double_claims_over_the_readiness_window(tmp_path):
    _, claim = _double("fm-1", "frame-a", "frame-b", "b")
    _pass(tmp_path, [_outcome("b", claim)], Posts())
    kwargs = {
        "profile": write_policy.trust_profile({}),
        "host": {},
        "events": tmp_path / "events.jsonl",
        "hive_dir": lambda _e: None,
        "frame_state": tmp_path / "frame-merge.json",
        "sync_state": tmp_path / "sync.json",
        "double_claims": tmp_path / "double-claims.json",
    }
    cfg = {"managed_repos": [{"prefix": HIVE}]}
    inside = write_policy.doctor_data(cfg, now=lambda: NOW, **kwargs)
    assert inside["hives"][0]["double_claims"] == 1
    assert any("1 double claim(s)" in line for line in write_policy.doctor_lines(inside))
    outside = write_policy.doctor_data(cfg, now=lambda: NOW + WINDOW + 1, **kwargs)
    assert outside["hives"][0]["double_claims"] == 0
    assert not any("double claim" in line for line in write_policy.doctor_lines(outside))


# ---- review round 1: gate, writer frame, refresh reuse, claim level --------------------------


def test_the_writer_frame_of_an_open_hive_also_warns(root, monkeypatch):
    """S1: the policy gate is the policy, not "off the writer"; the writer's frame is its own."""
    open_policy = write_policy.EffectivePolicy(
        name="open", profile="open", resolved="open", hive=HIVE
    )
    monkeypatch.setattr(write_policy, "for_dir", lambda *_a, **_k: open_policy)
    monkeypatch.setattr(write_policy, "off_primary", lambda **_k: None)  # this host IS the writer
    monkeypatch.setattr(
        guard, "writer_state", lambda *_a, **_k: (HIVE, "frame-w", SimpleNamespace(frame="frame-w"))
    )
    mine_elsewhere = _claim("fm-7", "frame-x", "component:work")
    own = _claim("fm-9", "frame-w", "component:work")
    printed = []
    out = open_overlap.after_claim(
        {},
        root,
        "fm-1",
        ["component:work"],
        echo=printed.append,
        claims=lambda: [mine_elsewhere, own],
    )
    assert printed == out and len(out) == 1 and "fm-7" in out[0]  # the writer's own fm-9 is skipped


def test_the_overlap_check_never_pulls_itself(root, monkeypatch):
    """S2: the pull is the claim's own refresh, passed in; this module has no pull of its own."""
    assert not hasattr(open_overlap, "_default_pull")
    other = _claim("fm-7", "frame-x", "component:work")
    out = open_overlap.after_claim(
        {},
        root,
        "fm-1",
        ["component:work"],
        claims=lambda: [other],
        is_open=True,
        this_frame=ME,
        echo=lambda _t: None,
    )
    assert len(out) == 1


def test_the_claims_refresh_failure_is_reported_as_the_pull_failed_row(root):
    out = open_overlap.after_claim(
        {},
        root,
        "fm-1",
        ["component:work"],
        refresh_failure="timed out",
        claims=_never,
        is_open=True,
        this_frame=ME,
        echo=lambda _t: None,
    )
    assert len(out) == 1 and "pull failed (timed out)" in out[0]


def _claim_flow(hive, fakebd, monkeypatch, bead, *, warn, seed=True):
    from beadhive import work_lifecycle

    seen = []

    def hook(cfg, main, bead_id, labels, **kwargs):
        seen.append((bead_id, kwargs))
        if warn:
            print(
                "⚠ overlap: fm-7 is in progress on the same module(s)",
                file=__import__("sys").stderr,
            )
        return []

    monkeypatch.setattr(open_overlap, "after_claim", hook)
    if seed:
        fakebd.seed(bead, title="t", description="the brief")
    result = work_lifecycle.claim_single_bead(work.config.load(), "myrepo", bead, "dev/a")
    return result, seen


def test_the_claim_result_is_identical_with_the_hook_warning_and_the_hook_skips_a_reattach(
    hive, fakebd, monkeypatch, capsys
):
    """S5: ClaimResult unchanged by the hook; the hook runs on a first claim only."""
    monkeypatch.setattr(work.worktree, "in_bead_worktree", lambda *_a, **_k: True)
    quiet, seen_quiet = _claim_flow(hive, fakebd, monkeypatch, "mr-21", warn=False)
    loud, seen_loud = _claim_flow(hive, fakebd, monkeypatch, "mr-22", warn=True)
    assert "overlap" in capsys.readouterr().err
    assert len(seen_quiet) == len(seen_loud) == 1
    assert seen_loud[0][1] == {"refresh_failure": ""}
    fields = ("disposition", "actor", "identity")
    assert [getattr(quiet, f) for f in fields] == [getattr(loud, f) for f in fields]
    assert quiet.disposition == "claimed" and quiet.branch.endswith("mr-21")
    again, seen_again = _claim_flow(hive, fakebd, monkeypatch, "mr-21", warn=True, seed=False)
    assert again.disposition != "claimed" and seen_again == []  # a reattach never re-warns


# ---- review round 1: double-claim ledger -------------------------------------------------------


def test_a_later_pass_with_more_frames_extends_the_entry_without_a_second_count(tmp_path):
    """S3: B seen first, then B and C: one follow-up comment, the original ``at``, one count."""
    _, ab = _double("fm-1", "frame-a", "frame-b", "b")
    _, ac = _double("fm-1", "frame-a", "frame-c", "c")
    posts = Posts()
    assert _pass(tmp_path, [_outcome("b", ab)], posts) == ["fm-1"]
    later = NOW + 60
    _pass(tmp_path, [_outcome("b", ab), _outcome("c", ac)], posts, at=later)
    assert len(posts.posts) == 2 and "frame-c" in posts.posts[1][1]
    assert "now also held by frame-c" in posts.posts[1][1]
    assert _count(tmp_path, later) == {HIVE: 1}
    [entry] = json.loads((tmp_path / "double-claims.json").read_text())[HIVE].values()
    assert entry["at"] == NOW and entry["holders"] == ["frame-a", "frame-b", "frame-c"]
    # and the full set seen again, or a subset of it, is silent
    assert _pass(tmp_path, [_outcome("b", ab), _outcome("c", ac)], posts, at=later + 1) == []
    assert _pass(tmp_path, [_outcome("b", ab)], posts, at=later + 2) == []
    assert len(posts.posts) == 2


def test_the_comment_names_each_frame_with_where_its_claim_lives(tmp_path):
    _, claim = _double("fm-1", "frame-a", "frame-b", "b")
    posts = Posts()
    _pass(tmp_path, [_outcome("b", claim)], posts)
    assert "frame-a on main" in posts.posts[0][1]
    assert "frame-b on refs/dolt/frame/b" in posts.posts[0][1]


def test_a_non_numeric_at_in_the_ledger_is_not_counted_and_never_crashes(tmp_path):
    (tmp_path / "double-claims.json").write_text(
        json.dumps({HIVE: {"k": {"at": "soon"}, "j": {"at": NOW, "bead": "fm-2"}}})
    )
    assert _count(tmp_path) == {HIVE: 1}


def test_the_ledger_is_not_rewritten_when_nothing_new_was_posted(tmp_path):
    _, claim = _double("fm-1", "frame-a", "frame-b", "b")
    _pass(tmp_path, [_outcome("b", claim)], Posts())
    ledger = tmp_path / "double-claims.json"
    before = ledger.stat().st_mtime_ns
    _pass(tmp_path, [_outcome("b", claim)], Posts(), at=NOW + 5)
    assert ledger.stat().st_mtime_ns == before


def test_the_ledger_lock_is_not_held_while_the_comment_is_posted(tmp_path):
    import fcntl

    _, claim = _double("fm-1", "frame-a", "frame-b", "b")
    probed = []

    def post(_bead, _text):
        with open(tmp_path / "double-claims.json.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if the report holds it
            probed.append(True)

    assert _pass(tmp_path, [_outcome("b", claim)], post) == ["fm-1"]
    assert probed == [True]


def test_without_a_hive_dir_no_bd_is_called_and_nothing_is_ledgered(tmp_path, monkeypatch):
    """B1: no cwd fallback. A context with no hive_dir posts nowhere."""
    _, claim = _double("fm-1", "frame-a", "frame-b", "b")

    def forbidden(*_a, **_k):
        raise AssertionError("bd must not run without a hive_dir")

    monkeypatch.setattr(double_claims, "bd_commenter", forbidden)
    monkeypatch.chdir(tmp_path)
    ctx = frame_merge.WriterContext(HIVE, object(), "a")  # hive_dir defaults to None
    assert ctx.hive_dir is None
    assert (
        frame_merge.report_double_claims(
            ctx, [_outcome("b", claim)], ledger=tmp_path / "double-claims.json"
        )
        == []
    )
    assert not (tmp_path / "double-claims.json").exists()
