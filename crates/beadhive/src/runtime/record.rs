//! The four JSON documents of the host runtime contract (docs/HOST-RUNTIME.md): the
//! switch record (`switch.json`), the release seal (`releases/<v>/.bh-release`), the
//! runtime settings (`runtime.json`) and the launcher's start history
//! (`start-history.json`). Each reader checks what the schema under
//! `docs/schemas/host-runtime/` checks, and its tests load that directory's examples.
//!
//! - A switch record that does not parse, is not an object, has a `format` this reader
//!   does not know, or breaks the schema is **unreadable**, and unreadable fails closed.
//! - A seal that fails the same way makes its release **unsealed**.
//! - A bad `runtime.json` never blocks anything: a bad key falls back to its default, a
//!   bad file to every default, each with a warning naming it.
//! - A bad start history never blocks anything either: it reads as empty (no burst) and
//!   the launcher rewrites it.

use serde_json::{Map, Value};

use super::version::is_version;

/// The one record format this reader and writer know.
pub const FORMAT: u64 = 1;

/// The four switch states.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum State {
    /// Switched; the gate is running.
    Pending,
    /// Inconclusive past `gate_s`, or a refused rollback.
    Held,
    /// Done; `previous` is `from`.
    Confirmed,
    /// `current` is `from` again.
    RolledBack,
}

impl State {
    /// The state's spelling in `switch.json`.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Pending => "pending",
            Self::Held => "held",
            Self::Confirmed => "confirmed",
            Self::RolledBack => "rolled-back",
        }
    }

    /// Parses a state spelling.
    #[must_use]
    pub fn parse(text: &str) -> Option<Self> {
        [Self::Pending, Self::Held, Self::Confirmed, Self::RolledBack]
            .into_iter()
            .find(|s| s.as_str() == text)
    }

    /// `pending` and `held` are unconfirmed.
    #[must_use]
    pub const fn unconfirmed(self) -> bool {
        matches!(self, Self::Pending | Self::Held)
    }
}

impl std::fmt::Display for State {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Reasons the contract names (docs/HOST-RUNTIME.md, "Reasons").
pub mod reason {
    /// The switch never ran.
    pub const ABORTED: &str = "aborted";
    /// A rollback's flip landed but its record did not.
    pub const UNRECORDED_ROLLBACK: &str = "unrecorded-rollback";
    /// The gate stayed inconclusive past `gate_s`.
    pub const GATE_TIMEOUT: &str = "gate-timeout";
    /// The operator's own rollback.
    pub const OPERATOR_ROLLBACK: &str = "operator-rollback";
    /// The rollback-target check refused.
    pub const ROLLBACK_REFUSED: &str = "rollback-refused";
    /// `failures` reached `max_failures` by crashes or non-zero exits.
    pub const CRASH_LOOP: &str = "crash-loop";
    /// `failures` reached `max_failures` by ready timeouts or hangs.
    pub const STARTUP_HANG: &str = "startup-hang";
}

/// `attempt.ready`: the open attempt's daemon reached ready.
pub const READY: &str = "ready";
/// `attempt.ready`: the open attempt's daemon is up but could not load its config during
/// the switch (host runtime ADR Decision 5); its ready timeout is not counted.
pub const LOAD_INCONCLUSIVE: &str = "load-inconclusive";

/// The open attempt.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Attempt {
    /// Attempts opened; `0` means none.
    pub n: u64,
    /// `None`, `"ready"` or `"load-inconclusive"`.
    pub ready: Option<String>,
}

/// One `switch.json` record, format 1.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SwitchRecord {
    /// 32 lowercase hex digits; with `state`, the compare-and-set key.
    pub nonce: String,
    /// The release `current` named before the switch.
    pub from: String,
    /// The release the switch points `current` at.
    pub to: String,
    /// When the switch was recorded.
    pub started_at: String,
    /// The gate window, seconds.
    pub gate_s: u64,
    /// The open attempt.
    pub attempt: Attempt,
    /// Unplanned exits counted since the switch.
    pub failures: u64,
    /// The state.
    pub state: State,
    /// Why the state was entered.
    pub reason: Option<String>,
    /// When the switch entered `held` (only in `held`).
    pub held_since: Option<String>,
    /// Keys this reader does not know, kept as they were when the record is rewritten.
    pub unknown: Map<String, Value>,
}

