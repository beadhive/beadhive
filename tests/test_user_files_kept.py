"""Setup and onboarding never delete or empty files the user already had (bh-5kbyhv).

Planted repositories and homes only; the disk faults are injected, the clock is pinned and no
bd is run.
"""

from __future__ import annotations

import errno
import fcntl
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

from beadhive import engine, hive, home_migration, hub, onboard, registry, safety
from beadhive.adapters import userfile
from beadhive.cli import app
from beadhive.modules.config.adapters.yaml_store import RoundTripYamlStore
from beadhive.modules.config.contracts import DoltRemoteDescriptor
from beadhive.modules.config.domain.ports import ConfigScope
from harness.world import git
from test_onboard_hq_remote import URL, FakeEngine, _cfg, _ctx, wired  # noqa: F401

REAL_CLEANUP = hive.cleanup_failed_bd_init  # the `wired` fixture swaps in a recorder
MINE = "dummy-only-copy\n"
STAMP = "bak-20260102-030405"


@pytest.fixture(autouse=True)
def pinned_clock(monkeypatch):
    monkeypatch.setattr(userfile, "_now", lambda: datetime(2026, 1, 2, 3, 4, 5))


def _full_disk(monkeypatch):
    """Both shapes of a write that cannot finish: an in-place one is left empty (as the kernel
    leaves a truncated file), a replace never happens."""

    def truncate_then_fail(self, *args, **kwargs):
        with self.open("w"):
            pass
        raise OSError(errno.ENOSPC, "No space left on device")

    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "write_text", truncate_then_fail)
    monkeypatch.setattr(os, "fsync", fail)


def _linked(tmp_path, name, content, mode=0o640):
    """``tmp_path/h/<name>`` as a symlink to a dotfiles copy with its own mode."""
    real = tmp_path / "dotfiles" / Path(name).name
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_text(content)
    real.chmod(mode)
    link = tmp_path / "h" / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)
    return link, real


# ---- a write that cannot finish leaves the old file --------------------------

WRITERS = {
    ".claude/settings.json": lambda base: hive._install_claude_settings(base),
    "opencode.json": lambda base: hive._install_opencode_config(base),
    "CLAUDE.md": lambda base: hive._ensure_agf_hint(base / "CLAUDE.md", False, "--claude"),
}


@pytest.mark.parametrize("name", WRITERS)
def test_full_disk_leaves_the_old_settings_whole(tmp_path, monkeypatch, name):
    link, real = _linked(tmp_path, name, '{"mine": 1}')
    _full_disk(monkeypatch)
    with pytest.raises(OSError, match="No space"):
        WRITERS[name](tmp_path / "h")
    assert real.read_bytes() == b'{"mine": 1}'
    assert link.is_symlink()
    assert [p.name for p in real.parent.iterdir()] == [real.name]  # no temporary left


@pytest.mark.parametrize("name", WRITERS)
def test_writers_keep_mode_and_link(tmp_path, name):
    link, real = _linked(tmp_path, name, '{"mine": 1}')
    WRITERS[name](tmp_path / "h")
    assert link.is_symlink() and link.resolve() == real
    assert stat.S_IMODE(real.stat().st_mode) == 0o640
    assert "mine" in real.read_text() and real.read_text() != '{"mine": 1}'


def test_config_save_keeps_a_linked_config_linked(tmp_path):
    link, real = _linked(tmp_path, "config.yaml", "providers: []\n", 0o600)
    RoundTripYamlStore(path_for=lambda scope: link).save_document(
        ConfigScope.HOST, {"providers": ["github"]}
    )
    assert link.is_symlink() and "github" in real.read_text()
    assert stat.S_IMODE(real.stat().st_mode) == 0o600


def test_new_file_gets_the_umask_mode_and_read_only_is_refused(tmp_path):
    fresh, plain = tmp_path / "new.json", tmp_path / "plain.json"
    plain.write_text("x")
    userfile.write_text(fresh, "x")
    assert fresh.stat().st_mode == plain.stat().st_mode
    fresh.chmod(0o400)
    if os.getuid() != 0:
        with pytest.raises(PermissionError):
            userfile.write_text(fresh, "y")
        assert fresh.read_text() == "x"


def _no_temporaries(folder):
    assert not list(folder.glob(".*.tmp"))


@pytest.mark.skipif(os.getuid() == 0, reason="root ignores folder permissions")
def test_writable_file_in_a_read_only_folder_is_still_saved(tmp_path):
    folder = tmp_path / "locked"
    folder.mkdir()
    target = folder / "settings.json"
    target.write_text("old and much longer than the new text")
    folder.chmod(0o555)
    try:
        userfile.write_text(target, "new")
        assert target.read_text() == "new"
    finally:
        folder.chmod(0o755)


