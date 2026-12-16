# Host runtime release pointer ADR — one `current`, one supervised daemon, gated switch, rollout

**Status:** **ACCEPTED**, approved by the operator on 2026-12-04 (review gate `bh-79kkis` of
decision bead `bh-yc4ooz`; merged at `efafff9d`). Amended by Rust ADR
[A13](rust-front-end-python-payload-adr.md#a13--local-release-pointer-operations-are-exempt-from-the-privileged-clause)
(Decision 9). Amendment
[1](#amendment-1--a-system-daemon-unit-is-adopted-through-a-root-drop-in-proposed) (a system
daemon unit, `bh-8vm3zf`) is **Proposed**. The normative on-disk contract is
[HOST-RUNTIME.md](../HOST-RUNTIME.md) ·
**Date:** 2026-12-04 · **Decision bead:** `bh-yc4ooz` · **Replans:** `bh-6qky65` (the switch
verbs; proposed decomposition [at the end](#proposed-decomposition-for-the-bh-6qky65-replan)) ·
**Builds on:** `bh-3n5p1h` (Part A: stable unit paths and per-process versions, merged at
`a20fd436`) · **Origin:** intake `bh-ptpqtk` (homelab, 2026-12-04) ·
**Amends:** [unified-host-daemon-adr.md](unified-host-daemon-adr.md) (the daemon
gains the frame evidence loops);
[rust-front-end-python-payload-adr.md](rust-front-end-python-payload-adr.md) (the first native
behaviour, the launcher, where `lib.rs:14` says "Nothing is native yet"; and A12's open point that
the catalog covers the pure wheel only); [frame-release-range-adr.md](frame-release-range-adr.md)
(per-artifact catalog rows and a rollout record);
[beadhive-home-layout-contract.md](beadhive-home-layout-contract.md) (the `releases/`, `current`,
`previous`, `switch.json`, `runtime.json` and `launcher/` entries) ·
**Related:** [frame-release-upgrade-runbook.md](frame-release-upgrade-runbook.md),
[active-frame-release-rotation-adr.md](active-frame-release-rotation-adr.md), `bh-h441d.3` (the
Nix reconciler)

This record moves how `bh` runs and is updated on a host to the pattern node agents use: an
immutable directory per release, one stable pointer every entry point resolves through, an atomic
switch, one OS-supervised process that restarts onto the pointer, a health gate with an automatic
flip back, and a rollout that moves one frame at a time. Frames are nodes, not pods: a frame is
cordoned, drained and parked, switched in place, proved healthy and resumed. It is never replaced.

The direction is the operator's (2026-12-04, recorded on `bh-yc4ooz`): "k8s-node-style rotation,
kept simple". Four review rounds hardened the safety core; a fifth pass, chosen by the operator,
removed the state those rounds had added around it ([what changed](#simplification-record)).
Claims about today's code cite `file:line` at main `a20fd436`.

## Contents

- [Context](#context)
- [Decision summary](#decision-summary)
- [Decision 1 — immutable release directories](#decision-1--immutable-release-directories)
- [Decision 2 — one `current` pointer; the switch is a rename](#decision-2--one-current-pointer-the-switch-is-a-rename)
- [Decision 3 — `bh-host-daemon` is the only managed unit](#decision-3--bh-host-daemon-is-the-only-managed-unit)
- [Decision 4 — the OS supervisor restarts onto `current`](#decision-4--the-os-supervisor-restarts-onto-current)
- [Decision 5 — the health gate, the launcher and rollback](#decision-5--the-health-gate-the-launcher-and-rollback)
- [Decision 6 — pruning](#decision-6--pruning)
- [Decision 7 — rollout: data in HQ, a foreground loop in the operator's session](#decision-7--rollout-data-in-hq-a-foreground-loop-in-the-operators-session)
- [Decision 8 — channels: who is allowed to switch](#decision-8--channels-who-is-allowed-to-switch)
- [Decision 9 — where the code lives: native launcher, Python verbs until M4](#decision-9--where-the-code-lives-native-launcher-python-verbs-until-m4)
- [Decision 10 — verification: the catalog, not sigstore on frames](#decision-10--verification-the-catalog-not-sigstore-on-frames)
- [Decision 11 — no updater library](#decision-11--no-updater-library)
- [Decision 12 — version evidence and the publish preflight, on Part A as merged](#decision-12--version-evidence-and-the-publish-preflight-on-part-a-as-merged)
- [Decision 13 — runtime settings and config compatibility](#decision-13--runtime-settings-and-config-compatibility)
- [Migration from today's layout](#migration-from-todays-layout)
- [Amendment 1 — a system daemon unit is adopted through a root drop-in (Proposed)](#amendment-1--a-system-daemon-unit-is-adopted-through-a-root-drop-in-proposed)
- [Consequences](#consequences)
- [Rejected alternatives](#rejected-alternatives)
- [Simplification record](#simplification-record)
- [Library and tool provenance](#library-and-tool-provenance)
- [Open questions for the operator](#open-questions-for-the-operator)
- [Proposed decomposition for the bh-6qky65 replan](#proposed-decomposition-for-the-bh-6qky65-replan)

## Context

### How a host runs `bh` today

A frame runs `bh` as several OS units:

| Unit | Rendered by | Program | Restart policy |
| --- | --- | --- | --- |
| beat, conformance, session-renew (systemd: three `.service` + three `.timer`; launchd: three agents) | `heartbeat_sender.py` `systemd_units` / `launchd_payloads` (`:156`, `:249`; names `:98-103`) | `bh _service heartbeat-sender <verb>` through the stable entry point (`heartbeat_sender.py:136-146`) | oneshot on a timer; launchd `StartInterval` |
| host daemon | `daemon_platform.py` systemd `_unit_text` and LaunchAgent `_payload` | `service_launcher.daemon_argv()` (`daemon_platform.py:261-269`) | systemd `Restart=on-failure`, `RestartSec=2`, `StartLimitBurst=20` per 600 s, `KillMode=control-group` (`:394-403`); launchd `KeepAlive: {SuccessfulExit: false}` (`:595`) |
| dispatch, one per hive | `dispatch_supervisor.py` template `bh-dispatch@.service` (`:119-140`) | `sys.argv[0]` (`:154`) | `Restart=always` (`:132`) |
| development Frame Bridge | from `deploy/systemd/beadhive-frame-bridge-dev.service.example` | `beadhive-frame-bridge` | `Restart=on-failure` (`:14`) |
| factory Frame Bridge | `deploy/systemd/beadhive-frame-bridge@factory.service` | `/opt/beadhive-frame-bridge/bin/python -m beadhive.frame_bridge_factory` as `User=beadhive-frame-bridge` (`:9-18`) | `Restart=on-failure` (`:19`); `Requires=beadhive-host.service` (`:3`) |

Part A (`bh-3n5p1h`) fixed the worst of the drift: units now name an **unresolved entry point**
chosen by `service_launcher` (`src/beadhive/service_launcher.py:1-30`), with `BH_UNIT_BIN_DIR`
reserved for "a future `~/.beadhive/current/bin`" (`:10-11`), and agent `PATH` uses
`os.path.abspath` instead of `resolve()` (`role.py:153`). What remains:

- **Upgrades are hand-rolled and in place.** The Mac flow in `bh-6qky65` builds a venv per
  release by hand, edits four plists, re-points five `~/.local/bin` links and bootstraps the
  agents, with a verify step that silently did nothing. The factory needs a move-aside before
  `uv tool install --force`, because a root-owned `__pycache__` half-deletes the tool environment.
  Neither has a rollback target.
- **Every restart needs the operator.** The factory daemon is a dedicated-account system unit, so
  each upgrade restart is an operator `sudo` step.
- **Six units must agree.** Even with stable paths, an upgrade has to restart each unit, and a
  missed one runs the old payload until it is restarted.

### What exists and this record builds on

- **Per-version payload environments.** The Rust shim installs one environment per version under
  `$BH_HOME/payload/<version>/`, built in place, guarded by a `.installing` marker and a first-run
  lock, and stamped with `.bh-stamp` (`crates/beadhive/src/payload.rs:5-28`). It refuses a version
  or wire mismatch (exit codes 70–73) and exits 69 when the payload cannot start (`:46-62`).
- **The wheel channel.** A platform wheel carries the shim as `bin/bh` beside its payload; the
  shim resolves its path through every link, and an environment that owns the `beadhive`
  dist-info runs its own interpreter: lockstep is structural (`crates/beadhive/src/wheel.rs:1-19`;
  Rust ADR A12 point 3). In a platform wheel only `bh` is the shim; the other entry points are
  still Python console scripts (A12 point 1).
- **Five multicall names** (`crates/beadhive/src/lib.rs:3-7`, `ENTRIES` `:109-115`), held
  against `[project.scripts]` by `tests/test_shim_module_entry.py` (`lib.rs:104-108`).
- **The release catalog and ranges.** A grant may carry a `release_policy`; a version is admitted
  only through an active `hq_release_catalog` row whose measured digest the release workflow
  signed with `actions/attest`. HQ verifies the Sigstore bundle once, at import; frames never do
  ([range ADR](frame-release-range-adr.md) sections 2–4). The catalog imports the **pure** wheel
  only (A12, open points; `bh-lnjw6p`).
- **Ask before switching.** `bh host release-check` answers whether the grant admits a release,
  using the beat's own rules, and writes nothing (`src/beadhive/host_release_check.py:1-17`).
- **Frame lifecycle.** `bh host` `admit`, `cordon`, `drain`, `park`, `resume`, `quarantine`
  (`host_cli.py:2206-2207`) are authority writes (`host_cli.py:2052-2080`). `drain` moves to
  `draining`; a beat reporting `drained` moves to `drained` (`hq_control_plane.py:1386-1387`);
  `park` is the only exit from `drained` and `resume` is allowed only from `parked` or `active`
  (`:1625-1626`, SQL plane `:2557-2558`).
- **A parked frame still beats, but is never eligible.** The beat's rules (holder, release,
  manifest; `heartbeat_report.py:313-346`) do not read the lifecycle state, while eligibility
  requires `active`, declared and uncordoned (`frame_eligibility.py:235-239`;
  `hq_control_plane.py:974`). Under an exact pin the beat carries the grant's release, not the
  measured one (`heartbeat_report.py:505`).
- **The daemon already hosts loops**: `bd serve` supervision, the failover loop and catalog
  auto-import are `product_components` (`host_daemon.py:1281-1305`), under one shutdown deadline
  with drain callbacks (`:152-155`).
- **Part A as merged.** Each long-running process writes `$BH_HOME/processes/<role>.json` at
  start, and installed units are read for the release they run (`process_versions.py:1-21`); the
  factory bridge's system unit is read, never written (`process_versions.py:247-250`).
  `fleet_reader_guard` refuses a new fleet key a reader is too old for, reading this host's
  processes and each frame's attested beat release (`fleet_reader_guard.py:1-20`). There is no
  wire schema for process versions and no notion of a pending switch.
- **Config reads the fleet layer live.** `config.load()` reads the fleet document from HQ on a SQL
  or api host; only hive-local reads degrade to the cached verified snapshot
  (`config_store.py:333-344`; `hq_control_plane.py:3451-3470`), and only in trusted authority
  mode within a bounded age (`hq_control_plane.py:3639-3644`). The daemon calls `config.load()`
  at startup (`host_daemon.py:1483`) and so does `bh config validate` (`cli.py:4066-4069`).
- **Strict config.** Every section is `extra="forbid"`
  (`src/beadhive/modules/config/contracts.py:20`, `:115`).
- **Rust sequencing.** HQ-touching operations stay out of the native corpus until M4 (Rust ADR,
  "Open questions", residual item 6); `hq_write`, `interactive`, `secret_material` and
  `privileged` operations always delegate (Decision 5); the host daemon is M4 tier 1 (Decision 8).

## Decision summary

| # | Question | Decision |
|---|---|---|
| 1 | Release unit | `$BH_HOME/releases/<v>/`: one immutable **wheel-channel environment** (shim + payload), built in place, sealed by `.bh-release` after verification. |
| 2 | Pointer | `current` → `releases/<v>`; every managed unit, `<bin>` link and multicall name resolves through it (the factory Frame Bridge excepted, Decision 3). Switch: write `switch.json` as pending, rename a new link over `current`, `fsync`. `previous` moves only at confirm. |
| 3 | Units | `bh-host-daemon` is the **only** managed unit; beat and renew run in it, conformance as its child. Dispatch stays its own unit. The development Frame Bridge resolves through `current`; the factory bridge stays on its own environment. |
| 4 | Restart | After a switch the daemon drains and exits; `Restart=always` / `KeepAlive: true` start it on `current`. No `sudo` per upgrade. |
| 5 | Gate and rollback | States: `pending`, `held`, `confirmed`, `rolled-back`. Pass: ready, no conformance regression against `from`, one HQ-accepted beat. Roll back **only** on an explicit HQ refusal, a local ready or conformance regression, or `max_failures` unplanned exits (crash or hang). Everything else, every 5xx and transport error included, is inconclusive and holds. A native launcher outside `releases/` rolls back what cannot start. |
| 6 | Prune | Keep `current`, `previous`, any unconfirmed `to`/`from`, the grant's reference release and the newest `keep`; delete only when no process holds the release's `.inuse` lock; skip unsealed directories. |
| 7 | Rollout | The target is a rollout record in HQ (api route primary). Frames pull it (`rollout.pull`, off by default) and stage ahead. The operator runs `bh host runtime rollout run`, a foreground loop in their own session: cordon, drain, park, wait for the frame's report, resume, `max_unavailable` at a time. |
| 8 | Channels | Only the release-pointer channel self-switches; Homebrew, uv/pip and containers report; Nix uses its generations. |
| 9 | Placement | Launcher, pointer primitive and the `status`, `switch`, `rollback`, `prune` logic native (Rust) from the start (Rust ADR A13); the other verbs and daemon components Python until M4. |
| 10 | Verification | Staging checks the catalog; per-artifact catalog rows gate **frame** adoption. |
| 11 | Updater libraries | None adopted. |
| 12 | Preflight | `fleet_reader_guard` also refuses a new fleet key while any frame's switch is pending or held. |
| 13 | Config | Runtime settings in `runtime.json`, outside the strict config. Switch-path checks run each release's plain `bh config validate`; a load failure (HQ down) is inconclusive and never blocks a rollback, only a schema refusal does. During an unconfirmed switch a load failure keeps the daemon up but not ready. |

## Decision 1 — immutable release directories

**Decision.** A managed host keeps each release in its own directory, never modified after it is
sealed:

```text
$BH_HOME/
  releases/
    <v>.lock, <v>.installing   install lock and marker (payload.rs protocol)
    <v>/                       wheel-channel environment, built IN PLACE, never moved
      bin/bh                   the platform wheel's shim
      .bh-release              the seal, written last
      .inuse                   lock file held shared by every process running this release
  current  -> releases/<v>
  previous -> releases/<u>     moved only at confirm
  switch.json, switch.lock     Decision 5
  runtime.json                 Decision 13
  launcher/bh-host-launch      Decision 5 (and bh-host-launch.previous)
<bin>/<name> -> $BH_HOME/current/bin/<name>
```

- **Install.** `uv venv --python <pinned minor>` and `uv pip install 'beadhive[<extras>]==<v>'` into
  `releases/<v>`, from the artifact the catalog names (Decision 10), with
  `UV_COMPILE_BYTECODE=1` so bytecode is written at install time by the same account (no
  root-owned `__pycache__`). Extras are carried from the current seal. uv is already a
  prerequisite of the standalone channel (A12 point 4).
- **Why a wheel-channel environment.** One artifact holds both halves, so there is one thing to
  verify and seal, and the shim's existing detection lands on it: it resolves `current/bin/bh` to
  `releases/<v>/bin/bh` and finds the dist-info (`wheel.rs:12-19`). `payload/<v>/` stays for
  standalone and Homebrew shims.
- **The seal.** `.bh-release` (`format: 1`) records version, wire release, measured digest,
  artifact sha256 and target, `artifact_verified`, extras, the catalog row and the time. A
  directory without a seal is never pointed at; `.installing` makes an interrupted build start
  over (`payload.rs:21-28`).
- **Disk.** Staging requires free space of at least twice the previous release's size before it
  starts, and refuses otherwise.

> **Amendment 2026-12-06 (operator ruling, `bh-2x5kma` review).** The one exception to "never
> modified after it is sealed": `bh host runtime adopt --allow-unverified-launcher` on a non-frame
> host records `allow_unverified_launcher: true` in the adopted release's `.bh-release`. The
> rewrite is atomic (a temporary in the same directory, `fsync`, rename), runs under that
> release's `<v>.lock`, and keeps every other field as staged. The seal is not part of the
> measured digest. Nothing else in a sealed directory ever changes.

## Decision 2 — one `current` pointer; the switch is a rename

**Decision.** `$BH_HOME/current` is a relative symlink to `releases/<v>`. Outside `releases/`
nothing names a versioned path:

- the daemon unit runs the launcher, which runs `current/bin/bh-host-daemon`;
- `<bin>/<name>` links to `$BH_HOME/current/bin/<name>` for the five `ENTRIES` names. `<bin>` is
  `$BH_HOME/bin`, or `BEADHIVE_INSTALL_DIR` when the standalone installer used one (A12 open
  points). Units find it through Part A's `BH_UNIT_BIN_DIR` (`service_launcher.py:10-11`).

**Write order** (the writer holds `switch.lock`, Decision 5):

1. write `switch.json` as `{state: pending, from, to, …}` to a temporary file, `fsync` it, rename
   it over `switch.json`;
2. create `current.new` → `releases/<to>` and `rename("current.new", "current")`;
3. `fsync` `$BH_HOME`.

On macOS each `fsync` is `fcntl(F_FULLFSYNC)`, because plain `fsync` there does not flush the
drive cache. Every later transition uses the same order: **record first, then pointer**
(`rolled-back` is written before `current` moves back to `from`; `confirmed` before `previous`
moves to `from`). A crash can therefore leave the record ahead of the pointers, never behind.

**Reconcile on every start.** The launcher, under `switch.lock`, makes the pointers agree with
the record before anything else:

- `rolled-back` ⇒ `current` := `from`;
- `confirmed` ⇒ `previous` := `from`;
- `pending` with `current` = `from` and **no attempt opened** (`attempt.n` = 0) ⇒ the switch
  never happened (the writer died between steps 1 and 2): record `rolled-back`, reason `aborted`;
- `pending` or `held` with `current` = `from` and an attempt opened ⇒ a rollback whose pointer
  flip landed but whose record did not (the unwritable-state path below): record `rolled-back`,
  reason `unrecorded-rollback`, once the record is writable again;
- `pending` or `held` with `current` = `to` ⇒ a switch in progress; nothing to fix.

Every reader applies the same rule: `bh host runtime status`, the daemon, the config freeze
(Decision 13) and the fleet guard (Decision 12). A reader that is not the launcher and finds a
record to repair calls `bh-host-launch reconcile`, which takes `switch.lock` and repairs it, so a
switch verb that died after step 1 cannot freeze config or block the fleet until the next daemon
restart. **Amended, A13:** the pointer primitive is the one writer of `switch.json`, `current`,
`previous` and `launcher/`; Python and the daemon read, and repair by calling it.
[HOST-RUNTIME.md](../HOST-RUNTIME.md) also fixes the cases this record leaves open: `current`
that is neither `from` nor `to` is reported and not repaired, and an unreadable `switch.json`
fails closed.

`rename(2)` replaces a symlink atomically on Linux and macOS. A process that already resolved its
path keeps its release until it exits; an agent session is not pinned, because each `bh` it runs
goes through `<bin>` and picks up the new release on its next call. That is acceptable because a
frame is drained and parked before it switches (Decision 7).

**Windows** is deferred, not foreclosed (Rust ADR Decision 2): symlinks need a privilege there, so
the pointer stays behind one module, to be given a pointer-file encoding when Windows is built.

## Decision 3 — `bh-host-daemon` is the only managed unit

**Decision.** On a release-pointer host the daemon is the only unit `bh` installs and manages:

| Job | Under this record |
| --- | --- |
| beat (every 60 s), session renew (every 60 s) | in-process timer components (`heartbeat_conformance.py:41`, `:47`) |
| conformance (every 300 s) | a **child process** of a daemon component, with a hard timeout and low priority, so a slow check cannot lapse the frame (`heartbeat_sender.py:6-11`) |
| catalog auto-import, failover, `bd serve` | unchanged (`host_daemon.py:1281-1305`) |
| dispatch (`bh-dispatch@<hive>`) | **stays its own unit**, resolving through `<bin>/bh`, `Restart=always` already, and exits on a switch |
| development Frame Bridge | its own unit, resolving through `current`; template changes to `Restart=always` |
| factory Frame Bridge | its own unit **and its own environment** (below) |

- **The factory bridge stays on its own environment.** It is a different program
  (`beadhive.frame_bridge_factory`, the private Unix-socket upstream the Gateway reaches,
  `frame_bridge_factory.py:1-6`) in a different account (`User=beadhive-frame-bridge`, with
  `ProtectSystem=strict`). Running it from the daemon account's release store would need a
  cross-account permission model this record does not introduce. It is upgraded as today, by the
  operator as root. Part A already reads its system unit, read-only, for the release it runs
  (`process_versions.py:247-250`), so `bh doctor` reports drift from `current`.
- **Does a daemon switch take the factory bridge down?** Its unit has
  `Requires=beadhive-host.service` (`@factory.service:3`). Per systemd's documentation of
  `Requires=`, a required unit that exits on its own (here, the daemon's planned exit and
  `Restart=always`) is **not** propagated, while an explicit `systemctl stop` or `restart` of
  `beadhive-host.service` **is**. So a switch leaves the bridge running; the one-time
  `adopt` restart of the daemon unit restarts the bridge too. This reading of systemd is not yet
  trialled; slice B's factory rehearsal checks it and records the systemd version it ran on.
- **`bh-mcp` over stdio is client-owned.** It is not killed on a switch; Part A records its
  version and `bh doctor` names it stale.
- **Blast radius.** One process now carries frame liveness. A daemon that is down stops beats and
  renewals, and the frame goes ineligible after the session TTL (300 s,
  `hq_sql_session.py:103`). That is the honest answer: a frame whose runtime cannot run should
  stop taking work. Direct CLI and stdio MCP keep working ([unified daemon
  ADR](unified-host-daemon-adr.md), "Daemon-down behavior"). Components fail independently, and a
  whole-process crash is a 2 s supervisor restart.
- **Amendment to the unified daemon ADR.** The daemon gains the evidence loops (beat, renew,
  conformance). They grant no authority; HQ still judges eligibility.

## Decision 4 — the OS supervisor restarts onto `current`

**Decision.** After a switch the daemon closes admission, drains within its shutdown deadline and
exits; the supervisor starts it again and the launcher runs `current`. The development Frame
Bridge and dispatch poll the pointer and do the same.

- **systemd:** `Restart=always` (today `Restart=on-failure`, `daemon_platform.py:400`).
- **launchd:** `KeepAlive: true` (today `{SuccessfulExit: false}`, `:595`). Today's stop is
  `launchctl kill SIGTERM` (`:684`), which stays stopped only because a clean exit is not
  restarted; so `bh host daemon stop` becomes `launchctl bootout`, and `start` becomes `bootstrap`
  plus `kickstart`.
- **No `sudo` per upgrade.** A dedicated-account system unit needs root once, at adoption; after
  that the release store, pointer and daemon belong to the service account.

## Decision 5 — the health gate, the launcher and rollback

**Decision.** A switch is **unconfirmed** until the new release proves itself. Two parties can roll
it back: the new daemon, if it runs and the gate fails, and a native launcher, if it cannot run.

### States

`switch.json` holds `{format: 1, nonce, from, to, started_at, gate_s, attempt: {n, ready},
failures, state, reason, held_since}` (`held_since` only in `held`), with exactly four states:

| State | Meaning | Left by |
| --- | --- | --- |
| `pending` | switched, gate running | pass → `confirmed`; fail → `rolled-back`; `gate_s` elapsed while inconclusive → `held` |
| `held` | gate inconclusive past `gate_s`, or a rollback the config check refused (reason `rollback-refused`); new release keeps running, frame stays parked | gate completes (not after `rollback-refused`); `bh host runtime confirm`; `bh host runtime rollback` |
| `confirmed` | done; `previous` = `from` | next switch |
| `rolled-back` | `current` = `from` again; `reason` says why | next switch |

Every transition is **compare-and-set**: a writer (the launcher or a `bh-host-launch`
subcommand) takes an exclusive `flock` on `switch.lock`, re-reads `switch.json`, writes only if
`state` and `nonce` are what it read, and follows Decision 2's write order. The launcher's
rollback and a `confirm` therefore cannot both win. After `held_max` (from `held_since`) the daemon
raises an alert in its control record and evidence; it changes nothing, and the operator chooses
`confirm` or `rollback`.

### The gate

**Pass** needs all of: the daemon reaches ready; one conformance run that is no worse than
`from`'s last cached run (a check that already failed on `from` does not count against `to`); and,
on a frame with a `release_policy`, one beat or renewal **accepted by HQ** carrying the new
measured release (`heartbeat_report.require_release_admitted`, `heartbeat_report.py:321`). A
parked frame still beats (Context), so this works out of service. An exact-pin frame cannot switch
in place at all: `release-check` refuses it and rotation applies.

**Fail** — and only these roll back:

- an **explicit HQ refusal** of the new release's beat (`AdmissionRefused`, or the service's
  refusal code);
- a **local** regression: the daemon does not reach ready for a local reason, or conformance
  regresses against `from`;
- `failures >= max_failures` unplanned exits of the new release (crash or hang; below).

**Inconclusive** is everything else, and it only holds: HQ unreachable, a transport error, a
timeout, **any 5xx**, and a config **load** failure (Decision 13). A release is never blamed for
something HQ did.

**A config load failure keeps the daemon up, not ready.** Today the daemon fails startup when
`config.load()` cannot reach HQ (`host_daemon.py:1483`), and the cached snapshot does not cover an
outage: it is valid for 30 s (`API_CONFIG_VALID_FOR_S`, `hq_control_plane.py:3560`) and never used
in signed mode. So during an unconfirmed switch a load failure that is not a schema refusal does
not exit: the daemon stays up, serves `/health` as not ready, keeps refreshing its control record
(so the liveness rule still applies), retries the load, and writes `ready: load-inconclusive` for
its attempt. The launcher does **not** count that attempt's ready timeout. When the load succeeds
the attempt continues to ready; if HQ stays down the switch goes `held` at `gate_s` like any other
inconclusive gate.

**`rollback-refused` is terminal until the operator acts.** When the rollback-target check
(Decision 13) refuses, the switch is `held` with reason `rollback-refused`. The gate does not
re-run, and the launcher makes no further rollback attempts: it runs `to` (the only release that
can read the config) and, if `to` exits unplanned, waits with the same capped exponential backoff
it uses outside a switch before each start, so there is no hot loop under launchd. The exits are
`confirm`, or fixing the config and running `rollback`, which re-runs the check. Fixing the
config is possible because the freeze has one exception for exactly this reason (Decision 13).

On *pass* the daemon sets `confirmed`, moves `previous` to `from`, and promotes the launcher
(amended, A13: by running `bh-host-launch confirm`, which does all three and records the promotion
per nonce; the daemon writes no state itself). On *fail* it runs the rollback-target check
(Decision 13) and sets `rolled-back` with the reason, flips `current` back and exits, or, if the
check refuses, leaves the switch `held` with reason `rollback-refused` (amended, A13: through
`bh-host-launch rollback` and `bh-host-launch hold`); the supervisor starts `from`.

### The launcher, `bh-host-launch`

The daemon unit's program is `$BH_HOME/launcher/bh-host-launch`: the shim binary, recognised by
name in its own native dispatch before `ENTRIES` (it runs no payload module), with one named
exception in `tests/test_shim_module_entry.py`. It is **copied** out of a release only at confirm,
by writing `bh-host-launch.new`, `fsync`, then renaming the current file to
`bh-host-launch.previous` and the new one into place (a rename, so a running launcher keeps its
inode and Linux raises no `ETXTBSY`). A broken new release can therefore never break the launcher.

On every start, under `switch.lock`:

1. **Not unconfirmed:** `exec current/bin/bh-host-daemon`; done.
2. **Unconfirmed and `failures >= max_failures`:** roll back (reason `crash-loop` or
   `startup-hang`) and run `from`, unless the switch is `held` with `rollback-refused`, in which
   case run `to` with backoff (above).
3. **Otherwise** open attempt `n + 1` (clearing `ready`), run the daemon as a **child**, forward
   signals, and stay the parent until it exits; then exit with its status. Leaving early would
   tear the daemon down with it (`KillMode=control-group`, `daemon_platform.py:403`; launchd
   likewise).

While it is the parent it counts **unplanned** exits. An exit is planned only if:

- the launcher itself received a stop signal (under `KillMode=control-group` `systemctl stop`
  signals the child directly, so the launcher's own signal is the evidence, not who forwarded
  what); or
- the child exited 0 **and** this attempt wrote a `switch.json` transition (its `state` or
  `nonce` changed since the launcher opened the attempt).

Everything else increments `failures`: a non-zero exit, an unexpected signal, an exit 0 with no
transition (so a release that exits 0 in a loop rolls back instead of exhausting systemd's start
limit with `current` on an unconfirmed release), a ready timeout (the child does not report ready
within `ready_timeout_s` of **this attempt's** start, unless it reported `load-inconclusive`),
and a liveness hang (a ready daemon stops
refreshing its control record for `ready_timeout_s`). An attempt whose end the launcher never saw
(reboot, power loss) is not counted, so ordinary restarts while `held` never trip the rule.

**Clocks.** Per-attempt timeouts use the monotonic clock within one launcher lifetime, so an NTP
step cannot fire or suppress them. `gate_s` is measured as elapsed time since `started_at`; across
restarts that needs the wall clock, and a step can only move `pending` to `held` early or late,
which blames nothing. Nothing compares this host's clock with another host's.

**Unwritable state.** For an unconfirmed switch only: if `switch.json` cannot be written (disk
full, read-only), the launcher flips `current` to `from` when `from` is sealed and runs it,
recording the reason in its own log; otherwise it runs `current`. It never flips while the switch
is `held` with reason `rollback-refused`. The record then still says `pending` or `held` with
`current` = `from`, which the reconcile rule above reads as `aborted` when `attempt.n` = 0 and as
`unrecorded-rollback` otherwise.

**A bad launcher.** If the launcher itself cannot start, the daemon is down, so recovery must work
without it: `bh host runtime unadopt` re-renders the unit to run `<bin>/bh-host-daemon` directly,
and `bh host runtime launcher-restore` puts `bh-host-launch.previous` back. Both are plain CLI
verbs.

> **Amendment 2026-12-06 (operator ruling (a), `bh-2x5kma` review).** The way out of a bad
> launcher is `bh host runtime launcher-restore`, which puts `bh-host-launch.previous` back; a
> later `adopt` repair never replaces an existing launcher, so it cannot undo the restore.
> `unadopt` does **not** render a plain unit: it restores the pre-adopt unit and links exactly
> from adopt's backups ([HOST-RUNTIME.md, Adoption](../HOST-RUNTIME.md#adoption)), and refuses
> while that pre-adopt install is incomplete unless forced.

**Outside a switch** a confirmed release that crash-loops is an incident, not a bad switch: the
launcher never rolls it back. systemd's start limit stops it; on launchd, which has none, the
launcher backs off exponentially before each `exec` after the same burst and reports
`crash-looping`.

> **Amendment 2026-12-06 (operator ruling, `bh-7r6859.3`).** The backoff before each `exec` runs
> on **systemd as well as launchd**, not only where the supervisor has no start limit. With the
> default cap (`launcher.burst_backoff_max_s`, 300 s) systemd's `StartLimitBurst` practically never
> trips: the unit stays active and keeps retrying slowly, so `bh host runtime status`'s
> `crash_loop` (`crash_looping`, `quick_exits`, `backoff_until`) is the signal to act on, not a
> failed unit. Why: a slow backoff beats a dead unit. A unit stopped by the start limit stays down
> after the cause (a full disk, a missing dependency, a peer that was down) is gone, until an
> operator starts it again; the backoff recovers by itself and still never hot-loops. After a wait
> the launcher decides again before it runs anything, so a switch that lands during the wait is
> started as an attempt. The burst is detected from a launcher-owned start history,
> `start-history.json` ([HOST-RUNTIME.md](../HOST-RUNTIME.md#crash-loop-backoff-outside-a-switch)).

**No ping-pong.** No rollback is followed by an automatic re-switch to the same target
(Decision 7), except `aborted`, where the switch never ran and pull may simply try it again.
Rollback is one level: if `from` also fails, the host stays down and visible.

**Why a launcher.** systemd could do part of this with `OnFailure=`; launchd cannot. One portable
launcher gives one behaviour and keeps the rollback outside the code under test (the A/B
boot-counter pattern; a suggestion, not trialled here).

## Decision 6 — pruning

A release directory is deleted only when all hold: it is not `current`, `previous`, or an
unconfirmed `to`/`from`; it is not the grant's reference release or an emergency grant's pinned
release ([runbook](frame-release-upgrade-runbook.md#admit-and-re-provision-use-the-reference-release));
it is not among the newest `keep`; it is sealed (unsealed `.installing` directories are left to
the next install); and a non-blocking **exclusive** `flock` on its `.inuse` succeeds. Every process
started from a release holds that file **shared** for its lifetime: the shim takes it before
`exec`, without close-on-exec, and the payload's bootstrap takes it when it was started without
the shim. Prune runs after a confirm and on `bh host runtime prune`, never while unconfirmed.

## Decision 7 — rollout: data in HQ, a foreground loop in the operator's session

**Decision.** The target is data in HQ that frames pull; the operator drives the frames with a
foreground command, like `kubectl drain` plus an upgrade script.

- **The rollout record** (`rollout id`, `target`, `allow_downgrade`, per-frame state and report)
  names what each frame should run. It is not part of the signed grant; it can only choose among
  releases the grant already admits, because the frame runs `release-check` before staging.
- **Api route first.** The record is served by hq-service: a frame `GET`s its own row and `POST`s
  reports for its own row, authorised by its session principal; the operator seat creates and
  advances a rollout (`kind: operator`, as for `release-policy`;
  [runbook](frame-release-upgrade-runbook.md#release-policy-api-route)). The SQL route is
  secondary: a runtime table with frame `SELECT` and own-row report `UPDATE`.
- **Frame side**, `rollout.pull` in `runtime.json` (default **off**): when a target appears the
  daemon **stages ahead** while the frame still serves; it switches once its record says
  `parked`, runs the gate and reports `confirmed`, `rolled-back` or `held`. After any rollback
  other than `aborted` it does not stage or switch that target again for the same record.
- **Operator side**, `bh host runtime rollout run <rollout>`: a foreground loop in the operator's
  session, which already holds the authority to cordon, drain, park and resume
  (`host_cli.py:2052-2080`). For `rollout.max_unavailable` frames at a time (`runtime.json`,
  default 1): `cordon` → `drain` with a deadline → wait for `drained` → `park` → wait for the
  frame's report → on `confirmed`, `resume` and require `bh host eligible` with the target as the
  measured release (eligibility is only meaningful after resume) → next frame. On `rolled-back`
  it resumes that frame on its old release and stops. On `held` it stops and leaves the frame
  parked, printing the exits (`confirm`, `rollback`). Durations are taken from HQ's server time
  or elapsed time, never from comparing the frame's clock with the operator's.
- **Report-only channels** are handled the same way, with the operator installing by hand at the
  "wait for report" step.
- **What stays outside.** Out-of-range targets, profile changes and emergency grants still need the
  active rotation ([rotation ADR](active-frame-release-rotation-adr.md)).

## Decision 8 — channels: who is allowed to switch

| Channel | Detected by | Switch | Rollback |
| --- | --- | --- | --- |
| release-pointer | the exe resolves under `$BH_HOME/releases/` and `current` exists | Decisions 2–5 | Decision 5 |
| Homebrew | `path_duplicates.classify` → `homebrew-shim` (`path_duplicates.py:115-125`) | report; operator runs `brew upgrade` | brew's |
| Nix (`bh-h441d.3`) | the exe resolves under the reconciler's stable host link | the reconciler switches its generation link, which is `current` | its retained generations |
| uv tool / pip / pipx | `wheel-rust`, `wheel-python`, `other` (`path_duplicates.py:22-26`) | report only | — |
| container | the daemon is the main workload | the image is the release | the orchestrator's |

## Decision 9 — where the code lives: native launcher, Python verbs until M4

| Piece | Lives in | Why |
| --- | --- | --- |
| `bh-host-launch`, the pointer primitive (write order, CAS, seal, `.inuse`) | **Rust**, `crates/beadhive`, first slice | Must work when the payload is broken. It reads and writes only local files itself; the one external step, `from`'s `bh config validate` before a rollback, is a subprocess: exit 75, or any non-zero exit from a `from` older than the exit-code contract, never blocks the rollback (Decision 13). Not a catalogued operation, so outside the native-ownership table and the M2 corpus; it is the first native behaviour (`lib.rs:14`). |
| `bh host runtime` `status`, `switch`, `rollback`, `prune` | **Rust** (`bh-host-launch` subcommands, one implementation in the pointer crate); Python verbs are thin wrappers until the M2 native-ownership table, then the wrappers are deleted | Exempt from the privileged clause by Rust ADR [A13](rust-front-end-python-payload-adr.md#a13--local-release-pointer-operations-are-exempt-from-the-privileged-clause): local `$BH_HOME` files only, no HQ, network or catalog I/O, at most one subprocess (`from`'s `bh config validate`), and they delegate to Python on a frame. The launcher runs this logic natively anyway. |
| `bh host runtime` `confirm` | **Python**, a thin wrapper over `bh-host-launch confirm` (Rust ADR A13: the launcher writes the record, so the wrapper delegates and writes nothing) | The write is the pointer primitive's; the verb only starts it and reads the result. |
| `bh host runtime` `stage`, `adopt`, `unadopt`, `launcher-restore`, `rollout run` | **Python** | They read the catalog and grant, drive uv and render units, and are `privileged`, which always delegates (Rust ADR Decision 5). |
| Daemon components (gate, evidence loops, `rollout.pull`) | **Python**, in the daemon | The daemon is M4 tier 1. |

- **One spec, one writer, one test.** `switch.json`, `.bh-release` and `runtime.json` are
  versioned in one document ([HOST-RUNTIME.md](../HOST-RUNTIME.md)). **Amended, A13:** the Rust
  pointer primitive is the only writer of `switch.json` (through `switch`, `rollback`, `confirm`,
  `hold` and `reconcile`); the Python verbs and daemon are readers, so the cross-language contract
  test has Rust write fixture trees that Python must read. A launcher that sees an unreadable or
  unknown-`format` record runs `current` and does not roll back; readers fail closed.
- **Rust ADR Decision 9 parity does not apply to the launcher.** That rule ports existing Python
  behaviour against a replay oracle; the launcher has no Python counterpart to replay, so the
  contract test above is its oracle.
- **Naming:** `bh host runtime …`. `bh host release` is taken by the hidden lease release
  (`host_cli.py:1435`).

## Decision 10 — verification: the catalog, not sigstore on frames

Staging `v` refuses unless: `release-check v` admits it; the artifact's sha256 equals the
catalog's digest for **that artifact**; the staged tree's measured digest equals the row's
`measured_digest`, computed by the **current** release's code over the staged files (the staged
interpreter is not run before verification); and the target passes the config check of
Decision 13. Only then is the seal written.

**Per-artifact rows gate frame adoption.** The catalog holds the pure wheel's sha256 only, so a
platform wheel's shim, which now runs the launcher, is not covered. The proposal is per-artifact
rows (`hq_release_artifact`: version, target, kind, sha256) imported from the same
`actions/attest` run (range ADR section 3), reopening A12's open point. Until they exist, staging
verifies the payload only and seals `artifact_verified: false`; such a launcher is trusted on build
provenance alone. **Frame** adoption and the rollout refuse it; a non-frame host may adopt with
`--allow-unverified-launcher`, recorded in the seal.

> **Amendment 2026-12-07 (`bh-crgwa7`).** The per-artifact rows exist. They are
> `hq_release_catalog` rows in the namespaces `beadhive-artifact-<kind>[-<target>]`, not a new
> `hq_release_artifact` table, because older restore floors accept only catalog appends.
> `bh hq release-catalog import` writes them from the `attest-artifacts` build provenance. See
> [Rust ADR A12](rust-front-end-python-payload-adr.md#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim).
> Staging's check against them is `bh-do0bcq`.

Hosts with no catalog may stage with `--verify-attestation` (an external `gh attestation verify`
or `cosign verify-blob --bundle`, as Rust ADR Decision 8 item 3.8 does). Frames never verify
Sigstore.

> **Amendment 2026-12-06 (operator ruling, `bh-7r6859.5`).** On a non-frame host, `stage`
> carries `allow_unverified_launcher: true` from the seal `current` names into the seal of the
> release it builds, like extras, so confirm keeps promoting the launcher after the first
> switch. It is written before the new seal is sealed, so it is not a further exception to
> Decision 1's "never modified after it is sealed". It is never added on a frame, or when
> `current`'s seal lacks it.

## Decision 11 — no updater library

No updater library is adopted: the switch is a rename, a JSON record and a uv install, and the
trust root is the HQ catalog, which no library knows. Survey (docs-level read, re-checked against
crates.io metadata on 2026-12-04; **none trialled**):

| Crate | Verdict |
| --- | --- |
| `self_update` 1.3.4 (MIT) | No: replaces one binary in place; its signatures are a separate ed25519 key. |
| `axoupdater` 0.10.3 (MIT/Apache-2.0) | No: needs cargo-dist install receipts; we use only `dist build` (Rust ADR A6). |
| `self-replace` 1.5.1 (Apache-2.0) | Later, Windows only. |
| `tough` 0.24.0 (MIT/Apache-2.0) | No: we would have to run a TUF repository. |
| `sigstore-verify` 0.18.0 (Apache-2.0, sigstore-rust) | Candidate for M4's catalog-verification port only; pre-1.0 (the bead's "0.1.x" is outdated). |
| `sigstore-verification` 0.2.8 (MIT) | Evaluate alongside, same scope. |

## Decision 12 — version evidence and the publish preflight, on Part A as merged

Part A gives local process records and a guard that reads this host's processes plus each frame's
**attested beat release** (Context). During an unconfirmed switch that beat attests `to`, so a
fleet key that `from` cannot read could be published mid-gate and break the rollback.

**Decision.** `fleet_reader_guard` gains one rule: it refuses a new fleet key while **any** frame's
switch is `pending` or `held`, read from that frame's rollout report (Decision 7) and from this
host's `switch.json` through the reconcile rule (Decision 2). No new wire fields are added. The
rule lands in sub-epic B, with the gate.
Releases older than the one that ships it cannot honour it, which is stated in the release notes.

- **One held frame freezes new-key publishing fleet-wide.** That is deliberate, and the refusal
  says so: it names the held frame, its exits (`confirm`, `rollback`), and the existing escape
  `BH_FLEET_READER_GUARD=warn` (`fleet_reader_guard.py`, `MODE_ENV`).
- **A manual switch on another host is invisible** to the guard: only rollout reports and this
  host's own `switch.json` are read. An operator switching a host by hand outside a rollout owns
  that risk.

## Decision 13 — runtime settings and config compatibility

- **`runtime.json`.** `keep`, `gate_s`, `ready_timeout_s`, `max_failures`, `held_max`,
  `frame_evidence.in_process`, `rollout.pull` and `rollout.max_unavailable` live in
  `$BH_HOME/runtime.json`, not in the strict config, so no rollback target can refuse them. Unknown
  keys are ignored; every key has a default.
- **A load failure is inconclusive; only a schema refusal refuses.** Every switch-path check runs
  the release's own plain `bh config validate` (`cli.py:4122`), which reads the fleet layer live
  (`cli.py:4066-4069`). Today it cannot say which failure it hit: `_load_config_or_exit`
  (`cli.py:4066-4087`) catches only `ConfigError`, and an HQ outage (`HqPlaneUnavailable`,
  `SqlConfigUnavailable`) is not one, so it ends as a traceback with exit 1, the same code as a
  schema refusal. **The contract**, from the release that ships sub-epic B: `bh config validate`
  exits **75** (`EX_TEMPFAIL`, as `validation_admission.py:44` already does) on a load or
  transport failure, 1 on a schema refusal, 0 when valid. Callers read it as:
  - **0** passes; **75** is **inconclusive**: it never refuses a switch target on its own and never
    blocks a rollback;
  - **1** from a release that has the contract is a schema refusal: staging and the switch refuse
    such a target, and before a rollback it leaves the switch `held` with reason
    `rollback-refused` (Decision 5);
  - **any non-zero** from a `from` older than the contract counts as inconclusive: the rollback
    proceeds, with a warning that `from` could not be checked.

  The daemon's handling of a load failure is in Decision 5.
- **Config writes are frozen while unconfirmed.** `bh config set`/`unset`, including the native
  M3 versions (Rust ADR Decision 8, item 1), refuse a host-partition change while `switch.json`,
  read through the reconcile rule (Decision 2), is `pending` or `held`. The fleet partition is
  covered by Decision 12's guard. To fix a bad config during a switch: roll back, fix it, switch
  again. Older binaries cannot honour the freeze.
- **One exception: `rollback-refused`.** While the switch is `held` with that reason, a
  host-partition write is allowed only if `from`'s `bh config validate` passes (exit 0) on the
  resulting config; otherwise it is refused and nothing is written. That is the way out of
  `rollback-refused`: fix the host config until `from` accepts it, then `rollback`. A hand edit
  of `host.yaml` also works and is checked by `rollback` itself.

## Migration from today's layout

`bh host runtime adopt` (all platforms), each step idempotent and reversed by `unadopt`, which
restores the backed-up units and re-renders the rest (`service_units.merge_systemd` /
`merge_launchd`, called at `daemon_platform.py:425` and `:611`):

1. Requires a launcher-capable release; on a frame, one sealed `artifact_verified: true`
   (Decision 10).
2. Stage the **running** version into `releases/<v>/`, requiring its measured digest to equal the
   one the frame reports, so no identity changes. Create `current`, the `<bin>` links (a real
   standalone shim already there is moved aside as `<name>.pre-adopt`), and the launcher.
   Re-point the `~/.local/bin` links to `<bin>`.
3. Rewrite the daemon unit to the launcher with `Restart=always` / `KeepAlive: true`, set
   `BH_UNIT_BIN_DIR`, and restart once (the one root step on a system unit). Re-render dispatch
   units; edit the development bridge unit. From this release on, `bh host daemon install`
   refuses to overwrite a launcher-fronted unit; an **older** binary's install verb cannot know
   and would overwrite it, which `bh doctor` reports and `adopt` repairs.
4. **Evidence loops, in order:** disable the legacy beat, renew and conformance timers first, then
   set `frame_evidence.in_process`. The gap is at most one 60 s interval, inside the 300 s session
   TTL (`hq_sql_session.py:103`); no lock or dedupe is needed. If the in-process loops do not
   produce an accepted beat, `bh host runtime unadopt` restores the legacy timers.
5. Leave the old uv tool environment until the operator removes it.

- **systemd (factory).** Timers removed: `beadhive-heartbeat`, `beadhive-heartbeat-conformance`,
  `beadhive-session-renew`. The daemon is `beadhive-host.service`; the factory bridge unit is not
  edited, and the step-3 restart restarts it once (Decision 3). How step 3 reaches a system unit
  is [Amendment 1](#amendment-1--a-system-daemon-unit-is-adopted-through-a-root-drop-in-proposed).
- **launchd (xeno-mac).** Agents removed: `dev.beadhive.heartbeat`,
  `dev.beadhive.heartbeat-conformance`, `dev.beadhive.session-renew`; the daemon agent's program
  becomes the launcher. Whether changing a LaunchAgent's `ProgramArguments` re-triggers macOS 13+
  Background Task Management approval is **not known**; slice B rehearses it on xeno-mac before
  any "no prompts" claim.
- **Nix.** `adopt` points the launcher at the `bh-h441d.3` reconciler's stable link; until that
  lands Nix frames stay report-only.
- **Containers.** Only step 4 applies.

## Amendment 1 — a system daemon unit is adopted through a root drop-in (Proposed)

**Status:** **Proposed** (`bh-8vm3zf`, 2026-12-16); not yet reviewed by the operator. Evidence:
the release pointer rehearsal ([runbook](../runbooks/release-pointer-rehearsal-2026-12.md),
finding 1 and section 11).

**Problem.** Migration step 3 says "restart once (the one root step on a system unit)", but the
first `adopt` (`bh-2x5kma`) drove only `systemd --user` and LaunchAgent units. On the factory,
whose daemon is the system unit `beadhive-host.service` (`User=bees`, `BH_HOME` in the unit, a
root `ExecStartPre`, operator drop-ins), the rehearsal showed adopt would write a second, per-user
unit for the same `BH_HOME` (it loses the daemon singleton lock and crash-loops), re-point
`~/.local/bin/bh-host-daemon` so the system unit's next restart runs `current` without the
launcher under `Restart=on-failure`, and never run the root step.

**Decision (proposed).**

- **Detect by name, refuse rather than guess.** Adopt recognises `beadhive-host.service` in
  `/etc/systemd/system` as this host's daemon when its effective `BH_HOME` (unit plus drop-ins,
  read with systemd's precedence) is this `$BH_HOME`. When such a unit exists and its `BH_HOME`
  cannot be told, or it runs this `BH_HOME` as an account other than the one running adopt,
  adopt refuses before any write. No flag selects the backend: a flag would change the CLI tree
  the native front end pins, and the detection is unambiguous where it acts.
- **One root drop-in, not a rewritten unit.** `beadhive-host.service.d/90-bh-host-runtime.conf`
  resets `ExecStart` to `$BH_HOME/launcher/bh-host-launch` and sets `BH_UNIT_BIN_DIR` and
  `Restart=always` (Decision 4). The operator's unit and drop-ins (account, credentials,
  sandboxing) are kept, so the root step stays small and reviewable, and an operator redeploy of
  the unit file does not undo adoption.
- **Root once, through `sudo -n`.** Writing the drop-in, `systemctl daemon-reload` and
  `systemctl try-restart` run as `sudo -n` (non-interactive: a refusal, never a prompt), checked
  before the first write. After adoption, switches need no root (Decision 4).
- **Recorded and reversed like the user unit.** `adopt.json` records `unit.backend:
  systemd-system`, the drop-in path, `system_unit` and whether adopt created the drop-in
  directory, before the drop-in is written. `unadopt` removes the drop-in, reloads, restores the
  links and restarts the unit once; the unit's enablement is never changed.

**Not decided here.** The factory is a frame, so it still cannot adopt until per-artifact catalog
rows exist (Decision 10); the effect of the `try-restart` on the Frame Bridge
(`Requires=`, Decision 3) is still untrialled on a real systemd manager.

## Consequences

- An in-range upgrade becomes: target set in HQ, frame stages ahead, operator runs
  `rollout run`, each frame is parked, switched, gated and resumed. No `sudo`, move-aside or plist
  editing per upgrade.
- A failed switch returns the frame to `from` with a reason; an HQ problem holds it instead of
  blaming the release.
- Frame liveness depends on one process (Decision 3), which amends the unified daemon ADR.
- Disk use grows by about one environment per kept release.
- Frame adoption waits for per-artifact catalog rows.
- Tests use real `rename(2)` and `flock` on tmp trees, mocked clocks, `file://` or moto artifacts
  and locally generated attestation bundles.

## Rejected alternatives

- **Rewrite every unit on each switch**, or **upgrade in place** (`uv tool install --force`): no
  rollback target, and the drift and `__pycache__` failures this record exists to remove.
- **Restart on a dedicated exit code** instead of `Restart=always`: a mistaken exit 0 would stay
  down; the operator asked for unconditional restart.
- **Rollback by the new daemon alone**, or by `OnFailure=`: the first cannot handle a release that
  will not start; the second is systemd-only.
- **A `drained → active` transition**: `park` already means "out of service, holding no work".
- **Runtime keys in the strict config**: every older release would refuse them.
- **Use the cached fleet snapshot regardless of its age** during an HQ outage: it would let a
  release reach ready on stale config, loosening the fail-closed posture. That is the operator's
  call, not this record's.
- **The target in the signed grant**, or **an unattended rollout controller**: both put operator
  authority into an unattended path.
- **Fold Frame Bridge or dispatch into the daemon**: the bridge would share the frame's
  credentials; dispatch gains nothing from it now.
- **Verify Sigstore on every frame**: rejected by the range ADR; the catalog check covers it.

## Simplification record

The fifth pass (operator, 2026-12-04) removed, rather than patched:

| Removed | Replaced by |
| --- | --- |
| suspect-5xx classification and `suspect_window_s` | every 5xx is inconclusive |
| `--allow-during-switch`, `overrides`, `max_overrides` | roll back, fix, switch again |
| `held_action`, the dual held bounds and their epoch rules | `held_max` alerts; the operator chooses |
| the shared beat lock and last-beat dedupe | ordered migration (timers off, then in-process on) |
| the unattended rollout controller, `rollout.controller`, `rollout.held_max`, `stalled` | `bh host runtime rollout run`, in the operator's session |
| the `failed` switch state | `rolled-back` with a reason, or `held` with `rollback-refused` |
| the Windows pointer-file stub | deferred to Windows work |
| new wire fields for process versions | Part A's records plus one guard rule |

Kept: per-attempt ready timeouts and the count of unplanned exits, compare-and-set on
`switch.json`, `.inuse` pruning, and the rollback-target config check.

## Library and tool provenance

| Item | Introduced by | Evidence level |
| --- | --- | --- |
| the crates in Decision 11 | operator's survey | docs-level; crates.io metadata 2026-12-04; none trialled |
| `gh attestation verify` | drafter (suggestion) | known CLI; not trialled here |
| `cosign verify-blob --bundle` | Rust ADR Decision 8 item 3.8 | as recorded there |
| A/B boot counting | drafter (suggestion) | general design knowledge |
| systemd `Requires=` propagation, `F_FULLFSYNC`, `UV_COMPILE_BYTECODE` | drafter (suggestion) | documentation knowledge; checked in slices A/B |
| Background Task Management prompts | reviewer | unknown; rehearsed on xeno-mac |

## Open questions for the operator

Each carries the reviewer's recommendation as the proposed answer; the operator decides.

1. **Dispatch under the daemon?** Proposed: no; it stays its own unit. It already restarts
   unconditionally and gains nothing from moving now.
2. **Rollout authority under signed mode?** Proposed: moot. `rollout run` runs in the operator's
   own session, which already holds that authority.
3. **Per-artifact catalog rows?** Proposed: reopen A12, gating **frame** adoption only. The shim
   now runs the launcher, which is A12's own revisit trigger.
4. **Hashed dependency constraints?** Proposed: an E follow-up. Not needed for the first slices.
5. **Defaults?** Proposed: `keep` 3, `gate_s` 600, `ready_timeout_s` 120, `max_failures` 3,
   `rollout.pull` off, `frame_evidence.in_process` off, `held_max` alert-only (3600 s),
   `rollout.max_unavailable` 1 and configurable. Features stay opt-in until dogfooded.
6. **Verb names?** Proposed: `bh host runtime`. The runtime is per host, and `bh host release`
   is taken.
7. **Api-route rollout?** Proposed: primary, in this molecule. The fleet is moving every host to
   the api route.
8. **Factory Frame Bridge?** Proposed: stays on its own environment. Moving it needs a
   cross-account permission model.

## Proposed decomposition for the bh-6qky65 replan

Proposal text only; nothing is filed. A container-less parent with sub-epics that each land on
main, one serial developer lane each.

**A — release store, pointer and manual switch (non-frame hosts).**

- **D1.** The on-disk spec: layout, seal, `switch.json` states and write order, `runtime.json`,
  `.inuse`; home layout contract rows.
- **D2.** Rust pointer primitive: write order with `fsync` / `F_FULLFSYNC`, CAS, seal read,
  `.inuse` before `exec`.
- **D3.** Python `switch.json` and `runtime.json` reader, cross-language contract test (amended,
  A13: Rust is the only writer; Python repairs by calling `bh-host-launch reconcile`).
- **D4.** `bh host runtime` `status`, `stage` (free-space check, catalog checks, measurement by the
  current release, `bh config validate` check), `switch`, `rollback`, `prune`, usable by hand on a
  non-frame host.

**B — launcher, gate and adoption (after A).**

- **D5.** `bh-host-launch`: the start-time reconcile, the start rules, the `rollback-refused`
  backoff, per-attempt ready timeout, unplanned-exit counting
  (stop signal received; exit 0 only with this attempt's transition), monotonic timers, unwritable
  state, `.previous` and `launcher-restore`, the `ENTRIES` test exception.
- **D6.** The gate (pass, fail, inconclusive → `held`), `confirm`, the rollback-target check, the
  config freeze (Python and native M3 `config set`/`unset`), the daemon's not-ready-on-load-failure
  handling and the launcher's `load-inconclusive` exemption on the switch
  path, launcher promotion.
- **D7.** `adopt` / `unadopt`: pointer, `<bin>` and `~/.local/bin` links, units, `BH_UNIT_BIN_DIR`,
  the install verb's refusal of a launcher-fronted unit; non-frame hosts first.
- **D8.** The `fleet_reader_guard` pending/held rule (Decision 12).
- **D9.** A test that a `parked` frame's beat is accepted on the api route and the SQL session
  carrier; the xeno-mac Background Task Management rehearsal; the factory `Requires=` check,
  recording the systemd version.
- **Frame adoption** waits for D14.

**C — evidence loops in the daemon (independent; parallel to A and B).**

- **D10.** Beat and renew components, the conformance child, `frame_evidence.in_process`, the
  ordered timer retirement; the unified daemon ADR amendment.

**D — rollout (after B and D14).**

- **D11.** The hq-service rollout routes (api route, primary) and the SQL table (secondary).
- **D12.** The frame-side `rollout.pull` component.
- **D13.** `bh host runtime rollout run` with `rollout.max_unavailable`.

**E — follow-ups.**

- **D14.** Per-artifact catalog rows (gates frame adoption and D).
- **D15.** Nix via `bh-h441d.3`. **D16.** Homebrew and uv/pip report paths. **D17.** Hashed
  constraints.

**Dogfood.** Rehearse on `beadhive-scratch`, then xeno-mac and the factory, with a deliberately bad
release to prove both rollback paths; update [frame-release-upgrade-runbook.md](frame-release-upgrade-runbook.md)
and [HOST-DAEMON.md](../HOST-DAEMON.md).
