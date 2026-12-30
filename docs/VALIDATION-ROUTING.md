# Validation routing and remote verdict trust

Routing places each attest key of a gate on a named backend: this host, or GitHub-hosted runners.
Trust decides what a verdict that comes back from a remote backend counts for. Both are **off by
default**, and off is today's behaviour byte for byte. This page is the operator reference; the
decisions are in the [routing ADR](design/validation-routing-adr.md) and the
[trust ADR](design/remote-verdict-trust-adr.md).

Everything here is opt-in and every step has a rollback:

| Step | Runbook |
|---|---|
| Move `work.validation_remote` to a routing table | [validation-routing-migration](runbooks/validation-routing-migration.md) |
| The first signed phase-2 run (GH1, the entry criterion) | [gh1-validate-dispatch](runbooks/gh1-validate-dispatch.md) |
| Allow-list the validator digest | [validator-digest-allow-list](runbooks/validator-digest-allow-list.md) |
| Turn on `shadow` | [validation-shadow](runbooks/validation-shadow.md) |
| Move a key to `accept` | [validation-accept](runbooks/validation-accept.md) |
| Roll back | [validation-rollback](runbooks/validation-rollback.md) |
| Stage 1b: `finish-exact` in `shadow_at`, `accept_at`, rollback | [finish-exact](runbooks/finish-exact.md) |
| Stage 1c: `release-exact` in `shadow_at`, `accept_at`, rollback | [release-exact](runbooks/release-exact.md) |
| Refresh the leg cache's signed seed (after each release push) | [validate-seed](runbooks/validate-seed.md) |

