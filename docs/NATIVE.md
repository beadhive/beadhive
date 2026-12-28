# Native `bh`: what the Rust shim answers itself

The `bh` shim answers some commands without starting the Python payload (Rust ADR Decisions 4
and 9). A command is answered natively only when the shim can prove that the payload, started
with the same environment in the same directory, would print the same bytes and exit with the
same status. Otherwise the shim delegates: it hands the invocation to the payload untouched, and
nothing has been printed yet. `BH_NATIVE=0` (or any value other than empty) sends every command
to the payload.

[What users see](#users) says which lookups are faster on an HQ host and how to turn that off.

On a trusted HQ host (`hq.route: api` or `sql`) the shim can also answer from the payload's own
cache of the effective config: the schema-2 entry ([HQ.md](HQ.md#config-cache-schema-2), option (b)
of [the native fleet options spike](spikes/bh-bevbqq-native-fleet-options.md)). This page records
the audit of that path (bh-6f57nv): what each native op reads of a merged payload, how each row of
the spike's section 6 behaves on both sides, how a native answer is written, what is still not
closed, and how to measure the factory's real hit rate.

## What users see {#users}

On a trusted HQ host, these lookups can answer without starting Python: `bh bd show`,
`comments`, `list` and `search`; `bh work issue`, `brief`, `list` and `ready`; `bh config get`;
`bh worktree path`; and `bh hive context`. They print what Python prints and exit with its
status ([passthrough](#passthrough), [work lookups](#work-lookups) and their listed
differences). The visible change is the time taken ([measured](#measured)).

A lookup is fast only when Python has read the HQ config on this host within the entry's
validity. On the SQL route that is `hq.sql.cache_ttl` (30 s unless set, never more than
300 s); on `hq.route: api` it is a fixed 30 s. A Python run inside the window does not extend
the entry, so even steady use has one slow call about every window. Otherwise, and in every
case the port is not sure of, the command runs in Python as before, and a run that finds no
valid entry writes a new one. Writes always run in Python. Nothing has to be switched on.

To turn it off, set `BH_NATIVE=0` (any value other than empty): for one command
(`BH_NATIVE=0 bh bd show <id>`), or exported in the environment of a shell or a service. Every
command of that process then runs in Python.

## The SQL route {#sql-route}

The verdict (bh-9g9b47) is GO: every check Python makes before it serves an entry on the SQL route
can be made natively, with no SQL client and no new entry format. Python's read is
`config_store._shared_effective`; its key is `_shared_key`.

| Python checks | How native checks it |
|---|---|
| `BH_HQ_CONFIG_CACHE` is not off | the same values refuse before any entry is read |
| the route (`configured_route`: `BH_HQ_ROUTE`, `hq.route`, `hq.mode: api`, else `sql`) is the entry's | the startup gate refuses any `BH_HQ_ROUTE`; `env_sha256` and `host_sha256` pin the rest, and the entry's route must agree with the payload's `hq` section (`route_holds`): an `sql` entry only where it selects `sql` with `hq.sql.enabled: true`, an `api` entry never there |
| `hq.sql.floor_path` is absolute and is the entry's `floor_path` | an absolute `floor_path` equal to the payload's `hq.sql.floor_path` |
| the authority mode is `trusted`, and is the entry's | the entry says `trusted`, under the same `env_sha256`, HOST bytes and learned fleet state files |
| HOST validation and backend selection (`_validated_selection`: the `hq.sql` and `hq.api` models, `hq.mode`, `hq.beadyard_id`) | not repeated: they are functions of the HOST document and the payload's code, which `host_sha256` and the code identity pin, and the writer ran them before it wrote the entry |
| the code identity | recomputed from the payload the shim would run |
| the HOST mapping's digest | `host_sha256`, the digest of the HOST file's bytes (stricter), and the entry's file name |
| the entry is owner-only, of schema 2, with its payload digest | the same, and the directory is owner-only too |
| the restore floor is owner-only and has the bytes the entry digested | the same |
| `fetched_at <= now < valid_until`, at most 300 s apart | the same |

Python's writer adds one check on this route (`_remember_shared_effective`): the floor's `head`
is the revision it read. Python's read does not repeat it, because the floor's bytes are pinned.
Native repeats it and delegates on a floor that is not a JSON object naming the entry's revision.
The writer's other conditions (a live read, nothing moved under it) are what the entry's
existence records.

An entry exists only after a command read HQ live. With the elected-tenure cache on (`hq.sql`
hosts with `hq.tenure_cache` set or a learned trust profile, [HQ.md](HQ.md#tenure-cache)), a
command served from the tenure record writes no entry, so such a host is answered only in the
window after a live read. This reader does not change that. How often it happens on a real host
is what [the hit-rate procedure](#measure) measures.

## The unpublished-state line {#unpublished}

Python's startup prints `state unpublished since <time>` on stderr when bead state has stayed
unpushed too long (`state_unpublished.banner`). A hit answers only when it would print none
(`crates/beadhive/src/native/config/unpublished.rs`, bh-hoxky7.3), by the same rule from the same
files:

- a store's failure streak starts at its first failed push after its last successful one, and a
  success ends it;
- a pending marker (`<BH_HOME>/run/state-push/<store>.flush.json`) that no success at or after its
  `since` covers counts from that time;
- the line prints when any of these is at least the threshold old: 600 s (two 5 m push intervals)
  without a `hive.sync` section, and never under `hive.sync.unpublished_after: off`;
- only the last 256 KiB of `<BH_HOME>/logs/state-push.log` are read, and when that is not the
  whole file its first line is dropped, so a failure before that point is not seen by either side.

Such a state delegates: `unpublished state Python's startup may report`. Native also delegates,
where Python may well stay silent, on what it cannot judge as Python does (`a push log or marker
the reader cannot judge as Python does`): an unreadable log or marker, a marker without a numeric
`since`, a line holding a push failure's mark in another shape than `state_push.record` writes, a
last line that is not finished, or a log that changes size while it is read.

One other shape is skipped, not doubted (bh-col6v0): a line that starts with a stamp, `pid=<n>`
and `⚠ state push failed` and holds no `store=` field, which is what `state_push.record` wrote
before the store key was added. This is Python's own rule: `state_unpublished._LINE` requires
`store=` with a space before it, so Python reads nothing from such a line, whatever its age. A
failure mark in any other shape (a damaged stamp or pid, a damaged store key, text before the
stamp) is still doubt.

With any other
`hive.sync` setting it takes every unpublished state as old enough, because it does not resolve the
intervals. `--json`, `-j`, `--quiet` and `-q` silence the line on both sides.

## Per-op audit {#per-op-audit}

On an HQ host the hives come from the fleet (`managed_repos` is fleet-only), so every value a port
reads may come from a merged payload. A verified entry waives where the config came from, never
its shape: the payload, its `hq` section and the [audited sections](#audited-sections) set aside,
must be a document the strict native subset admits
(`crates/beadhive/src/native/config/subset.rs`, `payload_refusal`). The subset lists each key with
a shape at least as strict as Python's: names are ASCII `[A-Za-z0-9._-]`, prefixes `[a-z0-9-]`,
commands printable ASCII, integers in range and never booleans or floats, no nulls, no section
nobody audited, no duplicate hive. `config get` prints `hq` and the audited sections from the
same JSON Python's own load returns. The host document, which the ports read without an entry and
`config set` edits, is held to the subset alone.

| Op (catalog name) | Reads | Answers when | Delegates on (reason) |
|---|---|---|---|
| `config get` (`config.get`) | Any key of the effective config (the host layer, or a verified entry's merged payload); `hives.<id>.<key>` through `managed_repos` (`prefix`, `provider`, `org`, `repo`, flexible match). | The payload (its `hq` aside) is in the subset, and the value is a boolean, text (any character; a CSI sequence is stripped as it is written off a terminal, as `click.echo` does), an integer, `null`, or a list or mapping (`json.dumps`: float `repr`, ASCII escapes). | `an effective config outside the native subset (its hq section aside)`; `a non-integer number` (a float scalar); `a payload integer wider than 64 bits`; a key that is not set; `--scope fleet`; `--scope host` on a hit; a `plugins` or `backfill` key with `--hive`. |
| `worktree path` (`worktree.path`) | `managed_repos` (`provider`, `org`, `repo`, `prefix`); the [worktree root](#roots); without `--hive`, git's top level. | The payload is in the subset and the hive's fields are plain path segments; the payload's refusals (no hive, no managed worktree) are answered in its words. | `an effective config outside the native subset (its hq section aside)`; a [root](#roots) the port cannot derive; without `--hive`: a `GIT_*` variable outside the allowed few, a git that may trace (both before git runs). |
| `hive context` (`hive.context`) | `managed_repos` (`provider`, `org`, `repo`, `prefix`, `kind`, `furnish`); git's top level under the [workspace root](#roots). | The payload is in the subset; an entry without `kind` or `prefix` is Python's swallowed `KeyError` (silent exit 0), and so is any git failure. A `kind` the port does not name delegates ([fork checkouts](#fork-checkouts)). | `an effective config outside the native subset (its hq section aside)`; a hive kind the port does not interpret; a [root](#roots) the port cannot derive; a `GIT_*` variable or a git that may trace (before git runs). |
| `work brief` (`work.brief`) | `managed_repos`, `work.validate_cmd` (hive, then host), `worktrees.bead_branch`, the [roots](#roots). | As Python prints it (`str()` of a number, boolean or `None`; a CSI sequence stripped as written). On a hit too ([the lookups](#work-lookups)). | `a worktrees.bead_branch other than the default`; a hive kind the port does not interpret; before git runs, a git that may trace; on a hit, the reasons under [the lookups](#work-lookups). |
| `work issue`, `work list` (`work.issue`, `work.list`) | `managed_repos`, the [roots](#roots). | Written as Python's buffers write a forward ([below](#writing)). On a hit too ([the lookups](#work-lookups)). | A hive kind the port does not interpret; before git, a git that may trace; on a hit, the reasons under [the lookups](#work-lookups). |
| `work ready` (`work.ready`) | `managed_repos`, the [roots](#roots); for `--json` and `--gated`, `release.strategy`. | Written as a forward, with the truncation hint and exit status. On a hit too ([the lookups](#work-lookups)). | Before `bd`: `--claim or --strategy (the writer fence judges it)`; `an unbounded --json read (the work.ready.list API route)`; `a flag value whose int() the port cannot be sure of`; `a release.strategy that orders this read (--json or --gated)`; a hive kind the port does not interpret; before git, a git that may trace; on a hit, the reasons under [the lookups](#work-lookups). |
| `work show` (`work.show`) | Nothing. | Never: not native-owned. | `not native-owned` |
| `bh bd` passthrough (`bd`), routed or not | In the current directory: `passthrough.bd_enabled` and `log.level`, from the host layer, else from a verified entry without the strict subset ([audit](#passthrough)). Routed: the host layer only (also `managed_repos`), never an entry. | A host the native loader reads itself; in the current directory also a verified entry. | [The passthrough audit](#passthrough). Routed, on every HQ host: `the fleet layer may take part (an HQ checkout exists)` (or the subset's refusal of the `hq` section). |
| `config set`, `config unset` (`config.set`, `config.unset`) | The host layer only, never an entry. | A host the native loader reads itself. | On every HQ host, as the passthrough. Before anything is read or written: the interpreter reason below. |
| `bh --version` (no catalog operation) | Nothing. | Always: the embedded lockstep version, which is what the payload prints on an HQ host too, written as the payload's `print` without a flush ([below](#writing)). | Only when its write fails and the exit's words are unknown (no payload in sight, a payload on an interpreter other than 3.11, 3.12 or 3.14, a locale that is not UTF-8, a `PYTHON*` variable): `a write that failed before any byte was written, in words the shim cannot give`, after the decision. |

Every op but the passthrough and `--version` also delegates as soon as it is recognised, before
its port reads anything or starts a process, when the payload's exit words are unknown here (a
payload on an interpreter other than 3.11, 3.12 or 3.14; a locale that is not UTF-8 or a
`PYTHON*` variable, with or without a payload in sight; [below](#writing)):
`an interpreter, locale or PYTHON* variable whose exit words the shim cannot give`. The
passthrough is exempt only because, in its current-directory form (`bh bd ...`), bd writes on
the descriptors it inherits and nothing goes through Python's streams. Its routed form
(`--hive`, `-a`) is not like that: on the payload's side its frames, skip lines and summary go
through Python's streams, and the native fan-out drops their write errors
([residuals](#residuals)).

The table is checked: `crates/beadhive/tests/native_effective_entry.rs` names every native-owned
operation of `tests/oracle/native-owned.json` (and `--version`) against this table, and holds each
row to Python in planted worlds:

- `every_op_reads_a_merged_payload_as_python_does_or_delegates`: an `hq` section holding text
  with non-ASCII, quotes, a backslash, a newline, a tab and a control character, a float, a
  large float, a null, a boolean and nested mappings; every read answers Python's served bytes
  (split and with both streams merged) or delegates for the reason above;
- `a_payload_value_outside_its_shape_delegates_every_read_port`, and the `hive_match`, `kind: hq`
  and wide-integer worlds: one out-of-shape value per world (a hive name with a space and a
  non-ASCII letter, a validation command with a tab, a null `kind`), each written into a real
  answerable entry by Python, and every op delegates.

### The audited sections {#audited-sections}

Sections the factory's merged config holds beyond the subset (names read on 2026-12-26,
bh-col6v0), and what Python does with each on `bd show|comments|list|search` and
`work issue|brief|list`. `bd` never held the config to the subset ([its audit](#passthrough)).
The sections below change what `config get`, `worktree path`, `hive context` and the work
lookups answer; the "for the work lookups" notes say what the work ports do about each. A
section absent from this table delegates.
Config diagnostics at startup (retired or out-of-range values) are counted by the writer, and an
entry with any is a miss.

| Section | What Python does with it on a lookup | Finding |
|---|---|---|
| `delimiter`, `dimensions` | Labels, on writes and routing. | Not read. Admitted. |
| `exclude`, `orgs` | Discovery; `orgs` also a hint in the no-such-hive refusal. | Not read; an unresolved hive delegates. Admitted. |
| `dolt` | Server settings for stores and `bd` runs. | Not read by `config get`, `worktree path`, `hive context`. For the work lookups: `bd` must get Python's environment. Admitted. |
| `host` | Frame identity; `host.forward` points a `bd` run at another primary. | Acts on a `bd` run only through a forward marker, which the passthrough delegates on. For the work lookups: the same check. Admitted. |
| `intake` | `intake.external`, read by the triage and report verbs. | Not read by a lookup. Admitted. |
| `release` | `release.strategy` (the fleet's, or a hive's) orders `work ready --json` and `work ready --gated`; the other keys are read by landing and release verbs. | `work ready` reads `strategy` and delegates `--json` and `--gated` when it is set ([`work ready`](#work-ready)). Not read by the other lookups. Admitted. |
| `plugins` | `bh plugin` mounts, loaded for no other verb. `config get plugins.*` with `--hive` merges a hive view. | Not read; the `--hive` form delegates. Admitted. |
| `worktrees` | The worktree root when `BH_WORKTREES` is unset (`path`, `ephemeral`, `allow_tmpfs`, `macos_use_temp`, `macos_root`). `work brief` formats `bead_branch` into the branch name, and a template that does not format exits 1. The other keys are read when a worktree is made or reclaimed. | The [worktree root](#roots) reads `path`, `ephemeral` and `allow_tmpfs` (`macos_*`: off Linux only, where the port delegates); `worktree path` takes the directory name from the reference alone. `work brief` delegates on a `bead_branch` other than the default. Admitted. |
| `hive.sync` (fleet) | The unpublished-state line; `auto_commit` on `bd` writes. | The line is the entry reader's rule ([above](#unpublished)): with the section, any unpublished state delegates, because the intervals are not resolved. `show` and `list` are exempt from `auto_commit`. Admitted when `sync` is the only key. |
| `hive.sync` (a hive's) | Raises the default unpublished threshold, never below the 600 s native uses without a fleet section; `auto_commit` on `bd` writes. | Native delegates no later than Python prints. Admitted when `sync` is the only key. |
| `work.dispatch`, `work.routing`, `work.identity`, `work.enforce_signing` | Claims, assignment and commits. | Not read by a lookup. Admitted. |
| `work.validation`, `work.validation_broker`, `work.validation_slots`, `work.validation_trust`; a hive's `work.validation`, `work.validation_broker`, `work.validation_bypass`, `work.validation_remote`, `work.validation_routing`, `work.attest`, `work.gate` | Validation at check, submit and merge. | Not read by a lookup. Admitted. |
| a hive's `work.validate` | Per-phase commands. | `work brief` asks for no phase, so it prints `validate_cmd`. Admitted. |
| a hive's `work.demo_cmd`, `work.dispatch`, `work.state_push` | Demo, dispatch and push after a write. | Not read by a lookup. Admitted. |
| a hive's `furnish` | `hive context` prints it as the footprint; unset, `fork` and `external` are `none`, else `full`. | **Read**, and ported. Admitted as `full` or `none`. |
| a hive's `kind` | A fork and an external hive have no footprint unless `furnish` says otherwise. The Factory HQ entry's directory is `config.hq_dir()`, not its triplet. | Present, not interpreted: any string is admitted, since Python validated it before it wrote the entry; anything else delegates. `hive context`, `worktree path` and the work ports answer for `org-native`, `personal`, `prototype`, `external` and the empty text, and `hive context` for HQ too (it goes by its triplet). Every other kind delegates, forks included ([below](#fork-checkouts)). `config get` prints the value as Python does. |
| a hive's `upstream`, `dolt_remote`, `stores` | Fork sync, store remotes, public projection ids (writes and bead routing). | Not read by a lookup: these resolve the hive from `--hive` or the directory. Admitted. |
| a hive's `frame_policy`, `worktree_init`, `observaloop`, `orca` | Placement, provisioning, telemetry overlay, a retired-setting warning. | Not read. The overlay needs `otel.enabled`, which delegates, and the warning is counted. Admitted. |

#### Fork checkouts {#fork-checkouts}

A lookup about a fork hive is handed to Python: `hive context` in its checkout, and
`worktree path` and the work ports when the hive they need is the fork. Lookups about other
hives answer with a fork in the fleet. The reason is not a difference in the answer: the
source scan for spawn APIs ([anti-cheat gate](../tests/oracle/README.md)) forbids a literal
spelling the fork kind in the native sources, because that word also names a system call.
Whether the gate gets an exception for it is an open question for the operator.

## The `bh bd` passthrough on an HQ host {#passthrough}

`bh bd show|comments|list|search` in the current directory answers from a verified entry
(bh-29ib4p, method (c) of the lookup spike, bead `bh-gpn7mz`). The merged
config is **not** held to the strict subset: the entry's own checks stand
([SQL route](#sql-route), [unpublished](#unpublished)), and only what Python reads on the way to
`bd` is looked at. Every delegation is decided before anything is written; then the entry's
startup lines (the authority banner) go to stderr, and `bd` starts once. If not one byte of the
banner can be written the invocation is delegated, and Python, whose own print fails there, never
starts `bd`. After one byte nothing delegates.

The other verbs (`children`, `ready`, every write) and the routed forms still delegate on an HQ
host. No Beads API route is taken from an entry: Python runs `bd` for these reads.

### Config sections

| Section | What Python does with it on this path | Finding |
|---|---|---|
| `passthrough` | The switch (`bd_enabled`), after `BH_DEBUG` and `BH_BD_PASS_ENABLED`. | Read. Off, or not a boolean: delegates (Python prints its refusal). |
| `log` | `log.level` filters records; a debug record would reach stderr. | Read. Absent, or a level of `info` and above: answers. Anything else delegates. `log.format` only renders records. |
| `hive.sync` | The unpublished-state line. | The entry reader's rule ([above](#unpublished)): with the section present, any pending or failed push delegates whatever its age; a clean log answers. `--json`, `-j`, `--quiet`, `-q` and `unpublished_after: off` answer regardless. Its push settings are not read for a read verb. |
| `otel`, `observaloop` | Telemetry start-up and the worktree overlay. | `otel.enabled` on delegates (entry reader), as does an overlay file at or above the directory. Observaloop needs `otel` on. |
| `hq` | Route, authority, floor, cache. | Checked by the entry reader. |
| `managed_repos` (`hives`) | Routing for `--hive` / `-a`; the write policy and lease for writes. | Not read for a current-directory read. |
| `git_workspace`, `delimiter`, `dimensions`, `exclude`, `orgs` | Routing and `bd create` labels; `git_workspace` also the root a blank `GIT_WORKSPACE` stands for. | Read for the root alone ([roots](#roots)): a `git_workspace` section then delegates. |
| `worktrees` | Where to look for the telemetry overlay; worktree verbs. | No effect beyond the overlay rule above. |
| `work`, `host` | Writes, lifecycle verbs, forwarding (`host.forward` needs a marker). | Not read: the write guards return before loading config for these verbs. A forward marker delegates. |
| `plugins`, `backfill`, other sections | No plugin is imported and no hook runs on this path. | Not read. |
| Any out-of-range or retired value (`orca.worktrees`, a stale `schema_version`, a `Literal`) | A config diagnostic at startup. | Counted by the writer: an entry with `nudges` other than `0` is a miss. |

### Environment

| Variable | Finding |
|---|---|
| Other `BH_*`, any `WS_*`, `PYTHON*`, completion | The startup gate delegates ([session variables](#session-variables)). |
| `BH_DEBUG`, `BH_BD_PASS_ENABLED` | Implemented as `config._pass_enabled` reads them. |
| `BH_DURABLE_CACHE_DIR`, `BH_DEV` | No effect on a read. |
| `BH_SKIP_SETUP_CHECK` | The entry reader wants the setup cache itself. |
| The entry's selecting variables (`BH_HOME`, `BH_CONFIG`, `BH_HQ`, `HOME`, ...) | Must be the writer's (`env_sha256`). |
| `LC_ALL`, `LC_CTYPE`, `LANG` | Under the C or POSIX locale without `LC_ALL`, CPython adds `LC_CTYPE` to what `bd` inherits: delegates. |
| `GIT_WORKSPACE` | A blank one is filled with the derived [root](#roots), as `run.child_env` fills it. |
| `BD_DOLT_AUTO_PUSH` | Set to `false` on both sides. |
| `PATH` | `bd` must be found there and be a program (ELF or `#!`), else delegates. |
| `OTEL_*`, `BEADS_FSCK_TIMEOUT`, `BH_STATE_TIMEOUT_CAP` | Read only with telemetry on, or for a store transfer. |

### Differences from Python, for the operator

The operator accepted all six on 2026-12-25.

| Case | Python | Native |
|---|---|---|
| `SIGTERM` to `bh` alone (also `SIGHUP`, `SIGQUIT`) | Dies of the signal and leaves `bd` running, with no 120 s limit left on it. | Kills and reaps `bd`, then dies of the signal. Unchanged from the passthrough on a host without HQ. |
| `SIGINT` before `bd` starts | Typer's `130` once the verb is running. | Until the signals are caught, just after the banner is written, `bh` dies of the signal itself. Caught after that and before `bd` starts: `130`, and no `bd`. |
| `bh` started with descriptor 0, 1 or 2 closed | `bd` inherits it closed. | The Rust runtime opens `/dev/null` there before `main`, so `bd` gets `/dev/null`. |
| The banner recorded in the entry is edited (by a process of the same user) | Prints the real banner. | Prints the recorded text (section 4 of the lookup spike, bead `bh-gpn7mz`). |
| `bd` vanishes or cannot start after the banner is out (a race) | `127`, or its `cli_command_error` report. | `127`, or a `✗` line and exit `1` without the timestamped event. |
| A locale named in `LANG` or `LC_CTYPE` that the host does not have | CPython falls back to C and adds `LC_CTYPE`. | Does not add it. |

`SIGINT` now ends the passthrough with `130`, routed or not, as typer ends Python's (it was `1`).

## The `bh work` lookups on an HQ host {#work-lookups}

`bh work issue`, `brief` and `list` answer from a verified entry (bh-unho8s), and so does
`bh work ready` (bh-nimaua). Every write still delegates. The port runs
`bd -C <hive> show|list|ready ...` with the output captured
and `BD_DOLT_AUTO_PUSH=false`, never over the Beads API. The entry's startup lines (the
authority banner) are written **after `bd` has answered and before any output**, or when a
signal ends the command. So a delegation after `bd` ran has written nothing, and Python prints
the banner once.

On a hit the port also delegates, before `bd` starts, on: what the entry reader refuses
([SQL route](#sql-route), [unpublished](#unpublished)); a payload outside the subset and the
audited sections; a locale that is not UTF-8 or one CPython would change for `bd`; a descriptor
`bd` would inherit and Python would close; a telemetry overlay at or above the working
directory; an interpreter the shim has not measured; a forward marker; a hive kind the port
does not interpret (`hq`, `fork`); and a host that is not Linux.

With or without HQ, `work brief` also delegates before `bd` when git cannot read the hive's
checkout silently (a missing or broken one, whose error line Python leaves on the terminal).

While `bd` runs, `SIGINT`, `SIGTERM`, `SIGHUP` and `SIGQUIT` to `bh` are caught (one the
parent ignores stays ignored). `bd` has 0.25 s to end by itself (`bd show` writes
`.beads/last-touched` as it ends), then is killed; it is reaped before `bh` ends, so none runs
on without the 120 s limit. `SIGINT` ends with `130` and the banner, any other signal prints
the banner and ends `bh` by that signal. A `bd` that hangs or keeps a pipe open ends as in
Python: status `124`, `bd <args> timed out after 120s` (`work brief`: `no such bead`, exit 1).

### Differences from Python, for the operator {#work-differences}

The operator accepted all eighteen on 2026-12-26, before `work ready` answered on a hit. The
rows about the banner, signals, streams and git apply to it as to `work list`. `ready` adds one
case where `bd` runs twice: a non-ASCII numeric character where the numbers of the truncation
notice are read
([residuals](#residuals)).

| Case | Python | Native |
|---|---|---|
| The banner recorded in the entry is edited (by a process of the same user) | Prints the real banner. | Prints the recorded text, as the passthrough does. |
| `kill -9` of `bh`, or any signal `bh` does not catch, while `bd` runs | The banner is already out. `bd` runs on. | No banner. `bd` runs on. |
| A signal before `bd` starts or after it has ended, the answer not yet written | The banner is already out; `SIGINT` ends with `130`. | `bh` dies of the signal, `SIGINT` too, with no banner. |
| `SIGTERM`, `SIGHUP`, `SIGQUIT` to `bh` while `bd` runs, with or without HQ | Dies of the signal (after the banner on an HQ host); `bd` runs on with no limit left on it. | Gives `bd` 0.25 s, kills and reaps it, then dies of the same signal (after the banner). |
| stderr cannot be written, on a hit | `bd` never starts; exit 1 on a closed pipe, 120 on a full device. | `bd` has run once. A closed pipe: exit 1. A full device: nothing could be written, so the command is delegated and Python ends with 120. |
| `bd` output that is not UTF-8; an unreadable pipe | A traceback or an error after one `bd`. | Delegates after `bd` ran: `bd` runs twice, the banner prints once. |
| `work brief`: a successful answer that serde refuses and `json.loads` may accept (`NaN`, `Infinity`, a number out of range, deep nesting, a lone surrogate) | One `bd`. | Delegates after `bd` ran: `bd` runs twice. |
| `work brief`: a field that is a list or a mapping | One `bd`. | Delegates after `bd` ran: `bd` runs twice. |
| `work brief`: a printed field that is a bare integer too large for 64 bits (30 digits), or an `id` or `title` of `-0` | Prints the integer (`0` for `-0`). | Prints it as a float. |
| The second run after a delegation meets a bead changed in between, or a restarted `bd` service | Reads once. | Prints what the second read sees, which is Python's own answer at that time. |
| A second signal inside the 0.25 s grace, after a first `SIGINT` | Acts on it. After any other first signal Python is already gone. | Not heeded: `bh` ends by the first. |
| `bh` started with descriptor 0, 1 or 2 closed | Python run alone sees it closed. | The runtime opens `/dev/null` there before anything runs, for `bd` or for Python: the same as `bh` today for every command. |
| A locale named in `LANG` or `LC_CTYPE` that the host does not have | CPython falls back to C and adds `LC_CTYPE` to what `bd` inherits. | Does not add it. |
| A write error other than `EPIPE` after a byte was written (a full disk): `work brief`, which writes line by line. A short `work issue` answer is one write and has no difference | Writes its `cli_command_error` event and exits 120. | Exits 120 with every line but that event ([residuals](#residuals)). |
| Without HQ, a write error other than `EPIPE` before any byte was written (stderr, or an answer of 8192 bytes or more) | One `bd`, then reports the error. | Hands the command to Python after `bd` ran: `bd` runs twice, and a tip the first run printed is never seen. |
| A write that fails on a hung-up terminal (`EIO`) or a non-blocking stream (`EAGAIN`) | Reports it in its own words. | Not tested; after a byte it may exit without the `✗` line or the exit's words. |
| A `git` query running past 2 minutes | Waits for it: no limit. | Gives it up and delegates; Python runs it again and waits. |
| Git tracing set in a git config file, and a delegation after a git query | Records the query once. | Records it twice. |

#### `work ready` {#work-ready}

The plain read and the options that only forward answer: what Python does with them is one
`bd -C <hive> ready <args>`, a narrowing flag without a limit flag widened with `-n 0`, its
output and status forwarded, and the truncation hint (or status 3 under `--json`). These are
decided from the arguments and the config before `bd` runs, and go to Python:

- `--claim` and `--strategy`: a claim is a write, and both are judged by the writer fence.
- `--json` without `--gated` when the read is unbounded (`-n 0`, or a narrowing flag with no
  limit): Python may answer it over the Beads API.
- `--json` or `--gated` when the config sets `release.strategy`: Python reorders `--gated` and
  adds the start gate's `deferred` field to `--json`. Only the fleet's `release` section can
  be read here; a hive's is outside the native subset, so the whole lookup delegates. A plain
  read is not ordered by the strategy and answers.

### Roots {#roots}

With `GIT_WORKSPACE` blank the root is Python's: `~/workspace` when it holds clones (a
`*/*/*/.git` below it, or a registered hive whose clone is there), else `<home>/ws`; a
`git_workspace` section delegates, as does a root that does not exist, a repository folder that
cannot be listed and a `.git` link that leads nowhere (Python finds `.git` by listing). The walk
stops at the first `.git`; only a `~/workspace` holding no clone is listed to its third level.
With `BH_WORKTREES` empty the worktree root is `<temp>/bh-worktrees` (ephemeral, and opted into
RAM, or on a disk, or already in use), else `worktrees.path`, else `<home>/worktrees`. The temp
directory is the first of `TMPDIR`, `TEMP`, `TMP` and `/tmp`; one the process cannot write, or
on a full file system, delegates. Linux only.

`GIT_EDITOR`, which agent shells export, is admitted by name by `hive context` and
`worktree path`: no answer depends on it. Every other `GIT_*` variable outside their short list
still delegates.

## Seat and session variables {#session-variables}

A `BH_*` variable the ports have not been shown to be indifferent to delegates every native
operation. These, which seats and agent sessions export, pass
(`crates/beadhive/src/native/env.rs` holds the whole list):

- `BH_DEV`, `BH_BD_PASS_ENABLED`, `BH_DEBUG` (bh-8snmro): the passthrough port implements the
  switch's precedence, and `config set`/`unset` delegate on a controller seat.
- `BH_DURABLE_CACHE_DIR` (bh-7l8l28). Audit: the payload reads it in one place,
  `resolve_cache` in `src/beadhive/cache_locality.py`, to choose the durable cache root for a
  framework's dependencies (its only other appearance there is the text of a refusal). That
  runs when a command is provisioned in a worktree (`worktree_init_adapters`), in a
  validation run and in the module's own command line. None of the native-owned operations
  reaches any of them, so neither their output nor their effects depend on it. `bd` and `git`
  inherit it on both sides alike. Any other spelling of it, and the other cache variables
  (`BH_TMPFS_CACHE_DIR`, `BH_CACHE_MIN_FREE_BYTES`, ...), still delegate.

## Section 6, row by row {#section-6}

`every_section_6_row_answers_as_python_serves_or_delegates` writes one real entry with Python,
then for each row puts the world back, changes it as the row says, and asks both sides. "Python
hits" means Python serves the entry; "reads live" means it would read HQ instead. A native answer
is always Python's served bytes; where native delegates while Python hits, native is stricter.

| Row | Python | Native |
|---|---|---|
| baseline | hits | answers |
| fleet published from another host, inside the window | hits (both stale, by design) | answers |
| fleet published from another host, after the window | reads live | delegates: `outside the entry's validity window` |
| a clock behind the entry's fetch | reads live | delegates: `outside the entry's validity window` |
| host config edited (a comment) | hits | delegates: `HOST file bytes that are not the entry's` (stricter) |
| restore floor rewritten | reads live | delegates: `a restore floor that moved` |
| restore floor open to others | reads live | delegates: `a restore floor that is not an owner-only regular file` |
| learned fleet default changed | hits | delegates: `a fleet state input that changed` (stricter) |
| `BH_HQ_AUTHORITY_MODE=signed` | reads live | delegates: `a BH_* variable the native ports do not implement` |
| `BH_HQ_ROUTE` set | hits | delegates: the same (stricter) |
| `BH_HQ_CONFIG_CACHE=off` | reads live | delegates: the same |
| another `BH_CONFIG` (same bytes) | hits | delegates: `an entry written under another selecting environment` (stricter) |
| same-host config write (entries dropped) | reads live | delegates: `no entry in the entry directory` |
| entry unparsable | reads live | delegates: `an entry that does not parse as a JSON object` |
| entry open to others | reads live | delegates: `an entry that is not an owner-only regular file` |
| entry a symbolic link | reads live | delegates: the same |
| entry directory open to others | hits | delegates: `an entry directory that is not this uid's, a symlink, or open to others` (stricter) |
| stale entry | hits (Python ignores the native fields) | delegates: `a stale entry` |
| editable payload | hits | delegates: `an entry an editable payload wrote` |
| startup nudges recorded | hits | delegates: `an entry whose writer printed, or has not counted, config diagnostics` |
| payload digest mismatch | reads live | delegates: `a payload that does not match its digest` |
| schema 1 entry | reads live | delegates: `an entry of another schema` |
| payload release changed | not run (another release's payload) | delegates: `an entry another payload derived` |
| `BH_NATIVE=0` (the fallback) | hits | delegates: `BH_NATIVE forces the Python payload` |

## How a native answer is written {#writing}

`crates/beadhive/src/native/pyio.rs` models what CPython does with the payload's writes, so the
order a reader of both streams sees (a terminal, `2>&1`, an agent's capture) and the end of a
command whose stream cannot be written match the payload's:

- An echo (`typer.echo`) writes and flushes, after stripping `ESC [ [;?0-9]* <letter>` when the
  stream is not a terminal. The authority banner is a flushed `print` (no strip).
- `bh --version` is a `print` without a flush, before any command tree or logging exists
  (`cli_entrypoint.main`): its line waits in `sys.stdout`'s buffer for the exit, as a forward's
  stdout does.
- A `bd` forward (`work issue`, `list`, `ready`) is `sys.stdout.write` and `sys.stderr.write`:
  the text layer holds under 8192 bytes, `sys.stderr` and a terminal's `sys.stdout` flush at a
  newline, and the buffer below holds up to its size (`st_blksize`, a pipe's 4096, on 3.11 and
  3.12; `max(min(st_blksize, 8 MiB), 128 KiB)` on 3.14). At exit the payload's logging flushes
  stderr first (`logging.shutdown`), then the interpreter flushes stdout, then stderr. So a
  small forwarded stdout comes after all of bd's stderr and the `work ready` hint, and 8192
  bytes or more (128 KiB on 3.14) come first.
- A write that fails inside the verb ends it, and nothing after it is written (the
  `layer: config` line of `config get --hive` included). A broken pipe (`EPIPE`) is click's: it
  exits 1. Any other error (`ENOSPC` on `/dev/full`) passes click to the payload's boundary
  handler (`cli_root.run`), which logs a `cli_command_error` event, echoes `✗ <class>: <error>`
  on stderr and exits 1; the stream that failed keeps its bytes, so its flush at exit fails
  again and the interpreter exits 120. When that error comes before any byte reached either
  stream, the shim writes nothing and hands the invocation to the payload. After one (the
  banner on a hit, or part of stdout itself when a file reaches its size limit, `EFBIG`), it
  writes every line the payload does but the event, and exits as it does
  ([residuals](#residuals)).
- A stdout that still holds bytes at exit and cannot be flushed (a forward's small stdout,
  `--version`) exits 120 with the interpreter's own two lines on stderr: the stream, then the
  `OSError` subclass its errno selects with `[Errno <n>] <strerror>` (`BrokenPipeError: [Errno
  32] Broken pipe`, `OSError: [Errno 28] No space left on device`). The first line's wording
  differs between 3.13 and 3.14.

These rules were measured on CPython 3.11, 3.12 and 3.14. The exit's words need a UTF-8 locale
(they name the stream's encoding), no `PYTHON*` variable, and the payload's interpreter version,
read from its `site-packages` path (or a dev checkout's `.venv`). The shim checks the locale and
the `PYTHON*` variables first, before it looks for a payload: either one makes every recognised
operation but the `bd` passthrough (and `--version`) delegate as soon as it is recognised, before
its port reads anything or starts a process, with the reason `an interpreter, locale or PYTHON*
variable whose exit words the shim cannot give`. That holds with no payload in sight too, and the
delegation may then try to install the payload first, or refuse (exit 69 when there is no `uv`).
A payload it sees on another interpreter (such as 3.13) delegates the same way. So no answer
through Python's streams can fail after a byte without the words. The passthrough is exempt
because its current-directory form writes nothing through them (bd writes on the inherited
descriptors); its routed form's frames, skip lines and summary do, and that is an open residual
([residuals](#residuals)). A forward also needs the interpreter's buffering, and delegates before
`bd` when it sees no payload at all. Only two answers are written without the words:
`--version`, which needs no payload, and an echoed answer when the shim sees no payload under a
UTF-8 locale with no `PYTHON*` variable (a standalone channel not installed or not warm, a debug
build's checkout without its `.venv`), where a delegation would install the payload first or
refuse. There, when a failure needs the words, nothing written yet leaves the answer to the
payload, and after a byte the shim exits 120 without them ([residuals](#residuals)).

`off_a_hit_a_bd_forward_is_written_as_pythons_buffers_write_it` and
`off_a_hit_an_echoed_answer_or_refusal_is_pythons` hold 31 reads to the payload, split, merged,
with stderr closed, with stdout closed, and with stdout and then stderr on `/dev/full` (each
native answer there is Python's other stream and status, or is left unwritten having written
nothing, and the tests pin which). Their tables (`OFFHIT_FORWARDS`, `OFFHIT_ECHOES`) include
`--version`; `worktree path` without `--hive` inside a hive, outside one and in a managed
worktree; `hive context` in a hive, outside one and in an unregistered repository; and `config
get`'s refusals (`--hive` with `--scope`, a bad `--scope`). On a hit,
`version_is_written_as_python_prints_it_on_a_hit` holds `--version` to the same columns, and
`a_verified_entry_writes_the_banner_before_the_answer_as_python_does` holds `/dev/full` after the
banner to the payload's lines but its event. Off a hit,
`off_a_hit_a_stdout_that_fails_after_a_byte_leaves_out_only_the_event` holds a stdout that takes
one byte and then fails with `EFBIG` (`config get`, with and without `--hive`, and `worktree
path`) to the same: every line but the event, and status 120. It also holds each of them to
delegating before `git` or `bd` starts under a locale that is not UTF-8 and with a payload on
3.13.
`a_failed_write_is_worded_as_the_payloads_interpreter_raises_it` holds the words to the payload
interpreter's `OSError` for errnos 1 to 140. The replay corpus
(`tests/oracle/corpus`) was not re-recorded for them: recording builds its hive fixtures with the
installed `bd`.

## Decided before `bd` runs, and what is still open {#residuals}

A `bd` read is not free of effects (bd 1.3.4's `list`, `ready` and `show` without `--json` may
print a tip and record it as shown), and the payload, handed a delegation, runs `bd` again. So
every delegation of the `bd` reads is decided before `bd` starts: the locale, a git that may
trace, the interpreter, `--claim` and the API route of `work ready`, the forward marker. Once
`bd` has run, the port answers what Python would print: universal newlines for a carriage
return, `(-N) & 0xff` for a signal, the engine's timeout result (status 124,
`bd <args> timed out after 120s`, no stdout) past the 120 s bound, `✗ no such bead` for a brief
whose `bd show --json` failed or printed what `json.loads` refuses. Likewise every delegation a
git query cannot change is made before git runs, and `hive context` answers every git failure as
Python's silent exit 0. Elsewhere only a `git` that is not there is the payload's "not a
repository" (`run.run` turns `FileNotFoundError` into exit 127); a `git` that is there but cannot
be started (not executable, not a program) raises in the payload, so the port delegates
(`a_git_that_cannot_be_started_delegates_where_the_payload_raises`). The `git` query of the hive
resolution is bounded (2 minutes), as `hive context`'s already was.

What is not closed, and why:

| Residual | What happens | Why it stays |
|---|---|---|
| `bd` output that is not UTF-8 | Native delegates after `bd` ran; the payload runs `bd` again, then its decode raises (a traceback). | The traceback names the payload's files and lines; it cannot be reproduced. bd writes Go strings from a utf8mb4 store, so this needs a corrupt store. |
| A brief field that is a list or a mapping | Native delegates after `bd show --json` ran. | Python prints `repr()`. `--json` prints no tip, so the second run costs time only. |
| A non-ASCII numeric character where `work ready` reads the truncation notice's numbers: directly after `Showing` or `Showing N of` and a space, anywhere in bd's output, so also in a title such as `Showing ½ of the plan` (elsewhere, as in a title with `²`, it changes nothing) | Native delegates after `bd` ran. | Python's `\d` matches any decimal digit; bd prints ASCII. |
| A `git` query past its 2-minute bound | Native delegates; the payload runs the query again and waits. | The payload has no bound; the shim must not hang forever. |
| Git tracing set in a git config file (`trace2.*Target` in `~/.gitconfig`, `GIT_CONFIG_GLOBAL`, the system or repo config) | A delegation after a git query (a forward marker, a worktree probe that raises, a git past its bound, a top level that is not UTF-8) records the query twice. | The shim does not read git's configuration; tracing through the environment (`GIT_TRACE*`, `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`) delegates before git. |
| Accepted by the operator (2026-12-26) for the work lookups. `config get` behaves the same; its acceptance is still open. A write error other than `EPIPE` on stdout after at least one byte reached either stream: on a hit the banner is out and the echo fails (`/dev/full`); off a hit, with no banner, stdout takes part of the answer and then fails (a file at its size limit, `EFBIG`; a disk that fills) | Python writes, on stderr, its `cli_command_error` event (a JSON log line with the time it ran), `✗ <class>: [Errno <n>] <strerror>`, then the interpreter's two exit lines, and exits 120. Native writes every other line byte for byte (stdout's bytes included) and exits 120: it omits the event line only. | The event carries the payload's own timestamp, and its rendering follows the payload's logging setup; the shim cannot write it byte for byte. Before any byte the shim delegates instead (next row). With stderr the stream that failed nothing reaches it on either side, and both exit 120 with the same stdout. Held by `a_verified_entry_writes_the_banner_before_the_answer_as_python_does` and `off_a_hit_a_stdout_that_fails_after_a_byte_leaves_out_only_the_event`. |
| A write error other than `EPIPE` before any byte was written | Native writes nothing and hands the invocation to the payload, which reports the error itself. `bd` has then already run once, and the payload runs it again: for a `bd` forward (a stderr line, or a stdout of 8192 bytes or more, on `/dev/full`), and for `work brief` (its first echo on `/dev/full`), whose `bd show --json` runs twice and prints no tip in JSON mode. A forward without `--json` (`work issue`, `work list`, `work ready`) runs bd 1.3.4's `maybeShowTip` twice: the first run may print a tip (captured by the shim, never written) and record it as shown, a tip nobody saw, which the second run may then leave out. | The payload's report holds the timestamped event; the error shows only when the first write is tried, after `bd` ran. |
| A write that fails on a terminal (`EIO` after a hangup), or with `EAGAIN` (a non-blocking stream) | Not tested. Before any byte native delegates; after one it exits as in the rows above, without the `✗` line or the exit's words for an errno it does not word (`EAGAIN`). | Not reproducible in a planted world without a terminal; a non-blocking standard stream is set by the parent. |
| **Unresolved, needs operator acceptance:** a write error other than `EPIPE` after a byte when the exit's words are unknown: `--version` (any payload interpreter, locale or `PYTHON*` variable the shim cannot word), or an echoed answer when the shim sees no payload at all, under a UTF-8 locale with no `PYTHON*` variable | Python ends as above. Native exits 120 and writes the `✗` line of an echo, but neither the event line (above) nor the interpreter's two exit lines. | `--version` needs no payload (`tests/native_version.rs`), and with no payload a delegation would install it first or refuse, so neither has an interpreter to word for. Every other answer delegates before its port runs (next rows). Held by `a_stdout_that_fails_after_a_byte_ends_as_the_payload_does_but_its_event`. |
| A `git` that is not a program (`ENOEXEC`) on a libc whose spawn runs such a file through `/bin/sh` | Not tested (Linux reports `ENOEXEC`, and the port delegates as Python raises). | The shim spawns through the platform's `posix_spawnp`. |
| Exit words the shim cannot give: a payload it sees on an interpreter other than 3.11, 3.12 or 3.14 (such as 3.13); or a locale that is not UTF-8 or a `PYTHON*` variable, whether or not it sees a payload (checked first) | Every recognised operation but the passthrough delegates as soon as it is recognised, before its port reads anything or starts `bd` or `git`, for the reason `an interpreter, locale or PYTHON* variable whose exit words the shim cannot give`; `--version` answers (row above). With no payload in sight that delegation may then try to install the payload, or refuse (exit 69 when there is no `uv`). A forward also delegates before `bd` when it sees no payload. | Unmeasured buffering and exit wording. Held by `an_unmeasured_payload_delegates_before_the_handler_and_version_still_answers` and `off_a_hit_a_stdout_that_fails_after_a_byte_leaves_out_only_the_event`. |
| **Unresolved, needs operator acceptance:** the routed `bd` passthrough (`bh --hive <hive> bd ...`, `bh -a bd ...`) with stdout unwritable (`/dev/full`, a closed pipe) | Python's `typer.echo` of the first frame (`route.fan_out`) raises before its runner starts `bd`: on `/dev/full` exit 120 with its `cli_command_error` event, `✗ OSError: [Errno 28] No space left on device` and the interpreter's two exit lines on stderr; on a closed pipe exit 1 with nothing on stderr. `bd` never runs. Native answers (the passthrough reads the host layer only, never an entry): the fan-out's `echo` (`crates/beadhive/src/native/ops/bd/route.rs`) drops the write error, so `bd` runs once. On `/dev/full` `bd` succeeds and the summary exits 0; on a closed pipe `bd` dies of SIGPIPE writing its own line and the summary exits 1. | Pre-existing (bh-huzz9g's routing; this audit changes no routing code). Deferred follow-up: make the routed form conform, delegating when a frame write fails before any byte was written and before any `bd` ran, and stopping the fan-out (with the payload's exit) when one fails after. Held by `an_unwritable_stdout_still_runs_routed_bd_where_the_payload_raises_first` (`crates/beadhive/tests/native_bd.rs`: `bd` runs 1 native, 0 Python; exits 0 against 120 and 1 against 1). |

## Measured {#measured}

2026-12-26, a locally built `bh` 0.54.15 (7a7083d06). "Before" is the same binary with
`BH_NATIVE=0`; before and after samples alternate. Medians in seconds, with the median 1-minute
load average beside each. The planted host is the lookup spike's (bead `bh-gpn7mz`: synthetic
HQ service, a real `bd` and Dolt, no network), 15 samples a side. The factory runs are
read-only lookups against its live hive, 11 samples a side (10 native where one fell back);
its installed `bh` (0.54.14) was not used or changed.

| Lookup | Planted before (load) | Planted after (load) | Factory before (load) | Factory after (load) |
|---|--:|--:|--:|--:|
| `bd show` | 1.61 (3.8) | 0.19 (3.8) | 1.89 (2.3) | 0.30 (2.8) |
| `bd comments` | 1.56 (3.2) | 0.16 (3.2) | 1.73 (2.6) | 0.19 (2.6) |
| `bd list` | 1.59 (3.1) | 0.17 (3.1) | 2.42 (2.1) | 0.73 (2.1) |
| `bd search` | 1.51 (4.8) | 0.16 (4.8) | 2.59 (2.2) | 0.93 (2.1) |
| `work issue` | 2.83 (5.5) | 0.20 (5.5) | 2.84 (2.0) | 0.33 (2.0) |
| `work brief` | 2.71 (4.0) | 0.20 (4.0) | 3.07 (2.0) | 0.29 (2.0) |
| `work list` | 2.78 (3.3) | 0.18 (3.3) | 3.31 (2.6) | 0.74 (2.7) |
| `config get` (a set key) | 3.12 (3.1) | 0.01 (3.1) | 3.31 (2.1) | 0.01 (2.0) |
| `worktree path` | 3.16 (3.6) | 0.01 (3.6) | 3.16 (1.9) | 0.02 (2.0) |
| `hive context` | 3.26 (6.7) | 0.01 (7.0) | 3.08 (2.0) | 0.02 (2.0) |

The planted script made sure the entry had at least 12 s left before each sample. All 150
planted native samples were answered natively with Python's output and status
(`worktree path` there is a refusal, exit 1).

On the factory 106 of 110 native samples were answered natively, and each matched Python's
stdout, stderr and status once one line was removed from Python's stderr: `Could not find
platform dependent libraries <exec_prefix>`, caused by the wrapper that counted Python starts.
The other 4 fell back, one each of `bd list -n 5`, `bd search native`, `work list -n 5` and
`worktree path --bead bh-stn7n8`. The reason was not recorded; an entry running out fits,
since the run took about 390 s and the script never refreshed the entry.

A first factory pass under more load (median load 2.7 to 10.4) gave the same picture for the
times only. There `config get hq.route`, a key that is not set, fell back 11 of 11, three other
lookups fell back once each, and none of the 96 native answers compared equal, because of that
line. These are times for a live entry: they say nothing about how often there is one.

## What to port or fix next, by time saved {#next}

From a replay of 7 days of agent shell calls (2026-12-26, bh-stn7n8). It is a **ceiling**, not
a count of real fallbacks: a call counts as native when a Python run could have left a live
entry, whatever its flags. The times are **assumed** to be the medians below (`bd comments`,
`list` and `search` at the `bd show` figure).

Of 2,851 calls under the command names above, at most 64 % fall inside a 30 s window. The
2,851 include about 340 comment writes (the share the lookup spike found) and about 90
`config get` calls of unset keys, none of which can be native. Without them, at most about 56 %
of all 2,851 calls, or 66 % of those that can be native, fall inside the window.

Native would save at least about 35 minutes a week more than it does: about 92 % of that is
lost for want of a live entry and about 8 % to unset keys. Comment writes are not counted in
it. The times saved are medians measured earlier that day on this host (`work issue` 3.0 s,
`brief` 2.7, `list` 2.7, `bd show` 1.6, `config get` 3.0, `worktree path` 3.3), with
`bd comments`, `list` and `search` taken at the `bd show` figure; the [table](#measured) has
them at 1.5 to 1.7 s.

1. **A longer window**, SQL route only (`hq.sql.cache_ttl`, at most 300 s; `hq.route: api` is
   fixed at 30 s): 120 s wins back about 16 minutes a week, 300 s about 22. No code, but it is
   the operator's setting, and a change made elsewhere is then seen later, by Python too.
2. **`config get` of an unset key**: about 3 minutes a week. It needs Python's closest-key
   suggestion ported.
3. **Not for speed**: comment writes. `work brief` needs nothing of its own. `work ready`
   (about 34 calls a week) was ported since, for the wait on each call (bh-nimaua).

`bh hive list` still starts Python (bh-nimaua looked at it). It reads `workspace-lock.toml`
even to print the registered hives, and Python fails on some lock files; answering without a
TOML reader would mean delegating wherever the file exists.

## Measuring the factory's hit cost and hit rate {#measure}

This is an operator procedure, read-only apart from the counter's own marker and log. No test
runs it, and nothing here should be run against the live factory from CI or an agent's check.

The evidence is the fallback counter (bh-fveysw, `crates/beadhive/src/native/counter.rs`,
[CONFIGURATION.md](CONFIGURATION.md)): one tab-separated line per `bh` invocation in
`<BH_HOME>/native/invocations.log` (`1`, Unix seconds, `native` or `delegated`, the operation,
the delegation reason or `-`).

1. **Switch the counter on** for the factory's home, for every process that shares it:
   `touch "$BH_HOME/native/counter.on"` (create `native/` first if it is missing). Note the time.
2. **Let a representative window run** (a working day), then copy the log aside:
   `cp "$BH_HOME/native/invocations.log" /some/scratch/` (and `invocations.log.1` if it rotated).
3. **Hit rate.** On an HQ host the strict host layer is always refused (it has an `hq` section),
   so every `native` line of `config.get`, `worktree.path` and `hive.context` is a verified entry
   hit. The reasons of the `delegated` lines say why the others missed. The per-operation
   shares, then the reasons by count:

   ```sh
   python3 scripts/native-fallback-share.py --log /some/scratch/invocations.log
   awk -F'\t' '$3 == "delegated" {print $4 "\t" $5}' /some/scratch/invocations.log \
     | sort | uniq -c | sort -rn
   ```

   The entry's own misses are the reader's refusals (the native column of
   [Section 6](#section-6): `outside the entry's validity window`, `no entry in the entry
   directory`, `HOST file bytes that are not the entry's`, ...); `a BH_* variable the native ports
   do not implement` and the setup gate are delegations of the op, not misses of the entry. The
   hit rate of an op is its `native` count over `native` plus its entry misses.
4. **Per-call cost of a hit.** In a hive checkout on the factory, with a fresh entry (the window
   is 30 s, so refresh it with one payload run first), time a batch of native calls, check the
   log says they were all `native`, and compare a batch the payload answers:

   ```sh
   BH_NATIVE=0 bh config get work.max_commits >/dev/null   # the payload refreshes the entry
   time (for i in $(seq 20); do bh config get work.max_commits >/dev/null; done)
   tail -n 20 "$BH_HOME/native/invocations.log" | cut -f3 | sort | uniq -c   # expect 20 native
   time (for i in $(seq 20); do BH_NATIVE=0 bh config get work.max_commits >/dev/null; done)
   ```

   Divide each total by 20. Repeat a few times at different hours; a batch that straddled the
   window's end shows `delegated` lines (`outside the entry's validity window`) and is discarded.
5. **Switch the counter off**: `rm "$BH_HOME/native/counter.on"`.

The spike measured about 2.7 ms per hit on a planted world; the factory numbers replace that
estimate.
