# Spike `bh-moy9m0`: what the first native lifecycle command must bring with it

**Bead:** `bh-moy9m0`, **Seat:** `dev/lark`, **Epic:** `bh-pzfw1w`, **Type:** study
**Builds on:** [`bh-fs1xmp`](bh-fs1xmp-lifecycle-latency.md) **Feeds:** the decision `bh-vxez4h`

**Draft.** The prototype is not built; [its plan](artifacts/bh-moy9m0/prototype-plan.md) waits for
a go-ahead.

## Question

For `claim`, `assign`, `resume` and `approve`: what must be ported or called out to before the
command can run without Python? Which is the most promising, and what does it save compared with
the cheapest Python change for the same command?

## Method

- Read the Python of the four verbs, the `beadhive_core` handlers, the `bd` routes and the Rust
  crate at `ca019714d` (the epic `bh-pzfw1w`). Nothing was run against a hive or HQ.
- Timed module imports of the installed `bh` 0.54.13 in an empty `HOME` with no network: seven
  interleaved runs a variant, load 25 to 28 on 32 CPUs
  ([scripts and data](artifacts/bh-moy9m0/)).
- Read the four traces of real commands that `bh-fs1xmp` committed.
- `bh-izfwlg` (landed) and `bh-yhopnq` (in review) are counted as done.

Marks used below: **[M]** measured here, **[E]** from `bh-fs1xmp` or a bead comment, **[C]** read
from the code, **[est]** estimate. Line counts are whole Python files [M] unless marked; they
show scale, not the lines a port would need.

## Evidence

### Corrections to the earlier figures

1. **A native command is not answered on every call.** `bh-fs1xmp` route A (45 to 70 minutes a
   week) assumes it is. On an HQ host the shim can only read config from the payload's cached
   entry, valid for `hq.sql.cache_ttl` (default 30 s, at most 300 s), and only if the whole
   payload is inside the native subset; otherwise it delegates [C] (`docs/NATIVE.md`). Measured
   on the factory for lookups: **0% answered today**, and 10% to 70% after four fixes [E]
   (`bh-hoxky7`, comment of 2026-12-25). `bh-hoxky7` is in progress.
2. **The import variants measured the wrong import.** `bh work <verb>` does not import
   `beadhive.cli`; it has its own fast path [C] (`cli_fastpath`, `bh-bpi6ws`). At load 25:
   full tree 4.14 s and 1,123 modules, `work approve` fast path 2.56 s and 823 modules [M]. So
   the collector and direct-exit saving on the path these verbs take is **0.55 s** [M] (2.64 to
   2.09 s, load 27), not 0.8 s. It is still an import, not a whole command.
3. **`approve` has no write guard.** It never calls `guard_capability` [C]. The 0.32 s under
   "guards and fence reads" in its trace is a `bd sql` fence read [E]. Its host checks are the
   two made inside every `bd` call: forwarding and replica identity (`engine.invoke`) [C].
4. **Naming fewer modules does not help.** Importing only the modules
   `approve` names still takes 2.61 s [M]. The cost is what those modules import at their top:
   `beadhive.config` alone is 0.75 s cumulative, and `adopt` with the intake packages 0.35 s,
   in an `-X importtime` run [M]. `beadhive` itself is 1.63 of 2.31 s [M].

### What every command needs before its own work

| Part | Python size | Native today | Mark | Outside Python? |
|---|--:|---|---|---|
| Argv and catalog eligibility (all four are `ordinary-mutation`, no `hq_write`) | - | `native/argv.rs`, `catalog.rs` | small | - |
| Effective config, plain host | `config.py` 577, `config_store.py` 1,870 | `native/config/` | already native, strict subset | no |
| Effective config, HQ host | the above plus the HQ read | cached entry only | **large** (subset, window, `sql` route) | no |
| Hive and bead resolution | `registry.py` 1,188 | `ops/worktree_path.rs` | already native | - |
| Actor | `identity.resolve_actor`, about 15 lines [C] | no | small | `git config` |
| Setup gate, authority banner, five startup warnings | `cli_root.py` | gate and banner in part | small to port, easy to get wrong | no |
| `bd` process wrapper: forwarding, replica identity, auto-commit and no-auto-push env | `engine.invoke`; `hive_forward.py` 1,215 | `ops/bd/` for the host layer | medium; delegate if a forward marker exists | `bd` |
| Bead server session (route, discovery, one ready check) | `host_beads.py` 435, client 1,771 | `bd_api_v0/` (session 1,336, discovery 494) | already native for reads; **no native write yet** [C] | `bd serve` |
| Telemetry (span, counters, flush) | `otel.py` 1,518 | no | large; delegate when enabled | no |
| Output bytes and exit status | - | `native/pyio.rs` 1,032 | small per command | - |

