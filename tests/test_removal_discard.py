"""Removing a worktree or a clone on purpose refuses to delete files found nowhere else
unless ``--discard`` is given (bh-9yrn.4).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``. Every planted file holds a dummy
value.

| Command | Holds unique files | With --discard | Test |
|---|---|---|---|
| ``work abandon --rm`` | refused, bead and tree unchanged | removed, named | ``*abandon*`` |
| ``work abandon`` | files stay | as today | ``*abandon_without_rm*`` |
| ``worktree rm`` | refused | removed, named | ``*worktree_rm*[plain]`` |
| ``worktree rm --force`` | refused the same way | removed | ``*worktree_rm*[force]`` |
| ``hive retire``, ``hive reclaim`` | refused before any change | goes on | ``*hive_*`` |
| ``--purge``: the main clone | refused before any change | goes on | ``*purge*`` |
| The scan cannot finish | refused, reason | goes on | ``*cannot_finish*`` |
| Nothing unique | as today | as today | ``*nothing_unique*`` |
| Written during the scan | kept | | ``*during_the_scan*`` |
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import typer

from beadhive import host, precious, retire, safety, work, worktree
from beadhive.config_consumer_ports import work_settings
from beadhive.identity import workspace_root
from test_hive_retire import _add_managed_worktree, _is_registered, _make_clone, _register
from test_work import _TEMPLATE_EPIC, _git, _wt, fakebd, hive
from test_worktree_precious_removal import DUMMY, _bead, _epic, _merge, _write

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]  # the shared fixtures, re-exported for pytest

BEAD = "mr-7"
EXCLUDE = ".env\n*.key\nother/\n"


@pytest.fixture(autouse=True)
def _minted_host_identity(monkeypatch):
    host.mint_if_needed()
    for key in [k for k in os.environ if k.startswith("GIT_") and k != "GIT_WORKSPACE"]:
        monkeypatch.delenv(key)


def _exclude(clone: Path) -> None:
    (clone / ".git" / "info" / "exclude").write_text(EXCLUDE)


def _held(tree: Path) -> None:
    _write(tree, ".env")
    _write(tree, "other/deploy.key")


HELD_NAMES = [f".env ({len(DUMMY)} bytes)", f"other/deploy.key ({len(DUMMY)} bytes)"]


def _says(text: str, *wanted: str) -> None:
    for item in wanted:
        assert item in text, f"{item!r} is not in:\n{text}"
    assert DUMMY.strip() not in text


def _output(capsys) -> str:
    captured = capsys.readouterr()
    return captured.out + captured.err


def _released(hive, fakebd, monkeypatch):
    """A claimed bead released again, its worktree left in place."""
    _exclude(hive.main)
    fakebd.seed(BEAD, title="t")
    work.claim(bead=BEAD, as_="", hive="myrepo")
    tree = _wt(hive, BEAD)
    monkeypatch.setenv("BH_DEV", fakebd.beads[BEAD]["assignee"])
    work.abandon(bead=BEAD, hive="myrepo", rm=False, discard=False)
    return tree


def _abandon(discard=False):
    work.abandon(bead=BEAD, hive="myrepo", rm=True, discard=discard)


def _bead_state(fakebd):
    return dict(fakebd.beads[BEAD]), dict(fakebd.states.get(BEAD, {}))


@pytest.mark.parametrize("plant", ["ignored", "uncommitted"])
def test_abandon_rm_refuses_and_changes_nothing(hive, fakebd, capsys, monkeypatch, plant):
    tree = _released(hive, fakebd, monkeypatch)
    if plant == "ignored":
        _held(tree)
        names = HELD_NAMES
    else:
        _write(tree, "notes.txt")
        names = [f"notes.txt ({len(DUMMY)} bytes)"]
    fakebd.states.pop(BEAD, None)
    before = _bead_state(fakebd)
    capsys.readouterr()

    with pytest.raises(typer.Exit) as refused:
        _abandon()

    assert refused.value.exit_code != 0
    assert tree.exists() and _bead_state(fakebd) == before
    _says(_output(capsys), *names, f"work abandon {BEAD} --rm --discard", "nothing was changed")


def test_abandon_rm_discard_removes_and_names_what_it_deleted(hive, fakebd, capsys, monkeypatch):
    tree = _released(hive, fakebd, monkeypatch)
    _held(tree)
    capsys.readouterr()

    _abandon(discard=True)

    assert not tree.exists()
    assert fakebd.states[BEAD]["review"] == "abandoned"
    _says(_output(capsys), "discarded", *HELD_NAMES)


def test_abandon_without_rm_keeps_the_files(hive, fakebd, monkeypatch):
    tree = _claimed(hive, fakebd, _held)
    monkeypatch.setenv("BH_DEV", fakebd.beads[BEAD]["assignee"])

    work.abandon(bead=BEAD, hive="myrepo", rm=False, discard=False)

    assert (tree / ".env").exists() and fakebd.beads[BEAD]["assignee"] == ""


def _claimed(hive, fakebd, plant):
    _exclude(hive.main)
    fakebd.seed(BEAD, title="t")
    work.claim(bead=BEAD, as_="", hive="myrepo")
    tree = _wt(hive, BEAD)
    plant(tree)
    return tree


@pytest.mark.parametrize("force", [False, True], ids=["plain", "force"])
def test_worktree_rm_refuses_then_discards(hive, fakebd, capsys, force):
    tree = _claimed(hive, fakebd, _held)
    capsys.readouterr()

    with pytest.raises(typer.Exit) as refused:
        worktree.remove("myrepo", BEAD, force)

    assert refused.value.exit_code != 0 and (tree / "other" / "deploy.key").exists()
    command = f"worktree rm {BEAD} --hive mr{' --force' if force else ''} --discard"
    _says(_output(capsys), *HELD_NAMES, command)

    worktree.remove("myrepo", BEAD, force, discard=True)

    assert not tree.exists()
    _says(_output(capsys), "discarded", *HELD_NAMES)


def test_the_printed_rm_command_works_on_a_tree_that_is_also_dirty(hive, fakebd, capsys):
    def plant(tree):
        _held(tree)
        _write(tree, "notes.txt")

    tree = _claimed(hive, fakebd, plant)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", BEAD)

    _says(_output(capsys), f"worktree rm {BEAD} --hive mr --force --discard", "uncommitted")
    worktree.remove("myrepo", BEAD, True, discard=True)
    assert not tree.exists()


def test_worktree_rm_json_reports_the_refusal_and_the_discard(hive, fakebd, capsys):
    tree = _claimed(hive, fakebd, _held)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", BEAD, False, True)

    refused = json.loads(capsys.readouterr().out)
    assert refused["removed"] is False and tree.exists()
    assert {item["path"]: item["bytes"] for item in refused["held"]} == {
        ".env": len(DUMMY),
        "other/deploy.key": len(DUMMY),
    }

    worktree.remove("myrepo", BEAD, False, True, discard=True)

    done = json.loads(capsys.readouterr().out)
    assert done["removed"] is True
    assert [item["path"] for item in done["discarded"]] == [".env", "other/deploy.key"]


def test_worktree_rm_force_alone_still_removes_uncommitted_work(hive, fakebd):
    tree = _claimed(hive, fakebd, lambda t: _write(t, "notes.txt"))

    worktree.remove("myrepo", BEAD, True)

    assert not tree.exists()


def test_worktree_rm_keeps_untracked_files_the_git_config_hides(hive, fakebd):
    tree = _claimed(hive, fakebd, lambda t: _write(t, "notes.txt"))
    _git("config", "status.showUntrackedFiles", "no", cwd=hive.main)

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", BEAD)

    assert (tree / "notes.txt").exists()


def test_worktree_rm_refuses_when_its_preflight_cannot_tell(hive, fakebd, capsys, monkeypatch):
    tree = _claimed(hive, fakebd, lambda t: None)

    def broken(*args, **kwargs):
        raise OSError("planted")

    monkeypatch.setattr(worktree, "_classify_entry", broken)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", BEAD)

    assert tree.exists()
    _says(_output(capsys), "could not be checked (OSError)", "--force")


@pytest.mark.parametrize("command", ["worktree-rm", "abandon"])
def test_a_scan_that_cannot_finish_refuses_until_discarded(
    hive, fakebd, capsys, monkeypatch, command
):
    tree = _released(hive, fakebd, monkeypatch)
    _write(tree, "other/plain.txt")
    monkeypatch.setattr(precious, "_SCAN_ENTRY_LIMIT", 0)
    remove = {
        "worktree-rm": lambda discard: worktree.remove("myrepo", BEAD, discard=discard),
        "abandon": _abandon,
    }[command]
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        remove(False)

    assert tree.exists()
    _says(_output(capsys), "scan limit of 0 entries reached", "--discard")

    remove(True)

    assert not tree.exists()
    _says(_output(capsys), "removed without a complete check: ")


def test_nothing_unique_is_removed_as_today(hive, fakebd, capsys, monkeypatch):
    tree = _released(hive, fakebd, monkeypatch)
    _write(tree, "other/plain.txt")
    capsys.readouterr()

    _abandon()

    assert not tree.exists()
    assert "discarded" not in _output(capsys)


def test_the_limit_message_does_not_promise_a_silent_delete(hive, fakebd, capsys, monkeypatch):
    _claimed(hive, fakebd, lambda t: None)
    monkeypatch.setenv("BH_WORKTREES_MAX_LIVE", "1")
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.add(hive="myrepo", bead="mr-99")

    _says(_output(capsys), "abandon <id> --rm", "refuses while a tree holds files")


# ---- merge and finish: the status is asked after the scan -----------------------------------


@pytest.mark.parametrize("kind", ["tracked-edit", "untracked"])
@pytest.mark.parametrize("flow", ["merge", "finish"])
def test_work_written_during_the_scan_is_not_reclaimed(
    hive, fakebd, capsys, monkeypatch, flow, kind
):
    tree = {"merge": _bead, "finish": _epic}[flow](hive, fakebd)
    tracked = _git("ls-files", cwd=tree).stdout.split()[0]
    target = tracked if kind == "tracked-edit" else "notes.txt"
    scan = precious.scan_worktree

    def write_after_scan(*args):
        found = scan(*args)
        _write(tree, target, "written during the scan\n")
        return found

    monkeypatch.setattr(precious, "scan_worktree", write_after_scan)

    if flow == "merge":
        _merge(hive)
    else:
        work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")

    assert (tree / target).read_text() == "written during the scan\n", _output(capsys)


# ---- hive retire and reclaim ----------------------------------------------------------------

OPERATIONS = {"retire": retire.retire_hive, "reclaim": retire.reclaim_hive}


@pytest.fixture
def beads(monkeypatch):
    """The hive's bead store, answering for the two planted worktrees."""
    from beadhive_worktrees.testing import InMemoryBeadStateLookup

    record = {"status": "closed", "close_reason": "merged"}
    store = InMemoryBeadStateLookup({"seed": record, "clean": record, "held": record})
    monkeypatch.setattr(worktree.worktree_state_adapters, "BEAD_STATE_LOOKUP", store)


