//! `work.ready`: `bh work ready`. NOT PORTED YET: bh-2e0pft ports it by replacing this
//! file's body.
//!
//! Until then the handler delegates every invocation. It is unreachable while
//! `work.ready` is not in the native-ownership table (`tests/oracle/native-owned.json`),
//! because the argv is not recognised before the table lists the operation.

use crate::native::argv::Invocation;
use crate::native::{Context, Handled};

/// Delegates: `work.ready` has no native port yet (bh-2e0pft).
pub(crate) fn handle(_invocation: &Invocation, _ctx: &Context) -> Handled {
    Handled::Delegate("not ported yet (bh-2e0pft)")
}
