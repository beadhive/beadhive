"""The one definition of which Dolt server versions HQ over SQL accepts (bh-bwo53).

Every HQ SQL identity check (``hq_sql_config``, ``hq_sql_operator``, ``hq_sql_receiver`` and
``hq_sql_runtime``) reads ``DOLT_VERSION()`` next to the principal, database and branch, and
refuses the endpoint unless :func:`is_supported_dolt_version` accepts the value. Before this
module each of those checks compared against its own ``"2.3.5"`` literal;
``tests/test_dolt_server_version.py`` now fails if a hard-coded Dolt version comparison comes
back in those modules.

The accepted set is an explicit set of exact version strings, not a range: a value is
supported only when it is a plain ``str`` equal to one member. Pre-release and build suffixes
(``2.3.5-rc1``, ``2.3.5+abc``), a ``v`` prefix, surrounding whitespace, a shorter or longer
dotted form, the empty string and every non-string value are refused. Extending support means
adding the measured version to :data:`SUPPORTED_DOLT_SERVER_VERSIONS`; nothing else widens it.

This is the server-identity fence, not the toolchain pin: ``setup.SUPPORTED_DOLT_VERSION`` is
the version the published support statement and the toolchain name, and it can differ from
this set while a move between Dolt versions is in progress.
"""

from __future__ import annotations

import re

#: Exact ``DOLT_VERSION()`` strings an HQ SQL endpoint may report. Unchanged by bh-bwo53:
#: still only 2.3.5. Add a version here only after the write-guard re-evaluation and the canary
#: re-pin for it (bh-rvznw, bh-9adc1, bh-6q7g3).
SUPPORTED_DOLT_SERVER_VERSIONS: frozenset[str] = frozenset({"2.3.5"})

#: What an error may quote of a refused value: a short dotted version with an optional short
#: suffix. Anything else is described by its type and length only, so a refusal never echoes
#: unbounded or arbitrary server text.
_QUOTABLE = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,3}(?:[-+][0-9A-Za-z.-]{1,32})?")


class UnsupportedDoltVersion(ValueError):
    """A Dolt server reported a version outside :data:`SUPPORTED_DOLT_SERVER_VERSIONS`."""


def is_supported_dolt_version(version: object) -> bool:
    """True only for a plain ``str`` that is exactly one supported version (fail-closed)."""
    return type(version) is str and version in SUPPORTED_DOLT_SERVER_VERSIONS


def allowed_dolt_versions() -> str:
    """The supported set, rendered for a message (sorted, comma-separated)."""
    return ", ".join(sorted(SUPPORTED_DOLT_SERVER_VERSIONS))


def describe_dolt_version(version: object) -> str:
    """A bounded, secret-safe rendering of a reported version for an error message."""
    if type(version) is str and _QUOTABLE.fullmatch(version):
        return repr(version)
    if type(version) is str:
        return f"an unrecognised string of {len(version)} characters"
    return f"a non-string value of type {type(version).__name__}"


def require_supported_dolt_version(version: object) -> str:
    """Return ``version`` if supported, else raise :class:`UnsupportedDoltVersion` naming the
    version seen (bounded by :func:`describe_dolt_version`) and the versions allowed."""
    if is_supported_dolt_version(version):
        return version  # type: ignore[return-value]
    raise UnsupportedDoltVersion(
        f"Dolt server version {describe_dolt_version(version)} is not supported; "
        f"supported: {allowed_dolt_versions()}"
    )
