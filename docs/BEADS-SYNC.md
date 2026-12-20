# Beads sync — distributing issue state to agents (design)

> Status: **design / intent.** It records how `bh` is meant to move beads issue state across
> the hub, each hive, and distributed agents using embedded Dolt and git-native refs — **no
> server required**. Parts are built (see *What exists vs gaps*); the role choreography is the
> target. The branch/worktree side of the same lifecycle is [WORK](WORK.md); the cross-hive
> read cache is [HUB](HUB.md); the optional shared server is [DOLT](DOLT.md).

## The bet: state travels on git refs, not a server

Beads stores issues in **Dolt**, which is versioned like git — commits and refs, pushed and
pulled between copies. Each hive's authoritative issue history lives on **its own git remote**
under `refs/dolt/data` ([OVERVIEW](OVERVIEW.md)). So moving issue state between machines is
just a Dolt push/pull of those refs — the **same transport** as the code branch handoff
(`wt/bead/<id>`). Two git-native channels move in parallel: the **branch** carries the change,
the **Dolt ref** carries the bead's state. No central database has to be online for an agent
to get its work or report progress.

This is why the [DOLT](DOLT.md) shared server is optional and, by default, unused: hives are
embedded Dolt under each repo's `.beads/`, and distribution is git-native.

## Three vantage points

```mermaid
flowchart TB
  subgraph remotes["Hive git remotes (authoritative — refs/dolt/data)"]
    RA[(hive A)]; RB[(hive B)]; RC[(hive C)]
  end
  subgraph bh["bh host — local embedded cache (no server)"]
    HUB[("~/.beadhive/hub: aggregate of ALL registered hives")]
  end
  RA -->|bh sync: dolt pull| HUB
  RB -->|bh sync: dolt pull| HUB
  RC -->|bh sync: dolt pull| HUB
  subgraph dev["developer worktree (local sandbox OR remote host)"]
    DW[("embedded Dolt for ONE hive + wt/bead/&lt;id&gt; branch")]
  end
  RA <-->|"dolt pull (claim) / push (submit)"| DW
  COORD{{dispatcher}} -->|"assign → dolt push state"| RA
  COORD -->|provision + trigger| dev
```

### 1. `bh` (hq) — a read cache over every hive

`bh sync` pulls each registered hive's `refs/dolt/data` into one **local embedded Dolt DB** at
`~/.beadhive/hub` (cloned hives by path; uncloned by a blobless minimal-clone cache). `bh hub bd
ready` then answers "what's actionable anywhere?" across the whole workspace without a server
and without every repo checked out. This is built today — see [HUB](HUB.md). The hub is a
**cache**: authoritative state stays on each hive's remote.

### 2. `developer` — one hive, one bead, anywhere

A developer agent (a local sandbox folder elsewhere on the box, or a wholly separate remote
host) does **not** need the hub or the central server. It pulls **its own copy of the one
hive's Dolt remote**, giving it that hive's issues, then works the assigned bead in its
worktree. On a remote host the worktree can't share a local object store, so the hive is
cloned and the `bead/<id>` branch + `refs/dolt/data` are the only things that cross — exactly
the handoff medium [WORK](WORK.md) and the `bh work` impl spec describe.

### 3. `dispatcher` — assign here, run there

The dispatcher owns the cross-boundary transfer:

1. **Assign + publish state.** `bh work assign <id> --to dev/<name>` stamps the assignee in
   beads, then **pushes that state to the hive's remote** (`bd dolt push`). The assignment is
   now durable on the ref, not just in the dispatcher's local DB.
2. **Provision the worktree wherever** — local sandbox or remote host.
3. **Trigger the developer**, which **pulls the hive's Dolt remote** (sees the assignment) and
   `bh work claim`s the bead as its own actor (→ `in_progress`).

State crossed the boundary entirely through git refs: the dispatcher never reaches into the
developer's machine to mutate a database — it pushes a ref, the developer pulls it.

## The choreography (assign → claim → submit → merge)

```mermaid
sequenceDiagram
  participant C as Dispatcher
  participant R as Hive remote (refs/dolt/data + branches)
  participant D as Developer (sandbox/host)
  participant M as Merger
  C->>R: bh work assign --to dev/x  +  bd dolt push (assignee, status=open)
  C->>D: provision worktree + trigger
  D->>R: bd dolt pull (sees assignment)
  D->>D: bh work claim (→ in_progress, identity+signing)  +  push state
  D->>D: implement in wt/bead/<id>, self-refine
  D->>R: bh work submit (push bead/<id> branch + review:pending + gate)
  Note over C,D: review runs async (bd gate)
  C->>R: bd ready --gated → outcome
  alt changes-requested
    C->>D: trigger bh work resume (pull feedback, re-submit)
  else approved
    M->>R: merge-slot acquire → --no-ff merge → close → push state
  end
```

