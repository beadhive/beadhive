"""The phase-2 workflow's plan check and key-attestation writer (bh-rvl3a7; trust ADR 4, 6b).

``.github/workflows/validate-dispatch.yml`` runs by ``workflow_dispatch`` on the integration
branch with the candidate as an input (``dispatch: main-with-input``).  Every job checks out the
validator -- the workflow's own commit, ``github.workflow_sha`` -- into ``tooling/`` and runs
every script from there; the candidate is checked out by sha into ``candidate/`` and only
tested.  This module holds the two steps that are trust-bearing and so must never come from the
candidate's tree:

``python -P -m beadhive.bootstrap.remote_attestation_writer dispatch-plan --repo <git dir>
--wrapper <W> --sha <C> --bead <id> --corr <uuid> --backend <entry name> --github-output``
    The ``plan`` job's step.  ``--repo`` holds W and C as fetched objects (nothing checked out,
    nothing executed).  Checks every dispatch input's shape before any use, then that W is a
    wrapper of C (exactly one parent, C; W adds only the request file; C's tree is the
    request's) and that the request names the same commit and bead as the inputs: the runner
    refuses inputs that disagree with the request file (routing ADR, ``bh-uf4cd`` Rec. 1).
    Prints the job outputs: the contract's plan lines (:func:`remote_validation.github_output`),
    the shard and collect matrices split from its one matrix, the request JSON, and the echoed
    ``wrapper``, ``corr`` and ``backend``.  Exit 2 with a named error otherwise.

``python -P -m beadhive.bootstrap.remote_attestation_writer attestation --request <file>
--artifacts <dir> --repo <tooling checkout> --commit <C> --corr <uuid> --backend <entry name>
[--wrapper <W>] [--not-applicable-keys <list>] --out <dir>``
    The aggregate (signing) job's step.  It never runs candidate code and restores no cache.
    For each requested key it folds the shard verdicts (``remote-verdict-v2``, relayed from the
    ``verdict-<label>`` artifacts) into one ``remote-attestation-v1`` key attestation
    (:func:`build_key_attestation`) and writes ``attestation-<key>.json`` plus the merged JUnit
    report ``junit-<key>.xml`` the attestation digests.  First-hand, never from a shard: the
    candidate's commit and tree (resolved from ``--repo``, where C was fetched as objects), the
    command and its hash (``just attest-<key>``), the merged report's digest and tally, the
    workflow identity (:func:`workflow_from_env`), the validator digest over ``--repo`` at
    ``GITHUB_WORKFLOW_SHA`` and the signer's runner.  Relayed and cross-checked: the shard
    outcomes, fence (capped by ``--not-applicable-keys``, bh-08gx1e), runner, cache and protocol
    results; every shard must name this candidate, this run, this producer and this command, and
    every JUnit report it names must match its digest.  Anything that does not hold is a
    problem, and a problem is never a pass.  Signing is the workflow's
    (``actions/attest-build-provenance``, only when the ``sign`` input is true); the signer signs
    whatever the run produced (trust ADR section 7).

Imports the standard library and modules already in the validator path set only; this module is
itself in the set (``modules.work.domain.validator_digest.VALIDATOR_TOOLING_PATHS``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from ..modules.work.application.validator_digest import validator_digest
from ..modules.work.domain import advisory_verdict, remote_attestation
from ..modules.work.domain import remote_validation as contract
from .remote_validation import runner_from_env

__all__ = [
    "DispatchPlanError",
    "build_key_attestation",
    "dispatch_plan",
    "main",
    "merge_junit",
    "split_matrix",
    "workflow_from_env",
]

#: The backend type of this validator: a constant here, never a dispatch input (trust ADR 6b).
PRODUCER_TYPE = "gh-actions"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class DispatchPlanError(ValueError):
    """The dispatch inputs, the wrapper or its request file cannot be planned: nothing runs."""


def key_command(key: str) -> str:
    """The validator's own key-to-command rule: the unexpanded ``just attest-<key>``."""
    return f"just attest-{key}"


