"""Worktree self-checks — the money paths: naming/templating, session sortability,
declarative init-rule evaluation, and the path-prefix 'managed' filter."""

from __future__ import annotations

import datetime
import json
import os
import socket
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer

from beadhive import (
    config,
    ghpr,
    host,
    orca,
    plugins,
    registry,
    validation_ledger,
    validation_records,
    worktree,
    worktree_binding_reconcile,
    worktree_bindings,
    worktree_git,
    worktree_state_adapters,
    wt_status,
)
from beadhive.integrations.herdr.workspace_binding import HerdrWorkspaceBinding
from beadhive.modules.worktrees import WorktreeSpec
from beadhive.run import run
from beadhive_worktrees.testing import InMemoryBeadStateLookup
from harness.fake_herdr_cli import FakeHerdrCli

UTC = datetime.UTC

# git pre-commit hooks export GIT_DIR / GIT_INDEX_FILE / GIT_WORK_TREE, which would override
# `-C` and point these subprocess git calls at the outer repo — scrub them so the suite is
# hermetic whether run bare or inside a hook.
_CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _use_store(monkeypatch, lookup: InMemoryBeadStateLookup) -> InMemoryBeadStateLookup:
    """Substitute the hive's bead store at the `BeadStateLookup` port (bh-qdezo.9) — the one
    consumer-boundary seam for every worktree bead-state read."""
    monkeypatch.setattr(worktree_state_adapters, "BEAD_STATE_LOOKUP", lookup)
    return lookup


@pytest.fixture(autouse=True)
def _minted_host_identity():
    """The verify-dir liveness marker + validation-ledger stamp key on `host.host_id()`
    (bh-ytbb.4), not `socket.gethostname()` — mint `host.yaml` up front, same as `bh config
    init` does in real use, since the shared `_sandbox_bh_home` fixture (tests/conftest.py)
    only seeds `config.yaml`."""
    host.mint_if_needed()


def _git(*args, cwd):
    run(["git", *args], cwd=str(cwd), check=True, capture=True, env=_CLEAN_ENV)


# ---- naming / templating ----------------------------------------------------
# The pure bead/raw/batch naming table lives with the policy in beadhive-worktrees
# (packages/beadhive-worktrees/tests/test_policy.py, bh-qdezo.9); root keeps the config, clock,
# and entropy wiring of `_branch_and_leaf`.


def test_branch_and_leaf_session_fallback():
    now = datetime.datetime(2026, 6, 27, 14, 30, 22, tzinfo=UTC)
    br, leaf = worktree._branch_and_leaf({}, now=now, rand="abcd")
    assert br == "wt/session/20260627T143022Z-abcd"
    assert leaf == "20260627t143022z-abcd"  # last segment; sanitize lowercases the leaf


def test_session_ids_sort_chronologically():
    earlier = worktree._session_id(datetime.datetime(2026, 6, 27, 14, 30, 22, tzinfo=UTC), "ffff")
    later = worktree._session_id(datetime.datetime(2026, 6, 27, 14, 30, 23, tzinfo=UTC), "0000")
    assert earlier < later  # ts is fixed-width & leads, so lexical == chronological
    assert sorted([later, earlier]) == [earlier, later]


def test_safety_ref_parser_owns_only_the_exact_namespace():
    ref = worktree.parse_safety_ref("wt/bead/issue/bh-a.2.refine-20260902T031122Z", "a" * 40)
    assert ref is not None
    assert (ref.branch, ref.bead_id, ref.label, ref.session, ref.sha) == (
        "wt/bead/issue/bh-a.2",
        "bh-a.2",
        "refine",
        "20260902T031122Z",
        "a" * 40,
    )
    assert worktree.parse_safety_ref("topic.refine-20260902T031122Z") is None
    assert worktree.parse_safety_ref("wt/bead/issue/bh-a.2.refined-20260902T031122Z") is None
    assert worktree.parse_safety_ref("wt/bead/issue/bh-a.2.refine-latest") is None
    custom = worktree.parse_safety_ref("wt/wip/custom.premerge-20260902T031122Z-abcd")
    assert custom is not None
    assert custom.branch == "wt/wip/custom" and custom.bead_id == ""


def test_delete_safety_refs_is_exact_idempotent_and_keeps_foreign_refs(tmp_path, monkeypatch):
    _cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/mr-safe"
    _git("branch", branch, cwd=repo)
    owned = f"{branch}.refine-20260902T031122Z"
    premerge = f"{branch}.premerge-20260902T031123Z-abcd"
    foreign = f"{branch}.refine-latest"
    other = "wt/bead/issue/mr-other.refine-20260902T031124Z"
    custom = "wt/wip/custom.refine-20260902T031125Z-abcd"
    for name in (owned, premerge, foreign, other, custom):
        _git("branch", name, cwd=repo)

    deleted, failed = worktree.delete_safety_refs(entry, branch, labels=("refine",))
    assert deleted == [owned]
    assert failed == []
    assert _gitout("branch", "--list", foreign, cwd=repo) == foreign
    assert _gitout("branch", "--list", premerge, cwd=repo) == premerge
    assert _gitout("branch", "--list", other, cwd=repo) == other
    assert worktree.delete_safety_refs(entry, branch, labels=("refine",)) == ([], [])

    deleted, failed = worktree.delete_safety_refs(entry, "wt/wip/custom", labels=("refine",))
    assert deleted == [custom] and failed == []


def test_delete_safety_refs_uses_observed_sha_as_concurrency_fence(monkeypatch):
    ref = worktree.parse_safety_ref("wt/bead/issue/mr-race.refine-20260902T031122Z", "1" * 40)
    assert ref is not None
    entry = {"provider": "github", "org": "myorg", "repo": "myrepo"}
    monkeypatch.setattr(registry, "hive_dir", lambda _entry: Path("/repo"))
    monkeypatch.setattr(worktree_git, "impl_safety_refs", lambda *a, **k: [ref])
    calls = []

    def refused(cmd, **_kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stdout="", stderr="moved")

    monkeypatch.setattr(worktree, "_run_git", refused)
    deleted, failed = worktree.delete_safety_refs(entry, ref.branch)

    assert deleted == [] and failed == [ref.name]
    assert calls == [
        [
            "git",
            "-C",
            "/repo",
            "update-ref",
            "-d",
            f"refs/heads/{ref.name}",
            ref.sha,
        ]
    ]


def test_bead_branch_template_override():
    cfg = {"worktrees": {"bead_branch": "wip/{id}"}}  # template is the suffix; wt/ still added
    assert worktree._branch_and_leaf(cfg, bead="x-1") == ("wt/wip/x-1", "x-1")


# ---- init rules -------------------------------------------------------------


def test_run_init_respects_if_exists_and_tolerates_failure(tmp_path):
    (tmp_path / "trigger.txt").write_text("")
    cfg = {
        "worktrees": {
            "init": [
                {"if_exists": "trigger.txt", "run": "touch matched.marker"},
                {"if_exists": "absent.txt", "run": "touch unmatched.marker"},
                {"run": "false"},  # always-run failure must warn, not raise
            ]
        }
    }
    worktree.run_init(cfg, {}, tmp_path)  # no exception
    assert (tmp_path / "matched.marker").exists()
    assert not (tmp_path / "unmatched.marker").exists()


def test_run_init_surfaces_a_summary_of_failed_rules(tmp_path, capsys):
    """bh-rcroq: a per-rule ⚠ is easy to miss in a wall of output — run_init also re-surfaces
    every failure as a one-line summary after the loop, so a silently-skipped step (like the
    `repowise init` bad-flag regression) is visible without becoming fatal."""
    cfg = {"worktrees": {"init": [{"run": "false"}, {"run": "sh -c 'exit 3'"}]}}
    worktree.run_init(cfg, {}, tmp_path)  # still no exception
    err = capsys.readouterr().err
    assert "2 optional provisioning rule(s) failed" in err
    assert "false" in err and "exit 3" in err


def test_config_example_justfile_rule_is_probe_guarded():
    """The shipped default just-setup rule probes for the recipe: template YAML parses, the
    rule shell-splits cleanly, and a repo without a `setup` recipe gets a quiet info echo —
    never the warn path (`just setup` is not run blind)."""
    import shlex

    import yaml

    cfg = yaml.safe_load(config.template("config.example.yaml").read_text())
    rules = [r for r in cfg["worktrees"]["init"] if r.get("if_exists") == "justfile"]
    assert len(rules) == 1
    argv = shlex.split(rules[0]["run"])
    assert argv[:2] == ["sh", "-c"]
    assert "just --show setup" in argv[2]  # probe before running
    assert "just setup: not configured in this repo" in argv[2]  # quiet info fallback


def test_run_init_appends_per_hive_rules(tmp_path):
    cfg = {"worktrees": {"init": [{"run": "touch global.marker"}]}}
    entry = {"worktree_init": [{"run": "touch hive.marker"}]}
    worktree.run_init(cfg, entry, tmp_path)
    assert (tmp_path / "global.marker").exists()
    assert (tmp_path / "hive.marker").exists()


_VERIFY_RULES = {
    "worktrees": {
        "init": [
            {"run": "touch flagged.marker", "verify": True},
            {"run": "touch unflagged.marker"},
        ]
    }
}


def test_run_init_verify_only_filters_to_flagged_rules(tmp_path):
    """verify_only (the clean_checkout pass, bh-7k1p) runs ONLY rules flagged verify: true —
    unflagged seat provisioning never fires per validation."""
    worktree.run_init(_VERIFY_RULES, {}, tmp_path, verify_only=True)
    assert (tmp_path / "flagged.marker").exists()
    assert not (tmp_path / "unflagged.marker").exists()


def test_run_init_default_mode_runs_flagged_and_unflagged(tmp_path):
    """verify: true opts a rule IN to verify checkouts — it does not opt it OUT of the normal
    _do_add create pass, where both flagged and unflagged rules run."""
    worktree.run_init(_VERIFY_RULES, {}, tmp_path)
    assert (tmp_path / "flagged.marker").exists()
    assert (tmp_path / "unflagged.marker").exists()


# ---- declared toolchains are knowledge-only (bh-d0kb, revised) ---------------


def test_rules_ignore_declared_toolchain():
    """A declaration NEVER contributes init rules — knowledge-only (the revised bh-d0kb
    decision): nothing runs because of a `toolchain:` key, global or per-hive."""
    assert worktree._rules({"worktrees": {"toolchain": "uv"}}, {}) == []
    assert worktree._rules({"worktrees": {"toolchain": ["uv", "just"]}}, {}) == []
    assert worktree._rules({}, {"toolchain": "npm"}) == []
    assert worktree._rules({}, {}) == []  # unset stays today's empty default


def test_rules_come_from_explicit_config_only():
    """Global worktrees.init + the hive's worktree_init are the whole rule set, with or
    without a declaration alongside."""
    cfg = {"worktrees": {"toolchain": "uv", "init": [{"run": "echo explicit"}]}}
    assert worktree._rules(cfg, {}) == [{"run": "echo explicit"}]
    entry = {"worktree_init": [{"run": "echo hive"}], "toolchain": "npm"}
    assert worktree._rules({"worktrees": {"toolchain": "uv"}}, entry) == [{"run": "echo hive"}]
    assert worktree._rules(cfg, entry) == [{"run": "echo explicit"}, {"run": "echo hive"}]


def test_run_init_never_runs_toolchain_template_rules(tmp_path):
    """End-to-end through run_init: even a registry override carrying a live suggested
    rule executes nothing — suggestions are propose-only, never provisioning."""
    cfg = {
        "worktrees": {
            "toolchain": "mytc",
            "toolchains": {"mytc": {"suggested_init": [{"run": "touch tc.marker"}]}},
        }
    }
    worktree.run_init(cfg, {}, tmp_path)
    assert not (tmp_path / "tc.marker").exists()


def test_init_rule_fingerprint_is_mapping_order_independent_but_rule_order_sensitive():
    first = {
        "worktrees": {
            "init": [
                {"run": "echo first", "if_exists": "one"},
                {"run": "echo second"},
            ]
        }
    }
    same = {
        "worktrees": {
            "init": [
                {"if_exists": "one", "run": "echo first"},
                {"run": "echo second"},
            ]
        }
    }
    reversed_rules = {"worktrees": {"init": list(reversed(first["worktrees"]["init"]))}}

    assert worktree._init_rules_fingerprint(first, {}) == worktree._init_rules_fingerprint(same, {})
    assert worktree._init_rules_fingerprint(first, {}) != worktree._init_rules_fingerprint(
        reversed_rules, {}
    )


def test_ensure_warns_on_init_rule_drift_without_running_or_disturbing_wip(
    tmp_path, monkeypatch, capsys
):
    cfg, _entry, _repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["worktrees"] = {"init": [{"run": "touch first.marker"}]}
    _, target, branch = worktree.ensure(cfg, "mr", "ag-epic.3")
    (target / "wip.txt").write_text("in progress")
    capsys.readouterr()

    cfg["worktrees"]["init"] = [{"run": "touch changed.marker"}]
    _, reused, reused_branch = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert reused == target and reused_branch == branch
    assert (target / "wip.txt").read_text() == "in progress"
    assert not (target / "changed.marker").exists(), "reuse only detects; it never runs rules"
    err = capsys.readouterr().err
    assert "worktree init rules changed" in err
    assert f'bh wt init "{target}"' in err


def test_explicit_init_refreshes_drift_stamp_and_failed_init_does_not(
    tmp_path, monkeypatch, capsys
):
    cfg, _entry, _repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["worktrees"] = {"init": [{"run": "touch first.marker"}]}
    _, target, _branch = worktree.ensure(cfg, "mr", "ag-epic.3")
    monkeypatch.setattr(config, "load", lambda: cfg)

    cfg["worktrees"]["init"] = [{"run": "touch refreshed.marker"}]
    worktree.init_existing(target)
    assert (target / "refreshed.marker").exists()
    capsys.readouterr()
    worktree.ensure(cfg, "mr", "ag-epic.3")
    assert "worktree init rules changed" not in capsys.readouterr().err

    cfg["worktrees"]["init"] = [{"run": "false"}]
    worktree.init_existing(target)
    capsys.readouterr()
    worktree.ensure(cfg, "mr", "ag-epic.3")
    assert "worktree init rules changed" in capsys.readouterr().err


def test_legacy_unstamped_worktree_warns_only_when_rules_are_configured(
    tmp_path, monkeypatch, capsys
):
    cfg, _entry, _repo = _ensure_hive(tmp_path, monkeypatch)
    _, target, _branch = worktree.ensure(cfg, "mr", "ag-epic.3")
    _git("config", "--worktree", "--unset-all", "beadhive.initRulesFingerprint", cwd=target)

    worktree.ensure(cfg, "mr", "ag-epic.3")
    assert "worktree init rules changed" not in capsys.readouterr().err

    cfg["worktrees"] = {"init": [{"run": "touch required.marker"}]}
    worktree.ensure(cfg, "mr", "ag-epic.3")
    assert "worktree init rules changed" in capsys.readouterr().err
    assert not (target / "required.marker").exists()


# ---- integration_base climb -------------------------------------------------


def _mol_hive(tmp_path, monkeypatch):
    """A real one-commit hive clone under GIT_WORKSPACE; returns its managed_repos entry."""
    ws_root = tmp_path / "ws"
    repo = ws_root / "github" / "myorg" / "myrepo"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    (repo / "f.txt").write_text("hi")
    _git("add", "f.txt", cwd=repo)
    _git("commit", "-qm", "init", cwd=repo)
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    return {"provider": "github", "org": "myorg", "repo": "myrepo", "prefix": "mr"}, repo


def test_integration_base_one_hop_epic_present(tmp_path, monkeypatch):
    """1-hop: a child's nearest container is its parent epic's wt/bead/epic/<epic> branch."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/ag-epic", cwd=repo)  # epic kicked off → container present
    assert worktree.integration_base(entry, "ag-epic.3", "main") == "wt/bead/epic/ag-epic"


def test_integration_base_two_hop_workstream_present(tmp_path, monkeypatch):
    """2-hop: nearest-first — a grandchild lands on its epic when that container exists, even
    though a workstream container exists one tier above."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/ws", cwd=repo)  # workstream container (grandparent)
    _git("branch", "wt/bead/epic/ws.2", cwd=repo)  # epic container (parent) — nearest wins
    assert worktree.integration_base(entry, "ws.2.5", "main") == "wt/bead/epic/ws.2"


def test_integration_base_two_hop_climbs_to_workstream(tmp_path, monkeypatch):
    """2-hop climb: with only the workstream container present, an epic <ws>.<n> lands on the
    workstream — its own epic container isn't opened (it IS the container being resolved for)."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/ws", cwd=repo)  # workstream container only
    assert worktree.integration_base(entry, "ws.2", "main") == "wt/bead/epic/ws"


def test_integration_base_zero_hop_no_container(tmp_path, monkeypatch):
    """0-hop: no container branch anywhere in the chain → the hive integration branch (main)."""
    entry, _ = _mol_hive(tmp_path, monkeypatch)  # no container branches
    assert worktree.integration_base(entry, "ag-epic.3", "main") == "main"


def test_integration_base_reuses_supplied_bead_row(tmp_path, monkeypatch):
    """A caller that already read the bead does not spawn another bd show for the leaf."""
    entry, _ = _mol_hive(tmp_path, monkeypatch)

    store = _use_store(monkeypatch, InMemoryBeadStateLookup())

    assert worktree.integration_base(entry, "ag-epic.3", "main", {"parent": ""}) == "main"
    assert store.shows == [], "integration_base repeated an already-supplied bd show"


def test_integration_base_no_dot_is_root(tmp_path, monkeypatch):
    """A dotless (top-level) id has no parent to climb to → integration (main)."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/ag-epic", cwd=repo)  # present, but the id itself is the root
    assert worktree.integration_base(entry, "ag-epic", "main") == "main"


def test_integration_base_skips_issue_type_ancestor(tmp_path, monkeypatch):
    """A sub-bead of an ISSUE (xn3o.5.1) finds no container at its parent (that ref lives under
    issue/, not a CONTAINER_TYPE), so the climb walks past it to the epic — fixing the latent
    single-hop bug that would have targeted integration directly."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/issue/xn3o.5", cwd=repo)  # parent is a leaf issue, not a container
    _git("branch", "wt/bead/epic/xn3o", cwd=repo)  # grandparent epic container
    assert worktree.integration_base(entry, "xn3o.5.1", "main") == "wt/bead/epic/xn3o"


# ---- parent-link resolution (bh-2m6v: re-parent/split) ----------------------


def _fake_bd_show(monkeypatch, parents: dict, status: dict | None = None):
    """Serve a synthetic parent map from the `BeadStateLookup` port the parent-link climb reads."""
    status = status or {}
    records = {
        bead: {"parent": parents.get(bead, ""), "status": status.get(bead, "in_progress")}
        for bead in {*parents, *status}
    }
    _use_store(monkeypatch, InMemoryBeadStateLookup(records))


def test_integration_base_reparented_child_follows_parent_link(tmp_path, monkeypatch):
    """A child re-parented under a NEW epic but keeping its birth `<oldepic>.<n>` dotted id lands
    on its parent-link container — not the stale prefix (whose container is gone)."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/ji4p", cwd=repo)  # new parent container; vwhk container is gone
    _fake_bd_show(monkeypatch, {"vwhk.3": "ji4p"})
    assert worktree.integration_base(entry, "vwhk.3", "main") == "wt/bead/epic/ji4p"


def test_integration_base_prefers_parent_link_over_stale_prefix(tmp_path, monkeypatch):
    """When BOTH the stale-prefix container and the parent-link container exist, the parent-link
    (source of truth after a re-parent) wins."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/vwhk", cwd=repo)  # stale birth container still lingers
    _git("branch", "wt/bead/epic/ji4p", cwd=repo)  # real parent after re-parent
    _fake_bd_show(monkeypatch, {"vwhk.3": "ji4p"})
    assert worktree.integration_base(entry, "vwhk.3", "main") == "wt/bead/epic/ji4p"


def test_container_conflict_flags_live_disagreement(tmp_path, monkeypatch):
    """A re-parent that leaves BOTH containers live is a genuine ambiguity a merge must refuse."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/vwhk", cwd=repo)
    _git("branch", "wt/bead/epic/ji4p", cwd=repo)
    _fake_bd_show(monkeypatch, {"vwhk.3": "ji4p"})
    assert worktree.container_conflict(entry, "vwhk.3", "main") == (
        "wt/bead/epic/vwhk",
        "wt/bead/epic/ji4p",
    )


def test_container_conflict_none_when_prefix_gone(tmp_path, monkeypatch):
    """The unambiguous re-parent case (stale container gone) is NOT a conflict — trust the link."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/ji4p", cwd=repo)
    _fake_bd_show(monkeypatch, {"vwhk.3": "ji4p"})
    assert worktree.container_conflict(entry, "vwhk.3", "main") is None


def test_container_conflict_none_when_link_agrees(tmp_path, monkeypatch):
    """A never-reparented child (id prefix == parent link) is never a conflict."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/ag-epic", cwd=repo)
    _fake_bd_show(monkeypatch, {"ag-epic.3": "ag-epic"})
    assert worktree.container_conflict(entry, "ag-epic.3", "main") is None


def test_container_epic_closed_detects_landed_container(tmp_path, monkeypatch):
    """A container branch whose epic is closed is a landed container a merge must not resurrect."""
    entry, repo = _mol_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/epic/vwhk", cwd=repo)
    _fake_bd_show(monkeypatch, {}, status={"vwhk": "closed"})
    assert worktree.container_epic_closed(entry, "wt/bead/epic/vwhk") is True
    assert worktree.container_epic_closed(entry, "main") is False


