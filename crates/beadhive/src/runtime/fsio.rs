//! Durable file operations for the pointer primitive (docs/HOST-RUNTIME.md, "Write
//! order").
//!
//! - **fsync** is `fsync(2)` on Linux and `fcntl(F_FULLFSYNC)` on macOS, where plain
//!   `fsync` does not flush the drive cache; it applies to files and directories alike.
//! - **Replace** is always "write a temporary in the same directory, flush it, rename it
//!   over the target, flush the directory", so a reader sees the old or the new, never a
//!   torn file.
//! - **Locks** are `flock(2)` through `std::fs::File`, whose descriptors are opened
//!   close-on-exec: a lock this module takes is never inherited by a child.
//! - **Errors name the file**: every error this module returns says which path it was
//!   about (`$BH_HOME/switch.json: Is a directory (os error 21)`), with the original
//!   [`io::ErrorKind`] kept, so a caller can still branch on the kind.

use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::{symlink, OpenOptionsExt, PermissionsExt};
use std::path::Path;

/// Wraps `e` with the path it was about, keeping its kind.
#[must_use]
pub fn at(path: &Path, e: &io::Error) -> io::Error {
    io::Error::new(e.kind(), format!("{}: {e}", path.display()))
}

/// `|e| at(path, e)`, for `map_err`.
pub fn on(path: &Path) -> impl FnOnce(io::Error) -> io::Error + '_ {
    move |e| at(path, &e)
}

/// Flushes `file` to stable storage (`F_FULLFSYNC` on macOS). A filesystem that does not
/// support `F_FULLFSYNC` (some network mounts) gets a plain `fsync` instead.
///
/// # Errors
///
/// The flush failed.
pub fn sync(file: &File) -> io::Result<()> {
    #[cfg(target_vendor = "apple")]
    {
        use rustix::io::Errno;
        match rustix::fs::fcntl_fullfsync(file) {
            // Only "not supported here" falls back; an I/O error is an I/O error.
            Err(Errno::NOTSUP | Errno::INVAL | Errno::NOTTY) => {
                rustix::fs::fsync(file).map_err(io::Error::from)
            }
            other => other.map_err(io::Error::from),
        }
    }
    #[cfg(not(target_vendor = "apple"))]
    {
        rustix::fs::fsync(file).map_err(io::Error::from)
    }
}

/// Flushes the directory `dir`, so the renames inside it are durable.
///
/// # Errors
///
/// The directory cannot be opened or flushed.
pub fn sync_dir(dir: &Path) -> io::Result<()> {
    File::open(dir)
        .and_then(|f| sync(&f))
        .map_err(on(dir))
}

/// Writes `bytes` to `tmp`, flushes it, renames it over `target` and flushes the parent
/// directory. `tmp` must be in `target`'s directory; a leftover `tmp` is overwritten.
///
/// # Errors
///
/// Any step failed; `target` is then unchanged or wholly replaced.
pub fn replace_file(tmp: &Path, target: &Path, bytes: &[u8], mode: u32) -> io::Result<()> {
    let mut file = create_fresh(tmp, mode)?;
    file.write_all(bytes)
        // `mode` applies only at creation; a leftover temporary keeps its own bits otherwise.
        .and_then(|()| file.set_permissions(fs::Permissions::from_mode(mode)))
        .and_then(|()| sync(&file))
        .map_err(on(tmp))?;
    drop(file);
    rename(tmp, target)?;
    sync_dir(parent(target))
}

/// Points the symlink `target` at `text` through `tmp` and a rename, then flushes the
/// directory. `rename(2)` replaces a symlink atomically on Linux and macOS.
///
/// # Errors
///
/// Any step failed; `target` is then unchanged or wholly replaced.
pub fn replace_link(tmp: &Path, target: &Path, text: &Path) -> io::Result<()> {
    remove_if_present(tmp)?;
    symlink(text, tmp).map_err(on(tmp))?;
    rename(tmp, target)?;
    sync_dir(parent(target))
}

/// `rename(2)` of `from` over `to`; an error names both.
///
/// # Errors
///
/// The rename failed.
pub fn rename(from: &Path, to: &Path) -> io::Result<()> {
    fs::rename(from, to).map_err(|e| {
        io::Error::new(
            e.kind(),
            format!("rename {} -> {}: {e}", from.display(), to.display()),
        )
    })
}

