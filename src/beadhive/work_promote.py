"""Promote ``main`` from a staging integration branch's attested-green tip (bh-8a4yr5, D3).

A shared-mode hive may set ``work.integration_branch`` to a staging branch that is not always
green: frames land on it and push it (:mod:`beadhive.work_shared_land`), and never push ``main``.
``main`` moves only through :func:`promote`, which fast-forwards it to the remote staging tip when
that exact tree has a green attestation (:func:`beadhive.prepush.check_push_main`, the same
predicate the main-push gate and the release pre-flight ask) and refuses on any doubt.

The push carries no ``+`` and leases ``main`` at the tip this call fetched, so a promotion can
never rewrite ``main`` or overwrite a land that raced it. Entry point:
``scripts/promote-staging.py`` (``just promote-staging``); it is a script rather than a ``bh work``
verb so the operation catalog and wire contract stay untouched.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import prepush, registry, worktree, worktree_merge
from .config_consumer_ports import work_settings as config

#: The branch a promotion fast-forwards: the always-green production branch.
PROMOTE_TARGET = "main"


@dataclass(frozen=True)
class Promoted:
    ok: bool
    sha: str = ""
    detail: str = ""


def _git(main, *args: str):
    return worktree._run_git(["git", "-C", str(main), *args], check=False, capture=True)


def promote(cfg, entry) -> Promoted:
    """Fast-forward ``<remote>/main`` to ``<remote>/<integration_branch>`` iff that tip is green."""
    staging = config.integration_branch(cfg, entry)
    if staging == PROMOTE_TARGET:
        return Promoted(
            False,
            detail=f"work.integration_branch is {PROMOTE_TARGET!r}: there is no staging branch "
            "to promote from",
        )
    remote = worktree.shared_remote(cfg, entry)
    refusal = worktree.shared_remote_refusal(remote)
    if refusal:
        return Promoted(False, detail=refusal)
    main = registry.hive_dir(entry)
    shas: dict[str, str] = {}
    for branch in (staging, PROMOTE_TARGET):
        tracking = f"refs/remotes/{remote}/{branch}"
        res = _git(main, "fetch", remote, f"+refs/heads/{branch}:{tracking}")
        sha = worktree_merge._ref_sha(main, tracking) if res.returncode == 0 else ""
        if not sha:
            return Promoted(False, detail=f"could not fetch {remote}/{branch}")
        shas[branch] = sha
    tip, current = shas[staging], shas[PROMOTE_TARGET]
    if tip == current:
        return Promoted(True, tip, f"{PROMOTE_TARGET} is already at {staging} ({tip[:12]})")
    if _git(main, "merge-base", "--is-ancestor", current, tip).returncode != 0:
        return Promoted(
            False,
            detail=f"{PROMOTE_TARGET} ({current[:12]}) is not an ancestor of {staging} "
            f"({tip[:12]}): not a fast-forward",
        )
    ok, why = prepush.check_push_main(
        tip, registry.hive_key(entry), on_miss="the promotion is refused"
    )
    if not ok:
        return Promoted(False, detail=f"{staging} tip {tip[:12]} has no green attestation: {why}")
    ref = f"refs/heads/{PROMOTE_TARGET}"
    res = _git(main, "push", f"--force-with-lease={ref}:{current}", remote, f"{tip}:{ref}")
    if res.returncode != 0:
        return Promoted(False, detail=((res.stderr or "") + (res.stdout or "")).strip())
    return Promoted(True, tip, f"{PROMOTE_TARGET} fast-forwarded to {staging} ({tip[:12]})")
