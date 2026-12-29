"""An interrupted or failing ``bh work show`` leaves no ``bd`` behind and exits (bh-lx768n).

The gate query runs on a worker thread, which neither an interrupt nor an exception in the main
thread reaches, so its child has to be killed. The stubbed ``bd`` calls here never end by
themselves within the test: only the kill lets these finish.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from beadhive import bd, run

pytestmark = pytest.mark.reads_repo(paths=["packages/*/src/**", "src/beadhive/**"])

ROOT = Path(__file__).resolve().parents[1]


def _await(path: Path) -> str:
    """The content of ``path`` once its writer is done: a handshake with a child, not a delay."""
    deadline = time.monotonic() + 120
    while not (path.exists() and path.read_text().endswith("\n")):
        assert time.monotonic() < deadline, f"{path.name} never written"
        time.sleep(0.01)
    return path.read_text().strip()


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_an_error_before_the_read_is_taken_kills_it(monkeypatch, tmp_path):
    pid_file = tmp_path / "pid"
    command = ["sh", "-c", f"echo $$ > {pid_file}; exec sleep 600"]
    monkeypatch.setattr(bd, "run", lambda args, cwd, **_: run.run(command, capture=True))

    with pytest.raises(KeyError), bd.reading_ahead(["sql", "q"], tmp_path):
        pid = int(_await(pid_file))
        raise KeyError("planted")

    assert _gone(pid)


def test_a_child_started_after_the_stop_is_killed_at_once():
    stoppable = run.Stoppable()
    stoppable.stop()

    done = stoppable.run(["sleep", "600"])

    assert done.returncode == -signal.SIGKILL


def test_the_stoppable_run_answers_as_subprocess_run_does():
    command = ["sh", "-c", "cat; echo err >&2; exit 3"]
    kwargs = {"text": True, "input": "in", "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}

    ours, theirs = run.Stoppable().run(command, **kwargs), subprocess.run(command, **kwargs)

    assert (ours.args, ours.returncode, ours.stdout, ours.stderr) == (
        theirs.args,
        theirs.returncode,
        theirs.stdout,
        theirs.stderr,
    )
    with pytest.raises(subprocess.CalledProcessError):
        run.Stoppable().run(["false"], check=True)
    with pytest.raises(subprocess.TimeoutExpired):
        run.Stoppable().run(["sleep", "600"], timeout=0)


# The gate query never answers; the parent lookup says it is there once the query runs.
_STUB = """#!/bin/sh
case " $* " in
  *" sql "*) echo $$ > "$STUB_DIR/sql.pid"; exec sleep 600 ;;
  *" show "*)
    while [ ! -s "$STUB_DIR/sql.pid" ]; do sleep 0.01; done
    echo $$ > "$STUB_DIR/show.pid"; exec sleep 600 ;;
esac
echo '[]'
"""


def test_interrupting_bh_alone_stops_both_reads_and_ends_it(tmp_path):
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
                "work": {"beads": {"route": "cli"}},
            }
        )
    )
    git = ["git", "-C", str(repo), "-c", "user.name=p", "-c", "user.email=p@invalid"]
    for command in (
        ["init", "-q", "-b", "main"],
        ["commit", "-q", "--allow-empty", "-m", "chore: root"],
    ):
        subprocess.run([*git, *command], check=True)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "bd").write_text(_STUB)
    (stubs / "bd").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(ROOT / "src"),
        "HOME": str(tmp_path / "home"),
        "BH_HOME": str(home),
        "GIT_WORKSPACE": str(tmp_path / "ws"),
        "BH_SKIP_SETUP_CHECK": "1",
        "STUB_DIR": str(tmp_path),
    }

    with subprocess.Popen(
        [sys.executable, "-m", "beadhive", "work", "show", "tl-1"],
        cwd=repo,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    ) as bh:
        try:
            pids = [int(_await(tmp_path / name)) for name in ("sql.pid", "show.pid")]
            bh.send_signal(signal.SIGINT)  # to bh alone, not its process group
            bh.wait(timeout=60)  # half the query's own limit: only a kill ends it this soon
        finally:
            bh.kill()

    assert bh.returncode != 0
    assert [pid for pid in pids if not _gone(pid)] == []
