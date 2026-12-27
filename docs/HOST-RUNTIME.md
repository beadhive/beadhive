# Host runtime on-disk contract

> Status: **normative spec**, accepted with the
> [host runtime release-pointer ADR](design/host-runtime-release-pointer-adr.md) (`bh-yc4ooz`,
> approved 2026-12-04). The Rust pointer primitive (`bh-fnxq4y`,
> `crates/beadhive/src/runtime/`, run as `bh-host-launch`) is its one writer; the Python reader
> (`bh-3tjjct`) reads it. The ADR holds the reasons; this
> page holds the exact files, fields, states and write order that both implementations and every
> test must agree on. Where the two differ, fix this page and the ADR together.

Everything below lives under `$BH_HOME` (`~/.beadhive/` by default), owned by the account that
runs the host daemon. The machine-readable parts are JSON Schemas in
[`docs/schemas/host-runtime/`](schemas/host-runtime/), with valid and invalid example files that
Rust and Python tests load:

| File | Schema (draft 2020-12) | Examples |
| --- | --- | --- |
| `switch.json` | [`switch-v1.schema.json`](schemas/host-runtime/switch-v1.schema.json) | `examples/valid/switch-*.json`, `examples/invalid/switch-*.json` |
| `releases/<v>/.bh-release` | [`release-seal-v1.schema.json`](schemas/host-runtime/release-seal-v1.schema.json) | `examples/valid/release-seal.json`, `examples/invalid/release-seal-*.json` |
| `runtime.json` | [`runtime-v1.schema.json`](schemas/host-runtime/runtime-v1.schema.json) | `examples/valid/runtime-*.json`, `examples/invalid/runtime-*.json` |
| `start-history.json` | [`start-history-v1.schema.json`](schemas/host-runtime/start-history-v1.schema.json) | `examples/valid/start-history-*.json`, `examples/invalid/start-history-*.json` |

The schemas check shape and the state and reason pairings. The write order, the reconcile table
and the compare-and-set rule are behaviour, so they are tested by the contract test over fixture
trees, not by a schema.

## Layout

```text
$BH_HOME/
  releases/
    <v>.lock                 install lock (flock), taken for the whole install
    <v>.installing           marker; present while an install runs or was interrupted
    <v>/                     one wheel-channel environment, built in place, never moved
      bin/bh                 the platform wheel's shim
      .bh-release            the seal, written last
      .inuse                 lock file; every process running this release holds it shared
  current  -> releases/<v>   relative symlink
  previous -> releases/<u>   relative symlink; moves only at confirm
  switch.json                the switch record
  switch.lock                lock file for every write to switch.json, current and previous
  runtime.json               runtime settings
  start-history.json         the launcher's start history (its start mode is the only writer)
  launcher/
    bh-host-launch           the daemon unit's program
    bh-host-launch.previous  the launcher it replaced
    promoted                 nonce of the switch whose launcher is installed (no newline)
  bin/                       the default <bin>
  adopt/                     written by adopt only (Python); see Adoption
    adopt.json               what adopt changed outside releases/ and launcher/
    units/<unit file>        the daemon unit as it was before adopt
<bin>/<name> -> $BH_HOME/current/bin/<name>
```

`<bin>` is `$BH_HOME/bin`, or `BEADHIVE_INSTALL_DIR` when the standalone installer used one, and
`<name>` is each of the five multicall `ENTRIES` names. Outside `releases/`, nothing names a
versioned path. Temporary names, all in `$BH_HOME` so a rename never crosses a filesystem:
`current.new`, `previous.new`, `switch.json.new`, `start-history.json.new`, `launcher/bh-host-launch.new`,
`launcher/bh-host-launch.previous.new`, `launcher/promoted.new`. A leftover temporary is ignored
by readers and **unlinked** by the next writer, which then creates it afresh (exclusive, not
following a symlink), so a planted symlink at a temporary's name never carries a write out of
`$BH_HOME`. `launcher/` must be a real directory; a writer refuses a symlink there.

### Releases

- `<v>` is the release version string in canonical PEP 440 form: digits and dots, then optional
  `a`/`b`/`rc` and `.post` / `.dev` parts and a `+local` part, all lowercase, no epoch, no
  whitespace, no path separator (`0.44.4`, `0.45.0rc1`, `0.45.0.dev3+g1a2b`). The schemas pin the
  shape with one pattern, which rejects `.`, `..`, empty and whitespace. It is the same string in
  the directory name, the seal's `version`, and `switch.json`'s `from` and `to`.
- A release is **sealed** if and only if `releases/<v>/.bh-release` exists and parses as a seal of
  a known format whose `version` equals `<v>`, and `releases/<v>` is a real directory, not a
  symlink. A directory without a seal is never pointed at,
  never switched to, and never pruned (the next install of `<v>` starts it over).
- The install protocol is the one `payload.rs` uses: take `<v>.lock`, create `<v>.installing`,
  build in place, write the seal last, remove the marker. A directory with `<v>.installing` and no
  seal is an interrupted build.
