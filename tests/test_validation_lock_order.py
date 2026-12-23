"""One lock order for host slot and identity: identity first (bh-3rag90.4).

``bh work check`` holds a host permit across its lifecycle; the reuse path (submit, merge,
finish) and a remote placement's local fallback take the identity lock first and the host slot
second.  With one slot, a check that waited for an identity under its permit while a submit of
the same tree held that identity and waited for the slot deadlocked.  Now a gate under a
lifecycle permit takes its identities without waiting, or gives the permit back for the wait,
and re-observes after it.

The acceptance rows run on the REAL flock adapter (``BH_VALIDATION_SLOT_ROOT`` under
``tmp_path``, one host slot) with the submit gate in its own process.  No sleeps and no timing
assertions: every hand-off is an event or a pipe; the bounded joins only detect a hang.

| Check | Expected | Tests |
|---|---|---|
| Submit holds the identity and waits for the slot; check holds the slot, then reaches it |
  both complete; check gives its slot back once, then reuses the submit's verdict, running
  nothing | ``test_a_check_and_a_submit_holding_its_identity_both_complete_on_one_slot`` |
| Check holds slot and identity and runs; a submit of the tree arrives |
  both complete; the submit waits on the identity alone, then reuses the check's verdict |
  ``test_a_submit_arriving_during_a_check_waits_on_identity_alone_and_reuses_it`` |
| Two checks of one tree | the second waits for the slot alone, then reuses |
  ``test_two_checks_of_one_tree_on_one_slot_both_complete_and_the_second_reuses`` |
| A gate's keys under its permit | every identity once, sorted, before any key; no key re-takes
  one | ``test_a_check_takes_its_identities_once_before_any_key_and_keys_take_none`` |
| Lock order asserted | waiting for an identity, or a second permit, under a lifecycle permit
  raises ``LockOrderViolation`` | ``test_the_lock_order_is_asserted_under_a_lifecycle_permit`` |
"""

from __future__ import annotations

import fcntl
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from beadhive import selective_validation, validation_admission_port, worktree_verify
from beadhive.modules.config.contracts import AttestConfig
from beadhive.modules.work.application import stateful_probe
from beadhive.modules.work.application.validation_admission_fake import InMemoryAdmission
from beadhive.modules.work.domain.impact import ImpactReceipt, KeyEvidence
from beadhive.validation_admission_port import (
    HostPermit,
    IdentityBusy,
    LockOrderViolation,
    hold_host_slot,
    hold_identities,
    remote_placement,
)
from beadhive.validation_ledger import cmd_hash
from harness.processes import process_context, wait_for_signal

pytestmark = pytest.mark.reads_host(kinds=["proc"])

TREE = "a" * 40
COMMIT = "b" * 40
CMD = "just attest-unit"
#: Only a hang detector: a healthy run finishes in well under a second of lock hand-offs.
HANG = 120


# ---- the gate seams, shared by this process and the submit gate's own --------------------------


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


def _busy(path: Path) -> bool:
    """Is ``path`` flocked by any open file description (this process's included)?"""
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False


def held(root: Path) -> tuple[int, list[str]]:
    """How many identity locks are held, and which host slots, read from the kernel."""
    identities = sorted((root / "identities").glob("*")) if (root / "identities").is_dir() else []
    return (
        sum(_busy(path) for path in identities),
        [path.name for path in sorted(root.glob("slot-*")) if _busy(path)],
    )


def _verdict(state: Path, command: str) -> Path:
    return state / f"{cmd_hash(command)}.green"


def _clean_checkout_seams(patch, hive: Path, state: Path, slots: Path, who: str, ran=None):
    """A clean checkout of ``TREE`` whose run writes a green verdict file and logs what it held.

    ``patch(module, name, value)`` is ``monkeypatch.setattr`` here and ``setattr`` in a child.
    ``ran(command)`` (optional) runs inside the run, holding whatever the run holds."""

    def run(*args, **kwargs) -> int:
        command = args[2]
        with (state / "runs.log").open("a") as log:
            log.write(f"{who} {held(slots)}\n")
        if ran is not None:
            ran(command)
        _verdict(state, command).write_text("green")
        return 0

    patch(worktree_verify, "_branch_sha", lambda *_: COMMIT)
    patch(worktree_verify.registry, "hive_dir", lambda *_: hive)
    patch(worktree_verify.validation_ledger, "tree_of", lambda *_: TREE)
    patch(worktree_verify.validation_records, "latest_run", lambda *a, **k: None)
    patch(worktree_verify.validation_bypass, "maybe_record", lambda *a, **k: None)
    patch(
        worktree_verify,
        "_reuse_verdict_hit",
        lambda entry, sha, cmd, **k: _verdict(state, cmd).exists(),
    )
    patch(worktree_verify, "_impl_clean_checkout_unadmitted", run)


