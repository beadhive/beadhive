#!/usr/bin/env python3
"""The seed workflow's helper (bh-17yfzl; trust ADR Amendment LC, LC.1).  Standard library only.

``.github/workflows/validate-seed.yml`` builds the rust key's compile cache from ``main``'s own
tree, saves it by the legs' exact key and has a separate job sign a manifest of it.  This script
holds the parts of the build job that are too long or too fragile for workflow YAML.  The
signing job never runs it: that job checks out nothing.

``guard [--event-path FILE] [--checkout DIR ...] [--github-output FILE]``
    Refuses (exit 1, one ``::error`` line per reason) unless the run is a seed: event
    ``workflow_dispatch``, ``GITHUB_REF`` and the event's ``ref`` exactly ``refs/heads/main``,
    the repository's default branch ``main``, NO dispatch input at all (a seed never names a
    candidate), ``GITHUB_SHA`` equal to ``GITHUB_WORKFLOW_SHA`` (the tree built is the
    workflow's own commit) and ``GITHUB_WORKFLOW_REF`` exactly
    ``<repository>/.github/workflows/validate-seed.yml@refs/heads/main``.  Every ``--checkout``
    must have ``GITHUB_SHA`` checked out.  The event file defaults to ``GITHUB_EVENT_PATH``.
    On success appends ``sha=`` and, with a checkout, ``tree=``.  This is the guard script; the
    workflow also guards every job with an ``if:`` on the ref and the event.

``leg-of --key K --legs-spec SPEC --leaf L [--github-output FILE]``
    The leg of ``validate-dispatch.yml`` that runs leaf ``L`` of ``attest-K``: the leaves are the
    recipe's dry run (``just --dry-run``, run in the working directory), assigned by the leg
    rule of ``validate_runner.py`` (leaf ``j`` in leg ``j % N + 1``), and ``N`` is K's count in
    ``SPEC`` (``LEG_KEYS``, e.g. ``rust:5``).  Appends ``leg=`` and ``legs=``.

``leg-ran --leg-json FILE --leaf L``
    Exit 0 only when the leg document says the leg exited 0 and ran ``L``: a red or empty build
    is never seeded.

``cache-entries --listing FILE --key K --ref R [--github-output FILE]``
    Counts the entries of a ``GET /repos/{owner}/{repo}/actions/caches`` listing whose key is
    exactly K and whose ref is exactly R (the API's ``key`` filter is a prefix match).  An
    incomplete or malformed listing is refused (exit 2).  Appends ``count=``.

``manifest --cache-key K --content-digest D --tree T --toolchain-digest X --lock-digest Y
--out FILE [--github-output FILE]``
    Writes the seed manifest ``{cache_key, content_digest, tree, toolchain_digest,
    lock_digest}`` (LC.1) as canonical JSON (sorted keys, no whitespace, no trailing newline),
    so ``manifest_sha256``, the sha256 of the file, is the sha256 of the canonical form.
    Refuses a field of the wrong shape, and a cache key whose digests are not the manifest's.
    Appends ``manifest_sha256=``.

Exit 2 is a usage error or a refusal that is not the guard's.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

#: The seed workflow's repo-relative path: the only workflow whose runs may produce a seed.
SEED_WORKFLOW = ".github/workflows/validate-seed.yml"
SEED_REF = "refs/heads/main"
SEED_BRANCH = "main"
SEED_EVENT = "workflow_dispatch"
#: The seed attestation's own predicate type (LC.1), never the verdicts' SLSA provenance.
SEED_PREDICATE_TYPE = "https://beadhive.ai/attestation/validation-seed/v1"
#: The manifest's fields (LC.1), in canonical (sorted) order.
MANIFEST_FIELDS = ("cache_key", "content_digest", "lock_digest", "toolchain_digest", "tree")

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_OBJECT_ID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
#: ``validate_runner.compile_cache_key``'s shape; the two digests are checked against the
#: manifest's own fields separately.
_CACHE_KEY = re.compile(
    r"^bh-validate-[a-z0-9._-]+-leg-[0-9]+-of-[0-9]+-[a-z0-9]+-[a-z0-9]+"
    r"-toolchain-(?P<toolchain>[0-9a-f]{24})-lock-(?P<lock>[0-9a-f]{24})$"
)
_LEG_SPEC = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*):([0-9]+)$")


class SeedError(Exception):
    """The request cannot be carried out (exit 2)."""


def _runner():
    """``validate_runner.py`` beside this script (loaded by path: ``python3 -I`` drops the
    script's directory from ``sys.path``)."""
    path = Path(__file__).resolve().with_name("validate_runner.py")
    spec = importlib.util.spec_from_file_location("validate_runner", path)
    if spec is None or spec.loader is None:
        raise SeedError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _emit(github_output: str | None, **values: object) -> None:
    text = "".join(f"{name}={value}\n" for name, value in values.items())
    sys.stdout.write(text)
    if github_output:
        with open(github_output, "a", encoding="utf-8") as handle:  # noqa: PTH123
            handle.write(text)


# ---- guard -----------------------------------------------------------------------------------


def guard_problems(env: Mapping[str, str], event: object) -> list[str]:
    """Every reason this run may not produce a seed; empty means it may (LC.1)."""
    problems: list[str] = []
    name = env.get("GITHUB_EVENT_NAME", "")
    if name != SEED_EVENT:
        problems.append(f"event is {name or '(unset)'!r}, not {SEED_EVENT}")
    ref = env.get("GITHUB_REF", "")
    if ref != SEED_REF:
        problems.append(f"ref is {ref or '(unset)'!r}, not {SEED_REF}")
    if not isinstance(event, dict):
        problems.append("the event payload is missing or not an object")
        event = {}
    if event.get("ref") != SEED_REF:
        problems.append(f"the event's ref is {event.get('ref')!r}, not {SEED_REF}")
    repository = event.get("repository")
    default = repository.get("default_branch") if isinstance(repository, dict) else None
    if default != SEED_BRANCH:
        problems.append(f"the repository's default branch is {default!r}, not {SEED_BRANCH}")
    inputs = event.get("inputs")
    if inputs not in (None, {}):
        named = sorted(inputs) if isinstance(inputs, dict) else [type(inputs).__name__]
        problems.append(f"the dispatch carries inputs {named}: a seed never takes a candidate")
    sha = env.get("GITHUB_SHA", "")
    if not _OBJECT_ID.match(sha):
        problems.append("GITHUB_SHA is not a commit id")
    elif env.get("GITHUB_WORKFLOW_SHA", "") != sha:
        problems.append("GITHUB_SHA is not the workflow's own commit (GITHUB_WORKFLOW_SHA)")
    repo = env.get("GITHUB_REPOSITORY", "")
    expected = f"{repo}/{SEED_WORKFLOW}@{SEED_REF}"
    workflow_ref = env.get("GITHUB_WORKFLOW_REF", "")
    if not repo or workflow_ref != expected:
        problems.append(f"the workflow is {workflow_ref or '(unset)'!r}, not {expected!r}")
    return problems


def _read_json(path: str | None) -> object:
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _git(checkout: str, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", "-C", checkout, *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def cmd_guard(args: argparse.Namespace) -> int:
    env = os.environ
    problems = guard_problems(env, _read_json(args.event_path or env.get("GITHUB_EVENT_PATH")))
    sha = env.get("GITHUB_SHA", "")
    trees = set()
    for checkout in args.checkout:
        if _git(checkout, "rev-parse", "HEAD") != sha:
            problems.append(f"{checkout} does not have GITHUB_SHA checked out")
        trees.add(_git(checkout, "rev-parse", "HEAD^{tree}"))
    if len(trees) > 1 or "" in trees:
        problems.append("the checkouts do not resolve to one tree")
    if problems:
        for problem in problems:
            sys.stdout.write(f"::error title=seed refused::{problem}\n")
        return 1
    values = {"sha": sha}
    if trees:
        values["tree"] = trees.pop()
    _emit(args.github_output, **values)
    return 0


# ---- the leg a leaf runs in -----------------------------------------------------------------


def legs_of(spec: str, key: str) -> int:
    """K's leg count in a ``LEG_KEYS`` list (``rust:5 other:3``)."""
    for part in re.split(r"[\s,]+", spec.strip()):
        match = _LEG_SPEC.match(part)
        if match and match.group(1) == key:
            legs = int(match.group(2))
            if legs < 2:
                raise SeedError(f"{key} has {legs} legs; a leg-split key has 2 or more")
            return legs
    raise SeedError(f"{key} is not a leg-split key in {spec!r}")


def leg_of(key: str, legs: int, leaf: str, dry_run: Callable[[str], str]) -> int:
    runner = _runner()
    leaves = runner.recipe_leaves(dry_run(f"attest-{key}"))
    for leg in range(1, legs + 1):
        if leaf in runner.assign_leaves(leaves, leg, legs):
            return leg
    raise SeedError(f"attest-{key} has no leaf {leaf!r} (its leaves: {leaves})")


def cmd_leg_of(args: argparse.Namespace) -> int:
    runner = _runner()
    legs = legs_of(args.legs_spec, args.key)

    def dry_run(recipe: str) -> str:
        try:
            return runner.just_dry_run(recipe, runner.key_environment(os.environ))
        except runner.RunnerError as exc:
            raise SeedError(str(exc)) from exc

    leg = leg_of(args.key, legs, args.leaf, dry_run)
    _emit(args.github_output, leg=leg, legs=legs)
    return 0


def leg_ran(document: object, leaf: str) -> bool:
    return (
        isinstance(document, dict)
        and document.get("rc") == 0
        and isinstance(document.get("ran"), list)
        and leaf in document["ran"]
    )


def cmd_leg_ran(args: argparse.Namespace) -> int:
    document = _read_json(args.leg_json)
    if leg_ran(document, args.leaf):
        return 0
    sys.stdout.write(f"::error title=no seed::the leg did not run {args.leaf} green\n")
    return 1


# ---- the cache listing ----------------------------------------------------------------------


def cache_entries(listing: object, *, key: str, ref: str) -> int:
    """Entries with exactly ``key`` and ``ref``; SeedError on an incomplete or odd listing."""
    if not isinstance(listing, dict):
        raise SeedError("the cache listing is not an object")
    entries = listing.get("actions_caches")
    total = listing.get("total_count")
    if not isinstance(entries, list) or not isinstance(total, int) or isinstance(total, bool):
        raise SeedError("the cache listing has no actions_caches list or total_count")
    if total != len(entries):
        raise SeedError(f"the cache listing is incomplete ({len(entries)} of {total})")
    count = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise SeedError("a cache listing entry is not an object")
        if entry.get("key") == key and entry.get("ref") == ref:
            count += 1
    return count


def cmd_cache_entries(args: argparse.Namespace) -> int:
    listing = _read_json(args.listing)
    count = cache_entries(listing, key=args.key, ref=args.ref)
    _emit(args.github_output, count=count)
    return 0


# ---- the manifest ---------------------------------------------------------------------------


def manifest_problems(document: object) -> list[str]:
    """Why ``document`` is not a seed manifest (LC.1); empty means it is one."""
    if not isinstance(document, dict):
        return ["the manifest is not an object"]
    problems = []
    if tuple(sorted(document)) != MANIFEST_FIELDS:
        fields = sorted(document)
        problems.append(f"the manifest's fields are {fields}, not {list(MANIFEST_FIELDS)}")
    for field in ("content_digest", "toolchain_digest", "lock_digest"):
        value = document.get(field)
        if not isinstance(value, str) or not _HEX64.match(value):
            problems.append(f"{field} is not 64 lowercase hex")
    tree = document.get("tree")
    if not isinstance(tree, str) or not _OBJECT_ID.match(tree):
        problems.append("tree is not a git object id")
    cache_key = document.get("cache_key")
    match = _CACHE_KEY.match(cache_key) if isinstance(cache_key, str) else None
    if match is None:
        problems.append("cache_key is not a compile cache key")
    else:
        for field, part in (("toolchain_digest", "toolchain"), ("lock_digest", "lock")):
            value = document.get(field)
            if isinstance(value, str) and value[:24] != match.group(part):
                problems.append(f"cache_key's {part} part is not {field}'s first 24 hex")
    return problems


def canonical(document: Mapping[str, str]) -> bytes:
    """The manifest's one byte form: sorted keys, no whitespace, ASCII, no trailing newline."""
    return json.dumps(dict(document), sort_keys=True, separators=(",", ":")).encode("ascii")


def seed_manifest(
    *, cache_key: str, content_digest: str, tree: str, toolchain_digest: str, lock_digest: str
) -> dict[str, str]:
    document = {
        "cache_key": cache_key,
        "content_digest": content_digest,
        "tree": tree,
        "toolchain_digest": toolchain_digest,
        "lock_digest": lock_digest,
    }
    problems = manifest_problems(document)
    if problems:
        raise SeedError("; ".join(problems))
    return document


def cmd_manifest(args: argparse.Namespace) -> int:
    document = seed_manifest(
        cache_key=args.cache_key,
        content_digest=args.content_digest,
        tree=args.tree,
        toolchain_digest=args.toolchain_digest,
        lock_digest=args.lock_digest,
    )
    data = canonical(document)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    _emit(args.github_output, manifest_sha256=hashlib.sha256(data).hexdigest())
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="validate_seed.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="subcommand", required=True)

    guard = sub.add_parser("guard", help="refuse unless this run may produce a seed")
    guard.add_argument("--event-path", help="the event payload (default: GITHUB_EVENT_PATH)")
    guard.add_argument("--checkout", action="append", default=[], help="must have GITHUB_SHA")
    guard.add_argument("--github-output")
    guard.set_defaults(run=cmd_guard)

    leg = sub.add_parser("leg-of", help="the leg that runs one leaf of a leg-split key")
    leg.add_argument("--key", required=True)
    leg.add_argument("--legs-spec", required=True, help="LEG_KEYS, e.g. rust:5")
    leg.add_argument("--leaf", required=True)
    leg.add_argument("--github-output")
    leg.set_defaults(run=cmd_leg_of)

    ran = sub.add_parser("leg-ran", help="the leg exited 0 and ran the leaf")
    ran.add_argument("--leg-json", required=True)
    ran.add_argument("--leaf", required=True)
    ran.set_defaults(run=cmd_leg_ran)

    entries = sub.add_parser("cache-entries", help="count a listing's entries with one exact key")
    entries.add_argument("--listing", required=True)
    entries.add_argument("--key", required=True)
    entries.add_argument("--ref", required=True)
    entries.add_argument("--github-output")
    entries.set_defaults(run=cmd_cache_entries)

    man = sub.add_parser("manifest", help="write the canonical seed manifest")
    man.add_argument("--cache-key", required=True)
    man.add_argument("--content-digest", required=True)
    man.add_argument("--tree", required=True)
    man.add_argument("--toolchain-digest", required=True)
    man.add_argument("--lock-digest", required=True)
    man.add_argument("--out", required=True)
    man.add_argument("--github-output")
    man.set_defaults(run=cmd_manifest)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.run(args)
    except SeedError as exc:
        sys.stderr.write(f"validate_seed: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
