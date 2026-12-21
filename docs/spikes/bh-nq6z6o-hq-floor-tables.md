# Spike `bh-nq6z6o`: do the SQL runtime and hq-service share floor tables?

**Bead:** `bh-nq6z6o` (answers `bh-ubpoc`) · **Umbrella:** `bh-b7xfor`, M0 `bh-i95eql` ·
**Type:** research only, no product code · **Date:** 2026-12-09

## Question

`bh-ubpoc` asks two things:

1. Do the Python SQL HQ runtime (frames on `hq.route: sql`, the trusted receiver, the operator
   verbs) and hq-service read and write the same Dolt database and the same `hq_live_floors`,
   `hq_live_receipts` and `hq_live_public_observations` tables?
2. If they do, can an accepted service renew, whose client-owned `seq` rebases to the wall
   clock (about 1.8e9), poison a later SQL sender? Is switching a host back to the SQL route
   after api writes therefore unsafe, and when, if ever, is it safe?

## Method

- **Code reading.** hq-service at `003d335` (`../hq-service`, read only): migrations, `store/`,
  `deploy/README.md`, ADR 0002. beadhive at `c8a3c162`: `src/beadhive/hq_sql_runtime*.py`,
  `hq_sql_receiver.py`, `heartbeat_report.py`, `hq_renew_seq.py`, `hq_service_adapter.py`, the
  `beadhive-hq-storage-dolt` statement surface, and the cutover runbook.
- **Disposable reproduction.** Everything ran under
  `/data/bees/beadhive/scratch-builds/disp-hqm0/`. It used a local clone of hq-service, a
  scratch `dolt sql-server` 2.3.5 (the version hq-service pins, `store/dolt.go:69`) on its own
  socket and port 33917, and a scratch hq-service binary on its own Unix socket. The world was
  seeded by hq-service's own e2e seed (`store/e2e_seed_test.go`, `e2e/setup.py`): one
  inbox-routed incarnation, `frame_principal_a` epoch 3, with throwaway corpus keys. Requests
  carried a gateway attestation minted with the harness's throwaway key, and the Python side
  ran beadhive's own modules from the bead worktree. Neither the real HQ, the Dolt on 3308 nor
  any configured HQ was touched. The scripts are in `scratch-builds/disp-hqm0/scripts/`
  (`run_all.sh`, `drive.py`, `pyside.py`, `pyprov.py`), with the E3 output in `run_all.out`.
  E2 is not in `run_all.out`: it ran by hand against two further scratch databases on the same
  server, `pyprov` and `pyprov2`, which `scripts/pyprov.py` provisioned.
- **Read-only host facts** (this factory, `bh config get`): `hq.route` is unset, so the
  route is `sql`; `hq.sql.liveness` is `signed`; `hq.session_via_port`, `hq.sql_guard`,
  `hq.service_host` and `hq.session_dual_write` are unset.

## Evidence

### E1. One database by design

- `hq-service/deploy/README.md:3-6`: hq-service "attaches to the same runtime and config
  databases the Python receiver uses. It owns its `hq_live_*` runtime tables". The service and
  `migrate` take the runtime DSN (`cmd/hq-service/main.go:44-45`, `cmd/hq-service/migrate.go:26`).
- `deploy/README.md` "Schema migrations" (`:187`), third case of migration 0001's
  `dolt_ignore` handling: "Rule already committed (Python-provisioned): verified, then a no-op."
  A Python-provisioned database is expected input to `migrate`, not a different database.
- ADR 0002 (`docs/adr/0002-sole-writer-liveness-store.md:41,75-77`) names "two liveness stores,
  because bh-hq-e9z already writes `hq_live_*`" as the problem. It keeps the floor accepting
  Python provisioning until the cutover.
- beadhive already reads hq-service rows from the same database.
  `hq_sql_operator.py:991-994` reads "hq-service accepts a service route's beats into
  `hq_live_receipts` and advances `hq_live_floors`". `hq_sql_runtime.py:1501-1503` reads
  `hq_live_incarnations`.

### E2. Same tables, same DDL (reproduced)