A part can be left to `bd`, `git`, `uv` or `just`. It cannot be left to a Python helper: that
keeps the Python start, and ADR Decision 9 rule 7 forbids it.

### `approve`

| Part | Python size | Mark | Outside? |
|---|--:|---|---|
| Handler: closed bead, warden, releaser, intake hold, human gate, self-review | `review.py` 745, about 250 for approve [C] | small to port | no |
| Gate list, filter by whole id, gate resolve | `beadhive_bd_cli/review.py` 152 | small | `bd` (no API route) |
| Stale `review:*` label removal, guarded by revision | in the handler | small; first native write | `bd serve` |
| `review=approved` after a bounce (`bd set-state`) | same | small | `bd` |
| Comment-event form on a non-writer (`open` + `shared`) | `write_policy.py` 1,139 | delegate | - |

No pull, push, worktree, identity stamp, claim record, lock or plugin observer (telemetry only)
[C]. It can answer the common case and delegate before the first `gate resolve` otherwise: forward
marker, `open` policy, `work.beads.route` other than `api`, warden or releaser actor, any gate
that is not a plain human review gate, telemetry on, config not answerable.

### `assign`, `claim` and `resume`

| Part | assign | claim | resume | Python size | Mark |
|---|:-:|:-:|:-:|--:|---|
| Write guard: forward marker, writer fence, frame eligibility, hive lease, open and shared allows | x | x | - | `guard.py` 2,266, `frame_eligibility.py` 1,122, `host_lease.py` 779 | **large** |
| HQ lease and authority reads (seen on resume: 24 `fnox`, 15 `ssh-keygen`, 80 SQL [E]) | x | x | x | HQ adapters, over 4,000 | **large** (M4 tier 1) |
| State pull and its skip proof and record | - | x | x | `state_pull` 288 + 177 | large; crash rules |
| State push hand-off | x | - | - | `state_pusher.py` 319, `state_push.py` 710 | medium |
| Dispatch gate: held report, epic conventions | x | x | - | `plan.py` 1,372 (part) | medium |
| Seat, holder and closed-bead guards | x | x | - | `lifecycle.py` 874 | small |
| Claim write (`bd update --claim`), re-read, release on failure | - | x | x | `beadhive_bd_cli/lifecycle.py` 108 | small; `bd` |
| Assignee write, guarded by revision | x | - | - | same | small |
| Epic container: open and refresh (merge, regenerate tier) | x | x | - | `worktree.py`, about 850 [C] | **large**; delegate unless up to date |
| Worktree attach or create, memory-root and live-count limits | x | x | x | `worktree.py` 3,025, `beadhive-worktrees` | large; `git` |
| Init rules (`uv sync`, `just setup`) | x | x | x | `worktree_verify.py` 1,450 (part) | medium; rules run outside |
| `wt_creating` / `wt_created` plugin observers | x | x | x | `plugins.py` 567 | large until `bh-plugin/1`; delegate if any |
| Identity and signing stamp | x | x | x | `identity.stamp` | small; `git config` |
| Claim record file, claim frame | - | x | x | `claim_authority.py` 539 | small, exact schema |
| Orphan review gates, feedback text | - | - | x | in the handler | small; `bd comments` |
| After a claim: intake `started` record, overlap warning | - | x | - | `work_intake`, `open_overlap.py` 346 | delegate when enabled |

**Worktree split (`bh-pet5us`).** `approve` needs only hive resolution, which is native. The other
three need attach, create, limits, init rules and observers together; nothing smaller lets a whole
verb run natively. Container refresh and reclaim can be left out by delegating before any write.

### Writes, guards and how parity would be proven

**Harness [est].** Two disposable hives copied from one seed. Python runs on one, native on the
other, with stdout, stderr, exit status, `bd history` and export, git refs, worktree config and
files under `BH_HOME` compared, timestamps and ids normalised. Python and native share one store
during a changeover: the store gives atomicity; local files (claim record, pull record, push and
merge locks) need the same paths, schemas and `flock`s. On a cut-over hive the writer fence is a
trigger in the data, so it binds both; on a legacy hive the guards are only in the client.

