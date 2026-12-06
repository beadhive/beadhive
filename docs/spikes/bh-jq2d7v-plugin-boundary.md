# Spike `bh-jq2d7v` — a language-neutral plugin boundary for an all-Rust bh

**Bead:** `bh-jq2d7v` · **Seat:** `dev/rust-plugins` · **Type:** research-only (prototype code only
under `docs/spikes/scripts/bh-jq2d7v/`; no product code)
**Feeds decision on:** `bh-4ac0he` (GO/NO-GO for the Rust front end, criterion **G7**, and G6 for
Windows); the ADR [`rust-front-end-python-payload-adr.md`](../design/rust-front-end-python-payload-adr.md),
Decisions 2, 3, 8 and 9.

## Question

Today every bh plugin runs inside the Python process. The ADR's end state (Decision 8) is an
all-Rust bh in which plugins "run out of process across the language-neutral plugin boundary.
They are never loaded into bh." The question has two parts:

1. **Which boundary should that be?** The options are (a) an out-of-process protocol (JSON over
   stdio, message shapes published with the wire catalog, in the spirit of MCP and LSP), (b) WASM
   components (wasmtime plus WIT), and (c) compiled-in Rust only.
2. **Can today's plugin kernel and the beadlog entry points actually move to it?** That needs a
   measured per-call cost, parity with today's capability binding, and a migration path for
   first-party and third-party plugins. This is GO criterion G7.

The planner went in recommending (a), with (b) as a possible later addition. This spike confirms
or overturns that on evidence.

Out of scope: porting any plugin, the shim and bootstrapper (`bh-1avl8r`), the release pipeline
(`bh-jq2kyn`), and the Python dependency map (`bh-n0tooh`).

## Method

1. **Inventory from the code, not from memory.** I read `src/beadhive/kernel/plugins/`
   (discovery, binding, builtins, manifests, versions), which now forwards to
   `packages/beadhive-plugins/` for the contracts, binding, lifecycle and worktree slots. I also
   read `src/beadhive/kernel/lifecycle/`, the legacy facade `src/beadhive/plugins.py` with
   `plugin_runtime_catalog.py`, every composition root that binds a capability
   (`grep ProviderBinding( / bind_application_port( / CapabilityKey(`), every `entry_points(`
   consumer, every `[project.entry-points.*]` table in `pyproject.toml` and `packages/*/pyproject.toml`,
   the first-party integrations, and the wire schemas `docs/schemas/wire/v2.38.0/plugin-manifest-v1`
   and `plugin-config-*`. For call frequency I used the 14-day command profile from `bh-37jb2y`
   and the call sites themselves.
2. **Prototype of option (a)**, in `docs/spikes/scripts/bh-jq2d7v/` (see its
   [README](scripts/bh-jq2d7v/README.md)). The protocol is `bh-plugin/1`: JSON-RPC 2.0, one JSON
   object per line on the plugin's stdin and stdout, as MCP's stdio transport does. The draft
   message schema is in `protocol/bh-plugin-v1.schema.json`. The prototype covers one real
   capability slot and one real beadlog reader:
   - **`worktree.manager@1`**, served by the real `beadhive_worktrees.NativeGitWorktreeManager`
     out of process (`plugin_worktree_native.py`), with one `worktree.created` lifecycle
     subscription.
   - **`beadlog.readers`**, the real `docs`, `git` and `planning` readers, found by the real
     `discover_readers` and served out of process (`plugin_beadlog_readers.py`).
   - **A Python host** (`host_py.py`), the shape bh has during M1–M4. Discovery is the real
     `discover_plugins`, fed by a new `ManifestSource` that reads an installed plugin's manifest
     file and starts nothing. Binding is the real `bind_application_port`, handed a proxy that
     satisfies the port's runtime-checkable `Protocol`.
   - **A Rust host** (`rust/host-stdio`), the end-state shape, which also serves as a Rust echo
     plugin for measuring the transport floor.
3. **Option (b) measured, not guessed.** `rust/host-wasm` is a Rust host on **wasmtime 51.0.0**
   (crates.io; Apache-2.0 WITH LLVM-exception) with the component model and WASI preview 2.
   `wasm_guest/app.py` is built into a component with **componentize-py 0.25.1** (PyPI). It
   bundles the *same* port code (the native worktree manager and the docs reader) and exports a
   WIT world whose one function carries the same JSON-RPC text, so the comparison is like for
   like. Both tools were the planner's suggestions; this run is the first hands-on check.
4. **Option (c) measured** as a Rust trait-object call carrying the same JSON value, and as the
   same `git worktree` effects run directly from Rust.
