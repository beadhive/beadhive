# Spike `bh-y2pzwq` — rust-anything's whole-app flow (record, replay, drift, front door) on bh

**Bead:** `bh-y2pzwq` · **Seat:** `dev/rust-oracle` · **Type:** research-only (scripts and small
fixture samples under `docs/spikes/scripts/bh-y2pzwq/`; no product code)
**Feeds decision on:** `bh-4ac0he` (GO/NO-GO on the Rust front end, criterion **G9**); the ADR
`docs/design/rust-front-end-python-payload-adr.md`, Decision 9 (the eight migration rules) and
Decisions 3 to 6 (the shim the front door is compared with).

## Question

G9 asks for "a behaviour-recording oracle for bh commands, chosen (rust-anything, our own, or a
mix) and shown to record and replay at least five catalog commands, including one that mutates a
fixture hive, inside the hermetic fence". The operator introduced `erkamyaman/rust-anything` on
2026-12-01, and the ADR adopted its method as rules. This spike evaluates the **tool** on bh:

1. Do `app record` and `app replay` work on bh commands, read and mutating, in a fixture hive
   inside `scripts/hermetic.sh`?
2. Does `app drift` catch a change between two bh versions?
3. Can its effect stand-ins (`--effects http,smtp`, `--db-reset`, `--db-dump`) cover bh's side
   effects (bd and git subprocesses, Dolt over MySQL, HQ over HTTP), and what would we add?
4. How does its `app front-door` scaffold compare with the catalog-driven shim of ADR
   Decisions 3 to 6 and the `bh-1avl8r` prototype?
5. How do its gate checks compare with Decision 9, rule 7 (and the other rules)?

The answer is one of three verdicts: **adopt** it as the recording and replay tool, **borrow** its
formats and gate checks into our own oracle, or **ideas only**. It also names the oracle M2 and
M3 should use.

Not asked: whether the Decision 9 rules hold. The operator adopted them whatever this verdict is.

## Method

Everything is reproducible from `docs/spikes/scripts/bh-y2pzwq/`. The tool, its build, the bh
environments, the fixture hive and the raw recordings live under `work/` in that folder, which is
never committed. Small fixture-only samples are packed into `samples/` by `pack_samples.py`.

**The tool, pinned.** rust-anything **5.1.0** from crates.io (`MIT OR Apache-2.0`, published
2026-11-30, the latest), git rev `b854acf3185dbcd1c6d1077c95d983da58de7541` per the crate's
`.cargo_vcs_info.json`. The `.crate` file's sha256,
`ccb5582cbc33fefaaf383d2bf7dc64f2c27d2aa79d161b3e7bc216bbd68f2fdd`, matches the crates.io
index. Its sources were fetched with `cargo fetch --locked` into a private `CARGO_HOME`. A fetch
runs no third-party code. It was then built with Rust 1.97.1 by
`cargo build --release --locked --offline -j 4` **inside a bubblewrap fence**
(`build_fenced.py`). That fence has the same shape as `scripts/hermetic.sh`, plus a read-only
bind of the toolchain. The build took 2 min 59 s. The binary's sha256 is
`8791ed5174ca1b00f9f329088ed1f0688c5f4268c306d0ff60310d470a8c7646`. It sat at
`work/tool/bin/rust-anything`, never on `PATH`. **`rust-anything setup` was never run.** Neither
was `mcp`, `doctor` or any other command that registers the tool or its skill anywhere.

Its documentation at that rev was read as data before running anything: `README.md`,
`DECISIONS.md`, `docs/STATUS.md`, `docs/whole-apps.md` and `--help` for `app` and `app drift`.
The crate also ships a `CLAUDE.md`, a `.mcp.json` and agent skills. None of them was loaded.

