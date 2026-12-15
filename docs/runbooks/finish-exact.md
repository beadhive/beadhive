# Stage 1b: `finish-exact` in `shadow_at`, then `accept_at`, and back

`finish-exact` is the column of the exact-tree `bh work finish` onto `main`
([Amendment S1B](../design/remote-verdict-trust-adr.md#amendment-s1b-accepted-2026-12-14--stage-1b-an-exact-tree-finish-onto-main)).
It is **off until a global trust entry lists it**, and with it listed nowhere `bh work finish` and
`bh doctor` are today's, byte for byte. Overview and definitions:
[VALIDATION-ROUTING.md](../VALIDATION-ROUTING.md).

**Who does what.** Every config change below is the **operator's**. This runbook, the shadow
report and `bh doctor` only read config and print facts; none of them edits it, and none enables
`accept`. The report states counts against the bar; the decision to move the column is the
operator's.

## Preconditions

1. GH1 is recorded and stage 1 (`submit`) runs through `gh-actions`
   ([gh1-validate-dispatch](gh1-validate-dispatch.md), [validation-shadow](validation-shadow.md)).
2. The hive can use the column. `bh doctor` flags a hive that cannot (F5), under
   `# Validation routing` as `• inert: work.validation_trust.<entry> lists finish-exact and is
   inert here: ...`. It is inert, never refused, when the hive's:
   - `work.landing` is not `local` (for example `pr`);
   - `work.validation` is not `relaxed` (`conservative` or `loose`);
   - `work.integration.mode` is `shared` (a shared land, whenever the write policy is open).

   In such a hive `bh work finish` builds no candidate and lands exactly as today. Fix the hive or
   take the column out of its trust entry; do not wait for evidence that cannot arrive.
3. The keys to be accepted run clean on the runner. The two keys that make up the finish load,
   `stateful` and `root-composition`, are held out of `accept_keys` while their host couplings are
   open (the ADR's "An honest limit"); until then there is nothing to save.

## Add `finish-exact` to `shadow_at`

Shadow records every check's result for the finish's candidate M and never counts. The local
finish stays today's: it validates the container, lands with the normal merge and runs the
`postland` stale arm.

```sh
bh config get work.validation_trust.gh-actions.shadow_at --scope fleet
bh config set --scope fleet work.validation_trust.gh-actions.shadow_at '["finish-exact"]' --json
```

`shadow_at` and `accept_at` are disjoint; do not also list the column in `accept_at`. The entry's
`mode` is `shadow` or `accept` (stage 1 may already be `accept` at `submit`).

What happens next, per top-level finish: M is built in a scratch worktree, a `shadow` request is
dispatched for it and the finish does not wait. The run is ingested at a later gate, and the
finish writes an S5 record to `<git-private>/validation/finish-exact/<epic>-<M12>.json`.
While M's entry is in the route ledger, the finish's own advisory shadows for that epic are
suppressed (so neither run cancels the other).

Read the bar:

```sh
bh doctor --json | jq '.validation_routing.shadow[] | {hive, bar}'
```

In text, the shadow section of `bh doctor` prints one line per bar row, each with its count, its
threshold and `met` or `not met`, then S3, S4 and S6 per key, then the informational figures.

## Read the bar (S1-S8)

All eight must be met before the column moves. The thresholds are the ADR's (1b.6); the report
prints each beside its count.

| Row | Threshold | How the report counts it |
|---|---|---|
| S1 | stage 1 accepting at `submit` for at least 14 days, with zero contradicted greens | whole days since the earliest accepted attested record at `submit`; contradicted greens among stage 1 pairs |
| S2 | at least 20 completed `finish-exact` shadows in a row | finishes oldest first. A finish with an ingested run counts; one with a contradicted green resets the count to 0 and is listed per key; one with no ingested report (suppressed, cancelled, lost, not yet ingested) is listed as **no completed run** and neither counts nor resets |
| S3 | zero contradicted greens, at `finish-exact` and in every stage 1 record | per key. Each needs a root-cause bead closed before counting restarts |
| S4 | per key to be listed: at least 100 agreeing pairs overall, of which at least 20 at `finish-exact` | per key, **executed** local runs only |
| S5 | 20 of 20 shadow finishes with `main` unmoved wrote the tree M had | from the S5 records; one mismatch stops the bar; a finish where `main` moved is not counted |
| S6 | false reds (remote red, local green) at most 1 in 20 per key at `finish-exact`, and at most 5% overall | per key; no decided pairs is not met |
| S7 | at most 10% of completed runs advisory for a check failure, and no identity refusal left unexplained | an `unverified` run is a failure; a `run-binding` or `request-binding` failure is an identity refusal and keeps S7 not met until the operator has explained it on the bead and judged it. The **ingest lag** (p50, max) is printed beside the TTL, which is checked as of the run's completion; lag is never counted as a failure |
| S8 | at least 3 end-to-end rehearsals on a scratch hive: build M, land it by fast-forward, one forced moved-`main` fallback, one refused re-verification at use | not in any hive file, so the report always prints it not met; record each rehearsal's outcome on the implementation bead and judge it yourself |

**Pairing.** A finish-exact shadow report is paired with the executed local verdict for the same
(T_M, key, `cmd_hash`). A carried or reused verdict is not a run and never pairs (the pair stays
`pending`). A stale finish (its `main` moved) that yielded no executed pair is listed on its own as
`stale finish with no executed pair (not agreement)` and counts for nothing. The informational line
gives p50 and p90 candidate-to-verdict wall time (M built to the run's completion) and the stale
share.

A report that does not carry every return-time check, `candidate` and `finish-landing` included,
is never clean: its pair is `unverified` and names `<check> (missing)` as the first failed
check.

## Move `finish-exact` to `accept_at` (operator only, per key)

Only when the whole bar is met, and only for the keys whose own S4 row is met.

1. Write the numbers you are relying on on the implementation bead (S1-S8, with the S4 line of each
   key).
2. `finish-exact` needs `submit` in `accept_at` (the last gate before `main` may not be the first
   remote one), and the entry's `mode` must be `accept`. `mode: shadow` makes an `accept_at` column
   behave as `shadow_at`.
3. Move the column and list only the proven keys, smallest first:

   ```sh
   bh config set --scope fleet work.validation_trust.gh-actions.shadow_at '[]' --json
   bh config set --scope fleet work.validation_trust.gh-actions.accept_at '["submit","finish-exact"]' --json
   bh config set --scope fleet work.validation_trust.gh-actions.accept_keys '["<key>"]' --json
   ```

4. The next top-level finish validates M's tree first and lands M itself by compare-and-swap,
   skipping the `postland` stale arm. A moved `main` or container, a red or unknown key or a failed
   re-verification at use falls back to today's finish.

This bead and the report never perform step 3.

## Roll back

Removing the column from **both** lists restores today's finish exactly: no candidate is built, no
request is sent, nothing is recorded, and the shadow-suppression rule lifts at once.

Remove only `finish-exact`; keep every other column. Read each list first (`bh config get --scope
fleet work.validation_trust.gh-actions.shadow_at`, then `accept_at`), drop `finish-exact` from the
value you read, and set that value back. Do not overwrite `accept_at` with a literal `["submit"]`:
that would also drop any other column the operator accepts there.

```sh
bh config set --scope fleet work.validation_trust.gh-actions.shadow_at '<value read, minus finish-exact>' --json
bh config set --scope fleet work.validation_trust.gh-actions.accept_at '<value read, minus finish-exact>' --json
```

Narrower levers, from [validation-rollback](validation-rollback.md): `accept_keys: []` (nothing
counts, shadows still record) and `mode: off` (the seam answers advisory at once).
A finish in flight keeps its run: a `shadow` run is left to complete and be ingested, an `accept`
run that nobody waits for is cancelled at the next orphan pass.

## Leftover temporary refs

M is kept reachable by `refs/bh/finish-exact/<epic>` in the hive's main clone until its run has
ended. A later eligible finish sweeps every such ref whose request left the route ledger, so a
leftover after a rollback stays until you drop it by hand. List them, and delete one only when no
`finish-exact` request for that epic is still in the ledger:

```sh
git -C <main clone> for-each-ref 'refs/bh/finish-exact/'
git -C <main clone> update-ref -d refs/bh/finish-exact/<epic> <sha>
```

The ref keeps one commit reachable; it never affects `main` or a working tree.
