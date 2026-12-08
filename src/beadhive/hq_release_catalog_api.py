"""The signed release catalog on a ``route: api`` host (bh-lejfy, design decision D3).

The same store surface as :class:`beadhive.hq_release_catalog.ReleaseCatalogStore` (``rows``,
``add``, ``revoke``), over the HQ port instead of the ``hq.sql.release_catalog`` binding, so the
import and verify verbs run unchanged: ``rows`` is ``GET /release-catalog/{catalog}`` and ``add``
is ``POST /release-catalog/{catalog}/import/{plan,apply}``, signed client-side with the operator
key under the catalog domain. Nothing here opens SQL. Revoke has an hq-service route
(``.../revoke/{plan,apply}``) that is not routed until a later release.

The per-artifact rows (:mod:`beadhive.hq_release_artifact`) are catalog namespaces, so they ride
the same two routes: ``rows(catalog=...)`` and ``add_many`` (one signed import per row).
"""

from __future__ import annotations

import logging
import time

from .hq_api_operator import signer
from .hq_port import HqError
from .hq_release_catalog import (
    CATALOG,
    CatalogEntry,
    CatalogError,
    CatalogRow,
    _one_version,
    plan_append,
)

DEADLINE_S = 15.0
#: hq-service's bound on a stored bundle (``store/catalog.go`` ``maxBundle``). An artifact row's
#: build-provenance bundle above it is imported without its bundle (the bundle is optional on
#: that route), logged, and reported as ``"inserted-without-bundle"``; the manifest row's is
#: always sent, so an oversized one is refused as before. Real bundles are about 13 KB.
SERVICE_MAX_BUNDLE = 16 * 1024
_log = logging.getLogger(__name__)


def _row(item: dict) -> CatalogRow:
    try:
        return CatalogRow(
            str(item["catalog"]),
            str(item["version"]),
            str(item["measured_digest"]),
            str(item["status"]),
            str(item["algorithm"]),
            str(item["wheel_sha256"]),
            str(item["commit"]),
            str(item.get("bundle") or "").encode(),
            str(item.get("reason") or ""),
            float(item["recorded_at"]),
        )
    except (KeyError, TypeError, ValueError):
        raise CatalogError("hq-service catalog row is malformed") from None


class ApiReleaseCatalogStore:
    def __init__(self, port, *, operator_key=None, deadline_s: float = DEADLINE_S):
        self._port, self._key, self._deadline_s = port, operator_key, deadline_s

    def _deadline(self) -> float:
        return time.monotonic() + self._deadline_s

    def rows(self, version: str | None = None, *, catalog: str = CATALOG) -> list[CatalogRow]:
        try:
            items = self._port.read_release_catalog(catalog, deadline=self._deadline())
        except HqError as exc:
            raise CatalogError(f"release catalog read unavailable: {exc}") from None
        rows = [_row(item) for item in items]
        if any(r.catalog != catalog for r in rows):
            raise CatalogError("hq-service catalog listing is not the requested catalog")
        return [r for r in rows if version is None or r.version == version]

    def add(self, entry: CatalogEntry, *, plan=plan_append) -> str:
        """Append ``entry`` unless it is already active: ``"inserted"`` or ``"unchanged"``."""
        if plan(self.rows(entry.version, catalog=entry.catalog), entry) == "noop":
            return "unchanged"
        try:
            bundle = entry.bundle.decode()
        except UnicodeDecodeError:
            raise CatalogError(
                "the release bundle is not text; hq-service stores it as text"
            ) from None
        dropped = entry.catalog != CATALOG and len(entry.bundle) > SERVICE_MAX_BUNDLE
        if dropped:
            _log.warning(
                "release catalog %s %s: provenance bundle (%d bytes) is above hq-service's "
                "%d-byte limit; importing the row without it",
                entry.catalog,
                entry.version,
                len(entry.bundle),
                SERVICE_MAX_BUNDLE,
            )
            bundle = ""
        request = {
            "version": entry.version,
            "measured_digest": entry.measured_digest,
            "wheel_sha256": entry.wheel_sha256,
            "commit": entry.commit,
            "bundle": bundle,
        }
        try:
            self._port.import_release_catalog(
                entry.catalog,
                request,
                signer=signer(self._key, catalog=True),
                deadline=self._deadline(),
            )
        except HqError as exc:
            raise CatalogError(f"release catalog import refused: {exc}") from None
        return "inserted-without-bundle" if dropped else "inserted"

    def add_many(self, entries: list[CatalogEntry], *, plan=plan_append) -> list[str]:
        """Each entry as its own signed import, in order. Not atomic like the SQL route's one
        commit: a refusal part-way leaves the earlier rows, and a re-run (or the auto-import's
        backfill) fills in the rest, idempotently."""
        _one_version(entries)
        for entry in entries:
            # Only for its refusal: plan() raises on a conflict, so every conflict is found before
            # the first import; add() plans again against the rows it reads itself.
            plan(self.rows(entry.version, catalog=entry.catalog), entry)
        return [self.add(entry, plan=plan) for entry in entries]

    def revoke(self, version: str, reason: str) -> list[str]:
        raise CatalogError(
            "revoke has no hq-service route on an hq.route api host until a later release; "
            "run it on the SQL host"
        )