/// What reading `switch.json` found.
// `Record` outgrew the other variants when the crate turned on serde_json's `preserve_order`
// (bh-j2yucg): `SwitchRecord::unknown` is an IndexMap now, not a BTreeMap. A record is read a
// handful of times per invocation, so the size costs nothing worth a `Box` at every match.
#[allow(clippy::large_enum_variant)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RecordRead {
    /// No `switch.json`: no switch is in flight.
    Absent,
    /// A `switch.json` this reader cannot trust; the text says why. Fails closed.
    Unreadable(String),
    /// A valid record.
    Record(SwitchRecord),
}

/// `^[0-9a-f]{32}$`, no whitespace.
#[must_use]
pub fn is_nonce(text: &str) -> bool {
    text.len() == 32
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// `^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$`, no whitespace.
#[must_use]
pub fn is_timestamp(text: &str) -> bool {
    let b = text.as_bytes();
    b.len() == 20
        && b.iter().enumerate().all(|(i, c)| match i {
            4 | 7 => *c == b'-',
            10 => *c == b'T',
            13 | 16 => *c == b':',
            19 => *c == b'Z',
            _ => c.is_ascii_digit(),
        })
}

/// `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`, no whitespace: a kebab-case reason.
#[must_use]
pub fn is_reason(text: &str) -> bool {
    let mut parts = text.split('-');
    let first_ok = parts.next().is_some_and(|first| {
        first.starts_with(|c: char| c.is_ascii_lowercase())
            && first
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
    });
    first_ok
        && parts.all(|p| {
            !p.is_empty()
                && p.bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
        })
}

/// A JSON number that is a whole, non-negative integer (JSON Schema's `integer` counts
/// `3.0`), as `u64`.
fn whole(value: &Value) -> Option<u64> {
    if let Some(n) = value.as_u64() {
        return Some(n);
    }
    let f = value.as_f64()?;
    // Whole and in range: the cast is exact for every value this accepts.
    #[allow(
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss,
        clippy::cast_precision_loss
    )]
    let n = (f.fract() == 0.0 && f >= 0.0 && f < u64::MAX as f64).then_some(f as u64);
    n
}

fn string<'a>(obj: &'a Map<String, Value>, key: &str) -> Result<&'a str, String> {
    obj.get(key)
        .ok_or_else(|| format!("`{key}` is missing"))?
        .as_str()
        .ok_or_else(|| format!("`{key}` is not a string"))
}

fn integer(obj: &Map<String, Value>, key: &str, min: u64) -> Result<u64, String> {
    let n = whole(obj.get(key).ok_or_else(|| format!("`{key}` is missing"))?)
        .ok_or_else(|| format!("`{key}` is not a non-negative integer"))?;
    if n < min {
        return Err(format!("`{key}` is below {min}"));
    }
    Ok(n)
}

/// `format` must be exactly 1.
fn format_one(obj: &Map<String, Value>) -> Result<(), String> {
    match obj.get("format").map(whole) {
        Some(Some(FORMAT)) => Ok(()),
        Some(_) => Err("`format` is not 1, a format this reader does not know".to_string()),
        None => Err("`format` is missing".to_string()),
    }
}

