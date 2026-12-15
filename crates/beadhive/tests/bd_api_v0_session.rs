//! The session layer against a loopback mock `bd serve`, as bd 1.3 and as bd 1.4: the
//! negotiation order and headers, the refusals that come before any work read, the typed
//! errors a caller routes, and auth. Mirrors
//! packages/beadhive-beads-client/tests/test_session.py.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod bd_api_v0_support;

use bd_api_v0_support::{
    context_v13, context_v14, problem, serving, set, write_token_file, Answer, Mock,
};
use beadhive::bd_api_v0::session::{
    Endpoint, ExpectedContext, Session, SessionError, CLIENT_WIRE_REVISION,
};
use serde_json::json;

const HANDSHAKE: [&str; 2] = ["/healthz", "/v0/beads/context"];
const NEGOTIATION: [&str; 3] = ["/healthz", "/v0/beads/context", "/v0/beads/ready"];

fn expected() -> ExpectedContext {
    ExpectedContext::new("expected", "scratch")
}

async fn open(mock: &Mock) -> Result<Session, SessionError> {
    Session::open(Endpoint::new(&mock.url, None).unwrap(), &expected()).await
}

#[tokio::test]
async fn negotiation_as_bd_1_3_and_1_4_sends_both_headers_and_reads() {
    for (context, server_revision, negotiated) in [
        (context_v13(), None, 1),
        (context_v14(2, 2), Some(2), 2),
        (context_v14(2, 3), Some(3), 3),
    ] {
        let mock = Mock::start(serving(context));
        let session = open(&mock).await.unwrap();
        assert_eq!(session.server_wire_revision(), server_revision);
        assert_eq!(session.wire_revision(), negotiated);
        assert_eq!(session.is_pre_signal(), server_revision.is_none());
        assert_eq!(session.context().project_id, "expected");

        let page = session
            .read("issues.list", |c| c.list_issues().limit(2_u64).send())
            .await
            .unwrap();
        assert!(page.items.is_empty());

        let seen = mock.seen();
        let paths: Vec<&str> = seen.iter().map(|s| s.path.as_str()).collect();
        assert_eq!(paths, [&NEGOTIATION[..], &["/v0/beads/issues"]].concat());
        assert_eq!(seen.get(2).unwrap().query, "limit=1");
        assert_eq!(seen.get(3).unwrap().query, "limit=2");
        // Every request declares the client's revision, the handshake included.
        assert_eq!(CLIENT_WIRE_REVISION, 2);
        assert!(seen
            .iter()
            .all(|s| s.header("bd-wire-revision") == Some("2")));
        // The project stamp follows the handshake, which is where the id is learned.
        assert!(seen
            .iter()
            .take(2)
            .all(|s| s.header("bd-project-id").is_none()));
        assert!(seen
            .iter()
            .skip(2)
            .all(|s| s.header("bd-project-id") == Some("expected")));
        assert!(seen.iter().all(|s| s.header("authorization").is_none()));
    }
}

#[tokio::test]
async fn a_wrong_identity_or_version_fails_before_any_read() {
    let mut cases = Vec::new();
    for context in [context_v13(), context_v14(2, 2)] {
        let mut project = context.clone();
        set(&mut project, "project_id", json!("other"));
        let mut database = context.clone();
        set(&mut database, "database", json!("other"));
        let mut api = context.clone();
        set(&mut api, "api_version", json!("v1"));
        let mut old = context.clone();
        set(&mut old, "bd_version", json!("1.2.9"));
        let mut new = context.clone();
        set(&mut new, "bd_version", json!("2.0.0"));
        cases.extend([
            (project, "identity mismatch"),
            (database, "identity mismatch"),
            (api, "API or release version unsupported"),
            (old, "API or release version unsupported"),
            (new, "API or release version unsupported"),
        ]);
    }
    for (context, message) in cases {
        let mock = Mock::start(serving(context));
        let error = open(&mock).await.unwrap_err();
        assert!(
            matches!(error, SessionError::IncompatibleService(_)),
            "{error:?}"
        );
        assert!(error.to_string().contains(message), "{error}");
        assert!(error.is_session_unavailable());
        assert_eq!(mock.paths(), HANDSHAKE);
    }
}

