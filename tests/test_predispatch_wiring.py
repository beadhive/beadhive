"""``bh work submit``, ``merge``, ``bounce`` and ``abandon`` reach the runs sent ahead (trust ADR
Amendment PE.4, step 2b; bh-l7z0dv), and the merge's post-merge gate decides what stands on the
machine it runs on.

Real verbs over ``test_work``'s real git hive.  Faked: the tracker, the catalog, the impact
receipt, the key checkouts, the remote runtime, and the three ledger calls ``predispatch`` makes
(``test_predispatch`` drives those for real).

| Case | Tests |
|---|---|
| Submit sends for a leaf bead; never for an epic or its child | ``test_submit_sends_*``,
  ``test_submit_of_*`` |
| A send that fails: submit stands | ``test_a_send_that_fails_*`` |
| Off: nothing of it is called by any verb | ``test_off_*`` |
| Bounce and abandon stop the bead's runs | ``test_bounce_and_abandon_*`` |
| The wait is before the merge slot; what it spent reaches the gate | ``test_the_merge_waits_*`` |
| Bounced while the merge waited: refused, nothing lands | ``test_a_bounce_during_*`` |
| A wait that used the whole bound: nothing sent, run here | ``test_a_merge_that_waited_*`` |
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest
import typer
from tests import test_finish_column_wiring as _fw
from tests import test_work as _w

from beadhive import selective_validation, work, work_group, work_lifecycle
from beadhive.modules.work.application import predispatch

hive = _w.hive
fakebd = _w.fakebd
_host = _fw._host


class _Ahead:
    def __init__(self, monkeypatch) -> None:
        self.calls: list[tuple] = []
        self.runs: list = []
        self.boom = False
        monkeypatch.setattr(predispatch, "configured", lambda _cfg: True)
        monkeypatch.setattr(predispatch, "_rules", lambda _cfg: {"gh": {"merge_wait_seconds": 50}})
        monkeypatch.setattr(selective_validation, "send_ahead", self.send_ahead)
        monkeypatch.setattr(selective_validation, "predicted_runs", self.predicted_runs)
        monkeypatch.setattr(selective_validation, "cancel_predicted", self.cancel_predicted)
        monkeypatch.setattr(selective_validation, "per_key", lambda *_a: True)

    def send_ahead(self, _entry, _cfg, **kw):
        if self.boom:
            raise RuntimeError("no network")
        self.calls.append(("send", kw["bead"], kw["target_ref"]))
        return ["unit"]

    def predicted_runs(self, _entry, _cfg, bead, *, collect=False, errors=None):
        if collect:
            self.calls.append(("collect", bead))
            return []
        return list(self.runs)

    def cancel_predicted(self, _entry, _cfg, bead, *, keep_tree=""):
        self.calls.append(("cancel", bead, keep_tree))
        return 0

    def sent(self) -> list[tuple]:
        return [call for call in self.calls if call[0] == "send"]


def _ready(hive, fakebd, bead: str) -> None:
    fakebd.seed(bead, title="t", issue_type="task")
    work.claim(bead=bead, as_="", hive="myrepo")
    _w._commit(_w._wt_of(hive, bead), "feat: work")


def test_submit_sends_for_a_leaf_bead(hive, fakebd, monkeypatch, tmp_path):
    _ready(hive, fakebd, "pd-1")
    _fw._wire(monkeypatch, tmp_path)
    ahead = _Ahead(monkeypatch)

    work.submit(bead="pd-1", hive="myrepo")

    assert ahead.sent() == [("send", "pd-1", "main")]


def test_submit_of_a_child_of_an_epic_sends_nothing(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("pd-2", title="epic", issue_type="epic")
    _w._mol_branch(hive, "pd-2")
    fakebd.seed("pd-2.1", title="t", parent="pd-2", issue_type="task")
    work.claim(bead="pd-2.1", as_="", hive="myrepo")
    _w._commit(_w._wt_of(hive, "pd-2.1"), "feat: child work")
    _fw._wire(monkeypatch, tmp_path)
    ahead = _Ahead(monkeypatch)

    work.submit(bead="pd-2.1", hive="myrepo")

    assert ahead.sent() == []


def test_submit_of_an_epic_sends_nothing(hive, fakebd, monkeypatch, tmp_path):
    """Its base is the integration branch too: only the tracker's type keeps it out."""
    fakebd.seed("pd-12", title="epic", issue_type="epic")
    _w._mol_branch(hive, "pd-12")
    fakebd.seed("pd-12.1", title="t", parent="pd-12", issue_type="task")
    work.claim(bead="pd-12.1", as_="", hive="myrepo")
    _w._commit(_w._wt_of(hive, "pd-12.1"), "feat: child work")
    work.submit(bead="pd-12.1", hive="myrepo")
    fakebd.approve("pd-12.1")
    _fw._merge("pd-12.1")
    _w._git("checkout", "-q", "main", cwd=hive.main)
    work.claim(bead="pd-12", as_="disp/one", hive="myrepo")
    _fw._wire(monkeypatch, tmp_path)
    ahead = _Ahead(monkeypatch)

    work.submit(bead="pd-12", hive="myrepo")

    assert ahead.sent() == []


