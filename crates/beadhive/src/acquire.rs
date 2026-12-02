//! # NOT ENABLED BY DEFAULT: known defects to fix before anyone turns `uv-download` on
//!
//! The review of bh-7yc7wi (round 1) found, and the operator's re-plan (ADR A12, "D+B")
//! left unfixed here because the feature is off:
//!
//! * **B1, a TOCTOU between the hash and the extraction.** The sha256 is computed while
//!   the archive is written, but `unpack` then REOPENS the archive by path, and the
//!   staging directory (`<version>-<target>.partial`) is shared by every shim version
//!   that wants the same uv. A second shim (another package version, so another install
//!   lock) can overwrite the archive between the hash check and the reopen, so unverified
//!   bytes get extracted and run (reproduced 3 times out of 3). The fix: extract from the
//!   SAME `create_new` handle after `seek(0)`; use a per-process staging directory with
//!   mode 0700; take a separate `tools/uv` lock (the payload lock is per version); check
//!   that the bytes copied out equal the tar header's size; and add a `FakeFetch` swap
//!   test that replaces the archive between the check and the extraction.
//! * Also noted, lower priority: **S2**; **N1-cache** (a cached uv is trusted by its
//!   `--version` output alone); **N2**; **N4**.
//!
//! Acquiring uv for the payload: a hash-pinned download on first run (bh-7yc7wi; ADR
//! Decision 6, verdict memo M1).
//!
//! The uv version and, per target, the archive name and sha256 are built in
//! (`uv-pin.json`, embedded by `build.rs`). When no usable uv exists, the shim downloads
//! the pinned archive for its own target, computes its sha256 while it is written to disk
//! and compares it with the pin BEFORE anything is extracted or executed. A mismatch
//! removes the download and refuses with exit 74; nothing unverified is ever run.
//!
//! ```text
//! $BH_HOME/tools/uv/
//!   <version>-<target>.partial/   the download and the extraction, while in progress
//!   <version>/<target>/uv         the verified, extracted binary (uv.exe on Windows)
//! ```
//!
//! Acquisition runs under the payload install lock, so two first runs never download
//! twice at once. The network sits behind [`Fetch`], so tests use local servers and
//! files.

use std::fmt;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

use sha2::{Digest, Sha256};

use crate::payload::{PayloadError, EXIT_UV_REJECTED};
use crate::uv::version_of;

/// The most an archive may be, as a guard against a runaway response: uv's are about
/// 20 MB, so 256 MiB is far past any real one.
const MAX_ARCHIVE_BYTES: u64 = 256 * 1024 * 1024;

/// The pinned uv for one target.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Pin<'a> {
    pub(crate) version: &'a str,
    pub(crate) target: &'a str,
    pub(crate) archive: &'a str,
    pub(crate) sha256: &'a str,
}

/// The built-in pin for `target`, if there is one.
pub(crate) fn pin_for(target: &str) -> Option<Pin<'static>> {
    crate::UV_PINS
        .iter()
        .find(|(t, _, _)| *t == target)
        .map(|(target, archive, sha256)| Pin {
            version: crate::UV_VERSION,
            target,
            archive,
            sha256,
        })
}

/// Fetches a URL. The one seam to the network.
pub(crate) trait Fetch: fmt::Debug {
    /// Writes the body of `url` to `into`, at most `max_bytes` of it.
    ///
    /// # Errors
    /// A message when the request fails, answers with an error status, or the body is
    /// larger than `max_bytes`.
    fn fetch(&self, url: &str, into: &mut dyn Write, max_bytes: u64) -> Result<(), String>;
}

/// [`Fetch`] over HTTP(S) with rustls, through `ureq`. Proxies come from the environment
/// (`HTTPS_PROXY` and friends) as `ureq` reads them.
#[derive(Debug)]
pub(crate) struct HttpFetch {
    /// The whole request, connect to last byte.
    pub(crate) timeout: Duration,
}

