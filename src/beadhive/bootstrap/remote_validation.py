"""Runner and maintainer CLI for the advisory remote-validation contract (bh-ggzzgt.3).

Composes the pure wire contract (:mod:`beadhive.modules.work.domain.remote_validation`) with the
advisory verdict parser the store itself uses (:mod:`beadhive.modules.work.domain.advisory_verdict`,
re-exported by ``beadhive.validation_records``), so a verdict written on the runner is validated
by exactly the code that later ingests it, and with the signed-shape documents
(:mod:`beadhive.modules.work.domain.remote_attestation`).  Nothing here reads config, HQ, a hive
or the environment, and it imports the standard library and those work-domain modules only.
Every ``beadhive`` module it imports is in the validator path set
(``modules.work.domain.validator_digest``; remote-verdict trust ADR section 4).

The workflow (bh-d0q7vs) calls, from the checkout of the validate ref's head commit (the
wrapper W):

``uv run python -m beadhive.bootstrap.remote_validation plan .beadhive/validate-request.json
--github-output >> "$GITHUB_OUTPUT"``
    Validates the request (exit 2 and a named error otherwise) and prints ``matrix=`` (the
    ``strategy.matrix`` JSON: one ``"job": "shard"`` entry per key and shard, then one
    ``"job": "collect"`` entry per key with more than one shard), ``max_parallel=``, ``tree=``,
    ``commit=`` and ``bead=`` lines.

``uv run python -m beadhive.bootstrap.remote_validation verdict --request <file> --key <k>
--index <i> --count <n> --tree "$(git rev-parse 'HEAD^{tree}')" --sha "$(git rev-parse HEAD)"
--repository "$GITHUB_REPOSITORY" --run-id "$GITHUB_RUN_ID" --run-attempt "$GITHUB_RUN_ATTEMPT"
[--job-url <url>] --wall-seconds <s> (--exit-code <rc> | --error)
[--junit-dir <BH_TEST_REPORT_DIR>] [--no-junit] --out <dir>``
    ``--tree`` / ``--sha`` are MEASURED in the key's checkout of the candidate C, never copied
    from the request; when either differs from the request's ``tree`` / ``commit`` the verdict
    records what was measured with outcome ``error`` (a warning goes to stderr).  The verdict's
    ``run_url`` is ``run_url(--repository, --run-id)``, never attempt-qualified.  Writes
    ``<dir>/verdict-<key>-<i>-of-<n>.json`` (upload it as artifact
    ``verdict-<key>-<i>-of-<n>``; upload the ``pytest-*.xml`` reports of ``--junit-dir`` as
    ``junit-<key>-<i>-of-<n>``) and prints its path.  Exit 2 when the verdict would not ingest.

    With ``--v2`` it also writes ``<dir>/verdict-v2-<key>-<i>-of-<n>.json``, the same shard's
    ``remote-verdict-v2`` (bh-fax3mh): ``--producer-backend`` (the routing entry NAME, default
    ``--backend``), ``--producer-type`` (default ``gh-actions``), ``--cmd`` (the key's command,
    default ``just attest-<key>``), ``--fence-proof <file>`` (the validator's proof, see
    :func:`fence_from_proof`), ``--not-applicable-keys <list>`` (the validator's keys run
    unfenced), ``--key-log <file>`` (a log naming ``running UNFENCED`` or
    ``hermetic: DISABLED`` forces ``unfenced``), ``--cache-mode``, ``--cache-entries <file>``
    (``validate_runner.py legs-combine``'s ``cache.json``: its ``entries`` are the shard's when
    its ``mode`` is ``--cache-mode``; a ``restore-verified`` key's verified seed entries, trust
    ADR Amendment LC) and the runner identity from
    the ``RUNNER_*`` / ``ImageOS`` / ``ImageVersion`` environment.  The v1 file is written
    unchanged either way, so a v1 reader keeps working; ship the v2 file in the ``junit-``
    artifact (the backend ignores the extra file) until the signing job reads it.

``uv run python -m beadhive.bootstrap.remote_validation collect --request <file> --key <k>
--count <n> --tree "$(git rev-parse 'HEAD^{tree}')" --sha "$(git rev-parse HEAD)"
--repository "$GITHUB_REPOSITORY" --run-id "$GITHUB_RUN_ID" --run-attempt "$GITHUB_RUN_ATTEMPT"
[--job-url <url>] (--selected <s> [--deselected <d>] | --error) --out <dir>``
    The ``"job": "collect"`` entry's step, after collecting the key's selection once, unsharded
    (pytest ``--collect-only -q``: ``<s>/<total> tests collected (<d> deselected)``).  ``--count``
    must be the key's shard count in the request.  ``--tree`` / ``--sha`` follow the verdict's
    rule: a checkout that is not the request's C gives outcome ``error`` with ``collected`` null
    (a warning goes to stderr); ``--error`` reports a collection that failed.  Writes
    ``<dir>/collect-<key>-of-<n>.json`` (upload it as artifact ``collect-<key>-of-<n>``),
    validated by ``parse_collect``, and prints its path.  Exit 2 when the key is not sharded in
    the request or the document would not parse.

``uv run python -m beadhive.bootstrap.remote_validation schemas docs/schemas [--check]``
    Regenerates (or checks) the five published JSON Schemas: the advisory v1 request, verdict
    and collect documents, and the signed shape's ``remote-verdict-v2`` shard verdict and
    ``remote-attestation-v1`` key attestation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from ..modules.work.domain import advisory_verdict, remote_attestation
from ..modules.work.domain import remote_validation as contract

__all__ = ["build_verdict", "build_verdict_v2", "fence_from_proof", "main", "runner_from_env"]


def build_verdict(
    request: contract.RemoteRequest,
    shard: contract.ArtifactName,
    *,
    tree: str,
    sha: str,
    backend: str,
    run_url: str,
    wall_seconds: float,
    exit_code: int | None,
    run_attempt: int | None = None,
    job_url: str | None = None,
    junit_paths: Sequence[str | Path] = (),
    junit_expected: bool = True,
) -> dict:
    """One shard's verdict with ``junit`` / ``counts`` taken from its reports, validated.

    ``tree`` / ``sha`` are the MEASURED checkout (see ``verdict_document``: a mismatch with the
    request forces outcome ``error``).  Raises ``AdvisoryInputError`` (a ``ValueError``) when
    the verdict or a report would not ingest, and ``ValueError`` when the shard is not in the
    request.
    """
    paths = sorted((Path(path) for path in junit_paths), key=lambda path: path.name)
    if not junit_expected:
        paths = []
    junit = counts = None
    if paths:
        counts = advisory_verdict.summarize_junit(paths)
        junit = [path.name for path in paths]
    verdict = contract.verdict_document(
        request,
        shard,
        tree=tree,
        sha=sha,
        backend=backend,
        run_url=run_url,
        run_attempt=run_attempt,
        job_url=job_url,
        wall_seconds=wall_seconds,
        exit_code=exit_code,
        junit=junit,
        counts=counts,
        junit_expected=junit_expected,
    )
    parsed = advisory_verdict.parse_advisory_verdict(verdict)
    if counts is not None:
        advisory_verdict.cross_check_junit(parsed, paths, counts)
    return verdict


#: A log line that proves the key ran without the fence, whatever the proof says (trust ADR 6a).
UNFENCED_MARKERS = ("running UNFENCED", "hermetic: DISABLED")


def fence_from_proof(proof: object, *, log_text: str = "", not_applicable: bool = False) -> dict:
    """The shard verdict's ``fence`` object, asserted from the four checks, never inferred.

    ``proof`` is the VALIDATOR's per-run proof (bh-08gx1e: written by the runner's own fence
    outside the candidate's reach, never by the candidate's isolation port): ``{"state": ...,
    "mechanism": name | null, "checks": {flag, home_hidden, git_readonly, network_closed}}``
    (each check true, false or null for not run), or ``None`` when no proof exists.  ``fenced``
    needs a named mechanism and all four checks true and the proof's own ``state`` ``fenced``;
    anything weaker (a missing proof included) is ``unfenced``.  ``not_applicable`` is the
    validator's own call for the key (``--not-applicable-keys``): such a key is
    ``not-applicable`` whatever the proof says, and a proof that says ``not-applicable`` for any
    other key is ``unfenced`` (:func:`remote_attestation.fence_for_key`).  A ``log_text`` naming
    an unfenced run forces ``unfenced``.  Malformed proofs are ``unfenced`` too: fail closed, the
    verdict still writes.
    """
    if not_applicable:
        return remote_attestation.fence_for_key({}, not_applicable=True)
    checks = {name: None for name in remote_attestation.FENCE_CHECKS}
    state, mechanism = "unfenced", None
    if isinstance(proof, dict):
        given = proof.get("checks")
        if isinstance(given, dict):
            checks = {
                name: given[name] if isinstance(given.get(name), bool) else None
                for name in remote_attestation.FENCE_CHECKS
            }
        named = proof.get("mechanism")
        mechanism = named if isinstance(named, str) and contract.is_name(named) else None
        if (
            proof.get("state") == "fenced"  # the port's own verdict: any other state fails closed
            and mechanism is not None
            and all(value is True for value in checks.values())
        ):
            state = "fenced"
    if any(marker in log_text for marker in UNFENCED_MARKERS):
        state = "unfenced"
    return {"state": state, "mechanism": mechanism, "checks": checks}


def runner_from_env(env: dict[str, str] | None = None) -> dict:
    """The shard verdict's ``runner`` object from the GitHub runner environment.

    Reads only ``RUNNER_ENVIRONMENT``, ``RUNNER_OS``, ``RUNNER_ARCH``, ``ImageOS`` and
    ``ImageVersion`` (never the rest of the environment); anything unset or not printable text
    is ``unknown``.  ``runner_version`` and ``label`` are not known to the job: null.
    """
    source = os.environ if env is None else env

    def text(name: str) -> str:
        value = source.get(name, "")
        return value if 1 <= len(value) <= 256 and value.isprintable() else "unknown"

    return {
        "environment": text("RUNNER_ENVIRONMENT"),
        "os": text("RUNNER_OS"),
        "arch": text("RUNNER_ARCH"),
        "image": {"name": text("ImageOS"), "version": text("ImageVersion"), "digest": None},
        "runner_version": None,
        "label": None,
    }


def build_verdict_v2(
    verdict: dict,
    *,
    producer_backend: str,
    producer_type: str,
    cmd: str,
    fence: dict,
    runner: dict,
    cache_mode: str = "none",
    cache_entries: Sequence[Mapping] = (),
    junit_paths: Sequence[str | Path] = (),
    result_protocol: dict | None = None,
) -> dict:
    """The ``remote-verdict-v2`` of the v1 ``verdict`` :func:`build_verdict` made, validated.

    v1 less ``backend`` (``producer`` replaces it), with ``cmd`` / ``cmd_hash``, the fence proof,
    the runner, the cache state (``cache_entries``: the legs' verified seed entries of a
    ``restore-verified`` key, else empty) and one
    sha256 per JUnit report named in the verdict's ``junit``.  Raises
    ``remote_attestation.RemoteVerdictV2Error`` (a ``ValueError``) when it would not parse.
    """
    by_name = {Path(path).name: Path(path) for path in junit_paths}
    named = verdict.get("junit") or []
    document = {name: value for name, value in verdict.items() if name != "backend"}
    document.update(
        {
            "schema": remote_attestation.VERDICT_V2_SCHEMA_VERSION,
            "producer": {"backend": producer_backend, "type": producer_type},
            "cmd": cmd,
            "cmd_hash": remote_attestation.command_hash(cmd),
            "fence": fence,
            "runner": runner,
            "cache": {"mode": cache_mode, "entries": [dict(e) for e in cache_entries]},
            "junit_sha256": {
                name: hashlib.sha256(by_name[name].read_bytes()).hexdigest() for name in named
            },
            "result_protocol": result_protocol,
        }
    )
    return remote_attestation.parse_remote_verdict_v2(document)


def _cmd_plan(args: argparse.Namespace) -> int:
    planned = contract.plan(contract.load_request(args.request))
    if args.github_output:
        sys.stdout.write(contract.github_output(planned))
    else:
        sys.stdout.write(json.dumps(planned, indent=2, sort_keys=True) + "\n")
    return 0


def _cmd_verdict(args: argparse.Namespace) -> int:
    request = contract.load_request(args.request)
    shard = contract.ArtifactName("verdict", args.key, args.index, args.count)
    reports: list[Path] = []
    if args.junit_dir is not None and Path(args.junit_dir).is_dir():
        reports = sorted(Path(args.junit_dir).glob(contract.JUNIT_REPORT_GLOB))
    for problem in contract.checkout_problems(request, tree=args.tree, sha=args.sha):
        sys.stderr.write(f"warning: {problem}; outcome forced to error\n")
    verdict = build_verdict(
        request,
        shard,
        tree=args.tree,
        sha=args.sha,
        backend=args.backend,
        run_url=contract.run_url(args.repository, args.run_id),
        run_attempt=args.run_attempt,
        job_url=args.job_url,
        wall_seconds=args.wall_seconds,
        exit_code=None if args.error else args.exit_code,
        junit_paths=reports,
        junit_expected=not args.no_junit,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    target = out / shard.verdict_file
    target.write_text(contract.verdict_text(verdict), encoding="utf-8")
    if args.v2:
        _write_verdict_v2(args, verdict, shard, reports, out)
    sys.stdout.write(f"{target}\n")
    return 0


def _cache_entries(path: str | None, mode: str) -> list:
    """The ``entries`` of legs-combine's ``cache.json`` when its ``mode`` is ``mode``; none
    otherwise (a missing or unreadable file, another mode)."""
    if not path or not Path(path).is_file():
        return []
    try:
        cache = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError:
        sys.stderr.write("warning: the cache file is not JSON; no cache entries\n")
        return []
    if not isinstance(cache, dict) or cache.get("mode") != mode:
        return []
    entries = cache.get("entries")
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _read_optional(path: str | None) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace") if path else ""


def _write_verdict_v2(
    args: argparse.Namespace,
    verdict: dict,
    shard: contract.ArtifactName,
    reports: Sequence[Path],
    out: Path,
) -> None:
    proof = None
    if args.fence_proof and Path(args.fence_proof).is_file():
        try:
            proof = json.loads(Path(args.fence_proof).read_text(encoding="utf-8"))
        except ValueError:
            sys.stderr.write("warning: fence proof is not JSON; the shard is unfenced\n")
    key_log = args.key_log if args.key_log and Path(args.key_log).is_file() else None
    document = build_verdict_v2(
        verdict,
        producer_backend=args.producer_backend or args.backend,
        producer_type=args.producer_type,
        cmd=args.cmd or f"just attest-{args.key}",
        fence=fence_from_proof(
            proof,
            log_text=_read_optional(key_log),
            not_applicable=args.key
            in remote_attestation.parse_fence_not_applicable_keys(args.not_applicable_keys),
        ),
        runner=runner_from_env(),
        cache_mode=args.cache_mode,
        cache_entries=_cache_entries(args.cache_entries, args.cache_mode),
        junit_paths=reports if verdict.get("junit") else (),
    )
    (out / f"verdict-v2-{shard.label}.json").write_text(
        remote_attestation.verdict_v2_text(document), encoding="utf-8"
    )


def _cmd_collect(args: argparse.Namespace) -> int:
    request = contract.load_request(args.request)
    collect = contract.ArtifactName("collect", args.key, 0, args.count)
    for problem in contract.checkout_problems(request, tree=args.tree, sha=args.sha):
        sys.stderr.write(f"warning: {problem}; outcome forced to error\n")
    document = contract.collect_document(
        request,
        collect,
        tree=args.tree,
        sha=args.sha,
        backend=args.backend,
        run_url=contract.run_url(args.repository, args.run_id),
        run_attempt=args.run_attempt,
        job_url=args.job_url,
        selected=None if args.error else args.selected,
        deselected=args.deselected,
    )
    contract.parse_collect(document)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    target = out / collect.collect_file
    target.write_text(contract.collect_text(document), encoding="utf-8")
    sys.stdout.write(f"{target}\n")
    return 0


def _cmd_schemas(args: argparse.Namespace) -> int:
    directory = Path(args.directory)
    stale = []
    published = {**contract.published_schemas(), **remote_attestation.published_schemas()}
    for name, text in published.items():
        path = directory / name
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                stale.append(str(path))
        else:
            path.write_text(text, encoding="utf-8")
    if stale:
        sys.stderr.write(f"stale remote-validation schemas: {', '.join(stale)}\n")
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m beadhive.bootstrap.remote_validation",
        description="The advisory remote-validation contract: plan, verdict, collect, schemas.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("plan", help="expand a request file into the job matrix")
    p.add_argument("request", help=f"the request file (normally {contract.REQUEST_PATH})")
    p.add_argument(
        "--github-output",
        action="store_true",
        help="print matrix=/max_parallel=/tree=/commit=/bead= lines for $GITHUB_OUTPUT",
    )
    p.set_defaults(run=_cmd_plan)

    v = sub.add_parser("verdict", help="write one shard's verdict JSON")
    v.add_argument("--request", required=True)
    v.add_argument("--key", required=True)
    v.add_argument("--index", type=int, required=True)
    v.add_argument("--count", type=int, required=True)
    v.add_argument("--backend", default="gh-actions")
    v.add_argument(
        "--tree",
        required=True,
        help="the MEASURED tree of the key's checkout: git rev-parse 'HEAD^{tree}'",
    )
    v.add_argument(
        "--sha", required=True, help="the MEASURED commit of the key's checkout: git rev-parse HEAD"
    )
    v.add_argument("--repository", required=True, help="owner/name: $GITHUB_REPOSITORY")
    v.add_argument("--run-id", type=int, required=True, help="$GITHUB_RUN_ID")
    v.add_argument("--run-attempt", type=int, required=True, help="$GITHUB_RUN_ATTEMPT")
    v.add_argument("--job-url")
    v.add_argument("--wall-seconds", type=float, required=True)
    outcome = v.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--exit-code", type=int, help="the key command's exit code")
    outcome.add_argument("--error", action="store_true", help="the key could not run")
    v.add_argument(
        "--junit-dir",
        help=f"BH_TEST_REPORT_DIR; every {contract.JUNIT_REPORT_GLOB} in it is reported",
    )
    v.add_argument("--no-junit", action="store_true", help="the key runs no pytest")
    v.add_argument("--out", required=True, help="directory to write verdict-<label>.json into")
    v.add_argument("--v2", action="store_true", help="also write verdict-v2-<label>.json")
    v.add_argument("--producer-backend", help="routing entry name for producer.backend")
    v.add_argument(
        "--producer-type", default="gh-actions", choices=remote_attestation.REMOTE_BACKEND_TYPES
    )
    v.add_argument("--cmd", help="the key's command (default: just attest-<key>)")
    v.add_argument("--fence-proof", help="the isolation port's fence proof (JSON file)")
    v.add_argument("--key-log", help="the key's log: scanned for an unfenced run")
    v.add_argument(
        "--not-applicable-keys",
        default="",
        help="the validator's keys run unfenced (comma or space separated): not-applicable",
    )
    v.add_argument("--cache-mode", default="none", choices=remote_attestation.CACHE_MODES)
    v.add_argument("--cache-entries", help="legs-combine's cache.json: the key's cache entries")
    v.set_defaults(run=_cmd_verdict)

    c = sub.add_parser("collect", help="write a sharded key's collect document")
    c.add_argument("--request", required=True)
    c.add_argument("--key", required=True)
    c.add_argument("--count", type=int, required=True, help="the key's shard count")
    c.add_argument("--backend", default="gh-actions")
    c.add_argument(
        "--tree",
        required=True,
        help="the MEASURED tree of the checkout: git rev-parse 'HEAD^{tree}'",
    )
    c.add_argument("--sha", required=True, help="the MEASURED commit: git rev-parse HEAD")
    c.add_argument("--repository", required=True, help="owner/name: $GITHUB_REPOSITORY")
    c.add_argument("--run-id", type=int, required=True, help="$GITHUB_RUN_ID")
    c.add_argument("--run-attempt", type=int, required=True, help="$GITHUB_RUN_ATTEMPT")
    c.add_argument("--job-url")
    counted = c.add_mutually_exclusive_group(required=True)
    counted.add_argument("--selected", type=int, help="tests the key selects (pytest's <s>/...)")
    counted.add_argument("--error", action="store_true", help="the key's collection failed")
    c.add_argument("--deselected", type=int, default=0, help="tests the key deselects")
    c.add_argument("--out", required=True, help="directory to write collect-<key>-of-<n>.json into")
    c.set_defaults(run=_cmd_collect)

    s = sub.add_parser("schemas", help="write (or --check) the published JSON Schemas")
    s.add_argument("directory", help="normally docs/schemas")
    s.add_argument("--check", action="store_true")
    s.set_defaults(run=_cmd_schemas)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = _parser().parse_args(list(argv) if argv is not None else None)
    try:
        return args.run(args)
    except ValueError as exc:  # RemoteRequestError, ArtifactNameError, Advisory/CollectError
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
