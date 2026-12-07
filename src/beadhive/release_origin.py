"""The release preflight's origin check for a hive in shared integration mode (bh-ox5obz).

A shared-integration hive's ``main`` is pushed continuously by frames (bh-4nozqp), so a release
cut from a stale or diverged local ``main`` would either be rejected late or release over commits
another frame pushed meanwhile. In that mode the release fetches ``origin/<integration_branch>``
first and compares it with the local tip BEFORE the bump (the last reversible moment, bh-67utw):

=========  ==============================================  =================================
fetch      origin vs local ``main``                        result
=========  ==============================================  =================================
fails      n/a                                             refuse (cannot verify origin)
ok         equal                                           proceed
ok         origin ahead (local is an ancestor)             refuse: fast-forward, re-attest
ok         diverged                                        refuse: land local commits first
ok         local ahead by non-bump commits                 refuse: land through the shared path
ok         local ahead by ONE tip bump commit only         proceed (a re-run after a failed push)
=========  ==============================================  =================================

A hive NOT in shared mode is untouched: nothing is fetched and the hold-main flow (local ahead of
origin by many landed commits) is exactly as before. The mode is resolved by
:func:`beadhive.worktree.shared_integration_active` (the one predicate the shared land uses, which
fails closed to "not shared") and the remote and fetch by :func:`beadhive.worktree.shared_fetch`
(the one helper, including its ``upstream`` refusal), so the release and the land cannot disagree.

The race AFTER this check (origin moves between the preflight and the push) is closed by the push,
not here: ``scripts/push-main.sh`` pushes main and the tag in one ``git push --atomic`` with no
force, so a moved origin rejects the whole push as non-fast-forward and nothing leaves.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import config_work_settings, registry

PROCEED, REFUSE = "proceed", "refuse"


@dataclass(frozen=True)
class OriginVerdict:
    """``state`` is :data:`PROCEED` or :data:`REFUSE`; ``shared`` says whether the hive is in
    shared mode (a non-shared hive always proceeds, having fetched nothing)."""

    state: str
    shared: bool
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.state == PROCEED


def _git(main: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(main), *args], capture_output=True, text=True, check=False
    )


def _is_ancestor(main: Path, ancestor: str, descendant: str) -> bool:
    return _git(main, "merge-base", "--is-ancestor", ancestor, descendant).returncode == 0


def _non_bump_commits(
    main: Path, base: str, tip: str, paths_ok: Callable[[set[str], bool], bool]
) -> list[str]:
    """Short ``sha subject`` lines for the commits in ``base..tip`` that are not the release's
    own bump commit. At most ONE bump commit is allowed and only at the tip: a ``bump: version ``
    subject touching exactly the files ``paths_ok`` (:func:`beadhive.release._release_paths_ok`,
    injected by the caller so this module never imports ``release``, which imports it) accepts."""
    shas = _git(main, "rev-list", "--reverse", f"{base}..{tip}").stdout.split()
    out: list[str] = []
    for sha in shas:
        subject = _git(main, "show", "-s", "--format=%s", sha).stdout.strip()
        files = set(
            _git(main, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).stdout.split()
        )
        parent_has_cargo = _git(main, "cat-file", "-e", f"{sha}^:Cargo.toml").returncode == 0
        is_bump = (
            sha == shas[-1]
            and subject.startswith("bump: version ")
            and paths_ok(files, parent_has_cargo)
        )
        if not is_bump:
            out.append(f"{sha[:12]} {subject}")
    return out


def check(
    cfg, entry, push_remote: str | None = None, *, paths_ok: Callable[[set[str], bool], bool]
) -> OriginVerdict:
    """The outcome table for ``entry`` (see the module docstring); fetches only in shared mode.

    ``push_remote`` is the remote the release will push to (``just release ... remote=``). In shared
    mode the check verifies ``work.push_remote``, so a different push target is refused: the check
    would otherwise vouch for a remote the release does not touch."""
    from . import worktree

    if not worktree.shared_integration_active(cfg, entry):
        return OriginVerdict(PROCEED, False)
    shared = worktree.shared_remote(cfg, entry)
    if push_remote and push_remote != shared:
        return OriginVerdict(
            REFUSE,
            True,
            f"✗ the release would push to {push_remote!r} but this hive's shared remote "
            f"(work.push_remote) is {shared!r}: the origin check verified {shared!r}, not "
            f"{push_remote!r}. Nothing was fetched or pushed.\n"
            f"  Fix: release to {shared!r} (drop remote=), or change work.push_remote.",
        )
    main = registry.hive_dir(entry)
    branch = config_work_settings.integration_branch(cfg, entry)
    fetched = worktree.shared_fetch(cfg, entry)
    if not fetched.ok:
        return OriginVerdict(
            REFUSE,
            True,
            f"✗ cannot verify {fetched.ref}: the fetch failed, so nothing was checked and "
            "nothing was pushed"
            + (f":\n  {fetched.detail}" if fetched.detail else "")
            + "\n  Fix the remote and re-run.",
        )
    local = _git(main, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").stdout.strip()
    if not local:
        return OriginVerdict(REFUSE, True, f"✗ no local {branch} branch in {main}")
    if local == fetched.sha:
        return OriginVerdict(PROCEED, True, f"✓ local {branch} equals {fetched.ref}")
    if _is_ancestor(main, local, fetched.sha):
        return OriginVerdict(
            REFUSE,
            True,
            f"✗ {fetched.ref} ({fetched.sha[:12]}) is ahead of local {branch} ({local[:12]}): "
            "other frames pushed commits this release would miss.\n"
            f"  Fix: fast-forward local {branch} (`git -C {main} merge --ff-only {fetched.ref}`), "
            "re-attest the new tip (`just attest`), then re-run the release.",
        )
    if not _is_ancestor(main, fetched.sha, local):
        return OriginVerdict(
            REFUSE,
            True,
            f"✗ local {branch} ({local[:12]}) and {fetched.ref} ({fetched.sha[:12]}) have "
            "diverged.\n"
            "  Fix: land the local commits through `bh work` (the shared land rebases them onto "
            f"{fetched.ref}), fast-forward local {branch}, then re-run the release.",
        )
    extra = _non_bump_commits(main, fetched.sha, local, paths_ok)
    if extra:
        shown = "\n".join(f"    {line}" for line in extra[:10])
        return OriginVerdict(
            REFUSE,
            True,
            f"✗ local {branch} is ahead of {fetched.ref} by {len(extra)} commit(s) that are not "
            f"release bump commits:\n{shown}\n"
            "  Unpushed landed work must reach origin through the shared land path first "
            "(`bh work merge`), not ride in on the release push.",
        )
    return OriginVerdict(
        PROCEED, True, f"✓ local {branch} is {fetched.ref} plus the release bump commit only"
    )
