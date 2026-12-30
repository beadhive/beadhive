# bh development tasks. Run `just` to list.
# Operational commands (bd, rigs, labels, dolt) now live in the `bh` CLI.

# list available recipes
default:
    @just --list

# --file=Brewfile is REQUIRED, not decoration: a bare `brew bundle` honours a global
# $HOMEBREW_BUNDLE_FILE, so on any machine that sets one (a personal ~/.config/homebrew/Brewfile
# is common) bootstrap would silently install from THAT file and skip this repo's pins —
# including `beads` and `dolt`.
#
# `mise exec --` on the last two lines is LOAD-BEARING, not style. just runs each recipe line in
# its own shell, inheriting the environment bootstrap started with — i.e. from BEFORE `mise
# install` ran. mise installs into ~/.local/share/mise/installs/..., which is on PATH only once
# mise is activated, so line 3 cannot see what line 2 just installed. Measured on a bare Debian
# 13 host 2026-08-05: without these, bootstrap dies at `uv sync` with `sh: 1: uv: not found`,
# exit 127 (bh-q160.5). `just hooks` needs it for the same reason — lefthook is a mise tool too.
#
# It only bites a machine where nothing from .mise.toml was already on PATH — exactly a new
# host, never an existing dev's laptop. Test any change to these lines somewhere the toolchain
# is absent, or the bug looks fixed when it is only hidden.
#
# (Summary last on purpose: `just --list` shows the comment line immediately above the recipe.)
# install the toolchain (Homebrew bundle + mise) and dev deps + git hooks
bootstrap:
    brew bundle --file=Brewfile
    mise install
    mise exec -- uv sync
    mise exec -- just hooks

# fast gate: ruff + markdown + licenses + unit tests (the default validate_cmd)
#
# DELIBERATELY EXCLUDES `demo-local-loop` (bh-bwcxx). The demo is the one operator-facing
# artifact — it drives the `local` work-runtime tier end to end against a scratch hive and is
# what a reviewer runs when they don't trust the suite to have covered the integration — but at
# ~115s against a fast gate the rest of which runs in low single-digit seconds, folding it in
# here would roughly 20x every `just check` / `bh work check` invocation on every bead, most of
# which never touch the loop/dispatch path. It is wired into `check-all` instead (below), which
# is already minutes long. This is a recorded trade, not an oversight: bh-bwcxx shipped without
# either, and a rename inside the package broke the demo while `just check` stayed green.
#
# WHAT THIS COMMENT USED TO CLAIM, and why it was wrong (bh-4kq1b). It said `check-all` "is the
# gate actually enforced at the main-merge boundary (lefthook's pre-push `main-gate`) — so it
# DOES run before anything lands on main". Neither half held. The hooks were never installed in
# this repo's own clone (`just hooks` died at `lefthook: not found`, fixed below), and a
# PRE-PUSH gate is the wrong seam anyway for a hive whose work lands on LOCAL main via
# `bh work merge` / `finish`: local main sat 44 commits ahead of origin/main when this was
# found. Four integration tests were red on main for a whole molecule with every gate green.
# The enforcing seam is now the LAND itself — `work.validate.molecule` / `.merge-main` for this
# hive point at `check-all-native`, so `bh work finish` / `merge` runs it from a clean checkout before
# anything reaches main. The pre-push job stays as the belt to that braces.
# Native is the only validation framework (the Pants recipes were removed, bh-4aol6w).
check: check-native

# Stable fast entry points. Native collects the complete non-integration core suite directly.
# The fast profile is a NAMED KEY SUBSET (attest-keys-single-gate-model-adr.md section 3.7), not a
# second hand-listed leaf list: it runs `just attest-<key>` for each key in `fast_keys`. Every name
# must be a real key (check-attest-catalog fails closed on an unknown one). `packages` and
# `root-composition` are whole keys, so the fast profile also runs their `packages-check` and
# `root-workspace-check` leaves; the leaf-level list it replaced ran only `beads-client-check` and
# `root-composition-native` from them.
fast_keys := "docs unit architecture-contracts stateful root-composition packages"

check-native:
    #!/usr/bin/env bash
    set -euo pipefail
    for key in {{fast_keys}}; do
        just "attest-$key"
    done

# Compare the checked-in SDK and exercise the package without the root app.
beads-client-check:
    uv run --locked --offline python packages/beadhive-beads-client/regenerate.py
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups --package beadhive-beads-client
    ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py packages/beadhive-beads-client/tests -m 'not real_service'
    ./scripts/isolate --profile gate -- uv build --package beadhive-beads-client --no-build-isolation

# Every checked transport declaration: catalog, OpenAPI, gateway and roots. The projection
# inventory is not committed; tests/test_transport_inventory.py renders and validates it fresh.
transport-artifact-check:
    uv run python scripts/render_operation_catalog.py --check
    uv run python -m beadhive.daemon_openapi --check
    uv run python -m beadhive.gateway_contract --check
    uv run python scripts/render_transport_composition_evidence.py --check

# Deterministic product schema/route generation: checked JSON may never drift from code.
openapi-check:
    uv run python -m beadhive.daemon_openapi --check

# Catalog relationship for every Frame Bridge route; Gateway wire policy remains stable.
gateway-contract-check:
    uv run python -m beadhive.gateway_contract --check

# full gate: ruff + markdown + licenses + the COMPLETE suite (unit + integration).
#
# WIRED AT TWO SEAMS, and it needs both (bh-4kq1b):
#   1. THE LAND. `work.validate.molecule` / `work.validate.merge-main` on this hive's registry
#      entry point here, so `bh work finish` / `merge` runs it from a clean checkout before the
#      change reaches main. This is the seam that fires in practice — merges land on LOCAL main
#      and pushes are batched.
#   2. THE PUSH. lefthook's `main-gate` pre-push job (scripts/main-push-gate.sh), from bh-dfz2.
#      Necessary but not sufficient on its own: it is many lands downstream, and it does nothing
#      at all in a clone where `just hooks` was never run — which was this repo's own clone.
#
# TWO PASSES, not `(test FULL)` (bh-c1qp). FULL is the empty marker expression, which the `test`
# recipe read as "not the FAST set" and so dropped `-n auto` — running all 3767 tests in ONE
# process. Splitting the selection lets both halves run parallel: 1222s serial -> ~383s.
# Same coverage, same guard, and no `-m` gap between them (FAST is literally `not integration`,
# so the two passes partition the suite rather than overlapping or missing).
#
# STILL TWO PASSES once both are parallel, deliberately: `require-bd` guards only the half that
# needs `bd`, and a failure names which half broke without reading the marker off the argv.
# whether ONE combined `-n auto` pass beats two is unmeasured — the workers would interleave
# instead of draining a fast pass then a slow one — and is left to a follow-up rather than
# claimed here.
#
# Both directions fail closed, verified against just 1.58.0 rather than assumed: a red FIRST pass
# aborts before the second runs, a red SECOND pass still fails the recipe, exit 1 either way.
# NB just memoizes a dependency by recipe+ARGS — `(test X) (test X)` would run ONCE. These two
# differ, so both run; do not "simplify" them into the same argument.
#
# THE SECOND PASS IS `test-integration-land`, not `(test "integration")` (bh-4kq1b) — see the
# QUARANTINE comment on that recipe below for why. `just test integration` (bare) and a plain
# `pytest` still run the full integration selection, unquarantined.
#
# `demo-local-loop` IS BACK on this line, and the exemption it needed is gone (bh-yndxi, which is
# the root-cause fix for bh-ik08j rather than a patch to it).
#
# It was dropped because its isolation tripwire watches `~/.beadhive` — the operator's REAL hive
# root, a shared global object every bh process on the box can touch — so it fired on writes the
# demo did not cause. Measured across three consecutive 0.11.2 push attempts: run 1 clean, run 2
# tripped by a single `bh bd create` typed in another terminal, run 3 tripped by `cache/
# metadata.json` plus nine `hq/hives/**.yaml` rewritten ~0.7s apart. The gate became unpassable
# for reasons unrelated to the code, and 0.11.2 shipped via `git push --no-verify` — the habit
# bh-njdxk names as how a gate dies.
#
# RUN 3'S CAUSE IS NO LONGER UNIDENTIFIED (measured 2026-08-13, bh-ik08j): a single `bh doctor`
# reproduces that signature exactly — `doctor._bd_schema_skew_warnings` calls
# `hive_schema.refresh()` unconditionally for every registered hive with a checkout, one manifest
# rewrite each, and forces a `metadata.read_fleet(ttl=0)` first. Nine of twenty-one hives are
# rewritten in both the incident and the reproduction (the rest are bd-schema-blocked, so their
# probe fails and `refresh` correctly writes nothing). The bead's TTL hypothesis is DISPROVEN —
# nothing there is time-gated — and "no human typed a bh command" never meant no bh ran:
# `bh mcp serve` exposes `doctor.doctor_payload()` as `beadhive://doctor`, and seven long-lived
# `bh mcp serve` processes were on the box. The finding is kept in `scripts/demo_local_loop.py`
# (`_AMBIENT_WRITERS`), where an UNFENCED violation now names it instead of blaming the demo.
#
# THE FIX IS NOT A SCOPED TRIPWIRE, IT IS A PRIVATE HOME. Every phase below now runs through
# the fence (`scripts/isolate --profile gate`), and inside it `$HOME` is a fresh tmpfs — so the
# watched path is private to the run and no ambient process can reach it. bh-ik08j's four filed
# directions all WEAKENED the assertion (scope it, allowlist it, diff its content, name the
# process); this removes the shared object instead, which keeps the tripwire's real value:
# catching an escape route the fence does not model, such as an absolute path baked into code.
#
# ALL THREE PHASES ARE FENCED NOW, not one of three. `test FAST` and `demo-local-loop` route
# through the same wrapper `test-integration-land` already used. Cost: three bwrap spawns, ~54ms
# on a gate measured in minutes. Measured rather than extrapolated — the fenced unit phase came in
# FASTER than the unfenced one (80.07s vs 123.29s, bh-nvv66), so this buys isolation for nothing.
# FULL GATE: ruff + markdown + licences + the COMPLETE suite + the local-loop demo — what the LAND runs
check-all: check-all-native

# Full native validation runs every core and workspace test directly with pytest; there is no
# Pants engine prerequisite.
check-all-native:
    #!/usr/bin/env bash
    # Generated from the key recipes, not hand-listed: run `just attest-<key>` for every attest-*
    # recipe in declaration order (`--unsorted`; the default summary is alphabetical). A new key
    # needs its recipe, a KEY_RECIPES entry, a docs row and the HQ catalog entry, and no edit here.
    # check-attest-catalog proves the recipe set equals the catalog and partitions the leaves. An
    # empty discovery is an error, never a vacuous green.
    set -euo pipefail
    recipes="$(just --summary --unsorted | tr ' ' '\n' | grep '^attest-' || true)"
    test -n "$recipes" || { echo "check-all-native: no attest-* recipes discovered" >&2; exit 1; }
    # Engine local (bh-qhrl6): the same recipes side by side through the validation broker, which
    # falls back to this loop's one-by-one order, loudly. Engine slots (unset) never takes it.
    if [ "${BH_VALIDATION_BROKER_ENGINE:-slots}" != slots ]; then
        exec uv run python -m beadhive.validation_recipes $recipes
    fi
    for recipe in $recipes; do
        just "$recipe"
    done

# Attest-key commands deliberately partition check-all-native, the push gate. Keep this list
# and the fleet's work.attest.keys catalog aligned; check-attest-catalog verifies the recipe
# graph so adding a new full-gate step cannot silently fall out of selective CI (bh-1j3ei.5).
attest-docs:
    just lint-md

attest-unit:
    just lint
    just license-check
    python3 scripts/check_toolchain_manifest.py

attest-stateful:
    just stateful-native

# Root tests that compose public workspace-package surfaces plus every compatibility contract.
# The registry is independent of the retired Pants proven-tests manifest.
attest-root-composition:
    # Packages selected only by this key (gascity, tracker-github, plugin-sdk, bd-cli,
    # hq-storage, hq-storage-dolt) do not select architecture-contracts or packages;
    # keep the generated module inventory honest here too (pure local check).
    uv run python scripts/render_module_inventory.py --check
    just root-composition-native
    just root-workspace-check

attest-integration:
    # The integration selection skips when bd is absent; keep its non-vacuity probe local to
    # this key instead of taxing every unrelated graph route.
    just require-bd
    just test-integration-land

attest-architecture-contracts:
    just architecture-structural-check

# ONE key for every OTHER packages/* distribution (bh-3fcl0.1); each key runs its
# own whole-tree recipe (no Pants CAS reuse in native mode). beadhive-bd-cli has its own key
# below (bh-vq34o).
attest-packages:
    # A packages-only change selects this key but not architecture-contracts; keep the generated
    # module inventory honest here too (pure local check, no network).
    uv run python scripts/render_module_inventory.py --check
    just packages-check
    just beads-client-check

# beadhive-bd-cli's own key (bh-vq34o), split out of the shared `packages` key: it implements
# beadhive-core's ports and changes far more often than the rest of packages/*.
attest-bd-cli:
    just bd-cli-check

# The HQ storage port and its Dolt adapter share one key (bh-wnhkn, hq-storage-port-adr section 7):
# both change together with the port contract, and neither is composed by root yet.
attest-hq-storage:
    just hq-storage-check

# The Rust workspace key (bh-iu0zyc, bh-k0z8wb). With no root Cargo.toml (this tree until the
# crates/ workspace lands) there is nothing to check and the key passes. The leaves are invoked as
# `just <leaf>` lines so check-attest-catalog can prove the partition; the guard exits first.
attest-rust:
    #!/usr/bin/env bash
    set -euo pipefail
    # A crates-only change selects this key but not architecture-contracts, so the generated module
    # inventory is checked here too (a local check, no network). A tree without the generator (a
    # throwaway workspace) has no inventory to check.
    if [ -f scripts/render_module_inventory.py ]; then
        uv run python scripts/render_module_inventory.py --check
    fi
    if [ ! -f Cargo.toml ]; then
        # A check that cannot run fails (ADR Decision 9 rule 4): Rust sources without a root manifest.
        if [ -e crates ] || [ -e Cargo.lock ]; then
            echo "attest-rust: crates/ or Cargo.lock exists without a root Cargo.toml; cannot check" >&2
            exit 1
        fi
        echo "attest-rust: no Cargo workspace (no Cargo.toml at the repo root); nothing to check"
        exit 0
    fi
    just rust-fmt-check
    just rust-lint
    just rust-test
    just bd-api-v0-client-check
    just rust-deny

# The rust key's check-phase subset (bh-xx29pj; work.gate.check_subset, docs/ATTEST-KEYS.md):
# `bh work check` runs this instead of attest-rust when an enabled remote routing entry admits
# the rust key at submit, where attest-rust runs in full before review and merge. Same steps,
# except that the test step (scripts/rust-check-subset.py) runs the payload parity binaries
# only when the change since `base` touches their inputs, and that the uv-download feature
# build (its clippy pass and its tests) is left to the full key. Not an attest-* recipe: it is
# no key, and records no key's proof.
check-subset-rust base:
    #!/usr/bin/env bash
    set -euo pipefail
    if [ -f scripts/render_module_inventory.py ]; then
        uv run python scripts/render_module_inventory.py --check
    fi
    if [ ! -f Cargo.toml ]; then
        if [ -e crates ] || [ -e Cargo.lock ]; then
            echo "check-subset-rust: crates/ or Cargo.lock exists without a root Cargo.toml; cannot check" >&2
            exit 1
        fi
        echo "check-subset-rust: no Cargo workspace (no Cargo.toml at the repo root); nothing to check"
        exit 0
    fi
    just rust-fmt-check
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    # rust-lint's workspace pass; its uv-download feature pass is the full key's.
    cargo clippy --workspace --all-targets -- -D warnings
    uv run python scripts/rust-check-subset.py "{{base}}"
    just bd-api-v0-client-check
    just rust-deny

