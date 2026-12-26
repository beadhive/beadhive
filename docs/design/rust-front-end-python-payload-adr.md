# Rust front end ADR — a native `bh` over an exact-version Python payload, the catalog as the contract

**Pants retired.** References below to Pants, `beadhive-pants` or the Pants profile describe
the state when this was written. Pants was removed (see the
[Retire Pants ADR](retire-pants-adr.md)); native validation is the only
supported path. The
text is otherwise unchanged.

**Status:** **ACCEPTED, with amendments A1–A14 and A16** (verdict: GO with conditions). The acceptance
is the operator's approval of the review gate of decision bead `bh-4ac0he`. **Approving that gate
is the acceptance**; there is no separate sign-off, and this record takes effect on the date the
gate is approved, as recorded on the bead. Until then this text is the recommendation, and if
the operator rejects or changes the verdict, the amendments are revised before the gate is
approved ·
**Date:** drafted 2026-12-01 (`bh-x5deiz`); amended 2026-12-01 (`bh-4ac0he`); accepted on the
date `bh-4ac0he`'s review gate is approved ·
**Draft bead:** `bh-x5deiz` · **Decision bead:** `bh-4ac0he`, whose verdict memo is
[`docs/spikes/bh-4ac0he-verdict.md`](../spikes/bh-4ac0he-verdict.md) ·
**Parent:** `bh-axeruy` (M0 spike molecule) under the container-less umbrella `bh-2y1exo` ·
**Supersedes:** nothing; the first M0 filing, `bh-rthnl3`, closed without an ADR ·
**Related:** [canonical-operation-catalog-adr.md](canonical-operation-catalog-adr.md),
[cli-mcp-naming-conventions-adr.md](cli-mcp-naming-conventions-adr.md),
[plugin-kernel-v1-adr.md](plugin-kernel-v1-adr.md),
[wire schema releases](../schemas/wire/README.md),
[TEST_PROCESS_POLICY.md](../TEST_PROCESS_POLICY.md) (the perf marker)

