# Authenticated host daemon

The unified host daemon is an opt-in network surface. Direct `bh`/`bd` CLI and MCP stdio remain
daemon-independent. The checked consumer record is
[`live-contract.json`](../tests/fixtures/host_daemon/v1/live-contract.json); it is the endpoint
handoff for `bhui-unkw` and the input to `bhui-61s9.11`.

Its live composition proof starts the product application on a real pre-bound Uvicorn TCP
listener over a real `bd` hive, then concurrently exercises direct `bh`, MCP stdio, authenticated
HTTP MCP, and operator REST. The deterministic `durable-append-held` barrier keeps an authenticated
SSE subscription, sessionful HTTP MCP, and MCP stdio open while the BAML publication is pending;
the proof performs a guarded `config_set`, direct CLI read, stdio discovery, and REST reads before
releasing the durable append. It checks `durable-ack-before-sse`, exact activity identity and
payload, and same-epoch contiguous cursor order. The `refusal-cli-stdio-refusal` outage sequence
stops and joins Uvicorn, observes TCP refusal, starts fresh direct-CLI and stdio clients, then
observes refusal again so neither client can hide an auto-start or listener rebind. Finally it
checks FastMCP, credential-session, operator-SSE, state-broker, telemetry, and Uvicorn teardown.
The fixture's evidence node IDs are validated with pytest collection rather than treated as
unchecked prose.

## Install and credentials

Install Beadhive normally, initialize `BH_HOME`, and create one owner-only verifier file outside
the repository. Provisioning returns a bearer once; store that bearer in the client secret store,
not in config, shell history, a URL, logs, or this fixture. The verifier file itself contains only
digests and must remain mode `0600`.

```python
from pathlib import Path
from time import time

from beadhive.daemon_auth import provision_credential_file
from beadhive.daemon_contract import AuthScope

credential = provision_credential_file(
    Path("/absolute/private/path/daemon-credentials.json"),
    credential_id="operator-ui",
    audience="beadhive-host",
    principal="operator:local",
    scopes=(AuthScope.OPERATOR_READ,),
    expires_at=int(time()) + 86400,
)
# Transfer this one-time value directly into the client secret store.
print(credential.bearer.reveal_for_authority())
```

Keep the verifier in a durable, owner-only location such as `BH_HOME`, never under a temporary
directory (`/tmp`, `/var/tmp`, `TMPDIR`, macOS `/var/folders`): a reboot or upgrade clears those,
and the daemon then cannot start. `bh config set host.daemon.auth.credential_file` refuses such a
path. `bh doctor`, `bh setup check` and `bh host daemon serve` name a missing verifier with this
recipe, and warn about one that still exists under a temporary directory.

Provision separate credentials for `mcp:control`, `operator:read`, `activity:publish`, and
`terminal:attach`; one scope never implies another. Configure the absolute verifier path and the
exact browser origin in the host-scoped configuration:

```yaml
host:
  daemon:
    enabled: true
    bind: 127.0.0.1
    port: 8420
    auth:
      credential_file: /absolute/private/path/daemon-credentials.json
    cors:
      allowed_origins: ["http://127.0.0.1:3000"]
    http:
      allowed_hosts: ["127.0.0.1"]
    mcp:
      mode: sessionful
```

Use `bh host daemon install`, then `bh host daemon start` and `bh host daemon status`. On macOS
this installs a per-user LaunchAgent. On Linux it installs a persistent `systemd --user` unit only
when the user manager/linger capability is available. Containers supervise the daemon as their
main workload; they do not run an OS supervisor inside the container.

The generated unit carries `HOME` and `BH_HOME` (and `GIT_WORKSPACE` when set) from the installing
environment and a `WorkingDirectory` of that `HOME`, because a LaunchAgent inherits no login shell.
Reinstalling over an existing unit keeps the operator's environment variables, `WorkingDirectory`
and extra LaunchAgent keys; a `systemd` directive bh does not generate makes the install refuse
with a diff instead of dropping it. The heartbeat sender's units
(`bh _service heartbeat-sender units --install`) follow the same rule; their `--replace`
flag overwrites deliberately.

