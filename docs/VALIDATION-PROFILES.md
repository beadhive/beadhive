# Validation profiles

This repository has one validation profile, native. The Pants profile (`just check-pants`,
`just check-all-pants` and the `pants-*` recipes) was removed (bh-4aol6w); the Pants modules,
`pants.toml`, BUILD files and proof manifests stay in the tree as inert files.

| Profile | Fast command | Full command |
| --- | --- | --- |
| Native | `just check-native` | `just check-all-native` |

Native uses raw pytest for every core product test and every `packages/*/tests` directory, then builds
all uv workspace distributions with Hatchling. The full command also runs lint, docs, licences,
architecture and wire contracts, real-`bd` integration, and both operator demos. Tests marked
`pants_profile` execute the Pants engine; every native lane deselects them (`-m "not
pants_profile"`), so no lane needs the Pants launcher. Tests tagged `pants:proven` are ordinary
tests and are all collected natively. `just check-attest-catalog` rejects missing or partially
wired steps and any recipe whose name contains `pants`.

The native core test closure is split into `stateful-native` and `root-composition-native`.
Together they cover the same root test files. The second recipe is the small package/API seam used
by selective package gates and includes all compatibility contracts. Pants ownership and
proven-test manifests are no longer checked by any gate.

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
`just check-attest-catalog`. No Pants execution is required. Removing the Pants recipes does not
delete Pants package code, `pants.toml`, BUILD files, locks, proof manifests, or any Pants cache
bytes. Cache size may stay large until an operator deliberately reclaims it.
