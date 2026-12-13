# Spike `bh-nv6v67` - the `bh-37jb2y` command profile, re-run after M3

**Bead:** `bh-nv6v67` · **Seat:** `dev/m3prof` · **Type:** research-only (no product code)
**Compares against:** `docs/spikes/bh-37jb2y-command-profile.md` (installed `bh` 0.42.5, window
2026-11-17 to 2026-12-01). **Feeds:** the M3 close-out of epic `bh-3p67sy` and the M4 scope
(fleet-layer / HQ authority port).

## Question

M3 landed native ports for `config get/set/unset`, `hive context`, `work issue/brief/ready/list`,
the `bd` read passthrough, `worktree path` and `--version`. Does the per-call drop the ADR
promised (about 4.5 s to about 0.35 s) show up, on how many of the calls agents actually make, and
what does it do on a host configured like the factory?

## Method

Everything is in `docs/spikes/scripts/bh-nv6v67/` (raw results in `results/`).

* **Shim.** Built from this tree (`cargo build -p beadhive`, a **debug** build, because only a
  debug shim honours `BH_SHIM_DEV_CHECKOUT`), copied aside; wire 2.44.0, version 0.48.0, tree at
  `0c1fbdc3a` (all seven M3 ports merged). Delegated calls run the tree's own `.venv` payload.
* **Worlds.** `build_worlds.py` reuses the replay oracle's world builder and template `hive-fx`
  (hive `fx`, four beads, one managed worktree). Four planted worlds: `plain` (no HQ), `hqdir`
  (a dummy HQ checkout dir with a one-line `fleet.yaml`), `hqsec` (an `hq: {}` section in the host
  config), `factory` (both). Every environment is the oracle's from-scratch `world_env` plus named
  extras; `BH_HOME`/`BH_CONFIG`/`BH_HQ`/`HOME` all point into scratch. The real `~/.beadhive`, the
  real HQ and the factory install were never read, written or executed. The harness refuses to
  build a world outside a fence, so the invoker exports `BH_HERMETIC_FENCE=1` for the build
  (the scripts no longer set it; the first runs did, which changes nothing in the shim: `env.rs`
  only allow-lists the name). It is a marker here, not a real fence: everything ran in scratch.
* **Timing.** `time_commands.py`, bh-37jb2y's scheme (1 warm-up + 11 timed, p50 and p90 here,
  bh-37jb2y reported p95), each side once: Python = same shim with `BH_NATIVE=0`; native = shim
  default. Each run under the light flock and the load gate (`m3-lightgate.sh`, load5 <= 16 at
  start); the shim runs in the hive's main checkout as cwd.
* **Native or delegated?** For every command the script runs the shim with the payload
  unreachable (`BH_SHIM_DEV_CHECKOUT=/nonexistent-payload`) and compares stdout and exit code with
  the Python reference run. Equal means the native path answered; a delegation to a missing
  payload exits 73.
