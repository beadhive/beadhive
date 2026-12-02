//! The real [`Installer`] (uv) and [`Probe`] (the environment's own Python).
//!
//! uv is called directly, never through a shell (ADR Decision 2, item 4).
//!
//! TODO(bh-7yc7wi): acquire uv properly: a hash-pinned uv downloaded on first run
//! (version and per-target sha256 built in), `BH_UV` kept as the override, and a uv on
//! `PATH` used only when its version matches. Until then uv is located by [`locate_uv`]:
//! `BH_UV`, else the first `uv` on `PATH` that runs.

use std::env;
use std::ffi::{OsStr, OsString};
use std::fs::File;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use crate::home;
use crate::payload::{Installer, Probe, Report};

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

/// True when `uv --version` runs and succeeds. This is the "executable by this user" test
/// (bh-42b8ob F5): a mode-0700 file owned by someone else has an execute bit but fails to
/// start, and is skipped as `execvp` would skip it. It is also where bh-7yc7wi's version
/// match goes.
fn runs(uv: &Path) -> bool {
    Command::new(uv)
        .arg("--version")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok_and(|s| s.success())
}

/// `BH_UV` when set and non-empty (used as given: a broken override fails loudly rather
/// than falling back), else the first `uv` on `path` that has an execute bit and runs.
///
/// # Errors
/// A message for the operator when no uv can be found.
pub(crate) fn locate_uv(var: Option<OsString>, path: Option<&OsStr>) -> Result<PathBuf, String> {
    if let Some(uv) = var.filter(|v| !v.is_empty()) {
        return Ok(PathBuf::from(uv));
    }
    let name = format!("uv{}", env::consts::EXE_SUFFIX);
    path.map(env::split_paths)
        .into_iter()
        .flatten()
        .map(|dir| dir.join(&name))
        .find(|candidate| has_exec_bit(candidate) && runs(candidate))
        .ok_or_else(|| {
            format!("cannot install the Python payload: no runnable uv on PATH (install uv, or set {UV_VAR} to one)")
        })
}

/// Builds the payload environment with uv: `uv venv`, then `uv pip install`.
#[derive(Debug)]
pub(crate) struct UvInstaller {
    /// The entry point name, for messages.
    pub(crate) entry: &'static str,
    pub(crate) uv_var: Option<OsString>,
    pub(crate) path: Option<OsString>,
}

/// uv's stdin: on Unix a clone of the locked first-run lock file. A `flock` belongs to
/// the open file description, so the lock is held until uv (and anything it starts) exits
/// too, even if the shim is killed mid-install; uv does not read stdin. Elsewhere stdin
/// is null. TODO(bh-k9tx85): a job object, so killing the shim ends uv on Windows.
// The Unix branch can fail; the other cannot.
#[cfg_attr(not(unix), allow(clippy::unnecessary_wraps))]
fn lock_holding_stdin(lock: &File) -> Result<Stdio, String> {
    #[cfg(unix)]
    {
        lock.try_clone().map(Stdio::from).map_err(|e| {
            format!("cannot install the Python payload: cannot pass the install lock to uv: {e}")
        })
    }
    #[cfg(not(unix))]
    {
        let _ = lock;
        Ok(Stdio::null())
    }
}

impl UvInstaller {
    fn run(uv: &Path, args: &mut Command, lock: &File, what: &str) -> Result<(), String> {
        // stdout goes nowhere: it may be an MCP channel or a hook's JSON. uv's errors reach
        // stderr.
        match args
            .stdin(lock_holding_stdin(lock)?)
            .stdout(Stdio::null())
            .stderr(Stdio::inherit())
            .status()
        {
            Ok(status) if status.success() => Ok(()),
            Ok(status) => Err(format!(
                "cannot install the Python payload: {what} failed ({status}); uv was {}",
                uv.display()
            )),
            Err(e) => Err(format!(
                "cannot install the Python payload: cannot run uv {}: {e}",
                uv.display()
            )),
        }
    }
}

impl Installer for UvInstaller {
    fn install(
        &self,
        env: &Path,
        package: &str,
        python_minor: &str,
        lock: &File,
    ) -> Result<(), String> {
        let uv = locate_uv(self.uv_var.clone(), self.path.as_deref())?;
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
    fn ask(&self, env: &Path) -> Result<Report, String> {
        let python = home::python(env);
        let out = Command::new(&python)
            .args(["-I", "-c", PROBE_SCRIPT])
            .stdin(Stdio::null())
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

    #[test]
    fn bh_uv_is_used_as_given() {
        assert_eq!(
            locate_uv(Some("/opt/uv".into()), Some(OsStr::new("/nonexistent"))),
            Ok(PathBuf::from("/opt/uv"))
        );
    }

    #[test]
    fn no_uv_anywhere_is_a_clear_error() {
        let err = locate_uv(Some(OsString::new()), None).unwrap_err();
        assert!(err.contains("BH_UV"), "{err}");
    }
}