def _refuse(monkeypatch, name, code):
    def refuse(*args, **kwargs):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, name, refuse)


@pytest.mark.parametrize("code", [errno.EBUSY, errno.EXDEV, errno.EPERM, errno.EROFS])
def test_a_file_that_cannot_be_replaced_is_written_in_place(tmp_path, monkeypatch, code):
    target = tmp_path / "settings.json"
    target.write_text("old")
    inode = target.stat().st_ino
    _refuse(monkeypatch, "replace", code)
    userfile.write_text(target, "new and longer")
    assert target.read_text() == "new and longer" and target.stat().st_ino == inode
    _no_temporaries(tmp_path)


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT])
def test_no_room_is_reported_and_never_written_in_place(tmp_path, monkeypatch, code):
    target = tmp_path / "settings.json"
    target.write_text("old")
    _refuse(monkeypatch, "replace", code)
    with pytest.raises(OSError) as raised:
        userfile.write_text(target, "new and longer")
    assert raised.value.errno == code and target.read_text() == "old"
    _no_temporaries(tmp_path)


def test_a_hard_link_keeps_both_names(tmp_path):
    target, other = tmp_path / "settings.json", tmp_path / "other.json"
    target.write_text("old")
    os.link(target, other)
    userfile.write_text(target, "new and longer")
    assert other.read_text() == "new and longer" and target.samefile(other)
    userfile.write_text(target, "s")
    assert other.read_text() == "s"


def test_full_disk_in_place_keeps_every_old_byte(tmp_path, monkeypatch):
    target = tmp_path / "settings.json"
    target.write_text("old")
    os.link(target, tmp_path / "other.json")
    _refuse(monkeypatch, "fsync", errno.ENOSPC)
    with pytest.raises(OSError, match="No space"):
        userfile.write_text(target, "new and longer")
    assert target.read_text() == "old"


def test_config_save_stays_possible_where_it_was(tmp_path):
    """The config writer has always replaced: a read-only file, and now a link whose target's
    folder takes no new file."""
    store = RoundTripYamlStore(path_for=lambda scope: link)
    link, real = _linked(tmp_path, "config.yaml", "providers: []\n", 0o600)
    if os.getuid() != 0:
        real.parent.chmod(0o555)
        try:
            store.save_document(ConfigScope.HOST, {"providers": ["github"]})
        finally:
            real.parent.chmod(0o755)
        assert link.is_symlink() and "github" in real.read_text()
    real.chmod(0o400)
    store.save_document(ConfigScope.HOST, {"providers": ["gitlab"]})
    assert "gitlab" in real.read_text() and stat.S_IMODE(real.stat().st_mode) == 0o400


def test_cli_hive_init_on_a_full_disk_keeps_claude_settings(world, monkeypatch):
    repo = _hive(world)
    settings = repo / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"mine": 1}')
    _fail_replace_of(monkeypatch, "settings.json")
    result = CliRunner().invoke(app, ["hive", "init", "--claude"])
    assert result.exit_code != 0, result.output
    assert settings.read_text() == '{"mine": 1}'