def _runs(state: Path) -> list[str]:
    log = state / "runs.log"
    return log.read_text().splitlines() if log.exists() else []


class _Resolver:
    """Every key is invalidated: each must reuse an exact-tree verdict or run."""

    def resolve(self, _repo, _base, _head, keys):
        return ImpactReceipt(
            backend="native-full",
            backend_version="1",
            base_tree="base",
            head_tree="head",
            changed_paths=("src/x.py",),
            unowned_paths=(),
            global_inputs_hit=(),
            invalidated_keys=tuple(key.name for key in keys),
            unaffected_keys=(),
            evidence={key.name: KeyEvidence("native-full") for key in keys},
        )


def _selective_seams(monkeypatch, state: Path, *commands: str) -> None:
    ledger = selective_validation.validation_ledger
    attest = AttestConfig.model_validate(
        {"keys": [{"name": c.rsplit("-", 1)[-1], "cmd": c} for c in commands or (CMD,)]}
    )

    def key_verdict(_entry, rev, key, cfg=None):  # noqa: ARG001
        if _verdict(state, key.cmd).exists():
            return ledger.KeyVerdict(
                key.name, rev, cmd_hash(key.cmd), ledger.KeyVerdictState.CURRENT, {"exit_code": 0}
            )
        return ledger.KeyVerdict(key.name, rev, cmd_hash(key.cmd), ledger.KeyVerdictState.ABSENT)

    monkeypatch.setattr(selective_validation.config, "attest_config", lambda *_: attest)
    monkeypatch.setattr(selective_validation, "impact_resolver", lambda *a, **k: _Resolver())
    monkeypatch.setattr(selective_validation, "_attested_reuse", lambda *a: None)
    monkeypatch.setattr(selective_validation, "historical_costs", lambda *a: {})
    monkeypatch.setattr(ledger, "key_verdict", key_verdict)
    monkeypatch.setattr(ledger, "is_qualifying_green", lambda record: record["exit_code"] == 0)


def _check(lease: HostPermit, calls: list) -> int:
    """``bh work check``'s selective gate under its lifecycle lease (no reuse in the runner)."""

    def runner(command: str) -> int:
        calls.append(command)
        return worktree_verify.impl_clean_checkout(
            {}, COMMIT, command, cfg={}, reuse=False, phase="check", permit=lease
        )

    return selective_validation.run(
        {}, {}, base_rev="base", head_rev=COMMIT, repo_path="/repo", phase="check", runner=runner
    )


class _Signalling:
    """The flock adapter; signals ``pipe`` once a blocking identity lock is held, or found busy."""

    def __init__(self, adapter, pipe, *, on_busy: bool) -> None:
        self.adapter, self.pipe, self.on_busy = adapter, pipe, on_busy

    def configured_slots(self, cfg, entry=None):
        return self.adapter.configured_slots(cfg, entry)

    def host_slot(self, cfg, entry=None, *, phase="validation"):
        return self.adapter.host_slot(cfg, entry, phase=phase)

    @contextmanager
    def identity_lock(self, hive, tree, command_hash, *, blocking=True):
        if self.on_busy and blocking:
            try:
                with self.adapter.identity_lock(hive, tree, command_hash, blocking=False):
                    raise AssertionError("the identity was expected to be busy")
            except IdentityBusy:
                self.pipe.send("busy")
        with self.adapter.identity_lock(hive, tree, command_hash, blocking=blocking):
            if not self.on_busy:
                self.pipe.send("holding")
            yield


def _submit_gate(slots: str, hive: str, state: str, signal, results, on_busy: bool) -> None:
    """A submit gate in its own process: the reuse path, identity first, then the host slot."""
    _clean_checkout_seams(setattr, Path(hive), Path(state), Path(slots), "submit")
    signalling = _Signalling(validation_admission_port.admission(), signal, on_busy=on_busy)
    with validation_admission_port.use_admission(signalling):
        rc = worktree_verify.impl_clean_checkout(
            {}, COMMIT, CMD, cfg={}, reuse=True, phase="submit"
        )
    results.send(rc)


