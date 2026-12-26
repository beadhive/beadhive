//! `work.ready`: `bh work ready [--hive <hive>] [bd ready flags...]` (bh-2e0pft).
//!
//! It mirrors `work_reads.ready` for the shapes that end in the plain `bd ready` forward:
//!
//! - The extra arguments are widened first (`widen_narrowed_ready_args`): a narrowing
//!   flag without a limit flag appends `-n 0`.
//! - `--claim` (an atomic claim, a write behind the writer fence) and `--strategy` (a
//!   break-glass form) delegate: `guard.bd_write_refusal` judges them.
//! - `--json` without `--gated` may be answered by the Beads API (`work.ready.list`) when
//!   the flags translate to an unbounded read (`_api_ready_kwargs` with `limit` 0): that
//!   shape delegates, as does any value whose `int()` this port cannot be sure of. A
//!   release strategy would reorder the rows, but the native config subset admits no
//!   `release` section, so it is always unset here.
//! - Otherwise `bd -C <hive> ready <args>` is forwarded verbatim, and a capped read whose
//!   output says `Showing X of Y ready issues` with X != Y exits 3 under `--json`, or
//!   adds the payload's one-line hint on stderr (`ready_truncated_exit`).
//!
//! What the prelude, the hive resolution and the `bd` run delegate on is in
//! [`super::work_read`].

use super::work_read::{self, Stop};
use crate::native::argv::Invocation;
use crate::native::{Context, Finished, Handled};

/// `READY_LIMIT_FLAGS`.
const LIMIT_FLAGS: [&str; 2] = ["-n", "--limit"];

/// `READY_NARROWING_FLAGS`.
const NARROWING_FLAGS: [&str; 18] = [
    "-l",
    "--label",
    "--label-any",
    "--exclude-label",
    "-t",
    "--type",
    "--exclude-type",
    "-p",
    "--priority",
    "-a",
    "--assignee",
    "-u",
    "--unassigned",
    "--parent",
    "--mol",
    "--mol-type",
    "--has-metadata-key",
    "--metadata-field",
];

/// The narrowing flags `_READY_FLAG_KWARG` maps to a `list_ready` keyword (all but the
/// boolean `-u`/`--unassigned` and `--mol`/`--mol-type`, which have no API equivalent).
const API_VALUE_FLAGS: [&str; 14] = [
    "-l",
    "--label",
    "--label-any",
    "--exclude-label",
    "-t",
    "--type",
    "--exclude-type",
    "-p",
    "--priority",
    "-a",
    "--assignee",
    "--parent",
    "--has-metadata-key",
    "--metadata-field",
];

/// `READY_TRUNCATED_EXIT`.
const TRUNCATED_EXIT: u8 = 3;

/// Answers `bh work ready`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    work_read::handled(ctx, answer(invocation, ctx))
}

fn answer(invocation: &Invocation, ctx: &Context) -> Result<Finished, Stop> {
    let host = work_read::bd_read_prelude(invocation, ctx)?;
    // `work ready` stays the payload's on a verified entry hit (bh-gpn7mz: NO-GO).
    if host.from_entry {
        return Err(Stop::Delegate(work_read::BD_READ_ON_A_HIT));
    }
    let interpreter = work_read::forward_interpreter(ctx)?;
    let args = widen(&invocation.extras);
    if has_flag(&args, &["--claim", "--strategy"]) {
        return Err(Stop::Delegate(
            "--claim or --strategy (the writer fence judges it)",
        ));
    }
    let as_json = args.iter().any(|a| a == "--json");
    if as_json && !args.iter().any(|a| a == "--gated") {
        match api_route(&args) {
            Route::Cli => {}
            Route::Api => {
                return Err(Stop::Delegate(
                    "an unbounded --json read (the work.ready.list API route)",
                ))
            }
            Route::Unsure => {
                return Err(Stop::Delegate(
                    "a flag value whose int() the port cannot be sure of",
                ))
            }
        }
    }
    let target = work_read::read_target(&host, ctx, invocation.text("hive").unwrap_or_default())?;
    let mut bd_args = vec!["ready".to_string()];
    bd_args.extend(args.iter().cloned());
    let done = work_read::bd(ctx, target.dir(), &bd_args)?;
    let (code, hint) = truncated_exit(&args, &done, as_json)?;
    let mut finished = done.forwarded(interpreter);
    finished.code = code;
    if let Some(hint) = hint {
        finished.stderr.extend(hint.into_bytes());
    }
    Ok(finished)
}

