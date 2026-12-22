# Spike `bh-mt5boi` — a convention-check port, its built-in default, and Actual AI as an adapter

**Bead:** `bh-mt5boi` · **Seat:** `dev/plugx` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-6x6h2x` (rules registry, repo-policy key, review attestation gate and
convention-check port; Actual AI plugin: build, defer or no), under spike molecule `bh-n2i3i5`.
Sibling spikes, both merged into this tree: `bh-si8qhh` (registry schema, repo-policy key) and
`bh-qiehr2` (review attestation gate).

All paths are relative to this tree (base `205e4773d`). Prototypes and raw outputs are in
[`artifacts/bh-mt5boi/`](artifacts/bh-mt5boi/). Actual AI is the operator's suggestion (the
`bh-n2i3i5` description); nothing here was tried before this spike. Every claim carries one
evidence level:

- **[measured]**: run on the factory for this spike on 2026-12-22, reproducible from the
  artifacts;
- **[vendor docs]**: the vendor's README, `--help` output, plugin manifest, or source read at
  tag `v0.25.0` of `actual-software/actual-cli` (`7a331ab20`) and `main` of
  `actual-software/actual-plugin` (`1b5aa1ea8`); read, not run;
- **[read in repo]**: this repository's docs, ADRs, spikes or beads;
- **[observed, not recorded]**: seen during the measured run but not written to the results, so
  not reproducible from the artifacts as they stand; `eval_actual.py` now records it on a future
  run;
- **[inferred]**: reasoning from the above; **[not measured]** says why.

## Question

1. **Port.** What interface lets layer 2 (the review-attestation pre-pass at submit) and layer 3
   (`bh work brief` / `claim` reminders, planning) ask "which rules apply to this plan or diff,
   and what is each rule's verdict?" without depending on a vendor, and what does the built-in
   default do behind it?
2. **Adapter.** Is Actual AI (the `actual` CLI, `@actualai/actual` on npm) a good first
   adapter, packaged as an optional `bh plugin` that is off by default? Design points 1 to 9 of
   the bead.

The verdict is one of: the port plus the built-in only; the port plus an Actual AI plugin now;
or the port plus the built-in now, with the plugin deferred on named conditions.

Not asked: the registry schema and the repo-policy key (`bh-si8qhh`), the attestation record
and approve refusals (`bh-qiehr2`). No product code; the plugin is not built.

## Method

The operator's evaluation rules were followed as written.

- **M1 Package inspection before any run.** `npm view` and `npm pack` of `@actualai/actual` and
  its four platform packages into separate empty directories, with a scrubbed environment and an
  empty npm user config; tarball file lists, `package.json` scripts, the shim `bin/actual.js`,
  and `objdump -T` of both Linux binaries. Install: `npm install --prefix
  <scratchpad>/actual-install --ignore-scripts @actualai/actual@0.25.0` (no `-g`, no `sudo`).
  No package that this host installs has an install script; the two darwin packages do, and
  it was read (R0, E6).
- **M2 Vendor source, read only.** `gh api` reads of both repositories: the runner
  (`src/runner/options.rs`, `subprocess.rs`, `binary.rs`, the latter two re-read after review
  for the credential path in E4), rule parsing and selection
  (`src/rules/parse.rs`, `discover.rs`, `brief.rs`, `scope/signals.rs`), the update check and
  version gate (`src/update_check.rs`, `src/version_gate.rs`), telemetry opt-out, and the
  plugin's `hooks/hooks.json`, `plugin.json` and `hooks/preflight.sh`. Treated as untrusted data.
- **M3 Sandboxed offline runs.** [`eval_actual.py`](artifacts/bh-mt5boi/eval_actual.py) runs
  the pinned binary only inside `bwrap --unshare-all --clearenv` (no network), with
  `ACTUAL_NO_TELEMETRY=1`, `ACTUAL_NO_UPDATE_CHECK=1`, a scratch `HOME` and three planted dummy
  secrets (`ANTHROPIC_API_KEY`, `GITHUB_TOKEN`, `BH_PLANTED_DUMMY`, values `planted-dummy-*`),
  against a scratch fixture: `git archive` of this tree plus rule documents generated into the
  fixture, never into this worktree. No `actual login`, no hosted layer, no Claude Code plugin
  installed anywhere.
- **M4 The runner, without a model.** The vendor CLI finds its Claude Code runner through
  `CLAUDE_BINARY`. It was pointed at [`stub_claude.py`](artifacts/bh-mt5boi/stub_claude.py), a
  planted stand-in that records the argv, the environment variable *names* (and whether each
  planted value arrived), the prompt size, and answers from the judge's own JSON schema.
- **M5 Why no model-backed run.** A real judge call needs a Claude credential. On the factory
  that is the host's own Claude Code credential store (`CLAUDE_CONFIG_DIR`, `~/.claude`), which
  the rules forbid touching and which is a host secret; no dedicated, planted-safe API key
  exists. So detection, false alarms and model latency are **[not measured]**, rather than
  loosening the launch. E4 names the launch that would make such a run safe.
- **M6 The ADR mapping.** [`adr_to_actual_rules.py`](artifacts/bh-mt5boi/adr_to_actual_rules.py)
  renders the `## Policies` entries of `docs/design/*-adr.md` as `.actual/rules/*.md`
  documents, using `bh-si8qhh`'s parser so both spikes count the same entries.
