//! The wheel channel (ADR amendment A12, point 3; bh-jvgomt.3): the shim as the `bh`
//! executable of a `beadhive` platform wheel, installed into a Python environment beside
//! the payload it shipped with.
//!
//! There, lockstep is structural: the shim and the payload are one artifact, installed
//! and upgraded together. So the shim runs its own environment's interpreter, by module,
//! and nothing else: no per-version directory, no stamp, no first-run lock, no uv, no
//! Python started to ask for versions.
//!
//! # Detection, exactly
//!
//! Let `exe` be the shim's own file with every link resolved (`uv tool install` links
//! `~/.local/bin/bh` to the environment's copy), `bin` its directory and `env` the parent
//! of `bin`.
//!
//! 1. `bin` must be named `bin` (`Scripts` on Windows), the scripts directory of a Python
//!    environment. Otherwise: the standalone channel.
//! 2. The interpreter is `bin/python`, else `bin/python3` (`Scripts\python.exe` on
//!    Windows). Neither: the standalone channel.
//! 3. The `beadhive` distributions installed in `env` are its
//!    `lib/python3.*/site-packages/beadhive-<version>.dist-info` directories
//!    (`Lib\site-packages` on Windows). Read from the file system: no Python starts.
//!    - None: `env` is not a beadhive environment (a standalone shim that merely sits
//!      beside some Python, such as uv's `~/.local/bin/python3.12`). The standalone
//!      channel.
//!    - Exactly the shim's version: the wheel channel. A PEP 440 local segment
//!      (`0.43.0+local.g1234567`, a stamped local build, bh-7hacm) is the same version:
//!      the crate's version has no local segment.
//!    - Anything else (another version, or more than one): refusal 70, package version
//!      mismatch, naming what was found. A Python environment holding some other
//!      `beadhive` beside this shim is ambiguous, and the shim never guesses which
//!      payload the operator meant.

use std::ffi::OsStr;
use std::fs;
use std::path::{Path, PathBuf};

use crate::payload::{PayloadError, Refusal};

/// The distribution whose dist-info marks a beadhive environment.
const DISTRIBUTION: &str = "beadhive";

/// What the shim's own location says about where the payload is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Channel {
    /// Installed by a platform wheel: run `python` of this environment.
    Wheel {
        /// The environment (the parent of the scripts directory).
        env: PathBuf,
        /// Its interpreter, as found beside the shim (never resolved: a venv's
        /// interpreter is a link, and resolving it would leave the venv).
        python: PathBuf,
    },
    /// Anywhere else: the bootstrapper's per-version environment (`crate::payload`).
    Standalone,
}

/// The name of a Python environment's scripts directory on this platform.
fn scripts_dir_name() -> &'static str {
    if cfg!(windows) {
        "Scripts"
    } else {
        "bin"
    }
}

/// The interpreter in `bin`, if there is one.
fn interpreter(bin: &Path) -> Option<PathBuf> {
    let names: &[&str] = if cfg!(windows) {
        &["python.exe"]
    } else {
        &["python", "python3"]
    };
    names.iter().map(|n| bin.join(n)).find(|p| p.is_file())
}

/// The `site-packages` directories of `env`.
fn site_packages(env: &Path) -> Vec<PathBuf> {
    if cfg!(windows) {
        return vec![env.join("Lib").join("site-packages")];
    }
    let Ok(entries) = fs::read_dir(env.join("lib")) else {
        return Vec::new();
    };
    let mut dirs: Vec<PathBuf> = entries
        .filter_map(Result::ok)
        .filter(|e| {
            e.file_name()
                .to_str()
                .is_some_and(|n| n.starts_with("python3"))
        })
        .map(|e| e.path().join("site-packages"))
        .collect();
    dirs.sort();
    dirs
}

/// The versions of every `beadhive` dist-info in `env`, sorted and without repeats.
fn installed_versions(env: &Path) -> Vec<String> {
    let prefix = format!("{DISTRIBUTION}-");
    let mut versions: Vec<String> = site_packages(env)
        .iter()
        .filter_map(|dir| fs::read_dir(dir).ok())
        .flatten()
        .filter_map(Result::ok)
        .filter(|e| e.path().is_dir())
        .filter_map(|e| {
            e.file_name()
                .to_str()
                .and_then(|n| n.strip_prefix(&prefix))
                .and_then(|n| n.strip_suffix(".dist-info"))
                .map(str::to_string)
        })
        .collect();
    versions.sort();
    versions.dedup();
    versions
}

/// Whether the installed `version` is the shim's `ours`: equal, or `ours` plus a PEP 440
/// local segment.
pub(crate) fn same_version(version: &str, ours: &str) -> bool {
    version == ours
        || version
            .strip_prefix(ours)
            .and_then(|rest| rest.strip_prefix('+'))
            .is_some_and(|local| !local.is_empty())
}

