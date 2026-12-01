"""Differential test: Python ``bh-judge-haiku`` vs its Rust port, offline (bh-n0tooh spike).

No paid API call is made. A loopback fake of the Anthropic Messages endpoint serves canned
responses; both implementations talk to it:

* Python: ``beadlog_sources.haiku.main`` straight from this checkout, with its ``post`` seam
  redirected to the fake (the real ``API_URL`` is recorded, never contacted);
* Rust: the ``bh-judge-haiku-rs`` prototype (``judge/``), run as a subprocess with the
  spike-only ``--api-url`` pointing at the fake and ``--schema`` validating its own response
  against the packaged ``bh-judge-v1.schema.json`` with the ``jsonschema`` crate.

For each scenario it compares exit status, stdout **bytes**, stderr, and the HTTP request
each side sent (body as ordered JSON, plus the API headers). It then drives the Rust binary
through Python's own ``CommandJudge`` to show the ``bh-judge/1`` subprocess protocol crosses the
language boundary unchanged, including the fail-closed fallback.

    python3 judge_conformance.py --judge /path/to/bh-judge-haiku-rs \
        --out results/judge-conformance.json
"""

from __future__ import annotations

import argparse
import hashlib
import http.server
import io
import json
import os
import pathlib
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path[:0] = [str(REPO / "packages/beadlog-sources/src"), str(REPO / "packages/beadlog/src")]

from beadlog_sources import haiku, judges  # noqa: E402
from beadlog_sources.contracts import ChoiceQuery, ScoreQuery  # noqa: E402

SCHEMA_PATH = REPO / "packages/beadlog-sources/src/beadlog_sources/schemas/bh-judge-v1.schema.json"
FAKE_KEY = "sk-fake-spike-key-not-a-secret"


def message(
    answer: Any, *, model: str = "claude-haiku-5-5-20261001", stop: str = "end_turn"
) -> dict:
    text = answer if isinstance(answer, str) else json.dumps(answer)
    return {
        "id": "msg_fake",
        "type": "message",
        "role": "assistant",
        "model": model,
        "stop_reason": stop,
        "content": [{"type": "text", "text": text}],
    }


CHOICE = judges.choice_request(
    ChoiceQuery(
        "Which lifecycle stage does this commit record?",
        {"zeta": "closed the bead", "alpha": "claimed the bead", "abstain": "cannot tell"},
        "fix(work): close bh-1 after merge\n\nbody text",
        "lifecycle",
    ),
    model="claude-haiku-5-5",
)
SCORE = judges.score_request(
    ScoreQuery(
        "How complete is this design doc?",
        ("complete", "partial", "stub"),
        "# Title\n\nSome sections are TODO.",
        "completeness",
    ),
    model=None,
)

# name -> (request, fake API status, fake API body, extra env)
SCENARIOS: dict[str, tuple[Any, int, Any]] = {
    "choice-ok": (
        CHOICE,
        200,
        message(
            {
                "probabilities": {"zeta": 0.7, "alpha": 0.2, "abstain": 0.1},
                "rationale": "merge closes it",
            }
        ),
    ),
    "choice-abstain": (
        CHOICE,
        200,
        message(
            {"probabilities": {"zeta": 0.1, "alpha": 0.1, "abstain": 0.8}, "rationale": "unclear"}
        ),
    ),
    "choice-tie-unnormalised": (
        CHOICE,
        200,
        message({"probabilities": {"zeta": 2, "alpha": 2, "abstain": 0}, "rationale": "tie"}),
    ),
    "choice-missing-key": (
        CHOICE,
        200,
        message({"probabilities": {"alpha": 1}, "rationale": "one key"}),
    ),
    "choice-float-format": (
        CHOICE,
        200,
        message(
            {"probabilities": {"zeta": 0.1, "alpha": 0.2, "abstain": 0.3}, "rationale": "thirds"}
        ),
    ),
    "choice-long-unicode-rationale": (
        CHOICE,
        200,
        message({"probabilities": {"zeta": 1, "alpha": 0, "abstain": 0}, "rationale": "é—" * 3000}),
    ),
    "score-ok": (
        SCORE,
        200,
        message(
            {
                "probabilities": {"complete": 0.1, "partial": 0.85, "stub": 0.05},
                "rationale": "TODOs",
            }
        ),
    ),
    "refusal": (CHOICE, 200, message({"probabilities": {}, "rationale": ""}, stop="refusal")),
    "http-429": (
        CHOICE,
        429,
        {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}},
    ),
    "text-not-json": (CHOICE, 200, message("I think it is zeta.")),
    "bool-probability": (CHOICE, 200, message({"probabilities": {"zeta": True}, "rationale": "x"})),
    "no-mass": (
        CHOICE,
        200,
        message({"probabilities": {"zeta": 0, "alpha": 0, "abstain": 0}, "rationale": "x"}),
    ),
    "bad-envelope": ({**CHOICE, "schema": "bh-judge/2"}, 200, message({})),
    "bad-kind": ({**CHOICE, "kind": "rank"}, 200, message({})),
}


class Fake(http.server.BaseHTTPRequestHandler):
    status = 200
    body: Any = {}
    seen: list = []

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        raw = self.rfile.read(int(self.headers.get("content-length", 0)))
        Fake.seen.append(
            {
                "body": json.loads(raw, object_pairs_hook=list),
                "headers": {
                    h: self.headers.get(h)
                    for h in ("x-api-key", "anthropic-version", "content-type")
                },
            }
        )
        payload = json.dumps(Fake.body).encode()
        self.send_response(Fake.status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: Any) -> None:
        pass


