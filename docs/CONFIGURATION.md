# Configuration

Everything `bh` owns on a machine lives under **`~/.beadhive/`** (module: `config.py`).

## Locations & env vars

| Thing | Default | Override | Notes |
|---|---|---|---|
| home | `~/.beadhive/` | `BH_HOME` (legacy alias `WS_HOME`) | base for everything below |
| config | `~/.beadhive/config.yaml` | `BH_CONFIG` (legacy alias `WS_CONFIG`) | host-local config (this file) |
| HQ directory | `~/.beadhive/hq/` | `BH_HQ` (legacy alias `WS_HQ`) > host config `hq.path` > `<BH_HOME>/hq` | Precedence is env, then config, then default. HQ-adjacent state (HQ backups in `backups/hq`, `hq-backups`, `state/hq-fleet-authority-mode.json`, `hq-beadyard-adoptions`) lives beside the resolved HQ directory (its parent) only when `hq.path` is the source of the HQ location (use an absolute path; a relative value is taken as-is). With `BH_HQ` set, or with neither set, it stays under `BH_HOME` exactly as before, so an upgrade never strands existing state |
| Git-mode fleet config | `~/.beadhive/hq/fleet.yaml` | via `BH_HQ` (legacy alias `WS_HQ`) / `hq.path` | Git compatibility source; SQL mode reads the selected committed central snapshot |
| hub | `~/.beadhive/hub/` | `BH_HUB` (legacy alias `WS_HUB`) | cross-hive aggregation hub (built by `bh sync`) — [HUB](HUB.md) |
| cache | `~/.beadhive/cache/` | `BH_CACHE` (legacy alias `WS_CACHE`) | minimal-clone caches for uncloned hives |
| generated docs | `~/.beadhive/labels.md` | — | `bh label docs` output |
| dolt env | `~/.beadhive/.env` | — | [DOLT](DOLT.md) server secrets |
| dolt compose | `~/.beadhive/docker-compose.yml` | — | [DOLT](DOLT.md) |

### Native fallback counter (opt-in)