Every arrow to/from **R** is a Dolt push/pull of `refs/dolt/data` (state) or a git push/pull
of the `wt/bead/<id>` branch (code). Nothing requires a live server; an offline agent simply
syncs when it reconnects.

> **Not the same as a fleet host switch.** This section is about one developer/one bead moving
> to another host, mid-assignment. Relocating an operator's **entire fleet** (every registered
> hive's branches + Dolt state) to a different physical machine is a separate flow — see
> [CONTROL-PLANE.md — Relocating the fleet to another host](CONTROL-PLANE.md#relocating-the-fleet-to-another-host-pack-up-before-host-switch).

## Local vs remote developer

| | Local sandbox (same box) | Remote host |
|---|---|---|
| Code | linked `git worktree` (shared object store) or a clone | full clone of the hive |
| Bead state | shares the hive's embedded Dolt, or its own pull | own `bd dolt pull` of `refs/dolt/data` |
| Identity/signing | worktree-scoped git config ([WORK](WORK.md)) | same, but the signing key must be **injected**, not a local path |
| Handoff medium | branch + Dolt ref (object store may be shared) | branch + Dolt ref **only** |

The remote case is the strict superset: design for "only the branch and the ref cross" and the
local case falls out for free.

## What exists vs gaps

**Built today:**

- Embedded Dolt per hive under `.beads/`; authoritative history on each hive's git remote at
  `refs/dolt/data` (`bd dolt push` / `pull`).
- `bh sync` → the local hub cache aggregating every registered hive ([HUB](HUB.md)).
- `bh -a bd dolt pull` to refresh cloned hives; minimal-clone bootstrap for uncloned ones.
- `bh work` lifecycle verbs over the local bead DB ([WORK](WORK.md)).
- **State push/pull wired into `bh work`** (bh-dw3e.6, through `Engine.push_state`/
  `pull_state`): `assign`/`submit` `bd dolt push` the new state; `claim`/`resume` `bd dolt pull`
  first, so a developer on another host actually sees the assignment. A push/pull failure never
  blocks the verb — the local DB mutation these verbs exist for has already happened by the
  time it runs — and a solo/no-remote hive is a silent no-op, not a warning.
- **Federation ops on the Engine seam** (`Engine.federation_status`/`sync_state`, bh-wty3.1):
  read-only per-peer sync status (`bd federation status --json` — reachability, ahead/behind,
  conflicts; a real network fetch, so callers own when to pay it) and bidirectional sync
  (`bd federation sync`, optionally `--peer`/`--strategy ours|theirs`; with conflicts and no
  strategy bd pauses and the outcome reports the conflicted tables). Both parse defensively
  and never coerce a failure or unreachable peer into looking in-sync.

- **Batch bead sync in the host daemon** (`hive.sync`, trust-profiles ADR section 5,
  bh-midl0; every switch off by default). With `hive.sync.auto_push.enabled` the daemon pushes
  a hive on a timer (`auto_push.interval`, default `5m`, provisional until the push-cadence
  spike `bh-infra-b7at` reports) and early after `auto_push.max_pending` commits; a failed push
  backs off within `auto_push.retry_backoff` and never blocks a verb. Only the writer pushes
  `main` (the same `bh_writer` check as a manual push); a replica under the `open` write policy
  publishes only `refs/dolt/frame/<id>`; any other non-writer pushes nothing. With
  `hive.sync.auto_pull.enabled` a replica pulls on `auto_pull.interval`, and the writer under
  `open` runs the frame-ref merge (no `--strategy`; `metadata.clone_id` stays the writer's; an
  id collision is held, never resolved by taking a side; a conflicting ref blocks nothing).
  `hive.sync.auto_commit: batch` maps onto bd's `dolt.auto-commit` so local writes coalesce
  until the next flush. **Durability contract** (amended 2026-12-14, DECISION `bh-8v5mxc`): a
  durable verb (`hive.sync.durable_verbs`: `submit` and `finish`, and `close` if added) returns
  once its state is committed locally, its work backup is pushed (condition 18's ordering,
  unchanged), and a flush is requested; the state is published when the pusher's next push
  lands. `submit` and `finish` request an immediate flush, the pusher's interval defaults to
  10 minutes (configurable), and release and push-main always flush first. Residual risk,
  accepted: losing the frame's disk before a flush loses those commits; claims rewind and the
  work is resumable from its backup. The single pusher that carries this contract,
  `hive.sync.single_pusher` (`bh-kptl2v`), is opt-in and off by default; while it is off,
  `submit` and `finish` keep today's best-effort push (inline, or `submit`'s detached child
  under `work.state_push: background`) and `auto_push.interval` defaults to `5m`.
  `bh work close --await-sync` asks the daemon for a flush and waits for the push that started
  after the close. Every
  background push and pull records a typed outcome in `$BH_HOME/state/hive-sync.json`;
  `bh doctor` (write policy section) shows pending commits, the last push, the last error and
  the next retry per hive.
