//! The API route of the native bd reads (bh-avrqlz): `show`, `list`, `search` and
//! `comments` answered over the hive's supervised `bd serve` (the bd /v0 HTTP API,
//! through `crate::bd_api_v0`) instead of a spawned `bd`, when the hive's
//! `work.beads.route` selects the API, its service answers, and the read has a shape
//! whose `bd --json` text the API reproduces byte for byte. Everything else is the `bd`
//! route, exactly as before.
//!
//! **Byte for byte.** `bd <verb> --json` prints `json.MarshalIndent(value, "", "  ")` and
//! a newline; the service writes `json.Marshal` of the same Go value. So the answer is
//! the service's own bytes, re-indented the way Go's `json.Indent` does ([`go_indent`]):
//! every string and number token is copied as the service wrote it (its HTML-safe `<`
//! escapes included), never decoded and re-encoded. Measured against bd 1.3.4 and 1.4.0
//! on fresh stores with gate, wisp, template and infrastructure rows and `list.limit`
//! set (the test-bd lane's opt-in `zz_bd_and_the_api_print_the_same_routed_reads`, in
//! `crates/beadhive/tests/bd_api_v0_real_service.rs`), for these shapes only
//! ([`servable`]):
//!
//! | `bd` argv | API request | `bd --json` text |
//! |---|---|---|
//! | `show <id> --json` | `GET /v0/beads/issues/<id>` | `[<issue>]` |
//! | `comments <id> --json` | the same with `include_comments=true` | its `comments` (absent: `[]`) |
//! | `list --json -n N` / `--limit N` | `GET /v0/beads/issues?sort=priority&limit=N` | the rows |
//! | `list --json --all [-n N]` | the same with `all=true` (no `-n`: `limit=0`) | the rows |
//! | `search <q> --json` | `GET /v0/beads/issues?q=<q>&all=true&include_gates=true&include_ephemeral=true&include_templates=true&include_infra=true&sort=priority&limit=50` | the rows |
//!
//! A `list` is served only with an explicit `-n` / `--limit` or with `--all`: without
//! either, bd's window is not this route's to know (a configured `list.limit` applies;
//! without one, bd's own default, which its help ties to the terminal), so that read
//! keeps the `bd` route. `--all` with no `-n` is every row on both versions, piped or on
//! a terminal, whatever `list.limit` says.
//! `bd search` keeps its window of 50 for `--json` and searches every status and every
//! kind (gates, wisps, templates and the infrastructure types included), which is what
//! the `include_*` parameters ask for. Pages are followed by cursor until the window is
//! full. `search` needs the 1.4.0 `issues.list.search` capability: a server without it
//! takes the `bd` route for that read, decided after the handshake and before any work
//! request (`CliCompatibilityRequired`). Any other flag, a second id, a non-JSON (table)
//! read, or an id that is not `<prefix>-<hash>` keeps the `bd` route, decided before
//! anything is sent.
//!
//! **Routes** (`crate::bd_api_v0::route`):
//!
//! - `cli`: the `bd` route; no session is opened.
//! - `api` (also the default when no route is set) / `api+cli-fallback`: the hive's
//!   service is discovered from its endpoint record (`HiveService::for_hive` with the
//!   hive's registry directory) and a session opened. A session-unavailable error there
//!   (no record, stale, mismatched, not ready, an embedded-Dolt hive, a missing
//!   capability) takes the `bd` route under EVERY route, `api` included: these are
//!   presentation reads, which the payload always answers by starting bd, so the API
//!   route is only ever a faster way to the same text and never a refusal.
//! - Once a work request is sent its answer is final: a failed read is reported (`✗ Beads
//!   read failed for <hive>: <error>`, exit 1) and not replayed through `bd`, with one
//!   sanctioned exception below. Nothing here writes, so no write is ever replayed.
//!
//! **Not found: the one `bd` read after a request.** The service has no partial-id
//! resolution and bd does (`bd show bh-abc` finds `bh-abcdef`, with bd's own note), and
//! bd's miss texts are its own. So a definitive `404 not_found` on a `show` or `comments`
//! read takes the `bd` route ([`Outcome::Bd`]): the read changed nothing, and bd answers
//! with its exact resolution or its exact miss. That is the only answer after which this
//! route starts bd; any other failure stands as reported.
//!
//! **Where it applies.** Only for a hive: a checkout with a forward marker delegates
//! before this module is asked, and `BEADS_DIR` / `BEADS_DB` (which re-point `bd` at
//! another store) keep the `bd` route.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::PathBuf;

