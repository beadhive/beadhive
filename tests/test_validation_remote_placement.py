"""A remote gate placement takes the identity lock and no host slot (bh-nzyd59, routing ADR item 8).

Every row runs on the REAL flock adapter (``BH_VALIDATION_SLOT_ROOT`` under ``tmp_path``, one host
slot) and reads the kernel locks back with a non-blocking probe; the remote side is the in-memory
``FakeRemoteBackend`` and a real route ledger.  No sleeps and no timing assertions: a waiter is
released by an event or a pipe, never by a deadline.

| Check | Expected | Tests |
|---|---|---|
| Two gates for one identity, both remote | serialized on identity; no host slot held |
  ``test_two_remote_gates_for_one_identity_serialize_and_hold_no_host_slot`` |
| Remote gate plus an unrelated local gate, 1 slot | both proceed; only the local one holds it |
  ``test_a_remote_gate_and_an_unrelated_local_gate_share_a_one_slot_host`` |
| Remote placement falls back to local | host slot before running; identity not re-entered |
  ``test_a_remote_key_that_falls_back_takes_a_slot_and_never_reenters_its_identity`` |
| Dead owner | identity lock released; reclaim unchanged |
  ``test_a_dead_owners_identity_lock_is_released_and_its_request_still_reclaimed`` |
| Local-only gates | today's admission, byte for byte |
  ``test_a_gate_that_places_nothing_remote_is_admitted_exactly_as_today`` |
"""

from __future__ import annotations

import fcntl
import signal
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from beadhive import selective_validation, validation_admission_port, worktree_verify
from beadhive.modules.config.contracts import ValidationRoutingConfig
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.route_ledger import RouteLedger
from beadhive.modules.work.application.validation_admission_fake import InMemoryAdmission
from beadhive.modules.work.application.validation_router import (
    Candidate,
    GateKey,
    Pacing,
    RouterIO,
    ValidationRouter,
)
from beadhive.modules.work.contracts.trust_seam import Accepted
from beadhive.validation_admission_port import remote_placement
from beadhive.validation_ledger import cmd_hash
from harness.processes import process_context, wait_for_signal

pytestmark = pytest.mark.reads_host(kinds=["proc"])

TREE = "a" * 40
OTHER_TREE = "c" * 40
COMMIT = "b" * 40
CANDIDATE = Candidate(tree=TREE, commit=COMMIT, bead="bh-x")


def cmd(name: str) -> str:
    return f"just attest-{name}"


def key(name: str) -> GateKey:
    return GateKey(name, cmd_hash(cmd(name)))


class Trust:
    """Counts every local entry and the remote entries named; accepts every remote green."""

    trust: dict = {}
    problems: tuple = ()

    def __init__(self, *remote_keys: str) -> None:
        self.remote_keys = set(remote_keys)

    def counts(self, entry, key, boundary) -> bool:
        return entry.type == "local" or key in self.remote_keys

    def attest(self, entry, key, boundary, tree, cmd_hash, result):
        return Accepted(entry, key, boundary, tree, cmd_hash)


class Clock:
    """Monotonic seconds that only ``sleep`` moves; each sleep advances the fake's runs."""

    def __init__(self, backend: FakeRemoteBackend) -> None:
        self.now = 0.0
        self.backend = backend

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        for run in list(self.backend._runs.values()):
            self.backend.advance(run.ref)


def table() -> ValidationRoutingConfig:
    return ValidationRoutingConfig.model_validate(
        {
            "enabled": True,
            "advisory_shadow": False,
            "backends": [
                {"name": "gh-a", "type": "gh-actions", "repository": "example/example"},
                {"name": "loc", "type": "local"},
            ],
        }
    )


def routed(root: Path, hive: Path, *remote_keys: str, hold=None, **fake_kw):
    """A router over one fake remote ``gh-a`` and a local entry, holding identities through the
    admission port's ``remote_placement`` for ``hive`` (what ``selective_validation`` binds)."""
    backend = FakeRemoteBackend(workdir=root / "gh-a", name="gh-a", **fake_kw)
    clock = Clock(backend)
    io = RouterIO(
        backends={"gh-a": backend},
        clock=clock,
        sleep=clock.sleep,
        echo=lambda _line: None,
        warn=lambda _line: None,
        pacing=Pacing(first_delay=1, factor=1, max_delay=1, find_within=5),
        hold_identity=hold or (lambda tree, digest: remote_placement(hive, tree, digest)),
    )
    ledger = RouteLedger(root / "routes", now=lambda: 1000.0)
    return ValidationRouter(table(), Trust(*remote_keys), ledger, io, boundary="submit"), backend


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


