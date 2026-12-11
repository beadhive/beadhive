"""The release flow on a hive whose main is pushed continuously by frames (bh-ox5obz).

One test per row of the bead's outcome table. Every remote here is a scratch BARE repository in
``tmp_path``; nothing touches a real origin and no real tag is created.

====================  ======  ===============================  =====================================
integration mode      fetch   origin/main vs local (pre-bump)  expected
====================  ======  ===============================  =====================================
not shared            any     any                              identical to today; nothing fetched
shared                fails   n/a                              refuse; nothing pushed
shared                ok      equal                            proceed; ONE atomic push of main+tag
shared                ok      origin ahead                     refuse, naming the fix
shared                ok      diverged                         refuse, naming the fix
shared                ok      local ahead by non-bump commits  refuse: land through the shared path
shared                ok      origin moves before the push     atomic push rejected; nothing pushed
====================  ======  ===============================  =====================================
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import host, prepush, release, release_origin, validation_ledger, worktree
from beadhive.cli import app

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[1]
PUSH_SCRIPT = ROOT / "scripts" / "push-main.sh"
GATE_CMD = "just check-all"


@pytest.fixture(autouse=True)
def _minted_host_identity():
    host.mint_if_needed()


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert res.returncode == 0, f"git {args}: {res.stderr}"
    return res.stdout.strip()


def _identity(repo: Path) -> None:
    for key, value in (
        ("user.email", "t@example.com"),
        ("user.name", "t"),
        ("commit.gpgsign", "false"),
        ("tag.gpgsign", "false"),
    ):
        _git(repo, "config", key, value)


def _commit(repo: Path, name: str, message: str, text: str = "x\n") -> str:
    (repo / name).write_text(text)
    _git(repo, "add", name)
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _bump(repo: Path, version: str = "0.1.1") -> str:
    """Stand in for `cz bump`: the release's own bump/changelog commit plus its local tag."""
    (repo / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
    (repo / "CHANGELOG.md").write_text(f"## {version}\n")
    (repo / "uv.lock").write_text(f"# lock {version}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"bump: version {version}")
    _git(repo, "tag", f"v{version}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def frames(tmp_path, monkeypatch):
    """A hive clone (this frame), a scratch bare origin and a second frame's clone, all seeded at
    one commit and switched to shared integration. ``shared`` is a mutable switch."""
    remote = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    repo = tmp_path / "ws" / "github" / "myorg" / "myrepo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _identity(repo)
    _git(repo, "remote", "add", "origin", str(remote))
    seed = _commit(repo, "f.txt", "chore: seed")
    _git(repo, "push", "-q", "-u", "origin", "main")
    other = tmp_path / "frame-b"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
    _identity(other)

    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
    entry = {
        "provider": "github",
        "org": "myorg",
        "repo": "myrepo",
        "prefix": "mr",
        "work": {"validate": {"push-main": GATE_CMD}},
    }
    cfg = {"managed_repos": [entry]}
    monkeypatch.setattr(release.config, "load", lambda *a, **k: cfg)
    state = {"shared": True, "fetches": 0}
    monkeypatch.setattr(worktree, "shared_integration_active", lambda c, e: state["shared"])
    real_fetch = worktree.shared_fetch

    def counting_fetch(c, e):
        state["fetches"] += 1
        return real_fetch(c, e)

    monkeypatch.setattr(worktree, "shared_fetch", counting_fetch)
    return {
        "repo": repo,
        "remote": remote,
        "other": other,
        "entry": entry,
        "cfg": cfg,
        "seed": seed,
        "state": state,
    }


def _remote_main(frames) -> str:
    return _git(frames["remote"], "rev-parse", "refs/heads/main")


def _remote_tags(frames) -> str:
    return _git(frames["remote"], "tag", "--list")


def _preflight_cli(rev: str):
    return runner.invoke(app, ["release", "preflight", rev, "--hive", "mr", "--gate", GATE_CMD])


def _push_script(frames, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(PUSH_SCRIPT), *args],
        cwd=str(frames["repo"]),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_SSH_COMMAND": "ssh -o ServerAliveInterval=30"},
    )


# ---- row: not shared -------------------------------------------------------------------------


def test_not_shared_a_hive_ahead_and_behind_origin_is_unchanged_and_fetches_nothing(frames):
    """Hold-main hives keep today's behaviour: local ahead of origin by landed commits is normal,
    origin having moved is none of the release's business, and nothing is fetched."""
    frames["state"]["shared"] = False
    _commit(frames["repo"], "a.txt", "feat: landed locally, unpushed")
    _commit(frames["other"], "b.txt", "feat: pushed by someone else")
    _git(frames["other"], "push", "-q", "origin", "main")

    verdict = release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    )

    assert verdict.ok and not verdict.shared
    assert frames["state"]["fetches"] == 0


def test_not_shared_preflight_still_reads_the_verdict_only(frames):
    """The CLI preflight on a non-shared hive is exactly the old lookup: green proceeds, a miss
    refuses, and no fetch happens on either path."""
    frames["state"]["shared"] = False
    _commit(frames["repo"], "a.txt", "feat: landed locally, unpushed")
    tip = _git(frames["repo"], "rev-parse", "HEAD")
    assert _preflight_cli(tip).exit_code == 1  # no verdict
    validation_ledger.record(frames["entry"], tip, GATE_CMD, 0)
    assert _preflight_cli(tip).exit_code == 0
    assert frames["state"]["fetches"] == 0


# ---- row: shared, fetch fails ----------------------------------------------------------------


def test_shared_a_failed_fetch_refuses_and_pushes_nothing(frames):
    _git(frames["repo"], "remote", "set-url", "origin", str(frames["remote"]) + "-missing")
    before = _remote_main(frames)

    verdict = release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    )
    res = _preflight_cli(frames["seed"])

    assert not verdict.ok and "cannot verify origin/main" in verdict.detail
    assert "nothing was pushed" in verdict.detail
    assert res.exit_code == 1 and "cannot verify" in res.output
    assert _remote_main(frames) == before and _remote_tags(frames) == ""


