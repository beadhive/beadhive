# Stage 1c: `release-exact` in `shadow_at`, then `accept_at`, and back

`release-exact` is the column of `bh release preflight`'s read of the release commit R, the last
gate `just bump` passes before it commits
([Amendment RX](../design/remote-verdict-trust-adr.md#amendment-rx-2026-12-14-the-release-exact-column)).
It is **off until a global trust entry lists it**, and with it listed nowhere every release verb,
the shadow report and `bh doctor` are today's, byte for byte. Overview and definitions:
[VALIDATION-ROUTING.md](../VALIDATION-ROUTING.md); the bump and its remote proof:
[RELEASE-BUMP.md](../RELEASE-BUMP.md).

**Who does what.** Every config change below is the **operator's**. This runbook, the shadow
report and `bh doctor` only read config and print facts; none of them edits it, and none enables
`accept`. The report states counts against the bar; the decision to move the column is the
operator's.

## The verb, by its real name

The remote half is **`just remote-attest`**, which runs `scripts/release_attest_remote.py` on
HEAD. It is a script, not a `bh release attest --remote` flag (that flag does not exist: a new
flag would change the published operation catalog). It is not named `attest-remote` either,
because every `attest-*` recipe is an attest key.

| Form | Effect |
|---|---|
| `just remote-attest` | Dispatches R (main's tip) as a `release-exact` run, every release key, as `gate` or `shadow` by the config; waits for the gate runs; keeps only an accepted result, in the attested store; then runs every key still without a proof locally, as `just attest` would |
| `scripts/release_attest_remote.py <rev> --no-local` | The **shadow-only** mode: dispatch and ingest only, no local run. Use it to collect shadow evidence on a tip without spending local compute |

Both refuse, with nothing sent, unless `release-exact` is configured and the revision is main's
tip. No remote result is ever written into `runs/`, `verdicts/` or `carried/`.

## Preconditions

1. GH1 is recorded, stage 1 (`submit`) runs through `gh-actions` and stage 1b may already be
   running ([gh1-validate-dispatch](gh1-validate-dispatch.md), [finish-exact](finish-exact.md)).
2. The hive can use the column. `bh doctor` flags a hive that cannot (R5), under
   `# Validation routing` as `• inert: work.validation_trust.<entry> lists release-exact and is
   inert here: ...`. It is inert, never refused, when the hive's:
   - `work.landing` is not `local` (for example `pr`);
   - `work.validation` is not `relaxed` (`conservative` or `loose`);
   - `work.integration.mode` is `shared`;
   - routed entry of that name is not `gh-actions` with `dispatch: main-with-input` (any other
     entry is advisory at this column).

   In such a hive `bh release preflight` passes no candidate and reads the local ledger as today.
   Fix the hive or take the column out of its trust entry; do not wait for evidence that cannot
   arrive.
3. The keys to be accepted run clean on the runner. `stateful`, `root-composition` and
   `architecture-contracts` stay out of `accept_keys` until the condition-12 amendment is
   accepted, so those keys need local evidence at every release tree.
4. A change to the validator path set follows
   [validator-digest-allow-list](validator-digest-allow-list.md) and records the new digest.

## Add `release-exact` to `shadow_at`

Shadow records every check's result for R and never counts. `just attest` still runs locally and
the preflight reads the local ledger only.

```sh
bh config get work.validation_trust.gh-actions.shadow_at --scope fleet
bh config set --scope fleet work.validation_trust.gh-actions.shadow_at '<value read, plus release-exact>' --json
```

`shadow_at` and `accept_at` are disjoint; do not also list the column in `accept_at`. Read the
current value first and add to it, so the other columns stay. The entry's `mode` is `shadow` or
`accept`.

Shadow runs come from integration-branch tips, after finishes and not only at releases, because
releases are rare:

```sh
scripts/release_attest_remote.py "$(git rev-parse HEAD)" --no-local
```

Read the bar:

```sh
bh doctor --json | jq '.validation_routing.shadow[] | {hive, release_bar}'
```

In text, the shadow section of `bh doctor` prints one line per bar row, each with its count, its
threshold and `met` or `not met`, then X3, X4, X5 and X10 per key, then the informational
figures.

## Read the bar (X1-X10)

Step 1 (the preflight read) needs X1-X7. Step 2 (the release push's readers) needs X8-X10 as
well, and is a separate operator decision that this runbook does not take. The thresholds are the
ADR's (RX.8); the report prints each beside its count.

| Row | Threshold | How the report counts it |
|---|---|---|
| X1 | stage 1 accepting at `submit` for at least 14 days, with zero contradicted greens | whole days since the earliest accepted attested record at `submit`; contradicted greens among stage 1 pairs |
| X2 | at least 10 completed `release-exact` shadow runs on distinct tips, each paired with an executed local release-profile run of the same tree, at least 3 on the R of a real bump | runs oldest first. A run whose pairs are all decided counts; a contradicted green resets the count (and the real-bump count) to 0 and is listed per key; a run with an `unverified` or `pending` pair has no completed result and neither counts nor resets. A real bump's R is the first parent of a `bump: version` commit on the integration branch |
| X3 | zero contradicted greens at `release-exact` and in every stage 1 and stage 1b record | per key. Each needs a root-cause bead closed before counting restarts |
| X4 | per key to be listed: at least 100 agreeing pairs across every stage, at least 10 at `release-exact` | per key, **executed** local runs only; a carried verdict never counts |
| X5 | false reds (remote red, local green) at most 1 in 10 per key at `release-exact`, at most 5% overall | per key; no decided pairs is not met |
| X6 | at most 10% of completed runs advisory for a check failure, and no identity refusal left unexplained | an `unverified` pair is a failure; a `run-binding` or `request-binding` failure is an identity refusal and keeps X6 not met until you have explained it on the bead. The ingest lag is printed and never counted |
| X7 | at least 3 end-to-end rehearsals on a scratch hive | not in any hive file, so the report always prints it not met; record each rehearsal's outcome on the implementation bead and judge it yourself |
| X8 | step 2 only: at least 5 real releases, at least 30 days, with step 1 in `accept` | accepted attested records at `release-exact` on the R of a real bump, and whole days since the first |
| X9 | step 2 only: on every counted release, B's `release-exact` run and B's local gate agree key by key, zero contradicted greens | per release, from the pairs on the bump commit B |
| X10 | step 2 only: every key to be accepted already meets S1B's S3 and S4 | per key, from the stage 1 and `finish-exact` pairs: zero contradicted greens, at least 100 agreeing, at least 20 at `finish-exact` |

**Pairing.** A `release-exact` shadow report is paired with the executed local verdict for the
same (tree, key, `cmd_hash`). A carried or reused verdict is not a run and never pairs (the pair
stays `pending`, so a carried verdict is excluded from every count). A report that does not
carry every return-time check is never clean: its pair is `unverified`.

**Informational.** The report shows the ingest lag p50 and p90. The remote dispatch-to-verdict
wall and the share of preflights where `main` moved are printed as not recorded: no hive file
holds a dispatch time or a moved-`main` fact for a `release-exact` run, so the report does not
invent them.

## Move `release-exact` to `accept_at` (operator only, per key)

Only when X1-X7 are met, and only for the keys whose own X4 and X5 rows are met.

1. Write the numbers you are relying on on the implementation bead (X1-X7, with the X4 line of
   each key).
2. `release-exact` needs `submit` in `accept_at`, and the entry's `mode` must be `accept`.
   `mode: shadow` makes an `accept_at` column behave as `shadow_at`.
3. Move the column and list only the proven keys, smallest first:

   ```sh
   bh config set --scope fleet work.validation_trust.gh-actions.shadow_at '<value read, minus release-exact>' --json
   bh config set --scope fleet work.validation_trust.gh-actions.accept_at '<value read, plus release-exact>' --json
   bh config set --scope fleet work.validation_trust.gh-actions.accept_keys '["<key>"]' --json
   ```

4. The next `just bump` preflight may satisfy a key with no local verdict from an accepted
   `release-exact` attestation of R, re-verified at use. A key outside `accept_keys`, an expired
   TTL, a removed pin or a main that moved past R refuses and names the key. The bump's attest of
   B then runs in the background, carrying where R has a local verdict and running every other
   key locally on B.

This bead and the report never perform step 3. Step 2 (the release push accepting the column) is
a separate decision against X8-X10 and is not part of this runbook.

## Releasing under step 2 without `just remote-attest` (bh-er64ua)

Once the operator has turned step 2 on (`release_push: true`), a frame may skip R's proof at the
bump. It opts in with its own host key (default off):

```sh
bh config set release.preflight_defers_to_push true --scope host
```

Set it only once the `bh` that `just bump` runs (`BH_EXEC`, the installed `bh` by default)
includes this change: an older `bh` refuses the unknown key in the host config. `--scope fleet`
is refused for this key, and only the host config document is read for it: a value in
`fleet.yaml` or a per-hive `release` override is ignored. The key has no effect unless
`release-exact` is accepted and `release_push` is on for the hive; otherwise the preflight
refuses as it does with the key off.

The release is then two steps:

1. `just bump`. The preflight reads R first. A green R passes as usual. An unproven R passes
   with `→ R <sha> not proven: B's release-exact run and the release push will prove every
   release key of B before the push`, and one line per key. Only keys WITHOUT proof are
   deferred, and the catalog drift and always-run checks still run at R. These still refuse the
   bump: a key with a local current verdict at R that is not green, a disabled catalog key (or
   any read with no per-key lines), and a failing catalog drift or always-run check at R. The
   bump writes B and its tag and fires B's `release-exact` run in the background. B's local
   gate does not run now.
2. `just release`. `scripts/release_push_gate.py prepare` runs B's local-only keys, waits for
   B's run, reads B's release profile, and runs locally on B every key the run did not prove.
   Green arms the push.

**If B's run is red on a key.** `prepare` runs that key locally on B. If it is red there too,
`prepare` exits 5 (`✗ release push: B <sha> is not proven (...) — NOTHING WAS PUSHED`) and
`just release` stops before the push. Main and the tag are still local:

```sh
bh release recover           # measures the remote: the tag never left, so the undo is safe
bh release recover --apply   # back to R, local tag deleted
```

Fix forward on main and run `just bump` again.

**R1 and R2 still hold.** B, the published tree, is still proven exactly: from B's own
`release-exact` attestations (they name B's commit and tree) and from local runs on B (R1).
Nothing carries into `release-exact`: R's proof is never used for B (R2). The key skips a check of
R, which is never published, and no check of B. `just remote-attest` stays available as an
early warning. Rollback: `bh config unset release.preflight_defers_to_push --scope host`. Details
are in [RELEASE-BUMP.md](../RELEASE-BUMP.md#step-2-without-rs-proof-just-bump-then-just-release-bh-er64ua)
and [CONFIGURATION.md](../CONFIGURATION.md#release-preflight-defers-to-push).

## Roll back

Removing the column from **both** lists restores today's release exactly: the preflight passes no
candidate and reads the local ledger only, the bump-tree refusal is today's, `remote-attest`
refuses, and nothing is recorded. Stage 1 and stage 1b stay as configured. Accepted records at
`release-exact` stay on disk, ignored.

Remove only `release-exact`; keep every other column. Read each list first, drop `release-exact`
from the value you read, and set that value back. Do not overwrite `accept_at` with a literal
list: that would also drop any other column the operator accepts there.

```sh
bh config set --scope fleet work.validation_trust.gh-actions.shadow_at '<value read, minus release-exact>' --json
bh config set --scope fleet work.validation_trust.gh-actions.accept_at '<value read, minus release-exact>' --json
```

Roll back in the reverse of the staging order: `release-exact` first (the gate closest to
publication), then `finish-exact`, then stage 1. Narrower levers, from
[validation-rollback](validation-rollback.md): `accept_keys: []` (nothing counts, shadows still
record) and `mode: off` (the seam answers advisory at once).

A preflight running when the column is removed re-checks at use and refuses or passes on local
evidence alone. A bump already made on a remote proof is still safe: B's local gate completes and
`just release` waits on it. If the setting was removed before the bump's attest of B decided,
that attest refuses as today: run `bh release attest` on B locally, or undo the bump with
`bh release recover`.
