# Validation routing ADR — priority-ordered placement of attest keys across named backends

**Status:** Accepted 2026-12-13 by the operator (GO via `bh-9isos`, stage 1 scope; OD1 = A, OD2 =
accept all) · **Date:** 2026-12-13 · **Bead:** `bh-c93ba`
· **Epic:** `bh-wjscr` · **Decision bead:** `bh-9isos` (GO/NO-GO, the operator's) ·
**Supersedes:** nothing · **Amends:** nothing yet; it proposes the amendments in
[Beads to depend on or amend](#beads-to-depend-on-or-amend) and an addendum to
[validation-broker-adr.md](validation-broker-adr.md#addendum-2026-12-13--ci-runners-as-remote-placement-targets-and-warm-state-accepted)

**Read by:** `bh-9isos` (the decision), the `/bh:replan` that files the implementation molecule
on GO, and `bh-buazy` (the cross-host trust ADR, `docs/design/remote-verdict-trust-adr.md`,
written in parallel). This doc **consumes** two things that ADR owns: the landing-boundary
column of an operation (its "Terms", keyed on the operation's **target**) and the trust seam
(D10). It defines neither. It was aligned with that ADR at its final revision, `31c082765`, which
adopts every amendment this ADR proposed to it, (a)–(e), and states the four
points of the round-4 shared cross-ADR spec (`disp/gha`), whose definitions it owns; the
`bh-buazy` row of [Beads to depend on or amend](#beads-to-depend-on-or-amend) lists them. Two
questions were decided 2026-12-13 as [Operator decisions](#operator-decisions-decided-2026-12-13),
the same
in both ADRs.
**Implementation molecule:** `bh-6l46wa`. **Out of scope of that molecule:** the `gitea-act` backend
(a later molecule), `accepts.host_brake`, stage 2 (stage 1 is `gh-actions` phase 2 at `submit` and
`merge`, shadow first), and the admission identity-lock follow-up, which must land before any
`accept`.
**Builds on:** the advisory GitHub Actions lane `bh-ggzzgt` as landed on `main` (`b659508a2`)
and four spikes: [`bh-q442v`](../spikes/bh-q442v-gh-runner-capability.md) (runner capability),
[`bh-dv4eo`](../spikes/bh-dv4eo-gh-roundtrip-timing.md) (round trip and per-key walls),
[`bh-qpxui`](../spikes/bh-qpxui-remote-verdict-signing.md) (signed verdicts, trust root per
backend type) and [`bh-uf4cd`](../spikes/bh-uf4cd-gitea-act-compat.md) (Gitea Actions).
**Related:** [validation-broker-adr.md](validation-broker-adr.md) (accepted direction; decision
bead `bh-5mdar.6` still open), [validation-broker-proposal.md](validation-broker-proposal.md),
[validation-key-sharding.md](validation-key-sharding.md) (`bh-0pjeb`, local sharding inside a
key), [attested-green-adr.md](attested-green-adr.md) (Decision 6; unchanged here).

Results of a remote backend are **advisory today** (operator fast-path choice, 2026-12-13).
Whether any backend's verdict ever counts at a landing boundary is `bh-buazy`'s question
and `bh-9isos`'s decision. This ADR designs a router that is correct in advisory mode and
leaves one seam for that answer. It contains no product code.

## Context

### What the operator asked for

The epic's design fixes the shape (binding input, `bh-wjscr` DESIGN):

```yaml
<routing>:
  backends:                     # priority order; first eligible + available wins
    - name: factory-local
      type: local
      accepts: { max_expected_s: 120, host_brake: [green] }
    - name: gitea-home
      type: gitea-act
      endpoint: https://gitea.example.internal
      repo: beadhive/beadhive
      workflow: .gitea/workflows/validate.yml
      runner_labels: [bh-validate, linux-x64]
      token_ref: fnox:gitea/validate-token
      max_parallel: 4
      timeout: 45m
    - name: gh-public
      type: gh-actions
      repo: beadhive/beadhive
      workflow: .github/workflows/validate.yml
      ref_namespace: refs/bh/validate
      runner_labels: [ubuntu-latest]
      token_ref: fnox:github/validate-token
      max_parallel: 8
      timeout: 60m
      shard: { stateful: 4 }
    - name: factory-local-any
      type: local
```

Semantics given: backends are named instances and `type` selects the adapter (`local`,
`gh-actions`, `gitea-act`; later `hyperqueue`, `k8s-kueue`). An optional `accepts` filter
matches keys, expected duration from recorded runs and the host brake. The router walks the list
in order and skips what is ineligible, unhealthy or at capacity. There are no default or
fallback keys: a trailing catch-all entry plays that role. If nothing is eligible, routing fails
loudly. Secrets appear only as `token_ref`. Verdicts record the producing backend's name and
type, and the trust ADR decides which types count.

### What already exists (the baseline this ADR extends)

| Piece | Where | State |
|---|---|---|
| Broker port, six operations, single host | `packages/beadhive-validation-broker/.../_ports.py` (`BrokerPort`) | landed (`bh-uljpc`, v1 slice `bh-j9jqq`). Owner is `pid` + `start_token`; `BrokerStatus.brake` is a `BrakeLevel` (`GREEN`, `AMBER`, `RED`, `KILL`) |
| Engine selection per host | `work.validation_broker.engine` (`slots` or `local`), `FailoverBroker` | landed (`bh-qrixp`); falls back to host slots, loudly |
| Keys side by side, laggard first | `selective_validation._run_side_by_side`, `validation_side_by_side.submission_order` | landed (`bh-qhrl6`) under engine `local` |
| Serial key loop, cheapest first | `selective_validation.cheapest_first` over `historical_costs` (`validation_records.command_durations`) | landed; the default under engine `slots` |
| Advisory remote lane | `work.validation_remote` (`RemoteValidationConfig`, off by default) | landed (`bh-ggzzgt`); one backend, `gh-actions` |
| Remote wire contract | `modules/work/domain/remote_validation.py`; schemas `docs/schemas/remote-validation-request-v1`, `advisory-verdict-v1`, `remote-validation-collect-v1` | landed; verdicts name the candidate C, never the wrapper W |
| Remote port | `modules/work/contracts/remote_backend.py` (`RemoteBackend`: `submit`, `poll`, `fetch`; `RunRef`, `reconcile_shards`, `unreconciled`) | landed; a shard set that does not reconcile is never green |
| `gh-actions` adapter | `modules/work/application/remote_backend_gh.py` (`GhActionsBackend`, `PollPolicy`, `wait_for_run`) | landed; auth is `gh`'s own, never read or printed |
| Advisory store | `validation_records.ingest_advisory`, `<git-private>/validation/advisory/<tree>/` | landed (`bh-euyxw3`); no gate reader can find a record |

Two facts about that baseline matter below. The verdict's `backend` field is written by the
runner from its CLI default `gh-actions` (`bootstrap/remote_validation.py:216`), and
`RunRef.backend` is the config's `backend` value, also `gh-actions`. So on the wire `backend`
already means the backend **type**. And `RemoteBackend` has no `cancel`.

### The known conflict: `work.validation` is a scalar

`work.validation` is the merge-boundary strictness string (`relaxed`, `conservative`, `loose`;
`config_work_settings.py:131-136`; the fleet file sets `validation: relaxed`).
`work.validation.routing` cannot nest under it without migrating that string to a mapping. Two
sections already met this and chose flat siblings: `work.validation_broker` (broker ADR,
"Default reservations", `bh-qrixp`) and `work.validation_remote` (`bh-ggzzgt`).

### What the spikes measured that constrains the design

- **`workflow_dispatch` takes a branch or a tag only.** `refs/bh/validate/<id>` cannot be
  dispatched (HTTP 422, `bh-dv4eo` E6). The landed lane pushes
  `refs/heads/validate/<bead>-<short-sha>` and refuses any `ref_prefix` outside
  `refs/heads/validate/` (`RemoteValidationConfig._under_validate`).
- **A 4-vCPU runner loses on the long keys unless they are sharded:** `stateful` 668–831 s
  against 461 s locally, `integration` 2221–2275 s against 993 s (n 3; 940 s, n 4, when the
  local runs are filtered to the runner's test count, `bh-dv4eo` Method); sharded,
  `integration` × 8 is a 401 s warm job and `stateful` × 4 a 373 s warm job (`bh-dv4eo` E1, E3,
  E4).
- **The phase-2 dispatch shape is design, not proven.** Dispatching on `main` with the
  candidate as an input (two checkouts, tooling from `main`) is what the trust ADR requires for
  any counting `gh-actions` verdict; its one run, 49054534587, failed before any key ran
  (`bh-dv4eo` E6, Verdict condition 3).
- **Three keys disagree with the factory on host couplings, not on the runner:**
  `architecture-contracts` (live operator config), 8 `stateful` and 2 `root-composition` tests
  (`bh-q442v` Recommendation rows 6–12, all open).
- **GitHub Free allows 20 concurrent jobs per account,** shared by every run; a full fan-out at
  the recommended shards is 17 jobs (`bh-dv4eo` E8, item 7).
- **Released Gitea (≤ 28.4.0) has no Actions OIDC;** the dispatch returns the run id with
  `return_run_details=true` from Gitea 1.26.0; a task over `ENDLESS_TASK_TIMEOUT` (3 h) is
  stopped; the dispatch reads the workflow from the requested ref (`bh-uf4cd` E4, E5, E8).
- **Trust roots differ per type:** Sigstore keyless for `gh-actions`, an operator signing
  service for `gitea-act`, process trust for `local` (`bh-qpxui` Recommendation table).

### What the trust ADR fixes that the router consumes

- **The boundary is a column set by the operation's target, not its phase string.** The phase
  string leaks: a standalone bead landing on `main` validates with phase `merge` and
  `main_gate=on_main` (`work_merge.py:1358`, `:1406-1407`, `:1418`; `on_main` at `:1651`), and a
  batch `merge --group` validates with phase `merge` and no main flag at all
  (`work_group.py:786-788`) although its base can be `main`. The trust ADR's columns are
  `submit`, `merge`, `molecule`, `union`, `postland` and `finish`, and every validation whose
  tree is on, or lands on, the integration branch is `finish`, whatever its phase string; an
  operation whose target cannot be established is `finish` too (its "Terms").
- **Trust is configured per backend name, bounded by type and dispatch shape.** `gh-actions`
  phase 1 (the landed push-triggered lane, workflow from the candidate's tree) is advisory at
  every column; only phase 2 (dispatch on `main` with the candidate as an input, signed) may be
  opted in, at `submit` and `merge` only. Per name it adds a key allow-list (`accept_keys`,
  empty by default) and return-time checks: signature, validator pin, fence, `cmd_hash` equality
  and the column filter (its sections 1, 2 and 8).
- **A remote red never blocks.** The boundary treats the key as having no remote verdict and
  runs it locally (its section 1, "Green only").

## Options

### O1. Config key

| Option | For | Against |
|---|---|---|
| **A. Flat `work.validation_routing`**, a sibling of `validation_slots`, `validation_priority`, `validation_broker`, `validation_remote` | No migration; the third section to make the same choice; the reader guard (`fleet_reader_guard.py`) gates one new key | One more `validation_*` sibling |
| B. Migrate `work.validation` to a mapping (`work.validation.mode` + `.routing`) | One namespace | Touches the fleet file, every hive overlay, every reader of the string and the version guard at once, for a feature that is off by default; it would also want `validation_broker` and `validation_remote` moved for consistency |
| C. Nest under `work.validation_broker.routing` | Near the engine | The broker section is single-host engine config (`bh-qrixp`); a remote backend is not an engine and has no budget, floor or packer |

### O2. Where the router sits

| Option | For | Against |
|---|---|---|
| **A. Above `BrokerPort`, in `beadhive` (not in the broker package)**: the router picks a backend instance per key; a `local` instance is today's engine behind `BrokerPort`; a remote instance is a `RemoteBackend` | Keeps the broker package single-host and free of `beadhive` imports (`bh-fmuqq.1` acceptance); reuses both landed ports unchanged in meaning | Two port families behind one router, so the router needs a small capability descriptor |
| B. Make every remote backend a `BrokerPort` adapter | One port | A remote run has no lease owner (`pid`, `start_token`), no host brake, no nested grant and no `wait_grant` → process-parent model; the port's contract (`report` is accounting only, the key runner is the parent) does not fit function-in / verdict-out |
| C. Grow `bh-rpnfx.4`'s per-host selection into cross-host routing | Nearest existing bead | `bh-rpnfx.4` chooses an engine per host once; routing chooses per key per gate and needs per-key filters, health and capacity |

### O3. Remote `75` (UNKNOWN: timeout, lost run, unreconciled shards, advisory-only result)

| Option | For | Against |
|---|---|---|
| A. Fail the key at once | Simple | `75` is by definition not a red verdict; the broker ADR and `bh-7s67j.3` already make a `75` retryable |
| **B. Retry a pre-execution `75` (the key never started) on the next eligible backend; send a post-execution `75` to `local` like a red (D7)** | Matches "exit 75: only that key retries"; a backend outage does not eat a second timeout; a run whose key code may have run is never re-tried on another remote, so no remote result is laundered | Can add one timeout of wall clock; bounded by a retry budget |
| C. Retry on the same backend | Warm on a re-run | Most remote `75`s are backend-level (outage, queue, lost run) |

A `75` from a **local** entry is not a backend outage (a brake kill, a lost lease); it keeps the
landed rule and retries on the same entry (D7).

### O4. Advisory mode

| Option | For | Against |
|---|---|---|
| A. Route gate keys to remote backends and ignore their verdicts | — | The key would not run where it counts: a gate with no countable verdict, which is fail-open or a silent skip |
| B. Router off until `bh-buazy` lands | Nothing to build | No evidence gathered on placement, agreement or capacity before the decision |
| **C. A trust filter in the router plus an advisory shadow**: a gate key goes only to an entry whose verdict for that key can count at that boundary (today: `local` only); the first remote the router *would* have chosen runs an advisory shadow | Correct now; turning trust on later changes trust config read through one seam, not the router; shadows measure exactly the placement a trust flip would enable | Shadows cost remote capacity and add no local relief while advisory |

### O5. Ordering

| Option | For | Against |
|---|---|---|
| A. Replace both local loops with one router-owned loop | One loop | Re-implements `bh-qhrl6` and drops cheapest-first's early red |
| **B. Route first, then order within each backend**: remote requests go out first (each request ordered longest-first by the landed `plan`), then the local set runs by today's loop (side by side laggard-first under engine `local`, cheapest-first sequential otherwise) | Placement and ordering stay separate; both landed loops keep their reasons | Fail-fast must reach across backends (cancel) |

## Decision

**GO on the proposal; status Accepted 2026-12-13.** O1-A, O2-A, O3-B, O4-C, O5-B, detailed below.

### D1. The key: flat `work.validation_routing`, off by default

- `work.validation_routing.enabled` defaults to `false`. Off is byte-identical to today: no
  router call, no ledger file, no shadow. Rollback: `false`.
- **Layering.** Per hive or global, like the sibling sections: the per-hive section is merged
  over the global one with the landed rule (`deep_merge`,
  `modules/config/application/resolution.py:109-117`): a mapping merges field by field, and a
  list **replaces** the lower layer's list whole. So `backends` comes, whole and in its own
  order, from the most specific layer that sets it; entries are never merged by name across
  layers, and a hive that wants one more backend restates the list. The section is in the fleet
  partition (`work`), so `host.yaml` may only tighten it, through the landed override allow-list
  (`modules/config/application/partition.py`): `work.validation_routing.enabled` joins
  `FLEET_HOST_OVERRIDE_ALLOWLIST` with only the value `false` allowed (as
  `worktrees.ephemeral` is), and `work.validation_routing.fnox_config` joins `HOST_PREFIXES`.
  A host may not add, remove or reorder a backend.
- `work.validation` stays the strictness string; no migration. If a later consolidation moves
  the `validation_*` family into a mapping, it moves `validation_routing` with it.
- `fleet_reader_guard.py` gets `"work.validation_routing"` and `"work.validation_trust"`
  entries at the release that ships them, as `work.validation_remote` did (`"0.48.0"`).
- **Relation to `work.validation_remote`:** routing supersedes it once routing ships. Until
  then `validation_remote` stays as landed. With both enabled, the effective config is
  refused (two sources of truth for one remote). The equivalent routing table is one entry
  **named** `gh-actions`, of type `gh-actions` with `dispatch: candidate-ref`, `accepts.keys` =
  its `keys`, the same `repository`, `shards`, `max_parallel`, `ref_prefix`,
  `prune_after_days`, followed by a `local` catch-all, with `advisory_shadow: true`; in advisory
  mode that table behaves exactly like the landed lane. The name `gh-actions` is deliberate: it
  is the landed config value, the value v1 verdicts carry in `backend`, and the name the trust
  ADR's sketch keys its `trust` entry by, so all three agree after migration. If the trust
  ADR's `work.validation_remote.trust` block is implemented before routing ships, it migrates
  with `validation_remote`: each `trust.<name>` entry moves unchanged to
  `work.validation_trust.<name>` (D3). Deprecating `validation_remote` is a later, separate
  operator call.

### D2. Placement: a router above `BrokerPort` and `RemoteBackend`

```text
selective_validation._run          (impact, carry, reuse: unchanged; yields the pending keys)
  └─ ValidationRouter.plan(pending, phase, target_ref)  NEW  modules/work/domain + application
       boundary = landing_boundary(phase, target_ref, integration_branch)   (bh-buazy's, D4)
       ├─ type local     → today's path: admission (bh-upbfl port) → BrokerPort engine
       │                   (engine chosen per host by work.validation_broker.engine / bh-rpnfx.4)
       ├─ type gh-actions → RemoteBackend (GhActionsBackend, landed)
       └─ type gitea-act  → RemoteBackend (GiteaActBackend, NEW; Forgejo as a variant)
```

- **The router is beadhive code**, in `modules/work`: a pure `route()` and
  `static_problems()` in `modules/work/domain/validation_routing.py`, the executor and route
  ledger in `modules/work/application/validation_router.py`. The broker package does not import
  it and gains no remote or routing code.
- **A `local` entry is "this host's broker"**, whatever engine the host selected. Engine
  selection, its health and its fallback to slots stay `bh-rpnfx.4`'s and `FailoverBroker`'s.
  The router does not pick engines; `bh-rpnfx.4` does not pick backends across hosts.
- **Nested requests are never routed.** A job under `BH_VALIDATION_LEASE` is served from its
  parent's grant by the engine holding that lease (the hq-vbha rule). Only top-level key runs
  reach the router.
- **`bh-7s67j.1`'s `runner` stays a runner profile** (how a grant reaches the command: pytest,
  xdist, make), not a placement. No attest key gains a backend field; placement lives only in
  `work.validation_routing`. The runner profile (`bh-7s67j.2`) does expose one capability: a
  key is shardable on a remote only if its recipe has exactly one `pytest_with_report.py` line
  (the landed shard plugin's precondition).

**Capability descriptor.** Each backend instance carries flags that the router consults instead
of its type:

| Flag | `local` | `gh-actions` | `gitea-act` | Router rule |
|---|---|---|---|---|
| `lease_owner` (pid + start token, orphan reclaim) | yes | no | no | without it, the route ledger owns orphan handling (D7) |
| `host_brake` (admission obeys the host brake) | yes | no | no | a remote run is never braked or killed by the host; `accepts.host_brake` still filters any type |
| `nested_grants` | yes | no | no | nested jobs bypass the router |
| `shards` (per-key partition with collect + reconcile) | no (local sharding stays inside the key, `bh-0pjeb`) | yes | yes | `shards` is refused on a `local` entry |
| `cancel` | yes (`BrokerPort.cancel`) | yes, after extension (D8) | yes, after extension | fail-fast and timeouts cancel only where `cancel` is set; otherwise the run is abandoned to finish on its own (its ref pruned as landed). Either way a timed-out key is a post-execution `75` and runs on a `local` entry (D7); the gate reads no result of the abandoned run |
| `dispatch_shape` | `in-process` (constant) | the entry's `dispatch` (D3) | the entry's `dispatch` (D3) | passed to the trust seam with the name and type (D10); the router itself never branches on it except to build the request |

There is no warm-state flag. The router does not model remote walls (D5), so warm or cold
changes nothing it decides; the operator sizes `timeout` from `bh-dv4eo`'s cold figures.

### D3. Schema (pydantic level)

All models are `_Section` subclasses with `extra="forbid"`, like their siblings in
`modules/config/contracts.py` (or the owner module `bh-7oo93.6` creates, if it lands first; the
move is mechanical). `backends` is a discriminated union on `type`.

```text
RoutingAccepts
  keys: list[str] | None = None           # allow-list of attest key names; None = every key;
                                          # [] refused; unknown names refused against the catalog
  max_expected_s: float | None = None     # > 0; matches when expected wall <= this (D5)
  unknown_duration: "match" | "skip" = "skip"   # how a key with no expected wall is treated
                                                # when max_expected_s is set
  host_brake: list["green"|"amber"|"red"|"kill"|"unknown"] | None = None
                                          # None = any level; a list matches only those levels

_BackendBase
  name: str                # [A-Za-z0-9][A-Za-z0-9._-]{0,127}; unique in the list
  type: Literal[...]       # discriminator
  enabled: bool = True     # skip this entry without deleting it
  accepts: RoutingAccepts = RoutingAccepts()

LocalBackend(_BackendBase)
  type: "local"
  max_queued: int | None = None   # >= 0; at capacity while the engine's status().queued >= this;
                                  # None = never at capacity (it queues, as today)

_RemoteBackend(_BackendBase)
  repository: str                 # owner/name, required (landed validator)
  workflow: str                   # repo-relative path; per-type default below
  workflow_name: str = "validate" # the workflow's name:, used for run correlation
  runner_labels: list[str] = []
  token_ref: str | None = None    # "fnox:<profile>/<key>" only (D9); no other form
  dispatch: "candidate-ref" | "main-with-input" = "candidate-ref"
                                  # candidate-ref: push the wrapper W to ref_prefix and run the
                                  #   workflow from that ref, i.e. from the candidate's tree
                                  #   (gh-actions: the landed push-triggered lane, phase 1);
                                  # main-with-input: dispatch the workflow on the integration
                                  #   branch with the candidate's sha as an input, tooling from
                                  #   that branch (bh-dv4eo Rec. 4, phase 2; design, not proven,
                                  #   bh-dv4eo E6). Passed to the trust seam (D10)
  max_parallel: int               # per type below
  timeout: duration = per type    # "<int>[smh]" or int seconds; the client's complete_within
  shards: dict[str, int] = {}     # key -> 1..32 (landed bound); unlisted = 1
  ref_prefix: str = "refs/heads/validate/"   # landed validator: under refs/heads/validate/
  prune_after_days: int = 7       # >= 1

GhActionsBackend(_RemoteBackend)
  type: "gh-actions"
  workflow: str = ".github/workflows/validate.yml"
  max_parallel: int = 17          # 1..20 (landed bound: GitHub Free's account-wide limit)
  timeout: duration = 60m
  token_ref: None allowed         # None = gh's own auth (the landed behaviour)
  runner_labels                   # not sent on the wire; doctor checks them against the
                                  # workflow's runs-on (today ubuntu-24.04, pinned)

GiteaActBackend(_RemoteBackend)
  type: "gitea-act"
  endpoint: https URL             # required; the Gitea (or Forgejo) instance
  variant: "gitea" | "forgejo" = "gitea"   # bh-uf4cd Rec. 1: one adapter, two dispatch shapes
  workflow: str = ".gitea/workflows/validate.yaml"   # .forgejo/workflows/ for forgejo
  runner_labels: list[str]        # required, min 1 (bh-uf4cd Rec. 2: a dedicated label)
  token_ref: str                  # required
  max_parallel: int = 4           # >= 1; the operator's runner count
  timeout: duration = 45m         # doctor warns above the instance's ENDLESS_TASK_TIMEOUT (3 h)
  # submit, dispatch candidate-ref: push W to ref_prefix on `repository` (as gh-actions), then
  # dispatch the workflow on that branch with return_run_details=true (Forgejo:
  # return_run_info) and take the run id. The trigger is workflow_dispatch with inputs
  # (bh-uf4cd workflow delta 2): the request's correlation id and, for main-with-input, the
  # candidate's sha; the request file in W stays what the runner reads, and the runner refuses
  # inputs that disagree with it (bh-uf4cd E4, Rec. 1)

ValidationRoutingConfig  (work.validation_routing)
  enabled: bool = False
  backends: list[LocalBackend | GhActionsBackend | GiteaActBackend] = []
  advisory_shadow: bool = True    # O4-C, D4: an advisory copy of a gate key on the first
                                  # remote the router would have chosen; see "Trust config"
  retry_unknown: int = 1          # 0..3; D7
  health_ttl_s: float = 60        # > 0; health probe cache
  unhealthy_after: int = 3        # >= 1; consecutive 75s from one backend before cooldown
  cooldown_s: float = 600         # > 0
  fnox_config: str = ""           # absolute path to the host's fnox config; host-local (D9)
```

Validators (raise at load; each reads one layer's own values only):

- names unique within the list; `type` in the three implemented types (`hyperqueue` and
  `k8s-kueue` are reserved names and refused with "not implemented");
- per-field bounds and grammars: `token_ref` matches
  `^fnox:[A-Za-z0-9_-]+/[A-Za-z_][A-Za-z0-9_]*$` (`FnoxBroker` refuses any key that is not an
  identifier), and no field anywhere holds a value shaped like a token.

`problems()` on the **effective** section, after layering (refused at use, never guessed). The
cross-field rules live here, not in validators, for the reason the landed
`RemoteValidationConfig.problems` docstring gives (`modules/config/contracts.py:1336-1343`): a
layer may carry only part of the section. They are:

- enabled with no enabled backend; `validation_remote` also enabled;
- `shards` keys ⊆ `accepts.keys` when `accepts.keys` is set (the landed lane's rule), and
  `shards` on a `local` entry;
- the sum of `max_parallel` over enabled `gh-actions` entries that share a repository owner is
  ≤ 20 (one account-wide limit);
- a `token_ref` with no `fnox_config` on this host;
- the trust-config cross-checks below;
- the static route check of D4.

**Trust config: a sibling section, `work.validation_trust.<entry-name>`.** The trust ADR left
the location to this ADR (its section 8) and first sketched one `trust` entry per backend name
under `work.validation_remote`; at `12c20f0fe` it adopts this location. Routing supersedes that
section, so the entries move to a flat
sibling keyed by the routing entry's `name`, with the trust ADR's fields unchanged (`type`,
`mode`, `accept_at`, `accept_keys`, `max_age`, `fence_mechanisms`, `fence_exempt_keys`,
`validator_digests`, `pins`). Not `backends[].trust`, for three reasons:

1. **Different layering.** Trust is fleet-level and operator-approved (trust ADR section 8).
   `work.validation_trust` is read from the **global layer only**; a per-hive or host-layer
   entry is a `problems()` refusal, not a silent drop. A hive narrows trust by leaving the entry
   out of its own `backends` list: a trust entry whose name matches no routed entry of that
   hive is **inert** there (never consulted; `bh doctor` notes it, and nothing is refused).
   Per-entry narrowing below the fleet is not offered in v1. Routing, by
   contrast, is legitimately per hive (D1). Inline `backends[].trust` would let a hive's
   replacement list carry its own trust block.
2. **Reviewable diff.** A change to capacity, timeouts or order never touches a trust decision,
   and a trust change is a change to one section that the reader guard and review can single
   out.
3. **The router reads no trust setting of its own.** The routing schema has no trust field, so
   no routing edit can make a verdict count (D10).

Cross-checks in `problems()`, on each hive's **effective** config (global trust section plus
that hive's effective routing and `work` settings):

- **A name match with a different type is refused.** A `work.validation_trust` entry whose name
  equals an effective routing entry's name must carry that entry's `type`; otherwise the hive's
  routing is refused (a trust entry for a retyped backend must be re-approved, not inherited).
  A trust entry whose name matches no routed entry is inert (above), not refused, so a hive that
  does not route a fleet-trusted backend still loads. No other refusal applies to an unmatched
  name.
- **Trust config applies to remote types only.** `counts` is true for every `local` entry at
  every column in every hive, with no trust entry (a `local` entry may not have one). The trust
  config, the trust ADR's backend type-and-shape table (its section 2) and its condition 13
  apply to remote types only (D10).
- **Condition 13 is evaluated per hive, not by a validator.** The trust ADR's condition 13
  (no remote verdict counts under `work.landing: pr` or `work.validation: loose`) cannot be a
  validator on `work.validation_trust`: that section is global-only, and both settings are per
  hive, so a validator there never sees a hive overlay that sets `validation: loose`. It is
  evaluated on each hive's effective config: in a hive whose effective `work.landing` is `pr` or
  whose effective `work.validation` is `loose`, `trust.counts` answers false for every
  **remote** entry, key and column (D10), so no remote verdict counts there, and `bh doctor`
  notes each `accept`-mode entry that hive routes as inert. Whether that hive's routing is also
  refused was decided 2026-12-13 as option A, inert only and not refused: [Operator decision OD1](#operator-decisions-decided-2026-12-13).
- The trust ADR's single-layer refusals, `local` as a `type` (so no trust entry can name a
  `local` routing entry) and `accept_at` outside `[submit, merge]`, read one layer's values
  only and stay its validators, applied to this section.

**`advisory_shadow` versus `trust.mode: shadow`.** They are different switches:

- `advisory_shadow` (routing) decides whether a shadow request is sent at all: an extra run of
  a gate key on the first remote entry that the trust seam stopped (D4). The gate never waits
  on it, and its result goes only to the advisory store. On its own it is unsigned.
- `trust.mode: shadow` (trust, per entry name) decides what happens to that entry's results: the
  client asks the workflow to sign (the trust ADR's "sign only what may be consumed"), and the
  result is verified and recorded with every section 1 check of the trust ADR, for its
  agreement report. It never counts.

So a shadow run is signed and verified only when its entry's `trust.mode` is `shadow`; with
`mode: off` it is an unsigned advisory copy; with `mode: accept` at that column the entry is not
a shadow target at all, because the seam lets it take the key as a gate job.

**One shadow per gate key, on the first remote the seam stopped.** A key's shadow goes only to
that one entry (D4, `would_route`). A second remote entry with `trust.mode: shadow` further down
the list collects nothing for the keys an earlier remote also admits; its agreement report
fills only from keys the earlier entries skip (their `accepts`, health or capacity). To gather
shadow evidence for an entry, the operator puts it first among the remote entries that admit
the key, or narrows the earlier entries' `accepts.keys`. Shadowing every `shadow`-mode entry is
not done in v1: it would multiply remote cost per key with no effect on any gate.

**Deviations from the operator's draft: Operator decision**
([OD2](#operator-decisions-decided-2026-12-13)). The schema above uses the "Proposed" column; each
row is
the operator's to accept or revert, and this ADR does not pick:

| Draft | Proposed | Why | If the draft is kept |
|---|---|---|---|
| `repo` | `repository` | the landed lane's field name; one name in both sections | two names for one field until `validation_remote` is retired; the D1 migration renames it |
| `ref_namespace: refs/bh/validate` | `ref_prefix: refs/heads/validate/` | `workflow_dispatch` refuses non-branch refs (`bh-dv4eo` E6); the landed validator and the standing push grant are both `refs/heads/validate/` | a dispatch to that ref fails (HTTP 422), and pushing it is outside the standing push grant; the grant and the landed validator would have to change first |
| `shard: { stateful: 4 }` | `shards: { stateful: 4 }` | the landed field name and bounds (1..32) | two names for one field, as for `repo` |
| `token_ref: fnox:gitea/validate-token` | `token_ref: fnox:gitea/VALIDATE_TOKEN` | the key must be an identifier for `FnoxBroker` | `FnoxBroker` refuses the key, so the entry is never healthy, unless the fnox key grammar changes |
| `workflow: .gitea/workflows/validate.yml` | `.gitea/workflows/validate.yaml` | the file name `bh-uf4cd` Recommendation 5 ships | the default names a file the spike did not ship; the workflow file must be renamed or the entry sets `workflow` |
| `runner_labels: [ubuntu-latest]` on `gh-actions` | optional, checked against the workflow | the landed workflow pins `ubuntu-24.04`; a floating label contradicts the pinned toolchain (`bh-q442v` Recommendation item 2) | doctor reports a mismatch with the pinned `runs-on` on every run |
| (none) | `workflow_name`, `variant`, `enabled`, `max_queued`, `unknown_duration`, `fnox_config` | each answers a question below; every default keeps today's behaviour | each question stays unanswered by config (fixed behaviour instead) |
| (none) | `dispatch` | the trust ADR bounds trust by dispatch shape (phase 1 never counts); the default is the landed shape | the router cannot tell the trust seam the dispatch shape, so no entry can ever be phase 2 and no remote verdict can count |

### D4. Router semantics

Routing applies to the per-key path (`work.gate.model: keys`). Under the legacy whole-command
model there is nothing to route, and an enabled section only warns.

**The boundary is the trust ADR's column, computed by its function.** The router never maps a
phase string to a boundary. A gate's boundary is

```text
boundary = landing_boundary(phase, target_ref, integration_branch)   # owned by bh-buazy
```

one shared pure function that the trust ADR owns (it defines the columns, the target rule and
the function in its "Terms"; amendment (a), adopted, see the `bh-buazy` row of the beads table).
The router, the doctor report and the trust ADR's boundary read filter all import that one
function. Its contract, as the trust ADR states it, restated for the router's tests:

**An allow-list on normalised full refs.** Both `target_ref` and `integration_branch` are first
normalised to a full branch ref: a bare name `main` becomes `refs/heads/main`, a value already
under `refs/heads/` is kept, and anything else (a tag, a remote-tracking ref, a sha, a name
`git check-ref-format --branch` refuses) is "cannot be established". That includes the
integration branch itself: if `integration_branch` cannot be normalised, every input gives
`finish`. The two are compared only in that form, so `main` and `refs/heads/main` are one
target. Only three ref shapes are ever positively recognised, by the landed branch grammars: a
**container**, `refs/heads/wt/bead/epic/<id>` (`worktree_git.py:37`); a **bead branch**,
`refs/heads/wt/bead/issue/<id>` (same grammar); and a **batch branch**,
`refs/heads/wt/batch/<group>` (`work_group.py:36`). The rows are read top to bottom and the first
match wins; nothing but rows 3–6 yields a column other than `finish`:

| # | Input | Column |
|---|---|---|
| 1 | `target_ref` is `None` (the caller passed no target), or `target_ref` or `integration_branch` cannot be established | `finish` |
| 2 | the normalised `target_ref` equals the normalised `integration_branch`, any phase (a standalone bead's `merge` onto `main`, a batch `merge --group` onto `main`, a top-level `finish`, `union` or `postland` on `main`, `push-main`, `release`) | `finish` |
| 3 | phase `check`, `review` or `submit`, and the target is a bead branch or a batch branch (the caller passes the bead's or batch's own branch) | `submit` |
| 4 | phase `merge` (a bead's merge, or `merge --group`, whose phase string is also `merge`, `work_group.py:786-788`), and the target is a container | `merge` |
| 5 | phase `molecule` (a nested epic's finish), and the target is a container | `molecule` |
| 6 | phase `union` or `postland`, and the target is a container | `union`, `postland` |
| 7 | everything else: any other phase string, and every other phase-and-target pair (for example `merge` onto a bead branch, `review` of an epic container, `submit` onto a container) | `finish` |

A container is positively recognised, never inferred from "not the integration branch": an
unexpected target under phase `merge` is row 7, not row 4, so it never reaches the `merge`
column, which is the one a remote entry can opt in at.

**Callers pass `target_ref` explicitly; it is never derived from `main_gate`.** `main_gate`
only selects a `<phase>-main` profile, and `main_gate=False` is no evidence that the target is
not the integration branch: the batch path validates with phase `merge` and passes no main flag
(`work_group.py:786-788`) although its base can be `main` (`:684`). The standalone bead merge
already holds its target as `base` (`work_merge.py:1651`, `on_main = base == integration`) and
passes that ref; the batch path passes its base; `bh work finish`, union and `postland` pass the
base they land on; `check`, `review` and `submit` pass their own branch. Today **no** caller
passes `target_ref` (the trust ADR's named code gap, its section 6), so every gate gets
`finish`, which is the safe answer. The executor computes the boundary once per gate and hands
it to `route()`.

**Static check** (`static_problems`, at config load, at `bh doctor` and before a gate runs any
key). For every phase the effective gate profiles name (a `<phase>-main` profile such as
`merge-main` stands for its phase with `target_ref = integration_branch`), every active key
that phase selects, and **every column that phase can reach**, some enabled entry must be able
to take the key as a **gate** job on static grounds: `accepts.keys` admits it and
`trust.counts(entry, key, column)` is true. The reachable set is enumerated by calling
`landing_boundary` over the targets a phase can have (the integration branch, a container, a
bead or batch branch, any other ref, none):

| Phase | Reachable columns |
|---|---|
| `check`, `review`, `submit` | `submit`, `finish` (no target, or a target outside rows 3–6) |
| `merge` (bead or `--group`) | `merge`, `finish` |
| `molecule` | `molecule`, `finish` |
| `union` | `union`, `finish` |
| `postland` | `postland`, `finish` |
| `push-main`, `release` | `finish` |

Duration, brake, health and capacity are dynamic and do not count here. A key with no such entry
at some reachable column is a **routing configuration error**: the gate refuses before any key
runs (exit 2, every unroutable key, the column and the reason per entry printed). Because
`finish` is reachable from every phase and the trust ADR never lets a remote verdict count at
`finish`, every gated key needs a `local` entry that admits it, under any trust configuration.
Such an entry always satisfies the check, in every hive, `pr` and `loose` ones included: `counts`
is true for every `local` entry at every column (D10). The operator's trailing
`factory-local-any` provides it.

**Per key** (pure; `obs` is a snapshot: brake reading, health cache, in-flight counts):

```text
route(job, table, obs, trust, durations) -> Route | NoRoute
  # job: key, tree, cmd_hash, purpose ∈ {gate, shadow}, excluded: set[name],
  #      boundary = landing_boundary(phase, target_ref, integration_branch)  (never a phase)
  expected = durations.history(job.cmd_hash)            # command_durations median, newest 20
          or durations.declared(job.key)                 # work.attest.keys[].resources.expected_s
          or UNKNOWN                                     # never the built-in seed table (D5)
  skipped, would_route = [], None
  for b in table.backends where b.enabled:               # in priority order
      reason = static_skip(b, job)                       # accepts.keys; b.name in job.excluded
            or duration_skip(b.accepts, expected)        # D5
            or brake_skip(b.accepts, obs.brake)          # D5
      if reason: skipped += (b, reason); continue
      if job.purpose == shadow and b.type == "local":
          skipped += (b, "a shadow only targets remote backends"); continue
      health = obs.health(b)                             # cached health_ttl_s; D6
      if not health.ok: skipped += (b, health.reason); continue
      if not obs.capacity(b).fits(jobs_for(b, job.key)): # D6
          skipped += (b, "at capacity"); continue
      if job.purpose == gate and not trust.counts(entry(b), job.key, job.boundary):
          # entry(b) = {name, type, dispatch_shape}                      (D10)
          if b.type != "local":                          # counts is always true for local (D10)
              would_route = would_route or b             # first healthy remote only trust stopped
          skipped += (b, "verdicts are advisory at " + job.boundary); continue
      return Route(backend=b, shards=b.shards.get(job.key, 1),
                   shadow=would_route if table.advisory_shadow else None, skipped=skipped)
  return NoRoute(skipped)        # loud: every entry and its reason; the key's result is 75 (D7)
```

`jobs_for(b, key)` is `shards + 1` when `shards > 1` (the collect job), else 1, for a remote;
1 for `local`. The executor routes a gate's keys one at a time and charges each decision's jobs
(a shadow's too) to `obs` before routing the next, so one gate cannot overbook a backend.

**Per gate** (the executor):

```text
run_gate(pending, phase, target_ref):
  boundary = landing_boundary(phase, target_ref, integration_branch)  # once; bh-buazy's
  routes = {k: route(gate_job(k, boundary)) for k in pending}      # NoRoute -> key 75, loud
  remote = group keys by routes[k].backend where type != local      # empty under advisory trust
  for each remote backend b, in table order:                         # dispatch first: overlaps
      ref = b.submit(RemoteRequest(tree, commit, bead, keys=[(k, shards)], b.max_parallel))
          # tree and commit from local git (remote_push.py:298-299); ref is a RunRef
          push or dispatch fails → pre-execution 75: retry on the next eligible entry (D7)
      ledger.open(ref, backend=b.name, type=b.type, purpose=gate, owner=this process)
  local = keys routed to local entries
  run local by today's loop                                          # O5-B: unchanged order
      (side by side, laggard first, under engine local; cheapest first otherwise)
  while remote refs are open: poll (non-blocking, the landed PollPolicy pacing);
      run not found within find_within → post-execution 75 (unobserved, not proof that
          nothing ran): re-route k with every remote excluded; the ledger keeps the RunRef (D7)
      on completion: result = RemoteResult(ledger RunRef, fetch(ref))   # D10
                     → aggregate_key per key (D8) → remote outcome
          pass     → trust.attest(entry(b), k, boundary, ref.tree, local cmd_hash, result)
                       accepted → rc 0 for this gate only; written to no local runs/,
                                  verdicts/ or carried/ record (D4 invariant)
                       advisory (any reason) → post-execution 75: re-route k (D7)
          red      → re-route k with every remote excluded (D7)
          unknown  → post-execution 75: re-route k with every remote excluded (D7)
      on timeout: cancel where set; post-execution 75: re-route k with every remote excluded
  # "re-route with every remote excluded" runs k on a local entry; that local run is k's result
  fail-fast (BH_VALIDATION_FAIL_FAST) on a blocking result: start no new key anywhere and
      cancel open remote runs of this gate (where cancel is set)
  shadows: group the routes' shadow backends; submit one advisory request per backend;
      the gate never waits on a shadow; results go to ingest_advisory on completion
  aggregate with the existing policy loop (_blocks): 0 green; 75 blocks required keys only;
      any other non-zero blocks
```

**A remote gate key is green only if the trust seam accepts it at return time.** A passing
`aggregate_key` is necessary, not sufficient: the key's rc is `0` only when `trust.attest`
accepts the key attestation and every shard verdict it covers, re-checking at that moment
everything the trust ADR makes counting depend on (signature against the retained bundle,
validator pin, fence, freshness, the key allow-list, the column filter for this boundary, and
`cmd_hash` equal to the hash of the key's command in the **local** catalog, passed in by the
router and never read from the verdict, and the tree equal to the locally computed tree of the
run's `RunRef`, never a tree a verdict names; D10). Any advisory-only answer (a check fails or
cannot be evaluated, the trust mode is `shadow`, the column is no longer in `accept_at`) is a
post-execution `75`: the key is re-routed with every remote entry excluded, so a `local` entry
decides it (D7). No remote green is ever turned into `0` by the router alone.

**Invariant: an accepted remote result never enters the local ledger.** When `trust.attest`
accepts a remote key, the router sets that key's rc to `0` for the current gate's aggregate and
writes nothing for it to the hive's local validation ledger: no run record under the private
`validation/runs/` root (`validation_records.py:216`), no verdict under
`<git-private>/validation/verdicts/` (`validation_ledger.py:338`) and no carry under
`<git-private>/validation/carried/` (`:361`). Those directories are what
Attested Green reads: `attested_green` and its carried-or-current check
(`selective_validation.py:224-265`, through `validation_ledger.key_verdicts`) read only the
local ledger, so a remote result written there would be indistinguishable from a local run at
every later boundary, with no column filter. A counting remote result is persisted only through
the trust ADR's attested store, behind its column filter (its section 6c), or not at all. This
is the router's half of the trust ADR's own invariant (its section 6d: a remote verdict never
writes `runs/`, `verdicts/` or `carried/`), which an accepted rc `0` must not bypass. The
implementation owes a test: a gate in which a fake trust seam accepts a remote key leaves no run
record under `runs/` that covers that key, no `verdicts/<tree>/<cmd_hash>.json` and no
`carried/<tree>/<cmd_hash>.json`, and `validation_ledger.key_verdict` for that key and tree
still returns `absent`.

Under today's advisory trust `remote` is always empty, so the gate path is exactly today's, and
routing changes only where shadows run. The remote gate branch is built and tested against the
fake backend and a fake trust seam, but is reachable only after `bh-buazy` / `bh-9isos` let
some entry count at some column.

### D5. `accepts` semantics

- **`keys`**: exact attest key names. Absent means every key. An empty list is refused (it can
  never match and hides a mistake). Names must exist in the hive's key catalog.
- **`max_expected_s`** matches when the key's expected wall is at most the value. Expected wall
  is, in order: the median of the command's newest 20 real executions on this hive
  (`validation_records.command_durations`, keyed by `cmd_hash`, the same source
  `cheapest_first` uses); else a declared `work.attest.keys[].resources.expected_s` override;
  else **unknown**. The built-in seed table `validation_reservations.DEFAULT_EXPECTED_SECONDS` is
  **not** used: it is from the 2026-09 sizing campaign and says `stateful` 289 s where today's
  measured median is 461 s (`bh-dv4eo` E1), so a 300 s filter would send `stateful` where short
  keys belong. Unknown matches only when `unknown_duration: match`; the default `skip` falls
  through to the next entry (a never-measured key is treated as possibly long).
- **Expected wall is a size class, measured locally, on every entry.** Remote walls are not
  recorded per key and the router does not predict them. On a remote entry `max_expected_s`
  still compares the key's **local** expected wall, as a size class ("keys that take at most
  N s here"). The usual shape filters on the local entry first (the draft's `factory-local`,
  `max_expected_s: 120`) and lets longer keys fall through to a remote entry with no duration
  filter. Remote duration is bounded by the entry's `timeout`, sized from `bh-dv4eo`'s cold
  figures.
- **`host_brake`** lists the levels the entry accepts. The level is read from a **sensor-backed**
  host brake reading (`bh-6a76l.1` sensor + `bh-6a76l.3` levels, amended below). Until that
  exists, and under engine `slots`, the reading is `unknown`. `LocalEngine` starts at `GREEN` and
  only `set_brake` moves it, so its `status().brake` is not evidence; reading it as green would
  make `host_brake: [green]` match on a thrashing host. `unknown` matches only an entry that
  lists `unknown`. With the operator's draft table, `factory-local` therefore never matches
  until the sensor ships, and every key falls through to `factory-local-any`: the same
  placement as today.
- The filter applies to any type. `accepts: { host_brake: [amber, red, kill] }` on a remote
  entry means "offload only when the host is braked".

### D6. Eligibility, health and capacity per type

| | `local` | `gh-actions` | `gitea-act` |
|---|---|---|---|
| **Eligible** (static) | `accepts`; `trust.counts` (always true for `local`) | `accepts`; `trust.counts(entry, key, boundary)`; every `shards` key is shardable (D2) | as `gh-actions` |
| **Healthy** (cached `health_ttl_s`) | the host's engine resolves (`slots` always does; `local` may fall back to `slots` through `FailoverBroker`, still healthy) | `gh` present and authenticated for `repository` (or `token_ref` resolves); the workflow is registered (`gh` lists it; the first push registers it, `bh-dv4eo` E7); not in cooldown | `GET /api/v1/version` ≥ 1.26.0 (1.26.2 for runner v6); `token_ref` resolves; the workflow exists at the dispatch ref; an online runner carries every `runner_labels` entry (endpoint UNVERIFIED, `bh-uf4cd` E4, E6); not in cooldown |
| **Capacity** | never full unless `max_queued` is set and `status().queued >= max_queued` | in-flight jobs on this entry + `jobs_for(key)` ≤ `max_parallel` | same rule |
| **In-flight count** | the engine's own | the route ledger (D7), host-wide, counting shard + collect jobs of open requests | same |

- A remote **at capacity is skipped, not queued**: the next entry takes the key now rather than
  waiting behind another candidate on the runner. The account-wide GitHub limit also counts
  runs this host cannot see; those show up as queue time, which the `timeout` covers.
- **Circuit breaker:** `unhealthy_after` consecutive `75` results from one remote entry mark it
  unhealthy for `cooldown_s`, so a broken backend stops costing a timeout per key. Advisory-only
  trust answers do not count toward it (the backend worked; its verdict did not qualify).

### D7. Timeouts, `75` and retries; the route ledger

- **Two kinds of remote `75` (UNKNOWN), split by whether the key's code may have run.**
  - **Pre-execution:** the push or the dispatch fails (network, API 5xx, auth, a refused ref),
    so no run was requested from the key and nothing can be laundered. Its validate ref is
    deleted.
  - **Post-execution:** everything else that is not a pass the trust seam accepts and not a
    genuine red: the run is not found within the landed `PollPolicy.find_within` (300 s) after
    the dispatch was accepted (unobserved is not proof that nothing ran: the run may still
    appear and fail); the run concludes `cancelled`, `timed_out` or `error`; it exceeds the
    entry's `timeout`; it cannot be fetched (the landed `fetch` refuses a run that is not complete,
    `RemoteRunNotComplete`, `remote_backend_gh.py:400`, `:405`; contract
    `remote_backend.py:21`); the key does not reconcile or is vacuous (D8); a verdict's or the
    producer's identity is refused (D8); or the trust seam answers advisory (D4). The key's code
    may have run, and its outcome may hide a failing shard.
- **Retry a pre-execution `75` on the next eligible entry** (O3-B): the failed remote entry is
  added to the job's `excluded` set and the key is routed again, to any type, at most
  `retry_unknown` times (default 1) per key per gate. When that budget is spent, the key is
  re-routed with **every** remote entry excluded, as below.
- **A post-execution `75` is handled exactly like a remote red: re-route with every remote
  excluded.** It never moves to another remote. Two reasons. Laundering: a timed-out or
  cancelled run whose completed failing shards cannot be fetched (the landed `fetch` refuses an
  incomplete run, above) would otherwise be retried on the next remote until one says green.
  Optional keys: the landed policy loop tolerates `75` on an optional key (`_blocks`,
  `selective_validation.py:111-113`; the aggregate at `:1091-1101`), so a remote `75` that ended
  the key would let an optional key pass a gate with no local run at all. This matches the trust
  ADR's "Green only" (its section 1: a remote red, `error` or `vacuous` verdict never blocks;
  the boundary runs the key locally).
- **Timeout.** A run not complete within the entry's `timeout` is cancelled where `cancel` is
  set, else abandoned to finish on its own; either way the key is a post-execution `75` at once,
  and the gate waits for no grace period. The route ledger keeps the `RunRef`: once the run is
  terminal, a later router pass fetches what exists and ingests it into the advisory store for
  the disagreement report, never into the gate (as for an orphaned shadow, below).
- **Run not found.** The same holds for a run not found within `find_within`: the key is a
  post-execution `75` at once, the route ledger keeps its `RunRef` (whose `run_id` is still
  unset, so a later pass looks the run up by the landed correlation, `remote_backend.py:12`),
  the validate ref is left to the landed pruning, and a run that later appears and ends is
  fetched and ingested into the advisory store, never into the gate.
- **Retry a local `75` on the same entry.** A `75` from a `local` entry (a brake kill under
  `bh-6a76l.3`, a lost lease) is the landed "exit 75: only that key retries" of `bh-7s67j.3`:
  the key re-runs on the same entry, within the same `retry_unknown` budget. A local entry is
  never added to `excluded`, so a table whose only local entry is the catch-all can still retry
  there. Only remote entries enter `excluded`. A second local `75` leaves the key at `75`: it
  blocks a required key, an optional key is tolerated (as today, after a local run), and the
  line is loud either way.
- **A remote red never moves to another remote, and never blocks by itself.** Re-running a
  failing key on another remote until one says green is flake laundering (the same reason
  `validate_subset` is never used on an attesting run). The trust ADR also makes a remote red
  non-blocking (its section 1, "Green only": a host-coupled failure on a runner must not refuse a
  tree that is green on the factory). Both hold with one rule, shared with post-execution `75`s:
  the key is re-routed with **every** remote entry excluded, so it runs on a `local` entry, the
  same run it would have had without routing; that local result is the key's result. This
  re-route does not consume `retry_unknown`, because it is the authoritative run, not a retry.
  The disagreement is printed and recorded on the advisory record. A remote red is not a
  blocking result for fail-fast; the local run's red is. If no `local` entry admits the key, the
  key is `75` (D4's static check makes that a configuration error first).
- **So a remote outcome never ends a gate key.** A key ends only at a trust-accepted remote
  green or at the result of a local run (or at `75` when a `local` entry is dynamically
  exhausted, below).
- **Dynamic exhaustion** (every statically eligible entry unhealthy or at capacity) gives
  `75` with every entry's skip reason printed. **Static no-route** is a config error (D4).
- **The route ledger** (`<git-private>/validation/routes/<backend>/<job>.json`, written
  atomically under a lock, host-wide) records each open remote request: its `RunRef`, entry
  name and type, purpose, owner (pid + start token of the requesting `bh`), keys and job count.
  It is the in-flight count for capacity, and it is what replaces a lease owner for remotes: a
  router that starts and finds an entry whose owner is dead cancels a gate-purpose run (where
  `cancel` is set) or, for a shadow, lets it finish and ingests it. The validate ref is pruned
  after `prune_after_days` either way (landed).
- Shadows never retry and never block.

### D8. Shards and per-key verdicts

- `shards` is a property of a **remote entry**, not of the key: a 4-vCPU runner needs
  `stateful` × 4 and `integration` × 8 (`bh-dv4eo` item 7); the factory does not. Local
  sharding stays inside the key command (`bh-0pjeb`, `validation-key-sharding.md`), behind the
  same opaque `cmd_hash`.
- **Shard count, backend name, type, labels and `max_parallel` never enter `cmd_hash`** or any
  verdict key. Remote shards run the key's own command with the landed shard plugin's arguments
  appended to its one pytest line on the runner (`scripts/validate_shard_plugin.py`, selected by
  `--bh-shard-count`, `--bh-shard-index` and `--bh-shard-durations`, which
  `scripts/validate_runner.py:111-116` builds and `:119-128` appends, failing closed unless the
  recipe has exactly one pytest line). Verdicts stay keyed on (tree, `cmd_hash`).
  A routed local run must record a run record and ledger verdict identical to an unrouted one
  (a test the implementation owes).
- **One outcome per key** from a remote run, `aggregate_key(request, fetched)`, built only from
  the landed contract: identity-checked verdicts (`verdict_identity_problem`), then for a sharded
  key `reconcile_shards` against its collect document:
  - every shard `pass` and the key reconciles → **pass**, which is only a candidate for `0`:
    the trust seam decides (D4);
  - any shard a genuine `fail` → **remote red** (even if the set does not reconcile:
    `unreconciled` keeps a genuine fail, `remote_backend.py:328-339`); handled by D7;
  - anything else → **unknown**, a post-execution `75` (D7): a missing shard, unreconciled
    counts, `error`, identity refused, and **vacuous**. Vacuous is `75`, not red, because that
    is the landed behaviour: `reconcile_shards` reports a collect of 0 tests as a problem
    (`remote_backend.py:287-288`) and `unreconciled` then forces every non-`fail` outcome to
    `error`. It matches the trust ADR too (a vacuous remote verdict is never an attestation and
    never blocks). A key that ran nothing proves nothing, so it is never green; the `75`
    re-routes it with every remote excluded, so a `local` entry decides (D7).
- The advisory store keeps its per-shard records unchanged. Aggregation is computed, not stored,
  until the trust ADR's attested store exists (its section 6c).
- **Name and type.**
  - **v1 (landed, advisory): `backend` = the type.** The runner writes `gh-actions` from its CLI
    default (`bootstrap/remote_validation.py:216`) and the adapter compares it with
    `RunRef.backend`; the request and verdict schemas stay v1. Under the migration of D1 the
    entry is named `gh-actions`, so name and type coincide, which is what the trust ADR's
    "today the config value `gh-actions`" says. The instance name of a routed run comes from the
    route ledger, and `ingest_advisory` gains a `backend_name` argument stored on the record (an
    additive store change; the store's record check and its schema number follow
    `bh-euyxw3`'s rule).
  - **The signed shape (the trust ADR's `remote-verdict-v2` / `remote-attestation-v1`):** the
    router passes the entry's **name** as a dispatch input; the signer echoes it in
    `producer.backend`, with `producer.type` from the validator. On return the router
    cross-checks `producer.backend` and `producer.type` against the route ledger entry that
    dispatched the run (name and type) **before** it calls the trust seam. A mismatch is an
    identity refusal: a post-execution `75` (D7), never accepted, logged as an identity
    failure. The ledger stays the authority for which entry ran the job; the echoed name only
    has to agree with it, so a remote cannot claim to be another instance.
- **Extension to `RemoteBackend`:** an optional `cancel(ref) -> None` (idempotent), advertised
  by the `cancel` capability, so fail-fast and timeouts can free remote slots. `gh-actions`:
  `gh run cancel`; `gitea-act`: `POST …/actions/runs/{run}/cancel` (`bh-uf4cd` E4).

### D9. Secrets: `token_ref` through fnox

- Config holds only `token_ref: fnox:<profile>/<key>`. The fnox config file path is host-local
  (`fnox_config`, absolute, set in `host.yaml`), as `HqFnoxRef.config_path` is today. A shared
  routing table names the reference; each host supplies the file.
- Resolution uses the existing `FnoxBroker` (fixed fnox 1.36.0 contract, bounded deadline) at
  call time, per call. It lives today in the HQ SQL transport (`hq_sql_transport.py:150`) and
  raises that module's `SqlTransportError`, so reusing it needs a behaviour-preserving
  extraction to a neutral module with a neutral error first (implementation bead 1). The
  value goes only into the child's environment (`GH_TOKEN` for `gh`) or the HTTP client's
  `Authorization` header. It is never written to the route ledger, a
  record, a log or an exception message, and adapter output passes through
  `remote_push.redact`, as landed.
- `gh-actions` without `token_ref` keeps the landed behaviour (`gh`'s own auth). `gitea-act`
  requires one.
- An unresolvable reference makes the entry unhealthy with a value-free reason
  ("fnox credential for `gitea-home` unavailable"); the router moves on.

### D10. The trust seam

```text
@dataclass(frozen=True)
class BackendEntry:                  # what the router passes; built from the routing entry
    name: str                        # the routing entry's name (trust config is keyed by it)
    type: str                        # local | gh-actions | gitea-act (hyperqueue, k8s-kueue reserved)
    dispatch_shape: str              # local: in-process; remote: the entry's `dispatch`
                                     # (candidate-ref | main-with-input); a reserved type adds
                                     # its own shape (e.g. worker same-host | cross-host)

Column = Literal["submit", "merge", "molecule", "union", "postland", "finish"]

def landing_boundary(phase: str, target_ref: str | None,
                     integration_branch: str) -> Column: ...       # owned by bh-buazy (D4)
                     # allow-list on normalised full refs; target_ref passed by the caller

@dataclass(frozen=True)
class RemoteResult:                  # what the router hands to attest; landed types only
    ref: RunRef                      # from the route ledger, as submit returned it: tree and
                                     # commit computed from local git (remote_push.py:298-299)
    verdicts: tuple[RemoteVerdict, ...]  # exactly what RemoteBackend.fetch(ref) returned:
                                     # identity-checked, and for a sharded key already
                                     # reconciled against its collect document, or marked
                                     # `unreconciled` (remote_backend.py:18-29)

class TrustPolicy(Protocol):          # built per hive, from that hive's effective config
    def counts(self, entry: BackendEntry, key: str, boundary: Column) -> bool:
        """Static: may a gate verdict from this entry for this key count at this column?"""
    def attest(self, entry: BackendEntry, key: str, boundary: Column, tree: str,
               cmd_hash: str, result: RemoteResult) -> Accepted | Advisory:
        """At return time: does this run's result count? Advisory carries the reason."""
```

- **`tree` and `cmd_hash` are the client's, never the verdict's.** The router passes `tree` =
  `result.ref.tree`, the tree it computed from local git when it built the request, and
  `cmd_hash` = the hash of the key's command in the local catalog. Every tree comparison the
  trust ADR makes (its condition 6: the attested tree T comes from local git, never from the
  verdict) compares the verdicts and the signed attestation against that argument. A verdict or
  attestation that names another tree is an identity refusal (row 13), and its own `tree`
  field is never read as T. The collect documents are consumed inside `fetch` by the landed
  contract, so `RemoteResult` carries their effect (reconciled or `unreconciled` verdicts) and
  no separate collect field. The signed shape's bundle and attestation are the trust ADR's
  additions to this value (its sections 5 and 6); this ADR fixes only the two landed fields.

- **Owned by `bh-buazy`.** The trust ADR owns `landing_boundary`, both methods and their real
  implementation: `counts` reads `work.validation_trust.<entry.name>` (`mode: accept`, the
  column in `accept_at`, the key in `accept_keys`) and the type-and-shape bound of its section 2
  table (`gh-actions` with `dispatch_shape: candidate-ref` is advisory at every column);
  `attest` runs its section 1 conditions and section 5 verification. A policy built for a hive
  whose effective `work.landing` is `pr` or whose effective `work.validation` is `loose` answers
  `counts` false for every **remote** entry, key and column (its condition 13, evaluated per
  hive; D3). This ADR only calls them.
- **`counts` is true for every `local` entry at every column in every hive**, `pr` and `loose`
  hives included, with no trust entry (a `local` entry may not have one: the trust ADR refuses
  `local` as a trust `type`). The trust config, the section 2 type-and-shape table and condition
  13 apply to remote types only. The real policy keeps this answer of `AdvisoryOnly` for `local`
  unchanged, so D4's static check, which needs a `local` entry at `finish`, holds in every hive
  under every trust configuration.
- Today's only implementation, `AdvisoryOnly`, answers `counts` with `entry.type == "local"`
  for every key and column, and `attest` with `Advisory("remote verdicts are advisory")`.
  `bh-9isos` decides whether the real one applies.
- The router never reads a trust setting of its own, and the routing schema has none (D3). No
  routing field can make a remote verdict count, so no routing mistake can.
- When an entry starts to count, two things stay the trust ADR's, not this one's: what a
  counting remote result is written as (its attested store, section 6c), and which keys may
  count while `bh-q442v` rows 6–12 are open (its `accept_keys`, empty by default). What this ADR
  fixes is the negative: the router writes an accepted remote result to no local `runs/`,
  `verdicts/` or `carried/` record (the invariant of D4), so the attested store is the only
  place a counting remote result can persist.

## Operator decisions (decided 2026-12-13)

Decided by the operator with DECISION `bh-9isos` (GO, stage 1): **OD1 = option A (inert only)**;
**OD2 = accept all proposed departures**. The trust ADR (`bh-buazy`, at `31c082765`) records the
same two decisions (its "Operator decisions" 1 and 2). The option tables are kept for the record.

**OD1. Condition 13 enforcement in a `pr` or `loose` hive.** Fixed either way: in a hive whose
effective `work.landing` is `pr` or whose effective `work.validation` is `loose`, `counts` is
false for every remote entry, key and column, and true for every `local` entry (D3, D10). The
open question is whether a routed `accept`-mode remote entry in such a hive is also refused.

| Option | What happens | Consequences |
|---|---|---|
| **A. Inert only** | `counts` false for every remote entry; `bh doctor` notes each `accept`-mode entry the hive routes as inert there; nothing is refused | The hive loads and gates run, every gate key on a `local` entry; shadows run as `advisory_shadow` says. A fleet trust change to `accept` never breaks a `pr` or `loose` hive. The only signal is doctor's note, so an operator may believe an entry counts in that hive when it does not; the cost is lost offload, never a wrong green |
| **B. Inert plus a per-hive refusal** | as A, and additionally `problems()` on the hive's effective config refuses its routing when it routes an entry whose trust `mode` is `accept` | Loud at load, at `bh doctor` and before any key runs: that hive's gates refuse (exit 2) while routing is enabled there. Because `work.validation_trust` is global-only, one fleet edit that sets an entry to `accept` refuses routing in every `pr` or `loose` hive that routes it, until each such hive drops the entry from its `backends` list or disables routing. Adds one `problems()` rule (implementation item 1) and turns failure row 33 into a refusal |

Both options fail closed: neither lets a remote verdict count in such a hive. They differ in
loudness and in blast radius.

**OD2. Routing-schema departures from the operator's draft.** The [deviations
table](#d3-schema-pydantic-level) in D3 lists each departure (`repository`, `ref_prefix` under
`refs/heads/validate/`, `shards`, the identifier `token_ref` key, `.yaml`, the `dispatch` field,
and the rest) with its reason and the consequence of keeping the draft. The operator may accept
all, accept per row, or keep the draft per row; the implementation molecule follows the answer.

## Failure modes

| # | Situation | Behaviour | Fails |
|---|---|---|---|
| 1 | Routing enabled, a gated key has no entry that can take it as a gate job at some column its phase can reach (keys filter, trust) | refused at load, doctor and before any key runs; exit 2; every key, column and entry reason printed | closed, loud |
| 2 | Every statically eligible entry unhealthy or at capacity at run time | key `75`; reasons printed; required blocks | closed, loud |
| 3 | A remote entry would be first for a gate key but `trust.counts(entry, key, boundary)` is false | skipped with "verdicts are advisory"; next entry (a `local` catch-all) runs it; shadow dispatched if enabled | closed (never counts a remote) |
| 4 | Phase `merge` whose target is the integration branch: a standalone bead onto `main` (`base` at `work_merge.py:1651`), or a batch `merge --group` onto `main` (`main_gate` not passed) | `landing_boundary` gives `finish` (its row 2), never `merge`; `counts` is false for every remote, so the key runs on a `local` entry. Tests owed: phase `merge` with `target_ref` = `main`, = `refs/heads/main`, and = `None`, each against `integration_branch` given both ways, routes no gate key to a remote entry that accepts at `merge` | closed |
| 5 | Any caller that passes no target (today: every caller; `main_gate` is never read as a target) | `finish`; remote entries never take a gate key | closed |
| 6 | A remote entry with `dispatch: candidate-ref` (phase 1) listed in trust config | `counts` false at every column: trust ADR section 2 for `gh-actions`, and for `gitea-act` under amendment (d) (adopted in its section 2 at `12c20f0fe`); it only ever runs shadows | closed |
| 7 | No duration history and no declared override | `unknown`; `max_expected_s` entries skip unless `unknown_duration: match`; never the stale seed table | closed toward the next entry |
| 8 | No sensor-backed brake (engine `slots`, or `bh-6a76l.3` not landed) | reading `unknown`; `host_brake` lists without `unknown` do not match | closed toward the next entry |
| 9 | Remote push or dispatch fails (network, API 5xx, auth) | pre-execution `75`; retry on the next eligible entry (any type) within `retry_unknown`, then a `local` entry; counts toward the circuit breaker | closed |
| 10 | Run not found within 300 s after an accepted dispatch (unobserved, not proof that nothing ran) | post-execution `75`: re-routed with every remote excluded, so a `local` entry decides; the route ledger keeps the `RunRef`, the ref is pruned as landed, and a run that later appears is ingested into the advisory store once terminal, as row 11; counts toward the circuit breaker | closed; no remote retry, so an unseen failing run is never laundered |
| 11 | Run exceeds `timeout` | cancel where possible, else abandon; post-execution `75` at once: re-routed with every remote excluded, so a `local` entry decides; no grace wait; the ledger ingests the run's results into the advisory store once it is terminal | closed; no remote retry, so a lost failing shard is never laundered |
| 12 | Run ends `cancelled` / `timed_out` / `error`, or cannot be fetched (`RemoteRunNotComplete`) | a genuine `fail` among fetched shards → row 15; else post-execution `75`: re-routed with every remote excluded | closed |
| 13 | Verdict names another tree, commit, run or type, or (signed shape) `producer.backend` / `producer.type` differ from the route ledger entry | identity refusal; post-execution `75`; logged as an identity failure; re-routed with every remote excluded | closed |
| 14 | Shards missing, counts do not sum, collect missing, or the key vacuous (0 tests collected) | `unreconciled` → `error` on every non-`fail` shard → post-execution `75`; re-routed with every remote excluded (a `local` entry decides) | closed (never green) |
| 15 | A shard fails genuinely (identity-checked) | remote red: never sent to another remote; re-routed to a `local` entry, whose result is the key's (trust ADR: a remote red never blocks); does not consume `retry_unknown`; disagreement printed | closed (no laundering) |
| 16 | A remote key passes `aggregate_key` but `trust.attest` answers advisory (signature, pin, fence, freshness, allow-list, column, `cmd_hash`, or a check that cannot be evaluated) | post-execution `75` with the reason; re-routed with every remote excluded; not counted by the circuit breaker | closed |
| 17 | A `local` entry returns `75` (brake kill, lost lease) | re-run on the same entry within `retry_unknown`; local entries never enter `excluded` | closed |
| 18 | Requesting `bh` dies with a remote run open | route ledger keeps the `RunRef`; next router start cancels a gate run or ingests a shadow; ref pruned after `prune_after_days` | no orphan slot |
| 19 | Account-wide GitHub limit used by runs this host cannot see | jobs queue on GitHub; queue time shows; `timeout` bounds it | bounded |
| 20 | `token_ref` unresolvable, or no `fnox_config` on this host | entry unhealthy, value-free reason; next entry | closed, no secret printed |
| 21 | A literal secret placed in config | refused by the `token_ref` grammar; no other field takes one | closed at load |
| 22 | Both `validation_remote` and `validation_routing` enabled | refused (`problems()`) | closed, loud |
| 23 | `shards` on a `local` entry, for a key the entry does not accept, or for a non-pytest key | refused (`problems()` on the effective section; the shardability check at the static route check) | closed |
| 24 | `gh-actions` entries on one owner sum above 20 `max_parallel` | refused (`problems()`) | closed |
| 25 | A `work.validation_trust` entry whose name matches an effective routing entry of a different `type`, whose `type` is `local`, or that is set in a per-hive or host layer | refused (`problems()`, or the trust ADR's validator for `local`) | closed, loud |
| 26 | A host layer that adds, removes or reorders a backend, or sets `enabled: true` | refused by the landed fleet-override check (only `enabled: false` and `fnox_config` are host-settable) | closed at load |
| 27 | Fail-fast red while remote runs are open | no new key starts; open runs of the gate cancelled where `cancel` is set, otherwise finished and ignored (the gate is already red) | closed |
| 28 | Nested request under `BH_VALIDATION_LEASE` | never routed; parent's engine serves it | as today |
| 29 | `gitea-act` `timeout` above the instance's `ENDLESS_TASK_TIMEOUT` (3 h) | doctor warns; the server stops the task first, which surfaces as row 12 | closed |
| 30 | A Gitea mirror holding the repo's tags without `WORKFLOW_DIRS = .gitea/workflows` | adapter precondition (`bh-uf4cd` Rec. 5): doctor flags it; dispatch only to a repository the operator confirms | operator's |
| 31 | A remote key that disagrees with the factory on host couplings (`bh-q442v` rows 6–12) | advisory noise today; the trust ADR keeps them out of `accept_keys` until fixed; `accepts.keys` can also exclude them | out of scope here |
| 32 | A target outside the allow-list: phase `merge` onto a bead branch or any ref that is not a `wt/bead/epic/<id>` container, an unnormalisable ref (a tag, a sha, a remote-tracking ref), or `review` of an epic container | `landing_boundary` row 7 (row 1 for an unnormalisable ref): `finish`; no remote takes the key as a gate job. Tests owed for each, and for `main` versus `refs/heads/main` as target and as integration branch | closed |
| 33 | A hive whose effective `work.landing` is `pr` or whose effective `work.validation` is `loose` (its own overlay may set it) routes an entry whose trust `mode` is `accept` | `trust.counts` answers false for every **remote** entry, key and column in that hive (D3, D10), so every gate key runs on a `local` entry, for which `counts` stays true; `bh doctor` notes the `accept`-mode entry as inert there. Whether that hive's routing is also refused by `problems()` is [Operator decision OD1](#operator-decisions-decided-2026-12-13) | closed (counts no remote); loud only in doctor unless OD1 picks the refusal |
| 34 | A `work.validation_trust` entry whose name no routed entry of this hive carries | inert in this hive: never consulted; `bh doctor` notes it; nothing refused | closed (counts nothing) |

## Consequences

1. **Nothing changes by default.** Routing is off; with it on and today's trust, gates run
   exactly where they run now and only advisory shadows move. Local memory pressure and gate wall
   time improve only after `bh-9isos` lets some entry count at some column, and then only at
   `submit` and container `merge` (the trust ADR's stage 1): every validation whose target is the
   integration branch stays local. In a hive whose effective `work.landing` is `pr` or whose
   effective `work.validation` is `loose`, no remote verdict counts at any column and every gate
   key runs on a `local` entry; OD1 decides only whether that hive's routing of an
   `accept`-mode remote entry is also refused.
2. **One remote contract.** The router reuses the landed request, verdict and collect schemas
   (v1, unchanged), `RemoteBackend`, `reconcile_shards` / `unreconciled`, `PollPolicy` and the
   advisory store. It extends `RemoteBackend` with `cancel`, the store with `backend_name`, and
   adds a `gitea-act` adapter. It supersedes `work.validation_remote` once shipped.
3. **One boundary function, one trust seam, both the trust ADR's.** The router imports
   `landing_boundary` and calls `TrustPolicy.counts` / `attest`; it maps no phase and reads no
   trust setting.
4. **The broker package stays single-host.** Routing is beadhive code; `BrokerPort`, the job
   model and `FailoverBroker` are unchanged.
5. **Attested Green unchanged.** Verdicts stay keyed on (tree, `cmd_hash`); nothing about the
   route enters either. The local ledger (`runs/`, `verdicts/`, `carried/`) holds local runs
   only: a remote result the trust seam accepts is never written there, only to the trust ADR's
   attested store or nowhere (D4's invariant, with its test).
6. **A route ledger appears** under the hive's git-private validation directory, host-local, for
   capacity, orphan handling and the producer-name cross-check.
7. **`bh doctor` grows a routing report**: each entry's static eligibility per reachable column,
   health, capacity, the brake reading and its source, and the static-check result.
8. **Cost while advisory.** Every shadow is extra remote work on top of an unchanged local gate,
   one shadow per gate key at most, on the first remote the seam stopped (D3), so a second
   `trust.mode: shadow` entry gathers evidence only for keys the earlier remotes skip.
   `advisory_shadow: false` turns shadows off.

### What this ADR chose not to do

- No `phases` filter in `accepts`, and no phase-to-boundary mapping of its own: the column is
  `landing_boundary`'s answer, and a second mapping in routing code or config could disagree
  with the trust ADR's.
- No trust field in the routing schema (`work.validation_trust` is a sibling, D3).
- No remote queueing: at capacity means skip (D6).
- No routing of nested jobs, and no per-key `backend` field on attest keys.
- No migration of `work.validation` to a mapping (O1).
- No merge-by-name of `backends` across layers (D1).
- No decision on what a counting remote verdict is written as, or which entries count:
  `bh-buazy` and `bh-9isos`.
- No HyperQueue or Kubernetes type: reserved names only, under the broker ADR's adoption bar.

## Beads to depend on or amend

**Proposed, not applied.** This bead edits no other bead and comments on none. On GO,
`/bh:replan` applies these and files the implementation molecule.

| Bead | Relation | Proposed amendment |
|---|---|---|
| `bh-fmuqq.1` (broker port + job model) | **superseded** by `bh-uljpc` (closed; the port, job model and slots engine landed there) | Close as superseded on replan. Carry forward one standing rule: routing lives in beadhive above the port, and the package must not grow remote or routing code (the package's no-`beadhive`-import rule already enforces it). |
| `bh-rpnfx.4` (per-host backend selection, fallback) | **extend, not supersede** | Scope to the engine behind a `local` routing entry on one host (native → slots fallback). Narrow "fall back to the next available backend" to engines on this host; cross-host fallback is the routing table's trailing entry. Add to its doctor acceptance: report the routing table ([Consequences](#consequences) item 7). |
| `bh-7s67j.1` (key resources + `runner`) | keep, narrow | Its `resources` half landed under `bh-9oc32` (`AttestKeyResourcesConfig`, `modules/config/contracts.py:570-595`, including `expected_s`, which D5 reads); the remaining scope is the `runner` profile. `runner` is a runner profile, not a placement; AttestKeyConfig gains no backend field. |
| `bh-7s67j.2` (export the grant through runner profiles) | keep, add | Expose from the runner profile whether a key is shardable on a remote (exactly one `pytest_with_report.py` line, the precondition `scripts/validate_runner.py` enforces), for D6's static eligibility. |
| `bh-7s67j.3` (keys side by side, longest first) | keep, amend | Its side-by-side core landed as `bh-qhrl6`. Remaining scope: the exit-75 retry ("only that key retries") is the router's local rule (D7: a local `75` re-runs on the same entry within `retry_unknown`), implemented once and used by both; the receipt-identity test extends to "a routed local run records exactly what an unrouted one does". |
| `bh-6a76l.3` (brake levels) | **dependency** for `accepts.host_brake` | Add a host-level brake reading usable under any engine (`level`, `source: sensor\|manual`, `age_s`). The router treats anything but a fresh sensor reading as `unknown`. Level names match `BrakeLevel`. |
| `bh-6a76l.1` (availability sensor) | dependency of `bh-6a76l.3` | None beyond the above. |
| `bh-upbfl` (admission port) | keep, unchanged | It is a behaviour-preserving extraction, so it gains nothing here. Local placements go through the port it extracts. "Take the identity lock without a host slot, so a remote gate placement holds identity but never a slot" is a **new follow-up bead** in the implementation molecule (item 8), after `bh-upbfl` lands. |
| `bh-7oo93.6` (move work/routing/attestation config models) | sequencing only | If it lands first, `ValidationRoutingConfig` and `ValidationTrustConfig` go in the owner module it creates; otherwise they are defined beside `RemoteValidationConfig` and moved with that family. The name is `ValidationRoutingConfig` to avoid confusion with hive routing config. No dependency edge needed. |
| `bh-fmuqq.4` (route admission through the broker) | related | None: the router calls admission for local placements and nothing else. |
| `bh-buazy` (trust ADR) | **owner of the boundary and the seam**; aligned with `wt/bead/issue/bh-buazy` at `31c082765` | Not edited here. Every amendment this ADR proposed to it is **adopted at `31c082765`**, which owns the four shared definitions of the round-4 shared cross-ADR spec (`disp/gha`) and states them with the meaning this ADR imports: **(a)** `landing_boundary(phase, target_ref, integration_branch) -> Column` as one shared pure function with the allow-list contract on normalised full refs and an explicit `target_ref`, never derived from `main_gate` (D4): adopted at `31c082765` (its "Terms" and section 6 code gap). **(b)** the two-call seam `counts(entry, key, boundary)` and `attest(entry, key, boundary, tree, cmd_hash, result)`, with `counts` true for every `local` entry at every column in every hive and false for every remote entry in a `pr` or `loose` hive (D10): adopted at `31c082765` (its sections 2 and 6, "The trust seam"). **(c)** the trust block at `work.validation_trust.<entry-name>`, global layer only, with unrouted trust names inert per hive and only a name match with a different `type` refused (D3): adopted at `31c082765` (its section 8); the condition-13 refusal is OD1 in both ADRs. **(d)** the `gitea-act` signing-service row requires `dispatch: main-with-input`: adopted at `31c082765` (its section 2). **(e)** `producer.backend` is the routing entry's name, cross-checked against the route ledger before verification (D8): adopted at `31c082765` (its sections 1 and 6). |
| `bh-9isos` (DECISION) | gates the remote gate path | Not touched. On GO with advisory scope only, the implementation molecule ships D1–D9 with `AdvisoryOnly`. |
| `bh-5mdar.6` (broker ADR decision) | coordination | The addendum to its ADR is Accepted 2026-12-13; it changes no existing text or decision of that ADR. |
| `bh-0pjeb` (local sharding) | related | Local sharding stays inside the key; remote `shards` are per entry. Both keep `cmd_hash`. |
| `bh-lzr6j6` (surface the advisory lane) | related | Its surface also shows `backend_name` and the shadow's would-have-routed entry. |

**Implementation molecule** (for the replan on GO; one bead each, smallest first):

1. Extract `FnoxBroker` from `hq_sql_transport.py` to a neutral module with a neutral error
   (behaviour-preserving; HQ keeps its `SqlTransportError` mapping), then
   `ValidationRoutingConfig` and `ValidationTrustConfig` + validators + `problems()` (including
   the per-hive cross-checks of D3: a name match with a different type; inert unmatched trust
   entries; and, only if the operator picks OD1's option B, the condition-13 refusal on the
   hive's effective `work.landing` / `work.validation`) + the partition entries of D1 + docs +
   reader-guard entries.
2. `validation_routing.route` / `static_problems` / `aggregate_key` (pure), importing
   `landing_boundary` from the trust ADR's implementation (or a stub with its contract table
   until that lands), with the D4 cases (every row of the allow-list, `main` versus
   `refs/heads/main` as target and as integration branch, an `integration_branch` that cannot be
   normalised), `counts` true for a `local` entry in a `pr` or `loose` hive, the reachable-column
   table and the failure-mode table as tests (rows 4 and 32 first).
3. Route ledger, capacity count, orphan handling, circuit breaker, producer-name cross-check.
4. `RemoteBackend.cancel` + `gh-actions` implementation; `ingest_advisory(backend_name=)`.
5. Executor in `selective_validation._run` behind `enabled`, with callers passing
   `target_ref`; advisory shadows; D7's pre- and post-execution `75` split and its
   every-remote-excluded re-route; receipt-identity test; the D4 invariant test (an accepted
   remote key leaves no local `runs/`, `verdicts/` or `carried/` record).
6. `gitea-act` adapter (`bh-uf4cd` Rec. 1; Forgejo variant), against recorded API fixtures,
   then the server-backed lab of `bh-uf4cd` Rec. 6 if the operator agrees.
7. `bh doctor` routing report; `work.validation_remote` → routing migration note.
8. Admission: identity lock without a host slot for remote gate placements (follow-up to
   `bh-upbfl`); needed only once some entry counts.

## Note 2026-12-14 — a proposed trust-ADR amendment (stage 1b) touches D4 and D10

**Status of the note:** informational. It changes nothing in this ADR. The amendment it points to
is **Proposed**, and acceptance is the operator's (bead `bh-6l46wa.3`).

The trust ADR's
[Amendment S1B (proposed 2026-12-14)](remote-verdict-trust-adr.md#amendment-s1b-proposed-2026-12-14--stage-1b-an-exact-tree-finish-onto-main)
proposes "stage 1b": a top-level `bh work finish` onto the integration branch may accept a
`gh-actions` phase-2 attestation of the exact merge commit it will land, then land that commit
by fast-forward, refusing if `main` moved, `shadow` first. If the operator accepts it, these
parts of this ADR follow the trust ADR, which owns the boundary and the seam:

- **D4, `landing_boundary`.** The function gains a keyword-only `candidate` argument (default
  `None`) and two rows before row 2: a `molecule` validation with a candidate whose target is
  the integration branch is the new column `finish-exact`; a candidate with any other phase or
  target is `finish`. Every existing caller passes no candidate and keeps today's column.
- **D4, the reachable-column table.** `molecule` reaches `molecule`, `finish-exact` and
  `finish`. The static check needs a counting entry at `finish-exact` for every key the
  `molecule` profile selects, and every `local` entry is one (D10), so no configuration that
  passes today fails. `reachable_columns` also needs the new column in its hard-coded column
  order tuple, or the comprehension drops it.
- **D4, the executor.** Implementation item 5 gains the finish path: build the candidate before
  the merge slot, dispatch it, run the other keys locally on its tree, then, under the slot,
  check that `main` and the container have not moved, re-verify and land the candidate by a
  compare-and-swap of the integration branch, updating the tree only in a clone confirmed to
  have `main` checked out. The exact-tree path skips the `postland` stale
  arm, which would otherwise fire whenever the container is behind `main`. A stale candidate
  falls back to today's local finish.
- **D6 and D7, the route ledger and the dispatch group.** The ledger entry for the candidate's
  run records its boundary and the commits it names. A scoped shadow-suppression rule applies:
  while the route ledger holds an entry for a bead, open or released, with boundary
  `finish-exact` on a `main-with-input` routing entry, and `finish-exact` is in that entry's
  trust `shadow_at` or `accept_at`, no advisory shadow is dispatched for that bead, because the
  phase-2 workflow's per-bead concurrency group would let the later dispatch cancel the earlier
  one. Outside that scope D4's shadows are unchanged, including a resubmit's shadow that
  supersedes an older run. The trust ADR amendment's "Open issues" names the same collision for
  stage 1 and leaves it to its own bead.
- **D10, `Column`.** The literal gains `finish-exact`. `counts` and `attest` are unchanged in
  shape; the trust ADR's amendment adds their `finish-exact` rules.
- **Failure modes.** Rows 4 and 5 are unchanged: a standalone bead's or a batch's merge onto
  `main` passes no candidate and stays `finish`, and so does a caller that passes no target.

Until the amendment is accepted and implemented, every validation whose target is the
integration branch stays `finish`, as this ADR states.

## Amendment 2026-12-14 — a configurable validate-ref namespace (bh-am7yv4)

**Status:** Accepted 2026-12-14 by the operator (epic `bh-6fhmnu`, bead `bh-am7yv4`). It amends
"What the spikes measured", D3's `ref_prefix` row and the draft-deviation table's
`ref_namespace` row; nothing else in this ADR changes.

- **New field.** `work.validation_remote.ref_base` and every `gh-actions` routing entry's
  `ref_base` name the namespace a validate ref is pushed, force-updated and pruned under. The
  default is `refs/heads/bh/validate/`, not the top-level `refs/heads/validate/`, so beadhive's
  refs sit in a `bh/` namespace instead of claiming a generic branch name in someone else's
  repository. It is still a branch namespace, so `workflow_dispatch` keeps working (`bh-dv4eo`
  E6 is unaffected).
- **`ref_prefix`** defaults to the effective `ref_base` and must be the base or a sub-prefix of it
  ending in `/`. The safety rule is unchanged; only its root is configurable: the push choke point
  (`remote_push._push`) refuses any computed ref outside the effective base before git runs, and
  re-applies the base hard limits there. A section that sets only a `ref_prefix` under the legacy
  `refs/heads/validate/` keeps the legacy base as its effective `ref_base`, so a pre-amendment
  config keeps loading and pushing where it did.
- **Hard limits** (correctness, not defaults): a base starts with `refs/heads/`, ends with `/`,
  names at least one segment, is a valid ref name, and never equals, contains or sits under
  `refs/heads/main`, the hive's integration branch or `refs/heads/wt/`; `refs/tags/` is impossible
  by the first rule. The field rules are enforced at load, per layer; the prefix-under-base rule and
  the hive's own integration branch are checked on the merged config (`bh config validate`,
  `bh doctor`, the lane and the routed gate), because a fleet base meets a hive's `ref_prefix` and
  `integration_branch` only there.
- **The phase-1 trigger.** `validate.yml` is static YAML read from the pushed tree; this
  repository's moves to `branches: ["bh/validate/**"]`. `bh doctor` flags a hive whose local
  push trigger does not cover the base it relies on, with the one-line fix. `validate-dispatch.yml`
  is `workflow_dispatch` and is not edited, so no validator-digest rotation follows from it (the
  validator file `modules/work/domain/remote_validation.py` does change; see the bead notes).
- **Migration.** For one `prune_after_days` window after the first automatic prune on an upgraded
  host, the prune also deletes refs named exactly `refs/heads/validate/<bead>-<12 hex>` whose tip is
  a lane wrapper commit, and nothing else under the legacy base; then it stops
  ([migration runbook](../runbooks/validation-routing-migration.md#the-validate-ref-base-bh-am7yv4)).
- **The standing push grant** is worded for `refs/heads/validate/*` and must be restated by the
  operator for `refs/heads/bh/validate/*` (and any base a hive sets). This amendment does not
  change the grant.
