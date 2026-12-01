# bh-jq2d7v prototype — a language-neutral plugin boundary

Evidence for [`docs/spikes/bh-jq2d7v-plugin-boundary.md`](../../bh-jq2d7v-plugin-boundary.md).
Spike code only: nothing here is imported by `src/`, the gate or the release.

| File | What it is |
|---|---|
| `protocol/bh-plugin-v1.schema.json` | Draft message shapes of `bh-plugin/1` (JSON-RPC 2.0, NDJSON on stdio). Not a published wire artifact. |
| `bhplugin_sdk.py` | Plugin-side runtime a Python plugin would import (stdlib only, no `beadhive` import). |
| `slots.py` | Hand-written codecs for `worktree.manager@1` and the typed-error mapping (generated from schemas in the proposal). |
| `plugin_worktree_native.py` | Plugin serving the real `NativeGitWorktreeManager` (capability slot) plus one lifecycle subscription. |
| `plugin_beadlog_readers.py` | Plugin serving the real `beadlog.readers` entry points (`docs`, `git`, `planning`). |
| `manifests/*.json` | `plugin-manifest-v1` documents for the two plugins. |
| `host_py.py` | Python host (the M1–M4 shape): a `ManifestSource` for installed plugins, the connection, and port proxies. |
| `bench_py.py` | Parity checks and latency from the Python host. |
| `rust/host-stdio/**.md` | Rust host (the end-state shape) and a Rust echo plugin. Stored as `.md`. |
| `rust/host-wasm/**.md` | Option (b): a wasmtime 51 component host and the WIT world. Stored as `.md`. |
| `wasm_guest/app.py` | Option (b) guest: the same port code compiled to a component with componentize-py. |
| `materialize.py` | Writes the `.md`-wrapped Rust/WIT sources out as buildable projects. |
| `results/*.json` | The measured runs the spike doc quotes. |

## Reproduce

```sh
# Python host (repo venv; scratch git repos go under $TMPDIR)
.venv/bin/python docs/spikes/scripts/bh-jq2d7v/bench_py.py --out /tmp/python-host.json

# Rust hosts: keep target/ outside the repo, cargo at -j 4
python3 docs/spikes/scripts/bh-jq2d7v/materialize.py "$TMPDIR/jq"
CARGO_TARGET_DIR="$TMPDIR/jq/target" cargo build --release -j 4 \
  --manifest-path "$TMPDIR/jq/host-stdio/Cargo.toml"
"$TMPDIR/jq/target/release/bhplug-host" bench /tmp/rust-host.json \
  "$PWD/.venv/bin/python" "$PWD/docs/spikes/scripts/bh-jq2d7v" "$PWD"

# Option (b): componentize-py 0.25.1 in its own venv, then the wasmtime host
componentize-py -d "$TMPDIR/jq/host-wasm/wit" -w plugin componentize app -o /tmp/plugin.wasm \
  -p docs/spikes/scripts/bh-jq2d7v/wasm_guest -p packages/beadlog-sources/src \
  -p packages/beadlog/src -p packages/beadhive-worktrees/src -p packages/beadhive-plugins/src
CARGO_TARGET_DIR="$TMPDIR/jq/target" cargo build --release -j 4 \
  --manifest-path "$TMPDIR/jq/host-wasm/Cargo.toml"
"$TMPDIR/jq/target/release/bhplug-wasm-host" /tmp/plugin.wasm "$PWD" /tmp/wasm-host.json
```

Delete `$TMPDIR/jq/target` afterwards (the wasmtime build is about 1.2 GB).
