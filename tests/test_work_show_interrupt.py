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
import threading
from pathlib import Path

import pytest

from beadhive import bd, run

pytestmark = pytest.mark.reads_repo(paths=["packages/*/src/**", "src/beadhive/**"])

ROOT = Path(__file__).resolve().parents[1]


class _Handshake:
    """FIFOs a child reports its pid on: reading blocks until it writes, so nothing is timed."""

    def __init__(self, directory: Path, *names: str) -> None:
        self.paths = {name: directory / name for name in names}
        for path in self.paths.values():
            os.mkfifo(path)
        self._held: list[int] = []

    def give_up(self) -> None:
        """Unblock every reader and writer with an empty line: the writer is not coming."""
        for path in self.paths.values():
            self._held.append(os.open(path, os.O_RDWR))  # held, so a later reader sees the line
            os.write(self._held[-1], b"\n")

    def pid(self, name: str, gave_up: str) -> int:
        with self.paths[name].open() as fifo:
            line = fifo.readline().strip()
        assert line, f"{name} never written: {gave_up}"
        return int(line)

    def close(self) -> None:
        for fd in self._held:
            os.close(fd)


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_an_error_before_the_read_is_taken_kills_it(monkeypatch, tmp_path):
    handshake = _Handshake(tmp_path, "pid")
    command = ["sh", "-c", f"echo $$ > {handshake.paths['pid']}; exec sleep 600"]

    def read(args, cwd, **_):
        try:
            return run.run(command, capture=True)
        finally:
            handshake.give_up()

    monkeypatch.setattr(bd, "run", read)

    with pytest.raises(KeyError), bd.reading_ahead(["sql", "q"], tmp_path):
        pid = handshake.pid("pid", "the read ended first")
        raise KeyError("planted")

    handshake.close()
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
  *" sql "*) echo > "$STUB_DIR/running"; echo $$ > "$STUB_DIR/sql.pid"; exec sleep 600 ;;
  *" show "*) read -r _ < "$STUB_DIR/running"; echo $$ > "$STUB_DIR/show.pid"; exec sleep 600 ;;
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
    handshake = _Handshake(tmp_path, "running", "sql.pid", "show.pid")
    errors = tmp_path / "bh.stderr"
    pids: list[int] = []

    with (
        errors.open("w") as stderr,
        subprocess.Popen(
            [sys.executable, "-m", "beadhive", "work", "show", "tl-1"],
            cwd=repo,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        ) as bh,
    ):
        # A bh that ends before both reads run must fail the test, not leave it reading.
        watcher = threading.Thread(target=lambda: (bh.wait(), handshake.give_up()))
        watcher.start()
        try:
            for name in ("sql.pid", "show.pid"):
                pids.append(handshake.pid(name, f"bh ended first, see {errors}"))
            bh.send_signal(signal.SIGINT)  # to bh alone, not its process group
            bh.wait(timeout=60)  # half the query's own limit: only a kill ends it this soon
        finally:
            bh.kill()
            watcher.join()
            handshake.close()
            left = [pid for pid in pids if not _gone(pid)]
            for pid in left:
                os.kill(pid, signal.SIGKILL)

    assert bh.returncode != 0
    assert left == []