#[tokio::test]
async fn an_expected_repo_root_must_match_the_context() {
    let mut context = context_v14(2, 2);
    set(&mut context, "repo_root", json!("/srv/hive"));
    let mock = Mock::start(serving(context));
    let mut wrong = expected();
    wrong.repo_root = Some("/srv/other".into());
    let endpoint = Endpoint::new(&mock.url, None).unwrap();
    let error = Session::open(endpoint.clone(), &wrong).await.unwrap_err();
    assert!(
        error.to_string().contains("repository identity mismatch"),
        "{error}"
    );
    let mut right = expected();
    right.repo_root = Some("/srv/hive".into());
    assert!(Session::open(endpoint, &right).await.is_ok());
}

#[tokio::test]
async fn a_server_floor_above_the_client_revision_fails_before_any_read() {
    let mock = Mock::start(serving(context_v14(3, 3)));
    let error = open(&mock).await.unwrap_err();
    match &error {
        SessionError::WireRevisionUnsupported { message, problem } => {
            assert!(message.contains("floor 3"), "{message}");
            assert!(problem.is_none());
        }
        other => panic!("{other:?}"),
    }
    assert!(error.is_session_unavailable());
    assert_eq!(mock.paths(), HANDSHAKE);
}

#[tokio::test]
async fn a_wire_revision_refusal_keeps_the_problem() {
    let mut refusal = problem(400, "invalid_argument");
    set(&mut refusal, "param", json!("Bd-Wire-Revision"));
    set(&mut refusal, "reason", json!("wire_revision_unsupported"));
    set(&mut refusal, "min_wire_revision", json!(3));
    set(&mut refusal, "wire_revision", json!(4));
    let mock = Mock::start(move |seen| match seen.path.as_str() {
        "/healthz" => Answer::Json(200, json!({"status": "ok"})),
        _ => Answer::Json(400, refusal.clone()),
    });
    match open(&mock).await.unwrap_err() {
        SessionError::WireRevisionUnsupported { message, problem } => {
            assert!(message.contains("floor 3"), "{message}");
            assert_eq!(problem.unwrap().min_wire_revision, Some(3));
        }
        other => panic!("{other:?}"),
    }
}

#[tokio::test]
async fn a_context_with_half_the_wire_signal_or_a_bad_type_is_refused() {
    let mut half = context_v13();
    set(&mut half, "wire_revision", json!(2));
    let mut text = context_v14(2, 2);
    set(&mut text, "wire_revision", json!("2"));
    let mut shape = context_v13();
    shape.as_object_mut().unwrap().remove("project_id");
    for (context, message) in [
        (half, "carries only wire_revision"),
        (text, "not an integer"),
        (shape, "unexpected shape"),
        (json!(["not", "an", "object"]), "unexpected shape"),
    ] {
        let mock = Mock::start(serving(context));
        let error = open(&mock).await.unwrap_err();
        assert!(
            matches!(error, SessionError::IncompatibleService(_)),
            "{error:?}"
        );
        assert!(error.to_string().contains(message), "{error}");
    }
}

#[tokio::test]
async fn a_missing_required_capability_fails_the_session_before_any_read() {
    let mock = Mock::start(serving(context_v13()));
    let wanted = expected().requiring(["issues.get", "issues.batchGet", "blocked.list"]);
    let error = Session::open(Endpoint::new(&mock.url, None).unwrap(), &wanted)
        .await
        .unwrap_err();
    match &error {
        SessionError::CapabilityMissing { capabilities } => {
            assert_eq!(capabilities, &["blocked.list", "issues.batchGet"]);
        }
        other => panic!("{other:?}"),
    }
    assert!(error.is_session_unavailable());
    assert!(!error.is_cli_compatibility_required());
    assert_eq!(mock.paths(), HANDSHAKE);
}

