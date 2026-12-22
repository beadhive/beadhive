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
green ``check`` of the same tree. It is never routed remotely. A tree without the manifest runs no
probe; a manifest that does not parse is a red probe (the change broke it), never a silent skip.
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
    "PROBE_KEY",
    "Manifest",
    "ManifestError",
    "Plan",
    "PolicyGroup",
    "parse_manifest",
    "plan",
    "select",
]

#: The gate key name the probe runs and records under.
PROBE_KEY = "stateful-probe"
MANIFEST_SCHEMA = 1
DEFAULT_KEY = "stateful"
#: A selected path must survive a shell word split and a ``just`` variadic argument unchanged.
SAFE_PATH = re.compile(r"[A-Za-z0-9_./-]+")


class ManifestError(ValueError):
    """The probe manifest at the validated tree is not a valid schema-1 manifest."""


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


def select(manifest: Manifest, changed: Sequence[str], present: Callable[[str], bool]) -> Selection:
    """The probe's test selection for ``changed`` paths (pure; ``present`` answers at head).

    A changed path selects itself when it matches ``tests``, no ``exclude`` glob, and still
    exists at head. A policy group is added whole when any changed path matches its ``when``;
    only its tests that exist at head run. The union is sorted and de-duplicated."""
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
    return Selection(changed_tests=changed_tests, groups=groups, tests=tests, unsafe=unsafe)


@dataclass(frozen=True)
class Plan:
    """One gate's probe: a synthetic required key, or ``key`` None with the reason why not.

    ``lines`` are the human report the gate prints before it runs anything. ``broken`` names a
    manifest that did not parse: ``key`` is then a placeholder the gate records red without
    running it."""

    key: AttestKey | None
    lines: tuple[str, ...] = ()
    selection: Selection | None = None
    full_key_seconds: float | None = None
    broken: str = ""


def _skip(line: str) -> Plan:
    return Plan(key=None, lines=(f"  · {PROBE_KEY}: {line}",))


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
) -> Plan:
    """Decide whether this gate runs the probe, and with which tests.

    ``invalidated(keys)`` is the gate's impact resolver over ``keys``: it answers
    ``(invalidated key names, changed paths, fallback reason)``. ``present(paths)`` answers which
    of ``paths`` exist at the validated tree. Nothing is read for a phase the probe does not run
    at, and nothing is resolved when the gate already runs the full key."""
    if not enabled or phase is None or phase not in phases:
        return Plan(key=None)
    text = read_manifest()
    if text is None:
        return Plan(key=None)  # this tree declares no probe
    try:
        manifest = parse_manifest(text)
    except ManifestError as exc:
        return Plan(
            key=AttestKey(name=PROBE_KEY, cmd=f"# invalid probe manifest {manifest_path}"),
            broken=f"{manifest_path}: {exc}",
            lines=(f"  ✗ {PROBE_KEY}: the probe manifest {manifest_path} is invalid: {exc}",),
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
    if not selection.tests:
        return _skip(
            f"not selected — {full.name} is invalidated, but no changed test module or "
            "repo-policy trigger is in the change"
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
    for path in selection.unsafe:
        lines.append(f"    ! not run (unsafe for a shell word): {path!r}")
    return Plan(
        key=key,
        lines=tuple(lines),
        selection=selection,
        full_key_seconds=seconds,
    )
