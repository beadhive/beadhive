//! Process hand-off, independent of how the payload was found: both entry points take the
//! program, its arguments and the environment to add, so they hold for any exec target (a
//! console script, `python -m beadhive`, a test stub).
//!
//! - [`exec`] (Unix, the default): replace this process with the target. Same pid, same
//!   signals, same exit status, nothing to forward.
//! - [`spawn_and_wait`] (every platform; the Windows path, and an opt-in on Unix through
//!   [`SPAWN_VAR`]): start the target as a child, give it the shim's stdio and wait.
//!
//! The spawn path keeps the three things `exec` gives for free:
//!
//! 1. **Exit status.** A normal exit returns the child's full code (a Windows exit code
//!    is 32 bits wide; it is never masked). A child killed by a signal is mirrored: the
//!    shim re-raises that signal with its default action, so the shell sees the same
//!    status (128 plus the signal) and job control sees the same kill.
//! 2. **Signals.** INT, TERM, HUP and QUIT are forwarded to the child, but only when
//!    another process sent them (`kill(2)` and relatives). A signal the kernel raised for
//!    a terminal (Ctrl-C) already went to the child, which shares the foreground process
//!    group; forwarding it again would deliver it twice. See [`SignalOrigin`] for how the
//!    two are told apart on Linux and on macOS.
//! 3. **Stdio.** The child inherits stdin, stdout and stderr (and so the terminal) as
//!    they are.
//!
//! SIGPIPE: see [`SIGPIPE_POLICY`].
//!
//! Known limits of the spawn path (each pinned by `tests/fidelity.rs` where it can be):
//!
//! - `std::process::Command` clears the signal mask in the child, so a caller that
//!   blocked a signal does not pass the block on.
//! - Re-raising a core-dumping signal (QUIT, SEGV, ABRT) after the child died of it makes
//!   the shim dump core too, as the child did.
//! - The shim catches INT and HUP to forward them, which replaces a caller's ignore of
//!   them (`nohup bh`, or `bh &` from a script): the child starts with the default.
//!   `exec` keeps the ignore.
//! - `kill` and `killpg` look alike, so a group signal can reach the child twice.
//! - macOS only: INT or QUIT sent with `kill(2)` to the shim's pid alone, from outside
//!   its session, while it is in the foreground of a terminal, is taken for a typed one
//!   and not forwarded. The kernel reports the two identically ([`SignalOrigin`]). TERM
//!   and HUP are always forwarded (so a hangup may reach the child twice), and so is
//!   every signal when there is no terminal.

use std::ffi::{OsStr, OsString};
use std::io;
use std::path::Path;
use std::process::{Command, ExitCode};

/// Set to a non-empty value other than `0` to make the shim spawn and wait instead of
/// `exec`ing, on Unix. It is how the spawn path is tested on the platforms that could
/// `exec` anyway; on Windows spawning is the only mode.
pub const SPAWN_VAR: &str = "BH_SHIM_SPAWN";

/// The SIGPIPE disposition the payload starts with.
///
/// The Rust runtime sets SIGPIPE to ignored in its own process, and
/// `std::process::Command` puts it back to the DEFAULT (terminate) in the child before
/// `exec`, whatever the caller left. So the payload always starts with SIGPIPE at its
/// default, in `exec` and in spawn mode alike, even when the caller had it ignored.
/// Stable Rust has no way to read the caller's disposition back (that is
/// `-Zon-broken-pipe=inherit`, nightly only), so the policy is pinned rather than
/// preserved:
///
/// - the Python payload is unaffected: the interpreter sets SIGPIPE to ignored itself at
///   startup, so a closed pipe is an `EPIPE` error either way;
/// - any other target (a shell script, a native tool) sees the default, which is what an
///   interactive shell gives it.
///
/// `tests/fidelity.rs` pins this, so a change of policy is a decision, not an accident.
pub const SIGPIPE_POLICY: &str = "default";

/// How a child ended.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Outcome {
    /// It exited with this code. Kept whole: a Windows exit code is 32 bits (`0xC000013A`
    /// is a console Ctrl-C), so it is never masked to eight.
    Exited(i32),
    /// It was killed by this signal (Unix only).
    Signaled(i32),
}

fn command(program: &Path, args: &[OsString], env: &[(OsString, OsString)]) -> Command {
    let mut cmd = Command::new(program);
    cmd.args(args);
    for (key, value) in env {
        cmd.env(key, value);
    }
    cmd
}

/// Whether the environment asks for the spawn path on Unix.
#[must_use]
pub fn spawn_requested(value: Option<&OsStr>) -> bool {
    value.is_some_and(|v| !v.is_empty() && v != "0")
}

/// Replaces this process with `program`. Returns only on failure.
#[cfg(unix)]
#[must_use]
pub fn exec(program: &Path, args: &[OsString], env: &[(OsString, OsString)]) -> io::Error {
    use std::os::unix::process::CommandExt;
    command(program, args, env).exec()
}

