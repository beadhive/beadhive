//! One workspace-bound `/v0` session: endpoint rules, bearer auth, context negotiation,
//! capability checks and the error taxonomy, mirroring the Python `BeadsSession`
//! (`packages/beadhive-beads-client/src/beadhive_beads_client/session.py`).
//!
//! **Temporary, like `/v0` itself.** This is the policy the Python session applies around
//! its generated client, applied around this crate's generated [`Client`]; it adds no
//! operation wrappers and no domain types. A caller runs a generated builder through
//! [`Session::read`], [`Session::read_gated`] or [`Session::write`], which add the
//! capability check and turn the generated client's errors into a [`SessionError`].
//!
//! # Opening
//!
//! [`Session::open`] negotiates before any work read, in the Python order:
//!
//! 1. `GET /healthz` (a non-200 answer is [`SessionError::IncompatibleService`]);
//! 2. `GET /v0/beads/context`, decoded by hand so a pre-signal (bd 1.3.x) context, which
//!    has neither `wire_revision` nor `min_client_wire_revision`, still decodes; a
//!    context with only one of the two is refused;
//! 3. verification: `api_version` `v0`, `bd_version` `>=1.3.0,<2`, the expected
//!    `project_id` and `database` (and `repo_root` when expected), the server's wire
//!    floor, and every required capability ([`SessionError::CapabilityMissing`]);
//! 4. only then `GET /v0/beads/ready?limit=1`, the readiness read, with `Bd-Project-Id`
//!    set.
//!
//! Every request carries `Bd-Wire-Revision: 2` ([`CLIENT_WIRE_REVISION`]); every request
//! after the context carries `Bd-Project-Id`. There is no retry loop: a consumer never
//! spawns `bd serve` (the host runtime owns it), so a service that is not answering is
//! [`SessionError::ServiceNotReady`] at once.
//!
//! # Errors a caller routes
//!
//! - **The whole session is unusable** ([`SessionError::is_session_unavailable`]):
//!   `IncompatibleService`, `CapabilityMissing`, `WireRevisionUnsupported`,
//!   `ServiceNotReady`, plus discovery's `ServiceUnavailable` / `HiveNotServable`. These
//!   are what the Python `beads_routing.unavailable_errors()` names: the caller may
//!   select its `bd` CLI route for the whole command, before executing anything, when
//!   `work.beads.route` allows it ([`crate::route::Route::allows_cli_route`]).
//! - **One operation is not served here** ([`SessionError::CliCompatibilityRequired`]): a
//!   capability-gated (bd 1.4.0) operation on a server that does not advertise it, raised
//!   by [`Session::require_or_cli`] / [`Session::read_gated`] before anything is sent.
//!   The session is fine; the caller takes the CLI path for this one operation, under any
//!   route.
//! - **A write may have committed** ([`SessionError::IndeterminateWrite`]): reconcile by
//!   reading. Never replay the write through `bd`.
//!
//! # Post-1.3 defaulted inputs
//!
//! The pinned (1.4.0) spec added request inputs that carry a `default`; bd 1.3.x refuses
//! an input it does not know with `400 unknown_parameter`. The Python session omits each
//! one while it holds its default ([`POST_1_3_DEFAULTED_PARAMS`],
//! [`POST_1_3_DEFAULTED_MEMBERS`]).
//!
//! - **Query parameters:** the generated builders omit every parameter the caller does
//!   not set, which is the same request. Leave a listed parameter unset unless the
//!   post-1.3 behaviour is wanted (and the server is 1.4: [`Session::is_pre_signal`]).
//! - **Body members:** the generated body types always serialize a `#[serde(default)]`
//!   member, so a body type listed in [`POST_1_3_DEFAULTED_MEMBERS`] sent to bd 1.3.x is
//!   refused (`400`, nothing written: a [`SessionError::ServiceProblem`], never
//!   indeterminate). No native write exists yet; the first one must omit those members on
//!   a pre-signal server.

use std::collections::BTreeSet;
use std::future::Future;
use std::path::{Path, PathBuf};
use std::time::Duration;

use reqwest::header::{HeaderMap, HeaderName, HeaderValue, AUTHORIZATION};
use serde_json::Value;

use crate::{types, ByteStream, Client, Error, ResponseValue};

/// The `ContextResponse.wire_revision` the pinned (bd 1.4.0) spec, and so this generated
/// client, decodes. Sent on every request as `Bd-Wire-Revision`; a server whose
/// `min_client_wire_revision` is above it refuses us, and so do we.
pub const CLIENT_WIRE_REVISION: i64 = 2;

/// The revision a pre-signal server (bd 1.3.x: no `wire_revision` member at all) serves.
/// The spec retires `0` and `1` as sent values, so the inference never collides with a
/// real one.
pub const PRE_SIGNAL_WIRE_REVISION: i64 = 1;

