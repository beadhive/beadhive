"""The rust key's parallel legs, replayed end to end (bh-b0sb1d).

``validate-dispatch.yml`` runs each leaf of a ``LEG_KEYS`` key (rust: fmt, clippy, test, the bd
/v0 client check, deny) on its own runner, and the ``legs-verdict`` job -- running no candidate
code -- folds the legs into the key's ONE verdict, which the attest job turns into its ONE
attestation.

Every step runs as the workflow writes it (``tests/harness/workflow_replay.py``).  The legs' own
``run`` step runs the validator's real ``validate_runner.py leg`` too, over a planted candidate
whose ``attest-rust`` has five leaves that only echo (or fail); nothing else of the candidate is
modelled.  The last tests put the accepted run's attestation, signed by a planted Sigstore,
through the client's real trust seam: a cold run is accepted with every existing check, and a
run whose legs used the opt-in compile cache is not (the ``cache`` check).  No network, no
GitHub; planted identities and dummies only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from beadhive.modules.config.contracts import ValidationTrustConfig
from beadhive.modules.work.application.trust_policy import (
    ConfiguredTrustPolicy,
    expected_checks,
    keyless_factory,
)
from beadhive.modules.work.application.validator_digest import validator_digest
from beadhive.modules.work.contracts.remote_backend import RemoteVerdict, RunRef
from beadhive.modules.work.contracts.trust_seam import Accepted, BackendEntry, RemoteResult
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain.remote_validation import parse_artifact_name, validate_ref_name
from harness.synthetic_sigstore import SIGNED_AT, Sigstore, production_claims
from harness.workflow_replay import Origin, WorkflowReplay, make_origin, validator_files

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ".github/workflows/validate-dispatch.yml"
CORR = "3b9e2c71-5d4a-4f8e-9a16-7c2d0e8b4f53"
BACKEND = "gh-phase2"
KEY = "rust"
LEAVES = ("rust-fmt-check", "rust-lint", "rust-test", "bd-api-v0-client-check", "rust-deny")
REPOSITORY_ID = 1297186619

pytestmark = [
    pytest.mark.reads_repo(paths=["**"]),
    pytest.mark.skipif(shutil.which("just") is None, reason="just is not installed"),
]


@pytest.fixture
def origin(tmp_path) -> Origin:
    return make_origin(
        tmp_path / "origin",
        validator_files(ROOT, WORKFLOW_PATH),
        [{"key": KEY, "shards": 1}],
        candidate_files={"Cargo.lock": "# planted lockfile\nversion = 4\n"},
    )


@dataclass(frozen=True)
class Scenario:
    """Which leaf fails, which leg's upload never arrives, and whether the candidate's code
    tries to save a cache entry straight through the service with the job's runtime token."""

    failing: str | None = None
    lost_leg: int | None = None
    direct_save: bool = False


def _justfile(failing: str | None) -> str:
    """The planted candidate's recipes: attest-rust's guard line, then its five leaves."""
    lines = ["attest-rust:", "    echo preamble", *(f"    just {leaf}" for leaf in LEAVES), ""]
    for leaf in LEAVES:
        body = "exit 3" if leaf == failing else f"echo {leaf} ran"
        lines += [f"{leaf}:", f"    {body}", ""]
    return "\n".join(lines)