def _fail_replace_of(monkeypatch, name):
    real_replace, real_write = os.replace, Path.write_text

    def replace(source, destination, *args, **kwargs):
        if Path(destination).name == name:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(source, destination, *args, **kwargs)

    def write_text(self, data, *args, **kwargs):
        if self.name == name:
            with self.open("w"):
                pass
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(self, data, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(Path, "write_text", write_text)


# ---- a config-less ~/.beadhive is moved aside ---------------------------------


def _homes(tmp_path, monkeypatch):
    old, new = tmp_path / ".ws", tmp_path / ".beadhive"
    old.mkdir()
    (old / "config.yaml").write_text("providers: [github]\n")
    (new / "backups").mkdir(parents=True)
    (new / "host.yaml").write_text(MINE)
    (new / "backups" / "only.jsonl").write_text(MINE)
    # Only what the move itself reads: the follow-up repairs are best-effort and not under test.
    settings = SimpleNamespace(
        _DEFAULT_HOME_OLD=old,
        _DEFAULT_HOME_NEW=new,
        _env=lambda name: None,
        BINARY_ALIAS="bh",
    )
    monkeypatch.setattr(home_migration, "config", settings)
    return old, new


def test_stray_new_home_is_moved_aside_never_deleted(tmp_path, monkeypatch, capsys):
    old, new = _homes(tmp_path, monkeypatch)
    (tmp_path / f".beadhive.{STAMP}").mkdir()  # the name is already taken
    home_migration.migrate_home_if_needed()
    aside = tmp_path / f".beadhive.{STAMP}-2"
    assert (aside / "host.yaml").read_text() == MINE
    assert (aside / "backups" / "only.jsonl").read_text() == MINE
    assert (new / "config.yaml").exists() and not old.exists()
    assert str(aside) in capsys.readouterr().err


def test_failed_aside_move_leaves_both_homes(tmp_path, monkeypatch, capsys):
    old, new = _homes(tmp_path, monkeypatch)

    def busy(*args, **kwargs):
        raise OSError(errno.EBUSY, "Device or resource busy")

    monkeypatch.setattr(os, "rename", busy)
    home_migration.migrate_home_if_needed()
    assert (old / "config.yaml").exists() and (new / "host.yaml").read_text() == MINE
    assert "could not move" in capsys.readouterr().err


def test_failed_migration_puts_the_stray_home_back(tmp_path, monkeypatch):
    old, new = _homes(tmp_path, monkeypatch)

    def refuse(*args, **kwargs):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(home_migration.shutil, "move", refuse)
    with pytest.raises(PermissionError):
        home_migration.migrate_home_if_needed()
    assert (old / "config.yaml").exists() and (new / "host.yaml").read_text() == MINE
    assert not list(tmp_path.glob(".beadhive.bak-*"))


def test_cli_first_run_keeps_the_stray_home(tmp_path):
    """A real process with its own HOME and no BH_HOME: the path every first `bh` run takes."""
    home = tmp_path / "home"
    (home / ".ws").mkdir(parents=True)
    (home / ".ws" / "config.yaml").write_text("providers: [github]\n")
    (home / ".beadhive").mkdir()
    (home / ".beadhive" / "host.yaml").write_text(MINE)
    env = {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "BEADS_DIR": str(tmp_path / "beads"),
        "GIT_WORKSPACE": str(tmp_path / "workspace"),
        # the child loads the code under test, however this process found it
        "PYTHONPATH": os.pathsep.join(entry for entry in sys.path if entry),
    }
    done = subprocess.run(
        [sys.executable, "-m", "beadhive", "config", "path"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    (aside,) = home.glob(".beadhive.bak-*")
    assert (aside / "host.yaml").read_text() == MINE, done.stderr
    assert str(aside) in done.stderr and str(aside) not in done.stdout


# ---- the user's .claude/skills is moved aside ---------------------------------


def _own_skill(base):
    mine = base / ".claude" / "skills" / "my-own" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text(MINE)
    return mine


def test_force_moves_a_real_skills_folder_aside(tmp_path, capsys):
    _own_skill(tmp_path)
    hive._link_skills_claude(True, tmp_path)
    aside = tmp_path / ".claude" / "skills.bak" / f"skills.{STAMP}"
    assert (tmp_path / ".claude" / "skills").is_symlink()
    assert (aside / "my-own" / "SKILL.md").read_text() == MINE
    assert str(aside) in capsys.readouterr().out


def test_link_failure_leaves_the_skills_folder_in_place(tmp_path, monkeypatch):
    mine = _own_skill(tmp_path)

    def no_links(*args, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(Path, "symlink_to", no_links)
    with pytest.raises(PermissionError):
        hive._link_skills_claude(True, tmp_path)
    assert mine.read_text() == MINE


def test_cli_init_force_keeps_the_skills_folder_out_of_git_if_it_was(world, monkeypatch):
    repo = _hive(world)
    mine = _own_skill(repo)
    (repo / ".git" / "info" / "exclude").write_text(".claude/skills/\n")
    # `.claude/skills` is linked in copy mode only; the bundled defs are not in a checkout.
    world.cfg_path.write_text(world.cfg_path.read_text() + "claude:\n  source: copy\n")
    monkeypatch.setattr(onboard, "_do_claude", lambda ctx: None)
    monkeypatch.setattr(onboard, "_do_skills", _link_only)
    result = CliRunner().invoke(app, ["hive", "init", "--claude", "--skills", "-f"])
    assert result.exit_code == 0, result.output
    aside = repo / ".claude" / "skills.bak" / f"skills.{STAMP}"
    assert (aside / "my-own" / "SKILL.md").read_text() == MINE and not mine.is_symlink()
    assert str(aside.name) in result.output
    status = subprocess.run(
        ["git", "status", "--porcelain", "-uall"], cwd=repo, capture_output=True, text=True
    )
    assert STAMP not in status.stdout


def _link_only(ctx):
    hive._link_skills_claude(ctx.force, ctx.base)


# ---- uncommitted .beads changes refuse; a failure keeps what was there ---------


@pytest.fixture(autouse=True)
def no_bd(monkeypatch):
    monkeypatch.setattr(onboard, "_configure_auto_export", lambda ctx: None)
    monkeypatch.setattr(registry, "classify", lambda *a, **k: "personal-or-prototype")
    monkeypatch.setattr(registry, "has_push_access", lambda *a, **k: True)


def _hive(world, *, beads=()):
    """A committed hive repo under $GIT_WORKSPACE (the process cwd), tracking ``beads``."""
    repo = world.ws_root / "github" / "acme" / "widget"
    (repo / ".beads").mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=repo)
    git("config", "user.email", "t@ws.dev", cwd=repo)
    git("config", "user.name", "T", cwd=repo)
    (repo / "README.md").write_text("hi\n")
    for name in beads:
        (repo / ".beads" / name).write_text("committed\n")
    git("add", "-A", "-f", ".", cwd=repo)
    git("commit", "-q", "-m", "init", cwd=repo)
    world.chdir(repo)
    return repo


@pytest.mark.parametrize("verb", [["init"], ["onboard", "github/acme/widget"]])
def test_cli_refuses_uncommitted_beads_before_touching_anything(world, verb):
    repo = _hive(world, beads=("config.yaml",))
    (repo / ".beads" / "config.yaml").write_text(MINE)
    (repo / ".beads" / "notes.txt").write_text(MINE)
    result = CliRunner().invoke(app, ["hive", *verb])
    assert result.exit_code == 1, result.output
    for text in (
        "commit .beads/notes.txt, or move them",
        "do not commit .beads/config.yaml",
        "`git checkout HEAD -- .beads/config.yaml`",
    ):
        assert text in result.output
    assert (repo / ".beads" / "config.yaml").read_text() == MINE
    assert (repo / ".beads" / "notes.txt").read_text() == MINE
    assert not (repo / ".beads" / ".gitignore").exists()
    assert "registered" not in result.output


def test_cli_clean_beads_prints_no_extra_check(world):
    _hive(world, beads=("config.yaml",))
    result = CliRunner().invoke(app, ["hive", "init"])
    assert result.exit_code == 0, result.output
    assert "beads-uncommitted" not in result.output


def test_derived_exports_do_not_refuse(world):
    repo = _hive(world, beads=("issues.jsonl",))
    (repo / ".beads" / "issues.jsonl").write_text("exported\n")
    result = CliRunner().invoke(app, ["hive", "init"])
    assert result.exit_code == 0, result.output


def test_a_second_try_is_not_refused_over_bhs_own_leftovers(world, monkeypatch):
    repo = _hive(world, beads=(".gitignore",))
    real_register = registry.register

    def boom(*args, **kwargs):
        raise typer.Exit(1)

    monkeypatch.setattr(registry, "register", boom)
    assert CliRunner().invoke(app, ["hive", "init"]).exit_code == 1
    assert "backup/" in (repo / ".beads" / ".gitignore").read_text()  # bh's, uncommitted
    monkeypatch.setattr(registry, "register", real_register)
    retry = CliRunner().invoke(app, ["hive", "init"])
    assert retry.exit_code == 0, retry.output

    (repo / ".beads" / ".gitignore").write_text(MINE)  # now it is the user's
    again = CliRunner().invoke(app, ["hive", "init"])
    assert again.exit_code == 1 and ".beads/.gitignore" in again.output


def test_untracked_beads_in_a_repo_that_tracks_none_are_left_to_onboarding(world):
    repo = _hive(world)
    (repo / ".beads" / "config.yaml").write_text(MINE)
    result = CliRunner().invoke(app, ["hive", "init"])
    assert result.exit_code == 0, result.output
    assert MINE in (repo / ".beads" / "config.yaml").read_text()


def test_what_holds_nothing_of_the_users_does_not_refuse(world):
    """Deleted, ignored, rewritten by bh or bd, or a temporary a killed write of ours left."""
    repo = _hive(world, beads=("config.yaml", "metadata.json"))
    (repo / ".git" / "info" / "exclude").write_text(".beads/local.db\n")
    (repo / ".beads" / "local.db").write_text(MINE)
    (repo / ".beads" / "config.yaml").unlink()
    (repo / ".beads" / "dolt").mkdir()
    server = ("dolt-server.log", "dolt-server-config.yaml", "dolt/LOCK")
    for name in (".local_version", "dolt.gate.lock", ".config.yaml.bh-0a1b2c3d4e5f.tmp", *server):
        (repo / ".beads" / name).write_text("x")
    assert safety.uncommitted_beads(repo, jsonl_is_source=False) == []
    (repo / ".beads" / "README.md").write_text(MINE)  # a team's to edit
    assert safety.uncommitted_beads(repo, jsonl_is_source=False) == [".beads/README.md"]


@pytest.mark.parametrize("gone", ["folder", "file"])
def test_cli_deleted_beads_go_on(world, gone):
    repo = _hive(world, beads=("config.yaml",))
    (repo / ".beads" / "config.yaml").unlink()
    if gone == "folder":
        (repo / ".beads").rmdir()
    result = CliRunner().invoke(app, ["hive", "init"])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("tracked", [True, False])
def test_failed_clone_over_checked_out_beads_keeps_what_was_there(
    tmp_path,
    monkeypatch,
    wired,  # noqa: F811
    tracked,
):
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(tmp_path / "shared"))
    repo = tmp_path / "repo"
    beads = repo / ".beads"
    (beads / "backup").mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=repo)
    git("config", "user.email", "t@ws.dev", cwd=repo)
    git("config", "user.name", "T", cwd=repo)
    metadata = '{"dolt_mode":"server","dolt_database":"widget"}'
    (beads / "metadata.json").write_text(metadata)
    if tracked:
        git("add", ".beads/metadata.json", cwd=repo)
    git("commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
    (repo / ".git" / "info" / "exclude").write_text(".beads/backup/\n")
    (beads / "backup" / "only.jsonl").write_text(MINE)
    (beads / "issues.jsonl").write_text(MINE)  # untracked, not ignored, never refused over

    fake: FakeEngine = wired[0]

    def clone(cwd, url, *, env=None, extra_env=None, tracked_scaffold=False):
        (beads / "half-cloned").write_text("x")
        (beads / "metadata.json").write_text("{}")
        return subprocess.CompletedProcess(["bd"], 1, stdout="", stderr="clone failed")

    monkeypatch.setattr(fake, "clone_remote", clone)
    monkeypatch.setattr(hive, "cleanup_failed_bd_init", REAL_CLEANUP)
    with pytest.raises(typer.Exit):
        onboard._act_bd_init(_ctx(repo, _cfg({"url": URL})))

    assert (beads / "backup" / "only.jsonl").read_text() == MINE
    assert (beads / "issues.jsonl").read_text() == MINE
    assert (beads / "metadata.json").read_text() == metadata
    assert not (beads / "half-cloned").exists()


def test_cli_onboarding_that_fails_half_way_keeps_what_was_there(world, monkeypatch):
    repo = _hive(world)
    beads = repo / ".beads"
    (repo / ".git" / "info" / "exclude").write_text(".beads/\n.beads.gate.lock\n")
    (beads / "metadata.json").write_text('{"dolt_mode":"server","dolt_database":"widget"}')
    (beads / "only.jsonl").write_text(MINE)
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(world.ws_root / "shared"))
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "dummy")
    descriptor = DoltRemoteDescriptor(url=URL)
    monkeypatch.setattr(onboard, "_hq_remote_descriptor", lambda ctx: descriptor)
    monkeypatch.setattr(hub, "_ensure_shared_server_running", lambda base: None)
    monkeypatch.setattr(engine.BdEngine, "clone_remote", _failing_clone)
    result = CliRunner().invoke(app, ["hive", "init"])
    assert result.exit_code == 1, result.output
    assert "phase: clone" in result.output
    assert (beads / "only.jsonl").read_text() == MINE
    assert (beads / "metadata.json").is_file()


