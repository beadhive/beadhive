"""The legs' verified seed restore (bh-envkyx; trust ADR Amendment LC, LC.2).

``scripts/validate_leg_seed.py`` decides, from the tooling checkout, whether a rust leg may restore
the seed the seed workflow signed (``prepare``, before anything is restored) and what the leg did
with it (``settle``, straight after the restore).  Every case of the bead's acceptance table is
here, against a fake ``gh`` (no network, no GitHub): a valid seed is ``restore-verified`` with its
manifest's sha256; tampered content, a bad signature, a wrong identity, a key miss and an
unreachable store each wipe the cache paths and run cold with ``none``, never red; with no
``seed_identity`` nothing is attempted.  Planted dummy values only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from scripts import validate_leg_seed as legseed
from scripts import validate_runner as runner
from scripts import validate_seed as seed

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "validate_leg_seed.py"
REPOSITORY = "beadhive/beadhive"
IDENTITY = f"https://github.com/{REPOSITORY}/.github/workflows/validate-seed.yml@refs/heads/main"
TOOLCHAIN = "1" * 64
LOCK = "2" * 64
KEY = f"bh-validate-rust-leg-3-of-5-linux-x64-toolchain-{TOOLCHAIN[:24]}-lock-{LOCK[:24]}"
TREE = "3" * 40
#: A planted trusted root: any bytes do, the pin is their sha256.
ROOT_BYTES = b'{"mediaType":"application/vnd.dev.sigstore.trustedroot+json;version=0.1"}\n'
ROOT_PIN = hashlib.sha256(ROOT_BYTES).hexdigest()
SIGNED = "2026-12-20T10:00:00.123456789Z"
CREATED = "2026-12-20T09:40:00Z"
#: Fixed mtime of the laid-down content (whole seconds are content: cargo reads them).
MTIME = 1_766_000_000
#: A planted credential: it must never reach the output.
TOKEN = "planted-gh-token-0123456789abcdef"


# ---- the content a seed restores ----------------------------------------------------------------


def lay_down(base: Path, home: Path, *, extra: bytes = b"") -> None:
    """The four cache paths as a seed would restore them, byte- and mtime-exact."""
    files = {
        base / "candidate/target/debug/libx.rlib": b"rlib" + extra,
        base / "candidate/target/debug/.fingerprint/x/hash": b"fp",
        home / ".cargo/registry/index/cache/x": b"index",
        home / ".cargo/registry/cache/crate.crate": b"crate",
        home / ".cargo/git/db/repo/HEAD": b"ref",
    }
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (MTIME, MTIME))


def digest_of(base: Path, home: Path) -> str:
    return runner.content_digest(list(legseed.CACHE_PATHS), base=base, home=home).digest


@pytest.fixture
def roots(tmp_path):
    base, home = tmp_path / "ws", tmp_path / "home"
    base.mkdir()
    home.mkdir()
    lay_down(base, home)
    return base, home, digest_of(base, home)


def manifest(content_digest: str, **changes) -> dict:
    document = {
        "cache_key": KEY,
        "content_digest": content_digest,
        "tree": TREE,
        "toolchain_digest": TOOLCHAIN,
        "lock_digest": LOCK,
    }
    return document | changes


def result(
    document: dict,
    *,
    signed: str = SIGNED,
    subjects: list | None = None,
    predicate_type: str = seed.SEED_PREDICATE_TYPE,
    **certificate,
) -> dict:
    """One ``gh attestation verify --format json`` result (sigstore-go's verification result)."""
    if subjects is None:
        subjects = [
            {"name": KEY, "digest": {"sha256": document.get("content_digest")}},
            {"name": KEY, "digest": {"sha256": hashlib.sha256(KEY.encode()).hexdigest()}},
        ]
    cert = {
        "subjectAlternativeName": IDENTITY,
        "issuer": legseed.OIDC_ISSUER,
        "sourceRepositoryRef": "refs/heads/main",
        "buildTrigger": "workflow_dispatch",
        "runnerEnvironment": "github-hosted",
        "sourceRepositoryURI": f"https://github.com/{REPOSITORY}",
    } | certificate
    return {
        "attestation": {"bundle": {"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json"}},
        "verificationResult": {
            "mediaType": "application/vnd.dev.sigstore.verificationresult+json;version=0.1",
            "signature": {"certificate": cert},
            "verifiedTimestamps": [
                {"type": "Tlog", "uri": "https://rekor.sigstore.dev", "timestamp": signed}
            ],
            "statement": {
                "_type": "https://in-toto.io/Statement/v1",
                "subject": subjects,
                "predicateType": predicate_type,
                "predicate": document,
            },
        },
    }


def listing(*entries: dict, total: int | None = None) -> dict:
    return {
        "total_count": len(entries) if total is None else total,
        "actions_caches": list(entries),
    }


def entry(created: str = CREATED, key: str = KEY, ref: str = "refs/heads/main") -> dict:
    return {"id": 7, "key": key, "ref": ref, "created_at": created, "version": "v" * 64}


class FakeGh:
    """``gh`` as the script calls it: the trusted root, the verification, the cache listing."""

    def __init__(self, results=None, *, caches=None, verify_rc=0, root=ROOT_BYTES, root_rc=0):
        self.results = results
        self.caches = caches
        self.verify_rc = verify_rc
        self.root = root
        self.root_rc = root_rc
        self.calls: list[list[str]] = []
        self.key_file_bytes: bytes | None = None
        self.root_file_bytes: bytes | None = None

    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if argv[:2] == ["attestation", "trusted-root"]:
            return self.root_rc, self.root if self.root_rc == 0 else b"", "network is unreachable"
        if argv[:2] == ["attestation", "verify"]:
            self.key_file_bytes = Path(argv[2]).read_bytes()
            root_at = argv.index("--custom-trusted-root") + 1
            self.root_file_bytes = Path(argv[root_at]).read_bytes()
            if self.verify_rc != 0:
                return self.verify_rc, b"", "Error: verifying with issuer: no matching attestations"
            return 0, json.dumps(self.results).encode(), ""
        if argv[:1] == ["api"]:
            if self.caches is None:
                return 1, b"", "HTTP 503: Service Unavailable"
            return 0, json.dumps(self.caches).encode(), ""
        raise AssertionError(argv)

    def named(self, verb: str) -> list[list[str]]:
        return [call for call in self.calls if call[:2] == ["attestation", verb] or call[0] == verb]


def run_prepare(gh, base: Path, home: Path, tmp_path: Path, **changes) -> dict[str, str]:
    """``prepare`` through its CLI handler, as the workflow runs it; its outputs."""
    out = tmp_path / "prepare.out"
    out.write_text("")
    argv = {
        "--cache-key": KEY,
        "--toolchain-digest": TOOLCHAIN,
        "--lock-digest": LOCK,
        "--seed-identity": IDENTITY,
        "--trusted-root-sha256": ROOT_PIN,
        "--repository": REPOSITORY,
        "--base": str(base),
        "--home": str(home),
        "--github-output": str(out),
    } | changes
    args = legseed._parser().parse_args(["prepare", *[x for kv in argv.items() for x in kv]])
    assert legseed.cmd_prepare(args, gh) == 0  # never red
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def run_settle(base: Path, home: Path, tmp_path: Path, **changes) -> dict[str, str]:
    out = tmp_path / "settle.out"
    out.write_text("")
    argv = {
        "--planned": "true",
        "--outcome": "success",
        "--hit": "true",
        "--matched-key": KEY,
        "--cache-key": KEY,
        "--content-digest": "",
        "--manifest-sha256": "",
        "--base": str(base),
        "--home": str(home),
        "--github-output": str(out),
    } | changes
    assert legseed.main(["settle", *[x for kv in argv.items() for x in kv]]) == 0
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def wiped(base: Path, home: Path) -> bool:
    return not any(root.exists() for root in legseed.cache_roots(base, home))


def restore_cold(base, home, tmp_path, prepared) -> dict[str, str]:
    """The workflow after a refused ``prepare``: no restore step, then ``settle``."""
    assert prepared["restore"] == "false"
    return run_settle(base, home, tmp_path, **{"--planned": "false", "--hit": "", "--outcome": ""})


# ---- valid seed, matching key: restore-verified with manifest_sha256 ----------------------------


def test_a_valid_seed_is_restored_and_recorded_restore_verified(roots, tmp_path):
    base, home, digest = roots
    document = manifest(digest)
    gh = FakeGh([result(document)], caches=listing(entry()))
    prepared = run_prepare(gh, base, home, tmp_path)
    assert prepared["restore"] == "true"
    assert prepared["content_digest"] == digest
    manifest_sha256 = hashlib.sha256(seed.canonical(document)).hexdigest()
    assert prepared["manifest_sha256"] == manifest_sha256
    assert wiped(base, home)  # the restore lays down exactly the seed, nothing beside it
    # gh verified the KEY subject under the pinned root, the identity and refs/heads/main.
    (verify,) = gh.named("verify")
    assert gh.key_file_bytes == KEY.encode() and gh.root_file_bytes == ROOT_BYTES
    for flag, value in [
        ("--repo", REPOSITORY),
        ("--cert-identity", IDENTITY),
        ("--cert-oidc-issuer", legseed.OIDC_ISSUER),
        ("--source-ref", "refs/heads/main"),
        ("--predicate-type", seed.SEED_PREDICATE_TYPE),
        ("--format", "json"),
    ]:
        assert verify[verify.index(flag) + 1] == value
    assert "--deny-self-hosted-runners" in verify
    assert "--signer-workflow" not in verify and "--owner" not in verify  # identity whole
    lay_down(base, home)  # the restore
    settled = run_settle(
        base,
        home,
        tmp_path,
        **{"--content-digest": digest, "--manifest-sha256": manifest_sha256},
    )
    assert settled["mode"] == "restore-verified"
    assert settled["manifest_sha256"] == manifest_sha256
    assert settled["cache_entry"] == f"{KEY}={manifest_sha256}"
    assert digest_of(base, home) == digest  # kept for the leg
    # ...and the leg runner records it as the leg's one exact entry.
    assert runner.leg_cache_entries("restore-verified", settled["cache_entry"]) == [
        {"key": KEY, "exact": True, "manifest_sha256": manifest_sha256}
    ]


# ---- tampered content / bad signature / wrong identity: wiped, cold, none ------------------------


def _prepared_seed(base, home, digest, tmp_path):
    gh = FakeGh([result(manifest(digest))], caches=listing(entry()))
    prepared = run_prepare(gh, base, home, tmp_path)
    assert prepared["restore"] == "true"
    return prepared


@pytest.mark.parametrize(
    "tamper",
    ["a byte", "an extra file", "an mtime", "a missing file", "a symlinked root"],
)
def test_tampered_content_is_wiped_and_runs_cold(roots, tmp_path, tamper):
    base, home, digest = roots
    prepared = _prepared_seed(base, home, digest, tmp_path)
    lay_down(base, home, extra=b"!" if tamper == "a byte" else b"")
    elsewhere = tmp_path / "elsewhere"
    if tamper == "an extra file":
        (home / ".cargo/registry/cache/planted.crate").write_bytes(b"planted")
    elif tamper == "an mtime":
        os.utime(base / "candidate/target/debug/libx.rlib", (MTIME + 1, MTIME + 1))
    elif tamper == "a missing file":
        (home / ".cargo/git/db/repo/HEAD").unlink()
    elif tamper == "a symlinked root":
        target = base / "candidate/target"
        elsewhere.mkdir()
        (elsewhere / "keep").write_text("not ours to delete")
        shutil.rmtree(target)
        target.symlink_to(elsewhere)
    settled = run_settle(
        base,
        home,
        tmp_path,
        **{
            "--content-digest": prepared["content_digest"],
            "--manifest-sha256": prepared["manifest_sha256"],
        },
    )
    assert settled["mode"] == "none" and settled["cache_entry"] == ""
    assert wiped(base, home)
    if tamper == "a symlinked root":
        assert (elsewhere / "keep").exists()  # unlinked, never followed


@pytest.mark.parametrize(
    ("gh_changes", "reason"),
    [
        ({"verify_rc": 1}, "no seed attestation of the key verifies"),  # bad signature
        ({"root": b"another root\n"}, "not the pinned one"),  # another trusted root
    ],
)
def test_a_bad_signature_or_root_restores_nothing_and_runs_cold(
    roots, tmp_path, gh_changes, reason
):
    base, home, digest = roots
    gh = FakeGh([result(manifest(digest))], caches=listing(entry()), **gh_changes)
    prepared = run_prepare(gh, base, home, tmp_path)
    assert prepared["restore"] == "false" and reason in prepared["reason"]
    assert not gh.named("api")  # the cache is never even listed
    settled = restore_cold(base, home, tmp_path, prepared)
    assert settled["mode"] == "none" and wiped(base, home)


@pytest.mark.parametrize(
    "identity",
    [
        "https://github.com/other/repo/.github/workflows/validate-seed.yml@refs/heads/main",
        f"https://github.com/{REPOSITORY}/.github/workflows/validate-dispatch.yml@refs/heads/main",
        f"https://github.com/{REPOSITORY}/.github/workflows/validate-seed.yml@refs/heads/feature",
        f"https://github.com/{REPOSITORY}/.github/workflows/validate-seed.yml@refs/heads/x@refs/heads/main",
    ],
)
def test_a_wrong_seed_identity_is_refused_before_gh_runs(roots, tmp_path, identity):
    base, home, digest = roots
    gh = FakeGh([result(manifest(digest))], caches=listing(entry()))
    prepared = run_prepare(gh, base, home, tmp_path, **{"--seed-identity": identity})
    assert prepared["restore"] == "false" and "seed_identity" in prepared["reason"]
    assert gh.calls == []


@pytest.mark.parametrize(
    ("changes", "detail"),
    [
        (
            {"subjectAlternativeName": IDENTITY.replace("validate-seed", "validate-dispatch")},
            "subjectAlternativeName",
        ),
        ({"sourceRepositoryRef": "refs/heads/feature"}, "sourceRepositoryRef"),
        ({"runnerEnvironment": "self-hosted"}, "runnerEnvironment"),
        ({"buildTrigger": "push"}, "buildTrigger"),
        ({"issuer": "https://example.invalid"}, "issuer"),
    ],
)
def test_a_result_with_the_wrong_identity_is_refused_even_after_gh(
    roots, tmp_path, changes, detail
):
    """``gh`` checks the identity; the script checks it again, whatever ``gh`` let through."""
    base, home, digest = roots
    gh = FakeGh([result(manifest(digest), **changes)], caches=listing(entry()))
    prepared = run_prepare(gh, base, home, tmp_path)
    assert prepared["restore"] == "false" and detail in prepared["reason"]


@pytest.mark.parametrize(
    ("make", "detail"),
    [
        (lambda d: result(manifest(d), predicate_type="https://slsa.dev/provenance/v1"), "seed"),
        (lambda d: result(manifest(d), subjects=[]), "subjects"),
        (  # the content subject only: no key subject
            lambda d: result(manifest(d), subjects=[{"name": KEY, "digest": {"sha256": d}}]),
            "subjects",
        ),
        (  # a third subject
            lambda d: result(
                manifest(d),
                subjects=[
                    {"name": KEY, "digest": {"sha256": d}},
                    {"name": KEY, "digest": {"sha256": hashlib.sha256(KEY.encode()).hexdigest()}},
                    {"name": "other", "digest": {"sha256": "f" * 64}},
                ],
            ),
            "subjects",
        ),
        (lambda d: result(manifest(d, tree="not a tree")), "manifest"),
        (lambda d: result(manifest(d) | {"extra": "x"}), "manifest"),
        (lambda d: result(manifest(d), signed="yesterday"), "time"),
    ],
)
def test_a_result_that_is_not_this_legs_seed_is_refused(roots, tmp_path, make, detail):
    base, home, digest = roots
    gh = FakeGh([make(digest)], caches=listing(entry()))
    prepared = run_prepare(gh, base, home, tmp_path)
    assert prepared["restore"] == "false" and detail in prepared["reason"], prepared["reason"]


# ---- key miss (Cargo.lock or toolchain differ): cold, none ---------------------------------------


@pytest.mark.parametrize(
    ("gh_changes", "reason"),
    [
        ({"verify_rc": 1}, "no seed attestation of the key verifies"),  # no seed of this key
        ({"results": []}, "verified nothing"),
        ({"caches": listing()}, "0 cache entries"),  # signed once, the entry since evicted
        ({"caches": listing(entry(key=KEY + "-other"))}, "0 cache entries"),
        ({"caches": listing(entry(ref="refs/heads/bh/validate/x"))}, "0 cache entries"),
    ],
)
def test_a_key_miss_restores_nothing_and_runs_cold(roots, tmp_path, gh_changes, reason):
    base, home, digest = roots
    changes = {"results": [result(manifest(digest))], "caches": listing(entry())} | gh_changes
    results = changes.pop("results")
    prepared = run_prepare(FakeGh(results, **changes), base, home, tmp_path)
    assert prepared["restore"] == "false" and reason in prepared["reason"], prepared["reason"]
    assert restore_cold(base, home, tmp_path, prepared)["mode"] == "none"


@pytest.mark.parametrize("field", ["lock_digest", "toolchain_digest"])
def test_a_seed_of_another_lockfile_or_toolchain_is_not_this_legs(roots, tmp_path, field):
    """The leg's own digests (``cache-key``) must be the manifest's, whole."""
    base, home, digest = roots
    other = {field: "9" * 64}
    prepared = run_prepare(
        FakeGh([result(manifest(digest))], caches=listing(entry())),
        base,
        home,
        tmp_path,
        **{f"--{field.replace('_', '-')}": other[field]},
    )
    assert prepared["restore"] == "false" and field in prepared["reason"]


def test_a_restore_that_missed_runs_cold(roots, tmp_path):
    """Prepared, but the restore missed (evicted between the listing and the restore)."""
    base, home, digest = roots
    prepared = _prepared_seed(base, home, digest, tmp_path)
    settled = run_settle(
        base,
        home,
        tmp_path,
        **{
            "--hit": "",
            "--matched-key": "",
            "--content-digest": prepared["content_digest"],
            "--manifest-sha256": prepared["manifest_sha256"],
        },
    )
    assert settled["mode"] == "none" and wiped(base, home)


# ---- store unreachable: cold, none, never red ---------------------------------------------------


@pytest.mark.parametrize(
    ("gh_changes", "reason"),
    [
        ({"root_rc": 1}, "trusted root could not be fetched"),
        ({"caches": None}, "cache listing is unavailable"),
        ({"caches": listing(entry(), total=2)}, "incomplete"),
        ({"caches": {"message": "Bad credentials"}}, "no actions_caches"),
    ],
)
def test_an_unreachable_store_restores_nothing_and_runs_cold(roots, tmp_path, gh_changes, reason):
    base, home, digest = roots
    changes = {"caches": listing(entry())} | gh_changes
    prepared = run_prepare(FakeGh([result(manifest(digest))], **changes), base, home, tmp_path)
    assert prepared["restore"] == "false" and reason in prepared["reason"], prepared["reason"]
    assert restore_cold(base, home, tmp_path, prepared)["mode"] == "none"


@pytest.mark.parametrize(
    ("outcome", "hit"),
    [
        ("failure", ""),  # the restore action failed outright (continue-on-error)
        ("success", ""),  # the service answered HTTP 200 ok:false: the action reports a miss
        ("success", "false"),
    ],
)
def test_a_failed_or_partial_restore_is_wiped_and_runs_cold(roots, tmp_path, outcome, hit):
    """A partial extraction can leave files under the paths and still report success: anything
    but an exact, verified hit wipes them before the leg runs."""
    base, home, digest = roots
    prepared = _prepared_seed(base, home, digest, tmp_path)
    lay_down(base, home)  # what a partial extraction left behind
    settled = run_settle(
        base,
        home,
        tmp_path,
        **{
            "--outcome": outcome,
            "--hit": hit,
            "--content-digest": prepared["content_digest"],
            "--manifest-sha256": prepared["manifest_sha256"],
        },
    )
    assert settled["mode"] == "none" and wiped(base, home)


def test_a_hit_of_another_key_is_not_a_verified_restore(roots, tmp_path):
    base, home, digest = roots
    prepared = _prepared_seed(base, home, digest, tmp_path)
    lay_down(base, home)
    settled = run_settle(
        base,
        home,
        tmp_path,
        **{
            "--matched-key": KEY + "-x",
            "--content-digest": prepared["content_digest"],
            "--manifest-sha256": prepared["manifest_sha256"],
        },
    )
    assert settled["mode"] == "none" and wiped(base, home)


# ---- the entry the seed run saved, and no other --------------------------------------------------


@pytest.mark.parametrize(
    ("created", "ok"),
    [
        ("2026-12-20T09:40:00Z", True),  # saved, then signed 20 minutes later
        ("2026-12-20T04:00:01Z", True),  # just inside the window
        ("2026-12-20T03:59:00Z", False),  # planted long before the seed was signed
        ("2026-12-20T10:20:00Z", False),  # planted after the seed's entry was evicted
        ("2026-12-20T10:05:00+00:00", True),  # within the skew
    ],
)
def test_only_the_entry_the_seed_run_saved_is_restored(roots, tmp_path, created, ok):
    """``actions/cache`` extracts with ``tar -P``: an entry nobody's seed run saved is never
    downloaded, so an archive planted under the key cannot write outside the cache paths."""
    base, home, digest = roots
    gh = FakeGh([result(manifest(digest))], caches=listing(entry(created)))
    prepared = run_prepare(gh, base, home, tmp_path)
    assert (prepared["restore"] == "true") is ok, prepared["reason"]
    if not ok:
        assert "not saved by a verified seed" in prepared["reason"]
        assert not wiped(base, home)  # nothing restored, nothing touched yet


def test_two_entries_under_the_key_are_refused(roots, tmp_path):
    base, home, digest = roots
    gh = FakeGh([result(manifest(digest))], caches=listing(entry(), entry("2026-12-20T09:50:00Z")))
    prepared = run_prepare(gh, base, home, tmp_path)
    assert prepared["restore"] == "false" and "2 cache entries" in prepared["reason"]


def test_a_reseeded_key_binds_the_entry_to_its_own_seeds_signature(roots, tmp_path):
    """The key was seeded, its entry deleted and seeded again: two valid attestations; the
    entry is the second run's, so its content digest is the one the leg must match."""
    base, home, digest = roots
    first = result(manifest("a" * 64), signed="2026-12-18T10:00:00Z")
    second = result(manifest(digest), signed="2026-12-20T10:00:00Z")
    gh = FakeGh([first, second], caches=listing(entry("2026-12-20T09:40:00Z")))
    assert run_prepare(gh, base, home, tmp_path)["content_digest"] == digest


def test_bind_entry_takes_the_first_signature_at_or_after_the_entry():
    created = dt.datetime(2026, 12, 20, 9, 0, tzinfo=dt.UTC)

    def at(minutes: int, name: str) -> legseed.Seed:
        signed = created + dt.timedelta(minutes=minutes)
        return legseed.Seed({"content_digest": name}, name, signed)

    seeds = [at(-60, "older"), at(90, "later"), at(30, "own")]
    assert legseed.bind_entry(seeds, created).content_digest == "own"
    with pytest.raises(legseed.SeedRefused):
        legseed.bind_entry([at(-60, "older"), at(60 * 7, "much later")], created)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-12-20T10:00:00Z", dt.datetime(2026, 12, 20, 10, tzinfo=dt.UTC)),
        ("2026-12-20T10:00:00.123456789Z", dt.datetime(2026, 12, 20, 10, 0, 0, 123456, dt.UTC)),
        ("2026-12-20T02:00:00-08:00", dt.datetime(2026, 12, 20, 10, tzinfo=dt.UTC)),
    ],
)
def test_times_parse_as_github_and_sigstore_write_them(text, expected):
    assert legseed.parse_time(text) == expected


