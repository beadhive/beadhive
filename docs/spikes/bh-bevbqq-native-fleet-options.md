# Spike `bh-bevbqq`: three native fleet-config options for HQ hosts

**Bead:** `bh-bevbqq` · **Seat:** `dev/native` · **Type:** research only (no product code)
**Molecule:** `bh-l0nrpj` · **Feeds:** the decision bead `bh-mkjcyc`
**Builds on:** [`bh-anuoy1`](bh-anuoy1-factory-effective-config.md), which maps how Python builds the
effective config on a trusted, `hq.route: api` host and lists the native loader's gates R1 to R7.

All `file:line` references are to this tree at `28449b976`. Python paths are under `src/beadhive/`.
Rust paths are under `crates/beadhive/src/`. Artifacts are under
[`artifacts/bh-bevbqq/`](artifacts/bh-bevbqq/).

## Question

On a trusted-mode, `hq.route: api` host such as the factory, what is the narrowest correct way for
native commands to answer instead of delegating? This spike compares three options:

* **(a) Native trusted-mode reader.** Native reads the same fleet inputs that Python reads in trusted
  mode, merges them and prints the banner byte for byte.
* **(b) Snapshot contract.** Python writes an effective config that is already merged and validated,
  and stamps it with digests. This extends the `hq-effective-config` cache. Native answers from the
  entry only while every input digest still matches, and delegates otherwise.
* **(c) Full native HQ authority verification.** Native verifies the authority over the hq-service api
  route in enforce (`signed`) mode. The SQL and Git HQ paths are out of scope because they are
  retiring (`bh-ew6w2g`).

For each option the spike covers correctness risk (stale or unsigned answers), parity with Python,
effort, and which hosts it helps (trusted or enforce). It also covers when a native answer could
differ from Python's and how each option fails closed.

## Method

The spike combined a static read of the code with a planted world. Nothing real was read, executed or
printed: no real `~/.beadhive`, no real HQ, no real secret and no real environment. Every
subprocess ran under `env -i` with a planted `HOME`, `BH_HOME` and `BH_CONFIG`. Output contains key
names, verdict words, planted values and timings only.

* **Planted factory-like world** ([`world.py`](artifacts/bh-bevbqq/world.py)). It has a host
  `config.yaml` with `hq.route: api`, `hq.authority_mode: trusted`, a planted `hq.api.unix_socket`,
  an absolute `hq.api.floor_path` and an `initial_revision`. Like the factory, it also has an HQ
  checkout directory (R4) and a learned fleet-default state file (R5). Its host document is outside
  the native subset (R6). The fleet carries twelve planted hives. The first attempt put them in the
  host file, and the real loader refused them: `managed_repos` is a **fleet-only key**
  (`config_store.py:1334`). On an HQ host, the hives therefore exist only in the fleet layer.
* **Planted hq-service** ([`stub_hq_service.py`](artifacts/bh-bevbqq/stub_hq_service.py)). It is an
  HTTP/1.1 server on a unix socket that serves `GET /authority` and `GET /config` under one
  **unsigned** authority record. A trusted host verifies the response through this checkout's real
  adapter, verifier, binding, floor and documents digest. Unlike `bh-anuoy1`, nothing in-process is
  stubbed, so the whole real live-read path runs.
* **Prototype, Python half (option b)**
  ([`write_native_entry.py`](artifacts/bh-bevbqq/write_native_entry.py)). It runs the real
  `config.load()` and captures the real banner text. It then writes a `native-…json` entry next to
  the Python entry, with a payload identity, an environment digest, a digest for each input file (or
  a record that the file is absent), the snapshot's own validity window, the merged payload, and the
  stderr lines.