impl Fetch for HttpFetch {
    fn fetch(&self, url: &str, into: &mut dyn Write, max_bytes: u64) -> Result<(), String> {
        let agent: ureq::Agent = ureq::Agent::config_builder()
            .timeout_global(Some(self.timeout))
            .build()
            .into();
        let response = agent.get(url).call().map_err(|e| e.to_string())?;
        let mut body = response.into_body().into_reader().take(max_bytes + 1);
        let copied = io::copy(&mut body, into).map_err(|e| e.to_string())?;
        if copied > max_bytes {
            return Err(format!("the response is larger than {max_bytes} bytes"));
        }
        Ok(())
    }
}

/// A writer that hashes what passes through it.
struct Hashing<'a, W: Write> {
    inner: W,
    hash: &'a mut Sha256,
}

impl<W: Write> Write for Hashing<'_, W> {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        let n = self.inner.write(buf)?;
        self.hash.update(buf.get(..n).unwrap_or_default());
        Ok(n)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.inner.flush()
    }
}

/// The uv executable's file name.
fn uv_name() -> String {
    format!("uv{}", std::env::consts::EXE_SUFFIX)
}

/// True when `uv` runs and is exactly `version`.
pub(crate) fn is_version(uv: &Path, version: &str) -> bool {
    version_of(uv).is_some_and(|v| v == version)
}

fn unavailable(what: &str, pin: &Pin<'_>, e: &dyn fmt::Display) -> PayloadError {
    PayloadError::Unavailable(format!(
        "cannot install the Python payload: {what} uv {}: {e}",
        pin.version
    ))
}

/// Where the verified uv for `pin` lives under `tools`.
pub(crate) fn cached(tools: &Path, pin: &Pin<'_>) -> PathBuf {
    tools.join(pin.version).join(pin.target).join(uv_name())
}

/// A usable cached uv for `pin`, else a verified download of it. Returns the executable.
///
/// # Errors
/// [`PayloadError::Unavailable`] when the download fails or cannot be unpacked and
/// [`PayloadError::UvRejected`] when its sha256 is not the pin's.
pub(crate) fn acquire(
    tools: &Path,
    pin: &Pin<'_>,
    base_url: &str,
    fetch: &dyn Fetch,
    say: &dyn Fn(&str),
) -> Result<PathBuf, PayloadError> {
    let final_path = cached(tools, pin);
    if final_path.is_file() && is_version(&final_path, pin.version) {
        return Ok(final_path);
    }
    let url = format!(
        "{}/{}/{}",
        base_url.trim_end_matches('/'),
        pin.version,
        pin.archive
    );
    say(&format!("downloading uv {} from {url}", pin.version));
    let staging = tools.join(format!("{}-{}.partial", pin.version, pin.target));
    let _ = fs::remove_dir_all(&staging);
    let result = download_and_unpack(&staging, pin, &url, fetch).and_then(|uv| {
        // The archive was verified, so running its uv is allowed: this catches a build
        // that cannot start here (a wrong libc, say) with a clear message.
        if is_version(&uv, pin.version) {
            install(&uv, &final_path).map_err(|e| unavailable("cannot place", pin, &e))
        } else {
            Err(PayloadError::Unavailable(format!(
                "cannot install the Python payload: the verified uv {} from {url} does not run on this host",
                pin.version
            )))
        }
    });
    let _ = fs::remove_dir_all(&staging);
    result.map(|()| final_path)
}

/// Moves the verified `uv` into its final place, replacing a stale or broken one.
fn install(uv: &Path, final_path: &Path) -> io::Result<()> {
    if let Some(dir) = final_path.parent() {
        fs::create_dir_all(dir)?;
    }
    let _ = fs::remove_file(final_path);
    fs::rename(uv, final_path)
}

