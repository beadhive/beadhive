"""The advisory remote-validation wire contract (bh-ggzzgt.3): request, names, verdict, plan,
collect.

Remote validation runs attest keys for a submitted tree on a remote backend (GitHub Actions
first) and brings back, per key and shard, a verdict JSON plus JUnit reports.  The results are
ADVISORY: they are stored by ``beadhive.validation_records.ingest_advisory`` and never satisfy a
gate.  Four parties meet at this contract and none of them may redefine it:

* the requester (bh-ggzzgt.4) writes a **request file** (:class:`RemoteRequest`, JSON at
  :data:`REQUEST_PATH`) naming the submitted candidate commit C and its tree, commits it as a
  **wrapper commit W** (W's only parent is C; W's tree is C's tree plus :data:`REQUEST_PATH`)
  and pushes W to the validate ref named by :func:`validate_ref_name` (which carries C's short
  sha);
* the workflow (bh-d0q7vs) reads the request from W, expands it into a job matrix
  (:func:`plan`), checks out C (``request.commit``, which must be W's parent) and runs one
  ``just attest-<key>`` job per shard there -- never on W's tree --, writes each shard's
  verdict (:func:`verdict_document`) from the commit and tree it MEASURED and uploads two
  artifacts per shard named by :func:`artifact_name`.  For every key with more than one shard
  it also runs that key's ``collect`` job (the matrix's ``"job": "collect"`` entries), which
  collects the key's selection once, unsharded, and uploads the **collect document**
  (:func:`collect_document`).  On the runner it calls the CLI
  ``python -m beadhive.bootstrap.remote_validation plan|verdict|collect``, which wraps these
  functions;
* the backend (bh-ggzzgt.5, the port in ``beadhive.modules.work.contracts.remote_backend``)
  finds the run by W (the run's head sha), downloads those artifacts, refuses any verdict that
  does not name C, C's tree and the correlated run (``verdict_identity_problem``), reconciles
  every sharded key against its collect document (``reconcile_shards``) and hands each
  remaining verdict to ``ingest_advisory``;
* the advisory store (bh-euyxw3, ``beadhive.validation_records``) owns the record model and the
  store; the verdict's parser, ``parse_advisory_verdict``, lives beside this module in
  :mod:`.advisory_verdict` (re-exported by the store) and reads its field set and patterns from
  here, so there is one definition.

Pure: this module imports the standard library only, and reads no config, HQ, hive, file or
environment (``load_request`` reads the one path it is given).

Conventions (one choice each, used everywhere):

* Shard indexes are **1-based**: ``1 <= index <= count <= MAX_SHARDS``.  An unsharded key is
  shard ``1`` of ``1`` and is named that way too.
* A shard's **label** is ``<key>-<index>-of-<count>``.  Its verdict artifact is
  ``verdict-<label>`` holding exactly one file, ``verdict-<label>.json``; its JUnit artifact is
  ``junit-<label>`` holding the JUnit XML reports (one per pytest invocation) at its root, whose
  file names the verdict lists in ``junit``.
* **Verdicts name the candidate C, never the wrapper W** (bh-dv4eo Recommendation items 1
  and 6): a verdict's ``sha`` is C and its ``tree`` is C's tree, both as the job measured them
  (``git rev-parse HEAD`` / ``git rev-parse 'HEAD^{tree}'`` in its checkout).  When either
  differs from ``request.commit`` / ``request.tree`` the verdict still reports what was
  measured but its outcome is forced to ``error`` (``exit_code`` null): a job that validated
  something else proves nothing about C.
* **A run is identified by (repository, run id)**, and its URL is :func:`run_url` -- never
  attempt-qualified (no ``/attempts/<n>``).  A re-run keeps the id and bumps the attempt; a
  verdict carries the attempt that wrote it in the optional ``run_attempt``.  Any attempt of
  the correlated run id counts (see ``remote_backend.verdict_identity_problem``).
* **A sharded key reconciles by COUNTS** (bh-dv4eo Recommendation item 6): its ``collect``
  artifact is ``collect-<key>-of-<count>`` holding exactly one file,
  ``collect-<key>-of-<count>.json`` (:func:`collect_document`, parsed by :func:`parse_collect`).
  It names C, C's tree and the run exactly as a verdict does, and ``collected.selected`` is the
  number of tests the key selects.  ``remote_backend.reconcile_shards`` fails the key closed
  unless the shards are exactly ``1..count``, none is missing and their JUnit test counts sum
  to ``collected.selected``.  The contract reconciles counts only; that the shards are pairwise
  DISJOINT (no test ran twice while another was dropped) is proved by the workflow's own lane
  (bh-d0q7vs), which compares the shards' test ids.

The three JSON Schemas are rendered from the constants here (:func:`request_json_schema`,
:func:`verdict_json_schema`, :func:`collect_json_schema`) and published under
``docs/schemas/``; regenerate them with
``uv run python -m beadhive.bootstrap.remote_validation schemas docs/schemas``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

__all__ = [
    "ARTIFACT_KINDS",
    "COLLECTED_FIELDS",
    "COLLECT_OPTIONAL_FIELDS",
    "COLLECT_OUTCOMES",
    "COLLECT_REQUIRED_FIELDS",
    "COLLECT_SCHEMA_FILE",
    "COLLECT_SCHEMA_VERSION",
    "DEFAULT_MAX_PARALLEL",
    "HTTPS_URL_PATTERN",
    "JUNIT_FILE_PATTERN",
    "JUNIT_REPORT_GLOB",
    "MAX_JUNIT_FILES",
    "MAX_MATRIX_JOBS",
    "MAX_PARALLEL",
    "MAX_SHARDS",
    "NAME_PATTERN",
    "OBJECT_ID_PATTERN",
    "LEGACY_REF_PREFIX",
    "REF_PREFIX",
    "REQUESTER_PATTERN",
    "REQUEST_FIELDS",
    "REQUEST_PATH",
    "REQUEST_SCHEMA_FILE",
    "REQUEST_SCHEMA_VERSION",
    "SHORT_SHA_LENGTH",
    "VERDICT_COUNT_FIELDS",
    "VERDICT_OPTIONAL_FIELDS",
    "VERDICT_OUTCOMES",
    "VERDICT_REQUIRED_FIELDS",
    "VERDICT_SCHEMA_FILE",
    "VERDICT_SCHEMA_VERSION",
    "ArtifactName",
    "ArtifactNameError",
    "CollectDocumentError",
    "KeyRequest",
    "RemoteRequest",
    "RemoteRequestError",
    "artifact_name",
    "checkout_problems",
    "collect_document",
    "collect_json_schema",
    "collect_text",
    "github_output",
    "dump_request",
    "is_https_url",
    "is_junit_file",
    "is_name",
    "is_object_id",
    "is_repository",
    "load_request",
    "parse_artifact_name",
    "parse_collect",
    "parse_request",
    "parse_validate_ref",
    "plan",
    "published_schemas",
    "request_json_schema",
    "run_url",
    "shard_label",
    "validate_ref_name",
    "verdict_document",
    "verdict_json_schema",
    "verdict_text",
]

# ---- shared patterns ------------------------------------------------------------------------
#
# Each is an ECMA-262-compatible regular expression, used verbatim in the published JSON Schemas
# and, through re.fullmatch, by the Python loaders, so both sides accept the same strings.

#: A key, backend or bead name: 1-128 of ``[A-Za-z0-9._-]``, not starting with ``.``/``_``/``-``.
NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
#: A full git object id: 40 (SHA-1) or 64 (SHA-256) lowercase hex digits.
OBJECT_ID_PATTERN = r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"
#: An https URL of at most 2048 characters with no whitespace or control character.
HTTPS_URL_PATTERN = r"^https://[^\s\x00-\x1f]{1,2040}$"
#: Who asked: a bh actor (``dev/<name>``, ``disp/<name>``) or a plain identity.
REQUESTER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._/@+-]{0,127}$"
#: A JUnit report's plain file name (no directory part), at the root of the JUnit artifact.
JUNIT_FILE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,123}\.xml$"
#: The reports ``scripts/pytest_with_report.py`` writes into ``BH_TEST_REPORT_DIR``.
JUNIT_REPORT_GLOB = "pytest-*.xml"

_PATTERNS: dict[str, re.Pattern[str]] = {}


def _matches(pattern: str, value: object) -> bool:
    if not isinstance(value, str):
        return False
    compiled = _PATTERNS.get(pattern)
    if compiled is None:
        compiled = _PATTERNS[pattern] = re.compile(pattern)
    # fullmatch, not search: Python's ``$`` also matches before a trailing newline.
    return compiled.fullmatch(value) is not None


def is_name(value: object) -> bool:
    """Whether ``value`` is a valid key, backend or bead name (:data:`NAME_PATTERN`)."""
    return _matches(NAME_PATTERN, value)


def is_object_id(value: object) -> bool:
    """Whether ``value`` is a full 40/64-hex git object id (:data:`OBJECT_ID_PATTERN`)."""
    return _matches(OBJECT_ID_PATTERN, value)


def is_https_url(value: object) -> bool:
    """Whether ``value`` is an acceptable https URL (:data:`HTTPS_URL_PATTERN`)."""
    return _matches(HTTPS_URL_PATTERN, value)


def is_junit_file(value: object) -> bool:
    """Whether ``value`` is a plain JUnit report file name (:data:`JUNIT_FILE_PATTERN`)."""
    return _matches(JUNIT_FILE_PATTERN, value)


def is_repository(value: object) -> bool:
    """Whether ``value`` is ``owner/name`` with both parts names (:data:`NAME_PATTERN`)."""
    if not isinstance(value, str) or value.count("/") != 1:
        return False
    owner, name = value.split("/")
    return is_name(owner) and is_name(name)


def run_url(repository: str, run_id: int) -> str:
    """The ONE canonical URL of a remote run: ``https://github.com/<owner>/<repo>/actions/runs/<id>``.

    Shared by the runner (the verdict's ``run_url``) and the backend (``RunRef.run_url``), so a
    verdict and its run compare equal as strings.  Never attempt-qualified: a re-run keeps the
    URL and only bumps the attempt (the verdict's ``run_attempt``).
    """
    if not is_repository(repository):
        raise ValueError(f"run repository must be owner/name: {repository!r}")
    if type(run_id) is not int or run_id < 1:
        raise ValueError(f"run id must be a positive integer: {run_id!r}")
    return f"https://github.com/{repository}/actions/runs/{run_id}"


# ---- bounds and fixed names -----------------------------------------------------------------

REQUEST_SCHEMA_VERSION = 1
#: The verdict schema version; ``validation_records.ADVISORY_SCHEMA_VERSION`` is this value.
VERDICT_SCHEMA_VERSION = 1
#: Where the request file sits in the validate ref's head commit (the only file it adds).
REQUEST_PATH = ".beadhive/validate-request.json"
#: The default validate-ref base (``work.validation_remote.ref_base``, bh-am7yv4) and so the
#: default prefix: every validate ref lives under the EFFECTIVE base, which ``ref_prefix`` may
#: only narrow (a sub-prefix), never leave.
REF_PREFIX = "refs/heads/bh/validate/"
#: The base before ``ref_base`` existed; only the one-window migration sweep deletes from it.
LEGACY_REF_PREFIX = "refs/heads/validate/"
#: Hex digits of ``request.commit`` in a validate ref name.
SHORT_SHA_LENGTH = 12
#: Most shards one key may request.
MAX_SHARDS = 32
#: Most jobs running at once: the GitHub Free plan's concurrent-job limit.
MAX_PARALLEL = 20
#: The default ``max_parallel``: bh-dv4eo Recommendation item 7's 17-job full fan-out (15 key
#: jobs + the 2 ``collect`` jobs :func:`plan` adds for ``stateful`` x 4 and ``integration``
#: x 8), leaving 3 of the account-shared 20 slots for every other run.
DEFAULT_MAX_PARALLEL = 17
#: Most jobs one request may expand to (shard jobs plus ``collect`` jobs): GitHub's per-matrix
#: job limit.
MAX_MATRIX_JOBS = 256
#: Most JUnit reports one verdict may list.
MAX_JUNIT_FILES = 64
#: Published schema file names, under ``docs/schemas/``.
REQUEST_SCHEMA_FILE = "remote-validation-request-v1.schema.json"
VERDICT_SCHEMA_FILE = "advisory-verdict-v1.schema.json"
COLLECT_SCHEMA_FILE = "remote-validation-collect-v1.schema.json"

#: The verdict's field set; ``advisory_verdict.parse_advisory_verdict`` enforces it.
VERDICT_REQUIRED_FIELDS = frozenset(
    {"schema", "tree", "sha", "key", "backend", "run_url", "wall_seconds", "outcome", "exit_code"}
)
VERDICT_OPTIONAL_FIELDS = frozenset(
    {"shard", "job_url", "run_attempt", "junit_expected", "bead", "junit", "counts"}
)
#: The runner's reported outcomes ("error" = infrastructure; the store adds "vacuous").
VERDICT_OUTCOMES = ("pass", "fail", "error")
#: The optional ``counts`` object's fields, named as ``summarize_junit`` names them.
VERDICT_COUNT_FIELDS = ("passed", "failed", "skipped", "errors")

#: The collect document's schema version and field set (:func:`parse_collect` enforces it).
COLLECT_SCHEMA_VERSION = 1
COLLECT_REQUIRED_FIELDS = frozenset(
    {"schema", "tree", "sha", "key", "shards", "backend", "run_url", "outcome", "collected"}
)
COLLECT_OPTIONAL_FIELDS = frozenset({"job_url", "run_attempt", "bead"})
#: ``collected``: the key's selection counted; ``error``: it could not be (``collected`` null).
COLLECT_OUTCOMES = ("collected", "error")
#: The ``collected`` object: pytest's ``<selected>/<total> tests collected (<deselected>
#: deselected)``, with ``selected + deselected == total``.
COLLECTED_FIELDS = ("selected", "total", "deselected")

REQUEST_FIELDS = frozenset(
    {"schema", "tree", "commit", "bead", "requester", "keys", "max_parallel"}
)
_KEY_FIELDS = frozenset({"key", "shards"})


# ---- the request file -----------------------------------------------------------------------


class RemoteRequestError(ValueError):
    """A request file that does not satisfy the request schema.

    ``code`` names the rule broken -- one of ``not-object``, ``unknown-field``,
    ``missing-field``, ``schema-version``, ``tree``, ``commit``, ``bead``, ``requester``,
    ``keys``, ``key``, ``duplicate-key``, ``shards``, ``max-parallel``, ``matrix-too-large``
    (more than :data:`MAX_MATRIX_JOBS` shard plus ``collect`` jobs), ``unreadable`` -- and
    ``field`` the offending JSON path (``keys[1].shards``), or ``None``.
    """

    def __init__(self, code: str, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.field = field


@dataclass(frozen=True)
class KeyRequest:
    """One requested attest key and how many shards to split it into (``1`` = unsharded)."""

    key: str
    shards: int = 1


@dataclass(frozen=True)
class RemoteRequest:
    """A validate request file, schema 1 (``docs/schemas/remote-validation-request-v1``).

    ``commit`` is the submitted candidate C and ``tree`` C's tree, the one to validate; the
    request is committed in the wrapper commit W whose only parent is C.  ``keys`` keep their
    order in the expected-shard list (:meth:`shards`); :func:`plan` orders the matrix
    longest-first.
    """

    tree: str
    commit: str
    bead: str
    requester: str
    keys: tuple[KeyRequest, ...]
    max_parallel: int
    schema: int = REQUEST_SCHEMA_VERSION

    def to_json(self) -> dict:
        """The request as its JSON object (round-trips through :func:`parse_request`)."""
        return {
            "schema": self.schema,
            "tree": self.tree,
            "commit": self.commit,
            "bead": self.bead,
            "requester": self.requester,
            "keys": [{"key": item.key, "shards": item.shards} for item in self.keys],
            "max_parallel": self.max_parallel,
        }

    def shards(self) -> tuple[ArtifactName, ...]:
        """Every expected shard, as its verdict artifact name, in request order."""
        return tuple(
            ArtifactName("verdict", item.key, index, item.shards)
            for item in self.keys
            for index in range(1, item.shards + 1)
        )

    def collects(self) -> tuple[ArtifactName, ...]:
        """Every expected collect document: one per key with more than one shard."""
        return tuple(
            ArtifactName("collect", item.key, 0, item.shards)
            for item in self.keys
            if item.shards > 1
        )

    def jobs(self) -> int:
        """How many matrix jobs :func:`plan` expands this request to (shards + collects)."""
        return len(self.shards()) + len(self.collects())


def _int_in(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def parse_request(value: object) -> RemoteRequest:
    """Validate one request JSON object; raise :class:`RemoteRequestError` on the first problem."""
    if not isinstance(value, dict):
        raise RemoteRequestError("not-object", "validate request must be a JSON object")
    unknown = sorted(set(value) - REQUEST_FIELDS)
    if unknown:
        raise RemoteRequestError(
            "unknown-field",
            f"validate request has unknown field(s): {', '.join(unknown)}",
            field=unknown[0],
        )
    missing = sorted(REQUEST_FIELDS - set(value))
    if missing:
        raise RemoteRequestError(
            "missing-field",
            f"validate request is missing field(s): {', '.join(missing)}",
            field=missing[0],
        )
    if type(value["schema"]) is not int or value["schema"] != REQUEST_SCHEMA_VERSION:
        raise RemoteRequestError(
            "schema-version",
            f"validate request schema must be {REQUEST_SCHEMA_VERSION}, got {value['schema']!r}",
            field="schema",
        )
    for name in ("tree", "commit"):
        if not is_object_id(value[name]):
            raise RemoteRequestError(
                name, f"validate request {name} must be a 40/64-hex git object id", field=name
            )
    if not is_name(value["bead"]):
        raise RemoteRequestError("bead", "validate request bead is not a bead id", field="bead")
    if not _matches(REQUESTER_PATTERN, value["requester"]):
        raise RemoteRequestError(
            "requester", "validate request requester is not an actor name", field="requester"
        )
    if not _int_in(value["max_parallel"], 1, MAX_PARALLEL):
        raise RemoteRequestError(
            "max-parallel",
            f"validate request max_parallel must be an integer 1..{MAX_PARALLEL}",
            field="max_parallel",
        )
    keys = value["keys"]
    if not isinstance(keys, list) or not keys:
        raise RemoteRequestError(
            "keys", "validate request keys must be a non-empty list", field="keys"
        )
    parsed: list[KeyRequest] = []
    for position, item in enumerate(keys):
        where = f"keys[{position}]"
        if not isinstance(item, dict):
            raise RemoteRequestError(
                "key", f"validate request {where} must be an object", field=where
            )
        extra = sorted(set(item) - _KEY_FIELDS)
        if extra:
            raise RemoteRequestError(
                "unknown-field",
                f"validate request {where} has unknown field(s): {', '.join(extra)}",
                field=f"{where}.{extra[0]}",
            )
        absent = sorted(_KEY_FIELDS - set(item))
        if absent:
            raise RemoteRequestError(
                "missing-field",
                f"validate request {where} is missing field(s): {', '.join(absent)}",
                field=f"{where}.{absent[0]}",
            )
        if not is_name(item["key"]):
            raise RemoteRequestError(
                "key", f"validate request {where}.key is not a key name", field=f"{where}.key"
            )
        if not _int_in(item["shards"], 1, MAX_SHARDS):
            raise RemoteRequestError(
                "shards",
                f"validate request {where}.shards must be an integer 1..{MAX_SHARDS}",
                field=f"{where}.shards",
            )
        if any(seen.key == item["key"] for seen in parsed):
            raise RemoteRequestError(
                "duplicate-key",
                f"validate request names key {item['key']!r} twice",
                field=f"{where}.key",
            )
        parsed.append(KeyRequest(item["key"], item["shards"]))
    jobs = sum(item.shards + (item.shards > 1) for item in parsed)  # + one collect per sharded key
    if jobs > MAX_MATRIX_JOBS:
        raise RemoteRequestError(
            "matrix-too-large",
            f"validate request expands to more than {MAX_MATRIX_JOBS} jobs",
            field="keys",
        )
    return RemoteRequest(
        tree=value["tree"],
        commit=value["commit"],
        bead=value["bead"],
        requester=value["requester"],
        keys=tuple(parsed),
        max_parallel=value["max_parallel"],
    )


def load_request(path: str | Path) -> RemoteRequest:
    """Read and validate a request file (code ``unreadable`` when it is not JSON at all)."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RemoteRequestError("unreadable", f"cannot read validate request: {exc}") from None
    return parse_request(value)


def dump_request(request: RemoteRequest) -> str:
    """The canonical file text of a request: sorted keys, two-space indent, final newline."""
    return json.dumps(request.to_json(), indent=2, sort_keys=True) + "\n"


# ---- validate refs --------------------------------------------------------------------------


def validate_ref_name(
    bead: str, commit: str, *, prefix: str = REF_PREFIX, base: str = REF_PREFIX
) -> str:
    """``<prefix><bead>-<first 12 hex of commit>``, e.g.
    ``refs/heads/bh/validate/bh-x1-0123456789ab``.

    ``commit`` is ``request.commit`` (the candidate C, not the wrapper W the ref points at), so
    re-requesting the same candidate reuses its ref.  ``prefix`` must be the effective ``base``
    (default :data:`REF_PREFIX`) or a sub-prefix of it ending in ``/``.
    """
    if not base.startswith("refs/heads/") or not base.endswith("/") or base == "refs/heads/":
        raise ValueError(f"validate ref base must be a refs/heads/<namespace>/ prefix: {base!r}")
    if not prefix.startswith(base) or not prefix.endswith("/"):
        raise ValueError(f"validate ref prefix must be under {base}: {prefix!r}")
    if not is_name(bead):
        raise ValueError(f"not a bead id: {bead!r}")
    if not is_object_id(commit):
        raise ValueError("validate ref commit must be a 40/64-hex git object id")
    return f"{prefix}{bead}-{commit[:SHORT_SHA_LENGTH]}"


_REF_TAIL = re.compile(
    rf"(?P<bead>[A-Za-z0-9][A-Za-z0-9._-]*)-(?P<sha>[0-9a-f]{{{SHORT_SHA_LENGTH}}})"
)


#: Mirrors ``VALIDATION_SHADOW_REF_DIR``: shadow refs live one level under the effective prefix.
_SHADOW_TAIL_DIR = "shadow/"


def parse_validate_ref(ref: str, *, prefix: str = REF_PREFIX) -> tuple[str, str]:
    """``(bead, short_sha)`` of a validate ref under ``prefix``; ``ValueError`` otherwise."""
    if not ref.startswith(prefix):
        raise ValueError(f"not a validate ref under {prefix}: {ref!r}")
    tail = ref[len(prefix) :].removeprefix(_SHADOW_TAIL_DIR)  # advisory shadow ref (bh-gbbdbz)
    match = _REF_TAIL.fullmatch(tail)
    if match is None:
        raise ValueError(f"not a validate ref name: {ref!r}")
    return match["bead"], match["sha"]


# ---- artifact names -------------------------------------------------------------------------

ArtifactKind = Literal["verdict", "junit", "collect"]
ARTIFACT_KINDS: tuple[ArtifactKind, ...] = ("verdict", "junit", "collect")


class ArtifactNameError(ValueError):
    """A string that is not a remote-validation artifact name."""


@dataclass(frozen=True, order=True)
class ArtifactName:
    """One artifact: a shard's ``<kind>-<key>-<index>-of-<count>`` (``verdict`` / ``junit``)
    or a sharded key's ``collect-<key>-of-<count>`` (see :func:`artifact_name`).

    A ``collect`` artifact covers the whole key, so its ``index`` is ``0`` (and absent from the
    name) and its ``count`` -- the shard count it was planned for -- is at least 2.
    """

    kind: ArtifactKind
    key: str
    index: int
    count: int

    def __post_init__(self) -> None:
        if self.kind not in ARTIFACT_KINDS:
            raise ArtifactNameError(f"artifact kind must be verdict|junit|collect: {self.kind!r}")
        if not is_name(self.key):
            raise ArtifactNameError(f"not a key name: {self.key!r}")
        if self.kind == "collect":
            if not (_int_in(self.index, 0, 0) and _int_in(self.count, 2, MAX_SHARDS)):
                raise ArtifactNameError(
                    f"a collect artifact is index 0 of a count 2..{MAX_SHARDS}: "
                    f"{self.index}/{self.count}"
                )
        elif not (_int_in(self.count, 1, MAX_SHARDS) and _int_in(self.index, 1, self.count)):
            raise ArtifactNameError(
                f"shard must be 1 <= index <= count <= {MAX_SHARDS}: {self.index}/{self.count}"
            )

    @property
    def label(self) -> str:
        if self.kind == "collect":
            return f"{self.key}-of-{self.count}"
        return shard_label(self.key, self.index, self.count)

    @property
    def name(self) -> str:
        return f"{self.kind}-{self.label}"

    @property
    def verdict_file(self) -> str:
        """The verdict JSON's file name inside the ``verdict-<label>`` artifact."""
        return f"verdict-{self.label}.json"

    @property
    def collect_file(self) -> str:
        """The collect document's file name inside the ``collect-<key>-of-<count>`` artifact."""
        return f"collect-{self.key}-of-{self.count}.json"

    def sibling(self, kind: ArtifactKind) -> ArtifactName:
        """The same shard's artifact of the other kind, or (``collect``) its key's collect."""
        if kind == "collect":
            return ArtifactName("collect", self.key, 0, self.count)
        return ArtifactName(kind, self.key, self.index, self.count)

    def __str__(self) -> str:
        return self.name


def shard_label(key: str, index: int, count: int) -> str:
    """``<key>-<index>-of-<count>``: the shard part of every artifact and file name."""
    return f"{key}-{index}-of-{count}"


def artifact_name(kind: ArtifactKind, key: str, index: int, count: int) -> str:
    """The artifact name: ``verdict-stateful-2-of-4`` / ``junit-stateful-2-of-4`` for a shard,
    ``collect-stateful-of-4`` for ``artifact_name("collect", "stateful", 0, 4)``.

    Validates every part (:class:`ArtifactNameError`), so a produced name always parses back.
    """
    return ArtifactName(kind, key, index, count).name


_KEY_RE = r"(?P<key>[A-Za-z0-9][A-Za-z0-9._-]*)"
_ARTIFACT = re.compile(
    rf"(?P<kind>verdict|junit)-{_KEY_RE}-(?P<index>[1-9][0-9]*)-of-(?P<count>[1-9][0-9]*)"
)
_COLLECT_ARTIFACT = re.compile(rf"collect-{_KEY_RE}-of-(?P<count>[1-9][0-9]*)")


def parse_artifact_name(name: str) -> ArtifactName:
    """Parse an artifact name; the inverse of :func:`artifact_name`.

    The key is everything between the kind and the LAST ``-<index>-of-<count>`` (``-of-<count>``
    for ``collect``), so a key that itself contains ``-1-of-2`` still round-trips.  Leading
    zeros and out-of-range shards are refused, so every accepted name is the one
    :func:`artifact_name` would produce.
    """
    if isinstance(name, str) and name.startswith("collect-"):
        collect = _COLLECT_ARTIFACT.fullmatch(name)
        if collect is not None:
            return ArtifactName("collect", collect["key"], 0, int(collect["count"]))
    match = _ARTIFACT.fullmatch(name) if isinstance(name, str) else None
    if match is None:
        raise ArtifactNameError(f"not a remote-validation artifact name: {name!r}")
    return ArtifactName(
        match["kind"],  # type: ignore[arg-type]
        match["key"],
        int(match["index"]),
        int(match["count"]),
    )


# ---- the job matrix -------------------------------------------------------------------------


def plan(request: RemoteRequest) -> dict:
    """The workflow's job plan for a request: one matrix entry per key and shard, then one
    ``collect`` entry per key with more than one shard.

    ``matrix`` is the value for ``strategy.matrix`` (``{"include": [...]}``).  A shard entry
    carries ``"job": "shard"``, ``key``, ``index``, ``count``, ``label``, ``verdict_artifact``,
    ``junit_artifact`` and ``verdict_file``; a collect entry carries ``"job": "collect"``,
    ``key``, ``count`` (the key's shard count), ``label`` (``<key>-of-<count>``),
    ``collect_artifact`` and ``collect_file``.  ``max_parallel`` is for
    ``strategy.max-parallel``.

    The matrix is ordered **longest-first** (bh-dv4eo Recommendation item 7): with
    ``max-parallel`` below the job count GitHub starts the first entries, so the keys with the
    most shards (the longest suites: ``integration`` x 8, then ``stateful`` x 4) go first, shard
    1..n each; keys with equal shard counts keep their request order, so a requester lists its
    unsharded keys longest-first too.  The ``collect`` jobs come last, most shards first: they
    take the slots the short jobs free.  The order never changes which jobs are expected.
    """
    include: list[dict] = []
    ordered = sorted(request.shards(), key=lambda shard: -shard.count)  # stable
    for shard in ordered:
        include.append(
            {
                "job": "shard",
                "key": shard.key,
                "index": shard.index,
                "count": shard.count,
                "label": shard.label,
                "verdict_artifact": shard.name,
                "junit_artifact": shard.sibling("junit").name,
                "verdict_file": shard.verdict_file,
            }
        )
    for collect in sorted(request.collects(), key=lambda item: -item.count):  # stable
        include.append(
            {
                "job": "collect",
                "key": collect.key,
                "count": collect.count,
                "label": collect.label,
                "collect_artifact": collect.name,
                "collect_file": collect.collect_file,
            }
        )
    return {
        "bead": request.bead,
        "tree": request.tree,
        "commit": request.commit,
        "max_parallel": request.max_parallel,
        "matrix": {"include": include},
    }


def github_output(planned: Mapping) -> str:
    """The plan as ``matrix=``, ``max_parallel=``, ``tree=``, ``commit=``, ``bead=`` lines."""
    lines = [
        f"matrix={json.dumps(planned['matrix'], separators=(',', ':'), sort_keys=True)}",
        f"max_parallel={planned['max_parallel']}",
        f"tree={planned['tree']}",
        f"commit={planned['commit']}",
        f"bead={planned['bead']}",
    ]
    return "\n".join(lines) + "\n"


# ---- JSON Schemas ---------------------------------------------------------------------------

_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
_SCHEMA_BASE = "https://raw.githubusercontent.com/beadhive/beadhive/main/docs/schemas/"


def request_json_schema() -> dict:
    """The request file's JSON Schema (published as :data:`REQUEST_SCHEMA_FILE`).

    ``parse_request`` additionally refuses a duplicate key and more than
    :data:`MAX_MATRIX_JOBS` jobs in total, which JSON Schema cannot express.
    """
    return {
        "$schema": _SCHEMA_DIALECT,
        "$id": _SCHEMA_BASE + REQUEST_SCHEMA_FILE,
        "title": "Beadhive remote-validation request v1",
        "description": (
            f"The request file committed at {REQUEST_PATH} on a validate ref (under "
            f"work.validation_remote.ref_base, default {REF_PREFIX}). Generated by "
            "`python -m beadhive.bootstrap.remote_validation schemas`; do not edit."
        ),
        "type": "object",
        "additionalProperties": False,
        "required": sorted(REQUEST_FIELDS),
        "properties": {
            "schema": {"const": REQUEST_SCHEMA_VERSION},
            "tree": {"type": "string", "pattern": OBJECT_ID_PATTERN},
            "commit": {"type": "string", "pattern": OBJECT_ID_PATTERN},
            "bead": {"type": "string", "pattern": NAME_PATTERN},
            "requester": {"type": "string", "pattern": REQUESTER_PATTERN},
            "max_parallel": {"type": "integer", "minimum": 1, "maximum": MAX_PARALLEL},
            "keys": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_MATRIX_JOBS,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": sorted(_KEY_FIELDS),
                    "properties": {
                        "key": {"type": "string", "pattern": NAME_PATTERN},
                        "shards": {"type": "integer", "minimum": 1, "maximum": MAX_SHARDS},
                    },
                },
            },
        },
    }


