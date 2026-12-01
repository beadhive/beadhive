"""Error KINDS for the replay oracle (bh-x2fmk1, ADR Decision 9 rule 2: errors match by kind).

A failing command is compared by its exit code and its KIND, never its message text, so a port
may reword a message but may not turn one failure into another. rust-anything compared errors as
stderr text (bh-y2pzwq); the kinds below replace that for every case with a non-zero exit.

THE KINDS (the whole vocabulary; a recording that fits none is refused, not guessed):

``none``
    exit status 0. Nothing failed; stderr is still compared exactly (no loosening).

``exception:<Type>``
    ``src/beadhive/cli_root.py`` prints an uncaught exception as ``✗ <Type>: <message>`` on stderr,
    where ``<Type>`` is the exception CLASS NAME. The kind is the class name of the FIRST such
    line, anchored at the start of a line. Nested ``  ↳ <Type>: ...`` leaf lines of an exception
    group are indented, so they are not the kind. A message after the colon is never part of the
    kind. ``<Type>`` must be an identifier (dots allowed); anything else is not a token.

``bd-passthrough``
    a ``bh bd ...`` / ``bh work issue|list|ready ...`` style verb that hands the work to ``bd``
    and exits non-zero with bd's own text (``Issue <id> not found``, ``Hint: ...``), so it prints
    NO ``✗ <Type>:`` token. The kind is DECLARED by the recorder (``bd_passthrough=True``) and
    recorded in the digest-covered entry; a live replay is of this kind when the exit is non-zero
    and no ``✗ <Type>:`` token appears. A port that prints a typed token instead (or exits 0) is a
    DIFFERENT kind and fails. The words bd chooses are bd's, not ours, so they are not compared.

Everything else that exits non-zero with no token (a bare ``✗ <free text>`` usage refusal, a
traceback, a silent exit 1) has NO defined kind: ``classify`` raises ``UnclassifiedError`` and the
case is not recorded until someone defines the kind, rather than being filed under a catch-all.

THE LOOSENING. For any case whose kind is not ``none`` the stderr TEXT is not compared on replay.
That loosening is named ``errors-by-kind``, recorded in the entry (``stderr_compare: "kind"``,
covered by the digest), printed on the first line of the verdict as ``FLAGGED[errors-by-kind]``,
and re-derived on verify: an entry whose recorded kind or comparison mode disagrees with its own
files fails. Stdout and the exit status are still compared exactly.
"""

from __future__ import annotations

import re

from harness.oracle_errors import OracleError

__all__ = [
    "BD_PASSTHROUGH",
    "KIND_FLAG",
    "NONE",
    "UnclassifiedError",
    "classify",
    "compare_mode",
    "exception_kind",
]

NONE = "none"
BD_PASSTHROUGH = "bd-passthrough"
EXCEPTION_PREFIX = "exception:"
#: The name of the loosening, printed as ``FLAGGED[errors-by-kind]``.
KIND_FLAG = "errors-by-kind"

# ``✗ <Type>:`` at the start of a line, as printed by cli_root.py.
_TOKEN = re.compile(r"^✗ ([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*):", re.MULTILINE)


class UnclassifiedError(OracleError):
    """A failing command has no defined error kind (or contradicts the declared one)."""


def exception_kind(stderr: str) -> str | None:
    """``exception:<Type>`` from the first ``✗ <Type>:`` line of ``stderr``, else ``None``."""
    match = _TOKEN.search(stderr)
    return EXCEPTION_PREFIX + match.group(1) if match else None


def classify(status: int, stderr: str, *, bd_passthrough: bool = False) -> str:
    """The error kind of one run. Raises ``UnclassifiedError`` when it has none (see module doc)."""
    token = exception_kind(stderr)
    if status == 0:
        if bd_passthrough:
            raise UnclassifiedError("bd_passthrough declared but the command exited 0")
        return NONE
    if bd_passthrough:
        if token is not None:
            raise UnclassifiedError(
                f"declared bd-passthrough but stderr carries a typed token ({token})"
            )
        return BD_PASSTHROUGH
    if token is None:
        raise UnclassifiedError(
            f"exit {status} with no '✗ <Type>:' token and not declared bd-passthrough: "
            "no defined error kind"
        )
    return token


def compare_mode(kind: str) -> str:
    """``exact`` stderr comparison for a success, ``kind`` (the loosening) for any failure."""
    return "exact" if kind == NONE else "kind"