impl SwitchRecord {
    /// Parses and checks one record against `switch-v1.schema.json`.
    ///
    /// # Errors
    ///
    /// The reason the text is unreadable.
    pub fn parse(text: &str) -> Result<Self, String> {
        let value: Value =
            serde_json::from_str(text).map_err(|e| format!("does not parse as JSON: {e}"))?;
        let Value::Object(obj) = value else {
            return Err("is not a JSON object".to_string());
        };
        format_one(&obj)?;
        let nonce = string(&obj, "nonce")?;
        if !is_nonce(nonce) {
            return Err("`nonce` is not 32 lowercase hex digits".to_string());
        }
        let (from, to) = (string(&obj, "from")?, string(&obj, "to")?);
        for (key, v) in [("from", from), ("to", to)] {
            if !is_version(v) {
                return Err(format!("`{key}` is not a release version"));
            }
        }
        let started_at = string(&obj, "started_at")?;
        if !is_timestamp(started_at) {
            return Err("`started_at` is not an RFC 3339 UTC timestamp".to_string());
        }
        let gate_s = integer(&obj, "gate_s", 1)?;
        let failures = integer(&obj, "failures", 0)?;
        let Some(Value::Object(attempt)) = obj.get("attempt") else {
            return Err("`attempt` is missing or not an object".to_string());
        };
        let n = integer(attempt, "n", 0).map_err(|e| format!("attempt: {e}"))?;
        let ready = match attempt.get("ready") {
            Some(Value::Null) => None,
            Some(Value::String(s)) if s == READY || s == LOAD_INCONCLUSIVE => Some(s.clone()),
            Some(_) => return Err("`attempt.ready` is not null, ready or load-inconclusive".into()),
            None => return Err("`attempt.ready` is missing".to_string()),
        };
        let state = State::parse(string(&obj, "state")?)
            .ok_or_else(|| "`state` is not a known state".to_string())?;
        let reason = match obj.get("reason") {
            Some(Value::Null) => None,
            Some(Value::String(s)) if is_reason(s) => Some(s.clone()),
            Some(_) => return Err("`reason` is not null or a kebab-case reason".to_string()),
            None => return Err("`reason` is missing".to_string()),
        };
        let held_since = match obj.get("held_since") {
            None => None,
            Some(Value::String(s)) if is_timestamp(s) => Some(s.clone()),
            Some(_) => return Err("`held_since` is not an RFC 3339 UTC timestamp".to_string()),
        };
        let record = Self {
            nonce: nonce.to_string(),
            from: from.to_string(),
            to: to.to_string(),
            started_at: started_at.to_string(),
            gate_s,
            attempt: Attempt { n, ready },
            failures,
            state,
            reason,
            held_since,
            unknown: obj
                .iter()
                .filter(|(k, _)| !KNOWN_KEYS.contains(&k.as_str()))
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect(),
        };
        record.check_pairings()?;
        Ok(record)
    }

    /// The schema's state and reason pairings.
    ///
    /// # Errors
    ///
    /// The pairing the record breaks.
    pub fn check_pairings(&self) -> Result<(), String> {
        let reason = self.reason.as_deref();
        match self.state {
            State::Pending | State::Confirmed if reason.is_some() => {
                return Err(format!("`{}` carries a reason", self.state));
            }
            State::RolledBack if reason.is_none() => {
                return Err("`rolled-back` has no reason".to_string());
            }
            State::Held
                if !matches!(
                    reason,
                    Some(reason::GATE_TIMEOUT | reason::ROLLBACK_REFUSED)
                ) =>
            {
                return Err("`held` needs reason gate-timeout or rollback-refused".to_string());
            }
            _ => {}
        }
        match (self.state, &self.held_since) {
            (State::Held, None) => return Err("`held` has no `held_since`".to_string()),
            (State::Held, Some(_)) | (_, None) => {}
            (_, Some(_)) => return Err("`held_since` outside `held`".to_string()),
        }
        match reason {
            Some(reason::GATE_TIMEOUT | reason::ROLLBACK_REFUSED) if self.state != State::Held => {
                Err("a held reason outside `held`".to_string())
            }
            Some(
                reason::ABORTED
                | reason::UNRECORDED_ROLLBACK
                | reason::CRASH_LOOP
                | reason::STARTUP_HANG
                | reason::OPERATOR_ROLLBACK,
            ) if self.state != State::RolledBack => {
                Err("a rollback reason outside `rolled-back`".to_string())
            }
            Some(reason::ABORTED) if self.attempt.n != 0 => {
                Err("`aborted` with an attempt opened".to_string())
            }
            Some(reason::UNRECORDED_ROLLBACK) if self.attempt.n == 0 => {
                Err("`unrecorded-rollback` with no attempt opened".to_string())
            }
            _ => Ok(()),
        }
    }

