"""The validator path set and its digest (remote-verdict trust ADR, section 4).

A verdict is only as trustworthy as the code that judged it.  The **validator** is the whole
tree that judges a remote run -- the verdict workflow file, the setup action, the runner
scripts, the verdict writer and every module it imports -- not only the workflow YAML.  The
**validator digest** pins it: the sha256 of the sorted ``<path> <git blob id>`` lines of that
set, taken at one commit.  The signer writes it into the key attestation
(``validator: {digest, paths}``, :mod:`.remote_attestation`); the verifier recomputes it from its
own git at the certificate's ``buildSignerDigest`` and requires it in the operator's
``validator_digests`` allow-list.  Both use this module, so they cannot disagree on the rule.

The set (:func:`validator_paths`) is :data:`VALIDATOR_TOOLING_PATHS` plus the verdict workflow
file, whose repo-relative path both sides know first-hand: the signer from its own run
(``GITHUB_WORKFLOW_REF``), the verifier from its pinned certificate identity.  An entry ending
in ``/`` is a directory and covers every blob under it.  **Adding a file to the set is a
validator change**: it changes every digest, and accept mode refuses the new one until the
operator allow-lists it.

Fail-closed rules (:func:`select_validator_blobs`): every entry must match at least one blob at
the commit, a match that is not a blob (a submodule) is refused, so is a blob that is not a
regular file (mode ``100644`` / ``100755``) -- a symlink's blob is its link text, so the digest
would be blind to its target -- and so is a path the line format cannot carry (a newline).

Pure: standard library only, no I/O.  Reading the tree at a commit is
``modules.work.application.validator_digest``'s.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

__all__ = [
    "VALIDATOR_TOOLING_PATHS",
    "TreeEntry",
    "ValidatorDigest",
    "ValidatorDigestError",
    "is_workflow_path",
    "select_validator_blobs",
    "validator_digest_lines",
    "validator_digest_of",
    "validator_paths",
]

#: Everything in the validator except the verdict workflow file: the setup action (and the
#: toolchain installer and pins it runs, and the main-only workflow that builds the git it
#: restores, bh-atzrge), the shard runner and shard plugin, the fence the runner
#: builds and proves around the candidate (the isolation port ``scripts/isolation.py`` and its
#: profiles, loaded from the validator's own checkout, never the candidate's: bh-08gx1e), the
#: verdict writer (``beadhive.bootstrap.remote_validation``), the signing job's attestation
#: writer (``beadhive.bootstrap.remote_attestation_writer``) and every ``beadhive`` module they
#: import, package ``__init__`` files included.  ``tests/test_validator_digest.py`` proves this
#: covers the writer's import closure and every file the runner loads.  The candidate's own
#: ``scripts/isolate`` and ``scripts/hermetic.sh`` are deliberately absent: the validator never
#: runs them, and the fence it proves does not depend on them.  The legs' seed verifier
#: (``scripts/validate_leg_seed.py``, trust ADR Amendment LC, LC.2) and the seed manifest rules
#: it loads (``scripts/validate_seed.py``) decide a leg's ``restore-verified``, so they are
#: validator files too (bh-envkyx).
VALIDATOR_TOOLING_PATHS: tuple[str, ...] = (
    ".github/actions/validate-setup/",
    ".github/workflows/validate-git.yml",
    "scripts/install_toolchain.py",
    "scripts/isolation-profiles.toml",
    "scripts/isolation.py",
    "scripts/toolchain.toml",
    "scripts/validate_leg_seed.py",
    "scripts/validate_runner.py",
    "scripts/validate_seed.py",
    "scripts/validate_shard_plugin.py",
    "src/beadhive/__init__.py",
    "src/beadhive/bootstrap/__init__.py",
    "src/beadhive/bootstrap/remote_attestation_writer.py",
    "src/beadhive/bootstrap/remote_validation.py",
    "src/beadhive/modules/__init__.py",
    "src/beadhive/modules/work/__init__.py",
    "src/beadhive/modules/work/application/__init__.py",
    "src/beadhive/modules/work/application/validator_digest.py",
    "src/beadhive/modules/work/domain/__init__.py",
    "src/beadhive/modules/work/domain/advisory_verdict.py",
    "src/beadhive/modules/work/domain/remote_attestation.py",
    "src/beadhive/modules/work/domain/remote_validation.py",
    "src/beadhive/modules/work/domain/validator_digest.py",
)

_WORKFLOW_PATH = re.compile(
    r"\.(?:github|gitea|forgejo)/workflows/[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.ya?ml"
)
_BLOB_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
#: The git tree modes of a regular file; a symlink (120000) is a blob holding only link text.
_REGULAR_FILE_MODES = frozenset({"100644", "100755"})


class ValidatorDigestError(ValueError):
    """The validator digest cannot be computed: nothing about the validator is established."""


def is_workflow_path(value: object) -> bool:
    """Whether ``value`` is a repo-relative workflow file path (``.github/workflows/x.yml``)."""
    return isinstance(value, str) and _WORKFLOW_PATH.fullmatch(value) is not None


def validator_paths(workflow: str) -> tuple[str, ...]:
    """The validator path set for the verdict workflow at ``workflow``, sorted."""
    if not is_workflow_path(workflow):
        raise ValidatorDigestError(
            f"the verdict workflow must be a .github/workflows/<name>.yml path: {workflow!r}"
        )
    return tuple(sorted({workflow, *VALIDATOR_TOOLING_PATHS}))


@dataclass(frozen=True)
class TreeEntry:
    """One ``git ls-tree -r`` entry: ``mode``, ``type`` (blob, commit), ``object`` id, ``path``."""

    mode: str
    type: str
    object: str
    path: str


def _covers(entry: str, path: str) -> bool:
    return path.startswith(entry) if entry.endswith("/") else path == entry


def select_validator_blobs(entries: Iterable[TreeEntry], paths: Sequence[str]) -> dict[str, str]:
    """``{path: blob id}`` of the tree ``entries`` the path set ``paths`` covers.

    Raises :class:`ValidatorDigestError` when an entry of ``paths`` matches no blob, when a
    covered tree entry is not a blob (a submodule) or not a regular file (a symlink, whose blob
    is only its link text), or when a covered path or blob id cannot be carried by the
    ``<path> <blob id>`` line format.
    """
    selected: dict[str, str] = {}
    matched: set[str] = set()
    for item in entries:
        covering = [entry for entry in paths if _covers(entry, item.path)]
        if not covering:
            continue
        if item.type != "blob":
            raise ValidatorDigestError(f"validator path {item.path!r} is a {item.type}, not a blob")
        if item.mode not in _REGULAR_FILE_MODES:
            raise ValidatorDigestError(
                f"validator path {item.path!r} has mode {item.mode}, not a regular file"
            )
        if "\n" in item.path or not _BLOB_ID.fullmatch(item.object):
            raise ValidatorDigestError(f"validator path {item.path!r} cannot be digested")
        selected[item.path] = item.object
        matched.update(covering)
    absent = [entry for entry in paths if entry not in matched]
    if absent:
        raise ValidatorDigestError(
            f"validator path(s) absent at the commit: {', '.join(sorted(absent))}"
        )
    return selected


def validator_digest_lines(blobs: Mapping[str, str]) -> str:
    """The digested text: one ``<path> <blob id>\\n`` line per blob, sorted by path bytes."""
    ordered = sorted(blobs.items(), key=lambda item: item[0].encode())
    return "".join(f"{path} {blob}\n" for path, blob in ordered)


def validator_digest_of(blobs: Mapping[str, str]) -> str:
    """sha256 (lowercase hex) of :func:`validator_digest_lines` -- the validator digest."""
    return hashlib.sha256(validator_digest_lines(blobs).encode()).hexdigest()


@dataclass(frozen=True)
class ValidatorDigest:
    """The validator at one commit: its ``digest`` and the sorted blob ``paths`` it covers.

    :meth:`to_json` is the key attestation's ``validator`` object (``{digest, paths}``).
    """

    commit: str
    digest: str
    paths: tuple[str, ...]

    @classmethod
    def of(cls, commit: str, blobs: Mapping[str, str]) -> ValidatorDigest:
        ordered = tuple(sorted(blobs, key=str.encode))
        return cls(commit=commit, digest=validator_digest_of(blobs), paths=ordered)

    def to_json(self) -> dict:
        return {"digest": self.digest, "paths": list(self.paths)}