# Check-phase subsets of the packages, bd-cli and hq-storage keys (bh-c0291r; work.gate.check_subset,
# docs/ATTEST-KEYS.md). `bh work check` runs these instead of attest-<key> when an enabled remote
# routing entry admits the key at submit, where the full key runs before review and merge. Each is
# the key's own steps (lint, format, the sandboxed sync and the tests) without the wheel builds,
# which the full key still runs. `base` is the check's measuring base; these recipes do not need
# it. Not attest-* recipes: they are no key and record no key's proof.
check-subset-packages base:
    uv run python scripts/render_module_inventory.py --check
    uv run ruff check packages --exclude packages/beadhive-bd-cli --exclude packages/beadhive-hq-storage --exclude packages/beadhive-hq-storage-dolt --exclude packages/beadhive-tracker-github --exclude packages/beadhive-beadlog-xtdb --exclude packages/beadhive-gascity
    uv run ruff format --check packages --exclude packages/beadhive-bd-cli --exclude packages/beadhive-hq-storage --exclude packages/beadhive-hq-storage-dolt --exclude packages/beadhive-tracker-github --exclude packages/beadhive-beadlog-xtdb --exclude packages/beadhive-gascity
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups \
        --package beadhive-package-template --package beadhive-core \
        --package beadhive-plugins --package beadhive-plugin-sdk --package beadhive-worktrees \
        --package beadhive-validation-broker --package beadlog \
        --package beadlog-sources --package beadhive-backfill --package beadlog-xtdb
    uv run --no-sync python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-auto} $(uv run --no-sync python scripts/native_package_tests.py --relative)
    uv run --locked --offline python packages/beadhive-beads-client/regenerate.py
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups --package beadhive-beads-client
    ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py packages/beadhive-beads-client/tests -m 'not real_service'

check-subset-bd-cli base:
    uv run ruff check packages/beadhive-bd-cli
    uv run ruff format --check packages/beadhive-bd-cli
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups --package beadhive-bd-cli
    uv run --no-sync python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-auto} packages/beadhive-bd-cli/tests

check-subset-hq-storage base:
    uv run ruff check packages/beadhive-hq-storage packages/beadhive-hq-storage-dolt
    uv run ruff format --check packages/beadhive-hq-storage packages/beadhive-hq-storage-dolt
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups \
        --package beadhive-hq-storage --package beadhive-hq-storage-dolt
    uv run --no-sync python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-auto} \
        packages/beadhive-hq-storage/tests packages/beadhive-hq-storage-dolt/tests \
        -m "not dolt_machine_full"

# Rust leaves: each is a shebang recipe that sources the lazy sccache wiring first. Format runs
# under the pinned nightly named by rustfmt-nightly.toml (`date = "..."`), never a bare `cargo fmt`
# (stable rustfmt silently ignores the nightly-only import options).
rust-fmt:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    date="$(sed -n 's/^date *= *"\(.*\)"/\1/p' rustfmt-nightly.toml)"
    [ -n "$date" ] || { echo "rust-fmt: no date = \"...\" line in rustfmt-nightly.toml" >&2; exit 1; }
    cargo "+nightly-$date" fmt --all

rust-fmt-check:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    date="$(sed -n 's/^date *= *"\(.*\)"/\1/p' rustfmt-nightly.toml)"
    [ -n "$date" ] || { echo "rust-fmt: no date = \"...\" line in rustfmt-nightly.toml" >&2; exit 1; }
    cargo "+nightly-$date" fmt --all -- --check

rust-lint:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    cargo clippy --workspace --all-targets -- -D warnings
    # The release archives' feature set (crates/beadhive/Cargo.toml [package.metadata.dist]);
    # only where the workspace has the beadhive package (a throwaway workspace does not).
    if [ -f crates/beadhive/Cargo.toml ]; then
        cargo clippy -p beadhive --all-targets --features uv-download -- -D warnings
    fi

rust-test:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    cargo test --workspace
    # The release archives' uv-download path (bh-8l975m): its unit tests and the real binary's uv
    # resolution order. Last, so target/debug/bh is the feature build only for this one run.
    if [ -f crates/beadhive/Cargo.toml ]; then
        cargo test -p beadhive --features uv-download --lib -- acquire:: uv:: tests::the_uv_pin_is_embedded tests::the_download_switch
        cargo test -p beadhive --features uv-download --test uv
    fi

rust-deny:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    # Invoke cargo-deny directly: `cargo deny` resolves the subcommand with $CARGO_HOME/bin AHEAD
    # of PATH, so an older `cargo install`ed copy there would shadow the mise pin.
    deny="$(mise which cargo-deny 2>/dev/null || command -v cargo-deny || true)"
    [ -n "$deny" ] || { echo "rust-deny: cargo-deny not found (mise install)" >&2; exit 1; }
    "$deny" --version
    "$deny" check

# The generated bd /v0 Rust client's drift check (bh-euz8ao), a leaf of the rust key: the Rust
# analogue of beads-client-check's regenerate.py. crates/bd-api-v0-client-gen checks the pinned
# spec's sha256, regenerates in memory with progenitor and compares the bytes with the checked-in
# crates/beadhive/src/bd_api_v0/generated.rs (the client module folded into `beadhive`,
# bh-h4a82k.3). `--locked`: the generator's own versions are part of
# the output. `just bd-api-v0-client-regen` rewrites the file after a spec or generator change.
bd-api-v0-client-check:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    cargo run --locked -q -p bd-api-v0-client-gen

bd-api-v0-client-regen:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    cargo run --locked -q -p bd-api-v0-client-gen -- --write

rust-build:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    cargo build --workspace

# The crates.io dry run (bh-ajspqt): package the `beadhive` crate and build it FROM THE TARBALL
# (cargo's own verify step), so an input that is not packaged fails here. This is deliberately
# `cargo package`, not `cargo publish --dry-run`: the manifest keeps `publish = false`, which
# `cargo publish` refuses even with --dry-run. Nothing here uploads or needs a token. A real
# publish is an operator step (docs/RELEASE-BUMP.md, "Vendored crate inputs and publishing the
# crate").
rust-package:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    python3 scripts/sync-crate-vendor.py --check
    cargo package -p beadhive --locked

rust-check: rust-fmt-check rust-lint rust-test bd-api-v0-client-check rust-deny

# Pin the sccache 30G cap in the per-user config so a server started outside rust-env.sh (a bare
# `sccache --show-stats`, an agent's own cargo) cannot keep the 10 GiB default (bh-rn5oyv).
# Basedirs stay per checkout in rust-env.sh; see scripts/sccache-pin.sh.
rust-cache-pin:
    scripts/sccache-pin.sh

# sccache hit rate, or why the cache is off.
rust-cache-stats:
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    if [ -n "${RUSTC_WRAPPER:-}" ]; then "$RUSTC_WRAPPER" --show-stats; else echo "sccache not found; compiler cache disabled"; fi

# The demos execute declared application and fixture inputs, and config owners carry the same
# selector. They therefore run for graph-implicated code/config changes without taxing docs-only
# or test-only changes.
attest-demos:
    just demo-local-loop
    just demo-live-ingress

check-attest-catalog:
    uv run python scripts/check_attest_catalog.py

# Parse source with the stdlib AST only: no product import, discovery, transport, Dolt, or
# network.
architecture-check:
    uv run python scripts/check_import_boundaries.py
    uv run python scripts/check_package_imports.py
    uv run python scripts/check_declared_dependencies.py
    uv run python scripts/check_test_wall_clock.py
    uv run python scripts/check_data_read_anchors.py

# write the module inventory to .bh/generated/ (gitignored, not committed); --check is the totality check
module-inventory:
    uv run python scripts/render_module_inventory.py

# Lifecycle gates cannot require the full-gate receipt they are in the process of establishing.
# This explicit entry point checks the same structural evidence and freshness invariants for
# check, check-all, and selective CI. architecture-check remains the explicit post-receipt audit.
# Every check is read-only and independent, so they run through a bounded pool
# (scripts/run_checks_concurrently.py: per-check buffered output, non-zero exit if any check fails).
# The transport-artifact-check and wire-schema-compat recipes are flattened into the pool so the
# slowest single check, not their serial sum, bounds the wall time; tests/test_native_validation_graph.py
# keeps both lists in lockstep.
# run the backend-neutral architecture/contract checks (evidence refresh first, then concurrent)
architecture-structural-check:
    uv run python scripts/run_checks_concurrently.py --jobs 4 \
        "uv run python scripts/render_transport_composition_evidence.py --check" \
        "uv run python scripts/check_native_impact_map.py" \
        "uv run python scripts/sync-shim-version.py --check" \
        "uv run python scripts/sync-crate-vendor.py --check" \
        "uv run python scripts/check_import_boundaries.py" \
        "uv run python scripts/check_package_imports.py" \
        "uv run python scripts/check_declared_dependencies.py" \
        "uv run python scripts/check_test_wall_clock.py" \
        "uv run python scripts/check_data_read_anchors.py" \
        "uv run python scripts/render_operation_catalog.py --check" \
        "uv run python scripts/render_module_inventory.py --check" \
        "uv run python -m beadhive.daemon_openapi --check" \
        "uv run python -m beadhive.gateway_contract --check" \
        "uv run python scripts/render_telemetry_schema.py --check" \
        "uv run python scripts/generate_contract_release.py --check" \
        "uv run python scripts/generate_contract_release_evidence.py --check" \
        "uv run python scripts/generate_plugin_wire_schemas.py --check" \
        "uv run python scripts/record_plugin_conformance.py --check" \
        "uv run python scripts/check_wire_schema_compat.py"

# Fast (~20 s) early warning that checked-in generated evidence is current, naming the generator
# to re-run on drift (bh-2kodj). Not a gate step and owned by no attest key: the authoritative
# tests and architecture-structural-check still prove the same artifacts inside their lanes.
# Selective validation runs it before any lane when `work.validate.precheck` names it.
generated-evidence-check:
    uv run python scripts/check_generated_evidence.py

# Publish the live operation catalog (e.g. after registering a CLI verb) and regenerate every
# artifact derived from it. Cuts the next minor wire release, or refreshes the one this branch
# already cut; see docs/schemas/wire/README.md ("Add a CLI verb").
# publish the live operation catalog as the next wire release and regenerate derived artifacts
wire-publish:
    uv run python scripts/publish_wire_release.py
    uv run python scripts/generate_contract_release.py --write
    uv run python scripts/generate_contract_release_evidence.py --write

# Compare the candidate wire release with the target branch and validate its shared fixtures.
# CI may set BH_WIRE_SCHEMA_BASE_REF to its actual target ref; local work defaults to main.
# Releases below 1.5.0 are deprecated history and are neither loaded nor compared.
# reject same-major wire breaks and in-place edits to already-published releases
wire-schema-compat:
    uv run python scripts/render_telemetry_schema.py --check
    uv run python scripts/generate_contract_release.py --check
    uv run python scripts/generate_contract_release_evidence.py --check
    uv run python scripts/generate_plugin_wire_schemas.py --check
    uv run python scripts/record_plugin_conformance.py --check
    uv run python scripts/check_wire_schema_compat.py

# RELEASE ONLY — validates evidence captured by real Darwin, Linux, and container targets.
# Unit command fixtures cannot satisfy this gate: every cell carries real-execution, target,
# exact-revision, and freshness provenance. An unavailable target or absent cell is a failure.
# validate the complete real host-daemon platform lifecycle evidence document
check-host-daemon-platform-release evidence revision="":
    #!/usr/bin/env bash
    set -euo pipefail
    revision="{{revision}}"
    if [ -z "$revision" ]; then revision="$(git rev-parse HEAD)"; fi
    uv run python -m beadhive.daemon_platform "{{evidence}}" --revision "$revision"

# MANUAL ONLY — the release browser matrix belongs to beadhive-ui because that repository owns
# Chromium, the product bundle, and the browser adapters. Core delegates instead of copying the
# test or acquiring a Node/Playwright dependency. The sibling must be clean so its source inputs
# are pinned; the UI recipe owns regenerating every ignored build output from those inputs.
# Deliberately NOT a dependency of `check`, `check-all`, or CI: it is a cross-repo release proof.
# manual: run beadhive-ui's authoritative loopback read-only browser release proof
check-operator-release ui_repo="/home/bees/workspace/github/beadhive/beadhive-ui":
    #!/usr/bin/env bash
    set -euo pipefail
    ui_repo="{{ui_repo}}"
    core_repo="$(git rev-parse --show-toplevel)"
    if [ ! -f "$ui_repo/justfile" ]; then
        echo "check-operator-release: no beadhive-ui justfile at $ui_repo/justfile" >&2
        exit 2
    fi
    if [ -n "$(git -C "$ui_repo" status --porcelain --untracked-files=normal)" ]; then
        echo "check-operator-release: beadhive-ui checkout must be clean: $ui_repo" >&2
        git -C "$ui_repo" status --short >&2
        exit 2
    fi
    just --justfile "$ui_repo/justfile" --working-directory "$ui_repo" \
        check-operator-release "$core_repo"

# ONE LOCAL PROCESS GROUP for the first read-only operator release. beadhive-app owns the whole
# 8335-8339 block (gateway, native motor, CPU container, Metal engine, MCP), so this deliberately
# starts at the adjacent pair 8340/8341. Both commands receive one byte-identical UI origin.
# Exiting either command or pressing Ctrl-C terminates the peer; the bounded fallback prevents a
# wedged child from surviving the recipe. Override both ports positionally when the pair is busy.
# launch the loopback operator daemon + UI together (daemon 8340, UI 8341)
operator-ui daemon_port="8340" ui_port="8341":
    #!/usr/bin/env bash
    set -euo pipefail
    host="127.0.0.1"
    daemon_port="{{daemon_port}}"
    ui_port="{{ui_port}}"
    origin="http://${host}:${ui_port}"
    daemon_url="http://${host}:${daemon_port}"
    for executable in bh beadhive-operator-ui; do
        command -v "$executable" >/dev/null 2>&1 || {
            echo "operator-ui: missing installed command: $executable" >&2
            exit 127
        }
    done
    if [ "$daemon_port" = "$ui_port" ]; then
        echo "operator-ui: daemon and UI ports must differ" >&2
        exit 2
    fi
    daemon_pid=""
    ui_pid=""
    cleanup() {
        trap - EXIT INT TERM
        for pid in "$ui_pid" "$daemon_pid"; do
            if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
                kill -TERM "$pid" 2>/dev/null || true
            fi
        done
        deadline=$((SECONDS + 5))
        while [ "$SECONDS" -lt "$deadline" ]; do
            live=0
            for pid in "$ui_pid" "$daemon_pid"; do
                if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then live=1; fi
            done
            [ "$live" -eq 0 ] && break
            sleep 0.1
        done
        for pid in "$ui_pid" "$daemon_pid"; do
            if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
                kill -KILL "$pid" 2>/dev/null || true
            fi
            if [ -n "$pid" ]; then wait "$pid" 2>/dev/null || true; fi
        done
    }
    trap cleanup EXIT INT TERM
    BH_OPERATOR_UI_ORIGIN="$origin" \
        bh host daemon serve --host "$host" --port "$daemon_port" &
    daemon_pid=$!
    BH_OPERATOR_UI_ORIGIN="$origin" \
        beadhive-operator-ui --host "$host" --port "$ui_port" --daemon-url "$daemon_url" &
    ui_pid=$!
    echo "operator UI: $origin"
    echo "operator daemon: $daemon_url"
    while kill -0 "$daemon_pid" 2>/dev/null && kill -0 "$ui_pid" 2>/dev/null; do
        sleep 0.2
    done
    set +e
    if ! kill -0 "$daemon_pid" 2>/dev/null; then
        wait "$daemon_pid"
    else
        wait "$ui_pid"
    fi
    status=$?
    set -e
    exit "$status"