/// The capabilities every session requires unless the caller names its own set: the
/// `project.enforce` behaviour plus the reads the readiness probe and the basic reads
/// use.
pub const BASE_CAPABILITIES: [&str; 4] =
    ["project.enforce", "issues.get", "issues.list", "ready.list"];

/// The oldest supported bd release (inclusive); any later `1.x.y` is supported.
pub const MIN_BD_VERSION: (u64, u64, u64) = (1, 3, 0);

/// The newest supported bd major version.
pub const MAX_BD_MAJOR: u64 = 1;

/// The read and probe deadline of an [`Endpoint`]: the Python
/// `RemoteEndpoint.timeout_seconds`.
pub const DEFAULT_READ_TIMEOUT: Duration = Duration::from_secs(10);

/// The write deadline of an [`Endpoint`]: the Python
/// `RemoteEndpoint.write_timeout_seconds`. Distinct from the read deadline: a large
/// `batchApply` legitimately outlives a probe.
pub const DEFAULT_WRITE_TIMEOUT: Duration = Duration::from_mins(1);

/// Query parameters the pinned spec added after bd 1.3.0 that carry a spec `default`, by
/// operation id. bd 1.3.x refuses each with `400 unknown_parameter`; leave them unset
/// (the generated builders then omit them). The Python session's
/// `_POST_1_3_DEFAULTED_PARAMS`.
pub const POST_1_3_DEFAULTED_PARAMS: &[(&str, &[&str])] = &[
    ("countIssues", &["include_ephemeral", "no_parent"]),
    ("listBlockingAnnotations", &["is_blocked"]),
    (
        "listIssues",
        &[
            "deferred",
            "empty_description",
            "no_assignee",
            "no_labels",
            "no_parent",
            "no_pinned",
            "overdue",
            "pinned",
        ],
    ),
];

/// Body members the pinned spec added after bd 1.3.0 that carry a spec `default`, by
/// schema. The generated types always serialize them, so bd 1.3.x refuses these bodies
/// (see the module docs). The Python session's `_POST_1_3_DEFAULTED_MEMBERS`.
pub const POST_1_3_DEFAULTED_MEMBERS: &[(&str, &[&str])] = &[
    ("AdvanceMoleculeRequest", &["auto_claim"]),
    ("ApplyUpdateItem", &["force_notes_overwrite"]),
    ("BatchCloseRequest", &["auto_close_molecule"]),
    ("CloseIssueRequest", &["auto_close_molecule"]),
    ("SweepRequest", &["protect_live_dependents", "retain_ids"]),
    (
        "UpdateIssueRequest",
        &["allow_template", "claim", "force_notes_overwrite"],
    ),
];

const WIRE_REVISION_HEADER: &str = "bd-wire-revision";
const PROJECT_ID_HEADER: &str = "bd-project-id";
const WIRE_REVISION_MEMBERS: [&str; 2] = ["wire_revision", "min_client_wire_revision"];
const WIRE_REVISION_UNSUPPORTED: &str = "wire_revision_unsupported";
/// The most of an error body read to decode a Problem; a refusal is a few hundred bytes.
const PROBLEM_BODY_LIMIT: usize = 1 << 20;

/// Every way a session, a discovery or a route read fails. See the module docs for which
/// variants a caller routes to the CLI.
#[derive(Debug)]
#[non_exhaustive]
pub enum SessionError {
    /// The endpoint itself is refused before anything is sent: plain HTTP off loopback,
    /// HTTPS with no token, an unusable token file, an unparseable URL (the Python
    /// `ValueError`).
    InvalidEndpoint(String),
    /// The service identity or wire contract differs from the pinned `/v0` contract: API
    /// or release version, project, database or repository, a malformed context, an
    /// undocumented HTTP status or body.
    IncompatibleService(String),
    /// The negotiated service does not advertise a capability the session requires.
    CapabilityMissing {
        /// The missing capability tokens, sorted.
        capabilities: Vec<String>,
    },
    /// The service no longer answers [`CLIENT_WIRE_REVISION`]: its context floor is above
    /// it, or it refused the `Bd-Wire-Revision` header. Never retryable.
    WireRevisionUnsupported {
        /// What was refused, with the server's floor and revision.
        message: String,
        /// The `wire_revision_unsupported` refusal, when the server sent one.
        problem: Option<Box<types::Problem>>,
    },
    /// The service did not answer the negotiation (connection refused, a timeout, a typed
    /// refusal such as `401`): waiting or restarting it may cure this, unlike a mismatch.
    ServiceNotReady(String),
    /// A capability-gated operation the negotiated server does not advertise (every bd
    /// 1.3.x lacks the 1.4.0 ones). Raised before any request. NOT a session failure:
    /// take the operation's CLI route for this one operation.
    CliCompatibilityRequired {
        /// The capability the operation needs.
        capability: String,
        /// The server's `bd_version`.
        bd_version: String,
    },
    /// A read exceeded its request deadline.
    SessionTimeout {
        /// The capability of the read that timed out.
        capability: String,
    },
    /// A read's transport failed after the session opened (not a timeout): the service
    /// went away mid-command. Reported, never replayed through the CLI.
    Transport(String),
    /// A write may have committed (its response was lost). Reconcile by reading; never
    /// replay it through the CLI.
    IndeterminateWrite {
        /// The capability of the write.
        capability: String,
    },
    /// A typed RFC 9457 refusal from the service.
    ServiceProblem(Box<types::Problem>),
    /// The generated builder refused the request before sending it (a missing or invalid
    /// input): a caller bug.
    InvalidRequest(String),
    /// Discovery: no verified `bd serve` for the hive. `state` is the Python
    /// `ServiceState` (`absent`, `stale`, `mismatch`, `unready`); the message names
    /// the start command.
    ServiceUnavailable {
        /// `absent`, `stale`, `mismatch` or `unready`.
        state: crate::discovery::ServiceState,
        /// Why, for the operator.
        detail: String,
        /// The command that starts the hive's service.
        start_command: String,
    },
    /// Discovery: the hive cannot be served over the API at all (no recorded store mode,
    /// or embedded Dolt).
    HiveNotServable(String),
    /// `work.beads.route` names none of `api`, `api+cli-fallback`, `cli`. Fails the
    /// command: never one of the errors that selects a CLI route.
    RouteConfigInvalid(String),
}

