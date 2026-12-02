//! The `beadhive` crate: the native `bh` front end (ADR Decision 10).
//!
//! A placeholder so the workspace, its lints and the `rust` attest key have something to
//! check. M1b (bh-42b8ob) grows it into the multicall `bh` binary that forwards every
//! command to the exact-version Python payload.

/// The crate's name on crates.io, the only name this repo publishes (ADR amendment A3).
pub const CRATE_NAME: &str = env!("CARGO_PKG_NAME");

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::CRATE_NAME;

    #[test]
    fn crate_is_named_beadhive() {
        assert_eq!(CRATE_NAME, "beadhive");
    }
}
