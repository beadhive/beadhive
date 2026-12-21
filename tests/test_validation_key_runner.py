"""The clean-checkout key runner and the shared checkout its keys run in (bh-qhrl6).

Real git and the real validation records for the shared-checkout run (the verdict a key records
must be exactly the one a sequential run records); the broker is the package's in-memory fake
and every setup command goes through a fake :data:`SetupRunner`, so nothing here runs ``uv``.

The key environment. On the local engine the key runner builds every unfenced step's environment
from the isolation port's ``gate`` profile, read from the checkout's own profile file, and fails
closed without it (bh-07a74z); the port applies the same profile to the fenced command on both
engines (bh-6lzzdj). The slots engine's unfenced steps still inherit the parent's whole
environment, pinned below. The last sections prove all of that with planted dummy credentials,
through the real front door and a real probe key, pin the ``gate`` allow-list as a superset of
what a local-engine key received before bh-6lzzdj, and fail if a second hand-kept allow-list
appears in the validation modules. Planted dummies only; the probes report variable NAMES only.
"""

from __future__ import annotations

import ast
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import isolation

from beadhive import host, validation_admission, validation_ledger, worktree, worktree_verify
from beadhive.validation_broker_engine import ENGINE_ENV
from beadhive.validation_key_runner import (
    CheckoutKeyRunner,
    KeyEnvironmentUnavailable,
    gate_allow_list,
    key_environ,
)
from beadhive.validation_side_by_side import GroupKey
from beadhive_validation_broker import Capacity, Grant, InMemoryBroker, Reservation
from beadhive_validation_broker.contract import ManualClock
from harness.gate_profile import write_gate_profile
from harness.isolation_probe import (
    ADAPTERS,
    ISOLATE,
    REPO,
    require,
    run_probe,
    without_git_redirects,
)

GENEROUS = 10.0
_CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


@pytest.fixture(autouse=True)
def _host():
    host.mint_if_needed()


def _git(*args, cwd) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=_CLEAN_ENV
    ).stdout.strip()


@pytest.fixture
def hive(tmp_path, monkeypatch):
    repo = tmp_path / "ws" / "github" / "myorg" / "myrepo"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    _git("config", "commit.gpgsign", "false", cwd=repo)
    (repo / "f.txt").write_text("hi")
    write_gate_profile(repo)  # the local engine's key runner fails closed without one
    _git("add", "f.txt", "scripts", cwd=repo)
    _git("commit", "-qm", "init", cwd=repo)
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("BH_WORKTREES", str(tmp_path / "wts"))
    monkeypatch.delenv(ENGINE_ENV, raising=False)
    entry = {"provider": "github", "org": "myorg", "repo": "myrepo", "prefix": "mr"}
    return SimpleNamespace(
        repo=repo,
        entry=entry,
        cfg={"managed_repos": [entry]},
        sha=_git("rev-parse", "HEAD", cwd=repo),
    )


def _grant(cpus: int = 3, root: str | None = None) -> Grant:
    return Grant("lease-1", "gate/a", Capacity(cpus, 1 << 30, {"dolt-servers": 2}), root=root)


# ---- clean_checkout(shared=...) -------------------------------------------------------------


def test_a_shared_checkout_key_records_exactly_the_verdict_a_sequential_run_does(
    hive, tmp_path, monkeypatch
) -> None:
    shared_dir = tmp_path / "shared"
    _git("worktree", "add", "--detach", str(shared_dir), "main", cwd=hive.repo)
    out = tmp_path / "out.txt"
    cmd = 'sh -c \'pwd > "$OUT"; echo "$BH_GRANT_CPUS" >> "$OUT"; test ! -e flagged.marker\''
    env = {**key_environ(_grant(cpus=3), gate_allow_list(hive.repo)), "OUT": str(out)}
    cfg = {**hive.cfg, "worktrees": {"init": [{"run": "touch flagged.marker", "verify": True}]}}
    monkeypatch.setattr(
        validation_admission,
        "host_slot",
        lambda *_a, **_k: pytest.fail("a shared-checkout key is admitted by its grant"),
    )

    rc = worktree.clean_checkout(
        hive.entry,
        "main",
        cmd,
        cfg=cfg,
        reuse=True,
        bead="mr-1",
        phase="merge",
        shared=worktree_verify.SharedCheckout(shared_dir, env),
    )

    assert rc == 0
    ran_in, cpus = out.read_text().split()
    assert Path(ran_in).resolve() == shared_dir.resolve()  # the shared checkout, no verify dir
    assert cpus == "3"  # the grant environment reached the key
    assert shared_dir.is_dir()  # its owner, not the key, removes it
    assert not (shared_dir / "flagged.marker").exists()  # init rules ran once, in setup
    runs = [
        json.loads(p.read_text())
        for p in (hive.repo / ".git/bh/validation/runs").glob("*/manifest.json")
    ]
    assert len(runs) == 1
    run = runs[0]
    assert (run["bead"], run["phase"], run["branch"], run["verdict"]) == (
        "mr-1",
        "merge",
        "main",
        "green",
    )
    assert run["command_hash"] == validation_ledger.cmd_hash(cmd)  # the grant is never hashed
    assert validation_ledger.green_verdict(hive.entry, "main", cmd, cfg=cfg) is not None
    parent = worktree.wt_dir(hive.entry, "x").parent
    assert not list(parent.glob(f"{worktree.VERIFY_LEAF_PREFIX}*"))


