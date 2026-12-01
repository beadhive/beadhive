# `bh-4ac0he` — verdict: GO/NO-GO on the Rust front end and the all-Rust end state

**Bead:** `bh-4ac0he` · **Seat:** `dev/rust-decision` · **Type:** decision memo. It recommends a
verdict; the operator decides, and approving this bead's review gate is that decision.
**Molecule:** `bh-axeruy` (M0) under the container-less umbrella `bh-2y1exo`.
**Inputs:** the ADR [`rust-front-end-python-payload-adr.md`](../design/rust-front-end-python-payload-adr.md)
and the seven M0 spike docs:

- [`bh-37jb2y`](bh-37jb2y-command-profile.md), the command profile;
- [`bh-1avl8r`](bh-1avl8r-payload-bootstrapper.md), PyApp against a custom uv bootstrapper;
- [`bh-jq2kyn`](bh-jq2kyn-release-pipeline.md), the cargo-dist release dry run;
- [`bh-k0z8wb`](bh-k0z8wb-workspace-gate-cost.md), the workspace and sccache gate cost;
- [`bh-jq2d7v`](bh-jq2d7v-plugin-boundary.md), the plugin boundary;
- [`bh-n0tooh`](bh-n0tooh-dependency-inventory.md), the runtime dependency inventory;
- [`bh-y2pzwq`](bh-y2pzwq-rust-anything-evaluation.md), the rust-anything evaluation.

**Operator decisions made after the ADR draft, folded in here** (all 2026-12-01):

- comment on `bh-4ac0he`, 06:17: the crates.io crate is named `beadhive`, and only `beadhive`;
- comment on `bh-4ac0he`, 06:24: Intel (x86_64) macOS is dropped (`bh-wtk4pb`), so G3 is scored
  on three targets;
- comment on `bh-4ac0he`, 07:32: the answers to the dependency inventory's four open questions;
- comment on `bh-2y1exo`, 07:35: keep the remote branch `spike/bh-jq2kyn-release-dry-run` until
  the migrations finish.

