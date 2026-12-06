# Spike `bh-37jb2y` — which `bh` commands do hooks, MCP and seats actually call, and what do they cost?

**Bead:** `bh-37jb2y` · **Seat:** `dev/rust-profile` · **Type:** research-only (no product code)
**Feeds decision on:** M3 scope of the Rust front end (`bh-axeruy` GO criteria; draft ADR
`rust-front-end-python-payload-adr.md`, Decisions 4-6)

## Question

Which `bh` invocations dominate real use over the last 14 days (plugin hooks, bh MCP tools,
seats and the operator session), what does each cost in wall time, and which of them can a
native (Rust) front end own in M3 without having to delegate to the Python payload?

Not asked: whether Rust is the right language (Decision 1), or whether the shim meets G1.

## Method

Everything is reproducible from `docs/spikes/scripts/bh-37jb2y/` (results of the run below in
`results/`).

1. **Invocation counts** — `count_invocations.py` streams every Claude Code transcript
   (`*.jsonl`, main sessions and `subagents/`) under `/data/bees/agents/claude/projects` (the
   same tree as `~/.claude/projects`), modified in the window **2026-11-17 01:43Z to 2026-12-01
   01:43Z (14 days)**. It keeps assistant `tool_use` blocks whose timestamp is in the window,
   de-duplicates by tool-use id, tokenises each `Bash` command with a quote-aware shell lexer
   (heredoc bodies stripped), and counts each simple command whose program is `bh` (after
   `cd`/`;`/`&&`/`|`/`$(...)`, env assignments, and global `-r/--hive/-a/--all`). Key =
   `bh <group> <verb>`, or `bh bd <bd-verb>` for the passthrough. MCP calls are tool names
   matching `mcp__(plugin_bh_)?bh__*`. Corpus: 257 files, 18 main sessions started in the
   window plus 230 subagent transcripts, 18,511 tool calls, 14,652 `Bash` calls.
2. **Observed durations** — the same script pairs each single-`bh`-command `Bash` call with its
   `tool_result` timestamp (995 pairs). This is an upper bound: it includes harness latency and,
   for mutating verbs, the verb's real work (git, `bd`, dolt, gates, the validation run).
3. **Quiet-host timings** — `time_commands.py` runs 17 read-only commands, 1 warm-up plus 11
   timed runs each, installed `bh` 0.42.5 (uv tool venv, Python 3.x), cwd in the main clone.
   Load average 2.1-2.4 throughout (below the ~4 threshold; the factory is never idle, so this is
   "quiet enough", not idle). Mutating verbs are **not** executed; the verb floor is
   `bh work claim --help`.
4. **Import cost** — `import_cost.py` (`python -X importtime`) on `bh --version` and
   `bh work issue`.
5. **Ranking** — `rank.py` joins 1-3: cost = count x p50 (measured `M` where we have it,
   else transcript-observed `T`, else floor `F`); native saving = count x (p50 - native cost),
   native cost for a read-only op being a direct `bd` call (0.30 s) plus a 0.02 s shim.

**Hooks and journals.** Hook `bh` calls come from reading the plugin scripts (hook runs are not
`tool_use` blocks, so they are absent from transcripts); hook script runtimes were timed
directly. **Run journals / telemetry: none usable.** `~/.beadhive/dispatch/*.jsonl` holds only
test fixtures (`{"event":"seat_spawned","bead":"bh-1"}`), `~/.beadhive/logs/` has a single
conformance log, `~/.beadhive/run/host-daemon/` has activity sqlite for the daemon only, and
`~/.beadhive/retros/*/events.jsonl` is derived from the same transcripts. Transcripts are the
only per-invocation source.

**Limits.** Counts are a lower bound of fleet use: one host, one operator, 18 sessions; seat
`bh` calls made outside Claude Code (Codex, daemon-spawned processes) are not visible. Shell
parsing is lexical (a `bh` inside a variable or `xargs` is missed). `bh --version` reads 4.24 s
in transcripts but 0.11 s here, so transcript durations of cheap commands carry large harness
overhead and are not used where a measurement exists.

