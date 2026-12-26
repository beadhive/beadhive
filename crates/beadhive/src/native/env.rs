//! The process environment, captured once per invocation, and the environment checks
//! every native port shares.
//!
//! A port answers only when the Python payload, started with the same environment, would
//! run the same code path silently. Most of what could make it speak or act differently
//! is named by environment variables, so the checks here are an ALLOW-list: a `BH_*`
//! variable the port has not been shown to be indifferent to delegates, as does every
//! legacy `WS_*` alias (the payload warns about those), every `PYTHON*` variable (they
//! change how the interpreter itself behaves: warnings, verbosity, encodings) and Click's
//! completion variables (`_BH_COMPLETE` and kin).

use std::ffi::{OsStr, OsString};

/// The environment of this invocation, as `(name, value)` pairs in the order the OS gave
/// them.
#[derive(Debug, Clone, Default)]
pub(crate) struct Env {
    vars: Vec<(OsString, OsString)>,
}

/// `BH_*` variables a native port may run with: the shim's own (the payload never reads
/// them, or consumes them at startup), the path overrides the native config loader
/// implements itself, variables shown not to change the output or the effects of a
/// read-only command, and variables every port they reach implements itself or delegates
/// on. Anything else named `BH_*` delegates.
const ALLOWED_BH_VARS: [&str; 21] = [
    // The shim's own (src/lib.rs, src/guard.rs, src/process.rs, src/uv.rs).
    "BH_NATIVE",
    // The fallback counter's opt-in (src/native/counter.rs): read by the shim only.
    "BH_NATIVE_COUNTER",
    "BH_SHIM_ARGV0",
    "BH_SHIM_EXEC_PID",
    "BH_SHIM_SPAWN",
    "BH_SHIM_DEV_CHECKOUT",
    "BH_UV",
    "BH_UV_BASE_URL",
    "BH_UV_DOWNLOAD",
    "BH_UV_DOWNLOAD_TIMEOUT_SECS",
    "BH_INSTALL_LOCK_WAIT_SECS",
    // Path overrides, implemented by `native::config::Paths`.
    "BH_HOME",
    "BH_CONFIG",
    "BH_HQ",
    // The worktree root: read at startup only to look for a per-worktree telemetry overlay,
    // which writes nothing and prints nothing while telemetry is off (the only state the
    // native config subset admits).
    "BH_WORKTREES",
    // The setup gate's bypass: every native verb so far is gate-exempt or checks it itself.
    "BH_SKIP_SETUP_CHECK",
    // The test fence's marker; the payload never reads it.
    "BH_HERMETIC_FENCE",
    // Pass-through, not delegate (bh-8snmro): seats export these, and delegating on them
    // made every native verb Python's on those seats. Where the payload reads each one:
    //
    // - `BH_DEV`, the seat identity (`identity._env_actor`, `config_store`'s
    //   `guard_hq_registry_controller`). No native read resolves an actor: the `bh bd`
    //   passthrough's `guard_bd` judges only `github push/sync`, never a read verb, and bd and git
    //   inherit the variable on both sides alike. A host-config write refuses a controller seat
    //   (`ctrl/`), so `config set/unset` delegate on one (`ops::config_write`).
    // - `BH_BD_PASS_ENABLED` and `BH_DEBUG`, the passthrough switch's overrides
    //   (`config._pass_enabled`): the `bh bd` port implements that precedence (`ops::bd`).
    //   `BH_DEBUG`'s other readers (the plan gate, the wisp-cleanup guard, the `bh git` switch)
    //   sit on paths no native verb takes.
    "BH_DEV",
    "BH_BD_PASS_ENABLED",
    "BH_DEBUG",
    // Pass-through (bh-7l8l28): agent sessions export it. The payload reads it in one place,
    // `cache_locality.resolve_cache`, to choose where a framework's dependency cache goes
    // when a command is provisioned or validated. No native-owned operation reaches that
    // (`docs/NATIVE.md`, the seat and session variables).
    "BH_DURABLE_CACHE_DIR",
];

impl Env {
    /// This process's environment.
    pub(crate) fn capture() -> Self {
        Self {
            vars: std::env::vars_os().collect(),
        }
    }

