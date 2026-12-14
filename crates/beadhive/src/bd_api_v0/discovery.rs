//! Endpoint discovery: the per-hive endpoint record the host runtime publishes for its
//! one supervised loopback `bd serve`, read and verified the way the Python consumer
//! (`beadhive_beads_client.service.resolve`, via `beadhive.host_beads`) does.
//!
//! Every owner (`bh host beads start|run`, the host daemon) publishes the same token-free
//! record at `$BH_HOME/run/beads-serve/<sanitized hive key>/endpoint.json`; the bearer
//! token is in a `0600` file whose PATH the record carries. A consumer never spawns `bd
//! serve`: [`HiveService::open_session`] reads the record, checks the recorded process is
//! alive (and the same incarnation), checks the recorded identity, then negotiates a
//! [`Session`] with the live service. Anything short of that is
//! [`SessionError::ServiceUnavailable`], whose message names `bh host beads start --hive
//! <hive>`.
//!
//! The record must be bound to `127.0.0.1`: a record naming any other address is
//! unreadable, so discovery can only ever produce a loopback endpoint (and
//! [`Endpoint::new`] refuses plain HTTP anywhere else in any case).

use std::path::{Path, PathBuf};

use serde::Deserialize;
use serde_json::Value;

use crate::bd_api_v0::session::{
    Endpoint, ExpectedContext, Session, SessionError, DEFAULT_READ_TIMEOUT, DEFAULT_WRITE_TIMEOUT,
};

/// The endpoint record schema this reader understands.
pub const RECORD_SCHEMA: i64 = 1;

/// The only address a record may name.
pub const LOOPBACK: &str = "127.0.0.1";

/// The record's file name inside a hive's service directory.
pub const RECORD_FILE: &str = "endpoint.json";

/// The command that starts a hive's service, as every refusal names it.
#[must_use]
pub fn start_command(hive: &str) -> String {
    format!("bh host beads start --hive {hive}")
}

/// Where every per-hive service directory lives: `<home>/run/beads-serve` (`home` is
/// `$BH_HOME`, else `~/.beadhive`).
#[must_use]
pub fn runtime_root(home: &Path) -> PathBuf {
    home.join("run").join("beads-serve")
}

/// The Python `registry.sanitize`: lower-case, every character outside `[a-z0-9-]`
/// becomes `-`, runs of `-` collapse, and leading or trailing `-` go.
#[must_use]
pub fn sanitize(key: &str) -> String {
    let mut out = String::with_capacity(key.len());
    for c in key.to_lowercase().chars() {
        let c = if c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-' {
            c
        } else {
            '-'
        };
        if !(c == '-' && out.ends_with('-')) {
            out.push(c);
        }
    }
    out.trim_matches('-').to_owned()
}

/// A hive's service directory: `<home>/run/beads-serve/<sanitize(hive key)>`.
#[must_use]
pub fn service_dir(home: &Path, hive_key: &str) -> PathBuf {
    runtime_root(home).join(sanitize(hive_key))
}

/// Where a hive's service slot stands (the Python `ServiceState`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ServiceState {
    /// No endpoint record is published.
    Absent,
    /// The record is unreadable, marked stale, or its process is gone.
    Stale,
    /// The record or the live service belongs to another workspace, or speaks another
    /// contract.
    Mismatch,
    /// The process is alive but not answering the negotiation (or its token file is
    /// unusable).
    Unready,
    /// Verified.
    Running,
}

impl ServiceState {
    /// The Python spelling.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Absent => "absent",
            Self::Stale => "stale",
            Self::Mismatch => "mismatch",
            Self::Unready => "unready",
            Self::Running => "running",
        }
    }
}

impl std::fmt::Display for ServiceState {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.as_str())
    }
}

fn default_state() -> String {
    "running".to_owned()
}