impl SessionError {
    /// Whether no capable session can be had: the errors the Python
    /// `beads_routing.unavailable_errors()` names (`IncompatibleService` and its
    /// subclasses, the service family, `SessionUnavailable`). Raised before any work
    /// operation, so the caller may select its CLI route for the whole command when
    /// the route allows it.
    #[must_use]
    pub fn is_session_unavailable(&self) -> bool {
        matches!(
            self,
            Self::IncompatibleService(_)
                | Self::CapabilityMissing { .. }
                | Self::WireRevisionUnsupported { .. }
                | Self::ServiceNotReady(_)
                | Self::ServiceUnavailable { .. }
                | Self::HiveNotServable(_)
        )
    }

    /// Whether this one operation takes its CLI route on this server
    /// ([`SessionError::CliCompatibilityRequired`]).
    #[must_use]
    pub fn is_cli_compatibility_required(&self) -> bool {
        matches!(self, Self::CliCompatibilityRequired { .. })
    }
}

impl std::fmt::Display for SessionError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::InvalidEndpoint(message)
            | Self::IncompatibleService(message)
            | Self::ServiceNotReady(message)
            | Self::Transport(message)
            | Self::InvalidRequest(message)
            | Self::HiveNotServable(message)
            | Self::RouteConfigInvalid(message)
            | Self::WireRevisionUnsupported { message, .. } => f.write_str(message),
            Self::CapabilityMissing { capabilities } => {
                write!(f, "Beads capability missing: {}", capabilities.join(", "))
            }
            Self::CliCompatibilityRequired {
                capability,
                bd_version,
            } => write!(
                f,
                "{capability}: Beads {bd_version} does not advertise {capability}; select the \
                 named CLI compatibility route"
            ),
            Self::SessionTimeout { capability } => write!(f, "Beads read timed out: {capability}"),
            Self::IndeterminateWrite { capability } => {
                write!(f, "Beads write outcome unknown: {capability}")
            }
            Self::ServiceProblem(problem) => write!(
                f,
                "Beads {} {} (request {})",
                problem.status, problem.code, problem.request_id
            ),
            Self::ServiceUnavailable {
                detail,
                start_command,
                ..
            } => {
                write!(f, "{detail}; start it with `{start_command}`")
            }
        }
    }
}

impl std::error::Error for SessionError {}

/// Whether `version` is `>=1.3.0,<2`. Only the numeric `major.minor.patch` core is
/// compared (a `-rc1` / `-dev` suffix is ignored); an unparseable version is unsupported.
#[must_use]
pub fn bd_version_supported(version: &str) -> bool {
    let core = version.strip_prefix('v').unwrap_or(version);
    let mut parts = core.splitn(3, '.');
    let (Some(major), Some(minor), Some(rest)) = (parts.next(), parts.next(), parts.next()) else {
        return false;
    };
    let digits = rest
        .find(|c: char| !c.is_ascii_digit())
        .unwrap_or(rest.len());
    let patch = rest.get(..digits).unwrap_or_default();
    let number = |s: &str| {
        if s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()) {
            None
        } else {
            s.parse::<u64>().ok()
        }
    };
    match (number(major), number(minor), number(patch)) {
        (Some(major), Some(minor), Some(patch)) => {
            (major, minor, patch) >= MIN_BD_VERSION && major <= MAX_BD_MAJOR
        }
        _ => false,
    }
}

