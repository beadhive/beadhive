"""Replay-oracle case format: record, digest and verify trycmd-compatible cases (bh-xk9y1k).

The oracle is OUR OWN, a Python harness over ``tests/harness`` run inside ``scripts/hermetic.sh``
(ADR ``rust-front-end-python-payload-adr.md``, Decision 9 / A9). It borrows rust-anything's case
format and gate checks, and none of its tooling. This module owns the FORMAT, RECORDING and DIGEST
VERIFICATION only. Later beads plug into the marked extension points and are not here:

* normalizers (``bh-7fq9mp``, landed): named noise rewrites in ``oracle_normalizers``, recorded by
  name, re-applied on replay, printed on the verdict's first line; a recording runs the command
  TWICE and refuses any difference the named normalizers do not cover;
* effect dumpers (``bh-4bq1ed``): ``record_case(effects_dumper=...)``; a dumper from
  ``oracle_effects`` declares its loosenings, recorded in the entry and printed on replay;
* errors by kind (``bh-x2fmk1``, landed): ``oracle_kinds``; a failing case is compared by exit
  status plus error KIND, with the loosened stderr named ``errors-by-kind`` on the first line;
* declared ``refusal`` (``bh-3pt7x8.3``): a free-text refusal or click usage error, compared by exit
  status plus EXACT stderr, named ``declared-refusal`` on the first line.

LAYOUT. One folder per catalog operation, named by the operation (``config.get``)::

    <root>/<operation>/<case>.toml      trycmd case: bin.name, args, status.code
    <root>/<operation>/<case>.stdout    what the command printed (normalized), UTF-8
    <root>/<operation>/<case>.stderr    same for stderr
    <root>/<operation>/<case>.effects   the fixture dump taken after the run (empty until dumpers)
    <root>/<operation>/cases.json       a digest and the provenance, per case

PROVENANCE lives in ``cases.json`` (so ``<case>.toml`` stays plain trycmd) and every case records:
the catalog operation, the wire release, the payload version and the Python MINOR version.
CPython 3.12+ sums floats differently from 3.11 (``bh-n0tooh`` E4), so bytes differ across minors:
a recording is refused under any minor but the pinned one (``PINNED_PYTHON_MINOR``), and a replay
under another minor than the case was recorded under fails, loudly, unless the caller opts in.
The minor is read from the running interpreter only; there is no override parameter.

DIGEST. sha256 over the four files (by name, with lengths), the case name, the format version and
the canonical JSON of the WHOLE ``cases.json`` entry minus the digest itself (provenance,
normalizers, anything else), so no field of the entry can be edited unnoticed. Verifying
a folder fails on a hand edit (digest mismatch), on a deleted digest entry (case files with no
entry) and on an entry whose files are gone. There is no bypass: rust-anything's ``edit-accept``
control passed silently, and ours must not (``bh-y2pzwq``).
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any

from harness import oracle_kinds as kinds
from harness import oracle_normalizers as norms
from harness import oracle_spawn_slots as spawn_slots
from harness.isolation_port import isolation
from harness.oracle_errors import OracleError, UnknownNormalizer
from harness.oracle_normalizers import Normalizer

#: The Python minor every recording is pinned to (``.python-version``). Bumping it means a full
#: re-record, because float formatting bytes differ across minors.
PINNED_PYTHON_MINOR = "3.12"

FORMAT_VERSION = 1
CASES_FILE = "cases.json"
CASE_SUFFIXES = (".toml", ".stdout", ".stderr", ".effects")
_REPO = Path(__file__).resolve().parents[2]
WIRE_ROOT = _REPO / "docs" / "schemas" / "wire"
PROVENANCE_KEYS = ("operation", "wire_release", "payload_version", "python_minor")


class FenceError(OracleError):
    """A real command was about to run outside the hermetic fence."""


class PythonMinorError(OracleError):
    """A recording was attempted under a Python minor other than the pinned one."""


class SchemaViolation(OracleError):
    """``--json`` stdout is not valid against the operation's wire schema."""


class UnstableRecording(OracleError):
    """Two runs of the same command differ after the named normalizers (unnamed noise)."""


class UnknownOperation(OracleError):
    """The named operation (or argv) is not in the wire release's operation catalog."""


@dataclass(frozen=True)
class CommandResult:
    status: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str]], CommandResult]
EffectsDumper = Callable[[], str]

#: The loosening a dumper with no ``loosenings`` attribute is recorded under: ``<prefix>:<name>``.
UNDECLARED_LOOSENING = "effects:undeclared"