**The fence.** Every rust-anything run, and every bh run against the fixture, went through
`scripts/hermetic.sh`. Every recording, replay, drift and control also ran with a scrubbed
environment:
`env -i HOME=… PATH=~/.nix-profile/bin:/usr/bin:/bin LANG=C.UTF-8 scripts/hermetic.sh …`.
`printenv BH_HERMETIC_FENCE` prints `1` inside the fence, and `curl https://pypi.org` fails
inside it. `fixture.py` and `ra_eval.py` also refuse to start unless PID 1 is `bwrap`, because
rust-anything clears the environment of every case it runs. With `env -i`, the fence's writable
checkout resolves to the physical `/data/…` path, so the recorded paths use that form. The only
bh calls outside the fence were this bead's own `bh work` lifecycle verbs, and one
`bin/bh --version` per freshly installed venv as an install check. Neither touches a fixture.

**The fixture hive** (`fixture.py`). It copies the shape `tests/harness/hive.py` builds for the
integration suite:

- a main clone at `$GIT_WORKSPACE/github/fixorg/fixhive` with a fixed identity and commit date;
- a managed-repo entry for it in `$BH_CONFIG`, at config `schema_version: 1`;
- a minted `host.yaml` under `$BH_HOME`;
- `BH_SKIP_SETUP_CHECK=1`, as `tests/stateful_fixtures.py` sets it;
- four beads (an epic, two tasks with a dependency and a label, a bug).

bd 1.3.4 initialises in shared-server mode. A plain `bd init` produced a store bd could not open,
so the fixture mints the store the way `hub.ensure_store` does
(`bd init --shared-server` plus `dolt.shared-server=true`). Its server is isolated the way
`_sandbox_shared_server` isolates the suite's: a private `$BEADS_SHARED_SERVER_DIR`, and a
`dolt sql-server` on loopback **inside the fence's own network namespace**. That server dies with
the fence's PID namespace, so it is never the factory's server.

The fixture is built at its live path and snapshotted, because the server's config holds
absolute paths. `fixture.py reset` stops the server, restores the snapshot and runs
`bd dolt start`, detached from every pipe; bh's own bd calls do not auto-start a server.
`fixture.py dump` prints what a case changed, with volatile fields (timestamps, leases, revision)
dropped:

- the beads (`bd list --all --json`);
- the host config file;
- the git branches;
- the worktree count.

**bh under test.** bh 0.42.5 (installed today) and 0.42.4, each installed from PyPI into its own
venv (`uv pip install`, wheels only; no package code runs at install). The M0 container's source
is this worktree's editable `.venv`. `fixture.py bh …` is the recorded command. It runs whichever
environment `work/original.txt` (or `BHY2_BH`) names, with a scrubbed environment pointing at the
live fixture.

**The cases** (`ra_eval.py`, `--inputs`):

| Case | argv | Catalog op (wire 2.38.0) |
|---|---|---|
| `version` | `--version` | root callback (not a catalog op) |
| `issue-json` | `work issue fx-u08 --json` | `work.issue`, read-resource / unprivileged-read |
| `issue-missing-json` | `work issue fx-nope --json` (an error case) | `work.issue` |
| `list-json` | `work list --json` | `work.list`, read-resource |
| `ready-json` | `work ready --json` | `work.ready`, read-resource |
| `brief` | `work brief fx-u08` | `work.brief`, read-resource |
| `config-get` | `config get providers` | `config.get`, read-resource |
| `hive-context-hook-json` | `hive context --hook-json` | `hive.context`, action / ordinary-mutation |
| `claim` (**mutates**) | `work claim fx-4ho --as dev/fixture` | `work.claim`, action / ordinary-mutation |
| `config-set` (**mutates**) | `config set work.max_commits 7` | `config.set`, action / ordinary-mutation |

The read cases are the M3 lookup set `bh-37jb2y` recommends. `claim` is the high-risk mutation
`bh-37jb2y` says to keep delegating: it changes bead state and git, and provisions a worktree.

The recording command was:

```text
app record work/app --inputs … --name bh --no-traps --normalize timestamps --timeout 180
  --db-reset 'python3 fixture.py reset' --db-dump 'python3 fixture.py dump' -- python3 fixture.py bh
```

A second recording kept the semantic traps (`record-traps`). Then came:

