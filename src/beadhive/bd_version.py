"""The one rule for reading a ``bd version`` line (bh-1drz, bh-5traf), and the one phrase for
which ``bd`` to install (bh-zl3br).

Shared by :mod:`beadhive.setup` (the dolt-fix advisory) and :mod:`beadhive.bd_floor` (the claim
floor) so the two cannot grow separate regexes that drift. A leaf module: stdlib only.

THE SUFFIX IS PART OF THE VERSION. Matching only the numeric core and discarding what follows
made the nixpkgs HEAD build, which reports ``bd version 1.1.0 (dev)``, look like a tagged 1.1.0.
The Homebrew HEAD build prints ``HEAD-af076b6``, which has no leading digits and so never matched.
A parenthetical commit hash (``1.3.0 (abc123)``) is still a tagged release; only a between-tags
marker disqualifies.
"""

from __future__ import annotations

import re
from enum import Enum

#: The lowest bd release bh claims with: the atomic ``--claim`` compare-and-set exists from
#: 1.3.0, and the supported floor is 1.3.4 (release-channels ADR, OD5). Defined here so that
#: ``beadhive.setup`` can read it without importing ``bd_floor`` (an import cycle);
#: ``bd_floor.MIN_ATOMIC_CLAIM_BD`` is the same object.
MIN_ATOMIC_CLAIM_BD = (1, 3, 4)

#: The store schema bd 1.4.0 migrates to (v66 -> v74, one way): a store at or past it can only
#: be opened by a bd that knows it.
MIGRATED_STORE_SCHEMA = 74

#: The first bd release that opens a store at :data:`MIGRATED_STORE_SCHEMA`.
MIN_BD_FOR_MIGRATED_STORE = (1, 4, 0)


class StoreFit(Enum):
    """A tagged bd release against a store's schema."""

    OK = "ok"
    BD_TOO_OLD = "bd-too-old"  # a 1.3.x bd on an upgraded store
    STORE_NOT_UPGRADED = "store-not-upgraded"  # a 1.4+ bd on a store still to be upgraded
    UNKNOWN = "unknown"  # the version or the store could not be read: never guessed


def store_fit(bd: tuple[int, int, int] | None, schema: int | None) -> StoreFit:
    """Judge ``bd`` (:func:`tagged_release`) against a store at ``schema``."""
    if bd is None or schema is None:
        return StoreFit.UNKNOWN
    newer_bd = bd >= MIN_BD_FOR_MIGRATED_STORE
    if newer_bd == (schema >= MIGRATED_STORE_SCHEMA):
        return StoreFit.OK
    return StoreFit.STORE_NOT_UPGRADED if newer_bd else StoreFit.BD_TOO_OLD


#: The one phrase for "which bd should I install", used by every message that asks for one
#: (bh-zl3br). A released 1.3.x, 1.3.4 or newer, is what the stable toolchain pins and what the
#: claim floor's own minor line covers (``bd_floor.MIN_ATOMIC_CLAIM_BD``); a store already
#: migrated to schema v74 needs bd 1.4.0 or newer, which a 1.3.x bd cannot open
#: (``bd_floor.MIGRATED_STORE_SCHEMA``, ``MIN_BD_FOR_MIGRATED_STORE``; a test holds the phrase to
#: those constants). It is channel-neutral: the store, not the channel, decides which applies.
#: Never point a user at a build from HEAD, whose Dolt requirement and schema are whatever
#: upstream's main branch holds that day.
RELEASED_BD_ADVICE = (
    "a released bd 1.3.x, 1.3.4 or newer; a store migrated to schema v74 needs bd 1.4.0 or newer"
)

# Markers meaning "a build BETWEEN tags", matched as whole words so a commit hash that happens to
# contain the letters (`1.1.0 (abc123rc)`) is not read as a release candidate — a false match here
# SILENCES a real warning, which is the costlier direction to be wrong in.
_NOT_A_TAGGED_RELEASE = re.compile(r"\b(dev|head|dirty|snapshot|pre|rc\d*|alpha|beta)\b", re.I)

_VERSION = re.compile(r"\bbd version (\d+)\.(\d+)\.(\d+)(\S*)")


def tagged_release(version_line: str | None) -> tuple[int, int, int] | None:
    """The ``(major, minor, patch)`` of a TAGGED bd release, or ``None`` when the line is not a
    plain tag: a dev/HEAD/rc build, a suffix welded to the number (``1.1.0-rc.1``,
    ``1.1.0.dev0``, ``1.1.0+build``), or unparseable.

    ``None`` means "cannot judge", never "bad"; each caller decides what that allows."""
    if not version_line:
        return None
    match = _VERSION.search(version_line)
    if not match:
        return None
    if match.group(4):
        return None
    if _NOT_A_TAGGED_RELEASE.search(version_line[match.end() :]):
        return None
    major, minor, patch = (int(g) for g in match.groups()[:3])
    return (major, minor, patch)
