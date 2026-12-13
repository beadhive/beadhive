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