def _hive_with_trees(plant):
    clone, _remote = _make_clone()
    _register()
    _exclude(clone)
    clean = _add_managed_worktree(clone, "clean", dirty=False)
    tree = _add_managed_worktree(clone, "held", dirty=False)
    plant(tree)
    for branch in ("wt/clean", "wt/held"):  # pushed, so the safety gate has nothing to say
        _git("branch", "--set-upstream-to=origin/main", branch, cwd=clone)
    return clone, clean, tree


def _untouched(clone, *trees):
    assert clone.exists() and all(tree.exists() for tree in trees) and _is_registered()
    assert not (Path(workspace_root()) / ".archived").exists()


@pytest.mark.parametrize("purge", [False, True], ids=["archive", "purge"])
@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_hive_teardown_refuses_before_anything_then_discards(
    world, beads, capsys, operation, purge
):
    clone, clean, tree = _hive_with_trees(_held)
    capsys.readouterr()

    with pytest.raises(typer.Exit) as refused:
        OPERATIONS[operation]("mr", purge=purge)

    assert refused.value.exit_code != 0
    _untouched(clone, clean, tree)
    flags = " --purge" if purge else ""
    _says(_output(capsys), str(tree), *HELD_NAMES, f"hive {operation} mr{flags} --discard")

    plan = OPERATIONS[operation]("mr", purge=purge, discard=True)

    assert plan.successful and not clean.exists() and not tree.exists() and not clone.exists()
    _says(_output(capsys), "discarded", *HELD_NAMES)


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_purge_refuses_for_what_the_main_clone_holds(world, beads, capsys, operation):
    clone, clean, tree = _hive_with_trees(lambda t: None)
    _held(clone)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        OPERATIONS[operation]("mr", purge=True)

    _untouched(clone, clean, tree)
    _says(_output(capsys), str(clone), *HELD_NAMES, f"hive {operation} mr --purge --discard")

    OPERATIONS[operation]("mr", purge=True, discard=True)

    assert not clone.exists()
    _says(_output(capsys), "discarded", *HELD_NAMES)