use serde_json::value::RawValue;
use serde_json::Value;

use super::work_read::Hive;
use crate::bd_api_v0::discovery::HiveService;
use crate::bd_api_v0::route::Route;
use crate::bd_api_v0::session::{Session, SessionError};
use crate::bd_api_v0::{ByteStream, Client, ClientInfo, Error, ResponseValue};
use crate::native::config::{HostConfig, Refusal};
use crate::native::Env;

/// `bd search`'s window (`-n`, default 50), which it keeps for `--json` too.
const SEARCH_LIMIT: u64 = 50;

/// The largest `-n` this route takes: bd parses it as a Go `int`; anything this large is
/// left to bd.
const MAX_LIMIT: u64 = 1 << 31;

/// The variables that re-point bd at another store: `bd` would not read the hive's
/// service.
const STORE_OVERRIDES: [&str; 2] = ["BEADS_DIR", "BEADS_DB"];

/// The 1.4.0 capability that gates `issues.list`'s `q` (search) parameter.
const SEARCH_CAPABILITY: &str = "issues.list.search";

/// A read the API answers exactly as `bd <verb> --json` does.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Read {
    /// `bd show <id> --json`.
    Show(String),
    /// `bd comments <id> --json`.
    Comments(String),
    /// `bd list --json -n N` or `bd list --json --all [-n N]`; `limit` 0 is every row.
    List { all: bool, limit: u64 },
    /// `bd search <query> --json`.
    Search(String),
}

impl Read {
    /// The capability the session must negotiate (`ExpectedContext`).
    fn capability(&self) -> &'static str {
        match self {
            Read::Show(_) | Read::Comments(_) => "issues.get",
            Read::List { .. } | Read::Search(_) => "issues.list",
        }
    }
}

/// What the API route decided.
#[derive(Debug, PartialEq, Eq)]
pub(super) enum Outcome {
    /// Take the `bd` route: nothing of the read was sent, or the service answered a
    /// `show` / `comments` read with a definitive `404 not_found` (bd resolves partial
    /// ids and words its own miss).
    Bd,
    /// The read's `--json` document, as bd's encoder wrote it before indenting (a JSON
    /// array).
    Found(String),
    /// The command's answer, already decided: the `api` route's refusal or a failed read.
    Done(Answer),
}

/// Text a read prints, and its exit status.
#[derive(Debug, Default, PartialEq, Eq)]
pub(super) struct Answer {
    pub(super) stdout: String,
    pub(super) stderr: String,
    pub(super) code: u8,
}