5. **Harness.** Each timing is p50 and p95 of `perf_counter_ns` (Python) or `Instant` (Rust).
   Per-call rounds are interleaved so host drift hits both sides alike. The factory host has 32
   CPUs and is shared: load averages were 1.8–2.3 for the Rust host run, 2.8 for the WASM run and
   3.3–3.7 for the Python host run. That is never idle, and it is not the quiet-host perf suite,
   so read the p95 columns as noisy and the p50 columns as the result. Raw output is in
   `results/`. All cargo builds ran at `-j 4` with `target/` outside the repository; the
   `target/` directories were deleted afterwards.

## Evidence

### 1. Inventory: every plugin, capability slot and entry-point group today

**1a. Built-in kernel manifests.** There are eight `BUILTIN_PLUGIN_IDS`
(`kernel/plugins/builtins.py:11`). Each one is a `plugin-manifest-v1` JSON resource, validated
by `discover_plugins` with no import. The implementation is imported only when the plugin is
selected: either by a composition root's `import_module` or by the legacy facade's runtime
catalogs (`plugin_runtime_catalog.py:31`, `:41`).

| Plugin | Capability (`provides`) | Lifecycle subscriptions | How it is loaded and called | Call frequency, latency sensitivity | What crosses the boundary | Its own external effect |
|---|---|---|---|---|---|---|
| `pants` | `build.impact@1`, `build.verify@1` | none | `bootstrap/impact.py:47` binds `ImpactBackend` (`analyze(ImpactRequest) -> BackendImpact`) and imports `beadhive_pants.impact` only when selected; `BuildVerifier.verify(repo)` runs in doctor and readiness; the CLI is `bh plugin pants …` | once per `check`, `submit`, `merge` or attest; seconds of Pants work, **insensitive** | changed paths, keys and selectors in; owners, dependents, selected keys and version out; diagnostics | `pants` subprocess |
| `tracker-github` | `tracker.adapter@1` | none | `bootstrap/tracker.py:255` imports `beadhive_tracker_github.factory` when selected; `TrackerReader` / `TrackerIdentity` plus grant-gated writers (`modules/tracker/contracts/ports.py`) | per intake sync, paged; **network-bound** | queries and pages of issues, comments, ids and labels; `WriteGrant`s; the `GH_TOKEN` credential | HTTPS |
| `beadlog-xtdb` | `beadlog.store@1` | none | `bootstrap/beadlog_store.py:111` imports `beadhive_beadlog_xtdb.factory`; `BeadlogStore.snapshot/loader/close`, loader `export()` / `load(events, dry_run)` | per backfill load or export; **throughput**, not latency | streams of `BeadEvent`s and a snapshot; the `xtdb-password` credential (fnox) | XTDB pgwire |
| `herdr` | `agent.session@1` (`HerdrAgentSessionPort`: commit, observe, recover, teardown); it also presents `workspace.binding@1`, which is declared in code (1b) | `host.readiness`, `hive.onboarding` | `integrations/herdr/cli.py:86` binds the built-in provider; the facade (`plugins.py`) binds readiness and onboarding | per seat launch, observe and teardown; **interactive** (seat start) | launch commands, receipts and evidence | Unix socket plus `herdr` subprocess (`integrations/herdr/transport.py`) |
| `hitch` | `agent.runtime@1` | `host.readiness` | facade, `beadhive.hitch_plugin` | per launch; readiness | argv and environment for an agent launch | `hitch` via `run.run` |
| `orca` | `workspace.worktree@1` | `host.readiness`, `hive.onboarding`, `hive.retiring` | facade, `beadhive.orca` | onboarding, retire, readiness; rare | repo lists, `orca status --json` | `orca` via `run.run` |
| `repowise` | `analysis.repository@1` | `host.readiness`, `hive.onboarding`, `worktree.creating`, `worktree.created` | facade, `beadhive.repowise_plugin` | **per worktree create** (claim, assign, resume), best-effort; readiness | hive and worktree ids, paths; `REPOWISE_API_TOKEN` | `repowise` via `run.run` |
| `observaloop` | `observability.loop@1` | none | facade, `beadhive.observaloop` | rare (CLI) | environment, status | `observaloop` subprocess |

**1b. Capability slots declared in code.** These are bound through the same kernel but have no
manifest provider today:

