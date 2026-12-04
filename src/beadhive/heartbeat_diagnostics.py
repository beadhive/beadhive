"""Secret-free descriptions of the sender's session failures (bh-y65wd).

``heartbeat_sender conformance`` and ``renew`` print :func:`describe`. An exception's text is
**never** printed as it is: hq-service errors interpolate response bodies, and transport,
configuration, signing and git errors carry URLs, paths and credential references. What is
printed is:

* the exception class name;
* the message only when it is bh-authored fixed text listed here. A message that is a fixed
  head followed by interpolated detail prints the head alone. Anything else is withheld, so a
  new or reworded message fails closed;
* the refusal code, and the HTTP status of an hq-service error envelope, when the code has the
  registry's shape;
* the same for each chained cause, and for the failure a ``from None`` wrapper replaced
  (:func:`with_origin`: only its description is kept, never the exception or its text).
"""

from __future__ import annotations

import re
from typing import TypeVar

from .hq_authority_enforce import API_UNSIGNED_REFUSAL

WITHHELD = "(message withheld)"
DETAIL_WITHHELD = "(detail withheld)"
#: Links of one exception chain that are described; the rest are dropped.
MAX_CHAIN = 4

_Error = TypeVar("_Error", bound=BaseException)

#: hq-service registry codes are lowercase words joined by ``_`` (the longest is 35).
_CODE = re.compile(r"(?=.{1,64}\Z)[a-z]+(?:_[a-z]+)*")

#: ``heartbeat_report.REFUSAL_CATEGORIES``, the only values printed as a category.
_CATEGORIES = ("release", "grant", "configuration", "signer", "transport")

#: bh-authored messages with no interpolated part, printed whole.
SAFE_MESSAGES = frozenset(
    {
        # heartbeat_report, release_measurement, hq_framelease_contracts (HeartbeatError)
        "authority epoch must be a nonnegative integer",
        "authority identity fields must be nonempty strings",
        "beat report cannot be rebuilt from its lease",
        "candidate expiry must be finite",
        "committed host manifest unavailable",
        "committed manifest differs from current grant or installed release",
        "free sessions must be between zero and 1024",
        "free sessions exceed committed frame capacity",
        "installed package files unavailable; editable installs cannot attest",
        "installed release differs from reviewed grant; operator upgrade required "
        "(see docs/design/frame-release-upgrade-runbook.md, Active frame release rotation)",
        "local host identity differs from current grant",
        "measured heartbeat requires SQL frame authority",
        "measured heartbeat unavailable; verify local configuration and SQL authority",
        "no recorded host signing key",
        # the session port path (hq_service_adapter, hq_frame_grant, heartbeat_report)
        "authority moved between the eligibility and config reads",
        "authority moved from the expected head",
        "deadline ran out connecting",
        "deadline ran out reading",
        "deadline spent before the beat was built",
        "deadline spent before the request",
        "hq-service config carries no authority",
        "hq-service eligibility is not a frame grant",
        "hq-service eligibility is not this frame's",
        "hq-service names a malformed route",
        "hq-service names an unknown route carrier",
        "hq-service names no frame principal for the grant",
        "hq-service response carries no revision",
        "hq-service stored a different report digest than the one sent",
        "hq.route is api but hq.api.url / hq.api.unix_socket is not set",
        "no SQL frame runtime to resolve this frame's route",
        "read_frame_anchor: this host has no host.frame_id",
        "renew_session: no beat available (no HQ port to read the grant)",
        "renew_session: no beat source and frame signing key are configured; "
        "refusing to send an unsigned renewal",
        "session calls go through the HQ port but no selector was supplied",
        "the beat is not for this frame anchor",
        "the eligibility grant is not the verified authority's",
        "the eligibility route is not the verified grant's incarnation",
        "the grant has no registry route",
        "the route instance is not the granted instance",
        "the route signer is not the granted key",
        "the verified grant is not this frame's",
        "the write may have committed",
        "this frame has no active grant",
        "timeout after the request was sent",
        # the grant reads behind a beat (hq_service_adapter, hq_service_verifier)
        "HQ restore floor binding changed",
        "HQ restore floor custody changed",
        "HQ restore floor custody invalid",
        "HQ restore floor custody wait exceeded deadline",
        "HQ restore floor unavailable",
        "HQ trust pin or authority generation changed",
        "authority moved between the authority and eligibility reads",
        "authority response carries no signature",
        "hq-service authority signature invalid",
        API_UNSIGNED_REFUSAL,
        "hq-service catalog carries no row list",
        "hq-service catalog is not the requested catalog's",
        "hq-service catalog listing carries no rows",
        "hq-service catalog row is malformed",
        "hq-service catalog verdict carries no row",
        "hq-service catalog verdict row is malformed",
        "hq-service eligibility is not the requested frame's",
        "hq-service history carries a malformed change list",
        "hq-service history carries a malformed revision",
        "hq-service history carries no revision list",
        "hq.api.initial_revision is not set; no restore floor",
        "hq.api.operator_public_key is not set; refusing unverified authority",
        "hq.route is sql but no SQL adapter is registered (bh-v3dyp)",
        "no catalog reader is bound; refusing an unchecked catalog change",
        "no history reader is bound; refusing an unchecked head",
        "read_frame_anchor: authority moved from the expected head",
        "the release catalog was read at another head than the verified one",
        # frame signing (hq_sql_signatures)
        "explicit absolute frame signing key required",
        "frame key does not match lease key identity",
        "frame signing key unavailable or invalid",
        # the direct SQL session path (hq_sql_session)
        "authenticated frame principal is not a provisioned identifier",
        "authenticated frame principal is not provisioned",
        "evidence epoch differs from the authenticated incarnation",
        "evidence row missing: publication matched no row",
        "incarnation session/evidence tables are half-provisioned",
        "invalid evidence report",
        "renewal interval must be a positive number of seconds",
        "session route endpoint mismatch",
        "session row missing: renewal matched no row",
    }
)