/// The published, token-free description of one running service (the Python
/// `EndpointRecord`).
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct EndpointRecord {
    /// Always [`RECORD_SCHEMA`].
    pub schema: i64,
    /// The hive key the service is bound to.
    pub workspace: String,
    /// Always [`LOOPBACK`].
    pub address: String,
    /// The TCP port, `1..=65535`.
    pub port: u16,
    /// The bearer token file's path (never the token).
    pub token_file: String,
    /// The store's `project_id`.
    pub project_id: String,
    /// The server database.
    pub database: String,
    /// The hive's main clone.
    pub repo_root: String,
    /// The `bd` the service runs.
    pub bd_executable: String,
    /// Its `bd --version`.
    pub bd_version: String,
    /// The `bd serve` pid.
    pub pid: i64,
    /// The pid's start token, the PID-reuse fence ([`process_start_token`]).
    pub process_start: String,
    /// `none`, `foreground` or `host-daemon`.
    pub supervisor: String,
    /// The supervisor's pid, when there is one.
    pub supervisor_pid: Option<i64>,
    /// When the service started.
    pub started_at: String,
    /// `running` or `stale`.
    #[serde(default = "default_state")]
    pub state: String,
    /// Why it is stale.
    #[serde(default)]
    pub stale_reason: String,
}

impl EndpointRecord {
    /// The service's base URL, `http://127.0.0.1:<port>`.
    #[must_use]
    pub fn url(&self) -> String {
        format!("http://{}:{}", self.address, self.port)
    }

    /// Parse and validate a record document.
    ///
    /// # Errors
    ///
    /// Why the document is not a usable record: not JSON, another schema, a missing
    /// member, not bound to loopback, port 0.
    pub fn parse(text: &str) -> Result<Self, String> {
        let value: Value = serde_json::from_str(text).map_err(|error| error.to_string())?;
        if !value.is_object() {
            return Err("endpoint record root is not an object".to_owned());
        }
        if value.get("schema").and_then(Value::as_i64) != Some(RECORD_SCHEMA) {
            return Err(format!(
                "unsupported endpoint record schema {}",
                value
                    .get("schema")
                    .map_or_else(|| "None".to_owned(), Value::to_string)
            ));
        }
        let record: Self = serde_json::from_value(value).map_err(|error| error.to_string())?;
        if record.address != LOOPBACK {
            return Err("endpoint record is not bound to loopback".to_owned());
        }
        if record.port == 0 {
            return Err("endpoint record port is out of range".to_owned());
        }
        Ok(record)
    }

    /// The record in `service_dir`: `Ok(None)` when none is published.
    ///
    /// # Errors
    ///
    /// Why a present record is unreadable.
    pub fn load(service_dir: &Path) -> Result<Option<Self>, String> {
        match std::fs::read_to_string(service_dir.join(RECORD_FILE)) {
            Ok(text) => Self::parse(&text).map(Some),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(error) => Err(error.to_string()),
        }
    }
}

/// The Linux PID-reuse fence for `pid`: `linux:<starttime>` from `/proc/<pid>/stat`, the
/// value the Python `process_start_token` records on Linux, or `unavailable` where there
/// is no `/proc` entry to read. (On macOS Python records `ps:<lstart>`; this module
/// spawns nothing but `bd` and `git`, so it does not compute that form: see
/// [`process_alive`].)
#[must_use]
pub fn process_start_token(pid: i64) -> String {
    std::fs::read_to_string(format!("/proc/{pid}/stat"))
        .ok()
        .and_then(|raw| {
            stat_fields(&raw)
                .and_then(|mut fields| fields.nth(19))
                .map(str::to_owned)
        })
        .map_or_else(
            || "unavailable".to_owned(),
            |field| format!("linux:{field}"),
        )
}

/// The `/proc/<pid>/stat` fields after the command name: the state is the first.
fn stat_fields(raw: &str) -> Option<std::str::SplitWhitespace<'_>> {
    let close = raw.rfind(')')?;
    raw.get(close + 1..).map(str::split_whitespace)
}

/// Whether a process exists for `pid` (`kill(pid, 0)`: a permission refusal still means
/// it exists). Off Unix nothing can be asked, so a positive pid counts as existing and
/// the negotiation that follows decides.
fn process_exists(pid: i64) -> bool {
    #[cfg(unix)]
    {
        let Some(pid) = i32::try_from(pid)
            .ok()
            .and_then(rustix::process::Pid::from_raw)
        else {
            return false;
        };
        !matches!(
            rustix::process::test_kill_process(pid),
            Err(rustix::io::Errno::SRCH)
        )
    }
    #[cfg(not(unix))]
    {
        pid > 0
    }
}