def _spawned_env(hive, monkeypatch, cfg, **kwargs) -> dict:
    """The environment ``clean_checkout`` hands the validation command (its ``run`` is faked)."""
    seen = []

    class _Done:
        returncode = 0

    def fake_run(cmd, **kw):
        seen.append((list(cmd), kw))
        return _Done()

    monkeypatch.setattr(worktree, "run", fake_run)
    cmd = "just check-all-native"
    assert worktree.clean_checkout(hive.entry, "main", cmd, cfg=cfg, **kwargs) == 0
    (validation,) = [kw for cmd, kw in seen if cmd[:1] != ["git"]]
    return validation["env"]


def test_engine_local_in_config_reaches_the_validation_command(hive, monkeypatch) -> None:
    cfg = {**hive.cfg, "work": {"validation_broker": {"engine": "local"}}}
    assert _spawned_env(hive, monkeypatch, cfg)[ENGINE_ENV] == "local"


@pytest.mark.parametrize(
    "broker", [None, {"engine": "slots"}, {"engine": "bogus"}], ids=["unset", "slots", "invalid"]
)
def test_engine_slots_leaves_the_validation_environment_unchanged(
    hive, monkeypatch, broker
) -> None:
    cfg = {**hive.cfg, **({"work": {"validation_broker": broker}} if broker else {})}
    assert ENGINE_ENV not in _spawned_env(hive, monkeypatch, cfg)


# ---- CheckoutKeyRunner: the drop-in runner ---------------------------------------------------


class _RecordingWorktree:
    def __init__(self, rc=0, script=None):
        self.calls: list[tuple] = []
        self.rc = rc
        self.script = script
        self.lock = threading.Lock()

    def clean_checkout(self, entry, ref, cmd, **kwargs):
        with self.lock:
            self.calls.append((entry, ref, cmd, kwargs))
        if self.script is not None:
            return self.script(cmd, kwargs)
        return self.rc


def test_calling_the_runner_is_the_lambda_it_replaces() -> None:
    fake = _RecordingWorktree(rc=3)
    runner = CheckoutKeyRunner(fake, {"repo": "r"}, "main", cfg={"c": 1}, reuse=True, phase="merge")
    assert runner("just attest-unit") == 3
    assert fake.calls == [
        (
            {"repo": "r"},
            "main",
            "just attest-unit",
            {"cfg": {"c": 1}, "reuse": True, "phase": "merge"},
        )
    ]


def test_without_caller_kwargs_none_are_invented() -> None:
    fake = _RecordingWorktree()
    CheckoutKeyRunner(fake, {}, "sha", reuse=True)("just x")
    assert fake.calls[0][3] == {"reuse": True}


def test_a_refused_command_answers_one_without_running() -> None:
    fake = _RecordingWorktree()
    runner = CheckoutKeyRunner(fake, {}, "rev", refuse="just check-all-native", reuse=True)
    assert runner(" just check-all-native ") == 1
    assert runner("just attest-unit") == 0
    assert [call[2] for call in fake.calls] == ["just attest-unit"]


# ---- CheckoutKeyRunner.run_group: one shared checkout, one setup job -------------------------


def _keys(*names, cpu=2):
    return [
        GroupKey(name, f"just attest-{name}", Reservation(cpu, cpu, 1 << 20), 1.0) for name in names
    ]


def _run_group(runner, keys, broker=None):
    reported = []
    warnings: list[str] = []
    result = runner.run_group(
        broker or InMemoryBroker(Capacity(64, 1 << 40, {"dolt-servers": 28}), ManualClock()),
        keys,
        report=reported.append,
        warn=warnings.append,
    )
    return result, reported, warnings


@pytest.mark.parametrize(
    ("release_env", "expected"),
    [(None, "MERGE_LAND"), ("1", "CRITICAL_PATH"), ("no", "MERGE_LAND")],
)
def test_run_group_reads_the_release_env_for_its_priority_class(
    hive, monkeypatch, release_env, expected
) -> None:
    """bh-2kptjs: the finish/attest/push-main call site passes the process env to the class."""
    from beadhive import validation_side_by_side as sbs

    seen: dict = {}

    def capture(*_args, **kwargs):
        seen.update(kwargs)
        return sbs.GroupResult()

    monkeypatch.setattr(sbs, "run_group", capture)
    if release_env is None:
        monkeypatch.delenv("BH_VALIDATION_RELEASE", raising=False)
    else:
        monkeypatch.setenv("BH_VALIDATION_RELEASE", release_env)
    runner = CheckoutKeyRunner(
        _RecordingWorktree(), hive.entry, "main", cfg=hive.cfg, reuse=True, phase="merge"
    )
    _run_group(runner, _keys("a"))
    assert seen["priority"] is getattr(sbs.PriorityClass, expected)


