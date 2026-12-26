"""The edits to tracked files that ``git status`` is wrong about (bh-ktxadq, bh-0vrrr3).

It says nothing about a file marked assume-unchanged or skip-worktree, though a reset overwrites
such a file and a worktree removal deletes it.  Git is asked about a copy of the index without the
marks, so the index of the checkout stays as it is.

Standard library only: ``bh worktree local-reclaim`` runs without the configuration or the hive.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

#: For git on a copy of an index: write a whole one that marks nothing assume-unchanged by itself,
#: and name every file that is not as git left it, also where the conversion drops the difference.
COPY_SETTINGS = (
    "core.splitIndex=false",
    "core.ignoreStat=false",
    "core.quotePath=true",
    "diff.autoRefreshIndex=false",
)

#: ``git(*args, index=Path, text_input=str)``: git in the checkout, reading the index at ``index``.
Git = Callable[..., "subprocess.CompletedProcess[str]"]


def edited_paths(
    clone: Path, wrote: str, back: str, index: Path, run: Git, *, heed_file_mode: bool = False
) -> tuple[list[str], str]:
    """The tracked paths of ``clone`` that are neither what git wrote for the tree ``wrote`` nor
    what it will write for ``back``, or what git said when it failed. ``index`` is a copy.

    The exec bit counts, also under ``core.fileMode=false``, because a reset writes the file again.
    With ``heed_file_mode``, for a removal, it counts only where git reads it."""

    def git(*args, index=index, **kwargs):
        return run(*args, index=index, **kwargs)

    marks = git("ls-files", "-v")  # quoted names, which --stdin reads back
    if marks.returncode != 0:
        return [], marks.stderr or "git ls-files failed"
    hidden = [line[2:] for line in marks.stdout.split("\n") if line[:1].islower()]
    if hidden:
        shown = git(
            "update-index", "--no-assume-unchanged", "--stdin", text_input="\n".join(hidden) + "\n"
        )
        if shown.returncode != 0:
            return [], shown.stderr or "git update-index failed"

    # At a conflict git writes the tree AUTO_MERGE and leaves its conflicted paths unmerged.
    merged = ["--diff-filter=u"] if wrote == "AUTO_MERGE" else []
    on_disk = git("diff", "--no-renames", "--name-only", "-z", wrote, "--")
    in_index = git("diff", "--cached", "--no-renames", "--name-only", "-z", *merged, wrote, "--")
    if on_disk.returncode != 0 or in_index.returncode != 0:
        return [], on_disk.stderr or in_index.stderr or "git diff failed"
    staged = set(in_index.stdout.split("\0")) - {""}
    suspects = set(on_disk.stdout.split("\0")) - {""} - staged
    if suspects:
        # Where ``back`` has files instead of the submodule, they would be written into it.
        links = submodules(git("ls-tree", "-r", "-z", back).stdout)
        suspects -= {path for path in suspects & links if _is_directory(clone / path)}
    modes = not (
        heed_file_mode and git("config", "--type=bool", "core.fileMode").stdout.strip() == "false"
    )
    # Git leaves a file alone that is the same in both trees, even where their attributes differ.
    for tree, attributes in ((wrote, ()), (back, (f"--attr-source={back}",))):
        if not suspects:
            break
        with tempfile.TemporaryDirectory(dir=index.parent) as written:
            # A path that git cannot write is missing there, so it stays an edit.
            scratch = index.with_name("tree")
            git("read-tree", tree, index=scratch)
            names = "".join(f"{path}\0" for path in sorted(suspects))
            write = ("checkout-index", "-z", "--stdin", f"--prefix={written}/")
            git(*attributes, *write, index=scratch, text_input=names)
            suspects = {
                path for path in suspects if not _same_file(clone, Path(written), path, modes)
            }
    return sorted(staged | suspects), ""


def submodules(listed: str) -> set[str]:
    """The paths of the submodules in the output of ``git ls-tree -r -z``."""
    lines = listed.split("\0")
    return {line.partition("\t")[2] for line in lines if line.startswith("160000 ")}


def _is_directory(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _same_file(clone: Path, written: Path, path: str, exec_bit: bool) -> bool:
    """Is ``path`` in ``clone`` the file, or the symbolic link, that ``written`` has there?"""
    mine, other = clone / path, written / path
    try:
        if mine.parent.resolve() != clone.resolve() / Path(path).parent:
            return False  # reached through a link, so it is not at that path
        modes = mine.lstat().st_mode, other.lstat().st_mode
        if all(map(stat.S_ISLNK, modes)):
            return os.readlink(mine) == os.readlink(other)
        if not all(map(stat.S_ISREG, modes)) or (exec_bit and (modes[0] ^ modes[1]) & stat.S_IXUSR):
            return False
        return mine.read_bytes() == other.read_bytes()
    except OSError:
        return False


def _environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def marks(clone: Path, paths: list[str]) -> dict[str, tuple[str, ...]]:
    """Which of ``assume-unchanged`` and ``skip-worktree`` the index of ``clone`` sets on each of
    ``paths``.  Raises when git cannot tell."""
    listed = subprocess.run(
        ["git", "-C", str(clone), "--literal-pathspecs", "ls-files", "-v", "-z", "--", *paths],
        env=_environment(),
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="surrogateescape",
    ).stdout
    found = {}
    for entry in filter(None, listed.split("\0")):
        tag, path = entry[0], entry[2:]
        assume = ("assume-unchanged",) if tag.islower() else ()
        found[path] = assume + (("skip-worktree",) if tag.upper() == "S" else ())
    return found


def hidden_edits(
    clone: Path, *, timeout: float | None = None, heed_file_mode: bool = True
) -> list[str]:
    """The files of the checkout at ``clone`` marked assume-unchanged or skip-worktree whose
    content is not that of ``HEAD``: what ``git status`` leaves out and a removal would delete.
    A marked file that is not there holds nothing, as in a sparse checkout. Raises when git
    cannot tell.

    ``heed_file_mode`` is for a removal: without it, before git writes the files again, the exec
    bit counts also under ``core.fileMode=false``."""
    environment = _environment()
    settings = [word for setting in COPY_SETTINGS for word in ("-c", setting)]

    def git(*args, index=None, text_input=None):
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(clone), *settings, *args],
            env={**environment, **({"GIT_INDEX_FILE": str(index)} if index else {})},
            input=text_input,
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",  # a name need not be UTF-8
            timeout=timeout,
        )

    def answer(*args, **kwargs) -> str:
        result = git(*args, **kwargs)
        if result.returncode != 0:
            raise OSError(f"git {args[0]} failed: {(result.stderr or '').strip()[:200]}")
        return result.stdout

    # ``S`` is skip-worktree, a small letter assume-unchanged.
    marked = [
        entry[2:]
        for entry in answer("ls-files", "-v", "-z").split("\0")
        if entry and (entry[0] == "S" or entry[0].islower())
    ]
    present = [path for path in marked if os.path.lexists(clone / path)]
    if not present:
        return []
    where = answer("rev-parse", "--path-format=absolute", "--git-path", "index")
    with tempfile.TemporaryDirectory(prefix="bh-hidden-") as scratch:
        index = Path(scratch) / "index"
        shutil.copy2(where.rstrip("\n"), index)  # with its time, for git's racy-file check
        names = "".join(f"{path}\0" for path in present)
        for unmark in ("--no-assume-unchanged", "--no-skip-worktree"):
            answer("update-index", unmark, "-z", "--stdin", index=index, text_input=names)
        paths, error = edited_paths(
            clone, "HEAD", "HEAD", index, git, heed_file_mode=heed_file_mode
        )
    if error:
        raise OSError(error.strip()[:200])
    return sorted(set(paths) & set(present))
