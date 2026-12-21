//! The per-invocation fallback counter (ADR Decision 9, rule 5): one line per `bh`
//! invocation saying which operation ran and whether the shim answered it natively or
//! delegated it to the Python payload. The invocation share is read from this log by
//! `scripts/native-fallback-share.py`, next to the static share.
//!
//! **Opt-in, off by default, and nearly free while off.** Two switches, so the factory
//! can turn it on for every process that shares a `BH_HOME` whatever launched them
//! (login shell, herdr, a system unit):
//!
//! 1. the environment variable [`COUNTER_VAR`] overrides: `1`, `true`, `yes` or `on` (any
//!    case) forces the counter on; `0`, `false`, `no`, `off` (or any other non-empty
//!    value) forces it off;
//! 2. unset or empty, the marker file `<home>/native/counter.on` decides: present = on,
//!    absent = off. Its content is ignored.
//!
//! Cost while off: the environment lookup (already captured), the home resolution (more
//! environment lookups, plus `$HOME` when `BH_HOME` is unset) and exactly one `stat` of
//! the marker. No file is opened or read, no YAML is parsed, nothing is created.
//!
//! **Where.** `<home>/native/invocations.log`, `<home>` being `$BH_HOME` through the same
//! platform-directories layer as everything else ([`crate::home`]). Nothing is
//! hard-coded.
//!
//! **Format.** One line, tab separated: `1`, the Unix time in seconds, `native` or
//! `delegated`, the operation, and the reason (`-` for a native answer). The operation is
//! a catalog operation name or one of the buckets `--version`, `help` and `unrecognised`;
//! all of them are fixed strings, never argv text, so a line never carries user input and
//! stays far under `PIPE_BUF`.
//!
//! **Safe by construction.** Each line is one `write` on an `O_APPEND` handle, so
//! simultaneous invocations never interleave. The log is capped: at [`MAX_LOG_BYTES`] it
//! is renamed to `invocations.log.1` (replacing the previous one) and a new log starts,
//! so disk use is bounded by twice the cap. Rotation takes no lock, so under heavy
//! concurrency a rotating pair of invocations can lose a few lines (a 40-way probe kept
//! 36 of 40); that is acceptable for a KPI and is the price of never blocking a command.
//! The log is only ever opened when the path is missing or a regular file: a FIFO,
//! device or symlink there is refused silently (opening a FIFO with no reader would
//! hang every invocation), and the open is `O_NONBLOCK` on unix as a second guard.
//! Every failure is swallowed: the counter never
//! changes the command's output or exit status, and nothing here prints.

use std::ffi::OsString;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use super::{Env, Handled};

/// The variable that overrides the marker: `1`, `true`, `yes` or `on` (any case) forces
/// the counter on, any other non-empty value forces it off, unset or empty defers to the
/// marker.
pub const COUNTER_VAR: &str = "BH_NATIVE_COUNTER";

/// A log at this size is rotated to `invocations.log.1`.
pub const MAX_LOG_BYTES: u64 = 4 * 1024 * 1024;

/// The marker, under `home`, that switches the counter on for every process sharing it.
pub(crate) fn marker_path(home: &Path) -> PathBuf {
    home.join("native").join("counter.on")
}

/// What the environment variable says: `Some(on)` when it forces a state, `None` when it
/// is unset or empty and the marker decides.
fn forced(env: &Env) -> Option<bool> {
    let value = env.get(COUNTER_VAR).and_then(std::ffi::OsStr::to_str)?;
    if value.is_empty() {
        return None;
    }
    Some(matches!(
        value.to_ascii_lowercase().as_str(),
        "1" | "true" | "yes" | "on"
    ))
}

/// Whether the counter is switched on for `home` in `env`: the variable if it forces a
/// state, else the presence of the marker (one `stat`).
pub(crate) fn enabled(env: &Env, home: &Path) -> bool {
    forced(env).unwrap_or_else(|| std::fs::metadata(marker_path(home)).is_ok())
}

/// The log under `home`.
pub(crate) fn log_path(home: &Path) -> PathBuf {
    home.join("native").join("invocations.log")
}

/// The stable bucket an argv counts under: its catalog operation when its leading words
/// name one, else `--version`, `help` or `unrecognised`.
pub(crate) fn operation_of(args: &[OsString]) -> String {
    let words: Vec<String> = args
        .iter()
        .map(|a| a.to_string_lossy().into_owned())
        .collect();
    if matches!(words.as_slice(), [flag] if flag == "--version" || flag == "-V") {
        return "--version".into();
    }
    if words.iter().any(|w| w == "--help" || w == "-h") {
        return "help".into();
    }
    // A routed `bh --hive <hive> bd ...` / `bh -a bd ...` counts under the command it routes.
    let words = match crate::native::argv::routing(&words) {
        Ok((_, rest)) => rest,
        Err(_) => &words[..],
    };
    if words.first().is_none_or(|w| w.starts_with('-')) {
        return "unrecognised".into();
    }
    let (node, _) = crate::catalog::tree().walk(words);
    node.target
        .map_or("unrecognised", |target| target.operation.name)
        .into()
}

