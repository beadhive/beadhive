"""Replay ``validate-dispatch.yml`` on the local host, step by step, as a runner would (bh-m0ze1f).

No network and no GitHub.  The workflow file is read as written and every ``run:`` block runs
under ``bash -eo pipefail`` with the step's own ``env:``; only the parts that need GitHub are
modelled:

* ``actions/checkout`` clones the local "github" repository (:class:`Origin`) at the step's ref;
* ``actions/upload-artifact`` and ``actions/download-artifact`` act on an :class:`ArtifactStore`
  with the semantics of the pinned versions (v4.6.2 / v4.3.0): an artifact name is unique in a
  run, an upload under a taken name is refused (409) unless ``overwrite`` deletes the holder
  first, every upload gets a new id, a download by ``pattern`` takes whoever holds each name and
  one by ``artifact-ids`` takes exactly those ids (warning on a missing one, failing when none is
  left), each into ``<path>/<artifact name>/``;
* ``actions/cache/restore`` and ``actions/cache/save`` act on an in-memory cache of keys
  (:attr:`WorkflowReplay.caches`): an exact key hits, nothing else (the workflow uses no
  ``restore-keys``), and a save records the key (bh-b0sb1d) -- under the job's effective
  ``cache-mode`` (bh-jai6x3), as GitHub documents it: the job's ``cache-mode``, else the
  workflow's, else ``write`` for a trusted trigger (``workflow_dispatch``).  A restore under
  ``none`` or ``write-only`` misses, and a save under ``read`` or ``none`` is refused with a
  ``cache write denied:`` warning, creates no entry and does not fail the step.  The same rule
  answers a candidate's direct save with the job's runtime token (:meth:`WorkflowReplay.
  direct_cache_save`): the token is scoped, so no client setting is involved.  This models the
  DOCUMENTED server-side refusal; the probe of ``docs/runbooks/cache-mode-probe.md`` is what
  shows GitHub really enforces it;
* the validator's setup action is a no-op, and the steps that run candidate code -- a shard's
  key run and a leg's run (``id: run``) and a collect job's collection (``id: collect``,
  bh-kw7p2o) -- call a test-supplied :data:`KeyHook`, which may also act as the candidate:
  with the job's runtime token it can upload any artifact under any name (``bh-qpxui`` E10
  row 2).  Every other step, the partition check's validator script included, runs as written;
* job outputs of a matrix job are merged the way GitHub documents: every leg evaluates the job's
  ``outputs:``, and a non-empty value overrides, so legs that set distinct names all survive.

Expressions (``${{ }}``, ``if:``) are evaluated by a small interpreter covering what the workflow
uses: contexts (``vars`` is the replay's ``variables``, the workflow-level ``env`` rendered with
it), ``!``, ``==``, ``!=``, ``&&``, ``||`` (GitHub's value semantics), string literals,
``fromJSON``, ``toJSON`` and the status functions, with the implicit ``success() &&`` GitHub adds
to an ``if:`` that names none.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

__all__ = [
    "ArtifactStore",
    "JobRun",
    "KeyHook",
    "Origin",
    "UploadRefused",
    "WorkflowReplay",
    "evaluate",
    "make_origin",
    "render",
    "validator_files",
]


# ---- expressions ----------------------------------------------------------------------------

_TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<num>\d+)|(?P<op>==|!=|&&|\|\||!|\(|\)|,)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*)*))"
)
_STATUS = re.compile(r"\b(?:success|failure|cancelled|always)\(")


def _tokens(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        match = _TOKEN.match(text, pos)
        if match is None:
            raise ValueError(f"cannot parse expression at {text[pos:]!r}")
        kind = match.lastgroup or ""
        found.append((kind, match.group(kind)))
        pos = match.end()
    return found


def _truthy(value: object) -> bool:
    return value not in (None, "", False, 0)


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


def _equal(left: object, right: object) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    return left == right


class _Parser:
    def __init__(self, text: str, context: Mapping, status: Mapping[str, bool]) -> None:
        self.tokens = _tokens(text)
        self.pos = 0
        self.context = context
        self.status = status

    def parse(self) -> object:
        value = self.either()
        if self.pos != len(self.tokens):
            raise ValueError(f"trailing tokens: {self.tokens[self.pos :]}")
        return value

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self, op: str) -> bool:
        if self.peek() == ("op", op):
            self.pos += 1
            return True
        return False

    def either(self) -> object:
        value = self.both()
        while self.take("||"):
            other = self.both()
            value = value if _truthy(value) else other
        return value

    def both(self) -> object:
        value = self.compare()
        while self.take("&&"):
            other = self.compare()
            value = other if _truthy(value) else value
        return value

    def compare(self) -> object:
        value = self.unary()
        if self.take("=="):
            return _equal(value, self.unary())
        if self.take("!="):
            return not _equal(value, self.unary())
        return value

    def unary(self) -> object:
        if self.take("!"):
            return not _truthy(self.unary())
        return self.primary()

    def primary(self) -> object:
        token = self.peek()
        if token is None:
            raise ValueError("unexpected end of expression")
        self.pos += 1
        kind, text = token
        if kind == "str":
            return text[1:-1].replace("''", "'")
        if kind == "num":
            return int(text)
        if (kind, text) == ("op", "("):
            value = self.either()
            if not self.take(")"):
                raise ValueError("missing )")
            return value
        if kind != "name":
            raise ValueError(f"unexpected token {text!r}")
        if text in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[text]
        if self.take("("):
            args = []
            if not self.take(")"):
                args.append(self.either())
                while self.take(","):
                    args.append(self.either())
                if not self.take(")"):
                    raise ValueError("missing ) after arguments")
            return self.call(text, args)
        value: object = self.context
        for part in text.split("."):
            value = value.get(part) if isinstance(value, Mapping) else None
        return value

    def call(self, name: str, args: list) -> object:
        if name in self.status:
            return self.status[name]
        if name == "fromJSON":
            return json.loads(_text(args[0]))
        if name == "toJSON":
            return json.dumps(args[0], indent=2)
        raise ValueError(f"unsupported function {name}()")


def evaluate(expression: str, context: Mapping, status: Mapping[str, bool] | None = None) -> object:
    """The value of one expression (the text inside ``${{ }}``)."""
    return _Parser(expression, context, status or {}).parse()


#: One ``${{ }}``; its body never spans a ``}}``, so a value with two (``${{ a }}/${{ b }}``)
#: is never taken whole as one expression.
_TEMPLATE = re.compile(r"\$\{\{((?:(?!\}\}).)*)\}\}", re.DOTALL)


def render(value: object, context: Mapping, status: Mapping[str, bool] | None = None) -> object:
    """A YAML value with every ``${{ }}`` evaluated: the raw value when it is one expression."""
    if not isinstance(value, str):
        return value
    whole = _TEMPLATE.fullmatch(value.strip())
    if whole is not None:
        return evaluate(whole.group(1), context, status)
    return _TEMPLATE.sub(lambda found: _text(evaluate(found.group(1), context, status)), value)


def condition(value: object, context: Mapping, status: Mapping[str, bool]) -> bool:
    """An ``if:``: ``${{ }}`` optional, with GitHub's implicit ``success() &&``."""
    if value is None:
        value = "success()"
    if isinstance(value, bool):
        return value
    text = str(value).strip()
    whole = _TEMPLATE.fullmatch(text)
    text = whole.group(1) if whole is not None else text
    if not _STATUS.search(text):
        text = f"success() && ({text})"
    return _truthy(evaluate(text, context, status))