/// The first non-blank line of a token file, trimmed (the Python `_read_token`).
///
/// # Errors
///
/// [`SessionError::InvalidEndpoint`] when the file cannot be read or holds no token. The
/// message names the path, never the token.
pub fn read_token(path: &Path) -> Result<String, SessionError> {
    let text = std::fs::read_to_string(path).map_err(|error| {
        SessionError::InvalidEndpoint(format!(
            "Beads token file {} unreadable: {error}",
            path.display()
        ))
    })?;
    text.lines()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .map(str::to_owned)
        .ok_or_else(|| {
            SessionError::InvalidEndpoint(format!(
                "Beads token file {} has no token",
                path.display()
            ))
        })
}

/// Where a session connects, with its bearer token and deadlines (the Python
/// `RemoteEndpoint`). Construction enforces the loopback-or-HTTPS rule: `https://` with a
/// token, or plain `http://127.0.0.1:<port>` (token optional). Nothing else, not even
/// `http://localhost`.
#[derive(Clone)]
pub struct Endpoint {
    url: String,
    token: Option<String>,
    read_timeout: Duration,
    write_timeout: Duration,
}

impl std::fmt::Debug for Endpoint {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Endpoint")
            .field("url", &self.url)
            .field("token", &self.token.as_ref().map(|_| "<redacted>"))
            .field("read_timeout", &self.read_timeout)
            .field("write_timeout", &self.write_timeout)
            .finish()
    }
}

impl Endpoint {
    /// An endpoint at `url` (scheme, host, port; no `/v0`) with the default deadlines.
    ///
    /// # Errors
    ///
    /// [`SessionError::InvalidEndpoint`] for plain HTTP to anything but `127.0.0.1`, or
    /// HTTPS with no token.
    pub fn new(url: impl Into<String>, token: Option<String>) -> Result<Self, SessionError> {
        let url = url.into();
        let loopback = url.starts_with("http://127.0.0.1:");
        if !url.starts_with("https://") && !loopback {
            return Err(SessionError::InvalidEndpoint(format!(
                "remote Beads endpoint requires HTTPS or explicit loopback, not {url}"
            )));
        }
        if token.is_none() && !loopback {
            return Err(SessionError::InvalidEndpoint(
                "remote Beads endpoint requires a bearer token".to_owned(),
            ));
        }
        Ok(Self {
            url,
            token,
            read_timeout: DEFAULT_READ_TIMEOUT,
            write_timeout: DEFAULT_WRITE_TIMEOUT,
        })
    }

    /// [`Endpoint::new`] with the token read from `token_file` ([`read_token`]).
    ///
    /// # Errors
    ///
    /// [`SessionError::InvalidEndpoint`] as [`Endpoint::new`] and [`read_token`].
    pub fn with_token_file(
        url: impl Into<String>,
        token_file: &Path,
    ) -> Result<Self, SessionError> {
        Self::new(url, Some(read_token(token_file)?))
    }

    /// The same endpoint with its read (and probe) deadline and its write deadline
    /// replaced.
    #[must_use]
    pub fn with_timeouts(mut self, read: Duration, write: Duration) -> Self {
        self.read_timeout = read;
        self.write_timeout = write;
        self
    }

    /// The base URL.
    #[must_use]
    pub fn url(&self) -> &str {
        &self.url
    }

    /// Whether requests carry a bearer token.
    #[must_use]
    pub fn has_token(&self) -> bool {
        self.token.is_some()
    }

    /// The read and probe deadline.
    #[must_use]
    pub fn read_timeout(&self) -> Duration {
        self.read_timeout
    }

    /// The write deadline.
    #[must_use]
    pub fn write_timeout(&self) -> Duration {
        self.write_timeout
    }

    fn headers(&self, project_id: Option<&str>) -> Result<HeaderMap, SessionError> {
        let mut headers = HeaderMap::new();
        headers.insert(
            HeaderName::from_static(WIRE_REVISION_HEADER),
            HeaderValue::from(CLIENT_WIRE_REVISION),
        );
        if let Some(token) = &self.token {
            let mut value = HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| {
                SessionError::InvalidEndpoint("Beads token is not a valid header value".to_owned())
            })?;
            value.set_sensitive(true);
            headers.insert(AUTHORIZATION, value);
        }
        if let Some(project_id) = project_id {
            let value = HeaderValue::from_str(project_id).map_err(|_| {
                SessionError::IncompatibleService(format!(
                    "Beads project id {project_id:?} is not a valid header value"
                ))
            })?;
            headers.insert(HeaderName::from_static(PROJECT_ID_HEADER), value);
        }
        Ok(headers)
    }

    fn http(
        &self,
        timeout: Duration,
        project_id: Option<&str>,
    ) -> Result<reqwest::Client, SessionError> {
        crate::http_client_builder()
            .default_headers(self.headers(project_id)?)
            .connect_timeout(timeout)
            .timeout(timeout)
            .build()
            .map_err(|error| {
                SessionError::InvalidEndpoint(format!("cannot build the HTTP client: {error}"))
            })
    }
}