    /// The record as `switch.json` text.
    #[must_use]
    pub fn to_json(&self) -> String {
        let mut obj = self.unknown.clone();
        obj.insert("format".into(), Value::from(FORMAT));
        obj.insert("nonce".into(), Value::from(self.nonce.clone()));
        obj.insert("from".into(), Value::from(self.from.clone()));
        obj.insert("to".into(), Value::from(self.to.clone()));
        obj.insert("started_at".into(), Value::from(self.started_at.clone()));
        obj.insert("gate_s".into(), Value::from(self.gate_s));
        let mut attempt = Map::new();
        attempt.insert("n".into(), Value::from(self.attempt.n));
        attempt.insert(
            "ready".into(),
            self.attempt.ready.clone().map_or(Value::Null, Value::from),
        );
        obj.insert("attempt".into(), Value::Object(attempt));
        obj.insert("failures".into(), Value::from(self.failures));
        obj.insert("state".into(), Value::from(self.state.as_str()));
        obj.insert(
            "reason".into(),
            self.reason.clone().map_or(Value::Null, Value::from),
        );
        if let Some(since) = &self.held_since {
            obj.insert("held_since".into(), Value::from(since.clone()));
        }
        Value::Object(obj).to_string()
    }
}

const KNOWN_KEYS: [&str; 11] = [
    "format",
    "nonce",
    "from",
    "to",
    "started_at",
    "gate_s",
    "attempt",
    "failures",
    "state",
    "reason",
    "held_since",
];

/// Reads `switch.json` text (`None`: the file is absent).
#[must_use]
pub fn read_record(text: Option<&str>) -> RecordRead {
    match text {
        None => RecordRead::Absent,
        Some(text) => match SwitchRecord::parse(text) {
            Ok(record) => RecordRead::Record(record),
            Err(why) => RecordRead::Unreadable(why),
        },
    }
}

/// The parts of a seal the pointer primitive acts on.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Seal {
    /// The release version; equals the directory's name.
    pub version: String,
    /// True only when staging verified the artifact against its per-artifact catalog row.
    pub artifact_verified: bool,
    /// True when a non-frame host adopted with `--allow-unverified-launcher`.
    pub allow_unverified_launcher: bool,
}

impl Seal {
    /// Parses a seal and checks it against `release-seal-v1.schema.json`, and that its
    /// `version` is `dir_version` (the `<v>` of its directory).
    ///
    /// # Errors
    ///
    /// Why the release counts as unsealed.
    pub fn parse(text: &str, dir_version: &str) -> Result<Self, String> {
        let value: Value =
            serde_json::from_str(text).map_err(|e| format!("does not parse as JSON: {e}"))?;
        let Value::Object(obj) = value else {
            return Err("is not a JSON object".to_string());
        };
        format_one(&obj)?;
        let version = string(&obj, "version")?;
        if !is_version(version) {
            return Err("`version` is not a release version".to_string());
        }
        if version != dir_version {
            return Err(format!(
                "`version` {version} is not the directory's {dir_version}"
            ));
        }
        for key in ["wire_release", "target"] {
            if string(&obj, key)?.is_empty() {
                return Err(format!("`{key}` is empty"));
            }
        }
        for key in ["measured_digest", "artifact_sha256"] {
            let digest = string(&obj, key)?;
            let ok = digest.len() == 64
                && digest
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
            if !ok {
                return Err(format!("`{key}` is not 64 lowercase hex digits"));
            }
        }
        let artifact_verified = obj
            .get("artifact_verified")
            .and_then(Value::as_bool)
            .ok_or_else(|| "`artifact_verified` is missing or not a boolean".to_string())?;
        let allow_unverified_launcher = match obj.get("allow_unverified_launcher") {
            None => false,
            Some(Value::Bool(b)) => *b,
            Some(_) => return Err("`allow_unverified_launcher` is not a boolean".to_string()),
        };
        let Some(Value::Array(extras)) = obj.get("extras") else {
            return Err("`extras` is missing or not an array".to_string());
        };
        let mut seen = std::collections::BTreeSet::new();
        for extra in extras {
            match extra.as_str() {
                Some(e) if !e.is_empty() && seen.insert(e) => {}
                _ => return Err("`extras` holds a non-string, empty or repeated item".into()),
            }
        }
        match obj.get("catalog_row") {
            Some(Value::Null | Value::Object(_)) => {}
            _ => return Err("`catalog_row` is missing or not null or an object".to_string()),
        }
        if !is_timestamp(string(&obj, "sealed_at")?) {
            return Err("`sealed_at` is not an RFC 3339 UTC timestamp".to_string());
        }
        Ok(Self {
            version: version.to_string(),
            artifact_verified,
            allow_unverified_launcher,
        })
    }

