//! One workspace-bound `/v0` session: endpoint rules, bearer auth, context negotiation,
//! capability checks and the error taxonomy, mirroring the Python `BeadsSession`
//! (`packages/beadhive-beads-client/src/beadhive_beads_client/session.py`).
//!
//! **Temporary, like `/v0` itself.** This is the policy the Python session applies around
//! its generated client, applied around this module's generated [`Client`]; it adds no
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
//! 3. verification: `api_version` `v0`, `bd_version` `>=1.3.4,<2`, the expected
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
//!   `work.beads.route` allows it ([`crate::bd_api_v0::route::Route::allows_cli_route`]).
//!   Only the results of opening ([`Session::open`],
//!   [`crate::bd_api_v0::discovery::HiveService::open_session`],
//!   [`crate::bd_api_v0::discovery::HiveService::for_hive`]) and
//!   [`crate::bd_api_v0::route::Route::resolve`] are ever session-unavailable:
//!   [`Session::read`], [`Session::read_gated`], [`Session::write`] and
//!   [`Session::require`] never return such an error, because once a work operation may
//!   have run, switching the command to the CLI would replay or mix routes.
//! - **One operation is not served here** ([`SessionError::CliCompatibilityRequired`]): a
//!   capability-gated (bd 1.4.0) operation on a server that does not advertise it, raised
//!   by [`Session::require_or_cli`] / [`Session::read_gated`] before anything is sent.
//!   The session is fine; the caller takes the CLI path for this one operation, under any
//!   route.
//! - **A write may have committed** ([`SessionError::IndeterminateWrite`]): reconcile by
//!   reading. Never replay the write through `bd`.
//! - **An answer outside the contract after the session opened**
//!   ([`SessionError::UnexpectedResponse`]): an undocumented status or body on a read, or
//!   a non-Problem `4xx` on a write. Reported, never routed.
//!
//! # Transport
//!
//! Redirects are never followed (a `3xx` is an undocumented answer like any other: during
//! negotiation [`SessionError::IncompatibleService`], afterwards
//! [`SessionError::UnexpectedResponse`]), and a loopback endpoint never goes through a
//! proxy.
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

use crate::bd_api_v0::{types, ByteStream, Client, Error, ResponseValue};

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