def undeclared_loosening(name: str) -> dict[str, str]:
    """The loosening map of a dumper that declares nothing: one ``effects:undeclared:<name>``."""
    key = f"{UNDECLARED_LOOSENING}:{name}"
    return {key: hashlib.sha256(key.encode()).hexdigest()}


def dumper_loosenings(dumper: EffectsDumper | None, name: str = "effects_dumper") -> dict[str, str]:
    """What ``dumper`` loosens, as ``{name: fingerprint}`` (ADR Decision 9 rule 3).

    An ``oracle_effects.Dumper`` declares its map; an empty map means it loosens nothing. A plain
    callable has no ``loosenings`` and may rewrite anything, so it is NEVER read as "loosens
    nothing": it is ``effects:undeclared:<name>``, recorded and printed like any other loosening.
    A ``loosenings`` that is not a ``{str: str}`` mapping raises ``OracleError``.
    """
    if dumper is None:
        return {}
    declared = getattr(dumper, "loosenings", None)
    if declared is None:
        return undeclared_loosening(name)
    if not isinstance(declared, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in declared.items()
    ):
        raise OracleError(f"{name}: 'loosenings' must map names to fingerprints")
    return dict(declared)


def before_run(dumper: EffectsDumper | None) -> None:
    """Call the dumper's ``before_run`` hook, if it has one: the moment after fixture setup and
    before the command runs (a bead dumper snapshots the ids that already exist there).
    ``record_case`` calls it before EVERY run (after the reset) and ``replay_case`` before the
    live run."""
    hook = getattr(dumper, "before_run", None)
    if hook is not None:
        hook()


@dataclass(frozen=True)
class Provenance:
    operation: str
    wire_release: str
    payload_version: str
    python_minor: str

    def as_dict(self) -> dict[str, str]:
        return {key: getattr(self, key) for key in PROVENANCE_KEYS}


@dataclass(frozen=True)
class Case:
    name: str
    args: tuple[str, ...]
    status: int
    stdout: str
    stderr: str
    effects: str
    provenance: Provenance
    normalizers: tuple[str, ...] = ()
    error_kind: str = kinds.NONE
    #: ``{name: fingerprint}`` of what the effects dumper loosens (``oracle_effects.Dumper``).
    effects_loosenings: Mapping[str, str] = field(default_factory=dict)
    #: The fixture the case was recorded in: ``{"template", "digest"}`` plus optional strings (the
    #: corpus adds ``cwd`` and ``effects``). Part of the entry, so the digest covers it and a replay
    #: builds the SAME fixture (bh-m53a0u, S5 of bh-0clmey). Empty: the runner's default fixture.
    fixture: Mapping[str, str] = field(default_factory=dict)


@dataclass
class Report:
    """Result of verifying or replaying; ``ok`` is False when ``problems`` is non-empty.

    ``flags`` are loud-but-passing notes: an opted-in Python minor mismatch, or the normalizers a
    replay applied. ``flag_names`` are the names of the loosenings behind them (for example
    ``allow-python-minor-mismatch`` or ``normalizer:timestamp``). Both are printed on the FIRST
    line of ``summary()`` as ``FLAGGED[<names>]: <notes>``, so loosening is never invisible, and
    the line is printed whether the verdict is ok or FAILED.
    """

    problems: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    flag_names: list[str] = field(default_factory=list)
    checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.problems

    def flag(self, name: str, note: str | None = None) -> None:
        if name not in self.flag_names:
            self.flag_names.append(name)
        if note is not None:
            self.flags.append(note)

    def summary(self) -> str:
        head = ""
        if self.flag_names:
            head = f"FLAGGED[{', '.join(self.flag_names)}]: " + "; ".join(self.flags) + "\n"
        verdict = "ok" if self.ok else f"FAILED ({len(self.problems)} problems)"
        body = "".join(f"\n  - {p}" for p in self.problems)
        return f"{head}{verdict}: {self.checked} cases checked{body}"


# --- environment ------------------------------------------------------------------------------


def current_python_minor() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def payload_version() -> str:
    return metadata.version("beadhive")


def latest_wire_release(wire_root: Path = WIRE_ROOT) -> str:
    return json.loads((wire_root / "index.json").read_text())["latest"]


