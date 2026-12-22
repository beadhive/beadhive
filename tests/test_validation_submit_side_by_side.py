"""Submit runs its pending keys side by side, as check and finish already do (bh-dub6mf).

``impl__validate_submit_checkout`` hands :func:`selective_validation.run` the same group-capable
:class:`CheckoutKeyRunner` the other gates pass, so under engine ``local`` its keys run as one
gate group inside the broker's budget. The engine is the package's in-memory fake behind a
monkeypatched ``local_engine``; the clean checkout is a recording double, so no command runs and
nothing is timed. Concurrency is proven with a barrier every key must reach while the others still
run; fail-fast is proven with a one-key-at-a-time budget and a planted red key.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from tests.test_selective_validation import _Resolver

from beadhive import (
    host,
    selective_validation,
    validation_broker_engine,
    work_submission,
    worktree_verify,
)
from beadhive.modules.config.contracts import AttestConfig
from beadhive.modules.work.application import stateful_probe
from beadhive.validation_broker_engine import ENGINE_ENV
from beadhive.validation_key_runner import CheckoutKeyRunner
from beadhive_validation_broker import Capacity, GrantTimeout, InMemoryBroker
from beadhive_validation_broker.contract import ManualClock
from harness.gate_profile import write_gate_profile

GENEROUS = 10.0
#: Planted fake keys: names outside the reservation table, so each reserves the fallback shape
#: (cpu_min 2), and commands no real recipe owns.
CATALOG = (
    {"name": "fake-red", "cmd": "true fake-red"},
    {"name": "fake-long", "cmd": "true fake-long"},
    {"name": "fake-short", "cmd": "true fake-short"},
)
#: Laggard-first submission puts the planted red key first in the queue.
COSTS = {"fake-red": 300.0, "fake-long": 200.0, "fake-short": 100.0}
BIG = Capacity(64, 1 << 40, {"dolt-servers": 28})
#: Exactly one fallback-shaped key (cpu_min 2) at a time: the rest wait in the engine's queue.
ONE_AT_A_TIME = Capacity(2, 1 << 40, {})


@pytest.fixture(autouse=True)
def _no_stateful_probe(monkeypatch):
    """These gates validate a made-up repo or commit, where git cannot read the stateful probe's
    manifest: a red probe since bh-v8umvw, not the silent skip it was. The probe has its own
    tests (tests/test_stateful_probe.py); here it is planned away."""
    monkeypatch.setattr(
        selective_validation,
        "_stateful_probe_plan",
        lambda *_a, **_k: stateful_probe.Plan(key=None),
    )


class Exit(Exception):
    def __init__(self, code):
        self.exit_code = code


class _Blocking:
    """The in-memory fake, with ``wait_grant`` blocking until the queued job is granted or ended
    (the real engine's contract; the fake reports a queued job as a timeout instead)."""

    def __init__(self, inner: InMemoryBroker) -> None:
        self.inner = inner
        self.changed = threading.Condition()

    def submit(self, job):
        return self.inner.submit(job)

    def wait_grant(self, handle, timeout=None):
        with self.changed:
            while True:
                try:
                    return self.inner.wait_grant(handle)
                except GrantTimeout:
                    if not self.changed.wait(GENEROUS):
                        raise

    def _notify(self, action, *args):
        with self.changed:
            try:
                return action(*args)
            finally:
                self.changed.notify_all()

    def report(self, handle, outcome, usage):
        return self._notify(self.inner.report, handle, outcome, usage)

    def cancel(self, handle, reason):
        return self._notify(self.inner.cancel, handle, reason)


class _Checkouts:
    """``worktree`` as a recording double: ``clean_checkout`` answers ``script(cmd)``."""

    def __init__(self, script):
        self.script = script
        self.calls: list[tuple[str, dict]] = []
        self.lock = threading.Lock()

    def clean_checkout(self, entry, ref, cmd, **kwargs):
        with self.lock:
            self.calls.append((cmd, kwargs))
        return self.script(cmd)

    def measuring_base(self, *_a, **_k):
        return "base"

    def clone_for_branch(self, *_a):
        return "/repo"

    def _branch_sha(self, *_a):
        return "sha"


@pytest.fixture(autouse=True)
def _host():
    host.mint_if_needed()


@pytest.fixture
def submit(tmp_path, monkeypatch):
    """``impl__validate_submit_checkout`` over CATALOG, every key invalidated, hermetically."""
    monkeypatch.delenv(selective_validation.FAIL_FAST_ENV, raising=False)
    monkeypatch.delenv(ENGINE_ENV, raising=False)
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setattr(selective_validation, "historical_costs", lambda *_a: dict(COSTS))
    attest = AttestConfig.model_validate({"keys": list(CATALOG)})
    monkeypatch.setattr(selective_validation.config, "attest_config", lambda *_: attest)
    monkeypatch.setattr(selective_validation, "impact_resolver", lambda *_a, **_k: _Resolver())
    shared_dirs: list[str] = []

    @contextmanager
    def shared_verify(entry, branch, label):
        path = tmp_path / f"verify-{len(shared_dirs)}"
        path.mkdir()
        write_gate_profile(path)  # the key environment's allow-list (bh-07a74z)
        shared_dirs.append(str(path))
        yield path

    monkeypatch.setattr(worktree_verify, "impl_shared_verify_checkout", shared_verify)
    entry = {"provider": "github", "org": "o", "repo": "r"}
    cfg = {"work": {"validation_broker": {"setup": []}}}
    runners: list[object] = []
    real_run = selective_validation.run

    def spy_run(*args, **kwargs):
        runners.append(kwargs["runner"])
        return real_run(*args, **kwargs)

    selective = SimpleNamespace(configured=selective_validation.configured, run=spy_run)

    def run(checkouts: _Checkouts):
        messages: list[str] = []
        api = SimpleNamespace(
            registry=SimpleNamespace(hive_dir=lambda _entry: tmp_path / "hive"),
            worktree=checkouts,
            validation_ledger=SimpleNamespace(tree_of=lambda *_a: "tree", cmd_hash=lambda c: c),
            validation_records=SimpleNamespace(running_runs=lambda *_a, **_k: []),
            config=SimpleNamespace(validate_cmd=lambda *_a: "just check"),
            selective_validation=selective,
            time=SimpleNamespace(perf_counter=lambda: 0.0),
            otel=SimpleNamespace(
                record_validation_duration=lambda *_a: None, count_validation=lambda *_a: None
            ),
            _vres=lambda rc: "pass" if rc == 0 else "fail",
            _hive=lambda _entry: "hive",
            typer=SimpleNamespace(
                echo=lambda message="", *_a, **_k: messages.append(str(message)), Exit=Exit
            ),
            RETRYABLE_VALIDATION_EXIT=75,
        )
        work_submission.impl__validate_submit_checkout(api, entry, "branch", cfg, bead="bh-x")
        return messages

    def engine(broker):
        monkeypatch.setenv(ENGINE_ENV, "local")
        monkeypatch.setattr(validation_broker_engine, "local_engine", lambda *_a, **_k: broker)

    return SimpleNamespace(run=run, engine=engine, runners=runners, shared_dirs=shared_dirs)


def test_submit_hands_the_evaluator_a_group_capable_submit_runner(submit, capsys) -> None:
    checkouts = _Checkouts(lambda _cmd: 0)
    submit.run(checkouts)

    (runner,) = submit.runners
    assert isinstance(runner, CheckoutKeyRunner)  # not a per-key lambda: it can run a group
    assert runner.worktree is checkouts and runner.ref == "branch"
    assert runner.kwargs == {
        "cfg": {"work": {"validation_broker": {"setup": []}}},
        "reuse": True,
        "bead": "bh-x",
        "phase": "submit",
    }
    # Under engine slots (the default) it stays today's sequential path, cheapest first.
    assert [cmd for cmd, _ in checkouts.calls] == [k["cmd"] for k in reversed(CATALOG)]
    assert all("shared" not in kwargs for _, kwargs in checkouts.calls)
    assert submit.shared_dirs == []


def test_submit_under_engine_local_runs_every_key_side_by_side(submit, capsys) -> None:
    submit.engine(InMemoryBroker(BIG, ManualClock()))
    rendezvous = threading.Barrier(len(CATALOG), timeout=GENEROUS)

    def script(_cmd):
        rendezvous.wait()  # breaks unless every key runs at once
        return 0

    checkouts = _Checkouts(script)
    submit.run(checkouts)

    assert sorted(cmd for cmd, _ in checkouts.calls) == sorted(k["cmd"] for k in CATALOG)
    assert len(submit.shared_dirs) == 1  # one shared checkout for the gate
    assert all(kwargs["phase"] == "submit" for _, kwargs in checkouts.calls)
    assert {str(kwargs["shared"].path) for _, kwargs in checkouts.calls} == set(submit.shared_dirs)
    out = capsys.readouterr().out
    assert "running 3 key(s) side by side through the local validation broker" in out
    for key in CATALOG:
        assert f"✓ {key['name']}: ran green (" in out  # the per-key lines, as before
    assert "side-by-side group (local engine): 3 key(s), group wall" in out
    assert "sum of key walls" in out


def test_submit_fail_fast_stops_the_group_at_the_planted_red_key(
    submit, monkeypatch, capsys
) -> None:
    monkeypatch.setenv(selective_validation.FAIL_FAST_ENV, "1")
    submit.engine(_Blocking(InMemoryBroker(ONE_AT_A_TIME, ManualClock())))
    checkouts = _Checkouts(lambda cmd: 1 if cmd == "true fake-red" else 0)

    with pytest.raises(Exit) as caught:
        submit.run(checkouts)

    assert caught.value.exit_code == 1
    assert [cmd for cmd, _ in checkouts.calls] == ["true fake-red"]  # nothing else started
    assert "shared" in checkouts.calls[0][1]  # the red key ran inside the group
    out = capsys.readouterr().out
    assert "✗ fake-red: ran red (exit 1)" in out
    for name in ("fake-long", "fake-short"):
        assert f"{name}: not run — fail-fast after fake-red" in out


def test_submit_without_fail_fast_finishes_the_group_within_the_budget(submit, capsys) -> None:
    broker = InMemoryBroker(ONE_AT_A_TIME, ManualClock())
    submit.engine(_Blocking(broker))
    seen: list[tuple[int, int, float]] = []

    def script(cmd):
        status = broker.status()  # observed while this key holds its grant
        seen.append((status.running, status.queued, status.in_use.cpu))
        return 1 if cmd == "true fake-red" else 0

    checkouts = _Checkouts(script)
    with pytest.raises(Exit) as caught:
        submit.run(checkouts)

    assert caught.value.exit_code == 1  # the red key still blocks the submit
    assert sorted(cmd for cmd, _ in checkouts.calls) == sorted(k["cmd"] for k in CATALOG)
    assert all("shared" in kwargs for _, kwargs in checkouts.calls)  # queued in the group
    # The two-CPU budget admitted one fallback-shaped key at a time; the rest waited queued.
    assert seen == [(1, 2, 2.0), (1, 1, 2.0), (1, 0, 2.0)]
