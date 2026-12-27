"""Detect local-only content that needs protection before a worktree is removed.

Git owns enumeration: ``status --ignored`` already applies the repository's ignore rules and
collapses ignored directories.  Because one record can stand for a whole tree, every ignored
folder is walked once, junk folders included, for high-value names (``precious_names``) and
nested repositories.  Only names and file types are read, never contents, links are never
followed, and a walk that cannot finish holds the worktree.

``precious_globs`` is matched only against the paths git lists: an untracked or ignored file, or a
whole ignored folder as one entry.  It does not look inside a folder; ``precious_names`` does.

A name does not hold the worktree when the file is part of an installed package or is a database
that a tool generates (see :func:`_is_generated`).  Junk folders are never measured against
the size threshold, and neither are folders that declare themselves a cache.
"""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import json
import os
import re
import shlex
import stat
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Literal

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from .modules.config.contracts import (
    BD_BACKUP_STORE_GLOBS,
    DEFAULT_JUNK_GLOBS,
    DEFAULT_PRECIOUS_GLOBS,
    DEFAULT_PRECIOUS_MIN_BYTES,
    DEFAULT_PRECIOUS_NAMES,
)
from .modules.work.adapters import tracked_edits

# A directory that remains below the byte threshold must still have a hard work bound.  Reaching
# either cap is treated conservatively as threshold-sized, because a destructive safety probe
# must prefer a false-positive review over silently declaring an incompletely measured tree safe.
_DIRECTORY_ENTRY_LIMIT = 4096
_DIRECTORY_DEPTH_LIMIT = 32
# The most entries one worktree scan lists.  The largest worktree measured for bh-a5kqf7 had
# under 40,000 ignored entries.
_SCAN_ENTRY_LIMIT = 500_000

# Written into a worktree by bh and its plugins, from data that lives elsewhere.
_GENERATED_FILES = frozenset(
    {
        ".bh/otel.env",
        ".bh/observability/otel.env",
        ".repowise/wiki.db",
        ".repowise/episodes/episodes.db",
        ".repowise/sessions/sessions.db",
    }
)
# SQLite's side files, which belong to the database beside them.
_SIDE_FILES = ("", "-wal", "-journal")
_GENERATED_FILES |= {
    f"{item}{end}" for item in _GENERATED_FILES if item.endswith(".db") for end in _SIDE_FILES
}
_GENERATED_FOLDERS = frozenset({".repowise"})  # the seeded index: not measured by size
# https://bford.info/cachedir/ -- recognised by name, since contents are never read.
_CACHE_TAG = "CACHEDIR.TAG"
_UNREADABLE = "folder cannot be read"
_UNDECODABLE = "name is not valid UTF-8"


#: Files of a main clone that do not hold a ``--purge``, because bh or bd writes them again.
#: Exact paths from the clone's root, each with what writes it.  A path that is not here holds.
PURGE_REWRITTEN: dict[str, str] = {
    ".beads/.gitignore": "bd init writes it",
    ".beads/README.md": "bd init writes it",
    ".beads/.local_version": "bd records its own version on each run",
    ".beads/last-touched": "bd records the last bead written",
    ".beads/export-state.json": "bd's bookkeeping for its JSONL export",
    ".beads/dolt-server.port": "bd writes it when it starts a server",
    ".beads/dolt-server.pid": "bd writes it when it starts a server",
    ".beads/dolt-server.lock": "bd's lock file",
    ".beads/dolt.gate.lock": "bd's lock file",
    ".beads/embeddeddolt.gate.lock": "bd's lock file",
    ".beads/backup.lock": "bd's lock file",
    ".bh/otel.env": "bh writes it from the observability config (observaloop_env)",
    ".bh/observability/otel.env": "bh writes it from the observability config (observaloop_env)",
    ".bh/generated/module-inventory-v1.json": "bh's cache of the tree (open_overlap)",
    ".bh/generated/module-inventory-v1.key.json": "bh's cache of the tree (open_overlap)",
}
# Written again only while the database it was exported from is somewhere else: see
# ``_export_is_rewritten``.
_EXPORT = ".beads/issues.jsonl"
# The folders whose files are judged one by one.
_JUDGED_BY_FILE = (".beads/", ".bh/")


@dataclass(frozen=True)
class PreciousFile:
    """One ignored or untracked path that needs protection or operator review.  ``path`` is
    for showing: control characters and bytes that are not UTF-8 are written as escapes."""

    path: str
    bytes: int
    category: Literal["precious", "review", "unscanned"]
    matched_glob: str | None
    note: str = ""  # why it is held, where the path and size do not say


def describe(found: list[PreciousFile] | tuple[PreciousFile, ...], limit: int = 20) -> str:
    """The held paths of one worktree, for a message."""
    shown = [f"{item.path} ({item.note or f'{item.bytes} bytes'})" for item in found[:limit]]
    if len(found) > limit:
        shown.append(
            f"and {len(found) - limit} more (`bh worktree status` prints all but "
            "edits hidden from git status)"
        )
    return ", ".join(shown)


def _run_git(*args, **kwargs):
    """Run the scanner's read-only git query without importing the worktree facade.

    The scanner remains patchable at this exact symbol, while the dedicated seam prevents the
    safety policy from pointing back into its worktree consumer.  Scrubbing ambient ``GIT_*``
    matches the established worktree runner so an enclosing hook cannot override ``git -C``.
    """
    command = args[0]
    check = kwargs.pop("check", True)
    capture = kwargs.pop("capture", False)
    supplied_env = kwargs.pop("env", None)
    environment = {
        key: value
        for key, value in (os.environ if supplied_env is None else supplied_env).items()
        if not key.startswith("GIT_")
    }
    return subprocess.run(
        command,
        check=check,
        text=True,
        env=environment,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        **kwargs,
    )


def _glob_match(path: str, globs: tuple[str, ...]) -> str | None:
    """Return the first matching glob, with a Python 3.11 fallback for ``full_match``.

    Git marks collapsed directories with a trailing slash.  A ``tree/**`` taxonomy entry names
    both that collapsed directory and its contents, so its directory root is an explicit match.
    Basename matching preserves the long-standing config-glob convention for nested files such
    as ``service/.env`` and ``cache/item.pyc``.
    """
    normalized = path.replace("\\", "/")
    stripped = normalized.rstrip("/")
    pure = PurePosixPath(stripped)
    candidates = (normalized, stripped, pure.name)
    full_match = getattr(pure, "full_match", None)

    for pattern in globs:
        normalized_pattern = str(pattern).replace("\\", "/")
        if full_match is not None and (
            full_match(normalized_pattern)
            or PurePosixPath(pure.name).full_match(normalized_pattern)
        ):
            return str(pattern)
        if any(fnmatch.fnmatchcase(candidate, normalized_pattern) for candidate in candidates):
            return str(pattern)
        if normalized_pattern.endswith("/**"):
            directory_pattern = normalized_pattern[:-3].rstrip("/")
            if any(
                fnmatch.fnmatchcase(candidate, directory_pattern)
                for candidate in (stripped, pure.name)
            ):
                return str(pattern)
    return None


def _bounded_directory_bytes(path: Path, min_bytes: int) -> int:
    """Measure a directory without following symlinks or exceeding fixed traversal caps."""
    total = 0
    visited = 0
    stack: list[tuple[Path, int]] = [(path, 0)]

    while stack:
        directory, depth = stack.pop()
        if depth > _DIRECTORY_DEPTH_LIMIT:
            return max(total, min_bytes)
        try:
            entries = os.scandir(directory)
        except OSError:
            return max(total, min_bytes)
        with entries:
            for entry in entries:
                visited += 1
                if visited > _DIRECTORY_ENTRY_LIMIT:
                    return max(total, min_bytes)
                try:
                    metadata = entry.stat(follow_symlinks=False)
                except OSError:
                    return max(total, min_bytes)
                if stat.S_ISDIR(metadata.st_mode):
                    stack.append((Path(entry.path), depth + 1))
                else:
                    total += metadata.st_size
                    if total >= min_bytes:
                        return total
    return total


