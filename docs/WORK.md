# work — the integration-plane driver

`bh work` drives a single bead from **assigned → merged** through the Agentic Git
Flow lifecycle, so an agent (or human) drives the lifecycle through `bh` instead of
improvising raw `git`. It is a thin facade: each verb composes primitives that
already exist — `bd` (Beads), [`bh worktree`](WORKTREES.md), and per-agent identity.

> Raw `git` is for the change **inside** the worktree only — never the lifecycle
> around it (`claim`/`submit`/`merge`). The worktree is already provisioned and the
> branch is already `wt/bead/<id>`; don't `git clone`, `git checkout -b`, or
> `gh pr create`. Before using a scratch directory, follow the
> [worktree safety guidance](WORKTREES.md#never-copy-a-linked-worktree-as-a-scratch-directory).

Validation can be split into graph-derived keys instead of rerunning the whole gate at every
boundary. See [Graph-derived attest keys](ATTEST-KEYS.md) for the key catalog, safety rules,
backend contract, rollback, and the docs-only timing example. Opt-in remote placement and trust
(`work.validation_routing`, `work.validation_trust`) are in
[Validation routing](VALIDATION-ROUTING.md).

## Lifecycle

```text
brief → claim → (work in worktree) → show → refine → check → submit → [review] → resume → submit → [merge]
```

| Verb | What it does |
|---|---|
| `bh work brief <id>` | Print the bead's requirements/goals + the hive's validation command. Read-only. |
| `bh work start <epic> --as disp/<name>` | **Dispatcher, epic-only.** Guard epic + `kickoff=approved` + dispatcher seat, open `mol/<epic>` off the integration branch (integration-plane kickoff), mark the epic `in_progress`. Alias of `claim` for an epic. |
| `bh work assign <id> --to <name>` | **Orchestrator-only.** Stamp assignee + provision the worktree with that identity. Leaves status `open`. Seat-typed: epic → `disp/<name>`, any other bead → `dev/<name>`. |
| `bh work claim <id> [--as <name>]` | Worker's ack: re-attach/provision the worktree with your identity + signing, refuse if it's someone else's or the wrong seat, then `bd update --claim` (→ `in_progress`). Prints the brief. It first refreshes bead state with `bd dolt pull` (a refresh, not a lock), skipped when nothing new can be on the remote ([`work.state_pull`](CONFIGURATION.md#work-state-pull)). `--refresh` pulls for this one call anyway (after a restore or a push made outside `bh`); `resume` and `next` do not take it and follow `work.state_pull`. |
| `bh work next [--as <name>] [--epic <id>] [--json]` | **Unattended driver.** Take the next ready bead atomically: pick from ready order, claim, then **re-verify the holder**, retrying the next candidate when another worker won the race. `--epic` restricts candidates to one molecule (what `bh work loop` passes); unscoped the candidate set is the whole hive. Declines cleanly (exit 3) when nothing is takeable. See [work next](#work-next--the-safe-inbound-transition). |
| `bh work show <id> [--view V]… [--json]` | Render the bead branch's local history (`base..wt/bead/<id>`) from several angles to judge noise before submit. Read-only. See [Self-refine](#self-refine-show--refine). |
| `bh work refine <id> (--plan F \| --autosquash \| --since REF) [--dry-run]` | Squash local checkpoint noise into conventional digests behind a backup branch + a byte-identical gate, retaining per-digest author dates. See [Self-refine](#self-refine-show--refine). |
| `bh work check <id>` | Run the hive's `validate_cmd` against the worktree; propagate its exit code. Refused (exit 77) while the host is quiet, as `submit`, `merge` and `finish` are; see [Quiet mode](#quiet-mode). |
| `bh work submit <id>` | Verify clean conventional-digest history, validate the proposed hash from a **clean checkout**, (push for out-of-process review,) set `review:pending` + open a `bd gate`. Handoff, **not** "done" — leaves the worktree intact. |
| `bh work bounce <id> -m "<reason>"` | **Reviewer.** Send a submitted bead back for changes: resolve every open review gate (no orphan left blocking a later merge) then set `review:changes-requested`. With no open gate it warns and still records the bounce. Points the developer at `resume`. |
| `bh work resume <id> [--as …]` | After review returns `changes-requested`: re-attach a fresh worktree on the bead branch, print the feedback, re-assert the claim (GCs any review gate a raw bounce left open). Address it and `submit` again. |
| `bh work abandon <id> [--rm]` | Atomically release your claim, or reclaim an expired foreign lease as an operator, then **re-read the bead to prove it**. `--rm` removes an already released worktree; it refuses before changing a held claim. A ✓ means the bead is open and unassigned. |
| `bh work close <id> [--reason R] [--await-sync] [--await-timeout S]` | Close a bead. A local write: with `hive.sync.auto_push` on, the host daemon publishes it on its next flush. `--await-sync` asks the daemon for a flush now and waits (default 600 s) for the push that started after the close; with no auto-push it pushes synchronously instead. With `close` in `hive.sync.durable_verbs` it always pushes synchronously, as `submit` and `finish` do ([CONFIGURATION](CONFIGURATION.md), `hive.sync`). |
| `bh work land <id>` | **PR-governed hives only** (`work.landing: pr`, or `review_gate: gh:pr`): complete a `pr-pending` landing once GitHub reports the PR MERGED — resolve the `gh:pr` gate, close the bead/epic with the squash-proof close_reason. See [PR-governed landing](#pr-governed-landing--worklanding-pr). |

Abandon uses the explicit `BH_DEV` identity before configuration defaults; for example,
`BH_DEV=ops/recovery bh work abandon <id>`. A holder's release
sets `review:abandoned` in the same guarded update that opens and unassigns the bead. A foreign
claim requires an operator seat (`ops/`, `super/`, `dir/`, `disp/`, `cust/`, or `ctrl/`) and
uses Beads' narrow reclaim operation for that bead and its observed holder. Reclaim's durable
recovery event is the abandonment audit; no second review write can leave a partial lifecycle
state. Beads enforces its configured expiry grace, granting replica, and concurrent renewal
checks. A live, missing, malformed, or foreign-replica lease is not reclaimed. An unrelated
actor is refused before a write. Repeating abandon on an open unassigned bead writes nothing.
To remove a claimed worktree, first abandon without `--rm`, then repeat with `--rm`.

Merge is a **separate role** (the Refiner / merge owner) gated by `bd merge-slot` —
not driven by `bh work`. Never push `main` or run the merge yourself. The molecule wrap-up
`bh work finish <epic>` (alias of `bh work merge <epic> --molecule`) is likewise merge-owned.
On a PR-only-main hive (`work.landing: pr`) the merge owner's `merge`/`finish` opens a GitHub
PR instead of local-merging — see [PR-governed landing](#pr-governed-landing--worklanding-pr).

## Identity & signing

Each worktree gets a git identity stamped at `claim`/`assign`, configured under the
`work.identity` section of `config.yaml` (per-hive override under
`managed_repos[*].work`). Two modes:

- **`agent`** — stamp a distinct author (`user.name` = the seat identity,
  `user.email` = a stable attribution address) plus a dedicated **SSH signing key**
  (`gpg.format ssh`, `user.signingkey`, `commit.gpgsign`).
- **`supervised`** (or no `identity` block) — change nothing; the worktree inherits
  the human's existing git + signing config. This is the "under my keys, with direct
  supervision" mode.

The seat identity resolves: `--as <name>` → `work.identity.name` → `$BH_DEV`
(deprecated aliases `$WS_DEV`/`$WS_CREW` still work, with a warning) → git
`user.name` → `$USER`. The same name is passed to `bd`'s own `--actor` flag so the
claim/assign audit trail is per-agent — `bh`'s CLI flag is always `--as`; `--actor`
is `bd`'s flag, not `bh`'s (don't pass `--actor` to `bh work` verbs).

### The host underneath — `bh host identity`

`supervised` mode inherits the host's git config, which presumes there *is* one. On a
provisioned host there is no human and no config, so it inherits nothing: a commit there is
unattributed and unsigned, or refused outright by git for want of `user.email`.
**`bh host identity`** establishes that missing precondition. It also runs as a provisioning
step, immediately after `hq clone`.

| Half | Lives in | Established by |
|---|---|---|
| signing key (per host) | `host.yaml` | `bh config init` — minted once, never rewritten |
| operator name + email (fleet-wide) | `fleet.yaml`, under `work.identity` | `bh hq init`; reaches a host with `hq clone` |
| trusted public keys (fleet-wide) | `allowed_signers` in the HQ store | each host enrolls its own public key |

The two halves become available at *different* provisioning steps, which is exactly why
`config init` cannot own this: an operator's name and email do not exist on a host until HQ is
cloned, two steps later.

It **fills gaps only** — a value git already carries is always kept, there is no `--force`, and
a host with a working human identity comes out byte-identical. It never invents an identity:
name/email come from bh's config and nowhere else (not `$USER`, not `gh`, not the OS user). The
signing key is per-host and *referenced*, never copied — only public material is ever published.

A host that never provisions falls back to whatever git already has and is **warned**, not
blocked: `bh host provision`'s verify gate reports `git identity` as a first-class check, so the
state is loud rather than discovered at the first refused commit.

### Enforcing signatures at merge — `work.enforce_signing`

Off by default. Turned on, `merge` / `finish` / `merge --group` refuse a branch unless **every**
commit in the merge range verifies as trusted (`git log --format=%G?` = `G`), naming the
offending commits and merging nothing. `U` — signed, but by a key not in `allowed_signers` — is
a refusal too: the check is real trust, not signature presence.

**No grandfathering.** A branch whose commits predate the flag being turned on is refused like
any other. A commit date is trivially rewritable, so a date-scoped exemption would let precisely
the unsigned commits this gate exists to stop onto `main`, unauditably. Re-sign them
(`git rebase --exec 'git commit --amend --no-edit -S' main`), or leave the flag off.

It needs a real `gpg.ssh.allowedsignersfile`: without one git reports even a correctly signed
commit as `N`, and the gate would refuse everything. `bh host identity` wires it up.

## `work next` — the safe inbound transition

`bd update --claim` is **not** a compare-and-swap. Two drivers racing for the same bead can both
see exit 0; the last write wins. So every external driver that reads `bd ready` and then claims
what it picked reimplements the same race — separately, and usually wrong. `bh work next` is the
one entry point that gets it right:

1. **pick** the first eligible bead in ready order (dependency-ordered, release-scored when the
   hive configured a strategy — never re-sorted here, which would override the hive's policy);
2. **resolve the seat** server-side per AGF's recursive dispatch rule — an epic candidate needs
   `disp/<name>`, any other bead needs `dev/<name>`. A caller who declares no seat (`--as` names
   no `disp/`/`dev/` prefix) gets it resolved for them; a caller who DOES declare a seat is
   validated against each candidate, not trusted — a mismatch skips that candidate rather than
   claiming it wrong;
3. **claim** the resolved identity (`--as` > config > `$BH_DEV` > git, re-qualified per step 2);
4. **re-verify** by re-reading the bead: we hold it only if the store says the assignee is us
   *and* the bead left `open`. A zero exit from the claim proves nothing;
5. on a lost race, **retry with the next candidate** — losing is the normal case under an
   unattended dispatcher, not a failure;
6. once a claim is won, **provision the worktree** through the same `worktree.ensure` path
   `claim`/`assign`/`start` already use, stamp identity worktree-scoped, and report both in the
   `--json` envelope (`worktree` path + `identity`). A provisioning failure releases the claim
   (bead reopened, unassigned) rather than leaving it orphaned.

### `--epic <id>` — bounding WHICH bead, not just how many

By default the candidate set is the **whole hive**, which is right for a human typing
`bh work next` and wrong for a per-epic driver. `bh work loop <epic>` is required to claim
through this verb (see above — re-deriving the race in the loop is what a driver must not do),
so before `--epic` existed the loop's epic bounded how *many* seats spawned and nothing bounded
*which* beads they took: a loop pointed at a two-bead molecule spawned live seats for unrelated
beads, provisioned worktrees for them, and flipped them to `in_progress` (bh-sh6yt).

`--epic <id>` restricts candidates to that molecule — the epic itself plus what
`bd list --parent <id> --include-infra --all` returns:

- **One level, deliberately.** It is byte-for-byte the membership the loop's own decision table
  is built from, and a nested epic is dispatched *as a bead* then driven by its own nested loop.
  Recursing here would let an outer loop claim a grandchild out from under the loop that owns it.
- **It only ever removes rows.** `bd ready` stays the sole authority on what is ready; a molecule
  member `bd` did not return is still not claimable.
- **Unscoped is unchanged.** No `--epic`, no membership read, same candidate set as before.
- **Same scope on either route.** With a capable Beads service the scoped claim runs through
  beadhive-core (`QueueCommands.claim_next_in_epic`, bh-7ip8t): the same membership and ready
  reads over HTTP, each candidate taken through the `issues.claim` compare-and-set. The `bd` loop
  above is the named fallback when no service opens and `work.beads.route` allows it. A real-service
  test holds the two candidate sets identical (`packages/beadhive-core/README.md`).

`bh work loop` passes it automatically. `--dry-run` reports the resulting **`claimable`** set
alongside the decision's bead list, which is a *budget bound* and legitimately includes beads
blocked by a dependency outside the molecule — the two are labelled separately because reading
the budget bound as a dispatch plan is what made this bug hard to see.

### Exit codes — the machine contract

`bh work next` is built for an **external scheduler**, so its exit codes are a stable contract,
not incidental to a CLI:

| Exit | `status` | Meaning |
|---|---|---|
| `0` | `claimed` | Held a bead; `worktree`/`identity` are populated in `--json`. |
| `1` | — | Generic hard error (e.g. a provisioning failure after a won claim). |
| `2` | — | Typer/click's own usage-error exit (bad flags etc.) — **not emitted by this verb's logic**, reserved so a caller can always tell "you passed a malformed flag" apart from a refusal. |
| `3` (`NEXT_DECLINE_EXIT`) | `declined` | Nothing takeable right now (`empty_queue` / `none_eligible` / `all_lost`) — a normal poll result; back off and retry. |
| `4` (`NEXT_REFUSE_EXIT`) | `refused` | The caller declared a seat (`disp/<name>`/`dev/<name>`) that mismatched every candidate it could otherwise have taken (`reason: seat_mismatch`) — a permanent refusal for this identity, not "try again later". |

`refused` fires only when EVERY surviving candidate was seat-mismatched; a mismatch elsewhere in
a mixed queue does not block a legitimate claim (the mismatched id still shows up in the
`refused` list for visibility).

### The `--json` envelope (schema v1, `NEXT_SCHEMA`)

One stable key set for every outcome (`claimed` / `declined` / `refused`) — a consumer branches
on `status`, never on which keys happen to be present:

| Key | Meaning |
|---|---|
| `schema_version`, `command` | the versioned-envelope convention every `bh … --json` payload shares (`jsonout.envelope`); `command` is `"work next"`. |
| `status` | `claimed` \| `declined` \| `refused` — see the exit-code table above. |
| `bead` | the claimed bead's id, or `""` on decline/refusal. |
| `actor` | the identity a claim was **attempted or held** under — server-resolved (step 2 above) when the caller declared no seat. |
| `seat` | `"developer"` \| `"dispatcher"`, derived from `actor`'s prefix. |
| `hive` | the resolved hive name. |
| `worktree`, `identity` | populated only once a claim is won and provisioned (bh-qczj.2); `None` on decline/refusal — nothing was provisioned. `identity` is `{mode, name, email, signing_key, sign}`. |
| `reason` | `""` on a claim; a decline reason (`empty_queue` \| `none_eligible` \| `all_lost`) or `"seat_mismatch"` on a refusal. |
| `tried` | every candidate an actual claim was **attempted** against, in order — the ones that survived `eligible()`'s filters and either won or lost a real race. Empty when nothing was even eligible. |
| `refused` | candidates skipped for a declared-seat mismatch, independent of whether the call ultimately claimed something else — always surfaced for visibility, even alongside a successful claim on a different candidate. |

### Decline semantics — three reasons, all "try again", none an error

A decline (exit 3) is the **normal** shape of an empty poll, not a failure — but the reason
still matters to a scheduler deciding *how* to retry:

| `reason` | When | What it means for the caller |
|---|---|---|
| `empty_queue` | `bd ready` returned nothing at all. | The hive genuinely has no ready work right now. Back off longer. |
| `none_eligible` | Ready rows existed, but every one was filtered — closed, in-flight, or assigned to somebody else. | Other workers already hold the visible queue. Back off normally. |
| `all_lost` | At least one candidate was tried, and every one was claimed out from under this caller. | Real contention: another driver is live and fast. Retry immediately is fine (there is no reason to expect the SAME candidates to still be free), but expect this to resolve once the other driver moves on. |

`refused` (exit 4) is a fourth, DISTINCT outcome and deliberately not folded into decline: it
means the caller declared a seat (`dev/`/`disp/`) that can never match what's in the queue —
retrying the same way will never help. `empty_queue`/`none_eligible`/`all_lost` all mean "ask
again later"; `refused` means "you're asking wrong."

### The concurrency guarantee — what is (and is NOT) promised

**The verb's whole reason to exist**: two drivers can never both end up believing they hold the
same bead. That is proven under real thread concurrency in `tests/test_work_next.py` (the
"concurrency contract" section) — two genuine racers against one ready bead, and against a queue
of several, with a mutation test showing the guard is load-bearing (below).

**What IS guaranteed:**

- At most one caller's `bh work next` ever reports `status: claimed` for a given bead. A caller
  that loses the race gets a clean `declined`/`all_lost` — never a crash, never a false belief
  that it holds a bead it does not.
- Losing a race **advances**, not drops: within one `next_()` call the loop tries the NEXT
  eligible candidate; across repeated calls (an unattended poll loop), a bead lost in one tick is
  simply absent from the NEXT tick's `bd ready` (someone else now holds it) and the loop moves on.
  No candidate is silently skipped because of a lost race.

**What is NOT guaranteed — and why:**

- `bd update --claim` is an **atomic, actor-idempotent claim** from bd 1.3.0 (a conditional
  write on the row: exactly one of two racing claimers succeeds, the loser exits non-zero). A
  non-zero exit is therefore a clean lost race — a decline, never surfaced as an error. A bd
  older than 1.3.4, the supported floor, is refused by name (`bd_floor.require_atomic_claim`),
  and so is a tagged 1.3.x bd on a store already migrated to schema v74, which only bd 1.4.0 or
  newer can open (the store decides, not the channel; a v66 store keeps working with 1.3.x).
  What stays optimistic is
  WHICH bead a driver picks off `bd ready`: the pick-then-claim loop moves to the next candidate
  on a lost race. The re-verify step (`work_next.claim_won`) after every claim attempt is the
  idempotence check on top — it re-reads the bead and requires BOTH that the assignee is us AND
  that the bead actually left `open`, which covers an idempotent re-claim by the same actor and a
  write whose outcome is unknown. Two real concurrent claimers are proven exclusive against a
  real service by `test_real_service_two_concurrent_claimers_exactly_one_wins`.
- There is a real, if small, window between a claim committing and this driver's re-read of it.
  `bh work next` closes that window for **this driver's own belief** (it never reports success
  falsely); a losing driver can still have spent a `bd update --claim` round trip on a bead it
  never gets.

**What an external scheduler must therefore do**, because this verb's contract is "optimistic
claim + honest re-verify", not "atomic reservation":

1. Treat `declined`/`all_lost` as expected, ordinary traffic under contention — not a bug to
   retry-with-backoff-and-alert on. Retry the poll; do not retry the SAME candidate assuming it
   is still free.
2. Never infer "I hold bead X" from anything other than this verb's own `status: claimed`
   response for THAT call. In particular, do not build a scheduler that first reads `bd ready`
   itself and separately calls `bd update --claim` — that reimplements the exact race this verb
   exists to survive, without the re-verify step that makes it safe.
3. Poll, don't assume ordering: because which candidate is "next" is read before it is claimed,
   two schedulers
   started at the same instant may both see the same candidate as "the" next one; only their
   respective `bh work next` calls, not their own `bd ready` reads, decide who actually gets it.

### The decision core (`beadhive/work_next.py`)

The companion pure module — no typer, no `bd`, no git, same shape as `schedule.py` /
`molecule.py` — answers the other half of the question: given a molecule, *what* should happen
next. It is a **12-row first-match priority table** (`done`, `not_dispatchable`,
`halt-on-escalation`, `start`, `resume-changes-requested`, `merge-exactly-one`, `review`,
`finish`, `wrap_up`, `dispatch-up-to-budget`, `wait`, `deadlock-escalate`) returning one
`Decision`, plus a **loop-breaker**: on the Nth identical `action:bead`
(`work.dispatch.max_action_retries`, default 2) the decision converts to `escalate` with a
closed-set reason code (`not_dispatchable` | `deadlock` | `repeated_changes_requested` |
`repeated_merge_failure` | `ambiguous_gate` | `stuck`).

**Nothing stores an attempts counter.** Failure causes are written to beads with
`bd set-state … --reason` (which records an event bead *and* refreshes the `<dim>:<value>` label
cache) and the count is **derived** by counting those event beads. A stored counter would be
runtime state living outside beads — which the runtime epic's invariant forbids — and would need
a staleness/reconcile rule that derivation does not.

Known limit: the event record is incomplete today (of 453 `issue_type='gate'` rows only 406 carry
a created event), so a derived count can **under**-count and the loop-breaker fires late rather
than early — the safe direction. `bh-gj0v9.2` owns classifying that as defect or by design.

## Quiet mode — `bh host quiesce` {#quiet-mode}

Installing a release, or moving a host onto the release pointer, needs every agent on the host
to stop starting new validation while the runs already going finish. A message asking agents to
pause is not enough: on 2026-12-21 a new `bh work submit` started anyway. Quiet mode is the
machine-enforced pause (`bh-d1d87j`).

```sh
bh host quiesce on --reason "installing 0.55"   # [--as <who>] [--json]
bh host quiesce status                         # quiet or not, and the runs still in flight
bh host quiesce off                            # [--as <who>] [--json]
```

While the host is quiet, `bh work check`, `submit`, `merge` and `finish` (with `--group` and
`--molecule` too) refuse **before they start anything**: no worktree, no merge slot, no
validation run, no bead write. The refusal names the reason, who set quiet and when, and exits
`77`. `just attest` and `just remote-attest` run the same guard as their first line
(`uv run --locked python -m beadhive.modules.work.application.host_quiesce guard`, this tree's
code, so it works whatever `bh` is installed). `--override-validation` does not get past it:
quiet is a pause, not a failed gate.

Runs already in flight are never interrupted. The guard is read once, when a verb starts; a run
that started before quiet went on finishes as it would have. `bh host quiesce status` lists them
from each registered hive's validation run ledger (runs whose owner is this host and still
`running`) and says **draining** while any is left, **drained** when none is. A run whose owner
process is gone is shown but not counted: it is a crashed run the next `submit` abandons.

The state is one file, `$BH_HOME/quiesce.json` (`$BH_HOME`, else `~/.beadhive`): `quiet`,
`reason`, `set_by`, `set_at`, and after `off` the `cleared_by` / `cleared_at` with the last quiet
kept for `status`. There is no config key: an absent file is quiet off, which is exactly the
behavior before quiet mode existed. A file that exists but cannot be read counts as quiet (fail
closed); the refusal says so and `bh host quiesce off` rewrites it. `set_by` is `--as`, else
`$BH_DEV`, else `user@hostname`. A second `on` replaces the reason and becomes the owner.

`bh host runtime adopt` and `switch` hold quiet for their own duration and put the file back
afterwards; see [HOST-RUNTIME.md](HOST-RUNTIME.md#quiet-mode-during-adopt-and-switch).

| Exit | Verb | Meaning |
|---|---|---|
| `77` | `bh work check` / `submit` / `merge` / `finish`, `just attest`, `just remote-attest` | Refused: this host is quiet. Nothing started; retry after `bh host quiesce off`. |
| `0` | `bh host quiesce on` / `off` / `status` | Done (an `off` that found quiet already off, too). |
| `1` | `bh host quiesce on` / `off` | The state file could not be written. |
| `2` | `bh host quiesce on` | Usage: `--reason` is required. |

## Configuration

```yaml
work:
  validate_cmd: "just check"     # default validation for any boundary without an override
  validation_slots: 1             # host-wide uniform gate capacity; 0 disables admission
  validation_priority:            # lower validation CPU/I/O priority when supported
    enabled: true
    nice: 10                      # 0..19; non-negative values only
    ionice_class: 2               # 2=best-effort, 3=idle; realtime is rejected
    ionice_priority: 7            # 0..7 for best-effort; ignored for idle
  validation_memory:              # bound validation memory; wait for free memory before starting
    enabled: true
    memory_high: "50%"            # scope MemoryHigh (bytes, K/M/G/T, % of RAM, or none)
    memory_max: "60%"             # scope MemoryMax: the kernel OOM-kills inside the scope
    memory_swap_max: "0"          # scope MemorySwapMax; none leaves swap unbounded
    admission_floor: "10%"        # wait until MemAvailable >= this; 0/none disables
    admission_timeout_seconds: 1800  # then refuse to start (exit 75); 0 waits indefinitely
    admission_poll_seconds: 5
  agent_admission:                # opt-in: refuse claim/assign when the host is short of memory
    enabled: false
    floor: "10%"                  # refuse when MemAvailable is below this; 0/none disables
    tmpfs_max: "none"             # refuse when Shmem (tmpfs scratch) exceeds this; none disables
  container_probe:                # opt-in: merge-tree probe every active container after a landing
    enabled: false
    auto_refresh: false           # refresh clean containers through the lifecycle refresh
    generated_globs: []           # fnmatch globs; a conflict on only these is "generated-only"
  validation_disk:                # refuse to start when a filesystem a run writes is short of space
    enabled: true
    floor: "10G"                  # free space required on worktree root, uv cache, BH_HOME, TMPDIR
    floors: {}                    # per-target override: worktree|uv_cache|bh_home|tmpdir
    paths: {}                     # per-target path to measure instead of the default
  validation_uv_reclaim:          # reclaim uv-cache workspace builds when its disk runs low
    enabled: true
    trigger_free: "30G"           # run at admission below this free space on the uv cache disk
    timeout_seconds: 600          # uv cache lock wait
    extra_packages: []
    quiesce_locks: []             # lane lock files that must be free for the clean
  validation_broker:              # opt-in validation broker engine (bh-qrixp); slots = today
    engine: slots                 # slots | local; BH_VALIDATION_BROKER_ENGINE overrides it
    budget:                       # local only: the most it grants at once
      cpu: 0                      # 0 = every CPU the host reports
      memory: "100%"              # bytes, K/M/G/T, or % of RAM
      pools: {dolt-servers: 28}   # counted pools no sensor can see
    floor:                        # local only: left free of measured availability
      cpu: 0
      memory: "4G"                # the floor is the larger of memory and memory_percent
      memory_percent: 8.5
    packer:                       # local only: the ADR's packer=group defaults
      laggard_first: true
      laggard_flex: true
      easy: true
      headroom_cpu: 8
      group_major: false
      aging: 4                    # only with group_major
    repoll_seconds: 1
    roots: []                     # local only (bh-mf1o4): execution roots, in preference order;
                                  # e.g. [{path: /srv/bh-runs, kind: disk, max_bytes: 200G}]
    setup: ["uv sync --all-packages --inexact"]  # local only (bh-qhrl6): a gate's one setup job
  validation: relaxed            # merge re-test depth: relaxed | conservative | loose (see below)
  validate:                      # optional per-boundary overrides (fall back to validate_cmd).
                                 # a `<phase>-main` key wins when the op targets the integration branch.
    molecule: "just check-all"   #   mol→main pre-land: the full (unit+integration) gate
    merge-main: "just check-all" #   ad-hoc bead → main: the full gate (plain merge→mol stays fast)
  validate_subset: ""            # OPTIONAL, absent by default. Re-run only NAMED tests; one
                                 # required {tests} placeholder, e.g.
                                 #   "./scripts/isolate --profile gate -- uv run pytest -n auto --pyargs {tests}"
                                 # DEVELOPER LOOP ONLY — see "Converging on failures" below.
  always_run: ""                 # OPTIONAL, absent by default. Runs before any recorded verdict
                                 # is honored — the small set a TREE hash cannot vouch for, e.g.
                                 #   "./scripts/isolate --profile gate -- uv run pytest -m always_run"
                                 # See "The always-run set" below.
  review_gate: "human"           # gate at submit: human | timer | gh:run | gh:pr
  runtime: local                 # which scheduler wakes a role binary: claude | local | temporal
                                 # | a registered plugin name (default local — see "Runtime tiers")
  landing: local                 # how merge/finish land on the SHARED integration branch:
                                 # local (--no-ff merge, default) | pr (push + GitHub PR;
                                 # PR-only-main repos — see "PR-governed landing" below)
  push_remote: origin            # remote branch pushes target (submit's gh:* publish + landing: pr);
                                 # also the remote a shared land fetches from and pushes to
                                 # (never `upstream` there)
  integration:
    mode: local                  # local (default) | shared: opt-in multi-writer landing, honoured
                                 # only under the `open` write policy (see "Multi-writer hives")
    max_retries: 3               # shared land: retries after a lost push race
  state_pull: auto               # auto | always: may claim/resume/next skip their state pull?
  state_pull_hq_timeout: 5       # total seconds `auto` may wait for HQ before it pulls
  state_push: sync               # sync | background: where assign/submit push bead state.
                                 # background commits inline and pushes in a detached child;
                                 # for single-host or forwarded hives: other hosts may see an
                                 # assignment 5-10 min late (CONFIGURATION.md "work.state_push")
  integration_branch: "main"     # base the bead branch is measured against
  max_commits: 10                # submit rejects more commits than this over base
  enforce_signing: false         # true: merge refuses ANY commit in the range that isn't
                                 # verifiably signed (see "Enforcing signatures at merge")
  identity:
    mode: agent                  # agent | supervised
    name: "dev/claude"
    email: "agents@example.dev"
    signing_key: "~/.config/bh/keys/claude.pub"
    sign: true
```

`work.validation_slots` is host-owned and shared by all hives/worktrees; per-hive overlays do not
change it. `BH_VALIDATION_SLOTS` overrides the configured value for one invocation. See
[WORKTREES.md](WORKTREES.md#host-wide-admission-and-duplicate-coalescing) for safe tuning,
coalescing, xdist fan-out, and the separate Dolt fixture semaphore.

`work.validation_priority` is host-owned and defaults to the values above. Only non-negative nice
levels and the reduced I/O classes (best-effort or idle) are accepted. Validation commands use the
configured values when `nice` and `ionice` are available. The configured nice value is a minimum:
an already less favored caller keeps its inherited level, and nested validation does not add the
same value again. Run manifests record the requested, inherited, increment, and effective levels.
An active user systemd manager also runs them in a scope with reduced CPU and I/O weights. Set
`enabled: false`, or set
`BH_VALIDATION_PRIORITY=false` for a one-invocation override. The run manifest records the resolved
values and which scheduling controls were applied. Each host mechanism is probed first; missing or
refused controls are omitted so they cannot prevent the validation command from running.

`work.validation_memory` is host-owned (bh-jg7fy). With no swap, a host whose validation lanes
exhaust RAM livelocks in reclaim instead of killing the offender, so the clean-checkout validation
scope also carries `MemoryHigh`, `MemoryMax`, and `MemorySwapMax` (percentages are of physical
RAM; the defaults sit above the ~15 GiB a full gate peaks at on a 47 GiB host). A run that exceeds
`MemoryMax` is OOM-killed **inside its scope** — the host and other lanes keep running — and is
recorded red with reason `memory_limit` (exit 137), even if the command tolerated a killed child.
Admission (`host_slot`) additionally waits, without starting the run and without taking a second
slot, until `MemAvailable` reaches `admission_floor`; the wait is printed, recorded on the run
manifest under `admission.memory`, and after `admission_timeout_seconds` the run is refused with
the retryable exit 75. Every run manifest records `memory`: the applied bounds and the measured
`peak_bytes` (the scope's `memory.peak`, or the largest child's max RSS when unscoped) and
`oom_kills`. Set `enabled: false`, or `BH_VALIDATION_MEMORY=false` for one invocation;
`BH_VALIDATION_MEMORY_FLOOR=0` skips only the floor. Without a user systemd manager or a delegated
cgroup v2 memory controller, the bounds are skipped and the manifest's `memory.note` says why; the
floor still applies wherever `/proc/meminfo` exists.

`work.validation_disk` is host-owned (bh-0mif2a). A full disk turns a green gate into a mid-run
ENOSPC, so admission (`host_slot`) checks free space on every filesystem a run writes: the
worktree root, the uv cache (`UV_CACHE_DIR`, else uv's platform cache; workspace-package wheels
are built there), `BH_HOME`, and `TMPDIR`. Each must have at least `floor` free (default `10G`;
bytes, K/M/G/T or a percentage of the filesystem). `floors` overrides the floor per target and
`paths` relocates the measured path (keys `worktree`, `uv_cache`, `bh_home`, `tmpdir`). Below a
floor the run is refused before it starts or queues, exit 2, naming the target, path and free
space and pointing at the uv workspace builds as the usual reclaimable item; nothing is deleted.
`BH_VALIDATION_DISK_FLOOR` overrides the floor for one invocation (`0` skips the check), and
`enabled: false` turns it off. The record is on the permit as `disk`.

`work.validation_uv_reclaim` is host-owned (bh-kybeap). Every worktree builds its own
workspace-package wheels into the uv cache, and `uv cache prune` misses them. Before the disk
floor is applied, admission checks the uv cache filesystem; below `trigger_free` (default `30G`)
it runs `uv cache clean <names>` for the workspace packages only (names derived from the
`[tool.uv.workspace]` members and the root project, never a list), keeping third-party wheels and
build backends; live `.venv` directories keep their hard-linked copies. uv's own cache lock is
awaited up to `timeout_seconds`, never `--force`. The outcome is on the permit's `disk` record as
`uv_reclaim`. `BH_VALIDATION_UV_RECLAIM=0` skips it.
A cache cleaned in the last 6 h is not cleaned again while free space leaves room above the disk
floor (see CONFIGURATION). Chosen over building with caching disabled,
which would also refetch every third-party wheel. The clean runs only on a quiet host
(bh-55z75u.3): it takes every host validation slot and every `quiesce_locks` file exclusively for
the clean, and on Linux needs no other `uv`/`uvx` process of the user running; otherwise it is
deferred with one log line. A cache whose lock a running uv holds (a run under `uv run` holds its
own default cache) is skipped the same way instead of waited on (bh-5ctrpz). It never runs on CI
(`CI` or `GITHUB_ACTIONS` set).

`work.validation_broker` is opt-in (bh-qrixp, the [validation broker
ADR](design/validation-broker-adr.md)). The default `engine: slots` is today's host admission above,
unchanged. A hive may select its own engine and budget; the host caps the budget (see
[layering](CONFIGURATION.md#validation-broker-layering)). `engine: local` (or
`BH_VALIDATION_BROKER_ENGINE=local` for one invocation) selects the in-process local engine: it
admits a job only when its whole minimum reservation fits `min(budget, measured MemAvailable/CPUs -
floor)` less what is already granted, in cpu, memory and every named pool; orders by priority class,
then laggard first within a gate; grants spare CPU up to each key's `cpu_max` (laggards first,
others keeping `headroom_cpu` back; side by side, `laggard_first` also submits a gate's keys longest
expected first, so the laggard takes its whole grant before shorter keys claim CPU, bh-itn9m);
backfills only where it delays no reserved key (EASY); serves nested requests under
`BH_VALIDATION_LEASE` from the parent's grant alone; and reclaims a dead client's leases. A local
engine that is misconfigured, cannot measure the host (no `/proc/meminfo`) or errors falls back to
the slots engine with a warning.

**Side by side (bh-qhrl6).** Under `engine: local` the attest-key evaluator hands every pending key
of a gate to the local engine as ONE gate group and runs the granted keys concurrently in one shared
clean checkout: a `bh-run-*` directory in the granted execution root, or today's `verify-*` location
without roots. The checkout is set up once, under the first grant, by the gate's per-tree setup job:
the verify init rules, then each `work.validation_broker.setup` command (by default `uv sync
--all-packages --inexact`, so no key's own sync changes the shared `.venv` under another key). Each
key then runs through the same clean-checkout boundary, starting from the parent's environment
filtered by the isolation port's `gate` allow-list (`pass_env` and `pass_env_prefixes`, minus
`unset_env`, read from `scripts/isolation-profiles.toml` in the checkout under test; `bh-07a74z`),
plus its grant (`BH_GRANT_CPUS` and friends, never part of its command; never a stale `BH_GRANT_*`
or `BH_VALIDATION_LEASE`, and never `BH_VALIDATION_BROKER_ENGINE`), and records its own run and
ledger verdict under the same `cmd_hash` as a sequential run. That filtered environment covers
every unfenced step of the key (its recipe shell, `cargo`, `ruff`) and the setup job's
`work.validation_broker.setup` commands; the verify init rules that open the setup job still run
with the parent's whole environment. The isolation port applies the same allow-list to the fenced
command, on both engines. A slots-path key's unfenced steps still inherit the whole parent
environment. Without a readable `gate` profile (the file is missing, unreadable or lacks the
profile) the shared checkout fails before the setup job starts, its verify init rules included,
and the gate's keys run on the sequential slots path, with a warning. The operator rejected the
`bh-6lzzdj` amendment that would have let a key's unfenced steps see the whole parent environment
on the local engine (2026-12-13; `docs/design/validation-broker-adr.md`, Downstream amendments). The
**failure policy** is that the group finishes: a red key does not cancel its siblings, every key
gets a verdict, and the gate's aggregate (and with it the boundary's rollback or bounce rule)
applies once, after the group; `BH_VALIDATION_FAIL_FAST=1` (or
`work.validate.fail_fast: "on"`, a quoted string like `precheck`; see `docs/ATTEST-KEYS.md`,
full-gate phases `molecule`, `merge-main`, `push-main` and `postland` included) still stops
further keys from starting (running keys finish). A key the engine cannot run (it can never fit
the budget, the engine errors, or setup fails) runs afterwards on today's sequential slots path,
with a warning. The gate reports each key's wall time, the group wall and the sum of key walls.
Every lifecycle gate runs its keys this way: `check`, `submit` (bh-dub6mf; it used to run them one
after another, paying their sum), `review --run`, `merge`, `finish`, post-land and the push hook.
`just check-all-native`
does the same with its `attest-*` recipes when `BH_VALIDATION_BROKER_ENGINE` names the local
engine (a clean-checkout validation exports it when config selects `local`). Under `engine: slots`
nothing of this runs.

`work.validation_broker.roots` (bh-mf1o4, local engine only, empty by default) names the
**execution roots** the local engine may place key runs on: each an existing absolute directory
with a `kind` (`disk`, or `tmpfs` for a RAM-backed one) and a `max_bytes` bound. With roots, every
key run is placed on exactly one root, tried in the listed order; it is admitted only when its
expected disk footprint fits `min(max_bytes, measured free space)` less what that root has
already granted, and on a `tmpfs` root the same bytes also count against memory. A gate's keys
share the root of its first admitted key. The run's clean checkout (materialised there with
`git worktree add` when the bead worktree lives elsewhere) and the isolation fence's `TMPDIR`
scratch both live in one `bh-run-*` directory under that root, removed when the run ends; a
killed client's directory is reclaimed by the next run on that root. A missing root, or a `disk`
root that is actually RAM-backed, makes the local engine fall back to slots with a warning.
Without roots, runs use today's locations.

The same guard is available for ad-hoc test runs. It waits for the floor, bounds the command in
its own scope, and reports the peak; it takes **no** host validation slot, so never wrap
`bh work check` or `submit` (which admit themselves) with it:

```sh
uv run python -m beadhive.validation_memory_cli -- uv run pytest -n 2 tests/test_x.py
uv run python -m beadhive.validation_memory_cli --memory-max 8G --json -- just test-unit
```

### Emergency validation bypass

When a hive's gates are broken or causing host thrash, an operator can bypass every validation
phase for that hive with one fleet-scoped toggle:

```sh
bh config set hives.<hive>.work.validation_bypass true --scope fleet
bh config show                         # hive row says: VALIDATION BYPASSED
# perform only the recovery work that cannot wait for the gates
bh config set hives.<hive>.work.validation_bypass false --scope fleet
```

The configured `validate_cmd` and every `work.validate.<phase>` override remain unchanged, so the
last command restores normal validation immediately. While enabled, check, submit, merge,
molecule, union, postland, and push-main print `BYPASSED`, emit telemetry, and append a durable
audit record under the hive's private validation store. A bypass is never stored or reused as a
green receipt and never satisfies an attestation. Review approval, history, topology, dirty-tree,
freshness, merge-slot, and conflict guards still run.

Plain selective submit and merge is the default; a bypass or `--override-validation` is an audited
exception, not a routine step.

This mode permits unvalidated code to land and push. Keep it scoped to the affected hive, inspect
the audit records after recovery, disable it as soon as the gate is usable, then run the restored
configured validation before treating the resulting tree as green.

For one exceptional boundary, a supervised operator can leave hive policy unchanged and authorize
one exact candidate instead:

```sh
bh work submit bh-123 --as dev/alice \
  --override-validation "gate service unavailable; reviewed evidence in incident 456" \
  --override-as "Alice Operator"
bh work merge bh-123 \
  --override-validation "repeat merge gate is blocked by incident 456" \
  --override-as "Alice Operator"
bh work finish bh-epic \
  --override-validation "assembled molecule evidence reviewed in incident 456" \
  --override-as "Alice Operator"
```

`--override-validation` is the required non-empty audit reason. `--override-as` is a separate
supervised human identity: submit's ordinary `--as` still names the developer who holds the claim,
and named agent seats cannot authorize an override. Submit binds the decision to its exact branch
SHA/tree and `submit` phase; merge binds it to the exact landed candidate and `merge` phase; finish
binds it to the exact container SHA/tree and `molecule` phase. Candidate drift refuses the override.

Each use appends a machine-readable `bh:validation-override` bead comment, a separate durable
`BYPASSED` validation record, and a structured telemetry event. It never changes config, creates
or reuses a green receipt, or satisfies push-main attestation. Review, clean target, history,
topology, merge slot, freshness, dirty tree, and conflict guards still run. The option is rejected
for grouped operations because one authorization must name exactly one bead.

`submit` only **pushes** the branch when `review_gate` is `gh:run`/`gh:pr` (CI must
see it); a purely local reviewer sharing the object store needs no push.

With `review_gate: gh:pr`, `submit` also **opens the PR** for the pushed branch (`gh pr
create` against the bead's integration base), or **adopts** the PR already open for that head
branch — a resubmit never opens a second one. The review gate carries the PR number
(`bd gate create --await-id <n>`), so `bd gate check` resolves it when the PR merges, and the
bead records `landing=pr-pending` (reason `PR #<n> <url>`), so `bh work land <id>` completes it
once GitHub reports the PR MERGED (see [PR-governed landing](#pr-governed-landing--worklanding-pr)).
`gh` must be on PATH and the hive GitHub-backed; otherwise, or if `gh pr create` fails, submit
refuses before opening any gate. A contribution (`kind: external`) hive is excluded — its PR
targets the upstream from the fork, which is the contribution plane's job.

## Converging on failures — `work.validate_subset`

A red `bh work check` on a large suite tells you *that* something broke and then makes you wait
~6 minutes to find out whether your fix worked. Set `work.validate_subset` and `check` re-runs
**only the tests that failed**, straight after the red run, using the names the hive's own runner
reported (`BH_TEST_REPORT_DIR`, see [WORKTREES.md](WORKTREES.md)):

```yaml
work:
  validate_subset: "./scripts/isolate --profile gate -- uv run pytest -n auto --pyargs {tests}"
```

- One required placeholder, `{tests}`. A value without it is refused by `bh config set`, and —
  if hand-edited into `config.yaml` — reads back as absent: tier 2 fails **open** to the full
  run, never closed. **Absent is the default and is fully supported**: no key, no converge loop,
  every phase runs whole, exactly as before.
- bh passes the names its report gave it, **verbatim** — JUnit `classname::name`, which for
  pytest is the *dotted module* (`tests.test_a::test_one`), hence `--pyargs` above. Turning those
  into selectors is the template's job; bh never guesses a node id it was not given, and a hive
  whose runner emits nothing machine-readable simply never converges.

**It can never produce a verdict, and that is the whole point.** Re-running only the failures
until they pass is exactly how a flaky suite is laundered into green, so
[the attested-green ADR](design/attested-green-adr.md) makes the confirming run mandatory:

| | |
|---|---|
| converge loop (`work check`) | narrows to what still fails, up to 3 rounds, stopping the moment a round makes no progress → a **CANDIDATE**. `check` still exits red. |
| confirming run (any full, clean phase) | the only run that may write an attestation. Never consults `work.validate_subset` — the gate (`submit` / `merge` / `finish`) does not converge at all. |
| flake report | anything that failed and then passed at the **identical tree** is recorded in `.bh/validation/runs/.summary/<tree>/results.json` and named on the next green run: flaky, not fixed. |

So tier 2 saves the gate exactly nothing. It buys a developer seconds instead of minutes, and it
produces the retry history that makes flakes visible for the first time.

### Post-fix developer check — `BH_CHECK_POST_FIX=1`

After a red full `bh work check`, `BH_CHECK_POST_FIX=1 bh work check <id>` re-runs only the
cases the latest full-red check for that bead and branch reported failing, through
`work.validate_subset`, on the edited (committed) tree. It is **opt-in** and per invocation; it
needs `work.validate_subset` set.

- A pass exits **3**, deliberately non-zero: it is a partial developer signal, **never a
  verdict**. Nothing is recorded green, so `submit`, `merge`, `finish` and attest still require
  the full check. A still-failing subset exits with its own code.
- Exporting the variable persistently (shell profile, session env) makes **every** `check`
  partial and exit 3 on a pass; set it only on the command line you mean.
- When the prior evidence is missing, mismatched, for another tree/bead/branch, or the
  validation command changed since the failing run, bh prints the reason and runs the ordinary
  full check instead.

## The always-run set — `work.always_run`

A verdict is keyed on the **tree**, so honoring one is sound for anything that reads file content
and **unsound for anything that reads git metadata** — `git describe`, commit counts, tag-derived
version strings (the attested-green ADR's *git-metadata asterisk*). Same tree, different commit
means identical bytes and a different commit graph, and no amount of provisioning makes
`git describe` a function of the tree.

`work.always_run` is the command that runs anyway:

```yaml
work:
  always_run: "./scripts/isolate --profile gate -- uv run pytest -m always_run"
```

- **A hit becomes "skip the expensive command", not "skip everything".** The declared set runs
  first, in the hive's own clone — where the tags and history a verdict says nothing about
  actually live — and only if it passes is the hit honored.
- **If it fails, the hit is refused and the ledger is sealed for the rest of the process**, so
  the full run that follows cannot record a verdict over that failure. Structural, not a
  convention: `validation_ledger.record` returns early once sealed, the same latch
  `work.validate_subset` uses.
- **Absent is the default and fully supported**: no key, no spawn, the hit is honored whole,
  exactly as before. Same for a value naming a binary that is not on PATH — the hit is refused
  and the validation runs for real, but nothing is sealed, so a typo costs a re-run rather than
  every verdict the hive earns.
- bh never learns what the value selects. `pytest -m always_run`, `cargo test --test metadata`,
  a shell script — it is spawned opaquely like every other `work.*` command.
- **It is paid on every hit, so keep it to seconds.** In this repo the five marked tests cost
  ~6-9s wall against a ~122s `just check` / ~371s `just check-all`. That is still a large win,
  but a pre-push hit is no longer milliseconds. If yours grows, narrow what carries the marker —
  do not quietly skip it.

The decision lives in exactly one place, `validation_ledger.green_verdict`: submit, every landing
boundary, the pre-push hook and the release pre-flight all ask that one question, so none of them
implements this and none of them can forget it.

## Runtime tiers — `work.runtime`

AGF's lifecycle advances only while something wakes up and runs `bh work` verbs against a
ready bead. `work.runtime` picks **what does that waking up** — three tiers behind one config
key, mirroring the `beads.engine` seam in `engine.py` (a config key selects a thin
implementation from a name-keyed registry, not a plugin framework). Full rationale, evidence,
and the role-binary contract every tier schedules the same way: `docs/design/work-runtime-tiers-adr.md`.
A third-party host such as Gas City registers its own tier; see the
[runtime integration guide](RUNTIME-INTEGRATION.md).

```yaml
work:
  runtime: local    # claude | local | temporal | any registered name, default local
```

| Tier | Wake-up mechanism | Infra | Target | Status |
|---|---|---|---|---|
| `claude` | Task-tool sub-agent fanout — a human's (or headless) Claude Code dispatcher session issues `Task` calls directly | none | one session, harness-bound | **documented, not developed** — this is today's behavior, already works; bh never schedules anything in this tier (see below) |
| `local` | poll loop + `asyncio.create_subprocess_exec` | none | solo / small team — the harness-agnostic default | **implemented** — bh-c6dk.5, `beadhive.localloop`; run it with `bh work loop <epic>` |
| `temporal` | workers polling task queues | Temporal server | fleet, multi-hive, multi-machine | not yet implemented — bh-c6dk.4 |

**The invariant every tier must preserve — no runtime-only lifecycle state.** Gates are
resolved in beads (`bd gate`). Leases are held in beads (`bd heartbeat` / `bd reclaim`). The
merge slot lives in beads (`bd merge-slot`). In every tier, without exception. A runtime MAY
keep a richer *execution* record (retry counts, timings, why something was retried) but is
NEVER authoritative about whether a bead is claimed, blocked, approved, or done. Two
consequences follow directly:

1. **`bh work approve` works with no runtime running.** A human resolves a gate against beads
   directly; whatever runtime is active observes the resolution on its own schedule.
2. **Tiers are switchable mid-flight.** Because no tier holds authoritative state, stopping a
   local loop and starting Temporal workers against the same hive is a restart, not a
   migration.

`claude` cannot be the default precisely because it is the one tier bound to a specific
harness — `local` is the harness-agnostic floor every hive can run with zero infrastructure.

### Replicas and node_id (bh-y85rj)

`bd reclaim` reaps a stale lease so another worker can pick it up — but "stale" is only
meaningful from the replica that granted the lease: a reaper on a SECOND host sees the
granting replica's liveness as stale by up to one sync interval, so it can revert a unit that
is very much alive over there. bd's guard against exactly that is opt-in: set `node_id` (`bd
config set node_id <name>`, or `BEADS_NODE_ID`) and `reclaim` records the granting replica on
each lease and SKIPS one another replica granted (unless `--any-replica`).

**Scoping — per HOST, not per hive.** This hive runs `dolt.shared-server = true`; every hive on
one host's shared `dolt sql-server` is served by that ONE process, so every client of it is one
replica and must share a single `node_id`. `bh` writes it once, to the per-machine
`~/.config/bd/config.yaml` (`bd config set node_id <name>`) — **never** to a hive-tracked file;
committing it would make every clone report the same name and the guard would go
armed-but-inert. `bh hive onboard`/`bh setup` set it from `host.host_id()` (the same stable
per-host identity `bh config init` mints once and never regenerates) if absent, and never
overwrite an existing value; `bh doctor` flags it loudly when unset on a host with a
remote-wired hive, with the exact `bh hive repair --hive <id> --node-id --yes` fix.

**The TTL/cadence constraint bd itself states but bh does not yet enforce or even define:**
grace window and lease TTL must both exceed the interval at which replicas exchange state —
otherwise the remote view a reaper acts on is a full sync interval stale by construction, and
the guard's "meaningful" claim above stops holding. bh's own default lease TTL is 5 minutes
(`coordination.py`'s heartbeat contract) with reclaim's default grace window at 2× that (10
minutes) — but bh has **no defined sync cadence at all**: every `bh hive sync-remote` today is
hand-run, not scheduled. There is currently no interval to safely raise the TTL/grace above;
this is an open constraint on any future multi-host federation design, recorded here rather
than silently assumed away.

### The `Runtime` seam

`src/beadhive/runtime/__init__.py` names the `Runtime` protocol (its types live in the leaf module
`beadhive.runtime.protocol`, re-exported from `beadhive.runtime`): a `name` plus three operations —
`schedule` a role binary for a bead, `observe` whether it finished, and `on_gate_resolved`
react to a review gate resolving. `cancel`, `notify`, `close` and `adoptable` are optional
capabilities, detected per runtime (`can_cancel`, `can_notify`, `can_close`, `is_adoptable`), so
a runtime written against the three operations stays valid. `runtime.get_runtime()` resolves
`work.runtime` through a name-keyed registry that mirrors `claim_authority`'s:
`register_runtime(name, factory)`, `available_runtimes()`. The built-ins `local`, `claude` and
`temporal` register at import (`temporal` still raises `NotImplementedError` naming bh-c6dk.4). A
plugin either calls `register_runtime` itself or declares a `beadhive.runtimes` entry point named
after the runtime: on a registry miss, `get_runtime` imports only the entry point whose name
equals `work.runtime`, never the rest of the group. A second registration of a name
raises unless `replace=True`. `work.runtime` is a string whose **syntax** is checked when the
config loads and whose **registry membership** is checked where the value is used (`bh work
loop`, `bh config set`, `bh config validate`, `bh hive ready`, `bh doctor`); an unregistered name
is rejected listing the available ones, and `get_runtime` raises the same `ValueError`
([gas-city-runtime-seam-adr.md](design/gas-city-runtime-seam-adr.md) Decision 1). The hive's
`managed_repos[].work.runtime` overrides the host value.

`bh work loop` drives every seat the loop dispatches through that one runtime instance, for
`schedule`, `observe` and the gate hook alike. It refuses at start, with a `runtime_unavailable`
line, a name that is unregistered, `temporal`, `claude`, or a factory that returns a non-`Runtime`.
The one accepted exception to "every dispatch goes through the runtime" is the foreground
`bh role` (one seat in the operator's terminal, with live forwarding, signals and the outcome
writer): it spawns its child directly, so it always runs locally, even when `work.runtime` names a
plugin runtime. A guard test pins exactly those two spawn callers.

`on_gate_resolved(resolution: GateResolution)` is called from the loop's gate pass for each
review gate it observes resolving, with `GateResolution(gate_id, bead_id, verdict, feedback_ref)`
where `verdict` is `approved` or `changes_requested` and `feedback_ref` (the gate id) is set only
for a bounce. Delivery is at-least-once (hooks must be idempotent), bounded by
`work.dispatch.poll_interval` with no push doorbell; a raising hook is logged and retried a few
passes, never fatal. A runtime must not re-dispatch: bounced work is re-scheduled by the loop's
own `resume-changes-requested` decision (Decision 3).

Every manual/Task launch and local-runtime launch consumes the same canonical routing decision
shown by `bh work schedule`: required complexity, optional preferred model, selected
`provider/model`, availability source, reason, and warnings. Canonical identity stays in the
runtime/pass envelope and GenAI telemetry. Only the final harness adapter translates it for argv
(for example, Claude receives its Anthropic model name without the `anthropic/` prefix). A strict
blocked verdict never spawns; a loose fallback spawns and remains visible in the envelope.
The public fields and availability caveats are specified in
[Complexity-first routing](COMPLEXITY-ROUTING.md).

#### Outcome sink in bead metadata — `bh role --outcome-sink bead`

A runtime that spawns the seat itself reads the `SeatRun` off the pipe it holds. A process host
that discards stdout or fires and forgets cannot, so `bh role` (the BH-side seat entry point that
wraps `bh-<seat>`) gains `--outcome-sink {stdout,bead}`
([gas-city-runtime-seam-adr.md](design/gas-city-runtime-seam-adr.md) Decision 2):

```sh
bh role developer --bead <id> --outcome-sink bead --session-id <session_id>
```

- **`stdout`** (the default) is today's behavior, byte for byte.
- **`bead`** runs the seat headless in the foreground, still forwards its stdout, and once it
  exits writes the same JSON line to the bead's metadata key `bh.outcome.<session_id>`.
  `--session-id` is the id passed to the seat's `--session_id`. It is minted when unset, and the
  written key is named on stderr. The write is one `bd update --metadata` merge of that single
  key, attributed to the workspace's stamped seat identity (`--actor`). No other metadata key and
  no label is written.
  The flag needs `--bead` and refuses `-d` and the hitch backend, which emit no `SeatRun`.

**Record schema.** The value of `bh.outcome.<session_id>` is one JSON object, either:

```text
SeatRun   { outcome: { status: "done"|"blocked"|"handoff", summary, bead_id?, next_action? },
            session_id, cost_usd, usage, packs }        # as the seat printed it
Envelope  { session_id, cost_usd, usage, terminal_reason } # no outcome: killed or crashed
```

A seat that printed a `SeatRun` or a killed-run envelope has that line stored as it was printed.
A seat that printed neither gets an envelope synthesized by the wrapper, with `terminal_reason`
`no SeatRun on stdout (exit <code>)`, so a crashed run answers `failed` and not `running`
forever. The record is append-only per session: an existing key is never overwritten, and BH
only reads it.

**Reading it.** `beadhive.outcome.read(bead_id, session_id) -> RoleOutcome | None` classifies the
record through `seatrun.classify_run`, the same rules as the stdout path, and maps the verdict
the way `LocalRuntime.observe` does (a parity test pins the two): `done` / `blocked` /
`handoff` carry the seat's summary, and no parseable `SeatRun` is `failed`. A record has no
exit code and none is consulted, so a bare exit 0 is never success here either. `None` means no
answer yet: the key is absent, or the record's own `session_id` differs from the requested one
(a stale session can never answer for a new one). `beadhive.outcome.observe(handle)` is the
ready-made `observe()` for a non-child runtime: the classified record when present, `running`
when absent. Like every `observe()`, it is never authoritative about bead lifecycle. Bead state
still wins.

#### Persisted runtime handles and restart adoption — `bh.runtime.handle`

A runtime whose sessions outlive the loop that scheduled them declares `adoptable = True`
([gas-city-runtime-seam-adr.md](design/gas-city-runtime-seam-adr.md) Decision 4). For such a
runtime only, the loop (never the runtime) writes one metadata document per bead after each
`schedule()`, through the same `bd update --metadata` merge the outcome sink uses:

```text
bh.runtime.handle  { runtime, session_id, role, action, scheduled_at }  # scheduled_at: UTC ISO-8601
```

Each schedule replaces it, and harvesting or cancelling the turn removes it, so a handle on a
bead means the turn has not been harvested yet. `LocalRuntime` is not adoptable and gets no
handle. A `local` hive's restart still reaps orphaned seats and leaves their beads to
`bd reclaim`.

On its first pass, after `bd reclaim`, a loop over an adoptable runtime looks at the molecule's
`in_progress` beads claimed by its own actor whose handle names the same runtime, and calls
`observe()` once on each. `running` puts the bead back in flight with no second `schedule()`.
Its wall-time age is rebuilt from `scheduled_at`, and the heartbeat later in the same pass renews
its claim. A terminal answer is harvested like any finished run. The startup orphan scan does
not run. Adoption runs **after** reclaim, not before: adopting first would put a bead with an
expired lease in flight and then let reclaim revert it underneath the loop, leaving a stale
in-flight entry and a possible double dispatch. A claim `bd reclaim` has reverted is therefore
re-dispatched with a fresh session id, and the old session's late `bh.outcome.<session_id>` record
never answers for the new turn.

Lease expiry wins, and it means the claim's `lease_expires_at` timestamp (ADR Decision 4, operator
decision 2026-11-26), not whatever `bd reclaim` has reverted. `bd reclaim` reverts a claim only
after a grace window past expiry: its `--older-than` flag, a fixed 10 minutes by default (bd
recommends about twice the claim TTL; BeadHive passes no flag, so the 10-minute default applies).
Inside that window an expired claim is still `in_progress` and still the loop's. Before it
observes a candidate, a restarted loop reads the claim's `lease_expires_at` against its wall
clock (`runtime_handle.lease_expired`), and a candidate whose lease has passed is **not
adopted**. It is not observed, not put in flight (so not heartbeated), not harvested and not
released, and no cause is written. The loop logs `session_not_adopted_lease_expired`, naming the
bead, runtime and session, and leaves the bead, its lease and its `bh.runtime.handle` as they
are. The loop runs `bd reclaim` every pass, so once the grace window has passed the claim is
reverted and the bead is re-dispatched with a fresh session id. A row with no readable lease time
is not treated as expired. A `local` hive is unaffected: `LocalRuntime` is not adoptable.

Accepted gaps: a session whose handle write failed (or whose loop crashed between `schedule()` and
the write) is not adopted and can run alongside a re-dispatch of the same bead, and a loop that
stops for good leaves its sessions to lease expiry. An adopted run's cause reason reads
`exit None`, because an outcome-sink record carries no exit code (ADR Decision 2).

A plain shutdown (SIGTERM, a restart) leaves an adoptable runtime's sessions alone. It does not
cancel them, write a cause or release their claims. It still calls the runtime's `close()`, so an
adoptable runtime's `close()` must not end its sessions (a third-party runtime's included). A
lease-loss shutdown cancels the
sessions the runtime can stop. When a session cannot be stopped (no `cancel`, or `cancel`
raised), the loop leaves its claim to the lease, during a lease-loss shutdown or under the
wall-time cap, because releasing it would let the bead start a second session. A runtime's
`observe()` or `cancel()` that raises counts as transient: it is logged and retried, instead of
crashing the pass. This applies to `LocalRuntime` too. The limit
counts calls, not passes. After three consecutive raising `observe()` calls for one bead
(`LocalLoop(runtime_error_limit=...)`), the third answers `failed` and the bead is harvested
with that failure. A run past the wall-time cap is observed by the cap and by the harvest, so it
can reach the limit in two passes. A raising `cancel()` under the cap is retried the same way.
After three consecutive raising `cancel()` calls, what happens depends on the runtime. For an
adoptable runtime the cap stops retrying `cancel` and leaves the claim to the lease. For a
non-adoptable one it writes the cause and releases the claim.

A restart never writes a turn's cause twice. Removing a harvested turn's handle is best-effort.
If it fails, the bead keeps a handle and a terminal record. When the bead's events already hold
that turn's cause, which names its session, the restarted loop only drops the handle. The match
is scoped to the persisted handle's session: a reason that names no session (a failure with no
envelope quotes only its detail) never counts as already recorded, so an earlier turn's
identical failure text cannot swallow the new turn's cause.

`beadhive.runtime_handle.reclaim_refusal(row, now=...)` is the guard for an operator-driven
reclaim. It returns a message naming the runtime and session when the bead is `in_progress`,
has a handle, its session has no outcome record, and its lease has not expired. Otherwise it
returns `None`. No CLI verb calls it yet: there is no operator-facing reclaim that refuses a
live handle. `bh-zaxga` adds `work.reclaim` with `--force`. Until it lands, lease expiry is the
protection. `bd reclaim` reverts a claim only after its lease has expired and its grace window
has passed, and a loop heartbeats the claims of the sessions it has adopted, never a claim whose
lease had already expired when it restarted (above).

#### The conformance kit — `beadhive.runtime.conformance`

Passing the kit is the GO condition for documenting a runtime as supported, and a failure is
the mode-selection signal ([gas-city-runtime-seam-adr.md](design/gas-city-runtime-seam-adr.md)
Decisions 4 and 6). Every failure names the ADR invariant it broke and a fix class:
**GC-fixable** (fix the runtime and re-run) or **structural** (Mode 2).

| Check | Invariant | Class |
|---|---|---|
| `schedule()` returns a `RoleHandle` for the bead | `handle-shape` | GC-fixable |
| `observe()` runs `running` to a terminal outcome | `observe-transitions` | GC-fixable |
| a finished earlier session never answers for a new session on the same bead | `stale-session-rejected` | GC-fixable (outcome sink, ADR Decision 6) |
| `on_gate_resolved` is idempotent and never re-dispatches | `gate-idempotent` | GC-fixable |
| a restarted session answers for the same `session_id` | `same-session-id` | structural |
| no claim, status, label, gate or other metadata write over a full turn (diffed in the bead store) | `no-lifecycle-writes` | structural |
| `verdict_comes_from_the_seat`: a seat that prints `blocked` and exits 0 is observed `blocked`; one that exits 0 having printed nothing is not `done` | `observe-transitions` | GC-fixable |
| `crashed_seat_nonzero_exit`: a seat that exits non-zero without printing is observed terminal and not `done` | `crashed-seat` | GC-fixable |
| `crashed_seat_signal`: the same for a seat killed by a signal (SIGKILL) | `crashed-seat` | GC-fixable |

The last three also diff the bead from the moment the held turn is released, so a lifecycle write
made only when a seat crashes (reopening the bead, say) fails them as `no-lifecycle-writes`.

The outcome sink round trip (`bh role --outcome-sink bead --session-id`) is not a kit check: it
never calls the runtime (only the hive's writer and BH's reader), so no runtime can fail it. It is
tested in BH's own suite (`tests/test_runtime_conformance.py`) and never counts toward the verdict.

Run it from any package that depends on `beadhive`; no BeadHive fixture is needed. With pytest:

```python
from beadhive.runtime.conformance import RuntimeConformanceSuite, RuntimeEnv

class TestMyRuntime(RuntimeConformanceSuite):
    def make_runtime(self, env: RuntimeEnv):
        return MyRuntime(seat_command=env.seat_command)
```

Or from the command line, with a factory `package.module:callable` that takes a `RuntimeEnv`:
`python -m beadhive.runtime.conformance my_pkg.runtime:make_runtime` (exit 0 only on GO).
`env.seat_command` is a `work.dispatch.seat_command` template for a stand-in seat that the
runtime must launch with the settled `bh-<role>` argv. The last three checks call the factory
with their own env, whose `seat_command` ends with `--conformance-turn <turn>` to script how the
turn ends, so the factory must launch the command of the env it is given and must not cache an
earlier one.

`env.hive` is a disposable hive. **By default, when `bd` is on `PATH`, it is a `BdHive`: a real
scratch beads store (`bd init --server`) whose snapshot reads status, assignee, labels, metadata
and gates from `bd` itself**, so a runtime that runs `bd update --claim`, `bd label add` or
`bd gate resolve` is caught by `no-lifecycle-writes` (the Mode 1 versus Mode 2 split of ADR
Decision 4). The JSON `FileHive` is for hermetic unit use only: a runtime's `bd` writes never
reach its files, so it cannot see them, and a verdict obtained on one prints `GO (FileHive:
bd-level lifecycle writes NOT exercised)` rather than a plain `GO`. Do not treat that caveated
verdict as the Mode 1 GO; re-run where `bd` is available. Implement the `DisposableHive`
protocol to run over your own store. Its `seat_command()` carries the same contract as the
stand-in: wait for `release_turn()`, print one `SeatRun` line, **record nothing**, and honor the
appended `--conformance-turn <turn>` (`done`, the default, or `blocked`: print that status and
exit 0; `exit-nonzero`, `exit-silent`, `signal`: print nothing and exit non-zero, exit 0, or die
on a signal). Wrapping the kit's own `seat.py` and passing the arguments through satisfies it.
**A hive that breaks this contract makes the run invalid.** Before it runs any check or calls
your factory, the runner runs the seat directly through all five turns, with no runtime
involved. A seat that writes to the bead, ends a turn some other way or cannot run raises
`HiveContractError`. The run stops there: its only result is `hive_seat_contract`, classed
`hive-side` (never GC-fixable, structural or BH-side), the command line prints it as `INVALID`
and exits 1, and the verdict is `INVALID RUN`: it proves nothing about the runtime, so fix the
hive and re-run. That verdict outranks every other one, including a structural failure, because
under a seat that records for the runtime the other checks' passes mean nothing either. Under
pytest there is no combined verdict: `observe_running_to_terminal` and the last three checks
verify the turns they use and raise `HiveContractError`, and any such failure voids the whole
suite run, the tests that passed included.

Two things the kit does not do, stated plainly. The restart check
(`same-session-id`) re-schedules a *finished* session under the same `session_id`; it does not
restart a live one. And the runner maps any exception a check raises (a crash in the runtime,
a factory error) to a GC-fixable failure, so a crash reads as NOT YET, never NO-GO. A broken
hive seat is not one of these: it is found before the checks and invalidates the run. Polling uses
`RuntimeEnv.clock` / `RuntimeEnv.sleep`, which a test can replace. Each attempt uses a fresh
session id, because session ids are write-once.

##### Who records the result

**The runtime does.** A seat only prints: one `SeatRun` JSON line on stdout. The kit's stand-in
seat does exactly that and records nothing on the bead, so a runtime that starts the seat, drops
its stdout and waits for a record never leaves `running` and fails. A runtime conforms in one of
two ways:

- **It holds the pipe.** It captures the seat's stdout and classifies it, as `LocalRuntime` does
  with `seatrun.classify_run` (`RoleOutcome.from_classification`). Nothing is written to the bead.
- **It goes through the outcome sink.** Whatever launched the seat captures its stdout and, once
  the seat ends **however it ends**, stores it under `bh.outcome.<session_id>`; `observe()` reads
  that record. Empty stdout is stored too: it reads back as `failed`, which is how a crashed
  session stops reading `running`. In production the writer is the
  [`bh role --outcome-sink bead`](#outcome-sink-in-bead-metadata--bh-role---outcome-sink-bead)
  wrapper. In the kit, `bh role` cannot be the writer (it needs a registered hive workspace, which
  the scratch workspace is not), so the runtime's kit adapter launches `env.seat_command`,
  captures stdout and calls `env.hive.record_outcome(bead_id, session_id, stdout)`, which stores
  the same document the wrapper does. A GO therefore does not exercise the `bh role` wrapper
  itself. A wrapper in a separate process has no hive object; on a `BdHive` it can write
  `beadhive.outcome.record_document(stdout, session_id, exit_code=code)` under that key with
  `bd -C <env.hive.store>`.

An exit status is never the verdict.

##### The loop probe (opt-in)

The checks above call the runtime directly. The loop probe drives it through BeadHive's real
dispatcher loop, `LocalLoop`, wired the way `bh work loop` wires it (`runtime=` plus its
`on_gate_resolved`). In the scratch bd store it seeds one in-progress epic with one ready child,
then runs passes over one turn:

1. The loop claims the child and calls `schedule()` once.
2. While the turn is held, `observe()` answers `running`. The bead stays in flight, its claim is
   heartbeated, and `bd reclaim` leaves it alone.
3. Once the turn is released, the loop harvests `done` and writes no cause. The stand-in seat
   started exactly once, under the session id the loop passed.

Around the turn the bead is diffed as in `no-lifecycle-writes`. The loop's own writes are the
loop's: the claim, the heartbeat, and, for an adoptable runtime, the `bh.runtime.handle`
document. A non-adoptable runtime gets no handle from the loop, so a handle on its bead is the
runtime's write.

| Check | Invariant | Class |
|---|---|---|
| `loop_drives_one_turn` | `loop-session-started`: the loop's `schedule()` starts exactly one seat session, under the loop's `session_id` | GC-fixable |
| | `observe-transitions`, `no-lifecycle-writes` (as above, seen through the loop) | as above |
| | `bh-loop`: BeadHive's loop did not dispatch, heartbeat, harvest or clean up a turn the runtime ran correctly | **BH-side** |

A BH-side failure is a fault in BeadHive, not the runtime's, so it is never reported as
GC-fixable. A run with one reads `INCONCLUSIVE` (unless a structural failure makes it NO-GO):
report it to BeadHive. An exception raised inside one of the runtime's own methods is still the
runtime's crash.

A Mode 1 GO should be earned with the loop probe on, over a real bd store. Opt in with `--loop`
on the command line, `run_conformance(factory, loop=True)`, or
`loop_probe = True` on a `RuntimeConformanceSuite` subclass. The probe needs a real scratch bd
store (`bd` on `PATH`). On a `FileHive` it fails as `bh-loop`, and the pytest suite skips it.
While it runs, `BH_HOME` and `BH_CONFIG` point at a throwaway config that reads beads over the
`cli` route, and the shared-server variables are unset. All are restored afterwards.

### The `local` tier — `bh work loop <epic>`

`bh work loop <epic>` drives one molecule to completion with **no human present and no server
running**. One pass, repeated at `work.dispatch.poll_interval`:

```text
bd gate check -> bd reclaim -> renew the host lease (only while workers are active) ->
bd heartbeat each claim -> enforce the caps -> harvest finished seats (stdout-first) ->
work_next.decide -> claim through `bh work next` -> spawn the seat for the decided action
```

Everything it needs is re-derived from `bd` each pass, so **a restart is a no-op by
construction** and the process is meant to run under a supervisor that restarts it. Nothing is
persisted outside beads: the in-flight map is deliberately volatile, failure causes are written
onto the bead with `bd set-state` (an event bead + a `dispatch:<cause>` label), and retry counts
are DERIVED by counting those event beads rather than stored anywhere.

Three behaviors are correctness requirements rather than implementation choices, all measured in
spike molecule `bh-a7so` and recorded in the ADR's Amendment 2 §5:

- **Every seat runs in its own process group** (`start_new_session=True`) and is reaped with
  `os.killpg`, SIGTERM then SIGKILL, polling until the group is *actually* empty. Signalling only
  the direct child orphans the agent underneath it, which then runs the whole task to completion
  and spends a full run of tokens into a pipe nobody holds.
- **SIGINT is never sent.** A SIGINT-cancelled run exits `0`, colliding with the contract's
  `0 = done`. Attempting it raises `localloop.ForbiddenSignal`.
- **The pipe is held from spawn, and the envelope is read before the reap.** Cancelling through
  the ladder — cooperative wrap-up over stream-json stdin, then a `control_request` interrupt,
  then SIGTERM — always returns a priced envelope, so a cancelled run is still attributable.

A seat left running by a loop that was `kill -9`'d is **reaped, not adopted**: its pipes died
with its parent, so it could be neither cancelled nor priced. A restarting loop finds it from
the bead ids plus `ps` (no state on disk), kills the group, and records the cause.

#### Seat authority — every seat is spawned with a bundle

A packed seat binary exposes **no `--permission-mode`**; `--bundle <path>` is the only way to say
anything about a seat's authority from outside it. Spawned without one, a seat resolves
baml-harness's `bare_seat` — posture `plan`, and a roster whose catch-all `ask` is a *refusal*
under headless `-p`. That default is right for an unknown caller and wrong for this one: a write
seat that can reason but never act spends a full model turn per bead to produce `run_blocked`,
re-dispatches into the same denial, and presents as an epic that costs money and never
progresses rather than as an error (bh-xrg1f).

So the loop always passes one. `work.dispatch.seat_bundle` selects it; unset means the bundle bh
ships at `src/beadhive/assets/seat-bundle.json`. Three things about that file are load-bearing:

- **A mode alone would not have fixed it.** `resolve_bundle_seat` falls back to `closed_rules()`
  for any seat declaring no permissions *or* three empty buckets, so every seat declares a real
  roster. `ask` is empty everywhere — nobody is at the terminal.
- **Every seat runs `auto`** (operator direction, 2026-08-12), including reviewer and warden.
  `plan` was rejected because it also blocks tool calls a reviewer legitimately needs. To be
  re-evaluated once real dispatch runs show what each seat reaches for.
- **Read-only is therefore enforced by `deny`, not by the mode.** Claude Code evaluates
  deny → ask → allow, and under `auto` anything merely *unlisted* still gets a safety-checked
  approval — so an allow list cannot make a seat read-only and only `deny` can. Reviewer and
  warden deny `Edit`/`Write`/`NotebookEdit`, commit, push and merge.

`seat_bundle: "-"` opts out and restores the default-closed seat. A `--bundle` already present in
`seat_command` wins over the configured one, so the workaround operators were given while this
was broken keeps working unchanged. `--seat-binary` suppresses the bundle entirely: it
substitutes a different binary with a different contract.

Run the whole thing against a throwaway hive with
[`scripts/demo_local_loop.py`](../scripts/demo_local_loop.py). The demo ends by re-reading every
bead and asserting the molecule reached its terminal state, and **exits non-zero if it did not** —
its exit code, not the tail of its output, is the verdict. It also prints up front which parts of
its own output are timing-dependent (pass numbers, pids, elapsed seconds) and which are fixed (the
sequence of outcomes).

### Why `claude` has no code to run

In the `claude` tier, `bh` itself never calls a `Runtime` object: the dispatcher session
issuing `Task` calls *is* the scheduler, entirely outside this seam. `runtime.ClaudeRuntime`
exists only so `get_runtime()` has a concrete instance to hand back — every one of its methods
raises `NotImplementedError` on purpose, so a caller that mistakenly tries to route through the
seam in this tier gets a loud, actionable error rather than a scheduler that silently does
nothing.

## Self-refine: `show` + `refine`

`submit` rejects a branch with more than `max_commits` commits over the integration
branch, or any non-conventional subject. `show` + `refine` are the worker-side,
**pre-`submit`** tools to get there — squash local checkpoint noise into a few
conventional digests. This is a *worker* step: the Refiner still merges with
`--no-ff` and never squashes at the integration boundary (tiered retention).

Both act on the range `base..wt/bead/<id>`, where `base = git merge-base
<integration_branch> wt/bead/<id>`.

### `show` — read the history before you rewrite it

```bash
bh work show <id>                 # default `log` view
bh work show <id> --view sig --view stat
bh work show <id> --json          # machine input for building a refine plan
```

| View | Shows |
|---|---|
| `log` (default) | one line per commit + noise flags; header counts commits / flagged / `max_commits`. |
| `sig` | author, email, and verified-signature glyph (`✔`/`~`/`✗`/`·`) per commit. |
| `diff` | `git diff base..tip` — the *net* change the whole branch produces. |
| `stat` | files ranked by how many commits touched them (hotspots ≈ fold-able noise). |

Noise flags are **signals, not decisions** (no semantic grouping without a human/agent):

- `marker` — a `fixup!`/`squash!` commit.
- `fixup→<short>` — this commit's files are a subset of an earlier commit's; that
  earlier commit is the likely fold target.
- `run` — shares a conventional `type(scope)` with the previous commit.

`--json` emits `{"base", "max_commits", "commits": [<row + flags>…]}` — the agent
reads this and writes a squash plan.

### `refine` — squash behind a safety net

Exactly one input mode:

```bash
bh work refine <id> --plan plan.json     # explicit squash plan (or `-` for stdin)
bh work refine <id> --autosquash         # fold fixup!/squash! into their targets
bh work refine <id> --since <ref>        # fold <ref>..tip into one digest
bh work refine <id> --plan plan.json --dry-run   # print the would-be log; change nothing
```

The wrapper is the point: when the plan changes history it creates a **backup branch**
(`wt/bead/<id>.refine-<session>`), runs the squash as a non-interactive `rebase`, then enforces a
**byte-identical gate** (`git diff --quiet backup tip`). If the rebase conflicts or the gate
fails, it aborts and hard-resets back to the backup — your work is never lost, and that recovery
ref remains. A successful refine retains exactly its latest backup until submit accepts the exact
branch; a later successful refine reaps older successful backups, and submit reaps the final one.
Re-running a semantic no-op does not mint a backup. Successful merge close/reconcile similarly
reaps accepted `.premerge-*` refs; conflict/red/rejected paths retain them.

**Squash-plan schema** (sparse — commits in no group pass through unchanged):

```jsonc
{ "base": "<optional ref override; default merge-base>",
  "groups": [
    { "keep": "<hash>",                 // retained commit: identity + (default) author date
      "fold": ["<hash>", "…"],          // folded into keep (changes kept, messages dropped)
      "subject": "<optional override>", // omit → keep's subject
      "body": "<optional>",             // omit → bullet list of folded subjects
      "date": "keep|last|<iso-8601>" }  // default "keep"
  ] }
```

One group = refine-as-you-go; N groups = end-of-branch cleanup.

**Timestamps are retained.** Squashing N→1 collapses N timestamps to one per digest,
but each digest keeps its `keep`'s author **identity and author date**, so the timeline
stays spread (not stamped "now"). `date: "last"` or an explicit ISO overrides it.

**Refine as you go** (recommended): `git commit --fixup=<target>` during work, then
`bh work refine <id> --autosquash` — the folds are contiguous, so the rebase is
conflict-free and per-digest dates reflect real cadence.

## Molecule integration branch (two-level)

Kickoff lives on the **integration** plane, not the planning plane. After `bh plan approve`
readies an epic's beads (it does *not* create a branch), a dispatcher opens the molecule:

```bash
bh work start <epic> --as disp/<name>
```

`start` guards that the bead is an epic, is `kickoff=approved`, and that you act as a
dispatcher (`disp/<name>`), then opens the container branch `wt/bead/epic/<epic>` from the
epic's integration base and takes the epic seat. (If `start` is skipped, the first
`bh work assign`/`claim` of a child lazily opens the container too — as long as the epic is
`kickoff=approved`.) Bead worktrees in that molecule fork off the container instead of `main`,
so intra-molecule dependencies compose correctly — bead B sees bead A's already-merged work.

Use `bh work assign` / `bh work claim` to provision each child; these lifecycle steps refresh
the container from its integration base before the child forks. Never merge `main` or another
upstream into the container by hand: the lifecycle writes and validates the canonical refresh
bubble. A hand-made refresh is rejected by the next lifecycle operation that touches the
container, including child dispatch, a single-child merge, or a batch merge.

To refresh the container without dispatching a child, run the same lifecycle refresh directly:

```bash
bh work refresh <epic> --as disp/<name>
```

It takes the same guards as `start` (an open, `kickoff=approved` epic and a dispatcher seat),
refuses a container that already carries a hand-made refresh, and writes the same canonical
`chore(merge): refresh wt/bead/epic/<epic> from <upstream>` bubble. A container already current
through its own refresh history is a no-op.

If the lifecycle refresh conflicts, `assign` / `claim` warn, abort the merge, and leave the
container stale; dispatch continues from the stale base. `bh work refresh` instead refuses
(non-zero exit), aborts the merge, leaves the seat clean, and lists the conflicted paths (and,
when the hive configures the [regenerate tier](#regenerate-tier), why the tier could not take the
conflict). Either way, resolve the conflict **only** in a reviewed reconcile child that absorbs
the integration base, regenerating generated files with their scripts rather than hand-editing
them. Never resolve a refresh conflict by hand on the container, whichever seat you are: every
lifecycle guard (assign, claim, refresh, merge, finish) re-merges each refresh bubble's two
parents with `git merge-tree` and refuses a bubble whose tree differs from that re-merge at any
path its `Bh-Regenerated` / `Bh-Retired` trailers do not name, naming the bubble. A hand
resolution committed with the canonical subject is therefore refused. That child's absorb merge
is not a refresh: until the container records one, `bh work submit` / `bh work finish` of the epic refuse
with "first-parent spine leaves the review range" and name the next step. Run
`bh work refresh <epic>` once the child has landed. If the base has moved past the tip the child
absorbed, it merges as usual. If the container already contains the base tip through that child's
merge, it records the canonical refresh bubble directly: first parent the current container tip,
second parent the base tip, and the container's own tree, so it adds no content.

To hear about a conflict when `main` moves rather than at finish, turn on the opt-in container
probe (`work.container_probe`, [CONFIGURATION.md](CONFIGURATION.md#work-container-probe)). After
every landing on the integration branch (`bh work merge`, `bh work merge --group`,
`bh work finish`), it runs `git merge-tree --write-tree` of the new tip against every active
top-level container and prints one line per container with the landing's output: already current,
merges cleanly, or conflicts, naming the files and whether they are generated-only or code. When a
container's verdict changes, it also records the verdict as the epic's `refresh-probe` state
(`current`, `clean`, `generated` or `code`) and adds a comment naming the files for its dispatcher.
With `auto_refresh: true`, a container that merges cleanly is refreshed through this same
lifecycle refresh; a conflicting one is never merged. The probe never fails the landing.

`bh work merge <bead>` lands each bead into `wt/bead/epic/<epic>` (not `main`). When all beads are
merged, the dispatcher runs the wrap-up verb:

```bash
bh work finish <epic>            # epic-only alias of: bh work merge <epic> --molecule [--rm]
```

This:

1. Guards that the molecule is complete — all child beads are closed — and that no open gate
   names the epic (`security:`, review, `release-hold:`, kickoff or any other), as `merge` does
   for one bead. The gates are read again just before the landing, so one opened during
   validation counts. A `landing: pr` hive's own `pr-merge` gate does not block a re-run; only
   the gate bh opened itself counts as that one (type `gh:pr`, reason `pr-merge PR #<n> <url>`),
   so any other gate that mentions `pr-merge` blocks.

   **From which point a new gate no longer stops the landing.** For an epic, the last read is just
   before the merge commit, or before the PR is opened: a gate opened after that (during the
   post-merge validation, during a shared land's push, or while the PR is open) does not stop it,
   though a re-run of `finish` before the PR is merged refuses. `merge <bead>` and
   `merge --group` read the gates once, when the command starts, before they wait for the merge
   slot. When `merge`, `finish` or `land` closes a bead whose code had already landed, it prints
   one line naming any gate still open. `merge --group` checks the gates first, so a landed batch
   with an open gate is refused; there the line only appears for a gate opened during the run.
2. Validates the assembled `mol/<epic>` branch with the hive's `validate_cmd` (skipped under `loose`).
3. Lands `mol/<epic>` onto the integration branch as one `--no-ff` merge bubble.
4. Closes the epic + swarm and deletes `mol/<epic>`.

The result is a single merge bubble on the integration branch containing all of the
molecule's bead merges — `main` stays untouched and always-green until the whole molecule
is ready.

**Seat enforcement:** an epic may only be assigned to / started by a dispatcher
(`disp/<name>`); any other bead only by a developer (`dev/<name>`). A non-seat (human /
supervised) identity is exempt.

**Backward-compatible:** a bead whose epic has no `mol/<epic>` branch (older molecules or
beads filed outside a molecule) still targets the hive integration branch unchanged.

### Validation modes — keeping the integration branch green

`work.validation` tunes how aggressively the integration tip is re-tested across merge
boundaries. Each bead is always validated in isolation at `submit`; the modes govern the
*combination*:

| Mode | Per-bead merge into `mol/<epic>` | Assembled `mol/<epic>` pre-land | Post-land `main` tip |
| --- | --- | --- | --- |
| `relaxed` (default) | — | re-validated | only if `main` moved (staleness backstop) |
| `conservative` | re-validated after every merge | re-validated | re-validated |
| `loose` | — | skipped (trusts submits) | skipped (warns if `main` moved) |

An **ad-hoc bead** (no molecule) merges straight into `main`. That land is itself a main-merge
gate, so — in *every* mode except `loose` — it always gets a final re-validation of the post-merge
`main` tip (the `on_main` rule), which also covers a `main` that moved under the bead. A bead
merging into its `mol/<epic>` does not (the mol→main land is its backstop).

Two properties hold regardless of mode:

- **Always-green rollback — for branches safe to rewrite.** If a re-validation fails, the
  integration tip is reset to its pre-merge sha *while the merge slot is still held* — no broken
  tip is observable — **but only when the branch is safe to rewrite**: a private `mol/<epic>`
  branch, or an integration branch with no upstream (unpushed). A reset undoes the land's own merge
  and nothing else: if something was committed on the branch, or edited in its clone, while the
  validation ran, the merge stands and the work stays open with a note. A per-bead combined-state
  failure that was rolled back also bounces the bead to `review=changes-requested`. A **shared
  (pushed)** integration branch is never rewritten — the land was intentional; bh escalates loudly
  and leaves the bubble for a **forward fix** (revert or follow-up), with the epic left open. The
  source branch is always preserved either way.
- **Staleness backstop.** If `main` advanced since the molecule was cut, the `--no-ff` land
  combines validated-mol content with newer-main content — a tree that was never validated.
  `relaxed` and `conservative` re-validate that landed tip even though `relaxed` skips post-land
  re-tests otherwise; on red the safe-to-rewrite rule above applies (roll back if unpushed, else
  escalate to forward-fix). The cost is paid only when `main` actually moved.

- **No verdict is not a pass.** A post-merge validation can also be refused before it starts (the
  [free-disk floor](CONFIGURATION.md#work-validation-disk)), interrupted, or killed:
  - *Refused before the merge.* Admission is asked first. If the host would refuse a run the land
    certainly needs, nothing lands and the command exits with the refusal.
  - *Refused after the merge* (the host changed in between). A base that is safe to rewrite goes
    back to its pre-merge tip and the bead stays approved, not bounced; if the merge replayed the
    bead's branch, the branch goes back to its approved tip too, unless it has new commits or
    uncommitted changes: then it is left as it is, with a warning. A shared base, or one with other
    new work on it, keeps the merge; the bead stays open with a note that it is landed but not
    validated.
  - *Interrupted or killed after the merge.* The merge stands and the bead stays open.
  - *Re-running `merge` / `finish` over landed work* closes it only when a green verdict covers the
    landed tree, or a later tree of the base that contains it. Then nothing runs again. Otherwise
    the owed validation runs first, on the base's current tip. A merge the union tier resolved
    owes its `union` validation as well as the post-merge one. Red rolls back where the rule above
    allows it (the tip is this work's own merge, and the clone holds no uncommitted change); if
    not, or if it is refused again, the bead stays open and the message says what is owed. A
    verdict older than `work.ledger_ttl` covers nothing.

  A batch merge validates its pinned head before it merges, so none of this applies to it.

### What a bead merge lands

Under `work.review_gate: human`, `bh work merge <bead>` lands the commit that the bead's newest
approved review gate names, or nothing. A batch merge asks the same of its shared branch.

A review gate is one whose type is `human`, `timer`, `gh:run` or `gh:pr` and whose whole reason is
what `bh work submit` writes: `bh:review <sha>` (or the older `review <sha>`) alone,
`bh:review <sha> batch <group>: <members>` on a gate that blocks one of those members, or
`bh:review <sha> PR #<n> <url>` on a `gh:pr` gate. `submit` refuses a `work.review_gate` outside
those four types. A gate with any other wording, or one that
carries a `security:`, `release-hold:` or `intake-hold:` marker, is never a review gate: it blocks
the merge as any open gate does, and the refusal names who closes it.

| The bead branch, compared with the approved commit | `bh work merge <bead>` |
|---|---|
| unchanged | merges it |
| a commit added, amended, squashed, rebased by hand, or removed | refused, with both commits named and nothing changed |
| replayed onto a newer base by the merge itself (an earlier run was interrupted, or its push failed) | merges it |
| refreshed from its container by `bh work refresh` / `assign` / `claim` (a nested epic) | merges it |
| already landed | reconciles, as described above |
| no approved gate names a commit (an older gate, or no review at all) | refused; the message says that no gate records what was reviewed |
| moves between the check and the merge commit | the approved commit is merged, or nothing is |

The way on from a refusal is another review of the branch as it is. `submit` takes an approved bead
as it stands; `resume` does not, because it only takes a bead that review sent back:

```bash
bh work submit <id> --as <its assignee>
bh work approve <id>                    # a reviewer, not the author
bh work merge <id>
```

A branch that no longer holds any work of its own has nothing to submit. The message then gives the
`git reset --keep` command that puts the approved commit back.

### When a rejection stands

A rejection wins over an approval, also when the two are made at the same moment, from one host or
two. `bh work approve` does not clear a rejection:

- On a bead that reads `changes-requested`, or whose gate a bounce closed, `approve` refuses with
  "the review changed" or "nothing to approve". The bead needs a resubmit before it can be approved.
- "Outcome unknown" means a reply from the store was lost, so a write may or may not have landed.
  Read the gate and the bead before you run the command again.

`merge` and `finish` also read the review history, because a label can be overwritten (an older
`bh` can do it). A gate listing or a label that reads approved does not hide a later bounce:

| Refusal | Way out |
|---|---|
| `<id> has changes-requested` (the label) | `bh work resume <id>`, address the feedback, `submit`, `approve`, `merge` |
| the latest review result is a rejection (`merge <id>`) | `bh work submit <id>`, `approve`, `merge`; `resume` refuses here, since the label does not read `changes-requested` |
| the same, on a batch member (`merge --group`) | `bh work submit --group <ids>`, `approve`, `merge --group <ids>` |
| the same, on an epic (`finish <epic>`) | `bh work submit <epic>`, `approve`, `finish <epic>` |
| the review history could not be read | run the `merge` or `finish` again |
| `open gate(s) block the land`: a gate names the epic (`finish <epic>`) | clear each gate as its line says, then `finish <epic>` |
| `could not read its gates` | run the `merge` or `finish` again |

An epic that a reviewer bounced must be submitted and approved again before `finish`. A bounce that
`finish` recorded itself, for a merge conflict or a red gate, needs only another `finish`.

A bounce that arrives while a merge is already running is not covered: the merge can land anyway.

### Uncommitted work in the bead's worktree

A merge that conflicts replays the bead's branch in the bead's own worktree. It never discards
uncommitted work there:

| Worktree | `bh work merge <bead>` |
|---|---|
| edits to tracked files, no conflict | merges; the worktree is not touched |
| edits to tracked files, or an untracked or ignored file on a path the replay writes, and a conflict | refused before the replay, with nothing changed |
| cannot be read, or has something else checked out, and a conflict | refused the same way |
| removed, but its directory is still there, and a conflict | refused the same way, until you delete the directory |
| edited while the replay runs or is stopped at a conflict | refused; the replay is left in the worktree, and the message gives the command that ends it |
| edited after the replay, when it has to be undone | refused; the branch is left at the replay, and the message gives the `git reset --keep` command that puts it back |

A file marked `assume-unchanged` counts as edited when it is, though `git status` does not show it:
git would overwrite it. A file that git shows as modified only because its content does not survive
line-ending conversion or a clean filter does not count, once the replay has begun. Before that git
itself refuses to replay over it. An edit that such a conversion or filter drops does count.

What is checked out in a submodule is left alone, whatever `submodule.recurse` says. So a submodule
that only the replay moved, or dropped, does not count, and work in it stays there.

Each refusal names the worktree, lands nothing and is not a bounce: the approval stands. Commit or
remove the edits, then merge again. If you see no edits there, run `git status` in that worktree
first: it clears a file whose time alone changed. A commit is work the approval does not cover, so
it needs `submit` and `approve` first, as above.

**Tiered test commands.** Each boundary's command is overridable per-point via
`work.validate.<phase>` (phases: `submit`, `merge`, `molecule`, `postland`, `union`,
`push-main`). A
`<phase>-main` key is preferred when the operation targets the integration branch — so an ad-hoc
bead's merge resolves `merge-main` while a molecule member's merge into `mol/<epic>` resolves the
plain `merge`. The `just` recipes provide the two tiers: `just check` (lint + unit — the fast
default) and `just check-all` (lint + unit + the real-`bd` integration harness). The recommended
wiring runs integration **only at the two main-merge gates** and keeps everything else fast:

```yaml
work:
  validate_cmd: "just check"       # fast default everywhere
  validate:
    molecule: "just check-all"     # mol→main pre-land
    merge-main: "just check-all"   # ad-hoc bead → main
```

Under `work.gate.model: keys` these command strings are only fallbacks: post-land, union and the
push-main miss path run the key evaluator with the phase's profile, and the strings run only on
catalog drift or for a hive with no catalog. See [ATTEST-KEYS.md](ATTEST-KEYS.md#gate-model-and-phase-profiles).

`postland` (fires only when `main` moved) and intermediate bead→`mol/<epic>` merges stay on the
fast `just check`; bump them to `just check-all` if integration-level conflicts start surfacing.

### `push-main` — the pre-push gate, and the verdict it can skip

`push-main` is the outermost point: the gate a `git push` of the integration branch runs. It is
a phase like any other, so it is configured the same way — but it is the only one a *hook*
resolves, through `bh hive hook push-main`:

```yaml
work:
  validate:
    push-main: "just check-all"    # MUST name the command the pre-push hook itself runs
```

The hook asks that verb whether the **exact tree** being pushed already has a fresh green
verdict for that command (`validation_ledger`, keyed on `(tree, cmd_hash)`), and skips the gate
if so — which is the whole point of tree-keying: a `--no-ff` land onto an unmoved `main` produces
a tree byte-identical to the one the land-time `molecule` / `merge-main` run already tested, so
the push has nothing left to prove. Point all three keys at the same command and the land run
covers the push for free.

**Everything else runs the gate.** A miss, a stale entry, a red or malformed record, an
unconfigured `push-main`, a `push-main` naming a *different* command than the hook runs, no
`bh` on PATH, or any error at all: all of them mean "run the full gate inline", exactly as
before the lookup existed. Nothing treats a missing or unreadable attestation as a pass, and
leaving `push-main` unset simply keeps today's behaviour.

**It does not remove the need for the SSH keepalive.** Only the *hit* path is fast; a miss still
runs the full gate (~371s here) inside the push, holding a connection git opened before the hook
started — so push `main` with `just push` (`scripts/push-main.sh`), which sets
`ServerAliveInterval` and verifies the remote actually moved (bh-53o8f).

## Multi-writer hives — `work.integration.mode: shared` {#multi-writer}

A hive that opts in (`hive.write_policy: open` plus `work.integration.mode: shared`, both off by
default) lets every eligible frame run `submit`, `merge` and `finish`, not only the writer. The
operator guide, the accepted risk and the rollout runbook are in
[MULTI-WRITER.md](MULTI-WRITER.md); the key reference is
[`work.integration.mode`](CONFIGURATION.md#work-integration-mode). What changes in this document's
verbs while the mode is active:

- **Worktrees** (`claim`, `assign`, `resume`, container refresh) fork from a freshly fetched
  `<push_remote>/<integration_branch>`; a failed fetch refuses.
- **`merge` and `finish`** land by fetch, `--no-ff` merge onto the fetched tip, the configured
  validation, a secret scan, then a `--force-with-lease` push; a lost race refetches and retries up
  to `work.integration.max_retries` (default `3`), and a textual conflict bounces the bead. The bead
  closes only after the push lands ([the shared land](CONFIGURATION.md#work-integration-shared-land)).
- **`finish`** asks the `publish` capability like `merge --molecule`; **`check`** asks none.
- **Measuring verbs** (`submit`'s history budget, `show`, `refine`, the claim preview) measure
  against `<push_remote>/<integration_branch>`, not the local branch.
- **`claim`** warns when another frame's in-progress claim shares a module with this bead's
  `path:` / `component:` labels (never a refusal), and a double claim found by the writer's
  frame-ref merge is reported on the bead and counted by `bh doctor`. Label every bead so the
  warning can see it.
- **Review state** off the writer is a `review:*` label swap plus a comment event, and review
  gates carry hash ids.

The accepted risk is merge conflicts and double claims; see
[the accepted risk](MULTI-WRITER.md#the-accepted-risk) for what the gates catch and the known gaps.

## PR-governed landing — `work.landing: pr`

Some repos enforce a **PR-only `main`** (branch protection: no direct pushes). There, bh's
local `--no-ff` land can't be pushed — and a GitHub **squash-merge** of a hand-opened PR
defeats every local landed signal (no ancestry, no bh close_reason, no patch-id match),
leaving the seat UNMERGED forever. `work.landing: pr` makes the shared-branch boundary
PR-governed end to end:

- **`merge <bead>` / `finish <epic>` onto the integration branch** do NOT local-merge. They
  push the branch (`work.push_remote`) and open a PR via `gh pr create` (title from the bead
  digest; body carries the id + acceptance). The PR is recorded on the bead
  (`landing=pr-pending` state, reason `PR #<n> <url>`), a **`gh:pr` bd gate** blocks the bead,
  and the bead/epic **stays OPEN**. The assembled-molecule pre-land validation still runs (a
  red molecule never reaches the PR); the post-land tip validation's role passes to **CI on
  the PR**. Re-runs are idempotent — the open PR and its gate are reused.
- **Only the shared boundary is PR-governed.** A bead landing into its molecule container
  (`wt/bead/epic/<epic>`) merges locally `--no-ff` exactly as before; nested container lands
  are unchanged.
- **`land <id>` completes the landing** once GitHub reports the PR MERGED
  (`gh pr list --state merged --head <branch>`): it resolves the `gh:pr` gate (bd's own gate
  watcher may beat it — either order is fine) and closes the bead with close_reason `merged`
  (`molecule landed` for an epic — which also closes adopted origin reports and tears down the
  coordinator seat). It **refuses while the PR is unmerged** — completion is driven by PR
  state, never asserted.
- **Teardown is squash-proof.** `bh worktree prune`'s landed detection also asks gh for a MERGED
  PR that contains the branch's tip (GitHub-backed hives, best-effort, fail-closed), so a seat
  squash-merged on GitHub is reaped. A commit added after the PR merged keeps the seat.
- **Escape hatch:** `bh worktree mark-landed <bead-or-branch>` stamps the authoritative
  close_reason `merged` and records the branch's present tip as landed, so an operator can assert
  a fully out-of-band landing (hand-squashed, landed from another machine, non-GitHub remote) and
  unstick a seat. Prefer `work land` when a PR exists to check.

`gh` is required only when the pr mode is actually used (never at import); with
`landing: local` (the default) behavior is byte-identical to before this mode existed.

## Closing past an open blocker — `bh work merge` / `finish`

The merge itself never depends on bd's dependency graph: the code lands, then the bead is
closed. bd refuses to close a bead that still has an open `blocks` dependency (`cannot close
blocked issue ... (use --force)`). `bh` used to answer that refusal with `--force`, closing
the bead silently past its blocker. It no longer does. A `blocks` edge still open when the
close is attempted means the bead is **merged but kept open**: the output names every open
blocker, a note is written on the bead, and the command exits 0 (the code is on the
integration branch; re-run the same merge/finish verb once the blocker closes and the
idempotent reconcile path closes it). Only open `blocks` edges count (`parent-child`, closed
blockers and resolved gates do not). The unblocked `--force` retry stays for the other
refusals (e.g. a pinned bead).

| Open `blocks` blocker | Verb | Result |
|---|---|---|
| no (none or all closed) | `merge <bead>` / `--group` / `land` | merged, bead closed (unchanged) |
| yes | `merge <bead>` into the container | merged, bead **kept open**, note + output name the blocker, exit 0 |
| yes | `merge --group` (member with blocker) | batch merged, that member kept open and named; other members closed |
| no | `finish` / `merge --molecule` | epic closed, origin reports and swarm bead closed, seat torn down (unchanged) |
| yes | `finish` / `merge --molecule` | container landed, epic **kept open**, blocker named, origin reports, swarm bead, seat and container branch left in place; re-run `finish` after the blocker closes (reconcile path) |

## Conflict handling in `bh work merge`

`bh work merge` resolves merge conflicts through a four-tier ladder — each tier is tried
in order; the first to succeed wins. If all fail the bead is **bounced** for rework; the
bead branch is always restored from a backup ref so no work is lost.

| Tier | What happens |
|---|---|
| **clean** | `--no-ff` merge lands without conflicts — done. |
| **rebased** | The bead branch is rebased onto the current integration tip and the merge is retried. Resolves conflicts caused by trivially diverged history (see). |
| **union** | Path-scoped auto-resolution via git's built-in `union` driver — see below. |
| **bounce** | All automatic tiers failed. `merge` exits non-zero, the bead branch is restored, and the bead is bounced for manual rework. |

### Union tier

Union is a **bounded** auto-resolution strategy: when two branches both append lines to
the same region, git's `union` driver keeps both sets. This is safe for append-only files
such as changelogs, `*.jsonl` ledgers, and registry/list files. It is **unsafe for
arbitrary source code, configuration, or schema files** — do not add those to the
whitelist.

The tier is controlled by `work.conflict.union_globs`, a list of fnmatch globs (default
`[]`, which **disables union** and makes merge behaviour identical to the pre-union
baseline). Per-hive override: `managed_repos[*].work.conflict.union_globs`.

```yaml
work:
  conflict:
    union_globs:
      - "CHANGELOG.md"
      - "*.jsonl"
      - "registry/*.txt"
```

Good candidates: `CHANGELOG.md`, `*.jsonl` ledger files, flat registry/list files.
Unsafe candidates: source files, YAML config, JSON schema — leave those out so conflicts
surface for a human.

**Two safety guarantees — union never lands broken code:**

1. **Path-scoped.** Union applies only when *every* conflicted path matches at least one
   glob. A single out-of-whitelist path skips union entirely and falls straight to the
   bounce.
2. **Validation-gated.** After a successful union merge the hive's `validate_cmd` (under
   `work.gate.model: keys`, the `union` profile through the key evaluator) is
   re-run from a clean checkout. On failure, the integration branch is hard-reset to its
   pre-union tip and the bead branch is restored from its backup ref before bouncing —
   the broken result is never committed.

### Regenerate tier

Not a `bh work merge` tier: the container refresh (`bh work refresh`, and the refresh `assign` /
`claim` run) has an opt-in tier for generated files that a reader needs committed, such as the
contract `inventory.json` ([generated-artifacts ADR](design/generated-artifacts-commit-policy-adr.md),
Amendment 1). It is configured per hive only, as `hives.<id>.work.conflict.regenerate` (see
[CONFIGURATION.md](CONFIGURATION.md#work-conflict-regenerate)); the default `[]` is today's
refresh, byte for byte. Each entry is a `generator` (rewrites whole files from the merged tree)
or a `resolver` (merges one conflicted file from its three index stages) with a required `check`.

| Refresh | What the tier does |
|---|---|
| fast-forward | nothing: the result is upstream's own tree |
| clean merge, every check green | `git merge --no-ff --no-commit`, checks, the same bubble with no trailer |
| clean merge, a generator's check red | runs that generator once, stages its paths into the bubble with trailers |
| clean merge, still red (or a command fails, times out or writes outside its globs) | abandons the tier and records today's plain merge commit; `stale` warning naming the entry (`bh work refresh` exits 0) |
| conflict, every unmerged path covered by exactly one entry with all three stages | resolvers, then generators, then every check; a bubble with trailers |
| conflict on any other path (hand-written, two entries, a missing stage) | aborts as today; the tier never starts |

It fails closed. Every conflicted path must be rewritten and marker-free; nothing outside the
globs of the entries that ran may change (tracked or untracked); no command may change the index
itself (staging is the tier's, so a command's own `git add` aborts); only that exact path list is
staged, as literal paths; every command must exit 0 within its `timeout`, and its process group is
killed after it, whether it finished or timed out. Before the container branch moves, the written
bubble must pass the same merge-tree audit every lifecycle guard runs (below), and the tier moves
`refs/heads/<container>` itself, refusing if a command left `HEAD` on another branch. Any failure
aborts the merge, re-attaches `HEAD` to the container branch, resets the seat to its recorded
`HEAD` and removes the untracked, non-ignored files that appeared since the merge began, so
untracked output goes too while nothing the seat already held is touched (none at all if the seat
could not be listed beforehand). It also aborts before staging a regenerated path that was in the
seat, untracked, before the merge. Commands run in the seat with
`PYTHONPATH`, `PYTHONHOME`, `VIRTUAL_ENV`, `UV_PROJECT_ENVIRONMENT`, `GIT_DIR`, `GIT_WORK_TREE` and
`GIT_INDEX_FILE` removed, and `NO_COLOR=1`, `OTEL_SDK_DISABLED=true`, `UV_FROZEN=1` and the
entry's `pythonpath` set. The tier adds no fence: wrap the argv in `./scripts/isolate --profile
gate --`, as beadhive's own entries do. It takes no validation slot and records no verdict; the
next gate validates the refreshed container as usual.

A bubble the tier changed carries one sorted trailer line per path, and the subject is
unchanged:

```text
chore(merge): refresh wt/bead/epic/<epic> from main

Bh-Regenerated: contract-release src/beadhive/schemas/contracts/v2.0.0/inventory.json
Bh-Retired: docs/design/module-inventory-v1.json
```

**Retired paths.** The three generated files that left every reader are a code constant
(`RETIRED_GENERATED_PATHS`): `docs/design/config-module-structural-metrics.json`,
`docs/design/module-inventory-v1.json` and `docs/design/transport-projection-inventory-v1.json`.
When upstream deletes one and the container still modifies it, the refresh deletes it with
`git rm` and records `Bh-Retired`, even with no entry configured. Any other shape on those paths
aborts as today.

`finish` never runs the tier. If main moved after the container's last refresh and the land
conflicts, or its gate is red on a stale generated file, run `bh work refresh <epic>` and then
`finish` again; running `bh work refresh` right before `finish` is the practice.

## Batch groups — when not to batch

The default unit is one bead per worktree, and **that is the right call whenever beads are
independent**: separate worktrees give you parallel wall-time and each bead lands on its own
clean conventional history. A *work group* batches several beads into one shared
`wt/batch/<group>` worktree, validated and merged **once** as a single `--no-ff` bubble. The
claim/implement/merge mechanics are in the `developer` skill; the scheduling decision (three
triggers, four guards) is in the `dispatcher` skill. This section is the safety
reference — when batching is wrong and why.

### Completing a batch

A batch is claimed, implemented, reviewed, and landed **as a unit** — the per-bead
`submit`/`check` verbs do **not** apply to a batch member (they have no per-bead worktree, and
running them on one prints the batch procedure). The whole flow happens in the ONE shared
`wt/batch/<group>` worktree:

1. `bh work claim --group <ids> --as dev/<name>` — provision the shared worktree and claim every
   member. (For an epic's un-batched children, `bh work claim --collapse <epic>` is preferred: it
   synthesizes the `batch:<epic>` label and provisions the epic container so the batch lands into
   it, not `main`.)
2. Implement every member in that one worktree, one clean conventional commit (or few) per bead.
3. `bh work submit --group <ids>` — validate the shared branch once and open **one** review gate
   whose reason names every member.
4. `bh work approve <any member>` — one approval clears the single gate for the whole batch.
   `bh work bounce <any member>` bounces the **whole** batch back (resolves the one gate, sets
   `changes-requested`); address feedback in the shared worktree and `submit --group` again.
5. `bh work merge --group <ids>` — land the batch as one `--no-ff` bubble into the members'
   molecule container (per-bead commits preserved inside). Under `review_gate: human` this refuses
   unless the batch was submitted **and** approved (no zero-review landing).
6. `bh work finish <epic>` — once the molecule is complete, land the assembled container onto the
   integration branch.

### Guards — when a candidate is not batched

Any guard failure drops the candidate back to singletons. The guards exist because a batch
fails **as a unit** — there is no partial landing.

| Guard | Rule |
|---|---|
| **Cohesion** | Members must share a `component` or be contiguous in the dep DAG. A scattered group is hard to review and fails together. |
| **Size cap** | At most `work.batch_max_size` (default 5) members. Keeps the merge bubble small enough to review and bisect. |
| **Complexity/model resolution** | Mixed complexity never prevents grouping: the session takes the maximum required tier. Mixed `model:` preferences are a visible tier fallback in loose policy and an actionable launch block in strict policy. |
| **No mixed review gates** | Members must share a review gate; mixing `gate:` overrides is refused so one approval covers the whole bubble. |

Planner-declared `batch:<group>` groups are validated against these rules at `bh plan file`
time (see [PLANNING-PLANE.md](PLANNING-PLANE.md)). Auto-detected linear chains are
re-validated by the scheduler at dispatch time (`bh work schedule`).

### Blast radius

A batch fails and bounces **as a unit**:

- If `merge --group` validation fails, no member lands — the whole group bounces for rework.
- If review returns `changes-requested`, every member stays open; the developer must
  address feedback and resubmit the whole group together.
- There is no way to land half a batch; the `--no-ff` merge is all-or-nothing.

This is the price of one merge/validate instead of N. Keep groups small and cohesive so the
blast radius stays acceptable — the size cap of 5 exists for exactly this reason. If
mid-point testability matters (you need to validate bead A before starting bead B), stay
with singletons even when the chain is linear.

### Lossless guarantee

Although members merge together, per-bead commits are preserved **inside** the `--no-ff`
bubble — the batch branch tip is the merge parent, never a squash. `git bisect` can still
reach individual bead commits. The history budget is relaxed to `max_commits × members` at
`merge --group` time to accommodate several beads' worth of commits on one branch.

### Cost trade-off

| | Batch | Singleton (default) |
|---|---|---|
| **Merges / validates** | 1 for N beads | N (one per bead) |
| **Wall-time** | Serial (one agent implements in order) | Parallel (N agents run concurrently) |
| **Failure blast radius** | Whole group bounces on any failure | Only the failing bead bounces |
| **Bisect granularity** | Per-bead commits preserved inside the bubble | Per-bead branch |
| **Review scope** | One gate covers all members | One gate per bead |

Batch wins when wall-time parallelism does not matter (a linear chain cannot be parallelized
anyway) or when validation cost dominates (expensive integration-test setup amortized once).
Stay with singletons when beads are independent and cheap-to-validate — parallel wall-time
is then the dominant win and per-bead isolation makes failures cheap.

## Intake and the outbox

Imported GitHub reports are triaged with `bh work intake|accept|reject|reroute|promote` and
`bh work triage`, and told about their outcome through the supervised outbox (`bh work outbox`,
`bh work labels`; nothing is sent without an operator's approval). A report's dimensions, its valid
states, how each disposition ends (when the report closes, which reply is required, which reason
the GitHub issue closes with) and the invalid states with their repairs are in
[Report lifecycle and end states](INTAKE-LIFECYCLE.md).

## Exclusive primary — which host may run a write verb

On a multi-host factory the write verbs are gated by `guard_primary()`
(`src/beadhive/guard.py`, beside `guard_hq_registry_write` / `guard_hub`). Only the host
holding a hive's **host lease** — `refs/bh/lease/<prefix>` in HQ, see
[design/multi-host-model-adr.md](design/multi-host-model-adr.md) — may write it.

| | verbs |
|---|---|
| **Gated** | `bh work assign` · `claim` · `submit` · `merge` · **`bh plan file`** |
| **Never gated** | `ready` · `list` · `show` · `brief` · `issue` · `review` · `bh sync`, plus every `--preview` / `--dry-run` path |

`bh plan file` is the non-obvious one and the most important: creating children under a
shared parent from two hosts is literally the
[beads#4796](https://github.com/gastownhall/beads/issues/4796) trigger — both allocate the
same child id, the next pull hits an unresolvable PK collision, and sync blocks indefinitely.
Filing from a follower is the known-broken path, not an edge case.

Behavior worth knowing:

- **A factory that has never adopted is not gated at all.** No host lease recorded means
  single-host default, unchanged; exclusive primary switches on when a host adopts.
- **The check is offline.** It reads the *cached* lease in this host's HQ clone, not HQ over
  the network, so an established primary keeps working while HQ is unreachable.
- **A lapsed lease is refused**, including this host's own — that window is exactly when
  another host may have taken over.
- **The refusal names the holder and its expiry**, so the next action is obvious: adopt on
  this host, or run the write on the host named.
- **The gate sits before the merge, never around its close.** A `bd close` (or an operator's
  `bd close --force` retry) after a merge that already landed is bookkeeping cleanup and is
  never blocked by this guard.

### The claim fencing token

`guard_primary` answers "may this host write *right now*?". A worker that claimed a bead six
hours ago needs the other question answered too — *is the claim I have been holding still
backed by the generation in force?* — so `bh work claim` / `resume` stamp the `ClaimRecord`
with this host's `host_id` and the current **epoch** (the adopt generation), and `bh work
submit` verifies it (`guard_claim_epoch`).

The two checks compose, and neither subsumes the other:

- the host lease lapses and nobody re-adopts → `guard_primary` refuses;
- the lease is lost and **this** host later re-adopts → the new generation is live, so
  `guard_primary` is satisfied, but every claim minted under the old epoch is superseded.
  Only the token sees that. The epoch always advances on adopt (never on `renew`) precisely so
  a stale token is detectable.

**A refused submit is not lost work.** The gate is on bead *writes*, never on code, so the
branch stays pushable exactly as it stands — the refusal says so, and prints both recovery
paths: re-adopt on this host then re-ack (`bh work claim <id> --as <seat>` re-stamps the token
under the new epoch) and re-submit, or push the branch and let the current primary land the
bead updates under its own epoch.

The epoch is read from the *cached* host lease — no network, so claiming stays cheap and
workers never poll. The remote `refs/bh/epoch` is re-read and CAS-reserved by each managed
publish; the local claim token is only an early authorization check and grants no remote
authority. Fence and lease carry the same generation by construction because two-phase adopt
records phase 1's epoch into phase 2's lease.

A record with no token (written before this shipped, or on a factory that never adopted) fails
**open** — it is never refused for a token it was never issued.

### Direct `bd`: managed publication + doctor warning

`guard_primary` only gates bh's own write verbs — a raw `bd` invocation never goes through it.
A raw OS-level `bd dolt push` also bypasses the epoch fence: current bd deliberately disables
transport Git hooks. Adopted hives therefore refuse direct `bh bd dolt push|sync`, even for the
primary, and publish through managed paths such as `bh hive sync remotes --push`.
Those paths re-read and CAS-reserve the remote fence immediately before bd, then verify the
exact ticket after. A stale preflight guarantees no data was attempted. A forced takeover in
the CAS→push window can let data land before postflight reports `DATA MAY HAVE LANDED`; this is
not atomic and requires reconciliation.

- **The opt-in `pre-push` hook** remains a compatibility/diagnostic entrypoint for transports
  that do permit hooks. Shipped bd supplies `core.hooksPath=/dev/null`, so it must never be
  treated as authority for bd's data push.
- **`bh doctor`** reports "N local commits made while not primary" per hive: local
  `refs/dolt/data` commits dated after the CURRENT lease holder's `adopted_at`, for any hive
  this host does not currently hold the lease for. Bounded on purpose — only commits made
  strictly after primacy demonstrably passed elsewhere count, not every unpushed local commit
  a healthy single-host workflow racks up between pushes.

Doctor reports the degraded atomic posture on every adopted hive, including the raw-bd bypass.
No hook, local ref, or cached lease is represented as remote write authority.

## State/work pairing — backups before state (condition 18)

**Opt-in, off by default, per hive.** With the hive's `bh.pairing.enabled` policy off (the
default), every verb behaves exactly as on 0.22.x: no push, no `claim-frame`. The design and
its reasoning are in [the M14 decision record](spikes/bh-55vvh-state-work-pairing.md) and
condition 18 of the [writer-partitioning ADR](design/hive-writer-partitioning-adr.md).

The invariant: bead lifecycle state that asserts work is never written unless that work is
already on a backup on the remote. Backups are custom refs
`refs/bh/backup/<bead>/<frame>` on the backup remote — one single-writer ref per (bead, frame),
every write a compare-and-swap, invisible to default clones and fetches. The CAS expectation
(the sha this frame last landed) is mirrored locally at `refs/bh/backup-pushed/<bead>/<frame>`
and in the worktree's `ClaimRecord.backup_sha`.

| Verb | With pairing on |
|---|---|
| `claim` / `resume` | records `claim-frame=<frame>` in hive data (no push — a claim asserts no work) |
| `submit`, `submit --group` | secret-scans and pushes every bead's backup at the validated sha, **then** opens the gate and sets `review=pending`; a push that does not land exits 1 with nothing written |
| `merge` into a container | pushes the container's backup at the post-merge tip before closing the child; a refused push leaves the child open (re-run `merge`, it reconciles) |
| `merge` / `finish` onto the integration branch | no push (the submit backup is retained); reaps backup refs the remote base now covers |
| `abandon` | never pushes; marks a bead with recoverable work `recovery=resumable` (`<ref>@<sha>`) and clears `claim-frame` |
| `check`, `refine`, `backup <id>` | best-effort checkpoint push of the committed tip (warns, never blocks) |

Because the order is enforced when state is *written*, every publisher — the managed push, bd
auto-push, a primary publishing a forwarder's write — only ever publishes state whose work is
already on the remote. The residual non-atomicity is one-sided: work may land without its
state (orphan work, listed by `bh work backup <id> --status`), never the reverse.

```sh
bh hive policy                       # list every key: value, default, source (refused values flagged)
bh hive policy set pairing.enabled true      # writer-only; stored as a bd config row bh.pairing.enabled
bh hive policy set pairing.remote vault      # optional private backup remote (default: work.push_remote)
bh work backup <id>                  # checkpoint now
bh work backup <id> --status --json  # recoverable | unbacked | unknown | suspect, per frame
bh work backup --reap [--dry-run]    # retention sweep
```

Keys (all in the hive's own Dolt data, never `host.yaml`, fleet config or the environment;
invalid values are refused, never clamped, and read as the key's off state):

| Key | Default | Meaning |
|---|---|---|
| `pairing.enabled` | `false` | master switch |
| `pairing.remote` | `""` (→ `work.push_remote`) | backup remote; never `upstream` |
| `pairing.secret_scan.enabled` | `true` | scan new commits before every push; a finding or a missing scanner refuses |
| `pairing.secret_scan.command` | `gitleaks git --no-banner --log-opts={range}` | scanner argv; `{range}` is `<last backup or remote base>..<sha>` |
| `pairing.checkpoint.on_commit` | `true` | `bh work backup --from-hook` from a `post-commit` hook pushes in the background |
| `pairing.checkpoint.interval_seconds` | `300` | heartbeat-tick timer (reserved; not wired yet) |
| `pairing.resume.signature_policy` | `off` | `strict`: unsigned backups read `suspect`, never auto-resumed |
| `pairing.retention.superseded_days` | `14` | other frames' refs after a resumed bead lands |
| `pairing.retention.unlanded_days` | `30` | refs of a bead closed without landing |
| `pairing.retention.orphan_days` | `0` (never) | orphan work |
| `reclaim.failover.mode`, `reclaim.sweep.mode` | `off` | read by the failover adopt (below) / the sweep; `apply` needs pairing |

Recoverability (`--status`) is decided by one fresh fetch: the claim-frame's ref exists and its
tip is not already in the remote integration branch. A failed fetch is `unknown`, which never
licenses a rewind.

### Failover reclaim (M3)

When a hive's primary dies, bd's worker leases die with it, so its claims would strand on the
new primary. A **failover** adopt — one that displaces a placement still naming another frame
(expired, evicted or forced) — reclaims them inside its own adopt bump commit, following the
D5a table of [the M14 decision record](spikes/bh-55vvh-state-work-pairing.md). A **planned
handoff** (the old primary released its lease) applies nothing.

| Claim (`in_progress`) | Outcome |
|---|---|
| `claim-frame` = dead frame, submitted (`review` pending/approved) | untouched; flagged `pairing-violation` if its backup is missing |
| `claim-frame` = dead frame, backup carries work | `resumable`: `open`, unassigned, `recovery=resumable` |
| `claim-frame` = dead frame, no backup or tip already in base | `rewound`: what `bd unclaim --force` leaves; an empty backup ref is deleted after the bump lands |
| `claim-frame` = dead frame, backup check failed | `reclaim-pending`: untouched this run |
| `claim-frame` = dead frame, `strict` signatures and unsigned | `suspect`: untouched, for the operator |
| `claim-frame` = another frame, or none | untouched |

`reclaim.failover.mode` gates it: `off` (default) computes nothing, `report` prints the plan
in the adopt output and writes nothing, `apply` writes it — and only while `pairing.enabled` is
on. Each reclaimed bead gets one audit comment authored `ops/adopt@<new frame>` with the
epoch, the dead frame, the outcome, the backup `<ref>@<sha>` and the UTC time. Re-running the
adopt reclaims nothing twice: once the bump has landed, the re-run stops at its data check.
The hook needs the hive's in-data fence adapter (M1); until a hive's data is cut over it is
dormant.

Which adopts count as a failover: on a `git`-HQ hive, an adopt that displaces another frame's
lease is a failover and one that follows a release is a planned handoff. On a director-placed
hive (`dolt-server` HQ) the frame resumes at the placed epoch, so the displaced placement no
longer says why. The director writes the reason with the placement instead (`bh-16347.6`):
`failover` when its failover loop placed because the observer declared the frame dead, and
`planned` for an operator `bh hq placement place`. The adopting frame reclaims only for
`failover`. A placement without a reason (written before 0.23.0) and a frame that does not read
it (0.22.x, or an earlier 0.23 build) both treat the kind as unknown. Unknown reclaims nothing:
the D5b sweep or the manual runbook (D10) handles those claims, and nothing is ever rewound on
a guess.

## The role-binary contract

Every runtime tier (`claude` today; `local`/`temporal` per
[work-runtime-tiers-adr.md](design/work-runtime-tiers-adr.md)) schedules the same thing: a
compiled seat binary (`bh-<seat>`, built by `beadhive/baml-harness` from a bundle — a
**different repository**, not this one) that is spawned once per turn and reports back over
stdout and its exit code. This is the **normative** shape, matching
[work-runtime-tiers-adr.md Amendment 2 §1](design/work-runtime-tiers-adr.md#1-the-settled-contract)
— not Amendment 1's earlier, superseded contract block.

```text
bh-<seat> --workspace <path> --bead <id> --instructions <file|->
          --session_id <uuid> [--model <tier>]
```

| | |
|---|---|
| **Baked at build** | `PROVIDER` · `permissions` · `permission_mode` · `mcp_config` · `plugin_dirs` · packs digest · the seat prompt (including the interrupt protocol and the commit-after-every-step invariant). A runtime attempt to supply or override any of these is refused — authority is a property of the compiled binary, never of the invocation. |
| **`--workspace`** | The bead's worktree path. Validated before spawn: at minimum it must exist and be a directory; preferably it is a git worktree. A bad path yields a typed result (`beadhive.seatrun.validate_workspace`), never a raw `ENOENT` traceback indistinguishable from an unimplemented-provider panic. |
| **`--bead`** | First-class, not embedded in prose. Makes the round-trip checkable: did the agent work the bead it was handed? `RoleOutcome.bead_id` is cross-checked against it (`beadhive.seatrun.classify_run`'s `bead_id_mismatch`). |
| **`--instructions <file\|->`** | The task/brief — `-` reads stdin, so a brief that outgrows argv limits still fits. |
| **`--session_id <uuid>`** | **Required on create.** The scheduler mints it before spawn — it needs a stable key for the `{bead_id -> (proc, stdin, pgid)}` map it holds to cancel and to notify siblings, and for span/audit correlation from t=0. |
| **stdout** | One line of `SeatRun` JSON — the rich channel. `outcome.status` is the source of truth whenever stdout parses. |
| **exit code** | Target taxonomy: `0` done · `10` blocked · `11` handoff · anything else = did not complete (stdout may be absent). **Unbuilt upstream today** — see the warning below. |
| **RECOVERY** | Re-dispatch a fresh turn against the same worktree; the branch is the checkpoint. `--resume_session` stays on the binary as an optional continuation affordance (measured 1.30× the cost of a fresh turn), never the checkpoint primitive. |
| **CANCEL** | A three-rung ladder — see below. |
| **INVARIANT** | Re-running against an already-advanced bead is a no-op. Mechanized by `beadhive.seatrun.already_advanced`. |

### `SeatRun` / `RoleOutcome`

```text
SeatRun    { outcome: RoleOutcome, session_id, cost_usd, usage, packs }
RoleOutcome{ status: "done"|"blocked"|"handoff", summary, bead_id?, next_action? }
```

`status` is the escalation channel; `summary`/`next_action` are the payload; `packs` are
digest-pinned build provenance. `usage`/`cost_usd` are exact (agreement to ~0.02% against list
pricing) and are safe bases for a budget.

A killed run still emits a priced **envelope** roughly 0.63s later — `session_id`, `cost_usd`,
`usage`, and a `terminal_reason`, but no `outcome` (there was nothing to report). Parse it with
`beadhive.seatrun.parse_envelope`; `classify_run` falls back to it automatically whenever a full
`SeatRun` doesn't parse.

### ⚠ exit code `0` never means "succeeded"

The `0/10/11` taxonomy above is a **target**, unbuilt in the upstream binary as of this writing.
Today exit is a 2-value signal: `0` whenever a `SeatRun` came back on stdout *whatever its
`status` says* (a `blocked` result exits 0, same as `done`), `1` whenever the harness threw
before producing one. **Every caller must treat exit `0` as "go read stdout", never as
"succeeded."** `beadhive.seatrun.classify_run(exit_code, stdout, bead=...)` is the single shared
helper that encodes this rule — it is the only place any tier is meant to consult stdout/exit
classification, and it never derives `done` from a bare exit code. Use it rather than
re-deriving the rule per call site.

### CANCEL — a three-rung ladder

1. **Cooperative** — write the wrap-up instruction to the seat's stdin
   (`--input-format stream-json`); the seat finishes its in-flight tool call, commits
   `wip: interrupted`, emits `INTERRUPT_ACK`, and exits 0 with a `subtype: success` envelope.
2. **Hard** — `{"type":"control_request","request":{"subtype":"interrupt"}}` over the same
   stdin channel.
3. **Signal** — `SIGTERM` to the seat process. **Never `SIGINT`** — a SIGINT-cancelled run exits
   `0`, colliding head-on with `0 = done`.

In all three, **the scheduler must outlive the child and hold the read end of the pipe**, or the
priced envelope goes nowhere. This channel cannot live in BAML — `baml.sys.exec`'s
`ProcessOptions.stdin` is a static string fixed before launch and `exec` returns a result for an
already-finished process, so it structurally cannot hold a live bidirectional stream. Ownership
belongs to whichever supervisor spawns the seat and keeps its pipes — `asyncio` in the `local`
tier, the activity worker in `temporal` — not the harness.

### Scope boundary: what's built where

`beadhive/baml-harness` (a **different repository**) bakes the bundle, builds the seat binary,
and owns everything under "Baked at build" above, including provisioning credentials into a
non-`claude-code` provider's baked home directory (`CODEX_HOME`) as a first-class, reviewed
build step. None of that is this repo's code.

What ships in **this** repo (`bh-c6dk.2`):

- `src/beadhive/seatrun.py` — `SeatRun`/`RoleOutcome` parsing (`parse_seat_run`), the shared
  `classify_run` helper, `validate_workspace`, killed-run envelope parsing (`parse_envelope`),
  and `already_advanced`.
- `tests/fixtures/stub_seat.py` — a reference stub seat binary implementing this entire contract
  (including the full `CANCEL` ladder and the target `0/10/11` exit taxonomy) as a test double.
  It exists because `claude-code` is the only provider marked `implemented: true` upstream and
  there is no built `dist/` binary in this repo — the stub is how the loop is tested and
  demoed without a real provider, demonstrating harness-agnosticism rather than dodging it.

## Not yet wired

- Commit-trailer auto-injection (`Agent-Profile`/`Agent-Session`/`Agent-Model`) —
  needs a per-worktree `prepare-commit-msg` hook; config schema first, hook later.
- The merge-owner/Refiner role and the release-plane `cz check` hook are out of
  scope here (see the broader design docs).
