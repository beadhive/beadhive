"""With intake on, every verb that ends in an intake hook loads intake before its first write
(bh-iqqfuu).

The hooks run after the claim or the landing and nothing records a lost milestone again, so an
intake that cannot be loaded has to stop the verb while nothing has changed. A finder ahead of the
others watches the one import: it takes what the hive looks like at that moment, or refuses it.
"""

from __future__ import annotations

import builtins
import dataclasses
import importlib
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import typer

import beadhive
from beadhive import bd as bd_mod
from beadhive import config_store, host, intake_services, work, work_intake
from beadhive.adapters.intake import documents
from beadhive.config_consumer_ports import work_settings
from beadhive.modules.intake import IssueBinding, IssueStatus, SourceSnapshot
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
    "    milestones: {draft_on_start: true, draft_on_merge: true}\n"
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
    def __init__(self, hive, fakebd, *, error: Exception | None) -> None:
        self.hive, self.fakebd, self.error = hive, fakebd, error
        self.at: list[str] = []

    def find_spec(self, name, path=None, target=None):
        if name == _NAME:
            self.at.append(_state(self.hive, self.fakebd))
            if self.error:
                raise self.error
        return None


def _unload(monkeypatch, hive, fakebd, *, error: Exception | None = None) -> _Watch:
    """As at a fresh startup: the next ``from . import intake_services`` really imports."""
    monkeypatch.delitem(sys.modules, _NAME)
    monkeypatch.delattr(beadhive, "intake_services")
    watch = _Watch(hive, fakebd, error=error)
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


@pytest.mark.parametrize(
    "error",
    [ModuleNotFoundError("planted: the file is gone"), SyntaxError("planted: half-written")],
    ids=["missing", "half-written"],
)
@pytest.mark.parametrize("verb", VERBS, ids=lambda f: f.__name__[1:])
def test_an_intake_that_cannot_load_stops_the_verb_before_it_writes(
    hive, fakebd, monkeypatch, capsys, verb, error
) -> None:
    _enable(hive)
    run = verb(hive, fakebd, monkeypatch)
    before = _state(hive, fakebd)
    _unload(monkeypatch, hive, fakebd, error=error)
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


# -- nothing else arrives late -------------------------------------------------------------------

#: beadhive modules a hook may still be the first to import. Startup held neither before
#: bh-iqqfuu either, so a hook could always lose its milestone to them.
LATE: dict[str, str] = {
    "beadhive.host_lease": "guard imports it inside its writer checks; seen late on `start` only",
    "beadhive.hive_forward": "fence_data imports it when a held session or a reset asks",
    "beadhive.hive_sync_settings": "state_unpublished imports it to mark a write unpublished",
}


@pytest.fixture(scope="module")
def at_first_write() -> set[str]:
    """What a fresh process holds when a verb writes: the installed entrypoint up to a ``work``
    command, and ``load_hooks``."""
    script = (
        "import json, sys\n"
        "from beadhive.cli_entrypoint import main\n"
        "sys.argv = ['bh', 'work', 'merge', '--help']\n"
        "try:\n"
        "    main()\n"
        "except SystemExit:\n"
        "    pass\n"
        "from beadhive import work_intake\n"
        "work_intake.load_hooks({'intake': {'external': {'enabled': True}}})\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    source = Path(beadhive.__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(source)},
        check=True,
        capture_output=True,
        text=True,
    )
    return set(json.loads(result.stdout.splitlines()[-1]))


def _record_imports(monkeypatch) -> tuple[set[str], set[str]]:
    """The beadhive modules that imports name, loaded already or not (this test process has
    nearly all of them, so ``sys.modules`` could not tell): those the verb itself names before
    its first hook, and those a claim or merge hook names."""
    own: set[str] = set()
    hooked: set[str] = set()
    inside: list[str] = []
    real_import, real_import_module = builtins.__import__, importlib.import_module

    def note(name: str) -> None:
        if name.split(".")[0] != "beadhive" or name not in sys.modules:
            return
        if inside:
            hooked.add(name)
        elif not hooked:
            own.add(name)

    def recording_import(name, globals=None, locals=None, fromlist=(), level=0):
        module = real_import(name, globals, locals, fromlist, level)
        if level:
            name = importlib.util.resolve_name("." * level + name, globals["__package__"])
        note(name)
        for item in fromlist or ():
            note(f"{name}.{item}")
        return module

    def recording_import_module(name, package=None):
        module = real_import_module(name, package)
        note(module.__name__)
        return module

    def watched(hook):
        def run(*args, **kwargs):
            inside.append(hook.__name__)
            try:
                return hook(*args, **kwargs)
            finally:
                inside.pop()

        return run

    for name in ("on_work_claimed", "on_work_merged"):
        monkeypatch.setattr(work_intake, name, watched(getattr(work_intake, name)))
    monkeypatch.setattr(builtins, "__import__", recording_import)
    monkeypatch.setattr(importlib, "import_module", recording_import_module)
    return own, hooked


