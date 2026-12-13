//! `config.set`: `bh config set`. NOT PORTED YET: bh-ijbztw ports it by replacing this
//! file's body.
//!
//! Until then the handler delegates every invocation. It is unreachable while
//! `config.set` is not in the native-ownership table (`tests/oracle/native-owned.json`),
//! because the argv is not recognised before the table lists the operation.

use crate::native::argv::Invocation;
use crate::native::{Context, Handled};

/// Delegates: `config.set` has no native port yet (bh-ijbztw).
pub(crate) fn handle(_invocation: &Invocation, _ctx: &Context) -> Handled {
    Handled::Delegate("not ported yet (bh-ijbztw)")
}
