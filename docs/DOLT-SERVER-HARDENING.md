# Dolt server hardening: globals watchdog and read-only root (bh-ijxif)

ADR `docs/design/hive-writer-partitioning-adr.md` §5 "Server globals (T16)", conditions 15 and
16. Evidence: `docs/spikes/bh-wtsrc-receiver-removal-liveness.md` E4.

## The exposure

On Dolt 2.3.5 any login can `SET GLOBAL` and `SET PERSIST` any variable, whatever its grants.
A global `dolt_force_transaction_commit=1` may defeat FK epoch retirement for every writer of a
hive; `SET PERSIST` survives a restart. Neither a grant nor `system_variables` prevents it, and
a session-level `SET` is always possible. The measures below **narrow and detect**; they do not
prevent. A forwarder is trusted not to issue a session-level `SET`.

Newer Dolt narrows this. Per measured version (`bh-2uwj1`,
`docs/spikes/bh-2uwj1-dolt-latest-stable.md`):

| Who | 2.3.5 | 2.4.2 | 2.6.2 | 2.7.7 |
|---|---|---|---|---|
| A login without `SUPER` (a SELECT-only login, or `ALL` on the database): `SET GLOBAL`, `SET PERSIST` | allowed | allowed | refused, `1227` (`SUPER` required) | refused, `1227` (`SUPER` required) |
| A `SUPER` login (root): `SET GLOBAL`, `SET PERSIST` | allowed | not measured | not measured | allowed; `SET PERSIST` writes `config_global.json` |
| Any login: session-level `SET dolt_force_transaction_commit = 1` | allowed | allowed | allowed | allowed |

Where each cell was measured:

- `test_who_can_set_server_globals_and_persist_config`
  (`packages/beadhive-hq-storage-dolt/tests/test_dolt_semantics_int.py`) asserts, on **2.3.5**:
  a frame login with table grants (`SELECT`, `UPDATE`) runs every `SET GLOBAL` and `SET PERSIST`,
  and a frame login and a SELECT-only reader run the session-level `SET`. On **2.7.7**: a frame
  login, a SELECT-only reader and a login with `ALL` on the database are each refused every
  `SET GLOBAL` and `SET PERSIST` with `1227`; root sets every global and its `SET PERSIST` writes
  `config_global.json`; the frame login and the reader run the session-level `SET`.
- 2.3.5, the other cells: root's `SET GLOBAL` by the other tests in the same file (they set the
  force globals and reset them as root), root's `SET PERSIST` by
  `tests/test_dolt_globals_watchdog_int.py` (writable root, the value survives a restart); a
  SELECT-only login and a login with `ALL` on the database by `bh-2uwj1`'s probe and again by a
  throwaway probe during `bh-9adc1`. These are not asserted by the 2.3.5 branch of the test.
- 2.4.2 and 2.6.2: `bh-2uwj1`'s probe only, for non-root logins; root was not run on either.

So the exposure that remains:

- **2.3.5** (best effort) **and 2.4.2:** all of it, from every login.
- **2.6.2 and 2.7.7:** a global or persisted change needs a `SUPER` login, so it is root's (or
  any login granted `SUPER`) to make; keep `SUPER` off frame and forwarder logins. The
  session-level `SET` is still open to every login, so "a forwarder is trusted not to issue a
  session-level `SET`" holds unchanged. The read-only root and the watchdog still matter: the
  root stops a `SUPER` login's `SET PERSIST` and the watchdog detects its `SET GLOBAL`.
- **2.5.x:** not measured, so this document makes no claim about it (it is not supported either).

