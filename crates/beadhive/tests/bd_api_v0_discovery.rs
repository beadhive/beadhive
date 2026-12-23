//! Endpoint discovery against a published endpoint record and a loopback mock service: a
//! running hive's record is found and verified; an absent, stale, foreign or non-loopback
//! record, a dead process and a silent service are each refused, naming the start
//! command. Mirrors the Python `beadhive_beads_client.service.status` / `resolve`.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod bd_api_v0_support;

use std::path::{Path, PathBuf};

use bd_api_v0_support::{context_v14, serving, with, Answer, Mock};
use beadhive::bd_api_v0::discovery::{self, EndpointRecord, HiveService, ServiceState};
use beadhive::bd_api_v0::session::SessionError;
use serde_json::{json, Value};

const HIVE: &str = "github/org/repo";
const TOKEN: &str = "planted-dummy-token";

/// A fresh scratch directory under cargo's per-target temp dir (never /tmp).
fn scratch(name: &str) -> PathBuf {
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR"))
        .join("discovery")
        .join(name);
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// A server-mode hive clone at `<root>/repo` with its metadata, and its service under
/// `<root>/home`.
fn hive(root: &Path) -> HiveService {
    let main = root.join("repo");
    std::fs::create_dir_all(main.join(".beads")).unwrap();
    std::fs::write(
        main.join(".beads").join("metadata.json"),
        json!({"dolt_mode": "server", "project_id": "expected", "dolt_server_database": "scratch",
               "dolt_database": "beads"})
        .to_string(),
    )
    .unwrap();
    HiveService::for_hive(&root.join("home"), HIVE, &main).unwrap()
}

/// The record a running owner publishes for `service`, bound to `url`'s port, for this
/// test process (alive, same incarnation), with a token file holding the planted dummy
/// token.
fn record(service: &HiveService, url: &str) -> Value {
    std::fs::create_dir_all(&service.service_dir).unwrap();
    let token_file = service.service_dir.join("token");
    bd_api_v0_support::write_token_file(&token_file, &format!("{TOKEN}\n"));
    let port: u16 = url.rsplit(':').next().unwrap().parse().unwrap();
    let pid = i64::from(std::process::id());
    json!({
        "schema": 1,
        "workspace": service.workspace,
        "address": "127.0.0.1",
        "port": port,
        "token_file": token_file.to_string_lossy(),
        "project_id": service.project_id,
        "database": service.database,
        "repo_root": service.repo_root.to_string_lossy(),
        "bd_executable": "/opt/bd/bd",
        "bd_version": "1.4.0",
        "pid": pid,
        "process_start": discovery::process_start_token(pid),
        "supervisor": "host-daemon",
        "supervisor_pid": null,
        "started_at": "2026-12-14T00:00:00+00:00",
        "state": "running",
        "stale_reason": "",
    })
}

fn publish(service: &HiveService, record: &Value) {
    std::fs::create_dir_all(&service.service_dir).unwrap();
    std::fs::write(
        service.service_dir.join("endpoint.json"),
        record.to_string(),
    )
    .unwrap();
}

/// An authenticated mock service for the expected hive.
fn authenticated() -> Mock {
    let serve = serving(context_v14(2, 2));
    Mock::start(move |seen| {
        if seen.path != "/healthz"
            && seen.header("authorization") != Some("Bearer planted-dummy-token")
        {
            return Answer::Json(401, bd_api_v0_support::problem(401, "unauthorized"));
        }
        serve(seen)
    })
}

async fn refused(service: &HiveService) -> (ServiceState, String) {
    match service.open_session(["issues.get"]).await.unwrap_err() {
        error @ SessionError::ServiceUnavailable { state, .. } => {
            assert!(error.is_session_unavailable());
            let message = error.to_string();
            assert!(
                message.ends_with("start it with `bh host beads start --hive github/org/repo`"),
                "{message}"
            );
            (state, message)
        }
        other => panic!("{other:?}"),
    }
}

#[test]
fn the_service_dir_is_the_sanitized_hive_key_under_the_runtime_root() {
    let home = Path::new("/home/x/.beadhive");
    assert_eq!(
        discovery::service_dir(home, "github/beadhive/beadhive"),
        home.join("run/beads-serve/github-beadhive-beadhive")
    );
}

#[test]
fn the_hive_identity_comes_from_its_store_metadata() {
    let root = scratch("identity");
    let service = hive(&root);
    assert_eq!(
        (service.project_id.as_str(), service.database.as_str()),
        ("expected", "scratch")
    );
    assert_eq!(
        service.service_dir,
        root.join("home/run/beads-serve/github-org-repo")
    );
    assert_eq!(
        service.start_command,
        "bh host beads start --hive github/org/repo"
    );

    let metadata = root.join("repo/.beads/metadata.json");
    std::fs::write(
        &metadata,
        json!({"dolt_mode": "server", "dolt_database": "beads"}).to_string(),
    )
    .unwrap();
    let service = HiveService::for_hive(&root, HIVE, &root.join("repo")).unwrap();
    assert_eq!(
        (service.project_id.as_str(), service.database.as_str()),
        ("", "beads")
    );
    std::fs::write(&metadata, json!({"dolt_mode": "server"}).to_string()).unwrap();
    let service = HiveService::for_hive(&root, HIVE, &root.join("repo")).unwrap();
    assert_eq!(service.database, "repo");

    for refused in [json!({"dolt_mode": "embedded"}), json!({}), json!("server")] {
        std::fs::write(&metadata, refused.to_string()).unwrap();
        let error = HiveService::for_hive(&root, HIVE, &root.join("repo")).unwrap_err();
        assert!(
            matches!(error, SessionError::HiveNotServable(_)),
            "{refused}: {error:?}"
        );
        assert!(error.is_session_unavailable());
    }
}

#[tokio::test]
async fn a_running_hives_record_is_found_and_verified() {
    let root = scratch("running");
    let service = hive(&root);
    let mock = authenticated();
    publish(&service, &record(&service, &mock.url));

    let session = service.open_session(["issues.get"]).await.unwrap();

    assert_eq!(session.endpoint().url(), mock.url);
    assert!(session.endpoint().has_token());
    assert_eq!(session.context().project_id, "expected");
    let seen = mock.seen();
    assert_eq!(seen.len(), 3);
    assert!(seen
        .iter()
        .skip(1)
        .all(|s| s.header("authorization") == Some("Bearer planted-dummy-token")));
    let record = EndpointRecord::load(&service.service_dir).unwrap().unwrap();
    assert_eq!(record.url(), mock.url);
}

#[tokio::test]
async fn an_absent_or_stale_record_is_refused_without_a_request() {
    let root = scratch("stale");
    let service = hive(&root);
    let mock = authenticated();

    let (state, message) = refused(&service).await;
    assert_eq!(state, ServiceState::Absent);
    assert!(
        message.contains("(absent: no endpoint record is published)"),
        "{message}"
    );

    let live = record(&service, &mock.url);
    for (published, why) in [
        (
            with(live.clone(), "state", json!("stale")),
            "record is marked stale",
        ),
        (
            with(
                with(live.clone(), "state", json!("stale")),
                "stale_reason",
                json!("supervisor exited"),
            ),
            "supervisor exited",
        ),
        (
            with(live.clone(), "pid", json!(999_999_999)),
            "pid 999999999 is gone",
        ),
        (
            with(live.clone(), "process_start", json!("linux:0")),
            "is gone",
        ),
        (
            with(live.clone(), "schema", json!(2)),
            "unsupported endpoint record schema 2",
        ),
        (
            with(live.clone(), "address", json!("10.0.0.7")),
            "not bound to loopback",
        ),
        (with(live.clone(), "port", json!(0)), "port is out of range"),
    ] {
        publish(&service, &published);
        let (state, message) = refused(&service).await;
        assert_eq!(state, ServiceState::Stale, "{message}");
        assert!(message.contains(why), "{why}: {message}");
    }
    std::fs::write(service.service_dir.join("endpoint.json"), "{not json").unwrap();
    assert_eq!(refused(&service).await.0, ServiceState::Stale);
    assert!(mock.seen().is_empty());
}

#[tokio::test]
async fn a_record_for_another_workspace_is_a_mismatch_without_a_request() {
    let root = scratch("mismatch");
    let service = hive(&root);
    let mock = authenticated();
    let live = record(&service, &mock.url);
    for (key, value, label) in [
        ("workspace", json!("github/org/other"), "recorded workspace"),
        ("project_id", json!("other"), "recorded project id"),
        ("database", json!("other"), "recorded database"),
        ("repo_root", json!("/elsewhere"), "recorded repository"),
    ] {
        publish(&service, &with(live.clone(), key, value));
        let (state, message) = refused(&service).await;
        assert_eq!(state, ServiceState::Mismatch);
        assert!(message.contains(label), "{message}");
    }
    assert!(mock.seen().is_empty());
}

#[tokio::test]
async fn a_live_service_that_disagrees_is_a_mismatch_and_a_silent_one_is_unready() {
    let root = scratch("probe");
    let service = hive(&root);

    let foreign = Mock::start(serving(with(
        context_v14(2, 2),
        "project_id",
        json!("other"),
    )));
    publish(&service, &record(&service, &foreign.url));
    let (state, message) = refused(&service).await;
    assert_eq!(state, ServiceState::Mismatch);
    assert!(message.contains("identity mismatch"), "{message}");

    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let closed = format!("http://{}", listener.local_addr().unwrap());
    drop(listener);
    publish(&service, &record(&service, &closed));
    assert_eq!(refused(&service).await.0, ServiceState::Unready);

    // The token is required by the live service: an empty token file is unready, not foreign.
    let mock = authenticated();
    publish(&service, &record(&service, &mock.url));
    bd_api_v0_support::write_token_file(&service.service_dir.join("token"), "\n");
    let (state, message) = refused(&service).await;
    assert_eq!(state, ServiceState::Unready);
    assert!(message.contains("token file unusable"), "{message}");
    assert!(!message.contains(TOKEN));
}