# ---- the artifact store ---------------------------------------------------------------------


class UploadRefused(RuntimeError):
    """An upload the service refused (a taken name) or that failed in transit."""


@dataclass
class Artifact:
    id: int
    name: str
    files: dict[str, bytes]
    uploader: str


@dataclass
class ArtifactStore:
    """One run's artifacts, keyed by name (unique in a run), every upload a new id."""

    artifacts: dict[str, Artifact] = field(default_factory=dict)
    next_id: int = 9001
    #: ``(uploader, name) -> n``: the next ``n`` uploads of ``name`` by ``uploader`` fail in
    #: transit (before anything is created), as an ECONNRESET would.
    transient_failures: dict[tuple[str, str], int] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)

    def upload(
        self, uploader: str, name: str, files: Mapping[str, bytes], *, overwrite: bool
    ) -> Artifact:
        pending = self.transient_failures.get((uploader, name), 0)
        if pending:
            self.transient_failures[(uploader, name)] = pending - 1
            self.log.append(f"{uploader}: upload {name} failed in transit")
            raise UploadRefused(f"{name}: ECONNRESET (planted)")
        held = self.artifacts.get(name)
        if held is not None and not overwrite:
            self.log.append(f"{uploader}: upload {name} refused (409, held by {held.uploader})")
            raise UploadRefused(f"{name}: an artifact with this name already exists (409)")
        if held is not None:
            self.log.append(f"{uploader}: overwrite deletes {name} #{held.id} of {held.uploader}")
        artifact = Artifact(self.next_id, name, dict(files), uploader)
        self.next_id += 1
        self.artifacts[name] = artifact
        self.log.append(f"{uploader}: uploaded {name} #{artifact.id}")
        return artifact

    def by_id(self) -> dict[int, Artifact]:
        return {artifact.id: artifact for artifact in self.artifacts.values()}

    @staticmethod
    def extract(artifact: Artifact, into: Path) -> None:
        target = into / artifact.name
        for rel, data in artifact.files.items():
            path = target / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)