* **Prototype, native half** ([`proto-reader.patch`](artifacts/bh-bevbqq/proto-reader.patch)).
  It is a standalone crate that opts out of the workspace and was built offline into a scratch
  target. It is committed as a patch, applied outside the tree, so no `.rs` or `Cargo.toml` file
  joins the repository (the same precedent as `artifacts/bh-1dj9x.2/pants-prototype.patch`). It
  has three subcommands:
  * `get` is option (b): an owner-only read, every digest re-checked, the clock window checked, then
    the banner and the value printed, or exit 3 with a delegation reason.
  * `live-io` is the I/O floor of options (a) and (c): the two GETs over the socket, the envelope
    binding, the documents digest, and the restore-floor custody step (flock, read, temp write,
    fsync, rename, directory fsync). It does no YAML parsing, merge, validation or signature check.
  * `code-identity` recomputes Python's `_code_identity` (`config_store.py:661`).
* **Bench** ([`bench.py`](artifacts/bh-bevbqq/bench.py) →
  [`results/bench.json`](artifacts/bh-bevbqq/results/bench.json)). It times the real Python CLI of
  this checkout (`.venv/bin/bh config get work.max_commits`) with the cross-process cache off and on.
  Each Python call is classified as a cache hit or a live read by whether the stub saw a request. The
  bench also times the native reader (200 hits, 50 misses) and `live-io` (50 runs on tmpfs, 50 with
  the floor on ext4). It then runs ten stale-answer scenarios, each probing the native reader and
  then Python.

**Planted, and not representative:**

* The checkout is an editable install, so the payload stamp is planted and the entry says
  `editable: false` for the prototype only.
* The service is local, so a network round trip to a remote hq-service is not in any number.
* Native times include `fork`/`exec` from the Python harness, but not the shipped shim's own startup.
  `bh-nv6v67` measured native config verbs at 6 to 16 ms end to end.

**Reproduce:**

```sh
# a short world path (a unix socket path must fit in 108 bytes); the disk dir is git-ignored
(cd <scratch> && git apply "$OLDPWD/docs/spikes/artifacts/bh-bevbqq/proto-reader.patch")
CARGO_TARGET_DIR=<scratch>/t cargo build --offline --release \
  --manifest-path <scratch>/proto-reader/Cargo.toml
python3 docs/spikes/artifacts/bh-bevbqq/bench.py <short-scratch>/w target/bvq-disk \
  <scratch>/t/release/bvq-proto-reader > docs/spikes/artifacts/bh-bevbqq/results/bench.json
```

## Evidence

### 1. Measurements on the planted world

| What (planted trusted + api host) | n | Median | Min to max |
|---|--:|--:|--:|
| Python `bh config get`, cache **off** (every call a live trusted read) | 8 | **3,511 ms** | 3,369 to 3,919 ms |
| Python `bh config get`, cache on, **hit** | 12 | **3,052 ms** | 2,912 to 3,305 ms |
| Python `bh config get`, cache on, live read (window ended mid-run) | 2 | 3,845 ms | 3,675 to 4,016 ms |
| **(b)** native `get` from the stamped entry, hit | 200 | **2.70 ms** | 1.73 to 3.82 ms |
| **(b)** native `get`, miss (input digest changed), decision to delegate | 50 | 2.58 ms | 1.70 to 3.45 ms |
| **(a)/(c) I/O floor**, `live-io`, restore floor on tmpfs | 50 | 2.81 ms | (GETs 1.34 + 1.24, floor 0.17) |
| **(a)/(c) I/O floor**, `live-io`, restore floor on ext4 | 50 | 7.67 ms | (GETs 1.52 + 1.28, floor **4.67**) |
| Native recompute of Python's `code` key (675 `.py` files) | 20 | 7.64 ms | equal to Python's digest: **yes** |
| Python `_code_identity()` in-process, for comparison | 1 | 7.63 ms | |

Reading the table:

* **A Python cache hit still costs about 3 s.** That is interpreter and CLI startup. The live read
  adds only about 0.5 to 0.8 s on top (two GETs, floor custody, `fleet.yaml` parse, merge,
  validation). The cache's saving for Python is small. Its value for native is that it is a verified
  answer a reader can trust **without starting Python**.
