"""``bh work merge`` wires the merge of one bead to the ``finish`` column (trust ADR Amendment
PE.4; bh-op1a3u).

The real merge verb over a real git hive, evaluator and router. Faked: the tracker, the catalog,
the impact receipt, the key checkouts and the remote runtime, whose every run is cancelled as
soon as it is sent, so each key falls back. What the mark turns on is then visible: the signal
handler around dispatch and the side-by-side group for the fallen-back keys.

| Path | Test |
|---|---|
| The land: merge, then the post-merge gate | ``test_the_bead_merge_gates_with_the_mark`` |
| A rerun over a landed bead whose gate was interrupted | ``test_a_rerun_over_a_landed_bead_*`` |
| ``finish`` listed nowhere | ``test_a_merge_with_finish_not_listed_*`` |
| A plain merge of an epic | ``test_a_plain_merge_of_an_epic_*`` |
"""

from __future__ import annotations

import signal

import pytest
from tests import test_selective_validation as _sv
from tests import test_validation_remote_red_router as _rr
from tests import test_work as _w

from beadhive import (
    host,
    selective_validation,
    validation_broker_engine,
    validation_key_runner,
    work,
)
from beadhive.bootstrap import attested_validation
from beadhive.modules.config.contracts import AttestConfig
from beadhive.validation_side_by_side import GroupResult, KeyOutcome

hive = _w.hive
fakebd = _w.fakebd

KEYS = ("stateful", "rust")


@pytest.fixture(autouse=True)
def _host():
    host.mint_if_needed()


class _Seen:
    """What the post-merge gate did."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.marks: list[bool] = []
        self.handlers: list[str] = []
        self.groups: list[list[str]] = []
        self.alone: list[str] = []
        self.interrupt = False


def _wire(monkeypatch, tmp_path, *, listed: bool = True) -> _Seen:
    """Call after the bead is approved: from here on the hive gates per key and routes."""
    seen = _Seen()
    attest = AttestConfig.model_validate(
        {"keys": [{"name": n, "cmd": f"just attest-{n}", "policy": "required"} for n in KEYS]}
    )
    monkeypatch.setattr(selective_validation, "configured", lambda *_a, **_k: True)
    monkeypatch.setattr(selective_validation.config, "attest_config", lambda *_a: attest)
    monkeypatch.setattr(selective_validation, "impact_resolver", lambda *_a, **_k: _sv._Resolver())
    monkeypatch.setattr(selective_validation, "historical_costs", lambda *_a: {})
    monkeypatch.setattr(attested_validation, "may_accept_at", lambda *_a: listed)

    class Cancelled(_rr.SignedFake):
        def submit(self, request):
            seen.handlers.append(getattr(signal.getsignal(signal.SIGTERM), "__qualname__", ""))
            seen.sent.extend(item.key for item in request.keys)
            ref = super().submit(request)
            self.cancel(ref)
            return ref

    backend = Cancelled(workdir=tmp_path / "remote-runs", repository=_rr.REPOSITORY, name="gh")

    def gate_router(*_a, **kwargs):
        seen.marks.append(bool(kwargs.get("lands_bead")))
        router, _lines = _rr.router(tmp_path, _rr.Trust({"*": "local"}), backend, boundary="finish")
        return router

    monkeypatch.setattr(selective_validation, "_gate_router", gate_router)

    def alone(_self, cmd: str) -> int:
        if seen.interrupt:
            raise KeyboardInterrupt
        seen.alone.append(cmd)
        return 0

    def run_group(_self, _engine, keys, *, report, **_k):
        if seen.interrupt:
            raise KeyboardInterrupt
        seen.groups.append(sorted(key.name for key in keys))
        result = GroupResult()
        for key in keys:
            result.outcomes[key.name] = KeyOutcome(key.name, 0, 1.0)
            report(result.outcomes[key.name])
        return result

    monkeypatch.setattr(validation_key_runner.CheckoutKeyRunner, "__call__", alone)
    monkeypatch.setattr(validation_key_runner.CheckoutKeyRunner, "run_group", run_group)
    monkeypatch.setattr(validation_broker_engine, "local_engine", lambda *_a, **_k: object())
    return seen


def _merge(bead: str) -> None:
    work.merge(bead=bead, hive="myrepo", rm=False, molecule=False)


def _assert_marked(seen: _Seen) -> None:
    assert seen.marks and all(seen.marks)
    assert sorted(seen.sent) == sorted(KEYS)
    assert seen.handlers and all("_unwind_on_signal" in name for name in seen.handlers)
    assert seen.groups == [sorted(KEYS)] and seen.alone == []


def test_the_bead_merge_gates_with_the_mark(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("mr-10", title="t", issue_type="task")
    _w._take_to_approved(hive, fakebd, "mr-10")
    seen = _wire(monkeypatch, tmp_path)

    _merge("mr-10")

    _assert_marked(seen)
    assert fakebd.beads["mr-10"]["status"] == "closed"


def test_a_rerun_over_a_landed_bead_gates_with_the_mark(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("mr-11", title="t", issue_type="task")
    _w._take_to_approved(hive, fakebd, "mr-11")
    seen = _wire(monkeypatch, tmp_path)
    seen.interrupt = True
    with pytest.raises(KeyboardInterrupt):
        _merge("mr-11")
    # The interrupt leaves the merge on main, not validated, and the bead open.
    subject = _w._git("log", "-1", "--format=%s", "main", cwd=hive.main).stdout.strip()
    assert subject == "chore(merge): bead mr-11"
    assert fakebd.beads["mr-11"]["status"] != "closed"

    seen = _wire(monkeypatch, tmp_path / "rerun")
    _merge("mr-11")

    _assert_marked(seen)
    assert fakebd.beads["mr-11"]["status"] == "closed"


def test_a_merge_with_finish_not_listed_has_no_mark(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("mr-12", title="t", issue_type="task")
    _w._take_to_approved(hive, fakebd, "mr-12")
    seen = _wire(monkeypatch, tmp_path, listed=False)

    _merge("mr-12")

    assert seen.marks and not any(seen.marks)
    assert not any("_unwind_on_signal" in name for name in seen.handlers)
    assert fakebd.beads["mr-12"]["status"] == "closed"


def test_a_plain_merge_of_an_epic_has_no_mark(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("mr-1", title="epic", issue_type="epic")
    _w._mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="t", parent="mr-1", issue_type="task")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _w._commit(_w._wt_of(hive, "mr-1.1"), "feat: landed child work")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    _merge("mr-1.1")
    _w._git("checkout", "-q", "main", cwd=hive.main)  # the merge parked the clone on the container
    work.claim(bead="mr-1", as_="disp/one", hive="myrepo")
    work.submit(bead="mr-1", hive="myrepo")
    fakebd.approve("mr-1")
    seen = _wire(monkeypatch, tmp_path)

    _merge("mr-1")

    subject = _w._git("log", "-1", "--format=%s", "main", cwd=hive.main).stdout.strip()
    assert "mr-1" in subject  # it did land, as a plain merge does today
    assert seen.marks and not any(seen.marks)
    assert not any("_unwind_on_signal" in name for name in seen.handlers)