@pytest.fixture
def slots(tmp_path, monkeypatch) -> Path:
    """The real flock adapter's root, one host slot, and no host-dependent admission floor."""
    root = tmp_path / "slots"
    monkeypatch.setenv("BH_VALIDATION_SLOT_ROOT", str(root))
    monkeypatch.setenv("BH_VALIDATION_SLOTS", "1")
    monkeypatch.setenv("BH_VALIDATION_MEMORY_FLOOR", "0")
    monkeypatch.setenv("BH_VALIDATION_DISK_FLOOR", "0")
    return root


@pytest.fixture
def hive(tmp_path) -> Path:
    path = tmp_path / "hive"
    path.mkdir()
    return path


@pytest.fixture
def state(tmp_path) -> Path:
    path = tmp_path / "state"
    path.mkdir()
    return path


def _start(target) -> threading.Thread:
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


# ---- acceptance rows ---------------------------------------------------------------------------


def test_a_check_and_a_submit_holding_its_identity_both_complete_on_one_slot(
    slots, hive, state, monkeypatch, capsys
):
    """The deadlock shape: the check holds the only slot, the submit (another process) holds
    the key's identity and waits for the slot, then the check reaches the identity."""
    _clean_checkout_seams(monkeypatch.setattr, hive, state, slots, "check")
    _selective_seams(monkeypatch, state)
    ctx = process_context()
    signal_out, signal_in = ctx.Pipe(duplex=False)
    result_out, result_in = ctx.Pipe(duplex=False)
    calls: list = []
    outcome: dict = {}
    admitted, go = threading.Event(), threading.Event()

    def check() -> None:
        with hold_host_slot({}, phase="check") as lease:
            admitted.set()
            go.wait()
            outcome["rc"] = _check(lease, calls)
            outcome["releases"] = lease.releases

    gate = _start(check)
    assert admitted.wait(HANG)
    assert held(slots) == (0, ["slot-0"])
    submit = ctx.Process(
        target=_submit_gate,
        args=(str(slots), str(hive), str(state), signal_in, result_in, False),
    )
    try:
        submit.start()
        assert wait_for_signal(signal_out, submit), "the submit gate exited before its identity"
        go.set()  # the submit holds the identity and is queued for the slot the check holds
        gate.join(HANG)
        submit.join(HANG)
        assert not gate.is_alive() and not submit.is_alive(), "the two gates deadlocked"
    finally:
        if submit.is_alive():
            submit.kill()
            submit.join()
    assert submit.exitcode == 0 and result_out.recv() == 0
    assert outcome == {"rc": 0, "releases": 1}  # the check gave its slot back exactly once
    # Only the submit ran, holding its identity and the slot; the check reused its verdict.
    assert _runs(state) == ["submit (1, ['slot-0'])"] and calls == []
    out = capsys.readouterr().out
    assert "waited for another gate's run of this tree; re-observing before dispatch" in out
    assert "unit: exact-tree verdict reused" in out
    assert held(slots) == (0, [])


def test_a_submit_arriving_during_a_check_waits_on_identity_alone_and_reuses_it(
    slots, hive, state, monkeypatch
):
    ctx = process_context()
    signal_out, signal_in = ctx.Pipe(duplex=False)
    result_out, result_in = ctx.Pipe(duplex=False)
    submit = ctx.Process(
        target=_submit_gate,
        args=(str(slots), str(hive), str(state), signal_in, result_in, True),
    )

    def ran(_command: str) -> None:
        # The check runs holding the slot and the identity; the submit finds the identity busy
        # (and only then waits for it, holding nothing) before this run may finish.
        submit.start()
        assert wait_for_signal(signal_out, submit), "the submit gate exited before the identity"

    _clean_checkout_seams(monkeypatch.setattr, hive, state, slots, "check", ran=ran)
    _selective_seams(monkeypatch, state)
    calls: list = []
    try:
        with hold_host_slot({}, phase="check") as lease:
            assert _check(lease, calls) == 0
            assert lease.releases == 0  # nothing to wait for: the permit was never given back
        submit.join(HANG)
        assert not submit.is_alive(), "the submit never got the identity"
    finally:
        if submit.is_alive():
            submit.kill()
            submit.join()
    assert submit.exitcode == 0 and result_out.recv() == 0
    assert calls == [CMD] and _runs(state) == ["check (1, ['slot-0'])"]  # the submit reused it
    assert held(slots) == (0, [])


