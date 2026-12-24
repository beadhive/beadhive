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
//! of `bin`. Everything is read from the file system: no Python starts.
//!
//! 1. `bin` must be named `bin` (`Scripts` on Windows), the scripts directory of a Python
//!    environment. Otherwise: the standalone channel.
//! 2. OWNERSHIP decides, never mere presence: the wheel channel needs the
//!    `beadhive-<version>.dist-info` (under `env/lib/python3.*/site-packages`, or
//!    `env\Lib\site-packages` on Windows) whose `RECORD` lists a path that resolves to
//!    THIS file (pip and uv record `../../../bin/bh`). Only rows naming a file of the
//!    shim's own name are resolved, so one `RECORD` read and a `stat` or two is the whole
//!    cost.
//!    - No owner: the shim was not installed by a beadhive wheel here (a standalone or
//!      Homebrew shim that merely sits beside some Python, or beside an unrelated
//!      beadhive). The standalone channel.
//!    - The owner's version is not the shim's: refusal 70, package version mismatch. The
//!      environment is corrupt (its `bh` and its payload disagree). A PEP 440 local
//!      segment (`0.43.0+local.g1234567`, a stamped local build, bh-7hacm) is the same
//!      version: the crate's version has no local segment.
//!    - Otherwise the wheel channel, whatever other beadhive dist-infos are present.
//! 3. The interpreter is the one whose site-packages holds the owner: `bin/python3.X` for
//!    the owner's `lib/python3.X`, else `bin/python3`, else `bin/python`
//!    (`Scripts\python.exe` on Windows). Outside a virtual environment (Homebrew with
//!    several `python@3.x`, a `--user` install) a bare `python3` can be another minor
//!    that cannot import the payload, which is why the exact minor comes first. No
//!    interpreter beside the shim: the standalone channel.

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

/// A `site-packages` directory of the environment, with the interpreter name it belongs
/// to (`python3.12` for `lib/python3.12/site-packages`; none on Windows).
#[derive(Debug)]
struct SitePackages {
    dir: PathBuf,
    minor: Option<String>,
}

/// The `site-packages` directories of `env`.
fn site_packages(env: &Path) -> Vec<SitePackages> {
    if cfg!(windows) {
        return vec![SitePackages {
            dir: env.join("Lib").join("site-packages"),
            minor: None,
        }];
    }
    let Ok(entries) = fs::read_dir(env.join("lib")) else {
        return Vec::new();
    };
    let mut dirs: Vec<SitePackages> = entries
        .filter_map(Result::ok)
        .filter_map(|e| {
            let name = e.file_name().to_str()?.to_string();
            name.starts_with("python3").then(|| SitePackages {
                dir: e.path().join("site-packages"),
                minor: Some(name),
            })
        })
        .collect();
    dirs.sort_by(|a, b| a.dir.cmp(&b.dir));
    dirs
}

/// The first path field of a `RECORD` row (CSV: a quoted field may hold commas).
fn record_path(row: &str) -> Option<String> {
    if let Some(quoted) = row.strip_prefix('"') {
        let mut out = String::new();
        let mut chars = quoted.chars().peekable();
        while let Some(c) = chars.next() {
            if c == '"' {
                if chars.peek() == Some(&'"') {
                    chars.next();
                    out.push('"');
                } else {
                    return Some(out);
                }
            } else {
                out.push(c);
            }
        }
        return None;
    }
    row.split(',').next().map(str::to_string)
}

/// Whether the `RECORD` in `dist_info` (whose paths are relative to `site`) lists `own`.
fn record_owns(dist_info: &Path, site: &Path, own: &Path) -> bool {
    let Some(own_name) = own.file_name() else {
        return false;
    };
    let Ok(record) = fs::read_to_string(dist_info.join("RECORD")) else {
        return false;
    };
    record
        .lines()
        .filter_map(record_path)
        .map(PathBuf::from)
        .filter(|listed| listed.file_name() == Some(own_name))
        .any(|listed| crate::is_same_file(&site.join(listed), own))
}