# `check-all`'s prerequisite, and the reason it is one (bh-dfz2): the integration half is REAL
# `bd` work, and every integration test self-skips when the binary is absent
# (`skip_if_no_bd`/`skipif(shutil.which("bd") is None)`). So on a host without `bd` the full
# gate ran ZERO integration tests and reported green — a gate that looks wired and tests
# nothing, the same failure mode `check-all` sitting unwired had. It must refuse to run rather
# than pass vacuously. `check` (FAST) excludes integration by construction and needs no guard.
# refuse unless `bd` is on PATH — check-all's guard against a vacuously green integration half
require-bd:
    @command -v bd >/dev/null 2>&1 || { \
        echo "check-all needs the 'bd' binary on PATH: its integration half drives a real bd," >&2; \
        echo "and without it every integration test SKIPS and the full gate passes vacuously." >&2; \
        echo "  install it with:  just bootstrap   (check bd version is 1.3.x)" >&2; \
        echo "  or run the fast gate instead:  just check" >&2; \
        exit 1; }

# MANUAL ONLY — deliberately NOT a dependency of `check` / `check-all` / any CI gate
# (bh-amq08). It benchmarks bh's read path cold vs warm per verb (hive list, hive status
# --json, bd export, hive ready, doctor); a single cold `bh doctor` alone runs ~60s, and the
# numbers measure this host as much as the code, so wiring it into a gate every bead's
# `bh work check` runs would make it minutes slower for a signal nobody asked it to prove
# every time. Run by hand when judging a read-path change or an adoption before/after.
# manual: benchmark bh's read path (cold vs warm, per verb) and write a report to .bench/
bench-read-path:
    uv run python3 scripts/bench_read_path.py

# convention gate (~3s): what lefthook's pre-commit runs. Deliberately NOT `just check` (~6min) —
# a six-minute pre-commit gets --no-verify'd within a week, leaving the repo ungated while looking
# gated. `check`/`check-all` stay the real gates, run deliberately.
# convention gate (~3s): ruff + the naming-convention tests — what lefthook's pre-commit runs
conventions:
    uv run ruff check
    uv run python scripts/pytest_with_report.py tests/test_naming_conventions.py -q

# install lefthook's git hooks (see lefthook.yml + docs/design/git-hooks-entrypoint-adr.md).
# --reset-hooks-path clears any core.hooksPath a previous tool claimed; lefthook installs into
# the default .git/hooks, and everything else chains from lefthook.yml.
#
# `mise exec --` for the SAME reason `bootstrap` uses it, and the comment there already warned
# this recipe needs it — it just never got it (bh-4kq1b). lefthook is a mise tool, so a bare
# `lefthook` resolves only in a shell where mise is already activated. Anywhere else — a fresh
# host, a non-interactive shell, an agent's `just hooks` — it dies with `lefthook: not found`,
# exit 127, and the hooks silently do not exist. Measured on this repo's own main clone
# 2026-08-11: `.git/hooks/` held nothing but git's `.sample` files, so the pre-push `main-gate`
# bh-dfz2 wired had NEVER fired, and four integration tests rotted red on main behind it.
# install lefthook's git hooks into .git/hooks (idempotent — run it after a fresh clone)
hooks:
    mise exec -- lefthook install --reset-hooks-path
    @echo "→ verify: .git/hooks should now hold pre-commit, commit-msg, prepare-commit-msg, pre-push"

# push the integration branch THROUGH the gate, with the SSH keepalive that gate needs, and
# verify the remote actually moved (bh-53o8f). Use this instead of a bare `git push` for main.
#
# WHY A RECIPE AND NOT "just remember the env var". `git push` opens its connection to the
# remote BEFORE the pre-push hook runs, the hook takes ~390s, GitHub drops the idle socket, and
# git SIGPIPEs (exit 141) after a FULLY GREEN gate. Measured three times pushing 0.11.2; one of
# those was reported as a successful push on the strength of the green gate and was caught only
# by `git ls-remote` an hour later. Tribal knowledge in a transcript is not a fix — the mitigation
# has to be the thing you type. scripts/push-main.sh carries the full writeup, including the
# `git push | tail` trap (tail's exit status, not git's) that hid the failure twice.
#
# THE PENDING-BUMP REFUSAL (bh-8c2yo) is the first line, and it REFUSES rather than waiting.
# `just bump` fires a background gate and drops a marker naming the bump tree (bh-ku9n9.7); if
# that marker still names HEAD's tree, this is `just push` reached mid-release, and `just
# release` is the atomic path that lands main and the tag together — `just push` alone would
# land main and leave the tag local, the half-done state bh-ku9n9.7's atomic push exists to
# prevent. Waiting the gate out and then pushing anyway (what this used to do) does not avoid
# that state, it just delays it, so this refuses instead of redirecting: a command that quietly
# does something other than what was typed is its own kind of trap. It removes no protection from
# an ordinary push — no marker for this tree is "not pending" and this is a no-op, same as before.
# PUSH main to the remote, through the gate. NO TAG — this stays fully reversible.
push remote="origin" branch="main":
    @just _refuse-if-bump-pending
    @just _flush-bead-state
    ./scripts/push-main.sh {{ remote }} {{ branch }}

# Fast-forward main to an attested-green staging tip (work.integration_branch, bh-8a4yr5). Refuses
# without a green attestation for that exact tree; never rewrites main.
promote-staging hive="":
    uv run python scripts/promote-staging.py {{ hive }}

# The pending-bump check `release` waits on, factored out because a second copy of a safety
# check is a second thing to forget to update.
#
# THE CAPABILITY PROBE IS NOT PARANOIA. `${BH_EXEC:-bh}` is the RELEASED binary by default
# (lefthook.yml's convention), and in the repo that authors bh that binary routinely lags the
# tree — the bh installed while cutting 0.11.6 is 0.11.5, which has no `release await` at all. A
# bare call would exit 2 ("no such command") and break every ordinary `just push`. So: probe,
# and on absence say loudly that the check did not happen. What it must NEVER do is swallow a
# refusal — there is no `||` on the call itself, so a red or still-running bump gate fails the
# recipe exactly as it should.
# `just push` and `just release` flush this hive's bead state FIRST (bh-kptl2v, DECISION
# bh-8v5mxc: nothing leaves the host ahead of the bead state it depends on). With
# `hive.sync.single_pusher` on, `bh hive flush --wait` asks the host daemon's pusher for a push and
# blocks until it lands; a failed or timed-out flush stops the push here, before git connects.
# With the key off the hive's verbs already pushed inline: the verb says so and exits 0. A `bh`
# that predates the verb warns and does not block (same fail-open probe as the others here).
_flush-bead-state:
    @if ${BH_EXEC:-bh} hive flush --help 2>/dev/null | grep -q -- --wait; then \
        ${BH_EXEC:-bh} hive flush --wait; \
    else \
        just _require "hive flush" bh-kptl2v warn "BEAD STATE IS NOT FLUSHED FIRST"; \
    fi

_await-bump-gate:
    @if ${BH_EXEC:-bh} release --help 2>/dev/null | grep -q await; then \
        ${BH_EXEC:-bh} release await --if-pending; \
    else \
        just _require "release await" bh-ku9n9.7 warn "a PENDING BUMP GATE IS NOT CHECKED"; \
    fi

# Shared-integration hives only (bh-ox5obz): fetch origin and refuse a release cut over commits
# other frames pushed (origin ahead / diverged / unpushed non-bump work). A hive not in shared mode
# fetches nothing and passes. Runs this tree's own script, not the installed `bh`: it
# is not a CLI verb (a new verb or flag is a wire-catalog change), and an older installed `bh` has
# none of it. `just bump` gets the same check through `bh release preflight`.
_release-origin remote="origin":
    uv run python scripts/release_origin_check.py '' {{ remote }}

# `just push`'s pre-flight (bh-8c2yo): REFUSE, don't wait, when a bump-gate marker still names
# HEAD's tree — `release await` (above) answers "is it green yet"; this answers "is a release in
# flight at all", which is the question `just push` (not `just release`) needs to ask.
#
# Same capability probe as `_await-bump-gate`, for the same reason: an older `bh` (`${BH_EXEC:-bh}`
# defaults to the released binary, which can lag this tree) has no `release pending` at all, and a
# bare call would break every ordinary push with "no such command". FAILS OPEN either way: an old
# `bh` warns and does not block; `bh release pending` itself treats no marker, an unreadable one,
# or one for a different tree as exit 1 (not pending) — this recipe only refuses on its exit 0.
_refuse-if-bump-pending:
    @if ${BH_EXEC:-bh} release --help 2>/dev/null | grep -q pending; then \
        if ${BH_EXEC:-bh} release pending >/dev/null 2>&1; then \
            echo "✗ a bump gate is pending for this tree — use \`just release\` (or \`bh release recover\` to see where you are)" >&2; \
            exit 1; \
        fi; \
    else \
        just _require "release pending" bh-8c2yo warn "a PENDING BUMP GATE IS NOT CHECKED"; \
    fi

# ONE probe-outcome MESSAGE for the four capability probes above/below (bh-ulwck, following
# bh-k5te9's review). THE MESSAGE is what was duplicated four times, not the probe — each call
# site above/below still runs its own capability check and stays deliberately non-uniform (see
# each site for what it actually tests: `attest` probes a FLAG, `release-preview` probes a VERB
# and a flag only when asked, the two above probe a VERB each). Only the resulting text and the
# warn-vs-fail branch collapse here.
#
# FAIL-VS-WARN IS A PARAMETER, VISIBLE AT EVERY CALL SITE, not a default and not two hidden
# variants: `_await-bump-gate` / `_refuse-if-bump-pending` are gates on an ordinary push, where
# refusing would block work over a tooling gap, so they warn and stay open (exit 0).
# `attest` / `release-preview` are commands an operator invoked ON PURPOSE, where succeeding
# having done nothing is worse than a clean stop, so they warn and FAIL (exit 1).
_require thing since mode consequence:
    @if [ "{{ mode }}" = "fail" ]; then \
        echo "✗ this \`bh\` has no \`{{ thing }}\` — {{ consequence }}." >&2; \
        echo "  It arrived AFTER v0.11.5 ({{ since }}), so an installed 0.11.5 or older — or any" >&2; \
        echo "  bh behind this tree — has not got it." >&2; \
        echo "  Fix: \`just install\` (updates the bh on PATH from this checkout)," >&2; \
        echo "  or set BH_EXEC='uv run bh' to use this tree's own bh." >&2; \
        exit 1; \
    else \
        echo "⚠ this \`bh\` has no \`{{ thing }}\` — {{ consequence }}." >&2; \
        echo "  Set BH_EXEC='uv run bh' to use this tree's own bh ({{ since }})." >&2; \
    fi

# lint (includes format-check so the tree can't silently drift from the pinned ruff — bh-ukzy)
lint:
    uv run ruff check
    uv run ruff format --check

# lint markdown docs (config: .markdownlint-cli2.jsonc)
lint-md:
    markdownlint-cli2

# --- supply chain: license gate + CVE signal (evidence: docs/spikes/bh-vf8h.*) ---------------

# Mode toggles, INDEPENDENT by design. `enforce` fails on a finding; `warn` reports and passes.
# The defaults encode why the two are separate gates at all: license policy is near-deterministic
# and worth blocking on, while a CVE feed is noisy and continuously changing — a blocking CVE gate
# gets switched off within a month, taking the license gate with it. Neither is hardcoded, so a
# hive can enforce CVEs (BH_CVE_MODE=enforce) or downgrade the license gate during a migration
# without editing recipes. What must NEVER happen is one toggle controlling both.
license_mode := env("BH_LICENSE_MODE", "enforce")
cve_mode := env("BH_CVE_MODE", "warn")

# A THIRD independent toggle, for the IMAGE closure (bh-e6uk), for exactly the reason the first two
# are independent. It defaults to `warn` and should stay there: grype's nix findings are dominated
# by base-layer glibc, and four of the top sixteen on the first run were the DISPUTED
# CVE-2019-1010022..25 series, which glibc upstream rejects as not-vulnerabilities. A blocking gate
# over a feed carrying that much contested content gets switched off within a month — taking
# whatever shares its switch with it.
image_cve_mode := env("BH_IMAGE_CVE_MODE", "warn")

# The allowed set. SPDX identifiers only — osv-scanner rejects anything else with exit 127.
# MPL-2.0 is here DELIBERATELY, for certifi: file-level copyleft, arriving transitively via
# httpcore/httpx (core) and requests (otel extra). Nothing here modifies or vendors it, and it is
# pure Python, so the shipped bytes ARE the source and MPL §3.2 is satisfied by construction.
# Do not remove it as an oversight — the gate goes red on every run without it.
# HPND is here for pywin32's bundled Scintilla; see osv-scanner.toml for that aggregate.
# NEVER add UNKNOWN: osv-scanner accepts it as valid SPDX, so it would silently permit every
# unlicensed package in the tree. The failure is invisible, which is what makes it dangerous.
license_allow := "MIT,Apache-2.0,BSD-3-Clause,BSD-2-Clause,ISC,PSF-2.0,Unlicense,MPL-2.0,HPND"

# generate the CycloneDX SBOM from the RESOLVED lockfile (not the declared ranges)
#
# THE FILENAME IS LOAD-BEARING, not a preference: osv-scanner dispatches its extractor on the
# FILENAME, never on content. `bom.json` and `*.cdx.json` work; `sbom.json` — the obvious name —
# is rejected outright with an opaque `could not determine extractor` / exit 127. Do not tidy it.
#
# `uv export --format cyclonedx1.5` is marked PREVIEW by Astral and may change in any release.
# It emits purls + the dependency graph but NO licenses and NO hashes; licenses come from
# deps.dev at scan time. If this breaks, the fallback is syft over the built wheel — record the
# switch rather than making it silently.
# generate the CycloneDX SBOM (bom.json) from the RESOLVED lockfile — what license-check/cve-report read
sbom:
    uv export --format cyclonedx1.5 --no-dev -q -o bom.json

# the IMAGE sbom — the nix closure the container actually ships (bh-btry)
#
# A DIFFERENT ARTIFACT FROM `sbom` ABOVE, not a competitor. `bom.json` describes the wheel's
# PYTHON dependency graph; this describes the CLOSURE of binaries the image carries — 19
# components against the 7 that docker/toolchain-metadata.json names, because a closure includes
# what those seven pull in. Neither answers the other's question; docs/ASSURANCE.md says which
# is which.
#
# NOT PART OF `just image`, deliberately. sbomnix's own closure is 333 paths, 348MB download,
# 1.4GB unpacked (measured), and putting that on the critical path of every image build would make
# every cold build fetch a Python scientific stack to produce a release artifact the image does not
# need to contain. The SBOM describes the image; it does not belong inside it.
#
# RUNS IN DOCKER because the macOS dev plane has no nix (ADR Decision 5 / bh-q160.12), same as
# `toolchain-metadata`. `--inputs-from` pins sbomnix to the SAME nixpkgs as the closure it
# describes, so describer and described cannot come from different revisions.
#
# Output is gitignored (dist/): it is derived, and it carries a fresh timestamp and UUID on every
# run, so committing it would produce a diff on every regeneration that says nothing.
# generate the IMAGE SBOM (dist/) — the nix CLOSURE the container ships, not the wheel's dep graph
[group('image')]
image-sbom:
    mkdir -p dist
    docker run --rm -v "$PWD:/src:ro" -v "$PWD/dist:/out" nixos/nix:latest sh -c \
        'export NIX_CONFIG="experimental-features = nix-command flakes"; \
         nix run --inputs-from path:/src nixpkgs#sbomnix -- "path:/src#image" \
           --cdx /out/image-sbom.cdx.json --csv /dev/null --spdx /dev/null'
    @echo "wrote dist/image-sbom.cdx.json"
    @echo "NOTE: do NOT scan this with osv-scanner — OSV has no nix ecosystem, so it parses the"
    @echo "      file and scans ZERO of its components while reporting 'No issues found'."
    @echo "      Use a CPE-based scanner; see docs/ASSURANCE.md and bh-e6uk."

