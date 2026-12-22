"""Pure decision/parsing fragments of the integration-boundary merge tiers (bh-qdezo.8).

Moved verbatim (byte-identical behavior) from ``worktree_merge.py``. The actual merge
mechanics — the `--no-ff` merge itself, the rebase attempt, the transient
`.git/info/attributes` file, and every hard-reset recovery step — are real git-plumbing
EXECUTION and stay in the shell (``worktree_merge.py`` / ``worktree.py``), per this bead's
design constraint: merge serialization and `--no-ff` behavior are not moved. What lives here
is the surrounding pure logic those mechanics consult: parsing a probe merge's conflicted-path
output, deciding whether every such path is union-eligible, composing the union merge driver's
attribute lines, and recognising a rebase that dropped every reviewed commit as already applied.

The container refresh's regenerate tier (generated-artifacts ADR, Amendment 1; bh-eceyr0) keeps
the same split: the shell runs git and the configured commands, and this module holds the pure
eligibility, rule, environment and trailer/audit logic it consults.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

__all__ = [
    "ALL_STAGES",
    "REGENERATED_TRAILER",
    "RETIRED_TRAILER",
    "SCRUBBED_ENV",
    "SET_ENV",
    "UPSTREAM_DELETED",
    "RefreshTrailers",
    "RegenerateSpec",
    "UnmergedClassification",
    "all_union_eligible",
    "audit_refresh_tree",
    "classify_unmerged",
    "entries_matching",
    "has_conflict_markers",
    "is_zero_delta_rebase",
    "parse_conflict_paths",
    "parse_refresh_trailers",
    "parse_unmerged_stages",
    "paths_outside_globs",
    "refresh_message",
    "regenerate_environment",
    "substitute_resolver_argv",
    "union_attributes_text",
]


def parse_conflict_paths(diff_output: str) -> list[str]:
    """Conflicted paths from a `git diff --name-only --diff-filter=U` probe's stdout.

    One path per non-blank line; moved verbatim from the inline list comprehension in
    ``merge_conflict_paths``.
    """
    return [p for p in (diff_output or "").splitlines() if p.strip()]


def all_union_eligible(paths: Sequence[str], union_globs: Sequence[str]) -> bool:
    """True iff EVERY path matches at least one glob in `union_globs` (fnmatch). An empty
    `paths` is not eligible — there is nothing for the union driver to resolve.

    Moved verbatim from ``worktree_merge._all_union_eligible``.
    """
    if not paths:
        return False
    return all(any(fnmatch.fnmatch(p, g) for g in union_globs) for p in paths)


def union_attributes_text(union_globs: Sequence[str]) -> str:
    """The transient `.git/info/attributes` content activating git's `union` merge driver for
    every glob in `union_globs` — one `<glob> merge=union` line per entry, trailing newline.

    Moved verbatim from the inline construction in ``merge_with_union``.
    """
    return "\n".join(f"{g} merge=union" for g in union_globs) + "\n"


def is_zero_delta_rebase(commit_shas: Sequence[object]) -> bool:
    """True iff a rebase reported success but replayed away every reviewed commit as already
    applied on the newer base — the case ``try_merge_rebase`` must treat as a recoverable
    bounce rather than a bubble-less close, since there is no distinct history left to
    attribute. Moved verbatim from the inline ``not worktree.commit_shas(...)`` check.
    """
    return not commit_shas


# ---- regenerate tier (generated-artifacts ADR, Amendment 1, A1.3-A1.5 and A1.11) -------------
#
# The container refresh's opt-in regenerate tier runs real commands in the shell
# (``beadhive.worktree``); what lives here is the pure logic around them: which unmerged paths
# are eligible, the A1.5 rule predicates, the command environment, and the bubble's trailer
# block together with the tree audit that reads it back.

#: The full set of index stages: base ``:1:``, ours ``:2:`` (the container) and theirs ``:3:``.
ALL_STAGES = frozenset({1, 2, 3})
#: Modify/delete with upstream deleting: base and ours present, theirs absent (A1.8).
UPSTREAM_DELETED = frozenset({1, 2})
#: The trailer keys a content-carrying refresh bubble records (A1.11).
REGENERATED_TRAILER = "Bh-Regenerated"
RETIRED_TRAILER = "Bh-Retired"
#: Names the tier strips from bh's environment before running a command (A1.6).
SCRUBBED_ENV = (
    "PYTHONPATH",
    "PYTHONHOME",
    "VIRTUAL_ENV",
    "UV_PROJECT_ENVIRONMENT",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
)
#: Names the tier sets for every command (A1.6); the first two match every validation child.
SET_ENV = {"NO_COLOR": "1", "OTEL_SDK_DISABLED": "true", "UV_FROZEN": "1"}
_ENTRY_NAME = re.compile(r"[a-z0-9-]+")


class RegenerateSpec(Protocol):
    """The fields of one configured entry the pure logic reads (``RegenerateEntry``)."""

    name: str
    kind: str
    paths: Sequence[str]


@dataclass(frozen=True)
class UnmergedClassification:
    """Every unmerged path of one refresh, sorted into exactly one bucket (A1.4, first step)."""

    retired: tuple[str, ...] = ()
    #: ``(path, entry name)`` for each path exactly one entry may resolve.
    eligible: tuple[tuple[str, str], ...] = ()
    #: ``(path, reason)`` for each path that sends the refresh back to today's abort.
    ineligible: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class RefreshTrailers:
    """The ``Bh-Regenerated`` / ``Bh-Retired`` trailers parsed back from a refresh bubble."""

    #: ``(entry name, path)`` pairs.
    regenerated: tuple[tuple[str, str], ...] = ()
    retired: tuple[str, ...] = ()
    #: Trailer lines with one of the two keys whose value does not parse.
    malformed: tuple[str, ...] = ()

    @property
    def named(self) -> frozenset[str]:
        """Every path a trailer names."""
        return frozenset({path for _entry, path in self.regenerated} | set(self.retired))


def parse_unmerged_stages(ls_files_output: str) -> dict[str, frozenset[int]]:
    """``{path: stages}`` from a ``git ls-files -u -z`` listing.

    Each NUL-terminated record is ``<mode> <object> <stage>\\t<path>``. A record that does not
    parse is skipped; a path then simply lacks that stage, which only makes it less eligible.
    """
    stages: dict[str, set[int]] = {}
    for record in (ls_files_output or "").split("\0"):
        meta, sep, path = record.partition("\t")
        fields = meta.split()
        if not sep or not path or len(fields) != 3 or fields[2] not in {"1", "2", "3"}:
            continue
        stages.setdefault(path, set()).add(int(fields[2]))
    return {path: frozenset(found) for path, found in stages.items()}


def entries_matching(path: str, entries: Sequence[RegenerateSpec]) -> list[RegenerateSpec]:
    """The configured entries whose globs (fnmatch) cover `path`, in configured order."""
    return [entry for entry in entries if any(fnmatch.fnmatch(path, g) for g in entry.paths)]


def classify_unmerged(
    stages: Mapping[str, frozenset[int]],
    entries: Sequence[RegenerateSpec],
    retired: Collection[str],
) -> UnmergedClassification:
    """Sort every unmerged path into retired, entry-eligible or ineligible (A1.3, A1.4, A1.8).

    * A path in `retired` is retired only in the modify/delete shape with upstream deleting
      (stages ``:1:`` and ``:2:``, no ``:3:``). In any other shape the retired-path rule does not
      apply and the path is classified like every other one.
    * Every other path must match exactly one entry and carry all three stages. No match is a
      hand-written path; two matches, or a missing stage (add/add, modify/delete, most rename
      shapes), are ineligible for either kind.
    """
    retired_paths: list[str] = []
    eligible: list[tuple[str, str]] = []
    ineligible: list[tuple[str, str]] = []
    for path in sorted(stages):
        found = stages[path]
        if path in retired and found == UPSTREAM_DELETED:
            retired_paths.append(path)
            continue
        note = "a retired path, not an upstream delete, and " if path in retired else ""
        matches = entries_matching(path, entries)
        if not matches:
            ineligible.append((path, f"{note}no regenerate entry covers it (hand-written)"))
        elif len(matches) > 1:
            names = ", ".join(entry.name for entry in matches)
            ineligible.append((path, f"{note}more than one regenerate entry covers it ({names})"))
        elif found != ALL_STAGES:
            ineligible.append(
                (
                    path,
                    f"{note}it lacks an index stage (has {sorted(found)}; add/add, rename or "
                    "delete)",
                )
            )
        else:
            eligible.append((path, matches[0].name))
    return UnmergedClassification(tuple(retired_paths), tuple(eligible), tuple(ineligible))


def has_conflict_markers(data: bytes) -> bool:
    """True iff `data` holds a git conflict-marker line (A1.5 rule 1).

    A marker is seven ``<`` or seven ``>`` followed by a space, or a lone ``=======`` inside a
    block a ``<<<<<<< `` line opened.
    """
    in_block = False
    for raw in data.split(b"\n"):
        line = raw.rstrip(b"\r")
        if line.startswith(b"<<<<<<< ") or line.startswith(b">>>>>>> "):
            return True
        if line == b"=======" and in_block:
            return True
        if line.startswith(b"<<<<<<<"):
            in_block = True
    return False


def paths_outside_globs(
    changed: Iterable[str], conflicted: Collection[str], globs: Sequence[str]
) -> list[str]:
    """The changed paths A1.5 rule 2 refuses: neither conflicted nor inside any of `globs`
    (the globs of the entries that ran). Sorted, de-duplicated."""
    return sorted(
        {
            path
            for path in changed
            if path not in conflicted and not any(fnmatch.fnmatch(path, g) for g in globs)
        }
    )


def regenerate_environment(
    base: Mapping[str, str], seat: str, pythonpath: Sequence[str], *, pathsep: str = os.pathsep
) -> dict[str, str]:
    """The environment of one tier command (A1.6): `base` (bh's own) minus :data:`SCRUBBED_ENV`,
    plus :data:`SET_ENV`, then ``PYTHONPATH`` set to the entry's `pythonpath` resolved under the
    seat (left unset when the entry names none)."""
    env = {key: value for key, value in base.items() if key not in SCRUBBED_ENV}
    env.update(SET_ENV)
    if pythonpath:
        root = seat.rstrip("/")
        env["PYTHONPATH"] = pathsep.join(f"{root}/{part.strip('/')}" for part in pythonpath)
    return env


def substitute_resolver_argv(
    argv: Sequence[str], *, base: str, ours: str, theirs: str, path: str
) -> list[str]:
    """A resolver's `run` with ``{base}``, ``{ours}``, ``{theirs}`` and ``{path}`` replaced in
    every argument (A1.3). A generator's argv is never substituted."""
    values = {"{base}": base, "{ours}": ours, "{theirs}": theirs, "{path}": path}
    out = []
    for arg in argv:
        for placeholder, value in values.items():
            arg = arg.replace(placeholder, value)
        out.append(arg)
    return out


def refresh_message(
    subject: str, regenerated: Iterable[tuple[str, str]], retired: Iterable[str]
) -> str:
    """The refresh bubble's message: `subject`, then (only when the tier changed content) one
    sorted ``Bh-Regenerated: <entry> <path>`` line per written path and one sorted
    ``Bh-Retired: <path>`` line per retired deletion (A1.11)."""
    lines = sorted(f"{REGENERATED_TRAILER}: {entry} {path}" for entry, path in set(regenerated))
    lines += sorted(f"{RETIRED_TRAILER}: {path}" for path in set(retired))
    return subject + ("\n\n" + "\n".join(lines) if lines else "") + "\n"


def parse_refresh_trailers(trailers: str) -> RefreshTrailers:
    """The tier's trailers from git's parsed trailer block (``%(trailers:only,unfold)``).

    Keys are matched exactly; other trailers are ignored. A tier key whose value does not parse
    (``Bh-Regenerated`` needs ``<entry> <path>`` with a ``[a-z0-9-]+`` entry; ``Bh-Retired`` a
    path) is reported as malformed, never dropped silently.
    """
    regenerated: list[tuple[str, str]] = []
    retired: list[str] = []
    malformed: list[str] = []
    for line in (trailers or "").splitlines():
        key, sep, value = line.partition(":")
        if not sep or key not in (REGENERATED_TRAILER, RETIRED_TRAILER):
            continue
        value = value.strip()
        if key == RETIRED_TRAILER:
            if value:
                retired.append(value)
            else:
                malformed.append(line)
            continue
        entry, _space, path = value.partition(" ")
        if _ENTRY_NAME.fullmatch(entry) and path.strip():
            regenerated.append((entry, path.strip()))
        else:
            malformed.append(line)
    return RefreshTrailers(tuple(regenerated), tuple(retired), tuple(malformed))


def audit_refresh_tree(
    short: str,
    trailers: RefreshTrailers,
    *,
    differing: Collection[str],
    conflicted: Collection[str],
    entry_globs: Mapping[str, Sequence[str]],
    retired_paths: Collection[str],
    present: Collection[str],
) -> list[str]:
    """The A1.11 trailer and tree checks for one refresh bubble; every error refuses.

    `differing` are the paths where the bubble's tree differs (blob or mode) from
    ``git merge-tree --write-tree <parent1> <parent2>``, `conflicted` the paths that re-merge
    reports as conflicted, `entry_globs` the hive's current ``{entry name: globs}`` and
    `present` the retired-trailer paths still in the bubble's tree.
    """
    head = f"unsafe container refresh {short}"
    errors = [f"{head} has a malformed trailer {line!r}" for line in trailers.malformed]
    for entry, path in trailers.regenerated:
        globs = entry_globs.get(entry)
        if globs is None:
            errors.append(
                f"{head} names regenerate entry {entry!r}, which the hive config does not have"
            )
        elif not any(fnmatch.fnmatch(path, g) for g in globs):
            errors.append(f"{head} regenerated {path}, which is outside entry {entry!r}'s globs")
    for path in trailers.retired:
        if path not in retired_paths:
            errors.append(f"{head} retires {path}, which is not a retired generated path")
        elif path in present:
            errors.append(f"{head} retires {path}, but its tree still holds it")
    named = trailers.named
    for path in sorted(set(differing) - named):
        errors.append(
            f"{head} differs from the clean re-merge at {path}, which no trailer names "
            "(a hand edit or hand resolution)"
        )
    for path in sorted(set(conflicted) - named - set(differing)):
        errors.append(
            f"{head} keeps the clean re-merge's conflict at {path}, which no trailer names"
        )
    return errors
