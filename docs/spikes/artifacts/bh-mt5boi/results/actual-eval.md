# Spike bh-mt5boi: offline evaluation of the Actual AI CLI

Generated 2026-12-22T13:16Z by `eval_actual.py run`, fixture = `git archive 205e4773d` of this repo
plus generated rule documents. Binary: `actual 0.25.0` (`@actualai/actual-linux-x64`), run only
inside `bwrap --unshare-all --clearenv` with `ACTUAL_NO_TELEMETRY=1`, `ACTUAL_NO_UPDATE_CHECK=1`, a
scratch `HOME` and planted dummy secrets. No model was called: the runner is `stub_claude.py`. Every
number below is measured on the factory.

After this run, and without re-running the vendor binary: the R1 census gained its any-case row
(re-rendered from `adr_to_actual_rules.py census`, which runs no vendor code), and
`eval_actual.py` was extended to record the runner's non-judge calls (R4) and the top-level keys of
the CLI's state files (R6). Those two additions are not in this output; the spike doc labels the
claims that rest on them as observed, not recorded.

## R0 The package as installed (design points 5 and 6)

`npm install --prefix <scratch> --ignore-scripts @actualai/actual@0.25.0`, from its lockfile:

| Package | Version | Integrity | Install script |
|---|---|---|---|
| `@actualai/actual` | 0.25.0 | `sha512-+y8d7UrPteSNSNr25GW7HRFtlHm7nnIRCmXA7C3ue3AGT+F0tr98chKPGiHp5HwtqdVO2SWxV+grqq83OPqhBw==` | no |
| `@actualai/actual-darwin-arm64` | 0.25.0 | `sha512-AgLz1dX8fBhWG2ZZcfOzj1QR0CT4ApLVjxNwVFzv+65RhZo79mPFmrfoBfVGKem6ZqhsaaT0/rHbyrDUff9+bw==` | yes |
| `@actualai/actual-darwin-x64` | 0.25.0 | `sha512-iv6QsnYka0kXs8WG8jbf3qJqddIjbWgB5e53ckXnnGH/DyNXRJq6wxoQLO/BmwUOR5ekFeYetFNj9p5pdlHziQ==` | yes |
| `@actualai/actual-linux-arm64` | 0.25.0 | `sha512-+dNAoPPdhkpONmGqDKOu95MEFbvJArilzZpWRPAeAD00OXvWmenzD0VmbZ8NcRI3m9oghOBBqFQGjmM0sFxo5Q==` | no |
| `@actualai/actual-linux-x64` | 0.25.0 | `sha512-M1/uhU+ald3jLYrrRWmvgLtrS5l0tPxxKb0OORl82TXU551jqff5wqfr3h5GdKA7EmjQcFeGWgQtSpG2lh3bxw==` | no |

The linux-x64 binary: sha256 `aa4feff652d36b6dbec7f51678a27188d1b3424412b23f880736cce23922eea5`;
highest glibc symbol version GLIBC_2.39 (symbols: `pidfd_getpid, pidfd_spawnp`); `ldd --version` on
this host: `ldd (Debian GLIBC 2.41-12+deb13u6) 2.41`.

Registry (`npm view`, read-only): dist-tags `{"latest": "0.25.0"}`; maintainers 3; 33 versions from
2026-02-27 to 2026-12-21; 0.19.2 published 2026-12-02.

## R1 Rule documents generated from the ADR Policies sections (design point 1)

Census of `docs/design/*-adr.md` (`adr_to_actual_rules.py census`; the census needs no vendor
binary, and this table was re-rendered from it at 13:44Z after the last row was added):

| Measure | Value |
|---|---|
| adrs | 73 |
| adrs_with_policies | 5 |
| policy_entries | 43 |
| withdrawn | 0 |
| deterministic | 15 |
| attest | 18 |
| reminder | 10 |
| unclassified | 0 |
| entries_with_findings | 5 |
| lines_median | 320 |
| lines_max | 2565 |
| adrs_with_amendment_heading | 19 |
| prose_adrs | 68 |
| prose_normative_keywords | 6 |
| prose_normative_words_any_case | 555 |

`actual rules ls --json` in the sandbox, per layout:

| Layout | Documents | Rules | Warnings | Errors | Exit | Wall (s) |
|---|---|---|---|---|---|---|
| one document per policy | 43 | 43 | 0 | 0 | 0 | 0.03 |
| one document per ADR | 5 | 43 | 0 | 0 | 0 | 0.02 |
| judgment and reminders only | 28 | 28 | 0 | 0 | 0 | 0.02 |

## R2 Which rules reach a file: `rules brief` versus the registry's git-glob matcher

