"""Shared, loopback-only daemon origin and transport for both managed bridge profiles."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

import httpx

DEFAULT_DAEMON_ORIGIN = "http://127.0.0.1:8737"
#: Seconds the daemon client may take to connect or write and, in the Development profile, one
#: whole bridged runtime call (snapshot, availability, refresh, stream open).
CALL_DEADLINE_ENV = "BEADHIVE_FRAME_BRIDGE_CALL_DEADLINE_SECONDS"
DEFAULT_CALL_DEADLINE_SECONDS = 5.0


def call_deadline_seconds(value: str | None) -> float:
    """The operator's ``CALL_DEADLINE_ENV`` value, or the default when it is unset."""
    if value is None:
        return DEFAULT_CALL_DEADLINE_SECONDS
    try:
        seconds = float(value)
    except ValueError:
        seconds = 0.0
    if not 0.01 <= seconds <= 60.0:  # also refuses nan
        raise RuntimeError(f"{CALL_DEADLINE_ENV} must be a number of seconds between 0.01 and 60")
    return seconds


def daemon_client(origin: str, deadline_seconds: float) -> httpx.AsyncClient:
    """The loopback daemon transport. Reads are unbounded here: event streams idle, and each
    profile bounds every other read with its own call deadline."""
    return httpx.AsyncClient(
        base_url=origin,
        timeout=httpx.Timeout(deadline_seconds, read=None),
        trust_env=False,
    )


def validate_daemon_origin(origin: str) -> str:
    """Reject credentials, paths and remote destinations before sending a bearer."""
    try:
        parsed = urlsplit(origin)
        address = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Frame Bridge daemon origin must use a literal loopback address") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not address.is_loopback
        or port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Frame Bridge daemon origin must use a literal loopback address and port")
    return origin.rstrip("/")


def configured_daemon_origin(raw_config: dict) -> str:
    """Use the same typed listener settings as bh-host-daemon."""
    from .config_schema import BeadhiveConfig

    settings = BeadhiveConfig.model_validate(raw_config).host.daemon
    address = f"[{settings.bind}]" if ":" in settings.bind else settings.bind
    scheme = "https" if settings.tls.enabled else "http"
    return validate_daemon_origin(f"{scheme}://{address}:{settings.port}")
