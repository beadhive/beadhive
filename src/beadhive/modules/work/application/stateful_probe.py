"""The stateful probe: impact-selected stateful tests at check/submit (bh-k4g7z0).

The phase profiles that ``check`` and ``submit`` use may leave the ``stateful`` key out (it is the
slowest root lane), so two kinds of red used to surface only at ``finish``, under the validation
lock: a test the stateful lane's enforcing data-read guard rejects, and a whole-repo policy test
(the private-path policy and its siblings) that a new source literal trips. The probe closes that
gap selectively:

* it runs only at the configured phases (``work.gate.stateful_probe``, default ``check`` and
  ``submit``) and only when the gate's own profile does not already run the stateful key;
* it runs only when the hive's existing impact selection (the gate's resolver over the whole
  catalog) invalidates the stateful key, so a change the key would not run for adds nothing;
* it runs the test modules the change added or modified, plus every repo-policy group whose
  ``when`` globs a changed path matches, through the hive's own probe command (by default the
  stateful lane's command and data-read guard, on fewer workers).

What to run is the hive's, declared in an in-tree TOML manifest read from the validated tree::

    schema = 1
    key = "stateful"                       # the catalog key the probe stands in for
    cmd = "just stateful-probe"            # the selected test paths are appended
    tests = ["tests/test_*.py", "tests/*/test_*.py"]   # changed modules that select themselves
    exclude = ["tests/fixtures/*"]

    [[policy]]
    name = "repo-policy"
    when = ["src/*", "tests/*"]            # a changed path matching any of these ...
    tests = ["tests/test_private_path_policy.py"]      # ... adds these

The probe is one more required key of the gate (``stateful-probe``): its command names the exact
selection, so its ledger verdict is keyed by the tree and that selection, and ``submit`` reuses a
green ``check`` of the same tree. It is never routed remotely.

The probe never passes silently (bh-v8umvw):

* A tree without the manifest runs no probe, and says so in a skip line. When the base has the
  manifest the line says that too: the change deleted it, or the tree predates it (an old
  container). The base's manifest is **not** borrowed. Its ``cmd`` names a recipe of the tree it
  was written for, which an older tree does not have (bh-0c2k1i's container before its refresh had
  no ``stateful-probe`` recipe), so borrowing would go red on a missing recipe, not on the tests.
  The line says to refresh the tree from the base instead.
* A git error reading the manifest, or a manifest that does not parse, is a red probe.
* A selected path that is not safe as one shell word is a red probe naming it: the selection is
  appended to a shell command (and, here, a ``just`` variadic), so it cannot be passed unchanged.
* The probe command exits :data:`NOTHING_RAN` (pytest's "no tests collected") when its selection
  runs no test. The gate reports that as a skip, neither green nor blocking, and the ledger keeps
  the exit, so no green verdict is recorded for a run that proved nothing.
* A changed test-support module (a non-test ``.py`` under a ``tests`` glob's directory, such as a
  harness module or ``conftest.py``) is not expanded to the tests that import it. The plan prints
  each one as not expanded; only the declared policy groups add tests for it.
"""

from __future__ import annotations

import re
import shlex
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase

from ..domain.impact import AttestKey

__all__ = [
    "NOTHING_RAN",
    "PROBE_KEY",
    "Manifest",
    "ManifestError",
    "ManifestUnreadable",
    "Plan",
    "PolicyGroup",
    "parse_manifest",
    "plan",
    "nothing_ran",
    "select",
    "support_paths",
]

#: The gate key name the probe runs and records under.
PROBE_KEY = "stateful-probe"
MANIFEST_SCHEMA = 1
DEFAULT_KEY = "stateful"
#: A selected path must survive a shell word split and a ``just`` variadic argument unchanged.
SAFE_PATH = re.compile(r"[A-Za-z0-9_./-]+")
#: The probe command's exit when its selection ran no test (pytest's "no tests collected").
NOTHING_RAN = 5