`actual rules brief --file P --limit 100 --rules-per-decision 50 --max-chars 1000000` (no model, no
network; the default `--max-chars 4000` and `--limit 2` cut the list) against the per-policy
documents. The brief carries MUST and MUST NOT rules only (`src/rules/brief.rs`), so the registry
column is `registry_proto.matches(P, scope, "git")` over the 39 MUST entries of the 43.

| Path | Actual AI (rules briefed) | Registry git-glob, MUST only | Only Actual AI | Only registry |
|---|---|---|---|---|
| `tests/test_release_lane.py` | INT-1, INT-2, INT-3, INT-6, INT-7, INV-1, INV-5, INV-7, INV-8, REV-3, TRU-9 | INT-1, INT-2, INT-3, INT-6, INT-7, INV-1, INV-5, INV-7, INV-8, REV-3, TRU-9 | - | - |
| `tests/unit/modules/work/test_run_store_index.py` | INT-1, INT-2, INT-3, INT-6, INV-1, INV-5, INV-7, INV-8, REV-3, TRU-9 | INT-1, INT-2, INT-3, INT-6, INV-1, INV-5, INV-7, INV-8, REV-3, TRU-9 | - | - |
| `tests/harness/data_read_guard.py` | INT-1, INT-2, INT-3, INT-6, INV-1, INV-5, INV-7, INV-8, REV-3, TRU-9 | INT-1, INT-2, INT-3, INT-6, INV-1, INV-5, INV-7, INV-8, REV-3, TRU-9 | - | - |
| `src/beadhive/release.py` | INT-1, INT-2, INT-3, INT-6, INV-2, INV-7, REV-3, TRU-9 | INT-1, INT-2, INT-3, INT-6, INV-2, INV-7, REV-3, TRU-9 | - | - |
| `src/beadhive/modules/config/contracts.py` | CFG-1, CFG-2, CFG-4, CFG-5, CFG-6, CFG-11, INT-1, INT-2, INT-3, INT-6, INV-2, INV-7, REV-3, TRU-6, TRU-9 | CFG-1, CFG-2, CFG-4, CFG-5, CFG-6, CFG-11, INT-1, INT-2, INT-3, INT-6, INV-7, REV-3, TRU-6, TRU-9 | INV-2 | - |
| `src/beadhive/modules/work/application/stateful_probe.py` | INT-1, INT-2, INT-3, INT-6, INV-2, INV-7, REV-3, TRU-1, TRU-3, TRU-5, TRU-6, TRU-9 | INT-1, INT-2, INT-3, INT-6, INV-7, REV-3, TRU-1, TRU-3, TRU-5, TRU-6, TRU-9 | INV-2 | - |
| `scripts/validate_runner.py` | INT-1, INT-2, INT-3, INT-6, INV-7, INV-8, REV-3, TRU-1, TRU-3, TRU-4, TRU-5, TRU-9 | INT-1, INT-2, INT-3, INT-6, INV-7, INV-8, REV-3, TRU-1, TRU-3, TRU-4, TRU-5, TRU-9 | - | - |
| `docs/design/review-decision-policies-adr.md` | INT-1, INT-2, INT-3, INT-6, INV-7, REV-1, REV-2, REV-3, REV-4, REV-5, REV-6, REV-7, TRU-6, TRU-9 | INT-1, INT-2, INT-3, INT-6, INV-7, REV-1, REV-2, REV-3, REV-4, REV-5, REV-6, REV-7, TRU-6, TRU-9 | - | - |
| `docs/spikes/bh-si8qhh-rules-registry.md` | INT-1, INT-2, INT-3, INT-6, INV-7, REV-1, REV-2, REV-3, REV-4, REV-5, REV-6, REV-7, TRU-9 | INT-1, INT-2, INT-3, INT-6, INV-7, REV-1, REV-2, REV-3, REV-4, REV-5, REV-6, REV-7, TRU-9 | - | - |
| `justfile` | INT-1, INT-2, INT-3, INT-6, INV-7, REV-3, TRU-9 | INT-1, INT-2, INT-3, INT-6, INV-7, REV-3, TRU-9 | - | - |

8 of 10 paths agree.

## R3 What the deterministic prefilter hands the judge, on the 24 bead merges of 2026-12-21

`actual impl-check --selection-only --no-rank --diff-file <bead merge diff> --json`: stage 1 only,
no runner. *Covering* documents are kept because a declared path matches a changed file; the rest
were found by their words. The registry column is the bead's judgment items from bh-qiehr2
`results/load.md` (its `REV-draft-*` ids predate the review ADR).

