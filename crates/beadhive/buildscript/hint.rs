//! The AGF hint text `hive.context` prints (`hive.agf_context`): the asset without its
//! `<!--` marker lines, stripped.
//!
//! Shared by `build.rs` and `tests/catalog_build.rs` (by `#[path]`), so the test drives
//! the exact check the build runs.
//!
//! Python reads the asset with `splitlines()` and `strip()`; Rust has `lines()` and
//! `trim()`. They agree for `\n`, `\r\n` and the Unicode white space that is not a line
//! boundary, and disagree on a lone `\r`, `\x0b`, `\x0c`, `\x1c`-`\x1f`, `\x85`, U+2028
//! and U+2029 (Python splits on, or strips, each differently). Rather than model both,
//! the build refuses an asset that holds any of them.

/// The first character (and its index) where the two line/strip models disagree.
fn first_disagreement(asset: &str) -> Option<(usize, char)> {
    let mut chars = asset.chars().enumerate().peekable();
    while let Some((at, c)) = chars.next() {
        let bad = match c {
            '\r' => chars.peek().map(|&(_, next)| next) != Some('\n'),
            '\u{0b}' | '\u{0c}' | '\u{1c}'..='\u{1f}' | '\u{85}' | '\u{2028}' | '\u{2029}' => true,
            _ => false,
        };
        if bad {
            return Some((at, c));
        }
    }
    None
}

/// The hint body of `asset`: its lines without a leading `<!--`, joined by `\n` and
/// stripped.
///
/// # Errors
///
/// A character the two models read differently (see the module doc), or an asset with no
/// hint text.
pub(crate) fn body(asset: &str) -> Result<String, String> {
    if let Some((at, c)) = first_disagreement(asset) {
        return Err(format!(
            "AGF hint asset holds U+{:04X} at character {at}, which Python's splitlines()/strip() \
             and Rust's lines()/trim() read differently; refusing to build",
            u32::from(c)
        ));
    }
    let lines: Vec<&str> = asset
        .lines()
        .filter(|line| !line.starts_with("<!--"))
        .collect();
    let body = lines.join("\n").trim().to_string();
    if body.is_empty() {
        return Err("AGF hint asset holds no hint text".to_string());
    }
    Ok(body)
}
