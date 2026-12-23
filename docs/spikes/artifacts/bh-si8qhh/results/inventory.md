# Spike bh-si8qhh: finish-only-red inventory

Raw output, kept verbatim. Input: `bh bd list --all --created-after 2026-12-01 -n 0 --json`, read
2026-12-22 10:25 UTC (not committed). Dispositions are by hand (`inventory.py`, `CLASS`,
`EXCLUDED`, `ADDED`, `RECALL`).

```text
$ inventory.py beads.json
beads in the export: 2537
FILTER_1 candidates: 35

id | created | disposition | title
bh-vx6qni.7 | 2026-12-08 | excluded: product bug in the merge-bounce path, not a test red | fix(work): a non-writer merge bounce records review:changes-requested through the state po
bh-aeyuyi | 2026-12-08 | excluded: follow-up epic (multi-writer nits), not a red | chore(hive): multi-writer follow-ups (classifier flags, merge-test flake, runbook rollback
bh-n1eljb | 2026-12-10 | excluded: test-cleanup molecule, not a red | test(cleanup): apply the fault-proved test removals and refactors from the bh-4kmy0 audit
bh-5mmuvi.3 | 2026-12-13 | P5 | test(otel): isolate the instrument cache in the otel-off MCP resource test so a polluted w
bh-pzzydz | 2026-12-13 | P5 | fix(tests): make the nonancestor provenance mutation produce a distinct commit on fast run
bh-pzzydz.3 | 2026-12-13 | P3 | chore(config): regenerate the config-consumer ledger after the test_work.py line shift
bh-lzr6j6.3 | 2026-12-14 | P3 | chore(work): tighten the work show help line and re-pin the work help digest
bh-55z75u.3 | 2026-12-14 | P1 | fix(validation): make the uv reclaim safe under concurrent uv users and on CI, and fix the
bh-55z75u.4 | 2026-12-14 | P3 | chore(config): absorb main into the disk guard and reconcile the config-store binding base
bh-6l46wa.6 | 2026-12-14 | P1 (10 errors) + P2 (1 FAILED import invariant) | fix(validation): lazy-import the routed path so selective validation imports no backend, a
bh-3rag90.6 | 2026-12-15 | P1 | fix(tests): release-smoke offline tests run the script from a scratch copy so the data-rea
bh-35ncov | 2026-12-15 | P5 | fix(tests): finish-exact land tests must not depend on two commits landing in different se
bh-eetg8k.4 | 2026-12-15 | P3 | fix(wire): complete the wire 2.46.0 release bump — PLUGIN_WIRE_RELEASE and plugin conforma
bh-iakig3 | 2026-12-16 | excluded: remote-routing bug (dispatches stranded), not a test red | fix(validation): remote routing is silently dead — never-observed dispatches strand the ro
bh-923n9y | 2026-12-16 | excluded: epic: remote light-key routing bug at finish; its test red is bh-923n9y.3 | fix(validation): light keys on gh-actions — docs returns 'no JUnit counts' (exit 75) and u
bh-923n9y.3 | 2026-12-16 | P1 | fix(tests): the non-pytest drift test declares reads_repo for its just spawn, so the state
bh-h41aek | 2026-12-16 | excluded: remote-routing bug (unobserved run abandoned), not a test red | fix(validation): a dispatched gh-actions run that GitHub does not show yet is re-read, not
bh-h4a82k.12 | 2026-12-16 | P4 | fix(tests): register the read-wake test under beadhive-beads-client in PACKAGE_TESTS, so r
bh-bky7w9.3 | 2026-12-16 | P4 | fix(tests): register the recipe-signal test under beadhive-validation-broker in PACKAGE_TE
bh-n7wvrn | 2026-12-16 | excluded: gate-fix epic; its two reds are bh-bky7w9.3 and bh-h4a82k.12 (P4) | fix(validation): a new root test that imports a workspace package fails the bead's own che
bh-p7xc2c | 2026-12-17 | P6 | fix(tests): two integration tests broken by bh-h4a82k fail the release B attest
bh-p7xc2c.3 | 2026-12-17 | P3 | fix(tests): the report-store kit pins 40 contract cases after the clear_state case
bh-lo4cy0.4 | 2026-12-17 | P6 | fix(build): the uv-download rust leaves keep throwaway workspaces working, and INSTALL.md 
bh-h8ysky.4 | 2026-12-17 | P3 | test(release): the bump-recipe pin follows the BH_VALIDATION_RELEASE export
bh-or9z8t.5 | 2026-12-19 | P1 | fix(test): declare the spawned channel-toolchain script read as ** for the data-read guard
bh-zs258m.3 | 2026-12-20 | P2 | fix(validation): own the cache_locality _main_checkout .git read in the private-path polic
bh-4xir9s.3 | 2026-12-20 | P2 | fix(config): classify hq.sync keys, add reader floors and private-path exceptions for the 
bh-7qo3ir.3 | 2026-12-20 | P1 | fix(validation): rust-leg tests declare every file their just subprocess reads (data-read 
bh-glo8e3.6 | 2026-12-20 | P2 (root-composition test, ratchet candidate) | fix(beads): replica pull results carry no raw bd argv literal (bd-cli boundary test)
bh-zy8cwr | 2026-12-21 | P5 | fix(tests): timing sweep 2 — two load-sensitive tests that failed a finish under host load
bh-rcpr76.5 | 2026-12-21 | P2 | fix(tests): exempt uv cache lock probe in the private-path policy for bh-rcpr76 (stateful 
bh-ecvn5w.5 | 2026-12-22 | P1 | fix(tests): declare the repo read in test_recover_apply_ends_the_lane
bh-qxzifj.4 | 2026-12-22 | P2 | fix(validation): fleet reader floor for work.gate.stateful_probe keys
bh-0c2k1i.5 | 2026-12-22 | P1 | fix(tests): declare the checkout reads of the sccache-pin and rust-check-subset tests for 
bh-pshboe | 2026-12-22 | excluded: gate-correctness epic; its red is bh-0c2k1i.5 | fix(validation): gate correctness: the stateful probe never passes silently, tests/contrac

added by hand (finish-only reds FILTER_1 misses):
bh-jur4jg.4 | 2026-12-21 | P1 placement; not INV-1: a guard false positive and a Hypothesis read | E1 incident; its description names the stateful-native run, not finish
bh-00n4zk.4 | 2026-12-22 | P1 | E1 incident; its description does not match the filter's wording

FILTER_1: 35 rows = 27 finish-only reds + 8 excluded; + 2 added by hand = 29 finish-only reds
by class: P1 10, P2 5, P3 6, P4 2, P5 4, P6 2

recall check: FILTER_2 rows outside FILTER_1: 10 (not in the counts)
bh-gr6s3g | 2026-12-14 | not a red: a finish message wording change | fix(work): report a never-pushed container tip at finish as info, not a warning
bh-og176l | 2026-12-14 | not a red: timeouts for the advisory lane | fix(work): bound every git and gh call in the advisory lane with a timeout
bh-2f0ww3.3 | 2026-12-14 | P1 (provisional): guard teardown error at a merge-result probe; whether the change touched the test is not checked | fix(tests): declare the justfile read in test_not_applicable_keys_are_the_documented_unfen
bh-rlgnua.3 | 2026-12-14 | P5 (provisional): fixed subprocess timeout on a loaded runner | fix(tests): make the frame-bridge live harness seed step deterministic instead of a fixed 
bh-semkfu.3 | 2026-12-14 | P2 (provisional): tests/test_bd_cli_boundary.py at a merge-result probe, the same root-composition test as bh-glo8e3.6 | fix(beads): the wedged-lock process-name check trips the bd argv boundary test (state_push
bh-df0ni0.4 | 2026-12-15 | P5 (provisional): a test leaks its cwd to later tests in the worker | fix(tests): stop the cwd leak that makes test_not_applicable_keys_are_the_documented_unfen
bh-df0ni0.5 | 2026-12-15 | not a red: a main-to-container merge conflict | chore(merge): resolve the main→container conflicts for bh-df0ni0 (finish-exact vs sharding
bh-h8ysky.3 | 2026-12-17 | P3 (provisional): config structural metrics stale (generated evidence) | chore(evidence): regenerate the config module structural metrics after the routing lookup-
bh-xgwbkw.3 | 2026-12-21 | P3 (provisional): config dependency ledger stale after a container refresh | chore(config): regenerate the config dependency ledger after the container refresh (finish
bh-00n4zk.4 | 2026-12-22 | already counted (added by hand) | fix(tests): declare the checkout read of the spawned leg-seed CLI in the data-read guard
```
