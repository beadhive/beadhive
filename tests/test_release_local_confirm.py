"""``just release``'s local confirm of the GitHub-routed keys (bh-wzlj6i, trust ADR PE.6).

The runs are real clean-checkout runs over a real repository; each key is ``sh key.sh NAME``,
which notes the commit it ran on.  Nothing is pushed or dispatched.
"""

from __future__ import annotations

import importlib.util
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml

from beadhive import (
    config_release,
    host,
    release,
    selective_validation,
    validation_broker_engine,
    validation_bypass,
    validation_ledger,
)
from beadhive.modules.work.application import host_quiesce

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "release_local_confirm.py"
TAG = "v0.0.2"
CONFIRM = ["stateful", "root-composition", "rust"]
# Note the commit, then end as the test planted for this key.  The path is written into the
# script: the side-by-side engine's environment allow-list would drop a variable.
KEY_SH = """echo "$1 $(git rev-parse HEAD)" >> "__RUNS__"
eval "rc=\\${RC_$2:-0}"
[ "$rc" = kill ] && kill -KILL $$
if [ "$rc" = move ]; then git -C "$REPO" commit -q --allow-empty -m moved; exit 0; fi
[ "$rc" = stubborn ] && { trap '' TERM; rc=hang; }
if [ "$rc" = hang ]; then sleep 600 > "$FIFO" & echo up > "$FIFO"; echo go > "$READY"; wait; fi
exit "$rc"
"""


