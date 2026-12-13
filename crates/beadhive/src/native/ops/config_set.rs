//! `config.set`: `bh config set <key> <value> [--json] [--scope fleet|host]` (bh-ijbztw).
//!
//! The host document is edited natively when that is provable; everything else (the fleet
//! scope, a fleet-owned `hives.<id>` key, a value or a document shape the editor does not
//! write exactly as Python does) delegates before anything is printed or written. The
//! rules and the proof are in [`super::config_write`].

use super::config_write::{self, Request};
use crate::native::argv::Invocation;
use crate::native::{Context, Handled};

/// Answers `bh config set`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    let (Some(key), Some(raw)) = (invocation.text("key"), invocation.text("value")) else {
        return Handled::Delegate("a missing key or value");
    };
    config_write::run(
        &Request::Set {
            key,
            raw,
            as_json: invocation.flag("as_json"),
            scope: invocation.text("scope").unwrap_or_default(),
        },
        ctx,
    )
}