/// What the session must find on the other end (the Python `ExpectedContext`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExpectedContext {
    /// The store's `project_id` (`.beads/metadata.json`).
    pub project_id: String,
    /// The server database name.
    pub database: String,
    /// Capabilities the session requires; a missing one is
    /// [`SessionError::CapabilityMissing`].
    pub required_capabilities: BTreeSet<String>,
    /// When set, the context's `repo_root` must equal it.
    pub repo_root: Option<PathBuf>,
}

impl ExpectedContext {
    /// Expect `project_id` and `database`, requiring [`BASE_CAPABILITIES`].
    #[must_use]
    pub fn new(project_id: impl Into<String>, database: impl Into<String>) -> Self {
        Self {
            project_id: project_id.into(),
            database: database.into(),
            required_capabilities: BASE_CAPABILITIES.iter().map(|c| (*c).to_owned()).collect(),
            repo_root: None,
        }
    }

    /// The same expectation requiring `capabilities` instead (an empty set keeps
    /// [`BASE_CAPABILITIES`], as the Python `ServiceSpec.expected` does).
    #[must_use]
    pub fn requiring<I, S>(mut self, capabilities: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        let named: BTreeSet<String> = capabilities.into_iter().map(Into::into).collect();
        if !named.is_empty() {
            self.required_capabilities = named;
        }
        self
    }
}

/// An open, negotiated session. It exists only once negotiation succeeded: there is no
/// half-open state to check for.
pub struct Session {
    endpoint: Endpoint,
    read: Client,
    write: Client,
    context: types::ContextResponse,
    server_wire_revision: Option<i64>,
}

impl std::fmt::Debug for Session {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Session")
            .field("endpoint", &self.endpoint)
            .field("project_id", &self.context.project_id)
            .field("bd_version", &self.context.bd_version)
            .field("wire_revision", &self.wire_revision())
            .finish_non_exhaustive()
    }
}

impl Session {
    /// Negotiate with `endpoint` and verify it against `expected` (see the module docs).
    ///
    /// # Errors
    ///
    /// [`SessionError::ServiceNotReady`] when the service does not answer or refuses the
    /// handshake; [`SessionError::IncompatibleService`] for an identity or contract
    /// mismatch; [`SessionError::WireRevisionUnsupported`];
    /// [`SessionError::CapabilityMissing`]; [`SessionError::InvalidEndpoint`] when
    /// the HTTP client cannot be built. Every one of them happens before the
    /// readiness read except a refusal of that read itself.
    pub async fn open(
        endpoint: Endpoint,
        expected: &ExpectedContext,
    ) -> Result<Self, SessionError> {
        let http = endpoint.http(endpoint.read_timeout, None)?;
        let handshake = Client::new_with_client(&endpoint.url, http.clone());
        match handshake.health().send().await {
            Ok(_) => {}
            Err(Error::CommunicationError(error)) => return Err(not_ready(&error)),
            Err(error) => {
                return Err(SessionError::IncompatibleService(format!(
                    "Beads health probe returned {}",
                    error
                        .status()
                        .map_or_else(|| error.to_string(), |s| s.as_u16().to_string())
                )))
            }
        }
        let (context, server_wire_revision) = fetch_context(&http, &endpoint.url).await?;
        verify_context(&context, server_wire_revision, expected)?;
        let project_id = Some(context.project_id.as_str());
        let read = Client::new_with_client(
            &endpoint.url,
            endpoint.http(endpoint.read_timeout, project_id)?,
        );
        let write = Client::new_with_client(
            &endpoint.url,
            endpoint.http(endpoint.write_timeout, project_id)?,
        );
        match read.list_ready_work().limit(1_u64).send().await {
            Ok(_) => {}
            Err(Error::CommunicationError(error)) => return Err(not_ready(&error)),
            Err(error) => {
                return Err(match decode_error(error).await {
                    SessionError::ServiceProblem(problem) => refused_handshake(problem),
                    other => other,
                })
            }
        }
        Ok(Self {
            endpoint,
            read,
            write,
            context,
            server_wire_revision,
        })
    }

    /// The endpoint the session is bound to.
    #[must_use]
    pub fn endpoint(&self) -> &Endpoint {
        &self.endpoint
    }

    /// The verified context.
    #[must_use]
    pub fn context(&self) -> &types::ContextResponse {
        &self.context
    }

    /// The server's own `wire_revision`, or `None` for a pre-signal (bd 1.3.x) server.
    #[must_use]
    pub fn server_wire_revision(&self) -> Option<i64> {
        self.server_wire_revision
    }

    /// The negotiated wire revision: the server's own, or [`PRE_SIGNAL_WIRE_REVISION`].
    #[must_use]
    pub fn wire_revision(&self) -> i64 {
        self.server_wire_revision
            .unwrap_or(PRE_SIGNAL_WIRE_REVISION)
    }

