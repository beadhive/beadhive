//! Is this host a frame? Decided from local files only, with no HQ, network or catalog
//! I/O (Rust ADR A13).
//!
//! A frame grant lives in HQ, but enrolment leaves a durable local marker: a non-empty
//! `host.frame_id` in the HOST config, which is what the payload's own local check reads
//! (`beadhive.host.frame_binding`, "the durable frame enrollment marker; never use a
//! fleet cache"). The HOST config is `$BH_CONFIG` (legacy `$WS_CONFIG`) when set, else
//! `$BH_HOME/config.yaml`, as `beadhive.config_paths.config_path` resolves it.
//!
//! The check is a conservative scan rather than a YAML parser: `frame_id` is a key only
//! under `host` in the config contract, so any `frame_id:` with a value other than an
//! empty one (`""`, `''`, `~`, `null`, nothing) marks a frame. It fails closed: a config
//! that exists but cannot be read counts as a frame, so switch and rollback refuse rather
//! than act on a host that may hold a grant. An enrolled frame whose grant HQ has since
//! revoked also refuses; enrolment is the marker, and un-enrolling clears it.

use std::ffi::OsString;
use std::path::{Path, PathBuf};

use crate::home::expand_tilde;

/// The answer and how it was reached, for `status`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FrameCheck {
    /// True when switch and rollback must refuse.
    pub frame: bool,
    /// The HOST config the answer came from.
    pub config: PathBuf,
    /// Why, in one line.
    pub why: String,
}

/// The HOST config path for `home`.
#[must_use]
pub fn host_config_path(home: &Path, var: &dyn Fn(&str) -> Option<OsString>) -> PathBuf {
    ["BH_CONFIG", "WS_CONFIG"]
        .into_iter()
        .find_map(|name| var(name).filter(|v| !v.is_empty()))
        .map_or_else(
            || home.join("config.yaml"),
            |v| expand_tilde(PathBuf::from(v)),
        )
}

/// Decides whether this host is a frame.
#[must_use]
pub fn detect(home: &Path, var: &dyn Fn(&str) -> Option<OsString>) -> FrameCheck {
    let config = host_config_path(home, var);
    match std::fs::read(&config) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => FrameCheck {
            frame: false,
            why: "no HOST config, so no frame enrolment".to_string(),
            config,
        },
        Err(e) => FrameCheck {
            frame: true,
            why: format!("the HOST config cannot be read ({e}); treated as a frame (fail closed)"),
            config,
        },
        Ok(bytes) => {
            let text = String::from_utf8_lossy(&bytes);
            match enrolled_frame_id(&text) {
                Some(id) => FrameCheck {
                    frame: true,
                    why: format!("host.frame_id is set ({id})"),
                    config,
                },
                None => FrameCheck {
                    frame: false,
                    why: "host.frame_id is not set".to_string(),
                    config,
                },
            }
        }
    }
}

/// The first non-empty `frame_id` value in `text`, if any.
#[must_use]
pub fn enrolled_frame_id(text: &str) -> Option<String> {
    let mut rest = text;
    while let Some(at) = rest.find("frame_id") {
        let before = rest.get(..at).and_then(|b| b.chars().next_back());
        let after = rest.get(at + "frame_id".len()..).unwrap_or_default();
        rest = after;
        // A longer key (`my_frame_id`) is not this key; a quote before it is fine.
        if before.is_some_and(|c| c.is_ascii_alphanumeric() || c == '_') {
            continue;
        }
        let after = after.strip_prefix(['"', '\'']).unwrap_or(after);
        let Some(value) = after.trim_start_matches([' ', '\t']).strip_prefix(':') else {
            continue;
        };
        let line = value.split(['\n', '\r']).next().unwrap_or_default();
        // A flow mapping ends the value at `,` or `}`; a comment at ` #`.
        let line = line.split([',', '}']).next().unwrap_or_default();
        let line = line.split(" #").next().unwrap_or_default().trim();
        let unquoted = line.trim_matches(['"', '\'']).trim();
        if !matches!(unquoted, "" | "~" | "null" | "Null" | "NULL") {
            return Some(unquoted.to_string());
        }
    }
    None
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn an_enrolled_frame_id_marks_a_frame_and_empty_values_do_not() {
        assert_eq!(
            enrolled_frame_id("host:\n  frame_id: frame-a\n  lease: {}\n").as_deref(),
            Some("frame-a")
        );
        assert_eq!(
            enrolled_frame_id("host: {frame_id: \"f1\", instance_ref: x}\n").as_deref(),
            Some("f1")
        );
        assert_eq!(
            enrolled_frame_id("host:\n  \"frame_id\": 'f2' # enrolled\n").as_deref(),
            Some("f2")
        );
        for empty in [
            "host:\n  frame_id: \"\"\n",
            "host:\n  frame_id: ''\n",
            "host:\n  frame_id:\n  instance_ref: x\n",
            "host:\n  frame_id: ~\n",
            "host:\n  frame_id: null # not enrolled\n",
            "host:\n  my_frame_id: x\n",
            "otel:\n  endpoint: x\n",
            "",
        ] {
            assert_eq!(enrolled_frame_id(empty), None, "{empty:?}");
        }
    }

    #[test]
    fn the_host_config_follows_bh_config_then_the_home() {
        let none = |_: &str| None;
        assert_eq!(
            host_config_path(Path::new("/h"), &none),
            Path::new("/h/config.yaml")
        );
        let set = |name: &str| (name == "WS_CONFIG").then(|| OsString::from("/c.yaml"));
        assert_eq!(
            host_config_path(Path::new("/h"), &set),
            Path::new("/c.yaml")
        );
    }

    #[test]
    fn a_missing_config_is_not_a_frame_and_an_unreadable_one_is() {
        let root = std::env::temp_dir().join(format!("bh-frame-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let none = |_: &str| None;
        assert!(!detect(&root, &none).frame);
        std::fs::write(root.join("config.yaml"), "host:\n  frame_id: f\n").unwrap();
        assert!(detect(&root, &none).frame);
        // A directory where the file belongs cannot be read: fail closed.
        std::fs::remove_file(root.join("config.yaml")).unwrap();
        std::fs::create_dir(root.join("config.yaml")).unwrap();
        let check = detect(&root, &none);
        assert!(check.frame, "{check:?}");
        std::fs::remove_dir_all(root).unwrap();
    }
}
