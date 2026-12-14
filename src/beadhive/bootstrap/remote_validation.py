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
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from ..modules.work.domain import advisory_verdict, remote_attestation
from ..modules.work.domain import remote_validation as contract

__all__ = ["build_verdict", "main"]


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


def _cmd_plan(args: argparse.Namespace) -> int:
    planned = contract.plan(contract.load_request(args.request))
    if args.github_output:
        sys.stdout.write(contract.github_output(planned))
    else:
        import json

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
    sys.stdout.write(f"{target}\n")
    return 0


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