def test_an_archive_keeps_the_main_clone_files_and_is_not_refused(world, beads):
    clone, _clean, _tree = _hive_with_trees(lambda t: None)
    _held(clone)

    plan = retire.retire_hive("mr")

    assert (Path(plan.archived_to) / "other" / "deploy.key").exists()


def test_hive_teardown_that_cannot_finish_its_scan_waits_for_discard(
    world, beads, capsys, monkeypatch
):
    clone, clean, tree = _hive_with_trees(lambda t: _write(t, "other/plain.txt"))
    monkeypatch.setattr(precious, "_SCAN_ENTRY_LIMIT", 0)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        retire.retire_hive("mr")

    _untouched(clone, clean, tree)
    _says(_output(capsys), "scan limit of 0 entries reached", "--discard")

    retire.retire_hive("mr", discard=True)

    assert not tree.exists()


def test_a_dry_run_reports_the_refusal(world, beads, capsys):
    clone, clean, tree = _hive_with_trees(_held)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        retire.retire_hive("mr", dry_run=True)

    _untouched(clone, clean, tree)
    _says(_output(capsys), *HELD_NAMES)


def _write_after_scan(monkeypatch, tree, path="notes.txt"):
    scan = precious.scan_worktree

    def scan_then_write(scanned, *args):
        found = scan(scanned, *args)
        if Path(scanned) == tree:
            _write(tree, path, "written during the scan\n")
        return found

    monkeypatch.setattr(precious, "scan_worktree", scan_then_write)


