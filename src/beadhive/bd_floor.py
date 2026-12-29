"""Minimum ``bd`` release for the CLI claim route (bh-rwjxt, gas-city-runtime-seam ADR Decision 5;
raised to 1.3.4 by the release-channels ADR, OD5).

``bd update --claim`` is the lifecycle's claim write. From bd 1.3.0 it is an atomic,
actor-idempotent compare-and-set on the row (``ClaimIssueInTx`` in beads'
``internal/storage/issueops/claim.go``: the ``UPDATE`` is conditional on the pre-image
``row_lock``, so exactly one of two racing claimers sees a row affected and the other is refused
with a non-zero exit). Beadhive relies on that: a non-zero ``--claim`` exit is a clean "lost the
race", and a second driver (Gas City) may claim the same store concurrently.

An older bd cannot be trusted with that guarantee, so the CLI claim route refuses it by name
rather than silently racing.

Verified 2026-11-24 against the beads source: the CAS (``row_lock = ?`` predicate, commit
ad2346e82, 2026-08-09) predates the ``[1.3.0] - 2026-09-15`` changelog entry (release prep
b3ef65c85, 2026-08-30), so 1.3.0 is the floor. No 1.3.x tag is present in the source checkout, so
the 1.3.4 changelog could not be consulted; the unreleased Dolt-commit-after-SQL-commit fix
(#5740) hardens durability of a won claim, not exclusivity, and is not part of the floor.

The floor is 1.3.4, not 1.3.0 (release-channels ADR, docs/design/release-channels-adr.md, OD5,
accepted 2026-12-17): 1.3.4 is the release qualified with the pinned Dolt 2.7.7 (DOLT.md), the
production pin, and the `stable` channel's minimum, and it is the same on every channel and on
unstamped builds. bd 1.3.0 to 1.3.3 are refused by name.
Since bh-evydg6 the STORE can require more than that floor. bd 1.4.0 migrates the store schema
from v66 to v74 (one way), and a 1.3.x bd cannot open a migrated store. Both toolchains ship the
same ``bh``: ``stable`` carries bd 1.3.4 and ``latest`` carries bd 1.4.0, so a version floor of
1.4.0 would break every stable-shaped build on a v66 store. The refusal therefore follows the
store, not the version: a tagged 1.3.x bd is refused BY NAME when the hive's store is at schema
v74 or later (:data:`MIGRATED_STORE_SCHEMA`), before bd fails with its own schema-skew error. On
a v66 store a 1.3.x bd keeps working, and a store whose schema cannot be read is not judged.

The other direction (bh-63drij): a bd 1.4.x on a store still at v66 refuses to read or write it
until the store is upgraded, which bh never does.
:func:`~beadhive.bd_version.store_fit` is the one judgement of "this bd against this store", used
by the claim refusal here and by :func:`beadhive.dolt_health.store_upgrade_advice` (``bh setup
check``, ``bh hive ready`` and a failed claim).

A version that is not a plain tagged release (a dev, HEAD or rc build, or no bd on PATH) is
allowed: it cannot be judged against a tag, and a missing bd fails the claim itself with its own
error. The parse rule is shared with ``setup.py`` via :mod:`beadhive.bd_version`, so
``bd version 1.1.0 (dev)`` is a dev build (allowed), not a 1.1.0 release (refused).
"""

from __future__ import annotations

from .bd_version import (
    MIGRATED_STORE_SCHEMA,  # noqa: F401  (also part of this module's surface)
    MIN_ATOMIC_CLAIM_BD,
    MIN_BD_FOR_MIGRATED_STORE,
    RELEASED_BD_ADVICE,
    StoreFit,
    store_fit,
    tagged_release,
)


class BdTooOldError(RuntimeError):
    """The installed bd predates the atomic ``--claim`` this tool relies on."""


def _store_schema(hive_dir) -> int | None:
    """The hive store's schema version, or ``None`` when it cannot be read (never a guess)."""
    from pathlib import Path

    from . import dolt_health, store_locator

    try:
        hive = Path(hive_dir)
        return dolt_health.probe_raw_schema_version(
            hive, dolt_mode=store_locator.dolt_mode(hive)
        ).version
    except Exception:  # an unprobeable store is "cannot judge", the module's rule
        return None


def require_atomic_claim(
    version_line: str | None = None, hive_dir=None, *, store_schema=_store_schema
) -> None:
    """Raise :class:`BdTooOldError` when the local bd cannot do this claim.

    Two refusals, both by name and both only for a TAGGED release: a bd below the atomic-claim
    floor, and a bd below :data:`MIN_BD_FOR_MIGRATED_STORE` on a store already at
    :data:`MIGRATED_STORE_SCHEMA` (only probed, via ``store_schema(hive_dir)``, for a tagged bd
    below 1.4.0 and only when ``hive_dir`` is given).

    ``version_line`` is ``bd --version``'s output; omitted, the process-memoized local probe is
    used.

    Cost: the store probe is one ``bd sql`` schema read (15 s timeout, ``dolt_health``), made by
    each claim under a tagged 1.3.x bd and by nothing else; a 1.4+ or untagged bd, or a call with
    no ``hive_dir``, never runs it. It is not cached: a claim is its own process, and a cached
    schema would go stale across a ``bd migrate schema`` in the same process."""
    if version_line is None:
        from . import dolt_health

        version_line = dolt_health._local_bd_version_string()
    found = tagged_release(version_line)
    if found is None:
        return
    shown = ".".join(str(n) for n in found)
    if found < MIN_ATOMIC_CLAIM_BD:
        floor = ".".join(str(n) for n in MIN_ATOMIC_CLAIM_BD)
        raise BdTooOldError(
            f"bd {shown} is too old to claim beads safely: bh supports bd {floor} or newer "
            f"(`bd update --claim` is an atomic compare-and-set from bd 1.3.0, and {floor} is the "
            f"release qualified with the pinned Dolt). Upgrade to {RELEASED_BD_ADVICE}."
        )
    if found >= MIN_BD_FOR_MIGRATED_STORE or hive_dir is None:
        return
    schema = store_schema(hive_dir)
    if store_fit(found, schema) is StoreFit.BD_TOO_OLD:
        needed = ".".join(str(n) for n in MIN_BD_FOR_MIGRATED_STORE)
        raise BdTooOldError(
            f"bd {shown} cannot open this hive's store: it is at schema v{schema} (migrated by "
            f"bd {needed}) and a 1.3.x bd only knows up to v66. The minimum bd for this store "
            f"is {needed}. Upgrade to bd {needed} or newer."
        )