def test_ensure_integration_branch_nested_epic_forks_off_workstream(tmp_path, monkeypatch):
    """A nested epic <ws>.<epic> seat (ensure kind='epic', the retired ensure_integration_branch)
    opens its container off the workstream container (integration_base one tier up), not off main
    — so it sees the workstream's assembled work."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    # workstream container carries a commit main does not have
    _git("checkout", "-q", "-b", "wt/bead/epic/ws", cwd=repo)
    (repo / "ws.txt").write_text("workstream work")
    _git("add", "ws.txt", cwd=repo)
    _git("commit", "-qm", "workstream-only commit", cwd=repo)
    _git("checkout", "-q", "main", cwd=repo)

    _, target, branch = worktree.ensure(cfg, "mr", bead="ws.3", kind="epic")
    assert branch == "wt/bead/epic/ws.3"
    # the nested container forked off the workstream, so it contains the workstream-only commit
    assert (target / "ws.txt").exists()
    assert worktree.is_merged(entry, "wt/bead/epic/ws", "wt/bead/epic/ws.3") is True


# ---- is_merged + bead_and_parent --------------------------------------------


def _ancestry_hive(tmp_path, monkeypatch):
    """Two-commit hive: base commit on main, then a feature branch with one extra commit."""
    ws_root = tmp_path / "ws"
    repo = ws_root / "github" / "myorg" / "myrepo"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    (repo / "base.txt").write_text("base")
    _git("add", "base.txt", cwd=repo)
    _git("commit", "-qm", "base commit", cwd=repo)

    # feature branch with an extra commit not on main
    _git("checkout", "-q", "-b", "wt/bead/issue/my-bead", cwd=repo)
    (repo / "feat.txt").write_text("feature")
    _git("add", "feat.txt", cwd=repo)
    _git("commit", "-qm", "feature commit", cwd=repo)
    _git("checkout", "-q", "main", cwd=repo)

    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    entry = {"provider": "github", "org": "myorg", "repo": "myrepo", "prefix": "mr"}
    return entry, repo


def test_is_merged_returns_true_when_branch_is_ancestor(tmp_path, monkeypatch):
    entry, repo = _ancestry_hive(tmp_path, monkeypatch)
    # Merge the feature branch into main so it becomes an ancestor
    _git("merge", "--no-ff", "-m", "merge feature", "wt/bead/issue/my-bead", cwd=repo)
    assert worktree.is_merged(entry, "wt/bead/issue/my-bead", "main") is True


def test_is_merged_returns_false_when_branch_is_not_ancestor(tmp_path, monkeypatch):
    entry, repo = _ancestry_hive(tmp_path, monkeypatch)
    # Branch not merged — feature commit is not reachable from main
    assert worktree.is_merged(entry, "wt/bead/issue/my-bead", "main") is False


# ---- unlanded_reason: GitHub squash-merge detection via gh (bh-v0wu) ---------


def _squash_landed_hive(tmp_path, monkeypatch):
    """A branch with TWO commits squash-merged into main by hand: not an ancestor, and the
    single squash commit patch-id-matches neither original — exactly the GitHub squash-merge
    shape that defeats every local landed signal."""
    entry, repo = _ancestry_hive(tmp_path, monkeypatch)
    _git("checkout", "-q", "wt/bead/issue/my-bead", cwd=repo)
    (repo / "feat2.txt").write_text("more")
    _git("add", "feat2.txt", cwd=repo)
    _git("commit", "-qm", "feature commit 2", cwd=repo)
    _git("checkout", "-q", "main", cwd=repo)
    _git("merge", "--squash", "wt/bead/issue/my-bead", cwd=repo)
    _git("commit", "-qm", "feature (#7)", cwd=repo)
    # sanity: the squash defeats plain ancestry
    assert worktree.is_merged(entry, "wt/bead/issue/my-bead", "main") is False
    _bead_metadata(monkeypatch, {})
    return entry, repo


def _bead_metadata(monkeypatch, metadata):
    lookup = worktree.worktree_state_adapters.BEAD_STATE_LOOKUP
    monkeypatch.setattr(lookup, "show", lambda _bead, _main: {"metadata": metadata})


def _fake_gh(monkeypatch, rows):
    """Patch the ghpr.run seam to serve `rows` for any `gh pr list`; returns the call log."""
    calls = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout=json.dumps(rows), stderr="")

    monkeypatch.setattr(ghpr, "run", fake_run)
    monkeypatch.setattr(ghpr, "available", lambda: True)
    return calls


@pytest.mark.parametrize("field", ["headRefOid", "commits", "other"])
def test_unlanded_reason_accepts_the_commits_of_a_merged_pr(tmp_path, monkeypatch, field):
    """No close_reason, no ancestry, no patch-id match — but a MERGED PR contained the branch's
    tip, so the seat classifies LANDED (the bh-v0wu 'UNMERGED forever' fix). A PR that merged
    without that commit proves nothing about it (bh-h6qhet)."""
    entry, repo = _squash_landed_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/my-bead"
    tip = worktree._ref_sha(repo, branch)
    pr = {"number": 7, "state": "MERGED", "headRefOid": "0" * 40, "commits": [{"oid": "1" * 40}]}
    if field != "other":
        pr[field] = tip if field == "headRefOid" else [{"oid": tip}]
    calls = _fake_gh(monkeypatch, [pr])

    reason = worktree.unlanded_reason(entry, branch, "main")

    assert bool(reason) is (field == "other")
    (call,) = calls  # exactly one gh probe: pr list --state merged --head <branch>
    assert call[call.index("--state") + 1] == "merged"
    assert call[call.index("--head") + 1] == "wt/bead/issue/my-bead"


def test_unlanded_reason_without_any_signal(tmp_path, monkeypatch):
    """Same squash shape but GitHub has no merged PR for the head → conservative UNMERGED."""
    entry, _repo = _squash_landed_hive(tmp_path, monkeypatch)
    _fake_gh(monkeypatch, [])

    reason = worktree.unlanded_reason(entry, "wt/bead/issue/my-bead", "main")

    assert "holds commits not shown to have landed on main" in reason
    assert "worktree mark-landed my-bead --hive" in reason and "worktree rm my-bead" in reason


@pytest.mark.parametrize("failure", ["absent", "failed", "unreadable"])
def test_unlanded_reason_says_when_github_could_not_be_checked(tmp_path, monkeypatch, failure):
    entry, _repo = _squash_landed_hive(tmp_path, monkeypatch)
    answer = SimpleNamespace(returncode=int(failure == "failed"), stdout="not json", stderr="")
    monkeypatch.setattr(ghpr, "run", lambda *_a, **_k: answer)
    monkeypatch.setattr(ghpr, "available", lambda: failure != "absent")

    reason = worktree.unlanded_reason(entry, "wt/bead/issue/my-bead", "main")

    assert reason.startswith("GitHub could not be checked for its merged pull request")
    assert "not shown to have landed" not in reason


def test_unlanded_reason_recorded_tip_short_circuits_git_cherry_and_gh(tmp_path, monkeypatch):
    """The tip that `mark-landed` recorded is enough: neither git cherry nor gh is asked."""
    entry, repo = _squash_landed_hive(tmp_path, monkeypatch)

    def boom(*_a, **_k):
        raise AssertionError("asked despite a recorded tip")

    monkeypatch.setattr(ghpr, "run", boom)
    monkeypatch.setattr(worktree, "_all_cherry_landed", boom)
    branch = "wt/bead/issue/my-bead"
    _bead_metadata(monkeypatch, {"git.landed_tip": worktree._ref_sha(repo, branch)})

    assert worktree.unlanded_reason(entry, branch, "main", "merged") == ""


def test_unlanded_reason_gh_probe_only_for_github_backed_hives(tmp_path, monkeypatch):
    """A non-GitHub hive never shells out to gh — the probe is guarded, best-effort."""
    entry, _repo = _squash_landed_hive(tmp_path, monkeypatch)
    entry = {**entry, "provider": "gitlab"}

    def boom(*_a, **_k):
        raise AssertionError("gh probed for a non-github hive")

    monkeypatch.setattr(ghpr, "run", boom)
    monkeypatch.setattr(ghpr, "available", lambda: True)
    assert worktree.unlanded_reason(entry, "wt/bead/issue/my-bead", "main")


def test_bead_and_parent_primary_parses_id_from_real_ref(tmp_path, monkeypatch):
    """Primary path: the bead id is parsed from the real wt/bead/<type>/<id> ref (dots preserved,
    unlike the dashed dir leaf) supplied by managed()."""
    entry, repo = _ancestry_hive(tmp_path, monkeypatch)
    wts_root = tmp_path / "wts"
    monkeypatch.setenv("BH_WORKTREES", str(wts_root))
    wt_path = wts_root / "github" / "myorg" / "myrepo" / "bc-88vi-1"  # dashed dir leaf

    bead_id, parent = worktree.bead_and_parent(
        entry, str(wt_path), "main", branch="wt/bead/issue/bc-88vi.1"
    )
    assert bead_id == "bc-88vi.1"  # dot preserved from the ref, not the dashed leaf
    assert parent == "main"  # no container ancestor → integration


def test_bead_and_parent_resolves_bead_id_and_integration(tmp_path, monkeypatch):
    """Fallback path: a wt/bead/issue/<id> worktree path resolves to (bead_id, integration) when
    no container branch exists."""
    entry, repo = _ancestry_hive(tmp_path, monkeypatch)
    wts_root = tmp_path / "wts"
    monkeypatch.setenv("BH_WORKTREES", str(wts_root))

    # Create the shadow path for the worktree
    wt_path = wts_root / "github" / "myorg" / "myrepo" / "my-bead"
    wt_path.mkdir(parents=True)

    bead_id, parent = worktree.bead_and_parent(entry, str(wt_path), "main")
    assert bead_id == "my-bead"
    assert parent == "main"  # no container → falls back to integration


def test_bead_and_parent_resolves_container_branch_when_present(tmp_path, monkeypatch):
    """Parent resolves to the parent epic's container branch wt/bead/epic/<epic> when it exists."""
    entry, repo = _ancestry_hive(tmp_path, monkeypatch)
    wts_root = tmp_path / "wts"
    monkeypatch.setenv("BH_WORKTREES", str(wts_root))

    # Simulate a leaf child of a started epic: leaf branch + parent container branch
    _git("branch", "wt/bead/issue/my-epic.3", cwd=repo)
    _git("branch", "wt/bead/epic/my-epic", cwd=repo)

    wt_path = wts_root / "github" / "myorg" / "myrepo" / "my-epic.3"
    wt_path.mkdir(parents=True)

    bead_id, parent = worktree.bead_and_parent(entry, str(wt_path), "main")
    assert bead_id == "my-epic.3"
    assert parent == "wt/bead/epic/my-epic"


def test_bead_and_parent_returns_none_for_non_bead_worktree(tmp_path, monkeypatch):
    """A batch/session worktree (no wt/bead/<type>/<leaf> branch) returns (None, integration)."""
    entry, repo = _ancestry_hive(tmp_path, monkeypatch)
    wts_root = tmp_path / "wts"
    monkeypatch.setenv("BH_WORKTREES", str(wts_root))

    # Session-style leaf with no corresponding wt/bead/<leaf> branch
    wt_path = wts_root / "github" / "myorg" / "myrepo" / "some-session"
    wt_path.mkdir(parents=True)

    bead_id, parent = worktree.bead_and_parent(entry, str(wt_path), "main")
    assert bead_id is None
    assert parent == "main"


def test_bead_and_parent_none_for_an_explicit_batch_branch(monkeypatch):
    """An explicit ``wt/batch/<group>`` ref names no bead (re-homed from test_wt_status.py when
    the pure classifier table moved into beadhive-worktrees, bh-qdezo.9)."""
    entry = {"provider": "github", "org": "org", "repo": "repo", "prefix": "repo"}
    monkeypatch.setattr(worktree, "integration_base", lambda *_a, **_k: "main")

    bead_id, parent = worktree.bead_and_parent(
        entry, "/some/root/github/org/repo/some-epic", "main", branch="wt/batch/some-epic"
    )

    assert bead_id is None
    assert parent == "main"


# ---- ensure() start-point threading ----------------------------------------


def _ensure_hive(tmp_path, monkeypatch):
    """Full hive environment for ensure() tests: real git clone + managed worktrees root."""
    ws_root = tmp_path / "ws"
    repo = ws_root / "github" / "myorg" / "myrepo"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    (repo / "f.txt").write_text("hi")
    _git("add", "f.txt", cwd=repo)
    _git("commit", "-qm", "init", cwd=repo)

    wts_root = tmp_path / "wts"
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    monkeypatch.setenv("BH_WORKTREES", str(wts_root))
    # Isolate HOME so ws's git ops (which scrub GIT_CONFIG_GLOBAL) use default git config — the
    # rebase-then-retry tests must be deterministic regardless of the developer's ~/.gitconfig.
    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    entry = {"provider": "github", "org": "myorg", "repo": "myrepo", "prefix": "mr"}
    cfg = {"managed_repos": [entry]}
    return cfg, entry, repo


def test_ensure_new_bead_forks_off_container_branch_when_it_exists(tmp_path, monkeypatch):
    """A new bead worktree forks off its parent's container wt/bead/epic/<epic> when that branch
    exists — the container-only commit is visible in the new worktree."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)

    # Create wt/bead/epic/<epic> with an extra commit that main does not have
    _git("checkout", "-b", "wt/bead/epic/ag-epic", cwd=repo)
    (repo / "mol.txt").write_text("molecule work")
    _git("add", "mol.txt", cwd=repo)
    _git("commit", "-qm", "container-only commit", cwd=repo)
    _git("checkout", "main", cwd=repo)

    _, target, br = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert br == "wt/bead/issue/ag-epic.3"  # a leaf child rides the issue namespace
    # The new worktree must contain the container-branch commit's file
    assert (target / "mol.txt").exists(), "worktree should contain container-only commit"
    assert (target / "f.txt").exists(), "worktree should also contain integration base"


def test_ensure_new_bead_forks_off_integration_when_no_container_branch(tmp_path, monkeypatch):
    """A new bead worktree forks off the integration branch when no container branch exists."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    # No wt/bead/epic/ag-epic branch — molecule not yet kicked off

    _, target, _ = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert (target / "f.txt").exists(), "worktree should contain integration-branch file"
    assert not (target / "mol.txt").exists(), "container-only file must not appear"


def test_ensure_epic_kind_opens_container_namespace(tmp_path, monkeypatch):
    """ensure(..., kind='epic') provisions the coordinator seat on wt/bead/epic/<id> — the same
    op as a developer seat, differing only in the <type> segment (design xn3o.6)."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)

    _, target, br = worktree.ensure(cfg, "mr", "ag-epic", kind="epic")

    assert br == "wt/bead/epic/ag-epic"
    assert worktree._branch_exists(repo, "wt/bead/epic/ag-epic") is True


def test_ensure_refuses_when_codex_sandbox_cannot_reach_persistent_root(tmp_path, monkeypatch):
    """bh-rpzaj regression: a persistent worktree root outside Codex's default sandbox (cwd +
    $TMPDIR) must refuse to provision — rather than silently claiming a bead into a directory
    the Codex sub-agent's own apply_patch/file-edit tool calls can never reach — whenever THIS
    invocation is itself running as one of Codex's own sandboxed tool calls."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    # Neither cwd (the real process cwd — not tmp_path) nor $TMPDIR covers wts_root once we
    # point the OS-temp lookup somewhere unrelated.
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(tmp_path / "unrelated-tmp"))

    with pytest.raises(typer.Exit):
        worktree.ensure(cfg, "mr", "ag-epic.3")

    assert not (config.worktrees_root(cfg) / "ag-epic.3").exists()


def test_ensure_proceeds_under_codex_sandbox_when_root_is_reachable(tmp_path, monkeypatch):
    """The refusal is scoped to genuinely unreachable roots — an ephemeral-style root under
    $TMPDIR still provisions fine even while CODEX_SANDBOX_NETWORK_DISABLED is set."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(tmp_path.parent))

    _, target, br = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert br == "wt/bead/issue/ag-epic.3"
    assert target.exists()


def test_ensure_proceeds_under_codex_sandbox_with_current_per_hive_grant(tmp_path, monkeypatch):
    """A managed, current project-local grant is an authorized persistent-root path."""
    cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["worktrees"] = {"ephemeral": False}
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(tmp_path / "unrelated-tmp"))
    from beadhive import hive

    hive._install_codex_sandbox_grant(cfg, "github", "myorg", "myrepo", repo)

    _, target, _ = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert target.exists()


def test_ensure_refuses_stale_per_hive_grant_even_with_global_grant(tmp_path, monkeypatch):
    """A stale project-local table shadows a current global Codex sandbox grant."""
    cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["worktrees"] = {"ephemeral": False}
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(tmp_path / "unrelated-tmp"))
    from beadhive import hive

    hive._install_codex_sandbox_grant(cfg, "github", "myorg", "myrepo", repo)
    new_root = tmp_path / "new-wts"
    monkeypatch.setenv("BH_WORKTREES", str(new_root))
    hive._install_global_codex_sandbox_grant(cfg)

    with pytest.raises(typer.Exit):
        worktree.ensure(cfg, "mr", "ag-epic.3")

    assert not (new_root / "github" / "myorg" / "myrepo" / "ag-epic.3").exists()


def test_ensure_proceeds_under_codex_sandbox_with_only_global_grant(tmp_path, monkeypatch):
    """A current global grant applies when the hive has no project-local table."""
    cfg, _entry, _repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["worktrees"] = {"ephemeral": False}
    monkeypatch.setenv("CODEX_SANDBOX_NETWORK_DISABLED", "1")
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(tmp_path / "unrelated-tmp"))
    from beadhive import hive

    hive._install_global_codex_sandbox_grant(cfg)

    _, target, _ = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert target.exists()


def test_ensure_ignores_codex_check_when_not_codex_sandboxed(tmp_path, monkeypatch):
    """No false positive for the common case (Claude/opencode/a human terminal): without the
    Codex sandbox env signal, an "unreachable" root is provisioned exactly as before."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.delenv("CODEX_SANDBOX_NETWORK_DISABLED", raising=False)
    monkeypatch.setattr(config.tempfile, "gettempdir", lambda: str(tmp_path / "unrelated-tmp"))

    _, target, br = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert target.exists()


def test_ensure_same_host_resume_reattaches_exact_worktree(tmp_path, monkeypatch):
    """Same-host resume is deterministic: a second ensure() re-derives wt/bead/issue/<id> and
    re-attaches the exact live worktree dir (idempotent), recovering in-progress work — the payoff
    of stable naming (design xn3o.5)."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)

    _, target1, br1 = worktree.ensure(cfg, "mr", "ag-epic.3")
    # simulate uncommitted in-progress work in the live worktree
    (target1 / "wip.txt").write_text("in progress")

    _, target2, br2 = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert br2 == br1 == "wt/bead/issue/ag-epic.3"
    assert target2 == target1  # exact same worktree dir, deterministically re-derived
    assert (target2 / "wip.txt").read_text() == "in progress"  # uncommitted work preserved


def test_ensure_repoints_stale_child_after_container_refresh(tmp_path, monkeypatch):
    """bh-4wwi: a child provisioned before its container advances is re-pointed to the refreshed
    tip on the next idempotent ensure — it carries no unique work, so the move is lossless."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _git("checkout", "-b", "wt/bead/epic/ag-epic", cwd=repo)
    (repo / "mol.txt").write_text("v1")
    _git("add", "mol.txt", cwd=repo)
    _git("commit", "-qm", "container v1", cwd=repo)
    _git("checkout", "main", cwd=repo)

    _, target, br = worktree.ensure(cfg, "mr", "ag-epic.3")  # forks off container@v1
    assert (target / "mol.txt").read_text() == "v1"

    # Refresh the container with a new container-only commit
    _git("checkout", "wt/bead/epic/ag-epic", cwd=repo)
    (repo / "mol.txt").write_text("v2")
    _git("add", "mol.txt", cwd=repo)
    _git("commit", "-qm", "container v2", cwd=repo)
    _git("checkout", "main", cwd=repo)

    _, target2, br2 = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert target2 == target and br2 == br  # same worktree, re-pointed in place
    assert (target2 / "mol.txt").read_text() == "v2", "stale empty child should track refreshed tip"


def test_a_repointed_child_takes_its_submodule_along_where_git_is_told_to(tmp_path, monkeypatch):
    """bh-ktxadq: only a reset that undoes a merge leaves the checkout of a submodule alone."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    lib = tmp_path / "lib"
    _git("init", "-q", str(lib), cwd=tmp_path)
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    for text in ("v1", "v2"):
        (lib / "file").write_text(text)
        _git("add", "file", cwd=lib)
        _git(*identity, "commit", "-qm", text, cwd=lib)
    local = ("-c", "protocol.file.allow=always", "submodule", "--quiet")
    _git("checkout", "-qb", "wt/bead/epic/ag-epic", cwd=repo)
    _git(*local, "add", str(lib), "sub", cwd=repo)
    _git("checkout", "-q", "HEAD~1", cwd=repo / "sub")
    _git("add", "sub", cwd=repo)
    _git("commit", "-qm", "container v1", cwd=repo)
    _, target, _ = worktree.ensure(cfg, "mr", "ag-epic.3")
    _git(*local, "update", "--init", cwd=target)
    assert (target / "sub" / "file").read_text() == "v1"
    _git("checkout", "-q", "-", cwd=repo / "sub")
    _git("commit", "-qam", "container v2", cwd=repo)
    _git("config", "submodule.recurse", "true", cwd=repo)

    worktree.ensure(cfg, "mr", "ag-epic.3")

    assert (target / "sub" / "file").read_text() == "v2" and worktree.is_clean(target)


def test_ensure_never_repoints_child_with_real_commits(tmp_path, monkeypatch):
    """bh-4wwi: a child carrying its own commits is NEVER re-pointed, even when its container has
    advanced — its work is preserved and the container commit is not forced in."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _git("checkout", "-b", "wt/bead/epic/ag-epic", cwd=repo)
    (repo / "mol.txt").write_text("v1")
    _git("add", "mol.txt", cwd=repo)
    _git("commit", "-qm", "container v1", cwd=repo)
    _git("checkout", "main", cwd=repo)

    _, target, br = worktree.ensure(cfg, "mr", "ag-epic.3")
    (target / "child.txt").write_text("my work")  # the child does real work
    _git("add", "child.txt", cwd=target)
    _git("commit", "-qm", "feat: child work", cwd=target)

    _git("checkout", "wt/bead/epic/ag-epic", cwd=repo)  # container advances
    (repo / "mol.txt").write_text("v2")
    _git("add", "mol.txt", cwd=repo)
    _git("commit", "-qm", "container v2", cwd=repo)
    _git("checkout", "main", cwd=repo)

    _, target2, _ = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert target2 == target
    assert (target2 / "child.txt").read_text() == "my work"  # child work preserved
    assert (target2 / "mol.txt").read_text() == "v1", "container v2 must NOT be forced in"


