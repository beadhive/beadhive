"""Named noise normalizers for the replay oracle (bh-7fq9mp, ADR Decision 9 rule 3).

A normalizer rewrites ONE kind of volatile text to a fixed placeholder before a stream is stored
or compared. Each has a stable NAME; the names and a FINGERPRINT of each pattern are recorded in
a case's ``cases.json`` entry (so both are covered by its digest), the names are re-applied on
replay, and they are printed on the verdict's first line as ``FLAGGED[normalizer:<name>]``.
rust-anything's own wildcard covered only the seconds of a timestamp, so a replay a minute later
broke (bh-y2pzwq); the timestamp normalizer here covers the whole date and time.

RULES. A normalizer is a pure, deterministic function of the text (no clock, no environment, no
randomness) and matches ONE narrowly anchored shape. None may widen to "replace everything".
Because a first-line name understates the loosening if the pattern behind it quietly widens
(rule 3 and 7), the entry also records ``fingerprint(normalizer)``, a sha256 over the name, the
VERSION, the pattern, its flags and the replacement; verification fails when it differs from the
registry's. Changing a pattern therefore means bumping its ``version`` and re-recording.
``REGISTRY`` is read-only and closed; ``resolve`` refuses an unknown name (a recorded name that no
longer exists must FAIL a replay, never be skipped).
"""

from __future__ import annotations

import hashlib
import inspect
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from harness.oracle_errors import UnknownNormalizer

__all__ = [
    "REGISTRY",
    "Normalizer",
    "RegexNormalizer",
    "UnknownNormalizer",
    "apply",
    "assert_not_blanket",
    "fingerprint",
    "fingerprints",
    "resolve",
]


class Normalizer(Protocol):
    name: str

    def __call__(self, text: str) -> str: ...


Guard = Callable[["re.Match[str]", str], bool]


@dataclass(frozen=True)
class RegexNormalizer:
    """``pattern`` -> ``replacement`` (a ``Match.expand`` template) on every non-overlapping
    match, except where the optional ``guard(match, text)`` says the context is not ours."""

    name: str
    pattern: re.Pattern[str]
    replacement: str
    version: int = 1
    guard: Guard | None = None
    context: str = ""  # patterns the guard relies on; part of the fingerprint

    def __call__(self, text: str) -> str:
        def sub(m: re.Match[str]) -> str:
            if self.guard is not None and not self.guard(m, text):
                return m.group(0)
            return m.expand(self.replacement)

        return self.pattern.sub(sub, text)


def fingerprint(normalizer: RegexNormalizer) -> str:
    """sha256 over everything that decides what a normalizer rewrites: name, version, pattern,
    flags, replacement, the guard's qualified name and SOURCE (or "none"), and ``context`` (the
    patterns the guard uses). Dropping or editing a guard therefore changes the fingerprint."""
    guard = normalizer.guard
    guard_id = "none" if guard is None else f"{guard.__qualname__}\n{inspect.getsource(guard)}"
    parts = (
        normalizer.name,
        str(normalizer.version),
        normalizer.pattern.pattern,
        str(int(normalizer.pattern.flags)),
        normalizer.replacement,
        guard_id,
        normalizer.context,
    )
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


# ISO-8601 date and time, any of ``T``/space separators, optional fraction and offset. The WHOLE
# value is replaced (date, hours, minutes, seconds, fraction, zone), unlike a seconds-only
# wildcard. Digit boundaries keep it off longer digit runs.
TIMESTAMP = RegexNormalizer(
    "timestamp",
    re.compile(
        r"(?<!\d)\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?(?!\d)"
    ),
    "<TIMESTAMP>",
)

# A lease: the remaining time on a line that says Lease ("Lease: expires in 4 mins"), or the value
# of a ``lease_expires_at`` key (never null/true/false, never a longer key such as
# ``my_lease_expires_at``). A bare "expires in 3 days" is not a lease.
LEASE = RegexNormalizer(
    "lease",
    re.compile(
        r"(?i:(\blease\b[^\n]{0,30}?\bexpires in )"
        r"\d+ ?(?:ms|s|secs?|seconds?|mins?|minutes?|h|hrs?|hours?|d|days?)\b)"
        r"|(?<!\w)(lease_expires_at[\"']?\s*[=:]\s*[\"']?)(?!(?:null|true|false|none)\b)"
        r"[^\s,\"'}]+",
        re.IGNORECASE,
    ),
    r"\1\2<LEASE>",
)

_DIGEST_KEY = re.compile(r"(?i)(?:sha-?1|sha-?256|sha-?512|md5|digest|checksum)\W{0,4}$")


def _not_a_digest(m: re.Match[str], text: str) -> bool:
    """A hex run that follows a digest/checksum key is a content digest, not a revision."""
    line_start = text.rfind("\n", 0, m.start()) + 1
    return _DIGEST_KEY.search(text[line_start : m.start()]) is None


def _revision_guard(m: re.Match[str], text: str) -> bool:
    return m.group(1) is not None or _not_a_digest(m, text)


