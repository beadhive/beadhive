"""Error KINDS for the replay oracle (bh-x2fmk1, ADR Decision 9 rule 2: errors match by kind).

A failing command is compared by its exit code and its KIND, never its message text, so a port
may reword a message but may not turn one failure into another. rust-anything compared errors as
stderr text (bh-y2pzwq); the kinds below replace that for every case with a non-zero exit.

THE KINDS (the whole vocabulary; a recording that fits none is refused, not guessed):

``none``
    exit status 0. Nothing failed; stderr is still compared exactly (no loosening).

``exception:<Type>``
    ``src/beadhive/cli_root.py`` prints an uncaught exception as ``✗ <Type>: <message>`` on stderr,
    where ``<Type>`` is ``type(exc).__name__``, a bare CLASS NAME. The kind is the class name of
    the FIRST such line, anchored at the start of a line (an indented line is never a token). The
    name must have a class shape (``[A-Z][A-Za-z0-9_]*``), so the free-text refusals that also
    start ``✗ word:`` (``✗ refusing:``, ``✗ bh:``, ``✗ runtime_unavailable:``) are NOT tokens, and
    the generic words ``Error``, ``Usage``, ``Hint``, ``Warning`` and ``Note`` are excluded too. For
    ``ExceptionGroup``/``BaseExceptionGroup`` the cause is part of the kind: the sorted leaf types
    of the indented ``  ↳ <Type>:`` lines, as ``exception:ExceptionGroup[KeyError,OSError]``.

``bd-passthrough``
    a verb that hands its argv to ``bd`` and exits non-zero with bd's own text (``Issue <id> not
    found``, ``Hint: ...``), so it prints NO ``✗ <Type>:`` token. It is DECLARED by the recorder
    (``bd_passthrough=True``) and only for the operations in ``BD_OPERATIONS`` (``bd``,
    ``hq.bd``, ``work.issue``, ``work.list``, ``work.ready``) that the catalog also marks
    ``surfaces.cli.passthrough.mode == "opaque-argv"``. Other opaque-argv operations (``git``,
    ``hub``, ``toolchain.exec``, ``checkpoint.run``) do not hand argv to bd, so declaring it on them
    or on any other operation is refused at recording and fails verify. ``hq.intake`` does hand
    argv to bd, but it is left out because it prints its own bh banner on stderr, so its stderr is
    not bd's alone.
    Its stderr is the text of the same bd run in the same fixture, so it is compared EXACTLY after
    the recorded normalizers: nothing is loosened. A traceback, a silent exit, a missing-binary
    message or a typed token is therefore a different kind or a text mismatch.

``refusal``
    a non-zero exit whose MESSAGE is the contract and that names no class: a free-text
    ``✗ <message>`` refusal (``✗ nope.key is not set``, ``✗ no such bead: ...``), or a click usage
    error (exit 2, printed as a rich ``Error`` box). It is DECLARED per case by the recorder
    (``refusal=True``), never auto-detected, and its stderr is compared EXACTLY after the recorded
    normalizers, so a port that rewords the message FAILS. Recording is REFUSED when the stderr
    carries a line-anchored ``✗ <Type>:`` token (use ``exception:<Type>`` then), when the case is a
    declared bd-passthrough (bd's text is not bh's), or when the command exited 0. Exact stderr
    loosens nothing, but the declaration is a choice, so it is recorded in the digest-covered entry,
    re-derived on verify, and named on the first line of the verdict as
    ``FLAGGED[declared-refusal]``.

WHAT HAS NO KIND (unrecordable: ``classify`` raises ``UnclassifiedError``): a non-zero exit that
declares neither ``bd_passthrough`` nor ``refusal`` and prints no ``✗ <Type>:`` token. The recorder
must pick one; this module never guesses. ``bh --version`` has no catalog operation (bh-ormz3p).

THE LOOSENING. For any case whose kind is ``exception:...`` the stderr TEXT is not compared on
replay. That loosening is named ``errors-by-kind``, recorded in the entry
(``stderr_compare: "kind"``, covered by the digest), printed on the first line of the verdict as
``FLAGGED[errors-by-kind]``, and re-derived on verify: an entry whose recorded kind or comparison
mode disagrees with its own files fails. Stdout and the exit status are still compared exactly.
"""

from __future__ import annotations

import re

from harness.oracle_errors import OracleError

__all__ = [
    "BD_OPERATIONS",
    "BD_PASSTHROUGH",
    "KIND_FLAG",
    "NONE",
    "REFUSAL",
    "REFUSAL_FLAG",
    "UnclassifiedError",
    "classify",
    "compare_mode",
    "exception_kind",
]

NONE = "none"
#: The only operations whose argv goes to ``bd``; a bd-passthrough kind is refused elsewhere.
BD_OPERATIONS = frozenset({"bd", "hq.bd", "work.issue", "work.list", "work.ready"})
BD_PASSTHROUGH = "bd-passthrough"
REFUSAL = "refusal"
EXCEPTION_PREFIX = "exception:"
#: The name of the loosening, printed as ``FLAGGED[errors-by-kind]``.
KIND_FLAG = "errors-by-kind"
#: The name of the declaration that a case compares a free-text refusal exactly (loosens nothing).
REFUSAL_FLAG = "declared-refusal"

_NAME = r"[A-Z][A-Z0-9_]*[a-z][A-Za-z0-9_]*"  # a capital, and at least one lowercase letter
# ``✗ <Type>:`` at the start of a line, as printed by cli_root.py.
_TOKEN = re.compile(rf"^✗ ({_NAME}):", re.MULTILINE)
_LEAF = re.compile(rf"^  ↳ ({_NAME}):", re.MULTILINE)
_GENERIC = frozenset({"Error", "Usage", "Hint", "Warning", "Note", "Refusing"})
_GROUPS = frozenset({"ExceptionGroup", "BaseExceptionGroup"})


class UnclassifiedError(OracleError):
    """A failing command has no defined error kind (or contradicts the declared one)."""


def exception_kind(stderr: str) -> str | None:
    """``exception:<Type>`` from the first ``✗ <Type>:`` line of ``stderr``, else ``None``."""
    for match in _TOKEN.finditer(stderr):
        name = match.group(1)
        if name in _GENERIC:
            continue
        if name in _GROUPS:
            # cli_root prints the leaves last, so every ``  ↳ <Type>:`` line after the group is one
            # (a multi-line message cannot hide a leaf behind a contiguous-block rule).
            leaves = sorted(m.group(1) for m in _LEAF.finditer(stderr, match.end()))
            return f"{EXCEPTION_PREFIX}{name}[{','.join(leaves)}]"
        return EXCEPTION_PREFIX + name
    return None


def classify(
    status: int, stderr: str, *, bd_passthrough: bool = False, refusal: bool = False
) -> str:
    """The error kind of one run. Raises ``UnclassifiedError`` when it has none (see module doc)."""
    if type(status) is not int:
        raise UnclassifiedError(f"exit status {status!r} is not an int")
    token = exception_kind(stderr)
    if refusal and bd_passthrough:
        raise UnclassifiedError("a case is either a refusal or a bd-passthrough, not both")
    if refusal:
        if status == 0:
            raise UnclassifiedError("refusal declared but the command exited 0")
        if token is not None:
            raise UnclassifiedError(
                f"declared refusal but stderr carries a typed token ({token}); "
                "record it as that exception kind"
            )
        return REFUSAL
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
    """``exact`` stderr comparison for a success and a bd passthrough; ``kind`` (the loosening,
    flagged ``errors-by-kind``) for a typed exception."""
    return "kind" if kind.startswith(EXCEPTION_PREFIX) else "exact"