## Evidence

### 1. What hooks and MCP actually call

The plugin (`hooks.json`, identical in the repo and the 0.9.0 cache) runs five scripts:

| Event / matcher | Script | `bh` calls | Cost |
|---|---|---|---|
| SessionStart | `bh-preflight.sh` | `bh --version` (once) | 0.15 s p50 (0.11 s is `bh`) |
| SessionStart | `hive-context.sh` | `bh hive context --hook-json` (once) | **4.30 s** p50 |
| PreToolUse `Bash` | `bd-steer.sh` | `bh config get integrations.bv.enabled`, only if the command is `bd ready/list/...` **and** `bv` is installed (`bv` is not installed here: 0 calls) | 0.016 s (shell+jq only) |
| PreToolUse `Bash` + `mcp__(plugin_bh_)?bh__.*` | `approve-readonly.sh` | none (pure shell + `jq`, reads the preflight sentinel) | 0.045 s |

So hooks add **2 `bh` processes per session start** (about 4.5 s, 18 sessions = about 80 s in the window)
and no `bh` process per tool call. The per-call hook tax is the two shell scripts: 14,652 `Bash`
calls x 61 ms = **14.9 min** over the window, which is process-spawn cost of bash+jq, not `bh`
and not something M3 changes. `hive context` is the only hook command on the critical path of
every session, and it is catalog operation `hive.context` (`ordinary-mutation`, no constraints).

MCP: **7** calls in the window, all `bd_create` (the catalog's one explicit MCP exception that
maps to the opaque `bd` action). The MCP server is a long-lived process, so tool calls do not
pay interpreter startup; its own startup was not measured. MCP is not a driver of M3 scope.

### 2. Where one `bh` invocation spends its time (installed 0.42.5)

| Probe | p50 | p95 |
|---|--:|--:|
| `python -c pass` (interpreter floor) | 21 ms | 25 ms |
| `bd show <id>` called directly (downstream tracker) | 298 ms | 336 ms |
| `bh --version` (already a lightweight entrypoint) | 109 ms | 133 ms |
| `bh --help` | 4,212 ms | 4,742 ms |
| `bh work claim --help` (verb floor: full tree imported, nothing run) | 4,019 ms | 4,363 ms |
| `bh bd show` / `bh bd comments` (existing `cli_fastpath` bd path) | 2,802 / 2,775 ms | 3,311 / 3,204 ms |
| `bh bd list --limit 5` | 3,161 ms | 3,486 ms |
| `bh config get` | 4,181 ms | 4,698 ms |
| `bh worktree path --bead` | 3,945 ms | 4,749 ms |
| `bh hive context --hook-json` | 4,300 ms | 4,601 ms |
| `bh hq authority status` | 4,508 ms | 4,877 ms |
| `bh work issue` | 4,795 ms | 5,067 ms |
| `bh work brief` | 4,813 ms | 5,244 ms |
| `bh work ready` | 5,296 ms | 5,517 ms |
| `bh work show` | 5,736 ms | 6,652 ms |
| `bh plan show` | 5,745 ms | 6,279 ms |

The floor is startup, not work: nearly every read costs about 4 s although `bd` answers in 0.3 s.
`python -X importtime` for `bh work issue` shows **1,369 modules, 3.59 s of summed self import
time, 2.44 s of it in `beadhive.*` itself** (cumulative: `beadhive.cli` 2.65 s, `alerts` 1.31 s,
`doctor` 1.29 s, `hitch_plugin` 1.07 s, `run_journal` 1.00 s, `config_store` 0.62 s,
`hq_document_validation` 0.59 s, `host_cli` 0.37 s). Third parties are small (`beads_v1_3` 0.15 s,
`beadlog_sources` 0.10 s, `_sqlite3` 0.08 s, `pydantic` 0.06 s, `rich` 0.04 s). The existing
`--version` entrypoint imports 155 modules (cumulative top: `importlib.metadata` 47 ms).
Even the existing bd fast path still costs 2.8 s, 2.5 s above the bare `bd` call.