The Rust `bh` shim can append one line per invocation (`native` or `delegated`, plus the
operation) to `<BH_HOME>/native/invocations.log`, the data behind the invocation fallback share
(`scripts/native-fallback-share.py --home <BH_HOME>`). It is off by default. On an HQ host it is
also how the effective-config entry's hit rate and per-call hit cost are measured
([NATIVE.md](NATIVE.md#measure)).

| Switch | Effect |
|---|---|
| `<BH_HOME>/native/counter.on` | Marker file (content ignored). Present = on for every process sharing that `BH_HOME`, whatever launched it. Absent = off. |
| `BH_NATIVE_COUNTER` | Overrides the marker: `1`/`true`/`yes`/`on` forces on, `0`/`false`/`no`/`off` (or any other non-empty value) forces off, unset or empty defers to the marker. |

While off the cost is one `stat` of the marker (no read, no YAML). The log is rotated once at
4 MiB (`invocations.log.1`), without a lock, so heavy concurrency can lose a few lines. Only a
missing path or a regular file is appended to; a symlink, FIFO or device at the log path is
ignored. The counter never changes a command's output or exit status. It counts only the `bh`
entry through the shim, not the launcher or the other entry names.

### bd passthrough timeouts for long store transfers

`bh bd` runs ordinary bd commands under a 120s bound. Long store transfers (`dolt push`,
`dolt pull`, `dolt clone`, `bootstrap`, `backup sync`, `backup restore`) instead get the fsck
allowance plus a 60s transfer margin, never less than 120s:

| Variable | Default | Effect |
|---|---|---|
| `BEADS_FSCK_TIMEOUT` | unset | When set (`30m`, `1h30m`, `900s` or bare seconds), used as the fsck part, uncapped; total is this plus 60s. Unparseable values are ignored. |
| `BH_STATE_TIMEOUT_CAP` | `900` (seconds) | Cap on the store-sized fsck allowance (300s plus 60s per GiB of store) used when `BEADS_FSCK_TIMEOUT` is unset. Same duration syntax. |

When the bound fires the command exits 124 and the message names the timeout, its source and
these variables; for `dolt push` it also points at `bh hive sync remotes <hive> --push`.

### bd schema probe fallback (opt-in) {#bd-schema-probe-fallback}

`bh doctor` and `bh hive ready` learn this host's bd schema version with an isolated scratch
`bd init` ([DIAGNOSTICS](DIAGNOSTICS.md#bd-schema-probe)). When that probe fails:

| Variable | Default | Effect |
|---|---|---|
| `BH_BD_SCHEMA_FALLBACK` | unset (off) | `1`/`true`/`yes`/`on` answers from a table of measured versions (bd 1.3.x -> 66, 1.4.0 and 1.4.2 -> 74) instead of "probe failed". The value is labelled `fallback` in both commands and is never cached as measured, so the next run probes again. An unknown bd release still reports "probe failed". |

`GIT_WORKSPACE` (defaults to `~/workspace`) is **git-workspace's** variable, shared — it's
the root directory (canonical HQ launch directory) from which `bh` derives `<group>/<account>/<repo>`
identity for all cloned hives during initial setup and beyond (the first segment is the repo-group
**path**, not necessarily the provider type — see [INTEGRATIONS.md](INTEGRATIONS.md#git-workspace)).
The integration-plane (and setup skill) set this variable to `~/workspace` if unset. It is not
`bh`-owned; it belongs to git-workspace.

## Scaffolding

```sh
bh config init          # write config.yaml, docker-compose.yml, .env.example into ~/.beadhive
bh config init --force  # overwrite existing
bh config path          # print the resolved config path
```

Templates ship inside the package (`src/beadhive/templates/`).

## Fleet + host config {#fleet-host}

`config.load()` resolves one effective config from the selected fleet source and the
host-local `config.yaml`. In Git mode, the fleet source is `fleet.yaml` in the HQ store;
in `dolt-server` mode it is the committed shared SQL snapshot. The host file is deep-merged
over fleet data. Nested sections merge key-by-key, so a host setting `worktrees.path` keeps
the fleet's `worktrees.ephemeral`; scalars and lists are replaced wholesale.

Which keys belong to which side is **data**, not branching: `config_partition.py` owns the
fleet/host split (`FLEET_PREFIXES` / `HOST_PREFIXES`, longest match wins) plus
`FLEET_HOST_OVERRIDE_ALLOWLIST` — the explicit narrow list of fleet keys a host may still
override. It currently contains only `worktrees.ephemeral`, allowing a machine to retain
persistent worktrees when the fleet default is ephemeral.

| Situation | Behavior |
|---|---|
| fleet source and host file present | merged; host wins only on host keys + allowlisted fleet keys |
| host sets a non-allowlisted **fleet** key | `ConfigError` naming every offending key — never silently ignored, never silently applied |
| no fleet source (not attached to Git HQ or SQL) | host-only config, unchanged; Git mode warns when an HQ store exists but has no `fleet.yaml` |
| no `config.yaml` | fleet-only config |
| neither file | `FileNotFoundError` pointing at `bh config init` |

`load()` is the **read** path. `load_host()` is the **write** path: every read-modify-write
(`bh config set/unset`, the hive registry, `bh hive enable/disable`) loads through it, so
`save()` can never bake fleet-wide truth into a host's own file.

`managed_repos` is fleet-scoped. The hive registry (`bh hive init`/`add`/`rm`) writes it through
the selected backend, not this host's config. In Git mode, the working copy remains a Git
publication responsibility; in SQL mode, the selected committed SQL store is authoritative.
See [HQ](HQ.md#fleet-writes-after-init) for Git behavior and the
[migration runbook](design/dolt-hq-config-migration-runbook.md) for a guarded mode transition.

### Validation broker layering {#validation-broker-layering}

`work.validation_broker` is resolved **per hive** (bh-m2a8r): the hive's
`managed_repos[*].work.validation_broker` overlay is read on top of the merged host/fleet
`work.validation_broker`. Ownership is split by what each field means:

| Field | Owner | Resolution |
|---|---|---|
| `engine`, `setup` | hive | hive over host/fleet; `BH_VALIDATION_BROKER_ENGINE` still wins for one invocation |
| `packer` | hive | hive over host/fleet, field by field |
| per-key reservations (`work.attest.keys[].resources`) | hive | hive over host/fleet (unchanged) |
| `budget.cpu`, `budget.memory`, `budget.pools` | host, hive may ask for less | hive over host/fleet, then **capped by the host's configured budget**: a nonzero host `cpu`, a host `memory`, and each host pool are ceilings. A hive asking for more (or `cpu: 0`, "every CPU", under a host cap) gets the host value. With no host `cpu` configured the ceiling is the host's CPU count (`os.cpu_count()`). A pool the host does not define is ignored: only the host adds pools |
| `floor`, `repoll_seconds`, `roots` | host | host/fleet only; a hive overlay is ignored |

This **differs from `work.validation_slots`**, which deliberately ignores hive overlays. Slots are
one host-wide capacity shared by every hive's gates, so a hive must not resize it. The broker's
engine, packer and per-key policy are properties of the project being validated (what it runs and
how its keys pack), so they follow the hive; what the host can grant is still a host property, so
the budget and floor never exceed what the host layer allows.

`uv run python -m beadhive.validation_broker_engine [--hive H] [--json]` prints the effective
settings for a hive and the source of each field: `hive`, `global` (merged host/fleet), `default`,
`host cap` (a hive request the host limit lowered) or `BH_VALIDATION_BROKER_ENGINE`. With
`--queue` it lists instead what the local engines on this host are doing: queued keys with their
need, wait and short dimensions, and running grants with their owners (the same view as
`bh doctor --section validation_broker`, see [DIAGNOSTICS](DIAGNOSTICS.md)).

## HQ configuration authority {#hq-configuration-authority}

The `hq` section configures the fleet **configuration** backend and its separate runtime
authority bindings. It is distinct from the local HQ Beads database, the local Dolt engine
(`dolt.backend`), and `beads.engine`. A host with `hq.mode: dolt-server` needs explicit
non-secret endpoint, TLS and broker-reference metadata. Credentials are resolved from the
configured secret broker and never belong in this file. See the
[frame fleet membership guide](FRAME-FLEET-MEMBERSHIP.md) for a redacted example and readiness
boundaries.

| Config key | Purpose |
|---|---|
| `hq.mode` | `git` compatibility mode or `dolt-server`; selects fleet config only. `api` is accepted as a HOST bootstrap meaning `hq.route: api` (it needs `hq.api`; `hq.route: sql` alongside it is refused). |
| `hq.path` | HOST-only. Location of the HQ checkout, for a runtime (such as Gas City) that keeps HQ outside `BH_HOME`. `BH_HQ` still wins; unset falls back to `<BH_HOME>/hq`. HQ backups, fleet authority state and beadyard adoption journals follow it only when `BH_HQ` is unset; a `BH_HQ` host keeps them under `BH_HOME`. Use an absolute path. |
| `hq.remote` | Git HQ repository remote. It is not the SQL server address. |
| `hq.beadyard_id` | HOST-local canonical HQ UUID pin; normal reads never create it. |
| `hq.authority_anchor` | HOST-local path to the protected operator authority-anchor file. |
| `hq.authority_mode` | HOST-only, frame-local HQ authority mode: `signed`, `trusted` or `inherit` (default). `inherit` follows the learned fleet default (`hq.default_authority_mode`), which is `signed` until the operator sets it. `trusted` is an opt-in, frame-local waiver (see `BH_HQ_AUTHORITY_MODE`; no signature, expiry or head binding, cordon and content still apply); doctor reports it as one WARN. Never settable at fleet scope. Also read from the `hq` section of the operator settings file. |
| `hq.route` | HOST-only. Which adapter this host's HQ calls use: `sql` (default; the host opens the HQ SQL server itself) or `api` (the hq-service, through the Gateway `hq` plane named by `hq.api`). There is no fallback between them: an `api` host whose service is down fails with a clear error, and an invalid value is refused. Switching a host back to SQL is this one setting. `BH_HQ_ROUTE` overrides it for one process. On `api` the host needs `hq.api` (url or unix_socket) and no `hq.sql` block: `control_plane()` and the committed-config read (`bh config get`, `bh hq authority status`, `bh host list`, every central-HQ branch) go through the HQ port and open no SQL connection. A control-plane method with no hq-service route yet fails with `HqUnavailable` naming the method (bh-e437a). Joining goes through the port too (bh-obhfx): `bh host init` publishes this host's manifest (`PUT /manifests/{host_id}`), `bh hq authority join --confirm` registers the incarnation (`POST /incarnations`, operator-bound at the Gateway) and open-admits the frame (`POST /admissions/{frame}`, frame-bound; a trusted fleet only), each caller doing the half its credential is bound for, and `bh host rm` / `bh host retire` withdraw the manifest (`DELETE /manifests/{host_id}`). No SQL login, grant or escrowed secret is created, and an SQL operator binding (`BH_HQ_OPERATOR_SETTINGS` / `--operator-settings`) is refused for join. See [the port design](design/hq-lifecycle-port.md). |
| `hq.session_via_port` | HOST-only, boolean, default `false`. **`hq.route: sql` hosts only; an `hq.route: api` host ignores it** and always renews and posts evidence through hq-service (bh-65s71). When `true` on a `sql` host, this frame's session renew (`heartbeat_sender renew`) and its conformance-evidence post (after `heartbeat_sender conformance`) go through the HQ port (the SQL adapter) instead of the direct SQL session calls. Off keeps today's direct SQL path unchanged. `BH_HQ_SESSION_VIA_PORT` (`1`/`true`/`yes`/`on`) overrides it for one process. On either route the port path behaves the same way: a port failure (`HqUnavailable`, `HqDeadline`, `HqOutcomeUnknown`, a refusal, `no_current_beat` on evidence) is a failed renewal or post, reported through the sender's existing messages (`session renewal refused` / `session evidence refused`, exit 1; the `--loop` prints the same secret-free failure description and retries on the next interval); it never falls back to the SQL path and a post is never retried in place. On `sql` the frame's route (principal, epoch) is read from this host's SQL frame runtime, and a host with none skips, as before. On `api` it is read from hq-service (`GET /eligibility/{frame}` for the host's `host.frame_id`, bound to the verified `GET /authority`), and so are the beat's grant-bound fields (plus the committed host manifest from `GET /config` and, under a release policy, the catalog row): an `api` host needs no SQL frame runtime. The evidence on `api` is the exact `{method, checks, free_sessions}` report the beat digested. The sender never posts evidence before an accepted renew: a conformance run that has no accepted renew for this incarnation in its process renews first (`accepted` or `replayed` both count; any renew failure is reported as `session evidence refused` and nothing is posted), and posts the report the accepted beat digested, so the evidence digest matches the beat the service holds even if the conformance cache changed in between. On `no_current_beat` it renews once more and re-posts once more (no loop, no wait); a second failure is reported. On `api` the `heartbeat_sender beat` verb is a no-op (`beat skipped: hq.route api beats through session renew`, exit 0): hq-service takes the signed beat on the renew. |
| `hq.session_dual_write` | HOST-only, boolean, default `false`. **Retired (bh-65s71): accepted and ignored**, and so is `BH_HQ_SESSION_DUAL_WRITE`. It used to add the direct SQL session and evidence writes after an `hq.route: api` host's port write; an `api` host now reads and writes no SQL frame runtime at all, so hq-service is the only writer of its session and evidence. A SQL dual write stays blocked until bh-ubpoc settles whether the SQL runtime and hq-service share their liveness floor tables (`hq_live_floors`, `hq_live_receipts`, `hq_live_public_observations`). |
| `hq.service_host` | HOST-only, boolean, default `false` (bh-d9anb). Marks this host as the hq-service host, the only host that may open HQ SQL directly: the SQL openers (`SqlControlPlane`, `SqlFleetConfigRevisionStore`, `SqlRuntimeOperator`, `ReleaseCatalogStore`), placement (`SqlPlacementDirector`), `bh hq migrate` and `bh hq authority prune-inbox`. Nothing infers the mark; an `hq.route: api` host is never a service host for this purpose. `BH_HQ_SERVICE_HOST` (`1`/`true`/`yes`/`on`) overrides it for one process. |
| `hq.sql_guard` | HOST-only, `warn` / `refuse` / `off`, unset by default (bh-d9anb). What a host that is not the marked hq-service host (or is `hq.route: api`) gets when something opens HQ SQL. Unset in 0.40.0: an `hq.route: api` host warns and an `hq.route: sql` host is untouched and silent (the warning plus refuse become the default in a later release, not 0.41.0). `warn` writes one stderr line per process, opener and call site (`warning: HQ SQL opener <name> is retired off the hq-service host (<why>; called from <module.function>). ...`) and changes no exit code, stdout or JSON. `refuse` raises `SqlPlaneRetired` before connecting. `off` is silent. The guard is never a fallback: it does not pick a route. `BH_HQ_SQL_GUARD` overrides it for one process. `bh doctor` prints this host's `hq.route`, `hq.service_host`, `hq.sql` status and `hq.sql_guard` under `# HQ route` (`unset` when not set), and warns on a lingering `hq.sql` block off the service host. |
| `hq.api` | HOST-only endpoint for `hq.route: api`: `url` (Gateway `hq` plane base URL) or `unix_socket` (its proxy socket, absolute path), and `client_cert` + `client_key` (this frame's mTLS identity, set together) and `ca_cert`, all absolute PEM paths. The caller's identity is the credential the Gateway authenticates, never a request field. Opt-in `operator_cert` + `operator_key` (absolute PEM paths, set together; bh-vu6vpc) are the HQ operator's client certificate, bound as the Gateway `operator` kind: when set, only the operator-bound routes present it (`POST /incarnations` and the plan/apply of `bh hq authority rebind`, `release-policy`, `publish-manifest`, the release-catalog import/revoke and a fleet-config publication), so an operator host needs no synthesized `BH_CONFIG` to run them; every other call keeps `client_cert`. Unset, those calls present `client_cert` as before, and the Gateway answers a host that is not bound as the operator 403 "principal is not bound to this route" (bh then names these keys). The operator client is built on the first operator call only: a missing or unreadable file, a pair that does not load, or the pair over `unix_socket` (which presents no client certificate; use `url`) refuses that call with fixed text naming the key, never the path or file contents, and worker calls are unaffected.  Methods with no hq-service route yet (design section 4) raise `HqUnavailable`; they never fall back to SQL. Session renew signs with this host's recorded frame signing key (`host.yaml` `signing_key`, an absolute path, the key `heartbeat_sender beat` signs with) and a beat built from the same cached-conformance generator; with either missing or unusable it raises `HqUnavailable` and sends nothing. The renew `seq` is owned by the client: strictly increasing per frame, holder and epoch, kept in `$BH_HOME/heartbeat/hq-renew-seq-*.json` (mode 0600, no key material); lost state or a `seq_not_advanced` refusal rebases the next fresh beat above the wall clock, and an unanswered beat is resent byte for byte while fresh. A fresh beat still reads this host's SQL frame authority for its grant-bound fields, so an `api` host with no SQL frame runtime cannot renew yet. No separate setting. |
| `hq.authority_expiry_recheck_s` | HOST-only. Seconds (non-negative number, default `300`) that a command reuses its last read of the HQ authority status for the expiry warning. `0` re-reads on every command. The first read of a process uses the default; the value is learned from the host config that read already loads. |
| `hq.admission_policy` | FLEET override of the trust profile's admission knob: `open` (registration alone admits) or `manual` (an operator grant admits; under `attested` the grant also needs three fresh authenticated heartbeats). Unset (default), `hq.trust_profile` supplies it: `open` for the open profile, `manual` otherwise, with the `trusted` profile admitting through `bh hq authority join` (as a 0.24.0 trusted fleet, `hq.default_authority_mode: trusted` with no profile, still does). It may only require more trust than the profile; a loosening value (`open` under `verified`) is refused unless the operator key signs it, and named in `bh doctor`. The learned value is kept per host in `$BH_HOME/state/hq-fleet-admission-policy.json` ([Admission](HQ.md#trust-profile-admission)). |
| `hq.default_authority_mode` | FLEET default HQ authority mode for frames whose `hq.authority_mode` is `inherit`: `signed` (default; the key is absent) or `trusted`. Set it only with `bh hq authority mode-trusted` / `mode-signed` (`bh hq authority mode` shows it). Raising it to `trusted` needs the operator key once: frames learn it only from an operator-authorised read (on SQL HQ the authority re-signed against the new config head - the key is frame-relevant, so a key-less edit fences signed frames instead of downgrading them; on Git HQ the operator-signed config commit). Lowering it to `signed` always takes effect. On `hq.route: api` a host pinned `hq.authority_mode: trusted` also adopts `trusted` from the unsigned authority it already accepts, counted only while that pin holds ([HQ.md](HQ.md#trusted-fleet-api-hosts)). The learned value is kept per host in `$BH_HOME/state/hq-fleet-authority-mode.json`. A trusted fleet also open-admits registering frames: `bh hq authority join` (run automatically on registration where the frame holds HQ authority-write access) records the frame's holder identity, instance and runtime key as an active incarnation with no grant, enrollment or operator key; cordon, drain and retire still apply. A frame pinned `hq.authority_mode: signed` refuses to work in a trusted fleet with an actionable message. **Mixed versions:** 0.23.x rejects the key (strict fleet schema) - upgrade every frame and operator host to 0.24.0 before `mode-trusted`; `mode-signed` removes the key again (or keeps it, set to `signed`, when `hq.trust_profile`'s authority column is `trusted`). It is the trust profile's first column: set explicitly, it overrides that column. **Trust delta:** in a trusted fleet anything that can reach HQ with write access and register can join. |
| `hq.trust_profile` | FLEET trust profile: `open`, `trusted`, `verified` (default; the key is absent) or `attested`. Sets authority, admission, placement, off-primary write policy and tenure together, plus a capability ceiling ([HQ trust profiles](HQ.md#trust-profiles)). Its authority column is `hq.default_authority_mode` unless that is set explicitly (`open`/`trusted` run `trusted`, `verified`/`attested` run `signed`). Publish it only with `bh hq authority profile-<name> --confirm`: raising trust needs the operator key once, lowering always takes effect; the learned value is kept per host in `$BH_HOME/state/hq-fleet-trust-profile.json`. |
| `hq.placement_mode` | HOST override of the profile's placement knob: `director` or `self`. Unsigned, so it may only require more trust than the profile; a loosening value is refused (named in `bh doctor`) and the profile's value stays. Unset by default. |
| `hq.tenure` | HOST override of the profile's tenure knob, in seconds. Under `open` it is the tenure ceiling (default 24 h) and may only shorten it; under the other profiles it adds a bound below the hive's `failover_after` or heartbeat TTL. Unset by default. |
| `hq.tenure_refresh` | HOST: seconds between the host daemon's refreshes of the elected-tenure cache (the verified HQ config snapshot and the per-capability `author` / `claim` decisions, `$BH_HOME/state/hq-tenure-cache.json`). Unset: a quarter of the shorter of `failover_after` and the tenure; never longer than the tenure. Outside `attested` it is the revocation latency: a cordon published at HQ is learned at the next refresh. The daemon also refreshes after each successful heartbeat. |
| `hq.tenure_cache` | HOST: whether ordinary commands read the elected-tenure cache instead of HQ (SQL route only). On, a command makes no HQ connection while the record is current, keeps working while HQ is unreachable until the tenure lapses (one warning per hour), and after the lapse continues only `author` / `claim` under `open` and `trusted`; a command with no current record (fresh host, daemon down) reads HQ once and seeds it. The placement CAS, state pushes, authority writes and fleet-config publications always read HQ. Unset (default), the cache is on only once this host has learned an explicit `hq.trust_profile`, and off for a fleet that names none, which keeps one HQ read per command with its bounded retry and hive-local degrade. `true` turns it on without a profile; `false` turns it off. `BH_HQ_TENURE_CACHE=off` or `=on` outranks the key. It is never used on `hq.route: api`, whatever the key or the variable says ([Elected-tenure cache](HQ.md#tenure-cache)). |
| `hive.write_policy` | FLEET default of the off-primary write policy: `fenced`, `forward` or `open` ([Write policies](HQ.md#write-policies)); `managed_repos[].hive.write_policy` overrides it per hive. Unset, the trust profile supplies it (`open` for `open`, `forward` for `trusted`, `verified` and `attested`), and `forward` reads as `fenced` for a hive with no forwarder configured on the host. The fleet layer is honoured as-is when the fleet runs `trusted` authority; under `signed` authority it may only require more trust than the profile (`open` < `forward` < `fenced`). A host may also set it in `host.yaml`; that host override may only require more trust again, and a loosening value is refused. |
| `hive.readiness_warning` | FLEET default, per-hive override `managed_repos[].hive.readiness_warning`: `on` (default) or `off`. The one console warning per command that a non-primary write under `open` prints. Never a refusal; the event is counted either way. |
| `hive.readiness_window` | FLEET: ISO-8601 duration over which `bh doctor` counts readiness warnings per hive (default `P7D`). Events are kept in `$BH_HOME/state/write-policy-readiness.jsonl`. |
| `hive.sync.auto_commit` | FLEET default, per-hive override `managed_repos[].hive.sync.auto_commit`: `on` (default) or `batch` (trust-profiles ADR section 5, bh-midl0). Maps onto bd's `dolt.auto-commit`: in a `batch` hive bh runs its bd writes with `BD_DOLT_AUTO_COMMIT=batch`, so local writes stay in the working set until the next flush (a daemon push, or a durable verb's push, commits them first). No tracked `.beads/config.yaml` is rewritten; an explicit `BD_DOLT_AUTO_COMMIT` in the environment wins. |
| `hive.sync.auto_push.enabled` | FLEET default, per-hive override: `false` (default). `true` makes the host daemon push this host's hive data on the timer and after `max_pending` commits. Only the writer pushes `main` (the same `bh_writer` check as a manual push); a replica under the `open` write policy publishes only `refs/dolt/frame/<id>`; any other non-writer pushes nothing and records a `skipped` outcome. |
| `hive.sync.auto_push.interval` | FLEET default, per-hive override: time between pushes while anything is pending (`30s` / `5m` / `2h` / `1d` or ISO-8601; must be positive). Default `5m`; on a hive with `hive.sync.single_pusher` on, an unset interval is `10m` (DECISION `bh-8v5mxc`). **Provisional** until the push-cadence spike `bh-infra-b7at` reports a measured cadence. |
| `hive.sync.auto_push.max_pending` | FLEET default, per-hive override: push early once this many local commits are pending, so a burst does not wait for the timer (default `50`, an integer of at least `1`; the count is refreshed at most once a minute). |
| `hive.sync.single_pusher` | FLEET default, per-hive override `managed_repos[].hive.sync.single_pusher`: `false` (default). `true` makes the host daemon's `hive.sync` loop the ONE pusher of the hive's Dolt store on this host (`bh-kptl2v`, spike `bh-hfjbtx.3` Recommendation 2), and implies `auto_push.enabled`. The lifecycle verbs (`submit`, `assign`, `finish`, `close`, `bh hive sync`, the non-writer merge publish) commit the bead state locally, push the work backup where they did before and return: no push, no child process. `submit`, `finish`, `bh hive sync` and a durable or `--await-sync` `close` request an immediate flush; the others ride the loop's timer (`auto_push.interval`, `10m` when unset) or `auto_push.max_pending`, so N verbs inside one interval cost one push. Failed pushes back off within `auto_push.retry_backoff` as before. Explicit flushes wait for the push and surface a failure: `bh hive flush [HIVE] --wait`, `bh hive sync --push`, `just push` and `just release` (through `bh hive flush --wait`, before git connects), `bh host retire` and `bh host lease release` (before the lease is yielded; a failed flush keeps the lease). Until the next push lands, `bh doctor`, `bh hive ready` and the verb banner report the store as `flush pending` (markers under `$BH_HOME/run/state-push/<store>.flush.json`). `bh report` keeps its inline push: it pushes only an uncloned hive's hub cache, which no pusher serves; so does a checkout that is not a registered hive. The host daemon must be running, and restarted after the key is first turned on for a host (it starts its loop only if some hive has `hive.sync` on at start). A deposed writer's loop records `skipped` and an explicit flush there fails at once; the loop serves hives one at a time, so one hive's 7-10 minute push delays the others. Every push still holds the per-store push lock. Off: every verb pushes exactly as before. |
| `hive.sync.auto_push.retry_backoff` | FLEET default, per-hive override: `<first>..<cap>` exponential backoff while the remote is unavailable (default `30s..10m`). A failed background push never blocks a verb. |
| `hive.sync.auto_pull.enabled` | FLEET default, per-hive override: `false` (default). `true` makes the host daemon pull on a timer. On the hive's writer under the `open` write policy it runs the frame-ref merge instead (every published `refs/dolt/frame/<id>`, never `--strategy`; a conflicting ref is held and recorded and blocks neither the other refs, the pushes nor any verb). |
| `hive.sync.auto_pull.interval` | FLEET default, per-hive override: time between pulls (default `15m`; provisional like the push interval). |
| `hive.sync.unpublished_after` | FLEET default: how long bead state may stay unpublished before every verb prints a one-line stderr banner `⚠ state unpublished since <time> (<last error>)` (`30s` / `5m` / `2h` / `1d` or ISO-8601). Unset (default): two `hive.sync.auto_push.interval`s, so ten minutes at the default `5m`. `off` turns the banner off. `bh doctor` and `bh hive ready` always show unpublished state, whatever the threshold. A store is unpublished from its first failed push after its last successful one, read from the tail of `<bh home>/logs/state-push.log` (no dolt call), and it clears after the next successful push. The banner is not printed under `--json` / `-j` / `--quiet` / `-q`, for `--help`, or for the long-lived serving verbs. |
| `hive.sync.behind_after` | FLEET default: how long a store's remote may lag its local head before `bh doctor` (section `remote_behind`) and `bh hive ready` (check `remote behind`) warn `N commits unpushed, last push D days ago` for a hive or HQ (`30s` / `5m` / `2h` / `1d` or ISO-8601). Default `1d`; `off` disables the warning. Age is the store's flush-pending marker, else its last successful push in `$BH_HOME/logs/state-push.log` (bh-ilm1ey). |
| `hive.sync.behind_commits` | Unpushed commits at which the same warning fires whatever the age. Default `20`; at least `1`. |
| `hive.sync.behind_fetch` | Let doctor / hive ready pay a network fetch (`bd federation status`) to count unpushed commits. Default `false`: only a store with a pending marker or failed push is reported, with the count shown as unknown. `bh hq push --dry-run` on the SQL route always fetches, and reports the pending commits, `nothing pending`, or that it cannot tell. |
| `hive.sync.durable_verbs` | FLEET default, per-hive override: the durable verbs, from `submit`, `finish`, `close` (default `[submit, finish]`; `submit` and `finish` are required). **Durability contract** (amended 2026-12-14, DECISION `bh-8v5mxc`): a durable verb returns once its state is *committed* to the frame's local store, its work backup is pushed (partitioning ADR condition 18's ordering, unchanged: the backup lands before the state that asserts it), and a flush is *requested*. The state is *published* when the pusher's next push lands, and `--await-sync` waits for that push. `submit` and `finish` request an immediate flush. The pusher's interval defaults to 10 minutes and is configurable; release and push-main always flush first. Residual risk, accepted by the operator: losing the frame's disk before a flush loses the unpublished commits; their claims rewind and the work is resumable from its backup. **Opt-in:** the single pusher that carries this contract is `hive.sync.single_pusher` (below), off by default. While it is off, the durable verbs keep today's best-effort push (inline, or `submit`'s detached child under `work.state_push: background`) and `hive.sync.auto_push.interval` defaults to `5m`; with it on, an unset interval is `10m` ([trust-profiles ADR amendment](design/hq-trust-profiles-and-capabilities-adr.md#amendment-2026-12-14-durable-verbs-commit-locally-and-request-a-flush)). Other verbs may pass `--await-sync` (`bh work close --await-sync`) to wait for the daemon's flush that includes their commits. Outcomes are kept in `$BH_HOME/state/hive-sync.json`; `bh doctor` shows pending commits, the last push, the last error and the next retry per hive. |
| `hq.sql.enabled` | Selects SQL only when true and the reader/trust binding validates. |
| `hq.sql.reader` | Required SQL configuration reader connection. |
| `hq.sql.publisher` | Optional separately credentialed fleet-config publisher connection. |
| `hq.sql.runtime` | Optional frame runtime connection; cannot coexist in one HOST binding with `observer` or `authority_writer`. |
| `hq.sql.observer` | Optional protected observer/read connection; mutually exclusive with a runtime binding on that HOST. |
| `hq.sql.authority_writer` | Optional protected authority publication connection; mutually exclusive with a runtime binding on that HOST. |
| `hq.sql.runtime_backend_identity`, `runtime_generation`, `runtime_initial_revision` | Separate runtime-authority backend pins. |
| `hq.sql.runtime_floor_path`, `runtime_operator_public_key` | Host-local runtime replay-floor path and operator public-key reference used to verify signed runtime authority. |
| `hq.sql.floor_path`, `backend_identity`, `generation`, `minimum_sequence`, `initial_revision` | Reader-side trust floor, backend/generation and initial revision pin. |
| `hq.sql.cache_ttl` | Bounded config cache age; it never waives revision or revocation checks. On a trusted frame it is also the maximum age of the cached verified snapshot a `bh bd` command may use while the HQ config reader is briefly unreachable ([HQ](HQ.md#config-read-retry)). |
| `hq.sql.liveness` | **Deprecated from 0.23.0** (kept so a HOST file shared with an older `bh` stays valid; removed with the receiver, not before). `receiver` (default, unchanged behavior) or `signed`. `signed` reads this frame's newest verified signed heartbeat from its own inbox at read time, treats hive-lease expiry as an advisory hint, and skips receiver renewal on write verbs. Tombstones, foreign holders, epoch fences and admission are unchanged. From 0.22.8, adopt, renew and release also need no receiver: hive leases are accepted from the frame's signed proposals at the hive's `refs/bh/epoch` (see `BH_HQ_SQL_HIVE_LEASE`). **0.23.0 supersedes both per hive and per incarnation, by data, with no key:** (a) on a hive whose `hq_live_hive_leases` row the director wrote, placement owns the lease row and the 0.22.8 proposal resolver is dropped for that hive; (b) on a frame whose `_session`/`_evidence` tables exist, liveness is read from them, and this key only chooses the fallback. Both revert to this key's behavior when the data is absent. See [HQ](HQ.md#hive-placement-by-the-director-dolt-server-hq-023) and [HQ session rows](HQ.md#session-rows). |
| `BH_HQ_SQL_LIVENESS` (env) | Process-level override for `hq.sql.liveness`: `receiver` or `signed`. When set it wins over the config key, so a newer bh can run signed without adding the key to a HOST file an older bh (strict schema) also reads. Any other value is an error, not a fallback. |
| `BH_HQ_SQL_HIVE_LEASE` (env) | Hive-lease acceptance under signed liveness: `proposal` (default) or `receiver`. `proposal` resolves the holder from this frame's verified signed proposals whose epoch equals the hive's current `refs/bh/epoch` fence; ties and conflicts fail closed. `receiver` restores 0.22.7 behavior, where only the receiver's protected row counts. Ignored in `receiver` liveness mode, and for any hive whose placement row the director wrote (0.23.0 drops the proposal resolver for it, so a frame's own proposal on that hive is refused); any other value is an error. See [the 0.22.8 release note](releases/signed-hive-lease-0.22.8.md). |
| `BH_HQ_AUTHORITY_MODE` (env) | Process-level override for `hq.authority_mode`: `signed`, `trusted` or `inherit`. Resolution order: this env var > deprecated `BH_HQ_AUTHORITY_ENFORCE` > `hq.authority_mode` (host config, or the operator settings file when `BH_HQ_OPERATOR_SETTINGS` is set) > `inherit` (= the learned fleet default, else `signed`). An invalid value fails closed to `signed` with an error. |
| `BH_HQ_AUTHORITY_ENFORCE` (env) | **Deprecated; use `BH_HQ_AUTHORITY_MODE=trusted`.** `true` (default) or `false`. `false` resolves to `trusted` with a deprecation warning and keeps its **old content waiver**: unlike `trusted` it also ignores cordon, admission state, release pins and caps, so the frame is self-asserted. UNSUPPORTED, dev/prototype only; to be removed (`bh-ihckx`, 0.24.1). Per host and per process environment; no fleet publish or `host.yaml` key. Any other value is an error. See [HQ - deprecated switch](HQ.md#unsupported-disabling-hq-authority-enforcement). |
| `BH_STARTUP_GC` (env) | The `bh` command line keeps the garbage collector off while it loads, then freezes what loading built and switches it on before the command runs (about 0.4 to 0.6 s a command). `off`, `0`, `false` or `no` keeps the collector on throughout. Services (`bh host`, `bh mcp`) and in-process callers are never affected, so one-off `bh host` verbs get no gain. Setting the variable to any value makes the native front end hand commands to Python. What is frozen is not finalized at exit either (much of the saving), except when a third-party plugin was loaded into the process: then it is unfrozen at exit. |
| `BH_HQ_CONFIG_CACHE` (env) | Process-level opt-out for the cross-process effective-config cache (on by default; `off`, `0`, `false` or `no` turns it off). In `trusted` authority mode only (a `signed` host keeps one live, signature-verified read per command), a `bh` process that read and verified the committed HQ config live leaves the effective config it derived, owner-only under `$BH_HOME/state/hq-effective-config/`, and the next process on the host reuses it instead of reading HQ while the HOST file, the code, the HQ route, the authority mode and the restore floor (`hq.sql.floor_path`, or `hq.api.floor_path` on `hq.route: api`) are unchanged and the snapshot is still inside its own validity (`hq.sql.cache_ttl`, never more than 300 s). Anything else is a live read with every check, which rewrites the entry. A host with no restore floor never reuses. A byte-identical HOST file is also schema-checked once per installed code, not per process. A read that does go to HQ still skips validating bytes that already passed ([remembered validation passes](HQ.md#config-validation-passes)); the same switch turns that off. See [HQ - cross-process config cache](HQ.md#config-cache). |
| `BH_FRAME_HEARTBEAT` (env) | **Transitional** (retired with the heartbeat/receiver model, bh-qlgmm). `required` (default; unset or empty also means required) or `advisory`; any other value is an error. `advisory` keeps publishing and verifying heartbeats but stops a stale or missing beat from failing the `authenticated_fresh_heartbeat` eligibility predicate (a `waived` warning is printed to stderr); every other predicate, including the lease-derived ones, still fails closed. On a frame whose incarnation is data-switched to session rows (0.23.0) it is logged as ignored and has no effect. It is a **single-executor-frame escape only**: it must be cleared on every frame before any additional executor frame is admitted. Per process environment; no `host.yaml` key or fleet publish, so older readers sharing the HOST file are unaffected. Retire it in gated steps: (A1) the frame's eligibility reads session rows, or the decoupled heartbeat sender has run with no lapse for one full-gate soak window; (A2) unset `BH_FRAME_HEARTBEAT` in every unit, shim and profile on the frame and restart them; (A3) confirm `bh host eligible --hive <prefix> --json` stays eligible through a full gate with no `waived` warnings in the journal; (A4) only then remove the code. Never delete the code first. Rollback before A4: set `advisory` again (single-frame only). See [rotation window](design/frame-release-upgrade-runbook.md) for what it does not cover. |
| `hq.sql.<role>.*` | Per role (`reader`, `publisher`, `runtime`, `observer`, `authority_writer`): `host`, `port`, `database`, `user`, `tls_mode`, `server_name`, `ca_file`, `credential.config_path/profile/key`, and `connect_timeout`, `read_timeout`, `write_timeout`, `operation_timeout`. |
| `BH_HQ_OPERATOR_SETTINGS` (env) | Path to a JSON/YAML file with an `hq.sql` section (`reader`, `authority_writer`, `runtime: null`, pins, optional `authority_max_duration_s` (ceiling for opt-in `--duration`; default unlimited), optional `authority_mode` under `hq` (`trusted` lets key-less operator commands publish), optional `inbox_retention_s`, and for the director `placement_writer`) that supplies the operator binding for `bh hq authority rebind\|grant\|observe\|bind-beadyard\|status\|check\|prune-inbox`, `bh host release-upgrade plan\|apply\|check` and the frame lifecycle verbs `bh host admit\|cordon\|drain\|park\|resume\|quarantine\|frame-retire\|emergency-admit\|emergency-revoke` (wire 2.9.0, bh-siluj; needed on an operator host that is also a frame) instead of this host's `host.yaml`. From 0.23.0 the `--operator-settings <file>` flag on the same verbs takes precedence over this env var. Refused when it binds `runtime` or lacks `authority_writer`. `bh hq placement` and the host daemon's failover loop read the same file for `hq.sql.placement_writer` (see below). Shape and laptop renew procedure: [HQ](HQ.md#authority-laptop-renew). |
| `BH_HQ_INBOX_RETENTION` (env) | Retention margin for `bh hq authority prune-inbox` (duration such as `1h`, `2d`; default `1h`). A signed-mode heartbeat row is pruned only once its signed `renewTime` + lease + 30 s skew + this margin has passed, and the newest verified beat is always kept. `hq.sql.inbox_retention_s` in the `BH_HQ_OPERATOR_SETTINGS` file wins over it. Operator-side only; nothing prunes unless the operator runs the verb. See [HQ](HQ.md#signed-mode-inbox-retention). |
| `BH_HQ_AUTHORITY_MIN_REMAINING` (env) | Floor for `bh hq authority check` (overridden by `--min-remaining`, 0.23.0+; duration, default `0`: fail only when expired or config-unbound). |
| `BH_HQ_AUTHORITY_WARN_WITHIN` (env) | Lead time for authority-expiry warnings (only for an authority opted into a finite expiry with `--duration`; a default non-expiring authority never warns) (duration such as `6h`, `2d`; default `24h`). Environment-only by design: a fleet key would move the HQ head and a host key would break older readers. See [HQ](HQ.md#authority-expiry). |
| `host.forward.enabled` | Opt-in per frame (default `false`, host-local): every bd that bh runs for a pointed cut-over hive (`bh work` and the `bh bd` passthrough: create, update, claim, comment, dep, close) writes on the hive's current primary, under the primary's guard. See [FORWARD-WRITE-PATH.md](FORWARD-WRITE-PATH.md). |
| `host.forward.endpoints.<frame>.*` | The hive server of primary frame `<frame>`: same fields as `hq.sql.<role>.*` (`host`, `port`, `database`, this frame's `user`, `tls_mode`, `server_name`, `ca_file`, `credential`). `tls_mode: required` needs `ca_file` and `server_name`. |
| `host.forward.serve.enabled` | Opt-in per frame (default `false`): this frame's hive server takes forwarders; `bh doctor` reports its watched globals, read-only root and grant conformance. |
| `host.forward.serve.operators` | Logins that are not forwarders (default `root`, `watchdog`; Dolt's built-ins always). Every other account must hold the table-scoped forwarder shape. |
| `host.forward.serve.require_tls` | Forwarder accounts are created, and must stay, `REQUIRE SSL` (default `true`). |
| `host.forward.serve.quiesce_before_reset` | Kill forwarder sessions before a divert reset (default `true`). |
| `host.forward.serve.watched`, `unwatched` | Overrides, additions and removals for the watched globals (default `dolt_force_transaction_commit=0`, `dolt_transaction_commit=0`, `read_only=0`, `max_connections=100`). |
| `host.forward.serve.root_path` | The hive server's `DOLT_ROOT_PATH`, checked read-only by `bh doctor` (default empty: not checked). |
| `hive.adopt_existing` | Opt-in per host (default `false`): `bh hive add` and `bh hive onboard` adopt an existing hive's own prefix and project id — read from a local checkout's store, then from the remote's `refs/dolt/data` (a shallow `dolt clone` under bh's cache dir) — instead of deriving them from the repo name; the project id is recorded on the `managed_repos` entry. Onboarding a registered hive then needs no `--clone-url`, and a zero-footprint clone bootstraps into the hive's own shared-server database (the sanitized prefix), never bd's generic `beads` (bh-m2irb). |
| `hive.adopt_probe_timeout` | Seconds a remote identity probe may take before falling back to the derived prefix (default `120`). |
| `hq.sql.placement_writer` | The **director credential** (0.23.0): same fields as `hq.sql.<role>.*`. Read **only from the operator settings file** (`BH_HQ_OPERATOR_SETTINGS` or `--operator-settings`), never from `host.yaml` or fleet config; the file is refused when it also binds `hq.sql.runtime`. It holds `UPDATE` on `hq_live_hive_leases` and `INSERT/UPDATE/DELETE` on `hq_live_failover_policy`, no other write right. Used by `bh hq placement` and by the host daemon's failover loop. No setup step creates it; provision it by hand: [Provision the director account](design/hq-placement-runbook.md#provision-the-director-account). |
| `hq.sql.release_catalog` | The **release catalog writer** (bh-vfrem.4): same fields as `hq.sql.<role>.*`. Read **only from the operator settings file**, never from `host.yaml` or fleet config; refused beside `hq.sql.runtime`. Holds `INSERT` on `hq_release_catalog` (plus `EXECUTE` on `dolt_add`/`dolt_commit`) and no other write right. Used by `bh hq release-catalog import\|verify\|revoke`; see [HQ](HQ.md#release-catalog). |
| `hq.release_catalog.auto_import` | HOST-local opt-in (default `false`): the host daemon imports each new PyPI release into the signed release catalog on a timer, with the same verification as `bh hq release-catalog import`. Needs `dolt-server` HQ, a settings file with `hq.sql.release_catalog` and `beadhive[release-verify]`; the daemon refuses to start otherwise. |
| `hq.release_catalog.interval_seconds` | Seconds between PyPI listings while `auto_import` is on (default `3600`, range `(0, 86400]`). |
| `hq.sync.enabled` | HOST-local opt-in (default `false`, `bh-8fdm2h`): the host daemon publishes HQ's Beads state on a timer, like `hive.sync.auto_push` does for a hive, on the host that holds HQ's store (the factory). Only the holder of HQ's writer authority pushes HQ's `main` (`bh-glo8e3.3`): the loop decides it with the guard's own fence check for the `kind=hq` entry (the in-data `bh_writer` once HQ is cut over, else the host lease); any other host records a `skipped` outcome naming the holder and pushes nothing, and authority it cannot read fails closed the same way. Each push is `Engine.push_state`, the fenced path `bh hive sync remotes --push` takes, so it takes the per-store push lock a manual `bh hq push` also takes (they wait for each other, never double-push); a failed push backs off within `hq.sync.retry_backoff`. Until a push lands the store carries the flush-pending marker (`$BH_HOME/run/state-push/<store>.flush.json`, written by `state_push.note_unpushed`, the one `bh doctor` and `bh hive ready` read). `bh hq push` stays the explicit flush (it also pushes HQ's git half; the loop publishes only the Beads store). The daemon must be running, and restarted when nothing had `hive.sync` or `hq.sync` on at start. |
| `hq.sync.interval` | Time between HQ publishes while anything is pending (`30s` / `10m` / `2h` or ISO-8601; must be positive). Default `10m`. |
| `hq.sync.retry_backoff` | Exponential backoff `<first>..<cap>` after a failed HQ publish. Default `30s..10m`. |
| `hq.release_catalog.backfill` | HOST-local opt-in (default `false`, since 0.45.2; bh-crgwa7): with `auto_import` on, also re-import catalogued, unrevoked versions from 0.44.0 on that lack their per-artifact rows, oldest first. Idempotent; a refused backfill never blocks a newer release. A host key, never a fleet key. See [HQ](HQ.md#release-catalog). |
| `hq.release_catalog.backfill_max_versions` | Most versions the backfill re-imports per tick (default `1`, range `1`–`50`). Each version costs about six unauthenticated GitHub API calls (limit 60 an hour); a rate limit (403/429) ends the tick without using an attempt. |
| `hq.release_catalog.operator_settings` | Absolute path of the settings file carrying `hq.sql.release_catalog` (else `BH_HQ_OPERATOR_SETTINGS`). |
| `hq.release_catalog.trusted_root` | Absolute path of a pinned Sigstore `trusted_root.json` for offline verification (default empty: refresh the TUF root online). |
| `host.daemon.failover.enabled` | Opt-in (default `false`): the host daemon runs the director's unattended failover loop. Needs `dolt-server` HQ and a settings file with `placement_writer`; the daemon refuses to start otherwise. |
| `host.daemon.failover.interval_seconds` | Seconds between observations (default `60`, range `(0, 3600]`). Keep it well under `failover_after / 2`: a longer gap resets the observed window. |
| `host.daemon.failover.max_primary_spread` | Integer `>= 1` (default `2`): `bh doctor` warns when the busiest executor holds more hive primaries than the least busy by more than this. Invalid values are refused, never clamped. |
| `host.daemon.failover.operator_settings` | Absolute path of the settings file carrying `placement_writer` (else `BH_HQ_OPERATOR_SETTINGS`). |
| `host.daemon.config_refresh.enabled` | Opt-in (default `false`): the host daemon keeps the cached effective HQ config young, so the first command after a pause does not wait for the read. See [HQ.md](HQ.md#keeping-the-entry-young). |
| `failover_after`, `executor_floor` (**not config keys**) | Failover thresholds are per role and per hive and live in HQ **data**, in the `hq_live_failover_policy` table beside the placement row (`scope`, `setting`, `seconds`; scope is a hive prefix or the fleet default `*`). They are never `host.yaml` or fleet-config keys. Defaults: `executor` 3600 s (60 min), `transient` 1800 s (30 min); a viewer is never placed. The executor floor (setting `executor_floor`, fleet scope only) defaults to 2700 s (45 min). Set them with `bh hq placement policy` ([runbook, section 6](design/hq-placement-runbook.md)). Validation is on write and on load and a bad value is refused, never clamped: below the hard bounds (bd lease TTL plus reclaim grace, 15 min; `2 x (session TTL + sync interval)`, 10 min on `dolt-server` HQ) is refused, an `executor` value below the floor is refused, and a floor below a hard bound is refused. A floor from the hard bound up to 35.4 min (the measured false-stale stretch) is accepted with a warning. A row refused on load falls back to the fleet row, then the code default. |
| `BH_FORWARD_QUIESCE` (env) | `off` disables the forwarder-session kill before a divert reset. |
| `BH_FORWARD_PASSWORD` (env) | A forwarder's password when no fnox `credential` is configured. |
| `BH_FENCE_HELD_SESSION` (env) | Opt-in, default off (bh-a0ijl6). `1` (or `true`, `yes`, `on`) sends the server-mode fence engine's SQL (fence reads and writes, `CALL DOLT_FETCH`, `DOLT_RESET`, `DOLT_PUSH` of a frame branch, and the host daemon's `hive.sync` pending read) over one held PyMySQL session per hive database, as bd's own login, instead of one `bd sql` process per call. `bd dolt commit` and `bd dolt push` stay bd. The session is used only where bh can prove bd's endpoint: it checks `database()` and the store's `_project_id` against `.beads/metadata.json`. Under `BEADS_DOLT_SERVER_TLS` it connects as bd's `tls=true` does: verified TLS, the server's name checked, trust from `SSL_CERT_FILE` / `SSL_CERT_DIR` in bd's environment or the system's. A forwarded checkout, a unix socket, a credential command, a bd credentials file, or `dolt.host` / `dolt.port` in bd's `config.yaml` keep `bd sql`, with the reason logged once (`fence_held_session_off`). A connect that fails before anything is sent hands that call to `bd sql`; one that fails other than refused (a wrong login, an unknown database, a timeout) keeps that database on `bd sql` for 30 seconds before the next attempt. No config key. |
| `managed_repos[].frame_policy.config_revision` | Required policy revision label for a frame-managed hive. |
| `managed_repos[].frame_policy.requires` | Optional requirements: `isolation`, `trust_zone`, `arch`, `harness`, `harnesses`, and positive `max_sessions`. |
| `host.instance_ref` | HOST-only string (default empty). The substrate-owned instance identity of a frame (`host.frame_id` set), published in its host manifest by `bh host init`; `bh host init --instance-ref` overrides it. Never inferred: a frame role without it is refused naming this key. Not a fleet key. |
| `host.frame.capabilities.isolation`, `.trust_zone`, `.harnesses`, `.max_sessions` | HOST-only, no defaults. A frame's declared capabilities (`isolation`: `kvm`, `microvm`, `container` or `workstation`; `trust_zone`: `self-hosted` or `vendor-hosted`; `harnesses`: list of strings; `max_sessions`: integer `>= 0`), published in its host manifest by `bh host init` beside `frame_id`, `instance_ref` and the installed `release`; `arch` comes from the machine. A frame role (`host.frame_id` set) missing any of them is refused naming the key, so a `hq.route: api` frame can be open-admitted. A host with no `host.frame_id` is unchanged. |
| `execution_hives` (host document) | Optional list of hive prefixes the frame may execute (default: unset, no restriction). Frame `capabilities.isolation` also accepts `workstation` beside `kvm`, `microvm` and `container`. |
| `managed_repos[].frame_policy.evict_after_s` | Required positive finite interval used by protected takeover policy. |
| `managed_repos[].dolt_remote` | Optional HQ-declared desired Dolt remote for the hive (`dolt-remote-descriptor/v1`, [ADR](design/hq-dolt-remote-descriptor-adr.md)): `url` (required; `s3://bucket/path`, `aws://[table:bucket]/db`, `file:///abs`, `git+ssh://…`), `name` (default `origin`), `credentials` (host profile label; empty = ambient AWS chain). Absent keeps today's Git-origin behaviour. URLs with credentials, unknown S3 query keys or a location another hive already declares are refused with a value-free, path-specific error. Applied only by `bh hive remote --reconcile` and onboarding; see the [runbook](design/hq-dolt-remotes-runbook.md). |
| `managed_repos[].local_only` | Optional `{owner_host, reason}` marking a hive whose bead database exists only on its owning host (never published; [local-only hives](#local-only)). `owner_host` is the owner's `host_id`; `reason` is `push-denied`, `opt-in`, `external` or `migrated`. Absent = replicated (today). Refused beside `dolt_remote` or `stores`. Readable from release 0.39.0; writers refuse while a frame attests an older release. |
| `dolt.remote_credentials.<label>` | HOST-only credential source for descriptors naming `<label>`: `source` = `ambient` (default), `instance-role`, `aws-profile` (+ `aws_profile`) or `fnox` (+ `access_key_id`, `secret_access_key`, optional `session_token` fnox refs), plus optional `s3_checksums: when_required` (off by default; sets `AWS_RESPONSE_CHECKSUM_VALIDATION` and `AWS_REQUEST_CHECKSUM_CALCULATION` to `when_required` for every dolt/bd env using the profile and in the rendered server credentials file; required for multipart objects on Garage, see docs/TWO-STORES.md). Lookups only; values are injected into the one bd child that needs them and never printed, logged or stored. |

Each HOST-local `hq.sql.<role>.tls_mode` independently accepts `required` (the default)
or `disabled`. `required` verifies the configured CA and matching `server_name`, requires
TLS 1.2 or newer and native MySQL `CLIENT_SSL` advertisement before authentication, and
never falls back to plaintext after a TLS failure. Existing bindings retain that behavior
when the setting is omitted.

`disabled` is an explicit operator choice for a plaintext MySQL listener, including a raw
Caddy layer4 TCP proxy. It does not require `ca_file` or `server_name`. Credentials and SQL
traffic can be exposed on the network; the proxy alone provides no TLS protection. Keep
this choice in HOST configuration and select it separately for each intended principal.
Endpoint validation, fnox broker retrieval, driver pinning, deadlines, redacted errors,
reconnect refusal, and signed runtime authority/admission checks still apply. Runtime
cross-database transactions require matching endpoint and transport policy for their
config and runtime bindings so a plaintext runtime connection cannot bypass a required
config-reader TLS policy. See the [migration examples](design/dolt-hq-config-migration-runbook.md#host-local-sql-transport).

The SQL credential broker requires **fnox 1.36.0**. It searches the fixed administrator
directories `/run/current-system/sw/bin`, `/usr/local/bin`, and `/usr/bin`, plus
`/opt/homebrew/bin` on macOS. On macOS it also supports `mise install fnox@1.36.0` in
the [default mise installation directory](https://mise.jdx.dev/directories.html):
`~/.local/share/mise/installs/fnox/1.36.0/fnox`. This removes the need for a manual
`/usr/local/bin/fnox` symlink. The account database determines the home directory;
`HOME`, `PATH`, mise/XDG directory overrides, repository configuration, and mise shims
do not select the broker. The account home and every installation path component must
be owned by the account or root, have no group/other write permission, and contain no
symlinks. The binary must be a regular executable file. Custom mise layouts require
an administrator installation in one of the fixed directories. Version checking and
credential retrieval retain the shared deadline, noninteractive invocation, bounded
output, and redacted failures.

`bh config schema --json` lists the public config rows. The current authoritative generated
package schema is
[`config-v1.schema.json`](../src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json).
Settings `schema_version: 1`, SQL storage metadata v3, signed Git carrier v2, frame heartbeat
domain/API versions and the versioned `docs/schemas/wire` snapshots are separate contracts;
an added config key does not itself require a wire-schema bump.

### Trust-profile keys {#hq-trust-profile-keys}

The [trust profiles and capabilities ADR](design/hq-trust-profiles-and-capabilities-adr.md)
(accepted): every key it names has shipped and is in the table above: `hq.trust_profile`,
`hq.admission_policy`, `hq.placement_mode`, `hq.tenure`, `hq.tenure_refresh`, `hq.tenure_cache`,
`hive.write_policy`, `hive.readiness_warning`, `hive.readiness_window`, `hive.adopt_existing`
and the `hive.sync.*` family. Its 2026-12-05 amendment adds the per-hive
[`work.integration.mode`](#work-integration-mode) and
[`work.integration.max_retries`](#work-integration-shared-land). `bh config schema --json` and the generated
[`config-v1`](../src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json) artifact
carry them. `host.roles` is a field of the host manifest (`hosts/<host_id>.yaml`,
`bh host init --role operator,executor`), not of `config.yaml`; see
[Host roles](FRAME-FLEET-MEMBERSHIP.md#host-roles).

**Migration.**

- `host.role` -> `host.roles`: no migration is required. A manifest with only `host.role` reads
  as the one-element set and serialises exactly as before; record several with a comma-separated
  `bh host init --role` ([Host roles](FRAME-FLEET-MEMBERSHIP.md#host-roles)).
- `hq.default_authority_mode` -> the profile's authority column: nothing to rewrite. An
  explicit `hq.default_authority_mode` keeps overriding that column, and a fleet that set
  `hq.default_authority_mode: trusted` and names no profile keeps 0.24.0's behaviour (the
  `verified` profile with `trusted` authority and join auto-admit). To adopt a profile's
  admission, placement, write-policy and tenure knobs together, publish it with
  `bh hq authority profile-<name> --confirm`; `mode-trusted` / `mode-signed` still set the
  authority mode alone. See [Migrating to trust profiles](HQ.md#trust-profile-migration).

## `config.yaml` schema

```yaml
delimiter: ":"                       # label delimiter (provider:github, …)

# Recognized provider labels (git hosts — the auth/fetch mechanism, not a repo group's
# on-disk path; see INTEGRATIONS.md). A plain list — no codes.
# May be omitted entirely when the git-workspace integration is enabled (loaded from there).
providers: [github, gitlab, gitea]

# org (full name) -> {code, policy}.
#   code:   used in prefixes (ag-infra). If an org is absent, code falls back to
#           sanitize(name)[:2] and policy to personal — so most orgs need no entry.
#   policy: required = org-native repos MUST use "<code>-<repo>" (enforced at hive init)
#           personal = code is only a suggestion
orgs:
  agentguides: {code: ag, policy: required}

# Repos bh ignores entirely (labels sync skips, hive init refuses, doctor de-noises).
exclude:
  orgs: [SimplicityGuy, bcripe-xealth]
  repos: []                          # "<group>/<account>/<repo>" — matched on the repo-group
                                      # PATH, not the provider type (a "contrib" group with
                                      # provider=github excludes as "contrib/…", not "github/…")

# Non-identity label dimensions. open vs closed is decided by whether `values:` is present:
#   no values:    → open set (any value)
#   values: [...] → closed set (only those pass validation)
#   values: []    → closed but reserved (nothing valid yet — locks the dimension)
dimensions:
  component: {description: "Functional area (iac, runtime, docs)."}
  size:      {description: "Effort estimate.", values: [xs, s, m, l, xl]}
  tag:       {description: "Free-form workflow tag."}

# git-workspace is a required dep, not an optional toggle (see INTEGRATIONS.md) — no `enabled`
# flag; bh always reads whatever workspace*.toml it finds.
git_workspace:
  # path: ~/workspace/workspace.toml   # default: glob $GIT_WORKSPACE/workspace*.toml
  # hive_match: flexible                # how `bh -r <id> …` resolves: flexible | prefix | triplet

# Optional orca integration — registers git-workspace clones with orca (see INTEGRATIONS.md).
# Its own `enabled` flag is the only gate (disabled unless set — default false).
orca:
  enabled: false
  # data_path: ~/.config/orca/orca-data.json   # default: platform-aware (see INTEGRATIONS.md)
  # worktrees: false                           # opt in to orca-delegated worktree create/remove
  # worktrees:
  #   enabled: false
  #   fallback: false   # true = degrade to native git on delegation failure (default: hard fail)

# Optional agent-hitch launch integration (see INTEGRATIONS.md). No AND-gate on any other
# plugin; disabled unless the flag below is set (default false). `bh plugin hitch up <target>
# <profile>` only — never a change to bh's default launch path (`bh role`).
hitch:
  enabled: false
  # repo: ~/workspace/github/briancripe/agent-hitch   # required to actually launch
  # command: hitch                                     # override the hitch CLI command/path
  # root: ~/.beadhive/hitch   # persistent Config Directory root (ephemeral: false only)

# Optional local Dolt server (see DOLT.md).
dolt:
  backend: docker                      # colima | docker | podman | none

# Soft-archive graveyard settings (bh hive retire destination).
archive:
  dir: ~/workspace/.archived           # default: $GIT_WORKSPACE/.archived
  window_days: 30                      # default age threshold for `bh hive archive prune`

# Retention for the three backup roots — see docs/design/backup-retention-boundary-adr.md.
backup:
  hq_keep: 5            # dated dirs kept under ~/.beadhive/hq-backups/ (auto-pruned)
  hive_cap_mb: 500       # size (MB) past which `bh backup reclaim --root hive` rotates
  hive_rotate_keep: 3    # rotated .beads/backup.<ts>/ generations kept after a reclaim

# Multi-host policy — the HOST lease (host <-> hive), NOT bd's worker lease (worker <-> issue).
# See docs/design/multi-host-model-adr.md, Amendment 1 (§3 for these numbers, §5 for the
# host-lease vs worker-lease vocabulary split).
# FLEET-scoped. Per-host variation comes from that host's `role` in hosts/<host_id>.yaml, which
# SCALES the ttl below — never a per-host override of these keys. Since 0.23.0 (bh-12hev) the
# lease's expiry never gates a write: it is a failover/liveness HINT only (see
# docs/design/hive-writer-partitioning-adr.md §4). Legacy hives (no in-data bh_writer) still
# renew it best-effort from write verbs and the dispatch loop, as a liveness hint until M8
# placement — a failed renewal is logged, never refused. Cut-over hives don't renew it.
host:
  lease:
    renew_interval: 300                # legacy hives: renew when within this of the expiry hint
    ttl: 1800                          # seconds until the expiry hint; past it a lease is takeable

# One entry per managed hive — maintained by `bh hive init` (add) + `bh label sync`.
#   kind: org-native | personal | prototype | fork ; forks add upstream: "owner/name"
#   provider: the repo-group PATH (not necessarily the provider type — see INTEGRATIONS.md);
#             the stored key name is unchanged for backward compatibility.
managed_repos:
  - {"provider": "github", "org": "agentguides", "repo": "infra", "prefix": "ag-infra", "kind": "org-native"}
```

### Notes on the file

- It's the **registry** — the single source of truth ([LABELS](LABELS.md), [HIVES](HIVES.md)).
- `bh` round-trips it with `ruamel.yaml`, preserving comments and the one-flow-mapping-per-line
  style of `managed_repos`, so `bh hive init` / `bh label sync` edits produce minimal diffs.
- There is **no `enforcement:` block** — enforcement is fixed behavior, not config
  ([LABELS](LABELS.md#enforcement)).
- Provider entries carry **no codes** (only org codes go in prefixes).
- Re-registering a hive (`bh hive init`, a prefix repair) rewrites only the keys `register`
  owns (`provider`, `org`, `repo`, `prefix`, `kind`, `upstream`, `furnish`, `contribution`);
  every other key on the entry — per-hive overrides, `frame_policy`, `stores`, `local_only` —
  is carried.

### `managed_repos[*].local_only` — local-only hives {#local-only}

Optional, and absent by default (absent = replicated, today's behaviour). Present, it marks a
hive whose bead database exists only on its owning host:

```yaml
managed_repos:
  - {provider: "github", org: "acme", repo: "tool", prefix: "tl", kind: "prototype",
     local_only: {owner_host: "6f1c…-uuid4", reason: "push-denied"}}
```

| Key | Type | Meaning |
| --- | --- | --- |
| `owner_host` | string, required | The owning host's `host_id` (`host.yaml`): a non-empty, trimmed id, never a label or `frame_id` |
| `reason` | enum, required | `push-denied`, `opt-in`, `external` or `migrated` |

Presence is the flag: there is no `enabled: false` form, and clearing it deletes the key. It is
fleet data that `register` does not own, so a forced re-register carries it. Only onboard (a
first registration), `bh hive repair --local-only --yes` (sets it) and `bh hive replicate`
(clears it after a verified publish) write it; do not hand-edit it. The `reason` members are
frozen once published. It cannot be combined with `dolt_remote` or `stores`: an HQ-declared
remote is already replicated. Config `schema_version` stays 1 (an optional key with an absent
default is additive). Behaviour (hives-ready skip, owner-only leases and claims, onboarding
refusal elsewhere, `bh host retire` refusal, the 0.39.0 rollout floor): see
[HIVES](HIVES.md#local-only-hives-bh-sj2bf).

### `managed_repos[*].stores` — internal and public bead stores {#stores}

Optional, and absent by default: an entry without `stores` is one store at the checkout's
`.beads`, exactly as before. Declaring it splits the repository into a private, operational
`internal` store and an optional `public` projection store
([two-store-scope-adr.md](design/two-store-scope-adr.md)):

```yaml
managed_repos:
  - {provider: github, org: beadhive, repo: beadhive, prefix: bh,
     stores: {internal: {remote: beadhive-private},
              public: {prefix: bhpub, path: ~/.beadhive/stores/github/beadhive/beadhive/public,
                       remote: git-origin, source: github-issues}},
     dolt_remote: {name: beadhive-private, url: "s3://<bucket>/internal/beadhive"}}
```

| Key | Default | Rule |
|---|---|---|
| `prefix` | internal: the hive `prefix` | public: required; unique across every managed store |
| `path` | internal: the checkout's `.beads` | public: required, absolute or `~`, unique fleet-wide |
| `remote` | internal: the hive `dolt_remote.name` when one is declared; public: its nested `dolt_remote.name` | the name of the store's Dolt remote descriptor, never a URL: internal names the hive's `dolt_remote` (`bh-b1scz`), public names its own nested one; `git-origin` = the code origin's `refs/dolt/data`; internal may not be `git-origin` when a public store exists |
| `dolt_remote` | none | public only: the store's own `dolt-remote-descriptor/v1` (`{url, name, credentials}`, same rules as `managed_repos[].dolt_remote`); registered on the public store after it is minted |
| `authority` | internal `local`, public `remote` | internal must be `local`, public must be `remote` |
| `sync` | `local`: `push-pull`; `remote`: `pull-only` | `local` allows `push-pull`/`none`; `remote` allows `pull-only`/`none` |
| `source` | none | public only: `github-issues` |
| `dispatch` | internal yes, public no | a public store can never be operational |
| `adapter` | none (unbound) | public only, and requires `source`: the plugin id of the tracker adapter serving the store; known ids: `tracker-github` (serves `github-issues`). Fleet-owned intent only: it never enables a plugin, a read or a write ([tracker-adapter-plugin-adr.md](design/tracker-adapter-plugin-adr.md)) |

`bh config validate` rejects a `stores` block without `internal`, duplicate prefixes, paths or
remote names across the fleet, every invalid authority/sync combination, an internal `remote`
that is not the hive's `dolt_remote`, a public `remote` with no descriptor of its own, and two
descriptors (hive-level or nested) sharing one Dolt remote location.

`adapter` is checked at load from the document alone: an unknown id, a value that is not a
plugin id (rejected without being repeated), an adapter without `source`, an adapter on the
internal store, and an adapter serving another source are errors. The projection never reads it.
**Do not declare `adapter` yet:** a host whose binary predates the key cannot resolve any store of
that hive, so the key stays unused until the schema has rotated to every host (`bh-uf986`).
Validation errors of the stores block never repeat an input value.

A public store with `source: github-issues` and `sync: pull-only` is filled only on demand by
`bh hive remote sync <hive> --store <prefix> --pull-only` (formerly `bh hive project-issues`) — a
pull-only `bd github sync` into that
store, with the credential taken from the environment (`GITHUB_TOKEN` / `GH_TOKEN` / `gh auth`)
and never written to config ([github-issue-projection.md](design/github-issue-projection.md)).

The public store is synced only on demand by `bh hive remote sync <hive> --store <tracker> [--pull-only]
[--dry-run] [--json]` (pull, then fast-forward push; `--force-with-lease <sha> --confirm` is the
guarded one-time replacement). `bh hive project-issues` is its deprecated `--pull-only` alias.

A pull leaves the rows it imported in the store's Dolt working set: `bd github sync` does not commit
them, and only the push leg's `dolt commit` records them. Every pull report (human and `--json`)
therefore carries `uncommitted` (the rows `bd diff HEAD WORKING` finds, `0` when clean, `null` when
bd could not be read), `committed` and `warnings`; a non-zero count prints a `warning:` line and
never changes the exit code. `tracker_sync.commit_after_pull` (host-owned, **default `false`**)
commits the pulled rows with a descriptive `dolt commit` after a successful pull; with it off the
behaviour is unchanged apart from the report.

| Key (under `tracker_sync`) | Default | Meaning |
|---|---|---|
| `commit_after_pull` | `false` | strict boolean: after a successful pull (identity verified), `bd dolt commit` the working set; a failed commit is reported as a problem (exit 1) |
| `overlap_repull` | `false` | strict boolean: after bd's incremental pull, re-pull (`--issues=<numbers>`) every issue the hive's bound tracker adapter reports since bh's own inclusive checkpoint, so an edit bd's end-of-sync `last_sync` skipped still lands ([github-issue-projection.md](design/github-issue-projection.md), bh-clqa5). Needs `plugins.tracker-github` with `issues.read` and the store's `adapter` binding; without them the sync refuses. A failed listing or re-pull is a problem (exit 1) and leaves the checkpoint where it was |

Running a partitioned hive — layout, bootstrap modes, explicit public sync and publication,
diagnostics, recovery, and the separate rollout gate for a live hive — is in the operator guide
[TWO-STORES.md](TWO-STORES.md).

### `plugins` and `plugin_kernel` {#plugins}

`plugins.<plugin_id>` is the canonical, plugin-owned namespace (the legacy top-level `hitch`,
`orca`, `repowise`, `herdr` and `observaloop` sections remain its compatibility aliases). Built-in
fragments are validated against their published `plugin-config-<id>-v1` schema; an unknown plugin
id is kept as inactive data, which an installed [third-party plugin](#third-party-plugin-settings)
may read and check. `plugin_kernel` is core-owned discovery policy:
`enabled.<plugin_id>` (a boolean override; `false` always wins), `capability_owners`
(`capability.id@MAJOR` to plugin id) and `allow_external_entry_points` (default `false`). Both
are **host-owned**: a fleet push cannot switch a plugin on. Both are absent by default.

#### Out-of-process plugins (`bh-plugin/1`) {#out-of-process-plugins}

A plugin can run as its own process and speak `bh-plugin/1` instead of being imported (wire
release 2.39.0). This is **off by default** and changes nothing until both gates are open:

1. `plugin_kernel.allow_external_entry_points: true`; and
2. `plugin_kernel.enabled.<plugin_id>: true`, the per-plugin opt-in. Unlike a built-in plugin, a
   process plugin is never on by default, and `false` or an absent key keeps it unloaded.

The plugin is then selected for a slot by `plugin_kernel.capability_owners`, for example
`worktree.manager@1: my-manager`. An owner that names a third-party id (anything but `native`)
is a process plugin. Today only the `worktree.manager@1` slot has a published payload schema,
so it is the one slot a process plugin can serve. `worktrees.manager` stays `native`.

An owner that cannot be used (a closed gate, a plugin that is not installed, a failed discovery
or handshake) makes the worktree command refuse with the reason. It never falls back to the
built-in manager.

A Python plugin is written with the stdlib-only `beadhive-plugin-sdk` package
(`packages/beadhive-plugin-sdk/README.md`): it serves the provider class that implements the port
in process today, unchanged, and keeps the protocol's rules (full duplex, shutdown then EOF,
valid Unicode, refusals that name the field).

A plugin is installed as one directory per plugin id below a plugin root: `<root>/<id>/manifest.json`
beside the executable the manifest's `runtime.executable` names. The roots are the
`BH_PLUGIN_PATH` list (default `~/.beadhive/plugins`). Discovery reads the manifest files and
starts nothing; the process starts when the slot is first used. The host passes the plugin only
its own `plugins.<plugin_id>` settings and a scrubbed environment (`PATH`, `HOME`, locale and
temp-directory variables), so an ambient token such as `GH_TOKEN` is not inherited.

Safety rules the host enforces:

- The executable and `manifest.json` must resolve inside the plugin's directory. Anything that
  fails the trust rules below is refused as a manifest source failure.
- The `initialize` digest covers the manifest only. It ties the running plugin to the manifest
  discovery validated; it does not hash the executable, so the trust rules below are what
  protect the executable.
- Version probes of declared executables (for example `git`) run only after discovery validated
  the manifest, on a plain basename, with the same scrubbed environment.
- `BH_PLUGIN_HANDSHAKE_TIMEOUT` (seconds, default 30, `0` for none) bounds the handshake and
  `BH_PLUGIN_CALL_TIMEOUT` (default none) bounds each reply wait. A plugin that exits, hangs
  past a deadline or sends garbage is reported as one error naming it (`✗ plugin '<id>'
  failed: ...`, exit 1) and torn down at once.
- A request the plugin refuses as invalid (`-32602`, for example a bytes-form path with an empty
  identity) is reported as a worktree manager error carrying the plugin's message.
- With the gates on, `bh doctor` and build-verify also read the process manifests, so a
  configured owner is not reported as missing. They start no plugin. The only thing they run is a
  `--version` probe of the executables a process plugin's own manifest declares (scrubbed
  environment, plain basenames); built-in plugins' executables are not probed.
- A plugin that fails (exits, hangs, or sends an invalid reply) stays failed for the life of the
  bh process: later calls raise the same error and the plugin is not respawned.
- The plugin's directory, every directory between it and the executable, and every ancestor of
  the plugin directory must be trusted: owned by you or root, and not writable by group or
  others. The ancestor walk ends at your home directory when the plugin root is inside it, and
  otherwise goes all the way to `/`. A sticky directory that is not yours (`/tmp`) is accepted as
  an ancestor. Inside a user namespace (a container or sandbox) an owner the kernel cannot map
  (the overflow uid, `nobody`, when no mapped range contains it) counts as root there; on a
  normal host it does not. The plugin path is walked component by component without resolving
  it first: the directory holding every component, link or not, and every link target's chain,
  must be trusted. The plugin is spawned with its resolved directory as its working directory.
  The checks are repeated immediately before every spawn. If a refusal says "writable by group
  or others" because your umask is `002`, run the `chmod g-w,o-w` it prints.

#### Third-party plugin settings {#third-party-plugin-settings}

A third-party plugin, such as a [runtime package](RUNTIME-INTEGRATION.md#plugin-settings), owns
`plugins.<plugin_id>`. It can be set at the top level, for every hive, and again on one hive's
`managed_repos` entry (`managed_repos[].plugins.<plugin_id>`):

| Where it is set | Key | Value |
|---|---|---|
| top level | `plugins.gascity.city_path` | `/srv/city` |
| top level | `plugins.gascity.limits.sessions` | `4` |
| hive `tl`'s entry | `plugins.gascity.limits.sessions` | `1` |

For hive `tl` the effective settings are `{city_path: /srv/city, limits: {sessions: 1}}`; every
other hive gets `{city_path: /srv/city, limits: {sessions: 4}}`.

- **Merge.** The hive block is merged over the top-level one: mappings merge key by key, lists
  and scalars replace. **The per-hive value wins**, also over a value the host set itself. A hive
  cannot remove an inherited key (`null` replaces the value with null).
- **Ids.** A plugin id is lowercase letters, digits and `-`. A per-hive `plugins` block refuses
  the ids of built-in plugins (`herdr`, `hitch`, `observaloop`, `orca`, `repowise`,
  `tracker-github`, `beadlog-xtdb`). Their existing keys are unchanged, and a fleet push still
  cannot switch one on. Each per-hive block must be a mapping. The published config schema states
  the same id rule.
- **Settings never enable anything.** No block, key or value (not even `enabled: true`) selects a
  runtime, enables a plugin or imports its code at config load. A runtime is selected only by
  [`work.runtime`](#workruntime--what-wakes-the-lifecycle). Absent settings change nothing.
- **Who may set what.** A top-level third-party block belongs to neither partition: `fleet.yaml`
  may declare it and a host's `config.yaml` may add or override keys (the host wins over the
  fleet there). Put machine-specific values, such as local paths, in the host block.
  `managed_repos` is fleet-owned, so when a fleet exists a per-hive block lives in `fleet.yaml`
  and **a host cannot override it**.
- **Values** must be plain JSON data (the published `fleet.json` refuses dates and non-string
  keys).

**No secrets.** Never put a token, password or private key in these settings, or in any other
config key. Config files are copied, committed to HQ and read by every host, `bh config get` and
`show` print them, and `bh config set` echoes each value it accepts. Store a *reference* instead,
such as the name of an environment variable, a keyring record or a file path, and let the plugin
resolve it where it runs. The SQL HQ additionally refuses to publish keys named `password`,
`secret`, `token`, `api_key`, `private_key` or `credential` and URLs with credentials. Do not
rely on that: it is not a secret scanner.

**Setting and reading.**

```sh
bh config set plugins.gascity.city_path /srv/city                        # this host
bh config set plugins.gascity.city_path /srv/city --scope fleet          # fleet.yaml
bh config set hives.tl.plugins.gascity.limits.sessions 1                 # one hive (fleet.yaml)
bh config get plugins.gascity --hive tl                                  # as the hive sees it
bh config validate
```

`hives.<id>.…` writes `fleet.yaml`. A standalone host with no `fleet.yaml` has no such target:
add the `plugins:` block to the hive's existing `managed_repos` entry in `config.yaml` by hand,
then run `bh config validate`.

**Checks.** A plugin may declare a JSON Schema for its settings
([how to declare one](RUNTIME-INTEGRATION.md#declaring-how-settings-are-checked)). Without a
declared check, including on a host that does not have the plugin installed, the block is
accepted as data.

**A check is third-party code, and naming a plugin in config runs it.** When a config has a
`plugins.<plugin_id>` block, top-level or per hive, each operation in the table below that judges
or reads that block imports the `beadhive.plugin_settings` entry point of that name from any
installed package, and calls it if it is callable. It runs in the `bh` process with the
operator's permissions, including on the host that publishes the fleet config.
**`plugin_kernel.allow_external_entry_points` does not control this**: it governs only the plugin
kernel's manifest discovery, so `false` (its default) does not stop the import, and neither does
`plugin_kernel.enabled.<plugin_id>: false`. To stop it, uninstall the package. Install only
packages you trust.

With a declared check:

| Where | What is judged | On a failure |
|---|---|---|
| config load, HQ document reads | nothing: the plugin is not even looked up | config always loads |
| `bh config set` (and the MCP `config_set` tool) | the result of the write, for each plugin whose block it touches: the layer written (`--scope fleet` and `hives.<id>`: the fleet document alone; host: the host over the fleet) | refused, nothing written, when the problem is at or under the key being set, or on a parent of it below the plugin block (see below); any other problem in that plugin is a warning. `unset` is never checked |
| `bh config validate` | the merged config: each top-level block, and each overriding hive's merged settings | error, exit 1 |
| publishing the fleet config to HQ | the fleet document's blocks and per-hive merges, only for a plugin whose settings this publication changes | the publication is refused |
| [`beadhive.runtime.plugin_settings()`](RUNTIME-INTEGRATION.md#plugin-settings) | the merged settings that call returns | `PluginSettingsError` |

- **A refused value is never printed.** Messages name the key and the schema's own constraint,
  for example `plugins.gascity.city_path: refused by the plugin's check (type: "string")`. A key
  nested below a plugin's direct settings that the schema does not itself name (an entry of a
  map-valued setting) is shown as `<item>`.
- **Adding keys one at a time.** A missing required key does not block setting a different key
  of the same block; it is a warning until it is added. The same holds for a parent that only
  waits for more keys (`required`, `dependentRequired`, `minProperties`, or an `anyOf`/`oneOf`
  with a branch that lacks nothing but keys).
- **A wrong parent is refused.** `bh config set plugins.gascity.limts.sessions 3` creates `limts`,
  and `plugins.gascity.city_path.x /a` turns `city_path` into a mapping. When the schema does not
  allow that parent, and more keys could not make it valid, nothing is written. This holds for
  every layer, and the refusal names the parent as you typed it. One limit: a constraint on the
  **plugin block as a whole** that no single key accounts for, such as `maxProperties` or `not`
  on the block, is only a warning for a write of a key below it. `bh config validate` reports it
  as an error.
- **The fleet document is only one layer**, because each host may add keys of its own. So a
  publication, and a `--scope fleet` or `hives.<id>` write, do not refuse a failure that more
  keys could cure: a missing `required` or `dependentRequired` key, `minProperties`, or an
  `anyOf`/`oneOf` about the block as a whole. `bh config validate` and `plugin_settings()` on a
  host see the merged settings and do report them.
- **The top-level block is judged on its own too**, because a hive without an override reads
  exactly that. A key the schema `required`s must be in it even if every overriding hive sets it.
- **A broken check fails closed.** If the declared check cannot be loaded or run (the import or
  the callable raises, the result is not a valid JSON Schema, it uses a `$ref` outside itself,
  evaluation raises, or two installed packages declare the same id), every row above that judges
  that plugin refuses, naming only the exception type. Load, `unset` and unrelated keys keep
  working. Upgrade or uninstall the package.
- **Publication uses the publisher's installed plugin.** A publisher without it publishes the
  block unjudged. Settings a publication leaves unchanged are not judged again, so a new or
  stricter plugin cannot block an unrelated publication, and removing a block is never judged.
  A change to a plugin's settings is judged as a whole, so a bad value that is already committed
  must be fixed (or removed) in the same or an earlier publication. The same applies to the HQ
  Git mirror commit, where "unchanged" is measured against its `HEAD`.
- The frame heartbeat's config verdict does not run plugin checks.

**Before using a per-hive block on a shared fleet, upgrade every host and service that reads the
fleet config.** To a `bh` without this feature, **one `managed_repos[*].plugins` block on one hive
makes the whole `fleet.yaml` invalid**: not that hive alone, and not only plugin commands. Checked
on the source from just before this feature (`ca1666ef`), with such a block in a local
`fleet.yaml`:

| Effect | Checked how |
|---|---|
| config load fails, so `bh config validate`, `bh config get delimiter` and `bh hive list` all exit 1 with `fleet document invalid at managed_repos.<item>: schema_additionalProperties` | run |
| the frame's `host-config-partition` check, part of the config verdict its heartbeat reports, is `fail` | that check run directly; what a failed check then does to the frame's eligibility was **not** run |
| HQ reads are refused: the signed Git store and the SQL store both validate the committed `fleet.yaml` with the function that refuses it | the two validation functions run directly; a read from a live HQ of either kind was **not** run |

A top-level `plugins.<plugin_id>` block was already accepted by that source. Publishing fleet
config remains an operator action.

`plugins.tracker-github` configures the GitHub tracker adapter. Every switch is off and every
boolean is strict (`"false"` is invalid, not truthy). There is no `repo` key: owner and
repository come from the bound hive's `provider`/`org`/`repo`. No key holds a credential, a
command or an approval; credentials stay ambient. The adapter's import package ships inside the
`beadhive` wheel; the optional `beadhive[github]` extra adds its one third-party dependency,
`githubkit` (legacy uv fallback, since the native routes install no extras:
`uv tool install --force 'beadhive[otel,github]'`, or `uv sync --extra github` in a checkout).
Installing the extra enables nothing, `import beadhive` never imports `githubkit`,
and enabling the plugin without the extra refuses naming `beadhive[github]`.

| Key (under `plugins.tracker-github`) | Default | Meaning |
|---|---|---|
| `enabled` | `false` | the plugin's own gate; off means no owner, no port and no network |
| `base_url` | unset (public API) | GitHub Enterprise Server prefix: https, no userinfo, query or fragment |
| `credential.sources` | `[env, gh]` | credential source names in precedence order; empty means anonymous |
| `credential.per_invocation_cache` | `false` | keep the first token resolved in memory for the rest of ONE command instead of deriving it again for every GitHub operation (one `gh auth token`, about 70 ms, each; bh-25fvb). Opt-in, and the one exception to the never-cached credential: the token lives only in that command's token source, is never written or logged, and a token rotated or revoked while the command runs is not picked up until the next command. Applies to the intake verbs, `bh plugin tracker-github` probes and the tracker overlap re-pull; never to the host daemon's discovery timer, which keeps its adapters for the daemon's whole life and derives the token per operation whatever this key says. The key governs only the token: a command's GitHub client and connection pool are reused for the whole command whatever this key says (the token is still resolved per operation, and sent per request, when the key is off; the daemon builds a client per operation), and the org's issue-field definitions are read once per command, not once per `issue.fields` write (re-read once when a field or option is missing from them or GitHub answers a `404`/`422`; bh-vy7dx, bh-n0h15). New in 0.35.5 (bh-25fvb): an older host rejects the key, so set it only once every host runs that release (the rotation order in [UPGRADING](UPGRADING.md#0354--0355--outbox-reopen-faster-batches-no-delivery-on-a-duplicate-of)) |
| `read.issues.enabled` / `read.comments.enabled` | `false` | enable `issues.read` / `comments.read` |
| `read.labels.enabled` | `false` | enable `labels.read`: read the repository's label definitions (name, color, description). A read, so no grant; new (bh-la587), see the rotation note below |
| `read.include_closed` | `true` | scope within a read, not a feature switch |
| `read.page_size` | unset | listing page size, 1 to 100 |
| `http_cache.enabled` | `false` | conditional requests for the id-reconcile pass |
| `timeout_seconds` | `30` | seconds before a connect or read is abandoned; a number in the range `(0, 300]` (an integer or a float): zero, negative, boolean, non-numeric, `inf`/`nan` and any value above 300 are refused at config load, by `bh config validate` and by `bh config set` (nothing is written), never clamped, and the refusal does not repeat the value. There is no way to disable the timeout, and 300 s is a hard maximum rather than a default: an effectively unbounded timeout would reopen that hole, and one hung request would stall `bh work discover`, the host-daemon discovery timer and the outbox sender for that tracker binding. GitHub API calls do not legitimately need longer, and `retry.max_total_wait_seconds` already bounds the waits between attempts. The adapter's transport enforces the same bound from the same constant |
| `retry.max_retries` / `retry.max_single_wait_seconds` / `retry.max_total_wait_seconds` | `3` / `60` / `120` | the retry budget; single wait at most the total |
| `write.comment.enabled` / `write.labels.enabled` | `false` | enable `comment.create` / `labels.change`: necessary, never sufficient (each write needs its own operator-approved grant) |
| `write.label_definitions.enabled` | `false` | enable `labels.define`: create or update the repository's label definitions. Repository-scoped, necessary and never sufficient (each use needs an operator-approved single-use grant); new (bh-la587), see the rotation note below |
| `write.labels.owned_prefixes` | `[]` | labels Beadhive owns; empty means no label write is possible, and `write.labels.enabled: true` with an empty list is refused at config load |
| `write.issue_close.enabled` | `false` | enable `issue.close`: close a bound issue with its reason (`completed`, `not_planned` or `duplicate`) as `PATCH /issues/{n}` with only `state` and `state_reason`, never the labels. Issue-scoped, necessary and never sufficient (each close needs its own operator-approved single-use grant). It is also the outbox's close gate: with it off no close is drafted, approved or sent (`close_disabled`); there is no separate intake key. New in 0.35.3 (bh-pr5ll), see the rotation note below |
| `write.issue_reopen.enabled` | `false` | enable `issue.reopen`: reopen a closed bound issue on the operator's say (`bh work outbox reopen`), the inverse of `issue.close`, as `PATCH /issues/{n}` with only `state: open`, never the labels. Issue-scoped, necessary and never sufficient (each reopen needs its own operator-approved single-use grant; the close's grant never reopens). It is also the outbox's reopen gate: with it off no reopen is drafted, approved or sent (`reopen_disabled`); there is no separate intake key. New in 0.35.5 (bh-ih484), see the rotation note below |
| `write.issue_type.enabled` | `false` | enable `issue.type`: read each issue's type (`TrackerIssue.issue_type`; unread while off) and set it to a type the organization defines as `PATCH /issues/{n}` with only `type`, never the labels. Issue-scoped, necessary and never sufficient (each write needs its own operator-approved single-use grant). It is also the outbox's `issue.type` gate (`type_disabled`); there is no separate intake key. New in 0.35.3 (bh-poqy0), see the rotation note below |
| `write.issue_fields.enabled` | `false` | enable `issue.fields`: read each issue's field values (`TrackerIssue.fields`; unread while off) and set named ones: one `GET /orgs/{org}/issue-fields` resolves the field id and checks the option, then `POST /issues/{n}/issue-field-values` adds only those values (every other field and the labels are kept). Needs the write role; a classic token needs `read:org`, and a fine-grained token or GitHub App needs the organization permission "Issue Fields" (read) for the field listing and the repository permission "Issues" (write) for the POST. Issue-scoped, necessary and never sufficient (each write needs its own grant). It is also the outbox's `issue.fields` gate (`fields_disabled`). New in 0.35.3 (bh-poqy0), see the rotation note below |

The adapter ships the read path and its writers, `comment.create`, `labels.change` (owned
prefixes only), `labels.define`, `issue.close` (the state and its reason only), `issue.reopen` (the
state only), `issue.type` and `issue.fields` (the type, or the named field values, only). Each write
flag binds its writer and nothing else, and each write still needs its own operator-approved
single-use grant (no key can supply one). A read or write whose flag is off is refused before any
request (a disabled writer has no method on the bound object).
`read.include_closed: false` narrows issue listings but never the full id snapshot used to detect
deletions (a closed issue still exists). Retries wait on the adapter's own budget
above, never on githubkit's built-in retry.

As with `adapter`, nothing in a shared config should set these keys until the schema has rotated
to every host (`bh-uf986`).

`write.issue_close.enabled` is new in 0.35.3 (bh-pr5ll), with the `issue.close` tracker operation
and the outbox's `issue.close` operation kind. It follows the same 0.35.0 rotation order: an older
host rejects the key, and a host older than 0.35.3 cannot decode an `intake.outbox` document that
holds a close (it fails closed on it), so **every host that reads the hive's outbox runs 0.35.3
before the key is set**. A close rides on a triage reply (`fixed` closes as `completed`, `reject`
as `not_planned`, `duplicate-of` as `duplicate`; `needs-info` never closes), is approved with
`bh work outbox approve <id> --op close:<digest>` and sent with `bh work outbox send <id> --kind
close`, and only after that record's comment and every other comment of the report are settled
and the report's latest labels record is sent (`close_not_ready` otherwise, before any request).
`bh work outbox backfill-close [--dry-run]` drafts the close for reports already closed whose
issue is still open, drafting the missing reply too when the report never got one. A report closed
at completion with delivery `merged` or `released` (it tracked work) whose issue is still open is
recovered too (bh-iyog8): the close (reason `completed`) is attached to its latest reply or
milestone record that carries a live comment and no close, whether that comment is already sent or
not, and with no such record the completion record (the `merged` or `released` wording) is drafted
with the close. A report with delivery `pending`, an unlinked report and a closed issue are skipped
with a reason; a re-run drafts nothing twice, and nothing is approved or sent. The probe reports
`issue.close` as `no` below the triage role. A `duplicate-of` close also names the canonical
report's issue (bh-iamru): the PATCH adds `duplicate_issue_id` (the canonical's numeric issue id,
read with one GET before the write), and the close's digest shows `duplicate_of: <url>`. It needs
no other key; a canonical with no issue in the same repository closes as a plain duplicate.
GitHub's issue dependencies and sub-issues have no key: bh does not write them (no bead edge means
the same thing).

`write.issue_reopen.enabled` is new in 0.35.5 (bh-ih484), with the `issue.reopen` tracker operation,
the outbox's `issue.reopen` operation kind and the `bh work outbox reopen` verb, and follows the
same rotation order: an older host rejects the key and fails closed on an `intake.outbox` document
holding a reopen, so **every host that reads the hive's outbox runs that release before the key is
set**. A reopen is **only ever the operator's explicit act**: `bh work outbox reopen <report>
[--text T | --reply-file F] [--dry-run] [--json]` drafts, for ONE report whose bound issue reads
closed (closed by anyone), a reply carrying the reopen; `bh work triage apply` and `bh work wake`
never draft one. With the key off it refuses (`reopen_disabled`); it also refuses an issue that is
not closed (`reopen_not_needed`) and a second reopen while one is pending for the issue
(`reopen_pending`: send it, or discard it, first). `--dry-run` makes every check and prints the
planned reopen and reply, writing nothing. The reopen is sent **before** its reply: the reply's
comment is refused (`reopen_not_ready`, before any request) until its reopen is sent or retired,
and the reopen itself is refused while another record of the same issue still holds an unsent close
(send or discard that close first, or it would close the issue again). Per report the send order,
and the `send-approved` batch order, is reopen, comment, labels, close; **only `send-approved`
guarantees that order across separate records** (a question drafted on its own for the still-closed
issue is a separate record and is not held back by a pending reopen, so send the reopen first or
use the batch). Discarding the reopen retires its reply with it, and so does closing the report
afterwards (`reject`, `reroute`): a pending reopen of a closed report is superseded. Nothing is
approved or sent by the verb: approve it with `bh work outbox approve <id> --op reopen:<digest>`
(and `--op comment:<digest>`), send it with `bh work outbox send-approved` (or `bh work outbox send
<id> --kind reopen`); the probe reports `issue.reopen` as `no`
below the triage role. With the key unset nothing is read, drafted, approved or sent.

`write.issue_type.enabled` and `write.issue_fields.enabled` are new in 0.35.3 (bh-poqy0), with the
`issue.type` and `issue.fields` tracker operations and outbox operation kinds, and follow the same
rotation order: **every host that reads the hive's outbox runs 0.35.3 before either key is set**
(an older host rejects the keys and fails closed on an `intake.outbox` document holding either
operation). With a key on, `bh work labels sync` (and the `labels.on_transition` refresh) also
projects the bead's type onto the issue type and its priority onto the `Priority` field through
`intake.external.labels.issue_type` / `priority_field` below, from the tracked work and falling
back to the report. A difference is reported like label drift and drafted on the issue's same
`labels` record, so `labels review` / `labels approve --batch` approve it with the labels, each
operation with its own digest and grant; send it with `bh work outbox send <id> --kind type` or
`--kind fields`. The labels are unchanged: the `bh:type/*` and `bh:priority/*` labels are still
projected. The probe reports both as `no` below the write role, and `issue.fields` as `no` for a
classic token without `read:org`.

`read.labels.enabled` and `write.label_definitions.enabled` are new (bh-la587) and were added with
the `labels.read` and `labels.define` tracker operations. `BeadhiveConfig` forbids unknown keys, so
**an older host rejects both keys: upgrade every host before setting either one** (the `bh-tfko9`
rotation pattern); the same holds for the `intake.external.labels` section below. Both default
off, and `bh plugin tracker-github status` lists the two operations as disabled rows until set.
When `intake.external.labels.enabled` is on and either label write flag is on, the projection
`prefix` must be covered by `write.labels.owned_prefixes`, or the config is refused at load
naming both keys.

`plugins.beadlog-xtdb` configures the opt-in XTDB BeadLog store
([beadlog-format-adr.md](design/beadlog-format-adr.md) amendment A6): with it enabled,
`bh backfill apply|export --store xtdb` reach the operator's node through the `beadlog.store`
capability, and `bh plugin beadlog-xtdb status|doctor` report on it. It is **host-owned** and off
by default. bh never starts, stops or upgrades the node. No key holds the password: it is the
node's `XTDB_PASSWORD`, resolved from the host's fnox secret broker through `credential`, and a
`dsn` that embeds one is refused. The plugin's import packages ship inside the `beadhive` wheel;
the optional `beadhive[xtdb]` extra adds its one third-party dependency, `psycopg` (LGPL-3.0;
legacy uv fallback, since the native routes install no extras:
`uv tool install --force 'beadhive[xtdb]'`, or `uv sync --extra xtdb` in a checkout). Installing the
extra enables nothing, `import beadhive` never imports psycopg, and enabling the plugin without
the extra refuses naming `beadhive[xtdb]`.

| Key (under `plugins.beadlog-xtdb`) | Default | Meaning |
|---|---|---|
| `enabled` | `false` | the plugin's own gate (strict boolean) |
| `dsn` | `host=127.0.0.1 port=5432 user=xtdb dbname=xtdb` | libpq string or `postgresql://` URI of the loopback pgwire port; never a password |
| `credential.config_path` / `credential.profile` / `credential.key` | unset | fnox lookup of the node's `XTDB_PASSWORD`; unset means no password (doctor reports it) |
| `image` | the validated XTDB 2.2.0 digest | digest-pinned image the operator runs (`<repo>@sha256:<64 hex>`; a tag is refused; doctor warns on another digest) |
| `data_dir` | unset | absolute host path mounted at `/var/lib/xtdb`, for doctor's check (`tmpfs`/`ramfs` refused) |
| `health_url` | `http://127.0.0.1:8080/healthz/alive` | loopback healthz URL, probed with `GET` (the stock image `HEALTHCHECK` sends `HEAD`, answered `405`) |

### `intake.external` {#intake-external}

`intake.external` configures external issue intake
([external-intake-module-adr.md](design/external-intake-module-adr.md) section 15). It is
**host-owned** (a fleet push cannot switch it on), absent by default, and every switch is off.
No key binds a tracker (the store binding does that), holds a credential, a grant or an approval,
and no key can enable or pre-approve a tracker write.

What the keys below produce for a report, from import to the close of its issue, is in
[Report lifecycle and end states](INTAKE-LIFECYCLE.md).

| Key (under `intake.external`) | Default | Meaning |
|---|---|---|
| `enabled` | `false` | enable `bh work import <issue-url>` and `bh work discover`; off means the intake port is the null one and they refuse with `intake_disabled`. They also need `plugins.tracker-github.enabled` (and the hive's `stores.public.adapter` binding and `plugins.tracker-github.read.issues.enabled`): without the plugin on no tracker adapter is built and they refuse naming it. The token comes from `plugins.tracker-github.credential.sources`, read per operation and never stored (unless `credential.per_invocation_cache` opts into keeping it in memory for one command) |
| `default_type` | `bug` | issue type of an imported report: `bug`, `feature` or `chore` |
| `discovery.enabled` | `false` | run the opt-in host-daemon discovery timer (needs `enabled` too) |
| `discovery.interval_seconds` | unset | seconds between timer runs; **required** when `discovery.enabled` is true (there is no default cadence) |
| `discovery.full_reconcile_every` | `24` | every Nth timer run is a full pass (all issues including closed, then the id reconcile); the rest resume from the checkpoint |
| `completion_policy` | `close-on-merge` | which milestone completes a linked report: `close-on-merge`, or `close-on-release` (the report stays open and held, `delivery:merged`, until a release is verified) |
| `milestones.draft_on_merge` | `false` | draft a `merged` progress notice when linked work merges; the completion milestone always drafts its record (with an `issue.close`) regardless |
| `milestones.draft_on_release` | `false` | draft a `released` progress notice when `bh work delivery release <tag>` verifies a release; the completion milestone always drafts its record (with an `issue.close`) regardless |
| `milestones.append_release_to_closed` | `false` | also draft the `released` notice (comment only) for a report that is already closed |
| `milestones.catch_up_on_link` | `false` | when `bh work link` (or `accept --work`) links a report to work that already merged (never a `duplicate-of`, whose delivery is its canonical report's), give it the milestones it missed from the merge (and verified release) another tracking report recorded: `delivery:merged` / `released`, a record where drafting is on, then the completion policy. Off, such a report stays `delivery:pending` |
| `milestones.draft_on_start` | `false` | draft a `started` record for every report that tracks work (still `delivery:pending`) when that work is claimed for the first time (`bh work claim`, `claim --group`, `start`, `next`). Keyed on the work: a re-claim, a resume after a bounce or a claim after an abandon drafts nothing. A failure only warns; the claim never fails, and off the claim reads nothing extra |
| `milestones.draft_on_blocked` | `false` | allow `bh work delivery blocked <work> --reason <public text>` to draft a `blocked` record (fixed wording plus the reason) for every report that tracks the work and is still `delivery:pending`. Off refuses naming this key |
| `milestones.draft_on_deprioritised` | `false` | the same for `bh work delivery deprioritised <work> --reason <public text>` and a `deprioritised` record |
| `outbox.enabled` | `false` | allow outbox records to be drafted and approved; milestones draft nothing without it |
| `outbox.labels_enabled` | `false` | allow `labels.change` operations to be approved and sent (`bh work outbox approve --op labels:...` and `send --kind labels`); needs `outbox.enabled` too, and is separate from the comment sender and from the `tracker-github` labels capability (`write.labels`), which must also be on. Off refuses with `labels_disabled` before any tracker request. Only `approve` and `send` are gated by this flag: `render`, `discard` and `retry --kind labels` are local state moves that make no tracker request, so they are deliberately not blocked. A retried label operation still cannot reach GitHub without a new `approve` and `send`, and both of those are gated |
| `outbox.mode` | `supervised` | the only accepted value: every send needs an operator's per-record approval |
| `outbox.batch_recheck_seconds` | `0` | how long a one-process batch (`bh work outbox send-approved`, `bh work labels approve --batch`) reuses its primary-host check and epoch read before taking them again (bh-pc9rf). `0` (the default) re-checks on every hold of the lock, as a single `send` does; a positive value is an opt-in. Since bh-25fvb a batch takes ONE hold of the per-binding lock per report (not one per operation) and sends or approves that report's operations under it; every operation still spends its own single-use grant and writes its own write-ahead and receipt, and only the host check is shared. The check itself costs about 1.9 s per hold on the factory (13 s before), and `bh work labels sync` drafts inside the same batch scope. The factory sets `300` once every host runs 0.35.3 (an older host rejects the key) |
| `outbox.send_writes_per_minute` | `80` | the most outbox write requests (`bh work outbox send` and `send-approved`) started in any minute, counted across every command and hive on this host in the host-level write ledger (bh-eqtxv). The unit is one GitHub write request: a `labels.change` is one `POST` plus one `DELETE` per removed label, and a rate-limit resend counts again. `1` to `80`; `80` is GitHub's documented limit of 80 content-generating requests a minute and the hard upper bound (a larger value is refused at validation, never clamped). There is no unpaced mode. See [Outbox write pacing](#outbox-write-pacing-bh-eqtxv) |
| `outbox.send_writes_per_hour` | `500` | the most outbox write requests started in any rolling hour on this host, on the same terms. A batch whose next operation does not fit stops with `stopped: hourly_budget` (the rest stay approved; re-run once the hour frees), and a single `send` is refused `hourly_budget`. `1` to `500`; `500` is GitHub's documented hourly limit and the hard upper bound |
| `comments.enabled` | `false` | ingest bound reports' issue comments: `bh work thread ingest` (needs `plugins.tracker-github.enabled` and `plugins.tracker-github.read.comments.enabled`), `thread show` and `thread considered`. Reads only; off refuses naming this key |
| `comments.deletion_confirmations` | `2` | complete comment-id snapshots that must agree a comment is gone before it is tombstoned |
| `comments.purge_deleted_bodies` | `true` | drop a tombstoned comment's latest body (its digest is kept; not erasure) |
| `comments.max_body_chars` | unset | optional cap on a stored comment body (the digest is of the full body) |
| `needs_info.enabled` | `false` | allow `bh work needs-info <report> --ask <text>` (draft the question as a supervised reply and move a bound report to `intake:needs-info`; also needs `outbox.enabled` and `comments.enabled`) and `bh work wake <report>` (back to `intake:untriaged` once its ingested thread holds a reply from the reporter). Nothing is sent: the question posts only after an operator approves it. Off refuses naming this key |
| `needs_info.sweep` | `false` | allow `bh work wake --all` over every waiting report; needs `needs_info.enabled` too |
| `labels.enabled` | `false` | enable the registry-derived GitHub label projection (new, bh-la587): `bh work labels sync` and `bh work labels define` (bh-v3fe7). The section only shapes the label catalog: it reads and writes nothing itself, and every label write still needs `plugins.tracker-github.write.labels.enabled` / `write.label_definitions.enabled` and an operator-approved single-use grant. `sync` and `define` read through `plugins.tracker-github.read.labels.enabled` (and `read.issues`); a sync that drafts also needs `outbox.enabled` and `outbox.labels_enabled`. Off refuses naming this key |
| `labels.prefix` | `bh:` | the namespace prefix of every projected label; non-empty and trimmed. When `labels.enabled` and a tracker label write flag are on it must be covered by an entry of `plugins.tracker-github.write.labels.owned_prefixes`, else the config is refused naming `intake.external.labels.prefix` |
| `labels.project` | `[intake, delivery, progress, type, priority, component]` | the registry dimensions projected as labels (unique; any other name is refused naming `intake.external.labels.project`) |
| `labels.aliases` | `{}` | dimension to display group, replacing the dimension name in a projected label; a key that is not a projected-dimension name is refused |
| `labels.colors` | `{}` | dimension to label color: exactly six hex digits, no `#`; a bad color or an unknown dimension is refused naming `intake.external.labels.colors` |
| `labels.overrides` | `{}` | `dimension/value` to `{name, description, color}` (each optional; `color` is six hex digits) overriding one label; a key without a known dimension is refused naming `intake.external.labels.overrides` |
| `labels.issue_type.map` | `{bug: Bug, feature: Feature, task: Task, chore: Task}` | bead type (case-insensitive) to the issue type name the organization defines, set beside the labels while `plugins.tracker-github.write.issue_type.enabled` is on. Setting it replaces the whole map; a bead type it does not name is skipped with a note, never guessed (drop `chore` to leave chores untyped). Keys and values are non-empty and trimmed. New in 0.35.3 (bh-poqy0) |
| `labels.priority_field.name` | `Priority` | the single-select issue field the bead priority is written to (while `write.issue_fields.enabled` is on) |
| `labels.priority_field.map` | `{P0: Urgent, P1: High, P2: Medium, P3: Low, P4: Low}` | bead priority (`P0` to `P4`, any case) to the field's option name; setting it replaces the whole map, an unmapped priority is skipped with a note, and a key that is not a priority is refused naming `intake.external.labels.priority_field.map`. New in 0.35.3 (bh-poqy0) |
| `labels.on_transition` | `false` | reflect a state change onto the labels when it happens (only acts with `labels.enabled`): every disposition (`accept`, `reject`, `reroute`, `promote`), `needs-info`, `wake`, `link` / `unlink` and the milestone triggers also draft or refresh the report's ONE `labels` outbox record from stored state, with no tracker request. It only drafts (it needs `outbox.enabled` and `outbox.labels_enabled` to draft anything) and never fails the transition |

`bh work import` additionally needs the hive's public store to bind a tracker adapter and the
plugin's `read.issues.enabled` ([tracker-adapter-plugin-adr.md](design/tracker-adapter-plugin-adr.md));
it lands the issue in `intake:untriaged` with `origin:github`, held, and never writes to the
tracker. As with `adapter`, nothing in a shared config should set these keys until the schema has
rotated to every host (`bh-tfko9`).

`bh work discover [--full]` and the daemon timer run the same pull-only discovery through the
import upsert: an incremental pass resumes from its checkpoint (a file in the hive's private
`.bh/intake/checkpoints`, the tracker's own mark, never the local clock) and a re-run changes
nothing; `--full` re-pulls every issue including closed ones and marks reports whose issue is gone
`source_missing` in their snapshot (it never deletes or closes a report). The timer needs both
`enabled` and `discovery.enabled`, a chosen `interval_seconds` and a wired tracker adapter (the
daemon refuses to start otherwise); it never writes a tracker or the public store.

### Where a batch spends its time: the `timings` block (bh-17g6b)

`bh work labels sync`, `bh work labels approve --batch`, `bh work outbox send-approved` and
`bh work outbox send` add a `timings` object to their `--json` output (and only there: the human
output, the stored outbox record and its receipt are unchanged, so no wire shape changes). It is
measured, not modeled, from one monotonic clock; a run on the factory records its own profile.

```json
"timings": {
  "schema": 1,
  "clock": "monotonic",
  "startup": {"source": "interpreter", "ms": 3010.2, "interpreter_to_entry_ms": 40.1,
              "entry_to_first_work_ms": 2970.1},
  "total_ms": 91234.5,
  "unaccounted_ms": 812.3,
  "phases": {"config_load": {"count": 1, "ms": 1403.9}, "...": {"count": 0, "ms": 0.0}},
  "holds": [{"binding": "github:acme/widget", "ms": 2410.0, "phases": {"host_check": {"count": 1, "ms": 1850.0}}}],
  "holds_omitted": 0
}
```

- `startup`: process start to the verb's first work. `interpreter_to_entry_ms` is the
  interpreter's age when `bh` entered its CLI (Linux, from the kernel's start time; `null`
  elsewhere), `entry_to_first_work_ms` the import cost of the command tree up to the verb, and
  `ms` their sum. `source` is `interpreter` when both are known and `entry` when only the second
  is; when neither is known (an injected clock) `source` is `entry` and the three `ms` fields are
  `null`.
- `total_ms`: the verb's first work to its output. `unaccounted_ms` is `total_ms` less every
  phase below, the time nothing claims.
- `phases`: always all of these keys, `count` occurrences and their `ms` total (a phase's time is
  its own: a phase started inside another is taken out of the outer one, so the phases add up):

  | phase | what it measures |
  |---|---|
  | `config_load` | the effective configuration load (the SQL read) |
  | `wiring` | the plugin binding: the tracker adapter, identity and marker codec, before any request |
  | `host_check` | the primary-host check and epoch read of an intake-lock hold, when it was evaluated |
  | `host_check_reused` | holds of a batch that reused an earlier check (`outbox.batch_recheck_seconds`); count only |
  | `intake_lock` | taking the per-binding `flock` |
  | `store_open` | choosing and opening the store route (the Beads service session) |
  | `store_read`, `store_write` | one round trip each to the report store (a `bd` call or a service request); session-cached reads make none |
  | `github_token` | resolving the credential (`gh auth token`), once per GitHub operation |
  | `github_client` | building (or, with the per-command client, fetching) the HTTP client: once per GitHub operation, or once per command when the adapter is command-scoped (bh-vy7dx) |
  | `github_request` | each HTTP request (a retry counts again); the org's issue-field definitions are read once per command (bh-n0h15), so an `issue.fields` write is one request after the first |
  | `pacer_wait` | the outbox write pacer waiting for its spacing or for a full minute to free (`outbox.send_writes_per_minute`, bh-eqtxv); `outbox send` and `send-approved` only |

- `holds`: one entry per hold of the intake lock, that is per report, not per outbox operation (a
  batch takes one per report and sends or approves that report's operations under it; a single
  send is one). A hold that was refused (not the primary host, or busy) is listed too, with what it
  spent before refusing. Each has the hold's own `ms` and
  the non-empty phases inside it, so a batch shows what each report cost. At most 500 are listed;
  `holds_omitted` counts the rest.

The collector is installed for the command and removed with it, and the seams that feed it (the
intake lock, the report store's routes and the tracker adapter's transport) do nothing when it
is absent, so a command that is not measuring, and every daemon iteration, pays a context
lookup at each seam (about four per hold).
The `-m perf` model (`tests/test_intake_outbox_batch_perf.py`) reads its latencies from the
recorded profile `tests/fixtures/intake_batch_profile.json`: put a real batch's numbers there.

### Outbox write pacing (bh-eqtxv)

`bh work outbox send` and `send-approved` pace every GitHub **write request** they make, not every
operation, through one host-level **write ledger** shared by every command and hive on the host:
at most `outbox.send_writes_per_minute` (default 80) starts in any minute and
`outbox.send_writes_per_hour` (default 500) in any rolling hour. Pacing is on by default and has
no off switch; the keys can only lower it. Sends stay serial, one report at a time.

- **The ledger:** `$XDG_STATE_HOME/beadhive/github-writes/<api host>.ledger` (falling back to
  `~/.local/state/...`; `<api host>` is `api.github.com`, or the GHES host of
  `plugins.tracker-github.base_url`), one wall-clock entry per request, and its permanent lock file
  `<api host>.ledger.lock`. Both are created on first use. Deleting the ledger forgets the last
  hour; both are safe to delete while no send runs. A ledger that cannot be read is reported once
  on stderr and counted as a full minute (one minute's wait), never as empty.
- **Before each operation's write-ahead** the batch checks its stop, then the operation's expected
  requests must fit in the hour (1, or `1 + removals` for a labels change with additions), and it
  waits for the spacing (about 0.75 s at 80 a minute) and for room in the minute. **Every request
  is recorded in the ledger as it starts**, so the limits hold for the requests GitHub receives,
  however long the write-ahead takes. A request is never refused mid-operation: over the hour it
  is recorded and the batch stops after it. A ledger that cannot be written stops the batch with
  `error`.
- **The bounds, exactly** (derived from the code and each pinned by a test):

  - **Minute: at most 80 request starts in any 60 s on the host, strictly**, across every command
    and hive: each request start is one locked ledger step that waits while the last 60 s hold 80.
    Two exceptions: a **forward step of the wall clock** makes the ledger's entries look older, so
    in the minute after the step **at most 80 extra (100% over) may start, once per step** (a step
    back only delays); and a ledger that **stops being writable mid-operation** lets that one
    operation's remaining requests go unrecorded (at most its own requests, below), then the batch
    stops with `error`.
  - **Hour: at most 500 request starts in any rolling hour**, except that a request inside an
    operation is never refused. **One command alone** goes over by at most its in-flight
    operation's **unexpected** requests (its expected ones are checked before the write-ahead):
    3 rate-limit resends per request plus, for `issue.fields`, one retry on stale field ids with
    its own 3 resends, so **at most 7 extra (1.4% over) for `issue.fields`, 3 × (1 + removals) for
    `labels.change`, 3 (0.6%) for every other kind**. **k commands racing** on the shared ledger
    can each also start their own in-flight operation's requests past the same last free slot, so
    **at most the sum of their in-flight operations' requests plus those extras** (two other
    one-request operations: 2 extra, 0.4%). Every request over the hour is recorded and stops its
    command with `hourly_budget`.
- **Stops** (`stopped` in the batch JSON is a reason code, its text in `stopped_detail`):
  `not_primary`; `rate_limited` (the first rate-limit answer GitHub gives, including
  `retry-after: 0`; the request in flight finishes its own retries); `hourly_budget`;
  `interrupted` (the first `SIGINT`: the operation in flight finishes and writes its outcome,
  a second `SIGINT` aborts as before); `error` (an unexpected failure in one operation; the
  command exits non-zero). Every operation not started is listed in `failed` with the stop
  reason and stays `approved` with its grant, so re-running `send-approved` continues.
- **Output:** the batch JSON gains `"pacing": {"writes_per_minute", "writes_per_hour",
  "requests", "waited_seconds", "budget_frees_at"}` (the last is the epoch second the hour frees
  enough after an `hourly_budget` stop, else `null`), and the `timings` block a `pacer_wait`
  phase.
- **What it does not cover:** other hosts (the ledger is host-local), bh's own non-outbox GitHub
  writes (label definitions), `gh` and the web interface on the same account. The stop on the
  first rate limit is the backstop for those.

The milestone and outbox keys only ever **draft**: a merge or a verified release leaves a `drafted`
record for an operator to render, approve and send; no key sends, approves or mints a grant, and a
tracker write still needs the adapter's own write flag. With every default, merge and release
behave exactly as before. `outbox.labels_enabled` is a new key: `BeadhiveConfig` forbids unknown
keys, so nothing in a shared config should set it until the schema has rotated to every host
(`bh-tfko9`).

The `bh work outbox` verbs that reach the tracker (`draft`, `approve`, `send`, `reconcile`,
`discard`, `retry`, and `show <id>`'s dry run) build it from the same binding as import: with
`enabled`, `outbox.enabled` and `plugins.tracker-github.enabled` all on, the tracker is the hive's
bound adapter, the own-message identity is the bound `owner/repo` plus this hive's install id (a
random id minted once into the private `.bh/intake/install-id`; never configuration), the marker
line is the adapter's own codec, and the owned label prefixes are
`plugins.tracker-github.write.labels.owned_prefixes` (only while `write.labels.enabled`). Any
switch off refuses naming it. Without a tracker, `bh work outbox show <id>` prints the stored
draft, its event and its operations' states instead of the dry run (no digest, so nothing can be
approved from it). Nothing here posts: a send still needs the adapter's write flag and an
operator's per-operation approval minting a single-use grant.

The `comments.*` keys are new (bh-o9rep): as above, nothing in a shared config should set them
until the schema has rotated to every host (`bh-tfko9`).

The `needs_info.*` and `milestones.catch_up_on_link` keys are new (bh-61xkc), and so is the
`intake:needs-info` value they write: an older host rejects both the keys (`extra=forbid`) and the
label (`bh label validate`), so nothing in a shared config should set them, and no hive should use
the value, until the release has rotated to every host (`bh-hmtjn`, the `bh-tfko9` pattern). A
report on `intake:needs-info` keeps its `intake-hold:` gate (never ready, never claimable), leaves
the untriaged queue, and every triage disposition fields it as it fields an untriaged report.

The `milestones.draft_on_start`, `.draft_on_blocked` and `.draft_on_deprioritised` keys are new
(bh-dev42), and so are the outbox events `started`, `blocked` and `deprioritised` and the
`notified` values of the same names: an older host rejects the keys (`extra=forbid`), cannot decode
a report's `intake.outbox` holding such a record, and rejects the labels (`bh label validate`), so
nothing in a shared config should set them until the release has rotated to every host
(`bh-hmtjn`, the `bh-tfko9` pattern). The three only draft, in the `milestone` group (a newer one
supersedes an unsent older one), only while a report's delivery is `pending`, never move a
dimension and never complete a report. The `blocked` / `deprioritised` reason is the one free text
a milestone carries: the leak check holds a record whose reason names a bead id, branch or path.

The `labels.*` keys are new (bh-la587): an older host rejects the whole `intake.external.labels`
section (`extra=forbid`), so nothing in a shared config should set them until the release has
rotated to every host (the `bh-tfko9` pattern). They are host-owned and plain data: no key holds a
credential, a grant or an approval. The issue label changes they draft are the new `labels`
outbox record type, which an older host cannot decode: run `bh work labels sync` only once every
outbox-reading host runs 0.35.0 ([UPGRADING.md](UPGRADING.md)).

The `bh work labels` verbs (bh-v3fe7, wire 2.22.0) read these keys: `sync [<report>|--all]
[--include-closed] [--dry-run] [--prune-unmapped]` drafts at most one `labels` record per issue
(one issue listing and one `labels.read` per run; never sent), `define [--dry-run] [--prune]
[--approve <digest>]` renders the repository's definitions plan with a digest and, from an
operator seat, applies it with one single-use grant per tracker write (noted in the private
`.bh/intake/audit.log`), `review` renders the batch of drafted label changes with its digest, and
`approve --batch <digest>` (operator seats) mints one grant per issue; a send is still
`bh work outbox send <id> --kind labels`. `bh label docs` adds a "Projected GitHub labels" table
while `labels.enabled` is on.

The `bh work triage` verbs (bh-v3fe7, wire 2.22.0) add no key. `review --pending` needs
`comments.enabled` and the tracker's `read.comments.enabled` (a packet without its full thread is
refused); `propose`, `check` and `apply --reviewed` need only `enabled`. `apply` drafts a reply or a
question through the outbox (`outbox.enabled`) and asks through `needs-info` (`comments.enabled`),
so with either off the report that needs it fails and nothing is written for it; it refreshes the
touched reports' labels while `labels.enabled` is on. The pre-apply checks read the hive checkout's
git (ancestry, tags, changed paths; read-only) against `work.integration_branch`, and the fixing
commits from each closed work bead's `git.commits` linkage. Since 0.35.3 (bh-iamru) they also
resolve every `#N` a `reporter_text` names against the bound repository, with ONE issue listing per
run and only when a `#N` appears: this needs the tracker plugin with `read.issues.enabled`, and
without it such a text fails as `mention_unverified` (no new key).

Since 0.35.2 a proposal goes stale only when a comment changed after its `thread_seq` (recording a
triage read with `thread considered` no longer counts), `apply` records the analysis's read through
`thread_seq` before it asks a needs-info question, an owner target that is itself a report fails the
checks (`owner_not_work`), and a reject's close reason is cut to the 255 characters Beads stores
(the whole text stays in the reply and the `intake` state change). A report a failed close left
open on `intake:rejected` is finished by the next `apply` or `bh work reject`, which only close it.

### `backfill.judge` {#backfill-judge}

`backfill.judge` configures the opt-in judge that backfill reconcile asks about its fuzzy
residual ([backfill-platform-adr.md](design/backfill-platform-adr.md) section 4). The section is
**host-owned** (a fleet push cannot switch it on: the judge runs a host command that may spend
API credit) and absent by default, and every default is off: with `enabled: false` the
deterministic lexical engine answers alone and no subprocess is ever spawned. When enabled,
`command` receives one `bh-judge/1` JSON request on stdin and must print one `bh-judge/1`
response (schema:
[`bh-judge-v1.schema.json`](schemas/bh-judge-v1.schema.json)). A timeout, a non-zero exit, or
malformed or wrong-version output falls back to the deterministic engine, and the plan records
the fallback. Verdicts are recorded in the plan and never asked again at apply time.

| Key (under `backfill.judge`) | Default | Meaning |
|---|---|---|
| `enabled` | `false` | ask `command` when the deterministic engine abstains |
| `command` | `bh-judge-haiku` | the judge command line; the bundled reference needs `beadlog-sources[haiku]` and reads `ANTHROPIC_API_KEY` from its environment only (never config, never logged) |
| `timeout_seconds` | `30` | seconds one call may run before it falls back |
| `model` | `claude-haiku-5-5` | the model named in every request |
| `auto_accept` | `{}` | judgment family (for reconcile, `reconcile.match`) → confidence `0..1` at or above which a judged verdict needs no review; empty means every judged verdict is reviewed |
| `max_calls_per_run` | `100` | judge calls one run may make; past it the judge abstains |
| `cost_per_call_usd` | `null` | operator-estimated USD per call; reported by `bh backfill judge setup`, `bh backfill verdicts`, the B5 cost preview of `bh backfill history` and `bh backfill view cost`; null reports nothing |
| `resume` | `true` | `bh backfill history` feeds the run directory's previous collation to the next run as the B5 prior, so judged queries are answered from it and a run stopped by `max_calls_per_run` continues |
| `credential` | empty | host-local fnox lookup (`config_path`, `profile`, `key`) for `ANTHROPIC_API_KEY`; a reference only, never the value. Empty: the key must already be in the environment |

`bh backfill judge setup [--dry-run] [--install] [--enable] [--fnox-config P --fnox-profile N
--fnox-key K]` enables the judge in one step: it verifies `beadlog-sources[haiku]` (a missing
extra fails the step and prints the install command; only `--install` runs it),
resolves `ANTHROPIC_API_KEY` through the host's fnox broker (the same seam as HQ's SQL transport)
or the environment, and makes one `bh-judge/1` probe call that reports model and latency; an
offline or rejected probe is a failure, not a fallback. The config changes only with `--enable`
and only after every step passed (it then writes `backfill.judge.enabled` and, when given, the
fnox reference). The key is never printed, logged or stored; `--dry-run` lists the steps and
changes nothing. When `credential` is set, backfill runs pass the resolved key to the judge
command's environment only.

The `beadlog` CLI (no BeadHive needed; see [BeadLog CLI](BACKFILL.md#beadlog-cli); installed by
`beadlog-sources` and by the `bh` wheel) takes the same keys
as `--judge-<key>` flags (`--judge-auto-accept family=threshold,...`) and `BEADLOG_JUDGE_<KEY>`
env vars; flags win over env, env over defaults. Pointing `command` at another `bh-judge/1`
speaker, such as Jev, needs no code change. `backfill` is a new section: `BeadhiveConfig` forbids
unknown keys, so nothing in a shared config should set it until the schema has rotated to every
host (`bh-tfko9`).

### `backfill.history`, `backfill.sources`, `backfill.collate` {#backfill-history}

These configure `bh backfill history` ([BACKFILL.md](BACKFILL.md#bh-backfill-history-collate-and-view-the-history-pipeline)).
They are **host-owned** (part of `backfill`) and inert by default: the command is the opt-in,
nothing runs it for you, and its default stop (`--until plan`) never writes to the store.

| Key | Default | Meaning |
|---|---|---|
| `backfill.history.run_dir` | `""` | persistent run directory (`evidence.jsonl`, `collation.json`, `plan.bdlg`); empty: `<bh home>/state/backfill-history/<hive>`; `--run-dir` wins |
| `backfill.history.sources` | `[git, docs, planning]` | readers used without `--sources`; `github` is allowed here only with the next section's switch |
| `backfill.history.ledgers` | `[]` | ledger names (registered prefixes) whose id sets resolve foreign bead tokens; empty reads every registered ledger (one `bd export` each, announced on stderr); the hive's own ledger is always read |
| `backfill.sources.git.options` / `.planning.options` | `{}` | reader options passed verbatim (strings); an `options` key wins over a typed key |
| `backfill.sources.git.options` `exclude_revs` / `tag_scope` / `tag_include` / `tag_exclude` / `since_date` | unset (`tag_scope` = `all`) | the git reader's fork boundary: `exclude_revs` is a csv of refs resolved on every run and excluded (`^<sha>`; an unresolvable ref fails naming it; the shas are in the parse key and `run.json`); `tag_scope = range` reads only tags on the commits read; `tag_include` / `tag_exclude` are csv globs, exclude wins; `since_date` is always a date (exclusive with `since`). Per hive: `backfill.hives.<prefix>.sources.git.options`; see [BACKFILL.md](BACKFILL.md) |
| `backfill.sources.docs.options` / `.planning.options` `exclude` | unset (nothing excluded) | csv of globs over repo-relative paths dropped from the docs / planning readers, applied last (trailing `/` = subtree; no `/` = file name at any depth; leading `!` is an error); see [BACKFILL.md](BACKFILL.md) |
| `backfill.sources.docs.formats` | `[markdown]` | doc formats read; **`html` is opt-in** |
| `backfill.sources.docs.layouts` | `[]` | docs layout presets; empty: the reader's presets |
| `backfill.sources.github.enabled` | `false` | allow the `github` reader (an offline read of a snapshot; needs `plugins.tracker-github.enabled`) |
| `backfill.sources.github.snapshot` | `github-snapshot.json` | the snapshot file, relative to the checkout |
| `backfill.collate.create` | `off` | `off` links only (a unit matching no bead projects nothing); `propose` makes beads from such units (closed history records; a draft or proposed doc is created open, see `doc_default`; a unit with no evidence moment is skipped) |
| `backfill.decisions.on_delete` | `ignore` | `ignore`: a deleted backfilled bead's unit is proposed again; `report`: a re-run lists the beads its last apply created that are gone; `skip`: also records a skip decision for each (on an `--until apply` run); see [BACKFILL.md](BACKFILL.md#operator-decisions) |
| `backfill.decisions.select_max` | `200` | the most units `bh backfill decide --select` decides in one run; more refuses unless `--max` raises it or `--yes` is given. Overridable per hive: `backfill.hives.<prefix>.decisions.select_max`; see [BACKFILL.md](BACKFILL.md#operator-decisions) |
| `backfill.collate.create_priority` | `2` | Priority (`0` highest to `4`) stamped on every bead a create-mode apply makes, area epics and doc units included; `2` matches `bd create` (without it `bd import` would store P0). Overridable per hive: `backfill.hives.<prefix>.collate.create_priority`. Beads made by earlier runs keep their stored priority |
| `backfill.collate.rules` | `[plan-item, local-bead, review, merge, commit]` | B3 claim rules, in order |
| `backfill.collate.include_types` | `[feat]` | conventional-commit types the `commit` rule makes units of (`*` any) |
| `backfill.collate.merge_titles` | `derived` | Title of a `merge`-rule unit: `derived` (since 0.38) is the merge body's first line, else its oldest commit's subject, else a readable branch name; `subject` is the merge subject (0.37). `derived` makes the git reader record `body_head` on merges. Overridable per hive: `backfill.hives.<prefix>.collate.merge_titles` |
| `backfill.collate.noise` | `[branch-sync]` | Merge subject shapes flagged as noise (since 0.38): `Merge branch 'x' [into y]` and `Merge remote-tracking branch 'x'` with no pull request. Identify skips such a unit (still listed in `bh backfill view unit`) and its commits go to the `commit` rule; `[]` flags none (0.37). Overridable per hive |
| `backfill.collate.merge_types` | unset | Opt-in. A list of merge types (conventional types, `untyped`, `*`) limits the `merge` rule to those merges and records each unit's `type`; a merge left out releases its commits to the `commit` rule; `*` records without filtering. `include_types` stays commit-only. Overridable per hive |
| `backfill.collate.epics` / `areas` / `path_depth` / `min_epic_units` | `true` / `{}` / `1` / `2` | area epics and area overrides (a hive's own: [`backfill.hives.<prefix>`](#backfill-hives)) |
| `backfill.collate.attach.tiers` / `lexical_percent` / `lexical_min_tokens` / `standalone` | all four tiers / `60` / `2` / `true` | B4, attaching docs to units |
| `backfill.collate.attach.max_per_unit` | unset | Opt-in (since 0.38). The most docs a unit takes from the guessing tiers (`shared-path`, `lexical`); `explicit` and `same-change` are exempt. Overflow goes to the next tier, then stands alone. Overridable per hive: `backfill.hives.<prefix>.collate.attach.max_per_unit` |
| `backfill.collate.attach.rename_guard` | `false` | Opt-in (since 0.38). A doc moved by its first-add commit is not attached through that commit. Turns on the git reader option `keep_renames`. Overridable per hive |
| `backfill.collate.attach.rank` | `evidence` | `proximity` (since 0.38) picks among `shared-path` candidates by time distance to the doc's add commit, then subject overlap, edit size (paths touched) and key, and records the runner-up. Overridable per hive |
| `backfill.collate.attach.tiers` (`own-add`) | not listed | Opt-in (since 0.38): add `own-add` after `same-change` to make a unit of a doc whose add commit no unit claimed, evidenced by that commit. Overridable per hive |
| `backfill.collate.identify.new_threshold` / `max_candidates` | `null` / `5` | B5: a fuzzy score below `new_threshold` percent is NEW (off when null); candidates offered per match |
| `backfill.collate.identify.merge_fallback` | `none` | Opt-in (since 0.38). `commits`: a `merge`-rule unit that ends residual, NOISE or SKIP is replaced by the commit-rule units of its commits (those `include_types` admits), identified in the same run. `none` leaves such a merge as is; the commits it hides are reported as `hidden_commits` either way. Overridable per hive: `backfill.hives.<prefix>.collate.identify.merge_fallback` |
| `backfill.collate.identify.merge_identity` | `unit` | Opt-in (since 0.38). `commits`: a merge none of whose commits has a baseline candidate is NEW, whatever its own title matched; a merge whose commits partly match keeps the usual flow and the run records which commits matched. Overridable per hive |
| `backfill.collate.status.rules` / `design_only` / `summary_suffix` / `date_tolerance_days` / `clock_tolerance_seconds` | the four non-clock rules / `[design only]` / `-summary.md` / `1` / `86400` | B6 conflict rules (the `clock-*` rules are opt-in) and tolerances |
| `backfill.collate.status.doc_default` | `from-doc` | Status of a unit backed only by docs: `from-doc` (open when a doc declares a `doc_open` status or a design-only phrase, else closed), `closed` (0.36: the add commit closes it) or `open`. Evidence always wins; only newly created beads follow it. See [BACKFILL.md](BACKFILL.md#doc-status) |
| `backfill.collate.status.doc_open` | `[draft, proposed]` | Declared doc statuses that keep a unit open under `from-doc` |
| `backfill.collate.status.close_on_evidence` | `true` | A re-run closes an open (or backfill-started) `origin:backfill` bead whose unit now has closing evidence, at the evidence's time; `false` keeps its phase. See [BACKFILL.md](BACKFILL.md#timeline) |
| `backfill.collate.status.in_progress_on_evidence` | `true` | A unit with an opened review gets an `in_progress` transition at the review's time, on creation and on a re-run; `false` writes none |

Every default equals the library's own, so an absent section changes nothing. `bh config` validates
the section (unknown keys, an unknown rule or tier and out-of-range numbers are refused). As with
the rest of `backfill`, `BeadhiveConfig` forbids unknown keys: set these only after the schema has
rotated to the host.

### `backfill.hives.<prefix>` {#backfill-hives}

A hive's own backfill settings. `backfill.hives.<prefix>.<section>...` in the **host** config
overlays the host `backfill` block for the hive whose registered `prefix` is `<prefix>`; the
prefix is never derived, so a hive without one cannot have an overlay (the error says to set the
registry prefix). The overlay has the shape of `backfill` **without `judge`**: a `judge` key is
refused, so the one credit-spending command stays host-wide. Merge rule, applied by one resolver at
every backfill read site (history run and plan rebuild, coverage, gap fill, continuous backfill):
mappings merge key by key (`collate.areas` keeps the host's entries unless the hive overrides that
key), lists and scalars replace. A hive with no overlay behaves exactly as without this section;
nothing is on by default.

```sh
bh config set backfill.hives.wd.collate.areas '{"ui": "frontend"}' --json
bh config set backfill.hives.wd.collate.create propose
bh config get backfill.collate.areas --hive wd        # the effective value ...
# stderr: layer: backfill.hives.wd                     # ... and the layer it came from (or: host)
```

The overlay is host-owned: `--scope fleet` writes to `backfill.hives.*` are refused, so a fleet
push cannot enable bead creation for a hive. `bh config get <key> --hive <hive>` reads a key as
that hive sees it (`--scope` cannot be combined with it). A `plugins.*` key shows the hive's
[third-party plugin settings](#third-party-plugin-settings) merged over the top-level ones (layer
`managed_repos[].plugins` when the hive sets it, else `config`). Other keys outside `backfill`
report the layer `config`.

### `backfill.timeline.gapfill` {#backfill-timeline-gapfill}

`backfill.timeline.gapfill` configures the opt-in gap fill of `bh backfill export --history`:
snapshot-level history from `dolt_history_issues` for the beads that have no `created` row in the
events table ([BACKFILL.md](BACKFILL.md#gap-fill) has the method, the caveats and the measured
cost table). It is **off by default**, **host-owned** (part of `backfill`: a fleet push cannot
switch it on) and read-only: every query is a bounded `SELECT`. With `enabled: false` nothing
extra runs and the archive and its `bdlg.history` annotation are exactly what they were.

| Key (under `backfill.timeline.gapfill`) | Default | Meaning |
|---|---|---|
| `enabled` | `false` | run the gap fill when exporting with `--history` |
| `on_created` | `false` | after a create-mode `bh backfill history` apply, gap-fill **only** the beads that run created (same bounds and resumable cursor; independent of `enabled`; see [BACKFILL.md](BACKFILL.md#when-to-enable-gap-fill)) |
| `batch_size` | `25` | beads per history scan (>= 1). Each scan walks every store commit (~9 s on `bh`) and costs ~1.3 s and ~3 MB of CSV per bead, so the whole `bh` gap takes about an hour at any size >= 25 |
| `timeout_seconds` | `180` | seconds one gap-fill query may run before the run stops; the cursor `<out>.gapfill.json` lets the next run resume |

`backfill.timeline` is a new subsection and `BeadhiveConfig` forbids unknown keys, so nothing in a
shared config should set it until the schema has rotated to every host (`bh-tfko9`).

### `backfill.coverage` {#backfill-coverage}

`backfill.coverage` configures the link-coverage metrics of `bh backfill coverage`
([BACKFILL.md](BACKFILL.md#coverage) has the three ratios and the cache). It is **off by
default** and **host-owned** (part of `backfill`). The command itself always works when run by
hand; `enabled` governs the unattended part: whether an applied backfill pass refreshes the cached
state. The refresh is read-only toward the hive (one bd export, one `git log`, one doc walk) and
writes only the cache file; a failure warns and never fails the apply.

| Key (under `backfill.coverage`) | Default | Meaning |
|---|---|---|
| `enabled` | `false` | rewrite the cached state after every applied backfill pass, and show the cached ratios in `bh doctor` and `bh hive ready` (advisory) |
| `code_types` | `[bug, chore, feature, task]` | bead types that count as code-bearing in the closed-beads-with-commits ratio; `event`, `gate` and `molecule` never count, whatever is listed |
| `doc_roots` | `[docs]` | directories whose `*.md` files (recursively) are the set of docs measured (at least one) |
| `example_limit` | `5` | top unlinked examples kept per ratio (0 keeps none) |
| `warn_below` | `0.60` | advisory threshold, per ratio (0 to 1): a cached ratio below it renders a warning in `bh doctor` and `bh hive ready`, never a failure |

`code_types` and `doc_roots` are part of the cache's inputs hash, so changing either marks the
cache stale until the next refresh.

### `backfill.continuous` {#backfill-continuous}

`backfill.continuous` keeps linkage and the lifecycle timeline current with small incremental
runs ([BACKFILL.md](BACKFILL.md#incremental-and-continuous-backfill) has the cursors, the scope
of a run and its bounds). It is **off by default** and **host-owned** (part of `backfill`). A run
is best effort: any failure warns on stderr and never fails the merge or sync that triggered it.

| Key (under `backfill.continuous`) | Default | Meaning |
|---|---|---|
| `enabled` | `false` | run the incremental passes after the configured triggers |
| `passes` | `[commits, timeline]` | the incremental passes, in order: `commits` (`git.commits` appends) and `timeline` (`metadata.lifecycle.*`) |
| `triggers` | `[post-merge]` | what starts a run: `post-merge` (after `bh work merge` / `finish` lands on the integration branch) and/or `sync` (after `bh hive sync` pulls a hive; needs a cursor from one `bh backfill commits --since-cursor` run) |

## `bh config` commands

| Command | Effect |
|---|---|
| `bh config init [--force]` | scaffold `~/.beadhive` from bundled templates |
| `bh config path` | print the resolved `config.yaml` path |
| `bh config show` | pretty-print the resolved config (doctor overview + extras, including per-key [provenance](#scope)) |
| `bh config get <key> [--scope fleet\|host]` | read a dotted config key |
| `bh config set <key> <value> [--json] [--scope fleet\|host]` | set a dotted config key (bool/int coercion); `hives.<id>.<key>` writes one managed hive's fleet-owned override |
| `bh config unset <key> [--scope fleet\|host]` | delete a dotted config key |
| `bh config split [--dry-run]` | one-time migration: split a flat `config.yaml` into `fleet.yaml` + a reduced host config — see [Migration](#config-split) |

### `bh config get`

Reads a single dotted-path key from the resolved config. Booleans print as `true` or
`false`; scalars print verbatim; lists and maps print as compact JSON so the value round-trips
back through `bh config set --json`. Exits 1 (with a message on stderr) when the key is not
set.

```sh
bh config get otel.enabled        # → true
bh config get otel.protocol       # → grpc
bh config get dimensions          # → {"component": {...}, "size": {...}}
```

### `bh config set`

Sets a single dotted-path key and persists the config via the round-trip `ruamel.yaml` path
(comments and `managed_repos` flow style are preserved).

**Coercion rules (no `--json` flag):**

- `true` / `false` → `bool`
- All-digit string → `int`
- Anything else → `str`

Pass `--json` to parse the value as a JSON literal — required for lists and maps, and for
forcing a string `"true"` / `"true"` without coercion.

**Live-reader preflight (`--scope fleet`, bh-3n5p1h):** a key new to the fleet document is checked
against the release every live reader actually runs, not only `bh --version`: this host's bh
processes and installed units, and every fleet frame's attested release (the evidence its beat,
session renewal or conformance job published). A key with a recorded minimum reader release
(`fleet_reader_guard.KEY_MIN_READER`) is refused while any reader runs an older release; a key
without one warns about readers older than the publishing CLI. A reader whose version is unknown
never refuses. `BH_FLEET_READER_GUARD` (env, per host; deliberately not a config key) selects
`refuse` (default), `warn` (publish with a warning) or `off`.

**Value floors (bh-q2tud6):** a value can be the new thing too. A key that already exists keeps
its older readers only while its value stays one they accept: the v0.44.4 schema accepts only
`hq.admission_policy: manual` (`const`), so setting `open` over an existing `manual` makes every
0.44.x reader reject the whole fleet document although the key is not new. A release that widens
an enum or const records the floor of each widened value in `fleet_reader_guard.VALUE_MIN_READER`;
a publish that sets such a value over a different one (or onto an absent key) is checked against
the readers like a new key, in the fleet form (`--scope fleet`) and the per-hive override form
(`hives.<id>.<key>`), and is refused or warned about by the same `BH_FLEET_READER_GUARD` mode.
Today the only entries are `hq.admission_policy: open` and `hq.admission_policy: null` (the
schema default; v0.44.4 rejects it, so the `{"admission_policy": null}` mapping form is floored),
both **0.45.0**; `manual` has no floor, and rewriting the value already in the document reads no
readers. Keys inside `managed_repos[]` entries (`project_id`, `hive.*`) are floored too, whether set
with `--json` or moved by `bh config split`. The other fleet writers
that bypass `bh config set` are covered in [HOST-RUNTIME.md](HOST-RUNTIME.md) (fleet config writers).

**Switch freeze (host runtime ADR Decision 12):** a key new to the fleet document, or a value with a
floor (above), is also refused
while **any** frame's release switch is `pending` or `held` (or unreadable, which fails closed).
This host's `switch.json` is read through the reconcile rule
(`host_runtime_reader.read`; Python never writes switch state), and other frames' rollout reports
are read when the rollout record lands. The refusal names the frame, its exits (`bh host runtime
confirm`, `bh host runtime rollback`) and the `BH_FLEET_READER_GUARD=warn` escape. **One held frame
freezes new-key publishing fleet-wide**, deliberately: during an unconfirmed switch the frame's beat
attests `to`, so a key `from` cannot read could break the rollback. **A manual switch on another
host is invisible** to the guard (only rollout reports and this host's own `switch.json` are read);
an operator switching a host by hand outside a rollout owns that risk. `confirmed`, `rolled-back`
and `aborted` records do not freeze. Releases older than the one that ships this rule cannot
honour it.

**Validation:** `otel.protocol` is validated against `grpc | http/protobuf` (error + no
write on mismatch). Any `*.enabled` key must receive a boolean (error otherwise), and a JSON
write to `work.routing.tiers` validates every model, bound, and endpoint before persisting.
A write under a [third-party plugin's settings](#third-party-plugin-settings) also runs the check
that plugin declares, and never echoes a value it refuses. Unknown config sections produce a
warning but the write proceeds.

```sh
bh config set otel.enabled true
bh config set otel.endpoint http://localhost:4317
bh config set otel.protocol http/protobuf        # validated
bh config set work.max_commits 8
bh config set hives.bh.work.validation_bypass true --scope fleet  # emergency: this hive only
bh config set my.list '[1,2,3]' --json           # list via JSON
bh config set my.map '{"a":1}' --json            # map via JSON
```

### `bh config unset`

Deletes a dotted-path key from the config and persists. Exits 1 when the key is not set.
Useful for removing optional sections (`otel`, `dolt`, etc.) without hand-editing the file.

```sh
bh config unset otel.endpoint
bh config unset dolt              # removes the whole dolt section
```

### `--scope` — targeting a specific layer {#scope}

`get`/`set`/`unset` all take `--scope fleet|host`, which picks the layer directly instead of
the default merged/default view:

- `bh config get` defaults to the **merged view** (`config.load()`); `--scope host` reads only
  `~/.beadhive/config.yaml` as written (so a fleet-only key is invisible); `--scope fleet`
  reads only the HQ working copy's `fleet.yaml`.
- `bh config set` / `bh config unset` default to **`--scope host`** — the host's own file.
  `--scope fleet` writes/deletes in `fleet.yaml` instead (never committed or pushed by these
  commands — that's [`bh hq init`](HQ.md#hq-init)'s job).
- A **host**-scope `set` of a key that belongs to the fleet partition and isn't in
  `FLEET_HOST_OVERRIDE_ALLOWLIST` is refused immediately with the same `ConfigError` message
  `load()` would raise for it — not deferred to the next read.
- `worktrees.ephemeral` is the sole allowlisted exception, so a host can opt into persistent
  worktrees with `bh config set worktrees.ephemeral false --scope host` without changing the
  fleet policy. This is one-way: a host cannot set it to `true` when the fleet requires
  persistent worktrees.

```sh
bh config get work.validate_cmd --scope fleet    # read straight from fleet.yaml
bh config set orgs '{"agentguides": {"code": "ag"}}' --json --scope fleet  # fleet-wide write
bh config unset archive.window_days --scope host # host-only key — the default scope
```

`bh config show`'s **`# Provenance`** section (bh-e0y8.6) labels every resolved key `fleet`,
`host`, or `override` (present in both files — an allowlisted override, or an unclassified key
both sides happen to set) so a surprising merged value is traceable back to the file that set
it.

### `bh config split` — flat-config migration {#config-split}

A one-time, idempotent migration for any install that predates the fleet/host split: splits an
existing flat `config.yaml` (mixing fleet-wide and host-local keys, the pre-`bh-e0y8` shape)
into `fleet.yaml` + a reduced host `config.yaml`, leaf by leaf, via the SAME
`config_partition.partition_of` classification `load()` merges by — so the result reads back
identical to the config it replaced.

```sh
bh config split --dry-run   # preview both prospective files; writes nothing
bh config split             # perform the split
```

- **Idempotent** — a host with nothing left to split (already reduced to host-only keys) is a
  no-op.
- **Reversible** — the original `config.yaml` is copied to `config.yaml.bak` before anything is
  overwritten.
- **Merges, not replaces, on a second host** — the extracted fleet portion is deep-merged onto
  whatever `fleet.yaml` already exists (from a first host's earlier split), so migrating a
  second host doesn't discard the first host's fleet keys; on a key both sides set, the value
  from the host actually being split wins.
- **Never fired automatically** — unlike the home-directory migration, this is a deliberate,
  operator-invoked step (not wired into any `bh` invocation's best-effort migration hooks),
  since restructuring one file into two is a bigger, more visible change.

The control-plane role that drives these verbs (alongside `bh hive`) is documented in
[CONTROL-PLANE.md](CONTROL-PLANE.md).

## Archive section

The `archive` section controls where `bh hive retire` moves retired clones and when
`bh hive archive prune` considers them eligible for permanent deletion. One that holds work
found nowhere else is kept all the same ([the archive prune](HIVES.md#bh-hive-archive-prune)).

| Key | Default | Effect |
|---|---|---|
| `doctor.skip_sections` | `[]` | Doctor sections plain `bh doctor` skips; each is reported in `skipped_sections`. A skipped `writer_fence` also leaves its findings out of `warnings`. `bh doctor --full` runs all, `--section NAME` only NAME ([DIAGNOSTICS](DIAGNOSTICS.md)) |
| `archive.dir` | `$GIT_WORKSPACE/.archived` | Root directory for soft-archived clones |
| `archive.window_days` | `30` | Default `--older-than` age threshold for `archive prune` |

```sh
bh config set archive.dir /mnt/cold/bh-archive   # relocate the graveyard
bh config set archive.window_days 60              # keep archives for 60 days before pruning
bh config get archive.window_days                 # read back → 60
```

Both keys are optional. When `archive.dir` is unset, clones are archived under
`$GIT_WORKSPACE/.archived`. When `archive.window_days` is unset, `archive prune` defaults
to a 30-day window. See [HIVES.md — bh hive archive](HIVES.md#bh-hive-archive) for the full
reclaim workflow.

## Disk-pressure alerts

`alerts.disk_free_floor_mb` is the free-space floor for the filesystem mounted at `/` (default
10,240 MB). `alerts.worktree_filesystem_free_floor_mb` independently sets the floor for the
filesystem containing `worktrees.path` or the ephemeral worktree root (also default 10,240 MB).
Set either value to `0` to disable that alert. When the worktree-specific key is absent, it
inherits `disk_free_floor_mb`, so existing configs keep their previous configured threshold
while the alert now identifies the constrained filesystem correctly. `alerts.worktree_cap_mb`
(default 5,120 MB) continues to limit each hive's total managed-worktree footprint.

Add the worktree-specific value to a config when the two filesystems need different floors:

```yaml
alerts:
  disk_free_floor_mb: 10240
  worktree_filesystem_free_floor_mb: 4096
```

No rewrite is required for existing `disk_free_floor_mb` settings. The doctor payload retains
`worktree_disk_usage.disk_free_bytes` as a compatibility alias for the worktree-root reading;
new consumers should read `worktree_filesystem.free_bytes` and
`host_root_filesystem.free_bytes`.

## Backup section

Three independent backup roots exist — a one-way pre-push HQ snapshot, bd's own periodic
per-hive Dolt backup, and `bh backup`'s manual JSONL interchange mirror — each with a
different owner and a different retention policy. See
[docs/design/backup-retention-boundary-adr.md](design/backup-retention-boundary-adr.md) for
the full boundary/retention design; the `backup` section holds every root's tuning knobs.
Host-scoped: how much of *this host's* disk each root may keep is a machine-local choice, not
fleet policy.

| Key | Default | Effect |
|---|---|---|
| `backup.hq_keep` | `5` | Dated dirs kept under `~/.beadhive/hq-backups/`; pruned automatically right after `bh hq init` takes + verifies a new one. |
| `backup.hive_cap_mb` | `500` | Size (MB) past which `bh backup reclaim --root hive` rotates a hive's `.beads/backup/` (bd's own). Below the cap, reclaim is a no-op. |
| `backup.hive_rotate_keep` | `3` | Rotated `.beads/backup.<timestamp>/` generations kept after a `--root hive` reclaim. |

```sh
bh config set backup.hq_keep 3            # keep fewer HQ pre-push snapshots
bh config set backup.hive_cap_mb 200      # rotate a hive's bd backup sooner
bh backup usage                            # see current size + policy for all three roots
bh backup reclaim --root cache --dry-run   # split superseded caches from only-copy caches
bh backup reclaim --root cache --confirm   # remove only caches superseded by local .beads
bh backup reclaim --root hive --confirm    # rotate the current hive's bd backup once over cap
```

The JSONL mirror (`bh backup export`) needs no key here — it overwrites a fixed per-hive
path each run, so there is no history to prune under the default destination (see the ADR).

## `claude:` section — seat agent distribution {#claude-section}

The `claude:` section controls how `bh hive init --claude` (and `bh hive onboard --claude`)
vends seat agents and role skills to a hive. All keys resolve per-hive
`entry.claude.<key>` > global `claude.<key>` > default.

| Key | Default | Values | Effect |
|---|---|---|---|
| `claude.source` | `plugin` | `plugin` \| `copy` | How to vend seat agents to hives. |
| `claude.plugin` | `agf` | string | Name of the Claude Code plugin to install. |
| `claude.marketplace` | `.` | string | Marketplace ref passed to `claude plugin marketplace add`. `.` means the repo root itself is the marketplace (works when `bh` is installed from this repo). Use an absolute path or URL for a standalone marketplace. |
| `claude.scope` | `user` | `user` \| `project` | Plugin install scope: `user` (persists across hives) or `project` (local `.claude/` only). |

### `source: plugin` (default)

`bh hive init --claude` runs:

```sh
claude plugin marketplace add <marketplace>
claude plugin install <plugin>@<marketplace> --scope <scope>
```

Seat agents are namespaced `agf:<seat>` and skills are bundled inside the plugin.  Hives do
**not** commit `.claude/agents/` files or a `skills/` directory — agents and skills live in
the user's plugin cache. A local `.claude/agents/<seat>.md` in any hive is a supported
override that outranks the plugin: `bh role <seat>` picks it up automatically.

`bh hive ready -v` passes the `skills` and `agents` checks when the `agf` plugin is installed,
even with no local files.

### `source: copy` (legacy / airgap)

`bh hive init --claude` copies agent defs to `.claude/agents/` and role skills to `skills/`
inside the hive. Works fully offline once the initial copy is done. `bh hive ready` falls back
to the local-files check.

### Local plugin development

The `bh` plugin lives in its own repo, [beadhive/claude-plugin](https://github.com/beadhive/claude-plugin).
When hacking on it, point marketplace at your local clone; `agents_src()` / `skills_src()`
resolve from the installed marketplace clone's plugin dir, so the local tree is always the
source of truth — no install step needed during development.

```yaml
# ~/.beadhive/config.yaml
claude:
  source: plugin        # install the agf plugin at onboard time
  plugin: agf
  marketplace: .        # '.' = the workspace repo root (resolved at install time)
  scope: user           # user-scope persists across all hives
```

## `work.routing` — model capability intent

`work.routing` describes which model routes can serve each complexity tier. It is fleet-wide
configuration and follows the usual precedence: a `managed_repos[*].work.routing` leaf overrides
the corresponding global `work.routing` leaf for that hive.

```yaml
work:
  routing:
    policy: loose                 # loose (default) | strict
    tiers:
      - model: openai/gpt-5-mini
        ceiling: MEDIUM           # omitted floor means SIMPLE
      - model: anthropic/claude-opus-4-1
        floor: COMPLEX
        ceiling: REASONING
        endpoint: primary-gateway # or https://gateway.example/v1
```

`model` is always written as `provider/model-name`. Beadhive validates that shape but does not
freeze a provider or model catalogue into config. `floor` and `ceiling` are inclusive and use the
ordered `SIMPLE | MEDIUM | COMPLEX | REASONING` vocabulary; omitting them means the lowest and
highest tier respectively. A floor above its ceiling is invalid.

`endpoint` is optional. It may be an HTTP(S) URL or an endpoint-profile reference (a profile name,
optionally written as `profile:name`). Omission unambiguously selects the configured role/harness
default. Credentials and TLS policy are resolved outside the tier entry; embedded URL credentials
are rejected. `policy` defaults to `loose`. At dispatch time the resolver intersects these ranges
with the bead's required complexity, optional canonical `model:` preference, role/harness, and
availability evidence. `loose` may choose the nearest available range with a warning; `strict`
blocks an unavailable or out-of-range preference and any group preference conflict.

`bh work schedule --json` and `beadhive://work/schedule/{epic}` expose a complete decision on
every group, singleton, and nested coordinator: `complexity`, `preferred_model`,
`selected_model`, `selection_reason`, `policy`, `availability_source`, and `warnings`. The
pre-existing `model` field remains temporarily as a deprecated alias of `selected_model` (and is
`null` when selection is blocked); consumers should migrate to `selected_model`.

See [Complexity-first routing](COMPLEXITY-ROUTING.md) for availability limitations, strict/loose
decision behavior, migration recovery, and the complete public decision schema.

## `work.beads` — Beads route {#work-beads}

`work.beads.route` decides whether the cohorts cut over to `beadhive-core` (assign, claim,
resume, abandon, submit's bead-state half, next, ready --json, schedule, `bh plan file`, and the
local loop's reads) may take their `bd` CLI route when no capable Beads service session opens.
Resolves per-hive `entry.work.beads.route` > global `work.beads.route` > `api`.

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.beads.route` | `api` | `api` \| `api+cli-fallback` \| `cli` | `api`: fail closed, naming `bh host beads start --hive <hive>` and this key. `api+cli-fallback`: select the `bd` route before execution when no capable session opens. `cli`: always the `bd` route. An unknown value is refused (exit 2), never defaulted. |

See [BEADS-SERVICE.md](BEADS-SERVICE.md) for the full behavior table.
`bh work approve` / `bounce` (bh-vx6qni.6) are in this key's cohort: on `cli` they take their `bd`
route, on `api+cli-fallback` when no capable session opens, and on the default `api` they fail
closed without a service, naming this key. Review gates are hash-id beads, so off the writer they
need a hive whose `issue_id_mode` is not `counter`.

### bd's own routing keys (`routing.mode`, `routing.default`) {#bd-routing-keys}

These live in each hive's `.beads/config.yaml`, not in bh config. Every bh-managed hive
declares `routing.mode: explicit` and `routing.default: .` so bd's actor-based `auto`
heuristic is never the operative rule. With `work.beads.explicit_routing: true` (off by
default; per-hive or global) `bh hive onboard` sets them when absent and `bh doctor` lists
hives where they are unset or differ. Fix one with
`bh -r <hive> bd config set routing.mode explicit` (and `routing.default .`).
Why: [beads-multi-repo-adoption-adr.md](design/beads-multi-repo-adoption-adr.md) §3; the
routing rule bh uses instead is in
[beads-methodology-divergence-adr.md](design/beads-methodology-divergence-adr.md).

## `work.gate` — gate model and phase profiles

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.validate.fail_fast` | unset | string, per hive or global (host layer too); quote it: `"on"` (`"1"`/`"true"`/`"yes"` too) | Stop launching further validation keys after the first red precheck or blocking key, at every phase including the full-gate ones. A string entry in the `work.validate` map like `precheck`, not a phase command. An unquoted YAML `true` is refused by the loader. `BH_VALIDATION_FAIL_FAST` wins whenever it is set and non-empty. Rollback: remove it or set `"off"`. |
| `work.gate.model` | `legacy` | `legacy` \| `keys`, per hive or global | `keys` evaluates every selective boundary (including post-land, union and the push-main miss path) per key through its phase profile, with the runtime catalog drift check and a fallback to the phase's `work.validate` command on drift. Rollback: set `legacy`. |
| `work.gate.profiles.<phase>` | unset (`default`, itself `all`) | `all`, a subset name, or a key list | Keys a phase requires under `model: keys`. Phases: `check`, `submit`, `review`, `merge`, `merge-main`, `molecule`, `postland`, `union`, `release`, `push-main`, plus `default`. Every phase accepts project-defined named subsets or key lists; projects own their strictness and policy. Rollback: remove the entry. |
| `work.gate.subsets.<name>` | none | list of key names | Named key subsets a profile may reference. Rollback: remove the entry. |
| `work.gate.carry.high_water` | unset (on under `keys`, off under `legacy`) | bool | Discover carry roots beyond the receipt base. Rollback: `false` restores single-hop sourcing. |
| `work.gate.carry.max_roots` | `3` | int, `0` or more | Newest same-command green runs tried as extra carry roots per key. Rollback: `0` disables that scan. |

Worked example (the operator-approved bh profiles) and the per-field rollback table:
[ATTEST-KEYS.md](ATTEST-KEYS.md#gate-settings-reference).

## `work.gate.stateful_probe` — impact-selected stateful tests at check and submit

When the `check` or `submit` profile leaves the `stateful` key out (the bh `fast` profile does), a
test the stateful lane's enforcing data-read guard rejects, or a whole-repo policy test such as the
private-path policy, used to go red only at `bh work finish`. The probe (bh-k4g7z0) runs a small
part of that lane at check and submit instead:

- It runs only when the gate's own impact selection (the configured resolver, over the whole
  catalog) invalidates the stateful key, and only when this phase does not already run that key.
  A change the stateful key would not run for, such as a docs-only change, adds no stateful tests.
- It runs the test modules the change added or modified, plus each repo-policy group whose `when`
  globs match a changed path. The hive declares both in an in-tree manifest, read from the
  validated tree. In this repo that is `tests/stateful_probe.toml`, which lists the private-path
  policy and its siblings, the private-path rules and the data-read guard's own tests.
- It runs through the manifest's `cmd` with the selected paths appended. Here that is
  `just stateful-probe`: the stateful lane's marker expression, fence and
  `BH_DATA_READ_GUARD=enforce`, on `BH_STATEFUL_PROBE_WORKERS` workers (default 4), with the
  registered root-composition tests dropped as that lane drops them. The exceptions are
  `PROBE_TESTS` in `scripts/root_composition_tests.py`: `tests/test_bd_cli_boundary.py`, which
  refuses a new inline `bd` call, runs for every change under `src/`.
- It is one more required key of the gate, named `stateful-probe`, and it always runs locally.
  Its command names the exact selection, so its ledger verdict is keyed by the tree and that
  selection, and `submit` reuses a green `check` of the same tree.

Before any key runs, the check output prints the selection and the full key's measured cost:

```text
  → stateful-probe: 10 test module(s) in place of the full stateful key (the full stateful key's median is 477s)
    changed test modules: 3
    policy group repo-policy: 7 module(s)
      tests/test_bd_invocation_seam.py
      ...
      tests/test_private_path_policy.py
      ...
  ✗ stateful-probe: ran red (exit 1) (68.016s)
```

That is the replay of bh-5ctrpz's tree, whose new `.lock` literal the private-path policy rejects.
The replay of bh-jur4jg's container before bh-jur4jg.4 selects 22 modules and fails on the
same nine data-read guard errors, in 70 s. Both reds used to surface only at `finish`.

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.gate.stateful_probe.enabled` | `true` | bool, per hive or global | Run the probe at the listed phases. A non-bool value keeps it on. Rollback: `false` (the phase profile only, as before). |
| `work.gate.stateful_probe.phases` | `[check, submit]` | list of gate phases | Phases that run the probe. A phase whose profile already runs the stateful key skips it. |
| `work.gate.stateful_probe.manifest` | `tests/stateful_probe.toml` | repo-relative path | The manifest read from the validated tree. A tree without one runs no probe and prints a skip line saying so. A git error reading it, or a manifest that does not parse, fails the gate; neither is skipped. |

The manifest (schema 1):

| Field | Meaning |
|---|---|
| `key` | The catalog key the probe stands in for (default `stateful`). The probe runs only when the change invalidates it. |
| `cmd` | The probe command. bh appends the selected repo-relative test paths. |
| `tests` | fnmatch globs (`*` also crosses `/`): a changed path matching one, and still present, selects itself. |
| `exclude` | fnmatch globs a changed path must not match (for example `tests/fixtures/*`). |
| `[[policy]]` | Groups with `name`, `when` (globs over changed paths) and `tests` (modules added when any `when` glob matches; those missing at the tree are dropped). |

The probe never passes silently (bh-v8umvw):

| Case | What the gate does |
|---|---|
| The validated tree has no manifest | Runs no probe and prints `· stateful-probe: not run — this tree declares no probe`. |
| The base has the manifest, the tree does not (an old container, or the change deleted it) | Runs no probe and prints a skip line saying so and telling you to refresh the tree from its base. The base's manifest is not borrowed: its `cmd` names a recipe of the tree it was written for, and an older tree does not have it. bh-0c2k1i's container before its refresh had no `stateful-probe` recipe, so a borrowed manifest would have gone red on the missing recipe rather than on its two unmarked reads. |
| Git cannot list or read the manifest | Red: `✗ stateful-probe: cannot read the probe manifest …`. |
| A selected path is not safe as one shell word | Red, naming the path. Rename it. |
| The selection collects no test (the command exits 5, pytest's "no tests collected") | Prints `· stateful-probe: nothing to run …`: a skip that neither passes nor blocks. The ledger keeps exit 5, so no green verdict is recorded and `submit` runs it again. An older bh reads exit 5 as red. |
| A harness module, `conftest.py` or other non-test `.py` under a `tests` glob's directory changed | Not expanded to the tests that import it. The plan lists each one under `not expanded:`; only the declared policy groups add tests for it. The full stateful key still runs at `finish`. |

## Pants removal

The Pants impact backend and the `beadhive-pants` plugin were **removed** (bh-l9c12c, epic
bh-58c0wv; see the [Retire Pants ADR](design/retire-pants-adr.md)). A hive config that still
selects `work.attest.impact.backend: pants` is not rejected: the resolver warns and falls back to
`native-full` (every key invalidated on every change), carrying the notice as the receipt's
fallback reason. The notices come from `src/beadhive/bootstrap/removed_impact_backends.py`; there
is one warning per setting, naming the setting and the replacement, in `bh doctor` (warnings) and
`bh hive ready`:

| Setting | Replacement |
|---|---|
| `work.attest.impact.backend: pants` | `native-full` (the default) |
| `plugins.pants.enabled: true` (or `plugin_kernel.enabled.pants: true`) | remove it; it has no effect |
| `work.attest.keys[].selectors.pants` | remove the entry; it is ignored |

A default config produces no warning. The `pants` plugin id is no longer a built-in id, so it is
no longer reserved: a `plugins.pants` block is kept as opaque, inactive data like any unknown
plugin id.

## `work.attest.version_bump` — carry the parent's verdicts through a version-only bump

A release bump commit changes only the changelog plus the bh version value in `pyproject.toml`,
`uv.lock` and `server.json`, yet every behaviour key selects those files. This opt-in policy lets
the bump reuse the parent's verdicts for the keys you name. Unlike `work.attest.trivial` (a policy
skip that leaves the revision not fully attested), a carry is evidence: it is written to the
ledger as a **carried** verdict (kind `carried`, `source_tree` = the parent tree, and the full
receipt including the judge record), and `attested_green` and `release` accept it like any other
carried key. Keys not named still run (unit, docs and packages observe the version string).

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.attest.version_bump.enabled` | `false` | bool, per hive or global | Master switch. Rollback: `false`. |
| `work.attest.version_bump.keys` | `[]` | list of key names | Behaviour keys whose parent verdict is carried (e.g. `integration`, `stateful`, `demos`, `architecture-contracts`, `root-composition`). Empty disables the policy. |
| `work.attest.version_bump.paths` | `CHANGELOG.md`, `pyproject.toml`, `uv.lock`, `server.json` | fnmatch globs | The path judge: every changed path must match. |

Two judges must agree (the path globs AND a content judge that parses old/new file content:
`[project].version` only; the root package `version` in `uv.lock` only; `version` fields only in
`server.json`; any change to `CHANGELOG.md`), HEAD must have exactly one parent whose tree is the
base, and each carried key needs a qualifying green run at that parent tree. Anything else (a
dependency change, an extra or edited file, unparsable content, a merge commit, a missing or red
parent verdict) takes the normal route. Invalid config degrades to off.

To enable it on a hive (operator decision), in the hive's `work.attest` config:

```toml
[work.attest.version_bump]
enabled = true
keys = ["integration", "stateful", "demos", "architecture-contracts", "root-composition"]
```

## `work.attest.drift_check` — runtime catalog drift guard

HQ `work.attest.keys` is the single catalog source; the drift check guards it against the repo's
recipes at run time.

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.attest.drift_check` | unset | non-blank command | An opaque command run at the evaluated revision's checkout with the live catalog (`name`, `cmd`, `enabled`) as JSON on stdin. Exit 0 is no drift; anything else is drift. Under `work.gate.model: keys`, unset also counts as drift. Rollback: unset it (and use `model: legacy`). |
| `work.attest.drift_check_timeout_seconds` | `60` | float, greater than 0 | A run longer than this counts as drift. |

See [ATTEST-KEYS.md](ATTEST-KEYS.md#runtime-catalog-drift-check).

## `work.gate.push` — per-key acceptance at the push hook

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.gate.push.accept_attested_green` | `false` | bool, per hive or global | Opt in: the `push-main` pre-push hook also accepts the exact pushed tree when every active attest key is current or carried (`selective_validation.attested_green`), printing each key's state. Under `model: keys` a miss runs only the absent keys. An absent or red key, drift or any error falls through to the aggregate lookup and then the full gate; off is byte-identical to before. Rollback: `false`. See [ATTEST-KEYS.md](ATTEST-KEYS.md#accepting-per-key-proof-at-the-push-hook). |

## `work.gate.check_subset` — the check-phase subset of a remotely routed key

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.gate.check_subset.enabled` | `true` | bool, per hive or global | At `check`, run `just <recipe_prefix><key> <base>` instead of a key's command when the candidate's justfile defines that recipe, `work.gate.model` is `keys`, the `submit` profile requires the key and the entry submit's router would try first for it (in priority order, after its `accepts.keys` and `max_expected_s` skips) is remote. The full key still runs at submit, before review and merge; the subset's verdict never stands in for it. Check prints the choice and why for each such key. `false` runs the full key at check. See [ATTEST-KEYS.md](ATTEST-KEYS.md#check-phase-subset-of-a-key-routed-remotely-at-submit). |
| `work.gate.check_subset.recipe_prefix` | `check-subset-` | recipe-name characters | The subset recipe's name prefix: key `rust` uses `check-subset-rust`. |

## `hives.<id>.work.conflict.regenerate` — regenerate tier entries (per hive only) {#work-conflict-regenerate}

The entries the container refresh's opt-in regenerate tier runs for generated files
([generated-artifacts ADR](design/generated-artifacts-commit-policy-adr.md), Amendment 1, A1.3
and A1.7). The default `[]` is today's refresh. The tier's behaviour, fail-closed rules and
trailers are in [WORK.md](WORK.md#regenerate-tier).

**Per hive only.** Only `hives.<id>.work.conflict.regenerate` (a hive's
`managed_repos[*].work.conflict.regenerate`) is read. A global `work.conflict.regenerate` is
ignored, and `bh config validate` warns about it: the commands belong to one tree, so a global
entry would run that tree's scripts in every hive. The precedent is `work.validation_bypass`. This
differs from `work.conflict.union_globs`, where a global value is inherited.

| Field | Default | Values | Effect |
|---|---|---|---|
| `name` | required | `[a-z0-9-]+`, unique in the list | Named in the tier's warnings and bubble trailers. |
| `kind` | required | `generator` \| `resolver` | `generator` rewrites whole files from the merged tree and runs with no arguments, so it can also regenerate a file that merged cleanly but is stale. `resolver` merges one conflicted path from its three index stages, once per conflicted path its globs match; it never runs on a clean merge. |
| `paths` | required | non-empty list of fnmatch globs, repo-relative | The files the entry owns. A glob that matches the whole tree (`*`, `**`, `**/*`), is absolute or has a `..` component is refused at load. Overlapping globs are allowed; a conflicted path that two entries match is not eligible, and the merge aborts as today. |
| `run` | required | argv list, never a shell string | The command that rewrites the paths. Only a resolver's `run` may use `{base}`, `{ours}`, `{theirs}` and `{path}`; the resolver writes its result to `{ours}`. A placeholder anywhere else is refused. |
| `check` | required | argv list | Exits 0 only when the paths are current. Required, because an entry with no check cannot fail closed. |
| `timeout` | `300` | seconds, 1-1800 | Limit for each command, `run` and `check` separately. |
| `pythonpath` | `[]` | tree-relative directories | Prepended to `PYTHONPATH` for the commands, resolved under the seat (`["src"]` imports the tree's own package even when the seat's `.venv` is stale). |

**Rollout rule.** An older reader rejects the whole fleet document once it carries this key,
because `work.conflict` forbids unknown keys. `KEY_MIN_READER` floors both
`work.conflict.regenerate` and `work.conflict.regenerate[]` (the entry keys) at **0.54.6**, so the
`bh config set` preflight refuses the write while any reader is below it. Set the key only after
0.54.6 or newer is installed and running on every reader: each host that dispatches or refreshes
for the hive, and every fleet frame whose attested release the guard reads. Never publish it
with `BH_FLEET_READER_GUARD=warn` or `off`.

```sh
bh config set hives.beadhive.work.conflict.regenerate '[{
  "name": "contract-release", "kind": "generator",
  "paths": ["src/beadhive/schemas/contracts/v2.0.0/**"],
  "run": ["./scripts/isolate", "--profile", "gate", "--", "uv", "run", "--frozen",
          "python", "scripts/generate_contract_release.py", "--write"],
  "check": ["./scripts/isolate", "--profile", "gate", "--", "uv", "run", "--frozen",
            "python", "scripts/generate_contract_release.py", "--check"],
  "timeout": 300, "pythonpath": ["src"]}]' --json --scope fleet
```

Rollback: `bh config unset hives.beadhive.work.conflict.regenerate --scope fleet`.

## `work.agent_admission` — memory admission for claim and assign {#work-agent-admission}

Host-owned (bh-1v6c71), **off by default**. With no swap, several dispatchers each running
developers and tests, plus leaked tmpfs scratch, can exhaust RAM and bring the OOM killer in.
When enabled, `bh work claim` and `bh work assign` refuse (exit `1`, before anything is
provisioned) and print the numbers when memory is short. It reads the same `/proc/meminfo`
reader and size grammar as `work.validation_memory`; a host without meminfo is never refused.
Above the floor, behavior is unchanged.

| Key | Default | Meaning |
|---|---|---|
| `work.agent_admission.enabled` | `false` | `true` turns the check on. |
| `work.agent_admission.floor` | `10%` | Refuse when `MemAvailable` is below this: bytes, `K`/`M`/`G`/`T`, or a percentage of RAM; `0` or `none` disables the floor. |
| `work.agent_admission.tmpfs_max` | `none` | Refuse when `Shmem` (tmpfs scratch counts here) exceeds this: bytes, `K`/`M`/`G`/`T`, or a percentage of RAM; `none` disables the cap. |

## `work.container_probe` — report container conflicts when main moves {#work-container-probe}

Per hive or global, each key resolved per hive > global > default (bh-bqx9k2), **off by
default**. Containers refresh only at assign, claim, `bh work refresh` and finish, so a conflict
with a landing on main used to surface hours later. When enabled, every landing on the
integration branch (`bh work merge`, `bh work merge --group`, `bh work finish`) ends, after the
merge slot is released, with a `git merge-tree --write-tree` probe of the new tip against every
active top-level epic container (a `wt/bead/epic/<epic>` branch whose epic is not closed and whose
integration base is the integration branch; the molecule that just landed is skipped). Nothing is
merged and no ref, index or worktree changes. The landing prints one line per container:

- `already contains main`, or `merges main cleanly`;
- `merging main CONFLICTS (generated-only): <files>` when every conflicted path matches a
  `generated_globs` glob;
- `merging main CONFLICTS (code): <files>` for any other conflict.

When a container's verdict changes, the probe records it for the dispatcher as the epic's
`refresh-probe` state (`current`, `clean`, `generated` or `code`; read it with
`bd state <epic> refresh-probe`) and adds an epic comment naming the conflicted files and the next
step (a reviewed reconcile child, then `bh work refresh <epic>`). A container that was always
current is not recorded. The probe never fails the landing: a probe or recording problem is a
warning line.

| Key | Default | Meaning |
|---|---|---|
| `work.container_probe.enabled` | `false` | `true` runs the probe after each landing on the integration branch. |
| `work.container_probe.auto_refresh` | `false` | `true` refreshes a container whose probe merges cleanly through the lifecycle refresh (the `bh work refresh` path: its guards and the canonical `chore(merge): refresh <container> from <upstream>` bubble; a strictly-behind container fast-forwards). A refusal (dirty or absent seat, diverged upstream) is reported, never raised. Off: report only. A conflicting container is never merged. |
| `work.container_probe.generated_globs` | `[]` | `fnmatch` globs naming generated files, matched with the same all-paths rule as `work.conflict.union_globs`. Empty reports every conflict as code. |

## `work.validation_disk` — free-disk admission floor {#work-validation-disk}

Host-owned (bh-0mif2a). Admission refuses to start a validation run, exit `2`, when a filesystem
the run writes to has less free space than its floor. The checked targets are `worktree` (the
worktrees root), `uv_cache` (`UV_CACHE_DIR`, else uv's platform cache dir), `bh_home` (`BH_HOME`)
and `tmpdir` (`TMPDIR`, often RAM). The error names each short target, its path and its free space.
Nothing is deleted.

| Key | Default | Meaning |
|---|---|---|
| `work.validation_disk.enabled` | `true` | `false` turns the check off. |
| `work.validation_disk.floor` | `10G` | Minimum free space per target: bytes, `K`/`M`/`G`/`T`, or a percentage of that filesystem; `0` or `none` disables. `BH_VALIDATION_DISK_FLOOR` overrides it for one invocation (`0` skips the check). |
| `work.validation_disk.floors` | `{}` | Per-target floor overriding `floor`; keys `worktree`, `uv_cache`, `bh_home`, `tmpdir`. |
| `work.validation_disk.paths` | `{}` | Per-target path to measure instead of the default; same keys. |

## `work.validation_uv_reclaim` — uv cache workspace-build reclaim {#work-validation-uv-reclaim}

Host-owned (bh-kybeap). Each worktree builds its own workspace-package wheels into the uv cache
and `uv cache prune` never reclaims them. When the uv cache filesystem has less than
`trigger_free` free, admission runs `uv cache clean <names>` for the repo's own workspace
packages only, then applies the `work.validation_disk` floor. The names are derived from
`[tool.uv.workspace].members` plus the root project; third-party wheels and build backends are
kept, and live `.venv` directories keep their hard-linked copies. uv waits on its own cache lock;
`--force` is never used.

The clean runs only on a quiet host (bh-55z75u.3), because `uv cache clean` racing another uv user
of the cache breaks it: every host validation slot lock and every `quiesce_locks` file is taken
exclusively and non-blocking and held for the clean, and on Linux no other `uv`/`uvx` process of
the same user may be running. A held lock or a running uv process defers the reclaim with one log
line (`uv_reclaim.status: deferred`); the disk floor still decides. A lock held by the run's own
launcher (a lane wrapper) defers it too. It never runs on CI (`CI` or `GITHUB_ACTIONS` set), and
the `validate` and `validate-dispatch` workflows set `BH_VALIDATION_UV_RECLAIM=0`.

A cache whose own lock a running uv holds is skipped with the same log line, never waited on
(bh-5ctrpz). uv holds its cache lock for the whole life of every reader, `uv run` included, so a
run started under `uv run` (`just release`, `just bump`) holds the default cache itself: its clean
of that cache used to wait out `UV_LOCK_TIMEOUT` (300 s) for its own parent and then fail, at every
quiet admission. A free co-located cache is still reclaimed.

A clean is rate-limited (bh-1o3o4b): on a disk it cannot lift back over `trigger_free`, every
admission would otherwise repeat it. Each clean records the time and the free space it gained, per
cache directory, in `$BH_HOME/validation/uv-reclaim.json`. Until the interval passes that cache is
skipped while there is room to spare, with a log line saying when it was cleaned and what came of
it (`uv_reclaim.status: skipped`). The room needed depends on the last yield:

- less than the minimum yield: free space at or above the floor;
- the minimum yield or more: free space at or above the floor plus what that clean gained. A clean
  needs a quiet host, so one worth having is not put off until a later run is refused.

The floor is the largest `work.validation_disk` floor on the cache's own filesystem; with none in
force (`enabled: false`, floor `0`) the default `10G` is used for this decision. A missing,
unreadable, malformed or future-dated record is ignored. A clean that failed or timed out is
rate-limited the same way. These two are environment overrides, not config keys:

| Variable | Default | Meaning |
|---|---|---|
| `BH_VALIDATION_UV_RECLAIM_INTERVAL` | `21600` | Seconds before the same cache is cleaned again; `0` (or a non-number) cleans at every admission. |
| `BH_VALIDATION_UV_RECLAIM_MIN_FREED` | `1G` | A clean that gained at least this much is repeated early once free space falls within its gain of the floor. |

| Key | Default | Meaning |
|---|---|---|
| `work.validation_uv_reclaim.enabled` | `true` | `false` turns the reclaim off (`BH_VALIDATION_UV_RECLAIM=0` for one invocation). |
| `work.validation_uv_reclaim.trigger_free` | `30G` | Reclaim when the uv cache filesystem has less free space; bytes, `K`/`M`/`G`/`T` or a percentage; `0`/`none` never reclaims. |
| `work.validation_uv_reclaim.timeout_seconds` | `600` | Longest to wait on uv's cache lock. |
| `work.validation_uv_reclaim.extra_packages` | `[]` | Names cleaned in addition to the derived members. |
| `work.validation_uv_reclaim.quiesce_locks` | `[]` | Lane lock files that must be free (and are held) for the clean, besides the host slots; `BH_VALIDATION_UV_RECLAIM_LOCKS` adds more (`os.pathsep`-separated). |

## `work.validation_run_store` — run-record store adapter (host, opt-in) {#work-validation-run-store}

Host-owned (bh-p65vt6). Chooses the adapter behind the run-record store port
(`modules.work.contracts.run_store`) that every validation verdict read goes through: `bh work
check`, `submit`, `merge`, `finish`, `bh release attest` and the release push's proof read.

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.validation_run_store` | `filesystem` | `filesystem`, `sqlite` | `filesystem` lists and reads the directory of run manifests (`<git-private>/validation/runs/<run-id>/manifest.json`) on every lookup, as before. `sqlite` keeps a derived SQLite index of each manifest's lookup fields at `<git-private>/validation/index/runs.sqlite3` and answers run lookups from it. |

What `sqlite` does, and what it never does:

- **Manifests stay the truth and the audit trail.** Every write publishes the manifest first,
  then the index row, in the same call. The adapter and its rebuild only read manifests: they
  never delete, move, squash or rewrite one. An older bh (or a host on `filesystem`) keeps
  reading and writing the same manifests.
- **Every answer is verified.** Each lookup lists the `runs/` directory (names only) and compares
  its fingerprint with the one the index last saw, so runs the index never saw (written by an
  older bh, or while the key was off) are read in first. Unfinished runs are re-checked against
  their manifest's identity (device, inode, mtime, ctime, size) on every lookup. Each manifest
  returned is re-read and must still have the identity the index recorded; a mismatch repairs
  the row and retries.
- **It falls back, never fails.** A missing index is built from the manifests on the next
  lookup; a truncated, corrupt or foreign one answers through the scan and is rebuilt. A query
  the index cannot answer exactly (no constraint, a non-string value, or one that selects most of
  the store) is answered by the scan.
- **Concurrent processes** share the index in SQLite WAL mode with a busy timeout; upserts are
  idempotent and re-read the manifest inside their write transaction, so the last writer always
  records the current manifest. A lookup selects from one snapshot that covers its own listing,
  or is answered by the scan. A lookup that finds the database locked waits 250 ms and then
  scans; a write waits up to 5 s. The 250 ms does not cover the waits on the index's own lock
  files (`.lock` while a corrupt index is removed or an explicit rebuild removes the old one,
  `.create.lock` while the schema is created), which have no time limit and are released when
  their holder exits.

Opting in costs one build on the first lookup (about 3.5 s for the factory's 21.6k runs). On the
factory store (December 2026) a read-only proof read of the v0.54.1 release keys (11 keys, 28
lookups) took about 15 s through `filesystem` and about 2.3 s through `sqlite`. The index file
can be deleted at any time; it is rebuilt on the next lookup.

The key belongs to the host partition: set it with `bh config set work.validation_run_store
sqlite --scope host` (the default scope). `--scope fleet` is refused, and only the host config
document is read, so a fleet document or a per-hive override never switches a frame's store.

**When it is safe to switch on.** Set the key only once every `bh` that reads this host config
(the installed one, worktree checkouts, daemons) has the adapter: one without it refuses the
unknown key when it loads the host config. Use `sqlite` only with a release newer than 0.54.14:
earlier ones can answer with an old green while a newer red run is being added.

**Switching off** (`bh config unset work.validation_run_store`) is safe at any time, and is
required before installing a `bh` without the adapter. The manifests are complete without the
index, and an index left behind is brought up to date if the key is set again.
Design: [run-record store port](design/run-record-store-port.md); operator steps (opt in, rebuild,
roll back): [run-record index how-to](runbooks/run-record-index.md).

## `work.validation_remote` — advisory remote validation (opt-in) {#work-validation-remote}

Off by default. When enabled, a submit also asks a remote backend (GitHub-hosted runners) to run
the listed attest keys on the submitted tree. Results are **advisory**: they are stored as
advisory records and shown as warnings, and never satisfy, carry or refuse a gate. The section
sits beside `work.validation_broker` because `work.validation` is the merge-boundary mode
string. The wire contract (request file, artifact names, verdict JSON, collect document, job
plan) is `beadhive.modules.work.domain.remote_validation`, the backend port is
`beadhive.modules.work.contracts.remote_backend`, and the workflow's runner CLI is
`python -m beadhive.bootstrap.remote_validation`; the request, verdict and collect JSON Schemas
are [`docs/schemas/remote-validation-request-v1.schema.json`](schemas/remote-validation-request-v1.schema.json),
[`docs/schemas/advisory-verdict-v1.schema.json`](schemas/advisory-verdict-v1.schema.json) and
[`docs/schemas/remote-validation-collect-v1.schema.json`](schemas/remote-validation-collect-v1.schema.json).
A key split into more than one shard also runs one `collect` job, which counts the key's tests
once; unless the shards are exactly `1..N`, none is missing and their JUnit test counts add up
to that count, every shard of the key is recorded as `error`.

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.validation_remote.enabled` | `false` | bool, per hive or global | Opt in. An enabled effective section without `repository` or `keys`, or with a `shards` entry for a key not in `keys`, starts no run: submit prints one `⚠ advisory lane not started` warning naming the problem and still succeeds. Rollback: `false`. |
| `work.validation_remote.backend` | `gh-actions` | `gh-actions` | The remote backend. |
| `work.validation_remote.repository` | `""` | `owner/name` | Repository whose workflow runs the keys and receives the validate refs. |
| `work.validation_remote.keys` | `[]` | list of attest key names, no repeats | Keys to run remotely, in order. |
| `work.validation_remote.shards` | `{}` | map of key to `1`..`32` | Shards per key; an unlisted key runs unsharded (`1`). |
| `work.validation_remote.max_parallel` | `17` | `1`..`20` | Most remote jobs at once. GitHub Free allows 20 concurrent jobs for the whole account, shared with every other run; the default 17 is the full fan-out of spike `bh-dv4eo` Recommendation item 7 (15 key jobs plus the `collect` jobs of `stateful` and `integration`), leaving 3 slots free. A value above 20 is refused. |
| `work.validation_remote.ref_base` | `refs/heads/bh/validate/` (unset with a `ref_prefix` under the legacy `refs/heads/validate/`: that legacy base) | a branch namespace: starts with `refs/heads/`, ends with `/`, at least one segment, a valid ref name, never equal to, containing or under `refs/heads/main`, `refs/heads/wt/` or the hive's integration branch | The namespace every validate ref is pushed, force-updated and pruned under (bh-am7yv4). Fleet default with a per-hive override. Changing it means editing the push trigger of the repository's `validate.yml` to match (`branches: ["<base without refs/heads/>**"]`); `bh doctor` flags a hive whose workflow does not. The shape, `main` and `refs/heads/wt/` rules are refused at config load, layer by layer; the hive's own integration branch is checked on the merged config (`bh config validate`, `bh doctor`), and the lane refuses to push under a base that overlaps it. |
| `work.validation_remote.ref_prefix` | the effective `ref_base` | `ref_base` or a sub-prefix of it ending in `/` | Where validate refs are pushed. Checked on the merged config, so a hive may narrow a fleet `ref_base` with its own `ref_prefix`; a prefix outside the effective `ref_base` is flagged by `bh config validate` and refused by the lane. A config from before `ref_base` existed (`ref_prefix: refs/heads/validate/`, no `ref_base`) keeps the legacy base and keeps working. |
| `work.validation_remote.prune_after_days` | `7` | int, `1` or more | Days a validate ref is kept before it is pruned. |
| `work.validation_remote.prune_interval_hours` | `24` | int, `1` or more | Hours between the automatic prune that follows a successful submit push. One prune per host per interval, kept by the `prune.stamp` file in the hive's advisory runs directory; the stamp is written before the attempt, so a failing remote is retried next interval. A prune failure is a `⚠` warning and never fails the submit. |
| `work.validation_remote.git_timeout_seconds` | `60` | int, `1` or more | Seconds each git call of the lane (rev-parse, ls-remote, cat-file, ...) may take. |
| `work.validation_remote.push_timeout_seconds` | `300` | int, `1` or more | Seconds a git push or fetch of the lane may take (data moves, so it gets longer than a local call). |
| `work.validation_remote.gh_timeout_seconds` | `120` | int, `1` or more | Seconds each `gh` call (run list, run view, run download) may take. A timeout is a `⚠` warning and the run stays pending for the next poll; submit, show and finish still complete. |

Where the lane shows up (bh-8uqmq8; walkthrough in
[VALIDATION-PROFILES.md](VALIDATION-PROFILES.md#the-advisory-remote-lane-github-actions)):
`bh work submit` starts the run after the local keys pass and the gate opens, without waiting,
and records it in the hive's git-private `validation/advisory-runs/<bead>.json`; `bh work submit
--group` starts one run for the shared batch commit (its validate ref is named for the first
member) and records that run under every member; `bh work show`
polls it once and lists every key with the run URL; `bh work finish` prints the state of each
molecule bead and of the container tip and warns, naming the key and the run URL, on a red or
missing result, then proceeds. A push, poll or network failure is a warning, never a refusal.
With the section off, none of the three makes a remote call.

**Push rule.** The lane pushes only refs under the effective `ref_base` (default
`refs/heads/bh/validate/`): `<ref_prefix><bead>-<first 12 hex of the commit>`, by default
`refs/heads/bh/validate/<bead>-<first 12 hex of the commit>`, force-updated on resubmit, never
merged, never a pull request. A ref older than `prune_after_days` is deleted by
`remote_push.prune_validate_refs`, which submit runs after a successful push at most once per
`prune_interval_hours` per host (show and finish never prune); it deletes only refs under the
validate prefix. Every git and gh call is bounded by the timeout fields above. Every push and delete
goes through one choke point that refuses any computed ref outside the effective base before git
runs. A user who changes `ref_base` must edit their `validate.yml` push trigger to match: the
phase-1 trigger is static YAML, read by GitHub from the pushed tree.

The one exception is the migration from the old default `refs/heads/validate/`: for one
`prune_after_days` window after the first automatic prune on an upgraded host (the window is kept
by a `legacy-sweep.stamp` beside `prune.stamp`), that prune also deletes the legacy refs named
exactly `refs/heads/validate/<bead>-<12 hex>` whose tip is a lane wrapper commit, and nothing else
under the legacy base; then the sweep stops. Details:
[validation-routing-migration](runbooks/validation-routing-migration.md#the-validate-ref-base-bh-am7yv4).
The operator's standing push grant was worded for `refs/heads/validate/*` and must be restated for
the new base.

**Enabling it for one hive.** Put the section in the hive's own `work` override, so other hives
stay off. In `config.yaml` that is the hive's `managed_repos` entry (`ManagedRepoEntry.work`):

```yaml
managed_repos:
  - {provider: github, org: beadhive, repo: beadhive, prefix: bh,
     work: {validation_remote: {enabled: true, backend: gh-actions,
                                repository: beadhive/beadhive,
                                keys: [stateful, integration, root-composition, unit, docs, demos],
                                shards: {stateful: 4, integration: 8}}}}
```

On a fleet, write the same fields to the hive's `fleet.yaml` override instead:

```sh
bh config set hives.bh.work.validation_remote.repository beadhive/beadhive
bh config set hives.bh.work.validation_remote.keys '["unit", "stateful"]' --json
bh config set hives.bh.work.validation_remote.enabled true
bh config get work.validation_remote --hive bh      # the effective section
```

The hive's fields override the global `work.validation_remote` one by one, so a fleet default
may carry `repository` and a hive only `enabled` and `keys`. The repository needs the `validate`
workflow on its default branch and the operator's `git` and `gh` must be able to push and read
runs there. To turn the lane off, set `enabled: false`.

Guidance from spike `bh-dv4eo` (Recommendation item 7, measured on GitHub-hosted runners): shard
`stateful` 4 and `integration` 8 (`stateful` 8 only when at least 4 more slots are free), and
list the remaining keys longest-first (`root-composition`, the small keys, `demos`). The job
matrix runs longest-first: keys with the most shards go first, then the rest in `keys` order,
then the `collect` jobs, so a `max_parallel` below the job count holds back the short jobs, not
the critical path.

## `work.validation_routing` and `work.validation_trust` — routed remote validation (opt-in) {#work-validation-routing}

Off by default; off is today's behaviour byte for byte. Routing places each attest key a gate
still has to run on a named backend (`local`, or `gh-actions`); trust decides what a remote
verdict counts for. Overview, definitions and known limits:
[VALIDATION-ROUTING.md](VALIDATION-ROUTING.md); runbooks in [docs/runbooks](runbooks/). Both keys
need readers on 0.49.0 or newer. They supersede [`work.validation_remote`](#work-validation-remote),
which keeps working; both enabled in one hive is refused
([migration](runbooks/validation-routing-migration.md)). Routing applies only under
`work.gate.model: keys`.

**Layering.** `work.validation_routing` is per hive or global; a hive's section merges over the
global one field by field, but a list **replaces** the lower layer's list whole, so `backends`
comes complete from the most specific layer that sets it. A host (`host.yaml`) may only set
`enabled: false` and `fnox_config`. `work.validation_trust` is read from the **global layer
only**: a per-hive or host value is refused, and a hive narrows trust by leaving the entry out of
its own `backends`.

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.validation_routing.enabled` | `false` | bool | Opt in. A host may only turn it off. Rollback: `false`. |
| `work.validation_routing.backends` | `[]` | list of entries (below), priority order | The first enabled entry that accepts a key, is healthy and has capacity takes it. A trailing `local` entry is the catch-all every gated key needs. Names are unique. |
| `work.validation_routing.advisory_shadow` | `true` | bool | Send an advisory copy of a gate key to the first remote entry the trust seam stopped. The gate never waits on it. |
| `work.validation_routing.retry_unknown` | `1` | `0`..`3` | Retries per key per gate of a pre-execution exit 75. |
| `work.validation_routing.health_ttl_s` | `60` | seconds, above 0 | How long a backend health probe is cached. |
| `work.validation_routing.unhealthy_after` | `3` | int, 1 or more | Consecutive exit-75 results from one remote entry before cooldown. |
| `work.validation_routing.cooldown_s` | `600` | seconds, above 0 | How long a remote entry stays unhealthy after the breaker trips. |
| `work.validation_routing.fnox_config` | `""` | absolute path | This host's fnox config, resolving `token_ref`. Host-local. A `token_ref` entry currently probes unhealthy: fnox resolution is not wired for routed entries yet. |

Each `backends` entry:

| Field | Default | Effect |
|---|---|---|
| `name` | required | `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. Trust and verdict provenance are keyed by it. Name a `candidate-ref` entry `gh-actions` (see the overview, known limit 1); a `main-with-input` entry can have any name. |
| `type` | required | `local` or `gh-actions`. |
| `enabled` | `true` | Skip the entry without deleting it. |
| `accepts.keys` | every key | Allow-list of attest key names; must exist in the hive's catalog; empty is refused. |
| `accepts.max_expected_s` / `accepts.unknown_duration` | absent / `skip` | Match only keys whose expected wall is at most this; `unknown_duration` sets how a key with no expected wall is treated. |
| `max_queued` (`local`) | absent | At capacity while the engine's queued count is at least this. |
| `repository` (`gh-actions`) | required | `owner/name` of the repository whose workflow runs the keys. |
| `dispatch` (`gh-actions`) | `candidate-ref` | `candidate-ref` (phase 1, push-triggered, advisory at every column) or `main-with-input` (phase 2, dispatched on the integration branch; the only shape that can count). |
| `workflow`, `workflow_name` (`gh-actions`) | `.github/workflows/validate.yml`, `validate` | A `main-with-input` entry at these defaults uses `validate-dispatch.yml` / `validate-dispatch`. |
| `shards` (`gh-actions`) | `{}` | Shards per key on this entry, `1`..`32`; with `accepts.keys` set, a sharded key must be in it. A key with more than one shard must be shardable: the candidate's `attest-<key>` recipe, expanded as the shard runner expands it (`just --dry-run`, into bare `just <recipe>` lines), has exactly one `scripts/pytest_with_report.py` line. Otherwise every routed gate is refused before any key runs, whether or not it runs that key. `bh config validate` and `bh doctor` (`validation_routing.problems`) report the same problem beforehand, checked against the justfile at the tip of the hive's integration branch; a host without the hive's checkout or `just` skips the check. |
| `max_parallel` (`gh-actions`) | `17` | `1`..`20`; enabled entries on one owner sum to at most 20. |
| `ref_base`, `ref_prefix`, `prune_after_days` (`gh-actions`) | `refs/heads/bh/validate/`, the entry's `ref_base`, `7` | As `work.validation_remote`, with the same `ref_base` rules and defaults. Gate requests are pushed under `ref_prefix` and advisory shadows under `<ref_prefix>shadow/`; two enabled entries on one repository must not share either, or the table is refused. A `candidate-ref` entry's `workflow` push trigger must cover its `ref_base` (`bh doctor` flags it). |
| `prune_interval_hours`, `git_timeout_seconds`, `push_timeout_seconds`, `gh_timeout_seconds` (`gh-actions`) | `24`, `60`, `300`, `120` | As `work.validation_remote`: hours between the entry's automatic prune at a routed gate; seconds each git call, each git push or fetch, and each `gh` call may take. |
| `dispatch_lookup_attempts`, `dispatch_lookup_delay_seconds` (`gh-actions`) | `40`, `3.0` | `1`..`200` reads and `0`..`60` seconds between them: the post-dispatch run lookup budget (about 2 minutes by default); a run never seen in it fails closed. |
| `queue_timeout` (`gh-actions`) | `60m` | Wall-clock budget, an int of seconds or `<int>[smh]`, for a found run still waiting in GitHub's queue (not started). It counts from the dispatch and is independent of the poll pacing (release-exact polls stay at most 15 s apart). A queued dispatched run still shows the workflow's name as its title; it is waited on, not refused as a foreign run. Past the budget the gate stops waiting, naming the run id and the elapsed time. At `release-exact` the run is left running and recorded for a later re-observe by run id (see [RELEASE-BUMP.md](RELEASE-BUMP.md)); elsewhere it is cancelled. |
| `runner_labels`, `timeout`, `token_ref` (`gh-actions`) | `[]`, `60m`, absent | Labels checked against the workflow's `runs-on`; run deadline, counted from when the run is first seen started (its queue time is `queue_timeout`'s); `fnox:<profile>/<KEY>`, never a literal secret. |

Each `work.validation_trust.<entry name>` (global layer only; one per routing entry name, `type`
equal to the routing entry's):

| Field | Default | Effect |
|---|---|---|
| `type` | required | `gh-actions`. `local` is refused: a local entry counts at every column with no trust entry. |
| `mode` | `off` | `off` (today's behaviour), `shadow` (verify and record, never count) or `accept` (may satisfy `accept_at`). Rollback: `off`. |
| `accept_at` | `[]` | Columns a verdict may satisfy: `submit`, `merge`, `finish`, `finish-exact` (the top-level epic finish onto the integration branch) and `release-exact` (the release preflight of main's tip, trust ADR Amendment RX); the last three are refused unless `submit` is also listed. `molecule`, `union` and `postland` are refused. `finish` (trust ADR Amendment PE.4) counts only for the merge of one bead onto the integration branch: a result for the merged tree is used, or the key is sent and waited for (`merge_wait_seconds`), holding the merge slot. No other gate at that column takes anything. Leave it out until the PE.5 bar is met. Naming it needs readers on 0.54.24 or newer: an older `bh` that reads `finish` stops with a `ConfigError` on almost every command, `bh config set` included: a value in a host config takes a hand edit to remove, a fleet value an upgraded publisher or host. |
| `shadow_at` | `[]` | Columns at which verdicts are verified and recorded but never count, under `shadow` or `accept`: a subset of the `accept_at` columns, disjoint from `accept_at`. Empty changes nothing. |
| `accept_keys` | `[]` | Keys whose verdicts may count. Empty counts none. |
| `share` | `false` | Step 1 of trust ADR Amendment PE: at `submit` and `merge` (into an epic branch) a verified result of this entry counts whatever gate recorded it, and carries to later code the impact receipt says the key is unaffected by. Counts only under `mode: accept`, with the column in `accept_at`. A red for the same tree and command wins. `finish` (but for the merge of one bead, with `finish` in `accept_at`) and release are unchanged. Removing it is the rollback. Needs readers on 0.54.24 or newer: an older `bh` refuses this key, and `bh config set --scope fleet` refuses to publish it while a reader it can see runs an older release ([live-reader preflight](#bh-config-set)). See [the trust ADR](design/remote-verdict-trust-adr.md). |
| `merge_wait_seconds` | `900` | With `finish` in `accept_at`: the longest the merge of one bead waits for this entry's remote run, counted from the dispatch (for a run sent ahead by `predispatch`, from when the merge starts waiting), before it cancels the run and runs the keys locally. 1 to 900, to leave room under the 30 minutes after which another host treats the merge slot as stale; the local run and a release-lane wait have no bound, so the cap does not guarantee that. Under 300, the time a dispatched run has to become visible, it can give up on a run that is not visible yet. Read nowhere else. Needs readers on 0.54.24 or newer. |
| `predispatch` | `false` | Step 2b of Amendment PE. After `bh work submit` passes, build the predicted merge tree (the bead tip onto the integration branch) and send the keys it has no proof of, without waiting; the send's `git` and `gh` calls share 30 seconds. The merge of that bead waits for a run of the tree it will write before it takes the slot, within the same `merge_wait_seconds`. Needs `finish` in `accept_at`, and the same leaf bead and local, unshared, validated merge. Only keys routed to an entry that has it are sent. Rollback: remove `predispatch`; to drop `finish` too, remove both together, since `predispatch` without `finish` in `accept_at` makes the whole trust section refuse. Needs readers on 0.54.24 or newer. |
| `release_push` | `false` | Step 2 of Amendment RX (RX.6), its own switch: `just release`'s push of the bump commit B with its tag may skip the local run of a key accepted at `release-exact` for B. Refused unless `mode: accept` lists `release-exact` in `accept_at`; every entry accepting `release-exact` must set it. Rollback: remove it. See [RELEASE-BUMP.md](RELEASE-BUMP.md). |
| `max_age` | global TTL | ISO-8601 duration; may only shorten the TTL. |
| `on_remote_red` | `local` | What a gate (`submit`, `merge`, `finish-exact`) does with a **decided** remote red of a key this entry accepts (trust ADR [Amendment RR](design/remote-verdict-trust-adr.md#amendment-rr-proposed-2026-12-22--the-remote-red-policy-on_remote_red), proposed): `local` (today's behaviour, byte for byte: the key reruns locally) or `fail` (the gate fails at once with the red's signed exit code, naming the remote run, its failing shards and up to 10 failing tests; no local run of the key; fail-fast stops the keys still waiting). A red is decided only when it passed every check a green needs except the outcome and the gate can see the whole signed shard set, every failure in it a test result: an `error`, `vacuous`, unfenced, unsigned or unverified result, an exit of 75, 124, 126, 127, 128 or more or a signal, any shard not fetched whole, a failure with no failing test case, a crashed xdist worker and any red of the leg-split key `rust` all rerun locally whatever the setting. Under `fail` the decided red's trust report (with `remote_red_policy: fail`) and its shard records are kept, and `bh doctor` counts it as `refused under fail` until a local run of the tree pairs with it. Never consulted at `release-exact`. `reproduce` is reserved and refused. Rollback: remove it or set `local`. Readers need 0.54.6 or newer. |
| `on_remote_red_keys` | `{}` | Per-key override of `on_remote_red`, attest-key name -> `local` \| `fail`; it wins over `on_remote_red` for that key only. `fail` on an entry that is not in `mode: accept` or accepts at none of `submit`, `merge`, `finish-exact`, an override for a key not in `accept_keys`, and `fail` for `rust` are inert (`bh doctor` notes them; never refused). List a key as `fail` only when its shadow row shows `disagree 0` over at least 100 agreeing pairs at each column the entry accepts it (RR.5); a validator digest whose workflow `LEG_KEYS` names a key this client does not treat as leg-split must not be allow-listed with that key under `fail`. Readers need 0.54.6 or newer. |
| `fence_mechanisms`, `fence_exempt_keys` | `[]` | Mechanisms that count as fenced; keys with no fenced leg. |
| `validator_digests` | `[]` | Allow-listed validator digests (64 lowercase hex). Empty refuses `accept` ([runbook](runbooks/validator-digest-allow-list.md)). |
| `pins.identity`, `pins.source_ref`, `pins.repository_id`, `pins.trusted_root_sha256`, `pins.trigger` | unset, unset, unset, unset, `workflow_dispatch` | The verifier's exact pins. Every one is required to verify. The trusted root is the file `<bh home>/validation/trusted-roots/<sha256>.jsonl`, installed by the operator. |
| `pins.seed_identity` | `""` | The seed workflow's certificate identity (trust ADR Amendment LC, LC.1): `https://github.com/<owner>/<repo>/.github/workflows/validate-seed.yml@refs/heads/main`, the signer of the rust compile cache's seed manifests ([runbook](runbooks/validate-seed.md)). Refused when equal to `identity`, or unless it names exactly one ref, `refs/heads/main`. When set together with `trusted_root_sha256`, dispatches send both to the workflow, whose rust legs then restore only a verified seed and record `restore-verified`, which the `cache` check counts (LC.2, LC.3). Empty: the legs never restore a seed and only cache `none` qualifies; removing it is the LC.5 rollback. Fleet-owned: the operator publishes it. |

`bh doctor` shows each hive's effective table, every inert note and the shadow agreement report
(`validation_routing` in `bh doctor --json`).

### `release.preflight_defers_to_push` — the bump preflight under step 2 (host) {#release-preflight-defers-to-push}

| Key | Default | Effect |
|---|---|---|
| `release.preflight_defers_to_push` | `false` | HOST-only (bh-er64ua). `true` lets `bh release preflight` (inside `just bump`) pass without a release proof of R, main's tip, when the hive's config accepts `release-exact` and turns on `release_push` (step 2, above). `just release` then proves every release key of B before the push, and refuses with nothing pushed if one is left without proof. The preflight says which path it took (`→ R <sha> not proven: ...`). Only release keys of R without any proof are deferred; the catalog drift and always-run checks still run at R. A key with a local current verdict at R that is not green, a disabled catalog key (any read with no per-key lines), and a failing drift or always-run check still refuse. With `release_push` off, `release-exact` not accepted, or a commit that is not main's tip, the preflight refuses as it does with the key off. |

The key belongs to the host partition: set it with `bh config set
release.preflight_defers_to_push true --scope host`. `--scope fleet` is refused for it, and the SQL
fleet document refuses any host-only value. It is read from the host config document only: a value
written into `fleet.yaml` by hand, and a per-hive `release` override (`managed_repos[].release`),
are ignored. The installed `bh` that `just bump` runs
(`BH_EXEC`) must include this change before the key is set: an older `bh` refuses the unknown key
when it loads the host config. The step-2 `just bump` then `just release` path, the failure and
recover path, and why trust rules R1 and R2 still hold are in
[RELEASE-BUMP.md](RELEASE-BUMP.md#step-2-without-rs-proof-just-bump-then-just-release-bh-er64ua).

### `release.local_confirm_keys` — the local confirm before the release push (host) {#release-local-confirm-keys}

| Key | Default | Meaning |
|---|---|---|
| `release.local_confirm_keys` | `[]` | HOST-only (bh-wzlj6i). Attest keys `just release` runs on this host, on the bump commit B, before the push. A local green for B's tree and command is reused; every other key executes here, never carried and never from a remote result. A red, an unfinished run or a name that is not an enabled attest key refuses the release with nothing pushed. Empty runs nothing and prints nothing. See [RELEASE-BUMP.md](RELEASE-BUMP.md#local-confirm). |

Set it in this host's own config document: `bh config set release.local_confirm_keys
'["stateful", "root-composition", "rust"]' --json --scope host`. `--scope fleet` is refused.

An older `bh` does not know the key and may reject the host document. Set it only when every
installed `bh` on this host and every open worktree knows it, and remove it before a rollback.

### `release.lane` — the release lane (host) {#release-lane}

| Key | Default | Effect |
|---|---|---|
| `release.lane` | `true` | HOST-only (bh-7yqvzp). While a release is in flight on this frame, from the moment `just bump` dispatches the bump commit B's `release-exact` run until the release push ends, every other remote validation dispatch from this frame (a molecule finish, a check routed remote, an advisory shadow) waits at admission and goes, in arrival order, when the lane clears. It is not run locally instead and not dropped. The release's own runs are never held: any gate of B itself (its `release-exact` run, or its own local release gate `bh release attest` routing a key or an advisory shadow remote) goes at once. `false` takes no lane and holds nothing, as before. |
| `release.lane_max_hold_seconds` | `14400` | HOST-only. The longest the lane is held for a release that is neither pushed nor abandoned; past it the lane's keeper ends it, and any reader treats a lane taken longer ago than this as stale even if its owner pid is alive (a reused pid). `0` means no bound. |

Why: a gate run on GitHub Actions fans out to about the account's concurrent-job limit, so a run
dispatched beside B's run delays it (measured 2026-12-21: the last shard of a validate-dispatch run
started a median 8.3 min after the run was created, worst 49 min; B's run alone needs under 2 min).

A held dispatch prints `⏸ waiting for the release lane: release <sha> (pid <n>) ...` and, once
admitted, how long it waited; the run manifests that gate then begins carry
`release_lane: {release, waited_seconds}`. A gate running under a host slot gives the slot back
while it waits. The lane lives in `<bh home>/state/release-lane.json`, owned by a keeper process
`just bump` starts (`scripts/release_lane.py keep`, logged beside B's run log); `just bump` writes the
lane naming the keeper, and the keeper only adopts that marker and never writes one, so a lane ended
before the keeper starts stays ended (the keeper exits within a minute). The push line of
`just release` ends it whether the push succeeds or fails; a refused step-2 push and
`bh release recover --apply` end it too, and `scripts/release_lane.py end` ends it by hand (abandon).
A lane whose keeper is gone is stale: the next reader clears it, says so, and does not honour it.
`scripts/release_lane.py status` shows the lane. Set the keys with `--scope host`; `--scope fleet`
is refused, and a value in `fleet.yaml` or a per-hive `release` override is ignored.

## `work.state_pull` — whether claim may skip its state pull {#work-state-pull}

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.state_pull` | `auto` | `auto`, `always`; per hive or global | `bh work claim`, `resume` and `next` start with `bd dolt pull` of the hive's bead state. `auto` skips it, printing one line, only when it can bring nothing new. `always` pulls every time. Any other value reads as `always`. |
| `bh work claim --refresh` | off | flag, one call | Pulls for this call whatever `work.state_pull` and the pull record say. Use it after a restore or a push made outside `bh`. `resume` and `next` do not take it: they follow `work.state_pull`, so set `always` where they must pull. |
| `work.state_pull_hq_timeout` | `5` | seconds above 0; per hive or global | The longest `auto` waits, in total, for HQ to show the hive's lease. Past it the claim pulls. |

**The pull is a refresh, not a lock.** It never made a claim exclusive: a failed pull only warns,
and nothing stops another host claiming between the pull and the claim. Exclusivity comes from
`bd update --claim`, which is atomic inside one database. So two frames of an `open` hive can
still claim one bead, whatever this key says.

`auto` skips only when every one of these is proven on the call, and pulls otherwise:

1. the hive is single-writer (effective `hive.write_policy` is not `open`) and the checkout does
   not forward;
2. the local `bh_writer` (the in-data writer fence) names this frame;
3. the HQ lease, read over the network on this call, names this frame at that epoch and is the
   same record the last pull saw. The local fence alone cannot show that another frame took the
   hive over: its bump reaches this store only through a pull. Every adopt moves the HQ record
   first;
4. a pull succeeded on this store for that `bh_writer` row and HQ record, from the `origin`
   remote it names now, and local `main` still contains the record's head. A pull sets that head,
   and every successful state push moves it to what was sent, so a store put back to any point
   before the last push does not contain it;
5. no push of the store is in flight or was interrupted;
6. the host has not rebooted since that pull, and local `main` contains the `origin/main`
   tracking ref. The boot id is read on Linux and macOS; where it cannot be read, every claim
   pulls.

So the first claim after becoming the writer pulls, as does the first after a failed or crashed
pull, a failed state push, `bh bd dolt push`, a push by the writer fence, a restore by `bh`, or a
changed remote URL. A hive with no writer fence, a replica, a forwarded checkout and an HQ that
does not answer within `work.state_pull_hq_timeout` all pull as before. The record of the last
successful pull is `<bh home>/run/state-pull/<store>.json`; deleting it only costs one pull. It
names the remote with credentials masked.

**Two people can still hold one bead** in the cases no check on the host can see: a restore that
puts the record back along with the store without rebooting the host (a memory snapshot, a data
volume or filesystem snapshot rolled back without a reboot, or copying both the bd data and the
bh home back), or a raw `bd dolt push` (outside `bh`) followed by a restore that bypasses `bh`
and puts the old `origin/main` tracking ref back too. In those cases, claiming without first
deleting `<bh home>/run/state-pull/` can lead to two people holding one bead, and
`bd update --claim` does not prevent it, because it is atomic only inside this host's database.
After such a restore, claim with `--refresh` for the next claim in each hive (it refreshes only
that hive's record), delete that directory, which covers them all, or set
`work.state_pull: always`. A disk restore that reboots the host needs no step: the boot id no
longer matches.

During an HQ outage each claim waits for the limit and then pulls.

The HQ read costs about 1.6 s on a signed hive-lease SQL HQ (measured 2026-12-25), against about
14 s for the pull of a large store on an S3 remote. There is no cheaper check of the remote head
for every remote type: `git ls-remote <url> refs/dolt/data` answers for a git remote, but Dolt
offers none for S3.

To force one pull, delete that record file. Rollback: `always`. A release before 0.54.14 rejects a
fleet document that carries either key.

## `work.state_push` — where assign and submit push bead state {#work-state-push}

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.state_push` | `sync` | `sync`, `background`; per hive or global | `bh work assign` and `bh work submit` end with a best-effort push of the hive's bead state to its Dolt remote. `sync` runs it inline: the verb waits and prints `⚠ state push failed` on failure. `background` runs `bd dolt commit` inline (about a second), then starts a detached child for `bd dolt push` alone and returns. The child takes the same push path and appends its outcome to `<bh home>/logs/state-push.log`. Children for the same store coalesce: at most one pushes while one more waits, so a burst of verbs costs at most two pushes. In either mode every push through `Engine.push_state`, inline or not, waits for one per-store lock (keyed by the shared-server data directory and database, not the clone) and appends its outcome to the same log. The lock files live under `$BH_HOME/run/state-push`, so the exclusion holds only among processes that share one `BH_HOME`; the fence_data data mover's own pushes (cut-over C5, rollback R4, writer adopt, the orphan divert, the open-policy frame publish) and the store-pushing `bh bd` passthroughs (`dolt push`, `federation sync`, `sql` with `DOLT_PUSH`) take the same lock but write no log line; a `bd dolt push` run outside bh takes none (see [BEADS-SYNC.md](BEADS-SYNC.md)). If the child cannot start, the verb prints `⚠ background state push could not start` and pushes inline. Suits single-host or forwarded hives: another host sees the change only after the push lands, so a claim from another host right after an assign may not see the assignment for 5 to 10 minutes. Rollback: `sync`. |

Why it matters: `bd dolt push` runs `dolt fsck` over the whole local store before it transfers
anything, so each push costs CPU in proportion to the store, not to the change. On the
factory's `bh` store (about 4 GB, December 2026) that is about 5 minutes of one core per push,
which was almost all of a 5-minute `bh work assign` (bh-ez4hp4).

In `background` mode a failed push no longer prints in the verb; read the log. The next
assign or submit pushes every commit still pending, so waiting is the safe retry. To push the
bead data by hand, run `BH_BD_PASS_ENABLED=1 bh bd dolt push` from the hive's main clone (the
bd passthrough is off by default; raise `BEADS_FSCK_TIMEOUT` if the scan times out). It moves
Dolt data only, but it is gated on this
frame holding the hive lease and passing the writer fence, and can refuse there (bh-yfmxj6).
Do not use `bh hive sync remotes <hive> --push` for this: it also pushes git code branches,
including a `main` that is being held unpushed (bh-1upygq).

## `work.integration.mode` — shared integration for open hives {#work-integration-mode}

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.integration.mode` | `local` | `local`, `shared`; per hive (`managed_repos[].work.integration.mode`) or fleet | Who executes and publishes a hive's git integration ([trust-profiles ADR, amendment 2026-12-05](design/hq-trust-profiles-and-capabilities-adr.md#amendment-2026-12-05-shared-integration-for-open-hives)). `local` keeps today's behaviour: under the `open` [write policy](HQ.md#write-policies) a frame that is not the hive's writer holds `author` and `claim` only. `shared`, honoured only when the hive's effective write policy is `open`, adds `execute` and `publish`: a non-writer frame's `bh work next`, `loop`, `submit`, `merge` and `finish` pass the guard (`bh work check` asks no capability), and for every capability the frame holds the guard and its in-process rechecks (including minting a claim's fencing token, under the writer's lease epoch) ask only the frame's eligibility, never a hive lease held by another frame; a hive with no lease at all still refuses. `publish` off the writer covers only the git verbs `submit`, `merge` and `finish`, granted only to those verbs' own publish check: a direct `bd dolt push` and the intake outbox stay with the writer, so a merge off the writer drafts no intake merge milestone (no `delivery:merged`, no outbox record; the merge itself still lands), `push_state` publishes only to `refs/dolt/frame/<id>`, and the in-data fence on Dolt `main` is untouched. Each such command prints the readiness warning once, naming the accepted merge risk, and counts the event; `hive.readiness_warning: off` silences the console line only. Under any other policy `shared` is **inert**: it changes no decision, and `bh doctor` and `bh hq why <hive>` say so. Rollback: `local`. |

Opting in accepts a merge risk: textual and semantic conflicts, lost push races and double
claims between frames. Nothing prevents them; validation, the secret scan and the lease on the
push catch what would break the integration branch, and the warnings and reports make the rest
visible. Keep concurrent beads on separate modules with `path:` and `component:` labels (the
claim-time overlap warning maps them to modules through the module inventory, built in process
from the main clone and cached under `.bh/generated/`). The operator guide and the rollout
runbook, with rollback and how to read the double-claim counts after a week, are in
[MULTI-WRITER.md](MULTI-WRITER.md). The keys that go with the mode are
`work.integration.max_retries` (below), `work.integration_branch` (default `main`),
`work.push_remote` (default `origin`; `upstream` is refused in shared mode) and, for review,
[`work.beads.route`](#work-beads).

**Resolution**, as for `hive.write_policy`: the hive's own `managed_repos[].work.integration.mode`,
else the fleet default `work.integration.mode`, honoured as-is when the fleet runs `trusted`
authority and otherwise only able to tighten (`shared` -> `local`). A `work.integration.mode` in
the host's own `host.yaml` may only tighten again: `local` there turns a `shared` hive back to
`local` on that host, and `shared` there over a `local` fleet is refused and named in `bh doctor`.

`bh doctor` prints the effective mode under each hive in the write-policy section, with `inert`
when the policy is not `open` and, while it is active, the merge-risk warnings counted over
`hive.readiness_window`. `bh hq why <hive> --capability execute|publish` decides a non-writer's
`execute` and `publish` in the write-policy layer when the mode is active, and carries the mode
as `detail.integration_mode`.

### A staging integration branch {#work-integration-staging}

`work.integration_branch` (default `main`) may name a **staging** branch that is not always green,
for a hive in shared mode. Frames then fetch, merge, validate and push that branch exactly as
they would `main`, and `main` is never pushed by a land. `main` moves only by an explicit
fast-forward promotion of a staging tip that has a green attestation:

```sh
just promote-staging [hive]      # scripts/promote-staging.py
```

The promotion fetches `<remote>/<integration_branch>` and `<remote>/main`, refuses unless `main`
is an ancestor of the staging tip (a fast-forward), refuses unless that exact tree has a green
attestation (the same lookup the main-push gate and the release pre-flight use,
`prepush.check_push_main`), then pushes `<tip>:main` with a lease on the fetched `main` and no
force. With the key unset (or set to `main`) nothing changes and the promotion has nothing to do.
It is a script, not a `bh work` verb, so it adds no operation to the wire catalog.

### Bead writes off the writer {#work-integration-shared-bead-writes}

Under plain `open` a non-writer's bd writes are limited to comments, labels, notes, status,
dependencies, claims and close. While the mode is active the same frame may also make the
review lifecycle's gate and linkage writes (bh-vx6qni.4), and only those:

| Operation | bd write | Written by |
|---|---|---|
| review-gate create | `bd gate create --blocks <bead>` with the review reason `bh:review <sha>` | `bh work submit` |
| gate resolve | `bd gate resolve <gate>` | `bh work approve`, `bounce`, a resubmit superseding its old gate |
| commit linkage | `bd update <bead> --set-metadata git.commits=<json>`, no other key or field | `bh work submit`, `merge` |

Each lands on the frame's own replica and is published only to `refs/dolt/frame/<id>`, with the
readiness warning (naming the accepted merge risk) once per command and a counted event, like the
other `open` writes. They are allowed only while another frame holds the hive: a missing or
released lease refuses, as for the guard. A review gate is a top-level bead, so it needs bd's hash
ids: on a hive whose `issue_id_mode` is `counter` (or unreadable) the gate is refused (bh-xwy5x).
Everything else stays refused off the writer: any other metadata key or update field, a gate that
is not a review gate, top-level create, and child create (until gastownhall/beads#4796).

`bd set-state` stays refused too: it records each change as a child event bead (`<bead>.N`). So
on such a frame `bh work submit`, `approve` and `bounce` record review state without it, as a
`review:*` label swap plus a bead comment carrying the event (`bh:state-event review=<value>`,
then the reason, sha, actor and time). Both writes are plain `open` operations. `bh work resume`
and `bd state` read the label; `bh work next` and the flow metrics read the comment events as
well as the event beads. A writer frame, and every other mode, keeps `bd set-state`. (`approve`
and `bounce` also open a Beads API session, which a frame has only while its `bh host beads`
service runs; see [BEADS-SERVICE.md](BEADS-SERVICE.md).)

`bd gate list` and `bd gate show` are reads, allowed on any host; `bd gate check` stays a write.
They let a non-writer's claim and merge see an intake-hold gate, and let a resubmit supersede its
previous review gate, leaving exactly one open. A submit refused after its review gate opened
resolves that gate again and says what it wrote; commit linkage is recorded only after the
review state.

The writer's frame-ref merge takes these rows. Gates arrive as new rows under their own hash ids.
When a frame and `main` changed different cells of one bead (the frame linked commits, the writer
re-prioritised it), the merge takes the frame's cells and keeps `main`'s; the outcome lists the
bead under `cell_merged`. Only the bookkeeping cells every write moves (`updated_at`, `row_lock`)
may differ on both sides; the later `updated_at` is kept. The same cell changed on both sides is a
real conflict: the frame ref is held and reported, and nothing is forced.

### The shared land {#work-integration-shared-land}

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.integration.max_retries` | `3` | integer `>= 0`; per hive or fleet | How many times a shared land retries after losing the push race (another frame pushed the integration branch first). `0` gives up at the first lost race. |

While the mode is active, `bh work merge <id>` and `bh work finish <epic>` land onto the
integration branch (`work.integration_branch`, default `main`) by publishing it; a land into a
molecule container stays local. For each land, holding the local merge slot:

1. Fetch `<remote>/<integration_branch>` with an explicit refspec, where the remote is
   `work.push_remote` (default `origin`), and fast-forward the local branch to it. The land
   refuses, and nothing lands, when the fetch fails or the local branch has commits the remote
   does not have (when those are only unpublished `chore(merge): bead|molecule <id>` bubbles, the
   message says how to drop them). `work.push_remote: upstream` is refused: shared integration
   fetches from and pushes to the same remote, and `upstream` is pull-only. The land guards
   (history budget, already-landed check, epic audit) measure against that fetched tip.
2. Merge `--no-ff` onto the fetched tip, with the same rebase-retry and conflict handling as a
   local land. A textual conflict bounces the bead (or epic) to `review=changes-requested`
   naming the conflicting paths, and pushes nothing.
3. Validate exactly as a local land does under `work.validation`
   ([validation modes](WORK.md#validation-modes--keeping-the-integration-branch-green)): a
   bead's combined tip under `relaxed` and `conservative`, a molecule's post-land run under
   `conservative` or when the tip moved. A red result resets the unpushed merge and bounces the
   bead; the epic stays open. A validation refused before it starts resets the merge too, and the
   bead stays approved.
4. Run the secret scan (`bh.pairing.secret_scan.*`) over the new commits. A finding refuses the
   push. So does a missing scanner: when `bh.pairing.secret_scan.command` is not installed,
   every shared land is refused (nothing pushed) until you install it or set
   `bh.pairing.secret_scan.enabled=false`.
5. Push with `--force-with-lease=refs/heads/<branch>:<fetched sha>` and read git's per-ref
   status. A lost race resets the unpushed merge, refetches, re-merges and revalidates (a moved
   target misses the validation ledger and runs in full), up to `max_retries` times. A
   receiving-side ref-transaction loss (`cannot lock ref ... but expected`, `failed to update
   ref`) counts as a lost race too. Any other refusal stops at once. A push with no per-ref
   verdict (the remote was unreachable mid-push) has an unknown outcome: the bead stays
   unclosed, and re-running the verb reconciles it, recording the land if the merge did reach
   the remote.

Only the local, unpushed merge is ever reset, and only while nothing else was committed on the local
branch or edited in its clone meanwhile (then it stays, and the message says so); a pushed tip is
never rewritten and nothing is force-pushed. The bead is closed (and its commit linkage written)
only after the push is confirmed, so a refused or exhausted land leaves it approved and unlanded
with a message saying why; re-run the same verb. With the pairing backup on, the backup is still
pushed before that state. `bh work merge --group` onto the integration branch is refused in shared
mode; land a batch through its molecule container instead.

**Measuring verbs.** In shared mode a bead that forks from the integration branch itself is
measured against the remote-tracking `origin/<branch>`, not local `<branch>`, which lags when
other frames push: the submit history budget, the selective-validation base (the bead's fork
point), `bh work show`, `bh work refine`, the claim preview and the stale-child re-point. Read
verbs never fetch (the shared claim already did) and fall back to local `<branch>` with a
one-line warning if the ref is absent. `bh work submit` fetches first; if the fetch fails it
keeps the existing ref with a note, and if the ref is absent it refuses and prints the
`git fetch` that fixes it. Local mode is unchanged.

## `work.runtime` — what wakes the lifecycle

| Key | Default | Values | Meaning |
|---|---|---|---|
| `work.runtime` | `local` | `claude`, `local`, `temporal`, or any name a plugin registered | Selects the runtime from the name-keyed registry, per hive (`managed_repos[].work.runtime`) or for the host. Config load checks only that the name is well-formed (letters, digits, `_`, `.`, `-`, starting alphanumeric); it does not consult the registry, so a hive that names a plugin runtime still loads on a host without the package. The registry check runs where the value is used: `bh work loop`, `bh config set`, `bh config validate`, `bh hive ready` and `bh doctor`. It loads the `beadhive.runtimes` entry point of that name, and only that one, then rejects an unregistered name listing the registered ones. |

A plugin runtime becomes selectable by calling `register_runtime` or by declaring a
`beadhive.runtimes` entry point named after the runtime. A foreground `bh role` always runs
locally, whatever this key says; only what `bh work loop` dispatches goes through the runtime.

The published config schema (contract v1 line) still lists only the built-in runtimes for
`work.runtime`, and its description of the key is stale: it says the registry is checked when the
config loads. An external validator of that schema rejects a plugin name such as `gascity` until
the next contract major (bh-esnpc). That is a next-major item, not a blocker: `bh` itself accepts
the name. See the [runtime integration guide](RUNTIME-INTEGRATION.md) and
[Runtime tiers](WORK.md#runtime-tiers--workruntime).

## `work.dispatch` — collapsed dispatch

`work.dispatch.*` tunes how the root dispatcher dispatches a ready epic's beads: the default
**fanout** (one bead → one developer sub-agent → one worktree, parallel wall-time) or a
**collapsed** run (every ready bead worked sequentially by ONE collapsed `dispatcher @ batch` seat
in one shared `wt/batch/<epic>` worktree, merged once). Each key resolves per-hive
`entry.work.dispatch.<key>` > global `work.dispatch.<key>` > default (the `config.dispatch_*`
accessors in `src/beadhive/config.py`). Every value is **advisory** — dispatch config decides
grouping and seat only; it never claims or merges anything.

| Key | Default | Values | Effect |
|---|---|---|---|
| `work.dispatch.mode` | `fanout` | `fanout` \| `collapsed` \| `auto` | How to dispatch a ready epic; unknown values fall back to `fanout`. |
| `work.dispatch.max_depth` | `2` | `0` \| `1` \| `2` | How deep sub-agent dispatch may nest; out-of-range clamps to `2`. |
| `work.dispatch.max_beads_per_session` | `8` | int | Cap on beads a single collapsed session holds before it splits into chunked sessions. |
| `work.dispatch.auto_budget` | `8` | int | `size:`-weighted budget `auto` mode may absorb before it prefers fanout. |
| `work.dispatch.review_mode` | `self` | `self` \| `fresh` | Who resolves a dispatched bead's review gate (see below). |
| `work.dispatch.loop` | `bh` | `bh` \| `gc` | Who owns the dispatcher loop for the hive (see [below](#workdispatchloop--who-owns-the-dispatcher-loop)). Unknown values fall back to `bh`. |
| `work.dispatch.poll_interval` | `5.0` | float (s) | `local` tier: seconds between poll passes. Gate latency is bounded by this. |
| `work.dispatch.max_concurrency` | `2` | int ≥ 1 | `local` tier: seat processes in flight at once. In-process; resets on restart. Below 1 **clamps to 1** — there is no "unlimited" spelling. |
| `work.dispatch.max_run_seconds` | `1800.0` | float (s), `0` = off | `local` tier: per-run wall-time cap; an over-running seat is cancelled through the CANCEL ladder. `0` is the one "off" sentinel in this section. |
| `work.dispatch.terminate_grace` | `5.0` | float (s) | `local` tier: gap between the reaper's group SIGTERM and its group SIGKILL. |
| `work.dispatch.envelope_grace` | `3.0` | float (s) | `local` tier: how long the loop holds the child's stdout pipe waiting for the priced envelope **before** reaping. |
| `work.dispatch.seat_command` | `bh-{role}` | string | `local` tier: the seat binary template (shell-split, `{role}` substituted). The beadhive package installs no `bh-<role>` program: seat programs are built by `beadhive/baml-harness`. `bh work loop` refuses before any claim when the first word does not resolve on the seat's `PATH` (or as an absolute path) for a role, and `bh hive ready` warns. A path relative to the bead worktree is judged only at launch. |
| `work.dispatch.seat_bundle` | the bundle bh ships | path, or `-` | `local` tier: the seat's tool roster + permission mode, passed as `--bundle`. Unset resolves to `assets/seat-bundle.json`; `-` passes none, which leaves the seat **default-closed** (`plan` posture, every Bash call refused) and unable to complete a write action. A `--bundle` already present in `seat_command` wins. |

**The `local` runtime keys** (`bh work loop`, bh-c6dk.5) sit here rather than in a parallel
section because they are dispatch policy. All of them are **in-process and volatile by design**:
they describe *this loop process's* own children, so a restart resets them
([loop-ownership-and-execution-memory-adr.md](design/loop-ownership-and-execution-memory-adr.md)
Decision 2). A rolling token budget is deliberately NOT among them — it cannot live in beads and
v1 does not build it (deferred to `bh-3yoh`).

- **`mode`** — `collapsed` always collapses a ready epic into one collapsed `dispatcher @ batch` `Task`;
  `fanout` (the default) leaves the per-bead / per-group developer fan-out **unchanged**;
  `auto` decides per epic via `schedule.auto_should_collapse`. **Note:** `collapsed` mode
  requires the epic to be fully un-batched (no existing `batch:` labels on any child). A
  partially planner-batched epic will fail loudly during claim with "members span multiple
  batch groups" rather than silently mixing batch groups.
- **`max_depth`** — picks the collapsed seat and whether it has an escape valve: `0` (current
  session does the work, no `Task` — only coherent for a human on the developer seat), `1`
  (collapsed `dispatcher @ batch`, no `Task`, hard ceiling), `2` (adds `sub-dispatch:1`, the
  single-bead escape valve). See [AGF.md — Delegation depth spectrum](AGF.md#delegation-depth-spectrum--how-far-dispatch-nests).
- **`auto_budget`** — `auto` mode sums each candidate bead's `size:<xs..xl>` ordinal weight
  (`xs=1`, `s=2`, `m=3`, `l=4`, `xl=5`; an unlabeled or unrecognized size counts as `m`) and
  collapses the epic only when that total stays within budget **and** the set is single model
  tier / single review gate. Over budget or mixed ⇒ fanout.

### `work.dispatch.loop` — who owns the dispatcher loop

`work.dispatch.loop: bh | gc` (default `bh`, per-hive overridable like every `work.dispatch.*`
key) **declares** which loop runs a hive's dispatch. Sharing a beads store with Gas City is not
unsafe in itself; two loops each assuming they own the same concern is, so the fix is a declared
owner — see [Decision 7 of the Gas City runtime seam ADR](design/gas-city-runtime-seam-adr.md#7-the-hive-declares-which-loop-it-runs-and-bh-says-what-it-is-not-managing).
Unset, blank or unknown values mean `bh`, and behavior is then unchanged.

With `loop: gc`, bh stands down from the loop-owning concerns, through ONE predicate (hive
`loop: gc` **or** a member labeled `dispatch-owner:gc`, the molecule-scoped form of the same
declaration):

- **Status.** `bh host dispatch status` reports state `delegated` — "delegated (loop: gc) — bh not
  managing dispatch, lease, or reclaim" — never `not_enabled` or `running_*`.
- **Refusals, naming gc as the owner:** `bh host dispatch enable` (service install/start/lease),
  `bh host dispatch run`, `bh work loop` and `bh work next` exit non-zero before taking a lease or
  running a pass. A dispatch pass that is already running idles: no lease renewal, no reclaim, no
  pick, no spawn.
- **Members.** A `dispatch-owner:gc` member is skipped by the picker (epics), by `bh work next`'s
  CLI and `--epic` routes, and excluded from the loop's reclaim.
- **Unchanged.** Lifecycle verbs — `bh work claim`, `submit`, `review`, `merge`, and gate
  resolution — work exactly as before, and the gate sweep stays bh's.

### Planner hints vs. operator override — precedence

The planner authors **advisory** labels on beads (`size:`, `batch:`, `model:`, `gate:`). `model:`
is an optional open `<provider>/<model-name>` preference; the authoritative portable capability
route is the single closed `complexity:SIMPLE|MEDIUM|COMPLEX|REASONING` label compiled onto each
work bead. These
are consulted **only by `auto`** — as the cost signal (`size:` weights vs. `auto_budget`) and
the single-model-preference / single-gate guards. They are estimates, never a command.

An explicit operator `work.dispatch.mode` of `fanout` or `collapsed` **always wins**, regardless
of what the planner estimated:

- `mode: collapsed` collapses the epic even if the planner's `size:` weights would blow past
  `auto_budget` — the operator is vouching for cohesion in place of the algorithm
  (`plan_schedule(..., force_single_group=True)` bypasses the cohesion/size/model/gate guards).
- `mode: fanout` (the default) fans out even where `auto` would have collapsed — the planner's
  hints don't force a collapse the operator didn't ask for.

Only when `mode: auto` is set do the planner's hints actually steer the collapse decision.

### `review_mode` — who resolves the review gate

`work.dispatch.review_mode` (accessor `config.dispatch_review_mode`, default **`self`**) decides
who resolves a collapsed bead's review gate. Two modes ship:

- **`self`** (default) — the collapsed `dispatcher @ batch` seat is its own review authority and self-resolves
  each bead's gate in the same collapsed session (no second `Task`). This is legitimate because
  the collapsed session runs under a live human watching it. **Note (bh-e5kv):** `bh work approve`'s
  reviewer cross-seat policy (`work.dispatch.reviewer_cross_seat`) now defaults to `hard`, which
  BLOCKS that same-seat self-resolve unless a human distinct from the bead's author runs `approve`,
  or the policy is explicitly set to `advise` for a rig that knowingly relies on the live-human-
  watching assumption above — see [roles-rbac-matrix.md §3](design/roles-rbac-matrix.md#3-seat-vs-session-rbac-nuance).
- **`fresh`** — a separate reviewer `Task` with independent, fresh context resolves each bead's
  gate. Spawning that `Task` requires **depth 2** (`sub-dispatch:1`); depth 1 holds no
  `Task`, so a depth-1 + `fresh` pairing is a dispatcher misconfiguration to surface, not
  silently self-review.

**`paired` is deliberately NOT implemented.** It was scoped as a third mode (two seats sign off,
via a resumable reviewer session), but the fekf.10 spike
([docs/spikes/fekf-10-resumable-agent.md](spikes/fekf-10-resumable-agent.md)) concluded **NO-GO**
— no resumable-sub-agent mechanism is wired for Beadflow seats — and the implementation bead was
closed as not-planned. Selecting `review_mode: paired` does **not** silently no-op:
`config.dispatch_review_mode` normalizes it to `fresh` and emits a `review_mode_paired_fallback`
warning through the log pipeline, so the bead still gets an independent reviewer instead of an
unreviewed gate. Do not rely on `paired` as a working mode.

```sh
bh config set work.dispatch.mode collapsed        # force-collapse ready epics
bh config set work.dispatch.max_depth 1           # collapsed seat with no escape valve
bh config set work.dispatch.auto_budget 12        # let auto absorb a bigger epic
bh config set work.dispatch.review_mode fresh     # independent reviewer per bead (depth 2)
```

The dispatcher seat reads these keys; the collapsed variants it dispatches are
`dispatcher @ batch` (depth 1) and `dispatcher @ batch` + `sub-dispatch:1` (depth 2).

## Dolt/bd trigger canary version ranges {#fence-canary-ranges}

The hive write guard's shape depends on Dolt and bd trigger behaviour (ADR condition 9). The
canary (`just fence-canary`) is proved against a **range** of each tool, not an exact version. Both
are test-harness settings read from the process environment; they are not `config.yaml` keys.
Neither range says which versions are supported; for Dolt, see
[Supported Dolt version](DOLT.md#supported-dolt-version).

| Env var | Default | Notes |
|---|---|---|
| `BH_FENCE_CANARY_DOLT_RANGE` | `===2.3.5 \|\| ===2.7.7` | PEP 440 specifier sets for the Dolt version (parsed with `packaging.specifiers`), joined by `\|\|`: a version passes if it satisfies any one. The default admits exactly the strings `2.3.5` and `2.7.7`, the two versions the canary was run on (bh-e11pm). |
| `BH_FENCE_CANARY_BD_RANGE` | `>=1.3.0,<1.4 \|\| ===1.4.0 \|\| ===1.4.2` | PEP 440 specifier set for the bd version (`\|\|` works here too). |

A set-but-empty or malformed value, including an empty `||` alternative, is refused with an
error naming the variable; it is never ignored, clamped, or replaced by the default. A version is
judged as printed: a spelling PEP 440 would normalize (`v2.7.7`, `02.7.7`) is outside every
range. The integration canary passes when the installed
`dolt`/`bd` satisfy their range and prints the exact versions it proved. The fast-gate tripwire
(`tests/test_fence_trigger_canary_pin.py`) fails only when a pin in `flake.nix` or
`docker/toolchain-metadata.json` falls outside its range; widen the range deliberately after
`just fence-canary` is green on the new binary. A bd bump inside the range needs no test edit.
A Dolt pin also needs a measured trigger-semantics profile: only the exact versions listed in a
profile's `measured` (`DOLT_PROFILES` in `tests/harness/trigger_canary.py`) are accepted, so an
unrun patch release or a `+local` / `.postN` build fails both the fast gate and the canary until
someone runs `just fence-canary` on it and adds it (bh-i9pfdm).
