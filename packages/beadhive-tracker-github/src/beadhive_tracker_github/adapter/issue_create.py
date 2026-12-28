"""One new public issue, for ``bh contrib publish`` (``bh-09jscw``).

``POST /repos/{owner}/{repo}/issues`` with exactly ``title``, ``body`` and ``labels``: what a
human approved, and nothing added. It is not part of the tracker port: the host gates the call
(approval, at most once) before it comes here.

**Never sent twice.** No retry at all, not even after a rate limit. A server error, a timeout, a
dropped connection or an answer that does not name the new issue raises ``WriteOutcomeUnknown``:
the issue may exist. Every other ``TrackerError`` but ``TransientFailure`` proves nothing was
written. No error here carries the credential.

**No live GitHub write happens in the test suite**; the wire form is asserted on a fake.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import httpx

from beadhive.modules.tracker.contracts import AuthenticationFailed, WriteOutcomeUnknown
from beadhive_plugins.credentials import TokenSource

from .retry import RetryBudget
from .transport import Transport

API_BASE = "https://api.github.com"


def create_issue(
    *,
    token_source: TokenSource,
    repo: str,
    title: str,
    body: str,
    labels: Sequence[str],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Create one issue in ``repo`` (``owner/name``) on github.com and return its URL."""
    github = Transport(
        token_source=token_source,
        api_base=API_BASE,
        budget=RetryBudget(max_retries=0),
        sleep=sleep,
        clock=clock,
        transport=transport,
    )
    payload = {"title": title, "body": body, "labels": list(labels)}
    with github.operation(None, write=True) as session:
        if session.anonymous:
            raise AuthenticationFailed("creating an issue needs a credential; none was resolved")
        reply = session.send("POST", f"/repos/{repo}/issues", payload)
    url = reply.body.get("html_url") if isinstance(reply.body, dict) else None
    expected = f"https://github.com/{repo}/issues/".lower()
    if not isinstance(url, str) or not url.lower().startswith(expected):
        raise WriteOutcomeUnknown(
            "GitHub accepted the issue but its answer does not name it; it may exist"
        )
    return url


__all__ = ["API_BASE", "create_issue"]
