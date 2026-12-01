# Rust front end ADR — a native `bh` over an exact-version Python payload, the catalog as the contract

**Status:** PROPOSED — draft for operator review; nothing here is built or authorized yet ·
**Date:** 2026-12-01 ·
**Draft bead:** `bh-x5deiz` · **Decision bead:** `bh-4ac0he` (flips this record to ACCEPTED or
REJECTED, or amends it, after the M0 spikes report; the operator approves that flip — it is not
delegated) ·
**Parent:** `bh-axeruy` (M0 spike molecule) under the container-less umbrella `bh-2y1exo` ·
**Supersedes:** nothing; the first M0 filing, `bh-rthnl3`, closed without an ADR ·
**Related:** [canonical-operation-catalog-adr.md](canonical-operation-catalog-adr.md),
[cli-mcp-naming-conventions-adr.md](cli-mcp-naming-conventions-adr.md),
[plugin-kernel-v1-adr.md](plugin-kernel-v1-adr.md),
[wire schema releases](../schemas/wire/README.md),
[TEST_PROCESS_POLICY.md](../TEST_PROCESS_POLICY.md) (the perf marker)

This record writes down the contract the M0 spikes measure against. It records the operator's
decisions as settled and turns them into rules a shim, a port and a gate can be checked against.
It does not pick tools. Every third-party tool it names is either already used in one of our
repositories (and says where) or is a **planner suggestion that no one has verified yet**. The
[tooling provenance](#tooling-provenance) table lists which is which and which spike decides.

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
| 2 | Windows | **Deferred but intentional** (operator, 2026-11-29). Choices that would foreclose it are refused in review; the constraints are listed below. |
| 3 | Contract | **Process boundary first.** The published operation catalog plus the wire schemas plus the `jsonout.py` envelope are the contract. PyO3 in-process only later, only where it pays. |
| 4 | Routing | Rust runs only what it **positively recognises**; everything else is delegated to Python unchanged. `BH_NATIVE=0` always forces the Python path. |
| 5 | Eligibility | Decided **per operation from the catalog**. At first every operation marked `hq_write`, `interactive` or `secret_material`, and every `privileged` operation, always delegates. Relaxing that for one operation is an operator-approved amendment. |
| 6 | Versions | **Lockstep.** The shim checks the payload's package version **and** wire release version and refuses any mismatch or a deprecated wire release. |
| 7 | PyPI | The `beadhive` name **stays the Python payload** until a later decision (M3); binary-only at M5. |
| 8 | End state | **All of bh in Rust** (operator, 2026-12-01). Hot/simple first, the plugin boundary before any plugin-hosting subsystem, ecosystem-heavy last; M5 retires Python. |
| 9 | Migration rules | Adopted from **rust-anything's method** (operator-introduced, 2026-12-01) whatever its evaluation decides about the tool. |
| 10 | Workspace | A **Cargo workspace in this repo** (`crates/`, operator, 2026-11-29) with beadhive-app's toolchain pin, formatting, lints, cargo-deny and sccache wiring, applied in M1. |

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

**How the shim checks.** The bootstrapper spike (`bh-1avl8r`) measures the mechanism. The
proposed shape is a version stamp the shim writes into the payload environment when it installs
it: package version, wire release version and a content hash. The warm path compares the stamp
with the embedded values and does not start Python to do it. The first run after an install, and
any run where the stamp is missing or unreadable, asks the payload itself and refuses on doubt.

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

## Decision 7 — the PyPI name stays the Python payload

**Decision.** The PyPI distribution `beadhive` stays the Python payload until a later decision.
M3 decides whether the name moves to a binary wheel built with maturin `bindings = "bin"` (a
planner suggestion, not verified). M5 makes it binary-only. Until then:

- the shim is distributed as prebuilt, attested binaries (GitHub release assets, Homebrew
  bottles instead of today's from-source formula, and an installer), shipped in lockstep with the
  wheel and attested alongside it (G3);
- `uv tool install beadhive` keeps working and installs the payload only, as today;
- the `beadhive` crate name on crates.io is the shim's (infra bead `bh-infra-pyb` is re-scoped at
  the M1 replan, not before).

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

**Order of porting (the M4 series; filed as idea beads only until M3 proves the approach):**

1. **Hot and simple first:** dispatch, `--version`, help and completion, `bh config get`,
   `bh hive context --hook-json` and `bh bd` passthrough (M3, scoped by the command profile).
   Then worktrees, the host daemon and frame bridge, the HQ client and authority verification,
   and the beads client, regenerated from OpenAPI.
2. **The plugin boundary before any subsystem that hosts plugins.** The boundary chosen by
   `bh-jq2d7v` lands, and today's plugin kernel and the beadlog entry points move to it, before
   the plugin host or any subsystem that loads plugins is ported.
3. **Ecosystem-heavy subsystems last**, with their gaps taken from the dependency inventory
   (`bh-n0tooh`): the plugin host and first-party plugins (herdr, orca, observaloop, repowise,
   hitch), beadlog/XTDB and beadlog sources and readers, backfill including its LLM-judge parts,
   Gas City, tracker integrations (GitHub), the validation broker, and comment-preserving config
   editing (ruamel.yaml today).

Each subsystem is driven to 100% replay and 0% fallback for its operations before the next one
in its tier is called done.

**M5 — Python retirement ("lift").** M5 starts only when the fallback share is 0 across the
catalog. It then:

- stops the shim installing uv or a payload;
- makes PyPI `beadhive` ship only the binary wheel;
- removes the Python gate: Pants, `uv.lock`, pytest and the Python impact keys leave the gate;
- keeps the recorded corpus as the Rust suite's regression oracle; it is not deleted with the
  Python it was recorded from;
- keeps third-party plugins working through the language-neutral boundary.

## Decision 9 — migration rules adopted from rust-anything

**Provenance.** `erkamyaman/rust-anything` was **introduced by the operator** on 2026-12-01
(MIT/Apache; created 2026-11-16; v5.1.0 at filing; one maintainer). Its method migrates a program
to Rust piece by piece and checks each step against recorded behaviour. The spike `bh-y2pzwq`
evaluates the **tool** on bh and returns one of three verdicts: adopt it, borrow its formats and
gate checks into our own oracle, or ideas only. The **rules** below are adopted now, by the
operator's decision, whatever that verdict is. How each is enforced is M2/M3 design; the
mechanisms named here are proposals.

1. **Done means recorded behaviour matches.** A port is done when its operation's recorded cases
   replay at **100%**: exit code, stdout, stderr, the `--json` payload, and effects (files, bead
   and HQ state) in a fixture hive inside the hermetic fence `bh:reproduce` uses. Nothing is
   recorded against a live hive, HQ or the network.
2. **Errors match by type, not message.** The recorded error identity is the exit code plus the
   error's kind. For an unhandled error today that kind is the exception class Python prints in
   `✗ <Type>: <message>` (`cli_root.py`), so ports emit the same kind token. Message text may
   differ. Where an operation has no stable error kind, M2 defines one before the port starts.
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
     module may start the payload.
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
| Compiler cache | sccache wired through the justfile, not `.cargo/config.toml`: `RUSTC_WRAPPER` resolved from `PATH` or `mise which sccache` and empty when absent (a true no-op); `CARGO_INCREMENTAL=0` **only when a wrapper resolved**; a bounded `SCCACHE_CACHE_SIZE`; `SCCACHE_BASEDIRS` set to `justfile_directory()` so every worktree strips its own root and worktrees share hits; a `cache-stats` recipe for the hit rate. sccache pinned in `.mise.toml`. | beadhive-app Justfile lines 16–100; `.mise.toml` (`sccache = "0.17.0"`) |
| Gate placement | cargo runs inside the existing validation-slot flock; slot counts are never raised; impact selection learns `crates/` so a Python-only change pays near-zero Rust cost. | umbrella INVARIANTS (`bh-2y1exo`) |

**First-party sccache.** The justfile wiring is the M1 stopgap. The first-party capability is
tracked by `bh-c5b0t` (worktrees leak build dirs and share no compilation; compiler caching as a
bh plugin) and `bh-n9gkm.7` (sccache setup capability in a first-party plugin package), with
`bh-ftstx` related. When they land, the workspace moves to them.

**What we do not copy.** beadhive-app's Nix path (`flake.nix`, `RUSTFMT_NIGHTLY`) is its own
host setup. Our fleet provisions tools with mise. The pinned-nightly rule carries over; the Nix
mechanics do not, unless the workspace spike finds a host that needs them. cactus-needle-shim is
a single crate with stable `cargo fmt` and no sccache. It is the source only for the toolchain
pin's "kept in step" rule and the `unsafe_code = "deny"` exception.

## GO criteria G1–G9

The decision bead (`bh-4ac0he`) scores each criterion as met, partially met or not met, with
evidence links, and recommends GO or NO-GO to the operator. A split verdict is allowed. The
criteria are copied from `bh-axeruy`'s design without change.

| # | Criterion | Answered by |
|---|---|---|
| G1 | Warm shim overhead ≤ ~20 ms over invoking the Python payload directly (p50, isolated quiet-host perf suite). | `bh-1avl8r` (bootstrapper), scoped by `bh-37jb2y` (command profile) |
| G2 | Exit codes, signals (INT/TERM), stdin passthrough and TTY detection are identical to invoking the payload directly — including under the plugin hooks and bh-mcp stdio. | `bh-1avl8r` |
| G3 | Binaries for linux x86_64 + aarch64 and macOS arm64 + x86_64 build and are attested in CI on a branch dry run, alongside the existing wheel attestation. | `bh-jq2kyn` (release dry run) |
| G4 | An offline install works with the payload embedded. | `bh-1avl8r`, packaged by `bh-jq2kyn` |
| G5 | The workspace with our enforcement (fmt/clippy/deny/tests) fits the gate: added cost per Rust-touching change measured, near-zero for Python-only changes, sccache shared across worktrees with a measured hit rate, inside the validation-slot flock. | `bh-k0z8wb` (workspace and sccache) |
| G6 | Nothing chosen forecloses Windows (recorded, not built). | Every spike, checked against [Decision 2](#decision-2--windows-is-deferred-but-intentional) |
| G7 | A language-neutral plugin boundary exists that today's plugin kernel and the beadlog entry points can move to, with measured per-call cost and a migration path for first-party and third-party plugins. | `bh-jq2d7v` (plugin boundary) |
| G8 | Every runtime Python dependency (root + `packages/` + extras) has a Rust replacement or a written plan; none is a blocking gap without one. ruamel.yaml comment-preserving round-trips and the backfill LLM-judge pieces are tried hands-on, not assumed. | `bh-n0tooh` (dependency inventory) |
| G9 | A behaviour-recording oracle for bh commands is chosen (rust-anything, our own, or a mix) and shown to record and replay at least five catalog commands, including one that mutates a fixture hive, inside the hermetic fence. | `bh-y2pzwq` (rust-anything evaluation) |

Perf targets (G1) are measured in the isolated quiet-host perf suite (`@pytest.mark.perf`,
`BH_PERF_TESTS=1`, per [TEST_PROCESS_POLICY.md](../TEST_PROCESS_POLICY.md)) and never asserted in
unit tests.

## Tooling provenance

Per the drafting rule for this molecule, an external tool named here is either evidenced in one
of our repos or marked as a suggestion that has not been verified.

| Tool | Role in this record | Status |
|---|---|---|
| PyApp | candidate bootstrapper for the pinned payload | **Planner suggestion, unverified.** `bh-1avl8r` compares it with a custom uv bootstrapper. |
| uv | payload environment manager | In use: it is how bh is installed and developed today. Its use *from the shim* is unverified (`bh-1avl8r`). |
| cargo-dist | binary release, installers, Homebrew bottles, attestation | **Planner suggestion, unverified.** `bh-jq2kyn` dry-runs it. |
| maturin `bindings = "bin"` | moving the PyPI name to a binary wheel (M3 decision) | **Planner suggestion, unverified.** Not exercised in M0. |
| cargo-binstall | binary install path for the crates.io crate | **Planner suggestion, unverified.** `bh-jq2kyn` records whether it is worth supporting. |
| rmcp (official Rust MCP SDK) | a Rust `bh-mcp` when its operations are ported | In use in beadhive-app `crates/surface-mcp` (rmcp 3.1.4, stdio and streamable HTTP). **Not verified against bh-mcp's surface.** |
| erkamyaman/rust-anything | recording, replay, drift and front-door tool | **Operator-introduced** (2026-12-01). Evaluated by `bh-y2pzwq`; never run through its `setup` command, which rewrites global agent configs. Its method is adopted in Decision 9 regardless. |
| sccache, cargo-deny, rustfmt nightly, clippy | workspace enforcement | In use in beadhive-app; costs for this repo measured by `bh-k0z8wb`. |

## Consequences

- **The hook path stops paying imports** once the M3 commands are native. Until then nothing gets
  slower than today by more than the G1 overhead, because unrecognised work delegates unchanged.
- **Every native command is held to published artifacts.** The catalog, the wire schemas, the
  envelope and the recorded corpus already exist or are mechanically generated, so a review asks
  "does it replay" rather than "does it look right".
- **Two languages in the gate until M5.** The Rust half adds a toolchain, a lint policy and a
  cache to every host. G5 is how we find out what that costs; the slot flock is unchanged.
- **Release gets a second artifact family** (binaries next to the wheel), attested in lockstep.
  `bh release preview` is pyproject-specific today (`bh-g4ac8`), which M1 must account for.
- **Drift is a release blocker by design.** A Python-only fix to a natively-owned operation needs
  its Rust port in the same release, or an audited switch back to Python.
- **Rollback stays cheap through M3:** the PyPI name is unchanged and `BH_NATIVE=0` exists.

## Open questions for the operator

None open. The four questions in the first draft were answered by the operator on 2026-12-01 and
are folded into the decisions they amend: privileged operations always delegate at first
([Decision 5](#decision-5--delegation-eligibility-comes-from-the-catalog)); the debug-only
developer override ([Decision 6](#decision-6--lockstep-versions-package-and-wire)); the
invocation counter from M3 and the checked-in audit log
([Decision 9](#decision-9--migration-rules-adopted-from-rust-anything), rules 5 and 8).

## Amendments

None yet. The decision bead `bh-4ac0he` records its verdict here: ACCEPTED with the chosen tools
and any amendments the evidence forced, or REJECTED with the operator-reviewed gap-closing route.