def _collect_files(lines: list[str]) -> dict[str, bytes]:
    """upload-artifact's file set: every listed file, every file under a listed directory, named
    relative to the least common ancestor of the listed paths."""
    found: list[tuple[Path, Path]] = []  # (root candidate, file)
    for line in lines:
        path = Path(line)
        if path.is_dir():
            found.extend((path, f) for f in sorted(path.rglob("*")) if f.is_file())
        elif path.is_file():
            found.append((path.parent, path))
    if not found:
        return {}
    roots = [str(root) for root, _ in found]
    common = Path(os.path.commonpath(roots))
    return {str(f.relative_to(common)): f.read_bytes() for _, f in found}


# ---- the run --------------------------------------------------------------------------------


@dataclass
class Origin:
    """The local stand-in for the GitHub repository: the validator on ``main`` and the
    candidate C plus its wrapper W on a validate ref, fetchable by sha."""

    path: Path
    validator: str  # the workflow's own commit, github.workflow_sha
    candidate: str  # C
    wrapper: str  # W
    tree: str  # C^{tree}

    @property
    def url(self) -> str:
        return self.path.as_uri()


@dataclass
class JobRun:
    """One job leg's record: its result, outputs, annotations and step outcomes."""

    job: str
    label: str
    result: str
    outputs: dict[str, str]
    annotations: list[str]
    steps: dict[str, dict]
    workspace: Path
    temp: Path


#: ``(job id, matrix leg, env, store, outputs file) -> {output name: value}`` for a step that
#: runs candidate code (:data:`CANDIDATE_STEPS`); raising fails the step.
KeyHook = Callable[[str, Mapping, Mapping[str, str], ArtifactStore, Path], Mapping[str, str]]

#: The step ids that run candidate code: a shard's key run, a leg's run and a collect job's
#: collection.
CANDIDATE_STEPS = frozenset({"run", "collect"})
#: GitHub's ``cache-mode`` values (bh-64mw8a E13) and what each lets a job's token do.
CACHE_MODES = frozenset({"read", "write", "write-only", "none"})
_CACHE_CAN_RESTORE = frozenset({"read", "write"})
_CACHE_CAN_SAVE = frozenset({"write", "write-only"})
#: The prefix of GitHub's warning for a save its cache-mode refuses (bh-64mw8a E13).
CACHE_WRITE_DENIED = "cache write denied:"

#: The runner subcommands that run candidate code; only a hooked step may name one.
_CANDIDATE_RUNNER = re.compile(r"python3[^\n]*validate_runner\.py[^\n]*\s(?:run|collect|leg)\s")


def _git_env(home: Path) -> dict[str, str]:
    return {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "planted",
        "GIT_AUTHOR_EMAIL": "planted@example.invalid",
        "GIT_COMMITTER_NAME": "planted",
        "GIT_COMMITTER_EMAIL": "planted@example.invalid",
        "GIT_AUTHOR_DATE": "2026-12-15T00:00:00+00:00",
        "GIT_COMMITTER_DATE": "2026-12-15T00:00:00+00:00",
        "HOME": str(home),
    }


def validator_files(root: Path, workflow: str) -> dict[str, bytes]:
    """Every file of ``root``'s validator path set for ``workflow``, by repo-relative path."""
    from beadhive.modules.work.domain.validator_digest import validator_paths

    files: dict[str, bytes] = {}
    for entry in validator_paths(workflow):
        source = root / entry
        if entry.endswith("/"):
            for path in sorted(source.rglob("*")):
                if path.is_file():
                    files[str(path.relative_to(root))] = path.read_bytes()
        else:
            files[entry] = source.read_bytes()
    return files