def test_shared_upstream_remote_is_refused_like_the_land(frames, monkeypatch):
    """The one remote helper's `upstream` refusal applies to the release too."""
    monkeypatch.setattr(worktree, "shared_remote", lambda cfg, entry: "upstream")
    verdict = release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    )
    assert not verdict.ok and "pull-only" in verdict.detail


# ---- row: shared, equal ----------------------------------------------------------------------


@pytest.mark.reads_repo(paths=["**"])
def test_shared_equal_proceeds_then_one_atomic_push_lands_only_the_bump_and_the_tag(frames):
    repo = frames["repo"]
    assert release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    ).ok
    validation_ledger.record(frames["entry"], frames["seed"], GATE_CMD, 0)
    assert _preflight_cli(frames["seed"]).exit_code == 0
    before = _remote_main(frames)
    bump = _bump(repo)

    res = _push_script(frames, "origin", "main", "v0.1.1")

    assert res.returncode == 0, res.stderr
    assert "atomic push" in res.stderr
    assert _remote_main(frames) == bump
    assert _git(frames["remote"], "rev-list", "--count", f"{before}..{bump}") == "1"
    assert _git(frames["remote"], "log", "-1", "--format=%s", bump).startswith("bump:")
    assert _remote_tags(frames) == "v0.1.1"


def test_shared_local_ahead_by_only_the_bump_commit_still_proceeds(frames):
    """A re-run after a failed push: the local tip is origin plus the release's own bump."""
    _bump(frames["repo"])
    verdict = release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    )
    assert verdict.ok and "bump commit" in verdict.detail


# ---- row: shared, origin ahead ---------------------------------------------------------------


def test_shared_origin_ahead_refuses_naming_the_fix(frames):
    new = _commit(frames["other"], "b.txt", "feat: another frame's land")
    _git(frames["other"], "push", "-q", "origin", "main")

    verdict = release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    )
    res = _preflight_cli(frames["seed"])

    assert not verdict.ok
    assert new[:12] in verdict.detail and "ahead of local main" in verdict.detail
    assert "fast-forward local main" in verdict.detail and "re-attest" in verdict.detail
    assert res.exit_code == 1 and "fast-forward local main" in res.output
    assert _remote_tags(frames) == ""


def test_shared_origin_ahead_the_old_verdict_does_not_cover_the_new_tip(frames):
    """`attest --if-needed` is keyed on the exact tree: after origin moves and local
    fast-forwards, the old tip's green verdict is a miss for the new tip, so the re-attest the
    refusal names really runs."""
    old = frames["seed"]
    validation_ledger.record(frames["entry"], old, GATE_CMD, 0)
    new = _commit(frames["other"], "b.txt", "feat: another frame's land")
    _git(frames["other"], "push", "-q", "origin", "main")
    assert not release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    ).ok

    _git(frames["repo"], "merge", "-q", "--ff-only", "origin/main")

    assert _git(frames["repo"], "rev-parse", "HEAD") == new
    assert validation_ledger.tree_of(frames["entry"], new) != validation_ledger.tree_of(
        frames["entry"], old
    )
    ok, _detail = prepush.check_push_main(new, hive_id="mr", gate_cmd=GATE_CMD, on_miss="x")
    assert not ok
    assert _preflight_cli(new).exit_code == 1  # origin now equal, but no verdict for the new tree