The recommended verdict is written into the ADR's
[Amendments](../design/rust-front-end-python-payload-adr.md#amendments) as if the operator
accepts it. If the operator rejects or changes it, the amendments are revised before the gate is
approved.

## Contents

- [The recommendation](#the-recommendation)
- [How the criteria are scored](#how-the-criteria-are-scored)
- [Scorecard](#scorecard)
- [Criterion by criterion](#criterion-by-criterion)
- [Where the value is, and where it is not](#where-the-value-is-and-where-it-is-not)
- [Verdict](#verdict)
- [Closing the partial gaps](#closing-the-partial-gaps)
- [Follow-ups filed during M0](#follow-ups-filed-during-m0)
- [Decisions the operator still owns](#decisions-the-operator-still-owns)
- [Input for the M1–M3 replan](#input-for-the-m1m3-replan)

## The recommendation

**GO, with conditions.** Build the Rust front end (M1–M3), and keep the all-Rust end state as
the direction, with M4 held at idea beads until M3 proves the approach, as the umbrella already
says.

No criterion is **not met**. Seven are met. Two are **partially met**:

- **G2**, fidelity, is proven on Linux only;
- **G4**, the offline install, works as a prototype but has not been packaged.

Neither gap is a feasibility question. Each is named work with a known shape, so this memo
carries both as M1 acceptance conditions rather than as a split verdict.

The case for GO rests on **per-call latency and the install story, not on aggregate time**. The
command profile found that the M3 native set saves about 9% of total `bh` wall time. Read
[Where the value is](#where-the-value-is-and-where-it-is-not) before approving.

## How the criteria are scored

- **Met:** the evidence shows the criterion as written, in prototype form, with caveats that do
  not change the answer.
- **Partially met:** part of the criterion is shown, and the rest is named work that M1 can do.
  The gap does not put feasibility in doubt.
- **Not met:** the evidence shows the criterion fails, or nothing shows it holds.

Three limits apply to every row:

- **Every spike ran on the shared factory host** (32 CPUs, load average between about 1 and 11).
  None ran in the isolated quiet-host perf suite. p50 figures are usable; p95 figures carry host
  noise.
- **Everything is prototype code** under `docs/spikes/scripts/`, not product code. Nothing was
  wired into `src/`, the build, the gate or the release.
- **The criteria text is `bh-axeruy`'s**, with two operator amendments: G3 has three targets,
  and G9's oracle is "ours, borrowing rust-anything's formats".

## Scorecard

| # | Criterion (as scored) | Score | Main evidence | Main caveat |
|---|---|---|---|---|
| G1 | Warm shim overhead ≤ ~20 ms p50 over the payload | **Met** | +0.5 to +3.6 ms p50; the shim alone costs +1.4 ms (exec), +2.3 ms (spawn) ([`bh-1avl8r` §1](bh-1avl8r-payload-bootstrapper.md#1-g1-warm-overhead-over-the-payload-n--300-to-1000-interleaved)) | Measured on a loaded host, not in the quiet-host perf suite the criterion names |
| G2 | Exit codes, INT/TERM, stdin and TTY identical, including hooks and bh-mcp stdio | **Partially met** | Identical in exec and spawn modes on Linux ([`bh-1avl8r` §3](bh-1avl8r-payload-bootstrapper.md#3-g2-fidelity-against-the-direct-payload-fidelitypy)) | macOS needed a stopgap to compile; its signal path was never tested at runtime ([`bh-jq2kyn` E1](bh-jq2kyn-release-pipeline.md#e1-the-branch-run-and-what-it-took-to-get-green)). The hooks printed nothing, so their JSON output was never compared |
| G3 | Binaries for linux x86_64, linux aarch64 and macOS arm64 built and attested in CI on a branch dry run, alongside the wheel attestation | **Met** | Run [46582800275](https://github.com/beadhive/beadhive/actions/runs/46582800275): all targets built and attested; `gh attestation verify` passed 12 of 12 subjects ([`bh-jq2kyn` E2](bh-jq2kyn-release-pipeline.md#e2-per-target-result-run-46582800275)) | Only through `dist build` in our own workflow. The spike workflow sits beside `release.yml`, not inside it. The x86_64-apple-darwin row is informational only |
| G4 | Offline install with the payload embedded | **Partially met** | Linux, no network: an 83.5 MB binary installs in 3.7 s ([`bh-1avl8r` §4](bh-1avl8r-payload-bootstrapper.md#4-g4-offline-install-with-the-embedded-payload-no-network-namespace)) | The release dry run never packaged or attested the offline bundle. Not tried on macOS. uv accounts for 63.7 MB of the size |
| G5 | Workspace with fmt, clippy, deny and tests fits the gate; sccache shared with a measured hit rate; inside the slot flock | **Met** | 9–18 s per Rust change on a warm-cache verify checkout; 0 s for Python-only changes once the key exists; 78–91.5% cross-worktree hit rate ([`bh-k0z8wb` verdict](bh-k0z8wb-workspace-gate-cost.md#verdict--go-for-g5-with-conditions-g6-holds)) | Four conditions. `SCCACHE_BASEDIRS` had no measurable effect, which corrects ADR Decision 10 |
| G6 | Nothing chosen forecloses Windows | **Met** | Shim, workspace and stdio plugin host all pass `cargo check --target x86_64-pc-windows-msvc`; dist plans an msvc zip and a PowerShell installer | The console-event and job-object mapping is unwritten, and C-building crates need a Windows toolchain answer |
| G7 | A language-neutral plugin boundary with measured cost and a migration path | **Met** | `bh-plugin/1` (JSON-RPC over stdio) passes binding parity on a real slot and real readers, at +1.0 to +2.5 ms on a 35 ms port call ([`bh-jq2d7v` verdict](bh-jq2d7v-plugin-boundary.md#verdict--go-option-a-the-out-of-process-bh-plugin1-protocol-g7-met)) | Prototype only. Reverse calls, backpressure, plugin installation and non-UTF-8 paths are open |
| G8 | Every runtime Python dependency has a Rust replacement or a written plan; ruamel.yaml and the LLM judge tried hands-on | **Met** | 28 rows, none blocking; yaml-edit matched ruamel byte for byte on 18 of 19 real edits; the judge matched on 15 of 15 scenarios ([`bh-n0tooh` verdict](bh-n0tooh-dependency-inventory.md#verdict--go-on-g8-met)) | The risk is maturity: yaml-edit is young, sigstore-rs is experimental, OTel is pre-1.0, rmcp churns, and the Dolt fence is not re-proved |
| G9 | An oracle chosen and shown to record and replay ≥ 5 catalog commands, one mutating, inside the hermetic fence | **Met** | 10 commands, 2 mutating, recorded and replayed at 10 of 10 inside `scripts/hermetic.sh`; drift caught 0.42.4 → 0.42.5 ([`bh-y2pzwq` §1](bh-y2pzwq-rust-anything-evaluation.md#1-record-and-replay-ten-catalog-commands-g9)) | The chosen oracle is our own harness, which M2 still has to build. The demonstration ran rust-anything over our fixture hooks |

## Criterion by criterion

### G1 — warm shim overhead: met

**Evidence.**
[`bh-1avl8r` §1](bh-1avl8r-payload-bootstrapper.md#1-g1-warm-overhead-over-the-payload-n--300-to-1000-interleaved)
interleaved 300 to 1000 runs of the custom shim against the payload's own console script. The
custom shim added **+0.5 to +3.6 ms p50** to `bh --version` and **+3.8 ms** to `bh --help`. With
`/bin/true` as the payload (n = 1000) the shim's own cost was **+1.4 ms in exec mode and +2.3 ms
in spawn mode**. The ceiling is 20 ms.

**Caveats.**

- **Venue.** G1 names the isolated quiet-host perf suite (`@pytest.mark.perf`,
  `BH_PERF_TESTS=1`). These runs were on the shared host, at load 1.9 to 4.3. Load makes the
  shim's time noisier, not shorter, so the margin of about 10× is safe to rely on. The formal
  run is still owed and is an M1 acceptance item.
- **Lazy imports do not threaten G1.** The command profile
  ([`bh-37jb2y` recommendation](bh-37jb2y-command-profile.md#recommendation), finding 1) warned
  that a slimmer payload "makes G1 harder". G1 is an absolute ceiling in milliseconds over the
  payload, and the shim's 1.4 to 2.3 ms does not depend on how fast the payload is. `bh-bpi6ws`
  can land at any time without putting G1 at risk.

### G2 — process fidelity: partially met

**Evidence.** [`bh-1avl8r` §3](bh-1avl8r-payload-bootstrapper.md#3-g2-fidelity-against-the-direct-payload-fidelitypy)
compared the shim with the direct payload in both exec and spawn modes. These all matched:

- exit codes (0, 2, and 0 from the hooks);
- stdout and stderr bytes;
- a full bh-mcp stdio session (initialize, `tools/list`, close by EOF and by SIGTERM);
- SIGTERM and SIGINT, sent by pid, by process group and as Ctrl-C on a pty;
- rich TTY output, byte for byte;
- the `bh-preflight.sh` and `hive-context.sh` hook scripts.

PyApp failed this criterion strictly, because its program name is `-c`.

**Why only partial.**

- **macOS was not tested at runtime.** The bootstrapper prototype never compiled on macOS:
  `libc::SI_KERNEL` and `SI_USER` are missing on Darwin. The release dry run made it compile with
  a `0x10001` literal as a stopgap, and nothing exercised the handler on a Mac
  ([`bh-jq2kyn` E1](bh-jq2kyn-release-pipeline.md#e1-the-branch-run-and-what-it-took-to-get-green)).
  macOS arm64 is one of the three supported targets, so G2 is open for a third of them.
- **The hook comparison covered exit status and silence only.** Both SessionStart scripts
  printed nothing in the test environment, so the JSON a hook injects was never compared.

**Not a gap.** An idle bh-mcp ignores SIGINT under every candidate, the direct payload
included. That is how the payload behaves, not something the shim does.

### G3 — three targets built and attested: met

**Evidence.** Run [46582800275](https://github.com/beadhive/beadhive/actions/runs/46582800275)
on the kept branch `spike/bh-jq2kyn-release-dry-run` built each target on a native runner
(`ubuntu-22.04`, `ubuntu-22.04-arm`, `macos-15`) and attested every archive. The installer,
formula, source tarball, checksum list and bottles were attested too. `gh attestation verify`
passed 12 of 12 subjects (the informational Intel row included), both in CI and on the
factory. The shell installer, the bottle pour and
the payload bootstrap through the shim passed on all three
([`bh-jq2kyn` E2](bh-jq2kyn-release-pipeline.md#e2-per-target-result-run-46582800275)).

The criterion says "alongside the existing wheel attestation". The spike workflow used the same
pinned `actions/attest` SHA and the same keyless OIDC trust as `release.yml`, so the two coexist
with no new trust root
([`bh-jq2kyn` E5](bh-jq2kyn-release-pipeline.md#e5-attestation-and-manifest-fit-with-releaseyml)).
They ran as separate workflows. Putting the shim jobs into `release.yml` is M1 work.

**Intel macOS.** By the operator's decision of 2026-12-01, the x86_64-apple-darwin row is
informational. The shim built, attested and ran on `macos-15-intel`. The payload did not install
there, because `cryptography` 49 and later ship no Intel-macOS wheels
([`bh-jq2kyn` E6](bh-jq2kyn-release-pipeline.md#e6-the-macos-x86_64-payload-does-not-install)).
That failure is the reason for the drop (`bh-wtk4pb`), not a G3 failure.

**Conditions the dry run found, carried into M1:**

- use cargo-dist **only through `dist build` in our own SHA-pinned workflow**, never its
  generated `release.yml`, which collides with our PyPI Trusted Publisher filename and creates
  releases
  ([`bh-jq2kyn` E3](bh-jq2kyn-release-pipeline.md#e3-cargo-dist-0340-is-usable-for-this-but-not-through-its-generated-workflow));
- `cargo publish --dry-run` fails until `index.json` is inside the crate
  ([E7](bh-jq2kyn-release-pipeline.md#e7-cratesio-packaging));
- the Linux binaries need glibc 2.34;
- the macOS archives are neither code-signed nor notarised;
- cargo-binstall resolved the metadata but never fetched a real release end to end;
- `brew audit` was not run, and no real Mac installed the shim;
- the prototype's names (`bhshim`) change before the first tag: the crate is `beadhive` and the
  binary is `bh`.

### G4 — offline install with the payload embedded: partially met

**Evidence.** In a network namespace with no routes, the custom shim's offline variant
installed and ran
([`bh-1avl8r` §4](bh-1avl8r-payload-bootstrapper.md#4-g4-offline-install-with-the-embedded-payload-no-network-namespace)).
It was one **83.5 MB** binary embedding uv (63.7 MB), CPython 3.12.13 and the wheelhouse. Its
first run unpacked them and built a 92 MB environment in **3.7 s**. PyApp's offline variant also
worked, but only with two non-default settings, and it took 8.4 s.

**Why only partial.**

- The ADR assigns the packaging half of G4 to `bh-jq2kyn`, and that spike says plainly: "An
  offline install from the shim was measured by `bh-1avl8r`, not here." No offline artifact was
  built in CI, attested or smoke-tested, and none was tried on macOS.
- The size question is open. uv is three quarters of the binary.
- How uv is acquired **online** is also unsolved: the prototype expects uv on `PATH`. That is not
  part of G4, but it is the same design question. See the gap table.

### G5 — the workspace fits the gate: met

**Evidence.** All from [`bh-k0z8wb`](bh-k0z8wb-workspace-gate-cost.md), at `-j4` on two
generated workspaces (a 3-crate base and a 316-line heavy tree):

| | base | heavy |
|---|---|---|
| fmt + clippy + test + deny, verify checkout, warm sccache | **8.9 s** | **17.7 s** |
| same, cold host and cold cache | 25.0 s | 57.5 s |
| warm target, leaf crate edited | 3.7 s | 4.4 s |
| sccache hit rate in a **second** worktree | **78.3%** | **91.5%** |
| Python-only change, once the `rust` key exists and the wiring is lazy | 0 s | 0 s |

Cargo runs inside the existing slot grant. No slot count is raised; the key gets its own
reservation, and `CARGO_BUILD_JOBS` is pinned to it.

**The four conditions G5 carries**
([verdict](bh-k0z8wb-workspace-gate-cost.md#verdict--go-for-g5-with-conditions-g6-holds)):

1. **An impact key must own `crates/**` before the first Rust file lands.** Until one does, any
   unowned path invalidates every key, and `check_native_impact_map.py` goes red. The key lives in
   HQ config, which only the operator publishes, so the publish lands with the first `crates/`
   commit.
2. **The sccache wiring must be lazy**, in a helper the Rust recipes source. Root justfile
   backticks cost about 34 ms on every `just` call, Python-only work included.
3. **No cross-worktree gain may be promised from `SCCACHE_BASEDIRS`.** It had no measurable
   effect: unset, set to the symlinked path and set to the resolved path all gave the same hit
   counts. The gain (26–62% of wall time) is bounded by `OUT_DIR` and by uncacheable crate types.
   This corrects ADR Decision 10.
4. **The key needs its own validation reservation.** The broker's fallback over-grants CPUs and
   under-grants memory for cargo.

**A related correction:** an empty `CARGO_INCREMENTAL` is not the same as an unset one, so
beadhive-app's wiring turns incremental builds off on hosts without sccache. It is filed there as
`bh-app-6h0e`. Our wiring leaves the variable unset when no wrapper resolves.

### G6 — Windows stays open: met

Every spike checked its choices against ADR Decision 2, and none forecloses Windows:

- the bootstrapper prototype passes `cargo check --target x86_64-pc-windows-msvc`, keeps `libc`
  behind `cfg(unix)` and has a spawn-and-wait path
  ([`bh-1avl8r` §7](bh-1avl8r-payload-bootstrapper.md#7-g6-windows));
- `dist plan` produces an msvc zip and a PowerShell installer
  ([`bh-jq2kyn` E10](bh-jq2kyn-release-pipeline.md#e10-windows-g6));
- the base workspace cross-checks for MSVC; the heavy one stops only at `ring`'s C build, which
  is a host toolchain gap ([`bh-k0z8wb` G6 notes](bh-k0z8wb-workspace-gate-cost.md#7-g6-notes-windows-stays-open-nothing-built));
- the stdio plugin host cross-checks for MSVC and uses pipes, EOF and kill, never signals
  ([`bh-jq2d7v` §8](bh-jq2d7v-plugin-boundary.md#8-windows-openness-g6-against-adr-decision-2));
- the dependency map has no Windows-blocking crate, and `fs4` covers `LockFileEx`
  ([`bh-n0tooh` E7](bh-n0tooh-dependency-inventory.md#e7-cross-cutting-findings)).

**Kept honest, not built** (all `bh-0mq18t` work):

- the mapping of INT/TERM to console control events and a job object is unwritten;
- no platform-directories crate is chosen yet (the prototype joins `HOME` by hand);
- C-building dependencies (aws-lc-sys, ring, tree-sitter) need a recorded Windows toolchain
  answer before they enter the shim's default graph;
- `scripts/rust-env.sh` is POSIX, and the plan keeps all of its logic in that one file;
- the plugin protocol needs an escape rule for non-UTF-8 paths.

### G7 — the plugin boundary: met

**Evidence.** [`bh-jq2d7v`](bh-jq2d7v-plugin-boundary.md) measured all three options:

- **(a)**, `bh-plugin/1`, is JSON-RPC 2.0 as NDJSON on stdio;
- **(b)** is WASM components on wasmtime;
- **(c)** is compiled-in Rust.

Option (a) served the real `worktree.manager@1` provider and the real `docs` and `git` beadlog
readers out of process. It passed through the real `discover_plugins` and the real
`bind_application_port`. Errors matched by kind, and all 134 and 4,851 reader artifacts were
equal. A call costs 0.04 to 0.06 ms; a real 35 ms port call costs +1.0 to +2.5 ms; a Python
plugin takes 150 to 300 ms to start. Neither real port could run inside WASI at all ("wasi does
not support processes"), and (c) rules out third-party plugins.

**Caveats** ([open questions](bh-jq2d7v-plugin-boundary.md#open-questions-none-blocking-g7)):

- reverse calls (`host/judge`) need a host that serves requests while it waits on its own;
- `reader/items` has no flow control;
- during M1–M4, a Python-to-Python round trip pays the codec twice (+2.2 s on 4.8 MB);
- plugin installation and per-plugin environments are unspecified;
- non-UTF-8 paths have no escape rule;
- OS sandbox adapters are not designed.

None of these blocks G7. The migration path is in
[the spike's recommendation](bh-jq2d7v-plugin-boundary.md#migration-path).

### G8 — every Python dependency has a Rust answer: met

**Evidence.** [`bh-n0tooh`](bh-n0tooh-dependency-inventory.md) built the inventory from the
manifests, `uv.lock` and an AST import walk: 80 core runtime packages, six extras, 17
`packages/*` distributions and vendored code. It produced 28 rows, each with a candidate crate
checked live on crates.io and an evidence level. Five rows were tried hands-on:

- **YAML editing:** `yaml-edit` 0.3.6 matched ruamel byte for byte on **18 of 19** edits of real
  host, fleet and hive documents and lost no comments. The one difference is the quoting style of
  a new key inside a flow mapping. `nondestructive` was ruled out because it wrote invalid YAML
  ([E3](bh-n0tooh-dependency-inventory.md#e3-comment-preserving-yaml-round-trips)).
- **The LLM judge:** a Rust port of `bh-judge-haiku` matched on **15 of 15** offline scenarios
  for exit status, stdout bytes, stderr, request body and headers. BAML is already a process
  boundary, not a Python dependency
  ([E4](bh-n0tooh-dependency-inventory.md#e4-the-backfill-llm-judge)).
- **Schemas:** the `jsonschema` crate compiles all 764 of our schemas.
- **The Beads client:** progenitor regenerates all 41 operations of the Beads client.
- **HTTP:** reqwest carried the judge port's requests and responses byte for byte (row 11).

**Residual risk is maturity, not capability.**

- yaml-edit is 16 months old, has one maintainer and is at 0.x.
- sigstore-rs describes itself as experimental.
- opentelemetry-rust is pre-1.0.
- rmcp went from 3.1.4 to 3.12.0 within a few months.
- The PyMySQL `StrictConnection` fence semantics are not re-proved against Dolt with
  `mysql_async`.
- Markdown token parity (pulldown-cmark against markdown-it-py) is unproven.

**The operator answered the four open questions** on 2026-12-01. They are recorded in ADR
amendment A8:

1. accept yaml-edit, pinned exactly, with yamlpatch as the fallback;
2. verify the release catalog through an external `cosign` call until sigstore-rs is stable;
3. compare help text by content against the catalog, not by bytes;
4. port `config set` and `unset` early, host-level only.

**A trap that matters beyond G8:** CPython 3.12 and later sum floats with compensation, so bh on
3.11 already prints different bytes from 3.12. **The replay oracle and the payload must pin the
Python minor version**
([E4, trap 1](bh-n0tooh-dependency-inventory.md#e4-the-backfill-llm-judge)).

### G9 — the behaviour oracle: met

**Evidence.** [`bh-y2pzwq` §1](bh-y2pzwq-rust-anything-evaluation.md#1-record-and-replay-ten-catalog-commands-g9)
recorded **ten** cases with rust-anything 5.1.0, built and run inside `scripts/hermetic.sh`
against a fixture hive with a private Dolt server. All ten replayed **10 of 10** against
installed 0.42.5 and against the M0 container's source. Two of the ten mutate the hive:

- `work claim` changes the bead and adds a branch and a worktree;
- `config set` rewrites the config file.

A canned "port" that prints the recorded output and does nothing passed the eight read cases
and **failed both mutating cases on their effects**, so the effect dumps are what make the
corpus bite. `app drift` caught the 0.42.4 → 0.42.5 change
([§2](bh-y2pzwq-rust-anything-evaluation.md#2-drift-across-two-bh-versions)).

**The chosen oracle: our own, borrowing rust-anything's formats and gate checks**
([verdict](bh-y2pzwq-rust-anything-evaluation.md#verdict--borrow-its-formats-and-gate-checks-into-our-own-oracle)).
The demonstration is already that mix. Everything that observed bh's effects was ours: the
fixture, the private server, reset and dump. The tool supplied the case format, the two-runs
rule, normalizers and digests, which is what we borrow.

**Caveats.**

- **The harness M2 must build does not exist yet.** G9 is met by a configuration we will
  reimplement, not by a component we can keep.
- **rust-anything fails four of the Decision 9 rules at the whole-app level**
  ([§5](bh-y2pzwq-rust-anything-evaluation.md#5-gate-checks-against-decision-9)):
  - rule 2: errors compare byte for byte, not by kind;
  - rule 3: a normalizer, or an edit accepted by deleting a digest, leaves no trace on the
    verdict;
  - rule 4: its own sandbox records a breakage as green;
  - rule 7: a dropped case and a canned read answer both pass.

  That is why we borrow from it rather than adopt it.
- **Cost.** One case took 4 to 6 s serially, almost all of it the Python reference. A corpus
  over the 83 read operations would take tens of minutes per replay unless each case owns its
  own fixture copy and cases run in parallel.

## Where the value is, and where it is not

The command profile ([`bh-37jb2y` §3](bh-37jb2y-command-profile.md#3-invocation-frequency-and-ranked-cost-14-days-2278-bh-invocations),
[verdict](bh-37jb2y-command-profile.md#verdict--go)) is the evidence the decision most needs to be
honest about.

**What a Rust front end does not buy.** Over 14 days, `bh` took **12.84 h** of wall time in
2,278 invocations on the factory. About **81%** of that went to the mutating `bh work` verbs
(assign, submit, claim, check, refine, approve, resume). Their time is git, signing, dolt,
dependency installs and validation, not startup, and they keep delegating to Python through M3
and well beyond. The whole recommended M3 native set saves **about 1.1 h of 12.8 h (8.7%)** per
14 days on this host. If the goal were aggregate host time, the front end would not be the first
thing to build:

- `bh-ez4hp4` measures and fixes those verbs (assign about 121 s, submit about 181 s);
- `bh-bpi6ws`, lazy imports, is estimated to take about 2 s off **every** Python call, delegated
  mutating verbs included, for a fraction of the cost.

**What it does buy.**

1. **Latency on the agent's critical path.** 48% of invocations (1,094) are read-only lookups,
   such as `bd show`, `work issue`, `work brief` and `config get`. Each costs 2.8 to 5.7 s to do
   work `bd` does in 0.3 s. Native, each drops to about 0.35 s. Even after `bh-bpi6ws`, a
   delegated read should still take about 2 s, so the native path stays about five times
   faster. Every agent blocked on a lookup waits for it.
2. **Every session start.** `bh hive context --hook-json` takes 4.3 s at every SessionStart on
   every seat. Native, it takes under 0.1 s.
3. **The install story.** Today's options are a from-source Homebrew formula that has drifted to
   0.8.3, a 129 MB uv tool environment, and a payload that cannot install on an Intel Mac. The
   alternative is prebuilt, attested binaries in 170 to 200 KiB archives, real bottles and an installer
   (G3).
4. **The operator's end state.** All of bh in Rust, which needs a front end before anything can
   be ported.

**What it costs.**

- Two languages in the gate until M5: a toolchain, a lint policy and a build cache on every host.
  G5 shows this is affordable.
- A second artifact family in every release.
- A drift check on every patch release, which ship every few days.
- A corpus whose replay is dominated by the slow Python side.

**Sequencing that follows.** Run `bh-bpi6ws` and `bh-ez4hp4` in parallel with M1, not after it.
They are cheaper, they help every delegated call for years, and nothing in M1–M3 depends on
them.

## Verdict

**Recommended: GO, with conditions.**

1. Approve the Rust front end. File M1–M3 as sub-epics under `bh-2y1exo`, with the scope in
   [Input for the M1–M3 replan](#input-for-the-m1m3-replan).
2. Keep the all-Rust end state as the direction. File M4 as idea beads only, in the order ADR
   Decision 8 sets as amended, until M3 proves the approach.
3. Carry the two partial criteria (G2 on macOS, G4 packaging) and G1's quiet-host run as **M1
   acceptance conditions**, not as open questions.

**The three strongest reasons.**

1. **Every load-bearing mechanism was shown working, not argued.**
   - The shim costs 1.4 to 2.3 ms.
   - Lockstep refusal works, with four distinct refusals (exit codes 70 to 73).
   - Three targets were built and attested, with 12 of 12 verifications passing.
   - The plugin boundary passed binding parity on real providers.
   - Ten catalog commands, two of them mutating, replayed inside the fence.
2. **No dependency is a blocking gap,** and the two that looked like blockers were tried
   hands-on and passed: ruamel.yaml comment round-trips (18 of 19 byte-identical) and the LLM
   judge (15 of 15).
3. **The value lands where agents wait:** about 4 s saved on 48% of calls and 4.3 s on every
   session start. The route is cheap to roll back through M3: the PyPI name is unchanged,
   `BH_NATIVE=0` exists, and unrecognised work delegates unchanged.

**Biggest risk: the dual-implementation tax, for years.** Until M5, every command that goes
native has two implementations. Every patch release must replay the corpus against the new Python
before it can ship. At 4 to 6 s per case serially, the oracle gets slow as the native set grows.
`config get` and hive routing make the native read set depend on layered config and the hive
registry, which change often in Python. Two things mitigate it:

- keep the M3 set small and read-only, which is exactly the profile's set;
- give M2 a parallel runner with per-case fixture copies before the corpus grows past the M3 set.

If drift refusals start blocking patch releases, the documented escape is an audited switch back
to Python, not loosening the gate.

**Why not a split verdict.** The bead allows "GO on the front end with G7/G8 carried as
follow-ups". G7 and G8 are met. The two partial criteria are on the front-end side, and they are
M1 work with a known shape, not reasons to doubt the route.

**Why not NO-GO.** No criterion failed. A NO-GO would rest on the 8.7% aggregate figure alone.
That would judge the front end by a goal it was never meant to serve, while dropping the latency,
distribution and end-state reasons that motivated it.

**What GO does not authorize.**

- No relaxation of the Decision 5 always-delegate set.
- No move of the PyPI name before M3's decision, and the payload distribution is renamed first.
- No native mutating `work`, `plan` or `bd` verb in M3. The one exception is host-level
  `config set` and `unset`, by the operator's answer 4.
- No `rust-anything setup`, and no rust-anything in any gate.
- No deletion of the spike branch before M5.

## Closing the partial gaps

The verdict is GO, so this is not a NO-GO proposal. It is the bead's gap-closing step, applied to
the criteria that are not fully met.

| Criterion | Why it is not fully met | Options (cost · risk) | Recommendation |
|---|---|---|---|
| **G1**, venue | Measured on a loaded host, not in the quiet-host perf suite | (1) Add a `@pytest.mark.perf` case for the M1 shim against its own payload (`/bin/true` and `bh --version`) · about half a day · none. (2) Accept the loaded-host figures · zero · the record names a venue it never used | **(1)**, as an M1 acceptance item. The 10× margin makes failure unlikely; the point is a record measured where G1 says |
| **G2**, macOS | The shim's macOS signal path never ran; the `0x10001` literal is a stopgap | (1) A tested macOS handler (`si_code` from `libc` where defined, else `nix`'s typed `siginfo`) plus a `fidelity.py`-style signal and TTY test in the macOS CI leg · 1–2 days · low. (2) Spawn-and-wait without signal forwarding on macOS · small · the child loses `kill(2)` signals sent to the shim, so G2 still fails. (3) Exec-only on macOS (no forwarding needed) · small · gives up the Windows-shaped path on macOS, which Decision 2 item 1 wants exercised | **(1).** Exec stays the default; the spawn path is tested on all three targets from the first M1 build |
| **G2**, hooks | The hook scripts printed nothing, so their injected JSON was never compared | Run `fidelity.py`'s hook cases inside a zero-footprint fixture hive, with the M2 oracle's fixture · small once the fixture exists · none | Fold it into the M2 corpus as cases for `hive.context`. M1 keeps the exit-status and silence check |
| **G4**, packaging | Offline install proven on Linux only; never built, attested or smoked in CI; 83.5 MB, mostly uv | (1) A **separate, optional offline bundle artifact** per target (uv, CPython, wheelhouse), attested with the rest and smoke-installed under no network in each runner · 2–3 days · artifact size and release time. (2) One fat binary · same work, 60–85 MB downloads for everyone · bad for the 369 KB online story. (3) Defer offline to M3 · none now · G4 stays partial and air-gapped hosts have no path | **(1)**, in M1. Evaluate zstd, a stripped uv and a trimmed CPython before choosing the format. On macOS the smoke has to run on the runner, as G3's did |
| G4's neighbour, **uv online** | The prototype needs uv on `PATH`; the release spike did not settle how it gets there | (1) The shim downloads a **hash-pinned** uv release on first run into `$BH_HOME`, with the uv version and per-target sha256 embedded at build · small · a first-run network dependency (already true for the payload). (2) Embed uv · +35–64 MB in every binary · defeats the small binary. (3) Leave it to the installer, bottle or formula · small · `cargo install` and hand-copied binaries break | **(1)**, with `BH_UV` kept as an override and a uv on `PATH` used only if its version matches the pin. The offline bundle (G4 option 1) carries the same pinned uv |

## Follow-ups filed during M0

These were filed while the spikes ran. They are not part of the replan, but they affect its
sequencing.

| Bead | What | Bearing on the front end |
|---|---|---|
| `bh-bpi6ws` (P1, open) | Import heavy subsystems lazily; about 2 s off every Python verb | **Do it alongside M1.** It is the cheapest win, it helps every delegated call for years, and it does not affect G1 |
| `bh-ez4hp4` (P1, in progress) | Measure and fix assign, claim, submit and check (81% of `bh` time) | Owns the time the front end cannot reach. Its fixes carry over when those verbs are ported |
| `bh-wtk4pb` (P2, open) | Drop Intel macOS: setup refuses it, docs say Apple Silicon only | Should land before M1's first release, so the release matrix and the setup guide agree |
| `bh-g999e7` (P2, open) | Declare PyYAML, platformdirs, `mcp`, pydantic and pydantic_core | Payload hygiene; a fastmcp release could break an import |
| `bh-35bbya` (P2, open) | `bh worktree rm` computes the path instead of resolving it | Unrelated to Rust. Found while cleaning up spike worktrees. Worth knowing before M4 ports worktrees: the oracle should record `rm` against a worktree outside bh's root |
| `bh-app-6h0e` (beadhive-app) | An empty `CARGO_INCREMENTAL` disables incremental builds on hosts without sccache | Our M1 wiring must not copy it. The variable stays unset when no wrapper resolves |

**Suggested by the spikes, not filed** (the dispatcher's call):

- a spike that re-proves the HQ SQL fence (deadline, no reconnect, verified TLS before auth,
  pinned IP) with `mysql_async` against a real Dolt server, before the HQ-client port
  ([`bh-n0tooh` recommendation 2.2](bh-n0tooh-dependency-inventory.md#recommendation));
- a test that Python and Rust compute the identical validation-slot directory, before any Rust
  code takes a slot;
- one combined PreToolUse hook script: bash and jq cost 61 ms on every `Bash` call, 14.9 min per
  14 days ([`bh-37jb2y` finding 4](bh-37jb2y-command-profile.md#recommendation));
- two behaviours the trap cases surfaced, not verified as bugs: `work claim --as` accepts any
  string, and `config set work.max_commits` stores 2⁶⁴
  ([`bh-y2pzwq` §7](bh-y2pzwq-rust-anything-evaluation.md#7-semantic-traps)).

## Decisions the operator still owns

None of these blocks the GO. Each has a recommendation the replan can take as the default if
the operator says nothing.

1. **Approve the verdict.** Approving this bead's review gate is the acceptance. The ADR's status
   line says so, and the acceptance date is the date the gate is approved.
2. **`config get` and the signed fleet layer**
   ([`bh-37jb2y` open questions](bh-37jb2y-command-profile.md#recommendation)). Recommendation:
   native for the host and hive layers; **delegate whenever the fleet layer takes part in the
   merge**, until the HQ authority verification port (M4 tier 1) lands. Verification stays in one
   place.
3. **Publishing the `rust` impact key.** It is HQ config, which only the operator publishes. It
   must be published in the same step as the first `crates/` commit, or the native impact map and
   the catalog drift check go red
   ([`bh-k0z8wb` open questions](bh-k0z8wb-workspace-gate-cost.md#open-questions-for-the-operator-and-the-m1-bead)).
   Recommendation: the operator publishes it when the M1 workspace bead is ready to merge, and
   that bead waits on the publish.
4. **Homebrew: real bottles or dist's binary formula.** Recommendation: **real bottles**, as the
   umbrella and Decision 7 say. With Intel dropped, that is one bottle per supported Apple
   Silicon macOS release plus two Linux bottles. The binary formula is the cheaper fallback if
   bottle runners become a burden.
5. **The Linux glibc baseline.** Recommendation: build on `ubuntu-22.04` (glibc 2.34) for M1, and
   add `-musl` targets only if a supported host needs an older glibc.
6. **Binding the shim's digests into the frame release manifest** (a `v2` predicate,
   [`bh-jq2kyn` release.yml item 7](bh-jq2kyn-release-pipeline.md#changes-m1-needs-in-releaseyml)).
   Recommendation: decide it in M1's release design bead, because it touches
   `frame-release-range-adr.md`. It is not a GO condition.
7. **HQ-touching operations in the M2 corpus.** Recommendation: exclude them until M4. They
   always delegate (Decision 5), and the fakes would need a fixture operator key to sign responses
   ([`bh-y2pzwq` open questions](bh-y2pzwq-rust-anything-evaluation.md#open-questions-not-settled-by-this-spike)).

## Input for the M1–M3 replan

This is input for the planner, not filed beads. Each sub-epic lands on main on its own under
`bh-2y1exo`. The ADR amendments ([A1–A11](../design/rust-front-end-python-payload-adr.md#amendments))
are the contract. Every check and submit stays on the validation-slot flock, and slot counts are
never raised.

### M1 — `feat(dist)`: the distribution shell

**The workspace and the gate.** These come first, in one change with the HQ config publish:

- **The `rust` impact key**, landing with the first `crates/` commit, plus its HQ config publish
  (an operator step). It owns `crates/*`, `Cargo.toml`, `Cargo.lock`, `rust-toolchain.toml`,
  `rustfmt*.toml`, `deny.toml`, `.cargo/*`, `.mise.toml`, `scripts/rust-*` and
  `docs/schemas/wire/*`. Add it to the `fast` and `inner` subsets and to `KEY_RECIPES`. Give it a
  reservation (`_res(2, 4, 2048)` and expected seconds). Then add an inert Pants `files` target
  and un-ignore `!.cargo/`. The full spec is
  [`bh-k0z8wb` recommendations 1–2](bh-k0z8wb-workspace-gate-cost.md#1-the-impact-key).
- **Decision 10's conventions:** the toolchain pinned to beadhive-app's 1.97.1, a date-pinned
  nightly for rustfmt only, workspace lints, and `deny.toml`. Pin sccache 0.17.0 and cargo-deny
  0.22.2 in `.mise.toml`.
- **Lazy sccache wiring** in `scripts/rust-env.sh`, sourced only by the shebang `rust-*` recipes:
  - `CARGO_INCREMENTAL=0` only with a wrapper, and left unset otherwise;
  - `CARGO_BUILD_JOBS` pinned to the reservation;
  - acceptance checks a measured hit rate, not that `SCCACHE_BASEDIRS` is set;
  - `[profile.dev] debug = "line-tables-only"`;
  - `CARGO_TARGET_DIR` off a memory-backed worktree root.
- **An offline form of `cargo deny`'s advisory database** for the hermetic gate, if the fence
  needs one (open in `bh-k0z8wb`).

**The shim crate.**

- The crate is named **`beadhive`**, and the binary **`bh`**. It is multicall over `bh`,
  `bh-mcp`, `bh-host-daemon`, `beadlog` and `beadhive-frame-bridge`, and forwards every command.
  It keeps the `bh --version` contract `bh-preflight.sh` relies on.
- The **custom uv bootstrapper** is a module of the shim crate, carrying forward the prototype's
  decisions ([`bh-1avl8r` recommendation 2](bh-1avl8r-payload-bootstrapper.md#recommendation)):
  - per-version payload directories under `$BH_HOME/payload/<version>/`, placed through a
    platform-directories layer;
  - an `.installing` marker, and an environment built in place;
  - a `.bh-stamp` holding the package version, the wire release and a hash;
  - exec by default on Unix, with spawn-and-wait built and tested from day one;
  - only `kill(2)` signals forwarded, and a fatal child signal re-raised;
  - the four Decision 6 refusals, each with its final exit code.
- **A first-run lock**, so a hook and a session that both start a first run cannot race.
- **A warm-path integrity policy.** Re-check the `RECORD` hash only when the stamp's mtime
  changes, or not at all. That is M1's call to record.
- **How uv is acquired:** a hash-pinned download on first run, with the version and per-target
  sha256 embedded, a `BH_UV` override, and a `PATH` uv used only if its version matches.
- **The Python minor version pinned** for the payload environment, the same minor the M2 oracle
  records under.
- **The wire release shipped in the wheel** (ADR "Gap M1 must close"). The payload reports the
  wire release it implements without slowing `bh --version`, so the stamp's `wire` field becomes
  an independent check.
- **A tested macOS signal handler**, and the fidelity tests run in the macOS CI leg (G2).
- **PATH-duplicate detection** in `bh setup` and `bh doctor`, from the umbrella.
- **The static fallback share** (Decision 9, rule 5), computed at build time from the (empty)
  ownership table.

**The release.**

- **`dist build` in our own SHA-pinned jobs** inside `release.yml`, never dist's generated
  workflow and never `dist host`
  ([`bh-jq2kyn` release.yml changes](bh-jq2kyn-release-pipeline.md#changes-m1-needs-in-releaseyml)).
  That means:
  - a `shim-build` matrix on native runners for the **three targets**: x86_64 and aarch64 Linux
    gnu, and aarch64-apple-darwin, with no x86_64-apple-darwin;
  - a `shim-global` job;
  - `publish` needing `[build, shim-build, shim-global]`, so the tag ships both families or
    neither;
  - a GitHub Release with the assets;
  - in-workflow `gh attestation verify`;
  - a per-platform smoke of the installer and bottle.
- **One version.** Add a commitizen `version_files` entry for `[workspace.package] version`,
  refresh `Cargo.lock` in a post-bump hook, and add `scripts/sync-shim-version.py --check`
  (pyproject equals Cargo equals the tag, and the embedded wire release equals `latest`).
- **`bh release` learns Cargo:**
  - version readers for pyproject and the Cargo workspace, which also closes `bh-g4ac8`;
  - `_RELEASE_METADATA_PATHS` and `_RECOVERY_PATHS` widened to `Cargo.toml` and `Cargo.lock`;
  - artifact checks in `preview`.
- **Real Homebrew bottles** for the supported targets, built from the dist archives (the repack
  flow the dry run proved). The `homebrew-tap` dispatch carries the shim, and the from-source
  formula is retired.
- **crates.io:**
  - vendor `index.json` into the crate, with a check that the copy equals the source;
  - run `cargo publish --dry-run` on every tag;
  - publish only when the operator calls for it;
  - publish the single `beadhive` crate only. `bh-infra-pyb` is re-scoped to that, and
    `cratesio` entries go into `manifests/`.
- **The offline bundle** as a separate, optional, attested artifact per target, with a smoke test
  under no network (G4).
- **A G1 perf case** in the quiet-host suite.
- **Recorded, not built:** the Windows msvc target and PowerShell installer (`bh-0mq18t`); macOS
  notarisation and Gatekeeper behaviour; the glibc baseline; an end-to-end cargo-binstall fetch,
  after the first real release.

**Keep.** The remote branch `spike/bh-jq2kyn-release-dry-run` is the reference for the real
paths. No M1 bead deletes it.

### M2 — `feat(catalog)`: catalog consumption and the oracle

**Catalog consumption** (no new export; the published `operation-catalog-v1.json` is the input):

- A `bh-catalog` crate that reads and validates the wire release at build time. It generates the
  Rust CLI tree and the native-ownership table skeleton. The build refuses a deprecated `latest`
  or a catalog that fails its schema.
- A Typer-against-generated tree diff test.
- **A help-content check**, by the operator's answer 3. It compares commands, arguments and flags
  in `--help` and usage with the catalog, not bytes. Help text is not in the byte-exact corpus.
- Rust types for the wire schemas M3 needs, and a Python-against-Rust `--json` conformance test.
- `schema_compile.py` from `bh-n0tooh` as a differential under the `rust` key.

**The oracle: our own**, in this repository, as a Python harness over `tests/harness`, run
inside `scripts/hermetic.sh`. It borrows rust-anything's formats
([`bh-y2pzwq` recommendation](bh-y2pzwq-rust-anything-evaluation.md#recommendation)):

- **The case format.** trycmd-compatible files (`<case>.toml`, `.stdout`, `.stderr`,
  `.effects`) in one folder per catalog operation, plus a `cases.json` holding a digest per case.
  Each case records the catalog operation, the wire release, the payload version and the
  **Python minor version**. Every `--json` stdout is validated against the operation's wire
  schema at record time.
- **Noise.** The two-runs rule plus named normalizers (timestamps, leases, revision hashes,
  worktree paths). **Every loosening flag is printed on the verdict's first line** (rule 3).
- **First-party effect dumpers:**
  - beads, with deps, labels, comments and gates;
  - git: refs, the worktree list and the per-worktree identity config;
  - the config layers;
  - the request logs of the HQ and `bd serve` fakes.

  They reuse `tests/harness/hive.py`, `world.py` and the shared-server isolation. No fixture
  builder lives outside `tests/harness`.
- **Errors by kind** (rule 2): the `✗ <Type>:` token, plus a defined kind for bd-passthrough
  errors, such as `work issue` on a missing id.
- **Rule 7 gate checks:**
  - a literal scan of native sources against recorded stdout;
  - a per-operation case-count baseline;
  - digests with no silent bypass;
  - a spawn allow-list: `bd` and `git` anywhere, the payload interpreter only from the shim's
    delegation module.
- **A drift run per operation on every release** (rule 6). A **parallel runner** with per-case
  fixture copies, inside the slot flock, before the corpus grows.
- **Corpus scope:** the M3 set first, with `hive.context` hook output as cases (G2). HQ-touching
  operations are excluded until M4, pending operator decision 7.
- **rust-anything** stays a pinned 5.1.0 optional cross-check that replays our trycmd files. It
  is never `setup`, never a gate dependency, and never harvests docs examples.
- **The ownership table and the switch audit log** (rule 8): a checked-in, append-only file
  beside the table, and a gate that refuses a table change without its entry.

### M3 — `feat(native)`: the first native commands

The read-only set from the command profile
([recommendation](bh-37jb2y-command-profile.md#recommendation)), plus `config set` and `unset`
early. Everything is recognise-or-delegate, `BH_NATIVE=0` forces Python, and every port must
replay at 100% before it enters the ownership table. In order:

1. **`bh hive context --hook-json`.** It runs at every SessionStart and is registry-only logic.
2. **`--version`**, answered from the lockstep version, and **help and completion** from the
   generated tree, once M2's content check passes.
3. **`bh bd show`, `comments`, `list` and `search`**, through an explicit read-verb allow-list
   (the catalog models `bd` as one opaque action) with native hive routing. Mutating bd verbs
   delegate.
4. **`bh work issue`, `brief`, `show`, `ready` and `list`.**
5. **`bh config get`**, native for the host and hive layers. It delegates whenever the signed
   fleet layer takes part (pending operator decision 2).
6. **`bh config set` and `unset`, and `set --hive` where it is host-level**, right after
   `config get`, by the operator's answer 4. The gates:
   - `yaml-edit` **pinned exactly**, with yamlpatch as the block-style fallback;
   - `yaml_roundtrip.py` as a differential under the `rust` key;
   - the replay corpus.

   Writes that publish fleet config to HQ stay delegated (`hq_write`, Decision 5).
7. **`bh worktree path`.**

Also in M3:

- the invocation fallback counter, on for the factory from M3 (rule 5);
- the anti-cheat gate live on real ports;
- `judge_conformance.py` stays with backfill (M4), not here;
- **re-run the `bh-37jb2y` profile** after M3, to confirm the per-call drop (about 4.5 s to about
  0.35 s) and to read the invocation share;
- **the PyPI decision** at the end of M3: whether the `beadhive` name moves to a maturin
  `bindings = "bin"` wheel. If it does, the payload distribution is renamed first, or the shim's
  `uv pip install beadhive==X` installs itself
  ([`bh-jq2kyn` E9](bh-jq2kyn-release-pipeline.md#e9-maturin-bindings--bin)).

**Not in M3:** every mutating `work`, `plan` or `bd` verb; anything `hq_write`, `interactive`,
`secret_material` or privileged; `host *`; and `plan show`, which is slow and valuable but has a
bigger surface.

### Plugin boundary P1 and P2 — Python-only, in parallel with M2–M3

These are behaviour-neutral steps that move nothing by default
([`bh-jq2d7v` migration path](bh-jq2d7v-plugin-boundary.md#migration-path)):

- **P1, publish the contract.**
  - The `bh-plugin/1` protocol schema (`plugin-protocol:1`).
  - Per-port payload schemas generated from the frozen dataclasses. Promote `bdlg-evidence-v1`
    and `bh-judge-v1`.
  - A compatible `runtime` member in `plugin-manifest-v1`.
  - Conformance fixtures recorded from the Python providers.

  All of it ships in a wire release. P1 settles three questions: reverse calls (`host/judge`),
  backpressure for `reader/items`, and the non-UTF-8 path escape.
- **P2, the Python host side.**
  - Grow `ProcessManifestSource` and the proxy providers into each composition root.
  - Ship `bhplugin_sdk.py` as a stdlib-only `beadhive-plugin-sdk`.
  - Gate it behind `plugin_kernel.allow_external_entry_points` (default off) plus a per-plugin
    opt-in.
  - Turn `bh plugin <id> …` CLI projections into exec passthrough, which also takes plugin
    imports out of bh's start-up (coordinate with `bh-bpi6ws`).

### M4 — idea beads only, in this order

The tiers are ADR Decision 8 as amended by A7 and A8:

1. **Tier 1, hot and simple:**
   - worktrees;
   - the host daemon and Frame Bridge;
   - the beads client (progenitor);
   - the HQ client and authority verification, whose SQL transport waits for the Dolt fence
     spike. Lifting the privileged clause of Decision 5 is an operator amendment once this lands.

   Then `bh-mcp` on rmcp, once its operations are native.
2. **Tier 2, the plugin boundary:**
   - repackage first-party plugins as out-of-process plugins, in order: pants, the beadlog
     readers and strategies, tracker-github and beadlog-xtdb, the event-only plugins, herdr, and
     the Gas City runtime last;
   - then the Rust `bh-plugin-host` crate.
3. **Tier 3, ecosystem-heavy, in rising dependency risk:**
   1. backfill, including the judge;
   2. the validation broker;
   3. beadlog and XTDB;
   4. Gas City;
   5. GitHub tracker;
   6. the plugin host's first-party plugins;
   7. OTel;
   8. release-catalog sigstore last, through `cosign` until sigstore-rs is stable.

TOML through `toml_edit` is a future config-format option (operator, answer 1), not an M1–M4
commitment.

### Bookkeeping at the replan

- Record the oracle choice (ADR amendment A9).
- Re-scope `bh-infra-pyb` to the single `beadhive` crate.
- Leave `bh-0mq18t` deferred, with Decision 2 as the review checklist.
- Keep the spike branch until M5, or until the operator says otherwise.
