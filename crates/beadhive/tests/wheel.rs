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

use std::fmt::Write as _;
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

/// An interpreter of another minor: running it is a failure of detection.
const DECOY_PYTHON: &str = r#"#!/bin/sh
echo "$*" >> "$FAKE_LOG_DIR/decoy.log"
exit 97
"#;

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
    /// `dists` are the `beadhive` dist-infos to lay down: `(version, owns)`, where an
    /// owner's RECORD lists every installed shim (`../../../bin/<name>`, as pip and uv
    /// write it) and a bystander's lists only its own files.
    fn new(name: &str, dists: &[(&str, bool)]) -> Self {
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
        // The interpreter of the payload's minor, and decoys of other minors that must
        // never run (outside a venv, a bare `python3` can be another Python).
        write_script(&bin.join("python3.12"), FAKE_PYTHON);
        for decoy in ["python", "python3"] {
            write_script(&bin.join(decoy), DECOY_PYTHON);
        }
        for (version, owns) in dists {
            let dist = site.join(format!("beadhive-{version}.dist-info"));
            fs::create_dir_all(&dist).unwrap();
            let mut record =
                format!("beadhive/__init__.py,sha256=x,1\nbeadhive-{version}.dist-info/RECORD,,\n");
            if *owns {
                for (entry, _) in ENTRIES {
                    writeln!(record, "../../../bin/{entry},sha256=x,1").unwrap();
                }
            }
            fs::write(dist.join("RECORD"), record).unwrap();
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

    /// Moves the environment to `$BH_HOME/releases/<version>/` with an `.inuse` and a
    /// seal: a release-pointer release (docs/HOST-RUNTIME.md).
    fn move_into_release(&mut self, version: &str) {
        let release = self.home.join("releases").join(version);
        fs::create_dir_all(release.parent().unwrap()).unwrap();
        writing(|| fs::rename(&self.env, &release)).unwrap();
        self.env = release;
        fs::write(self.env.join(".inuse"), "").unwrap();
        let digest = "1".repeat(64);
        fs::write(
            self.env.join(".bh-release"),
            format!(
                r#"{{"format": 1, "version": "{version}", "wire_release": "{}", "measured_digest": "{digest}", "artifact_sha256": "{digest}", "target": "t", "artifact_verified": false, "extras": [], "catalog_row": null, "sealed_at": "2026-12-04T19:30:00Z"}}"#,
                beadhive::WIRE_RELEASE
            ),
        )
        .unwrap();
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
        assert_eq!(
            self.log("decoy.log"),
            Vec::<String>::new(),
            "a decoy python ran"
        );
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
    let wh = WheelEnv::new("names", &[(PACKAGE_VERSION, true)]);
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
    let wh = WheelEnv::new("link", &[(PACKAGE_VERSION, true)]);
    let local_bin = wh.root.join("local-bin");
    fs::create_dir_all(&local_bin).unwrap();
    symlink(wh.bin().join("bh"), local_bin.join("bh")).unwrap();
    let mut cmd = wh.command(Path::new("bh"));
    // `--help`, not `--version`: the shim answers a bare `--version` itself (bh-ormz3p).
    cmd.arg("--help")
        .env("PATH", format!("{}:/usr/bin:/bin", local_bin.display()));
    let out = run(&mut cmd);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(wh.log("python.log"), ["-P -m beadhive --help"]);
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
        &[(&format!("{PACKAGE_VERSION}+local.g1234567.dirty"), true)],
    );
    let out = run(&mut wh.command(&wh.bin().join("bh")));
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(wh.log("python.log"), ["-P -m beadhive"]);
    wh.assert_no_bootstrapper();
}

#[test]
fn a_shim_no_dist_info_owns_falls_back_to_the_standalone_channel() {
    // A standalone or Homebrew shim that merely sits beside some Python (uv puts
    // `python3.12` in `~/.local/bin`), with no beadhive or with an unrelated one of either
    // version: the bootstrapper runs, and so asks uv (which fails here).
    for (name, dists) in [
        ("nodist", vec![]),
        ("bystander", vec![(PACKAGE_VERSION, false)]),
        ("old-bystander", vec![("0.0.1", false)]),
    ] {
        let wh = WheelEnv::new(name, &dists);
        let out = run(&mut wh.command(&wh.bin().join("bh")));
        assert_eq!(out.status.code(), Some(69), "{name}: {}", stderr(&out));
        assert_eq!(wh.log("python.log"), Vec::<String>::new(), "{name}");
        assert!(
            !wh.log("uv.log").is_empty(),
            "{name}: the standalone channel ran"
        );
    }
}

#[test]
fn of_two_dist_infos_the_owner_decides() {
    let wh = WheelEnv::new("two", &[("0.0.1", false), (PACKAGE_VERSION, true)]);
    let out = run(&mut wh.command(&wh.bin().join("beadlog")));
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(wh.log("python.log"), ["-P -m beadlog_sources.cli"]);
    wh.assert_no_bootstrapper();
}

#[test]
fn an_owner_of_another_version_is_refused_as_a_package_mismatch() {
    for (name, dists) in [
        ("other", vec![("0.0.1", true)]),
        (
            "other-beside-ours",
            vec![(PACKAGE_VERSION, false), ("0.0.1", true)],
        ),
    ] {
        let wh = WheelEnv::new(name, &dists);
        let out = run(&mut wh.command(&wh.bin().join("bh-mcp")));
        let err = stderr(&out);
        assert_eq!(out.status.code(), Some(70), "{name}: {err}");
        assert!(
            err.contains("bh-mcp: refusing to run the Python payload"),
            "{err}"
        );
        assert!(err.contains("beadhive 0.0.1, whose RECORD"), "{err}");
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

#[test]
fn a_shim_in_a_release_holds_its_inuse_across_exec_so_prune_skips_it() {
    // The payload (a fake python) runs prune on its own release while it runs: prune's
    // non-blocking exclusive attempt on `.inuse` must fail, in exec and in spawn mode.
    let mut wh = WheelEnv::new("inuse", &[(PACKAGE_VERSION, true)]);
    wh.move_into_release(PACKAGE_VERSION);
    fs::write(wh.home.join("runtime.json"), r#"{"keep": 0}"#).unwrap();
    let launcher = wh.root.join(beadhive::LAUNCHER_NAME);
    symlink(env!("CARGO_BIN_EXE_bh"), &launcher).unwrap();
    write_script(
        &wh.bin().join("python3.12"),
        "#!/bin/sh\nexec \"$FAKE_LAUNCHER\" prune\n",
    );
    for spawn in ["0", "1"] {
        let mut cmd = wh.command(&wh.bin().join("bh"));
        cmd.env("FAKE_LAUNCHER", &launcher)
            .env(beadhive::process::SPAWN_VAR, spawn);
        let out = run(&mut cmd);
        assert_eq!(out.status.code(), Some(0), "{spawn}: {}", stderr(&out));
        assert!(
            stdout(&out).contains(&format!("{PACKAGE_VERSION}: skipped: in use")),
            "{spawn}: {}",
            stdout(&out)
        );
        assert!(wh.env.join(".bh-release").exists());
    }
    // With nothing running from it, the same prune deletes it.
    let out = run(wh.command(&launcher).arg("prune"));
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(
        stdout(&out).contains(&format!("{PACKAGE_VERSION}: deleted")),
        "{}",
        stdout(&out)
    );
    assert!(!wh.env.exists());
}
