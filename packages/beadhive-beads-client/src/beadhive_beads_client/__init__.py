"""Beadhive's supported Beads ``/v0`` service boundary (bd >=1.3.0,<2)."""

from .session import (
    BATCH_GET_MAX_IDS,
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
    capability_gated_operations,
    cli_compatibility_operations,
    load_operation_matrix,
)

__all__ = [
    "BATCH_GET_MAX_IDS",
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
    "capability_gated_operations",
    "cli_compatibility_operations",
    "load_operation_matrix",
]
