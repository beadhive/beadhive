//! The per-invocation fallback counter, through the built shim (bh-fveysw; Rust ADR
//! Decision 9, rule 5).
//!
//! Every run uses a planted `BH_HOME` in a scratch directory and a payload that cannot be
//! reached (`BH_SHIM_DEV_CHECKOUT` names a directory that does not exist), so a delegated
//! invocation ends in the shim's own payload-unavailable refusal after the counter ran.
//! Nothing here touches a real home or config.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};

fn scratch(name: &str) -> PathBuf {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!(
        "counter-{name}-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn bh(root: &Path, args: &[&str], env: &[(&str, &str)]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_bh"))
        .args(args)
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("HOME", root)
        .env("BH_HOME", root.join("home"))
        .env("BH_SHIM_DEV_CHECKOUT", root.join("no-payload"))
        .envs(env.iter().copied())
        .current_dir(root)
        .stdin(Stdio::null())
        .output()
        .unwrap()
}

/// The log's lines as `(kind, operation, reason)`.
fn log(root: &Path) -> Vec<(String, String, String)> {
    let text = fs::read_to_string(root.join("home/native/invocations.log")).unwrap_or_default();
    text.lines()
        .map(|line| {
            let f: Vec<&str> = line.split('\t').collect();
            let [version, secs, kind, op, reason] = f[..] else {
                panic!("not five fields: {line}");
            };
            assert_eq!(version, "1", "{line}");
            assert!(secs.parse::<u64>().is_ok(), "{line}");
            (kind.into(), op.into(), reason.into())
        })
        .collect()
}

const ON: (&str, &str) = ("BH_NATIVE_COUNTER", "1");

#[test]
fn records_native_delegated_unrecognised_and_forced_python_per_operation() {
    let root = scratch("records");
    assert_eq!(bh(&root, &["--version"], &[ON]).status.code(), Some(0));
    bh(&root, &["work", "claim", "b-1"], &[ON]);
    bh(&root, &["frobnicate"], &[ON]);
    bh(&root, &["config", "get", "k", "--help"], &[ON]);
    bh(&root, &["config", "get", "k"], &[ON, ("BH_NATIVE", "0")]);
    let rows = log(&root);
    let row = |k: &str, o: &str, r: &str| (k.to_string(), o.to_string(), r.to_string());
    assert_eq!(
        rows,
        vec![
            row("native", "--version", "-"),
            row("delegated", "work.claim", "not_native-owned"),
            row("delegated", "unrecognised", "not_a_command_of_the_tree"),
            row("delegated", "help", "a_help_token"),
            row(
                "delegated",
                "config.get",
                "BH_NATIVE_forces_the_Python_payload"
            ),
        ]
    );
    let _ = fs::remove_dir_all(root);
}

#[test]
fn a_native_operation_that_answers_is_counted_native() {
    let root = scratch("native-op");
    fs::create_dir_all(root.join("home")).unwrap();
    fs::write(
        root.join("home/config.yaml"),
        "schema_version: 1\nproviders: [github]\nwork:\n  max_commits: 4\n",
    )
    .unwrap();
    bh(&root, &["config", "get", "work.max_commits"], &[ON]);
    let rows = log(&root);
    let [(kind, op, _)] = rows.as_slice() else {
        panic!("want one record: {rows:?}");
    };
    assert_eq!((kind.as_str(), op.as_str()), ("native", "config.get"));
    let _ = fs::remove_dir_all(root);
}

#[test]
fn off_by_default_writes_nothing_and_creates_nothing() {
    let root = scratch("off");
    for env in [
        &[][..],
        &[("BH_NATIVE_COUNTER", "0")],
        &[("BH_NATIVE_COUNTER", "")],
    ] {
        bh(&root, &["--version"], env);
        bh(&root, &["work", "claim", "b-1"], env);
    }
    assert!(
        !root.join("home").exists(),
        "an off counter must not create BH_HOME"
    );
    let _ = fs::remove_dir_all(root);
}

#[test]
fn an_unwritable_log_never_changes_the_command() {
    for argv in [
        &["--version"][..],
        &["work", "claim", "b-1"],
        &["frobnicate"],
    ] {
        let plain = scratch("plain");
        let blocked = scratch("blocked");
        // `native` is a file, so the log's directory cannot be made.
        fs::create_dir_all(blocked.join("home")).unwrap();
        fs::write(blocked.join("home/native"), b"x").unwrap();
        let (a, b) = (bh(&plain, argv, &[]), bh(&blocked, argv, &[ON]));
        let norm = |o: &Output, root: &Path| {
            let text =
                |v: &[u8]| String::from_utf8_lossy(v).replace(root.to_str().unwrap(), "<root>");
            (o.status.code(), text(&o.stdout), text(&o.stderr))
        };
        assert_eq!(norm(&a, &plain), norm(&b, &blocked), "{argv:?}");
        assert_eq!(fs::read(blocked.join("home/native")).unwrap(), b"x");
        let _ = fs::remove_dir_all(plain);
        let _ = fs::remove_dir_all(blocked);
    }
}

#[test]
fn a_full_log_rotates_instead_of_growing_or_failing() {
    let root = scratch("rotate");
    let dir = root.join("home/native");
    fs::create_dir_all(&dir).unwrap();
    let big = vec![b'x'; usize::try_from(beadhive::native::counter::MAX_LOG_BYTES).unwrap()];
    fs::write(dir.join("invocations.log"), &big).unwrap();
    assert_eq!(bh(&root, &["--version"], &[ON]).status.code(), Some(0));
    assert_eq!(
        fs::read(dir.join("invocations.log.1")).unwrap().len(),
        big.len()
    );
    assert_eq!(log(&root).len(), 1);
    let _ = fs::remove_dir_all(root);
}