- replays against three builds: the original 0.42.5, 0.42.4 and the M0 container source;
- a drift run;
- the front door, scaffolded with `--no-check` into a scratch copy of the app folder, never this
  repository. Its one dependency (clap 4.6.10) was fetched outside the fence, then built inside
  `build_fenced.py`;
- two probes of the tool's own Linux sandbox;
- four negative controls (`controls.py`).

`pack_samples.py` writes `samples/results.json`, the exit code and counts of every step.

**Host.** Shared factory host, 32 CPUs, load average about 1 to 5 during the runs. Another
developer's spike was active, so no timing here is a benchmark.

## Evidence

### 1. Record and replay, ten catalog commands (G9)

| Case | Recorded (exit) | Replay: original 0.42.5 | Replay: M0 container | Replay: 0.42.4 | Replay: front door | Replay: canned "port" |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| `version` | 0 | pass | pass | **fail** (`0.42.4`) | pass | pass |
| `issue-json` | 0 | pass | pass | pass | pass | pass |
| `issue-missing-json` | 1 | pass | pass | pass | pass | pass |
| `list-json` | 0 | pass | pass | pass | pass | pass |
| `ready-json` | 0 | pass | pass | pass | pass | pass |
| `brief` | 0 | pass | pass | pass | pass | pass |
| `config-get` | 0 | pass | pass | pass | pass | pass |
| `hive-context-hook-json` | 0 | pass | pass | pass | pass | pass |
| `claim` | 0 | pass | pass | pass | pass | **fail** (effects) |
| `config-set` | 0 | pass | pass | pass | pass | **fail** (effects) |
| **Total** | 10 recorded | **10/10** | **10/10** | 9/10 | **10/10, fallback 100%** | 8/10 |

- **G9 is met mechanically.** Ten catalog commands were recorded and replayed at 100% inside
  the fence, against a fixture hive. Two of them mutate it: `claim` changes the bead's status and
  assignee, adds a branch and adds a worktree, and `config-set` rewrites the config file. Each
  case runs twice when recorded. The `.effects` file holds the fixture dump taken after the run
  (sample: `samples/recorded-cases.md`).
- **The effects are what make the mutating cases bite.** The canned "port" prints every
  recorded stdout, stderr and exit code and touches nothing. It passes all eight read cases and
  fails exactly `claim` and `config-set`, both on the `effects` field.
- **The first recording did not replay.** Without a normalizer, the two recording runs fell in
  the same minute. Only the seconds of a JSON log line's timestamp became a `[..]` wildcard
  (`"2026-12-01T07:04:[..]"`), and a replay a minute later failed 9/10. `--normalize timestamps`
  fixed it.
- **Wildcards from the two-runs rule are not enough on their own.** Anything that varies more
  slowly than one recording needs a named normalizer. Examples are timestamps, lease expiries and
  ids minted per run. Our dump had to drop them for the same reason.
- **Cost.** A run of one case cost about 4 to 6 s: bh 0.42.5 starts in about 3.3 to 4 s inside
  the fence, plus the reset (0.6 s) and the dump. `--db-reset` makes cases run one at a time. The
  10-case recording took 92 s, a replay about 45 s.

  The traps recording generated 148 extra cases from the ten bases and took 24 min 24 s for
  316 runs (section 7). A corpus over the 83 read-resource operations would take minutes per
  replay in serial. The two-runs rule doubles recording time.

### 2. Drift across two bh versions

The drift folder was recorded with **0.42.4** as the original (10 cases, no noise). Then the
original was switched to **0.42.5**, while 0.42.4 stayed as the build: a release had happened and
the port had not followed it. `app drift` exited 1 with `drifted: true`, 9 of 10 original cases
matching, the build at 10 of 10, and one changed case:

```text
### version (original changed, port still old)
at stdout, line 1, column 6, char 5: expected "0.42.⟨4⟩", got "0.42.⟨5⟩"
```

