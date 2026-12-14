"""`scripts/gh1_push_wrapper.py` (bh-dc5ova): rehearsed against a local bare remote, no network."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.reads_repo(paths=["scripts/gh1_push_wrapper.py"])
ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **ENV},
    ).stdout.strip()


@pytest.fixture
def script():
    path = ROOT / "scripts" / "gh1_push_wrapper.py"
    spec = importlib.util.spec_from_file_location("gh1_push_wrapper", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def repo(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    sh(work, "init", "-q", "-b", "main")
    sh(work, "config", "commit.gpgsign", "false")
    (work / "a.txt").write_text("a\n")
    sh(work, "add", "a.txt")
    sh(work, "commit", "-q", "-m", "feat: c")
    return work


def test_it_pushes_exactly_one_validate_ref_with_a_skip_ci_wrapper(
    script, repo, tmp_path, capsys, monkeypatch
):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", str(bare))
    commit = sh(repo, "rev-parse", "HEAD")
    code = script.main(
        ["--repository", "o/r", "--bead", "bh-x1", "--commit", commit, "--repo", str(repo)]
        + ["--remote", str(bare)]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ref"] == f"refs/heads/bh/validate/bh-x1-{commit[:12]}"
    assert out["commit"] == commit and out["tree"] == sh(repo, "rev-parse", "HEAD^{tree}")
    refs = sh(bare, "for-each-ref", "--format=%(refname) %(objectname)").splitlines()
    assert refs == [f"{out['ref']} {out['head_sha']}"]
    assert "[skip ci]" in sh(bare, "log", "-1", "--format=%s", out["head_sha"])


def test_an_unknown_commit_pushes_nothing(script, repo, tmp_path, capsys):
    bare = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", str(bare))
    code = script.main(
        ["--repository", "o/r", "--bead", "bh-x1", "--commit", "f" * 40, "--repo", str(repo)]
        + ["--remote", str(bare)]
    )
    assert code == 1 and "not pushed" in capsys.readouterr().err
    assert sh(bare, "for-each-ref") == ""


def test_a_missing_git_checkout_is_a_not_pushed_error(script, tmp_path, capsys):
    code = script.main(
        ["--repository", "o/r", "--bead", "bh-x1", "--commit", "f" * 40]
        + ["--repo", str(tmp_path / "does-not-exist")]
    )
    assert code == 1 and "not pushed" in capsys.readouterr().err