/// Decides the channel from the shim's own resolved path (see the module docs).
///
/// # Errors
///
/// Refusal 70 when the environment beside the shim holds a `beadhive` that is not exactly
/// the shim's version.
pub(crate) fn detect(own_exe: &Path, package: &str) -> Result<Channel, PayloadError> {
    let Some(bin) = own_exe.parent() else {
        return Ok(Channel::Standalone);
    };
    if bin.file_name() != Some(OsStr::new(scripts_dir_name())) {
        return Ok(Channel::Standalone);
    }
    let (Some(env), Some(python)) = (bin.parent(), interpreter(bin)) else {
        return Ok(Channel::Standalone);
    };
    let versions = installed_versions(env);
    match versions.as_slice() {
        [] => Ok(Channel::Standalone),
        [only] if same_version(only, package) => Ok(Channel::Wheel {
            env: env.to_path_buf(),
            python,
        }),
        found => Err(PayloadError::Refused {
            refusal: Refusal::PackageMismatch,
            shim: format!("beadhive {package} (this `bh`, {})", own_exe.display()),
            payload: format!(
                "beadhive {} installed in the Python environment beside it, from its dist-info",
                found.join(" and ")
            ),
            env: env.to_path_buf(),
            repair: format!(
                "reinstall beadhive=={package} into that environment (`uv tool install --reinstall beadhive=={package}`), or remove the other beadhive from it"
            ),
        }),
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    /// A scratch environment under the test target directory: `bin/` with the shim's
    /// path (not a real file: detection only looks at its directory) and `dist` dist-info
    /// versions.
    fn env(name: &str, python: Option<&str>, dists: &[&str]) -> (PathBuf, PathBuf) {
        let root =
            std::env::temp_dir().join(format!("bh-wheel-unit-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let bin = root.join(scripts_dir_name());
        fs::create_dir_all(&bin).unwrap();
        if let Some(py) = python {
            fs::write(bin.join(py), "").unwrap();
        }
        let site = root.join("lib").join("python3.12").join("site-packages");
        fs::create_dir_all(&site).unwrap();
        for version in dists {
            fs::create_dir_all(site.join(format!("beadhive-{version}.dist-info"))).unwrap();
        }
        // An unrelated distribution never counts.
        fs::create_dir_all(site.join("beadhive_core-1.0.0.dist-info")).unwrap();
        (root.clone(), bin.join("bh"))
    }

    #[test]
    fn local_segments_are_the_same_version_and_nothing_else_is() {
        assert!(same_version("0.43.0", "0.43.0"));
        assert!(same_version("0.43.0+local.g1234567", "0.43.0"));
        assert!(same_version("0.43.0+local.g1234567.dirty", "0.43.0"));
        assert!(!same_version("0.43.0+", "0.43.0"));
        assert!(!same_version("0.43.01", "0.43.0"));
        assert!(!same_version("0.43.0rc1", "0.43.0"));
        assert!(!same_version("0.42.0", "0.43.0"));
    }

    #[cfg(unix)]
    #[test]
    fn a_shim_beside_its_own_payload_is_the_wheel_channel() {
        let (root, exe) = env("ours", Some("python"), &["0.43.0"]);
        assert_eq!(
            detect(&exe, "0.43.0").unwrap(),
            Channel::Wheel {
                env: root.clone(),
                python: root.join("bin").join("python")
            }
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn python3_is_the_interpreter_when_there_is_no_python() {
        let (root, exe) = env("py3", Some("python3"), &["0.43.0+local.gabc"]);
        let Channel::Wheel { python, .. } = detect(&exe, "0.43.0").unwrap() else {
            panic!("wheel channel expected");
        };
        assert_eq!(python, root.join("bin").join("python3"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn no_interpreter_or_no_beadhive_is_the_standalone_channel() {
        let (root, exe) = env("nopy", None, &["0.43.0"]);
        assert_eq!(detect(&exe, "0.43.0").unwrap(), Channel::Standalone);
        fs::remove_dir_all(root).unwrap();
        let (root, exe) = env("nodist", Some("python"), &[]);
        assert_eq!(detect(&exe, "0.43.0").unwrap(), Channel::Standalone);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_directory_that_is_not_a_scripts_directory_is_the_standalone_channel() {
        let (root, _) = env("notbin", Some("python"), &["0.43.0"]);
        let elsewhere = root.join("lib").join("bh");
        assert_eq!(detect(&elsewhere, "0.43.0").unwrap(), Channel::Standalone);
        assert_eq!(
            detect(Path::new("bh"), "0.43.0").unwrap(),
            Channel::Standalone
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn another_or_a_second_beadhive_beside_the_shim_is_refused_as_a_mismatch() {
        for (name, dists, named) in [
            ("other", &["0.42.0"][..], "beadhive 0.42.0 installed"),
            (
                "two",
                &["0.42.0", "0.43.0"][..],
                "beadhive 0.42.0 and 0.43.0",
            ),
        ] {
            let (root, exe) = env(name, Some("python"), dists);
            let err = detect(&exe, "0.43.0").unwrap_err();
            assert_eq!(err.refusal(), Some(Refusal::PackageMismatch), "{name}");
            assert_eq!(err.exit_code(), 70);
            let text = err.to_string();
            assert!(text.contains(named), "{name}: {text}");
            assert!(text.contains("beadhive 0.43.0 (this `bh`"), "{text}");
            assert!(
                text.contains("uv tool install --reinstall beadhive==0.43.0"),
                "{text}"
            );
            fs::remove_dir_all(root).unwrap();
        }
    }
}