| Bead | Paths | Rules to judge (43 per-policy docs) | Covering docs | By words | Rules to judge (28 judgment and reminder docs) | Rules to judge (5 per-ADR docs) | Built-in select: all / non-deterministic | bh-qiehr2 judgment items (with detectors) | Wall (s) |
|---|---|---|---|---|---|---|---|---|---|
| `bh-xx29pj` | 14 | 36 | 36 | 0 | 24 | 43 | 34 / 23 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,TRU-6 | 0.07 |
| `bh-vzvy5c` | 1 | 16 | 16 | 0 | 13 | 32 | 15 / 12 | REV-draft-1,REV-draft-2,TRU-6 | 0.03 |
| `bh-rn5oyv` | 4 | 13 | 13 | 0 | 7 | 32 | 12 / 6 | - | 0.03 |
| `bh-pragwl` | 2 | 15 | 15 | 0 | 12 | 32 | 14 / 11 | REV-draft-2 | 0.03 |
| `bh-qxzifj.5` | 41 | 40 | 40 | 0 | 27 | 43 | 38 / 26 | INT-4,INV-4,REV-draft-1,REV-draft-2,TRU-3,TRU-4,TRU-6 | 0.08 |
| `bh-qxzifj.4` | 2 | 15 | 15 | 0 | 8 | 43 | 14 / 7 | CFG-3 | 0.03 |
| `bh-pxwg1m` | 9 | 12 | 12 | 0 | 6 | 32 | 11 / 5 | - | 0.03 |
| `bh-00n4zk.6` | 27 | 36 | 36 | 0 | 24 | 43 | 35 / 23 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,TRU-6 | 0.05 |
| `bh-qxzifj.3` | 67 | 41 | 41 | 0 | 26 | 43 | 40 / 25 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,INV-6,REV-draft-1,REV-draft-2,TRU-6 | 0.09 |
| `bh-y6kiac` | 1 | 15 | 15 | 0 | 12 | 32 | 14 / 11 | REV-draft-2 | 0.03 |
| `bh-ecvn5w.5` | 1 | 12 | 12 | 0 | 6 | 32 | 11 / 5 | - | 0.02 |
| `bh-ecvn5w.4` | 48 | 41 | 41 | 0 | 26 | 43 | 40 / 25 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,INV-6,REV-draft-1,REV-draft-2,TRU-6 | 0.07 |
| `bh-k4g7z0` | 19 | 36 | 36 | 0 | 24 | 43 | 35 / 23 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,TRU-6 | 0.04 |
| `bh-7yqvzp` | 21 | 36 | 36 | 0 | 24 | 43 | 35 / 23 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,TRU-6 | 0.05 |
| `bh-00n4zk.5` | 45 | 40 | 40 | 0 | 26 | 43 | 39 / 25 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,INV-6,REV-draft-2,TRU-6 | 0.07 |
| `bh-x66bre` | 3 | 26 | 26 | 0 | 17 | 32 | 24 / 16 | REV-draft-1,REV-draft-2,TRU-6 | 0.04 |
| `bh-00n4zk.4` | 1 | 12 | 12 | 0 | 6 | 32 | 11 / 5 | - | 0.02 |
| `bh-jur4jg.4` | 3 | 12 | 12 | 0 | 6 | 32 | 11 / 5 | - | 0.03 |
| `bh-yorvtd` | 2 | 12 | 12 | 0 | 9 | 43 | 11 / 8 | - | 0.03 |
| `bh-envkyx` | 25 | 40 | 40 | 0 | 27 | 43 | 38 / 26 | INT-4,INV-4,TRU-3,TRU-4,TRU-6 | 0.06 |
| `bh-jur4jg.3` | 103 (some left out) | 41 | 41 | 0 | 26 | 43 | 40 / 25 | CFG-11,CFG-6,CFG-7,INT-4,INV-4,INV-6,REV-draft-1,REV-draft-2,TRU-3,TRU-4,TRU-6 | 0.14 |
| `bh-00n4zk.3` | 56 | 33 | 33 | 0 | 23 | 43 | 32 / 22 | INT-4,INV-4,REV-draft-1,REV-draft-2,TRU-3,TRU-4,TRU-6 | 0.08 |
| `bh-rcpr76.5` | 1 | 13 | 13 | 0 | 6 | 32 | 12 / 5 | - | 0.03 |
| `bh-rcpr76.4` | 20 | 28 | 28 | 0 | 19 | 32 | 27 / 18 | INT-4,INV-4,REV-draft-2,TRU-6 | 0.06 |