`hq-service migrate` was run against the scratch databases `pyprov` and `pyprov2` (see Method),
which beadhive's own
`hq_sql_runtime_schema` DDL (`COMMITTED_SCHEMA + PROTECTED_LIVE_SCHEMA +
LIVENESS_POLICY_SCHEMA`) had just provisioned, one of them with a marker row already in
`hq_live_floors` (`pyprov.py`'s optional third argument).
It printed `applied 0002_hq_live_floors ... runtime schema at version 12 (12 applied)`. Its shape
check (`migrate/shape.go`) passed on every Python-created table. The marker row survived, and
`dolt_log` showed no new commit. hq-service adopts the Python tables as its own, rows included.

### E3. Both sides write the same rows, through compatible CAS chains (reproduced)

`run_all.out`, abridged. Every row is `(frame-a, host-a, 3)`.

| Step | Writer and seq | Result | `hq_live_floors.sequence` after |
|---|---|---|---|
| 1 | SQL-style beat, seq 1, through hq-service `PUT /heartbeats` (a port of the Python receiver) | accepted | 1 |
| 2 | api renew, `POST /sessions/.../renew`, fresh client state rebases to `int(now)+1` | accepted | 1796816714 |
| 3 | sender with a private small counter, seq 2 | **409 `seq_not_advanced`, "heartbeat replays protected accepted floor"** | 1796816714 |
| 4 | SQL receiver-mode generator, `public_observation.sequence + 1` | accepted | 1796816715 |
| 5 | api client, saved state, `last_seq + 1` (= floor) | 409 `seq_not_advanced`, then resync to `int(now)+1`: accepted | 1796816718 |
| 6 | **beadhive's** `HqRuntimeStatements` runs the trusted receiver's write set at floor+1 | floor CAS rowcount 1, observation CAS rowcount 1 | 1796816719 |
| 6 | same step: `hq_live_incarnations.renewed_at` | **unchanged** (1796816717.41 before and after) | |
| 7 | api client, stale saved state (seq = floor) | 409 `seq_not_advanced`, then resync: accepted | 1796816721 |

Steps 1, 3 and 4 use hq-service's `PUT /heartbeats`, a Go port of the Python receiver. It is
not the SQL route's acceptor, and it differs in one way that matters: the port stamps liveness
(`store/heartbeat.go:186` calls `StampRenewal`) and the Python receiver does not. No SQL-route
path calls `PUT /heartbeats` either: `HqPort.submit_heartbeat` has no caller in `src/` or
`packages/`. So steps 1 and 4 show floor and seq behaviour only, and the `renewed_at` they leave
behind is not what a SQL-route host would produce. Step 6 is the real SQL-route acceptor. A
refused `PUT /heartbeats` (step 3) still leaves its envelope in the inbox, because
`SubmitHeartbeat` writes the inbox before it accepts (`store/heartbeat.go:28-35`).

In step 6, beadhive's own readers ran against the shared rows. They computed the next SQL seq
as 1796816719 in both liveness modes. Receiver mode reads the observation
(`heartbeat_report.py:499`). Signed mode runs `newest_signed_heartbeat` over the inbox, which
hq-service had mirrored the api renews into.

### E4. Per-table answer

The writer and reader citations are the code paths. "Shared" means both codebases read or
write the table in the same database (E1, E2).

| Table | Shared? | Python side | hq-service side |
|---|---|---|---|
| `hq_live_floors` | **Yes**, both write the same row by CAS | DDL `hq_sql_runtime_schema.py:57-61`. Receiver CAS `hq_sql_receiver.py:1123-1157`, statements `_runtime.py:404-419`. Operator seed `hq_sql_operator.py:506` | DDL `migrate/migrations/0002_hq_live_floors.sql:1-4`. CAS `store/dolt.go:609-618` (`WriteBeat`). Seed on registration `store/dolt_write.go:108` |
| `hq_live_receipts` | **Yes**, both insert, same PK | DDL `hq_sql_runtime_schema.py:49-56`. Insert `hq_sql_receiver.py:1131`, `_runtime.py:450-457` | DDL `0003_hq_live_receipts.sql:1-7`. Insert `store/dolt.go:603-608`. Replay key `store/session.go:213-217` |
| `hq_live_public_observations` | **Yes**, both write by CAS. The Python generator reads it | DDL `hq_sql_runtime_schema.py:66-72`. Write `hq_sql_receiver.py:1158-1189`. Generator read `hq_sql_runtime.py:1401-1404` into `heartbeat_report.py:499` | DDL `0004_hq_live_public_observations.sql:1-6`. Write `store/dolt.go:619-635`. Evidence reads it `store/session.go:309-319` |
| `hq_live_inbox_<p>_<e>` | **Yes** for inbox-routed incarnations: frames, the Python receiver and hq-service all touch it | DDL `hq_sql_runtime_schema.py:43-45,149-152`. Frame insert `hq_control_plane.py:3141-3147`. Signed-mode generator read `hq_sql_runtime.py:1395-1400` | Read and upsert `store/dolt.go:536-568`. The renew mirrors each api beat into it for non-service routes (`store/session.go:234-238`) |
| `hq_live_hive_leases` | **Yes**, both write by revision CAS | DDL `hq_sql_runtime_schema.py:62-65`. CAS `_runtime.py:349-367` (receiver and director) | `0006`, `store/dolt.go:483-500` |
| `hq_live_registrations` | **Yes** | DDL `hq_sql_runtime_schema.py:73-79`. Read and update `_runtime.py:459-485`, insert `_runtime.py:487-490` | `0005`, `store/dolt.go:674-695` |
| `hq_live_results` | **Yes**, keyed by request UUID | DDL `hq_sql_runtime_schema.py:80-86`, `_runtime.py:68,340-347` | `0007`, `store/dolt.go:514-531` |
| `hq_live_incarnations` | Python **reads only** (peer liveness, display). It never writes | `_runtime.py:388-395`, `hq_sql_runtime.py:1501-1503`. Peer display judges by it: `_peer_observation`, `hq_control_plane.py:1799-1830` | `0011`. The hq-service program is the sole writer, across three paths: `PutIncarnation` and `StampRenewal` (`store/dolt_incarnation.go:36,47-50`), `StampEvidence` (`:52-56`), and the `cutover` apply (`cutover/cutover.go:270-276`) |
| `hq_live_liveness_policy` | Python reads only | `_runtime.py:397-402` | `0010`. Cutover copies Python's `hq_liveness_policy` once |
| `hq_live_evidence`, `hq_live_requests`, `hq_live_ttl`, `hq_live_schema_migrations` | No. hq-service only | none found in `src/` | `0007`-`0012`, `store/dolt.go:462-474,538-559,652-668` |
| `hq_live_failover_policy` | No. Python director only | `hq_sql_runtime_schema.py:105-111` | not read |
| `frame_<p>_<e>_session` / `_evidence`, `hq_liveness_policy` | No. Python 0.23 layout only. hq-service reads them once, in `cutover` | `hq_sql_runtime_schema.py:93-98,155-164` | `cutover/source.go` (read only). ADR 0002: no per-incarnation tables |
| `hq_authority`, `hq_principal_registry` (committed) | **Yes** | DDL `hq_sql_runtime_schema.py:19-32` | read everywhere. Written in trusted mode (`store/dolt_write.go:101`) and by operator apply |

### E5. Why the "seq poison" does not hit the current SQL sender

- Both acceptors refuse `seq <= floor` on the shared row. Python does so at
  `hq_sql_receiver.py:1127-1128`, hq-service at `store/heartbeat.go:153-155` and
  `store/session.go:225-227`. A sender with its **own** small counter is refused for good (E3,
  step 3).
- The current SQL sender has no counter of its own. In receiver mode it takes
  `public_observation.sequence + 1` (`hq_sql_runtime.py:1401-1404`, `heartbeat_report.py:499`).
  In signed mode it takes the newest verified inbox beat + 1 (`hq_sql_runtime.py:1395-1400`).
  hq-service writes both on every accepted api beat for an inbox-routed incarnation:
  `store/dolt.go:619-635` writes the observation, and `store/session.go:234-238` writes the inbox
  mirror. After an api period, the SQL sender therefore continues at floor+1 (E3, steps 4 and 6).
- In the other direction (sql back to api), the client either rebases on lost state or pays
  one `seq_not_advanced` and then rebases above `int(now)` (`hq_renew_seq.py:124-126`,
  `hq_service_adapter.py:490-502`). This is bounded noise, shown in E3 steps 5 and 7.
- **Defect found:** the `hq_renew_seq.py:4-5` docstring is wrong. It says "an accepted service
  renew advances only the service floor, never the SQL frame-authority row the beat generator
  reads". E1 to E3 show it advances exactly that row. The client protocol is still correct,
  because it never trusts that claim.

### E6. What does make a rollback unsafe

1. **Liveness split.** Every tagged hq-service release (`v0.1.0` onward) contains
   `bh-hq-pio.7` (`86c8f25`, 2026-11-15), checked with `git merge-base --is-ancestor`. In
   those builds, renew, evidence and admission judge only `hq_live_incarnations` (ADR 0002;
   `store/liveness.go:6-9,83-103`, read for admission by `store/admission_candidate.go:219-235`
   and for eligibility by `store/reads.go:265`; `deploy/README.md:204`). A missing row is the
   `incarnation_unprovisioned` refusal (`store/session.go:161-166`). Nothing on the SQL route
   writes that row: the Python receiver's write set leaves it unchanged (E3, step 6), and the
   0.23 session renew writes `frame_<p>_<e>_session`. A host switched back to SQL therefore turns `session_stale`
   to hq-service within `session_ttl_s` (300 s by default), while SQL readers see it fresh. The
   runbook says the same (`docs/design/hq-service-session-cutover-runbook.md:390-396`). The
   only bridge is manual: a `hq-service cutover` rerun refreshes `renewed_at` forward from the
   Python session tables or the newest receipt (`deploy/README.md:224-241`, `ActionRefresh` in
   `cutover/cutover.go:273-276`). It is a one-shot operator step, not a running sync, so it does
   not keep a SQL-route host fresh.
2. **Service-route incarnations cannot return at all.** An incarnation that hq-service
   registered has the registry route `frame_<p>_<e>_session` as a marker
   (`store/incarnation_ddl.go:54`) and no such table. beadhive's
   `routed_table_valid` (`hq_sql_runtime_schema.py:167-177`) treats it as session-only. The SQL
   sender then raises `SessionOnlyIncarnation` (`heartbeat_report.py:556-559`), and the session
   renew targets a table that does not exist. This fails closed; it does not poison anything.
   *Derived from code, not reproduced.*
3. **A sender without a shared-row seq.** A session-switched or session-only incarnation
   reads no observation (`hq_sql_runtime.py:1390-1394`), so its generator emits `seq: 1`
   (`heartbeat_report.py:499`). If such beats ever reach a floor-checking acceptor, for example
   a revived SQL dual-write (the retired `hq.session_dual_write`, `bh-a3369`), every beat after
   the first is refused. This is the one real form of the `bh-ubpoc` poison.

## Verdict

**Shared: yes.** The SQL runtime and hq-service use one runtime database. The three named
tables are shared, with identical DDL and one CAS chain per `(frame, holder, epoch)` row. So
are the inbox, hive-lease, registration, result and committed authority and registry tables
(E1, E2, E4).

**Seq poison: not with today's SQL sender.** An api renew's wall-clock seq does land in the
shared floor (E3, step 2). But the SQL generator derives its next seq from the same rows
hq-service writes, so it continues above the floor (E3, steps 4 and 6). Only a sender with a
private or fixed seq is refused for good (E3, step 3, and E6.3).

**Rollback to SQL after api writes: unsafe while any released hq-service build serves.** The
blocker is the liveness split (E6.1), not the floor. For service-route incarnations a rollback
is impossible (E6.2).

### Rollback rule

Switching a host from `hq.route: api` back to `sql` is safe **only when all of the following
hold**:

1. The HQ's serving hq-service build predates `bh-hq-pio.7` (no tagged release does). The
   alternative is to roll the service back to such a build at the same time, which
   reintroduces Python as the liveness authority (runbook section 9, "old build serving, route
   `sql`, SQL rows renewed again").
2. The incarnation is inbox-routed or Python-session-provisioned: its registry `inbox_table`
   is `hq_live_inbox_<p>_<e>`, or its `frame_<p>_<e>_session` and `_evidence` tables exist.
   It must not be a service-route incarnation that hq-service registered.
3. The host's `hq.sql` frame-runtime binding, its per-frame SQL account, and (for receiver
   mode) a running Python receiver are still intact.
4. The SQL sender's seq follows the shared rows: receiver mode, or signed mode with an inbox,
   as today. No sender with a private or fixed seq is pointed at a floor-checking acceptor.

Otherwise, **never**: the frame goes stale to hq-service within 300 s. The seq does not need
a fix for rollback, and moving from sql back to api costs at most one refused tick.

## Recommendation

1. **Treat api as one-way per host** in the M2 and M3 plans of `bh-b7xfor`. Do not offer
   `hq.route: sql` as a rollback once a host has renewed through a pio.7+ service. The
   recovery path is to fix forward on api.
2. **Never revive SQL dual-write** (`hq.session_dual_write`, `bh-a3369`) against a shared
   floor unless its beats rebase above `hq_live_floors.sequence`. E6.3 is the stall.
3. **Fix the `hq_renew_seq.py:4-5` docstring** (E5 defect) as a one-line docs change, for
   example under M5.
4. **For M4 deletion:** the Python receiver, inbox and floor code can go once no host is on
   `sql`. `hq_live_floors`, `hq_live_receipts` and `hq_live_public_observations` stay, because
   they are hq-service's tables. Deleting Python DDL constants deletes no data.
5. **Unverified, for the census (M0 S1):** whether a Python `SqlTrustedReceiver` still runs
   against the production HQ; which hq-service build production serves; whether this
   factory's incarnation is inbox-routed, session-switched or service-routed (it is on `sql`
   with `hq.sql.liveness: signed`); and whether it has an `hq_live_incarnations` row. None of
   these were read from the real HQ.