class ManifestError(ValueError):
    """The probe manifest at the validated tree is not a valid schema-1 manifest."""


class ManifestUnreadable(RuntimeError):
    """Git could not say whether the validated tree has the manifest, or could not read it."""


def nothing_ran(name: str, rc: int | None) -> bool:
    """Whether ``rc`` is the probe reporting that its selection ran no test (a skip, not a pass)."""
    return name == PROBE_KEY and rc == NOTHING_RAN


@dataclass(frozen=True)
class PolicyGroup:
    name: str
    when: tuple[str, ...]
    tests: tuple[str, ...]


@dataclass(frozen=True)
class Manifest:
    cmd: str
    key: str = DEFAULT_KEY
    tests: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    policy: tuple[PolicyGroup, ...] = ()


def _globs(document: Mapping, name: str, where: str) -> tuple[str, ...]:
    value = document.get(name, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ManifestError(f"{where}{name} must be a list of non-empty strings")
    return tuple(value)


def parse_manifest(text: str) -> Manifest:
    """Parse and check one manifest; raise :class:`ManifestError` on any doubt."""
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"not TOML: {exc}") from None
    if document.get("schema") != MANIFEST_SCHEMA:
        raise ManifestError(f"schema must be {MANIFEST_SCHEMA}")
    unknown = sorted(set(document) - {"schema", "key", "cmd", "tests", "exclude", "policy"})
    if unknown:
        raise ManifestError(f"unknown field(s) {unknown}")
    cmd = document.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        raise ManifestError("cmd must be a non-blank command")
    key = document.get("key", DEFAULT_KEY)
    if not isinstance(key, str) or not key:
        raise ManifestError("key must be a non-empty attest key name")
    groups = document.get("policy", [])
    if not isinstance(groups, list) or not all(isinstance(group, dict) for group in groups):
        raise ManifestError("policy must be an array of tables")
    policy: list[PolicyGroup] = []
    for index, group in enumerate(groups):
        where = f"policy[{index}]."
        extra = sorted(set(group) - {"name", "when", "tests"})
        if extra:
            raise ManifestError(f"{where} unknown field(s) {extra}")
        name = group.get("name")
        if not isinstance(name, str) or not name:
            raise ManifestError(f"{where}name must be a non-empty string")
        when, tests = _globs(group, "when", where), _globs(group, "tests", where)
        if not when or not tests:
            raise ManifestError(f"{where}when and tests must not be empty")
        policy.append(PolicyGroup(name=name, when=when, tests=tests))
    return Manifest(
        cmd=cmd.strip(),
        key=key,
        tests=_globs(document, "tests", ""),
        exclude=_globs(document, "exclude", ""),
        policy=tuple(policy),
    )


def _matches(path: str, patterns: Sequence[str]) -> bool:
    return any(fnmatchcase(path, pattern) for pattern in patterns)


@dataclass(frozen=True)
class Selection:
    """What one change selects: its own test modules and the policy groups it triggers."""

    changed_tests: tuple[str, ...]
    groups: tuple[tuple[str, tuple[str, ...]], ...]
    tests: tuple[str, ...]
    unsafe: tuple[str, ...] = ()
    #: Changed test-support modules whose importers are not expanded (see :func:`support_paths`).
    support: tuple[str, ...] = ()


def _glob_root(pattern: str) -> str:
    """The literal directory a glob is anchored in (``tests/`` for ``tests/*/test_*.py``)."""
    literal = re.split(r"[*?\[]", pattern, maxsplit=1)[0]
    return literal[: literal.rfind("/") + 1]


