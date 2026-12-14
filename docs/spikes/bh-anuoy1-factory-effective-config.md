# Spike `bh-anuoy1` — how Python builds the effective config on the factory, and what native must reproduce

**Bead:** `bh-anuoy1` · **Seat:** `dev/native` · **Type:** research-only (no product code)
**Feeds decision on:** the M4 scope of epic `bh-3p67sy` (fleet-layer / HQ authority port) and the
`BH_DEV` / `BH_*` allow-list follow-up named in `bh-nv6v67`.

All `file:line` references are to this tree at `c3874173f` (`main`). Python paths are under
`src/beadhive/`, Rust paths under `crates/beadhive/src/native/`.

## Question

`bh-nv6v67` measured that on a factory-like host the native shim answers only `bh --version` (2.2 %
of calls) and that every other native verb delegates, so the M3 ports earn nothing there. On a
**trusted-mode, `hq.route: api`** host:

1. Where does the fleet layer come from: the HQ checkout's `fleet.yaml`, or the hq-service
   snapshot?
2. What is verified in `trusted` versus `signed` (enforce) mode?
3. What exactly does startup print on stderr?
4. How does the `hq-effective-config` digest cache work: inputs, invalidation, writer?
5. Which native verbs delegate, for which reason?
6. How many delegated calls per day is that, by the `bh-nv6v67` method?

## Method

Static read of the load path, plus two planted experiments. No real secret, no real `~/.beadhive`,
no real HQ and no real environment were read, executed or printed (key names only; the shell this
ran in exports no `BH_*`, `WS_*` or `PYTHON*` name, which I confirmed by name).

* **Source trace** from `cli_root._root` (`cli_root.py:355`) through `config.load()`
  (`config_store.py:989`) to the api plane (`hq_control_plane.py:3732`) and the hq-service verifier
  (`hq_service_verifier.py:112`), then the Rust loader (`native/config/mod.rs:164`) and its
  delegation reasons.