def require_fence() -> None:
    """Refuse to spawn a real command outside ``scripts/hermetic.sh``."""
    if not isolation.inside_fence():
        raise FenceError(
            "refusing to run a recorded command outside an isolation fence "
            f"({isolation.FENCE_MARKER[0]} is not {isolation.FENCE_MARKER[1]}); "
            "run through scripts/isolate"
        )


def subprocess_runner(
    argv0: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    timeout: float = 180.0,
) -> Runner:
    """A ``Runner`` that spawns ``argv0 + args`` for real. Fenced: it refuses outside the fence.

    Each spawn holds one run-wide permit (``oracle_spawn_slots``, bh-19uiwt), so a full lane runs at
    most that many real ``bh`` children at once. ``timeout`` is a hang guard only, and its clock
    starts once the permit is held: queueing for a permit is never charged to it.
    """

    def run(args: Sequence[str]) -> CommandResult:
        require_fence()
        with spawn_slots.permit():
            proc = subprocess.run(
                [*argv0, *args],
                env=dict(env) if env is not None else None,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        return CommandResult(proc.returncode, proc.stdout, proc.stderr)

    return run


# --- wire catalog and schema validation -------------------------------------------------------


def _release_dir(wire_release: str, wire_root: Path) -> Path:
    directory = wire_root / f"v{wire_release}"
    if not directory.is_dir():
        raise UnknownOperation(f"wire release {wire_release} is not published under {wire_root}")
    return directory


def load_catalog(wire_release: str, wire_root: Path = WIRE_ROOT) -> dict[str, dict[str, Any]]:
    """Operations of one wire release, keyed by catalog name."""
    path = _release_dir(wire_release, wire_root) / "operation-catalog-v1.json"
    return {op["name"]: op for op in json.loads(path.read_text())["operations"]}


def _catalog_operation(operation: str, wire_release: str, wire_root: Path) -> dict[str, Any]:
    catalog = load_catalog(wire_release, wire_root)
    if operation not in catalog:
        raise UnknownOperation(f"{operation!r} is not in the {wire_release} operation catalog")
    return catalog[operation]


def _require_passthrough_operation(op: Mapping[str, Any]) -> None:
    mode = (op["surfaces"].get("cli", {}).get("passthrough") or {}).get("mode")
    if op["name"] not in kinds.BD_OPERATIONS or mode != "opaque-argv":
        raise kinds.UnclassifiedError(
            f"bd-passthrough is only for {sorted(kinds.BD_OPERATIONS)}; "
            f"{op['name']!r} does not hand its argv to bd (catalog passthrough mode {mode!r})"
        )


#: The root callback's hive-routing options (``cli_root._root``): ``-a``/``--all`` and
#: ``--hive <hive>``. They are the only tokens a case may put before the command path, so a
#: routed passthrough (``bh --hive fx bd show ...``, bh-huzz9g) or the payload's refusal of
#: routing on another verb is recordable under the operation it names.
_ROOT_ROUTING_FLAGS = frozenset({"-a", "--all"})
_ROOT_ROUTING_VALUED = "--hive"


def _command_args(args: Sequence[str]) -> list[str]:
    """``args`` without a leading run of root routing options."""
    rest = list(args)
    while rest:
        if rest[0] in _ROOT_ROUTING_FLAGS or rest[0].startswith(f"{_ROOT_ROUTING_VALUED}="):
            rest = rest[1:]
        elif rest[0] == _ROOT_ROUTING_VALUED and len(rest) > 1:
            rest = rest[2:]
        else:
            break
    return rest


def _check_args_match_operation(op: dict[str, Any], args: Sequence[str]) -> None:
    path = op["surfaces"].get("cli", {}).get("path")
    if path is None:
        raise UnknownOperation(f"{op['name']!r} has no CLI surface to record")
    tokens = path.split()
    if _command_args(args)[: len(tokens)] != tokens:
        raise UnknownOperation(f"args {list(args)!r} do not invoke {op['name']!r} ({path!r})")


def validate_wire_json(
    operation: str, text: str, wire_release: str, wire_root: Path = WIRE_ROOT
) -> None:
    """Validate ``--json`` stdout against the operation's ``result_schema``; raise on failure."""
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    op = _catalog_operation(operation, wire_release, wire_root)
    directory = _release_dir(wire_release, wire_root)
    manifest = json.loads((directory / "release.json").read_text())
    schemas: dict[str, dict[str, Any]] = {}
    for artifact in manifest["artifacts"]:
        path = directory / artifact["path"]
        if path.name.endswith(".schema.json"):
            schemas[artifact["id"]] = json.loads(path.read_text())
    schema = schemas.get(op["result_schema"])
    if schema is None:
        raise SchemaViolation(f"{operation}: no schema for {op['result_schema']} in {wire_release}")
    try:
        instance = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SchemaViolation(f"{operation}: stdout is not valid JSON: {exc}") from exc
    registry: Registry = Registry()
    for uri, body in schemas.items():
        registry = registry.with_resource(
            uri, Resource.from_contents(body, default_specification=DRAFT202012)
        )
    validator = Draft202012Validator(schema, registry=registry)
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.path) or "<root>"
        raise SchemaViolation(
            f"{operation}: stdout violates {op['result_schema']} at {where}: {first.message}"
        )


