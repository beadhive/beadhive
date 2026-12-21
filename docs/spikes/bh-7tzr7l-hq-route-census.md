# Spike `bh-7tzr7l` — which HQ route, daemon and release does each host run today?

**Bead:** `bh-7tzr7l` · **Seat:** `dev/hqm0a` · **Type:** research-only (no product code)
**Feeds decision on:** the per-host cutover from `hq.route: sql` to `hq.route: api`

## Question

Which hosts and frames use the sql, api or git HQ route today, which host daemons run, and on
which release? Not asked: whether any host should change route now (only the order and blockers).

## Method

Read-only, run on the factory on 2026-12-09 with installed bh 0.46.1: `bh doctor` once (about 30
min, output kept outside the repo; sections `# HQ route`, `# Host Daemon`, `# HQ authority
expiry`), `bh host list --json`, `bh hq authority status`, `bh config get hq.route /
hq.service_host / hq.sql_guard / hq.sql.enabled`, `systemctl` and the local daemon `/health`.
No credential values were read or recorded. Remote hosts cannot be inspected from here; the
registration rows are the only evidence for them.

## Evidence

1. **Factory (this host, `beadhive-factory`)**: route is sql. `hq.route` is unset,
   `hq.sql.enabled` is true, `hq.service_host` is unset (false), `hq.sql_guard` is unset. Doctor
   `# HQ route` prints `WARN hq.route: sql ... on a host not marked hq.service_host ... cut this
   host over to hq.route: api`. The sql reader and runtime point at 10.10.10.120:3308 over
   required TLS. Authority: mode trusted, revision 110, config bound, never expires, enforcement
   disabled. Installed release 0.46.1.
2. **Factory daemon**: system unit `beadhive-host.service` is active (started 2026-12-08
   23:39Z, `NRestarts=0`), `/health` on 127.0.0.1:8420 returns live and ready, no crash loop.
   Doctor's `# Host Daemon` section is separate: it reports the user-unit
   `bh-host-daemon-470511b4116e9dae1c1a` as `is-enabled=not-found` and the verifier credential
   as accessible by group or others (x), plus running-unverified for lack of
   `BH_HOST_DAEMON_BEARER_FILE`. That targets a different, unused supervisor, not the live unit.
3. **Registration rows** (`bh host list --json`, 8 rows for 5 hosts). The RELEASE column is the
   grant's reference release, not the release a frame runs (`bh-llwv0`), so none of the release
   cells below say what is installed. Five rows are live (fresh signed or session observation):

| row | label | state | RELEASE (grant ref) | liveness |
|---|---|---|---|---|
| 6ae345b9 | beadhive-factory | active | 0.29.1 | fresh, basis `hq-server-session-row` |
| 19bae031 | bead-frame-01 | pending | 0.40.5 | fresh, basis `hq-service-liveness-row` |
| c68a8349 | bead-frame-02 | pending | 0.40.5 | fresh, basis `hq-service-liveness-row` |
| 6ec20d90 | bead-frame-03 | pending | 0.40.5 | fresh, basis `hq-service-liveness-row` |
| 5866f44d | xeno-mac.lan (frame xeno-mac) | pending | 0.40.5 | fresh, basis `hq-service-liveness-row` |

Three further rows are stale, kept apart because they are not hosts, only leftovers (no api
withdraw exists for a retired manifest, `bh-5bzcq`):

| row | label | state | RELEASE (grant ref) | liveness |
|---|---|---|---|---|
| 70659b03 | bead-frame-01 | pending | 0.35.6 | stale, `authority-unavailable`, empty last_seen |
| 6b8a0455 | bead-frame-02 | active | 0.35.6 | stale, `authority-unavailable`, empty last_seen |
| d6cc5f81 | xeno-mac.lan | active | 0.29.0 | stale, `authority-unavailable`, empty last_seen |

Stale rule (`host_cli.list_payload`): for a frame row, `stale` is `not observation.fresh`. A
row whose heartbeat cannot be verified (`authority-unavailable`) or that has no last_seen is
not fresh, hence stale. The legacy mtime threshold applies only to manifests without a frame
id. A stale row says nothing about `state`: 70659b03 is `pending`, not active, so the old rows
are not uniformly the `active` ones. Duplicate evidence: each stale row shares its `frame_id`
with a fresh row (`bead-frame-01`, `bead-frame-02`, `xeno-mac`); `instance_ref` is not in the
`--json` payload, so same-instance is not shown. Related display bugs: `bh-hpiy4` and
`bh-99j0k` (a session-row frame seen from another host reads stale / authority-unavailable).
The pending-versus-active pattern is a guess: each frame probably re-registered under a new
host id and the old row was never withdrawn; the evidence does not settle it.

Observation A. The four fresh frame rows carry `heartbeat_age_basis` `hq-service-liveness-row`
(`hq_sql_peer_liveness.py:33`, `AGE_BASIS`); their `liveness_source` is `session-row`. That
basis is an HQ-side proxy: hq-service stamps the row when the frame renews through it. So the
four non-factory frames are very likely on route api. Report them as **api (inferred from fresh
hq-service liveness rows, confirm with the commands below)**. The factory's basis is
`hq-server-session-row`, consistent with its measured sql route.