@pytest.mark.parametrize("text", ["", "2026-12-20T10:00:00", "yesterday", None])
def test_a_time_without_a_zone_or_not_a_time_is_refused(text):
    with pytest.raises(legseed.SeedRefused):
        legseed.parse_time(text)


# ---- no seed_identity configured: nothing is attempted -------------------------------------------


def test_no_seed_identity_attempts_nothing(roots, tmp_path):
    """The workflow skips the seed step without a seed_identity (today's leg, LC.5); called
    anyway, the script refuses before ``gh`` runs and touches nothing."""
    base, home, digest = roots
    gh = FakeGh([result(manifest(digest))], caches=listing(entry()))
    prepared = run_prepare(gh, base, home, tmp_path, **{"--seed-identity": ""})
    assert prepared["restore"] == "false" and "no seed_identity" in prepared["reason"]
    assert gh.calls == [] and not wiped(base, home)


def test_a_malformed_root_pin_is_refused_before_gh_runs(roots, tmp_path):
    base, home, digest = roots
    gh = FakeGh([result(manifest(digest))], caches=listing(entry()))
    prepared = run_prepare(gh, base, home, tmp_path, **{"--trusted-root-sha256": "ABC"})
    assert prepared["restore"] == "false" and "64 lowercase hex" in prepared["reason"]
    assert gh.calls == []


