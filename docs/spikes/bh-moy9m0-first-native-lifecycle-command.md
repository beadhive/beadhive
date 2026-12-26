# Spike `bh-moy9m0`: what the first native lifecycle command must bring with it

**Bead:** `bh-moy9m0`, **Seat:** `dev/lark`, **Epic:** `bh-pzfw1w`, **Type:** study
**Builds on:** [`bh-fs1xmp`](bh-fs1xmp-lifecycle-latency.md) **Feeds:** the decision `bh-vxez4h`

The prototype is a script that makes `approve`'s calls, run on a disposable hive
([plan](artifacts/bh-moy9m0/prototype-plan.md), option A). No Rust was built.

## Question

For `claim`, `assign`, `resume` and `approve`: what must be ported or called out to before the
command can run without Python? Which is the most promising, and what does it save compared with
the cheapest Python change for the same command?

## Method

- Read the Python of the four verbs, the `beadhive_core` handlers, the `bd` routes and the Rust
  crate at `ca019714d` (the epic `bh-pzfw1w`). Nothing was run against a live hive or HQ.
- Ran the floor script and the `approve`/`bounce` reproduction on a disposable server-mode hive in
  a loopback-only network namespace ([the lab](artifacts/bh-moy9m0/lab.md)).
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
   the collector and direct-exit saving on the path these verbs take is **0.40 to 0.55 s** [M] (two
   runs, see below), not 0.8 s. It is still an import, not a whole command.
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

| Part | Python size | Mark | Outside? | Native today |
|---|--:|---|---|---|
| Handler: closed bead, warden, releaser, intake hold, human gate, self-review | `review.py` 745, about 250 for approve [C] | small to port | no | no |
| Gate list, filter by whole id, gate resolve | `beadhive_bd_cli/review.py` 152 | small | `bd` (no API route) | no |
| Stale `review:*` label removal, guarded by revision | in the handler | small; first native write | `bd serve` | no |
| `review=approved` after a bounce (`bd set-state`) | same | small | `bd` | no |
| Comment-event form on a non-writer (`open` + `shared`) | `write_policy.py` 1,139 | delegate | - | no |

No pull, push, worktree, identity stamp, claim record, lock or plugin observer (telemetry only)
[C]. It can answer the common case and delegate before the first `gate resolve` otherwise: forward
marker, `open` policy, `work.beads.route` other than `api`, warden or releaser actor, any gate
that is not a plain human review gate, telemetry on, config not answerable.

### The prototype: a floor for `approve`'s calls

[`floor.py`](artifacts/bh-moy9m0/floor.py) makes the calls traced from a real Python `approve`
(with `bh-yhopnq`: five `git`, one bead-server negotiation, two reads, three `bd`, one write) and
prints the same lines. [`compare.py`](artifacts/bh-moy9m0/compare.py) ran it against
`bh work approve` in 12 pairs, alternating which side went first, each on a fresh bead
([raw data](artifacts/bh-moy9m0/approve-pairs.json); the store-commit comparison was added to the
script after this run).

| 12 pairs, load 11.9 to 18.4 (32 CPUs) [M] | Median wall | Range | Middle half | Median CPU |
|---|--:|--:|--:|--:|
| Python `approve` (`bh-yhopnq` source) | 4.60 s | 4.36-5.01 s | 4.44-4.73 s | 4.09 s |
| Floor script | 1.32 s | 1.21-1.42 s | 1.29-1.36 s | 0.81 s |
| Difference, pair by pair | **3.26 s** | 3.08-3.65 s | | |