    /// An environment of exactly `vars`, in this order (the conformance seam,
    /// [`crate::native::decide_for_conformance`]).
    pub(crate) fn from_vars(vars: Vec<(OsString, OsString)>) -> Self {
        Self { vars }
    }

    /// An environment of exactly `pairs` (tests).
    #[cfg(test)]
    pub(crate) fn of(pairs: &[(&str, &str)]) -> Self {
        Self {
            vars: pairs
                .iter()
                .map(|(k, v)| (OsString::from(k), OsString::from(v)))
                .collect(),
        }
    }

    /// The value of `name`, matched exactly (case-sensitive), as the OS holds it.
    pub(crate) fn get(&self, name: &str) -> Option<&OsStr> {
        self.vars
            .iter()
            .find(|(k, _)| k == name)
            .map(|(_, v)| v.as_os_str())
    }

    /// The value of `name` when it is set to something non-empty and valid UTF-8; `Err`
    /// when it is set to something that is not UTF-8 (the caller delegates).
    pub(crate) fn text(&self, name: &str) -> Result<Option<&str>, ()> {
        match self.get(name) {
            None => Ok(None),
            Some(value) if value.is_empty() => Ok(None),
            Some(value) => value.to_str().map(Some).ok_or(()),
        }
    }

    /// Whether a variable named `GIT_*` outside `allowed` is set: git's behaviour (the
    /// repository it finds, its config, its prompts) hangs on these.
    pub(crate) fn has_other_git_var(&self, allowed: &[&str]) -> bool {
        self.names().any(|name| {
            name.to_str()
                .is_none_or(|n| n.to_ascii_uppercase().starts_with("GIT_") && !allowed.contains(&n))
        })
    }

    /// Whether a variable can make git record its runs (`GIT_TRACE`, `GIT_TRACE2_EVENT`
    /// and the other `GIT_TRACE*` targets) or set configuration that can
    /// (`GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, as `git -c` does). A port that runs
    /// `git` and may still delegate afterwards would have the payload's own `git` record
    /// the same query a second time, so it delegates before git starts. Tracing set in a
    /// git config file is not seen here (`docs/NATIVE.md`, residuals).
    pub(crate) fn git_may_trace(&self) -> bool {
        self.names().any(|name| {
            name.to_str().is_none_or(|n| {
                n.starts_with("GIT_TRACE")
                    || n == "GIT_CONFIG_PARAMETERS"
                    || n == "GIT_CONFIG_COUNT"
            })
        })
    }

    /// Every variable name.
    fn names(&self) -> impl Iterator<Item = &OsStr> {
        self.vars.iter().map(|(k, _)| k.as_os_str())
    }

    /// Every variable, name and value, in the order the OS gave them.
    pub(crate) fn pairs(&self) -> impl Iterator<Item = (&OsStr, &OsStr)> {
        self.vars
            .iter()
            .map(|(k, v)| (k.as_os_str(), v.as_os_str()))
    }