- **A replica never merges on pull (bh-cwyj6s).** `bd dolt pull` commits the working set first
  (`auto-commit before pull`, still so on bd 1.4.0) and then merges, which on a frame that is
  not the writer leaves commits nobody will push and a later conflict. So on a *fenced* replica
  (not the hive's writer, and not under the `open` write policy, whose replicas own commits)
  every bh pull (`bh hive sync remotes`, the daemon's `auto_pull`, the `claim`/`resume`
  refresh) and `bh host adopt` first levels `main` with `<remote>/main`: bd's own commits (the
  auto-commit, its pull merges, a join's `bd init`) and any uncommitted working set are kept on
  a local dated branch `bh/replica-kept/<UTC stamp>-<hash>` and `main` is reset, so bd's pull
  is a fast-forward; whatever bd still commits during the pull is kept and reset the same way —
  on bd 1.4.0 that includes `bd: recompute is_blocked after pull`, which bd commits even on a
  fast-forward when the pulled range leaves the derived `is_blocked` column stale (the replica
  then mirrors the writer's value until the writer recomputes). Any other local commit refuses
  the pull (and the adopt), naming the commit, with nothing reset; the `claim`/`resume` warning
  names it too. The writer, a single-host hive and a forwarded checkout pull exactly as before.
- **The `hive.sync` loop as the single pusher (`hive.sync.single_pusher`, bh-kptl2v; opt-in,
  default off).** With the key on for a hive, the host daemon's `hive.sync` loop is the ONE
  pusher of that hive's store on this host. The lifecycle verbs (`submit`, `assign`, `finish`,
  `close`, `bh hive sync`, the non-writer merge publish) commit locally (`bd dolt commit`), push
  the work backup where they did before, mark the store unpushed and return: no push and no
  child process, so `finish` no longer pays a 7-10 minute fsck inline. `submit`, `finish`,
  `bh hive sync` and a durable or `--await-sync` `close` also request an immediate flush (the
  loop pushes at its next 5-second poll); the others ride the timer (`auto_push.interval`, `10m`
  when unset) or `auto_push.max_pending`, so N verbs inside one interval produce one push. A
  failed push backs off within
  `auto_push.retry_backoff` and is retried while anything is pending. Explicit flushes request a
  push and wait for the first one that STARTED after the request; a failed push or none within
  the timeout is reported and exits 1:
  - `bh hive flush [HIVE] [--wait] [--timeout S]` (default timeout 1800 s), the operator verb;
  - `bh hive sync --push` (the default pull-then-push only requests one);
  - `just push` and `just release`, through `bh hive flush --wait`, before git connects;
  - `bh host retire` and `bh host lease release` (`--all` too), before the lease is yielded: once
    it is gone this host no longer pushes the hive, so a failed flush keeps the lease.

  Until the push lands, `bh doctor`, `bh hive ready` and the verb banner report the store as
  `flush pending` from its oldest unpushed commit (markers at
  `$BH_HOME/run/state-push/<store key>.flush.json`, keyed like the push lock and cleared by the
  next successful push of the store, whoever runs it). `bh report` keeps its inline push: it
  pushes only an uncloned hive's hub cache, which no pusher serves; so do `bh hive sync` legs
  with `--remote`, `--force` or an HQ-declared remote, and any checkout the loop does not serve
  (not a registered hive, or no checkout on this host). With the key off nothing changes: every
  verb pushes as before, under the lock below.

  The pusher is the host daemon (`bh host daemon serve`), so it must be running. The daemon starts its
  `hive.sync` loop only when some registered hive has `hive.sync` on at start: after turning the
  key on for the first hive of a host, restart the daemon. A host that stops being the hive's
  writer (a deposed writer) keeps its unpushed commits: its loop records the push as `skipped`,
  an explicit flush fails at once with that reason (`bh hive flush --wait` exits 1) and the store
  stays `flush pending` until it is published from the writer side. The loop serves its hives one
  at a time, so one hive's push (7-10 minutes of fsck on the factory's store) delays the timer
  and flush pushes of every other pusher hive on that host by as much.
