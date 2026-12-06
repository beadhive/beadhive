//! Release version strings: the `<v>` of `releases/<v>` (docs/HOST-RUNTIME.md,
//! "Releases").
//!
//! The contract pins one canonical PEP 440 shape, the schemas' `version` pattern:
//!
//! ```text
//! ^[0-9]+(\.[0-9]+)*((a|b|rc)[0-9]+)?(\.post[0-9]+)?(\.dev[0-9]+)?(\+[a-z0-9]+(\.[a-z0-9]+)*)?$
//! ```
//!
//! plus the whitespace guard. [`Version::parse`] accepts exactly that, so a string this
//! module accepts can never name `.`, `..`, an empty or a nested path. The parsed form
//! orders as PEP 440 does for this subset (prune keeps the newest `keep`).

use std::cmp::Ordering;

/// A pre-release segment: `a` < `b` < `rc`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Pre {
    Alpha,
    Beta,
    Candidate,
}

/// A parsed canonical release version.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Version {
    text: String,
    release: Vec<u64>,
    pre: Option<(Pre, u64)>,
    post: Option<u64>,
    dev: Option<u64>,
    local: Option<String>,
}

/// Leading ASCII digits of `s` as a number, and the rest. `None` when there are none or
/// they overflow.
fn digits(s: &str) -> Option<(u64, &str)> {
    let end = s.find(|c: char| !c.is_ascii_digit()).unwrap_or(s.len());
    if end == 0 {
        return None;
    }
    let (num, rest) = s.split_at(end);
    num.parse().ok().map(|n| (n, rest))
}

impl Version {
    /// Parses `text`, or `None` when it is not the contract's canonical form.
    #[must_use]
    pub fn parse(text: &str) -> Option<Self> {
        let (public, local) = match text.split_once('+') {
            Some((public, local)) => (public, Some(local)),
            None => (text, None),
        };
        if let Some(local) = local {
            let ok = local.split('.').all(|part| {
                !part.is_empty()
                    && part
                        .bytes()
                        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
            });
            if !ok {
                return None;
            }
        }
        let mut rest = public;
        let mut release = Vec::new();
        loop {
            let (n, after) = digits(rest)?;
            release.push(n);
            rest = after;
            match rest.strip_prefix('.') {
                Some(after) if after.starts_with(|c: char| c.is_ascii_digit()) => rest = after,
                _ => break,
            }
        }
        let mut pre = None;
        for (tag, kind) in [("rc", Pre::Candidate), ("a", Pre::Alpha), ("b", Pre::Beta)] {
            if let Some(after) = rest.strip_prefix(tag) {
                let (n, after) = digits(after)?;
                pre = Some((kind, n));
                rest = after;
                break;
            }
        }
        let mut post = None;
        if let Some(after) = rest.strip_prefix(".post") {
            let (n, after) = digits(after)?;
            post = Some(n);
            rest = after;
        }
        let mut dev = None;
        if let Some(after) = rest.strip_prefix(".dev") {
            let (n, after) = digits(after)?;
            dev = Some(n);
            rest = after;
        }
        if !rest.is_empty() {
            return None;
        }
        Some(Self {
            text: text.to_string(),
            release,
            pre,
            post,
            dev,
            local: local.map(str::to_string),
        })
    }

    /// The version as written.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.text
    }

    /// PEP 440 ordering for the canonical subset: release segments (trailing zeros do not
    /// count), then a dev-only release < pre-releases < the release < post-releases, dev
    /// before its non-dev form; a local label sorts after the same public version.
    fn key_cmp(&self, other: &Self) -> Ordering {
        let len = self.release.len().max(other.release.len());
        for i in 0..len {
            let a = self.release.get(i).copied().unwrap_or(0);
            let b = other.release.get(i).copied().unwrap_or(0);
            match a.cmp(&b) {
                Ordering::Equal => {}
                unequal => return unequal,
            }
        }
        // Phase: 0 = dev-only release, 1 = pre-release, 2 = release, then post above it.
        let phase = |v: &Self| -> (u8, Option<(Pre, u64)>) {
            match (v.pre, v.post, v.dev) {
                (None, None, Some(_)) => (0, None),
                (Some(pre), _, _) => (1, Some(pre)),
                _ => (2, None),
            }
        };
        let (pa, pb) = (phase(self), phase(other));
        match pa.cmp(&pb) {
            Ordering::Equal => {}
            unequal => return unequal,
        }
        // `None` post sorts below any post.
        match self.post.cmp(&other.post) {
            Ordering::Equal => {}
            unequal => return unequal,
        }
        // A dev release sorts below the same version without one.
        let dev = |d: Option<u64>| d.map_or((1, 0), |n| (0, n));
        match dev(self.dev).cmp(&dev(other.dev)) {
            Ordering::Equal => {}
            unequal => return unequal,
        }
        self.local.cmp(&other.local)
    }
}

impl PartialOrd for Version {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Version {
    fn cmp(&self, other: &Self) -> Ordering {
        self.key_cmp(other).then_with(|| self.text.cmp(&other.text))
    }
}

impl std::fmt::Display for Version {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.text)
    }
}

/// True when `text` is a canonical release version.
#[must_use]
pub fn is_version(text: &str) -> bool {
    Version::parse(text).is_some()
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn the_contract_shape_is_accepted_and_nothing_else() {
        for ok in [
            "0.44.4",
            "1",
            "0.45.0rc1",
            "0.45.0a2",
            "0.45.0b3.post1.dev2",
            "0.45.0.dev3+g1a2b",
            "1.0+local.7",
            "0.45.0.post2",
        ] {
            assert!(is_version(ok), "{ok}");
        }
        for bad in [
            "", ".", "..", "0.45.0\n", " 0.45.0", "0.45.0 ", "v1", "1.", "1..2", "../1", "1/2",
            "1.0RC1", "1.0rc", "1.0+", "1.0+A", "1.0+a..b", "1.0.post", "1.0-1", "1!2.0",
        ] {
            assert!(!is_version(bad), "{bad:?}");
        }
    }

    #[test]
    fn versions_order_as_pep_440_does() {
        let ordered = [
            "0.9",
            "1.0.dev1",
            "1.0a1.dev1",
            "1.0a1",
            "1.0b1",
            "1.0rc1",
            "1.0",
            "1.0+abc",
            "1.0.post1.dev1",
            "1.0.post1",
            "1.0.1",
            "1.1",
            "10.0",
        ];
        for pair in ordered.windows(2) {
            let [a, b] = pair else { unreachable!() };
            let (a, b) = (Version::parse(a).unwrap(), Version::parse(b).unwrap());
            assert!(a < b, "{a} < {b}");
        }
        assert_eq!(
            Version::parse("1.0")
                .unwrap()
                .key_cmp(&Version::parse("1.0.0").unwrap()),
            Ordering::Equal
        );
    }
}