/// `ready_arg_name`: a token up to its first `=`.
fn arg_name(token: &str) -> &str {
    token.split('=').next().unwrap_or_default()
}

/// `ready_has_flag`.
fn has_flag(args: &[String], names: &[&str]) -> bool {
    args.iter().any(|a| names.contains(&arg_name(a)))
}

/// `widen_narrowed_ready_args`.
fn widen(args: &[String]) -> Vec<String> {
    let mut args = args.to_vec();
    if !has_flag(&args, &LIMIT_FLAGS) && has_flag(&args, &NARROWING_FLAGS) {
        args.extend(["-n".to_string(), "0".to_string()]);
    }
    args
}

/// Whether `ready_via_api` would try the API.
#[derive(Debug, PartialEq, Eq)]
enum Route {
    /// `_api_ready_kwargs` is `None`, or its `limit` is not 0: the CLI forward.
    Cli,
    /// An unbounded read the API may answer.
    Api,
    /// It turns on an `int()` this port does not reproduce.
    Unsure,
}

/// A digit string whose `int()` is certain: ASCII digits only.
fn plain_digits(value: &str) -> bool {
    !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit())
}

/// `_api_ready_kwargs(args)` reduced to the route. The walk consumes the same tokens
/// whatever each `int()` answers, so any certain `None` decides the route alone.
fn api_route(args: &[String]) -> Route {
    let mut unsure = false;
    let mut limit_zero: Option<bool> = None;
    let mut tokens = args.iter();
    while let Some(token) = tokens.next() {
        let (name, inline) = match token.split_once('=') {
            Some((name, value)) => (name, Some(value)),
            None => (token.as_str(), None),
        };
        if matches!(name, "--json" | "--gated" | "-u" | "--unassigned") {
            continue;
        }
        let value = match inline {
            Some(value) => value,
            None => match tokens.next() {
                Some(value) => value.as_str(),
                None => return Route::Cli,
            },
        };
        if LIMIT_FLAGS.contains(&name) {
            if plain_digits(value) {
                limit_zero = Some(value.bytes().all(|b| b == b'0'));
            } else {
                unsure = true;
            }
            continue;
        }
        if !API_VALUE_FLAGS.contains(&name) {
            return Route::Cli;
        }
        if matches!(name, "-p" | "--priority") && !plain_digits(value) {
            unsure = true;
        }
    }
    if unsure {
        Route::Unsure
    } else if limit_zero == Some(true) {
        Route::Api
    } else {
        Route::Cli
    }
}

/// A truncation notice: its whole text, X and Y.
type Notice<'a> = (&'a str, &'a str, &'a str);

/// `READY_SHOWING_RE.search(text)`: the first `Showing X of Y ready issues`. `Err` when
/// the text holds a digit outside ASCII (Python's `\d` matches those too).
fn showing(text: &str) -> Result<Option<Notice<'_>>, &'static str> {
    if text.chars().any(|c| !c.is_ascii() && c.is_numeric()) {
        return Err("a non-ASCII digit where the truncation notice is read");
    }
    let digits = |s: &str| s.bytes().take_while(u8::is_ascii_digit).count();
    for (at, lead) in text.match_indices("Showing ") {
        let rest = text.get(at + lead.len()..).unwrap_or_default();
        let shown = digits(rest);
        let Some(after) = rest.get(shown..).filter(|_| shown > 0) else {
            continue;
        };
        let Some(after) = after.strip_prefix(" of ") else {
            continue;
        };
        let total = digits(after);
        let Some(tail) = after.get(total..).filter(|_| total > 0) else {
            continue;
        };
        if let Some(end) = tail.strip_prefix(" ready issues") {
            let whole = text.len() - end.len();
            return Ok(Some((
                text.get(at..whole).unwrap_or_default(),
                rest.get(..shown).unwrap_or_default(),
                after.get(..total).unwrap_or_default(),
            )));
        }
    }
    Ok(None)
}

