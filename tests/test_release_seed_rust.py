"""One local ``rust`` run of the release tree after the push (bh-mv65ha).

The replay of bh-2gk5yt drives the real evaluator, the real validation ledger and the real
clean-checkout run over a real repository; impact comes from the real fail-closed resolver over a
small fake backend.  ``rust.sh`` stands in for ``just attest-rust``.  No test starts a push, a
detached process or a real rust run.
"""

from __future__ import annotations

import importlib.util
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
import typer
import yaml

from beadhive import (
    host,
    release,
    selective_validation,
    validation_bypass,
    validation_ledger,
    worktree,
)
from beadhive.adapters.impact_git import GitTreeDiff
from beadhive.modules.work.application import host_quiesce
from beadhive.modules.work.application.impact import FailClosedResolver
from beadhive.modules.work.domain.impact import AttestKey, BackendImpact

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "release_seed_rust.py"
TAG = "v0.0.2"
RUST = {"name": "rust", "cmd": "sh rust.sh", "selectors": {"fake": "attest:rust"}}
UNIT = {"name": "unit", "cmd": "sh unit.sh", "selectors": {"fake": "attest:unit"}}
RUST_KEY = AttestKey("rust", RUST["cmd"], selectors=RUST["selectors"])
# ``rust.sh``: count the run, then do what the test planted.
RUST_SH = """echo ran >> "$SEED_RUNS"
echo "${VIRTUAL_ENV-unset}|$PATH" >> "$SEED_RUNS.env"
[ -n "$SEED_SIGNAL" ] && kill -TERM "$SEED_SIGNAL"
exit "${SEED_RC:-0}"
"""


def _load_script():
    spec = importlib.util.spec_from_file_location("release_seed_rust_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolves its module by name
    spec.loader.exec_module(module)
    return module


script = _load_script()


class _Backend:
    """``crates/`` and ``Cargo.toml`` are rust's, ``tests/`` is unit's."""

    name = "fake"
    version = "1"

    def analyze(self, request):
        owners = {}
        for change in request.changed:
            top = change.path.split("/")[0]
            if top in ("crates", "Cargo.toml"):
                owners[change.path] = ("rust",)
            elif top == "tests":
                owners[change.path] = ("unit",)
        return BackendImpact(
            backend_version="1",
            owners=owners,
            key_units={"rust": ("rust",), "unit": ("unit",)},
            proven_keys=frozenset({"rust", "unit"}),
            global_inputs=(),
        )


class Hive:
    def __init__(self, tmp_path: Path, monkeypatch):
        self.repo = tmp_path / "ws" / "github" / "org" / "repo"
        self.repo.mkdir(parents=True)
        # The run seam's watchdog inherits the working directory: keep it out of the checkout.
        monkeypatch.chdir(tmp_path)
        self.runs_file = tmp_path / "rust-runs"
        monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
        monkeypatch.setenv("SEED_RUNS", str(self.runs_file))
        monkeypatch.delenv("SEED_RC", raising=False)
        monkeypatch.delenv("SEED_SIGNAL", raising=False)
        # ``run`` edits these in this process: have them restored after the test.
        monkeypatch.setenv("PATH", os.environ["PATH"])
        monkeypatch.delenv("VIRTUAL_ENV", raising=False)
        self.entry = {
            "provider": "github",
            "org": "org",
            "repo": "repo",
            "prefix": "rp",
            "work": {"validate": {"push-main": "true"}},
        }
        gate = {"model": "keys", "carry": {"high_water": True}}
        self.cfg = {
            "managed_repos": [self.entry],
            "work": {"attest": {"keys": [RUST, UNIT]}, "gate": gate},
        }
        self.home = tmp_path / "bh-home"
        self.home.mkdir()
        monkeypatch.setenv("BH_HOME", str(self.home))
        self.write_config()
        host.mint_if_needed()
        resolver = FailClosedResolver(_Backend(), GitTreeDiff())
        monkeypatch.setattr(selective_validation, "impact_resolver", lambda *_a, **_k: resolver)
        monkeypatch.setattr(selective_validation, "catalog_ok", lambda *_a: True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "tag.gpgsign", "false")
        self.before = self.commit(
            {
                "rust.sh": RUST_SH,
                "Cargo.toml": 'version = "0.0.1"\n',
                "crates/lib.rs": "lib",
                "tests/t.py": "0",
            },
            "before the release",
        )
        # The local rust run an earlier landing left behind, then the version bump.
        validation_ledger.record(self.entry, self.before, RUST["cmd"], 0, cfg=self.cfg)
        self.release = self.commit({"Cargo.toml": 'version = "0.0.2"\n'}, "bump")
        self.git("tag", "-a", TAG, "-m", TAG)

    def write_config(self) -> None:
        """This host's config file, as the script reads it."""
        (self.home / "config.yaml").write_text(yaml.safe_dump(self.cfg))

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, files: dict[str, str], message: str) -> str:
        for path, text in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def rust_runs(self) -> int:
        return len(self.runs_file.read_text().split()) if self.runs_file.exists() else 0

    def verdict(self) -> dict | None:
        return validation_ledger.verdict(self.entry, self.release, RUST["cmd"], cfg=self.cfg)

    def gate(self, base: str, head: str, phase: str, **kw) -> list[str]:
        """One boundary's evaluator; returns the key commands it had to run."""
        ran: list[str] = []

        def runner(cmd: str) -> int:
            ran.append(cmd)
            validation_ledger.record(self.entry, head, cmd, 0, cfg=self.cfg)
            return 0

        rc = selective_validation.run(
            self.entry,
            self.cfg,
            base_rev=base,
            head_rev=head,
            phase=phase,
            legacy_cmd="true",
            runner=runner,
            repo_path=str(self.repo),
            **kw,
        )
        assert rc == 0
        return ran


