# `rust/host-stdio/src/main.rs` (bh-jq2d7v spike source)

The end-state shape: a Rust bh hosting out-of-process plugins over bh-plugin/1 (JSON-RPC 2.0,
NDJSON on stdio). One binary, three modes:

- `bhplug-host bench <out.json> <python> <scripts dir> <repo>`: every measurement the doc's
  Rust-host table reports (spawn + initialize, ping, a real `worktree.manager@1` create/remove
  cycle against the Python plugin, the `docs` and `git` beadlog readers streamed and parsed, the
  same git effects run directly from Rust, and a compiled-in trait call);
- `bhplug-host serve-echo <manifest>`: a Rust plugin that answers `initialize`, `ping` and
  `shutdown` — the transport floor with no Python on either side;
- `bhplug-host spawn-only`: exits at once (the bare process-spawn floor).

```rust
use std::error::Error;
use std::hint::black_box;
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::time::Instant;

use serde_json::{json, Value};
use sha2::{Digest, Sha256};

type Res<T> = Result<T, Box<dyn Error>>;

const PROTOCOL: &str = "bh-plugin/1";

struct Plugin {
    child: Child,
    tx: BufWriter<ChildStdin>,
    rx: BufReader<ChildStdout>,
    next: u64,
    line: String,
}

impl Plugin {
    fn spawn(argv: &[String], manifest: &Path) -> Res<(Self, Value)> {
        let (prog, args) = argv.split_first().ok_or("empty argv")?;
        let mut child = Command::new(prog)
            .args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let tx = BufWriter::new(child.stdin.take().ok_or("no stdin")?);
        let rx = BufReader::new(child.stdout.take().ok_or("no stdout")?);
        let mut plugin = Plugin { child, tx, rx, next: 0, line: String::new() };
        let bytes = std::fs::read(manifest)?;
        let parsed: Value = serde_json::from_slice(&bytes)?;
        let init = plugin.request(
            "initialize",
            json!({
                "protocol": PROTOCOL,
                "host": {"beadhive": "0.42.5", "plugin_kernel": "1.0.0", "wire_release": "2.38.0"},
                "plugin_id": parsed["plugin_id"],
                "config": {}
            }),
            &mut |_| {},
        )?;
        let digest = hex(&Sha256::digest(&bytes));
        if init["manifest_sha256"] != Value::String(digest) {
            return Err("manifest digest mismatch".into());
        }
        Ok((plugin, init))
    }

    fn request(&mut self, method: &str, params: Value, on_items: &mut dyn FnMut(Value)) -> Res<Value> {
        self.next += 1;
        let id = self.next;
        let msg = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params});
        serde_json::to_writer(&mut self.tx, &msg)?;
        self.tx.write_all(b"\n")?;
        self.tx.flush()?;
        loop {
            self.line.clear();
            if self.rx.read_line(&mut self.line)? == 0 {
                return Err(format!("plugin exited during {method}").into());
            }
            let mut reply: Value = serde_json::from_str(&self.line)?;
            match reply.get("id") {
                None => {
                    if reply["method"] == "reader/items" {
                        on_items(reply["params"]["items"].take());
                    }
                }
                Some(rid) if rid == &json!(id) => {
                    if let Some(err) = reply.get("error") {
                        return Err(format!("plugin error: {err}").into());
                    }
                    return Ok(reply["result"].take());
                }
                Some(other) => return Err(format!("out-of-order reply {other}").into()),
            }
        }
    }

    fn close(mut self) -> Res<i32> {
        let _ = self.request("shutdown", json!({}), &mut |_| {});
        drop(self.tx);
        Ok(self.child.wait()?.code().unwrap_or(-1))
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn stats(mut ns: Vec<u128>) -> Value {
    ns.sort_unstable();
    let pct = |q: f64| -> f64 {
        let i = ((q * (ns.len() - 1) as f64).round() as usize).min(ns.len() - 1);
        ns.get(i).map_or(0.0, |v| (*v as f64) / 1e6)
    };
    json!({"n": ns.len(), "p50_ms": pct(0.5), "p95_ms": pct(0.95), "min_ms": pct(0.0)})
}

fn git(args: &[&str]) -> Res<()> {
    let st = Command::new("git").args(args).stdout(Stdio::null()).stderr(Stdio::null()).status()?;
    if st.success() { Ok(()) } else { Err(format!("git {args:?} failed").into()) }
}

// -- (c) compiled-in: a trait object call with the same JSON value in and out --------------------

trait Port {
    fn ping(&self, v: &Value) -> Value;
}
struct Native;
impl Port for Native {
    fn ping(&self, v: &Value) -> Value {
        v.clone()
    }
}

fn bench(out: &Path, python: &str, scripts: &Path, repo: &Path) -> Res<()> {
    let me = std::env::current_exe()?;
    let manifests = scripts.join("manifests");
    let wt_manifest = manifests.join("spike-worktree-native.json");
    let rd_manifest = manifests.join("spike-beadlog-readers.json");
    let py = |script: &str| vec![python.to_string(), scripts.join(script).display().to_string()];
    let echo = vec![me.display().to_string(), "serve-echo".into(), wt_manifest.display().to_string()];
    let n_spawn = 30;
    let mut result = serde_json::Map::new();

    // Spawn floors and spawn + initialize.
    let mut v = Vec::new();
    for _ in 0..n_spawn {
        let t = Instant::now();
        Command::new(&me).arg("spawn-only").status()?;
        v.push(t.elapsed().as_nanos());
    }
    result.insert("spawn_bare_rust_process".into(), stats(v));
    for (label, argv, manifest) in [
        ("spawn_initialize_rust_echo_plugin", echo.clone(), &wt_manifest),
        ("spawn_initialize_py_worktree_plugin", py("plugin_worktree_native.py"), &wt_manifest),
        ("spawn_initialize_py_readers_plugin", py("plugin_beadlog_readers.py"), &rd_manifest),
    ] {
        let mut v = Vec::new();
        for _ in 0..n_spawn {
            let t = Instant::now();
            let (p, _) = Plugin::spawn(&argv, manifest)?;
            v.push(t.elapsed().as_nanos());
            p.close()?;
        }
        result.insert(label.into(), stats(v));
    }

    // Ping RTT: Rust host to a Rust plugin, and to the Python plugin; empty and 64 KiB.
    let blob = json!({"blob": "x".repeat(65536)});
    for (label, argv) in [("rust_echo", echo.clone()), ("py_plugin", py("plugin_worktree_native.py"))] {
        let (mut p, _) = Plugin::spawn(&argv, &wt_manifest)?;
        for (size, params, n) in [("empty", json!({}), 5000), ("64KiB", blob.clone(), 500)] {
            let mut v = Vec::with_capacity(n);
            for _ in 0..n {
                let t = Instant::now();
                black_box(p.request("ping", params.clone(), &mut |_| {})?);
                v.push(t.elapsed().as_nanos());
            }
            result.insert(format!("ping_{size}_{label}"), stats(v));
        }
        p.close()?;
    }

    // (c) compiled-in call.
    let port: Box<dyn Port> = Box::new(Native);
    for (size, params) in [("empty", json!({})), ("64KiB", blob.clone())] {
        let mut v = Vec::with_capacity(100_000);
        for _ in 0..100_000 {
            let t = Instant::now();
            black_box(port.ping(black_box(&params)));
            v.push(t.elapsed().as_nanos());
        }
        result.insert(format!("compiled_in_trait_call_{size}"), stats(v));
    }

    // worktree.manager@1 create + remove against the Python plugin vs the same git from Rust.
    let tmp = std::env::temp_dir().join(format!("bh-jq2d7v-rs-{}", std::process::id()));
    std::fs::create_dir_all(&tmp)?;
    let main = tmp.join("main");
    let main_s = main.display().to_string();
    git(&["init", "-q", "-b", "main", &main_s])?;
    git(&["-C", &main_s, "-c", "user.name=s", "-c", "user.email=s@x", "commit", "-q", "--allow-empty", "-m", "init"])?;
    let (mut p, _) = Plugin::spawn(&py("plugin_worktree_native.py"), &wt_manifest)?;
    let (mut local, mut remote) = (Vec::new(), Vec::new());
    for i in 0..100 {
        let path: PathBuf = tmp.join(format!("r-{i}"));
        let path_s = path.display().to_string();
        let t = Instant::now();
        let spec = json!({"main": main_s, "branch": format!("r-{i}"), "path": path_s, "base": "main", "identity": ""});
        let handle = p.request("capability/call", json!({"capability": "worktree.manager@1", "method": "create", "args": {"spec": spec}}), &mut |_| {})?;
        p.request("capability/call", json!({"capability": "worktree.manager@1", "method": "remove", "args": {"handle": handle["value"], "force": false}}), &mut |_| {})?;
        remote.push(t.elapsed().as_nanos());
        let lpath = tmp.join(format!("l-{i}")).display().to_string();
        let t = Instant::now();
        git(&["-C", &main_s, "worktree", "add", "-b", &format!("l-{i}"), &lpath, "main"])?;
        git(&["-C", &main_s, "worktree", "remove", &lpath])?;
        local.push(t.elapsed().as_nanos());
    }
    p.close()?;
    result.insert("worktree_cycle_compiled_in_git".into(), stats(local));
    result.insert("worktree_cycle_rust_host_py_plugin".into(), stats(remote));
    let _ = std::fs::remove_dir_all(&tmp);

    // Beadlog readers streamed from the Python plugin, parsed into serde_json values.
    let (mut p, _) = Plugin::spawn(&py("plugin_beadlog_readers.py"), &rd_manifest)?;
    for (reader, rounds) in [("docs", 7), ("git", 5)] {
        let mut v = Vec::new();
        let mut count = 0usize;
        for _ in 0..rounds {
            let mut items = 0usize;
            let t = Instant::now();
            p.request(
                "reader/read",
                json!({"reader": reader, "root": repo.display().to_string(), "options": {"namespaces": "bh,hq"}}),
                &mut |batch| items += batch.as_array().map_or(0, Vec::len),
            )?;
            v.push(t.elapsed().as_nanos());
            count = items;
        }
        result.insert(format!("reader_{reader}_rust_host_py_plugin"), stats(v));
        result.insert(format!("reader_{reader}_artifacts"), json!(count));
    }
    p.close()?;

    let text = serde_json::to_string_pretty(&Value::Object(result))?;
    std::fs::write(out, format!("{text}\n"))?;
    println!("{text}");
    Ok(())
}

fn serve_echo(manifest: &Path) -> Res<()> {
    let digest = hex(&Sha256::digest(std::fs::read(manifest)?));
    let stdin = std::io::stdin();
    let mut out = BufWriter::new(std::io::stdout().lock());
    for line in stdin.lock().lines() {
        let line = line?;
        if line.trim().is_empty() {
            continue;
        }
        let mut msg: Value = serde_json::from_str(&line)?;
        let id = msg["id"].take();
        let method = msg["method"].as_str().unwrap_or("").to_string();
        let result = match method.as_str() {
            "initialize" => json!({
                "protocol": PROTOCOL, "plugin_id": "spike-rust-echo", "plugin_version": "0.1.0",
                "manifest_sha256": digest, "serves": {"capabilities": [], "readers": [], "subscriptions": []}
            }),
            "ping" => msg["params"].take(),
            "shutdown" => Value::Null,
            other => {
                let reply = json!({"jsonrpc": "2.0", "id": id, "error": {"code": -32601, "message": other}});
                serde_json::to_writer(&mut out, &reply)?;
                out.write_all(b"\n")?;
                out.flush()?;
                continue;
            }
        };
        serde_json::to_writer(&mut out, &json!({"jsonrpc": "2.0", "id": id, "result": result}))?;
        out.write_all(b"\n")?;
        out.flush()?;
        if method == "shutdown" {
            break;
        }
    }
    Ok(())
}

fn main() -> Res<()> {
    let args: Vec<String> = std::env::args().collect();
    match args.get(1).map(String::as_str) {
        Some("spawn-only") => Ok(()),
        Some("serve-echo") => serve_echo(Path::new(args.get(2).ok_or("manifest")?)),
        Some("bench") if args.len() == 6 => {
            bench(Path::new(&args[2]), &args[3], Path::new(&args[4]), Path::new(&args[5]))
        }
        _ => Err("usage: bhplug-host bench <out.json> <python> <scripts dir> <repo> | serve-echo <manifest> | spawn-only".into()),
    }
}
```