#[tokio::test]
async fn a_gated_operation_on_bd_1_3_is_routed_to_the_cli_before_sending() {
    let mock = Mock::start(serving(context_v13()));
    let session = open(&mock).await.unwrap();
    let error = session
        .read_gated("issues.batchGet", |c| {
            c.batch_get_issues()
                .body(beadhive::bd_api_v0::types::BatchGetIssuesRequest {
                    ids: vec!["bh-1".into()],
                })
                .send()
        })
        .await
        .unwrap_err();
    match &error {
        SessionError::CliCompatibilityRequired {
            capability,
            bd_version,
        } => {
            assert_eq!(capability, "issues.batchGet");
            assert_eq!(bd_version, "1.3.4");
        }
        other => panic!("{other:?}"),
    }
    // A per-operation route, not a dead session.
    assert!(error.is_cli_compatibility_required());
    assert!(!error.is_session_unavailable());
    assert!(error
        .to_string()
        .contains("select the named CLI compatibility route"));
    assert_eq!(mock.paths(), NEGOTIATION);
    // An ungated capability the session never required is a caller bug, still not a dead
    // session: only opening is ever session-unavailable.
    let missing = session.require("memories.list").unwrap_err();
    assert!(matches!(
        missing,
        SessionError::CapabilityNotNegotiated { .. }
    ));
    assert!(!missing.is_session_unavailable());
}

#[tokio::test]
async fn a_gated_operation_on_bd_1_4_is_sent() {
    let mock = Mock::start(move |seen| match seen.path.as_str() {
        "/healthz" => Answer::Json(200, json!({"status": "ok"})),
        "/v0/beads/context" => Answer::Json(200, context_v14(2, 2)),
        "/v0/beads/issues:batchGet" => {
            Answer::Json(200, json!({"issues": [], "missing": ["bh-1"]}))
        }
        _ => Answer::Json(200, bd_api_v0_support::empty_page()),
    });
    let session = open(&mock).await.unwrap();
    let result = session
        .read_gated("issues.batchGet", |c| {
            c.batch_get_issues()
                .body(beadhive::bd_api_v0::types::BatchGetIssuesRequest {
                    ids: vec!["bh-1".into()],
                })
                .send()
        })
        .await
        .unwrap();
    assert_eq!(result.missing, ["bh-1"]);
    let seen = mock.seen();
    let last = seen.last().unwrap();
    assert_eq!(
        (last.method.as_str(), last.path.as_str()),
        ("POST", "/v0/beads/issues:batchGet")
    );
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&last.body).unwrap(),
        json!({"ids": ["bh-1"]})
    );
    assert_eq!(last.header("bd-project-id"), Some("expected"));
}

#[tokio::test]
async fn the_bearer_token_is_sent_and_a_refused_handshake_is_not_ready() {
    let token = "planted-dummy-token";
    let mock = Mock::start(move |seen| {
        let authorized = seen.header("authorization") == Some("Bearer planted-dummy-token");
        match seen.path.as_str() {
            "/healthz" => Answer::Json(200, json!({"status": "ok"})),
            _ if !authorized => Answer::Json(401, problem(401, "unauthorized")),
            "/v0/beads/context" => Answer::Json(200, context_v14(2, 2)),
            _ => Answer::Json(200, bd_api_v0_support::empty_page()),
        }
    });
    let session = Session::open(
        Endpoint::new(&mock.url, Some(token.into())).unwrap(),
        &expected(),
    )
    .await
    .unwrap();
    assert!(session.endpoint().has_token());
    assert!(!format!("{session:?}").contains(token));
    assert!(mock
        .seen()
        .iter()
        .skip(1)
        .all(|s| s.header("authorization").is_some()));

    let error = open(&mock).await.unwrap_err();
    assert!(
        matches!(error, SessionError::ServiceNotReady(_)),
        "{error:?}"
    );
    assert!(error.to_string().contains("401 unauthorized"), "{error}");
    assert!(!error.to_string().contains(token));
}

