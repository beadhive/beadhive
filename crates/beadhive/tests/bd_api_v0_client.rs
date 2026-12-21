//! The generated client against a one-shot loopback HTTP responder: the request it puts
//! on the wire and the typed answer it decodes. No `bd serve` (the test-bd lane is
//! bh-gqvpkq's).
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::thread::JoinHandle;

use beadhive::bd_api_v0::types;

/// Answer exactly one request with `status` and the JSON `body`; the thread returns the
/// request line it received (`GET /healthz HTTP/1.1`).
fn respond_once(status: &str, body: &'static str) -> (String, JoinHandle<String>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let status = status.to_owned();
    let handle = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        let mut reader = BufReader::new(stream.try_clone().unwrap());
        let mut request_line = String::new();
        reader.read_line(&mut request_line).unwrap();
        loop {
            let mut header = String::new();
            reader.read_line(&mut header).unwrap();
            if header == "\r\n" || header.is_empty() {
                break;
            }
        }
        let mut stream = stream;
        write!(
            stream,
            "HTTP/1.1 {status}\r\ncontent-type: application/json\r\ncontent-length: {}\r\n\
             connection: close\r\n\r\n{body}",
            body.len()
        )
        .unwrap();
        request_line.trim_end().to_owned()
    });
    (base, handle)
}

#[tokio::test]
async fn health_decodes_the_typed_answer() {
    let (base, server) = respond_once("200 OK", r#"{"status":"ok"}"#);
    let client = beadhive::bd_api_v0::client(&base).unwrap();

    let health = client.health().send().await.unwrap().into_inner();

    assert_eq!(health.status, types::HealthStatus::Ok);
    assert_eq!(server.join().unwrap(), "GET /healthz HTTP/1.1");
}

#[tokio::test]
async fn get_issue_encodes_its_path_and_query() {
    let (base, server) = respond_once("503 Service Unavailable", "{}");
    let client = beadhive::bd_api_v0::client(&base).unwrap();

    // The answer is not a valid IssueDetails; only the request matters here.
    let result = client
        .get_issue()
        .id("bh-1 x")
        .include_comments(true)
        .send()
        .await;

    assert!(result.is_err());
    assert_eq!(
        server.join().unwrap(),
        "GET /v0/beads/issues/bh-1%20x?include_comments=true HTTP/1.1"
    );
}

#[test]
fn the_ring_provider_is_installed_for_https() {
    let client = beadhive::bd_api_v0::client("https://bd.invalid");

    assert!(client.is_ok());
    assert!(rustls::crypto::CryptoProvider::get_default().is_some());
}

/// `format: date-time` decodes to `jiff::Timestamp` (not chrono): an RFC 3339 instant
/// with nanoseconds, under a numeric offset and under `Z`, is the same instant; a JSON
/// `null` for an optional timestamp is `None`; and the typed value re-encodes as RFC 3339
/// UTC that decodes back to the same instants.
#[tokio::test]
async fn get_issue_decodes_rfc3339_timestamps_into_jiff() {
    let body = r#"{"id":"bh-1","title":"t","priority":2,"revision":"7",
        "created_at":"2026-12-14T05:26:51.123456789+01:00",
        "updated_at":"2026-12-14T04:26:51.123456789Z",
        "closed_at":null}"#;
    let (base, server) = respond_once("200 OK", body);
    let client = beadhive::bd_api_v0::client(&base).unwrap();

    let issue = client
        .get_issue()
        .id("bh-1")
        .send()
        .await
        .unwrap()
        .into_inner();

    assert_eq!(server.join().unwrap(), "GET /v0/beads/issues/bh-1 HTTP/1.1");
    let expected: jiff::Timestamp = "2026-12-14T04:26:51.123456789Z".parse().unwrap();
    assert_eq!(issue.created_at, expected);
    assert_eq!(issue.updated_at, expected);
    assert_eq!(issue.created_at.subsec_nanosecond(), 123_456_789);
    assert!(issue.closed_at.is_none());

    let encoded = serde_json::to_value(&issue).unwrap();
    assert_eq!(
        encoded
            .get("created_at")
            .and_then(serde_json::Value::as_str),
        Some("2026-12-14T04:26:51.123456789Z")
    );
    assert_eq!(
        encoded
            .get("updated_at")
            .and_then(serde_json::Value::as_str),
        Some("2026-12-14T04:26:51.123456789Z")
    );
    assert!(encoded.get("closed_at").is_none());
    let decoded: types::IssueDetails = serde_json::from_value(encoded).unwrap();
    assert_eq!(decoded.created_at, issue.created_at);
    assert_eq!(decoded.updated_at, issue.updated_at);
    assert!(decoded.closed_at.is_none());
}

#[test]
fn the_default_timeouts_are_progenitors_fifteen_seconds() {
    assert_eq!(
        beadhive::bd_api_v0::DEFAULT_TIMEOUT,
        std::time::Duration::from_secs(15)
    );
}

/// The request timeout given to `client_with_timeouts` reaches reqwest: a server that
/// accepts the connection and never answers ends in a timeout error, not a hang. The
/// outcome does not depend on scheduling: the server never answers, so the request can
/// only end by timing out.
#[tokio::test]
async fn client_with_timeouts_applies_the_request_timeout() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let (release, released) = std::sync::mpsc::channel::<()>();
    let server = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        // Hold the connection open, silent, until the test is done with it.
        let _ = released.recv();
        drop(stream);
    });
    let client = beadhive::bd_api_v0::client_with_timeouts(
        &base,
        beadhive::bd_api_v0::DEFAULT_TIMEOUT,
        std::time::Duration::from_millis(100),
    )
    .unwrap();

    let result = client.health().send().await;

    drop(release);
    server.join().unwrap();
    match result {
        Err(beadhive::bd_api_v0::Error::CommunicationError(error)) => assert!(error.is_timeout()),
        other => panic!("expected a timeout, got {other:?}"),
    }
}