def test_refresh_container_writes_conventional_merge_subject(tmp_path, monkeypatch):
    """bh-cgxc: container refresh must merge with an explicit conventional subject. A bare
    `git merge --no-edit` writes git's default 'Merge branch …' subject, which a commitizen
    commit-msg hook rejects on hook-enforcing hives — the same failure bh-fr0a fixed for landing
    bubbles, here on the upstream-sync path."""
    from beadhive.work_logic import _CONVENTIONAL

    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)

    # Provision the container seat and give it a container-only commit main doesn't have.
    _, seat, br = worktree.ensure(cfg, "mr", "ag-epic", kind="epic")
    assert br == "wt/bead/epic/ag-epic"
    (seat / "mol.txt").write_text("container work")
    _git("add", "mol.txt", cwd=seat)
    _git("commit", "-qm", "feat(mol): container-only commit", cwd=seat)

    # Advance upstream (main) with a commit the container lacks → forces a real merge commit
    # (not a fast-forward), so the merge subject is actually written.
    (repo / "up.txt").write_text("upstream work")
    _git("add", "up.txt", cwd=repo)
    _git("commit", "-qm", "fix(up): upstream advance", cwd=repo)

    worktree.refresh_container(entry, "wt/bead/epic/ag-epic", "main")

    subject = _gitout("log", "-1", "--format=%s", cwd=seat)
    assert subject == "chore(merge): refresh wt/bead/epic/ag-epic from main"
    assert _CONVENTIONAL.match(subject), f"non-conventional merge subject: {subject!r}"


# ---- preview() / add(--preview --json) contract (bh-73rz.3) -----------------


def test_preview_would_create_for_a_brand_new_bead(tmp_path, monkeypatch):
    """No branch, no worktree dir yet → `would` is 'create', with a start_point (forked off the
    integration branch since no container exists), and zero side effects."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)

    result = worktree.preview(cfg, "mr", bead="ag-epic.3")

    assert result["op"] == "add"
    assert result["hive"] == "github/myorg/myrepo"
    assert result["bead"] == "ag-epic.3"
    assert result["branch"] == "wt/bead/issue/ag-epic.3"
    assert result["would"] == "create"
    assert result["start_point"] == "main"
    assert result["branch_exists"] is False
    assert result["path_exists"] is False
    assert isinstance(result["init"], list)
    # side-effect-free: no branch, no worktree dir
    assert worktree._branch_exists(repo, "wt/bead/issue/ag-epic.3") is False
    assert not Path(result["path"]).exists()


def test_preview_would_attach_when_branch_exists_but_no_live_dir(tmp_path, monkeypatch):
    """Branch already exists (e.g. pruned worktree) but the dir doesn't → `would` is 'attach'."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _git("branch", "wt/bead/issue/ag-epic.3", cwd=repo)

    result = worktree.preview(cfg, "mr", bead="ag-epic.3")

    assert result["would"] == "attach"
    assert result["branch_exists"] is True
    assert result["path_exists"] is False
    assert result["start_point"] == ""  # only 'create' resolves a start point


def test_preview_would_reuse_when_worktree_dir_already_live(tmp_path, monkeypatch):
    """A live worktree dir at the target path → `would` is 'reuse'."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    worktree.ensure(cfg, "mr", "ag-epic.3")  # provision it for real first

    result = worktree.preview(cfg, "mr", bead="ag-epic.3")

    assert result["would"] == "reuse"
    assert result["branch_exists"] is True
    assert result["path_exists"] is True


def test_add_preview_json_matches_preview_and_changes_nothing(tmp_path, monkeypatch, capsys):
    """`add(..., dry_run=True, as_json=True)` prints exactly the `preview()` contract and
    provisions nothing."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "load", lambda: cfg)

    worktree.add(hive="mr", bead="ag-epic.3", dry_run=True, as_json=True)

    printed = json.loads(capsys.readouterr().out)
    assert printed == worktree.preview(cfg, "mr", bead="ag-epic.3")
    assert worktree._branch_exists(repo, "wt/bead/issue/ag-epic.3") is False
    assert not Path(printed["path"]).exists()


def test_add_json_reports_created_path_and_branch(tmp_path, monkeypatch, capsys):
    """Real (non-preview) `add(..., as_json=True)` emits the created path/branch for orchestrators
    to parse with the same shape as the preview phase."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "load", lambda: cfg)

    worktree.add(hive="mr", bead="ag-epic.3", as_json=True)

    out = capsys.readouterr().out
    result = json.loads(out[out.index("{") :])  # JSON block trails the human progress echo
    assert result["op"] == "add"
    assert result["hive"] == "github/myorg/myrepo"
    assert result["branch"] == "wt/bead/issue/ag-epic.3"
    assert result["created"] is True
    assert Path(result["path"]).exists()
    assert worktree._branch_exists(repo, "wt/bead/issue/ag-epic.3") is True


# ---- _resolve_entry from a worktree cwd (reverse-map the shadow root) --------


def test_resolve_entry_from_worktree_cwd_needs_no_hive(tmp_path, monkeypatch):
    """cwd inside a managed worktree (under the shadow root, NOT under $GIT_WORKSPACE) resolves
    the right hive with no --hive: workspace_identity returns None, so we reverse-map the path."""
    cfg, entry, _ = _ensure_hive(tmp_path, monkeypatch)
    _, target, _ = worktree.ensure(cfg, "mr", "ag-epic.3")

    monkeypatch.chdir(target)  # an agent running ws from inside its worktree
    resolved = worktree._resolve_entry(cfg, "")

    assert (resolved["provider"], resolved["org"], resolved["repo"]) == (
        "github",
        "myorg",
        "myrepo",
    )
    assert resolved["prefix"] == "mr"  # the registered entry, not a synthesized stand-in


def test_resolve_entry_errors_outside_any_hive(tmp_path, monkeypatch):
    """cwd outside both $GIT_WORKSPACE and the shadow worktrees root still errors clearly."""
    cfg, _, _ = _ensure_hive(tmp_path, monkeypatch)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)

    with pytest.raises(typer.Exit):
        worktree._resolve_entry(cfg, "")


# ---- cwd_identity (side-effect-free triplet + worktree leaf for telemetry) ---


def test_cwd_identity_from_worktree(tmp_path, monkeypatch):
    """Inside a managed worktree, cwd_identity reverse-maps the path to (triplet, leaf) — no
    typer.Exit, no echo (it must be safe to call while building the OTel Resource)."""
    cfg, _, _ = _ensure_hive(tmp_path, monkeypatch)
    _, target, _ = worktree.ensure(cfg, "mr", "ag-epic.3")
    monkeypatch.chdir(target)

    triplet, leaf = worktree.cwd_identity(cfg)

    assert triplet == ("github", "myorg", "myrepo")
    assert leaf == "ag-epic-3"  # the sanitized worktree dir name (bead id, '.'→'-')


def test_cwd_identity_none_outside_any_hive(tmp_path, monkeypatch):
    """Outside both the shadow root and $GIT_WORKSPACE, cwd_identity returns (None, '') quietly
    (never raises) so enrichment simply omits the identity attributes."""
    cfg, _, _ = _ensure_hive(tmp_path, monkeypatch)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)

    assert worktree.cwd_identity(cfg) == (None, "")


# ---- cwd_worktree_dir (side-effect-free worktree-root path for the overlay) --


def test_cwd_worktree_dir_from_nested_cwd(tmp_path, monkeypatch):
    """From anywhere inside (or below) a managed worktree, returns the worktree ROOT dir — the
    overlay's `.bh/observability/otel.env` lives there, not in a nested subdir."""
    cfg, _, _ = _ensure_hive(tmp_path, monkeypatch)
    _, target, _ = worktree.ensure(cfg, "mr", "ag-epic.3")
    nested = target / "src" / "pkg"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)

    assert worktree.cwd_worktree_dir(cfg) == target.resolve()


def test_cwd_worktree_dir_none_outside_shadow_root(tmp_path, monkeypatch):
    cfg, _, _ = _ensure_hive(tmp_path, monkeypatch)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)

    assert worktree.cwd_worktree_dir(cfg) is None


def test_cwd_worktree_dir_none_at_repo_level(tmp_path, monkeypatch):
    """The <root>/<provider>/<org>/<repo> level (no leaf) is not a worktree → None."""
    root = (tmp_path / "wts").resolve()
    monkeypatch.setenv("BH_WORKTREES", str(root))
    repo_level = root / "github" / "myorg" / "myrepo"
    repo_level.mkdir(parents=True)
    monkeypatch.chdir(repo_level)

    assert worktree.cwd_worktree_dir() is None


# ---- managed() path-prefix filter -------------------------------------------


def test_managed_uses_git_registry_across_current_and_legacy_roots(tmp_path, monkeypatch):
    ws_root = tmp_path / "ws"
    repo = ws_root / "github" / "myorg" / "myrepo"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    (repo / "f.txt").write_text("hi")
    _git("add", "f.txt", cwd=repo)
    _git("commit", "-qm", "init", cwd=repo)

    wts_root = tmp_path / "wts"
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    monkeypatch.setenv("BH_WORKTREES", str(wts_root))

    inside = wts_root / "github" / "myorg" / "myrepo" / "feat"
    inside.parent.mkdir(parents=True)
    _git("worktree", "add", "-q", "-b", "feat", str(inside), cwd=repo)
    outside = tmp_path / "hand-made"
    _git("worktree", "add", "-q", "-b", "manual", str(outside), cwd=repo)

    entry = {"provider": "github", "org": "myorg", "repo": "myrepo", "prefix": "mr"}
    cfg = {"managed_repos": [entry]}
    rows = worktree.managed(cfg)
    paths = [p for _, p, _ in rows]

    assert any(str(inside) == p or p.endswith("/feat") for p in paths)
    assert str(outside) in paths
    assert ("mr", str(inside), "feat") in [(pre, p, br) for pre, p, br in rows] or any(
        br == "feat" for _, _, br in rows
    )


