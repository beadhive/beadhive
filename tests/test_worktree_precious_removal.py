"""Removing a finished worktree keeps ignored files that exist nowhere else (bh-a5kqf7).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``. Every planted file holds a dummy
value. The four ways a finished worktree goes away are ``prune``, the prune that
``worktrees.max_live`` runs, ``merge`` and ``finish``.

| Worktree holds | Outcome | Test |
|---|---|---|
| Ignored env file, key or database at the root | kept, named | ``*_is_kept_*[at-the-root]`` |
| The same in build output, or beside installed packages | kept, named | ``[in-output]`` |
| The same in any other ignored folder | kept, named | ``[in-another-folder]`` |
| A nested repository inside an ignored folder | kept, named | ``[nested-repository]`` |
| Only ordinary output | removed | ``test_ordinary_output_*`` |
| An unreadable ignored folder, or a scan at its bound | kept, reason | ``*_cannot_finish_*`` |
| A link pointing out of the worktree | not followed | ``test_a_link_*`` |
| Files git does not ignore | as before | ``test_files_git_does_not_ignore_*`` |
"""

from __future__ import annotations

import contextlib
import os
from types import SimpleNamespace

import pytest
import typer

from beadhive import config_store, host, precious, work, worktree, worktree_cleanup
from test_work import (
    _TEMPLATE_EPIC,
    _commit,
    _git,
    _restored_landed_children,
    _wt,
    fakebd,
    hive,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]  # the shared fixtures, re-exported for pytest

BEAD = "mr-41"
DUMMY = "planted dummy value\n"
BIG = "x" * (2 * 1024 * 1024)
EXCLUDE = (
    ".env\n*.env\n*.key\n*.pem\n*.db\ndist/\nbuild/\ntarget/\n__pycache__/\nnode_modules/\n"
    ".venv/\nother/\nvendor/\n.mypy_cache/\n.repowise/\n.bh/\n"
)


@pytest.fixture(autouse=True)
def _minted_host_identity(monkeypatch):
    host.mint_if_needed()
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)


def _write(tree, path, content=DUMMY):
    target = tree / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def _nested_repository(tree):
    _git("init", "-q", str(tree / "dist" / "checkout"), cwd=tree)
    _write(tree, "dist/checkout/work.txt")
    _git("init", "-q", "--bare", str(tree / "other" / "store.git"), cwd=tree)


_IN_OUTPUT = [
    "dist/.env",
    "build/deploy.key",
    "target/app.db",
    "pkg/__pycache__/.env",
    "node_modules/.env",
    "node_modules/notes/.env",  # no package.json beside it: not an installed package
    ".venv/.env",
]

#: table row -> (how to plant it, what every message must name)
HELD = {
    "at-the-root": (
        lambda t: [_write(t, p) for p in (".env", "server.key", "local.db")],
        [".env", "server.key", "local.db"],
    ),
    "in-output": (lambda t: [_write(t, p) for p in _IN_OUTPUT], _IN_OUTPUT),
    "in-another-folder": (
        lambda t: [
            _write(t, "other/.env"),
            _write(t, "vendor/deep/er/deploy.key"),
            _write(t, "vendor/blob.bin", BIG),
        ],
        ["other/.env", "vendor/deep/er/deploy.key"],
    ),
    "nested-repository": (_nested_repository, ["dist/checkout/", "other/store.git/"]),
}


def _ordinary(tree):
    site = ".venv/lib/python3.12/site-packages"
    _write(tree, ".venv/pyvenv.cfg")
    _write(tree, f"{site}/certifi/cacert.pem")
    _write(tree, f"{site}/moto/moto_proxy/ca.key")
    for package in ("node_modules/ssh2", "web/node_modules/@scope/pkg"):
        _write(tree, f"{package}/package.json")
        _write(tree, f"{package}/test/fixtures/.env")
        _write(tree, f"{package}/test/fixtures/https_key.pem")
    _write(tree, "target/CACHEDIR.TAG")
    _write(tree, "target/debug/app", BIG)
    _write(tree, ".mypy_cache/3.12/cache.db")
    _write(tree, ".mypy_cache/3.11/cache.7.db")
    _write(tree, "pkg/__pycache__/mod.pyc")
    _write(tree, "dist/pkg.whl", BIG)
    _write(tree, ".repowise/wiki.db", BIG)
    _write(tree, ".repowise/episodes/episodes.db")
    _write(tree, ".bh/otel.env")


