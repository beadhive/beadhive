"""The clean-checkout key runner and the shared checkout its keys run in (bh-qhrl6).

Real git and the real validation records for the shared-checkout run (the verdict a key records
must be exactly the one a sequential run records); the broker is the package's in-memory fake
and every setup command goes through a fake :data:`SetupRunner`, so nothing here runs ``uv``.

The key environment (bh-6lzzdj): the key runner adds only the grant, and the isolation port's
allow-list decides what crosses the fence. The last section proves that on both engines with
planted dummy credentials, through the real front door, and pins the ``gate`` allow-list as a
superset of what a local-engine key received before the allow-list moved.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import isolation

from beadhive import host, validation_admission, validation_ledger, worktree, worktree_verify
from beadhive.validation_broker_engine import ENGINE_ENV
from beadhive.validation_key_runner import CheckoutKeyRunner, key_environ
from beadhive.validation_side_by_side import GroupKey
from beadhive_validation_broker import Capacity, Grant, InMemoryBroker, Reservation
from beadhive_validation_broker.contract import ManualClock
from harness.isolation_probe import (
    ADAPTERS,
    ISOLATE,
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
    _git("add", "f.txt", cwd=repo)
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
    env = {**key_environ(_grant(cpus=3)), "OUT": str(out)}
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
        # The key runner no longer filters (bh-6lzzdj): the fence's allow-list drops it.
        assert env["VIRTUAL_ENV"] == str(tmp_path / "leaked-venv")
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


def test_a_key_gets_the_parents_environment_with_only_its_own_grant(
    monkeypatch,
) -> None:
    """``key_environ`` adds the grant and nothing else filters here: a planted dummy outside the
    fence's allow-list still reaches the key's (unfenced) recipe shell, exactly as on the slots
    path, and the fence drops it (the tests below). A second allow-list here would drift."""
    monkeypatch.setenv("BH_DOLT_SLOTS", "12")
    monkeypatch.setenv("BH_TEST_TIMEOUT_SECONDS", "2400")
    monkeypatch.setenv("GIT_WORKSPACE", "/srv/ws")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/agent.sock")
    monkeypatch.setenv("BH_GRANT_CPUS", "99")  # stale, from an enclosing grant
    monkeypatch.setenv("BH_GRANT_DOLT_SERVERS", "99")
    monkeypatch.setenv("BH_VALIDATION_LEASE", "stale-lease")
    monkeypatch.setenv(ENGINE_ENV, "local")
    monkeypatch.setenv("VIRTUAL_ENV", "/leaked/venv")
    monkeypatch.setenv(PLANTED_DUMMY, DUMMY_VALUE)

    env = key_environ(_grant(cpus=3))

    assert env["BH_DOLT_SLOTS"] == "12" and env["BH_TEST_TIMEOUT_SECONDS"] == "2400"
    assert env["GIT_WORKSPACE"] == "/srv/ws" and env["SSH_AUTH_SOCK"] == "/run/agent.sock"
    assert env["BH_GRANT_CPUS"] == "3" and env["BH_GRANT_DOLT_SERVERS"] == "2"
    assert env["BH_VALIDATION_LEASE"] == "lease-1"
    assert ENGINE_ENV not in env  # keys never choose an engine
    assert env["VIRTUAL_ENV"] == "/leaked/venv" and env[PLANTED_DUMMY] == DUMMY_VALUE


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
    """Acceptance rows 1 and 2. The planted names reach the key's recipe shell on both engines
    (so the plant is real) and none of them reaches the command the fence runs; the allow-listed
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
    else:
        key_env = _local_engine_key_env(hive, tmp_path, monkeypatch)
    assert key_env[PLANTED_DUMMY] == DUMMY_VALUE, "the plant did not reach the key"
    assert key_env[PLANTED_CREDENTIAL_SHAPED] == DUMMY_VALUE
    assert {name for name in BH_CREDENTIAL_NAMES if key_env.get(name) == DUMMY_VALUE} == (
        BH_CREDENTIAL_NAMES
    ), "the bh credential plants did not reach the key"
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
