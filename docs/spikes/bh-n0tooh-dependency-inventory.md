# Spike `bh-n0tooh` — does every runtime Python dependency of bh have a Rust replacement or a plan?

**Bead:** `bh-n0tooh` · **Seat:** `dev/rust-deps` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-4ac0he` (M0 GO criterion **G8**, with a G6 check), the M4 port order in
ADR [Decision 8](../design/rust-front-end-python-payload-adr.md#decision-8--the-end-state-is-all-rust-what-stays-python-until-then)

## Question

For the all-Rust end state (Decision 8), does every runtime Python dependency of bh have a Rust
replacement with evidence of maturity, or a written plan, so that none is a blocking gap? The
scope is the root distribution, every extra, every `packages/*` distribution, vendored code, and
imports that are used but not declared. The two dependencies most likely to block are tried
hands-on rather than assumed:

- **ruamel.yaml**, which edits config while keeping comments;
- the **backfill LLM judge**.

This spike does not port anything, choose the plugin boundary (`bh-jq2d7v`) or the replay oracle
(`bh-y2pzwq`), or measure gate cost (`bh-k0z8wb`). It reuses those spikes' findings. It makes no
paid model calls.

## Method

1. **Inventory from the manifests**, with [`inventory.py`](scripts/bh-n0tooh/inventory.py) →
   [`results/inventory.json`](scripts/bh-n0tooh/results/inventory.json). The script reads three
   sources:
   - **Declared:** the root `pyproject.toml` (dependencies plus the `mcp`, `otel`,
     `release-verify`, `pants`, `github` and `xtdb` extras) and all 17
     `packages/*/pyproject.toml`.
   - **Resolved:** the transitive closure in `uv.lock` of the root runtime set and of each extra,
     following `extra` markers, with dev groups excluded.
   - **Imported:** an AST walk of every absolute third-party import under `src/` and
     `packages/*/src`, with call sites. This walk is what finds imports that are used but not
     declared.
2. **Rust candidates checked live** on crates.io on 2026-12-01 by
   [`crates_probe.py`](scripts/bh-n0tooh/crates_probe.py) →
   [`results/crates.json`](scripts/bh-n0tooh/results/crates.json). For 101 crates it records the
   newest stable version, its release date and licence, 90-day and total downloads, first-publish
   date and version count, plus reverse-dependency counts for the 14 crates that matter most. I
   read the source of the crates I tried (`~/.cargo/registry`). I named the candidates. They are
   my suggestions, and each table row gives its **evidence level**: *hands-on* (built and run
   here), *live* (crates.io metadata only) or *in use* (already in one of our repositories).
3. **Hands-on 1, comment-preserving YAML.** The [`yamlrt`](scripts/bh-n0tooh/yamlrt/src/main.rs.md)
   prototype applies one edit with any of three Rust editors: `yaml-edit` 0.3.6,
   `nondestructive` 0.0.30 or `yamlpatch` 1.33.1.
   [`yaml_roundtrip.py`](scripts/bh-n0tooh/yaml_roundtrip.py) runs the same edits through
   ruamel.yaml 0.19.1, configured as bh configures it (`round_trip_yaml()` in
   `src/beadhive/modules/config/adapters/yaml_store.py`) and using the `_set_in` / `_unset_in`
   semantics. For each edit it compares:
   - the result read back with a safe loader, against ruamel's;
   - the output bytes, against ruamel's output;
   - the number of lines that changed;
   - the comment lines lost;
   - the line endings.

   The edits are the ones `bh config set`, `unset` and `set --hive` make:
   - set an existing nested key;
   - set a key beside a column-0 comment block;
   - create a key, and create a nested path;
   - set or append a value that needs quoting;
   - delete a key, pruning parents left empty;
   - set inside a flow-mapping hive entry and beside literal block scalars;
   - append to a flow sequence.

   The documents:
   - **Real**, copied read-only into a scratch directory: `~/.beadhive/config.yaml` (207 lines,
     70 comment lines), the HQ `fleet.yaml` (421 lines, 53 comment lines, 27 `managed_repos`
     entries of which 15 are flow mappings, literal block scalars) and a per-hive HQ document.
     For these only counts are written to the results file, never content.
   - **Synthetic**, committed: [host config](scripts/bh-n0tooh/fixtures/host-config.yaml.md),
     [fleet](scripts/bh-n0tooh/fixtures/fleet.yaml.md), [anchors](scripts/bh-n0tooh/fixtures/anchors.yaml.md)
     and a CRLF copy of the host config.

   Results: [`results/yaml-roundtrip.json`](scripts/bh-n0tooh/results/yaml-roundtrip.json).
4. **Hands-on 2, the backfill LLM judge.** I traced how backfill calls models, then ported the
   reference judge command `bh-judge-haiku` to Rust
   ([`judge`](scripts/bh-n0tooh/judge/src/main.rs.md): reqwest, serde_json, and the `jsonschema`
   crate validating its own response). [`judge_conformance.py`](scripts/bh-n0tooh/judge_conformance.py)
   runs both implementations against a loopback fake of the Messages API on 15 scenarios and
   compares exit status, stdout bytes, stderr, request body and headers. It then drives the Rust
   binary through Python's own `CommandJudge`. No paid call was made.
   Results: [`results/judge-conformance.json`](scripts/bh-n0tooh/results/judge-conformance.json).
5. **Two cheap hands-on checks of planner-map rows:**
   - every JSON Schema in the repository compiled with the `jsonschema` crate
     ([`schemacheck`](scripts/bh-n0tooh/schemacheck/src/main.rs.md),
     [`schema_compile.py`](scripts/bh-n0tooh/schema_compile.py)), compared with Python's
     `check_schema`;
   - the vendored Beads v1.3 client regenerated with `progenitor` 0.17.0 from the checked-in spec
     ([`beadsgen`](scripts/bh-n0tooh/beadsgen/src/bin/gen.rs.md),
     [`results/beads-client-gen.json`](scripts/bh-n0tooh/results/beads-client-gen.json)).
6. **Build discipline.** The native impact map owns only `.py`, `.md` and `.json`, so the Rust
   sources, the manifests and the YAML fixtures are stored as `.md`, and
   [`materialize.py`](scripts/bh-n0tooh/materialize.py) writes them out to a destination you
   choose. Each crate was built from that output with `cargo build -j 4` (Rust 1.97.1) under
   `/home/bees/.beadhive/scratch`, not `/tmp`, which is a tmpfs. The 3.0 GiB `target/` was
   deleted afterwards.

## Evidence

### E1. The dependency surface, measured

- **Runtime closure.** The root's core runtime set resolves to **80 packages** out of the 190 in
  `uv.lock`. The extras add the following packages beyond the core:
  - `otel`: 13, gRPC and protobuf among them;
  - `release-verify`: 11, the sigstore and TUF stack;
  - `github`: 6;
  - `xtdb`: 3;
  - `pants`: the workspace plugin only.
- **Declared but not imported directly:** `attrs`, which only the vendored Beads client imports,
  and the transitive Typer stack (`click`, `rich`, `shellingham`).
- **Imported but not declared.** Five modules are imported directly but resolve only through
  another dependency's graph:

  | Imported module | Where it is imported | Resolves through |
  |---|---|---|
  | `yaml` (PyYAML) | `bd.py`, `host_answers.py` | `fastmcp-slim` |
  | `platformdirs` | `cache_locality.py`, `validation_admission.py` | `fastmcp-slim`, `sigstore` |
  | `mcp` | `daemon_auth.py`, `host_daemon.py`, `mcp.py` | `fastmcp` |
  | `pydantic` | 33 files | `pydantic-settings` |
  | `pydantic_core` | 2 files | `pydantic` |

  A change in fastmcp's dependency graph would break these imports. This matters for the Python
  payload until M5.
- **Test code shipped in runtime packages.** `pytest` and `hypothesis` are imported by
  `beadhive_hq_storage/contract.py`, `beadhive_validation_broker/contract.py` and
  `beadhive/runtime/conformance/suite.py`. These are conformance suites, not runtime paths.
- **False positives** of the import walk, both first-party: `beadyard_identity`, a no-package
  fallback in `hq_authority_guard.py`, and `manifest_guard`, a server-hook copy of
  `hq_manifest_guard.py`.
- **Vendored code:**
  - `beads_v1_3`, generated by openapi-python-client 0.29.1 from
    `packages/beadhive-beads-client/spec/openapi.v0.yaml` (OpenAPI 3.0.3): 41 operations,
    111 model modules, about 29.8k lines;
  - the root wheel also vendors first-party import packages (tracker-github, beadlog-xtdb and
    others), which are covered by their own rows;
  - `3rdparty/python` is the Pants tool lockfile, which the gate uses and the runtime does not.
- **Other packages.** 13 of the 17 `packages/*` distributions declare no third-party
  dependency. The hq-storage and validation-broker contract modules import pytest and hypothesis
  without declaring them (row 28).

### E2. The dependency table (G8)

Risk measures how hard the Rust port is, not how well the Python side works today. Download
figures are crates.io 90-day downloads; *revdeps* is the number of crates that depend on the
candidate.

#### Root `[project].dependencies` (core)

| # | Dependency (locked) | What bh uses it for (sites) | Rust replacement · evidence | Risk | Plan / notes |
|---|---|---|---|---|---|
| 1 | typer 0.26.8 (+ click 8.4.2, rich 15.0.0, shellingham) | The whole CLI surface: 99 files, 103 imports | `clap` 4.6.10 (2026-11-24, MIT/Apache-2.0, 307M) + `clap_complete` 4.6.12 · live | **Medium** | No capability gap. The risk is fidelity: Typer/rich help panels and usage errors cannot be reproduced byte-for-byte with clap. Generate both CLIs from the operation catalog, and decide whether help text belongs in the replay corpus (open question 3). |
| 2 | ruamel.yaml 0.19.1 | Comment-preserving config documents. 33 files and 47 imports; **17 modules use the round-trip API and 15 of them write** (host config, fleet, hive, HQ seed/transition/SQL adapter, hosts, plugins); the rest only safe-load | **`yaml-edit` 0.3.6** for edits (2026-10-31, Apache-2.0, 340k, 35 revdeps, first published 2025-08) · **hands-on, E3**. `serde-saphyr` 2.2.0 (MIT/Apache-2.0, 19.3M) for typed reads; `yamlpatch` 1.33.1 (MIT, zizmor) as fallback | **Medium** (maturity, not capability) | yaml-edit matched ruamel byte for byte on 18 of 19 real-document edits and lost no comment (E3). Its risk is age: about 16 months old, one maintainer, 0.x. Pin it exactly, keep `yaml_roundtrip.py` as a gate differential, and keep yamlpatch as the fallback for block-style documents. |
| 3 | jsonschema 4.26.0 | Raw settings, heartbeat envelopes, HQ documents and plugin settings validated against draft 2020-12 (5 files). One call uses the **private** `jsonschema._utils.find_evaluated_property_keys_by_schema` | `jsonschema` crate 0.64.0 (2026-12-01, MIT, 48.9M, 2015 revdeps) · **hands-on, E5** | Low | Compiles all 764 of our schemas offline (E5). The crate's `evaluate()` annotation output replaces the private API. Its error text differs from Python's; bh already avoids echoing validator messages (`plugin_settings.py`). |
| 4 | pydantic-settings 2.14.2 (+ pydantic 2.13.4, pydantic-core 2.46.4 imported directly) | Config contracts and models in 33 files; the `BH_*` env layer with the `WS_*` deprecated aliases (2 files) | `serde` + `schemars` 1.2.3 (MIT, 277M) + `serde_path_to_error` + `garde` 0.23 for constraints; a small hand-written env layer · live | **Medium** | Pydantic coercion and error wording are not serde's. This is mitigated because bh already validates the raw document against the generated JSON Schema *before* coercion (the `jsonschema` comment in `pyproject.toml`). schemars must reproduce the published schemas exactly, so check that in the gate. Do not adopt `figment`: its last release was 2024-05. |
| 5 | cryptography 50.0.0 | Parses `allowed_signers` keys (RSA, ECDSA p256/384/521, Ed25519, `sk-` security keys); Ed25519 sign/verify of HQ SQL signatures from OpenSSH private keys; X.509 in the sigstore path. 3 files | `ssh-key` 0.6.7 (2024-10-15, Apache-2.0/MIT, 9.9M, 248 revdeps; 0.7.0-rc.12 in flight) + `ed25519-dalek` 3.0.0 + `p256`/`rsa` · live | Low–Medium | Every key type bh accepts is covered. The stable ssh-key line is two years old and 0.7 is still a release candidate, so pin it. Only verification uses RSA, so the `rsa` timing advisory class does not apply; confirm with cargo-deny. **Python today:** cryptography 49 and later ship no Intel-macOS wheels; 48.0.0 was the last with `universal2` (E7). |
| 6 | joserfc 1.7.2 | Frame Bridge: RS256 JWT verification of Clerk tokens, EdDSA compact JWS from upstream, JWKS import (3 files) | `jsonwebtoken` 12.0.0 (2026-11-13, MIT, 81.7M, 2161 revdeps); `josekit` 0.11.1 if a non-JWT JWS payload needs it · live | Low | Correction to the planner map: "rustls/ring" is TLS. JOSE needs a JOSE crate, and jsonwebtoken covers RS256, EdDSA and JWK sets. |
| 7 | structlog 26.1.0 | Dual-mode logging: rich output on a TTY, JSON for machines, a stdlib bridge (3 files) | `tracing` 0.1.44 + `tracing-subscriber` 0.3.23 (fmt and json) · live | Low | Confirmed. |
| 8 | fastmcp 3.4.2 (+ `mcp` 1.28.1 imported directly) | `bh-mcp`: tools projected from the operation catalog, resources with update notifications, `ToolError`, structured content; MCP mounted in the host daemon over streamable HTTP with bearer auth (fastmcp 3 files, mcp 3 files) | `rmcp` **3.12.0** (2026-11-26, Apache-2.0, 33.6M, 2677 revdeps) · in use: beadhive-app `crates/surface-mcp` pins **3.1.4** | **Medium** | No gap, but the API moves fast: 3.1.4 to 3.12.0 since beadhive-app pinned it. The bh-mcp surface was not verified. Port the server once its tool operations are native; until then the `bh-mcp` multicall name forwards (Decision 8). |
| 9 | starlette 1.3.1 (+ sse-starlette) | Host daemon ASGI app, operator API, SSE stream, auth middleware (9 files, 29 imports) | `axum` 0.8.9 (MIT, 183M) + `tower-http` 0.7.1; SSE is built into axum · live | Low | Confirmed. |
| 10 | uvicorn 0.49.0 | Serves the host daemon and Frame Bridge, including on a pre-bound listener (3 files) | `hyper` 1.13 through `axum::serve` / hyper-util, on `tokio` 1.54 · live | Low | Confirmed. |
| 11 | httpx 0.28.1 | HTTP for the HQ service adapter, Frame Bridge upstream, release-catalog import, activity publisher, daemon supervisor, Beads service session, tracker, judge and the vendored client (55 files, 42 of them the vendored client) | `reqwest` 0.13.5 (MIT/Apache-2.0, 291M) · **hands-on, E4** | Low | Confirmed. reqwest's default TLS is rustls on **aws-lc-rs** (C code, built with CMake); see the G6 note in E7. |
| 12 | PyMySQL 1.1.2 (pinned exactly) | HQ SQL transport to the Dolt sql-server. `StrictConnection` subclasses private methods (`_read_bytes`, `_write_bytes`, `_request_authentication`) for an operation deadline, no reconnect, a pinned resolved IP, and verified TLS 1.2+ before auth (1 file) | `mysql_async` 0.37.1 (2026-09-01, MIT/Apache-2.0, 2.2M, 169 revdeps), or `sqlx` 0.9.1 (63.7M, 4506 revdeps) · live | **Medium** | Prefer mysql_async: `ip_or_hostname`, `ssl_opts` and `prefer_socket(false)` expose the connection setup directly, and a `tokio::time::timeout` around the operation replaces the private overrides. **Not exercised against Dolt.** Re-prove the fence semantics before the HQ-client port (Recommendation, follow-up 2). |
| 13 | attrs 26.1.0 | Only the vendored Beads client's models (101 files) | serde derives in the regenerated client · **hands-on, E6** | Low | Goes away with row 26. |
| 14 | packaging 26.2 | PEP 440 versions and specifiers for the signed release catalog and the frame release policy (6 files) | `pep440_rs` 0.7.3 (2024-12-04, Apache-2.0/BSD-2-Clause, 3.6M, 74 revdeps) or `semver` 1.0.28 · live | Low–Medium | pep440_rs is effectively frozen since uv moved its PEP 440 code in-tree. Pin it, or vendor the small subset bh needs. bh's own versions are semver-shaped. |
| 15 | PyYAML 6.0.3 (**undeclared**) | Reads `.beads/config.yaml` (`bd.py`) and host answer files (`host_answers.py`) | `serde-saphyr` 2.2.0 / `saphyr` 0.4.1 · live | Low | Rust: trivial. Python now: declare it, or switch these two reads to ruamel's safe loader. |
| 16 | platformdirs 4.10.0 (**undeclared**) | The user cache dir for validation slots and cache locality (2 files) | `dirs` 7.0.0 / `etcetera` 0.11 · live | Low | The Rust and Python processes **must compute the identical validation-slot directory** while both run, or the slot flock stops serializing them. Add a test that compares the two paths. |

#### Root extras

| # | Extra · dependency | Use | Rust replacement · evidence | Risk | Plan / notes |
|---|---|---|---|---|---|
| 17 | `otel` · opentelemetry-sdk / exporter-otlp 1.43.0 (+ grpcio, protobuf) | OTLP traces, metrics and logs, plus the structlog-to-OTel log bridge (3 files, 21 imports) | `opentelemetry` / `_sdk` / `-otlp` 0.33.1 (Apache-2.0, ~90M each) + `tracing-opentelemetry` 0.34 · live | **Medium** | Still 0.x with breaking minor releases. Keep it behind a cargo feature, as the extra keeps it optional today. |
| 18 | `release-verify` · sigstore 4.5.1 | Verifies the signed release-catalog bundle on the HQ host (`bh hq release-catalog import/verify`; 1 file) | `sigstore` (sigstore-rs) 0.15.1 (Apache-2.0, 416k, 22 revdeps), which **describes itself as "experimental"** · live | **High** (maturity) | Plan: verify across the process boundary (`cosign verify-blob --bundle`, or `gh attestation verify`) and adopt sigstore-rs once it is stable. HQ-only and opt-in, so not blocking. Port it last. |
| 19 | `github` · githubkit 0.16.1 + hishel <2 (1.4.0) | GitHub tracker adapter transport: issues, comments, labels, issue types and fields, conditional-request caching (1 file) | `octocrab` 0.54.9 (MIT/Apache-2.0, 3.5M, 294 revdeps), or reqwest + our own models; `http-cache-reqwest` 0.16.0 (2025-06; 1.0 is in alpha) · live | **Medium** | Unverified: whether octocrab covers the newer issue types and fields. The caching crate is mid-transition. Plan: reqwest + narrow hand-written models for the endpoints used + ETag handling. That is small to own. |
| 20 | `xtdb` · psycopg[binary] 3.3.6 (LGPL-3.0) | The BeadLog XTDB store over pgwire (1 file) | `tokio-postgres` 0.7.18 (MIT/Apache-2.0, 30.6M) · live | Low–Medium | Any XTDB pgwire quirks must replay. The licence improves: no LGPL. |
| 21 | `pants` · beadhive-pants | Pants build-impact plugin; runs inside Pants | No port · plan | Low | Retires with Pants and `uv.lock` in M5 (Decision 8). Rust impact selection comes from the native backend plus cargo (`bh-k0z8wb`). |
| 22 | `mcp` (empty alias) | Backward compatibility only | n/a | n/a | n/a |

#### `packages/*` and vendored code

| # | Package · dependency | Use | Rust replacement · evidence | Risk | Plan / notes |
|---|---|---|---|---|---|
| 23 | beadlog-sources `[haiku]` · httpx; script `bh-judge-haiku` | The backfill LLM judge's reference command: Anthropic Messages API with structured JSON output | reqwest + serde_json (`preserve_order`) + jsonschema · **hands-on, E4** | Low | 15 of 15 scenarios byte-identical (E4). |
| 24 | beadlog-sources `[md]` · markdown-it-py 4.2.0 (also core, through rich) | Parsing Markdown docs in `doc_formats.py` for evidence extraction | `pulldown-cmark` 0.13.6 (MIT, 80.8M) or `comrak` 1.2.0 (BSD-2-Clause); the `markdown-it` Rust port's last release was 2024-07 · live | **Medium** | Token streams differ between parsers, so the extraction output must replay. |
| 25 | beadhive-tracker-github, beadlog-xtdb, beadhive-beadlog-xtdb | Same as rows 19 and 20 | — | — | — |
| 26 | Vendored `beads_v1_3` (httpx + attrs) | The Beads v1.3 HTTP client | `progenitor` 0.17.0 (2026-11-19, MPL-2.0, 2.2M, 79 revdeps) · **hands-on, E6** | Low | 41 of 41 operations generated, compiles. `progenitor-client` is MPL-2.0, which beadhive-app's `deny.toml` allows. |
| 27 | beadhive-gascity (entry points `beadhive.runtimes`, `beadhive.plugin_settings`) and the first-party plugin packages | Plugins loaded in-process | Across the language-neutral boundary (`bh-jq2d7v`) · plan | Plan (G7) | Plugins are not ported as libraries; they move behind the boundary. |
| 28 | hq-storage and validation-broker `contract.py`, `runtime/conformance/suite.py` · pytest, hypothesis | Conformance suites shipped in packages | `proptest` 1.12 + `cargo test` · live | Low | Test harnesses, not runtime. |

**Standard library with a porting surface** (no dependency, but it needs a Rust mapping)

- `asyncio` (30 files) → `tokio`.
- `fcntl` (24 files) → `fs4` 1.1 / `rustix`. `fs4` also covers `LockFileEx` on Windows.
- `socket` (23 files) → `std::net` / `tokio::net`.
- `shlex` (29 files) → the `shlex` crate.
- `tomllib` (21 files) → `toml`.
- `importlib.metadata` entry points (12 call sites) → the plugin boundary (G7).
- `sqlite3` (3 files) → `rusqlite`.
- `xml`, used for JUnit in `test_report.py` → `quick-xml`.
- `difflib` (4 files) → `similar`.
- `hmac` / `secrets` → the `hmac` / `sha2` / `getrandom` crates.

All of these are low risk. External processes that bh spawns (`bd`, `dolt`, `git`, `uv`,
`ssh-keygen`, fnox, the agent CLIs and the BAML seat binaries) are already a process boundary and
are unchanged by the port.

**The planner's starting map, checked:**

| Planner map | Status |
|---|---|
| Typer → clap | **Confirmed.** Caveat: help and usage text fidelity (row 1). |
| pydantic / pydantic-settings / jsonschema → serde / schemars / jsonschema | **Confirmed.** jsonschema proven on 764 of 764 schemas (E5). **Corrected:** pydantic-settings gets a small hand-written env layer, not figment. |
| structlog + OpenTelemetry → tracing + opentelemetry-rust | **Confirmed.** Caveat: opentelemetry-rust is still 0.x (row 17). |
| httpx → reqwest | **Confirmed** (E4). |
| starlette / uvicorn → axum | **Confirmed**, with hyper and tower-http. |
| FastMCP → rmcp | **Confirmed. Corrected:** rmcp is now 3.12.0; beadhive-app still pins 3.1.4. |
| PyMySQL → sqlx or mysql_async | **Confirmed, mysql_async preferred.** The Dolt fence semantics still need proof. |
| cryptography / joserfc → rustls/ring + a JOSE crate | **Corrected.** cryptography is used for SSH key parsing and Ed25519 signatures, so the replacement is `ssh-key` + `ed25519-dalek` (+ `rsa`/`p256`). rustls/ring is the TLS layer under reqwest/mysql_async. JOSE → `jsonwebtoken`. |
| Vendored Beads client → regenerated from OpenAPI | **Confirmed** hands-on with progenitor (E6). |
| **Missing from the map** | ruamel.yaml, PyYAML, packaging, platformdirs, attrs, sigstore, githubkit/hishel, psycopg, markdown-it-py, the judge's HTTP client, the in-package pytest/hypothesis suites, beadhive-pants. |

### E3. Comment-preserving YAML round-trips

Each cell counts edits: **semantic match / byte-identical to ruamel / comment lines lost**. A
*no-op* edit (parse and print) is included in every document's set.

| Document (edits) | ruamel (oracle) | yaml-edit | nondestructive | yamlpatch |
|---|---|---|---|---|
| **real** `~/.beadhive/config.yaml` (8) | no-op identical to input | **8/8 · 8/8 · 0** | 8/8 · 8/8 · 0 | 8/8 · 8/8 · 0 |
| **real** HQ `fleet.yaml` (7) | no-op identical to input | **7/7 · 6/7 · 0** | 6/7 · 6/7 · 0 (1 output invalid YAML) | 6/7 · 5/7 · 0 (1 refused) |
| **real** per-hive document (4) | no-op identical to input | **4/4 · 4/4 · 0** | 4/4 · 3/4 · 0 | 4/4 · 4/4 · 0 |
| synthetic host config (8) | no-op identical | 8/8 · 8/8 · 0 | 8/8 · 7/8 · 0 | 8/8 · 7/8 · 0 |
| synthetic fleet (7) | no-op identical | 7/7 · 6/7 · 0 | 6/7 · 6/7 · 0 | 6/7 · 5/7 · 0 |
| synthetic anchors (5) | **rewrites the anchor line** on every edit (21 lines changed for 5 one-line edits) | 5/5 · 0/5 · 0; no-op identical, 6 lines changed in total | 0/5 (anchors unsupported: parse error) | 5/5 · 0/5 · 0; no-op identical, 6 lines changed |
| synthetic host config, CRLF (4) | **mixed endings out**: 9 CRLF and 64 bare-LF lines | 4/4; all CRLF, inserted lines included | 4/4; existing lines CRLF, inserted lines bare LF | 4/4; existing lines CRLF, inserted lines bare LF |

What the differences are:

1. **yaml-edit vs ruamel on real documents: 18 of 19 edits byte-identical.** The other one sets
   `work.validate_cmd` on a flow-mapping hive entry. Both results are semantically equal; the
   difference is the quoting style of the new key. yaml-edit follows the entry's existing quoted
   style; ruamel writes plain:

   ```text
   ruamel:    ..., "furnish": true, work: {validate_cmd: just ci}}
   yaml-edit: ..., "furnish": true, "work": {"validate_cmd": "just ci"}}
   ```

   Everything else matched byte for byte:
   - a column-0 comment block inside a nested mapping;
   - quoting of `'ops: reader'` and `- 'triage:'`;
   - a new top-level key placed after a trailing comment, as ruamel places it;
   - pruning empty parents;
   - edits beside literal block scalars;
   - an append to a flow sequence;
   - the em dashes in comments.
2. **nondestructive is ruled out.** Its documentation says it does not support anchors or
   aliases, and inserting a nested key into a flow mapping produced **invalid YAML** on the real
   fleet document:

   ```text
   {..., "furnish": true, work:
     validate_cmd: just ci}
   ```

3. **yamlpatch is the fallback, not the choice.** It refuses `Append` to a flow sequence (by
   design: "flow sequences are not supported"). It also rewrites a flow-mapping entry's style
   when adding a key (`{ provider: github, ... }`) and inserts bare-LF lines into CRLF files. It
   depends on tree-sitter, which is C code compiled with `cc`.
4. **ruamel is not a perfect oracle.**
   - It moves an end-of-line comment after an anchor (`defaults: &defaults   # ...`) onto a line
     of its own on every save.
   - It writes mixed line endings for CRLF input: only comment lines keep `\r`.

   yaml-edit preserves both. Neither case occurs in bh-written documents today (no anchors and no
   CRLF in the real copies), so on real bh documents ruamel's output is a fair oracle.
5. **Cost.** The yaml-edit no-op on the real fleet document took about 5 ms per call including
   process start (20 runs). ruamel's in-process load and dump took about 88 ms. This was measured
   on a loaded host (load average 6–11), so it is indicative only and not a perf assertion.
6. **Builds and licences.** The `yamlrt` release binary is 3.3 MB with 70 crates. yaml-edit is
   pure Rust (rowan) under Apache-2.0.

### E4. The backfill LLM judge

1. **How backfill calls models.** It calls them only through the `bh-judge/1` subprocess protocol
   (`beadlog_sources/judges.py`, `CommandJudge`): one JSON request on stdin, one JSON response on
   stdout, a timeout, a 1 MiB output cap and a call budget. It fails closed to the deterministic
   lexical judge. The judge is off by default. The reference command `bh-judge-haiku`
   (`beadlog_sources/haiku.py`, 255 lines) calls the **Anthropic Messages API directly** over
   httpx: no SDK, no BAML, structured output through `output_config.format` = `json_schema`.
   `bh backfill judge setup` (`backfill_judge_setup.py`) resolves the key through fnox and runs one
   probe.
2. **BAML is not in bh's Python dependency graph.** It appears only as the seat programs that
   `beadhive/baml-harness` builds (BAML toolchain 0.21.0, pinned in its `baml.toml`): prebuilt
   `bh-<role>` binaries that bh spawns (`seat_program.py`, `localloop.py`, `hitch_plugin.py`).
   That is already a language-neutral process boundary. A Rust bh changes nothing there. The
   crates.io `baml` 0.226.3 ("BAML v0 — Rust runtime for baml_client", 6k downloads) is not
   needed.
3. **Rust options for the model call.**
   - Direct HTTP with reqwest and serde_json is what Python does today, and it is what I chose.
   - The Rust Anthropic crates are unofficial and stale: `anthropic-sdk` 0.1.5 (2024-07),
     `anthropic` 0.0.8 (2024-09), `clust` 0.9.0 (2024-06), `misanthropy` 0.0.8.
   - Multi-provider crates are active: `genai` 0.7.6, `rig-core` 0.47.1, and for OpenAI
     `async-openai` 0.43.0. But the judge needs one endpoint and the `output_config` structured
     output field, and none of those crates' types was verified to carry that field.
4. **Hands-on differential, offline, no paid call.** Across 15 scenarios, Python and Rust agree on
   every axis: **15/15** for exit status, stdout bytes, stderr text, request body (ordered JSON)
   and API headers. The API key appeared in no output. The scenarios:
   - choice, abstain, a tie with unnormalised values, a missing key;
   - float formatting, a 6,000-character Unicode rationale, a score;
   - a refusal, HTTP 429, text that is not JSON, a boolean probability, zero mass;
   - a bad envelope, a bad kind, no key.

   Driven through Python's own `CommandJudge`:
   - `choice-ok` → outcome `zeta`, engine `bh-judge-haiku`, confidence 0.55, no fallback;
   - `refusal` → fallback to `deterministic-lexical`, reason `exit`.

   The Rust response also validates against `bh-judge-v1.schema.json` with the jsonschema crate.
5. **Porting traps found** (each made the outputs differ until fixed):
   - **CPython 3.12 and later sum floats with compensation (Neumaier).** A naive Rust `.sum()`
     made 2 of 15 outputs differ in the last digit (`0.10000000000000002` against `0.1`). The
     port carries a `python_sum`. Corollary: bh on Python 3.11 (`requires-python >=3.11`) already
     prints different bytes from 3.12 and later, **so the replay oracle must pin the Python minor
     version.**
   - serde_json needs `preserve_order`: option order is prompt order and the argmax tie-break.
     Sorted output (`sort_keys=True`) then has to be explicit.
   - Python slices `str` by code point: `rationale[:4096]` is `chars().take(4096)`, not a byte
     slice.
   - Python's `json.dumps` separators (`", "` and `": "`) and `repr()` inside error messages must
     be reproduced wherever bytes are replayed.
6. **Size.** The release binary is 15 MB, unstripped, with 187 crates (reqwest on
   rustls/aws-lc-rs, plus jsonschema).

### E5. The `jsonschema` crate on every bh schema

Of the 765 JSON documents that declare `$schema` (`docs/schemas`, `src/beadhive/schemas`,
`packages/*/src`), **764 are draft 2020-12 schemas, and all 764 meta-validate and compile** with
`jsonschema` 0.64.0 offline (`resolve-file` only). Python's `check_schema` accepts the same 764.
The one exception is `docs/schemas/report-channel.example.json`, an *instance* document whose
`$schema` names a remote URL:

- Python warns and falls back to the latest draft;
- the Rust crate refuses, because HTTP resolution is disabled.

That is not a real disagreement.
Details: [`results/schema-compile.json`](scripts/bh-n0tooh/results/schema-compile.json).

### E6. The Beads client regenerated from OpenAPI

progenitor 0.17.0 generated the client from `spec/openapi.v0.yaml`. Its sha256 `9a33a349…` equals
the `EXPECTED` pin in `regenerate.py`.

- **41 of 41 operations**, with the same names as the vendored Python `api/default` modules;
- 320 types and 31,059 generated lines;
- it compiles, and two runs produced byte-identical output.

The generated client needs `chrono`, `progenitor-client`, `regress`, `reqwest`, `serde` and
`serde_json`. This spike did not run it against `bd serve`.

### E7. Cross-cutting findings

1. **Windows (G6).** Nothing here forecloses Windows.
   - yaml-edit is pure Rust and preserves CRLF, which ruamel does not (E3).
   - yamlpatch's tree-sitter dependency builds with `cc` on MSVC.
   - `reqwest` and `jsonschema` pull `aws-lc-sys` by default, which needs CMake (and NASM on
     Windows x86). Choose rustls's `ring` provider, or `aws-lc-rs` prebuilt bindings, when
     Windows is built.
   - `fcntl` maps to `fs4`, which implements `LockFileEx`.
2. **Licences.** Every candidate is MIT, Apache-2.0, BSD or ISC, except `progenitor-client`,
   which is MPL-2.0 and is in beadhive-app's `deny.toml` allowlist. Moving from psycopg (LGPL-3.0,
   kept to an extra today) to tokio-postgres removes the one copyleft runtime dependency. Run
   cargo-deny on whichever TLS provider is chosen; aws-lc carries OpenSSL-derived licence terms.
3. **Python payload today.**
   - `cryptography` 49 and later ship macOS **arm64-only** wheels: 50.0.2, the latest, has none
     for x86_64. 48.0.0 had `universal2`. So `uv tool install beadhive` builds cryptography from
     source on an Intel Mac and fails there (bh-jq2kyn E6).
   - The five imports that are used but not declared (E1) depend on fastmcp's dependency graph.

## Verdict — **GO** on G8 (met)

Every runtime dependency (root, extras, `packages/*`, vendored) has a Rust replacement with live
maturity evidence or a written plan, and none is a blocking gap. Both hard items pass hands-on:

- **yaml-edit** reproduces ruamel byte for byte on 18 of 19 edits of our real config, fleet and
  hive documents. It loses no comment, and its one difference is a quoting style inside a flow
  mapping.
- **The LLM judge** ports with 15 of 15 scenarios byte-identical, offline. BAML turns out to be a
  process boundary already, not a Python dependency.

The residual risk is maturity, not capability:

- yaml-edit is young;
- sigstore-rs describes itself as experimental;
- opentelemetry-rust is pre-1.0;
- rmcp churns quickly;
- the PyMySQL fence semantics against Dolt are not yet re-proved.

Each of these has a plan in E2. G6: nothing chosen forecloses Windows, with the TLS-provider note
in E7.

## Recommendation

**1. The M4 ported-last order, refined by dependency risk.** This refines Decision 8 and changes
one placement.

- **Tier 1, hot and simple.** It needs only Low-risk crates plus one spike:
  - dispatch, `--version`, help and completion (clap);
  - `bh config get` and `bh hive context --hook-json` (serde-saphyr reads);
  - `bh bd` passthrough;
  - worktrees (`fs4`, git);
  - the host daemon and Frame Bridge (axum, hyper, jsonwebtoken, rustls);
  - the beads client (progenitor, E6);
  - the HQ client and authority verification (reqwest, ssh-key, ed25519-dalek, jsonschema).
    Its SQL transport waits for the Dolt fence spike (follow-up 2).

  Then the `bh-mcp` server (rmcp), once the operations behind its tools are native.
- **Move: `bh config set`, `unset` and `set --hive` come out of the "last" tier.** E3 removes the
  capability gap that put comment-preserving editing last. Schedule them right after `config get`,
  gated by:
  - `yaml_roundtrip.py` as a differential over bh-written documents;
  - the replay corpus;
  - an exact `yaml-edit` pin, with yamlpatch as the block-style fallback.

  This amends the tier 3 list in Decision 8; `bh-4ac0he` should record it.
- **Tier 2:** the plugin boundary (`bh-jq2d7v`) and the move of today's plugin kernel and beadlog
  entry points onto it, before any subsystem that hosts plugins.
- **Tier 3, ecosystem-heavy, in rising order of dependency risk:**
  1. backfill, including the LLM judge (proven). The open item is Markdown parity
     (pulldown-cmark against markdown-it tokens).
  2. the validation broker (stdlib only).
  3. beadlog/XTDB and the beadlog sources and readers (tokio-postgres; XTDB pgwire replay).
  4. Gas City (first-party plugin, behind the boundary).
  5. tracker integrations, starting with GitHub (reqwest, our own models and an ETag cache).
  6. the plugin host and first-party plugins: herdr, orca, observaloop, repowise, hitch.
  7. OTel export (feature-gated, pre-1.0).
  8. release-catalog sigstore verification, last. Until sigstore-rs is stable it verifies across
     the process boundary with `cosign`.
- **M5 retires** the Pants plugin, `3rdparty/python`, `uv.lock`, and the pytest/hypothesis
  contract suites (which become proptest).

**2. Suggested follow-ups.** These are not filed; the decision seat files what it accepts.

1. Python payload, now:
   - declare PyYAML, platformdirs, `mcp` and pydantic directly, or remove the direct imports;
   - decide on Intel macOS for `cryptography`: cap it below 49, or drop x86_64 macOS for the
     payload;
   - pin the Python minor version that the replay oracle records under (E4 trap 1).
2. Before the HQ-client port: a spike that re-proves the `StrictConnection` fence (operation
   deadline, no reconnect, verified TLS before auth, pinned IP) with mysql_async against a real
   Dolt sql-server, inside the hermetic fence.
3. When the workspace lands: add `yaml_roundtrip.py`, `judge_conformance.py` and
   `schema_compile.py` to the Rust-touching gate key as differential tests (`bh-k0z8wb`'s
   `crates/` key).
4. Add a test that the Python and Rust validation-slot directories are identical while both
   languages run (row 16).

**3. Open questions for the operator.**

1. Accept `yaml-edit` (young, one maintainer, Apache-2.0) as the config editor, with yamlpatch as
   the fallback? Or should bh own a rowan-based editor?
2. Is release-catalog verification through an external `cosign` process acceptable in the
   all-Rust end state until sigstore-rs is stable?
3. Are help and usage texts part of the replay corpus? This decides how much clap formatting work
   fidelity needs (row 1).
4. Agree to move `config set`, `unset` and `set --hive` out of the last tier, as above?