- **M7 The 2026-12-21 corpus.** The 24 bead merges of that Pacific day from `bh-qiehr2`'s
  [`results/load.md`](artifacts/bh-qiehr2/results/load.md), plus `bh-atzrge` (merged 2026-12-20,
  the validator release-ordering case). Each is the bead's `chore(merge): bead` bubble against
  its first parent.
- **M8 Maintainers.** [`maintainers.py`](artifacts/bh-mt5boi/maintainers.py): read-only
  `gh api` and `npm view`; accounts are numbered, not named.
- **M9 Port prototype.** [`convention_port.py`](artifacts/bh-mt5boi/convention_port.py): the
  port's types and protocol, the built-in `RegistryChecker`, and an `ActualCliAdapter` sketch
  that maps the vendor's JSON (exercised on a recorded output shape and on synthetic shapes
  only; nothing runs the vendor).
- **Selftests.** `adr_to_actual_rules.py selftest` (12 cases), `convention_port.py selftest`
  (67, one of them a sweep of 1,584 adapter runs), `eval_actual.py selftest` (19),
  `maintainers.py selftest` (7); all pass, recorded in
  [`results/selftest.md`](artifacts/bh-mt5boi/results/selftest.md). Results:
  [`results/actual-eval.md`](artifacts/bh-mt5boi/results/actual-eval.md) (R0 to R6) and
  [`results/maintainers.md`](artifacts/bh-mt5boi/results/maintainers.md).
- **Cleanup.** The scratch install, the npm cache, the fixtures and the stub logs were deleted
  after the final run (Recommendation, last section).

## Evidence

### E0 Outcome table: Actual AI on design points 1 to 9

| # | Design point | Outcome | Evidence level | Detail |
|---|---|---|---|---|
| 1 | Our `docs/design/*-adr.md` map to `.actual/rules/` without moving | **Yes for the 43 Policies entries** (43 documents, 0 warnings, source path left in `docs/design/`). **No for the 68 prose ADRs** (6 uppercase MUST, SHOULD or SHALL in total; 555 in any case, as prose). Lost in the mapping: change types, the git-glob dialect, SHOULD rules in briefs | measured; vendor docs for the causes | E2 |
| 2 | Detection on the 2026-12-21 cases, false alarms on clean diffs | The needed rule reaches the judge in 4 of 4 cases. Whether the judge flags it: **not measured**. False-alarm rate: **not measured**; the exposure is 12 or 13 rules per bead that has no judgment item | measured (routing); not measured (verdicts) | E3 |
| 3 | Latency and tokens per check, at about 10 parallel agents | Input median 170 KB (about 43k tokens), max 1.6 MB, up to 13 calls per bead-level check. CLI overhead for 10 at once: 0.33 s. Model latency **not measured**; the vendor budgets 150 s per check | measured (bytes, CLI time); inferred (tokens); vendor docs (budget) | E4 |
| 4 | The headless runner under our narrow allow-list launch and the fence | Its judge call grants no tools (`--tools ""`), narrower than our allow-list. But it passes its whole environment to the runner, can add the parent Claude Code session's sign-in credential to it, and an API key in the environment switches it to a direct HTTPS runner. The offline parts run in `bwrap --unshare-all`. A model run under our rules: **not measured** (it needs a host secret) | measured; vendor docs (credential); inferred (broker launch) | E4, M5 |
| 5 | Maintainer activity and bus factor, against rust-anything | Organization-owned; 14 active accounts on the CLI in 90 days; 2 accounts make half the commits (rust-anything: 1 maintainer). Releases every few days | measured; read in repo (comparison) | E5 |
| 6 | glibc 2.39 on the factory, the Mac and the bead frames | Linux needs `GLIBC_2.39`, above bh's 2.34. The factory (2.41) runs it. The Mac gets darwin builds, ad hoc signed and not notarized; not run there. Today's bead frames: OS not in the repo | measured (factory, binaries); read in repo; not measured (Mac, frames) | E6 |
| 7 | Hook scope: developer and reviewer seats only | Their plugin hooks every session it is enabled in, and self-updates at session start by default. Seat scoping is possible through bh-managed config, but the adapter should call the CLI from `submit` and `review` and install no hooks | vendor docs; read in repo; inferred | E8 |
| 8 | How overrides map to attestation records | **They do not.** A session override is guarded by a TTY and environment-marker check that the vendor calls not airtight, and its log has no tree, bead, actor or signature. It can never stand in for `bh-qiehr2`'s operator-signed waiver | measured (refusals, log keys); vendor docs | E7 |
| 9 | The org layer in HQ config, not their hosted app | **Yes.** The CLI reads any rules directory (`--rules-dir`), so HQ's org layer can be rendered beside the repo layer for each check, with no `actual login`. Caveat: the vendor's version gate looks up npm weekly whatever `ACTUAL_NO_UPDATE_CHECK` says | measured (offline); vendor docs (gate) | E8 |