* **Planted world** (`docs/spikes/artifacts/bh-anuoy1/planted_effective_config.py`, driven by
  `run_planted.py`): a scratch `BH_HOME` whose host file has `hq.route: api`,
  `hq.authority_mode: trusted` and a planted `hq.api.floor_path`; an HQ checkout directory whose
  `fleet.yaml` deliberately **differs** from the stubbed hq-service snapshot; the snapshot itself
  stubbed at `hq_control_plane.attach_fleet_config` (so the route, mode, merge, validation, cache
  and banner are this checkout's real code, only the network read is faked). One Python process per
  scenario, so the cross-process cache is what carries state. Raw output:
  `artifacts/bh-anuoy1/results/planted-run.json`.
* **Invocations**: `bh-nv6v67`'s method, re-run on a **new window**, 2026-11-30 03:00Z to
  2026-12-14 03:00Z (14 days): `count_shapes.py` for the totals, the committed
  `shapes-classified.json` for per-shape native-or-delegate (probed by `bh-nv6v67` with the shipped
  shim and a planted payload-unreachable world), and a new `sim_cache_reuse.py` that replays the
  calls in time order against the cache. Only counts leave those scripts: no argv value, no
  transcript text.

## Evidence

### 1. Where the fleet layer comes from (data flow, with file:line)

```text
bh <verb>                                                             cli_root.py:355 _root
 ├ ctx.with_resource(process_load_memo)  one-shot verbs: one load per process   cli_root.py:372-375
 ├ _announce_authority_enforcement -> hq_authority_enforce.emit_banner          cli_root.py:380,258
 │                                                                    banner: hq_authority_enforce.py:624
 ├ _warn_* best-effort nudges (stale schema, missing fleet.yaml, literals, orca) cli_root.py:391-394
 └ verb body -> config.load()                                          config_store.py:989
     ├ _layer_key: stat(fleet_path()) + stat(config_path())  (memo key only)       :966
     ├ _load_uncached -> load_host() (HOST file, schema-validated)                 :523 / :202
     │    └ sql_selected -> _validated_selection (route api => selected)           :297 / :247
     │         └ configured_route: BH_HQ_ROUTE > hq.route > mode:api > sql        hq_port.py:421
     └ _load_sql(host)                                                             :551
         ├ _shared_effective(host)  cross-process cache lookup  (trusted only)     :773
         │    hit => payload returned, NO HQ contact
         ├ miss => _effective_sql_snapshot -> hq_tenure_cache / live read          :323
         │    └ attach_fleet_config -> api_control_plane.config_store()            hq_control_plane.py:3451
         │         └ ApiConfigStore.load_snapshot -> _bound_snapshot               :3732
         │              GET /config + GET /authority via the port; verifier        hq_service_verifier.py:112
         ├ _derive_sql: fleet.yaml parse + validate, reject host overrides,
         │              deep_merge(fleet, host), validate merged                   :577 / :350
         └ _remember_shared_effective -> _write_shared (owner-only, atomic)        :812 / :863
```

**The fleet layer on an api host is the hq-service snapshot, not the HQ checkout.**
`_validated_selection` returns "selected" for `route: api` (`config_store.py:247`), so
`_load_uncached` returns the HOST document untouched (`:531`) and `_load_sql` derives the fleet from
`snapshot.documents` (`:577`); `config.fleet_path()` (`config.py:305`, the checkout's `fleet.yaml`)
is read only as a stat in the memo key (`:966`). The planted `checkout` scenario shows it: with the
checkout's `fleet.yaml` saying `work.max_commits: 99` and `worktrees.ephemeral: false` and the
service snapshot saying `3` and `true`, the effective config carries `3` and `true`
(`work.max_commits_is_service_value: true`, and the entry was still **served from the cache**
after the checkout file was touched). An HQ checkout directory therefore has **no bearing** on the
Python answer on this route; the native loader nonetheless delegates on its mere existence (§5).

Two traps the planted run hit, both live on the factory: the HOST file must carry **no fleet-owned
key** (`schema_version`, `hq.mode`), or `load()` raises a `ConfigError` naming them
(`config_store.py:512`, `_derive_sql:577`); and the committed fleet document must itself say
`hq.mode: dolt-server` even on the api route (`_fleet_document`, `config_store.py:350-361`), or the
load fails with "committed HQ mode does not match SQL host binding".

The snapshot's validity window on the api route is the **plane's own constant**,
`API_CONFIG_VALID_FOR_S = 30.0` (`hq_control_plane.py:3560`, applied in `_snapshot`, `:3978`), because
hq-service states none. `docs/HQ.md#config-cache` says "the service's validity on the api route";
that is slightly off (a doc fix, not a behaviour question).

### 2. Trusted versus enforce (what is verified)

Mode resolves in one place (`hq_authority_enforce.py:79`): `BH_HQ_AUTHORITY_MODE` > deprecated
`BH_HQ_AUTHORITY_ENFORCE=false` (forces trusted, prints a deprecation line) > host
`hq.authority_mode` (or the operator settings file) > `inherit`, which follows the fleet default the
host has learned (`fleet_default`, `:332`, from `<hq_home>/state/hq-fleet-authority-mode.json`). An
invalid value fails closed to `signed` with one stderr line.

| Check | `trusted` | `signed` (enforce) | Where |
|---|---|---|---|
| authority envelope present and well-formed | yes | yes | `hq_service_verifier.py:112-118` |
| operator **signature** on the authority record | **not verified** (any non-empty signature, or the unsigned trailer, is accepted) | verified against `hq.api.operator_public_key`; unset key refuses | `:121-125`, `_verify_signature` `:131` |
| authority/policy **expiry** | not enforced (heartbeat snapshots look 24 h ahead) | enforced | `hq_authority_enforce.py:244-248` |
| `GET /config` bound to the separate `GET /authority` (same head, same record) | **yes** | yes | `hq_api_eligibility.py:143`, `hq_control_plane.py:3739` |
| backend/generation pin (`record.backend_identity`, `generation`) | yes | yes | `hq_service_verifier.py:127-130` |
| restore floor monotonic (sequence never below) and append-only descent from the floor head | yes | yes | `_check_floor` `:153`, `_check_descent` `:198` |
| config documents digest to `documents_sha256` | yes | yes | `hq_control_plane.py:4002` |
| fleet default learned from the bound snapshot | only a host **pinned** `trusted` adopts a trusted default (`observe_pinned_fleet_default`) | `observe_fleet_default(authorised=True)` | `:3751-3754` |
| degrade to a cached verified snapshot when the service is down (hive-local reads only) | yes, `<=30 s` old and floor unmoved | refused ("no cached fallback in signed authority mode") | `_snapshot_or_cached` `:3834` |
| **cross-process effective-config cache** | **used** | **never used or written** | `_shared_key` `config_store.py:734` |

So trusted mode drops exactly the signature, expiry and config-head-binding checks; it keeps the
floor, the descent check, the digest, the envelope-to-authority binding and the pin. `docs/HQ.md`
states the same ("HQ write access is admin on such a frame").

### 3. The stderr banner and warnings startup prints

Order is `_root` order (`cli_root.py:380-394`), all on stderr, all skipped for `--help` /
completion (`_is_help_or_completion_invocation`) except the banner, which prints before help.

1. **Trusted banner**, once per process, flushed first (`hq_authority_enforce.py:55-58`, `:624`).
   Exact text, as observed in the planted run (`results/planted-run.json`) and in this seat's own
   `bh work brief` output:

   ```text
   ⚠ HQ authority mode is TRUSTED on this frame — authority, heartbeat and config are not signature-verified (BH_HQ_AUTHORITY_MODE / hq.authority_mode; see docs/CONFIGURATION.md)
   ```

   `signed` prints nothing (planted `signed` scenario: 0 stderr lines). The same line is printed
   from the host-daemon (`host_daemon_entrypoint.py:19`) and frame-bridge (`frame_bridge_runtime.py:806`)
   entrypoints.
2. **Legacy forms** (only if `BH_HQ_AUTHORITY_ENFORCE=false`): the longer
   `⚠ HQ authority enforcement DISABLED on this host — unsupported, dev/prototype only (...)`
   banner (`:36-39`) and `warning: BH_HQ_AUTHORITY_ENFORCE is deprecated; use ...` (`:61-64`, `:100`);
   an invalid mode prints `error: ... must be one of signed|trusted|inherit ...; failing closed to
   signed` (`:114`); an invalid enforce value exits 2 (`cli_root.py:267-271`).
3. **Config nudges** through the structured logger (`config._warning`, `config.py:78`), each once:
   stale `schema_version` (`config_policy.py:52`; on an api host it reuses the already-loaded
   effective config via `remembered_effective`, `config_store.py:978`, else it does a second
   snapshot read), out-of-range literals (`config_edit.py:212`), retired `orca.worktrees`
   (`config_services.py:609`). **Missing `fleet.yaml` never fires on an api host**
   (`config_policy.py:99` returns early when SQL/api is selected).
4. **Degraded-read warning** (only when the service is down and a hive-local `bh bd` read falls
   back to the cached snapshot, once per floor path): `⚠ <error>; using the cached verified HQ
   config <rev12> (<age>s old) for this hive-local command` (`hq_control_plane.py:3834`).

On a healthy factory the steady-state stderr is the banner alone. Agents see it: it leads the
output of every delegated command (this seat's `bh work brief` printed it above the brief). A native
port that answers without Python **does not print it** unless it reproduces it; stdout parity alone
is not output parity on this host.

### 4. The `hq-effective-config` cache: inputs, invalidation, writer

* **Where**: `<BH_HOME>/state/hq-effective-config/` (`config_store.py:638`, `_shared_dir:692`),
  directory `0700`, one `<sha256(code|host)[:32]>.json` per (installed code, HOST layer), entries
  `0600`, written by temp-file + `os.replace` (`_write_shared:863`), the 16 newest kept
  (`_prune_shared:888`). A second file, `host-<code[:32]>.json`, lists up to 8 HOST byte digests this
  code has schema-validated (`_host_validated:935`); it is independent of the route and of the mode.
* **Who writes**: only Python, only `_remember_shared_effective` (`:812`) at the end of a `_load_sql`
  that did a **live verified** read (`snapshot.fetched_at >= read_started`, so a tenure-cache or
  degraded snapshot never seeds, `:830`) with no fleet transaction active, `trusted` mode, and an
  unmoved restore floor between before and after (`:840`). On the SQL route it also requires
  the floor head to equal the snapshot revision (`:842-848`). **Native never writes an entry**; the
  native `config set/unset` only *drops* them (`ops/config_write.rs:102`, mirroring `save_host`).
* **Entry content** (key names from the planted run): `schema, code, route, host, authority_mode,
  floor_path, floor, revision, fetched_at, valid_until, payload, payload_sha256`. `payload` is the
  merged effective config as JSON.
* **Inputs a hit must match** (`_shared_effective:773`): the file is an owner-only regular file
  (opened `O_NOFOLLOW`, `fstat` on the descriptor, `_owner_only_bytes:702`) and parses; schema and
  every key field equal now: `code` (digest of every `.py` file path+size+mtime of the package and
  the `purelib` mtime, `_code_identity:661`), `route`, `host` (sha256 of the validated HOST mapping),
  `authority_mode == "trusted"`, `floor_path`; `floor` equals the sha256 of the restore-floor file's
  current bytes (that file must also be owner-only); `payload_sha256` matches; and
  `fetched_at <= now < valid_until` with `valid_until - fetched_at <= 300 s`. Requires an absolute
  `hq.api.floor_path` (or `hq.sql.floor_path`); without one, no key, no cache (`:743`).
  `BH_HQ_CONFIG_CACHE=off|0|false|no` turns it off (`:652`).
* **Invalidation**, as exercised in the planted run (`results/planted-run.json`):

  | Event | Result | Mechanism |
  |---|---|---|
  | live read, empty cache | seeds an entry (30.0 s validity, mode `0600`, dir `0700`) | `:812` |
  | second process inside the window | **0 live reads**, served from the entry | `:773` |
  | HQ-checkout `fleet.yaml` touched | still a hit (not an input) | not keyed |
  | HOST file edited | miss (new file name: the key's `host` digest changed), live read | `:757` |
  | restore floor rewritten (raised) | miss, live read, entry rewritten | `floor` digest |
  | clock past `valid_until` | miss, live read | `:803` |
  | `BH_HQ_AUTHORITY_MODE=signed` | miss, live read, nothing read from or written to the cache | `_shared_key` returns `None` |
  | fleet publish or any host config write on this host | **every** entry deleted (`*.json`) | `clear_load_cache:482`, `_drop_shared_effective:954` (callers `config_store.py:442,1067,1090,1115,1146,1236,1284,1308`, and `config_publish_signal`) |
  | revision published from another host | learned when the 30 s window ends | by design (`docs/HQ.md#config-cache`) |

* **What is NOT cached**: `load_fleet()` (fleet-scope editors, registry, write policy) still reads
  the snapshot live once per process; fleet transactions neither read nor write the cache; the
  authority/eligibility reads are separate.
* **Read cost today** (documented, not re-measured here: no real service): a live read is two port
  calls (`GET /config`, `GET /authority`) plus a locked, fsync'd floor write
  (`hq_service_verifier._check_floor`) and a possible `GET /history`; a hit is a handful of syscalls.

### 5. Which native verbs delegate, and why

The native catalogue owns 10 operations (`bd` reads, `config get/set/unset`, `hive context`,
`work brief/issue/list/ready`, `worktree path`) plus `bh --version`, which is answered by the shim
with no config at all (`native/mod.rs:84`, tried before recognition). Every other operation takes
no native path. Every owned operation except `--version` calls the same loader first
(`config::load`, `native/config/mod.rs:164`; call sites `ops/config_get.rs:36`,
`ops/work_read.rs:70`, `ops/bd.rs:312`, `ops/config_write.rs:109`, `hive_context` prelude), so each
**loader reason below delegates the whole owned set at once**:

| # | Reason (loader order) | Where | Fires on a trusted+api factory? | Verbs affected |
|---|---|---|---|---|
| R1 | `BH_NATIVE=0` or any other `BH_NATIVE` value | `native/mod.rs:97` | no (operator opt-out only) | all, `--version` too |
| R2 | an env variable the allow-list lacks: any `BH_*` outside the 15 names, `WS_*`, `PYTHON*`, completion vars, a duplicate name | `native/env.rs:104-131`, list `:25` | **depends on the seat's environment.** `BH_DEV` (identity, `identity.py:278`), `BH_DEBUG`, `BH_BD_PASS_ENABLED`, `BH_HQ_AUTHORITY_MODE`, `BH_HQ_ROUTE`, `BH_HQ_CONFIG_CACHE` are all outside it. This developer seat exports none (names checked); whether the factory's other seats export `BH_DEV` is **unverified** and is what the counter (`bh-fveysw`) will answer | all but `--version` |
| R3 | `~/.ws` exists and `BH_HOME` is unset | `config/mod.rs:168-174` | no if `~/.beadhive` is current (not probed against the real home) | all but `--version` |
| R4 | an HQ-checkout path (`BH_HQ`, else `<home>/hq`) **exists** | `config/mod.rs:118,177` | **yes** (a factory has an HQ checkout dir), although on `route: api` Python ignores its `fleet.yaml` (§1) | all but `--version` |
| R5 | `<home>/state/hq-fleet-authority-mode.json` exists (a learned fleet default) | `config/mod.rs:58,180` | **yes on a trusted fleet**: written by `record_fleet_default` (`hq_authority_enforce.py:390`) when a trusted default is learned or pinned | all but `--version` |
| R6 | host document outside the strict native subset: **any `hq` section** (also `otel`, `log`, `plugins`, `orca`, `git_workspace`, unknown keys) | `config/subset.rs:311`, header `:14` | **yes, certainly.** `hq.route: api` and `hq.api.*` live in the host file; an api host cannot omit the section | all but `--version` |
| R7 | per-op: `bd` descriptor/passthrough/forward-marker checks (`ops/bd.rs:309-352,532`), mutating or unlisted `bd` verbs, `config get --scope fleet`, keys with a per-hive view, `config set/unset` on fleet-owned/`hq`/`plugins` keys or `--scope fleet` (`config_get.rs:79,100`, `config_write.rs:176,194`), `GIT_*` vars for `hive context` (`hive_context.rs:90`), help/unknown flags (`argv.rs:74-187`) | per op | partly: by design for writes and help | the named verb only |

On the factory, **R6 alone is sufficient and certain**; R4 and R5 are independent additional gates;
R2 is the unknown. Removing R4 and R5 without R6 changes nothing; removing R2, R4, R5 and R6 is the
"HQ-less" ceiling of `bh-nv6v67`. Note R4 is an **over-delegation** for the api route (the checkout
is inert there, §1) whereas on `route: sql`/`git` it is correct. R5 is also over-broad: it delegates
for the file's existence, whatever mode it names.

What a native answer would have to reproduce to retire R4-R6 (the content of `config_store.load`
for this host):

1. route selection (`BH_HQ_ROUTE` > `hq.route` > `hq.mode: api` > sql);
2. the authority mode and, if `trusted`, the **banner on stderr** (§3), or an explicit decision to
   drop it for native answers;
3. the HOST layer (already native) plus the **fleet layer** from the api snapshot, deep-merged with
   the fleet-key override check and validation of the merge (`_derive_sql`);
4. for the fleet layer, either the live verified read (HTTP over a unix socket or mTLS, the
   envelope binding, the floor lock and descent check: large) or **reading the cache entry**
   (small: `_owner_only_bytes`, JSON, the five key comparisons, the floor digest, the clock);
5. the host's other startup nudges (stale schema, literals, orca) when their conditions hold.

The cache's `code` key is the obstacle to a native reader: it digests the Python package's file
mtimes and the installed environment's mtime, which only Python can compute (`_code_identity`,
`config_store.py:661`). A native reader would need a different payload-identity input, for example the
release stamp the shim already holds, and Python would have to write it.

### 6. Estimate of delegated invocations per day

`bh-nv6v67` method, window 2026-11-30 to 2026-12-14 (14 days): 6,306 `bh` invocations in 1,092
transcript files (about **450 a day**; 1,724 main-session and 4,582 seat calls). Shapes were matched
to `bh-nv6v67`'s `shapes-classified.json` (a shape's HQ-less native or delegate verdict from the
shipped shim, payload unreachable). The 2,924 calls whose shape is not in that file are verbs that
have no native port at all (`work refine/claim/resume/approve/assign/bounce/show`, `plan show`, ...)
and delegate on any host.

| Bucket | Calls (14 d) | Per day | Share |
|---|--:|--:|--:|
| all `bh` calls | 6,306 | 450 | 100 % |
| answered natively **today on the factory** (`--version` only) | 131 | 9.4 | 2.1 % |
| **delegated today on the factory** | 6,175 | **441** | 97.9 % |
| &nbsp;&nbsp;of which Python by design (no port: 2,924; owned family but a write, help or odd argv: about 743) | 3,667 | 262 | 58 % |
| &nbsp;&nbsp;of which delegated **only because of factory conditions** (R2, R4-R6) | 2,381 | **170** | 37.7 % |
| &nbsp;&nbsp;of which uncertain (argv could not be rebuilt faithfully) | 127 | 9 | 2.0 % |
| native-answerable HQ-less (the ceiling, incl. `--version`) | 2,512 | 179 | 39.8 % |

The 170 recoverable calls a day are dominated by `work issue` (about 100 a day), `work brief`,
`bd show`, `config get`, `bd comments`. At the measured delegated cost of 1.7 to 3.2 s a call
(`bh-nv6v67` §1, §2) that is roughly **5 to 9 minutes of agent wall time a day**, small next to the
heavy `work claim/approve/refine/assign` verbs that M3 does not port. These are transcript-visible
calls only: host-daemon, loop, hook and subprocess `bh` invocations are not counted (`hive context`
hooks in particular), so the true number is higher.

**How much of that a native cache reader would answer.** `sim_cache_reuse.py` replays the calls in
time order against the one host-wide entry: valid for `TTL` seconds after the last Python process
that read live; a native-answerable call is answered natively while the entry is valid and never
seeds it; any other call runs Python, reusing a valid entry or reading live and re-seeding.

| Scenario (api route, 14 d; the replay saw 6,312 calls, a few minutes after the count above) | Native-answered per day | Share of all calls | Share of the 2,513 eligible | Python live reads per day |
|---|--:|--:|--:|--:|
| today (R2/R4-R6 delegate everything) | 9.4 (`--version`) | 2.1 % | 5.3 % | 207 |
| native cache reader, `TTL = 30 s` (the api plane's real window) | **91** | **20.2 %** | **50.8 %** | 207 (unchanged) |
| native cache reader, `TTL = 300 s` (what-if: the SQL `cache_ttl` ceiling) | 139 | 30.7 % | 77.2 % | 81 |

Reading it: with the 30 s window, a cache reader recovers about half of the HQ-less ceiling (91 of
179 a day) and costs **no extra HQ reads**, since the Python calls in between still re-seed. The
live-read figures assume the cache is enabled and working on the factory (a configured absolute
`hq.api.floor_path`, `trusted`); with it off, every one of the 441 delegated calls a day is a live
read. By verb at 30 s: `work issue` 770, `work brief` 129, `bd show` 105, `config get` 77, `bd
comments` 67, `worktree path` 42, `work ready` 33, `work list` 29, `bd search` 19, `bd list` 5 over
the 14 days (`results/sim-cache-reuse.json`).

**Limits.** One window, one host, lexical shell parsing, transcript-visible calls only; the
simulation treats the 14-day stream as one host and ignores daemon-side seeding (which would raise
the native share); whether the factory's seats export `BH_DEV` is not established (names of this
seat only), so R2 is left as a stated unknown rather than counted; the factory's actual
`hq.api.floor_path`, state file and HQ directory were not inspected (the real home was not read), so
R4-R5 are inferred from the code and the documented trusted posture; the live-read cost is taken from
the documents, not measured against a service.

## Verdict — **GO**

The Python path is fully mapped and a bounded native subset of it is reproducible. The factory gain
is gated by **three independent native gates (R4, R5, R6), not by one**, plus an environment unknown
(R2); the largest single lever is not a full HQ authority port but a **native reader of the existing
trusted-mode cache entry**, which recovers about half of the HQ-less ceiling (about 91 calls a day,
20 % of all calls, against 9 a day today) with no extra HQ traffic. The full verified read is a much
larger port with a smaller marginal gain (the other half is calls that fall outside the 30 s window).

## Recommendation

1. **Do the cache-reader port first (M4 tier 1, narrow).** Native reads
   `<home>/state/hq-effective-config/*.json` read-only and answers when the entry matches (the five
   key fields, the floor digest, `payload_sha256`, the clock); on any miss or doubt it delegates and
   Python re-seeds. Required changes, all in the loader, in this order:
   * replace the three blanket gates with their precise forms: R6 admits an `hq` section whose route
     is `api` and mode is `trusted` (and stays refused otherwise); R4 stops delegating on the
     directory when the host selects `route: api`; R5 stops delegating when the learned mode is
     `trusted` and the host's own mode is `trusted`;
   * give the cache a payload-identity key native can compute (the release stamp the shim holds) in
     place of the file-mtime digest `_code_identity`, written by Python, so both sides agree;
   * reproduce the **banner** on native answers (stderr, first), or record the decision to drop it
     (agents and hooks currently see it on every command);
   * keep native from ever writing an entry; keep the existing native drop on host writes.
2. **Resolve R2 with the counter, not a guess.** `bh-fveysw` (`BH_NATIVE_COUNTER`) is the evidence:
   if seats export `BH_DEV`, the allow-list needs a deliberate `BH_DEV` port (it feeds identity), and
   `BH_HQ_CONFIG_CACHE`, `BH_HQ_AUTHORITY_MODE` and `BH_HQ_ROUTE` need either an allow or a reading.
3. **Do not make the `signed` path native in this tier.** It is never cached; every call needs a live
   signature-verified read, which is the large port with no cached shortcut.
4. **Fix `docs/HQ.md#config-cache`**: the api route's validity is the plane's own 30 s
   (`API_CONFIG_VALID_FOR_S`), not "the service's validity".
5. **Quote the factory delegated cost honestly** as Python startup (1.6 to 3.0 s) plus, on a cache
   miss, one live HQ read; `bh-nv6v67`'s factory-like world had no hq-service, so its delegated
   numbers exclude the live read.
6. **Verify R4/R5 on the factory** with `bh-fveysw` or an operator-run read-only `ls` of
   `<home>` and `<home>/state` (names only); this spike deliberately did not read the real home.

## Reproduce

```sh
# planted worlds (the checkout python; one process per scenario, stderr kept)
.venv/bin/python docs/spikes/artifacts/bh-anuoy1/run_planted.py > docs/spikes/artifacts/bh-anuoy1/results/planted-run.json
# invocation share and cache-reuse replay (reads transcript counts only)
python3 docs/spikes/scripts/bh-nv6v67/count_shapes.py --days 14 --out /tmp/counts.json
python3 docs/spikes/artifacts/bh-anuoy1/sim_cache_reuse.py --ttl 30 --ttl 300
```