| Slot | Port | Provider and call site | Frequency |
|---|---|---|---|
| `worktree.manager@1` | `create(spec)`, `attach(spec)`, `remove(handle, force)`, plus constant `binds` and `remove_releases_bindings` (`beadhive_plugins/worktree_slots.py:28`) | built-in `native` only (`worktree.py:563` composes a one-entry `DiscoveryResult` and calls `bind_application_port`) | per claim, assign, resume, merge and abandon: about 35 ms of `git` per create-plus-remove |
| `workspace.binding@1` | `bind(handle)`, `release(handle)` | Herdr presenter | per worktree with a presenter |

**1c. Lifecycle events.** The kernel owns 26 events in five families: plugin (7), hive (4),
worktree (5), agent-launch (4) and host (6). They are in `beadhive_plugins/lifecycle.py`. Built-in
manifests declare **10 subscriptions**: herdr 2, hitch 1, orca 3, repowise 4. All are
best-effort with a 30 s timeout. `LifecycleDispatcher` (`kernel/lifecycle/dispatcher.py`)
delivers them, through the facade's `Plugin` callbacks (`on_onboard`, `on_retire`, `readiness`,
`wt_creating`, `wt_created`; `plugins.py:60–77`). No manifest subscribes to an agent-launch
event yet.

**1d. CLI projections.** `presentation.cli` maps `bh plugin <id> …` to a Typer app. `cli.py:181–184`
mounts every plugin app **when `bh` starts**. That is part of the 4 s startup floor that
`bh-37jb2y` measured: `hitch_plugin` alone accounts for 1.07 s of cumulative import time.

**1e. Entry-point groups.** This is where third-party code can reach bh today.

| Group | Registered by | Loaded by | Gated by `plugin_kernel.allow_external_entry_points`? | Call shape and frequency | What crosses the boundary |
|---|---|---|---|---|---|
| `beadhive.plugins.v1` | nobody | reserved: `ExternalEntryPointSource` (`discovery.py:594`) yields manifest bytes only | **yes**, default `False` (`config/contracts.py:4327`) | **never**: no product code instantiates the source | manifest bytes |
| `beadlog.readers` | `beadlog-sources` (docs, git, planning); the `beadhive` wheel; `beadhive-tracker-github` (github, also via `backfill_history.py:97`) | `beadlog_sources.readers.discover` (`readers.py:35`), entry points merged with a built-in table | **no**: imports in process | `SourceReader.read(ReadRequest) -> Iterable[Artifact]`, per `beadlog read` or backfill run; **streaming**: 134 artifacts (183 KB) from `docs` and 4,851 artifacts (4.8 MB) from `git` on this repo | root, options and cursor in; `bdlg-evidence-v1` artifact records out (already JSON-serialisable: `Artifact.to_json/from_json`) |
| `beadlog.sources` | `beadlog-sources` (bd, bd-history, docs, git-commits, planning) | `discover_strategies` (`readers.py:37`) | **no** | `SourceStrategy.extract(ExtractRequest) -> Iterable[BeadEvent]`; **the request carries a `JudgmentPort` back into the host** (`contracts.py:46`) | baseline events in, proposed events out, plus judge calls in the reverse direction |
| `beadhive.runtimes` | `beadhive-gascity` | `runtime_names.load_entry_point` (`:108`) when `work.runtime` names it | **no** | `Runtime.schedule/observe/on_gate_resolved/cancel/notify/close/check_launch`; `observe` runs on every dispatch-loop tick, the most latency-sensitive plugin call | roles, handles and outcomes |
| `beadhive.plugin_settings` | `beadhive-gascity` | `plugin_settings._load_check` (`:242`) | **no** | returns a JSON Schema (data, not behaviour) | a schema |

**1f. Out-of-process precedents already in the tree.** Two are fail-closed, versioned JSON
envelopes on a subprocess's stdio:

- `bh-judge/1` (`beadlog_sources/judges.py:35`, `CommandJudge` `:341`): one subprocess per
  judgement, a packaged JSON Schema, falling back to the deterministic judge.
- `jevwrap/select/1` (`selective_validation.py:509`): a semantic test selector.

In addition, **every first-party integration's real work is already an external process, socket
or network call.** The Python "plugin" is an adapter between a port and that effect (table 1a,
last column).

**1g. Counts.** 8 built-in plugins; 11 capability slots in use (9 declared in manifests, 2 in
code); 26 lifecycle events and 10 subscriptions; 5 entry-point groups, 4 of them live, with 11 distinct
registrations (4 readers, 5 strategies, 1 runtime, 1 settings schema). The root `beadhive` wheel
registers the same 8 beadlog entries again, and `github` also arrives through
`backfill_history.py:97`. There are 2 subprocess JSON envelopes. **Zero third-party plugins can be
loaded through the kernel today.** Third-party code reaches bh only through the ungated
in-process groups `beadlog.*` and `beadhive.runtimes`.

