//! The native bd reads' Beads API route (bh-avrqlz) through the built shim: a hive whose
//! `work.beads.route` selects the API and whose supervised service answers is read over
//! HTTP with NO bd started; the `cli` route, no capable service under ANY route (`api`
//! and an unset route included: these presentation reads always reach bd), the service's
//! `not_found` for an id (bd resolves partial ids and words its own miss), and every read
//! the API cannot answer byte for byte start bd exactly as before.
//!
//! Each case runs the real binary in a scratch world (under cargo's target tmpdir) with a
//! cleared environment and NO runnable payload: a planted dev checkout
//! (`BH_SHIM_DEV_CHECKOUT`) holding only `.venv/lib/python3.12`, which names the
//! interpreter a forwarding port needs (bh-6f57nv) but cannot start, so a delegation
//! shows as the shim's "refusing to run the Python payload" refusal. Each world also has
//! a FAKE `bd` first on `PATH` that logs every start and prints a marker, and an
//! in-process loopback mock of `bd serve` (one thread, one request per connection) whose
//! endpoint record is published where `bh host beads` would put it, naming this test
//! process as the live service pid. The mock answers with
//! bodies written the way bd's Go encoder writes them (compact, `<`-style HTML escapes),
//! and the test checks the shim prints exactly what `bd <verb> --json` prints for them.
//! Nothing waits on a clock: every step is a blocking read of a pipe or a socket.
#![cfg(target_os = "linux")]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::os::unix::ffi::OsStringExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};

/// Logs each start to `$FAKE_BD_LOG` and prints a marker no real answer contains; an id
/// `fx-zzz` is a miss (exit 1).
const FAKE_BD: &str = "#!/bin/sh\necho \"$*\" >> \"$FAKE_BD_LOG\"\ncase \"$*\" in *fx-zzz*) echo \
                       \"fake bd miss: $*\"; exit 1 ;; esac\necho \"fake bd: $*\"\nexit 0\n";

const PROJECT: &str = "proj-planted-1";

/// What `bd search` covers beyond the listing's defaults: every status and every kind.
const SEARCH_EVERY: &str =
    "all=true&include_gates=true&include_ephemeral=true&include_templates=true&include_infra=true";
const DATABASE: &str = "fxdb";
const HIVE_KEY: &str = "github/o/r";
const TOKEN: &str = "planted-dummy-token";

/// An issue body as bd's encoder writes it: compact, HTML-safe escapes, UTF-8 kept.
const ISSUE: &str = r#"{"id":"fx-abc","title":"Alpha \u003ctag\u003e \u0026 \"q\" é","description":"line1\nline2","status":"open","priority":1,"issue_type":"task","created_at":"2026-12-14T13:21:29Z","updated_at":"2026-12-14T13:21:32Z","labels":["alpha","zeta"],"metadata":{"k":"v","n":[1,2.50,{}]},"dependent_count":0,"dependency_count":0,"comment_count":1,"comments_omitted":true,"revision":"8930857248560527787"}"#;

/// `bd show fx-abc --json` for [`ISSUE`] (bd 1.3.4 / 1.4.0: `MarshalIndent` of
/// `[issue]`).
const ISSUE_PRINTED: &str = r#"[
  {
    "id": "fx-abc",
    "title": "Alpha \u003ctag\u003e \u0026 \"q\" é",
    "description": "line1\nline2",
    "status": "open",
    "priority": 1,
    "issue_type": "task",
    "created_at": "2026-12-14T13:21:29Z",
    "updated_at": "2026-12-14T13:21:32Z",
    "labels": [
      "alpha",
      "zeta"
    ],
    "metadata": {
      "k": "v",
      "n": [
        1,
        2.50,
        {}
      ]
    },
    "dependent_count": 0,
    "dependency_count": 0,
    "comment_count": 1,
    "comments_omitted": true,
    "revision": "8930857248560527787"
  }
]
"#;

const WITH_COMMENTS: &str = r#"{"id":"fx-abc","title":"Alpha","status":"open","priority":1,"issue_type":"task","created_at":"2026-12-14T13:21:29Z","updated_at":"2026-12-14T13:21:32Z","comments":[{"id":"c-1","issue_id":"fx-abc","author":"dev","text":"first \u003cx\u003e","created_at":"2026-12-14T13:21:31Z"}],"dependent_count":0,"dependency_count":0,"comment_count":1,"revision":"1"}"#;