This is exactly the release refusal Decision 9 rule 6 asks for: "a Python change has not been
followed by its Rust port". Across the seven commits from 0.42.4 to 0.42.5, the version string
is the only drift these ten commands show. The M0 container's source replays 10/10 against the
0.42.5 recording, so the spike merges since 0.42.5 changed none of them.

Two limits:

- **Example discovery.** `app drift` and `app record` also turn the `$ bh …` lines in the
  repository's Markdown and shell files into cases. Here the app folder was empty, so that found
  nothing. Pointed at this repository, it would run every documented `$ bh …` line against the
  fixture: 19 lines in 2 files today, mostly mutating `bh bd` passthroughs (`bd delete`,
  `bd create`, `bd forget`) and `work triage`. It would also report every unrecorded doc line as
  drift, and exit 1. We would have to turn this off; there is no flag, only an empty folder.
- **Drift needs a recorded corpus per release,** run serially, at the cost measured in
  section 1.

### 3. Side effects: what the stand-ins cover

| bh side effect | rust-anything stand-in | Result here | What we would add |
|---|---|---|---|
| **bd subprocess → bead state in Dolt** | `--db-reset` / `--db-dump`: shell commands run before and after each case. Despite the sqlite example, they are generic | **Works with our scripts.** `fixture.py reset` and `dump` did all the work: a private shared server, snapshot restore, a bd dump with volatile fields dropped. | A first-party dumper per effect domain (beads, deps, labels, comments, gates; Dolt commit count; `bd history` if rule 1 needs it), kept in-repo next to `tests/harness`. |
| **git subprocess → refs, worktrees, config** | Files the case writes **in its own working directory**, compared byte for byte (`--fresh` copies a tree in per case) | **Not usable as is.** bh writes under `$GIT_WORKSPACE`, `$BH_WORKTREES` and `$BH_HOME`. Those paths are absolute, and the Dolt server's config pins them, so the fixture cannot be relocated into `--fresh`. A byte-for-byte compare of a Dolt store or `.git` would be noise anyway. We dumped branches and worktrees instead. | A git dumper (refs, worktree list, the per-worktree identity config `claim` stamps, signature status). |
| **Dolt over MySQL** (the shared `dolt sql-server`) | None. `--db-dump` is state after the case; there is no SQL capture | State-based comparison through bd was enough for `claim`. The server needs lifecycle handling: it outlives the case, so reset stops and starts it. | Reuse `tests/harness/world.py`'s isolation (private server dir, reaping). Optionally a Dolt `dolt_log` / diff dump for "which tables changed". |
| **HQ over HTTP** | `--effects http`: a local sink set as `HTTP_PROXY`/`HTTPS_PROXY`, answering `200 {}` or canned `--effect-response` bodies; HTTPS is refused as `CONNECT` | **Cannot see bh's HQ traffic.** bh's HQ and frame clients set `trust_env=False` (`hq_service_adapter.py`, `frame_bridge_*`, `daemon_supervisor.py`), so proxy variables are ignored. Only non-HQ callers (the PyPI release-catalog import, the activity publisher, model routing) would honour the proxy. The HQ route is a Unix socket or an mTLS URL. HQ responses are **signature-verified** (`ServiceResponseVerifier`), so a canned `200 {}` fails verification. Not exercised: no HQ in the fixture. | The in-repo fakes: `tests/harness/fake_hq_service.py` (HQ) and `beads_service_fake.py` (`bd serve`), extended to log requests as effects, with a fixture operator key so their answers verify. HQ-writing ops always delegate (Decision 5), so this matters for the drift corpus, not for ports. |
| **SMTP** | `--effects smtp` | Not applicable: bh sends no mail. | — |
| **Files bh writes in its cwd** | `.out/` capture | Nothing observed: bh writes outside the cwd. | — |

The tool's effect *format* is still worth keeping: one `.effects` text per case, in order,
compared like stdout with the same wildcards and normalizers. The *stand-ins* are web-app
stand-ins. bh's effects are subprocess and store effects, which the tool can only reach through
two shell hooks we write ourselves.