class _RootedBroker(InMemoryBroker):
    """The in-memory fake, placing every grant on one execution root (as the local engine does)."""

    def __init__(self, root: str):
        super().__init__(Capacity(64, 1 << 40), ManualClock())
        self.root = root

    def wait_grant(self, handle, timeout=None):
        grant = super().wait_grant(handle, timeout)
        return Grant(grant.lease_id, grant.job_id, grant.amounts, root=self.root)


def test_keys_share_one_checkout_in_the_granted_root_after_one_setup_job(
    hive, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "leaked-venv"))
    root = tmp_path / "root"
    root.mkdir()
    events: list[str] = []
    rendezvous = threading.Barrier(3, timeout=GENEROUS)

    def script(cmd, kwargs):
        events.append(f"key {cmd}")
        rendezvous.wait()  # all three keys run at once
        return 1 if cmd == "just attest-b" else 0

    def setup(command, cwd, env):
        events.append(f"setup {command}")
        assert (Path(cwd) / "f.txt").read_text() == "hi"  # the exact tree is already there
        return 0

    fake = _RecordingWorktree(script=script)
    runner = CheckoutKeyRunner(
        fake, hive.entry, "main", setup_runner=setup, cfg=hive.cfg, reuse=True, phase="merge"
    )
    result, reported, warnings = _run_group(runner, _keys("a", "b", "c"), _RootedBroker(str(root)))

    assert {o.name: o.rc for o in result.outcomes.values()} == {"a": 0, "b": 1, "c": 0}
    assert events[0] == "setup uv sync --all-packages --inexact"  # the default setup, once
    assert sorted(events[1:]) == ["key just attest-a", "key just attest-b", "key just attest-c"]
    checkouts = {call[3]["shared"].path for call in fake.calls}
    assert len(checkouts) == 1  # ONE shared checkout
    (checkout,) = checkouts
    assert root.resolve() in checkout.parents  # inside the granted root
    for _entry, ref, cmd, kwargs in fake.calls:
        assert ref == "main" and cmd.startswith("just attest-")  # the key's own command
        assert {k: kwargs[k] for k in ("cfg", "reuse", "phase")} == {
            "cfg": hive.cfg,
            "reuse": True,
            "phase": "merge",
        }
        env = kwargs["shared"].env
        assert env["BH_GRANT_CPUS"] == "2" and env["BH_GRANT_ROOT"] == str(root)
        assert Path(env["TMPDIR"]).resolve().is_relative_to(root.resolve())
        assert env["NO_COLOR"] == "1" and env["OTEL_SDK_DISABLED"] == "true"
        # The gate allow-list applies to the unfenced steps too (bh-07a74z): a leaked VIRTUAL_ENV
        # broke three keys in the sizing campaign.
        assert "VIRTUAL_ENV" not in env
    assert not checkout.exists()  # removed when the group finished
    assert warnings == []


def test_without_roots_the_keys_share_one_checkout_in_todays_location(
    hive, tmp_path, monkeypatch
) -> None:
    made: list[tuple] = []

    @contextmanager
    def shared_verify(entry, branch, label):
        path = tmp_path / "verify-main-abc123"
        path.mkdir()
        write_gate_profile(path)
        made.append((branch, label))
        yield path

    monkeypatch.setattr(worktree_verify, "impl_shared_verify_checkout", shared_verify)
    fake = _RecordingWorktree()
    runner = CheckoutKeyRunner(fake, hive.entry, "main", setup_runner=lambda *_a: 0, cfg=hive.cfg)
    result, _, _ = _run_group(runner, _keys("a", "b"))

    assert {o.rc for o in result.outcomes.values()} == {0}
    assert len(made) == 1 and made[0][0] == "main"
    assert {call[3]["shared"].path for call in fake.calls} == {tmp_path / "verify-main-abc123"}


def test_a_failing_setup_command_sends_every_key_to_the_slots_path(
    hive, tmp_path, monkeypatch
) -> None:
    @contextmanager
    def shared_verify(entry, branch, label):
        yield tmp_path

    write_gate_profile(tmp_path)
    monkeypatch.setattr(worktree_verify, "impl_shared_verify_checkout", shared_verify)
    fake = _RecordingWorktree()
    runner = CheckoutKeyRunner(fake, hive.entry, "main", setup_runner=lambda *_a: 2, cfg=hive.cfg)
    result, reported, warnings = _run_group(runner, _keys("a", "b"))

    assert list(result.fallback) == ["a", "b"]
    assert "setup `uv sync --all-packages --inexact` exited 2" in result.fallback["a"]
    assert fake.calls == [] and reported == []
    assert len(warnings) == 1


