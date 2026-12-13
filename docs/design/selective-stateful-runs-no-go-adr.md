# Selective stateful runs for one bounded area — NO-GO

**Pants retired.** References below to Pants, `beadhive-pants` or the Pants profile describe
the state when this was written. Pants was removed (see the
[Retire Pants ADR](retire-pants-adr.md)); native validation is the only
supported path. The
text is otherwise unchanged.

**Status:** accepted (operator, 2026-12-08; decision bead `bh-d4px1`) · **Date:** 2026-12-08 ·
**Decision bead:** `bh-d4px1` · **Spike epic:** `bh-ej102` · **Supersedes:** nothing ·
**Amends:** nothing
**Amended by:** Amendment 1 (accepted 2026-12-11, `bh-i6gua.10`)
**Related:** the spike write-up
[docs/spikes/bh-7uaoi-selective-validation-shadow.md](../spikes/bh-7uaoi-selective-validation-shadow.md),
[attest-keys-single-gate-model-adr.md](attest-keys-single-gate-model-adr.md) (unchanged), and the
test-selection spike epic `bh-i6gua` (un-deferred and re-scoped 2026-12-09; its spike docs
`bh-i6gua.7` to `.9` are merged; see Amendment 1). The `attest-keys-single-gate-model-adr.md`
superseded entry refers to `bh-i6gua`'s original scope (`.1`-`.5`), before the re-scope.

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

## Amendment 1 (2026-12-10, accepted 2026-12-11): test-level selection revisited — bh-i6gua

**Status:** accepted (operator, 2026-12-11; decision bead `bh-i6gua.10`).
· **Decision bead:** `bh-i6gua.10` ·
**Spike epic:** `bh-i6gua` · **Evidence:**
[S1 coverage-map shadow](../spikes/bh-i6gua.7-coverage-map-shadow.md),
[S2 repo/host data readers](../spikes/bh-i6gua.8-repo-host-data-readers.md),
[S3 change-class policy](../spikes/bh-i6gua.9-selection-change-classes.md).

The Consequences section above named `bh-i6gua` as the place to revisit selection and listed
three prerequisites. That spike epic has reported. The original NO-GO stands, and this amendment
records two further verdicts.

### Scope

This amendment covers the Python stateful lane as it is today: pytest over `tests/`.

- **This amendment's NO-GO covers coverage-map selection over that lane only.** It does not
  decide per-crate selection for Rust. The Consequences section above stands: once the Rust port
  moves a meaningful share of the stateful tests into Cargo crates, selection is reconsidered per
  crate from Cargo's declared dependency graph, which needs no coverage map.
- **The marker's contract carries into Rust unchanged.**
  - A test whose outcome depends on checkout data (the tree, the git directory or git metadata)
    declares the paths it reads. Under enforcement, an undeclared checkout read fails.
  - Host reads are disclosure only, as in the GO section below, and never fail a test.
  - Cargo's graph maps a changed file to a crate by its directory. It does not see a test that
    reads checkout files at run time, embeds files from outside its crate, or starts `git` or
    `bh` in the checkout. So the marker stays required there.
- **Only the enforcement mechanism is Python-specific.** For the Python lane, the GO section
  proposes a `sys.addaudithook` guard. For Rust tests the mechanism is chosen again when the
  per-crate question is reopened. Candidates include:
  - a lint on checkout-anchored paths, for example clippy `disallowed_methods`;
  - a sandbox that exposes only declared inputs, for example Landlock.

  Neither has been evaluated.
- **Mixed Python and Rust period.** Python tests start the Rust `bh` binary as a child process,
  and the guard cannot see what a child process reads. The spawn rule closes that gap: S2's
  fail-closed rule (binding condition 1 below) counts any `git`, `just`, `bh`,
  `python -m beadhive` or repo-script process whose working directory or target is the checkout
  as a checkout read. It exempts only the `git` calls S2 lists.

### NO-GO: coverage-map selection inside the stateful key

No coverage-map selector is built, whether with our own coverage contexts or with
pytest-testmon.

- **Coverage did not catch the real failures.** With subprocess coverage on, the map sees lazy
  imports, `importlib` targets and most child processes (not children started with a scrubbed
  environment, seven of which run a separate python3.11 outside the venv). Even so, it missed all
  seven real failing tests in the window and three of the six detected faults. Every miss was a
  test that reads repository or host data, which an execution trace does not record (S1).
- **Upkeep costs more than selection saves.** 61% of landings invalidate the whole map, and a
  rebuild costs about 1.75× an uncovered full lane. Over the window:

  | Item | Lane-wall seconds |
  |---|---|
  | Saving, coverage plus floor | about 17,000 |
  | Saving, coverage alone (unsafe) | about 23,000 |
  | Realistic upkeep | about 52,500 |
  | Upkeep if every trigger change is instrumented in advance | about 122,000 |

- **pytest-testmon fits no better.** It does not trace child processes (2.4.2), the lane's `-m`
  turns its selection off unless forced (`--testmon-forceselect`), and it keeps its state in a
  mutable database that the carry rules forbid.
- **The only class worth considering is test-only changes.** S3 recommends that class alone,
  and only in shadow, behind an enforced marker. It accounts for about 2.6% of lane time, and
  selection would save about 90% of that share. It needs
  no coverage map, so it is a separate later decision. This amendment does not adopt it.

### GO: an enforced repo/host data-reader marker (prerequisite 1)

The marker is adopted as a standalone hermeticity improvement. It fills prerequisite 1 for any
future selection. It does not adopt selection.

- **Why:** an audit hook finds the tests that read the checkout as data mechanically, in one lane
  run, for about 5% of lane wall. 177 modules (1,433 tests) genuinely read the checkout, and the
  regex floor never matched 103 of them (S2).
- **Binding conditions** (S2 verdict):
  1. a fail-closed spawn rule;
  2. fixture- and import-level attribution;
  3. a static AST backstop for modules anchored on the repository root.
- **Implementation order:**
  1. the guard in report mode, plus the backstop;
  2. fix the six hermeticity-leak sites and pin the working directory for product `git` and for
     child `bh` processes (these are bugs, not data dependencies, and are never marked);
  3. the initial `reads_repo` / `reads_host` declarations;
  4. `enforce` in the stateful-lane recipe.
- **Defaults:** `BH_DATA_READ_GUARD` defaults to `off`. `reads_host` is disclosure only and
  never selects or fails a test.
- **Where it is filed:** implementation molecule `bh-fx9t9o`, kickoff pending.

### Unchanged

- The full stateful lane stays required before submit and before main.
- No selector, key, gate profile or Attested Green rule changes.
- Prerequisites 2 and 3 in the Consequences section remain open for selection in general. S1
  measured per-test coverage (the second option of prerequisite 2) and found it insufficient.
  S3 rates prerequisite 2 as met for test-only changes by construction and not met for
  Python-only changes, and treats prerequisite 3 as answered for test-only changes only under
  the spawn rule.
- Host-behaviour failures stay outside any marker. One such failure was a real red run in S3's
  window, and only the full lane before main catches failures of that kind.
