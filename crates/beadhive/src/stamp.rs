//! The version stamp, `.bh-stamp`, that the shim writes into a payload environment it has
//! verified (ADR Decision 6 as amended by A5).
//!
//! It is a small `key=value` text file, one key per line, so the warm path reads it with
//! no parser dependency and no Python:
//!
//! ```text
//! format=1
//! package=0.43.0
//! wire=2.39.0
//! python=3.12
//! record=lib/python3.12/site-packages/beadhive-0.43.0.dist-info/RECORD
//! record_size=48213
//! record_mtime_ns=1764707045123456789
//! hash=sha256:<hex digest of RECORD>
//! ```
//!
//! `package` and `wire` are what the payload itself reported when the stamp was written.
//! `record` is the payload's dist-info `RECORD`, relative to the environment when it lies
//! inside it; `record_size` and `record_mtime_ns` are its size and modification time
//! then, and `hash` its sha256. Unknown keys are ignored, so a later format can add
//! lines; a missing key or another `format` makes the stamp unreadable, which the shim
//! treats as no stamp at all (it asks the payload again).

use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;
use std::{fs, io};

use sha2::{Digest, Sha256};

/// The stamp's file name inside a payload environment.
pub(crate) const STAMP_FILE: &str = ".bh-stamp";

/// Present while an environment is being built; an environment holding it is rebuilt.
pub(crate) const INSTALLING_MARKER: &str = ".installing";

const FORMAT: &str = "1";

/// What the shim knows about the `RECORD` file without reading it: one `stat`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct RecordState {
    pub(crate) size: u64,
    pub(crate) mtime_ns: u128,
}

impl RecordState {
    /// The size and modification time of `path`, or `None` if it cannot be read.
    pub(crate) fn of(path: &Path) -> Option<Self> {
        let meta = fs::metadata(path).ok()?;
        let mtime_ns = meta
            .modified()
            .ok()?
            .duration_since(UNIX_EPOCH)
            .ok()?
            .as_nanos();
        Some(Self {
            size: meta.len(),
            mtime_ns,
        })
    }
}

/// The sha256 of the file at `path`, as `sha256:<hex>`.
pub(crate) fn record_hash(path: &Path) -> io::Result<String> {
    let digest = Sha256::digest(fs::read(path)?);
    let mut hex = String::with_capacity(7 + digest.len() * 2);
    hex.push_str("sha256:");
    for byte in digest {
        // Writing to a String cannot fail.
        let _ = write!(hex, "{byte:02x}");
    }
    Ok(hex)
}

/// A parsed `.bh-stamp`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Stamp {
    pub(crate) package: String,
    pub(crate) wire: String,
    pub(crate) python: String,
    /// As stored: relative to the environment, or absolute.
    pub(crate) record: PathBuf,
    pub(crate) state: RecordState,
    pub(crate) hash: String,
}

impl Stamp {
    /// The stamp's text.
    pub(crate) fn render(&self) -> String {
        format!(
            "format={FORMAT}\npackage={}\nwire={}\npython={}\nrecord={}\nrecord_size={}\nrecord_mtime_ns={}\nhash={}\n",
            self.package,
            self.wire,
            self.python,
            self.record.display(),
            self.state.size,
            self.state.mtime_ns,
            self.hash
        )
    }

    /// Parses a stamp; `None` when it is not a complete format-1 stamp.
    pub(crate) fn parse(text: &str) -> Option<Self> {
        let get = |key: &str| {
            text.lines()
                .filter_map(|line| line.split_once('='))
                .find(|(k, _)| *k == key)
                .map(|(_, v)| v)
                .filter(|v| !v.is_empty())
        };
        if get("format")? != FORMAT {
            return None;
        }
        Some(Self {
            package: get("package")?.to_string(),
            wire: get("wire")?.to_string(),
            python: get("python")?.to_string(),
            record: PathBuf::from(get("record")?),
            state: RecordState {
                size: get("record_size")?.parse().ok()?,
                mtime_ns: get("record_mtime_ns")?.parse().ok()?,
            },
            hash: get("hash")?.to_string(),
        })
    }

    /// The stamp in `env`, or `None` when it is missing or unreadable.
    pub(crate) fn read(env: &Path) -> Option<Self> {
        Self::parse(&fs::read_to_string(env.join(STAMP_FILE)).ok()?)
    }

    /// Writes the stamp into `env` atomically (a temporary file, then a rename).
    pub(crate) fn write(&self, env: &Path) -> io::Result<()> {
        let tmp = env.join(format!("{STAMP_FILE}.tmp"));
        fs::write(&tmp, self.render())?;
        fs::rename(&tmp, env.join(STAMP_FILE))
    }

    /// The `RECORD` file this stamp describes, for the environment at `env`.
    pub(crate) fn record_path(&self, env: &Path) -> PathBuf {
        env.join(&self.record)
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    fn sample() -> Stamp {
        Stamp {
            package: "0.43.0".into(),
            wire: "2.39.0".into(),
            python: "3.12".into(),
            record: PathBuf::from("lib/python3.12/site-packages/beadhive-0.43.0.dist-info/RECORD"),
            state: RecordState {
                size: 12,
                mtime_ns: 1_764_707_045_123_456_789,
            },
            hash: "sha256:00ff".into(),
        }
    }

    #[test]
    fn a_stamp_round_trips() {
        assert_eq!(Stamp::parse(&sample().render()), Some(sample()));
    }

    #[test]
    fn unknown_keys_are_ignored() {
        let text = format!("{}extra=1\n", sample().render());
        assert_eq!(Stamp::parse(&text), Some(sample()));
    }

    #[test]
    fn an_incomplete_or_foreign_stamp_is_unreadable() {
        let full = sample().render();
        for key in [
            "format",
            "package",
            "wire",
            "python",
            "record",
            "record_size",
            "record_mtime_ns",
            "hash",
        ] {
            let prefix = format!("{key}=");
            let without = full
                .lines()
                .filter(|l| !l.starts_with(&prefix))
                .collect::<Vec<_>>()
                .join("\n");
            assert_eq!(Stamp::parse(&without), None, "without {key}");
        }
        assert_eq!(Stamp::parse(&full.replace("format=1", "format=2")), None);
        assert_eq!(
            Stamp::parse(&full.replace("record_size=12", "record_size=x")),
            None
        );
        assert_eq!(Stamp::parse(""), None);
    }

    #[test]
    fn the_hash_is_the_sha256_of_the_file() {
        let dir = std::env::temp_dir().join(format!("beadhive-stamp-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("RECORD");
        fs::write(&file, "abc").unwrap();
        assert_eq!(
            record_hash(&file).unwrap(),
            "sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        let state = RecordState::of(&file).unwrap();
        assert_eq!(state.size, 3);
        fs::remove_dir_all(&dir).unwrap();
    }
}
