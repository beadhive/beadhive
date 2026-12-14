"""``validator_digest(commit)``: the validator digest read from git (trust ADR, section 4).

Shared by the signer (the aggregate job, over its tooling checkout at ``workflow.sha``) and the
verifier (over its own clone, at the certificate's ``buildSignerDigest``), so both compute the
digest by one rule: :mod:`beadhive.modules.work.domain.validator_digest` over the output of
``git ls-tree -r -z --full-tree <commit>``.

A commit git cannot find is a :class:`ValidatorDigestError`, never a skip: the verifier treats
it as a failure.  The commit must be named by its full object id; a branch or tag name, which
could move, is refused.  Reachability from the integration branch is the verifier's check, not
this function's.

Standard library and the work domain only, so the runner can import it from the tooling
checkout (it is itself in the validator path set).
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from ..domain.validator_digest import (
    TreeEntry,
    ValidatorDigest,
    ValidatorDigestError,
    select_validator_blobs,
    validator_paths,
)

__all__ = ["GitRunner", "read_tree", "validator_digest"]

#: Runs ``git <args>`` in a repository and returns (returncode, stdout bytes).
GitRunner = Callable[[Sequence[str], Path], tuple[int, bytes]]

_OBJECT_ID_LENGTHS = (40, 64)


def _run_git(args: Sequence[str], repo: Path) -> tuple[int, bytes]:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
    )
    return proc.returncode, proc.stdout


def _is_full_object_id(value: str) -> bool:
    return len(value) in _OBJECT_ID_LENGTHS and all(c in "0123456789abcdef" for c in value)


def read_tree(commit: str, *, repo: str | Path = ".", git: GitRunner = _run_git) -> list[TreeEntry]:
    """Every entry of ``commit``'s tree, recursively (``git ls-tree -r -z --full-tree``)."""
    if not isinstance(commit, str) or not _is_full_object_id(commit):
        raise ValidatorDigestError(f"the validator commit must be a full object id: {commit!r}")
    code, out = git(["ls-tree", "-r", "-z", "--full-tree", f"{commit}^{{commit}}"], Path(repo))
    if code != 0:
        raise ValidatorDigestError(f"commit {commit} is not available in {repo}")
    return list(_parse_ls_tree(out))


def _parse_ls_tree(out: bytes) -> Iterator[TreeEntry]:
    for record in out.split(b"\0"):
        if not record:
            continue
        meta, sep, path = record.partition(b"\t")
        fields = meta.split(b" ")
        if not sep or len(fields) != 3:
            raise ValidatorDigestError("unexpected git ls-tree output")
        try:
            mode, kind, obj = (field.decode("ascii") for field in fields)
            name = path.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidatorDigestError(f"undecodable git ls-tree entry: {exc}") from None
        yield TreeEntry(mode=mode, type=kind, object=obj, path=name)


def validator_digest(
    commit: str,
    *,
    workflow: str,
    repo: str | Path = ".",
    git: GitRunner = _run_git,
) -> ValidatorDigest:
    """The validator digest at ``commit`` for the verdict workflow at ``workflow``.

    ``workflow`` is the verdict workflow's repo-relative path (``.github/workflows/<name>.yml``);
    ``repo`` the repository to read; ``git`` an injectable runner for tests.  Raises
    :class:`ValidatorDigestError` when the commit is not a full object id or is not in ``repo``,
    or when the path set does not resolve to blobs at it (``select_validator_blobs``).
    """
    paths = validator_paths(workflow)
    blobs = select_validator_blobs(read_tree(commit, repo=repo, git=git), paths)
    return ValidatorDigest.of(commit, blobs)
