"""Pure typed configuration contracts shared by unified host-daemon adapters."""

from __future__ import annotations

import ipaddress
import math
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _DaemonSection(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DaemonAuthConfig(_DaemonSection):
    """Bearer-token verification inputs; raw credentials never belong in config.yaml."""

    required: Literal[True] = Field(
        True, description="Authentication is mandatory on every route except /health."
    )
    audience: str = Field("beadhive-host", min_length=1, max_length=128)
    credential_file: Path | None = Field(
        None,
        description=(
            "Absolute owner-readable file containing verifier records; required when enabled."
        ),
    )
    session_revalidation_seconds: float = Field(
        30.0,
        gt=0,
        le=300,
        description=(
            "Maximum seconds a long-lived MCP, SSE, or terminal session may remain open after "
            "its last successful credential check. The daemon session registry closes a session "
            "at its next deadline when expiry, rotation, or revocation is observed."
        ),
    )
    token_rate_limit_per_minute: int = Field(600, ge=1, le=1_000_000)


class DaemonTlsConfig(_DaemonSection):
    enabled: bool = False
    certificate_file: Path | None = None
    private_key_file: Path | None = None
    minimum_version: Literal["TLSv1.2", "TLSv1.3"] = "TLSv1.3"

    @model_validator(mode="after")
    def _complete_pair(self) -> DaemonTlsConfig:
        supplied = self.certificate_file is not None or self.private_key_file is not None
        if self.enabled and (self.certificate_file is None or self.private_key_file is None):
            raise ValueError("direct TLS requires both certificate_file and private_key_file")
        if not self.enabled and supplied:
            raise ValueError("TLS files may not be configured while direct TLS is disabled")
        return self


class DaemonProxyConfig(_DaemonSection):
    tls_terminating: bool = False
    trusted_addresses: tuple[str, ...] = ()

    @field_validator("trusted_addresses")
    @classmethod
    def _addresses_are_exact_ips(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(values)) != len(values):
            raise ValueError("trusted proxy addresses must be unique")
        for value in values:
            try:
                ipaddress.ip_address(value)
            except ValueError as exc:
                raise ValueError(f"trusted proxy address must be an exact IP: {value!r}") from exc
        return values

    @model_validator(mode="after")
    def _trusted_termination(self) -> DaemonProxyConfig:
        if self.tls_terminating and not self.trusted_addresses:
            raise ValueError("TLS-terminating proxy mode requires trusted_addresses")
        if not self.tls_terminating and self.trusted_addresses:
            raise ValueError("trusted_addresses require tls_terminating proxy mode")
        return self


class DaemonCorsConfig(_DaemonSection):
    allowed_origins: tuple[str, ...] = ()

    @field_validator("allowed_origins")
    @classmethod
    def _exact_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if "*" in values:
            raise ValueError("wildcard CORS origins are forbidden")
        if len(set(values)) != len(values):
            raise ValueError("CORS origins must be unique")
        for value in values:
            parsed = urlsplit(value)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
                or parsed.username
                or parsed.password
            ):
                raise ValueError(f"CORS origin must be an exact HTTP origin: {value!r}")
        return values


def canonical_http_host(authority: str, *, allow_port: bool) -> str | None:
    """Return one canonical DNS name or IP literal from an HTTP authority."""

    if not authority or any(char.isspace() for char in authority):
        return None
    if authority.startswith("["):
        closing = authority.find("]")
        if closing < 0:
            return None
        candidate = authority[1:closing]
        remainder = authority[closing + 1 :]
        if remainder and (
            not allow_port
            or not remainder.startswith(":")
            or not _valid_http_port(remainder.removeprefix(":"))
        ):
            return None
        try:
            return f"[{ipaddress.IPv6Address(candidate)}]"
        except ValueError:
            return None
    if authority.count(":") > 1:
        return None
    candidate, separator, port = authority.partition(":")
    if separator and (not allow_port or not _valid_http_port(port)):
        return None
    if not candidate or candidate.endswith(".") or any(char in candidate for char in "/\\@?#"):
        return None
    try:
        return str(ipaddress.IPv4Address(candidate))
    except ValueError:
        pass
    if _looks_like_legacy_ipv4(candidate):
        return None
    try:
        candidate.encode("ascii")
    except UnicodeEncodeError:
        return None
    parts = candidate.split(".")
    if len(candidate) > 253 or any(
        not part
        or len(part) > 63
        or part.startswith("-")
        or part.endswith("-")
        or not part.replace("-", "").isalnum()
        for part in parts
    ):
        return None
    return candidate.lower()


def _valid_http_port(value: str) -> bool:
    return (
        1 <= len(value) <= 5 and value.isascii() and value.isdigit() and 1 <= int(value) <= 65_535
    )