#[tokio::test]
async fn the_token_comes_from_the_first_non_blank_line_of_its_file() {
    let dir = std::path::Path::new(env!("CARGO_TARGET_TMPDIR")).join("session-token-file");
    std::fs::create_dir_all(&dir).unwrap();
    let file = dir.join("token");
    write_token_file(&file, "\n  planted-dummy-token  \nsecond\n");
    let mock = Mock::start(serving(context_v14(2, 2)));
    let session = Session::open(
        Endpoint::with_token_file(&mock.url, &file).unwrap(),
        &expected(),
    )
    .await
    .unwrap();
    drop(session);
    assert_eq!(
        mock.seen().first().unwrap().header("authorization"),
        Some("Bearer planted-dummy-token")
    );
    write_token_file(&file, "\n \n");
    let error = Endpoint::with_token_file(&mock.url, &file).unwrap_err();
    assert!(matches!(error, SessionError::InvalidEndpoint(_)));
    assert!(error.to_string().contains("has no token"));
}

/// The token file must be one the service could have minted: a regular file closed to
/// group and others (the Python `service.ensure_token` rule).
#[cfg(unix)]
#[test]
fn a_token_file_open_to_others_or_not_regular_is_refused() {
    use std::os::unix::fs::PermissionsExt;

    let dir = std::path::Path::new(env!("CARGO_TARGET_TMPDIR")).join("session-token-trust");
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let file = dir.join("token");
    write_token_file(&file, "planted-dummy-token\n");
    assert!(Endpoint::with_token_file("http://127.0.0.1:9", &file).is_ok());

    for mode in [0o640, 0o604, 0o660] {
        std::fs::set_permissions(&file, std::fs::Permissions::from_mode(mode)).unwrap();
        let error = Endpoint::with_token_file("http://127.0.0.1:9", &file).unwrap_err();
        assert!(
            matches!(error, SessionError::InvalidEndpoint(_)),
            "{mode:o}"
        );
        assert!(error.to_string().contains("chmod 600"), "{error}");
        assert!(!error.to_string().contains("planted-dummy-token"));
    }
    std::fs::set_permissions(&file, std::fs::Permissions::from_mode(0o600)).unwrap();

    let link = dir.join("link");
    std::os::unix::fs::symlink(&file, &link).unwrap();
    let error = Endpoint::with_token_file("http://127.0.0.1:9", &link).unwrap_err();
    assert!(error.to_string().contains("not a regular file"), "{error}");
    let error = Endpoint::with_token_file("http://127.0.0.1:9", &dir).unwrap_err();
    assert!(error.to_string().contains("not a regular file"), "{error}");
}

/// Redirects are never followed: a `3xx` during negotiation is an incompatible service
/// and the redirect target is never requested.
#[tokio::test]
async fn a_redirect_while_opening_is_incompatible_and_not_followed() {
    let target = Mock::start(serving(context_v14(2, 2)));
    let location = format!("{}/v0/beads/context", target.url);
    for (redirected, seen) in [
        ("/healthz", &["/healthz"][..]),
        ("/v0/beads/context", &HANDSHAKE[..]),
        ("/v0/beads/ready", &NEGOTIATION[..]),
    ] {
        let to = location.clone();
        let serve = serving(context_v14(2, 2));
        let mock = Mock::start(move |request| {
            if request.path == redirected {
                Answer::Redirect(302, to.clone())
            } else {
                serve(request)
            }
        });
        let error = open(&mock).await.unwrap_err();
        assert!(
            matches!(error, SessionError::IncompatibleService(_)),
            "{redirected}: {error:?}"
        );
        assert!(error.is_session_unavailable());
        assert!(!error.to_string().contains(&target.url), "{error}");
        assert_eq!(mock.paths(), seen);
    }
    assert!(target.seen().is_empty());
}

#[tokio::test]
async fn a_service_that_is_not_listening_is_not_ready() {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    drop(listener);
    let error = Session::open(Endpoint::new(url, None).unwrap(), &expected())
        .await
        .unwrap_err();
    assert!(
        matches!(error, SessionError::ServiceNotReady(_)),
        "{error:?}"
    );
    assert!(error.is_session_unavailable());
}