/// Whether `pid` is a live, non-zombie process of the recorded incarnation (the Python
/// `process_alive`). A `linux:` `start_token` is compared with [`process_start_token`];
/// any other recorded form (`ps:` from macOS, `unavailable`, empty) cannot be recomputed
/// here and is not compared: the negotiation after this check still proves the service's
/// identity.
#[must_use]
pub fn process_alive(pid: i64, start_token: &str) -> bool {
    if pid <= 0 || !process_exists(pid) {
        return false;
    }
    if let Ok(raw) = std::fs::read_to_string(format!("/proc/{pid}/stat")) {
        if stat_fields(&raw).and_then(|mut fields| fields.next()) == Some("Z") {
            return false;
        }
    }
    !start_token.starts_with("linux:") || process_start_token(pid) == start_token
}

/// One hive's Beads service: its identity and where its record is published (the consumer
/// half of the Python `ServiceSpec`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HiveService {
    /// The hive key (`<group>/<org>/<repo>`) the service is bound to.
    pub workspace: String,
    /// The hive's main clone, as the registry names it (compared as a string with the
    /// record's `repo_root`).
    pub repo_root: PathBuf,
    /// The store's `project_id`.
    pub project_id: String,
    /// The server database name.
    pub database: String,
    /// The directory the record is published in ([`service_dir`]).
    pub service_dir: PathBuf,
    /// The command a refusal names ([`start_command`]).
    pub start_command: String,
    /// The session's read (and probe) deadline.
    pub read_timeout: std::time::Duration,
    /// The session's write deadline.
    pub write_timeout: std::time::Duration,
}

impl HiveService {
    /// The service of hive `hive_key` whose main clone is `main`, under `home`
    /// (`$BH_HOME`), with the identity read from `<main>/.beads/metadata.json` the
    /// way `beadhive.store_locator` reads it: the store mode must be recorded and not
    /// embedded, `project_id` as recorded (or empty), and the database
    /// `dolt_server_database`, else `dolt_database`, else the clone's directory name.
    ///
    /// # Errors
    ///
    /// [`SessionError::HiveNotServable`] when no store mode is recorded or the hive uses
    /// embedded Dolt (bd serves its HTTP API only from a Dolt SQL server).
    pub fn for_hive(home: &Path, hive_key: &str, main: &Path) -> Result<Self, SessionError> {
        let metadata: Value = std::fs::read_to_string(main.join(".beads").join("metadata.json"))
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .filter(Value::is_object)
            .unwrap_or_else(|| Value::Object(serde_json::Map::new()));
        let text = |key: &str| {
            metadata
                .get(key)
                .and_then(Value::as_str)
                .filter(|value| !value.is_empty())
                .map(str::to_owned)
        };
        match text("dolt_mode").as_deref() {
            None => {
                return Err(SessionError::HiveNotServable(format!(
                    "{} has no recorded Beads store mode",
                    main.display()
                )))
            }
            Some("embedded") => {
                return Err(SessionError::HiveNotServable(format!(
                    "{hive_key} uses embedded Dolt; the Beads API service needs a Dolt SQL server \
                     — migrate the hive to server mode first"
                )))
            }
            Some(_) => {}
        }
        let database = text("dolt_server_database")
            .or_else(|| text("dolt_database"))
            .or_else(|| {
                main.file_name()
                    .map(|name| name.to_string_lossy().into_owned())
            })
            .unwrap_or_default();
        Ok(Self {
            workspace: hive_key.to_owned(),
            repo_root: main.to_path_buf(),
            project_id: text("project_id").unwrap_or_default(),
            database,
            service_dir: service_dir(home, hive_key),
            start_command: start_command(hive_key),
            read_timeout: DEFAULT_READ_TIMEOUT,
            write_timeout: DEFAULT_WRITE_TIMEOUT,
        })
    }

