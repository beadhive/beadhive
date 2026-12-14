# HQ trust profiles, composable host capabilities, elected tenure and batch bead sync

**Status:** **accepted** (by `bh-qj2x0`, once the trust-profiles molecule `bh-sfp9o` was
assembled; design session 2026-10-09; see [Landing](#landing)) · **Date:** 2026-10-09
**Amended:** 2026-10-10 by the operator replan of `bh-sfp9o` (`bh-sfp9o.3`): the six dimensions
and the capability ceiling per profile, `open` never forwards and warns, frame-ref merges without
`--strategy`, and open question 1 narrowed.
**Amended:** 2026-10-11 by `bh-xwy5x`: open question 1 answered (GO with conditions; section 9).
**Amended:** 2026-12-05 by `bh-x9vnw6` (epic `bh-vx6qni`): shared integration for `open` hives, decided
([amendment](#amendment-2026-12-05-shared-integration-for-open-hives)); its "What the code does
today" section was brought up to date by `bh-pgh1d1` once the code beads of the epic landed.
**Amended:** 2026-12-14 by DECISION `bh-8v5mxc` (accepted by the operator; implementation molecule
`bh-x1g80e`, this text by `bh-28xiw1`): the durability contract of section 5's durable verbs
([amendment](#amendment-2026-12-14-durable-verbs-commit-locally-and-request-a-flush)).
**Accepted:** by `bh-qj2x0`: the status moves to accepted, the beads that landed each part are
named ([Landing](#landing)), and the open questions record a decision where the shipped code makes
one (section 9). Where the shipped behaviour differs from the original proposal, the text says so
(section 10 and [Deviations from the proposal](#deviations-from-the-proposal)).
**Design bead:** `bh-7jq08` (this record) · **Implementation molecule:** `bh-sfp9o`, filed from
this record by `bh plan file`; its children are listed in [Landing](#landing).
**Amends:** [hive-writer-partitioning-adr.md](hive-writer-partitioning-adr.md) §3 (asymmetric
roles) and §4 (`failover_after` per role); [HQ — Authority modes](../HQ.md#authority-modes)
(`bh-taa04`, 0.24.0) becomes one column of the trust-profile table.
**Relates:** [frame-eligibility.md](frame-eligibility.md), [FORWARD-WRITE-PATH.md](../FORWARD-WRITE-PATH.md),
[frame-dolt-server-hq-mode-adr.md](frame-dolt-server-hq-mode-adr.md),
[dolt-first-hq-config-cutover-adr.md](dolt-first-hq-config-cutover-adr.md).
**Supersedes:** nothing. Every invariant of the amended ADRs stands except where this record says
otherwise; the writer fence, placement CAS and conditions 13–18 are unchanged.

## Context

By 0.24.0 HQ in Dolt has four layers that every bead write passes, in order: the fleet
configuration snapshot (`hq.mode: dolt-server`, verified per process), frame authority and
admission (fourteen eligibility predicates, `signed` or `trusted` mode), placement (one
`hq_live_hive_leases` row per hive, CAS on the director credential) and the in-data writer fence
(`bh_writer.epoch` plus triggers, enforced by `guard_primary`). Each layer is correct on its own.
Administering a fleet through them is not, for five reasons the operator hit in October 2026:

1. **Authoring is gated like execution.** A planner or operator host with no bound runtime frame
   is refused with `AUTHORITY_NOT_READY` or `frame ineligible` even for `bh bd create`
   (`bh-bd09o`, `bh-ld32r`, `bh-lzxo8`). The eligibility set has no author-only profile.
2. **Forwarding is half wired.** `host.forward` exists, but passthrough create ignores the
   forward marker, forwarded claims are gated by the local writer, and replicas lack the
   node-local `bh_local_ident` table (`bh-hy2hp`, `bh-0tjiq`).
3. **Adopt needs the director.** A never-placed hive is seeded by hand, CAS-placed with an
   expected revision, then adopted; `bh hq placement` and `bh hive fence` are hidden verbs bound
   through an operator settings file.
4. **Every command talks to HQ.** The configuration snapshot is loaded 11 times and YAML-parsed
   423 times per `bh` process, about 8 s of a 10 s `bh bd show` (`bh-qrsec`), and a transient
   reader failure fails an unrelated local write closed (`bh-kjxe9`).
5. **`trusted` relaxes one layer.** The 0.24.0 authority mode removes signatures and expiry from
   layer 2 only; layers 3 and 4 still require the director credential and writer placement for
   every bead operation, so a single-operator factory still pays the full ceremony.

## Decision

Five changes, designed as one model so that one setting can describe a fleet's trust posture
end to end:

1. **Capabilities, and roles as composable bundles of them.** Eligibility predicates attach to
   capabilities; a host declares a *set* of roles; verbs ask for one capability.
2. **Trust profiles on a spectrum.** `open`, `trusted`, `verified`, `attested`: each sets
   authority, admission, placement, off-primary write policy and tenure cache together, with
   per-knob overrides.
3. **An elected-tenure cache.** A placed frame keeps working against its local Dolt while HQ is
   unreachable, for the length of its tenure, refreshed by the host daemon on a timer rather than
   by every command.
4. **Write policies for non-primary hosts.** `fenced`, `forward`, `open`, chosen by profile and
   overridable per hive.
5. **Batch bead sync.** `hive.sync` settings for batch auto-commit, periodic auto-push and
   auto-pull, run by the host daemon, with the lifecycle verbs that need durability kept
   synchronous.

The operator decisions of 2026-10-10 add six decisions to the list:

1. **A capability ceiling per profile.** `open` and `trusted` remove nothing from a host's role
   set; `verified` and `attested` remove `admin` from any host without the operator key and remove
   self-placement, so `place` is reached only through the director CAS (section 2).
2. **`open` never forwards.** A non-primary write under `open` lands on the replica's own Dolt
   data, is published to `refs/dolt/frame/<id>` and is merged into `main` by the writer.
   `trusted` forwards through per-frame pinned TLS accounts exactly as `verified` does (section 4).
3. **Child create is refused under `open`** until upstream
   [gastownhall/beads#4796](https://github.com/gastownhall/beads/issues/4796) gives frame-scoped
   child ids; top-level create waits on the `bh-xwy5x` decision. This is a correctness limit, not
   a trust knob (section 4).
4. **Frame refs merge without `--strategy`.** A conflict stops that ref's merge, is recorded as a
   typed outcome and is resolved by the operator with a verb (section 4).
5. **A readiness warning under `open`.** Every non-primary write prints one warning per command
   and is counted, so a fleet can see how much it relies on behaviour the next profile refuses.
   The warning is configurable, on by default, and never refuses (section 4).
6. **`open` tenure is bounded.** A configurable ceiling, default 24 h, replaces "unbounded"
   (section 3).

Every key, verb and predicate named below has shipped, with the deviations listed under
[Landing](#landing) and three gaps: top-level create under `open` is still refused (section 9);
the profile does not enforce `attested`'s finite `--duration`; and the profile does not turn on
`attested`'s failover loop (both under
[Deviations from the proposal](#deviations-from-the-proposal)).
The user-facing description is in [HQ](../HQ.md#trust-profiles),
[FRAME-FLEET-MEMBERSHIP](../FRAME-FLEET-MEMBERSHIP.md#host-roles),
[FORWARD-WRITE-PATH](../FORWARD-WRITE-PATH.md) and [CONFIGURATION](../CONFIGURATION.md); those
documents are authoritative for operation, and this record for the reasoning.

## 1. Capabilities and composable roles

A **capability** is the unit a verb asks for. Each capability names the eligibility predicates
it consults; a verb is allowed when the host's effective capability set contains the capability
and those predicates hold. Predicates not listed for a capability are not evaluated for it.

| Capability | Verbs it gates | Predicates consulted |
|---|---|---|
| `author` | `bh bd create`, `update`, `comment`, `dep`, `label`, `close` of planning items; `bh plan file`, `approve` | identity (`current_frame_incarnation`, `beadyard_binding`), `admitted_active`, `not_cordoned` |
| `claim` | `bh work claim`, `resume`, `abandon`, `assign` | `author` + the hive's writer is this host or reachable through the write policy |
| `execute` | `bh work check`, dispatch, validation runs, `bh work next` | `claim` + `authenticated_fresh_heartbeat`, `release_matches`, `conformance_pass`, `capabilities_match_admission`, `hive_requirements`, `available_capacity`, `dispatch_enabled` |
| `publish` | `bh work submit`, `merge`, `finish`, `push_state` | `execute` + `bh_writer` names this frame (the in-data fence, unchanged) |
| `place` | `bh host lease adopt`, `release`, failover | admitted frame with placement rights for the profile (section 2) |
| `admin` | `bh hq authority *`, fleet-config publish, admission of other frames | HQ write access as the profile defines it |

A **role** is a named bundle of capabilities. Roles compose: a host declares one or more in
`host.roles`, and its effective set is the union of the bundles, capped by the fleet trust
profile's ceiling. A single `host.role` string (today's `executor` / `transient` / `viewer`)
reads as a one-element set, so existing manifests need no migration.

| Role | Capabilities | Placement tenure (`failover_after`) |
|---|---|---|
| `viewer` | read only | never placed |
| `planner` | `author` | never placed |
| `operator` | `author`, `admin` | never placed |
| `transient` | `author`, `claim`, `execute`, `publish` | 30 min (unchanged) |
| `executor` | `author`, `claim`, `execute`, `publish`, `place` | 60 min, floor 45 min (unchanged) |
| `director` | `place`, `admin` (placement half) | never placed |

Rules:

- **Union, then ceiling.** `[planner, executor]` is `executor` plus nothing new;
  `[operator, executor]` is a workstation that authors everywhere, administers HQ and executes
  the hives placed on it (`bh-ld32r`). The profile's capability ceiling (section 2) can remove
  `admin` and self-placement from every host regardless of roles.
- **Tenure follows the highest-tenure role in the set.** The `hq_live_failover_policy` table
  keeps its `executor` / `transient` rows; a set containing `executor` uses the executor row.
- **Admission approves the set.** The grant's capability list already feeds the
  `capabilities_match_admission` predicate; the declared role set is projected into that list,
  so an operator admits exactly the capabilities a host may exercise and nothing in the
  predicate code changes shape.
- **Verbs name one capability.** `guard_primary` becomes the check for `publish`; a new
  `guard_capability(name)` sits in front of every write verb, and `bh host eligible` reports the
  decision per capability, not as one eligible/ineligible bit.

## 2. Trust profiles

A profile sets five knobs at once (authority, admission, placement, off-primary write policy and
tenure) and, through them, a sixth dimension, revocation latency; it also sets a capability
ceiling. Profiles are named by the trust they require of the environment, least to most, not by
who uses them.

| Profile | Authority | Admission | Placement | Writes off-primary | Tenure cache | Revocation latency | Capability ceiling removes |
|---|---|---|---|---|---|---|---|
| `open` | unsigned; any host with HQ write access holds `admin` (single-operator lab posture, printed by `bh doctor`) | on registration (`hq.admission_policy: open`) | self-place on a hive with no live writer session; no director fallback (a live writer is waited out to tenure or failover) | `open`, forwarding disabled: replicas write their own data, published to `refs/dolt/frame/<id>` and merged by the writer; child create refused | bounded by `hq.tenure`, a configurable ceiling, default 24 h | next successful refresh | nothing |
| `trusted` | unsigned, content honoured (today's `trusted`) | open via `bh hq authority join` | self-place when the hive has no live writer session; otherwise director | `forward` through per-frame pinned TLS accounts, as `verified` | = the hive's `failover_after` | one refresh interval | nothing |
| `verified` | signed, non-expiring (today's `signed`) | operator-granted | director CAS only | `forward` through per-frame pinned TLS accounts (option A) | bounded by `hq.tenure` | one refresh interval | `admin` from hosts without the operator key; self-placement |
| `attested` | signed with finite `--duration` (not enforced; see [Deviations](#deviations-from-the-proposal)) | granted plus three fresh heartbeats | director CAS, failover loop on (not turned on by the profile; see [Deviations](#deviations-from-the-proposal)) | `forward` only; `author` needs a fresh heartbeat | TTL only, no offline grace | immediate on the next command | `admin` from hosts without the operator key; self-placement |

### The six dimensions

Read the table one column at a time when choosing a profile. Each column is one dimension; the
first five are knobs a profile sets and an override can tighten, the sixth follows from them.

**Authority** controls whether HQ's authority rows (frame bindings and fleet-config publications)
carry signatures and expiry, and therefore who can administer the fleet. Under `open` nothing is
signed and any host with HQ write access holds `admin`: the single-operator lab posture, which
`bh doctor` prints so it is never adopted by accident. Under `trusted` rows are unsigned but their
content is honoured, as in 0.24.0's `trusted` mode, and `admin` follows the host's roles. Under
`verified` rows are signed and do not expire (today's `signed`). Under `attested` they are signed
with a finite `--duration`, so a binding lapses unless it is renewed; as shipped the profile
does not enforce the finite duration, which stays operator practice
([Deviations](#deviations-from-the-proposal)).

**Admission** controls how a registered host becomes `admitted_active`, the predicate every
capability consults. Under `open` registration alone admits (`hq.admission_policy: open`). Under
`trusted` a host is admitted through `bh hq authority join`, as 0.24.0 auto-admits a trusted
fleet. Under `verified` an operator grants admission (`hq.admission_policy: manual`). Under
`attested` the grant takes effect only after three fresh authenticated heartbeats, and a stale
heartbeat restarts the count.

**Placement** controls who may make a frame a hive's writer: the `hq_live_hive_leases` CAS and
the in-data fence bump, which are unchanged in every profile. Under `open` a frame self-places
with `bh host lease adopt` on a hive with no live writer session, and there is no director
fallback: a hive with a live writer is waited out until that writer's tenure ends or failover
fires, and the refusal says which and when. Under `trusted` a frame self-places on a hive with no
live writer session and otherwise needs the director, whose command the refusal prints. Under
`verified` placement is the director CAS only. Under `attested` it is the director CAS with the
failover loop on; as shipped the profile does not turn the loop on, which runs only where
`host.daemon.failover.enabled` is set on the director host
([Deviations](#deviations-from-the-proposal)).

**Off-primary write policy** controls what a host that is not a hive's writer may do with bead
writes (section 4). Under `open` the `open` policy applies with forwarding disabled: the write
lands on the replica's own Dolt data, is published to `refs/dolt/frame/<id>` and is merged by the
writer, child create is refused, and every such write prints the readiness warning. Under
`trusted` and `verified` the `forward` policy sends the write to the primary through a per-frame,
address-pinned, TLS-required account; the two profiles use the same forward mechanism and differ
in authority, admission, placement and tenure instead. Under `attested` the policy is `forward`
only, and `author` also needs a fresh heartbeat.

**Tenure** controls how long a placed frame keeps working from its elected-tenure cache without a
successful HQ refresh (section 3). Under `open` tenure is bounded by `hq.tenure`, a configurable
ceiling that defaults to 24 h; it is never unbounded. Under `trusted` it equals the hive's
`failover_after`. Under `verified` it is bounded by `hq.tenure` and `failover_after`, whichever is
shorter. Under `attested` it is the heartbeat TTL, with no offline grace. When tenure lapses,
`publish` and `place` refuse in every profile; `author` and `claim` continue only under `open` and
`trusted`.

**Revocation latency** is how long a cordon, retirement or quarantine published at HQ takes to
reach a frame. It is not a separate knob; it follows from how the tenure cache refreshes. Under
`open` it is the next successful refresh, which can be as late as the tenure ceiling while HQ is
unreachable. Under `trusted` and `verified` it is one refresh interval (`hq.tenure_refresh`).
Under `attested` it is immediate: the eligibility boundary keeps today's fresh authoritative
reread, so the next command sees it.

### Capability ceiling

After a host's roles are unioned (section 1), the profile's ceiling removes capabilities from
every host regardless of the roles it declares. Under `open` and `trusted` the ceiling removes
nothing, so the roles alone decide (and under `open` any host with HQ write access also holds
`admin`, as above). Under `verified` and `attested` the ceiling removes `admin` from any host that
does not hold the operator key, and removes self-placement: `place` is reached only through the
director CAS, and `bh host lease adopt` without it refuses and prints the director command.

### Profile rules

- `hq.trust_profile` is a **fleet** key published like `hq.default_authority_mode` today: raising
  trust (towards `open`) needs the operator key once, lowering it always takes effect. The
  existing `hq.default_authority_mode` becomes the first column; `bh hq authority mode-trusted`
  stays as the alias for selecting the `trusted` profile's authority column.
- **Per-knob overrides** are host-local (`hq.placement_mode`, `hive.write_policy`,
  `hq.tenure`) or per hive (`hive.write_policy`). An override can only move one knob
  *towards more trust required* than the profile unless the operator key signs it, so a key-less
  HQ writer cannot loosen a `verified` fleet.
- `bh doctor` prints the effective profile and every override on one line, for example
  `profile trusted; placement overridden to director (host.yaml)`.
- `bh hq why <hive>` prints which layer refused the last write and the one command that fixes it.

## 3. Elected-tenure cache

Today the writer decision is already local (the in-data `bh_writer` epoch) but every `bh`
process still re-reads and re-validates the HQ configuration snapshot and re-runs the eligibility
read against HQ. The cache moves both to the host daemon:

- **What is cached.** The verified configuration snapshot (keyed by its revision and the reader's
  floor) and the per-capability eligibility decision for each hive this host is placed on, with
  the authority revision they were derived from.
- **Tenure.** The cache expires at `min(hq.tenure, failover_after of the hive)`. `hq.tenure`
  defaults to the hive's `failover_after`; `attested` sets it to the heartbeat TTL. Under `open`
  the cache expires at `hq.tenure` alone, a configurable ceiling that defaults to 24 h: an `open`
  frame outlives a short `failover_after` while HQ is unreachable, but never works unbounded.
- **Refresh.** The host daemon refreshes on `hq.tenure_refresh` (default `failover_after / 4`)
  and on every successful heartbeat; a CLI command never refreshes synchronously. A command that
  finds no cache (fresh host, daemon down) falls back to today's per-process read once and seeds
  the cache.
- **HQ unreachable.** Commands keep working from the cache until tenure lapses, printing one
  warning per hour (`HQ unreachable since …; tenure ends at …`). When tenure lapses without a
  refresh, `publish` and `place` are refused; `author` and `claim` continue in `open` and
  `trusted` profiles, and are refused in `verified` and `attested`.
- **Revocation.** Cordon, retire and quarantine are learned at the next refresh, so revocation
  latency equals the refresh interval; the profile table makes that delta explicit. `attested`
  keeps today's fresh authoritative reread at the eligibility boundary.
- **Not cached.** The placement CAS, `bh work submit` and `finish` state pushes, authority
  writes. Condition 18 of the partitioning ADR (state and work travel together) is unchanged.

This replaces the per-process snapshot reload (`bh-qrsec`) and the fail-closed transient reader
error (`bh-kjxe9`) with one timer in the daemon.

**When the cache is on (as shipped).** The cache is **off** for a fleet that has never learned a
trust profile: such a fleet keeps main's per-process read with its bounded retry and hive-local
degrade (`bh-kjxe9`) unchanged, so adopting this record changes nothing for it. It turns on when
this host has learned an explicit `hq.trust_profile`, or when `hq.tenure_cache: true` or
`BH_HQ_TENURE_CACHE=on` says so; `hq.tenure_cache: false` or `BH_HQ_TENURE_CACHE=off` turns it
off. It is never used on `hq.route: api` (the cache keys on the SQL reader binding, and an api
host reads through hq-service), whatever the switches say.

## 4. Write policies for non-primary hosts

| Policy | Who may write | Allowed operations off the primary | Mechanism |
|---|---|---|---|
| `fenced` | the writer frame only | none | today's behaviour: `guard_primary` refuses every write verb on a non-writer |
| `forward` | any host with `author` or `claim` | create, update, claim, comment, dep, label, close | bh's bd points at the primary's hive `dolt sql-server` with a per-frame account pinned to the frame's address and requiring TLS ([FORWARD-WRITE-PATH](../FORWARD-WRITE-PATH.md), option A), under `trusted` and `verified` alike; provisioning already refuses a shared login; claims are granted in one place |
| `open` | any host with `author` | comments, labels, notes, status, dependencies, claims, close, and top-level create subject to `bh-xwy5x`; child create refused | never forwards: the replica writes its own Dolt data, publishes it to `refs/dolt/frame/<id>` and the writer merges it into `main` without `--strategy`; the partitioning ADR's restricted "branch" path, made first-class |

The profile supplies the default: `open` for `open`, `forward` for `trusted` and `verified`,
`forward` only for `attested`, and `fenced` for a hive whose forwarder is not configured.
`forward` needed the forwarding fixes `bh-hy2hp` and `bh-0tjiq` before it was usable from an
operator host; `bh-7yuny` absorbed both and landed them. `open` is the only policy that lets a
replica write with the primary unreachable.

### `open` never forwards

Under `open` a hive's forward marker and the host's `host.forward` endpoint are ignored, and
`bh hive forward point` refuses, naming the profile. A non-primary write lands on the replica's
own Dolt data and is published only to the frame-private ref `refs/dolt/frame/<id>`, never to
`main`; the hive's writer merges it.

Allowed under `open`: comments, labels, notes, status, dependencies, claims, close, and top-level
create once the `bh-xwy5x` decision confirms that bd's hash ids merge cleanly across replicas
(until then top-level create is refused with a pointer to it). **As shipped:** the decision
answered GO (section 9), but the refusal has not been lifted, so top-level create under `open`
is still refused.

Refused under `open`: child create (`<epic>.N`), until upstream
[gastownhall/beads#4796](https://github.com/gastownhall/beads/issues/4796) gives frame-scoped child
ids. Two replicas allocate the same child id, and a merge would silently drop one of the two
beads ([`bh-sieai` section 9](../spikes/bh-sieai-write-guard-and-nonprimary-writes.md#9-branch-path-merges-collisions-and-contention)).
This is a correctness limit, not a trust knob: no profile or override lifts it.

### Merging frame refs

The writer merges each `refs/dolt/frame/<id>` into `main` and never passes `--strategy`, because
`bd vc merge --strategy` resolves a conflict by silently dropping the losing side (`bh-sieai`
section 9). A clean merge lands and records a typed outcome. A conflict, including two frames
claiming one bead, stops that ref's merge and is recorded as a typed outcome with the conflicting
rows (table, bead id, both values; a double claim names both holders). `bh doctor` and
`bh hq why` report it per hive and frame, and the operator resolves it with a verb that takes
`main`'s side or the frame's side for each bead. A conflicting ref never blocks other frames'
refs or any verb.

### Readiness warning

Every non-primary write under `open` prints exactly one console warning per command. The warning
names the hive and its writer frame and says that under `trusted` and above the write would be
forwarded to that writer. Each warning is also counted as an event, and `bh doctor` reports the
count per hive over a window (`hive.readiness_window`, default 7 days). The purpose is to measure
how much a fleet relies on behaviour the next profile refuses, so the operator can see when it is
ready to harden. The warning is configurable (`hive.readiness_warning`, default on) and is never
a refusal.

## 5. Batch bead sync

Today bead state moves only inside verbs: `submit` and `assign` push synchronously, `claim`
and dispatch pull. The host daemon gains a sync loop with these settings:

| Key | Default | Meaning |
|---|---|---|
| `hive.sync.auto_commit` | `on` | bd's `dolt.auto-commit`: `on` commits every write, `batch` coalesces local writes until the next flush or verb that needs durability |
| `hive.sync.auto_push.enabled` | `false` | the daemon pushes this host's hive data (`bd sync`, or `refs/dolt/data` on Git-backed hives) on a timer and after N commits |
| `hive.sync.auto_push.interval` | `5m` | timer between pushes while there is anything pending |
| `hive.sync.auto_push.max_pending` | `50` | push early once this many local commits are pending |
| `hive.sync.auto_push.retry_backoff` | `30s..10m` | exponential backoff while the remote is unavailable; a verb is never blocked by a failed background push |
| `hive.sync.auto_pull.enabled` | `false` | replicas and forwarders pull on a timer |
| `hive.sync.auto_pull.interval` | `15m` | timer between pulls |
| `hive.sync.durable_verbs` | `[submit, finish]` | verbs that still push synchronously; others may pass `--await-sync` to wait for the next flush |

Rules:

- **Condition 18 stands.** Lifecycle state is never published ahead of the worktree commits it
  describes, so `submit` and `finish` keep their synchronous push (or wait for the flush that
  includes their commits) regardless of these settings. *Amended 2026-12-14 (`bh-8v5mxc`):*
  condition 18 is an ordering rule and does not require the push to be synchronous; a durable
  verb commits locally, pushes its work backup and requests a flush
  ([amendment](#amendment-2026-12-14-durable-verbs-commit-locally-and-request-a-flush)).
- **Only the writer pushes `main`.** On a cut-over hive the auto-push runs under the same
  `bh_writer` check as a manual push; a replica under the `open` policy pushes its frame-private
  ref `refs/dolt/frame/<id>`, never `main`, and the writer merges it as section 4 describes.
- **Outcomes are typed.** Every background push or pull records a typed outcome (the
  `bh-nc052.2` contract) and `bh doctor` shows pending commits, last push, last error and the
  next retry per hive.
- **Cadence evidence.** The push-cadence spike `bh-infra-b7at` sets the default interval for the
  central remote; the shipped defaults above are provisional until it reports.

## 6. Configuration surface

| Key | Scope | Values |
|---|---|---|
| `hq.trust_profile` | fleet (operator-published) | `open`, `trusted`, `verified`, `attested` (default `verified`, which equals today's defaults) |
| `host.roles` | host manifest | list of `viewer`, `planner`, `operator`, `transient`, `executor`, `director`; `host.role` remains as a one-element alias |
| `hq.placement_mode` | host override | `director`, `self` |
| `hive.write_policy` | fleet default, per-hive override | `fenced`, `forward`, `open` |
| `hive.readiness_warning` | fleet default, per-hive override | `on` (default), `off`: the readiness warning under `open` (section 4) |
| `hive.readiness_window` | fleet default | duration over which `bh doctor` counts readiness warnings (default 7 days) |
| `hq.tenure`, `hq.tenure_refresh` | host override | durations; under `open`, `hq.tenure` is the tenure ceiling (default 24 h) |
| `hq.admission_policy` | fleet | `manual` (today) or `open`; the profile sets it |
| `hive.adopt_existing` | host, onboarding | `true`: `bh hive add` and `onboard` read the store's own prefix and project id instead of deriving them (`bh-ajgot`, `bh-6csoa`); a registry entry keeps its recorded `project_id` across a re-register only when the prefix matches |
| `hq.tenure_cache` | host | not in the original proposal: `true` / `false` switch for the elected-tenure cache (section 3, [Deviations](#deviations-from-the-proposal)); `BH_HQ_TENURE_CACHE` (`on` or `off`) outranks it |
| `hive.sync.*` | fleet default, per-hive override | section 5 |

No key here is settable at fleet scope when the shipped doc marks it HOST-only, and no
fleet key changes shape: `hq.default_authority_mode` stays valid as the profile's first column.

## 7. Invariants kept

- The data decides who writes: `bh_writer.epoch`, the triggers and the placement CAS are
  untouched. No profile or cache can make two frames write one hive.
  (Amended 2026-12-05: what `open` plus shared integration allows is stated in
  [the amendment](#amendment-2026-12-05-shared-integration-for-open-hives).)
- Conditions 13–18 of the partitioning ADR stand. The advisory-heartbeat escape is retired by
  `bh-bnpgq` before any additional executor is admitted, in every profile.
- No merge of a frame ref passes `--strategy`; every conflict is surfaced and resolved by the
  operator, never silently.
- The operator key never moves onto a frame; `open` and `trusted` make it unnecessary for
  routine work, as 0.24.0 already does.
- Host-only keys stay host-only; a profile can only be raised towards `open` by an
  operator-signed publication.

## 8. Reconciliation with existing beads

| Bead | Relationship |
|---|---|
| `bh-bd09o` (operator and planner hosts author through fenced writers) | delivers `author` and `host.roles`; the implementation molecule absorbs its remaining scope |
| `bh-ld32r` (attended workstation topology) | the `[operator, executor]` role set |
| `bh-lzxo8` (SQL HQ enrollment handoff for xeno-mac and the factory) | `author` without a bound runtime frame, under `trusted` |
| `bh-hy2hp`, `bh-0tjiq` (forwarding bugs) | prerequisites of the `forward` policy; fixed first (`bh-7yuny` landed the forward marker on passthrough create, forwarded claims and replica `bh_local_ident`) |
| `bh-sieai` (write guard and non-primary write paths spike) | section 9 is the evidence for refusing child create under `open` and for merging frame refs without `--strategy` |
| `bh-xwy5x` (top-level create under `open`) | the decision that answers open question 1 |
| gastownhall/beads#4796 (frame-scoped child ids) | upstream prerequisite for child create under `open` |
| `bh-qrsec`, `bh-kjxe9` (per-process HQ reload, fail-closed reader blip) | absorbed by the tenure cache |
| `bh-ajgot`, `bh-6csoa` (onboarding invents identity) | `hive.adopt_existing` |
| `bh-3muxc`, `bh-dcg0o` (one `bh hq sync`, HQ as a federation participant) | the HQ half of the sync loop; filed beside, not inside |
| `bh-nc052.2` (typed sync outcomes) | the outcome contract the sync loop records |
| `bh-neyy4` (partitioning C rollout), `bh-ujp49` (four-executor proof) | unchanged; the profiles ship with `verified` as the default so the rollout is not affected |
| `bh-vfrem` (range grants) | unchanged; it applies in `verified` and `attested` |
| `bh-infra-b7at` (push cadence spike) | sets the auto-push default interval |

## 9. Open questions

1. ~~Top-level create under `open`~~ — **answered by `bh-xwy5x`: GO with three conditions**
   ([decision record](bh-xwy5x-open-top-level-create-decision.md)). Two replicas creating
   top-level beads under `open` and merged by the writer without `--strategy` showed no id or
   `issue_counter` collision with bd's hash ids; a forced collision stops the merge on the
   `issues` row and drops nothing. Counter ids (`issue_id_mode=counter`) always collide. The
   conditions: top-level create stays refused under `open` for a counter-mode hive; the frame-ref
   merge treats bd's per-clone `metadata.clone_id` row as frame-local, since every second frame
   ref conflicts on it whatever was written; and an id collision is never resolved by taking a
   side. Child create stays refused under `open` until gastownhall/beads#4796. **Shipped
   state:** conditions 2 and 3 are implemented in the frame-ref merge
   (`src/beadhive/frame_merge.py`). The engine still refuses every top-level create under
   `open`, hash ids included (`src/beadhive/write_policy.py`, `open_refusal`, the `create`
   branch, whose message points at `bh-xwy5x`); the GO verdict is not yet reflected in code.
2. **Decided as shipped: `director` stays a credential under `verified` and `attested`.**
   `director` exists as a role, the never-placed `place` + `admin` bundle
   (`src/beadhive/host_roles.py`, `ROLE_BUNDLES`), and composes with `executor` like any other
   role. Under `verified` and `attested` the capability ceiling removes `place` and `admin` from
   every host that does not carry the operator settings binding, whatever its roles
   (`src/beadhive/trust_profiles.py`, `ResolvedProfile.ceiling`, fed by
   `src/beadhive/hq_trust_profile.py`, `holds_operator_key`: `$BH_HQ_OPERATOR_SETTINGS`), and
   `bh host lease adopt` without that binding refuses and prints the director command
   (`src/beadhive/self_placement.py`, `decide`). Under `open` and `trusted` the ceiling removes
   nothing, so the role's bundle applies as declared.
3. **Decided as shipped: strict.** The `attested` row adds `authenticated_fresh_heartbeat` to
   `author`, and so to every capability built on it (`src/beadhive/trust_profiles.py`, `TABLE`,
   `capability_adds`); no profile carries an advisory-with-warning form. The only advisory path
   is the transitional, host-wide `BH_FRAME_HEARTBEAT=advisory` escape (`bh-qlgmm`;
   `src/beadhive/frame_eligibility.py`, `_heartbeat_advisory`), which waives a stale beat with a
   warning for every capability under every profile and is not a profile setting. It does not
   apply on a data-switched frame (the session-row carrier, `bh-owqdg`), where the variable is
   a logged no-op and a stale beat is never waived (`_heartbeat_advisory`, `session_carrier`).

## 10. Rollout

1. Forwarding fixes (`bh-hy2hp`, `bh-0tjiq`) and `author` behind `guard_capability`: an operator
   host can file and edit beads on every hive with no new key.
2. Role sets and the profile table with `verified` as default: no behaviour change for existing
   fleets; `trusted` fleets gain self-placement and open `author`.
3. The tenure cache in the host daemon, with `bh hq why`.
4. `hive.sync` auto-push and auto-pull, after the cadence spike reports.
5. `open` writes, last, behind the profile: local writes published to `refs/dolt/frame/<id>`,
   merged without `--strategy`, with the readiness warning; child create refused, top-level create
   as `bh-xwy5x` decides.

Step 1 shipped as described, with one narrowing rule worth stating: `author` is narrowed to its
row under **every** profile and with **no** profile, so an operator host authors with no new key.
`claim` is narrowed only under a profile that grants it (`open`, `trusted`); with no profile, and
under `verified` and `attested`, it consults every frame predicate, main's full checks, as
`execute` and `publish` always do (`src/beadhive/trust_profiles.py`, `Profile.full_intake`).

## Landing

The implementation molecule is `bh-sfp9o`. Each row names the bead that delivered the part; the
beads' own records carry their commits.

| Bead | Delivered |
|---|---|
| `bh-7jq08` | this record and the four doc pointers |
| `bh-sfp9o.3` | the 2026-10-10 amendment: six dimensions, `open` never forwards, open question 1 narrowed |
| `bh-b3ebg` | capability registry and `guard_capability` |
| `bh-4pki5` | `bh hq why <hive>` |
| `bh-t1xwp` | `host.roles`, role bundles, union then ceiling, role-set admission |
| `bh-bc2rj` | `hq.trust_profile`, the four profiles, per-knob overrides |
| `bh-sfp9o.4` | admission per profile, `hq.admission_policy` |
| `bh-vl0r3` | `hq.placement_mode`, self-placement, `bh hq placement` documented |
| `bh-ofszz` | elected-tenure cache, `hq.tenure_refresh`, `hq.tenure_cache` |
| `bh-sxhnq` | `hive.write_policy`, `open` writes, readiness warning |
| `bh-xwy5x` | decision on top-level create under `open` (section 9) |
| `bh-sfp9o.5` | frame-ref merge without `--strategy`; `bh hive frames` |
| `bh-midl0` | `hive.sync.*`, daemon auto-push and auto-pull, `bh work close --await-sync` |
| `bh-m2irb` | `hive.adopt_existing` |
| `bh-7yuny` | forwarding fixes (absorbing `bh-hy2hp` and `bh-0tjiq`) |
| `bh-sfp9o.6` | reconcile with `main`, wire release v2.42.0, the deviations below |
| `bh-qj2x0` | acceptance and the shipped documentation |

### Deviations from the proposal

Settled in `bh-sfp9o.6` so that a fleet that names no profile behaves as `main` did:

- **No profile, no new narrowing for `claim`.** With no trust profile `claim` keeps main's full
  frame-eligibility checks, as `execute` and `publish` do; only `open` and `trusted` narrow it.
  `author` is narrowed with no profile too (rollout step 1).
- **The tenure cache is opt-in by profile.** Off unless a trust profile is learned,
  `hq.tenure_cache: true` is set, or `BH_HQ_TENURE_CACHE=on`; never on `hq.route: api`
  (section 3).
- **Every capability honours `local_only_owner`.** A local-only hive's beads are written only by
  its owning host, for `author`, `claim`, `execute` and `publish` alike; the predicate is
  consulted implicitly, as `authority_available` and `executor_role` are.
- **Off-primary allows consult this frame's eligibility, not the lease.** Under `open` the `bh bd`
  passthrough asks a non-writer frame for its eligibility for the capability only
  (`frame_eligibility.require_local`), never the hive lease, so a non-writer authors and claims
  on its own replica (section 4). A forwarded write likewise asks this frame's eligibility
  (`guard.forwarder_eligibility_refusal`), never the lease, which a forwarder never holds.
  `bh work`'s own open allow (`guard._open_allows`) and the in-process claim recheck
  (`guard.require_capability`, behind `GuardedFrameLease`) still ask the hive lease as well, so
  those verbs are refused on a frame that does not hold it; aligning them with the passthrough
  is not part of this molecule.
- **`project_id` is carried over only on a matching prefix.** A re-register keeps an entry's
  recorded store identity only when the prefix is unchanged.
- **`attested` does not enforce a finite `--duration`.** The profile's authority column,
  `signed-expiring`, runs the plain `signed` mode (`src/beadhive/trust_profiles.py`,
  `authority_mode`), and nothing else reads it. A binding does not expire unless the operator
  rebinds or renews it with a finite `--duration` (`bh hq authority`); that is operator
  practice, not something the profile checks.
- **`attested` does not turn on the failover loop.** `ResolvedProfile.failover_loop`
  (`src/beadhive/trust_profiles.py`) is not read anywhere. The director's unattended failover
  loop runs only when `host.daemon.failover.enabled` is set on the director host (off by
  default; `src/beadhive/host_daemon.py`, `_failover_loop`), whatever the profile, and
  `src/beadhive/director_failover.py` does not consult the profile.
- **Wire release.** The contract changes of the molecule ship as wire release v2.42.0.

## Amendment 2026-12-05: shared integration for open hives

This section records the operator's 2026-12-05 planning decisions (epic `bh-vx6qni`, molecule
"multi-writer open mode"). It adds to the accepted text above and rewrites none of it. The
accepted invariant in section 7, "no profile or cache can make two frames write one hive", is
about the hive's Dolt `main`: the `bh_writer.epoch`, the triggers and the placement CAS still
pick the one writer that moves it and merges frame refs into it. Under `open`, a non-writer frame
already writes its own replica (as `role = 'branch'`, see
[Write policies](../HQ.md#write-policies)) and publishes only to `refs/dolt/frame/<id>`
(section 4). With `shared`, it also runs `check`, `submit`, `merge` and `finish` and pushes code
to the git integration branch.

**Status.** Everything under "Decisions" and "Shared integration" is decided. The code beads of
`bh-vx6qni` have delivered it, with the known gaps listed under "What the code does today". The
operator guide and rollout runbook are in [MULTI-WRITER.md](../MULTI-WRITER.md).

### Decisions

- **D1. Opting in is the acknowledgement of the risk.** Setting a hive to `open` plus shared
  integration is the operator's explicit acceptance of the merge-conflict risk. It loosens the
  2026-10-10 posture (`trusted` plus `forward` for the fleet) only for hives that opt in. Every
  key stays off by default.
- **D2. Frames push the integration branch.** Frames push the integration branch itself, git `main`
  by default. The rule "hold `main` unpushed until a release" no longer applies to an opted-in
  hive.
- **D3. A staging branch comes later.** An optional, separately configured integration branch
  other than `main` may serve as a staging area that is not always green; `main` is then promoted
  from it. The existing `work.integration_branch` key (default `main`) names it.
- **D4. Double claims are warned and reported, never refused.** A *double claim* is two frames
  claiming one bead on their own replicas before either sees the other's claim. It is warned at
  claim time where the other claim is visible, and reported when the frame-ref merge finds it
  (section 4, "Merging frame refs"). It is never refused.
- **D5. No long-term impact footprints.** Footprints finer than modules are out of scope. The
  module inventory (Rust ADR amendment A14) is just enough to know which modules a bead touches.

Out of scope: option B RPC forwarding (`bh-453vk`), lanes or sequencing, cross-host attestation
receipts, and crates.io publication.

### The key and the capability change

- **`work.integration.mode`**, per hive: `local` (default; today's behaviour) or `shared`. It is
  honoured only when the hive's effective write policy is `open`. Under any other policy it is
  inert, and `bh doctor` and `bh hq why` report that it is inert.
- **Capabilities.** Under `open` plus `shared`, the set a non-writer frame holds grows from
  {`author`, `claim`} to {`author`, `claim`, `execute`, `publish`}. Every such command prints the
  readiness warning (section 4), which names the accepted merge risk once per command. The
  writer keeps merging frame data refs. Section 1 defines `publish` as `execute` plus the
  `bh_writer` predicate (`src/beadhive/capabilities.py`, `PUBLISH`). Under `shared`, `publish`
  off the writer covers only the git verbs `submit`, `merge` and `finish`. The git CAS on the
  integration branch serializes `merge` and `finish` in place of that `bh_writer` predicate;
  `submit` pushes no shared branch. `push_state`
  still publishes only to `refs/dolt/frame/<id>`, and the in-data fence on Dolt `main` is
  untouched.
- **`work.integration.max_retries`** (default 3) bounds the push retries below.

### Shared integration

Landing in shared mode (`merge` and `finish`):

1. Take the local merge slot (the bd merge slot stays a local mutex).
2. Fetch `origin/<integration_branch>`.
3. Merge `--no-ff` onto the fetched tip, run the configured validation (relaxed, conservative or
   loose, unchanged), and secret-scan the new commits.
4. Push with `--force-with-lease=<branch>:<fetched sha>`. The git CAS on the branch is what
   serializes frames.
5. On a lost race, refetch, re-merge, revalidate if the target moved (the existing staleness
   backstop), and retry up to `work.integration.max_retries`.
6. A textual conflict bounces the bead to its author with the conflicting paths.
7. Never force-push and never rewrite a pushed tip.
8. Write bead state that asserts the land (close, merged) only after the push lands, the same
   ordering as condition 18 of the
   [partitioning ADR](hive-writer-partitioning-adr.md#binding-conditions).

Worktrees in shared mode (claim, assign, resume, container refresh) fork from a freshly fetched
`origin/<integration_branch>`. `just bump` and `just release` fetch first and refuse if
`origin/main` has moved past the local tip. At claim, the bead's modules (its `path:` and
`component:` labels mapped through the inventory) are compared with other frames' in-progress
claims after a hive-data pull; an overlap prints a warning and refuses nothing.

### The risk the operator accepted

Several frames pushing one branch without a primary can produce textual conflicts, semantic
conflicts that merge cleanly but break validation, lost races that cost retries, and double
claims that make two frames do one bead's work. The operator accepts this for hives that opt in
and reduces it by keeping concurrent beads on modules that do not overlap. Nothing in the design
prevents these; the gates (validation, the secret scan, the `--force-with-lease` CAS on the
push) catch them before they land, and the warnings and reports make them visible.

### What the code does today

The shared behaviour is implemented, off by default, by the code beads of `bh-vx6qni`. What the
source does now:

- `OPEN_CAPABILITIES = frozenset({"author", "claim"})` (`src/beadhive/guard.py`). Since
  `bh-ktyvw6` the key `work.integration.mode` exists (`src/beadhive/integration_mode.py`): with
  `shared` under `open`, `_open_allows` also allows `execute`, and `publish` for the verbs
  `work submit`, `work merge` and `work finish` only, printing the merge-risk warning once per
  command; with `local`, or under any other policy, it returns false for any capability outside
  that set, as before. `bh doctor` and `bh hq why` show the mode and name `shared` inert outside
  `open` (`src/beadhive/hq_why_layer_write_policy.py`). `bh work finish` asks for `publish` like
  `merge --molecule`; `bh work check` asks for no capability. Only a hive lease held by another
  frame is waived: a missing or released lease still refuses.
- The shared land is implemented (`bh-4nozqp`, `src/beadhive/work_shared_land.py`,
  called from `src/beadhive/work_merge.py`): fetch, `--no-ff`
  merge onto the fetched tip, validation, the secret scan, then `--force-with-lease` onto the
  fetched sha, retrying a lost race up to `work.integration.max_retries` (default `3`) and
  bouncing a textual conflict. Bead state that asserts the land is written after the push.
  `work.push_remote` is honoured and `upstream` is refused. Worktrees fork from the freshly
  fetched `origin/<integration_branch>` and a failed fetch refuses (`bh-fk2xdd`); the measuring
  verbs read `origin/<branch>` (`bh-vx6qni.3`). `just bump` and `just release` fetch first and
  push `main` and the tag atomically in shared mode (`bh-ox5obz`, `docs/RELEASE-BUMP.md`).
- Review off the writer (`bh-vx6qni.4`, `bh-vx6qni.5`, `bh-vx6qni.6`): review gates carry hash
  ids, gate resolve and `git.commits` linkage are the only extra bd writes, review state is a
  `review:*` label swap plus a comment event (never `set-state`, except the gaps below), the merge
  lock is host-local, a non-writer merge publishes to its frame ref, and `approve` / `bounce`
  follow `work.beads.route`. The writer's frame-ref merge takes a row that both sides changed in
  *different* cells without holding the ref (listed as `cell_merged`); this silent combination,
  for example `status` on one side and `assignee` on the other, is accepted pending the
  operator's confirmation.
- Top-level create under `open` is still **refused**: `write_policy.open_refusal` refuses the
  `create` operation and points at `bh-xwy5x` (`src/beadhive/write_policy.py`; asserted in
  `tests/test_write_policy.py`, `test_open_refuses_top_level_create_pointing_at_the_decision`).
  `bh-xwy5x` is a GO decision only.
- On a bound frame, `bh work claim` under `open` with `work.integration.mode: local` is still
  lease-gated: `bh work`'s own open allow (`guard._open_allows`) asks
  `frame_eligibility.require_intake`, which includes the hive lease. On an unbound legacy host
  `require_intake` returns `None`. Only the `bh bd` passthrough is eligibility-only
  (`frame_eligibility.require_local`). Under `open` plus `shared`, a bound frame's `bh work`
  verbs ask the frame's eligibility only when another frame holds the lease (a missing or
  released lease still refuses).
- With `work.landing: local` (the default) and `work.integration.mode: local`, landing code
  merges onto the local integration branch; `shared` publishes it as above. With
  `work.landing: pr` it pushes the bead branch for a pull request and never pushes the
  integration branch (`src/beadhive/work_merge.py`, `impl__open_landing_pr`).
- Double claims are reported: the frame-ref merge (`src/beadhive/frame_merge.py`, `bh-sfp9o.5`)
  names both holders, and `bh-s295ru` adds one bead comment and a ledger entry per bead and frame
  set, counted by `bh doctor` over `hive.readiness_window` (`src/beadhive/double_claims.py`). The
  claim-time module-overlap warning maps the bead's `path:` and `component:` labels through the
  module inventory and prints a warning, never a refusal (`src/beadhive/open_overlap.py`); it is
  printed only, not counted.
- Known gaps, not fixed: other off-writer `set-state` sites are `bh work submit --group`, the
  pairing `claim-frame` record, `localloop.record_cause` and the recovery
  `resumable` mark in `work_lifecycle`. The two-frame end-to-end tests run only under the
  `integration` attest key.
- The "hold `main` unpushed until a release" rule is operator practice, not enforced in code; it no
  longer applies to a hive that opts in (D2).

## Amendment 2026-12-14: durable verbs commit locally and request a flush

**Status:** **Accepted** 2026-12-14 by the operator, as DECISION `bh-8v5mxc` (the GO verdict of
spike epic `bh-hfjbtx`). Implementation molecule `bh-x1g80e`; this text is `bh-28xiw1`. It
replaces the reason section 5 gives for the synchronous push of `submit` and `finish` ("Condition
18 stands") and leaves condition 18 itself, and every other rule of section 5, unchanged.

**Why.** Section 5 quoted condition 18 of the
[partitioning ADR](hive-writer-partitioning-adr.md#binding-conditions) as the reason `submit` and
`finish` push inline. Condition 18, as resolved by that ADR's M14 addendum, is an *ordering*
rule: a verb that writes work-asserting state first pushes its work backup, and writes the state
only once that push has landed. Because the order is fixed at write time, a state push that
happens later than the verb still publishes the state after the work it describes. A deferred
push does not break condition 18; publishing state ahead of its backup would. The inline push,
meanwhile, puts a `dolt fsck` of 7 to 8 minutes on the lifecycle's critical path, and
overlapping pushes to an S3 remote that ignores conditional writes can lose an update (evidence:
[bh-1as1m7-push-fsck-cost.md](../spikes/bh-1as1m7-push-fsck-cost.md),
[bh-l1e6kr-push-fsck-options.md](../spikes/bh-l1e6kr-push-fsck-options.md),
[bh-hfjbtx.3-push-less-often.md](../spikes/bh-hfjbtx.3-push-less-often.md), Recommendation 4).

**The contract.**

- A durable verb (`hive.sync.durable_verbs`) returns once its state is **committed** to the
  frame's local store, its work backup is pushed (condition 18's ordering, unchanged), and a
  flush is **requested**.
- The state is **published** when the pusher's next push lands. `--await-sync` waits for that
  push.
- `submit` and `finish` stay required in `hive.sync.durable_verbs`; they are the verbs that
  request an *immediate* flush, rather than the verbs that push inline.
- The pusher's interval defaults to **10 minutes** and is configurable.
- Release and push-main always flush first: nothing leaves the host ahead of the bead state it
  depends on.

**Residual risk, accepted by the operator.** Losing the frame's disk before a flush loses the
commits made since the last push. Their claims rewind and the work is resumable from its backup,
as condition 18 already allows on frame loss. The two durability levels are now named: a verb's
state is *committed* (survives a process or host restart, not the loss of the disk) when the verb
returns, and *published* (other hosts can pull it) once the next push lands.

**What the code does today.** The contract is carried by the single coalescing pusher,
`hive.sync.single_pusher` (`bh-kptl2v`: the `hive.sync` loop as the one pusher per store), which
is **opt-in and off by default**, on top of one lock per Dolt store around every push
(`bh-8jvrue`). With it on, the lifecycle verbs commit locally and leave the push to the loop
(`submit`, `finish`, `bh hive sync` and a durable or `--await-sync` `close` request an immediate
flush; the others ride the timer), the loop pushes on `hive.sync.auto_push.interval` (`10m` when unset),
early after `max_pending` commits and at once for a flush, and the explicit flush points
(`bh hive flush --wait`, `bh hive sync --push`, `just push` / `just release`, host retire and
`bh host lease release`) wait for that push. While it is off, `submit` and `finish` keep today's
best-effort push (inline, or `submit`'s detached child under `work.state_push: background`), and
`hive.sync.auto_push.interval` defaults to `5m`. The user-facing statement of the contract is in
[CONFIGURATION](../CONFIGURATION.md) (`hive.sync.durable_verbs`),
[BEADS-SYNC](../BEADS-SYNC.md) and [HQ](../HQ.md).
