# Run-record index: opt in, rebuild, roll back

How an operator switches a host's validation run lookups between the filesystem adapter and the
SQLite index. Background: [run-record store port](../design/run-record-store-port.md). Manifests
under `<git-private>/validation/runs/` are the audit trail and are never modified by any step
here.

## Opt in

The key is host-scoped; the installed `bh` must include the index adapter first (an older `bh`
refuses the unknown key when it loads the host config).

```sh
bh config set work.validation_run_store sqlite --scope host
```

The first lookup builds the index at `<git-private>/validation/index/runs.sqlite3` from the
manifests (about 3.5 s for 21.6k runs); later lookups answer from it, verified against the
manifests.

## Check it

```sh
bh doctor --section run_store_index
```

A line per hive with an index: `matches the manifests`, or `index drift` with the differing run
ids and a `rebuild:` command. The section is silent on the filesystem adapter and when no index
exists. Drift is a warning, not an outage: lookups repair themselves.

## Rebuild

Rebuild recreates the index from the manifests (read only over them) and works whichever
adapter is configured:

```sh
uv run python -m beadhive.validation_records rebuild-index <hive-path>
```

Deleting `<git-private>/validation/index/runs.sqlite3` (and its `-wal`, `-shm` and `.lock`
siblings) has the same effect: the next lookup rebuilds.

## Roll back

```sh
bh config unset work.validation_run_store
```

Lookups go back to scanning the manifests. The index file is then unused; delete it or leave it
(it is rebuilt or reconciled if the key is set again). No manifest needs restoring.
