# Spike bh-si8qhh: draft repo layer of the rules registry (hive bh)

The TOML document below is the draft. `registry_proto.py` reads the first `toml` fenced block of
this file. It is kept in Markdown so the tree's attest selectors own it.

```toml
# Spike bh-si8qhh: DRAFT repo layer of the rules registry for hive bh. Not read by bh; prototype
# input only (registry_proto.py). Paths are as of main 37ae810a7.
#
# The repo layer binds org classes to this tree's paths, binds every deterministic rule to a test
# that exists here, and declares the two deterministic enforcement surfaces:
#   - the repo-policy key: a fixed, tree-keyed set of whole-repo invariant tests, run whenever
#     the key's selectors match (so its verdict reuses and carries like any attest key);
#   - the probe: change-dependent tests (the change's own test modules) under the enforcing
#     data-read guard. Its selection depends on the base, so it cannot be a tree-keyed key.

schema = 1
layer = "repo"
hive = "bh"

[extends]
org = "beadhive"
file = "registry.org.md"
# A real loader refuses a mismatch (the org layer changed and the repo did not re-pin it).
digest = "sha256:<pinned at adoption>"

[sources]
# The loader reads each file's `## Policies` section; an entry's id becomes a rule id.
adrs = [
    "docs/design/repo-invariants-policies-adr.md",
    "docs/design/config-change-policies-adr.md",
]

[keys.repo-policy]
cmd = "just attest-repo-policy"
# Measured on the factory 2026-12-22 (spike Evidence E5): 44 s wall at 4 workers, 61 s at 2;
# about 10 s of each run is fixed overhead (fence, collection, workers), not tests.
budget_seconds = 90
workers = 4
# Union of the deterministic rules' scopes; the key runs every test below when any matches.
selectors = ["src/**", "tests/**", "scripts/**", "pyproject.toml", "uv.lock", "justfile"]
tests = [
    "tests/test_private_path_policy.py",
    "tests/test_private_paths.py",
    "tests/test_process_harness_policy.py",
    "tests/test_bd_invocation_seam.py",
    "tests/test_py311_dataclass_defaults.py",
    "tests/test_capability_guard_boundary.py",
    "tests/test_epoch_fence_claim_currentness.py",
    "tests/test_source_compiles_clean.py",
    "tests/test_fleet_reader_guard.py",
    "tests/test_config_partition.py",
    "tests/unit/modules/config/test_schema_artifacts.py",
    "tests/test_data_read_guard.py",
    "tests/test_check_data_read_anchors.py",
]

[probe]
key = "stateful"
cmd = "just stateful-probe"
tests = ["tests/test_*.py", "tests/**/test_*.py"]
exclude = ["tests/fixtures/**"]

# ---------------------------------------------------------------------------------------------
# Repo classes: the org classes bound to this tree, plus repo-only classes.
# ---------------------------------------------------------------------------------------------

[[class]]
id = "new-test"
status = ["A"]
paths = ["tests/test_*.py", "tests/**/test_*.py"]

[[class]]
id = "modified-test"
status = ["M"]
paths = ["tests/test_*.py", "tests/**/test_*.py"]

[[class]]
id = "new-config-key"
status = ["A", "M"]
paths = [
    "src/beadhive/modules/config/contracts.py",
    "src/beadhive/schemas/contracts/*/artifacts/config-v1.schema.json",
]
# Optional content refinement for judgment items only: the leaves of the config schema at head
# minus those at base (the floor test's own fold). The gate never depends on it.
detector = "config-schema-leaves"

[[class]]
id = "validator-or-trust-file"
status = ["A", "M", "D", "R"]
# Every entry of VALIDATOR_TOOLING_PATHS (src/beadhive/modules/work/domain/validator_digest.py at
# 37ae810a7), package __init__ files included, plus every workflow (the verdict workflow file is
# added to the set at run time). Each entry is hashed into the validator digest, so a change to
# any of them, a 73-byte __init__.py included, is a validator change that TRU-draft-2 must see.
# A real loader derives this list from validator_paths() instead of copying it, so it cannot drift.
paths = [
    ".github/actions/validate-setup/**",
    ".github/workflows/*.yml",
    "scripts/install_toolchain.py",
    "scripts/isolation-profiles.toml",
    "scripts/isolation.py",
    "scripts/toolchain.toml",
    "scripts/validate_leg_seed.py",
    "scripts/validate_runner.py",
    "scripts/validate_seed.py",
    "scripts/validate_shard_plugin.py",
    "src/beadhive/__init__.py",
    "src/beadhive/bootstrap/__init__.py",
    "src/beadhive/bootstrap/remote_attestation_writer.py",
    "src/beadhive/bootstrap/remote_validation.py",
    "src/beadhive/modules/__init__.py",
    "src/beadhive/modules/work/__init__.py",
    "src/beadhive/modules/work/application/__init__.py",
    "src/beadhive/modules/work/application/validator_digest.py",
    "src/beadhive/modules/work/domain/__init__.py",
    "src/beadhive/modules/work/domain/advisory_verdict.py",
    "src/beadhive/modules/work/domain/remote_attestation.py",
    "src/beadhive/modules/work/domain/remote_validation.py",
    "src/beadhive/modules/work/domain/validator_digest.py",
]

