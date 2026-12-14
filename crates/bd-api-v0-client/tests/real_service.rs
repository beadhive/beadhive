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
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::path::{Path, PathBuf};

use bd_api_v0_client::discovery::HiveService;
use bd_api_v0_client::session::{Endpoint, ExpectedContext, Session, SessionError};
use bd_api_v0_client::types;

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
