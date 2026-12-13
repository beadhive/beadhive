//! `config.unset`: `bh config unset <key> [--scope fleet|host]` (bh-ijbztw).
//!
//! The host document is edited natively when that is provable; the fleet scope, a
//! fleet-owned `hives.<id>` key and every shape the editor does not write exactly as
//! Python does delegate before anything is printed or written. The rules and the proof
//! are in [`super::config_write`].

use super::config_write::{self, Request};
use crate::native::argv::Invocation;
use crate::native::{Context, Handled};

/// Answers `bh config unset`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    let Some(key) = invocation.text("key") else {
        return Handled::Delegate("a missing key");
    };
    config_write::run(
        &Request::Unset {
            key,
            scope: invocation.text("scope").unwrap_or_default(),
        },
        ctx,
    )
}