def make_origin(
    path: Path,
    validator: Mapping[str, bytes],
    keys: list[dict],
    *,
    bead: str = "bh-x",
    candidate_files: Mapping[str, str] | None = None,
) -> Origin:
    """The local "github" repository at ``path``: the ``validator`` files on ``main``, and the
    candidate C (one planted file, plus ``candidate_files``) with its wrapper W (C plus a
    request for ``keys``) on C's validate ref, fetchable by sha.  Git runs with planted
    identity and no user config."""
    from beadhive.modules.work.domain import remote_validation as contract

    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **_git_env(path.parent)}

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(path), *args], check=True, capture_output=True, text=True, env=env
        )
        return done.stdout.strip()

    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, env=env)
    for name, data in validator.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_bytes(data)
    git("add", "-A")
    git("commit", "-q", "-m", "validator")
    tooling = git("rev-parse", "HEAD")
    git("checkout", "-q", "--orphan", "candidate")
    git("rm", "-rq", "--cached", ".")
    for entry in list(path.iterdir()):
        if entry.name != ".git":
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
    (path / "thing.py").write_text("planted = 1\n", encoding="utf-8")
    for name, text in (candidate_files or {}).items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "candidate")
    candidate, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    request = {
        "schema": 1,
        "tree": tree,
        "commit": candidate,
        "bead": bead,
        "requester": "dev/planted",
        "keys": keys,
        "max_parallel": 4,
    }
    (path / contract.REQUEST_PATH).parent.mkdir(parents=True)
    (path / contract.REQUEST_PATH).write_text(json.dumps(request), encoding="utf-8")
    git("add", contract.REQUEST_PATH)
    git("commit", "-q", "-m", "wrapper")
    wrapper = git("rev-parse", "HEAD")
    git("update-ref", contract.validate_ref_name(bead, candidate), wrapper)
    git("checkout", "-q", "main")
    git("branch", "-q", "-D", "candidate")
    git("config", "uploadpack.allowAnySHA1InWant", "true")
    return Origin(path, tooling, candidate, wrapper, tree)