@pytest.mark.parametrize("command", ["worktree-rm", "abandon"])
def test_work_written_during_the_scan_is_not_removed(hive, fakebd, monkeypatch, command):
    tree = _released(hive, fakebd, monkeypatch)
    _write_after_scan(monkeypatch, tree)

    with pytest.raises(typer.Exit):
        _abandon() if command == "abandon" else worktree.remove("myrepo", BEAD)

    assert (tree / "notes.txt").exists()


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_hive_work_written_during_the_scan_is_not_removed(world, beads, monkeypatch, operation):
    clone, _clean, tree = _hive_with_trees(lambda t: None)
    _write_after_scan(monkeypatch, tree)

    with pytest.raises(typer.Exit):
        OPERATIONS[operation]("mr")

    assert (tree / "notes.txt").exists() and clone.exists() and _is_registered()


def test_a_file_that_reaches_the_clone_after_the_gate_stops_the_purge(world, beads, monkeypatch):
    clone, _clean, _tree = _hive_with_trees(lambda t: None)
    teardown = retire.teardown_worktrees

    def teardown_then_write(prefix, **kwargs):
        result = teardown(prefix, **kwargs)
        if not kwargs.get("dry_run"):
            _write(clone, ".env")
        return result

    monkeypatch.setattr(retire, "teardown_worktrees", teardown_then_write)

    with pytest.raises(typer.Exit):
        retire.retire_hive("mr", purge=True)

    assert (clone / ".env").exists() and _is_registered()


def test_a_nested_repository_is_held_like_a_file(hive, fakebd, capsys):
    def plant(tree):
        _git("init", "-q", str(tree / "other" / "checkout"), cwd=tree)

    tree = _claimed(hive, fakebd, plant)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", BEAD, True)

    assert tree.exists()
    _says(_output(capsys), "other/checkout/ (nested git repository)")


# -- what does not hold a purge of the main clone ---------------------------------------------

BIG = "x" * (2 * 1024 * 1024)
JSONL = ".beads/issues.jsonl"


