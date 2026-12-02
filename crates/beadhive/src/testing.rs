//! Shared unit-test helpers. The ETXTBSY guard of `tests/support` again, for unit tests
//! that write a script and run it.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::fs;
use std::path::Path;
use std::sync::{PoisonError, RwLock, RwLockReadGuard};

/// A unit test that spawns a process takes the WRITE side for the whole spawn
/// (`exclusive`), and a unit test that holds a `flock` takes the read side for its whole
/// life (`holding_locks`). A forked child shares its parent's open files until its own
/// exec, and a `flock` belongs to the open file description, so a fork inside another
/// thread's locked section would keep that lock held after its owner let go. Writes of
/// scripts need the same exclusion (ETXTBSY).
///
/// A child forked while another thread holds a fixture open for writing inherits that
/// descriptor until its own exec, and exec'ing a file with a writer fails with "Text file
/// busy". Writes take the write lock, every spawn the read lock.
static FIXTURE_LOCK: RwLock<()> = RwLock::new(());

pub(crate) fn writing<T>(f: impl FnOnce() -> T) -> T {
    let _guard = FIXTURE_LOCK.write().unwrap_or_else(PoisonError::into_inner);
    f()
}

/// Runs `f`, which spawns processes, with no other test holding a lock or a script open.
pub(crate) fn exclusive<T>(f: impl FnOnce() -> T) -> T {
    writing(f)
}

/// Held by a test for as long as it keeps a `flock` open.
pub(crate) fn holding_locks() -> RwLockReadGuard<'static, ()> {
    FIXTURE_LOCK.read().unwrap_or_else(PoisonError::into_inner)
}

/// Writes an executable script under the write lock.
#[cfg(unix)]
pub(crate) fn write_script(path: &Path, body: &str) {
    use std::os::unix::fs::PermissionsExt;
    writing(|| {
        fs::write(path, body)?;
        fs::set_permissions(path, fs::Permissions::from_mode(0o755))
    })
    .expect("cannot write the test script");
}