def test_a_send_that_fails_leaves_the_submit_standing(hive, fakebd, monkeypatch, tmp_path, capsys):
    _ready(hive, fakebd, "pd-3")
    _fw._wire(monkeypatch, tmp_path)
    ahead = _Ahead(monkeypatch)
    ahead.boom = True

    work.submit(bead="pd-3", hive="myrepo")

    out = capsys.readouterr()
    assert "submitted" in out.out and "nothing sent (RuntimeError" in out.err


def test_off_calls_nothing_in_any_verb(hive, fakebd, monkeypatch, tmp_path):
    def never(*_a, **_k):
        raise AssertionError("called")

    for name in ("send_ahead", "predicted_runs", "cancel_predicted", "merge_waited"):
        monkeypatch.setattr(selective_validation, name, never)
    _ready(hive, fakebd, "pd-4")
    _ready(hive, fakebd, "pd-5")
    work.submit(bead="pd-4", hive="myrepo")
    work.bounce(bead="pd-4", message="again", as_="rev/one", hive="myrepo")
    work.abandon(bead="pd-5", hive="myrepo", rm=False, discard=False)
    _ready(hive, fakebd, "pd-6")
    work.submit(bead="pd-6", hive="myrepo")
    fakebd.approve("pd-6")
    _fw._merge("pd-6")

    assert fakebd.beads["pd-6"]["status"] == "closed"


def test_bounce_and_abandon_stop_the_beads_runs(hive, fakebd, monkeypatch, tmp_path):
    _ready(hive, fakebd, "pd-7")
    _ready(hive, fakebd, "pd-8")
    work.submit(bead="pd-7", hive="myrepo")
    ahead = _Ahead(monkeypatch)

    work.bounce(bead="pd-7", message="again", as_="rev/one", hive="myrepo")
    work.abandon(bead="pd-8", hive="myrepo", rm=False, discard=False)

    assert ahead.calls == [("cancel", "pd-7", ""), ("cancel", "pd-8", "")]