### E1 What the vendor docs claimed, against what was found

| Claim (bead description) | Found | Level |
|---|---|---|
| version 0.19.2 | npm resolves `latest` = **0.25.0** (published 2026-12-21); 0.19.2 is from 2026-12-02, six minor releases earlier. Pinned and evaluated: 0.25.0, integrity `sha512-+y8d7UrP…OPqhBw==` (shim) and `sha512-M1/uhU+a…lh3bxw==` (linux-x64), binary sha256 `aa4feff6…eea5` (R0) | measured |
| MIT | the CLI is MIT; the Claude Code plugin is **Apache-2.0** | measured (`gh api`) |
| glibc 2.39 or newer on Linux | both Linux binaries reference `GLIBC_2.39` (`pidfd_spawnp`, `pidfd_getpid`) | measured |
| `plan-check`, `impl-check`, `rules brief --file`, `adr new` / `check` | all present in 0.25.0; `impl-check` also has `--selection-only`, `--no-rank`, `--rules-dir`, `--json` | measured (`--help`) |
| ADRs in `docs/adr/`, rules in `.actual/rules/` | the checks read only rule documents, from `.actual/rules/` or `--rules-dir`; `adr check` reads `docs/adr/` | measured (rules), vendor docs (`adr`) |
| local first, optional hosted org layer | the checks ran signed out and offline; but a weekly registry lookup by the version gate is not turned off by `ACTUAL_NO_UPDATE_CHECK` (E8) | measured, vendor docs |
| logged overrides the agent cannot clear | the vendor's own help calls the check "real but not airtight" (E7) | vendor docs, measured refusal |
| runs through the Claude Code CLI | default runner `claude-cli`; also `anthropic-api`, `openai-api`, `codex-cli`, `cursor-cli`, probed automatically (E4) | measured |

### E2 Design point 1: the ADRs map without moving, but only the Policies format maps

[measured, R1] `docs/design/` has 73 `*-adr.md` files: median 320 lines, the longest 2,565; 19
have an Amendment heading. Five have a `## Policies` section with 43 entries (15 deterministic,
18 review-attestation items, 10 reminders; the four ADRs `bh-qiehr2` counted give its 14 / 11 /
10, plus the review ADR's 1 / 7 / 0). Rendered one document per policy, `actual rules ls`
reads 43 documents, 43 rules, 0 warnings, 0 errors; each document's
`metadata.actual.source.path` names the ADR under `docs/design/` with its sha256, so no ADR
moves and the rule files are generated, not authored.

What does not map:

- **The 68 prose ADRs.** They contain 6 uppercase MUST, SHOULD or SHALL keywords in total; the
  same words in any case occur 555 times, as ordinary prose ("bh must refuse ...") [measured,
  `census`]. So the prose ADRs do state obligations, but not in a form a parser can tell from
  narrative or from quoted alternatives. Their decisions would need to be rewritten as policies
  by hand; nothing mechanical maps them. `actual adr` commands work on `docs/adr/` only
  [vendor docs].
- **Change types.** A rule document's scope is paths and languages only [vendor docs:
  `parse.rs`]. Over the 24 beads the vendor's selection is a superset of the built-in's: it adds
  INT-6 (scoped to deletions) on all 24, INT-7 (moves and deletions) on 1, and drops nothing
  [measured, R3].
- **Glob dialect.** Matching uses the `glob` crate with default options, so `*` crosses `/`
  [vendor docs: `scope/signals.rs`]. INV-2's `src/beadhive/*.py` therefore reaches
  `src/beadhive/modules/config/contracts.py` (R2: 8 of 10 probe paths agree; the 2 others
  differ by INV-2 only; and INV-2 is extra on 3 of the 24 beads) [measured]. The same widening
  `bh-si8qhh` E4 measured for `fnmatch`.
- **SHOULD rules are never briefed.** `rules brief` carries MUST and MUST NOT only
  [vendor docs: `brief.rs`; measured: R2]. INT-4, INT-5, INV-6 and REV-8 would never reach a
  developer as a reminder.
- **Granularity.** One document per ADR hands the judge every rule of every matched ADR:
  median 43 rules per bead, against 27 per policy [measured, R3]. One document per policy is
  required.
- **Status.** The vendor's statuses are `accepted` and `draft`, and a draft is read by no check
  [vendor docs: README]. The generator therefore marks every entry `accepted` [measured],
  although the ADRs are `Proposed`, which misstates them [inferred].

### E3 Design point 2: the rules reach the judge; detection is not measured

[measured, R3] On all four incident changes, the rule a reviewer needed is in the set handed to
the judge, kept as *covering* (a declared path matches a changed file), not by word match:

