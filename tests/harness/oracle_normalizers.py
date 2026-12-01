"""Named noise normalizers for the replay oracle (bh-7fq9mp, ADR Decision 9 rule 3).

A normalizer rewrites ONE kind of volatile text to a fixed placeholder before a stream is stored
or compared. Each has a stable NAME; the names are recorded in a case's ``cases.json`` entry (and
so are covered by its digest), re-applied on replay, and printed on the verdict's first line as
``FLAGGED[normalizer:<name>]``. rust-anything's own wildcard covered only the seconds of a
timestamp, so a replay a minute later broke (bh-y2pzwq); the timestamp normalizer here covers the
whole date and time.

RULES. A normalizer is a pure, deterministic function of the text (no clock, no environment, no
randomness) and matches ONE narrowly anchored shape. None may widen to "replace everything":
``REGISTRY`` is closed, ``resolve`` refuses an unknown name (a recorded name that no longer exists
must FAIL a replay, never be skipped), and ``assert_not_blanket`` is the guard the tests use.
Registering a new one is a code change with its own review, not a per-case option.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol


class UnknownNormalizer(Exception):
    """A normalizer name that is not in ``REGISTRY``."""


class Normalizer(Protocol):
    name: str

    def __call__(self, text: str) -> str: ...


@dataclass(frozen=True)
class RegexNormalizer:
    """``pattern`` -> ``replacement``, applied to every non-overlapping match."""

    name: str
    pattern: re.Pattern[str]
    replacement: str

    def __call__(self, text: str) -> str:
        return self.pattern.sub(self.replacement, text)


# ISO-8601 date and time, any of ``T``/space separators, optional fraction and offset. The
# WHOLE value is replaced (date, hours, minutes, seconds, fraction, zone), unlike a seconds-only
# wildcard.
TIMESTAMP = RegexNormalizer(
    "timestamp",
    re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"),
    "<TIMESTAMP>",
)

# A lease: its remaining time ("expires in 4 mins") or an expiry/until key with a value.
LEASE = RegexNormalizer(
    "lease",
    re.compile(
        r"(?i)\bexpires in \d+ ?(?:ms|s|secs?|seconds?|mins?|minutes?|h|hrs?|hours?|d|days?)\b"
        r"|(lease_expires_at[\"']?\s*[=:]\s*[\"']?)[^\s,\"'}]+"
    ),
    r"\1<LEASE>",
)

# A revision: a full 40/64-hex git object name, a 32-char Dolt commit hash (base32 0-9a-v with
# a digit in it), or an abbreviated hash named by a ``commit``/``rev``/``revision``/``sha`` key.
REVISION = RegexNormalizer(
    "revision-hash",
    re.compile(
        r"(?<![0-9a-zA-Z])(?:[0-9a-f]{40}|[0-9a-f]{64})(?![0-9a-zA-Z])"
        r"|(?<![0-9a-zA-Z])(?=[0-9a-v]*\d)[0-9a-v]{32}(?![0-9a-zA-Z])"
        r"|(?i:(?=[0-9a-f]*\d)(?:(?<=\bcommit )|(?<=\brev )|(?<=\brevision )|(?<=\bsha )"
        r"|(?<=\bcommit=)|(?<=\brev=)|(?<=\bsha=)|(?<=\brevision=)))[0-9a-f]{7,39}\b"
    ),
    "<REVISION>",
)

# A bh worktree path: any absolute path with a ``/worktrees/`` component, through the end of the
# path token. Other paths are NOT touched.
WORKTREE_PATH = RegexNormalizer(
    "worktree-path",
    re.compile(r"(?<![\w.~-])/(?:[^\s'\"`<>:,;()\[\]{}]*/)?worktrees/[^\s'\"`<>:,;()\[\]{}]*"),
    "<WORKTREE>",
)

REGISTRY: dict[str, RegexNormalizer] = {
    n.name: n for n in (TIMESTAMP, LEASE, REVISION, WORKTREE_PATH)
}


def resolve(names: Iterable[str]) -> tuple[Normalizer, ...]:
    """Registered normalizers for ``names``, in order. An unknown name raises (never skipped)."""
    out: list[Normalizer] = []
    for name in names:
        if not isinstance(name, str) or name not in REGISTRY:
            raise UnknownNormalizer(f"unknown normalizer {name!r}; known: {sorted(REGISTRY)}")
        out.append(REGISTRY[name])
    return tuple(out)


def apply(normalizers: Sequence[Normalizer], text: str) -> str:
    for normalize in normalizers:
        text = normalize(text)
    return text


def assert_not_blanket(normalizer: Normalizer, samples: Iterable[str]) -> None:
    """Guard: a normalizer must leave ordinary text alone, so it cannot be a wildcard."""
    for sample in samples:
        if normalizer(sample) != sample:
            raise AssertionError(f"{normalizer.name} rewrote ordinary text {sample!r}")
