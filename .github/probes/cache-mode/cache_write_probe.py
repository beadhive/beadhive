"""Direct cache-save probe for ``cache-mode: read`` (bh-jai6x3; bh-64mw8a Recommendation 2, E13).

Not product code; nothing on main imports it.  The probe workflow next to it
(``probe-workflow.yml``, run per ``docs/runbooks/cache-mode-probe.md``) runs it through the local
JavaScript action in this directory, because only an action's process is given the job's cache
credential: ``ACTIONS_RUNTIME_TOKEN`` and ``ACTIONS_RESULTS_URL``.  That is the credential a
candidate's code holds (``bh-qpxui`` E10 row 2), so this is the save a candidate could make with
no action in the way and no client setting to honour:

  save   CreateCacheEntry -> PUT the signed upload URL -> FinalizeCacheEntryUpload, straight
         against the cache service (twirp, ``github.actions.results.api.v1.CacheService``).
         Exit 0 only when GitHub REFUSES it with the documented ``cache write denied:`` denial
         and no entry was finalized; 1 when the save got through (or the denial is a different
         one); 2 when the credential is not in the environment.
  absent read a ``GET /repos/{repo}/actions/caches`` listing (written by ``gh api``) and exit 0
         only when none of ``--key`` is listed and every ``--present`` key is.

The credential is read from the environment by NAME and never printed: every message from the
service is scrubbed of the token and of the signed upload URL (a SAS secret) before it is
written anywhere.  Stdlib only; ``python3 -I``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TextIO

#: The prefix GitHub documents for a save its cache-mode refuses (bh-64mw8a E13).
DENIAL = "cache write denied:"
SERVICE = "twirp/github.actions.results.api.v1.CacheService/"
TOKEN_ENV = "ACTIONS_RUNTIME_TOKEN"
RESULTS_URL_ENV = "ACTIONS_RESULTS_URL"
MESSAGE_LIMIT = 500


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes


#: ``(method, url, headers, body) -> Response``; an HTTP error status is a Response, not a raise.
Transport = Callable[[str, str, Mapping[str, str], bytes], Response]


def urllib_transport(method: str, url: str, headers: Mapping[str, str], body: bytes) -> Response:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:  # noqa: S310 - service URL
            return Response(reply.status, reply.read())
    except urllib.error.HTTPError as error:
        return Response(error.code, error.read())


@dataclass(frozen=True)
class Attempt:
    """How far a direct save got: ``stage`` is where it stopped (``create``, ``upload``,
    ``finalize``) or ``finalized`` when the entry was created."""

    key: str
    stage: str
    status: int
    created: bool
    message: str

    @property
    def denied(self) -> bool:
        return not self.created and DENIAL in self.message.lower()


def version_of(key: str) -> str:
    """A fixed cache version for the probe's key (any 64-hex string is a valid version)."""
    return hashlib.sha256(f"bh-cache-mode-probe|{key}|1.0".encode()).hexdigest()