def _failing_clone(self, cwd, url, *, env=None, extra_env=None, tracked_scaffold=False):
    return subprocess.CompletedProcess(["bd"], 1, stdout="", stderr="clone failed")


@pytest.mark.parametrize("cloned", [True, False, None])
def test_cli_clone_puts_back_only_what_it_rewrites(world, monkeypatch, cloned):
    """An export and a hidden edit may be the only copy; what a setup rewrites gets its bytes
    back, also after Ctrl-C (None), and a deleted tracked file comes back from git."""
    repo = _hive(world, beads=("config.yaml", "issues.jsonl", "README.md", "gone.txt"))
    (repo / ".beads" / ".gitignore").write_text("*.lock\n")
    git("add", "-f", ".beads/.gitignore", cwd=repo)
    beads = repo / ".beads"
    metadata = '{"dolt_mode":"server","dolt_database":"widget"}'
    (beads / "metadata.json").write_text(metadata)
    git("add", "-f", ".beads/metadata.json", cwd=repo)
    git("commit", "-q", "-m", "metadata", cwd=repo)
    (repo / ".git" / "info" / "exclude").write_text(".beads.gate.lock\n")
    git("update-index", "--assume-unchanged", ".beads/README.md", ".beads/config.yaml", cwd=repo)
    (beads / "README.md").write_text(MINE)
    (beads / "config.yaml").write_text("mine: 1\n")
    (beads / "issues.jsonl").write_text(MINE)
    (beads / "gone.txt").unlink()
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(world.ws_root / "shared"))
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "dummy")
    descriptor = DoltRemoteDescriptor(url=URL)
    monkeypatch.setattr(onboard, "_hq_remote_descriptor", lambda ctx: descriptor)
    monkeypatch.setattr(hub, "_ensure_shared_server_running", lambda base: None)

    def clone(self, cwd, url, *, env=None, extra_env=None, tracked_scaffold=False):
        (beads / "metadata.json").write_text("{}")
        (beads / "config.yaml").write_text("bd: 1\n")
        with (beads / ".gitignore").open("a") as rules:
            rules.write("# Added by bd (missing required patterns)\n")
        if cloned is None:
            raise KeyboardInterrupt
        return subprocess.CompletedProcess(["bd"], 0 if cloned else 1, stdout="", stderr="no")

    monkeypatch.setattr(engine.BdEngine, "clone_remote", clone)
    result = CliRunner().invoke(app, ["hive", "init"])
    assert (result.exit_code == 0) is bool(cloned), result.output
    assert (beads / "README.md").read_text() == MINE
    assert (beads / "issues.jsonl").read_text() == MINE
    assert (beads / "config.yaml").read_text() == "mine: 1\n"
    assert (beads / "metadata.json").read_text() == metadata
    assert (beads / "gone.txt").is_file()
    rules = (beads / ".gitignore").read_text()  # bh's own later backup rules may follow
    assert rules.startswith("*.lock\n") and "Added by bd" not in rules