**Compared:** exit status, stdout, stderr, the bead and its gate as `bd show` gives them, and the
event rows (ids, times and revisions normalized; events as a set, since they are stamped to the
second). All 12 pairs matched. A second run of 4 pairs, not used for timing
([data](artifacts/bh-moy9m0/commit-pairs.json), load 20 to 24), also compared the store commits:
both sides made the same two (`bd: close <gate>`, `bd serve: update issue`) and left nothing
uncommitted. In that run Python also printed a startup warning on stderr ("state unpublished
since ..."), which the script does not.

**It is a floor for the calls, not a measurement of a Rust binary.** It leaves out config and hive
resolution (both fixed), actor resolution, the setup gate and startup warnings, the authority
banner, forwarding and replica-identity checks, the write policy (the one query is made and
ignored), the warden, releaser, intake-hold and self-review policy options, non-human gates,
telemetry, every delegation condition and all refusal wording. It runs on a Python interpreter,
whose own start (about 0.03 s [M]) it includes. Only the success path was compared: no failure, no
crash, and not git refs or files under `BH_HOME`.

The lab hive is small and local: about 1.3 s here for what a real trace spent 4.5 s on [E]. So take
the difference, not the floor, to a real hive. The difference agrees with the 3.1 s ceiling below.

### `assign`, `claim` and `resume`

| Part | assign | claim | resume | Python size | Mark | Native today |
|---|:-:|:-:|:-:|--:|---|---|
| Write guard: forward marker, writer fence, frame eligibility, hive lease, open and shared allows | x | x | - | `guard.py` 2,266, `frame_eligibility.py` 1,122, `host_lease.py` 779 | **large** | no |
| HQ lease and authority reads (seen on resume: 24 `fnox`, 15 `ssh-keygen`, 80 SQL [E]) | x | x | x | HQ adapters, over 4,000 | **large** (M4 tier 1) | no |
| State pull and its skip proof and record | - | x | x | `state_pull` 288 + 177 | large; crash rules | no |
| State push hand-off | x | - | - | `state_pusher.py` 319, `state_push.py` 710 | medium | no |
| Dispatch gate: held report, epic conventions | x | x | - | `plan.py` 1,372 (part) | medium | no |
| Seat, holder and closed-bead guards | x | x | - | `lifecycle.py` 874 | small | no |
| Claim write (`bd update --claim`), re-read, release on failure | - | x | x | `beadhive_bd_cli/lifecycle.py` 108 | small; `bd` | the re-read only |
| Assignee write, guarded by revision | x | - | - | same | small | no |
| Epic container: open and refresh (merge, regenerate tier) | x | x | - | `worktree.py`, about 850 [C] | **large**; delegate unless up to date | no |
| Worktree attach or create, memory-root and live-count limits | x | x | x | `worktree.py` 3,025, `beadhive-worktrees` | large; `git` | path lookup only (`ops/worktree_path.rs`) |
| Init rules (`uv sync`, `just setup`) | x | x | x | `worktree_verify.py` 1,450 (part) | medium; rules run outside | no |
| `wt_creating` / `wt_created` plugin observers | x | x | x | `plugins.py` 567 | large until `bh-plugin/1`; delegate if any | no |
| Identity and signing stamp | x | x | x | `identity.stamp` | small; `git config` | no |
| Claim record file, claim frame | - | x | x | `claim_authority.py` 539 | small, exact schema | no |
| Orphan review gates, feedback text | - | - | x | in the handler | small; `bd comments` | no |
| After a claim: intake `started` record, overlap warning | - | x | - | `work_intake`, `open_overlap.py` 346 | delegate when enabled | no |

No file under `crates/` handles a guard, HQ lease, pull, push, claim record or stamp [C].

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

### `approve` against `bounce`: a bounce can be lost

Reproduced on the disposable hive ([`race.py`](artifacts/bh-moy9m0/race.py)), with the installed
0.54.13 and with the `bh-yhopnq` source; both gave the same result
([0.54.13](artifacts/bh-moy9m0/race-0.54.13.txt),
[`bh-yhopnq`](artifacts/bh-moy9m0/race-yhopnq.txt)). The order is forced at the first command's
`bd gate resolve`, after it has listed the gates, with no sleeps.

| Case | Exit statuses | Final review label | Gate, and its close reason |
|---|---|---|---|
| A. `bounce` runs inside `approve` | bounce 0, approve 0 | **`review:approved`** | closed, the bounce's |
| B. `approve` runs inside `bounce` | approve 0, bounce 0 | `review:changes-requested` | closed, the approval's |
| C. `bounce`, then `approve` | 0, then **1** ("no open review gate") | `review:changes-requested` | closed, the bounce's |
| D. `approve`, then `bounce` | 0, then 0 (warns: no open gate) | `review:changes-requested` | closed, the approval's |
| E. `bd gate resolve` twice | 0, then **0** | not touched | closed; keeps the first reason |

`bd gate resolve` accepts a gate that is already closed, so nothing stops the second writer. In
case A the reviewer's changes-requested is replaced by `approved`: both commands report success,
the bounce comment stays on the bead, and the gate's close reason still says "changes requested".
By reading, `bh work merge` would then accept the bead, since its review guards look only for
`review=changes-requested` and open gates [C] (`work_merge.impl__guard_bead_merge_gates`); no
merge was run. A native port would have to reproduce this or both sides would need the same fix.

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
| Python: collector and direct exit (below) | 0.40 to 0.55 s [M], import only | 1 to 1.5 min |
| Python: import less on the fast path | 0.3 to 0.8 s [est] | 0.8 to 2 min |
| Native, over the two Python changes, answered every time | 1.75 to 2.4 s [est] | 4.5 to 6.5 min |
| The same at 10% to 70% answered (`bh-hoxky7`'s range [E]) | | 0.5 to 4.5 min |
| The same on the factory today (0% answered [E]) | | **0** |

Both Python changes are in code the four verbs share. The collector change alone, over all
lifecycle calls, is about as much as the ceiling of a native `approve`.

Not known: a typical `approve` (one trace), the Python time under high load (it grows: 5.8 s in a
trace at load 37 [E]), and what a real Rust binary costs (only the floor of its calls was measured).

### All four commands

The ceiling is what a command would save if a native `bh` did the whole of it with no Python and
answered every call: its Python runtime. The pull (`bh-izfwlg`) and the repeated ready requests
(`bh-yhopnq`) are removed by Python changes, so they are not in it.

| Command | Calls a week [E] | Python runtime a call | Ceiling a week | Basis | Native could answer today |
|---|--:|--:|--:|---|--:|
| `assign` | 163 | 3.5 s | 9.5 min | one trace, load 11 (5.8 s at load 37) [E] | 0% |
| `claim` | 190 | 3.5 s | 11 min | **disposable hive only, no real trace** [E] | 0% |
| `resume` | 74 | 4.8 s | 5.9 min | one trace, load 8 to 14 [E] | 0% |
| `approve` | 158 | 3.1 s | 8.2 min | one trace, load 12 [E] | 0% |
| All four | 585 | | **about 35 min** | | **0%** |

- **0% today** for two reasons: none of the four is native-owned [C], and the config path a port
  would use answers no lookup on the factory [E] (`bh-hoxky7`). Some of that epic's fixes have
  landed on its branch since that measurement; none is in the installed release, and the one that
  fits the fleet config into the native subset (`bh-col6v0`) is open. Its 10% to 70% was estimated
  for lookups, which follow other calls more closely than lifecycle commands may.
- **The wrong import does not move these ceilings**, which come from whole real commands. It lowers
  the Python alternative's collector saving from 0.8 to 0.40-0.55 s.
- After both Python changes (0.7 to 1.35 s a call [est]), native would add at most about 22 to 28
  minutes a week over the four, at 100% answered; at 10% to 70%, 2 to 20 minutes.
- `assign`, `claim` and `resume` would reach their ceilings only with the guard, HQ reads and
  provisioning ported too.

### The collector and direct-exit change

**What it is.** In the `bh` console entry point only (never in the app, which tests call in
process):

1. `gc.disable()` before importing the command, then `gc.freeze()` and `gc.enable()` before
   running it. The collector runs as today during the command and skips what the import built.
2. When the command ends normally: run the exit handlers (`atexit._run_exitfuncs()`), flush
   stdout and stderr, then `os._exit` with the same status, which skips interpreter teardown.
   An uncaught exception or interrupt keeps the normal exit.

| Variant, `work approve` fast path, import only | Median wall (range) | Paired saving |
|---|--:|--:|
| As today | 2.21 s (1.96-2.45) | - |
| Direct exit only | 1.98 s (1.80-2.57) | 0.17 s (-0.21 to 0.58) |
| Collector off only | 2.07 s (1.76-2.52) | 0.15 s (-0.17 to 0.42) |
| Off for import, then freeze | 1.76 s (1.57-2.36) | 0.37 s (0.00 to 0.66) |
| **Freeze and direct exit (the change)** | **1.71 s** (1.61-2.14) | **0.40 s** (0.23 to 0.75) |

11 interleaved runs a variant, load 13 to 18, 0.54.13 [M]
([script](artifacts/bh-moy9m0/exit_variants.py), [data](artifacts/bh-moy9m0/exit-variants.json)).
An earlier run at load 27, with the collector never re-enabled, saved 0.55 s. The timed exit ran no
exit handlers; an import registers little, but a real command would pay for its own.

**Over all lifecycle calls:** 855 a week over the six lifecycle verbs [E] times 0.40 to 0.55 s is
**6 to 8 minutes a week** [est]: an import was measured, not a whole command.

| Risk | What has to hold |
|---|---|
| Memory in long commands (`check`, `submit`, `merge`, the local loop) | Re-enable the collector. Leaving it off for the whole process would let cycles pile up; frozen objects are only what the import built |
| Unflushed output | Flush stdout and stderr; a failed flush (closed pipe) must end as it does today. A file left open with buffered data is lost: those writers must close it |
| `atexit` handlers | `activity_publisher.py:650`, `otel.py:615`, `kernel/plugins/process_policy.py:291`, and the finalizer at `intake_beads.py:328` [C]; running the handlers covers these and `logging.shutdown`. `_run_exitfuncs` is private, so pin it with a test. Third-party handlers were not audited |
| Telemetry | Its flush is one of those handlers and can block as it does today |
| Child processes | Plugin processes are closed by a handler; the detached state pusher and `bd serve` are unaffected [C]. A child that relies on the parent to reap it, or `multiprocessing`, was not checked |
| Threads and finalizers | The threads found are daemons [C]; a third-party non-daemon thread would no longer be waited for. `__del__` and finalizers outside `atexit` no longer run |

This is a recommendation only; no product code was changed.

## Verdict: **NO-GO** for porting a lifecycle command now

- The best candidate saves at most about 8 minutes a week, and about 0 on the factory today,
  because a native command there cannot read its config.
- Most of its time is outside Python (4.5 of 7.6 s).
- The port would carry the first native bead write, a second copy of the review guards and the
  replay upkeep of ADR Decision 9, for one verb.
- The other three need the write guard, HQ reads and worktree provisioning ported together.
- All four together have a ceiling of about 35 minutes a week, and 0 today.

It would change if native lookups on HQ hosts answer most calls (`bh-hoxky7` landed and counted),
so that a lifecycle verb could rely on the same config path. Weigh it then against a Python
command with the two changes above.

## Recommendation

1. Do not file a port build. Record the NO-GO at `bh-vxez4h`.
2. Take the two Python changes, which help all four verbs: the collector and direct-exit change
   above, and lazy imports under `beadhive.config` and `beadhive.work`. Measure whole commands.
3. Leave `bh-pet5us` at P3: no part of it is needed by `approve`, and alone it saves nothing.
4. Revisit after `bh-hoxky7`: read its fallback counter for how often config is answerable.
5. If a port is chosen later, take `approve`, common case only, delegating before any write.
6. Put the `approve` / `bounce` result to the operator. It is a defect in today's Python, whatever
   is decided about a port. Not filed and not fixed here.
