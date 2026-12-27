"""With intake on, every verb that ends in an intake hook loads intake before its first write
(bh-iqqfuu).

The hooks run after the claim or the landing and nothing records a lost milestone again, so an
intake that cannot be loaded has to stop the verb while nothing has changed. A finder ahead of the
others watches the one import: it takes what the hive looks like at that moment, or refuses it.
"""

from __future__ import annotations

import inspect
import sys

import pytest
import typer

import beadhive
from beadhive import config_store, host, intake_services, work, work_intake
from beadhive.config_consumer_ports import work_settings
from test_work import (
    CONFIG_YAML,
    _git,
    _land_two_bead_molecule,
    _mol_branch,
    _submit_and_approve_batch,
    _take_to_approved,
    fakebd,
    hive,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]  # the shared fixtures, re-exported for pytest

ON = (
    "intake:\n  external:\n    enabled: true\n    outbox: {enabled: true}\n"
    "    milestones: {draft_on_start: true}\n"
)
_NAME = "beadhive.intake_services"


@pytest.fixture(autouse=True)
def _minted_host_identity():
    host.mint_if_needed()


def _state(hive, fakebd) -> str:
    """Everything a claim or a merge writes: refs, worktrees, beads, their states and gates."""
    return repr(
        (
            _git("for-each-ref", cwd=hive.main).stdout,
            _git("worktree", "list", "--porcelain", cwd=hive.main).stdout,
            sorted(fakebd.beads.items()),
            sorted(fakebd.states.items()),
            fakebd.gates,
        )
    )


class _Watch:
    def __init__(self, hive, fakebd, *, missing: bool) -> None:
        self.hive, self.fakebd, self.missing = hive, fakebd, missing
        self.at: list[str] = []

    def find_spec(self, name, path=None, target=None):
        if name == _NAME:
            self.at.append(_state(self.hive, self.fakebd))
            if self.missing:
                raise ModuleNotFoundError(f"planted: {name} is gone", name=name)
        return None


def _unload(monkeypatch, hive, fakebd, *, missing: bool = False) -> _Watch:
    """As at a fresh startup: the next ``from . import intake_services`` really imports."""
    monkeypatch.delitem(sys.modules, _NAME)
    monkeypatch.delattr(beadhive, "intake_services")
    watch = _Watch(hive, fakebd, missing=missing)
    monkeypatch.setattr(sys, "meta_path", [watch, *sys.meta_path])
    return watch


def _enable(hive, section: str = ON) -> None:
    hive.cfg_path.write_text(CONFIG_YAML + section)
    config_store.clear_load_cache()


def _claim(hive, fakebd, monkeypatch):
    fakebd.seed("mr-1", title="t")
    return lambda: work.claim(bead="mr-1", as_="dev/alice", hive="myrepo")


def _claim_direct(hive, fakebd, monkeypatch):
    """The entry the Herdr dispatch takes, past ``claim``."""
    fakebd.seed("mr-1", title="t")
    return lambda: work._claim_single_bead(work_settings.load(), "myrepo", "mr-1", "dev/alice")


def _claim_group(hive, fakebd, monkeypatch):
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:g"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:g"])
    return lambda: work.claim(bead="", as_="dev/alice", group="mr-1.1,mr-1.2", hive="myrepo")


def _claim_collapse(hive, fakebd, monkeypatch):
    fakebd.seed("mr-1", title="e", issue_type="epic")
    fakebd.seed("mr-1.1", title="a", parent="mr-1")
    return lambda: work.claim(bead="", as_="dev/alice", collapse="mr-1", hive="myrepo")


def _start(hive, fakebd, monkeypatch):
    fakebd.seed("mr-epic", title="e", issue_type="epic")
    fakebd.states["mr-epic"] = {"kickoff": "approved"}
    return lambda: work.start(epic="mr-epic", as_="disp/lead", hive="myrepo")


def _next(hive, fakebd, monkeypatch):
    fakebd.seed("mr-1", title="t")
    ready = [{"id": "mr-1", "status": "open", "assignee": "", "issue_type": "task"}]
    monkeypatch.setattr(work.bd_cli, "ready_rows", lambda *a, **k: ready)
    return lambda: work.next_(as_="dev/alice", hive="myrepo")


def _merge(hive, fakebd, monkeypatch):
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    return lambda: work.merge(bead="mr-10", hive="myrepo", rm=False, molecule=False)


def _merge_group(hive, fakebd, monkeypatch):
    _submit_and_approve_batch(hive, fakebd)
    return lambda: work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")


def _merge_molecule(hive, fakebd, monkeypatch):
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    return lambda: work.merge(bead="mr-1", hive="myrepo", molecule=True)


def _finish(hive, fakebd, monkeypatch):
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    return lambda: work.finish(epic="mr-1", hive="myrepo")


VERBS = [
    _claim,
    _claim_direct,
    _claim_group,
    _claim_collapse,
    _start,
    _next,
    _merge,
    _merge_group,
    _merge_molecule,
    _finish,
]


@pytest.mark.parametrize("verb", VERBS, ids=lambda f: f.__name__[1:])
def test_intake_is_loaded_before_the_first_write(hive, fakebd, monkeypatch, verb) -> None:
    _enable(hive)
    run = verb(hive, fakebd, monkeypatch)
    before = _state(hive, fakebd)
    watch = _unload(monkeypatch, hive, fakebd)

    run()

    assert _NAME in sys.modules
    assert watch.at == [before]
    assert _state(hive, fakebd) != before  # the verb did write


@pytest.mark.parametrize("verb", VERBS, ids=lambda f: f.__name__[1:])
def test_an_intake_that_cannot_load_stops_the_verb_before_it_writes(
    hive, fakebd, monkeypatch, capsys, verb
) -> None:
    _enable(hive)
    run = verb(hive, fakebd, monkeypatch)
    before = _state(hive, fakebd)
    _unload(monkeypatch, hive, fakebd, missing=True)
    capsys.readouterr()

    with pytest.raises(typer.Exit) as stopped:
        run()

    assert stopped.value.exit_code == 1
    assert _state(hive, fakebd) == before
    assert "intake could not be loaded" in capsys.readouterr().err


@pytest.mark.parametrize("verb", VERBS, ids=lambda f: f.__name__[1:])
def test_with_intake_off_no_verb_loads_it(hive, fakebd, monkeypatch, verb) -> None:
    run = verb(hive, fakebd, monkeypatch)
    _unload(monkeypatch, hive, fakebd)

    run()

    assert _NAME not in sys.modules


def test_the_batch_size_default_is_the_owners() -> None:
    """``work_intake`` and the CLI option spell it so that startup loads no intake."""
    owner = intake_services.DEFAULT_REVIEW_BATCH_SIZE
    assert inspect.signature(work_intake.triage_review).parameters["batch_size"].default == owner
    option = inspect.signature(work.triage_review_cmd).parameters["batch_size"].default
    assert option.default == owner