# ---- what was moved aside is never committed ----------------------------------

EXCLUDES = {
    "no rule": "",
    "only a subfolder": ".claude/skills/private/\n",
    "no newline at the end": "secret-notes\n.claude/skills/",
}


def _private_skill(tree):
    mine = tree / ".claude" / "skills" / "private" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text(MINE)


def _tracked(tree):
    return subprocess.run(
        ["git", "ls-files", ".claude"], cwd=tree, capture_output=True, text=True
    ).stdout


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("rules", EXCLUDES)
def test_moved_skills_stay_out_of_git_and_the_commit(world, linked, rules):
    repo = tree = _hive(world)
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text(EXCLUDES[rules])
    if linked:
        tree = repo.parent / "linked"
        git("worktree", "add", "-q", str(tree), "-b", "x", cwd=repo)
    _private_skill(tree)
    hive._link_skills_claude(True, tree)
    hive._commit_scaffolding(tree)
    assert STAMP not in _tracked(tree)
    aside = tree / ".claude" / "skills.bak" / f"skills.{STAMP}"
    assert (aside / "private" / "SKILL.md").read_text() == MINE
    assert exclude.read_text() == EXCLUDES[rules]  # theirs untouched, and nothing needed


@pytest.mark.parametrize("taken", [None, "file", "folder"])
def test_no_rule_of_theirs_brings_a_moved_folder_back_into_git(world, taken):
    repo = _hive(world)
    (repo / ".gitignore").write_text("!.claude/**\n")
    _private_skill(repo)
    holder = repo / ".claude" / "skills.bak"
    if taken == "file":
        holder.write_text(MINE)
    elif taken == "folder":
        holder.mkdir()
        (holder / "note").write_text(MINE)
    hive._link_skills_claude(True, repo)
    git("add", "-A", cwd=repo)
    assert STAMP not in _tracked(repo) and ".claude/skills" in _tracked(repo)
    name = "skills.bak" if taken is None else "skills.bak-2"
    assert (repo / ".claude" / name / f"skills.{STAMP}" / "private" / "SKILL.md").is_file()
    if taken == "folder":
        assert not (holder / ".gitignore").exists()