def _read_kv(path: Path) -> dict[str, str]:
    """``$GITHUB_OUTPUT`` / ``$GITHUB_ENV`` lines: ``name=value`` and ``name<<DELIM`` blocks."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    lines = path.read_text(encoding="utf-8").splitlines()
    pos = 0
    while pos < len(lines):
        line = lines[pos]
        pos += 1
        if "<<" in line and ("=" not in line or line.index("<<") < line.index("=")):
            name, delimiter = line.split("<<", 1)
            block: list[str] = []
            while pos < len(lines) and lines[pos] != delimiter:
                block.append(lines[pos])
                pos += 1
            pos += 1
            values[name] = "\n".join(block)
        elif "=" in line:
            name, value = line.split("=", 1)
            values[name] = value
    return values


class WorkflowReplay:
    """Run the workflow's jobs one leg at a time, in the order a test chooses."""

    def __init__(
        self,
        workflow: Path,
        origin: Origin,
        root: Path,
        *,
        inputs: Mapping[str, object],
        key_hook: KeyHook,
        repository: str = "example/example",
        run_id: int = 77,
        variables: Mapping[str, str] | None = None,
    ) -> None:
        self.document = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        self.workflow_path = ".github/workflows/" + workflow.name
        self.origin = origin
        self.root = root
        self.store = ArtifactStore()
        self.key_hook = key_hook
        self.repository = repository
        self.run_id = run_id
        declared = self.document[True]["workflow_dispatch"]["inputs"]
        self.inputs = {name: spec.get("default") for name, spec in declared.items()} | dict(inputs)
        self.variables = dict(variables or {})
        #: The run's cache entries by exact key: the leg that saved each (bh-b0sb1d).
        self.caches: dict[str, str] = {}
        #: Every key a restore asked for, hit or miss, in order (bh-jai6x3).
        self.cache_requests: list[str] = []
        #: Every refused save: ``(job label, key)`` (bh-jai6x3).
        self.cache_denials: list[tuple[str, str]] = []
        self.needs: dict[str, dict] = {}
        self.legs: dict[str, list[JobRun]] = {}
        self._count = 0
        shim = root / "bin"
        shim.mkdir(parents=True, exist_ok=True)
        python3 = shim / "python3"
        python3.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        python3.chmod(0o755)
        self.path = f"{shim}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}"

    # -- planning --------------------------------------------------------------------------

    @property
    def jobs(self) -> dict[str, dict]:
        return self.document["jobs"]

    def job_needs(self, job: str) -> list[str]:
        needs = self.jobs[job].get("needs") or []
        return [needs] if isinstance(needs, str) else list(needs)

    def _context(self, job: str) -> dict:
        context = {
            "github": {
                "workflow_sha": self.origin.validator,
                "repository": self.repository,
                "run_id": str(self.run_id),
                "run_attempt": "1",
            },
            "inputs": self.inputs,
            "vars": self.variables,
            "needs": {name: self.needs.get(name, {}) for name in self.job_needs(job)},
        }
        workflow_env = self.document.get("env") or {}
        context["env"] = {k: _text(render(v, context)) for k, v in workflow_env.items()}
        return context

    def job_status(self, job: str) -> dict[str, bool]:
        results = [self.needs.get(name, {}).get("result") for name in self.job_needs(job)]
        return {
            "success": all(result == "success" for result in results),
            "failure": any(result == "failure" for result in results),
            "cancelled": False,
            "always": True,
        }

    def cache_mode(self, job: str) -> str:
        """The job's effective ``cache-mode``: its own, else the workflow's, else the
        ``workflow_dispatch`` default (``write``)."""
        mode = self.jobs[job].get("cache-mode") or self.document.get("cache-mode") or "write"
        assert mode in CACHE_MODES, (job, mode)
        return str(mode)

    def direct_cache_save(self, job: str, label: str, key: str) -> tuple[bool, str]:
        """A save straight through the cache service with ``job``'s runtime token, bypassing
        any action (what a candidate's code can do with ACTIONS_RUNTIME_TOKEN): ``(created,
        message)``.  The token carries the job's mode, so a read-only job is refused."""
        mode = self.cache_mode(job)
        if mode not in _CACHE_CAN_SAVE:
            self.cache_denials.append((label, key))
            return False, f"{CACHE_WRITE_DENIED} the job's cache-mode is {mode}"
        if key in self.caches:  # entries are immutable: the first writer of a key wins
            return False, f"the key {key} already exists"
        self.caches[key] = label
        return True, f"created {key}"

    def runs(self, job: str) -> bool:
        """Whether the job's ``if:`` lets it run, given the jobs finished so far."""
        context = self._context(job)
        return condition(self.jobs[job].get("if"), context, self.job_status(job))

    def matrix(self, job: str) -> list[dict]:
        strategy = self.jobs[job].get("strategy")
        if not strategy:
            return [{}]
        context = self._context(job)
        parallel = render(strategy.get("max-parallel", 1), context)
        assert isinstance(parallel, int) and parallel >= 1, (job, parallel)
        matrix = render(strategy["matrix"], context)
        assert isinstance(matrix, dict) and matrix.get("include"), (job, matrix)
        return list(matrix["include"])

    def shard_jobs(self) -> list[str]:
        """The jobs that run a key's shards from the plan's matrix: ``collect`` and
        ``partition`` aside."""
        return [
            name
            for name, job in self.jobs.items()
            if job.get("strategy")
            and name not in ("collect", "partition")
            and "plan" in self.job_needs(name)
        ]

    # -- running ---------------------------------------------------------------------------

    def run_job(self, job: str, leg: Mapping | None = None) -> JobRun:
        """Run one leg of ``job`` (``leg`` is its matrix entry) and record it."""
        spec = self.jobs[job]
        self._count += 1
        label = str((leg or {}).get("label") or job)
        workspace = self.root / f"{self._count:02d}-{job}-{label}" / "ws"
        temp = workspace.parent / "temp"
        workspace.mkdir(parents=True)
        temp.mkdir()
        home = workspace.parent / "home"
        home.mkdir()
        context = self._context(job) | {"matrix": dict(leg or {}), "runner": {"temp": str(temp)}}
        steps: dict[str, dict] = {}
        context["steps"] = steps
        job_env: dict[str, str] = {}
        annotations: list[str] = []
        failed = False
        for position, step in enumerate(spec["steps"]):
            sid = step.get("id") or f"__{position}"
            status = {"success": not failed, "failure": failed, "cancelled": False, "always": True}
            if not condition(step.get("if"), context, status):
                continue
            env = {
                **context["env"],
                **job_env,
                **{k: _text(render(v, context)) for k, v in (step.get("env") or {}).items()},
            }
            context_env = dict(context["env"])
            context["env"] = env
            try:
                outputs = self._step(job, leg or {}, step, env, (workspace, temp, home), context)
                annotations.extend(outputs.pop("__annotations__", []))
                outcome = "success"
            except (subprocess.CalledProcessError, UploadRefused, AssertionError) as exc:
                annotations.append(f"step {step.get('name') or sid} failed: {exc}")
                outputs, outcome = {}, "failure"
            finally:
                context["env"] = context_env
            if outcome == "success" and "__env__" in outputs:
                job_env.update(json.loads(outputs.pop("__env__")))
            conclusion = (
                "success" if outcome == "success" or step.get("continue-on-error") else "failure"
            )
            failed = failed or conclusion == "failure"
            steps[sid] = {"outputs": outputs, "outcome": outcome, "conclusion": conclusion}
        result = "failure" if failed else "success"
        job_outputs = {
            name: _text(render(value, context))
            for name, value in (spec.get("outputs") or {}).items()
        }
        run = JobRun(job, label, result, job_outputs, annotations, steps, workspace, temp)
        self.legs.setdefault(job, []).append(run)
        return run

    def finish(self, job: str, *, skipped: bool = False) -> dict:
        """Close ``job`` (every leg run): its ``needs`` entry, outputs merged as GitHub does."""
        if skipped:
            self.needs[job] = {"result": "skipped", "outputs": {}}
            return self.needs[job]
        outputs: dict[str, str] = {}
        for leg in self.legs.get(job, []):  # in the order the legs finished
            outputs.update({name: value for name, value in leg.outputs.items() if value != ""})
        results = [leg.result for leg in self.legs.get(job, [])]
        result = "failure" if "failure" in results else "success"
        self.needs[job] = {"result": result, "outputs": outputs}
        return self.needs[job]

    # -- steps -----------------------------------------------------------------------------

    def _base_env(self, workspace: Path, temp: Path, home: Path) -> dict[str, str]:
        return {
            "PATH": self.path,
            "LANG": "C.UTF-8",
            **_git_env(home),
            "GITHUB_WORKSPACE": str(workspace),
            "RUNNER_TEMP": str(temp),
            "GITHUB_REPOSITORY": self.repository,
            "GITHUB_REPOSITORY_ID": "1297186619",
            "GITHUB_RUN_ID": str(self.run_id),
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_WORKFLOW_REF": f"{self.repository}/{self.workflow_path}@refs/heads/main",
            "GITHUB_WORKFLOW_SHA": self.origin.validator,
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": "Linux",
            "RUNNER_ARCH": "X64",
            "ImageOS": "ubuntu24",
            "ImageVersion": "20261201.1",
        }

    def _job_env(self, job: str) -> dict[str, str]:
        """What the runner adds for this job: its effective cache mode (bh-jai6x3)."""
        return {"ACTIONS_CACHE_MODE": self.cache_mode(job)}

    def _step(
        self,
        job: str,
        leg: Mapping,
        step: Mapping,
        env: dict[str, str],
        dirs: tuple[Path, Path, Path],
        context: Mapping,
    ) -> dict:
        workspace, temp, home = dirs
        uses = str(step.get("uses", ""))
        with_ = {k: render(v, context) for k, v in (step.get("with") or {}).items()}
        base = self._base_env(workspace, temp, home) | self._job_env(job)
        label = str(leg.get("label") or job)
        notes: list[str] = []
        if uses.startswith("actions/checkout@"):
            return self._checkout(workspace, with_, base)
        if uses == "./tooling/.github/actions/validate-setup":
            assert {"key", "tooling", "candidate"} <= set(with_), with_
            assert set(with_) <= {"key", "tooling", "candidate", "profile"}, with_
            return {}
        if uses.startswith("actions/upload-artifact@"):
            return self._upload(label, with_, notes) | {"__annotations__": notes}
        if uses.startswith("actions/download-artifact@"):
            return self._download(with_, notes) | {"__annotations__": notes}
        if uses.startswith("actions/cache/restore@"):
            assert set(with_) == {"key", "path"}, with_  # exact keys only: no restore-keys
            key = str(with_["key"])
            self.cache_requests.append(key)
            hit = key in self.caches and self.cache_mode(job) in _CACHE_CAN_RESTORE
            return {"cache-hit": "true" if hit else "", "cache-primary-key": key}
        if uses.startswith("actions/cache/save@"):
            assert set(with_) == {"key", "path"}, with_
            created, message = self.direct_cache_save(job, label, str(with_["key"]))
            if not created:  # a refused save warns; it never fails the step (E13)
                notes.append(f"::warning::{message}")
            return {"__annotations__": notes}
        if uses:
            raise AssertionError(f"the replay does not model {uses}")
        self._count += 1
        outputs_file = temp / f"github-output-{self._count}"
        env_file = temp / "github-env"
        env_file.touch()
        if step.get("id") in CANDIDATE_STEPS:
            outputs = dict(self.key_hook(job, leg, {**base, **env}, self.store, outputs_file))
            return outputs | _read_kv(outputs_file)
        script = str(step["run"])
        if re.fullmatch(r"sleep [0-9]+", script.strip()):
            return {}  # a back-off before an upload retry: the replay does not wait
        flat = script.replace("\\\n", " ")
        assert not _CANDIDATE_RUNNER.search(flat), "a step that runs candidate code needs a hook"
        cwd = workspace / str(step.get("working-directory", "."))
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
            cwd=cwd,
            env={**base, **env, "GITHUB_OUTPUT": str(outputs_file), "GITHUB_ENV": str(env_file)},
            capture_output=True,
            text=True,
            check=False,
        )
        notes = [
            line
            for line in (done.stdout + done.stderr).splitlines()
            if line.startswith(("::warning", "::error", "::notice"))
        ]
        if done.returncode != 0:
            raise subprocess.CalledProcessError(
                done.returncode, step.get("name") or "run", done.stdout, done.stderr[-3000:]
            )
        outputs: dict = dict(_read_kv(outputs_file))
        outputs["__env__"] = json.dumps(_read_kv(env_file))
        outputs["__annotations__"] = notes
        return outputs

    def _checkout(self, workspace: Path, with_: Mapping, env: Mapping[str, str]) -> dict:
        target = workspace / str(with_["path"])
        git = {"env": dict(env), "check": True, "capture_output": True}
        subprocess.run(["git", "clone", "-q", "--no-checkout", self.origin.url, str(target)], **git)
        subprocess.run(
            ["git", "-C", str(target), "checkout", "-q", "--detach", str(with_["ref"])], **git
        )
        return {}

    def _upload(self, uploader: str, with_: Mapping, annotations: list[str]) -> dict[str, str]:
        lines = [line.strip() for line in str(with_["path"]).splitlines() if line.strip()]
        files = _collect_files(lines)
        if not files:
            if with_.get("if-no-files-found", "warn") == "error":
                raise UploadRefused(f"no files found for {with_['name']}")
            annotations.append(f"::warning::no files found for {with_['name']}")
            return {}
        overwrite = bool(with_.get("overwrite")) and str(with_.get("overwrite")) != "false"
        artifact = self.store.upload(uploader, str(with_["name"]), files, overwrite=overwrite)
        return {"artifact-id": str(artifact.id), "artifact-url": f"#/{artifact.id}"}

    def _download(self, with_: Mapping, annotations: list[str]) -> dict[str, str]:
        path = Path(str(with_["path"]))
        ids_text = str(with_.get("artifact-ids") or "")
        if ids_text:
            wanted = [int(part) for part in ids_text.split(",") if part.strip()]
            held = self.store.by_id()
            found = [held[i] for i in wanted if i in held]
            if not found:
                raise UploadRefused("None of the provided artifact IDs were found")
            missing = [i for i in wanted if i not in held]
            if missing:
                annotations.append(
                    f"::warning::Could not find the following artifact IDs: {missing}"
                )
        else:
            pattern = str(with_.get("pattern") or "*")
            found = [a for n, a in self.store.artifacts.items() if fnmatch.fnmatchcase(n, pattern)]
        path.mkdir(parents=True, exist_ok=True)
        for artifact in found:
            self.store.extract(artifact, path)
        return {"download-path": str(path)}
