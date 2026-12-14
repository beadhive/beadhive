"""Beadhive's supported Beads ``/v0`` service boundary (bd >=1.3.0,<2)."""

from .session import (
    CLIENT_WIRE_REVISION,
    BeadsSession,
    CapabilityMissing,
    CliCompatibilityRequired,
    ExpectedContext,
    IncompatibleService,
    IndeterminateWrite,
    LocalEndpoint,
    RemoteEndpoint,
    ServiceProblem,
    SessionTimeout,
    WireRevisionUnsupported,
    cli_compatibility_operations,
    load_operation_matrix,
)

__all__ = [
    "CLIENT_WIRE_REVISION",
    "BeadsSession",
    "CapabilityMissing",
    "CliCompatibilityRequired",
    "ExpectedContext",
    "IncompatibleService",
    "IndeterminateWrite",
    "LocalEndpoint",
    "RemoteEndpoint",
    "ServiceProblem",
    "SessionTimeout",
    "WireRevisionUnsupported",
    "cli_compatibility_operations",
    "load_operation_matrix",
]
