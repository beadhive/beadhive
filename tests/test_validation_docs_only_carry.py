"""A docs-only bead reuses the stateful verdict instead of re-running it (bh-fectxl).

The factory spent 35 full stateful runs (14,035 s) on submits whose own diff was documentation
only. Two code causes, each pinned here against the real evaluator, the real validation ledger
and the real ``paths`` impact backend (whose path ownership depends on which keys are asked
about, unlike the fake backend in ``test_validation_high_water_carry``):

- a high-water root span was resolved over the still-uncarried keys only, so a docs path owned by
  the ``docs`` key read as unowned and fail-closed every root;
- a local-mode bead was measured against the moving integration tip, so other beads' source
  changes that landed after the fork appeared, reversed, in the bead's own receipt.

The fail-closed rules themselves are unchanged: a path no active key owns still voids a root.
"""

from __future__ import annotations

import pytest
from tests.test_validation_high_water_carry import Hive
from tests.test_work_measuring_base import _bead_commit
from tests.test_worktree import _ensure_hive, _git, _gitout

from beadhive import host, validation_ledger, worktree
from beadhive.adapters.impact_paths import PathsImpactBackend
from beadhive.modules.work.domain.impact import AttestKey

DOCS = {"name": "docs", "cmd": "just attest-docs", "selectors": {"paths": "*.md\n"}}
STATEFUL = {"name": "stateful", "cmd": "just attest-stateful", "selectors": {"paths": "src/*\n"}}
STATEFUL_KEY = AttestKey(STATEFUL["name"], STATEFUL["cmd"], selectors=STATEFUL["selectors"])


@pytest.fixture(autouse=True)
def _host():
    host.mint_if_needed()


@pytest.fixture
def hive(tmp_path, monkeypatch):
    hive = Hive(tmp_path, monkeypatch)
    hive.backend = PathsImpactBackend()
    return hive


def _cfg() -> dict:
    return {"work": {"attest": {"keys": [DOCS, STATEFUL]}, "gate": {"carry": {"high_water": True}}}}


def _side_root(hive: Hive, files: dict[str, str], cfg: dict) -> str:
    """Another bead's tree, where stateful ran green; main stays at c0."""
    side = hive.commit(files, "another bead")
    validation_ledger.record(hive.entry, side, STATEFUL["cmd"], 0, cfg=cfg)
    hive.git("reset", "-q", "--hard", hive.c0)
    return side


def test_docs_only_head_carries_stateful_from_a_root_whose_span_only_docs_owns(hive) -> None:
    """Outcome row: base has no stateful run, newest root differs from head only in docs paths
    -> stateful carried from the root, never run."""
    cfg = _cfg()
    side = _side_root(hive, {"docs/other.md": "another bead's doc"}, cfg)
    head = hive.commit({"docs/mine.md": "this bead's doc"}, "docs-only bead")

    rc, ran, out, spy = hive.land(hive.c0, head, cfg)

    assert rc == 0
    assert ran == ["just attest-docs"]  # docs changed; stateful is not re-run
    assert (hive.tree(side), hive.tree(head)) in spy.spans
    found = validation_ledger.key_verdict(hive.entry, head, STATEFUL_KEY, cfg=cfg)
    assert found.state == validation_ledger.KeyVerdictState.CARRIED
    assert (found.record or {})["source_tree"] == hive.tree(side)
    assert f"stateful: carried from root {hive.tree(side)[:12]}" in out
    assert "skipped: unowned" not in out


def test_a_path_no_active_key_owns_still_voids_the_root(hive) -> None:
    """Outcome row: the root span holds a path owned by no catalog key -> fail closed, run."""
    cfg = _cfg()
    side = _side_root(hive, {"docs/spikes/scripts/probe.sh": "#!/bin/sh\n"}, cfg)
    head = hive.commit({"docs/mine.md": "this bead's doc"}, "docs-only bead")

    rc, ran, out, _spy = hive.land(hive.c0, head, cfg)

    assert rc == 0
    assert sorted(ran) == ["just attest-docs", "just attest-stateful"]
    assert f"high-water root {hive.tree(side)[:12]} skipped: unowned paths" in out
    assert "docs/spikes/scripts/probe.sh" in out


def test_a_root_whose_span_touches_stateful_inputs_still_runs(hive) -> None:
    """Outcome row: the root differs from head in a stateful-selected path -> run."""
    cfg = _cfg()
    _side_root(hive, {"src/app.py": "print('other bead')\n"}, cfg)
    head = hive.commit({"docs/mine.md": "this bead's doc"}, "docs-only bead")

    rc, ran, _out, _spy = hive.land(hive.c0, head, cfg)

    assert rc == 0
    assert sorted(ran) == ["just attest-docs", "just attest-stateful"]


def test_local_mode_selective_base_is_the_fork_point_after_main_moved(tmp_path, monkeypatch):
    """Outcome row: local mode, main gained another bead's source change after the fork ->
    the selective base is the fork point and the bead's receipt names only its own paths."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: False)
    _, target, branch = worktree.ensure(cfg, "mr", "mr-1")
    _bead_commit(target, "notes.md")
    fork = _gitout("rev-parse", "main", cwd=repo)
    (repo / "src.py").write_text("another bead's source change")
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "feat(other): lands after the fork", cwd=repo)

    base = worktree.measuring_base(cfg, entry, "mr-1", fork_of=branch)

    assert base == fork
    assert _gitout("diff", "--name-only", base, branch, cwd=repo) == "notes.md"
    # Without fork_of the measuring verbs keep the integration branch name.
    assert worktree.measuring_base(cfg, entry, "mr-1") == "main"