    /// What a session against this service must find, requiring `capabilities` (none
    /// named: the base set).
    #[must_use]
    pub fn expected<I, S>(&self, capabilities: I) -> ExpectedContext
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        ExpectedContext::new(&self.project_id, &self.database).requiring(capabilities)
    }

    fn identity_mismatch(&self, record: &EndpointRecord) -> Option<String> {
        let repo_root = self.repo_root.to_string_lossy();
        let fields = [
            ("workspace", &record.workspace, self.workspace.as_str()),
            ("project id", &record.project_id, self.project_id.as_str()),
            ("database", &record.database, self.database.as_str()),
            ("repository", &record.repo_root, &*repo_root),
        ];
        let mismatch = fields
            .into_iter()
            .find(|(_, recorded, expected)| recorded.as_str() != *expected)
            .map(|(label, recorded, expected)| {
                format!("recorded {label} {recorded:?} differs from this hive's {expected:?}")
            });
        mismatch
    }

    /// Classify the slot and, when it is running, the negotiated session.
    async fn verify(&self, expected: &ExpectedContext) -> Result<Session, (ServiceState, String)> {
        let record = match EndpointRecord::load(&self.service_dir) {
            Ok(Some(record)) => record,
            Ok(None) => {
                return Err((
                    ServiceState::Absent,
                    "no endpoint record is published".to_owned(),
                ))
            }
            Err(why) => {
                return Err((
                    ServiceState::Stale,
                    format!("unreadable endpoint record ({why})"),
                ))
            }
        };
        if record.state == "stale" {
            let reason = if record.stale_reason.is_empty() {
                "record is marked stale".to_owned()
            } else {
                record.stale_reason.clone()
            };
            return Err((ServiceState::Stale, reason));
        }
        if !process_alive(record.pid, &record.process_start) {
            return Err((
                ServiceState::Stale,
                format!("recorded bd serve pid {} is gone", record.pid),
            ));
        }
        if let Some(mismatch) = self.identity_mismatch(&record) {
            return Err((ServiceState::Mismatch, mismatch));
        }
        let endpoint = Endpoint::with_token_file(record.url(), Path::new(&record.token_file))
            .map_err(|error| {
                (
                    ServiceState::Unready,
                    format!("token file unusable: {error}"),
                )
            })?
            .with_timeouts(self.read_timeout, self.write_timeout);
        Session::open(endpoint, expected).await.map_err(|error| {
            let state = if matches!(error, SessionError::ServiceNotReady(_)) {
                ServiceState::Unready
            } else {
                ServiceState::Mismatch
            };
            (state, error.to_string())
        })
    }

    /// A negotiated session with this hive's running service, requiring `capabilities`
    /// (none named: the base set). Never spawns `bd serve`.
    ///
    /// # Errors
    ///
    /// [`SessionError::ServiceUnavailable`] when the record is absent or stale, the
    /// process is gone, the record or the live service belongs to another workspace
    /// or contract, or the service does not answer. Its `state` says which; its
    /// message names the start command.
    pub async fn open_session<I, S>(&self, capabilities: I) -> Result<Session, SessionError>
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        let expected = self.expected(capabilities);
        self.verify(&expected)
            .await
            .map_err(|(state, detail)| SessionError::ServiceUnavailable {
                state,
                detail: format!(
                    "no verified bd serve for {} ({state}: {detail})",
                    self.workspace
                ),
                start_command: self.start_command.clone(),
            })
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn sanitize_matches_the_registry() {
        assert_eq!(
            sanitize("github/beadhive/beadhive"),
            "github-beadhive-beadhive"
        );
        assert_eq!(
            sanitize("GitHub//Org_X/Repo.Name"),
            "github-org-x-repo-name"
        );
        assert_eq!(sanitize("--a--b--"), "a-b");
        assert_eq!(sanitize("///"), "");
    }

    #[test]
    fn this_process_is_alive_and_its_incarnation_matches() {
        let pid = i64::from(std::process::id());
        let token = process_start_token(pid);
        assert!(process_alive(pid, ""));
        assert!(process_alive(pid, &token));
        if token != "unavailable" {
            assert!(!process_alive(pid, "linux:0"));
        }
        assert!(!process_alive(0, ""));
        assert!(!process_alive(-1, ""));
    }
}