def _scrub(text: str, secrets: Sequence[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text[:MESSAGE_LIMIT]


def _decode(body: bytes) -> tuple[dict, str]:
    """The twirp reply as ``(json object, message)``: ``msg`` of an error, else the raw text."""
    text = body.decode("utf-8", "replace")
    try:
        document = json.loads(text)
    except ValueError:
        return {}, text
    if not isinstance(document, dict):
        return {}, text
    return document, str(document.get("msg") or document.get("message") or text)


def attempt_save(
    *, results_url: str, token: str, key: str, payload: bytes, transport: Transport
) -> Attempt:
    """Try one whole save with the job's own token; stop at the first refusal."""
    secrets = [token]
    base = results_url.rstrip("/") + "/" + SERVICE
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    version = version_of(key)

    def call(method: str, body: dict) -> tuple[Response, dict, str]:
        reply = transport("POST", base + method, headers, json.dumps(body).encode())
        document, message = _decode(reply.body)
        return reply, document, _scrub(message, secrets)

    reply, document, message = call("CreateCacheEntry", {"key": key, "version": version})
    if not 200 <= reply.status < 300 or document.get("ok") is not True:
        return Attempt(key, "create", reply.status, False, message)
    upload_url = str(document.get("signed_upload_url") or document.get("signedUploadUrl") or "")
    secrets.append(upload_url)
    if not upload_url:
        return Attempt(key, "create", reply.status, False, "accepted without an upload URL")
    put = transport(
        "PUT",
        upload_url,
        {"x-ms-blob-type": "BlockBlob", "Content-Type": "application/octet-stream"},
        payload,
    )
    if not 200 <= put.status < 300:
        _, text = _decode(put.body)
        return Attempt(key, "upload", put.status, False, _scrub(text, secrets))
    reply, document, message = call(
        "FinalizeCacheEntryUpload", {"key": key, "version": version, "size_bytes": len(payload)}
    )
    if not 200 <= reply.status < 300 or document.get("ok") is not True:
        return Attempt(key, "finalize", reply.status, False, message)
    return Attempt(key, "finalized", reply.status, True, f"entry {document.get('entry_id', '?')}")


def _save(args: argparse.Namespace, environ: Mapping[str, str], transport: Transport, out) -> int:
    token = environ.get(TOKEN_ENV, "")
    results_url = environ.get(RESULTS_URL_ENV, "")
    if not token or not results_url:
        missing = [name for name in (TOKEN_ENV, RESULTS_URL_ENV) if not environ.get(name)]
        names = ", ".join(missing)
        print(f"::error title=no credential::{names} not set (run it as an action)", file=out)
        return 2
    attempt = attempt_save(
        results_url=results_url,
        token=token,
        key=args.key,
        payload=f"bh-cache-mode-probe {args.key}\n".encode(),
        transport=transport,
    )
    summary = asdict(attempt) | {
        "denied": attempt.denied,
        "cache_mode": environ.get("ACTIONS_CACHE_MODE", ""),
    }
    line = json.dumps(summary, sort_keys=True)
    print(line, file=out)
    if args.summary:
        with open(args.summary, "w", encoding="utf-8") as handle:
            handle.write(line + "\n")
    if attempt.created:
        print("::error title=save got through::the read-only token created a cache entry", file=out)
        return 1
    if not attempt.denied:
        print(f"::error title=not the documented denial::refused at {attempt.stage}", file=out)
        return 1
    print(f"::notice title=save refused::{attempt.stage}: {attempt.message}", file=out)
    return 0


def _absent(args: argparse.Namespace, out) -> int:
    with open(args.listing, encoding="utf-8") as handle:
        listing = json.load(handle)
    pages = listing if isinstance(listing, list) else [listing]
    listed = {str(entry.get("key")) for page in pages for entry in page.get("actions_caches") or []}
    found = sorted(set(args.key) & listed)
    missing = sorted(set(args.present) - listed)
    print(json.dumps({"found": found, "missing": missing, "listed": len(listed)}), file=out)
    if found:
        print(f"::error title=entry created::{', '.join(found)}", file=out)
    if missing:
        print(f"::error title=listing incomplete::{', '.join(missing)} not listed", file=out)
    return 1 if found or missing else 0


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    transport: Transport = urllib_transport,
    out: TextIO | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="cache_write_probe")
    sub = parser.add_subparsers(dest="command", required=True)
    save = sub.add_parser("save")
    save.add_argument("--key", required=True)
    save.add_argument("--summary")
    absent = sub.add_parser("absent")
    absent.add_argument("--listing", required=True)
    absent.add_argument("--key", action="append", default=[])
    absent.add_argument("--present", action="append", default=[])
    args = parser.parse_args(argv)
    stream = out if out is not None else sys.stdout
    if args.command == "save":
        return _save(args, os.environ if environ is None else environ, transport, stream)
    return _absent(args, stream)


if __name__ == "__main__":
    raise SystemExit(main())