| Case | Bead | Rule needed | Handed to the judge | Verdict |
|---|---|---|---|---|
| Missing reader floor | `bh-k4g7z0` | CFG-1, CFG-7 | both | not measured |
| Unmarked repo read | `bh-7yqvzp` | INV-1 | yes | not measured |
| Validator release ordering | `bh-atzrge` | TRU-3, TRU-4 | both | not measured |
| Overstated ADR numbers | `bh-vzvy5c` | REV-4, REV-1 | both | not measured |

This is necessary, not sufficient: whether the judge returns `conflicting` is the model's
answer [not measured, M5]. The built-in default selects every one of these rules too (R3,
last column) [measured]: both selections come from the same globs.

False alarms: **[not measured]**. What was measured is the exposure: on the 7 beads of the day
with no judgment item in `bh-qiehr2`'s registry (detectors on), the vendor still hands the
judge 12 or 13 rules each (6 to 9 of the 28 judgment and reminder documents), because eight
rules (seven MUST, one SHOULD) are scoped to `**` and reach every diff [measured, R3].
Over all 24 beads the judge gets median 27 rules (max 41); `bh-qiehr2`'s detectors cut the
judgment items to a median of 3.5 [read in repo].
Each extra rule is one more chance of a false `conflicting` [inferred].

### E4 Design points 3 and 4: input size, latency, and the runner launch

**The launch** [measured, R4]: every judge call is

```text
claude --print --model claude-sonnet-5-5 --max-turns 2 --output-format stream-json --verbose
  --effort low --dangerously-skip-permissions --no-session-persistence --strict-mcp-config
  --settings {"disableAllHooks":true} --tools "" --json-schema <schema>
```