### 2. The prototype preserves capability-binding parity (`results/python-host.json` → `parity`)

| Check | Result |
|---|---|
| Discovery: built-in manifests plus the process `ManifestSource`, run through the real `discover_plugins` with `allow_external_entry_points: true` and `host_executables={"git": "2.55.0"}` | no diagnostics; `worktree.manager@1` selected owner `spike-worktree-native`; the plugin was **not started** by discovery |
| Binding: the real `bind_application_port(WORKTREE_MANAGER_KEY, …)` given a `ProviderBinding` around `RemoteWorktreeManager` | returns the proxy; the runtime-checkable `WorktreeManager` `Protocol` check passes |
| Port attributes (`binds`, `remove_releases_bindings`) carried in the `initialize` result | equal to the in-process manager |
| create and remove of a real linked worktree | handle equals `WorktreeHandle.of(spec)` on both sides; the removal receipt matches |
| Error identity (create on an existing branch) | both sides raise `WorktreeManagerError`, returncode 255, same path: the error is matched by kind, as Decision 9 rule 2 requires |
| `lifecycle/deliver` for the declared `worktree.created` subscription | delivered (`{}`) |
| Handshake | the plugin refuses a different protocol or plugin-kernel major; the wire release is carried but not yet checked; the plugin returns the sha256 of its manifest and the host refuses a mismatch (`host_py.py`, and in Rust `Plugin::spawn`) |
| Reader parity: `docs` and `git` through the proxy versus in process | **every artifact equal** (134 and 4,851), each re-verified on arrival by `Artifact.from_json`, which recomputes the id; `header_options` equal |
| Clean shutdown | `shutdown` request then EOF; exit 0 |

### 3. Per-call latency, all three options measured (p50, p95 in brackets)

| Measurement | (a) stdio, Rust host | (a) stdio, Python host | (b) WASM, wasmtime | (c) compiled-in Rust |
|---|---|---|---|---|
| Empty call round trip | Rust plugin **0.039 ms** [0.066]; Python plugin **0.060 ms** [0.102] | Python plugin 0.093 ms [0.171] (an in-process no-op is 0.0003 ms) | Python guest **0.026 ms** [0.051] | **0.00005 ms** (51 ns, the timer floor) |
| 64 KiB payload round trip | Rust plugin 0.44 ms [0.64]; Python plugin 0.71 ms [1.14] | 1.12 ms [1.64] | 0.61 ms [0.65] | 0.0034 ms (one clone) |
| **Real port: `worktree.manager@1` create plus remove** (2 calls, real `git`) | **37.75 ms** vs 35.25 ms for the same git run directly from Rust: **+2.5 ms (+7 %)** | **37.32 ms** vs 36.31 ms in process: **+1.0 ms (+3 %)** | cannot run: `OSError: [Errno 58] wasi does not support processes` | 35.25 ms |
| **Real reader: `docs`** (134 artifacts) | 2,261 ms vs 2,227 ms in process (the in-process figure is from the Python-host run): **+34 ms (1.5 %)** | 2,288 ms: **+61 ms (2.7 %)** | cannot run as shipped: `SourceError: cannot run git`; with `first_add=false`, 134 artifacts in 708 ms against 227 ms natively on the same code path (**3.1×** slower; one run) | n/a |
| **Real reader: `git`** (4,851 artifacts, 4.8 MB) | 3,105 ms vs 2,008 ms: **+1.1 s**, which is the plugin's `to_json` encode (1,264 ms measured) | 4,198 ms: **+2.2 s** (encode 1,264 ms plus host decode and id re-verification 1,809 ms, partly overlapped) | cannot run (git) | n/a |
| **Start a plugin** (spawn or instantiate, plus handshake) | bare Rust process 1.9 ms; Rust plugin **2.1 ms**; Python worktree plugin **151 ms** [260]; Python readers plugin **267 ms** [366] | 152 ms / 304 ms (`python -c pass` is 30 ms) | instantiate plus first call **1.6 ms**; load of the precompiled component **40 ms**; first-ever compile **1.56 s** (Cranelift, cached after that) | 0 |

Reading the numbers:

- **The protocol's own cost is tens of microseconds per call** and stays below 1 ms for a
  64 KiB message. That is invisible on every slot in table 1a, all of which do milliseconds to
  seconds of git, Pants, socket or HTTP work per call. The one real slot measured costs +1.0 ms
  (Python host) or +2.5 ms (Rust host) on a 35 ms operation.
