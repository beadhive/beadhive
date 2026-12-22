#!/usr/bin/env python3
"""A rust leg's verified seed restore (bh-envkyx; trust ADR Amendment LC, LC.2).  Stdlib only.

``validate-dispatch.yml``'s ``leg`` job runs this from the TOOLING checkout, before the leg runs
any candidate code of its own, and only when the dispatch names a ``seed_identity`` (the
client sends ``work.validation_trust.<entry>.pins.seed_identity`` and the entry's
``trusted_root_sha256`` as the ``seed_identity`` / ``seed_trusted_root_sha256`` inputs; with no
``seed_identity`` the leg is exactly what it was before this script, LC.5).  Two steps bracket
the job's exact-key ``actions/cache/restore``:

``prepare --cache-key K --toolchain-digest X --lock-digest Y --seed-identity S
--trusted-root-sha256 P --repository R [--base DIR] [--home DIR] [--github-output FILE]``
    BEFORE anything is restored.  Answers ``restore=true`` only when every one of these holds,
    and otherwise ``restore=false`` with a ``reason=`` (a cold run, ``none``; never red):

    1. ``S`` is exactly ``https://github.com/R/.github/workflows/validate-seed.yml@refs/heads/
       main``, the one workflow LC.1 lets produce a seed (one ``@refs/heads/``, on ``main``);
    2. the trusted root ``gh attestation trusted-root`` prints has sha256 ``P`` (the pinned
       root; another root, or none, is no verification);
    3. ``gh attestation verify`` of a file holding the cache key's bytes -- the seed's KEY
       subject, ``sha256(K)`` -- under that root, ``--cert-identity S``, ``--source-ref
       refs/heads/main``, the seed predicate type and ``--deny-self-hosted-runners`` verifies,
       and at least one verified attestation (:func:`seed_problems`) has exactly the two seed
       subjects (both named ``K``: ``sha256(K)`` and the manifest's content digest), a valid
       canonical LC.1 manifest whose ``cache_key`` is ``K`` and whose digests are this leg's
       ``X`` and ``Y``, and a certificate naming ``S``, ``refs/heads/main``, a
       ``workflow_dispatch`` trigger and a GitHub-hosted runner;
    4. the default branch's cache scope holds exactly ONE entry with key ``K``, created within
       :data:`ENTRY_WINDOW` before that attestation's transparency-log time (:func:`bind_entry`):
       the entry the seed run itself saved.  An entry planted under the key by anyone else --
       before ``cache-mode: read``, or after the seed's entry was evicted -- is never even
       downloaded, because ``actions/cache`` extracts with ``tar -P`` and an untrusted archive
       could write outside the cache paths.

    On ``restore=true`` it wipes the four cache paths (so the restore lays down exactly the
    seed) and appends ``content_digest=`` and ``manifest_sha256=`` of the chosen seed.

``settle --planned B --outcome O --hit H [--matched-key M] --cache-key K --content-digest D
--manifest-sha256 M2 [--base DIR] [--home DIR] [--github-output FILE]``
    STRAIGHT AFTER the restore, before anything writes under the cache paths.  ``restore-
    verified`` only when the restore was planned, succeeded with an exact hit of ``K`` and the
    content digest of the four paths, recomputed with ``validate_runner.content_digest`` (the
    seed's own rule), equals ``D``; it appends ``mode=restore-verified``, ``cache_entry=K=M2``
    and ``manifest_sha256=M2``.  Anything else -- no restore, a miss, a failed or partial
    extraction (which can leave files and still report success), a digest mismatch -- WIPES the
    four paths and appends ``mode=none`` and an empty ``cache_entry=``: the leg runs cold.

Every failure is a cold run, never a red leg (spike bh-64mw8a, Recommendation 6): both commands
exit 0 whenever they could decide, and the workflow treats a crash as ``restore=false`` /
``mode=none`` after wiping the paths itself.  Nothing here prints a credential or the
environment; ``gh`` reads ``GH_TOKEN`` from the step's environment by name.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

#: The seed workflow's repo-relative path, ref and event (LC.1; ``validate_seed.py``).
SEED_WORKFLOW = ".github/workflows/validate-seed.yml"
SEED_REF = "refs/heads/main"
SEED_TRIGGER = "workflow_dispatch"
OIDC_ISSUER = "https://token.actions.githubusercontent.com"
GITHUB_HOSTED = "github-hosted"
#: How long before its signature a seed's cache entry may have been created: the seed's build
#: job saves, then the signing job runs once every build leg is done (90-minute job limit).
ENTRY_WINDOW = dt.timedelta(hours=6)
#: How far after the signature an entry's creation time may read (clock skew between services).
ENTRY_SKEW = dt.timedelta(minutes=10)
#: The cache listing's page size; a key has at most a handful of entries.
LISTING_PAGE = 100

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_REPOSITORY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+$")
_FRACTION = re.compile(r"(\.\d{1,6})\d*")

#: ``argv -> (returncode, stdout bytes, stderr text)``: how ``gh`` is run (injected in tests).
GhRunner = Callable[[Sequence[str]], tuple[int, bytes, str]]


class SeedRefused(Exception):
    """This seed may not be restored (a cold run, ``none``); the message is the reason."""


def _load(name: str):
    """A script beside this one, loaded by path (``python3 -I`` drops the script's directory)."""
    path = Path(__file__).resolve().with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"bh_leg_seed_{name}", path)
    if spec is None or spec.loader is None:
        raise SeedRefused(f"cannot load {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


runner = _load("validate_runner")
seed = _load("validate_seed")

#: The four cache paths, in the seed's order (``validate_runner.COMPILE_CACHE_PATHS``).
CACHE_PATHS: tuple[str, ...] = tuple(runner.COMPILE_CACHE_PATHS)


def _emit(github_output: str | None, **values: object) -> None:
    text = "".join(f"{name}={value}\n" for name, value in values.items())
    sys.stdout.write(text)
    if github_output:
        with open(github_output, "a", encoding="utf-8") as handle:  # noqa: PTH123
            handle.write(text)


def _one_line(text: str, limit: int = 300) -> str:
    return " ".join(text.split())[:limit]


def parse_time(value: object) -> dt.datetime:
    """An RFC 3339 time as GitHub and Sigstore write it (``Z`` or an offset, up to nine
    fractional digits); SeedRefused when it is not one."""
    if not isinstance(value, str) or not value:
        raise SeedRefused("a time is missing")
    text = _FRACTION.sub(lambda m: m.group(1), value.strip())
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        raise SeedRefused(f"not an RFC 3339 time: {value[:40]!r}") from None
    if parsed.tzinfo is None:
        raise SeedRefused(f"a time without a zone: {value[:40]!r}")
    return parsed


# ---- the cache paths --------------------------------------------------------------------------


def cache_roots(base: Path, home: Path) -> list[Path]:
    """The four cache paths as directories on this runner (``~`` is ``home``)."""
    return [runner._content_root(path, base, home) for path in CACHE_PATHS]


def wipe(base: Path, home: Path) -> list[str]:
    """Delete the four cache paths (a symlink is unlinked, never followed); the paths removed."""
    removed = []
    for path, root in zip(CACHE_PATHS, cache_roots(base, home), strict=True):
        if root.is_symlink() or root.is_file():
            root.unlink()
            removed.append(path)
        elif root.exists():
            shutil.rmtree(root)
            removed.append(path)
    return removed


# ---- 1. the identity ------------------------------------------------------------------------


def expected_identity(repository: str) -> str:
    """The seed workflow's certificate identity in ``repository`` (LC.1)."""
    return f"https://github.com/{repository}/{SEED_WORKFLOW}@{SEED_REF}"


def identity_problems(identity: str, repository: str) -> list[str]:
    if not _REPOSITORY.match(repository or ""):
        return ["the repository is not owner/name"]
    if not identity:
        return ["no seed_identity is configured"]
    problems = []
    if identity.count("@refs/heads/") != 1 or not identity.endswith(f"@{SEED_REF}"):
        problems.append("seed_identity must name exactly one ref, refs/heads/main")
    if identity != expected_identity(repository):
        problems.append(f"seed_identity is not this repository's {SEED_WORKFLOW} on main")
    return problems


# ---- 2. the trusted root ----------------------------------------------------------------------


def trusted_root(gh: GhRunner, pin: str) -> bytes:
    """``gh attestation trusted-root``'s bytes, refused unless their sha256 is ``pin``."""
    if not _HEX64.match(pin or ""):
        raise SeedRefused("seed_trusted_root_sha256 is not 64 lowercase hex")
    rc, out, err = gh(["attestation", "trusted-root"])
    if rc != 0 or not out:
        raise SeedRefused(f"the trusted root could not be fetched ({rc}): {_one_line(err)}")
    if hashlib.sha256(out).hexdigest() != pin:
        raise SeedRefused("the trusted root is not the pinned one (seed_trusted_root_sha256)")
    return out


# ---- 3. the attestation -------------------------------------------------------------------------


def verify_command(key_file: Path, root_file: Path, *, identity: str, repository: str) -> list:
    return [
        "attestation",
        "verify",
        str(key_file),
        "--repo",
        repository,
        "--cert-identity",
        identity,
        "--cert-oidc-issuer",
        OIDC_ISSUER,
        "--source-ref",
        SEED_REF,
        "--predicate-type",
        seed.SEED_PREDICATE_TYPE,
        "--deny-self-hosted-runners",
        "--custom-trusted-root",
        str(root_file),
        "--format",
        "json",
    ]


@dataclass(frozen=True)
class Seed:
    """One verified seed attestation of the leg's key."""

    manifest: dict
    manifest_sha256: str
    signed_at: dt.datetime

    @property
    def content_digest(self) -> str:
        return self.manifest["content_digest"]


def key_digest(cache_key: str) -> str:
    """The seed's key subject digest: sha256 of the cache key's ASCII bytes."""
    return hashlib.sha256(cache_key.encode("ascii")).hexdigest()


def seed_problems(
    item: object,
    *,
    cache_key: str,
    toolchain_digest: str,
    lock_digest: str,
    identity: str,
) -> tuple[list[str], Seed | None]:
    """Why one of ``gh attestation verify``'s results is not this leg's seed (empty: it is).

    ``gh`` already verified the signature, the certificate identity, the source ref, the
    predicate type and the runner; these are checked again here, with the statement's
    subjects and manifest, which ``gh`` leaves to the caller."""
    if not isinstance(item, dict):
        return ["a verification result is not an object"], None
    result = item.get("verificationResult")
    if not isinstance(result, dict):
        return ["a verification result has no verificationResult"], None
    problems: list[str] = []
    signature = result.get("signature")
    certificate = signature.get("certificate") if isinstance(signature, dict) else None
    if not isinstance(certificate, dict):
        return ["a verification result has no certificate"], None
    expected = {
        "subjectAlternativeName": identity,
        "issuer": OIDC_ISSUER,
        "sourceRepositoryRef": SEED_REF,
        "buildTrigger": SEED_TRIGGER,
        "runnerEnvironment": GITHUB_HOSTED,
    }
    for name, value in expected.items():
        if certificate.get(name) != value:
            problems.append(f"the certificate's {name} is not {value!r}")
    statement = result.get("statement")
    if not isinstance(statement, dict):
        return [*problems, "a verification result has no statement"], None
    if statement.get("predicateType") != seed.SEED_PREDICATE_TYPE:
        problems.append("the statement is not a seed attestation")
    manifest = statement.get("predicate")
    found = seed.manifest_problems(manifest)
    if found:
        return [*problems, *(f"the manifest: {p}" for p in found)], None
    for name, value in (
        ("cache_key", cache_key),
        ("toolchain_digest", toolchain_digest),
        ("lock_digest", lock_digest),
    ):
        if manifest[name] != value:
            problems.append(f"the manifest's {name} is not this leg's")
    subjects = statement.get("subject")
    wanted = sorted([(cache_key, key_digest(cache_key)), (cache_key, manifest["content_digest"])])
    named = []
    if isinstance(subjects, list):
        for subject in subjects:
            digest = subject.get("digest") if isinstance(subject, dict) else None
            name = subject.get("name") if isinstance(subject, dict) else None
            if (
                not isinstance(name, str)
                or not isinstance(digest, dict)
                or set(digest) != {"sha256"}
            ):
                named = None
                break
            named.append((name, str(digest["sha256"])))
    if named is None or sorted(named) != wanted:
        problems.append("the statement's subjects are not the key and the content digest")
    stamps = result.get("verifiedTimestamps")
    times = []
    if isinstance(stamps, list):
        for stamp in stamps:
            if isinstance(stamp, dict) and stamp.get("type") == "Tlog":
                try:
                    times.append(parse_time(stamp.get("timestamp")))
                except SeedRefused as exc:
                    problems.append(f"a transparency-log time: {exc}")
    if not times:
        problems.append("no transparency-log time was verified")
    if problems:
        return problems, None
    data = seed.canonical(manifest)
    return [], Seed(dict(manifest), hashlib.sha256(data).hexdigest(), min(times))


def verified_seeds(
    gh: GhRunner,
    work: Path,
    root: bytes,
    *,
    cache_key: str,
    toolchain_digest: str,
    lock_digest: str,
    identity: str,
    repository: str,
) -> list[Seed]:
    """Every verified seed attestation of ``cache_key``; SeedRefused when there is none."""
    key_file = work / "cache-key"
    key_file.write_bytes(cache_key.encode("ascii"))
    root_file = work / "trusted_root.jsonl"
    root_file.write_bytes(root)
    command = verify_command(key_file, root_file, identity=identity, repository=repository)
    rc, out, err = gh(command)
    if rc != 0:
        raise SeedRefused(f"no seed attestation of the key verifies ({rc}): {_one_line(err)}")
    try:
        results = json.loads(out)
    except ValueError:
        raise SeedRefused("gh attestation verify printed no JSON") from None
    if not isinstance(results, list) or not results:
        raise SeedRefused("gh attestation verify verified nothing")
    seeds, reasons = [], []
    for item in results:
        problems, found = seed_problems(
            item,
            cache_key=cache_key,
            toolchain_digest=toolchain_digest,
            lock_digest=lock_digest,
            identity=identity,
        )
        if found is not None:
            seeds.append(found)
        reasons.extend(problems)
    if not seeds:
        raise SeedRefused("no verified attestation is this leg's seed: " + "; ".join(reasons[:3]))
    return seeds


# ---- 4. the cache entry -------------------------------------------------------------------------


def entry_created(listing: object, *, cache_key: str, ref: str = SEED_REF) -> dt.datetime:
    """The creation time of the ONE entry with exactly ``cache_key`` in ``ref``'s scope."""
    if not isinstance(listing, dict):
        raise SeedRefused("the cache listing is not an object")
    entries, total = listing.get("actions_caches"), listing.get("total_count")
    if not isinstance(entries, list) or type(total) is not int:
        raise SeedRefused("the cache listing has no actions_caches list or total_count")
    if total != len(entries):
        raise SeedRefused(f"the cache listing is incomplete ({len(entries)} of {total})")
    mine = [
        entry
        for entry in entries
        if isinstance(entry, dict) and entry.get("key") == cache_key and entry.get("ref") == ref
    ]
    if len(mine) != 1:
        raise SeedRefused(f"{len(mine)} cache entries hold the key in {ref}'s scope, not one")
    return parse_time(mine[0].get("created_at"))


def bind_entry(seeds: Sequence[Seed], created: dt.datetime) -> Seed:
    """The seed whose run saved the entry created at ``created``: the first signature at or
    after it, within :data:`ENTRY_WINDOW` (and :data:`ENTRY_SKEW`)."""
    bound = [s for s in seeds if created - ENTRY_SKEW <= s.signed_at <= created + ENTRY_WINDOW]
    if not bound:
        raise SeedRefused("the cache entry was not saved by a verified seed's run")
    return min(bound, key=lambda s: s.signed_at)


def cache_listing(gh: GhRunner, *, cache_key: str, repository: str) -> object:
    rc, out, err = gh(
        [
            "api",
            "-X",
            "GET",
            f"repos/{repository}/actions/caches",
            "-f",
            f"key={cache_key}",
            "-f",
            f"ref={SEED_REF}",
            "-F",
            f"per_page={LISTING_PAGE}",
        ]
    )
    if rc != 0:
        raise SeedRefused(f"the cache listing is unavailable ({rc}): {_one_line(err)}")
    try:
        return json.loads(out)
    except ValueError:
        raise SeedRefused("the cache listing is not JSON") from None


# ---- prepare / settle ---------------------------------------------------------------------------


def prepare(
    gh: GhRunner,
    work: Path,
    *,
    cache_key: str,
    toolchain_digest: str,
    lock_digest: str,
    identity: str,
    trusted_root_sha256: str,
    repository: str,
) -> Seed:
    """Steps 1-4 of ``prepare`` (module docstring); SeedRefused names the first failure."""
    problems = identity_problems(identity, repository)
    if problems:
        raise SeedRefused("; ".join(problems))
    if not isinstance(cache_key, str) or not cache_key.isascii() or not cache_key:
        raise SeedRefused("no cache key")
    for name, value in (("toolchain_digest", toolchain_digest), ("lock_digest", lock_digest)):
        if not _HEX64.match(value or ""):
            raise SeedRefused(f"the leg's {name} is not 64 lowercase hex")
    root = trusted_root(gh, trusted_root_sha256)
    seeds = verified_seeds(
        gh,
        work,
        root,
        cache_key=cache_key,
        toolchain_digest=toolchain_digest,
        lock_digest=lock_digest,
        identity=identity,
        repository=repository,
    )
    listing = cache_listing(gh, cache_key=cache_key, repository=repository)
    return bind_entry(seeds, entry_created(listing, cache_key=cache_key))


@dataclass(frozen=True)
class Settled:
    mode: str
    reason: str
    cache_entry: str = ""
    manifest_sha256: str = ""


def settle(
    *,
    planned: bool,
    outcome: str,
    hit: str,
    matched_key: str,
    cache_key: str,
    content_digest: str,
    manifest_sha256: str,
    base: Path,
    home: Path,
) -> Settled:
    """The leg's cache mode after the restore (module docstring); wipes on anything but a match."""
    reason = ""
    if not planned:
        reason = "no verified seed: nothing was restored"
    elif outcome != "success":
        reason = f"the restore did not succeed ({outcome or 'no outcome'})"
    elif hit != "true" or matched_key not in ("", cache_key):
        reason = "the restore was not an exact hit of the key"
    elif not (_HEX64.match(content_digest or "") and _HEX64.match(manifest_sha256 or "")):
        reason = "no verified content digest to compare with"
    else:
        try:
            found = runner.content_digest(list(CACHE_PATHS), base=base, home=home).digest
        except (runner.RunnerError, OSError) as exc:
            found, reason = "", f"the restored content cannot be digested: {_one_line(str(exc))}"
        if found and found == content_digest:
            return Settled(
                "restore-verified",
                "the restored content is the signed seed's",
                f"{cache_key}={manifest_sha256}",
                manifest_sha256,
            )
        reason = reason or "the restored content is not the signed seed's (content digest)"
    wipe(base, home)
    return Settled("none", reason)


# ---- the CLI ------------------------------------------------------------------------------------


def run_gh(argv: Sequence[str]) -> tuple[int, bytes, str]:
    """The real ``gh``, with ``GH_TOKEN`` from the environment by name; output captured."""
    try:
        done = subprocess.run(  # noqa: S603
            ["gh", *argv],  # noqa: S607
            capture_output=True,
            check=False,
            timeout=300,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, b"", type(exc).__name__
    return done.returncode, done.stdout, done.stderr.decode("utf-8", "replace")


def cmd_prepare(args: argparse.Namespace, gh: GhRunner = run_gh) -> int:
    base = Path(args.base) if args.base else Path.cwd()
    home = Path(args.home) if args.home else Path.home()
    with tempfile.TemporaryDirectory(prefix="bh-leg-seed-") as work:
        try:
            found = prepare(
                gh,
                Path(work),
                cache_key=args.cache_key,
                toolchain_digest=args.toolchain_digest,
                lock_digest=args.lock_digest,
                identity=args.seed_identity,
                trusted_root_sha256=args.trusted_root_sha256,
                repository=args.repository,
            )
        except SeedRefused as exc:
            sys.stdout.write(f"::notice title=leg cache cold::{_one_line(str(exc))}\n")
            _emit(args.github_output, restore="false", reason=_one_line(str(exc)))
            return 0
    removed = wipe(base, home)
    _emit(
        args.github_output,
        restore="true",
        reason=f"verified seed signed {found.signed_at.isoformat()}; wiped {len(removed)} path(s)",
        content_digest=found.content_digest,
        manifest_sha256=found.manifest_sha256,
    )
    return 0


def cmd_settle(args: argparse.Namespace) -> int:
    base = Path(args.base) if args.base else Path.cwd()
    home = Path(args.home) if args.home else Path.home()
    settled = settle(
        planned=args.planned == "true",
        outcome=args.outcome,
        hit=args.hit,
        matched_key=args.matched_key,
        cache_key=args.cache_key,
        content_digest=args.content_digest,
        manifest_sha256=args.manifest_sha256,
        base=base,
        home=home,
    )
    if settled.mode != "restore-verified":
        sys.stdout.write(f"::notice title=leg cache cold::{settled.reason}\n")
    _emit(
        args.github_output,
        mode=settled.mode,
        reason=settled.reason,
        cache_entry=settled.cache_entry,
        manifest_sha256=settled.manifest_sha256,
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    description = __doc__.split("\n")[0]
    parser = argparse.ArgumentParser(prog="validate_leg_seed.py", description=description)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    pre = sub.add_parser("prepare", help="verify the leg's seed before anything is restored")
    pre.add_argument("--cache-key", required=True)
    pre.add_argument("--toolchain-digest", required=True)
    pre.add_argument("--lock-digest", required=True)
    pre.add_argument("--seed-identity", default="")
    pre.add_argument("--trusted-root-sha256", default="")
    pre.add_argument("--repository", required=True)
    pre.add_argument("--base", help="where candidate/target is (default: cwd)")
    pre.add_argument("--home", help="what ~ is (default: the home directory)")
    pre.add_argument("--github-output")
    pre.set_defaults(run=cmd_prepare)

    st = sub.add_parser("settle", help="the leg's cache mode, straight after the restore")
    st.add_argument("--planned", default="false", help="prepare's restore= output")
    st.add_argument("--outcome", default="", help="the restore step's outcome")
    st.add_argument("--hit", default="", help="the restore step's cache-hit output")
    st.add_argument("--matched-key", default="", help="the restore step's cache-matched-key")
    st.add_argument("--cache-key", required=True)
    st.add_argument("--content-digest", default="")
    st.add_argument("--manifest-sha256", default="")
    st.add_argument("--base", help="where candidate/target is (default: cwd)")
    st.add_argument("--home", help="what ~ is (default: the home directory)")
    st.add_argument("--github-output")
    st.set_defaults(run=cmd_settle)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