def _shard_schema() -> dict:
    # index <= count cannot be written as a comparison in JSON Schema: enumerate the counts.
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["count", "index"],
        "properties": {
            "index": {"type": "integer", "minimum": 1},
            "count": {"type": "integer", "minimum": 1, "maximum": MAX_SHARDS},
        },
        "anyOf": [
            {"properties": {"count": {"const": n}, "index": {"maximum": n}}}
            for n in range(1, MAX_SHARDS + 1)
        ],
    }


def verdict_json_schema() -> dict:
    """The verdict JSON's JSON Schema (published as :data:`VERDICT_SCHEMA_FILE`).

    It describes exactly what ``advisory_verdict.parse_advisory_verdict`` accepts. Two checks
    depend on the JUnit reports handed to ``ingest_advisory`` alongside the verdict and so are
    not schema rules: a ``junit`` name must be among the supplied reports, and ``counts`` must
    equal what those reports contain.
    """
    nullable_url = {"anyOf": [{"type": "string", "pattern": HTTPS_URL_PATTERN}, {"type": "null"}]}
    return {
        "$schema": _SCHEMA_DIALECT,
        "$id": _SCHEMA_BASE + VERDICT_SCHEMA_FILE,
        "title": "Beadhive advisory verdict v1",
        "description": (
            "One key/shard result of a remote validation run, uploaded as the only file of the "
            "verdict-<key>-<index>-of-<count> artifact and stored by "
            "beadhive.validation_records.ingest_advisory. Generated by "
            "`python -m beadhive.bootstrap.remote_validation schemas`; do not edit."
        ),
        "type": "object",
        "additionalProperties": False,
        "required": sorted(VERDICT_REQUIRED_FIELDS),
        "properties": {
            "schema": {"const": VERDICT_SCHEMA_VERSION},
            "tree": {"type": "string", "pattern": OBJECT_ID_PATTERN},
            "key": {"type": "string", "pattern": NAME_PATTERN},
            "shard": _shard_schema(),
            "backend": {"type": "string", "pattern": NAME_PATTERN},
            "run_url": {"type": "string", "pattern": HTTPS_URL_PATTERN},
            "job_url": nullable_url,
            "wall_seconds": {"type": "number", "minimum": 0},
            "outcome": {"enum": list(VERDICT_OUTCOMES)},
            "exit_code": {"type": ["integer", "null"]},
            "junit_expected": {"type": "boolean"},
            "bead": {"anyOf": [{"type": "string", "pattern": NAME_PATTERN}, {"type": "null"}]},
            "sha": {"type": "string", "pattern": OBJECT_ID_PATTERN},
            "run_attempt": {"type": "integer", "minimum": 1},
            "junit": {
                "type": "array",
                "maxItems": MAX_JUNIT_FILES,
                "uniqueItems": True,
                "items": {"type": "string", "pattern": JUNIT_FILE_PATTERN},
            },
            "counts": {
                "type": "object",
                "additionalProperties": False,
                "required": sorted(VERDICT_COUNT_FIELDS),
                "properties": {
                    field: {"type": "integer", "minimum": 0} for field in VERDICT_COUNT_FIELDS
                },
            },
        },
        "allOf": [
            {
                "if": {"properties": {"outcome": {"const": "pass"}}},
                "then": {"properties": {"exit_code": {"const": 0}}},
            },
            {
                "if": {"properties": {"outcome": {"const": "fail"}}},
                "then": {"properties": {"exit_code": {"type": "integer"}}},
            },
            {
                "if": {
                    "properties": {"junit_expected": {"const": False}},
                    "required": ["junit_expected"],
                },
                "then": {"not": {"anyOf": [{"required": ["junit"]}, {"required": ["counts"]}]}},
            },
        ],
    }