def _git(repo: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    return done.returncode, done.stdout.strip()


def _resolve(repo: Path, rev: str) -> str | None:
    code, out = _git(repo, "rev-parse", "--verify", "--quiet", rev)
    return out if code == 0 and contract.is_object_id(out) else None


# ---- dispatch-plan --------------------------------------------------------------------------


def _check_inputs(*, wrapper: str, sha: str, bead: str, corr: str, backend: str) -> None:
    for name, value, ok in (
        ("wrapper", wrapper, contract.is_object_id(wrapper)),
        ("sha", sha, contract.is_object_id(sha)),
        ("bead", bead, contract.is_name(bead)),
        ("corr", corr, isinstance(corr, str) and _UUID.fullmatch(corr) is not None),
        ("backend", backend, contract.is_name(backend)),
    ):
        if not ok:
            raise DispatchPlanError(f"dispatch input {name} is malformed: {value!r}")


def split_matrix(planned: Mapping) -> dict[str, str]:
    """The plan's one matrix split, never edited: shard entries, collect entries, has_collect.

    The collect jobs need every shard's test list, so they run as a second job after the shard
    job (the same split ``validate.yml`` makes).
    """
    include = planned["matrix"]["include"]
    shards = [entry for entry in include if entry["job"] == "shard"]
    collects = [entry for entry in include if entry["job"] == "collect"]
    return {
        "shard_matrix": _compact({"include": shards}),
        "collect_matrix": _compact({"include": collects}),
        "has_collect": "true" if collects else "false",
    }


def _compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def dispatch_plan(
    repo: Path, *, wrapper: str, sha: str, bead: str, corr: str, backend: str
) -> tuple[contract.RemoteRequest, dict]:
    """The checked request and its plan for one dispatch; :class:`DispatchPlanError` otherwise."""
    _check_inputs(wrapper=wrapper, sha=sha, bead=bead, corr=corr, backend=backend)
    code, parents = _git(repo, "rev-list", "--parents", "-n", "1", wrapper)
    if code != 0:
        raise DispatchPlanError(f"wrapper {wrapper} is not available (was it fetched?)")
    if parents.split() != [wrapper, sha]:
        raise DispatchPlanError(
            f"wrapper {wrapper} must have exactly one parent, the candidate {sha}"
        )
    code, changed = _git(repo, "diff-tree", "-r", "--no-commit-id", "--name-only", sha, wrapper)
    if code != 0 or changed.splitlines() != [contract.REQUEST_PATH]:
        raise DispatchPlanError(
            f"the wrapper must differ from its parent in {contract.REQUEST_PATH} only"
        )
    code, text = _git(repo, "show", f"{wrapper}:{contract.REQUEST_PATH}")
    if code != 0:
        raise DispatchPlanError(f"{contract.REQUEST_PATH} is not in the wrapper {wrapper}")
    try:
        request = contract.parse_request(json.loads(text))
    except ValueError as exc:  # RemoteRequestError, JSONDecodeError
        raise DispatchPlanError(f"the wrapper's request file is invalid: {exc}") from None
    if request.commit != sha:
        raise DispatchPlanError(
            f"input sha {sha} disagrees with the request's commit {request.commit}"
        )
    if request.bead != bead:
        raise DispatchPlanError(
            f"input bead {bead} disagrees with the request's bead {request.bead}"
        )
    if _resolve(repo, f"{sha}^{{tree}}") != request.tree:
        raise DispatchPlanError("the request's tree is not the tree of the candidate commit")
    return request, contract.plan(request)


def _cmd_dispatch_plan(args: argparse.Namespace) -> int:
    request, planned = dispatch_plan(
        Path(args.repo),
        wrapper=args.wrapper,
        sha=args.sha,
        bead=args.bead,
        corr=args.corr,
        backend=args.backend,
    )
    lines = [
        contract.github_output(planned),
        *(f"{name}={value}\n" for name, value in split_matrix(planned).items()),
        f"request={_compact(request.to_json())}\n",
        f"wrapper={args.wrapper}\n",
        f"corr={args.corr}\n",
        f"backend={args.backend}\n",
    ]
    sys.stdout.write("".join(lines))
    return 0


# ---- the workflow identity ------------------------------------------------------------------


def workflow_from_env(env: Mapping[str, str] | None = None) -> dict:
    """The attestation's ``workflow`` object, first-hand from the runner environment.

    ``path`` is ``GITHUB_WORKFLOW_REF`` (``<owner>/<repo>/<path>@<ref>``) less the repository and
    the ref; ``sha`` is ``GITHUB_WORKFLOW_SHA`` (the validator commit, never the candidate's).
    Raises ``ValueError`` naming the first variable that is unset or malformed: the attestation
    is never written with a guessed identity.
    """
    source = os.environ if env is None else env

    def need(name: str) -> str:
        value = source.get(name, "")
        if not value:
            raise ValueError(f"{name} is not set: the workflow identity is unknown")
        return value

    def number(name: str) -> int:
        value = need(name)
        if not value.isdigit() or int(value) < 1:
            raise ValueError(f"{name} is not a positive integer: {value!r}")
        return int(value)

    repository = need("GITHUB_REPOSITORY")
    if not contract.is_repository(repository):
        raise ValueError(f"GITHUB_REPOSITORY is not owner/name: {repository!r}")
    workflow_ref = need("GITHUB_WORKFLOW_REF")
    path, at, _ = workflow_ref.partition("@")
    path = path.removeprefix(f"{repository}/") if path.startswith(f"{repository}/") else ""
    if not at or not path:
        raise ValueError(f"GITHUB_WORKFLOW_REF does not name a workflow of {repository}")
    sha = need("GITHUB_WORKFLOW_SHA")
    if not contract.is_object_id(sha):
        raise ValueError(f"GITHUB_WORKFLOW_SHA is not an object id: {sha!r}")
    run_id = number("GITHUB_RUN_ID")
    return {
        "repository": repository,
        "repository_id": number("GITHUB_REPOSITORY_ID"),
        "path": path,
        "ref": need("GITHUB_REF"),
        "sha": sha,
        "event": need("GITHUB_EVENT_NAME"),
        "run_id": run_id,
        "run_attempt": number("GITHUB_RUN_ATTEMPT"),
        "run_url": contract.run_url(repository, run_id),
    }


# ---- JUnit ----------------------------------------------------------------------------------


def merge_junit(reports: Sequence[Path]) -> bytes:
    """One ``<testsuites>`` report holding every ``<testsuite>`` of ``reports``, in order.

    Each report is first read by the store's own ``summarize_junit`` (which refuses a DOCTYPE or
    entity declaration, an oversized or unparsable file); a ``<testsuites>`` root contributes its
    suites, a ``<testsuite>`` root itself.  Deterministic for the same inputs.
    """
    advisory_verdict.summarize_junit(reports)  # raises AdvisoryInputError on a bad report
    root = ET.Element("testsuites")
    for report in reports:
        parsed = ET.fromstring(report.read_bytes())  # noqa: S314 - refused DOCTYPE/entities above
        suites = (
            [parsed] if parsed.tag == "testsuite" else [s for s in parsed if s.tag == "testsuite"]
        )
        root.extend(suites)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


# ---- the key attestation --------------------------------------------------------------------


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _shard_problems(
    verdict: Mapping,
    *,
    key: str,
    index: int,
    count: int,
    candidate: Mapping[str, str],
    producer: Mapping[str, str],
    cmd_hash: str,
    workflow: Mapping,
    bead: str,
) -> list[str]:
    label = contract.shard_label(key, index, count)
    found: list[str] = []
    if (verdict["key"], verdict["shard"]["index"], verdict["shard"]["count"]) != (
        key,
        index,
        count,
    ):
        found.append(f"{label}: the verdict names another key or shard")
    if verdict["sha"] != candidate["commit"] or verdict["tree"] != candidate["tree"]:
        found.append(f"{label}: the verdict does not name the candidate commit and tree")
    if verdict["run_url"] != workflow["run_url"]:
        found.append(f"{label}: the verdict names another run ({verdict['run_url']})")
    attempt = verdict.get("run_attempt")
    if attempt is not None and attempt > workflow["run_attempt"]:
        found.append(f"{label}: the verdict names a later attempt {attempt}")
    if dict(verdict["producer"]) != dict(producer):
        found.append(f"{label}: the verdict names another producer {verdict['producer']}")
    if verdict["cmd_hash"] != cmd_hash:
        found.append(f"{label}: the verdict's cmd_hash is not the validator's for {key}")
    if verdict["bead"] not in (None, bead):
        found.append(f"{label}: the verdict names another bead {verdict['bead']!r}")
    return found


def _shard_reports(
    verdict: Mapping, reports: Mapping[str, Path], label: str
) -> tuple[list[Path], list[str]]:
    """The shard's named reports, each checked against the digest its verdict relays."""
    paths: list[Path] = []
    found: list[str] = []
    for name in verdict.get("junit") or []:
        path = reports.get(name)
        if path is None:
            found.append(f"{label}: JUnit report {name} is missing")
        elif _sha256(path.read_bytes()) != verdict["junit_sha256"][name]:
            found.append(f"{label}: JUnit report {name} does not match its digest")
        else:
            paths.append(path)
    return paths, found


def _collect_problems(
    document: Mapping | None,
    *,
    key: str,
    count: int,
    candidate: Mapping[str, str],
    workflow: Mapping,
) -> tuple[int | None, list[str]]:
    """``(selected, problems)`` for a sharded key's collect document."""
    name = f"{key} ({count} shards)"
    if document is None:
        return None, [f"{name}: no collect document (collect-{key}-of-{count})"]
    try:
        parsed = contract.parse_collect(dict(document))
    except ValueError as exc:
        return None, [f"{name}: {exc}"]
    found: list[str] = []
    if (parsed["key"], parsed["shards"]) != (key, count):
        found.append(f"{name}: the collect document names another key or shard count")
    if document.get("sha") != candidate["commit"] or document.get("tree") != candidate["tree"]:
        found.append(f"{name}: the collect document does not name the candidate")
    if document.get("run_url") != workflow["run_url"]:
        found.append(f"{name}: the collect document names another run")
    if parsed["collected"] is None:
        found.append(f"{name}: the collect job reported error (collection failed or not disjoint)")
    elif parsed["collected"]["selected"] == 0:
        found.append(f"{name}: the key collected 0 tests (vacuous)")
    selected = None if found else parsed["collected"]["selected"]
    return selected, found


def build_key_attestation(
    request: contract.RemoteRequest,
    item: contract.KeyRequest,
    *,
    candidate: Mapping[str, str],
    corr: str,
    backend: str,
    wrapper: str | None,
    shard_files: Mapping[int, bytes | None],
    shard_reports: Mapping[int, Mapping[str, Path]],
    collect: Mapping | None,
    workflow: Mapping,
    validator: Mapping,
    signer: Mapping,
    created_at: str,
    merged_junit: Path,
    fence_not_applicable: bool = False,
) -> dict:
    """Fold ``item``'s shard verdicts into its ``remote-attestation-v1``; validated.

    ``shard_files`` maps every shard index ``1..item.shards`` to its ``remote-verdict-v2`` file
    bytes (``None`` when the artifact is missing); ``shard_reports`` to ``{file name: path}`` of
    the JUnit reports its ``junit-<label>`` artifact holds; ``collect`` is the collect document
    of a sharded key (``None`` when missing).  ``candidate``, ``workflow``, ``validator`` and
    ``signer`` are first-hand.  The merged JUnit report is written to ``merged_junit`` when the
    key expects JUnit and any report is present.

    The outcome is ``fail`` when any shard genuinely failed (its exit code kept), else ``error``
    on any problem (a missing, malformed or foreign shard, a report that does not match its
    digest, a key whose shards do not reconcile), else ``vacuous`` when JUnit was expected but
    no test ran or every test skipped, else ``pass``.  Raises
    ``remote_attestation.RemoteAttestationError`` when the document would not parse.

    The fence is the validator's to cap, never the shard's to claim (bh-08gx1e):
    ``fence_not_applicable`` is the workflow's own list naming the key, and every shard fence
    passes through :func:`remote_attestation.fence_for_key` -- ``not-applicable`` for such a key
    whatever its shard says, and never ``not-applicable`` for any other.
    """
    key, count = item.key, item.shards
    cmd = key_command(key)
    cmd_hash = remote_attestation.command_hash(cmd)
    producer = {"backend": backend, "type": PRODUCER_TYPE}
    problems: list[str] = []
    verdicts: dict[int, dict] = {}
    digests: list[str] = []
    reports: list[Path] = []
    tests_by_shard: dict[int, int] = {}
    for index in range(1, count + 1):
        label = contract.shard_label(key, index, count)
        raw = shard_files.get(index)
        if raw is None:
            problems.append(f"{label}: no remote-verdict-v2 (the shard's artifact is missing)")
            continue
        try:
            verdict = remote_attestation.parse_remote_verdict_v2(json.loads(raw))
        except ValueError as exc:
            problems.append(f"{label}: {exc}"[:4096])
            continue
        found = _shard_problems(
            verdict,
            key=key,
            index=index,
            count=count,
            candidate=candidate,
            producer=producer,
            cmd_hash=cmd_hash,
            workflow=workflow,
            bead=request.bead,
        )
        paths, missing = _shard_reports(verdict, shard_reports.get(index, {}), label)
        found.extend(missing)
        problems.extend(found)
        if found:
            continue
        verdict = {
            **verdict,
            "fence": remote_attestation.fence_for_key(
                verdict["fence"], not_applicable=fence_not_applicable
            ),
        }
        verdicts[index] = verdict
        digests.append(_sha256(raw))
        reports.extend(paths)
        if paths:
            tests_by_shard[index] = advisory_verdict.summarize_junit(paths)["tests"]
    expected_values = {verdict["junit_expected"] for verdict in verdicts.values()}
    if len(expected_values) > 1:
        problems.append(f"{key}: the shards disagree on whether JUnit is expected")
    expected = expected_values != {False}
    junit = {"expected": expected, "sha256": None, "tests": 0, "passed": 0}
    junit.update({"failed": 0, "errors": 0, "skipped": 0})
    if expected and reports:
        merged = merge_junit(reports)
        merged_junit.write_bytes(merged)
        tally = advisory_verdict.summarize_junit([merged_junit])
        junit.update({field: tally[field] for field in ("tests", "passed", "failed", "errors")})
        junit.update({"skipped": tally["skipped"], "sha256": _sha256(merged)})
    selected: int | None = None
    reconciled = disjoint = len(verdicts) == count
    if count > 1:
        selected, found = _collect_problems(
            collect, key=key, count=count, candidate=candidate, workflow=workflow
        )
        problems.extend(found)
        disjoint = disjoint and not found
        ran = sum(tests_by_shard.values())
        if selected is not None and len(tests_by_shard) == count and ran != selected:
            problems.append(f"{key}: the shards ran {ran} tests but the key collected {selected}")
        reconciled = (
            reconciled and selected is not None and len(tests_by_shard) == count and ran == selected
        )
    outcomes = {index: verdict["outcome"] for index, verdict in verdicts.items()}
    failed = sorted(index for index, outcome in outcomes.items() if outcome == "fail")
    exit_code: int | None
    if failed:
        outcome, exit_code = "fail", verdicts[failed[0]]["exit_code"]
    elif problems or "error" in outcomes.values() or len(verdicts) != count:
        outcome, exit_code = "error", None
        if not problems:
            problems.append(f"{key}: a shard reported error")
    elif expected and (junit["tests"] == 0 or junit["skipped"] == junit["tests"]):
        outcome, exit_code = "vacuous", 0
        problems.append(f"{key}: JUnit was expected but no test ran (or every test skipped)")
    else:
        outcome, exit_code = "pass", 0
    states = [
        verdicts[i]["fence"]["state"] if i in verdicts else "unfenced" for i in range(1, count + 1)
    ]
    ordered = sorted(verdicts.items())
    document = {
        "schema": remote_attestation.ATTESTATION_SCHEMA,
        "producer": producer,
        "candidate": {"commit": candidate["commit"], "tree": candidate["tree"]},
        "request": {"bead": request.bead, "corr": corr, "wrapper": wrapper},
        "key": key,
        "cmd": cmd,
        "cmd_hash": cmd_hash,
        "outcome": outcome,
        "exit_code": exit_code,
        "problems": [problem[:4096] for problem in problems[:256]],
        "shards": {
            "count": count,
            "reconciled": reconciled,
            "disjoint": disjoint,
            "collected_selected": selected,
            "verdict_sha256": digests,
        },
        "junit": junit,
        "fence": {
            "state": states[0] if len(set(states)) == 1 else "mixed",
            "mechanisms": sorted(
                {v["fence"]["mechanism"] for _, v in ordered if v["fence"]["mechanism"]}
            ),
            "shards": [
                {"index": i, "state": v["fence"]["state"], "mechanism": v["fence"]["mechanism"]}
                for i, v in ordered
            ],
        },
        "runner": {
            "signer": dict(signer),
            "shards": [{"index": i, **v["runner"]} for i, v in ordered],
        },
        "workflow": dict(workflow),
        "validator": dict(validator),
        "cache": {
            "signer": "none",
            "shards": [
                {
                    "index": i,
                    "mode": v["cache"]["mode"],
                    "manifests": [
                        e["manifest_sha256"] for e in v["cache"]["entries"] if e["manifest_sha256"]
                    ],
                }
                for i, v in ordered
            ],
        },
        "result_protocol": {
            "applied": any(v["result_protocol"] is not None for _, v in ordered),
            "verdicts": [
                {"index": i, **v["result_protocol"]}
                for i, v in ordered
                if v["result_protocol"] is not None
            ],
        },
        "created_at": created_at,
        "wall_seconds": max((v["wall_seconds"] for _, v in ordered), default=0),
    }
    return remote_attestation.parse_remote_attestation(document)


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _read_object(path: Path) -> dict | None:
    raw = _read_bytes(path)
    try:
        value = json.loads(raw) if raw is not None else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _candidate(repo: Path, commit: str) -> dict[str, str]:
    """C's commit and tree, resolved first-hand from fetched objects in ``repo``."""
    if not contract.is_object_id(commit):
        raise ValueError(f"--commit is not an object id: {commit!r}")
    resolved = _resolve(repo, f"{commit}^{{commit}}")
    tree = _resolve(repo, f"{commit}^{{tree}}")
    if resolved != commit or tree is None:
        raise ValueError(f"candidate commit {commit} is not available in {repo}")
    return {"commit": commit, "tree": tree}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cmd_attestation(args: argparse.Namespace) -> int:
    request = contract.load_request(args.request)
    repo = Path(args.repo)
    candidate = _candidate(repo, args.commit)
    if candidate["commit"] != request.commit or candidate["tree"] != request.tree:
        raise ValueError("--commit is not the request's candidate commit and tree")
    if not _UUID.fullmatch(args.corr) or not contract.is_name(args.backend):
        raise ValueError("--corr must be a UUID and --backend a name")
    if args.wrapper is not None and not contract.is_object_id(args.wrapper):
        raise ValueError(f"--wrapper is not an object id: {args.wrapper!r}")
    workflow = workflow_from_env()
    validator = validator_digest(workflow["sha"], workflow=workflow["path"], repo=repo).to_json()
    signer = runner_from_env()
    unfenced_keys = remote_attestation.parse_fence_not_applicable_keys(args.not_applicable_keys)
    artifacts, out = Path(args.artifacts), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    created_at = _now()
    for item in request.keys:
        shard_files: dict[int, bytes | None] = {}
        shard_reports: dict[int, dict[str, Path]] = {}
        for index in range(1, item.shards + 1):
            name = contract.ArtifactName("verdict", item.key, index, item.shards)
            shard_files[index] = _read_bytes(
                artifacts / name.name / f"verdict-v2-{name.label}.json"
            )
            folder = artifacts / name.sibling("junit").name
            found = sorted(folder.glob(contract.JUNIT_REPORT_GLOB)) if folder.is_dir() else []
            shard_reports[index] = {path.name: path for path in found}
        collect = None
        if item.shards > 1:
            name = contract.ArtifactName("collect", item.key, 0, item.shards)
            collect = _read_object(artifacts / name.name / name.collect_file)
        merged = out / f"junit-{item.key}.xml"
        attestation = build_key_attestation(
            request,
            item,
            candidate=candidate,
            corr=args.corr,
            backend=args.backend,
            wrapper=args.wrapper,
            shard_files=shard_files,
            shard_reports=shard_reports,
            collect=collect,
            workflow=workflow,
            validator=validator,
            signer=signer,
            created_at=created_at,
            merged_junit=merged,
            fence_not_applicable=item.key in unfenced_keys,
        )
        target = out / f"attestation-{item.key}.json"
        target.write_text(remote_attestation.attestation_text(attestation), encoding="utf-8")
        sys.stdout.write(f"{target}: {attestation['outcome']}\n")
    sys.stdout.write(f"validator digest {validator['digest']} at {workflow['sha']}\n")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m beadhive.bootstrap.remote_attestation_writer",
        description="The phase-2 validation workflow's plan check and key-attestation writer.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("dispatch-plan", help="check the dispatch inputs and plan the jobs")
    p.add_argument("--repo", required=True, help="a git dir holding W and C as fetched objects")
    p.add_argument("--wrapper", required=True, help="the wrapper commit W (40/64 hex)")
    p.add_argument("--sha", required=True, help="the candidate commit C (40/64 hex)")
    p.add_argument("--bead", required=True)
    p.add_argument("--corr", required=True, help="the dispatch's correlation id (a UUID)")
    p.add_argument("--backend", required=True, help="the routing entry's name")
    p.add_argument("--github-output", action="store_true", help="(the only output format)")
    p.set_defaults(run=_cmd_dispatch_plan)

    a = sub.add_parser("attestation", help="write one key attestation per requested key")
    a.add_argument("--request", required=True, help="the request file the plan job checked")
    a.add_argument("--artifacts", required=True, help="the downloaded verdict/junit/collect dirs")
    a.add_argument("--repo", required=True, help="the tooling checkout, with C fetched into it")
    a.add_argument("--commit", required=True, help="the candidate commit C")
    a.add_argument("--corr", required=True)
    a.add_argument("--backend", required=True, help="the routing entry's name (a dispatch input)")
    a.add_argument("--wrapper", help="the wrapper commit W, when the run had one")
    a.add_argument("--out", required=True, help="directory for attestation-<key>.json")
    a.add_argument(
        "--not-applicable-keys",
        default="",
        help="the validator's keys run unfenced (comma or space separated): capped not-applicable",
    )
    a.set_defaults(run=_cmd_attestation)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = _parser().parse_args(list(argv) if argv is not None else None)
    try:
        return args.run(args)
    except ValueError as exc:  # DispatchPlanError, RemoteRequestError, ValidatorDigestError, ...
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
