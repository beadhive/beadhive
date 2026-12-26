//! Whether Python's startup would print its unpublished-state line
//! (`_warn_unpublished_state_best_effort`, `state_unpublished.banner`; bh-hoxky7.3).
//!
//! Python's rule, from the same push log and markers:
//!
//! - a store's failure streak starts at its first failed push after its last successful
//!   one, and a success ends it;
//! - a pending marker (`<home>/run/state-push/<store>.flush.json`) that no success at or
//!   after its `since` covers counts from that time;
//! - the line prints when any of these is at least the threshold old.
//!
//! Only the log's last [`TAIL_BYTES`] are read, and when that is not the whole file the
//! first line of what was read is dropped, whole or not: what Python does not read cannot
//! make it print.
//!
//! The port may delegate where Python stays silent, never the other way round. So it
//! delegates on whatever it cannot judge as Python does: a log or marker it cannot read,
//! a line holding a push failure's mark in another shape than `state_push.record` writes,
//! a last line that is not finished, a log that changes size while it is read. One other
//! shape is skipped, not doubted: a failed push written before the store key was added
//! ([`storeless_failure`]).

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

use serde_json::Value;

/// Why the lookup delegates when Python would print the line.
pub(super) const MAY_PRINT: &str = "unpublished state Python's startup may report";
/// Why the lookup delegates when the port cannot tell whether Python would.
pub(super) const UNJUDGED: &str = "a push log or marker the reader cannot judge as Python does";

/// `state_unpublished.LOG_NAME` under `<home>/logs`.
pub const LOG: [&str; 2] = ["logs", "state-push.log"];
/// `state_unpublished.TAIL_BYTES`.
pub const TAIL_BYTES: u64 = 256 * 1024;
/// `state_unpublished.default_marker_dir` under the home.
pub const MARKERS: [&str; 2] = ["run", "state-push"];
/// `state_unpublished.FLUSH_SUFFIX`.
pub const MARKER_SUFFIX: &str = ".flush.json";
/// `state_unpublished.threshold_seconds` of a config with no `hive.sync`: two default
/// push intervals of 5 minutes.
pub const DEFAULT_AFTER_S: u32 = 600;
/// `state_unpublished._LINE`, which [`push_line`] reads a stricter form of. The parity
/// test compares it with Python's, so a change there is noticed here.
pub const PYTHON_LINE: &str = r"^(?P<at>\S+) pid=\d+ (?P<mark>✓|⚠) state push(?:ed| failed).*? store=(?P<store>[0-9a-f]+)(?:: (?P<error>.*))?$";

/// What every failed push `_LINE` can match holds.
const FAILURE_MARK: &str = "⚠ state push";
/// `_stamp()`: `d` stands for a digit.
const STAMP: &[u8] = b"dddd-dd-ddTdd:dd:dd+00:00";
/// Python rounds a marker's `since` to the microsecond.
const MICROSECOND: f64 = 1e-6;
/// Markers are one per store; far past that is doubt.
const MAX_MARKERS: usize = 256;
/// A marker holds two times and a hive id.
const MAX_MARKER_BYTES: u64 = 4096;

/// Why Python, run at `now` (epoch seconds) on the effective config `doc`, might print
/// the line; `Ok` when it prints none.
pub(super) fn check(home: &Path, doc: &Value, now: f64) -> Result<(), &'static str> {
    let Some(after) = threshold(doc) else {
        return Ok(());
    };
    let cutoff = now - f64::from(after) + MICROSECOND;
    // Markers first, then the log, as `state_unpublished.current` reads them: a marker a
    // push settles meanwhile has its success line in the log already.
    let pending = markers(&under(home, MARKERS))?;
    let tail = tail(&under(home, LOG))?;
    judge(&tail, &pending, cutoff)
}

/// The age at which Python reports unpublished state, `None` when the line is `off`. With
/// a `hive.sync` section, whose intervals this port does not resolve, any age: per-hive
/// sections only ever raise Python's threshold above the default.
fn threshold(doc: &Value) -> Option<u32> {
    let sync = doc.pointer("/hive/sync").filter(|sync| !sync.is_null());
    let off = sync
        .and_then(|sync| sync.get("unpublished_after"))
        .and_then(Value::as_str)
        .is_some_and(|v| {
            v.is_ascii()
                && v.trim_matches(super::entry::py_space)
                    .eq_ignore_ascii_case("off")
        });
    if off {
        None
    } else if sync.is_some() {
        Some(0)
    } else {
        Some(DEFAULT_AFTER_S)
    }
}

fn under(home: &Path, parts: [&str; 2]) -> PathBuf {
    parts
        .iter()
        .fold(home.to_path_buf(), |path, part| path.join(part))
}

