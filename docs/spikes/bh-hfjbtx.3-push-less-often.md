# Spike `bh-hfjbtx.3` — push less often: bd auto-push, a bh pusher, S3 concurrent-push safety

**Bead:** `bh-hfjbtx.3` · **Seat:** `dev/pushless` · **Type:** research-only (no product code)
**Feeds decision on:** the `bh-hfjbtx` replan ("take the per-push `dolt fsck` off the
lifecycle's critical path"), after the operator ruled out the SQL push route.

## Question

The operator has ruled out the SQL push route (`CALL DOLT_PUSH`), so every bead-state push on
the factory keeps bd's CLI route and its whole-store pre-push `dolt fsck` (469-475 s on a
4.7 GB copy, `bh-1as1m7` and `bh-l1e6kr`). The remaining lever is to **push less often**.
This spike answers five things:

1. What does bd's own auto-push (`dolt.auto-push`) block, for how long, and how visible are its
   failures, measured on a store copy with the timeouts raised?
2. What would a single bh coalescing pusher look like (one per store per host, under a lock, at
   most every N minutes, explicit flush), and what must `hive.sync`'s required durable verbs
   (`submit`, `finish`) mean once the push is deferred?
3. How do the two compare on time per verb, pushes per hour, staleness for other hosts, and
   failure surfacing and retry?
4. Is a concurrent `dolt push` from two processes safe on the factory's S3 (Garage) remote, and
   is anything serializing the factory's pushes today?
5. Record that the SQL route is out.

Not asked: shrinking the store (`bd compact`, `bd flatten`, `dolt gc` are forbidden here),
skipping the fsck, and bd 1.4.0 adoption.

## Method

All work was done on the factory on 2026-12-14 with bd 1.3.4 (`7ef2fd05e`, the installed
binary), dolt 2.7.7 and bh at the container tip `015949f6`.

1. **Source reading, bd.** `cmd/bd/dolt_autopush.go`, `cmd/bd/main.go` (the
   `PersistentPostRunE` maintenance net) and `internal/storage/dolt/store.go` in the planner's
   read-only clones of bd v1.3.4 and v1.4.0. Citations are `140:` plus a path; the 1.3.4 file
   is noted where it differs.
2. **Source reading, Dolt and Garage.** The dolt v2.7.7 source tarball and the Garage
   `main-v2` branch (`src/garage/Cargo.toml` version 2.6.0) and tag `v3.0.0-beta1`, downloaded
   from GitHub into `/home/bees/scratch-builds/bh-hfjbtx-3/` and read only. Citations are
   `dolt:` and `garage:` plus a path.
3. **Source reading, bh.** Every push caller and lock in this worktree (line numbers are at
   `015949f6`).
4. **Store copy.** `cp -a` of the live `bh` database's `.dolt/{config.json,repo_state.json,noms}`
   (read only, 3.1 GB, 4 s) to `/home/bees/scratch-builds/bh-hfjbtx-3/run/` on the root
   filesystem (31 GB free before, 25 GB at the peak). Not `/data`, not `/tmp`. In the copy,
   `origin` was replaced by a scratch `file://` remote, seeded once with a plain
   `dolt push origin main` (254 s, no fsck). No real remote was configured in the copy.
