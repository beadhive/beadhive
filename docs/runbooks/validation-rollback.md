# Rolling back: `mode: off` and the other levers

Every step of [VALIDATION-ROUTING.md](../VALIDATION-ROUTING.md) is reversible by config. From the
narrowest lever to the widest; use the narrowest that stops the problem. Each lever is read the
next time a gate runs; no restart.

| Lever | Effect |
|---|---|
| `accept_keys: []` | no remote verdict counts for any key; verified shadows still record |
| `accept_at: []` | no remote verdict counts at any column; same |
| `mode: off` | the seam answers advisory at once and writes nothing: today's behaviour. Stored attested records are ignored |
| `advisory_shadow: false` | no advisory copy is sent to a stopped remote entry |
| `validation_routing.enabled: false` | no router call, no ledger file, no shadow: byte-identical to today |

## Commands

Stop a key (or all keys) counting:

```sh
bh config set --scope fleet work.validation_trust.gh-actions.accept_keys '[]' --json
```

Stop the trust seam entirely. This is the rollback to use first, and the one that "removes the
risk" fastest, because every remote verdict is advisory again:

```sh
bh config set --scope fleet work.validation_trust.gh-actions.mode off
```

Stop the shadows, keep the table:

```sh
bh config set hives.bh.work.validation_routing.advisory_shadow false
```

Stop routing for one hive, or fleet-wide:

```sh
bh config set hives.bh.work.validation_routing.enabled false
bh config set --scope fleet work.validation_routing.enabled false
```

One host can turn routing off for itself without touching the fleet document. This is the only
routing value a host may set (and `fnox_config`); `enabled: true` in a host file is refused:

```sh
bh config set work.validation_routing.enabled false
```

Return a hive to the old advisory lane ([migration](validation-routing-migration.md)):

```sh
bh config set hives.bh.work.validation_routing.enabled false
bh config set hives.bh.work.validation_remote.enabled true
```

## Check it took

```sh
bh config validate
bh doctor --json | jq '.validation_routing | {problems, notes, scopes: [.scopes[] | {scope, enabled}]}'
```

## What stays behind

- **Records.** Attested records under `<git-private>/validation/attested/` and trust reports under
  `trust-reports/` stay on disk. With `mode: off` or routing off they are never read by a gate.
  The shadow report in `bh doctor` still reads trust reports, so it keeps showing history.
- **Validate refs.** Refs under the effective `ref_base` (default `refs/heads/bh/validate/`;
  `refs/heads/validate/` before bh-am7yv4) stay on the remote. Submit, show and finish do not
  prune them. Delete one that is no longer needed:

  ```sh
  git push origin --delete "bh/validate/<bead>-<short-sha>"
  ```

- **Runs in flight.** A remote run already dispatched finishes on GitHub. With routing off nothing
  reads the route ledger, so nothing cancels or ingests it; re-enable routing and the next routed
  gate's orphan pass ingests (or cancels) it.
- **The workflow** `validate-dispatch.yml` is dispatch-only. It does nothing unless dispatched.