def _ignore(hive):
    (hive.main / ".git" / "info" / "exclude").write_text(EXCLUDE)


def _bead(hive, fakebd):
    """An approved bead with its worktree, ready to merge."""
    _ignore(hive)
    fakebd.seed(BEAD, title="t")
    work.claim(bead=BEAD, as_="", hive="myrepo")
    tree = _wt(hive, BEAD)
    _commit(tree, "feat: the change")
    work.submit(bead=BEAD, hive="myrepo")
    fakebd.approve(BEAD)
    return tree


def _epic(hive, fakebd):
    """An approved epic with its seat worktree, ready to finish."""
    seat = _restored_landed_children(hive, fakebd, count=1)
    _ignore(hive)
    work.submit(bead=_TEMPLATE_EPIC, as_="disp/lead", hive="myrepo")
    fakebd.resolve_review(_TEMPLATE_EPIC)
    return seat


def _merge(hive):
    work.merge(bead=BEAD, hive="myrepo", rm=True, molecule=False)


def _prune(hive):
    worktree.prune(hive="myrepo")


def _live_cap(hive):
    """Provision one more worktree than the cap allows, which prunes first."""
    hive.monkeypatch.setenv("BH_WORKTREES_MAX_LIVE", "1")
    with contextlib.suppress(typer.Exit):
        worktree.add(hive="myrepo", bead="mr-99")


def _flow(name):
    """``(set up, remove)``: ``set up`` returns the worktree and the bead that must close."""

    def merged(hive, fakebd):
        tree = _bead(hive, fakebd)
        work.merge(bead=BEAD, hive="myrepo", rm=False, molecule=False)
        return tree

    return {
        "prune": SimpleNamespace(set_up=merged, remove=_prune, bead=BEAD),
        "live-cap": SimpleNamespace(set_up=merged, remove=_live_cap, bead=BEAD),
        "merge": SimpleNamespace(set_up=_bead, remove=_merge, bead=BEAD),
        "finish": SimpleNamespace(
            set_up=_epic,
            remove=lambda hive: work.finish(epic=_TEMPLATE_EPIC, hive="myrepo"),
            bead=_TEMPLATE_EPIC,
        ),
    }[name]


FLOWS = ["prune", "live-cap", "merge", "finish"]


def _run(hive, fakebd, capsys, flow, plant):
    flow = _flow(flow)
    tree = flow.set_up(hive, fakebd)
    plant(tree)
    branch = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=tree).stdout.strip()
    capsys.readouterr()
    flow.remove(hive)
    out = capsys.readouterr()
    assert fakebd.beads[flow.bead]["status"] == "closed"
    return tree, branch, out.out + out.err


def _assert_kept(hive, tree, branch, output, names):
    assert tree.exists(), output
    assert worktree._branch_exists(hive.main, branch)
    for name in names:
        assert name in output, f"{name} is not named in:\n{output}"


@pytest.mark.parametrize("flow", FLOWS)
@pytest.mark.parametrize("row", list(HELD))
def test_a_worktree_with_files_found_nowhere_else_is_kept_and_they_are_named(
    hive, fakebd, capsys, flow, row
):
    plant, names = HELD[row]

    tree, branch, output = _run(hive, fakebd, capsys, flow, plant)

    _assert_kept(hive, tree, branch, output, names)
    assert all((tree / name).exists() for name in names)
    if flow in ("merge", "finish"):
        assert f"worktree rm {tree.name} --hive mr --discard" in output


@pytest.mark.parametrize("flow", ["prune", "merge"])
@pytest.mark.parametrize("row", list(HELD))
def test_status_says_held_and_discard_removes(hive, fakebd, capsys, flow, row):
    plant, names = HELD[row]
    tree, _, _ = _run(hive, fakebd, capsys, flow, plant)

    (row,) = [row for row in worktree.status_rows(hive="myrepo") if row.bead_id == BEAD]
    assert not row.safe
    worktree._render_status([row])
    line = capsys.readouterr().out
    assert " HELD" in line and names[0] in line, line

    worktree.remove("myrepo", BEAD, discard=True)
    assert not tree.exists()