* **Invocations.** `count_shapes.py` is `count_invocations.py` (same tokeniser, same de-duplication;
  it imports that file's helpers) over the **last 14 days, 2026-11-29 13:06Z to 2026-12-13 13:06Z**,
  and additionally keeps each call's shape: command words and flag **names**, every other token
  reduced to `P`. No argv value is stored: the per-call key is reduced the same way
  (`safe_key`; `sanitise_counts.py` applies the same rule to a counts file after the fact, which
  is how the committed `counts.json` was cleaned without re-reading transcripts).
  `classify_shapes.py` rebuilds a runnable argv per
  shape with planted values and runs it through the shim in the HQ-less and the factory-like world.
  `rank_after.py` is `rank.py`'s method (count x p50; `M` measured, `T` transcript gap, `F` floor).

**Load conditions (this host is shared and was not quiet).** Load average (1/5/15 min) around the
three section 1 timing runs: Python run 3.8/5.8/8.1 before, 2.7/2.8/5.1 after; native run
2.7/2.8/5.1 before, 1.9/2.5/4.5 after; factory-like run 1.9/2.5/4.5 before, 2.7/2.9/3.8 after.
The interleaved re-checks and single-factor runs ran at load5 3.6-8.6. The section 2 probes (which
only decide native or delegated, not time) ran at load5 7.4-10.8. The section 1b config-write runs
ran at load5 7.8-8.4. These are **not** quiet-host numbers; bh-37jb2y's were at load 2.1-2.4.
Absolute seconds are comparable only roughly across the two spikes (different host load, installed
0.42.5 versus this checkout); the within-spike ratios are the reliable part.

## 1. Per command, before and after

| command | bh-37jb2y Python p50/p95 (s) | Python now, BH_NATIVE=0 p50/p90 (s) | native, HQ-less p50/p90 (s) | native answered? | factory-like p50/p90 (s) | native answered (factory-like)? |
|---|--:|--:|--:|:-:|--:|:-:|
| `bh --version` | 0.109 / 0.133 | 0.239 / 0.275 | 0.003 / 0.005 | native | 0.004 / 0.005 | native |
| `bh config get` | 4.18 / 4.70 | 3.150 / 3.478 | 0.006 / 0.008 | native | 2.780 / 2.898 | delegated |
| `bh hive context --hook-json` | 4.30 / 4.60 | 3.215 / 3.338 | 0.016 / 0.016 | native | 2.928 / 3.097 | delegated |
| `bh hive context (text)` | - | 3.188 / 3.274 | 0.014 / 0.015 | native | 2.685 / 2.828 | delegated |
| `bh worktree path` | 3.95 / 4.75 | 3.237 / 3.497 | 0.012 / 0.013 | native | 2.953 / 3.250 | delegated |
| `bh bd show` | 2.80 / 3.31 | 2.187 / 2.261 | 0.467 / 0.498 | native | 1.658 / 1.910 | delegated |
| `bh bd show --json` | - | 2.338 / 2.539 | 0.537 / 0.556 | native | 1.644 / 1.898 | delegated |
| `bh bd comments` | 2.78 / 3.20 | 2.049 / 2.291 | 0.359 / 0.382 | native | 1.722 / 1.919 | delegated |
| `bh bd comments --json` | - | 2.068 / 2.323 | 0.353 / 0.371 | native | 1.642 / 1.867 | delegated |
| `bh bd list --limit 5` | 3.16 / 3.49 | 2.237 / 2.525 | 0.580 / 0.614 | native | 1.575 / 1.750 | delegated |
| `bh bd list --json` | - | 2.219 / 2.374 | 0.558 / 0.570 | native | 1.608 / 1.751 | delegated |
| `bh bd search` | - | 1.994 / 2.379 | 0.328 / 0.356 | native | 1.683 / 1.932 | delegated |
| `bh bd search --json` | - | 2.059 / 2.183 | 0.399 / 0.419 | native | 1.766 / 1.857 | delegated |
| `bh work issue` | 4.80 / 5.07 | 3.447 / 3.613 | 0.503 / 0.517 | native | 2.284 / 2.422 | delegated |
| `bh work issue --json` | - | 3.317 / 3.473 | 0.573 / 0.614 | native | 2.406 / 2.608 | delegated |
| `bh work brief` | 4.81 / 5.24 | 3.465 / 3.667 | 0.553 / 0.586 | native | 2.268 / 2.629 | delegated |
| `bh work ready` | 5.30 / 5.52 | 3.264 / 3.503 | 0.430 / 0.442 | native | 2.314 / 2.497 | delegated |
| `bh work ready --json` | - | 3.320 / 3.546 | 0.398 / 0.412 | native | 2.236 / 2.450 | delegated |
| `bh work list --status open` | - | 3.421 / 3.861 | 0.606 / 0.636 | native | 2.323 / 2.465 | delegated |
| `bh work list --json` | - | 3.351 / 3.377 | 0.573 / 0.595 | native | 2.283 / 2.482 | delegated |
| `bh work show (stays Python)` | 5.74 / 6.65 | 3.620 / 3.740 | 3.560 / 3.969 | delegated | 2.303 / 2.540 | delegated |

p50/p90 in seconds. "bh-37jb2y" column is the old table's p50/p95 for the same command where it
had one. `bh work show` is not a M3 port; it is the control row.

### 1b. Host-level `config set` / `config unset`

Measured separately because they write the host config: one planted `config-host` world per side
(`time_config_writes.py`), the config file restored to its template bytes before every call
(outside the timed span) so writes never accumulate, same 1 warm-up + 11 scheme, each side once
under the light lock and load gate. The payload-unreachable proof is "exit 0, same stdout and same
resulting config bytes as the `BH_NATIVE=0` reference, and the file did change".

| command | Python, BH_NATIVE=0 p50/p90 (s) | native p50/p90 (s) | native answered? |
|---|--:|--:|:-:|
| `bh config set` (int value) | 3.580 / 3.707 | 0.018 / 0.023 | native |
| `bh config set` (string value) | 3.326 / 3.509 | 0.020 / 0.024 | native |
| `bh config set --scope host` | 3.316 / 3.606 | 0.018 / 0.023 | native |
| `bh config unset` | 3.167 / 3.259 | 0.019 / 0.023 | native |
| `bh config unset --scope host` | 3.285 / 3.462 | 0.022 / 0.025 | native |

A host-level write drops from about 3.2-3.6 s to about 20 ms (about 150-200x) when the host has no
HQ
checkout or `hq` section. These worlds are HQ-less, so this is the ceiling; the factory-like
conditions of section 2 were not re-measured for writes (the same config loader decides, so the
expectation is delegation). In the window, `config unset` was never called and `config set` was
called 10 times, **all delegated even HQ-less**: 8 were `--help` (delegated by design) and 2
`--scope` calls whose argv could not be rebuilt faithfully (counted as delegated). The writes are
therefore too rare to move the shares in section 3 (10 of 5,819 calls).

* **Native answered what the table lists.** In the HQ-less world all 20 read-side command shapes in
  the table were answered by the shim itself (payload unreachable, stdout and exit code equal to
  Python), and the control `work show` delegated (exit 73), as expected. The five host-level
  write shapes of section 1b were also answered natively, in their own planted world.
* **Per call, HQ-less:** `config get`, `hive context`, `worktree path` and `--version` drop from
  3.2 s (0.24 s for `--version`) to 3-16 ms. `bd show/comments/list/search` and `work
  issue/brief/ready/list` drop from 2.0-3.5 s to 0.33-0.61 s (about 5-8x); the floor there is the
  `bd` exec itself (0.30 s measured directly in bh-37jb2y) plus a debug shim.
* **The ADR expectation (about 4.5 s to about 0.35 s) is only half confirmed.** The 0.35 s end holds
  for the `bd`-bound commands once the debug shim and `bd` are accounted for (0.33-0.61 s) and is
  beaten by the commands that need no `bd` (under 20 ms). The 4.5 s start did not reproduce on
  this host: the Python side was 3.2-3.5 s for the work verbs and 2.0-2.3 s for the `bd` verbs
  here, against 4.8-5.3 s and 2.8 s in bh-37jb2y. Likely contributors: a different host load, a
  newer payload, and a checkout `.venv` versus an installed tool; not isolated. The saved time per
  call is therefore about 2.7-3.2 s (work verbs, config) and 1.7 s (`bd` verbs), not 4 s.
* `--version` is a special case: Python via the shim is 0.24 s (bh-37jb2y's installed entry point:
  0.11 s), native 3 ms.

## 2. What delegates on a real host

Same 21 commands, payload unreachable, planted worlds, one condition at a time
(`results/probe-*.json`):

| Condition (planted) | Shapes answered natively (of 21) | What delegates |
|---|--:|---|
| none (HQ-less, the best case) | 20 | only `work show` |
| `BH_DEV` set | 1 | everything except `--version` |
| a dummy HQ checkout dir at `<BH_HOME>/hq` | 1 | everything except `--version` |
| `hq:` section in the host config | 1 | everything except `--version` |
| `BH_DEBUG=1` | 1 | everything except `--version` |
| `BH_BD_PASS_ENABLED=1` | 1 | everything except `--version` |
| a non-CLOEXEC fd 7 inherited | 12 | the eight `bh bd` shapes and `work show`; config, hive, worktree and `work` verbs stay native |
| `BH_NATIVE=0` | 0 | everything, `--version` included |

These match the source: `Env::startup_doubt` allow-lists `BH_*` names (`BH_DEV`, `BH_DEBUG`,
`BH_BD_PASS_ENABLED` are not on the list), and the native config loader delegates whenever an HQ
checkout exists or the host has an `hq` section, because the signed fleet layer can then affect
the answer. Every native verb but `--version` reads the config, so one condition delegates the lot.

**Factory-like world** (HQ dir + `hq: {}` section + `BH_DEV=dummy`, last three columns of the table
above): the shim answers only `--version` natively; all 20 other shapes delegate. The effective
per-call time is the delegated Python time, **1.6-3.0 s**, with no native win (for example `work
issue` 2.28 s, `config get` 2.78 s, `bd show` 1.66 s). That is the realistic factory number for
every command but `--version`.

One surprise, reproduced in interleaved re-runs (`results/timing-recheck-*`, `timing-iso-*`): the
delegated Python path in the factory-like world is **0.5-1.0 s faster** than the Python path in the
HQ-less world (`work issue` 2.3-2.5 s versus 3.3-3.5 s). Single-factor runs put it on the planted HQ
checkout directory alone (`work issue` 2.50 s with only the HQ dir, 3.34 s with only `BH_DEV`,
3.28 s with only the `hq:` section). A host without an HQ checkout apparently makes Python do
extra work; the cause was not isolated. The planted HQ is a bare directory, not a real
checkout with a signed fleet layer, so the true factory delegated cost may be higher.

## 3. Invocation share

**(a) Static share, from the build.** The build's own line: wire 2.44.0, 299 of 309 operations
fall back to Python (96.7 %), **10 native-owned** (3.2 %): `bd`, `config.get`, `config.set`,
`config.unset`, `hive.context`, `work.brief`, `work.issue`, `work.list`, `work.ready`,
`worktree.path` (`bd` is one operation covering all four read verbs; `--version` has no catalog
operation). The brief's "9" is this list without `config.set`/`config.unset` counted separately.

**(b) Projected share over a new window** (transcripts, 2026-11-29 to 2026-12-13: 978 files, 43,994
`Bash` calls, **5,819 `bh` invocations**, 1,680 from main sessions and 4,139 from seats; 19.4 h of
`bh` wall time by count x p50). 3,158 of them belong to an owned family. Each shape was classified
by running the shipped shim (payload unreachable, planted values, equal-to-Python check):

| Scenario | Native-answered calls | Invocation share | Wall-time saving (rank.py method) |
|---|--:|--:|--:|
| HQ-less host, none of the delegating env vars (ceiling) | 2,325 | **40.0 %** | **1.66 h of 19.42 h = 8.6 %** |
| The factory as configured (HQ present, `BH_DEV` set) | 129 (`--version` only) | **2.2 %** | **0.01 h = 0.04 %** |

HQ-less breakdown by command: `work issue` 1,239, `work brief` 255, `bd show` 252,
`--version` 129, `bd comments` 125, `config get` 121, `work list` 58, `work ready` 58,
`worktree path` 40, `bd search` 31, `bd list` 13, `hive context` 4. Of the 3,158 owned-family calls,
833 delegate even HQ-less: the mutating `bd` verbs, 610 (`update` 237, `comments add` 150, `dep`
76, `note` 73, `create` 57, `close` 17); 120 whose argv cannot be rebuilt faithfully (extra
positionals or an unmodelled flag value), counted as delegated; and 103 other delegated calls
(`--help` forms and other unowned `bd` verbs: `config get` 14, `config set` 10, singular `bd
comment` 13, bare `bd` 10, `bd gate/children/defer/dolt/sync/sql/label/set-state/config` 35,
`bd show/search/ready` 14, `work list/issue` 6, `--version` with an extra token 1). So 40.0 % is
a lower bound (at most 42.0 % if all 120 were native). The saving uses the measured native p50 per
command (the
table in section 1) and `T` p50s from the new window for unmeasured keys; the window's wall time
is dominated by `work claim/approve/resume/refine/assign` (about 54 % together), which M3 does not
touch.

**Reading this honestly.** The planted values stand in for real ones: real calls on beads that
do not exist, or on hives the shim cannot resolve, take error paths this probe did not exercise.
The factory scenario assumes every seat shell exports `BH_DEV` and the host is bound to HQ; I
could not verify which seats export it (names only: none of the `BH_*` names are set in this
developer shell). `hive context` shows 4 calls because hook runs are not transcript tool calls;
its real rate is one per session start.

**(c) Measured share is future work.** The per-invocation counter (`bh-fveysw`,
`BH_NATIVE_COUNTER`, `scripts/native-fallback-share.py`) has merged into the M3 container but is
not yet released or installed, so it is off on the factory. Once a release carrying it is
installed, enable it **per `BH_HOME`** with a marker file; `BH_NATIVE_COUNTER=1` forces it on for
one process and `BH_NATIVE_COUNTER=0` forces it off (it overrides the marker). The counter creates
nothing while off, so create the directory too:

```sh
mkdir -p <BH_HOME>/native && : > <BH_HOME>/native/counter.on
```

On the factory `~/.beadhive` is a symlink to `/data/bees/beadhive`, so one marker covers every
process. Let it run for a window, then read it once (pass the one path; never add both spellings,
they are the same home and would double-count):

```sh
python3 scripts/native-fallback-share.py --home /data/bees/beadhive          # human report
python3 scripts/native-fallback-share.py --home /data/bees/beadhive --json   # machine-readable
```

It prints the static share and the invocation share (delegated / (native + delegated)) per
operation and overall, from `<BH_HOME>/native/invocations.log`; it exits 1 on a missing log.
Compare that number with the 2.2 % / 40.0 % projections above.

## 4. Findings and recommendations

### Measured

1. With no HQ and none of `BH_DEV`/`BH_DEBUG`/`BH_BD_PASS_ENABLED`, all 20 read-side shapes in the
   table are answered natively and byte-equal to Python: 3-16 ms for config, hive context,
   worktree path, 0.33-0.61 s for the `bd`-bound reads, against 2.0-3.5 s through Python on the
   same host. Host-level `config set`/`unset` are native too (about 20 ms against 3.2-3.6 s).
2. Any one of an HQ checkout, an `hq` section, `BH_DEV`, `BH_DEBUG` or `BH_BD_PASS_ENABLED`
   sends every native command except `--version` to Python. On the factory-like world the
   effective time is the Python time (1.6-3.0 s); there is no gain.
3. A leaked non-CLOEXEC descriptor makes only the `bh bd` family delegate.
4. `work show` (128 calls in the window) and the mutating verbs stay Python by design.

### Projected (not measured on the factory)

1. Share of invocations answered natively: about 40 % on an HQ-less host, about 2 % on the
   factory as configured. Saving: 1.66 h of 19.4 h (8.6 %) in the ceiling case, about zero on the
   factory.

### Recommendations

* **The factory gain is gated on two things, neither inside M3's ports.** (i) The fleet-layer /
  HQ authority port (M4 tier 1) so the config loader can answer when an HQ checkout or `hq`
  section exists. (ii) A `BH_DEV` (and a decision on `BH_DEBUG` / `BH_BD_PASS_ENABLED`) allow-list
  follow-up: if seat shells export `BH_DEV` for identity, the allow-list alone turns every native
  verb off, whatever the HQ state. Both are the same shape of change as the existing
  `ALLOWED_BH_VARS` entries, but `BH_DEV` feeds identity resolution, so it needs a deliberate port
  rather than an allow.
* Enable the counter (`bh-fveysw`) on the factory the moment it ships, and re-read this table from
  `native-fallback-share.py` instead of from transcripts; that answers the `BH_DEV` question
  with data.
* Treat the 4.5 s to 0.35 s headline as an HQ-less number. For the factory, quote the delegated
  1.6-3.0 s until (i) and (ii) land.
* Python startup is still the cost of every delegated call; the lazy-import finding from
  bh-37jb2y remains the lever for the delegated majority, including the 833 owned-family calls and
  the heavy `work` verbs.

## Limits

Debug shim (a release shim should be faster only in its own few milliseconds; the `bd` exec
dominates). Planted values and a planted hive of four beads (a real hive's `bd` calls are slower).
A bare-directory HQ stand-in. One window, one host, lexical shell parsing (as bh-37jb2y).
`count_shapes.py` loads bh-37jb2y's helpers by `exec` of the file text up to its `def main():`,
which
breaks if that file's layout changes (known, not fixed). Counts
here are about 2.5x bh-37jb2y's because more seats ran (4,139 seat calls). No quiet-host
numbers; load is stated in the Method section for every timing and probe table. Transcript content
was read for counts and command shapes only;
nothing from it is quoted.