Rules handed to the judge per bead, all 43 documents: median 27.0, max 41, min 12; judgment-only
documents: median 18.0, max 27; per-ADR documents: median 43.0, max 43. The built-in default
(`convention_port.py`, ADR scope plus change type, no detectors) selects median 25.5, max 40, of
which non-deterministic median 17.0, max 26. Selection wall per call: median 0.04 s.

Rule ids in Actual AI's set but not the built-in's, counted over the 24 beads: INT-6 on 24, INT-7 on
1, INV-2 on 3. In the built-in's but not Actual AI's: none.

Incident cases: is the rule a reviewer needed among the rules handed to the judge?

| Case | Bead | Needed | Handed to the judge | Stage | Built-in selects |
|---|---|---|---|---|---|
| missing reader floor | `bh-k4g7z0` | CFG-1, CFG-7 | CFG-1 yes, CFG-7 yes | CFG-1: covering, CFG-7: covering | CFG-1 yes, CFG-7 yes |
| unmarked repo read | `bh-7yqvzp` | INV-1 | INV-1 yes | INV-1: covering | INV-1 yes |
| validator release ordering | `bh-atzrge` | TRU-3, TRU-4 | TRU-3 yes, TRU-4 yes | TRU-3: covering, TRU-4: covering | TRU-3 yes, TRU-4 yes |
| overstated ADR numbers | `bh-vzvy5c` | REV-4, REV-1 | REV-4 yes, REV-1 yes | REV-4: covering, REV-1: covering | REV-4 yes, REV-1 yes |

## R4 The runner launch and the judge's input size, through the planted stub (design points 3 and 4)

Each case runs `impl-check --no-rank --runner claude-cli` with `CLAUDE_BINARY` set to
`stub_claude.py`. The stub answers `not_applicable` for every rule (exit 0 expected) or
`conflicting` for rule 1 of each batch (exit 1 expected). Bytes are what the CLI sends one runner
call: the prompt on stdin plus the `--json-schema` argument.

| Case | Bead | Mode | Exit | Status | Rules judged | Judge calls | Prompt bytes | Schema bytes | Wall (s, no model) |
|---|---|---|---|---|---|---|---|---|---|
| missing reader floor | `bh-k4g7z0` | conforming | 0 | conforming | 36 | 6 | 184795 | 44046 | 0.16 |
| missing reader floor | `bh-k4g7z0` | conflicting | 1 | conflicting | 36 | 6 | 184795 | 44046 | 0.19 |
| unmarked repo read | `bh-7yqvzp` | conforming | 0 | conforming | 36 | 6 | 315747 | 44046 | 0.16 |
| unmarked repo read | `bh-7yqvzp` | conflicting | 1 | conflicting | 36 | 6 | 315747 | 44046 | 0.17 |
| validator release ordering | `bh-atzrge` | conforming | 0 | conforming | 27 | 6 | 247760 | 33390 | 0.16 |
| validator release ordering | `bh-atzrge` | conflicting | 1 | conflicting | 27 | 6 | 247760 | 33390 | 0.17 |
| overstated ADR numbers | `bh-vzvy5c` | conforming | 0 | conforming | 16 | 2 | 42216 | 19418 | 0.13 |
| overstated ADR numbers | `bh-vzvy5c` | conflicting | 1 | conflicting | 16 | 2 | 42216 | 19418 | 0.17 |

The runner argv of a judge call (schema elided), as the stub received it:

```text
claude --print --model claude-sonnet-5-5 --max-turns 2 --output-format stream-json --verbose --effort low --dangerously-skip-permissions --no-session-persistence --strict-mcp-config --settings {"disableAllHooks":true} --tools "" --json-schema <schema>
```

Environment variable NAMES the runner received (values never recorded): `ACTUAL_CLI_SUBPROCESS,
ACTUAL_NO_TELEMETRY, ACTUAL_NO_UPDATE_CHECK, ANTHROPIC_API_KEY, BH_PLANTED_DUMMY, CLAUDE_BINARY,
GITHUB_TOKEN, HOME, LANG, PATH, PWD, STUB_MODE`. Planted dummy values that arrived unchanged:
`{"ANTHROPIC_API_KEY": true, "GITHUB_TOKEN": true, "BH_PLANTED_DUMMY": true}`.

Judge input on every bead merge of 2026-12-21 (stub answers `not_applicable`). Tokens are bytes / 4,
a rough conversion, not a tokenizer count.