#[tokio::test]
async fn an_unhealthy_service_is_incompatible() {
    let mock = Mock::start(|_| Answer::Json(500, json!({})));
    let error = open(&mock).await.unwrap_err();
    assert!(
        matches!(error, SessionError::IncompatibleService(_)),
        "{error:?}"
    );
    assert!(
        error.to_string().contains("health probe returned 500"),
        "{error}"
    );
    assert_eq!(mock.paths(), ["/healthz"]);
}

#[tokio::test]
async fn a_refused_readiness_read_is_not_ready() {
    let mock = Mock::start(move |seen| match seen.path.as_str() {
        "/healthz" => Answer::Json(200, json!({"status": "ok"})),
        "/v0/beads/context" => Answer::Json(200, context_v14(2, 2)),
        _ => Answer::Json(503, problem(503, "unavailable")),
    });
    let error = open(&mock).await.unwrap_err();
    assert!(
        matches!(error, SessionError::ServiceNotReady(_)),
        "{error:?}"
    );
}

/// An open session with a service that, after negotiating, answers reads by issue id and
/// creates by title with every kind of failure; and the redirect target, which must never
/// see a request.
async fn off_contract() -> (Session, Mock, Mock) {
    let target = Mock::start(serving(context_v14(2, 2)));
    let elsewhere = format!("{}/v0/beads/issues/bh-1", target.url);
    let mock = Mock::start(move |seen| {
        let title = serde_json::from_str::<serde_json::Value>(&seen.body)
            .ok()
            .and_then(|body| {
                body.get("title")
                    .and_then(|t| t.as_str())
                    .map(str::to_owned)
            })
            .unwrap_or_default();
        match (seen.method.as_str(), seen.path.as_str(), title.as_str()) {
            (_, "/healthz", _) => Answer::Json(200, json!({"status": "ok"})),
            (_, "/v0/beads/context", _) => Answer::Json(200, context_v14(2, 2)),
            (_, "/v0/beads/ready", _) => Answer::Json(200, bd_api_v0_support::empty_page()),
            (_, "/v0/beads/issues/bh-404", _) => Answer::Json(404, problem(404, "not_found")),
            (_, "/v0/beads/issues/bh-gone", _) | ("POST", _, "lost") => Answer::Drop,
            (_, "/v0/beads/issues/bh-418", _) | ("POST", _, "teapot") => {
                Answer::Json(418, json!({"weird": true}))
            }
            (_, "/v0/beads/issues/bh-moved", _) | ("POST", _, "moved") => {
                Answer::Redirect(307, elsewhere.clone())
            }
            (_, "/v0/beads/issues/bh-shape", _) | ("POST", _, "shape") => {
                Answer::Json(200, json!({"not": "an issue"}))
            }
            ("POST", _, "crash") => Answer::Json(500, json!({"weird": true})),
            ("POST", _, "refused-500") => Answer::Json(500, problem(500, "internal")),
            (_, _, _) => Answer::Json(409, problem(409, "conflict")),
        }
    });
    let session = open(&mock).await.unwrap();
    (session, mock, target)
}

/// Once work may have run, the command never switches to the CLI.
fn assert_never_session_unavailable(errors: &[SessionError], count: usize) {
    assert_eq!(errors.len(), count);
    for error in errors {
        assert!(!error.is_session_unavailable(), "{error:?}");
        assert!(!error.is_cli_compatibility_required(), "{error:?}");
    }
}

