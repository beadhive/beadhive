"""Exception types shared by the replay-oracle modules (bh-7fq9mp)."""

from __future__ import annotations


class OracleError(Exception):
    """Base class: the oracle refused to record or verify."""


class UnknownNormalizer(OracleError):
    """A recorded or requested normalizer name is not registered (or is not the registered one)."""
