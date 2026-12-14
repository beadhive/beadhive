//! The generated client against a one-shot loopback HTTP responder: the request it puts
//! on the wire and the typed answer it decodes. No `bd serve` (the test-bd lane is
//! bh-gqvpkq's).
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::thread::JoinHandle;

use bd_api_v0_client::types;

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
    let client = bd_api_v0_client::client(&base).unwrap();

    let health = client.health().send().await.unwrap().into_inner();

    assert_eq!(health.status, types::HealthStatus::Ok);
    assert_eq!(server.join().unwrap(), "GET /healthz HTTP/1.1");
}

#[tokio::test]
async fn get_issue_encodes_its_path_and_query() {
    let (base, server) = respond_once("503 Service Unavailable", "{}");
    let client = bd_api_v0_client::client(&base).unwrap();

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
    let client = bd_api_v0_client::client("https://bd.invalid");

    assert!(client.is_ok());
    assert!(rustls::crypto::CryptoProvider::get_default().is_some());
}