# license gate — BLOCKING by default (BH_LICENSE_MODE=warn to downgrade)
#
# osv-license-gate.sh, NOT osv-gate.sh (bh-1kvq): `scan source` reports vulnerabilities AND
# licenses under one exit code, so wrapping it in the generic gate made a CVE finding block this
# recipe under the default BH_LICENSE_MODE=enforce — the only escape was BH_LICENSE_MODE=warn,
# which also disabled license enforcement, exactly the one-toggle-controls-both outcome above
# says must never happen. osv-license-gate.sh re-derives a license-only status instead; CVEs
# found by the same scan are left to `cve-report` below, which is what already gates on them.
# gate third-party LICENCES from the SBOM — enforcing by default (BH_LICENSE_MODE=warn to advise)
license-check: sbom
    @scripts/osv-license-gate.sh {{license_mode}} "license gate" \
        scan source -L bom.json --licenses="{{license_allow}}" --config osv-scanner.toml

# CVE signal — ADVISORY by default (BH_CVE_MODE=enforce to block on it)
cve-report: sbom
    @scripts/osv-gate.sh {{cve_mode}} "CVE signal" scan source -L bom.json

# IMAGE CVE signal — the nix closure, via grype. ADVISORY by default (BH_IMAGE_CVE_MODE=enforce)
#
# NOT wired into `check` or `check-all`, and not into `just image` either. Two reasons, both
# measured: grype downloads a vulnerability database, and the scan runs against an SBOM that
# `just image-sbom` must produce first — whose own tool has a 1.4GB closure. This is a deliberate,
# run-it-when-you-mean-it signal, like `cve-report`, not a pre-commit tax.
#
# It scans what NOTHING scanned before: the closure's transitive dependencies. The first run's
# findings were almost entirely glibc, which is not one of the seven binaries we pin — which is
# the whole argument for scanning a closure rather than a pin list.
# IMAGE CVE signal over the nix closure — ADVISORY by default (BH_IMAGE_CVE_MODE=enforce to block)
[group('image')]
image-cve-report: image-sbom
    @scripts/image-cve-gate.sh {{image_cve_mode}} dist/image-sbom.cdx.json

# format: Python with ruff, and the Rust workspace (nightly rustfmt) when there is one
fmt:
    uv run ruff format
    @if [ -f Cargo.toml ]; then just rust-fmt; fi

# Test selection (a pytest -m expression). FAST excludes the slow real-bd integration harness;
# FULL ("") runs the complete suite. Valid `set`: "not integration" (FAST) | "integration" | "" (FULL).
FAST := "not integration"
FULL := ""

# Resource-safety ceiling for every pytest-xdist `-n auto` invocation. xdist reads this
# supported environment variable when choosing its auto worker count. Override it for a
# larger or smaller host (for example, `PYTEST_XDIST_AUTO_NUM_WORKERS=3 just test`); xdist
# rejects non-integer values instead of falling back to unbounded CPU discovery.
export PYTEST_XDIST_AUTO_NUM_WORKERS := shell("workers=${PYTEST_XDIST_AUTO_NUM_WORKERS:-16}; case $workers in 0|*[!0-9]*) echo 'PYTEST_XDIST_AUTO_NUM_WORKERS must be a positive integer' >&2; exit 2;; *) printf %s $workers;; esac")
test_timeout_seconds := env_var_or_default("BH_TEST_TIMEOUT_SECONDS", "900")
# The live partition owns shared local Dolt/runtime fixtures and therefore has a stricter,
# host-independent ceiling than unit work.
# BH_GRANT_CPUS (a validation broker grant, bh-9oc32) replaces the fixed/auto worker count of the
# *-native recipes as `-n ${BH_GRANT_CPUS:-<current count>}`: unset (engine slots) it expands to
# exactly the count below, byte for byte. It is read by the recipe shell, so it never enters the
# command text the ledger hashes.
# INTEGRATION RUNS 24 WORKERS ON THE SLOTS PATH ONLY (bh-rhedjj). The lane is CPU-bound on real bd
# and Dolt subprocesses. Alone, at 16 workers it used 17.3 of the host's 32 cores with 20 busy
# host-wide; at 24 it took 650 s instead of 919 s with 26 busy. That is the slots engine's case: a
# gate's keys run one at a time, and at the default single host slot nothing else validates
# beside the lane. (A host that raises work.validation_slots to 2 can run 24 + 16 = 40 workers.)
# Under a broker grant BH_GRANT_CPUS replaces this, and the integration reservation's cpu_max stays
# 16 so integration plus stateful's floor of 8 fits a 24-CPU budget. More than 24 buys nothing:
# the run kept 11.6 of BH_DOLT_SLOTS=12 busy, and its ~15,700 CPU-seconds already fill the host
# (docs/TEST_PROCESS_POLICY.md, "Integration lane at 24 workers").
integration_workers := "24"
# xdist scheduler for the integration and stateful lanes. `worksteal` hands unstarted tests to idle
# workers; set BH_TEST_DIST=load to opt out. Longest-first collection order is a separate switch
# (BH_TEST_DURATION_ORDER=0; durations from tests/harness/test_durations.json, refreshed by
# scripts/refresh_test_durations.py).
test_dist := env_var_or_default("BH_TEST_DIST", "worksteal")

# run the suite for a marker selection (default: the fast unit-only set)
#   just test               → unit only (fast)    just test integration → real-bd harness only
#   just test ""            → the complete suite (unit + integration; integration self-skips w/o bd)
# ALWAYS parallel (pytest-xdist `-n auto`, capped at sixteen workers by default). This comment used to assert the
# real-bd integration harness was NOT parallel-safe because "its cases share state" — and that
# stopped being true without anyone re-checking. Three fixes each removed a piece of that state:
# bh-dfz2 + conftest (ephemeral ports, no literal-port collisions between workers), bh-areg.7's
# `_sandbox_shared_server` (a per-TEST `BEADS_SHARED_SERVER_DIR` + port, so cases stopped sharing
# one server), and bh-cbou (servers no longer leak and hold a port past the run).
#
# MEASURED, not assumed, on the branch carrying all three: `-m integration -n auto` is green over
# repeated consecutive runs at ~200-260s against 543s serial, leaving zero stray servers behind.
# The old claim cost ~340s of every gate run for a constraint that no longer existed. If a future
# change genuinely reintroduces shared state, re-serialize THAT selection and say what shares
# what — do not restore a blanket assertion.
#
# `uv run pytest -n0 ...` forces serial for debugging a cross-test interaction, and is also how
# to check whether a new flake is an xdist ordering artifact.
#
# Deliberately no absolute timings in this comment — the previous ones (268s → 65s) were stale by
# ~4x within months, because the number tracks the test count and nothing updates a comment. The
# durable claim is the SHAPE; measure when you need a figure.
# FENCED (bh-yndxi). This is the phase the fence was BUILT for and never covered: bh-njdxk names
# tests/test_guard_primary.py:280 as what rewrote the operator's real .git/config, and that file
# carries no `integration` marker, so the one fenced recipe (`-m integration`) never collected it.
# The suspect ran in the unfenced half for the fence's entire existence.
# run the suite for a marker selection — fenced and parallel (default: the fast unit-only set)
test set=FAST:
    uv run python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run python scripts/pytest_with_report.py -n auto tests {{ if set == "" { "" } else { "-m " + quote(set) } }}

# Stateful tests include short-deadline process and local-Dolt fixtures. This host currently
# uses half of its 32 cores for the fixed native fan-out.
stateful_workers := "16"

root-composition-validate:
    uv run python scripts/root_composition_tests.py --validate-only

# Work stealing redistributes unstarted tests when an uneven fixture-heavy batch leaves idle
# workers. Keep the same complete collection, fixed worker bound, and watchdog deadline.
# WORKSTEAL PACKING (bh-ey9wj), as on test-integration-land: wall 596/622 s -> ~530 s, idle tail
# ~90 s -> ~12 s per worker (docs/TEST_PROCESS_POLICY.md). BH_TEST_WORKSTEAL_PACK=0 turns it off.
# DATA READ GUARD (bh-i9pldi): BH_DATA_READ_GUARD defaults to enforce on every run of this lane, so
# an unmarked or out-of-glob checkout read fails on its first run (docs/TEST_PROCESS_POLICY.md).
# An explicit BH_DATA_READ_GUARD=report|off in the caller's env wins. Only this recipe defaults
# it on; the other lanes keep the default (off).
stateful-native: root-composition-validate
    BH_DATA_READ_GUARD=${BH_DATA_READ_GUARD:-enforce} BH_TEST_WORKSTEAL_PACK={{worksteal_pack}} BH_TEST_PREFILTER={{test_prefilter}} uv run python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-{{stateful_workers}}} tests --dist {{test_dist}} \
        -m "not integration and not pants_profile" \
        $(uv run python scripts/root_composition_tests.py --ignore-args)

# The STATEFUL PROBE (bh-k4g7z0): a selected subset of stateful-native, run at check/submit when
# the gate's profile leaves the stateful key out. bh appends the test modules it selected from
# tests/stateful_probe.toml (the change's own test modules plus the repo-policy groups it
# triggers). Same marker expression, data-read guard default and fence as stateful-native; the
# registered root-composition tests are dropped as that lane `--ignore`s them (except PROBE_TESTS
# in scripts/root_composition_tests.py, bh-bw4s3b), and on fewer workers
# because the selection is small. NOTHING TO RUN (bh-v8umvw) exits 5, pytest's "no tests
# collected": every selected module is a root-composition test, or no selected test is in the
# lane's marker selection (e.g. all integration-marked). bh reports exit 5 from this key as a
# skip, neither green nor blocking, and records no green verdict for it; an older bh reads it red.
stateful_probe_workers := env_var_or_default("BH_STATEFUL_PROBE_WORKERS", "4")

stateful-probe *paths: root-composition-validate
    #!/usr/bin/env bash
    set -euo pipefail
    selected="$(uv run python scripts/root_composition_tests.py --stateful-only {{paths}})"
    if [ -z "$selected" ]; then
        echo "stateful-probe: every selected module is a root-composition test; nothing to run"
        exit 5
    fi
    rc=0
    BH_DATA_READ_GUARD=${BH_DATA_READ_GUARD:-enforce} uv run python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run python scripts/pytest_with_report.py -n {{stateful_probe_workers}} --dist {{test_dist}} \
        -m "not integration and not pants_profile" $selected || rc=$?
    if [ "$rc" -eq 5 ]; then
        echo "stateful-probe: no selected test is in the stateful lane's marker selection; nothing to run"
    fi
    exit "$rc"

# The small root/package seam. Package-only impact selects this instead of the complete root,
# integration and demo suites; the ordinary/full profiles still run both native partitions.
# WORKSTEAL PACKING (bh-ju8vk), as on stateful-native and test-integration-land. The registered
# hq-storage root dependents (bh-xxkf7.7) carry the Dolt `_int` files, and xdist's default `load`
# hands worker 1 the first contiguous slice of the longest-first order: ~19 of the slowest tests
# serially on one worker, 793 s wall for 1,217 items. Same collection; only the schedule changes.
# INTEGRATION DEDUP (bh-s6yhj, decision bh-2znxs): the 34 integration-marked root dependents run
# once, in test-integration-land, not here too; the integration key's selectors cover
# packages/beadhive-hq-storage*/ so a package-only change still selects them.
root-composition-native: root-composition-validate
    BH_TEST_WORKSTEAL_PACK={{worksteal_pack}} uv run python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-{{stateful_workers}}} \
        --dist {{test_dist}} \
        -m "not integration" \
        $(uv run python scripts/root_composition_tests.py)

# --- in-repo packages (packages/*, bh-3fcl0.1) ------------------------------------------------
# Glob-shaped once so adding a package edits no recipe here: `pkg` delegates by directory name
# and `packages-check` addresses the whole tree.

# run a package-local recipe: `just pkg <name> <recipe> [args]` (packages/<name>/justfile)
pkg name *args:
    just --justfile {{quote("packages/" + name + "/justfile")}} {{args}}

# lint + sandboxed tests for every OTHER packages/* distribution (the `packages` attest key).
# ruff runs here too: a change confined to packages/ selects only this key, never `unit`'s
# `lint`. beadhive-bd-cli is EXCLUDED (bh-vq34o): it implements beadhive-core's ports and
# changes far more often than the rest of packages/*, so it gets its own `bd-cli` key/leaf
# (`bd-cli-check` below) instead of invalidating every other distribution's proof on every
# touch. Sync, tests, and builds below name only the distributions this key owns. Beads client
# keeps its existing dedicated leaf in the same key; root artifacts belong to
# root-composition, and bd-cli remains fully isolated in its own leaf.
packages-check:
    uv run ruff check packages --exclude packages/beadhive-bd-cli --exclude packages/beadhive-hq-storage --exclude packages/beadhive-hq-storage-dolt --exclude packages/beadhive-tracker-github --exclude packages/beadhive-beadlog-xtdb --exclude packages/beadhive-gascity
    uv run ruff format --check packages --exclude packages/beadhive-bd-cli --exclude packages/beadhive-hq-storage --exclude packages/beadhive-hq-storage-dolt --exclude packages/beadhive-tracker-github --exclude packages/beadhive-beadlog-xtdb --exclude packages/beadhive-gascity
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups \
        --package beadhive-package-template --package beadhive-core \
        --package beadhive-plugins --package beadhive-plugin-sdk --package beadhive-worktrees \
        --package beadhive-validation-broker --package beadlog \
        --package beadlog-sources --package beadhive-backfill --package beadlog-xtdb
    uv run --no-sync python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-auto} $(uv run --no-sync python scripts/native_package_tests.py --relative)
    ./scripts/isolate --profile gate -- uv build --package beadhive-package-template --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-core --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-plugins --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-plugin-sdk --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-worktrees --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-validation-broker --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadlog --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadlog-sources --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-backfill --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadlog-xtdb --no-build-isolation

# lint + sandboxed tests for ONLY packages/beadhive-bd-cli (the `bd-cli` attest key, bh-vq34o).
# Mirrors packages-check's structure, scoped to this one distribution: beadhive-bd-cli
# implements beadhive-core's ports and is the most actively-changed package, so it gets its
# own key rather than sharing the generic `packages` key's whole-tree invalidation.
bd-cli-check:
    uv run ruff check packages/beadhive-bd-cli
    uv run ruff format --check packages/beadhive-bd-cli
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups --package beadhive-bd-cli
    uv run --no-sync python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-auto} packages/beadhive-bd-cli/tests
    ./scripts/isolate --profile gate -- uv build --package beadhive-bd-cli --no-build-isolation

# lint + sandboxed tests for ONLY the two HQ storage packages (the `hq-storage` attest key,
# bh-wnhkn). Excluded from packages-check like bd-cli, so port churn never invalidates the others.
hq-storage-check:
    uv run ruff check packages/beadhive-hq-storage packages/beadhive-hq-storage-dolt
    uv run ruff format --check packages/beadhive-hq-storage packages/beadhive-hq-storage-dolt
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups \
        --package beadhive-hq-storage --package beadhive-hq-storage-dolt
    uv run --no-sync python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-auto} \
        packages/beadhive-hq-storage/tests packages/beadhive-hq-storage-dolt/tests \
        -m "not dolt_machine_full"
    ./scripts/isolate --profile gate -- uv build --package beadhive-hq-storage --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-hq-storage-dolt --no-build-isolation

