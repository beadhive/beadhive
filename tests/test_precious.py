from __future__ import annotations

import os
import subprocess
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from pydantic import ValidationError

from beadhive import config, precious
from beadhive.config_schema import BeadhiveConfig, iter_schema_fields
from beadhive.precious import PreciousFile, scan_precious


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def test_precious_file_is_frozen() -> None:
    item = PreciousFile(".env", 3, "precious", ".env")
    with pytest.raises(FrozenInstanceError):
        item.bytes = 4  # type: ignore[misc]


def test_scan_precious_classifies_ignored_and_untracked_content(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text(
        ".env\n*.db\nnode_modules/\nignored-large\nignored-small\nunknown-dir/\n"
    )
    _git(repo, "add", ".gitignore")
    _git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "test: add ignore taxonomy",
    )
    (repo / ".env").write_text("token=x\n")
    (repo / "state.db").write_bytes(b"db")
    (repo / "ignored-large").write_bytes(b"x" * 64)
    (repo / "ignored-small").write_bytes(b"x")
    (repo / "untracked-large").write_bytes(b"u" * 64)
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "payload.bin").write_bytes(b"n" * 256)
    (repo / "unknown-dir").mkdir()
    (repo / "unknown-dir" / "payload.bin").write_bytes(b"d" * 64)

    found = scan_precious(
        repo,
        precious_globs=[".env", "*.db"],
        junk_globs=["node_modules/**"],
        min_bytes=32,
    )

    by_path = {item.path: item for item in found}
    assert list(by_path) == [".env", "ignored-large", "state.db", "unknown-dir/", "untracked-large"]
    assert by_path[".env"] == PreciousFile(".env", 8, "precious", ".env")
    assert by_path["state.db"] == PreciousFile("state.db", 2, "precious", "*.db")
    assert by_path["ignored-large"].category == "review"
    assert by_path["unknown-dir/"].category == "review"
    assert by_path["untracked-large"].category == "review"
    assert "ignored-small" not in by_path
    assert not [path for path in by_path if path.startswith("node_modules")]


def test_bd_backup_store_is_always_excluded_even_with_custom_taxonomy(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    beads_ignore = repo / ".beads" / ".gitignore"
    beads_ignore.parent.mkdir()
    beads_ignore.write_text("backup/\nbackup.*/\n")
    _git(repo, "add", ".beads/.gitignore")
    _git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "test: ignore bd backup store",
    )
    for name in ("backup", "backup.20260927T120000Z"):
        store = repo / ".beads" / name
        store.mkdir(parents=True)
        (store / "table.darc").write_bytes(b"x" * (2 * 1024 * 1024))

    assert (
        scan_precious(
            repo,
            precious_globs=[".beads/backup/**"],
            junk_globs=[],
            min_bytes=1,
        )
        == []
    )