def _looks_like_legacy_ipv4(value: str) -> bool:
    parts = value.split(".")
    if not 1 <= len(parts) <= 4:
        return False

    def numeric(part: str) -> bool:
        if part.casefold().startswith("0x"):
            digits = part[2:]
            return bool(digits) and all(char in "0123456789abcdefABCDEF" for char in digits)
        return bool(part) and part.isascii() and part.isdigit()

    return all(numeric(part) for part in parts)


class DaemonHttpConfig(_DaemonSection):
    max_connections: int = Field(256, ge=1, le=100_000)
    max_request_body_bytes: int = Field(1_048_576, ge=1_024, le=64 * 1_048_576)
    request_timeout_seconds: float = Field(30.0, gt=0, le=600)
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "[::1]")

    @field_validator("allowed_hosts")
    @classmethod
    def _safe_hosts(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if not values or "*" in values:
            raise ValueError("HTTP Host validation requires an exact non-wildcard allowlist")
        canonical = tuple(canonical_http_host(value, allow_port=False) for value in values)
        if any(value is None for value in canonical):
            raise ValueError(
                "allowed_hosts entries must be host names or IP literals without ports"
            )
        normalized = tuple(value for value in canonical if value is not None)
        if len(set(normalized)) != len(normalized):
            raise ValueError("allowed_hosts must be unique")
        return normalized


class DaemonMcpConfig(_DaemonSection):
    mode: Literal["sessionful", "stateless"] = "sessionful"
    max_sessions: int = Field(64, ge=1, le=10_000)
    session_idle_seconds: float = Field(900.0, gt=0, le=86_400)
    session_absolute_seconds: float = Field(14_400.0, gt=0, le=604_800)

    @model_validator(mode="after")
    def _session_bounds(self) -> DaemonMcpConfig:
        if self.session_idle_seconds > self.session_absolute_seconds:
            raise ValueError("MCP idle timeout may not exceed the absolute timeout")
        return self


class DaemonSseConfig(_DaemonSection):
    replay_events_per_hive: int = Field(2_048, ge=1, le=1_000_000)
    replay_total_bytes: int = Field(64 * 1_048_576, ge=65_536, le=4 * 1_073_741_824)
    client_queue_events: int = Field(256, ge=1, le=100_000)
    max_clients: int = Field(128, ge=1, le=100_000)
    heartbeat_seconds: float = Field(15.0, gt=0, le=300)


class DaemonActivityConfig(_DaemonSection):
    max_body_bytes: int = Field(262_144, ge=1_024, le=16 * 1_048_576)
    max_records_per_read: int = Field(1_000, ge=1, le=100_000)
    max_inventory_roots: int = Field(256, ge=1, le=100_000)
    max_inventory_entries: int = Field(10_000, ge=1, le=1_000_000)
    max_inventory_bytes: int = Field(64 * 1_048_576, ge=1_024, le=4 * 1_073_741_824)
    idempotency_retention_seconds: float = Field(604_800.0, gt=0, le=31_536_000)


class DaemonTerminalConfig(_DaemonSection):
    """Reserved limits; availability remains false until the PTY verdict is consumed."""

    available: Literal[False] = False
    attach_token_ttl_seconds: float = Field(30.0, gt=0, le=120)
    max_sessions: int = Field(8, ge=1, le=1_000)
    client_queue_bytes: int = Field(262_144, ge=4_096, le=16 * 1_048_576)
    idle_seconds: float = Field(900.0, gt=0, le=86_400)
    absolute_seconds: float = Field(14_400.0, gt=0, le=86_400)

    @model_validator(mode="after")
    def _timeout_bounds(self) -> DaemonTerminalConfig:
        if self.idle_seconds > self.absolute_seconds:
            raise ValueError("terminal idle timeout may not exceed the absolute timeout")
        return self


class DaemonShutdownConfig(_DaemonSection):
    graceful_seconds: float = Field(30.0, gt=0, le=300)
    request_drain_seconds: float = Field(10.0, ge=0, le=300)
    telemetry_flush_seconds: float = Field(3.0, ge=0, le=30)

    @model_validator(mode="after")
    def _fits_total(self) -> DaemonShutdownConfig:
        if self.request_drain_seconds + self.telemetry_flush_seconds > self.graceful_seconds:
            raise ValueError("drain and telemetry budgets must fit graceful_seconds")
        return self


class DaemonStatusConfig(_DaemonSection):
    dependency_probe_timeout_seconds: float = Field(2.0, gt=0, le=30)
    dependency_probe_interval_seconds: float = Field(10.0, gt=0, le=300)
    run_journal_stale_after_seconds: float = Field(
        900.0,
        gt=0,
        le=604_800,
        description=(
            "Maximum age of the newest observed run journal before factory coverage and the "
            "run-journals dependency become explicitly stale."
        ),
    )
    readiness_timeout_seconds: float = Field(
        2.0,
        gt=0,
        le=300,
        description=(
            "Seconds `bh host daemon status`, doctor and hive readiness wait for the daemon's "
            "authenticated readiness response; past it readiness is reported unknown, not failed. "
            "Env override: BH_HOST_DAEMON_READINESS_TIMEOUT."
        ),
    )


class DaemonFailoverConfig(_DaemonSection):
    """The director's unattended failover loop (bh-16347.5). Off by default and opt-in per
    host; it runs only beside a ``dolt-server`` HQ (startup refuses ``git`` HQ)."""

    enabled: bool = Field(
        False,
        description=(
            "Run the director failover loop in this daemon: observe every placed frame's "
            "server-stamped session staleness and CAS a due frame's hives to a successor. "
            "Needs dolt-server HQ and the director credential (hq.sql.placement_writer)."
        ),
    )
    interval_seconds: float = Field(
        60.0,
        gt=0,
        le=3_600,
        description=(
            "Seconds between failover observations. Must stay well under failover_after / 2, "
            "or every observation gap resets the observed window and nothing ever fails over."
        ),
    )
    max_primary_spread: int = Field(
        2,
        ge=1,
        description=(
            "bh doctor warns when the busiest eligible executor holds more hive primaries than "
            "the least busy one by more than this. Placement spreads primaries (failover picks "
            "the executor holding the fewest) but never moves a placed hive just to rebalance."
        ),
    )
    operator_settings: Path | None = Field(
        None,
        description=(
            "Absolute path of the operator settings file carrying hq.sql.placement_writer. "
            "When unset, BH_HQ_OPERATOR_SETTINGS in the daemon's environment is used."
        ),
    )

    @field_validator("operator_settings")
    @classmethod
    def _absolute(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("failover operator_settings must be an absolute path")
        return value


class DaemonConfigRefreshConfig(_DaemonSection):
    """Keeping the cross-process effective-config entry young (bh-73lptm). Off by default."""

    enabled: bool = Field(
        False,
        description=(
            "Start a short `bh` child shortly before this host's cached effective HQ config "
            "runs out, so the next command does not wait for the read. No command uses an older "
            "config than without it (`hq.sql.cache_ttl` still bounds it). SQL-route HQ in "
            "trusted authority mode only; elsewhere the child does nothing."
        ),
    )


class HostDaemonConfig(_DaemonSection):
    """All listener/security/resource limits validated as one host-local boundary."""

    enabled: bool = False
    bind: str = "127.0.0.1"
    port: int = Field(8737, ge=1, le=65_535)
    auth: DaemonAuthConfig = Field(default_factory=DaemonAuthConfig)
    tls: DaemonTlsConfig = Field(default_factory=DaemonTlsConfig)
    proxy: DaemonProxyConfig = Field(default_factory=DaemonProxyConfig)
    cors: DaemonCorsConfig = Field(default_factory=DaemonCorsConfig)
    http: DaemonHttpConfig = Field(default_factory=DaemonHttpConfig)
    mcp: DaemonMcpConfig = Field(default_factory=DaemonMcpConfig)
    sse: DaemonSseConfig = Field(default_factory=DaemonSseConfig)
    activity: DaemonActivityConfig = Field(default_factory=DaemonActivityConfig)
    terminal: DaemonTerminalConfig = Field(default_factory=DaemonTerminalConfig)
    shutdown: DaemonShutdownConfig = Field(default_factory=DaemonShutdownConfig)
    status: DaemonStatusConfig = Field(default_factory=DaemonStatusConfig)
    failover: DaemonFailoverConfig = Field(default_factory=DaemonFailoverConfig)
    config_refresh: DaemonConfigRefreshConfig = Field(default_factory=DaemonConfigRefreshConfig)

    @field_validator("bind")
    @classmethod
    def _bind_is_an_ip(cls, value: str) -> str:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError as exc:
            raise ValueError("daemon bind must be an exact IP address") from exc

    @model_validator(mode="after")
    def _secure_exposure(self) -> HostDaemonConfig:
        bind = ipaddress.ip_address(self.bind)
        if not bind.is_loopback and not (self.tls.enabled or self.proxy.tls_terminating):
            raise ValueError("non-loopback daemon bind requires direct TLS or trusted TLS proxy")
        if self.enabled and self.auth.credential_file is None:
            raise ValueError("enabled daemon requires auth.credential_file")
        values = (
            self.http.request_timeout_seconds,
            self.mcp.session_idle_seconds,
            self.mcp.session_absolute_seconds,
            self.sse.heartbeat_seconds,
            self.shutdown.graceful_seconds,
        )
        if not all(math.isfinite(value) for value in values):
            raise ValueError("daemon durations must be finite")
        return self


__all__ = (
    "DaemonActivityConfig",
    "DaemonAuthConfig",
    "DaemonCorsConfig",
    "DaemonFailoverConfig",
    "DaemonHttpConfig",
    "DaemonMcpConfig",
    "DaemonProxyConfig",
    "DaemonShutdownConfig",
    "DaemonSseConfig",
    "DaemonStatusConfig",
    "DaemonTerminalConfig",
    "DaemonTlsConfig",
    "HostDaemonConfig",
    "canonical_http_host",
)