/// The read `args` (the words after `bd`) asks for, when the API answers it byte for byte
/// for a hive whose ids start `<prefix>-`; `None` keeps the `bd` route.
pub(super) fn servable(args: &[String], prefix: &str) -> Option<Read> {
    let (verb, rest) = args.split_first()?;
    let mut json = false;
    let mut all = false;
    let mut limit: Option<u64> = None;
    let mut positional: Vec<&str> = Vec::new();
    let mut words = rest.iter();
    while let Some(word) = words.next() {
        match word.as_str() {
            "--json" if !json => json = true,
            "--all" if verb == "list" && !all => all = true,
            "-n" | "--limit" if verb == "list" && limit.is_none() => {
                limit = Some(count(words.next()?)?);
            }
            flag if flag.starts_with('-') => {
                let value = flag.strip_prefix("--limit=").filter(|_| verb == "list")?;
                if limit.is_some() {
                    return None;
                }
                limit = Some(count(value)?);
            }
            plain => positional.push(plain),
        }
    }
    if !json {
        return None;
    }
    match (verb.as_str(), positional.as_slice()) {
        ("show", [id]) if full_id(id, prefix) => Some(Read::Show((*id).to_string())),
        ("comments", [id]) if full_id(id, prefix) => Some(Read::Comments((*id).to_string())),
        // Without `-n` or `--all`, bd's window is its own (`list.limit`, piped or not).
        ("list", []) if all || limit.is_some() => Some(Read::List {
            all,
            limit: limit.unwrap_or(0),
        }),
        ("search", [query]) if plain_query(query) => Some(Read::Search((*query).to_string())),
        _ => None,
    }
}

/// A `-n` value bd and this route read the same: decimal digits, no sign, no leading zero
/// (Go's `strconv.ParseInt(s, 0, 64)` reads `010` as octal), not above [`MAX_LIMIT`].
fn count(text: &str) -> Option<u64> {
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    if text.len() > 1 && text.starts_with('0') {
        return None;
    }
    text.parse().ok().filter(|n| *n <= MAX_LIMIT)
}

/// An id of the full `<prefix>-<hash>[.<n>...]` shape: a lower-case base-36 hash of at
/// least three characters (bd's shortest), then dotted child numbers. Anything else may
/// be a partial id that bd resolves and the API does not.
fn full_id(id: &str, prefix: &str) -> bool {
    if prefix.is_empty() {
        return false;
    }
    let Some(rest) = id.strip_prefix(prefix).and_then(|r| r.strip_prefix('-')) else {
        return false;
    };
    let mut parts = rest.split('.');
    let hash = parts.next().unwrap_or_default();
    hash.len() >= 3
        && hash
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
        && parts.all(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
}

/// A search text this route sends as `q` exactly as bd would search it: not blank, no
/// control character, and not read as a flag.
fn plain_query(query: &str) -> bool {
    !query.trim().is_empty() && !query.starts_with('-') && !query.chars().any(char::is_control)
}

/// `registry.hive_key(entry)`: `<provider>/<org>/<repo>`.
fn hive_key(entry: &Value) -> String {
    ["provider", "org", "repo"]
        .map(|key| entry.get(key).and_then(Value::as_str).unwrap_or_default())
        .join("/")
}

/// The hive's id prefix (its registry `prefix`).
pub(super) fn prefix(entry: &Value) -> &str {
    entry
        .get("prefix")
        .and_then(Value::as_str)
        .unwrap_or_default()
}

/// Answers `read` for `hive` over its service, or says to take the `bd` route. `Err`
/// delegates to the payload, and is only ever returned before anything is sent.
pub(super) fn fetch(
    env: &Env,
    host: &HostConfig,
    hive: &Hive,
    read: &Read,
) -> Result<Outcome, Refusal> {
    if STORE_OVERRIDES
        .iter()
        .any(|name| env.get(name).is_some_and(|v| !v.is_empty()))
    {
        return Ok(Outcome::Bd);
    }
    if Route::resolve(Some(&host.doc), Some(&hive.entry))
        .map_err(|_| "a work.beads.route the payload refuses")?
        == Route::Cli
    {
        return Ok(Outcome::Bd);
    }
    let key = hive_key(&hive.entry);
    let home = crate::home::bh_home(&|name| env.get(name).map(OsString::from))
        .ok_or("no home directory for the Beads service records")?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|_| "no runtime for the Beads API route")?;
    runtime.block_on(over_service(&key, &home, &hive.dir, read))
}