    /// The launcher rule: `artifact_verified`, or `allow_unverified_launcher` on a
    /// non-frame host.
    #[must_use]
    pub const fn admits_launcher(&self, frame: bool) -> bool {
        self.artifact_verified || (self.allow_unverified_launcher && !frame)
    }
}

/// `runtime.json`, read leniently: every value that is absent or bad is its default.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RuntimeSettings {
    /// Newest releases prune keeps, besides the protected ones.
    pub keep: u64,
    /// The gate window, copied into a new switch record.
    pub gate_s: u64,
    /// Seconds an attempt has to report ready.
    pub ready_timeout_s: u64,
    /// Unplanned exits before the launcher rolls back.
    pub max_failures: u64,
    /// Seconds `held` may last before an alert.
    pub held_max: u64,
    /// Evidence loops inside the daemon.
    pub frame_evidence_in_process: bool,
    /// Pull and stage a rollout target.
    pub rollout_pull: bool,
    /// Frames the rollout loop takes out of service at a time.
    pub rollout_max_unavailable: u64,
    /// `launcher.poll_s`: seconds between the launcher's looks at its child, the record
    /// and the control record.
    pub launcher_poll_s: u64,
    /// `launcher.stop_grace_s`: seconds a hung child has between TERM and KILL.
    pub launcher_stop_grace_s: u64,
    /// `launcher.backoff_s`: the first backoff of the `rollback-refused` hold.
    pub launcher_backoff_s: u64,
    /// `launcher.backoff_max_s`: the longest backoff of the `rollback-refused` hold.
    pub launcher_backoff_max_s: u64,
    /// `launcher.burst_window_s`: outside a switch, a run of the daemon shorter than this
    /// is a quick exit.
    pub launcher_burst_window_s: u64,
    /// `launcher.burst_threshold`: quick exits in a row that make a crash loop.
    pub launcher_burst_threshold: u64,
    /// `launcher.burst_backoff_s`: the first backoff before an `exec` in a crash loop.
    pub launcher_burst_backoff_s: u64,
    /// `launcher.burst_backoff_max_s`: the longest one.
    pub launcher_burst_backoff_max_s: u64,
    /// One line per ignored value or file, naming it.
    pub warnings: Vec<String>,
}

impl Default for RuntimeSettings {
    fn default() -> Self {
        Self {
            keep: 3,
            gate_s: 600,
            ready_timeout_s: 120,
            max_failures: 3,
            held_max: 3600,
            frame_evidence_in_process: false,
            rollout_pull: false,
            rollout_max_unavailable: 1,
            launcher_poll_s: 1,
            launcher_stop_grace_s: 10,
            launcher_backoff_s: 2,
            launcher_backoff_max_s: 300,
            launcher_burst_window_s: 60,
            launcher_burst_threshold: 3,
            launcher_burst_backoff_s: 2,
            launcher_burst_backoff_max_s: 300,
            warnings: Vec::new(),
        }
    }
}

