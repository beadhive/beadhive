//! `bh-host-launch <subcommand>`: the operator and wrapper surface of the pointer
//! primitive (Rust ADR A13): `status`, `switch`, `rollback`, `confirm`, `hold`, `ready`,
//! `prune` and `reconcile`. With no subcommand (or `--` and the daemon's arguments) it is
//! the daemon unit's program: the launcher's start mode ([`super::launch`]), whose exit
//! status is the daemon's. The Python verbs `bh host runtime
//! status|switch|rollback|confirm|prune` and the daemon's gate (`ready`, `confirm`,
//! `hold`, `rollback`) are thin wrappers over these; none of them writes `switch.json`
//! itself.
//!
//! Exit codes (stable; wrappers branch on them):
//!
//! | Code | Meaning |
//! | --- | --- |
//! | 0 | done, or nothing to do |
//! | 1 | refused: a precondition does not hold, nothing written (also an unreadable record, the inconsistent row, and running as root) |
//! | 2 | usage |
//! | 3 | compare-and-set conflict: the record is not what `--nonce` / `--state` said; nothing written, re-read and decide again |
//! | 4 | rollback refused by `from`'s config check: the switch is `held`, `rollback-refused` |
//! | 5 | this host holds a frame grant: the operation belongs to the rollout flow |
//! | 74 | a file operation failed |

use std::ffi::OsString;
use std::io::Write;
use std::process::ExitCode;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use super::check::{ProcessCheck, DEFAULT_TIMEOUT_S};
use super::frame;
use super::record::{reason, State};
use super::store::{Context, Error, Expect, Home, NoFaults, OsEntropy, Outcome, SystemWallClock};
use crate::payload::SystemClock;

/// Done.
pub const EXIT_OK: u8 = 0;
/// Refused; nothing written.
pub const EXIT_REFUSED: u8 = 1;
/// Usage.
pub const EXIT_USAGE: u8 = 2;
/// Compare-and-set conflict.
pub const EXIT_CONFLICT: u8 = 3;
/// The rollback-target check refused; the switch is `held`, `rollback-refused`.
pub const EXIT_ROLLBACK_REFUSED: u8 = 4;
/// A frame host: use the rollout flow.
pub const EXIT_FRAME: u8 = 5;
/// A file operation failed (`EX_IOERR`).
pub const EXIT_IO: u8 = 74;

const USAGE: &str = "usage: bh-host-launch <subcommand> [options]
       bh-host-launch [-- <daemon arguments>...]

The host runtime's release pointer (docs/HOST-RUNTIME.md). Acts on $BH_HOME only.
With no subcommand it is the daemon unit's program: it reconciles, then runs
current/bin/bh-host-daemon (as its parent while a switch is unconfirmed, counting
unplanned exits and rolling back after runtime.json max_failures).

  status                      show current, previous, the switch record and the releases
  switch <version> [--rollout]
                              record a pending switch and point current at releases/<version>
  rollback [--reason R] [--check-timeout S] [--rollout]
                              run from's `bh config validate`, then roll current back to from
  confirm                     confirm a pending or held switch (moves previous to from)
  hold [--reason gate-timeout|rollback-refused]
                              hold a pending switch
  ready ready|load-inconclusive --nonce N --attempt A
                              record what the open attempt's daemon reported (the
                              daemon calls it; a stale nonce or attempt is exit 3)
  prune [--dry-run] [--reference-release V]...
                              delete unprotected, unused releases beyond runtime.json `keep`
  reconcile                   make current and previous agree with switch.json

Options for switch, rollback, confirm and hold:
  --nonce N, --state S        compare-and-set: act only if switch.json still has this
                              nonce and state (exit 3 otherwise)
  --rollout                   (switch and rollback) the caller is a rollout: on a frame
                              host, switch and rollback refuse (exit 5) without it. A
                              frame's first pointer needs a release sealed
                              artifact_verified: true, with or without it.