/// The session half of [`fetch`].
async fn over_service(
    key: &str,
    home: &std::path::Path,
    main: &std::path::Path,
    read: &Read,
) -> Result<Outcome, Refusal> {
    let opened = match HiveService::for_hive(home, key, main) {
        Ok(service) => service.open_session([read.capability()]).await,
        Err(error) => Err(error),
    };
    let session = match opened {
        Ok(session) => session,
        // A presentation read under any route: bd answers it, as the payload's does.
        Err(error) if error.is_session_unavailable() => return Ok(Outcome::Bd),
        Err(_) => return Err("a Beads session error before any read"),
    };
    if matches!(read, Read::Search(_)) {
        match session.require_or_cli(SEARCH_CAPABILITY) {
            Ok(()) => {}
            Err(error) if error.is_cli_compatibility_required() => return Ok(Outcome::Bd),
            Err(_) => return Err("a Beads capability error before any read"),
        }
    }
    // From here a request is sent: the answer is final, but for a `not_found` (`run`).
    Ok(match run(&session, read).await {
        Ok(outcome) => outcome,
        Err(error) => Outcome::Done(Answer {
            stderr: format!("✗ Beads read failed for {key}: {error}\n"),
            code: 1,
            ..Answer::default()
        }),
    })
}

/// Sends the read and shapes its answer.
async fn run(session: &Session, read: &Read) -> Result<Outcome, SessionError> {
    match read {
        Read::Show(id) => match issue(session, id, false).await? {
            None => Ok(Outcome::Bd),
            Some(body) => {
                members(&body)?;
                Ok(Outcome::Found(format!("[{body}]")))
            }
        },
        Read::Comments(id) => match issue(session, id, true).await? {
            None => Ok(Outcome::Bd),
            Some(body) => comments(&body).map(Outcome::Found),
        },
        Read::List { all, limit } => {
            let mut query = vec![("sort", "priority".to_string())];
            if *all {
                query.push(("all", "true".to_string()));
            }
            rows(session, query, *limit).await.map(Outcome::Found)
        }
        Read::Search(text) => {
            // `q` lifts none of the listing's default exclusions: bd search's
            // every-status, every-kind answer asks for each.
            let mut query = vec![("q", text.clone())];
            for every in [
                "all",
                "include_gates",
                "include_ephemeral",
                "include_templates",
                "include_infra",
            ] {
                query.push((every, "true".to_string()));
            }
            query.push(("sort", "priority".to_string()));
            rows(session, query, SEARCH_LIMIT).await.map(Outcome::Found)
        }
    }
}

/// `GET /v0/beads/issues/<id>`: the body, or `None` for the service's definitive
/// `404 not_found` (nothing changed: the caller asks bd).
async fn issue(
    session: &Session,
    id: &str,
    with_comments: bool,
) -> Result<Option<String>, SessionError> {
    let path = format!("/v0/beads/issues/{id}");
    let query: Vec<(&str, String)> = if with_comments {
        vec![("include_comments", "true".to_string())]
    } else {
        Vec::new()
    };
    match get(session, "issues.get", &path, &query).await {
        Ok(body) => Ok(Some(body)),
        Err(SessionError::ServiceProblem(problem))
            if problem.status == 404 && problem.code == "not_found" =>
        {
            Ok(None)
        }
        Err(error) => Err(error),
    }
}

/// The `comments` of an issue body read with `include_comments`, as `bd comments --json`
/// prints them: the member's own bytes, `[]` when it is absent (the service omits an
/// empty list). A body that says it left them out was not answered as asked.
fn comments(body: &str) -> Result<String, SessionError> {
    let issue = members(body)?;
    let omitted: Option<bool> = issue
        .get("comments_omitted")
        .map_or(Ok(None), |v| decoded(v.get()))?;
    if omitted == Some(true) {
        return Err(SessionError::UnexpectedResponse(
            "Beads left the comments out of an include_comments read".to_string(),
        ));
    }
    match issue.get("comments") {
        None => Ok("[]".to_string()),
        Some(list) => {
            decoded::<Vec<Box<RawValue>>>(list.get())?;
            Ok(list.get().to_string())
        }
    }
}