def _hook(
    replay_ref: list[WorkflowReplay],
    scenario: Scenario,
    denials: list[tuple[bool, str]] | None = None,
):
    denials = [] if denials is None else denials

    def candidate(job, leg, env, store, outputs):
        assert job == "leg", job  # the only candidate step of a rust-only run
        replay = replay_ref[0]
        checkout = Path(env["GITHUB_WORKSPACE"]) / "candidate"
        (checkout / "justfile").write_text(_justfile(scenario.failing), encoding="utf-8")
        (run_step,) = [s for s in replay.jobs["leg"]["steps"] if s.get("id") == "run"]
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run_step["run"]],
            cwd=checkout,
            env={**env, "GITHUB_OUTPUT": str(outputs)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        if leg["leg"] == scenario.lost_leg:  # the leg's upload never arrives
            (Path(env["RUNNER_TEMP"]) / "bh-validate" / "leg" / "leg.json").unlink()
        if scenario.direct_save:  # the candidate plants an entry other runs would restore
            created, message = replay.direct_cache_save(job, leg["label"], f"planted-{leg['leg']}")
            assert env["ACTIONS_CACHE_MODE"] == "read"
            denials.append((created, message))
        return {}

    return candidate


def _replay(
    tmp_path: Path,
    origin: Origin,
    scenario: Scenario,
    variables: dict | None = None,
    caches: dict[str, str] | None = None,
    denials: list[tuple[bool, str]] | None = None,
    seed: dict | None = None,
) -> tuple[dict, WorkflowReplay]:
    inputs = {
        "sha": origin.candidate,
        "wrapper": origin.wrapper,
        "bead": "bh-x",
        "corr": CORR,
        "backend": BACKEND,
        "sign": False,
    }
    if seed is not None:  # the client's seed pins (trust ADR Amendment LC; bh-envkyx)
        inputs |= {
            "seed_identity": SEED_IDENTITY,
            "seed_trusted_root_sha256": hashlib.sha256(SEED_ROOT).hexdigest(),
        }
    ref: list[WorkflowReplay] = []
    replay = WorkflowReplay(
        ROOT / WORKFLOW_PATH,
        origin,
        tmp_path / "run",
        inputs=inputs,
        key_hook=_hook(ref, scenario, denials),
        variables=variables,
    )
    ref.append(replay)
    if seed is not None:
        _install_fake_gh(replay, tmp_path, **seed)
    replay.caches.update(caches or {})  # what earlier runs saved in the default branch's scope
    plan = replay.run_job("plan")
    assert plan.result == "success", plan.annotations
    replay.finish("plan")
    for job in ("shard", "shard-unfenced", "collect", "partition"):
        assert not replay.runs(job), job  # the key's one shard became its legs
        replay.finish(job, skipped=True)
    assert replay.runs("leg")
    legs = replay.matrix("leg")
    assert [entry["label"] for entry in legs] == [f"rust-leg-{i}-of-5" for i in range(1, 6)]
    for leg in legs:
        replay.run_job("leg", leg)
    replay.finish("leg")
    assert replay.runs("legs-verdict")
    for entry in replay.matrix("legs-verdict"):
        replay.run_job("legs-verdict", entry)
    replay.finish("legs-verdict")
    assert replay.runs("attest")
    attest = replay.run_job("attest")
    assert attest.result == "success", attest.annotations
    replay.finish("attest")
    folder = attest.temp / "bh-validate" / "attestation"
    assert sorted(p.name for p in folder.glob("attestation-*.json")) == ["attestation-rust.json"]
    attestation = signed.parse_remote_attestation(
        json.loads((folder / "attestation-rust.json").read_text(encoding="utf-8"))
    )
    return attestation, replay


def _verdict(replay: WorkflowReplay) -> dict:
    name = "verdict-rust-1-of-1"
    return json.loads(replay.store.artifacts[name].files["verdict-v2-rust-1-of-1.json"])


def test_green_legs_attest_one_passing_rust_key(tmp_path, origin):
    attestation, replay = _replay(tmp_path, origin, Scenario())
    assert attestation["outcome"] == "pass", attestation["problems"]
    assert attestation["shards"]["count"] == 1 and attestation["key"] == "rust"
    assert attestation["fence"]["state"] == "not-applicable"
    assert attestation["cache"]["shards"] == [{"index": 1, "mode": "none", "manifests": []}]
    assert [leg.result for leg in replay.legs["leg"]] == ["success"] * 5
    # Each leg ran exactly its own leaf; the verdict's uploader is the data-only combine job.
    for number, run in enumerate(replay.legs["leg"], start=1):
        document = json.loads(
            (run.temp / "bh-validate" / "leg" / "leg.json").read_text(encoding="utf-8")
        )
        assert document["ran"] == [LEAVES[number - 1]]
    assert replay.store.artifacts["verdict-rust-1-of-1"].uploader == "rust-1-of-1"
    assert not [name for name in replay.store.artifacts if name.startswith("verdict-rust-leg")]
    assert _verdict(replay)["outcome"] == "pass"


@pytest.mark.parametrize("failing", LEAVES)
def test_any_red_leg_makes_the_rust_key_red(tmp_path, origin, failing):
    """Acceptance row 2, end to end: one failing leaf fails its leg, the combine job and the
    key's one attestation, with the leaf's exit code."""
    attestation, replay = _replay(tmp_path, origin, Scenario(failing=failing))
    position = LEAVES.index(failing)
    assert [leg.result for leg in replay.legs["leg"]] == [
        "failure" if index == position else "success" for index in range(5)
    ]
    (combine,) = replay.legs["legs-verdict"]
    assert combine.result == "failure"
    assert combine.steps["combine"]["outputs"]["rc"] != "0"
    assert _verdict(replay)["outcome"] == "fail"
    assert attestation["outcome"] == "fail" and attestation["exit_code"] != 0


def test_a_lost_leg_is_an_error_never_a_pass(tmp_path, origin):
    attestation, replay = _replay(tmp_path, origin, Scenario(lost_leg=3))
    (combine,) = replay.legs["legs-verdict"]
    assert combine.result == "failure"
    assert combine.steps["combine"]["outputs"]["rc"] == ""
    assert _verdict(replay)["outcome"] == "error"
    assert attestation["outcome"] == "error"


def test_the_opt_in_cache_is_restored_by_exact_key_and_makes_the_run_advisory(tmp_path, origin):
    """With the repository variable on, a first run misses, builds cold and saves nothing
    (``none``: the legs are read-only, bh-jai6x3); once a trusted writer has put entries under
    the same exact keys, a run of the same tree hits (``restore-unverified``).  Either way the
    verdict is the same, and the attestation records the cache, which the verifier refuses."""
    attestation, replay = _replay(tmp_path, origin, Scenario(), {"BH_VALIDATE_LEG_CACHE": "on"})
    assert attestation["outcome"] == "pass"
    assert attestation["cache"]["shards"][0]["mode"] == "none"  # a miss is a cold run
    assert replay.caches == {} and replay.cache_denials == []  # no leg even tries to save
    keys = sorted(replay.cache_requests)
    assert len(keys) == 5 and all(key.startswith("bh-validate-rust-leg-") for key in keys)
    seeded = dict.fromkeys(keys, "a trusted writer (LC.1)")
    warm, _ = _replay(
        tmp_path / "warm", origin, Scenario(), {"BH_VALIDATE_LEG_CACHE": "on"}, seeded
    )
    assert warm["outcome"] == "pass"  # the same verdict, warm or cold
    assert warm["cache"]["shards"][0]["mode"] == "restore-unverified"
    off, _ = _replay(tmp_path / "off", origin, Scenario(), {"BH_VALIDATE_LEG_CACHE": "yes"})
    assert off["cache"]["shards"][0]["mode"] == "none"  # only `on` turns it on


def test_a_candidates_direct_save_with_the_jobs_token_is_refused(tmp_path, origin):
    """The candidate's own code saves straight through the cache service with the leg's runtime
    token, no action in the way (``bh-qpxui`` E10 row 2).  The workflow's ``cache-mode: read``
    scopes that token, so every save is refused with GitHub's documented denial, no entry is
    created, and the verdict is untouched (bh-jai6x3; LC.2).  The refusal itself is GitHub's
    documented behaviour as the replay models it; docs/runbooks/cache-mode-probe.md tests it."""
    denials: list[tuple[bool, str]] = []
    attestation, replay = _replay(
        tmp_path,
        origin,
        Scenario(direct_save=True),
        {"BH_VALIDATE_LEG_CACHE": "on"},
        denials=denials,
    )
    assert attestation["outcome"] == "pass"
    assert len(denials) == 5
    assert all(
        not created and message.startswith("cache write denied:") for created, message in denials
    )
    assert replay.caches == {}
    assert sorted(key for _, key in replay.cache_denials) == [f"planted-{i}" for i in range(1, 6)]
    assert {replay.cache_mode(job) for job in replay.jobs} == {"read"}


# ---- the seeded leg cache (bh-envkyx; Amendment LC, LC.2) -------------------------------------

SEED_IDENTITY = (
    "https://github.com/example/example/.github/workflows/validate-seed.yml@refs/heads/main"
)
SEED_ROOT = b"planted trusted root\n"
#: The seeds' Rekor time, and their entries' creation 20 minutes before it.
SEED_SIGNED = "2026-12-20T10:00:00Z"
SEED_CREATED = "2026-12-20T09:40:00Z"
#: The compiling leaves' legs (rust-lint, rust-test): the ones the seed workflow seeds.
SEEDED_LEGS = (2, 3)

_FAKE_GH = """#!{python}
# A fake gh for the replay: the planted trusted root, a seed attestation of every seeded key
# (whose manifest is what the seed workflow would sign for the leg's own checkout), and the
# default branch's cache listing.  No network.
import hashlib, importlib.util, json, os, sys
from pathlib import Path

def load(name):
    spec = importlib.util.spec_from_file_location(name, {scripts!r} + "/" + name + ".py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

runner = load("validate_runner")
config = json.loads(Path({config!r}).read_text())
argv = sys.argv[1:]
if argv[:2] == ["attestation", "trusted-root"]:
    sys.stdout.buffer.write(bytes.fromhex(config["root"]))
    sys.exit(0)
workspace, home = Path(os.environ["GITHUB_WORKSPACE"]), Path(os.environ["HOME"])
if argv[:2] == ["attestation", "verify"]:
    key = Path(argv[2]).read_text()
    if key not in config["seeded"]:
        sys.stderr.write("Error: no attestations found\\n")
        sys.exit(1)
    checkout = workspace / "candidate"
    toolchain, lock = runner.compile_cache_digests(
        checkout, rustc_version=runner._rustc_version(checkout)
    )
    content = config["content"] or runner.content_digest(
        list(runner.COMPILE_CACHE_PATHS), base=workspace, home=home
    ).digest
    manifest = dict(cache_key=key, content_digest=content, tree="3" * 40,
                    toolchain_digest=toolchain, lock_digest=lock)
    subjects = [dict(name=key, digest=dict(sha256=content)),
                dict(name=key, digest=dict(sha256=hashlib.sha256(key.encode()).hexdigest()))]
    certificate = dict(subjectAlternativeName=config["identity"],
                       issuer="https://token.actions.githubusercontent.com",
                       sourceRepositoryRef="refs/heads/main", buildTrigger="workflow_dispatch",
                       runnerEnvironment="github-hosted")
    result = dict(verificationResult=dict(
        signature=dict(certificate=certificate),
        verifiedTimestamps=[dict(type="Tlog", timestamp=config["signed"])],
        statement=dict(subject=subjects, predicateType=config["predicate"], predicate=manifest)))
    print(json.dumps([result]))
    sys.exit(0)
if argv[:1] == ["api"]:
    key = next(a[4:] for a in argv if a.startswith("key="))
    entries = [dict(key=key, ref="refs/heads/main", created_at=config["created"])]
    entries = entries if key in config["seeded"] else []
    print(json.dumps(dict(total_count=len(entries), actions_caches=entries)))
    sys.exit(0)
sys.exit(2)
"""


def _install_fake_gh(
    replay: WorkflowReplay, tmp_path: Path, *, seeded: list[str], content: str = ""
) -> None:
    """Put the fake ``gh`` on the replay's PATH (its python3 shim's directory)."""
    config = tmp_path / "fake-gh.json"
    config.write_text(
        json.dumps(
            {
                "root": SEED_ROOT.hex(),
                "seeded": seeded,
                "content": content,
                "identity": SEED_IDENTITY,
                "signed": SEED_SIGNED,
                "created": SEED_CREATED,
                "predicate": "https://beadhive.ai/attestation/validation-seed/v1",
            }
        )
    )
    gh = replay.root / "bin" / "gh"
    gh.write_text(
        _FAKE_GH.format(python=sys.executable, scripts=str(ROOT / "scripts"), config=str(config))
    )
    gh.chmod(0o755)


def _leg_keys(tmp_path: Path, origin: Origin) -> list[str]:
    """Each leg's exact key, as a run asks for them (the opt-in cache's cold run)."""
    _, cold = _replay(tmp_path / "keys", origin, Scenario(), {"BH_VALIDATE_LEG_CACHE": "on"})
    keys = sorted(cold.cache_requests)
    assert len(keys) == 5
    return keys


def _seeded(keys: list[str]) -> list[str]:
    return [key for key in keys if any(f"-leg-{leg}-of-5-" in key for leg in SEEDED_LEGS)]


def test_a_seeded_run_restores_only_verified_seeds_and_records_their_manifests(tmp_path, origin):
    """Acceptance row 1, end to end: with the client's seed pins, the seeded legs verify their
    seed before the restore, restore it and record ``restore-verified`` with its manifest's
    sha256; the other legs find no seed and run cold (``none``).  The key's one attestation is
    ``restore-verified`` with both manifests, and the verdict is unchanged."""
    keys = _leg_keys(tmp_path, origin)
    seeded = _seeded(keys)
    assert len(seeded) == 2
    attestation, replay = _replay(
        tmp_path / "run",
        origin,
        Scenario(),
        caches=dict.fromkeys(seeded, "validate-seed (LC.1)"),
        seed={"seeded": seeded},
    )
    assert attestation["outcome"] == "pass"
    (shard,) = attestation["cache"]["shards"]
    assert shard["mode"] == "restore-verified" and len(shard["manifests"]) == 2
    assert sorted(replay.cache_requests) == sorted(seeded)  # nothing else is even downloaded
    modes = {}
    for number, run in enumerate(replay.legs["leg"], start=1):
        document = json.loads((run.temp / "bh-validate/leg/leg.json").read_text())
        modes[number] = document["cache_mode"]
        if document["cache_mode"] == "restore-verified":
            (entry,) = document["cache_entries"]
            assert entry["exact"] is True and entry["key"] in seeded
            assert entry["manifest_sha256"] in shard["manifests"]
    assert modes == {1: "none", 2: "restore-verified", 3: "restore-verified", 4: "none", 5: "none"}
    assert replay.caches == dict.fromkeys(seeded, "validate-seed (LC.1)")  # never saved


def test_a_seed_whose_content_does_not_match_runs_cold_and_still_counts(tmp_path, origin):
    """Acceptance row 2, end to end: the restored content is not what the seed signed, so the
    legs wipe it and run cold: ``none``, the same green verdict, never red."""
    seeded = _seeded(_leg_keys(tmp_path, origin))
    attestation, _ = _replay(
        tmp_path / "run",
        origin,
        Scenario(),
        caches=dict.fromkeys(seeded, "a planted entry"),
        seed={"seeded": seeded, "content": "f" * 64},
    )
    assert attestation["outcome"] == "pass"
    assert attestation["cache"]["shards"] == [{"index": 1, "mode": "none", "manifests": []}]


def test_a_seeded_dispatch_with_no_entry_runs_cold(tmp_path, origin):
    """Store miss: signed seeds but no entry in the cache scope -- nothing restored, ``none``."""
    seeded = _seeded(_leg_keys(tmp_path, origin))
    attestation, replay = _replay(tmp_path / "run", origin, Scenario(), seed={"seeded": []})
    assert attestation["outcome"] == "pass"
    assert attestation["cache"]["shards"][0]["mode"] == "none"
    assert replay.cache_requests == [] and seeded  # no restore was even attempted


def test_without_seed_pins_the_legs_are_todays(tmp_path, origin):
    """No seed_identity (the default, LC.5): no seed step runs, whatever is in the cache."""
    seeded = _seeded(_leg_keys(tmp_path, origin))
    attestation, replay = _replay(
        tmp_path / "run", origin, Scenario(), caches=dict.fromkeys(seeded, "validate-seed")
    )
    assert attestation["cache"]["shards"] == [{"index": 1, "mode": "none", "manifests": []}]
    assert replay.cache_requests == []
    for run in replay.legs["leg"]:
        assert "seed" not in run.steps or not run.steps["seed"].get("outputs")


# ---- the client's trust seam: a cold run is accepted, a cached one is not --------------------


@dataclass
class _Material:
    roots: dict[str, bytes]

    def trusted_root(self, sha256: str) -> bytes | None:
        return self.roots.get(sha256)

    def read(self, path: Path) -> bytes | None:
        try:
            return Path(path).read_bytes()
        except OSError:
            return None


def _evaluate(
    tmp_path: Path,
    origin: Origin,
    attestation: dict,
    replay: WorkflowReplay,
    *,
    seed_identity: str = "",
):
    ref = RunRef(
        backend=BACKEND,
        repository="example/example",
        ref=validate_ref_name("bh-x", origin.candidate),
        head_sha=origin.wrapper,
        commit=origin.candidate,
        tree=origin.tree,
        bead="bh-x",
    ).with_run(replay.run_id, 1)
    # What RemoteBackend.fetch returns: the v1 verdict the combine job wrote, as for any shard.
    shard = parse_artifact_name("verdict-rust-1-of-1")
    v1 = json.loads(replay.store.artifacts[shard.name].files[shard.verdict_file])
    verdicts = (RemoteVerdict(shard=shard, verdict=v1),)
    downloaded = tmp_path / "downloaded"
    downloaded.mkdir()
    for rel, data in replay.store.artifacts["attestation"].files.items():
        (downloaded / rel).write_bytes(data)
    exact = (downloaded / "attestation-rust.json").read_bytes()
    assert exact == signed.attestation_text(attestation).encode()
    sigstore = Sigstore()
    claims = production_claims(
        repository_id=REPOSITORY_ID, sha=origin.validator, run_id=replay.run_id, attempt=1
    )
    bundle = downloaded / "attestation.sigstore.jsonl"
    bundle.write_bytes(sigstore.build(exact, claims))
    root = sigstore.trusted_root()
    digest = validator_digest(origin.validator, workflow=WORKFLOW_PATH, repo=origin.path).digest
    assert attestation["validator"]["digest"] == digest
    rule = ValidationTrustConfig(
        type="gh-actions",
        mode="accept",
        accept_at=["submit", "merge"],
        accept_keys=[KEY],
        fence_exempt_keys=[KEY],
        fence_mechanisms=["sysctl"],
        validator_digests=[digest],
        pins={
            "repository_id": REPOSITORY_ID,
            "identity": f"https://github.com/example/example/{WORKFLOW_PATH}@refs/heads/main",
            "source_ref": "refs/heads/main",
            "trusted_root_sha256": hashlib.sha256(root).hexdigest(),
            "seed_identity": seed_identity,
        },
    )
    entry = BackendEntry(BACKEND, "gh-actions", "main-with-input")
    policy = ConfiguredTrustPolicy(
        {BACKEND: rule},
        routed={BACKEND: entry},
        landing="local",
        validation="relaxed",
        ttl=dt.timedelta(days=1),
        material=_Material({hashlib.sha256(root).hexdigest(): root}),
        verifier_factory=keyless_factory(repo=origin.path, integration_branch="main"),
        clock=lambda: SIGNED_AT + dt.timedelta(minutes=30),
    )
    result = RemoteResult(
        ref=ref, verdicts=verdicts, attestation=attestation, bundle=bundle, corr=CORR
    )
    cmd_hash = signed.command_hash(f"just attest-{KEY}")
    return policy.evaluate(entry, KEY, "submit", origin.tree, cmd_hash, result)


def test_a_cold_leg_run_is_accepted_under_the_existing_checks(tmp_path, origin):
    """The new run shape's rust attestation, through the production verifier and every check
    the seam has: the same policy, pins and allow-list as any accepted run."""
    attestation, replay = _replay(tmp_path, origin, Scenario())
    report = _evaluate(tmp_path, origin, attestation, replay)
    assert report is not None
    assert [check.name for check in report.failed] == [], [c.detail for c in report.failed]
    assert tuple(check.name for check in report.checks) == expected_checks("submit")
    assert isinstance(report.decision, Accepted)


def test_a_cached_leg_run_is_never_accepted(tmp_path, origin):
    """A cache restore never decides a verdict: the same green run with the cache on, its legs
    restoring entries a writer put under their exact keys, fails only the ``cache`` check and
    is not accepted."""
    on = {"BH_VALIDATE_LEG_CACHE": "on"}
    _, cold = _replay(tmp_path / "cold", origin, Scenario(), on)
    seeded = dict.fromkeys(cold.cache_requests, "a trusted writer (LC.1)")
    attestation, replay = _replay(tmp_path, origin, Scenario(), on, seeded)
    assert attestation["cache"]["shards"][0]["mode"] == "restore-unverified"
    report = _evaluate(tmp_path, origin, attestation, replay)
    assert report is not None
    assert [check.name for check in report.failed] == ["cache"]
    assert not isinstance(report.decision, Accepted)


def test_a_seeded_run_is_accepted_and_stops_counting_without_seed_identity(tmp_path, origin):
    """Acceptance rows 1 and 6 through the real trust seam: the ``restore-verified`` run is
    accepted under every existing check while the entry pins a seed_identity, and is refused
    by the ``cache`` check alone once the pin is removed (LC.5)."""
    seeded = _seeded(_leg_keys(tmp_path, origin))
    attestation, replay = _replay(
        tmp_path / "run",
        origin,
        Scenario(),
        caches=dict.fromkeys(seeded, "validate-seed (LC.1)"),
        seed={"seeded": seeded},
    )
    assert attestation["cache"]["shards"][0]["mode"] == "restore-verified"
    report = _evaluate(tmp_path, origin, attestation, replay, seed_identity=SEED_IDENTITY)
    assert report is not None
    assert [check.name for check in report.failed] == [], [c.detail for c in report.failed]
    assert isinstance(report.decision, Accepted)
    (tmp_path / "rolled-back").mkdir()
    rolled_back = _evaluate(tmp_path / "rolled-back", origin, attestation, replay)
    assert [check.name for check in rolled_back.failed] == ["cache"]
    assert not isinstance(rolled_back.decision, Accepted)