- **One push per store at a time on a host (bh-8jvrue, bh-x1g80e.3).** Every push of a bead
  store that bh issues holds one `flock` for that store around the whole push. `Engine.push_state`
  takes it for the bead-state pushes of bh's verbs and loops: inline verbs (`finish`, `close`,
  `report`, `bh sync`, `bh hq push`, onboard, public and fence publish), the `hive.sync` loop and
  the `work.state_push` background child. The `fence_data` engines take the same lock around
  their own pushes (fence cut-over step C5, rollback step R4, writer adopt step 2, the orphan
  divert, the open-policy frame publish), as does `bh hive sync`'s `bd federation sync`
  (`Engine.sync_state`), and so does every operator passthrough that can push the store
  (`bh bd dolt push`, `bh bd sync`, `bh bd federation sync`, `bh bd sql` running `DOLT_PUSH`). A
  push to another branch or ref of the same store still takes it: the remote manifest is per
  database. The lock is keyed by the store (the shared-server data
  directory plus the database name), so clones and worktrees of one hive share it and two hives
  on one server do not. It is re-entrant per thread: the open-policy publish and the orphan
  divert run inside `Engine.push_state`'s hold and re-enter it rather than wait on themselves.
  Re-entry is recognised by the lock file's identity (device and inode), not its path, so a bh
  home reached through a symlink re-enters too; the background child's hold is re-entered by
  any thread of the child (bh-hm1jnw). The holder writes its pid and start time into the lock
  file while it holds it. When a holder has held the lock past the push timeout (the fsck
  allowance of the largest store plus the transfer margin) and runs no `bd`/`dolt` process,
  `bh doctor` and `bh hive ready` report a `wedged push lock` with its pid. They only report:
  nothing kills the holder or breaks the lock.
  Concurrent pushes of one store would race on the remote's manifest (an S3 remote without
  conditional writes keeps the last writer) and each would run its own whole-store `dolt fsck`.
  The lock has no off switch. A background child still stands down when a queued push will
  carry its commit; an inline caller always waits (printing one `waiting for this store's push
  lock` line) and pushes. Every `Engine.push_state` push, inline ones included, appends one line
  to `<bh home>/logs/state-push.log`; the fence_data and passthrough pushes hold the lock but
  write no line there. Two limits:
  - **Pushes bh does not issue take no lock.** A `bd dolt push` run outside bh, and bd's own
    `dolt.auto-push` (which a bh hive must not enable), bypass it; `bh doctor` already warns
    that a raw `bd dolt push` bypasses bh.
  - **One bh home per host.** The lock files live under `$BH_HOME/run/state-push`, so pushers
    exclude each other only when they share one `BH_HOME`. Every bh process of one host user
    does by default; two pushers of one store with different `BH_HOME` values do not.

  Every push call site in `src/` and how the lock covers it (bh-x1g80e.3 sweep; the static test
  `test_every_raw_push_site_is_classified_and_held_under_the_store_lock` fails on a new one):

  | Call site | Push | Covered by |
  |---|---|---|
  | `engine.py` `BdEngine._push_state_locked` | `bd dolt push [--remote] [--force]` | `Engine.push_state` holds `store_lock(cwd)` around it; every `push_state` caller (`work`, `work_close`, `report`, `sync_remote` incl. host retire, `hq`, `onboard`, `public_publish`, `hive_fence_cli`, `hive_sync_loop`, the `state_push` child) |
  | `fence_data.py` `BdServerEngine.push` | `bd dolt push [--remote <r>]` | `with self._push_lock()`: cut-over C5 and rollback R4 (`DoltMerge.publish`), writer adopt step 2 (`HiveFence.push`), the open-policy frame publish (`write_policy_publish`, re-enters the `push_state` hold) |
  | `fence_data.py` `BdServerEngine.push_branch` | `CALL DOLT_PUSH(<remote>, 'main:<branch>')` (held session or `bd sql`) | `with self._push_lock()`: the orphan divert (`fence_orphan`, re-enters the `push_state` hold when its preflight runs there) |
  | `fence_data.py` `DoltCliEngine.push` | `dolt push <remote> main` | `with self._push_lock()`, keyed by its database directory, which is the store `push_state` derives from the hive; same callers as `BdServerEngine.push` in embedded mode |
  | `fence_data.py` `DoltCliEngine.push_branch` | `dolt push <remote> main:<branch>` | `with self._push_lock()`: the orphan divert in embedded mode |
  | `bd.py` `_run_one` | operator passthrough `bh bd dolt push` (`push` anywhere among the `dolt` positionals, so `dolt --remote origin push` counts) | `state_push.store_lock(cwd)` around the bd run (refused with a message when the lock cannot be taken); the shared matcher `guard.is_store_publish` (`store_publish_form`) fails closed, classifying from the first `dolt` / `federation` / `sql` word when an unknown leading flag leaves the verb unparsed |
  | `bd.py` `_run_one` | operator passthrough `bh bd sync` (top-level: pull, conflict check, then push to the configured Dolt remote) | the same `store_lock(cwd)`; `bh bd backup sync` is not this verb and stays unlocked (row below) |
  | `bd.py` `_run_one` | operator passthrough `bh bd federation sync` | the same `store_lock(cwd)`: it pushes the store to each peer remote |
  | `engine.py` `BdEngine.sync_state` | `bd federation sync [--peer] [--strategy]` (`bh hive sync`, `hive_sync.py`) | holds the same `store_lock(cwd)` around the bd run, so it matches the passthrough `bh bd federation sync`; a lock it cannot take is a failed outcome and bd does not run |
  | `bd.py` `_run_one` | operator passthrough `bh bd sql` whose query calls `DOLT_PUSH(` (any case) | the same `store_lock(cwd)`; a query without the call (`SELECT ...`) stays unlocked |
  | `beadhive_hq_storage_dolt` `SqlDoltMerge.publish` / `publish_branch` SQL fallback | `CALL DOLT_PUSH` | not reached from `src/`: a fence node always hands its engine, so these delegate to the engine pushes above; the engine-less SQL capabilities (`hive_server_capabilities`, `operator_capabilities`) serve accounts only |
  | `beadhive_hq_storage_dolt` HQ / config stores and `SqlConnectionFenceEngine` | `CALL DOLT_PUSH` over DB-API | not called from `src/` today (package contract tests only); a caller that wires them must take the lock |
  | `bd backup sync` (`engine.backup`, `backup.py`) | `DOLT_BACKUP sync` | not a push of the store's remote: it writes the backup destination, not the remote manifest |