def fake_post(fake_url: str):
    """The haiku ``Post`` seam over urllib, redirected to the loopback fake."""

    def post(url: str, headers: dict, body: dict, timeout: float):
        assert url == haiku.API_URL  # the real endpoint is named, never contacted
        req = urllib.request.Request(
            fake_url, data=json.dumps(body).encode(), headers=dict(headers), method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    return post


def run_python(request: Any, fake_url: str, env: dict) -> dict:
    out, err = io.StringIO(), io.StringIO()
    code = haiku.main(
        [],
        stdin=io.StringIO(json.dumps(request)),
        stdout=out,
        stderr=err,
        environ=env,
        post=fake_post(fake_url),
    )
    return {"exit": code, "stdout": out.getvalue(), "stderr": err.getvalue()}


def run_rust(binary: str, request: Any, fake_url: str, env: dict) -> dict:
    proc = subprocess.run(
        [binary, "--api-url", fake_url, "--schema", str(SCHEMA_PATH)],
        input=json.dumps(request).encode(),
        capture_output=True,
        env={"PATH": "/usr/bin:/bin", **env},
        timeout=60,
    )
    return {"exit": proc.returncode, "stdout": proc.stdout.decode(), "stderr": proc.stderr.decode()}


def brief(result: dict) -> dict:
    """What the results file keeps of one run: exit, sha256 + a 240-char head of each stream."""
    return {
        "exit": result["exit"],
        **{
            f"{stream}_sha256": hashlib.sha256(result[stream].encode()).hexdigest()[:16]
            for stream in ("stdout", "stderr")
        },
        "stdout_head": result["stdout"][:240],
        "stderr": result["stderr"][:240],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--judge", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake_url = f"http://127.0.0.1:{server.server_address[1]}/v1/messages"
    env = {"ANTHROPIC_API_KEY": FAKE_KEY}
    rows = []
    cases = [(name, req, status, body, env) for name, (req, status, body) in SCENARIOS.items()]
    cases.append(("no-api-key", CHOICE, 200, message({}), {}))
    for name, request, status, body, case_env in cases:
        Fake.status, Fake.body = status, body
        Fake.seen = []
        py = run_python(request, fake_url, case_env)
        py_http = Fake.seen[:]
        Fake.seen = []
        rs = run_rust(args.judge, request, fake_url, case_env)
        rs_http = Fake.seen[:]
        rows.append(
            {
                "scenario": name,
                "python": brief(py),
                "rust": brief(rs),
                "exit_equal": py["exit"] == rs["exit"],
                "stdout_bytes_equal": py["stdout"] == rs["stdout"],
                "stderr_equal": py["stderr"] == rs["stderr"],
                "http_calls": [len(py_http), len(rs_http)],
                "request_body_equal": [c["body"] for c in py_http] == [c["body"] for c in rs_http],
                "request_headers_equal": [c["headers"] for c in py_http]
                == [c["headers"] for c in rs_http],
                "key_never_echoed": FAKE_KEY
                not in (py["stdout"] + py["stderr"] + rs["stdout"] + rs["stderr"]),
            }
        )
    # The subprocess protocol across the language boundary, through Python's own CommandJudge.
    command_rows = []
    for name in ("choice-ok", "refusal"):
        _, status, body = SCENARIOS[name]
        Fake.status, Fake.body = status, body
        cj = judges.CommandJudge(
            [args.judge, "--api-url", fake_url, "--schema", str(SCHEMA_PATH)], timeout_seconds=30
        )
        os.environ["ANTHROPIC_API_KEY"] = FAKE_KEY  # the child inherits it, as in bh
        verdict = cj.choose(
            ChoiceQuery(
                "Which lifecycle stage does this commit record?",
                {"zeta": "closed the bead", "alpha": "claimed the bead", "abstain": "cannot tell"},
                "fix(work): close bh-1 after merge",
                "lifecycle",
            )
        )
        command_rows.append(
            {
                "scenario": name,
                "outcome": verdict.outcome,
                "engine": verdict.engine,
                "confidence": verdict.confidence,
                "fallback": None
                if verdict.fallback is None
                else {"engine": verdict.fallback.engine, "reason": verdict.fallback.reason},
            }
        )
    server.shutdown()
    summary = {
        key: sum(1 for r in rows if r[key])
        for key in (
            "exit_equal",
            "stdout_bytes_equal",
            "stderr_equal",
            "request_body_equal",
            "request_headers_equal",
            "key_never_echoed",
        )
    }
    summary["scenarios"] = len(rows)
    pathlib.Path(args.out).write_text(
        json.dumps(
            {"summary": summary, "rows": rows, "command_judge": command_rows},
            indent=1,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
    )
    print(json.dumps(summary))
    for r in rows:
        if not all(
            r[k]
            for k in (
                "exit_equal",
                "stdout_bytes_equal",
                "stderr_equal",
                "request_body_equal",
                "request_headers_equal",
            )
        ):
            print("MISMATCH", r["scenario"], {k: r[k] for k in r if k.endswith("equal")})
    print(json.dumps(command_rows))


if __name__ == "__main__":
    main()