| Bead | Rules judged | Judge calls | Bytes sent (prompt + schema) | About tokens |
|---|---|---|---|---|
| `bh-xx29pj` | 36 | 6 | 321556 | 80389 |
| `bh-vzvy5c` | 16 | 2 | 61634 | 15408 |
| `bh-rn5oyv` | 13 | 4 | 46407 | 11601 |
| `bh-pragwl` | 15 | 2 | 88735 | 22183 |
| `bh-qxzifj.5` | 40 | 9 | 1036020 | 259005 |
| `bh-qxzifj.4` | 15 | 3 | 34966 | 8741 |
| `bh-pxwg1m` | 12 | 3 | 88664 | 22166 |
| `bh-00n4zk.6` | 36 | 6 | 363907 | 90976 |
| `bh-qxzifj.3` | 41 | 11 | 1155083 | 288770 |
| `bh-y6kiac` | 15 | 2 | 72237 | 18059 |
| `bh-ecvn5w.5` | 12 | 2 | 25726 | 6431 |
| `bh-ecvn5w.4` | 41 | 9 | 855541 | 213885 |
| `bh-k4g7z0` | 36 | 6 | 228841 | 57210 |
| `bh-7yqvzp` | 36 | 6 | 359793 | 89948 |
| `bh-00n4zk.5` | 40 | 7 | 747302 | 186825 |
| `bh-x66bre` | 26 | 5 | 111905 | 27976 |
| `bh-00n4zk.4` | 12 | 2 | 25944 | 6486 |
| `bh-jur4jg.4` | 12 | 3 | 50049 | 12512 |
| `bh-yorvtd` | 12 | 2 | 39647 | 9911 |
| `bh-envkyx` | 40 | 7 | 629194 | 157298 |
| `bh-jur4jg.3` | 41 | 13 | 1609049 | 402262 |
| `bh-00n4zk.3` | 33 | 12 | 1591315 | 397828 |
| `bh-rcpr76.5` | 13 | 2 | 27875 | 6968 |
| `bh-rcpr76.4` | 28 | 8 | 903191 | 225797 |

Per bead: judge calls median 5.5, max 13; bytes sent median 170373, max 1609049, total 10474581 over
24 beads (about 2618645 tokens).

No `CLAUDE_BINARY` and no `claude` on `PATH`; the runner is probed automatically:

| Environment | Exit | Status | Reason | Detail (first line) |
|---|---|---|---|---|
| planted `ANTHROPIC_API_KEY` present | 6 | not_checked | check_failed | `Runner failed: HTTP request failed: error sending request for url (https://api.anthropic.com/v1/messages)` |
| planted `ANTHROPIC_API_KEY` present, `--strict` | 6 | not_checked | check_failed | `Runner failed: HTTP request failed: error sending request for url (https://api.anthropic.com/v1/messages)` |
| no `ANTHROPIC_API_KEY` | 6 | not_checked | no_runner | `no runner available: no runner available: claude-cli: binary not found (install: npm install -g @anthropic-ai/claude-code); anthropic-api: ANTHROPIC_A` |
| no `ANTHROPIC_API_KEY`, `--strict` | 6 | not_checked | no_runner | `no runner available: no runner available: claude-cli: binary not found (install: npm install -g @anthropic-ai/claude-code); anthropic-api: ANTHROPIC_A` |

## R5 10 checks at once, through the stub (design point 3, CLI side only)

10 concurrent `impl-check` runs of `bh-k4g7z0` (each its own scratch `HOME`): exit codes [0], 60
runner calls in total, per-run wall median 0.28 s, max 0.30 s, all 10 done in 0.33 s. The stub
answers at once, so this is the CLI's own overhead; the model's latency is not in it.

## R6 The override path, without a terminal (design point 8)

| Invocation | Exit | First sentence of the refusal |
|---|---|---|
| check-override, no TTY | 2 | check-override must be run interactively, from an ordinary terminal — not through a script, an agent's tool call, or a terminal Claude Code itself launched. |
| check-override --claude-hook, CLAUDECODE=1 | 2 | check-override --claude-hook was refused: this process carries Claude Code's CLAUDECODE marker, so it was started by an agent's shell command or a settings hook, not by the plugin's mod. |

The local enforcement log `~/.actualai/actual/enforcement.jsonl` holds 32 records from this run.
Record keys: `adrs, at, decision, gate, mode, rules_dir, v`; per-ADR keys: `adr, verdict`. Decisions
seen: `['allow', 'block']`.

Files the CLI wrote under its scratch `HOME` over the whole run (paths only):

```text
.actualai/actual/config.yaml
.actualai/actual/enforcement.jsonl
.actualai/actual/enforcement.lock
.actualai/actual/scope-index/<sha256>.json
.actualai/actual/scope-index/<sha256>.json
.actualai/actual/scope-index/<sha256>.json
.actualai/actual/scope-index/<sha256>.json
.actualai/actual/update-check.lock
.actualai/actual/update-check.yaml
```