# Root/package seam ownership. The root wheel vendors
# five library packages including bd-cli. Keeping those artifact operations on root-composition
# makes the package and bd-cli keys independent while preserving one full-gate owner.
root-workspace-check: root-composition-validate
    uv run ruff check packages/beadhive-tracker-github packages/beadhive-beadlog-xtdb packages/beadhive-gascity
    uv run ruff format --check packages/beadhive-tracker-github packages/beadhive-beadlog-xtdb packages/beadhive-gascity
    ./scripts/isolate --profile gate -- uv sync --locked --offline --inexact --no-default-groups \
        --package beadhive-tracker-github --package beadhive-beadlog-xtdb \
        --package beadhive-gascity
    uv run --no-sync python scripts/test-watchdog.py --timeout {{test_timeout_seconds}} -- \
        ./scripts/isolate --profile gate -- uv run --no-sync python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-auto} \
        packages/beadhive-tracker-github/tests \
        packages/beadhive-beadlog-xtdb/tests packages/beadhive-gascity/tests
    ./scripts/isolate --profile gate -- uv build --package beadhive-tracker-github --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-beadlog-xtdb --no-build-isolation
    ./scripts/isolate --profile gate -- uv build --package beadhive-gascity --no-build-isolation
    just release-smoke-check

# Reproduces .github/workflows/release.yml's build + smoke test (bh-mxjoy) OFFLINE, through
# scripts/release-smoke.sh (its header has the steps). It builds the ROOT distribution ONLY — no
# `--all-packages`, like the release job — with the synced env's hatchling (--no-build-isolation),
# installs the lock's runtime closure of the root with NO workspace member into a throwaway venv,
# adds the wheel --no-deps, and runs `uv pip check`, `import beadhive` and `bh --version` there.
# Every step reads only the uv cache the locked sync filled (bh-l3b2y8), so the key gives the same
# result inside the validator fence (network closed) as outside it, on a cold runner too: an
# isolated `uv run --with <wheel>` resolve needs cached index pages a locked sync never fetches
# (bh-3rag90.3). A wheel needing a workspace member or any dist the lock does not install, a bad
# import or a broken build still fails (tests/test_release_smoke_offline.py). Not run through
# scripts/isolate: it is offline, so it needs no network and the fence is not needed.
#
# v0.18.0 shipped a wheel that could not install standalone — `beadhive-pants`, an unpublished
# `[tool.uv.workspace]` member, had leaked into `[project].dependencies` as a hard dependency,
# and every OTHER gate resolves workspace members so none of them caught it (the tag was not
# moved; see docs/AGF.md's release-rollback note and bh-mxjoy). This step is wired into
# `root-workspace-check`, owned by the `root-composition` attest key and the configured
# `work.validate.push-main` full gate that `just bump` / `bh release attest` resolve, so the same
# regression fails here before a tag exists, not after one has shipped.
release-smoke-check:
    ./scripts/release-smoke.sh . dist/release-smoke beadhive bh --version

# FENCED (bh-pxoby). Every fenced recipe runs through the isolation front door,
# `scripts/isolate --profile gate --` (epic bh-6wwwg3; the profile is in
# scripts/isolation-profiles.toml, and scripts/hermetic.sh is a thin shim over the same call). On
# Linux it puts the suite in a bubblewrap sandbox: host read-only, tmpfs HOME (so ~/.beads and
# ~/.gitconfig leave bd's resolution walk), loopback up but no egress, and only the profile's
# environment allow-list. 41ms per spawn — cheap enough to be the default rather than an opt-in.
# Without bwrap (macOS) the front door says so on stderr and runs unfenced; BH_ISOLATION=none
# (or BH_HERMETIC=0) forces that. Watchdogs wrap the front door from OUTSIDE the fence.
# WORKSTEAL PACKING (bh-xqtp8). BH_TEST_WORKSTEAL_PACK=1 lays the selection out as worksteal's
# initial per-worker chunks, each a balanced longest-first bin, Dolt-slot aware against
# BH_DOLT_SLOTS (tests/harness/duration_order.py). Measured on this lane: wall 580/548 s -> 504 s,
# idle tail ~100 s -> ~29 s per worker (docs/TEST_PROCESS_POLICY.md). Opt-in elsewhere; on here,
# and BH_TEST_WORKSTEAL_PACK=0 turns it off for one run. stateful-native packs too (bh-ey9wj).
worksteal_pack := env_var_or_default("BH_TEST_WORKSTEAL_PACK", "1")
# COLLECTION PRE-FILTER (bh-l1jje). With a `-m` selection, skip importing test files whose every
# item the expression deselects, per the checked-in marker index tests/harness/collection_index.json.
# Content digests guard it: a changed or new test file is collected, and a changed conftest, pytest
# plugin module (or their tests-local imports), ini value or pytest version falls back to full
# collection for the whole run (the pytest header says which). Integration lane: per-worker
# collection ~21-44 s -> see docs/TEST_PROCESS_POLICY.md. BH_TEST_PREFILTER=0 turns it off.
test_prefilter := env_var_or_default("BH_TEST_PREFILTER", "1")

# One full, serial, fenced collection. Run it after changing a conftest, a harness pytest plugin or
# the modules they import, or many test files; a stale index only costs collection time, never a test.
# rewrite the collection pre-filter's marker index (bh-l1jje)
collection-index-refresh:
    BH_TEST_PREFILTER_RECORD=tests/harness/collection_index.json ./scripts/isolate --profile gate -- \
        uv run python -m pytest --collect-only -q -p no:xdist -p no:cacheprovider tests

# Rewrite tests/harness/test_durations.json (bh-0br25) from the newest full-lane validation reports
# of the stateful, root-composition and integration lanes: every collected test, a per-module
# median table for unknown tests, stale keys pruned, coverage printed per lane. Run it after a
# change that moves test durations a lot. REPORTS is a JUnit glob; the default is this hive's
# .bh/validation/runs/*/reports/*.xml.
refresh-test-durations reports=".bh/validation/runs/*/reports/*.xml":
    uv run python scripts/refresh_test_durations.py --lanes --min-seconds 0 --glob {{quote(reports)}}

# the LAND gate's complete integration pass — fenced and parallel
# DOLT SLOTS FROM THE GRANT (bh-itn9m): under a validation broker grant, BH_DOLT_SLOTS is the
# grant's dolt-servers pool (BH_GRANT_DOLT_SERVERS); without one (engine slots) it is untouched.
# Match the native partition's work stealing so idle workers can take unstarted
# fixture-heavy tests instead of leaving a late queue to one worker. Preserve the
# complete integration collection, fixed worker bound, fence, and watchdog limit.
test-integration-land:
    env ${BH_GRANT_DOLT_SERVERS:+BH_DOLT_SLOTS=$BH_GRANT_DOLT_SERVERS} BH_TEST_WORKSTEAL_PACK={{worksteal_pack}} BH_TEST_PREFILTER={{test_prefilter}} uv run python scripts/test-watchdog.py --timeout ${BH_TEST_TIMEOUT_SECONDS:-2400} -- \
        ./scripts/isolate --profile gate -- uv run python scripts/pytest_with_report.py -n ${BH_GRANT_CPUS:-{{integration_workers}}} tests --dist {{test_dist}} -m "integration"

# ADR condition 9 (bh-p07dv): re-run the Dolt/bd trigger-semantics canary. REQUIRED on every Dolt
# or bd pin bump in flake.nix that leaves the configured range (BH_FENCE_CANARY_DOLT_RANGE /
# BH_FENCE_CANARY_BD_RANGE, bh-vb3yf) — `just check` fails (tests/test_fence_trigger_canary_pin.py)
# until this is green on the new binaries and the range is widened deliberately.
# The same tests also run on every land, inside `test-integration-land`.
# run the Dolt/bd trigger-semantics canary (required on every Dolt or bd pin bump)
fence-canary:
    ./scripts/isolate --profile gate -- uv run python scripts/pytest_with_report.py -n auto tests \
        packages/beadhive-hq-storage-dolt/tests -m "fence_canary"

# OPT-IN, never a gate (bh-2jtgy2): the real-bd tests against the bd TEST binary ([tools.bd-test]
# in scripts/toolchain.toml, bd 1.4.2, installed into its own prefix and never on PATH; production
# stays on [tools.bd]). Fenced, fresh disposable stores only; `bd --version` is in the run log
# (build/test-bd-next/<stamp>/run.log). suite: real-service | integration | fence-canary | all.
# scope=all runs the whole -m integration lane instead of the bd core subset; against=production is
# the control run of the same suites on the pinned bd. Set TMPDIR to a disk, never RAM.
# run the real-bd tests against the pinned bd test binary on fresh stores
test-bd-next suite="all" scope="core" workers="4" against="test":
    #!/usr/bin/env bash
    set -euo pipefail
    args=(--install --integration-scope {{quote(scope)}} --workers {{quote(workers)}} --against {{quote(against)}})
    if [ {{quote(suite)}} != all ]; then args+=(--suite {{quote(suite)}}); fi
    uv run --no-sync python scripts/test_bd_next.py "${args[@]}"

# OPT-IN, never a gate (bh-gqvpkq): the Rust session layer's real-service tests
# (crates/beadhive/tests/bd_api_v0_real_service.rs) through the same lane: built on the host, run
# inside the fence against one fresh store and its two `bd serve`. against=production is the
# control run on the pinned bd.
# run the Rust session's real-bd tests against the pinned bd test binary on a fresh store
test-bd-next-rust against="test":
    uv run --no-sync python scripts/test_bd_next.py --install --rust-only --workers 1 --against {{quote(against)}}

# NIGHTLY/CANARY: the full fake-against-Dolt hypothesis budget the gate skips (hq-storage-check runs
# fake-vs-fake plus a 5-example Dolt smoke). Default profile `gate` = 25 x 20, derandomized, no
# shrinking; pass profile=nightly for the shrinking run capped at 100 examples (bh-xxkf7.3).
hq-storage-dolt-machine profile="gate":
    BH_HYPOTHESIS_PROFILE={{quote(profile)}} ./scripts/isolate --profile gate -- uv run python scripts/pytest_with_report.py -n 0 \
        packages/beadhive-hq-storage-dolt/tests -m "dolt_machine_full"

# PERIODIC ONLY: compare explicit xdist worker counts for both pytest land partitions. This does
# not feed `PYTEST_XDIST_AUTO_NUM_WORKERS` back into contract tests or any validation recipe.
# Historical comparison: workers="6,12,18,24". Current-host example: workers="8,16,24,32".
benchmark-xdist workers="6,12,18,24" repetitions="3" output="xdist-benchmark.json" scratch="/tmp":
    uv run python scripts/benchmark_xdist.py --workers {{quote(workers)}} \
        --repetitions {{quote(repetitions)}} --output {{quote(output)}} \
        --scratch-root {{quote(scratch)}}

# ^ the FENCE's own quarantine (test_storage_migrate_int's furnished-hive test) is GONE, not
# forgotten (bh-gsg8x). It was never a fence incompatibility: in a linked worktree the tmpfs HOME
# hid the `.git` FILE's gitdir target, so git was broken inside the fence and that one test
# noticed. The fence now binds the git common dir read-only, the test passes fenced,
# and `tests/test_hermetic_fence.py::test_the_checkout_is_still_a_usable_git_repository` keeps it
# that way.

# test coverage over src/beadhive, unit set only (term-missing shows the uncovered lines).
# NOT part of `just check`: measured +15% wall (64.6s -> 74.4s), and coverage is a periodic
# question, not a per-commit gate. No --cov-fail-under threshold yet — see bh-rmem: pick one
# from a real baseline rather than asserting a number nobody has looked at.
# test coverage over src/beadhive, unit set only — periodic, deliberately NOT part of `check`
cov:
    uv run python scripts/pytest_with_report.py -n auto -m 'not integration' --cov=src/beadhive --cov-report=term-missing

# run the harness and render each git history (mode=all) or only divergent ones (mode=diff)
# streams live per-bead progress; -v shows which test is running
# run the integration harness and render each bead's git history (mode=all | diff)
render-int mode="all":
    AGF_RENDER={{mode}} uv run python scripts/pytest_with_report.py -m integration -s -v

# demo the bh CLI against the real app (used by `bh work review --demo`); extend per feature
demo:
    uv run bh --help

# run the `local` work-runtime tier's operator-facing demo end to end against a scratch hive
# (bh-c6dk.5 / bh-bwcxx). ~115s: it drives a real molecule through gate check -> reclaim ->
# host lease -> heartbeat -> caps -> harvest -> decide -> pick-claim -> spawn -> envelope ->
# advance, including a blocked seat and a cancelled/reaped one, then re-reads every bead and
# asserts the molecule actually landed — exit code IS the verdict. Isolation is asserted, not
# assumed: it tripwires `~/.beadhive` and this repo's `.beads/` before and after. Part of
# `check-all`, not `check` — see the comment on `check` above for why.
#
# FENCED (bh-yndxi), and that is what makes the `~/.beadhive` tripwire usable in a gate at all:
# inside the fence `$HOME` is a fresh tmpfs, so the watched path belongs to this run instead of
# being the operator's real hive root that any concurrent bh process can write. The demo sets
# BH_HOME, BH_CONFIG, BH_WORKTREES, GIT_WORKSPACE, GIT_CONFIG_GLOBAL and BEADS_SHARED_SERVER_DIR
# but never sets HOME — which is exactly why redirecting env vars could not fix bh-ik08j and a
# private HOME does.
# drive the `local` work-runtime tier's operator demo end to end against a scratch hive (~115s)
demo-local-loop:
    ./scripts/isolate --profile gate -- uv run scripts/demo_local_loop.py

# deterministic qualified Claude/Codex × work-loop/direct-role ingress proof + exact-HEAD install
demo-live-ingress:
    ./scripts/isolate --profile gate -- uv run scripts/demo_live_ingress_matrix.py

# ---- the release commands, in order of COMMITMENT (bh-0jndj) -------------------------------
#
# They differ by REVERSIBILITY, and that is the same axis bh-67utw's recovery rule turns on: a
# failed release is undoable to a clean slate IF AND ONLY IF THE TAG NEVER LEFT. So the names
# below say how far each one commits you, not which git plumbing it happens to call —
# `release-push` read like a variant of `push` when it is the single irreversible command here.
#
#   just attest           prove THIS tree green and stamp it.        nothing committed
#   just push             main to the remote. NO TAG.                reversible
#   just bump-preview     what would the next bump write?            read-only
#   just bump [X.Y.Z | cz flags]  version + changelog + LOCAL tag.   reversible, still local
#   just release-preview  is the path clear? (--next: what would bump write?)   read-only
#   just release          main + tag, atomic. CI publishes.          ONE-WAY DOOR