* **Performance does not decide between the options.** Each native option answers in milliseconds:
  about 3 ms for (b), at least 3 to 8 ms for (a) and (c) plus the parse, merge and validation that
  were not prototyped, plus the network on a remote route. All three are about 400 to 1,000 times
  faster than Python. The deciding factors are correctness, parity and effort.
* **The fsync on the restore floor dominates the live-read I/O floor on a real disk** (4.7 of
  7.7 ms). Option (a) and option (c) would make native a **writer** of that security state.
  Option (b) never writes.
* **Native can recompute the cache's `code` key byte for byte** (675 files, digest equal, 7.6 ms).
  This removes the obstacle that `bh-anuoy1` §4 named ("only Python can compute it"). The cost is
  that it would roughly triple the native hit time (about 3 ms to about 10 ms).
* **The banner is reproduced byte for byte.** The native stderr equals Python's
  (`native_stderr_equals_python: true`). On a healthy run, Python's stderr is the banner alone,
  whether the read was live or cached (checked with the cache off and on).

### 2. Option (a): a native trusted-mode reader on the api route

**What it must reproduce.** On the api route, a trusted read means all of the following, with no
cached shortcut:

* An HTTP client over a unix socket **or mTLS** (`hq_service_adapter.py:1209-1231`).
* The envelope-to-authority binding (`bind_envelope`, `hq_api_eligibility.py:143`).
* The pin and generation checks, the documents digest (`hq_control_plane.py:3978`) and floor
  custody (`hq_service_verifier.py:153`). Floor custody means a flock, a monotonic sequence and an
  fsync'd floor write.
* For a moved head:
  * the append-only history walk (`:222`);
  * the same-sequence provisioning rule (`:269`);
  * a per-row release-catalog verification over another route (`:291`).
* The `fleet.yaml` parse (ruamel), the fleet and merged-document validation against the Pydantic
  contract plus the cross-field validators (`config_store.py:158` →
  `hq_document_validation.py`, 562 lines), the fleet-only override refusal (`:1334`) and the deep
  merge (`:577`).
* The **side effects** of a live read:
  * learning the fleet default and trust profile (`hq_authority_enforce.py:432`; the planted run
    wrote `hq-fleet-trust-profile.json`);
  * the degraded-read snapshot (`hq_control_plane.py:3766`);
  * the cross-process entry itself (`config_store.py:812`).
* The authority-mode resolution (`hq_authority_enforce.py:79`) and the banner (`:624`).

| Dimension | Finding |
|---|---|
| Correctness risk | **High: stale or unsigned answers, and the floor.** In trusted mode nothing is signed, so a native bug in the binding, floor or descent checks is accepted silently. Native would also write the restore floor and the learned-state files that Python treats as security state, so a divergent native writer can move Python's floor or fleet default. |
| Parity | **Weak by construction.** There are two implementations of parse, validate and merge, and the native YAML reader is a strict subset (`native/config/subset.rs:311`), so a real `fleet.yaml` would often delegate. Native would also read **live** while the next Python command reads Python's **cache**. Within one 30 s window, consecutive commands could then give different answers (native fresher than Python). |
| Effort | **L to XL.** HTTP over a unix socket plus TLS (the TLS stack is off by default under ADR A12; `Cargo.toml:56,89` keeps `ureq`/`rustls` behind `uv-download`), the verifier (331 lines), the derivation, the validator port, the state side effects and the degraded semantics. |
| Hosts helped | Trusted api hosts (the factory and frames). Not signed hosts. |
| Calls answered | Up to the HQ-less ceiling, about **179 a day** on the factory (`bh-anuoy1` §6). That is about 88 more a day than (b), but each one is a live HQ read: up to about **+170 hq-service reads a day** on top of Python's 207 (+80 %), unless native also writes the cache. |
| Fails closed | It can delegate on any refusal or doubt. However, a live read that advanced the floor before delegating has already changed shared state (the change is monotonic, so it is not unsafe, but Python then runs a second live read). |

### 3. Option (b): a digest-stamped snapshot that Python writes and native only reads