def support_paths(manifest: Manifest, changed: Sequence[str]) -> tuple[str, ...]:
    """Changed Python modules under a ``tests`` glob's directory that are not test modules.

    These are harness modules, ``conftest.py`` and the like: a change to one can break the tests
    that import it, which the probe does not find. They are reported, not expanded."""
    roots = {root for root in map(_glob_root, manifest.tests) if root}
    return tuple(
        sorted(
            path
            for path in set(changed)
            if path.endswith(".py")
            and path.startswith(tuple(roots))
            and not _matches(path, manifest.tests)
            and not _matches(path, manifest.exclude)
        )
    )


def select(manifest: Manifest, changed: Sequence[str], present: Callable[[str], bool]) -> Selection:
    """The probe's test selection for ``changed`` paths (pure; ``present`` answers at head).

    A changed path selects itself when it matches ``tests``, no ``exclude`` glob, and still
    exists at head. A policy group is added whole when any changed path matches its ``when``;
    only its tests that exist at head run. The union is sorted and de-duplicated. A selected
    path unsafe as a shell word is kept out of ``tests`` and named in ``unsafe``."""
    changed_tests = tuple(
        sorted(
            {
                path
                for path in changed
                if _matches(path, manifest.tests)
                and not _matches(path, manifest.exclude)
                and present(path)
            }
        )
    )
    groups = tuple(
        (group.name, tuple(test for test in group.tests if present(test)))
        for group in manifest.policy
        if any(_matches(path, group.when) for path in changed)
    )
    union = sorted({*changed_tests, *(test for _, tests in groups for test in tests)})
    unsafe = tuple(path for path in union if SAFE_PATH.fullmatch(path) is None)
    tests = tuple(path for path in union if SAFE_PATH.fullmatch(path) is not None)
    return Selection(
        changed_tests=changed_tests,
        groups=groups,
        tests=tests,
        unsafe=unsafe,
        support=support_paths(manifest, changed),
    )


@dataclass(frozen=True)
class Plan:
    """One gate's probe: a synthetic required key, or ``key`` None with the reason why not.

    ``lines`` are the human report the gate prints before it runs anything. ``broken`` names why
    the probe is red before it runs (a manifest git could not read or that did not parse, or a
    selection it cannot pass to a shell): ``key`` is then a placeholder the gate records red
    without running it."""

    key: AttestKey | None
    lines: tuple[str, ...] = ()
    selection: Selection | None = None
    full_key_seconds: float | None = None
    broken: str = ""


def _skip(line: str, *more: str) -> Plan:
    return Plan(key=None, lines=(f"  · {PROBE_KEY}: {line}", *more))


def _red(placeholder: str, reason: str, *lines: str) -> Plan:
    return Plan(
        key=AttestKey(name=PROBE_KEY, cmd=f"# {placeholder}"),
        broken=reason,
        lines=lines,
    )


def _support_lines(selection: Selection) -> list[str]:
    if not selection.support:
        return []
    return [
        f"    not expanded: {len(selection.support)} changed test-support module(s); the probe "
        "does not run the tests that import them (the full stateful key does)",
        *(f"      {path}" for path in selection.support),
    ]


def _missing(manifest_path: str, at_base: bool | None) -> Plan:
    if at_base:
        return _skip(
            f"not run — {manifest_path} is at the base but not at this tree: the change deleted "
            "it, or the tree predates it (an old container). The base's manifest is not "
            "borrowed; refresh the tree from its base to get the probe"
        )
    return _skip(f"not run — this tree declares no probe ({manifest_path} is absent)")


