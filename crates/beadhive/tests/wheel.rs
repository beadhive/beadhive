//! The wheel channel (ADR amendment A12, point 3; bh-jvgomt.3), instrumented: the shim as
//! a platform wheel installs it, the `bh` in a Python environment's `bin/` beside its own
//! payload's dist-info. It must run that environment's python by module and touch nothing
//! of the standalone bootstrapper: no per-version directory, stamp, first-run lock or uv.
//!
//! The environment is fake (a shell `python` that logs what it was asked to run), so no
//! real beadhive or Python is needed; `BH_HOME` is scratch and stays empty, and uv is a
//! stub that logs every call and fails. Unix only.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::fs;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};

use beadhive::{ENTRIES, PACKAGE_VERSION};
use support::{spawning, stderr, stdout, write_script, writing};

/// The environment's python: logs its argv and what the shim handed over, then exits
/// `STUB_EXIT`.
const FAKE_PYTHON: &str = r#"#!/bin/sh
echo "$*" >> "$FAKE_LOG_DIR/python.log"
echo "${BH_SHIM_ARGV0-unset}" >> "$FAKE_LOG_DIR/argv0.log"
echo "wheel python $#"
exit "${STUB_EXIT:-0}"
"#;

/// Runs `cmd` to completion.
fn run(cmd: &mut Command) -> Output {
    spawning(|| cmd.output()).unwrap()
}

/// A uv that must never be used: it logs and fails.
const FAKE_UV: &str = r#"#!/bin/sh
echo "$*" >> "$FAKE_LOG_DIR/uv.log"
exit 3
"#;

/// A scratch Python environment holding the shim under every entry name.
struct WheelEnv {
    root: PathBuf,
    env: PathBuf,
    home: PathBuf,
    logs: PathBuf,
    uv: PathBuf,
}

impl WheelEnv {
    /// `dists` are the `beadhive` dist-info versions to lay down.
    fn new(name: &str, dists: &[&str]) -> Self {
        let root = Path::new(env!("CARGO_TARGET_TMPDIR"))
            .join(format!("wheel-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let (env, home, logs) = (root.join("env"), root.join("home"), root.join("logs"));
        let bin = env.join("bin");
        let site = env.join("lib").join("python3.12").join("site-packages");
        for dir in [&bin, &home, &logs, &site] {
            fs::create_dir_all(dir).unwrap();
        }
        // The installed copies of the shim: hardlinks, so the shim's own path is in `bin/`.
        for (entry, _) in ENTRIES {
            writing(|| fs::hard_link(env!("CARGO_BIN_EXE_bh"), bin.join(entry))).unwrap();
        }
        write_script(&bin.join("python"), FAKE_PYTHON);
        for version in dists {
            fs::create_dir_all(site.join(format!("beadhive-{version}.dist-info"))).unwrap();
        }
        let uv = root.join("uv");
        write_script(&uv, FAKE_UV);
        Self {
            root,
            env,
            home,
            logs,
            uv,
        }
    }

    fn bin(&self) -> PathBuf {
        self.env.join("bin")
    }

    /// `program` in a cleared environment pointing at this fixture.
    fn command(&self, program: &Path) -> Command {
        let mut cmd = Command::new(program);
        cmd.env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("HOME", &self.root)
            .env("BH_HOME", &self.home)
            .env("BH_UV", &self.uv)
            .env("FAKE_LOG_DIR", &self.logs)
            .stdin(Stdio::null());
        cmd
    }

    fn log(&self, name: &str) -> Vec<String> {
        fs::read_to_string(self.logs.join(name))
            .unwrap_or_default()
            .lines()
            .map(str::to_string)
            .collect()
    }

    /// Nothing of the standalone bootstrapper exists: `BH_HOME` is still empty (no
    /// `payload/`, per-version directory, stamp or lock) and uv was never called.
    fn assert_no_bootstrapper(&self) {
        assert_eq!(
            fs::read_dir(&self.home).unwrap().count(),
            0,
            "BH_HOME was written"
        );
        assert_eq!(self.log("uv.log"), Vec::<String>::new(), "uv was called");
        assert!(!self.env.join(".bh-stamp").exists());
    }
}

impl Drop for WheelEnv {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            let _ = fs::remove_dir_all(&self.root);
        }
    }
}

