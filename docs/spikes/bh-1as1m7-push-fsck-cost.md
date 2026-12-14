# Spike `bh-1as1m7` — which lifecycle steps push bead state, and what does each push and fsck cost?

**Bead:** `bh-1as1m7` · **Seat:** dev/where · **Type:** research-only (no product code)
**Feeds decision on:** whether to cut or skip the pre-push `dolt fsck` on the factory.

## Question

Which code paths run `bd dolt push` on the factory, are they synchronous or detached, how often do
they fire, and what does the pre-push `dolt fsck` cost (wall and CPU) on the ~4 GB `bh` store?
Extra planner question: does the factory take bd's CLI route (`dolt push` with `prePushFSCK`) or
the SQL route (`CALL DOLT_PUSH`, no fsck)? Not asked: whether skipping fsck is safe, or how to
shrink the store.

## Method

- Read `src/beadhive` for every `push_state` / `_push_state` caller, and `engine.py` /
  `state_push.py` for the push path.
- Read bd v1.3.4 (the installed `bd`) source under the planner's read-only research tree
  (`research-bd14/b134`, `b140`) for the route decision.
- Read `~/.beadhive/config.yaml` (names only) and the store's `repo_state.json`.
- Counted pushes from `~/.beadhive/logs/state-push.log` with
  `docs/spikes/artifacts/bh-1as1m7/push_log_stats.py`.
- **Timed `dolt fsck --quiet` on a copy.** `cp -a` of the live store
  (`/data/bees/beads/shared-server/dolt/bh`, read only, 12 s) to
  `/home/bees/scratch-builds/bh-1as1m7/bh` on the root filesystem (`/home/bees`, 26 GB free before
  the copy, 21 GB after). The copy was 4.7 GB (`.dolt/noms` 3.2 GB, `.dolt/git-remote-cache`
  1.6 GB). `/usr/bin/time` is not installed on this host, so a Python `subprocess.run` wrapper
  recorded wall time and `resource.getrusage(RUSAGE_CHILDREN)` user, sys and max RSS; `dolt
  2.7.7`. The copy was taken from a store that was being written to, but fsck passed
  (exit 0), so it was consistent. The copy was deleted afterwards. Nothing under the live store,
  the running `dolt sql-server` or any hive was touched, and nothing was pushed.
- **Host load caveat.** The sibling spike `bh-l1e6kr` also times fsck on its own copy at the
  same time; load average was 12.1 / 11.8 / 10.8 at start and 5.3 at the end on a 32-core host.
  fsck is single-threaded, so contention is mostly I/O and cache, but treat the figure as
  measured under load, not on a quiet host. The sibling's helper
  (`bh-l1e6kr/docs/spikes/artifacts/bh-l1e6kr/timed.sh`) and its `fsck1.log` were not used as a
  source for any number here.

## Evidence

### E1. Push path table

All paths end in `Engine.push_state` (`Engine.push_state`, `src/beadhive/engine.py:978`), which runs `bd dolt push`
through `_state_call`. fsck runs inside bd on every CLI-routed push (see E3).