/// After negotiation: a refusal is a typed problem, a lost read is a transport failure,
/// an answer outside the contract (a redirect included) is unexpected, and none of them
/// is session-unavailable. (The timeout mapping is unit-tested in
/// `src/bd_api_v0/session.rs`, with no wall-clock deadline in play.)
#[tokio::test]
async fn reads_never_fail_session_unavailable() {
    let (session, _mock, target) = off_contract().await;
    let get = |id: &'static str| session.read("issues.get", move |c| c.get_issue().id(id).send());
    let mut errors = Vec::new();

    match get("bh-404").await.unwrap_err() {
        SessionError::ServiceProblem(problem) => {
            assert_eq!((problem.status, problem.code.as_str()), (404, "not_found"));
            errors.push(SessionError::ServiceProblem(problem));
        }
        other => panic!("{other:?}"),
    }
    let gone = get("bh-gone").await.unwrap_err();
    assert!(matches!(gone, SessionError::Transport(_)), "{gone:?}");
    errors.push(gone);
    for (id, message) in [
        ("bh-418", "undocumented HTTP 418"),
        ("bh-moved", "undocumented HTTP 307"),
        ("bh-shape", "unexpected shape"),
    ] {
        let error = get(id).await.unwrap_err();
        assert!(
            matches!(error, SessionError::UnexpectedResponse(_)),
            "{id}: {error:?}"
        );
        assert!(error.to_string().contains(message), "{error}");
        errors.push(error);
    }
    let unnegotiated = session
        .read("memories.list", |c| c.list_memories().send())
        .await
        .unwrap_err();
    assert!(
        matches!(unnegotiated, SessionError::CapabilityNotNegotiated { .. }),
        "{unnegotiated:?}"
    );
    errors.push(unnegotiated);
    let missing = session
        .read("issues.get", |c| c.get_issue().send())
        .await
        .unwrap_err();
    assert!(
        matches!(missing, SessionError::InvalidRequest(_)),
        "{missing:?}"
    );
    errors.push(missing);

    assert_never_session_unavailable(&errors, 7);
    assert!(target.seen().is_empty(), "a redirect was followed");
}

/// After negotiation: a write that may have committed is indeterminate (never a CLI
/// replay), a refusal is a typed problem or an unexpected `4xx`, and none of them is
/// session-unavailable.
#[tokio::test]
async fn writes_never_fail_session_unavailable() {
    let (session, _mock, target) = off_contract().await;
    let mut errors = Vec::new();
    let create = |title: &'static str| {
        session.write("issues.create", move |c| {
            c.create_issue()
                .body_map(|body| body.title(title).actor("dev"))
                .send()
        })
    };
    // A lost reply, a success that does not decode, a non-Problem 5xx and a redirect may
    // each have committed.
    for title in ["lost", "shape", "crash", "moved"] {
        let error = create(title).await.unwrap_err();
        assert!(
            matches!(error, SessionError::IndeterminateWrite { .. }),
            "{title}: {error:?}"
        );
        errors.push(error);
    }
    // A Problem (any status) and a non-Problem 4xx are refusals: nothing was written.
    for (title, status) in [("refused-500", 500), ("conflict", 409)] {
        match create(title).await.unwrap_err() {
            SessionError::ServiceProblem(problem) => {
                assert_eq!(problem.status, status);
                errors.push(SessionError::ServiceProblem(problem));
            }
            other => panic!("{title}: {other:?}"),
        }
    }
    let teapot = create("teapot").await.unwrap_err();
    assert!(
        matches!(teapot, SessionError::UnexpectedResponse(_)),
        "{teapot:?}"
    );
    errors.push(teapot);
    let unnegotiated = session
        .write("issues.close", |c| c.create_issue().send())
        .await
        .unwrap_err();
    assert!(matches!(
        unnegotiated,
        SessionError::CapabilityNotNegotiated { .. }
    ));
    errors.push(unnegotiated);

    assert_never_session_unavailable(&errors, 8);
    assert!(target.seen().is_empty(), "a redirect was followed");
}

#[tokio::test]
async fn a_refused_write_is_a_typed_problem_not_indeterminate() {
    let mock = Mock::start(move |seen| match seen.path.as_str() {
        "/healthz" => Answer::Json(200, json!({"status": "ok"})),
        "/v0/beads/context" => Answer::Json(200, context_v13()),
        "/v0/beads/ready" => Answer::Json(200, bd_api_v0_support::empty_page()),
        _ => Answer::Json(400, problem(400, "unknown_parameter")),
    });
    let session = open(&mock).await.unwrap();
    let error = session
        .write("issues.create", |c| {
            c.create_issue()
                .body_map(|b| b.title("t").actor("dev"))
                .send()
        })
        .await
        .unwrap_err();
    assert!(!error.is_session_unavailable());
    match error {
        SessionError::ServiceProblem(problem) => assert_eq!(problem.code, "unknown_parameter"),
        other => panic!("{other:?}"),
    }
}
