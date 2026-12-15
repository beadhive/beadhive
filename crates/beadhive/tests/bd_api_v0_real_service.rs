//! OPT-IN: the session layer against a real `bd serve` on a FRESH disposable store,
//! inside the test-bd lane only (`just test-bd-next-rust`, `scripts/test_bd_next.py`
//! `--rust`). Every test is `#[ignore]`d, so `cargo test` never runs one; the lane runs
//! this binary with `--ignored` inside the isolation fence, after it has created the
//! store and its two services and exported where they are:
//!
//! - `BEADS_V13_URL`: a plain loopback `bd serve` with no token;
//! - `BEADS_V13_AUTH_URL` / `BEADS_V13_AUTH_TOKEN`: the supervised one,
//!   token-authenticated (a planted dummy token minted for the run);
//! - `BEADS_V13_PROJECT_ID`, `BEADS_V13_DATABASE`, `BEADS_V13_WORKSPACE` (the store);
//! - `BEADS_SERVICE_DIR`: where the supervised service published its endpoint record.
//!
//! A test run outside the fence (`BH_HERMETIC_FENCE` unset) or without those variables
//! fails instead of reaching for any other service. `BH_TEST_BD_EXPECT_VERSION` (set by
//! the lane) is the bd version the services must report: `1.4.0` on the test binary,
//! `1.3.4` on the `--against production` control run, and the assertions follow the
//! version.
//!
//! The last case (`zz_...`) is the byte-for-byte check behind the native bd reads' API
//! route (`crates/beadhive/src/native/ops/beads_api.rs`, bh-avrqlz): each read that route
//! serves, printed by `bd --json` and rebuilt from the service's bytes the way the route
//! rebuilds them.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::path::{Path, PathBuf};

use beadhive::bd_api_v0::discovery::HiveService;
use beadhive::bd_api_v0::session::{Endpoint, ExpectedContext, Session, SessionError};
use beadhive::bd_api_v0::{types, ClientInfo};

struct Lane {
    url: String,
    auth_url: String,
    token: String,
    project_id: String,
    database: String,
    workspace: PathBuf,
    service_dir: PathBuf,
    version: String,
}

fn var(name: &str) -> String {
    std::env::var(name)
        .ok()
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| {
            panic!("{name} is unset: run this through the test-bd lane (just test-bd-next-rust)")
        })
}

fn lane() -> Lane {
    assert_eq!(
        std::env::var("BH_HERMETIC_FENCE").as_deref(),
        Ok("1"),
        "refusing to run outside the isolation fence: use just test-bd-next-rust"
    );
    Lane {
        url: var("BEADS_V13_URL"),
        auth_url: var("BEADS_V13_AUTH_URL"),
        token: var("BEADS_V13_AUTH_TOKEN"),
        project_id: var("BEADS_V13_PROJECT_ID"),
        database: var("BEADS_V13_DATABASE"),
        workspace: PathBuf::from(var("BEADS_V13_WORKSPACE")),
        service_dir: PathBuf::from(var("BEADS_SERVICE_DIR")),
        version: var("BH_TEST_BD_EXPECT_VERSION"),
    }
}

impl Lane {
    fn expected(&self) -> ExpectedContext {
        ExpectedContext::new(&self.project_id, &self.database)
    }

    fn is_1_4(&self) -> bool {
        !self.version.starts_with("1.3.")
    }
}

#[tokio::test]
#[ignore = "opt-in: the test-bd lane (just test-bd-next-rust)"]
async fn negotiation_with_a_real_service_reads_and_gates_by_version() {
    let lane = lane();
    let session = Session::open(Endpoint::new(&lane.url, None).unwrap(), &lane.expected())
        .await
        .unwrap();
    let context = session.context();
    assert_eq!(context.api_version, "v0");
    assert!(
        context.bd_version.contains(&lane.version),
        "{} vs {}",
        context.bd_version,
        lane.version
    );
    assert_eq!(
        (context.project_id.as_str(), context.database.as_str()),
        (&*lane.project_id, &*lane.database)
    );

    let ready = session
        .read("ready.list", |c| c.list_ready_work().limit(5_u64).send())
        .await
        .unwrap();
    assert!(ready.items.len() <= 5);
    let issues = session
        .read("issues.list", |c| c.list_issues().limit(5_u64).send())
        .await
        .unwrap();
    assert!(issues.items.len() <= 5);
    let missing = session
        .read("issues.get", |c| c.get_issue().id("bdn-nope").send())
        .await
        .unwrap_err();
    assert!(
        matches!(missing, SessionError::ServiceProblem(ref p) if p.status == 404),
        "{missing:?}"
    );

    let batch = session
        .read_gated("issues.batchGet", |c| {
            c.batch_get_issues()
                .body(types::BatchGetIssuesRequest {
                    ids: vec!["bdn-nope".into()],
                })
                .send()
        })
        .await;
    if lane.is_1_4() {
        assert!(session.server_wire_revision().is_some_and(|r| r >= 2));
        assert_eq!(batch.unwrap().missing, ["bdn-nope"]);
    } else {
        assert_eq!(session.server_wire_revision(), None);
        assert_eq!(session.wire_revision(), 1);
        assert!(batch.unwrap_err().is_cli_compatibility_required());
    }
}

