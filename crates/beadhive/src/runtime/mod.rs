//! The host runtime's release pointer (docs/HOST-RUNTIME.md; host runtime ADR; Rust ADR
//! A13): the first native behaviour of the shim.
//!
//! - [`store`] is the pointer primitive, a library the launcher (`bh-luz16s`) reuses: the
//!   seal read, compare-and-set on `switch.json` under `switch.lock`, the record-first
//!   write order with `fsync` (`F_FULLFSYNC` on macOS), the reconcile table, the launcher
//!   bootstrap and promotion, and prune.
//! - [`inuse`] is the shared `.inuse` hold the shim takes before `exec`.
//! - [`cli`] is `bh-host-launch <subcommand>`: `status`, `switch`, `rollback`, `confirm`,
//!   `hold`, `prune`, `reconcile`. The binary answers to that name by `argv[0]`, before
//!   the payload `ENTRIES`, and runs no payload for it.
//! - `launch` is `bh-host-launch` with no subcommand, the daemon unit's program: the
//!   start-time reconcile, the start rules, attempts, unplanned-exit counting and the
//!   rollback of an unconfirmed switch that cannot run (host runtime ADR Decision 5).
//!
//! No HQ, network or catalog I/O; only the invoking account's `$BH_HOME`; never root. The
//! one subprocess is `rollback`'s config check ([`check`]).
//!
//! **Unix only.** Windows symlinks need a privilege, so the pointer stays behind this one
//! module until Windows gets a pointer-file encoding (host runtime ADR Decision 2); there
//! `bh-host-launch` refuses.

pub mod check;
pub mod cli;
pub mod frame;
pub mod fsio;
pub mod inuse;
mod launch;
pub mod record;
pub mod store;
pub mod version;

#[cfg(test)]
mod launch_tests;
#[cfg(test)]
mod tests;
