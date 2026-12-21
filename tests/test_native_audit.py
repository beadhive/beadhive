"""scripts/check_native_audit.py: the switch audit log is append-only (bh-fplzbl).

The build-time half (a table change needs its entry; an always-delegate operation cannot enter
the table) is tested in ``crates/beadhive/tests/catalog_build.rs``. These tests drive the git
half on throwaway repositories, plus the shipped log in this checkout.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_native_audit.py"

_spec = importlib.util.spec_from_file_location("check_native_audit", SCRIPT)
assert _spec is not None and _spec.loader is not None
audit = importlib.util.module_from_spec(_spec)
sys.modules["check_native_audit"] = audit
_spec.loader.exec_module(audit)

_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _line(op: str, direction: str = "to-rust") -> str:
    return (
        f'{{"operation":"{op}","direction":"{direction}","release":"0.47.0",'
        '"bead":"bh-test01","corpus_verdict":"pass","approver":"operator"}\n'
    )


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, **_ENV}
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env
    )
    return done.stdout


def _write(repo: Path, text: str) -> None:
    (repo / audit.LOG).parent.mkdir(parents=True, exist_ok=True)
    (repo / audit.LOG).write_text(text)


def _commit(repo: Path, text: str, message: str = "c") -> None:
    _write(repo, text)
    _git(repo, "add", audit.LOG)
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "tests" / "oracle").mkdir(parents=True)
    _commit(tmp_path, "")
    return tmp_path


@pytest.fixture(autouse=True)
def _git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in _ENV.items():
        monkeypatch.setenv(key, value)


def test_an_empty_and_an_appended_log_pass(repo: Path) -> None:
    assert audit.violations(repo) == []
    first = _line("a.b")
    _commit(repo, first)
    _commit(repo, first + _line("c.d"))
    assert audit.violations(repo) == []
    _write(repo, first + _line("c.d") + _line("e.f"))  # uncommitted append
    assert audit.violations(repo) == []


def test_editing_an_old_committed_line_fails(repo: Path) -> None:
    _commit(repo, _line("a.b"))
    _commit(repo, _line("a.b").replace("operator", "someone") + _line("c.d"))
    found = audit.violations(repo)
    assert len(found) == 1
    assert "append-only" in found[0]


@pytest.mark.parametrize("how", ["drop", "reorder", "truncate-tail"])
def test_removing_or_reordering_a_line_fails(repo: Path, how: str) -> None:
    both = _line("a.b") + _line("c.d")
    _commit(repo, both)
    rewritten = {
        "drop": _line("c.d"),
        "reorder": _line("c.d") + _line("a.b"),
        "truncate-tail": _line("a.b"),
    }[how]
    _commit(repo, rewritten)
    assert audit.violations(repo)


def test_an_uncommitted_edit_of_a_committed_line_fails(repo: Path) -> None:
    _commit(repo, _line("a.b"))
    _write(repo, _line("a.b").replace("pass", "drift"))
    found = audit.violations(repo)
    assert found
    assert "working-tree" in found[0]


def test_deleting_the_log_in_history_fails(repo: Path) -> None:
    _commit(repo, _line("a.b"))
    _git(repo, "rm", "-q", audit.LOG)
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "drop it")
    _commit(repo, _line("a.b"), "restore")
    assert any("deletes" in v for v in audit.violations(repo))


def test_a_missing_log_fails_closed(repo: Path) -> None:
    (repo / audit.LOG).unlink()
    found = audit.violations(repo)
    assert found
    assert "cannot be read" in found[0]


def test_an_unreadable_log_fails_closed(repo: Path) -> None:
    path = repo / audit.LOG
    path.unlink()
    path.mkdir()  # a directory cannot be read as a file, whoever runs this
    assert "cannot be read" in audit.violations(repo)[0]


def test_a_checkout_that_is_not_a_repository_fails_closed(tmp_path: Path) -> None:
    (tmp_path / "tests" / "oracle").mkdir(parents=True)
    _write(tmp_path, "")
    found = audit.violations(tmp_path)
    assert found
    assert "cannot determine" in found[0]


def test_a_shallow_checkout_fails_closed(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    _commit(repo, _line("a.b"))
    shallow = tmp_path_factory.mktemp("shallow") / "clone"
    _git(repo, "clone", "-q", "--depth", "1", repo.as_uri(), str(shallow))
    found = audit.violations(shallow)
    assert found
    assert "shallow" in found[0]


def test_a_full_fresh_clone_passes(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    _commit(repo, _line("a.b"))
    _commit(repo, _line("a.b") + _line("c.d"))
    clone = tmp_path_factory.mktemp("full") / "clone"
    _git(repo, "clone", "-q", repo.as_uri(), str(clone))
    assert audit.violations(clone) == []


def test_a_two_sided_append_merge_passes(repo: Path) -> None:
    _commit(repo, _line("a.b"))
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, _line("a.b") + _line("s.d"), "side")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "-c", "commit.gpgsign=false", "merge", "-q", "--no-ff", "-m", "m", "side")
    assert audit.violations(repo) == []


def test_the_cli_names_the_violation(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, _line("a.b"))
    _commit(repo, _line("x.y"))
    monkeypatch.setattr(sys, "argv", ["check_native_audit", "--root", str(repo)])
    assert audit.main() == 1
    assert "check-native-audit" in capsys.readouterr().err


@pytest.mark.reads_repo(
    paths=["tests/oracle/native-audit.ndjson", "tests/oracle/native-owned.json", "git:HEAD"]
)
def test_the_shipped_log_is_append_only_and_replays_to_the_table() -> None:
    assert audit.violations(ROOT) == []
    owned: set[str] = set()
    for line in (ROOT / audit.LOG).read_text().splitlines():
        entry = json.loads(line)
        if entry["direction"] == "to-rust":
            owned.add(entry["operation"])
        else:
            owned.discard(entry["operation"])
    native = json.loads((ROOT / "tests/oracle/native-owned.json").read_text())["native"]
    assert sorted(owned) == sorted(native)