def test_configured_setup_commands_replace_the_default(hive, tmp_path, monkeypatch) -> None:
    @contextmanager
    def shared_verify(entry, branch, label):
        yield tmp_path

    write_gate_profile(tmp_path)
    monkeypatch.setattr(worktree_verify, "impl_shared_verify_checkout", shared_verify)
    ran: list[str] = []
    cfg = {**hive.cfg, "work": {"validation_broker": {"setup": ["mise trust", "uv sync"]}}}
    runner = CheckoutKeyRunner(
        _RecordingWorktree(),
        hive.entry,
        "main",
        setup_runner=lambda c, *_a: ran.append(c) or 0,
        cfg=cfg,
    )
    _run_group(runner, _keys("a"))
    assert ran == ["mise trust", "uv sync"]


# ---- the fence is the env boundary on both engines (bh-6lzzdj) -------------------------------

# Planted dummies only, never a real credential. Two names outside the allow-list (one shaped like
# a cloud credential) and allow-listed names that must still cross the fence.
PLANTED_DUMMY = "ISOLATE_PLANTED_DUMMY_TOKEN"
PLANTED_CREDENTIAL_SHAPED = "AWS_SECRET_ACCESS_KEY"
DUMMY_VALUE = "dummy-not-a-secret"
PLANTED_ALLOWED = {
    "BH_ISOLATE_PLANTED_ALLOWED": DUMMY_VALUE,
    "BH_DOLT_SLOTS": "12",
    "GIT_AUTHOR_NAME": "isolation-test",
    "GIT_AUTHOR_EMAIL": "isolation-test@test.invalid",
    "SSH_AUTH_SOCK": "/nonexistent/agent.sock",
}
# bh's own fixed credential names: inside the BH_ prefix the allow-list passes, so the gate profile
# removes each by name (unset_env). Planted with the dummy value below, never a real one.
BH_CREDENTIAL_NAMES = frozenset(
    {
        "BH_ACTIVITY_PUBLISH_BAML_TOKEN",
        "BH_ACTIVITY_PUBLISH_BEADHIVE_TOKEN",
        "BH_ACTIVITY_PUBLISH_HITCH_TOKEN",
        "BH_FORWARD_NEW_PASSWORD",
        "BH_FORWARD_PASSWORD",
        "BH_HQ_OPERATOR_KEY",
        "BH_STAGED_HQ_CLIENT_KEY",
        "BH_STAGED_HQ_SIGNING_KEY",
    }
)

# What a key's environment could hold under the local engine before bh-6lzzdj: the old
# validation_reservations allow-list (ENV_ALLOW_NAMES / ENV_ALLOW_PREFIXES), the old key_environ
# passthrough (BH_*, GIT_*, ssh-agent) and its NO_COLOR / OTEL_SDK_DISABLED, and what the justfile
# sets between that environment and the fence (an exported PYTEST_XDIST_AUTO_NUM_WORKERS, the
# oracle recipes' PYTHONPATH). Frozen here on purpose: the gate profile may grow, never shrink
# below this without a decision recorded in its unset_env.
LOCAL_ENGINE_NAMES_BEFORE = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "TERM",
    "TZ",
    "TMPDIR",
    "CI",
    "SSH_AUTH_SOCK",
    "SSH_AGENT_PID",
    "NO_COLOR",
    "OTEL_SDK_DISABLED",
    "PYTEST_XDIST_AUTO_NUM_WORKERS",
    "PYTHONPATH",
)
LOCAL_ENGINE_PREFIXES_BEFORE = ("LC_", "UV_", "XDG_", "BH_TEST_", "BH_HERMETIC", "BH_", "GIT_")
# Deliberately removed although the old policy passed them: the caller's fail-fast opt-in
# (bh-c23lc), uv's publish credentials (no fenced lane publishes) and bh's own credentials (no
# fenced lane reads one; a test that needs one plants a dummy itself).
DELIBERATELY_UNSET = {
    "BH_VALIDATION_FAIL_FAST",
    "UV_PUBLISH_PASSWORD",
    "UV_PUBLISH_TOKEN",
} | BH_CREDENTIAL_NAMES


REPO_PROFILE = REPO / "scripts" / "isolation-profiles.toml"
# Planted dummies the gate allow-list must pass (a locale and a uv setting besides the bh, git
# identity and ssh-agent names above), and uv's publish token, which its UV_ prefix would pass
# but unset_env removes by name.
PLANTED_LOCALE_AND_UV = {"LC_ALL": "C.UTF-8", "UV_CACHE_DIR": "/nonexistent/uv-cache"}
PLANTED_UNSET = "UV_PUBLISH_TOKEN"