#[test]
fn every_name_runs_the_environments_own_python_by_module_with_no_stamp_dir_lock_or_uv() {
    let wh = WheelEnv::new("names", &[PACKAGE_VERSION]);
    for spawn in ["0", "1"] {
        for (entry, _) in ENTRIES {
            let mut cmd = wh.command(&wh.bin().join(entry));
            cmd.args(["--flag", "two words"])
                .env("STUB_EXIT", "4")
                .env(beadhive::process::SPAWN_VAR, spawn);
            let out = run(&mut cmd);
            assert_eq!(out.status.code(), Some(4), "{entry}: {}", stderr(&out));
            assert_eq!(stdout(&out), "wheel python 5\n", "{entry}");
        }
    }
    let want: Vec<String> = ENTRIES
        .iter()
        .map(|(_, module)| format!("-P -m {module} --flag two words"))
        .collect();
    assert_eq!(wh.log("python.log"), [want.clone(), want].concat());
    let argv0s: Vec<String> = ENTRIES
        .iter()
        .map(|(entry, _)| wh.bin().join(entry).display().to_string())
        .collect();
    assert_eq!(wh.log("argv0.log"), [argv0s.clone(), argv0s].concat());
    wh.assert_no_bootstrapper();
}

#[test]
fn a_link_to_the_wheel_shim_on_path_is_still_the_wheel_channel() {
    // `uv tool install` links `~/.local/bin/bh` to the environment's `bin/bh`.
    let wh = WheelEnv::new("link", &[PACKAGE_VERSION]);
    let local_bin = wh.root.join("local-bin");
    fs::create_dir_all(&local_bin).unwrap();
    symlink(wh.bin().join("bh"), local_bin.join("bh")).unwrap();
    let mut cmd = wh.command(Path::new("bh"));
    cmd.arg("--version")
        .env("PATH", format!("{}:/usr/bin:/bin", local_bin.display()));
    let out = run(&mut cmd);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(wh.log("python.log"), ["-P -m beadhive --version"]);
    // The payload's argv[0] is where the shell found `bh`, as a console script's was.
    assert_eq!(
        wh.log("argv0.log"),
        [local_bin.join("bh").display().to_string()]
    );
    wh.assert_no_bootstrapper();
}

#[test]
fn a_stamped_local_build_of_the_same_version_is_the_wheel_channel() {
    let wh = WheelEnv::new(
        "local",
        &[&format!("{PACKAGE_VERSION}+local.g1234567.dirty")],
    );
    let out = run(&mut wh.command(&wh.bin().join("bh")));
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(wh.log("python.log"), ["-P -m beadhive"]);
    wh.assert_no_bootstrapper();
}

#[test]
fn a_python_without_beadhive_beside_the_shim_falls_back_to_the_standalone_channel() {
    // A standalone shim that merely sits beside some Python (uv puts `python3.12` in
    // `~/.local/bin`): the bootstrapper runs, and so asks uv (which fails here).
    let wh = WheelEnv::new("nodist", &[]);
    let out = run(&mut wh.command(&wh.bin().join("bh")));
    assert_eq!(out.status.code(), Some(69), "{}", stderr(&out));
    assert_eq!(wh.log("python.log"), Vec::<String>::new());
    assert!(!wh.log("uv.log").is_empty(), "the standalone channel ran");
}

#[test]
fn another_beadhive_beside_the_shim_is_refused_as_a_package_mismatch() {
    for (name, dists) in [
        ("other", vec!["0.0.1"]),
        ("two", vec!["0.0.1", PACKAGE_VERSION]),
    ] {
        let wh = WheelEnv::new(name, &dists);
        let out = run(&mut wh.command(&wh.bin().join("bh-mcp")));
        let err = stderr(&out);
        assert_eq!(out.status.code(), Some(70), "{name}: {err}");
        assert!(
            err.contains("bh-mcp: refusing to run the Python payload"),
            "{err}"
        );
        assert!(err.contains("beadhive 0.0.1"), "{err}");
        assert!(
            err.contains(&format!(
                "uv tool install --reinstall beadhive=={PACKAGE_VERSION}"
            )),
            "{err}"
        );
        assert_eq!(stdout(&out), "");
        assert_eq!(wh.log("python.log"), Vec::<String>::new());
        wh.assert_no_bootstrapper();
    }
}