# ---- the CLI end to end, with a fake gh on PATH and a planted token ------------------------------


@pytest.mark.reads_repo(
    paths=["scripts/validate_leg_seed.py", "scripts/validate_runner.py", "scripts/validate_seed.py"]
)
def test_the_cli_runs_gh_by_name_and_never_prints_the_token(roots, tmp_path):
    base, home, digest = roots
    canned = tmp_path / "canned"
    canned.mkdir()
    (canned / "root").write_bytes(ROOT_BYTES)
    (canned / "verify.json").write_text(json.dumps([result(manifest(digest))]))
    (canned / "caches.json").write_text(json.dumps(listing(entry())))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "gh"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        f"canned = {str(canned)!r}\n"
        "assert os.environ.get('GH_TOKEN'), 'gh reads GH_TOKEN by name'\n"
        "a = sys.argv[1:]\n"
        "name = {'trusted-root': 'root', 'verify': 'verify.json'}.get(a[1], 'caches.json')\n"
        "sys.stdout.buffer.write(open(os.path.join(canned, name), 'rb').read())\n"
    )
    fake.chmod(0o755)
    out = tmp_path / "gh-out"
    out.write_text("")
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "GH_TOKEN": TOKEN,
        "HOME": str(home),
    }
    argv = [sys.executable, "-I", str(SCRIPT), "prepare", "--cache-key", KEY]
    argv += ["--toolchain-digest", TOOLCHAIN, "--lock-digest", LOCK, "--seed-identity", IDENTITY]
    argv += ["--trusted-root-sha256", ROOT_PIN, "--repository", REPOSITORY, "--base", str(base)]
    argv += ["--github-output", str(out)]
    done = subprocess.run(argv, env=env, capture_output=True, text=True, check=True)
    assert "restore=true" in out.read_text()
    assert TOKEN not in done.stdout + done.stderr + out.read_text()
    assert wiped(base, home)
