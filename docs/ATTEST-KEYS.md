# Graph-derived attest keys

Beadhive can split a hive's validation gate into named **attest keys** and ask a build graph
which keys a change can affect. A green key may carry from one tree to another only when an
impact receipt proves its complete input closure unchanged. This is a per-key transfer, never a
claim that the new tree as a whole is green.

The default remains `native-full`: every change invalidates every key. Selective validation is
an opt-in optimization, and uncertainty always costs more validation rather than less.

## This repository's key catalog

The key catalog is configured under `work.attest` in the fleet configuration. The keys partition
`just check-all-native`, the push gate, and run only the native framework; Pants was
removed (bh-4aol6w, bh-58c0wv). `just check-attest-catalog` checks that partition and the explicit
native recipe graph, and fails on any recipe whose name contains `pants`. The live native profile uses
the path backend and keeps the catalog active; uncertainty falls back to the complete key set.

`just check-all-native` is generated from the keys: it discovers every `attest-*` recipe with
`just --summary --unsorted` and runs `just attest-<key>` for each in declaration order, so it has
no leaf list to edit. `just check-native` runs the keys named by the justfile `fast_keys` variable
(a named key subset). Adding a key needs only its `attest-<key>` recipe, a `KEY_RECIPES` entry in
`scripts/check_attest_catalog.py`, a row in the table below and the HQ catalog entry;
`just check-attest-catalog` names whichever piece is missing and enforces that each leaf is owned
by exactly one key and that the keys' leaves are the complete native gate.

### Gate model and phase profiles

`work.gate.model` selects the gate model: `legacy` (the default) or `keys`. Under `legacy` every
selective boundary runs every active key and nothing below applies; post-land, union and push-main
run their `work.validate.<phase>` command strings. Under `keys`, every boundary is evaluated per
key, not as a command string. The selective call sites (`check`, `submit`, `review`, batch
`submit`/`merge`, bead `merge`, `molecule` pre-land, `release attest --if-needed`), the post-land
re-validation of the integration tip (`postland`), the union-conflict re-validation (`union`) and
the push-main miss path all pass their lifecycle phase to the same evaluator, which:

1. runs the runtime catalog drift check (below). On drift it runs that phase's legacy command
   instead of any key and records no key proof;
2. evaluates only the keys of the phase's profile and reports every other active key as
   `not required by <phase>`.

The `work.validate.<phase>` strings are therefore only fallbacks under `keys`: they run on drift,
and for a hive with no catalog. A push-main miss (no exact-tree aggregate verdict, no attested
green tree) runs only the keys that are absent for the pushed tree, then re-asks the one
`attested_green` predicate; any doubt runs the full gate command as before (this miss path needs
`work.gate.push.accept_attested_green`, below). `bh release attest --if-needed` requires the keys
selected by the project's `release` profile.

`work.gate.profiles` maps a phase (`check`, `submit`, `review`, `merge`, `merge-main`, `molecule`,
`postland`, `union`, `release`, `push-main`) or `default` to `all`, a `work.gate.subsets` name, or
an explicit key list. Every phase is configurable and an unlisted phase uses `default`,
which requires every active key when unset. A `merge-main` profile wins for a merge onto the
integration branch, else `merge`. Projects define and name their own subsets and choose the
strictness and policy at each boundary. There are no prescribed strictness levels or fixed
profile names; `all` is the built-in wildcard for every active key.

As advisory defaults, projects can start with all keys at publication boundaries, use smaller
subsets for frequent feedback, and increase coverage where their risk and evidence justify it.
These are policy choices, not validator restrictions. Unknown phases, subset names or key names
are rejected. At run time, a profile that cannot be resolved, or that names a key outside the
catalog, requires every active key. Profile proof covers only that phase's required keys; it
never creates green evidence for omitted keys.
Release preflight, preview and await also consult the release profile. A narrower release
profile does not record a full-gate command verdict, so it cannot satisfy a broader push profile.

```yaml
work:
  gate:
    model: keys
    profiles: {check: fast}
    subsets: {fast: [docs, unit]}
  attest:
    drift_check: "uv run python scripts/check_attest_catalog.py --live-catalog -"
```

### Runtime catalog drift check

The catalog lives only in HQ (`work.attest.keys`); there is no repo catalog file. `just
check-attest-catalog` catches drift at lint time. For runtime, a hive may opt in with
`work.attest.drift_check`, an opaque command bh runs at the evaluated revision's checkout with the
live catalog (`[{name, cmd, enabled}]`) as JSON on stdin. Exit 0 means no drift. Any other exit, a
timeout (`work.attest.drift_check_timeout_seconds`, default 60) or an unset command under
`work.gate.model: keys` is drift, and `selective_validation.catalog_ok` returns False. A clean
result is cached by (tree, catalog digest, drift-check command hash), so an HQ catalog edit forces
a re-check. Unset
(the default) changes nothing. This repository's command is
`uv run python scripts/check_attest_catalog.py --live-catalog -`, which compares the live keys
and `just attest-<name>` commands against the justfile recipes, `KEY_RECIPES` and the table below.

### Accepting per-key proof at the push hook

`work.gate.push.accept_attested_green` (default `false`; per hive or global) lets the
`push-main` pre-push hook accept the exact pushed tree when
`selective_validation.attested_green(..., "push-main")` holds: every active key is current or
carried at that tree, none is red, the catalog has not drifted and `work.always_run` passes. The
hook then exits 0 and prints each key's state. An absent or red key, drift, or any error falls
through to the existing path unchanged: the aggregate `work.validate.push-main` lookup, then the
full gate in `scripts/main-push-gate.sh`. With the flag off, nothing here runs and the hook behaves
as before. The hook file holds no logic; the decision lives in `prepush.check_push_main`.

### Check-phase subset of a key routed remotely at submit

