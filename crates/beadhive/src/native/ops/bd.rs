//! `bd`: the `bh bd` read verbs. NOT PORTED YET: bh-wr0cn5 ports it by replacing this
//! file's body.
//!
//! Until then the handler delegates every invocation. It is unreachable while `bd` is
//! not in the native-ownership table (`tests/oracle/native-owned.json`), because the argv
//! is not recognised before the table lists the operation.

use crate::native::argv::Invocation;
use crate::native::{Context, Handled};

/// Delegates: `bd` has no native port yet (bh-wr0cn5).
pub(crate) fn handle(_invocation: &Invocation, _ctx: &Context) -> Handled {
    Handled::Delegate("not ported yet (bh-wr0cn5)")
}
