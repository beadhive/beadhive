//! The real [`Installer`] (uv) and [`Probe`] (the environment's own Python).
//!
//! uv is called directly, never through a shell (ADR Decision 2, item 4).
//!
//! Which uv is used (bh-7yc7wi; ADR A12: uv is a prerequisite of the standalone shim):
//!
//! 1. `BH_UV`, as given (a broken override fails loudly rather than falling back);
//! 2. the first uv on `PATH` that runs AND reports a version at least the floor (0.12.1,
//!    the repo's pin: a floor, not an exact match);
//! 3. with the `uv-download` feature (release builds enable it through cargo-dist,
//!    bh-8l975m), a sha256-verified download of the pinned uv (`crate::acquire`), unless
//!    `BH_UV_DOWNLOAD=0` turns it off;
//! 4. otherwise exit 69 with an install hint.
//!
//! A `PATH` uv older than the floor is ignored. uv runs with `--no-config`, and on Unix
//! its stdin (and the Python probe's) is a clone of the held first-run lock.

use std::env;
use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

#[cfg(feature = "uv-download")]
use crate::acquire::{self, Fetch, Pin};
use crate::home;
use crate::payload::{Installer, PayloadError, Probe, Report};

/// The uv to install the payload with, when set (a path, used as given).
pub const UV_VAR: &str = "BH_UV";

/// True when `path` is a file with an execute bit on Unix (any file elsewhere), like the
/// first test `execvp` applies.
pub(crate) fn has_exec_bit(path: &Path) -> bool {
    let Ok(meta) = path.metadata() else {
        return false;
    };
    if !meta.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        meta.permissions().mode() & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

/// The version a uv reports: the second word of `uv --version` (`uv 0.12.1 (...)`).
/// `None` when it does not run, or does not answer like uv.
pub(crate) fn version_of(uv: &Path) -> Option<String> {
    let out = Command::new(uv)
        .arg("--version")
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()
        .filter(|o| o.status.success())?;
    let text = String::from_utf8_lossy(&out.stdout);
    let mut words = text.split_whitespace();
    (words.next() == Some("uv")).then(|| words.next().map(str::to_string))?
}

/// The numeric `major.minor.patch` of a version string; a pre-release or build suffix
/// (`0.13.0-rc1`, `1.0.0+x`) is cut off, a missing part counts as 0. `None` when the
/// first part is not a number.
fn numeric_version(version: &str) -> Option<[u64; 3]> {
    let mut parts = [0_u64; 3];
    for (slot, part) in parts.iter_mut().zip(version.split('.')) {
        let digits: String = part.chars().take_while(char::is_ascii_digit).collect();
        *slot = digits.parse().ok()?;
    }
    Some(parts)
}

/// True when `version` is at least `floor`.
pub(crate) fn at_least(version: &str, floor: &str) -> bool {
    matches!((numeric_version(version), numeric_version(floor)), (Some(v), Some(f)) if v >= f)
}

/// `BH_UV` when set and non-empty (used as given: a broken override fails loudly rather
/// than falling back), else the first `uv` on `path` that has an execute bit and runs as
/// at least version `floor` (the "executable by this user" test of bh-42b8ob F5, then
/// bh-7yc7wi's version floor). `None` when neither exists.
pub(crate) fn locate_uv(
    var: Option<OsString>,
    path: Option<&OsStr>,
    floor: &str,
) -> Option<PathBuf> {
    if let Some(uv) = var.filter(|v| !v.is_empty()) {
        return Some(PathBuf::from(uv));
    }
    let name = format!("uv{}", env::consts::EXE_SUFFIX);
    path.map(env::split_paths)
        .into_iter()
        .flatten()
        .map(|dir| dir.join(&name))
        .find(|candidate| {
            has_exec_bit(candidate) && version_of(candidate).is_some_and(|v| at_least(&v, floor))
        })
}

/// Builds the payload environment with uv: `uv venv`, then `uv pip install`.
#[derive(Debug)]
pub(crate) struct UvInstaller<'a> {
    /// The entry point name, for messages.
    pub(crate) entry: &'static str,
    pub(crate) uv_var: Option<OsString>,
    pub(crate) path: Option<OsString>,
    /// The oldest uv accepted from `PATH` (the repo's pin).
    pub(crate) floor: &'a str,
    /// The first-run download, when this build has it.
    #[cfg(feature = "uv-download")]
    pub(crate) download: Download<'a>,
}