    /// Whether the server predates the wire-revision signal (bd 1.3.x).
    #[must_use]
    pub fn is_pre_signal(&self) -> bool {
        self.server_wire_revision.is_none()
    }

    /// Whether the server advertises `capability`.
    #[must_use]
    pub fn has_capability(&self, capability: &str) -> bool {
        self.context.capabilities.iter().any(|c| c == capability)
    }

    /// The generated client for reads, with the read deadline and both headers. Prefer
    /// [`Session::read`], which adds the capability check and the error mapping.
    #[must_use]
    pub fn client(&self) -> &Client {
        &self.read
    }

    /// Refuse an operation whose capability the server does not advertise.
    ///
    /// # Errors
    ///
    /// [`SessionError::CapabilityMissing`].
    pub fn require(&self, capability: &str) -> Result<(), SessionError> {
        if self.has_capability(capability) {
            Ok(())
        } else {
            Err(SessionError::CapabilityMissing {
                capabilities: vec![capability.to_owned()],
            })
        }
    }

    /// Refuse a capability-gated (bd 1.4.0+) operation before any request when the server
    /// does not advertise `capability`: the caller selects the operation's CLI route
    /// instead.
    ///
    /// # Errors
    ///
    /// [`SessionError::CliCompatibilityRequired`] (never `CapabilityMissing`).
    pub fn require_or_cli(&self, capability: &str) -> Result<(), SessionError> {
        if self.has_capability(capability) {
            Ok(())
        } else {
            Err(SessionError::CliCompatibilityRequired {
                capability: capability.to_owned(),
                bd_version: self.context.bd_version.clone(),
            })
        }
    }

    /// Run a read: check `capability`, send `call`'s request on the read client, map
    /// errors.
    ///
    /// ```ignore
    /// let issue = session.read("issues.get", |c| c.get_issue().id("bh-1").send()).await?;
    /// ```
    ///
    /// # Errors
    ///
    /// [`SessionError::CapabilityMissing`] before sending;
    /// [`SessionError::SessionTimeout`]; [`SessionError::Transport`];
    /// [`SessionError::ServiceProblem`]; [`SessionError::IncompatibleService`] for an
    /// undocumented status or body; [`SessionError::InvalidRequest`].
    pub async fn read<'a, T, F, Fut>(&'a self, capability: &str, call: F) -> Result<T, SessionError>
    where
        F: FnOnce(&'a Client) -> Fut,
        Fut: Future<Output = Result<ResponseValue<T>, Error<ByteStream>>>,
    {
        self.require(capability)?;
        match call(&self.read).await {
            Ok(value) => Ok(value.into_inner()),
            Err(Error::CommunicationError(error) | Error::ResponseBodyError(error)) => {
                Err(if error.is_timeout() {
                    SessionError::SessionTimeout {
                        capability: capability.to_owned(),
                    }
                } else if error.is_builder() {
                    SessionError::InvalidRequest(error.to_string())
                } else {
                    SessionError::Transport(format!("Beads read failed: {capability}: {error}"))
                })
            }
            Err(error) => Err(decode_error(error).await),
        }
    }

    /// [`Session::require_or_cli`], then [`Session::read`]: a capability-gated read.
    ///
    /// # Errors
    ///
    /// [`SessionError::CliCompatibilityRequired`] before sending, else as
    /// [`Session::read`].
    pub async fn read_gated<'a, T, F, Fut>(
        &'a self,
        capability: &str,
        call: F,
    ) -> Result<T, SessionError>
    where
        F: FnOnce(&'a Client) -> Fut,
        Fut: Future<Output = Result<ResponseValue<T>, Error<ByteStream>>>,
    {
        self.require_or_cli(capability)?;
        self.read(capability, call).await
    }

    /// Run a write on the write client (the write deadline). A lost response is
    /// [`SessionError::IndeterminateWrite`]: reconcile by reading, never replay through `bd`.
    /// A capability-gated write calls [`Session::require_or_cli`] first.
    ///
    /// # Errors
    ///
    /// [`SessionError::CapabilityMissing`] before sending;
    /// [`SessionError::IndeterminateWrite`]; [`SessionError::ServiceProblem`]
    /// (nothing written); [`SessionError::IncompatibleService`];
    /// [`SessionError::InvalidRequest`].
    pub async fn write<'a, T, F, Fut>(
        &'a self,
        capability: &str,
        call: F,
    ) -> Result<T, SessionError>
    where
        F: FnOnce(&'a Client) -> Fut,
        Fut: Future<Output = Result<ResponseValue<T>, Error<ByteStream>>>,
    {
        self.require(capability)?;
        match call(&self.write).await {
            Ok(value) => Ok(value.into_inner()),
            Err(Error::CommunicationError(error)) if error.is_builder() => {
                Err(SessionError::InvalidRequest(error.to_string()))
            }
            Err(Error::CommunicationError(_) | Error::ResponseBodyError(_)) => {
                Err(SessionError::IndeterminateWrite {
                    capability: capability.to_owned(),
                })
            }
            Err(error) => Err(decode_error(error).await),
        }
    }
}

