# Spike `bh-l1e6kr` — can the per-push `dolt fsck` be skipped, bounded, batched or moved?

**Bead:** `bh-l1e6kr` · **Seat:** `dev/options` · **Type:** research-only (no product code)
**Feeds decision on:** the decision bead under epic `bh-hfjbtx` ("take the per-push dolt fsck off
the lifecycle's critical path"), together with the sibling "where" spike, which measures what
triggers the pushes.

## Question

Every bead-state push that bh makes runs `bd dolt push`. On the factory that command first runs
`dolt fsck --quiet` over the whole shared `bh` store, which takes minutes. Five options are
evaluated against a copy of that store, on bd 1.3.4 and bd 1.4.0:

- **(a)** skip or bound the pre-push fsck with a bd flag or environment variable, or avoid it
  by sending the push down another route;
- **(b)** coalesce or debounce lifecycle pushes in bh, so that N verbs in a window push once;
- **(c)** take the push off the verb's critical path: the verb returns, a detached push follows,
  and failures are surfaced and retried;
- **(d)** one scheduled fsck per host instead of one per push, plus a cheap check at push time;
- **(e)** what bd 1.4.0 changes.

For each option the spike gives the time saved per verb, the integrity risk, how a failure
becomes visible, and what upstream bd would have to change.

Out of scope: `bd compact`, `bd flatten` and `dolt gc`, which shrink the store and so shorten
the fsck. All three are irreversible and forbidden on this hive (CLAUDE.md). Also out of scope:
which verbs push and how often (the "where" spike covers that).

## Method

All work was done on the factory on 2026-12-14. The installed tools were bd 1.3.4 (`7ef2fd05e`),
dolt 2.7.7 and bh at `e1848f04`.

1. **Source reading.** Read-only clones of bd `v1.3.4` (`7ef2fd05eb0c`) and `v1.4.0`
   (`98652e20e06d`) were read for the push path, the route decision and the fsck. File:line
   citations below are given as `134:` or `140:` plus a path under `internal/`. The bh push
   path was read in this worktree.
2. **Production log.** `<bh home>/logs/state-push.log` holds one line per outcome of the
   background push child, from 2026-12-01 to 2026-12-14. It was summarised with
   [`push_log_stats.py`](artifacts/bh-l1e6kr/push_log_stats.py) (read-only).
3. **Store copy.** The `bh` database directory was copied without its 1.6 GB
   `.dolt/git-remote-cache`, which neither fsck nor an S3 push reads. That left `noms/`,
   `config.json` and `repo_state.json`, 3.2 GB in all. **Deviation from the brief:** the copy
   went to `/home/bees/scratch/bh-l1e6kr`, which is on `/dev/vdb1`, a persistent disk with
   31 GB free. The brief asked for `/data/bees/beadhive/scratch-builds/`, but `/data` had
   2.5 GB free and the store is 4.7 GB, so a copy there would have filled the disk. The copy
   is not on `/tmp`, which is RAM. In the copy, `origin` was repointed to an unreachable
   `s3://` URL (`endpoint=http://127.0.0.1:9`, so the scheme is the same as the factory's) and
   a `scratch` `file://` remote was added as the only push target.
4. **Isolation for bd runs.** Every bd run was made inside `unshare -rn`, which creates a
   private user and network namespace with only its own loopback
   ([`netns-probe.sh`](artifacts/bh-l1e6kr/scripts.md)). Inside it, a `dolt sql-server`
   served the copy at `127.0.0.1:3308`, the factory's layout and port. No process in the
   namespace can reach the host's live server on 3308, the Garage remote or any network. The
   environment pointed every lookup at the copy: `HOME`, `XDG_CONFIG_HOME`,
   `BEADS_SHARED_SERVER_DIR`, `BEADS_DIR` and `DOLT_ROOT_PATH`. The workspace config matched
   the factory's (`dolt.shared-server: true`, server mode, database `bh`). The bd state files
   matched too: `dolt-server.port` = 3308, and `dolt-server.pid` held a stale PID, as the
   factory's does.
5. **Route probes** ([`route-probe.sh`](artifacts/bh-l1e6kr/scripts.md)). Each probe makes
   one bead write, commits it, then runs `bd dolt push --remote scratch` with
   `BEADS_FSCK_TIMEOUT=1s`. On the CLI route this fails at once with the recognisable "integrity
   check timed out" error. A push that succeeds in well under a second took the SQL route. On
   1.4.0, `BD_DEBUG=1` also prints bd's own route line.
6. **Timings** ([`timed.sh`](artifacts/bh-l1e6kr/scripts.md) and
   [`push-routes.sh`](artifacts/bh-l1e6kr/scripts.md)): `dolt fsck --quiet` on the copy;
   one small push each through bd's CLI route, through `CALL DOLT_PUSH`, and through a bare
   `dolt push`; then cheap candidate checks. The host was never idle: the 1-minute load average
   was 5.6 to 13.
7. **bd 1.4.0** was downloaded from the `gastownhall/beads` release into the scratch directory,
   and its checksum was verified against `checksums.txt`. It was used by absolute path only and
   never put on the global `PATH`. Before the 1.4.0 probes, the copy was migrated with
   `bd migrate --force`, which is one-way and was run only on the copy, after the 1.3.4 probes.

### Store safety

- The live store `/data/bees/beads/shared-server` was only **read**: `cp -a` of
  `bh/.dolt/{config.json,repo_state.json,noms}`, `cat` of `repo_state.json`, `sql-server.info`,
  `dolt-server.{pid,port}` and `/etc/beadhive/dolt-hive/server.yaml`, and `ps -p` of the server
  PID. The service's environment variables were listed by **name** only. No dolt or bd command
  ran against it.
- These commands ran **on the copy only** (`$C` is the copy's `bh` directory). Plain dolt:
  `dolt fsck --quiet`, `dolt remote remove origin`,
  `dolt remote add origin 's3://spike-unreachable/...'`,
  `dolt remote add scratch file://<scratch>/remote`, `dolt push scratch main` (seeding the
  file remote), `dolt status`, `dolt log -n 1`, and `dolt sql -q "select count(*) from dolt_log"`.
  Inside the namespace: `dolt sql-server` over the copy, `bd create` / `bd dolt commit`
  (probe writes), `bd dolt push --remote scratch`, `bd sql "CALL DOLT_PUSH('scratch','main')"`,
  `CALL DOLT_PUSH` through the dolt SQL client, and `bd migrate --force` (1.4.0).
- Nothing was pushed to any real remote. Every push target was `file://<scratch>/remote`. The
  copy's `origin` pointed at `127.0.0.1:9` inside a namespace without network.
- No `bd compact`, `bd flatten` or `dolt gc` was run on anything.
- Clean-up: each namespace server was stopped by PID. Then `rm -rf /home/bees/scratch/bh-l1e6kr`
  removed the copy, the file remote, the downloaded bd 1.4.0 and the workspace; `/home` was
  back to 31 GB free.

## Evidence

### 1. The pre-push fsck: same code in 1.3.4 and 1.4.0, with no skip switch

| What | 1.3.4 | 1.4.0 |
|---|---|---|
| `prePushFSCK` runs `exec.CommandContext(fsckCtx, "dolt", "fsck", "--quiet")` in `CLIDir()` | `134:storage/dolt/store.go:4060-4083` | `140:storage/dolt/store.go:5165-5187` |
| called first by `doltCLIPush` (main remote) | `134:…/store.go:4207` | `140:…/store.go:5315` |
| called by the federation peer push | `134:…/federation.go:655` | `140:…/federation.go:710` |
| **not** called on the SQL route (`CALL DOLT_PUSH`) | `134:…/store.go:4321-4346` | `140:…/store.go:5570-5597` |
| only knob: `BEADS_FSCK_TIMEOUT` (default 30 s; Go duration or bare seconds) | `134:…/store.go:595-606`, `timeoutFromEnv` `:564` | `140:…/store.go:695-706`, `:664` |
| silent skip only if `CLIDir()` is empty, `.dolt/noms` is missing, or the output says "Could not open dolt database" / "repository state is invalid" | `134:…/store.go:4062-4067`, `classifyFSCKFailure` `:4123` | `140:…/store.go:5167-5172`, `:5228-5284` |
| an expired timeout **aborts the push** (`ErrFSCKTimeout`); it does not skip the check | `134:…/store.go:4123ff.` | `140:…/store.go:5254-5260` |

Neither version has a flag or environment variable that skips the check. `BEADS_FSCK_TIMEOUT`
only makes the check fail sooner, and the push fails with it (fail-closed). bd states the
purpose at `140:…/store.go:5148-5156`: to avoid "propagating Dolt remote corruption (dangling
blob references)" after concurrent pushes race on a remote manifest. The 1.4.0 CHANGELOG
(6,866 lines for the release) has no entry about the fsck itself; its route entries are covered
under item 3.

### 2. Why the factory takes the CLI route: 1.3.4

`pushToRemote` (`134:…/store.go:4274-4347`) tries four reasons to use the CLI, in order: a
git-protocol URL, remote credentials, cloud-auth environment variables (`AWS_*` for `s3://`,
`134:storage/dolt/credentials.go:805`), and **a CLI remote that matches the SQL remote**
(`shouldUseCLIForLocalRemoteWithError`, `134:…/credentials.go:710-727`). The last rule only
checks that `CLIDir()/.dolt` exists (`hasCLIDatabase`, `134:…/store.go:3904-3912`) and that the
remote URL there equals the SQL one (`:3887-3900`). In shared-server mode, `CLIDir()` *is* the
server's own database directory (`134:…/store.go:3229-3236`), so its `repo_state.json` always
matches. **Every** push in shared-server mode therefore takes the CLI route, whatever the
remote's scheme. Factory facts: `.beads/config.yaml` has `dolt.shared-server: true`; the remote
is `s3://beadhive-hives/…` on Garage; no `AWS_*` variable is set in the agent environment.

### 3. Why the factory takes the CLI route: 1.4.0, and the one environment switch it adds

1.4.0 adds a check that the CLI directory is really the one the server serves. `hasCLIDatabase`
(`140:…/store.go:4801-4808`) now also requires `cliDirServesServer` (`:4848-4866`), which needs
all of the following:

- the dialed host is bd's own (`127.0.0.1`, `140:configfile/dolt_host.go:77`);
- `ServesDatabaseDirOnPort` (`140:doltserver/doltserver.go:772-800`) finds a `sql-server.info`
  that names the dialed port and a live PID, and the `noms/LOCK` is held;
- **if `BEADS_DOLT_SERVER_PORT` or `BEADS_DOLT_PORT` is set**, bd's own state files must also
  prove that it manages that server (`ManagedServerDir`, `:4883`).

The 1.4.0 CHANGELOG says this outright (upgrade notes, "Push, pull and reset-data"): for "a port
named by `BEADS_DOLT_SERVER_PORT` or `BEADS_DOLT_PORT` … push, pull and fetch run inside that
server". 1.4.0 also logs the chosen route under `BD_DEBUG` (`logRouteDecision`,
`140:…/store.go:5503`).

Factory facts: `/data/bees/beads/shared-server/dolt/.dolt/sql-server.info` names
`4170144:3308`. PID 4170144 is the live `dolt sql-server --config
/etc/beadhive/dolt-hive/server.yaml`, so the served-directory proof **holds**, and 1.4.0 keeps
the CLI route. The bd state file `dolt-server.pid` names `1767530`, which is not running, so
bd's management proof **fails**. Setting the port variable would therefore flip the factory to
the SQL route.

### 4. Route probes on the copy (isolated namespace, factory layout)

| Probe | bd | Environment | Route (bd debug line) | Outcome |
|---|---|---|---|---|
| 134-default | 1.3.4 | none | (no debug line in 1.3.4) | **CLI**: fsck ran, timed out at 1 s, push aborted |
| 134-port-env | 1.3.4 | `BEADS_DOLT_SERVER_PORT=3308` | n/a | **CLI** (fsck) |
| 134-not-shared | 1.3.4 | `BEADS_DOLT_SHARED_SERVER=0` + host/port | n/a | **CLI** (fsck): the env check only turns the mode *on* (`140:doltserver/doltserver.go:118-123`, `134:doltserver/doltserver.go:117-122`), so config wins |
| 140-default | 1.4.0 | none | `dolt push route: CLI` | **CLI** (fsck) |
| 140-port-env, stale `dolt-server.pid` (as on the factory) | 1.4.0 | `BEADS_DOLT_SERVER_PORT=3308` | `dolt push route: SQL` | **pushed, no fsck** |
| 140-port-env, `dolt-server.pid` = the live server | 1.4.0 | `BEADS_DOLT_SERVER_PORT=3308` | `dolt push route: CLI` | **CLI** (fsck) |

1.3.4 has no environment-only way to avoid the CLI route on this layout. 1.4.0 has one, and it
depends on bd *not* recognising the server as its own (the last two rows).

### 5. Timings on the copy

| Measurement | Wall | User | Sys | Load |
|---|--:|--:|--:|--:|
| `dolt fsck --quiet`, full copy (1,383,969 reachable chunks, 60,529 commits; "No problems found") | **474.8 s** | 490.4 s | 26.2 s | 10.0 |
| `bd dolt push --remote scratch` (1.3.4, CLI route: fsck + push, one small change) | **432.8 s** | 441.0 s | 28.5 s | 5.6 |
| `dolt push scratch main` in the served copy (the CLI route without the fsck) | 0.35 s | 0.11 s | 0.32 s | 8.2 |
| `CALL DOLT_PUSH('scratch','main')` (the SQL route, dolt client) | **0.17 s** | 0.07 s | 0.03 s | 8.2 |
| `bd sql "CALL DOLT_PUSH('scratch','main')"` (1.3.4) | 0.43 s | 0.13 s | | |
| `bd dolt push --remote scratch`, 1.4.0, SQL route (`BEADS_DOLT_SERVER_PORT`), 3 runs | **0.29 to 0.36 s** | 0.10 to 0.13 s | | |
| seeding: first full `dolt push` of the copy to an empty file remote | 216.0 s | 329.4 s | 55.5 s | 12.9 |
| `bd migrate --force` to 1.4.0 (v66 → v74, 8 migrations) | 12.4 s | | | |
| cheap check: `dolt status` | 0.28 s | | | |
| cheap check: `dolt log -n 1` | 0.22 s | | | |
| cheap check: `select count(*) from dolt_log` (walks all 60,564 commits) | 0.21 s | | | |

The small push costs the same on every route, 0.2 to 0.4 s. A whole-store fsck costs 430 to
475 s. A real S3 transfer adds a few seconds: bh-ez4hp4 measured `dolt push origin main` at
3.3 to 3.7 s.

### 6. Production: what the fsck costs the factory today

From `state-push.log` (background child only, so inline pushes such as `finish` are **not**
included; `push_log_stats.py`):

| Window | Pushes | Coalesced | Failed | Push duration p50 / p90 / max | Push hours |
|---|--:|--:|--:|---|--:|
| 2026-12-01 to 12-14 | 586 | 123 | 7 | 391 s / 476 s / 620 s | **65.2 h** |
| 2026-12-13 alone | 105 | 62 | 2 | | **13.8 h** |

All 7 failures read `pre-push integrity check timed out` after 616 to 624 s. That is bh's
store-sized fsck allowance (`engine.transfer_timeout`: 300 s + 60 s per GiB, capped at 900 s;
`src/beadhive/engine.py:102-132`) running out on a loaded host. Each failure left the state
unpublished until a later push. The only trace was a line in the log file.

### 7. What bh already does, and where it stops

- **Background and coalescing exist** (bh-ez4hp4): `work.state_push: background`
  (`src/beadhive/state_push.py`; docs/CONFIGURATION.md `work.state_push`). Assign and submit
  commit inline, then a detached child pushes. Two flocks per store (`pending`, `running`) cap
  a burst at two pushes. On the factory, 123 of 716 child runs coalesced away.
- **Inline pushers bypass both.** `finish` (`work_merge._durable_push`, synchronous by design,
  partitioning ADR condition 18, docs/BEADS-SYNC.md:150), `merge`, `close`
  (`work_close._push`), `report`, the `hq` pushes, `hive sync` and the `hive.sync` auto-push
  loop all call `Engine.push_state` directly. None of them takes the coalescing locks. That is
  why bh-hfjbtx saw `finish`'s inline fsck and a background submit's fsck run side by side on
  one store. `_durable_push` passes no hive entry (`api._push_state(cfg, main, "", message)`),
  so a per-hive `work.state_push` setting cannot reach it.
- **bh already issues `CALL DOLT_PUSH`.** `fence_data.push_branch`
  (`src/beadhive/fence_data.py:1133-1145`) pushes the orphan branch with
  `bd sql "CALL DOLT_PUSH(...)"`. This is a precedent for a bh-chosen SQL push.
- **The server already holds the remote credentials.** The live server loads
  `EnvironmentFile=/run/beadhive-dolt-hive/credentials.env` (names only were read). A memory
  note from 2026-11-29 records that a failed state push showed up as the *server's* journal
  dialing Garage. The transfer therefore appears to run inside the server already on the CLI
  route, since a dolt CLI command in a served directory is handed to that server
  (`140:doltserver/doltserver.go:738-741`). The SQL route would use the same credentials. This
  is an inference: nothing was pushed to the real remote.

### 8. Options compared

Time saved is per pushing verb, measured on the copy (432.8 s for bd's CLI push against
0.17 to 0.43 s for SQL) and matching production (p50 391 s, p90 476 s).

| Option | Time saved per verb | CPU saved | Integrity risk | Failure visibility | Upstream bd needs |
|---|---|---|---|---|---|
| **(a1)** bd flag or env to skip | n/a: **does not exist** in 1.3.4 or 1.4.0 (item 1) | n/a | n/a | n/a | a `--no-fsck` / `BEADS_PUSH_FSCK=off` switch, or "skip if the root was verified since" |
| **(a2)** bound with `BEADS_FSCK_TIMEOUT` | none: a short bound **fails the push** (fail-closed) | none | none to the data; the push is lost | an error on the verb or in the log (7 such failures in 14 days) | nothing; already present |
| **(a3)** alternative route: bh pushes with `CALL DOLT_PUSH` (1.3.4 and 1.4.0) | **~430 to 475 s**, leaving 0.2 to 0.4 s plus the S3 transfer (3 to 4 s) | the whole fsck on every push (65 h in 14 days, at least) | **loses the pre-push whole-store check**. Local corruption anywhere in history is no longer caught at push time. The push still fails if a chunk it must send cannot be read. Also bypasses whatever else `bd dolt push` adds (for example 1.4.0's schema-fork gate; verify) | push errors surface exactly as today; what is lost is the early integrity alarm | none; uses an existing SQL procedure (precedent: `fence_data.push_branch`) |
| **(a4)** alternative route: 1.4.0 `BEADS_DOLT_SERVER_PORT=3308` | same as (a3) | same | same as (a3). **Fragile**: the route flips back to CLI as soon as bd's `dolt-server.pid` names the live server (item 4, last row) | same; the route is visible under `BD_DEBUG` | none, but it relies on a documented "server bd cannot own" rule, not on a contract to skip |
| **(b)** coalesce or debounce in bh | none for the verb itself (that is (c)). Inline pushers joining the flocks stop running in parallel with a background push | each coalesced push saves one fsck, ~390 s of a core (p50). A debounce window (wait T before taking `running`) turns N verbs in T into one push | none: same push path, still checked | unchanged (log-only today, see (c)) | none |
| **(c)** detach the push (extend background to finish, merge and close) | **finish ~9 min** (bh-hfjbtx) to seconds; merge and close likewise | none by itself (the same fscks, off the critical path) | none to the data. Publication lags: another frame sees the land later. ADR condition 18 ("never ahead of the commits it describes") still holds, because the push is started after the land | **weak today**: failures go only to `state-push.log` (7 silent fsck timeouts). Needs a sticky "unpublished" marker surfaced by `bh hive ready` or status, and a retry when no later push arrives | none |
| **(d)** scheduled fsck per host plus a cheap push-time check | ~430 to 475 s (requires (a3) or (a4) to remove the per-push fsck) | from one fsck per push (65 h in 14 days) to one per interval: hourly ≈ 24 × 8 min ≈ 3.2 CPU h per day; every 4 h ≈ 0.8 CPU h per day; or every K pushes | detection is **delayed** by up to one interval. Closing that gap needs a push fence: a failed scan refuses further pushes until an operator clears it, which gives the protection the per-push check gave, later. Cheap check: a `dolt_log` walk (0.21 s) covers the commit graph, 60,564 of 1.38 M chunks (~4 %), not the table data | the timer's result must be loud (`bh hive ready` / `bh doctor` check, push fence); a silent timer is worse than today | none if bh owns both halves; nicer upstream: bd records the last verified root and skips the fsck while the store is unchanged |
| **(e)** bd 1.4.0 | nothing by itself: same fsck, still the CLI route on the factory (probe 140-default) | none | none | the route is now in `BD_DEBUG` output | n/a. Adopting 1.4.0 needs the one-way v66 → v74 migration (12.4 s on the copy; one designated migrator) |

## Verdict — **GO**

The fsck can come off the critical path, and off most of the CPU, **without any bd change**.
bh can push through the SQL route (`CALL DOLT_PUSH`, measured at 0.17 to 0.43 s against 433 to
475 s for bd's fsck-first CLI push) and keep the integrity check as a per-host scheduled
`dolt fsck` with a push fence. The plain skip or bound option (a1/a2) is a **NO-GO**: no bd
version can skip the check, and the timeout fails closed. bd 1.4.0 changes nothing about the
fsck. It adds a route switch (`BEADS_DOLT_SERVER_PORT`) that works on the factory today, but
only because a bd state file is stale.

## Recommendation

For `/bh:replan` under bh-hfjbtx, cheapest and safest first:

1. **Interim, no integrity change (b + c).** Route `finish`, `merge` and `close` pushes through
   the `state_push` child, behind a configurable opt-in key, default off. Keep the condition-18
   ordering: start the child only after the land. Have every pusher, inline ones included, take
   the same per-store `pending`/`running` flocks, and add an optional debounce window. Surface
   failures: a sticky "state unpublished since `<timestamp>`" marker read by
   `bh hive ready` / status, and a retry timer when no later push carries the change. This
   alone stops the 9-minute
   `finish` wait and the double fsck of one store.
2. **Main fix (a3 + d).** Add a `work.state_push_route: bd | sql` key (default `bd`). `sql`
   commits as today, then pushes with `CALL DOLT_PUSH('<remote>','<branch>')` through `bd sql`,
   inside the existing `host_fence` reserve and verify (`engine.push_state`). Add a per-host
   scheduled `dolt fsck --quiet` on the served directory, which is what bd runs today. Its
   interval or push count K should be configurable, and it must not overlap another fsck. A
   failed scan sets a push fence that refuses `sql`-route pushes until an operator clears it.
   Cheap push-time check: the `dolt_log` walk (0.2 s). Prerequisites:
   - verify on the factory, against a scratch branch or bucket and not `main`, that
     `CALL DOLT_PUSH` authenticates to Garage from the server's environment;
   - list what `bd dolt push` does besides the push (1.4.0 schema-fork gate, commit of pending
     changes) and keep the parts that matter.
3. **Do not rely on (a4)** (`BEADS_DOLT_SERVER_PORT` under 1.4.0) as the mechanism. It works
   only while bd's `dolt-server.pid` is stale. Note it in the bd 1.4.0 adoption work (bh-7xae3),
   because setting that variable for any other reason silently changes the push route.
4. **Upstream ask (optional):** a supported bd switch to skip the pre-push fsck, or to skip it
   while the store root has not changed since a recorded clean fsck. Either would let bh keep
   `bd dolt push` and drop step 2's SQL call.