def _bounded_bytes(path: Path, min_bytes: int) -> int:
    try:
        metadata = path.lstat()
    except OSError:
        # A status record can race a deletion.  The path no longer exists, so there is no local
        # content left for this scan to protect.
        return 0
    if stat.S_ISDIR(metadata.st_mode):
        return _bounded_directory_bytes(path, min_bytes)
    return metadata.st_size


def _status_records(output: str) -> list[tuple[str, str]]:
    """Parse only ignored/untracked records from porcelain-v1's NUL format."""
    records: list[tuple[str, str]] = []
    for record in output.split("\0"):
        if len(record) >= 4 and record[:2] in {"!!", "??"} and record[2] == " ":
            records.append((record[:2], record[3:]))
    return records


def _unreadable_paths(errors: str) -> list[str]:
    """Folders ``git status`` could not open: whatever is in them is in no record."""
    marker = "warning: could not open directory '"
    return [
        line[len(marker) :].rsplit("'", 1)[0]
        for line in errors.splitlines()
        if line.startswith(marker)
    ]


def _in_installed_package(root: Path, parts: tuple[str, ...]) -> bool:
    """Whether a package manager put this file here: inside a package folder of a virtualenv's
    ``site-packages``, or inside a ``node_modules`` package that has a ``package.json``.  A file
    directly in ``.venv``, ``site-packages``, ``node_modules`` or a scope folder is not."""
    for index in range(len(parts) - 3, 1, -1):
        if (
            parts[index] == "site-packages"
            and parts[index - 1].startswith("python")
            and parts[index - 2] in {"lib", "lib64"}
            and root.joinpath(*parts[: index - 2], "pyvenv.cfg").is_file()
        ):
            return True
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] == "node_modules":
            scoped = any(part.startswith("@") for part in parts[index + 1 : index + 2])
            end = index + (3 if scoped else 2)
            return len(parts) > end and root.joinpath(*parts[:end], "package.json").is_file()
    return False


def _is_generated(root: Path, relative: str) -> bool:
    """Whether a file with a high-value name is ordinary tool output all the same."""
    parts = tuple(relative.split("/"))
    if relative in _GENERATED_FILES:
        return True
    # mypy's SQLite cache: .mypy_cache/<python>/cache.db, or one cache.<n>.db per shard.
    if (
        len(parts) >= 3
        and parts[-3] == ".mypy_cache"
        and any(fnmatch.fnmatchcase(parts[-1], f"cache*.db{end}") for end in _SIDE_FILES)
    ):
        return True
    return _in_installed_package(root, parts)


def _high_value(
    root: Path, relative: str, names: tuple[str, ...], released: tuple[str, ...]
) -> str | None:
    """Return the name pattern that makes this file worth keeping, if one does.  Names match
    without regard to case.  *released* are the junk globs that name files; those for whole
    folders do not release a name."""
    basename = relative.rsplit("/", 1)[-1]
    if _any_of(names).match(basename) is None or _is_generated(root, relative):
        return None
    if _glob_match(relative, released) is not None:
        return None
    lowered = basename.lower()
    return next((item for item in names if fnmatch.fnmatchcase(lowered, item.lower())), names[0])


@functools.lru_cache(maxsize=16)
def _any_of(names: tuple[str, ...]) -> re.Pattern[str]:
    """One expression for the whole name list: the walk tests every file against it."""
    return re.compile("|".join(map(fnmatch.translate, names)) or r"(?!)", re.IGNORECASE)


#: folders that make their parent a repository, in any spelling
_STORES = (".git", ".dolt")


def _repository(entries: list[os.DirEntry]) -> str:
    """The kind of repository a folder is, else ``""``.  A git checkout has ``.git`` and a bare
    one ``HEAD``, ``objects`` and ``refs``; a dolt database has a ``.dolt`` folder."""
    named = {entry.name: entry for entry in entries}
    named |= {name.lower(): item for name, item in named.items() if name.lower() in _STORES}
    if ".git" in named:
        return "git"
    if ".dolt" in named and named[".dolt"].is_dir(follow_symlinks=False):
        return "dolt"
    bare = {"HEAD", "objects", "refs"} <= named.keys() and all(
        named[name].is_dir(follow_symlinks=False) for name in ("objects", "refs")
    )
    return "git" if bare else ""


def _held_repository(folder: str, kind: str) -> PreciousFile:
    return PreciousFile(f"{folder}/", 0, "precious", None, f"nested {kind} repository")


def _printable(text: str) -> str:
    """A file name must not break, or rewrite, the message that names it."""

    def escape(char: str) -> str:
        if 0xDC80 <= ord(char) <= 0xDCFF:  # a byte that did not decode (surrogateescape)
            return f"\\x{ord(char) - 0xDC00:02x}"
        return char.encode("unicode_escape").decode("ascii")

    return "".join(char if char.isprintable() else escape(char) for char in text)


def _shown(found: list[PreciousFile]) -> list[PreciousFile]:
    """Deduplicated, ordered and safe to print."""
    return [
        replace(item, path=_printable(item.path))
        for item in sorted(set(found), key=lambda item: item.path)
    ]