@pytest.mark.parametrize("flow", FLOWS)
def test_ordinary_output_is_removed(hive, fakebd, capsys, flow):
    tree, _, output = _run(hive, fakebd, capsys, flow, _ordinary)

    assert not tree.exists(), output


def _unreadable(tree):
    _write(tree, "other/.env")
    (tree / "other").chmod(0)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a folder of mode 0")
@pytest.mark.parametrize("flow", FLOWS)
def test_a_scan_that_cannot_finish_because_a_folder_is_unreadable_keeps_the_worktree(
    hive, fakebd, capsys, flow
):
    try:
        tree, branch, output = _run(hive, fakebd, capsys, flow, _unreadable)
        _assert_kept(hive, tree, branch, output, ["other/", "cannot be read"])
    finally:
        for folder in hive.wts.glob("*/*/*/*/other"):
            folder.chmod(0o755)


@pytest.mark.parametrize("flow", FLOWS)
def test_a_scan_that_cannot_finish_at_its_bound_keeps_the_worktree(
    hive, fakebd, capsys, monkeypatch, flow
):
    monkeypatch.setattr(precious, "_SCAN_ENTRY_LIMIT", 3, raising=False)

    tree, branch, output = _run(hive, fakebd, capsys, flow, _ordinary)

    _assert_kept(hive, tree, branch, output, ["scan limit"])


@pytest.mark.parametrize("flow", FLOWS)
def test_a_link_out_of_the_worktree_is_not_followed(hive, fakebd, capsys, flow):
    outside = hive.root / "outside"
    _write(outside, ".env")
    _write(outside, "big.bin", BIG)

    def plant(tree):
        (tree / "other").mkdir()
        (tree / "other" / "folder").symlink_to(outside, target_is_directory=True)
        (tree / "other" / "linked.env").symlink_to(outside / ".env")
        (tree / ".env").symlink_to(outside / ".env")

    tree, _, output = _run(hive, fakebd, capsys, flow, plant)

    assert not tree.exists(), output
    assert (outside / ".env").read_text() == DUMMY
    assert (outside / "big.bin").exists()


@pytest.mark.parametrize("flow", FLOWS)
def test_files_git_does_not_ignore_are_treated_as_before(hive, fakebd, capsys, flow):
    tree, _, output = _run(hive, fakebd, capsys, flow, lambda t: _write(t, "lib/notes.txt"))

    assert (tree / "lib" / "notes.txt").exists(), output
    assert (
        ("uncommitted changes" in output)
        if flow in ("merge", "finish")
        else "DIRTY" in output.upper()
    )


@pytest.mark.parametrize("flow", ["merge", "finish"])
def test_a_scan_that_fails_keeps_the_worktree(hive, fakebd, capsys, monkeypatch, flow):
    def broken(*_args, **_kwargs):
        raise OSError("planted failure")

    monkeypatch.setattr(precious, "scan_precious", broken)

    tree, branch, output = _run(hive, fakebd, capsys, flow, lambda t: None)

    _assert_kept(hive, tree, branch, output, ["could not be scanned"])


def test_the_name_list_is_configurable(hive, fakebd, capsys):
    hive.cfg_path.write_text(
        hive.cfg_path.read_text().replace("work:\n", 'work:\n  precious_names: ["*.secret"]\n', 1)
    )
    config_store.clear_load_cache()

    def plant(tree):
        _write(tree, "other/a.secret")
        _write(tree, "other/.env")

    tree, branch, output = _run(hive, fakebd, capsys, "merge", plant)

    _assert_kept(hive, tree, branch, output, ["other/a.secret"])
    assert "other/.env" not in output


@pytest.mark.parametrize("flow", ["prune", "live-cap"])
def test_a_file_that_arrives_after_the_scan_is_not_pruned(hive, fakebd, capsys, monkeypatch, flow):
    flow = _flow(flow)
    tree = flow.set_up(hive, fakebd)
    remove_one = worktree._prune_remove_one

    def write_then_remove(cfg, entries, main, status):
        _write(tree, "other/.env")
        return remove_one(cfg, entries, main, status)

    monkeypatch.setattr(worktree, "_prune_remove_one", write_then_remove)
    capsys.readouterr()

    flow.remove(hive)

    out = capsys.readouterr().out
    assert (tree / "other" / ".env").exists(), out
    assert "it holds files that may exist nowhere else: other/.env" in out