/// What the `uv-download` feature needs to fetch the pinned uv.
#[cfg(feature = "uv-download")]
#[derive(Debug)]
pub(crate) struct Download<'a> {
    /// `$BH_HOME/tools/uv`: where a downloaded uv is kept.
    pub(crate) tools: PathBuf,
    /// The pinned uv for this build's target; `None` for a target with no pin.
    pub(crate) pin: Option<Pin<'a>>,
    pub(crate) target: &'a str,
    /// False under `BH_UV_DOWNLOAD=0`: never fetch, exit 69 with the install hint.
    pub(crate) enabled: bool,
    pub(crate) base_url: String,
    pub(crate) fetch: &'a dyn Fetch,
}

/// A child's stdin: on Unix a clone of the locked first-run lock file, when there is one.
/// A `flock` belongs to the open file description, so the lock is held until the child
/// (and anything it starts) exits too, even if the shim is killed mid-install; uv and the
/// probe do not read stdin. Elsewhere, and with no lock, stdin is null. TODO(bh-k9tx85):
/// a job object, so killing the shim ends uv on Windows.
// The Unix branch can fail; the other cannot.
#[cfg_attr(not(unix), allow(clippy::unnecessary_wraps))]
fn lock_holding_stdin(lock: Option<&File>) -> Result<Stdio, String> {
    #[cfg(unix)]
    {
        lock.map_or(Ok(Stdio::null()), |lock| {
            lock.try_clone()
                .map(Stdio::from)
                .map_err(|e| format!("cannot pass the install lock to a child process: {e}"))
        })
    }
    #[cfg(not(unix))]
    {
        let _ = lock;
        Ok(Stdio::null())
    }
}

impl UvInstaller<'_> {
    /// The uv to use: `BH_UV`, one on `PATH` at the floor, else (with `uv-download`) the
    /// verified download.
    pub(crate) fn resolve_uv(&self) -> Result<PathBuf, PayloadError> {
        let floor = self.floor;
        if let Some(uv) = locate_uv(self.uv_var.clone(), self.path.as_deref(), floor) {
            return Ok(uv);
        }
        #[cfg(feature = "uv-download")]
        {
            let entry = self.entry;
            let d = &self.download;
            if !d.enabled {
                return Err(PayloadError::Unavailable(format!(
                    "cannot install the Python payload: no uv >= {floor} on PATH, and BH_UV_DOWNLOAD turns the uv download off (install uv >= {floor}, or set {UV_VAR} to one)"
                )));
            }
            let Some(pin) = d.pin else {
                return Err(PayloadError::Unavailable(format!(
                    "cannot install the Python payload: no uv >= {floor} on PATH, and this build (target {}) has no pinned uv to download (install uv >= {floor}, or set {UV_VAR} to one)",
                    d.target
                )));
            };
            acquire::acquire(&d.tools, &pin, &d.base_url, d.fetch, &|msg| {
                eprintln!("{entry}: {msg}");
            })
        }
        #[cfg(not(feature = "uv-download"))]
        Err(PayloadError::Unavailable(format!(
            "cannot install the Python payload: no uv >= {floor} on PATH (install uv >= {floor}, or set {UV_VAR} to one)"
        )))
    }

    fn run(uv: &Path, args: &mut Command, lock: &File, what: &str) -> Result<(), PayloadError> {
        let unavailable = |why: String| PayloadError::Unavailable(why);
        // stdout goes nowhere: it may be an MCP channel or a hook's JSON. uv's errors reach
        // stderr.
        match args
            .stdin(
                lock_holding_stdin(Some(lock))
                    .map_err(|e| unavailable(format!("cannot install the Python payload: {e}")))?,
            )
            .stdout(Stdio::null())
            .stderr(Stdio::inherit())
            .status()
        {
            Ok(status) if status.success() => Ok(()),
            Ok(status) => Err(unavailable(format!(
                "cannot install the Python payload: {what} failed ({status}); uv was {}",
                uv.display()
            ))),
            Err(e) => Err(unavailable(format!(
                "cannot install the Python payload: cannot run uv {}: {e}",
                uv.display()
            ))),
        }
    }
}