#[tokio::test]
#[ignore = "opt-in: the test-bd lane (just test-bd-next-rust)"]
async fn a_real_service_for_another_project_fails_before_any_read() {
    let lane = lane();
    let wrong = ExpectedContext::new("not-this-project", &lane.database);
    let error = Session::open(Endpoint::new(&lane.url, None).unwrap(), &wrong)
        .await
        .unwrap_err();
    assert!(
        matches!(error, SessionError::IncompatibleService(_)),
        "{error:?}"
    );
    assert!(error.to_string().contains("identity mismatch"), "{error}");
    let more = lane
        .expected()
        .requiring(["issues.get", "no.such.capability"]);
    let error = Session::open(Endpoint::new(&lane.url, None).unwrap(), &more)
        .await
        .unwrap_err();
    assert!(
        matches!(error, SessionError::CapabilityMissing { .. }),
        "{error:?}"
    );
}

#[tokio::test]
#[ignore = "opt-in: the test-bd lane (just test-bd-next-rust)"]
async fn the_authenticated_service_needs_its_bearer_token() {
    let lane = lane();
    let session = Session::open(
        Endpoint::new(&lane.auth_url, Some(lane.token.clone())).unwrap(),
        &lane.expected(),
    )
    .await
    .unwrap();
    assert_eq!(session.context().project_id, lane.project_id);
    let refused = Session::open(
        Endpoint::new(&lane.auth_url, None).unwrap(),
        &lane.expected(),
    )
    .await
    .unwrap_err();
    assert!(
        matches!(refused, SessionError::ServiceNotReady(_)),
        "{refused:?}"
    );
    assert!(!refused.to_string().contains(&lane.token));
}

#[tokio::test]
#[ignore = "opt-in: the test-bd lane (just test-bd-next-rust)"]
async fn discovery_finds_the_supervised_services_endpoint_record() {
    let lane = lane();
    // The lane's owner published the record for workspace `test-bd-next:<store>` into its own
    // service directory (not under a BH_HOME); the identity is read from the store's
    // metadata.
    let mut service =
        HiveService::for_hive(Path::new("/nonexistent"), "unused", &lane.workspace).unwrap();
    service.workspace = format!("test-bd-next:{}", lane.workspace.display());
    service.service_dir.clone_from(&lane.service_dir);
    assert_eq!(service.project_id, lane.project_id);
    assert_eq!(service.database, lane.database);

    let session = service
        .open_session(["issues.get", "ready.list"])
        .await
        .unwrap();
    assert!(session.endpoint().url().starts_with("http://127.0.0.1:"));
    assert!(session.endpoint().has_token());
    assert_eq!(session.endpoint().url(), lane.auth_url);
}

// ---- bd and the API print the same routed reads (bh-avrqlz)
// ------------------------------------------------------------------

/// `bd` in the lane's store: exit code, stdout, stderr.
fn bd_in(workspace: &Path, args: &[&str]) -> (i32, Vec<u8>, Vec<u8>) {
    let out = std::process::Command::new("bd")
        .current_dir(workspace)
        .args(args)
        .output()
        .unwrap();
    (out.status.code().unwrap_or(-1), out.stdout, out.stderr)
}

/// `bd create <title> <extra> --json`'s id, or `None` when this bd refuses that kind.
fn created(workspace: &Path, title: &str, extra: &[&str]) -> Option<String> {
    let mut args = vec!["create", title];
    args.extend_from_slice(extra);
    args.push("--json");
    let (code, stdout, stderr) = bd_in(workspace, &args);
    if code != 0 {
        eprintln!("bd {args:?}: {}", String::from_utf8_lossy(&stderr));
        return None;
    }
    Some(id_of(&stdout))
}

/// The `id` of a `bd ... --json` object.
fn id_of(stdout: &[u8]) -> String {
    let value: serde_json::Value = serde_json::from_slice(stdout).unwrap();
    value
        .get("id")
        .and_then(serde_json::Value::as_str)
        .unwrap()
        .to_string()
}

/// Go's `json.Indent(dst, src, "", "  ")`, string tokens copied verbatim: the recipe
/// `crates/beadhive/src/native/ops/beads_api.rs` (`go_indent`) applies to the service's
/// bytes.
fn go_indent(src: &str) -> String {
    let mut out = String::new();
    let (mut depth, mut need_indent, mut in_string, mut escaped) = (0usize, false, false, false);
    let newline = |out: &mut String, depth: usize| {
        out.push('\n');
        out.push_str(&"  ".repeat(depth));
    };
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
                    depth -= 1;
                    newline(&mut out, depth);
                }
                out.push(c);
            }
            other => out.push(other),
        }
    }
    out
}