def test_the_merge_waits_before_the_slot_and_the_gate_knows(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("pd-9", title="t", issue_type="task")
    _w._take_to_approved(hive, fakebd, "pd-9")
    _fw._wire(monkeypatch, tmp_path)
    ahead = _Ahead(monkeypatch)
    ahead.runs = [
        SimpleNamespace(ref=SimpleNamespace(tree="t"), keys=("unit",), cancel="abandoned")
    ]
    monkeypatch.setattr(predispatch, "wait", _timed(ahead, predispatch.wait))
    real_slot = work_group.merge_slot

    @contextlib.contextmanager
    def slot(*a, **k):
        ahead.calls.append(("slot",))
        with real_slot(*a, **k) as held:
            yield held

    monkeypatch.setattr(work.work_group, "merge_slot", slot)
    seen: list[tuple[float, bool]] = []
    real = selective_validation._gate_router

    routers: list = []

    def gate_router(*a, **k):
        seen.append(selective_validation._MERGE_WAITED.get())
        routers.append(real(*a, **k))
        return routers[-1]

    monkeypatch.setattr(selective_validation, "_gate_router", gate_router)

    _fw._merge("pd-9")

    kinds = [call[0] for call in ahead.calls]
    assert kinds.index("waited") < kinds.index("slot") and "collect" in kinds[: kinds.index("slot")]
    assert seen and set(seen) == {(7.0, False)}
    assert routers and all(router.waited == 7.0 for router in routers)


def _timed(ahead, real):
    def wait(*a, **k):
        real(*a, **k)
        ahead.calls.append(("waited",))
        return predispatch.Waited(7.0, False)

    return wait


def test_a_merge_that_waited_the_whole_bound_sends_nothing(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("pd-10", title="t", issue_type="task")
    _w._take_to_approved(hive, fakebd, "pd-10")
    seen = _fw._wire(monkeypatch, tmp_path)
    _Ahead(monkeypatch)
    monkeypatch.setattr(predispatch, "wait", lambda *_a, **_k: predispatch.Waited(50.0, True))

    _fw._merge("pd-10")

    assert seen.sent == [] and seen.groups == [sorted(_fw.KEYS)]
    assert fakebd.beads["pd-10"]["status"] == "closed"


def test_a_bounce_during_the_wait_refuses_the_merge(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("pd-13", title="t", issue_type="task")
    _w._take_to_approved(hive, fakebd, "pd-13")
    _Ahead(monkeypatch)
    before = _w._git("rev-parse", "main", cwd=hive.main).stdout.strip()

    def wait(*_a, **_k):
        work.bounce(bead="pd-13", message="stop", as_="rev/one", hive="myrepo")
        return predispatch.Waited(7.0, False, True)

    monkeypatch.setattr(predispatch, "wait", wait)

    with pytest.raises(typer.Exit):
        _fw._merge("pd-13")

    assert _w._git("rev-parse", "main", cwd=hive.main).stdout.strip() == before


def test_a_commit_made_while_the_merge_waited_refuses_it(hive, fakebd, monkeypatch, tmp_path):
    fakebd.seed("pd-14", title="t", issue_type="task")
    _w._take_to_approved(hive, fakebd, "pd-14")
    _Ahead(monkeypatch)
    before = _w._git("rev-parse", "main", cwd=hive.main).stdout.strip()

    def wait(*_a, **_k):
        _w._commit(_w._wt_of(hive, "pd-14"), "feat: after the approval")
        return predispatch.Waited(7.0, False, True)

    monkeypatch.setattr(predispatch, "wait", wait)

    with pytest.raises(typer.Exit):
        _fw._merge("pd-14")

    assert _w._git("rev-parse", "main", cwd=hive.main).stdout.strip() == before


@pytest.mark.parametrize("how", ["override", "group"])
def test_a_merge_that_takes_no_result_stops_the_runs(hive, fakebd, monkeypatch, tmp_path, how):
    fakebd.seed("pd-15", title="t", issue_type="task")
    _w._take_to_approved(hive, fakebd, "pd-15")
    _fw._wire(monkeypatch, tmp_path)
    ahead = _Ahead(monkeypatch)
    if how == "group":
        # The guards of a group merge are its own: the stand-in passes them.
        monkeypatch.setattr(work_group, "merge_group", lambda *a: a[-1](["pd-15", "pd-16x"]))
        work.merge(bead="", hive="myrepo", rm=False, molecule=False, group="pd-15,pd-16x")
    else:
        work.merge(
            bead="pd-15",
            hive="myrepo",
            rm=False,
            molecule=False,
            override_validation="planted reason",
            override_as="Alice Operator",
        )

    assert ("cancel", "pd-15", "") in ahead.calls
    assert "collect" not in [call[0] for call in ahead.calls]


def test_a_refused_group_merge_stops_no_run(hive, fakebd, monkeypatch, tmp_path):
    _ready(hive, fakebd, "pd-18")  # claimed alone: a group merge of it is refused
    ahead = _Ahead(monkeypatch)

    with pytest.raises(typer.Exit):
        work.merge(bead="", hive="myrepo", rm=False, molecule=False, group="pd-18")

    assert ahead.calls == []


def test_abandon_marks_the_release_before_it_stops_the_runs(hive, fakebd, monkeypatch, tmp_path):
    _ready(hive, fakebd, "pd-17")
    ahead = _Ahead(monkeypatch)
    monkeypatch.setattr(work_lifecycle, "mark_released", lambda *_a: ahead.calls.append(("mark",)))

    work.abandon(bead="pd-17", hive="myrepo", rm=False, discard=False)

    assert [call[0] for call in ahead.calls] == ["mark", "cancel"]


def test_a_group_merge_stops_its_members_runs_once_its_guards_passed(hive, fakebd, monkeypatch):
    _w._submit_and_approve_batch(hive, fakebd)
    ahead = _Ahead(monkeypatch)

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert [call for call in ahead.calls if call[0] == "cancel"] == [
        ("cancel", "mr-1.1", ""),
        ("cancel", "mr-1.2", ""),
    ]
