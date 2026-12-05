# Spike `bh-y2pzwq` scripts: rust-anything 5.1.0 on bh

The evaluation is [`../../bh-y2pzwq-rust-anything-evaluation.md`](../../bh-y2pzwq-rust-anything-evaluation.md).
Everything these scripts produce goes under `work/` in this folder, which is never committed.
That covers the tool's sources and binary, `target/`, the bh environments, the fixture hive and
the raw recordings. `samples/` holds the small, fixture-only extracts that are committed.

Run from the worktree root. `FENCE` below is the scrubbed hermetic fence every bh and
rust-anything run used:

```sh
FENCE='env -i HOME=$HOME PATH=$HOME/.nix-profile/bin:/usr/bin:/bin LANG=C.UTF-8 scripts/hermetic.sh'
S=docs/spikes/scripts/bh-y2pzwq
```

1. **Get the pinned crate** into `work/` and check it. The `.crate` sha256 must be
   `ccb5582cbc33fefaaf383d2bf7dc64f2c27d2aa79d161b3e7bc216bbd68f2fdd`. Download
   `https://static.crates.io/crates/rust-anything/rust-anything-5.1.0.crate`, extract it into
   `work/tool-src/`, then run `cargo fetch --locked` there with `CARGO_HOME=work/cargo-home`.
   A download runs no third-party code.
2. **Build it fenced:** `python3 $S/build_fenced.py`. It prints the binary's sha256, which was
   `8791ed51…c7646` here.
3. **Get the bh environments:** `uv venv work/venvs/v0.42.x` and
   `uv pip install beadhive==0.42.x`, for 0.42.4 and 0.42.5. Then
   `echo venvs/v0.42.5 > work/original.txt`.
4. **Build the fixture hive:** `$FENCE python3 $S/fixture.py build`.
5. **Record and replay:** `$FENCE python3 $S/ra_eval.py record`, then `replay`. For the other
   builds, `BHY2_OTHER=venvs/v0.42.4` or `BHY2_OTHER=../../../../../.venv` with `replay-other`.
6. **Drift:** `BHY2_BASE=venvs/v0.42.4 BHY2_OTHER=venvs/v0.42.5`, then `record-drift` and
   `drift`.
7. **Front door:**
   1. `ra_eval.py front-door` writes a scratch copy, never this repository.
   2. Run `cargo fetch` in `work/front-door-scratch/rust/app`.
   3. Build it with `python3 $S/build_fenced.py front-door`.
   4. Replay it with `ra_eval.py replay-front-door`.
8. **Sandbox probes and traps:** `ra_eval.py sandbox`, `sandbox-db` and `record-traps`.
9. **Negative controls:** `$FENCE python3 $S/controls.py edit|edit-accept|canned|drop`.
10. **Pack the samples:** `python3 $S/pack_samples.py`. It reads files only.

Never run `rust-anything setup`: it rewrites global agent configs. `mcp` and `doctor` were not
run either.