/// The oldest supported bd release (inclusive); any later `1.x.y` is supported. 1.3.4 is
/// the global bd floor (release-channels ADR OD5; bh-6wfosk.3), the same on every channel
/// and in the Python client (`beadhive_beads_client.session.MIN_BD_VERSION`).
pub const MIN_BD_VERSION: (u64, u64, u64) = (1, 3, 4);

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
    /// HTTPS with no token, credentials in the URL, an unusable token file, an
    /// unparseable URL (the Python `ValueError`). The message never repeats the URL.
    InvalidEndpoint(String),
    /// While opening: the service identity or wire contract differs from the pinned `/v0`
    /// contract: API or release version, project, database or repository, a malformed
    /// context, an undocumented HTTP status (a redirect included) or body.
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
    /// After the session opened, the service answered outside the contract: an
    /// undocumented status (a redirect included) or a body that does not decode, on a
    /// read; a non-Problem `4xx` on a write. Unlike [`SessionError::IncompatibleService`]
    /// it is NOT session-unavailable: work may already have run, so the command reports
    /// it rather than switching to the CLI.
    UnexpectedResponse(String),
    /// A read or write named a capability the negotiated server does not advertise, and
    /// it is not a capability-gated one ([`Session::require_or_cli`]). Nothing was sent.
    /// A caller bug: require the capability when opening
    /// ([`ExpectedContext::requiring`]), where a missing one is
    /// [`SessionError::CapabilityMissing`] before any work. NOT session-unavailable.
    CapabilityNotNegotiated {
        /// The capability the operation needs.
        capability: String,
        /// The server's `bd_version`.
        bd_version: String,
    },
    /// Discovery: no verified `bd serve` for the hive. `state` is the Python
    /// `ServiceState` (`absent`, `stale`, `mismatch`, `unready`); the message names
    /// the start command.
    ServiceUnavailable {
        /// `absent`, `stale`, `mismatch` or `unready`.
        state: crate::bd_api_v0::discovery::ServiceState,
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
    /// subclasses, the service family, `SessionUnavailable`). Only opening
    /// ([`Session::open`], [`crate::bd_api_v0::discovery::HiveService::open_session`],
    /// [`crate::bd_api_v0::discovery::HiveService::for_hive`]) and
    /// [`crate::bd_api_v0::route::Route::resolve`] return one, before any work operation,
    /// so the caller may select its CLI route for the whole command when the route
    /// allows it. A read or a write never does.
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
            | Self::UnexpectedResponse(message)
            | Self::WireRevisionUnsupported { message, .. } => f.write_str(message),
            Self::CapabilityNotNegotiated {
                capability,
                bd_version,
            } => write!(
                f,
                "{capability}: Beads {bd_version} does not advertise {capability} and the \
                 session did not require it"
            ),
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

/// Whether `version` is `>=1.3.4,<2`. Only the numeric `major.minor.patch` core is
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
/// On unix the file must also be one the service could have minted (the Python
/// `service.ensure_token` rule): a regular file, not a symlink, closed to group and
/// others (`0600` or stricter).
///
/// # Errors
///
/// [`SessionError::InvalidEndpoint`] when the file cannot be read, fails the trust check
/// or holds no token. The message names the path, never the token.
pub fn read_token(path: &Path) -> Result<String, SessionError> {
    trust_token_file(path)?;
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

/// The unix trust check of [`read_token`].
#[cfg(unix)]
fn trust_token_file(path: &Path) -> Result<(), SessionError> {
    use std::os::unix::fs::PermissionsExt;

    let refuse = |why: &str| {
        Err(SessionError::InvalidEndpoint(format!(
            "Beads token file {} {why}",
            path.display()
        )))
    };
    let metadata = match std::fs::symlink_metadata(path) {
        Ok(metadata) => metadata,
        Err(error) => return refuse(&format!("unreadable: {error}")),
    };
    if !metadata.file_type().is_file() {
        return refuse("is not a regular file");
    }
    if metadata.permissions().mode() & 0o077 != 0 {
        return refuse("is open to group or others; chmod 600 it");
    }
    Ok(())
}

/// No permission bits to check off unix.
#[cfg(not(unix))]
#[allow(clippy::unnecessary_wraps)]
fn trust_token_file(_path: &Path) -> Result<(), SessionError> {
    Ok(())
}

/// Where a session connects, with its bearer token and deadlines (the Python
/// `RemoteEndpoint`). Construction enforces the loopback-or-HTTPS rule on the parsed URL:
/// `https://` with a token, or plain `http` to the IPv4 host `127.0.0.1` with an explicit
/// port (token optional). Nothing else: not `http://localhost`, not `[::1]`, not a URL
/// with a username or password (under either scheme), a query or a fragment.
#[derive(Clone)]
pub struct Endpoint {
    url: String,
    loopback: bool,
    token: Option<String>,
    read_timeout: Duration,
    write_timeout: Duration,
}

impl std::fmt::Debug for Endpoint {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Endpoint")
            .field("url", &self.url)
            .field("loopback", &self.loopback)
            .field("token", &self.token.as_ref().map(|_| "<redacted>"))
            .field("read_timeout", &self.read_timeout)
            .field("write_timeout", &self.write_timeout)
            .finish()
    }
}

impl Endpoint {
    /// An endpoint at `url` (scheme, host, port; no `/v0`) with the default deadlines.
    /// The URL is kept in its parsed, normalized form without a trailing `/`
    /// ([`Endpoint::url`]). A blank token (empty or whitespace) counts as no token; a
    /// token is trimmed.
    ///
    /// Plain HTTP needs an explicit port, and the scheme's default port (`80`) is never
    /// explicit to the URL parser, so `http://127.0.0.1:80` is refused too.
    ///
    /// # Errors
    ///
    /// [`SessionError::InvalidEndpoint`] for an unparseable URL, a URL carrying a
    /// username or password, a query or a fragment, plain HTTP to anything but
    /// `127.0.0.1` with an explicit port, any other scheme, or HTTPS with no token.
    /// The message never repeats the URL, which may carry a secret.
    pub fn new(url: impl Into<String>, token: Option<String>) -> Result<Self, SessionError> {
        let refuse = |why: &str| {
            Err(SessionError::InvalidEndpoint(format!(
                "Beads endpoint {why}"
            )))
        };
        let Ok(parsed) = reqwest::Url::parse(&url.into()) else {
            return refuse("URL does not parse");
        };
        if !parsed.username().is_empty() || parsed.password().is_some() {
            return refuse("URL must not carry a username or password");
        }
        if parsed.query().is_some() || parsed.fragment().is_some() {
            return refuse("URL must not carry a query or a fragment");
        }
        let loopback = match parsed.scheme() {
            "https" => false,
            "http" => {
                // A special-scheme host that reads as IPv4 is parsed (and serialized) as
                // one, so this is exactly the IPv4 host 127.0.0.1 (`127.1` and `0x7f.1`
                // normalize to it; a domain never serializes to it).
                let host_is_loopback = parsed.host_str() == Some("127.0.0.1");
                if !host_is_loopback || parsed.port().is_none() {
                    return refuse(
                        "over plain HTTP must be http://127.0.0.1:<port>; anything else needs \
                         HTTPS",
                    );
                }
                true
            }
            _ => return refuse("requires HTTPS or explicit loopback HTTP"),
        };
        let token = token
            .map(|token| token.trim().to_owned())
            .filter(|token| !token.is_empty());
        if token.is_none() && !loopback {
            return refuse("over HTTPS requires a bearer token");
        }
        Ok(Self {
            url: parsed.as_str().trim_end_matches('/').to_owned(),
            loopback,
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
        let builder = crate::bd_api_v0::http_client_builder()
            .default_headers(self.headers(project_id)?)
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(timeout)
            .timeout(timeout);
        let builder = if self.loopback {
            builder.no_proxy()
        } else {
            builder
        };
        builder.build().map_err(|error| {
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
            Err(Error::CommunicationError(error) | Error::ResponseBodyError(error)) => {
                return Err(not_ready(&error))
            }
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
        if let Err(error) = read.list_ready_work().limit(1_u64).send().await {
            return Err(match classify(error).await {
                Failure::Problem(problem) => refused_handshake(problem),
                Failure::Transport(error) => not_ready(&error),
                Failure::Unexpected { message, .. } | Failure::Payload(message) => {
                    SessionError::IncompatibleService(message)
                }
                Failure::Invalid(message) => SessionError::InvalidRequest(message),
            });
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

    /// Refuse an operation whose capability the server does not advertise. A session
    /// requires its capabilities when it opens ([`ExpectedContext::requiring`]), so this
    /// failing is a caller bug, and it is never session-unavailable.
    ///
    /// # Errors
    ///
    /// [`SessionError::CapabilityNotNegotiated`] (never `CapabilityMissing`, which only
    /// opening returns).
    pub fn require(&self, capability: &str) -> Result<(), SessionError> {
        if self.has_capability(capability) {
            Ok(())
        } else {
            Err(SessionError::CapabilityNotNegotiated {
                capability: capability.to_owned(),
                bd_version: self.context.bd_version.clone(),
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
    /// Never a session-unavailable error
    /// ([`SessionError::is_session_unavailable`]):
    /// [`SessionError::CapabilityNotNegotiated`] before sending;
    /// [`SessionError::SessionTimeout`]; [`SessionError::Transport`];
    /// [`SessionError::ServiceProblem`]; [`SessionError::UnexpectedResponse`] for an
    /// undocumented status (a redirect included) or body;
    /// [`SessionError::InvalidRequest`].
    pub async fn read<'a, T, F, Fut>(&'a self, capability: &str, call: F) -> Result<T, SessionError>
    where
        F: FnOnce(&'a Client) -> Fut,
        Fut: Future<Output = Result<ResponseValue<T>, Error<ByteStream>>>,
    {
        self.require(capability)?;
        match call(&self.read).await {
            Ok(value) => Ok(value.into_inner()),
            Err(error) => Err(match classify(error).await {
                Failure::Problem(problem) => SessionError::ServiceProblem(problem),
                Failure::Transport(error) => read_transport_failure(capability, &error),
                Failure::Unexpected { message, .. } | Failure::Payload(message) => {
                    SessionError::UnexpectedResponse(message)
                }
                Failure::Invalid(message) => SessionError::InvalidRequest(message),
            }),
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
    /// Only an answer that proves the write was refused is anything but indeterminate: a
    /// decoded Problem ([`SessionError::ServiceProblem`]) or a non-Problem `4xx`
    /// ([`SessionError::UnexpectedResponse`]). A lost or truncated response, a success
    /// whose body does not decode, a non-Problem `5xx` and any other undocumented status
    /// (a redirect included) may have committed: [`SessionError::IndeterminateWrite`].
    ///
    /// # Errors
    ///
    /// Never a session-unavailable error
    /// ([`SessionError::is_session_unavailable`]):
    /// [`SessionError::CapabilityNotNegotiated`] or [`SessionError::InvalidRequest`]
    /// before sending; [`SessionError::IndeterminateWrite`];
    /// [`SessionError::ServiceProblem`]; [`SessionError::UnexpectedResponse`].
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
            Err(error) => Err(match classify(error).await {
                Failure::Problem(problem) => SessionError::ServiceProblem(problem),
                Failure::Transport(error) => write_transport_failure(capability, &error),
                Failure::Unexpected {
                    status: Some(400..=499),
                    message,
                } => SessionError::UnexpectedResponse(message),
                Failure::Unexpected { .. } | Failure::Payload(_) => {
                    SessionError::IndeterminateWrite {
                        capability: capability.to_owned(),
                    }
                }
                Failure::Invalid(message) => SessionError::InvalidRequest(message),
            }),
        }
    }
}

/// A read's transport failure: a timeout, a request the builder refused before sending,
/// or the service going away.
fn read_transport_failure(capability: &str, error: &reqwest::Error) -> SessionError {
    if error.is_timeout() {
        SessionError::SessionTimeout {
            capability: capability.to_owned(),
        }
    } else if error.is_builder() {
        SessionError::InvalidRequest(error.to_string())
    } else {
        SessionError::Transport(format!("Beads read failed: {capability}: {error}"))
    }
}

/// A write's transport failure: indeterminate unless the builder refused the request
/// before sending it.
fn write_transport_failure(capability: &str, error: &reqwest::Error) -> SessionError {
    if error.is_builder() {
        SessionError::InvalidRequest(error.to_string())
    } else {
        SessionError::IndeterminateWrite {
            capability: capability.to_owned(),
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

/// What a generated call's error says, before the caller (opening, a read, a write)
/// decides what it means for it, as the Python `_unwrap` reads it.
enum Failure {
    /// A decoded RFC 9457 refusal.
    Problem(Box<types::Problem>),
    /// A status outside the documented contract, or a documented error status whose body
    /// is not a Problem; `status` is `None` when no status applies.
    Unexpected {
        status: Option<u16>,
        message: String,
    },
    /// A documented success whose body does not decode.
    Payload(String),
    /// The generated builder refused an input; nothing was sent.
    Invalid(String),
    /// The transport failed (connect, timeout, a lost or truncated response).
    Transport(reqwest::Error),
}

/// An undocumented answer with `status`, or a documented error status whose body is not
/// a Problem.
fn undocumented(status: u16, body: Option<&[u8]>) -> Failure {
    match body.and_then(parse_problem) {
        Some(problem) => Failure::Problem(problem),
        None => Failure::Unexpected {
            status: Some(status),
            message: format!("Beads returned undocumented HTTP {status}"),
        },
    }
}

async fn classify(error: Error<ByteStream>) -> Failure {
    match error {
        Error::ErrorResponse(response) => {
            let status = response.status().as_u16();
            undocumented(status, collect(response.into_inner()).await.as_deref())
        }
        Error::UnexpectedResponse(response) => {
            let status = response.status().as_u16();
            undocumented(status, response.bytes().await.ok().as_deref())
        }
        Error::InvalidResponsePayload(_, error) => {
            Failure::Payload(format!("Beads response has an unexpected shape: {error}"))
        }
        Error::InvalidRequest(message) => Failure::Invalid(message),
        Error::CommunicationError(error)
        | Error::ResponseBodyError(error)
        | Error::InvalidUpgrade(error) => Failure::Transport(error),
        Error::Custom(message) => Failure::Unexpected {
            status: None,
            message,
        },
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
            "Beads API or release version unsupported (need API v0 and bd >=1.3.4,<2; got API \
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
    fn the_bd_version_range_is_min_1_3_4_below_2() {
        for (version, supported) in [
            ("1.3.4", true),
            ("v1.3.4", true),
            ("1.3.5", true),
            ("1.3.4-rc1", true),
            ("1.3.3", false),
            ("1.3.0", false),
            ("v1.3.0", false),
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
        for (url, token, normalized) in [
            ("http://127.0.0.1:8080", None, "http://127.0.0.1:8080"),
            ("http://127.0.0.1:8080/", None, "http://127.0.0.1:8080"),
            ("HTTP://127.0.0.1:8080", None, "http://127.0.0.1:8080"),
            // IPv4 shorthands parse to the same address, and the normalized URL is what is
            // dialled.
            ("http://127.1:8080", None, "http://127.0.0.1:8080"),
            ("http://0x7f.0.0.1:8080", None, "http://127.0.0.1:8080"),
            ("https://bd.example", Some("t"), "https://bd.example"),
            (
                "https://bd.example:8443/prefix/",
                Some("t"),
                "https://bd.example:8443/prefix",
            ),
        ] {
            let endpoint = Endpoint::new(url, token.map(str::to_owned)).unwrap();
            assert_eq!(endpoint.url(), normalized, "{url}");
            assert_eq!(endpoint.loopback, normalized.starts_with("http:"), "{url}");
        }
        for (url, token) in [
            // The prefix rule this replaces accepted this one: the host is example.invalid.
            ("http://127.0.0.1:8080@example.invalid:9", None),
            ("http://127.0.0.1:x@example.invalid:9", None),
            ("http://planted:dummy@127.0.0.1:8080", None),
            ("http://planted@127.0.0.1:8080", None),
            ("https://planted@bd.example", Some("t")),
            ("https://planted:dummy@bd.example", Some("t")),
            ("http://127.0.0.1", None),
            ("http://127.0.0.1:80", None),
            ("http://127.0.0.2:8080", None),
            ("http://127.0.0.1.example:8080", None),
            ("http://localhost:8080", None),
            ("http://10.0.0.1:8080", Some("t")),
            ("http://[::1]:8080", None),
            ("http://127.0.0.1:8080/?x=1", None),
            ("http://127.0.0.1:8080/#x", None),
            ("https://bd.example", None),
            ("https://bd.example", Some("")),
            ("https://bd.example", Some(" \t ")),
            ("ftp://127.0.0.1:8080", None),
            ("127.0.0.1:8080", None),
            ("", None),
            ("not a url", None),
        ] {
            match Endpoint::new(url, token.map(str::to_owned)) {
                Err(error @ SessionError::InvalidEndpoint(_)) => {
                    let message = error.to_string();
                    assert!(message.starts_with("Beads endpoint "), "{url}: {message}");
                    for secret in ["example.invalid", "planted", "dummy", "x=1"] {
                        assert!(!message.contains(secret), "{url}: {message}");
                    }
                    assert!(!error.is_session_unavailable());
                }
                other => panic!("{url}: {other:?}"),
            }
        }
    }

    #[test]
    fn a_blank_token_counts_as_missing() {
        for blank in ["", "  ", "\n\t"] {
            let endpoint = Endpoint::new("http://127.0.0.1:8080", Some(blank.to_owned())).unwrap();
            assert!(!endpoint.has_token(), "{blank:?}");
            assert!(endpoint.headers(None).unwrap().get(AUTHORIZATION).is_none());
        }
        let endpoint = Endpoint::new("http://127.0.0.1:8080", Some(" t \n".to_owned())).unwrap();
        assert_eq!(
            endpoint.headers(None).unwrap().get(AUTHORIZATION).unwrap(),
            "Bearer t"
        );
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

    /// A request to a listener that accepts the connection (the kernel backlog does) and
    /// never answers can only end in its deadline. The clock is paused, so the deadline
    /// is reached by tokio's auto-advance, not by waiting: no wall-clock race.
    #[tokio::test(start_paused = true)]
    async fn a_timed_out_read_is_a_session_timeout_and_a_timed_out_write_is_indeterminate() {
        let silent = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!(
            "http://{}/v0/beads/issues/bh-1",
            silent.local_addr().unwrap()
        );
        let http = crate::bd_api_v0::http_client_builder()
            .no_proxy()
            .timeout(Duration::from_hours(1))
            .build()
            .unwrap();
        let error = http.get(&url).send().await.unwrap_err();
        assert!(error.is_timeout(), "{error:?}");

        let read = read_transport_failure("issues.get", &error);
        assert!(
            matches!(&read, SessionError::SessionTimeout { capability } if capability == "issues.get"),
            "{read:?}"
        );
        let write = write_transport_failure("issues.create", &error);
        assert!(
            matches!(&write, SessionError::IndeterminateWrite { capability } if capability == "issues.create"),
            "{write:?}"
        );
        for error in [read, write] {
            assert!(!error.is_session_unavailable(), "{error:?}");
        }
        drop(silent);
    }

    /// A request the builder refuses never left: an invalid request for a read and a
    /// write alike, never indeterminate.
    #[tokio::test]
    async fn a_request_the_builder_refuses_is_invalid_not_indeterminate() {
        let http = crate::bd_api_v0::http_client_builder()
            .no_proxy()
            .build()
            .unwrap();
        let error = http.get("not a url").send().await.unwrap_err();
        assert!(error.is_builder(), "{error:?}");
        for mapped in [
            read_transport_failure("issues.get", &error),
            write_transport_failure("issues.create", &error),
        ] {
            assert!(
                matches!(mapped, SessionError::InvalidRequest(_)),
                "{mapped:?}"
            );
            assert!(!mapped.is_session_unavailable());
        }
    }
}