/// One log line (without the newline) for an answer.
pub(crate) fn format_line(now: u64, handled: &Handled, operation: &str) -> String {
    let (kind, reason) = match handled {
        Handled::Done(_) => ("native", "-".to_string()),
        Handled::Delegate(why) => (
            "delegated",
            why.chars()
                .map(|c| {
                    if c.is_whitespace() || c.is_control() {
                        '_'
                    } else {
                        c
                    }
                })
                .take(80)
                .collect(),
        ),
    };
    format!("1\t{now}\t{kind}\t{operation}\t{reason}")
}

/// Appends `line` and a newline to `path`, rotating a log that has reached `cap`. Does
/// nothing (and succeeds) when `path` exists and is not a regular file.
pub(crate) fn append(path: &Path, line: &str, cap: u64) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    if !appendable(path)? {
        return Ok(());
    }
    let mut file = open_append(path)?;
    if file.metadata()?.len() >= cap {
        let mut rotated = path.as_os_str().to_owned();
        rotated.push(".1");
        std::fs::rename(path, rotated)?;
        if !appendable(path)? {
            return Ok(());
        }
        file = open_append(path)?;
    }
    // One write call: with O_APPEND the kernel places it atomically at the end.
    file.write_all(format!("{line}\n").as_bytes())
}