def _is_utf8(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _walk_ignored(
    root: Path,
    top: str,
    *,
    names: tuple[str, ...],
    released: tuple[str, ...],
    measure: bool,
    min_bytes: int,
    budget: list[int],
) -> tuple[list[PreciousFile], int]:
    """Walk one ignored folder once: what in it holds the worktree, and its size.

    The size is only counted when *measure*, and keeps the older work bound: a folder past the
    entry or depth limit is treated as threshold-sized.  Cache folders do not count towards it.
    *budget* is the number of entries the whole scan may still list.
    """
    found: list[PreciousFile] = []
    total = visited = 0
    stack: list[tuple[str, int, bool]] = [(top, 0, measure)]
    while stack:
        relative, depth, counting = stack.pop()
        try:
            with os.scandir(root / relative) as listing:
                entries = []
                for entry in listing:
                    budget[0] -= 1
                    if budget[0] < 0:
                        note = f"scan limit of {_SCAN_ENTRY_LIMIT} entries reached"
                        return [*found, PreciousFile(f"{top}/", 0, "unscanned", None, note)], total
                    entries.append(entry)
            if kind := _repository(entries):
                found.append(_held_repository(relative, kind))
                continue
            if (
                relative.rsplit("/", 1)[-1].lower() == ".dolt"
            ):  # listed by itself, not under its parent
                found.append(_held_repository(relative, "dolt"))
                continue
            counting = counting and all(entry.name != _CACHE_TAG for entry in entries)
            if counting:
                visited += len(entries)
                if visited > _DIRECTORY_ENTRY_LIMIT or depth > _DIRECTORY_DEPTH_LIMIT:
                    total = max(total, min_bytes)
            for entry in entries:
                try:
                    child = f"{relative}/{entry.name}"
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((child, depth + 1, counting))
                        continue
                    pattern = (
                        None if entry.is_symlink() else _high_value(root, child, names, released)
                    )
                    if pattern is None and not counting:
                        continue
                    size = entry.stat(follow_symlinks=False).st_size
                    if counting:
                        total += size
                    if pattern is not None:
                        found.append(PreciousFile(child, size, "precious", pattern))
                except FileNotFoundError:
                    continue  # raced a deletion: the rest of the folder still counts
        except FileNotFoundError:
            continue  # raced a deletion: nothing left here to protect
        except OSError:
            found.append(PreciousFile(f"{relative}/", 0, "unscanned", None, _UNREADABLE))
    return found, total


def _require_worktree_root(root: Path) -> None:
    """``git status`` reports paths from the top of the work tree, so a scan of anything below
    it would look for them in the wrong place and find nothing."""
    prefix = _run_git(["git", "-C", str(root), "rev-parse", "--show-prefix"], capture=True)
    if (prefix.stdout or "").strip():
        raise ValueError(f"not the root of a worktree: {root} (scan_folder checks one folder)")


def _ignored_status(root: Path):
    """``git status`` with what it ignores; raises when git fails."""
    return _run_git(
        [
            "git",
            "-C",
            str(root),
            "status",
            "--porcelain",
            "--ignored",
            "-z",
            "--untracked-files=normal",
        ],
        capture=True,
        env={**os.environ, "LC_ALL": "C"},  # the warnings below are matched by their text
        encoding="utf-8",
        errors="surrogateescape",  # a name that is not UTF-8 is this worktree's finding
    )


def _ignored_as_a_whole(root: Path, parts: tuple[str, ...]) -> bool:
    """Whether git lists the folder, or one above it, as a single ignored entry."""
    ignored = {path for code, path in _status_records(_ignored_status(root).stdout) if code == "!!"}
    return any("/".join(parts[:end]) + "/" in ignored for end in range(1, len(parts) + 1))


def _released(junk_patterns: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(item for item in junk_patterns if not item.endswith("/**"))


def _junk_patterns(junk_globs) -> tuple[str, ...]:
    # bd's native backup is a regenerable artifact, never user data the worktree retention
    # scanner should hold. Keep this mandatory even when a per-hive junk_globs override replaces
    # the normal defaults; an operator opting into backups should not make every seat unprunable.
    return tuple(dict.fromkeys((*map(str, junk_globs), *BD_BACKUP_STORE_GLOBS)))


def scan_precious(
    path: str | Path,
    *,
    precious_globs: list[str] | tuple[str, ...],
    junk_globs: list[str] | tuple[str, ...],
    min_bytes: int,
    precious_names: list[str] | tuple[str, ...] = DEFAULT_PRECIOUS_NAMES,
) -> list[PreciousFile]:
    """Return what in the worktree at *path* holds it; an empty list means nothing does.
    *path* must be the root of the worktree.

    High-value names and nested repositories inside ignored content win over everything.  Junk
    wins over the precious globs and the size threshold, except that a junk glob for a whole
    folder (``dir/**``) does not hide the names inside it.  Precious globs win regardless of
    size, but see only the paths git lists, not files inside an ignored folder.  Unknown paths
    are returned for review when the bounded measurement reaches ``min_bytes``.  A folder that
    cannot be read, a listed name that is not UTF-8, or a scan past its bound, is returned as
    ``unscanned``.
    """
    if min_bytes < 0:
        raise ValueError("min_bytes must be non-negative")

    root = Path(path)
    _require_worktree_root(root)
    result = _ignored_status(root)
    precious_patterns = tuple(str(item) for item in precious_globs)
    names = tuple(str(item) for item in precious_names)
    junk_patterns = _junk_patterns(junk_globs)
    found: list[PreciousFile] = [
        PreciousFile(item, 0, "unscanned", None, _UNREADABLE)
        for item in _unreadable_paths(result.stderr or "")
    ]
    released = _released(junk_patterns)
    budget = [_SCAN_ENTRY_LIMIT]

    for code, relative in _status_records(result.stdout or ""):
        name = relative.rstrip("/")
        if not _is_utf8(relative):
            found.append(PreciousFile(relative, 0, "unscanned", None, _UNDECODABLE))
            continue
        if _glob_match(relative, BD_BACKUP_STORE_GLOBS) is not None:
            continue
        junk = _glob_match(relative, junk_patterns)
        matched = _glob_match(relative, precious_patterns)
        if code == "??":  # not ignored: git and the dirty check already see it
            if junk is not None:
                continue
            size = _bounded_bytes(root / name, min_bytes)
        else:
            try:
                metadata = (root / name).lstat()
            except FileNotFoundError:
                continue
            except OSError:
                found.append(PreciousFile(relative, 0, "unscanned", None, _UNREADABLE))
                continue
            if stat.S_ISLNK(metadata.st_mode):
                continue  # removing a link loses nothing behind it
            if stat.S_ISDIR(metadata.st_mode):
                inside, size = _walk_ignored(
                    root,
                    name,
                    names=names,
                    released=released,
                    measure=junk is None and name not in _GENERATED_FOLDERS,
                    min_bytes=min_bytes,
                    budget=budget,
                )
                found.extend(inside)
                if junk is not None or any(item.path == relative for item in inside):
                    continue
            else:
                if name in _GENERATED_FILES:
                    continue
                size = metadata.st_size
                pattern = _high_value(root, name, names, released)
                if pattern is not None:
                    found.append(PreciousFile(relative, size, "precious", pattern))
                    continue
                if junk is not None:
                    continue
        if matched is not None:
            found.append(PreciousFile(relative, size, "precious", matched))
        elif size >= min_bytes:
            found.append(PreciousFile(relative, size, "review", None))

    return _shown(found)


def scan_worktree(path: str | Path, settings, cfg, entry) -> list[PreciousFile]:
    """The one check of whether a worktree holds something worth keeping, with the hive's
    configured lists.  ``status``, ``prune``, ``merge`` and ``finish`` all use it."""
    configured = {
        "precious_globs": settings.precious_globs(cfg, entry),
        "junk_globs": settings.junk_globs(cfg, entry),
        "min_bytes": settings.precious_min_bytes(cfg, entry),
        "precious_names": settings.precious_names(cfg, entry),
    }
    return scan_precious(path, **configured) + _submodule_files(Path(path), configured)


def _export_is_rewritten(root: Path) -> bool:
    """Whether bd can export :data:`_EXPORT` again once this clone is gone: its database is on
    a server, not in the clone, and the JSONL is not declared the primary store (``no-db``).
    Anything that cannot be read says no."""
    beads = root / ".beads"
    try:
        metadata = json.loads((beads / "metadata.json").read_text(encoding="utf-8"))
        if metadata.get("dolt_mode") != "server":
            return False
        if any(
            child.name.startswith(("dolt", "embeddeddolt")) and child.is_dir()
            for child in beads.iterdir()
        ):
            return False
        declared = beads / "config.yaml"
        if not declared.exists():
            return True
        settings = YAML(typ="safe").load(declared.read_text(encoding="utf-8")) or {}
        return settings.get("no-db") is not True
    except (OSError, ValueError, AttributeError, YAMLError):
        return False


def _raise(error: OSError) -> None:
    raise error


def _unlisted(root: Path, folder: str, released: set[str]) -> list[PreciousFile]:
    """The files of *folder* that are not *released*: one line for each file directly in it and
    one for each folder below it.  Raises when it cannot be read."""
    totals: dict[str, list[int]] = {}
    for directory, _folders, files in os.walk(root / folder, onerror=_raise):
        for name in files:
            full = Path(directory, name)
            relative = full.relative_to(root).as_posix()
            if relative in released or full.is_symlink():
                continue
            head, slash, _rest = relative[len(folder) :].partition("/")
            row = totals.setdefault(f"{folder}{head}{slash}", [0, 0])
            row[0] += 1
            row[1] += full.lstat().st_size
    return [
        PreciousFile(
            _printable(path),
            size,
            "review",
            None,
            f"{count} files, {size} bytes" if path.endswith("/") else "",
        )
        for path, (count, size) in totals.items()
    ]


def purge_findings(path: str | Path, found: list[PreciousFile]) -> list[PreciousFile]:
    """What of *found* holds a ``--purge`` of the main clone at *path*, the ones to look at
    first: high-value files and repositories, then the rest, then bh's and bd's folders."""
    root = Path(path)
    released = set(PURGE_REWRITTEN)
    if _export_is_rewritten(root):
        released.add(_EXPORT)
    held: list[PreciousFile] = []
    for item in found:
        if item.category == "review" and item.path in released:
            continue
        if (
            item.category == "review"
            and item.path.endswith("/")
            and item.path.startswith(_JUDGED_BY_FILE)
        ):
            try:
                held += _unlisted(root, item.path, released)
                continue
            except OSError:
                pass  # in doubt the folder holds as it was found
        held.append(item)
    once: dict[str, PreciousFile] = {}
    for item in sorted(held, key=lambda item: item.category == "review"):
        once.setdefault(item.path, item)  # a repository is named as one, not also as a folder
    return sorted(
        once.values(),
        key=lambda item: (
            item.category == "review",
            item.path.startswith(_JUDGED_BY_FILE),
            item.path,
        ),
    )


def uncommitted(path: str | Path) -> list[PreciousFile]:
    """The tracked changes and untracked files of the worktree at *path*, with their sizes, for
    a refusal to name.  A deleted file is listed with no size; raises when git fails."""
    root = Path(path)
    result = _run_git(
        [
            "git",
            "-C",
            str(root),
            "status",
            "--porcelain",
            "--no-renames",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=none",
        ],
        capture=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    found = []
    for record in (result.stdout or "").split("\0"):
        if len(record) < 4:
            continue
        relative = record[3:]
        try:
            size, note = (root / relative).lstat().st_size, ""
        except FileNotFoundError:
            size, note = 0, "deleted"
        found.append(PreciousFile(relative, size, "precious", None, note))
    return _shown(found)


#: The refs that outlive a worktree.  Its own ``refs/bisect``, ``refs/worktree`` and
#: ``refs/rewritten`` are removed with it, so what only they reach does not count.
_LASTING_REFS = ("refs/heads", "refs/tags", "refs/remotes", "refs/stash")
#: Where a rebase, merge or bisect in progress notes a commit only the worktree may name: where
#: it goes back to, what it is merging, or the uncommitted work ``--autostash`` set aside.
_NOTED_IN = (
    ("rebase-merge/orig-head", "the rebase in progress"),
    ("rebase-apply/orig-head", "the rebase in progress"),
    ("rebase-merge/autostash", "the autostash of the rebase in progress"),
    ("rebase-apply/autostash", "the autostash of the rebase in progress"),
    ("MERGE_AUTOSTASH", "the autostash of the merge in progress"),
    ("MERGE_HEAD", "the merge in progress"),
    ("BISECT_START", "the bisect in progress"),
)


@dataclass(frozen=True)
class LooseCommits:
    """Commits a checkout holds that no branch, tag, stash or remote reaches."""

    sha: str  # the newest one; a branch there keeps them all
    count: int
    held_by: str
    at: str  # ``HEAD``, the file in the worktree's git folder that names it, or a submodule
    save: str = ""  # a submodule's own command for a copy on this machine
    save_releases: bool = True  # whether running it is enough to release the worktree
    push: str = ""  # a submodule's push to its remote, which releases it
    tagged: tuple[str, ...] = ()  # what to say of the commits only a tag holds

    @property
    def releases(self) -> bool:
        return self.save_releases or bool(self.push)


def loose_commits(path: str | Path) -> list[LooseCommits]:
    """What removing the worktree at *path* would leave with no name: the commits at its detached
    ``HEAD``, or noted by an operation in progress (:data:`_NOTED_IN`), that nothing in
    :data:`_LASTING_REFS` reaches.  An unborn branch has none.  Raises when git cannot answer.
    """
    root = Path(path)
    _require_worktree_root(root)

    def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        return _run_git(["git", "-C", str(root), *args], capture=True, check=check)

    def commit(name: str) -> str:
        found = git("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", check=False)
        return found.stdout.strip() if found.returncode == 0 else ""

    held: list[tuple[str, str, str]] = []
    head = commit("HEAD")
    if head:
        held.append((head, "the detached HEAD", "HEAD"))
    else:  # an unborn branch is the one way to have no commit here
        branch = git("symbolic-ref", "--quiet", "HEAD").stdout.strip()
        listed = git("for-each-ref", branch)
        if listed.stdout.strip() or listed.stderr.strip():  # there, but it names no commit
            raise ValueError(f"HEAD names no commit: {branch}")
    for name, holder in _NOTED_IN:
        note = root / git("rev-parse", "--git-path", name).stdout.strip()
        try:
            noted = note.read_text(encoding="utf-8").split()  # an octopus merge has several
        except FileNotFoundError:
            continue
        for start in noted:
            sha = commit(start)
            if not sha:
                raise ValueError(f"{holder} notes something that names no commit")
            held.append((sha, holder, name))

    loose: dict[str, LooseCommits] = {}
    for sha, holder, at in held:
        reached = git(
            "for-each-ref", "--count=1", "--format=%(refname)", f"--contains={sha}", *_LASTING_REFS
        )
        if not reached.stdout.strip() and sha not in loose:
            alone = git("rev-list", "--count", sha, "--not", "--branches", "--tags", "--remotes")
            loose[sha] = LooseCommits(sha, int(alone.stdout), holder, at)
    return list(loose.values())


# -- submodules: each has its own store, inside the worktree's git folder, and goes with it ----


def _sub_git(args: list[str], *, where: Path | None = None, store: Path | None = None, **kwargs):
    """git in a checkout, or on a *store* that may have no checkout left."""
    kwargs.setdefault("errors", "surrogateescape")  # a name need not be UTF-8
    target = ["-C", str(where)] if store is None else []
    if store is not None:  # --work-tree: core.worktree may name a folder that is gone
        target = [f"--git-dir={store}", f"--work-tree={store}"]
    return _run_git(["git", *target, *args], capture=True, **kwargs)


def _git_folder(root: Path) -> Path:
    """The git folder of the checkout at *root*, read without starting git."""
    dot = root / ".git"
    if dot.is_dir():
        return dot
    pointer = dot.read_text(encoding="utf-8", errors="surrogateescape").partition("gitdir:")[2]
    if not pointer.strip():
        raise ValueError(f"{dot} points nowhere")
    return (root / pointer.strip()).resolve()


@functools.lru_cache(maxsize=64)
def _gitlinks(root: Path, _index: tuple) -> tuple[str, ...]:
    """The submodule paths in the index, listed once for each state of it (*_index*)."""
    listed = _sub_git(["ls-files", "--stage", "-z"], where=root, errors="surrogateescape")
    records = listed.stdout.split("\0")
    links = {record.partition("\t")[2] for record in records if record.startswith("160000 ")}
    return tuple(sorted(links))


def _links(root: Path) -> tuple[str, ...]:
    if not os.path.lexists(root / ".git"):
        return ()  # no checkout, so no index to name a submodule
    try:
        index = (_git_folder(root) / "index").stat()
    except FileNotFoundError:
        return _gitlinks.__wrapped__(root, ())  # nothing to remember it by
    return _gitlinks(root, (index.st_ino, index.st_size, index.st_mtime_ns))


def _checkouts(root: Path, prefix: str = ""):
    """``(path from the top, folder)`` of every initialized submodule, the nested ones too."""
    for link in _links(root):
        folder = root / link
        try:
            if folder.is_symlink():
                continue  # removing a link loses nothing behind it
            os.lstat(folder / ".git")
        except FileNotFoundError:
            continue  # not initialized
        except OSError:
            pass  # in doubt it is one, and reading it says why not
        yield f"{prefix}{link}", folder
        try:
            yield from _checkouts(folder, f"{prefix}{link}/")
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # the caller's own look at this folder reports it


def _unchecked_out(root: Path, checkouts: list) -> list[PreciousFile]:
    """What the submodule stores of the checkout at *root* that no checkout shows hold besides
    commits (:func:`_store_unsaved`), as after ``deinit`` or ``git rm``.  Their commits are
    :func:`submodule_commits`'s."""
    try:
        own = _git_folder(root).resolve()
        shown = set()
        for _, folder in checkouts:
            with contextlib.suppress(OSError, ValueError):  # reported for the folder itself
                shown.add(_git_folder(folder).resolve())
        stores = [store for store in _stores(own / "modules") if store not in shown]
    except (OSError, ValueError) as exc:
        why = f"submodule stores that cannot be listed: {type(exc).__name__}"
        return [PreciousFile(".gitmodules", 0, "unscanned", None, why)]
    found = []
    for store in stores:
        name = _printable(store.relative_to(own / "modules").as_posix())
        try:
            unsaved = _store_unsaved(root, store, name)
        except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
            note = f"submodule store that cannot be read: {type(exc).__name__}"
            found.append(PreciousFile(name, 0, "unscanned", None, note))
            continue
        if unsaved:
            found.append(PreciousFile(name, 0, "precious", None, "; ".join(unsaved)))
    return found


def _submodule_files(root: Path, configured: dict) -> list[PreciousFile]:
    """What :func:`scan_precious` and :func:`uncommitted` find inside each submodule, the edits
    its ``git status`` does not show, what is left in a submodule folder that is no checkout, and
    a submodule pointer that is not committed."""
    found: list[PreciousFile] = _moved_pointers(root)
    checkouts = list(_checkouts(root))
    found += _unchecked_out(root, checkouts)
    for prefix, folder in [("", root), *((f"{name}/", folder) for name, folder in checkouts)]:
        try:
            links = _links(folder)
        except (OSError, ValueError, subprocess.SubprocessError):
            if folder == root:
                raise
            continue  # reported below, for the folder itself
        for link in links:
            found += _left_in(folder / link, f"{prefix}{link}")
    for name, folder in checkouts:
        try:
            inside = scan_precious(folder, **configured)
            listed = {item.path for item in inside}
            inside += [item for item in uncommitted(folder) if item.path not in listed]
            listed = {item.path for item in inside}
            inside += [item for item in _hidden(folder) if item.path not in listed]
        except Exception as exc:  # noqa: BLE001 — in doubt, keep the tree
            note = f"submodule that cannot be read: {type(exc).__name__}"
            found.append(PreciousFile(_printable(name), 0, "unscanned", None, note))
            continue
        found += [replace(item, path=f"{_printable(name)}/{item.path}") for item in inside]
    return found


def _left_in(folder: Path, name: str) -> list[PreciousFile]:
    """The files in a submodule folder without ``.git``, as ``deinit -f`` or a lost ``.git``
    leaves them: no git lists them, and the removal deletes them."""
    if folder.is_symlink() or not folder.is_dir() or os.path.lexists(folder / ".git"):
        return []
    unread: list[str] = []
    found = []
    note = "in a submodule folder that has no .git"
    for directory, folders, files in os.walk(folder, onerror=lambda e: unread.append(str(e))):
        links = [sub for sub in folders if os.path.islink(os.path.join(directory, sub))]
        for item in (*files, *links):
            path = Path(directory) / item
            relative = f"{name}/{path.relative_to(folder).as_posix()}"
            try:
                size = path.lstat().st_size
            except OSError:
                size = 0
            found.append(PreciousFile(_printable(relative), size, "precious", None, note))
    if unread:
        why = "submodule folder that cannot be read"
        found.append(PreciousFile(_printable(name), 0, "unscanned", None, why))
    return sorted(found, key=lambda item: item.path)


def _status_beside(root: Path, ignore: str) -> set[str]:
    args = ["status", "--porcelain", "--no-renames", "-z", "--untracked-files=normal"]
    status = _sub_git([*args, f"--ignore-submodules={ignore}"], where=root)
    return {record for record in status.stdout.split("\0") if record}


def _moved_pointers(root: Path) -> list[PreciousFile]:
    """The submodules whose commit is not the one the superproject has committed.  ``--force``,
    which a removal needs for submodules, deletes that change too."""
    if not (_links(root) or (os.path.lexists(root / ".git") and has_submodules(root))):
        return []
    try:
        moved = _status_beside(root, "dirty") - _status_beside(root, "all")
    except (OSError, subprocess.SubprocessError) as exc:
        why = f"submodule pointers could not be read: {type(exc).__name__}"
        return [PreciousFile(".gitmodules", 0, "unscanned", None, why)]
    note = "submodule commit that is not committed"
    return [
        PreciousFile(_printable(record[3:]), 0, "precious", None, note) for record in sorted(moved)
    ]


def _hidden(folder: Path) -> list[PreciousFile]:
    """The edited files of the checkout at *folder* that are marked, so ``git status`` leaves
    them out (:func:`tracked_edits.hidden_edits`).  Raises when git cannot tell."""
    note = "edited, hidden from git status"
    found = []
    for edited in tracked_edits.hidden_edits(folder):
        try:
            size = (folder / edited).lstat().st_size
        except OSError:
            size = 0
        found.append(PreciousFile(_printable(edited), size, "precious", None, note))
    return found


def _stores(folder: Path):
    """The git stores below *folder*, a ``modules`` directory, the nested ones too."""
    try:
        with os.scandir(folder) as listing:
            entries = list(listing)
    except FileNotFoundError:
        return
    # a submodule path may itself end in ``HEAD`` or ``objects``: there those are folders
    if (folder / "HEAD").is_file() or (folder / "objects" / "pack").is_dir():
        yield folder
        yield from _stores(folder / "modules")
        return
    for entry in entries:
        if entry.is_dir(follow_symlinks=False):
            yield from _stores(Path(entry.path))


#: all that the reflogs of a submodule store record when nothing was done in it
_CAME = ("clone:", "checkout:", "branch: Created from")


def _untouched(store: Path) -> bool:
    """Whether *store* shows no sign of work: it was cloned and checked out from, no more.  Its
    logs are not read for what an entry means; any other entry is a sign."""
    logs = store / "logs"

    def messages(log: Path) -> list[str]:
        text = log.read_text(encoding="utf-8", errors="surrogateescape")
        return [line.partition("\t")[2] for line in text.split("\n") if line]

    try:
        if not messages(logs / "HEAD")[0].startswith("clone:") or (store / "worktrees").exists():
            return False
        return all(
            message.startswith(_CAME)
            for log in logs.rglob("*")
            if log.is_file() and not log.is_relative_to(logs / "refs" / "remotes")
            for message in messages(log)
        )
    except (FileNotFoundError, IndexError):
        return False


def _unpushed(store: Path, shared: Path | None) -> tuple[list[str], int, tuple[str, ...]]:
    """The newest commits of *store* that did not come from its remote, nor are reached by a ref
    of the *shared* store that outlives it; how many commits they stand for; and what to say of
    those that only a tag holds."""
    roots = []
    for name, _holder in _NOTED_IN:
        try:
            roots += (store / name).read_text(encoding="utf-8").split()
        except FileNotFoundError:
            continue
    if _sub_git(["rev-parse", "--verify", "--quiet", "HEAD"], store=store, check=False).stdout:
        roots.append("HEAD")
    stash = ["rev-parse", "--verify", "--quiet", "refs/stash"]
    stashed = bool(_sub_git(stash, store=store, check=False).stdout)
    if stashed:  # older entries are in its log only
        roots += _sub_git(["log", "-g", "--format=%H", "refs/stash"], store=store).stdout.split()
    published = ["--not", "--remotes"]
    if not stashed and _untouched(store):
        published.append("--tags")  # no tag can have been made here
    try:
        published += (store / "shallow").read_text(encoding="utf-8").split()
    except FileNotFoundError:
        pass
    listed = _sub_git(["rev-list", "--parents", "--all", *roots, *published], store=store)
    commits = [line.split() for line in listed.stdout.splitlines()]
    parents = {parent for line in commits for parent in line[1:]}
    tips = [line[0] for line in commits if line[0] not in parents]
    if shared is not None and shared.is_dir():
        keeps = ["for-each-ref", "--count=1", "--contains"]
        tips = [
            tip for tip in tips if not _sub_git([*keeps, tip], store=shared, check=False).stdout
        ]
    if not tips:
        return [], 0, ()
    untagged = ["rev-list", "--exclude=refs/tags/*", "--all", *roots, *published]
    elsewhere = set(_sub_git(untagged, store=store).stdout.split())
    tagged = []
    for tip in tips:
        if tip in elsewhere:
            continue
        holds = ["for-each-ref", "--format=%(refname:short)", "--contains", tip, "refs/tags"]
        names = _sub_git(holds, store=store).stdout.split()
        what = "tag {} holds" if len(names) == 1 else "tags {} hold"
        tagged.append(
            f"only the {what.format(_printable(', '.join(names)))} this commit ({tip}); "
            "if the tag came from the remote, --discard is safe for it"
        )
    count = _sub_git(["rev-list", "--count", *tips, *published], store=store)
    return tips, int(count.stdout), tuple(tagged)


def _quote(word: str) -> str:
    """*word* for any POSIX shell, also when it cannot be printed as it is."""
    if word.isprintable():
        return shlex.quote(word)

    def escape(char: str) -> str:
        if char in "%\\":
            return char * 2  # what ``printf`` reads as itself
        if char == "'":
            return "\\047"
        if char.isprintable():
            return char
        return "".join(f"\\{byte:03o}" for byte in char.encode("utf-8", "surrogateescape"))

    return "\"$(printf -- '" + "".join(map(escape, word)) + "')\""


def _save_commands(root: Path, store: Path, checkout: Path | None, shared: Path | None, tips):
    """How to put *tips* where the removal does not reach: a copy on this machine, whether that
    releases the worktree, and a push to the submodule's remote (``""`` without one)."""
    where = ["-C", str(checkout)]
    if checkout is None:
        where = [f"--git-dir={store}", f"--work-tree={store}"]

    def git(*args: str) -> str:
        return " ".join(map(_quote, ("git", *where, *args)))

    refs = [f"{tip}:refs/heads/saved/{tip[:12]}" for tip in tips]
    remotes = _sub_git(["remote"], store=store).stdout.split()
    target = next((name for name in remotes if name == "origin"), remotes[0] if remotes else "")
    push = ""
    if target:  # a shallow or single-branch clone does not note what it pushed
        noted = [git("update-ref", f"refs/remotes/{target}/saved/{tip[:12]}", tip) for tip in tips]
        push = " && ".join([git("push", target, *refs), *noted])
    if shared is not None and shared.is_dir():
        return git("push", str(shared), *refs), True, push
    bare = str(root.parent / f"{root.name}-{tips[0][:12]}.git")
    return f"git init -q --bare {_quote(bare)} && {git('push', bare, *refs)}", False, push


@contextlib.contextmanager
def _naming(submodule: str):
    """Say which submodule could not be read."""
    try:
        yield
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f"{_printable(submodule)}: {type(exc).__name__}") from exc


def submodule_commits(path: str | Path) -> list[LooseCommits]:
    """The commits that only the submodule stores removed with the checkout at *path* hold: those
    under its git folder, whether or not the index still names them, and embedded ``.git``
    folders.  A store kept elsewhere survives.  Raises when one cannot be read."""
    root = Path(path).resolve()
    if not (_git_folder(root) / "modules").is_dir() and not _links(root):
        return []
    _require_worktree_root(root)
    own, common = (
        (root / line).resolve()
        for line in _sub_git(
            ["rev-parse", "--absolute-git-dir", "--git-common-dir"], where=root
        ).stdout.splitlines()
    )
    stores: dict[Path, Path | None] = {store: None for store in _stores(own / "modules")}
    for name, folder in _checkouts(root):
        with _naming(name):
            _require_worktree_root(folder)
            store = Path(_sub_git(["rev-parse", "--absolute-git-dir"], where=folder).stdout.strip())
        if store in stores or store.is_relative_to(root) or store.is_relative_to(own):
            stores[store] = folder
            stores.update(
                {inner: None for inner in _stores(store / "modules") if inner not in stores}
            )
    held = []
    for store, folder in stores.items():
        absorbed = store.is_relative_to(own / "modules")
        shared = common / store.relative_to(own) if absorbed and own != common else None
        with _naming(store.name):
            tips, count, tagged = _unpushed(store, shared)
        if not tips:
            continue
        if folder is not None:
            name = folder.relative_to(root).as_posix()
        else:
            name = store.relative_to(own if absorbed else root).as_posix()
        copy, copy_releases, push = _save_commands(root, store, folder, shared, tips)
        held.append(
            LooseCommits(
                tips[0],
                count,
                f"the submodule {_printable(name)}",
                _printable(name),
                copy,
                copy_releases,
                push,
                tagged,
            )
        )
    return held


# -- a worktree whose folder is gone: its record is all that is left of it ----------------------

#: what a git folder holds while an operation is in progress in it
_IN_PROGRESS = (
    "MERGE_HEAD",
    "MERGE_AUTOSTASH",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "rebase-merge",
    "rebase-apply",
    "sequencer",
    "BISECT_START",
    "BISECT_LOG",
    "NOTES_MERGE_REF",
    "NOTES_MERGE_PARTIAL",
)
#: a ref beside ``HEAD``, not below ``refs/``, and what it holds
_ROOT_REF = re.compile(r"[A-Z][A-Z0-9_-]*")
_OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
#: the ones git writes itself and leaves behind after ordinary work
_GITS_OWN_REFS = frozenset(
    {"HEAD", "ORIG_HEAD", "FETCH_HEAD", "REBASE_HEAD", "AUTO_MERGE", "BISECT_EXPECTED_REV"}
    # messages, not refs: one may begin with an object id
    | {"COMMIT_EDITMSG", "MERGE_MSG", "SQUASH_MSG", "TAG_EDITMSG", "NOTES_EDITMSG"}
)
#: the worktree settings that say nothing of work: sparse checkout, and what bh writes on claim
_PLAIN_SETTINGS = frozenset(
    {
        "core.sparsecheckout",
        "core.sparsecheckoutcone",
        "index.sparse",
        "user.name",
        "user.email",
        "user.signingkey",
        "gpg.format",
        "commit.gpgsign",
    }
)


@dataclass(frozen=True)
class GoneWorktree:
    """A linked worktree whose folder, or its ``.git`` file, is no longer there."""

    path: Path  # where the record says it is
    record: Path  # ``.git/worktrees/<name>`` of the main clone
    branch: str  # ``""`` when its ``HEAD`` is detached or cannot be read
    locked: bool
    dot: Path  # the ``.git`` file the record names
    identity: tuple  # which record this is, see :func:`_identity`


@dataclass(frozen=True)
class RecordHolds:
    """What the record of a gone worktree alone keeps.  False only when it is plainly empty."""

    commits: tuple = ()  # ``LooseCommits`` of its submodule stores
    found: tuple[str, ...] = ()
    unreadable_index: bool = False  # the way back then has to start a new one

    def __bool__(self) -> bool:
        return bool(self.commits or self.found)


def _missing(path: Path) -> bool:
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def has_dot_git(path: str | Path) -> bool:
    """Whether a checkout is still there at *path*, read without starting git."""
    return os.path.lexists(Path(path) / ".git")


def _common_git_folder(main: Path) -> Path:
    listed = _sub_git(["rev-parse", "--git-common-dir"], where=main).stdout.strip()
    return (Path(main) / listed).resolve()


def _identity(record: Path) -> tuple:
    """Which record directory this is and which worktree it names.  Raises when unreadable."""
    status = record.stat()
    noted = (record / "gitdir").read_text(encoding="utf-8", errors="surrogateescape")
    return status.st_dev, status.st_ino, noted


def same_record(gone: GoneWorktree, record: Path) -> bool:
    """Whether *record*, wherever it lies now, is still the one judged as *gone*."""
    try:
        return _identity(record) == gone.identity
    except OSError:
        return False


def changed(gone: GoneWorktree) -> bool:
    """Whether the record judged as *gone* is no longer what was read: dropped, replaced, given
    a lock, or with its folder back.  A record git is just making looks like any of these, and
    what the checks ran into there says nothing."""
    record = gone.record
    if not same_record(gone, record) or not _missing(gone.dot):
        return True
    return not gone.locked and not _missing(record / "locked")


def still_gone(gone: GoneWorktree, record: Path) -> bool:
    """:func:`same_record`, with its worktree still missing and no lock on it."""
    return same_record(gone, record) and _missing(gone.dot) and _missing(record / "locked")


def gone_worktrees(main: str | Path) -> list[GoneWorktree]:
    """The records of *main* whose worktree has no ``.git`` any more.  Raises when git cannot
    say where the records are; a record that cannot be read is left out, so nothing drops it."""
    records = _common_git_folder(Path(main)) / "worktrees"
    found = []
    for record in sorted(records.iterdir()) if records.is_dir() else []:
        try:
            identity = _identity(record)
        except OSError:
            continue
        noted = identity[-1]
        dot = Path(os.path.normpath(record / noted.rstrip("\n")))
        if not noted.strip() or not _missing(dot):
            continue
        head = ""  # one that cannot be read is listed all the same, and judged held
        with contextlib.suppress(OSError):
            head = (record / "HEAD").read_text(encoding="utf-8", errors="surrogateescape")
        branch = head.strip().partition("ref: refs/heads/")[2]
        locked = not _missing(record / "locked")
        found.append(GoneWorktree(dot.parent, record, branch, locked, dot, identity))
    return found


def _staged(git_folder: Path, *, deletions: bool = True) -> bool:
    """Whether the index of *git_folder* differs from its ``HEAD``.  Without *deletions* a path
    that is only missing from the index does not count: ``HEAD`` holds its content, and git
    itself empties a submodule's index on ``switch --recurse-submodules``."""
    args = ["diff-index", "--cached", "--quiet", "--ignore-submodules=none"]
    args += [] if deletions else ["--diff-filter=d"]
    args += ["HEAD", "--"]
    result = _sub_git(args, store=git_folder, check=False)
    if result.returncode not in (0, 1):
        raise ValueError("its index could not be compared")
    return result.returncode == 1


def _root_refs(git_folder: Path) -> dict[str, str]:
    """The root refs of *git_folder*, each with the object it names.  A reftable repository has
    no file for them, so git is asked."""
    if (git_folder / "reftable").is_dir():
        args = ["for-each-ref", "--include-root-refs", "--format=%(refname) %(objectname)"]
        listed = _sub_git(args, store=git_folder)
        if listed.stderr.strip():
            raise ValueError("its root refs could not all be read")
        pairs = (line.partition(" ") for line in listed.stdout.splitlines())
        return {name: sha for name, _, sha in pairs if _ROOT_REF.fullmatch(name)}
    found = {}
    for entry in git_folder.iterdir():
        if _ROOT_REF.fullmatch(entry.name) and entry.is_file():
            with entry.open("rb") as handle:
                words = handle.read(200).decode("utf-8", errors="replace").split()
            if words and _OBJECT_ID.fullmatch(words[0]):
                found[entry.name] = words[0]
    return found


def _in_progress(git_folder: Path) -> list[str]:
    steps = [name for name in _IN_PROGRESS if not _missing(git_folder / name)]
    if (git_folder / "reftable").is_dir():
        refs = _root_refs(git_folder)
        steps += [name for name in _IN_PROGRESS if name in refs and name not in steps]
    return steps


def _reached(record: Path, sha: str) -> bool:
    args = ["for-each-ref", "--count=1", f"--contains={sha}", *_LASTING_REFS]
    found = _sub_git(args, store=record, check=False)
    return found.returncode == 0 and bool(found.stdout.strip())


def _hand_made_refs(record: Path) -> list[str]:
    """Root refs git did not write, naming what no branch, tag, stash or remote reaches."""
    return [
        f"{name} at {sha}"
        for name, sha in sorted(_root_refs(record).items())
        if name not in _GITS_OWN_REFS and name not in _IN_PROGRESS and not _reached(record, sha)
    ]


def _head_holds(record: Path) -> tuple[str, bool]:
    """Why ``HEAD`` of *record* holds it, else ``""``; and whether it names a commit at all."""

    def git(*args: str):
        return _sub_git(list(args), store=record, check=False)

    commit = git("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    sha = commit.stdout.strip()
    if commit.returncode != 0 or not sha:
        return "HEAD names no commit (its branch is gone, or has none yet)", False
    if git("symbolic-ref", "--quiet", "HEAD").stdout.startswith("refs/heads/"):
        return "", True
    if _reached(record, sha):
        return "", True
    return f"a detached HEAD at {sha}, which no branch, tag, stash or remote reaches", True


def _private_refs(record: Path) -> list[str]:
    args = ["for-each-ref", "--format=%(refname)", "refs/bisect", "refs/worktree", "refs/rewritten"]
    listed = _sub_git(args, store=record)
    if listed.stderr.strip():
        raise ValueError("its own refs could not all be read")
    return listed.stdout.split()


def _own_settings(record: Path) -> list[str]:
    config_file = record / "config.worktree"
    if _missing(config_file):
        return []
    args = ["config", "--file", str(config_file), "--name-only", "--list"]
    names = _sub_git(args, store=record).stdout.splitlines()
    return sorted(
        {name for name in names if name not in _PLAIN_SETTINGS and not name.startswith("beadhive.")}
    )


def _staged_copy(root: Path, store: Path) -> str:
    """The command that writes the index of *store* into a new folder beside *root*: a later
    ``submodule update`` would check out over it."""
    folder = f"{root.parent / f'{root.name}-staged-{store.name}'}/"
    where = (f"--git-dir={store}", f"--work-tree={store}")
    return " ".join(map(_quote, ("git", *where, "checkout-index", "-a", f"--prefix={folder}")))


def _store_unsaved(root: Path, store: Path, name: str) -> list[str]:
    """What the submodule store of the worktree at *root* holds besides commits, when no
    checkout of it shows that: staged changes and an operation in progress.  Its own linked
    worktrees keep their index there too."""
    linked = store / "worktrees"
    folders = [(store, name)]
    if linked.is_dir():
        folders += [(one, f"{name}, worktree {_printable(one.name)}") for one in linked.iterdir()]
    found = []
    for folder, label in folders:
        if _staged(folder, deletions=False):
            found.append(
                f"staged changes in the submodule {label} (write them beside the worktree with "
                f"`{_staged_copy(root, folder)}`)"
            )
        found += [
            f"an operation in progress in the submodule {label} ({step})"
            for step in _in_progress(folder)
        ]
    return found


def record_holds(gone: GoneWorktree) -> RecordHolds:
    """What dropping the record of *gone* would lose.  Judged as a whole, not file by file:
    anything that is not plainly empty holds, and so does a check that cannot run."""
    record = gone.record
    commits: list = []
    found: list[str] = []

    @contextlib.contextmanager
    def check(what: str):
        try:
            yield
        except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
            found.append(f"{what} that could not be checked ({type(exc).__name__})")

    if not _missing(gone.path):
        found.append("a folder that is still there, without its .git file")
    named = False
    unreadable_index = False
    with check("a HEAD"):
        why, named = _head_holds(record)
        found += [why] if why else []
    with check("an index"):
        unreadable_index = named  # until the comparison has run
        if named and _staged(record):
            found.append("staged changes")
        unreadable_index = False
    with check("an operation"):
        found += [f"an operation in progress ({name})" for name in _in_progress(record)]
    with check("private refs"):
        if refs := _private_refs(record):
            found.append(f"refs of its own ({_printable(', '.join(refs))})")
    with check("root refs"):
        if refs := _hand_made_refs(record):
            found.append(f"refs of its own ({_printable(', '.join(refs))})")
    with check("settings"):
        if names := _own_settings(record):
            found.append(f"settings of its own ({_printable(', '.join(names))})")
    with check("a submodule store"):
        common = record.parent.parent
        for store in _stores(record / "modules"):
            name = _printable(store.relative_to(record / "modules").as_posix())
            with check(f"the submodule {name}"):
                shared = common / store.relative_to(record)
                tips, count, tagged = _unpushed(store, shared)
                if tips:
                    copy, releases, push = _save_commands(gone.path, store, None, shared, tips)
                    holder = f"the submodule {name}"
                    commits.append(
                        LooseCommits(tips[0], count, holder, name, copy, releases, push, tagged)
                    )
                found += _store_unsaved(gone.path, store, name)
    return RecordHolds(tuple(commits), tuple(found), unreadable_index)


def _what(holds: RecordHolds) -> str:
    commits = (f"{c.count} commit(s) in {c.held_by}, the newest {c.sha}" for c in holds.commits)
    return ", ".join([*holds.found, *commits])


def held_by_records(main: str | Path) -> list[str]:
    """One line for each record of a deleted worktree of *main* that holds something: what goes
    when the clone does."""
    if not has_dot_git(main):  # no clone here: git would answer for one above
        return []
    try:
        gone = gone_worktrees(main)
    except Exception as exc:  # noqa: BLE001 — said, not passed over
        return [f"its worktree records could not be read ({type(exc).__name__})"]
    lines = []
    for item in gone:
        if holds := record_holds(item):
            path = _printable(str(item.path))
            lines.append(f"{path}: the record of this deleted worktree holds {_what(holds)}")
    return [*lines, *(line for _, line in held_by_nameless_records(main))]


def _speaks_for_a_folder(record: Path, *, moved: bool) -> bool:
    """Whether the ``gitdir`` file of *record* says where its worktree is, and that folder is
    either gone, for :func:`gone_worktrees` to judge, or still this record's own.  Where the
    clone may have *moved*, a pointer back by name to a place that is no more is one too."""
    try:
        noted = _identity(record)[-1].rstrip("\n")
        if not noted.strip():
            return False
        dot = Path(os.path.normpath(record / noted))
        if _missing(dot):
            return True
        text = dot.read_text(encoding="utf-8", errors="surrogateescape")
        back = dot.parent / text.partition("gitdir:")[2].strip()
        if (back.parent.name, back.name) != ("worktrees", record.name):
            return False
        return (moved and _missing(back)) or os.path.samefile(back, record)
    except (OSError, ValueError):
        return False


def held_by_nameless_records(
    main: str | Path, *, seen: list | None = None
) -> list[tuple[str, str]]:
    """``(record, line)`` for each record that holds something and that :func:`gone_worktrees`
    passes over although no folder is its own: its ``gitdir`` file is missing, empty or cannot be
    followed, or names a ``.git`` that is something else's.  No verb that works by path sees it,
    so only what takes the whole clone can lose it.

    Before the clone is deleted *seen* lists the gone worktrees already judged by path.  Then
    every other gone one that holds something is named too, as a ``gitdir`` file with wrong text
    leads to a path no one asks about; and a ``.git`` must point back to this very record."""
    main = Path(main)
    if not has_dot_git(main):
        return []
    found = []
    try:
        records = _common_git_folder(main) / "worktrees"
        judged = {os.path.realpath(path) for path in seen or ()}
        gone = {} if seen is None else {item.record: item for item in gone_worktrees(main)}
        for record in sorted(records.iterdir()) if records.is_dir() else []:
            item = gone.get(record)
            if item is not None:
                if os.path.realpath(item.path) in judged:
                    continue
                what = f"{_printable(str(item.path))}: the record of this deleted worktree"
            else:
                if not record.is_dir() or _speaks_for_a_folder(record, moved=seen is None):
                    continue
                # no folder is known: a name nothing has, for the commands that would save from it
                path = main.parent / f"{main.name}-record-{record.name}"
                item = GoneWorktree(path, record, "", False, path, ())
                what = "this worktree record's gitdir file leads to no worktree of its own, and"
                what = f"{_printable(str(record))}: {what}"
            if holds := record_holds(item):
                found.append((_printable(str(record)), f"{what} holds {_what(holds)}"))
    except Exception as exc:  # noqa: BLE001 — said, not passed over
        why = f"its worktree records could not be read ({type(exc).__name__})"
        return [(_printable(str(main)), why)]
    return found


def has_submodules(path: str | Path) -> bool:
    """Whether git would want ``--force`` to remove the worktree at *path* for its submodules."""
    root = Path(path)
    return (_git_folder(root) / "modules").is_dir() or next(_checkouts(root), None) is not None


def clean_beside_submodules(path: str | Path) -> bool:
    """Whether nothing but what is inside submodules is uncommitted at *path*."""
    args = ["status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=all"]
    status = _sub_git(args, where=Path(path), check=False)
    return status.returncode == 0 and not status.stdout.strip()


def scan_folder(path: str | Path, folder: str, settings, cfg, entry) -> list[PreciousFile]:
    """What in one ignored folder of a worktree must be kept: *path* is the worktree root and
    *folder* a directory below it, relative to the root.  The names, repositories, exemptions and
    bound are those of :func:`scan_worktree`, and so is a precious glob naming the folder itself.
    Two things :func:`scan_worktree` judges are not judged here: size, and a precious glob naming
    a folder above this one.

    Raises ``ValueError`` for anything but a directory reached from the root without a link, and
    for a folder git does not ignore as a whole.
    """
    root = Path(path)
    _require_worktree_root(root)
    parts = PurePosixPath(folder).parts
    names_used = {part.lower() for part in parts}
    if not parts or PurePosixPath(folder).is_absolute() or {"..", ".git"} & names_used:
        raise ValueError(f"not a folder below the worktree root: {folder!r}")
    relative = "/".join(parts)
    for end in range(1, len(parts) + 1):
        ancestor = root.joinpath(*parts[:end])
        if not stat.S_ISDIR(ancestor.lstat().st_mode):
            raise ValueError(f"not a directory reached without a link: {folder!r}")
    if not _ignored_as_a_whole(root, parts):
        raise ValueError(f"git does not ignore this folder as a whole: {folder!r}")
    for end in range(1, len(parts)):
        ancestor = root.joinpath(*parts[:end])
        with os.scandir(ancestor) as listing:
            kind = _repository(list(listing)) or (
                "dolt" if parts[end - 1].lower() == ".dolt" else ""
            )
        if kind:  # the folder is inside a repository, so it is part of one
            return _shown([_held_repository("/".join(parts[:end]), kind)])
    junk_patterns = _junk_patterns(settings.junk_globs(cfg, entry))
    found, _size = _walk_ignored(
        root,
        relative,
        names=tuple(map(str, settings.precious_names(cfg, entry))),
        released=_released(junk_patterns),
        measure=False,
        min_bytes=0,
        budget=[_SCAN_ENTRY_LIMIT],
    )
    listed = f"{relative}/"
    matched = _glob_match(listed, tuple(map(str, settings.precious_globs(cfg, entry))))
    if any(item.path == listed for item in found):
        return _shown(found)
    if matched is not None and _glob_match(listed, junk_patterns) is None:
        found.append(PreciousFile(listed, 0, "precious", matched))
    return _shown(found)


__all__ = [
    "DEFAULT_JUNK_GLOBS",
    "DEFAULT_PRECIOUS_GLOBS",
    "DEFAULT_PRECIOUS_MIN_BYTES",
    "DEFAULT_PRECIOUS_NAMES",
    "LooseCommits",
    "PreciousFile",
    "clean_beside_submodules",
    "describe",
    "has_submodules",
    "loose_commits",
    "scan_folder",
    "scan_precious",
    "scan_worktree",
    "submodule_commits",
    "uncommitted",
]