#: Messages whose interpolated parts are bounded to a shape that cannot hold free text: the
#: beat's fixed cause category, the verified read's method name, and a release version against
#: the granted version range.
_SAFE_SHAPES = tuple(
    re.compile(pattern)
    for pattern in (
        r"read_(?:authority|eligibility|config): (?:response carries no authority to verify|"
        r"authority response is malformed|authority record carries no usable revision|"
        r"no response verifier is configured; refusing to return an unverified result "
        r"\(bh-j99c8\))",
        r"(?:renew_session: no beat available|no beat report to post) "
        rf"\((?:{'|'.join(_CATEGORIES)})\)",
        r"installed release \d+\.\d+\.\d+[0-9a-z.+]{0,24} is outside the granted release "
        r"policy [0-9a-z.,<>=!~^* |]{1,80} or not an active catalogued release; "
        r"operator upgrade required",
    )
)

#: A fixed head followed by interpolated detail (exception text, a response body, a
#: configured value): the match is printed, the rest never.
_SAFE_HEADS = tuple(
    re.compile(pattern)
    for pattern in (
        r"hq-service answered [1-5]\d\d to a write that may have committed",
        r"hq-service answered [1-5]\d\d with a non-JSON body",
        r"hq-service answered [1-5]\d\d",
        r"hq-service unreachable",
        r"hq-service read failed",
        r"connection lost",
        r"hq-service returned an unusable (?:renew|evidence) result",
        r"beat source built an invalid lease",
        r"report is not JSON-encodable",
        r"(?:BH_HQ_ROUTE|hq\.route) must be one of sql, api",
    )
)


def safe_message(text: str) -> str:
    """The printable form of the message *text*: itself, its fixed head, or :data:`WITHHELD`."""
    if text in SAFE_MESSAGES or any(shape.fullmatch(text) for shape in _SAFE_SHAPES):
        return text
    for head in _SAFE_HEADS:
        match = head.match(text)
        if match:
            return match[0] if match[0] == text else f"{match[0]} {DETAIL_WITHHELD}"
    return WITHHELD


def _code(value: object) -> str | None:
    return value if isinstance(value, str) and _CODE.fullmatch(value) else None


def _facts(exc: BaseException) -> list[str]:
    """The bracketed facts: the service's envelope code, a local refusal code, the category."""
    from .hq_port import HqRefused

    facts = []
    served = _code(getattr(exc, "service_code", None))
    status = getattr(exc, "service_status", None)
    if served:
        facts.append(f"hq-service refusal code={served}")
        if type(status) is int:
            facts.append(f"HTTP {status}")
    elif isinstance(exc, HqRefused) and _code(exc.code):
        facts.append(f"refusal code={exc.code}")
    category = getattr(exc, "category", None)
    if category in _CATEGORIES:
        facts.append(f"category={category}")
    return facts


def _link(exc: BaseException) -> str:
    from .hq_port import HqRefused

    text = type(exc).__name__
    facts = _facts(exc)
    if facts:
        text += f" [{', '.join(facts)}]"
    try:
        # A refusal's text is "<code>: <reason>"; the code is a fact above.
        if isinstance(exc, HqRefused):
            message = "" if exc.reason == exc.code else str(exc.reason)
        else:
            message = str(exc)
    except Exception:  # noqa: BLE001 - an unprintable exception still names its class
        return f"{text} {WITHHELD}"
    if not message:
        return text
    shown = safe_message(message)
    return f"{text} {shown}" if shown == WITHHELD else f"{text}: {shown}"


def describe(exc: BaseException) -> str:
    """One line naming *exc* and what caused it, built only as the module docstring says."""
    links: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(links) < MAX_CHAIN:
        seen.add(id(current))
        links.append(_link(current))
        origin = getattr(current, "safe_origin", None)
        if origin:
            links.append(origin)
            break
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return "; caused by ".join(links)


def with_origin(error: _Error, source: BaseException) -> _Error:
    """*error*, carrying the secret-free description of *source*, for a wrapper that raises
    ``from None``."""
    error.safe_origin = describe(source)  # type: ignore[attr-defined]
    return error
