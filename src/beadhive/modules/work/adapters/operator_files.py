"""Which untracked and ignored files of a checkout a git operation would write over.

One check for every caller (bh-mq1elp). It imports nothing above git itself, so that both the
merge tier and the low-level repository safety code can use it.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from bisect import bisect_left
from pathlib import Path

from .tracked_edits import submodules


def git_reader(clone: Path):
    """Read-only git in ``clone``. It takes no optional lock, and it reads a file name that is
    not UTF-8 as it is (the name goes back to git byte for byte)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(clone), *args],
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            env=env,
        )

    return git


def _shown(path: str) -> str:
    """``path`` as it can be printed, whatever bytes its name is made of."""
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def operator_file_issue(
    main: Path,
    base: str,
    branch: str,
    *,
    replay: bool = False,
) -> str:
    """The untracked and ignored files of ``main`` that merging ``branch`` onto ``base`` would
    overwrite, as a sentence; ``""`` for none.

    What an ignored file holds does not matter: writing over it makes it a tracked file, which a
    later abort or reset removes."""
    git = git_reader(main)
    listings = (
        ("--others", "--exclude-standard"),
        ("--others", "--ignored", "--exclude-standard"),
    )
    # ``--directory`` names a directory git would not look into (a virtualenv, a cache) once
    # instead of file by file. It is opened below only where the operation reaches into it.
    listed = [git("ls-files", *options, "--directory", "-z") for options in listings]
    if any(result.returncode != 0 for result in listed):
        return f"cannot inspect operator files in {main}"
    if not any((result.stdout or "").strip("\0") for result in listed):
        return ""

    base_tree = git("ls-tree", "-r", "-z", base)
    merged = git("merge-tree", "--write-tree", base, branch)
    tree = (merged.stdout or "").splitlines()[:1]
    if (
        base_tree.returncode != 0
        or merged.returncode not in (0, 1)
        or not tree
        or not re.fullmatch(r"[0-9a-f]{40,64}", tree[0])
    ):
        return f"cannot inspect incoming paths for {branch} onto {base}"
    changed = git("diff", "--name-only", "-z", base, tree[0])
    result_tree = git("ls-tree", "-r", "--name-only", "-z", tree[0])
    if changed.returncode != 0 or result_tree.returncode != 0:
        return f"cannot inspect incoming paths for {branch} onto {base}"
    result_paths = set((result_tree.stdout or "").split("\0"))
    base_paths = {line.partition("\t")[2] for line in (base_tree.stdout or "").split("\0")}
    incoming_paths = set((changed.stdout or "").split("\0")) & result_paths
    if replay:
        touched = git("log", "--format=", "--name-only", "-z", f"{base}..{branch}")
        if touched.returncode != 0:
            return f"cannot inspect incoming paths for {branch} onto {base}"
        incoming_paths |= set((touched.stdout or "").split("\0"))
    touched_paths = incoming_paths | base_paths
    touched_paths.discard("")
    sorted_touched = sorted(touched_paths)

    def reaches(local: str, *, left_behind=frozenset()) -> bool:
        if local in touched_paths and local not in left_behind:
            return True
        parts = local.split("/")
        if any("/".join(parts[:index]) in touched_paths for index in range(1, len(parts))):
            return True
        prefix = local + "/"
        index = bisect_left(sorted_touched, prefix)
        return index < len(sorted_touched) and sorted_touched[index].startswith(prefix)

    # A repository inside this one is a single entry, with a slash at the end.
    repositories: set[str] = set()
    found: list[set[str]] = []
    for options, result in zip(listings, listed, strict=True):
        entries = [path for path in (result.stdout or "").split("\0") if path]
        opened = [path for path in entries if path.endswith("/") and reaches(path.rstrip("/"))]
        entries = [path for path in entries if not path.endswith("/")]
        if opened:
            inside = git("--literal-pathspecs", "ls-files", *options, "-z", "--", *opened)
            if inside.returncode != 0:
                return f"cannot inspect operator files in {main}"
            entries += [path for path in (inside.stdout or "").split("\0") if path]
        repositories |= {path.rstrip("/") for path in entries if path.endswith("/")}
        found.append({path.rstrip("/") for path in entries})
    untracked, ignored = found
    # Git leaves the checkout of a submodule behind that a tree does without, and writes nothing
    # into it where `base` has the submodule. It is in the way only of anything else there.
    left_behind = (repositories & submodules(base_tree.stdout or "")) - incoming_paths

    collisions = sorted(
        local for local in untracked | ignored if reaches(local, left_behind=left_behind)
    )
    if collisions:
        return (
            "untracked path collides with the incoming merge: "
            + ", ".join(
                f"{_shown(local)} (ignored, so git status does not show it)"
                if local in ignored
                else _shown(local)
                for local in collisions[:10]
            )
            + "; git would overwrite it: move it away or delete it first"
        )
    return ""


