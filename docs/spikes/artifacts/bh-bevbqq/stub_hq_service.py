#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-bevbqq throwaway: a planted hq-service on a unix socket (GET /authority, GET /config).

Serves one planted fleet.yaml under one planted, UNSIGNED authority record, so a trusted-mode
host verifies it (envelope binding, pin, floor, documents digest) and a signed-mode host refuses
it. No real HQ, no real key, no real secret. Counts requests per path in <socket>.hits.

usage: stub_hq_service.py SOCKET FLEET_YAML_FILE
"""

import hashlib
import http.server
import json
import os
import socketserver
import sys
from pathlib import Path

PREFIX = "/hq/lifecycle/v0"
HEAD = "a" * 40
CONFIG_HEAD = "c" * 40


def documents_digest(documents):
    digest = hashlib.sha256()
    for path, content in documents:
        p, c = path.encode(), content.encode()
        digest.update(len(p).to_bytes(4, "big"))
        digest.update(p)
        digest.update(len(c).to_bytes(8, "big"))
        digest.update(c)
    return digest.hexdigest()


def main() -> None:
    sock, fleet_file = sys.argv[1], sys.argv[2]
    fleet = Path(fleet_file).read_text()
    record = {
        "revision": 1,
        "state": {"revision": 1},
        "config_backend": "planted-backend",
        "config_head": CONFIG_HEAD,
        "config_generation": "planted-gen",
    }
    envelope = {"head": HEAD, "record": record, "signature": "planted-unsigned"}
    docs = [("fleet.yaml", fleet)]
    config = {
        "authority": envelope,
        "publication": {},
        "sequence": 1,
        "documents_sha256": documents_digest(docs),
        "documents": [
            {
                "path": p,
                "kind": "yaml",
                "ordinal": i,
                "sha256": hashlib.sha256(c.encode()).hexdigest(),
                "content": c,
            }
            for i, (p, c) in enumerate(docs)
        ],
    }
    bodies = {PREFIX + "/authority": envelope, PREFIX + "/config": config}
    hits = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):  # noqa: N802
            body = bodies.get(self.path.split("?")[0])
            hits[self.path] = hits.get(self.path, 0) + 1
            Path(sock + ".hits").write_text(json.dumps(hits, sort_keys=True))
            raw = json.dumps(
                body if body is not None else {"error": {"code": "not_found"}}
            ).encode()
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

        def address_string(self):
            return "uds"

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    if os.path.exists(sock):
        os.unlink(sock)
    with Server(sock, Handler) as server:
        server.serve_forever()


main()