@pytest.fixture(autouse=True)
def _signals():
    held = {s: signal.getsignal(s) for s in script._STOP_SIGNALS}
    yield
    for signum, handler in held.items():
        signal.signal(signum, handler)


@pytest.fixture
def hive(tmp_path, monkeypatch):
    return Hive(tmp_path, monkeypatch)


@pytest.fixture
def spawned(monkeypatch) -> list[tuple[list[str], dict]]:
    """``start``'s detached process, captured instead of started (git still runs for real)."""
    calls: list[tuple[list[str], dict]] = []
    real = subprocess.Popen

    class _Fake:
        pid = 4242

    def popen(argv, *args, **kwargs):
        if str(SCRIPT) not in [str(part) for part in argv]:
            return real(argv, *args, **kwargs)
        calls.append(([str(part) for part in argv], kwargs))
        return _Fake()

    monkeypatch.setattr(script.subprocess, "Popen", popen)
    return calls


def _release_step(hive, spawned) -> int:
    """``just release``'s last line, then the background process it starts, run in-process."""
    assert script.main(["start", TAG, "--hive", "rp"]) == 0
    argv, _ = spawned[-1]
    return script.main(argv[3:])


# ---- the replay of bh-2gk5yt ---------------------------------------------------------------


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_without_a_run_of_the_release_tree_the_first_python_change_runs_rust(hive):
    head = hive.commit({"tests/t.py": "1"}, "a change to one Python test")

    assert RUST["cmd"] in hive.gate(hive.release, head, "check")


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_the_run_of_the_release_tree_is_carried_at_check_submit_merge_and_beyond(hive, spawned):
    assert _release_step(hive, spawned) == 0
    assert hive.rust_runs() == 1
    hive.git("checkout", "-q", "-b", "bead")
    head = hive.commit({"tests/t.py": "1"}, "a change to one Python test")

    for phase in ("check", "submit"):
        assert RUST["cmd"] not in hive.gate(hive.release, head, phase)
    hive.git("checkout", "-q", "main")
    hive.git("merge", "-q", "--no-ff", "-m", "merge", "bead")
    merged = hive.git("rev-parse", "HEAD")
    assert RUST["cmd"] not in hive.gate(hive.release, merged, "merge", main_gate=True)

    # The next bead's base holds only a carry: the high-water root is the release run.
    later = hive.commit({"tests/t.py": "2"}, "the next change")
    assert RUST["cmd"] not in hive.gate(merged, later, "check")
    record = validation_ledger.key_verdict(hive.entry, later, RUST_KEY, cfg=hive.cfg).record
    assert record["source_run_id"] == hive.verdict()["run_id"]
    assert hive.rust_runs() == 1


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_a_change_that_touches_rust_still_runs_it(hive, spawned):
    assert _release_step(hive, spawned) == 0
    head = hive.commit({"crates/lib.rs": "changed"}, "a rust change")

    assert RUST["cmd"] in hive.gate(hive.release, head, "check")