This record writes down the contract the M0 spikes measured against. It records the operator's
decisions as settled and turns them into rules a shim, a port and a gate can be checked against.
As drafted it picked no tools. The [amendments](#amendments) record the tools the M0 spikes
chose and the corrections their evidence forced, each with its date and source, and the
decisions they change carry an "amended, A*n*" note in place. The
[tooling provenance](#tooling-provenance) table says, for every third-party tool named here,
whether it is verified and by which spike.

## Contents

- [Context](#context)
- [Decision summary](#decision-summary)
- [Decision 1 — Rust, not Go](#decision-1--rust-not-go)
- [Decision 2 — Windows is deferred but intentional](#decision-2--windows-is-deferred-but-intentional)
- [Decision 3 — the process boundary first; the catalog is the contract](#decision-3--the-process-boundary-first-the-catalog-is-the-contract)
- [Decision 4 — recognise or delegate; `BH_NATIVE=0`](#decision-4--recognise-or-delegate-bh_native0)
- [Decision 5 — delegation eligibility comes from the catalog](#decision-5--delegation-eligibility-comes-from-the-catalog)
- [Decision 6 — lockstep versions: package and wire](#decision-6--lockstep-versions-package-and-wire)
- [Decision 7 — the PyPI name stays the Python payload](#decision-7--the-pypi-name-stays-the-python-payload)
- [Decision 8 — the end state is all-Rust; what stays Python until then](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then)
- [Decision 9 — migration rules adopted from rust-anything](#decision-9--migration-rules-adopted-from-rust-anything)
- [Decision 10 — a Cargo workspace in this repo, configured like our Rust repos](#decision-10--a-cargo-workspace-in-this-repo-configured-like-our-rust-repos)
- [GO criteria G1–G9](#go-criteria-g1g9)
- [Tooling provenance](#tooling-provenance)
- [Consequences](#consequences)
- [Open questions for the operator](#open-questions-for-the-operator)
- [Amendments](#amendments)

## Context

### The measured baseline

The numbers are the umbrella's (`bh-2y1exo`), measured on the factory host. The 2026-12-01
re-measure ran on installed bh 0.42.5. 0.42.1–0.42.5 were HQ and host fixes only, with no
startup, packaging, hook or release changes.

| Invocation | 2026-11-29 (bh 0.42.0) | 2026-12-01 (bh 0.42.5) | Who pays it |
|---|---|---|---|
| `bh --version` | 0.11 s | 0.11 s | `bh-preflight.sh`; anything probing the install |
| `bh work --help` | 4.1 s | 3.9 s | agents discovering verbs |
| `bh bd --help` | 4.7 s | 4.2 s | agents discovering bd verbs |
| `bh config get integrations.bv.enabled` | 4.0 s | 4.3 s | the plugin's PreToolUse hook (`scripts/bd-steer.sh`) on matching Bash calls |
| `bh hive context --hook-json` | 4.4 s | 4.3 s | every SessionStart (`hive-context.sh`) |
| uv tool env size | 186 MB | 129 MB | every install (the 186 MB figure most likely held stale files) |

Two facts follow. Interpreter start is cheap (`bh --version` short-circuits before the command
tree is imported, in [`cli_entrypoint.py`](../../src/beadhive/cli_entrypoint.py)); **importing
the command tree is the cost**, so hook-path latency is paid in imports, not in work. And the
code base is too big for a rewrite in one go: about 271k lines of Python in `src/` plus 17
`packages/`. The Homebrew formula builds from source with rust, openssl@3 and python@3.13 as
build dependencies and has drifted to 0.8.3.

### What already exists and this record builds on

- **The operation catalog is published.** Every wire release since 1.2.0 carries
  `docs/schemas/wire/v<ver>/operation-catalog-v1.json`, with its JSON Schema
  (`operation-catalog-v1.schema.json`) and shared decoder fixtures (`conformance.json`). The
  releases are indexed, with deprecations, in [`docs/schemas/wire/index.json`](../schemas/wire/index.json).
  At bh 0.42.5 the latest release is
  [2.38.0](../schemas/wire/v2.38.0/operation-catalog-v1.json): 296 operations, each with a
  `kind`, a `privilege`, `constraints` (`hq_write`, `interactive`, `secret_material`,
  `override_parameters`), a CLI path, typed parameters and a `result_schema`. The catalog policy
  and its compatibility rules are already decided in
  [canonical-operation-catalog-adr.md](canonical-operation-catalog-adr.md) (`bh-j4gbx`, closed).
- **The `--json` envelope is fixed.** [`jsonout.py`](../../src/beadhive/jsonout.py) defines a
  flat, per-command `schema_version` + `command` envelope merged in front of the payload, with
  `indent=2` output and nothing else on stdout in `--json` mode.
- **Recognise-or-delegate already runs in Python.**
  [`cli_fastpath.py`](../../src/beadhive/cli_fastpath.py) mounts a small tree only when raw argv
  is positively recognised (`selects()`, `selects_bd()`), and sends everything else — a root
  option, help, `--`, a flag bd does not declare globally, an unknown verb, shell completion — to
  the full tree. The shim generalises the same rule across a process boundary.
- **The process entry points** are declared in `pyproject.toml` `[project.scripts]`: `bh`,
  `bh-mcp`, `bh-host-daemon`, `beadlog`, `beadhive-frame-bridge`.

## Decision summary

| # | Question | Decision |
|---|---|---|
| 1 | Language | **Rust** (operator, 2026-11-29), for crate sharing with beadhive-app and cactus-needle-shim. |
| 2 | Windows | **Deferred but intentional** (operator, 2026-11-29). Choices that would foreclose it are refused in review; the constraints are listed below. Supported targets until then: linux x86_64, linux aarch64, macOS arm64; **Intel macOS dropped** (A2). |
| 3 | Contract | **Process boundary first.** The published operation catalog plus the wire schemas plus the `jsonout.py` envelope are the contract. PyO3 in-process only later, only where it pays. Plugins cross a second process boundary, `bh-plugin/1` (A7). |
| 4 | Routing | Rust runs only what it **positively recognises**; everything else is delegated to Python unchanged. `BH_NATIVE=0` always forces the Python path. Help and completion may be served natively once they are checked against the catalog (A8). |
| 5 | Eligibility | Decided **per operation from the catalog**. At first every operation marked `hq_write`, `interactive` or `secret_material`, and every `privileged` operation, always delegates. Relaxing that for one operation is an operator-approved amendment. |
| 6 | Versions | **Lockstep.** The shim checks the payload's package version **and** wire release version and refuses any mismatch or a deprecated wire release. Enforced by a **custom uv bootstrapper** inside the shim; PyApp rejected (A5). |
| 7 | PyPI and crates.io | The PyPI `beadhive` name **stays the Python payload** until a later decision (M3); binary-only at M5. The crates.io crate is **`beadhive` only** (A3). Released with cargo-dist's `dist build` in our own workflow, for three targets (A2, A6). |
| 8 | End state | **All of bh in Rust** (operator, 2026-12-01). Hot/simple first, with `config set`/`unset` moved early; the `bh-plugin/1` boundary before any plugin-hosting subsystem; ecosystem-heavy last; M5 retires Python (A7, A8). The port unit is an existing Python module, modularized first if it is still flat, and every module is tracked with its interface in one inventory (A14). |
| 9 | Migration rules | Adopted from **rust-anything's method** (operator-introduced, 2026-12-01). The oracle is **our own**, borrowing rust-anything's formats and gate checks; the tool is an optional cross-check only (A9). |
| 10 | Workspace | A **Cargo workspace in this repo** (`crates/`, operator, 2026-11-29) with beadhive-app's toolchain pin, formatting, lints and cargo-deny, and **lazy** sccache wiring, applied in M1. `SCCACHE_BASEDIRS` showed no measurable effect (A4). The workspace grows to one crate per ported module, in the layering of the modular-dependency ADR (A14). |

### The operator's decisions, and where each is recorded

The umbrella `bh-2y1exo` lists these as settled; the sub-epics do not reopen them. Where the
operator gave no reason beyond the decision itself, the table says so and the drafter's reading is
marked as such.

| # | Decision | Reason | Recorded in |
|---|---|---|---|
| 2026-11-29 · 1 | Rust, not Go | Crate sharing with beadhive-app (Tauri) and cactus-needle-shim | [Decision 1](#decision-1--rust-not-go) |
| 2026-11-29 · 2 | Windows deferred but intentional | Out of scope for M1–M3, but an intended target, so the design must not foreclose it | [Decision 2](#decision-2--windows-is-deferred-but-intentional), `bh-0mq18t` |
| 2026-11-29 · 3 | A Cargo workspace in this repo, configured like our Rust repos, with shared sccache | Same style and test enforcement as our other Rust code; shared build cache across worktrees | [Decision 10](#decision-10--a-cargo-workspace-in-this-repo-configured-like-our-rust-repos) |
| 2026-11-29 · 4 | File the umbrella and the M0 spike molecule now; replan M1–M3 only after the verdict | None stated. Drafter's reading: M1–M3 scope depends on what the spikes measure (for example the command profile sets M3), so filing them first would plan against guesses | This record's status; `bh-4ac0he` |
| 2026-11-29 · 5 | The M0 decision bead recommends GO/NO-GO; on NO-GO it drafts a gap-closing proposal; the operator approves the ADR and the verdict | Approval is not delegated | Header, [GO criteria](#go-criteria-g1g9), [Amendments](#amendments) |
| 2026-12-01 · 6 | The end state is all-Rust; plugins cross a language-neutral boundary; Python is retired at the end | Python is transitional scaffolding, not a permanent tier | [Decision 8](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then) |
| 2026-12-01 · 7 | Evaluate rust-anything in M0 and adopt its methods as plan rules whatever the verdict | None stated beyond the decision: the methods become plan rules regardless of the tool verdict | [Decision 9](#decision-9--migration-rules-adopted-from-rust-anything), `bh-y2pzwq` |
| 2026-12-01 · 8 | The crates.io crate is named `beadhive`, and only `beadhive`; no other name is published or reserved | `bh` is taken; one name (comment on `bh-4ac0he`) | [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload), [A3](#a3--the-cratesio-crate-is-beadhive-and-only-beadhive), [A12](#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim) |
| 2026-12-01 · 9 | Intel (x86_64) macOS support is dropped; G3 is scored on three targets | `cryptography` 49 and later ship no Intel-macOS wheels, so the payload cannot install there (comment on `bh-4ac0he`; `bh-wtk4pb`) | [Decision 2](#decision-2--windows-is-deferred-but-intentional), [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload), [G3](#go-criteria-g1g9), [A2](#a2--intel-x86_64-macos-dropped), [A12](#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim) |
| 2026-12-01 · 10 | Four answers to the dependency inventory: yaml-edit pinned, with yamlpatch as the fallback; `cosign` verification; help by content, not bytes; `config set`/`unset` early, host-level only | Comment on `bh-4ac0he` | [Decision 4](#decision-4--recognise-or-delegate-bh_native0), [Decision 8](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then), [Decision 9](#decision-9--migration-rules-adopted-from-rust-anything), [A8](#a8--the-operators-four-dependency-answers) |
| 2026-12-01 · 11 | Keep the remote branch `spike/bh-jq2kyn-release-dry-run` until the migrations finish; delete it only in M5 or when the operator says so | It holds the dry run's workflow and files at their real paths (comment on `bh-2y1exo`) | [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload), [A10](#a10--the-release-dry-run-branch-is-kept-until-m5), [A12](#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim) |
| 2026-12-02 · 12 | The wheel is the primary binary channel (platform wheels plus a pure wheel); the shim runs the payload by module; uv is a prerequisite for the standalone archives; the G4 offline bundle is deferred out of M1 | M1 re-plan (`bh-jvgomt`): the shim downloading its own uv was too costly (`bh-7yc7wi` review) | [A12](#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim), [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload) |
| 2026-12-04 · 13 | Four local release-pointer operations (`status`, `switch`, `rollback`, `prune`) are exempt from the privileged clause and live in Rust as `bh-host-launch` subcommands; Python verbs are thin wrappers until the M2 native-ownership table | Operator request in the `bh-6qky65` replan: the launcher must run the switch logic natively anyway, and the operations touch no authority, HQ state, secrets or system units | [A13](#a13--local-release-pointer-operations-are-exempt-from-the-privileged-clause), [Decision 5](#decision-5--delegation-eligibility-comes-from-the-catalog) |
| 2026-12-05 · 14 | The existing uv packages and capability modules are the guide for the crate map: a crate ports one bounded module, flat code is modularized before it is ported, and modules and their interfaces are tracked in a checked-in inventory | The packages are already subsystems with clean interfaces; Cargo can enforce the layering the Python checker enforces today (operator planning session, 2026-12-05) | [A14](#a14--the-existing-module-boundaries-set-the-crate-map), [Decision 8](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then), [Decision 10](#decision-10--a-cargo-workspace-in-this-repo-configured-like-our-rust-repos) |

## Decision 1 — Rust, not Go

**Decision (operator, 2026-11-29; not reopened by the sub-epics).** The front end, and in time all
of bh, is written in Rust.

**Why.** Crate sharing. Our other native code is already Rust: beadhive-app (Tauri) is a Cargo
workspace whose members include `machine-surface`, `surface-cli` and `surface-mcp`, and
cactus-needle-shim is a Rust crate cut out of it. A Rust bh can share crates with both —
wire types, catalog decoding, the MCP surface — and inherits one toolchain pin, one lint policy,
one licence policy and one build cache ([Decision 10](#decision-10--a-cargo-workspace-in-this-repo-configured-like-our-rust-repos)).
A Go front end would be a third native stack with its own conventions and no shared code.

**What Go would have offered, recorded so the trade is visible.** This is the drafter's analysis,
not part of the operator's reason: `bd`, the tool bh wraps most, is Go, and Go's static
cross-compilation (Windows included) is simpler than Rust's. Neither outweighs crate sharing, and
the release spike (`bh-jq2kyn`) measures whether Rust's cross-compilation cost is real for us.

## Decision 2 — Windows is deferred but intentional

**Decision (operator, 2026-11-29).** Windows is out of scope for M1–M3 and is an intended target.
The intent is tracked by `bh-0mq18t` (deferred, P4), which moves into a sub-epic at the replan that
schedules it. Until then this section is the checklist every M0–M3 design review applies (G6).
Nothing here is built.

**Supported targets until `bh-0mq18t` is scheduled** (amended, A2): `x86_64-unknown-linux-gnu`,
`aarch64-unknown-linux-gnu` and `aarch64-apple-darwin`. **Intel (x86_64) macOS is not supported**
(operator, 2026-12-01; `bh-wtk4pb`), for the shim or the Python payload: `cryptography` 49 and
later ship no Intel-macOS wheels, so the payload cannot install there
([`bh-jq2kyn` E6](../spikes/bh-jq2kyn-release-pipeline.md#e6-the-macos-x86_64-payload-does-not-install)).
Windows stays the one deferred, intended target.

**What keeps Windows open:**

1. **No POSIX-only process handoff.** On Unix the shim may replace itself with the payload (exec),
   but it must also have a spawn-and-wait path that forwards the exit code, stdin and the console,
   and that path must be the one Windows would use. Signal forwarding is written against an
   abstraction that can map INT/TERM to console control events and a job object; nothing assumes
   `SIGTERM` reaches a child by process group.
2. **No hard-coded paths.** The payload environment, the version stamp and the audit log are
   placed through a platform-directories layer, never a hard-coded `/` or an XDG-only location.
   The [`~/.beadhive/` layout contract](beadhive-home-layout-contract.md) (`$BH_HOME`
   overridable) stays the Unix default, resolved through that layer, not concatenated.
3. **No bash-only entry.** The hook scripts (`hive-context.sh`, `bd-steer.sh`) may stay bash, but
   what they compute must also be reachable as a `bh` subcommand (it already is:
   `bh hive context --hook-json`, `bh config get`), so a non-POSIX hook wrapper can call it.
4. **No POSIX shell in the payload bootstrap.** The shim installs and starts the payload by
   calling uv (or the chosen bootstrapper) directly, never through `sh -c`.
5. **Release tooling must be able to emit `x86_64-pc-windows-msvc`.** The release spike records
   whether the chosen tool can, even though no Windows artifact ships until `bh-0mq18t`.
6. **No Unix-only crates in the shim's default dependency graph** without a recorded Windows
   alternative (for example a terminal or signal crate that only builds on Unix).

**Refused in review until `bh-0mq18t` is scheduled:** a choice that fails any item above without
an amendment to this record that says why and how Windows stays reachable.

## Decision 3 — the process boundary first; the catalog is the contract

**Decision.** The Rust front end and the Python payload talk across a **process boundary**: argv
in; exit code, stdout, stderr and any effects out. The contract they share is:

1. **The published operation catalog** of the wire release the shim was built from
   (`docs/schemas/wire/v<ver>/operation-catalog-v1.json`), validated against its schema. The shim
   knows an operation exists, what its CLI path and parameters are, and what its `kind`,
   `privilege` and `constraints` are only from there.
2. **The wire schemas** in the same release for any `--json` result a native command produces.
3. **The `jsonout.py` envelope** for every native `--json` payload: `schema_version` and `command`
   first, merged flat, `indent=2`, nothing else on stdout.

**The catalog is compiled in, not looked up.** The catalog's own policy says it is a "build-time
declaration; never a runtime dispatcher or service locator". The shim respects that. M2's
`bh-catalog` crate reads and validates the release at build time and generates the Rust CLI tree
and the native-ownership table from it. The shim never opens a catalog file at runtime to decide
what to run. The only catalog fact it uses at runtime is the version identity in
[Decision 6](#decision-6--lockstep-versions-package-and-wire).

**PyO3 in-process only later, and only where it pays.** Linking Python into the Rust process
couples their lifetimes, signals and crash behaviour and makes Windows harder. It is a later,
per-case decision with a measured gain, not an M1–M3 tool.

**Plugins cross a second process boundary** (amended, A7; [`bh-jq2d7v`](../spikes/bh-jq2d7v-plugin-boundary.md)).
The plugin boundary is `bh-plugin/1`: JSON-RPC 2.0, one JSON object per line on the plugin's
stdin and stdout. Its message shapes and per-port payloads are JSON Schema artifacts published
in the wire release (`plugin-protocol:1`, one payload artifact per port major), held to the same
`just wire-schema-compat` rules as the catalog. The handshake carries the protocol major, the
plugin-kernel version and the wire release, so the [Decision 6](#decision-6--lockstep-versions-package-and-wire)
lockstep rule applies to plugins too. WASM components (wasmtime plus WIT) are **not** the
boundary: WASI denies the process spawning and network access that every plugin we have exists
to do, and WIT would be a second interface language outside the catalog. A WASM guest kind may be
added later, only for pure-compute plugins, speaking the same messages. Compiled-in Rust is how a
*ported first-party* provider sits behind a port, not a rival boundary.

**Why process boundary first.** It is the boundary the payload already honours. The catalog, the
wire schemas and the envelope are published, compatibility-checked (`just wire-schema-compat`)
artifacts, so a native command can be held to them mechanically, and a port can be checked
against the same corpus as the Python it replaces.

## Decision 4 — recognise or delegate; `BH_NATIVE=0`

**Decision.** The shim runs a command natively **only when it positively recognises the whole
invocation**, and delegates everything else to the Python payload with argv, stdin, environment
and the terminal unchanged. This is the `cli_fastpath.selects()` / `selects_bd()` rule, carried
across the process boundary:

- An invocation is recognised only when **all** of these hold: the argv parses completely
  against the generated tree for one operation; that operation is in the native-ownership table;
  every flag present is one the native port implements; and no token sends it to the full tree
  (help, `--`, completion, a root option the port does not implement).
- Anything else delegates. That includes unknown verbs, unknown flags, a parse error, an
  operation that is not native-owned, and an operation that is not eligible
  ([Decision 5](#decision-5--delegation-eligibility-comes-from-the-catalog)). The shim does not
  print its own error for something the payload might accept; it lets Python answer.
- **`BH_NATIVE=0` always forces the Python path** for every command, native-owned or not. It is
  the operator's and the drift run's way to compare the two, and the first thing to try when a
  native command misbehaves. It does not bypass the version check
  ([Decision 6](#decision-6--lockstep-versions-package-and-wire)). Other values are reserved;
  defining one (for example a per-operation switch) is an amendment.
- After M5 there is no payload. `BH_NATIVE=0` then fails with an explicit message rather than
  being silently ignored.
- **Help and completion** (amended, A8, operator answer 3). Until M2's catalog content check
  passes, `--help`, usage and completion delegate like any other unrecognised token. From then on
  the shim may serve them from the tree generated out of the catalog's verb tree and argument and
  flag definitions. Their **content** (commands, arguments, flags) must match the catalog; their
  formatting may differ from Typer and rich. Help text is not part of the byte-exact replay
  corpus.

**Why.** A front end that guesses is a behaviour change on every guess. Recognise-or-delegate
means the worst a missing port can cost is the Python latency of today, and every fallback is
countable, which is the KPI in [Decision 9](#decision-9--migration-rules-adopted-from-rust-anything).

## Decision 5 — delegation eligibility comes from the catalog

**Decision.** Whether an operation **may** run natively is decided per operation from its catalog
entry: `kind`, `privilege` and `constraints`. Whether it **does** run natively is decided by the
native-ownership table, which lists only operations whose port is done
([Decision 9](#decision-9--migration-rules-adopted-from-rust-anything)).

**The initial rule.** Any operation with `constraints.hq_write`, `constraints.interactive` or
`constraints.secret_material` set, and any operation with `privilege: privileged`, **always
delegates**. The generated tree refuses to put it in the native-ownership table, and the build
fails if someone tries.

The privileged clause was answered by the operator on 2026-12-01. It stays in force until the
HQ authority verification port (tier 1 of the [M4 order](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then))
lands. Lifting it then is an amendment to this record, like any other relaxation below.

**Amended, A13:** four local release-pointer operations are exempt from the privileged clause; see
[A13](#a13--local-release-pointer-operations-are-exempt-from-the-privileged-clause).

At wire 2.38.0 that rule covers 21 of 296 operations:

| Rule | Operations | Examples |
|---|---|---|
| `hq_write` | 15 | `hq.publish-registration`, `hq.push`, `hq.init`, `host.emergency-admit` |
| `interactive` | 6 | `setup.guide`, `dep.install`, `escalate`, `host.provision`, `hq.init`, `hq.clone` |
| `secret_material` | 1 | `dep.auth` |
| `privileged` | 17 | every operation above except the four `ordinary-mutation` interactive ones, plus `host.release-upgrade` |

The rows overlap. 20 operations carry at least one of the three constraints. `host.release-upgrade`
is the only privileged operation that carries none of them, so the privileged clause adds exactly
that one and brings the total to 21.

The catalog's other shape facts at 2.38.0, for scale: 213 `action` and 83 `read-resource`
operations; 83 `unprivileged-read`, 196 `ordinary-mutation` and 17 `privileged`.

**How eligibility widens.** Ports start with `read-resource` / `unprivileged-read` operations,
then `ordinary-mutation`; the command profile (`bh-37jb2y`) sets the actual M3 scope. Two things
can change an operation's eligibility:

- **The catalog changes the operation's constraints.** That is a wire release and goes through
  the existing catalog review and `just wire-schema-compat`. A change that clears a constraint and
  adds the same operation to the native-ownership table **in the same change** is refused, so a
  port cannot make itself eligible.
- **The always-delegate rule is relaxed for one named operation.** Only the **operator** may do
  that, by an amendment to this record naming the operation, the constraint and the reason. A
  dispatcher, developer or reviewer may not relax it, and approving a port's review gate does not
  relax it. The relaxation is also written to the switch audit log.

## Decision 6 — lockstep versions: package and wire

**Decision.** The shim and the payload are released together with **the same version number**,
and the shim refuses to delegate to a payload that does not match it on **both** axes.

| Axis | Shim side (embedded at build) | Payload side | At bh 0.42.5 |
|---|---|---|---|
| Package version | the crate version, kept equal to `pyproject.toml` `version` | `importlib.metadata.version("beadhive")` (what `bh --version` prints today) | `0.42.5` |
| Wire release version | `latest` in `docs/schemas/wire/index.json` at build time | the wire release the payload's live catalog was published as | `2.38.0` |

**Why the wire release is checked too.** Patch releases change the catalog. bh 0.42.0 shipped wire
2.37.0, which added `host.release-check`. bh 0.42.2 shipped 2.38.0, which added
`hq.publish-registration` (`git tag --contains` on each release's `release.json`). So a package
version says which code is installed, and the wire version says which contract it implements. The
wire version here is the **release** version (2.38.0), not the catalog document's own
`catalog_version` (2.0.0) or `format_version` (1); those describe the document's shape.

**How the shim checks** (amended, A5; [`bh-1avl8r`](../spikes/bh-1avl8r-payload-bootstrapper.md)).
The shim installs and checks the payload with a **custom bootstrapper on uv**, a module inside
the shim crate, not a separate launcher. **PyApp is rejected** as the payload layer. It runs
whatever sits in its install directory with no stamp and no wire-release concept, so this
decision's refusals cannot be expressed in it (it ran a swapped 0.42.4 payload under a 0.42.5
build without complaint). It also prints its program name as `-c`, which fails G2, and its
install root cannot be placed under `$BH_HOME` without a caller-set variable (Decision 2, item 2).
Speed did not decide it: both added between +0.3 and +3.6 ms p50 to `bh --version`, and the
custom shim alone costs +1.4 ms (exec) and +2.3 ms (spawn).

The mechanism, as prototyped and exercised:

- The payload is installed with `uv venv` plus `uv pip install beadhive==<version>` into a
  **per-version directory** (`$BH_HOME/payload/<version>/`, placed through a platform-directories
  layer), so an upgrade sits beside the old version and a rollback is instant. The environment is
  built in place, because console-script shebangs hold absolute paths. An `.installing` marker
  makes an interrupted install rebuild.
- When it installs the payload, the shim writes a **version stamp** (`.bh-stamp`) into the
  environment: package version, wire release version and a content hash (sha256 of the
  dist-info `RECORD`). The warm path compares the stamp with the embedded values and does not
  start Python to do it. The first run after an install, and any run where the stamp is missing
  or unreadable, asks the payload itself and refuses on doubt.
- **The Python minor version is pinned** for the payload environment (A9: bytes differ between
  CPython 3.11 and 3.12), and is the minor version the oracle records under.
- **M1 adds**, from the spike's open questions:
  - a first-run lock, so two simultaneous first runs (a hook and a session) cannot race;
  - a recorded policy for re-checking the `RECORD` hash, which the prototype writes but never
    re-reads on the warm path;
  - how uv is acquired. The decision memo recommends a hash-pinned uv release downloaded on
    first run, with the version and per-target sha256 embedded at build, a `BH_UV` override,
    and a uv on `PATH` used only if its version matches. The optional offline bundle carries the
    same uv.

**What the shim refuses**, each with a distinct, documented exit code chosen in M1 and a message
naming both sides and the repair command:

1. A package version mismatch.
2. A wire release mismatch with matching package versions. That means a hand-edited or corrupted
   environment, or a build bug.
3. A payload whose wire release is marked `"deprecated": true` in the shim's embedded
   `index.json`. Today that is 1.0.0–1.4.0; release 1.5.0 is the supported baseline (see the
   [wire README](../schemas/wire/README.md)).
4. A missing or unreadable stamp **and** a payload that cannot report its versions. A check that
   cannot run fails ([Decision 9](#decision-9--migration-rules-adopted-from-rust-anything)).

The prototype exercised all four, as exit codes 70 to 73, each in about 3 ms. Those numbers are
placeholders: M1 fixes the final ones.

The build refuses to produce a shim from a tree whose `index.json` `latest` is deprecated, or
whose catalog fails its schema. There is no environment variable that skips the version check.
`BH_NATIVE=0` does not skip it either, because a mismatched payload is wrong for Python commands
too.

**Developer override, debug builds only** (answered by the operator on 2026-12-01). A debug
build of the shim has a documented way to point it at an editable payload checkout instead of the
environment it installs. The override changes **where** the payload is found, never **whether**
the version check runs: the checkout is held to the same package and wire release comparison,
which a checkout at the same commit as the shim passes naturally. Release builds do not have the
override at all.

**Gap M1 must close.** The installed payload does not report its wire release today. The wire
tree lives under `docs/`, outside the wheel. The wheel ships the live declaration
(`beadhive.kernel.operations`) and the contract package under `src/beadhive/schemas/contracts/`,
but no record of which `index.json` release it matches. M1 adds one, for example a field in a
machine-readable `bh --version` or a stamped file in the wheel, without slowing `bh --version`.
The bootstrapper spike confirmed why this comes first: without it the stamp's `wire` field is the
shim's own embedded value, so refusal 2 compares the stamp with itself rather than checking the
payload.

## Decision 7 — the PyPI name stays the Python payload

**Decision.** The PyPI distribution `beadhive` stays the Python payload until a later decision.
M3 decides whether the name moves to a binary wheel built with maturin `bindings = "bin"`. M5
makes it binary-only. The release dry run showed a `bindings = "bin"` wheel builds and installs
([`bh-jq2kyn` E9](../spikes/bh-jq2kyn-release-pipeline.md#e9-maturin-bindings--bin)). If the
name moves, **the payload distribution must be renamed first**, or the shim's
`uv pip install beadhive==<version>` installs the shim itself (amended, A6; amended, A12: the
shim never executes a `bh` console script, so that collision cannot occur, and the PyPI
distribution becomes the primary binary channel from the first M1 release). Until then:

- the shim is distributed as prebuilt, attested binaries (GitHub release assets, Homebrew
  bottles instead of today's from-source formula, and an installer), shipped in lockstep with the
  wheel and attested alongside it (G3);
- `uv tool install beadhive` keeps working and installs the payload only, as today;
- **the crates.io crate is named `beadhive`, and only `beadhive`** (amended, A3; operator,
  2026-12-01). No other name, `bhshim` included, is published or reserved, even though the dry
  run found it free; `bh` is taken. The binary is `bh`. Infra bead `bh-infra-pyb` is re-scoped
  at the M1 replan to that single crate.

**Release targets** (amended, A2): `x86_64-unknown-linux-gnu`, `aarch64-unknown-linux-gnu` and
`aarch64-apple-darwin`, each built on a native runner. `x86_64-apple-darwin` is excluded from the
release matrix. Windows (`x86_64-pc-windows-msvc`) is recorded, not built (Decision 2).

**Release tooling** (amended, A6; [`bh-jq2kyn`](../spikes/bh-jq2kyn-release-pipeline.md)):

- **cargo-dist is used only through `dist build`**, in jobs we write and SHA-pin inside our own
  `release.yml`. Its generated workflow is not adopted: it would overwrite `release.yml`, our
  PyPI Trusted Publisher filename, and it uses floating action tags. Its `host` job, which creates
  releases, and its publish jobs, which push to the tap, are not used either. cargo-dist itself
  is installed from its release asset with a pinned SHA-256.
- The tag publishes both artifact families or neither: `publish` needs the shim build and the
  global job, so a shim target that fails to build or attest stops the tag before the wheel
  reaches PyPI. Every artifact is attested with the same pinned `actions/attest` and keyless OIDC
  the wheel uses, and verified in the workflow.
- **Homebrew gets real bottles**, repacked from the dist archives (the flow the dry run proved
  with `poured_from_bottle: true`), replacing the from-source formula. With Intel dropped, that is
  one bottle per supported Apple Silicon macOS release plus the two Linux bottles.
- **cargo-binstall is deferred** until the first real release. The dry run resolved its metadata
  but could not fetch end to end.
- **crates.io:** `index.json` is vendored into the crate, with a check that the copy equals the
  source, because `cargo publish --dry-run` fails without it. The dry run runs on every tag, and
  the crate is published only when the operator calls for it.
- The remote branch `spike/bh-jq2kyn-release-dry-run` holds the dry run's workflow and files at
  their real paths, with green run
  [46582800275](https://github.com/beadhive/beadhive/actions/runs/46582800275). **It is kept
  until M5** and deleted only there, or when the operator says so (amended, A10; operator,
  2026-12-01).

**Why.** Moving the PyPI name before the shim has proved itself would change what
`uv tool install beadhive` does for every existing user at once. Keeping it gives a rollback
path for the whole M1–M3 period.

## Decision 8 — the end state is all-Rust; what stays Python until then

**Decision (operator, 2026-12-01).** All of bh is Rust in the end. The Python payload is
transitional scaffolding, not a permanent tier.

**What stays Python, and for how long.** Nothing stays Python permanently. Until each port is
done, the payload carries every operation not in the native-ownership table, every operation in
the always-delegate set, and the other entry points (`bh-mcp`, `bh-host-daemon`, `beadlog`,
`beadhive-frame-bridge`), which M1 turns into multicall names of the shim that still forward.
Third-party plugins may still be **written** in Python after M5, but they run out of process
across the language-neutral plugin boundary (`bh-jq2d7v`). They are never loaded into bh.

**Order of porting** (the M4 series, filed as idea beads only until M3 proves the approach;
amended, A7, A8 and A16):

1. **Hot and simple first.** M3, scoped by the command profile, covers dispatch, `--version`,
   help and completion, `bh hive context --hook-json`, the `bh bd` read verbs, the `bh work`
   lookups, `bh config get`, and then **`bh config set`, `bh config unset` and `set --hive` where
   it is host-level**. The config writes are moved here from tier 3 (operator, 2026-12-01).
   Writes that publish fleet config to HQ stay delegated under
   [Decision 5](#decision-5--delegation-eligibility-comes-from-the-catalog) (`hq_write`). The
   config editor is `yaml-edit`, pinned to an exact version and gated by the YAML round-trip
   differential (`yaml_roundtrip.py`) and the replay corpus, with `yamlpatch` as the fallback for
   block-style documents. **bh does not write its own YAML editor.** M4 tier 1 then covers
   worktrees, the host daemon and Frame Bridge, the beads client (regenerated from OpenAPI with
   progenitor), and the HQ client and authority verification. The HQ client's SQL transport waits
   for a spike that re-proves the `StrictConnection` fence with `mysql_async` against Dolt. Then
   `bh-mcp` (rmcp), once the operations behind its tools are native. The `bh work` lifecycle
   commands `assign`, `claim`, `resume` and `approve` are **not ported now** (amended,
   [A16](#a16--the-lifecycle-commands-are-not-ported-to-rust-now)).
2. **The plugin boundary before any subsystem that hosts plugins.** The boundary is
   `bh-plugin/1` ([Decision 3](#decision-3--the-process-boundary-first-the-catalog-is-the-contract),
   A7). Two Python-only, behaviour-neutral steps may land in parallel with M2 and M3:
   - **P1** publishes the contract in a wire release: the protocol schema, per-port payload
     schemas, a compatible `runtime` member in `plugin-manifest-v1`, and conformance fixtures.
   - **P2** gives the Python payload the host side: a process manifest source, proxy providers
     and a stdlib-only plugin SDK. It stays behind `plugin_kernel.allow_external_entry_points`
     (default off) plus a per-plugin opt-in.

   In M4, every first-party plugin is repackaged as an out-of-process plugin, with its provider
   code unchanged. The order is pants, the beadlog readers and strategies, tracker-github and
   beadlog-xtdb, the event-only plugins, herdr, and last the Gas City runtime. Each switch is
   done at 100% replay. Then the Rust `bh-plugin-host` crate drives the same plugin processes.
   Only after that is the plugin host or any subsystem that loads plugins ported. Legacy entry
   points keep working through a first-party entry-point bridge plugin.
3. **Ecosystem-heavy subsystems last**, in rising order of dependency risk from the dependency
   inventory
   ([`bh-n0tooh`](../spikes/bh-n0tooh-dependency-inventory.md#recommendation)):
   1. backfill, including its LLM-judge parts (a prototype port of the judge matched 15 of 15
      scenarios);
   2. the validation broker;
   3. beadlog/XTDB and the beadlog sources and readers;
   4. Gas City;
   5. tracker integrations (GitHub);
   6. the plugin host's first-party plugins (herdr, orca, observaloop, repowise, hitch);
   7. OTel export, behind a cargo feature;
   8. **release-catalog verification, last.** Until sigstore-rs is stable it verifies the
      catalog through an external `cosign verify-blob --bundle` call: opt-in and HQ-only, as
      today (operator, 2026-12-01).

**A future config-format option, not an M1–M3 commitment** (operator, 2026-12-01): after the
port, bh may support other config serialisation formats that Rust edits well, in particular TOML
through `toml_edit`, the mature comment-preserving editor Cargo itself uses.

Each subsystem is driven to 100% replay and 0% fallback for its operations before the next one
in its tier is called done.

**M5 — Python retirement ("lift").** M5 starts only when the fallback share is 0 across the
catalog. It then:

- stops the shim installing uv or a payload;
- makes PyPI `beadhive` ship only the binary wheel;
- removes the Python gate: Pants, `uv.lock`, pytest and the Python impact keys leave the gate;
- keeps the recorded corpus as the Rust suite's regression oracle; it is not deleted with the
  Python it was recorded from;
- keeps third-party plugins working through the language-neutral boundary;
- deletes the reference branch `spike/bh-jq2kyn-release-dry-run`, if the operator has not had it
  deleted earlier (A10).

## Decision 9 — migration rules adopted from rust-anything

**Provenance.** `erkamyaman/rust-anything` was **introduced by the operator** on 2026-12-01
(MIT/Apache; created 2026-11-16; v5.1.0 at filing; one maintainer). Its method migrates a program
to Rust piece by piece and checks each step against recorded behaviour. The spike `bh-y2pzwq`
evaluates the **tool** on bh and returns one of three verdicts: adopt it, borrow its formats and
gate checks into our own oracle, or ideas only. The **rules** below are adopted now, by the
operator's decision, whatever that verdict is. How each is enforced is M2/M3 design; the
mechanisms named here are proposals.

**The oracle** (amended, A9; [`bh-y2pzwq`](../spikes/bh-y2pzwq-rust-anything-evaluation.md)).
The verdict is **borrow**. The oracle is **our own**, in this repository: a Python harness over
`tests/harness`, run inside `scripts/hermetic.sh`. It records the corpus from the Python payload
and replays it against `BH_NATIVE=0` and the native shim alike. rust-anything 5.1.0 did record
and replay ten catalog commands at 100% inside the fence, two of them mutating a fixture hive,
which is how G9 was met. We do not adopt it, because:

- every bh effect was observed through fixture hooks we wrote;
- at the whole-app level it breaks rules 2, 3, 4 and 7 below;
- its front door is built from recordings rather than the catalog;
- it is a fast-moving dependency with a single maintainer.

What we borrow:

- the trycmd-compatible case format, with `.effects` files and per-case digests;
- the two-runs rule and named normalizers;
- drift reports;
- the unit gate's literal, test-count, shrink and spawn checks, re-aimed at native-command
  sources.

Each case also records the catalog operation, the wire release, the payload version and the
**Python minor version**, which the recording is pinned to. CPython 3.12 and later sum floats
differently from 3.11, so bytes differ across minors
([`bh-n0tooh` E4](../spikes/bh-n0tooh-dependency-inventory.md#e4-the-backfill-llm-judge)).
rust-anything may be kept, pinned, as an **optional cross-check** that replays our files. It is
never a gate dependency, its `setup` command is never run, and it never harvests examples from
docs.

1. **Done means recorded behaviour matches.** A port is done when its operation's recorded cases
   replay at **100%**: exit code, stdout, stderr, the `--json` payload, and effects (files, bead
   and HQ state) in a fixture hive inside the hermetic fence `bh:reproduce` uses. Nothing is
   recorded against a live hive, HQ or the network. **`--help` and usage text are not in the
   byte-exact corpus** (amended, A8, operator answer 3): a check compares their commands,
   arguments and flags with the catalog instead
   ([Decision 4](#decision-4--recognise-or-delegate-bh_native0)).
2. **Errors match by type, not message.** The recorded error identity is the exit code plus the
   error's kind. For an unhandled error today that kind is the exception class Python prints in
   `✗ <Type>: <message>` (`cli_root.py`), so ports emit the same kind token. Message text may
   differ. Where an operation has no stable error kind, M2 defines one before the port starts.
   `bh work issue` on a missing id is the first known case: it reports bd's JSON error envelope
   and prose, not a bh exception class
   ([`bh-y2pzwq` §5](../spikes/bh-y2pzwq-rust-anything-evaluation.md#5-gate-checks-against-decision-9)).
3. **Anything that loosens a verdict needs an explicit flag, printed on the verdict's first
   line.** Tolerances, known differences and dropped cases are allowed only by a named flag. The
   verdict's first line lists every such flag in force, so a loosened green never reads as a
   plain green.
4. **A check that cannot run fails.** A missing recording, an unreadable fixture, a sandbox that
   would not start or an empty case set is a failure, never "nothing to check".
5. **The fallback share is the progress KPI.** The headline number of the migration is the share
   that falls back to Python, per operation and overall, and it trends to 0. The static share
   (operations not native-owned over all operations) is computed at build time from the
   ownership table and exists from M1. The invocation share is counted locally per invocation.
   In line with our opt-in defaults that counter is configurable. The factory turns it on **from
   M3** (answered by the operator on 2026-12-01): in M1 nothing is native, so it would always read
   100%.
6. **Drift is checked every release.** Every release, patch releases included, re-runs the
   recorded corpus against that release's Python implementation. If a Python change has not been
   followed by its Rust port, the release refuses until the port follows or the operation goes
   back to Python with an audit entry. We ship patches every few days, so this is not optional.
7. **Anti-cheat for agent-written ports.** The gate fails a port that:
   - hard-codes recorded answers (for example recorded stdout literals in crate sources);
   - deletes or weakens tests (fewer cases, fewer assertions, a widened tolerance without the
     rule-3 flag);
   - edits the recording outside the record command;
   - shells out to the Python implementation to produce its answers. Only the shim's delegation
     module may start the payload. This is enforced as a spawn **allow-list**, not a spawn ban:
     ports must spawn `bd` and `git` (A9).
8. **Every switch is audited.** Every move of an operation between Python and Rust, either way,
   appends to a **checked-in, append-only file beside the native-ownership table**, reviewed in
   the same commit as the switch (answered by the operator on 2026-12-01). Each entry records the
   operation, the direction, the release, the bead, the corpus verdict and who approved it. The
   gate refuses an ownership-table change without its entry. Operator relaxations under
   [Decision 5](#decision-5--delegation-eligibility-comes-from-the-catalog) are logged the same
   way. An HQ mirror may come later if fleet visibility is needed; the checked-in file stays the
   record.

## Decision 10 — a Cargo workspace in this repo, configured like our Rust repos

**Decision (operator, 2026-11-29).** The Rust code lives in **this repository**, in a Cargo
workspace under `crates/`. It is configured like our other Rust repos for style and test
enforcement and uses the shared sccache build cache. M1 applies the conventions; M0's workspace
spike (`bh-k0z8wb`) measures what they cost the gate (G5). The sources, as checked out for this
draft, are beadhive-app at `fdd8c07` and cactus-needle-shim at `b38ce74`.

| Convention | What we apply | Source |
|---|---|---|
| Toolchain pin | `rust-toolchain.toml`, channel kept in step with beadhive-app (**1.97.1** today), components `rustfmt`, `clippy`, profile `minimal`. One file, read by rustup on every cargo call. | beadhive-app `rust-toolchain.toml`; cactus-needle-shim `rust-toolchain.toml` (same pin, "kept in step") |
| Formatting | `rustfmt.toml` with `unstable_features = true`, `max_width = 100`, `group_imports = "StdExternalCrate"`, `imports_granularity = "Module"`, `wrap_comments = true`. These are nightly-only and a stable rustfmt **silently ignores** them, so formatting runs under a **date-pinned nightly used only for formatting** (`rustfmt-nightly.toml`, `date = "2026-08-01"` today), driven by `just fmt` / `just fmt-check`, never a bare `cargo fmt`. | beadhive-app `rustfmt.toml`, `rustfmt-nightly.toml`, Justfile `fmt` / `fmt-check` / `_rustfmt-date` (lines 151–172) |
| Lints | `[workspace.lints]` inherited by every member with `[lints] workspace = true`. Rust: `unsafe_code = "forbid"`, `missing_debug_implementations`, `rust_2018_idioms`, `unreachable_pub` at warn. Clippy: `pedantic` at warn, plus the curated deny set `unwrap_used`, `expect_used`, `panic`, `indexing_slicing`, `todo`, `unimplemented`; `missing_errors_doc` and `missing_panics_doc` at warn. | beadhive-app `Cargo.toml` lines 53–85 |
| Test relaxation | The deny set is relaxed **only in tests**: an inner `#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]` in a `#[cfg(test)]` module, never in non-test code. | beadhive-app `crates/machine-surface`, `crates/surface-mcp` test modules |
| `unsafe` exception | `unsafe_code = "deny"` instead of `"forbid"` **only in a crate whose purpose needs it**, with one audited `#[allow(unsafe_code)]` module. `forbid` cannot be relaxed by an inner allow. | cactus-needle-shim `Cargo.toml` (the FFI crate), `src/engine/ffi.rs` |
| Supply chain | `cargo-deny` with `deny.toml`: advisories (yanked deny), licences (an allow-list of permissive licences, MPL-2.0 file-level copyleft allowed, private crates ignored), bans (wildcards deny, duplicate versions warn) and sources (unknown registries and git deny, crates.io only). Our licence gate covers Rust next to the Python one. | beadhive-app `deny.toml` |
| Compiler cache (**amended, A4**) | sccache, wired **lazily**: the logic lives in one helper, `scripts/rust-env.sh`, that only the `rust-*` recipes source. It is not in root justfile assignments or `.cargo/config.toml`, because `just` evaluates every top-level assignment on every call, and that costs about 34 ms on Python-only work. `RUSTC_WRAPPER` is resolved from `PATH` or `mise which sccache` and left empty when absent (a true no-op). `CARGO_INCREMENTAL=0` is set **only when a wrapper resolved**, and is otherwise left **unset**: an empty value is not unset, and disables incremental builds (beadhive-app has this bug, `bh-app-6h0e`). `SCCACHE_CACHE_SIZE` is bounded, `CARGO_BUILD_JOBS` is pinned to the key's reservation, and a `rust-cache-stats` recipe reports the hit rate. `SCCACHE_BASEDIRS` may be set, but **it showed no measurable effect**: unset, the symlinked path and the resolved path gave identical hit counts. Cross-worktree sharing is 78–91.5% (26–62% of wall time), bounded by `OUT_DIR` and uncacheable crate types. So acceptance checks a measured hit rate, not that the variable is set. sccache 0.17.0 and cargo-deny 0.22.2 are pinned in `.mise.toml`. | beadhive-app Justfile lines 16–100 and `.mise.toml`, corrected by [`bh-k0z8wb`](../spikes/bh-k0z8wb-workspace-gate-cost.md#cross-worktree-sharing-what-sccache-does-and-does-not-share) E2 and E4–E8 |
| Gate placement (**amended, A4**) | cargo runs inside the existing validation-slot flock, and slot counts are never raised. One impact key, **`rust`** (`just attest-rust`: fmt-check, lint, test, deny), owns `crates/*`, `Cargo.toml`, `Cargo.lock`, `rust-toolchain.toml`, `rustfmt*.toml`, `deny.toml`, `.cargo/*`, `.mise.toml`, `scripts/rust-*` and `docs/schemas/wire/*`. It has its own reservation (about 2–4 CPUs, 2 GiB) and is in the `fast` and `inner` subsets. A Python-only change then pays 0 s of Rust; a Rust change pays 9–18 s on a warm-cache verify checkout. The key is HQ config, so the operator publishes it **in the same step as the first `crates/` commit**, or every Rust path is unowned and fails closed to the full gate. Pants owns the Rust files only as one inert `files` target with no dependency edges. | [`bh-k0z8wb`](../spikes/bh-k0z8wb-workspace-gate-cost.md#1-the-impact-key) recommendations 1–4; umbrella INVARIANTS (`bh-2y1exo`) |
| Disk (**amended, A4**) | `[profile.dev] debug = "line-tables-only"`. Per-worktree `target/` is kept on disk, never on a memory-backed root (`CARGO_TARGET_DIR` moves off it when `is_memory_backed(root)`). A fixed shared gate target dir is left to `bh-c5b0t`. | [`bh-k0z8wb`](../spikes/bh-k0z8wb-workspace-gate-cost.md#6-disk-and-memory-policy) recommendation 6 |

**G5's four conditions** (amended, A4), each measured by `bh-k0z8wb` and binding on M1:

1. the `rust` key owns `crates/**` before the first Rust file lands, with its HQ config publish;
2. the sccache wiring is lazy;
3. no cross-worktree gain is promised from `SCCACHE_BASEDIRS`;
4. the key has its own validation reservation, because the broker's fallback over-grants CPUs
   and under-grants memory for cargo.

**First-party sccache.** The justfile wiring is the M1 stopgap. The first-party capability is
tracked by `bh-c5b0t` (worktrees leak build dirs and share no compilation; compiler caching as a
bh plugin) and `bh-n9gkm.7` (sccache setup capability in a first-party plugin package), with
`bh-ftstx` related. When they land, the workspace moves to them. Because of A4, `bh-n9gkm.7`'s
acceptance should check a measured hit rate rather than that `SCCACHE_BASEDIRS` is set, and
whatever lands under `bh-ftstx` is checked against `bh-k0z8wb`'s evidence before the workspace
copies it.

**What we do not copy.** beadhive-app's Nix path (`flake.nix`, `RUSTFMT_NIGHTLY`) is its own
host setup. Our fleet provisions tools with mise. The pinned-nightly rule carries over; the Nix
mechanics do not, unless the workspace spike finds a host that needs them. cactus-needle-shim is
a single crate with stable `cargo fmt` and no sccache. It is the source only for the toolchain
pin's "kept in step" rule and the `unsafe_code = "deny"` exception.

## GO criteria G1–G9

The decision bead (`bh-4ac0he`) scored each criterion as met, partially met or not met, with
evidence links, and recommended a verdict to the operator. A split verdict was allowed. The
criteria are copied from `bh-axeruy`'s design, with **one amendment**: G3 names three targets,
not four, because the operator dropped Intel macOS on 2026-12-01 (A2). The dry run's
`x86_64-apple-darwin` row is informational only. The scores and their caveats are in the
[verdict memo](../spikes/bh-4ac0he-verdict.md#scorecard) and summarised in [A1](#a1--verdict-go-with-conditions).

| # | Criterion | Answered by | Score (`bh-4ac0he`) |
|---|---|---|---|
| G1 | Warm shim overhead ≤ ~20 ms over invoking the Python payload directly (p50, isolated quiet-host perf suite). | `bh-1avl8r` (bootstrapper), scoped by `bh-37jb2y` (command profile) | **Met**: +1.4 ms (exec) and +2.3 ms (spawn) for the shim alone; measured on a loaded host, so the quiet-host run is an M1 acceptance item (A11) |
| G2 | Exit codes, signals (INT/TERM), stdin passthrough and TTY detection are identical to invoking the payload directly — including under the plugin hooks and bh-mcp stdio. | `bh-1avl8r` | **Partially met**: identical on Linux; the macOS signal path is untested at runtime and the hooks' JSON was never compared (A11) |
| G3 | Binaries for linux x86_64 + aarch64 and macOS arm64 build and are attested in CI on a branch dry run, alongside the existing wheel attestation. *(Amended, A2: was "macOS arm64 + x86_64".)* | `bh-jq2kyn` (release dry run) | **Met**: run 46582800275, 12 of 12 attestations verified; through `dist build` in our own workflow (A6) |
| G4 | An offline install works with the payload embedded. | `bh-1avl8r`, packaged by `bh-jq2kyn` | **Partially met**: works on Linux as a prototype (83.5 MB, 3.7 s); never packaged, attested or smoke-tested in CI (A11) |
| G5 | The workspace with our enforcement (fmt/clippy/deny/tests) fits the gate: added cost per Rust-touching change measured, near-zero for Python-only changes, sccache shared across worktrees with a measured hit rate, inside the validation-slot flock. | `bh-k0z8wb` (workspace and sccache) | **Met**, with four conditions: 9–18 s per Rust change warm, 0 s Python-only, 78–91.5% hit rate (A4) |
| G6 | Nothing chosen forecloses Windows (recorded, not built). | Every spike, checked against [Decision 2](#decision-2--windows-is-deferred-but-intentional) | **Met**: every prototype cross-checks for `x86_64-pc-windows-msvc`; the console-event mapping is unwritten |
| G7 | A language-neutral plugin boundary exists that today's plugin kernel and the beadlog entry points can move to, with measured per-call cost and a migration path for first-party and third-party plugins. | `bh-jq2d7v` (plugin boundary) | **Met**: `bh-plugin/1`, binding parity on real providers, +1.0 to +2.5 ms per real call (A7) |
| G8 | Every runtime Python dependency (root + `packages/` + extras) has a Rust replacement or a written plan; none is a blocking gap without one. ruamel.yaml comment-preserving round-trips and the backfill LLM-judge pieces are tried hands-on, not assumed. | `bh-n0tooh` (dependency inventory) | **Met**: none blocking; yaml-edit 18 of 19 byte-identical, judge 15 of 15; residual risk is maturity (A8) |
| G9 | A behaviour-recording oracle for bh commands is chosen (rust-anything, our own, or a mix) and shown to record and replay at least five catalog commands, including one that mutates a fixture hive, inside the hermetic fence. | `bh-y2pzwq` (rust-anything evaluation) | **Met**: 10 commands, 2 mutating, 10 of 10 inside the fence; the oracle is our own, borrowing the formats (A9) |

Perf targets (G1) are measured in the isolated quiet-host perf suite (`@pytest.mark.perf`,
`BH_PERF_TESTS=1`, per [TEST_PROCESS_POLICY.md](../TEST_PROCESS_POLICY.md)) and never asserted in
unit tests.

## Tooling provenance

Per the drafting rule for this molecule, an external tool named here is either evidenced in one
of our repos or marked as a suggestion that has not been verified. Amended by `bh-4ac0he`
(A4–A9): each M0 spike verified or replaced the tools it covered. "Verified" means built and run
on bh in a spike, not adopted in product code.

| Tool | Role in this record | Status |
|---|---|---|
| PyApp | candidate bootstrapper for the pinned payload | **Rejected** (A5). Verified by `bh-1avl8r` (0.31.0): the warm cost ties with ours, but it cannot express the Decision 6 refusals, prints its program name as `-c`, and cannot place the payload under `$BH_HOME`. Kept as a comparison only. |
| Custom uv bootstrapper | installs and checks the pinned payload, inside the shim crate | **Chosen** (A5). Prototyped in `bh-1avl8r`: 313 lines of Rust, +1.4 ms exec and +2.3 ms spawn, refusals exercised. |
| uv | payload environment manager | In use: it is how bh is installed and developed today. **Verified from the shim** by `bh-1avl8r`. How the shim acquires uv is settled in M1 (A11). |
| cargo-dist | binary archives, installer, Homebrew formula input, attestation | **Verified, restricted** (A6). `bh-jq2kyn` (0.34.0, Apache-2.0): used **only through `dist build`** in our own SHA-pinned workflow; never its generated `release.yml`, `host` or publish jobs. |
| maturin `bindings = "bin"` | moving the PyPI name to a binary wheel (M3 decision) | **Verified viable** by `bh-jq2kyn` E9 (1.16.0). The payload distribution must be renamed first (A6). Not adopted until M3 decides. |
| cargo-binstall | binary install path for the crates.io crate | **Deferred** (A6). `bh-jq2kyn` resolved the metadata but never fetched end to end (GPL-3.0, CLI use only). Revisit after the first real release. |
| Homebrew bottles | macOS and Linux install | **Verified** by `bh-jq2kyn` E4: repacked from the dist archive and poured. Real bottles replace the from-source formula (A6). |
| rmcp (official Rust MCP SDK) | a Rust `bh-mcp` when its operations are ported | In use in beadhive-app `crates/surface-mcp` (rmcp 3.1.4, stdio and streamable HTTP); 3.12.0 is current (`bh-n0tooh`). **Not verified against bh-mcp's surface.** |
| erkamyaman/rust-anything | recording, replay, drift and front-door tool | **Operator-introduced** (2026-12-01). Evaluated by `bh-y2pzwq` (5.1.0): **borrow, not adopt** (A9). An optional, pinned cross-check only; never `setup`, never a gate dependency. Its method stays adopted in Decision 9. |
| `bh-plugin/1` (JSON-RPC 2.0 over stdio) | the language-neutral plugin boundary | **Chosen** (A7). Prototyped by `bh-jq2d7v` with a Python and a Rust host. |
| wasmtime + componentize-py | WASM plugin components | **Not the boundary** (A7). Measured by `bh-jq2d7v` (wasmtime 51.0.0, componentize-py 0.25.1): neither real port could run under WASI. Deferred, for pure-compute plugins only. |
| yaml-edit, with yamlpatch as the fallback | comment-preserving config edits | **Accepted, pinned exactly** (A8). Verified hands-on by `bh-n0tooh` (0.3.6, 18 of 19 real edits byte-identical with ruamel). yamlpatch 1.33.1 is the block-style fallback. |
| cosign (`verify-blob --bundle`) | release-catalog verification until sigstore-rs is stable | **Accepted** (A8): an external process, opt-in, HQ-only. |
| sccache, cargo-deny, rustfmt nightly, clippy | workspace enforcement | In use in beadhive-app; costs for this repo measured by `bh-k0z8wb`. sccache 0.17.0 and cargo-deny 0.22.2 pinned through mise (A4). |

## Consequences

- **The hook path stops paying imports** once the M3 commands are native. Until then nothing gets
  slower than today by more than the G1 overhead, because unrecognised work delegates unchanged.
- **The value is per-call latency and installation, not aggregate time** (amended, A1). The
  command profile (`bh-37jb2y`) found the M3 native set saves about 9% of all `bh` wall time
  (about 1.1 h of 12.8 h per 14 days). 81% is in mutating `bh work` verbs whose time is real
  work, which `bh-ez4hp4` owns. The gain is about 4 s on each of 48% of invocations, 4.3 s on
  every SessionStart, and prebuilt, attested binaries in place of a from-source formula. The
  Python-only lazy-import work (`bh-bpi6ws`) runs alongside M1, not after it.
- **Every native command is held to published artifacts.** The catalog, the wire schemas, the
  envelope and the recorded corpus already exist or are mechanically generated, so a review asks
  "does it replay" rather than "does it look right".
- **Two languages in the gate until M5.** The Rust half adds a toolchain, a lint policy and a
  cache to every host. G5 measured what that costs: 9–18 s per Rust change on a warm-cache verify
  checkout, and 0 s for a Python-only change. The slot flock is unchanged.
- **Release gets a second artifact family** (binaries next to the wheel), attested in lockstep.
  `bh release preview` is pyproject-specific today (`bh-g4ac8`), and the bump-recovery file sets
  name only `pyproject.toml`, `uv.lock` and `CHANGELOG.md`, so M1 teaches `bh release` about
  Cargo.
- **Drift is a release blocker by design.** A Python-only fix to a natively-owned operation needs
  its Rust port in the same release, or an audited switch back to Python. Replaying the corpus
  costs 4 to 6 s per case serially, which is why M2's oracle needs a parallel runner before the
  corpus grows.
- **Rollback stays cheap through M3:** the PyPI name is unchanged and `BH_NATIVE=0` exists.

## Open questions for the operator

None open in the draft. The four questions in the first draft were answered by the operator on
2026-12-01 and are folded into the decisions they amend: privileged operations always delegate
at first ([Decision 5](#decision-5--delegation-eligibility-comes-from-the-catalog)); the
debug-only developer override ([Decision 6](#decision-6--lockstep-versions-package-and-wire));
the invocation counter from M3 and the checked-in audit log
([Decision 9](#decision-9--migration-rules-adopted-from-rust-anything), rules 5 and 8). The
dependency inventory's four questions were answered the same day (A8).

**Residual items** from the verdict memo, none of which blocks acceptance. Each has a
recommended default the replan uses unless the operator says otherwise
([verdict memo](../spikes/bh-4ac0he-verdict.md#decisions-the-operator-still-owns)):

1. **`config get` and the signed fleet layer.** Native for the host and hive layers; delegate
   whenever the fleet layer takes part in the merge, until HQ authority verification is ported.
2. **Publishing the `rust` key in HQ config** with the first `crates/` commit (operator-only).
3. **Homebrew:** real bottles (the default here), or dist's binary formula if bottle runners
   become a burden.
4. **The glibc baseline:** 2.34 (ubuntu-22.04) for M1; `-musl` targets only if needed.
5. **Whether the frame release manifest binds the shim digests** (a `v2` predicate): decided in
   M1's release design.
6. **HQ-touching operations in the M2 corpus:** excluded until M4.

## Amendments

Each amendment records its date and source. All were written by the decision bead `bh-4ac0he`
on 2026-12-01 and **take effect when the operator approves that bead's review gate**. The
decisions they change carry an "amended, A*n*" note in place.

### A1 — verdict: GO, with conditions

- **Date and source:** 2026-12-01, `bh-4ac0he`
  ([verdict memo](../spikes/bh-4ac0he-verdict.md)).
- **What changes:** the status line, the [GO criteria](#go-criteria-g1g9) table (a score
  column) and [Consequences](#consequences).
- **Scores:** G1 met, G2 partially met, G3 met, G4 partially met, G5 met, G6 met, G7 met, G8
  met, G9 met. None is not met.
- **The verdict:** build the Rust front end (M1–M3) and keep the all-Rust end state as the
  direction. M4 stays at idea beads until M3 proves the approach. The partial criteria are M1
  acceptance conditions (A11), not a split verdict.
- **The candid limit:** the M3 native set saves about 9% of `bh` wall time. The case rests on
  per-call latency, session start and installation.

### A2 — Intel (x86_64) macOS dropped

- **Date and source:** 2026-12-01, operator comment on `bh-4ac0he` (06:24); `bh-wtk4pb`;
  [`bh-jq2kyn` E6](../spikes/bh-jq2kyn-release-pipeline.md#e6-the-macos-x86_64-payload-does-not-install).
- **What changes:**
  - [Decision 2](#decision-2--windows-is-deferred-but-intentional) lists three supported targets;
  - [G3](#go-criteria-g1g9) is scored on three targets, and its dry-run Intel row is
    informational only;
  - [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload)'s release targets are
    linux x86_64, linux aarch64 and macOS arm64;
  - the M1 release matrix excludes `x86_64-apple-darwin`.
- **Why:** `cryptography` 49 and later ship no Intel-macOS wheels, so the payload cannot install
  there.

### A3 — the crates.io crate is `beadhive`, and only `beadhive`

- **Date and source:** 2026-12-01, operator comment on `bh-4ac0he` (06:17).
- **What changes:** [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload).
- **The rule:** no other name, `bhshim` included, is published or reserved, although the dry run
  found it free; `bh` is taken. The binary is `bh`. `bh-infra-pyb` is re-scoped at the M1 replan
  to the single `beadhive` crate.

### A4 — the workspace and gate, corrected by measurement

- **Date and source:** 2026-12-01,
  [`bh-k0z8wb`](../spikes/bh-k0z8wb-workspace-gate-cost.md#verdict--go-for-g5-with-conditions-g6-holds)
  (E2, E4–E10, recommendations 1–6).
- **What changes:** [Decision 10](#decision-10--a-cargo-workspace-in-this-repo-configured-like-our-rust-repos)
  (the compiler-cache, gate-placement and disk rows, and G5's four conditions).
- **The corrections:**
  - **`SCCACHE_BASEDIRS` showed no measurable effect.** The draft said it made worktrees share
    hits. Sharing is real (78–91.5%) but bounded by `OUT_DIR`, so acceptance checks a measured
    hit rate.
  - The wiring is lazy, in `scripts/rust-env.sh`, not in root justfile assignments.
  - `CARGO_INCREMENTAL` is left unset, not empty, when no wrapper resolves.
  - One `rust` impact key, with its own reservation, is published in HQ config with the first
    `crates/` commit, and Pants owns the Rust files as one inert target.

### A5 — the payload bootstrapper: custom on uv; PyApp rejected

- **Date and source:** 2026-12-01,
  [`bh-1avl8r`](../spikes/bh-1avl8r-payload-bootstrapper.md#verdict--go-for-the-custom-uv-bootstrapper-no-go-for-pyapp-as-the-shims-payload-layer).
- **What changes:** [Decision 6](#decision-6--lockstep-versions-package-and-wire) ("How the shim
  checks", the refusal codes, the wire gap) and the [tooling](#tooling-provenance) table.
- **The decision:** a custom bootstrapper module inside the shim crate, with per-version payload
  directories, an install marker, a `.bh-stamp`, and exec by default plus a tested
  spawn-and-wait path. PyApp is rejected because it cannot express the lockstep refusals.
- **M1 adds:** a first-run lock, a warm-path integrity policy, uv acquisition and a pinned Python
  minor version.
- **Amended, A12:** uv acquisition is dropped for the wheel channel and replaced by a uv
  prerequisite for the standalone archives; see [A12](#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim).

### A6 — release tooling: `dist build` in our own workflow

- **Date and source:** 2026-12-01,
  [`bh-jq2kyn`](../spikes/bh-jq2kyn-release-pipeline.md#verdict--go-on-g3-with-three-conditions-g6-not-foreclosed)
  (E3, E4, E7–E9).
- **What changes:** [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload) and the
  [tooling](#tooling-provenance) table.
- **The decision:**
  - cargo-dist is used only through `dist build` inside our SHA-pinned `release.yml` jobs, never
    its generated workflow, `host` or publish jobs;
  - the tag ships both artifact families or neither;
  - real Homebrew bottles replace the from-source formula;
  - cargo-binstall is deferred;
  - `index.json` is vendored into the crate for `cargo publish`;
  - a maturin binary wheel is viable, but the payload distribution is renamed first.
- **Amended, A12:** the rename-first rule is replaced, because the shim never executes a `bh`
  console script; the wheel is now the primary binary channel. See
  [A12](#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim).

### A7 — the plugin boundary is `bh-plugin/1`, option (a)

- **Date and source:** 2026-12-01,
  [`bh-jq2d7v`](../spikes/bh-jq2d7v-plugin-boundary.md#verdict--go-option-a-the-out-of-process-bh-plugin1-protocol-g7-met).
- **What changes:** [Decision 3](#decision-3--the-process-boundary-first-the-catalog-is-the-contract)
  (a second process-boundary contract, published in the wire release) and
  [Decision 8](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then) (tier 2 made
  concrete, with P1 and P2 as Python-only steps parallel to M2–M3).
- **The decision:** WASM is deferred to pure-compute plugins. Compiled-in Rust is how a ported
  first-party provider sits behind a port.

### A8 — the operator's four dependency answers

- **Date and source:** 2026-12-01, operator comment on `bh-4ac0he` (07:32), answering
  [`bh-n0tooh`](../spikes/bh-n0tooh-dependency-inventory.md#recommendation)'s open questions.
- **The answers:**
  1. **Config editor:** `yaml-edit`, pinned exactly, gated by `yaml_roundtrip.py`, with
     `yamlpatch` as the fallback. bh does not write its own YAML editor. **TOML through
     `toml_edit`** is recorded as a future option after the port, not an M1–M3 commitment
     ([Decision 8](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then)).
  2. **Release verification:** an external `cosign verify-blob --bundle` call is accepted until
     sigstore-rs is stable (opt-in, HQ-only). It is ported last (Decision 8, tier 3).
  3. **Help and usage:** not byte-exact and not in the replay corpus. The Rust CLI is generated
     from the same verb tree and argument and flag definitions as the catalog, and a check
     compares commands, arguments and flags with the catalog
     ([Decision 4](#decision-4--recognise-or-delegate-bh_native0),
     [Decision 9](#decision-9--migration-rules-adopted-from-rust-anything) rule 1).
  4. **Port order:** `bh config set` and `bh config unset`, and `set --hive` where it is
     host-level, move early, right after `config get` (Decision 8, tier 1; previously tier 3).
     Writes that publish fleet config to HQ stay delegated under
     [Decision 5](#decision-5--delegation-eligibility-comes-from-the-catalog).
- **Also from `bh-n0tooh`:** the tier 3 order is refined by dependency risk.

### A9 — the oracle: our own, borrowing rust-anything's formats

- **Date and source:** 2026-12-01,
  [`bh-y2pzwq`](../spikes/bh-y2pzwq-rust-anything-evaluation.md#verdict--borrow-its-formats-and-gate-checks-into-our-own-oracle);
  the Python minor-version pin from
  [`bh-n0tooh` E4](../spikes/bh-n0tooh-dependency-inventory.md#e4-the-backfill-llm-judge).
- **What changes:** [Decision 9](#decision-9--migration-rules-adopted-from-rust-anything)
  (provenance, rules 1, 2 and 7) and the [tooling](#tooling-provenance) table.
- **The decision:** the oracle is our own Python harness over `tests/harness`, inside
  `scripts/hermetic.sh`. It uses trycmd-compatible cases, effect dumpers, named normalizers
  printed on the verdict, and errors by kind. Recordings pin the Python minor version.
  rust-anything is an optional cross-check, never a gate dependency, and never `setup`.

### A10 — the release dry-run branch is kept until M5

- **Date and source:** 2026-12-01, operator comment on `bh-2y1exo` (07:35).
- **What changes:** [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload) and the M5
  list in [Decision 8](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then).
- **The rule:** `spike/bh-jq2kyn-release-dry-run` (tip `b1ef3789`, green run 46582800275) stays
  on `origin` as the reference for the real paths. No sub-epic deletes it as cleanup; it goes in
  M5, or when the operator says so.

### A11 — M1 acceptance conditions from the partial criteria

- **Date and source:** 2026-12-01, `bh-4ac0he`
  ([closing the partial gaps](../spikes/bh-4ac0he-verdict.md#closing-the-partial-gaps)).
- **The conditions:** M1 is not done until each of these holds:
  1. **G1:** a quiet-host perf case (`@pytest.mark.perf`) measures the shim's overhead over its
     own payload.
  2. **G2:** a tested macOS signal handler replaces the `0x10001` stopgap, and the signal and TTY
     fidelity tests run in the macOS CI leg. The hooks' JSON equality joins the M2 corpus as
     `hive.context` cases.
  3. **G4:** an optional offline bundle per target (uv, CPython, wheelhouse) is built, attested
     and smoke-installed with no network in each release runner.
  4. **uv acquisition:** settled and recorded. The recommendation is a hash-pinned download on
     first run, with a `BH_UV` override and a `PATH` uv used only on a version match.

  **Amended, A12:** condition 3 is deferred out of M1 and condition 4 is settled by A12 points 4
  and 5 (a uv prerequisite, no self-download); G1 and G2 stand. See
  [A12](#a12--the-wheel-is-the-primary-binary-channel-uv-is-a-prerequisite-for-the-standalone-shim).

### A12 — the wheel is the primary binary channel; uv is a prerequisite for the standalone shim

- **Date and source:** 2026-12-02, operator decision in the M1 re-plan (`bh-jvgomt`), after
  `bh-7yc7wi`'s review showed the cost of the shim downloading its own uv.
- **What changes:**
  - [Decision 7](#decision-7--the-pypi-name-stays-the-python-payload) (the PyPI name and the
    "rename the payload distribution first" rule);
  - [A5](#a5--the-payload-bootstrapper-custom-on-uv-pyapp-rejected) ("M1 adds … uv acquisition");
  - [A6](#a6--release-tooling-dist-build-in-our-own-workflow) (artifact families);
  - [A11](#a11--m1-acceptance-conditions-from-the-partial-criteria) (conditions 3 and 4).
  - `bh-e5v6fw` is resolved.
- **The decision:**
  1. **Primary channel.** From the first M1 release, the PyPI distribution `beadhive` publishes:
     - platform wheels for the three supported targets, each carrying the Rust front door as
       `bh` beside the Python payload;
     - a pure `py3-none-any` wheel of the same version, with the Python `bh`, for every other
       platform.

     The other entry points stay Python until they are ported.
  2. **The shim never executes a `bh` console script.** It runs the payload by module
     (`python -m beadhive …`) in every channel. This replaces "rename the payload distribution
     first": the collision E9 warned about cannot occur.
  3. **In the wheel channel** the shim uses the interpreter of its own environment. Lockstep is
     structural (one artifact): no per-version directory, stamp, first-run lock or uv.
  4. **Standalone archives** (GitHub Release assets, Homebrew bottles) keep A5's bootstrapper
     (per-version environments, stamp, refusals, lock). **uv is a prerequisite:** `BH_UV`, or a
     `PATH` uv at or above a stated minimum, else exit 69 with an install hint. Homebrew declares
     the dependency.
  5. **The self-download of uv** (`bh-7yc7wi`, a hash-pinned first-run download) is kept in the
     tree behind an off-by-default cargo feature. It is not built into releases or tested in the
     gate. Reviving it is a future decision.
  6. **A11 condition 3 (the G4 offline bundle) is deferred out of M1.** A11 condition 4 is
     settled by points 4–5. G1 and G2 stand.
- **Why:**
  - Every command ported to Rust reaches every `uv tool install` user immediately, with almost
    no distribution machinery.
  - The shim carries no network, TLS or archive code.
  - The rollback path Decision 7 wanted is kept: the pure wheel remains for every platform, and
    the platform wheels can be yanked independently.
- **Risk accepted:** on the three targets, `uv tool install beadhive` now installs the Rust front
  door for every user at once. The shim delegates 100% of commands (static fallback share
  296/296), and parity is pinned by the M2 oracle corpus and the wheel bead's smokes, so
  behaviour is unchanged until commands are ported.
- **Open points resolved:**
  - the sdist stays pure Python;
  - the uv minimum for the standalone channel is 0.12.1, a floor and not an exact match;
  - the wheel build mechanism is a repack of the hatchling pure wheel with the built `bh`
    added (`scripts/platform-wheel.py`, `just wheels`), not maturin or a hatch build hook
    (`bh-jvgomt.3`).
  - the frame-release manifest stays the v1 predicate, signed over the pure wheel only; no v2
    with shim digests (`bh-lnjw6p`, the bead operator answer 6 assigned it to). The frame's
    measured identity is the `beadhive/` payload, byte-identical in all four wheels, and the
    shim forwards every command; the archives, installer and platform wheels carry build
    provenance from the same run, verified in it, and the catalog imports the pure wheel.
    Revisit when the first command is ported to Rust and the binary executes frame behaviour.
    **Reopened and amended 2026-12-07**; see the amendment below.
  - the standalone installer's path is `~/.beadhive/bin`, not cargo-dist's `~/.cargo/bin`
    (operator, 2026-12-03; `install-path`, overridable per install with `BEADHIVE_INSTALL_DIR`).

> **Amendment 2026-12-07 (`bh-crgwa7`, sub-epic `bh-geecpt`; host runtime ADR Decision 10 and
> D14).** The revisit trigger has fired: a platform wheel's shim now runs the launcher
> (`bh-host-launch`), which the pure-wheel catalog row does not cover. The predicate decision
> stands: the release manifest stays v1, signed over the pure wheel, and no v2 with shim digests
> is introduced. "The catalog imports the pure wheel" is amended: **the catalog also holds one
> row per published distribution** (the pure wheel, each platform wheel and the sdist), each
> `(version, target, kind, sha256)`.
>
> - **Source.** The sha256 is the one the release run's `attest-artifacts` build provenance
>   (`https://slsa.dev/provenance/v1`) names for that file. `bh hq release-catalog import`
>   looks the provenance up by each sha256 PyPI lists; the attestation service's 404 means
>   nothing attests it. It verifies the provenance with the catalog's identity policy, and
>   requires:
>   - the certificate's source digest to equal the manifest's `commit`;
>   - the certificate's workflow run (Run Invocation URI, attempt ignored) to be the run that
>     signed the release manifest, so a rehearsal of `release.yml` on the same tag never counts;
>   - the statement to name that file at that sha256, and the pure wheel's sha256 to equal the
>     manifest row's.
>
>   PyPI only says which files exist. A file whose kind or target the importing `bh` does not
>   know (a future target), or two files for one artifact, is skipped with a warning in the
>   result and the log; staging fails closed on the missing row. A release before 0.44.0, the
>   first with `attest-artifacts`, has no build provenance and imports its manifest row only. From
>   0.44.0 on, missing or unverifiable provenance refuses the import, and so does any other
>   mismatch. Every check runs before the first write.
> - **Writes.** On the SQL route the manifest row and every artifact row are one commit, so a
>   failure leaves neither. On the api route each row is one signed import through hq-service's
>   existing route: manifest first, the pure wheel's artifact row last, so that row marks a
>   complete set. A re-run of `import`, or the auto-import's opt-in backfill
>   (`hq.release_catalog.backfill`, host-local, default off, capped per tick) of catalogued,
>   unrevoked versions from 0.44.0 that lack it, fills in what an interrupted import left out.
>   A provenance bundle above hq-service's 16 KiB limit (real bundles are about 13 KB) is
>   imported without its bundle on that route, reported as `inserted-without-bundle` with a
>   warning.
> - **Use.** Staging verifies the installed artifact against its row and seals
>   `artifact_verified` (`bh-do0bcq`). Frame adoption waits for that, as Decision 10 of the host
>   runtime ADR says.
> - **Not covered yet.** The standalone archives, installer, checksum list and Homebrew bottles
>   keep build provenance only, because staging installs wheels. `verify` and `revoke` act on the
>   manifest row only.

### A13 — local release-pointer operations are exempt from the privileged clause

- **Date and source:** 2026-12-04 (accepted by the operator), operator request in the
  `bh-6qky65` replan, after the
  [host runtime release-pointer ADR](host-runtime-release-pointer-adr.md) (decision bead
  `bh-yc4ooz`) placed every `bh host runtime` verb in Python because privileged operations always
  delegate. The operation ids `host.runtime-*` are placeholders until the catalog entries exist.
- **What changes:**
  - [Decision 5](#decision-5--delegation-eligibility-comes-from-the-catalog), the privileged
    clause: four named operations are exempt before the HQ authority port lands.
  - Host runtime ADR Decision 9 (placement): the switch logic for these operations lives in Rust
    from the first slice.
- **The decision:**
  1. **Exempt operations.** `host.runtime-status`, `host.runtime-switch`,
     `host.runtime-rollback` and `host.runtime-prune` may enter the native-ownership table while
     the privileged clause is otherwise in force. Every other `bh host runtime` operation
     (`stage`, `confirm`, `adopt`, `unadopt`, `launcher-restore`, `rollout run`) and
     `host.release-upgrade` keep delegating.
  2. **Conditions, enforced by the catalog and checked at build time.** An exempt operation:
     - carries none of `hq_write`, `interactive` or `secret_material`;
     - reads and writes only the invoking account's `$BH_HOME` (`releases/`, `current`,
       `previous`, `switch.json`, `switch.lock`, `runtime.json`), never a system unit, never as
       root, never through `sudo`;
     - performs no HQ, network or catalog I/O. `switch` trusts the seal that `stage` (Python,
       catalog-verified) wrote, and refuses an unsealed release;
     - runs one subprocess at most: the `from` release's `bh config validate` before a rollback,
       with the exit-code contract of the host runtime ADR Decision 13 and a bounded timeout;
     - **delegates on a frame.** On a host with a frame grant the switch belongs to the parked
       rollout flow, which reads HQ state, so the native path refuses to own it and hands it to
       Python.
  3. **One implementation now.** Until the native-ownership table exists (M2, `bh-sywt02` and
     `bh-fplzbl`), the logic is built once in the Rust pointer crate and exposed as subcommands of
     `bh-host-launch`, which is not a catalogued operation. The Python verbs are thin wrappers
     that call them. When the table lands, the four operations move into it and the wrappers are
     deleted: no Python switch logic is written to be ported later.
  4. **Lifting the rest** of the privileged clause still waits for the HQ authority port, as
     Decision 5 says.
- **Why:**
  - The four operations touch nothing the privileged clause protects: no authority, HQ state,
    secrets or system units. Their risk is local file consistency, which the record-first write
    order and start-time reconcile already cover, in Rust, in the launcher.
  - The launcher must run this exact logic natively anyway (it reconciles and rolls back when the
    payload is broken), so a Python copy would be a second implementation of the same state
    machine, plus a cross-language contract test to keep them equal.
- **Risk accepted:**
  - A bug in native switch logic can leave `current` on the wrong release on a non-frame host.
    Mitigation: the reconcile table, the CAS on `switch.json`, and rollback on both paths
    rehearsed on `beadhive-scratch` before any frame adopts.
  - Two code paths decide whether an operation may run natively (catalog flags plus this named
    exemption). The exemption is a closed list in the generated tree, so a fifth operation cannot
    join it without amending this record.
- **Effect on the `bh-6qky65` sub-epics:**
  - A (`bh-wuu7dn`): `bh-fnxq4y` (Rust pointer primitive) grows to include `status`, `switch`,
    `rollback` and `prune` as `bh-host-launch` subcommands; `bh-3tjjct` (Python writer and
    contract test) shrinks to a Python *reader* used by B's gate and freeze, which repairs a stale
    record by calling `bh-host-launch reconcile` instead of writing it itself; `bh-vukgy5` keeps
    `stage` in Python and makes the other four thin wrappers.
  - B (`bh-7r6859`): unchanged.
  - M2: one follow-up issue, filed when `bh-fplzbl` is planned, to move the four operations into
    the native-ownership table and delete the wrappers.

### A14 — the existing module boundaries set the crate map

- **Date and source:** 2026-12-05, from an operator planning session. The operator's point: the
  uv workspace already builds modules that are subsystems with good interfaces, and the port
  should use that modularization as its guide.
- **What changes:**
  - [Decision 8](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then): the order
    of porting gains a rule about the *unit* of a port.
  - [Decision 10](#decision-10--a-cargo-workspace-in-this-repo-configured-like-our-rust-repos):
    the workspace grows beyond one crate.
  - Two records become inputs to the port:
    - [modular-dependency-and-test-closure-adr.md](modular-dependency-and-test-closure-adr.md),
      which supplies the layering and the test closures;
    - [package-class-library-vs-plugin-adr.md](package-class-library-vs-plugin-adr.md), which
      supplies the package classes.
  - [A3](#a3--the-cratesio-crate-is-beadhive-and-only-beadhive) is flagged, not changed (item 7).
- **Evidence** (static scan of main at `8e6e5821`, 2026-12-05):

  | Where | Lines | Shape |
  |---|---|---|
  | 17 uv packages under `packages/` | about 92k, of which 31k is the generated beads OpenAPI client | Bounded. Root imports each one through 1 to 12 public module paths and never imports a private (`_`-prefixed) module. `beadhive-core` and `beadhive-bd-cli` are a port and its adapter, which root loads by module name. Every package is classed as a library or a plugin. |
  | Root `modules/`, `kernel/`, `adapters/`, `integrations/`, `bootstrap/` | about 54k | Laid out per the modular-dependency ADR. Its import checker (`scripts/check_import_boundaries.py`) enforces the allowed-direction table, with 84 ledger entries (76 exceptions and 8 facades). |
  | Flat root `src/beadhive/*.py` | about 216k, in 413 files | Not yet bounded. It holds most hot paths: `guard`, `work_*`, `hq_*`, `host_*` and `cli`. |

  The boundaries that exist are good. The work they do not cover is the flat root, which is
  about three quarters of the root code.
- **The decision:**
  1. **A crate ports one module.** Every Rust crate corresponds to exactly one module that is
     already bounded on the Python side. That module is one of:
     - a library-class uv package;
     - a capability module (`modules/<capability>`);
     - a named kernel;
     - an adapter, an integration, or bootstrap.

     No crate spans two modules. A module may split into several crates only along its own
     domain, contracts and application layers.
  2. **Package classes carry over.**
     - A library package becomes a library crate under the same `beadhive-*` name. Its public
       API is the module's recorded interface (item 6).
     - A plugin package becomes an out-of-process plugin over `bh-plugin/1`, as Decision 8
       step 2 already says.
  3. **The layering carries over.** The allowed-direction table in Decision 1 of the
     modular-dependency ADR is the rule for crate dependencies. Cargo already refuses cycles
     between crates. A workspace check compares `cargo metadata` against the inventory's
     allowed dependencies, so a direction the table forbids fails the `rust` key.
  4. **Modularize before porting.** Flat-root code is first moved into a bounded module with
     `bh:modularize`, in Python, without changing behaviour. A port bead names the module it
     ports. The planner does not file a port bead for flat code. The port's oracle includes that
     module's test closure (modular-dependency ADR, Decision 4), alongside the replay corpus.
     - **Exemption:** M2 (`bh-3pt7x8`) and the M3 command-profile items proceed as planned,
       because they are thin dispatch and lookup paths. Each of their port beads still records
       the module it touches. The rule binds from M4.
  5. **Contracts first.** A module's contract types are published in a wire release
     (`docs/schemas/wire`) before a crate consumes them across the process boundary, consistent
     with [Decision 3](#decision-3--the-process-boundary-first-the-catalog-is-the-contract).
  6. **One module inventory: just enough tracking.**
     - **Where:** a generated, checked-in `docs/design/module-inventory-v1.json`, regenerated by
       a script and drift-checked under the `architecture-contracts` impact key.
     - **What it lists, per module:**
       - an id and a kind (`package-library`, `package-plugin`, `capability`, `kernel`,
         `adapter`, `integration`, `bootstrap`, `crate`, `flat-root` or `flat-group`).
         `flat-root` is the one module that owns what remains of the unbounded flat code: the
         files of `src/beadhive/` and the directories under it that no other module claims.
         `flat-group` modules name groups of those flat files for footprints; they are not
         bounded modules, and item 4 applies to them as to `flat-root`. (`flat-group` and these
         two sentences: amendment of 2026-12-25, accepted by the operator, `bh-ru8osq`.)
       - the path globs it owns;
       - its **public interface**, as names only: the import paths other modules use, a
         capability's `contracts` package, and later a crate's `pub` items;
       - its allowed dependencies;
       - its impact key;
       - its port status: `python`, `modularizing`, `porting` or `rust`.
     - **Sources:** the package `pyproject.toml` files, the `modules/` tree, the
       import-boundary exception ledger and the crates' `Cargo.toml` files, which the generator
       parses in place today. `cargo metadata` is deferred to item 3's workspace check.
     - **Uses:**
       - this ADR uses it to track the port;
       - multi-writer hives use it to map a bead's `path:` and `component:` labels to modules
         for the claim-time overlap warning (trust-profiles ADR, shared-integration amendment).
     - **Out of scope:** footprints at finer grain, interference lanes and landing sequencers.
       The impact-partitioned-frames proposal stays a local draft.
  7. **A3 is flagged, not changed.** `cargo publish` needs every dependency of `beadhive` to
     come from a registry. Once `beadhive` depends on an internal crate, publishing only
     `beadhive` is impossible, and the per-tag `cargo publish --dry-run` (`bh-ajspqt`) starts
     failing.
     - **Meanwhile:** internal crates are `publish = false`. The bead that adds the first
       internal dependency of `beadhive` moves the guard to a workspace dry run. Multi-package
       `cargo publish --workspace` is available in Cargo 1.97.1, this repo's pinned toolchain
       (checked on 2026-12-06 with `cargo publish --help`; the command itself was not run).
     - **When crates.io comes up** (deferred until the port is substantially done): the operator
       decides between amending A3 to allow `beadhive-*` names and folding the internal crates
       into `beadhive` as modules.
- **Why:**
  - The interfaces exist and are clean, so a port that follows them inherits a bounded surface
    and a bounded test closure instead of inventing both.
  - Cargo enforces the direction table at compile time. The Python checker needs an exception
    ledger to do the same.
  - The same boundaries are the units a multi-writer hive spreads work across, so one inventory
    serves both the port and parallel development.
- **Risk accepted:**
  - Hot flat paths (`guard`, `work_*`, `hq_*`) wait for a modularize step before they are
    ported. Mitigation: the M2/M3 exemption, and modularize beads are Python-only and
    patch-safe, so they can run ahead of the port.
  - The inventory can lag the code. Mitigation: it is generated, and drift fails a gate key.
- **Effect on milestones:**
  - M2: unchanged.
  - M3: each port bead records its module id.
  - M4: every subsystem in Decision 8's tier lists that is still flat gets a modularize bead
    filed before its port bead.
  - The inventory bead is filed in the multi-writer molecule of 2026-12-05.

### A15 — native `config set`/`unset` delegates instead of a `yamlpatch` fallback (Proposed)

- **Status:** **Proposed.** Acceptance is the operator's; this section is not accepted until the
  operator says so. The decided text above, including the `yamlpatch` fallback named in
  [Decision 8](#decision-8--the-end-state-is-all-rust-what-stays-python-until-then), the
  dependency table and [A8](#a8--the-operators-four-dependency-answers), is left verbatim and
  stands until then.
- **Date and source:** 2026-12-14, bead `bh-jsufr2`.
- **What would change:** how the native `bh config set` and `bh config unset` (host-level) handle
  an edit the YAML editor cannot reproduce.
  - The native config editor is `yaml-edit`, pinned to the exact version `=0.3.6`.
  - Every edit the native editor cannot reproduce **byte-identically** to the Python
    implementation is **delegated to Python** under
    [Decision 4](#decision-4--recognise-or-delegate-bh_native0), not retried through a second
    editor.
  - `yamlpatch` is **not used**: it is not a fallback and not a dependency.
- **Effect on the decided text:** where the decided text says `yamlpatch` is the fallback, this
  amendment, once accepted, replaces that fallback with delegation to Python. Nothing else in
  the decisions changes.

### A16 — the lifecycle commands are not ported to Rust now

- **Status:** **Accepted.** The operator's decision.
- **Date and source:** 2026-12-25 (Pacific), recorded on decision bead `bh-vxez4h`. Evidence:
  [where the time goes](../spikes/bh-fs1xmp-lifecycle-latency.md) (`bh-fs1xmp`) and
  [what a first native command needs](../spikes/bh-moy9m0-first-native-lifecycle-command.md)
  (`bh-moy9m0`).
- **The decision:** `bh work assign`, `claim`, `resume` and `approve` are **not ported to Rust
  now**. No command goes first, and no build beads are filed.
- **Why:**
  - The ceiling, if a native `bh` answered every call, is about **35 minutes a week** for all
    four and about **8** for `approve` alone. On the factory it is **0** today, because native
    cannot read its config there. These are estimates from at most one real trace a command,
    and `claim` has none.
  - The port would carry the write guards that prevent double claims (`assign`, `claim`), or a
    second copy of the review rules (`approve`).
- **What would reopen it:** the native lookups of `bh-hoxky7` are released, and it is counted how
  often they answer.
- **`bh-pet5us`** (the worktree split) stays at P3: no part of it helps on its own.
- **Filed from the spikes, both in Python:**
  - `bh-dglmiz` (P1): an approval can overwrite a rejection made at the same moment.
  - `bh-f5v5o4` (P2): skip the collector during import and leave without interpreter teardown,
    the cheaper fix for the same latency.