impl Installer for UvInstaller<'_> {
    fn install(
        &self,
        env: &Path,
        package: &str,
        python_minor: &str,
        lock: &File,
    ) -> Result<(), PayloadError> {
        let uv = self.resolve_uv()?;
        let entry = self.entry;
        eprintln!(
            "{entry}: installing the Python payload beadhive=={package} (Python {python_minor}) into {}",
            env.display()
        );
        // `--allow-existing`: the (empty) directory exists already.
        Self::run(
            &uv,
            Command::new(&uv)
                .args(["venv", "--quiet", "--no-config", "--allow-existing"])
                .arg("--python")
                .arg(python_minor)
                .arg(env),
            lock,
            "uv venv",
        )?;
        Self::run(
            &uv,
            Command::new(&uv)
                .args(["pip", "install", "--quiet", "--no-config", "--python"])
                .arg(home::python(env))
                .arg(format!("beadhive=={package}")),
            lock,
            "uv pip install",
        )
    }
}

/// What the probe runs: the package version from its metadata, the wire release the wheel
/// was stamped with (bh-5mopq5), the interpreter's minor version, and the dist-info
/// `RECORD`. One `key=value` per line; the path as raw OS bytes.
const PROBE_SCRIPT: &str = r#"import importlib.metadata as m, os, sys
from beadhive.wire_release import record
d = m.distribution("beadhive")
rec = next((d.locate_file(f) for f in (d.files or ()) if f.name == "RECORD" and f.parent.name.endswith(".dist-info")), None)
out = sys.stdout.buffer
for key, value in (("package", d.version), ("wire", record()["wire_release"]), ("python", "%d.%d" % sys.version_info[:2])):
    out.write(("%s=%s\n" % (key, value)).encode())
if rec is not None:
    out.write(b"record=" + os.fsencode(rec) + b"\n")
"#;

/// Asks the environment's own Python (`python -I`: no user site, no `PYTHON*` variables).
#[derive(Debug)]
pub(crate) struct PythonProbe;

#[cfg(unix)]
fn path_from_bytes(bytes: &[u8]) -> PathBuf {
    use std::os::unix::ffi::OsStrExt;
    PathBuf::from(OsStr::from_bytes(bytes))
}

#[cfg(not(unix))]
fn path_from_bytes(bytes: &[u8]) -> PathBuf {
    PathBuf::from(String::from_utf8_lossy(bytes).into_owned())
}

/// Parses the probe's output; `None` when a version is missing.
pub(crate) fn parse_report(stdout: &[u8]) -> Option<Report> {
    let mut report = Report {
        package: String::new(),
        wire: String::new(),
        python: String::new(),
        record: None,
    };
    for line in stdout.split(|b| *b == b'\n') {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        let Some(eq) = line.iter().position(|b| *b == b'=') else {
            continue;
        };
        let (key, value) = line.split_at(eq);
        let value = value.get(1..).unwrap_or_default();
        let text = || String::from_utf8_lossy(value).trim().to_string();
        match key {
            b"package" => report.package = text(),
            b"wire" => report.wire = text(),
            b"python" => report.python = text(),
            b"record" if !value.is_empty() => report.record = Some(path_from_bytes(value)),
            _ => {}
        }
    }
    (!report.package.is_empty() && !report.wire.is_empty()).then_some(report)
}

