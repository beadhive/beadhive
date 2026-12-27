//! The rollback-target check: `from`'s own `bh config validate`, the one subprocess a
//! native rollback runs (Rust ADR A13; host runtime ADR Decision 13).
//!
//! The exit-code contract, as callers read it:
//!
//! | `bh config validate` | Verdict |
//! | --- | --- |
//! | 0 | pass |
//! | 1, from a release that has the contract | **refuse**: the switch is left `held`, reason `rollback-refused` |
//! | 75 (`EX_TEMPFAIL`, a load or transport failure) | inconclusive: the rollback proceeds, with a warning |
//! | any other non-zero, or 1 from a release older than the contract | inconclusive |
//! | killed by a signal, did not start, or outlived the timeout | inconclusive |
//!
//! The check runs while `switch.lock` is NOT held (the lock is close-on-exec anyway, so
//! the child could not inherit it), and is bounded: past its timeout the child is killed.

use std::path::Path;
use std::process::{Command, Stdio};
use std::time::Duration;

use crate::payload::Clock;

/// The first release whose `bh config validate` follows the exit-code contract (exit 75
/// on a load failure, 1 only on a schema refusal): 0.45.0, the release that ships
/// sub-epic B (`bh-7r6859`) with the contract (`bh-z2526a`). A `from` older than it is
/// read as pre-contract, so its exit 1 stays inconclusive. The Python mirror is
/// `beadhive.host_runtime_stage.CONTRACT_SINCE`; a test holds the two equal.
pub const CONTRACT_SINCE: Option<&str> = Some("0.45.0");

/// The default bound on the check, seconds.
pub const DEFAULT_TIMEOUT_S: u64 = 120;

/// How often the bounded wait looks at the child.
const POLL: Duration = Duration::from_millis(100);

/// How one run of the check ended.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CheckRun {
    /// It exited with this code.
    Exited(i32),
    /// It was killed by a signal.
    Signaled,
    /// It outlived the timeout and was killed.
    TimedOut,
    /// It could not be started.
    NotStarted(String),
}

/// What the rollback does with a check result.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Verdict {
    /// `from` reads the config.
    Pass,
    /// `from` could not be checked; proceed, with this warning.
    Inconclusive(String),
    /// `from` refuses the config: no rollback.
    Refuse,
}

/// Runs `from`'s check.
pub trait ConfigCheck {
    /// Runs `<bh> config validate`.
    fn run(&self, bh: &Path) -> CheckRun;

    /// The first release with the exit-code contract ([`CONTRACT_SINCE`]).
    fn contract_since(&self) -> Option<&str> {
        CONTRACT_SINCE
    }
}

/// Reads a check result under the exit-code contract.
#[must_use]
pub fn classify(run: &CheckRun, has_contract: bool) -> Verdict {
    match run {
        CheckRun::Exited(0) => Verdict::Pass,
        CheckRun::Exited(1) if has_contract => Verdict::Refuse,
        CheckRun::Exited(75) => Verdict::Inconclusive(
            "`from` could not load the config (exit 75, a load or transport failure)".into(),
        ),
        CheckRun::Exited(code) => Verdict::Inconclusive(format!(
            "`from` could not be checked: `bh config validate` exited {code}{}",
            if has_contract {
                ""
            } else {
                " from a release older than the exit-code contract"
            }
        )),
        CheckRun::Signaled => {
            Verdict::Inconclusive("`from`'s `bh config validate` was killed by a signal".into())
        }
        CheckRun::TimedOut => {
            Verdict::Inconclusive("`from`'s `bh config validate` outlived its timeout".into())
        }
        CheckRun::NotStarted(why) => Verdict::Inconclusive(format!(
            "`from`'s `bh config validate` could not start: {why}"
        )),
    }
}

/// True when `from`'s `bh config validate` follows the exit-code contract.
#[must_use]
pub fn has_contract(from: &str, since: Option<&str>) -> bool {
    use super::version::Version;
    match (since.and_then(Version::parse), Version::parse(from)) {
        (Some(since), Some(from)) => from >= since,
        _ => false,
    }
}

/// The real check: a child process, its stdout and stderr sent to this process's stderr
/// (so a caller reading this process's stdout sees only the result), bounded by `timeout`
/// on `clock`.
#[derive(Debug)]
pub(crate) struct ProcessCheck<'a, C: Clock> {
    /// How long the child may run.
    pub(crate) timeout: Duration,
    /// The monotonic clock the bound is measured on.
    pub(crate) clock: &'a C,
}

