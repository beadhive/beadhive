//! `hive.context`: `bh hive context`. NOT PORTED YET: bh-26q57x ports it by replacing
//! this file's body.
//!
//! Until then the handler delegates every invocation. It is unreachable while
//! `hive.context` is not in the native-ownership table
//! (`tests/oracle/native-owned.json`), because the argv is not recognised before the
//! table lists the operation.

use crate::native::argv::Invocation;
use crate::native::{Context, Handled};

/// Delegates: `hive.context` has no native port yet (bh-26q57x).
pub(crate) fn handle(_invocation: &Invocation, _ctx: &Context) -> Handled {
    Handled::Delegate("not ported yet (bh-26q57x)")
}