impl Probe for PythonProbe {
    fn ask(&self, env: &Path, lock: Option<&File>) -> Result<Report, String> {
        let python = home::python(env);
        let out = Command::new(&python)
            .args(["-I", "-c", PROBE_SCRIPT])
            .stdin(lock_holding_stdin(lock)?)
            .output()
            .map_err(|e| format!("cannot run {}: {e}", python.display()))?;
        if !out.status.success() {
            let stderr = String::from_utf8_lossy(&out.stderr);
            let last = stderr.lines().last().unwrap_or("no output").trim();
            return Err(format!(
                "{} exited {}: {last}",
                python.display(),
                out.status
            ));
        }
        parse_report(&out.stdout).ok_or_else(|| {
            format!(
                "{} did not report a package version and a wire release",
                python.display()
            )
        })
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn a_report_parses_and_needs_both_versions() {
        let report = parse_report(
            b"package=0.43.0\nwire=2.39.0\npython=3.12\nrecord=/e/lib/beadhive-0.43.0.dist-info/RECORD\n",
        )
        .unwrap();
        assert_eq!(report.package, "0.43.0");
        assert_eq!(report.wire, "2.39.0");
        assert_eq!(report.python, "3.12");
        assert_eq!(
            report.record,
            Some(PathBuf::from("/e/lib/beadhive-0.43.0.dist-info/RECORD"))
        );
        assert_eq!(parse_report(b"package=0.43.0\n"), None);
        assert_eq!(parse_report(b"wire=2.39.0\n"), None);
        assert_eq!(parse_report(b""), None);
    }

    #[cfg(unix)]
    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("beadhive-uv-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[cfg(unix)]
    #[test]
    fn only_a_path_uv_at_the_floor_or_newer_is_used() {
        use crate::testing::{exclusive, write_script};
        let root = scratch("path");
        let (old, good) = (root.join("old"), root.join("good"));
        for dir in [&old, &good] {
            std::fs::create_dir_all(dir).unwrap();
        }
        write_script(&old.join("uv"), "#!/bin/sh\necho 'uv 0.1.0 (old)'\n");
        write_script(
            &good.join("uv"),
            "#!/bin/sh\necho 'uv 1.2.3 (x86_64-unknown-linux-gnu)'\n",
        );
        let path = std::env::join_paths([&old, &good]).unwrap();
        let found = exclusive(|| locate_uv(None, Some(&path), "1.2.3"));
        assert_eq!(found, Some(good.join("uv")), "the older one is skipped");
        // A newer one than the floor is accepted too.
        let newer = exclusive(|| locate_uv(None, Some(&path), "1.2.0"));
        assert_eq!(newer, Some(good.join("uv")));
        assert_eq!(
            exclusive(|| locate_uv(None, Some(&path), "0.1.0")),
            Some(old.join("uv"))
        );
        let only_old = std::env::join_paths([&old]).unwrap();
        assert_eq!(
            exclusive(|| locate_uv(None, Some(&only_old), "1.2.3")),
            None,
            "a non-matching uv is ignored"
        );
        // BH_UV wins over a matching PATH uv, and is not version-checked.
        assert_eq!(
            exclusive(|| locate_uv(Some(old.join("uv").into()), Some(&path), "1.2.3")),
            Some(old.join("uv"))
        );
    }

    #[cfg(unix)]
    #[test]
    fn the_probe_reads_the_lock_clone_as_its_stdin() {
        use crate::testing::{exclusive, write_script};
        let env = scratch("probe");
        let python = home::python(&env);
        std::fs::create_dir_all(python.parent().unwrap()).unwrap();
        // The stub takes its "package version" from stdin: the locked file's first line.
        write_script(
            &python,
            "#!/bin/sh\nread v\nprintf 'package=%s\\nwire=2.0.0\\npython=3.12\\n' \"$v\"\n",
        );
        let lock_path = env.join("lock");
        std::fs::write(&lock_path, "1.2.3\n").unwrap();
        let lock = File::open(&lock_path).unwrap();
        let report = exclusive(|| PythonProbe.ask(&env, Some(&lock))).unwrap();
        assert_eq!(report.package, "1.2.3");
        // Without a lock the probe's stdin is null: nothing to read, so no report.
        assert!(exclusive(|| PythonProbe.ask(&env, None)).is_err());
    }

    #[test]
    fn versions_compare_numerically_not_as_text() {
        assert!(at_least("0.12.1", "0.12.1"));
        assert!(at_least("0.12.10", "0.12.9"));
        assert!(at_least("0.13.0", "0.12.1"));
        assert!(at_least("1.0.0", "0.12.1"));
        assert!(at_least("0.13.0-rc1", "0.12.1"));
        assert!(at_least("0.12.1+build", "0.12.1"));
        assert!(!at_least("0.12.0", "0.12.1"));
        assert!(!at_least("0.9.99", "0.12.1"));
        assert!(!at_least("garbage", "0.12.1"));
        assert!(!at_least("", "0.12.1"));
    }

    #[test]
    fn bh_uv_is_used_as_given_without_a_version_check() {
        assert_eq!(
            locate_uv(
                Some("/opt/uv".into()),
                Some(OsStr::new("/nonexistent")),
                "1.2.3"
            ),
            Some(PathBuf::from("/opt/uv"))
        );
    }

    #[test]
    fn no_uv_anywhere_is_none() {
        assert_eq!(locate_uv(Some(OsString::new()), None, "1.2.3"), None);
        assert_eq!(
            locate_uv(None, Some(OsStr::new("/nonexistent")), "1.2.3"),
            None
        );
    }

    /// The whole resolution order that the payload install and `host runtime stage`
    /// share: `BH_UV`, a `PATH` uv at the floor, the pinned uv already under the
    /// tools directory, then the download (bh-kg27jy).
    #[cfg(all(unix, feature = "uv-download"))]
    mod resolution {
        use std::cell::Cell;

        use super::*;
        use crate::acquire::cached;
        use crate::testing::{exclusive, write_script};

        #[derive(Debug, Default)]
        struct Counting(Cell<u32>);

        impl Fetch for Counting {
            fn fetch(&self, _: &str, _: &mut dyn std::io::Write, _: u64) -> Result<(), String> {
                self.0.set(self.0.get() + 1);
                Err("no network in a test".to_string())
            }
        }

        const PIN: Pin<'static> = Pin {
            version: "9.9.9",
            target: "t-test",
            archive: "uv-t-test.tar.gz",
            sha256: "00",
        };

        fn uv_script(path: &Path, version: &str) {
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            write_script(path, &format!("#!/bin/sh\necho 'uv {version} (test)'\n"));
        }

        fn resolve(
            root: &Path,
            uv_var: Option<OsString>,
            path: Option<OsString>,
            fetch: &Counting,
        ) -> Result<PathBuf, PayloadError> {
            let installer = UvInstaller {
                entry: "bh",
                uv_var,
                path,
                floor: PIN.version,
                download: Download {
                    tools: root.join("tools"),
                    pin: Some(PIN),
                    target: PIN.target,
                    enabled: true,
                    base_url: "http://127.0.0.1:9".to_string(),
                    fetch,
                },
            };
            exclusive(|| installer.resolve_uv())
        }

        #[test]
        fn resolution_runs_bh_uv_then_path_then_pinned_then_download() {
            let root = scratch("order");
            let fetch = Counting::default();
            let (old, good) = (root.join("old"), root.join("good"));
            uv_script(&old.join("uv"), "0.1.0");
            uv_script(&good.join("uv"), "9.9.9");
            let pinned = cached(&root.join("tools"), &PIN);
            uv_script(&pinned, "9.9.9");
            // The tools directory must be private to the user, as `acquire` insists.
            {
                use std::os::unix::fs::PermissionsExt;
                let tools = root.join("tools");
                std::fs::set_permissions(&tools, std::fs::Permissions::from_mode(0o700)).unwrap();
            }
            let path = std::env::join_paths([&old, &good]).unwrap();

            // 1. BH_UV wins over everything, unchecked.
            let given = OsString::from("/opt/given/uv");
            assert_eq!(
                resolve(&root, Some(given), Some(path.clone()), &fetch).unwrap(),
                PathBuf::from("/opt/given/uv")
            );
            // 2. a PATH uv at the pin beats the pinned copy; an older one is skipped.
            assert_eq!(
                resolve(&root, None, Some(path), &fetch).unwrap(),
                good.join("uv")
            );
            // 3. no usable PATH uv: the pinned one under the tools directory, no download.
            let only_old = std::env::join_paths([&old]).unwrap();
            assert_eq!(
                resolve(&root, None, Some(only_old.clone()), &fetch).unwrap(),
                pinned
            );
            assert_eq!(fetch.0.get(), 0, "nothing was downloaded");
            // 4. nothing anywhere: the download is attempted.
            std::fs::remove_file(&pinned).unwrap();
            assert!(resolve(&root, None, Some(only_old), &fetch).is_err());
            assert_eq!(fetch.0.get(), 1, "the pinned uv was fetched");
        }
    }
}