# ---- row: shared, diverged -------------------------------------------------------------------


def test_shared_diverged_refuses_naming_the_fix(frames):
    _commit(frames["repo"], "a.txt", "feat: landed locally")
    _commit(frames["other"], "b.txt", "feat: another frame's land")
    _git(frames["other"], "push", "-q", "origin", "main")

    verdict = release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    )

    assert not verdict.ok and "diverged" in verdict.detail
    assert "land the local commits through `bh work`" in verdict.detail
    assert _preflight_cli("HEAD").exit_code == 1


# ---- row: shared, local ahead by non-bump commits --------------------------------------------


def test_shared_local_ahead_by_non_bump_commits_refuses(frames):
    landed = _commit(frames["repo"], "a.txt", "feat: landed locally, never pushed")
    _bump(frames["repo"])

    verdict = release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    )
    res = _preflight_cli("HEAD")

    assert not verdict.ok and landed[:12] in verdict.detail
    assert "shared land path" in verdict.detail and "bump" in verdict.detail
    assert res.exit_code == 1


def test_a_bump_subject_touching_other_files_is_not_a_bump_commit(frames):
    (frames["repo"] / "src.py").write_text("x = 1\n")
    _git(frames["repo"], "add", "-A")
    _git(frames["repo"], "commit", "-qm", "bump: version 9.9.9 (but also code)")
    assert not release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    ).ok


# ---- row: shared, origin moves between the preflight and the push ----------------------------


@pytest.mark.reads_repo(paths=["**"])
def test_shared_origin_moving_before_the_push_rejects_the_atomic_push_and_pushes_nothing(frames):
    assert release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    ).ok  # equal at preflight
    bump = _bump(frames["repo"])
    moved = _commit(frames["other"], "b.txt", "feat: another frame's land")
    _git(frames["other"], "push", "-q", "origin", "main")

    res = _push_script(frames, "origin", "main", "v0.1.1")

    assert res.returncode != 0
    assert "NON-FAST-FORWARD" in res.stderr and "NOTHING WAS PUSHED" in res.stderr
    assert "no force, no automatic retry" in res.stderr
    assert _remote_main(frames) == moved and _remote_main(frames) != bump
    assert _remote_tags(frames) == ""  # the tag did not ride alone
    assert _git(frames["repo"], "tag", "--list") == "v0.1.1"  # the bump is still local


def test_two_bump_commits_or_a_bump_that_is_not_at_the_tip_are_not_the_release_bump(frames):
    repo = frames["repo"]
    _bump(repo, "0.1.1")
    assert release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    ).ok  # one tip bump: fine
    _bump(repo, "0.1.2")  # a second bump commit: only ONE is the release's own
    two = release_origin.check(frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok)
    assert not two.ok and "bump: version 0.1.1" in two.detail

    _git(repo, "reset", "-q", "--hard", frames["seed"])
    _git(repo, "tag", "-d", "v0.1.1", "v0.1.2")
    _bump(repo, "0.1.1")
    _commit(repo, "late.txt", "feat: after the bump")
    late = release_origin.check(frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok)
    assert not late.ok and "bump: version 0.1.1" in late.detail