with the diff and rules on stdin. `--tools ""` grants no tool at all, narrower than a
`Read,Grep,Glob` allow-list; `--dangerously-skip-permissions` then has nothing to permit. No
`--max-budget-usd` is passed on this path. A pre-flight `claude auth status --json` came first
[observed, not recorded: in the stub's call log, which R4 did not render].

**The environment is passed through whole** [measured]: the runner received every variable of
the vendor process, including the three planted secrets with their values unchanged
(`ANTHROPIC_API_KEY`, `GITHUB_TOKEN`, `BH_PLANTED_DUMMY`). The vendor CLI removes only
`CLAUDECODE` and `CLAUDE_CODE_ENTRYPOINT` from what it passes on [vendor docs: `subprocess.rs`].
So bh must scrub the environment before it starts `actual`; the vendor will not.

**It can also add a credential** [vendor docs: source read of `src/runner/binary.rs` and
`subprocess.rs` at v0.25.0, not run]. On every runner start, when no Claude Code sign-in token
(`CLAUDE_CODE_OAUTH_TOKEN`) is set, the CLI looks for the Claude Code session that started it
(named by `CLAUDE_PID`), takes that session's sign-in token from it, and sets it on the runner. It
stands down when the token is already set, when Claude Code's subprocess scrub
(`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`) is on, or when `CLAUDE_PID` is unset or names no ancestor
process, which is what the pid-namespace mitigation (Recommendation R3) relies on. The vendor's
purpose is a hook-run check that works for a token sign-in; for bh it means scrubbing what bh
passes is not enough, because a seat session's own credential can reach the runner without bh
passing it [inferred]. The measured runs
could not take this path: `--clearenv` dropped `CLAUDE_PID` and `--unshare-all` gave the vendor
its own process namespace [inferred from the launch].

**Runner probing follows the environment** [measured]: with no `claude` on `PATH` and the
planted `ANTHROPIC_API_KEY` present, `impl-check` chose the `anthropic-api` runner and tried
`https://api.anthropic.com/v1/messages` with the diff (blocked by the sandbox; exit 6,
`check_failed`). Without that key: exit 6, `no_runner`. An API key in a seat's environment would
silently move the code to a direct HTTPS call [inferred].

**Fail-open by default** [measured]: a check that could not run exits 6, and so does `--strict`;
in hook mode "every failure degrades to fail-open" [vendor docs: `impl-check --help`].

**Input size** [measured, R4]: on the 24 bead merges, a check sends median 5.5 runner calls
(max 13) and median 170,373 bytes of prompt plus schema (max 1,609,049); about 43k tokens median
and 400k max at 4 bytes per token [inferred conversion]. All 24: 10,474,581 bytes, about 2.6M
tokens. These are whole-bead diffs. The plugin runs `impl-check` at the end of every turn
[vendor docs: `hooks.json`, `Stop`], so a seat pays a turn's diff once per turn [inferred].

**Latency** [measured, R5, CLI side only]: 10 concurrent checks of `bh-k4g7z0` (60 runner calls)
finished in 0.33 s with the stub (the recorded run; it varies by a few hundredths), and
selection alone takes 0.04 s median per bead. Model latency: [not measured]. The vendor's own
budget is 150 s per check (`CHECK_BUDGET`), and its code notes
"a 60-rule batch spent over 90 seconds in extended thinking"; the plugin's plan and Stop hooks
allow 200 s [vendor docs]. At 10 parallel agents the model calls dominate; bh's validation
slots do not throttle them [inferred].

**Under our narrow launch and the fence** [inferred, not run with a model]: the offline parts run
inside `bwrap --unshare-all` unchanged [measured]. A safe model run needs a launch where the
vendor process has no network and no credential, and a `CLAUDE_BINARY` shim forwards only the
prompt and schema over a local socket to a broker outside the sandbox. The vendor process starts
with `CLAUDE_PID` unset, `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`, and in its own process (pid)
namespace, so no ancestor session is visible to it. The broker runs `claude -p` with
`--tools ""`, no `--dangerously-skip-permissions`, `--max-turns 2`, a `--max-budget-usd` cap, a
scratch `CLAUDE_CONFIG_DIR` and a dedicated credential. That was not built; M5 says why it was
not improvised.

### E5 Design point 5: maintainer activity and bus factor

The two vendor columns are [measured, `results/maintainers.md`, 90 days to 2026-12-22]; the
rust-anything column is [read in repo: `bh-y2pzwq`, `rust-front-end-python-payload-adr.md`], not
re-measured.

| | `actual-cli` [measured] | `actual-plugin` [measured] | rust-anything, for comparison [read in repo] |
|---|---|---|---|
| Owner | organization | organization | one person |
| Commits in 90 days | 852 | 377 | |
| Accounts with a commit | 14 | 20 | 1 maintainer |
| Fewest accounts with half the commits | 2 | 2 | 1 |
| Top four accounts | 32 %, 25 %, 21 %, 16 % | 29 %, 26 %, 19 %, 9 % | |
| Releases | 32 GitHub releases; 33 npm versions since 2026-02-27 | 24 | 21 versions in 14 days |

- One of the top two accounts in each repository has a login that names an agent; the API cannot
  tell a person from an agent [measured; the rest inferred]. The CLI's all-time top account
  (1,222 commits) made none in the 90 days [measured].
- npm has 3 maintainers at the vendor's domain; versions are published by GitHub Actions through
  OIDC trusted publishing with SLSA provenance [measured: `npm view`].
- Velocity is high: 0.19.2 to 0.25.0 in 19 days [measured]. The rust-anything rejection cited a
  single maintainer and a fast-moving dependency [read in repo:
  `rust-front-end-python-payload-adr.md`]. Actual AI passes the first test and fails the
  second the same way.

### E6 Design point 6: glibc 2.39 on the factory, the Mac and the bead frames

| Host | Platform | Result | Level |
|---|---|---|---|
| factory | Debian 13, glibc 2.41, x86_64 | `actual 0.25.0` runs | measured |
| bh's own container image | Debian trixie base, glibc 2.41 (`docs/CONTAINER.md`) | meets 2.39 | read in repo; not run |
| the Mac (`xeno-mac`) | macOS; the darwin packages have no glibc. Their postinstall runs `codesign --sign -` (ad hoc) and says Apple Developer signing is "under review", so the binary is not notarized | Gatekeeper may block it (the postinstall says so) | measured (tarball); not run on a Mac |
| bead frames | `bead-frame-01/02/03` are retired (`hq-service-only-hq-store-adr.md`); the OS of today's frames is not in the repo | unknown | read in repo; not measured |
| any glibc below 2.39 | for example Debian 12 (2.36), as `docs/CONTAINER.md` found for baml | cannot run it | inferred from the symbol versions |

bh's own Linux binaries target glibc 2.34 (`docs/RELEASE-BUMP.md`, `bh-jq2kyn`) [read in repo],
so the adapter would raise the floor of any host that enables it [inferred].

### E7 Design point 8: overrides do not map to attestation records

- An override is a per-session act: `check-override --session ID --rule DOC::RULE`, refused
  unless stdin is a TTY and the environment lacks Claude Code's and Codex's markers. The help
  text says neither check "is a cryptographic proof of human origin" [vendor docs]. Measured
  here: with no TTY, exit 2; in hook mode with `CLAUDECODE=1`, exit 2 [measured, R6].
- The local record is `~/.actualai/actual/enforcement.jsonl` with keys `adrs, at, decision,
  gate, mode, rules_dir, v`, per ADR `adr, verdict` [measured, R6]. It names no tree, bead,
  actor, registry digest or signature, and any process of the user can edit it [inferred].
- In `bh-qiehr2`'s record (E5 there), the only answer an agent cannot forge is a `waived` item
  with an operator SSH signature over bead, tree, item, registry digest and reason (A14).
  An Actual AI override carries none of those, so it can never become a waiver, a `met` or an
  `na` [inferred]. At most the adapter records "the vendor check was overridden" as an advisory
  note, and the reviewer still answers the item.
- Overrides are only needed for a gate that blocks. As an advisory pre-pass (Recommendation
  R1) the adapter blocks nothing, so bh never needs the vendor's override path [inferred].

### E8 Design points 7 and 9: hook scope, the org layer, and what runs without asking

- **Hook scope.** The Claude Code plugin's hooks fire for every session that enables it:
  `SessionStart` (runs `actual update --auto`, updating the CLI and the plugin),
  `UserPromptSubmit`, `PreToolUse` on `ExitPlanMode` (plan gate, 200 s), `Edit|Write` and
  `Bash`, `PermissionRequest`, `PostToolUse` on `Read` (rules brief, 2 s), `Stop` (impl gate,
  200 s) and `SessionEnd` [vendor docs: `hooks/hooks.json`]. A plugin is enabled per settings
  scope, not per seat. bh's seats launch from bh-managed config (`CLAUDE_CONFIG_DIR`,
  `--plugin-dir`; `managed-harness-config-adr.md`) [read in repo], so a seat-scoped install is
  possible [inferred]. But by default the session-start self-update replaces the pinned version
  unless every seat sets `ACTUAL_NO_UPDATE_CHECK=1`, and an opt-in unattended mode approves
  plans for the agent [vendor docs: README, `preflight.sh`, `plugin.json`]. The adapter
  should call the CLI from bh verbs instead: the developer's `submit` and the reviewer's
  `review`; no harness hook at all [inferred].