# ---- starting ------------------------------------------------------------------------------


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_start_returns_at_once_with_a_detached_process_and_its_log(hive, spawned, capsys):
    assert script.main(["start", TAG, "--hive", "rp"]) == 0

    argv, kwargs = spawned[0]
    assert argv[3:] == ["run", hive.release, "--hive", "rp"]
    assert kwargs["start_new_session"] is True and kwargs["cwd"] == str(hive.repo)
    log = Path(kwargs["stdout"].name)
    assert log.parent == hive.repo / ".bh" / "release" / "seed-rust"
    out = capsys.readouterr().out
    assert str(log) in out and "kill -TERM -4242" in out
    assert f"did it work? {script.COMMAND} status {TAG}" in out
    assert hive.rust_runs() == 0


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
@pytest.mark.parametrize(("code", "colour"), [(0, "green"), (1, "RED")])
def test_a_local_result_for_the_tree_means_nothing_runs(hive, spawned, capsys, code, colour):
    validation_ledger.record(hive.entry, hive.release, RUST["cmd"], code, cfg=hive.cfg)

    assert script.main(["start", TAG, "--hive", "rp"]) == 0
    assert script.main(["run", TAG, "--hive", "rp"]) == 0

    assert spawned == []
    assert f"already has a {colour} local" in capsys.readouterr().out
    # ``run`` by hand retries a red, never a green.
    assert hive.rust_runs() == (1 if code else 0)


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
@pytest.mark.parametrize(
    ("why", "said"),
    [
        ("mac", "skipped on darwin"),
        ("quiet", "not started"),
        ("bypass", "bypass is on"),
        ("no-key", ""),
        ("legacy", ""),
        ("no-tag", "does not name a commit"),
    ],
)
def test_nothing_starts_where_it_should_not(hive, spawned, capsys, monkeypatch, why, said):
    tag = TAG
    if why == "mac":
        monkeypatch.setattr(script.sys, "platform", "darwin")
    elif why == "quiet":
        monkeypatch.setattr(host_quiesce, "check", lambda _verb: "✗ this host is quiet")
    elif why == "bypass":
        monkeypatch.setattr(validation_bypass, "enabled", lambda *_a: True)
    elif why == "no-key":
        hive.cfg["work"]["attest"]["keys"] = [UNIT]
    elif why == "legacy":
        hive.cfg["work"]["gate"]["model"] = "legacy"
    else:
        tag = "v9.9.9"
    hive.write_config()

    assert script.main(["start", tag, "--hive", "rp"]) == 0

    out = capsys.readouterr().out
    assert spawned == []
    assert said in out if said else out == ""


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_a_failure_to_start_never_fails_the_release(hive, monkeypatch, capsys):
    def boom(*_a, **_k):
        raise OSError("planted")

    monkeypatch.setattr(release, "_resolve", boom)

    assert script.main(["start", TAG, "--hive", "rp"]) == 0
    assert "not started (OSError: planted)" in capsys.readouterr().out


# ---- the run -------------------------------------------------------------------------------


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_a_red_run_is_recorded_and_carries_nothing(hive, spawned, capsys, monkeypatch):
    monkeypatch.setenv("SEED_RC", "3")

    assert _release_step(hive, spawned) == 3

    assert hive.verdict()["exit_code"] == 3
    assert "stays published" in capsys.readouterr().out
    head = hive.commit({"tests/t.py": "1"}, "a Python change")
    assert RUST["cmd"] in hive.gate(hive.release, head, "check")


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_an_interrupted_run_records_nothing_leaves_nothing_and_can_start_again(
    hive, spawned, capsys, monkeypatch
):
    monkeypatch.setattr(os, "getpgrp", lambda: -1)  # never signal the test runner's own group
    monkeypatch.setenv("SEED_SIGNAL", str(os.getpid()))

    assert _release_step(hive, spawned) == 130

    assert "nothing was recorded" in capsys.readouterr().out
    assert (hive.verdict() or {}).get("verdict") == "none"
    assert len(hive.git("worktree", "list").splitlines()) == 1

    monkeypatch.delenv("SEED_SIGNAL")
    assert _release_step(hive, spawned) == 0
    assert hive.verdict()["exit_code"] == 0 and hive.rust_runs() == 2


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_a_stop_takes_the_whole_process_group_down(monkeypatch):
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "getpgrp", os.getpid)
    monkeypatch.setattr(os, "killpg", lambda group, signum: killed.append((group, signum)))

    with pytest.raises(KeyboardInterrupt):
        script._stop(signal.SIGHUP, None)

    assert killed == [(os.getpid(), signal.SIGTERM)]
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_status_answers_did_it_work_and_a_red_can_be_retried(hive, spawned, capsys, monkeypatch):
    status = ["status", TAG, "--hive", "rp"]
    assert script.main(status) == 1
    assert "no current result: never started" in capsys.readouterr().out

    monkeypatch.setenv("SEED_RC", "3")
    assert _release_step(hive, spawned) == 3
    capsys.readouterr()
    assert script.main(status) == 1
    out = capsys.readouterr().out
    assert ": RED" in out and f"retry: {script.COMMAND} run {TAG}" in out

    monkeypatch.delenv("SEED_RC")
    assert script.main(["run", TAG, "--hive", "rp"]) == 0
    capsys.readouterr()
    assert script.main(status) == 0
    assert ": green" in capsys.readouterr().out
    head = hive.commit({"tests/t.py": "1"}, "a Python change")
    assert RUST["cmd"] not in hive.gate(hive.release, head, "check")


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_a_refused_start_says_so_in_the_log(hive, capsys, monkeypatch):
    def refuse(*_a, **_k):
        raise typer.Exit(75)

    monkeypatch.setattr(worktree, "clean_checkout", refuse)

    assert script.main(["run", TAG, "--hive", "rp"]) == 75
    assert "not run (exit 75): nothing was recorded" in capsys.readouterr().out