Every subcommand takes --json for a machine-readable result on stdout.

Exit codes: 0 done, 1 refused, 2 usage, 3 conflict, 4 rollback refused (held),
5 frame host (use the rollout flow), 74 file error.";

#[derive(Debug, Default)]
struct Args {
    sub: String,
    positional: Vec<String>,
    json: bool,
    dry_run: bool,
    rollout: bool,
    nonce: Option<String>,
    state: Option<String>,
    reason: Option<String>,
    check_timeout: Option<String>,
    attempt: Option<String>,
    references: Vec<String>,
}

fn parse(args: Vec<OsString>) -> Result<Args, String> {
    let mut out = Args::default();
    let mut it = args.into_iter().map(|a| {
        a.into_string()
            .map_err(|a| format!("argument {} is not UTF-8", a.to_string_lossy()))
    });
    out.sub = it.next().ok_or("no subcommand")??;
    while let Some(arg) = it.next() {
        let arg = arg?;
        let mut value = |name: &str| -> Result<String, String> {
            it.next().ok_or_else(|| format!("{name} needs a value"))?
        };
        match arg.as_str() {
            "--json" => out.json = true,
            "--dry-run" => out.dry_run = true,
            "--rollout" => out.rollout = true,
            "--nonce" => out.nonce = Some(value("--nonce")?),
            "--state" => out.state = Some(value("--state")?),
            "--reason" => out.reason = Some(value("--reason")?),
            "--check-timeout" => out.check_timeout = Some(value("--check-timeout")?),
            "--attempt" => out.attempt = Some(value("--attempt")?),
            "--reference-release" => out.references.push(value("--reference-release")?),
            flag if flag.starts_with('-') => return Err(format!("unknown option {flag}")),
            _ => out.positional.push(arg),
        }
    }
    Ok(out)
}

/// Runs `bh-host-launch` with `args` (after `argv[0]`).
#[must_use]
pub fn main(args: Vec<OsString>) -> ExitCode {
    let name = crate::LAUNCHER_NAME;
    let start_mode = args.first().is_none_or(|a| a == "--");
    if start_mode {
        let daemon_args = args.into_iter().skip(1).collect();
        // The launcher never declares a rollout: its crash-loop rollback still refuses
        // on a frame.
        return with_context(false, |ctx, _, _| super::launch::start(ctx, daemon_args));
    }
    let args = match parse(args) {
        Ok(args) => args,
        Err(why) => {
            eprintln!("{name}: {why}\n\n{USAGE}");
            return ExitCode::from(EXIT_USAGE);
        }
    };
    if matches!(args.sub.as_str(), "help" | "-h" | "--help") {
        println!("{USAGE}");
        return ExitCode::from(EXIT_OK);
    }
    with_context(args.rollout, |ctx, frame, clock| {
        run(ctx, &args, frame, clock)
    })
}

/// Refuses root, finds `$BH_HOME` and the frame marker, and runs `f` on the context
/// (with [`Context::rollout`] set to `rollout`).
fn with_context(
    rollout: bool,
    f: impl FnOnce(&Context<'_>, &frame::FrameCheck, &SystemClock) -> ExitCode,
) -> ExitCode {
    let name = crate::LAUNCHER_NAME;
    if let Some(why) = refuse_root(rustix::process::geteuid().as_raw()) {
        eprintln!("{name}: {why}");
        return ExitCode::from(EXIT_REFUSED);
    }
    let Some(root) = crate::home::bh_home(&|n| std::env::var_os(n)) else {
        eprintln!("{name}: cannot find a home directory (set BH_HOME)");
        return ExitCode::from(EXIT_REFUSED);
    };
    let frame = frame::detect(&root, &|n| std::env::var_os(n));
    let ctx = Context {
        home: Home::new(root),
        frame: frame.frame,
        rollout,
        own_exe: std::env::current_exe().ok(),
        clock: &SystemWallClock,
        entropy: &OsEntropy,
        faults: &NoFaults,
    };
    let clock = SystemClock(Instant::now());
    f(&ctx, &frame, &clock)
}

/// The release pointer belongs to the account that runs the host daemon, never to root
/// (Rust ADR A13): a root-owned `current` or launcher would lock that account out.
fn refuse_root(euid: u32) -> Option<&'static str> {
    (euid == 0).then_some(
        "refusing to run as root: the release pointer belongs to the account that runs the host daemon (run it as that account, without sudo)",
    )
}