def _not_utf8(tree):
    with open(os.path.join(os.fsencode(tree), b"caf\xe9.db"), "wb"):
        pass


def test_a_name_that_is_not_utf8_keeps_only_its_own_worktree(hive, fakebd, capsys):
    bad = _flow("prune").set_up(hive, fakebd)
    fakebd.seed("mr-42", title="t")
    work.claim(bead="mr-42", as_="", hive="myrepo")
    good = _wt(hive, "mr-42")
    _commit(good, "feat: another", fname="another.txt")
    work.submit(bead="mr-42", hive="myrepo")
    fakebd.approve("mr-42")
    work.merge(bead="mr-42", hive="myrepo", rm=False, molecule=False)
    _not_utf8(bad)
    capsys.readouterr()

    rows = {row.bead_id: row for row in worktree.status_rows(hive="myrepo")}
    worktree.prune(hive="myrepo")

    out = capsys.readouterr().out
    assert not rows[BEAD].safe and rows["mr-42"].safe
    assert bad.exists() and not good.exists(), out
    assert "caf\\xe9.db (name is not valid UTF-8)" in out


@pytest.mark.parametrize("ignored", [True, False])
def test_a_merge_keeps_a_worktree_with_a_name_that_is_not_utf8(hive, fakebd, capsys, ignored):
    _git("config", "core.quotepath", "false", cwd=hive.main)

    def plant(tree):
        _not_utf8(tree)
        if not ignored:
            (hive.main / ".git" / "info" / "exclude").write_text("")

    tree, branch, output = _run(hive, fakebd, capsys, "merge", plant)

    _assert_kept(hive, tree, branch, output, ["UTF-8" if ignored else "uncommitted changes"])


_LATIN1 = os.fsdecode(b"caf\xe9.txt")


def _edit(tree):
    (tree / _LATIN1).write_text("uncommitted\n")


def _delete(tree):
    (tree / _LATIN1).unlink()


def _stage(tree):
    _edit(tree)
    _git("add", "-A", cwd=tree)


@pytest.mark.parametrize("quotepath", ["true", "false"])
@pytest.mark.parametrize("change", [_edit, _delete, _stage])
@pytest.mark.parametrize("flow", ["prune", "live-cap"])
def test_an_uncommitted_change_to_a_name_that_is_not_utf8_is_kept(
    hive, fakebd, capsys, flow, change, quotepath
):
    flow = _flow(flow)
    tree = flow.set_up(hive, fakebd)
    # added after the merge: merging with such a name on main is not this check
    _commit(hive.main, "feat: a latin-1 name", fname=_LATIN1)
    _git("merge", "-q", "--ff-only", "main", cwd=tree)
    _git("config", "core.quotepath", quotepath, cwd=hive.main)
    change(tree)

    flow.remove(hive)

    assert tree.exists(), capsys.readouterr().out
    assert worktree._wt_dirty(str(tree))


@pytest.mark.parametrize("path", ["change.txt", "notes.txt"], ids=["tracked-edit", "untracked"])
@pytest.mark.parametrize("flow", ["prune", "live-cap"])
def test_work_written_during_the_rescan_is_not_pruned(
    hive, fakebd, capsys, monkeypatch, flow, path
):
    flow = _flow(flow)
    tree = flow.set_up(hive, fakebd)
    rescan = worktree_cleanup._held_reason

    def write_after_rescan(cfg, entry, target):
        why = rescan(cfg, entry, target)
        _write(tree, path, "written during the rescan\n")
        return why

    monkeypatch.setattr(worktree_cleanup, "_held_reason", write_after_rescan)
    capsys.readouterr()

    flow.remove(hive)

    out = capsys.readouterr().out
    assert (tree / path).exists(), out
    assert (tree / path).read_text() == "written during the rescan\n"
    assert "changed since it was checked" in out


def test_a_status_that_cannot_be_read_counts_as_dirty(tmp_path, monkeypatch):
    assert not worktree._wt_dirty(str(tmp_path / "gone"))
    assert worktree._wt_dirty(str(tmp_path))  # git status fails: not a repository

    def unreadable(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "planted")

    monkeypatch.setattr(worktree, "_run_git", unreadable)
    assert worktree._wt_dirty(str(tmp_path))