| Caller | file:line | Sync or detached |
|---|---|---|
| `bh work submit` | `work_submission.py:399` -> `work.py:210` `_push_state` | Detached when `work.state_push: background` (mode check `work.py:223`, `state_push.start` at `state_push.py:112`, which calls `spawn` at `state_push.py:91`); else inline (`work.py:238`). |
| `bh work assign` (via workspace `publish`) | `work_lifecycle.py:149` -> `work.py:210` | Same as submit. The log has 247 assign rows (E2). |
| `bh work finish` / epic land (`_durable_push`) | `work_merge.py:544` -> `work.py:210` | Same switch; documented as synchronous regardless of `hive.sync`. |
| non-writer merge publish | `work_merge.py:555` -> `work.py:210` | Same switch. |
| `bh work close` | push call `work_close.py:33` (in `_push`, `work_close.py:30`), reached from `work_close.py:66` only when close is a durable verb or `--await-sync` is set with auto-push off | Sync inline push. Otherwise `--await-sync` waits for the hive.sync flush (timeout `DEFAULT_AWAIT_TIMEOUT_S=600`, `work_close.py:27`). |
| hive.sync auto-push loop | `hive_sync_loop.py:473` (`live_push`, wired at `hive_sync_loop.py:499`) | Not a verb: the sync loop's own `Engine.push_state`; uncoordinated with the background child's `flock`. Frequency not logged in `state-push.log`. |
| background child | `state_push.py:170` (`python -m beadhive.state_push`) | Detached; `flock` coalescing (`state_push.py:132-146`, `run_coalesced`): one pushing plus one queued per store. |
| `bh sync` / remote sync | `sync_remote.py:450` (`_push_dolt_state`), called at `sync_remote.py:821` | Sync, one push per hive in a loop. |
| `bh report` | `report.py:107` | Sync. |
| fence publish of merged orphan | `hive_fence_cli.py:204` | Sync. |
| `bh hq push` / `hq init` | `hq.py:928`, `hq.py:970`, `hq.py:1397` | Sync (HQ store, not `bh`). |
| `bh hive onboard` | `onboard.py:1570` | Sync, once per onboarding. |
| public publish | `public_publish.py:230`, `public_publish.py:381` | Sync. |
| fence cut-over publish | `fence_cutover.py:631`, `fence_cutover.py:906` | Not a `push_state` caller; different mechanism, not measured. |
| host retire | no direct call: `host_retire.py:425` runs `sync_remote.sync_remote`, so it pays the `sync_remote.py:450` push per hive | Sync. |

Host timers and daemons: `systemctl list-timers` shows only `beadhive-dolt-hive-watchdog`,
`beadhive-heartbeat`, `beadhive-session-renew` and `beadhive-heartbeat-conformance`. A grep of
`/etc/systemd/system/beadhive-*` found no `dolt push`. No timer or daemon pushes bead state. The
git pushes in `host_heartbeat_core.py:343` and `hq_fleet_config.py:325` are git, not `bd dolt
push`.

Concurrency: only the background child serialises (per-store `flock`, key is a hash of the hive
path, `state_push.py:68-71`). Sync callers (`bh sync`, `bh report`, `work close`, `hq`, inline
`sync` mode) take no such lock. Each is a separate `bd dolt push` that runs its own `dolt fsck`,
so two seats using sync paths can run fscks at the same time on the same store. This is read from
code; I did not observe it.

### E2. Push frequency (source: `state-push.log`, 721 lines, 12-01 to 12-14)

Log: `~/.beadhive/logs/state-push.log`, 2026-12-01 20:56Z to 2026-12-14 01:41Z.

| Metric | Value |
|---|---|
| Completed pushes | 588 |
| Coalesced (no push) | 126 |
| Failed | 7, all "pre-push integrity check timed out" at 616-624 s |
| Pushes per hour, whole window (~293 h) | about 2.0 |
| Pushes per active hour (195 hours with any entry) | mean 3.0, max 8 |
| Push wall time | min 298 s, median 391 s, mean 400 s, max 620 s |

Outcome and verb counts are separate tallies of the same 721 attempts: 588 pushed + 126
coalesced + 7 failed = 721, and by verb 474 submit + 247 assign = 721 (verb counted on every
attempt whatever its outcome). So 588 is not a verb total; the earlier "586 vs 469 + 246" mixed
the two. The counts came from a re-run of `push_log_stats.py` on a log that had grown by a few
lines since the first read.

Recent hours: 12-13T09 7 pushed/3 coalesced, 12-13T14 7/4, 12-14T00 8/0. At about 400 s per push
and 3 per active hour, one core is busy on fsck roughly a third of active time. This log only
covers background pushes; sync-mode pushes are not logged here, so this is a lower bound.

### E3. Route (CLI with fsck versus SQL without)

- The remote is `origin =
  s3://beadhive-hives/.../bh-l3zvc-20261020T2235Z?endpoint=http://garage-pve03...` (from
  `repo_state.json`; URL shortened). It is S3, not git-protocol and not a local file.
