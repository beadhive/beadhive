#!/usr/bin/python3 -I
"""Spike bh-mt5boi: a planted stand-in for the Claude Code CLI, for the Actual AI runner probe.

Not product code, and not a model: it never calls a network or a model. `eval_actual.py` copies
it into a scratch directory as `claude` and points the vendor CLI at it with `CLAUDE_BINARY`,
inside the sandbox. It records how the vendor CLI launches its runner, then answers.

What it records, one JSON line per call, in `$STUB_LOG_DIR/calls.jsonl`:
  * argv, with the `--json-schema` value replaced by its length and sha256 (the schema itself is
    saved once to `schema-<sha12>.json.txt`);
  * the NAMES of the environment variables it received, never their values, plus for each
    planted dummy name whether the planted value arrived unchanged (a boolean);
  * the prompt's size in bytes (stdin) and its sha256; the prompt is saved to `prompt-<n>.txt`
    because it is built from the scratch fixture only.

`STUB_MODE` picks the answer: `error` (an error envelope), `conforming` or `conflicting` (a
structured answer built from the schema's rule list; see `answer`). `--version` prints a fixed
version line.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

PLANTED = {
    "ANTHROPIC_API_KEY": "planted-dummy-anthropic-0001",
    "GITHUB_TOKEN": "planted-dummy-github-0002",
    "BH_PLANTED_DUMMY": "planted-dummy-bh-0003",
}


def log_dir() -> Path:
    path = Path(os.environ.get("STUB_LOG_DIR", "/stublog"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def answer(mode: str, schema: dict, prompt: str) -> dict:
    """A structured answer that satisfies the judge schema of actual 0.25.0.

    The judge schema is `{"verdicts": {"1": {verdict, reason, span}, "2": ...}}`, one numbered
    key per rule in the batch, `verdict` in followed / not_applicable / conflicting /
    requires_decision. `conforming` answers not_applicable for every rule; `conflicting`
    answers conflicting for rule 1 only. `span` must be verbatim, so it is the prompt's first
    `diff --git` line. Any other schema (the stage-2 ranker) gets empty arrays.
    """
    props = schema.get("properties", {})
    verdicts = props.get("verdicts", {}).get("properties")
    if not isinstance(verdicts, dict):
        return {key: [] for key, spec in props.items() if spec.get("type") == "array"}
    span = next((ln for ln in prompt.splitlines() if ln.startswith("diff --git ")), "")
    out = {}
    for key in verdicts:
        if mode == "conflicting" and key == "1":
            out[key] = {
                "verdict": "conflicting",
                "span": span,
                "reason": "planted stub verdict, not a model judgment",
            }
        else:
            out[key] = {"verdict": "not_applicable"}
    return {"verdicts": out}


def log_call(argv: list[str], prompt_bytes: bytes) -> None:
    logs = log_dir()
    calls = logs / "calls.jsonl"
    # Calls run in parallel: name each by pid and clock, never by a line count.
    n = f"{os.getpid()}-{time.monotonic_ns()}"
    if prompt_bytes:
        (logs / f"prompt-{n}.txt").write_bytes(prompt_bytes)
    record = {
        "n": n,
        "argv": argv,
        "env_names": sorted(os.environ),
        "planted_arrived": {k: os.environ.get(k) == v for k, v in PLANTED.items()},
        "prompt_bytes": len(prompt_bytes),
        "prompt_sha256": sha(prompt_bytes),
        "cwd": os.getcwd(),
    }
    fd = os.open(calls, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(record) + "\n").encode())
    finally:
        os.close(fd)


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print("2.0.0 (Claude Code) [planted stub]")
        return 0
    if argv[:2] == ["auth", "status"]:
        # The vendor CLI probes auth before it judges; answer as a signed-in planted account.
        log_call(argv, b"")
        print(json.dumps({"loggedIn": True, "authMethod": "planted-stub"}))
        return 0
    prompt_bytes = sys.stdin.buffer.read() if not sys.stdin.isatty() else b""
    logs = log_dir()
    shown = list(argv)
    schema: dict = {}
    if "--json-schema" in shown:
        i = shown.index("--json-schema") + 1
        raw = shown[i].encode()
        digest = sha(raw)[:12]
        (logs / f"schema-{digest}.json.txt").write_bytes(raw)
        shown[i] = f"<schema {len(raw)} bytes sha256:{digest}>"
        try:
            schema = json.loads(raw)
        except ValueError:
            schema = {}
    log_call(shown, prompt_bytes)
    mode = os.environ.get("STUB_MODE", "error")
    if mode == "error":
        envelope = {
            "type": "result",
            "subtype": "error_during_execution",
            "is_error": True,
            "result": "planted stub: no model behind this runner",
        }
    else:
        envelope = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "planted stub",
            "total_cost_usd": 0.0,
            "structured_output": answer(mode, schema, prompt_bytes.decode(errors="replace")),
        }
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "planted-stub"}))
    print(json.dumps(envelope))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