fn not_ready(error: &reqwest::Error) -> SessionError {
    SessionError::ServiceNotReady(format!("Beads service did not become ready: {error}"))
}

/// A typed refusal of the handshake: a wire-revision refusal is terminal, anything else
/// (a `401`, a `503`) means the service is not ready for this client.
fn refused_handshake(problem: Box<types::Problem>) -> SessionError {
    if problem.reason.as_deref() == Some(WIRE_REVISION_UNSUPPORTED) {
        let render =
            |value: Option<i64>| value.map_or_else(|| "None".to_owned(), |v| v.to_string());
        return SessionError::WireRevisionUnsupported {
            message: format!(
                "Beads refused client wire revision {CLIENT_WIRE_REVISION} (server floor {}, \
                 server revision {})",
                render(problem.min_wire_revision),
                render(problem.wire_revision)
            ),
            problem: Some(problem),
        };
    }
    SessionError::ServiceNotReady(format!(
        "Beads service did not become ready: {} {} (request {})",
        problem.status, problem.code, problem.request_id
    ))
}

/// A Problem from an error body, or `None` when the body is not one.
fn parse_problem(body: &[u8]) -> Option<Box<types::Problem>> {
    serde_json::from_slice::<types::Problem>(body)
        .ok()
        .map(Box::new)
}

async fn collect(stream: ByteStream) -> Option<Vec<u8>> {
    // `poll_next` is callable on the `dyn Stream` object without naming the trait.
    let mut inner = stream.into_inner();
    let mut body = Vec::new();
    loop {
        match std::future::poll_fn(|cx| inner.as_mut().poll_next(cx)).await {
            None => return Some(body),
            Some(Ok(chunk)) => {
                body.extend_from_slice(&chunk);
                if body.len() > PROBLEM_BODY_LIMIT {
                    return None;
                }
            }
            Some(Err(_)) => return None,
        }
    }
}

/// Every non-transport error of a generated call, as the Python `_unwrap` reads it.
async fn decode_error(error: Error<ByteStream>) -> SessionError {
    match error {
        Error::ErrorResponse(response) => {
            let status = response.status().as_u16();
            match collect(response.into_inner())
                .await
                .as_deref()
                .and_then(parse_problem)
            {
                Some(problem) => SessionError::ServiceProblem(problem),
                None => SessionError::IncompatibleService(format!(
                    "Beads returned undocumented HTTP {status}"
                )),
            }
        }
        Error::UnexpectedResponse(response) => {
            let status = response.status().as_u16();
            match response
                .bytes()
                .await
                .ok()
                .as_deref()
                .and_then(parse_problem)
            {
                Some(problem) => SessionError::ServiceProblem(problem),
                None => SessionError::IncompatibleService(format!(
                    "Beads returned undocumented HTTP {status}"
                )),
            }
        }
        Error::InvalidResponsePayload(_, error) => SessionError::IncompatibleService(format!(
            "Beads response has an unexpected shape: {error}"
        )),
        Error::InvalidRequest(message) => SessionError::InvalidRequest(message),
        Error::CommunicationError(error)
        | Error::ResponseBodyError(error)
        | Error::InvalidUpgrade(error) => SessionError::Transport(error.to_string()),
        Error::Custom(message) => SessionError::IncompatibleService(message),
    }
}

/// `GET /v0/beads/context`, tolerating a pre-signal server: absent wire-revision members
/// decode as `0` (retired as a sent value, so it can only mean "omitted"); the second
/// element is the server's `wire_revision`, or `None` for a pre-signal server.
async fn fetch_context(
    http: &reqwest::Client,
    base: &str,
) -> Result<(types::ContextResponse, Option<i64>), SessionError> {
    let response = http
        .get(format!("{base}/v0/beads/context"))
        .header(reqwest::header::ACCEPT, "application/json")
        .send()
        .await
        .map_err(|error| not_ready(&error))?;
    let status = response.status().as_u16();
    let body = response.bytes().await.map_err(|error| not_ready(&error))?;
    let payload: Option<Value> = serde_json::from_slice(&body).ok();
    if status != 200 {
        if let Some(problem) = parse_problem(&body) {
            return Err(refused_handshake(problem));
        }
        return Err(SessionError::IncompatibleService(format!(
            "Beads returned undocumented HTTP {status}"
        )));
    }
    let Some(Value::Object(mut payload)) = payload else {
        return Err(SessionError::IncompatibleService(
            "Beads context response has an unexpected shape".to_owned(),
        ));
    };
    let present: Vec<&str> = WIRE_REVISION_MEMBERS
        .iter()
        .copied()
        .filter(|name| payload.contains_key(*name))
        .collect();
    if let [only] = present.as_slice() {
        return Err(SessionError::IncompatibleService(format!(
            "Beads context carries only {only}"
        )));
    }
    let signal = !present.is_empty();
    if signal {
        if !WIRE_REVISION_MEMBERS
            .iter()
            .all(|name| payload.get(*name).is_some_and(Value::is_i64))
        {
            return Err(SessionError::IncompatibleService(
                "Beads context wire revision is not an integer".to_owned(),
            ));
        }
    } else {
        for name in WIRE_REVISION_MEMBERS {
            payload.insert(name.to_owned(), Value::from(0));
        }
    }
    let context: types::ContextResponse =
        serde_json::from_value(Value::Object(payload)).map_err(|error| {
            SessionError::IncompatibleService(format!(
                "Beads context response has an unexpected shape: {error}"
            ))
        })?;
    let revision = signal.then_some(context.wire_revision);
    Ok((context, revision))
}