def _server_beads(clone, *, mode="server"):
    """The layout of a hive that tracks ``.beads/``, with only files that are written again."""
    _write(clone, ".git/info/exclude", ".beads/\n.bh/\n")
    _write(clone, ".beads/metadata.json", json.dumps({"dolt_mode": mode}))
    _git("add", "-f", ".beads/metadata.json", cwd=clone)
    _git("commit", "-q", "-m", "beads", cwd=clone)
    _git("push", "-q", "origin", "main", cwd=clone)
    for path in [*precious.PURGE_REWRITTEN, JSONL]:
        _write(clone, path, BIG if path.endswith(("jsonl", ".gitignore", "otel.env")) else "d\n")


def _purge_findings(clone) -> list[str]:
    cfg = work_settings.load()
    loss = worktree.removal_loss(cfg, cfg["managed_repos"][-1], clone, purge=True)
    return [item.path for item in loss.files]


def test_every_path_that_does_not_hold_a_purge_says_who_writes_it_again():
    assert all(reason.strip() for reason in precious.PURGE_REWRITTEN.values())
    assert not any(set("*?[") & set(path) for path in precious.PURGE_REWRITTEN)


@pytest.mark.parametrize("path", [*precious.PURGE_REWRITTEN, JSONL])
def test_a_listed_path_is_released_and_an_unknown_file_beside_it_holds(world, path):
    clone, _remote = _make_clone()
    _register()
    (clone / ".git" / "info" / "exclude").write_text(".beads/\n.bh/\n")
    _write(clone, ".beads/metadata.json", json.dumps({"dolt_mode": "server"}))
    _write(clone, path, BIG)

    left = [".beads/metadata.json"] if path.startswith(".beads/") else []
    assert _purge_findings(clone) == left

    _write(clone, f"{path.rsplit('/', 1)[0]}/planted.txt")
    # deeper than one folder down, the line names that folder
    folder = path.split("/")
    beside = f"{folder[0]}/{folder[1]}/" if len(folder) > 2 else f"{folder[0]}/planted.txt"
    assert _purge_findings(clone) == sorted([*left, beside])


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_purge_goes_on_when_only_rewritten_files_are_there(world, beads, monkeypatch, operation):
    clone, _clean, _tree = _hive_with_trees(lambda t: None)
    _server_beads(clone)
    # the safety gate's question about the store is not this test's: there is none to ask
    monkeypatch.setattr(safety, "_bd_dolt_status_payload", lambda path: None)

    OPERATIONS[operation]("mr", purge=True)

    assert not clone.exists()


def test_the_scan_alone_would_have_held_those_files(world):
    clone, _remote = _make_clone()
    _register()
    _server_beads(clone)

    cfg = work_settings.load()
    held = worktree.removal_loss(cfg, cfg["managed_repos"][-1], clone)

    assert [item.path for item in held.files] == [".beads/.gitignore", JSONL, ".bh/"]


@pytest.mark.parametrize(
    "extra",
    [
        {".beads/config.yaml": "no-db: true\n"},
        {".beads/config.yaml": "not: [yaml\n"},
        {".beads/metadata.json": json.dumps({"dolt_mode": "embedded"})},
        {".beads/metadata.json": "{"},
        {".beads/dolt/kept": "d\n"},
        {".beads/embeddeddolt.pre-migrate-1/kept": "d\n"},
    ],
    ids=["no-db", "bad-config", "embedded", "bad-metadata", "server-folder", "aside"],
)
def test_the_jsonl_holds_unless_it_is_an_export_of_a_server_store(world, extra):
    clone, _remote = _make_clone()
    _register()
    _server_beads(clone)
    for path, text in extra.items():
        _write(clone, path, text)

    assert JSONL in _purge_findings(clone)


def test_a_beads_store_in_the_clone_holds_a_purge(world, beads, capsys):
    """Its changes may be on no remote, and nothing here can tell."""
    clone, clean, tree = _hive_with_trees(lambda t: None)
    _server_beads(clone, mode="embedded")
    _write(clone, ".beads/embeddeddolt/beads/.dolt/noms/manifest")
    capsys.readouterr()

    with pytest.raises(typer.Exit):  # --confirm answers the safety gate, not for files
        retire.retire_hive("mr", purge=True, confirm=True)

    _untouched(clone, clean, tree)
    _says(_output(capsys), ".beads/embeddeddolt/beads/", "nested dolt repository", "--discard")