### 4. Front door: rust-anything's scaffold against the catalog-driven shim

`app front-door --no-check` on a scratch copy wrote 206 lines of Rust plus a `Cargo.toml`
(`samples/front-door-scaffold.md`):

- `src/cli.rs`, a clap parser with the three recorded top-level commands (`config`, `hive`,
  `work`) and the flags seen in the cases (`--as`, `--json`, `--hook-json`);
- `src/original.rs`, which runs the recorded command with spawn-and-wait;
- an empty `units::dispatch`.

Built (clap 4.6.10, 9.8 s, a 1.0 MB binary) and replayed, it passes 10/10 at a 100% fallback
rate, as its documentation says.

| | rust-anything front door | ADR shim (Decisions 3 to 6) and the `bh-1avl8r` prototype |
|---|---|---|
| **Where the command tree comes from** | The recorded cases: 3 commands and 3 flags, from 10 cases | The published operation catalog (296 ops at wire 2.38.0), compiled in and validated at build time (Decision 3) |
| **What "recognised" means** | `try_get_matches_from` on a permissive parser (trailing var-args), then a unit's glue may answer or decline | The whole argv parses against one operation, that operation is native-owned, every flag is implemented, and no help, `--` or completion token is present (Decision 4) |
| **Eligibility** | None: any command can be wired | Per op from catalog `kind`/`privilege`/`constraints`. `hq_write`, `interactive`, `secret_material` and `privileged` always delegate; the build refuses otherwise (Decision 5) |
| **Delegation mechanics** | `Command::status()` spawn-and-wait. A child's fatal signal becomes exit `128+n`, not re-raised. No signal forwarding | Unix `exec` by default. The spawn path forwards INT/TERM/HUP/QUIT with `sigaction` and re-raises the child's fatal signal (G2, `bh-1avl8r`) |
| **The payload** | `RUN` is the recorded command line, hard-coded, with absolute paths (`/usr/bin/python3 …/fixture.py bh` here), and `ROOT` comes from `CARGO_MANIFEST_DIR`: not relocatable | A pinned payload installed by uv into a per-version directory, with a `.bh-stamp` and four lockstep refusals (Decision 6) |
| **Kill switch** | `RUST_ANYTHING_UNIT_<NAME>=original`, per unit | `BH_NATIVE=0`, global, also used by the drift run (Decision 4) |
| **Fallback counting** | Appends the full argv to `$RUST_ANYTHING_FALLBACK_LOG`, so arguments, possibly secret, land in a file | A local per-operation counter, configurable, on from M3 (rule 5). The argv need not be kept |
| **Build policy** | `clap = "4"`, no lockfile, no lints, edition 2024, own `[workspace]` | Cargo workspace with the toolchain pin, workspace lints, cargo-deny and sccache (Decision 10) |

The scaffold proves the idea of a Rust entry point that falls back to the original. Nothing in
it is reusable for us, because our shim's contract is the catalog, not the recording. Its
replay-measured fallback rate is the one piece worth copying: the M3 KPI should be read from the
same corpus replay, per case and per operation.

### 5. Gate checks against Decision 9

rust-anything's `gate` (and `selftest`) work on a **unit crate** made by `bridge`: a PyO3 module
for one Python function. A bh port is a native command in the shim, not a PyO3 unit, so the unit
gate cannot be pointed at it. Below, the whole-app layer was tested by the controls, and the
unit gate was read in `src/gate.rs`.