### 3. Invocation frequency and ranked cost (14 days, 2,278 `bh` invocations)

2,278 invocations over 102 distinct keys; 1,166 from main sessions and 1,119 from subagent seats.
Ranked by total wall time (count x p50; `M` measured, `T` transcript-observed):

| # | command | count | p50 s | src | window cost (n x p50) | share | native saving |
|--:|---|--:|--:|:-:|--:|--:|--:|
| 1 | `bh work assign` | 109 | 121.13 | T | 220.1 min | 28.6% | - |
| 2 | `bh work submit` | 59 | 180.69 | T | 177.7 min | 23.1% | - |
| 3 | `bh work claim` | 152 | 33.57 | T | 85.0 min | 11.0% | - |
| 4 | `bh work check` | 28 | 120.11 | T | 56.1 min | 7.3% | - |
| 5 | `bh work refine` | 126 | 18.35 | T | 38.5 min | 5.0% | - |
| 6 | `bh work approve` | 125 | 12.74 | T | 26.5 min | 3.4% | - |
| 7 | `bh work resume` | 48 | 28.22 | T | 22.6 min | 2.9% | - |
| 8 | `bh bd show` | 354 | 2.80 | M | 16.5 min | 2.1% | 14.7 min |
| 9 | `bh work issue` | 170 | 4.79 | M | 13.6 min | 1.8% | 12.7 min |
| 10 | `bh plan file` | 16 | 33.76 | T | 9.0 min | 1.2% | - |
| 11 | `bh work merge` | 30 | 17.18 | T | 8.6 min | 1.1% | - |
| 12 | `bh work brief` | 97 | 4.81 | M | 7.8 min | 1.0% | 7.3 min |
| 13 | `bh bd search` | 48 | 9.24 | T | 7.4 min | 1.0% | 7.1 min |
| 14 | `bh work show` | 76 | 5.74 | M | 7.3 min | 0.9% | 7.2 min |
| 15 | `bh bd create` | 54 | 7.33 | T | 6.6 min | 0.9% | - |

(The remaining 86 keys are individually under 0.8 % of the cost. Totals: 12.84 h of `bh` wall
time in the window, 2.54 h of that is the 4.0 s startup floor times 2,278 invocations.)

The cost splits into two very different populations:

* **By total time, the mutating `bh work` verbs dominate (about 81 %)**: `assign`, `submit`,
  `claim`, `check`, `refine`, `approve`, `resume`. Their p50s are 12-180 s because they run
  git, signing, dolt, gates and the validation command. A faster front end saves only the
  roughly 4 s of startup in each (3-30 % of one call).
* **By count, 48 % of invocations (1,094) are read-only lookups** whose cost is almost all
  startup: `bh bd show` (354), `work issue` (170), `bd comments` (121), `work brief` (97),
  `work show` (76), `config get` (72), `bd list`/`bd search` (95), `work list`/`ready`.

Ranked by what a front end can actually remove (count x min(p50, 4.0 s startup floor)):

| # | command | count | attributable | native-eligible (read-only) |
|--:|---|--:|--:|:-:|
| 1 | `bh bd show` | 354 | 16.5 min | yes |
| 2 | `bh work issue` | 170 | 11.4 min | yes |
| 3 | `bh work claim` | 152 | 10.2 min | no |
| 4 | `bh work refine` | 126 | 8.4 min | no |
| 5 | `bh work approve` | 125 | 8.4 min | no |
| 6 | `bh work assign` | 109 | 7.3 min | no |
| 7 | `bh work brief` | 97 | 6.5 min | yes |
| 8 | `bh bd comments` | 121 | 5.6 min | yes |
| 9 | `bh work show` | 76 | 5.1 min | yes |
| 10 | `bh config get` | 72 | 4.8 min | yes |
| 11 | `bh work submit` | 59 | 4.0 min | no |
| 12 | `bh bd create` | 54 | 3.6 min | no |