def _clean_checkout_seams(monkeypatch, hive: Path, tree: str, runs: list, probe):
    """A reusable clean checkout of ``tree`` whose run records what ``probe`` reads."""
    monkeypatch.setattr(worktree_verify, "_branch_sha", lambda *_: COMMIT)
    monkeypatch.setattr(worktree_verify, "_reuse_verdict_hit", lambda *a, **k: False)
    monkeypatch.setattr(worktree_verify.registry, "hive_dir", lambda *_: hive)
    monkeypatch.setattr(worktree_verify.validation_ledger, "tree_of", lambda *_: tree)
    monkeypatch.setattr(worktree_verify.validation_records, "latest_run", lambda *a, **k: None)
    monkeypatch.setattr(worktree_verify.validation_bypass, "maybe_record", lambda *a, **k: None)
    monkeypatch.setattr(
        worktree_verify,
        "_impl_clean_checkout_unadmitted",
        lambda *a, **k: runs.append((probe(), k["permit"].slot)) or 0,
    )


def _local_gate(command: str) -> int:
    """A gate key's local run, as ``CheckoutKeyRunner`` makes it (identity, then host)."""
    return worktree_verify.impl_clean_checkout(
        {}, "wt/bead/issue/bh-x", command, cfg={}, reuse=True
    )


# ---- acceptance rows ---------------------------------------------------------------------------


def test_two_remote_gates_for_one_identity_serialize_and_hold_no_host_slot(slots, hive, tmp_path):
    first, first_backend = routed(tmp_path / "one", hive, "unit")
    second, second_backend = routed(tmp_path / "two", hive, "unit")
    gate = first.start([key("unit")], CANDIDATE)
    assert [r.backend.name for r in gate.remote] == ["gh-a"]
    assert held(slots) == (1, [])  # the identity, and no host slot

    entering, started = threading.Event(), []

    def second_gate():
        entering.set()
        started.append(second.start([key("unit")], CANDIDATE))

    waiter = threading.Thread(target=second_gate)
    waiter.start()
    try:
        assert entering.wait()
        # The first gate holds the identity until it closes: the second has dispatched nothing.
        assert second_backend._runs == {} and started == []
        assert held(slots) == (1, [])
        assert gate.finish(lambda _name: pytest.fail("accepted remotely")) == {"unit": 0}
        assert second_backend._runs == {}
    finally:
        gate.close()
        waiter.join()
    (later,) = started
    assert len(first_backend._runs) == len(second_backend._runs) == 1
    assert held(slots) == (1, [])  # now the second gate's identity, still no host slot
    assert later.finish(lambda _name: pytest.fail("accepted remotely")) == {"unit": 0}
    later.close()
    assert held(slots) == (0, [])


def test_a_remote_gate_and_an_unrelated_local_gate_share_a_one_slot_host(
    slots, hive, tmp_path, monkeypatch
):
    router, _backend = routed(tmp_path, hive, "unit")
    remote = router.start([key("unit")], CANDIDATE)
    runs: list = []
    _clean_checkout_seams(monkeypatch, hive, OTHER_TREE, runs, lambda: held(slots))
    try:
        assert held(slots) == (1, [])
        assert _local_gate(cmd("docs")) == 0  # proceeds with the remote gate still open
        assert remote.finish(lambda _name: pytest.fail("accepted remotely")) == {"unit": 0}
    finally:
        remote.close()
    # While it ran, the local gate held the only slot and its own identity, beside the remote's.
    assert runs == [((2, ["slot-0"]), 0)]
    assert held(slots) == (0, [])


class Spy:
    """The flock adapter, recording every call; re-entering an identity it holds fails loudly
    instead of waiting on itself (what a second ``flock`` from this process would do)."""

    def __init__(self, adapter) -> None:
        self.adapter = adapter
        self.calls: list[str] = []
        self.holding: set[tuple] = set()

    def configured_slots(self, cfg, entry=None):
        return self.adapter.configured_slots(cfg, entry)

    def host_slot(self, cfg, entry=None, *, phase="validation"):
        self.calls.append("host")
        return self.adapter.host_slot(cfg, entry, phase=phase)

    @contextmanager
    def identity_lock(self, hive, tree, command_hash, *, blocking=True):
        identity = (str(Path(hive).resolve()), tree, command_hash)
        assert identity not in self.holding, "the identity lock was re-entered"
        self.calls.append("identity")
        with self.adapter.identity_lock(hive, tree, command_hash, blocking=blocking):
            self.holding.add(identity)
            try:
                yield
            finally:
                self.holding.discard(identity)