- **The real cost of moving a Python plugin out of process is start-up, not calls:** 150–300 ms,
  almost all of it the plugin's own imports (`beadhive_worktrees` 122 ms, `beadlog_sources`
  268 ms by `-X importtime`). It is paid once per bh invocation that uses the plugin, and only if
  it does. Today the same imports are paid on every `bh` start, because plugin CLI apps are
  mounted at startup (1d).
- **For bulk streams the cost is serialisation, and it moves rather than appears.** The `git`
  reader's +1.1 s is the plugin encoding 4,851 records. Both `beadlog read`
  (`packages/beadlog-sources/src/beadlog_sources/cli.py:221–226`) and backfill
  (`backfill_history.py:227`, `write_evidence`) already serialise every artifact on the way to
  disk, so a host that writes the records it received, instead of re-encoding them,
  pays only transport and verification. A Python-to-Python round trip (M1–M4) pays the codec
  twice: +2.2 s on 4.8 MB.
- WASM is faster per call than a pipe (0.026 against 0.060 ms) and starts faster than a Python
  process (1.6 against 151 ms). Neither advantage matters for the slots we have, and **neither
  real port could run inside it** (5).

### 4. Versioning against the wire catalog

- **(a)** The message shapes are JSON Schema documents, like every artifact in
  `docs/schemas/wire/v<ver>/`, so they can be registered in `release.json` and `index.json` and
  checked by `just wire-schema-compat` without new tooling. The draft URN is
  `urn:beadhive:wire-schema:plugin-protocol:1`. Port payloads become per-port artifacts (for
  example `port.worktree-manager:1`). Two already exist as packaged schemas in
  `beadlog_sources/schemas/` and only need promoting: `bdlg-evidence-v1` for reader output and
  `bh-judge-v1` for the judge. The handshake carries the protocol major, the
  plugin-kernel version and the **wire release** (2.38.0 here), so the same lockstep rule as
  Decision 6 can refuse a plugin built against a deprecated release. The manifest digest ties the
  running process to the manifest discovery validated.
- **(b)** WIT is a second interface-definition language beside JSON Schema. Either the WIT carries
  JSON strings, as the prototype's `call: func(request: string) -> string` does, and then adds
  nothing to the contract; or it carries typed records per port and duplicates every schema in a
  language our catalog tooling does not read.
- **(c)** The contract is Rust crate APIs. The catalog still describes the CLI, but nothing
  outside the bh build can implement a port.

### 5. Sandboxing, and what today's plugins need (`results/wasm-host*.json`)

The WASM guest ran the same code the stdio plugins serve, with the repository preopened read-only
at `/repo`:

| Experiment | Result in WASM |
|---|---|
| `subprocess.run(["git", "--version"])` | `OSError: [Errno 58] wasi does not support processes.` |
| `NativeGitWorktreeManager.create(spec)` | the same `OSError`: the slot's whole job is running `git` |
| `DocsReader.read` (default options) | `SourceError: cannot run git` (first-add dates) |
| `DocsReader.read` (`first_add=false`), first build | `LookupError: unknown encoding: utf-16-be`. componentize-py snapshots the interpreter after import, so a codec that is looked up lazily is missing. |
| the same, after `app.py` imports every codec | works: 134 artifacts in 708 ms, 3.1× slower than native CPython on the same fallback path. The native venv takes the markdown-it-py path (2.2 s), which the guest did not bundle. |

This is the decisive fact for (b). WASI's sandbox denies exactly what every plugin we have
exists to do: spawn `git`, `pants`, `herdr`, `orca`, `repowise`, `hitch` or `observaloop`, and
open sockets or HTTPS (table 1a). Making them work means the host provides "run a process" and
"open a connection" imports. That hands back the ambient authority the sandbox was for, and
costs a host-side broker for every effect.

Option (a) gives process isolation: a separate address space, and a crash or hang that cannot
corrupt bh. It is not a sandbox by itself. What the host does control is what it hands over: only
the plugin's own `plugins.<id>` config and only the credentials the operator granted. Declared
`permissions` remain advisory today, as they are in process. OS-level confinement (Landlock or
seccomp on Linux, a macOS sandbox profile, a Windows AppContainer or job object) can wrap the
spawn as an optional adapter. (c) has no isolation at all.

### 6. Authoring cost, including "still writable in Python"