def test_managed_warns_when_git_registry_unreadable(tmp_path, monkeypatch, capsys):
    """bh-mxlw8: a failed `git worktree list` is a discovery failure, not an empty hive."""
    ws_root = tmp_path / "ws"
    repo = ws_root / "github" / "myorg" / "myrepo"
    (repo / ".git").mkdir(parents=True)  # present but not a valid repo: git exits non-zero
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    monkeypatch.setenv("BH_WORKTREES", str(tmp_path / "wts"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    entry = {"provider": "github", "org": "myorg", "repo": "myrepo", "prefix": "mr"}

    assert worktree.managed({"managed_repos": [entry]}) == []
    captured = capsys.readouterr()
    assert captured.out == ""  # the warning is stderr-only; stdout (JSON channel) stays clean
    err = captured.err
    assert "could not list git worktrees for mr" in err
    assert "NOT shown" in err


def test_unregistered_repo_worktrees_are_surfaced_not_omitted(tmp_path, monkeypatch, capsys):
    """bh-ea1i: a repo with worktrees on disk but NO managed_repos registration must be surfaced
    (in `list` output + a status warning), never silently omitted — the sweep walks the wt root,
    not just the hive list."""
    ws_root = tmp_path / "ws"
    repo = ws_root / "github" / "ghost" / "unregrepo"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    (repo / "f.txt").write_text("hi")
    _git("add", "f.txt", cwd=repo)
    _git("commit", "-qm", "init", cwd=repo)

    wts_root = tmp_path / "wts"
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    monkeypatch.setenv("BH_WORKTREES", str(wts_root))

    # A managed-shaped worktree on disk for a repo that is NOT in managed_repos.
    leaf = wts_root / "github" / "ghost" / "unregrepo" / "feat"
    leaf.parent.mkdir(parents=True)
    _git("worktree", "add", "-q", "-b", "feat", str(leaf), cwd=repo)

    cfg = {"managed_repos": []}  # nothing registered

    unreg = worktree.unregistered_worktrees(cfg)
    slugs = [slug for slug, *_ in unreg]
    assert "github/ghost/unregrepo" in slugs
    assert any(str(leaf) == path for _slug, _leaf, path, _br in unreg)
    assert any(br == "feat" for *_h, br in unreg)

    # list_cmd includes the orphan row + warns — never silently omitted.
    monkeypatch.setattr(worktree.config, "load", lambda: cfg)
    worktree.list_cmd()
    captured = capsys.readouterr()
    assert str(leaf) in captured.out
    assert "unregrepo" in captured.err  # the surfaced warning


# ---- empty-dir cleanup ------------------------------------------------------


# The pure climb algorithm (climb-to-root, stop-at-nonempty) moved to
# packages/beadhive-worktrees/tests/test_removal_service.py (bh-qdezo.7) as direct tests of
# beadhive_worktrees.reclaim_empty_parents. This test stays as the one root proof that the
# BH_WORKTREES env var reaches config.worktrees_root() and that the `rmdir_empty: false` config
# flag actually disables the climb end to end.
def test_rmdir_empty_parents_disabled(tmp_path, monkeypatch):
    root = tmp_path / "wts"
    monkeypatch.setenv("BH_WORKTREES", str(root))
    leaf = root / "github" / "org" / "repo" / "feat"
    leaf.mkdir(parents=True)
    leaf.rmdir()

    worktree._rmdir_empty_parents(leaf, {"worktrees": {"rmdir_empty": False}})

    assert (root / "github" / "org" / "repo").exists()  # left intact when disabled


# ---- try_merge_rebase: rebase-then-retry conflict recovery ------------------


def _gitout(*args, cwd) -> str:
    return run(
        ["git", *args], cwd=str(cwd), check=True, capture=True, env=_CLEAN_ENV
    ).stdout.strip()


def _set_line(wt, content, fname="s.txt"):
    (wt / fname).write_text(content)
    _git("add", "-A", cwd=wt)
    _git("commit", "-qm", f"feat: set {content.strip()}", cwd=wt)


def _shared_base_hive(tmp_path, monkeypatch, initial):
    """An _ensure_hive with a shared `s.txt` (content=`initial`) committed on main, so worktrees
    forked off it diverge on the SAME file."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    (repo / "s.txt").write_text(initial)
    _git("add", "s.txt", cwd=repo)
    _git("commit", "-qm", "chore: add s", cwd=repo)
    return cfg, entry, repo


def _append(wt, line, fname="s.txt"):
    p = wt / fname
    p.write_text(p.read_text() + line)
    _git("add", "-A", cwd=wt)
    _git("commit", "-qm", f"feat: append {line.strip()}", cwd=wt)


def test_try_merge_rebase_lands_coupled_change(tmp_path, monkeypatch):
    """Two coupled bead branches: A adds a boilerplate line; B adds the same line (a replay-
    skippable patch) plus its own. merge_no_ff lands A; try_merge_rebase lands B with both beads'
    work present and the duplicate de-duped — succeeding either by clean auto-resolve or by rebase-
    retry (modern git may resolve the coupled case at merge time, so we accept both)."""
    cfg, entry, repo = _shared_base_hive(tmp_path, monkeypatch, "L0\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "x-1")
    _, t2, b2 = worktree.ensure(cfg, "mr", "x-2")
    _append(t1, "shared\n")  # bead A adds boilerplate
    _append(t2, "shared\n")  # bead B adds the SAME line (replay-skippable patch)…
    _append(t2, "bonly\n")  # …plus its own unique change

    assert worktree.merge_no_ff(entry, b1, "main")[0] == 0  # first lands clean
    rc, _out, how = worktree.try_merge_rebase(entry, b2, "main", t2)

    assert rc == 0 and how in ("clean", "rebased")
    s = (repo / "s.txt").read_text()
    assert "bonly" in s  # bead B's unique work is on the base
    assert s.count("shared") == 1  # A's coupled line present exactly once (no dup, no loss)
    # history preserved: a real --no-ff merge bubble for the second bead
    parents = _gitout("rev-list", "--parents", "-n", "1", "main", cwd=repo).split()
    assert len(parents) == 3


def test_try_merge_rebase_clean_path_reports_clean(tmp_path, monkeypatch):
    """No conflict → behaves like a plain merge_no_ff and reports how='clean'."""
    cfg, entry, repo = _shared_base_hive(tmp_path, monkeypatch, "L0\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "x-1")
    (t1 / "only.txt").write_text("solo\n")  # touches a different file → no conflict
    _git("add", "-A", cwd=t1)
    _git("commit", "-qm", "feat: solo", cwd=t1)

    rc, _out, how = worktree.try_merge_rebase(entry, b1, "main", t1)
    assert rc == 0 and how == "clean"


def test_try_merge_rebase_restores_branch_on_real_conflict(tmp_path, monkeypatch):
    """Two bead branches edit the SAME line divergently — unresolvable. try_merge_rebase fails
    (how='conflict'), main is untouched, and the bead branch is reset to its pre-rebase tip."""
    cfg, entry, repo = _shared_base_hive(tmp_path, monkeypatch, "base\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "y-1")
    _, t2, b2 = worktree.ensure(cfg, "mr", "y-2")
    _set_line(t1, "X\n")
    _set_line(t2, "Y\n")

    assert worktree.merge_no_ff(entry, b1, "main")[0] == 0
    main_before = _gitout("rev-parse", "main", cwd=repo)
    branch_before = _gitout("rev-parse", b2, cwd=repo)

    rc, _out, how = worktree.try_merge_rebase(entry, b2, "main", t2)

    assert rc != 0 and how == "conflict"
    assert _gitout("rev-parse", "main", cwd=repo) == main_before  # main untouched
    assert _gitout("rev-parse", b2, cwd=repo) == branch_before  # branch restored
    assert _gitout("show", f"{b2}:s.txt", cwd=repo) == "Y"  # still carries its own change
    # the recovery path was entered: a pre-merge snapshot of the bead branch exists
    assert "premerge" in _gitout("branch", "--list", f"{b2}.premerge-*", cwd=repo)


# ---- try_merge_rebase: bounded union tier + mandatory re-validation ---------


def test_try_merge_rebase_union_lands_append_only_conflict(tmp_path, monkeypatch):
    """Two beads each append a DIFFERENT line at the EOF of a whitelisted file: A lands clean,
    B can't replay (the appends collide) so the union tier keeps BOTH lines, how='union', and a
    real --no-ff merge bubble preserves history."""
    cfg, entry, repo = _shared_base_hive(tmp_path, monkeypatch, "L0\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "u-1")
    _, t2, b2 = worktree.ensure(cfg, "mr", "u-2")
    _append(t1, "fromA\n")
    _append(t2, "fromB\n")

    assert worktree.merge_no_ff(entry, b1, "main")[0] == 0
    rc, _out, how = worktree.try_merge_rebase(entry, b2, "main", t2, union_globs=("*.txt",))

    assert rc == 0 and how == "union"
    s = (repo / "s.txt").read_text()
    assert "fromA" in s and "fromB" in s  # both appends kept (union driver)
    parents = _gitout("rev-list", "--parents", "-n", "1", "main", cwd=repo).split()
    assert len(parents) == 3  # merge bubble preserved


def test_try_merge_rebase_union_validation_failure_restores(tmp_path, monkeypatch):
    """A union merge whose result fails validate_cmd is NOT landed: the integration branch is
    hard-reset to its pre-union tip and the bead branch is restored — bounce with how='conflict'."""
    cfg, entry, repo = _shared_base_hive(tmp_path, monkeypatch, "L0\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "uv-1")
    _, t2, b2 = worktree.ensure(cfg, "mr", "uv-2")
    _append(t1, "fromA\n")
    _append(t2, "fromB\n")

    assert worktree.merge_no_ff(entry, b1, "main")[0] == 0
    main_before = _gitout("rev-parse", "main", cwd=repo)
    branch_before = _gitout("rev-parse", b2, cwd=repo)

    rc, _out, how = worktree.try_merge_rebase(
        entry, b2, "main", t2, union_globs=("*.txt",), validate_cmd="false"
    )

    assert rc != 0 and how == "conflict"
    assert _gitout("rev-parse", "main", cwd=repo) == main_before  # integration restored
    assert _gitout("rev-parse", b2, cwd=repo) == branch_before  # bead branch restored


def test_try_merge_rebase_union_validator_receives_the_span_and_keeps_reset_on_red(
    tmp_path, monkeypatch
):
    """bh-usmrs: a key-model union validator (not the command string) gates the union result; it is
    handed (pre-union tip, base, base), a green lands, and a red resets main and the bead branch."""
    cfg, entry, repo = _shared_base_hive(tmp_path, monkeypatch, "L0\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "uk-1")
    _, t2, b2 = worktree.ensure(cfg, "mr", "uk-2")
    _append(t1, "fromA\n")
    _append(t2, "fromB\n")
    assert worktree.merge_no_ff(entry, b1, "main")[0] == 0
    main_before = _gitout("rev-parse", "main", cwd=repo)
    branch_before = _gitout("rev-parse", b2, cwd=repo)
    calls: list[tuple[str, str, str]] = []

    def red(base_rev, head_rev, base):
        calls.append((base_rev, head_rev, base))
        return 3

    rc, _out, how = worktree.try_merge_rebase(
        entry,
        b2,
        "main",
        t2,
        union_globs=("*.txt",),
        validate_cmd="true",  # a green command string must NOT be what decides
        union_validate=red,
    )

    assert rc != 0 and how == "conflict"
    assert calls == [(main_before, "main", "main")]
    assert _gitout("rev-parse", "main", cwd=repo) == main_before
    assert _gitout("rev-parse", b2, cwd=repo) == branch_before


def test_try_merge_rebase_union_validator_green_lands_without_the_command(tmp_path, monkeypatch):
    cfg, entry, _repo = _shared_base_hive(tmp_path, monkeypatch, "L0\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "ug-1")
    _, t2, b2 = worktree.ensure(cfg, "mr", "ug-2")
    _append(t1, "fromA\n")
    _append(t2, "fromB\n")
    assert worktree.merge_no_ff(entry, b1, "main")[0] == 0

    rc, _out, how = worktree.try_merge_rebase(
        entry,
        b2,
        "main",
        t2,
        union_globs=("*.txt",),
        validate_cmd="false",  # would fail if the command path were taken
        union_validate=lambda *_a: 0,
    )

    assert (rc, how) == (0, "union")


def test_try_merge_rebase_union_skipped_for_nonwhitelisted_path(tmp_path, monkeypatch):
    """A conflict on a path OUTSIDE the whitelist skips the union tier entirely and bounces as
    today — integration and bead branch both untouched."""
    cfg, entry, repo = _shared_base_hive(tmp_path, monkeypatch, "base\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "un-1")
    _, t2, b2 = worktree.ensure(cfg, "mr", "un-2")
    _set_line(t1, "X\n")
    _set_line(t2, "Y\n")

    assert worktree.merge_no_ff(entry, b1, "main")[0] == 0
    main_before = _gitout("rev-parse", "main", cwd=repo)
    branch_before = _gitout("rev-parse", b2, cwd=repo)

    rc, _out, how = worktree.try_merge_rebase(entry, b2, "main", t2, union_globs=("docs/*",))

    assert rc != 0 and how == "conflict"
    assert _gitout("rev-parse", "main", cwd=repo) == main_before
    assert _gitout("rev-parse", b2, cwd=repo) == branch_before
    assert _gitout("show", f"{b2}:s.txt", cwd=repo) == "Y"  # bead keeps its own change


def test_try_merge_rebase_empty_union_globs_unchanged(tmp_path, monkeypatch):
    """Empty union_globs (the default) ⇒ a real conflict bounces exactly as before — no union."""
    cfg, entry, repo = _shared_base_hive(tmp_path, monkeypatch, "base\n")
    _, t1, b1 = worktree.ensure(cfg, "mr", "ue-1")
    _, t2, b2 = worktree.ensure(cfg, "mr", "ue-2")
    _set_line(t1, "X\n")
    _set_line(t2, "Y\n")

    assert worktree.merge_no_ff(entry, b1, "main")[0] == 0
    rc, _out, how = worktree.try_merge_rebase(entry, b2, "main", t2, union_globs=())

    assert rc != 0 and how == "conflict"


# ---- provision_observaloop (worktree-create hook) ---------------------------
#
# The per-hive profile provisioning + canonical observability overlay that _do_add runs AFTER
# run_init on a true worktree create. Observaloop is faked throughout. Covers: enabled,
# disabled-and-import-free (default path touches no observaloop module), failure-still-succeeds
# (any exception warns, never raises), and verify- skip (ephemeral clean-checkout worktrees).

_OBS_HIVE = {"provider": "github", "org": "myorg", "repo": "myrepo", "prefix": "mr"}
_OBS_ENABLED_CFG = {
    "otel": {"enabled": True},
    "observaloop": {"enabled": True},
    "managed_repos": [_OBS_HIVE],
}


def test_provision_observaloop_enabled_ensures_profile_and_writes_overlay(tmp_path, monkeypatch):
    """Enabled → ensure/up and write the canonical worktree observability overlay."""
    from beadhive import observaloop

    calls = {"ensure": [], "up": []}
    monkeypatch.setattr(
        observaloop, "ensure_profile", lambda name, cfg=None: calls["ensure"].append(name)
    )
    monkeypatch.setattr(observaloop, "up", lambda name, cfg=None: calls["up"].append(name))
    monkeypatch.setattr(
        observaloop, "endpoint_for", lambda name, proto, cfg=None: "http://localhost:4318"
    )

    target = tmp_path / "wt"
    target.mkdir()
    worktree.provision_observaloop(_OBS_ENABLED_CFG, _OBS_HIVE, target)

    assert calls["ensure"] == ["mr"] and calls["up"] == ["mr"]  # profile ensured + up
    env_file = target / ".bh" / "observability" / "otel.env"
    assert env_file.is_file()
    body = env_file.read_text()
    assert "OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318" in body
    assert "BH_OBSERVALOOP_PROFILE=mr" in body


def test_provision_observaloop_disabled_is_import_free_and_writes_nothing(tmp_path, monkeypatch):
    """Default/off path: no overlay written AND ws.observaloop is never imported (cheap path)."""
    sys.modules.pop("ws.observaloop", None)
    sys.modules.pop("ws.observaloop_env", None)

    target = tmp_path / "wt"
    target.mkdir()
    worktree.provision_observaloop({"otel": {"enabled": False}}, _OBS_HIVE, target)

    assert not (target / ".bh").exists()  # nothing provisioned
    assert "ws.observaloop" not in sys.modules  # default path imports no observaloop seam


def test_provision_observaloop_failure_warns_and_does_not_raise(tmp_path, monkeypatch):
    """Observaloop/docker failure (any exception) warns and returns — NEVER blocks creation."""
    from beadhive import observaloop

    def _boom(*a, **k):
        raise RuntimeError("docker down")

    monkeypatch.setattr(observaloop, "ensure_profile", _boom)

    target = tmp_path / "wt"
    target.mkdir()
    worktree.provision_observaloop(_OBS_ENABLED_CFG, _OBS_HIVE, target)  # must not raise

    assert not (target / ".bh").exists()  # overlay not written, but creation survives


def test_provision_observaloop_no_endpoint_skips_overlay(tmp_path, monkeypatch):
    """Unavailable / down → endpoint_for returns None → overlay is skipped (warn-and-continue)."""
    from beadhive import observaloop

    monkeypatch.setattr(observaloop, "ensure_profile", lambda name, cfg=None: None)
    monkeypatch.setattr(observaloop, "up", lambda name, cfg=None: None)
    monkeypatch.setattr(observaloop, "endpoint_for", lambda name, proto, cfg=None: None)

    target = tmp_path / "wt"
    target.mkdir()
    worktree.provision_observaloop(_OBS_ENABLED_CFG, _OBS_HIVE, target)  # must not raise

    assert not (target / ".bh").exists()


def test_provision_observaloop_skips_verify_leaf(tmp_path, monkeypatch):
    """A verify- leaf (ephemeral clean-checkout) is defensively skipped even when enabled."""
    from beadhive import observaloop

    called = []
    monkeypatch.setattr(observaloop, "ensure_profile", lambda name, cfg=None: called.append(name))

    target = tmp_path / f"{worktree.VERIFY_LEAF_PREFIX}ag-epic-3"
    target.mkdir()
    worktree.provision_observaloop(_OBS_ENABLED_CFG, _OBS_HIVE, target)

    assert called == []  # never provisioned
    assert not (target / ".bh").exists()


# ---- clean_checkout: telemetry-neutral validation env -----


def test_clean_checkout_validation_env_is_telemetry_neutral(tmp_path, monkeypatch):
    """The clean-checkout validation child runs with telemetry scrubbed: no OTEL_* /
    BH_OBSERVALOOP_PROFILE leak from the parent (so submit's result can't depend on the operator's
    otel config), OTEL_SDK_DISABLED forced on, and non-telemetry env (PATH) preserved — the bug
    surfaced in where submit's validation inherited the worktree overlay
    endpoint."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "ws.hive=mr")
    monkeypatch.setenv("BH_OBSERVALOOP_PROFILE", "dev")
    monkeypatch.setenv("PATH", "/sentinel/bin")

    calls = []

    class _Done:
        returncode = 0

    def _fake_run(cmd, **kw):
        calls.append((list(cmd), kw))
        return _Done()

    # Fake the subprocess seam so the git worktree add/remove no-op (rc 0) and we can inspect the
    # env handed to the validation spawn without running a real command.
    monkeypatch.setattr(worktree, "run", _fake_run)

    rc = worktree.clean_checkout(entry, "main", "just check")
    assert rc == 0

    # The validation spawn is the only non-git run() call (others are `git worktree add/remove`).
    val = [(cmd, kw) for cmd, kw in calls if cmd[:1] != ["git"]]
    assert len(val) == 1
    cmd, kw = val[0]
    assert cmd == ["just", "check"]
    env = kw["env"]
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in env
    assert not any(k.startswith("OTEL_") and k != "OTEL_SDK_DISABLED" for k in env)
    assert "BH_OBSERVALOOP_PROFILE" not in env
    assert env["OTEL_SDK_DISABLED"] == "true"
    assert env["PATH"] == "/sentinel/bin"  # non-telemetry env preserved


# ---- clean_checkout: per-invocation verify dirs + liveness sweep (bh-nikb) ---


class _Done:
    returncode = 0


def test_clean_checkout_unique_per_invocation_dirs_and_marker(tmp_path, monkeypatch):
    """Two clean_checkouts of the SAME branch use DISTINCT verify-<leaf>-<rand6> dirs — no shared
    deterministic path, so concurrent validations can't collide. The verify- prefix is preserved
    (ephemeral classification keeps working), a git-private liveness marker is present during
    validation, and finally-cleanup removes only this invocation's own dir and marker."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    marker_root = repo / ".git" / worktree.VERIFY_ACTIVE_PATH
    monkeypatch.setattr(worktree, "_verify_marker_root", lambda _main: marker_root)

    calls = []
    seen_markers = []
    checkout_markers = []

    def _fake_run(cmd, **kw):
        calls.append(list(cmd))
        if list(cmd)[:1] != ["git"]:  # the validation spawn: marker must already be in place
            checkout = Path(kw["cwd"])
            marker = worktree._verify_marker_path(marker_root, checkout)
            assert not marker.exists()  # 0.15.1 worktree-keyed marker is no longer authoritative
            seen_markers.append(worktree._read_verify_marker(checkout, marker_root))
            checkout_markers.append((checkout / worktree.VERIFY_MARKER).exists())
        return _Done()

    monkeypatch.setattr(worktree, "run", _fake_run)

    assert worktree.clean_checkout(entry, "main", "just check") == 0
    assert worktree.clean_checkout(entry, "main", "just check") == 0

    adds = [c for c in calls if c[3:5] == ["worktree", "add"]]
    removes = [c for c in calls if c[3:5] == ["worktree", "remove"]]
    add_paths = [c[-2] for c in adds]
    assert len(add_paths) == 2
    assert len(set(add_paths)) == 2  # per-invocation isolation: never the same dir
    for p in add_paths:
        leaf = Path(p).name
        assert leaf.startswith(f"{worktree.VERIFY_LEAF_PREFIX}main-")  # prefix + human leaf kept
        assert len(leaf.rsplit("-", 1)[-1]) == 6  # -<rand6> isolation suffix
    # teardown removed exactly this invocation's own dirs — nothing else
    assert [c[-1] for c in removes] == add_paths

    # Liveness reconstructs from run-id pointer + authoritative manifest during validation.
    assert len(seen_markers) == 2
    assert checkout_markers == [False, False]
    for m in seen_markers:
        assert m is not None
        assert m["pid"] == os.getpid()
        assert m["branch"] == "main"
        assert m["command"] == "just check"
        assert set(m) >= {
            "host",
            "pid",
            "pid_start",
            "created_at",
            "branch",
            "command",
            "worktree",
            "identity",
            "run_id",
        }
    assert not list(marker_root.glob("*.json"))


def test_concurrent_clean_checkouts_keep_distinct_external_markers(tmp_path, monkeypatch):
    """Two same-branch validators see clean, isolated checkouts and both live markers."""
    monkeypatch.setenv("BH_VALIDATION_SLOTS", "2")
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    marker_root = repo / ".git" / worktree.VERIFY_ACTIVE_PATH
    arrived = threading.Barrier(2)
    inspected = threading.Barrier(2)
    seen = []

    def _run_with_barriers(cmd, **kw):
        if list(cmd)[:1] == ["git"]:
            return run(cmd, **kw)
        checkout = Path(kw["cwd"])
        arrived.wait(timeout=10)
        status = run(["git", "status", "--porcelain"], cwd=str(checkout), check=False, capture=True)
        seen.append(
            {
                "checkout": checkout,
                "status": status.stdout,
                "checkout_marker": (checkout / worktree.VERIFY_MARKER).exists(),
                "active_markers": sorted(marker_root.glob("*.json")),
            }
        )
        inspected.wait(timeout=10)
        return _Done()

    monkeypatch.setattr(worktree, "run", _run_with_barriers)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _n: worktree.clean_checkout(entry, "main", "true"), range(2))
        )

    assert results == [0, 0]
    assert len({row["checkout"] for row in seen}) == 2
    assert all(row["status"] == "" for row in seen)
    assert all(row["checkout_marker"] is False for row in seen)
    assert all(len(row["active_markers"]) == 2 for row in seen)
    assert not list(marker_root.glob("*.json"))


def test_clean_checkout_spares_a_live_sibling(tmp_path, monkeypatch):
    """A LIVE sibling verify dir (another in-flight validation of the same branch) survives a
    concurrent clean_checkout untouched: no entry-time pre-clean, and the sweep spares a marker
    whose pid is alive with a matching start-time."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    sibling = worktree.wt_dir(entry, "verify-main-live01")
    sibling.mkdir(parents=True)
    marker_root = repo / ".git" / worktree.VERIFY_ACTIVE_PATH
    worktree._write_verify_marker(
        sibling, "main", "just check", marker_root=marker_root
    )  # our own live pid
    monkeypatch.setattr(worktree, "_verify_marker_root", lambda _main: marker_root)

    calls = []

    def _fake_run(cmd, **kw):
        calls.append(list(cmd))
        return _Done()

    monkeypatch.setattr(worktree, "run", _fake_run)

    assert worktree.clean_checkout(entry, "main", "just check") == 0
    assert sibling.exists()  # never pre-cleaned, never swept
    assert worktree._verify_marker_path(marker_root, sibling).exists()
    removes = [c for c in calls if c[3:5] == ["worktree", "remove"]]
    assert all(c[-1] != str(sibling) for c in removes)


def test_sweep_verify_dirs_reaps_orphans_and_spares_live(tmp_path, monkeypatch):
    """The global sweep reaps demonstrably-dead verify dirs (dead pid, recycled pid via start-time
    mismatch, unmarked past grace, older than the hard TTL) and spares live/fresh/non-verify
    siblings."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(worktree, "_pid_alive", lambda pid: pid == os.getpid())
    marker_root = repo / ".git" / worktree.VERIFY_ACTIVE_PATH

    def _mk(leaf, pid=None, pid_start=None, age=0):
        d = worktree.wt_dir(entry, leaf)
        d.mkdir(parents=True)
        if pid is not None:
            worktree._write_verify_marker(d, "b1", "just check", marker_root=marker_root)
            marker = worktree._verify_marker_path(marker_root, d)
            m = json.loads(marker.read_text())
            m["pid"] = pid
            if pid_start is not None:
                m["pid_start"] = pid_start
            marker.write_text(json.dumps(m))
        if age:
            old = time.time() - age
            os.utime(d, (old, old))
        return d

    live = _mk("verify-b1-live00", pid=os.getpid())
    dead = _mk("verify-b1-dead00", pid=424242)  # _pid_alive → False
    recycled = _mk("verify-b1-recy00", pid=os.getpid(), pid_start="not the real start")
    unmarked_fresh = _mk("verify-b1-fresh0")
    unmarked_old = _mk("verify-b1-old000", age=10 * 60)  # past the 5-min grace
    expired = _mk("verify-b1-ttl000", pid=os.getpid(), age=25 * 60 * 60)  # past the 24h TTL
    bystander = _mk("some-bead")  # not verify- — never examined

    reaped = worktree.sweep_verify_dirs(entry)
    assert reaped == 4
    assert live.exists() and unmarked_fresh.exists() and bystander.exists()
    assert not dead.exists()
    assert not recycled.exists()
    assert not unmarked_old.exists()
    assert not expired.exists()
    assert worktree._verify_marker_path(marker_root, live).exists()
    for reaped in (dead, recycled, expired):
        assert not worktree._verify_marker_path(marker_root, reaped).exists()


def test_verify_marker_root_is_shared_by_linked_worktrees(tmp_path, monkeypatch):
    """Every linked checkout resolves to the main clone's one git-private active store."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _, linked, _branch = worktree.ensure(cfg, "mr", "root-1")

    main_root = worktree._verify_marker_root(repo)
    linked_root = worktree._verify_marker_root(linked)
    assert main_root is not None
    assert linked_root is not None
    assert main_root.resolve() == linked_root.resolve()
    assert main_root.resolve() == (repo / ".git" / worktree.VERIFY_ACTIVE_PATH).resolve()


# ---- bh-ytbb.4: verify-dir marker host_id migration regressions --------------
# The verify-dir liveness marker is `worktree._verify_dir_is_orphan`'s (and
# `_live_marker_pids`') "the merge-slot HolderToken analog" — same writer(`_write_verify_marker`)
# / reader pairing risk as work_group.py's holder token (see tests/test_merge_slot.py).


def test_verify_marker_writer_reader_agreement_pid_fast_path_is_reached(tmp_path, monkeypatch):
    """REQUIRED bh-ytbb.4 regression: a marker `_write_verify_marker` (the WRITER) writes must be
    recognized as SAME-HOST by `_verify_dir_is_orphan`'s reader comparison. Proven via a
    DISTINGUISHING pid-liveness outcome (forced dead), not merely a boolean a broken
    grace/TTL-fallback path could also produce for a fresh dir — a fresh, unmarked-or-mismatched
    dir is also "not yet reaped" under grace/TTL, so that alone can't tell a real writer/reader
    agreement from a silently broken one. Fails if either side is still on
    `socket.gethostname()` while the other emits `host.host_id()`: the marker's host would never
    match the reader's comparison value, this would misclassify as cross-host, and the function
    would return False immediately instead of reaching the pid verdict below."""
    d = tmp_path / "verify-b1-agree"
    d.mkdir()
    marker_root = tmp_path / "active"
    worktree._write_verify_marker(
        d, "b1", "just check", marker_root=marker_root
    )  # WRITER: host=host.host_id()
    monkeypatch.setattr(worktree, "_pid_alive", lambda pid: False)  # only matters if REACHED
    # grace/ttl set far beyond `age` (~0) so ONLY the pid branch can produce True here.
    assert (
        worktree._verify_dir_is_orphan(
            d, time.time(), grace=999999, ttl=999999, marker_root=marker_root
        )
        is True
    )


def test_live_marker_pids_writer_reader_agreement(tmp_path):
    """Writer/reader agreement for the OTHER verify-dir reader, `_live_marker_pids` (feeds
    `sweep_verify_dirs`' batched pid-start prefetch) — must recognize a marker this process just
    wrote as same-host and live. Fails silently (empty set, not an error) if writer/reader are
    migrated out of step, exactly the "nothing matches anything" failure mode bh-ytbb.4 guards
    against."""
    d = tmp_path / "verify-b1-live-pids"
    d.mkdir()
    marker_root = tmp_path / "active"
    worktree._write_verify_marker(d, "b1", "just check", marker_root=marker_root)
    assert worktree._live_marker_pids([d], marker_root=marker_root) == {os.getpid()}


def test_verify_dir_pid_liveness_fast_path_is_reached_not_merely_correct(tmp_path, monkeypatch):
    """Regression: assert the same-host pid-liveness branch is actually REACHED (spied), not
    just that the final outcome happens to be right — a silent degradation to grace/TTL-only
    reaping (e.g. a writer/reader host mismatch) could give the SAME boolean for a fresh dir
    without ever calling `_pid_alive`."""
    d = tmp_path / "verify-b1-reached"
    d.mkdir()
    marker_root = tmp_path / "active"
    worktree._write_verify_marker(d, "b1", "just check", marker_root=marker_root)

    calls = []
    real_pid_alive = worktree._pid_alive

    def _spy(pid):
        calls.append(pid)
        return real_pid_alive(pid)

    monkeypatch.setattr(worktree, "_pid_alive", _spy)
    worktree._verify_dir_is_orphan(
        d, time.time(), grace=999999, ttl=999999, marker_root=marker_root
    )
    assert calls == [os.getpid()]  # the same-host pid-liveness branch actually ran


def test_verify_dir_liveness_survives_a_machine_rename(tmp_path, monkeypatch):
    """Regression: renaming the machine (its `socket.gethostname()` value changing) between
    marker-write and a later orphan check must NOT make a live verify dir look cross-host — the
    pid path must still fire, not fall back to the grace/TTL-only path. Before bh-ytbb.4, the
    marker embedded `socket.gethostname()`; a hostname change made a live dir's marker look
    cross-host and same-host liveness silently degraded to grace/TTL."""
    d = tmp_path / "verify-b1-renamed"
    d.mkdir()
    marker_root = tmp_path / "active"
    worktree._write_verify_marker(
        d, "b1", "just check", marker_root=marker_root
    )  # written under the "old" name
    monkeypatch.setattr(socket, "gethostname", lambda: "a-totally-renamed-machine")
    monkeypatch.setattr(worktree, "_pid_alive", lambda pid: False)  # dead → distinguishing True
    assert (
        worktree._verify_dir_is_orphan(
            d, time.time(), grace=999999, ttl=999999, marker_root=marker_root
        )
        is True
    )


def test_verify_dir_reused_hostname_on_different_host_id_is_cross_host(tmp_path, monkeypatch):
    """Regression: a DIFFERENT machine's verify-dir marker, sharing THIS host's hostname (VM
    clone, cloud image, reused label) but a distinct `host_id`, must never be treated as a
    same-host dir — even when the marker's pid number happens to be alive on this host. Before
    bh-ytbb.4, the comparison used `socket.gethostname()`; a reused hostname made a live
    cross-host dir falsely look same-host, and the sweep could reap or spare it for the wrong
    reason."""
    d = tmp_path / "verify-b1-elsewhere"
    d.mkdir()
    marker = {
        "host": str(uuid.uuid4()),  # a different machine's host_id — hostname irrelevant/reused
        "pid": os.getpid(),  # alive on THIS host, but must never be probed (cross-host)
        "pid_start": "whatever",
        "created_at": int(time.time()),
        "branch": "b1",
        "command": "just check",
        "worktree": str(d.absolute()),
        "identity": d.name,
    }
    marker_root = tmp_path / "active"
    marker_root.mkdir()
    worktree._verify_marker_path(marker_root, d).write_text(json.dumps(marker))

    def _boom(pid):
        raise AssertionError("pid liveness must never be probed for a different host_id")

    monkeypatch.setattr(worktree, "_pid_alive", _boom)
    # cross-host + fresh dir (age well under grace/ttl) => never probed, not (yet) an orphan.
    assert (
        worktree._verify_dir_is_orphan(
            d, time.time(), grace=999999, ttl=999999, marker_root=marker_root
        )
        is False
    )


def test_sweep_verify_dirs_reaps_a_legacy_in_checkout_marker(tmp_path, monkeypatch):
    """Pre-upgrade orphan directories remain reclaimable during the compatibility window."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    legacy = worktree.wt_dir(entry, "verify-main-legacy")
    legacy.mkdir(parents=True)
    marker = {
        "host": host.host_id(),
        "pid": 424242,
        "pid_start": "old",
        "created_at": int(time.time()),
        "branch": "main",
        "command": "just check",
    }
    (legacy / worktree.VERIFY_MARKER).write_text(json.dumps(marker))
    monkeypatch.setattr(worktree, "_pid_alive", lambda _pid: False)

    assert worktree.sweep_verify_dirs(entry) == 1
    assert not legacy.exists()


# ---- clean_checkout: verify-flagged init rules + bare-checkout hint (bh-7k1p) ----


def test_clean_checkout_runs_verify_flagged_init_rules(tmp_path, monkeypatch):
    """clean_checkout applies verify-flagged init rules in the bare checkout BEFORE the
    validation command — so validate_cmd sees a 'provisioned enough to validate' tree — and
    skips unflagged rules (heavy seat provisioning must not run per validation). Real git,
    real subprocesses: the validation command itself asserts the markers from inside the
    verify dir."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cfg = {**cfg, **_VERIFY_RULES}
    rc = worktree.clean_checkout(
        entry,
        "main",
        "sh -c 'test -f flagged.marker && test ! -f unflagged.marker'",
        cfg=cfg,
    )
    assert rc == 0


def test_clean_checkout_hint_on_validation_failure(tmp_path, monkeypatch, capsys):
    """A nonzero validate_cmd in the verify checkout appends the bare-checkout diagnostic hint
    to stderr — centrally, so every caller (submit / merge / batch / review) inherits it."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    rc = worktree.clean_checkout(entry, "main", "false", cfg=cfg)
    assert rc != 0
    err = capsys.readouterr().err
    assert "bare clean checkout" in err
    assert "verify: true" in err
    assert "docs/WORKTREES.md" in err


def test_clean_checkout_no_hint_on_success(tmp_path, monkeypatch, capsys):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    assert worktree.clean_checkout(entry, "main", "true", cfg=cfg) == 0
    assert "bare clean checkout" not in capsys.readouterr().err


def test_clean_checkout_real_git_leaves_no_verify_dirs(tmp_path, monkeypatch):
    """End-to-end with real git: validation runs in a real detached checkout and the invocation's
    verify dir (plus its marker) is gone afterwards."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)

    rc = worktree.clean_checkout(entry, "main", "true")
    assert rc == 0
    parent = worktree.wt_dir(entry, "x").parent
    assert not list(parent.glob(f"{worktree.VERIFY_LEAF_PREFIX}*"))
    marker_root = worktree._verify_marker_root(repo)
    assert marker_root is not None
    assert not list(marker_root.glob("*.json"))


def test_clean_checkout_real_git_is_clean_when_validation_starts(tmp_path, monkeypatch):
    """Issue #20: bh lifecycle metadata must not dirty the checkout seen by a selector."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cmd = "sh -c 'test -z \"$(git status --porcelain)\" && test ! -e .bh-verify.json'"

    assert worktree.clean_checkout(entry, "main", cmd) == 0


def test_clean_checkout_marker_store_failure_is_non_fatal(tmp_path, monkeypatch):
    """An unavailable external store retains markerless grace/TTL behavior and still validates."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("blocked")
    monkeypatch.setattr(worktree, "_verify_marker_root", lambda _main: blocker / "active")

    assert worktree.clean_checkout(entry, "main", "true") == 0


# ---- clean_checkout: validation verdict ledger (bh-dfx0) ---------------------
#
# Verdict pointers are keyed by (tree, cmd hash) below .git/bh/validation/verdicts/, and point
# at authoritative run manifests. Only reuse=True callers (submit; review --no-fresh) consult it;
# only a fresh GREEN verdict short-circuits. The logging command makes "did the validation
# actually run" directly observable.


def _log_cmd(tmp_path, rc=0, name="runs.log"):
    """A validation command that appends a line to a log file — observable run count."""
    log = tmp_path / name
    return log, f"sh -c 'echo ran >> {log}; exit {rc}'"


def _run_count(log):
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_clean_checkout_reuses_green_verdict(tmp_path, monkeypatch, capsys):
    """reuse=True with a fresh green verdict for the exact (sha, cmd) skips the checkout and the
    command entirely: rc 0, no second run, and the reuse line names the sha + recording time."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0  # records the green verdict
    assert _run_count(log) == 1
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert _run_count(log) == 1  # never re-ran — the whole checkout was skipped

    out = capsys.readouterr().out
    assert "validation verdict reused" in out
    assert worktree._branch_sha(entry, "main")[:7] in out
    # The derived pointer is git-private; the completed run it names remains authoritative.
    pointer = validation_ledger._verdict_path(
        entry, validation_ledger.tree_of(entry, "main"), validation_ledger.cmd_hash(cmd)
    )
    assert pointer is not None and pointer.is_file()


def test_clean_checkout_reuse_uses_selected_run_without_completed_run_rescan(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0
    monkeypatch.setattr(
        validation_records,
        "completed_run",
        lambda *args, **kwargs: pytest.fail("selected green run must not trigger a rescan"),
    )

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert _run_count(log) == 1


def test_reuse_minimal_monkeypatched_green_result_keeps_safe_completed_run_fallback(
    tmp_path, monkeypatch
):
    _cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    fallback = {"run_id": "run-fallback", "verdict": "green"}
    completed_calls = []
    uses = []
    monkeypatch.setattr(
        validation_ledger,
        "green_verdict",
        lambda *args, **kwargs: {"at": time.time(), "tree": "tree", "rc": 0},
    )
    monkeypatch.setattr(
        validation_records,
        "completed_run",
        lambda *args, **kwargs: completed_calls.append((args, kwargs)) or fallback,
    )
    monkeypatch.setattr(
        validation_records,
        "record_use",
        lambda *args, **kwargs: uses.append(kwargs),
    )
    monkeypatch.setattr(worktree.otel, "count_validation_reuse", lambda *args: None)

    assert worktree._reuse_verdict_hit(entry, "main", "just check", cfg={"work": {}}, bead="bh-x")
    assert len(completed_calls) == 1
    assert uses[0]["run_id"] == "run-fallback"


def test_clean_checkout_reuse_hit_counts_telemetry(tmp_path, monkeypatch):
    """A reuse hit increments the dedicated bh.work.validation.reused counter (tagged with the
    hive) — the series that keeps runs/duration interpretable once reuse is common."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)
    calls = []
    monkeypatch.setattr(
        worktree.otel, "count_validation_reuse", lambda attrs=None: calls.append(attrs)
    )

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0  # real run — no reuse count
    assert calls == []
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert calls == [{"bh.hive": str(entry.get("prefix", ""))}]


def test_clean_checkout_records_validated_head_not_stale_sha(tmp_path, monkeypatch):
    """The recorded verdict keys on the verify checkout's OWN HEAD, not the pre-resolved branch
    sha — so a branch moving between lookup and checkout (TOCTOU) can never make a verdict vouch
    for content it didn't see."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)
    stale = "d" * 40
    monkeypatch.setattr(worktree, "_branch_sha", lambda entry, branch: stale)

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0
    pointer = validation_ledger._verdict_path(
        entry, validation_ledger.tree_of(entry, "main"), validation_ledger.cmd_hash(cmd)
    )
    assert pointer is not None
    entries = [json.loads(pointer.read_text())]
    real_head = run(
        ["git", "-C", str(repo), "rev-parse", "main"], check=False, capture=True
    ).stdout.strip()
    assert [e["sha"] for e in entries] == [real_head]  # the validated tree, never the stale key


def test_clean_checkout_default_never_consults_ledger(tmp_path, monkeypatch):
    """The default (reuse=False) always runs fresh even when a green verdict exists. Since
    bh-ku9n9.17 (ADR Decision 4), merge / postland / finish / batch land no longer use this
    default — they pass reuse=True deliberately, because a hit there IS an exact tree match.
    This test still covers the caller that DOES take the default (`review --run`'s demo, the
    union-merge conflict tier): reuse stays opt-in, so an unflagged caller is fresh by
    construction."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0  # default → fresh run
    assert _run_count(log) == 2


def test_clean_checkout_red_verdict_not_reused(tmp_path, monkeypatch):
    """A recorded RED verdict is never reused: reuse=True revalidates (a failure must always be
    re-demonstrated, never served from cache)."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path, rc=1)

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 1  # records the red verdict
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 1
    assert _run_count(log) == 2  # revalidated — red is recorded but never trusted


def test_clean_checkout_stale_verdict_revalidates(tmp_path, monkeypatch):
    """A green verdict older than the TTL is stale — reuse=True revalidates."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0

    ledger = validation_ledger._verdict_path(
        entry, validation_ledger.tree_of(entry, "main"), validation_ledger.cmd_hash(cmd)
    )
    assert ledger is not None
    payload = json.loads(ledger.read_text())
    payload["at"] = time.time() - validation_ledger.LEDGER_TTL_SECONDS - 60
    ledger.write_text(json.dumps(payload))

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert _run_count(log) == 2  # expired → fresh run


def test_clean_checkout_future_at_never_grants_trust(tmp_path, monkeypatch):
    """bh-ku9n9.19, item 7 — the reason this bead went from P3 to P1. `_is_fresh` was
    `now - at <= ttl` with no lower bound: an entry planted (or produced by a forward clock jump
    later corrected by NTP — no file-editing required) with `at` ten years in the future is
    trivially `<= ttl` forever, so it never goes stale. Since bh-ku9n9.17, `clean_checkout`'s
    `reuse=True` is exactly the landing boundary — merge / postland / finish / batch — the one
    place a wrong verdict here reaches main. A future `at` must never reuse there."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0
    assert _run_count(log) == 1

    ledger = validation_ledger._verdict_path(
        entry, validation_ledger.tree_of(entry, "main"), validation_ledger.cmd_hash(cmd)
    )
    assert ledger is not None
    payload = json.loads(ledger.read_text())
    payload["at"] = time.time() + 10 * 365 * 24 * 60 * 60  # ten years ahead
    ledger.write_text(json.dumps(payload))

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert _run_count(log) == 2  # a future `at` is a miss, not an indefinitely-extended trust


def test_clean_checkout_cmd_change_revalidates(tmp_path, monkeypatch):
    """The cmd hash is half the key: the same sha with a DIFFERENT validation command never
    reuses (minimal env-drift coverage — a changed command means a changed contract)."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log_a, cmd_a = _log_cmd(tmp_path, name="a.log")
    log_b, cmd_b = _log_cmd(tmp_path, name="b.log")

    assert worktree.clean_checkout(entry, "main", cmd_a, cfg=cfg) == 0  # green for (sha, cmd_a)
    assert worktree.clean_checkout(entry, "main", cmd_b, cfg=cfg, reuse=True) == 0
    assert _run_count(log_b) == 1  # cmd_b has no verdict — it ran fresh


# ---- synchronous-contract heartbeat (bh-i0p1.4) -----------------------------
#
# A validation command shaped like `just check` can run 5-15 minutes on a large suite — long
# enough that a caller watching for output, not wall-clock, can mistake a quiet stretch for a
# hang and reach for backgrounding/polling instead of just waiting on the call. `clean_checkout`
# prints an inline heads-up right before it actually pays that cost, so the guidance is seen by
# every caller regardless of which docs it did or didn't read — and stays silent on the reuse
# fast path, where there's nothing to wait on.


def test_clean_checkout_announces_before_a_real_run(tmp_path, monkeypatch, capsys):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    assert worktree.clean_checkout(entry, "main", "true", cfg=cfg) == 0
    out = capsys.readouterr().out
    assert "validating main" in out
    assert "synchronously" in out


def test_clean_checkout_reuse_hit_stays_silent_on_the_heartbeat(tmp_path, monkeypatch, capsys):
    """A reused verdict short-circuits before the real run — so the heartbeat, which only makes
    sense once we're actually about to wait on a subprocess, never prints on that path."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0
    capsys.readouterr()  # drain the first (real) run's own heartbeat
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert "validating main" not in capsys.readouterr().out


def test_clean_checkout_execution_and_reuse_persist_end_to_end_records(tmp_path, monkeypatch):
    """The real execution boundary creates one run/use; reuse adds a use and no execution."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    assert worktree.clean_checkout(entry, "main", "true", cfg=cfg, bead="bh-x", phase="submit") == 0

    root = repo / ".git/bh/validation"
    run_paths = list((root / "runs").glob("*/manifest.json"))
    use_paths = list((root / "uses").glob("*.json"))
    assert len(run_paths) == len(use_paths) == 1
    run = json.loads(run_paths[0].read_text())
    use = json.loads(use_paths[0].read_text())
    assert (run["bead"], run["phase"], run["branch"]) == ("bh-x", "submit", "main")
    assert (run["lifecycle"], run["verdict"], run["exit_code"]) == (
        "completed",
        "green",
        0,
    )
    assert use["run_id"] == run["run_id"] and use["reused"] is False
    assert not list((root / "active").glob("*.json"))

    assert (
        worktree.clean_checkout(
            entry, "main", "true", cfg=cfg, reuse=True, bead="bh-x", phase="submit"
        )
        == 0
    )
    assert len(list((root / "runs").glob("*/manifest.json"))) == 1
    uses = [json.loads(path.read_text()) for path in (root / "uses").glob("*.json")]
    assert len(uses) == 2
    assert {item["run_id"] for item in uses} == {run["run_id"]}
    assert {item["reused"] for item in uses} == {False, True}


def test_clean_checkout_missing_binary_is_completed_none_not_red(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    rc = worktree.clean_checkout(
        entry,
        "main",
        "definitely-not-a-beadhive-test-binary",
        cfg=cfg,
        bead="bh-x",
        phase="review",
    )
    assert rc != 0
    manifests = list((repo / ".git/bh/validation/runs").glob("*/manifest.json"))
    assert len(manifests) == 1
    run = json.loads(manifests[0].read_text())
    assert (run["lifecycle"], run["verdict"], run["reason"]) == (
        "completed",
        "none",
        "missing_binary",
    )
    assert run["priority"]["applied"] is False
    assert run["priority"]["mechanism"] == "unavailable"
    uses = list((repo / ".git/bh/validation/uses").glob("*.json"))
    assert len(uses) == 1


def test_clean_checkout_missing_binary_preserves_disabled_priority_policy(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["work"] = {"validation_priority": {"enabled": False}}

    rc = worktree.clean_checkout(entry, "main", "absent-disabled-priority-gate", cfg=cfg)

    assert rc == 127
    run = json.loads(next((repo / ".git/bh/validation/runs").glob("*/manifest.json")).read_text())
    assert run["reason"] == "missing_binary"
    assert run["priority"]["applied"] is False
    assert run["priority"]["mechanism"] == "disabled"


def test_clean_checkout_existing_relative_executable_exit_127_stays_red(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    executable = repo / "gate-127"
    executable.write_text("#!/bin/sh\nexit 127\n")
    executable.chmod(0o755)
    _git("add", "gate-127", cwd=repo)
    _git("commit", "-qm", "test: add relative gate", cwd=repo)

    rc = worktree.clean_checkout(entry, "main", "./gate-127", cfg=cfg, bead="bh-x")

    assert rc == 127
    run = json.loads(next((repo / ".git/bh/validation/runs").glob("*/manifest.json")).read_text())
    assert (run["lifecycle"], run["verdict"], run["reason"]) == (
        "completed",
        "red",
        "command_exit",
    )
    assert run["priority"]["applied"] is True


def test_clean_checkout_missing_shebang_interpreter_stays_missing(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    executable = repo / "gate-missing-interpreter"
    executable.write_text("#!/definitely/no/beadhive-interpreter\nexit 0\n")
    executable.chmod(0o755)
    _git("add", "gate-missing-interpreter", cwd=repo)
    _git("commit", "-qm", "test: add gate with missing interpreter", cwd=repo)

    rc = worktree.clean_checkout(entry, "main", "./gate-missing-interpreter", cfg=cfg, bead="bh-x")

    assert rc == 127
    run = json.loads(next((repo / ".git/bh/validation/runs").glob("*/manifest.json")).read_text())
    assert (run["lifecycle"], run["verdict"], run["reason"]) == (
        "completed",
        "none",
        "missing_binary",
    )
    assert run["priority"]["applied"] is False


def test_clean_checkout_crlf_shebang_preserves_kernel_missing_interpreter(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    executable = repo / "gate-crlf-shebang"
    executable.write_bytes(b"#!/bin/sh\r\nexit 0\r\n")
    executable.chmod(0o755)
    _git("add", "gate-crlf-shebang", cwd=repo)
    _git("commit", "-qm", "test: add CRLF shebang gate", cwd=repo)

    rc = worktree.clean_checkout(entry, "main", "./gate-crlf-shebang", cfg=cfg, bead="bh-x")

    assert rc == 127
    run = json.loads(next((repo / ".git/bh/validation/runs").glob("*/manifest.json")).read_text())
    assert (run["lifecycle"], run["verdict"], run["reason"]) == (
        "completed",
        "none",
        "missing_binary",
    )
    assert run["priority"]["applied"] is False


def test_clean_checkout_resolves_relative_launch_path_in_child_environment(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    executable = repo / "validation-bin" / "relative-gate"
    executable.parent.mkdir()
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    _git("add", "validation-bin/relative-gate", cwd=repo)
    _git("commit", "-qm", "test: add PATH gate", cwd=repo)
    monkeypatch.setenv("PATH", f"validation-bin{os.pathsep}{os.environ['PATH']}")

    rc = worktree.clean_checkout(entry, "main", "relative-gate", cfg=cfg, bead="bh-x")

    assert rc == 0
    run = json.loads(next((repo / ".git/bh/validation/runs").glob("*/manifest.json")).read_text())
    assert (run["lifecycle"], run["verdict"], run["reason"]) == (
        "completed",
        "green",
        "command_exit",
    )
    assert run["priority"]["applied"] is True


def test_clean_checkout_path_skips_missing_interpreter_and_uses_later_entry(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    broken = repo / "broken-bin" / "path-gate"
    valid = repo / "valid-bin" / "path-gate"
    broken.parent.mkdir()
    valid.parent.mkdir()
    broken.write_text("#!/definitely/no/beadhive-interpreter\nexit 1\n")
    valid.write_text("#!/bin/sh\nexit 0\n")
    broken.chmod(0o755)
    valid.chmod(0o755)
    _git("add", "broken-bin/path-gate", "valid-bin/path-gate", cwd=repo)
    _git("commit", "-qm", "test: add fallback PATH gates", cwd=repo)
    monkeypatch.setenv("PATH", f"broken-bin{os.pathsep}valid-bin{os.pathsep}{os.environ['PATH']}")

    rc = worktree.clean_checkout(entry, "main", "path-gate", cfg=cfg, bead="bh-x")

    assert rc == 0
    run = json.loads(next((repo / ".git/bh/validation/runs").glob("*/manifest.json")).read_text())
    assert (run["verdict"], run["reason"]) == ("green", "command_exit")
    assert run["priority"]["applied"] is True


def test_clean_checkout_keeps_complete_external_run_artifacts(tmp_path, monkeypatch):
    """The clean verify checkout may disappear, but its configured artifact root cannot.

    This exercises the real validation subprocess rather than merely inspecting
    a manifest: reports and gate output are siblings in one fresh per-run
    directory after the verify checkout's cleanup.
    """
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    external = tmp_path / "mounted-validation-artifacts"
    cfg["work"] = {"validation_artifact_root": str(external)}
    command = "sh -c 'echo report > \"$BH_TEST_REPORT_DIR/report.xml\"; echo durable-gate'"

    assert worktree.clean_checkout(entry, "main", command, cfg=cfg, bead="bh-x") == 0

    manifest = json.loads(
        next((repo / ".git/bh/validation/runs").glob("*/manifest.json")).read_text()
    )
    artifacts = manifest["artifacts"]
    directory = Path(artifacts["directory"])
    assert directory.parent == external
    assert Path(artifacts["reports"]) == directory / "reports"
    assert (directory / "reports" / "report.xml").read_text().strip() == "report"
    assert (directory / "gate.log").read_text().strip() == "durable-gate"
    assert manifest["summary"]["tree"] == manifest["tree"]


@pytest.mark.parametrize(
    ("configured", "environment"),
    [("relative/artifacts", None), ("", "relative/artifacts")],
)
def test_clean_checkout_refuses_relative_artifact_root_before_runner(
    tmp_path, monkeypatch, configured, environment
):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["work"] = {"validation_artifact_root": configured}
    if environment is not None:
        monkeypatch.setenv("BH_VALIDATION_ARTIFACT_ROOT", environment)
    before_worktrees = run(
        ["git", "worktree", "list", "--porcelain"], cwd=str(repo), check=True, capture=True
    ).stdout
    verify_parent = worktree.wt_dir(entry, "verify-main").parent
    before_verify_dirs = sorted(verify_parent.iterdir()) if verify_parent.exists() else []
    marker_root = worktree._verify_marker_root(repo)
    before_markers = sorted(marker_root.iterdir()) if marker_root and marker_root.exists() else []
    ran = []
    original = worktree.run

    def observe(cmd, **kwargs):
        if list(cmd)[:1] != ["git"]:
            ran.append(cmd)
        return original(cmd, **kwargs)

    monkeypatch.setattr(worktree, "run", observe)
    assert worktree.clean_checkout(entry, "main", "true", cfg=cfg, bead="bh-x") == 2
    assert ran == []
    assert (
        run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=str(repo),
            check=True,
            capture=True,
        ).stdout
        == before_worktrees
    )
    assert (sorted(verify_parent.iterdir()) if verify_parent.exists() else []) == before_verify_dirs
    assert (
        sorted(marker_root.iterdir()) if marker_root and marker_root.exists() else []
    ) == before_markers
    assert not list((repo / ".git/bh/validation/runs").glob("*/manifest.json"))


@pytest.mark.parametrize("seam", ["head", "tree", "begin_run"])
def test_clean_checkout_cleans_verify_checkout_when_pre_run_metadata_raises(
    tmp_path, monkeypatch, seam
):
    """Every exception after `worktree add` must release its registration and marker."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    before_worktrees = run(
        ["git", "worktree", "list", "--porcelain"], cwd=str(repo), check=True, capture=True
    ).stdout
    verify_parent = worktree.wt_dir(entry, "verify-main").parent
    before_verify_dirs = sorted(verify_parent.iterdir()) if verify_parent.exists() else []
    marker_root = worktree._verify_marker_root(repo)
    before_markers = sorted(marker_root.iterdir()) if marker_root and marker_root.exists() else []

    if seam == "head":
        original = worktree._run_git

        def fail_head(argv, **kwargs):
            if list(argv)[-2:] == ["rev-parse", "HEAD"]:
                raise RuntimeError("head lookup failed")
            return original(argv, **kwargs)

        monkeypatch.setattr(worktree, "_run_git", fail_head)
        error = "head lookup failed"
    elif seam == "tree":
        monkeypatch.setattr(
            validation_ledger,
            "tree_of",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("tree lookup failed")),
        )
        error = "tree lookup failed"
    else:
        monkeypatch.setattr(
            validation_records,
            "begin_run",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("run allocation failed")),
        )
        error = "run allocation failed"

    with pytest.raises(RuntimeError, match=error):
        worktree.clean_checkout(entry, "main", "true", cfg=cfg, bead="bh-x")

    assert (
        run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=str(repo),
            check=True,
            capture=True,
        ).stdout
        == before_worktrees
    )
    assert (sorted(verify_parent.iterdir()) if verify_parent.exists() else []) == before_verify_dirs
    assert (
        sorted(marker_root.iterdir()) if marker_root and marker_root.exists() else []
    ) == before_markers


def test_clean_checkout_checkout_failure_is_a_terminal_none_use(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(worktree, "_prepare_verify_worktree", lambda *_args: (None, 23))
    assert (
        worktree.clean_checkout(entry, "main", "true", cfg=cfg, bead="bh-x", phase="submit") == 23
    )
    path = next((repo / ".git/bh/validation/runs").glob("*/manifest.json"))
    run = json.loads(path.read_text())
    assert (run["verdict"], run["reason"], run["exit_code"]) == (
        "none",
        "checkout_failure",
        23,
    )
    assert len(list((repo / ".git/bh/validation/uses").glob("*.json"))) == 1


def test_clean_checkout_setup_exception_finishes_and_clears_liveness(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)

    def fail_setup(*_args, **_kwargs):
        raise RuntimeError("setup failed")

    monkeypatch.setattr(worktree, "run_init", fail_setup)
    with pytest.raises(RuntimeError, match="setup failed"):
        worktree.clean_checkout(entry, "main", "true", cfg=cfg, bead="bh-x", phase="review")
    path = next((repo / ".git/bh/validation/runs").glob("*/manifest.json"))
    run = json.loads(path.read_text())
    assert (run["lifecycle"], run["verdict"], run["reason"]) == (
        "completed",
        "none",
        "setup_failure",
    )
    assert len(list((repo / ".git/bh/validation/uses").glob("*.json"))) == 1
    assert not list((repo / ".git/bh/validation/active").glob("*.json"))


def test_clean_checkout_honors_only_explicit_valid_v1_runner_protocol(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["work"] = {"validation_protocol": "beadhive-validation-result/v1"}
    runner = tmp_path / "typed-runner"
    runner.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "verdict = sys.argv[1]\n"
        "payload = {'protocol': 'beadhive-validation-result', 'version': 1, "
        "'verdict': verdict, 'reason': 'runner refusal'}\n"
        "with open(os.environ['BH_VALIDATION_RESULT_PATH'], 'w') as out:\n"
        "    json.dump(payload, out)\n"
        "raise SystemExit(42)\n"
    )
    runner.chmod(0o755)

    assert worktree.clean_checkout(entry, "main", f"{runner} none", cfg=cfg) == 42
    first = sorted((repo / ".git/bh/validation/runs").glob("*/manifest.json"))[0]
    assert json.loads(first.read_text())["verdict"] == "none"

    # Contradictory green+nonzero output is untrusted and cannot downgrade ordinary red.
    assert worktree.clean_checkout(entry, "main", f"{runner} green", cfg=cfg) == 42
    manifests = [
        json.loads(path.read_text())
        for path in (repo / ".git/bh/validation/runs").glob("*/manifest.json")
    ]
    assert sorted(item["verdict"] for item in manifests) == ["none", "red"]


def test_clean_checkout_observed_interruption_finishes_none(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    real_run = worktree.run

    def interrupt_validation(cmd, **kwargs):
        if list(cmd)[:1] != ["git"]:
            raise KeyboardInterrupt
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(worktree, "run", interrupt_validation)
    with pytest.raises(KeyboardInterrupt):
        worktree.clean_checkout(entry, "main", "true", cfg=cfg, bead="bh-x", phase="review")
    path = next((repo / ".git/bh/validation/runs").glob("*/manifest.json"))
    run = json.loads(path.read_text())
    assert (run["lifecycle"], run["verdict"], run["reason"]) == (
        "completed",
        "none",
        "interrupted",
    )
    assert len(list((repo / ".git/bh/validation/uses").glob("*.json"))) == 1
    assert not list((repo / ".git/bh/validation/active").glob("*.json"))


def test_sweep_classifies_dead_run_abandoned_and_reaps_its_checkout(tmp_path, monkeypatch):
    _cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    checkout = worktree.wt_dir(entry, "verify-main-dead01")
    checkout.mkdir(parents=True)
    run = validation_records.begin_run(
        repo,
        bead="bh-x",
        phase="submit",
        branch="main",
        worktree=checkout,
        sha="sha",
        tree="tree",
        command_hash="hash",
        command="true",
        owner_pid=999_999_999,
        owner_start="dead-token",
    )
    assert run is not None
    monkeypatch.setattr(worktree, "_pid_alive", lambda _pid: False)

    assert worktree.sweep_verify_dirs(entry, grace=0, ttl=3600) == 1
    assert not checkout.exists()
    manifest = validation_records.read_run(repo, run["run_id"])
    assert (manifest["lifecycle"], manifest["verdict"], manifest["reason"]) == (
        "abandoned",
        "none",
        "owner_dead",
    )
    assert not list((repo / ".git/bh/validation/active").glob("*.json"))


def test_validation_ledger_roundtrip_and_corruption(tmp_path, monkeypatch):
    """Verdict-index contract: exact-key green hit; misses are fail-closed; a red run revokes a
    green pointer; and a corrupt pointer heals when a later green run rebuilds it."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)

    validation_ledger.record(entry, "abc123", "just check", 0)
    hit = validation_ledger.green_verdict(entry, "abc123", "just check")
    assert hit is not None and hit["rc"] == 0 and hit["host"]
    assert validation_ledger.green_verdict(entry, "abc123", "other cmd") is None
    assert validation_ledger.green_verdict(entry, "zzz999", "just check") is None

    ledger = validation_ledger._verdict_path(
        entry, validation_ledger.tree_of(entry, "abc123"), validation_ledger.cmd_hash("just check")
    )
    assert ledger is not None
    ledger.write_text("not json {")
    assert validation_ledger.green_verdict(entry, "abc123", "just check") is None  # no raise
    validation_ledger.record(entry, "def456", "just check", 0)  # heals the corrupt file
    assert validation_ledger.green_verdict(entry, "def456", "just check") is not None

    validation_ledger.record(entry, "abc123", "just check", 1)  # red revokes green
    assert validation_ledger.green_verdict(entry, "abc123", "just check") is None


# ---- the key is the TREE, not the commit (bh-ku9n9.3) -----------------------
#
# `docs/design/attested-green-adr.md`, "The load-bearing choice". A verdict is earned by running
# the gate against literal file content, so it transfers to any commit carrying the byte-
# identical tree and to NOTHING else. The whole measured payoff is the first test below: of the
# 244 commits in this repo whose tree equals a parent's, 242 are merge commits — strip merges
# and duplication is 0.4%, so `--no-ff` onto an unmoved main IS the case.
#
# The invariant the rest of the block holds: EXACT tree match only. Never a same-patch rebase
# onto a different base, never a subtree, never "close enough" — those revalidate, always.


def _commit_file(repo, name, content, message):
    """Commit `content` to `name` in `repo`, returning the new HEAD sha."""
    (repo / name).write_text(content)
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", message, cwd=repo)
    return _gitout("rev-parse", "HEAD", cwd=repo)


def _tree_of(repo, rev):
    return _gitout("rev-parse", f"{rev}^{{tree}}", cwd=repo)


def test_no_ff_merge_onto_unmoved_main_reuses_the_branch_tip_verdict(tmp_path, monkeypatch):
    """THE case this re-key exists for. main hasn't moved since the branch forked, so the
    `--no-ff` merge commit's tree is byte-identical to the tip's — a new sha the sha-keyed
    ledger had never seen, and a full gate run for content the tip run already proved. Keyed on
    the tree, the branch-tip run covers the merge for free."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)

    _git("checkout", "-q", "-b", "feature", cwd=repo)
    tip = _commit_file(repo, "feature.txt", "the change\n", "feat: the change")
    _git("checkout", "-q", "main", cwd=repo)
    assert worktree.clean_checkout(entry, "feature", cmd, cfg=cfg) == 0  # the branch-tip run
    assert _run_count(log) == 1

    _git("merge", "--no-ff", "--no-edit", "-q", "feature", cwd=repo)
    merge_sha = _gitout("rev-parse", "main", cwd=repo)
    assert merge_sha != tip  # a genuinely new commit…
    assert _tree_of(repo, merge_sha) == _tree_of(repo, tip)  # …over byte-identical content

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert _run_count(log) == 1  # the merge rode the tip's verdict — no second run


def test_merge_onto_a_moved_main_misses_and_revalidates(tmp_path, monkeypatch):
    """The invalidation half, and it needs no hand-written rule: main moved, so the merge tree
    differs from BOTH parents' trees, the lookup misses, and the gate runs."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)

    _git("checkout", "-q", "-b", "feature", cwd=repo)
    tip = _commit_file(repo, "feature.txt", "the change\n", "feat: the change")
    _git("checkout", "-q", "main", cwd=repo)
    _commit_file(repo, "other.txt", "someone else landed\n", "feat: main moved")
    assert worktree.clean_checkout(entry, "feature", cmd, cfg=cfg) == 0
    assert _run_count(log) == 1

    _git("merge", "--no-ff", "--no-edit", "-q", "feature", cwd=repo)
    assert _tree_of(repo, "main") != _tree_of(repo, tip)  # content neither parent had alone

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert _run_count(log) == 2  # never proved green — the gate ran


def test_editing_the_validate_recipe_invalidates_every_prior_verdict(tmp_path, monkeypatch):
    """The scheme is self-covering: the justfile that DEFINES the gate is itself a file in the
    tree, so weakening the recipe changes the tree hash and no verdict earned under the stronger
    one can be honored by mistake."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)

    _commit_file(repo, "justfile", "check:\n    the-strong-gate\n", "chore: the gate")
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0
    assert _run_count(log) == 1

    _commit_file(repo, "justfile", "check:\n    true\n", "chore: weaken the gate")
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg, reuse=True) == 0
    assert _run_count(log) == 2  # the recipe is IN the tree — the old verdict is unreachable


def test_the_same_patch_on_a_different_base_never_reuses(tmp_path, monkeypatch):
    """NEVER, from the ADR's equality matrix. Identical patch, different base: the resulting
    content differs, the combination was never tested, and no amount of "it is the same change"
    makes a rebase reuse a verdict. Only exact tree equality transfers."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)

    _git("checkout", "-q", "-b", "feature", cwd=repo)
    patch_tip = _commit_file(repo, "feature.txt", "the change\n", "feat: the change")
    assert worktree.clean_checkout(entry, "feature", cmd, cfg=cfg) == 0
    assert _run_count(log) == 1

    _git("checkout", "-q", "main", cwd=repo)
    _commit_file(repo, "other.txt", "a different base\n", "feat: main moved")
    _git("checkout", "-q", "-b", "rebased", cwd=repo)
    _git("cherry-pick", patch_tip, cwd=repo)  # the SAME patch, new base
    assert _gitout("log", "-1", "--format=%s", cwd=repo) == "feat: the change"
    assert _tree_of(repo, "rebased") != _tree_of(repo, patch_tip)

    assert worktree.clean_checkout(entry, "rebased", cmd, cfg=cfg, reuse=True) == 0
    assert _run_count(log) == 2  # revalidated, as the matrix requires


def test_a_subtree_match_never_reuses(tmp_path, monkeypatch):
    """The other NEVER row: a subdirectory's tree object is byte-identical to content that was
    validated, and it still says nothing about the combination under test — so it is never a
    key. Only the ROOT tree of a validated rev can hit."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    log, cmd = _log_cmd(tmp_path)

    (repo / "sub").mkdir()
    _commit_file(repo, "sub/a.txt", "shared\n", "feat: a subdir")
    subtree = _gitout("rev-parse", "HEAD:sub", cwd=repo)
    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0
    assert _run_count(log) == 1

    assert subtree != _tree_of(repo, "main")
    assert validation_ledger.green_verdict(entry, subtree, cmd) is None


def test_observed_commit_shas_are_metadata_not_identity(tmp_path, monkeypatch):
    """Two commits, one tree: ONE entry keyed on the tree, carrying both shas as metadata. The
    shas are the join key a later historical upload needs — nothing here reads them back, and
    no commit sha is ever part of the key."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _, cmd = _log_cmd(tmp_path)

    _git("checkout", "-q", "-b", "feature", cwd=repo)
    tip = _commit_file(repo, "feature.txt", "the change\n", "feat: the change")
    _git("checkout", "-q", "main", cwd=repo)
    _git("merge", "--no-ff", "--no-edit", "-q", "feature", cwd=repo)
    merge_sha = _gitout("rev-parse", "main", cwd=repo)

    validation_ledger.record(entry, tip, cmd, 0)
    validation_ledger.record(entry, merge_sha, cmd, 0)

    pointer = validation_ledger._verdict_path(
        entry, _tree_of(repo, tip), validation_ledger.cmd_hash(cmd)
    )
    assert pointer is not None
    e = json.loads(pointer.read_text())
    assert e["tree"] == _tree_of(repo, tip)
    assert set(e["shas"]) == {tip, merge_sha}  # both observed commits, as metadata
    assert e["sha"] == merge_sha  # the most recent observation


def test_the_ttl_comes_from_config_as_an_iso8601_duration(tmp_path, monkeypatch):
    """`work.ledger_ttl` is the staleness window, per-hive over global (default P1D — exactly
    the 24h bh-dfx0 shipped). A verdict older than the CONFIGURED duration is stale even when it
    is well inside that default.

    `cfg` is passed explicitly to `clean_checkout`/`green_verdict` rather than monkeypatching
    `validation_ledger.config.load` (bh-ku9n9.19, item 2): the ledger now threads a caller-
    supplied `cfg` through to its TTL lookup instead of silently re-reading config from disk, so
    the test can say what it means directly."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _, cmd = _log_cmd(tmp_path)
    cfg["work"] = {"ledger_ttl": "P1D"}  # global…
    entry["work"] = {"ledger_ttl": "PT30M"}  # …per-hive wins

    assert worktree.clean_checkout(entry, "main", cmd, cfg=cfg) == 0
    run = validation_records.latest_run(
        repo,
        tree=validation_ledger.tree_of(entry, "main"),
        command_hash=validation_ledger.cmd_hash(cmd),
    )
    assert run is not None
    run["finished_at"] = datetime.datetime.fromtimestamp(time.time() - 31 * 60, UTC).isoformat()
    validation_records._atomic_json(
        repo / ".git/bh/validation/runs" / run["run_id"] / "manifest.json", run
    )
    validation_ledger.rebuild_verdict_index(entry)

    assert validation_ledger.green_verdict(entry, "main", cmd, cfg=cfg) is None
    entry["work"] = {"ledger_ttl": "PT4H"}  # widen it and the same entry is fresh again
    assert validation_ledger.green_verdict(entry, "main", cmd, cfg=cfg) is not None


# ---- worktree manager selection + create observers (bh-055ot.1) -------------------------------
#
# Exactly one configured ``worktrees.manager`` (native git; the default and only legal value)
# executes worktree mechanics. No plugin is consulted in registry order to create or remove a
# worktree; ``wt_creating``/``wt_created`` remain a separate, best-effort observer list.


def _fake_plugin(name, *, enabled=True, wt_creating=None, wt_created=None):
    # Runtime projections are manifest-authoritative.  Use the built-in IDs that actually
    # declare the exercised event while retaining ``name`` only as a case label.
    del name
    plugin_id = "repowise" if wt_creating is not None or wt_created is not None else "orca"
    return plugins.Plugin(
        name=plugin_id,
        cli=typer.Typer(),
        enabled=lambda cfg, entry: enabled,
        wt_creating=wt_creating,
        wt_created=wt_created,
    )


def test_notify_wt_created_continues_after_a_raising_plugin(monkeypatch, capsys):
    called = []

    def boom(cfg, entry, **kw):
        raise RuntimeError("kaboom")

    def ok(cfg, entry, **kw):
        called.append(kw)

    monkeypatch.setattr(
        plugins,
        "registry",
        lambda: [_fake_plugin("boom", wt_created=boom), _fake_plugin("ok", wt_created=ok)],
    )
    worktree._notify_wt_create(
        "wt_created", {}, {}, main=Path("/main"), branch="b", target=Path("/target")
    )

    assert called == [{"main": Path("/main"), "branch": "b", "target": Path("/target")}]
    assert "kaboom" in capsys.readouterr().err


# ---- _do_add: explicit create/attach routing through the selected manager ---------------------


def test_do_add_notifies_before_and_after_native_create(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    target = worktree.wt_dir(entry, "observe-1")
    branch = "wt/bead/issue/observe-1"
    calls = []

    def before(cfg, entry, **kw):
        calls.append(("before", kw))

    def after(cfg, entry, **kw):
        calls.append(("after", kw))

    monkeypatch.setattr(
        plugins,
        "registry",
        lambda: [_fake_plugin("observer", wt_creating=before, wt_created=after)],
    )

    worktree._do_add(cfg, entry, repo, branch, target, new_branch=True, start_point="main")

    assert calls == [
        (
            "before",
            {"main": repo, "branch": branch, "target": target, "start_point": "main"},
        ),
        ("after", {"main": repo, "branch": branch, "target": target}),
    ]


def test_do_add_uses_one_plugin_snapshot_across_every_create_phase(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    target = worktree.wt_dir(entry, "snapshot-1")
    branch = "wt/bead/issue/snapshot-1"
    predicate_calls: list[str] = []
    source_calls: list[bool] = []
    phase_calls: list[str] = []
    original_source = plugins.builtin_manifest_source

    def source():
        source_calls.append(True)
        if len(source_calls) > 1:
            raise AssertionError("manifest source was re-evaluated within one create action")
        return original_source()

    def mutable_enabled(plugin_id):
        def enabled(_cfg, _entry):
            predicate_calls.append(plugin_id)
            return predicate_calls.count(plugin_id) == 1

        return enabled

    def before(_cfg, _entry, **_kwargs):
        phase_calls.append("before")

    def after(_cfg, _entry, **_kwargs):
        phase_calls.append("after")

    orca = _fake_plugin("orca")
    repowise = _fake_plugin("repowise", wt_creating=before, wt_created=after)
    orca = plugins.Plugin(
        **{**orca.__dict__, "enabled": mutable_enabled("orca")},
    )
    repowise = plugins.Plugin(
        **{**repowise.__dict__, "enabled": mutable_enabled("repowise")},
    )
    monkeypatch.setattr(plugins, "registry", lambda: [orca, repowise])
    monkeypatch.setattr(plugins, "builtin_manifest_source", source)
    monkeypatch.setattr(worktree, "run_init", lambda *_args: None)
    monkeypatch.setattr(worktree, "provision_observaloop", lambda *_args: None)

    worktree._do_add(cfg, entry, repo, branch, target, new_branch=True)

    assert phase_calls == ["before", "after"]
    assert target.exists()  # the native manager created it between the two observer phases
    assert predicate_calls == ["orca", "repowise"]
    assert source_calls == [True]


def _diverged_branch(repo, branch):
    """E37 fixture: `branch` carries one commit on the old main tip, then main moves past it."""
    _git("branch", branch, cwd=repo)
    _git("checkout", "-q", branch, cwd=repo)
    (repo / "b.txt").write_text("bead work")
    _git("add", "b.txt", cwd=repo)
    _git("commit", "-qm", "bead work", cwd=repo)
    _git("checkout", "-q", "main", cwd=repo)
    (repo / "m.txt").write_text("unrelated main work")
    _git("add", "m.txt", cwd=repo)
    _git("commit", "-qm", "main moves on", cwd=repo)
    return run(["git", "-C", str(repo), "rev-parse", branch], capture=True, env=_CLEAN_ENV).stdout


def test_attach_never_moves_a_branch_tip_when_its_base_has_diverged(tmp_path, monkeypatch, capsys):
    """E37: attaching an existing branch whose recorded base (`main`) has since moved past it
    keeps the branch at its own tip — no merge, rebase, or fast-forward — and Beadhive's own
    pre-check names the divergence instead of trusting the manager to honour `base`."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/b-2"
    before = _diverged_branch(repo, branch)
    target = worktree.wt_dir(entry, "b-2")

    handle = worktree._worktree_lifecycle_service(cfg, entry).attach(
        WorktreeSpec(repo, branch, target, "main")
    )

    after = run(["git", "-C", str(repo), "rev-parse", branch], capture=True, env=_CLEAN_ENV)
    head = run(["git", "-C", str(target), "rev-parse", "HEAD"], capture=True, env=_CLEAN_ENV)
    assert after.stdout == before
    assert head.stdout == before
    assert not (target / "m.txt").exists()  # main's newer commit was NOT pulled in
    assert (handle.path, handle.branch, handle.base) == (target, branch, "main")
    assert "never moves a branch tip" in capsys.readouterr().err


def test_do_add_attach_routes_to_the_manager_attach_and_keeps_the_tip(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/attach-1"
    before = _diverged_branch(repo, branch)
    target = worktree.wt_dir(entry, "attach-1")
    git_calls = []
    real_run_git = worktree._run_git

    def spy(args, **kw):
        git_calls.append(args)
        return real_run_git(args, **kw)

    monkeypatch.setattr(worktree, "_run_git", spy)

    worktree._do_add(cfg, entry, repo, branch, target, new_branch=False, start_point="ignored")

    after = run(["git", "-C", str(repo), "rev-parse", branch], capture=True, env=_CLEAN_ENV)
    assert after.stdout == before
    assert target.exists()
    worktree_calls = [c for c in git_calls if "worktree" in c]
    assert worktree_calls[:2] == [
        ["git", "-C", str(repo), "worktree", "prune"],
        ["git", "-C", str(repo), "worktree", "add", str(target), branch],
    ]


def test_do_add_never_consults_orca_even_with_orca_worktrees_enabled(tmp_path, monkeypatch):
    """The retired Orca delegation (bh-055ot.1): `orca.worktrees` no longer changes worktree
    mechanics — `ensure()` creates natively, never shells out to `orca`, and still runs init."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["orca"] = {"enabled": True, "worktrees": {"enabled": True}}
    cfg["worktrees"] = {"init": [{"run": "touch native.marker"}]}
    monkeypatch.setattr(plugins, "registry", lambda: [orca.PLUGIN])

    def no_orca(cmd, **kw):
        raise AssertionError(f"orca must not be consulted for worktree mechanics: {cmd}")

    monkeypatch.setattr(orca.run, "run", no_orca)

    _entry, target, branch = worktree.ensure(cfg, "mr", bead="native-1")

    assert target.exists()
    assert worktree._branch_exists(repo, branch)
    assert (target / "native.marker").exists()


def test_do_add_refuses_a_non_native_worktree_manager(tmp_path, monkeypatch, capsys):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    cfg["worktrees"] = {"manager": "herdr"}
    target = worktree.wt_dir(entry, "refused-1")
    branch = "wt/bead/issue/refused-1"

    with pytest.raises(typer.Exit) as exc:
        worktree._do_add(cfg, entry, repo, branch, target, new_branch=True)

    assert exc.value.exit_code == 1
    err = capsys.readouterr().err
    assert "worktrees.manager = 'herdr' is not supported" in err
    assert "native" in err
    assert not target.exists()
    assert not worktree._branch_exists(repo, branch)


def test_failed_native_create_exits_with_git_code_and_skips_created_observers(
    tmp_path, monkeypatch
):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/dup-1"
    _git("branch", branch, cwd=repo)  # `worktree add -b` onto an existing branch fails
    target = worktree.wt_dir(entry, "dup-1")
    calls = []
    monkeypatch.setattr(
        plugins,
        "registry",
        lambda: [
            _fake_plugin(
                "observer",
                wt_creating=lambda cfg, entry, **kw: calls.append("before"),
                wt_created=lambda cfg, entry, **kw: calls.append("after"),
            )
        ],
    )

    with pytest.raises(typer.Exit) as exc:
        worktree._do_add(cfg, entry, repo, branch, target, new_branch=True)

    assert exc.value.exit_code != 0
    assert calls == ["before"]


# ---- remove(): the selected manager only; the branch is durable ------------------------------


def _add_real_worktree(repo, entry, leaf, branch):
    target = worktree.wt_dir(entry, leaf)
    target.parent.mkdir(parents=True, exist_ok=True)
    _git("worktree", "add", "-b", branch, str(target), cwd=repo)
    return target


def _store_answers(monkeypatch, *bead_ids, status="closed"):
    """Make this hive's bead store answer for ``bead_ids`` at the `BeadStateLookup` port, so
    `remove`'s UNKNOWN preflight (bh-167s0) is not silently the thing under test in the
    delegation tests below.

    These fixtures stand up a real git repo and NO bead store, which after bh-167s0 is a
    legitimate UNKNOWN — `rm` refuses rather than removing a worktree whose contents bh cannot
    describe. That refusal has its own tests further down; here it would only mask the
    removal wiring these tests exist to pin.
    """
    record = {"status": status, "close_reason": "merged"}
    issues = {"seed": record, **{bead_id: record for bead_id in bead_ids}}
    return _use_store(monkeypatch, InMemoryBeadStateLookup(issues))


def _unreadable_store(monkeypatch) -> InMemoryBeadStateLookup:
    return _use_store(monkeypatch, InMemoryBeadStateLookup(readable=False))


def test_remove_runs_the_native_manager_and_keeps_the_branch(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/rm-1"
    target = _add_real_worktree(repo, entry, "rm-1", branch)
    monkeypatch.setattr(config, "load", lambda: cfg)
    _store_answers(monkeypatch, "rm-1")
    removes = []
    real_run_git = worktree._run_git

    def spy(args, **kw):
        if "worktree" in args and "remove" in args:
            removes.append(args)
        return real_run_git(args, **kw)

    monkeypatch.setattr(worktree, "_run_git", spy)

    worktree.remove("mr", "rm-1")

    assert not target.exists()
    config_flag = ["-c", "status.showUntrackedFiles=normal"]
    assert removes == [["git", "-C", str(repo), *config_flag, "worktree", "remove", str(target)]]
    assert worktree._branch_exists(repo, branch)  # a manager's remove never deletes the branch


def test_remove_json_reports_op_hive_path_removed(tmp_path, monkeypatch, capsys):
    """`remove(..., as_json=True)` (bh-73rz.4): the machine-readable completion an external
    orchestrator's preview→create→…→remove flow parses, mirroring `add --json`'s shape."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/rm-json"
    target = _add_real_worktree(repo, entry, "rm-json", branch)
    monkeypatch.setattr(config, "load", lambda: cfg)
    _store_answers(monkeypatch, "rm-json")

    worktree.remove("mr", "rm-json", as_json=True)

    printed = json.loads(capsys.readouterr().out)
    assert printed == {
        "op": "rm",
        "hive": "github/myorg/myrepo",
        "path": str(target),
        "removed": True,
    }
    assert not target.exists()


# ---- prune(): native removal of SAFE rows, then the merged branch is deleted ------------------


def _active_status_for_hive(hive: str) -> wt_status.WtStatus:
    return wt_status.WtStatus(
        hive=hive,
        leaf=f"{hive}-seat",
        branch=f"wt/bead/issue/{hive}-seat",
        path=f"/wts/{hive}-seat",
        bead_id=f"{hive}-seat",
        classification=wt_status.WtClassification.ACTIVE,
        merged=False,
        dirty=False,
        safe=False,
    )


def test_prune_classifies_hives_concurrently(monkeypatch):
    """A slow hive must not hold up starting classification of its peers."""
    first_started = threading.Event()
    second_started = threading.Event()
    entries = {
        "first": {"prefix": "first"},
        "second": {"prefix": "second"},
    }

    def classify(entry, rows, cfg):
        started, peer = (
            (first_started, second_started)
            if entry["prefix"] == "first"
            else (second_started, first_started)
        )
        started.set()
        assert peer.wait(1), "classification was serialized"
        return [_active_status_for_hive(entry["prefix"])]

    monkeypatch.setattr(worktree, "_classify_entry", classify)
    rows = [
        ("first", "/wts/first-seat", "wt/bead/issue/first-seat"),
        ("second", "/wts/second-seat", "wt/bead/issue/second-seat"),
    ]

    safe, skipped = worktree._prune_classify({}, entries, rows)

    assert safe == []
    assert [status.hive for status in skipped] == ["first", "second"]


def test_prune_lists_precious_base_safe_row_in_skipped_set(monkeypatch, capsys):
    """The existing safe-only prune partition automatically withholds precious content."""
    item = worktree.precious.PreciousFile(".env", 8, "precious", ".env")
    status = wt_status.WtStatus(
        hive="mr",
        leaf="seat",
        branch="wt/bead/issue/seat",
        path="/wts/seat",
        bead_id="seat",
        classification=wt_status.WtClassification.SAFE,
        merged=True,
        dirty=False,
        safe=False,
        precious=(item,),
    )
    monkeypatch.setattr(worktree, "_classify_entry", lambda _entry, _rows, _cfg: [status])

    safe, skipped = worktree._prune_classify(
        {}, {"mr": {"prefix": "mr"}}, [("mr", "/wts/seat", "wt/bead/issue/seat")]
    )

    assert safe == []
    assert skipped == [status]
    worktree._prune_report_skipped(skipped)
    rendered = capsys.readouterr().out
    assert "HELD (base: safe; precious: .env (8 bytes))" in rendered


def test_status_rows_classifies_concurrently_but_returns_managed_order(monkeypatch):
    first_started = threading.Event()
    second_started = threading.Event()
    entries = [{"prefix": "first"}, {"prefix": "second"}]
    rows_by_prefix = {
        "first": [("first", "/wts/first-seat", "wt/bead/issue/first-seat")],
        "second": [("second", "/wts/second-seat", "wt/bead/issue/second-seat")],
    }

    def classify(entry, rows, cfg):
        started, peer = (
            (first_started, second_started)
            if entry["prefix"] == "first"
            else (second_started, first_started)
        )
        started.set()
        assert peer.wait(1), "classification was serialized"
        return [_active_status_for_hive(entry["prefix"])]

    monkeypatch.setattr(config, "load", lambda: {})
    monkeypatch.setattr(worktree, "managed", lambda cfg: [])
    monkeypatch.setattr(
        worktree, "_status_scope", lambda cfg, hive, rows: (entries, rows_by_prefix)
    )
    monkeypatch.setattr(worktree, "_classify_entry", classify)

    statuses = worktree.status_rows()

    assert [status.hive for status in statuses] == ["first", "second"]


def test_multi_hive_status_streams_sections_in_completion_order(monkeypatch, capsys):
    entries = [{"prefix": "slow"}, {"prefix": "fast"}]
    rows_by_prefix = {
        "slow": [("slow", "/wts/slow-seat", "wt/bead/issue/slow-seat")],
        "fast": [("fast", "/wts/fast-seat", "wt/bead/issue/fast-seat")],
    }
    statuses = {
        "slow": [_active_status_for_hive("slow")],
        "fast": [_active_status_for_hive("fast")],
    }

    def classify_entries(cfg, got_entries, got_rows, on_complete=None):
        assert got_entries == entries
        assert got_rows == rows_by_prefix
        assert on_complete is not None
        on_complete("fast", statuses["fast"])
        on_complete("slow", statuses["slow"])
        return statuses

    monkeypatch.setattr(config, "load", lambda: {})
    monkeypatch.setattr(worktree, "managed", lambda cfg: [])
    monkeypatch.setattr(
        worktree, "_status_scope", lambda cfg, hive, rows: (entries, rows_by_prefix)
    )
    monkeypatch.setattr(worktree, "_classify_entries", classify_entries)
    monkeypatch.setattr(worktree, "unregistered_worktrees", lambda cfg: [])

    worktree.status_cmd()

    out = capsys.readouterr().out
    assert out.index("└─ fast") < out.index("└─ slow")


def test_multi_hive_status_json_keeps_managed_order(monkeypatch, capsys):
    entries = [{"prefix": "first"}, {"prefix": "second"}]
    rows_by_prefix = {
        "first": [("first", "/wts/first-seat", "wt/bead/issue/first-seat")],
        "second": [("second", "/wts/second-seat", "wt/bead/issue/second-seat")],
    }
    statuses = {
        "second": [_active_status_for_hive("second")],
        "first": [_active_status_for_hive("first")],
    }

    def classify_entries(cfg, got_entries, got_rows, on_complete=None):
        assert on_complete is None
        return statuses

    monkeypatch.setattr(config, "load", lambda: {})
    monkeypatch.setattr(worktree, "managed", lambda cfg: [])
    monkeypatch.setattr(
        worktree, "_status_scope", lambda cfg, hive, rows: (entries, rows_by_prefix)
    )
    monkeypatch.setattr(worktree, "_classify_entries", classify_entries)

    worktree.status_cmd(as_json=True)

    payload = json.loads(capsys.readouterr().out)
    assert [row["hive"] for row in payload] == ["first", "second"]


def _prune_hive(tmp_path, monkeypatch):
    """Real hive + one real worktree pre-classified SAFE (bypasses bd via a faked classifier —
    prune's own classification logic is covered elsewhere; this seam only cares what happens
    once a row is SAFE)."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/safe-1"
    target = _add_real_worktree(repo, entry, "safe-1", branch)
    monkeypatch.setattr(config, "load", lambda: cfg)

    st = wt_status.WtStatus(
        hive="mr",
        leaf="safe-1",
        branch=branch,
        path=str(target),
        bead_id="safe-1",
        classification=wt_status.WtClassification.SAFE,
        merged=True,
        dirty=False,
        safe=True,
        tip=worktree._ref_sha(repo, branch),
    )
    monkeypatch.setattr(worktree, "managed", lambda cfg: [("mr", str(target), branch)])
    monkeypatch.setattr(worktree, "_classify_entry", lambda entry, rows, cfg: [st])
    return entry, repo, target, branch


@pytest.mark.parametrize("change", ["commit", "edit"])
def test_prune_keeps_a_worktree_that_changed_since_it_was_checked(
    tmp_path, monkeypatch, capsys, change
):
    _entry, repo, target, branch = _prune_hive(tmp_path, monkeypatch)
    (target / "late.txt").write_text("late")
    if change == "commit":
        _git("add", "late.txt", cwd=target)
        _git("commit", "-qm", "feat: late", cwd=target)

    worktree.prune(hive="mr")

    assert (target / "late.txt").exists() and worktree._branch_exists(repo, branch)
    assert f"kept {target}" in capsys.readouterr().out


def test_prune_keeps_a_branch_that_another_worktree_has_checked_out(tmp_path, monkeypatch, capsys):
    _entry, repo, target, branch = _prune_hive(tmp_path, monkeypatch)
    other = tmp_path / "other"
    _git("worktree", "add", "--force", str(other), branch, cwd=repo)

    worktree.prune(hive="mr")

    assert not target.exists()
    assert worktree._branch_exists(repo, branch) and worktree.is_clean(other)
    assert f"kept branch {branch}" in capsys.readouterr().out


def test_prune_keeps_a_branch_that_moves_during_the_removal(tmp_path, monkeypatch):
    _entry, repo, target, branch = _prune_hive(tmp_path, monkeypatch)
    classified = worktree._ref_sha(repo, branch)
    remove = worktree._remove_worktree

    def move_then_remove(*args, **kwargs):
        _git("commit", "--allow-empty", "-qm", "feat: late", cwd=target)
        return remove(*args, **kwargs)

    monkeypatch.setattr(worktree, "_remove_worktree", move_then_remove)

    worktree.prune(hive="mr")

    assert not target.exists() and worktree._ref_sha(repo, branch) not in ("", classified)


def test_prune_native_deletes_merged_branch_after_removal(tmp_path, monkeypatch):
    """Design delta: native prune ALSO deletes the merged branch of a SAFE tree (git branch -D)
    once the worktree is gone — the one deliberate native-behavior change (native/delegated
    parity; a delegated remove owns its own branch cleanup)."""
    entry, repo, target, branch = _prune_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(plugins, "registry", lambda: [])  # no plugin → native path

    worktree.prune(hive="mr")

    assert not target.exists()
    assert worktree._branch_exists(repo, branch) is False


def test_prune_removes_clean_merged_worktree_with_bd_backup_artifacts(
    tmp_path, monkeypatch, capsys
):
    """An ignored bd backup store is neither dirty nor precious, so it cannot hold a SAFE seat."""
    from beadhive import metadata

    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    ignore = repo / ".beads" / ".gitignore"
    ignore.parent.mkdir()
    ignore.write_text("backup/\nbackup.*/\n")
    _git("add", ".beads/.gitignore", cwd=repo)
    _git("commit", "-qm", "test: ignore bd backup store", cwd=repo)

    branch = "wt/bead/issue/backup-only"
    target = _add_real_worktree(repo, entry, "backup-only", branch)
    for backup_name in ("backup", "backup.20260927T120000Z"):
        backup_file = target / ".beads" / backup_name / "store" / "table.darc"
        backup_file.parent.mkdir(parents=True)
        backup_file.write_bytes(b"x" * (2 * 1024 * 1024))

    row = ("mr", str(target), branch)
    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(worktree.registry, "resolve_hive", lambda _cfg, _hive: entry)
    monkeypatch.setattr(
        worktree,
        "_prune_load_entries",
        lambda _cfg: ({"mr": repo}, {"mr": "github/myorg/myrepo"}, {"mr": entry}),
    )
    monkeypatch.setattr(worktree, "_prune_sweep_orphans", lambda _entries, _want: 0)
    monkeypatch.setattr(worktree, "managed", lambda _cfg: [row])
    monkeypatch.setattr(worktree.registry, "hive_key", lambda _entry: "github/myorg/myrepo")
    monkeypatch.setattr(metadata, "read_fleet", lambda _cfg, _keys, ttl: {})
    monkeypatch.setattr(worktree.config, "integration_branch", lambda _cfg, _entry: "main")
    _store_answers(monkeypatch, "backup-only")
    monkeypatch.setattr(
        worktree,
        "bead_and_parent",
        lambda _entry, _path, _integration, _branch: ("backup-only", "main"),
    )
    monkeypatch.setattr(worktree, "is_merged", lambda _entry, _branch, _base: True)
    monkeypatch.setattr(plugins, "registry", lambda: [])

    [status] = worktree._classify_entry(entry, [row], cfg)
    assert status.classification is wt_status.WtClassification.SAFE
    assert status.dirty is False
    assert status.precious == ()
    assert status.safe is True

    worktree.prune(hive="mr")

    assert not target.exists()
    assert "✓ pruned 1 SAFE worktree(s)" in capsys.readouterr().out


def test_prune_reaps_stale_admin_entries_even_when_no_row_is_safe(tmp_path, monkeypatch):
    """bh-exe8: a hive where every classified row is NOT SAFE must still get `git worktree
    prune` run against its main clone. Before the fix, `_prune_remove_all`'s trailing prune
    call only ran for hives with at least one SAFE row this run — a hive stuck with stale
    `.git/worktrees/<leaf>` admin entries (e.g. left over from an earlier partial-failure
    removal) whose rows all classify NOT SAFE would never get reaped, so the same git fatals
    would recur on every future run."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/unmerged-1"
    target = _add_real_worktree(repo, entry, "unmerged-1", branch)
    monkeypatch.setattr(config, "load", lambda: cfg)

    st = wt_status.WtStatus(
        hive="mr",
        leaf="unmerged-1",
        branch=branch,
        path=str(target),
        bead_id="unmerged-1",
        classification=wt_status.WtClassification.UNMERGED,
        merged=False,
        dirty=False,
        safe=False,
    )
    monkeypatch.setattr(worktree, "managed", lambda cfg: [("mr", str(target), branch)])
    monkeypatch.setattr(worktree, "_classify_entry", lambda entry, rows, cfg: [st])

    prune_calls = []
    real_run_git = worktree._run_git

    def spy(args, **kw):
        if "worktree" in args and "prune" in args:
            prune_calls.append(args)
        return real_run_git(args, **kw)

    monkeypatch.setattr(worktree, "_run_git", spy)

    worktree.prune(hive="mr")

    # The worktree is untouched (not SAFE, never removed) but the hive's main clone still got
    # `git worktree prune` run against it, self-healing any dangling admin entries.
    assert target.exists()
    assert any(str(repo) in args for args in prune_calls)


# ---- index.lock retry seam (bh-i6o7) ----------------------------------------


def _locked_then_ok():
    """A fake run_fn: first call fails with an index.lock error, the next succeeds."""
    calls: list = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if len(calls) == 1:
            return SimpleNamespace(
                returncode=128, stderr="fatal: Unable to create '.git/index.lock': File exists.\n"
            )
        return SimpleNamespace(returncode=0, stderr="")

    return fake_run, calls


def test_retry_on_index_lock_retries_then_succeeds():
    from beadhive.run import retry_on_index_lock

    fake_run, calls = _locked_then_ok()
    res = retry_on_index_lock(fake_run, ["git", "reset", "--hard", "HEAD"], sleep=0)
    assert res.returncode == 0
    assert len(calls) == 2  # first attempt lost the index.lock race, the retry won


def test_retry_on_index_lock_gives_up_after_retries():
    from beadhive.run import retry_on_index_lock

    calls: list = []

    def always_locked(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=128, stderr="cannot lock ref: .git/index.lock exists")

    res = retry_on_index_lock(always_locked, ["git", "branch", "-d", "x"], retries=3, sleep=0)
    assert res.returncode == 128
    assert len(calls) == 3  # exhausts the retry budget, then returns the last failure


def test_retry_on_index_lock_does_not_retry_other_errors():
    from beadhive.run import retry_on_index_lock

    calls: list = []

    def other_error(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stderr="fatal: not a git repository")

    res = retry_on_index_lock(other_error, ["git", "status"], retries=5, sleep=0)
    assert res.returncode == 1
    assert len(calls) == 1  # a non-lock failure is returned immediately, never retried


def test_run_git_wires_the_index_lock_retry(monkeypatch):
    # The worktree seam every mutation funnels through retries a locked op transparently.
    fake_run, calls = _locked_then_ok()
    monkeypatch.setattr(worktree, "run", fake_run)
    monkeypatch.setattr("time.sleep", lambda *a, **k: None)

    res = worktree._run_git(["git", "-C", "/x", "reset", "--hard", "HEAD"])

    assert res.returncode == 0
    assert len(calls) == 2


# ---- push_branch pull-only rail (bh-uxam.1) ---------------------------------
#
# External hives fork-and-PR: `origin` (our fork) is the only remote we ever own write access
# to. `upstream` (the repo we forked from) is a read rail — any push path that resolves to it
# must refuse outright, never shell out to `git push`.


def test_push_branch_refuses_upstream_remote_without_shelling_out(monkeypatch):
    entry = {"provider": "github", "org": "acme", "repo": "widget"}

    def _boom(*a, **k):  # noqa: ARG001
        raise AssertionError("must refuse before ever invoking git")

    monkeypatch.setattr(worktree, "_run_git", _boom)

    rc = worktree.push_branch(entry, "wt/bead/issue/x-1", remote="upstream")

    assert rc != 0


def test_push_branch_still_pushes_to_origin(monkeypatch):
    entry = {"provider": "github", "org": "acme", "repo": "widget"}
    calls = []

    def _fake_run_git(args, **kw):  # noqa: ARG001
        calls.append(args)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(worktree, "_run_git", _fake_run_git)
    monkeypatch.setattr(worktree.registry, "hive_dir", lambda e: Path("/x"))

    rc = worktree.push_branch(entry, "wt/bead/issue/x-1", remote="origin")

    assert rc == 0
    assert calls and calls[0][:2] == ["git", "-C"]
    assert "origin" in calls[0]


# ---- pr_base_ref: branch-base selection for external hives (bh-uxam.2) ------
#
# A contribution's diff has to be exactly what upstream would see — so a NEW bead branch on a
# `kind=external` hive forks off a freshly-fetched `upstream/<default>`, never local main (which
# may be stale, or diverged from whatever the fork happens to hold).


def test_pr_base_ref_non_external_hive_returns_local_branch_name_unfetched(monkeypatch):
    def _boom(*a, **k):  # noqa: ARG001
        raise AssertionError("a non-external hive must never fetch upstream")

    monkeypatch.setattr(worktree, "_run_git", _boom)

    assert worktree.pr_base_ref({}, {"kind": "personal"}) == "main"


def test_pr_base_ref_external_hive_fetches_and_prefixes_upstream(monkeypatch):
    calls = []

    def _fake_run_git(args, **kw):  # noqa: ARG001
        calls.append(args)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(worktree, "_run_git", _fake_run_git)
    monkeypatch.setattr(worktree.registry, "hive_dir", lambda e: Path("/x"))

    ref = worktree.pr_base_ref({}, {"kind": "external"})

    assert ref == "upstream/main"
    assert calls == [["git", "-C", "/x", "fetch", "upstream", "main"]]


def test_pr_base_ref_falls_back_to_local_on_fetch_failure(monkeypatch, capsys):
    monkeypatch.setattr(
        worktree,
        "_run_git",
        lambda *a, **k: SimpleNamespace(returncode=1),  # noqa: ARG005
    )
    monkeypatch.setattr(worktree.registry, "hive_dir", lambda e: Path("/x"))

    ref = worktree.pr_base_ref({}, {"kind": "external"})

    assert ref == "main"  # degraded but working, not a hard failure
    assert "fetch upstream failed" in capsys.readouterr().err


def test_pr_base_ref_honors_configured_pr_base_branch_name(monkeypatch):
    calls = []
    monkeypatch.setattr(
        worktree,
        "_run_git",
        lambda args, **kw: calls.append(args) or SimpleNamespace(returncode=0),  # noqa: ARG005
    )
    monkeypatch.setattr(worktree.registry, "hive_dir", lambda e: Path("/x"))
    cfg = {"work": {"integration_branch": "develop"}}

    ref = worktree.pr_base_ref(cfg, {"kind": "external"})

    assert ref == "upstream/develop"
    assert calls == [["git", "-C", "/x", "fetch", "upstream", "develop"]]


def _external_ensure_hive(tmp_path, monkeypatch):
    """A `kind=external` hive: local main plus a distinct `upstream` remote one commit ahead —
    the fork-and-PR shape (origin is the fork we push to, upstream the repo we forked from)."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    entry["kind"] = "external"

    upstream_src = tmp_path / "upstream-src"
    _git("clone", "-q", str(repo), str(upstream_src), cwd=tmp_path)
    _git("config", "user.email", "t@example.com", cwd=upstream_src)
    _git("config", "user.name", "t", cwd=upstream_src)
    (upstream_src / "upstream-only.txt").write_text("fresh upstream work")
    _git("add", "upstream-only.txt", cwd=upstream_src)
    _git("commit", "-qm", "upstream-only commit", cwd=upstream_src)
    _git("remote", "add", "upstream", str(upstream_src), cwd=repo)

    # Local main is deliberately left BEHIND upstream — the base must come from upstream, not
    # whatever main happens to hold locally.
    return cfg, entry, repo


def test_ensure_external_hive_new_bead_forks_off_fetched_upstream_not_local_main(
    tmp_path, monkeypatch
):
    cfg, entry, repo = _external_ensure_hive(tmp_path, monkeypatch)

    _, target, br = worktree.ensure(cfg, "mr", "ag-epic.3")

    assert br == "wt/bead/issue/ag-epic.3"
    assert (target / "upstream-only.txt").exists(), "worktree must be based on fetched upstream"
    # the fetch actually ran and left a local remote-tracking ref behind
    ref = worktree._run_git(
        ["git", "-C", str(repo), "rev-parse", "--verify", "upstream/main"], check=False
    )
    assert ref.returncode == 0


# ---- an UNREADABLE bead store is not a hive full of live work (bh-167s0) --------------------
#
# `worktree status` is the PRE-FLIGHT for destructive operations, and its own help promises it
# "repopulates fresh metadata before classifying — the pre-flight never uses stale data". It
# defended against stale metadata and then silently accepted a bead store it could not read:
# 16 worktrees reported ACTIVE to an operator asking whether the clone could be archived, on a
# hive nobody had touched in six weeks.


def _unknown_status(hive="mr", leaf="u-1", path="/wts/u-1", **kw):
    return wt_status.WtStatus(
        hive=hive,
        leaf=leaf,
        branch=f"wt/bead/issue/{leaf}",
        path=path,
        bead_id=leaf,
        classification=wt_status.WtClassification.UNKNOWN,
        merged=False,
        dirty=False,
        safe=False,
        unknown_reason="the bead store answered with ZERO issues",
        **kw,
    )


def test_a_readable_store_missing_ONE_bead_reports_the_retired_prefix_case(tmp_path, monkeypatch):
    """The second, unrelated cause that reached the same silent fallback: a prefix rename left
    21 of 28 branches naming `ag-rt-*` ids while the store held only `ag-run-*`. The beads
    existed and were CLOSED; the rows read ACTIVE."""

    store = _use_store(monkeypatch, InMemoryBeadStateLookup({"ag-run-4gk.1": {"status": "closed"}}))
    entry = {"provider": "github", "org": "o", "repo": "r", "prefix": "r"}
    monkeypatch.setattr(registry, "hive_dir", lambda e: tmp_path)
    _, _, unknown_reasons, store_reason = worktree._bead_statuses_for_entry(
        entry, [("r", "/wts/x", "wt/bead/issue/ag-rt-4gk.1")]
    )
    assert store_reason == ""  # the STORE is fine
    assert "no longer exists" in unknown_reasons["ag-rt-4gk.1"]
    # The id comes from the real dotted branch ref, not the sanitized directory leaf.
    assert [bead_id for bead_id, _main in store.shows] == ["ag-rt-4gk.1"]
    assert store.probes == [tmp_path]


def test_status_says_plainly_that_the_hive_cannot_back_a_removal_decision(capsys):
    """AC3. The operator's question is 'can I archive this?'; the answer has to be 'I cannot
    tell you', in words, not a table of plausible rows."""
    worktree._warn_untrustworthy([_unknown_status()])
    err = capsys.readouterr().err
    assert "NOT a basis for a removal decision" in err
    assert "ZERO issues" in err
    assert "prune` will refuse" in err


def test_status_is_silent_when_every_row_resolved(capsys):
    st = wt_status.WtStatus(
        hive="mr",
        leaf="ok",
        branch="wt/bead/issue/ok",
        path="/wts/ok",
        bead_id="ok",
        classification=wt_status.WtClassification.ACTIVE,
        merged=False,
        dirty=False,
        safe=False,
    )
    worktree._warn_untrustworthy([st])
    assert capsys.readouterr().err == ""


def test_an_unknown_row_is_marked_in_the_rendered_tree(capsys):
    """AC1's second half: 'visually distinct in the rendered tree'. A row an operator must not
    act on cannot look like the twenty-nine around it."""
    worktree._render_status([_unknown_status()])
    out = capsys.readouterr().out
    assert "? u-1" in out
    assert "UNKNOWN" in out


def test_retained_row_renders_reason_and_citing_bead_inline(capsys):
    st = wt_status.WtStatus(
        hive="mr",
        leaf="old",
        branch="wt/bead/issue/old",
        path="/wts/old",
        bead_id="old",
        classification=wt_status.WtClassification.RETAINED,
        merged=False,
        dirty=False,
        safe=False,
        disposition_reason="pivot",
        citing_bead="port",
    )

    worktree._render_status([st])

    out = capsys.readouterr().out
    assert "RETAINED" in out
    assert "reason=pivot" in out
    assert "citing=port" in out


def test_held_legacy_root_row_renders_size_and_location(capsys):
    item = worktree.precious.PreciousFile(".env", 8, "precious", ".env")
    st = wt_status.WtStatus(
        hive="mr",
        leaf="old-root",
        branch="wt/bead/issue/old-root",
        path="/old/wts/old-root",
        bead_id="old-root",
        classification=wt_status.WtClassification.HELD,
        merged=True,
        dirty=False,
        safe=False,
        underlying=wt_status.WtClassification.SAFE,
        precious=(item,),
        legacy_root=True,
    )

    worktree._render_status([st])

    out = capsys.readouterr().out
    assert "HELD" in out
    assert ".env(8B)" in out
    assert "legacy-root" in out


def test_a_dirty_row_renders_what_it_is_masking(capsys):
    st = _unknown_status(leaf="d-1")
    st = wt_status.WtStatus(
        **{
            **st.__dict__,
            "classification": wt_status.WtClassification.DIRTY,
            "dirty": True,
            "underlying": wt_status.WtClassification.UNKNOWN,
        }
    )
    worktree._render_status([st])
    assert "(under: UNKNOWN)" in capsys.readouterr().out


def test_prune_exits_non_zero_when_a_hive_was_withheld(tmp_path, monkeypatch):
    """An unattended caller reads the exit code. A run that silently skipped a whole hive must
    not report the same success as a complete one."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/u-1"
    target = _add_real_worktree(repo, entry, "u-1", branch)
    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(worktree, "managed", lambda cfg: [("mr", str(target), branch)])
    monkeypatch.setattr(
        worktree,
        "_classify_entry",
        lambda entry, rows, cfg: [_unknown_status(path=str(target))],
    )

    with pytest.raises(typer.Exit) as exc:
        worktree.prune(hive="mr")
    assert exc.value.exit_code == 1
    assert target.exists(), "an unresolvable row must never be reclaimed"


def test_rm_refuses_a_worktree_whose_bead_could_not_be_resolved(tmp_path, monkeypatch, capsys):
    """AC4's other half. `rm` is a decision made against `status`'s answer, and on the hive that
    produced this bead that answer was a lie."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/rm-unknown"
    target = _add_real_worktree(repo, entry, "rm-unknown", branch)
    monkeypatch.setattr(config, "load", lambda: cfg)
    _unreadable_store(monkeypatch)

    with pytest.raises(typer.Exit) as exc:
        worktree.remove("mr", "rm-unknown")
    assert exc.value.exit_code == 1
    assert target.exists()
    err = capsys.readouterr().err
    assert "could NOT BE RESOLVED" in err
    assert "--force" in err  # the escape is named, not a secret


def test_rm_force_still_removes_an_unknown_worktree(tmp_path, monkeypatch):
    """A preflight that cannot be overridden is a preflight people route around."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/rm-forced"
    target = _add_real_worktree(repo, entry, "rm-forced", branch)
    monkeypatch.setattr(config, "load", lambda: cfg)
    _unreadable_store(monkeypatch)

    worktree.remove("mr", "rm-forced", force=True)
    assert not target.exists()


def test_an_rm_preflight_that_fails_keeps_the_worktree_until_forced(tmp_path, monkeypatch, capsys):
    """What cannot be told is kept, with the same ``--force`` escape (bh-9yrn.4)."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    branch = "wt/bead/issue/rm-boom"
    target = _add_real_worktree(repo, entry, "rm-boom", branch)
    monkeypatch.setattr(config, "load", lambda: cfg)

    def boom(*a, **kw):
        raise RuntimeError("classifier exploded")

    monkeypatch.setattr(worktree, "_classify_entry", boom)
    with pytest.raises(typer.Exit):
        worktree.remove("mr", "rm-boom")
    assert target.exists() and "could not be checked (RuntimeError)" in capsys.readouterr().err

    worktree.remove("mr", "rm-boom", force=True)
    assert not target.exists()


# ---- presentation bindings: release before remove, status gaps, rebind (bh-cb4jo.2) ----------


def _binding_hive(tmp_path, monkeypatch):
    """A real hive whose config every `worktree` verb below loads."""
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "load", lambda: cfg)
    return entry, repo


def _fake_herdr(monkeypatch, order: list[str]) -> FakeHerdrCli:
    """Route every composed Herdr binding to one stateful fake CLI, logging call order."""
    herdr = FakeHerdrCli()

    def binding(session, *, label=""):
        def run(*args):
            order.append(f"herdr {session} " + " ".join(args[:2]))
            return herdr(*args)

        return HerdrWorkspaceBinding(run, label=label)

    monkeypatch.setattr(worktree_binding_reconcile, "herdr_binding", binding)
    return herdr


def _spy_removes(monkeypatch, order: list[str]) -> None:
    real_run_git = worktree._run_git

    def spy(args, **kw):
        if "worktree" in args and "remove" in args:
            order.append("git worktree remove")
        return real_run_git(args, **kw)

    monkeypatch.setattr(worktree, "_run_git", spy)


def _bind(herdr: FakeHerdrCli, repo: Path, target: Path, session="default") -> str:
    opened = HerdrWorkspaceBinding(herdr, label="bh:github/myorg/myrepo").open(target, source=repo)
    worktree_bindings.STORE.record(target, "herdr", session, opened.workspace_id)
    return opened.workspace_id


def test_rm_releases_the_herdr_binding_before_the_native_remove(tmp_path, monkeypatch):
    """E30: `bh worktree rm` closes the bound workspace, THEN git removes the worktree."""
    entry, repo = _binding_hive(tmp_path, monkeypatch)
    target = _add_real_worktree(repo, entry, "rm-b", "wt/bead/issue/rm-b")
    _store_answers(monkeypatch, "rm-b")
    order: list[str] = []
    herdr = _fake_herdr(monkeypatch, order)
    workspace = _bind(herdr, repo, target)
    _spy_removes(monkeypatch, order)

    worktree.remove("mr", "rm-b")

    assert not target.exists()
    assert order == [
        "herdr default workspace list",
        "herdr default workspace close",
        "git worktree remove",
    ]
    assert workspace not in herdr.workspaces
    assert worktree._branch_exists(repo, "wt/bead/issue/rm-b")


def test_rm_of_an_unbound_worktree_never_calls_herdr(tmp_path, monkeypatch):
    entry, repo = _binding_hive(tmp_path, monkeypatch)
    target = _add_real_worktree(repo, entry, "rm-u", "wt/bead/issue/rm-u")
    _store_answers(monkeypatch, "rm-u")
    order: list[str] = []
    herdr = _fake_herdr(monkeypatch, order)

    worktree.remove("mr", "rm-u")

    assert not target.exists()
    assert herdr.calls == [] and order == []


def test_prune_releases_the_herdr_binding_before_the_native_remove(tmp_path, monkeypatch):
    _entry, repo, target, _branch = _prune_hive(tmp_path, monkeypatch)
    monkeypatch.setattr(plugins, "registry", lambda: [])
    order: list[str] = []
    herdr = _fake_herdr(monkeypatch, order)
    _bind(herdr, repo, target, session="ops")
    _spy_removes(monkeypatch, order)

    worktree.prune(hive="mr")

    assert not target.exists()
    assert order[:3] == [
        "herdr ops workspace list",
        "herdr ops workspace close",
        "git worktree remove",
    ]
    assert herdr.workspaces == {}


def test_a_herdr_outage_at_teardown_still_removes_and_names_the_repair(
    tmp_path, monkeypatch, capsys
):
    """Herdr down never blocks native mechanics; the unreleased workspace is reported and later
    repaired by `workspace close` via `bh worktree rebind` (E31), never a forced remove."""
    entry, repo = _binding_hive(tmp_path, monkeypatch)
    target = _add_real_worktree(repo, entry, "rm-d", "wt/bead/issue/rm-d")
    _store_answers(monkeypatch, "rm-d")
    order: list[str] = []
    herdr = _fake_herdr(monkeypatch, order)
    workspace = _bind(herdr, repo, target)
    herdr.down()

    worktree.remove("mr", "rm-d")

    assert not target.exists()
    err = capsys.readouterr().err
    assert "binding gap" in err and "worktree rebind" in err

    herdr.up()
    worktree.rebind(hive="mr")

    assert workspace not in herdr.workspaces  # the "(deleted)" orphan was closed
    assert ("workspace", "close", workspace) in herdr.calls


def test_status_reports_binding_gaps_in_json_and_human_views(tmp_path, monkeypatch, capsys):
    """Present-but-unbound (intent recorded, never bound), bound-but-missing (the workspace is
    gone), and a healthy binding — each reported, never folded into classification."""
    entry, repo = _binding_hive(tmp_path, monkeypatch)
    _store_answers(monkeypatch, "st-bound", "st-unbound", "st-missing", "st-plain", status="open")
    order: list[str] = []
    herdr = _fake_herdr(monkeypatch, order)
    bound = _add_real_worktree(repo, entry, "st-bound", "wt/bead/issue/st-bound")
    unbound = _add_real_worktree(repo, entry, "st-unbound", "wt/bead/issue/st-unbound")
    missing = _add_real_worktree(repo, entry, "st-missing", "wt/bead/issue/st-missing")
    plain = _add_real_worktree(repo, entry, "st-plain", "wt/bead/issue/st-plain")
    _bind(herdr, repo, bound)
    worktree_bindings.STORE.record_intent(unbound, "herdr", "default")  # crash before bind
    herdr.workspaces.pop(_bind(herdr, repo, missing))  # the workspace vanished

    worktree.status_cmd(hive="mr", as_json=True)
    captured = capsys.readouterr()
    rows = {row["leaf"]: row for row in json.loads(captured.out)}

    assert rows["st-bound"]["bindings"]["herdr"]["state"] == "bound"
    assert rows["st-bound"]["binding_gaps"] == []
    assert rows["st-unbound"]["binding_gaps"] == ["herdr:unbound"]
    assert rows["st-missing"]["binding_gaps"] == ["herdr:missing"]
    assert rows["st-plain"]["bindings"] == {} and rows["st-plain"]["binding_gaps"] == []
    # Binding state never feeds classification: identical beads classify identically.
    assert len({row["classification"] for row in rows.values()}) == 1
    assert "2 worktree(s) have a presentation-binding gap" in captured.err
    assert not any(str(plain) in call for call in order)

    worktree.status_cmd(hive="mr")
    human = capsys.readouterr().out
    assert "st-unbound" in human and "binding-gap=herdr:unbound" in human


def test_rebind_repairs_a_present_but_unbound_worktree_idempotently(tmp_path, monkeypatch, capsys):
    """E34: a crash between create and bind leaves an intent; one `open --path` re-binds it, and
    running the repair again returns the same reference (no second workspace)."""
    entry, repo = _binding_hive(tmp_path, monkeypatch)
    herdr = _fake_herdr(monkeypatch, [])
    target = _add_real_worktree(repo, entry, "rb-1", "wt/bead/issue/rb-1")
    other = _add_real_worktree(repo, entry, "rb-2", "wt/bead/issue/rb-2")
    worktree_bindings.STORE.record_intent(target, "herdr", "default")
    (target / "notes.txt").write_text("keep me")

    worktree.rebind(hive="mr", as_json=True)
    first = json.loads(capsys.readouterr().out)
    worktree.rebind(hive="mr", as_json=True)
    second = json.loads(capsys.readouterr().out)

    assert [row["path"] for row in first["rebound"]] == [str(target)]
    assert first["rebound"][0]["workspace"] == second["rebound"][0]["workspace"]
    assert second["rebound"][0]["already_open"] == "true"
    assert (
        worktree_bindings.STORE.read(target)["herdr"].reference == first["rebound"][0]["workspace"]
    )
    assert herdr.bound(other) is None  # never binds a worktree nobody asked to present
    assert (target / "notes.txt").read_text() == "keep me"
    assert ("worktree", "open", "--cwd", str(repo), "--path", str(target)) == herdr.calls[0][:6]


def test_rebind_of_one_named_worktree_binds_it_even_without_a_record(tmp_path, monkeypatch, capsys):
    entry, repo = _binding_hive(tmp_path, monkeypatch)
    herdr = _fake_herdr(monkeypatch, [])
    target = _add_real_worktree(repo, entry, "rb-3", "wt/bead/issue/rb-3")

    worktree.rebind(hive="mr", ref="rb-3")

    assert herdr.bound(target) == worktree_bindings.STORE.read(target)["herdr"].reference
    assert "✓ bound" in capsys.readouterr().out


def test_rebind_with_herdr_down_fails_loudly_and_keeps_the_intent(tmp_path, monkeypatch):
    entry, repo = _binding_hive(tmp_path, monkeypatch)
    herdr = _fake_herdr(monkeypatch, [])
    herdr.down()
    target = _add_real_worktree(repo, entry, "rb-4", "wt/bead/issue/rb-4")
    worktree_bindings.STORE.record_intent(target, "herdr", "default")

    with pytest.raises(typer.Exit) as exc:
        worktree.rebind(hive="mr")

    assert exc.value.exit_code == 1
    assert worktree_bindings.STORE.read(target)["herdr"].pending
    assert target.is_dir()
