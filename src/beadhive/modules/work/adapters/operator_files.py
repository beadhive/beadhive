"""Which untracked and ignored files of a checkout a git operation would write over.

One check for every caller (bh-mq1elp). It imports nothing above git itself, so that both the
merge tier and the low-level repository safety code can use it.
"""

from __future__ import annotations

import os
import re
import subprocess
from bisect import bisect_left
from pathlib import Path

from .tracked_edits import submodules


def git_reader(clone: Path):
    """Read-only git in ``clone``. It takes no optional lock, and it reads a file name that is
    not UTF-8 as it is (the name goes back to git byte for byte)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(clone), *args],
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
    ignored_only: bool = False,
) -> str:
    """The untracked and ignored files of ``main`` that merging ``branch`` onto ``base`` would
    overwrite, as a sentence; ``""`` for none. ``ignored_only`` leaves out what git does not
    ignore.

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
        local
        for local in (ignored if ignored_only else untracked | ignored)
        if reaches(local, left_behind=left_behind)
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
