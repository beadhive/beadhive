# Spike `bh-9ch7do` — can docs, packages, bd-cli, hq-storage and demos run as accepted GHA keys?

**Bead:** `bh-9ch7do` · **Seat:** `dev/keys` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-1ln07x`, the decision bead of epic `bh-ozhgz0` (retire the home-grown
isolation fence), seeded by `bh-6kgf7j` direction A

## Question

Five attest keys still run on `factory-local` for hive `bh`: `docs`, `packages`, `bd-cli`,
`hq-storage` and `demos`. Can each run on the `gh-actions` backend (phase 2,
`validate-dispatch.yml`) with a verdict the factory's trust seam accepts at `submit`, `merge` and
`finish`, so that a normal landing runs no gated key under the fence on the factory? And what
does each key cost in wall time?

Not asked: changing fleet or hive config (the operator publishes it), changing the fence, or
changing product code. The routing change is drafted and proven here, not published.

## Method

1. **Recipes and the validator's plan.** Read each `just attest-<key>` recipe and its leaves
   (`just --show`), and `validate-dispatch.yml` (`FENCE_NOT_APPLICABLE_KEYS`, `LEG_KEYS`, the
   `shard` / `shard-unfenced` split), `.github/actions/validate-setup/action.yml` and trust ADR
   section 7 with Amendment F1 (`docs/design/remote-verdict-trust-adr.md`).
2. **Live config, read only.** `bh config get hives.bh.work.validation_routing`,
   `bh config get work.validation_trust` and `bh config get hives.bh.work.gate`. Saved as
   `docs/spikes/artifacts/bh-9ch7do/current-routing.json`.
3. **Two real phase-2 runs.** The GH1 procedure (`docs/runbooks/gh1-validate-dispatch.md`):
   `scripts/gh1_push_wrapper.py` pushed one wrapper W (C = `93778bd67`, this bead's base, plus
   a request for the five keys, one shard each) to `refs/heads/bh/validate/bh-9ch7do-93778bd6767c`.
   `gh workflow run validate-dispatch.yml --ref main` then ran it twice with `sign=true` and a
   fresh correlation id each time: runs
   [51155224238](https://github.com/beadhive/beadhive/actions/runs/51155224238) and
   [51156215522](https://github.com/beadhive/beadhive/actions/runs/51156215522). The validator
   is `origin/main` `35a2c4959`, whose digest `656b1418…` is in `validator_digests`. Nothing
   ingested these runs: no route ledger entry, no attested record, no trust report was written.
   The ref was deleted after both runs were read, and `git ls-remote origin` shows no ref
   naming the bead.
4. **Acceptance, with the factory's own code.** `evaluate_run.py` runs what the router runs
   when a gate run completes (`ValidationRouter._completed`): the production backend
   (`routed_gh_backend`) fetches the shard verdicts and each key's signed attestation and bundle,
   `aggregate_key` folds the shards, and `trust_policy_for_hive` (`record=False`) evaluates every
   check at each column, with `cmd_hash` taken from the local catalog. It ran once against the
   live config and once with the draft routing swapped in in memory. Output:
   `results/run{1,2}-trust-*.json`, printed output in `results/printouts.json`. Run ids,
   correlation ids, W and C are in `results/runs.json`.
5. **Local wall time, from the factory's own gates.** `local_runs.py` reads every local run
   manifest (`.git/bh/validation/runs/*/manifest.json`) since 2026-12-15 and reports completed
   green runs of each `just attest-<key>` by phase: count, p50, p90 and peak memory. Output:
   `results/local-runs-since-1215.json`. No key was re-run locally for this spike, so the local
   and remote numbers are not from the same tree.
6. **The draft, proven offline.** `prove_routing.py` deep-copies the loaded config, swaps hive
   `bh`'s `work.validation_routing` for a draft in memory, and runs the functions that refuse a
   routing config: those behind `bh config validate` (`validate_config`,
   `validation_routing_problems`, `validation_routing_shard_problems`), `bh doctor`'s routing
   section (`_validate_trigger_problems` and the notes), and the gate's own refusal
   (`routing_table`, `table.problems` and the router's `static_problems` for every phase's
   profile keys at every column the phase can reach). It also walks each phase's keys through
   `_ineligible` in gate order and charges `jobs_for` against `max_parallel`, as `_place_all`
   and `_at_capacity` do. Three drafts were checked; their printed outputs are in
   `results/printouts.json` (`prove-*`), with full results in `results/prove-*.json`.
7. **Hygiene.** No container was started. Scratch (downloads, dry-run copies) lived in
   `/home/bees/scratch/bh-9ch7do` on disk, not `/tmp`. No config was written and no slot
   override was set.

## Evidence

1. **Recipes.** `attest-docs` is `just lint-md` (`markdownlint-cli2`); it has no
   `scripts/isolate` line, so it runs unfenced on the factory today. `attest-packages`,
   `attest-bd-cli`, `attest-hq-storage` and `attest-demos` each run their test, sync, build and
   demo lines through `./scripts/isolate --profile gate` (justfile `packages-check`,
   `beads-client-check`, `bd-cli-check`, `hq-storage-check`, `demo-local-loop`,
   `demo-live-ingress`). These four are the keys that run under the fence locally. `packages`
   expands to two `scripts/pytest_with_report.py` lines, so it cannot be sharded. Of the five,
   only `bd-cli` and `hq-storage` could be.
2. **The validator's plan.** `FENCE_NOT_APPLICABLE_KEYS` is
   `architecture-contracts docs rust unit` (`validate-dispatch.yml:198`). So `docs` runs in
   `shard-unfenced` and is capped at `not-applicable`. The other four run in the fenced `shard`
   job, inside the validator's bwrap fence, which has no network
   (trust ADR section 7, F1). `validate-setup` installs bd, dolt, markdownlint (Node 22) and a
   warm uv cache for the `--offline` package legs. Nothing these keys need is missing.
3. **Live trust is already sufficient.** `work.validation_trust.gh-actions` has `mode: accept`,
   `accept_at: [submit, merge, finish-exact, release-exact]`, `accept_keys` naming all five keys,
   `fence_exempt_keys: [docs, rust]` and `fence_mechanisms: [sysctl]`. The live routing
   `accepts.keys` is `[stateful, integration, root-composition, rust]`. Routing is the only thing
   that keeps the five keys on `factory-local`: the router never sends them to `gh-actions`.
4. **Both runs passed every key.** Fences: `docs` `not-applicable`; `packages`, `bd-cli`,
   `hq-storage` and `demos` `fenced` by `sysctl`. JUnit: `packages` 2559 tests (45 skipped),
   `bd-cli` 86 (0), `hq-storage` 274 (5). `docs` and `demos` expect no JUnit report. Each signed
   `cmd_hash` equals the local catalog's (`results/run1-trust-draft.json`). `demos` passed inside
   the closed fence, so neither demo needs the network.
5. **Accepted at `submit` and `merge`, both runs, live config and draft alike.** For every key
   at both columns all 19 checks hold: signed, trusted root, verified, run and request binding,
   green, shards, shard verdicts, junit, fence, cache, runner, mode, accept-at, accept-keys,
   local-landing (`results/printouts.json`: `run1-trust-live`, `run1-trust-draft`,
   `run2-trust-draft`).
6. **`finish-exact` and `release-exact`.** For these runs exactly one check fails at those two
   columns: `candidate` (S1B.F1), "no route ledger entry facts for the run". That is expected,
   because the run was dispatched for C rather than for a finish's M or a release's R. Every
   other check passes, `finish-landing` (F5) included. Production records show the column
   itself works for these keys: the attested store holds `finish-exact` records for `packages`,
   `bd-cli` and `hq-storage` from run 49759545432 (2026-12-16, `bh-tlbuoo`), all 21 checks
   true and fence `fenced by sysctl`. `bh-923n9y` describes the same finish: "stateful,
   root-composition, packages, bd-cli and hq-storage were accepted remotely". After that,
   routing was narrowed to the heavy keys ("the interim routing (2026-12-16) routes only
   stateful, integration and root-composition", `bh-923n9y`). `demos` is in no `finish` profile
   (`molecule: inner`), so it runs only at `release` and `push-main`. No `release-exact`
   acceptance of `demos` has been observed (unmeasured).
7. **Wall time.** Remote: each run's created-to-completed wall was 180 s and 163 s for all five
   keys in parallel (`results/printouts.json`: `run-timings`, from `results/run-<id>.json`).
   Per job, about 25 to 50 s of each is `validate-setup`. Local: the factory's gates since
   2026-12-15, all phases (`results/local-runs-since-1215.json`). A local gate starts its keys
   in parallel: `bh-b7lqh1`'s check started all six fast keys at 19:00:23 and finished at
   19:01:38 (75 s).

   | Key | Local p50 / p90 (n) | Local peak RSS p50 | GHA job (run 1 / run 2) | of which the key step |
   |---|---|---|---|---|
   | `docs` | 25 s / 31 s (327) | 0.3 GB | 48 s / 60 s | 9 s / 10 s |
   | `packages` | 72 s / 91 s (192) | 1.0 GB | 97 s / 105 s | 55 s / 54 s |
   | `bd-cli` | 55 s / 64 s (186) | 1.2 GB (max 2.2) | 102 s / 76 s | 38 s / 41 s |
   | `hq-storage` | 32 s / 39 s (184) | 0.5 GB (max 1.0) | 63 s / 64 s | 13 s / 14 s |
   | `demos` | 193 s / 212 s (24, release only) | 0.5 GB | 140 s / 117 s | 92 s / 73 s |

   A routed gate also waits for the dispatch lookup and the router's poll gap (up to 60 s at
   `submit` and `merge`; `VALIDATION-ROUTING.md` limit 9). Neither was measured here, because
   these runs were dispatched by hand. On public `beadhive/beadhive`, standard runners cost no
   billed minutes.
8. **Where the four fenced keys ran locally** (since 2026-12-15): `packages` 192 times (check
   130, submit 19, molecule 28, postland 3, release 11); `bd-cli` 186; `hq-storage` 184;
   `demos` 24 (release only). The `molecule` runs are `finish-exact` M checkouts
   (`refs/bh/finish-exact/<epic>`), and the release runs are the bump trees. `check` maps to the
   `submit` column (`landing_boundary` row 3) and is routed (`selective_validation.py`,
   `routed=True`), so under the draft `bh work check` dispatches these keys too.
9. **The draft passes every gate-time check.** Draft (`draft-routing.json`): the live table
   with `packages`, `bd-cli`, `hq-storage` and `demos` added to `gh-actions` `accepts.keys`.
   Against the live config it adds 0 schema problems, 0 routing problems, 0 shard problems,
   0 trigger problems, 0 table problems and 0 `static_problems`
   (`results/printouts.json`: `prove-draft-routing`, exit 0). The only doctor notes are the
   existing `orca` inert notes. The same holds with `docs` added too (`draft-routing-5keys.json`). Placement
   moves: at `check`, `submit` and `merge`, `packages`, `bd-cli` and `hq-storage` go to
   `gh-actions`. At `finish-exact` the same three move (9 jobs become 12). At `release-exact`,
   `demos` moves as well. `union`, `postland`, `molecule` and `finish` cannot accept, so every key
   at those columns stays local, as today.
10. **Capacity.** The checker refuses `max_parallel` above 20, GitHub Free's account-wide
    limit (`draft-routing-5keys-maxpar24.json`: "Input should be less than or equal to 20").
    The org's plan is `free` (`gh api orgs/beadhive`). The router charges `shards + 1` jobs per
    sharded key, else 1 (`jobs_for`), in catalog order. A cold `release-exact` (every key
    pending, nothing else in flight) charges 18 jobs today. Under the draft it would need 22, so
    the last keys in catalog order fall to `factory-local` by capacity: `demos` and `rust` (with
    `docs` also routed: `hq-storage`, `demos` and `rust`). A typical release, where the light
    keys carry and stateful, integration, root-composition, rust and demos are pending, charges
    19 and fits. Replaying the last 7.8 days of gates that ran any of the four keys (213 gates,
    176 of them with three keys) as 240 s remote runs peaks at 9 concurrent jobs from these
    gates alone. Those jobs compete with the heavy keys for the same 20. This is the pool
    contention `bh-cl7bri` describes: small keys can fill the pool, so a long key falls through
    to `factory-local`, where it runs fenced.
11. **What still runs fenced on the factory with every key routed.**
    - **The stateful probe.** `just stateful-probe` runs `./scripts/isolate --profile gate` and
      is never routed (`selective_validation.py`: `local_only.add(stateful_probe.PROBE_KEY)`).
      It ran 35 times since 2026-12-15 (check 19, submit 16), p50 48 s, p90 61 s.
    - **Fallbacks.** A decided remote red reruns the key locally (`on_remote_red` defaults to
      `local`). An unhealthy, refused, timed-out or over-capacity remote does the same.
    - **Columns that never accept:** `union`, `postland` and `molecule` (nested containers), and
      the plain `finish` a failed `finish-exact` falls back to. The manifests show these local
      runs after a stateful red at `finish-exact` (for example `bh-0c2k1i` and `bh-vlre2x` on
      2026-12-22).
12. **Keys outside the five.** `unit` and `architecture-contracts` run locally without the
    fence (their recipes have no `isolate` line) and are not in `accept_keys`. They do not bear
    on this question.
13. **bd on the runners is 1.3.4; the factory has 1.4.0** (`VALIDATION-ROUTING.md`, "Which bd
    the runners use"). A remote verdict of a key that calls real bd comes from the older bd.
    This is not new: the routed heavy keys already work this way.

### Outcome table

| Key | Runs on GHA | Fence state on GHA | Accepted at submit / merge / finish | Wall: GHA job vs local p50 | Missing setup |
|---|---|---|---|---|---|
| `docs` | yes (2/2) | `not-applicable` (validator's list; exempt by `fence_exempt_keys`) | submit **y**, merge **y**: every check. finish-exact: every check but F1 `candidate`, which needs the router's M dispatch. Not routed today, and needs no fence locally | 48-60 s vs 25 s | none |
| `packages` | yes (2/2) | `fenced` (`sysctl`) | submit **y**, merge **y**. finish-exact **y** in production (run 49759545432, 2026-12-16) | 97-105 s vs 72 s | none (warm offline uv cache already in `validate-setup`) |
| `bd-cli` | yes (2/2) | `fenced` (`sysctl`) | submit **y**, merge **y**. finish-exact **y** in production (same run) | 76-102 s vs 55 s | none |
| `hq-storage` | yes (2/2) | `fenced` (`sysctl`) | submit **y**, merge **y**. finish-exact **y** in production (same run) | 63-64 s vs 32 s | none (bd and dolt installed) |
| `demos` | yes (2/2) | `fenced` (`sysctl`) | submit **y**, merge **y**. Never runs at finish (not in `inner`). release-exact: every check but F1; no production acceptance observed | 117-140 s vs 193 s | none (both demos pass with no network) |

"Accepted" means the trust seam's `evaluate` returned an accepted report. The finish column is
`finish-exact`. The plain `finish` column never accepts a remote verdict, by design.

## Verdict — **GO** (partial)

All five keys run on GHA and are accepted at `submit` and `merge`. The trust entry already
allows them; only `hives.bh.work.validation_routing` `accepts.keys` keeps them local. The
enabler is a one-entry routing change, drafted and proven against every gate-time check
(Evidence 9).

The GO is partial for two reasons:

- **`docs` should stay local.** It runs without the fence on the factory, so routing it does
  nothing for the fence goal. It takes 25 s locally against a 48-60 s remote job, and it would
  take one of the 20 runner slots at every check and submit.
- **Routing the keys does not, by itself, give "no fenced key on the factory".** The stateful
  probe always runs fenced locally. Any remote red, timeout or capacity overflow falls back to
  a fenced local run. The `union`, `postland` and `molecule` columns cannot accept. Under
  GitHub Free's 20-job pool, a cold release would push `demos` (fenced) and `rust` (unfenced,
  but 9 to 15 minutes locally) back to the factory (Evidence 10, 11).

Wall time: as jobs, `docs`, `packages`, `bd-cli` and `hq-storage` are 20 to 50 s slower than
locally, and `demos` is 55 to 75 s faster. The whole run took 163 to 180 s, not counting the
router's dispatch lookup and poll gap. A gate's local keys already run in parallel (75 s for the
six fast keys), so `bh work check` on a packages-touching change goes from about 75 s locally to
about 3 to 4 minutes remotely. When `rust` is pending, `submit` and `merge` already wait on a
remote run, so the extra keys run alongside it. Recent `validate-dispatch` runs took 6 to 9
minutes (`gh run list`), but this spike did not split that by key set.

## Recommendation

**1. The drafted routing change (not published).** Add `packages`, `bd-cli`, `hq-storage` and
`demos` to the `gh-actions` entry. Every other field is the live value. The full value is in
`docs/spikes/artifacts/bh-9ch7do/draft-routing.json`. The operator's publish command, run on the
fleet publisher:

```sh
BH_HQ_ROUTE=sql bh config set --scope fleet hives.bh.work.validation_routing.backends '[{"name":"gh-actions","type":"gh-actions","repository":"beadhive/beadhive","dispatch":"main-with-input","max_parallel":20,"accepts":{"keys":["stateful","integration","root-composition","rust","packages","bd-cli","hq-storage","demos"]},"shards":{"stateful":6,"integration":8}},{"name":"factory-local","type":"local"}]' --json
```

The publisher's usual authority rebind follows. Then check:
`bh config validate` and `bh doctor --json | jq '.validation_routing'`. Rollback restores the
live value from `current-routing.json` (the four heavy keys):

```sh
BH_HQ_ROUTE=sql bh config set --scope fleet hives.bh.work.validation_routing.backends '[{"name":"gh-actions","type":"gh-actions","repository":"beadhive/beadhive","dispatch":"main-with-input","max_parallel":20,"accepts":{"keys":["stateful","integration","root-composition","rust"]},"shards":{"stateful":6,"integration":8}},{"name":"factory-local","type":"local"}]' --json
```

This spike did not run the `bh config set` path itself, because it would publish. The value it
writes passed the validators that both that path and the gate call (Evidence 9).

**2. Keys that stay local, and why:**

- **`docs`:** no fence locally, so routing it buys nothing for this goal. It is cheaper locally
  and would cost a runner slot per gate. It is proven to route if the operator still wants it
  (`draft-routing-5keys.json`), at the cost of a third key falling local on a cold release.
- **The stateful probe** (not an attest key): it is never routed by code. To take it off the
  fence, either route it (a product change) or set `work.gate.stateful_probe.enabled: false` for
  `bh`, which loses the early stateful signal at check and submit.
- **`unit`, `architecture-contracts`:** unfenced locally and not in `accept_keys`. Out of scope.

**3. For the implementation molecule** (the decision bead's call):

- Land the strategy layer `bh-cl7bri`, or at least large-job headroom, with or before the
  routing change. Without it, a burst of light-key checks can push stateful, integration or rust
  back to `factory-local`. There, stateful and integration run fenced and are the biggest memory
  users (local peak p50 11 GB and 12.5 GB). That would be worse for this epic than leaving the
  light keys local.
- Consider `on_remote_red_keys: fail` for the four keys (trust ADR Amendment RR). A decided
  remote red then fails the gate instead of rerunning fenced on the factory. This is a global
  trust change and was not proven here.
- After publishing, measure what was not measured here: the routed gate's real overhead
  (dispatch lookup plus poll gap) at `check` and `submit`, a `demos` acceptance at
  `release-exact`, and how often a key falls local by capacity
  (`bh doctor --json | jq '.validation_routing.capacity_skips'`).

**Artifacts** (`docs/spikes/artifacts/bh-9ch7do/`): `evaluate_run.py`, `prove_routing.py`,
`local_runs.py`, `run_timings.py`; `current-routing.json`, `draft-routing.json`,
`draft-routing-5keys.json`, `draft-routing-5keys-maxpar24.json` (refused by the checker); and
`results/`, which holds both runs' job timings and trust evaluations, the three proofs and the
local-run summary.