impl RuntimeSettings {
    /// Reads `runtime.json` text (`None`: absent). Never fails.
    #[must_use]
    pub fn parse(text: Option<&str>) -> Self {
        let mut settings = Self::default();
        let Some(text) = text.filter(|t| !t.trim().is_empty()) else {
            return settings;
        };
        let obj = match serde_json::from_str::<Value>(text) {
            Ok(Value::Object(obj)) => obj,
            Ok(_) => return settings.whole_file_ignored("is not a JSON object"),
            Err(e) => return settings.whole_file_ignored(&format!("does not parse as JSON: {e}")),
        };
        if obj.get("format").is_some_and(|f| whole(f) != Some(FORMAT)) {
            return settings.whole_file_ignored("has a `format` other than 1");
        }
        let mut warnings = Vec::new();
        let empty = Map::new();
        let section = |name: &str, warnings: &mut Vec<String>| match obj.get(name) {
            None => &empty,
            Some(Value::Object(inner)) => inner,
            Some(_) => {
                warnings.push(format!(
                    "runtime.json: `{name}` must be an object; using its defaults"
                ));
                &empty
            }
        };
        let evidence = section("frame_evidence", &mut warnings);
        let rollout = section("rollout", &mut warnings);
        settings.launcher_knobs(section("launcher", &mut warnings), &mut warnings);
        integer_knob(&obj, "keep", "keep", 0, &mut settings.keep, &mut warnings);
        integer_knob(
            &obj,
            "gate_s",
            "gate_s",
            1,
            &mut settings.gate_s,
            &mut warnings,
        );
        let ready = &mut settings.ready_timeout_s;
        integer_knob(
            &obj,
            "ready_timeout_s",
            "ready_timeout_s",
            1,
            ready,
            &mut warnings,
        );
        let max_failures = &mut settings.max_failures;
        integer_knob(
            &obj,
            "max_failures",
            "max_failures",
            1,
            max_failures,
            &mut warnings,
        );
        integer_knob(
            &obj,
            "held_max",
            "held_max",
            1,
            &mut settings.held_max,
            &mut warnings,
        );
        let in_process = &mut settings.frame_evidence_in_process;
        bool_knob(
            evidence,
            "in_process",
            "frame_evidence.in_process",
            in_process,
            &mut warnings,
        );
        bool_knob(
            rollout,
            "pull",
            "rollout.pull",
            &mut settings.rollout_pull,
            &mut warnings,
        );
        let max_unavailable = &mut settings.rollout_max_unavailable;
        let path = "rollout.max_unavailable";
        integer_knob(
            rollout,
            "max_unavailable",
            path,
            1,
            max_unavailable,
            &mut warnings,
        );
        settings.warnings = warnings;
        settings
    }

    /// The `launcher` section's knobs, each at least 1. The backoff and burst seconds are
    /// at most [`MAX_BACKOFF_S`] (a larger value falls back to its default, named); every
    /// use of every knob saturates besides, so no value can overflow a clock.
    fn launcher_knobs(&mut self, launcher: &Map<String, Value>, warnings: &mut Vec<String>) {
        for (key, slot) in [
            ("poll_s", &mut self.launcher_poll_s),
            ("stop_grace_s", &mut self.launcher_stop_grace_s),
            ("burst_threshold", &mut self.launcher_burst_threshold),
        ] {
            integer_knob(launcher, key, &format!("launcher.{key}"), 1, slot, warnings);
        }
        for (key, slot) in [
            ("backoff_s", &mut self.launcher_backoff_s),
            ("backoff_max_s", &mut self.launcher_backoff_max_s),
            ("burst_window_s", &mut self.launcher_burst_window_s),
            ("burst_backoff_s", &mut self.launcher_burst_backoff_s),
            (
                "burst_backoff_max_s",
                &mut self.launcher_burst_backoff_max_s,
            ),
        ] {
            bounded_knob(launcher, key, &format!("launcher.{key}"), slot, warnings);
        }
    }

    fn whole_file_ignored(mut self, why: &str) -> Self {
        self.warnings
            .push(format!("runtime.json {why}; every setting is its default"));
        self
    }
}

fn integer_knob(
    obj: &Map<String, Value>,
    key: &str,
    path: &str,
    min: u64,
    slot: &mut u64,
    warnings: &mut Vec<String>,
) {
    if let Some(value) = obj.get(key) {
        match whole(value) {
            Some(n) if n >= min => *slot = n,
            _ => warnings.push(format!(
                "runtime.json: `{path}` must be an integer of at least {min}; using the default {slot}"
            )),
        }
    }
}

/// The largest `launcher.backoff_s`, `launcher.backoff_max_s`, `launcher.burst_window_s`,
/// `launcher.burst_backoff_s` and `launcher.burst_backoff_max_s`: one day.
pub const MAX_BACKOFF_S: u64 = 86_400;

/// An integer knob from 1 to [`MAX_BACKOFF_S`].
fn bounded_knob(
    obj: &Map<String, Value>,
    key: &str,
    path: &str,
    slot: &mut u64,
    warnings: &mut Vec<String>,
) {
    if let Some(value) = obj.get(key) {
        match whole(value) {
            Some(n) if (1..=MAX_BACKOFF_S).contains(&n) => *slot = n,
            _ => warnings.push(format!(
                "runtime.json: `{path}` must be an integer from 1 to {MAX_BACKOFF_S}; using the default {slot}"
            )),
        }
    }
}