| Write or guard | Proof |
|---|---|
| Every refusal (closed, missing, other holder, wrong seat, not orchestrator, self-review, warden, releaser, intake hold, non-human gate) | One case each: same message and status, store unchanged |
| Write guard and each delegation condition | One planted world each: native delegates with nothing written and nothing printed |
| `bd update --claim` exclusivity | Two claimers on one server store, both held at a proxy until both have read, then released: exactly one wins, in all of native/native, native/Python, Python/native |
| Two hosts, two replicas | Non-writer refused (`fenced`); under `open` both may claim by design and the same overlap warning follows; a claim from before a writer change is refused at submit |
| Revision guard (assign, label removal) | Proxy changes the bead between read and write: same refusal |
| Two approvers, and approve against bounce | Proxy orders the calls; record what Python leaves, require the same |
| Crash between steps | A recording proxy before `bd` and `bd serve` kills the caller before and after each write k; compare what is left, then run the other implementation on it |
| Lost reply to a write | Proxy drops the answer: "outcome unknown", never replayed |
| Pull record, state push, container refresh, worktree add | Same kill points; the pull record must be absent after any interrupted pull or push |

No case uses a sleep or a retry: the proxy sets the order.

Crash states of `approve` today [C]: killed after the first of several gates, the rest stay open;
killed after the last resolve, `review:pending` stays and a second `approve` refuses with "no open
review gate". `claim` releases a claim only on an error it catches: killed after
`bd update --claim`, it leaves the bead `in_progress` with no worktree, and a second `claim`
re-attaches. A port must leave the same.

One thing seen while reading, **not tested**: `approve` lists gates, then resolves, with no guard
between. If a `bounce` lands in that gap and `bd gate resolve` accepts an already closed gate,
`approve` goes on to replace `changes-requested` with `approved`.

### The choice: `approve`

It is the only one of the four with no write guard, HQ lease read, pull, worktree or local record.
`claim` is called more (190 against 158 a week [E]) but needs nearly every row above, on the paths
where a mistake gives a double claim.

### Rust saving beside Python saving, for `approve`

Its one real trace: 7.62 s wall, of which 3.09 s is Python (start, imports, exit, config, other)
and 4.5 s is `bd`, `bd serve`, fence and git [E], n=1, load 12. `bh-yhopnq` removes one of its two
ready requests, about 0.6 s, for both sides [E].

| Route | Saves a call | A week (158 calls [E]) |
|---|--:|--:|
| Native, answered every time (ceiling) | about 3.1 s [E] | about 8 min |
| Python: collector off and direct exit | 0.55 s [M], import only | about 1.5 min |
| Python: import less on the fast path | 0.3 to 0.8 s [est] | 0.8 to 2 min |
| Native, over the two Python changes, answered every time | 1.7 to 2.2 s [est] | 4.5 to 6 min |
| The same at 10% to 70% answered (`bh-hoxky7`'s range [E]) | | 0.5 to 4 min |
| The same on the factory today (0% answered [E]) | | **0** |

Both Python changes are in code the four verbs share. The collector change alone, over the 855
calls of the six lifecycle verbs [E], is about 8 minutes a week [est from M]: as much as the
ceiling of a native `approve`. Its direct exit must first run the flushes `bh-fs1xmp`
recommendation 3 lists.

Not known: a typical `approve` (one trace), the Python time under high load (it grows: 5.8 s in a
trace at load 37 [E]), and the native floor (no prototype yet).

## Verdict: **NO-GO** for porting a lifecycle command now (provisional)

- The best candidate saves at most about 8 minutes a week, and about 0 on the factory today,
  because a native command there cannot read its config.
- Most of its time is outside Python (4.5 of 7.6 s).
- The port would carry the first native bead write, a second copy of the review guards and the
  replay upkeep of ADR Decision 9, for one verb.
- The other three need the write guard, HQ reads and worktree provisioning ported together.

It would change if native lookups on HQ hosts answer most calls (`bh-hoxky7` landed and counted),
so that a lifecycle verb could rely on the same config path, and a measured prototype showed the
saving is real against a Python command with the two changes above.

**Acceptance not yet met:** the prototype. Reading shows it cannot raise the ceiling above the
Python runtime, but one can be built; see the plan.

## Recommendation

1. Do not file a port build. Record the NO-GO at `bh-vxez4h` as provisional.
2. File the two Python changes, which help all four verbs: collector off with a clean direct
   exit, and lazy imports under `beadhive.config` and `beadhive.work`. Measure whole commands.
3. Leave `bh-pet5us` at P3: no part of it is needed by `approve`, and alone it saves nothing.
4. Revisit after `bh-hoxky7`: read its fallback counter for how often config is answerable.
5. If a port is chosen later, take `approve`, common case only, delegating before any write.
6. Check the `approve` / `bounce` gap above on a disposable hive; file it if it reproduces.