def collect_json_schema() -> dict:
    """The collect document's JSON Schema (published as :data:`COLLECT_SCHEMA_FILE`).

    It describes exactly what :func:`parse_collect` accepts, except ``selected + deselected ==
    total``, which JSON Schema cannot express.
    """
    nullable_url = {"anyOf": [{"type": "string", "pattern": HTTPS_URL_PATTERN}, {"type": "null"}]}
    return {
        "$schema": _SCHEMA_DIALECT,
        "$id": _SCHEMA_BASE + COLLECT_SCHEMA_FILE,
        "title": "Beadhive remote-validation collect document v1",
        "description": (
            "A sharded key's selection counted once by its collect job, uploaded as the only "
            "file of the collect-<key>-of-<count> artifact; the backend reconciles the key's "
            "shards against it. Generated by "
            "`python -m beadhive.bootstrap.remote_validation schemas`; do not edit."
        ),
        "type": "object",
        "additionalProperties": False,
        "required": sorted(COLLECT_REQUIRED_FIELDS),
        "properties": {
            "schema": {"const": COLLECT_SCHEMA_VERSION},
            "tree": {"type": "string", "pattern": OBJECT_ID_PATTERN},
            "sha": {"type": "string", "pattern": OBJECT_ID_PATTERN},
            "key": {"type": "string", "pattern": NAME_PATTERN},
            "shards": {"type": "integer", "minimum": 2, "maximum": MAX_SHARDS},
            "backend": {"type": "string", "pattern": NAME_PATTERN},
            "run_url": {"type": "string", "pattern": HTTPS_URL_PATTERN},
            "run_attempt": {"type": "integer", "minimum": 1},
            "job_url": nullable_url,
            "bead": {"anyOf": [{"type": "string", "pattern": NAME_PATTERN}, {"type": "null"}]},
            "outcome": {"enum": list(COLLECT_OUTCOMES)},
            "collected": {
                "anyOf": [
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": sorted(COLLECTED_FIELDS),
                        "properties": {
                            field: {"type": "integer", "minimum": 0} for field in COLLECTED_FIELDS
                        },
                    },
                    {"type": "null"},
                ]
            },
        },
        "allOf": [
            {
                "if": {"properties": {"outcome": {"const": "collected"}}},
                "then": {"properties": {"collected": {"type": "object"}}},
                "else": {"properties": {"collected": {"type": "null"}}},
            }
        ],
    }


