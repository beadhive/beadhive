//! The native handlers, one module per operation: the dispatch table.
//!
//! Every M3 operation has its module and its row here from the start, so a port replaces
//! one file's body and adds its operation to `tests/oracle/native-owned.json`, and
//! touches nothing shared. A handler is reached only for an operation the ownership table
//! lists.
//!
//! A handler takes the recognised [`Invocation`] and the [`Context`] and returns
//! [`Handled`]: the finished output, or a delegation decided before anything is printed or
//! changed.

pub(crate) use work_read::BD_TIMEOUT;

use super::argv::Invocation;
use super::{Context, Handled};

mod bd;
mod beads_api;
mod config_get;
mod config_set;
mod config_unset;
mod config_write;
mod hive_context;
mod roots;
mod work_brief;
mod work_issue;
mod work_list;
mod work_read;
mod work_ready;
mod work_show;
mod worktree_path;

/// The delegation for a hive whose `kind` the ports do not name.
pub(super) const UNREAD_KIND: &str = "a hive kind the port does not interpret";

/// `registry.furnish_of` for a `kind` the ports name, `None` for any other: an entry
/// admits any string (`subset`), so an op that reads `kind` delegates on the rest. Forks
/// are among the rest (`docs/NATIVE.md`, audited sections).
pub(super) fn footprint_of(kind: &str) -> Option<&'static str> {
    match kind {
        "external" => Some("none"),
        "org-native" | "personal" | "prototype" | "hq" | "" => Some("full"),
        _ => None,
    }
}

/// A native handler.
pub(crate) type Handler = fn(&Invocation, &Context) -> Handled;

/// The handler of `operation`, if it has a module.
pub(crate) fn handler(operation: &str) -> Option<Handler> {
    let handle: Handler = match operation {
        "bd" => bd::handle,
        "config.get" => config_get::handle,
        "config.set" => config_set::handle,
        "config.unset" => config_unset::handle,
        "hive.context" => hive_context::handle,
        "work.brief" => work_brief::handle,
        "work.issue" => work_issue::handle,
        "work.list" => work_list::handle,
        "work.ready" => work_ready::handle,
        "work.show" => work_show::handle,
        "worktree.path" => worktree_path::handle,
        _ => return None,
    };
    Some(handle)
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;
    use crate::native::overlay;

    #[test]
    fn every_overlay_operation_has_a_handler_and_nothing_else_does() {
        for op in overlay::OPERATIONS {
            assert!(handler(op).is_some(), "{op}");
            assert!(crate::catalog::operation(op).is_some(), "{op}");
        }
        assert!(handler("work.claim").is_none());
    }

    #[test]
    fn every_native_owned_operation_has_a_handler() {
        for op in crate::catalog::native_owned() {
            assert!(
                handler(op).is_some(),
                "{op} is native-owned with no handler"
            );
            assert!(
                overlay::OPERATIONS.contains(op),
                "{op} has no overlay entry"
            );
        }
    }
}