- **(a)** Any language that can read and write lines on stdio. In Python, the SDK is
  `bhplugin_sdk.py`: 207 lines, stdlib only, no `beadhive` import. Today's classes are served
  **unchanged**: `plugin_worktree_native.py` is 54 lines and `plugin_beadlog_readers.py` is 44,
  and the latter is in effect a bridge that serves whatever `beadlog.readers` entry points its
  environment has installed. A plugin keeps its own dependencies, native extensions included, in
  its own environment.
- **(b)** Python works through componentize-py, but each plugin becomes a **23.9 MB component**
  (39.4 MB precompiled) that bundles CPython. It cannot use native-extension wheels unless WASI
  builds of them exist, cannot spawn processes, needs its lazy imports pinned at build time (the
  codec failure above), and runs CPython about 3× slower. Authors need a second toolchain (WIT,
  componentize-py or cargo-component).
- **(c)** Rust only, built into bh's own release. No third party can add a plugin. That
  contradicts Decision 8 ("Third-party plugins may still be **written** in Python after M5").

### 7. Lifecycle and crash isolation

- **(a)** A plugin crash shows up as EOF on its stdout and becomes a typed failure (the
  prototype's `ProtocolError`). The kernel's existing `DeliveryPolicy` (timeout, criticality,
  retry, compensation) applies unchanged on the host side, and a hung plugin can be killed.
  Shutdown is a `shutdown` request then EOF; there are no signals.
- **(b)** Traps are isolated per instance, and epoch or fuel interruption bounds runtime. The guest
  shares the host's process, so a runtime bug or out-of-memory takes bh down.
- **(c)** A panic in a provider is a panic in bh.

### 8. Windows-openness (G6, against ADR Decision 2)

| Decision 2 item | (a) stdio | (b) WASM | (c) compiled-in |
|---|---|---|---|
| 1. no POSIX-only process handoff | spawn-and-wait with pipes only; the protocol uses `shutdown`, EOF and kill (TerminateProcess or a job object on Windows), never signals | in-process; n/a | n/a |
| 2. no hard-coded paths | plugin install directories must go through the platform-directories layer (a design rule, not yet built) | same | n/a |
| 4. no POSIX shell | the host executes a basename from the plugin's own install directory, never `sh -c` | n/a | n/a |
| 5. release can emit `x86_64-pc-windows-msvc` | the Rust stdio host **passes** `cargo check --target x86_64-pc-windows-msvc` | the wasmtime host's cross-check stopped at `cc-rs: failed to find tool "lib.exe"`. wasmtime needs a C toolchain at build time, and a Linux-to-MSVC cross check needs the MSVC tools. That is a build-environment limit, not evidence that wasmtime cannot target Windows, but it is unverified. | ok |
| 6. no Unix-only crates | `serde_json`, `sha2` | wasmtime pulls in 196 crates | n/a |

The Python SDK uses `sys.stdin.buffer` and `sys.stdout.buffer`, so Windows text-mode newline
translation does not touch the framing. One rule must be written down: paths cross the boundary
as UTF-8 JSON strings, so a non-UTF-8 Unix path cannot be represented and needs an escape rule.

### 9. What each option adds to bh's own build

| | (a) stdio host | (b) wasmtime host |
|---|---|---|
| Dependencies | `serde_json`, `sha2` (21 packages locked) | `wasmtime` 51 and `wasmtime-wasi` 51 (497 lines of `cargo tree`; 196 crates compiled) |
| Cold release build at `-j 4` | **16 s** | **6 min 16 s** (20 min of CPU), 1.2 GB `target/` |
| Stripped binary | **573 KB** | **22.4 MB** |

## Verdict — **GO: option (a), the out-of-process `bh-plugin/1` protocol; G7 met**

The planner's recommendation is confirmed, with one refinement. (c) is how a *ported
first-party* provider sits behind the same port, not a rival boundary. (b) is deferred, and only
for pure-compute plugins.

| Criterion | (a) out-of-process protocol | (b) WASM components | (c) compiled-in Rust |
|---|---|---|---|
| Per-call latency (measured) | **good**: 0.04–0.06 ms per call; +1.0 to +2.5 ms on a real 35 ms port call; start 2 ms (Rust plugin) or 150–300 ms (Python plugin) | **good per call** (0.026 ms), start 1.6 ms, but a 1.56 s first compile and 40 ms cached load per component | **best** (ns) |
| Capability-binding parity | **full**: real discovery, real `bind_application_port`, errors by kind, lifecycle delivery, byte-equal reader output | **poor**: same contract shape, but neither real port could run (no processes) | full for first-party code; none for third parties |
| Sandboxing | **partial**: process isolation plus host-controlled config and credentials; OS sandboxes as optional adapters | **strong by default**, but our plugins need it punched open for every effect | none |
| Versioning against the wire catalog | **good**: JSON Schema artifacts in the wire release, existing compatibility tooling, handshake checks the wire release and manifest digest | **weak**: WIT is a second IDL outside the catalog | n/a for third parties |
| Third-party authoring, still writable in Python | **good**: any language; Python with a 207-line stdlib SDK; existing classes served unchanged | **poor**: 24 MB components, no native wheels, no subprocess, about 3× slower CPython | **none** (contradicts Decision 8) |
| Lifecycle and crash isolation | **good**: crash means EOF and a typed failure; kill on timeout | partial: trap isolation, shared process | none |
| Windows-openness (G6) | **good**: pipes and spawn-and-wait only; the host cross-checks for MSVC | likely, unverified (C toolchain needed) | good |
| Cost to bh's build | 16 s, 573 KB | 6 min 16 s, 22.4 MB | none |

**Why (a).** The slots we have are effect-bound: their calls take milliseconds to seconds of
git, Pants, socket or network work, so the protocol's microseconds do not register. The one cost
that does register is Python start-up, and it is bounded, lazy and already paid today on every
`bh` start.

(a) is the only option that keeps today's providers running unchanged, which the migration needs.
It is the only one whose contract fits the wire catalog with no new IDL. It is the only one that
keeps third-party Python plugins possible after M5. Two shipped envelopes (`bh-judge/1`,
`jevwrap/select/1`) and MCP's stdio transport are already precedents for it in this tree.

(b)'s sandbox is real but denies what our plugins do. Its Python story is heavy and lossy. (c)
alone forecloses third parties.

**G7, met.** A language-neutral boundary exists, in prototype form. Today's plugin kernel moves to
it without changing its contracts: discovery takes a new `ManifestSource` and binding takes a
proxy `ProviderBinding`. The beadlog entry points move to it with their records unchanged. Per-call
cost is measured (section 3), and the migration path is below. What G7 does *not* yet have is
listed under open questions; none of it blocks the decision.

## Recommendation

### The boundary to build

1. **`bh-plugin/1`**: JSON-RPC 2.0, NDJSON on stdio. Methods: `initialize`, `shutdown`, `ping`,
   `capability/call`, `reader/read` with `reader/items` batches, `reader/header-options` and
   `lifecycle/deliver`, plus plugin-to-host requests for reverse ports (`host/judge` for the
   strategies' `JudgmentPort`). Errors carry `data.kind` as the error identity. Publish it as a
   wire artifact (`plugin-protocol:1`), with one payload artifact per port major and conformance
   fixtures recorded from the Python providers.
2. **Discovery never starts a plugin.** Manifests stay files. A **compatible addition to
   `plugin-manifest-v1`** (a new wire release) adds an optional `runtime` member,
   `{"protocol": "bh-plugin/1", "executable": "<basename>"}`. The basename is resolved inside
   the plugin's install directory, which keeps the schema's "never an argv" rule. Many-provider
   registries (readers, strategies) use keyed capability ids such as `beadlog.reader.docs@1`,
   which the prototype used and which fit today's one-owner-per-capability rule.
3. **The host keeps policy.** Selection, `capability_owners`, conflicts, `DeliveryPolicy`,
   credential grants and config scoping all stay where they are. A plugin is a provider, never a
   registry.
4. **Spawn lazily.** Start a plugin only when one of its selected capabilities is called. Fan out
   readiness probes in parallel. Long-lived plugin processes under `bh-host-daemon` for hot loops
   (the Gas City `observe` tick) are a later, opt-in addition.
5. **`bh plugin <id> …` CLI projections become exec passthrough** to the plugin's own executable,
   the same recognise-or-delegate rule as Decision 4. That removes plugin imports from bh start-up
   (1d).

### Migration path

**M1–M3: nothing moves by default.** The shim delegates every plugin-hosting operation, because
none of them is native-owned and many are mutations or privileged. Plugins stay in process in the
Python payload. Two Python-only, behaviour-neutral steps can land in parallel with M2 and M3:

- **P1: publish the contract.** The protocol schema, the per-port payload schemas generated from
  the frozen dataclasses, the manifest `runtime` addition and conformance fixtures, in a wire
  release.
- **P2: the Python host side.** Grow the prototype's `ProcessManifestSource` and proxy providers
  into each composition root (`bootstrap/impact.py`, `bootstrap/tracker.py`,
  `bootstrap/beadlog_store.py`, `worktree.py`, `integrations/herdr/cli.py`, and the lifecycle
  facade). Ship `bhplugin_sdk.py` as a stdlib-only `beadhive-plugin-sdk` package. Gate it behind
  the existing `plugin_kernel.allow_external_entry_points` (default off) plus a per-plugin opt-in,
  in line with the configurable, off-by-default rule. From here a third party can write an
  out-of-process plugin against the Python payload.

**M4 tier 2, "the plugin boundary before plugin-hosting subsystems", concretely:**

1. **Repackage every first-party Python plugin as an out-of-process plugin** served by the SDK,
   and have the *Python* payload bind them through the proxies. The provider code does not change;
   only the loading does. Each switch is done when the Python payload's recorded corpus for that
   plugin's operations replays at 100 % against in-process loading (Decision 9 rule 1), and each
   is logged as a switch (rule 8). Order by risk:
   - `pants` (one call per gate);
   - beadlog readers and strategies, including the reverse judge port;
   - `tracker-github` and `beadlog-xtdb`;
   - the event-only plugins `repowise`, `orca`, `observaloop` and `hitch`;
   - `herdr` (`agent.session`, interactive);
   - last, the Gas City runtime, the dispatch-loop hot path, with a session-long process.
2. **Build the Rust `bh-plugin-host` crate.** It ports `discover_plugins` with byte-identical
   diagnostics, `bind`, spawn, handshake, timeout and kill, and the `LifecycleDispatcher`
   semantics, with proxies generated from the port schemas. It is done when it drives the *same
   plugin processes* the Python payload drives and the corpus replays at 100 %.
3. **Only then** port a subsystem that hosts plugins: worktree lifecycle, onboard, retire and
   readiness, backfill, intake sync, gate impact, the dispatch runtime. By then each subsystem's
   plugins are reachable across the boundary from Rust, so porting it never requires porting its
   plugins first.

**M4 tier 3: first-party plugins themselves.** Port them to Rust one at a time, as compiled-in
providers of the same port (option (c) in its proper place). Keep the out-of-process Python
version selectable until the port replays at 100 % and 0 % fallback. The native `worktree.manager`
and the core beadlog readers are natural first candidates, since they are pure git and file work.

**M5:** the Python payload goes. The protocol, the SDK and any first-party plugins not yet ported
stay as ordinary out-of-process plugins with their own interpreters; bh never imports Python.

**Third-party plugins.**

- Today none can be loaded through the kernel: `beadhive.plugins.v1` is reserved and has no live
  source. Third-party code reaches bh only through the ungated in-process groups `beadlog.readers`,
  `beadlog.sources`, `beadhive.runtimes` and `beadhive.plugin_settings`.
- From P2, they can ship a manifest plus an executable.
- Legacy entry points keep loading in process in the Python payload for as long as the subsystem
  that uses them is still Python, with a deprecation diagnostic once the protocol is published.
- When that subsystem ports, a first-party **entry-point bridge** keeps unmodified entry-point
  plugins working, even after M5. The bridge is a generic SDK plugin that discovers the legacy
  groups in its own uv-managed environment and serves them; `plugin_beadlog_readers.py` is exactly
  that bridge for `beadlog.readers`, in 44 lines.
- `beadhive.plugin_settings`, which is a schema, becomes manifest data
  (`configuration.schema_artifact`).

**Option (b) later, only if a pure-compute plugin kind needs it** (judges, selectors, formatters,
for example). Add it as a second guest kind that speaks the *same* messages through the
prototype's `call(string) -> string` world. That adds a runtime, not a second contract.

### Open questions, none blocking G7

1. **Reverse calls** (the strategies' `JudgmentPort`) need a host that serves plugin requests
   while it waits on its own. The schema reserves `host/judge`; the prototype host is
   single-request.
2. **Backpressure for large streams.** `reader/items` batches have no flow control. Decide between
   pull paging and a credit window before the `git` reader or `beadlog.store` exports move.
3. **The Python-to-Python codec tax during M1–M4** (+2.2 s per 4.8 MB) argues for moving
   bulk-stream plugins *after* the Rust host lands, or for letting the host write received records
   verbatim to evidence.
4. **OS sandbox adapters** (which ones, opt-in per plugin) and turning the manifest's
   `permissions` from advisory into enforced: a separate design bead.
5. **Plugin installation and environments** (`bh plugin install`, a uv-managed environment per
   Python plugin, placed through the platform-directories layer) are unspecified.
6. **Non-UTF-8 paths** need an escape rule in the protocol.
7. **Re-measure on the quiet-host perf suite** (G1 policy). The decision rests on two-orders-of-magnitude
   gaps, so a loaded host does not change it, but the published numbers should come from there.