### Units follow the installed release (bh-3n5p1h)

A generated unit names a stable **entry point**, never the installing interpreter: the daemon
unit runs `bh-host-daemon` (or `bh _service host-daemon` when the stable directory links only
`bh`, as a per-release env on macOS does) and the heartbeat units run
`bh _service heartbeat-sender <verb>`, by
the unresolved path the operator reaches bh through (for example `~/.local/bin/bh`, or the Rust
front door's link). The entry point picks its payload each time the unit starts, so a unit keeps
following the installed release after an upgrade instead of pinning the release that wrote it.
The path is chosen in this order:

| Source | When |
|---|---|
| `BH_UNIT_BIN_DIR` (env) | Set: the directory holding the entry points (for example a future `~/.beadhive/current/bin`). Used as is. |
| the path bh was started through | `sys.argv[0]`, when it names an entry point (`bh host daemon install`). |
| `PATH` | The `bh` found there (and its sibling entry points), when it belongs to the running install or is the native Rust front door. |
| the install's own `bin` | Last resort, with a warning on stderr: stable for a `uv tool` install, versioned for a per-release virtualenv. |

The heartbeat units' `PATH` is generated as well, never copied from the installing shell
(bh-nopyf): the entry point's directory, then `BH_UNIT_PATH_EXTRA` (`:`-separated, explicit
extras), then the system directories (`/usr/local/bin:/usr/bin:/bin`; on macOS also
`/opt/homebrew/bin`, `/usr/sbin`, `/sbin`). Reinstalling keeps an installed unit's `PATH` like
any other operator value, so pass `--replace` once to drop a snapshotted shell `PATH`.

Units written before 0.45.0 name a versioned interpreter. Regenerate them once with
`bh _service heartbeat-sender units --install` and `bh host daemon install`.

**Rollback:** units regenerated this way run `bh _service ...`, which releases before 0.45.0 do
not have. If the stable `bh` is rolled back below 0.45.0, those units fail to start until they
are regenerated by that older release (`python -m beadhive.heartbeat_sender units --install
--replace` with its interpreter, and its `bh host daemon install`).

### Which release each process runs