def test_a_remote_key_that_falls_back_takes_a_slot_and_never_reenters_its_identity(
    slots, hive, tmp_path, monkeypatch
):
    """A remote red is a fallback: the key runs locally, under the host slot, inside the
    identity lock its placement already holds."""
    router, _backend = routed(tmp_path, hive, "unit", failing=frozenset({"unit-1-of-1"}))
    runs: list = []
    _clean_checkout_seams(monkeypatch, hive, TREE, runs, lambda: held(slots))
    spy = Spy(validation_admission_port.host_slots_at(slots))
    with validation_admission_port.use_admission(spy):
        gate = router.start([key("unit")], CANDIDATE)
        try:
            assert held(slots) == (1, []) and spy.calls == ["identity"]
            assert gate.finish(lambda name: _local_gate(cmd(name))) == {"unit": 0}
        finally:
            gate.close()
    assert spy.calls == ["identity", "host"]  # the slot is taken; the identity is not again
    assert runs == [((1, ["slot-0"]), 0)]  # the run held the slot and the one identity
    assert held(slots) == (0, [])


def _dead_owner(root: str, hive: str, entered, release) -> None:
    """A remote gate in its own process: dispatch, signal, then wait until killed."""
    router, _backend = routed(Path(root), Path(hive), "unit")
    gate = router.start([key("unit")], CANDIDATE)
    assert gate.remote
    entered.send(True)
    release.poll(None)


def test_a_dead_owners_identity_lock_is_released_and_its_request_still_reclaimed(
    slots, hive, tmp_path
):
    ctx = process_context()
    waiting, release = ctx.Pipe(duplex=False)
    entered, entered_signal = ctx.Pipe(duplex=False)
    child = ctx.Process(
        target=_dead_owner, args=(str(tmp_path), str(hive), entered_signal, waiting)
    )
    try:
        child.start()
        assert wait_for_signal(entered, child), "the gate exited before it placed its key"
        assert held(slots) == (1, [])
        child.kill()
        child.join()
        assert child.exitcode == -signal.SIGKILL
    finally:
        release.close()
        if child.is_alive():
            child.kill()
        child.join()
    assert held(slots) == (0, [])  # the kernel dropped the lock with the descriptor
    with remote_placement(hive, TREE, key("unit").cmd_hash):
        assert held(slots) == (1, [])
    # The route ledger's own orphan pass is untouched: the dead gate's request is released.
    ledger = RouteLedger(tmp_path / "routes", now=lambda: 1000.0)
    report = ledger.reclaim({}, lambda *_: None, max_age_s=1e9)
    assert [(r.action, r.note) for r in report] == [("pending", "no backend for entry")]
    (entry,) = ledger.entries()
    assert entry.state == "released" and entry.reason == "its requesting process died"


def test_a_gate_that_places_nothing_remote_is_admitted_exactly_as_today(
    hive, tmp_path, monkeypatch
):
    """No remote placement: the routed gate holds nothing, ``admission()`` is the adapter
    itself, and a key's local run records the same admission events as an unrouted one."""
    holds: list = []
    router, _backend = routed(tmp_path, hive, hold=lambda *a: holds.append(a))  # nothing counts
    runs: list = []
    _clean_checkout_seams(monkeypatch, hive, TREE, runs, lambda: None)

    unrouted = InMemoryAdmission(1)
    with validation_admission_port.use_admission(unrouted):
        assert _local_gate(cmd("unit")) == 0

    fake = InMemoryAdmission(1)
    with validation_admission_port.use_admission(fake):
        gate = router.start([key("unit")], CANDIDATE)
        try:
            assert gate.local == ["unit"] and gate.remote == []
            assert validation_admission_port.admission() is fake
            assert _local_gate(cmd("unit")) == 0
        finally:
            gate.close()
    assert holds == [] and gate.identities is None
    assert fake.events == unrouted.events
    assert [event for event, _ in fake.events] == [
        "identity-enter",
        "host-enter",
        "host-exit",
        "identity-exit",
    ]


# ---- the rules behind the rows -----------------------------------------------------------------


