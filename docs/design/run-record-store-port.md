# Run-record store port and its adapters

Status: implemented (bh-jur4jg: the port, bh-p65vt6: the SQLite index adapter). Operator steps
are in [the how-to](../runbooks/run-record-index.md); the config key is
[`work.validation_run_store`](../CONFIGURATION.md#work-validation-run-store).

## What it is

A hive's validation runs are execution facts: one `manifest.json` per run under
`<git-private>/validation/runs/<run-id>/`, plus gate decisions (uses and bypasses) that point at
them ([VALIDATION-RECORDS.md](../VALIDATION-RECORDS.md)). The **run-record store port**
(`modules.work.contracts.run_store.RunRecordStore`) is the one seam through which bh reads and
writes that state. No module outside a store adapter touches the store's files; the
architecture test `tests/unit/modules/work/test_run_store_boundary.py` enforces it.

The port groups its operations as callers use them: a publication transaction, run claim and
manifest publication (`claim_run`, `write_manifest`, `import_manifest`), reads (`read_run`,
`runs`, `latest_run`), liveness pointers, decisions (`record_use`, `record_bypass`,
`verdict_run_ids`) and `manifest_identity`, which lets a derived index prove an answer is still
current. Lookups are keyed by `RunQuery` (command hash, tree, phase, lifecycle, bead, branch).
Every method fails closed: an unreadable store reads as empty, a write that cannot be made
raises `OSError` or returns `None`.

## Adapters

| Adapter | Where | Selected by | Role |
|---|---|---|---|
| Filesystem | `modules/work/adapters/run_store_fs.py` | default (`filesystem`) | Lists and reads the manifest directory on each lookup. The reference implementation. |
| SQLite index | `modules/work/adapters/run_store_index.py` | `work.validation_run_store: sqlite` | Wraps the filesystem store; answers `runs` and `latest_run` from a derived index at `<git-private>/validation/index/runs.sqlite3`. |
| HQ / Dolt (future) | not built | would be another value of the same key | A shared store between frames, implementing the same operations against a remote table. |

`validation_records.run_store_at` is the single composition point that picks the adapter from the
host-scoped key; every reader and writer obtains its store there.

## The source-of-truth rule

**The manifests are the permanent audit trail and the source of truth. The index is a
rebuildable cache.**

- A write publishes the manifest first, then the index row, in the same call. An index write
  that fails is dropped, never raised: verification repairs it.
- Nothing in an adapter deletes, moves, squashes or rewrites a manifest. The index adapter and
  its rebuild only open manifests for reading; every file they write is the index's own.
- Every index answer is verified against the manifest it came from (device, inode, mtime, ctime,
  size), and the `runs/` directory fingerprint catches runs the index never saw (written by an
  older bh, or while the key was off). A missing, stale, truncated or foreign index answers
  through the filesystem scan and is rebuilt.
- Consequently the index file may be deleted at any time, a host can switch between adapters in
  either direction without migrating data, and a host on `filesystem` and one on `sqlite` can
  share a store.

## Drift and `bh doctor`

Verification repairs drift on the lookup path, so drift costs time rather than correctness. The
`run_store_index` doctor section (`bh doctor --section run_store_index`) reports it anyway: per
hive with an index, one directory listing and one index read, plus a bounded sample of manifests
(64 by default, deterministically strided; the sampler is injectable) re-read and compared with
their rows. It names unindexed runs, orphaned rows and sampled rows whose fields (`stale`) or
identity (`outdated`) differ, as a warning with the rebuild command. It is silent on the
filesystem adapter and when no index exists, and it opens the index read only: it never creates
it and never writes a manifest. The deep, unbounded comparison is `SqliteIndexRunStore.verify()`.

## Adding a shared adapter

An HQ/Dolt adapter implements `RunRecordStore` against a remote table, keeps manifests as the
audit trail it mirrors, and joins `run_store_at` as a new value of `work.validation_run_store`.
The shared contract suite (`tests/unit/modules/work/test_run_store_contract.py`) is its
conformance test. Cross-frame concerns the filesystem adapters do not have (identity of a
remote row, conditional writes, partial pushes) belong to that adapter, not the port.