When `work.validation_routing` sends a key to a remote entry for submit, `bh work check` need not
run all of it locally: its full command runs at submit, before review and merge (bh-xx29pj). A
hive opts a key in by defining the justfile recipe `check-subset-<key>` (the prefix is
`work.gate.check_subset.recipe_prefix`). At `check`, and only there, `bh` then runs
`just check-subset-<key> <base>` (the check's measuring base) in place of the key's command,
locally and never routed, when all of these hold; otherwise it runs the full key as before:

- `work.gate.check_subset.enabled` is not `false` (per hive over global, default `true`);
- `work.gate.model` is `keys`;
- the `submit` profile requires the key, so a full run follows;
- the entry submit's router would try first for the key is remote: the effective
  `work.validation_routing` (the hive over the global section, then this host's `enabled: false`)
  is walked in priority order with the router's static skips (`accepts.keys`) and duration skip
  (`accepts.max_expected_s` against the key's measured or declared expected wall), so a local
  entry listed first, or a remote whose `max_expected_s` excludes the key, runs the full key at
  check. Health, capacity and trust are the submit gate's runtime facts: wherever submit then
  places the key, it runs the full command.

Check prints one line per key with a subset recipe: the subset command and why, or
`full key at check` and why. The subset's verdict is recorded under its own command, so it never
stands in for the key: submit's exact-tree reuse looks up the key's full command and runs it. A
change that breaks a case outside the subset therefore fails at submit, before review and merge.

This repository also defines `check-subset-packages`, `check-subset-bd-cli` and
`check-subset-hq-storage` (bh-c0291r): each is the key's lint, format, sandboxed sync and tests
without the wheel builds, which the full key still runs at submit. The selector treats them
exactly as it treats `check-subset-rust`.

This repository's `check-subset-rust` runs what `attest-rust` runs, except that its test step
(`scripts/rust-check-subset.py`) builds the workspace exactly as `cargo test --workspace` does and
runs every unit and integration test binary but the payload parity binaries (`native_replay`,
`native_config_write`, `native_config_parity`, `native_bd`) that no changed path selects; it
leaves the `uv-download` feature build (its clippy pass and its tests) and the doctests to the
full key. The selection fails closed. Each parity binary's inputs are listed file by file: native
operation sources (with the code each one uses, so `ops/work_read.rs` selects `native_bd` too),
recordings and templates, the replay's harness import closure, the parity fixture and the
payload's config side. A changed path under a watched tree (every crate, the workspace manifests,
`Cargo.lock`, `rust-toolchain.toml`, `tests/oracle`, `tests/harness`, the fence,
`pyproject.toml`, `uv.lock`) that no input attributes, and that is not on the justified inert list
(non-parity test binaries, `#[cfg(test)]` modules, the generator crate, unread fixtures), runs all
four parity binaries and is reported as an unattributed shim/build/harness change. Shim code
outside the native operations, `build.rs`, `buildscript/`, `vendor/`, the manifests and any new
file fall there. Guard tests require that every crate source and build input is attributed, inert
or runs all four, and that no file runs fewer parity binaries than a file that uses it. The script
prints which parity binaries run and the paths that chose them.

**The key's selectors are the same list** (bh-ob7h48). `KEY_SELECTORS` in that script is derived
from the parity inputs, plus the workspace files, `tests/oracle/*` and the payload environment
(`pyproject.toml`, `uv.lock`, `.python-version`), so a change to the payload's config code,
command dispatch or bd passthrough, or to the oracle tree or its harness, also makes the `rust`
key affected. That is not every change that can move a parity answer. The published selectors
(`hives.bh.work.attest.keys`, the operator's to set) must equal it; a test compares them with the
committed snapshot, which may still hold the older, narrower list until that publication. Until
then nothing changes at runtime.

The list is deliberately not everything a parity test opens. The payload imports about half of
`src/beadhive` and most of `packages/` to start, so listing that would re-run `rust` on most
changes. Listed: the config code, how a command is dispatched, and the bd passthrough's own path.
Not listed, although a parity run executes code there: the command tree (`cli.py`), the guards and
process runner, plugins, telemetry, logging, identity, registry and HQ modules. A change only
there reuses an older `rust` result; the release still runs the whole key on GitHub.

One case is known to matter: the bodies of `config set` and `config unset` are in `cli.py`, and
`native_config_write` compares them, so a change to them alone reuses an older result. `cli.py`
is left out because nearly every command change touches it. bh-g7m2no moves the two commands next
to `config get`, where the key covers them.

Measured on the factory (bh-xx29pj, cold target directory, warm sccache, binaries one at a time):
the full key 5.2 min. The fail-closed subset with all four parity binaries took 3.5 min (load 3 to
5): fmt and clippy 47 s, the test build 43 s, the non-parity test binaries 24 s, the parity
binaries 77 s (`native_replay` 39 s, `native_config_write` 18 s, `native_config_parity` 14 s,
`native_bd` 7 s), `bd-api-v0-client-check` and `cargo deny` 19 s. Without them that is about
2.2 min, and about 2.9 min with `native_replay` alone (one replay-only operation's source). The
first table, which failed open, measured 2.2 to 3.6 min with no parity binary and 4.0 min with all
four at load 3 to 7; the difference is which changes select them, not their cost. A change to
`runtime/launch.rs` or `Cargo.lock` ran no parity binary there and runs all four now.

### HQ is the single catalog source

The key catalog (`work.attest.keys`) lives only in HQ, per hive. There is no repo manifest and no
second copy to keep in step: `bh` reads the live catalog at run time. The only repo-side artifacts
are the `attest-<key>` justfile recipes and the drift guard, which compares them with the live
catalog (next section). `work.gate.subsets` and `work.gate.profiles` name keys from that catalog;
`bh config validate` rejects an unknown key or subset name when a catalog is in effect.

### Gate settings reference

Every field defaults to today's behaviour, so a hive that sets none of them is unchanged. All of
them resolve per hive over the global value; `bh config validate` checks them.

| Field | Default | Rollback |
|---|---|---|
| `work.gate.model` | `legacy` | Set `legacy`. Restores command strings at post-land, union and push and the aggregate-only push lookup. No ledger migration is needed. |
| `work.gate.profiles.<phase>` | unset: every phase uses `default`, which is `all` when unset | Remove the entry. Every phase is configurable; profile names and strictness belong to the project. Profiles are read only under `model: keys`. |
| `work.gate.subsets.<name>` | none | Remove the subset (and any profile naming it). |
| `work.gate.carry.high_water` | unset: on under `keys`, off under `legacy` | Set `false` to restore single-hop carry sourcing. |
| `work.gate.carry.max_roots` | `3` | Set `0` to disable the ledger scan for extra roots (the base's own root is still tried). |
| `work.gate.push.accept_attested_green` | `false` | Set `false`. The push hook goes back to the aggregate lookup and the full gate. |
| `work.gate.check_subset.enabled` | `true` | Set `false`. `check` runs every key's full command again. Only keys with a `check-subset-<key>` recipe are concerned. |
| `work.gate.check_subset.recipe_prefix` | `check-subset-` | Remove the override. |
| `work.attest.drift_check` | unset | Unset it. Under `model: keys` an unset command counts as drift (the phase's legacy command runs, no key proof is recorded), so set it before switching to `keys`. |
| `work.attest.drift_check_timeout_seconds` | `60` (must be greater than 0) | Remove the override. A timeout counts as drift. |

The fastest whole-model rollback is one setting, `work.gate.model: legacy`. The narrower switches
above revert one feature each; `work.attest.impact.backend: native-full` (see
[Operation and rollback](#operation-and-rollback)) invalidates every key on every change.

### Fleet example: the approved bh profiles

This is a dated snapshot (2026-10-14, before the `rust` key) of hive bh's operator-selected
policy, after the configurable-profile fix (0.25.1), published at HQ revision `i0tfpfh7u0qj46cktgmtn3dat8jp5sol`.
`fast` and `inner` are this hive's subset names, not prescribed profiles.
Wall times were measured at `2e60e00f`.

| Key | What it runs | Wall time |
|---|---|---|
| `docs` | `lint-md` | 17 s |
| `unit` | `lint`, `license-check` | 10 s |
| `architecture-contracts` | `architecture-structural-check` | 65 s |
| `packages` | `packages-check`, `beads-client-check` | 46 s |
| `bd-cli` | `bd-cli-check` | 47 s |
| `hq-storage` | `hq-storage-check` | 27 s |
| `root-composition` | `root-composition-native`, `root-workspace-check` | 214 s |
| `demos` | `demo-local-loop`, `demo-live-ingress` | 184 s |
| `stateful` | `stateful-native` (about 10.5k tests) | 596 s |
| `integration` | `require-bd`, `test-integration-land` (Dolt) | 467 to 612 s |

```yaml
work:
  gate:
    model: keys
    subsets:
      fast: [docs, unit, architecture-contracts, packages, bd-cli, hq-storage]   # about 3.5 min worst case
      inner: [docs, unit, architecture-contracts, packages, bd-cli, hq-storage, root-composition, stateful]   # no Dolt lanes
    profiles:
      check: fast        # local loop; the developer adds targeted tests
      review: fast       # reviewer re-check; usually reused from submit
      submit: inner      # catches stateful and composition reds before review
      merge: inner       # bead into a container
      union: inner       # plus selector filtering on the delta
      merge-main: inner  # bh chooses eight keys for land
      molecule: inner
      postland: inner    # matches bh's land policy
      release: all       # bh chooses every key for release
      push-main: all     # push adds missing integration and demo evidence
    push:
      accept_attested_green: true
```

Each profile is still filtered by the path selectors and satisfied by exact-tree reuse or carry, so
an unaffected key never re-runs. Under the legacy model every selective boundary ran all ten keys
(carry-forward was off; only exact-tree reuse applied).

Rationale: the integration and demo keys (Dolt and live, 3 to 10 minutes, the most load-sensitive)
leave the inner loop and run at push or release in this policy. Push reuses the eight land keys
and adds only missing integration and demo evidence; qualifying carry can avoid either command.
The subsets, attested-green acceptance and slots engine were unchanged by this publication.
`stateful` stays at submit because every red in the 2026-10-12 overnight sample was a stateful
red; revisit that with bh-kdbfr (the `check-native` scope). Other projects choose their own key
sets, names and phase policies based on their workflow and acceptable risk.

Note that the justfile `fast_keys` variable is separate: it is the subset `just check-native`
runs, not the HQ `fast` subset above.

### Policy: plain selective submit and merge is the default

Plain `bh work submit` and `bh work merge` (selective, key-based) are the default for every bead.
`bh work submit --override-validation` and a hive's `work.validation_bypass` are audited
exceptions, not routine tools: use them only for a broken gate or an incident, with a reason, and
see [Emergency validation bypass](WORK.md#emergency-validation-bypass) for the audit trail. A
bypass is never a green key proof. Do not reach for either to skip a slow or red key; fix the key,
narrow the profile, or carry.

### Model predicate status

`attested_green` requires `work.gate.model: keys`, including when every key has green evidence.
Under `legacy`, `release attest --if-needed` uses the full gate's exact-tree aggregate proof
through `clean_checkout(reuse=True)`. Rolling back the model therefore preserves release
attestation without interpreting key evidence as aggregate proof.

| Key | Opaque command | Selector | Covers |
|---|---|---|---|
| `docs` | `just attest-docs` | `attest:docs` | Markdown lint |
| `unit` | `just attest-unit` | `attest:unit` | Ruff and licence policy |
| `stateful` | `just attest-stateful` | `attest:stateful` | Native stateful suite (hermetic fence) |
| `root-composition` | `just attest-root-composition` | native paths | Root tests that compose workspace package APIs, plus `tests/contracts`; also runs the module-inventory totality check |
| `integration` | `just attest-integration` | `attest:integration` | Landing integration tests |
| `architecture-contracts` | `just attest-architecture-contracts` | `attest:architecture-contracts` | Architecture, transport, wire, and proof contracts |
| `packages` | `just attest-packages` | `attest:packages` | Ruff and tests for every other `packages/*` distribution; also runs the module-inventory totality check |
| `bd-cli` | `just attest-bd-cli` | `attest:bd-cli` | Ruff and tests for `packages/beadhive-bd-cli` only |
| `hq-storage` | `just attest-hq-storage` | `attest:hq-storage` | Ruff and tests for `packages/beadhive-hq-storage` and `packages/beadhive-hq-storage-dolt` only |
| `rust` | `just attest-rust` | native paths | Cargo workspace (`crates/`): nightly rustfmt check, clippy, tests, the generated bd `/v0` client's drift check, cargo-deny; also runs the module-inventory totality check |
| `demos` | `just attest-demos` | `attest:demos` | Local-loop and live-ingress operator demos |

The `rust` key (`just attest-rust`) is the Cargo workspace gate (bh-k0z8wb, Decision 10 of
`docs/design/rust-front-end-python-payload-adr.md`). The workspace is the root `Cargo.toml` with
its members under `crates/` (bh-3aosny). With no root `Cargo.toml` the recipe prints
`no Cargo workspace` and exits 0, so it is safe on a tree that predates the workspace; a `crates/`
directory or `Cargo.lock` without a root `Cargo.toml` fails instead. With a root manifest it
runs `rust-fmt-check` (the pinned nightly named by `rustfmt-nightly.toml`), `rust-lint`, `rust-test`,
`bd-api-v0-client-check` and `rust-deny`, each sourcing `scripts/rust-env.sh`.
`bd-api-v0-client-check` (bh-euz8ao) is the Rust analogue of `beads-client-check`'s
`regenerate.py`: it checks the pinned `/v0` spec's sha256, regenerates
`crates/beadhive/src/bd_api_v0/generated.rs` in memory with progenitor and fails on any byte of
difference; `just bd-api-v0-client-regen` rewrites it. That helper finds cargo on `PATH` or in
rustup's proxy directory and cargo-deny on `PATH` or through `mise which`, and wires sccache
lazily: `CARGO_INCREMENTAL=0` only when a wrapper resolves, otherwise it stays unset.
`CARGO_BUILD_JOBS` follows the broker grant (`BH_GRANT_CPUS`) first, then an inherited value,
else 4 (the key reserves 2 to 4 CPUs, 2048 MB). On a memory-backed checkout root it moves
`CARGO_TARGET_DIR` to disk. The key was published at HQ revision
`lfi1ntem0og0des68hv0pf7ilobt56il`, with `rust` added to the `fast` and `inner` subsets, when its
recipe landed on main with M1.0 (bh-wln2rd). An active key without its recipe, or a recipe without
its catalog entry, trips the drift check.

Cross-worktree cache check (bh-7snv6m, 2026-12-09): `just rust-build` in a second worktree of the
same tree, against an empty cache populated by a first worktree, hit 26 of 29 compile requests
(89.7%; Rust 25 of 28) with the default per-worktree `SCCACHE_BASEDIRS`, so no wiring change was
needed. Wall time was 13 s cold and 10 s warm because this workspace is small. The rate is
reported by `just rust-cache-stats`. Caveat: the measurement used an isolated cache (its own
`SCCACHE_DIR` and port), only `just rust-build` on a small workspace; clippy and test were not
measured.

Stray-server cap and basedirs (bh-rn5oyv, 2026-12-22): every cargo call in this repo (the `rust-*`
recipes and `cargo build --release`) sources `scripts/rust-env.sh`, and nothing else sets
`RUSTC_WRAPPER`, so the only paths that start a server without that env are a bare `sccache`
command (such as `sccache --show-stats`) and an agent's own cargo with a wrapper exported. Such a
server kept the 10 GiB default cap and no basedirs until it idled out. `just rust-cache-pin`
(`scripts/sccache-pin.sh`) writes `[cache.disk] size` (30 GiB) to the per-user sccache config
(`$SCCACHE_CONF`, else `${XDG_CONFIG_HOME:-~/.config}/sccache/config.toml`) without rewriting an
existing file; sccache 0.22.0 reads it on any start, so the cap no longer depends on the env.
Basedirs cannot be pinned portably: `basedirs = [...]` is a valid top-level config key, but sccache
strips only the prefix, so the entry must be the checkout root and one static value cannot cover
many worktrees. `rust-env.sh` keeps exporting it per checkout and a running server reads it per
compile, so a stray server loses only its cap. Caveats: env `SCCACHE_DIR` replaces the whole file's
disk section (the repo never sets it), and a running server keeps its cap until restarted.
Measured with a private server (port 14599, fresh 195 MB cache, config-only start showing
`Max cache size 30 GiB` and no basedirs), `cargo build -p bd-api-v0-client-gen` under
`rust-env.sh`: worktree 1 cold 0 hits of 122 misses; worktree 2 at a different path 88 hits of 122
(72.1%, 34 misses unexamined); a rebuilt worktree 2 then 122 of 122.

sccache pin (bh-v0ztsf, 2026-12-21): `.mise.toml` pins sccache 0.22.0 (floor 0.21.0: Rust basedirs
shipped in 0.20.0, and a shared server needs 0.21.0's per-compile `SCCACHE_BASEDIRS`), and
`rust-env.sh` also sets `SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS=CARGO_MANIFEST_DIR,CARGO_MANIFEST_PATH`
so a crate that bakes its manifest path is keyed per checkout. `SCCACHE_CACHE_SIZE` stays bounded
(30G default). The cache directory is unchanged, so the existing cache is reused: 0.17.0 entries
stay on disk but Rust keys hash differently under 0.22.0, so each crate misses once and refills.
A running server keeps its old binary until restarted by the operator; the live server was not
touched. Measured with a private server (port 4399, 2G cache, scratch dir, since deleted):
`cargo build -p bd-api-v0-client-gen` cold in one checkout, 122 misses of 124 executed (70 s);
the same tree at a different path then hit 122 of 124 executed with 0 new misses (15 s).

`packages` owns the template, Beads client, core, plugins, and worktrees distributions. The
template in `packages/_template` gives each package recursive source, resource, and test
targets tagged `attest:packages`; `just pkg <name> check` validates one package during
development, while `just packages-check` is the whole-tree recipe called by
`just attest-packages`. Copying the template to a new package and running `uv lock` includes it
in the workspace. The native catalog lists current package directories
explicitly so a new package remains uncovered until its validation ownership is reviewed. Every
package test runs under native pytest (`just pkg <name> test`). A package
backend is selected through plugin manifest discovery and a lazy bootstrap binding; the attest
key itself does not import or register backend implementations.

`beadhive-bd-cli` has its own dedicated `bd-cli` key instead (bh-vq34o): it implements
`beadhive-core`'s ports and changes far more often than the rest of `packages/*`, so folding it
into the shared `packages` key would invalidate every other distribution's proof on every touch.
Its targets carry `attest:bd-cli` rather than `attest:packages`, and `just bd-cli-check` — not
`just packages-check` — is its whole-package recipe, called by `just attest-bd-cli`. The native
`bd-cli` selector also includes `beadhive-core`, `beadhive-beads-client`, `pyproject.toml`, and
`uv.lock`, because its proof depends on those package APIs and the resolved dependency graph.

The two HQ storage packages (`beadhive-hq-storage`, `beadhive-hq-storage-dolt`, bh-wnhkn) share
one dedicated `hq-storage` key rather than `packages`: they move together with the port contract
and would otherwise invalidate every other distribution's proof. Their targets carry
`attest:hq-storage`, and `just hq-storage-check` is the whole-key recipe called by
`just attest-hq-storage`. The key's native selector must include both package directories plus
`pyproject.toml`, `uv.lock`, `justfile` and `scripts/*`, like the other package keys. The wheel
vendors both import packages and the `hq-storage` dependency group installs them for dev/CI.

Both native package keys select `justfile` and `scripts/*`. Those paths cover the recipe bodies,
the hermetic fence, watchdog, pytest report wrapper, and package test-path discovery instead of
maintaining a second fragile list of runner helpers. Both also select `pyproject.toml` and
`uv.lock` for Ruff, workspace, build, and resolution inputs. Direct `beadhive-bd-cli` paths remain
excluded from `packages`, while its core and Beads-client dependency inputs select both keys.
Every package sync and build is package scoped: `packages` validates the template, core, plugins,
and worktrees; its Beads-client leaf owns that distribution; and `bd-cli` owns its distribution.

The native `@root-composition` selector expands to workspace distributions consumed by the root
project. Consumption is derived from direct and optional project requirements, every dependency
group (including included groups), and workspace package source roots vendored into the root
wheel. A package-only change selects its package key and `root-composition`; it does not select
the complete stateful, integration, or demo keys. `scripts/root_composition_tests.py` registers
the root tests for each consumed package and always includes `tests/contracts`. The ordinary and
full native profiles run `stateful-native` and `root-composition-native` as disjoint pytest file
partitions, so this optimization removes work only from selective package gates. A root source
change selects both partitions and the other root keys. An unknown path or an impact backend
error still falls back to every key.

`root-composition` also owns `root-workspace-check`: the package tests/build and the root
release smoke artifact. The build directly imports the root distribution, while the root wheel vendors
five workspace libraries including bd-cli, so those operations cannot belong to either isolated
package key. The full native gate lists this leaf exactly once. Its native selector
includes `src/*`, `README.md`, `scripts/*`, root metadata, every derived consumed package, and
`docs/design/*.md`; the last pattern covers the compatibility ledger read by a contract test.

The key command receives no changed-path or package argument. It therefore runs the deduplicated
union of every registered package's root tests, rather than claiming per-package command
narrowing. On the measured bh-3quwp command implementation, that conservative union is 27 files
and 700 items: the root pytest leaf took 34.740 seconds, while the complete key took 49.530 seconds
for 734 items after its 34-test root-artifact leaf. The impact backend requires every derived
root workspace dependency to have a `PACKAGE_TESTS` entry; a missing entry makes resolution fail
closed to all keys instead of silently omitting an unknown root test closure. It also scans direct
imports in root tests and requires each package consumer to appear in that mapping or the
registered contract set.

The final combined v0.20.0 wave tree (`7f9d4ba6`, tree `89cc1ed8`) also measured the full root
path with its required cross-blocker fixes. Its six selected keys passed in 1,131.720 seconds:
`unit` 1.690, `stateful` 461.010, `root-composition` 51.370, `integration` 375.750,
`architecture-contracts` 83.490, and `demos` 158.410 seconds. The stateful partition collected
8,857 items and passed 8,846 with 11 skipped; root composition passed 699 of 700 root items with
one skipped, 34 root-artifact tests, and the release smoke. Against the 939.531-second five-key pre-split
sample, adding root composition makes the new six-key total 192.189 seconds (20.46%) higher. The
corresponding five after keys total 1,080.350 seconds, 140.819 seconds (14.99%) higher. The
package-only `packages` plus `root-composition` sample remains 73.750 seconds, a 91.6% reduction
from its 881.544-second pre-split selection.

Native architecture and lifecycle gates need no proven-tests manifest when a new package test is
added. `scripts/native_package_tests.py` discovers native package test roots directly from the
workspace; its behavioral contract executes a newly created package test. Because the recipe passes
its output through shell command substitution, discovery
rejects path names containing shell metacharacters or whitespace before emitting the raw argv.
The root-composition renderer applies the same validation to registered root tests and discovered
contract tests before emitting raw paths or `--ignore` arguments. Its standalone validation
recipe runs before either consumer performs command substitution, so an invalid render cannot
degrade into pytest's default full-tree collection.

Keys are policy, not test-framework plugins. `cmd` is an opaque string that Beadhive executes
verbatim. A key is required unless configured with `policy: optional`. An optional key may be
absent or return the explicit unknown exit code 75 without blocking, but a real nonzero result
always blocks.

Execution state is a separate axis from evidence policy. Set `enabled: false` only with a
non-blank `disabled_reason`; the key is then visibly skipped on every selective run and is
absent from impact resolution, aggregate proof, and the carry ledger. `bh config validate` and
`bh doctor` warn while the deviation remains configured. An optional timezone-aware
`disabled_until` makes a temporary exception fail closed: at or after that instant the key runs
again even if `enabled` was not restored. For example:

```yaml
- name: stateful
  cmd: just attest-stateful
  policy: required
  enabled: false
  disabled_reason: "temporary capacity incident bh-example"
  disabled_until: "2026-09-22T00:00:00Z"
  selectors: {<backend>: "attest:stateful"}
```

Re-enable by setting `enabled: true`; retained reason/expiry metadata is inert, so toggling the
single execution flag restores the enabled behavior without changing the key's command, policy,
or selectors.

There is no selectorless attest key. `require-bd` observes host `PATH`, but that does not make it
globally relevant: it guards `attest-integration`, whose pytest selection can otherwise skip
vacuously when `bd` is absent. The demos perform their own executable preflight and fail rather
than skip. Code and config
changes select `attest:demos`, and the demos run hermetically.

The stateful command collects every non-integration test natively, including every test tagged
`pants:proven` (the tag is inert metadata left from the retired Pants profile; the native lanes
never omit those tests). The Pants partition proof, ownership check and developer recipes are gone
(bh-4aol6w, bh-58c0wv). The `pants_profile` marker survives only as a retired deselection no test
carries.

## Receipt and backend contract

Core code depends on one build-system-neutral port:

```text
ImpactResolver.resolve(repo, base_rev, head_rev, keys) -> ImpactReceipt
```

An `ImpactReceipt` records the backend and version; base and head trees; changed and unowned
paths; global inputs hit; invalidated and unaffected keys; evidence mapping keys to backend unit
identifiers; a fallback reason; elapsed time; and a content digest. The digest is stored with
each carried verdict.

A backend must determine:

1. which unit owns every changed path, including deletion ownership from the base tree;
2. the transitive dependents of those owners; and
3. which keys select those affected units.

The default backend is `native-full`, which invalidates every key on every change. Other backends
are plugin-supplied through the `build.impact` capability; core imports the public contracts and
selects runtime bindings at bootstrap, with no static dependency on any backend implementation.
Pants was an implemented backend and was removed (bh-l9c12c): a config that still selects
`work.attest.impact.backend: pants` warns and falls back to `native-full` (see
`src/beadhive/bootstrap/removed_impact_backends.py` and
[Configuration](CONFIGURATION.md#pants-removal)).

A backend may also tag owners with exactly one change category (`code`, `test-only`,
`build-system`, `docs`, `config`). A changed owner without exactly one known category makes the
resolver fail closed to the full key set, and a build-system owner forces the full set because it
changes the graph oracle itself.

The same port admits other build graphs without changing gate consumers:

- Turborepo can run `turbo run <tasks> --filter=...[<base>] --dry=json`, map affected task names
  to keys, treat `globalDependencies` as global inputs, and require enforced task `inputs` before
  declaring a key proven.
- Bazel can intersect `rdeps(//..., set(<changed files>))` with
  `attr(tags, "attest:<key>", //...)`, treat workspace/module files, `.bazelrc`, and toolchains
  as global inputs, and use its sandboxed actions as proof of declared inputs.

These are mapping sketches, not claims that Turborepo or Bazel adapters are implemented.

## Remote verdicts and routing

By default a remote run of a key is advisory and never replaces the local run. A hive can opt in
to `work.validation_routing`, which places gate keys on named backends, and to
`work.validation_trust`, which decides what a remote verdict counts for. An accepted remote key
leaves no local `runs/`, `verdicts/` or `carried/` record; its proof is an attested record kept
beside them and re-verified at every use, including when a later gate reuses the exact tree.
A remote result that is
red, unknown, unsigned or fails any check never counts and never blocks: the key runs locally.
`shadow` records the verdict with every check's result while the local run still happens, and
`bh doctor` reports per key how the remote and the executed local results agree. Rollback is
`mode: off`, or routing `enabled: false`. Details: [VALIDATION-ROUTING.md](VALIDATION-ROUTING.md).

## Fail-closed rules

Every backend follows the same rules:

1. An unowned changed path invalidates every key. A missing owner never means safe.
2. A changed global build input invalidates every key. Global inputs include `pyproject.toml`,
   `uv.lock`, `justfile`, `.mise.toml`, and `scripts/hermetic.sh`.
3. A resolver error, timeout, unavailable backend, or backend-version mismatch falls back to
   `native-full` and records the reason. This `on_unresolved: fallback` policy is the normative
   production mode. Developers diagnosing selection may opt one hive into `strict`, which exits
   76 with the reason before any key runs instead of paying for the conservative all-key run.
4. An owner with no category tag, an unknown category, or more than one category fails closed to
   every key.
5. A selected unit that the backend has not proven makes its key depend on every change. A key
   without a selector does too.
6. A command that reads Git metadata or other state outside the graph never carries.

Only a current green verdict can be a carry source. Carries do not chain (see
[high-water source discovery](design/attest-keys-single-gate-model-adr.md#35-high-water-source-discovery-for-carries-the-chaining-fix),
which adds candidates without changing the rule), do not refresh the
source verdict's age, and never transfer red or unknown results.

### High-water carry roots

When a base tree only holds a *carry* of a key, the next transition can still carry the key, from
the run that earned it (attest-keys ADR, section 3.5). With `work.gate.carry.high_water` on (unset
follows `work.gate.model`, so it is on only under `keys`), the evaluator tries these roots in order
for each unaffected key with no run on the base:

1. the `source_tree` / `source_run_id` of a valid carried record on the base;
2. the newest `work.gate.carry.max_roots` (default 3) distinct trees holding a green run of the
   same command.

A root must still read as a current, fresh, qualifying green run of the same command, and its
recorded commit must resolve locally to that exact tree; otherwise it is skipped. Each distinct
root is resolved once, **root to head directly**, over the same keys as the base receipt (so a
path owned by any active key, such as a docs page under the `docs` key, is owned in the root span
too), and the key carries only when that receipt has no fallback, no unowned path, no global input
and lists the key unaffected. The carried record
keeps the root's `source_tree`, `source_run_id` and `at`, so TTL still runs from the root run.
A base whose own verdict is current (green, red or unknown) is never routed around. The evaluator
prints the root tree and the receipt digest for every such carry. `high_water: false` restores
single-hop sourcing.

## Operation and rollback

Enable a plugin-supplied impact backend for one hive (`<backend>` is the name a bound plugin
registers; Pants is no longer one):

```yaml
work:
  attest:
    impact:
      backend: <backend>
      on_unresolved: fallback  # production default; use strict only to diagnose selection
    keys:
      - name: docs
        cmd: just attest-docs
        selectors: {<backend>: "attest:docs"}
      - name: demos
        cmd: just attest-demos
        selectors: {<backend>: "attest:demos"}
```

Normal `bh work check`, `submit`, `review --run`, `merge`, `finish`, and
`bh release attest --if-needed` consumers then resolve keys and print whether each key ran,
carried (including source tree and receipt digest), or remained unknown.

`check` and `submit` measure a bead from its fork point, the merge-base of the bead branch and
its integration base, in every integration mode. Source changes that other beads land on the
container or `main` after the fork are not part of the bead's receipt, so a docs-only bead still
carries the keys its own paths leave unaffected.

Batch lifecycle boundaries use the same proof model. `bh work submit --group` resolves the
shared batch branch once and records or safely carries a green verdict for each key it proves.
On an unchanged branch, `bh work merge --group` reuses those exact-tree, exact-command verdicts
and runs only keys whose proof is missing or invalidated. After the batch merge, the molecule
tree can reuse the same key proof when its content is byte-identical. A tree-changing rebase,
command change, expired verdict, red result, or unknown result forces that key to run again; a
rebase that preserves the tree does not invalidate tree-keyed proof.

The fallback and bypass contracts remain unchanged:

- With no key catalog, group submit and merge run the phase's monolithic `validate_cmd`; merge
  keeps its existing exact-tree reuse behavior.
- An enabled validation bypass audits one bypass of the monolithic phase boundary. It does not
  invoke key selection and creates no green key proof.
- Disabled or policy-skipped keys create no proof. A red, unknown, or interrupted key also
  cannot satisfy a later boundary.
- Under `work.gate.model: legacy` (or on drift fallback) a successful configured full gate
  expands into key proof only at the documented full-gate phases (`molecule`, `merge-main`,
  `push-main`, and `postland`) and only when the command is the exact configured partition.
  Ordinary submit and merge commands prove only keys they ran or safely carried from qualifying
  evidence.

For a one-off diagnostic, request the consumer's `--full` mode where exposed. To roll back a
hive, set `work.attest.impact.backend: native-full` (or remove the impact block). This retains
the catalog but invalidates every key, reproducing the conservative all-key behavior. Removing
the catalog restores the original single `validate_cmd` path. No ledger migration is needed.

`work.attest.impact.on_unresolved` layers per hive over the global setting like `backend` and
`timeout_seconds`. Its accepted values are `fallback` and `strict`; an invalid hand-edited value
degrades to `fallback` at runtime and is reported by `bh config validate`. Strict mode is a
deliberate development-only exception to the Attested Green invariant that impact uncertainty
may only invalidate more work: it makes unresolved selection an explicit error so developers can
observe and repair it. Exit 76 is distinct from key UNKNOWN (75) and from the release/decision
0–3 vocabulary.

### Key order, the evidence precheck, and fail-fast

Keys that must execute run **cheapest first**: each key is ranked by the median wall time of its
command's last 20 completed runs in the hive's validation ledger. A key with no measured run
keeps its configured position after the measured ones, so a hive with no history runs in
catalog order. Ordering is a scheduling hint only; it never changes which keys run or how their
results combine.

`work.validate.precheck` names an optional cheap command that runs before the first key
whenever at least one key must execute. This repository's command is
`just generated-evidence-check` (`scripts/check_generated_evidence.py`). On the factory host it
took 33 to 38 s as a command and 40 to 46 s inside `bh`, including checkout setup (measured for
bh-c23lc). A green verdict is reused for the same tree, so a `submit` right after a green `check`
paid about 5 s. It checks that checked-in generated evidence is current (the config
dependency ledger's ceilings, module evidence counts, native impact owners, operation catalog,
daemon OpenAPI and gateway contract), that the module inventory is total, and runs the config
evidence tests themselves. On a red result it names the artifact and the fix. A red precheck
blocks the boundary. Unset, nothing extra runs.

The tests are part of it because currency is not enough. Besides the generated files, they pin
literal values that no generator writes, such as the baseline ceiling on production config
importers and the structural-metrics invariants. A correctly regenerated tree can still fail them.
The config dependency ledger itself is a one-way ratchet (bh-j926ql): it commits per-file ceilings,
not line numbers or counts, so it goes red only when a file gains a legacy config importer or
patch point, never on a line shift.

#### Where to set it

`work.validate.precheck` is fleet-owned, so a host config that sets it is refused. Set it on
the hive's own entry:

```sh
bh config set hives.bh.work.validate.precheck "just generated-evidence-check"
```

Do not set the global `work.validate.precheck`. A hive's own `work.validate` map replaces the
global map instead of merging with it, so the global key never reaches a hive that has one (as
`bh` does), and it does reach every hive that has none, including hives with no such recipe.

The command runs in the checkout under validation, so it takes effect at the next selective
boundary of every branch of the hive, including work already in progress. A branch cut before
the recipe existed fails its precheck until it is refreshed from the integration branch. To roll
back, set the hive's value to an empty string, which reads as unset:

```sh
bh config set hives.bh.work.validate.precheck ""
```

`bh config unset` does not resolve `hives.<id>` paths and reports the key as not set.

#### On a red precheck

1. Run every generator the report names and commit the result.
2. If `config evidence assertions` is still red, read the failing assertion. Update a pinned
   count or line number in the named test as a reviewed change. Do not raise the production
   config importer ceiling to make a new importer fit; use `beadhive.config_consumer_ports`.
3. Run `just generated-evidence-check` until it is green, commit, and validate again.

Developers and dispatchers can run that recipe by hand before `bh work check` or
`bh work submit`.

#### Fail-fast

Fail-fast is opt-in per process: `BH_VALIDATION_FAIL_FAST=1` stops launching further keys after
the first blocking result (a red precheck, a red key, or a required key's UNKNOWN). Keys not
started are reported as `not run — fail-fast after <key>` and stay unproven, so the boundary
still fails. Without the variable every key runs and reports, as before. A red precheck alone
therefore still runs every pending key; the early exit needs the variable or the config key below.

`work.validate.fail_fast` (a string, default unset) is the config twin, so an operator can turn it
on per hive or per host instead of every shell and brief setting the variable. Like
`work.validate.precheck` it is a string entry in the free-form `work.validate` map, not a phase
command and not a schema change. Quote it: `fail_fast: "on"` (also `"1"`, `"true"`, `"yes"`,
case-insensitive). An unquoted YAML `true` is refused by the config loader (`bh config validate`
reports a schema type error), and any other string means off. The variable wins whenever it is
set and non-empty, truthy or not:

| `BH_VALIDATION_FAIL_FAST` | `work.validate.fail_fast` | red precheck | red blocking key |
|---|---|---|---|
| unset or empty | unset | all keys run | all keys run |
| unset | `"on"` | no key runs | later keys not run |
| unset | `"off"` or any other string | all keys run | all keys run |
| unset | unquoted `true` | refused by the loader | same |
| `1` | `"off"` or unset | stops | stops |
| `0` | `"on"` | runs all | runs all |

The full-gate phases (`molecule`, `merge-main`, `push-main`, `postland`) honour it too. The
repository ships it unset.

A developer seat sets it on the validation command itself:

```sh
BH_VALIDATION_FAIL_FAST=1 bh work check <id>
BH_VALIDATION_FAIL_FAST=1 bh work submit <id>
```

The cost is that one red result reports fewer failures: the keys after it do not run, so a second
independent failure shows up only on a later run. Leave the variable unset when you want every
failure from one run, for example when diagnosing a broad change, or at landing and release
boundaries.

`scripts/hermetic.sh` and the root `conftest.py` remove the variable, so a seat's choice never
changes how a test or demo behaves.

## Docs-only timing example

The motivating change, bh-hhpuo, modified two Markdown files and no code. On 2026-09-19 its
pre-selective landing ran `just check-all` twice, taking **more than 8 minutes per run**. The
equivalent commands used at the release and molecule boundaries were:

```sh
/usr/bin/time -f 'elapsed=%e s' just attest
/usr/bin/time -f 'elapsed=%e s' bh work finish <epic>
```

That historical before result is preserved as a lower bound because the original run recorded
“8+ minutes”, not sub-second precision. For a docs-only selective run, a selective backend resolves
the owned
doc and its proven dependents, runs only `docs`, and carries `demos` and every other eligible
unaffected key. The bh-1j3ei rollout records the directly observed after timings at
the two real boundaries rather than extrapolating them: the `.10` submit output is the docs-only
attest sample, and the epic's `finish` output is the land sample. Both outputs must name the
selected keys and receipt states; a fallback makes the sample a full-gate result and must not be
reported as a selective speedup.

As a component measurement on the `.10` docs-only tree, the selected docs command took **6.749
seconds** on a warm checkout:

```sh
TIMEFORMAT='elapsed=%R s'; time env -u FORCE_COLOR just lint-md
```

This is the key's execution time, not an invented `just attest` or `bh work finish` total; those
boundary measurements also include graph resolution, clean-checkout setup, and ledger work.

The first selective `.10` submit attempt took **547.701 seconds**. Under the pre-split catalog it
ran `always-run`, `docs`, and `stateful` green, but correctly refused to submit because four
required keys had no qualifying source verdict to carry. That is bootstrap evidence, not a
successful after result: seed current base verdicts before using it in a speedup comparison.

For future comparisons, start from a tree with current green verdicts, make only an owned docs
change, run the two commands above with a warm dependency cache, and retain both wall time and
the per-key output. Cache state, base/head revisions, backend version, and any fallback reason
belong with the measurement.