/// A JSON object's members, each kept as the service wrote it.
fn members(body: &str) -> Result<BTreeMap<String, Box<RawValue>>, SessionError> {
    decoded(body)
}

/// Every row of `GET /v0/beads/issues?<query>` up to `limit` (0: all), joined as one JSON
/// array of the service's own row bytes.
async fn rows(
    session: &Session,
    query: Vec<(&str, String)>,
    limit: u64,
) -> Result<String, SessionError> {
    let mut rows: Vec<Box<RawValue>> = Vec::new();
    let mut cursor: Option<String> = None;
    loop {
        let wanted = if limit == 0 {
            0
        } else {
            limit.saturating_sub(u64::try_from(rows.len()).unwrap_or(u64::MAX))
        };
        let mut page_query = query.clone();
        page_query.push(("limit", wanted.to_string()));
        if let Some(token) = cursor.take() {
            page_query.push(("cursor", token));
        }
        let body = get(session, "issues.list", "/v0/beads/issues", &page_query).await?;
        let page = members(&body)?;
        let items: Vec<Box<RawValue>> = match page.get("items") {
            Some(items) => decoded(items.get())?,
            None => {
                return Err(SessionError::UnexpectedResponse(
                    "Beads returned a page without items".to_string(),
                ))
            }
        };
        let more: bool = page
            .get("has_more")
            .map_or(Ok(false), |v| decoded(v.get()))?;
        let next: Option<String> = page
            .get("next_cursor")
            .map_or(Ok(None), |v| decoded(v.get()))?;
        let empty = items.is_empty();
        rows.extend(items);
        let full = limit != 0 && u64::try_from(rows.len()).unwrap_or(u64::MAX) >= limit;
        match next.filter(|token| more && !full && !token.is_empty()) {
            // A page that moved nothing would page forever.
            Some(_) if empty => {
                return Err(SessionError::UnexpectedResponse(
                    "Beads returned an empty page with more to come".to_string(),
                ))
            }
            Some(token) => cursor = Some(token),
            None => break,
        }
    }
    if limit != 0 {
        rows.truncate(usize::try_from(limit).unwrap_or(usize::MAX));
    }
    let joined: Vec<&str> = rows.iter().map(|row| row.get()).collect();
    Ok(format!("[{}]", joined.join(",")))
}

/// `text` decoded as `T`, or the read's "unexpected shape" error.
fn decoded<'a, T: serde::Deserialize<'a>>(text: &'a str) -> Result<T, SessionError> {
    serde_json::from_str(text).map_err(|error| {
        SessionError::UnexpectedResponse(format!("Beads response has an unexpected shape: {error}"))
    })
}

/// A raw `GET` on the session's read client (its headers, token and deadline), through
/// [`Session::read`] so the capability check and the error mapping are the session's:
/// the body is kept as the service wrote it.
async fn get(
    session: &Session,
    capability: &str,
    path: &str,
    query: &[(&str, String)],
) -> Result<String, SessionError> {
    let bytes = session
        .read(capability, |client: &Client| async move {
            let response = client
                .client()
                .get(format!("{}{path}", client.baseurl()))
                .query(query)
                .header("accept", "application/json")
                .header("api-version", Client::api_version())
                .send()
                .await?;
            if response.status().as_u16() != 200 {
                return Err(Error::<ByteStream>::UnexpectedResponse(response));
            }
            let status = response.status();
            let headers = response.headers().clone();
            let body = response.bytes().await.map_err(Error::ResponseBodyError)?;
            Ok(ResponseValue::new(body.to_vec(), status, headers))
        })
        .await?;
    let text = String::from_utf8(bytes)
        .map_err(|_| SessionError::UnexpectedResponse("Beads response is not UTF-8".to_string()))?;
    Ok(text.trim_end().to_string())
}