# prove THIS tree green under the hive's configured `work.validate.push-main` command and stamp
# the verdict every other release command reads. IDEMPOTENT: `--if-needed` is
# `clean_checkout(reuse=True)` — a fresh green verdict for this exact (tree, command)
# short-circuits the run, and only a miss pays the full gate. Two runs in a row therefore cost
# the gate once, and "warm this tree deliberately" is finally something you can type instead of
# a side effect of whatever `bh work merge` last happened to run.
#
# NOTHING ELSE CALLS THIS, deliberately. `just push` already IS attest-if-needed — its pre-push
# hook does the same lookup and falls back to the full gate inline, so calling attest first would
# only duplicate it. `just bump` REFUSES on an unattested tree (`bh release preflight`, above) and
# must keep refusing: a deliberate act silently becoming a six-minute wait is worse than a clear
# pointer at this recipe. And `just release` waits on the BUMP tree's gate — a different tree,
# which cannot be pre-warmed at all. `attest` is what the others DEPEND ON, not what they call.
#
# CAPABILITY PROBE, AND IT FAILS (bh-k5te9). Same shape as `_await-bump-gate` /
# `_refuse-if-bump-pending` above, for the same reason: `${BH_EXEC:-bh}` is the RELEASED binary by
# default and routinely lags this tree, and `attest --if-needed` did not exist before bh-0jndj —
# so a bare call gives typer's raw "No such option" with no hint that the answer is `just
# install`. Measured 2026-08-16, on `release-preview`, one commit after bh-0jndj merged.
#
# THE ONE DIFFERENCE FROM THOSE TWO, and it is deliberate: they are GATES on an ordinary push, so
# they warn and let it through rather than blocking work on a tooling gap. This is a command an
# operator invoked ON PURPOSE and whose whole output is the point, so it WARNS AND STILL FAILS —
# `attest` exiting 0 having attested nothing would make the next command slow for an unexplained
# reason, which is strictly worse than a clean failure.
#
# It probes the FLAG, not the verb: `--if-needed` is what this line actually needs, and a bh old
# enough to have `release attest` without it fails exactly as cryptically.
#
# QUIET MODE (bh-d1d87j): the first line refuses, exit 77, while `bh host quiesce on` holds this
# host quiet, the same guard `bh work check|submit|merge|finish` run. It is this tree's code
# (`uv run`), so it works whatever bh is installed; a run already in flight is not touched.
# prove this tree green and stamp the verdict — idempotent, so it's cheap on an already-proven tree
attest:
    @uv run --locked python -m beadhive.modules.work.application.host_quiesce guard --verb "just attest"
    @export BH_VALIDATION_RELEASE=1; if ${BH_EXEC:-bh} release attest --help 2>/dev/null | grep -q -- --if-needed; then \
        ${BH_EXEC:-bh} release attest "$(git rev-parse HEAD)" --if-needed; \
    else \
        just _require "release attest --if-needed" bh-0jndj fail "NOTHING WAS ATTESTED"; \
    fi

# PROVE MAIN'S TIP WITH A REMOTE RUN (trust ADR Amendment RX, RX.3), instead of the local hour:
# every release key goes out for the tip R as a `release-exact` run (gate or shadow by the trust
# config) and the gate runs are waited on; an accepted key is kept in the attested store only,
# never in the local ledger. Then every release key still without a proof runs locally, as
# `just attest` would, so `just bump`'s preflight reads local verdicts plus accepted remote ones.
# Refused, with nothing sent, unless `release-exact` is configured and HEAD is main's tip.
#
# NOT `attest-remote`: every `attest-*` recipe is an attest KEY (check-all-native runs them all,
# check-attest-catalog matches them to the catalog). And a script rather than a `bh release
# attest --remote` flag for now: a new flag changes the published operation catalog. It runs
# this tree's own code (`uv run`), like `_release-origin`. Refused, exit 77, while this host is
# quiet (`bh host quiesce`, bh-d1d87j), as `just attest` is.
# prove main's tip with a remote release-exact run, then run only what is still unproven locally
remote-attest:
    @uv run --locked python -m beadhive.modules.work.application.host_quiesce guard --verb "just remote-attest"
    BH_VALIDATION_RELEASE=1 uv run --locked python scripts/release_attest_remote.py "$(git rev-parse HEAD)"

# `bump-preview` and `release-preview` are a SUPERSET, not siblings (bh-k5te9): to say what the
# next version is, `release-preview --next` must ask what this asks, so it runs the SAME
# scripts/next-version.sh. What survives as a distinction is COST, not content — deciding "minor
# or patch?" should not need a round-trip to PyPI and the remote. Keep it offline and instant.
# the next version + its changelog entry (no writes) — the fast OFFLINE half of `release-preview`
bump-preview *cz_flags:
    ./scripts/next-version.sh {{ cz_flags }}
    uv run cz changelog --incremental --dry-run

# THE DRIFT GATE (ADR rust-front-end-python-payload-adr.md Decision 9 rule 6, bh-0clmey) plus the
# oracle ANTI-CHEAT gate (bh-3gbjky). Both run first in `just bump`, while a refusal is still free.
#
# Drift: every release, patch releases included, replays the recorded corpus of each NATIVE-OWNED
# operation against THIS tree's Python. A recording that no longer matches means Python changed
# and the port has not followed: the bump REFUSES, naming the operation, until the port follows or
# the operation is switched back to Python with an audit entry in tests/oracle/native-owned.json
# (named on the verdict's first line). An empty `native` list (nothing is native yet) has nothing
# to replay and passes; a missing ownership file or a native operation with no recordings FAILS.
#
# Anti-cheat: then tests/harness/oracle_anticheat.py check runs over the real tree. A dropped
# baseline case, an unpinned spawn, an unscanned source or a vacuous scan refuses the bump too,
# naming the failure. Drift runs first; either failing stops the recipe, so `just bump` never
# reaches the release transaction. Both are fenced, with the same `uv run` Python. This release
# path omits the --generated OUT_DIR that cargo test passes, so generated code is not scanned
# here; cargo test covers that.
# refuse a release when a native op's Python drifted from its corpus or the anti-cheat gate fails
check-oracle-drift *flags:
    PYTHONPATH=tests ./scripts/isolate --profile gate -- uv run python tests/harness/oracle_runner.py drift --corpus tests/oracle/corpus --owners tests/oracle/native-owned.json --templates tests/oracle/templates {{ flags }}
    PYTHONPATH=tests ./scripts/isolate --profile gate -- uv run python tests/harness/oracle_anticheat.py check

# (re)record the M3 oracle corpus from THIS tree's Python (bh-m53a0u): the one command that writes
# tests/oracle/corpus. Each case runs twice in a fresh fixture built from its tests/oracle/templates
# seeds; the template digest is recorded with the case. Re-record only for a Python change you
# intend (a port that must follow it) or a changed template; `--only <operation>` limits the run.
# Fenced; `uv run` is the pinned Python minor the recordings require.
oracle-record *flags:
    PYTHONPATH=tests ./scripts/isolate --profile gate -- uv run python tests/harness/oracle_corpus.py record {{ flags }}

# bump version (pyproject.toml) + uv.lock + CHANGELOG.md, tag, and commit as one unit
# (--changelog keeps them atomic — never a version bump without its changelog entry or vice
# versa). uv.lock rides along via commitizen's pre_bump_hooks (see pyproject.toml), so the tag
# covers a lockfile that already matches the new version. The Cargo workspace version moves the
# same way (commitizen version_files for Cargo.toml; the same hook refreshes Cargo.lock offline), so
# the release commit carries Cargo.toml and Cargo.lock too (bh-vhh6cu).
#
# GREEN IS PROVEN BEFORE THE BUMP, AND THE BUMP'S OWN TREE IS GATED AFTER IT (bh-ku9n9.7,
# docs/design/attested-green-adr.md). Both lines are load-bearing and neither is a nicety.
#
#   LINE 1 — the proof. A bump is only safely reversible until its tag leaves the machine
#   (bh-67utw), so this is the last moment where a red suite is free. `preflight` REFUSES the
#   bump unless the tree already has a fresh green `work.validate.push-main` verdict — which the
#   land-time `bh work merge` run wrote for free, because `molecule` / `merge-main` / `push-main`
#   name the same command. It never RUNS anything; establishing green is `bh release attest`.
#   Refusal is total: no flag turns it into a pass. In the 0.11.5 incident this is the line that
#   was missing — the suite was genuinely red and nobody knew until a tag already existed.
#
#   LINE 3 — the hole this bead exists for. `cz bump` writes pyproject.toml, CHANGELOG.md and
#   uv.lock, so the commit it just made is A NEW TREE WITH NO ATTESTATION: a guaranteed full-gate
#   miss inside the push, on a connection GitHub closes after ~5 minutes idle (bh-53o8f). So fire
#   that gate HERE, detached, the instant the tree exists — then `just push` waits on the verdict
#   (`_await-bump-gate`) instead of establishing green while holding a socket open.
#
# Deliberately NOT probed for like `_await-bump-gate` is: an old `bh` here should fail the bump
# loudly, not bump unproven. A release is exactly where "the check silently did not run" is
# worst. Set BH_EXEC='uv run bh' to use this tree's bh.
# CHOOSING THE VERSION (bh-rgc6p) — three mutually exclusive forms, all LOCAL and reversible:
#   just bump                      Commitizen computes it from the commits
#   just bump --increment PATCH    Commitizen computes it under YOUR cz bump flags, forwarded
#                                  unchanged to the prediction and the real bump
#   just bump 0.28.2               an exact version, handed to cz as its manual version; it must
#                                  be an immediate successor of the current version (next patch /
#                                  minor / major, or their a0/b0/rc0; from a pre-release its base or
#                                  next pre-release number) — a skipped range or equal/lower/
#                                  prefixed version is refused, listing the allowed ones
# A version AND flags together are refused, as are flags that break the transaction (--dry-run
# --files-only --version-files-only --no-verify --changelog-to-stdout --get-next --tag-format -h).
# `just release` stays the one-way step.
#
# RELEASE-EXACT (trust ADR Amendment RX, RX.5 and RX.7), only when a routed gh-actions entry lists
# `release-exact` in `shadow_at` or `accept_at`: scripts/release_bump_gate.py fires the bump tree
# B's own release-exact run in the background (remote evidence only), and when the column is
# ACCEPTED it also moves B's local gate to the background, as a keys-path `attest --if-needed`
# child that carries from R (new behaviour: today's background child runs the legacy full gate).
# `just release` awaits it as today. Not configured, the script prints nothing and exits 4, and
# the bump's last line runs exactly today's foreground gate; any failure of the script does too.
# Under STEP 2 (RX.6, the entry's own `release_push` switch) exit 0 means only B's release-exact
# run was started: B's local gate did NOT run here, and `just release` runs, before the push, the
# release keys that run does not prove (scripts/release_push_gate.py prepare). Under step 2 the
# HOST key release.preflight_defers_to_push (default off, bh-er64ua) lets LINE 1's preflight pass
# without R's proof, saying so, because `just release` proves every key of B before the push. It
# defers only keys without proof: a measured red, a disabled key, catalog drift or a failing
# always-run check at R still refuses. Firing B's release-exact run also takes this frame's
# release lane (bh-7yqvzp; see `release` below) until the release push ends. See
# docs/RELEASE-BUMP.md.
# BUMP: version + changelog + uv.lock + signed LOCAL tag. Nothing leaves this machine.
bump *args:
    just check-oracle-drift
    python3 scripts/release_transaction.py bump -- {{ args }}
    export BH_VALIDATION_RELEASE=1; uv run --locked python scripts/release_bump_gate.py || ${BH_EXEC:-bh} release attest --if-needed

# is the release path clear? READ-ONLY, and a SUPERSET of `bump-preview` above rather than its
# sibling (bh-k5te9): `--next` runs that recipe's own scripts/next-version.sh for the number, then
# adds what the push would MEET — attested? tag on the remote? version already on PyPI? Keep both:
# `bump-preview` is the offline, instant answer, and this one pays for the network.
#
# `*flags` so `--next` (and `--tag` / `--remote`) reach the verb. Bare, it previews the pin in
# pyproject — which is the version ALREADY SHIPPED until `just bump` runs, so it says so first
# rather than leading with two ✗ marks that mean "already shipped" and read as "blocked".
#
# WHY IT REPORTS RATHER THAN GATES. `bh release preflight` (inside `just bump`) exits 1 on an
# unattested tree because it exists to STOP a bump. A preview doing the same would hide the other
# two answers behind the first bad one, which is the opposite of what you want standing in front
# of a one-way door. Every line is measured and printed; the exit code is not the verdict.
#
# The remote-tag line is `git ls-remote` against the ACTUAL remote — the same measurement
# `bh release recover` decides on, so it keeps the same three answers (on the remote / not there /
# COULD NOT LOOK) and never folds the third into the second. The PyPI line is the only one needing
# the network, and it degrades to "could not check" on anything but a definitive 404.
#
# CAPABILITY PROBE, AND IT FAILS (bh-k5te9) — see `attest` above for the full why; the message
# itself is `_require` (bh-ulwck), shared with the other three probes in this file. `release
# preview` arrived in bh-0jndj, and THIS IS THE RECIPE THE OPERATOR ACTUALLY HIT (2026-08-16, one
# commit later, with a stale installed bh): typer answered `No such command 'preview'` and nothing
# in that error says `just install`. A read-only report failing loudly is harmless, as the earlier
# note here said — failing CRYPTICALLY is what was not.
#
# IT PROBES WHAT THIS INVOCATION NEEDS, verb AND flag. `--next` is one bead younger than the verb,
# so a bh from that window answers `No such option: --next` — the same cryptic failure one level
# down, and MEASURED here too while writing this. One probe of `release preview --help` covers
# both: an absent verb prints nothing, and an absent flag is absent from what it does print.
# is the release path clear? attested? tag on the remote? published? (--next also covers bump-preview)
release-preview *flags:
    @help="$(${BH_EXEC:-bh} release preview --help 2>/dev/null)"; missing=""; since=""; \
    case "{{ flags }}" in *--next*) echo "$help" | grep -q -- --next || { missing="release preview --next"; since="bh-k5te9"; };; esac; \
    if [ -z "$help" ]; then missing="release preview"; since="bh-0jndj"; fi; \
    if [ -n "$missing" ]; then \
        just _require "$missing" "$since" fail "NOTHING WAS CHECKED"; \
    else \
        ${BH_EXEC:-bh} release preview {{ flags }}; \
    fi

# publish the release: main AND its tag, in ONE atomic push, after the bump tree's gate is green.
#
# Both-or-neither is the point (bh-zfvbp): `just push` alone lands main and leaves the tag local,
# which is the worst state bh-67utw's rule identifies — main published closes the undo path,
# while .github/workflows/release.yml fires on `push: tags: v*` so nothing is actually released.
# `_await-bump-gate` first, so a still-running or RED bump gate stops the release while it is
# still fully reversible. If it stops you, `bh release recover` measures the remote and says
# which of bh-67utw's two cases you are in.
#
# RELEASE-EXACT STEP 2 (trust ADR Amendment RX, RX.6), only when a trust entry sets its own
# `release_push` switch on top of step 1: scripts/release_push_gate.py waits for the bump tree B's
# own release-exact run, runs locally ONLY the release keys it does not prove (not accepted, red,
# advisory, expired, unverifiable), then arms the pre-push hook for this one push of B and its tag.
# Exit 5 means a key of B is still unproven: the release stops here, before anything leaves. Step 2
# off, it prints nothing and exits 4, and the push meets today's local hook, as does any other exit.
#
# THE RELEASE LANE (bh-7yqvzp, host key release.lane, default on): `just bump` took this frame's
# release lane when it fired B's release-exact run, so the frame's other remote validation
# dispatches wait for the release instead of competing with B's run for runner slots. The push
# line's trap ends it however the push ends (success, failure, interrupt); a refused step 2 ends
# it too. Abandoning a release ends it with `bh release recover --apply` or by hand with
# `scripts/release_lane.py end`; a lane whose keeper is gone is cleared as stale.
# THE LOCAL CONFIRM (bh-wzlj6i, host key release.local_confirm_keys, default empty): before the
# push, scripts/release_local_confirm.py runs those attest keys on the bump commit on this host,
# while B's release-exact run goes on; a red or unfinished run, or a main that moved past B,
# stops the release. The push line asks again (--recheck, read only). Unset, it prints nothing. See docs/RELEASE-BUMP.md.
# THE RUST RUN AFTER THE PUSH (bh-mv65ha): only when the push line succeeded, the last line starts
# one background `rust` run of the release tree on this host and returns at once, so later changes
# that do not touch rust carry from it (scripts/release_seed_rust.py; docs/RELEASE-BUMP.md). It
# never fails the release.
# RELEASE — the ONE-WAY DOOR: main AND its tag pushed atomically, and CI publishes from the tag.
release tag="" remote="origin":
    @just _await-bump-gate
    @just _flush-bead-state
    @python3 scripts/release_transaction.py verify "`scripts/release-pin.sh`" --tag "{{ if tag == "" { "v" + `scripts/release-pin.sh` } else { tag } }}"
    @BH_VALIDATION_RELEASE=1 uv run --locked python scripts/release_local_confirm.py "{{ if tag == "" { "v" + `scripts/release-pin.sh` } else { tag } }}"
    @just _release-origin {{ remote }}
    @uv run --locked python scripts/release_push_gate.py prepare "{{ if tag == "" { "v" + `scripts/release-pin.sh` } else { tag } }}" || [ $? -ne 5 ]
    trap 'uv run --locked python scripts/release_lane.py end --rev "{{ if tag == "" { "v" + `scripts/release-pin.sh` } else { tag } }}" --why "the release push ended"' EXIT; trap 'exit 130' INT TERM HUP; uv run --locked python scripts/release_local_confirm.py "{{ if tag == "" { "v" + `scripts/release-pin.sh` } else { tag } }}" --recheck && ./scripts/push-main.sh {{ remote }} main "{{ if tag == "" { "v" + `scripts/release-pin.sh` } else { tag } }}"
    @uv run --locked python scripts/release_seed_rust.py start "{{ if tag == "" { "v" + `scripts/release-pin.sh` } else { tag } }}" || echo "⚠ release rust run: not started; the release is published"