def _load_script():
    spec = importlib.util.spec_from_file_location("release_local_confirm_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


script = _load_script()


def _key(name: str) -> dict:
    return {
        "name": name,
        "cmd": f"sh key.sh {name} {name.replace('-', '_')}",
        "selectors": {"fake": name},
    }


class Hive:
    def __init__(self, tmp_path: Path, monkeypatch):
        self.repo = tmp_path / "ws" / "github" / "org" / "repo"
        self.repo.mkdir(parents=True)
        monkeypatch.chdir(tmp_path)
        self.runs_file = tmp_path / "runs"
        monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
        monkeypatch.setenv("REPO", str(self.repo))
        self.entry = {
            "provider": "github",
            "org": "org",
            "repo": "repo",
            "prefix": "rp",
            "work": {"validate": {"push-main": "true"}},
        }
        keys = [_key(name) for name in [*CONFIRM, "unit"]]
        self.cfg = {
            "managed_repos": [self.entry],
            "work": {
                "attest": {"keys": keys},
                "gate": {"model": "keys"},
                # The runs are real: the outcome must not hang on the host's free disk or
                # memory, or on who holds a host validation slot.
                "validation_disk": {"enabled": False},
                "validation_memory": {"admission_floor": "0"},
                "validation_slots": 0,
            },
        }
        self.home = tmp_path / "bh-home"
        self.home.mkdir()
        monkeypatch.setenv("BH_HOME", str(self.home))
        self.write_config()
        host.mint_if_needed()
        self.git("init", "-q", "-b", "main")
        for name, value in (
            ("user.email", "t@example.com"),
            ("user.name", "t"),
            ("commit.gpgsign", "false"),
            ("tag.gpgsign", "false"),
        ):
            self.git("config", name, value)
        self.parent = self.commit(
            {"key.sh": KEY_SH.replace("__RUNS__", str(self.runs_file)), "Cargo.toml": "1\n"}, "R"
        )
        self.release = self.commit({"Cargo.toml": "2\n"}, "bump")
        self.git("tag", "-a", TAG, "-m", TAG)
        self.setting(CONFIRM)

    def write_config(self) -> None:
        (self.home / "config.yaml").write_text(yaml.safe_dump(self.cfg))

    def setting(self, value) -> None:
        if value is None:
            self.cfg.pop("release", None)
        else:
            self.cfg["release"] = {"local_confirm_keys": value}
        self.write_config()

    def git(self, *args: str) -> str:
        out = subprocess.run(
            ["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True
        )
        return out.stdout.strip()

    def commit(self, files: dict[str, str], message: str) -> str:
        for name, text in files.items():
            (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def record(self, name: str, rc: int = 0) -> None:
        validation_ledger.record(self.entry, self.release, _key(name)["cmd"], rc, cfg=self.cfg)

    def ran(self) -> list[tuple[str, str]]:
        if not self.runs_file.exists():
            return []
        return sorted(tuple(line.split()) for line in self.runs_file.read_text().splitlines())


@pytest.fixture
def hive(tmp_path, monkeypatch):
    for name in [*CONFIRM, "unit"]:
        monkeypatch.delenv(f"RC_{name.replace('-', '_')}", raising=False)
    return Hive(tmp_path, monkeypatch)


def _confirm() -> int:
    return release.release_local_confirm(TAG, "rp")


def test_unset_runs_nothing_and_prints_nothing(hive, capfd):
    hive.setting(None)
    assert _confirm() == 0
    assert script.main([TAG, "--hive", "rp"]) == 0
    assert hive.ran() == []
    assert capfd.readouterr() == ("", "")


def test_the_listed_keys_run_on_the_release_commit_once(hive, capfd):
    assert _confirm() == 0
    assert hive.ran() == sorted((name, hive.release) for name in CONFIRM)  # B, not R, not unit
    assert f"green on {hive.release[:12]}" in capfd.readouterr().out
    assert _confirm() == 0  # a second release attempt reuses every one
    assert len(hive.ran()) == len(CONFIRM)


def test_a_local_green_of_the_release_tree_is_reused_and_a_red_one_runs_again(hive):
    hive.record("stateful")
    hive.record("rust", rc=1)
    assert _confirm() == 0
    assert [name for name, _sha in hive.ran()] == ["root-composition", "rust"]


def test_a_red_key_refuses_and_is_named(hive, monkeypatch, capfd):
    monkeypatch.setenv("RC_root_composition", "1")
    assert _confirm() == release.REFUSED
    err = capfd.readouterr().err
    assert "root-composition (exit 1)" in err
    assert "NOTHING WAS PUSHED" in err


def test_a_run_that_cannot_finish_refuses(hive, monkeypatch, capfd):
    monkeypatch.setenv("RC_stateful", "kill")
    assert _confirm() == release.REFUSED
    assert "stateful" in capfd.readouterr().err


def test_a_quiet_host_refuses_only_when_something_has_to_run(hive, monkeypatch, capfd):
    monkeypatch.setattr(host_quiesce, "check", lambda _verb: "quiet until later")
    assert _confirm() == release.REFUSED
    assert hive.ran() == []
    assert "quiet until later" in capfd.readouterr().err
    for name in CONFIRM:
        hive.record(name)
    assert _confirm() == 0


@pytest.mark.parametrize("value", [["rust", "nope"], ["Rust"]])
def test_a_name_that_is_not_an_attest_key_refuses(hive, value, capfd):
    hive.setting(value)
    assert _confirm() == release.REFUSED
    assert "not an enabled attest key" in capfd.readouterr().err
    assert hive.ran() == []


def test_a_value_that_is_not_a_list_stops_the_release(hive):
    hive.setting("rust")
    with pytest.raises(Exception, match="local_confirm_keys"):
        _confirm()


def test_only_the_host_document_turns_it_on():
    assert config_release.release_local_confirm_keys({}) == ()
    assert config_release.release_local_confirm_keys({"release": {"local_confirm_keys": []}}) == ()
    host_doc = {"release": {"local_confirm_keys": ["rust", "rust"]}}
    assert config_release.release_local_confirm_keys(host_doc) == ("rust",)


def test_the_validation_bypass_skips_it(hive, monkeypatch, capfd):
    monkeypatch.setattr(validation_bypass, "enabled", lambda *_a: True)
    assert _confirm() == 0
    assert hive.ran() == []
    assert "bypass" in capfd.readouterr().out


def test_under_step_2_the_local_only_keys_share_the_gate(hive, monkeypatch):
    monkeypatch.setattr(release, "_release_push_on", lambda *_a: True)
    monkeypatch.setattr(release, "_release_push_local_only", lambda *_a: ("unit", "rust"))
    monkeypatch.setattr(release, "_release_metadata_receipt", lambda *_a: None)
    assert _confirm() == 0
    assert [name for name, _sha in hive.ran()] == ["root-composition", "rust", "stateful", "unit"]


def test_prepare_reuses_what_the_confirm_ran(hive, monkeypatch):
    monkeypatch.setattr(selective_validation, "catalog_ok", lambda *_a: True)
    monkeypatch.setattr(release, "_release_push_on", lambda *_a: True)
    monkeypatch.setattr(release, "_release_push_local_only", lambda *_a: ("unit",))
    monkeypatch.setattr(release, "_release_metadata_receipt", lambda *_a: None)
    assert _confirm() == 0
    ran = hive.ran()
    rc = release._release_push_local(
        hive.entry, hive.cfg, "true", hive.repo, hive.release, only=("unit",)
    )
    assert rc == 0
    assert hive.ran() == ran  # nothing ran a second time


def test_a_local_only_key_the_receipt_carries_is_left_to_prepare(hive, monkeypatch):
    class Receipt:
        def is_unaffected(self, name):
            return True

    monkeypatch.setattr(release, "_release_push_on", lambda *_a: True)
    monkeypatch.setattr(release, "_release_push_local_only", lambda *_a: ("unit",))
    monkeypatch.setattr(release, "_release_metadata_receipt", lambda *_a: Receipt())
    assert _confirm() == 0
    assert [name for name, _sha in hive.ran()] == sorted(CONFIRM)


def test_the_keys_run_as_one_side_by_side_group_under_the_local_engine(hive, monkeypatch):
    groups = []

    def side_by_side(engine, runner, keys, costs, **kwargs):
        groups.append([key.name for key in keys])
        for key in keys:
            kwargs["on_result"](key.name, runner.run_key(key.cmd, None), 0.0)
        return type("Result", (), {"fallback": ()})()

    monkeypatch.setattr(selective_validation, "_side_by_side_engine", lambda *_a: object())
    monkeypatch.setattr(selective_validation, "_run_side_by_side", side_by_side)
    assert _confirm() == 0
    assert groups == [CONFIRM]
    assert len(hive.ran()) == len(CONFIRM)


def test_after_the_confirm_the_rust_run_after_the_push_has_nothing_to_do(hive, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "seed_for_confirm", ROOT / "scripts" / "release_seed_rust.py"
    )
    seed = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = seed
    spec.loader.exec_module(seed)
    monkeypatch.setattr(selective_validation, "catalog_ok", lambda *_a: True)
    assert _confirm() == 0
    found, why = seed.target(TAG, "rp", retry_red=True)
    assert found is None
    assert "already has a green" in why


def test_a_refused_confirm_ends_the_release_lane(hive, monkeypatch):
    ended = []
    monkeypatch.setattr(release, "lane_end", lambda sha, **_k: ended.append(sha))
    release.release_local_confirm_abandoned(TAG, "rp")
    assert ended == [hive.release]
    monkeypatch.setattr(script, "supervise", lambda _argv: 130)
    assert script.main([TAG, "--hive", "rp"]) == 130
    assert ended == [hive.release] * 2


# ---- nothing left running ----------------------------------------------------------------

# A child that leaves a grandchild holding a FIFO open: EOF on the FIFO means it is gone.
_TREE = 'sleep 600 > "$1" & echo up > "$1"; {end}'


def _fifo_reader(path: Path) -> tuple[threading.Thread, list[str]]:
    os.mkfifo(path)
    seen: list[str] = []

    def read() -> None:
        with open(path) as fifo:
            seen.append(fifo.readline())  # the child is up
            seen.append(fifo.read())  # every writer has closed

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return thread, seen


def test_a_failed_run_leaves_nothing_of_its_group(tmp_path):
    fifo = tmp_path / "fifo"
    thread, seen = _fifo_reader(fifo)
    argv = ["sh", "-c", _TREE.format(end="exit 3"), "sh", str(fifo)]
    assert script.supervise(argv) == 3
    thread.join(timeout=60)
    assert not thread.is_alive()
    assert seen == ["up\n", ""]


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_an_interrupted_confirm_leaves_nothing_of_its_group(tmp_path, sig):
    fifo = tmp_path / "fifo"
    thread, seen = _fifo_reader(fifo)
    ready = tmp_path / "ready"
    os.mkfifo(ready)

    def interrupt() -> None:
        ready.read_text()  # the grandchild is up
        signal.pthread_kill(threading.main_thread().ident, sig)

    threading.Thread(target=interrupt, daemon=True).start()
    body = 'sleep 600 > "$1" & echo up > "$1"; echo go > "$2"; wait'
    assert script.supervise(["sh", "-c", body, "sh", str(fifo), str(ready)]) == 128 + sig
    thread.join(timeout=60)
    assert not thread.is_alive()
    assert seen == ["up\n", ""]


@pytest.mark.reads_repo(paths=["**"])
def test_interrupting_the_real_script_stops_the_key_and_records_no_green(
    hive, tmp_path, monkeypatch
):
    hive.setting(["stateful", "rust"])
    fifo = tmp_path / "fifo"
    thread, seen = _fifo_reader(fifo)
    ready = tmp_path / "ready"
    os.mkfifo(ready)
    monkeypatch.setenv("FIFO", str(fifo))
    monkeypatch.setenv("READY", str(ready))
    monkeypatch.setenv("RC_stateful", "hang")
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), TAG, "--hive", "rp"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready.read_text()  # the key is running
        proc.send_signal(signal.SIGTERM)
        _out, err = proc.communicate(timeout=120)
    finally:
        proc.kill()
    assert proc.returncode == 128 + signal.SIGTERM, err
    assert "NOTHING WAS PUSHED" in err
    thread.join(timeout=60)
    assert not thread.is_alive()  # nothing of the key's tree is left
    assert seen == ["up\n", ""]
    cmd = _key("stateful")["cmd"]
    held = validation_ledger.verdict(hive.entry, hive.release, cmd, cfg=hive.cfg)
    assert held["verdict"] == "none"  # interrupted: no result
    assert [name for name, _sha in hive.ran()] == ["stateful"]  # the next key never started
    assert "verify-" not in hive.git("worktree", "list")


def _plant_host(tmp_path: Path, monkeypatch, cpus: int, memory_gib: int) -> None:
    """The local engine reads this host instead of the real one (its ``MeminfoAvailability``)."""
    meminfo = tmp_path / "meminfo"
    kib = memory_gib * 1024 * 1024
    meminfo.write_text(f"MemTotal: {kib} kB\nMemAvailable: {kib} kB\n")
    real = validation_broker_engine.MeminfoAvailability
    monkeypatch.setattr(
        validation_broker_engine,
        "MeminfoAvailability",
        lambda: real(meminfo, cpu_count=lambda: cpus),
    )


@pytest.mark.reads_repo(paths=["scripts/isolation-profiles.toml"])
@pytest.mark.parametrize(("cpus", "memory_gib"), [(4, 16), (32, 47)], ids=["runner", "factory"])
def test_the_real_local_engine_runs_the_group(hive, tmp_path, monkeypatch, capfd, cpus, memory_gib):
    _plant_host(tmp_path, monkeypatch, cpus, memory_gib)
    (hive.repo / "scripts").mkdir()
    profiles = (ROOT / "scripts" / "isolation-profiles.toml").read_text()
    hive.release = hive.commit({"scripts/isolation-profiles.toml": profiles}, "profiles")
    hive.git("tag", "-f", "-a", TAG, "-m", TAG)
    # Keys this small fit any host.  The real keys' reservations (``stateful``: 8 CPUs) do not
    # fit a small runner, where the engine rightly leaves them to the sequential path.
    small = {"cpu_min": 1, "cpu_max": 1, "memory_mb": 64}
    for key in hive.cfg["work"]["attest"]["keys"]:
        key["resources"] = small
    hive.cfg["work"]["validation_broker"] = {"engine": "local", "setup": []}
    hive.write_config()
    assert _confirm() == 0
    assert hive.ran() == sorted((name, hive.release) for name in CONFIRM)
    said = capfd.readouterr()
    assert f"running {len(CONFIRM)} key(s) side by side" in said.out
    assert "fall back" not in said.err  # it did run as one group


@pytest.mark.reads_repo(paths=["**"])
def test_killing_the_recipes_group_takes_the_keys_down(hive, tmp_path, monkeypatch):
    hive.setting(["stateful"])
    fifo = tmp_path / "fifo"
    thread, seen = _fifo_reader(fifo)
    ready = tmp_path / "ready"
    os.mkfifo(ready)
    monkeypatch.setenv("FIFO", str(fifo))
    monkeypatch.setenv("READY", str(ready))
    monkeypatch.setenv("RC_stateful", "stubborn")  # ignores SIGTERM
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), TAG, "--hive", "rp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        ready.read_text()
        os.killpg(proc.pid, signal.SIGKILL)
    finally:
        proc.wait(timeout=60)
    thread.join(timeout=120)
    assert not thread.is_alive()
    assert seen == ["up\n", ""]


def test_a_stop_while_the_child_is_starting_does_not_lose_it(tmp_path, monkeypatch):
    fifo = tmp_path / "fifo"
    thread, seen = _fifo_reader(fifo)
    ready = tmp_path / "ready"
    os.mkfifo(ready)
    real = subprocess.Popen

    def popen(*args, **kwargs):
        child = real(*args, **kwargs)
        ready.read_text()  # the grandchild is up
        signal.raise_signal(signal.SIGTERM)  # before the caller holds the child
        return child

    monkeypatch.setattr(script.subprocess, "Popen", popen)
    body = 'sleep 600 > "$1" & echo up > "$1"; echo go > "$2"; wait'
    argv = ["sh", "-c", body, "sh", str(fifo), str(ready)]
    assert script.supervise(argv) == 128 + signal.SIGTERM
    thread.join(timeout=60)
    assert not thread.is_alive()
    assert seen == ["up\n", ""]


def test_main_moving_during_the_runs_refuses(hive, monkeypatch, capfd):
    hive.setting(["rust"])
    monkeypatch.setenv("RC_rust", "move")
    assert _confirm() == release.REFUSED
    assert "is not the tip of main" in capfd.readouterr().err


def test_the_recheck_refuses_a_moved_main_and_runs_nothing(hive, capfd):
    assert _confirm() == 0
    ran = hive.ran()
    capfd.readouterr()
    assert script.main([TAG, "--hive", "rp", "--recheck"]) == 0
    assert capfd.readouterr() == ("", "")
    hive.commit({"Cargo.toml": "3\n"}, "a later landing")
    assert script.main([TAG, "--hive", "rp", "--recheck"]) == release.REFUSED
    assert "NOTHING WAS PUSHED" in capfd.readouterr().err
    assert hive.ran() == ran
    hive.setting(None)
    assert script.main([TAG, "--hive", "rp", "--recheck"]) == 0


def test_the_recheck_refuses_a_key_without_a_green(hive, capfd):
    assert release.release_local_confirm_recheck(TAG, "rp") == release.REFUSED
    assert "no local green for stateful" in capfd.readouterr().err


@pytest.mark.parametrize(("error", "code"), [(KeyboardInterrupt, 130), (ValueError, 1)])
def test_an_early_stop_or_unreadable_config_refuses_and_ends_the_lane(
    hive, monkeypatch, capfd, error, code
):
    def broken(*_args, **_kwargs):
        raise error("broken")

    ended = []
    monkeypatch.setattr(release, "lane_end", lambda sha, **_k: ended.append(sha))
    monkeypatch.setattr(config_release, "release_local_confirm_keys", broken)
    assert script.main([TAG, "--hive", "rp"]) == code
    err = capfd.readouterr().err
    assert "NOTHING WAS PUSHED" in err
    assert "reuses the keys already green" in err
    assert "Traceback" not in err
    assert ended == [hive.release]


@pytest.mark.reads_repo(paths=["justfile"])
def test_the_push_line_rechecks_just_before_the_push():
    lines, _confirm_at = _confirm_line()
    push = next(line for line in lines if "push-main.sh" in line)
    before = push.split("./scripts/push-main.sh")[0]
    assert before.rstrip().endswith("--recheck &&")


# ---- the recipe ---------------------------------------------------------------------------


def _confirm_line() -> tuple[list[str], int]:
    text = (ROOT / "justfile").read_text(encoding="utf-8")
    recipe = text.split('\nrelease tag="" remote="origin":\n', 1)[1].split("\n\n", 1)[0]
    lines = [line.strip() for line in recipe.splitlines()]
    return lines, next(i for i, line in enumerate(lines) if "release_local_confirm.py" in line)


@pytest.mark.reads_repo(paths=["justfile"])
def test_the_recipe_confirms_after_the_bump_gate_and_before_the_push():
    lines, confirm = _confirm_line()
    assert lines.index("@just _await-bump-gate") < confirm
    assert confirm < next(i for i, line in enumerate(lines) if "release_push_gate.py" in line)
    assert confirm < next(i for i, line in enumerate(lines) if "push-main.sh" in line)


@pytest.mark.reads_repo(paths=["justfile"])
@pytest.mark.parametrize(("code", "goes_on"), [(0, True), (1, False), (2, False), (130, False)])
def test_any_failure_of_the_confirm_stops_the_release(tmp_path, code, goes_on):
    lines, confirm = _confirm_line()
    line = re.sub(r"\{\{.*?\}\}", TAG, lines[confirm].lstrip("@"))
    stub = tmp_path / "uv"
    stub.write_text(f"#!/bin/sh\nexit {code}\n")
    stub.chmod(0o755)
    res = subprocess.run(
        ["sh", "-c", line], cwd=tmp_path, env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, check=False
    )
    assert (res.returncode == 0) is goes_on