/// Starts `program`, forwards the signals that were aimed at the shim, and waits.
///
/// # Errors
///
/// When the program cannot be started, or waiting for it fails.
pub fn spawn_and_wait(
    program: &Path,
    args: &[OsString],
    env: &[(OsString, OsString)],
) -> io::Result<Outcome> {
    let mut cmd = command(program, args, env);
    #[cfg(unix)]
    {
        let forwarder = signals::Forwarder::install()?;
        let mut child = cmd.spawn()?;
        forwarder.start(&child);
        let status = child.wait()?;
        Ok(outcome(status))
    }
    #[cfg(not(unix))]
    {
        // TODO(bh-0mq18t): a console control handler (CTRL_C / CTRL_BREAK) and a job object,
        // behind the same shape as `signals::Forwarder`. Until then the console delivers
        // Ctrl-C to the child itself, which shares the console.
        Ok(outcome(cmd.status()?))
    }
}

#[cfg(unix)]
fn outcome(status: std::process::ExitStatus) -> Outcome {
    use std::os::unix::process::ExitStatusExt;
    match (status.code(), status.signal()) {
        (Some(code), _) => Outcome::Exited(code),
        (None, Some(sig)) => Outcome::Signaled(sig),
        (None, None) => Outcome::Exited(1),
    }
}

#[cfg(not(unix))]
fn outcome(status: std::process::ExitStatus) -> Outcome {
    Outcome::Exited(status.code().unwrap_or(1))
}

/// Ends the shim the way the child ended. A signal death re-raises the signal; a normal
/// exit returns the child's code (on Unix an `ExitCode`; elsewhere the process exits with
/// the full 32-bit code, which `ExitCode` cannot carry).
#[must_use]
pub fn finish(outcome: Outcome) -> ExitCode {
    match outcome {
        Outcome::Exited(code) => exit_with(code),
        Outcome::Signaled(sig) => {
            #[cfg(unix)]
            signals::reraise(sig);
            // Not reached when the re-raise terminates us; the shell convention otherwise.
            exit_with(128_i32.saturating_add(sig))
        }
    }
}

#[cfg(unix)]
fn exit_with(code: i32) -> ExitCode {
    // A Unix exit status is eight bits (the kernel masks it); a code outside that range
    // cannot come from `wait`, so this only clamps a synthetic `128 + signal`.
    ExitCode::from(u8::try_from(code & 0xff).unwrap_or(1))
}

#[cfg(not(unix))]
fn exit_with(code: i32) -> ExitCode {
    // `ExitCode::from` takes a u8, which would truncate a Windows NTSTATUS (N4, bh-42b8ob).
    std::process::exit(code)
}

/// What the kernel told us about a signal sent to the shim, reduced to the facts the
/// forwarding decision uses.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct SignalOrigin {
    /// `si_code` says another process sent it (`kill`, `tkill`, `sigqueue`, `mq_notify`).
    /// Linux fills this in; macOS leaves `si_code` zero for most deliveries, so it cannot
    /// be the only test there.
    pub sent_by_process: bool,
    /// `si_pid`/`si_uid` name a sending process. On Linux a terminal-generated signal has
    /// neither. On macOS it can: for a Ctrl-C on a pty, `si_pid` is the process that
    /// wrote the character to the pty master (a terminal emulator, sshd, tmux).
    pub has_sender: bool,
    /// The signal is one a terminal generates and everything about the sender fits a
    /// terminal having generated it. Read only when `si_code` does not settle the matter.
    pub fits_terminal: bool,
}

impl SignalOrigin {
    /// Forward only a signal another process sent. This is the macOS-correct handler: it
    /// never compares `si_code` with a platform constant, so there is no `0x10001`.
    ///
    /// - Linux: `kill(2)` gives `si_code == SI_USER` (`sent_by_process`) and a sender; a
    ///   terminal signal gives `SI_KERNEL` and no sender.
    /// - macOS: `si_code` is 0 for both, and both can name a sender (measured on macOS
    ///   26, bh-j2ijn1: a Ctrl-C and a `kill(2)` by the pty's owner give the same
    ///   `siginfo`). `fits_terminal` decides: the kernel signals only the terminal's
    ///   foreground group, and the owner of a pty is not in the session that runs on it.
    #[must_use]
    pub fn should_forward(self) -> bool {
        self.sent_by_process || (self.has_sender && !self.fits_terminal)
    }
}

#[cfg(unix)]
mod signals {
    use std::fs::File;
    use std::process::Child;
    use std::sync::mpsc::{channel, Sender};
    use std::thread;

    use rustix::process::{getpgrp, getsid, kill_process, Pid, Signal};
    use rustix::termios::tcgetpgrp;
    use signal_hook::consts::{SIGHUP, SIGINT, SIGQUIT, SIGTERM};
    use signal_hook::iterator::exfiltrator::origin::WithOrigin;
    use signal_hook::iterator::SignalsInfo;
    use signal_hook::low_level::siginfo::{Cause, Origin};

    use super::SignalOrigin;

