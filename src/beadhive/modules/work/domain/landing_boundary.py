"""The landing boundary: which acceptance column a validation falls in (trust ADR, "Terms").

``landing_boundary(phase, target_ref, integration_branch) -> Column`` is the ONE place an
operation is mapped to a column of the remote-verdict trust ADR's acceptance table
(``docs/design/remote-verdict-trust-adr.md``, "Terms" and section 6; the routing ADR's D4).
The router, the trust seam and the boundary read filter all import it; nothing else maps an
operation to a column, and nothing derives a column from ``main_gate`` or the phase string
alone.

Its contract is an **allow-list on normalised full refs**:

* **Normalise first.** ``target_ref`` and ``integration_branch`` are both normalised to a full
  branch ref ``refs/heads/<name>`` (:func:`normalise_branch_ref`): a bare ``main`` becomes
  ``refs/heads/main``, a value already under ``refs/heads/`` is kept, and anything else -- a
  tag, a remote-tracking ref, any other ``refs/`` namespace, a full object id, a name
  ``git check-ref-format --branch`` refuses -- cannot be established.  The two are compared only
  in that form, so ``main`` and ``refs/heads/main`` are one target.  An ``integration_branch``
  that cannot be normalised makes every target unestablished.
* **Three shapes only** are recognised positively: a **container**
  ``refs/heads/wt/bead/epic/<id>``, a **bead branch** ``refs/heads/wt/bead/issue/<id>`` and a
  **batch branch** ``refs/heads/wt/batch/<group>`` -- the landed branch grammars
  (``worktree_git``'s ``wt/bead/(epic|issue)/<id>``, ``work_group``'s ``wt/batch/<group>``),
  restricted to one path component for ``<id>`` / ``<group>`` (no ``bh`` branch has more, and a
  stricter recogniser can only send a target to ``finish``).  This container id grammar is
  deliberately stricter than the landed ``wt/bead/(?:epic|issue)/(?P<bead>.+)`` grammar.
* **Rows, first match wins** (routing ADR D4's table, plus the trust ADR's Amendment S1B rows
  1a/1b, which only a caller passing the keyword-only ``candidate`` can reach):

  1. no target, or a target or integration branch that cannot be established -> ``finish``;
  1a. ``candidate`` is a 40/64-hex object id, the phase is ``molecule`` and the target equals the
      integration branch -> ``finish-exact``;
  1c. ``candidate`` is a 40/64-hex object id, the phase is ``release`` and the target equals the
      integration branch -> ``release-exact`` (trust ADR Amendment RX, RX.1; checked before 1b);
  1b. ``candidate`` is anything but ``None`` in any other case -> ``finish``;
  2. the target equals the integration branch, any phase -> ``finish``;
  3. ``check`` / ``review`` / ``submit`` onto a bead branch or a batch branch -> ``submit``;
  4. ``merge`` onto a container -> ``merge``;
  5. ``molecule`` onto a container -> ``molecule``;
  6. ``union`` / ``postland`` onto a container -> ``union`` / ``postland``;
  7. everything else (an unknown phase, any other phase-and-target pair) -> ``finish``.

  A container is recognised positively, never inferred from "not the integration branch".

Pure: standard library only, no I/O.
"""

from __future__ import annotations

import re
from typing import Literal

__all__ = [
    "BATCH_BRANCH_PREFIX",
    "BEAD_BRANCH_PREFIX",
    "COLUMNS",
    "CONTAINER_PREFIX",
    "Column",
    "HEADS_PREFIX",
    "RELEASE_LABEL_PREFIX",
    "SUBMIT_PHASES",
    "is_batch_branch",
    "is_bead_branch",
    "is_container",
    "landing_boundary",
    "normalise_branch_ref",
    "release_label",
]

#: The trust ADR's acceptance-table columns, in the table's order.
Column = Literal[
    "submit", "merge", "molecule", "union", "postland", "finish", "finish-exact", "release-exact"
]
COLUMNS: tuple[Column, ...] = (
    "submit",
    "merge",
    "molecule",
    "union",
    "postland",
    "finish",
    "finish-exact",
    "release-exact",
)

HEADS_PREFIX = "refs/heads/"
#: An epic container branch: ``refs/heads/wt/bead/epic/<id>``.
CONTAINER_PREFIX = HEADS_PREFIX + "wt/bead/epic/"
#: A bead's own branch: ``refs/heads/wt/bead/issue/<id>``.
BEAD_BRANCH_PREFIX = HEADS_PREFIX + "wt/bead/issue/"
#: A work-group's shared branch: ``refs/heads/wt/batch/<group>``.
BATCH_BRANCH_PREFIX = HEADS_PREFIX + "wt/batch/"

#: The phases whose target is the bead's (or batch's) own branch (row 3).
SUBMIT_PHASES = frozenset({"check", "review", "submit"})
#: Row 4-6: a phase onto a container lands in the column of the same name.
_CONTAINER_PHASES: dict[str, Column] = {
    "merge": "merge",
    "molecule": "molecule",
    "union": "union",
    "postland": "postland",
}

#: The release label of a ``release-exact`` run's ``bead`` dispatch input (Amendment RX, Terms).
RELEASE_LABEL_PREFIX = "release-"

_OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
# git check-ref-format: no ASCII control character, space, ~ ^ : ? * [ or backslash anywhere.
_FORBIDDEN_CHARS = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


def _valid_branch_name(name: str) -> bool:
    """Whether ``git check-ref-format --branch`` accepts ``name`` (the part after refs/heads/).

    The rules of ``git-check-ref-format(1)`` for ``refs/heads/<name>``: no component starts
    with ``.`` or ends with ``.lock``; no ``..``, ``@{``, ``//``; no leading or trailing ``/``;
    no trailing ``.``; not ``@``; none of the forbidden characters; and, for ``--branch``, no
    leading ``-`` and not ``HEAD``.
    """
    if not name or name in ("@", "HEAD") or name.startswith("-"):
        return False
    if _FORBIDDEN_CHARS.search(name):
        return False
    if ".." in name or "@{" in name or name.endswith("."):
        return False
    if name.startswith("/") or name.endswith("/") or "//" in name:
        return False
    return not any(part.startswith(".") or part.endswith(".lock") for part in name.split("/"))


def normalise_branch_ref(value: str | None) -> str | None:
    """``value`` as a full branch ref ``refs/heads/<name>``, or ``None`` if it cannot be.

    A bare branch name gains ``refs/heads/``; a value under ``refs/heads/`` is kept.  ``None``,
    a non-string, any other ``refs/`` namespace (a tag, a remote-tracking ref), a full 40/64-hex
    object id and every name ``git check-ref-format --branch`` refuses cannot be established.
    """
    if not isinstance(value, str) or not value:
        return None
    if value.startswith(HEADS_PREFIX):
        name = value[len(HEADS_PREFIX) :]
    elif value.startswith("refs/"):
        return None
    else:
        name = value
    if _OBJECT_ID.fullmatch(name) or not _valid_branch_name(name):
        return None
    return HEADS_PREFIX + name


def _one_component_under(ref: str | None, prefix: str) -> bool:
    if ref is None or not ref.startswith(prefix):
        return False
    rest = ref[len(prefix) :]
    return bool(rest) and "/" not in rest


def is_container(ref: str | None) -> bool:
    """Whether the NORMALISED ``ref`` is an epic container ``refs/heads/wt/bead/epic/<id>``."""
    return _one_component_under(ref, CONTAINER_PREFIX)


def is_bead_branch(ref: str | None) -> bool:
    """Whether the NORMALISED ``ref`` is a bead branch ``refs/heads/wt/bead/issue/<id>``."""
    return _one_component_under(ref, BEAD_BRANCH_PREFIX)


def is_batch_branch(ref: str | None) -> bool:
    """Whether the NORMALISED ``ref`` is a batch branch ``refs/heads/wt/batch/<group>``."""
    return _one_component_under(ref, BATCH_BRANCH_PREFIX)


def release_label(commit: str) -> str:
    """``release-<the first 12 hex of commit>``: the ``request.bead`` of a ``release-exact`` run
    (Amendment RX, Terms), so a run for R and a run for B never share a dispatch group."""
    if not isinstance(commit, str) or _OBJECT_ID.fullmatch(commit) is None:
        raise ValueError(f"release_label needs a 40/64-hex object id: {commit!r}")
    return RELEASE_LABEL_PREFIX + commit[:12]


def landing_boundary(
    phase: str,
    target_ref: str | None,
    integration_branch: str,
    *,
    candidate: str | None = None,
) -> Column:
    """The acceptance column of a validation under ``phase`` whose tree is on ``target_ref``.

    ``target_ref`` is passed explicitly by the caller -- the bead's or batch's own branch for
    ``check`` / ``review`` / ``submit``, the base it lands on or validates on otherwise -- and is
    never derived from ``main_gate``.  ``integration_branch`` is the hive's (``main``, bare or
    full).  The allow-list rows of the module docstring; anything outside them is ``finish``.

    ``candidate`` is the commit id of a finish candidate (trust ADR Amendment S1B, 1b.1) or
    ``None`` (the default, and every existing caller): with ``None`` the answer is exactly the
    table above.  The function cannot see whether the caller really lands that commit; that is
    the executor's invariant.
    """
    integration = normalise_branch_ref(integration_branch)
    target = normalise_branch_ref(target_ref)
    if integration is None or target is None:  # row 1
        return "finish"
    if candidate is not None:  # rows 1a / 1c / 1b
        if (
            isinstance(candidate, str)
            and _OBJECT_ID.fullmatch(candidate) is not None
            and target == integration
        ):
            if phase == "molecule":  # row 1a
                return "finish-exact"
            if phase == "release":  # row 1c
                return "release-exact"
        return "finish"  # row 1b
    if target == integration:  # row 2
        return "finish"
    if not isinstance(phase, str):  # row 7: a non-string phase is unknown (even unhashable)
        return "finish"
    if phase in SUBMIT_PHASES and (is_bead_branch(target) or is_batch_branch(target)):
        return "submit"  # row 3
    column = _CONTAINER_PHASES.get(phase)
    if column is not None and is_container(target):  # rows 4-6
        return column
    return "finish"  # row 7