### 4. Delegation risks per command (catalog wire 2.38.0, ADR Decisions 4-5)

Constraint flags are the catalog's own (`hq_write`, `interactive`, `secret_material`); the
other columns are from reading what the Python implementation depends on.

| Command (catalog op) | Catalog kind / privilege / constraints | HQ authority | Signed config | Hive routing | Interactive / secret | Delegation risk |
|---|---|:-:|:-:|:-:|:-:|---|
| `bh bd show/comments/list/search` (`bd`, opaque passthrough) | action / ordinary-mutation / none | no | no | **yes** (`-r`, `--all`, cwd to hive DB) | no | Medium: must reproduce hive resolution from the registry; wrong DB is the failure mode. Not an enumerated operation, so the shim needs a read-verb allowlist. |
| `work issue` / `work brief` / `work show` / `work ready` / `work list` | read-resource / unprivileged-read / none | no | no | yes (hive from cwd) | no | Low-medium: pure reads over `bd` + git; `brief` also prints the hive's validation command from config. |
| `worktree path` | read-resource / unprivileged-read / none | no | no | yes | no | Low. |
| `config get` | read-resource / unprivileged-read / none | no | **yes** (merged layered config; fleet layer is signed) | per-hive overrides | no | Medium: native must read the same layered config; a stale or unverified fleet layer is a policy bug, so verification must stay in one place or the key must delegate when the fleet layer is involved. Output is also used by `bd-steer.sh`. |
| `plan show` | read-resource / unprivileged-read / none | no | no | yes | no | Medium: parses plan specs, bigger surface; slow today (5.7 s) so high value, but more to port. |
| `--version` | root callback (excluded from catalog) | no | no | no | no | None: already a fast path; shim answers it from the lockstep version. |
| `hive context --hook-json` | action / ordinary-mutation / none | no | no | **yes** (registry lookup is the whole job) | no | Low-medium: hot hook, 4.3 s per session start; registry-only logic. |
| `hive list` | read-resource / unprivileged-read / none | no | no | yes | no | Low (9 calls: not worth a port on frequency alone). |
| `work claim/assign/resume/start` | action / ordinary-mutation / none | no | **yes** (stamps identity, SSH signing) | yes | no | High: identity + signing + worktree provisioning; failure leaves half-claimed beads. Keep delegating. |
| `work refine/check/submit/approve/bounce/merge` | action / ordinary-mutation / none | no | yes (signing, gate config) | yes | no | High: history rewrites, validation runs, review gates. Time is not startup. Keep delegating. |
| `bd create/update/dep/close/comment` | `bd` passthrough, mutating | no | no | **yes** (auto-applies provider/org/repo; wrong hive = wrong DB) | no | High: the bd steering exists because of this. Keep delegating until routing is proven native. |
| `plan file/verify/approve/check` | action / ordinary-mutation / none (`plan.check` is read) | no | yes | yes | no | Medium-high; `plan file` p50 34 s. |
| `hq authority *`, `hq bd`, `hq push`, `host emergency-*` | action or privileged / **`hq_write`** | **yes** | **yes** | n/a | no | Always delegates (ADR Decision 5). |
| `host init/provision/adopt/rm/dispatch status/eligible` | ordinary-mutation (`provision` is `interactive`, guarded prompt) | partly (fleet manifest) | yes | no | `provision` only | Delegate: HQ/fleet state; `provision` always delegates (interactive). |
| `hq init/clone` | privileged / `hq_write` + `interactive` | yes | yes | no | yes | Always delegates. |
| `dep auth` | `secret_material` | no | no | no | secret | Always delegates. |

Of the 2,278 observed invocations, only the `bh hq ...` family (about 24, of which
`hq authority` is 12) and `bh host ...` (34) touch HQ or fleet state: the always-delegate rule
costs the recommended set nothing.

## Verdict — **GO**