def _schema_text(schema: dict) -> str:
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def published_schemas() -> dict[str, str]:
    """``{file name: text}`` of the published schemas, exactly as ``schemas`` writes them."""
    return {
        REQUEST_SCHEMA_FILE: _schema_text(request_json_schema()),
        VERDICT_SCHEMA_FILE: _schema_text(verdict_json_schema()),
        COLLECT_SCHEMA_FILE: _schema_text(collect_json_schema()),
    }


# ---- the runner-side verdict ----------------------------------------------------------------


def checkout_problems(request: RemoteRequest, *, tree: str, sha: str) -> tuple[str, ...]:
    """Why a job's MEASURED checkout is not the request's candidate C (empty when it is)."""
    found = []
    if sha != request.commit:
        found.append(f"checked-out commit {sha} is not the request commit {request.commit}")
    if tree != request.tree:
        found.append(f"checked-out tree {tree} is not the request tree {request.tree}")
    return tuple(found)


def verdict_document(
    request: RemoteRequest,
    shard: ArtifactName,
    *,
    tree: str,
    sha: str,
    backend: str,
    run_url: str,
    wall_seconds: float,
    exit_code: int | None,
    run_attempt: int | None = None,
    job_url: str | None = None,
    junit: Sequence[str] | None = None,
    counts: Mapping[str, int] | None = None,
    junit_expected: bool = True,
) -> dict:
    """The verdict JSON object one job uploads for ``shard`` of ``request``.

    ``tree`` and ``sha`` are what the job MEASURED in its checkout (``git rev-parse
    'HEAD^{tree}'`` and ``git rev-parse HEAD``), never copied from the request.  The verdict
    records them as measured; when either differs from ``request.tree`` / ``request.commit``
    (:func:`checkout_problems`) the outcome is forced to ``error`` with ``exit_code`` null,
    whatever the key returned.  ``run_url`` is :func:`run_url` of the run and ``run_attempt``
    the attempt writing the verdict.

    ``exit_code`` is the key command's exit code (0 -> ``pass``, other -> ``fail``); ``None``
    means the job could not run the key and reports ``error``.  ``junit`` names the JUnit
    reports in the ``junit-<label>`` artifact and ``counts`` is their summary
    (``VERDICT_COUNT_FIELDS``); both are left out when ``junit_expected`` is false.  This builds
    the shape only: the advisory store's parser (``advisory_verdict.parse_advisory_verdict``) is
    the validation.
    """
    if shard.sibling("verdict") not in request.shards():
        raise ValueError(f"shard {shard.label} is not in the request")
    if checkout_problems(request, tree=tree, sha=sha):
        exit_code = None
    verdict: dict = {
        "schema": VERDICT_SCHEMA_VERSION,
        "tree": tree,
        "sha": sha,
        "key": shard.key,
        "shard": {"index": shard.index, "count": shard.count},
        "backend": backend,
        "run_url": run_url,
        "job_url": job_url,
        "wall_seconds": wall_seconds,
        "outcome": "error" if exit_code is None else "pass" if exit_code == 0 else "fail",
        "exit_code": exit_code,
        "junit_expected": junit_expected,
        "bead": request.bead,
    }
    if run_attempt is not None:
        verdict["run_attempt"] = run_attempt
    if junit_expected and junit is not None:
        verdict["junit"] = list(junit)
    if junit_expected and counts is not None:
        verdict["counts"] = {field: counts[field] for field in VERDICT_COUNT_FIELDS}
    return verdict