# ---- local builds are STAMPED (bh-7hacm) ----------------------------------------------------
#
# Both recipes below go through scripts/local-build.sh, which builds from a throwaway `git
# worktree` stamped with a PEP 440 LOCAL segment — `0.11.5+local.g790ef0d[.dirty]`. Read that
# script's header for the why; the short version is that `uv tool install --force .` from a tree
# 19 beads ahead of the release produced a `bh` reporting the released version exactly, so
# `bh --version` could not answer "is the bh on PATH ahead of the release or behind it?".
#
# THE DEFAULT FAILS SAFE. A hand-run build is by definition local, so it stamps; PyPI FORBIDS
# local segments, so a stamped artifact cannot be published even by accident. Producing a
# publishable one is the SEPARATE, NAMED recipe below — forget it and you get an artifact PyPI
# rejects, never a silently mislabelled one. Nothing on the actual release path goes through
# here: .github/workflows/release.yml runs `uv build` itself on the v* tag it checks out, and
# `just release` / scripts/release-pin.sh only ever read the version, never build.
#
# A SEPARATE RECIPE RATHER THAN `build release=1`, and that is not a style choice — it is the
# trap THIS JUSTFILE ALREADY DOCUMENTS as measured, on the `local-install` settings block below
# ("Settings are `NAME=VALUE` AFTER the recipe name", just above `mode :=`). Not restated here:
# `just build release=1` binds the literal string as the PARAMETER, so a conditional keyed on it
# reads as OFF exactly when the flag is written the way it looks like it should be.
#
# `local-install` survives that only because it is `*settings:` with [positional-arguments] and a
# body that RE-INVOKES just with the settings AHEAD of the real recipe — top-level `:=` variables
# alone do NOT help (`just local-install mode=native` without that forwarding is an error naming
# `mode=native` as the recipe). Here the mistake would have defaulted to the SAFE branch, but
# "the guard works because the typo is harmless" is not a guarantee, and the forwarding is
# machinery this pair does not need. A name cannot be half-typed: `just build-release` either
# runs or does not exist.

# build the wheel/sdist into dist/ — stamped as a LOCAL build (unpublishable by construction)
build:
    ./scripts/local-build.sh build

# build a PUBLISHABLE wheel/sdist — the deliberate opt-out from stamping, and what CI runs
build-release:
    uv build

# ADR A12, bh-jvgomt.3. Release-shaped, like `build-release` (unstamped). The platform wheel is a
# REPACK of the pure one (scripts/platform-wheel.py): the same files plus the binary as `bh`, so
# hatchling stays the only build backend and the sdist stays pure Python. Cross-target wheels are
# the release runners' (bh-lnjw6p), each repacking the one pure wheel with its own binary.
# build the pure wheel and THIS host's platform wheel (the Rust `bh` inside) into `out`
wheels out="dist/wheels":
    #!/usr/bin/env bash
    set -euo pipefail
    . "{{justfile_directory()}}/scripts/rust-env.sh"
    out="{{out}}"
    version="$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -1)"
    host="$(rustc -vV | sed -n 's/^host: //p')"
    cargo build --release --locked -p beadhive
    target_dir="$(cargo metadata --format-version 1 --no-deps | uv run python -c 'import json, sys; print(json.load(sys.stdin)["target_directory"])')"
    mkdir -p "$out"
    rm -f "$out"/beadhive-"$version"-*.whl
    uv build --wheel --out-dir "$out"
    uv run python scripts/platform-wheel.py --wheel "$out/beadhive-$version-py3-none-any.whl" \
        --shim "$target_dir/release/bh" --target "$host" --out "$out"

# Proves the Rust `bh` runs the payload with no bootstrapper, parity with the pure wheel's Python
# `bh`, and that uv and pip prefer the platform wheel. Slow and networked (uv resolves the
# dependencies): an explicit recipe, not part of any gate. `scratch` must be on disk, not tmpfs.
# install both `just wheels` wheels into scratch uv tool dirs under `scratch` and prove them
wheels-smoke scratch out="dist/wheels":
    uv run python scripts/wheel-smoke.py --wheels "{{out}}" --scratch "{{scratch}}"

# G1 (ADR, bh-knk293): the warm shim's overhead over running the payload directly, in the wheel and
# the standalone channel. A quiet-host perf case (BH_PERF_TESTS=1), never part of a gate: builds the
# wheels into `scratch`/wheels, installs them into scratch dirs there (never the real uv
# tool dir), and asserts overhead p50 <= 20 ms. `scratch` must be on disk, not tmpfs.
# measure the G1 warm shim overhead in both channels, under `scratch`
perf-g1 scratch:
    #!/usr/bin/env bash
    set -euo pipefail
    just wheels "{{scratch}}/wheels"
    rm -rf "{{scratch}}/run"
    BH_PERF_TESTS=1 BH_G1_WHEELS="{{scratch}}/wheels" BH_G1_SCRATCH="{{scratch}}/run" \
        BH_G1_REPORT="{{scratch}}/g1-report.json" \
        uv run python scripts/pytest_with_report.py tests/test_shim_overhead_perf.py -m perf -s -p no:cacheprovider

# install bh on PATH (~/.local/bin/bh) — includes the otel extra so the installed bh
# can export OpenTelemetry out of the box (fastmcp ships as a core dependency).
# install bh on PATH (~/.local/bin/bh) from THIS checkout — a stamped LOCAL build, with the otel extra
install:
    ./scripts/local-build.sh install

# ---- local-install: a checkout -> a provisioned Linux host (bh-q160.5) ----------------------
#
#     nix develop --command just local-install mode=native from_source=0
#
# A ROUTER, NOT AN INSTALLER. Every step is an existing command; this recipe owns the ORDER,
# the idempotence and the failure messages, and nothing else. Logic a step needs belongs in the
# verb it calls — a justfile full of inline bash is how this becomes the thing nobody can debug.
#
# STEP 1 INSTALLS THE TOOLCHAIN INTO THE USER PROFILE, and used to be deliberately empty — that
# emptiness WAS a bug (bh-ytqc). "The toolchain arrives with the flake devShell" is true only
# while you are inside it: measured on beadhive-factory 2026-08-05, immediately after a
# SUCCESSFUL `just local-install from_source=1`, `bh setup check` reported 4 of 4 inside
# `nix develop` and 0 OF 4 outside it. A provisioned host is precisely the machine nobody is
# sitting at — cron, systemd, `ssh host bh sync` — and every one of those gets the bare PATH.
#
# `nix profile install .#default` is the fix, and the mechanism already existed: flake.nix
# already exposes `packages.default` as a buildEnv of the same toolchain, and `~/.nix-profile/bin`
# is ALREADY on the host's PATH. Two alternatives were weighed and rejected:
#
#   • a systemd `Environment=`/`EnvironmentFile=` naming the store paths — scoped to the units
#     that carry it, so `ssh host bh setup check` and an interactive login still see nothing, and
#     it is an ops change bh does not own (the same argument role.py makes for bh-og0q.2).
#   • a `/etc/profile.d` hook — needs root, and reaches LOGIN SHELLS only; cron and systemd, the
#     two contexts this bead exists for, still miss it.
#
# A Nix store path is a real binary that can be put on PATH for good, which is the distinction
# ADR Decision 5 actually wanted over a mise shim. It is just not what local-install did.
#
# GUARDED RATHER THAN RE-RUN, so `local-install` stays a no-op end to end: `nix profile install`
# on an already-installed flake ref is not a documented no-op across nix versions, whereas the
# store path in `nix profile list` carries the buildEnv's name in every version that prints it.
# A toolchain BUMP (a changed flake.lock) therefore needs `nix profile upgrade` — deliberately
# not run here, because upgrading a user profile is not something an install step should do
# behind the operator's back.
#
# No `brew bundle`, no `mise install` on this plane: a provisioned host has neither, by decision
# (ADR Decision 5 / bh-q160.12). `bootstrap` at the top of this file is the OTHER plane — macOS
# development, still mise + Brewfile — and the two do not mix.
#
# WHY EVERY `bh` BELOW IS ADDRESSED ABSOLUTELY — the one PATH problem the flake did NOT
# dissolve. `uv tool install` puts bh in `uv tool dir --bin` (~/.local/bin), which is not on
# PATH on a fresh host; measured again UNDER NIX on 2026-08-05, where the run had to prepend it
# by hand. `export PATH=…` on an earlier line cannot fix it: just runs every line in its own
# shell. Of the three candidates:
#
#   • UV_TOOL_BIN_DIR aimed at a directory already on PATH — what docker/Dockerfile does — needs
#     a WRITABLE one, and the unprivileged account a host is provisioned as has none: every
#     directory already on its PATH is either a read-only Nix store path or root-owned. The
#     image can take that route only because its build runs as root and writes /usr/local/bin.
#   • steps 2-5 as one shell line — one long inline script, with `bh` resolvable only inside a
#     process nobody can inspect from outside it.
#   • the absolute path from `uv tool dir --bin` — CHOSEN. Every line is independently correct
#     and independently runnable, there is no PATH mutation to lose, no privilege needed, and no
#     cooperation required from the invoking shell, so a fresh host and a dev laptop take the
#     same path. Same shape as `mise exec --` in `bootstrap`, for the same reason.
#
# IDEMPOTENCE, measured (uv 0.11.23), not assumed:
#   • `uv tool install beadhive[otel]==X` with X already installed prints "already installed"
#     and exits 0 — a real no-op. That is why there is no --force here: `install` above uses it
#     because a developer means "give me the tree I am editing", but here it would turn every
#     re-run into a reinstall.
#   • `uv tool install '.[otel]'` DOES pick up a changed working tree with no flag (uv reports
#     `~ beadhive==X`), so from_source=1 needs none either.
#   • steps 3-5 are idempotent in their own right — `host provision` probes before each of its
#     steps, and validates the answers file before running any of them (bh-q160.2). A typo'd
#     answers path therefore surfaces at step 5 rather than up front, which costs a re-run in
#     which steps 2-4 are no-ops.

# Settings are `NAME=VALUE` AFTER the recipe name, as documented above. just accepts overrides
# only BEFORE a recipe name — after it they are recipe ARGUMENTS, so `just local-install plan=1`
# would bind the literal string "plan=1" to a parameter (measured). `local-install` therefore
# forwards them to the private recipe that does the work. The forward keeps the documented
# interface AND just's own guards: an unknown NAME is refused by name, and `error()` below
# refuses a bad VALUE — both before a single line runs.
mode := "native"
from_source := "0"
answers := "docs/examples/host-provision.yaml"
plan := "0"
posture := "host"

# Native only. Docker is bh-q160.7, deliberately behind this, so a `mode=` typo must not
# silently take the native path. just does not evaluate the branch it does not take, so the
# default costs nothing.
[private]
_mode_guard := if mode == "native" { "" } else { error("local-install: mode=" + mode + " is not supported — native only (docker mode is bh-q160.7)") }

# POSTURE picks what step 5 means (bh-vmdq.3). Steps 1-4 are identical either way — a laptop
# needs the same toolchain, the same bh and the same gates a fleet host does.
#
#   host    (default)  an inherited fleet: `host provision --answers <file>` takes hq.remote from
#                      that file or your config (never guessed) and runs `hq clone`. Declarative
#                      and headless BY DESIGN (bh-q160.2).
#   laptop             THIS machine IS the HQ. There is no remote to clone from and no answers
#                      file to write, so provision's two central actions are both meaningless.
#                      Runs the narrower verbs directly instead.
#
# A FLAG RATHER THAN A SECOND RECIPE, deliberately: two provisioning sequences drift within a
# release — the same argument bh-q160.7 makes for docker mode sharing native's tail. Sharing
# steps 1-4 means a fix to the toolchain or the gates lands on both postures at once.
[private]
_posture_guard := if posture == "host" { "" } else if posture == "laptop" { "" } else { error("local-install: posture=" + posture + " is not supported — host or laptop") }

# plan=1 makes every EXECUTING line a no-op by prefixing it with `:`, the shell builtin that
# expands its arguments and does nothing. The step labels print either way, so the plan is the
# run's own ordering rather than a second description of it that can drift out of step.
[private]
_do := if plan == "1" { ":" } else if plan == "0" { "" } else { error("local-install: plan must be 0 or 1, got " + plan) }

# What step 2 installs. from_source=1 installs THIS working tree; the default installs the PyPI
# release this checkout's pyproject names, resolved at run time by scripts/release-pin.sh — so
# no version literal lives here and the tag names the release by construction. A `$(…)` inside a
# just STRING is inert until the line runs in a shell; a backtick assignment would run EAGERLY
# on every `just` invocation, so `just test` on a machine without uv would fail the whole
# justfile (measured).
#
# from_source=1 is ALSO the way out of the release window this epic opens in: the default
# installs a PyPI release, and a release older than the verbs steps 3-5 call cannot run them.
# Measured on beadhive-factory 2026-08-05 — the run reached step 4 and got `No such command
# 'harness'` from beadhive 0.7.1, which predates bh-q160.3 and bh-q160.2. Same circle, and the
# same exit, as docker/Dockerfile's BEADHIVE_WHEEL.
[private]
_pin := if from_source == "1" { ".[otel]" } else if from_source == "0" { "beadhive[otel]==$(scripts/release-pin.sh)" } else { error("local-install: from_source must be 0 or 1, got " + from_source) }

# The bh that step 2 installs, addressed absolutely — see the PATH note above.
[private]
_bh := "$(uv tool dir --bin)/bh"

# STEP 5, RESOLVED BY POSTURE (bh-vmdq.3). Built as variables rather than branched inside the
# recipe body: just evaluates every interpolation in a line it runs, so a laptop would otherwise
# still expand an answers path it never uses.
#
# The laptop pair is deliberately the NARROW verbs rather than an interactive `host provision`.
# provision is declarative and headless by design (bh-q160.2) — it takes the stated hq.remote and runs
# `hq clone`, and BOTH are meaningless when this machine IS the HQ and no remote exists.
# `hq init` already handles that case correctly: it wires a remote only if one is configured,
# so local-only falls out of the existing code path rather than needing a new one.
[private]
_step5_label := if posture == "laptop" { "local HQ, no remote — config init + hq init" } else { "join the fleet — host provision --answers " + answers }
[private]
_step5_cmd := if posture == "laptop" { '"' + _bh + '" config init && "' + _bh + '" hq init' } else { '"' + _bh + '" host provision --answers "' + answers + '"' }
# Said out loud because an undocumented absence reads as a bug. A local-only HQ is SUPPORTED,
# and what it costs is exactly the two things a remote buys.
[private]
_step5_note := if posture == "laptop" { "     HQ is LOCAL with no remote — the posture, not an omission. Costs: no backup, and no second machine until you wire one. Next: bh hive onboard <repo>" } else { "" }