def test_a_mixed_gate_holds_every_key_identity_once_in_cmd_hash_order(hive, tmp_path):
    """Deadlock rule: all of the gate's identities at once, sorted, never one while waiting for
    another; the local key's run then finds its identity already held."""
    events: list = []

    @contextmanager
    def hold(tree, digest):
        events.append(("enter", tree, digest))
        yield
        events.append(("exit", tree, digest))

    router, _backend = routed(tmp_path, hive, "unit", hold=hold)
    keys = [key("lint"), key("docs"), key("unit")]  # input order differs from cmd_hash order
    assert [k.cmd_hash for k in keys] != sorted(k.cmd_hash for k in keys)
    gate = router.start(keys, CANDIDATE)
    assert sorted(gate.local) == ["docs", "lint"] and [r.keys for r in gate.remote] == [{"unit": 1}]
    order = sorted(k.cmd_hash for k in keys)
    assert events == [("enter", TREE, digest) for digest in order]
    gate.close()
    assert events[3:] == [("exit", TREE, digest) for digest in reversed(order)]
    gate.close()  # closing twice releases nothing twice
    assert len(events) == 6


def test_a_gate_that_fails_to_take_its_identities_places_nothing(hive, tmp_path):
    taken: list = []

    @contextmanager
    def hold(tree, digest):
        if taken:
            raise OSError("planted: the identity directory is unwritable")
        taken.append(digest)
        try:
            yield
        finally:
            taken.remove(digest)

    router, backend = routed(tmp_path, hive, "unit", "docs", hold=hold)
    with pytest.raises(OSError, match="planted"):
        router.start([key("unit"), key("docs")], CANDIDATE)
    assert taken == [] and backend._runs == {} and router.ledger.entries() == []


def test_a_partial_acquisition_failure_releases_the_taken_identities_explicitly(
    slots, hive, tmp_path
):
    """Not left to garbage collection: the raised error's traceback keeps the half-built stack
    alive, so only an explicit release frees the identity already taken."""
    digests = sorted(key(name).cmd_hash for name in ("unit", "docs"))

    def hold(tree, digest):
        if digest != digests[0]:
            raise OSError("planted: the second identity is unavailable")
        return remote_placement(hive, tree, digest)

    router, _backend = routed(tmp_path, hive, "unit", "docs", hold=hold)
    with pytest.raises(OSError, match="planted") as caught:
        router.start([key("unit"), key("docs")], CANDIDATE)
    assert caught.value.__traceback__ is not None  # keeps the frames, so GC cannot free the lock
    assert held(slots) == (0, [])
    assert list((slots / "identities").glob("*"))  # the first identity's lock file did exist


def test_the_port_bypasses_only_the_identity_a_placement_holds(slots, hive):
    spy = Spy(validation_admission_port.host_slots_at(slots))
    with validation_admission_port.use_admission(spy), remote_placement(hive, TREE, "unit"):
        port = validation_admission_port.admission()
        assert port is not spy
        with port.identity_lock(hive, TREE, "unit"):  # held: already satisfied
            assert held(slots) == (1, [])
        with port.identity_lock(hive, TREE, "docs"):  # not held: a real second lock
            assert held(slots) == (2, [])
        with port.host_slot({}) as permit:
            assert permit.slot == 0 and held(slots) == (1, ["slot-0"])
        assert port.configured_slots({}) == 1
        with pytest.raises(RuntimeError, match="already holds"):
            with remote_placement(hive, TREE, "unit"):
                pass  # pragma: no cover - refused before the lock
    assert spy.calls == ["identity", "identity", "host"]
    assert validation_admission_port.admission() is not spy
    assert held(slots) == (0, [])


def test_the_selective_gate_binds_remote_placements_to_its_hive(slots, hive, monkeypatch):
    from beadhive.bootstrap import validation_routing as routing

    seen: dict = {}
    monkeypatch.setattr(routing, "gate_router", lambda *a, **k: seen.update(k))
    monkeypatch.setattr(routing, "nested_request", lambda: False)
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)
    monkeypatch.setattr(selective_validation, "_route_durations", lambda *a: None)
    monkeypatch.setattr(worktree_verify.registry, "hive_dir", lambda *_: hive)
    cfg = {"work": {"gate": {"model": "keys"}, "validation_routing": {"enabled": True}}}

    selective_validation._gate_router({}, cfg, keys=[], pending=[], phase="submit", target_ref=None)

    spy = Spy(validation_admission_port.host_slots_at(slots))
    with validation_admission_port.use_admission(spy), seen["hold_identity"](TREE, "unit"):
        assert held(slots) == (1, [])
        with validation_admission_port.admission().identity_lock(hive, TREE, "unit"):
            assert held(slots) == (1, [])
    assert spy.calls == ["identity"] and held(slots) == (0, [])