fn usage_error(why: &str) -> ExitCode {
    eprintln!("{}: {why}\n\n{USAGE}", crate::LAUNCHER_NAME);
    ExitCode::from(EXIT_USAGE)
}

/// The subcommand is known and takes every option given.
fn check_options(args: &Args) -> Result<(), String> {
    let allowed: &[&str] = match args.sub.as_str() {
        "status" | "reconcile" => &[],
        "switch" => &["nonce", "state", "rollout"],
        "confirm" => &["nonce", "state"],
        "rollback" => &["nonce", "state", "reason", "check_timeout", "rollout"],
        "hold" => &["nonce", "state", "reason"],
        "ready" => &["nonce", "attempt"],
        "prune" => &["dry_run", "references"],
        other => return Err(format!("unknown subcommand {other:?}")),
    };
    let given = [
        ("nonce", args.nonce.is_some()),
        ("state", args.state.is_some()),
        ("reason", args.reason.is_some()),
        ("check_timeout", args.check_timeout.is_some()),
        ("attempt", args.attempt.is_some()),
        ("dry_run", args.dry_run),
        ("rollout", args.rollout),
        ("references", !args.references.is_empty()),
    ];
    match given.iter().find(|(k, set)| *set && !allowed.contains(k)) {
        Some((bad, _)) => Err(format!(
            "{} does not take --{}",
            args.sub,
            bad.replace('_', "-")
        )),
        None => Ok(()),
    }
}

fn run(ctx: &Context<'_>, args: &Args, frame: &frame::FrameCheck, clock: &SystemClock) -> ExitCode {
    let expect = match args.state.as_deref().map(State::parse) {
        Some(None) => {
            return usage_error("--state must be pending, held, confirmed or rolled-back")
        }
        state => Expect {
            nonce: args.nonce.clone(),
            state: state.flatten(),
        },
    };
    if let Err(why) = check_options(args) {
        return usage_error(&why);
    }
    let wants = usize::from(matches!(args.sub.as_str(), "switch" | "ready"));
    if args.positional.len() != wants {
        return usage_error(&format!(
            "{} takes {}",
            args.sub,
            match args.sub.as_str() {
                "switch" => "one release version",
                "ready" => "one report (ready or load-inconclusive)",
                _ => "no arguments",
            }
        ));
    }
    let result = match args.sub.as_str() {
        "status" => return status(ctx, args.json, frame),
        "switch" => ctx.switch(args.positional.first().map_or("", String::as_str), &expect),
        "rollback" => {
            let secs = match args.check_timeout.as_deref().map(str::parse::<u64>) {
                None => DEFAULT_TIMEOUT_S,
                Some(Ok(s)) if s > 0 => s,
                Some(_) => return usage_error("--check-timeout must be a whole number of seconds"),
            };
            let check = ProcessCheck {
                timeout: Duration::from_secs(secs),
                clock,
            };
            let why = args.reason.as_deref().unwrap_or(reason::OPERATOR_ROLLBACK);
            ctx.rollback(why, &expect, &check)
        }
        "confirm" => ctx.confirm(&expect),
        "hold" => ctx.hold(
            args.reason.as_deref().unwrap_or(reason::GATE_TIMEOUT),
            &expect,
        ),
        "ready" => {
            let (Some(nonce), Some(attempt)) = (args.nonce.as_deref(), args.attempt.as_deref())
            else {
                return usage_error("ready needs --nonce and --attempt");
            };
            let Ok(attempt) = attempt.parse::<u64>() else {
                return usage_error("--attempt must be a whole number");
            };
            ctx.ready(
                nonce,
                attempt,
                args.positional.first().map_or("", String::as_str),
            )
        }
        "prune" => ctx.prune(&args.references, args.dry_run),
        _ => ctx.reconcile(),
    };
    report(&args.sub, args.json, result)
}

