# Beads service (`bd serve`)

Beadhive's API-first commands (starting with `bh work approve` / `bounce`, bh-bwnys) read and
write beads over the Beads v1.3 HTTP API instead of shelling out to `bd` for every call. That API
is served by `bd serve`. This page covers how Beadhive runs it, what it costs, and what to check
before running many of them against one shared Dolt server.

The binding decision is
[bh-ie41e.5](spikes/bh-ie41e.5-bd-serve-adoption-decision.md): one supervised service per hive,
bound to exactly that hive, loopback only, and **never started per request or per agent**. The
Beadhive host runtime owns it; commands never start, stop, or address `bd serve` themselves.

## How it runs

- **One service per hive, always on.** A hive's service runs until it is stopped. There is no
  lazy start on first use and no idle sleep or suspend.
- **Commands never start it.** A command that needs the API resolves the hive's running service.
  If none is running (or it is stale, not ready, or bound to a different workspace) an API-only
  command fails closed with `start it with bh host beads start --hive <hive>`. A cutover command
  does the same by default, and takes its `bd` route instead only when the hive opts in with
  `work.beads.route` (see [Which commands use it](#which-commands-use-it)).
- **Per hive, never fleet-wide by default.** `start`, `stop`, `run`, `enable`, and `disable` act
  on one hive (`--hive`, defaulting to the hive you are in). Only `status` takes `--all`.
  Turning services on across the fleet is a per-hive choice.
- **Server-mode hives only.** Beads 1.3 does not serve its API from an embedded-Dolt store; those
  hives are refused with a clear message. Beadhive does not support embedded Dolt on this path.

## Which commands use it

Two behaviors, decided per command before its first Beads operation:

- **Fail closed:** API-only commands. With no running service they refuse and name
  `bh host beads start`; there is no `bd` fallback. No `bh work` verb is API-only any
  more: `approve` and `bounce`, the last two, joined the cutover cohort below in bh-vx6qni.6. A
  hive that has not opted in sees the same refusal there by default.
- **Core only by default; `bd` only when the hive opts in:** the work and planning cohorts cut
  over to `beadhive-core` (bh-sy36q) — `assign`, `claim`, `resume`, `abandon`, submit's bead-state
  half, `approve` / `bounce`, `next`, unbounded `ready --json`, `schedule`, `bh plan file`, and
  the local loop's molecule, swarm, poll and routing reads. What they do when no capable service
  can be used (none running, an embedded-Dolt hive, a missing capability) is the hive's
  `work.beads.route` (bh-m36pc):

  | `work.beads.route` | No capable service |
  |---|---|
  | `api` (default) | The command fails closed with one `✗` line naming `bh host beads start --hive <hive>` and this key (exit 1). No `bd` route is selected. |
  | `api+cli-fallback` | The command takes its named `bd` compatibility route for the whole command, decided before the first Beads operation (the bh-sy36q.6 behavior). |
  | `cli` | Every cutover command takes its `bd` route, without resolving the service. |

  `approve` and `bounce` (bh-vx6qni.6) join this cohort. They were fail-closed-always under
  bh-ie41e.5 ("no `bd` fallback"); that is **narrowed for hives that opt in** — a hive on
  `cli` or `api+cli-fallback` runs them through `bd` (the issue read, the stale-label cleanup,
  the feedback comment, gate resolution and review state), so every write passes the open
  allow-list and prints the readiness warning. The default `api` is unchanged: with no service
  they still fail closed, now also naming this key. Off the writer under `open` +
  `work.integration.mode: shared` (lease held elsewhere) the bd route records review state as a
  label swap plus a comment event — `bounce` sets `review:changes-requested` (plus the feedback
  comment), `approve` sets `review:approved` and removes the stale `review:pending` — never
  `bd set-state`; with the lease missing or released the writes are refused. Anywhere else it
  uses `set-state`, as the API route does.

  Set it per hive (`managed_repos[].work.beads.route`) or globally (`work.beads.route`). An unknown
  value stops the command with exit 2. The `bd` route is never a retry: once a command has selected
  the API, a failing call is reported, not replayed through `bd`.

  For the 0.20.0 rollout, the HQ fleet configuration defaults to `api+cli-fallback` while services
  are commissioned across its managed hives. The `bh` hive has an explicit per-hive `api` override,
  so Beadhive development fails closed when its supervised Beads service is unavailable.

  Details: `packages/beadhive-core/README.md`, "CLI composition cutover".

- **The shell's own reads, while a session is open (bh-6jtufc):** once `assign`, `claim`,
  `resume`, `abandon`, submit's bead-state half, `approve` or `bounce` has opened its API session,
  the same command's other bead and config reads for that hive (`bd show`, `bd list --parent`,
  `bd config list` for the `bh.` policy rows, `bd config get`) are answered over it instead of
  spawning `bd`. Nothing opens a session for this, and a read the session cannot answer exactly
  as `bd` would still goes to `bd`: a `bd list` flag other than `--all` / `--include-infra`, a
  missing capability, or a setting the service redacts by name (it withholds keys containing
  `token`, `secret`, `password` or an API-key spelling, `bh.pairing.secret_scan.*` included),
  or a settings list that comes back paged. A checkout this frame forwards
  (`bh hive forward point`) binds nothing: its `bd` reads and writes go to the primary, so the
  session's reads would lag them. A read that fails over the session is not retried through `bd`.

## Commands

| Command | What it does |
|---|---|
| `bh host beads start` | Start a detached `bd serve` for the hive. Idempotent: a second start reports the running one. |
| `bh host beads stop` | `SIGTERM`, then `SIGKILL` after the stop budget, and remove the record. If a foreground `run` owns the service it signals that supervisor; if the host daemon owns it, it refuses and points to `disable`. |
| `bh host beads status [--all]` | Report `absent`, `stale`, `mismatch`, `unready`, or `running` (context-verified) per hive. Exits non-zero unless every reported hive is running. |
| `bh host beads run` | Foreground supervisor: keeps the service alive with bounded backoff (0.5 s doubling, capped at 30 s, gives up after 5 consecutive failures; the count resets after 60 s healthy). The shape a systemd unit or an operator terminal runs. |
| `bh host beads enable` / `disable` | Record or remove a durable intent. While the authenticated host daemon runs, it checks intents every 2 s and starts, adopts, or stops the service as its child with the same backoff. With no enabled hive the daemon supervises nothing. |

All accept `--json`. Who owns the service on Factory hosts (systemd unit versus host-daemon
child) is not decided here; it belongs to `bh-infra-920k.2`. Both owners write the same record, so
consumers do not care which one is running.

A hardened system service must allow the supervised child's external Dolt gate to be
writable as well as `$BH_HOME`. For example, a host using
`BEADS_SHARED_SERVER_DIR=/data/bees/beads/shared-server` needs that environment value in
the unit and `ReadWritePaths=/data/bees/beads/shared-server/dolt.gate.lock`, with the gate
file already created and owned by the service account. Retain `ProtectSystem=strict` and
the existing `$BH_HOME` write boundary; do not grant all of `/data` or the Dolt data tree.
Beads also acquires `<hive repository>/.beads.gate.lock`: repositories beneath `$BH_HOME`
already have that write permission, while an external read-only repository needs its
existing gate file listed separately in `ReadWritePaths`. Both exact gate files must
remain writable; a readiness success accompanied by an ungated warning is incomplete.
The child starts with its hive repository as cwd as well as `bd -C`, so the service
manager's working directory does not affect Git workspace discovery.

Daemon supervision publishes token-free `supervision.json` diagnostics beside its
intent. `bh host beads status --json` includes the last supervisor state, failure count,
and error in `supervision`; when no verified endpoint is running, text and JSON `detail`
also name that failure, including an exhausted restart budget. Removing the intent
stops displaying its previous diagnostics. After adjusting a system unit, reload the
manager, restart the host daemon, and require a context-verified `running` status.

## Files

Everything lives under `$BH_HOME/run/beads-serve/<sanitized hive key>/`:

| File | Contents |
|---|---|
| `endpoint.json` | Address, port, token-file path, project id, database, `bd` executable and version, pid, supervisor, start time. Mode `0600`, written atomically. **Never contains the token.** |
| `token` | Bearer token, mode `0600`, in a `0700` directory. Minted once; not rotated yet. |
| `serve.lock`, `serve.log` | Start/stop serialization and the service's log. |
| `supervise.json` | The daemon intent written by `enable`. |
| `supervision.json` | Last daemon supervision state, failure count, and diagnostic; no bearer token. |

Consumers call `host_beads.resolve_session(main, capabilities, entry=...)`. It checks the
endpoint record, the serving process and the store identity, and returns a `BeadsSession`; opening
it does the health, context, capability and readiness checks once. Either step raises
`ServiceUnavailable` when the service cannot be used (`HiveNotServable` for embedded Dolt).
Passing the `entry` from `worktree.locate` skips a registry lookup worth about 0.44 s.

`bh work assign`, `claim`, `resume`, `submit`, `approve` and `bounce` run inside
`host_beads.command_sessions()`, which opens one session per store and hands it to every caller
until the command ends. Only the connection is shared; every read is still sent. A session is
reused only for the same store, address, serving process and token, so a restart or a rotated token
gets a new one. A shared session that fails a parent-link read is replaced once; a write is never
sent again. Every other caller, the host daemon included, gets its own session.

## Cost

Measured 2026-09-26 on one server-mode hive (Beads 1.3.0, bd's shared Dolt server), one service
idle for about 70 s after start, no requests:

| Metric | Idle `bd serve` |
|---|---|
| Resident memory (RSS) | 96.7 MiB, flat over 60 s |
| Proportional share (PSS) | 63 MiB |
| Private (unshared) memory | about 25 MiB |
| Shared clean memory | about 70 MiB, the `bd` binary's pages, shared by every `bd` process of the same build |
| CPU | effectively zero (0.2 % at 60 s; 0 CPU-seconds over 68 s) |
| Threads | 18 |
| Upstream database connections | 1 |

Latency: a cold start becomes ready in 2.5–2.7 s, once per hive. Resolving and connecting to a
running service takes about 110 ms warm (235 ms on first call). The per-command spawn this
replaces cost 1.2–1.8 s on every call.

### Many hives on one host

Each additional idle service costs roughly its private memory, about 25 MiB; the ~70 MiB of
binary pages are paid once. Twenty idle hives are therefore about 0.5–0.6 GB in practice. Summing
RSS per process would suggest about 2 GB, which double-counts the shared pages. Idle CPU is
negligible, so running 20 or more always-on services does not need suspension.

The rollout gate in the [bd serve benchmark](spikes/bh-ie41e.4-bd-serve-benchmark.md) is at most
**100 MiB idle RSS** and at most **two steady-state database connections** per idle service. One
idle sample is within both, but 96.7 MiB RSS is close to the ceiling. Busy RSS, growth across
restarts, and fleet-scale behavior are **not measured yet**; measure them before a fleet rollout.

## Database connections under load

On a server-mode host every hive's store is a database in `bd`'s shared `dolt sql-server` (see
[Dolt](DOLT.md#the-store-engine)). `bd serve` does not connect to Dolt directly; it connects
through `bd`'s database proxy (`bd db-proxy-child`), which fronts the shared server on
`127.0.0.1:3308`. So every hive's service ultimately draws on **one** Dolt server.

An idle service holds one connection. Under load each service may open up to its own pool limit.
Beads 1.3 logs a pool of **20 open / 16 idle** database connections per service, plus 16
in-flight requests and 64 client connections. The worst case against the shared server is
therefore about:

```text
hives with a running service × 20 open connections
+ every other bd / bh client connecting at the same time
```

Twenty busy hives can reach roughly 400 connections from the services alone. Before enabling
services across many hives on one host, check the shared server's limit and current use:

```sql
-- against the shared Dolt server (127.0.0.1:3308)
SHOW VARIABLES LIKE 'max_connections';
SHOW STATUS LIKE 'Threads_connected';
SHOW STATUS LIKE 'Max_used_connections';
```

`~/.beads/shared-server/dolt-server-config.yaml` sets no `listener.max_connections` today, so
Dolt's built-in default applies; confirm the effective value with the query above rather than
assuming it. If the worst case can exceed it, raise `listener.max_connections` in that config (bd
owns the server, so coordinate with its restart) or cap how many hives run a service on the host.
Watch `Max_used_connections` during a busy period to see real headroom.

## Recovery when start is refused

`bh host beads start` refuses rather than duplicate a live process it cannot prove is this
hive's service, and consumers (`route=api`) fail closed with `start it with ...`. When start
itself is refused or fails, walk the ladder `status -> stop -> start`; the refusal prints it
and names the failed check.

1. `bh host beads status --hive <hive>` reports the state and detail.
2. `bh host beads stop --hive <hive>` removes the record and ends the process.
3. `bh host beads start --hive <hive>` publishes a fresh, context-verified service.

**Stale endpoint** (`stale`): the recorded pid is gone, the record is unreadable, or it is
marked stale. Stop removes the record; start then replaces it. A start that reports "alive but
stale" means a live process still holds the slot, so stop it first.

**Workspace mismatch** (`mismatch`): the service answers for another project, database or
repository (for example after a hive was re-cloned, moved, or its database renamed). Start
refuses with `bd serve pid N is alive but mismatch: ...`; stop it, check
`.beads/metadata.json` matches the hive you meant, then start.

If stop says the service is supervised by the host daemon, run
`bh host beads disable --hive <hive>` first (and `enable` again afterwards). An `unready`
service that stays unready after a restart: read the log named in the start failure, and
check the database is up.

## Known limits

- Readiness is checked at start; afterwards the supervisor checks liveness only, so a database
  outage does not restart the service (consistent with the spike's `db_unavailable` handling).
- The token is not rotated; there is no rotation command yet.
- A detached service later adopted by the daemon keeps supervisor `none` in its record.
- `bh host beads status` takes about 4 s, mostly CLI startup and the registry lookup.