**Gaps (the net-new this design asks for):**

- **Per-hive developer bootstrap.** A one-shot "give this sandbox/host just hive X's beads" (the
  developer-side analogue of `bh sync`, scoped to one hive).
- **Remote triggering + key injection.** Launching the developer on a remote host and
  injecting its signing key (local key *paths* are meaningless there) — spec'd in
  the `bh work` impl spec, not built.
- **Conflict-free state merge.** When the dispatcher and a developer both push bead state,
  Dolt merges the refs; the rules for the bead row (assignee/status) need to be pinned.

## The epoch fence beside the data (multi-host)

A hive has one of two fences. Which one is in force is decided by the hive's **data**, not by
any config key ("data is the switch"): a hive whose `main` carries the `bh_writer` table is
**cut over** to the in-data fence; every other hive keeps the legacy `refs/bh/epoch` fence. 0.23.0
installs nothing on its own. An operator cuts a hive over, one hive at a time, with the hidden,
temporary `bh hive fence` verb described only in the
[cutover runbook](design/hive-writer-cutover-runbook.md). Design:
[ADR](design/hive-writer-partitioning-adr.md) Decision 2 and its binding conditions.

### Cut-over hives: the fence in the data

A cut-over hive carries its writer token in its own Dolt `main`: `bh_writer` (who writes, at which
epoch), `bh_epoch_live` (the live epoch, a singleton), `bh_write_mark` (one row per write, stamped
with the epoch it was written under) and its `bh_*` triggers: 44 on a bd 1.3 (schema v66) store,
56 on a bd 1.4 (v74) store, whose four new versioned tables are guarded too
(`src/beadhive/fence_schema.py`, `src/beadhive/fence_data.py`). Three things enforce it:

- **The remote's non-fast-forward CAS.** A stale writer that pulls first sees the new writer and
  stops. One that pushes without pulling loses the race.
