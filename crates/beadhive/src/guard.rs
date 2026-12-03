//! The shim's loop guard: a shim installed (by copy or link) where the payload's entry
//! point should be would otherwise run itself forever.
//!
//! - After `exec` the pid is unchanged, so the shim stores its pid in [`LOOP_GUARD_VAR`]
//!   and a shim that finds its own pid there has been exec'd by itself, through copies no
//!   file identity check can match.
//! - A spawn changes the pid, so that guard never fires across a spawn (F3, bh-42b8ob,
//!   and the whole of Windows). A spawning shim instead carries the file identities of
//!   every shim already on the chain, `spawn:<id>,<id>…`, and refuses to run when its own
//!   identity is already listed, or when the chain is longer than [`MAX_HOPS`]. The cap
//!   is the backstop where an identity cannot be read (a hard link on Windows has a
//!   different path and no stable id in `std`).
//!
//! The payload clears the variable at startup, so a payload that legitimately runs `bh`
//! again starts a fresh chain.

use std::path::Path;

/// The environment variable the guard travels in.
pub const LOOP_GUARD_VAR: &str = "BH_SHIM_EXEC_PID";

/// The longest chain of spawning shims allowed before the shim refuses. A real install
/// has one hop (the shim, then the payload); eight leaves room for a wrapper or two.
pub const MAX_HOPS: usize = 8;

const SPAWN_PREFIX: &str = "spawn:";

/// Why the shim refuses to forward.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum Loop {
    /// This process image was exec'd by itself (same pid in the guard).
    ExecedItself,
    /// This very file already forwarded on the way here (spawn chain).
    Revisited,
    /// The spawn chain is longer than [`MAX_HOPS`].
    TooDeep,
}

/// A file's identity, stable across hardlinks where the platform lets `std` see it: the
/// device and inode on Unix, the canonical path elsewhere (lower-cased, since Windows
/// paths are case-insensitive).
#[must_use]
pub(crate) fn identity(path: &Path) -> Option<String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let meta = path.metadata().ok()?;
        Some(format!("{}.{}", meta.dev(), meta.ino()))
    }
    #[cfg(not(unix))]
    {
        let canonical = path.canonicalize().ok()?;
        Some(
            canonical
                .to_string_lossy()
                .to_lowercase()
                .replace(',', "%2c"),
        )
    }
}

fn chain(value: &str) -> Vec<&str> {
    value
        .strip_prefix(SPAWN_PREFIX)
        .map(|ids| ids.split(',').filter(|id| !id.is_empty()).collect())
        .unwrap_or_default()
}

/// Decides whether this shim, with pid `pid` and file identity `own`, may forward.
#[must_use]
pub(crate) fn check(value: Option<&str>, pid: &str, own: Option<&str>) -> Option<Loop> {
    let value = value?;
    if value == pid {
        return Some(Loop::ExecedItself);
    }
    let seen = chain(value);
    if own.is_some_and(|own| seen.contains(&own)) {
        return Some(Loop::Revisited);
    }
    (seen.len() >= MAX_HOPS).then_some(Loop::TooDeep)
}

/// The guard value a spawning shim hands its child: the chain so far plus this shim.
#[must_use]
pub(crate) fn spawn_value(value: Option<&str>, own: Option<&str>) -> String {
    let mut ids: Vec<&str> = value.map(chain).unwrap_or_default();
    ids.push(own.unwrap_or("?"));
    format!("{SPAWN_PREFIX}{}", ids.join(","))
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn a_clear_environment_passes() {
        assert_eq!(check(None, "10", Some("a")), None);
        assert_eq!(check(Some("11"), "10", Some("a")), None); // another shim's exec pid
    }

    #[test]
    fn the_exec_guard_matches_the_pid() {
        assert_eq!(check(Some("10"), "10", Some("a")), Some(Loop::ExecedItself));
    }

    #[test]
    fn a_spawn_chain_refuses_a_revisited_identity() {
        let v = spawn_value(None, Some("a"));
        assert_eq!(v, "spawn:a");
        assert_eq!(check(Some(&v), "10", Some("b")), None);
        let v = spawn_value(Some(&v), Some("b"));
        assert_eq!(v, "spawn:a,b");
        assert_eq!(check(Some(&v), "10", Some("a")), Some(Loop::Revisited));
        assert_eq!(check(Some(&v), "10", Some("b")), Some(Loop::Revisited));
        assert_eq!(check(Some(&v), "10", Some("c")), None);
    }

    #[test]
    fn the_hop_cap_is_the_backstop_when_no_identity_is_readable() {
        let mut v = None;
        for _ in 0..MAX_HOPS {
            assert_eq!(check(v.as_deref(), "10", None), None);
            v = Some(spawn_value(v.as_deref(), None));
        }
        assert_eq!(check(v.as_deref(), "10", None), Some(Loop::TooDeep));
    }

    #[test]
    fn identity_of_a_hard_link_is_the_same_file() {
        let dir = std::env::temp_dir().join(format!("bh-guard-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let (a, b) = (dir.join("a"), dir.join("b"));
        std::fs::write(&a, "x").unwrap();
        std::fs::hard_link(&a, &b).unwrap();
        let c = dir.join("c");
        std::fs::write(&c, "x").unwrap();
        if cfg!(unix) {
            assert_eq!(identity(&a), identity(&b));
        }
        assert_ne!(identity(&a), identity(&c));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
