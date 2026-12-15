//! A loopback mock `bd serve` for the session tests: one thread answers every connection
//! (one request each, `connection: close`) from a handler, and records each request.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    dead_code,
    unreachable_pub
)]

use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};

/// One recorded request.
#[derive(Debug, Clone)]
pub struct Seen {
    pub method: String,
    /// The path without the query.
    pub path: String,
    pub query: String,
    /// Lower-cased names.
    pub headers: BTreeMap<String, String>,
    pub body: String,
}

impl Seen {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers.get(name).map(String::as_str)
    }
}

/// What the mock does with a request.
#[derive(Debug, Clone)]
pub enum Answer {
    /// Answer with a status and a JSON body.
    Json(u16, Value),
    /// Answer with a redirect status pointing at `location` (empty body).
    Redirect(u16, String),
    /// Hold the connection open and never answer.
    Hang,
    /// Close the connection without answering.
    Drop,
}

pub type Handler = dyn Fn(&Seen) -> Answer + Send + Sync;

/// A running mock: its base URL and what it has seen.
pub struct Mock {
    pub url: String,
    seen: Arc<Mutex<Vec<Seen>>>,
}

impl Mock {
    pub fn start(handler: impl Fn(&Seen) -> Answer + Send + Sync + 'static) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let seen = Arc::new(Mutex::new(Vec::new()));
        let record = Arc::clone(&seen);
        let handler: Arc<Handler> = Arc::new(handler);
        std::thread::spawn(move || {
            let mut held = Vec::new();
            for stream in listener.incoming() {
                let Ok(stream) = stream else { continue };
                let Some(request) = read_request(&stream) else {
                    continue;
                };
                record.lock().unwrap().push(request.clone());
                match handler(&request) {
                    Answer::Json(status, body) => respond(stream, status, &body),
                    Answer::Redirect(status, location) => redirect(stream, status, &location),
                    // Keep the socket open (and silent) for the life of the test process.
                    Answer::Hang => held.push(stream),
                    Answer::Drop => drop(stream),
                }
            }
        });
        Self { url, seen }
    }

    pub fn seen(&self) -> Vec<Seen> {
        self.seen.lock().unwrap().clone()
    }

    pub fn paths(&self) -> Vec<String> {
        self.seen().into_iter().map(|s| s.path).collect()
    }
}

fn read_request(stream: &TcpStream) -> Option<Seen> {
    let mut reader = BufReader::new(stream.try_clone().ok()?);
    let mut line = String::new();
    reader.read_line(&mut line).ok()?;
    let mut parts = line.split_whitespace();
    let method = parts.next()?.to_owned();
    let target = parts.next()?.to_owned();
    let (path, query) = target.split_once('?').unwrap_or((&target, ""));
    let mut headers = BTreeMap::new();
    loop {
        let mut header = String::new();
        reader.read_line(&mut header).ok()?;
        if header == "\r\n" || header.is_empty() {
            break;
        }
        if let Some((name, value)) = header.split_once(':') {
            headers.insert(name.trim().to_lowercase(), value.trim().to_owned());
        }
    }
    let length: usize = headers
        .get("content-length")
        .and_then(|v| v.parse().ok())
        .unwrap_or(0);
    let mut body = vec![0; length];
    reader.read_exact(&mut body).ok()?;
    Some(Seen {
        method,
        path: path.to_owned(),
        query: query.to_owned(),
        headers,
        body: String::from_utf8_lossy(&body).into_owned(),
    })
}

fn respond(mut stream: TcpStream, status: u16, body: &Value) {
    let body = body.to_string();
    let content_type = if status >= 400 {
        "application/problem+json"
    } else {
        "application/json"
    };
    let _ = write!(
        stream,
        "HTTP/1.1 {status} X\r\ncontent-type: {content_type}\r\ncontent-length: {}\r\n\
         connection: close\r\n\r\n{body}",
        body.len()
    );
}

fn redirect(mut stream: TcpStream, status: u16, location: &str) {
    let _ = write!(
        stream,
        "HTTP/1.1 {status} X\r\nlocation: {location}\r\ncontent-length: 0\r\n\
         connection: close\r\n\r\n"
    );
}

/// Write `content` to a fresh token file at `path`, closed to group and others (`0600`),
/// as the service mints it.
pub fn write_token_file(path: &std::path::Path, content: &str) {
    let _ = std::fs::remove_file(path);
    std::fs::write(path, content).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600)).unwrap();
    }
}

pub const CAPABILITIES: [&str; 5] = [
    "project.enforce",
    "issues.get",
    "issues.list",
    "ready.list",
    "issues.create",
];

/// A bd 1.3.x (pre-signal) context: no wire-revision members.
pub fn context_v13() -> Value {
    json!({
        "api_version": "v0",
        "bd_version": "1.3.4",
        "schema_version": 1,
        "backend": "dolt",
        "dolt_mode": "server",
        "database": "scratch",
        "project_id": "expected",
        "capabilities": CAPABILITIES,
    })
}

/// A bd 1.4.0 context: the 1.3 members plus the wire-revision signal and the 1.4
/// operations.
pub fn context_v14(floor: i64, revision: i64) -> Value {
    let mut context = context_v13();
    let mut capabilities: Vec<Value> = CAPABILITIES.iter().map(|c| json!(c)).collect();
    capabilities.extend(["issues.batchGet", "blocked.list", "issues.heartbeat"].map(|c| json!(c)));
    set(&mut context, "bd_version", json!("1.4.0"));
    set(&mut context, "wire_revision", json!(revision));
    set(&mut context, "min_client_wire_revision", json!(floor));
    set(&mut context, "capabilities", Value::Array(capabilities));
    context
}

/// `object[key] = value`, without the panicking index operator.
pub fn set(object: &mut Value, key: &str, value: Value) {
    object
        .as_object_mut()
        .unwrap()
        .insert(key.to_owned(), value);
}

/// `object` with `key` set to `value`.
pub fn with(mut object: Value, key: &str, value: Value) -> Value {
    set(&mut object, key, value);
    object
}

pub fn problem(status: u16, code: &str) -> Value {
    json!({"status": status, "title": "Refused", "code": code, "request_id": "r1"})
}

pub fn empty_page() -> Value {
    json!({"items": [], "has_more": false})
}

/// A handler for a negotiating service serving `context`, answering every other path with
/// an empty page.
pub fn serving(context: Value) -> impl Fn(&Seen) -> Answer + Send + Sync + 'static {
    move |seen: &Seen| match seen.path.as_str() {
        "/healthz" => Answer::Json(200, json!({"status": "ok"})),
        "/v0/beads/context" => Answer::Json(200, context.clone()),
        _ => Answer::Json(200, empty_page()),
    }
}
