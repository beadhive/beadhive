# Selective stateful runs for one bounded area — NO-GO

**Status:** accepted (operator, 2026-12-08; decision bead `bh-d4px1`) · **Date:** 2026-12-08 ·
**Decision bead:** `bh-d4px1` · **Spike epic:** `bh-ej102` · **Supersedes:** nothing ·
**Amends:** nothing
**Related:** the spike write-up
[docs/spikes/bh-7uaoi-selective-validation-shadow.md](../spikes/bh-7uaoi-selective-validation-shadow.md),
[attest-keys-single-gate-model-adr.md](attest-keys-single-gate-model-adr.md) (unchanged), and the
deferred test-selection bead `bh-i6gua` (still deferred; this decision does not un-defer it).

## Context

The stateful lane (`just attest-stateful`) runs on most changes and is one of the slowest parts
of a submit. Spike `bh-7uaoi` asked whether a change confined to one bounded area of `src/`
(the runtime seat manager and conformance kit) could run only a selected part of that lane,
with a fail-closed fallback to the full lane, without missing a failure the full lane catches.
It shadowed 172 landed changes and 446 recorded runs from 2026-11-20 to 2026-12-08, and
injected five faults into a disposable clone.

## Decision

**NO-GO.** No selective stateful lane is built for one bounded area. The full stateful lane
stays required before submit and before main, as it is today.

## Why

- **The import closure misses the failures that matter.** On its own, the closure missed the
  only real red run in the area, one of the four injected faults the full lane detected, and all
  four change- or host-caused failures when the same rule was applied to every area. Each of
  those tests reads the source tree, the git index or the host as data, which no import graph
  sees. A regular-expression floor over test source caught all four, but it is a heuristic: it
  covers a scanner test only if that test happens to contain one of its patterns.
- **The saving is small.** 3 of 172 changes and 10 of 371 mappable runs were eligible. Over the
  window that is 1.8% of stateful-lane test time for this area (about 245 s of ideal wall time
  per eligible run), and 6.4% with every area eligible.
- **The graph tooling cannot compute the closure today.** Pants fails closed on
  `src/beadhive/runtime/` (no `BUILD` owner) and drops three ambiguous edges with only a
  warning. The `paths` backend selects whole keys, not tests. Lazy imports (1,832 indented
  imports in `src/beadhive/`), 137 test modules that start `bh` in a subprocess and 10–21
  computed `importlib.import_module` targets are invisible to an import graph.

## Consequences

- No gate profile, key catalog or selector changes.
- The cheaper lever the spike found is already available: 26 of the 71 red stateful runs in the
  window failed only in the generated config evidence tests, which `just
  generated-evidence-check` runs in 20–45 s. Developers are asked to run it by hand before taking
  the validation lock, but nothing runs it automatically before the keys: making it the hive's
  `work.validate.precheck` is a separate fleet-config decision for the operator.
- If test selection is revisited, it belongs inside `bh-i6gua` once the operator un-defers it,
  and it needs three things first:
  1. a declared, enforced marker on every test that reads the repository or host as data,
     replacing the regex floor;
  2. a graph with no unowned or ambiguously owned modules, or measured per-test coverage;
  3. an answer for the test modules that start `bh` or `python -m beadhive` in a subprocess.

  It should start with the change classes the spike saw most (test-only, and Python-only
  changes outside the kernel), not with one `src/` area.
- Pants is not a prerequisite for revisiting this. Once the Rust port moves a meaningful share
  of the stateful tests into Cargo crates, selection should be reconsidered per crate, from
  Cargo's declared dependency graph; the marker for tests that read the repository or host as
  data is still required.
- The spike found one coverage gap unrelated to selection: the stateful lane never starts the
  real seat manager with `--hive-dir` (fault F4 was caught by neither lane). A follow-up bead
  can add one non-integration round-trip test.