def _records(output: str) -> list[str]:
    return [record for record in (output or "").split("\0") if record]


def _repositories(main: Path, folder: str) -> list[str]:
    """``folder`` and whatever below it is a git repository of its own."""
    return [
        Path(root).relative_to(main).as_posix()
        for root, directories, files in os.walk(main / folder)
        if ".git" in directories or ".git" in files
    ]


def switch_back_issue(main: Path, base: str) -> str:
    """What would be lost by committing all of ``main`` with ``git add -A`` on another branch and
    switching back to ``base``, as a list with the remedy; ``""`` for nothing.

    The switch back writes every path of ``base`` that the commit does not hold as ``base`` has
    it. Such a path is refused when it, or a folder above it, is (or is inside) a git repository
    that is no submodule of ``base``, and when what stands there is ignored: the commit holds
    neither. Everything is asked of ``base`` and the disk, so what has been staged since does
    not matter."""
    git = git_reader(main)
    unreadable = f"cannot inspect operator files in {main}"
    if git("rev-parse", "-q", "--verify", f"{base}^{{commit}}").returncode == 1:
        return ""  # nothing committed yet, so there is nothing to write
    tree = git("ls-tree", "-r", "-z", base)
    changed = git("diff-index", "--name-only", "--no-renames", "-z", base)
    staged = git("ls-files", "-s", "-z")
    if tree.returncode != 0 or changed.returncode != 0 or staged.returncode != 0:
        return unreadable
    kept = submodules(tree.stdout)
    of_base = {record.partition("\t")[2] for record in _records(tree.stdout)}
    index: set[str] = set()
    links: set[str] = set()  # repositories as the index has them: it holds none of their files
    for record in _records(staged.stdout):
        meta, _tab, path = record.partition("\t")
        index.add(path)
        if meta.startswith("160000 "):
            links.add(path)

    repositories: set[str] = set()
    standing: set[str] = set()  # files and links where the switch back writes, not in the index
    folders: set[str] = set()  # folders where it writes a file
    for path in _records(changed.stdout):
        if path not in of_base:
            continue
        parts = path.split("/")
        for end in range(1, len(parts) + 1):
            at = "/".join(parts[:end])
            try:
                mode = os.lstat(main / at).st_mode
            except (FileNotFoundError, NotADirectoryError):
                break
            if not stat.S_ISDIR(mode):
                if at not in index:
                    standing.add(at)
                break
            if at in kept:
                continue  # git leaves the folder of a submodule as it is
            if at in links or (main / at / ".git").exists():
                repositories.add(at)
            if end == len(parts):
                folders.add(at)
                below = [
                    *_repositories(main, at),
                    *(x for x in links if x.startswith(f"{at}/") and (main / x).exists()),
                ]
                repositories.update(x for x in below if x not in kept)

    def outside(paths: set[str]) -> list[str]:
        """``paths`` that are in no repository: git will not be asked about the others."""
        return sorted(
            path
            for path in paths
            if not any(path == repo or path.startswith(f"{repo}/") for repo in repositories)
        )

    ignored: list[str] = []
    if files := outside(standing):
        # ``--no-index``: a file in the place of a tracked folder is ignored all the same
        asked = git(
            "check-ignore",
            "--no-index",
            "--stdin",
            "-z",
            stdin="".join(f"./{path}\0" for path in files),
        )
        if asked.returncode not in (0, 1):
            return unreadable
        ignored += [path.removeprefix("./") for path in _records(asked.stdout)]
    if inside := outside(folders):
        listed = git(
            "--literal-pathspecs",
            "ls-files",
            "--others",
            "--ignored",
            "--exclude-standard",
            "-z",
            "--",
            *(f"{path}/" for path in inside),
        )
        if listed.returncode != 0:
            return unreadable
        ignored += _records(listed.stdout)

    found = dict.fromkeys(ignored, "ignored, so git status does not show it")
    found |= dict.fromkeys(repositories, "a git repository, whose files the snapshot cannot hold")
    if not found:
        return ""
    named = ", ".join(f"{_shown(path)} ({found[path]})" for path in sorted(found)[:10])
    return f"{named}: move it away or delete it first"