    /// Why the payload, started with this environment, might not run a read-only native
    /// command's code path silently; `None` when nothing here stands in the way.
    pub(crate) fn startup_doubt(&self) -> Option<&'static str> {
        let mut seen = std::collections::BTreeSet::new();
        for name in self.names() {
            if !seen.insert(name) {
                // Which copy a reader sees depends on the reader: not worth guessing.
                return Some("a variable set twice");
            }
            let Some(name) = name.to_str() else {
                return Some("a variable name that is not UTF-8");
            };
            let upper = name.to_ascii_uppercase();
            if upper.starts_with('_') && upper.ends_with("_COMPLETE") {
                return Some("shell completion");
            }
            if upper.starts_with("PYTHON") {
                return Some("a PYTHON* variable changes the interpreter");
            }
            if upper.starts_with("WS_") {
                return Some("a legacy WS_* variable (the payload warns about it)");
            }
            // pydantic-settings matches `BH_*` names case-insensitively: a lower-case
            // spelling is a setting too, so only the exact allowed spellings pass.
            if upper.starts_with("BH_") && !ALLOWED_BH_VARS.contains(&name) {
                return Some("a BH_* variable the native ports do not implement");
            }
        }
        None
    }

    /// Whether Python's text I/O in this environment is UTF-8 (`CPython` 3.12 coerces the
    /// C and POSIX locales to UTF-8; `PYTHON*` variables were already refused). Only
    /// matters for bytes outside ASCII.
    pub(crate) fn utf8_locale(&self) -> bool {
        let locale = ["LC_ALL", "LC_CTYPE", "LANG"]
            .iter()
            .find_map(|name| self.get(name).filter(|v| !v.is_empty()));
        match locale.map(OsStr::to_str) {
            None => true,
            Some(None) => false,
            Some(Some(value)) => {
                // `language_territory.codeset@modifier`
                let lower = value.to_ascii_lowercase();
                let without_modifier = lower.split('@').next().unwrap_or_default();
                let codeset = without_modifier.rsplit_once('.').map(|(_, c)| c);
                lower == "c" || lower == "posix" || matches!(codeset, Some("utf-8" | "utf8"))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn allowed_variables_pass_and_everything_else_is_doubt() {
        let ok = Env::of(&[
            ("PATH", "/bin"),
            ("HOME", "/h"),
            ("BH_HOME", "/h/b"),
            ("BH_NATIVE", ""),
            ("GIT_WORKSPACE", "/w"),
            ("BH_DEV", "dev/x"),
            ("BH_BD_PASS_ENABLED", "1"),
            ("BH_DEBUG", "1"),
        ]);
        assert_eq!(ok.startup_doubt(), None);
        for (name, value) in [
            ("bh_debug", "1"),
            ("Bh_Dev", "dev/x"),
            ("bh_bd_pass_enabled", "1"),
            ("WS_DEV", "dev/x"),
            ("WS_DEBUG", "1"),
            ("WS_BD_PASS_ENABLED", "1"),
            ("BH_CREW", "dev/x"),
            ("BH_GIT_PASS_ENABLED", "0"),
            ("bh_home", "/x"),
            ("Bh_Config", "/x"),
            ("WS_HOME", "/x"),
            ("PYTHONWARNINGS", "default"),
            ("_BH_COMPLETE", "bash_source"),
            ("BH_HQ_AUTHORITY_MODE", "trusted"),
            ("BH_WORKTREES_ALLOW_TMPFS", "1"),
            ("BH_WORK__MAX_COMMITS", "7"),
        ] {
            let env = Env::of(&[("PATH", "/bin"), (name, value)]);
            assert!(env.startup_doubt().is_some(), "{name}");
        }
    }

    #[test]
    fn empty_values_read_as_unset_and_a_duplicate_is_doubt() {
        let env = Env::of(&[("BH_HOME", "/a"), ("BH_HQ", "")]);
        assert_eq!(env.text("BH_HOME").unwrap(), Some("/a"));
        assert_eq!(env.text("BH_HQ").unwrap(), None);
        assert_eq!(env.text("BH_CONFIG").unwrap(), None);
        assert_eq!(env.startup_doubt(), None);
        let twice = Env::of(&[("BH_HOME", "/a"), ("BH_HOME", "/b")]);
        assert!(twice.startup_doubt().is_some());
    }

    #[test]
    fn git_tracing_variables_are_seen() {
        for name in [
            "GIT_TRACE",
            "GIT_TRACE2_EVENT",
            "GIT_TRACE2_PERF",
            "GIT_TRACE_PACKET",
            "GIT_CONFIG_PARAMETERS",
            "GIT_CONFIG_COUNT",
        ] {
            assert!(Env::of(&[(name, "1")]).git_may_trace(), "{name}");
        }
        for name in ["GIT_PAGER", "GIT_CONFIG_GLOBAL", "GIT_WORKSPACE", "TRACE"] {
            assert!(!Env::of(&[(name, "1")]).git_may_trace(), "{name}");
        }
    }

    #[test]
    fn utf8_locales() {
        assert!(Env::of(&[]).utf8_locale());
        assert!(Env::of(&[("LANG", "C")]).utf8_locale());
        assert!(Env::of(&[("LANG", "C.UTF-8")]).utf8_locale());
        assert!(Env::of(&[("LANG", "en_US.utf8")]).utf8_locale());
        assert!(!Env::of(&[("LANG", "en_US.ISO-8859-1")]).utf8_locale());
        // LC_ALL wins over LANG.
        assert!(!Env::of(&[("LANG", "C.UTF-8"), ("LC_ALL", "de_DE")]).utf8_locale());
    }
}
