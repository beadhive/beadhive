# ADR: hq-service is bh's only HQ store

- **Status:** Accepted (operator, 2026-12-20: "yes accept all four, go ahead")
- **Date:** 2026-12-20
- **Decision bead:** `bh-dt2aww`. **Spike molecule:** `bh-i95eql` (M0 of the HQ retirement).
  **Epic:** umbrella `bh-b7xfor` (retire the SQL and Git HQ client stores: hq-service,
  `hq.route: api`, is bh's only HQ store).
- **Inputs:** the three M0 spike docs:
  - [bh-7tzr7l-hq-route-census.md](../spikes/bh-7tzr7l-hq-route-census.md) (`bh-7tzr7l`,
    route census);
  - [bh-nq6z6o-hq-floor-tables.md](../spikes/bh-nq6z6o-hq-floor-tables.md) (`bh-nq6z6o`,
    floor tables, the `bh-ubpoc` answer);
  - [bh-ipwsax-hq-deletion-perimeter.md](../spikes/bh-ipwsax-hq-deletion-perimeter.md)
    (`bh-ipwsax`, deletion perimeter).

  Also the operator's standing direction to deprecate every SQL HQ action in favour of
  hq-service routes; the 2026-12-20 xeno-mac admission evidence (Context);
  [hq-lifecycle-port.md](hq-lifecycle-port.md) (gap table G1-G10); and
  [hq-service-session-cutover-runbook.md](hq-service-session-cutover-runbook.md).
- **Supersedes:** the G9 suggestion in [hq-lifecycle-port.md](hq-lifecycle-port.md) section 4
  ("the director runs on the HQ host today, so it can stay SQL"). No ADR is superseded.

## Context

The umbrella `bh-b7xfor` retires bh's client-side SQL and Git HQ stores. The operator directed
the move off the SQL HQ store on 2026-12-01 and reaffirmed it on 2026-12-09, when the Git HQ
backend was also retired from bh. The standing direction is that every SQL HQ action is
deprecated in favour of an hq-service route. The umbrella runs as six sub-epics, each landing
on main on its own:

| Milestone | Sub-epic | Scope |
|---|---|---|
| M0 | `bh-i95eql` | decisions and census (this ADR closes it) |
| M1 | `bh-yni5mv` | close the api-route gaps on the bh side |
| M2 | `bh-9ujmjd` | api becomes the default |
| M3 | `bh-6ovwne` | host migration, operator-run |
| M4 | `bh-ew6w2g` | delete the client SQL/Git HQ code |
| M5 | `bh-txg0kw` | validation, config keys and docs |

M0 ran three spikes. Their findings, as they bear on this decision:

- **Route census (`bh-7tzr7l`, read 2026-12-09 on installed bh 0.46.1).** The factory runs
  `hq.route: sql` (measured). bead-frame-01/02/03 and xeno-mac are inferred api from fresh
  hq-service liveness rows. bead-frame-01/02/03 are idle and slated for `bh host
  frame-retire`. The census proposes frames first, factory last.
- **Floor tables (`bh-nq6z6o`).** The SQL runtime and hq-service share one runtime database
  and its floor tables. A rollback from api to sql is unsafe while any released hq-service
  build serves: once a host has renewed through a pio.7+ hq-service (`bh-hq-pio.7`), a return
  to sql goes stale to hq-service within 300 s (`session_ttl_s`), and a service-route
  incarnation cannot return at all. Its recommendation: treat api as one-way per host and fix
  forward on api.
- **Deletion perimeter (`bh-ipwsax`).** The perimeter is 32 whole modules (15,759 lines) in
  `src/beadhive`, 4,943 dead lines in 9 partly kept modules, and 3,138 lines of the Dolt
  package. It found four things that change the filed plan: the `bh-fufoiy` move list is
  short by `hq_sql_signatures` and `hq_sql_deadline`, the filed M4 order is not topologically
  valid, `bh-3dxpp1`'s description is wrong in two places, and test changes belong to the step
  that breaks them. Its E4 coupling analysis:
  - a director that stays service-host-local on SQL keeps 7,532 lines of client SQL, so
    `bh-3dxpp1` and `bh-ft3y0j` cannot complete as filed and `hq.sql` / `hq.sql_guard` /
    `hq.service_host` cannot retire in M5;
  - keeping the Python service-host tooling pins `hq_sql_placement` even with an api
    director, because `hq_sql_session_provision.py:20` imports `check_grants`,
    `check_triggers` and `reads_table` from it at module level.

  Its gap list (E3) has five gaps with no bead (#11, #14, #15, #18, #19). G9 placement
  (gap #4) has a bh bead, `bh-is0a8b`, waiting on this decision, but no hq-service bead: no
  placement route exists in hq-service.

**2026-12-20 evidence.** xeno-mac could only be admitted over SQL: the api route has no
signed frame-lifecycle publish yet. The frame-lifecycle verbs are now listed on `bh-hq-418`.
The same day, `bh-vu6vpc` added the `hq.api` operator client cert (0.54.2): an operator
mutation presents that cert only on a route listed in `OPERATOR_ROUTES`
(`hq_service_adapter.py`).

`bh-dt2aww` asked the operator four questions:

1. G9 director placement: a new hq-service route, or the director stays service-host-local
   (as SQL on the HQ host only)?
2. Python service-host tooling (seed, restore, migrate, receiver): keep it for now, or move it
   to hq-service Go?
3. The default flip plan for M2, and its release vehicle.
4. Any amendments to M1 to M5 from the perimeter doc.

## Decision

hq-service (`hq.route: api`) is bh's only HQ store. The four answers:

### Q1. Director placement (G9): a new hq-service placement route

hq-service gets a placement route. The director does **not** stay service-host-local on SQL.

- **Scope:** a minimal port of what is used today only: the director CAS, `read_placement`
  and `require_frame_placeable`, plus the primary-spread rule if it is still wanted.
- **No new scheduling.** The standing direction holds: failover scheduling stays at the
  0.23.0 basics.
- **Reason:** a SQL director keeps about 7.5k lines of client SQL (perimeter E4). It blocks
  `bh-3dxpp1` as filed and the retirement of `hq.sql`, `hq.sql_guard` and `hq.service_host`
  in M5.
- **Work:** a new bh-hq placement-route bead (perimeter gap #4 had none), and `bh-is0a8b` on
  the client. M4 gains the perimeter's step 4 (placement deletion), after `bh-is0a8b`.

### Q2. Python service-host tooling: retire it from bh

The tooling is retired from bh. What is still needed moves to hq-service (Go).

- The Python code is **frozen** (fixes only) until Go parity, then deleted in M4 step 5.
- `hq_migrate_cli` (Git to SQL migration) is deleted in M4 step 2 regardless.
- `hq_restore` is out of scope: it restores the HQ beads hive.
- `hq-service migrate` already owns the runtime tables. `bh-hq-pio.11` retires the Python
  provisioning acceptance.
- Fresh-HQ provisioning (the config DB `scripts/hq-config` plus the runtime DDL; perimeter
  gap #19) becomes an hq-service bead.
- Move the three grant checkers (`check_grants`, `check_triggers`, `reads_table`) into
  `hq_sql_session_provision`, so a temporary keep never pins `hq_sql_placement`.

### Q3. M2 default flip: a minor release after M1

- **Release vehicle:** the flip ships in a **minor** release (0.x.0, not a patch), after M1
  lands.
- **Default:** unmarked hosts default to `hq.route: api`. SQL remains only as an explicit,
  warned opt-in for the factory until its M3 cutover.
- **Host order:** bead-frame-01/02/03 are retired, not migrated. xeno-mac is verified (it is
  already api). The factory goes last, operator-run.
- **Rollback rule** (from `bh-nq6z6o`, recorded in M2): once a host has renewed through a
  pio.7+ hq-service, going back to sql leaves it stale within 300 s. Api is one-way per host,
  and recovery is fix-forward on api.
- **Ships with the release:** an UPGRADING note and a doctor warning.
- **Census:** the host census is from 2026-12-09. Re-run it as M3's first step.

### Q4. Amendments: accept the perimeter's slice plan and amendments as written

Accept `bh-ipwsax`'s slice plan and its amendments as written (perimeter, "Slice plan with
amendments"):

- **M4 steps 1-6:** the moves come first, and each module is deleted with its last importer.
- **`bh-3dxpp1`:** the description fixes.
- **M5 `bh-oluo3f`:** the key additions. `BH_HQ_OPERATOR_SETTINGS` is narrowed, not retired.
- **M5 `bh-9ft0kj`:** the text fixes.
- **M5 `bh-3t76tq`:** depends on M4.

File the gaps that had no bead:

| Gap | What | Where |
|---|---|---|
| #11 | retire `prune_inbox` | inside `bh-kp6w9y` |
| #14 | `bh hq beadyard` treats an api host as Git (`hq_beadyard._selected_store`) | new bead |
| #15 | liveness-policy setter | new bead, linked to `bh-hq-d78` |
| #18 | a host with no hq-service (a laptop, or `hq init` without a remote) has no protected HQ plane once Git mode retires | new bead |
| #19 | fresh-HQ provisioning (Q2) | new hq-service bead |

Fold in the 2026-12-20 evidence:

- xeno-mac could only be admitted over SQL. The frame-lifecycle verbs are now listed on
  `bh-hq-418`.
- Every new hq-service operator route must be added to `bh-vu6vpc`'s `OPERATOR_ROUTES`
  (the `hq.api` operator cert, 0.54.2).

The critical path is unchanged:

- G6/G7: `bh-hq-418` + `bh-kp6w9y`;
- G8: `bh-hq-7rjk` / `bh-hq-qdh` + `bh-ww127d`.

## Consequences

### Sub-epic amendments

The affected sub-epics are amended with `/bh:replan`:

- **M1 (`bh-yni5mv`).** `bh-is0a8b` implements director placement on the api route, against
  the new bh-hq placement-route bead, with the Q1 scope (director CAS, `read_placement`,
  `require_frame_placeable`, and primary spread only if still wanted). `bh-kp6w9y` also
  retires `prune_inbox` (gap #11).
- **M2 (`bh-9ujmjd`).** The flip (`bh-a04jul`) ships in a minor release after M1 lands, with
  an UPGRADING note and a doctor warning. Unmarked hosts default to api. SQL is an explicit,
  warned opt-in for the factory only, until its M3 cutover. M2 records the `bh-nq6z6o`
  rollback rule. This amends the umbrella's "rollback stays a config change until M4 starts":
  that is true only before a host's first api renew through a pio.7+ hq-service.
- **M3 (`bh-6ovwne`).** The first step re-runs the 2026-12-09 host census. The order:
  bead-frame-01/02/03 are retired (not migrated), xeno-mac is verified (already api), and the
  factory goes last (operator-run).
- **M4 (`bh-ew6w2g`).** The perimeter's six steps, moves first and each module deleted with
  its last importer:

  | Step | Bead | Summary |
  |---|---|---|
  | 1 | `bh-fufoiy` | moves only, now including `hq_sql_signatures` and `hq_sql_deadline.flock_until` |
  | 2 | `bh-wy6iye` | Git modules and `hq_migrate_cli` |
  | 3 | `bh-ra3hts` | the SQL planes; `hq_operator_settings` is stripped to its placement half, not deleted |
  | 4 | new placement bead (after `bh-is0a8b`) | `hq_placement_ops`, `hq_placement_cli`, `director_failover`, `failover_observer`, the rest of `hq_operator_settings` |
  | 5 | `bh-3dxpp1` | `hq_sql_placement`, the SQL runtime, receiver and session modules, and the frozen Python service-host tooling (Q2) |
  | 6 | `bh-ft3y0j` | the HQ half of the Dolt package |

  The perimeter doc holds the full per-step lists. Under Q2 the frozen tooling stays until
  step 5. The perimeter notes that the step order still holds when `hq_seed` and
  `hq_transition` are kept until then, because they name nothing deleted before step 5.
  `bh-3dxpp1`'s description is fixed: `hq_sql_signatures` moves in step 1 and is not deleted,
  and the HQ real-Dolt `_int` test count is 20, not 17.
- **M5 (`bh-txg0kw`).** `bh-oluo3f` adds `hq.tenure_cache`, `hq.tenure_refresh`,
  `hq.authority_anchor`, `hq.release_catalog.operator_settings` and `host.daemon.failover.*`,
  plus the perimeter's E1.8 env names. `BH_HQ_OPERATOR_SETTINGS` is narrowed to
  `hq.authority_mode`, not retired. `bh-9ft0kj` takes the perimeter's text fixes.
  `bh-3t76tq` depends on M4.

With Q1 = api, the perimeter's additions to the `bh-wol1ka` groom list apply, including
`bh-ilr1h.4` (director credential).

### Rollback

Api is one-way per host. Once a host has renewed through a pio.7+ hq-service, `hq.route: sql`
is not a usable fallback, even while the SQL code still exists: the host goes stale within
300 s. Recovery is fix-forward on api. Nothing in M4 is kept for rollback.

### Gaps to file

The perimeter E3 gaps that had no bead, plus the G9 route:

- **G9 placement route:** a new bh-hq bead (no placement route exists in hq-service today).
  It pairs with `bh-is0a8b` on the client.
- **#11:** retire `prune_inbox`, inside `bh-kp6w9y`.
- **#14:** `bh hq beadyard` on an api host uses the Git backend (`hq_beadyard._selected_store`).
- **#15:** a liveness-policy setter, linked to `bh-hq-d78`.
- **#18:** a host with no hq-service (a laptop, or `hq init` without a remote) has no
  protected HQ plane once Git mode retires.
- **#19:** fresh-HQ provisioning as an hq-service bead (Q2).

### Operator routes

Every new hq-service operator route, the placement route included, must be added to
`bh-vu6vpc`'s `OPERATOR_ROUTES`, so that operator mutations over `hq.api` present the
operator client cert (0.54.2).

### Critical path

The critical path is unchanged. It runs through the hq-service Go work:

- G6/G7: `bh-hq-418` + `bh-kp6w9y`;
- G8: `bh-hq-7rjk` / `bh-hq-qdh` + `bh-ww127d`.