const COMMENTS_PRINTED: &str = r#"[
  {
    "id": "c-1",
    "issue_id": "fx-abc",
    "author": "dev",
    "text": "first \u003cx\u003e",
    "created_at": "2026-12-14T13:21:31Z"
  }
]
"#;

fn row(id: &str, priority: u8) -> String {
    format!(
        r#"{{"id":"{id}","title":"Row {id}","status":"open","priority":{priority},"issue_type":"task","created_at":"2026-12-14T13:21:29Z","updated_at":"2026-12-14T13:21:29Z","dependency_count":0,"dependent_count":0,"comment_count":0}}"#
    )
}

fn row_printed(id: &str, priority: u8) -> String {
    format!(
        "  {{\n    \"id\": \"{id}\",\n    \"title\": \"Row {id}\",\n    \"status\": \"open\",\n    \
         \"priority\": {priority},\n    \"issue_type\": \"task\",\n    \"created_at\": \
         \"2026-12-14T13:21:29Z\",\n    \"updated_at\": \"2026-12-14T13:21:29Z\",\n    \
         \"dependency_count\": 0,\n    \"dependent_count\": 0,\n    \"comment_count\": 0\n  }}"
    )
}

// ---- the mock service
// ------------------------------------------------------------------

/// One request the mock saw: `<path>?<query>`.
type Seen = Arc<Mutex<Vec<String>>>;

/// Which bd the mock negotiates as.
#[derive(Clone, Copy)]
enum Bd {
    V13,
    V14,
}

/// How the mock answers the work reads.
#[derive(Clone, Copy)]
enum Reads {
    /// The bodies above, paging a listing in two.
    Serve,
    /// A `500` Problem for every work read.
    Fail,
}

struct Mock {
    port: u16,
    seen: Seen,
}

impl Mock {
    fn start(bd: Bd, reads: Reads) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let seen: Seen = Arc::default();
        let record = Arc::clone(&seen);
        std::thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(stream) = stream else { continue };
                let Some(target) = request_target(&stream) else {
                    continue;
                };
                record.lock().unwrap().push(target.clone());
                let (status, body) = answer(&target, bd, reads);
                respond(stream, status, &body);
            }
        });
        Self { port, seen }
    }

    /// The work requests the mock saw (the handshake left out).
    fn reads(&self) -> Vec<String> {
        self.seen
            .lock()
            .unwrap()
            .iter()
            .filter(|t| {
                !(t.starts_with("/healthz")
                    || t.starts_with("/v0/beads/context")
                    || t.starts_with("/v0/beads/ready"))
            })
            .cloned()
            .collect()
    }
}

fn context(bd: Bd) -> String {
    let mut capabilities = vec!["project.enforce", "issues.get", "issues.list", "ready.list"];
    let (version, revision) = match bd {
        Bd::V13 => ("1.3.4", String::new()),
        Bd::V14 => {
            capabilities.push("issues.list.search");
            (
                "1.4.0",
                r#","wire_revision":2,"min_client_wire_revision":0"#.to_string(),
            )
        }
    };
    let capabilities: Vec<String> = capabilities.iter().map(|c| format!("\"{c}\"")).collect();
    format!(
        r#"{{"api_version":"v0","backend":"dolt","bd_version":"{version}","capabilities":[{}],"database":"{DATABASE}","dolt_mode":"server","project_id":"{PROJECT}","schema_version":1{revision}}}"#,
        capabilities.join(",")
    )
}

fn problem(status: u16, code: &str) -> String {
    format!(
        r#"{{"code":"{code}","detail":"planted","request_id":"r-1","status":{status},"title":"X"}}"#
    )
}