- bd `pushToRemote` (b134 `internal/storage/dolt/store.go:4274`) tries, in order: git-protocol
  CLI, credential CLI, cloud-auth CLI (`credentials.go:796-840`: server mode, CLI database
  present, remote URL scheme has env prefixes such as `AWS_`, and any such env var set),
  local-file CLI, then SQL `CALL DOLT_PUSH`.
- bh config has `remote_credentials.garage` (fnox, S3 access key pair) with `server_credentials:
  garage`, so `bh` injects AWS-style credentials into the `bd` environment. That satisfies the
  cloud-auth rule, so the push goes CLI -> `doltCLIPush` -> `prePushFSCK`.
- Direct confirmation: seven failed pushes in the log carry bd's pre-push fsck error text
  ("pre-push integrity check timed out: fsck did not complete within the configured timeout; the
  push was aborted without checking integrity"). That message is only produced on the CLI route.
  The SQL route cannot emit it. The factory is therefore on the CLI route with fsck.
- I did not run `BD_DEBUG=1` / `logRouteDecision` on the copy (it would need a `bd` against a
  scratch server, out of scope for this timing pass). The route is established from code + config
  + the log error text, not from a debug trace.
- `prePushFSCK` is identical in 1.3.4 and 1.4.0 and has no skip flag; only `BEADS_FSCK_TIMEOUT`
  (default 30 s) bounds it (planner-supplied facts, consistent with the above).

### E4. fsck cost

| Item | Value | Source |
|---|---|---|
| Store size | 4.7 GB total; noms 3.2 GB; git-remote-cache 1.6 GB | `du -sh` on live store (read only) |
| `dolt fsck --quiet` wall | 468.9 s (7.8 min) | measured here, store copy, host load about 12 |
| `dolt fsck --quiet` user + sys CPU | 460.9 s user + 28.4 s sys = 489 s (about 1.04 cores) | same |
| `dolt fsck --quiet` max RSS | about 1004 MB | same |
| fsck result | exit 0; 60589 commits, 1,386,310 reachable chunks (223,575 unreachable) | same |
| Earlier figure | 293 s wall, 303 s user | `state_push.py` docstring, bh-ez4hp4 (older, different load) |
| Whole push wall | 298-620 s, median 391 s | E2 |
| Timeout hits | 7 of 595 completed-or-failed attempts at about 620 s | E2; the 620 s allowance is the store-sized timeout from `engine.py:100-125` |

fsck is single-threaded and accounts for nearly all of a push's wall time; transfer adds little.
The fresh 469 s is above the bh-ez4hp4 293 s and inside the observed push range (298-620 s); the
store has grown and the host was loaded, so push wall time near 400-620 s is consistent with
fsck alone. At 469 s the default 620 s allowance leaves about 150 s of headroom.

## Verdict — **GO**

- Every bead-state push on the factory takes the CLI route and pays a whole-store `dolt fsck` of
  about 8 min wall (469 s measured on a copy under load; 293 s earlier) and about 8 min CPU, one core, 1 GB RSS.
- The only automatic lifecycle pushes are submit, assign, finish/merge publish; they are detached
  and coalesced when `work.state_push: background` is set (it is in use, per the log). All other
  callers are synchronous and uncoordinated.
- No timer or daemon pushes bead state.
- The acceptance item "fsck wall and CPU on a store copy" is met by the measurement in E4.

## Recommendation

1. The route trace is the one open check: run `BD_DEBUG=1` push route logging
   (`logRouteDecision`) against a scratch copy with a scratch server, never the live store. Disk
   is not a blocker: `/home/bees` (root fs) has about 21 GB free after a 4.7 GB copy.
2. Treat fsck as the push cost driver. Options to price in a follow-up: shrink the store (the 1.6
   GB `git-remote-cache` is a candidate), push less often (raise coalescing, push only on
   submit/finish), or move the remote route to SQL `CALL DOLT_PUSH`. The last drops the corruption
   guard fsck exists to give, so it needs an operator decision.
3. Put the sync callers (`bh sync`, `bh report`, `work close`) behind the same per-store `flock`
   as the background child, so two seats cannot run concurrent fscks (about 1 core and 1 GB each for 5-8
   min).
4. Log sync-mode pushes to `state-push.log` too, so frequency is not a lower bound.