- **Org layer.** The CLI reads rules from a directory (`--rules-dir`); the harness used two
  generated alternates [measured]. So bh's org layer (HQ, per `bh-si8qhh` R1) can be rendered
  with the repo layer into a scratch rules directory per check; `actual login` and the hosted
  app are not needed [measured offline; inferred for the design]. Signed out, the CLI wrote a
  `config.yaml` [measured, R6 file list] that records the vendor's API URL [observed, not
  recorded: R6 lists paths only]; no network was available to test what it would send.
- **Version pin versus the vendor's gate.** The npm `minimum` dist-tag "names the oldest
  supported release". Before a command, the gate reads it from the cache, looking it up when the
  cache is a week old; below it, a release build refuses with exit 78.
  "`ACTUAL_NO_UPDATE_CHECK` turns off the notice, not the gate" [vendor docs:
  `version_gate.rs` at v0.25.0]. Today the only dist-tag is `latest` [measured]. With network,
  the vendor can disable a pinned version remotely; without network the command runs
  [vendor docs]. Under `ACTUAL_NO_UPDATE_CHECK=1` and no network, the CLI still wrote
  `update-check.yaml` [measured, R6 file list], with a `checked_at` time [observed, not
  recorded].
- **Telemetry.** `ACTUAL_NO_TELEMETRY=1` stops every sender [vendor docs: `opt_out.rs`].
  Not verified on the wire, since no network was given [not measured].

### E9 The built-in default, beside the vendor, on the same corpus

[measured, R3] With ADR scope and change type and no detectors, the built-in selects median 25.5
rules per bead (max 40), 17.0 of them non-deterministic. The vendor's prefilter hands the judge
27.0 (max 41), a superset (E2). `bh-qiehr2`'s detectors bring the judgment items to a median of
3.5 on the same day [read in repo]. The vendor adds no deterministic selection the registry
lacks: its only addition is the model's verdict, which E3 could not measure.

## Verdict — **The port plus the built-in now; the Actual AI plugin deferred**

**Port: GO.** The interface below takes a rule set and a change and returns one verdict per
applicable rule, with no vendor vocabulary. The built-in default needs no model and no network.
It answers deterministic rules from the verdict ledger and hands judgment rules to the
attestation record (`convention_port.py selftest`, 67 cases; the built-in's selection on the
24 beads, E9) [measured].

**Actual AI plugin: deferred, not rejected.** Its bus factor is acceptable, unlike
rust-anything's (E5), and our ADRs map to its rule files without moving (E2). Five problems,
each resting on measured or vendor-documented evidence, block building it now:

1. **No measured value yet.** Its selection is our own globs, minus change types and with a
   wider `*` (E2, E9). Its only distinct contribution, the model verdict, could not be measured
   under the rules (M5). A plugin we cannot show beats the built-in is cost without evidence.
2. **Cost.** A bead-level check sends median about 43k tokens and up to about 400k, in up to 13
   calls (E4); the vendor's plugin runs a check at the end of every turn.
3. **Secrets and egress.** The CLI passes its whole environment to the runner, can add the
   parent Claude Code session's sign-in credential to it unless told not to, and an API key in
   the environment moves the diff to a direct HTTPS runner (E4; the credential path is vendor
   docs, read in source). Safe only behind a broker launch that does not exist yet.
4. **Pinning.** A remote `minimum` dist-tag can refuse a pinned version, whatever
   `ACTUAL_NO_UPDATE_CHECK` says. By default the plugin self-updates at every session start.
   Releases come every few days (E5, E8).
5. **Fit with the gates.** A check that cannot run exits 6, and in hook mode lets the turn
   through (fail-open). Its verdicts are non-deterministic, so they
   can never be a tree-keyed gate or answer an attestation item. Its overrides are not a trust
   boundary (E7). Linux needs glibc 2.39, above bh's 2.34 floor (E6).