fn answer(target: &str, bd: Bd, reads: Reads) -> (u16, String) {
    let (path, query) = target.split_once('?').unwrap_or((target, ""));
    match path {
        "/healthz" => return (200, r#"{"status":"ok"}"#.to_string()),
        "/v0/beads/context" => return (200, context(bd)),
        "/v0/beads/ready" => return (200, r#"{"items":[],"has_more":false}"#.to_string()),
        _ => {}
    }
    if matches!(reads, Reads::Fail) {
        return (500, problem(500, "internal"));
    }
    match (path, query) {
        ("/v0/beads/issues/fx-abc", "") => (200, ISSUE.to_string()),
        ("/v0/beads/issues/fx-abc", "include_comments=true") => (200, WITH_COMMENTS.to_string()),
        ("/v0/beads/issues", q) if !q.contains("cursor=") => (
            200,
            format!(
                r#"{{"has_more":true,"items":[{},{}],"next_cursor":"c2"}}"#,
                row("fx-aaa", 1),
                row("fx-bbb", 2)
            ),
        ),
        ("/v0/beads/issues", _) => (
            200,
            format!(r#"{{"has_more":false,"items":[{}]}}"#, row("fx-ccc", 3)),
        ),
        // fx-zzz, and anything else: no such issue.
        _ => (404, problem(404, "not_found")),
    }
}

fn request_target(stream: &TcpStream) -> Option<String> {
    let mut reader = BufReader::new(stream.try_clone().ok()?);
    let mut line = String::new();
    reader.read_line(&mut line).ok()?;
    let target = line.split_whitespace().nth(1)?.to_owned();
    loop {
        let mut header = String::new();
        reader.read_line(&mut header).ok()?;
        if header == "\r\n" || header.is_empty() {
            break;
        }
    }
    Some(target)
}

fn respond(mut stream: TcpStream, status: u16, body: &str) {
    let kind = if status >= 400 {
        "application/problem+json"
    } else {
        "application/json"
    };
    let _ = write!(
        stream,
        "HTTP/1.1 {status} X\r\ncontent-type: {kind}\r\ncontent-length: {}\r\nconnection: \
         close\r\n\r\n{body}\n",
        body.len() + 1
    );
}

// ---- the world
// -------------------------------------------------------------------------

struct World {
    root: PathBuf,
}

impl World {
    /// A host config naming hive `github/o/r` (prefix `fx`) with `route` (`""`: none set,
    /// the `api` default), its server-mode clone under the workspace, and a fake bd.
    fn new(name: &str, route: &str) -> Self {
        let root = Path::new(env!("CARGO_TARGET_TMPDIR"))
            .join("native-beads-api")
            .join(name);
        let _ = fs::remove_dir_all(&root);
        for dir in [
            "bh",
            "home",
            "bin",
            "ws/github/o/r/.beads",
            "checkout/.venv/lib/python3.12",
        ] {
            fs::create_dir_all(root.join(dir)).unwrap();
        }
        let root = root.canonicalize().unwrap();
        let work = if route.is_empty() {
            String::new()
        } else {
            format!("  work:\n    beads:\n      route: {route}\n")
        };
        let config = format!(
            "schema_version: 1\npassthrough:\n  bd_enabled: true\nmanaged_repos:\n- provider: \
             github\n  org: o\n  repo: r\n  prefix: fx\n  kind: personal\n{work}"
        );
        support::writing(|| fs::write(root.join("bh/config.yaml"), config)).unwrap();
        support::writing(|| {
            fs::write(
                root.join("ws/github/o/r/.beads/metadata.json"),
                format!(
                    r#"{{"dolt_mode":"server","project_id":"{PROJECT}","dolt_database":"{DATABASE}"}}"#
                ),
            )
        })
        .unwrap();
        support::write_script(&root.join("bin/bd"), FAKE_BD);
        std::os::unix::fs::symlink(which("git"), root.join("bin/git")).unwrap();
        let init = Command::new("git")
            .args(["init", "-q"])
            .current_dir(root.join("ws/github/o/r"))
            .env("HOME", root.join("home"))
            .status()
            .unwrap();
        assert!(init.success());
        Self { root }
    }

    fn main(&self) -> PathBuf {
        self.root.join("ws/github/o/r")
    }

    /// Publishes `mock` as the hive's running service: this test process is its live pid.
    fn publish(&self, mock: &Mock) {
        let dir = self.root.join("bh/run/beads-serve/github-o-r");
        fs::create_dir_all(&dir).unwrap();
        let token = dir.join("token");
        fs::write(&token, format!("{TOKEN}\n")).unwrap();
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&token, fs::Permissions::from_mode(0o600)).unwrap();
        }
        let pid = i64::from(std::process::id());
        let record = serde_json::json!({
            "schema": 1,
            "workspace": HIVE_KEY,
            "address": "127.0.0.1",
            "port": mock.port,
            "token_file": token.to_string_lossy(),
            "project_id": PROJECT,
            "database": DATABASE,
            "repo_root": self.main().to_string_lossy(),
            "bd_executable": "/opt/bd/bd",
            "bd_version": "1.3.4",
            "pid": pid,
            "process_start": beadhive::bd_api_v0::discovery::process_start_token(pid),
            "supervisor": "host-daemon",
            "supervisor_pid": null,
            "started_at": "2026-12-14T00:00:00+00:00",
            "state": "running",
            "stale_reason": "",
        });
        support::writing(|| fs::write(dir.join("endpoint.json"), record.to_string())).unwrap();
    }

    /// `bh <args>` in the hive's clone, run to the end.
    fn bh(&self, args: &[&str]) -> Ran {
        self.run(self.command(args))
    }

    /// `bh <args>` in the hive's clone with a cleared environment, not yet started.
    fn command(&self, args: &[&str]) -> Command {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_bh"));
        cmd.env_clear()
            .env("PATH", self.root.join("bin"))
            .env("HOME", self.root.join("home"))
            .env("BH_HOME", self.root.join("bh"))
            .env("BH_SKIP_SETUP_CHECK", "1")
            .env("BH_SHIM_DEV_CHECKOUT", self.root.join("checkout"))
            .env("GIT_WORKSPACE", self.root.join("ws"))
            .env("LANG", "C.UTF-8")
            .env("FAKE_BD_LOG", self.root.join("bd.log"))
            .current_dir(self.main())
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .args(args);
        cmd
    }

    /// Runs `cmd` to the end.
    fn run(&self, mut cmd: Command) -> Ran {
        let mut child = support::spawning(|| cmd.spawn()).unwrap();
        let mut stdout = String::new();
        child
            .stdout
            .take()
            .unwrap()
            .read_to_string(&mut stdout)
            .unwrap();
        let mut stderr = String::new();
        child
            .stderr
            .take()
            .unwrap()
            .read_to_string(&mut stderr)
            .unwrap();
        let code = child.wait().unwrap().code();
        let bd = fs::read_to_string(self.root.join("bd.log")).unwrap_or_default();
        let _ = fs::remove_file(self.root.join("bd.log"));
        Ran {
            stdout,
            stderr,
            code,
            bd,
        }
    }
}

impl Drop for World {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn which(name: &str) -> PathBuf {
    let path = std::env::var_os("PATH").unwrap();
    std::env::split_paths(&path)
        .map(|dir| dir.join(name))
        .find(|candidate| candidate.is_file())
        .unwrap_or_else(|| panic!("no {name} on PATH"))
}

#[derive(Debug)]
struct Ran {
    stdout: String,
    stderr: String,
    code: Option<i32>,
    /// What the fake bd logged: one line per start.
    bd: String,
}

impl Ran {
    /// Handed to the payload: the planted checkout's refusal to run it.
    fn delegated(&self) -> bool {
        self.code != Some(0)
            && self
                .stderr
                .starts_with("bh: refusing to run the Python payload")
    }

    /// Answered natively with no bd started.
    fn without_bd(&self) -> &Self {
        assert!(!self.delegated(), "delegated: {self:?}");
        assert_eq!(self.bd, "", "bd was started: {self:?}");
        self
    }

    /// bd was started once with `argv`, and its output is the answer.
    fn ran_bd(&self, argv: &str) {
        assert!(!self.delegated(), "delegated: {self:?}");
        assert_eq!(self.bd, format!("{argv}\n"), "{self:?}");
        assert_eq!(self.stdout, format!("fake bd: {argv}\n"), "{self:?}");
        assert_eq!(self.code, Some(0), "{self:?}");
    }
}

// ---- the cases
// --------------------------------------------------------------------------

#[test]
fn a_reachable_api_answers_the_json_reads_without_starting_bd() {
    let world = World::new("api-up", "api");
    let mock = Mock::start(Bd::V14, Reads::Serve);
    world.publish(&mock);
    for args in [
        &["work", "issue", "fx-abc", "--json"][..],
        &["bd", "show", "fx-abc", "--json"],
    ] {
        let ran = world.bh(args);
        ran.without_bd();
        assert_eq!(
            (ran.stdout.as_str(), ran.stderr.as_str(), ran.code),
            (ISSUE_PRINTED, "", Some(0)),
            "{args:?}"
        );
    }

    let ran = world.bh(&["bd", "comments", "fx-abc", "--json"]);
    ran.without_bd();
    assert_eq!((ran.stdout.as_str(), ran.code), (COMMENTS_PRINTED, Some(0)));

    // `--all` and `-n 0` print every row: the shim follows the cursor to the last page.
    let listed = format!(
        "[\n{},\n{},\n{}\n]\n",
        row_printed("fx-aaa", 1),
        row_printed("fx-bbb", 2),
        row_printed("fx-ccc", 3)
    );
    for args in [
        &["work", "list", "--json", "--all"][..],
        &["bd", "list", "--json", "-n", "0"],
    ] {
        let ran = world.bh(args);
        ran.without_bd();
        assert_eq!(
            (ran.stdout.as_str(), ran.code),
            (listed.as_str(), Some(0)),
            "{args:?}"
        );
    }
    // `-n 2` stops at the window, mid-page.
    let ran = world.bh(&["work", "list", "--json", "-n", "2"]);
    ran.without_bd();
    assert_eq!(
        ran.stdout,
        format!(
            "[\n{},\n{}\n]\n",
            row_printed("fx-aaa", 1),
            row_printed("fx-bbb", 2)
        )
    );

    let ran = world.bh(&["bd", "search", "alpha", "--json"]);
    ran.without_bd();
    assert_eq!((ran.stdout.as_str(), ran.code), (listed.as_str(), Some(0)));

    // The brief reads the same issue over the API.
    let ran = world.bh(&["work", "brief", "fx-abc"]);
    ran.without_bd();
    assert_eq!(ran.code, Some(0), "{ran:?}");
    assert!(
        ran.stdout.starts_with(
            "# fx-abc  Alpha <tag> & \"q\" é\n\n## Requirements / goals\nline1\nline2\n"
        ),
        "{ran:?}"
    );

    assert_eq!(
        mock.reads(),
        [
            "/v0/beads/issues/fx-abc",
            "/v0/beads/issues/fx-abc",
            "/v0/beads/issues/fx-abc?include_comments=true",
            "/v0/beads/issues?sort=priority&all=true&limit=0",
            "/v0/beads/issues?sort=priority&all=true&limit=0&cursor=c2",
            "/v0/beads/issues?sort=priority&limit=0",
            "/v0/beads/issues?sort=priority&limit=0&cursor=c2",
            "/v0/beads/issues?sort=priority&limit=2",
            &format!("/v0/beads/issues?q=alpha&{SEARCH_EVERY}&sort=priority&limit=50"),
            &format!("/v0/beads/issues?q=alpha&{SEARCH_EVERY}&sort=priority&limit=48&cursor=c2"),
            "/v0/beads/issues/fx-abc",
        ]
    );
}

#[test]
fn a_not_found_id_is_read_through_bd_and_a_failed_read_is_reported_never_replayed() {
    let world = World::new("api-miss", "api");
    let mock = Mock::start(Bd::V13, Reads::Serve);
    world.publish(&mock);
    // The service's `404 not_found` is the one answer bd re-reads: its partial-id
    // resolution and its own miss text. `fx-abd` has the full shape and is not an id the
    // service knows; bd may resolve it.
    let ran = world.bh(&["work", "issue", "fx-abd", "--json"]);
    ran.ran_bd(&in_hive(&world, "show fx-abd --json"));
    world
        .bh(&["bd", "comments", "fx-abd", "--json"])
        .ran_bd("comments fx-abd --json");
    let ran = world.bh(&["bd", "show", "fx-zzz", "--json"]);
    assert_eq!(
        (ran.bd.as_str(), ran.stdout.as_str(), ran.code),
        (
            "show fx-zzz --json\n",
            "fake bd miss: show fx-zzz --json\n",
            Some(1)
        ),
        "{ran:?}"
    );
    let ran = world.bh(&["work", "brief", "fx-zzz"]);
    assert_eq!(
        ran.bd,
        format!("{}\n", in_hive(&world, "show fx-zzz --json"))
    );
    assert_eq!(
        (ran.stdout.as_str(), ran.stderr.as_str(), ran.code),
        ("", "✗ no such bead: fx-zzz\n", Some(1))
    );
    assert_eq!(
        mock.reads(),
        [
            "/v0/beads/issues/fx-abd",
            "/v0/beads/issues/fx-abd?include_comments=true",
            "/v0/beads/issues/fx-zzz",
            "/v0/beads/issues/fx-zzz",
        ]
    );

    let failing = World::new("api-fail", "api");
    let mock = Mock::start(Bd::V13, Reads::Fail);
    failing.publish(&mock);
    for args in [
        &["bd", "show", "fx-abc", "--json"][..],
        &["bd", "comments", "fx-abc", "--json"],
        &["work", "list", "--json", "-n", "3"],
        &["work", "brief", "fx-abc"],
    ] {
        let ran = failing.bh(args);
        ran.without_bd();
        assert_eq!(ran.code, Some(1), "{args:?}");
        assert_eq!(ran.stdout, "", "{args:?}");
        assert!(
            ran.stderr
                .starts_with("✗ Beads read failed for github/o/r: Beads 500 internal"),
            "{ran:?}"
        );
    }
}

#[test]
fn reads_the_api_cannot_answer_byte_for_byte_start_bd() {
    let world = World::new("api-shapes", "api");
    let mock = Mock::start(Bd::V13, Reads::Serve);
    world.publish(&mock);
    // A table read, a flag with no API spelling, a partial id, and a 1.4.0-only search on
    // a 1.3 server (decided after the handshake, before any work request).
    world
        .bh(&["work", "issue", "fx-abc"])
        .ran_bd(&in_hive(&world, "show fx-abc"));
    world
        .bh(&["bd", "list", "--json", "--status", "open"])
        .ran_bd("list --json --status open");
    world
        .bh(&["bd", "show", "abc", "--json"])
        .ran_bd("show abc --json");
    world
        .bh(&["bd", "search", "alpha", "--json"])
        .ran_bd("search alpha --json");
    // A list with neither `-n` nor `--all`: bd's window is its own (`list.limit`).
    world
        .bh(&["work", "list", "--json"])
        .ran_bd(&in_hive(&world, "list --json"));
    world.bh(&["bd", "list", "--json"]).ran_bd("list --json");
    assert_eq!(mock.reads(), Vec::<String>::new());
}

/// The argv `bh work <read>` hands bd: `-C <hive main> <words>`.
fn in_hive(world: &World, words: &str) -> String {
    format!("-C {} {words}", world.main().display())
}

#[test]
fn the_cli_route_and_a_fallback_with_no_service_start_bd() {
    let cli = World::new("cli", "cli");
    let mock = Mock::start(Bd::V14, Reads::Serve);
    cli.publish(&mock);
    cli.bh(&["bd", "show", "fx-abc", "--json"])
        .ran_bd("show fx-abc --json");
    let words = in_hive(&cli, "show fx-abc --json");
    cli.bh(&["work", "issue", "fx-abc", "--json"])
        .ran_bd(&words);
    assert_eq!(
        mock.seen.lock().unwrap().len(),
        0,
        "the cli route opened a session"
    );

    // No endpoint record at all: the fallback route starts bd.
    let fallback = World::new("fallback", "api+cli-fallback");
    fallback
        .bh(&["bd", "show", "fx-abc", "--json"])
        .ran_bd("show fx-abc --json");
    let words = in_hive(&fallback, "list --json --all");
    fallback
        .bh(&["work", "list", "--json", "--all"])
        .ran_bd(&words);
}

#[test]
fn no_capable_service_reads_through_bd_under_the_api_and_the_unset_route() {
    for (name, route) in [("api-down", "api"), ("unset-down", "")] {
        // No endpoint record at all, then a record whose port refuses the handshake.
        let world = World::new(name, route);
        check_reads_through_bd(&world);
        let closed = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = closed.local_addr().unwrap().port();
        drop(closed);
        world.publish(&Mock {
            port,
            seen: Arc::default(),
        });
        check_reads_through_bd(&world);
    }
}

fn check_reads_through_bd(world: &World) {
    world
        .bh(&["bd", "show", "fx-abc", "--json"])
        .ran_bd("show fx-abc --json");
    world
        .bh(&["work", "issue", "fx-abc", "--json"])
        .ran_bd(&in_hive(world, "show fx-abc --json"));
    world
        .bh(&["work", "list", "--json", "--all"])
        .ran_bd(&in_hive(world, "list --json --all"));
    let ran = world.bh(&["work", "brief", "fx-zzz"]);
    assert_eq!(
        ran.bd,
        format!("{}\n", in_hive(world, "show fx-zzz --json"))
    );
    assert_eq!(
        (ran.stdout.as_str(), ran.stderr.as_str(), ran.code),
        ("", "✗ no such bead: fx-zzz\n", Some(1))
    );
}

/// A fake bd that records the environment it was exec'd with, then answers as bd would
/// for the reads below.
const ENV_BD: &str =
    "#!/bin/sh\n/bin/cat \"/proc/$$/environ\" > \"$FAKE_BD_ENV\"\necho '[{\"id\":\"fx-abc\",\
                      \"title\":\"T\",\"status\":\"open\",\"issue_type\":\"task\"}]'\n";

/// bd's own auto-push is an unfenced pusher, so every bd the shim starts gets
/// `BD_DOLT_AUTO_PUSH=false`, as `engine.no_auto_push_env` gives Python's (bh-qai376):
/// whatever the caller's environment says, and with every other variable as it was.
#[test]
fn every_native_bd_gets_auto_push_false_and_otherwise_the_callers_environment() {
    let world = World::new("auto-push", "cli");
    support::write_script(&world.root.join("bin/bd"), ENV_BD);
    let seen = world.root.join("bd.env");
    let runs: [&[&str]; 8] = [
        &["bd", "show", "fx-abc", "--json"],
        &["--hive", "fx", "bd", "show", "fx-abc", "--json"],
        &["-a", "bd", "list", "--json"],
        &["work", "issue", "fx-abc", "--json"],
        &["work", "issue", "fx-abc"],
        &["work", "brief", "fx-abc"],
        &["work", "list"],
        &["work", "ready"],
    ];
    let mut problems = Vec::new();
    for args in runs {
        for caller in [None, Some("true"), Some("false"), Some("")] {
            let _ = fs::remove_file(&seen);
            let mut cmd = world.command(args);
            cmd.env("FAKE_BD_ENV", &seen)
                .env("PLANTED_OTHER", "planted value");
            if let Some(value) = caller {
                cmd.env("BD_DOLT_AUTO_PUSH", value);
            }
            let mut expected: BTreeMap<OsString, OsString> = cmd
                .get_envs()
                .filter_map(|(k, v)| Some((k.to_owned(), v?.to_owned())))
                .collect();
            expected.insert("BD_DOLT_AUTO_PUSH".into(), "false".into());
            let ran = world.run(cmd);
            assert!(!ran.delegated(), "{args:?}: {ran:?}");
            let block = fs::read(&seen)
                .unwrap_or_else(|err| panic!("{args:?}: bd did not start ({err}): {ran:?}"));
            let got: BTreeMap<OsString, OsString> = block
                .split(|byte| *byte == 0)
                .filter(|pair| !pair.is_empty())
                .map(|pair| {
                    let mut parts = pair.splitn(2, |byte| *byte == b'=');
                    let name = parts.next().unwrap_or_default().to_vec();
                    let value = parts.next().unwrap().to_vec();
                    (OsString::from_vec(name), OsString::from_vec(value))
                })
                .collect();
            if got != expected {
                // Names only: a value is never printed.
                let differ: std::collections::BTreeSet<_> = got
                    .keys()
                    .chain(expected.keys())
                    .filter(|name| got.get(*name) != expected.get(*name))
                    .collect();
                problems.push(format!("{args:?} caller {caller:?}: {differ:?} differ"));
            }
        }
    }
    assert!(problems.is_empty(), "{}", problems.join("\n"));
}