@pytest.mark.reads_repo(paths=["scripts/release_seed_rust.py"])
def test_the_background_run_and_a_run_by_hand_give_the_key_the_same_environment(
    hive, spawned, monkeypatch
):
    path = os.environ["PATH"]

    def under_uv_run() -> None:
        monkeypatch.setenv("VIRTUAL_ENV", "/planted/.venv")
        monkeypatch.setenv("PATH", f"/planted/.venv/bin{os.pathsep}{path}")

    under_uv_run()
    monkeypatch.setenv("SEED_RC", "1")  # red, so that the run by hand runs again
    assert _release_step(hive, spawned) == 1
    assert "env" not in spawned[0][1]  # the child inherits; ``run`` does the leaving
    under_uv_run()
    assert script.main(["run", TAG, "--hive", "rp"]) == 1

    background, by_hand = Path(f"{hive.runs_file}.env").read_text().splitlines()
    assert background == by_hand
    assert background.startswith("unset|") and "/planted" not in background


# ---- the documented command ----------------------------------------------------------------


@pytest.mark.reads_repo(paths=["justfile", "docs/RELEASE-BUMP.md", "scripts/release_seed_rust.py"])
def test_the_printed_and_documented_command_is_the_one_that_runs():
    docs = (ROOT / "docs" / "RELEASE-BUMP.md").read_text(encoding="utf-8")
    text = " ".join(docs.split())  # a code span may wrap
    for verb in ("start", "status", "run"):
        assert f"`{script.COMMAND} {verb} <tag>`" in text
    # Every mention of the script in the docs is either the file's name or that command.
    assert text.count("release_seed_rust.py") == text.count(script.COMMAND) + 1
    assert f"@{script.COMMAND} start " in (ROOT / "justfile").read_text(encoding="utf-8")
    assert f"{script.COMMAND} start TAG" in (script.__doc__ or "")
    # The file is not executable and imports ``beadhive``: it runs under the locked environment's
    # interpreter, and it is the file the command names.
    *launcher, path = script.COMMAND.split()
    assert launcher == ["uv", "run", "--locked", "python"]
    assert ROOT / path == SCRIPT


# ---- the recipe ----------------------------------------------------------------------------


@pytest.mark.reads_repo(paths=["justfile"])
def test_the_release_recipe_starts_the_run_only_after_the_push_and_cannot_fail(tmp_path):
    import re

    text = (ROOT / "justfile").read_text(encoding="utf-8")
    recipe = text.split('\nrelease tag="" remote="origin":\n', 1)[1].split("\n\n", 1)[0]
    lines = [line.strip() for line in recipe.splitlines()]
    push = next(i for i, line in enumerate(lines) if "scripts/push-main.sh" in line)
    seed = next(i for i, line in enumerate(lines) if "release_seed_rust.py start" in line)
    # `just` stops at the first failing line, so a refused or failed push never gets this far.
    assert seed == len(lines) - 1 > push
    assert not lines[push].startswith("-") and "|| [ $? -ne 5 ]" in lines[push - 1]

    line = re.sub(r"\{\{ if .*? \}\}", "v0.1.1", lines[seed].lstrip("@"))
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\nexit 9\n")
    uv.chmod(0o755)
    res = subprocess.run(
        ["sh", "-c", line],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0 and "the release is published" in res.stdout