`bh --version` names the CLI only. Each long-running bh process (the heartbeat beat, conformance
job and session renewal, the host daemon, the Frame Bridge) records its own package version in
`$BH_HOME/processes/<role>.json` when it starts (a resident process removes it on a clean exit,
and on Linux the record carries the pid's start time, so a reused pid is not mistaken for it),
and the conformance cache carries the release
that measured it (`release`). `bh doctor` warns about, and `bh host eligible` (for this host)
lists under `stale_processes`, every live process and installed bh unit on an older release than
the installed CLI. A process from before 0.45.0 writes no record and is not flagged; its unit
file still is, from the release its program path runs.

The factory Frame Bridge (`deploy/systemd/beadhive-frame-bridge@factory.service`) runs in its own
env and account and writes no record bh can read. Its system unit in `/etc/systemd/system` is
read (never written) for the release its interpreter's env holds and reported by `bh doctor`;
it is not counted as a fleet-config reader.

## Opt-in migration

Keep existing clients on MCP stdio while bringing up the authenticated listener. Validate
`/health`, then authenticate `/openapi.json` and `/api/v1/factory`. Move one client at a time to
`/mcp`; sessionful is the default and stateless is supported when notifications are unnecessary.
An HTTP failure never silently starts a daemon or falls back. Keep the original stdio client
configuration until the HTTP consumer has passed reconnect and restart checks.

Loopback still requires authentication. A non-loopback bind additionally requires direct TLS or
an explicitly trusted TLS-terminating proxy. CORS origins, HTTP `Host`, WebSocket `Origin`, and
trusted proxy addresses are exact allowlists; bearer credentials travel only in the
`Authorization` header.

## Exact UI endpoint recipe

Use base URL `http://127.0.0.1:8420` for the local authenticated profile and encode the two slashes
in `github/beadhive/beadhive` as uppercase `%2F` when inserting the canonical hive path value.

1. `GET /api/v1/factory` with `operator:read`; select the exact `hiveId` and its `encodedHiveId`.
2. Optionally page `GET /api/v1/factory/hives` for bounded queue counts and availability.
3. `GET /api/v1/hives/{encodedHiveId}/snapshot` with `operator:read`; render it before live data
   and retain its `cursor` (`subscriptionId`, `producerEpoch`, and `sequence`).
4. Open `GET /api/v1/hives/{encodedHiveId}/events` with `operator:read`. Resume with either
   `Last-Event-ID: {producerEpoch}:{sequence}` or byte-identical `?after=...`, never conflicting
   values. The SSE `id` must match the event payload. On `409`, `reset`, a gap, or an epoch change,
   discard live state, fetch a new snapshot, and create one new subscription.
5. Read `GET /api/v1/runs/{encodedRunId}/activity` with `operator:read`. BAML, Hitch, and Beadhive
   publish to the same route with `activity:publish`, an exact path/payload run ID, and a stable
   idempotency key. Treat only durable `created` or `duplicate` acknowledgement as success.
6. Discover MCP tools at `/mcp`; MCP schema discovery, not OpenAPI, owns their schemas.

The terminal routes intentionally return `terminal.unavailable` with
`code=pty_verdict_pending` and `verdictBead=bh-lx6e.3`. Do not manufacture terminal availability.

## Readiness

`bh host daemon status`, `bh doctor` and hive readiness read the daemon's authenticated
`/api/v1/factory` readiness with a request budget of 2 seconds by default. Set
`host.daemon.status.readiness_timeout_seconds` (or `BH_HOST_DAEMON_READINESS_TIMEOUT` for one
shell; it wins) to wait longer, up to 300 seconds. When the budget runs out the status is
`readiness-unknown` with `readiness unknown (timeout after Ns)` and reason `readiness_timeout`:
the daemon is running, its aggregate is simply slow. It is not reported as a failure.

The aggregate has four dependencies: `hq`, `dolt`, `bead-state` and `run-journals`. Until the
operator decides whether a host role or profile scopes any of them out (bh-7vqse), every
dependency applies on every host, and the rule for an operator (non-factory) host is
conservative: it reports `degraded`, never `ready`, when it carries less than a factory does.
These reasons are expected there and need no action:

| Dependency | Reason | Why an operator host shows it |
| --- | --- | --- |
| `dolt` | `partial_dolt_availability` | only some registered hives are served locally |
| `bead-state` | `partial_hive_availability`, `stale_data` | some hive sources are not checked out |
| `run-journals` | `degraded` with any reason | few or no dispatched runs to journal |
| `run-journals` | `run_journals_stale` | the last run is older than the stale bound |

`hq` not `ready`, or any other dependency `unavailable`, is a real fault on every host. A factory
host must report `ready`.

## Beads service supervision

When a hive is enabled with `bh host beads enable`, the daemon also supervises that hive's
`bd serve`. Commands, files, measured cost, and shared-Dolt connection limits are in
[Beads service](BEADS-SERVICE.md).

## Daemon-down behavior

Direct CLI and MCP stdio continue against their configured stores. MCP HTTP, operator REST and
OpenAPI are unavailable. SSE disconnects and later replays a retained cursor or resnapshots.
Activity publishers retain a bounded idempotent retry until success or explicit expiry/drop.
Daemon restart invalidates HTTP MCP sessions and changes the producer epoch when continuity cannot
be proved; clients create a new MCP session and follow the snapshot/reset rule above.

The listener is not a complete remote-HQ transport: under `bh-pc2a.30`, HQ bootstrap and sync are
still SSH-only, so an HTTPS-token-only container cannot sync HQ. Run those operations from a host.

## Release switching

How the daemon is upgraded in place, with one `current` release pointer, the daemon as the only
managed unit (beat, session renew and conformance inside it), a health-gated switch with
automatic rollback and a one-frame-at-a-time fleet rollout, is decided in
[host-runtime-release-pointer-adr.md](design/host-runtime-release-pointer-adr.md) (`bh-yc4ooz`,
accepted 2026-12-04). The on-disk contract (files, `switch.json` states, write order,
`runtime.json`) is [HOST-RUNTIME.md](HOST-RUNTIME.md).

The manual half is in place on a non-frame host (`bh-vukgy5`): `bh host runtime stage <v>` builds
and seals `$BH_HOME/releases/<v>`, and `bh host runtime switch`, `confirm`, `rollback`, `prune`
and `status` run the release pointer (`$BH_HOME/launcher/bh-host-launch`); see
[HOST-RUNTIME.md, Operator verbs](HOST-RUNTIME.md#operator-verbs).

**Adoption** (`bh-2x5kma`; [HOST-RUNTIME.md, Adoption](HOST-RUNTIME.md#adoption)). The daemon
unit runs through `current` only after `bh host runtime adopt`, which creates `current` (staging
the running version when there is none), the `<bin>` and `~/.local/bin` links and the launcher,
and rewrites the unit to run `$BH_HOME/launcher/bh-host-launch` with `BH_UNIT_BIN_DIR` and an
unconditional restart: systemd `Restart=always`, launchd `KeepAlive: true` (a plain unit keeps
`Restart=on-failure` and `KeepAlive: {SuccessfulExit: false}`). A daemon run by an operator's
system unit (`beadhive-host.service`, the factory's shape) is adopted through one root drop-in
applied with `sudo -n`, never a second, per-user unit
([HOST-RUNTIME.md, System unit](HOST-RUNTIME.md#system-unit)). Until then a switch changes what
`<bin>` links and the launcher run, not the installed daemon unit. Everything adopt replaces is
kept, and `bh host runtime unadopt` restores the prior unit and links exactly; it depends on
that pre-adopt install still being present and refuses, naming what is gone, unless
`--force`. Non-frame hosts only: a frame refuses until per-artifact catalog rows exist, and a
non-frame host whose release is sealed `artifact_verified: false` must pass
`--allow-unverified-launcher`, recorded in the seal. Once adopted, `bh host daemon install`
refuses to overwrite the launcher-fronted unit;
`bh doctor` warns when an older binary's install verb overwrote it, and `adopt` repairs it. On
launchd, `bh host daemon stop` boots a launcher-fronted agent out (a signalled `KeepAlive: true`
job would be restarted) and `start` bootstraps it again.

The launcher itself is in place (`bh-luz16s`): `$BH_HOME/launcher/bh-host-launch` with no
subcommand is the program `adopt` will put in the daemon unit. On every start it reconciles the
switch record, then execs `current`'s `bin/bh-host-daemon`, or, while a switch is unconfirmed,
runs the new release's daemon as its child, counts its unplanned exits and hangs, and rolls the
switch back after `max_failures`; see [HOST-RUNTIME.md, The launcher](HOST-RUNTIME.md#the-launcher).
Its exit status is the daemon's. When the launcher itself cannot start, `bh host runtime
launcher-restore` (Python) puts `launcher/bh-host-launch.previous` back; adopt never replaces
an existing launcher, so its repair does not undo that.

The daemon carries the rest of the switch (`bh-gb9kb7`; [HOST-RUNTIME.md, The health
gate](HOST-RUNTIME.md#the-health-gate)):

- **The health gate.** While a switch is unconfirmed and the daemon runs its `to`, it confirms
  when it is ready, one conformance run of `to` is no worse than `from`'s and, on a frame, HQ
  accepted a beat; it rolls back only on an explicit verdict (HQ refused the beat: `hq-refused`; a
  conformance regression: `conformance-regression`), then exits 75 so the supervisor starts
  `from` (the adopted unit must use systemd `Restart=always` or launchd
  `KeepAlive: true`); anything inconclusive holds the switch at `gate_s`. It reports `ready`
  only for the attempt the launcher started it for (`BH_HOST_LAUNCH_NONCE`,
  `BH_HOST_LAUNCH_ATTEMPT`). An HQ outage, however long, holds
  and never rolls back; so does a release whose own HQ client is broken, which looks the same from
  inside (the documented blind spot). Every write is a `bh-host-launch` subcommand
  (`ready`, `confirm`, `hold`, `rollback`) with compare-and-set; the daemon writes no switch
  state itself.
- **Not ready on a config load failure.** During such a switch a config load failure (HQ or SQL
  unreachable, transport, I/O; not a schema refusal) keeps the daemon up on the HOST layer only,
  `/health` `ready: false` and every other route refused, reporting `load-inconclusive` and
  retrying the load every 10 s; when it loads, the same process starts the full daemon. Outside a
  switch a load failure still fails startup.
- **Control record refresh.** In every mode the daemon rewrites its control record every
  `min(30, ready_timeout_s / 4)` seconds, which the launcher's liveness rule reads.
- **Runtime alerts.** The daemon raises `held-max` (a `held` switch past `held_max`, once per
  held episode, cleared by confirm, rollback or a new switch), `crash-looping` (read only from
  the launcher's `start-history.json`; unreadable is reported as unknown and never fails health),
  and `sync-loop-unavailable` / `tenure-loop-unavailable` (a configured loop that could not be
  built). They change nothing; each is logged once, shown in `/health`'s additive `runtime` member
  (codes and times only) and in the control record's `runtime` member (outside its HMAC), and
  `bh host runtime status` shows a held switch's `held` time and the `held_max` alert; see
  [HOST-RUNTIME.md, Runtime alerts](HOST-RUNTIME.md#runtime-alerts).
- **Startup failure and Ctrl-C.** On the gated paths the daemon runs its own `uvicorn.Server`
  and ends as `uvicorn.run` does: a lifespan startup failure exits 3, never 0, and Ctrl-C ends
  it without a traceback. It reads `BH_HOST_LAUNCH_NONCE` and `BH_HOST_LAUNCH_ATTEMPT` once at
  start and removes them, so no subprocess it runs inherits them.
- **Config freeze.** `bh config set`/`unset` of the host partition refuse while the switch is
  `pending` or `held`, except under `rollback-refused`, where a write lands only if `from`'s
  `bh config validate` exits 0 on the result.

## Rollback

Stop the authenticated daemon, restore the prior host configuration and credential verifier, and
return HTTP MCP clients to MCP stdio. Operator clients remain visibly offline; do not point them at
fixtures or an embedded fallback. The Beadhive UI Node relay remains a test oracle and rollback
path through `bhui-61s9`; do not retire it in this cutover.

Release evidence has two distinct stages after this source lands:

1. `bh-q0lol` owns exact-final-tip real container 7/7 integration proof. That evidence closes this
   source integration boundary; it does not certify an unavailable external host.
2. The deferred `bh-hxbln` certification molecule owns Darwin LaunchAgent and persistent Linux
   `systemd --user` release certification through its executable real-host matrix `bh-hxbln.1`.
   That matrix must rerun all seven container cells. All cells must use the
   same exact release-candidate revision and complete within its seven-day freshness window.
   This required rerun establishes complete release-matrix coherence; it does not replace q0lol's
   proof or transfer its exact-final-tip container integration ownership.

This handoff makes no Darwin or persistent-Linux release claim; those targets remain release-gated
until the deferred matrix passes.
