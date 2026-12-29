"""``bh work show`` reads the gates while it reads the bead's parent (bh-1a2rcn).

The gate query starts early on a thread and :func:`beadhive.bd.json` hands its result to the
caller that would have run it, so what is printed, and the ``bd`` calls made, stay as before. The
process tests use a stub ``bd`` on a disposable hive; no test waits on a clock.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from beadhive import bd, hive_forward, work_logic
from beadhive_bd_cli import gates

pytestmark = pytest.mark.reads_repo(paths=["packages/*/src/**", "src/beadhive/**"])

ROOT = Path(__file__).resolve().parents[1]


class _Bd:
    """A stand-in for :func:`beadhive.bd.run` that records each call and its thread."""

    def __init__(self, result: str = "[1]", error: BaseException | None = None) -> None:
        self.calls: list[tuple[list[str], bool]] = []
        self.result, self.error = result, error

    def __call__(self, args, cwd, **kwargs):
        self.calls.append((list(args), threading.current_thread() is threading.main_thread()))
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(args, 0, self.result, "")


def test_the_read_started_ahead_is_the_one_json_answers_with(monkeypatch, tmp_path):
    fake = _Bd()
    monkeypatch.setattr(bd, "run", fake)

    with bd.reading_ahead(["sql", "q"], tmp_path):
        assert bd.json(["sql", "other"], tmp_path) == [1]  # another read runs itself
        assert bd.json(["sql", "q"], tmp_path) == [1]
        assert bd.json(["sql", "q"], tmp_path) == [1]  # taken once: a second read runs again

    assert sorted(fake.calls) == [
        (["sql", "other", "--json"], True),
        (["sql", "q", "--json"], False),
        (["sql", "q", "--json"], True),
    ]


def test_an_error_of_the_read_ahead_is_raised_where_it_is_taken(monkeypatch, tmp_path):
    monkeypatch.setattr(bd, "run", _Bd(error=OSError("planted")))
    reached = []

    with bd.reading_ahead(["sql", "q"], tmp_path):
        reached.append("block")
        with pytest.raises(OSError, match="planted"):
            bd.json(["sql", "q"], tmp_path)

    assert reached == ["block"]


def test_a_read_nobody_takes_is_still_waited_for(monkeypatch, tmp_path):
    fake = _Bd()
    monkeypatch.setattr(bd, "run", fake)

    with pytest.raises(KeyError), bd.reading_ahead(["sql", "q"], tmp_path):
        raise KeyError("the block failed first")

    assert fake.calls == [(["sql", "q", "--json"], False)]
    assert bd.json(["sql", "q"], tmp_path) == [1]
    assert len(fake.calls) == 2


@pytest.mark.parametrize(
    "mode, forwarded, ahead",
    [
        ("server", False, True),
        ("embedded", False, False),  # one process at a time may open the store
        (None, False, False),
        ("server", True, False),  # a read may move the forward first
    ],
)
def test_only_a_shared_server_checkout_is_read_ahead(monkeypatch, tmp_path, mode, forwarded, ahead):
    (tmp_path / ".beads").mkdir()
    if mode:
        (tmp_path / ".beads" / "metadata.json").write_text(json.dumps({"dolt_mode": mode}))
    monkeypatch.setattr(hive_forward, "read_marker", lambda _main: object() if forwarded else None)
    fake = _Bd()
    monkeypatch.setattr(bd, "run", fake)

    with work_logic.gates_read_ahead("bh-1", tmp_path):
        pass

    assert [args[0] for args, _main in fake.calls] == (["sql"] if ahead else [])


# ---- the command, in its own process -------------------------------------------------------------

_STUB = """#!/bin/sh
case " $* " in
  *" sql "*) kind=sql ;;
  *" show "*) kind=show ;;
  *" gate list "*) kind=gate-list ;;
  *) kind=other ;;
esac
printf '%s\\n' "$kind" >> "$STUB_LOG"
case " $STUB_FAIL " in *" $kind "*) echo "Error: planted $kind failure" >&2; exit 1 ;; esac
case "$kind" in
  show) echo '[{"id": "tl-1"}]' ;;
  sql) cat "$STUB_SQL" ;;
  *) echo '[]' ;;
esac
"""


def _show(tmp_path: Path, fail: str) -> tuple[int, str, list[str]]:
    """``bh work show tl-1`` on a server-mode hive: exit code, stdout and the kinds of ``bd``
    calls made."""
    repo = tmp_path / "ws" / "github" / "acme" / "tool"
    (repo / ".beads").mkdir(parents=True)
    (repo / ".beads" / "metadata.json").write_text(json.dumps({"dolt_mode": "server"}))
    home = tmp_path / "home" / ".beadhive"
    home.mkdir(parents=True)
    hive = {"provider": "github", "org": "acme", "repo": "tool", "prefix": "tl"}
    (home / "config.yaml").write_text(
        json.dumps(  # JSON is YAML
            {
                "schema_version": 1,
                "providers": ["github"],
                "orgs": {"acme": {"code": "ac", "policy": "personal"}},
                "managed_repos": [{**hive, "kind": "prototype"}],
                "otel": {"enabled": False},
                "work": {"beads": {"route": "cli"}},  # no bd serve: the parent lookup is `bd show`
            }
        )
    )
    git = ["git", "-C", str(repo), "-c", "user.name=p", "-c", "user.email=p@invalid"]
    for command in (
        ["init", "-q", "-b", "main"],
        ["commit", "-q", "--allow-empty", "-m", "chore: root"],
        ["branch", "wt/bead/issue/tl-1"],
    ):
        subprocess.run([*git, *command], check=True)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "bd").write_text(_STUB)
    (stubs / "bd").chmod(0o755)
    answered = tmp_path / "sql.json"  # no gate: only the row every answer carries
    answered.write_text(
        json.dumps([{name: "#answered" if name == "id" else None for name in gates._COLUMNS}])
    )
    log = tmp_path / "bd.log"
    log.write_text("")
    env = {
        **os.environ,
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(ROOT / "src"),
        "HOME": str(tmp_path / "home"),
        "BH_HOME": str(home),
        "GIT_WORKSPACE": str(tmp_path / "ws"),
        "BH_SKIP_SETUP_CHECK": "1",
        "STUB_LOG": str(log),
        "STUB_SQL": str(answered),
        "STUB_FAIL": fail,
    }
    done = subprocess.run(
        [sys.executable, "-m", "beadhive", "work", "show", "tl-1"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert "Traceback" not in done.stderr, done.stderr
    return done.returncode, done.stdout, sorted(log.read_text().split())


@pytest.mark.parametrize(
    "fail, calls",
    [
        ("", ["show", "sql"]),
        ("sql", ["gate-list", "show", "sql"]),  # the listing answers, the query is not repeated
        ("show", ["show", "sql"]),
    ],
)
def test_work_show_makes_these_bd_calls_and_no_more(tmp_path, fail, calls):
    code, stdout, made = _show(tmp_path, fail)

    assert (code, made) == (0, calls), stdout
    assert stdout.startswith("no commits over ")