# --- case files and digests -------------------------------------------------------------------


def _toml_string(value: str) -> str:
    """A TOML basic string. JSON escaping covers C0 controls; DEL is escaped here too, and the
    result is round-tripped through ``tomllib`` so an unrepresentable value fails loudly."""
    text = json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if tomllib.loads(f"v = {text}")["v"] != value:
        raise OracleError(f"cannot represent {value!r} in a TOML case file")
    return text


def render_case_toml(args: Sequence[str], status: int) -> str:
    items = ", ".join(_toml_string(a) for a in args)
    return f'bin.name = "bh"\nargs = [{items}]\nstatus.code = {status}\nfs.sandbox = true\n'


def case_digest(name: str, files: Mapping[str, bytes], entry: Mapping[str, Any]) -> str:
    """sha256 over the case name, the format version, the four case files (name + length +
    bytes) and the canonical JSON of the ``cases.json`` entry minus its own ``digest``."""
    digest = hashlib.sha256()
    digest.update(f"oracle-case/{FORMAT_VERSION}\n{name}\n".encode())
    for suffix in CASE_SUFFIXES:
        data = files[suffix]
        digest.update(f"{suffix}:{len(data)}\n".encode())
        digest.update(data)
    body = {k: v for k, v in entry.items() if k != "digest"}
    digest.update(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest()


def _case_files(folder: Path, name: str) -> dict[str, bytes]:
    return {suffix: (folder / f"{name}{suffix}").read_bytes() for suffix in CASE_SUFFIXES}


def _read_index(folder: Path) -> dict[str, Any]:
    path = folder / CASES_FILE
    if not path.exists():
        return {"format_version": FORMAT_VERSION, "cases": {}}
    return json.loads(path.read_text())


def _write_index(folder: Path, index: dict[str, Any]) -> None:
    text = json.dumps(index, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    (folder / CASES_FILE).write_text(text, encoding="utf-8")


def _resolve(normalizers: Sequence[str | Normalizer]) -> tuple[Normalizer, ...]:
    """Registered normalizers for names or objects. An object must BE the registered one, so a
    replay (which re-applies by name) rewrites exactly what the recording rewrote."""
    resolved: list[Normalizer] = []
    for item in normalizers:
        name = item if isinstance(item, str) else getattr(item, "name", None)
        (registered,) = norms.resolve([name])  # type: ignore[list-item]
        if not isinstance(item, str) and item is not registered:
            raise UnknownNormalizer(f"normalizer {name!r} is not the registered one")
        resolved.append(registered)
    if len({n.name for n in resolved}) != len(resolved):
        raise UnknownNormalizer("duplicate normalizer in one case")
    return tuple(resolved)


def record_case(
    root: Path,
    *,
    name: str,
    operation: str,
    args: Sequence[str],
    runner: Runner,
    wire_release: str | None = None,
    wire_root: Path = WIRE_ROOT,
    expect_json: bool | None = None,
    normalizers: Sequence[str | Normalizer] = (),
    runs: int = 2,
    reset: Callable[[], None] | None = None,
    effects_dumper: EffectsDumper | None = None,
    bd_passthrough: bool = False,
    refusal: bool = False,
    fixture: Mapping[str, str] | None = None,
) -> Case:
    """Run ``args`` ``runs`` times through ``runner`` and write the case, its files and its digest.

    Refused, with nothing written, when: the operation or argv is not in the catalog; the Python
    minor is not the pinned one; or ``--json`` stdout does not validate against the operation's
    wire schema (validated on the RAW stdout, before any normalizer rewrites it); or when the
    command run ``runs`` times (the TWO-RUNS rule, default 2, minimum 2) gives different status,
    stdout or stderr after the named normalizers. Noise that is not covered by a named normalizer
    is a recording failure, never a silent wildcard. The runs share ONE fixture: a command that
    mutates it (bh-4bq1ed, bh-0clmey) must pass ``reset``, called before every run after the first,
    or the second run sees the first run's effects. ``normalizers`` are names from
    ``oracle_normalizers.REGISTRY`` (or those registered objects). A non-zero exit must have a
    defined error kind (``oracle_kinds``): a ``✗ <Type>:`` token, or ``bd_passthrough=True`` for a
    bd-passthrough failure, or ``refusal=True`` for a free-text refusal compared by exact stderr;
    otherwise it is refused (``UnclassifiedError``). ``effects_dumper`` is
    called after EVERY run (before the next reset), its ``before_run`` hook before every run (see
    ``before_run``), and the dumps must agree; what it loosens
    (``dumper_loosenings``, ``effects:undeclared:effects_dumper`` for a plain callable) is recorded
    in the entry and covered by the digest. ``fixture`` (``{"template": name, "digest": sha256}``,
    plus optional strings) is recorded the same way: the replayer rebuilds that fixture.
    """
    if runs < 2:
        raise OracleError("the two-runs rule needs at least 2 runs")
    chosen = _resolve(normalizers)
    release = wire_release or latest_wire_release(wire_root)
    minor = current_python_minor()
    if minor != PINNED_PYTHON_MINOR:
        raise PythonMinorError(
            f"recording under Python {minor}; the oracle is pinned to {PINNED_PYTHON_MINOR} "
            "(float summation differs across minors, bh-n0tooh)"
        )
    if not name or "/" in name or name == "cases":
        raise OracleError(f"invalid case name {name!r}")
    op = _catalog_operation(operation, release, wire_root)
    _check_args_match_operation(op, args)

    loosenings = dumper_loosenings(effects_dumper)
    results = []
    dumps: list[str] = []
    for i in range(runs):
        if i and reset is not None:
            reset()
        before_run(effects_dumper)
        results.append(runner(list(args)))
        # Effects are dumped after EVERY run, before the next reset, and must agree (two-runs rule).
        if effects_dumper is not None:
            dumps.append(effects_dumper())
    result = results[0]
    wants_json = ("--json" in args) if expect_json is None else expect_json
    # Only a successful run owes the wire schema: an error exit prints a message, not the result.
    # An error exit is classified by kind below (bh-x2fmk1).
    if wants_json and result.status == 0:
        validate_wire_json(operation, result.stdout, release, wire_root)

    stdout = norms.apply(chosen, result.stdout)
    stderr = norms.apply(chosen, result.stderr)
    for i, other in enumerate(results[1:], start=2):
        unstable = [
            what
            for what, a, b in (
                ("status", result.status, other.status),
                ("stdout", stdout, norms.apply(chosen, other.stdout)),
                ("stderr", stderr, norms.apply(chosen, other.stderr)),
            )
            if a != b
        ]
        if unstable:
            raise UnstableRecording(
                f"{operation}/{name}: run {i} differs from run 1 in {', '.join(unstable)} after "
                f"normalizers [{', '.join(n.name for n in chosen)}]; name the noise or fix the case"
            )

    if len(set(dumps)) > 1:
        raise UnstableRecording(
            f"{operation}/{name}: the effects dump differs between runs; name the noise in the "
            "dumper (a declared loosening) or fix the case"
        )

    if bd_passthrough:
        _require_passthrough_operation(op)
    # Runs agree on status and stderr above, so they agree on the kind.
    error_kind = kinds.classify(
        result.status, stderr, bd_passthrough=bd_passthrough, refusal=refusal
    )

    case = Case(
        name=name,
        args=tuple(args),
        status=result.status,
        stdout=stdout,
        stderr=stderr,
        effects=dumps[0] if dumps else "",
        effects_loosenings=loosenings,
        provenance=Provenance(operation, release, payload_version(), minor),
        normalizers=tuple(n.name for n in chosen),
        error_kind=error_kind,
        fixture=dict(fixture or {}),
    )
    write_case(root, case)
    return case


def write_case(root: Path, case: Case) -> None:
    folder = root / case.provenance.operation
    folder.mkdir(parents=True, exist_ok=True)
    files = {
        ".toml": render_case_toml(case.args, case.status).encode(),
        ".stdout": case.stdout.encode(),
        ".stderr": case.stderr.encode(),
        ".effects": case.effects.encode(),
    }
    for suffix, data in files.items():
        (folder / f"{case.name}{suffix}").write_bytes(data)
    index = _read_index(folder)
    entry: dict[str, Any] = {
        "normalizers": list(case.normalizers),
        "normalizer_fingerprints": norms.fingerprints(case.normalizers),
        "error_kind": case.error_kind,
        "stderr_compare": kinds.compare_mode(case.error_kind),
        **case.provenance.as_dict(),
    }
    if case.effects_loosenings:
        entry["effects_loosenings"] = dict(sorted(case.effects_loosenings.items()))
    if case.fixture:
        entry["fixture"] = dict(sorted(case.fixture.items()))
    entry["digest"] = case_digest(case.name, files, entry)
    index["cases"][case.name] = entry
    _write_index(folder, index)


def load_case(folder: Path, name: str) -> Case:
    """Read a case back from its files and its index entry (no verification)."""
    spec = tomllib.loads((folder / f"{name}.toml").read_text(encoding="utf-8"))
    entry = _read_index(folder)["cases"][name]
    return Case(
        name=name,
        args=tuple(spec["args"]),
        status=spec["status"]["code"],
        stdout=(folder / f"{name}.stdout").read_text(encoding="utf-8"),
        stderr=(folder / f"{name}.stderr").read_text(encoding="utf-8"),
        effects=(folder / f"{name}.effects").read_text(encoding="utf-8"),
        provenance=Provenance(**{key: entry[key] for key in PROVENANCE_KEYS}),
        normalizers=tuple(entry.get("normalizers", ())),
        error_kind=entry["error_kind"],
        effects_loosenings=dict(entry.get("effects_loosenings", {})),
        fixture=dict(entry.get("fixture", {})),
    )


# --- verification and replay ------------------------------------------------------------------


def _on_disk_case_names(folder: Path) -> set[str]:
    names: set[str] = set()
    for path in folder.iterdir():
        if path.name != CASES_FILE and path.suffix in CASE_SUFFIXES:
            names.add(path.name[: -len(path.suffix)])
    return names


def verify_folder(
    folder: Path,
    report: Report | None = None,
    *,
    allow_minor_mismatch: bool = False,
    note_normalizers: bool = True,
) -> Report:
    """Check every case in one operation folder against its digest. No silent bypass.

    A case fails when its files differ from the recorded digest, when its files exist with no
    digest entry (deleted entry), when an entry has no files, when a file of the four is missing,
    when the recording is not under the pinned Python minor, or when the running minor differs from
    the recorded one (a flag instead of a failure only with ``allow_minor_mismatch=True``). A
    folder with no cases, an unknown ``format_version`` and a malformed ``cases.json`` also fail.
    A case whose recorded ``normalizers`` are not a list of registered names fails (an unknown
    name is never skipped); the registered ones it uses are flagged on the first line of the
    summary as ``normalizer:<name>`` (``note_normalizers``; replay notes its own case instead).
    """
    report = report or Report()
    running = current_python_minor()
    try:
        index = _read_index(folder)
    except (json.JSONDecodeError, OSError) as exc:
        report.problems.append(f"{folder.name}: unreadable {CASES_FILE}: {exc}")
        return report
    version_ok = (
        isinstance(index, dict)
        and type(index.get("format_version")) is int
        and index["format_version"] == FORMAT_VERSION
    )
    if not version_ok:
        version = index.get("format_version") if isinstance(index, dict) else None
        report.problems.append(
            f"{folder.name}: unsupported {CASES_FILE} format_version {version!r}"
            f" (expected {FORMAT_VERSION})"
        )
        return report
    entries = index.get("cases")
    if not isinstance(entries, dict) or not all(isinstance(e, dict) for e in entries.values()):
        report.problems.append(
            f"{folder.name}: malformed {CASES_FILE}: 'cases' must map names to objects"
        )
        return report
    on_disk = _on_disk_case_names(folder)
    if not on_disk and not entries:
        report.problems.append(f"{folder.name}: operation folder has no cases")

    for name in sorted(on_disk - entries.keys()):
        report.problems.append(f"{folder.name}/{name}: files exist but no digest entry")
    for name in sorted(entries.keys() - on_disk):
        report.problems.append(f"{folder.name}/{name}: digest entry but no case files")
    for name in sorted(on_disk & entries.keys()):
        label = f"{folder.name}/{name}"
        report.checked += 1
        entry = entries[name]
        missing = [s for s in CASE_SUFFIXES if not (folder / f"{name}{s}").exists()]
        if missing:
            report.problems.append(f"{label}: missing files {', '.join(missing)}")
            continue
        recorded = entry.get("normalizers")
        if not isinstance(recorded, list) or not all(isinstance(n, str) for n in recorded):
            report.problems.append(f"{label}: 'normalizers' must be a list of names")
            continue
        try:
            expected = norms.fingerprints(recorded)
        except UnknownNormalizer as exc:
            report.problems.append(f"{label}: {exc}")
            continue
        if entry.get("normalizer_fingerprints") != expected:
            report.problems.append(
                f"{label}: normalizer fingerprints differ from the registry "
                "(a pattern changed since the recording; re-record)"
            )
            continue
        problem = _check_kind(folder, name, entry)
        if problem:
            report.problems.append(f"{label}: {problem}")
            continue
        loosened = entry.get("effects_loosenings", {})
        if not isinstance(loosened, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in loosened.items()
        ):
            report.problems.append(f"{label}: 'effects_loosenings' must map names to fingerprints")
            continue
        fixture = entry.get("fixture", {})
        if not isinstance(fixture, dict) or (
            fixture and not {"template", "digest"} <= set(fixture)
        ):
            report.problems.append(f"{label}: 'fixture' needs 'template' and 'digest'")
            continue
        if not all(isinstance(k, str) and isinstance(v, str) and v for k, v in fixture.items()):
            report.problems.append(f"{label}: 'fixture' must map names to non-empty strings")
            continue
        if note_normalizers:
            if entry["error_kind"] == kinds.REFUSAL:
                report.flag(
                    kinds.REFUSAL_FLAG, f"{label} declares a refusal (exact stderr compared)"
                )
            if entry["stderr_compare"] == "kind":
                report.flag(
                    kinds.KIND_FLAG, f"{label} compares errors by kind {entry['error_kind']}"
                )
            for n in loosened:
                report.flag(n, f"{label} loosens its effects dump: {n}")
            for n in recorded:
                report.flag(f"normalizer:{n}", f"{label} applies normalizer {n}")
        provenance = {key: entry.get(key) for key in PROVENANCE_KEYS}
        if any(not isinstance(v, str) for v in provenance.values()):
            report.problems.append(f"{label}: incomplete provenance in {CASES_FILE}")
            continue
        if provenance["operation"] != folder.name:
            report.problems.append(f"{label}: provenance operation is {provenance['operation']!r}")
        if case_digest(name, _case_files(folder, name), entry) != entry.get("digest"):
            report.problems.append(f"{label}: digest mismatch (edited by hand or re-recorded)")
        recorded_minor = provenance["python_minor"]
        if recorded_minor != PINNED_PYTHON_MINOR:
            report.problems.append(
                f"{label}: recorded under Python {recorded_minor}, pinned {PINNED_PYTHON_MINOR}"
            )
        elif running != recorded_minor:
            message = f"{label}: recorded under Python {recorded_minor}, running {running}"
            if allow_minor_mismatch:
                report.flag("allow-python-minor-mismatch", message)
            else:
                report.problems.append(message)
    return report


def _check_kind(folder: Path, name: str, entry: Mapping[str, Any]) -> str | None:
    """Re-derive the kind and comparison mode from the case's own files; ``None`` when they agree
    with the entry, else the problem. An entry with no kind fails (re-record), never defaults."""
    kind, mode = entry.get("error_kind"), entry.get("stderr_compare")
    if not isinstance(kind, str) or not isinstance(mode, str):
        return "entry has no 'error_kind'/'stderr_compare' (re-record)"
    try:
        status = tomllib.loads((folder / f"{name}.toml").read_text(encoding="utf-8"))["status"][
            "code"
        ]
        if kind == kinds.BD_PASSTHROUGH:
            op = _catalog_operation(entry["operation"], entry["wire_release"], WIRE_ROOT)
            _require_passthrough_operation(op)
        stderr = (folder / f"{name}.stderr").read_text(encoding="utf-8")
        derived = kinds.classify(
            status,
            stderr,
            bd_passthrough=(kind == kinds.BD_PASSTHROUGH),
            refusal=(kind == kinds.REFUSAL),
        )
    except (OSError, KeyError, TypeError, ValueError, OracleError) as exc:
        return f"error kind cannot be derived from the case files: {exc}"
    if derived != kind or mode != kinds.compare_mode(kind):
        return f"recorded error kind {kind!r}/{mode!r} disagrees with the files ({derived!r})"
    return None


def verify_corpus(root: Path, **options: Any) -> Report:
    """Verify every operation folder under ``root``. A missing root, a root with no operation
    folders and a corpus with no cases at all FAIL: a typo'd path must never read as green. A
    folder with case files but no ``cases.json`` fails too (its digests were deleted)."""
    report = Report()
    if not root.is_dir():
        report.problems.append(f"{root}: corpus root is not a directory")
        return report
    folders = sorted(p for p in root.iterdir() if p.is_dir())
    if not folders:
        report.problems.append(f"{root}: corpus has no operation folders")
    for folder in folders:
        verify_folder(folder, report, **options)
    if folders and report.checked == 0 and report.ok:
        report.problems.append(f"{root}: corpus has no cases")
    return report


def replay_case(
    folder: Path,
    name: str,
    runner: Runner,
    *,
    effects_dumper: EffectsDumper | None = None,
    allow_minor_mismatch: bool = False,
) -> Report:
    """Verify the case's digest FIRST, then run it and compare status, stdout and stderr.

    The live stdout and stderr are rewritten with the normalizers RECORDED in the entry (by name,
    from the registry) before an exact comparison; the recorded files were rewritten the same way.
    A recorded name that is not registered fails in verification, before anything runs. Every
    normalizer applied is flagged on the first line of the verdict, and so is every recorded effects
    loosening. The ``effects_dumper`` must declare exactly the recorded loosenings (a plain callable
    declares ``effects:undeclared:effects_dumper``), or the replay fails before it is called.
    """
    report = Report()
    try:
        known = _read_index(folder).get("cases", {})
    except (json.JSONDecodeError, OSError, AttributeError):
        known = {}
    if not isinstance(known, dict) or name not in known:
        report.problems.append(f"{folder.name}/{name}: no digest entry")
        return report
    verify_folder(folder, report, allow_minor_mismatch=allow_minor_mismatch, note_normalizers=False)
    if not report.ok:
        return report
    case = load_case(folder, name)
    chosen = norms.resolve(case.normalizers)
    label = f"{folder.name}/{name}"
    for n in case.normalizers:
        report.flag(f"normalizer:{n}", f"{label} applied normalizer {n}")
    before_run(effects_dumper)
    live = runner(list(case.args))
    live = CommandResult(
        live.status, norms.apply(chosen, live.stdout), norms.apply(chosen, live.stderr)
    )
    if live.status != case.status:
        report.problems.append(f"{label}: status {live.status}, recorded {case.status}")
    if live.stdout != case.stdout:
        report.problems.append(f"{label}: stdout differs from the recording")
    if case.error_kind == kinds.REFUSAL:
        report.flag(kinds.REFUSAL_FLAG, f"{label} declares a refusal (exact stderr compared)")
    if kinds.compare_mode(case.error_kind) == "exact":
        if live.stderr != case.stderr:
            report.problems.append(f"{label}: stderr differs from the recording")
    else:
        report.flag(kinds.KIND_FLAG, f"{label} compares errors by kind {case.error_kind}")
        try:
            live_kind = kinds.classify(
                live.status, live.stderr, bd_passthrough=case.error_kind == kinds.BD_PASSTHROUGH
            )
        except kinds.UnclassifiedError as exc:
            live_kind = f"unclassified ({exc})"
        if live_kind != case.error_kind:
            report.problems.append(f"{label}: error kind {live_kind}, recorded {case.error_kind}")
    for n in case.effects_loosenings:
        report.flag(n, f"{label} loosens its effects dump: {n}")
    if (case.effects or case.effects_loosenings) and effects_dumper is None:
        report.problems.append(f"{label}: effects recorded but no dumper supplied")
    elif effects_dumper is not None:
        declared = dumper_loosenings(effects_dumper)
        if declared != dict(case.effects_loosenings):
            report.problems.append(
                f"{label}: effects dumper declares loosenings {sorted(declared)} but the case "
                f"recorded {sorted(case.effects_loosenings)} (or a fingerprint differs)"
            )
        elif effects_dumper() != case.effects:
            report.problems.append(f"{label}: effects differ from the recording")
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """``python tests/harness/oracle_cases.py verify <root>``: digest-verify a corpus offline."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] != "verify":
        print("usage: oracle_cases.py verify <corpus-root>", file=sys.stderr)
        return 2
    report = verify_corpus(Path(args[1]))
    print(report.summary())
    return 0 if report.ok else 1


if __name__ == "__main__":
    print(f"python {platform.python_version()}", file=sys.stderr)
    raise SystemExit(main())