**How the prototype works.** Python keeps doing the whole verified read. After a **live, verified**
read, the existing writer (`_remember_shared_effective`, `config_store.py:812`) would also record
what native needs. Native reads the result, re-checks every input and answers. On any doubt it
delegates, and the next Python call re-seeds the entry. The prototype entry carries these fields:

* `schema` and `payload_record_sha256` (the shim's `.bh-stamp` hash, `stamp.rs:1-23`);
* `editable` and `env_sha256` (the values of `BH_HOME`, `BH_CONFIG`, `BH_HQ` and `HOME`, which
  select the files read);
* `inputs[]`: `{path, owner_only, sha256 or null}` for the host config bytes, the restore floor, the
  learned fleet-default state file and `~/.ws`;
* `fetched_at` and `valid_until`, copied from the Python entry;
* `payload` and `payload_sha256`;
* `stderr[]`, the exact lines startup printed (the banner).

| Dimension | Finding |
|---|---|
| Correctness risk | **Low.** Native only reads an owner-only file (`O_NOFOLLOW`, then `fstat` on the descriptor, as `_owner_only_bytes` does at `config_store.py:702`) that Python wrote after a verified read. Native never writes a floor, state or entry, so it cannot move shared security state. Its answers are exactly as stale and as unsigned as Python's own cache hits (§6). |
| Parity | **Exact by construction, if the native key is at least as strict as Python's** (§6). The answer bytes are Python's own payload, and the stderr bytes are what Python printed. Planted: 10 of 10 scenarios had native either answering Python's value or delegating. None answered differently. |
| Effort | **S to M.** Python: extend the entry (schema 2), about 100 lines plus tests, in the writer that already exists. Native: a reader of about 250 to 350 lines; loader changes so that R4, R5 and R6 are waived **only on an entry hit**; an audit of every native op's keys against a merged payload (for example `managed_repos` now comes from the fleet); and oracle conformance tests (ADR Decision 9). Prototype: about 180 Rust lines for the reader (`get` and its helpers) plus 100 Python lines for the writer. |
| Hosts helped | **Trusted hosts only.** Python never writes or reads the cache in `signed` mode (`_shared_key` returns `None`, `config_store.py:745-750`), by design (`bh-anuoy1` §2). |
| Calls answered | About **91 a day** on the factory with the api route's real 30 s window (`bh-anuoy1` §6 replay), against 9 a day today. It adds **no HQ reads**. |
| Fails closed | Any missing, unparsable, group- or world-readable or symlinked entry delegates. So does any changed input, an expired window, a changed payload or environment, or an unknown schema. All ten planted scenarios delegated or answered Python's value (§6). |

### 4. Option (c): full native verification over the api route (enforce mode)

Option (c) is option (a) plus the signed-mode checks:

* Ed25519 verification of the authority record under the host-pinned operator key
  (`hq_service_verifier.py:133`, `hq_sql_signatures.py:191`). This needs a new crypto dependency and
  `ssh-ed25519` key-line parsing.
* A canonical JSON that matches Python byte for byte. `canonical` (`hq_sql_signatures.py:52`) is
  `json.dumps(sort_keys=True, separators=(",", ":"), allow_nan=False)` with `ensure_ascii`. The
  crate's Python-compatible formatter (`wire/pyjson.rs:7`) already does `ensure_ascii`, but keeps
  insertion order, so it would need a key sort.
* Authority and policy expiry.
* Learning the fleet default from an *authorised* snapshot (`hq_authority_enforce.py:446`).

| Dimension | Finding |
|---|---|
| Correctness risk | **Highest: unsigned answers.** A verification bug lets native accept a forged or expired authority that Python refuses, which is a security regression on exactly the hosts that opted into enforcement. |
| Parity | As (a), plus the byte parity of canonical JSON and the order of refusals (`hq_service_verifier.py:133-150` deliberately refuses unsigned before the missing key). |
| Effort | **XL**: everything in (a), plus crypto, canonical JSON and the expiry rules. |
| Hosts helped | **Signed hosts only.** It is the only native path for them, because a signed host has no cached shortcut. The fleet's documented posture is the trusted profile, and this spike knows of no api host running `signed` today. That was not verified per host. |
| Calls answered | None on the factory, which is trusted. On a signed host, every eligible call, each one a live, signature-verified read. |
| Fails closed | Same as (a). A signature failure must delegate, not answer. |

### 5. The three options side by side

| | (a) native trusted read | **(b) Python-written snapshot** | (c) native signed verification |
|---|---|---|---|
| Correctness risk | High (native writes floor and state; unsigned content parsed twice) | **Low** (read-only; same staleness as Python) | Highest (a forged authority can pass) |
| Parity with Python | Weak (two derivations; live versus cached within one window) | **Exact by construction** (Python's bytes; the native key is stricter) | Weak, plus canonical JSON and refusal order |
| Effort | L to XL | **S to M** | XL |
| Hosts helped | Trusted | **Trusted** | Signed |
| Factory calls/day answered natively | about 179 (+170 HQ reads/day) | **about 91 (+0 HQ reads)** | 0 |
| Per-call native time (planted) | ≥3 to 8 ms plus parse, validation and network | **2.7 ms** (about 10 ms with the exact `code` walk) | ≥(a) plus Ed25519 |
| Depends on retiring routes | No (api only) | No (api only) | No (api only) |

### 6. Stale-answer analysis: when a native answer could differ from Python's, and how it fails closed

**The parity argument for (b).** Python answers from its cache entry exactly when every field of
`_shared_key` matches and the floor bytes, the clock and the payload digest match
(`config_store.py:773-809`). If native answers only when it has proved that **every one of those
conditions holds now**, then Python, run instead, would hit the same entry and print the same
payload. Native's answer equals Python's, including when both are stale. The table checks each
Python condition against what the native key must contain:

| Python cache condition (`config_store.py`) | Native key in (b) | Stricter or equal? | Divergence if omitted |
|---|---|---|---|
| `code`: digest of the payload's `.py` files plus the purelib mtime (`:661`) | **Recompute it exactly** (shown equal, 7.6 ms), or use the stamp hash plus a purelib `stat` and refuse editable payloads | Equal (exact walk); slightly weaker (stamp) | In-place edits of `site-packages`, an editable or dev checkout, or a dependency added to the environment: Python re-derives with new code and native would serve the old payload. **The paths must come from the environment the shim would exec, never from the entry** (an entry recording an old release's paths would otherwise match itself). |
| `route` (`BH_HQ_ROUTE` > `hq.route` > …, `hq_port.py:421`) | Host bytes; any `BH_HQ_ROUTE` delegates (R2, `native/env.rs:25,126`) | Equal | none |
| `host`: digest of the **parsed** HOST mapping (`:757`) | Digest of the host file's **bytes** | **Stricter** (planted: a comment edit is a Python hit and a native miss) | none |
| `authority_mode`, resolved (`hq_authority_enforce.py:79`) | Host bytes, plus the learned-state file's bytes; `BH_HQ_AUTHORITY_MODE`, `BH_HQ_AUTHORITY_ENFORCE` and `BH_HQ_OPERATOR_SETTINGS` delegate (R2) | Stricter (planted: a changed fleet default is a Python hit and a native miss) | none |
| `floor_path` (host) and `floor` (bytes, owner-only) | Host bytes; floor bytes owner-only | Equal | none |
| Window `fetched_at ≤ now < valid_until`, ≤ 300 s | Same check, same wall clock | Equal | none (both miss on a backward clock jump or after expiry) |
| `payload_sha256`, `schema` | Same | Equal | none |
| `BH_HQ_CONFIG_CACHE=off` (`:652`) | The variable is `BH_*` outside the allow-list, so native delegates | Equal | none |
| The entry exists (a same-host write drops `*.json`, `:954`) | The same file, or a `*.json` sidecar | Equal **only in the same file**: a separate sidecar can outlive a pruned Python entry (`_prune_shared`, `:888`) | Native would keep answering in a window that Python, having lost its entry, ends early by a live read. |
| Startup stderr | `stderr[]` written by Python, plus a count of the other nudges, **zero required** | Equal | Structured nudges (`config._warning`) are log records with a timestamp, so native cannot reproduce them. Python records them and native delegates. |

**What a native (b) answer cannot do.** It cannot be fresher or staler than Python's. The planted
scenarios ([`results/bench.json`](artifacts/bh-bevbqq/results/bench.json), `stale_scenarios`; native
probed first, then Python):

| Scenario | Native | Python | Same answer, or native delegated? |
|---|---|---|---|
| baseline | answered `3` | cache `3` | same |
| **fleet published from another host, inside the window** | answered `3` (old) | cache `3` (old) | same: **both stale, by design** (≤30 s) |
| fleet published from another host, after the window | delegate: outside the window | live `5` | delegated |
| host config edited (a comment) | delegate: input digest | cache `3` | delegated (stricter) |
| restore floor rewritten | delegate: input digest | live `3` | delegated |
| learned fleet default changed | delegate: input digest | cache `3` | delegated (stricter) |
| `BH_HQ_AUTHORITY_MODE=signed` | delegate: allow-list | (Python with that variable never caches) | delegated |
| payload release changed | delegate: no entry | cache `3` | delegated |
| same-host config write (entries dropped) | delegate: no entry | live `3` | delegated |
| another `BH_CONFIG` | delegate: no entry | n/a | delegated |

**The residual staleness belongs to Python, and native inherits it unchanged.**

* A change published on another host reaches any trusted host up to 30 s late
  (`API_CONFIG_VALID_FOR_S`, `hq_control_plane.py:3560`). Cordon, drain, release pins and every
  fleet key are included.
* Native cannot extend the window: it never seeds, the window is fixed at `fetched_at`, and the
  ceiling is 300 s.
* Same-host publishes and writes drop every entry (`config_store.py:482`, `:954`). The host is
  written first, then the cache is cleared (`:1066-1067`), so a native read that races the write
  sees either new host bytes (a miss) or no entry (a miss).

**"Unsigned" is no worse than Python's.**

* In trusted mode, Python's answer is already derived from an unsigned authority, and the banner
  says so on every command. Native (b) serves the same bytes, prints the same banner, and only on
  hosts where Python itself would serve them from the cache.
* Only the entry's payload is digest-checked; the other fields are protected only by owner-only
  custody. That is the trust Python already places in its own entry. Whoever can write it is the
  same uid that can write the host config and the payload environment.

**Options (a) and (c) differ.**

* Their answers are their own derivation from a **live** read, so within any 30 s window a native
  command can be fresher than the next Python command, which reads the cache. "Native and Python
  agree" then stops being a property of the design and becomes a race.
* Every refusal path must be reproduced, or must delegate after the floor may already have moved.
* For (c), a verification bug produces an answer Python would have refused. Failing closed then
  depends on the correctness of a security port, not on a digest comparison.

## Verdict: GO for (b), NO-GO for (a) and (c) now

1. **(b) is the narrowest correct native fleet-config path for HQ hosts.**
   * It is read-only.
   * Parity holds by construction: Python's bytes are served under a key at least as strict as
     Python's own.
   * It costs about 3 ms a call and adds no HQ traffic.
   * The effort is about one small molecule.
   * It recovers about half of the HQ-less ceiling on the factory (about 91 of 179 calls a day), as
     `bh-anuoy1` measured.
2. **(a) buys the other half** (about 88 calls a day, about 4 min of agent time a day at about 3 s a
   call), but at L to XL effort. It also makes native a writer of security state, adds up to about
   80 % more hq-service reads, and loses parity by construction. That trade is not worth it.
3. **(c) helps no host the fleet runs today**, is the riskiest port, and must not ship before a signed
   host needs native answers.

## Recommendation

1. **Build (b) as the M4 tier 1 fleet path, extending the existing cache rather than adding a
   cache.** Write the native fields **into the same entry** (schema 2), not into a sidecar, so a
   prune or drop removes both together. Native finds the entry by scanning the directory, which
   holds at most 16 entries (`SHARED_EFFECTIVE_MAX_ENTRIES`, `config_store.py:644`), because it
   cannot compute the file name: the name digests the parsed host mapping. The rules:
   * **Writer** (`_remember_shared_effective`, `config_store.py:812`): add the host **byte** digest,
     the learned-state file digests, the path-selecting environment digest, the payload identity
     (exact `code` inputs, or the stamp hash; see 2), an `editable` flag, the stderr lines startup
     printed, and the count of other nudges. Take the input digests **before** the live read and
     re-check them after it, using the existing `before` pattern (`:840`).
   * **Reader**: an owner-only open, every check in the §6 table, and all-or-nothing; any doubt
     delegates. Native **never writes**; the existing native drop on host writes stays
     (`native/ops/config_write.rs:102`).
   * **Loader**: waive R4 (the HQ checkout), R5 (the learned mode) and R6 (the `hq` section) **only
     on an entry hit**, so the strict host subset still governs every host without an entry. R2
     stays with `bh-8snmro`.
   * **Per-op audit**: on an HQ host the hives come from the fleet (`managed_repos` is fleet-only),
     so each native op's shapes must be checked against a merged payload. An op delegates on any
     value outside its shape.
   * **Conformance**: Python as the oracle (ADR Decision 9) on planted worlds, covering every row
     of the §6 table, with `BH_NATIVE=0` as the fallback.
2. **Choose the payload identity deliberately.** Recomputing `_code_identity` exactly gives exact
   parity for about 7.6 ms. The `.bh-stamp` hash plus a purelib `stat` costs almost nothing, but must
   refuse editable or dev payloads (`BH_SHIM_DEV_CHECKOUT`) and accepts that in-place
   `site-packages` edits go unnoticed. I recommend the exact walk first and measuring on the factory
   before trading it away. Either way, the paths must come from the environment the shim would
   exec.
3. **Do not raise the native share by refreshing the cache from the host daemon without measuring
   the hq-service load.** Refreshing every 25 s would answer close to the ceiling, but it is about
   3,456 live reads a day per host, against 207 today.
4. **Effect on `bh-r2zn0n`** (closed; promoted into this molecule): its literal scope, "port the HQ
   client and authority verification to Rust", is option (c), with (a) as its trusted subset. The
   recommendation is **not** to build it now. The narrow need that `bh-r2zn0n` stood for (native
   answers on HQ hosts) is met by (b) without a native HQ client, without the `StrictConnection` /
   `mysql_async` spike it named, and without lifting ADR Decision 5's privileged clause. File (c)
   as a fresh idea bead only when a `signed` api host needs native answers, scoped to the api route
   only.
5. **Effect on `bh-ew6w2g`** (deleting the SQL and Git HQ clients):
   * (b) depends only on the route-agnostic cache seam (`_load_sql` →
     `_shared_effective` / `_remember_shared_effective`, `config_store.py:551-574`) and accepts
     `route == api` only. Nothing native is built on a retiring route.
   * When `bh-ew6w2g` deletes the SQL route, the SQL-only branch of the writer goes: the
     `hq.sql.floor_path` fallback in `_shared_key` (`:741`) and the floor-head check
     (`:842-848`). Its perimeter must **keep** the cache seam and the schema 2 entry contract (add
     that to its M0 perimeter list).
   * After `bh-ew6w2g`, the native R4 gate (an HQ checkout exists) can be **retired outright**,
     because no remaining route reads the checkout's `fleet.yaml` (`bh-anuoy1` §1).
   * (b) does not need to wait for `bh-ew6w2g`, and `bh-ew6w2g` does not need to wait for (b).
6. **For `bh-mkjcyc`**: record GO for (b), and NO-GO now for (a) and (c), with the trigger for (c)
   stated as "a signed api host that needs native answers". The open measurement is the factory's
   real per-call cost on a hit and its real R2 status (`bh-fveysw` counter), both of which `bh-anuoy1`
   also left open.