A native front end pays off in M3 on the read-only lookup set. Evidence: about half of all `bh`
invocations (1,094 of 2,278) are read-only operations that are unprivileged, carry none of the
three delegation constraints, and spend 2.8-5.7 s of wall time to do work that `bd` does in
0.3 s; about 2.4 s of that is Python import of `beadhive.*` itself. Native cost is
bounded below by the `bd` exec (0.3 s), so each such call drops from about 4.5 s to about 0.35 s.

Two caveats the numbers force. First, **total wall time is dominated by mutating verbs that
M3 must not touch** (assign, submit, claim, check, refine, approve): a front end alone cannot
shorten them by more than their 4 s startup. Second, the whole recommended set saves **about 1.1
hours of 12.8 hours (8.7 %) of `bh` wall time per 14 days** on this host. The case rests on
latency per call for the agents blocked on each lookup (about 4 s each, 1,094 calls), not on
aggregate compute.

## Recommendation

**M3 native command set (all recognise-or-delegate, read-only, `BH_NATIVE=0` escape):**

| Priority | Commands | 14-day count | Per-call p50 now to native | Window saving |
|---|---|--:|---|--:|
| 1 | `bh bd show`, `bd comments`, `bd list`, `bd search` (read verbs only; mutating bd verbs delegate) | 570 | 2.8-9 s to about 0.35 s | about 29 min |
| 2 | `bh work issue`, `work brief`, `work show`, `work ready`, `work list` | 372 | 4.8-5.7 s to about 0.35 s | about 30 min |
| 3 | `bh config get`, `bh worktree path`, `bh --version` | 120 | 3.9-4.2 s to under 0.1 s | about 6 min |
| 4 | `bh hive context --hook-json` (SessionStart hook) | 1 per session | 4.3 s to under 0.1 s | per session start, on the path of every seat |

Expected total about 1.1 h per 14 days on the measured set (`rank.py`), more on a fleet with
more seats and more sessions; per-call latency drops by roughly 4 s for 48 % of calls.

**Not in M3:** every mutating `work`/`plan`/`bd` verb (signing, identity, hive routing,
gates; time is not startup), everything `hq_write`/`interactive`/`secret_material` (always
delegate by ADR Decision 5), `host *`. Revisit `claim`/`refine`/`approve` for M4 only after the
read set proves hive routing and layered-config reads native; their saving is about 4 s of 12-34 s.

**Findings the implementation molecule should act on:**

1. **The cheapest win may be Python, not Rust.** 2.44 s of the 3.59 s import cost is
   `beadhive.*` eagerly importing `alerts`, `doctor`, `hitch_plugin`, `run_journal`,
   `host_cli`, `hq_document_validation` for every verb. The existing `bh --version` entrypoint
   already shows the pattern (0.11 s). Lazy-loading those would cut every Python-delegated call
   (including the mutating verbs the shim will delegate for years) by an estimated 2 s. Include a
   Python-side lazy-import task next to M3 so delegated commands also benefit; confirm against G1,
   which measures the shim over the *Python payload*, so a slimmer payload makes G1 harder, not
   easier to pass.
2. Port the read set against the generated catalog tree; `bd` read verbs need an explicit
   allowlist because the catalog models `bd` as one opaque action.
3. Do `hive context --hook-json` first: it is on every session's startup path and is
   registry-only logic.
4. The per-call hook tax (61 ms x every `Bash` call, 14.9 min per 14 days) is bash+jq
   spawn and is a separate, cheap optimisation (one combined hook script), outside M3.

**Open questions.**

* Should `config get` go native in M3, given the fleet config layer is signed and "TRUSTED"
  mode only warns? Recommendation: native only for the unsigned layers, delegate otherwise;
  the operator should confirm.
* Does anything outside Claude Code (Codex seats, the daemon) call `bh` at volume? No journal
  records it today; a native invocation counter (the KPI in ADR Decision 9) would answer this.
* The transcript durations for cheap commands (for example `bh --version` 4.2 s) disagree with
  direct timing by 40x; either harness latency or an older installed bh without the fast
  entrypoint explains it. Not resolved here.