fn report(sub: &str, as_json: bool, result: Result<Outcome, Error>) -> ExitCode {
    let name = crate::LAUNCHER_NAME;
    match result {
        Ok(out) => {
            if as_json {
                println!("{}", out.to_json());
            } else {
                println!("{}", out.message);
                for note in &out.notes {
                    println!("  {note}");
                }
                if let Some(Value::Object(releases)) = out.details.get("releases") {
                    for (v, d) in releases {
                        println!("  {v}: {}", d.as_str().unwrap_or_default());
                    }
                }
            }
            ExitCode::from(EXIT_OK)
        }
        Err(err) => {
            let (kind, code) = match &err {
                Error::Refused(_) => ("refused", EXIT_REFUSED),
                Error::Conflict(_) => ("conflict", EXIT_CONFLICT),
                Error::RollbackRefused(_) => ("rollback-refused", EXIT_ROLLBACK_REFUSED),
                Error::Frame(_) => ("frame", EXIT_FRAME),
                Error::Io(_) => ("io", EXIT_IO),
            };
            if as_json {
                println!(
                    "{}",
                    json!({"ok": false, "error": kind, "message": err.to_string()})
                );
            } else {
                eprintln!("{name} {sub}: {err}");
            }
            ExitCode::from(code)
        }
    }
}

fn status(ctx: &Context<'_>, as_json: bool, frame: &frame::FrameCheck) -> ExitCode {
    let mut value = match ctx.status() {
        Ok(value) => value,
        Err(err) => return report("status", as_json, Err(err)),
    };
    if let Value::Object(obj) = &mut value {
        obj.insert(
            "frame_check".into(),
            json!({"config": frame.config.display().to_string(), "why": frame.why}),
        );
    }
    if as_json {
        println!("{value}");
        return ExitCode::from(EXIT_OK);
    }
    let text = human_status(&value);
    let mut stdout = std::io::stdout().lock();
    let _ = stdout.write_all(text.as_bytes());
    ExitCode::from(EXIT_OK)
}

fn pointer_text(v: &Value) -> String {
    match v {
        Value::Null => "absent".to_string(),
        Value::Object(o) => o.get("release").and_then(Value::as_str).map_or_else(
            || {
                format!(
                    "{} (not a releases/<v> link)",
                    o.get("other").and_then(Value::as_str).unwrap_or_default()
                )
            },
            |r| format!("releases/{r}"),
        ),
        other => other.to_string(),
    }
}

/// The string at `pointer` in `v`, or empty.
fn text(v: &Value, pointer: &str) -> String {
    v.pointer(pointer)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_string()
}

fn flag(v: &Value, pointer: &str) -> bool {
    v.pointer(pointer).and_then(Value::as_bool) == Some(true)
}

