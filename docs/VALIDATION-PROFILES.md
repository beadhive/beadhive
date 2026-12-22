# Validation profiles

This repository has one validation profile, native. The Pants profile was retired and removed
(bh-4aol6w, bh-58c0wv; see the [Retire Pants ADR](design/retire-pants-adr.md)): its recipes,
plugin, `pants.toml`, BUILD files and proof manifests are gone from the tree.

| Profile | Fast command | Full command |
| --- | --- | --- |
| Native | `just check-native` | `just check-all-native` |

Native uses raw pytest for every core product test and every `packages/*/tests` directory, then builds
all uv workspace distributions with Hatchling. The full command also runs lint, docs, licences,
architecture and wire contracts, real-`bd` integration, and both operator demos. The retired
`pants_profile` marker is still deselected by the native lanes (`-m "not pants_profile"`) but no
test carries it. Tests tagged `pants:proven` are ordinary tests and are all collected natively.
`just check-attest-catalog` rejects missing or partially
wired steps and any recipe whose name contains `pants`.

`stateful-probe` runs a selected subset of `stateful-native` (the same marker expression, fence
and enforcing data-read guard, on four workers). bh runs it at `check` and `submit` when their
profile leaves the stateful key out, from `tests/stateful_probe.toml`; see
[`work.gate.stateful_probe`](CONFIGURATION.md#workgatestateful_probe--impact-selected-stateful-tests-at-check-and-submit).

The native core test closure is split into `stateful-native` and `root-composition-native`.
Together they cover the same root test files. The second recipe is the small package/API seam used
by selective package gates and includes all compatibility contracts. No gate checks Pants ownership
or
proven-test manifests.

Native is the selected primary: `just check` aliases `check-native`, and `just check-all`
aliases `check-all-native`. The beadhive hive configuration must name the corresponding
**explicit** commands in `work.validate_cmd` and `work.validate.submit`, `merge`, `union`,
`molecule`, `merge-main`, `postland`, and `push-main`. The push hook's
`gate_cmd` in `scripts/main-push-gate.sh` must name the same full command as `push-main`.
Using explicit strings changes the ledger's command hash when the profile changes; an ambient
environment variable cannot make an old verdict count for a different gate.

The selective catalog is `work.attest.keys` in the fleet's beadhive entry. The active native
profile uses its `paths` selectors. The active live strings are `just check-native` for ordinary
phases and `just check-all-native` for main-boundary phases. To switch profiles, update the fleet config,
the two aliases, and the push hook's `gate_cmd` in one reviewed change. Run
`just check-attest-catalog`. No Pants execution is required. Removing Pants from the tree does not
delete any Pants cache bytes already on a host; cache size may stay large until an operator
deliberately reclaims it.

## The advisory remote lane (GitHub Actions)

Beside the local profile, a hive can opt in to an **advisory** remote lane: the attest keys
listed in [`work.validation_remote`](CONFIGURATION.md#work-validation-remote) run again on
GitHub-hosted runners against the bead's exact submitted commit. It is off by default. The
lane never satisfies, carries or refuses a gate: `bh work submit` and `bh work finish` still
run their own local validation for their phase and decide on that alone.

- **Submit.** After the local keys pass and the review gate is open, `bh work submit` pushes one
  validate ref for the submitted commit and returns without waiting for the run. It prints
  `· advisory lane: pushed refs/heads/bh/validate/<bead>-<sha12> ...` and records the run under the
  hive's git-private `validation/advisory-runs/<bead>.json`. A push or network failure is one
  `⚠ advisory lane not started: ...` warning; the submit still succeeds. With the lane off,
  submit is unchanged and makes no remote call. `bh work submit --group` does the same once for
  the shared batch commit: one validate ref, named for the first member, and the run recorded
  under every member, so `bh work show` and finish find it for each of them.
- **`bh work show <bead>`.** Polls the recorded run once (it never sleeps), stores its verdicts
  as advisory records once it has completed, and lists one line per configured key with the run
  URL: `PASS`, `FAIL`, `ERROR` or `VACUOUS` from the results, `PENDING` while the run is still
  going, `MISSING` when the run completed without a result for that key. Red and missing keys are
  `⚠` warnings. Without a recorded run, it lists the stored results for the branch tip's exact
  tree.
- **`bh work finish <epic>`.** Before it validates, finish prints the advisory state of every
  bead in the molecule and of the container tip, the same way. A red or missing result is a
  `⚠` warning naming the key and the run URL; a bead with no recorded run, or a container tip
  with no recorded result is one `MISSING` warning. A container tip that was never sent to the
  lane (the normal case: nothing pushes it) is one `·` info line, "not sent to the advisory
  lane", not a warning; a tip run that exists and is red still warns. Finish then proceeds as
  before.

The lane only ever pushes refs under the effective `work.validation_remote.ref_base` (default
`refs/heads/bh/validate/`; one `bh/validate/<bead>-<sha12>` per submitted commit, force-updated on
resubmit). The repository's `validate.yml` push trigger must cover that base
(`branches: ["bh/validate/**"]` here); a repository that sets another base edits its trigger to
match, and `bh doctor` flags one that does not. They are never merged and never opened as pull
requests. A ref older than `prune_after_days` (7) is deleted by
`remote_push.prune_validate_refs`. Submit runs it after a successful push, at most once per
`prune_interval_hours` (24) per host (a stamp file; a failure is a warning, never a failed
submit); show and finish do not prune. Every git and gh call is bounded by
`git_timeout_seconds`, `push_timeout_seconds` and `gh_timeout_seconds`; a timeout is a warning
and leaves the run pending. Every push goes
through the one choke point in `beadhive.modules.work.application.remote_push`, which refuses
any computed ref outside the effective base before git runs. For one `prune_after_days` window
after an upgrade, the automatic prune also sweeps the lane's own wrappers left under the old base
`refs/heads/validate/` (exact `<bead>-<12 hex>` names only), then stops (see the
[migration runbook](runbooks/validation-routing-migration.md#the-validate-ref-base-bh-am7yv4)).
Auth is whatever `git` and `gh` already have; no token is read or printed.

**Pruning by hand.** From a clone of the hive, as the operator (this ignores the daily stamp;
it deletes only expired refs under the effective base, `refs/heads/bh/validate/` by default, and
prints the ones it removed; pass `legacy=True` to also sweep the lane's wrappers left under the old
`refs/heads/validate/`):

```sh
uv run python -c 'from pathlib import Path; from beadhive.modules.config.contracts import RemoteValidationConfig as C; from beadhive.modules.work.application import remote_push as rp; print(rp.prune_validate_refs(C(enabled=True, repository="OWNER/NAME", keys=["unit"]), repo=Path("."), runner=rp.bounded_git_runner()))'
```

## Routed remote validation (opt-in, beyond the advisory lane)

The advisory lane above never counts. `work.validation_routing` places each key a gate still has
to run on a named backend, and `work.validation_trust` can let a **verified, signed** remote
verdict satisfy a `submit` or `merge` gate for a key you list: `shadow` first (verify and
record, never count), then `accept`. Both are off by default and `work.validation_remote` keeps
working, but the two cannot be enabled together in one hive. Profiles are unaffected: routing
places the keys a profile selects, it does not change which keys the profile selects, and it
applies only under `work.gate.model: keys`. See [VALIDATION-ROUTING.md](VALIDATION-ROUTING.md)
for what counts, the shadow agreement report in `bh doctor`, and the known limits, and the
[runbooks](runbooks/validation-shadow.md) for each step.