def _link_a_report(monkeypatch, fakebd, work_id: str) -> None:
    """A bound report tracking ``work_id``, so the hook goes all the way to its writes."""
    fakebd.seed(
        "rep-1",
        title="login is broken",
        labels=["intake:accepted", "origin:github", "delivery:pending"],
        external_ref="https://example.invalid/o/r/issues/1",
        metadata={
            documents.SOURCE_KEY: documents.source_document(
                IssueBinding("", "github", "o/r", "https://example.invalid/o/r/issues/1", "1"),
                SourceSnapshot("login is broken", "", IssueStatus.OPEN, "r1"),
            )
        },
        dependencies=[{"depends_on_id": work_id, "type": "tracks"}],
    )
    inner = bd_mod._run

    def run(cmd, **kwargs):
        if cmd[:1] == ["bd"] and "dep" in cmd and "list" in cmd and work_id in cmd:
            up = [a for a in cmd if a in ("up", "--direction=up")]
            rows = [fakebd.beads["rep-1"]] if up else []
            return subprocess.CompletedProcess(cmd, 0, json.dumps(rows), "")
        return inner(cmd, **kwargs)

    monkeypatch.setattr(bd_mod, "_run", run)


#: each verb with the bead its report tracks
HOOKED = [
    (_claim, "mr-1"),
    (_claim_direct, "mr-1"),
    (_claim_group, "mr-1.1"),
    (_claim_collapse, "mr-1.1"),
    (_start, "mr-epic"),
    (_next, "mr-1"),
    (_merge, "mr-10"),
    (_merge_group, "mr-1.1"),
    (_merge_molecule, "mr-1"),
    (_finish, "mr-1"),
]


@pytest.mark.parametrize(("verb", "tracked"), HOOKED, ids=[f.__name__[1:] for f, _ in HOOKED])
def test_no_hook_imports_a_module_the_write_did_not_already_have(
    hive, fakebd, monkeypatch, capsys, at_first_write, verb, tracked
) -> None:
    """A module first loaded by a hook can fail after the write, which loses the milestone. This
    catches any such module, not only the ones ``load_hooks`` names today."""
    _enable(hive)
    if verb is _merge_group:  # a batch lands in a container: make that the canonical branch
        base = "work:\n  integration_branch: wt/bead/epic/mr-1\n"
        hive.cfg_path.write_text(CONFIG_YAML.replace("work:\n", base) + ON)
        config_store.clear_load_cache()
    run = verb(hive, fakebd, monkeypatch)
    _link_a_report(monkeypatch, fakebd, tracked)
    # the fake hive has one store, where a record is refused and the hook would stop early
    posture = intake_services.store_posture
    monkeypatch.setattr(
        intake_services,
        "store_posture",
        lambda *a, **k: dataclasses.replace(posture(*a, **k), published=False),
    )
    own, hooked = _record_imports(monkeypatch)
    before = len(fakebd.calls)
    capsys.readouterr()

    run()

    err = capsys.readouterr().err
    assert "⚠ intake" not in err, err
    wrote = [args for _actor, args in fakebd.calls[before:] if "rep-1" in args]
    # the outbox was written, so the hook went all the way
    assert any(args[:1] == ["update"] and "--metadata" in args for args in wrote), (
        wrote
    )  # it went all the way
    assert hooked, "the hook ran and was watched"
    late = sorted(hooked - own - at_first_write - set(LATE))
    assert late == [], f"first imported by a hook, after the write: {late}"


def test_the_batch_size_default_is_the_owners() -> None:
    """``work_intake`` and the CLI option spell it so that startup loads no intake."""
    owner = intake_services.DEFAULT_REVIEW_BATCH_SIZE
    assert inspect.signature(work_intake.triage_review).parameters["batch_size"].default == owner
    option = inspect.signature(work.triage_review_cmd).parameters["batch_size"].default
    assert option.default == owner
