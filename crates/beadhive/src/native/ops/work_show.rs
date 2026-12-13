//! `work.show`: `bh work show`. NOT PORTED: bh-2e0pft does not port it. It stays
//! delegated pending a follow-up bead (none filed yet), which ports it by replacing this
//! file's body.
//!
//! Until then the handler delegates every invocation. It is unreachable while `work.show`
//! is not in the native-ownership table (`tests/oracle/native-owned.json`), because the
//! argv is not recognised before the table lists the operation.

use crate::native::argv::Invocation;
use crate::native::{Context, Handled};

/// Delegates: `work.show` has no native port (not ported by bh-2e0pft; a follow-up).
pub(crate) fn handle(_invocation: &Invocation, _ctx: &Context) -> Handled {
    Handled::Delegate("not ported yet (pending a follow-up bead)")
}