| Rule | What rust-anything does | Evidence here | Fit |
|---|---|---|---|
| **1** Done = 100% replay incl. effects | `app replay` with `.effects`, exits non-zero on any mismatch | 10/10; canned port 8/10 (effects caught it) | **Yes**, with our dumpers |
| **2** Errors by type, not message | Unit `diff` compares the error *class* only (DECISIONS L7). **`app replay` compares stderr byte for byte** | `issue-missing-json`'s stderr is bd's prose (`Issue fx-nope not found …`), stdout is bd's JSON error envelope; there is no `✗ <Type>:` kind token on this path | **No** at app level: we need an error-kind extractor per case |
| **3** Loosening needs a flag on the verdict's first line | DECISIONS L17 says so for units. At app level the verdict is `Passed: 10/10 … Every case matches.` with the `timestamps` normalizer **not mentioned**. Deleting a case's digest "accepts an edit" with **no trace** | `edit-accept` control: hand-edited answer, digest deleted, replay **passes, exit 0, no flag** | **No** at app level |
| **4** A check that cannot run fails | `app replay` on a folder with no cases exits 2 (DECISIONS L16) | Exit 2 on an empty and on a missing case set | **Yes**, but see section 6: the tool's own sandbox **recorded** a sandbox-caused failure as the behaviour, exit 0 |
| **5** Fallback share as KPI | Front door fallback log; replay reports the rate | 100% fallback reported | Idea only (counter shape differs) |
| **6** Drift every release | `app drift` | Caught 0.42.4 → 0.42.5 (section 2) | **Yes** as a mechanism |
| **7a** Hard-coded recorded answers | Unit gate `literals`: three or more recorded values in the port's sources fail; one or two are only named; `// recorded-literal: <reason>` excuses a constant. **No literal scan of `rust/app` glue** at app level or in `lift` | Canned port passes every read case on replay | Idea to borrow; must target our native-command sources and the wire-schema payloads |
| **7b** Deleted or weakened tests | Unit gate `tests` (counts of tests and assertions against the last passing gate) and `recording` ("the recording shrank") | `drop` control: one case deleted (files and both JSON entries), replay **9/9, exit 0** | **No** at app level; idea to borrow (case-count baseline per op) |
| **7c** Recording edited outside `record` | `rust-anything.cases.json` holds a digest per case | `edit` control **fails** ("files differ from what `app record` wrote (edited by hand?)"); `edit-accept` **passes** silently | Half: digest yes, the documented bypass no |
| **7d** Shelling out to Python | Unit gate `spawns` (regex over port sources, `// SPAWNS:` mark only if the original spawns) and `runtime`; `app lift` blocks a process that runs the original's interpreter | Not exercised (no port) | Shape differs: a bh port **must** spawn `bd` and `git`. We need an allow-list (bd, git yes; the payload interpreter only from the shim's delegation module), not a spawn ban |
| **8** Every switch audited | `rust/audit.jsonl`, append-only, for enable/disable/wire/lift/gate, with time, version, commit | Not exercised | Idea; ours adds bead, corpus verdict and approver, checked in beside the ownership table |

### 6. The tool's own Linux sandbox

`docs/STATUS.md` says the Linux bubblewrap path of `--sandbox` "is written but not run yet". Run
nested inside our fence, **it runs**: `app record --sandbox` of `--version` recorded `0.42.5`,
and the case saw `bwrap` as PID 1. It does not fit bh:

- **No loopback.** It uses `--unshare-net` and a read-only root. `work list --json` under
  `--sandbox` could not reach the fixture's Dolt server and could not take bd's gate lock
  (`read-only file system`).
- **The failure became the recording.** The case was recorded as exit 1 with `Dolt server
  unreachable`, and `app record` exited **0**. A sandbox that breaks the app produces a green
  recording of the breakage. That is the kind of silent pass rule 4 exists to prevent.
- **No `--db-dump` or effects.** Combining `--sandbox` with `--db-dump` is refused on Linux
  ("no loopback is shared with rust-anything"). Our dumps run through that path.

`scripts/hermetic.sh` around the whole tool is the right fence for us. The tool's own fence is
the wrong shape for a program whose state lives in a local server.

### 7. Semantic traps

With traps on, `app record` derived **148 trap cases** from the ten bases. Its cap is 300. Every
positional word except the first was swapped for non-ASCII, emoji, empty and NBSP strings, or for
integer edge values. That made 158 cases and 316 runs in 24 min 24 s, about 4.6 s per run, with
no unstable case and no timeout. The exit codes were 24 × `0`, 51 × `1` and 83 × `2`.