/// The unpushed markers: store key and `since`.
fn markers(dir: &Path) -> Result<Vec<(String, f64)>, &'static str> {
    let listing = match fs::read_dir(dir) {
        Ok(listing) => listing,
        Err(error) if super::absent(error.kind()) => return Ok(Vec::new()),
        Err(_) => return Err(UNJUDGED),
    };
    let mut found = Vec::new();
    for item in listing {
        let item = item.map_err(|_| UNJUDGED)?;
        let name = item.file_name();
        let name = name.to_str().ok_or(UNJUDGED)?;
        let Some(store) = name.strip_suffix(MARKER_SUFFIX) else {
            continue;
        };
        if found.len() == MAX_MARKERS {
            return Err(UNJUDGED);
        }
        // Looked at before it is opened: a FIFO would block.
        let meta = fs::metadata(item.path()).map_err(|_| UNJUDGED)?;
        if !meta.is_file() || meta.len() > MAX_MARKER_BYTES {
            return Err(UNJUDGED);
        }
        let body = fs::read(item.path()).map_err(|_| UNJUDGED)?;
        let since = serde_json::from_slice::<Value>(&body)
            .ok()
            .and_then(|marker| marker.get("since")?.as_f64())
            .filter(|since| (0.0..1e11).contains(since))
            .ok_or(UNJUDGED)?;
        found.push((store.to_string(), since));
    }
    Ok(found)
}

/// The log's lines `state_unpublished.read_tail` reads, as one text.
struct Tail {
    text: Vec<u8>,
    /// Whether the text does not start the file, so its first line is dropped.
    cut: bool,
}

fn tail(path: &Path) -> Result<Tail, &'static str> {
    let empty = Tail {
        text: Vec::new(),
        cut: false,
    };
    match fs::metadata(path) {
        Ok(meta) if meta.is_file() => {}
        Err(error) if super::absent(error.kind()) => return Ok(empty),
        _ => return Err(UNJUDGED),
    }
    let mut log = File::open(path).map_err(|_| UNJUDGED)?;
    let size = log.metadata().map_err(|_| UNJUDGED)?.len();
    let start = size.saturating_sub(TAIL_BYTES);
    log.seek(SeekFrom::Start(start)).map_err(|_| UNJUDGED)?;
    let mut text = Vec::new();
    // One byte past the bound shows a log that grew; reading on would not be bounded.
    log.take(TAIL_BYTES + 1)
        .read_to_end(&mut text)
        .map_err(|_| UNJUDGED)?;
    let whole = u64::try_from(text.len()) == Ok(size - start);
    let finished = text.last().is_none_or(|byte| *byte == b'\n');
    if !whole || !finished {
        return Err(UNJUDGED);
    }
    Ok(Tail {
        text,
        cut: start > 0,
    })
}

/// Where `str.splitlines` breaks a line.
fn line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
    )
}

fn judge(tail: &Tail, pending: &[(String, f64)], cutoff: f64) -> Result<(), &'static str> {
    let text = String::from_utf8_lossy(&tail.text);
    let mut lines = text.split(line_break);
    if tail.cut {
        lines.next();
    }
    // The start of each store's failure streak, and its last success.
    let mut failing: BTreeMap<&str, f64> = BTreeMap::new();
    let mut succeeded: BTreeMap<&str, f64> = BTreeMap::new();
    for line in lines {
        match push_line(line) {
            Some(Push {
                ok: true,
                store,
                at,
            }) => {
                failing.remove(store);
                succeeded.insert(store, at);
            }
            Some(Push {
                ok: false,
                store,
                at,
            }) => {
                failing.entry(store).or_insert(at);
            }
            None if storeless_failure(line) => {}
            None if line.contains(FAILURE_MARK) => return Err(UNJUDGED),
            None => {}
        }
    }
    let uncovered = pending
        .iter()
        .filter(|(store, since)| succeeded.get(store.as_str()).is_none_or(|at| at < since))
        .map(|(_, since)| *since);
    if failing
        .into_values()
        .chain(uncovered)
        .any(|since| since <= cutoff)
    {
        return Err(MAY_PRINT);
    }
    Ok(())
}

/// One push outcome.
/// Whether `line` is a failed push with a stamp and a pid but no ` store=`: the shape
/// written before the store key was added. `_LINE` requires ` store=`, so Python reads
/// nothing from it, however old it is.
fn storeless_failure(line: &str) -> bool {
    line.split_once(" pid=").is_some_and(|(stamp, rest)| {
        let after_pid = rest.trim_start_matches(|c: char| c.is_ascii_digit());
        stamp_seconds(stamp).is_some()
            && after_pid.len() < rest.len()
            && after_pid
                .strip_prefix(" ⚠ state push failed")
                .is_some_and(|message| !message.contains(" store="))
    })
}

struct Push<'a> {
    ok: bool,
    store: &'a str,
    at: f64,
}