/// Removes `path` (a file or a symlink, never what a symlink names); absent is fine.
///
/// # Errors
///
/// It exists and cannot be removed.
pub fn remove_if_present(path: &Path) -> io::Result<()> {
    match fs::remove_file(path) {
        Err(e) if e.kind() != io::ErrorKind::NotFound => Err(at(path, &e)),
        _ => Ok(()),
    }
}

/// Creates `tmp` new: a leftover (a planted symlink included) is unlinked first, and the
/// open is exclusive and does not follow a symlink, so a write never lands outside the
/// directory.
fn create_fresh(tmp: &Path, mode: u32) -> io::Result<File> {
    remove_if_present(tmp)?;
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .custom_flags(i32::try_from(rustix::fs::OFlags::NOFOLLOW.bits()).map_err(io::Error::other)?)
        .mode(mode)
        .open(tmp)
        .map_err(on(tmp))
}

fn parent(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."))
}

/// Reads `path` as text; `None` when it does not exist.
///
/// # Errors
///
/// Any other read failure.
pub fn read_optional(path: &Path) -> io::Result<Option<String>> {
    match fs::read(path) {
        Ok(bytes) => Ok(Some(String::from_utf8_lossy(&bytes).into_owned())),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(at(path, &e)),
    }
}

/// True when `a` and `b` hold the same bytes (both must exist).
///
/// # Errors
///
/// Either cannot be read.
pub fn same_bytes(a: &Path, b: &Path) -> io::Result<bool> {
    let (ma, mb) = (
        fs::metadata(a).map_err(on(a))?,
        fs::metadata(b).map_err(on(b))?,
    );
    if ma.len() != mb.len() {
        return Ok(false);
    }
    Ok(fs::read(a).map_err(on(a))? == fs::read(b).map_err(on(b))?)
}

/// Copies `source` to `tmp` (mode 0755) and flushes it. `tmp` is truncated first.
///
/// # Errors
///
/// Any step failed.
pub fn copy_executable(source: &Path, tmp: &Path) -> io::Result<()> {
    let bytes = fs::read(source).map_err(on(source))?;
    let mut file = create_fresh(tmp, 0o755)?;
    file.write_all(&bytes)
        .and_then(|()| file.set_permissions(fs::Permissions::from_mode(0o755)))
        .and_then(|()| sync(&file))
        .map_err(on(tmp))
}

/// An exclusive `flock` on a lock file, released when dropped. The descriptor is
/// close-on-exec (every `std` open is), so no child ever holds it.
#[derive(Debug)]
pub struct Exclusive(File);

impl Exclusive {
    /// Opens (creating) `path` and blocks until the exclusive lock is ours.
    ///
    /// # Errors
    ///
    /// The file cannot be opened or locked.
    pub fn acquire(path: &Path) -> io::Result<Self> {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(path)
            .map_err(on(path))?;
        file.lock().map_err(on(path))?;
        Ok(Self(file))
    }

    /// The locked file.
    #[must_use]
    pub fn file(&self) -> &File {
        &self.0
    }
}

/// Opens an existing `.inuse` and tries its exclusive lock without waiting: `Ok(Some)`
/// when no process holds it shared, `Ok(None)` when one does.
///
/// # Errors
///
/// The file is missing or cannot be locked for another reason.
pub fn try_exclusive_existing(path: &Path) -> io::Result<Option<File>> {
    let file = OpenOptions::new().read(true).open(path).map_err(on(path))?;
    match file.try_lock() {
        Ok(()) => Ok(Some(file)),
        Err(fs::TryLockError::WouldBlock) => Ok(None),
        Err(fs::TryLockError::Error(e)) => Err(at(path, &e)),
    }
}

/// True when the descriptor behind `file` is close-on-exec.
///
/// # Errors
///
/// The flags cannot be read.
pub fn is_close_on_exec(file: &File) -> io::Result<bool> {
    let flags = rustix::io::fcntl_getfd(file).map_err(io::Error::from)?;
    Ok(flags.contains(rustix::io::FdFlags::CLOEXEC))
}

/// Clears close-on-exec on `file`, so a process this one `exec`s keeps it open (and so
/// keeps its `flock`).
///
/// # Errors
///
/// The flags cannot be changed.
pub fn keep_across_exec(file: &File) -> io::Result<()> {
    let flags = rustix::io::fcntl_getfd(file).map_err(io::Error::from)?;
    rustix::io::fcntl_setfd(file, flags.difference(rustix::io::FdFlags::CLOEXEC))
        .map_err(io::Error::from)
}