def test_a_killed_writes_temporary_is_not_committed(world):
    repo = _hive(world)
    (repo / ".claude").mkdir()
    (repo / ".claude" / ".settings.json.bh-0a1b2c3d4e5f.tmp").write_text("half")
    (repo / ".claude" / "settings.json").write_text("{}")
    hive._commit_scaffolding(repo)
    assert _tracked(repo).split() == [".claude/settings.json"]


# ---- -f keeps an edited copy of a bundled skill --------------------------------


def _bundle(tmp_path, monkeypatch):
    src = tmp_path / "bundle"
    for name in ("one", "two"):
        (src / name).mkdir(parents=True)
        (src / name / "SKILL.md").write_text(f"bundled {name}\n")
    monkeypatch.setattr(hive.config, "skills_src", lambda: src)
    monkeypatch.setattr(hive.config, "opencode_skills_home", lambda: tmp_path / "oc" / "skills")


@pytest.mark.parametrize("where", ["skills", "oc/skills"])
def test_force_moves_an_edited_skill_aside(tmp_path, monkeypatch, capsys, where):
    _bundle(tmp_path, monkeypatch)

    def install(force):
        if where == "skills":
            hive._install_skills(force, tmp_path)
        else:
            hive._install_skills_opencode(force)

    install(False)
    edited, same = (tmp_path / where / name / "SKILL.md" for name in ("one", "two"))
    edited.write_text(MINE)
    inode = same.stat().st_ino
    install(True)
    aside = tmp_path / f"{where}.bak" / f"one.{STAMP}"
    assert (aside / "SKILL.md").read_text() == MINE
    assert edited.read_text() == "bundled one\n" and same.stat().st_ino == inode
    held = sorted(p.name for p in (tmp_path / f"{where}.bak").iterdir())
    assert held == [".gitignore", aside.name]
    assert str(aside) in capsys.readouterr().out