The basis alone does not show the route: `SqlControlPlane._peer_observation`
(`hq_control_plane.py:1799-1838`) judges every peer that has an `hq_live_incarnations` row, and
`bh-jkvg79` records that an hq-service cutover creates such rows for every registered
incarnation, including peers still on a legacy SQL carrier (those show frozen and stale). The
evidence is therefore freshness, a `renewed_at` within `session_ttl_s` (300 s by default),
unless a cutover was rerun within that TTL (a manual bridge, sibling spike E6.1).

Observation B. **Route per host is not in the manifest.** Rows carry release, capabilities and
liveness, not `hq.route`, `hq.service_host` or `hq.sql_guard`, so only the inference above is
available for the frames. The brief's claim that xeno-mac is on api matches the inference but is
not measured here. The running release is likewise unknown for the frames.

## Verdict — **GO**

The factory census is complete and its route is sql. The four other frames are inferred api. The
remaining hosts need one operator command set each to confirm; no blocker to planning.

## Recommendation

Per-host table. "operator must run" marks what this host cannot read; row data goes in the notes
below the table.

| host | route | service_host | sql_guard | frame daemon | release |
|---|---|---|---|---|---|
| beadhive-factory | sql (measured) | false (measured) | unset (measured) | active, healthy (measured; unit and port 8420 are factory values) | 0.46.1 running |
| bead-frame-01/02/03 | api (inferred, confirm) | operator must run | operator must run | operator must run | operator must run |
| xeno-mac | api (inferred, confirm) | operator must run | operator must run | operator must run | operator must run |

Notes: the frame rows are fresh and carry a grant reference release of 0.40.5, which is not the
running release (`bh-llwv0`). The factory row's 0.29.1 is likewise a grant reference.

Read-only commands for the operator, on each of bead-frame-01/02/03 and xeno-mac (the Mac in its
own shell). The daemon may run with its own config, so read that too:

```sh
bh --version
systemctl cat beadhive-host | grep -o 'BH_CONFIG=[^ "]*'   # daemon config path only; on the Mac: plutil -p ~/Library/LaunchAgents/*beadhive*host*.plist | grep BH_CONFIG
bh config get hq.route; bh config get hq.service_host; bh config get hq.sql_guard
bh config get hq.sql.enabled
BH_CONFIG=<the daemon's config path> bh config get hq.route
bh hq authority status
systemctl show beadhive-host -p ActiveState,NRestarts   # Linux; launchctl list | grep -i beadhive on macOS
curl -s -m5 http://127.0.0.1:<daemon port>/health       # port is host-specific; 8420 is the factory's
```

Proposed order (frames first, factory last):

1. **bead-frame-01/02/03**: these are idle (harnesses empty, `max_sessions` 0) and slated for
   `bh host frame-retire` (2026-12-06). The order here is retire or verify only, not migrate:
   confirm with the commands above, then retire them rather than cut them over. Mind the past
   crash loop from stale epoch config in `/etc/beadhive/host-daemon/config.yaml` if one is kept.
2. **xeno-mac**: the bh-infra writer. If it is already api (inferred), only verify. Blockers:
   bh-infra placement and the director-placement-on-api gap G9 (`bh-is0a8b`, decision
   `bh-dt2aww`); the arm64 policy; bead writes route through it.
3. **beadhive-factory** last: primary frame, holds the live sql reader/runtime at
   10.10.10.120:3308 and the running daemon. Blockers tracked in the HQ-retirement M1 epic
   `bh-yni5mv`: `bh-ww127d` (publish fleet config over api, G8), `bh-s07b1` (finish the api
   route: catalog, manifest withdraw, fleet view), `bh-l30zk` (host adopt on api always loses;
   fix `bh-3wui0` is blocked); then the M2 default flip `bh-9ujmjd`, and G9 (`bh-dt2aww`,
   `bh-is0a8b`). The sql floor files (`hq-sql-floor.json`, `hq-sql-runtime-floor.json`) retire
   only after cutover; decide whether to set `hq.sql_guard`.
   **Rollback:** api is one-way per host. Do not plan "re-enable `hq.sql`" as a rollback: once a
   host has renewed through a current hq-service, a return to sql goes stale within 300 s
   (liveness split; see the rollback rule in `docs/spikes/bh-nq6z6o-hq-floor-tables.md`, spike
   `bh-nq6z6o`). Recovery is to fix forward on api.

Cleanup, independent of the order: the three stale rows cannot be withdrawn over the api route
today (`bh-5bzcq`: withdraw retired-incarnation manifests, or hide retired rows), so they stay
until that lands. Doctor's `# Host Daemon` section checks a nonexistent user unit and the
credential mode, which is noise next to the live system unit and should get its own bead.
