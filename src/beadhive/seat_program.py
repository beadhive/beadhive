"""Does the program a seat launch execs resolve? A read-only check, before any claim (bh-hywm7).

The ``local`` runtime and the seat manager start a seat by exec-ing the head of the
``work.dispatch.seat_command`` template (``bh-{role}`` by default), and the beadhive package
installs no ``bh-<role>`` program: seat programs are built by ``beadhive/baml-harness`` from a
seat bundle. Without a check, the first sign of a missing one is the spawn's
``FileNotFoundError``, with the bead already claimed (GitHub issue 39, bh-fia7a).

This module answers the question the way the spawn will, and never by running anything:

* the program is the first word of ``shlex.split(template.format(role=role))``, exactly what
  :func:`beadhive.localloop.seat_argv` execs;
* a bare name is searched on the PATH the child gets (``os.get_exec_path(env)``, which is what
  ``subprocess`` searches, falling back to ``os.defpath`` when the env has no ``PATH``);
* a name with a directory part is exec'd as is: absolute paths are checked directly, and a
  relative one resolves against the child's working directory (the bead's worktree);
* "resolves" means a regular file this process may execute (``os.access(..., X_OK)``).

What cannot be known in advance is reported as :data:`UNKNOWN`, never guessed: a relative path
(or a relative ``PATH`` entry) before the worktree is known, and, by construction, anything the
program itself goes on to run (a wrapper such as ``env`` or ``sh -c`` resolves as itself). A
check that says :data:`UNKNOWN` lets the launch go ahead and fail, if it fails, where it does
today.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass

#: The program resolves to an executable file.
FOUND = "found"
#: The program cannot be resolved: the spawn would fail.
MISSING = "missing"
#: The template cannot be turned into an argv at all: the spawn would fail building it.
INVALID = "invalid"
#: Cannot be decided before the launch (a path relative to a worktree not yet known).
UNKNOWN = "unknown"

#: The config key the ``local`` runtime and the seat manager read the template from.
CONFIG_KEY = "work.dispatch.seat_command"
#: How the message names a template that came from ``bh work loop --seat-binary`` or config.
SEAT_COMMAND_SOURCE = f"{CONFIG_KEY} (or `bh work loop --seat-binary`)"
#: How the message names the template a seat manager launched (``--seat-command`` or config).
MANAGER_SOURCE = f"{CONFIG_KEY} (or the seat manager's --seat-command)"
#: How the message names a command from ``bh work loop --baml-required``'s qualified artifact.
BAML_ARTIFACT_SOURCE = "the qualified BAML artifact (`bh work loop --baml-required`)"


@dataclass(frozen=True)
class Resolution:
    """What a seat launch for *role* would exec, and whether it resolves."""

    state: str
    #: The program as the spawn passes it to exec (``argv[0]``); "" when there is none.
    program: str = ""
    #: The file it resolves to, when :data:`FOUND`.
    path: str = ""
    #: Why it is not :data:`FOUND`, in a phrase.
    detail: str = ""

    @property
    def shown(self) -> str:
        """:attr:`program` as it may be printed: an assignment-style first word
        (``API_KEY=…``) keeps its name and loses its value, which may be a secret. Exec takes
        such a word as a file name (there is no shell), so it is :data:`MISSING` either way."""
        name, eq, _value = self.program.partition("=")
        return f"{name}=…" if eq else self.program

    @property
    def refuses(self) -> bool:
        """Would the launch certainly fail? Only :data:`MISSING` and :data:`INVALID` refuse."""
        return self.state in (MISSING, INVALID)


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def resolve(
    program: str,
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> Resolution:
    """Resolve *program* the way exec will for a child started with *env* in *cwd*.

    *env* ``None`` means this process's environment, which is what a seat inherits when its
    runtime passes none. *cwd* ``None`` means the child's working directory is not known yet, so
    anything relative to it is :data:`UNKNOWN`."""
    if not program:
        return Resolution(INVALID, detail="the command is empty")
    environ = os.environ if env is None else env
    if os.sep in program or (os.altsep and os.altsep in program):
        if os.path.isabs(program):
            candidate = program
        elif cwd is None:
            return Resolution(
                UNKNOWN,
                program,
                detail="relative to the bead's worktree, which is known only at launch",
            )
        else:
            candidate = os.path.join(os.fspath(cwd), program)
        if _executable(candidate):
            return Resolution(FOUND, program, path=candidate)
        why = "not executable" if os.path.exists(candidate) else "no such file"
        return Resolution(MISSING, program, detail=why)
    relative: list[str] = []
    for directory in os.get_exec_path(dict(environ)):
        if not os.path.isabs(directory):
            # An empty or relative PATH entry is searched relative to the child's cwd.
            if cwd is None:
                relative.append(directory or ".")
                continue
            directory = os.path.join(os.fspath(cwd), directory)
        candidate = os.path.join(directory, program)
        if _executable(candidate):
            return Resolution(FOUND, program, path=candidate)
    if relative:
        return Resolution(
            UNKNOWN,
            program,
            detail=f"not on the absolute PATH entries; the relative ones ({', '.join(relative)}) "
            "are searched from the bead's worktree, known only at launch",
        )
    return Resolution(MISSING, program, detail="not on the seat's PATH, or not executable")


def program_for(command: str, role: str) -> str:
    """The program a launch of *command* for *role* execs: what
    :func:`beadhive.localloop.seat_argv` puts first. Raises ``ValueError`` (or the ``format``
    error) for a template that cannot be built, as the spawn would."""
    head = shlex.split(command.format(role=role))
    return head[0] if head else ""


def check(
    command: str,
    role: str,
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> Resolution:
    """:func:`resolve` the program *command* runs for *role*; :data:`INVALID` for a template
    the launch could not build either."""
    try:
        program = program_for(command, role)
    except (ValueError, KeyError, IndexError, AttributeError, TypeError) as exc:
        # The exception text can quote the template, so only its type is reported.
        return Resolution(INVALID, detail=f"the template cannot be built ({type(exc).__name__})")
    return resolve(program, env=env, cwd=cwd)


def refusal_text(resolution: Resolution, *, role: str, source: str = SEAT_COMMAND_SOURCE) -> str:
    """The one-line refusal for a :attr:`Resolution.refuses` result: the program, the config
    key its command comes from, and how to get one that resolves.

    It never repeats the command template: its arguments may carry credentials
    (``bh-{role} --api-key …``), and this text reaches stderr, the dispatch log, the pass
    report, ``bh hive ready`` and, through the seat manager, the bead. The program is shown
    through :attr:`Resolution.shown`, which drops an assignment's value."""
    if resolution.state == INVALID:
        return (
            f"seat_program_missing: the {role} seat command from {source} cannot be "
            f"launched: {resolution.detail}. Set {CONFIG_KEY} to a command whose first word "
            "is the seat program, with {role} for the role name."
        )
    return (
        f"seat_program_missing: the {role} seat program {resolution.shown!r} cannot be "
        f"resolved ({resolution.detail}). It is the first word of {source}. The beadhive "
        "package installs no bh-<role> seat programs: they are built by beadhive/baml-harness "
        "from a seat bundle. Install the seat program where it resolves, or set "
        f"{CONFIG_KEY} to one that does (a wrapper, or "
        "`python3 /path/to/tests/fixtures/stub_seat.py` for a no-op run)."
    )


def refusal(
    command: str,
    role: str,
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    source: str = SEAT_COMMAND_SOURCE,
) -> str | None:
    """The refusal for a launch of *command* for *role* that would certainly fail, else
    ``None`` (it resolves, or that cannot be known yet)."""
    resolution = check(command, role, env=env, cwd=cwd)
    if not resolution.refuses:
        return None
    return refusal_text(resolution, role=role, source=source)