fn human_status(v: &Value) -> String {
    let s = |p: &str| text(v, p);
    let mut lines = vec![
        format!("home      {}", s("/home")),
        format!(
            "frame     {} ({})",
            flag(v, "/frame"),
            s("/frame_check/why")
        ),
        format!(
            "current   {}",
            pointer_text(v.pointer("/current").unwrap_or(&Value::Null))
        ),
        format!(
            "previous  {}",
            pointer_text(v.pointer("/previous").unwrap_or(&Value::Null))
        ),
        record_line(v),
    ];
    if let Some(held) = v.pointer("/held").filter(|h| h.is_object()) {
        let held_max = held
            .get("held_max")
            .map(Value::to_string)
            .unwrap_or_default();
        lines.push(format!(
            "held      for {}s since {} (held_max {held_max}s)",
            held.get("for_s").map(Value::to_string).unwrap_or_default(),
            held.get("since")
                .and_then(Value::as_str)
                .unwrap_or_default(),
        ));
        if held.get("past_held_max").and_then(Value::as_bool) == Some(true) {
            lines.push(format!(
                "ALERT     held past held_max ({held_max}s): nothing changes until the operator \
                 acts; bh host runtime confirm, or bh host runtime rollback"
            ));
        }
    }
    let row = s("/reconcile/row");
    if flag(v, "/reconcile/inconsistent") {
        lines.push(format!(
            "state     inconsistent: {}",
            s("/reconcile/detail")
        ));
    } else if flag(v, "/reconcile/needs_repair") {
        lines.push(format!(
            "state     needs repair ({row}): {}",
            s("/reconcile/detail")
        ));
    } else if row != "unreadable" {
        lines.push(format!("state     {row}"));
    }
    lines.push(format!(
        "launcher  {}{}",
        if flag(v, "/launcher/present") {
            "installed"
        } else {
            "absent"
        },
        v.pointer("/launcher/promoted")
            .and_then(Value::as_str)
            .map(|n| format!(", promoted for {n}"))
            .unwrap_or_default()
    ));
    if flag(v, "/crash_loop/crash_looping") {
        lines.push(format!(
            "daemon    CRASH-LOOPING: {} quick exits in a row (last start {}){}",
            v.pointer("/crash_loop/quick_exits")
                .map(Value::to_string)
                .unwrap_or_default(),
            s("/crash_loop/last_exec"),
            v.pointer("/crash_loop/backoff_until")
                .and_then(Value::as_str)
                .map(|u| format!(", backing off until {u}"))
                .unwrap_or_default()
        ));
    }
    if s("/crash_loop/history") == "unreadable" {
        lines.push(format!(
            "warning   start-history.json {} (read as empty; the launcher rewrites it)",
            s("/crash_loop/unreadable_because")
        ));
    }
    lines.push("releases".to_string());
    let list = |p: &str| {
        v.pointer(p)
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default()
    };
    lines.extend(list("/releases").iter().map(release_line));
    lines.extend(
        list("/runtime/warnings")
            .iter()
            .map(|w| format!("warning   {}", w.as_str().unwrap_or_default())),
    );
    let mut out = lines.join("\n");
    out.push('\n');
    out
}

fn record_line(v: &Value) -> String {
    let s = |p: &str| text(v, p);
    let number = |p: &str| v.pointer(p).map(Value::to_string).unwrap_or_default();
    match s("/record_status").as_str() {
        "absent" => "switch    none recorded".to_string(),
        "unreadable" => format!("switch    UNREADABLE: {}", s("/reconcile/detail")),
        _ => format!(
            "switch    {} {} -> {}{} (nonce {}, attempt {}, failures {})",
            s("/record/state"),
            s("/record/from"),
            s("/record/to"),
            v.pointer("/record/reason")
                .and_then(Value::as_str)
                .map(|r| format!(", reason {r}"))
                .unwrap_or_default(),
            s("/record/nonce"),
            number("/record/attempt/n"),
            number("/record/failures"),
        ),
    }
}

