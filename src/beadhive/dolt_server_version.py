"""The one definition of which Dolt server versions HQ over SQL accepts (bh-bwo53).

Every HQ SQL identity check (``hq_sql_config``, ``hq_sql_operator``, ``hq_sql_receiver``,
``hq_sql_runtime`` and the release catalog store in ``hq_release_catalog``) reads
``DOLT_VERSION()`` next to the principal, database and branch. Each first refuses a principal,
database or branch mismatch with its own fixed message, then hands the version to
:func:`refuse_unsupported_dolt_version`, which raises the site's own exception type with the
same fixed message followed by the version seen and the versions allowed (bh-arwla), chained
from :class:`UnsupportedDoltVersion`. Before bh-bwo53 each of those checks compared against its
own ``"2.3.5"`` literal; ``tests/test_dolt_server_version.py`` fails if a version read reaches
anything but that call.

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
from collections.abc import Callable

#: Exact ``DOLT_VERSION()`` strings an HQ SQL endpoint may report (bh-e11pm):
#:
#: * ``2.7.7``, the toolchain pin, after the write-guard re-evaluation (bh-rvznw, bh-i9pfdm), the
#:   version-aware semantics tests (bh-9adc1) and the qualification of every HQ SQL test and the
#:   hq-storage packages on it (bh-6q7g3);
#: * ``2.3.5``, the previous pin, kept as best effort. It must stay: every HQ server runs it today,
#:   and hq-service accepts nothing else, so an HQ server can move only after hq-service and every
#:   bh client that reads it over SQL accept 2.7.7 (docs/UPGRADING.md has the order). Its
#:   behaviour is still pinned where it differs (``MEASURED_DOLT_SEMANTICS``, the canary profiles).
#:
#: Nothing between them (2.4.x to 2.7.6) and no later 2.7.x was run, so none is accepted. Add a
#: version only after the same work for it.
SUPPORTED_DOLT_SERVER_VERSIONS: frozenset[str] = frozenset({"2.3.5", "2.7.7"})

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


def refuse_unsupported_dolt_version(
    version: object, error: Callable[[str], Exception], mismatch: str
) -> None:
    """Return if ``version`` is supported, else raise ``error`` (the call site's own exception
    type) whose text is the site's fixed ``mismatch`` message, then ``": "`` and the
    :class:`UnsupportedDoltVersion` text, chained from that error.

    Call it after the site's principal, database and branch check, so a mismatch there keeps
    its message and is never reported as a version problem. The appended text quotes the
    version only through :func:`describe_dolt_version`: a short version-shaped value, else its
    type and length, never other server text.
    """
    try:
        require_supported_dolt_version(version)
    except UnsupportedDoltVersion as unsupported:
        raise error(f"{mismatch}: {unsupported}") from unsupported