- **Epoch retirement by foreign key.** Each adopt bumps the epoch, so a mark stamped by a retired
  epoch violates its foreign key and the write fails.
- **A local guard trigger** on every bd table, which stamps the mark and refuses a replica that is
  not the writer.

Because the data carries the fence, a raw `bd dolt push` is safe on a cut-over hive: a superseded
writer's push is refused by the data, not by a bh-side reservation. The consequences for the
verbs:

- **`bh bd dolt push|sync` are lifted.** On a cut-over hive they pass for the writer frame only
  (`src/beadhive/guard.py`, `bd_write_refusal`). Legacy hives keep the refusal below.
- **Every bd write is the writer frame's** (`bh-phghi`): `create` (parentless included),
  `create --json`, the MCP `bd_create` tool, `update`, `close`, `comments add`, `ready --claim`
  and `duplicates --auto-merge` alike. The lease model's parentless-create intake tier does not
  apply to a cut-over hive.
- **The write gate is clock-free.** On a cut-over hive "may this frame write?" is answered by the
  local `bh_writer` row and nothing else: no clock, no HQ read. An established writer keeps
  writing while HQ is down. Lease expiry is advisory everywhere (a failover hint, never a write
  gate), and cut-over hives do not renew the lease at all. Legacy hives still renew it best-effort
  as a liveness hint, and a failed renewal is logged, never refused.
