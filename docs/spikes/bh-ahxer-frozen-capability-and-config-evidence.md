# Spike `bh-ahxer` — which frozen capability and config migration evidence can retire or shrink?

**Bead:** `bh-ahxer` · **Seat:** `dev/speed-3` · **Type:** research-only (no product code, nothing removed)
**Feeds decision on:** operator approval to retire `capability_module_map` / `capability_closeout`
(follow-on bead, not yet filed) and a ruling on whether exact config-ledger currency must stay a gate.

## Question

For each of the capability module map, the capability closeout, `config-module-evidence.json`
and the config dependency ledger: who consumes it, is any assertion still live, and should it be
kept, shrunk or retired? Not asked: sharing the ledger build across tests (that is `bh-rhg5t`).

## Method

Read the scripts, tests and design docs; grepped the whole tree (excluding `.git`, `.venv`) for
each artifact name; took per-test seconds from the checked-in
`tests/harness/test_durations.json` (summed per-test time, not wall time). No test was run or
removed. The bead's own figures (25/36/121 s) come from a different green run
(`run-96b37238ea000c0fdd0fe251770a2320`) and are quoted separately.

## Evidence

Operator state: bead comment of 2026-11-27 says the config ledger is not retired on current
evidence, and that capability map/closeout needed a consumer check before any proposal. **No
approval to remove anything is recorded** (gate `bh-ivttr` was closed only to release dispatch).

Per-test seconds (`test_durations.json`):

| Artifact | Tests | Sum s | Bead run s |
|---|---|---|---|
| `tests/test_capability_module_map.py` | 7 | 22.7 (one reproducibility test is 15.5, two classifier tests 3.5 each) | 25 |
| `tests/test_capability_closeout.py` | 3 | 39.3 (reproducibility 25.9, acceptance 13.2) | 36 |
| `tests/unit/modules/config/test_module_evidence.py` | 2 | 0.02 | n/a |
| `tests/unit/modules/config/test_dependency_ledger.py` | 4 | 90.0 (three at about 30 each) | 121 |

Consumers:

1. `scripts/capability_module_map.py` (677 lines): the test above; `scripts/validate_final_refactor_parity.py:159`
   (`--check`); `scripts/BUILD:12`; `scripts/pants_proven_tests.json` and the pants package copy
   (as `unproven`); `docs/design/capability-module-boundaries.md:78`; `docs/design/stateful-lane-triage.md`
   (triage rows 15, 288, D5). Output artifact: `docs/design/capability-module-dependency-map.json`.
2. `scripts/capability_closeout.py` (687 lines): the test above; `validate_final_refactor_parity.py:163`;
   `scripts/BUILD:11`; pants proven-tests list; `stateful-lane-triage.md` rows 56, 84, 302, D5.
   It reads `docs/design/config-module-evidence.json#unit_coverage` (line 95).
3. `scripts/validate_final_refactor_parity.py`: no justfile or CI caller, but
   `tests/test_modularization_closeout.py` imports it and exercises other functions (entry points,
   live result). So the parity script itself is live; only its two `--check` command entries
   would need removing.
4. `docs/design/config-module-evidence.json`: read by `test_module_evidence.py`,
   `scripts/check_generated_evidence.py:30` (and `tests/test_check_generated_evidence.py`), and
   `capability_closeout.py`. Two of three consumers are current product checks.
5. `docs/design/config-consumer-migration-ledger.json` (+ `scripts/config_dependency_ledger.py`):
   `test_dependency_ledger.py`, `check_generated_evidence.py:33,163`, parity script,
   `hq-config-deprecation-readiness.md` (reports `REPOSITORY_RETIREMENT_NOT_READY`), `stateful-lane-triage.md`.
   Counts: 94 production config importers, 351 patch points.
6. The shared git-object-reader tests (`test_git_object_reader_matches_per_object_git_reads`,
   0.13 s and 0.16 s) are duplicated in both capability tests; one copy must survive if the
   reader module is still used elsewhere (it is, by both scripts; if both retire, the reader can
   go with them).

Both capability artifacts measure pinned old revisions from the closed epic `bh-bptze`
(`bh-bptze.1`, `bh-bptze.7`), so their reproducibility tests re-prove a frozen past, not current code.

## Verdict — **PROPOSAL ONLY; nothing removed. Awaiting operator approval.**

| Artifact | Verdict | Rationale | Saving (per-test s) |
|---|---|---|---|
| `capability_module_map` (script, test, JSON map, BUILD line, pants entries) | RETIRE (proposed) | Frozen revision, epic closed, only non-test caller is a parity `--check` entry | about 22.7 |
| `capability_closeout` (script, test, BUILD line, pants entry) | RETIRE (proposed) | Same; consumes only a frozen snapshot of coverage numbers | about 39.3 |
| parity script `--check` entries for the two above | SHRINK (with retirement) | Keep script (live test); drop two command tuples | n/a |
| `config-module-evidence.json` | KEEP | Still read by `check_generated_evidence` and `test_module_evidence`; retiring closeout does not orphan it | 0 |
| Config dependency ledger | KEEP | Operator said not retired; readiness doc reports NOT_READY. Only an operator ruling that exact currency need not be a gate would allow shrinking (for example keep one 30 s currency test, drop the two compatibility-honesty tests, about 60 s) | 0 now |

Before / after if the retirement is approved: capability tests 62.0 s to 0 s (about 61 s as the bead
states); config ledger unchanged at about 90 s. Measured after-numbers cannot be recorded until
removal is approved.

### Awaiting operator approval

Retirement would touch: `scripts/capability_module_map.py`, `scripts/capability_closeout.py`,
their two tests, `docs/design/capability-module-dependency-map.json`, `scripts/BUILD` lines 11-12,
`scripts/pants_proven_tests.json` and `packages/beadhive-pants/.../proven_tests.json` entries,
the two `--check` tuples in the parity script, the references in
`docs/design/capability-module-boundaries.md` and `stateful-lane-triage.md`, and the regenerated
`tests/harness/collection_index.json` / `test_durations.json`. Needed from the operator:
(a) yes/no on
retiring the two capability artifacts, (b) yes/no on whether exact config-ledger currency must
stay a gate.
No references were changed in this bead, so there are no dangling references.