def _plant_parent(monkeypatch) -> None:
    """Every planted name, outside and inside the allow-list, in the parent's environment."""
    monkeypatch.setenv(PLANTED_DUMMY, DUMMY_VALUE)
    monkeypatch.setenv(PLANTED_CREDENTIAL_SHAPED, DUMMY_VALUE)
    monkeypatch.setenv(PLANTED_UNSET, DUMMY_VALUE)
    monkeypatch.setenv("VIRTUAL_ENV", "/leaked/venv")
    for name in BH_CREDENTIAL_NAMES:
        monkeypatch.setenv(name, DUMMY_VALUE)
    for name, value in {**PLANTED_ALLOWED, **PLANTED_LOCALE_AND_UV}.items():
        monkeypatch.setenv(name, value)


def _commit_repo_gate_profile(hive) -> None:
    """Replace the hive's synthetic profile with this repository's real one, committed, so a
    checkout of ``main`` carries the real allow-list (the caller declares ``reads_repo``)."""
    shutil.copyfile(REPO_PROFILE, hive.repo / "scripts" / "isolation-profiles.toml")
    _git("add", "scripts", cwd=hive.repo)
    _git("commit", "-qm", "the real gate profile", cwd=hive.repo)


@pytest.mark.reads_repo(paths=["scripts/isolation-profiles.toml"])
def test_a_local_engine_key_gets_the_gate_allow_list_and_only_its_own_grant(monkeypatch) -> None:
    """``key_environ`` filters the parent through the real ``gate`` profile, then adds the grant:
    the stale grant and the engine selector never survive, the run directory's overlay and the
    telemetry/colour neutrality come last."""
    _plant_parent(monkeypatch)
    monkeypatch.setenv("BH_TEST_TIMEOUT_SECONDS", "2400")
    monkeypatch.setenv("GIT_WORKSPACE", "/srv/ws")
    monkeypatch.setenv("BH_GRANT_CPUS", "99")  # stale, from an enclosing grant
    monkeypatch.setenv("BH_GRANT_DOLT_SERVERS", "99")
    monkeypatch.setenv("BH_VALIDATION_LEASE", "stale-lease")
    monkeypatch.setenv("BH_VALIDATION_FAIL_FAST", "1")
    monkeypatch.setenv(ENGINE_ENV, "local")

    env = key_environ(_grant(cpus=3), gate_allow_list(REPO), {"TMPDIR": "/run/dir/tmp"})

    assert env["BH_DOLT_SLOTS"] == "12" and env["BH_TEST_TIMEOUT_SECONDS"] == "2400"
    assert env["GIT_WORKSPACE"] == "/srv/ws" and env["SSH_AUTH_SOCK"] == "/nonexistent/agent.sock"
    assert {"LC_ALL", "UV_CACHE_DIR", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL"} <= set(env)
    assert env["BH_GRANT_CPUS"] == "3" and env["BH_GRANT_DOLT_SERVERS"] == "2"
    assert env["BH_VALIDATION_LEASE"] == "lease-1"
    assert ENGINE_ENV not in env  # keys never choose an engine
    assert env["TMPDIR"] == "/run/dir/tmp"
    assert env["NO_COLOR"] == "1" and env["OTEL_SDK_DISABLED"] == "true"
    outside = {PLANTED_DUMMY, PLANTED_CREDENTIAL_SHAPED, "VIRTUAL_ENV"}
    assert sorted(outside & set(env)) == [], "a name outside the allow-list reached the key"
    removed = {PLANTED_UNSET, "BH_VALIDATION_FAIL_FAST"} | BH_CREDENTIAL_NAMES
    assert sorted(removed & set(env)) == [], "an unset_env name reached the key"
    assert DUMMY_VALUE not in {env[name] for name in env if name not in PLANTED_ALLOWED}


def _gate_profile() -> isolation.IsolationProfile:
    return isolation.load_profiles(ISOLATE.parent / "isolation-profiles.toml")["gate"]


@pytest.mark.reads_repo(paths=["scripts/isolation-profiles.toml"])
def test_the_fence_allow_list_covers_what_a_local_engine_key_used_to_get() -> None:
    """The drift guard. The allow-list has one home, the gate profile; no lane may lose a variable
    it received before the allow-list moved there (a dropped one would only fail at molecule
    finish, where the stateful and demo lanes run)."""
    gate = _gate_profile()
    sample = {name: "x" for name in LOCAL_ENGINE_NAMES_BEFORE}
    sample.update({f"{prefix}SAMPLE": "x" for prefix in LOCAL_ENGINE_PREFIXES_BEFORE})

    passed = isolation.apply_env_policy(gate, sample)

    assert sorted(set(sample) - set(passed)) == []
    assert set(gate.unset_env) == DELIBERATELY_UNSET


def _local_engine_key_env(hive, tmp_path, monkeypatch) -> dict:
    """The environment the local engine hands one key: ``run_group`` builds it (on a rooted grant,
    with the run directory's overlay) and ``clean_checkout(shared=...)`` launches the command."""
    root = tmp_path / "root"
    root.mkdir()
    fake = _RecordingWorktree()
    runner = CheckoutKeyRunner(fake, hive.entry, "main", setup_runner=lambda *_a: 0, cfg=hive.cfg)
    _run_group(runner, _keys("a"), _RootedBroker(str(root)))
    ((_entry, _ref, _cmd, kwargs),) = fake.calls
    shared_dir = tmp_path / "shared"
    _git("worktree", "add", "--detach", str(shared_dir), "main", cwd=hive.repo)
    shared = worktree_verify.SharedCheckout(shared_dir, kwargs["shared"].env)
    return _spawned_env(hive, monkeypatch, hive.cfg, shared=shared)


@pytest.mark.reads_repo(paths=["**"])
@pytest.mark.reads_host(kinds=["proc", "other"])
@pytest.mark.parametrize("adapter_name", ["hermetic.sh-bwrap", "isolate-none"])
@pytest.mark.parametrize("engine", ["slots", "local"])
def test_a_planted_dummy_credential_never_crosses_the_fence_on_either_engine(
    hive, tmp_path, monkeypatch, engine, adapter_name
) -> None:
    """bh-6lzzdj's acceptance rows 1 and 2, kept. The planted names reach the key's recipe shell on
    the slots engine (so the plant is real) and not on the local engine (bh-07a74z); on both, none
    of them reaches the command the fence runs; the allow-listed
    bh, git identity and ssh-agent names do. The fenced command is the kit's probe, which reports
    variable NAMES only; it writes nothing. ``hermetic.sh`` is what the lane recipes call (the
    default selection: bwrap here), ``isolate-none`` is the unfenced adapter."""
    adapter = ADAPTERS[adapter_name]
    require(adapter, "G17")
    monkeypatch.setenv(PLANTED_DUMMY, DUMMY_VALUE)
    monkeypatch.setenv(PLANTED_CREDENTIAL_SHAPED, DUMMY_VALUE)
    for name in BH_CREDENTIAL_NAMES:
        monkeypatch.setenv(name, DUMMY_VALUE)
    for name, value in PLANTED_ALLOWED.items():
        monkeypatch.setenv(name, value)
    if engine == "slots":
        key_env = _spawned_env(hive, monkeypatch, hive.cfg)
        # The slots engine's unfenced steps are unchanged: the plants reach the recipe shell.
        assert key_env[PLANTED_DUMMY] == DUMMY_VALUE, "the plant did not reach the key"
        assert key_env[PLANTED_CREDENTIAL_SHAPED] == DUMMY_VALUE
        assert {name for name in BH_CREDENTIAL_NAMES if key_env.get(name) == DUMMY_VALUE} == (
            BH_CREDENTIAL_NAMES
        ), "the bh credential plants did not reach the key"
    else:
        _commit_repo_gate_profile(hive)
        key_env = _local_engine_key_env(hive, tmp_path, monkeypatch)
        # The local engine filters before the fence too (bh-07a74z).
        planted = {PLANTED_DUMMY, PLANTED_CREDENTIAL_SHAPED} | BH_CREDENTIAL_NAMES
        assert sorted(planted & set(key_env)) == [], "a plant reached a local-engine key"
    tmpdir = tmp_path / "caller-tmp"
    tmpdir.mkdir()
    env = adapter.fenced_env(without_git_redirects({**key_env, "TMPDIR": str(tmpdir)}))

    run = run_probe(adapter, "facts", env=env, cwd=tmp_path)

    assert run.returncode == 0, run.stderr
    names = set(run.facts["env_names"])
    assert PLANTED_DUMMY not in names and PLANTED_CREDENTIAL_SHAPED not in names
    assert sorted(BH_CREDENTIAL_NAMES & names) == [], "a bh credential crossed the fence"
    assert set(PLANTED_ALLOWED) <= names, (
        f"allow-listed names were dropped: {set(PLANTED_ALLOWED) - names}"
    )
    assert {"NO_COLOR", "OTEL_SDK_DISABLED"} <= names
    if engine == "local":
        assert {"BH_GRANT_CPUS", "BH_VALIDATION_LEASE"} <= names, "the grant must reach the lane"
    assert DUMMY_VALUE not in run.stdout + run.stderr


# ---- a key's unfenced steps on each engine (bh-07a74z) ---------------------------------------

# The probe key's only step, run unfenced: it writes the variable NAMES it sees, never a value.
_NAMES_PROBE = "import os, sys; open(sys.argv[1], 'w').write('\\n'.join(sorted(os.environ)))"


def test_the_slots_engine_hands_an_unfenced_step_the_parents_whole_environment(
    hive, monkeypatch
) -> None:
    """Pinned, not changed (tightening the slots engine is out of scope): the validation command
    the slots path launches inherits the parent's environment, names outside the allow-list and
    unset_env names included. Only its fenced commands get the gate allow-list (above)."""
    _plant_parent(monkeypatch)

    env = _spawned_env(hive, monkeypatch, hive.cfg)

    planted = {PLANTED_DUMMY, PLANTED_CREDENTIAL_SHAPED, PLANTED_UNSET, "VIRTUAL_ENV"}
    assert planted | BH_CREDENTIAL_NAMES | set(PLANTED_ALLOWED) <= set(env)
    assert ENGINE_ENV not in env


@pytest.mark.reads_repo(paths=["scripts/isolation-profiles.toml"])
def test_a_probe_keys_unfenced_step_sees_only_the_gate_allow_list_on_the_local_engine(
    hive, tmp_path, monkeypatch
) -> None:
    """Acceptance rows 1-3. A real local-engine group (rooted grant, run directory, the real
    ``clean_checkout(shared=...)``) runs one probe key whose unfenced step lists the names it
    sees: a planted dummy outside the allow-list is absent, the allow-listed bh, git identity,
    ssh-agent, locale and uv names are present, and ``UV_PUBLISH_TOKEN`` is absent although its
    ``UV_`` prefix is allow-listed. The setup job gets the same environment."""
    _commit_repo_gate_profile(hive)
    _plant_parent(monkeypatch)
    root = tmp_path / "root"
    root.mkdir()
    out = tmp_path / "probe-names.txt"
    probe = shlex.join([sys.executable, "-c", _NAMES_PROBE, str(out)])
    setup_names: list[set[str]] = []

    def setup(command, cwd, env):
        setup_names.append(set(env))
        return 0

    runner = CheckoutKeyRunner(worktree, hive.entry, "main", setup_runner=setup, cfg=hive.cfg)
    key = GroupKey("probe", probe, Reservation(1, 1, 1 << 20), 1.0)
    result, _reported, warnings = _run_group(runner, [key], _RootedBroker(str(root)))

    assert warnings == [] and {o.name: o.rc for o in result.outcomes.values()} == {"probe": 0}
    seen = set(out.read_text().split("\n"))
    for names in (seen, *setup_names):
        assert PLANTED_DUMMY not in names and PLANTED_CREDENTIAL_SHAPED not in names
        assert "VIRTUAL_ENV" not in names
        assert set(PLANTED_ALLOWED) | set(PLANTED_LOCALE_AND_UV) <= names
        assert PLANTED_UNSET not in names, "an unset_env name passed under its allowed prefix"
        assert sorted(BH_CREDENTIAL_NAMES & names) == []
    assert {"BH_GRANT_CPUS", "BH_VALIDATION_LEASE", "TMPDIR"} <= seen
    assert len(setup_names) == 1


# ---- fail closed -------------------------------------------------------------------------------

_GATE = "schema = 1\n[profiles.gate]\n"
_BROKEN_PROFILES = {
    "missing": None,
    "unparsable": "schema = [",
    "wrong-schema": "schema = 2\n[profiles.gate]\n"
    + "pass_env = []\npass_env_prefixes = []\nunset_env = []\n",
    "no-gate": 'schema = 1\n[profiles.other]\npass_env = ["PATH"]\n',
    "field-missing": _GATE + 'pass_env = ["PATH"]\npass_env_prefixes = []\n',
    "empty-prefix": _GATE + 'pass_env = []\npass_env_prefixes = [""]\nunset_env = []\n',
    "not-a-list": _GATE + 'pass_env = "PATH"\npass_env_prefixes = []\nunset_env = []\n',
}


@pytest.mark.parametrize("shape", sorted(_BROKEN_PROFILES))
def test_an_unusable_gate_profile_fails_closed(tmp_path, shape) -> None:
    text = _BROKEN_PROFILES[shape]
    if text is not None:
        (tmp_path / "scripts").mkdir()
        (tmp_path / "scripts" / "isolation-profiles.toml").write_text(text)

    with pytest.raises(KeyEnvironmentUnavailable, match="isolation-profiles.toml"):
        gate_allow_list(tmp_path)


def test_without_a_gate_profile_no_setup_or_key_runs_on_the_local_engine(
    hive, tmp_path, monkeypatch
) -> None:
    """Fail closed: the shared checkout fails before the setup job, and every key goes to the
    slots path (loudly), so nothing runs under the local engine with the parent's environment."""
    _git("rm", "-q", "-r", "scripts", cwd=hive.repo)
    _git("commit", "-qm", "no isolation profiles", cwd=hive.repo)
    ran_setup: list[str] = []
    fake = _RecordingWorktree()
    runner = CheckoutKeyRunner(
        fake, hive.entry, "main", setup_runner=lambda c, *_a: ran_setup.append(c) or 0, cfg=hive.cfg
    )
    root = tmp_path / "root"
    root.mkdir()

    result, reported, warnings = _run_group(runner, _keys("a", "b"), _RootedBroker(str(root)))

    assert ran_setup == [] and fake.calls == [] and reported == []
    assert list(result.fallback) == ["a", "b"]
    assert "isolation-profiles.toml" in result.fallback["a"]
    assert len(warnings) == 1


# ---- one source of truth -----------------------------------------------------------------------


def test_the_key_environment_follows_whatever_the_checkouts_profile_says(
    tmp_path, monkeypatch
) -> None:
    """The key runner reads the profile file; it keeps no list of its own. A narrow planted
    profile drops names the real one passes (SSH_AUTH_SOCK, GIT_*, UV_*) and a wide one passes a
    name the real one does not: neither would hold if a hand-kept list were merged in."""
    _plant_parent(monkeypatch)
    narrow = tmp_path / "narrow"
    write_gate_profile(narrow, pass_env=["PATH"], pass_env_prefixes=["BH_"], unset_env=[])
    wide = tmp_path / "wide"
    write_gate_profile(
        wide,
        pass_env=["PATH", PLANTED_DUMMY],
        pass_env_prefixes=["BH_"],
        unset_env=["BH_DOLT_SLOTS"],
    )

    narrow_env = key_environ(_grant(), gate_allow_list(narrow))
    wide_env = key_environ(_grant(), gate_allow_list(wide))

    for name in ("SSH_AUTH_SOCK", "GIT_AUTHOR_NAME", "UV_CACHE_DIR", "LC_ALL", PLANTED_DUMMY):
        assert name not in narrow_env
    assert narrow_env["BH_DOLT_SLOTS"] == "12" and "PATH" in narrow_env
    assert wide_env[PLANTED_DUMMY] == DUMMY_VALUE  # passed only because this profile says so
    assert "BH_DOLT_SLOTS" not in wide_env


@pytest.mark.reads_repo(paths=["scripts/isolation-profiles.toml"])
def test_the_key_runner_reads_the_gate_profile_exactly_as_the_port_does() -> None:
    """Same file, same profile, same rule: the key runner's reading of the real profile equals the
    port's, and both pass exactly the same names of a sample environment."""
    ours = gate_allow_list(REPO)
    port = _gate_profile()
    sample = {name: "x" for name in (*port.pass_env, *port.unset_env, PLANTED_DUMMY, "VIRTUAL_ENV")}
    sample.update({f"{prefix}SAMPLE": "x" for prefix in port.pass_env_prefixes})

    assert ours.source == REPO / "scripts" / "isolation-profiles.toml"
    assert (ours.pass_env, ours.pass_env_prefixes, ours.unset_env) == (
        frozenset(port.pass_env),
        port.pass_env_prefixes,
        frozenset(port.unset_env),
    )
    assert ours.apply(sample) == isolation.apply_env_policy(port, sample)


# The modules that build or hand over a key's environment. A literal collection here holding two
# or more of the gate profile's names or prefixes is a second allow-list, which would drift.
_KEY_ENV_MODULES = (
    "src/beadhive/validation_*.py",
    "src/beadhive/selective_validation.py",
    "src/beadhive/worktree_verify.py",
    "src/beadhive/work_submission.py",
    "packages/beadhive-validation-broker/src/**/*.py",
)


def _hand_kept_lists(source: str, names: set[str]) -> list[tuple[int, list[str]]]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.List | ast.Tuple | ast.Set):
            strings = {e.value for e in node.elts if isinstance(e, ast.Constant)}
            hits = sorted(names & {v for v in strings if isinstance(v, str)})
            if len(hits) >= 2:
                found.append((node.lineno, hits))
    return found