fn verify_context(
    context: &types::ContextResponse,
    server_wire_revision: Option<i64>,
    expected: &ExpectedContext,
) -> Result<(), SessionError> {
    if context.api_version != "v0" || !bd_version_supported(&context.bd_version) {
        return Err(SessionError::IncompatibleService(format!(
            "Beads API or release version unsupported (need API v0 and bd >=1.3.0,<2; got API \
             {:?}, bd {:?})",
            context.api_version, context.bd_version
        )));
    }
    if context.project_id != expected.project_id || context.database != expected.database {
        return Err(SessionError::IncompatibleService(
            "Beads project or database identity mismatch".to_owned(),
        ));
    }
    if let Some(repo_root) = &expected.repo_root {
        if context.repo_root.as_deref() != Some(&*repo_root.to_string_lossy()) {
            return Err(SessionError::IncompatibleService(
                "Beads repository identity mismatch".to_owned(),
            ));
        }
    }
    if let Some(revision) = server_wire_revision {
        if context.min_client_wire_revision > CLIENT_WIRE_REVISION {
            return Err(SessionError::WireRevisionUnsupported {
                message: format!(
                    "Beads no longer answers client wire revision {CLIENT_WIRE_REVISION} (server \
                     floor {}, server revision {revision})",
                    context.min_client_wire_revision
                ),
                problem: None,
            });
        }
    }
    let missing: Vec<String> = expected
        .required_capabilities
        .iter()
        .filter(|capability| !context.capabilities.contains(capability))
        .cloned()
        .collect();
    if missing.is_empty() {
        Ok(())
    } else {
        Err(SessionError::CapabilityMissing {
            capabilities: missing,
        })
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn the_bd_version_range_is_min_1_3_0_below_2() {
        for (version, supported) in [
            ("1.3.0", true),
            ("1.3.4", true),
            ("v1.3.0", true),
            ("1.4.0", true),
            ("1.4.0-rc1", true),
            ("1.99.7-dev", true),
            ("1.2.9", false),
            ("0.9.0", false),
            ("2.0.0", false),
            ("1.3", false),
            ("junk", false),
            ("", false),
            ("1.3.x", false),
            ("+1.3.0", false),
        ] {
            assert_eq!(bd_version_supported(version), supported, "{version}");
        }
    }

    #[test]
    fn the_endpoint_rule_is_loopback_or_https_with_a_token() {
        assert!(Endpoint::new("http://127.0.0.1:8080", None).is_ok());
        assert!(Endpoint::new("https://bd.example", Some("t".into())).is_ok());
        for (url, token) in [
            ("http://localhost:8080", None),
            ("http://10.0.0.1:8080", Some("t".to_owned())),
            ("http://[::1]:8080", None),
            ("https://bd.example", None),
            ("ftp://127.0.0.1:8080", None),
        ] {
            assert!(
                matches!(
                    Endpoint::new(url, token),
                    Err(SessionError::InvalidEndpoint(_))
                ),
                "{url}"
            );
        }
    }

    #[test]
    fn the_endpoint_never_prints_its_token() {
        let endpoint =
            Endpoint::new("https://bd.example", Some("planted-dummy-token".into())).unwrap();
        assert!(!format!("{endpoint:?}").contains("planted-dummy-token"));
        let headers = endpoint.headers(None).unwrap();
        assert!(!format!("{headers:?}").contains("planted-dummy-token"));
    }

    #[test]
    fn expected_context_defaults_to_the_base_capabilities() {
        let expected = ExpectedContext::new("p", "d");
        assert_eq!(
            expected.required_capabilities.len(),
            BASE_CAPABILITIES.len()
        );
        let none: [&str; 0] = [];
        assert_eq!(expected.clone().requiring(none), expected);
        let narrowed = expected.requiring(["issues.get"]);
        assert_eq!(narrowed.required_capabilities.len(), 1);
    }
}