/// True when `path` is missing or a regular file (not a symlink, FIFO, device or
/// directory).
fn appendable(path: &Path) -> std::io::Result<bool> {
    match std::fs::symlink_metadata(path) {
        Ok(meta) => Ok(meta.file_type().is_file()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(true),
        Err(e) => Err(e),
    }
}

fn open_append(path: &Path) -> std::io::Result<std::fs::File> {
    let mut options = OpenOptions::new();
    options.append(true).create(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        // Never block on a path that turned into a FIFO between the check and the open.
        options.custom_flags(i32::try_from(rustix::fs::OFlags::NONBLOCK.bits()).unwrap_or(0));
    }
    options.open(path)
}

/// Records one invocation when the counter is on. Never fails, never prints.
pub(crate) fn record(env: &Env, args: &[OsString], handled: &Handled) {
    let Some(home) = crate::home::bh_home(&|name| env.get(name).map(OsString::from)) else {
        return;
    };
    if !enabled(env, &home) {
        return;
    }
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs());
    let line = format_line(now, handled, &operation_of(args));
    let _ = append(&log_path(&home), &line, MAX_LOG_BYTES);
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;
    use crate::native::Finished;

    fn args(words: &[&str]) -> Vec<OsString> {
        words.iter().map(OsString::from).collect()
    }

    fn scratch(name: &str) -> PathBuf {
        // Under the target directory (the test binary lives in `target/<profile>/deps`),
        // not `std::env::temp_dir()`, which is RAM on the factory.
        let exe = std::env::current_exe().unwrap();
        let base = exe
            .parent()
            .and_then(Path::parent)
            .unwrap()
            .join("counter-scratch");
        let dir = base.join(format!("{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn the_variable_overrides_and_the_marker_decides_when_it_is_unset() {
        let home = scratch("switch");
        let unset = Env::of(&[]);
        assert!(!enabled(&unset, &home), "no marker is off");
        std::fs::create_dir_all(home.join("native")).unwrap();
        std::fs::write(marker_path(&home), b"").unwrap();
        assert!(enabled(&unset, &home), "a marker is on");
        assert!(
            enabled(&Env::of(&[(COUNTER_VAR, "")]), &home),
            "empty defers"
        );
        for on in ["1", "true", "TRUE", "Yes", "on"] {
            assert!(enabled(&Env::of(&[(COUNTER_VAR, on)]), &home), "{on:?}");
        }
        for off in ["0", "false", "no", "OFF", "2", "enabled"] {
            assert!(!enabled(&Env::of(&[(COUNTER_VAR, off)]), &home), "{off:?}");
        }
        std::fs::remove_file(marker_path(&home)).unwrap();
        for on in ["1", "true", "yes", "on"] {
            assert!(enabled(&Env::of(&[(COUNTER_VAR, on)]), &home), "{on:?}");
        }
        assert!(!enabled(&Env::of(&[(COUNTER_VAR, "0")]), &home));
        let _ = std::fs::remove_dir_all(home);
    }

    #[test]
    fn only_a_missing_path_or_a_regular_file_is_appendable() {
        let dir = scratch("kinds");
        assert!(appendable(&dir.join("missing")).unwrap());
        std::fs::write(dir.join("file"), b"x").unwrap();
        assert!(appendable(&dir.join("file")).unwrap());
        assert!(!appendable(&dir).unwrap(), "a directory");
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(dir.join("file"), dir.join("link")).unwrap();
            assert!(!appendable(&dir.join("link")).unwrap(), "a symlink");
            // The log is left untouched when the path is not appendable.
            append(&dir.join("link"), "line", 1 << 20).unwrap();
            assert_eq!(std::fs::read(dir.join("file")).unwrap(), b"x");
        }
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn operations_bucket_stably() {
        assert_eq!(operation_of(&args(&["--version"])), "--version");
        assert_eq!(operation_of(&args(&["-V"])), "--version");
        assert_eq!(
            operation_of(&args(&["config", "get", "k", "--help"])),
            "help"
        );
        assert_eq!(operation_of(&args(&[])), "unrecognised");
        assert_eq!(operation_of(&args(&["--hive", "h", "x"])), "unrecognised");
        assert_eq!(operation_of(&args(&["--hive", "h", "bd", "show"])), "bd");
        assert_eq!(operation_of(&args(&["-a", "bd", "list"])), "bd");
        assert_eq!(operation_of(&args(&["-a", "-a", "bd"])), "unrecognised");
        assert_eq!(operation_of(&args(&["no-such-command"])), "unrecognised");
        assert_eq!(operation_of(&args(&["config", "get", "k"])), "config.get");
        assert_eq!(operation_of(&args(&["work", "claim", "b"])), "work.claim");
    }

    #[test]
    fn a_line_names_the_kind_the_operation_and_a_one_token_reason() {
        let done = Handled::Done(Finished::default());
        assert_eq!(
            format_line(7, &done, "config.get"),
            "1\t7\tnative\tconfig.get\t-"
        );
        let why = Handled::Delegate("a help\ttoken `x`");
        assert_eq!(
            format_line(7, &why, "help"),
            "1\t7\tdelegated\thelp\ta_help_token_`x`"
        );
        let long = Handled::Delegate("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx");
        assert!(format_line(7, &long, "help").len() < 120);
    }

    #[test]
    fn records_append_and_the_log_rotates_at_the_cap() {
        let dir = scratch("rotate");
        let log = log_path(&dir);
        append(&log, "one", 1 << 20).unwrap();
        append(&log, "two", 1 << 20).unwrap();
        assert_eq!(std::fs::read_to_string(&log).unwrap(), "one\ntwo\n");
        append(&log, "three", 4).unwrap();
        assert_eq!(std::fs::read_to_string(&log).unwrap(), "three\n");
        let mut old = log.as_os_str().to_owned();
        old.push(".1");
        assert_eq!(std::fs::read_to_string(old).unwrap(), "one\ntwo\n");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn off_writes_nothing_and_on_writes_under_bh_home() {
        let dir = scratch("record");
        let home = dir.to_str().unwrap();
        let done = Handled::Done(Finished::default());
        record(&Env::of(&[("BH_HOME", home)]), &args(&["--version"]), &done);
        assert!(!dir.join("native").exists(), "off must not create anything");
        let on = Env::of(&[("BH_HOME", home), (COUNTER_VAR, "1")]);
        record(&on, &args(&["--version"]), &done);
        std::fs::remove_file(log_path(&dir)).unwrap();
        // The marker alone switches it on for this home.
        std::fs::write(marker_path(&dir), b"").unwrap();
        record(&Env::of(&[("BH_HOME", home)]), &args(&["--version"]), &done);
        let text = std::fs::read_to_string(log_path(&dir)).unwrap();
        assert!(text.ends_with("\tnative\t--version\t-\n"), "{text}");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn an_unwritable_log_is_swallowed() {
        let dir = scratch("blocked");
        // `native` is a file, so the directory cannot be created.
        std::fs::write(dir.join("native"), b"x").unwrap();
        let on = Env::of(&[("BH_HOME", dir.to_str().unwrap()), (COUNTER_VAR, "1")]);
        record(
            &on,
            &args(&["config", "get", "k"]),
            &Handled::Delegate("why"),
        );
        assert_eq!(std::fs::read(dir.join("native")).unwrap(), b"x");
        let _ = std::fs::remove_dir_all(dir);
    }
}
