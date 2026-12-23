"""The run-record store port: every operation callers make on durable validation runs.

A hive's validation runs are execution facts (one manifest per run), and its gate decisions are
uses and bypasses that point at them. This port is the one seam through which bh reads and writes
that state; no module outside a store adapter touches the store's files (enforced by
``tests/unit/modules/work/test_run_store_boundary.py``).

**Scope.** One store instance serves one hive's validation root, so ``hive`` is implicit in the
instance; every lookup is then keyed by the validation key's command hash, the tree (or a
candidate's tree) and, where a caller narrows it, the phase, bead, branch and lifecycle
(:class:`RunQuery`). Manifests are a permanent audit trail: a store may replace a manifest with a
newer version of the same run but never deletes, moves or squashes one.

**Operations.** Grouped as callers use them:

- *Transaction*: :meth:`RunRecordStore.transaction` serialises manifest publication with
  reconstruction of the derived verdict index (``validation_ledger``) across threads and
  processes. It yields ``False`` when the lock is unavailable; callers then treat the ledger as
  best-effort and withhold the record.
- *Runs*: :meth:`~RunRecordStore.claim_run` / :meth:`~RunRecordStore.release_run` allocate a run
  id atomically; :meth:`~RunRecordStore.write_manifest` publishes a whole manifest (atomic
  replace, inside the transaction); :meth:`~RunRecordStore.import_manifest` publishes one only
  when absent (legacy-history migration); :meth:`~RunRecordStore.read_run`,
  :meth:`~RunRecordStore.runs` and :meth:`~RunRecordStore.latest_run` read them back.
- *Liveness*: :meth:`~RunRecordStore.mark_active` / :meth:`~RunRecordStore.clear_active` keep the
  derived pointer to a running run; :meth:`~RunRecordStore.migrate_legacy_active` imports
  pre-0.16 worktree-keyed markers.
- *Decisions and leases*: :meth:`~RunRecordStore.record_use` and
  :meth:`~RunRecordStore.record_bypass` append gate decisions;
  :meth:`~RunRecordStore.verdict_run_ids` names the runs the verdict index still
  references (the retention lease ``prune_artifacts`` honours).
- *Verification*: :meth:`~RunRecordStore.manifest_identity` exposes the authoritative manifest's
  identity so a derived index can prove an answer is still current.

**Adapters.** ``modules.work.adapters.run_store_fs.FilesystemRunStore`` (a directory of
manifests under the git-private ``validation`` root) is the default;
``validation_records.run_store_at`` composes the store, choosing the adapter from the host-scoped
``work.validation_run_store`` key:

- the *index* adapter, ``modules.work.adapters.run_store_index.SqliteIndexRunStore``
  (``sqlite``; bh-p65vt6), wraps the filesystem store: writes go to the manifest first, then to
  the index in the same call; :meth:`~RunRecordStore.runs` and
  :meth:`~RunRecordStore.latest_run` are answered from an SQLite index keyed by
  :class:`RunQuery` fields, each answer verified against the manifest's identity (the same
  :class:`ManifestIdentity` :meth:`~RunRecordStore.manifest_identity` exposes) and, on a
  missing, stale or unreadable index, answered by the wrapped scan and repaired. A whole-store
  listing fingerprint catches runs the index never saw (written by an older bh);
- a *shared* adapter (for example HQ/Dolt between frames) can implement the same operations
  against a remote table; manifests stay the audit trail it mirrors.

Every method fails closed: a missing or unreadable store reads as empty or ``None``, and a write
the store cannot make raises :class:`OSError` (``write_manifest``) or returns ``None``.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

#: The manifest fields a :class:`RunQuery` may narrow on, in the order an index keys them.
QUERY_FIELDS = ("command_hash", "tree", "phase", "lifecycle", "bead", "branch")


@dataclass(frozen=True, slots=True)
class RunQuery:
    """Exact-match filter over run manifests; ``None`` leaves a field unconstrained."""

    command_hash: str | None = None
    tree: str | None = None
    phase: str | None = None
    lifecycle: str | None = None
    bead: str | None = None
    branch: str | None = None

    def matches(self, manifest: Mapping[str, object]) -> bool:
        return all(
            (wanted := getattr(self, field)) is None or manifest.get(field) == wanted
            for field in QUERY_FIELDS
        )


@dataclass(frozen=True, slots=True)
class ManifestIdentity:
    """The identity of one stored manifest version.

    Manifests are only ever replaced atomically, so a rewrite always presents a new identity; a
    derived index that recorded this identity can tell whether its answer is still current.
    """

    device: int
    inode: int
    mtime_ns: int
    ctime_ns: int
    size: int


@runtime_checkable
class RunRecordStore(Protocol):
    """One hive's durable validation runs, uses and bypasses (see the module docstring)."""

    def transaction(self) -> AbstractContextManager[bool]:
        """Hold the store's publication lock; yields whether it was acquired."""
        ...

    def claim_run(self, run_id: str) -> bool | None:
        """Atomically reserve ``run_id``: ``True`` claimed, ``False`` taken, ``None`` failed."""
        ...

    def release_run(self, run_id: str) -> None:
        """Drop a claim that never published a manifest (best effort)."""
        ...

    def write_manifest(self, manifest: Mapping[str, object]) -> None:
        """Publish one whole manifest for ``manifest["run_id"]``; raises :class:`OSError`."""
        ...

    def import_manifest(self, manifest: Mapping[str, object]) -> bool:
        """Publish ``manifest`` only if its run has none yet; whether it was written."""
        ...

    def read_run(self, run_id: str) -> dict | None:
        """The run's manifest, or ``None`` when absent, unreadable or of another run."""
        ...

    def has_runs(self) -> bool:
        """Whether the store has ever recorded a run; cheap, and never takes the transaction."""
        ...

    def runs(self, query: RunQuery | None = None) -> list[dict]:
        """Every readable manifest matching ``query``, ordered by run id."""
        ...

    def latest_run(self, query: RunQuery) -> dict | None:
        """The newest matching manifest by the store's authority-aware run order."""
        ...

    def manifest_identity(self, run_id: str) -> ManifestIdentity | None:
        """The current identity of the run's manifest, or ``None`` when it has none."""
        ...

    def mark_active(self, run_id: str) -> None:
        """Publish the derived liveness pointer for a running run; raises :class:`OSError`."""
        ...

    def clear_active(self, run_id: str) -> None:
        """Remove the run's liveness pointer if present; raises :class:`OSError`."""
        ...

    def migrate_legacy_active(self) -> int:
        """Re-key legacy liveness markers that name a running run they own; how many moved."""
        ...

    def record_use(self, value: Mapping[str, object]) -> dict | None:
        """Append one gate decision, allocating its ``use_id``; ``None`` when it cannot."""
        ...

    def record_bypass(self, value: Mapping[str, object]) -> dict | None:
        """Append one bypass decision, allocating its ``bypass_id``; ``None`` when it cannot."""
        ...

    def verdict_run_ids(self) -> set[str] | None:
        """Run ids the verdict index references; ``None`` when any pointer is malformed."""
        ...