def test_a_junk_folder_is_not_measured_but_the_names_in_it_hold(tmp_path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("node_modules/\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "payload.bin").write_bytes(b"x" * 4096)
    (tmp_path / "node_modules" / ".env").write_bytes(b"x")

    found = scan_precious(
        tmp_path, precious_globs=[], junk_globs=["node_modules/**"], min_bytes=1024
    )

    assert [item.path for item in found] == ["node_modules/.env"]


@pytest.mark.parametrize(
    ("junk", "held"), [(["local.db"], []), (["dist/**"], ["dist/local.db", "local.db"])]
)
def test_only_a_junk_glob_naming_the_file_releases_a_high_value_name(tmp_path, junk, held) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("*.db\n")
    (tmp_path / "local.db").write_bytes(b"x")
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "local.db").write_bytes(b"x")
    _git(tmp_path, "add", ".gitignore")

    found = scan_precious(tmp_path, precious_globs=[], junk_globs=junk, min_bytes=1024)

    assert [item.path for item in found] == held


def test_directory_measurement_is_bounded_and_conservative(tmp_path, monkeypatch) -> None:
    directory = tmp_path / "unknown"
    directory.mkdir()
    (directory / "one").touch()
    (directory / "two").touch()
    monkeypatch.setattr(precious, "_DIRECTORY_ENTRY_LIMIT", 1)

    assert precious._bounded_directory_bytes(directory, 123) == 123


def test_scan_does_not_follow_untracked_symlink(tmp_path) -> None:
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()
    _git(repo, "init", "-q")
    (outside / "large-secret").write_bytes(b"x" * 2048)
    (repo / "link").symlink_to(outside, target_is_directory=True)

    assert scan_precious(repo, precious_globs=[], junk_globs=[], min_bytes=1024) == []


def test_scan_rejects_negative_threshold_before_running_git(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        precious, "_run_git", lambda *_args, **_kwargs: pytest.fail("git should not run")
    )
    with pytest.raises(ValueError, match="non-negative"):
        scan_precious(tmp_path, precious_globs=[], junk_globs=[], min_bytes=-1)


def test_scanner_git_seam_scrubs_ambient_git_context(monkeypatch) -> None:
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setenv("GIT_DIR", "/wrong/repository")
    monkeypatch.setenv("KEEP_ME", "yes")
    monkeypatch.setattr(precious.subprocess, "run", fake_run)

    precious._run_git(["git", "status"], capture=True)

    assert captured["command"] == ["git", "status"]
    assert "GIT_DIR" not in captured["kwargs"]["env"]
    assert captured["kwargs"]["env"]["KEEP_ME"] == "yes"
    assert captured["kwargs"]["stdout"] is subprocess.PIPE
    assert captured["kwargs"]["stderr"] is subprocess.PIPE


def test_scan_fails_closed_when_git_cannot_describe_the_path(tmp_path) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        scan_precious(tmp_path, precious_globs=[], junk_globs=[], min_bytes=1)


def test_status_parser_accepts_only_untracked_and_ignored_records() -> None:
    output = "x\0!!\0!! ignored name\0?? untracked\0 M tracked\0R  renamed\0old-name\0"
    assert precious._status_records(output) == [("!!", "ignored name"), ("??", "untracked")]


def test_glob_matching_supports_nested_basenames_and_collapsed_directories() -> None:
    assert precious._glob_match("service/.env", (".env",)) == ".env"
    assert precious._glob_match("cache/item.pyc", ("*.pyc",)) == "*.pyc"
    assert precious._glob_match("node_modules/", ("node_modules/**",)) == "node_modules/**"
    assert precious._glob_match("data/", ("data/**",)) == "data/**"


def test_config_accessors_default_global_and_per_hive_precedence() -> None:
    assert config.precious_globs({}, None) == list(precious.DEFAULT_PRECIOUS_GLOBS)
    assert config.junk_globs({}, None) == list(precious.DEFAULT_JUNK_GLOBS)
    assert config.precious_min_bytes({}, None) == precious.DEFAULT_PRECIOUS_MIN_BYTES

    cfg = {
        "work": {
            "precious_globs": ["global-secret"],
            "junk_globs": ["global-junk/**"],
            "precious_min_bytes": 99,
        }
    }
    entry = {
        "work": {
            "precious_globs": [],
            "junk_globs": ["local-junk/**"],
            "precious_min_bytes": 7,
        }
    }
    assert config.precious_globs(cfg, None) == ["global-secret"]
    assert config.junk_globs(cfg, None) == ["global-junk/**"]
    assert config.precious_min_bytes(cfg, None) == 99
    assert config.precious_globs(cfg, entry) == []
    assert config.junk_globs(cfg, entry) == ["local-junk/**"]
    assert config.precious_min_bytes(cfg, entry) == 7


def test_config_accessors_preserve_facade_patch_seam_and_return_fresh_defaults(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    def fake_layered(_cfg, _entry, section, key, default=None):
        calls.append((section, key))
        return default

    monkeypatch.setattr(config, "layered", fake_layered)
    first = config.precious_globs({}, None)
    first.append("mutated")
    assert config.precious_globs({}, None) == list(precious.DEFAULT_PRECIOUS_GLOBS)
    assert config.junk_globs({}, None) == list(precious.DEFAULT_JUNK_GLOBS)
    assert config.precious_min_bytes({}, None) == precious.DEFAULT_PRECIOUS_MIN_BYTES
    assert calls == [
        ("work", "precious_globs"),
        ("work", "precious_globs"),
        ("work", "junk_globs"),
        ("work", "precious_min_bytes"),
    ]


def test_config_schema_and_discovery_publish_precious_contract() -> None:
    model = BeadhiveConfig()
    assert model.work.precious_globs == list(precious.DEFAULT_PRECIOUS_GLOBS)
    assert model.work.junk_globs == list(precious.DEFAULT_JUNK_GLOBS)
    assert model.work.precious_min_bytes == precious.DEFAULT_PRECIOUS_MIN_BYTES
    fields = {field.path for field in iter_schema_fields()}
    assert {
        "work.precious_globs",
        "work.junk_globs",
        "work.precious_min_bytes",
    } <= fields
    with pytest.raises(ValidationError):
        BeadhiveConfig(work={"precious_min_bytes": -1})


@pytest.mark.reads_repo(paths=["src/beadhive/templates/config.example.yaml"])
def test_schema_defaults_and_shipped_template_are_deterministic() -> None:
    first = BeadhiveConfig()
    first.work.precious_globs.append("mutated")
    second = BeadhiveConfig()
    assert second.work.precious_globs == list(precious.DEFAULT_PRECIOUS_GLOBS)

    template = Path(config.template("config.example.yaml")).read_text()
    assert "#   precious_globs:" in template
    assert "#   junk_globs:" in template
    assert f"#   precious_min_bytes: {precious.DEFAULT_PRECIOUS_MIN_BYTES}" in template


# ---- what an ignored folder may hold (bh-a5kqf7) ----------------------------------------------

_NEW_NAMES = [
    ".envrc", "id_ed25519_sk", "id_ecdsa_sk", "a.p8", "a.ppk", "a.tfstate", "a.tfstate.backup",
    "a.tfvars", "credentials.json", "service-account.json", "secrets.json", "secrets.yaml",
    "secrets.yml", "secrets.toml", ".netrc", ".pgpass", ".npmrc", ".pypirc", "a.kdbx", "a.age",
    "a.gpg", ".dev.vars", "a.db3", "a.sqlitedb", "a.duckdb.wal",
    *(
        f"a.{kind}-{side}"
        for kind in ("db", "db3", "sqlite", "sqlite3", "sqlitedb", "duckdb")
        for side in ("wal", "journal")
    ),
    ".ENV", "SERVER.KEY", "Local.DB", "ID_RSA", "Credentials.JSON",
]  # fmt: skip


def _ignoring(tmp_path, *patterns: str) -> Path:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".git" / "info" / "exclude").write_text("".join(f"{p}\n" for p in patterns))
    return tmp_path


def _plant(root: Path, *paths: str) -> None:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("planted dummy value\n")


def _held(root: Path, **lists) -> list[str]:
    options = {"precious_globs": [], "junk_globs": [], "min_bytes": 1 << 20} | lists
    return [item.path for item in scan_precious(root, **options)]


@pytest.mark.parametrize("name", _NEW_NAMES)
def test_each_high_value_name_holds_inside_an_ignored_folder(tmp_path, name) -> None:
    _plant(_ignoring(tmp_path, "other/"), f"other/{name}")

    assert _held(tmp_path) == [f"other/{name}"]


def test_precious_globs_do_not_look_inside_an_ignored_folder(tmp_path) -> None:
    _plant(_ignoring(tmp_path, "other/", "*.sql"), "backup.sql", "other/backup.sql")

    assert _held(tmp_path, precious_globs=["*.sql"]) == ["backup.sql"]


@pytest.mark.parametrize(
    ("planted", "held"),
    [("other/data/.dolt/noms/manifest", "other/data/"), ("data/.dolt/manifest", "data/")],
)
def test_a_dolt_database_in_an_ignored_folder_holds(tmp_path, planted, held) -> None:
    _plant(_ignoring(tmp_path, "other/", ".dolt/"), planted)

    (found,) = scan_precious(tmp_path, precious_globs=[], junk_globs=[], min_bytes=1 << 20)

    assert (found.path.rstrip("/"), found.note) == (held.rstrip("/"), "nested dolt repository")


def test_site_packages_without_a_virtualenv_is_not_an_installed_package(tmp_path) -> None:
    packaged = "lib/python3.12/site-packages/pkg/deploy.key"
    _plant(_ignoring(tmp_path, "other/", "env/"), f"other/{packaged}", f"env/{packaged}")
    _plant(tmp_path, "env/pyvenv.cfg")

    assert _held(tmp_path) == [f"other/{packaged}"]


def test_only_mypys_own_cache_databases_are_generated(tmp_path) -> None:
    held = [".mypy_cache/3.12/deep/cache.db", "other/deep/down/cache.7.db", "other/deep/cache.db"]
    _plant(_ignoring(tmp_path, "other/", ".mypy_cache/"), *held)
    _plant(tmp_path, ".mypy_cache/3.12/cache.db", ".mypy_cache/3.11/cache.7.db-wal")

    assert _held(tmp_path) == sorted(held)


def test_a_folder_the_walk_cannot_list_is_unscanned(tmp_path, monkeypatch) -> None:
    """``git status`` never opens a folder below an ignored one, so only the walk can say."""
    _plant(_ignoring(tmp_path, "other/"), "other/locked/.env")
    real = precious.os.scandir

    def refuse(path):
        if Path(path).name == "locked":
            raise PermissionError("planted")
        return real(path)

    monkeypatch.setattr(precious.os, "scandir", refuse)

    (found,) = scan_precious(tmp_path, precious_globs=[], junk_globs=[], min_bytes=1 << 20)

    assert (found.path, found.category) == ("other/locked/", "unscanned")


def test_names_are_printed_with_control_characters_escaped(tmp_path) -> None:
    _plant(_ignoring(tmp_path, "other/"), "other/a\nb\x1b[2J.env")

    assert _held(tmp_path) == ["other/a\\nb\\x1b[2J.env"]


def test_a_listed_name_that_is_not_utf8_is_unscanned(tmp_path) -> None:
    _ignoring(tmp_path, "*.db")
    with open(os.path.join(os.fsencode(tmp_path), b"caf\xe9.db"), "wb"):
        pass

    (found,) = scan_precious(tmp_path, precious_globs=[], junk_globs=[], min_bytes=1 << 20)

    assert (found.path, found.category, found.note) == (
        "caf\\xe9.db",
        "unscanned",
        "name is not valid UTF-8",
    )


def test_a_scan_below_the_worktree_root_is_refused(tmp_path) -> None:
    _plant(_ignoring(tmp_path, ".env"), "sub/.env")

    with pytest.raises(ValueError, match="not the root"):
        _held(tmp_path / "sub")


def _folder(root: Path, folder: str) -> list[str]:
    return [item.path for item in precious.scan_folder(root, folder, config, {}, None)]


def test_scan_folder_checks_one_folder_by_the_worktree_rules(tmp_path) -> None:
    root = _ignoring(tmp_path, "dist/", "data/", "vendor/")
    _plant(root, "dist/.env", "dist/deep/server.key", "dist/app.whl", "data/rows.txt")
    _plant(root, "vendor/repo/.git/HEAD", "vendor/repo/sub/plain.txt", "dist/clean/app.whl")

    assert _folder(root, "dist") == ["dist/.env", "dist/deep/server.key"]
    assert _folder(root, "dist/deep/") == ["dist/deep/server.key"]
    assert _folder(root, "dist/clean") == []
    assert _folder(root, "data") == ["data/"]  # a precious glob naming the folder
    assert _folder(root, "vendor") == ["vendor/repo/"]
    assert _folder(root, "vendor/repo/sub") == ["vendor/repo/"]
    _plant(root, "vendor/bare.git/HEAD", "vendor/bare.git/refs/x", "vendor/bare.git/objects/y")
    assert _folder(root, "vendor/bare.git/objects") == ["vendor/bare.git/"]
    _plant(root, "data/db/.dolt/noms/manifest")
    assert _folder(root, "data/db/.dolt/noms") == ["data/db/"]


@pytest.mark.parametrize("folder", ["", ".", "..", "/etc", "a/../..", "linked", "file", ".git"])
def test_scan_folder_refuses_what_is_not_a_folder_of_the_worktree(tmp_path, folder) -> None:
    root = _ignoring(tmp_path, "a/")
    _plant(root, "a/x", "file")
    (root / "linked").symlink_to(root / "a", target_is_directory=True)

    with pytest.raises((ValueError, OSError)):
        _folder(root, folder)


@pytest.mark.parametrize("folder", ["kept", "mixed", "kept/inner"])
def test_scan_folder_refuses_a_folder_git_does_not_ignore_as_a_whole(tmp_path, folder) -> None:
    root = _ignoring(tmp_path, "*.sql")
    _plant(root, "kept/tracked.txt", "kept/backup.sql", "kept/inner/tracked.txt")
    _plant(root, "mixed/untracked.txt", "mixed/backup.sql")
    _git(root, "add", "kept/tracked.txt", "kept/inner/tracked.txt")

    with pytest.raises(ValueError, match="does not ignore"):
        _folder(root, folder)


def test_scan_folder_reads_dolt_and_git_without_regard_to_case(tmp_path) -> None:
    root = _ignoring(tmp_path, "data/")
    _plant(root, "data/db/.DOLT/noms/manifest", "data/repo/.GIT/HEAD", "data/repo/plain.txt")

    assert _folder(root, "data/db") == ["data/db/"]
    assert _folder(root, "data/db/.DOLT/noms") == ["data/db/"]
    assert _folder(root, "data/repo") == ["data/repo/"]
    assert _held(root) == ["data/db/", "data/repo/"]
    with pytest.raises(ValueError, match="not a folder"):
        _folder(root, "data/repo/.GIT")