def test_two_checks_of_one_tree_on_one_slot_both_complete_and_the_second_reuses(
    slots, hive, state, monkeypatch
):
    second_queued = threading.Event()

    def ran(_command: str) -> None:
        second.start()
        second_queued.wait()

    _clean_checkout_seams(monkeypatch.setattr, hive, state, slots, "check", ran=ran)
    _selective_seams(monkeypatch, state)
    calls: dict = {"first": [], "second": []}
    results: dict = {}

    def check(name: str) -> None:
        if name == "second":
            second_queued.set()  # the first still holds the slot: this waits for it, alone
        with hold_host_slot({}, phase="check") as lease:
            results[name] = (_check(lease, calls[name]), lease.releases)

    second = threading.Thread(target=check, args=("second",), daemon=True)
    first = _start(lambda: check("first"))
    first.join(HANG)
    second.join(HANG)
    assert not first.is_alive() and not second.is_alive(), "the two checks deadlocked"
    assert results == {"first": (0, 0), "second": (0, 0)}
    assert calls == {"first": [CMD], "second": []}  # the second saw the verdict at admission
    assert held(slots) == (0, [])


# ---- the rules behind the rows -----------------------------------------------------------------


def test_a_check_takes_its_identities_once_before_any_key_and_keys_take_none(
    hive, state, monkeypatch, tmp_path
):
    """Under a free host every identity is taken without waiting, sorted, and kept across the
    keys and the precheck; no key's clean checkout takes one again, nor a second permit."""
    commands = ("just attest-lint", "just attest-docs", "just attest-unit")
    _clean_checkout_seams(monkeypatch.setattr, hive, state, tmp_path, "check")
    _selective_seams(monkeypatch, state, *commands)
    precheck = "just precheck"
    monkeypatch.setattr(selective_validation, "precheck_cmd", lambda *a: precheck)
    fake, calls = InMemoryAdmission(1), []
    with validation_admission_port.use_admission(fake):
        with hold_host_slot({}, phase="check") as lease:
            assert _check(lease, calls) == 0
    assert sorted(calls) == sorted([precheck, *commands])
    order = sorted(cmd_hash(c) for c in (*commands, precheck))
    identities = [(str(hive), TREE, digest) for digest in order]
    assert fake.events == [
        ("host-enter", ("check", 0)),
        *[("identity-enter", key) for key in identities],
        *[("identity-exit", key) for key in reversed(identities)],
        ("host-exit", ("check", 0)),
    ]


def test_a_busy_identity_gives_the_permit_back_and_takes_it_again_after():
    """In-memory: the holder takes the identity, then waits for the only permit, which the
    gate gives back; the gate takes it again only after it holds every identity."""
    fake = InMemoryAdmission(1)
    busy, free = ("/hive", "tree", "b-cmd"), ("/hive", "tree", "a-cmd")
    holding, admitted = threading.Event(), threading.Event()

    def holder() -> None:
        admitted.wait()
        with fake.identity_lock(*busy):
            holding.set()
            with fake.host_slot({}, phase="holder"):
                pass

    thread = _start(holder)
    outcome: dict = {}

    def gate() -> None:
        with validation_admission_port.use_admission(fake):
            with hold_host_slot({}, phase="check") as lease:
                admitted.set()
                holding.wait()
                with hold_identities("/hive", "tree", ["b-cmd", "a-cmd"]) as waited:
                    outcome.update(waited=waited, slot=lease.slot, releases=lease.releases)

    runner = _start(gate)
    runner.join(HANG)
    thread.join(HANG)
    assert not runner.is_alive() and not thread.is_alive(), "the gate and the holder deadlocked"
    assert outcome == {"waited": True, "slot": 0, "releases": 1}
    events = fake.events
    gave_back = events.index(("host-exit", ("check", 0)))
    took_again = events.index(("host-enter", ("check", 0)), gave_back)
    # The first try takes the free identity, finds the other busy and releases the free one,
    # all before the permit goes back; nothing is waited for while the permit is held.
    first_free = events.index(("identity-enter", free))
    assert events.index(("identity-busy", busy)) > first_free
    assert events.index(("identity-exit", free)) < gave_back
    # The holder gets the permit only after the gate gave it back, and releases its identity.
    holder_in = events.index(("host-enter", ("holder", 0)))
    assert gave_back < holder_in < events.index(("identity-exit", busy))
    # The gate takes the permit again only once it holds both identities.
    takes = [i for i, event in enumerate(events) if event[0] == "identity-enter" and i > gave_back]
    assert [events[i][1] for i in takes] == [free, busy] and max(takes) < took_again
    assert events[-1] == ("host-exit", ("check", 0))


