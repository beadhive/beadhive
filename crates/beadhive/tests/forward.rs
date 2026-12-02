//! The shim forwards argv, stdio and the exit code to the payload entry point chosen by
//! the invoked name. The payload here is a set of shell stubs, so the checks are
//! deterministic and need no Python. Unix only: the stubs are `sh` scripts and the links
//! are symlinks.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::fs;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::{PoisonError, RwLock};

const NAMES: [&str; 5] = [
    "bh",
    "bh-mcp",
    "bh-host-daemon",
    "beadlog",
    "beadhive-frame-bridge",
];

/// ETXTBSY guard. A child forked while another test thread holds a fixture open for
/// writing inherits that descriptor until its own exec, and exec'ing a file with a writer
/// fails with "Text file busy". Fixture writes take the write lock; every spawn takes the
/// read lock, so a fork can never overlap a write (spawns still run concurrently with
/// each other).
static FIXTURE_LOCK: RwLock<()> = RwLock::new(());

fn writing<T>(f: impl FnOnce() -> T) -> T {
    let _guard = FIXTURE_LOCK.write().unwrap_or_else(PoisonError::into_inner);
    f()
}

fn spawning<T>(f: impl FnOnce() -> T) -> T {
    let _guard = FIXTURE_LOCK.read().unwrap_or_else(PoisonError::into_inner);
    f()
}