def verdict_text(verdict: Mapping) -> str:
    """The canonical file text of a verdict: sorted keys, two-space indent, final newline."""
    return json.dumps(verdict, indent=2, sort_keys=True) + "\n"


# ---- the runner-side collect document -------------------------------------------------------


class CollectDocumentError(ValueError):
    """A collect document that does not satisfy the collect schema."""


def collect_document(
    request: RemoteRequest,
    collect: ArtifactName,
    *,
    tree: str,
    sha: str,
    backend: str,
    run_url: str,
    selected: int | None,
    deselected: int = 0,
    run_attempt: int | None = None,
    job_url: str | None = None,
) -> dict:
    """The collect document a sharded key's ``collect`` job uploads.

    ``selected`` / ``deselected`` are the key's pytest selection collected once, unsharded
    (``<selected>/<total> tests collected (<deselected> deselected)``; ``total`` is their sum);
    ``selected=None`` means the job could not collect and reports ``error``.  ``tree`` / ``sha``
    are MEASURED in the job's checkout, exactly as for :func:`verdict_document`: when either
    differs from the request (:func:`checkout_problems`) the document records what was measured
    with outcome ``error`` and ``collected`` null -- a count of another tree proves nothing.
    Raises ``ValueError`` when ``collect`` is not one of ``request.collects()``.
    """
    if collect not in request.collects():
        raise ValueError(f"collect {collect.label} is not in the request")
    if checkout_problems(request, tree=tree, sha=sha):
        selected = None
    document: dict = {
        "schema": COLLECT_SCHEMA_VERSION,
        "tree": tree,
        "sha": sha,
        "key": collect.key,
        "shards": collect.count,
        "backend": backend,
        "run_url": run_url,
        "job_url": job_url,
        "bead": request.bead,
        "outcome": "error" if selected is None else "collected",
        "collected": None
        if selected is None
        else {"selected": selected, "total": selected + deselected, "deselected": deselected},
    }
    if run_attempt is not None:
        document["run_attempt"] = run_attempt
    return document


