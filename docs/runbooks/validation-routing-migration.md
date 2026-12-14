# Moving from `work.validation_remote` to `work.validation_routing`

`work.validation_remote` (the advisory lane) **keeps working unchanged**. Routing supersedes it,
but nothing removes it, and deprecating it is a separate operator decision. Migrate when you want
the router: placement across entries, advisory shadows, and the trust seam. Overview and limits:
[VALIDATION-ROUTING.md](../VALIDATION-ROUTING.md).

Two facts decide how to migrate:

- **The two cannot both be enabled in one hive.** An effective config with both
  `work.validation_remote.enabled` and `work.validation_routing.enabled` true is refused
  (`bh config validate` reports it, and a routed gate exits 2 before any key runs). Disable one
  before enabling the other.
- **Name the entry `gh-actions`.** It is the value v1 verdicts carry in `backend`, and the name the
  trust entry is keyed by. Any other name has its verdicts refused by the identity check and the
  key runs locally (known limit 1 in the overview).

## The equivalent table

This `work.validation_remote` section:

```yaml migration-before
work:
  validation_remote:
    enabled: true
    backend: gh-actions
    repository: beadhive/beadhive
    keys: [unit, stateful, docs]
    shards: {stateful: 4}
    max_parallel: 12
    ref_prefix: refs/heads/validate/
    prune_after_days: 7
    prune_interval_hours: 24
    git_timeout_seconds: 60
    push_timeout_seconds: 300
    gh_timeout_seconds: 120
```

becomes one routing entry named `gh-actions` followed by a `local` catch-all:

```yaml migration-after
work:
  validation_routing:
    enabled: true
    advisory_shadow: true
    backends:
      - name: gh-actions
        type: gh-actions
        repository: beadhive/beadhive
        dispatch: candidate-ref
        accepts: {keys: [unit, stateful, docs]}
        shards: {stateful: 4}
        max_parallel: 12
        ref_prefix: refs/heads/validate/
        prune_after_days: 7
        prune_interval_hours: 24
        git_timeout_seconds: 60
        push_timeout_seconds: 300
        gh_timeout_seconds: 120
      - name: factory-local
        type: local
```

The mapping: `keys` becomes `accepts.keys`; `repository`, `shards`, `max_parallel`, `ref_prefix`,
`prune_after_days`, `prune_interval_hours`, `git_timeout_seconds`, `push_timeout_seconds` and
`gh_timeout_seconds` carry over under the same names and defaults; `backend: gh-actions` becomes
`type: gh-actions` and the entry name; `dispatch: candidate-ref` is the phase-1 push-triggered lane
the old key runs. The `local` entry is required: a routed key with no entry that can take it refuses
the gate before it runs.

The four settings map field for field:

| `work.validation_remote` | Routing entry field | Default | Effect on the routed path |
|---|---|---|---|
| `prune_interval_hours` | `prune_interval_hours` | `24` | Hours between the entry's automatic prune of expired validate refs; the prune runs at a routed gate, once per host per interval per entry (a stamp file under the hive's validation directory), and a failure is a warning. |
| `git_timeout_seconds` | `git_timeout_seconds` | `60` | Bound on each git call of the entry. |
| `push_timeout_seconds` | `push_timeout_seconds` | `300` | Bound on a git push or fetch of the entry. |
| `gh_timeout_seconds` | `gh_timeout_seconds` | `120` | Bound on each `gh` call of the entry. |

`prune_after_days` is the age at which the entry's prune deletes a validate ref, and (the largest
across the entries) how long the route ledger keeps a request whose run never finishes. A timeout is
a failed call, as on the old lane. Pruning by hand is still possible (see
[Pruning by hand](../VALIDATION-PROFILES.md#the-advisory-remote-lane-github-actions) in
VALIDATION-PROFILES.md).

With no trust entry (the default), the table sends the same advisory request as the old lane: the
keys run locally and an advisory copy goes to `gh-actions`, the gate never waits on it, and its
results are stored as advisory records. The same request is pushed to the same validate ref (a test
checks that the old lane and this table push the same ref and the same wrapper commit for the same
candidate). What changes is who sends it (the router, at every routed gate, rather than once at
submit), and that the advisory records now carry the entry's name as `backend_name`.

## Steps

Pick one hive first. Commands write the per-hive override; `bh` is the hive's prefix.

1. Check the readers. The new keys need readers on 0.49.0 or newer, and `--scope fleet` refuses
   to publish them while an older one is live:

   ```sh
   bh --version
   ```

2. Turn the old lane off for the hive, then the table on. Do both in one sitting; between the
   two steps the hive has no remote lane:

   ```sh
   bh config set hives.bh.work.validation_remote.enabled false
   bh config set hives.bh.work.validation_routing.backends '[
     {"name":"gh-actions","type":"gh-actions","repository":"beadhive/beadhive",
      "dispatch":"candidate-ref","accepts":{"keys":["unit","stateful","docs"]},
      "shards":{"stateful":4},"max_parallel":12},
     {"name":"factory-local","type":"local"}]' --json
   bh config set hives.bh.work.validation_routing.enabled true
   ```

3. Validate and look:

   ```sh
   bh config validate
   bh doctor --json | jq '.validation_routing.scopes'
   ```

   The scope for the hive lists `gh-actions` then `factory-local`. A `gh-actions` row with
   `trust: off (no work.validation_trust entry)` is correct for this migration.

4. Submit a bead. The gate prints `advisory shadow of ... sent to gh-actions`. The run is
   recorded in the route ledger, not in `validation/advisory-runs/<bead>.json`, so `bh work show`
   does not list it; its results appear as advisory records (with `backend_name`) once a later
   routed gate ingests them.

Routing applies only under `work.gate.model: keys`; under another model the gate says so and runs
unrouted.

## Rollback

```sh
bh config set hives.bh.work.validation_routing.enabled false
bh config set hives.bh.work.validation_remote.enabled true
```

Routing off is byte-identical to today: no router call, no ledger, no shadow. See
[validation-rollback](validation-rollback.md) for the other levers.