def plan(
    *,
    enabled: bool,
    phases: Sequence[str],
    manifest_path: str,
    phase: str | None,
    catalog: Sequence[AttestKey],
    active: Sequence[AttestKey],
    read_manifest: Callable[[], str | None],
    invalidated: Callable[[Sequence[AttestKey]], tuple[tuple[str, ...], tuple[str, ...], str]],
    present: Callable[[Sequence[str]], set[str]],
    full_key_seconds: Callable[[AttestKey], float | None] = lambda key: None,
    base_has_manifest: Callable[[], bool | None] = lambda: None,
) -> Plan:
    """Decide whether this gate runs the probe, and with which tests.

    ``read_manifest()`` answers the validated tree's manifest text, ``None`` when the tree has
    none, and raises :class:`ManifestUnreadable` when git cannot say. ``base_has_manifest()``
    (asked only for a tree without one) answers whether the base has it, ``None`` when unknown.
    ``invalidated(keys)`` is the gate's impact resolver over ``keys``: it answers
    ``(invalidated key names, changed paths, fallback reason)``. ``present(paths)`` answers which
    of ``paths`` exist at the validated tree. Nothing is read for a phase the probe does not run
    at, and nothing is resolved when the gate already runs the full key."""
    if not enabled or phase is None or phase not in phases:
        return Plan(key=None)
    try:
        text = read_manifest()
    except ManifestUnreadable as exc:
        return _red(
            f"unreadable probe manifest {manifest_path}",
            f"{manifest_path}: {exc}",
            f"  ✗ {PROBE_KEY}: cannot read the probe manifest {manifest_path}: {exc}",
        )
    if text is None:
        return _missing(manifest_path, base_has_manifest())
    try:
        manifest = parse_manifest(text)
    except ManifestError as exc:
        return _red(
            f"invalid probe manifest {manifest_path}",
            f"{manifest_path}: {exc}",
            f"  ✗ {PROBE_KEY}: the probe manifest {manifest_path} is invalid: {exc}",
        )
    by_name = {key.name: key for key in catalog}
    if PROBE_KEY in by_name:
        return _skip(f"not run — the catalog already has a key named {PROBE_KEY!r}")
    full = by_name.get(manifest.key)
    if full is None:
        return _skip(f"not run — the manifest's key {manifest.key!r} is not in the catalog")
    if any(key.name == full.name for key in active):
        return _skip(f"not needed — {phase} already runs the full {full.name} key")
    resolvable = tuple(key for key in catalog if not key.is_disabled()) or (full,)
    names, changed, fallback = invalidated(resolvable)
    if full.name not in names:
        return _skip(f"not selected — the change does not invalidate {full.name}")
    candidates = sorted(
        {
            *(path for path in changed if _matches(path, manifest.tests)),
            *(test for group in manifest.policy for test in group.tests),
        }
    )
    at_head = present(candidates)
    selection = select(manifest, changed, lambda path: path in at_head)
    if selection.unsafe:
        names = ", ".join(repr(path) for path in selection.unsafe)
        return _red(
            "unsafe probe selection",
            f"unsafe selected path(s): {names}",
            f"  ✗ {PROBE_KEY}: {len(selection.unsafe)} selected path(s) cannot be passed as one "
            f"shell word, so the probe cannot run them (rename them): {names}",
        )
    if not selection.tests:
        return _skip(
            f"not selected — {full.name} is invalidated, but no changed test module or "
            "repo-policy trigger is in the change",
            *_support_lines(selection),
        )
    seconds = full_key_seconds(full)
    cmd = " ".join([manifest.cmd, *(shlex.quote(path) for path in selection.tests)])
    key = AttestKey(name=PROBE_KEY, cmd=cmd, policy="required")
    cost = (
        f"the full {full.name} key's median is {seconds:.0f}s"
        if seconds
        else f"no measured median for the full {full.name} key yet"
    )
    lines = [
        f"  → {PROBE_KEY}: {len(selection.tests)} test module(s) in place of the full "
        f"{full.name} key ({cost})",
        f"    changed test modules: {len(selection.changed_tests)}",
    ]
    if fallback:
        lines.append(f"    impact fell back ({fallback}); selection is by changed path")
    for name, tests in selection.groups:
        lines.append(f"    policy group {name}: {len(tests)} module(s)")
    lines.extend(f"      {path}" for path in selection.tests)
    lines.extend(_support_lines(selection))
    return Plan(
        key=key,
        lines=tuple(lines),
        selection=selection,
        full_key_seconds=seconds,
    )