- **Managed push diverts a superseded writer.** See [Orphans](#orphans-after-a-partitioned-writer-rejoins).
- **The refusal says who the writer is and how to recover it** (`bh-uhfec`). After the local
  decision refuses, the refusal reads the HQ authority once to name the writer's incarnation
  state (`active`, `retired` or `unknown`, with the exact record state such as `quarantined`),
  when it was last seen, and the verb that recovers a hive held in that state: a retired or
  quarantined writer is taken by a plain `bh host lease adopt <hive>` on this host; a live one
  means running the write there, or having it release; an unrecorded one is retired or
  quarantined first. That read never changes the decision, and an unreadable HQ reads as
  `unknown`. A legacy (lease-gated) hive's refusal names its holder the same way.

#### Break-glass paths

These forms can rewrite, discard or auto-merge fenced data, so `bh bd` refuses them on a cut-over
hive (`guard.break_glass_form`):

- `bd dolt push --force` (or `-f`);
- `bd dolt remote reset-data`;
- `bd backup restore --force` (or `-f`);
- any `--strategy` flag (for example `bd federation sync --strategy`);
- `bd vc merge` (a plain merge);
- `bd conflicts resolve` on any `bh_*` table, or with no table named.

The refusal names the form and points at `bh doctor`. A raw, OS-level `bd` bypasses `bh bd`,
and nothing in bh can stop it, so the fence also detects after the fact. `fence_audit`
(`src/beadhive/fence_audit.py`; `bh doctor` and `bh hive fence status` print it) reads the
hive's **remote** `main` and HQ placement and reports:

- `stale_marks`: a write stamped by a retired epoch got past the foreign key (a forced commit
  or merge);
- `epoch_regressed`: `bh_writer` is below an epoch its own history reached (a `--strategy` merge
  took a stale side);
- `placement_ahead`: HQ names a higher epoch than the data (an incomplete adopt, or a force push
  wiped the bump);
- `late_writes`: a **history check** of the commits since the live epoch's adopt that carry a
  lower epoch than the live one. It catches a forwarder that merged the bump into a stale
  `main` and re-stamped its marks, which leaves the other three clean. Commits that entered
  through a deliberate `bh: merge frame/...` orphan merge are sanctioned.

The audit is a pure read. A non-writer that writes **at** the live epoch is undetectable from the
data, which is why the forwarder grants are table-scoped
([FORWARD-WRITE-PATH](FORWARD-WRITE-PATH.md)).

#### Orphans after a partitioned writer rejoins

On a cut-over hive every managed push commits the working set first. If the remote head's
`bh_writer.epoch` is above the epoch this frame's committed `main` holds, the frame has been
superseded and does not push `main`. It pushes its unpublished commits to
`frame/<id>/orphan-<epoch>-<n>`, checks that the branch landed, and then resets local `main` to
the remote head. The push reports `superseded` and exits non-zero, and nothing is lost.
Legacy hives never take this path.

The **writer** lists and merges orphans (`bh hive fence orphans <hive>`,
`bh hive fence orphan-merge <hive> --branch <branch>`). `orphan-merge` refuses unless this host
is the writer, the remote writer is not ahead, and the merge raises no conflict; it never
resolves a conflict and never runs a plain `vc merge`. Operator procedure, refusals and the
conflict fallback are in the cutover runbook, [section 4a](design/hive-writer-cutover-runbook.md).
Merging a pending orphan is an operator duty: `bh doctor` lists them.

#### Syncing cut-over hives

`bh hive sync remotes --push` and the work/report flows publish through the managed push, which
commits first and reserves the maintained `refs/bh/epoch` during coexistence. Through `bh bd`,
`--strategy` is refused on a cut-over hive. A hive that is not cut over takes the legacy path
below.

### Hives not cut over: `refs/bh/epoch`

On a legacy hive `refs/bh/epoch` lives on the hive's own remote beside `refs/dolt/data`. Current
bd owns the data push and disables its Git hooks, so the two updates are **not atomic**. Managed
reserve-before-bd plus exact postflight verification CASes a fresh fence reservation immediately
before bd and verifies it immediately afterward, as in
[design/multi-host-model-adr.md](design/multi-host-model-adr.md) Amendment 1 §2 and
`src/beadhive/host_fence.py`. A stale preflight guarantees no data was attempted; a takeover
inside the CAS→push window can land data before postflight detects it. Raw `bd dolt push`
bypasses bh entirely, so adopted legacy hives publish through `bh hive sync remotes --push`
(`bh bd dolt push|sync` stays refused there). During coexistence a cut-over hive keeps this ref
in lockstep with `bh_writer` on every adopt. Two facts measured while building it (bh-ytbb.7,
corrected by bh-tfapu), recorded here because both are easy to get wrong from the outside:

- **Where the transient data ref actually lives.** A hive's own working clone has **no** local
  `refs/dolt/data`. `bd dolt push` stages through a hidden bare repo at
  `<hive>/.beads/embeddeddolt/<db>/.dolt/git-remote-cache/<hash>/repo.git`, which carries its
  own `origin`. The local source is a short-lived
  `refs/dolt/blobstore/origin/dolt/data/<uuid>`, not a stable ref bh can name before or after
  the call. `transport_locator.transport_lookup()` discovers the repo for diagnostics and mechanism
  verification. Shipped bd passes `core.hooksPath=/dev/null` to that real Git push, so hooks
  there are explicitly legacy tooling and do not enforce.
- **Why receive-pack atomicity does not repair the managed path.** Supported forges may advertise
  `--atomic`, but bh no longer carries a primitive that uses it (the legacy `fenced_push` family
  was deleted in `bh-vwbxy`). Production bd does not expose its transient data
  ref or accept bh's fence ref in the same transaction. Therefore managed publication does not
  claim atomicity on any forge: it reserves by remote CAS immediately before bd and verifies the
  exact reservation afterward. A lost preflight means no data was attempted; a postflight loss
  means `DATA MAY HAVE LANDED` and requires reconciliation. Raw OS-level bd bypasses both checks.

## HQ-declared remotes (object stores)

State rides `refs/dolt/data` by default. A hive whose data must not live beside its code can
declare a different Dolt remote in HQ fleet configuration (`managed_repos[].dolt_remote`, for
example an S3 bucket path); onboarding then clones from it before any Git-origin probe, and
`bh hive remote` compares and reconciles each host's registration. Sync and doctor name such a
remote by family and report its ahead/behind as unknown rather than reading Git refs. See the
[ADR](design/hq-dolt-remote-descriptor-adr.md) and the
[operator runbook](design/hq-dolt-remotes-runbook.md).

## Pull-only contribution hives (external upstreams)

An external contribution target such as `contrib/briancripe/beads` reads its bead state from
somebody else's upstream and keeps its Git `origin` as our writable contribution fork. Bulk sync
must never publish either one. `src/beadhive/sync_policy.py` derives the boundary from
authoritative configuration (bh-0azjq), so it does not depend on a Git `upstream` pushurl of
`disabled://read-only` happening to protect Dolt. A hive is **pull-only** when any of these
hold:

- the registry entry declares `contribution: pull`;
- the registry entry is `kind: external` with no `contribution` override;
- the hive's `.beads/config.yaml` sets `no-push: true`.

The approved configuration for the reference hive:

```yaml
# fleet registry (managed_repos entry)
{provider: contrib, org: briancripe, repo: beads, prefix: bd, kind: external,
 contribution: pull, upstream: gastownhall/beads, furnish: none}
```

```yaml
# <hive>/.beads/config.yaml
no-push: true
dolt:
    auto-push: false
sync.remote: "git+https://github.com/gastownhall/beads.git"
routing:
    mode: auto
    contributor: <path of the local Beadhive planning hive>
```

The Git remotes stay `origin` = the fork and `upstream` = the canonical repository with a
disabled pushurl. The Dolt store needs a remote that reaches the upstream bead source, for
example `upstream` = `git+https://github.com/gastownhall/beads.git` (Git-backed,
`refs/dolt/data`).

What `bh hive sync` does for a pull-only hive, on every path (default, `--all`, a named hive,
`--push`, `--remote`, `--force`, the deprecated `sync-remote` alias):

- **Never pushes.** Neither `bd dolt push` nor `git push` runs. The refusal is a correctness rule,
  not an option: no flag re-enables it. Unpushed contribution branches are reported as
  `withheld` and leave only through the explicit, gated contribution flow.
- **Pulls the declared upstream.** The pull leg picks the Dolt remote whose URL matches the
  registry `upstream` or the Git `upstream` remote, falling back to a Dolt remote named
  `upstream`. That remote is distinct from Git `origin`. An explicit `--remote` still wins, since
  a pull is a read. If an upstream is declared but no Dolt remote reaches it, the pull is refused
  instead of quietly reading the fork. That refusal is a real fault, so the hive is offending.
- **Reports a policy skip as a skip.** Human output marks the hive `[pull-only]` and prints
  `push skipped — pull-only (…)`. Dry-run prints `would skip push`. A policy skip is never
  printed as `pushed` and does not affect the exit status, and a dirty contribution checkout is
  not a fleet failure either. Only a genuine pull failure or routing refusal exits non-zero.
  Programmatic callers get `SyncPlan.policy_skipped` / `pulled` / `pull_sources` and
  `sync_remote.plan_payload()`, whose per-hive `outcome` is one of `offending`,
  `policy-skipped`, `pushed`, `pulled` or `unchanged`.
- **Diagnoses `sync.remote`.** When `sync.remote` disagrees with the resolved upstream source
  (typically because `bd init` derived it from the fork `origin`), sync prints the mismatch and
  a repair command. It never changes the setting itself.
- **Skips federation sync.** `bh hive sync peers` is bidirectional, so a pull-only hive is
  reported and skipped there (not offending).

Safe repairs, none of which publish anything or create an upstream commit:

```sh
cd <hive>
bd dolt remote list                      # what the Dolt store actually reads/writes
bd dolt remote add upstream git+https://github.com/gastownhall/beads.git
bd config set sync.remote git+https://github.com/gastownhall/beads.git
bd config set no-push true
git remote set-url --push upstream disabled://read-only
bh hive sync remotes <hive> --pull --dry-run   # confirm: "would pull from upstream"
```

Local planning beads belong in a separate writable store (the local Beadhive hive, via
`routing.contributor`). Because the pull-only hive never pushes, nothing written locally can
reach the upstream store. Configuration changes are local edits: they create no upstream
metadata commits and keep the registered prefix and upstream identity.

This is different from missing-local-clone handling (bh-b8hmc, bh-7bs8y). A **remote-only** hive
has no checkout on this host, so `--all` reports it and moves on, and `bh sync` hydrates its
cache. A **pull-only** hive has a checkout and is pulled; only its push legs are withheld.

A pull-only hive can also have an [HQ-declared remote](#hq-declared-remotes-object-stores). The
push stays withheld, and the withheld Dolt state is named by that remote's label. The pull uses
the resolved upstream route when one exists and otherwise the HQ remote. Either way it runs with
the HQ remote's credentials, and missing credentials refuse the pull.

## Open questions

- Does the developer pull the **hive remote** directly, or a dispatcher-curated ref? Direct is
  simpler and serverless; curated lets the dispatcher gate what's visible.
- Where does the **hub** fit for a dispatcher — is dispatch driven from the hub cache
  (cross-hive) then pushed per-hive, or always per-hive?
- One embedded Dolt per developer host shared across that host's worktrees, vs one per
  worktree — trade isolation against pull cost.

See also: [WORK](WORK.md) (lifecycle verbs), [HUB](HUB.md) (cross-hive cache),
[DOLT](DOLT.md) (optional server), [OVERVIEW](OVERVIEW.md) (the no-server model),
[BEAD-BACKENDS](BEAD-BACKENDS.md) (bd vs br vs bw storage models) and
[design/bead-backend-abstraction.md](design/bead-backend-abstraction.md) (pluggable engines).