fn scratch(name: &str) -> PathBuf {
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR"))
        .join(format!("forward-{name}-{}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

/// A payload directory of stubs that print who they are, their argv and stdin, write to
/// stderr and exit with the code in `STUB_EXIT` (default 0).
fn payload_dir(root: &Path) -> PathBuf {
    let dir = root.join("payload");
    fs::create_dir_all(&dir).unwrap();
    for name in NAMES {
        let script = dir.join(name);
        let body = format!(
            "#!/bin/sh\necho \"payload {name} $#\"\nfor a in \"$@\"; do echo \"arg:$a\"; done\n\
             read -r line; echo \"stdin:$line\"\necho \"err {name}\" >&2\nexit \"${{STUB_EXIT:-0}}\"\n"
        );
        writing(|| fs::write(&script, body)).unwrap();
        fs::set_permissions(&script, fs::Permissions::from_mode(0o755)).unwrap();
    }
    dir
}

/// A directory of links to the shim, one per entry-point name.
fn shim_dir(root: &Path) -> PathBuf {
    let dir = root.join("shim");
    fs::create_dir_all(&dir).unwrap();
    for name in NAMES {
        symlink(env!("CARGO_BIN_EXE_bh"), dir.join(name)).unwrap();
    }
    dir
}

fn run(shim: &Path, name: &str, args: &[&str], envs: &[(&str, &str)], stdin: &str) -> Output {
    use std::io::Write;
    let mut child = spawning(|| {
        Command::new(shim.join(name))
            .args(args)
            .env_remove("BH_PAYLOAD_BIN_DIR")
            .envs(envs.iter().copied())
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped())
            .spawn()
    })
    .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(stdin.as_bytes())
        .unwrap();
    child.wait_with_output().unwrap()
}

#[test]
fn every_name_forwards_argv_stdio_and_exit_code() {
    let root = scratch("names");
    let (payload, shim) = (payload_dir(&root), shim_dir(&root));
    for name in NAMES {
        let direct = spawning(|| {
            Command::new(payload.join(name))
                .args(["--flag", "two words", "-"])
                .env("STUB_EXIT", "3")
                .stdin(fs::File::open("/dev/null").unwrap())
                .output()
        })
        .unwrap();
        let via = run(
            &shim,
            name,
            &["--flag", "two words", "-"],
            &[
                ("BH_PAYLOAD_BIN_DIR", payload.to_str().unwrap()),
                ("STUB_EXIT", "3"),
            ],
            "",
        );
        assert_eq!(via.status.code(), Some(3), "{name}: exit code");
        assert_eq!(via.stdout, direct.stdout, "{name}: stdout");
        assert_eq!(via.stderr, direct.stderr, "{name}: stderr");
        assert!(String::from_utf8_lossy(&via.stdout).contains(&format!("payload {name} 3")));
    }
}

#[test]
fn stdin_reaches_the_payload() {
    let root = scratch("stdin");
    let (payload, shim) = (payload_dir(&root), shim_dir(&root));
    let out = run(
        &shim,
        "bh-mcp",
        &[],
        &[("BH_PAYLOAD_BIN_DIR", payload.to_str().unwrap())],
        "hello\n",
    );
    assert!(String::from_utf8_lossy(&out.stdout).contains("stdin:hello"));
}

#[test]
fn path_lookup_skips_the_shim_itself() {
    let root = scratch("path");
    let (payload, shim) = (payload_dir(&root), shim_dir(&root));
    // The shim directory comes FIRST on PATH, so a naive lookup would call the shim again.
    let path = format!("{}:{}", shim.display(), payload.display());
    let out = run(&shim, "bh", &["version"], &[("PATH", path.as_str())], "");
    assert_eq!(out.status.code(), Some(0));
    assert!(String::from_utf8_lossy(&out.stdout).starts_with("payload bh 1\n"));
}

#[test]
fn missing_payload_fails_with_a_clear_message() {
    let root = scratch("missing");
    let shim = shim_dir(&root);
    let out = run(
        &shim,
        "beadlog",
        &[],
        &[("PATH", shim.to_str().unwrap())],
        "",
    );
    assert_eq!(out.status.code(), Some(69));
    assert!(
        String::from_utf8_lossy(&out.stderr).contains("cannot find the Python payload's `beadlog`")
    );
}

#[test]
fn version_output_passes_the_preflight_parse() {
    // bh-preflight.sh: `bh --version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1` is the
    // payload version. The shim must not print anything of its own ahead of it.
    let root = scratch("version");
    let payload = root.join("payload");
    fs::create_dir_all(&payload).unwrap();
    let script = payload.join("bh");
    writing(|| fs::write(&script, "#!/bin/sh\necho 'bh 0.43.0'\n")).unwrap();
    fs::set_permissions(&script, fs::Permissions::from_mode(0o755)).unwrap();
    let shim = shim_dir(&root);
    let out = run(
        &shim,
        "bh",
        &["--version"],
        &[("BH_PAYLOAD_BIN_DIR", payload.to_str().unwrap())],
        "",
    );
    assert_eq!(String::from_utf8_lossy(&out.stdout), "bh 0.43.0\n");
}

fn copy_shim(to: &Path) {
    fs::create_dir_all(to.parent().unwrap()).unwrap();
    writing(|| fs::copy(env!("CARGO_BIN_EXE_bh"), to)).unwrap();
}

#[test]
fn bin_dir_naming_the_shims_own_dir_is_refused() {
    let root = scratch("selfdir");
    let shim = shim_dir(&root);
    let out = run(
        &shim,
        "bh",
        &[],
        &[("BH_PAYLOAD_BIN_DIR", shim.to_str().unwrap())],
        "",
    );
    assert_eq!(out.status.code(), Some(69));
    assert!(String::from_utf8_lossy(&out.stderr).contains("is this shim"));
}

#[test]
fn a_hardlinked_shim_in_another_path_dir_is_skipped() {
    let root = scratch("hardlink");
    let (payload, shim) = (payload_dir(&root), shim_dir(&root));
    let other = root.join("other");
    fs::create_dir_all(&other).unwrap();
    fs::hard_link(env!("CARGO_BIN_EXE_bh"), other.join("bh")).unwrap();
    let path = format!("{}:{}", other.display(), payload.display());
    let out = run(&shim, "bh", &[], &[("PATH", path.as_str())], "");
    assert_eq!(out.status.code(), Some(0));
    assert!(String::from_utf8_lossy(&out.stdout).starts_with("payload bh 0\n"));
}

#[test]
fn two_shim_copies_ahead_of_the_payload_stop_instead_of_looping() {
    let root = scratch("copies");
    let payload = payload_dir(&root);
    let (a, b) = (root.join("a"), root.join("b"));
    copy_shim(&a.join("bh"));
    copy_shim(&b.join("bh"));
    // Copies have different inodes, so only the pid guard can break the cycle a -> b -> a.
    let path = format!("{}:{}:{}", a.display(), b.display(), payload.display());
    let out = run(&a, "bh", &[], &[("PATH", path.as_str())], "");
    // a skips itself, execs b (a copy, so a different inode), and b sees a's pid in the
    // guard.
    assert_eq!(out.status.code(), Some(69));
    assert!(String::from_utf8_lossy(&out.stderr).contains("exec'd itself"));
}

#[test]
fn a_shim_that_finds_its_own_pid_in_the_guard_refuses() {
    let root = scratch("guard");
    let shim = shim_dir(&root);
    // Run the shim through a shell that exports the shell's pid, then execs the shim (same
    // pid).
    let out = spawning(|| {
        Command::new("sh")
            .arg("-c")
            .arg(format!(
                "BH_SHIM_EXEC_PID=$$ exec {}",
                shim.join("bh").display()
            ))
            .env_remove("BH_PAYLOAD_BIN_DIR")
            .output()
    })
    .unwrap();
    assert_eq!(out.status.code(), Some(69));
    assert!(String::from_utf8_lossy(&out.stderr).contains("exec'd itself"));
}

#[test]
fn a_non_executable_bh_earlier_on_path_is_skipped() {
    let root = scratch("noexec");
    let (payload, shim) = (payload_dir(&root), shim_dir(&root));
    let dead = root.join("dead");
    fs::create_dir_all(&dead).unwrap();
    writing(|| fs::write(dead.join("bh"), "#!/bin/sh\necho wrong\n")).unwrap();
    fs::set_permissions(dead.join("bh"), fs::Permissions::from_mode(0o644)).unwrap();
    let path = format!("{}:{}", dead.display(), payload.display());
    let out = run(&shim, "bh", &[], &[("PATH", path.as_str())], "");
    assert_eq!(out.status.code(), Some(0));
    assert!(String::from_utf8_lossy(&out.stdout).starts_with("payload bh 0\n"));
}
