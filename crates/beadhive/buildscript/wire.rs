//! The wire index facts the build needs (ADR Decision 6): which release is `latest`, and
//! which releases are deprecated.
//!
//! Shared by `build.rs` and `tests/catalog_build.rs` (by `#[path]`), so the test drives
//! the exact checks the build runs.

use serde_json::Value;

/// The `latest` release of the wire index, refusing a `latest` the index marks
/// `"deprecated": true` (Rust ADR Decision 6 refusal 3; bh-sywt02).
///
/// # Errors
///
/// A missing `latest`, a `latest` with no `releases` entry (the deprecation check cannot
/// run, rule 4), or a deprecated `latest`.
pub(crate) fn latest_release(index: &Value) -> Result<String, String> {
    let latest = index
        .get("latest")
        .and_then(Value::as_str)
        .ok_or("wire index has no string `latest`")?;
    let release = index
        .get("releases")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .find(|r| r.get("version").and_then(Value::as_str) == Some(latest))
        .ok_or_else(|| {
            format!(
                "wire index has no `releases` entry for `latest` {latest}; the deprecation \
                 check cannot run"
            )
        })?;
    if release.get("deprecated").and_then(Value::as_bool) == Some(true) {
        return Err(format!(
            "wire index `latest` {latest} is deprecated: refusing to build"
        ));
    }
    Ok(latest.to_string())
}

/// The wire releases the index marks `"deprecated": true` (the shim's refusal 3).
///
/// # Errors
///
/// A deprecated entry without a string `version`.
pub(crate) fn deprecated_releases(index: &Value) -> Result<Vec<String>, String> {
    index
        .get("releases")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter(|r| r.get("deprecated").and_then(Value::as_bool) == Some(true))
        .map(|r| {
            r.get("version")
                .and_then(Value::as_str)
                .map(str::to_string)
                .ok_or_else(|| "a deprecated wire index entry has no string `version`".to_string())
        })
        .collect()
}