def parse_collect(value: object) -> dict:
    """Validate one schema-1 collect document; return its normalized fields.

    THE parser: the runner CLI validates what it writes with it and
    ``remote_backend.reconcile_shards`` with it what it fetched.  Raises
    :class:`CollectDocumentError` naming the first problem.
    """
    if not isinstance(value, dict):
        raise CollectDocumentError("collect document must be a JSON object")
    unknown = sorted(set(value) - COLLECT_REQUIRED_FIELDS - COLLECT_OPTIONAL_FIELDS)
    if unknown:
        raise CollectDocumentError(f"collect document has unknown field(s): {', '.join(unknown)}")
    missing = sorted(COLLECT_REQUIRED_FIELDS - set(value))
    if missing:
        raise CollectDocumentError(f"collect document is missing field(s): {', '.join(missing)}")
    if type(value["schema"]) is not int or value["schema"] != COLLECT_SCHEMA_VERSION:
        raise CollectDocumentError(
            f"collect document schema must be {COLLECT_SCHEMA_VERSION}, got {value['schema']!r}"
        )
    for name in ("tree", "sha"):
        if not is_object_id(value[name]):
            raise CollectDocumentError(f"collect document {name} must be a 40/64-hex object id")
    for name in ("key", "backend"):
        if not is_name(value[name]):
            raise CollectDocumentError(f"collect document {name} is not a name: {value[name]!r}")
    if not _int_in(value["shards"], 2, MAX_SHARDS):
        raise CollectDocumentError(f"collect document shards must be an integer 2..{MAX_SHARDS}")
    if not is_https_url(value["run_url"]):
        raise CollectDocumentError("collect document run_url must be an https URL")
    job_url = value.get("job_url")
    if job_url is not None and not is_https_url(job_url):
        raise CollectDocumentError("collect document job_url must be an https URL or null")
    run_attempt = value.get("run_attempt")
    if "run_attempt" in value and not (type(run_attempt) is int and run_attempt >= 1):
        raise CollectDocumentError("collect document run_attempt must be an integer >= 1")
    bead = value.get("bead")
    if bead is not None and not is_name(bead):
        raise CollectDocumentError("collect document bead must be a bead id or null")
    outcome, collected = value["outcome"], value["collected"]
    if outcome not in COLLECT_OUTCOMES:
        raise CollectDocumentError(f"collect document outcome must be collected|error: {outcome!r}")
    if outcome == "error":
        if collected is not None:
            raise CollectDocumentError("collect document collected must be null for outcome error")
    elif not (
        isinstance(collected, dict)
        and set(collected) == set(COLLECTED_FIELDS)
        and all(type(collected[f]) is int and collected[f] >= 0 for f in COLLECTED_FIELDS)
        and collected["selected"] + collected["deselected"] == collected["total"]
    ):
        raise CollectDocumentError(
            "collect document collected must be {selected, total, deselected}, integers >= 0 "
            "with selected + deselected == total"
        )
    return {
        "tree": value["tree"],
        "sha": value["sha"],
        "key": value["key"],
        "shards": value["shards"],
        "backend": value["backend"],
        "run_url": value["run_url"],
        "run_attempt": run_attempt,
        "job_url": job_url,
        "bead": bead,
        "outcome": outcome,
        "collected": None if collected is None else {f: collected[f] for f in COLLECTED_FIELDS},
    }


def collect_text(document: Mapping) -> str:
    """The canonical file text of a collect document (as :func:`verdict_text`)."""
    return verdict_text(document)