impl<C: Clock> ConfigCheck for ProcessCheck<'_, C> {
    fn run(&self, bh: &Path) -> CheckRun {
        let mut cmd = Command::new(bh);
        cmd.args(["config", "validate"]).stdin(Stdio::null());
        cmd.stdout(Stdio::from(std::io::stderr()));
        cmd.stderr(Stdio::from(std::io::stderr()));
        let mut child = match cmd.spawn() {
            Ok(child) => child,
            Err(e) => return CheckRun::NotStarted(format!("{}: {e}", bh.display())),
        };
        let started = self.clock.now();
        loop {
            match child.try_wait() {
                Ok(Some(status)) => {
                    return status.code().map_or(CheckRun::Signaled, CheckRun::Exited);
                }
                Ok(None) => {}
                Err(e) => return CheckRun::NotStarted(format!("cannot wait for it: {e}")),
            }
            if self.clock.now().saturating_sub(started) >= self.timeout {
                let _ = child.kill();
                let _ = child.wait();
                return CheckRun::TimedOut;
            }
            self.clock.sleep(POLL);
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::cell::Cell;

    use super::*;

    #[test]
    fn the_exit_code_contract() {
        assert_eq!(classify(&CheckRun::Exited(0), true), Verdict::Pass);
        assert_eq!(classify(&CheckRun::Exited(0), false), Verdict::Pass);
        assert_eq!(classify(&CheckRun::Exited(1), true), Verdict::Refuse);
        for run in [
            CheckRun::Exited(1),
            CheckRun::Exited(70),
            CheckRun::Exited(75),
            CheckRun::Exited(2),
            CheckRun::Signaled,
            CheckRun::TimedOut,
            CheckRun::NotStarted("gone".into()),
        ] {
            assert!(
                matches!(classify(&run, false), Verdict::Inconclusive(_)),
                "{run:?}"
            );
        }
        for code in [70, 75, 2] {
            assert!(matches!(
                classify(&CheckRun::Exited(code), true),
                Verdict::Inconclusive(_)
            ));
        }
    }

    #[test]
    fn the_shipped_contract_starts_at_0_45_0() {
        assert_eq!(CONTRACT_SINCE, Some("0.45.0"));
        assert!(has_contract("0.45.0", CONTRACT_SINCE));
        assert!(has_contract("0.45.1", CONTRACT_SINCE));
        assert!(!has_contract("0.44.4", CONTRACT_SINCE));
        assert!(!has_contract("0.45.0rc1", CONTRACT_SINCE));
    }

    #[test]
    fn the_contract_starts_at_a_named_release() {
        assert!(!has_contract("0.44.4", None));
        assert!(has_contract("0.46.0", Some("0.46.0")));
        assert!(has_contract("0.46.1", Some("0.46.0")));
        assert!(!has_contract("0.46.0rc1", Some("0.46.0")));
        assert!(!has_contract("0.45.9", Some("0.46.0")));
    }

    /// A clock that moves only when slept on.
    #[derive(Default)]
    struct FakeClock(Cell<Duration>);

    impl Clock for FakeClock {
        fn now(&self) -> Duration {
            self.0.get()
        }
        fn sleep(&self, d: Duration) {
            self.0.set(self.0.get() + d);
        }
    }

    /// A clock that never moves: the bounded wait polls until the child ends, however
    /// long the host takes to run it.
    struct Frozen;

    impl Clock for Frozen {
        fn now(&self) -> Duration {
            Duration::ZERO
        }
        fn sleep(&self, _: Duration) {
            std::thread::yield_now();
        }
    }

    #[cfg(unix)]
    #[test]
    fn the_real_check_reports_exits_and_kills_a_child_past_its_bound() {
        let root = std::env::temp_dir().join(format!("bh-check-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let check = ProcessCheck {
            timeout: Duration::from_secs(5),
            clock: &Frozen,
        };
        for code in [0, 1, 75] {
            let script = root.join(format!("bh-{code}"));
            crate::testing::write_script(
                &script,
                &format!("#!/bin/sh\n[ \"$1 $2\" = 'config validate' ] || exit 9\nexit {code}\n"),
            );
            let run = crate::testing::exclusive(|| check.run(&script));
            assert_eq!(run, CheckRun::Exited(code));
        }
        // A child that never ends is killed once the FAKE clock passes the bound: no real
        // time passes beyond the polls' bookkeeping.
        let hang = root.join("bh-hang");
        crate::testing::write_script(&hang, "#!/bin/sh\nexec sleep 1000000\n");
        let clock = FakeClock::default();
        let check = ProcessCheck {
            timeout: Duration::from_secs(5),
            clock: &clock,
        };
        let run = crate::testing::exclusive(|| check.run(&hang));
        assert_eq!(run, CheckRun::TimedOut);
        assert!(clock.now() >= Duration::from_secs(5));
        // A spawn that fails forks all the same.
        let missing = crate::testing::exclusive(|| check.run(&root.join("absent")));
        assert!(matches!(missing, CheckRun::NotStarted(_)), "{missing:?}");
        std::fs::remove_dir_all(root).unwrap();
    }
}
