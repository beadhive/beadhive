//! `work.list`: `bh work list [--hive <hive>] [bd list flags...]` (bh-2e0pft).
//!
//! It mirrors `work_reads.list_`: the hive the read targets (`registry.hive_dir_for`),
//! then `bd -C <hive> list <extra args>` with its output and exit status forwarded
//! verbatim (`CliRoutes.presentation_list`, `work_reads.forward_read`). bd's own flags
//! (`--status`, `--json`, ...) pass through opaque, so their answers and refusals are
//! bd's, byte for byte. A `--json` read of a hive that routes to the Beads API is
//! answered over it, byte for byte ([`super::beads_api`]). What the prelude, the hive
//! resolution and the `bd` run delegate on is in [`super::work_read`].

use super::work_read::{self, Stop};
use crate::native::argv::Invocation;
use crate::native::{Context, Finished, Handled};

/// Answers `bh work list`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    work_read::handled(ctx, answer(invocation, ctx))
}

fn answer(invocation: &Invocation, ctx: &Context) -> Result<Finished, Stop> {
    let host = work_read::bd_read_prelude(invocation, ctx)?;
    let interpreter = work_read::forward_interpreter(ctx)?;
    let target = work_read::read_target(&host, ctx, invocation.text("hive").unwrap_or_default())?;
    let mut args = vec!["list".to_string()];
    args.extend(invocation.extras.iter().cloned());
    Ok(work_read::read(ctx, &host, &target, &args)?.forwarded(interpreter))
}