def test_a_repository_is_named_once(world):
    clone, _remote = _make_clone()
    _register()
    _server_beads(clone)
    _write(clone, ".beads/dolt/.dolt/noms/manifest", BIG)
    _git("add", "-f", ".beads/metadata.json", cwd=clone)

    found = _purge_findings(clone)

    assert found.count(".beads/dolt/") == 1


def test_the_refusal_names_what_to_look_at_before_bh_folders(world):
    clone, _remote = _make_clone()
    _register()
    _server_beads(clone)
    _write(clone, ".git/info/exclude", ".beads/\n.bh/\nother/\n")
    for number in range(30):
        _write(clone, f".bh/validation/runs/run-{number}/gate.log")
    _write(clone, "other/deploy.key")

    found = _purge_findings(clone)

    assert found == ["other/deploy.key", ".bh/validation/"]


# -- a refusal leaves everything as it was, here and on the remote ------------------------------


def _remote_refs() -> str:
    return _git("for-each-ref", cwd=Path(workspace_root()) / "_remotes" / "myrepo.git").stdout


@pytest.mark.parametrize("blocked_by", ["held-file", "archive-exists"])
@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_a_refusal_with_backup_has_pushed_nothing(world, beads, operation, blocked_by):
    clone, clean, tree = _hive_with_trees(_held if blocked_by == "held-file" else lambda t: None)
    if blocked_by == "archive-exists":
        (retire._archive_dir(work_settings.load()) / "github" / "myorg" / "myrepo").mkdir(
            parents=True
        )
    _write(clone, "unpushed.txt")
    _git("add", "unpushed.txt", cwd=clone)
    _git("commit", "-q", "-m", "unpushed", cwd=clone)
    before = _remote_refs(), _git("for-each-ref", cwd=clone).stdout

    with pytest.raises(typer.Exit):
        OPERATIONS[operation]("mr", backup=True)

    assert (_remote_refs(), _git("for-each-ref", cwd=clone).stdout) == before
    assert clean.exists() and tree.exists() and clone.exists() and _is_registered()


def _during_teardown(monkeypatch, *, before=None, after=None):
    """Run *before* and *after* around the real (not dry-run) worktree teardown."""
    teardown = retire.teardown_worktrees

    def wrapped(prefix, **kwargs):
        real = not kwargs.get("dry_run")
        if real and before:
            before()
        result = teardown(prefix, **kwargs)
        if real and after:
            after()
        return result

    monkeypatch.setattr(retire, "teardown_worktrees", wrapped)


@pytest.mark.parametrize("meanwhile", ["edit", "new-file", "commit"])
def test_purge_with_discard_still_keeps_work_done_meanwhile(world, beads, monkeypatch, meanwhile):
    clone, _clean, _tree = _hive_with_trees(lambda t: None)
    _held(clone)
    name = "file.txt" if meanwhile == "edit" else "later.txt"

    def work_on_the_clone():
        _write(clone, name, "written during the teardown\n")
        if meanwhile == "commit":
            _git("add", name, cwd=clone)
            _git("commit", "-q", "-m", "later", cwd=clone)

    _during_teardown(monkeypatch, after=work_on_the_clone)

    with pytest.raises(typer.Exit):
        retire.retire_hive("mr", purge=True, discard=True)

    assert (clone / name).read_text() == "written during the teardown\n"
    assert _is_registered()


def test_abandon_rm_asks_again_right_before_the_removal(hive, fakebd, capsys, monkeypatch):
    from beadhive import work_lifecycle

    tree = _released(hive, fakebd, monkeypatch)
    check = work_lifecycle.ShellWorkspace.check_removal

    def check_then_write(self, bead):
        check(self, bead)
        _write(tree, ".env")

    monkeypatch.setattr(work_lifecycle.ShellWorkspace, "check_removal", check_then_write)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        _abandon()

    assert (tree / ".env").exists()
    _says(_output(capsys), "The worktree was kept")


