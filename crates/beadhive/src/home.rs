//! Where things live: the platform-directories layer (ADR Decision 2, item 2).
//!
//! Nothing here concatenates a hard-coded `/` or an XDG-only location. The home directory
//! comes from the `dirs` crate (`$HOME`, then the password database on Unix; the profile
//! folder on Windows), and the payload environment's own layout (`bin` or `Scripts`, the
//! executable suffix) from the target platform.

use std::env;
use std::ffi::OsString;
use std::path::{Component, Path, PathBuf};

/// The `~/.beadhive/` layout contract's root, resolved as the payload resolves it
/// (`beadhive.config_paths.home`): a non-empty `$BH_HOME`, else a non-empty legacy
/// `$WS_HOME`, with a leading `~` expanded; else `.beadhive` in the home directory.
/// `None` only when no variable is set and there is no home directory.
pub(crate) fn bh_home(var: &dyn Fn(&str) -> Option<OsString>) -> Option<PathBuf> {
    for name in ["BH_HOME", "WS_HOME"] {
        if let Some(value) = var(name).filter(|v| !v.is_empty()) {
            return Some(expand_tilde(PathBuf::from(value)));
        }
    }
    dirs::home_dir().map(|home| home.join(".beadhive"))
}

/// `~` and `~/rest` expand to the home directory, as Python's `expanduser` does; anything
/// else (`~user` included) is kept as given.
pub(crate) fn expand_tilde(path: PathBuf) -> PathBuf {
    let mut parts = path.components();
    match parts.next() {
        Some(Component::Normal(first)) if first == "~" => match dirs::home_dir() {
            Some(home) => home.join(parts.as_path()),
            None => path,
        },
        _ => path,
    }
}

/// `<home>/payload`: one environment per payload version beneath it.
pub(crate) fn payload_root(home: &Path) -> PathBuf {
    home.join("payload")
}

/// `<home>/tools/uv`: the downloaded, verified uv (`uv-download` only).
#[cfg(feature = "uv-download")]
pub(crate) fn uv_dir(home: &Path) -> PathBuf {
    home.join("tools").join("uv")
}

/// The directory of a payload environment's executables.
pub(crate) fn bin_dir(env: &Path) -> PathBuf {
    env.join(if cfg!(windows) { "Scripts" } else { "bin" })
}

/// The executable `name` in a payload environment.
pub(crate) fn executable(env: &Path, name: &str) -> PathBuf {
    bin_dir(env).join(format!("{name}{}", env::consts::EXE_SUFFIX))
}

/// The payload environment's Python interpreter.
pub(crate) fn python(env: &Path) -> PathBuf {
    executable(env, "python")
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    fn vars<'a>(pairs: &'a [(&'a str, &'a str)]) -> impl Fn(&str) -> Option<OsString> + 'a {
        move |name| {
            pairs
                .iter()
                .find(|(k, _)| *k == name)
                .map(|(_, v)| OsString::from(v))
        }
    }

    #[test]
    fn bh_home_wins_then_ws_home_then_the_home_directory() {
        assert_eq!(
            bh_home(&vars(&[("BH_HOME", "/a"), ("WS_HOME", "/b")])),
            Some(PathBuf::from("/a"))
        );
        assert_eq!(
            bh_home(&vars(&[("BH_HOME", ""), ("WS_HOME", "/b")])),
            Some(PathBuf::from("/b"))
        );
        assert_eq!(
            bh_home(&vars(&[])),
            dirs::home_dir().map(|h| h.join(".beadhive"))
        );
    }

    #[test]
    fn a_leading_tilde_is_the_home_directory() {
        let Some(home) = dirs::home_dir() else {
            return;
        };
        assert_eq!(
            bh_home(&vars(&[("BH_HOME", "~/bh")])),
            Some(home.join("bh"))
        );
        assert_eq!(bh_home(&vars(&[("BH_HOME", "~")])), Some(home));
        assert_eq!(
            bh_home(&vars(&[("BH_HOME", "~other/bh")])),
            Some(PathBuf::from("~other/bh"))
        );
    }

    #[test]
    fn payload_versions_sit_side_by_side_under_the_payload_root() {
        let root = payload_root(Path::new("home"));
        assert_eq!(root, Path::new("home").join("payload"));
        let python = python(&root.join("1.0.0"));
        assert!(python.starts_with(Path::new("home").join("payload").join("1.0.0")));
        assert_eq!(python.file_stem().and_then(|s| s.to_str()), Some("python"));
    }
}
