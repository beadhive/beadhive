# Dolt

Two different things share the word "server" in this project, and conflating them is the most
likely way to misread everything below:

| | **the store engine** | **the optional central server** |
|---|---|---|
| what it is | where a hive's beads actually live | a standalone Dolt SQL server you run yourself |
| who runs it | `bd`, automatically | you, via `bh dolt up` (compose) |
| do hives use it | **yes — every hive, always** | no; nothing points at it today |
| module | `store_locator.py` / `dolt_health.py` | `dolt.py` |
| section | [below](#the-store-engine) | [below](#the-optional-central-server) |

## Supported Dolt version

Beadhive supports Dolt 2.7.7, the version its toolchain pins, and recommends it. It was
qualified on x86_64 Linux only: on arm64 Linux and on macOS on Apple silicon the toolchain
installs 2.7.7, but nothing was run there. Dolt 2.3.5, the previous pin, is best effort: bh
still accepts it, but it is no longer the version Beadhive is qualified on. Other versions are
not supported. Do not use Dolt 2.4.0 through 2.4.2.

**Keep an HQ server on Dolt 2.3.5 for now.** hq-service accepts no other server version, and
`bh` 0.42.0 and earlier refuse an HQ SQL server that reports 2.7.7. An HQ server moves only
after both accept it, in the order in
[the upgrade note](UPGRADING.md#0420--0421--the-toolchain-moves-to-dolt-277).

Both versions are exact: `bh` accepts the version strings `2.7.7` and `2.3.5` and nothing else,
older or newer. Dolt 2.4.x to 2.7.6 and any 2.7.x after 2.7.7 were not run.

### What 2.7.7 was tested on

x86_64 Linux with bd 1.3.4 (bh-2uwj1, bh-rvznw, bh-6q7g3; the reports are in
[`docs/spikes/`](spikes/)). Every store was a disposable one created for the test. The toolchain
ships two bd releases, one per channel (bh-evydg6), both with Dolt 2.7.7: `stable` ships bd 1.3.4
(the tested pair above) and `latest` ships bd 1.4.2 (bd 1.4.x needs Dolt 2.6 or newer). bd 1.4.0
was proved on scratch stores by the migration rehearsal
([bh-wu4iq3](spikes/bh-wu4iq3-bd-1-4-0-migration-rehearsal.md)) and the test lane
([bh-2jtgy2](spikes/bh-2jtgy2-bd-1-4-0-test-lane.md)); 1.4.2 was run in the same lane on fresh
stores (bh-jwmdl7). Which bd a store needs is the store's schema, not the channel: a store
migrated to v74 needs bd 1.4.0 or newer.

| Setup | Dolt 2.7.7 |
|---|---|
| A hive's own bd-managed `sql-server` | recommended |
| bd's shared server serving several hives | recommended (tested with four hives) |
| HQ over SQL, `bh`'s side | accepted from 0.42.1; the server stays on 2.3.5 (above) |
| hq-service | not run; it refuses 2.7.7 |
| TLS listeners and `REQUIRE SSL` accounts | recommended (the same as 2.3.5 in every case tested) |
| `s3://` remotes | tested only against a local S3-compatible stand-in, not real S3 |
| `aws://` remotes | not recommended: tested only against a local stand-in, and 2.3.5 restoring an `aws://` backup made by 2.7.7 was not run |
| Replicas of one hive on 2.3.5 and on 2.7.7 at the same time | not tested |
| bd 1.3.0 with 2.7.7 | some lanes passed in bh-2uwj1; use bd 1.3.4 (stable) or 1.4.2 (latest) |
| arm64 Linux and macOS | not run; the flake pins those archives by GitHub's published digest |
| Going back from 2.7.7 to 2.3.5 | worked in every case measured: archive files, a journal cut by a crash, remotes and backups on `file://`, stores first made by 2.2.3 and 2.3.1 |
| Large or long-lived real stores, stores first made before Dolt 2.2.3, more than four hives on one shared server, clients reaching a server over the network, a long soak, and the unit and stateful suites on 2.7.7 | not tested |

What is different on 2.7.7:

- **The write guard** refuses exactly what it refuses on 2.3.5. It leaves one mark per written
  row instead of one per statement, which adds about 90 bytes of pushed history per row in a
  multi-row statement. bd writes one row per statement, so bd's own writes do not change.
- **Server globals.** A login without `SUPER` can no longer run `SET GLOBAL` or `SET PERSIST`
  (error 1227); `SUPER` logins (root) still can. The watchdog's `persist` probe, run as a login
  without `SUPER`, is then refused before the read-only root is consulted, so its pass does not
  test the root. Use a `SUPER` login or `root-check` for that
  ([DOLT-SERVER-HARDENING.md](DOLT-SERVER-HARDENING.md#the-persist-check), bh-e4l83j).

### What "best effort" means for 2.3.5

- `bh` accepts 2.3.5 wherever it did before: the HQ SQL identity check, the fence canary range
  and its 2.3.5 trigger profile, and the tests that record what each measured version does
  (`DOLT_PROFILES` in `tests/harness/trigger_canary.py`, `MEASURED_DOLT_SEMANTICS` in
  `packages/beadhive-hq-storage-dolt/tests/test_dolt_semantics_int.py`, `MEASURED_TLS_PLACEMENT`
  in `tests/test_dolt_tls_placement_int.py`; each fails on a version it does not list). A run
  on 2.3.5 is still judged against what 2.3.5 does, and no fence or write-guard check was
  weakened for it.
- What is no longer promised is that a release was tested on 2.3.5. The tests run on whatever
  `dolt` comes first on the `PATH` of the host running them. Once those hosts move to 2.7.7,
  2.3.5 is exercised only where someone runs the tests on a 2.3.5 binary, and changes made after
  this move may be measured on 2.7.7 only.
- The fence canary names the Dolt it ran on and warns (`ToolchainPinMismatch`) when that is not
  the pin, so a run on 2.3.5 is not mistaken for evidence about 2.7.7. Until a host's toolchain
  moves, its tests run on 2.3.5: the test sandbox (`scripts/hermetic.sh`) takes `dolt` from the
  host's `PATH`, which on a Nix-managed host is usually the toolchain in the user's Nix profile
(a binary placed earlier on `PATH` wins). The
  canary, which every full integration run includes, says so with `ToolchainPinMismatch`; the
  other tests do not.

## The store engine

Every hive's issue data lives in a Dolt database. **Since 0.8.0, a newly onboarded hive lands
on `bd`'s own shared `dolt sql-server`** — one server per host, spawned and supervised by `bd`
itself, listening on `127.0.0.1:3308`, with each database under
`~/.beads/shared-server/dolt/<database>`. This is mode (a) of
[dolt-server-mode-adr.md](design/dolt-server-mode-adr.md), and it is the fleet's target mode,
not a per-hive opt-in.

There is nothing to start. `bd` auto-starts the shared server when a command needs it, and
`bh hive init` / `bh hq init` set the mode as part of onboarding — `dolt_mode: "server"` in the
hive's `.beads/metadata.json`, `dolt.shared-server: true` in its `.beads/config.yaml`.

**The older mode is embedded**: an in-process engine under the repo's own
`.beads/embeddeddolt/`, one exclusive file lock per store, no server and no liveness question.
Hives created before 0.8.0 are embedded and **stay embedded across an upgrade** — re-running
onboarding never moves one. Moving them is `bh hive migrate-storage`'s job; see
[UPGRADING.md](UPGRADING.md#07x--080--the-store-engine-moves-to-bds-shared-dolt-server).

Either way, distribution is unchanged and git-native: issue history travels as `refs/dolt/data`
on each repo's own git remote, and the cross-hive view is the [hub](HUB.md) on disk. Storage
mode is a *local* engine choice; it is not where your data is published.

That is the **default**, not a guarantee for every store. A hive that declares
`managed_repos[*].stores` ([two-store-scope-adr.md](design/two-store-scope-adr.md)) keeps its
private internal store on an HQ remote descriptor (S3 first), and only its public store may ride
the code origin's `refs/dolt/data`. Diagnostics name each store's transport: `git-ref` stores
get the Git-ref ahead/behind checks; descriptor stores report `unknown`, because no read-only
proof exists for them. The epoch fence (`refs/bh/epoch`) is a Git ref, so it is **advisory**
for a non-Git store — and even for Git stores it is reserve-push-verify, not atomic with the
data push (`bh-tfapu`).

### Which mode is this hive on

The persisted answer is a filesystem fact, never a live probe — `bh` reads
`.beads/metadata.json`, because `bd dolt status --json` is ambiguous by mode (it has been
measured reporting `"running": false` for a live server answering real queries).

```sh
bh doctor          # store engine section: mode per hive + one endpoint probe
bh hive ready      # same check, scoped to one hive
```

Server mode is the only mode that can be *down*, so those two report it: a real socket probe of
`127.0.0.1:3308` (override with `bd`'s own `BEADS_DOLT_SERVER_HOST` / `BEADS_DOLT_SERVER_PORT`),
plus an engine/metadata mismatch check — a hive whose config says shared-server while its
metadata still says embedded is drift worth knowing about, not a cosmetic disagreement. The
behavior-on-down decision is
[dolt-store-engine-liveness-adr.md](design/dolt-store-engine-liveness-adr.md).

### Why the move

Measured on one machine, 2026-08-03 — full method and caveats in the ADR and in
[bh-00cq](spikes/bh-00cq-external-dolt-sql-server.md):

| | embedded | shared |
|---|---|---|
| 5 readers + 1 writer, median of 3 | 3.456 s | **0.720 s** |
| engine-open + query, A/B on identical cloned data | 187 ms | **55 ms** |
| cold 306 MB clone from the production remote | hung past 240 s | 10 s |
| fleet disk (22 hives × `.beads/embeddeddolt`) | ~2.8 GB | reclaimed |

Each hive running a Beads service (`bd serve`) also draws connections from this shared server; see
[Beads service](BEADS-SERVICE.md#database-connections-under-load) before enabling many.

## The optional central server

A standalone Dolt SQL server you can run locally under compose (module: `dolt.py`). It is
**optional infra** — `bh` does not require it, and it is *not* what the section above describes.
`bh dolt up` does not serve your hives; `bd`'s shared server already does that.

### When you'd want it

Stand this up only for a **shared/central backend** (e.g. a homelab host several machines
connect to), a **backup Dolt remote** independent of the git mirror, or to host the hub on a
server. Pointing hives at *this* server — an external endpoint rather than the per-host shared
one — is mode (c) in the ADR: still unimplemented, tracked as `bh-z41i` ((c)-local) and
`bh-3mik` ((c)-remote), both downstream of mode (a).

### Commands

```sh
bh dolt up          # backend ensure-up → compose up -d → provision
bh dolt provision   # wait for the app user, then GRANT privileges (idempotent)
bh dolt down
bh dolt logs | ps | sql
```

- **`up`** starts the container runtime (per backend), brings up the compose service, then
  provisions. **`provision`** waits for the beads app user to accept connections (the Dolt
  image creates it *after* the server starts listening), then grants it privileges.
- Config: `~/.beadhive/docker-compose.yml` + `~/.beadhive/.env` (database defaults to `workspace`, app
  user `beads`). Scaffold with `bh config init`.

### Moving an existing central server

The bundled compose template runs `dolthub/dolt-sql-server:2.7.7`, the
[supported Dolt version](#supported-dolt-version). The 0.42.0 template named `2.3.5`, and
earlier ones `latest`. A server started from the 2.7.7 image has not been tested: the tag exists
and the qualification used the release binary, not the image.

`bh` writes `docker-compose.yml` only when it is missing, so upgrading `bh` does not change a
copy you already have. A copy that names `2.3.5` keeps working (best effort); to move it to
2.7.7, follow
[the 2.7.7 upgrade note](UPGRADING.md#0420--0421--the-toolchain-moves-to-dolt-277). If
yours names `latest` or another image, follow
[the older upgrade note](UPGRADING.md#the-central-server-template-names-dolt-235-bh-ya8hk)
**before** you edit it. A server that ran `latest` may have run a newer Dolt on its data, so the
move can be a downgrade: check the version and back up first.

### Zombie servers, and which source of truth wins

A `dolt sql-server` whose datadir has been **unlinked underneath it** keeps listening and keeps
answering the MySQL handshake. Every liveness probe bh had was a probe of the *port*, so a zombie
reported `✓ reachable` — truthfully, and uselessly. One on `beadhive-factory` started 2026-08-05,
**survived a deliberate host wipe and reinstall**, and kept serving 127.0.0.1:3308 from a
directory that no longer existed.

`bh doctor`'s **Store Engine** section now inventories every running server:

```text
  dolt servers on this host: 6
    ✓ pid 1595647  [shared]  /home/bees/.beads/shared-server/dolt
    ✓ pid 1161710  [cache]   /home/bees/.beadhive/cache/github/briancripe/agentic-git-flow/.beads/dolt
    ✗ pid 8080     [shared]  /home/bees/.beads/shared-server/dolt  ← DATADIR IS GONE (zombie)
  reconciliation: dolt.backend=docker, shared-server dir present (/home/bees/.beads/shared-server)
    authoritative: the running process — …
```

Three things can disagree about the store engine, and bh now says **which one it believes**:

| source | states | authority |
|---|---|---|
| `dolt.backend` in config | an *intention* | lowest |
| the shared-server directory | what was *laid down* | middle |
| the running process | what is *happening* | **authoritative** |

The running process wins because it is the only one that can be serving queries right now — on
the host above, config said `docker` and the filesystem said "no shared-server directory" while a
native nix dolt was answering on 3308.

The `[cache]` row is a category nothing previously named: **bd starts one server per hydrated
cache hive as well as the shared one**, so "how many dolt servers should be running here" had no
stated answer at all, and eight live processes could not be sorted into fleet vs leak.

`bh host provision` fails its verify step while a zombie is running, so re-provisioning a wiped
host cannot silently adopt a dead datadir. It **detects and refuses**; it does not kill or
restart. `bd dolt stop` cannot stop the shared server (bd calls it *external* and refuses), so
the remedy is a SIGTERM to the pid `bh doctor` now shows you, then a restart from the `--config`
path it printed alongside.

### Pluggable container backend

Chosen by `dolt.backend` in `config.yaml` — a thin dispatch, not a plugin framework:

| backend | pre-step before compose | runtime |
|---|---|---|
| `colima` | `colima start` if not running (mac VM) | docker |
| `docker` | none (native daemon assumed) | docker |
| `podman` | `podman machine start` | podman |
| `none` | none (server managed elsewhere) | docker |

The compose command is auto-detected (`docker compose`, else `docker-compose`; `podman
compose` for podman) and overridable via `dolt.compose`. Adding a backend is a few lines in
`dolt.py` — no new file.