The older advisory lane, `work.validation_remote`, keeps working unchanged; see
[VALIDATION-PROFILES.md](VALIDATION-PROFILES.md#the-advisory-remote-lane-github-actions).

## What it does

With `work.validation_routing.enabled: true`, the keys a gate still has to run (after reuse and
carry) go through the router. For each key it takes the first enabled entry, in table order, that
accepts the key, is healthy and has capacity. A remote entry that is not trusted for the key at
this column is **stopped**: the key runs on a later entry (the trailing `local` catch-all), and,
with `advisory_shadow: true` (the default), an advisory copy goes to the first remote entry that
was stopped. The gate never waits on that copy.

- Routing applies only under `work.gate.model: keys`. Under any other model the gate prints
  `work.validation_routing applies to work.gate.model: keys only; running unrouted`.
- A nested validation request that carries a broker lease is served from its parent's grant and
  is never routed.
- A host (`host.yaml`) can only turn routing off (`work.validation_routing.enabled: false`) and
  set `fnox_config`. It cannot add, remove or reorder an entry.
- Both keys need readers on 0.49.0 or newer. `bh config set --scope fleet` refuses to publish
  them while an older reader is live (see [CONFIGURATION.md](CONFIGURATION.md), live-reader
  preflight).
- Enabling `work.validation_routing` and `work.validation_remote` in the same hive is refused:
  two sources of truth for one remote.
- A remote entry pushes each gate request's wrapper under its `ref_prefix` and each advisory
  shadow's under `<ref_prefix>shadow/`. Two enabled `gh-actions` entries on one repository must
  use different `ref_prefix` values, so that neither can overwrite the other's refs. If they do
  not, the table is refused.

## Configuration

Both sections are in [CONFIGURATION.md](CONFIGURATION.md#work-validation-routing). In short:

```yaml
work:
  validation_routing:           # per hive or global; a hive's `backends` list replaces the global one
    enabled: false
    backends:                   # priority order, first match wins
      - {name: gh-actions, type: gh-actions, repository: owner/name,
         dispatch: main-with-input, accepts: {keys: [docs, unit]}}
      - {name: factory-local, type: local}   # the catch-all every gated key needs
  validation_trust:             # GLOBAL layer only; one entry per routing entry name
    gh-actions:
      type: gh-actions
      mode: off                 # off | shadow | accept
      accept_at: []             # subset of [submit, merge, finish]
      accept_keys: []           # keys whose verdicts may count
      share: false              # a result recorded at any gate counts at submit and merge
      validator_digests: []     # empty refuses accept mode
      pins: {identity: "", source_ref: "", trusted_root_sha256: "", repository_id: null}
      # every pin above is required to verify
```

Trust is read from the global layer only. A per-hive or host value is refused, never merged. A
hive narrows trust by leaving the entry out of its own `backends`. The trusted root the pin names
is a file you install on the host: `<bh home>/validation/trusted-roots/<sha256>.jsonl`, where
`<bh home>` is `$BH_HOME` or `~/.beadhive`. Nothing downloads it, and a missing file fails every
verification.

## What counts

A remote verdict counts at a gate only when every one of these holds; otherwise the key runs
locally. A local entry counts at every column.

1. The routing entry is `gh-actions` with `dispatch: main-with-input`. A `candidate-ref` entry is
   advisory at every column.
2. The entry has a trust entry of the same name and type with `mode: accept`, the gate's column
   in `accept_at` (`submit`, `merge` or `finish`) and the key in `accept_keys`.
3. The hive lands locally (`work.landing: local`) and is not `work.validation: loose`.
4. The run was signed, and the bundle verifies offline under the pins (certificate identity,
   trusted root, source ref, repository), including a validator digest that is in
   `validator_digests`.
5. The signed document names this run, this candidate, this tree, key and `cmd_hash`, passed with
   exit 0, reconciled its shards, is not vacuous, ran fenced (or the key is fence-exempt), used no
   cache and ran on GitHub-hosted runners.

An accepted key leaves no local `runs/`, `verdicts/` or `carried/` record; its record is in the
attested store, `<git-private>/validation/attested/`, and is re-verified at every use.

### Shared results (`share: true`)

Off by default (trust ADR [Amendment PE](design/remote-verdict-trust-adr.md), step 1). With
`share: true` on a trust entry, `check`, `submit` and a merge into an epic branch take that
entry's results whatever gate recorded them, `finish-exact` and `release-exact` included. They
also carry one to later code when the impact receipt lists the key as unaffected: from the base
tree, or (with `work.gate.carry.high_water`) from at most `work.gate.carry.max_roots` of the
newest attested trees for the same command. Every check above runs again at each read and nothing
is written.

A red for the same tree and command wins: any retained local run that ended red (exit 75 is not
red), or a remote run this host recorded as not passing (trust reports and advisory records), at
the head, the base or the source. The gate then runs the key and says why. The merge onto the
integration branch is unchanged unless `accept_at` also names `finish` (below).

History that cannot be read shares nothing, and the line names the file. A broken trust report or
advisory record affects its own tree and key; delete or repair it to share again. A broken run
manifest affects every key of the hive until it is older than `work.ledger_ttl`.

The key needs readers on 0.54.24 or newer, because an older `bh` refuses the unknown key.
`bh config set --scope fleet` refuses to publish it while a reader it can see runs an older
release; it cannot see the version of every host, so upgrade them all first (see
[CONFIGURATION.md](CONFIGURATION.md), live-reader preflight).

### The merge of one bead onto the integration branch (`finish`)

Off by default (Amendment PE, step 2a). With `finish` in an entry's `accept_at`, `bh work merge`
of one bead takes results for the merged tree, or sends the keys and waits at most
`merge_wait_seconds` (900, the most allowed) before it runs them locally. The merge slot is held
while it waits, and another merge of the hive exits 1 at once with "could not acquire merge slot".
An interrupt during the wait leaves the merge on the integration branch, not validated, until
`bh work merge` is run again. A commit that does not take the slot during the wait is tested by the
local fallback and stops a red from rolling the merge back. A
red recorded for the tree, a GitHub red, a failed send or a late run all end in a local run,
which decides. Keys that fall back run side by side where the local broker engine is selected
(`work.validation_broker.engine: local`), and one at a time under `slots`. Epic finishes, batch
merges, unions, the push hook and the release runs take nothing at this column.

Do not add `finish` until the Amendment PE.5 bar is met. To roll back, remove it: the next read
has the effect. It needs readers on 0.54.24 or newer: an older `bh` that reads `finish` stops
with a `ConfigError` on almost every command, `bh config set` included: a value in a host config
takes a hand edit to remove, a fleet value an upgraded publisher or host.

### Sending the merged tree's runs at submit (`predispatch`)

Off by default (step 2b). With `predispatch: true` beside `finish` in `accept_at` (per entry: only
keys routed to an entry that has it are sent), a passing
`bh work submit` of a leaf bead builds the merge of its tip onto the integration branch and sends
the keys that tree has no proof of, without waiting. A conflict, no network or an entry at its job
limit sends nothing, and submit still succeeds. `bh work merge` waits for a run of the tree it
will write before it takes the merge slot, at most `merge_wait_seconds` in all. A run of another
tree, a bounce, an abandon and a resubmit cancel the run. The prediction is never proof: only a
verified result for the tree that lands counts. The network calls of a send share 30 seconds of
the submit. A red a cancelled run had already finished is
still recorded by the next ledger pass, and a finished run that cannot be downloaded is kept for a
later one. To roll back, remove `predispatch`, or `predispatch` and
`finish` together: `predispatch` without `finish` makes the whole trust section refuse.

## `bh doctor`

`bh doctor` has a `# Validation routing` section (`validation_routing` in `bh doctor --json`). It
is silent when nothing is configured. It shows:

- each scope's effective routing table, in priority order, with the trust entry beside every
  remote entry: mode, `accept_at`, `accept_keys`, how many validator digests, and whether the
  pinned trusted root is installed on this host;
- every refusal the router and the seam would act on, including a key an enabled `gh-actions`
  entry shards (`shards` above 1) that the hive cannot shard: its `attest-<key>` recipe, in the
  justfile at the tip of the hive's integration branch, does not expand to exactly one
  `scripts/pytest_with_report.py` line. That entry would refuse every gate of the hive.
  `bh config validate` reports the same problem and exits 1;
- every **inert note**: a trust name no routing entry of that hive carries, and an `accept`-mode
  remote entry in a hive whose `work.landing` is `pr` or whose `work.validation` is `loose`
  (operator decision OD1: inert, not refused);
- two warnings: a `candidate-ref` entry not named `gh-actions` (known limit 1 below) and an
  entry with a `token_ref` (known limit 5);
- the shadow agreement report of each hive that has trust reports;
- each hive's last capacity skip per entry, one line each, as the router recorded it in the
  route ledger (`<git-private>/validation/routes/.capacity-skips.json`), for example
  `last capacity skip, github/o/r: gh-actions: at capacity 17/17 (the key needs 3) (key unit,
  2026-12-15T04:01:00+00:00)`. N/M is the jobs in flight on the entry and its `max_parallel`
  (`max_queued` for a `local` entry). In `bh doctor --json` it is
  `.validation_routing.capacity_skips`.

The section reads config and local files and opens no connection. It starts no validation run.
For the shardability check only, when an entry shards a key, it reads the justfile with
`git show <integration branch>:justfile` in the hive's checkout and lists each `attest-<key>`
recipe with `just --dry-run` from a scratch copy; a dry run prints commands and runs none. When
this host has no checkout of the hive, no justfile on that branch, or no `just`, the check is
skipped and the gate still refuses at use. `bh doctor` as a whole is slow on a large host, so read
the section from `bh doctor --json`:

```sh
bh doctor --json | jq '.validation_routing'
```

## The shadow agreement report

A `shadow` run is verified against every check and recorded, and the local run still happens. The
report pairs what the remote said with what the **executed** local run said for the same tree and
command. The definitions below are the whole contract; nothing else feeds a count.

**Sources.** Trust reports under `<git-private>/validation/trust-reports/<tree>/<cmd_hash>/`,
written by the seam for each returned shadow run; the shard records under
`validation/advisory/<tree>/` (each carries `backend_name`); and the hive's local run manifests
under `validation/runs/`.

**A clean report** passes every check except the three that only say whether the operator has
opted the key in: `mode`, `accept-at` and `accept-keys`. A key cannot be listed in
`accept_keys` before its agreement is shown, so those three are not held against the verdict. It
is a **verified green**: the signed outcome is `pass`, exit 0, with no problems. Of the three
excluded checks, `mode` is the entry's own switch; `accept-at` and `accept-keys` are the two extra
policy checks that a clean report also leaves out.

**The remote result** of a report:

- `green`: the report is clean.
- `red`: the report is not clean, and a stored shard record of the same tree, key and entry name
  has outcome `fail`. That stored red comes from a shard record that candidate code can forge, so
  it can only inflate `agree` on a tree that is locally red; it can never create a contradicted
  green.
- `unverified`: anything else (an unsigned run, a failed pin, an unfenced run, an `error` or
  `vacuous` outcome). It counts for nothing, and the report names the first failed check.

**The local result** of a (tree, `cmd_hash`) is the newest **executed** completed run: `green` for
a qualifying green, `red` for a red whose reason is not an infrastructure one, otherwise none. A
carried verdict is not a run and is never read. A reused verdict is not a run. An imported legacy
run is skipped. A run whose verdict is `none` is no result.

**A pair** is the newest report per (entry, tree, `cmd_hash`, key), with this status:

| Status | Meaning |
|---|---|
| `agree` | remote green and local green, or remote red and local red |
| `contradicted_green` | remote **green** and local **red**: the remote said yes where the executed local run said no. This is the status that stops a key moving to `accept`. A flaky local test counts; fix the flake |
| `disagree` | remote red and local green (the remote was stricter). Not a contradicted green |
| `unverified` | the remote result is unverified: no verdict either way |
| `pending` | the remote result is green or red, and no executed local verdict exists yet for the tree and command |

Files that do not parse, or whose own fields disagree with their path, are skipped and counted as
`skipped`. A run the seam accepted is an attested record, not a trust report, and is not a pair:
nothing ran locally for it.

```text
shadow agreement, github/beadhive/beadhive (3 pair(s), 0 unreadable)
  gh-actions/docs: agree 2, disagree 0, contradicted green 1, unverified 0, pending 0
  ✗ contradicted green: gh-actions/docs tree aaaaaaaaaaaa cmd_hash 0000000000000000
```

The report states counts. For stage 1 it does not state a bar; how many agreeing pairs to wait for
is the operator's call (the [accept runbook](runbooks/validation-accept.md) suggests one).

**The `finish-exact` bar (S1-S8).** When a hive has `finish-exact` evidence (a shadow finish's
record under `validation/finish-exact/`, or a `finish-exact` trust report), the section also
prints the bar of the trust ADR's Amendment S1B (1b.6): each row S1 to S8 with its count, its
threshold and `met` or `not met`; S3, S4 and S6 per key; and the informational p50 and p90
candidate-to-verdict wall time and the stale share. The pairing, the reset rule for a contradicted
green, the "no completed run" finishes and the stale finishes with no executed pair are in the
[finish-exact runbook](runbooks/finish-exact.md). With no `finish-exact` evidence the section is
the one above, unchanged. In `bh doctor --json` the bar is `.validation_routing.shadow[].bar`.

```text
    finish-exact shadow bar (S1-S8; the operator decides, the report only counts)
      S1 stage 1 in accept at submit first: 19 (threshold >= 14 days and 0 contradicted greens): met
      S2 completed finish-exact shadows in a row: 2 (threshold >= 20): not met
        ✗ reset by contradicted green: stateful (epic bh-e2, M 0000000003f2)
      S4 agreeing pairs per key to be listed in accept_keys: 0 (threshold >= 1 key meeting its per-key threshold): not met
        S4 stateful: 20 (threshold >= 100 total, >= 20 at finish-exact): not met; 20 total, 20 at finish-exact (executed local runs only)
```

`bh doctor` also notes, as `• inert:`, a `finish-exact` listed by a trust entry in a hive that can
never use it: `work.landing` not `local`, `work.validation` not `relaxed`, or
`work.integration.mode` `shared` (F5). It is never a refusal.

## Which bd the runners use

A `gh-actions` runner and this host can validate the same key on different bd versions.

| Where a key runs | bd | Why |
|---|---|---|
| `validate-dispatch.yml` (phase 2): every shard and collect job | **1.3.4** | `validate-setup` installs `[tools.bd]` from the **validator's** (`tooling`) `scripts/toolchain.toml` |
| `validate.yml` (phase 1) | **1.3.4** | the same action, from the candidate's `scripts/toolchain.toml` |
| `local` (this host) | the `bd` on `PATH` | 1.4.0 on the factory since the 2026-12-18 cutover; 1.3.4 on a stable-channel host |

The runners never install `[tools.bd-test]`, so they move to bd 1.4.x only when `[tools.bd]` does
(with the stable channel, bh-or9z8t.3). Measured on 2026-12-20: every job of run `50584719763`
(the integration, stateful, root-composition and rust shards and both collect jobs) printed
`bd 1.3.4: bd version 1.3.4 (7ef2fd05e)` in its `validate-setup` step.

So a remote verdict and a local one for the same tree can come from different bd versions. The
real-bd tests are green on both: where bd 1.3.4 and 1.4.0 behave differently, a test gates on the
measured bd version and asserts each version's behaviour; it never loosens an assertion
(bh-6thfou). To run them on each bd by hand: `just test-bd-next all all` runs them on the bd
1.4.2 test binary, and `just test-bd-next all all 4 production`, with the bd 1.3.4 pin first on
`PATH`, runs them on 1.3.4. The stateful lane takes the bd from `BH_TEST_BD`
(`BH_TEST_BD=<bd> just attest-stateful`). The two tests that need both bds at once
(`tests/test_bd_floor_real_store_int.py` and the v66 migration in `tests/test_fence_v74_int.py`)
skip in both lanes; they run with the bd 1.3.4 pin first on `PATH`, `BH_TEST_BD` unset and the
1.4.2 test binary in its own prefix.

## Known limits

These are properties of the code as it stands. None is hidden by the report.

1. **A phase-1 entry must be named `gh-actions`.** The phase-1 workflow (`validate.yml`, a
   `candidate-ref` entry) writes its verdicts with backend `gh-actions`. The router compares that
   name with the entry that sent the request. If a `candidate-ref` entry has any other name, its
   verdicts are refused and the key runs locally (fails closed). `bh doctor` warns about such an
   entry. The phase-2 workflow (`validate-dispatch.yml`) passes the entry's name as `--backend`
   to its verdict and collect steps, so a `main-with-input` entry can have any name. That needs
   the workflow on the default branch to include the change. Its validator digest changed with
   it (see the [allow-list runbook](runbooks/validator-digest-allow-list.md)).
2. **Phase-2 wrapper pushes carry `[skip ci]`.** The pushed wrapper commit's message says
   `[skip ci]` so the push does not also start the phase-1 `validate` workflow and run the
   request twice.
3. **Gate runs and shadows are kept apart.** A shadow's wrapper goes under
   `<ref_prefix>shadow/`, and its phase-2 dispatch sends `purpose=shadow`. The phase-2 workflow's
   concurrency group is `bh-validate-dispatch-<purpose>-<entry>-<bead>` with
   `cancel-in-progress`. A gate run and a shadow of one bead therefore never cancel or overwrite
   each other, and neither do one bead's gate runs on two entries. A newer dispatch with the
   same bead, entry and purpose still replaces the older one. A gate dispatch does not send
   `purpose`; the input defaults to `gate`, so an older workflow still accepts it. An older
   workflow refuses a shadow dispatch, and that shadow is not sent. A shadow of a tree already
   in flight on that entry is not sent twice.
4. **Trust is global-layer only.** `work.validation_trust` in a hive or host layer is refused.
   The trusted root is `<bh home>/validation/trusted-roots/<sha256>.jsonl` on each host that
   verifies, and is installed by the operator.
5. **A `token_ref` entry probes unhealthy.** fnox resolution is not wired for routed entries yet,
   so an entry with `token_ref` is skipped by the router. Use `gh`'s own auth.
6. **Everything is off by default.** `work.validation_routing.enabled` and every trust entry's
   `mode` start off. Once routing is enabled, `advisory_shadow` defaults to `true`, so a stopped
   remote entry still receives an advisory copy until you set it `false`.

7. **The fence proof decides the `fence` check, and the validator writes it.** The runner from
   the validator's checkout runs every command of a key (its recipe's dry run included) inside
   its own fence, built from the validator's copies of the isolation port and profiles. That
   fence runs the four checks first and writes the proof to a path the candidate cannot see; the
   verdict step reads it from there. The candidate's environment never names a proof, and the
   fence hides every host socket under `/run`, the user's session bus included (bh-08gx1e).
   A shard is `fenced` only when the proof says so, names a mechanism and has all
   four checks true. A missing, malformed or weaker proof is `unfenced`. The keys the workflow
   lists in `FENCE_NOT_APPLICABLE_KEYS` (docs, unit, architecture-contracts, rust) run without
   the fence and record `not-applicable` whatever their job writes; no other key can. The
   attestation relays the shard states and reports `mixed` when they disagree. The `fence`
   check passes only for `fenced` under `fence_mechanisms`, or for
   `not-applicable` on a key listed in `fence_exempt_keys`; an unfenced or mixed key stays
   `unverified` and cannot be accepted. Do not weaken `fence_mechanisms` to get a green.
8. **Ingest happens at the start of the next routed gate.** A shadow is never waited on. Its run
   is read, and its trust report written, by the orphan pass that opens a routed gate (any
   `bh work submit` or `merge` that runs keys under `work.gate.model: keys` with routing on).
   Nothing ingests on its own, and `bh doctor` does not.
9. **Routed entries carry the advisory lane's bounds and prune.** A `gh-actions` entry has
   `prune_interval_hours` (24), `git_timeout_seconds` (60), `push_timeout_seconds` (300) and
   `gh_timeout_seconds` (120), the same names and defaults as `work.validation_remote`. Each git
   call, git push or fetch and `gh` call is bounded by them, and a timeout is a failed call. A
   routed gate prunes the entry's validate refs older than `prune_after_days`, at most once per
   `prune_interval_hours` per host (a failure is a warning, and the gate carries on).
   `prune_after_days` (the largest across the entries) also sets how long the route ledger keeps a
   request whose run never finishes.
   Only a request that can still hold a runner counts against `max_parallel`: an open one, or a
   released one whose run was observed and not cancelled. A released phase-2 dispatch whose run
   was never observed counts for nothing, and the orphan pass looks it up once by its
   correlation id after its dispatch window (the dispatch's own lookup time plus 10 minutes): a
   run found is ingested once it finishes; no run found and the request is retired from the
   ledger, with the reason, instead of waiting for `prune_after_days`.

   **The post-dispatch lookup budget.** After a phase-2 dispatch, finding the run (`gh run list`
   when gh printed no URL) and reading it back (`gh run view`) each make up to 40 reads 3 s apart
   (`DispatchLookup`, about 2 minutes of waiting), because GitHub can lag tens of seconds before it
   lists a dispatched run. A read that answers HTTP 404 (run not visible yet), shows GitHub's
   default title or has no attempt yet is re-read; any other gh error is raised on the first read,
   and a run that is another id, workflow, event or branch is refused. A run never seen in the
   budget is `RemoteRunUnobserved`. The routing entry's `dispatch_lookup_attempts` (default `40`,
   `1`..`200`) and `dispatch_lookup_delay_seconds` (default `3.0`, `0`..`60`) set the budget; an
   out-of-range value is refused by `bh config validate` and `bh doctor`. `gh_timeout_seconds`
   bounds one gh call only.

   **A run still in GitHub's queue is waited on, not refused (bh-1ny163).** GitHub evaluates the
   workflow's `run-name` only when a run starts, so a queued run shows the workflow's name
   (`validate-dispatch`) as its title. A read of the run gh printed that is every field of the
   dispatched run but the title, with that default title and a not-started status, ends the
   lookup at once: the run is pinned and the gate waits on it in its normal poll loop (at most
   15 s apart at `release-exact`). Each poll proves the title once the run starts; a run that
   starts under another correlation id (a foreign run) is refused then, never cancelled, and the
   ledger forgets its run id. A run that has started but still shows the default title is polled
   as running for a grace equal to the lookup budget (`dispatch_lookup_attempts` x
   `dispatch_lookup_delay_seconds`, 2 min by default, on the backend's clock, from the poll that
   first sees it so) and refused the same way if its own title has not appeared by then
   (bh-8bqi9a); a completed run under the default title is refused at once. Any other title is
   still re-read and refused within the lookup budget, as before. The wait in the queue is
   bounded by the entry's
   `queue_timeout` (default `60m`, wall-clock from the dispatch); the run's `timeout` counts from
   when a poll first sees it started. Past `queue_timeout` the gate names the run id and the
   elapsed time and runs the keys locally; at `release-exact` the run is not cancelled but left
   running (released `abandoned`, so the orphan pass never cancels it) and recorded for a later
   re-observe by run id (see [RELEASE-BUMP.md](RELEASE-BUMP.md)). A re-observe polls each
   recorded run once; a run not complete yet, or whose poll or result download fails, stays
   recorded for the next re-observe (bh-8bqi9a).

   **Worst-case wait per boundary (bh-8bqi9a).** Because `timeout` counts from the run's start,
   not from the dispatch, one remote gate run can hold its gate for up to `queue_timeout` +
   `timeout`: 2 h with the defaults. Neither bound is capped further; lower them on the entry to
   shorten the wait. Per boundary, with the defaults:

   | Boundary | Who waits | Worst case before the key's local run | Past the bound |
   |---|---|---|---|
   | `submit`, `merge`, `finish-exact` | the gate (`bh work submit` / `merge` / `finish`) | dispatch lookup (~2 min) + `queue_timeout` + `timeout` = ~2 h 2 min | run cancelled; the key runs locally |
   | `release-exact` (B's run, `just remote-attest`) | the detached run `just bump` starts | the same ~2 h 2 min | past `queue_timeout`: left running, recorded for a re-observe; past `timeout`: cancelled; no local run here |
   | `just release` step 2 (`release_push_gate.py prepare`) | the release, before the push | the slowest step-2 entry's `queue_timeout` + `timeout` + 10 min margin = 2 h 10 min, counted from `prepare`'s start (`--timeout` overrides; 60 min when the bound cannot be read) | one re-observe of a recorded run, then the unproven keys run locally |
   | re-observe (`scripts/release_attest_remote.py --run-id`) | the caller | one poll and, for a completed run, its result download; never a wait | the run stays recorded |

   Each bound is read at a poll, so add one poll gap (at most 60 s, 15 s at `release-exact`). A
   run that GitHub never lists is given up after 5 min (`find_within`) instead, and the title
   grace of a run started under the default title runs inside its `timeout`, adding nothing.
10. **A timed-out phase-2 dispatch is treated as refused.** A `gh workflow run` that exceeds the
    120 s bound returns exit 124, so the router treats the dispatch as a failure before
    execution: it deletes the validate ref and routes the key again. If GitHub had already
    accepted the dispatch, that run is left behind as an orphan that nothing records.
11. **The rust key runs as five parallel legs on GitHub, and its compile cache is opt-in and
    never counts.** The phase-2 workflow lists `rust:5` in `LEG_KEYS` (bh-b0sb1d). The rust
    key's leaves (fmt, clippy, test, the bd /v0 client check, deny: the `just <leaf>` lines of
    `attest-rust`) each run on their own runner, and a `legs-verdict` job that runs no candidate
    code folds them into the key's one verdict, `verdict-rust-1-of-1`. The key still has one
    verdict and one attestation. A leg that fails makes the key fail, and a missing or
    inconsistent leg makes it `error`. A leg-split key must stay unsharded: a request that
    shards `rust` (a routing entry with `shards` above 1 for it) is refused at plan time. The
    legs' compile cache is off unless the repository variable `BH_VALIDATE_LEG_CACHE` is `on`.
    Its key is exact (the toolchain and `Cargo.lock` digests, the leg, the runner), with no
    prefix fallback. Every dispatch runs on the default branch and shares its cache scope, so a
    key cannot keep one candidate's entries from another. A leg that restored records
    `restore-unverified`, and the `cache` check counts only `none`. A leg never saves: the
    workflow declares `cache-mode: read`, so no job's token can write the default branch's cache
    scope, the candidate's own code included (bh-jai6x3; the
    [cache-mode probe](runbooks/cache-mode-probe.md) tests that GitHub refuses a direct save).
    A miss runs cold and records `none`; a restore makes the rust run faster and advisory.
    The seed workflow (`validate-seed.yml`, bh-17yfzl; [runbook](runbooks/validate-seed.md)) is
    the one workflow that may save: dispatched on `main` after each release push, it builds the
    legs' cache from `main`'s tree and signs a manifest of its content digest under
    `seed_identity` (trust ADR Amendment LC, LC.1). When the trust entry pins `seed_identity`
    and `trusted_root_sha256`, the client sends both with the dispatch and each leg, from the
    tooling checkout and before anything is restored, verifies the seed of its exact key
    (`scripts/validate_leg_seed.py`: the pinned root, `seed_identity` on `refs/heads/main`, and
    that the one cache entry under the key is the one that seed run saved), restores it, and
    recomputes the content digest straight after the restore (LC.2, bh-envkyx). A match records
    `restore-verified` with the manifest's sha256, which the `cache` check counts while the entry
    pins `seed_identity`; anything else wipes the cache paths and runs cold, `none`, never red.
    `save` and `restore-unverified` stay advisory (LC.3). Without `seed_identity` the legs are
    as described above, and removing it is the rollback (LC.5).
    Every validator change here rotates the validator digest (see the
    [allow-list runbook](runbooks/validator-digest-allow-list.md)).