None of these is a defect for the vendor's own use: one developer in an attended session.
They are mismatches with an unattended, multi-seat factory whose gates must be deterministic.

## Recommendation

### R1 The port (draft interface)

A new module contract, `beadhive.modules.conventions.contracts` (API version 1, standard library
only; prototyped as [`convention_port.py`](artifacts/bh-mt5boi/convention_port.py), never
imported by `src/`):

| Type | Fields | Notes |
|---|---|---|
| `Change` | `kind` (`plan` or `diff`), `bead`, `base_tree`, `head_tree` (none for a plan), `paths` (`ChangedPath(path, status)`, status `A M D T` and the derived `R`), `text` | Paths and statuses come from the impact resolver's diff with exact-move pairing (`bh-si8qhh` E4). A plan supplies the paths it names and a declared change-type table (`bh-qiehr2` R1). `digest()` keys a report; every field is length-prefixed, so no two changes share an encoding. |
| `Rule` | `id`, `level` (MUST, SHOULD), `statement`, `paths` (git-glob), `statuses`, `enforcement` (`repo-policy`, `attest`, `reminder`), `source` | One per ADR policy entry; loaded from the integration base. |
| `RuleSet` | `rules`, `digest` | The digest is the attestation record's `registry` field (A4). |
| `Outcome` | `met`, `not_applicable`, `conflicting`, `requires_decision`, `not_checked` | `not_checked` is never green. |
| `CheckerId` | `name`, `version`, `deterministic`, `uses_model`, `uses_network` | Declared by each checker; capability metadata for the plugin kernel. |
| `Verdict` | `rule_id`, `outcome`, `checker`, `evidence`, `reason`, `answerer`; `advisory` = not `checker.deterministic` | An advisory verdict is shown, never recorded as an answer. |
| `Report` | `change_digest`, `ruleset_digest`, `checker`, `verdicts`, `notes`; `status()` | |
| `Budget` | `seconds`, `max_rules`, `max_input_bytes` | Bounds an adapter; the built-in ignores it. |

| Operation | Contract | Consumers |
|---|---|---|
| `describe() -> CheckerId` | pure | plugin discovery, `bh doctor` |
| `select(rules, change) -> tuple[Rule, ...]` | pure, deterministic for every checker | submit item computation (layer 2), plan review |
| `brief(rules, path) -> tuple[Rule, ...]` | pure, deterministic | `bh work brief` / `claim` reminders (layer 3) |
| `check(rules, change, budget) -> Report` | may be slow; an adapter may use a model | the submit pre-pass (layer 2) |

Rules the types enforce:

- `select` and `brief` always come from the built-in, even with an adapter enabled. Briefs and
  attestation items then never depend on a vendor (`ActualCliAdapter.select` delegates).
- A verdict answers an item only if the checker is deterministic and the rule is deterministic
  (a machine item, re-derived from the ledger as `bh-qiehr2` R2 requires). Everything else is a
  `prepass` note beside the item in `review.attestation`, keyed by item id
  (`prepass_annotations`). A5 and A11 are unchanged.
- An adapter's report covers exactly the built-in's `select(...)`: its verdicts on any other rule
  id, whether outside the selection or not in the registry, are dropped, and each drop is a
  note.
- A selected rule the adapter did not judge is `not_checked`. A report that judges only some of
  the selected rules is therefore `not_checked` overall, never `met`.
- An adapter's run maps conservatively, so nothing unjudged or unparsed is green. Every selected
  rule is `not_checked`, with the reason as a note, when:
  - the vendor exit is not 0 or 1 (6, 78, a signal, ...);
  - the output is larger than the `Budget`'s `max_input_bytes` (2,000,000 bytes of UTF-8 by
    default); it is not read;
  - the output is not exactly one JSON object: empty, not JSON, a non-object, a repeated key,
    nested too deep to parse, or any text before or after the document. Actual 0.25.0 appends a
    plain-text note after the JSON when it left files out of the check; that partial check is
    `not_checked`, and the note is kept;
  - the object has a top-level key other than the ones `eval_actual.py` reads from 0.25.0's
    output (`status`, `verdicts`, `reason`, `detail`, `runner`, `documents_selected`, `rules`,
    `selection`): a key such as `partial`, `truncated` or `skipped_files` could qualify the
    result;
  - the status is not one of the two a checked run reports, `conforming` and `conflicting`
    (`not_checked`, `error`, absent or anything else);
  - the run is incoherent: the status is not the one the exit code names (0 `conforming`, 1
    `conflicting`), or it claims a conflict that no verdict in the output shows (for example exit
    1 with every selected rule followed), or shows one it does not claim;
  - exit 1 shows conflicts only on rules outside the selection, including ids the registry does
    not define and near misses (`cfg-1`, `CFG-1` with a trailing or zero-width space): the exit
    then says nothing about a selected rule, and the note names the dropped ids;
  - `verdicts` is not a list, or an entry names no rule (it could judge any selected rule);
  - mapping fails in any other way (never a crash).
