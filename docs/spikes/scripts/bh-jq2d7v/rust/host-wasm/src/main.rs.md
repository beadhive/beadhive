# `rust/host-wasm/src/main.rs` (bh-jq2d7v spike source)

Option (b) measured: a Rust host embedding wasmtime 51 (component model, WASI preview 2) loads
the componentize-py guest built from `wasm_guest/app.py` and reports compile, cached-load,
instantiate and per-call costs, then runs the three experiments (spawn a subprocess, create a
worktree with the real native manager, read docs with the real docs reader) with the repository
preopened read-only at `/repo`. Usage: `bhplug-wasm-host <plugin.wasm> <repo dir> <out.json>`.

```rust
use std::hint::black_box;
use std::path::Path;
use std::time::Instant;

use serde_json::{json, Value};
use wasmtime::component::{bindgen, Component, Linker, ResourceTable};
use wasmtime::{Engine, Store};
use wasmtime_wasi::{FsPerms, WasiCtx, WasiCtxBuilder, WasiCtxView, WasiView};

bindgen!({ world: "plugin", path: "wit" });

struct State {
    ctx: WasiCtx,
    table: ResourceTable,
}

impl WasiView for State {
    fn ctx(&mut self) -> WasiCtxView<'_> {
        WasiCtxView { ctx: &mut self.ctx, table: &mut self.table }
    }
}

fn store(engine: &Engine, repo: &Path) -> wasmtime::Result<Store<State>> {
    let mut b = WasiCtxBuilder::new();
    b.inherit_stderr();
    b.preopened_dir(repo, "/repo", FsPerms::ReadOnly)?;
    Ok(Store::new(engine, State { ctx: b.build(), table: ResourceTable::new() }))
}

fn stats(mut ns: Vec<u128>) -> Value {
    ns.sort_unstable();
    let pct = |q: f64| -> f64 {
        let i = ((q * (ns.len() - 1) as f64).round() as usize).min(ns.len() - 1);
        ns.get(i).map_or(0.0, |v| (*v as f64) / 1e6)
    };
    json!({"n": ns.len(), "p50_ms": pct(0.5), "p95_ms": pct(0.95), "min_ms": pct(0.0)})
}

fn req(method: &str, params: Value) -> String {
    json!({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).to_string()
}

fn main() -> wasmtime::Result<()> {
    let args: Vec<String> = std::env::args().collect();
    let (wasm, repo, out) = match args.as_slice() {
        [_, w, r, o] => (Path::new(w), Path::new(r), Path::new(o)),
        _ => return Err(wasmtime::Error::msg("usage: bhplug-wasm-host <plugin.wasm> <repo> <out.json>")),
    };
    let mut result = serde_json::Map::new();
    result.insert("component_bytes".into(), json!(std::fs::metadata(wasm)?.len()));
    let engine = Engine::default();

    // Cold: Cranelift compiles the component (what a first run without a cache pays).
    let t = Instant::now();
    let component = Component::from_file(&engine, wasm)?;
    result.insert("compile_cold_ms".into(), json!(t.elapsed().as_secs_f64() * 1e3));
    let bytes = component.serialize()?;
    result.insert("precompiled_bytes".into(), json!(bytes.len()));

    // Warm: load the precompiled artifact (what every later run pays with a cache).
    let mut v = Vec::new();
    for _ in 0..10 {
        let t = Instant::now();
        // SAFETY: the bytes were produced by `serialize` on this engine in this process.
        let c = unsafe { Component::deserialize(&engine, &bytes)? };
        v.push(t.elapsed().as_nanos());
        black_box(c);
    }
    result.insert("load_precompiled".into(), stats(v));

    let mut linker = Linker::<State>::new(&engine);
    wasmtime_wasi::p2::add_to_linker_sync(&mut linker)?;
    let pre = PluginPre::new(linker.instantiate_pre(&component)?)?;

    // Instantiate: a fresh store + instance per plugin start (the WASM analogue of a spawn).
    let mut v = Vec::new();
    for _ in 0..30 {
        let t = Instant::now();
        let mut s = store(&engine, repo)?;
        let p = pre.instantiate(&mut s)?;
        black_box(p.bh_plugin_port().call_call(&mut s, &req("ping", json!({})))?);
        v.push(t.elapsed().as_nanos());
    }
    result.insert("instantiate_and_first_call".into(), stats(v));

    // Per-call round trip, same JSON-RPC text as the stdio protocol.
    let mut s = store(&engine, repo)?;
    let p = pre.instantiate(&mut s)?;
    let port = p.bh_plugin_port();
    for (size, params, n) in [
        ("empty", json!({}), 5000usize),
        ("64KiB", json!({"blob": "x".repeat(65536)}), 500),
    ] {
        let text = req("ping", params);
        let mut v = Vec::with_capacity(n);
        for _ in 0..n {
            let t = Instant::now();
            black_box(port.call_call(&mut s, &text)?);
            v.push(t.elapsed().as_nanos());
        }
        result.insert(format!("call_ping_{size}"), stats(v));
    }

    // Experiments: what today's plugin code does when its effects run inside WASI.
    for (label, method, params) in [
        ("subprocess", "experiment/subprocess", json!({})),
        ("worktree_create", "experiment/worktree-create", json!({})),
        ("docs_read_first_add", "experiment/docs-read", json!({"root": "/repo", "options": {"namespaces": "bh,hq"}})),
        ("docs_read_no_git", "experiment/docs-read", json!({"root": "/repo", "options": {"namespaces": "bh,hq", "first_add": "false"}})),
    ] {
        let mut s = store(&engine, repo)?;
        let p = pre.instantiate(&mut s)?;
        let t = Instant::now();
        let reply: Value = serde_json::from_str(&p.bh_plugin_port().call_call(&mut s, &req(method, params))?)?;
        let ms = t.elapsed().as_secs_f64() * 1e3;
        result.insert(format!("experiment_{label}"), json!({"ms": ms, "reply": reply["result"]}));
    }

    let text = serde_json::to_string_pretty(&Value::Object(result))?;
    std::fs::write(out, format!("{text}\n"))?;
    println!("{text}");
    Ok(())
}
```