def test_work_status_is_asked_after_the_scan(hive, fakebd, monkeypatch):
    tree = _claimed(hive, fakebd, lambda t: None)
    _write_after_scan(monkeypatch, tree)
    cfg = work_settings.load()
    entry = worktree.locate(cfg, "myrepo", BEAD)[0]

    loss = worktree.removal_loss(cfg, entry, tree, uncommitted=True)

    assert [item.path for item in loss.files] == ["notes.txt"]


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_a_refused_dry_run_prints_a_dry_run_command(world, beads, capsys, operation):
    _hive_with_trees(_held)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        OPERATIONS[operation]("mr", dry_run=True)

    _says(_output(capsys), f"hive {operation} mr --dry-run --discard")


def test_retire_names_what_it_really_deleted(world, beads, capsys, monkeypatch):
    clone, clean, _tree = _hive_with_trees(lambda t: None)
    _held(clone)
    _during_teardown(
        monkeypatch,
        before=lambda: _write(clean, "other/late.key"),
        after=lambda: _write(clone, "other/later.key"),
    )
    capsys.readouterr()

    retire.retire_hive("mr", purge=True, discard=True)

    assert not clone.exists()
    _says(_output(capsys), "other/late.key", "other/later.key")


def test_host_retire_keeps_a_hive_with_unique_files_and_says_how_to_go_on(world, beads, capsys):
    from beadhive import host_retire

    clone, clean, tree = _hive_with_trees(_held)
    capsys.readouterr()

    step = host_retire._step_reclaim_hives(
        work_settings.load(), dry_run=False, backup=False, confirm=True, purge=False
    )

    assert step.status == "failed"
    _untouched(clone, clean, tree)
    _says(_output(capsys), "hive reclaim", "--discard")


def _locked(tree: Path) -> str:
    _git("worktree", "lock", str(tree), cwd=tree)
    return "it is locked"


def _symlinked(tree: Path) -> str:
    moved = tree.with_name(f"{tree.name}-moved")
    tree.rename(moved)
    tree.symlink_to(moved)
    return "it is a symbolic link"


def _read_only_folder(tree: Path) -> str:
    _write(tree, "other/cache/module.txt")
    (tree / "other" / "cache").chmod(0o500)
    return "cannot be read or changed"


def _unreadable_folder(tree: Path) -> str:
    _write(tree, "other/sealed/module.txt")
    (tree / "other" / "sealed").chmod(0)
    return "cannot be read or changed"


BLOCKERS = [_locked, _symlinked, _read_only_folder, _unreadable_folder]


def _unseal(tree: Path) -> None:
    for name in ("cache", "sealed"):
        if (tree / "other" / name).exists():
            (tree / "other" / name).chmod(0o700)


@pytest.mark.parametrize("block", BLOCKERS)
def test_worktree_rm_discard_says_why_it_cannot_and_deletes_nothing(hive, fakebd, capsys, block):
    tree = _claimed(hive, fakebd, _held)
    why = block(tree)
    capsys.readouterr()

    try:
        with pytest.raises(typer.Exit):
            worktree.remove("myrepo", BEAD, force=True, discard=True)

        assert (tree / ".env").exists() and (tree / ".git").exists()
        _says(_output(capsys), why, "Nothing was removed")
    finally:
        _unseal(tree)


@pytest.mark.parametrize("block", BLOCKERS)
def test_retire_discard_says_why_it_cannot_before_anything(world, beads, capsys, block):
    clone, clean, tree = _hive_with_trees(_held)
    why = block(tree)
    capsys.readouterr()

    try:
        with pytest.raises(typer.Exit):
            retire.retire_hive("mr", discard=True)

        _untouched(clone, clean, tree)
        assert (tree / ".env").exists()
        _says(_output(capsys), why)
    finally:
        _unseal(tree)


@pytest.mark.parametrize("block", BLOCKERS)
def test_abandon_rm_discard_says_why_it_cannot(hive, fakebd, capsys, monkeypatch, block):
    tree = _released(hive, fakebd, monkeypatch)
    _held(tree)
    why = block(tree)
    before = _bead_state(fakebd)
    capsys.readouterr()

    try:
        with pytest.raises(typer.Exit):
            _abandon(discard=True)

        assert (tree / ".env").exists() and _bead_state(fakebd) == before
        _says(_output(capsys), why)
    finally:
        _unseal(tree)