- Within a usable run, a verdict that is not one of the four known strings (`followed`,
  `not_applicable`, `conflicting`, `requires_decision`; a list, `null` or `FOLLOWED` included) is
  `not_checked` for that rule, and noted. A rule judged twice keeps its most severe outcome, and
  is noted. When exit 1 also shows a conflict on a selected rule, a conflict outside the
  selection is dropped and noted, and the selected rules keep their own verdicts.
- Vendor text in a report is bounded: an evidence span and a reason are cut to 200 characters,
  with lone surrogates replaced so that the report always encodes as UTF-8; a repeated note is
  kept once with its count; a note lists at most 10 dropped ids and counts the rest.
- An adapter report is therefore green (`met`, or `not_applicable` when every selected rule is
  judged not applicable) only for an exit-0, `conforming` run within the input budget that is
  exactly one JSON object with known keys and gives a known green verdict on every selected rule.
  The prototype's selftest checks this as a sweep of 11 exit codes by 48 output shapes by 3
  changes (1,584 runs: none raises, every report's text is bounded and encodes as UTF-8, 10
  green, all of them that clean case).
- A plan that declares no paths can exclude no rule: every rule is `not_checked` with answerer
  `plan`, never `not_applicable`, from the built-in and from any adapter, whatever the vendor
  printed (one shared rule, `no_paths_plan_report`). An empty selection (a change whose paths
  select no rule) is `not_applicable` from both; the vendor's output is not consulted.
- A deterministic verdict is read from the ledger at the change's head tree (keyed by tree and
  rule id); a verdict recorded at another tree, or for a plan, answers nothing.

### R2 The built-in default's behaviour

`RegistryChecker`, the default and the only checker in the first molecule:

- **select / brief:** the registry's git-glob scopes and change types (`bh-si8qhh` R1), plus
  `bh-qiehr2`'s content detectors for judgment items. No model, no network, about 0.1 s per
  bead (`bh-qiehr2` E6).
- **check:** a deterministic rule is `met` or `conflicting` from the verdict ledger entry for
  the head tree and that rule, else `not_checked` with answerer `bh`. An attestation rule is
  `not_checked` with answerer `rev` (or `plan` for plan items). A reminder is `not_checked` with
  no answerer, and is surfaced by `brief` at claim. A plan that declares no paths is
  `not_checked` on every rule (R1).
- **LLM rubric: none.** The bead offered "registry plus an LLM rubric or none". A built-in
  rubric would face the same unmeasured detection and false-alarm questions as the adapter
  (E3, E4), so it waits for the same evidence. The port leaves room for it as just another
  advisory checker.

### R3 For the decision bead `bh-6x6h2x`

1. **Accept the port and the built-in into the implementation molecule.** Add the contracts
   module and `RegistryChecker` on the shared registry loader (`bh-si8qhh` R5 item 1,
   `bh-qiehr2` R5 item 1). Wire `brief` into `bh work brief` / `claim`, and `select` into
   submit's item list. Reserve a plugin capability (for example `conventions.checker/v1`) with
   the `CheckerId` flags, so an adapter plugs in later without a contract change. No vendor
   code ships.
2. **Defer the Actual AI plugin**, with a follow-up spike that may reopen it when all of these
   hold, each measured:
   - a broker launch (E4): the vendor process has no network and no credential, starts with
     `CLAUDE_PID` unset and `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`, in its own pid namespace; a
     dedicated key, a budget cap; no host secret involved;
   - on the four incident changes, the judge returns `conflicting` or `requires_decision` on the
     needed rule in at least 3 of 4;
   - on at least 20 clean bead diffs, at most 1 false `conflicting` per 10;
   - per-check input reported per turn, not per bead;
   - the version gate neutralised: no registry egress for the vendor process, or a vendor
     offline mode that also disables the gate.
3. **If it is ever built**, the adapter must: run the CLI from bh verbs, never install the
   vendor's Claude Code plugin; generate the rules directory from the registry into a scratch
   path (`--rules-dir`, one document per policy, git-glob scopes rewritten to the vendor's
   dialect, SHOULD rules included in the judge set); scrub the environment, unset `CLAUDE_PID`,
   set `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` and start the vendor in its own pid namespace, so no
   ancestor session's credential can reach its runner (E4); pin by integrity hash; and record
   its verdicts as advisory pre-pass notes only.
4. **Fix the ADR side regardless.** The prose ADRs carry almost no machine-readable rules (E2).
   Rules that should be checked have to be written as Policies entries, by whatever checker.

### R4 Cleanup record

After the final `eval_actual.py run` (fixture `git archive 205e4773d`), these were deleted:
`<scratchpad>/actual-install` (the pinned install), the npm cache and scratch home used by
`npm view` / `npm pack`, the unpacked tarballs, the fixtures, the stub logs and the sandbox
homes. Nothing was written to `~/.claude`, `~/.config`, the repo's `.claude`, a global npm
prefix or this worktree's `.actual/`. The vendor binary never ran outside `bwrap
--unshare-all`, with no network.