/// What `bd <verb> --json` prints for `outcome`; `None` for the `bd` route.
pub(super) fn printed(outcome: Outcome) -> Option<Answer> {
    match outcome {
        Outcome::Bd => None,
        Outcome::Done(answer) => Some(answer),
        Outcome::Found(document) => {
            let mut stdout = go_indent(&document);
            stdout.push('\n');
            Some(Answer {
                stdout,
                ..Answer::default()
            })
        }
    }
}

/// Go's `json.Indent(dst, src, "", "  ")` over valid JSON: whitespace between tokens is
/// dropped, a newline and two spaces per level go after `[`, `{` and `,`, `": "` after a
/// key, and an empty array or object stays `[]` / `{}`. Strings are copied byte for byte.
pub(super) fn go_indent(src: &str) -> String {
    fn newline(out: &mut String, depth: usize) {
        out.push('\n');
        for _ in 0..depth {
            out.push_str("  ");
        }
    }
    let mut out = String::with_capacity(src.len() * 2);
    let mut depth = 0usize;
    let mut need_indent = false;
    let mut in_string = false;
    let mut escaped = false;
    for c in src.chars() {
        if in_string {
            out.push(c);
            if escaped {
                escaped = false;
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                in_string = false;
            }
            continue;
        }
        if c.is_ascii_whitespace() {
            continue;
        }
        if need_indent && c != ']' && c != '}' {
            need_indent = false;
            depth += 1;
            newline(&mut out, depth);
        }
        match c {
            '"' => {
                in_string = true;
                out.push(c);
            }
            '[' | '{' => {
                need_indent = true;
                out.push(c);
            }
            ',' => {
                out.push(c);
                newline(&mut out, depth);
            }
            ':' => out.push_str(": "),
            ']' | '}' => {
                if need_indent {
                    need_indent = false;
                } else {
                    depth = depth.saturating_sub(1);
                    newline(&mut out, depth);
                }
                out.push(c);
            }
            other => out.push(other),
        }
    }
    out
}