# A revision, three shapes:
#   * a 40-hex git object name, standing alone (not after ``-``, ``:``, ``/`` or ``.``, so
#     ``sha256:<hex>`` and ids like ``x-<hex>`` are not touched);
#   * a 32-char Dolt commit hash (base32 0-9a-v), which must contain a letter g-v and a digit, so
#     md5, uuid hex (0-9a-f only) and 32-letter words never match;
#   * a 7-39 char abbreviated hash right after a ``commit``/``rev``/``revision``/``sha`` key, which
#     must contain both a digit and a hex letter (so a date, a number or a word never matches).
# A run after a digest/checksum/sha1/sha256/md5 key is left alone for the first two.
REVISION = RegexNormalizer(
    "revision-hash",
    re.compile(
        r"(?<![\w:./-])[0-9a-f]{40}(?![\w-])"
        r"|(?<![\w:./-])(?=[0-9a-v]*[g-v])(?=[0-9a-v]*\d)[0-9a-v]{32}(?![\w-])"
        r"|(?i:(\b(?:commit|rev|revision|sha)(?:[\"']?\s*[:=]\s*[\"']?|\s+))"
        r"(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,39}\b)"
    ),
    r"\1<REVISION>",
    guard=_revision_guard,
    context=_DIGEST_KEY.pattern,
)

# bd's own ``"revision": "<integer>"`` row in ``bd show --json``: a number derived from the Dolt
# commit of the store, which carries the commit time and the store's random project id, so two
# builds of the same seeds differ (bh-m53a0u). Only that JSON shape: a key line whose value is a
# quoted run of at least 10 digits (never a revision NAME, a hash, a date or a version number).
BD_REVISION = RegexNormalizer(
    "bd-revision",
    re.compile(r'(?m)^(\s*"revision":\s*")-?\d{10,}(")'),
    r"\1<REVISION>\2",
)

_PATH_PART = r"[A-Za-z0-9_.-]+"
# A bh worktree ROOT: ``.../worktrees/<provider>/<org>/<repo>/<bead-id>``. Only the root is
# replaced; the suffix inside the worktree is kept so two different files stay different. A
# ``worktrees`` directory that is not followed by that shape (docs/worktrees, myworktrees) is not
# touched.
WORKTREE_PATH = RegexNormalizer(
    "worktree-path",
    re.compile(
        r"(?<![\w.~$:/-])/(?:[^\s'\"`<>:,;()\[\]{}/]+/)*worktrees/"
        rf"{_PATH_PART}/{_PATH_PART}/{_PATH_PART}/"
        r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+(?:\.\d+)?(?![\w-])"
    ),
    "<WORKTREE>",
)

# A hive checkout under the oracle world's workspace, ``.../workspace/<provider>/<org>/<repo>``:
# the directory a routed ``bh --hive <hive> bd`` / ``bh -a bd`` names in its ``=== <prefix>  <dir>
# ===`` frame and its "no checkout" skip line (bh-huzz9g). The world's absolute root differs per
# case, so only the whole checkout path is replaced, and only when it ends there: a path that goes
# on into the checkout, or a ``workspace`` directory without the three segments, is not touched.
HIVE_PATH = RegexNormalizer(
    "hive-path",
    re.compile(
        r"(?<![\w.~$:/-])/(?:[^\s'\"`<>:,;()\[\]{}/]+/)*workspace/"
        rf"{_PATH_PART}/{_PATH_PART}/{_PATH_PART}(?![\w./-])"
    ),
    "<HIVE>",
)

REGISTRY: Mapping[str, RegexNormalizer] = MappingProxyType(
    {n.name: n for n in (TIMESTAMP, LEASE, REVISION, BD_REVISION, WORKTREE_PATH, HIVE_PATH)}
)


def resolve(names: Iterable[str]) -> tuple[Normalizer, ...]:
    """Registered normalizers for ``names``, in order. An unknown name raises (never skipped)."""
    out: list[Normalizer] = []
    for name in names:
        if not isinstance(name, str) or name not in REGISTRY:
            raise UnknownNormalizer(f"unknown normalizer {name!r}; known: {sorted(REGISTRY)}")
        out.append(REGISTRY[name])
    return tuple(out)


def fingerprints(names: Iterable[str]) -> dict[str, str]:
    """``{name: fingerprint}`` for registered ``names``; an unknown name raises."""
    names = list(names)
    resolve(names)
    return {name: fingerprint(REGISTRY[name]) for name in names}


def apply(normalizers: Sequence[Normalizer], text: str) -> str:
    for normalize in normalizers:
        text = normalize(text)
    return text


def assert_not_blanket(normalizer: Normalizer, samples: Iterable[str]) -> None:
    """Guard: a normalizer must leave ordinary text alone, so it cannot be a wildcard."""
    for sample in samples:
        if normalizer(sample) != sample:
            raise AssertionError(f"{normalizer.name} rewrote ordinary text {sample!r}")