type Members = std::collections::BTreeMap<String, Box<serde_json::value::RawValue>>;

/// What the route asks the service for a read.
enum Shape {
    /// `GET /v0/beads/issues/<id>`, printed as `[<issue>]`.
    Show(String),
    /// The same with `include_comments=true`, printed as its `comments` (absent: `[]`).
    Comments(String),
    /// `GET /v0/beads/issues?<query>` paged to `limit` rows (0: all), printed as the
    /// rows.
    Rows(String, u64),
}

/// The service's answer to `shape`, printed as the route prints it; `None` for a `404`.
async fn api_printed(lane: &Lane, shape: &Shape) -> Option<String> {
    let client = reqwest::Client::new();
    let get = |path: String| {
        let request = client
            .get(format!("{}{path}", lane.url))
            .header("api-version", beadhive::bd_api_v0::Client::api_version())
            .header("bd-wire-revision", "2")
            .header("bd-project-id", &lane.project_id);
        async move {
            let response = request.send().await.unwrap();
            let status = response.status().as_u16();
            (
                status,
                response.text().await.unwrap().trim_end().to_string(),
            )
        }
    };
    let document = match shape {
        Shape::Show(id) | Shape::Comments(id) => {
            let comments = matches!(shape, Shape::Comments(_));
            let query = if comments {
                "?include_comments=true"
            } else {
                ""
            };
            let (status, body) = get(format!("/v0/beads/issues/{id}{query}")).await;
            if status == 404 {
                return None;
            }
            assert_eq!(status, 200, "{body}");
            if comments {
                let issue: Members = serde_json::from_str(&body).unwrap();
                issue
                    .get("comments")
                    .map_or_else(|| "[]".to_string(), |c| c.get().to_string())
            } else {
                format!("[{body}]")
            }
        }
        Shape::Rows(query, limit) => {
            let mut rows: Vec<String> = Vec::new();
            let mut cursor = String::new();
            loop {
                let wanted = if *limit == 0 {
                    0
                } else {
                    limit - rows.len() as u64
                };
                let (status, body) =
                    get(format!("/v0/beads/issues?{query}&limit={wanted}{cursor}")).await;
                assert_eq!(status, 200, "{query}: {body}");
                let page: Members = serde_json::from_str(&body).unwrap();
                let items: Vec<Box<serde_json::value::RawValue>> =
                    serde_json::from_str(page.get("items").unwrap().get()).unwrap();
                rows.extend(items.iter().map(|row| row.get().to_string()));
                let more = page.get("has_more").is_some_and(|m| m.get() == "true");
                let next: Option<String> = page
                    .get("next_cursor")
                    .and_then(|c| serde_json::from_str(c.get()).ok());
                match next {
                    Some(token) if more && (*limit == 0 || (rows.len() as u64) < *limit) => {
                        cursor = format!("&cursor={token}");
                    }
                    _ => break,
                }
            }
            format!("[{}]", rows.join(","))
        }
    };
    Some(format!("{}\n", go_indent(&document)))
}