/// The dist-info that installed `own`: its version and the site-packages it lives in.
fn owner(env: &Path, own: &Path) -> Option<(String, SitePackages)> {
    let prefix = format!("{DISTRIBUTION}-");
    for site in site_packages(env) {
        let Ok(entries) = fs::read_dir(&site.dir) else {
            continue;
        };
        let mut found: Vec<(String, PathBuf)> = entries
            .filter_map(Result::ok)
            .filter_map(|e| {
                let version = e
                    .file_name()
                    .to_str()?
                    .strip_prefix(&prefix)?
                    .strip_suffix(".dist-info")?
                    .to_string();
                Some((version, e.path()))
            })
            .collect();
        found.sort();
        if let Some((version, _)) = found
            .into_iter()
            .find(|(_, dist_info)| record_owns(dist_info, &site.dir, own))
        {
            return Some((version, site));
        }
    }
    None
}

/// The interpreter in `bin` for site-packages of interpreter `minor` (`python3.12`).
fn interpreter(bin: &Path, minor: Option<&str>) -> Option<PathBuf> {
    let names: Vec<&str> = if cfg!(windows) {
        vec!["python.exe"]
    } else {
        minor.into_iter().chain(["python3", "python"]).collect()
    };
    names.iter().map(|n| bin.join(n)).find(|p| p.is_file())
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

/// The Nix store, where the flake's `packages.bh-native` and its `stable` / `latest`
/// bundles put the environment. Only the default store location is recognised.
const NIX_STORE: &str = "/nix/store";

/// The repair for refusal 70 in `env`. A Nix store environment is immutable, so nothing
/// can be reinstalled into it: the shim and the payload of one store path come from one
/// build, and a mismatch there is a build defect (bh-6wfosk.3): report it. `nix profile
/// upgrade` of the entry repairs it only once its ref has moved to another build, and
/// adding the same output again keeps the old one (bh-ccrnkn). Anywhere else, reinstall
/// the package into the environment.
fn mismatch_repair(env: &Path, package: &str) -> String {
    if env.starts_with(NIX_STORE) {
        format!(
            "this environment is a read-only Nix store path, so nothing can be reinstalled into it: \
             report the beadhive {package} build, then run `nix profile list` and \
             `nix profile upgrade <name>` (if the ref has not moved, the store path is identical \
             and nothing is repaired). A tag or commit entry never moves: \
             `nix profile remove <name>`, then `nix profile add` a different release"
        )
    } else {
        format!(
            "reinstall beadhive=={package} into that environment (`uv tool install --reinstall beadhive=={package}`)"
        )
    }
}

/// Decides the channel from the shim's own resolved path (see the module docs).
///
/// # Errors
///
/// Refusal 70 when the dist-info that installed this shim is another version.
pub(crate) fn detect(own_exe: &Path, package: &str) -> Result<Channel, PayloadError> {
    let Some(bin) = own_exe.parent() else {
        return Ok(Channel::Standalone);
    };
    if bin.file_name() != Some(OsStr::new(scripts_dir_name())) {
        return Ok(Channel::Standalone);
    }
    let Some(env) = bin.parent() else {
        return Ok(Channel::Standalone);
    };
    let Some((version, site)) = owner(env, own_exe) else {
        return Ok(Channel::Standalone);
    };
    if !same_version(&version, package) {
        return Err(PayloadError::Refused {
            refusal: Refusal::PackageMismatch,
            shim: format!("beadhive {package} (this `bh`, {})", own_exe.display()),
            payload: format!(
                "beadhive {version}, whose RECORD in {} lists this `bh`",
                site.dir.display()
            ),
            env: env.to_path_buf(),
            repair: mismatch_repair(env, package),
        });
    }
    Ok(
        interpreter(bin, site.minor.as_deref()).map_or(Channel::Standalone, |python| {
            Channel::Wheel {
                env: env.to_path_buf(),
                python,
            }
        }),
    )
}

/// The `site-packages` directory holding the payload the wheel channel runs, when
/// [`detect`] picks the wheel channel for `own_exe` (resolved) with nothing to refuse;
/// `None` otherwise. Reads the file system only, like [`detect`].
pub(crate) fn payload_site(own_exe: &Path, package: &str) -> Option<PathBuf> {
    let bin = own_exe.parent()?;
    if bin.file_name() != Some(OsStr::new(scripts_dir_name())) {
        return None;
    }
    let (version, site) = owner(bin.parent()?, own_exe)?;
    if !same_version(&version, package) {
        return None;
    }
    interpreter(bin, site.minor.as_deref())?;
    Some(site.dir)
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    /// A scratch environment: `bin/bh` (a real file: ownership is a same-file check),
    /// the interpreters `pythons`, and per `(minor, version, owns)` a dist-info whose
    /// RECORD lists `../../../bin/bh` when `owns`.
    struct Env {
        root: PathBuf,
        exe: PathBuf,
    }

    impl Env {
        fn new(name: &str, pythons: &[&str], dists: &[(&str, &str, bool)]) -> Self {
            let root =
                std::env::temp_dir().join(format!("bh-wheel-unit-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&root);
            let bin = root.join(scripts_dir_name());
            fs::create_dir_all(&bin).unwrap();
            let exe = bin.join("bh");
            fs::write(&exe, "shim").unwrap();
            for py in pythons {
                fs::write(bin.join(py), "").unwrap();
            }
            for (minor, version, owns) in dists {
                let site = root.join("lib").join(minor).join("site-packages");
                let dist = site.join(format!("beadhive-{version}.dist-info"));
                fs::create_dir_all(&dist).unwrap();
                let mut record = format!(
                    "beadhive/__init__.py,sha256=x,1\nbeadhive-{version}.dist-info/RECORD,,\n"
                );
                if *owns {
                    record.push_str("../../../bin/bh,sha256=x,4\n");
                } else {
                    // A `bh` of the same name elsewhere is not this shim.
                    record.push_str("../../../bin/elsewhere/bh,sha256=x,4\n");
                }
                fs::write(dist.join("RECORD"), record).unwrap();
            }
            Self { root, exe }
        }

        // Every caller is a Unix layout test (`bin/python3.X`); on Windows it would be dead
        // code, which `clippy -D warnings` refuses (ADR G6 cross-checks x86_64-pc-windows-msvc).
        #[cfg(unix)]
        fn python(&self, name: &str) -> PathBuf {
            self.root.join("bin").join(name)
        }
    }

    impl Drop for Env {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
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

    #[test]
    fn record_paths_are_csv_fields() {
        assert_eq!(
            record_path("../../../bin/bh,sha256=x,4").as_deref(),
            Some("../../../bin/bh")
        );
        assert_eq!(
            record_path(r#""a,b/""q"".py",sha256=x,1"#).as_deref(),
            Some(r#"a,b/"q".py"#)
        );
        assert_eq!(record_path(r#""unterminated"#), None);
    }

    #[cfg(unix)]
    #[test]
    fn a_shim_its_own_record_lists_is_the_wheel_channel_with_that_minors_python() {
        // A venv layout: python, python3 and python3.12 all present.
        let env = Env::new(
            "ours",
            &["python", "python3", "python3.12"],
            &[("python3.12", "0.43.0", true)],
        );
        assert_eq!(
            detect(&env.exe, "0.43.0").unwrap(),
            Channel::Wheel {
                env: env.root.clone(),
                python: env.python("python3.12")
            }
        );
    }

    #[cfg(unix)]
    #[test]
    fn outside_a_venv_the_owners_minor_wins_over_a_bare_python3_of_another_minor() {
        // Homebrew or a --user install: `python3` is 3.13, the payload is in 3.12.
        let env = Env::new(
            "minor",
            &["python3", "python3.12", "python3.13"],
            &[("python3.12", "0.43.0", true)],
        );
        let Channel::Wheel { python, .. } = detect(&env.exe, "0.43.0").unwrap() else {
            panic!("wheel channel expected");
        };
        assert_eq!(python, env.python("python3.12"));
        // Without the exact minor, python3, then python.
        let env = Env::new(
            "nominor",
            &["python", "python3"],
            &[("python3.12", "0.43.0+local.gabc", true)],
        );
        let Channel::Wheel { python, .. } = detect(&env.exe, "0.43.0").unwrap() else {
            panic!("wheel channel expected");
        };
        assert_eq!(python, env.python("python3"));
        let env = Env::new("bare", &["python"], &[("python3.12", "0.43.0", true)]);
        let Channel::Wheel { python, .. } = detect(&env.exe, "0.43.0").unwrap() else {
            panic!("wheel channel expected");
        };
        assert_eq!(python, env.python("python"));
    }

    #[test]
    fn a_beadhive_whose_record_does_not_list_the_shim_is_the_standalone_channel() {
        // Same version or not: presence alone is not ownership.
        for version in ["0.43.0", "0.42.0"] {
            let env = Env::new(
                &format!("unowned-{version}"),
                &["python3"],
                &[("python3.12", version, false)],
            );
            assert_eq!(
                detect(&env.exe, "0.43.0").unwrap(),
                Channel::Standalone,
                "{version}"
            );
        }
        let env = Env::new("nodist", &["python3"], &[]);
        assert_eq!(detect(&env.exe, "0.43.0").unwrap(), Channel::Standalone);
    }

    #[test]
    fn an_owner_with_no_interpreter_beside_the_shim_is_the_standalone_channel() {
        let env = Env::new("nopy", &[], &[("python3.12", "0.43.0", true)]);
        assert_eq!(detect(&env.exe, "0.43.0").unwrap(), Channel::Standalone);
    }

    #[test]
    fn a_directory_that_is_not_a_scripts_directory_is_the_standalone_channel() {
        let env = Env::new("notbin", &["python3"], &[("python3.12", "0.43.0", true)]);
        let elsewhere = env.root.join("lib").join("bh");
        fs::write(&elsewhere, "shim").unwrap();
        assert_eq!(detect(&elsewhere, "0.43.0").unwrap(), Channel::Standalone);
        assert_eq!(
            detect(Path::new("bh"), "0.43.0").unwrap(),
            Channel::Standalone
        );
    }

    #[cfg(unix)]
    #[test]
    fn an_owner_of_another_version_is_refused_as_a_package_mismatch() {
        let env = Env::new("other", &["python3"], &[("python3.12", "0.42.0", true)]);
        let err = detect(&env.exe, "0.43.0").unwrap_err();
        assert_eq!(err.refusal(), Some(Refusal::PackageMismatch));
        assert_eq!(err.exit_code(), 70);
        let text = err.to_string();
        assert!(text.contains("beadhive 0.42.0, whose RECORD"), "{text}");
        assert!(text.contains("beadhive 0.43.0 (this `bh`"), "{text}");
        assert!(
            text.contains("uv tool install --reinstall beadhive==0.43.0"),
            "{text}"
        );
    }

    #[cfg(unix)]
    #[test]
    fn of_two_dist_infos_the_one_that_owns_the_shim_decides() {
        let env = Env::new(
            "two",
            &["python3", "python3.12"],
            &[
                ("python3.12", "0.42.0", false),
                ("python3.12", "0.43.0", true),
            ],
        );
        assert!(matches!(
            detect(&env.exe, "0.43.0").unwrap(),
            Channel::Wheel { .. }
        ));
        // And an owner of the wrong version is refused even beside a matching bystander.
        let env = Env::new(
            "two-bad",
            &["python3"],
            &[
                ("python3.12", "0.43.0", false),
                ("python3.12", "0.42.0", true),
            ],
        );
        assert_eq!(detect(&env.exe, "0.43.0").unwrap_err().exit_code(), 70);
    }

    /// The flake's `packages.bh-native` layout (bh-n2g8zj): the platform wheel is
    /// installed into the package's own store path, and the venv links its dist-info
    /// directory there. `bin/bh` in the venv is a copy (`copy`) or pyproject.nix's
    /// default link into the package. Returns the root, the venv and the venv's
    /// `bin/bh` with links resolved, as `payload_python` passes it.
    #[cfg(unix)]
    fn nix_venv(name: &str, version: &str, copy: bool) -> (PathBuf, PathBuf, PathBuf) {
        use std::os::unix::fs::symlink;
        let root = std::env::temp_dir().join(format!("bh-wheel-nix-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let (package, venv) = (root.join("pkg"), root.join("venv"));
        let dist = format!("beadhive-{version}.dist-info");
        let owned = package.join("lib/python3.12/site-packages").join(&dist);
        fs::create_dir_all(&owned).unwrap();
        fs::write(owned.join("RECORD"), "../../../bin/bh,sha256=x,4\n").unwrap();
        fs::create_dir_all(package.join("bin")).unwrap();
        fs::write(package.join("bin/bh"), "shim").unwrap();
        let site = venv.join("lib/python3.12/site-packages");
        fs::create_dir_all(&site).unwrap();
        symlink(&owned, site.join(&dist)).unwrap();
        fs::create_dir_all(venv.join("bin")).unwrap();
        fs::write(venv.join("bin/python3.12"), "").unwrap();
        if copy {
            fs::copy(package.join("bin/bh"), venv.join("bin/bh")).unwrap();
        } else {
            symlink(package.join("bin/bh"), venv.join("bin/bh")).unwrap();
        }
        let own = fs::canonicalize(venv.join("bin/bh")).unwrap();
        (root, fs::canonicalize(&venv).unwrap(), own)
    }

    #[cfg(unix)]
    #[test]
    fn a_nix_venv_whose_bin_bh_is_a_copy_is_the_wheel_channel() {
        let (root, venv, own) = nix_venv("copy", "0.43.0", true);
        assert_eq!(
            detect(&own, "0.43.0").unwrap(),
            Channel::Wheel {
                env: venv.clone(),
                python: venv.join("bin/python3.12"),
            }
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_nix_venv_whose_bin_bh_links_into_the_package_is_the_standalone_channel() {
        // Why the flake copies: the resolved shim is the package's, whose RECORD owns it but
        // which has no interpreter beside it.
        let (root, _, own) = nix_venv("link", "0.43.0", false);
        assert_eq!(detect(&own, "0.43.0").unwrap(), Channel::Standalone);
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_nix_venv_whose_payload_is_another_version_is_refused() {
        let (root, _, own) = nix_venv("mismatch", "0.42.0", true);
        let err = detect(&own, "0.43.0").unwrap_err();
        assert_eq!(err.refusal(), Some(Refusal::PackageMismatch));
        assert_eq!(err.exit_code(), 70);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn the_mismatch_repair_in_a_nix_store_environment_never_suggests_uv() {
        // A store path is immutable: `uv tool install --reinstall` cannot write to it.
        let env = Path::new("/nix/store/0abc-beadhive-env");
        let hint = mismatch_repair(env, "0.43.0");
        assert!(!hint.contains("uv tool"), "{hint}");
        assert!(hint.contains("read-only Nix store path"), "{hint}");
        // Upgrading the named entry is the repair; adding the output again keeps the old
        // version (bh-ccrnkn).
        for said in [
            "`nix profile list`",
            "`nix profile upgrade <name>`",
            "the store path is identical and nothing is repaired",
            "`nix profile remove <name>`",
            "report the beadhive 0.43.0 build",
        ] {
            assert!(hint.contains(said), "missing {said:?}: {hint}");
        }
        for wrong in [
            "install the flake output again",
            "nix profile install",
            "#stable",
            "#latest",
        ] {
            assert!(!hint.contains(wrong), "says {wrong:?}: {hint}");
        }
        // Elsewhere the environment is writable and the uv reinstall is the repair.
        let hint = mismatch_repair(
            Path::new("/home/u/.local/share/uv/tools/beadhive"),
            "0.43.0",
        );
        assert!(
            hint.contains("uv tool install --reinstall beadhive==0.43.0"),
            "{hint}"
        );
        // A path that merely starts with the same letters is not the store.
        let hint = mismatch_repair(Path::new("/nix/storefront/env"), "0.43.0");
        assert!(hint.contains("uv tool install --reinstall"), "{hint}");
    }
}