Dolt 2.7.7 is the supported version and 2.3.5 is best effort
([DOLT.md](DOLT.md#supported-dolt-version)); 2.4.2 and 2.6.2 are measurements, not a support
statement. `test_dolt_semantics_int.py` runs only on 2.3.5 and 2.7.7 and fails on any other
version.

## Placement rule

**Hive databases are never co-hosted on the HQ server.** The HQ server hosts HQ data only; each
primary's hive server hosts that hive's databases only. Co-hosting would put a hive's FK epoch
fence behind a global that every HQ login can flip (on 2.3.5; on 2.7.7 every `SUPER` login).

## Read-only `DOLT_ROOT_PATH` (config templates)

`SET PERSIST` writes `$DOLT_ROOT_PATH/.dolt/config_global.json` through a temp file in the same
directory. Make that directory and file unwritable by the server's user and the write is refused
(measured on Dolt 2.3.5: `open .../config_global.json-<n>: permission denied`; the in-memory
value does not change either). On 2.7.7 the same refusal was seen for root by
`tests/test_dolt_globals_watchdog_int.py`. Dolt still needs `.dolt/eventsData` writable to start,
so that one subdirectory stays writable.

Templates in `deploy/dolt/`:

| File | Use |
|---|---|
| `hq-server.yaml.example` | HQ server config (HQ data only, LAN + TLS) |
| `hive-server.yaml.example` | a primary's hive server config |
| `beadhive-dolt-hq.service.example`, `beadhive-dolt-hive.service.example` | units with the read-only root |
| `beadhive-dolt-*-watchdog.{service,timer}.example` | the operator-run watchdog, every minute |
| `watched-globals.json` | the watched list (default shape) |

Provision (as the operator, not the service user), once per server:

```sh
install -d -m 0555 -o root -g root /etc/beadhive/dolt-hive/root/.dolt   # then make it 0555 last
install -m 0444 -o root -g root config_global.json /etc/beadhive/dolt-hive/root/.dolt/
install -d -m 0755 -o dolt -g dolt /etc/beadhive/dolt-hive/root/.dolt/eventsData
```

`config_global.json` carries the Dolt identity (`user.name`, `user.email`) and
`versioncheck.disabled` / `metrics.disabled`. Do all provisioning before locking the directory,
and change settings only by re-provisioning as the operator.

## The watchdog

`scripts/dolt_globals_watchdog.py` (stdlib only, shells out to the `dolt` client). It is
read-only against the server's variables: it alerts and exits non-zero, it **never** resets a
value. The password comes from `DOLT_CLI_PASSWORD`. The client needs its own writable
`DOLT_ROOT_PATH`; never point it at the server's read-only root.

```sh
dolt_globals_watchdog.py check --host H --port P --user U [--tls]       # exit 0 / 2 drift / 3 unverifiable
dolt_globals_watchdog.py persist --host H --port P --user U [--tls]     # SET PERSIST must be REFUSED
sudo -u dolt dolt_globals_watchdog.py root-check --root /etc/beadhive/dolt-hive/root
```

### The watched list is data

The default list is condition 16's, as amended by M13 (`bh-uhx2r`):

| Global | Expected | Why |
|---|---|---|
| `dolt_force_transaction_commit` | `0` | moves a violated merge's refusal from the merge to `DOLT_COMMIT` (`bh-uhx2r` E1) |
| `dolt_transaction_commit` | `0` | makes every transaction a Dolt commit |
| `read_only` | `0` | a writable primary or HQ server; availability (`bh-wtsrc` E4) |
| `max_connections` | `100` | the cap in `hive-server.yaml.example`; availability (`bh-wtsrc` E4) |

`dolt_allow_commit_conflicts` is **not** watched: on Dolt 2.3.5 and 2.7.7 it is session-only
and `SET GLOBAL` refuses it (`bh-uhx2r` E1), so it can never drift as a global. The watchdog covers
availability. A forced global is not an integrity breach of the fence: in 15 honest publish
paths under `dolt_force_transaction_commit=1` no stale write landed, because `DOLT_COMMIT`
checks constraint violations on its own (`bh-uhx2r` E1).

The same list is `DEFAULT_WATCHED` in the script, `deploy/dolt/watched-globals.json`, and
`beadhive.hive_forward.WATCHED_GLOBALS` (what `bh doctor` reads on a forwarding primary). A unit
test keeps the three equal.

- `--config FILE` replaces the whole list (`{"expect": {name: value}}`, see
  `deploy/dolt/watched-globals.json`).
- `--expect NAME=VALUE` adds or overrides one entry; `--drop NAME` removes one;
  `--no-defaults` starts empty.
- A deliberately read-only replica sets `read_only=1`.
- A server with another connection cap sets `max_connections` to it. The HQ template caps at
  200, so the HQ copy of the file expects `200`.

A variable that cannot be read as a global is reported `UNVERIFIABLE` (exit 3), never skipped
silently. Booleans compare as 0/1 (`ON`/`OFF`/`true`/`false` normalize).

### The persist check

The `persist` subcommand re-issues `SET PERSIST max_connections = <current value>`. With a
read-only root it is refused (pass). If it is accepted it alerts loudly (exit 2): the root is
writable, and the value written equals the current one, so the probe itself changes nothing
that matters.

**What a pass proves depends on the Dolt version and the login.** On 2.3.5 any login's refusal
comes from the read-only root. On 2.6.2 and 2.7.7 a login without `SUPER` is refused with `1227`
before the root is consulted, so the probe passes even against a **writable** root: run that way,
it does not test the root at all (`bh-e4l83j`, open). On 2.7.7 that is observed: the probe's
`1227` refusal on `beadhive-factory`, and the pass against a writable root reproduced in a
sandbox during review of `bh-9adc1`. On 2.6.2 it is inferred from the measured `1227` refusal of
a non-`SUPER` `SET PERSIST`; the probe was not run there. Only a `SUPER` login's pass tests the
root (the watchdog integration tests use root and pass on 2.7.7),
and `root-check` tests the same property statically. The probe does not distinguish the two
refusals; its output carries the server's refusal text, so a `1227` in it means the root was not
tested. The restart half ("a `SET PERSIST` does not survive a restart") is exercised on a
scratch server by `tests/test_dolt_globals_watchdog_int.py`, which starts a server with a
read-only root, attempts a persist, restarts it, and also shows the contrast: with a writable
root the persisted value does survive the restart.

## Upstream drafts

The bd and Dolt issue drafts are in `docs/upstream/` (`bd-writer-fencing-issues.md`,
`dolt-writer-fencing-issues.md`), marked "tracked internally, not filed upstream" (ADR
Decision 7).

## Reuse

B/M12 (`bh-g7dlo`) reuses the watchdog for forwarding primaries by pointing it at a primary's
hive server with its own `--config`, and `bh doctor` on a forwarding primary reads the same list
(see [FORWARD-WRITE-PATH.md](FORWARD-WRITE-PATH.md)). Deployment to the live HQ server and the
factory's hive server is C/O0, not part of this change.