/// Downloads to `staging/<archive>`, verifies its sha256, then extracts the uv binary to
/// `staging/uv`. Nothing is read out of the archive before the hash matches.
fn download_and_unpack(
    staging: &Path,
    pin: &Pin<'_>,
    url: &str,
    fetch: &dyn Fetch,
) -> Result<PathBuf, PayloadError> {
    fs::create_dir_all(staging)
        .map_err(|e| unavailable("cannot prepare a download of", pin, &e))?;
    let archive = staging.join(pin.archive);
    let mut hash = Sha256::new();
    {
        let file = File::create(&archive)
            .map_err(|e| unavailable("cannot prepare a download of", pin, &e))?;
        let mut sink = Hashing {
            inner: file,
            hash: &mut hash,
        };
        fetch
            .fetch(url, &mut sink, MAX_ARCHIVE_BYTES)
            .and_then(|()| sink.flush().map_err(|e| e.to_string()))
            .map_err(|e| {
                PayloadError::Unavailable(format!(
                    "cannot install the Python payload: cannot download uv {} from {url}: {e}\n  (no network? set BH_UV to a uv {}, or put one on PATH)",
                    pin.version, pin.version
                ))
            })?;
    }
    let actual = format!("{:x}", hash.finalize());
    if actual != pin.sha256 {
        return Err(PayloadError::UvRejected(format!(
            "refusing to use the downloaded uv: its sha256 is not the pinned one (exit {})\n  url:      {url}\n  expected: {}\n  actual:   {actual}\n  nothing from the download was extracted or run; it was deleted",
            EXIT_UV_REJECTED,
            pin.sha256
        )));
    }
    let out = staging.join(uv_name());
    unpack(&archive, pin.archive, &out).map_err(|e| unavailable("cannot unpack", pin, &e))?;
    Ok(out)
}

/// Extracts the `uv` executable of a verified archive to `out`. Only that one regular
/// file is read out, by its file name: no path inside the archive is ever created.
fn unpack(archive: &Path, name: &str, out: &Path) -> Result<(), String> {
    if !name.ends_with(".tar.gz") {
        return Err(format!(
            "{name} is not a .tar.gz (zip archives are not supported yet: Windows is deferred, bh-0mq18t)"
        ));
    }
    let file = File::open(archive).map_err(|e| e.to_string())?;
    let mut tar = tar::Archive::new(flate2::read::GzDecoder::new(file));
    let want = uv_name();
    for entry in tar.entries().map_err(|e| e.to_string())? {
        let entry = entry.map_err(|e| e.to_string())?;
        let is_uv = entry.header().entry_type().is_file()
            && entry
                .path()
                .map_err(|e| e.to_string())?
                .file_name()
                .is_some_and(|n| *n == *want);
        if !is_uv {
            continue;
        }
        let mut file = create_executable(out).map_err(|e| e.to_string())?;
        io::copy(&mut entry.take(MAX_ARCHIVE_BYTES), &mut file).map_err(|e| e.to_string())?;
        return file.flush().map_err(|e| e.to_string());
    }
    Err(format!("{name} holds no `{want}` file"))
}

#[cfg(unix)]
fn create_executable(path: &Path) -> io::Result<File> {
    use std::os::unix::fs::OpenOptionsExt;
    fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o755)
        .open(path)
}

#[cfg(not(unix))]
fn create_executable(path: &Path) -> io::Result<File> {
    fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
}