[[class]]
id = "wire-or-contract"
status = ["A", "M", "D", "R"]
paths = [
    "docs/schemas/wire/**",
    "src/beadhive/schemas/contracts/**",
    "src/beadhive/kernel/plugins/versions.py",
]

[[class]]
id = "product-source"
status = ["A", "M"]
paths = ["src/beadhive/*.py"]

# `deleted-or-moved` is the org class, used unchanged: its `**` already covers every path, so
# there is nothing for this layer to widen. The repo layer only adds a rule on it (INT-draft-2).

# ---------------------------------------------------------------------------------------------
# Rules. Worked examples for each change type the spike asks about. `phase` is the earliest
# phase the enforcement runs at under the proposed profiles.
# ---------------------------------------------------------------------------------------------

# (1) New config key.
[[rule]]
id = "CFG-1"
source = "adr"
on = ["new-config-key"]
enforce = "repo-policy"
tests = ["tests/test_fleet_reader_guard.py"]
phase = "check"

[[rule]]
id = "CFG-5"
source = "adr"
on = ["new-config-key"]
enforce = "repo-policy"
tests = ["tests/test_config_partition.py"]
phase = "check"

[[rule]]
id = "CFG-3"
source = "adr"
on = ["new-config-key"]
enforce = "attest"
phase = "review"

# (2) New or modified test.
[[rule]]
id = "INV-1"
source = "adr"
on = ["new-test", "modified-test"]
enforce = "probe"
phase = "check"
note = "The guard is a runtime hook, so the rule is enforced by running the change's own modules under it."

# (3) Validator or trust file. Draft until bh-s6la5f writes the TRU ADR.
[[rule]]
id = "TRU-draft-1"
source = "registry"
level = "MUST"
statement = "MUST: the validator path set covers the verdict writer's import closure and every file the runner loads."
on = ["validator-or-trust-file"]
enforce = "repo-policy"
tests = ["tests/test_validator_digest.py"]
phase = "check"
evidence = "bh-envkyx"

[[rule]]
id = "TRU-draft-2"
source = "registry"
level = "MUST"
statement = "MUST: a change to a validator file ships with a release-ordering plan and the new validator digest handed to the operator before main depends on it."
on = ["validator-or-trust-file"]
enforce = "attest"
phase = "review"
evidence = "none"
note = "Every such change alters the digest that accept mode allow-lists (validator_digest.py docstring)."

# (4) Deleted or moved file.
[[rule]]
id = "INT-draft-2"
source = "registry"
level = "MUST"
statement = "MUST: every path an in-tree manifest names exists at the tree, so a deleted or moved file cannot leave a silent hole in a selection."
on = ["deleted-or-moved"]
enforce = "precheck"
phase = "check"
evidence = "bh-v8umvw"
note = "Proposed check. Today the probe drops a missing manifest test silently; the anchor allow-list and PACKAGE_TESTS already fail on stale entries."

# (5) Wire or contract change.
[[rule]]
id = "INT-draft-3"
source = "registry"
level = "MUST"
statement = "MUST: publishing a wire release moves PLUGIN_WIRE_RELEASE and the plugin conformance fixtures in the same change."
on = ["wire-or-contract"]
enforce = "repo-policy"
tests = ["tests/test_plugin_process_host.py::test_the_host_speaks_the_latest_published_wire_release"]
phase = "check"
evidence = "bh-eetg8k.4"
note = "Ratchet candidate: a root-composition test today, and its module reads the checkout at import with no declaration (Evidence E6), so it needs a marker before the key can run it."

# (6) Product source literal.
[[rule]]
id = "INV-2"
source = "adr"
on = ["product-source"]
enforce = "repo-policy"
tests = ["tests/test_private_path_policy.py"]
phase = "check"
```