- The install writes everything in the directory, including `bin/` entry points and bytecode,
  before it writes the seal. After the seal, nothing in the directory changes, with **one
  exception**: `adopt --allow-unverified-launcher` on a non-frame host rewrites the seal of the
  release it adopts with `allow_unverified_launcher: true` and every other field unchanged
  (under `<v>.lock`, atomically, like the stage's own write; [Adoption](#adoption)). The seal is
  not part of the measured digest.

### `current` and `previous`

Both are **relative** symlinks whose text is exactly `releases/<v>`, so a restored or moved
`$BH_HOME` stays valid. `current` always names a sealed release once a host has adopted the
layout. `previous` names the release that was `current` before the last confirmed switch and is
absent on a host that has never confirmed one.

### `.inuse`

An empty file, created when the install creates the directory, so it exists before the seal does.
Every process started from the release holds a **shared**
`flock` on it for its whole lifetime: the shim takes it before `exec`, without close-on-exec, and
the payload's bootstrap takes it when it was started without the shim. Prune takes a
non-blocking **exclusive** `flock` and deletes the release only if that succeeds (the ADR's
Decision 6 lists the other conditions). The native `bh-host-launch` subcommands take no `.inuse`
themselves (they run no payload), and prune's exclusive attempt never waits. The launcher's start
mode takes the `.inuse` of the release whose daemon it runs, kept across the `exec` or the spawn.

### `switch.lock`

An empty file. Every writer of `switch.json`, `current`, `previous` or the launcher copy holds an
**exclusive** `flock` on it for the whole read-compare-write. The writers are the launcher and the
`bh-host-launch` subcommands `switch`, `rollback`, `confirm`, `hold`, `ready`, `reconcile` and
`prune`.
**Python never writes `start-history.json`** either (it is the launcher's start mode's alone;
[below](#crash-loop-backoff-outside-a-switch)); the launcher holds `switch.lock` for each write
of it, never across its wait.
**Python never writes `switch.json`, `current` or `previous`:** the Python verbs and the daemon are
readers, and every change to them goes through one of those subcommands (Rust ADR A13). **The one
exception is `launcher/`:** `adopt` and `launcher-restore` are the only Python writers of it, they
write nothing else, and they hold `switch.lock` while they do.

The lock is held only for that critical section, never while waiting for a daemon or a network
call. Lock order, to avoid deadlock: `switch.lock` first, then a release's `.inuse` (prune only),
never the reverse.

### Which binary writes, and the no-launcher bootstrap

One binary writes the record: `$BH_HOME/launcher/bh-host-launch`. So that this holds before any
launcher exists:

1. A Python wrapper runs `$BH_HOME/launcher/bh-host-launch`. If that file is absent it runs, once,
   the `bin/bh` of the release `current` names (or of the switch target when there is no
   `current`), invoked under the name `bh-host-launch`.
2. Every `bh-host-launch` write subcommand first checks, under `switch.lock`, whether
   `launcher/bh-host-launch` is absent. If so it installs the launcher from its own executable
   before it touches the record: no `.previous`, no `promoted` marker, and only on a non-frame
   host. **The bootstrap install is exempt from the seal's launcher rule** (see Promotion): in
   sub-epic A every seal has `artifact_verified: false` and only B's `adopt` sets
   `allow_unverified_launcher`, so the rule would never admit it. No unit runs the launcher
   before `adopt`, and `adopt` applies the rule to the release it adopts (refusing, or
   recording `--allow-unverified-launcher` in its seal) before it rewrites the unit.
3. `adopt` later finds the launcher there, **leaves it as it is**, and only rewrites the unit.
   It installs a launcher only when there is none, so it never undoes a `launcher-restore`.

### First pointer

On a host with no `current` and no `switch.json`, `switch` creates `current` as a symlink to
`releases/<to>` (steps 2 and 3 of the write order), writes **no record**, and the result is not
rollback-able: there is no `from`. The next `switch` has a `from` and records as usual. The first
pointer's launcher bootstrap installs **the target's** `releases/<to>/bin/bh` as the launcher
(which is also the binary the wrapper ran, rule 1 above).

A host with a `switch.json` but no `current` is not a first pointer: `switch` refuses, because
`current` is neither `from` nor `to` (that row of the reconcile table is reported, never
repaired).

### Manual confirm

`bh host runtime confirm`, a thin wrapper over `bh-host-launch confirm`, confirms a pending or
held switch by hand. The automatic gate that confirms, holds or rolls back on its own runs in the
host daemon ([The health gate](#the-health-gate)) and writes through the same subcommands. Manual
confirm applies the same launcher rule as every promotion, so in sub-epic A
(every seal unverified, no `allow_unverified_launcher`) it records `confirmed` and moves
`previous` but **skips the promotion** and writes no `promoted` marker; the bootstrap launcher
stays.

## The seal: `releases/<v>/.bh-release`

A JSON object, `format: 1`, written last and atomically (temporary file in the same directory,
`fsync`, rename). Schema: `release-seal-v1.schema.json`.

| Field | Type | Meaning |
| --- | --- | --- |
| `format` | `1` | Seal format. A reader that sees another number treats the release as unsealed. |
| `version` | string | The release version; equals the directory's `<v>`. |
| `wire_release` | string | The wire release the payload speaks. |
| `measured_digest` | 64 hex digits | Measured digest of the staged `beadhive/` payload, computed by the **current** release's code, equal to the catalog row's `measured_digest`. |
| `artifact_sha256` | 64 hex digits | sha256 of the installed artifact (the platform wheel), equal to the catalog's digest for that artifact. |
| `target` | string | Platform target of the artifact. |
| `artifact_verified` | boolean | `true` only when staging found the host's platform wheel sha256 equal to its active per-artifact catalog row (`beadhive-artifact-wheel-<target>`) and the version's manifest row active (a revoked manifest refuses staging; `revoke` leaves artifact rows active); `false` with no row, no catalog or unreadable rows. Frame adoption and rollout refuse `false`. Additive since 0.45.0: the field has existed in every seal since the format first shipped (the Rust reader requires a boolean); only its value changes. On a frame, staging refuses (retryable, nothing left behind) when the artifact rows are unreadable (at any version) or hold no row for the host's target at a version >= 0.44.0 (below it a missing row seals `false`), so a frame never seals a permanently unadoptable release; non-frame hosts seal `false` with a warning, and releases below 0.44.0 seal `false` everywhere. |
| `allow_unverified_launcher` | boolean, optional | `true` when a non-frame host adopted with `--allow-unverified-launcher`. Absent means `false`. `stage` carries it, like `extras`, from the seal `current` names into each new seal on a non-frame host; it never adds it on a frame or when `current`'s seal lacks it. |
| `extras` | array of strings | Sorted, unique pip extras installed; carried to the next release's install. |
| `catalog_row` | object or `null` | The catalog row the staging check matched, as the stager recorded it; `null` on a host with no catalog. |
| `sealed_at` | timestamp | When the seal was written. |

Timestamps everywhere in this contract are RFC 3339 UTC with whole seconds and a trailing `Z`
(`2026-12-04T19:30:00Z`).

## `switch.json`

One record: the in-flight switch, or the last finished one. It is replaced whole, never edited in
place. Schema: `switch-v1.schema.json`.

| Field | Type | Meaning |
| --- | --- | --- |
| `format` | `1` | A launcher that sees another number runs `current` and does not roll back. |
| `nonce` | 32 lowercase hex digits | 128 random bits, fresh for every switch. With `state`, the compare-and-set key. |
| `from` | version | The release `current` named before the switch. |
| `to` | version | The release the switch points `current` at. |
| `started_at` | timestamp | When the switch was recorded. `gate_s` is measured from it. |
| `gate_s` | integer, at least 1 | The gate window, copied from `runtime.json` when the switch starts. |
| `attempt.n` | integer, at least 0 | Attempts the launcher has opened. `0` means none. |
| `attempt.ready` | `null`, `"ready"` or `"load-inconclusive"` | What the open attempt's daemon reported. Cleared to `null` when an attempt opens. |
| `failures` | integer, at least 0 | Unplanned exits of the new release counted since the switch. |
| `state` | string | One of the four states below. |
| `reason` | string or `null` | Why the state was entered. |
| `held_since` | timestamp | Present only in state `held`: when the switch entered `held`. `held_max` is measured from it. |

Readers ignore unknown keys inside a known `format`.

### States

| State | Meaning | Left by |
| --- | --- | --- |
| `pending` | Switched; the gate is running. `reason` is `null`. | pass: `confirmed`; fail: `rolled-back`; `gate_s` elapsed while inconclusive: `held`, reason `gate-timeout` |
| `held` | The gate was inconclusive past `gate_s` (reason `gate-timeout`), or a rollback was refused by the config check (reason `rollback-refused`). The new release keeps running. `reason` and `held_since` are required. | the gate completing (not after `rollback-refused`); `confirm`; `rollback` |
| `confirmed` | Done; `previous` is `from`. `reason` is `null`. | the next switch |
| `rolled-back` | `current` is `from` again. `reason` is required. | the next switch |

### Reasons

| Reason | Only in state | Meaning |
| --- | --- | --- |
| `aborted` | `rolled-back`, with `attempt.n` = 0 | The writer died after recording `pending` and before flipping `current`, or the launcher flipped back before any attempt opened (the record may have been `pending` or `held`); the switch never ran. Written by reconcile. The one rollback pull may retry. |
| `unrecorded-rollback` | `rolled-back`, with `attempt.n` >= 1 | A rollback flipped `current` back but could not record it (unwritable state); reconcile records it once the record is writable. |
| `gate-timeout` | `held` | `gate_s` elapsed with the gate still inconclusive. Written by `bh-host-launch hold`. |
| `operator-rollback` | `rolled-back` | The operator's own `rollback`. |
| `rollback-refused` | `held` | The rollback-target check refused. Terminal until the operator acts; the gate does not re-run. |
| `crash-loop` | `rolled-back` | `failures` reached `max_failures` by crashes or non-zero exits. |
| `startup-hang` | `rolled-back` | `failures` reached `max_failures` by ready timeouts or liveness hangs. |
| `hq-refused` | `rolled-back` | The health gate: HQ explicitly refused the new release's beat. |
| `conformance-regression` | `rolled-back` | The health gate: a conformance check that passed on `from` fails on `to`. |

The schema accepts any kebab-case string as a `rolled-back` reason, and a reader must not fail on a
reason it does not know. A daemon that does not reach ready for a local reason exits, and the
launcher counts it (`crash-loop`, `startup-hang`); the gate has no reason of its own for that.
`pending` and `confirmed` always carry `reason: null`.

### Compare-and-set

Every transition is compare-and-set. A writer takes the exclusive `switch.lock`, reads
`switch.json`, checks that `state` and `nonce` are what it read earlier (what it decided on), and
writes only then; otherwise it writes nothing and re-evaluates. The launcher's rollback and the
daemon's confirm (which runs `bh-host-launch confirm`) therefore cannot both win. A new switch
writes a fresh `nonce`, and is refused
unless the current record is `confirmed` or `rolled-back` (or absent).

## Write order

The writer holds `switch.lock`. A switch from `from` to `to`:

1. Write `switch.json` as `{state: pending, from, to, nonce, attempt: {n: 0, ready: null},
   failures: 0, …}` to `switch.json.new`, `fsync` the file, rename it over `switch.json`.
2. Create `current.new` as a symlink to `releases/<to>` and `rename("current.new", "current")`.
3. `fsync` the directory `$BH_HOME`.

The pointer primitive also flushes `$BH_HOME` right after step 1's rename, so the record's rename
is durable before the pointer's can be.

`fsync` means `fsync(2)` on Linux and `fcntl(F_FULLFSYNC)` on macOS, where plain `fsync` does not
flush the drive cache (when `F_FULLFSYNC` fails with `ENOTSUP`, `EINVAL` or `ENOTTY`, a filesystem
that does not support it, plain `fsync`; any other error, `EIO` included, is a failure). The same
applies to every file and directory fsync in this contract.

Every later transition uses the same order: **record first, then pointer.** `rolled-back` is
written before `current` moves back to `from`; `confirmed` is written before `previous` moves to
`from`. `previous` moves through `previous.new` and a rename, with the same directory `fsync`. A
crash can therefore leave the record ahead of the pointers, never behind.

`confirm` is four steps, each fsynced: (1) record `confirmed`; (2) move `previous` to `from`; (3)
**promote the launcher**: copy the release's `bin/bh` to `launcher/bh-host-launch.new`, hard-link
the installed `bh-host-launch` to `bh-host-launch.previous` (through `bh-host-launch.previous.new`
and a rename), then rename the new file over `bh-host-launch`, so a launcher is in place at every
step; (4) write `launcher/promoted` (the record's `nonce`, 32 hex digits, no newline) through
`launcher/promoted.new` and a rename. A crash after (1) is repaired by the `confirmed` row of the
reconcile table; a crash during (3) leaves the old launcher in place (`.previous` may already be a
second link to it, and a leftover `.new` is replaced by the next writer); a crash after (3) and
before (4) leaves `promoted` stale, so the `confirmed` row promotes again, which is idempotent. When
`launcher/bh-host-launch` already equals `current/bin/bh` byte for byte, the re-promotion skips the
copy and the renames and only writes the marker. On a filesystem without hard links (the link
fails), `.previous.new` is a **copy** of the installed launcher instead, written the same
crash-safe way (a fresh temporary, flushed, then renamed), and the result notes it; the installed
launcher stays in place throughout either way.

**Promotion is recorded per nonce.** `launcher/promoted` holds the nonce of the switch whose
launcher is installed. The `confirmed` row promotes only when `launcher/promoted` is absent or
holds a different nonce than the record, `current` is sealed, and the seal passes the rule
`confirm` itself applies (`artifact_verified` is true, or `allow_unverified_launcher` is true on a
non-frame host). It is skipped in the "neither `from` nor `to`" row. `launcher-restore` puts
`bh-host-launch.previous` back and, when the record is `confirmed`, writes its nonce into
`launcher/promoted`, so neither the next start nor a `reconcile` call undoes the restore; the
next switch's `confirm` promotes again. For a `pending`, `held` or `rolled-back` record it leaves
the marker as it is, because writing that nonce would make the pending switch's own `confirm`
skip its promotion. With no record, or an unreadable one, there is no nonce to write, so
`launcher-restore` writes no marker.

`rename(2)` replaces a symlink atomically on Linux and macOS.

## Reconcile

On every launcher start, under `switch.lock`, before anything else, the pointers are made to
agree with the record. Every other reader (`status`, the daemon, the config freeze, the fleet
guard) applies the same table; a reader that is not the launcher and finds a record to repair
calls `bh-host-launch reconcile`, which takes `switch.lock` and repairs it; the reader itself
writes nothing.

| Record | Pointers found | Action |
| --- | --- | --- |
| `rolled-back` | `current` is not `from` | `current` := `from` |
| `confirmed` | `previous` is not `from` | `previous` := `from` |
| `pending` or `held`, `attempt.n` = 0 | `current` = `from` | The switch never happened. Record `rolled-back`, reason `aborted` (a `held` record included: operator decision, 2026-12-05). |
| `pending` or `held`, an attempt opened (`attempt.n` > 0) | `current` = `from` | A rollback's flip landed but its record did not. Record `rolled-back`, reason `unrecorded-rollback`, once the record is writable. |
| `pending` or `held` | `current` = `to` | A switch in progress; nothing to fix. |
| any state | `current` is neither `from` nor `to` | Someone moved `current` by hand. **Report, do not repair:** `status` prints `inconsistent`, no pointer or record is written, and readers treat a `pending` or `held` record as unconfirmed. |

**Launcher promotion is outside the reconcile table.** The table decides only the record and the
pointers. Promotion (step 3 of `confirm`, and the `confirmed` row's retry) is a separate step after
`confirmed` is written: it never changes the record or a pointer, and a promotion that is skipped
or fails leaves the old launcher in place, running, until a later `confirm` (or `reconcile` of
the `confirmed` row, per nonce) promotes again. No row of the table waits on it.

A `rolled-back` or `confirmed` record whose `current` is neither `from` nor `to` is in the
"neither" row too: that row wins over the `rolled-back` and `confirmed` rows, so nothing points
`current` back over a hand-made change.

**Unwritable state.** Applies to an **unconfirmed** switch only (`pending` or `held`). If
`switch.json` cannot be written (disk full, read-only), the launcher flips `current` to `from` when
`from` is sealed and runs it, logging the reason; otherwise it runs `current`. It never flips
while the switch is `held` with reason `rollback-refused`, because `from` cannot read the config.
The record then still says `pending` or `held` with `current` = `from`, which reconcile reads as
`aborted` when `attempt.n` = 0 (third row) and as `unrecorded-rollback` otherwise (fourth row).

### Unreadable record: fail closed

A `switch.json` that does not parse, is not an object, or has a `format` this reader does not know
is **unreadable**, and an unreadable record is treated as an unconfirmed switch:

- the config freeze and the fleet guard treat it like `pending` (host-partition writes and new
  fleet keys are refused);
- a new `switch` refuses;
- `status` says the record is unreadable and prints the recovery: check which release `current`
  names, then move `switch.json` aside (for example to `switch.json.bad`) to mean "no switch", or
  run `$BH_HOME/launcher/bh-host-launch reconcile` once `launcher-restore` has put a launcher
  there that understands the format. Those are the only two ways out: `confirm` (like every other
  write subcommand) refuses an unreadable record, so it cannot be the repair;
- the launcher runs `current` and does not roll back, with the same capped exponential backoff it
  uses outside a switch.

Nothing repairs an unreadable record automatically. A **missing** `switch.json` is not unreadable:
it means no switch is in flight.

## `bh-host-launch` subcommands

The pointer primitive is a library module (`crates/beadhive/src/runtime/`) that the launcher
(sub-epic B) reuses, run by hand or by a wrapper as `bh-host-launch <subcommand>`: the shim binary
recognises that name by `argv[0]` (also `bh-host-launch.previous`) before the payload `ENTRIES`
and runs no payload. It reads and writes only the invoking account's `$BH_HOME` (and reads the
HOST config, below), does no HQ, network or catalog I/O, and never runs as root: with an
effective uid of 0 every subcommand but `help` refuses (exit 1). Unix only:
Windows refuses until it has a pointer-file encoding.

| Subcommand | Does |
| --- | --- |
| `status` | Reads the record, the pointers, the releases (sealed or why not), the launcher and `runtime.json`, and reports the reconcile row. **Writes nothing and takes no lock**; when the row needs a repair it says so, and the `bh host runtime status` wrapper runs `reconcile`. |
| `switch <v> [--rollout]` | On a frame, see **Frame hosts** below. Refuses an unreadable record or an unconfirmed one (`pending`, `held`), an unsealed `<v>`, a record without `current`, the "neither" row, and a row that needs a repair (run `reconcile` first). `<v>` already `current` is a no-op. Otherwise the write order above, with `gate_s` from `runtime.json`; with no `current` and no record, the first pointer. |
| `rollback [--reason R] [--rollout]` | On a frame it needs `--rollout` (**Frame hosts** below). `pending` or `held` with `current` = `to` only, `from` sealed. Takes `switch.lock` to decide, **releases it**, runs `from`'s `bh config validate` (below), takes it again and writes only if `state`, `nonce` and `current` are unchanged: `rolled-back` with reason `R` (default `operator-rollback`; never `gate-timeout`, `rollback-refused`, `aborted` or `unrecorded-rollback`), then `current` := `from`. A `confirmed` switch is not rolled back: switch to `previous` instead. |
| `confirm` | `pending` or `held` (any reason) with `current` = `to`: the four steps of the write order. |
| `ready <ready\|load-inconclusive> --nonce N --attempt A` | The daemon's report for its attempt ([The ready report](#the-ready-report)): sets `attempt.ready`, compare-and-set on the nonce **and** the attempt. A record with another nonce, another open attempt, a state other than `pending` or `held`, or no record is stale: exit 3, nothing written. Attempt 0 (no launcher opened one), a value other than the two, an unreadable record and a row other than `in-progress` are refused (exit 1). The same value again is a no-op. |
| `hold [--reason R]` | `pending` → `held` with `R` (`gate-timeout`, the default, or `rollback-refused`) and `held_since` = now. `held`, `gate-timeout` → `held`, `rollback-refused` keeps `held_since` (the switch never left `held`). The same reason again is a no-op; `rollback-refused` → `gate-timeout` is refused (terminal until the operator acts). |
| `prune [--dry-run] [--reference-release V]...` | Refuses an unreadable or unconfirmed record, and a `current` or `previous` that exists but is not a `releases/<v>` link (it could name any release). Keeps `current`, `previous`, an unconfirmed `from`/`to`, every `--reference-release` and the newest `keep` of the rest, **newest by PEP 440 version order**; skips unsealed directories (and sealed ones with a `<v>.installing` marker) and any whose `.inuse` exclusive lock is taken. It deletes the seal first, then the directory, so a crash leaves an unsealed directory that the next install starts over. |
| `reconcile` | Applies the reconcile table under `switch.lock`, then the `confirmed` row's promotion. An unreadable record and the "neither" row are refused (exit 1) and nothing is written. |
| (none), or `-- <args>...` | The launcher's start mode, the daemon unit's program: [The launcher](#the-launcher). Its exit status is the daemon's. |

**Compare-and-set from a caller.** `switch`, `rollback`, `confirm` and `hold` take `--nonce N` and
`--state S`: the record must still have that nonce and state, or nothing is written and the exit
code is 3. Without them the subcommand decides on what it reads under the lock.

**Exit codes**, which wrappers branch on: 0 done or nothing to do; 1 refused, nothing written
(including an unreadable record and the "neither" row); 2 usage; 3 compare-and-set conflict; 4
rollback refused by the config check (the switch is now `held`, `rollback-refused`); 5 a frame
host (the operation belongs to the rollout flow); 74 a file operation failed. A file error names
the file it was about (`…/switch.json.new: Is a directory (os error 21)`). The start mode has none
of these: it exits as the daemon did, or 69 when there is nothing to run. Every subcommand
takes `--json` for a machine-readable result on stdout; a `rollback`'s child output goes to
stderr.

**The rollback-target check** is `releases/<from>/bin/bh config validate`, the one subprocess,
bounded by `--check-timeout` (default 120 s; past it the child is killed). Its exit code reads as
the ADR's Decision 13 contract: 0 passes; 1 refuses **only from a release that has the
contract**; 75, any other non-zero, a signal, a timeout or a failure to start is inconclusive and
the rollback proceeds with a warning. The first release with the contract is **0.45.0**, the
release that ships sub-epic B with `bh config validate`'s exit codes (`bh-z2526a`): a constant in
the crate (`CONTRACT_SINCE`, `check.rs`) mirrored in Python (`host_runtime_stage.py`) and held
equal by a test. A `from` older than 0.45.0 (by PEP 440 order, so `0.45.0rc1` too) cannot tell a
load failure from a schema refusal, so its exit 1 stays inconclusive.

**Frame hosts.** On a host with a frame grant, `switch` and `rollback` move the pointer only in a
declared rollout (`bh-dvcc4f.5`). A frame's **first pointer** (no `current`, no record) is
admitted when `releases/<v>`'s seal says `artifact_verified: true`, with or without `--rollout`;
from an unverified or unsealed release it refuses (exit 5), with `--rollout` too. Every other
`switch`, and every `rollback`, needs `--rollout` and refuses (exit 5) without it. `--rollout`
declares the caller a rollout; it is not an authority (the check reads local files only), so it
stops accidental hand switches and secures nothing. Only `switch` and `rollback` take it (for any
other subcommand it is a usage error, exit 2). The `bh host runtime switch` and `rollback`
wrappers and the daemon's gate never pass it, and the launcher's start mode never sets it, so its
crash-loop rollback still refuses on a frame. Until `bh host runtime rollout run` exists, the
operator passes it by hand
([runbook](runbooks/adopt-release-pointer.md#83-a-later-switch-the-manual---rollout-path)). With
no HQ I/O, the grant is recognised by its local enrolment marker: a non-empty `host.frame_id` in the
HOST config (`$BH_CONFIG`, else `$BH_HOME/config.yaml`), the marker the payload's own
`beadhive.host.frame_binding` reads. A HOST config that exists but cannot be read counts as a
frame (fail closed). `prune` must keep the grant's reference release, which only HQ knows, so on
a frame it refuses unless the caller (the `bh host runtime prune` wrapper, which reads the grant)
passes it with `--reference-release`. `status`, `confirm`, `hold` and `reconcile` run on a frame;
the launcher bootstrap never does.

## The launcher

`$BH_HOME/launcher/bh-host-launch` with no subcommand (or `--` followed by arguments for the
daemon) is the daemon unit's program (`adopt` writes the unit; [Adoption](#adoption)). It runs the
daemon of a release, `releases/<v>/bin/bh-host-daemon`, never a payload of its own, and takes
that release's `.inuse` shared, kept across the `exec` or the spawn.

**On every start**, in one critical section under `switch.lock`, it applies the reconcile table
(as `reconcile` does) and then the start rules:

1. **Not unconfirmed** (no record, `confirmed`, `rolled-back`, or a row whose repair could not be
   written): `exec` the daemon of the release `current` names. An unreadable record and the
   "neither `from` nor `to`" row also run `current`, and never roll back. With no `current` there
   is nothing to run: exit 69.
2. **Unconfirmed and `failures >= max_failures`**: roll back with reason `crash-loop` (at start
   the kind of the counted failures is not on record) and run `from`, unless the switch is `held`
   with `rollback-refused` (below).
3. **Otherwise** open attempt `n + 1` (`attempt.ready` cleared to `null`), release the lock, and
   run `to`'s daemon as a **child**: stop signals (TERM, INT, HUP, QUIT) sent to the launcher are
   forwarded to it, and the launcher stays its parent until it exits, then exits with its status.

`switch.lock` is held only to decide and write: it is released before any `exec`, spawn, config
check or wait, and its descriptor is close-on-exec, so no child inherits it.

**Counting.** An exit is **planned**, and not counted, only if the launcher itself received a stop
signal, or the child exited 0 **and** the record's `state` or `nonce` changed since the attempt
opened. Everything else adds one to `failures`, under the lock and only while the record still has
the attempt's nonce, is still unconfirmed and not `rollback-refused`, and `current` is `to`: a
non-zero exit, a signal the launcher did not receive, an exit 0 with no transition, a daemon that
could not start, and a hang. Nothing is counted once the switch leaves `pending` or `held`.

**Hangs**, timed on the launcher's monotonic clock from the attempt's own start (an NTP step can
neither fire nor suppress them); the launcher looks every `launcher.poll_s` (1 s):

- **Ready timeout**: `attempt.ready` is still `null` `ready_timeout_s` after the child started.
  `load-inconclusive` is exempt from this timeout: a config load failure during a switch holds
  the gate instead (ADR Decision 13), and the attempt continues to `ready` once the load succeeds.
- **Liveness**: once the daemon has reported `ready` **or `load-inconclusive`** (a daemon that
  cannot load its config stays up and keeps refreshing its control record, ADR Decision 5), its
  control record (`$BH_HOME/run/host-daemon/daemon-*.json` whose `pid` is the child's) does not
  change, in modification time or size, for `ready_timeout_s`. A child whose control record the
  launcher cannot find is not judged by liveness.

A hung child is sent TERM, then KILL `launcher.stop_grace_s` (10 s) later if it is still running,
and the attempt counts as a hang.

Both signals come from the daemon ([The health gate](#the-health-gate)): it reports `ready` or
`load-inconclusive` through `bh-host-launch ready` (Python never writes `switch.json`), and it
rewrites its control record every quarter of `ready_timeout_s` (at most 30 s), in every mode,
`load-inconclusive` included.

The failure that reaches `max_failures` rolls back at once, through the same code as `rollback`
(decide, `from`'s `bh config validate` bounded by 120 s with the lock released, then
compare-and-set write), with reason `startup-hang` for a hang and `crash-loop` otherwise; the next
decision then runs `from`.

**`rollback-refused` is terminal** until the operator acts. While the switch is `held` with that
reason the launcher opens no attempt, counts nothing, runs no check and tries no rollback, so the
record is not written at all. It runs `to`'s daemon as its child; after each unplanned exit it
waits a capped exponential backoff (`launcher.backoff_s`, 2 s, doubling, at most
`launcher.backoff_max_s`, 300 s) **inside the one launcher process** for as long as the hold
lasts (the cycles do not count against the launcher's guard on a record that keeps changing), and
then decides again, so a supervisor that restarts on every exit (launchd `KeepAlive: true`) never
sees a hot loop. A stop signal ends it: with exit 0 during a wait, or as the daemon ended when the
stop reached a running one (128 + the signal), never with an earlier crash's code. An operator's
`confirm` or `rollback` (a transition) is picked up at once, with no backoff.

**Unwritable state.** When the record cannot be written while the switch is unconfirmed (opening
an attempt, counting a failure, or recording a rollback), the launcher runs `from`'s check if it
has not run yet, and, unless it refuses, flips `current` to a sealed `from` with no record and runs
it; the next start's reconcile records `aborted` or `unrecorded-rollback`. A refusal, an unsealed
`from`, a `rollback-refused` hold, or a flip that fails too runs `current` as it is.

On a frame the launcher counts as on any host, but its `rollback` refuses there (the start mode
never declares a rollout; the switch belongs to the rollout flow), so it runs `current` instead;
frames adopt the launcher only from a release sealed `artifact_verified: true`, which needs
per-artifact catalog rows.

**Outside a switch** (rule 1, an unreadable record, the "neither" row, and every other "run
`current`") the launcher `exec`s and is not the daemon's parent, so it sees a crash loop only as
the supervisor starting it again and again; it backs off before the `exec`
([below](#crash-loop-backoff-outside-a-switch)). Known limits: a stop signal that arrives between
the launcher's last check and the `exec` is swallowed by the launcher's own signal-hook handler and
forwarded to nobody (no child is watched yet), and the `exec`ed daemon never sees it, so it is lost
until the supervisor escalates (systemd sends SIGKILL after `TimeoutStopSec`); and a launcher
killed with SIGKILL leaves its child running (no parent-death signal: the crate forbids `unsafe`,
which setting it needs).

### Crash-loop backoff outside a switch

A confirmed release that crash-loops is an incident, not a bad switch (ADR Decision 5, "Outside a
switch", and its 2026-12-06 amendment): the launcher never rolls it back, and the supervisor keeps
restarting it (systemd `Restart=always`, launchd `KeepAlive: true`). So that this is never a hot
loop, every `exec` passes a backoff first, **on systemd and launchd alike**, driven by the **start
history**, `$BH_HOME/start-history.json`. With the default cap, systemd's start limit
(`StartLimitBurst`) practically never trips: the unit stays active, slowly retrying, and `status`'s
`crash_loop` is the signal to act on. A slow backoff beats a dead unit, which would need an
operator to start it again even after the cause (a full disk, a missing dependency) is gone.

1. The launcher reads the history. An absent file is empty; a file that cannot be opened or does
   not match the schema is **read as empty, logged, and rewritten**; it never blocks the `exec`.
2. If the history records a wait (`backoff_until_unix` is set) for the same release and nonce,
   the start that wrote it was stopped or killed before its `exec`: no run happened, so nothing is
   counted or reset, and the launcher **resumes the rest of that wait** (none if it is over).
   Otherwise, the run since the history's last `exec` was a **quick exit** if it lasted less than
   `launcher.burst_window_s` (60 s) of wall time, and the history is about the same run: the same
   `release` (`current`'s) and the same switch `nonce`. Otherwise, after a run past the window, a
   **new switch** (another nonce) or another release, the history **starts over** at 0. A wall
   clock that stepped back counts as no time.
3. From `launcher.burst_threshold` (3) quick exits in a row the daemon is **`crash-looping`**: the
   launcher logs it, records the wait (`backoff_until_unix`) and waits `launcher.burst_backoff_s`
   (2 s) doubling with each further quick exit, at most `launcher.burst_backoff_max_s` (300 s), on
   its monotonic clock, looking for a stop every `launcher.poll_s`. A stop signal during the wait
   ends the launcher with exit 0 and runs nothing.
4. **After a wait it decides again**: reconcile and the start rules run afresh, because a switch,
   a rollback or a moved `current` may have landed during the wait. A new switch then opens a rule-3
   attempt; another release or nonce starts a new history (no second wait); the same release and
   nonce `exec` as decided, with no second wait.
5. It records the `exec` (`last_exec_unix`: the start's wall time plus the monotonic time waited)
   and `exec`s. A history that cannot be written is logged and the `exec` goes ahead.

The wait is not part of a run (the history measures from the `exec`), so the backoff keeps
doubling to its cap under a supervisor that restarts at once, and drops back to nothing once a run
lasts past the window. Rule 3's attempts never touch the history: an unconfirmed release is
supervised as a child and counted in `switch.json` instead.

`bh host runtime status` (`bh-host-launch status`) reports it under `crash_loop`: `history`
(`absent`, `ok` or `unreadable`, with `unreadable_because`), `crash_looping`, `quick_exits`,
`last_exec` and `backoff_until` (timestamps). It is `crash_looping` while the history is about
`current`'s release under the record's nonce, has at least `launcher.burst_threshold` quick
exits, and the launcher is waiting or the latest run is younger than the window. `status` only
reads the file, and so does the daemon, which raises the `crash-looping` alert from the same rule
([Runtime alerts](#runtime-alerts)).

`start-history.json` (format 1, schema `start-history-v1.schema.json`) is replaced whole through
`start-history.json.new` (temporary, flush, rename, directory flush), only by the launcher's start
mode, holding `switch.lock` for each write (so two launchers never share the temporary) and never
across the wait. **Python never writes
`start-history.json`.** Readers ignore unknown keys.

| Field | Type | Meaning |
| --- | --- | --- |
| `format` | `1` | Any other number reads as empty. |
| `release` | version or `null` | The release `current` named when the launcher ran it; `null` when `current` was not a `releases/<v>` link. |
| `nonce` | 32 lowercase hex digits or `null` | `switch.json`'s nonce at that start; `null` without a readable record. |
| `last_exec_unix` | integer, at least 0 | Wall-clock seconds since the epoch of the last `exec`. |
| `quick_exits` | integer, at least 0 | Runs in a row, ending with the one before that `exec`, shorter than `launcher.burst_window_s`. |
| `backoff_until_unix` | integer or `null` | While the launcher waits before an `exec`, when the wait ends; `null` otherwise. |

### The health gate

The host daemon judges a switch while it is unconfirmed and the daemon runs its `to`: the record,
read through the reconcile rule under `switch.lock`, is `pending` or `held` in the `in-progress`
row, and the daemon's own environment is `releases/<to>` (`beadhive.host_runtime_gate`). Every
change it makes is a `bh-host-launch` subprocess carrying `--nonce` and `--state` (and
`--attempt` for `ready`) from the record it decided on, so a launcher that rolled back, counted or
opened a new attempt meanwhile wins, and the gate reads again (exit 3). It looks every 5 s.

**Pass** needs all of:

1. the daemon reached ready (its application started and published readiness);
2. one conformance run of `to` no worse than `from`'s last cached run. The conformance job's cache
   (`$BH_HOME/heartbeat/conformance.json`, which records the measuring release) must hold a run of
   `to` measured after `started_at`, in which no check that passed in `from`'s last run (seen by
   the daemon at start, or later before the cache moved on) fails. A check that already failed on
   `from` does not count against `to`. A failing check with no run of `from` to compare it with is
   inconclusive, never a failure. A host where no conformance job runs has no run of `to`, so its
   gate stays inconclusive and holds at `gate_s` for the operator's `confirm`;
3. on a frame only, one beat carrying `to` accepted by HQ. Until the daemon sends beats itself
   (`bh-nnh6f9`, deferred) the beat units keep no record of HQ's verdict, so a frame's gate stays
   inconclusive and holds, and its rollback is refused (no `--rollout`), so the operator ends
   each frame switch: `confirm`, or `rollback --rollout`
   ([Frame hosts](#bh-host-launch-subcommands)).

**Fail** rolls back (`bh-host-launch rollback`, so `from`'s `bh config validate` runs first), and
only on an explicit verdict: HQ refusing the beat (`AdmissionRefused`, or a refusal code other than
`no_current_beat`), reason `hq-refused`; or a conformance regression, reason
`conformance-regression`. Crashes and hangs are the launcher's (`crash-loop`, `startup-hang`).
After its own rollback the daemon drains gracefully and **exits 75** (`EX_TEMPFAIL`): a real exit
code, not death by a signal. The launcher, its parent during the attempt, does not count that exit
(the record is `rolled-back` by then) and ends with the same status 75; it does not start `from`
itself. Starting `from` is the supervisor's job, so **the adopted unit must restart
unconditionally: systemd `Restart=always`, launchd `KeepAlive: true`** (ADR Decision 4). A daemon
that is not under the launcher ends with 75 too. A rollback the check refuses leaves the switch
`held`, `rollback-refused` (exit 4); the gate then decides nothing more until the operator acts. A
rollback `bh-host-launch` refuses outright (exit 1, or 5 on a frame) is not retried: the failure
then only holds at `gate_s`. A transient failure (74, a timeout, a launcher that could not be run)
is retried at the next look. A failing call is logged as a warning once, and again only when its
exit code or output changes or 5 minutes have passed.

**Inconclusive** is everything else, and it only holds: no evidence yet, HQ unreachable, a
transport error, a timeout, any 5xx, a config load failure. When `gate_s` has passed since
`started_at` with the gate still inconclusive, the daemon writes `hold` (reason `gate-timeout`). A
`held` switch whose evidence later passes is confirmed (`--state held`), and one that later fails
is rolled back; an inconclusive look at a `held` switch writes nothing. **An HQ outage of any
length, longer than the 30 s config snapshot included, therefore ends `held` at `gate_s`, never
`rolled-back`.** No release is blamed for something HQ did.

**The elected-tenure cache changes how the daemon starts during an outage, not the gate.** On a
SQL-HQ host with the [elected-tenure cache](HQ.md#tenure-cache) on (`hq.tenure_cache`), a daemon
that starts while HQ is unreachable can load its config from the cached record (within tenure,
the cache's offline rule), so it reaches ready and reports `ready`, not `load-inconclusive`
(below). The gate still has no pass: a non-frame host runs no conformance job, so there is no run
of `to` and it holds at `gate_s` as above; on a frame the beat leg stays inconclusive. Whether a
frame's gate should treat a cache-served outage differently is tracked on `bh-nnh6f9`; nothing
here changes the gate's rule.

**Blind spot: a broken HQ client.** A release whose own HQ client is broken (it cannot reach or
talk to a healthy HQ) looks exactly like an HQ outage from inside the daemon. It is held at
`gate_s` (a frame stays parked), never rolled back automatically; the operator decides with
`confirm` or `rollback`. That is the price of never blaming a release for HQ.

#### The ready report

The launcher starts an attempt's daemon with `BH_HOST_LAUNCH_NONCE` (the record's nonce) and
`BH_HOST_LAUNCH_ATTEMPT` (`attempt.n`) in its environment, and removes both from every other daemon
it runs (the `exec` outside a switch, the `rollback-refused` hold). The daemon reports with
`bh-host-launch ready <value> --nonce N --attempt A` **only for that attempt of that switch**, and
only while it is still the open one, once per value: `ready` the moment its application publishes
readiness (a listener on the runtime, not the gate's next look), `load-inconclusive` at its first
look while it cannot load its config (below). A daemon without the two variables (started by hand,
or `exec`'d outside a switch) reports nothing, and so does one whose attempt is no longer the open
one: a daemon left over from an earlier attempt (its launcher killed with SIGKILL) can never report
for the new child and hide that child's ready timeout. The report changes neither `state` nor
`nonce`, so the launcher never mistakes it for a transition.

#### A config load failure during a switch (`load-inconclusive`)

Outside a switch, a daemon that cannot load its config fails startup, as before. During an
unconfirmed switch whose `to` it runs, a **load** failure (HQ or SQL unreachable, a transport
error, file I/O: the failures `bh config validate` reports as 75) does not end it. An HQ outage
is only a load failure when the config load actually fails: with the elected-tenure cache on, a
load the cache serves from its record within tenure succeeds, and the daemon starts as ready
([above](#the-health-gate)); the hold applies with the cache off, on `hq.route: api`, with no
current record, or once the cache can no longer serve. The daemon:

- runs on the **HOST layer only**: `host.daemon` from the host config file (`$BH_CONFIG`, else
  `$BH_HOME/config.yaml`), with no fleet layer and no HQ. Its listener, TLS and network admission
  come from there; a host section that does not validate on its own, or a host file that cannot
  be read, still fails startup;
- serves `/health` with `ready: false` and refuses every other route (503, error code
  `daemon_not_ready`, not `daemon_draining`): no product routes, components or loops;
- reports `load-inconclusive`, keeps refreshing its control record, and runs the gate, which sees
  it not ready, so it can only hold at `gate_s` or roll back on an explicit verdict;
- retries the full load every 10 s. When the load succeeds, the same process leaves the hold and
  starts the full daemon (same pid and control record, its listener updated if the loaded config
  moved it), which then reaches ready and reports `ready`. A **schema refusal**, on a retry or at
  start, ends the daemon with an error, and the launcher counts it.

#### The control record refresh

The daemon rewrites its control record (`$BH_HOME/run/host-daemon/daemon-*.json`: unchanged
content, a fresh temporary and a rename, recreated if removed) every
`min(30, ready_timeout_s / 4)` seconds, reading `ready_timeout_s` from `runtime.json` each time,
in every mode and whether or not a switch is in flight. The launcher's liveness rule reads its
modification time and size. The refresh is the first component to start (the earliest startup
phase), and the daemon also refreshes once when it leaves the `load-inconclusive` hold, before the
full daemon starts. One gap remains: while the full daemon's other components start, after the
first refresh, the next one comes a refresh period later. So **`ready_timeout_s` must exceed the
full daemon's startup time** (its components' startup plus a refresh period); the default 120 s
leaves ample room.

### Runtime alerts

The daemon raises an **alert** for a condition the operator must act on. An alert changes
nothing: no switch state (the gate's only writes stay `bh-host-launch` subcommands), no pointer,
nothing under `$BH_HOME` but the daemon's own control record. Each alert is logged once when it is
raised, at error or warning level (the daemon's log is its operator notification path), and once
when it clears. The alerts:

| Code | Severity | Raised when | Clears when |
| --- | --- | --- | --- |
| `held-max` | error | The switch has been `held` (reason `gate-timeout` or `rollback-refused`) for more than `held_max` seconds (`runtime.json`, read at each look), measured from `held_since`. The health gate raises it, so the daemon that runs `to` does. | The switch is confirmed, rolled back or replaced (another nonce). |
| `crash-looping` | error | The start history says the daemon of `current`'s release is crash-looping outside a switch ([above](#crash-loop-backoff-outside-a-switch); the same rule as `status`'s `crash_loop`). Read at start and at every control-record refresh. | A reading says it is not (the run outlasted `launcher.burst_window_s`). |
| `sync-loop-unavailable` | warning | `hive.sync` auto-push or auto-pull is on for a registered hive (or that cannot be told), but the sync loop could not be built. | The daemon restarts and builds it. |
| `tenure-loop-unavailable` | warning | The loaded config turns the elected-tenure cache on for a SQL-HQ host (or that cannot be told), but its refresher could not be built. | The daemon restarts and builds it. |

`held-max` is raised **once per held episode**: an episode is one `nonce` and `held_since`, so a
`gate-timeout` that becomes `rollback-refused` (the launcher carries `held_since` over) stays the
same episode, with its reason updated and nothing raised again (a restarted daemon starts with
no alerts, so it raises an ongoing episode once more). A loop that cannot be built is
logged whether or not it was configured; the daemon decides `hive.sync` from the config it
already loaded, with no second load.

**Where they show.** `/health` carries an additive `runtime` member: `alerts` (each `code`,
`severity` and `since`, never the wording, which names releases) and `crashLoop` (`history`,
`crashLooping`, `quickExits`, `backoffUntil`; `crashLooping` is `null`, unknown, when the history
or the pointers cannot be read, and an unknown never fails health). The control record carries the
same under `runtime` (`alerts` with their `message`, and `crash_loop`), beside its authenticated
fields: advisory and outside the record's HMAC, so a reader of another release still verifies
it. A change of alerts is written to the record at once. `bh host runtime status` shows a `held`
switch's `held` (`since`, `reason`, `for_s`, `held_max`, `past_held_max`) and, past `held_max`, an
`ALERT` line; it computes this from the record and `runtime.json` itself, with the same rule.

The daemon **only reads** `start-history.json`, never writes it: a file that does not match the
schema is reported as `unreadable` (the launcher rewrites it at its next start).

### The config freeze

While `switch.json`, read through the reconcile rule under `switch.lock`, is `pending` or `held`
(or unreadable: fail closed), `bh config set` and `bh config unset` of the **host** partition
refuse, write nothing and say which switch to finish: `from` must still be able to read the host
config for a rollback. The fleet partition is the fleet reader guard's (ADR Decision 12). There is
no native `config set`/`unset` yet; the native M3 versions must apply the same rule when they land.

**The fleet guard's rule.** `fleet_reader_guard` refuses a new fleet key (`bh config set --scope
fleet`) while any frame's switch is `pending` or `held`, read through the same reconcile rule. The
refusal names the frame (its enrolled id, else the hostname), its exits (`confirm`, `rollback`; for
an inconsistent or unrepaired-aborted row, that row's recovery instead) and the
`BH_FLEET_READER_GUARD=warn` escape. One held frame freezes new-key publishing fleet-wide. Today it
reads this host's own `switch.json`; other frames' rollout reports are read when the rollout record
lands. A manual switch on another host is invisible to the guard. The freeze also covers a value-floored
change (`hq.admission_policy: open` over an existing `manual`, `fleet_reader_guard.VALUE_MIN_READER`),
not only a new key. The `UNRECORDED_ROLLBACK` row (an attempt opened and `current` went back to
`from` with no rollback recorded) has its own explanation, still pointing at `reconcile`.

**Fleet config writers (bh-q2tud6).** Only `bh config set` (fleet scope, and `hives.<id>.<key>`)
called the guard. Each other writer, audited:

- `config_edit.set_hive_value` (`config_edit.py:387`): reached only from `config.set_value` for
  `hives.<id>.<key>`, i.e. through `bh config set`, which has already passed the guard.
- `config_edit.set_hive_feature_flag` (`config_edit.py:514`): its callers `bh hive enable/disable`
  (`cli.py`) write `config.save(load_host())`, the host partition, never the fleet document.
- `fleet_roster.py` (`save`/`remove`, :113/:139): publish `hosts/<id>.yaml` manifest documents,
  not `config.yaml` keys; the content is `HostManifest.model_dump`, a different schema from the
  config schema the guard floors.
- `host_provision.py` ~:367 (`_step_git_workspace_update`): takes the fleet write transaction only
  to pin the revision it reads; it writes nothing to the fleet document. `host_provision.py:467`
  sets `hq.remote` at host scope.
- `registry.py` `register`/`unregister`/`set_local_only` (~:922): write `managed_repos[]` entries
  with the keys `provider org repo prefix kind upstream furnish contribution`, which v0.44.4
  already has, plus `project_id`, which it does **not** (0.45.0; `KEY_MIN_READER["project_id"]`).
  `bh hive add` and `bh hive onboard` now route a new `project_id` through the guard
  (`fleet_reader_guard.guard_new_project_id`) before `register` writes the fleet document.
  `set_local_only` only adds or deletes `local_only`, which has its own floor
  (`local_only_rollout.refusal`, called by `hive_local_only` before it writes) and is a removal on
  clear.
- `config_split_migration.py` ~:155 (`bh config split`): moves host-file leaves into the fleet
  document, which can introduce a key or value, so it now runs each moved key through the guard
  before the first write, walking `managed_repos[]` entries so `project_id`, `hive.*` and any other
  floored key or value inside an entry is checked (a dry run is not guarded: it writes nothing).
  `bh config set managed_repos '[...]' --json --scope fleet` walks entries the same way.
**The one exception is `held`, `rollback-refused`.** Then a host-partition write is allowed only
if `releases/<from>/bin/bh config validate` exits **0** on the resulting config: the candidate is
written to a temporary file beside the host config, checked with `BH_CONFIG` naming it (bounded by
120 s), and removed. Any other exit (1, 75, 70), a signal, a timeout or an unsealed `from` refuses,
and nothing is written. That is the way out of `rollback-refused`: fix the host config until
`from` accepts it, then `bh host runtime rollback`. A hand edit of the host config also works, and
`rollback` checks it itself.

### `launcher-restore`

`bh host runtime launcher-restore` (Python, so it works when the launcher cannot start) holds
`switch.lock`, copies `launcher/bh-host-launch.previous` over `launcher/bh-host-launch` (a fresh
`bh-host-launch.new`, flushed, renamed), keeps `.previous`, and, only when the record is
`confirmed`, writes its nonce into `launcher/promoted` the same way (see Promotion above for why a
`pending` or `held` switch's nonce is never written). With no record or an unreadable one it
writes no marker. It refuses, writing nothing, when there is no `.previous` regular file,
`launcher/` is not a real directory, or `switch.lock` stays held for 30 s. It writes nothing
outside `launcher/`, except creating the empty `switch.lock` if no writer has yet.

## Bootstrap a host

> Transitional: this is the path while the Python payload is still carried inside the Rust
> release. The commands are those of the
> [adopt runbook](runbooks/adopt-release-pointer.md) and its
> [rehearsal](runbooks/release-pointer-rehearsal-2026-12.md); read the runbook for the markers,
> refusals, the frame path and rollback.

A long-running host (daemon, frame) goes from any front door to the release pointer in five
steps. Run them as the account that owns `$BH_HOME`, on the host.

1. **Install the standalone `bh`** (standalone channel). Any one front door; each puts the same
   Rust `bh` on the host, and only `bh`:

   ```sh
   sh beadhive-installer.sh                      # installer; verify it first, see ONBOARDING
   brew install beadhive/tap/beadhive            # Homebrew
   cargo binstall --git https://github.com/beadhive/beadhive beadhive
   ```

   The steps to verify the installer are in [ONBOARDING, Phase 2](ONBOARDING.md#phase-2--install-bh).
2. **Pass setup** (any channel). Every `bh host` verb except `host provision` refuses until the
   cached setup gate is green, so a blank host fails `stage` with "`bh host` requires setup".
   The standalone `bh` ships none of the tools it drives; put `bd` (a released 1.3.x),
   `dolt` (2.7.7), `gh` and `git-workspace` on `PATH`, then run the check:

   ```sh
   bh setup toolchain        # optional: install the pinned toolchain via nix (or install the four yourself)
   bh setup check            # probes the four tools, caches the result; exit 0 once complete
   bh setup show             # reports the cached state: "setup: complete"
   ```

   A scripted or unattended bootstrap runs the same `bh setup check` (it is non-interactive,
   and `--json` gives a structured result); `bh setup guide` is the interactive walk and is not
   needed. `BH_SKIP_SETUP_CHECK=1` bypasses the gate, but it is a debug escape hatch: use it
   only to stage on a host whose tools are provisioned some other way, never as the normal path.
3. **Stage a release** (standalone channel, then wheel channel). The standalone `bh` has no
   Python of its own; on first run it fetches the Python payload for its version with `uv`. That
   needs `uv` 0.12.1 or newer, or the pinned `uv` the first run downloads when none is found; see
   the section "The first run and uv (standalone archives)" in `INSTALL.md`. `stage` resolves
   `uv` the same way (`BH_UV`, then a `PATH` one, then the pinned copy, else the download), so a
   host with no `uv` needs no setup first. Then `stage` builds the wheel-channel environment under
   `$BH_HOME/releases/<v>` and seals it:

   ```sh
   bh host runtime stage <version>      # the version `bh --version` prints
   ```

4. **Adopt** (wheel channel from here). Adopt links `<bin>/<name>` to `current` and moves the
   daemon unit onto the launcher (on the factory this is a root drop-in on the system unit; see
   [System unit](#system-unit)). On a non-frame host it needs the operator's decision to trust the
   launcher; a frame adopts only a verified seal:

   ```sh
   bh host runtime adopt --allow-unverified-launcher    # non-frame; plain `adopt` on a frame
   bh host runtime status
   ```

5. **Upgrade, every time** (wheel channel). This is how a long-running host upgrades: not
   `uv tool install`, not a reinstall of a front door, and no sudo after adopt. Stage the target
   after adopt, switch, then confirm once the new daemon is healthy; `rollback` returns an
   unconfirmed switch:

   ```sh
   bh host runtime stage <new-version>
   bh host runtime switch <new-version>
   bh host runtime confirm
   ```

   A frame switches only in a declared rollout; use
   [section 8 of the runbook](runbooks/adopt-release-pointer.md#8-the-factory-a-frame-from-v0497).

**Why the pointer, not the standalone payload directory.** `~/.beadhive/payload/<v>` is built on
the first run of a version, by whichever user runs it, and is fetched with `uv` at that moment.
The pointer's `releases/<v>` is staged ahead of time, sealed (with the artifact's digest) and
switched atomically with a confirm and a rollback, so the daemon runs a version you chose and
checked. After adopt, `current/bin/bh` is the wheel's own shim: a release runs with no `uv` at run
time (staging a release still uses it to build the environment). The standalone payload stays the
right shape for a workstation, not for a host.

### Pinning an exact source revision

Pinning an exact source revision (for example a Fleet handoff's `<fleet-commit>`) is a source
build, not a channel install: use `nix profile add github:beadhive/beadhive/<fleet-commit>#bh`,
which provides `bh`, `bh-host-daemon` and `beadhive-frame-bridge` from the committed `uv.lock`
with the `otel` extra, and runs on NixOS without `programs.nix-ld`. The later runtime catalog
bead `bh-h441d.1` consumes this one package; it owns the broader catalog and deployment work.

## Adoption

`bh host runtime adopt` (Python, `bh-2x5kma`; ADR "Migration from today's layout") moves a host
onto the release pointer, and `bh host runtime unadopt` reverses it. Non-frame hosts only for
now. Each step of `adopt` is idempotent, so running it again repairs a host whose daemon unit an
older binary overwrote.

1. **Refusals, before anything is written.** On a **frame** (`host.frame_id` set; a host config
   that cannot be read counts as one) with a `current`, adopt refuses unless `current`'s seal
   says `artifact_verified: true`, and the refusal names the prerequisite: per-artifact catalog
   rows (`hq_release_artifact`, ADR Decision 10, follow-up D14). A release staged with no
   matching row (older than 0.44.0, no catalog, HQ unreadable at staging) is unverified, so a
   frame refuses it, and `--allow-unverified-launcher` is refused on a frame too. A frame with
   no `current` applies the same check to the seal it stages in step 2. Any host
   refuses an unreadable or unconfirmed (`pending`, `held`) switch and a `current` that is not a
   `releases/<v>` link. Which daemon unit adopt drives ([System unit](#system-unit)) and what
   driving it needs are checked here too: the `systemd --user` manager and linger, or
   non-interactive root (`sudo -n`) for a system unit. A refusal therefore leaves no first
   pointer, launcher or links behind (the 2026-12 rehearsal found the linger refusal only at the
   unit step, after the links).
2. **The release.** `current`'s release when there is one. Otherwise the running version: it is
   staged (a no-op when already sealed) and made the first pointer by `bh-host-launch switch`,
   whose launcher bootstrap installs the launcher (Python never writes `current`). On a frame,
   before that switch, the staged seal must say `artifact_verified: true` and its
   `measured_digest` must equal the digest the frame reports for the running release
   (`release_measurement.installed_release()`, compared without the `sha256:` prefix; ADR
   "Migration from today's layout" step 2, "so no identity changes"); otherwise adopt refuses
   with no `current` made (`bh-dvcc4f.6`). The staged release stays in `releases/`. A seal that
   fails the launcher rule (`artifact_verified: false`) needs `--allow-unverified-launcher`,
   which is recorded in that seal (`allow_unverified_launcher: true`, the one seal rewrite);
   without it adopt refuses before the first pointer exists.
3. **The launcher.** Under `switch.lock`, after re-checking that `current` still names the
   release and no switch is unconfirmed, `launcher/bh-host-launch` is installed from the
   release's `bin/bh` **only when it is absent** (usually the first pointer's bootstrap already
   installed it). An existing launcher is never replaced, so a repair never undoes a
   `launcher-restore`. Adopt writes nothing else in `launcher/` (no `.previous`, no `promoted`
   marker).
4. **Links.** For every entry point the release has, `<bin>/<name>` becomes a link to
   `$BH_HOME/current/bin/<name>`, and every `~/.local/bin/<name>` that exists is re-pointed to
   `<bin>/<name>` (names that do not exist there are not created). Whatever was at either
   path, a real standalone shim included, is moved aside as `<name>.pre-adopt`; adopt refuses
   rather than overwrite an existing `.pre-adopt`.
5. **The daemon unit.** The installed unit is copied to `adopt/units/` (once: a repair keeps the
   first backup), then the unit is rendered to run `$BH_HOME/launcher/bh-host-launch` with
   `BH_UNIT_BIN_DIR` = `<bin>` and an **unconditional restart**: systemd `Restart=always`,
   launchd `KeepAlive: true` (ADR Decision 4). After the health gate's own rollback the daemon
   exits 75 and the launcher may end by `SIGTERM`, which systemd counts as a clean stop, so
   `Restart=on-failure` or launchd `SuccessfulExit: false` would leave the host without a
   daemon. Installing the changed unit restarts the daemon once. Operator-set environment and
   unit content are kept as `bh host daemon install` keeps them. When a system unit already runs
   this `$BH_HOME`'s daemon, adopt writes a root drop-in instead ([System unit](#system-unit)).

Each change outside `releases/` and `launcher/` is written to `adopt/adopt.json` **before** it is
made. A re-run finishes an adopt that stopped half way (a recorded `.pre-adopt` that does not
exist yet means the move never happened, so the original is moved aside now), and `unadopt`
reverses one. Until the unit has been applied once (`applied` in the record), and on every repair
(a record already exists), adopt reloads and restarts the unit even when the file is unchanged,
so an earlier run that wrote the unit and failed before the reload cannot leave the supervisor
on the old definition. A launcher-fronted LaunchAgent drops a kept `Program` key, which would
otherwise win over `ProgramArguments`.

### System unit

A host whose daemon is a **system** unit an operator installed (the factory's
`beadhive-host.service`, `deploy/systemd/`) is adopted through that unit (bh-8vm3zf). A
per-user unit beside it would start a second daemon for the same `$BH_HOME`, which loses the
singleton lock and crash-loops, while the system unit's next restart ran `current` without the
launcher (the 2026-12 rehearsal, finding 1).

- **Detection, by name only.** Adopt reads `/etc/systemd/system/beadhive-host.service` and its
  drop-ins (`beadhive-host.service.d/*.conf`, in name order, its own excluded) the way systemd
  does: the last assignment wins, an empty `Environment=` or `EnvironmentFile=` resets, and an
  `EnvironmentFile=` overrides `Environment=` (only `BH_HOME` is taken from one). A unit whose
  `BH_HOME` names another home is not this host's daemon, and adopt drives the per-user unit as
  before. No other system unit is looked at.
- **Refusals rather than a guess**, before anything is written: the unit exists but adopt cannot
  tell which `BH_HOME` it runs (none set, a systemd specifier such as `%h`, or an environment
  file it cannot read); the unit runs this `BH_HOME` as another account (`User=` absent, so
  root, or not the account running adopt: the release store, `current` and the launcher belong
  to the service account, ADR Decision 4); `sudo -n true` fails (no non-interactive root). A
  repair keeps the kind of unit the first adopt chose: an adoption of a per-user unit refuses
  once a system unit runs this `BH_HOME`, and an adoption of a system unit refuses once it no
  longer does (`unadopt`, then `adopt`).
- **The drop-in.** `beadhive-host.service.d/90-bh-host-runtime.conf` (it sorts after the
  operator's `10-`, `20-` drop-ins) sets `BH_UNIT_BIN_DIR`, resets `ExecStart=` and sets it to
  `$BH_HOME/launcher/bh-host-launch`, and sets `Restart=always`. Everything else in the unit
  (account, `BH_HOME`, credentials and the root `ExecStartPre`, sandboxing, the operator's
  drop-ins) is kept, and the unit file itself is never written. The drop-in is staged in
  `adopt/` and installed with `sudo -n install -D -m 0644`; then `sudo -n systemctl
  daemon-reload` and `sudo -n systemctl try-restart beadhive-host.service`: the one root step
  of the ADR's migration step 3. `try-restart` restarts an active unit and leaves an inactive
  one, so the unit's enabled and running state stays the operator's. On the factory, restarting
  `beadhive-host.service` restarts the Frame Bridge too (`Requires=`, ADR Decision 3).
- **unadopt** removes the drop-in (`sudo -n rm -f`), reloads, removes the drop-in directory when
  adopt created it and it is empty again, puts the links back, and only then `try-restart`s the
  unit once, so it starts on its own `ExecStart` with the pre-adopt links in place. Before it
  writes anything it also checks that the system unit and its own `ExecStart` program still
  exist (refusing, naming them, unless `--force`).
- `bh doctor` checks the drop-in as it checks a per-user unit: missing, no longer running the
  launcher, or no longer `Restart=always`.

**The install verb refuses a launcher-fronted unit.** A daemon unit whose program is named
`bh-host-launch` is launcher-fronted; `bh host daemon install` refuses to overwrite it (exit 1,
nothing written) and points at `adopt` (repair) and `unadopt`. An **older** binary's install verb
cannot know this and overwrites the unit; `bh doctor` then warns that the adopted host's unit no
longer runs the launcher (or no longer restarts unconditionally, or is missing), and `adopt`
repairs it. On launchd, `KeepAlive: true` restarts a job that was merely signalled, so
`bh host daemon stop` boots a launcher-fronted agent out and `start` bootstraps it again before
the kickstart.

**`unadopt`** restores the pre-adopt install **exactly**, and depends on it still being there.
First it checks that the backed-up unit's program and every restored link's target exist; when
any is gone it refuses, naming them, and writes nothing (`--force` restores anyway). A recorded
unit backup that is missing always refuses. Then it restores the daemon unit from its backup
(reloading and restarting it), or removes the unit when there was none before adopt; then puts
every link back (the link adopt made is removed and its `.pre-adopt` renamed over it), removes
`<bin>` if adopt created it and it is empty, restarts the restored unit once more (systemd
`try-restart`, launchd `kickstart -k`) so a program it reaches through a restored link runs the
pre-adopt install, and deletes `adopt/`. With no `adopt.json`, it removes `adopt/` only when it
holds nothing but `adopt.json.*` temporaries (an adopt interrupted before its first record
landed); anything else there, such as `units/` after the record was lost, is kept and unadopt
refuses, naming it. It never renders a plain unit.
A link or unit a human changed since adopt is left as it is and reported. It keeps `current`,
`releases/` and `launcher/`; `adopt` re-adopts. The restored unit is left enabled and running,
whatever its enabled or running state was before adopt (not recorded). When the launcher itself
cannot start, the way out is `launcher-restore`; `unadopt` is the way back to the pre-adopt
install.

`adopt/adopt.json` is read and written only by Python (`beadhive.host_runtime_adopt`):

| Field | Type | Meaning |
| --- | --- | --- |
| `format` | `1` | Any other value is refused by `adopt`, `unadopt` and `bh doctor` (fail closed). |
| `adopted_at` | timestamp | When the first adopt ran. |
| `release` | version | The release adopted (`current`'s at the last adopt). |
| `bin_dir`, `local_bin` | path | `<bin>` and `~/.local/bin` as the first adopt chose them. |
| `created_bin_dir` | boolean | Whether adopt created `<bin>`. |
| `applied` | boolean, optional | Set once the launcher-fronted unit was installed and reloaded; until then every adopt forces the reload. |
| `launcher` | path | The program the unit runs. |
| `unit` | object or `null` | `backend` (`systemd-user`, `launchagent` or `systemd-system`), `path` (for `systemd-system`, adopt's drop-in) and `backup` (`null`: no unit existed before adopt). |
| `unit.system_unit` | unit name, `systemd-system` only | The system unit adopted (`beadhive-host.service`); `unadopt` drives it from this. A `systemd-system` record without a valid service unit name is refused by `adopt`, `unadopt` and `bh doctor`. |
| `unit.created_dir` | boolean, `systemd-system` only | Whether adopt created the drop-in directory; `unadopt` removes it again when it is empty. |
| `links` | array | Each link adopt made: `path`, `target`, and `aside` (the `.pre-adopt` path, or `null`). |

Not done by adopt yet: the ADR's step 4 (retiring the beat, renew and conformance timers for the
in-process evidence loops), because those loops are deferred (`bh-nnh6f9`) and only frames run
the timers; re-rendering dispatch units and the development Frame Bridge unit.

## Operator verbs

`bh host runtime` (sub-epic A, `bh-vukgy5`) is the operator surface. All of it acts on the
invoking account's `$BH_HOME` and needs no `sudo`.

| Verb | Does |
| --- | --- |
| `stage <v> [--extra E]... [--wheel W]` | Python. Builds and seals `releases/<v>` (below). |
| `status [--json]` | Reads the state through the Python reader; a record that needs a repair is repaired by `bh-host-launch reconcile` first. Then runs `bh-host-launch status`, which also shows how long a `held` switch has been held and the `held_max` alert ([Runtime alerts](#runtime-alerts)). |
| `switch <v>`, `confirm`, `rollback`, `prune` | Run the `bh-host-launch` subcommand of the same name with the caller's options (`--nonce`, `--state`, `--reason`, `--check-timeout`, `--dry-run`, `--reference-release`, `--json`). `switch` holds host quiet mode while it runs ([below](#quiet-mode-during-adopt-and-switch)). |
| `launcher-restore [--json]` | Python. Puts `launcher/bh-host-launch.previous` back ([above](#launcher-restore)); exit 0 restored, 1 refused. |
| `adopt [--allow-unverified-launcher] [--wheel W] [--json]` | Python. Moves the host onto the pointer ([Adoption](#adoption)) while holding host quiet mode ([below](#quiet-mode-during-adopt-and-switch)); exit 0 adopted (or repaired), 1 refused. |
| `unadopt [--force] [--json]` | Python. Restores the pre-adopt unit and links exactly; refuses when the pre-adopt install is incomplete unless `--force`; exit 0 done or nothing to do, 1 refused. |

The five wrappers decide nothing and write nothing (apart from the quiet-mode state file that
`switch` holds for its duration, [below](#quiet-mode-during-adopt-and-switch)): they find the
program by the bootstrap rule
above (the launcher, else once the `bin/bh` of `current`'s release or of the switch target),
run it with stdio inherited, and exit with its code. The fallback runs only a **sealed**
release. With nothing to run, `switch`, `confirm`, `rollback` and `prune` refuse (exit 1);
`status` prints what the reader sees and exits 0.
On a frame, `prune` needs the grant's reference release; no local copy of the grant exists, so
the operator passes it with `--reference-release` and the native side refuses without it. The
wrappers are deleted when the native-ownership table (`bh-fplzbl`) routes these operations to the
native front door (Rust ADR A13); until then the catalog marks every `bh host runtime` operation
`privileged`, so the native front door delegates them.

### Quiet mode during adopt and switch

Decision (`bh-d1d87j`): `adopt` and `switch` **set** host quiet mode
([WORK.md](WORK.md#quiet-mode)) for their own duration rather than refusing while validation
runs are in flight. While they run, a new `bh work check`, `submit`, `merge` or `finish`, and
`just attest` / `just remote-attest`, refuse with exit 77 and the reason
`host runtime adopt in progress` (or `switch`), set by the verb and its pid. Runs already in
flight are neither waited for nor interrupted; `bh host quiesce status` shows them draining.

- Quiet that was already on when the verb started (the operator's own `bh host quiesce on`) is
  left exactly as it was.
- Quiet the verb set is undone in a `finally`, however the verb ends (done, refused, an
  exception, or the launcher's exit code for `switch`): `$BH_HOME/quiesce.json` is put back
  byte-for-byte as it was, or removed if there was none, so the verb leaves no trace. Only while
  the file still carries the token the verb wrote: an operator's `on` during the verb takes
  ownership, and quiet stays on after it.
- A state file that cannot be written refuses the verb (exit 1) before it changes anything.

Why set rather than refuse: refusing while runs are in flight would make an adopt wait on the
longest gate on the host, and a gate that keeps being started by agents could hold it off
indefinitely, which is the failure that motivated quiet mode. Holding quiet stops new runs at
once; an operator who wants the host drained before the pointer moves runs
`bh host quiesce on`, waits for `status` to say drained, then adopts or switches, and turns
quiet off afterwards.

`stage <v>`, in order, refusing with nothing sealed:

1. `<v>` must be a canonical release version. A sealed `releases/<v>` is a no-op (exit 0) and is
   never removed or rebuilt: a `<v>.installing` marker beside a seal (a stage that died after
   sealing, since the seal is written last) is only removed.
2. Free space under `releases/` must be at least twice the size of the previous release (the one
   `current` names, else the newest sealed one).
3. It takes `<v>.lock` (exclusive, not waited on: a concurrent stage of `<v>` is refused), creates
   `<v>.installing`, and removes an unsealed `releases/<v>` left by an interrupted build. It
   refuses instead, removing nothing, when that version is `current`, `previous` or the switch
   record's `from` or `to`, when `current` or `previous` is not a `releases/<v>` link (it could
   name this directory), when the record is unreadable, when a `.bh-release` exists but does not
   read as a known seal, or when a process holds its `.inuse` (a non-blocking exclusive `flock`
   fails). The leftover is removed here, before the catalog and fetch steps run.
4. The catalog. On a frame, `bh host release-check <v>` must admit it. On an `hq.route: api` host,
   the release catalog must hold exactly one active digest for `<v>`; a catalog that cannot be
   read refuses. Any other host has no catalog: the seal records `catalog_row: null` and staging
   warns that nothing was verified against one.
5. The artifact is this host's **platform wheel** of `<v>` (from PyPI, or `--wheel`); a pure
   wheel is refused, because its `bin/bh` cannot run `bh-host-launch`. Its sha256 must equal any
   digest the catalog holds for that file. Today the catalog holds only the pure wheel's, so the
   platform wheel is unverified and staging warns.
6. `uv venv --python 3.12 releases/<v>`, then `.inuse`, then `uv pip install` of
   `beadhive[<extras>] @ <the wheel>` with `UV_COMPILE_BYTECODE=1`. The extras are the current
   seal's plus any `--extra`. On a non-frame host whose current seal has
   `allow_unverified_launcher: true` (set by `adopt --allow-unverified-launcher`), the new seal
   carries it too, so confirm keeps promoting the launcher; a frame, or a current seal without
   the flag, never gets it. `bh doctor`'s repair advice for an overwritten unit then names
   `--allow-unverified-launcher`, which a repair adopt needs again.
7. The measured digest of the staged `beadhive/` files, computed by the running (current)
   release's code from the staged dist-info's `RECORD`, must equal the catalog row's. Nothing
   staged has run yet.
8. `releases/<v>/bin/bh config validate`, read by the same rule as the rollback-target check: 0
   passes; 1 is a schema refusal, and refuses, only from a release that has the exit-code
   contract (`<v>` at or after `CONTRACT_SINCE`, 0.45.0, one value in Rust `check.rs` and Python
   `host_runtime_stage.py`, held equal by a test). Inconclusive (exit 1 from an older `<v>`, 75,
   a shim refusal such as 70, a signal, a timeout of 120 s) continues with a warning.
9. The seal (mode 0644), atomically, with `artifact_verified` per step 5 (a differing row
   refuses; no row seals `false` with a warning, so staging never fails on a missing row,
   adoption does); then the marker is removed.

A refusal after step 3 removes the tree that stage built, and its marker. `stage` writes only
under `releases/`: never `switch.json`, `current`, `previous` or `launcher/`.

## `runtime.json`

Runtime settings, outside the strict config so no rollback target can refuse them. Every key is
optional and has the default below; an absent or empty file means all defaults; unknown keys are
ignored. Values are read when used, and the switch copies `gate_s` into `switch.json`. Schema:
`runtime-v1.schema.json`.

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `keep` | integer, at least 0 | `3` | Newest releases prune keeps, besides the protected ones. |
| `gate_s` | integer, at least 1 | `600` | Seconds a pending switch may stay inconclusive before it is `held`. |
| `ready_timeout_s` | integer, at least 1 | `120` | Seconds an attempt has to report ready, and the liveness window after. |
| `max_failures` | integer, at least 1 | `3` | Unplanned exits of an unconfirmed release before the launcher rolls back. |
| `held_max` | integer, at least 1 | `3600` | Seconds `held` may last before the daemon raises the `held-max` alert ([Runtime alerts](#runtime-alerts)). Alert only; nothing changes. |
| `frame_evidence.in_process` | boolean | `false` | Run beat, renew and conformance inside the daemon. |
| `rollout.pull` | boolean | `false` | Pull and stage a rollout target from HQ. |
| `rollout.max_unavailable` | integer, at least 1 | `1` | Frames the rollout loop takes out of service at a time. |
| `launcher.poll_s` | integer, at least 1 | `1` | Seconds between the launcher's looks at its child, the switch record and the control record. |
| `launcher.stop_grace_s` | integer, at least 1 | `10` | Seconds a hung child has between TERM and KILL. |
| `launcher.backoff_s` | integer, 1 to 86400 | `2` | First wait after an unplanned exit in the `rollback-refused` hold; doubles each time. |
| `launcher.backoff_max_s` | integer, 1 to 86400 | `300` | Longest wait in the `rollback-refused` hold. |
| `launcher.burst_window_s` | integer, 1 to 86400 | `60` | Outside a switch, a run of the daemon shorter than this after the launcher's `exec` is a quick exit; a longer run starts the start history over. |
| `launcher.burst_threshold` | integer, at least 1 | `3` | Quick exits in a row from which the daemon is `crash-looping` and the launcher waits before each `exec`. |
| `launcher.burst_backoff_s` | integer, 1 to 86400 | `2` | First wait before an `exec` in a crash loop; doubles with each further quick exit. |
| `launcher.burst_backoff_max_s` | integer, 1 to 86400 | `300` | Longest wait before an `exec` in a crash loop. |

`launcher.backoff_s`, `launcher.backoff_max_s`, `launcher.burst_window_s`,
`launcher.burst_backoff_s` and `launcher.burst_backoff_max_s` are at most `86400` (one day); a
larger value is out of range and its default applies, named. The other `launcher.*` keys have no
maximum, and every sum and product the launcher makes of any of them saturates besides, so no
value, `18446744073709551615` (`u64::MAX`) included, can overflow a clock.

A value of the wrong type or out of range is treated as absent for that key (the default applies).
The reader **logs each such value, naming the key, every time it reads the file**, and `status`
reports it; it never blocks a rollback. If the file does not parse, is not a JSON object, or has a
`format` other than `1`, the whole file is ignored the same way (every default applies, logged and
reported, never blocking). Top-level `format` is optional: when present it must be `1`, and
absent means `1`.

## Tests that use this contract

Every operator transition, end to end on a scratch `BH_HOME` with real platform wheels (stage,
adopt, switch, confirm, a forced health-gate rollback, prune, `launcher-restore`, unadopt), is
rehearsed by `scripts/rehearse-release-pointer.sh`; its transcript and findings are in
[the 2026-12 rehearsal](runbooks/release-pointer-rehearsal-2026-12.md).
The step-by-step operator procedure for the factory and xeno-mac (preflight, adopt, verify, first
upgrade, rollback, unadopt) is the [adopt runbook](runbooks/adopt-release-pointer.md).
A frame's adoption and later switches (the first pointer from a verified seal, the digest check,
the system-unit drop-in, `--rollout`, the gate's hold and the start mode's refused crash-loop
rollback) are rehearsed with a fake catalog in
[the frame adoption rehearsal](runbooks/frame-adoption-rehearsal-2026-12.md); its native checks are
the `tests/test_host_runtime_adopt.py` tests that run a built `bh` named by `BH_HOST_LAUNCH_BIN`.

The crash-loop backoff outside a switch (the burst, its cap, the resets, `status`, a corrupt or
unwritable history, a stop during the wait, `u64::MAX` keys) is held by the Rust `launch_tests`
with a fake monotonic and wall clock and no sleeps.

The gate, the ready report, the load-inconclusive hold, the control-record refresh and the freeze
are held by `tests/test_host_runtime_gate.py`, `tests/test_host_daemon_runtime.py` and
`tests/test_host_runtime_freeze.py` (an injected clock and runner, a mock HQ, no sleeps), and the
`ready` writer by the Rust `ready_*` tests and `tests/runtime.rs`. The runtime alerts (`held-max`
per episode, `crash-looping` from the start history and its examples, the loops that cannot be
built, `/health` and the control record) are held by `tests/test_host_runtime_gate.py` and
`tests/test_host_runtime_alerts.py`, and `status`'s `held` by the Rust `status_reports_held_*` and
`human_status_reports_held_*` tests, all with an injected clock.

`tests/test_host_runtime_spec.py` validates every example against its schema (valid pass, invalid
fail), checks the documented defaults against the schema's, and checks this page names every
state, reason, file and knob. The Rust pointer primitive (the only writer) and the Python reader
load the same schemas and examples. The cross-language contract test is
[`reconcile-cases.json`](schemas/host-runtime/reconcile-cases.json): one checked-in table of fixture
trees (a `switch.json` or raw text, the `current` and `previous` links) with the reconcile row and
`unconfirmed` flag each must classify to, including the unreadable shapes `serde_json` refuses
(number overflow, lone surrogates, nesting of 128 levels or more). The Rust test builds every tree
and checks `status`'s row against it; the Python test builds the same trees and checks the reader
against it, and, when `BH_HOST_LAUNCH_BIN` names a freshly built `bh`, also runs the real
`bh-host-launch status --json` on each and a live `read()` repair through `reconcile`. Each side is
held to the file, so the two agree. One residual is accepted and not fixed: integers and decimals
within about one ulp of the `f64` maximum may classify differently between Python and Rust,
because `serde_json` is built without `float_roundtrip`. A `switch.json` or pointer that exists
but cannot be opened (a directory, no permission) is unreadable on both sides, never an I/O
error. A Python reader reads under a shared `switch.lock`, retried
without blocking for a bounded time; past that it reads unlocked (`Classification.locked` says
which), which is allowed because the frozen answer depends on the record alone, and the pointers
are read before the record. The reader's repair requests go only through `reconcile` (ADR Decision
9).

The patterns anchor with `^` and `$`, and Python's `re.search` lets `$` match before a trailing
newline, so every pattern-checked string (version, timestamp, digest, nonce) also carries a
`not: {pattern: "\\s"}` guard; Rust and Python therefore agree on `"0.45.0\n"`.