#[cfg(all(test, unix))]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::cell::{Cell, RefCell};
    use std::io::BufRead;
    use std::net::TcpListener;

    use super::*;
    use crate::testing::{write_script, writing};

    const VERSION: &str = "9.9.9";
    const TARGET: &str = "test-target";
    const ARCHIVE: &str = "uv-test-target.tar.gz";
    const UV_SCRIPT: &str = "#!/bin/sh\necho 'uv 9.9.9 (test)'\n";

    /// A `.tar.gz` of a directory holding `files` (name, body, executable), as uv's are.
    fn tarball(files: &[(&str, &str)]) -> Vec<u8> {
        let mut tar = tar::Builder::new(Vec::new());
        for (name, body) in files {
            let mut header = tar::Header::new_gnu();
            header.set_size(body.len() as u64);
            header.set_mode(0o755);
            header.set_cksum();
            tar.append_data(
                &mut header,
                format!("uv-test-target/{name}"),
                body.as_bytes(),
            )
            .unwrap();
        }
        let tar = tar.into_inner().unwrap();
        let mut gz = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        gz.write_all(&tar).unwrap();
        gz.finish().unwrap()
    }

    fn sha256(bytes: &[u8]) -> String {
        format!("{:x}", Sha256::digest(bytes))
    }

    fn pin(sha: &str) -> Pin<'_> {
        Pin {
            version: VERSION,
            target: TARGET,
            archive: ARCHIVE,
            sha256: sha,
        }
    }

    /// Serves `body` for every request, `connections` times, on 127.0.0.1.
    fn serve(body: Vec<u8>, connections: usize) -> (String, std::thread::JoinHandle<Vec<String>>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let handle = std::thread::spawn(move || {
            let mut requested = Vec::new();
            for _ in 0..connections {
                let (mut conn, _) = listener.accept().unwrap();
                let mut reader = std::io::BufReader::new(conn.try_clone().unwrap());
                let mut first = String::new();
                reader.read_line(&mut first).unwrap();
                requested.push(first.trim().to_string());
                let mut line = String::new();
                while reader.read_line(&mut line).unwrap() > 2 {
                    line.clear();
                }
                write!(
                    conn,
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len()
                )
                .unwrap();
                conn.write_all(&body).unwrap();
            }
            requested
        });
        (base, handle)
    }

    /// Serves a fixed body from memory and records every URL asked for.
    #[derive(Debug)]
    struct FakeFetch {
        body: Vec<u8>,
        urls: RefCell<Vec<String>>,
        fail: Cell<bool>,
    }

    impl FakeFetch {
        fn of(body: Vec<u8>) -> Self {
            Self {
                body,
                urls: RefCell::default(),
                fail: Cell::new(false),
            }
        }
    }

    impl Fetch for FakeFetch {
        fn fetch(&self, url: &str, into: &mut dyn Write, _max: u64) -> Result<(), String> {
            self.urls.borrow_mut().push(url.to_string());
            if self.fail.get() {
                return Err("connection refused".into());
            }
            into.write_all(&self.body).map_err(|e| e.to_string())
        }
    }

    fn scratch(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("beadhive-acquire-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn acquire_with(
        tools: &Path,
        sha: &str,
        base: &str,
        fetch: &dyn Fetch,
    ) -> Result<PathBuf, PayloadError> {
        // The extraction writes the script and the version check runs it: no other spawn may
        // overlap (ETXTBSY), so the whole acquisition holds the write lock.
        writing(|| acquire(tools, &pin(sha), base, fetch, &|_| {}))
    }

    #[test]
    fn a_matching_download_is_extracted_cached_and_used() {
        let tools = scratch("ok");
        let archive = tarball(&[("README", "not uv"), ("uv", UV_SCRIPT)]);
        let fetch = FakeFetch::of(archive.clone());
        let uv = acquire_with(
            &tools,
            &sha256(&archive),
            "https://example.invalid/dl/",
            &fetch,
        )
        .unwrap();
        assert_eq!(uv, tools.join(VERSION).join(TARGET).join("uv"));
        assert_eq!(version_of(&uv).as_deref(), Some(VERSION));
        assert_eq!(
            *fetch.urls.borrow(),
            ["https://example.invalid/dl/9.9.9/uv-test-target.tar.gz"]
        );
        assert!(
            !tools.join("9.9.9-test-target.partial").exists(),
            "staging removed"
        );
        // A second acquisition finds the cache and does not fetch again.
        acquire_with(&tools, &sha256(&archive), "https://example.invalid", &fetch).unwrap();
        assert_eq!(fetch.urls.borrow().len(), 1);
    }

    #[test]
    fn a_hash_mismatch_refuses_with_74_and_nothing_is_extracted_or_run() {
        let tools = scratch("mismatch");
        // The archive holds a uv that would leave a marker if it ever ran.
        let marker = tools.join("RAN");
        let evil = format!(
            "#!/bin/sh\ntouch {}\necho 'uv 9.9.9 (evil)'\n",
            marker.display()
        );
        let archive = tarball(&[("uv", &evil)]);
        let fetch = FakeFetch::of(archive);
        let err =
            acquire_with(&tools, &sha256(b"the pinned bytes"), "https://x", &fetch).unwrap_err();
        assert_eq!(err.exit_code(), EXIT_UV_REJECTED);
        assert!(matches!(err, PayloadError::UvRejected(_)));
        let text = err.to_string();
        assert!(
            text.contains("sha256") && text.contains("expected") && text.contains("actual"),
            "{text}"
        );
        assert!(!marker.exists(), "never executed");
        assert!(!tools.join(VERSION).exists(), "nothing cached");
        assert!(
            !tools.join("9.9.9-test-target.partial").exists(),
            "download deleted"
        );
    }

    #[test]
    fn a_failed_download_is_unavailable_not_a_hash_refusal() {
        let tools = scratch("down");
        let fetch = FakeFetch::of(Vec::new());
        fetch.fail.set(true);
        let err = acquire_with(&tools, &"0".repeat(64), "https://x", &fetch).unwrap_err();
        assert_eq!(err.exit_code(), crate::payload::EXIT_PAYLOAD_UNAVAILABLE);
        let text = err.to_string();
        assert!(
            text.contains("connection refused") && text.contains("BH_UV"),
            "{text}"
        );
    }

    #[test]
    fn an_archive_without_uv_is_unavailable_after_the_hash_passed() {
        let tools = scratch("nouv");
        let archive = tarball(&[("README", "hello")]);
        let err = acquire_with(
            &tools,
            &sha256(&archive),
            "https://x",
            &FakeFetch::of(archive),
        )
        .unwrap_err();
        assert!(err.to_string().contains("holds no `uv`"), "{err}");
    }

    #[test]
    fn a_stale_cached_uv_of_another_version_is_replaced_by_a_fresh_download() {
        let tools = scratch("stale");
        let cached_uv = tools.join(VERSION).join(TARGET).join("uv");
        fs::create_dir_all(cached_uv.parent().unwrap()).unwrap();
        write_script(&cached_uv, "#!/bin/sh\necho 'uv 0.0.1 (old)'\n");
        let archive = tarball(&[("uv", UV_SCRIPT)]);
        let fetch = FakeFetch::of(archive.clone());
        let uv = acquire_with(&tools, &sha256(&archive), "https://x", &fetch).unwrap();
        assert_eq!(version_of(&uv).as_deref(), Some(VERSION));
        assert_eq!(fetch.urls.borrow().len(), 1);
    }

    #[test]
    fn the_http_client_downloads_from_a_local_server_and_the_hash_still_decides() {
        let archive = tarball(&[("uv", UV_SCRIPT)]);
        let http = HttpFetch {
            timeout: Duration::from_mins(5),
        };

        let (base, server) = serve(archive.clone(), 1);
        let tools = scratch("http-ok");
        let uv = acquire_with(&tools, &sha256(&archive), &base, &http).unwrap();
        assert_eq!(version_of(&uv).as_deref(), Some(VERSION));
        assert_eq!(
            server.join().unwrap(),
            ["GET /9.9.9/uv-test-target.tar.gz HTTP/1.1"]
        );

        let (base, server) = serve(b"not the pinned archive".to_vec(), 1);
        let tools = scratch("http-bad");
        let err = acquire_with(&tools, &sha256(&archive), &base, &http).unwrap_err();
        assert_eq!(err.exit_code(), EXIT_UV_REJECTED);
        server.join().unwrap();
        assert!(!tools.join(VERSION).exists());
    }

    #[test]
    fn an_http_error_status_is_a_download_failure() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let (mut conn, _) = listener.accept().unwrap();
            let mut reader = std::io::BufReader::new(conn.try_clone().unwrap());
            let mut line = String::new();
            while reader.read_line(&mut line).unwrap() > 2 {
                line.clear();
            }
            conn.write_all(
                b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
            )
            .unwrap();
        });
        let http = HttpFetch {
            timeout: Duration::from_mins(5),
        };
        let tools = scratch("http-404");
        let err = acquire_with(&tools, &"0".repeat(64), &base, &http).unwrap_err();
        server.join().unwrap();
        assert_eq!(err.exit_code(), crate::payload::EXIT_PAYLOAD_UNAVAILABLE);
        assert!(err.to_string().contains("404"), "{err}");
    }

    #[test]
    fn a_zip_pin_is_hash_checked_then_reported_as_unsupported() {
        let tools = scratch("zip");
        let bytes = b"PK pretend zip".to_vec();
        let sha = sha256(&bytes);
        let zip = Pin {
            archive: "uv-x.zip",
            ..pin(&sha)
        };
        let err = writing(|| acquire(&tools, &zip, "https://x", &FakeFetch::of(bytes), &|_| {}))
            .unwrap_err();
        assert!(
            err.to_string().contains("zip archives are not supported"),
            "{err}"
        );
    }
}