fn bool_knob(
    obj: &Map<String, Value>,
    key: &str,
    path: &str,
    slot: &mut bool,
    warnings: &mut Vec<String>,
) {
    if let Some(value) = obj.get(key) {
        match value.as_bool() {
            Some(b) => *slot = b,
            None => warnings.push(format!(
                "runtime.json: `{path}` must be a boolean; using the default {slot}"
            )),
        }
    }
}

/// The one start-history format this reader and writer know.
pub const START_HISTORY_FORMAT: u64 = 1;

/// `start-history.json`: the launcher's record of its last `exec` outside a switch and of
/// the quick exits in a row before it (docs/HOST-RUNTIME.md, "The start history"). Only
/// `bh-host-launch`'s start mode writes it. Times are wall-clock seconds since the epoch,
/// because they compare one launcher process with the next.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct StartHistory {
    /// The release the launcher ran (`current`'s), `None` when `current` named none.
    pub release: Option<String>,
    /// The switch record's nonce at that start, `None` without a readable record.
    pub nonce: Option<String>,
    /// When it last `exec`ed the daemon.
    pub last_exec_unix: u64,
    /// Runs in a row, ending with the one before that `exec`, shorter than
    /// `launcher.burst_window_s`.
    pub quick_exits: u64,
    /// While it waits before an `exec`, when the wait ends; `None` otherwise.
    pub backoff_until_unix: Option<u64>,
}

/// What reading `start-history.json` found.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum HistoryRead {
    /// No file: no `exec` recorded yet.
    Absent,
    /// A file this reader cannot use (the text says why); it reads as empty.
    Unreadable(String),
    /// A valid history.
    History(StartHistory),
}

impl HistoryRead {
    /// The history, when there is a usable one.
    #[must_use]
    pub const fn history(&self) -> Option<&StartHistory> {
        match self {
            Self::History(h) => Some(h),
            _ => None,
        }
    }
}

/// Reads `start-history.json` text (`None`: the file is absent).
#[must_use]
pub fn read_history(text: Option<&str>) -> HistoryRead {
    match text {
        None => HistoryRead::Absent,
        Some(text) => match StartHistory::parse(text) {
            Ok(h) => HistoryRead::History(h),
            Err(why) => HistoryRead::Unreadable(why),
        },
    }
}

fn nullable<'a>(
    obj: &'a Map<String, Value>,
    key: &str,
    ok: impl Fn(&str) -> bool,
    what: &str,
) -> Result<Option<&'a str>, String> {
    match obj.get(key) {
        None => Err(format!("`{key}` is missing")),
        Some(Value::Null) => Ok(None),
        Some(Value::String(s)) if ok(s) => Ok(Some(s)),
        Some(_) => Err(format!("`{key}` is not null or {what}")),
    }
}

impl StartHistory {
    /// Parses and checks one history against `start-history-v1.schema.json`. Unknown
    /// keys are ignored.
    ///
    /// # Errors
    ///
    /// Why the text is unusable.
    pub fn parse(text: &str) -> Result<Self, String> {
        let value: Value =
            serde_json::from_str(text).map_err(|e| format!("does not parse as JSON: {e}"))?;
        let Value::Object(obj) = value else {
            return Err("is not a JSON object".to_string());
        };
        match obj.get("format").map(whole) {
            Some(Some(START_HISTORY_FORMAT)) => {}
            Some(_) => return Err("`format` is not 1".to_string()),
            None => return Err("`format` is missing".to_string()),
        }
        let release = nullable(&obj, "release", is_version, "a release version")?;
        let nonce = nullable(&obj, "nonce", is_nonce, "a nonce")?;
        let backoff_until_unix = match obj.get("backoff_until_unix") {
            None => return Err("`backoff_until_unix` is missing".to_string()),
            Some(Value::Null) => None,
            Some(v) => {
                Some(whole(v).ok_or("`backoff_until_unix` is not null or a non-negative integer")?)
            }
        };
        Ok(Self {
            release: release.map(str::to_string),
            nonce: nonce.map(str::to_string),
            last_exec_unix: integer(&obj, "last_exec_unix", 0)?,
            quick_exits: integer(&obj, "quick_exits", 0)?,
            backoff_until_unix,
        })
    }

