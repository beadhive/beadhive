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

import fnmatch
import functools
import os
import re
import stat
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Literal

from .modules.config.contracts import (
    BD_BACKUP_STORE_GLOBS,
    DEFAULT_JUNK_GLOBS,
    DEFAULT_PRECIOUS_GLOBS,
    DEFAULT_PRECIOUS_MIN_BYTES,
    DEFAULT_PRECIOUS_NAMES,
)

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
        shown.append(f"and {len(found) - limit} more")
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
    return scan_precious(
        path,
        precious_globs=settings.precious_globs(cfg, entry),
        junk_globs=settings.junk_globs(cfg, entry),
        min_bytes=settings.precious_min_bytes(cfg, entry),
        precious_names=settings.precious_names(cfg, entry),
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
    "PreciousFile",
    "describe",
    "scan_folder",
    "scan_precious",
    "scan_worktree",
    "uncommitted",
]