fn release_line(r: &Value) -> String {
    let mut tags: Vec<String> = ["current", "previous"]
        .into_iter()
        .filter(|tag| flag(r, &format!("/{tag}")))
        .map(str::to_string)
        .collect();
    if !flag(r, "/sealed") {
        tags.push(format!("unsealed: {}", text(r, "/unsealed_because")));
    }
    format!(
        "  {}{}",
        text(r, "/version"),
        if tags.is_empty() {
            String::new()
        } else {
            format!("  ({})", tags.join(", "))
        }
    )
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn human_status_reports_crash_looping_and_an_unreadable_history() {
        let v = json!({
            "record_status": "absent",
            "crash_loop": {
                "history": "ok",
                "crash_looping": true,
                "quick_exits": 5,
                "last_exec": "2026-12-04T19:30:00Z",
                "backoff_until": "2026-12-04T19:30:32Z",
            },
        });
        let text = human_status(&v);
        assert!(
            text.contains("daemon    CRASH-LOOPING: 5 quick exits in a row (last start 2026-12-04T19:30:00Z), backing off until 2026-12-04T19:30:32Z"),
            "{text}"
        );
        let v = json!({
            "record_status": "absent",
            "crash_loop": {
                "history": "unreadable",
                "unreadable_because": "is not a JSON object",
                "crash_looping": false,
            },
        });
        let text = human_status(&v);
        assert!(!text.contains("CRASH-LOOPING"), "{text}");
        assert!(
            text.contains("start-history.json is not a JSON object"),
            "{text}"
        );
    }

    #[test]
    fn human_status_reports_held_for_and_the_held_max_alert() {
        let held = |for_s: u64, past: bool| {
            json!({
                "record_status": "absent",
                "held": {
                    "since": "2026-12-04T19:50:00Z",
                    "reason": "gate-timeout",
                    "for_s": for_s,
                    "held_max": 3600,
                    "past_held_max": past,
                },
            })
        };
        let text = human_status(&held(600, false));
        assert!(
            text.contains("held      for 600s since 2026-12-04T19:50:00Z (held_max 3600s)"),
            "{text}"
        );
        assert!(!text.contains("ALERT"), "{text}");
        let text = human_status(&held(3601, true));
        assert!(
            text.contains("ALERT     held past held_max (3600s): nothing changes until the operator acts; bh host runtime confirm, or bh host runtime rollback"),
            "{text}"
        );
        let text = human_status(&json!({"record_status": "absent", "held": null}));
        assert!(!text.contains("held "), "{text}");
    }

    fn options(words: &[&str]) -> Result<Args, String> {
        let parsed = parse(words.iter().map(OsString::from).collect())?;
        check_options(&parsed).map(|()| parsed)
    }

    #[test]
    fn switch_and_rollback_take_rollout_and_nothing_else_does() {
        let args = options(&["switch", "2.0.0", "--rollout"]).unwrap();
        assert!(args.rollout);
        assert_eq!(args.positional, ["2.0.0"]);
        let args = options(&[
            "rollback",
            "--rollout",
            "--reason",
            "operator-rollback",
            "--nonce",
            "n",
        ])
        .unwrap();
        assert!(args.rollout);
        assert!(!options(&["switch", "2.0.0"]).unwrap().rollout);
        assert!(!options(&["rollback"]).unwrap().rollout);
        for (sub, rest) in [
            ("confirm", &[][..]),
            ("hold", &[]),
            ("ready", &["ready", "--nonce", "n", "--attempt", "1"]),
            ("prune", &[]),
            ("status", &[]),
            ("reconcile", &[]),
        ] {
            let words: Vec<&str> = [sub]
                .into_iter()
                .chain(rest.iter().copied())
                .chain(["--rollout"])
                .collect();
            assert_eq!(
                options(&words).unwrap_err(),
                format!("{sub} does not take --rollout"),
                "{words:?}"
            );
        }
        assert_eq!(
            options(&["switch", "2.0.0", "--dry-run"]).unwrap_err(),
            "switch does not take --dry-run"
        );
        assert_eq!(
            options(&["nope", "--rollout"]).unwrap_err(),
            "unknown subcommand \"nope\""
        );
    }

    #[test]
    fn root_is_refused_and_any_other_account_is_not() {
        assert!(refuse_root(0).unwrap().contains("root"));
        assert_eq!(refuse_root(1000), None);
        assert_eq!(refuse_root(501), None);
    }
}