    /// The history as `start-history.json` text.
    #[must_use]
    pub fn to_json(&self) -> String {
        serde_json::json!({
            "format": START_HISTORY_FORMAT,
            "release": self.release,
            "nonce": self.nonce,
            "last_exec_unix": self.last_exec_unix,
            "quick_exits": self.quick_exits,
            "backoff_until_unix": self.backoff_until_unix,
        })
        .to_string()
    }

    /// True when this history is about `release` under the switch `nonce`: a new switch
    /// (another nonce) or another release starts a new history.
    #[must_use]
    pub fn same_run(&self, release: Option<&str>, nonce: Option<&str>) -> bool {
        self.release.as_deref() == release && self.nonce.as_deref() == nonce
    }
}

/// `min(first * 2^k, max)`, saturating: no value of the three can overflow.
#[must_use]
pub fn capped_backoff(first: u64, max: u64, k: u64) -> u64 {
    u32::try_from(k)
        .ok()
        .and_then(|k| 2_u64.checked_pow(k))
        .and_then(|factor| first.checked_mul(factor))
        .map_or(max, |d| d.min(max))
}

/// What one launcher start outside a switch decides from the start history.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct BurstStart {
    /// Quick exits in a row, ending with the run that just ended.
    pub quick_exits: u64,
    /// Seconds to wait before the `exec` (0 outside a crash loop).
    pub wait_s: u64,
}

impl BurstStart {
    /// The decision at wall time `now` for `release` under `nonce`, given the prior
    /// history. When that history records a wait (`backoff_until_unix`), the start that
    /// wrote it never `exec`ed: the count stays and the rest of the wait is resumed.
    /// Otherwise the run since its last `exec` was a quick exit when it lasted less than
    /// `launcher.burst_window_s` (a wall clock stepped back counts as no time); from
    /// `launcher.burst_threshold` quick exits on, the wait doubles from
    /// `launcher.burst_backoff_s` to `launcher.burst_backoff_max_s`.
    #[must_use]
    pub fn decide(
        prior: Option<&StartHistory>,
        release: Option<&str>,
        nonce: Option<&str>,
        now: u64,
        settings: &RuntimeSettings,
    ) -> Self {
        let threshold = settings.launcher_burst_threshold;
        let backoff = |quick_exits: u64| {
            if quick_exits >= threshold {
                capped_backoff(
                    settings.launcher_burst_backoff_s,
                    settings.launcher_burst_backoff_max_s,
                    quick_exits - threshold,
                )
            } else {
                0
            }
        };
        let prior = prior.filter(|h| h.same_run(release, nonce));
        if let Some((h, until)) = prior.and_then(|h| h.backoff_until_unix.map(|u| (h, u))) {
            // The last start was stopped or killed during its wait: no run happened since,
            // so nothing is counted and nothing resets; the rest of that wait is resumed
            // (never more than the wait itself, if the wall clock stepped back).
            return Self {
                quick_exits: h.quick_exits,
                wait_s: until.saturating_sub(now).min(backoff(h.quick_exits)),
            };
        }
        let quick_exits = prior
            .filter(|h| now.saturating_sub(h.last_exec_unix) < settings.launcher_burst_window_s)
            .map_or(0, |h| h.quick_exits.saturating_add(1));
        Self {
            quick_exits,
            wait_s: backoff(quick_exits),
        }
    }
}

/// True when `history` says the daemon of `release` under `nonce` is crash-looping at
/// wall time `now`: at least `launcher.burst_threshold` quick exits in a row, and the
/// launcher is waiting before an `exec` or the run since the last one is still shorter
/// than `launcher.burst_window_s`. A run that lasted past the window is not a loop any
/// more, and the next start resets the history.
#[must_use]
pub fn crash_looping(
    history: &StartHistory,
    release: Option<&str>,
    nonce: Option<&str>,
    now: u64,
    settings: &RuntimeSettings,
) -> bool {
    history.same_run(release, nonce)
        && history.quick_exits >= settings.launcher_burst_threshold
        && (history.backoff_until_unix.is_some_and(|until| now < until)
            || now.saturating_sub(history.last_exec_unix) < settings.launcher_burst_window_s)
}