#[tokio::test]
#[ignore = "opt-in: the test-bd lane (just test-bd-next-rust)"]
#[allow(clippy::too_many_lines)]
async fn zz_bd_and_the_api_print_the_same_routed_reads() {
    // Last (`zz`): it adds rows to the lane's store and sets, then unsets, `list.limit`.
    let lane = lane();
    let ws = lane.workspace.clone();
    let bd = |args: &[&str]| bd_in(&ws, args);
    let a = created(
        &ws,
        "Alpha <tag> & \"q\" é",
        &[
            "-d",
            "desc with <b> & ü\nline2",
            "-l",
            "zeta,alpha",
            "-p",
            "1",
        ],
    )
    .unwrap();
    let b = created(&ws, "Beta alpha closed", &["-t", "bug", "-p", "3"]).unwrap();
    let e = created(&ws, "Epsilon epic", &["-t", "epic"]).unwrap();
    assert_eq!(bd(&["comments", "add", &a, "first comment <x>"]).0, 0);
    assert_eq!(bd(&["close", &b, "--reason", "done"]).0, 0);
    let (code, gate, stderr) = bd(&[
        "gate",
        "create",
        "--blocks",
        &e,
        "--title",
        "Gate kindzz alpha",
        "--json",
    ]);
    assert_eq!(code, 0, "{}", String::from_utf8_lossy(&stderr));
    let gate = id_of(&gate);
    let wisp = created(&ws, "Wisp kindzz alpha", &["--ephemeral"]).unwrap();
    let template = created(
        &ws,
        "Template kindzz alpha",
        &["-t", "epic", "-l", "template"],
    )
    .unwrap();
    // The infrastructure kinds bd accepts out of the box, if any (they differ by version).
    let infra: Vec<String> = ["agent", "role", "message"]
        .iter()
        .filter_map(|kind| created(&ws, &format!("Infra {kind} kindzz alpha"), &["-t", kind]))
        .collect();
    assert!(!infra.is_empty(), "bd accepted no infrastructure kind");
    let kinds: Vec<&String> = [&gate, &wisp, &template]
        .into_iter()
        .chain(&infra)
        .collect();
    for i in 0..60 {
        let priority = (i % 3 + 1).to_string();
        created(&ws, &format!("Bulk item {i} alpha"), &["-p", &priority]).unwrap();
    }
    let prefix = a.get(..a.len() - 1).unwrap();

    let search = "all=true&include_gates=true&include_ephemeral=true&include_templates=true\
                  &include_infra=true&sort=priority";
    let q = |text: &str| Shape::Rows(format!("q={}&{search}", text.replace(' ', "%20")), 50);
    let argv = |words: &[&str]| -> Vec<String> {
        words
            .iter()
            .map(|w| (*w).to_string())
            .chain(["--json".to_string()])
            .collect()
    };
    let rows = |query: &str, limit| Shape::Rows(query.to_string(), limit);
    let mut routed: Vec<(Vec<String>, Shape)> = vec![
        (argv(&["list", "--all"]), rows("sort=priority&all=true", 0)),
        (argv(&["list", "-n", "0"]), rows("sort=priority", 0)),
        (argv(&["list", "-n", "7"]), rows("sort=priority", 7)),
        (
            argv(&["list", "--all", "-n", "3"]),
            rows("sort=priority&all=true", 3),
        ),
        (argv(&["list", "--limit=100"]), rows("sort=priority", 100)),
        (argv(&["search", "alpha"]), q("alpha")),
        (argv(&["search", "kindzz"]), q("kindzz")),
        (argv(&["search", "item 5"]), q("item 5")),
        (argv(&["search", "nomatchzzz"]), q("nomatchzzz")),
        (argv(&["search", prefix]), q(prefix)),
        (argv(&["comments", &a]), Shape::Comments(a.clone())),
        (argv(&["comments", &e]), Shape::Comments(e.clone())),
    ];
    for id in [&a, &b, &e].into_iter().chain(kinds.iter().copied()) {
        routed.push((argv(&["show", id]), Shape::Show(id.clone())));
    }
    // `list.limit` is bd's own window for a bare `list`: the route leaves that read to bd,
    // and `--all` (the route's `limit=0`) is not narrowed by it.
    assert_eq!(bd(&["config", "set", "list.limit", "5"]).0, 0);
    let search_ok = lane.is_1_4();
    let mut differ = Vec::new();
    for (argv, shape) in &routed {
        if argv.first().map(String::as_str) == Some("search") && !search_ok {
            continue; // 1.3 has no `issues.list.search`: the route keeps bd.
        }
        let words: Vec<&str> = argv.iter().map(String::as_str).collect();
        let (code, stdout, stderr) = bd(&words);
        assert_eq!(code, 0, "{argv:?}: {}", String::from_utf8_lossy(&stderr));
        let cli = String::from_utf8(stdout).unwrap();
        let api = api_printed(&lane, shape).await.expect("found");
        if cli != api {
            differ.push(format!("{argv:?}\n--- bd\n{cli}--- api\n{api}"));
        }
    }
    if search_ok {
        // `bd search` finds every kind, and the API needs the `include_*` parameters to.
        let (_, found, _) = bd(&["search", "kindzz", "--json"]);
        let found = String::from_utf8(found).unwrap();
        for id in &kinds {
            assert!(
                found.contains(&format!("\"id\": \"{id}\"")),
                "{id} not in {found}"
            );
        }
        let narrow = Shape::Rows("q=kindzz&all=true&sort=priority".to_string(), 50);
        assert_ne!(api_printed(&lane, &narrow).await.unwrap(), found);
    }
    let (_, bare, _) = bd(&["list", "--json"]);
    let bare: Vec<serde_json::Value> = serde_json::from_slice(&bare).unwrap();
    assert_eq!(bare.len(), 5, "bd list --json honours list.limit");
    assert_eq!(bd(&["config", "unset", "list.limit"]).0, 0);
    // A miss and a partial id: the service has neither; the route asks bd (`404 not_found`).
    for id in ["bdn-zzzz", prefix] {
        assert_eq!(
            api_printed(&lane, &Shape::Show(id.into())).await,
            None,
            "{id}"
        );
    }
    assert!(
        differ.is_empty(),
        "{} differ:\n{}",
        differ.len(),
        differ.join("\n")
    );
}