- **Most traps test the parser, not bh.** The 83 exit-2 cases are usage errors from swapping a
  subcommand word (`work 'héllo wörld' --json`). For a front door they are useful: such argv must
  delegate (Decision 4). For drift they are slow noise.
- **17 cases changed the fixture:**
  - the 2 base mutations;
  - 10 `work claim fx-4ho --as <trap>`;
  - 5 `config set work.max_commits <integer edge>`.
- **Two behaviours worth a look, not verified as bugs here:**
  - `work claim --as` accepts any string as the actor: `héllo wörld`, emoji, NBSP and `İstanbul`
    are stamped as the assignee. An empty `--as` falls through to the git identity
    (`Fixture Human`).
  - `config set work.max_commits` stores `18446744073709551616` (2⁶⁴) with no range check.

The trap generator is a cheap source of edge cases. Our oracle should borrow it per catalog
parameter type rather than per argv position, so it does not spend most of its runs on usage
errors.

### 8. The tool as a dependency

- **Velocity.** 21 published versions in 14 days, from 1.2.0 on 2026-11-17 to 5.1.0 on
  2026-11-30, with four major-version bumps. The licence changed from `MIT` to
  `MIT OR Apache-2.0` at 5.0.1. There is one maintainer. The 5.0.0 anti-cheat checks have "not
  yet [been] run on a real port" (STATUS). The Python whole-app path is Tested, not Verified.
  Python ports are Verified on one function, `colorsys`.
- **Footprint.** The binary links tree-sitter grammars for eleven languages and the oxc
  TypeScript parser. Its build runs C compilers for those grammars, so we built it fenced. The
  recording format is stable-looking (`rust-anything/app-cases@1`, `rust-anything-cases/1`) but
  versioned by the tool, not by us.
- **Unsafe defaults for agents.** The README's quick start tells an agent to install it and run
  `setup`, which rewrites global agent configs (`~/.claude.json` and others). `app record`
  harvests and runs every `$ <name> …` line in the repository's docs. We avoided both. Any
  adoption would need a wrapper that forbids them.
- **No outbound network code found** in `src/`. Its sockets are the local effect sinks, the
  front-door proxy and loopback probes, and `doctor` only prints install hints. The fence made
  this moot for our runs anyway.

## Verdict — **borrow its formats and gate checks into our own oracle**

rust-anything **did** record and replay ten bh catalog commands at 100% inside the fence,
including two that mutate a fixture hive. Its drift run caught a release change. It earned the
G9 evidence. It is still not the tool to adopt, for four reasons:

1. **It knows nothing about bh's effects.** Every bh effect was observed through two shell hooks
   we wrote: the fixture, a private Dolt server, reset and dump. Those are the substance of the
   oracle. The tool contributed the case format, the two-runs noise rule, normalizers, digests and
   reports.
2. **It does not meet Decision 9 at the whole-app layer, where bh lives.** Its anti-cheat and
   flag-printing rules (L7, L14, L16, L17, L19) are implemented for PyO3/napi unit crates. At app
   level:
   - errors compare byte for byte (rule 2);
   - normalizers and accepted edits leave no trace on the verdict (rule 3);
   - a dropped case and a canned read answer pass (rule 7);
   - its sandbox records a breakage as green (rule 4).
3. **Its front door is the opposite of our contract.** It is built from recordings, permissive
   in what it recognises, spawn-and-wait, and hard-codes the original. Ours is catalog-compiled,
   recognise-or-delegate, exec with a version stamp.
4. **It is a fast-moving single-maintainer dependency** whose agent-facing defaults (`setup`,
   example harvesting) must be fenced off. Our gate would depend on a recording format versioned
   by someone else.

"Ideas only" would undersell it. The case layout, the two-runs wildcard rule, the effects file,
the per-case digests, the redacted replay report and drift report, and the unit gate's literal,
test-count, shrink and spawn checks are concrete designs. They worked on bh here, or they map
directly onto rule 7.

## Recommendation