/// Where the API route may answer for the `bd` passthrough: the hive whose registry
/// directory IS the working directory (a worktree or a subdirectory keeps the `bd` route,
/// as the payload's own session-served reads do).
pub(super) fn hive_at(dir: &std::path::Path, hive: &Hive) -> bool {
    let canonical =
        |path: &std::path::Path| -> Option<PathBuf> { std::fs::canonicalize(path).ok() };
    matches!((canonical(dir), canonical(&hive.dir)), (Some(a), Some(b)) if a == b)
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    fn words(text: &str) -> Vec<String> {
        text.split(' ').map(str::to_string).collect()
    }

    #[test]
    fn only_the_measured_json_shapes_are_servable() {
        let serve = |text: &str| servable(&words(text), "fx");
        assert_eq!(
            serve("show fx-abc --json"),
            Some(Read::Show("fx-abc".into()))
        );
        assert_eq!(
            serve("show --json fx-abc.1.2"),
            Some(Read::Show("fx-abc.1.2".into()))
        );
        assert_eq!(
            serve("comments fx-a1b2 --json"),
            Some(Read::Comments("fx-a1b2".into()))
        );
        assert_eq!(
            serve("list --json --all"),
            Some(Read::List {
                all: true,
                limit: 0
            })
        );
        assert_eq!(
            serve("list --json -n 7"),
            Some(Read::List {
                all: false,
                limit: 7
            })
        );
        assert_eq!(
            serve("list --all --json -n 7"),
            Some(Read::List {
                all: true,
                limit: 7
            })
        );
        assert_eq!(
            serve("list --json --limit=0"),
            Some(Read::List {
                all: false,
                limit: 0
            })
        );
        assert_eq!(
            serve("search alpha --json"),
            Some(Read::Search("alpha".into()))
        );
        for text in [
            "show fx-abc",               // the table, not --json
            "show fx-abc fx-def --json", // two ids
            "show fx-ab --json",         // shorter than any hash
            "show abc --json",           // unprefixed
            "show fx-ABC --json",        // not bd's alphabet
            "show fx-abc. --json",
            "show fx-abc --json --json",
            "show fx-abc --json --long",
            "show fx-abc --json --readonly",
            "comments add fx-abc --json",
            "list --json", // bd's own window: list.limit, piped or not
            "list --json --status open",
            "list --json -n 010", // Go reads it as octal
            "list --json -n -1",
            "list --json -n",
            "list --json -n 5 --limit 6",
            "list --json --all --all",
            "list --json -a",
            "list --json extra",
            "search --json",
            "search a b --json",
            "search -x --json",
            "ready --json",
            "",
        ] {
            assert_eq!(serve(text), None, "{text:?}");
        }
        assert_eq!(servable(&words("show fx-abc --json"), ""), None);
    }

    #[test]
    fn go_indent_matches_go_json_indent() {
        assert_eq!(go_indent("[]"), "[]");
        assert_eq!(go_indent("{}"), "{}");
        assert_eq!(
            go_indent(r#"[{"a":1,"b":[],"c":{},"d":["x","y"],"e":{"f":null}}]"#),
            "[\n  {\n    \"a\": 1,\n    \"b\": [],\n    \"c\": {},\n    \"d\": [\n      \"x\",\n      \
             \"y\"\n    ],\n    \"e\": {\n      \"f\": null\n    }\n  }\n]"
        );
        // Strings are copied verbatim: escapes, punctuation and spaces inside them included.
        assert_eq!(
            go_indent(r#"{"t":"a, b: [c] {d} \"e\" \\ \u003cx\u003e é"}"#),
            "{\n  \"t\": \"a, b: [c] {d} \\\"e\\\" \\\\ \\u003cx\\u003e é\"\n}"
        );
        // Whitespace between tokens (a re-indent of indented text) is dropped first.
        assert_eq!(go_indent("[ 1 ,\n 2.50 ]"), "[\n  1,\n  2.50\n]");
    }

    #[test]
    fn a_found_document_prints_indented_with_a_newline() {
        let answer = printed(Outcome::Found(r#"[{"id":"fx-abc"}]"#.into())).unwrap();
        assert_eq!(answer.stdout, "[\n  {\n    \"id\": \"fx-abc\"\n  }\n]\n");
        assert_eq!((answer.stderr.as_str(), answer.code), ("", 0));
        assert_eq!(printed(Outcome::Bd), None);
    }

    #[test]
    fn comments_come_from_the_member_or_are_empty() {
        let body = r#"{"id":"fx-abc","title":"t","status":"open","priority":2,"issue_type":"task","created_at":"2026-12-14T00:00:00Z","updated_at":"2026-12-14T00:00:00Z","comments":[{"id":"c1","issue_id":"fx-abc","author":"a","text":"x \u003c","created_at":"2026-12-14T00:00:00Z"}],"comment_count":1}"#;
        assert_eq!(
            comments(body).unwrap(),
            r#"[{"id":"c1","issue_id":"fx-abc","author":"a","text":"x \u003c","created_at":"2026-12-14T00:00:00Z"}]"#
        );
        let none = r#"{"id":"fx-abc","title":"t","status":"open","priority":2,"issue_type":"task","created_at":"2026-12-14T00:00:00Z","updated_at":"2026-12-14T00:00:00Z","comment_count":0}"#;
        assert_eq!(comments(none).unwrap(), "[]");
        let omitted = none.replace(
            "\"comment_count\":0",
            "\"comment_count\":1,\"comments_omitted\":true",
        );
        assert!(matches!(
            comments(&omitted),
            Err(SessionError::UnexpectedResponse(_))
        ));
    }

    #[test]
    fn the_hive_key_and_prefix_come_from_the_entry() {
        let entry =
            serde_json::json!({"provider": "github", "org": "o", "repo": "r", "prefix": "fx"});
        assert_eq!(hive_key(&entry), "github/o/r");
        assert_eq!(prefix(&entry), "fx");
        assert_eq!(prefix(&serde_json::json!({})), "");
    }
}