def test_a_loose_bump_prefix_or_missing_release_files_is_not_a_bump_commit(frames):
    repo = frames["repo"]
    (repo / "pyproject.toml").write_text("x\n")
    (repo / "CHANGELOG.md").write_text("x\n")
    (repo / "uv.lock").write_text("x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "bump-the-world: not a release")
    assert not release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    ).ok
    _git(repo, "reset", "-q", "--hard", frames["seed"])
    (repo / "CHANGELOG.md").write_text("only the changelog\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "bump: version 1.0.0")
    assert not release_origin.check(
        frames["cfg"], frames["entry"], paths_ok=release._release_paths_ok
    ).ok  # not a full bump


@pytest.mark.reads_repo(paths=["justfile"])
def test_shared_a_push_remote_that_differs_from_the_checked_one_is_refused(frames):
    other = release_origin.check(
        frames["cfg"], frames["entry"], "fork", paths_ok=release._release_paths_ok
    )
    same = release_origin.check(
        frames["cfg"], frames["entry"], "origin", paths_ok=release._release_paths_ok
    )
    assert not other.ok and "'fork'" in other.detail and "work.push_remote" in other.detail
    assert frames["state"]["fetches"] == 1  # refused before fetching; only `same` fetched
    assert same.ok
    assert "_release-origin remote" in (ROOT / "justfile").read_text()


def test_release_origin_script_passes_the_push_remote(frames, monkeypatch):
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "release_origin_check", ROOT / "scripts" / "release_origin_check.py"
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(sys, "argv", ["x", "mr", "fork"])
    assert script.main() == 1
    monkeypatch.setattr(sys, "argv", ["x", "mr", "origin"])
    assert script.main() == 0


def test_an_unresolvable_hive_or_config_proceeds_as_not_shared_and_fetches_nothing(
    frames, monkeypatch
):
    def boom(*a, **k):
        raise RuntimeError("no config")

    monkeypatch.setattr(release.config, "load", boom)
    verdict = release.origin_verdict("mr")
    assert verdict.ok and not verdict.shared and frames["state"]["fetches"] == 0

    monkeypatch.setattr(release.config, "load", lambda *a, **k: frames["cfg"])
    unknown = release.origin_verdict("no-such-hive")
    assert unknown.ok and not unknown.shared and frames["state"]["fetches"] == 0


@pytest.mark.reads_repo(paths=["**"])
def test_a_failed_untagged_push_fetches_nothing_and_keeps_the_old_explanations(frames):
    """S1: a plain `just push` (no tag) that fails must not fetch (refs/remotes/origin/main and
    FETCH_HEAD stay as they were) and must not print release-only advice; the old 'git exited N'
    explanation stays reachable."""
    repo = frames["repo"]
    tracking = "refs/remotes/origin/main"
    before = _git(repo, "rev-parse", tracking)
    _commit(frames["other"], "b.txt", "feat: another frame's land")
    _git(frames["other"], "push", "-q", "origin", "main")
    _commit(repo, "c.txt", "feat: local only")
    fetch_head = repo / ".git" / "FETCH_HEAD"
    fetch_head_before = fetch_head.read_text() if fetch_head.exists() else None

    res = _push_script(frames, "origin", "main")

    assert res.returncode != 0
    assert _git(repo, "rev-parse", tracking) == before  # nothing fetched
    assert (fetch_head.read_text() if fetch_head.exists() else None) == fetch_head_before
    assert "THE PUSH DID NOT LAND" in res.stderr and "git exited" in res.stderr
    for release_only in ("NON-FAST-FORWARD", "atomic", "bh release recover"):
        assert release_only not in res.stderr.replace("--atomic", "")


@pytest.mark.reads_repo(paths=["**"])
def test_a_moved_remote_message_does_not_contradict_itself(frames):
    _bump(frames["repo"])
    _commit(frames["other"], "b.txt", "feat: another frame's land")
    _git(frames["other"], "push", "-q", "origin", "main")
    res = _push_script(frames, "origin", "main", "v0.1.1")
    assert "is still at" not in res.stderr
    assert "was at" in res.stderr and "is now at" in res.stderr


@pytest.mark.reads_repo(paths=["scripts/push-main.sh"])
def test_the_push_never_forces_or_retries():
    text = PUSH_SCRIPT.read_text()
    code = "\n".join(
        ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "echo"))
    )
    assert "--force" not in code and "--no-verify" not in code and "-f " not in code
    assert code.count('git push "${atomic') == 1  # one push, no retry loop


@pytest.mark.reads_repo(paths=["justfile"])
def test_just_release_runs_the_origin_check_before_the_push():
    text = (ROOT / "justfile").read_text()
    release_recipe = text[text.index("\nrelease tag=") :]
    assert release_recipe.index("_release-origin") < release_recipe.index("push-main.sh")
    assert "scripts/release_origin_check.py" in text


def test_release_origin_script_exit_codes(frames):
    """`scripts/release_origin_check.py` (what `just release` runs): 0 clear, 1 refused."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "release_origin_check", ROOT / "scripts" / "release_origin_check.py"
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    import sys

    argv, sys.argv = sys.argv, ["x", "mr"]
    try:
        assert script.main() == 0
        _commit(frames["other"], "b.txt", "feat: another frame's land")
        _git(frames["other"], "push", "-q", "origin", "main")
        assert script.main() == 1
    finally:
        sys.argv = argv


def test_release_module_exposes_the_preflight_hook():
    assert callable(release._require_origin)