# route this checkout to a provisioned host (settings: mode= from_source= answers= plan=)
[group('host')]
[positional-arguments]
local-install *settings:
    @{{ just_executable() }} "$@" _local-install

# regenerate docker/toolchain-metadata.json from flake.nix (bh-8b8o.2)
#
# The file is COMMITTED, like a lockfile, because its consumers need it where nix is NOT: the
# licence gate in tests/test_component_licenses.py runs on a macOS dev host with no nix, and
# tests/test_flake_toolchain.py states that contract outright. A gate that shells out to nix would
# SKIP there, and a gate that silently does not run is worse than no gate at all.
#
# RUNS NIX IN DOCKER rather than on the host, for that same reason — the macOS plane has no nix
# (ADR Decision 5 / bh-q160.12) and this recipe has to work there. Same `nixos/nix` image the
# docker build uses, so the two cannot disagree.
#
# Forgetting to run this does not ship stale metadata: the docker build regenerates and DIFFS the
# file, failing with a pointer back to this recipe.
# regenerate docker/toolchain-metadata.json from flake.nix (nix in docker) — commit the result
[group('image')]
toolchain-metadata:
    docker run --rm -v "$PWD:/src:ro" nixos/nix:latest sh -c \
        'export NIX_CONFIG="experimental-features = nix-command flakes"; \
         nix build "path:/src#metadata" --out-link /tmp/m >/dev/null && cat /tmp/m' \
      > docker/toolchain-metadata.json
    @echo "wrote docker/toolchain-metadata.json — commit it"

# the ordered steps — reached only through `local-install`, which forwards the settings
[private]
_local-install:
    @echo "local-install{{ if plan == "1" { " — PLAN ONLY, nothing is changed" } else { "" } }}: mode={{ mode }} posture={{ posture }} from_source={{ from_source }}{{ if posture == "host" { " answers=" + answers } else { "" } }}"
    @echo "  1. toolchain -> the user profile, so bd/dolt/gh/git-workspace outlive this devShell"
    @{{ _do }} sh -c 'nix profile list 2>/dev/null | grep -q beadhive-local-install-toolchain || nix profile install .#default'
    @scripts/release-pin.sh --verify
    @echo "  2. uv tool install {{ _pin }}"
    @{{ _do }} uv tool install "{{ _pin }}"
    @echo "  3. {{ _bh }} setup check"
    @{{ _do }} "{{ _bh }}" setup check
    @echo "  4. {{ _bh }} harness auth --check"
    @{{ _do }} "{{ _bh }}" harness auth --check
    @echo "  5. {{ _step5_label }}"
    @{{ _do }} sh -c '{{ _step5_cmd }}'
    @echo "{{ _step5_note }}"

# ---- container image ---------------------------------------------------------------------
# Every pin lives in docker-bake.hcl; override one for a single run without editing it:
#   docker buildx bake agent --set agent.args.CLAUDE_CODE_VERSION=2.1.221

# THE TWO IMAGE RECIPES NEED DIFFERENT BUILDERS. This is not a style choice — each fails
# outright on the other's builder, and bh-pc2a.1 shipped both pointing at the same one:
#
#   image-cross  MUST use the docker-container builder. The default "docker" driver can only
#                build ONE platform, so a multi-platform bake is impossible without it.
#   image        MUST use the DAEMON's own builder. --load against colima FAILS on the
#                docker-container driver, reproducibly on both targets:
#                "failed to copy to tar: io: read/write on closed pipe". colima's daemon uses
#                the containerd image store, so its own builder writes straight into it with
#                no tar round-trip. Do NOT "fix" that by dropping --load — loading into the
#                local store is the entire point (docker compose consumes it, pull_policy=never).
CROSS_BUILDER := "beadhive"

# the platform `just image` bakes: whichever one this host runs natively
NATIVE_PLATFORM := "linux/" + if arch() == "x86_64" { "amd64" } else { "arm64" }

# Idempotent by design: every image recipe depends on this one, so a host provisioning itself
# unattended creates its own prerequisite instead of following a README.
#
# ALSO LINKS THE buildx PLUGIN, because installing buildx is only half the job: docker finds
# plugins in ~/.docker/cli-plugins, not on PATH. Two traps, both established the hard way:
#   • NEVER link the mise SHIM. mise shims dispatch on argv[0], so a link named `docker-buildx`
#     makes mise hunt for a shim of that name, fail with "not a valid shim", and docker then
#     reports "unknown command: docker buildx" — which looks exactly like buildx being absent.
#     The link must target the REAL binary.
#   • That binary's filename embeds BOTH version and platform (buildx-v0.36.0.darwin), so a
#     version bump breaks the link. Hence: derived from `mise where`, globbed, and re-created
#     on every run rather than left as a one-time manual step.
# create the docker-container buildx builder and link the buildx plugin (both idempotent)
image-builder:
    #!/usr/bin/env bash
    set -euo pipefail
    dir="$(mise where 'github:docker/buildx')"
    bin="$(find "$dir" -maxdepth 1 -name 'buildx-*' -type f | head -1)"
    if [ -z "$bin" ]; then
        echo "image-builder: no buildx binary under $dir — run 'mise install'" >&2
        exit 1
    fi
    mkdir -p ~/.docker/cli-plugins
    ln -sfn "$bin" ~/.docker/cli-plugins/docker-buildx
    docker buildx inspect {{CROSS_BUILDER}} > /dev/null 2>&1 \
        || docker buildx create --name {{CROSS_BUILDER}} --driver docker-container --bootstrap

# target: default (core+agent) | core | agent
# bake the NATIVE arch and --load it into the local image store (docker compose can use it)
#
# The daemon's builder is named after the ACTIVE DOCKER CONTEXT (`colima` on this host), which
# is why it is resolved rather than hardcoded. `--builder default` is not a fallback: buildx
# 0.36 rejects it outright with "use docker --context=default buildx".
# bake the NATIVE arch and --load it into the local image store
image target="default": image-builder
    BUILD_SHA="$(git rev-parse HEAD)" docker buildx bake \
        --builder "$(docker context show)" --set '*.platform={{NATIVE_PLATFORM}}' --load {{target}}

# Bake with bh installed from THIS WORKING TREE instead of PyPI (bh-pc2a.25).
#
# The proof gate (bh-pc2a.17) has to verify behaviour that is not released yet — `bh setup check`
# reading /etc/beadhive/image-manifest.json cannot reach PyPI until this epic lands, which the
# gate gates. This is the exit from that circle.
#
# The wheel is mounted from the NAMED CONTEXT wheelsrc=./dist, because the build context is
# ./docker and dist/ is not inside it. The resulting image's manifest records
# `local-wheel:<file>` and the version read from the installed bh, so it can never be mistaken
# for a released build.
#
# DEFAULTS TO BOTH TARGETS, matching `image` (bh-pc2a.33). It previously defaulted to `core`
# alone, which silently drifted the two images a full release apart: core was rebaked from the
# working tree while agent kept a day-old layer carrying a bh that predated the manifest reader.
# Nothing detected it — both read `:dev`, and `bh --version` only differs if you go looking. The
# `--set` patterns are `*` rather than `{{ target }}` for the same reason `image` uses `*`: the
# default target is a GROUP, and a group name never matches a `--set` target pattern.
# bake the native image(s) with bh built from this working tree
image-local target="default": image-builder
    #!/usr/bin/env bash
    set -euo pipefail
    uv build --wheel
    wheel="$(cd dist && ls -t beadhive-*.whl | head -1)"
    echo "baking {{target}} with local wheel: $wheel"
    BUILD_SHA="$(git rev-parse HEAD)" docker buildx bake \
        --builder "$(docker context show)" \
        --set '*.platform={{NATIVE_PLATFORM}}' \
        --set '*.contexts.wheelsrc=./dist' \
        --set "*.args.BEADHIVE_WHEEL=$wheel" \
        --load {{target}}

# Attribution guard on a BUILT image (bh-pc2a.23). Publishing an image makes us a REDISTRIBUTOR,
# so every "retain this notice in copies" term binds us — and today that holds only because
# `uv tool install` happens to preserve .dist-info/licenses/. Nothing else asserts it, so a
# future slimming change would drop every notice at once, silently, with nothing going red.
# Needs an image present: bake one first (`just image core`). Runs in bh-pc2a.17's proof gate.
# The default must match docker-bake.hcl's `tags = ["${REGISTRY}/core:${TAG}"]`, i.e.
# beadhive/core:dev — NOT beadhive-core, which is the image TITLE LABEL, not the tag.
# assert a built image still carries third-party licence notices
image-licenses ref="beadhive/core:dev":
    scripts/image-licenses.sh {{ref}}

# Drift guard on the LOCAL images (bh-pc2a.33). core and agent are supposed to be one build; they
# silently were not, and the symptom (`✗ missing: docker` from a stale agent) pointed at the wrong
# fix entirely. Compares each image's manifest against the other and against the checkout.
# Exit 1 only when the images disagree with EACH OTHER — being behind HEAD is normal mid-session
# and is reported without failing, so this stays runnable rather than becoming a check people skip.
# Exit 2 when nothing is baked yet, which is not a failure.
# report skew between the local images and this working tree
image-drift *refs:
    scripts/image-drift.sh {{refs}}

# The OTHER skew image-drift does not cover (bh-pee6m): a PUBLISHED `:dev` tag, already pulled
# by consumers (beadhive-app, briancripe/qm), sat at bh 0.7.1 against a released 0.11.3 — four
# minors behind — with nothing looking. image-drift's "behind HEAD is normal mid-session, report
# don't fail" stance is right for a just-rebaked local image and wrong for a tag that other
# projects pull expecting it to track the release, so this is a SEPARATE check with the
# opposite verdict: it FAILS. Only applies to a PyPI-sourced image (a local-wheel build is
# image-drift's job, comparing it against the checkout's SHA instead).
# fail if a PyPI-sourced image's bh version is behind this checkout's release
image-release-drift ref="beadhive/core:dev":
    scripts/image-release-drift.sh {{ref}}

# The gap image-drift and the manifest CANNOT see (bh-m4nn8): the packed baml seats are what the
# `local` runtime tier spawns, and they are NOT image components — so a guard that compares what
# the image CONTAINS against what it CLAIMS never looks at them. Nothing asserted that the thing
# the image exists to run could be run by it, and it could not: the seats need GLIBC_2.39
# (measured with objdump; all four packed seats agree) while the image was bookworm at 2.36, so
# every seat died at exec. Two checks — the floor, hermetic and always run, and a real seat
# exec'd inside the image, which SKIPS loudly without a seat binary rather than passing quietly.
# Supply one via BH_SEAT_BINARY or the second argument (baml-harness: `just pack`).
# assert a packed seat can exec inside a built image
image-seat-exec ref="beadhive/agent:dev" seat="":
    scripts/image-glibc-floor.sh {{ref}} {{seat}}

# The proof gate (bh-pc2a.17): does a locally-baked image work with every bundled component
# TOGETHER? Layers needing credentials SKIP loudly rather than fail, and the script refuses to
# report "proven" while anything was skipped — a gate that reads green with half its checks
# silently absent is worse than no gate. Supply GH_TOKEN / BH_GATE_REPO / BH_GATE_PRIVATE_REPO
# for full coverage; see the script header. Keep results in Git-private validation state.
# run the proof gate against a baked image
proof-gate ref="beadhive/agent:dev":
    scripts/proof-gate.sh {{ref}}

# The other unattended prerequisite: building a foreign arch needs binfmt_misc emulators
# registered in the kernel, or the first RUN of the non-native leg dies with "exec format
# error". Idempotent — re-registering is a no-op. Native builds never need it, so only
# `image-cross` depends on it.
# register the QEMU emulators a cross-platform bake needs
image-qemu:
    docker run --privileged --rm tonistiigi/binfmt --install arm64,amd64 > /dev/null

# Deliberately NOT --load: a multi-platform bake produces an index over several images and the
# local image store has no single image to load — that combination is the classic bake papercut.
# The result stays in the build cache; give it an output when you need an artifact, e.g. --push
# once a registry exists, or --set '*.output=type=oci,dest=beadhive.oci'.
#
# KNOWN LIMIT on an Apple Silicon host. The non-native leg compiles git-workspace's vendored C
# under emulation and QEMU is not up to it — measured, it crashes gcc's cc1 and clang's
# integrated assembler alike. Rosetta compiles that same stage fine (measured, ~3.5 min), BUT
# buildx's docker-container driver ships its own qemu (/dev/.buildkit_qemu_emulator) and never
# consults the kernel's binfmt handler, so `colima start --vz-rosetta` does not rescue this
# recipe and neither does declaring the node's platforms. What does work:
#   • one native runner per arch — that is bh-pc2a.4's CI, and why it owns publishing
#   • per-arch single-platform builds, which DO get Rosetta because they can use the default
#     docker driver, joined into an index with `docker buildx imagetools create` once a
#     registry exists
# Until then `just image` is the supported local path — and the only one the proof gate wants.
# bake the FULL cross-platform set (linux/amd64 + linux/arm64) declared in docker-bake.hcl
image-cross target="default": image-builder image-qemu
    BUILD_SHA="$(git rev-parse HEAD)" docker buildx bake --builder {{CROSS_BUILDER}} {{target}}

# live OTel verification: start a collector first, then run to export traces+metrics+logs.
# Needs the otel extra (uv sync --extra otel) and a running OTLP collector.
# Default endpoint: gRPC on localhost:4317 (grafana/otel-lgtm or any OTLP-capable collector).
# HTTP transport: just otel-verify http://localhost:4318 (set WS_OTEL_PROTOCOL=http/protobuf).
# After running, check your collector for service.name=ws spans/metrics/logs.
# live OTel verification: export real traces+metrics+logs to a running collector
otel-verify endpoint="http://localhost:4317":
    WS_OTEL_VERIFY=1 OTEL_EXPORTER_OTLP_ENDPOINT={{endpoint}} uv run python scripts/pytest_with_report.py tests/test_otel_verify.py -v -s

# Explicit compatibility gate: create a temporary environment at the declared OTel floor and
# prove fractional env timeout parsing + bounded dead-collector daemon shutdown with zero workers.
# Kept out of ordinary pytest because creating/installing an environment is allowed to fetch on a
# cold cache; reviewers and dependency-floor changes invoke this recipe deliberately.
otel-minimum-check:
    uv run python tests/proof/verify_otel_minimum.py

# live metrics-usability verification: confirms bh metrics form a stable per-(hive,command)
# accumulating series with ws.hive/observaloop.profile labels (no service_instance_id) and
# that rate() returns data — proving the CLI-metrics preset + delta temporality fix works.
#
# Prerequisites:
#   1. Apply the CLI-metrics preset to your profile: bh hive init --observaloop
#   2. Start the hive's collector stack (e.g. grafana/otel-lgtm or your docker-compose)
#   3. Set WS_OBSERVALOOP_PROFILE to the active profile name
#   4. Needs the otel extra: uv sync --extra otel
#
# Default OTLP endpoint: gRPC localhost:4317; default Prometheus: http://localhost:9090.
# Override: just metrics-verify http://localhost:4317 http://localhost:9090
# live metrics-usability verification against a running collector + Prometheus
metrics-verify endpoint="http://localhost:4317" prom="http://localhost:9090":
    WS_METRICS_VERIFY=1 OTEL_EXPORTER_OTLP_ENDPOINT={{endpoint}} WS_OTEL_VERIFY_PROM={{prom}} \
        uv run python scripts/pytest_with_report.py tests/test_metrics_verify.py -v -s