/// `ready_truncated_exit`: the exit status, and the hint line for stderr, if any.
fn truncated_exit(
    args: &[String],
    done: &work_read::Captured,
    as_json: bool,
) -> Result<(u8, Option<String>), &'static str> {
    let status = work_read::exit_status(done.code);
    if done.code != 0 || has_flag(args, &LIMIT_FLAGS) {
        return Ok((status, None));
    }
    let haystack = if as_json { &done.stderr } else { &done.stdout };
    Ok(match showing(haystack)? {
        Some((_, shown, total)) if shown == total => (status, None),
        Some(_) if as_json => (TRUNCATED_EXIT, None),
        Some((notice, _, _)) => (
            status,
            Some(format!("⚠ {notice} — pass -n 0 for the full list\n")),
        ),
        None => (status, None),
    })
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    fn argv(words: &[&str]) -> Vec<String> {
        words.iter().map(|w| (*w).to_string()).collect()
    }

    fn captured(stdout: &str, stderr: &str, code: i32) -> work_read::Captured {
        work_read::Captured {
            stdout: stdout.to_string(),
            stderr: stderr.to_string(),
            code,
        }
    }

    #[test]
    fn narrowing_widens_to_an_unbounded_read() {
        assert_eq!(widen(&argv(&["--json"])), argv(&["--json"]));
        assert_eq!(
            widen(&argv(&["-t", "task"])),
            argv(&["-t", "task", "-n", "0"])
        );
        assert_eq!(
            widen(&argv(&["--label=x", "--limit", "5"])),
            argv(&["--label=x", "--limit", "5"])
        );
        // `-n5` is not the `-n` flag (Python compares the text before `=`).
        assert_eq!(
            widen(&argv(&["-u", "-n5"])),
            argv(&["-u", "-n5", "-n", "0"])
        );
    }

    #[test]
    fn the_api_route_is_recognised_from_the_flags_alone() {
        let route = |words: &[&str]| api_route(&widen(&argv(words)));
        assert_eq!(route(&["--json"]), Route::Cli);
        assert_eq!(route(&["--json", "-n", "5"]), Route::Cli);
        assert_eq!(route(&["--json", "-n", "0"]), Route::Api);
        assert_eq!(route(&["--json", "--limit=00"]), Route::Api);
        assert_eq!(route(&["--json", "-t", "task"]), Route::Api);
        assert_eq!(route(&["--json", "-u"]), Route::Api);
        assert_eq!(route(&["--json", "-p", "1"]), Route::Api);
        // An unmapped flag selects the CLI, whatever comes with it.
        assert_eq!(route(&["--json", "--mol", "m"]), Route::Cli);
        assert_eq!(route(&["--json", "--sort", "x", "-n", "0"]), Route::Cli);
        assert_eq!(route(&["--json", "-p", "x", "--explain", "y"]), Route::Cli);
        // A value missing at the end is `None`.
        assert_eq!(api_route(&argv(&["--json", "-t"])), Route::Cli);
        // `int()` of anything but plain digits is not this port's call.
        assert_eq!(route(&["--json", "-n", "+0"]), Route::Unsure);
        assert_eq!(route(&["--json", "-p", " 1"]), Route::Unsure);
    }

    #[test]
    fn the_truncation_notice_is_found_as_the_regex_finds_it() {
        assert_eq!(
            showing("a\nShowing 50 of 60 ready issues (x)\n").unwrap(),
            Some(("Showing 50 of 60 ready issues", "50", "60"))
        );
        assert_eq!(
            showing("Showing x of 2 ready issues; Showing 2 of 2 ready issues").unwrap(),
            Some(("Showing 2 of 2 ready issues", "2", "2"))
        );
        assert_eq!(showing("Showing 1 of 2 issues").unwrap(), None);
        assert!(showing("Showing \u{663} of 2 ready issues").is_err());
    }

    #[test]
    fn a_capped_read_that_was_cut_says_so() {
        let cut = captured("rows\nShowing 1 of 9 ready issues\n", "", 0);
        assert_eq!(
            truncated_exit(&argv(&[]), &cut, false).unwrap(),
            (
                0,
                Some("⚠ Showing 1 of 9 ready issues — pass -n 0 for the full list\n".into())
            )
        );
        let cut_json = captured("[]\n", "Showing 1 of 9 ready issues\n", 0);
        assert_eq!(
            truncated_exit(&argv(&["--json"]), &cut_json, true).unwrap(),
            (3, None)
        );
        // A limit flag, a failure, or a whole list: bd's own status.
        assert_eq!(
            truncated_exit(&argv(&["-n", "1"]), &cut, false).unwrap(),
            (0, None)
        );
        let failed = captured("Showing 1 of 9 ready issues\n", "", 2);
        assert_eq!(
            truncated_exit(&argv(&[]), &failed, false).unwrap(),
            (2, None)
        );
        let whole = captured("Showing 9 of 9 ready issues\n", "", 0);
        assert_eq!(
            truncated_exit(&argv(&[]), &whole, false).unwrap(),
            (0, None)
        );
    }
}