## What is not available

Stage 1b, an exact-tree finish onto `main` that may accept a `gh-actions` attestation, is an
**Accepted** (2026-12-14) amendment to the trust ADR
([the amendment](design/remote-verdict-trust-adr.md#amendment-s1b-accepted-2026-12-14--stage-1b-an-exact-tree-finish-onto-main)).
The column, its config (`accept_at` and `shadow_at` may list `finish-exact`), the
trust seam's checks for it (F1, F2 and F5, and the shadow evaluation) and the finish path itself
exist, and all of it is off until a global trust entry lists `finish-exact`. With it listed nowhere,
`bh work finish` is unchanged. Nothing else on this page, and none of the runbooks, applies to it.

When a trust entry does list it, a top-level `bh work finish` on a hive that lands locally, under
`work.validation: relaxed`, with no shared land and no validation override, builds the candidate
M: the `--no-ff` merge of the container onto the current `main`, in a scratch worktree, with the
land's own merge command. A temporary ref, `refs/bh/finish-exact/<epic>`, keeps M reachable.

- **`shadow_at`.** The finish sends M as a `shadow` request and does not wait for it. Its local
  side is unchanged. It then records whether the tree its land wrote equals M's tree, under the
  hive's `<git-private>/validation/finish-exact/`.
- **`accept_at`.** The finish validates M's tree first: routed keys run as M, and the other keys
  run locally from a checkout of M. Under the merge slot it checks that `main` and the container
  have not moved, re-verifies every green key with the config re-read, and lands M with
  `git update-ref refs/heads/main M P` and a two-tree `git read-tree` in the clone that has `main`
  checked out. It skips the `postland` re-validation, because the landed tree is the validated
  one. Anything that moved or failed falls back to today's finish.

Adding the column to `shadow_at`, reading the bar, moving it to `accept_at` (the operator's
decision, per key) and rolling back are in the [finish-exact runbook](runbooks/finish-exact.md).

**The `release-exact` bar (X1-X10).** When a hive has `release-exact` evidence (a `release-exact`
trust report, or an accepted attested record at that column), the section also prints the bar of
the trust ADR's Amendment RX (RX.8): each row X1 to X10 with its count, its threshold and `met` or
`not met`, X3, X4, X5 and X10 per key, and the ingest lag. A carried verdict never pairs. In
`bh doctor --json` it is `.validation_routing.shadow[].release_bar`. With no `release-exact`
evidence the section is unchanged. Adding the column to `shadow_at`, reading the bar, moving it to
`accept_at` (the operator's decision, per key) and rolling back are in the
[release-exact runbook](runbooks/release-exact.md).
