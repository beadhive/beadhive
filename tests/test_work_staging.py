"""Staging integration branch for shared mode (bh-8a4yr5, D3).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``; every remote is the hive's own
scratch bare repo under ``tmp_path``. Nothing here touches a real origin.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from beadhive import config_store, host, work, work_backup, work_promote, worktree
from test_work import _git, _take_to_approved, fakebd, hive
from test_work_shared_land import Scans, _configure, _sha

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]


@pytest.fixture(autouse=True)
def _minted_host_identity():
    host.mint_if_needed()


def _stage(hive, monkeypatch) -> SimpleNamespace:
    """Shared mode on a `staging` integration branch: main and staging both published."""
    _configure(hive, extra_work="  integration_branch: staging\n")
    _git("push", "-q", "-u", "origin", "main", cwd=hive.main)
    _git("checkout", "-q", "-b", "staging", cwd=hive.main)
    _git("push", "-q", "-u", "origin", "staging", cwd=hive.main)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)
    monkeypatch.setattr(work_backup, "secret_scan", Scans())
    return SimpleNamespace(main_tip=_sha(hive.remote, "main"))


def test_a_shared_land_pushes_staging_and_never_main(hive, fakebd, monkeypatch):
    staged = _stage(hive, monkeypatch)
    fakebd.seed("st-10", title="t")
    _take_to_approved(hive, fakebd, "st-10")

    work.merge(bead="st-10", hive="myrepo", rm=False, molecule=False)

    assert fakebd.beads["st-10"]["status"] == "closed"
    assert _sha(hive.remote, "main") == staged.main_tip  # main never moved
    staging = _sha(hive.remote, "staging")
    assert staging != staged.main_tip
    subject = _git("log", "-1", "--format=%s", staging, cwd=hive.main).stdout.strip()
    assert subject == "chore(merge): bead st-10"


def _promote(hive, monkeypatch, green: bool):
    config_store.clear_load_cache()
    cfg = work.config.load()
    entry = next(e for e in cfg["managed_repos"] if e["repo"] == "myrepo")
    seen: list[str] = []

    def gate(rev, hive_id="", gate_cmd="", on_miss=""):
        seen.append(rev)
        return green, ("✓ attested green" if green else "• no fresh green verdict")

    monkeypatch.setattr(work_promote.prepush, "check_push_main", gate)
    return work_promote.promote(cfg, entry), seen


def test_promote_fast_forwards_main_to_an_attested_green_staging_tip(hive, fakebd, monkeypatch):
    _stage(hive, monkeypatch)
    fakebd.seed("st-11", title="t")
    _take_to_approved(hive, fakebd, "st-11")
    work.merge(bead="st-11", hive="myrepo", rm=False, molecule=False)
    tip = _sha(hive.remote, "staging")

    result, seen = _promote(hive, monkeypatch, green=True)

    assert result.ok and result.sha == tip
    assert seen == [tip]  # the gate asked about exactly the staging tip
    assert _sha(hive.remote, "main") == tip


def test_promote_refuses_a_staging_tip_without_a_green_attestation(hive, fakebd, monkeypatch):
    staged = _stage(hive, monkeypatch)
    fakebd.seed("st-12", title="t")
    _take_to_approved(hive, fakebd, "st-12")
    work.merge(bead="st-12", hive="myrepo", rm=False, molecule=False)

    result, _ = _promote(hive, monkeypatch, green=False)

    assert not result.ok and "green" in result.detail
    assert _sha(hive.remote, "main") == staged.main_tip


def test_promote_refuses_when_main_is_not_an_ancestor_of_staging(hive, monkeypatch):
    _stage(hive, monkeypatch)
    other = hive.root / "other"
    _git("clone", "-q", "-b", "main", str(hive.remote), str(other), cwd=hive.root)
    (other / "x.txt").write_text("x\n")
    _git("-c", "user.email=o@x", "-c", "user.name=o", "add", "-A", cwd=other)
    _git(
        "-c", "user.email=o@x", "-c", "user.name=o", "commit", "-qm", "feat: main moved", cwd=other
    )
    _git("push", "-q", "origin", "main", cwd=other)
    moved = _sha(hive.remote, "main")

    result, _ = _promote(hive, monkeypatch, green=True)

    assert not result.ok and "fast-forward" in result.detail
    assert _sha(hive.remote, "main") == moved


def test_promote_is_inert_when_the_integration_branch_is_main(hive, monkeypatch):
    _git("push", "-q", "-u", "origin", "main", cwd=hive.main)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)

    result, seen = _promote(hive, monkeypatch, green=True)

    assert not result.ok and "integration_branch" in result.detail
    assert seen == []
