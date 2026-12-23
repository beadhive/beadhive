"""An in-memory :class:`RunRecordStore` for tests that substitute the run-record store port.

Behaves like the filesystem adapter at the port (the shared contract in
``tests/unit/modules/work/test_run_store_contract.py`` runs against both), but keeps everything in
dictionaries and allocates ids from a counter, so higher-layer tests need no git repository, no
files and no real randomness.
"""

from __future__ import annotations

import copy
import itertools
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from beadhive.modules.work.contracts.run_store import ManifestIdentity, RunQuery
from beadhive.modules.work.domain.run_records import run_order_key


class FakeRunStore:
    def __init__(self) -> None:
        self.manifests: dict[str, dict] = {}
        self.claimed: set[str] = set()
        self.active: set[str] = set()
        self.legacy_active: dict[str, dict] = {}
        self.uses: dict[str, dict] = {}
        self.bypasses: dict[str, dict] = {}
        self.verdicts: list[object] = []
        self.locked = True
        self.versions: dict[str, int] = {}
        self._ids = itertools.count(1)

    @contextmanager
    def transaction(self) -> Iterator[bool]:
        yield self.locked

    def claim_run(self, run_id: str) -> bool | None:
        if run_id in self.claimed:
            return False
        self.claimed.add(run_id)
        return True

    def release_run(self, run_id: str) -> None:
        if run_id not in self.manifests:
            self.claimed.discard(run_id)

    def write_manifest(self, manifest: Mapping[str, object]) -> None:
        if not self.locked:
            raise OSError("validation verdict transaction lock is unavailable")
        run_id = str(manifest["run_id"])
        self.claimed.add(run_id)
        self.manifests[run_id] = copy.deepcopy(dict(manifest))
        self.versions[run_id] = self.versions.get(run_id, 0) + 1

    def import_manifest(self, manifest: Mapping[str, object]) -> bool:
        if str(manifest["run_id"]) in self.manifests:
            return False
        self.write_manifest(manifest)
        return True

    def read_run(self, run_id: str) -> dict | None:
        value = self.manifests.get(run_id)
        return copy.deepcopy(value) if value is not None else None

    def has_runs(self) -> bool:
        return bool(self.claimed or self.manifests)

    def runs(self, query: RunQuery | None = None) -> list[dict]:
        return [
            copy.deepcopy(value)
            for _, value in sorted(self.manifests.items())
            if query is None or query.matches(value)
        ]

    def latest_run(self, query: RunQuery) -> dict | None:
        return max(self.runs(query), key=run_order_key, default=None)

    def manifest_identity(self, run_id: str) -> ManifestIdentity | None:
        version = self.versions.get(run_id)
        return ManifestIdentity(0, hash(run_id), version, version, 0) if version else None

    def mark_active(self, run_id: str) -> None:
        self.active.add(run_id)

    def clear_active(self, run_id: str) -> None:
        self.active.discard(run_id)

    def migrate_legacy_active(self) -> int:
        migrated = 0
        for key, marker in list(self.legacy_active.items()):
            run_id = marker.get("run_id")
            manifest = self.manifests.get(run_id) if isinstance(run_id, str) else None
            if manifest is None or manifest.get("lifecycle") != "running":
                continue
            owner = manifest.get("owner", {})
            if any(
                marker.get(k) != owner.get(target)
                for k, target in (("host", "host"), ("pid", "pid"), ("pid_start", "start_token"))
            ):
                continue
            self.active.add(run_id)
            del self.legacy_active[key]
            migrated += 1
        return migrated

    def record_use(self, value: Mapping[str, object]) -> dict | None:
        use_id = f"use-{next(self._ids):032x}"
        self.uses[use_id] = {"use_id": use_id, **value}
        return dict(self.uses[use_id])

    def record_bypass(self, value: Mapping[str, object]) -> dict | None:
        bypass_id = f"bypass-{next(self._ids):032x}"
        record = {"schema": 1, "bypass_id": bypass_id, "status": "BYPASSED", **value}
        self.bypasses[bypass_id] = record
        return dict(record)

    def verdict_run_ids(self) -> set[str] | None:
        if any(not isinstance(run_id, str) or not run_id for run_id in self.verdicts):
            return None
        return set(self.verdicts)  # type: ignore[arg-type]
