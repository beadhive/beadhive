//! `.inuse`: every process started from a release holds `releases/<v>/.inuse` **shared**
//! for its lifetime, so prune (which needs it exclusive, without waiting) never deletes a
//! release something is running from (docs/HOST-RUNTIME.md, "`.inuse`").
//!
//! The shim takes it before `exec`, without close-on-exec, so the payload it becomes
//! keeps holding it. The `bh-host-launch` subcommands take no `.inuse`: they run no
//! payload, and prune's own exclusive attempt is non-blocking.

use std::fs::{File, OpenOptions, TryLockError};
use std::path::{Path, PathBuf};

use super::fsio::keep_across_exec;

/// The release directory `exe` runs from, when `exe` (links resolved) is
/// `<releases>/<v>/bin/bh` and `releases` is `$BH_HOME/releases` (links resolved too).
#[must_use]
pub fn release_of(exe: &Path, releases: &Path) -> Option<PathBuf> {
    let release = exe.parent()?.parent()?;
    let releases = std::fs::canonicalize(releases).ok()?;
    (release.parent()? == releases).then(|| release.to_path_buf())
}

/// Takes `.inuse` shared in `release` and keeps it across `exec`. `Ok(None)` when the
/// release has no `.inuse` (a layout from before the file existed).
///
/// # Errors
///
/// The release is being pruned (its `.inuse` is held exclusive), or the lock fails.
pub fn hold_for_exec(release: &Path) -> Result<Option<File>, String> {
    let path = release.join(".inuse");
    let file = match OpenOptions::new().read(true).open(&path) {
        Ok(file) => file,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(format!("cannot open {}: {e}", path.display())),
    };
    match file.try_lock_shared() {
        Ok(()) => {}
        Err(TryLockError::WouldBlock) => {
            return Err(format!(
                "release {} is being pruned ({} is held exclusive); run it again through `current`",
                release.display(),
                path.display()
            ));
        }
        Err(TryLockError::Error(e)) => {
            return Err(format!("cannot lock {}: {e}", path.display()));
        }
    }
    keep_across_exec(&file)
        .map_err(|e| format!("cannot keep {} open across exec: {e}", path.display()))?;
    Ok(Some(file))
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;
    use crate::runtime::fsio::{is_close_on_exec, try_exclusive_existing};

    #[test]
    fn a_shared_hold_blocks_prune_and_survives_exec() {
        let _guard = crate::testing::holding_locks();
        let root = std::env::temp_dir().join(format!("bh-inuse-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let release = root.join("releases").join("1.0.0");
        std::fs::create_dir_all(release.join("bin")).unwrap();
        std::fs::write(release.join("bin").join("bh"), "").unwrap();
        let canon = std::fs::canonicalize(release.join("bin").join("bh")).unwrap();
        assert_eq!(
            release_of(&canon, &root.join("releases")),
            Some(std::fs::canonicalize(&release).unwrap())
        );
        assert_eq!(release_of(&canon, &root.join("elsewhere")), None);

        // No .inuse yet: nothing to hold.
        assert!(hold_for_exec(&release).unwrap().is_none());
        std::fs::write(release.join(".inuse"), "").unwrap();
        let held = hold_for_exec(&release).unwrap().unwrap();
        assert!(!is_close_on_exec(&held).unwrap(), "kept across exec");
        // Prune's non-blocking exclusive attempt fails while it is held...
        assert!(try_exclusive_existing(&release.join(".inuse"))
            .unwrap()
            .is_none());
        drop(held);
        // ...and a held-exclusive release refuses a new shim.
        let prune = try_exclusive_existing(&release.join(".inuse"))
            .unwrap()
            .unwrap();
        let err = hold_for_exec(&release).unwrap_err();
        assert!(err.contains("being pruned"), "{err}");
        drop(prune);
        std::fs::remove_dir_all(root).unwrap();
    }
}
