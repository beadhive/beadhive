# bh-62jgil: install matrix against the latest release

Epic bh-bwn2ka (install channels part 3). Workflow: `.github/workflows/install-matrix.yml`; logic:
`scripts/install_matrix.py`; local proof: `tests/test_install_matrix.py` (fake runner, all nine legs,
every failure path, the summary; `actionlint` clean).

## What a leg does

Three routes on three native targets (nine legs), all against one release tag (`workflow_dispatch`
`tag` input, empty = latest; `workflow_run` after `release` succeeds on a `v*` tag; and a push to
`validate/install-matrix/**` to rehearse a branch's copy before it is on the default branch).

| Route | Install |
|---|---|
| installer | `gh release download` of `beadhive-installer.sh`, `gh attestation verify --repo beadhive/beadhive`, then `sh beadhive-installer.sh` |
| brew | `brew install beadhive/tap/beadhive` |
| binstall | cargo-binstall v1.30.0 (sha256-pinned per target), then `cargo binstall --git https://github.com/beadhive/beadhive --tag <tag> --disable-strategies compile beadhive` |

Then, in a constructed environment with a scratch `HOME` (no runner env, no token): `version`
(`bh --version` equals the tag's version), `payload` (`bh config path`, the first run, installs the
exact-version payload with uv; the payload python must exist), `smoke` (`bh config init`,
`bh config validate`, then `bh hive ready` in a scratch git repo under the scratch workspace). A
fresh hive is reported "not ready for AGF" by design; the stage passes on that verdict naming the
scratch hive, with no crash. That needs the payload, the config schema and the hive probes, but no
credentials and no tracker. The job summary and a combined `install-matrix-summary` artifact carry
per-route, per-target results and per-stage timings; the report job is red unless all nine legs
report green.

## Real run

Run 50202738215 (<https://github.com/beadhive/beadhive/actions/runs/50202738215>) on validate ref
`validate/install-matrix/bh-62jgil` at 0d5582a54cea8ae490022c696e19ba6b17373eb4, installing the
latest release `v0.51.0`. Runners: `ubuntu-24.04`, `ubuntu-24.04-arm`, `macos-15`. Conclusion:
success, all nine legs green, no red legs.

| route | target | result | total s | install s | version s | payload s | smoke s |
|---|---|---|---|---|---|---|---|
| installer | x86_64-unknown-linux-gnu | pass | 14.0 | 5.9 | 0.0 | 4.0 | 4.1 |
| installer | aarch64-unknown-linux-gnu | pass | 17.4 | 6.7 | 0.0 | 5.0 | 5.7 |
| installer | aarch64-apple-darwin | pass | 19.1 | 5.3 | 0.0 | 8.2 | 5.6 |
| brew | x86_64-unknown-linux-gnu | pass | 22.7 | 13.1 | 0.0 | 4.6 | 5.0 |
| brew | aarch64-unknown-linux-gnu | pass | 25.5 | 15.6 | 0.0 | 4.1 | 5.8 |
| brew | aarch64-apple-darwin | pass | 25.6 | 9.8 | 0.0 | 8.8 | 7.0 |
| binstall | x86_64-unknown-linux-gnu | pass | 25.0 | 12.8 | 0.0 | 5.5 | 6.7 |
| binstall | aarch64-unknown-linux-gnu | pass | 18.6 | 7.2 | 0.0 | 5.4 | 6.0 |
| binstall | aarch64-apple-darwin | pass | 30.0 | 12.0 | 0.0 | 11.0 | 7.0 |

## Caveats, recorded honestly

- The `workflow_run` trigger and the `workflow_dispatch` path were not exercised by a real run:
  `workflow_dispatch` and `workflow_run` need the file on the default branch, and the grant allowed
  only a validate ref. Only the `push` rehearsal ran. First dispatch after this lands is the
  remaining real-run item.
- After a release, the Homebrew tap bump is dispatched by the last release job and lands in the tap
  repo later. Since bh-ge7tmv the workflow's `formula` job waits for it, and a brew leg that finds
  another version reports `formula-behind` or `formula-ahead`, never a pass (see
  [RELEASE-BUMP.md](../RELEASE-BUMP.md)).
- The smoke is `bh hive ready` on an un-onboarded scratch hive (verdict "not ready for AGF", exit 1)
  because a fully ready hive needs bd, dolt and credentials.
- Validator digest: unchanged. The new files are not in
  `VALIDATOR_TOOLING_PATHS` and the verdict workflow file (`validate-dispatch.yml`) is untouched.
- The validate ref was pruned after the run; no tags, releases, or other refs were pushed.