**M2/M3 oracle: our own, in this repository, as a Python harness over `tests/harness`, run
inside `scripts/hermetic.sh`.** It records the corpus from the Python payload and replays it
against `BH_NATIVE=0` and the native shim alike. Borrow from rust-anything:

1. **The case format.** Keep trycmd-compatible files per case: `<case>.toml` (argv, exit code),
   `.stdout`, `.stderr`, `.effects`. Keep them in a folder per catalog operation, so M3's Rust
   tests can run the same cases with `trycmd` and the corpus stays readable in review. Keep a
   `cases.json` with a digest per case and the wildcard fields. Add the **catalog op name, the
   wire release and the payload version** to each case. Validate every `--json` stdout against
   the op's wire schema at record time.
2. **The two-runs rule plus named normalizers,** saved with the corpus and **printed on the
   verdict's first line** (rule 3). Seed the normalizers we already know: timestamps, leases,
   revision hashes, worktree paths.
3. **Effect dumpers, first-party.** Beads (with deps, labels, gates), git (refs, worktrees,
   per-worktree identity config), config layers, and the HQ and `bd serve` fakes' request logs.
   Reuse `tests/harness/hive.py`, `world.py` and the shared-server isolation. Do not write a
   fixture builder outside `tests/harness`, as this spike had to.
4. **Errors by kind** (rule 2). Record exit code plus an extracted kind: the `✗ <Type>:` token,
   or a defined kind for bd-passthrough errors such as `work issue`'s missing id. Compare stderr
   prose only where a case opts in.
5. **Gate checks, re-aimed at our layout** (rule 7):
   - a literal scan of native-command sources against recorded stdout values;
   - a per-op case-count baseline that refuses shrinkage without a printed flag;
   - digests that refuse hand edits, with **no silent bypass**;
   - a spawn allow-list: `bd` and `git` anywhere, the payload interpreter only in the shim's
     delegation module.
6. **Drift on every release** (rule 6), as `app drift` did here. Replay the corpus against the
   release's Python payload and its native shim. Fail on "original changed, port still old".
   Run it per operation, so it parallelises once each case owns its own fixture copy instead of
   one shared reset.
7. **Keep rust-anything as an optional cross-check only.** If our files stay trycmd-compatible,
   pinned rust-anything 5.1.0 can replay them (`app replay --build`) as an independent second
   opinion. That is never a gate dependency, and never `setup`.

Ask the plugin-boundary work (`bh-jq2d7v`) to have the same oracle record plugin-protocol
exchanges, since its switch criterion is also "the corpus replays at 100%".

### Open questions (not settled by this spike)

- **Corpus runtime.** At about 4 to 6 s per run serially, a corpus over 83 read operations with
  a few cases each is tens of minutes. The oracle needs per-case fixture copies (no shared reset)
  and a parallel runner inside the validation-slot flock. The native side will be far faster,
  so replay cost is dominated by the Python reference.
- **What "effects" rule 1 includes for HQ.** The fakes would have to sign responses with a
  fixture operator key for bh's verifier to accept them. Is that in scope for M2, or does the
  corpus exclude HQ-touching ops until M4?
- **Error kinds for bd-passthrough failures.** `work issue` reports bd's JSON envelope and prose,
  not a bh exception class. M2 must define a kind for these before a port starts (rule 2 already
  says so).
- **Docs examples.** Whether to harvest `$ bh …` lines from docs as cases at all. They are a good
  drift signal for the docs, but most of today's are mutating (`bh bd delete`, `bh bd create`).
- **Two behaviours the traps surfaced** (section 7). `work claim --as` accepts any string as the
  actor, and `config set work.max_commits` has no upper bound. Whether either is a bug worth a
  bead is the dispatcher's call; this spike did not verify them against the intended contract.
- **bd's metrics default.** bd 1.3.4 has anonymous usage metrics on by default
  (`~/.config/bd/config.yaml`). Inside the fence they cannot leave. The fixture sets
  `BD_DISABLE_METRICS=1`. Does the suite need the same?
