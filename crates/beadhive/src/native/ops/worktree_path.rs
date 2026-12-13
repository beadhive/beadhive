//! `worktree.path`: `bh worktree path` (and its `bh wt path` alias). NOT PORTED YET:
//! bh-3vq5l2 ports it by replacing this file's body.
//!
//! Until then the handler delegates every invocation. It is unreachable while
//! `worktree.path` is not in the native-ownership table
//! (`tests/oracle/native-owned.json`), because the argv is not recognised before the
//! table lists the operation.

use crate::native::argv::Invocation;
use crate::native::{Context, Handled};

/// Delegates: `worktree.path` has no native port yet (bh-3vq5l2).
pub(crate) fn handle(_invocation: &Invocation, _ctx: &Context) -> Handled {
    Handled::Delegate("not ported yet (bh-3vq5l2)")
}