5. **Isolation.** Every bd and dolt command against the copy ran inside `unshare -rn` (a
   private user and network namespace with only its own loopback), with a `dolt sql-server` on
   the copy at `127.0.0.1:3308` (the factory's layout and port) and `HOME`,
   `XDG_CONFIG_HOME`, `DOLT_ROOT_PATH`, `BEADS_SHARED_SERVER_DIR` and `BEADS_DIR` pointed at
   the scratch tree. The workspace `.beads/config.yaml` and `metadata.json` were copied from the
   hive (`dolt.shared-server: true`, server mode, database `bh`). The harness refuses any path
   outside `/home/bees/scratch-builds/` and refuses to run outside a private namespace.
   Scripts and raw output: [artifacts/bh-hfjbtx.3/scripts.md](artifacts/bh-hfjbtx.3/scripts.md).
6. **Auto-push legs.** bd's auto-push was switched on per command with bd's own environment
   binding (`BD_DOLT_AUTO_PUSH=true`; viper prefix `BD`, `140:internal/config/config.go:280-284`),
   so no config file was edited. Each leg is one `bd create` (a write, as a lifecycle verb
   makes), timed with bash `EPOCHREALTIME`. Legs: no auto-push; defaults; an immediate second
   write; `--json`; timeouts raised to 20 min; two writes at once; and a caller that kills bd
   after 20 s with Python `subprocess.run(timeout=...)`, which is how bh bounds bd calls.
7. **Host load.** The 1-minute load average was 11 to 21 during the legs (32 cores). fsck is
   single-threaded, so treat the long timings as measured under load.

**Store safety.** The live store was only read (`cp -a`, `cat repo_state.json`). No dolt or bd
command ran against it, against the live server or against the Garage remote. Nothing was pushed
anywhere but the scratch `file://` remote. No `bd compact`, `bd flatten`, `dolt gc` or
`bd migrate` ran on anything. bd 1.4.0 was not downloaded (not needed: the auto-push code is
read from source, and the installed 1.3.4 was measured). One orphaned `dolt fsck` (the kill leg) was
killed by PID. The copy, the scratch remote and the downloads were deleted afterwards.

## Evidence

### E1. The SQL route is ruled out

The operator ruled out the SQL push route (`CALL DOLT_PUSH`, with or without bd 1.4.0's
`BEADS_DOLT_SERVER_PORT` switch) for bh-hfjbtx on 2026-12-14. The recommendation of the merged
spike [`bh-l1e6kr`](bh-l1e6kr-push-fsck-options.md) (its options a3, a4 and d, "main fix: a
`work.state_push_route: bd | sql` key") and item 2 of
[`bh-1as1m7`](bh-1as1m7-push-fsck-cost.md)'s recommendation ("move the remote route to SQL")
are **superseded**. Their measurements stand. Every push below is therefore a CLI push with a
whole-store fsck, and the only way to spend less on fsck is to push fewer times.

### E2. How bd's auto-push works (source)

| Behaviour | Where |
|---|---|
| Opt-in only: `dolt.auto-push` (or `BD_DOLT_AUTO_PUSH`). Upstream made it opt-in because "concurrent dolt pushes race on the remote manifest and can leave it referencing chunks that were never uploaded" | `140:cmd/bd/dolt_autopush.go:73-85` |
| Runs in the `PersistentPostRunE` of **the same bd command**, after its auto-commit, backup and export, and only for commands that are not classified read-only. It is not a timer and not a background process: the command that wrote waits for it | `140:cmd/bd/main.go:2638-2643`, `isReadOnlyCommand` `:228` |
| Debounce `dolt.auto-push-interval` (default 5 min) against `last_push` in `.beads/push-state.json`, a **per-`.beads`-directory** file, not per store | `140:…/dolt_autopush.go:30-36, 152-165` |
| Change detection: skips when HEAD equals `last_commit` | `:167-176` |
| Bound `dolt.auto-push-timeout` (default 30 s) on the whole push, fsck included. An expired bound is classified as the caller's deadline, and `BEADS_FSCK_TIMEOUT` cannot extend it | `:178-186`; `140:internal/storage/dolt/store.go` `classifyFSCKFailure` branch (c) |
| The push is `DoltStore.Push` → `pushToRemote`, the same route decision as `bd dolt push`, so on the factory it is the CLI route with `prePushFSCK` | `140:…/store.go:5469-5471`; `bh-l1e6kr` E2-E4 |
| On failure: a one-line `Warning:` on stderr **only when neither `--quiet` nor `--json` is set**; the command still exits 0; `last_push` is stamped (so the next try waits a full interval) but `last_commit` is not | `:189-216` |
| `last_push` is written only **after** the push returns | `:219-223` |

So the push is paid by the writing command itself when the interval has passed, and by
some later write when it has not: for a debounced write it is, in effect, "the next bd
command" that pays, as the brief puts it, but only a non-read-only one.

The 1.3.4 file is the same apart from two additions in 1.4.0: `pushedCommitForState` (re-reads
HEAD after a successful push) and the remote-dangling-reference guidance on failure. Neither
changes what blocks or for how long.

### E3. bd auto-push measured on the copy

Raw output: [scripts.md, "Raw output"](artifacts/bh-hfjbtx.3/scripts.md#raw-output).

| Leg | Settings | `bd create` wall | Exit | What happened |
|---|---|--:|--:|---|
| no auto-push | `BD_DOLT_AUTO_PUSH=false` | **1.1 s** | 0 | baseline write |
| defaults | auto-push on, 30 s bound, fsck bound 30 s | **30.7 s** | 0 | fsck cannot finish in 30 s; `Warning: dolt auto-push timed out after 30s`; `last_push` stamped, `last_commit` empty |
| immediately again | same | 0.5 s | 0 | throttled by the failed attempt's `last_push`; nothing pushed |
| `--json` | interval 1 s, defaults otherwise | **30.6 s** | 0 | same 30 s failure, and **no warning at all** on stderr |
| raised | interval 1 s, auto-push bound 20 min, `BEADS_FSCK_TIMEOUT=20m` | **483.7 s** (load 10.7; an earlier run at load 17: about 539 s, from its `push-state.json` stamps) | 0 | push succeeded; copy and scratch remote at the same commit; `last_commit` recorded |
| two writes at once | interval elapsed, bound 60 s | both returned at +32 s | 0, 0 | **two `dolt fsck` processes on the same store at +12 s**; neither saw the other's `last_push` |
| caller kills bd at 20 s (Python `subprocess.run(timeout=20)`, as bh does) | bound 20 min | caller back at 20 s | killed | the bead **was** written; bd's `dolt fsck` child was left **orphaned** (`ppid=1`), still scanning the store 23 s later; killed by PID |

Findings from the legs and the source:

- **With bd's defaults the auto-push never succeeds on this store.** The whole-store fsck takes
  469-475 s (prior spikes) and the bound is 30 s. Every attempt costs the writing command 30 s,
  prints at most a warning, exits 0, and throttles the next attempt for 5 min.
- **With the bounds raised it works, and the writing command pays the whole push.** The
  measured 483.7 s is fsck plus a small transfer, in line with the production push wall time
  (median 391 s, max 620 s, `bh-1as1m7` E2). That is one bd write in some verb, chosen by
  timing, taking 7-9 min.
- **Under bh, it is cut off.** bh bounds ordinary bd calls at 120 s (`bd.run` default
  `timeout=120.0`, `src/beadhive/bd.py:65`) with `subprocess.run(timeout=...)`
  (`src/beadhive/run.py:425-432`), which kills bd but not its children. So a bh verb whose bd
  write triggers an auto-push gets a timeout (exit 124) at 120 s for a write that has in fact
  committed, and the orphaned fsck keeps burning a core for its remaining minutes with no push
  at the end of it. The kill leg reproduces this at 20 s.
- **It does not coalesce across processes.** `push-state.json` is per `.beads` directory (every
  bh worktree has its own `.beads`, so bd run there keeps its own debounce) and `last_push`
  is only written after the push. Every non-read-only bd command that starts while a push is
  running sees an old `last_push` and starts its own push. The two-writes leg shows two
  concurrent fscks on one store.
- **It bypasses bh's push path.** The push runs inside bd, so it skips `Engine.push_state`: no
  `bh_writer` / epoch-fence preflight, no `host_fence` reservation and postflight, no
  open-policy diversion to a frame ref, no `state-push.log` line (`src/beadhive/engine.py:978-1110`).
  bh has already been hurt by this once: `bh-s9cdk` found two hosts publishing unrelated
  lineages to one remote because "a raw bd push bypasses bh's managed epoch-fence reservation"
  (`src/beadhive/dolt_health.py:633-636`). `dolt.auto-push` lives in the tracked
  `.beads/config.yaml`, so turning it on there turns it on for every host, writer or not.
- **Staleness is unbounded.** There is no timer. A write within the interval of the previous
  push is published only when some later non-read-only bd command runs after the interval. The
  last writes of a burst can stay local indefinitely if the hive goes quiet.

### E4. What bh already has toward a single coalescing pusher

Three pieces exist; none of them is "the one pusher" yet.

| Piece | What it does | Gap |
|---|---|---|
| `work.state_push: background` (`src/beadhive/state_push.py`, set for this hive in the fleet config) | `assign`/`submit` commit inline (~1 s), then a detached child pushes; two per-store `flock`s (`pending`, `running`) coalesce a burst to at most two pushes (`run_coalesced`, `:132-156`) | covers two verbs only; the lock key is a hash of the **hive clone path** (`store_key`, `:68-71`), not of the Dolt store; failures reach only `~/.beadhive/logs/state-push.log` (7 silent fsck timeouts in 14 days, `bh-1as1m7` E2) |
| `hive.sync` loop in the host daemon (`src/beadhive/hive_sync_loop.py`) | timer push while anything is pending (`auto_push.interval`, default 5 min), early push after `max_pending` commits, explicit flush requests (`hive_sync_state.request_flush` / `await_flush`), exponential retry backoff, typed outcomes in `$BH_HOME/state/hive-sync.json`, `bh doctor` lines | **off** on the factory (`hive.sync` is not set; the host daemon runs but starts no loop); its push (`:473`) takes **none** of the `state_push` locks |
| `hive.sync.durable_verbs` (`docs/CONFIGURATION.md:165`, `src/beadhive/modules/config/contracts.py:2591-2593, 2669-2672`) | forces `submit` and `finish` to push synchronously "whatever `hive.sync` says"; the contract refuses a list without them | see E5 |

### E5. What "durable" means today, and what condition 18 actually requires

- **Condition 18 is an ordering rule, not a latency rule.** The ADR's M14 resolution: a verb
  that writes work-asserting state "first pushes its backup, and writes state only once the push
  has landed … Because the order is at *write* time, every publisher is covered: the managed
  push, bd auto-push, and the primary publishing a forwarder's write. Work can land without
  state (orphan work, surfaced and resumable), but never the reverse"
  (`docs/design/hive-writer-partitioning-adr.md:665-670`). A state push that happens later than
  the verb still publishes state after the work it describes. Deferring the push does not break
  condition 18; publishing state before the work backup would.
- **The synchronous push is already best effort.** `_push_state` turns a failed push into a
  warning (`src/beadhive/work.py:210-245`); `_durable_push` for `finish` says "a failure warns
  and never unwinds the completed land" (`src/beadhive/work_merge.py:539-544`). After either
  verb returns, the remote may or may not have the state.
- **On the factory `submit` is already deferred.** With `work.state_push: background`,
  `submit` returns after the local commit and the child pushes later (`work.py:223-236`), so the
  required-durable `submit` is in practice "committed locally, push started".
- **`finish`'s push does not pass the hive entry** (`api._push_state(cfg, main, "", message)`,
  `work_merge.py:544`), so the per-hive background setting cannot reach it: `finish` pays the
  full 7-10 min inline (bh-hfjbtx).
- **The two durability levels that exist.** *Committed*: the verb's Dolt commit is in the
  frame's local store; it survives a process or host restart, but not the loss of the frame's
  disk. *Published*: the commit is on the hive remote and other hosts can pull it. Today's text
  says the required verbs are *published* when they return. The code delivers *committed* plus
  a best-effort publish.

### E6. Is a concurrent `dolt push` to the factory's S3 remote safe?

**The remote.** The copy's `repo_state.json` names `origin` as
`s3://beadhive-hives/…?endpoint=http://garage-pve03…` (URL cut). In dolt 2.7.7 the `s3://`
scheme is the generic S3 factory (`dolt:go/libraries/doltcore/dbfactory/factory.go:33-36, 89`),
distinct from `aws://`, which pairs a bucket with a DynamoDB manifest table.

**How dolt makes an S3 push safe** (`dolt:go/libraries/doltcore/dbfactory/s3.go:38-50`):
"`s3://` stores the manifest as an ordinary object and relies on conditional PutObject for the
atomic check-and-set" and needs "object stores … that support conditional writes (If-Match /
If-None-Match on PutObject)". The manifest update reads the manifest, compares its lock with the
pusher's last-seen lock, and writes the new manifest with `If-Match: <etag>`
(`dolt:go/store/nbs/bs_manifest.go:97-141`, the put at `:121`;
`dolt:go/store/blobstore/s3.go:150-185`, headers at `:160, :162`). A 412 or 409 makes the loser
re-read and rebase (`dolt:go/store/nbs/store.go:1667-1700, 1712-1825`). The table files are
immutable and named by content hash. Every push opens a fresh store and S3 client
(`s3.go:126-154`); the in-process singleton cache exists only for `file://` databases
(`dolt:go/libraries/doltcore/dbfactory/file.go:97, 169-194`), so two pushes in one
`dolt sql-server` do not share a manifest lock either.

**What Garage does with those headers.** Garage's known-issues page: "No conditional writes /
locking / WORM support (`if-none-match`, …). This is structurally impossible to implement in
Garage due to the lack of a consensus algorithm … many practical use-cases for `if-none-match`
cannot be supported (e.g. using it to implement mutual exclusion between concurrent writers)"
(`garage:doc/book/reference-manual/known-issues.md:45-61`; issue #1052). The source agrees:
`If-Match` / `If-None-Match` are parsed only for GET/HEAD and the copy source
(`garage:src/api/s3/get.rs:843-950`, `copy.rs:55-65`); the PutObject handler never reads them
(`garage:src/api/s3/put.rs:58-` `handle_put`). Same in `v3.0.0-beta1`. A conditional PUT to
Garage is an unconditional PUT, and concurrent PUTs to one key resolve last-writer-wins.

**So the race exists on this remote.** Dolt's CAS degrades to read-compare-write with a window
between the manifest GET and PUT. Two pushes whose manifest updates fall inside one window
both pass the lock check and both write; the earlier write is silently replaced. The
consequences below are read from the code, not reproduced: racing the real remote is
forbidden, and a `file://` remote has a working lock, so a scratch race would show nothing.

- **Two pushers (the likely case on the factory, both pushing `main` from the same local
  store):** the overwritten push reported success, but its root and its new table file are
  gone from the manifest. If the older commit's manifest lands last, the remote `main` goes
  backwards while bd and bh both report success. The next push from the factory repairs it
  (it re-uploads what the manifest lacks). Nothing detects it in between; another host that
  pulls in that gap gets the older state.
- **Three or more pushers, or a pusher that relied on a dropped table:** a push that skipped
  chunks because they were in another push's table file, and whose manifest then rebases onto a
  manifest without that file, publishes a root that references chunks no manifest lists. Dolt
  retries the root update after an optimistic-lock failure
  (`dolt:go/store/datas/database_common.go:767-810`), so this push completes rather than
  failing. That is the dangling-reference corruption bd's comment describes for git+ssh. It
  surfaces later, on another host's fetch or clone, or as Dolt's "Found dangling references"
  push refusal
  (`140:CHANGELOG.md:4421-4434`). bd's pre-push fsck checks only the **local** store, so it
  stops a corrupted clone from pushing again but does not prevent the race.
- **The window is small.** It is one manifest GET and PUT on the LAN. Pushes that start together
  tend to finish together, though: the two-writes leg returned in the same second.

**What serializes the factory's pushes today.**

| Pusher | Lock | Source |
|---|---|---|
| background `state_push` child (`assign`, `submit`) | per-store `pending`/`running` `flock`, key = hash of the hive clone path | `state_push.py:68-71, 132-156` |
| `finish` (`_durable_push`) and non-writer merge publish | none, unless the hive's global `work.state_push` routes them to the child | `work_merge.py:539-555` |
| `bh work close`, `bh report`, `bh sync` / remote sync and host retire, `bh hq push` / `hq init`, onboard, public publish, fence publish | none | `work_close.py:30-34`, `report.py:107`, `sync_remote.py:450`, `hq.py:928, 970, 1397`, `onboard.py:1570`, `public_publish.py:230, 381`, `hive_fence_cli.py:204` |
| `hive.sync` daemon loop (off today) | none | `hive_sync_loop.py:473` |
| bd auto-push (off today) | none; bypasses bh entirely | E3 |
| epoch fence (`host_fence.reserve_managed_push` / `verify_managed_push`) | **not a lock**: where the hive has a host lease, a git-ref CAS ticket taken before the push and checked after. Read from code: two same-host pushes each take a ticket in turn and then both push; the earlier one's postflight then fails with "DATA MAY HAVE LANDED". It detects the overlap after the fact; it does not prevent it | `engine.py:1036-1056`, `host_fence.py:119-192` |
| other hosts | the writer fence: only the lease holder pushes `main` (`reserve_managed_push` refuses others) | `host_fence.py:139-156` |

The only serialization is the background child's flock. Any inline pusher can overlap it or
another inline pusher on the same store. `bh-hfjbtx` saw exactly that: `finish`'s inline fsck
running next to a background `submit` push. The `state-push.log` has 733 lines and no fence,
manifest or dangling error, but it records only the serialized background pushes.

### E7. Push volume today and what each option would do

From `bh-1as1m7` E2 (background pushes only; inline pushes are not logged, so a lower bound):
588 pushes in 13 days, about 3 per active hour (max 8), push wall p50 391 s, max 620 s, about
490 s of one core each, 7 failures (fsck timeouts), 126 coalesced.

## Comparison: bd auto-push versus a bh coalescing pusher

"Pusher" below is the design in the Recommendation (one pusher per store per host, interval N,
explicit flush). fsck cost per push is the same for both: about 470 s and one core.

| Dimension | Today | bd auto-push (raised timeouts) | bh coalescing pusher |
|---|---|---|---|
| Time removed from `finish` | — (pays 7-10 min inline) | none: bh's own push still runs; auto-push adds more | **7-10 min** (verb ends after the local commit, ~1 s) |
| Time removed from `close`, `bh sync`, `report` | — (each pays a push) | none | the full push each; `bh sync --push` and release keep an explicit flush |
| Time added to a random bd write | 0 | **480-540 s** to the first non-read-only bd write after the interval; under bh, cut at 120 s with an orphaned fsck and no push (E3) | 0 |
| `assign` / `submit` | ~1 s (already background) | unchanged plus the random-write cost | ~1 s, no child process |
| Pushes per hour (busy) | ~3 logged, max 8, plus unlogged inline pushes | up to one per write after each interval **per `.beads` directory**, and concurrent ones while a push is running (E3); not bounded per store | at most 60/N plus explicit flushes: N = 15 min gives ≤ 4/h, N = 30 min ≤ 2/h; 0 when nothing is pending |
| fsck CPU per busy hour | ~3 × 490 s ≈ 25 min of a core, more with inline pushes | unbounded (overlapping pushes) | ≤ 60/N × 490 s: ≤ 33 min (N = 15), ≤ 16 min (N = 30) |
| Staleness for another host (the Mac pulls at claim, resume and `bh sync`) | submit/assign: one or two pushes behind, ~7-20 min; finish: none after it returns | unbounded: needs a later write after the interval | ≤ N + one push (~8 min): ~23 min at N = 15, ~38 min at N = 30; immediate on flush |
| Concurrency on the S3 remote | unserialized inline pushes overlap the background child (E6) | adds more unserialized pushers | **one pusher per store per host**, by construction, if every bh pusher goes through it |
| Bypasses bh fences | no | **yes** (E3) | no (same `Engine.push_state`) |
| Failure surfacing | inline: a warning on the verb; background: a log line only | a stderr warning, suppressed under `--json`/`--quiet`; exit 0; no record outside `push-state.json` | typed outcome in `hive-sync.json`, `bh doctor`, plus a sticky "unpublished since" marker (to build) |
| Retry | next push carries it; nothing retries a failed last push | after one interval, only if another write happens | backoff `30s..10m` (`hive.sync.auto_push.retry_backoff`); keeps retrying while pending |
| Frame loss before push | loses the unpublished commits | same | same, bounded by N + push time; condition 18 still holds (E5) |

## Verdict — **GO** for a bh coalescing pusher; **NO-GO** for bd auto-push

- **bd auto-push: NO-GO.** With bd's defaults it never succeeds on this store (30 s bound
  against a 470 s fsck). With the bounds raised it moves the 7-9 min push into whichever bd
  write runs next, which bh then kills at 120 s, leaving an orphaned fsck and no push. It
  coalesces only per `.beads` directory, starts concurrent pushes, bypasses bh's fences, hides
  failures under `--json`, and has no timer.
- **bh coalescing pusher: GO.** Most of it exists (the `hive.sync` loop, the `state_push`
  flocks, the flush request and await). Making it the single pusher removes the inline push
  from `finish`, `close`, `report` and `bh sync`, caps pushes at 60/N per hour, and is the
  only option that also serializes pushes, which E6 shows the S3 remote needs.
- **S3 concurrent pushes are not safe on Garage**, and nothing on the factory prevents them
  today. Garage ignores the conditional PUT that dolt's `s3://` manifest relies on, so two
  overlapping pushes can silently lose one push's update (remote `main` goes backwards) and
  three can leave dangling references. The window is small, and it opens every time an inline
  push overlaps another push of the same store. The factory's only lock covers the background
  child.
- **SQL route: ruled out by the operator**; the merged SQL recommendation is superseded (E1).

## Recommendation

For `/bh:replan` under `bh-hfjbtx`, in this order:

1. **Serialize every push of a store on a host first (correctness, independent of cadence).**
   One `flock` per Dolt store, keyed by the store identity (shared-server data dir plus database
   name), not by the hive clone path. Take it inside `Engine.push_state` so every caller in E6's
   table, the `hive.sync` loop and the `state_push` child all hold it around the bd push. Keep
   `run_coalesced`'s `pending` slot so a queued caller whose commits a running push will carry
   can stand down. This alone closes the same-host manifest race; the writer fence already
   keeps other hosts off `main`.
2. **Make the `hive.sync` loop the single pusher.** Per store per host, inside the host daemon;
   interval N configurable (start at 15 min; `auto_push.interval` already exists, default 5 min),
   `max_pending` for bursts, backoff as today. Lifecycle verbs commit locally and return; they
   do not push and do not spawn a child. Explicit flush: `request_flush` + `await_flush` (as
   `bh work close --await-sync` does today) from release / push-main, `bh hive sync --push`, a
   new operator verb (e.g. `bh hive flush <hive> [--wait]`), host retire and handover. Behind an
   opt-in key, default off, per the configurable-defaults rule.
3. **Surface unpublished state.** A sticky "state unpublished since `<time>` (`<last error>`)"
   in `bh doctor`, `bh hive ready` and as a one-line banner on the next verb once it is older
   than a threshold. Log every push, inline ones too, to one place, so push counts stop being a
   lower bound.
4. **Amend the durability contract (`docs/CONFIGURATION.md:165`, `docs/BEADS-SYNC.md:150`,
   `contracts.py:2591-2593`).** Proposed text: a durable verb returns once its state is
   *committed* locally, its work backup is pushed (condition 18's ordering, unchanged), and a
   flush is *requested*; it is *published* when the pusher's next push lands, and
   `--await-sync` waits for that. Keep `submit` and `finish` as the verbs that request an
   immediate flush, rather than the verbs that push inline. Note the residual risk honestly:
   losing the frame's disk before the flush loses those commits (claims rewind, work is
   resumable from its backup, as the ADR already allows). This needs the ADR owner's sign-off,
   because condition 18's text is quoted as the reason for the inline push.
5. **Do not enable `dolt.auto-push`** in any tracked `.beads/config.yaml` or environment for a
   bh hive; consider having bh pass `--sandbox` (which disables auto-push,
   `140:cmd/bd/main.go:1227`) or `BD_DOLT_AUTO_PUSH=false` on its own bd calls so a stray
   setting cannot reintroduce an unfenced pusher.
6. **Longer term, for the remote itself:** the race is a property of Garage, not of dolt. Any
   design that lets two hosts push one S3 database at once (for example the `open` write
   policy's frame refs, which were designed for Git remotes with separate data refs,
   `src/beadhive/write_policy_publish.py:1-13`) needs either an object store with conditional
   writes or a DynamoDB-compatible table and the `aws://` scheme. Not checked further here.