# ---- temporaries and modes -----------------------------------------------------


def test_a_new_private_file_is_never_readable_by_others(tmp_path, monkeypatch):
    seen = []
    real = os.fsync

    def look(fd):
        seen.extend(stat.S_IMODE(p.stat().st_mode) for p in tmp_path.glob(".*.tmp"))
        real(fd)

    monkeypatch.setattr(os, "fsync", look)
    previous = os.umask(0o022)
    monkeypatch.setattr(os, "fchmod", lambda fd, mode: None)  # the mode is right at creation
    try:
        userfile.write_text(tmp_path / "config.yaml", "x", new_mode=0o600)
    finally:
        os.umask(previous)
    assert seen == [0o600]


def test_the_next_write_removes_a_dead_temporary_and_leaves_a_live_one(tmp_path):
    dead = tmp_path / ".s.json.bh-0a1b2c3d4e5f.tmp"
    live = tmp_path / ".s.json.bh-f5e4d3c2b1a0.tmp"
    other = tmp_path / ".other.json.bh-0a1b2c3d4e5f.tmp"
    for path in (dead, live, other):
        path.write_text("half")
    with live.open() as held:
        fcntl.flock(held, fcntl.LOCK_EX)  # as a writer still at work holds it
        userfile.write_text(tmp_path / "s.json", "new")
    assert not dead.exists() and live.exists() and other.exists()


def test_the_group_survives_when_the_owner_cannot_be_given(tmp_path, monkeypatch):
    target = tmp_path / "s.json"
    target.write_text("old")
    given = []

    def fchown(fd, uid, gid):
        if uid != -1:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        given.append(gid)

    monkeypatch.setattr(os, "fchown", fchown)
    userfile.write_text(target, "new")
    assert given == [target.stat().st_gid] and target.read_text() == "new"


def test_a_very_long_name_can_be_made_and_rewritten(tmp_path):
    target = tmp_path / ("n" * 250)
    userfile.write_text(target, "new")
    userfile.write_text(target, "newer")
    assert target.read_text() == "newer" and list(tmp_path.iterdir()) == [target]


def test_a_name_that_is_not_utf8_is_listed_not_crashed_on(world):
    repo = _hive(world, beads=("config.yaml",))
    Path(os.fsdecode(os.fsencode(repo) + b"/.beads/caf\xe9")).write_text(MINE)
    assert safety.uncommitted_beads(repo, jsonl_is_source=False) == [".beads/caf\\udce9"]


@pytest.mark.parametrize("kind", ["claude", "opencode", "steer"])
def test_force_moves_an_edited_bundled_file_aside(tmp_path, monkeypatch, capsys, kind):
    src = tmp_path / "bundle"
    src.mkdir()
    (src / "one.md").write_text("---\nname: one\n---\nbundled\n")
    (src / "bh-steer.js").write_text("// bundled\n")
    monkeypatch.setattr(hive.config, "agents_src", lambda: src)
    monkeypatch.setattr(hive.config, "asset", lambda name: src)
    install, path = {
        "claude": (hive._install_agents_claude, ".claude/agents/one.md"),
        "opencode": (hive._install_agents_opencode, ".opencode/agents/one.md"),
        "steer": (hive._install_bd_steer_opencode, ".opencode/plugins/bh-steer.js"),
    }[kind]
    install(False, tmp_path)
    target = tmp_path / path
    bundled, inode = target.read_bytes(), target.stat().st_ino
    install(True, tmp_path)
    assert target.stat().st_ino == inode and not list(tmp_path.rglob("*.bak"))
    target.write_text(MINE)
    install(True, tmp_path)
    folder = target.parent
    aside = folder.with_name(f"{folder.name}.bak") / f"{target.name}.{STAMP}"
    assert aside.read_text() == MINE and target.read_bytes() == bundled
    assert f"differs from the bundled one moved to {aside}" in capsys.readouterr().out


@pytest.mark.parametrize(
    "name", [".s.json.202612291033.tmp", ".s.json.deadbeefcafe.tmp", ".s.json.old.tmp"]
)
def test_a_persons_file_is_never_swept(tmp_path, name):
    (tmp_path / name).write_text(MINE)
    userfile.write_text(tmp_path / "s.json", "new")
    assert (tmp_path / name).read_text() == MINE


def test_bds_runtime_state_does_not_refuse_but_secrets_do(world):
    repo = _hive(world, beads=("config.yaml",))
    names = (
        "push-state.json sync-state.json last_pull export-state/a backup/b dolt-backup.json "
        "dolt-backup-2.json http_target.json http_local_metadata.json"
    ).split()
    for name in (*names, ".env", ".beads-credential-key"):
        (repo / ".beads" / name).parent.mkdir(exist_ok=True)
        (repo / ".beads" / name).write_text("x")
    assert safety.uncommitted_beads(repo, jsonl_is_source=False) == [
        ".beads/.beads-credential-key",
        ".beads/.env",
    ]