def test_the_lock_order_is_asserted_under_a_lifecycle_permit():
    fake = InMemoryAdmission(2)
    with validation_admission_port.use_admission(fake):
        assert validation_admission_port.admission() is fake  # no permit, nothing held: as today
        with hold_host_slot({}, phase="check"):
            port = validation_admission_port.admission()
            with pytest.raises(LockOrderViolation, match="identity before host slot"):
                port.identity_lock("/hive", "tree", "cmd")
            with pytest.raises(LockOrderViolation, match="no nested permit"):
                port.host_slot({}, phase="merge")
            with pytest.raises(LockOrderViolation, match="already holds a host permit"):
                with hold_host_slot({}, phase="check"):
                    pass  # pragma: no cover - refused before the slot
            with port.identity_lock("/hive", "tree", "cmd", blocking=False):  # never waits
                pass
            with hold_identities("/hive", "tree", ["cmd"]) as waited:
                assert waited is False
                with port.identity_lock("/hive", "tree", "cmd"):  # held by the gate
                    pass
        assert validation_admission_port.admission() is fake
    assert [event for event, _ in fake.events] == [
        "host-enter",
        "identity-enter",
        "identity-exit",
        "identity-enter",
        "identity-exit",
        "host-exit",
    ]


def test_a_thread_under_another_threads_permit_never_waits_for_an_identity():
    """The side-by-side shape: a key thread runs under the gate's permit.  It finds the gate's
    identities held; a busy one it was not given is refused, never waited for."""
    fake = InMemoryAdmission(1)
    outcome: list = []

    def key_thread(lease: HostPermit, digest: str) -> None:
        try:
            with hold_identities("/hive", "tree", [digest], permit=lease) as waited:
                port = validation_admission_port.admission()
                with port.identity_lock("/hive", "tree", digest):
                    outcome.append((digest, waited))
        except LockOrderViolation as exc:
            outcome.append((digest, str(exc)))

    with validation_admission_port.use_admission(fake):
        with hold_host_slot({}, phase="check") as lease:
            with hold_identities("/hive", "tree", ["held"]):
                thread = _start(lambda: key_thread(lease, "held"))
                thread.join(HANG)
            with fake.identity_lock("/hive", "tree", "busy"):
                thread = _start(lambda: key_thread(lease, "busy"))
                thread.join(HANG)
            assert lease.releases == 0 and lease.holding
    assert outcome[0] == ("held", False)
    assert outcome[1][0] == "busy" and "another thread's host permit" in outcome[1][1]


def test_a_remote_placement_inside_a_gate_hold_takes_nothing_more():
    fake = InMemoryAdmission(1)
    with validation_admission_port.use_admission(fake):
        with hold_host_slot({}, phase="check"), hold_identities("/hive", "tree", ["cmd"]):
            with remote_placement("/hive", "tree", "cmd"):
                pass
            with remote_placement("/hive", "tree", "cmd"):  # again: still the gate's
                pass
    assert [event for event, _ in fake.events].count("identity-enter") == 1


def test_an_interrupted_wait_leaves_the_permit_released():
    fake = InMemoryAdmission(1)
    with validation_admission_port.use_admission(fake):
        with hold_host_slot({}, phase="check") as lease:
            with pytest.raises(KeyboardInterrupt):
                with lease.released():
                    raise KeyboardInterrupt
            assert not lease.holding and fake.held == 0
    assert fake.events == [("host-enter", ("check", 0)), ("host-exit", ("check", 0))]


def test_the_flock_identity_lock_never_waits_when_asked_not_to(slots, hive):
    adapter = validation_admission_port.admission()
    with adapter.identity_lock(hive, TREE, "cmd"):
        with pytest.raises(IdentityBusy):
            with adapter.identity_lock(hive, TREE, "cmd", blocking=False):
                pass  # pragma: no cover - refused on enter
        assert held(slots) == (1, [])
    with adapter.identity_lock(hive, TREE, "cmd", blocking=False):
        assert held(slots) == (1, [])
    assert held(slots) == (0, [])