    /// The signals a kill can aim at the shim and the child should see.
    const FORWARDED: [i32; 4] = [SIGINT, SIGTERM, SIGHUP, SIGQUIT];

    fn named(sig: i32) -> Option<Signal> {
        match sig {
            SIGINT => Some(Signal::INT),
            SIGTERM => Some(Signal::TERM),
            SIGHUP => Some(Signal::HUP),
            SIGQUIT => Some(Signal::QUIT),
            _ => None,
        }
    }

    impl SignalOrigin {
        /// Reads the facts of one delivery, for every place that forwards signals.
        pub(crate) fn of(origin: &Origin) -> Self {
            let sent_by_process = matches!(origin.cause, Cause::Sent(_));
            let sender = origin.process.and_then(|p| Pid::from_raw(p.pid));
            Self {
                sent_by_process,
                has_sender: sender.is_some(),
                fits_terminal: !sent_by_process && fits_terminal(origin.signal, sender),
            }
        }
    }

    /// Whether `sig` from `sender` may have been typed on this process's terminal: a
    /// signal a key generates, while this process is in the terminal's foreground
    /// group (the only group a key signals), from a process outside this session. A
    /// sender that is gone, or a session that cannot be read, does not fit: an extra
    /// copy is better than none.
    fn fits_terminal(sig: i32, sender: Option<Pid>) -> bool {
        let outside_session = || match (getsid(sender), getsid(None)) {
            (Ok(theirs), Ok(ours)) => theirs != ours,
            _ => false,
        };
        let in_foreground = || {
            File::open("/dev/tty")
                .ok()
                .and_then(|tty| tcgetpgrp(&tty).ok())
                .is_some_and(|group| group == getpgrp())
        };
        matches!(sig, SIGINT | SIGQUIT) && sender.is_some() && outside_session() && in_foreground()
    }

    /// Catches the forwarded signals from before the child starts (so none can kill the
    /// shim while it is starting the child). The forwarding thread is started first,
    /// so a failure to start it is an error before any child exists; it waits for the
    /// child's pid, and signals that arrive meanwhile wait in `signal-hook`'s pipe.
    pub(super) struct Forwarder {
        pid: Sender<Pid>,
    }

    impl Forwarder {
        pub(super) fn install() -> std::io::Result<Self> {
            let mut signals = SignalsInfo::<WithOrigin>::new(FORWARDED)?;
            let (pid, child) = channel::<Pid>();
            // Detached on purpose: it ends with the process, right after `wait` returns.
            thread::Builder::new()
                .name("bh-signal-forward".into())
                .spawn(move || {
                    let Ok(pid) = child.recv() else { return };
                    for origin in signals.forever() {
                        let seen = SignalOrigin::of(&origin);
                        if let (true, Some(sig)) = (seen.should_forward(), named(origin.signal)) {
                            // The child may already be gone (ESRCH); nothing to do then.
                            let _ = kill_process(pid, sig);
                        }
                    }
                })?;
            Ok(Self { pid })
        }

        pub(super) fn start(self, child: &Child) {
            if let Some(pid) = i32::try_from(child.id()).ok().and_then(Pid::from_raw) {
                let _ = self.pid.send(pid);
            }
        }
    }

    /// Dies of `sig` with its default action, as the child did, so the parent shell sees
    /// the same wait status. Returns only if that failed.
    pub(super) fn reraise(sig: i32) {
        let _ = signal_hook::low_level::emulate_default_handler(sig);
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn only_a_signal_another_process_sent_is_forwarded() {
        let table = [
            // (sent by si_code, has a sender pid, fits a terminal) -> forward?
            ((true, true, false), true),    // Linux kill(2)
            ((true, true, true), true),     // si_code settles it, whoever the sender is
            ((true, false, false), true),   // a sender in another pid namespace (si_pid 0)
            ((false, true, false), true),   // macOS kill(2): si_code left at 0, si_pid set
            ((false, true, true), false),   // macOS Ctrl-C on a pty: si_pid is the pty's owner
            ((false, false, false), false), // a terminal signal, Linux (SI_KERNEL)
        ];
        for ((sent_by_process, has_sender, fits_terminal), want) in table {
            let origin = SignalOrigin {
                sent_by_process,
                has_sender,
                fits_terminal,
            };
            assert_eq!(origin.should_forward(), want, "{origin:?}");
        }
    }

    #[test]
    fn the_spawn_switch_reads_a_set_non_zero_value() {
        assert!(!spawn_requested(None));
        assert!(!spawn_requested(Some(OsStr::new(""))));
        assert!(!spawn_requested(Some(OsStr::new("0"))));
        assert!(spawn_requested(Some(OsStr::new("1"))));
        assert!(spawn_requested(Some(OsStr::new("yes"))));
    }

    #[cfg(unix)]
    #[test]
    fn exit_codes_keep_their_value_and_signals_map_to_128_plus() {
        assert_eq!(exit_with(0), ExitCode::from(0));
        assert_eq!(exit_with(255), ExitCode::from(255));
        assert_eq!(exit_with(143), ExitCode::from(143));
    }
}