# ---- the refusal's advice ------------------------------------------------------


@pytest.mark.parametrize("ordinary", [False, True])
@pytest.mark.parametrize("secret", [".env", ".beads-credential-key"])
def test_the_refusal_never_says_to_commit_credentials(world, secret, ordinary):
    repo = _hive(world, beads=("config.yaml",))
    (repo / ".beads" / secret).write_text(MINE)
    if ordinary:
        (repo / ".beads" / "notes.txt").write_text(MINE)
    output = CliRunner().invoke(app, ["hive", "init"]).output
    assert f"do not commit .beads/{secret}; move out of .beads" in output
    assert ("commit .beads/notes.txt, or move them" in output) is ordinary
    assert f"commit .beads/{secret}, or" not in output
    assert output.count("commit .beads/") == 1 + ordinary


def _follow(repo, output):
    """Run the commands a refusal gives, as a person would."""
    for command in re.findall(r"`(git [^`]+)`", output):
        git(*command.split()[1:], cwd=repo)


def _status(repo):
    return subprocess.run(
        ["git", "status", "--porcelain", "--", ".beads/config.yaml"],
        cwd=repo,
        capture_output=True,
        text=True,
    ).stdout


@pytest.mark.parametrize("staged", [False, True])
def test_following_the_restore_advice_restores(world, staged):
    repo = _hive(world, beads=("config.yaml",))
    (repo / ".beads" / "config.yaml").write_text('sync.remote: "internal"\n')
    if staged:
        git("add", "-A", cwd=repo)
    _follow(repo, CliRunner().invoke(app, ["hive", "init"]).output)
    assert (repo / ".beads" / "config.yaml").read_text() == "committed\n"
    assert _status(repo) == ""


@pytest.mark.parametrize("staged", [False, True])
def test_a_file_that_is_not_in_head_is_unstaged_and_moved_not_restored(world, staged):
    repo = _hive(world, beads=("notes.txt",))
    (repo / ".beads" / "config.yaml").write_text('sync.remote: "internal"\n')
    if staged:
        git("add", "-A", cwd=repo)
    output = CliRunner().invoke(app, ["hive", "init"]).output
    assert "do not commit .beads/config.yaml; move out of .beads" in output
    assert "git checkout" not in output
    _follow(repo, output)
    (repo / ".beads" / "config.yaml").rename(repo.parent / "moved.yaml")
    assert _status(repo) == ""


# ---- the new copy goes in by rename, and nothing of theirs is removed ----------


@pytest.mark.parametrize("back", [False, True])
def test_a_failed_install_never_removes_what_is_at_the_target(tmp_path, monkeypatch, back):
    """``back``: another run has moved the person's copy there again by then."""
    _bundle(tmp_path, monkeypatch)
    hive._install_skills(False, tmp_path)
    target = tmp_path / "skills" / "one"
    (target / "SKILL.md").write_text(MINE)
    real_rename, real_copytree = os.rename, shutil.copytree

    def fail():
        if back:  # that run's rollback: the only copy moves from the holder to the target
            (aside,) = (tmp_path / "skills.bak").glob("one.bak-*")
            real_rename(aside, target)
        raise OSError(errno.ENOSPC, "No space left on device")

    def rename(source, destination):
        if Path(destination) == target and ".new-" in str(source):
            fail()
        real_rename(source, destination)

    def copytree(source, destination, **kwargs):
        if Path(destination) == target:  # copying straight onto the target fails the same way
            fail()
        return real_copytree(source, destination, **kwargs)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(shutil, "copytree", copytree)
    with pytest.raises(OSError, match="No space"):
        hive._install_skills(True, tmp_path)
    assert (target / "SKILL.md").read_text() == MINE
    held = [p.name for p in (tmp_path / "skills.bak").iterdir()]
    assert not [name for name in held if name.startswith(".new-")]


@pytest.mark.parametrize("folder", [False, True])
def test_a_name_another_run_takes_after_the_look_is_not_overwritten(tmp_path, monkeypatch, folder):
    other, mine = tmp_path / f"s.{STAMP}", tmp_path / "s"
    for path, text in ((other, "other"), (mine, MINE)):
        if folder:
            path.mkdir()
            (path / "f").write_text(text)
        else:
            path.write_text(text)
    monkeypatch.setattr(os.path, "lexists", lambda path: False)  # looked just before it came
    aside = userfile.move_aside(mine)
    assert aside != other
    read = (lambda p: (p / "f").read_text()) if folder else Path.read_text
    assert read(other) == "other" and read(aside) == MINE