/// A line in the shape `state_push.record` writes, read as `_LINE` reads it: every line
/// this takes, Python takes, with the same store and time.
fn push_line(line: &str) -> Option<Push<'_>> {
    let (stamp, rest) = line.split_once(" pid=")?;
    let at = stamp_seconds(stamp)?;
    let after_pid = rest.trim_start_matches(|c: char| c.is_ascii_digit());
    if after_pid.len() == rest.len() {
        return None;
    }
    let (ok, message) = if let Some(message) = after_pid.strip_prefix(" ✓ state pushed") {
        (true, message)
    } else {
        (false, after_pid.strip_prefix(" ⚠ state push failed")?)
    };
    // `.*? store=`: the first `store=` that the rest of the pattern accepts.
    let store = message.match_indices(" store=").find_map(|(found, mark)| {
        let value = message.get(found + mark.len()..)?;
        let after = value.trim_start_matches(|c: char| matches!(c, '0'..='9' | 'a'..='f'));
        let store = value.get(..value.len() - after.len())?;
        let ends = after.is_empty() || after.starts_with(": ");
        (!store.is_empty() && ends).then_some(store)
    })?;
    Some(Push { ok, store, at })
}

/// The epoch seconds of a `_stamp()`.
fn stamp_seconds(stamp: &str) -> Option<f64> {
    let shaped = stamp.len() == STAMP.len()
        && stamp.bytes().zip(STAMP).all(|(byte, want)| match want {
            b'd' => byte.is_ascii_digit(),
            _ => byte == *want,
        });
    // Python takes neither the year 0 nor a leap second; jiff takes both.
    if !shaped || stamp.starts_with("0000") || stamp.get(17..18)? > "5" {
        return None;
    }
    let at = stamp.parse::<jiff::Timestamp>().ok()?;
    Some(at.duration_since(jiff::Timestamp::UNIX_EPOCH).as_secs_f64())
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn at(line: &str) -> Option<(bool, &str, f64)> {
        push_line(line).map(|push| (push.ok, push.store, push.at))
    }

    #[test]
    fn a_line_is_read_only_in_the_shape_record_writes() {
        let ok =
            "1970-01-02T00:00:00+00:00 pid=1 ✓ state pushed in 1s for /p (a store=zz) store=ab";
        assert_eq!(at(ok), Some((true, "ab", 86_400.0)));
        let failed =
            "1970-01-02T00:00:00+00:00 pid=12 ⚠ state push failed for store=0f: x store=cd";
        assert_eq!(at(failed), Some((false, "0f", 86_400.0)));
        for line in [
            "1970-01-02T00:00:00Z pid=1 ✓ state pushed store=ab",
            "1970-01-02T00:00:60+00:00 pid=1 ✓ state pushed store=ab",
            "0000-01-02T00:00:00+00:00 pid=1 ✓ state pushed store=ab",
            "1970-02-30T00:00:00+00:00 pid=1 ✓ state pushed store=ab",
            "1970-01-02T00:00:00+00:00 pid= ✓ state pushed store=ab",
            "1970-01-02T00:00:00+00:00 pid=1 ⚠ state pushed store=ab",
            "1970-01-02T00:00:00+00:00 pid=1 ✓ state pushed store=abz",
            "1970-01-02T00:00:00+00:00 pid=1 ✓ state pushed store=",
        ] {
            assert_eq!(at(line), None, "{line}");
        }
    }

    #[test]
    fn only_a_whole_failure_line_without_a_store_is_skipped() {
        let stamp = "1970-01-02T00:00:00+00:00";
        let old = format!("{stamp} pid=1 ⚠ state push failed after 1.2s for /p (close): x");
        assert!(storeless_failure(&old), "{old}");
        for line in [
            format!("{stamp} pid=1 ⚠ state push failed store=ab: x"),
            format!("{stamp} pid=1 ⚠ state push failed store=zz"),
            format!("{stamp} pid= ⚠ state push failed after 1s"),
            "yesterday pid=1 ⚠ state push failed after 1s".to_string(),
            format!("x {old}"),
            "⚠ state push failed".to_string(),
        ] {
            assert!(!storeless_failure(&line), "{line}");
        }
    }

    #[test]
    fn a_hive_sync_section_is_not_resolved_here() {
        assert_eq!(threshold(&json!({})), Some(DEFAULT_AFTER_S));
        assert_eq!(
            threshold(&json!({"hive": {"sync": null}})),
            Some(DEFAULT_AFTER_S)
        );
        assert_eq!(threshold(&json!({"hive": {"sync": {}}})), Some(0));
        let after = json!({"hive": {"sync": {"unpublished_after": "1h"}}});
        assert_eq!(threshold(&after), Some(0));
        let off = json!({"hive": {"sync": {"unpublished_after": " OFF "}}});
        assert_eq!(threshold(&off), None);
    }
}