@pytest.mark.reads_repo(
    paths=[
        "scripts/isolation-profiles.toml",
        "src/beadhive/**",
        "packages/beadhive-validation-broker/src/**",
    ]
)
def test_no_second_hand_kept_allow_list_in_the_validation_modules() -> None:
    gate = _gate_profile()
    names = set(gate.pass_env) | set(gate.pass_env_prefixes)
    modules = sorted({path for pattern in _KEY_ENV_MODULES for path in REPO.glob(pattern)})
    assert any(path.name == "validation_key_runner.py" for path in modules)

    offenders = {
        str(path.relative_to(REPO)): found
        for path in modules
        if (found := _hand_kept_lists(path.read_text(), names))
    }

    assert offenders == {}, (
        "a second hand-kept env allow-list: read scripts/isolation-profiles.toml instead"
    )


@pytest.mark.reads_repo(paths=["scripts/isolation-profiles.toml"])
def test_the_hand_kept_list_guard_catches_the_lists_bh_6lzzdj_removed() -> None:
    """The guard bites: the two lists the key runner and grant_environ kept before bh-6lzzdj."""
    gate = _gate_profile()
    names = set(gate.pass_env) | set(gate.pass_env_prefixes)
    before = (
        'ENV_ALLOW_NAMES = frozenset({"PATH", "HOME", "USER", "TMPDIR", "CI"})\n'
        'ENV_ALLOW_PREFIXES = ("LC_", "UV_", "XDG_")\n'
        'PASSTHROUGH_PREFIXES = ("BH_", "GIT_")\n'
        'PASSTHROUGH_NAMES = frozenset({"SSH_AUTH_SOCK", "SSH_AGENT_PID"})\n'
    )

    assert sorted(line for line, _hits in _hand_kept_lists(before, names)) == [1, 2, 3, 4]
