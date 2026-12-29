"""The real trust seam (bh-1f99cy): counts, attest, attested ingest and re-verification at use.

Every row of the bead's acceptance table is a test here, through the production verifier
(``KeylessVerifier``) and real cryptography: the key attestation is signed by a planted Sigstore
(``harness.synthetic_sigstore``), the validator lives in a throwaway git repository, and the
shard verdicts come from the in-memory ``FakeRemoteBackend``.  No network, no wall clock (every
policy takes a fixed clock), planted dummies only.

| Check | Expected | Tests |
|---|---|---|
| Trust ``off`` | today's records and decisions | ``test_off_*`` (and the selective-validation
  receipt-identity test ``test_trust_off_receipt_identity`` below) |
| ``shadow`` | verified records with all checks; gates still run locally | ``test_shadow_*`` |
| ``accept`` with every condition | satisfies only its listed boundaries and keys |
  ``test_accept_*`` |
| Each section 1 condition broken in turn | does not count | ``test_condition_broken`` |
| Re-verification at use | a removed pin or allow-list entry no longer counts |
  ``test_reverify_*`` |
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.metadata
import itertools
import json
import re
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from beadhive.bootstrap.attested_validation import reuse_filter as _REAL_REUSE_FILTER
from beadhive.modules.config import contracts as config_contracts
from beadhive.modules.config.contracts import ValidationTrustConfig
from beadhive.modules.work.application.attested_store import (
    ATTESTED_DIR,
    TRUST_REPORTS_DIR,
    AttestedStore,
)
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.trust_policy import (
    ACCEPTING_SHAPES,
    CHECKS,
    FINISH_EXACT_CHECKS,
    ConfiguredTrustPolicy,
    TrustReport,
    accepting_columns,
    expected_checks,
    keyless_factory,
)
from beadhive.modules.work.application.validator_digest import validator_digest
from beadhive.modules.work.contracts.trust_seam import (
    COLUMNS,
    Accepted,
    Advisory,
    AdvisoryOnly,
    BackendEntry,
    RemoteResult,
    TrustPolicy,
)
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain.remote_validation import KeyRequest, RemoteRequest
from beadhive.modules.work.domain.validator_digest import validator_paths
from harness.synthetic_sigstore import SIGNED_AT, Sigstore, production_claims

DAY = dt.timedelta(days=1)
NOW = SIGNED_AT + dt.timedelta(minutes=30)
REPOSITORY = "example/example"
WORKFLOW = ".github/workflows/validate-dispatch.yml"
IDENTITY = f"https://github.com/{REPOSITORY}/{WORKFLOW}@refs/heads/main"
SEED_IDENTITY = (
    f"https://github.com/{REPOSITORY}/.github/workflows/validate-seed.yml@refs/heads/main"
)
#: A seed manifest's sha256, as a restore-verified leg records it (Amendment LC, LC.2).
MANIFEST = "5" * 64
BACKEND = "gh-phase2"
ENTRY = BackendEntry(BACKEND, "gh-actions", "main-with-input")
LOCAL = BackendEntry.local("factory-local-any")
TREE = "a" * 40
COMMIT = "b" * 40
KEY = "unit"
CMD_HASH = signed.command_hash(f"just attest-{KEY}")
CORR = "0f8fad5b-d9cb-469f-a165-70867728950e"
JUNIT = b'<?xml version="1.0"?><testsuites><testsuite name="unit" tests="6"/></testsuites>\n'
KEYS = ("docs", "unit", "stateful", "root-composition", "architecture-contracts", "rust")
REMOTE_ENTRIES = (
    BackendEntry("gh-actions", "gh-actions", "candidate-ref"),
    ENTRY,
    BackendEntry("factory-gitea", "gitea-act", "main-with-input"),
    BackendEntry("hq-workers", "hyperqueue", "cross-host"),
)


# ---- the world: a validator repository, a planted Sigstore, a fake run ----------------------


@pytest.fixture
def git_env(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "planted")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "planted@example.invalid")
        monkeypatch.setenv(f"GIT_{who}_DATE", "2026-12-14T00:00:00+00:00")


class _OfflineBackend:
    """A routed remote that is never healthy: these tests route ``gh-phase2`` (the trust seam
    needs a routed entry), and since bh-71xzhx an enabled routing section places the gate's
    keys.  Offline, every key runs locally and no shadow is sent, so nothing here reaches a
    network and each gate is the one these tests were written against."""

    def __init__(self, entry, **_kwargs) -> None:
        self.name = entry.name

    def probe(self) -> str:
        return "offline in tests"


@pytest.fixture(autouse=True)
def _routed_remotes_offline(monkeypatch):
    from beadhive import selective_validation
    from beadhive.bootstrap import validation_routing

    monkeypatch.setattr(validation_routing, "backend_for", _OfflineBackend)
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(scope="module")
def sigstore() -> Sigstore:
    return Sigstore()


@dataclass
class World:
    """One validator repository and one planted Sigstore; :meth:`run` makes a signed run."""

    repo: Path
    validator: str
    sigstore: Sigstore
    tmp: Path
    runs: itertools.count = field(default_factory=lambda: itertools.count(1))
    tree: str = TREE
    commit: str = COMMIT

    @property
    def root(self) -> bytes:
        return self.sigstore.trusted_root()

    @property
    def digest(self) -> str:
        return validator_digest(self.validator, workflow=WORKFLOW, repo=self.repo).digest

    def rule(self, **changes) -> ValidationTrustConfig:
        values = {
            "type": "gh-actions",
            "mode": "accept",
            "accept_at": ["submit", "merge"],
            "accept_keys": [KEY],
            "fence_mechanisms": ["sysctl"],
            "validator_digests": [self.digest],
            "pins": {
                "repository_id": 123456789,
                "identity": IDENTITY,
                "source_ref": "refs/heads/main",
                "trusted_root_sha256": hashlib.sha256(self.root).hexdigest(),
            },
        }
        values.update(changes)
        return ValidationTrustConfig(**values)

    def policy(self, rule=None, *, clock=NOW, recorder=None, **changes) -> ConfiguredTrustPolicy:
        values = {
            "routed": {BACKEND: ENTRY},
            "landing": "local",
            "validation": "relaxed",
            "ttl": DAY,
            "material": Material({hashlib.sha256(self.root).hexdigest(): self.root}),
            "verifier_factory": keyless_factory(repo=self.repo, integration_branch="main"),
            "clock": lambda: clock,
            "recorder": recorder,
        }
        values.update(changes)
        return ConfiguredTrustPolicy({BACKEND: rule or self.rule()}, **values)

    def attestation(self, run, *, shards: int, **changes) -> dict:
        runner = {
            "environment": "github-hosted",
            "os": "Linux",
            "arch": "X64",
            "image": {"name": "ubuntu24", "version": "20261201.1", "digest": None},
            "runner_version": None,
            "label": None,
        }
        indexes = range(1, shards + 1)
        value = {
            "schema": "beadhive.remote-attestation/v1",
            "producer": {"backend": BACKEND, "type": "gh-actions"},
            "candidate": {"commit": self.commit, "tree": self.tree},
            "request": {"bead": run.bead, "corr": CORR, "wrapper": run.head_sha},
            "key": KEY,
            "cmd": f"just attest-{KEY}",
            "cmd_hash": CMD_HASH,
            "outcome": "pass",
            "exit_code": 0,
            "problems": [],
            "shards": {
                "count": shards,
                "reconciled": True,
                "disjoint": True,
                "collected_selected": 6,
                "verdict_sha256": ["e" * 64] * shards,
            },
            "junit": {
                "expected": True,
                "sha256": hashlib.sha256(JUNIT).hexdigest(),
                "tests": 6,
                "passed": 5,
                "failed": 0,
                "errors": 0,
                "skipped": 1,
            },
            "fence": {
                "state": "fenced",
                "mechanisms": ["sysctl"],
                "shards": [{"index": i, "state": "fenced", "mechanism": "sysctl"} for i in indexes],
            },
            "runner": {"signer": runner, "shards": [{"index": i, **runner} for i in indexes]},
            "workflow": {
                "repository": REPOSITORY,
                "repository_id": 123456789,
                "path": WORKFLOW,
                "ref": "refs/heads/main",
                "sha": self.validator,
                "event": "workflow_dispatch",
                "run_id": run.run_id,
                "run_attempt": run.run_attempt,
                "run_url": f"https://github.com/{REPOSITORY}/actions/runs/{run.run_id}",
            },
            "validator": validator_digest(
                self.validator, workflow=WORKFLOW, repo=self.repo
            ).to_json(),
            "cache": {
                "signer": "none",
                "shards": [{"index": i, "mode": "none", "manifests": []} for i in indexes],
            },
            "result_protocol": {"applied": False, "verdicts": []},
            "created_at": "2026-12-14T10:00:00Z",
            "wall_seconds": 420.0,
        }
        for dotted, item in changes.items():
            target = value
            *parents, leaf = dotted.split("__")
            for parent in parents:
                target = target[parent]
            if item is _DELETE:
                del target[leaf]
            else:
                target[leaf] = item
        return value

    def run(
        self,
        *,
        shards: int = 1,
        planned: int | None = None,
        failing: frozenset[str] = frozenset(),
        missing: frozenset[str] = frozenset(),
        claims_run: tuple[int, int] | None = None,
        ref_run: tuple[int, int] | None = None,
        corr: str | None = CORR,
        junit: bytes | None = JUNIT,
        sign: bool = True,
        mutate=None,
        claim_changes: dict | None = None,
        bead: str = "bh-x",
        **changes,
    ) -> RemoteResult:
        """A completed fake run of ``KEY`` and its signed key attestation."""
        number = next(self.runs)
        backend = FakeRemoteBackend(
            workdir=self.tmp / f"fake-{number}", name=BACKEND, failing=failing, missing=missing
        )
        request = RemoteRequest(
            tree=self.tree,
            commit=self.commit,
            bead=bead,
            requester="dev",
            keys=(KeyRequest(KEY, planned or shards),),
            max_parallel=4,
        )
        ref = backend.submit(request)
        backend.complete(ref)
        run = backend.poll(ref).run
        verdicts = tuple(backend.fetch(ref))
        signer = run.with_run(*claims_run) if claims_run else run
        document = self.attestation(signer, shards=shards, **changes)
        if mutate is not None:
            mutate(document)
        data = signed.attestation_text(document).encode()
        artifact = self.tmp / f"artifact-{number}"
        artifact.mkdir()
        bundle_path = None
        if sign:
            claims = production_claims(
                sha=self.validator,
                run_id=signer.run_id,
                attempt=signer.run_attempt,
                **(claim_changes or {}),
            )
            bundle_path = artifact / "attestation.sigstore.jsonl"
            bundle_path.write_bytes(self.sigstore.build(data, claims))
        if junit is not None:
            (artifact / f"junit-{KEY}.xml").write_bytes(junit)
        return RemoteResult(
            ref=run.with_run(*ref_run) if ref_run else run,
            verdicts=verdicts,
            attestation=json.loads(data),
            bundle=bundle_path,
            corr=corr,
        )


_DELETE = object()


@dataclass
class Material:
    """``TrustMaterial`` over a dict of installed roots and the real filesystem."""

    roots: dict[str, bytes]

    def trusted_root(self, sha256: str) -> bytes | None:
        return self.roots.get(sha256)

    def read(self, path: Path) -> bytes | None:
        try:
            return Path(path).read_bytes()
        except OSError:
            return None


class Recorded:
    """An ``AttestationRecorder`` that keeps every report."""

    def __init__(self) -> None:
        self.reports: list[TrustReport] = []

    def record(self, report: TrustReport) -> None:
        self.reports.append(report)


@pytest.fixture
def world(tmp_path, git_env, sigstore) -> World:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for entry in validator_paths(WORKFLOW):
        path = entry + "action.yml" if entry.endswith("/") else entry
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"planted {path}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "validator")
    return World(
        repo=repo, validator=_git(repo, "rev-parse", "HEAD"), sigstore=sigstore, tmp=tmp_path
    )


def _attest(policy, result, *, key=KEY, boundary="submit", tree=TREE, cmd_hash=CMD_HASH):
    return policy.attest(ENTRY, key, boundary, tree, cmd_hash, result)


def _failed(report: TrustReport) -> list[str]:
    return [check.name for check in report.failed]


# ---- the protocol and the single acceptance definition ---------------------------------------


def test_the_policy_satisfies_the_seam_protocol(world):
    assert isinstance(world.policy(), TrustPolicy)
    assert [name for name, _ in CHECKS][0] == "trust-config"


def test_accept_at_and_the_seam_table_are_one_definition():
    # The seam's accepting columns ARE the config's accept_at allow-list, read at call time.
    # finish-exact is one of them since S1B; its F1/F2/F5 checks are test_trust_finish_exact.py's.
    assert accepting_columns("gh-actions", "main-with-input") == (
        "submit",
        "merge",
        "finish",
        "finish-exact",
        "release-exact",
    )
    assert accepting_columns("gh-actions", "main-with-input") == tuple(
        config_contracts.TRUST_ACCEPT_COLUMNS
    )
    assert ACCEPTING_SHAPES == {("gh-actions", "main-with-input")}
    for entry in REMOTE_ENTRIES:
        if (entry.type, entry.dispatch_shape) not in ACCEPTING_SHAPES:
            assert accepting_columns(entry.type, entry.dispatch_shape) == ()


def test_opening_a_column_is_one_change_to_trust_accept_columns(world, monkeypatch):
    # Today molecule is refused by the config and never counts in the seam.
    with pytest.raises(ValueError, match="accept_at may list only"):
        world.rule(accept_at=["molecule"])
    forced = world.rule().model_copy(update={"accept_at": ["submit", "merge", "molecule"]})
    assert not world.policy(forced).counts(ENTRY, KEY, "molecule")
    # A later amendment changes the ONE constant; config and seam follow it together.
    monkeypatch.setattr(config_contracts, "TRUST_ACCEPT_COLUMNS", ("submit", "merge", "molecule"))
    opened = world.rule(accept_at=["molecule"])
    assert world.policy(opened).counts(ENTRY, KEY, "molecule")


@pytest.mark.parametrize(
    "column",
    [c for c in COLUMNS if c not in ("submit", "merge", "finish", "finish-exact", "release-exact")],
)
def test_nothing_outside_the_accept_columns_ever_counts(world, column):
    forced = world.rule().model_copy(update={"accept_at": list(COLUMNS)})
    policy = world.policy(forced)
    assert not policy.counts(ENTRY, KEY, column)
    report = policy.evaluate(ENTRY, KEY, column, TREE, CMD_HASH, world.run())
    assert report is not None and not report.accepted
    assert "dispatch-shape" in _failed(report)


# ---- Trust off: today's decisions and records ---------------------------------------------------


@pytest.mark.parametrize("rule", [None, "off"])
def test_off_answers_exactly_advisory_only(world, rule, tmp_path):
    store = AttestedStore(tmp_path / "validation")
    trust = {} if rule is None else {BACKEND: world.rule(mode="off")}
    policy = world.policy(recorder=store)
    policy.trust = trust
    baseline = AdvisoryOnly()
    for entry, key, column in itertools.product((LOCAL, *REMOTE_ENTRIES), KEYS, COLUMNS):
        assert policy.counts(entry, key, column) == baseline.counts(entry, key, column)
    decision = _attest(policy, world.run())
    assert isinstance(decision, Advisory)
    assert isinstance(baseline.attest(ENTRY, KEY, "submit", TREE, CMD_HASH, world.run()), Advisory)
    assert not (tmp_path / "validation").exists()  # nothing recorded, nothing verified


def test_off_never_runs_the_verifier(world):
    calls = []

    def factory(*args):
        calls.append(args)
        raise AssertionError("verified under mode off")

    policy = world.policy(world.rule(mode="off"), verifier_factory=factory)
    assert isinstance(_attest(policy, world.run()), Advisory)
    assert calls == []


# ---- shadow ----------------------------------------------------------------------------------


def test_shadow_records_every_check_and_never_counts(world):
    recorded = Recorded()
    policy = world.policy(world.rule(mode="shadow"), recorder=recorded)
    assert not policy.counts(ENTRY, KEY, "submit")
    decision = _attest(policy, world.run())
    assert isinstance(decision, Advisory) and "trust mode is shadow" in decision.reason
    (report,) = recorded.reports
    names = [check.name for check in report.checks]
    # The stage-1 list, byte for byte: no finish-exact check is evaluated at submit.
    assert names == [
        name for name, _ in CHECKS if name not in ("stored-material", *FINISH_EXACT_CHECKS)
    ]
    assert _failed(report) == ["mode"]  # every other condition holds and is recorded
    assert report.verified is not None


def test_shadow_writes_a_trust_report_never_an_attested_record(world, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    policy = world.policy(world.rule(mode="shadow"), recorder=store)
    _attest(policy, world.run())
    reports = list((tmp_path / "validation" / TRUST_REPORTS_DIR).rglob("*.json"))
    assert len(reports) == 1 and not (tmp_path / "validation" / ATTESTED_DIR).exists()
    body = json.loads(reports[0].read_text())
    assert body["mode"] == "shadow" and body["accepted"] is False
    assert {check["name"] for check in body["checks"]} >= {"verified", "fence", "cache", "junit"}
    assert all(check["ok"] for check in body["checks"] if check["name"] != "mode")


# ---- accept with every condition -------------------------------------------------------------


@pytest.mark.parametrize("boundary", ["submit", "merge"])
def test_accept_with_every_condition_is_accepted(world, boundary, tmp_path):
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    policy = world.policy(recorder=store)
    assert policy.counts(ENTRY, KEY, boundary)
    decision = _attest(policy, world.run(), boundary=boundary)
    assert decision == Accepted(ENTRY, KEY, boundary, TREE, CMD_HASH)
    (record_path,) = (tmp_path / "validation" / ATTESTED_DIR / TREE / CMD_HASH).glob(
        f"{BACKEND}-*[0-9].json"
    )
    record = json.loads(record_path.read_text())
    assert record["kind"] == "attested" and record["boundary"] == boundary
    assert record["attestation"]["schema"] == "beadhive.remote-attestation/v1"
    assert record["binding"]["corr"] == CORR and record["binding"]["tree"] == TREE
    assert record["signature"]["format"] == "sigstore-bundle"
    assert record["verification"]["verifier"] == "beadhive.sigstore-keyless/v1"
    # the version of the code that verified, never the record schema
    assert record["verification"]["verifier_version"] == importlib.metadata.version("beadhive")
    for part in ("attestation", "bundle", "junit"):
        stored = record_path.parent / record["files"][part]["file"]
        assert hashlib.sha256(stored.read_bytes()).hexdigest() == record["files"][part]["sha256"]


def test_accept_satisfies_only_its_listed_boundaries_and_keys(world):
    policy = world.policy(world.rule(accept_at=["submit"], accept_keys=[KEY]))
    assert policy.counts(ENTRY, KEY, "submit")
    assert not policy.counts(ENTRY, KEY, "merge")
    for column in ("molecule", "union", "postland", "finish"):
        assert not policy.counts(ENTRY, KEY, column)
    for other in ("docs", "stateful", "root-composition", "architecture-contracts"):
        assert not policy.counts(ENTRY, other, "submit")
    assert isinstance(_attest(policy, world.run(), boundary="merge"), Advisory)


def test_accept_counts_local_everywhere_and_candidate_ref_nowhere(world):
    policy = world.policy(routed={BACKEND: ENTRY, "gh-actions": REMOTE_ENTRIES[0]})
    policy.trust["gh-actions"] = world.rule()
    for key, column in itertools.product(KEYS, COLUMNS):
        assert policy.counts(LOCAL, key, column)
        assert not policy.counts(REMOTE_ENTRIES[0], key, column)


def test_accept_with_two_shards_is_accepted(world):
    assert isinstance(_attest(world.policy(), world.run(shards=2)), Accepted)


# ---- each section 1 condition broken in turn ----------------------------------------------------


def _mutating(path, value):
    def mutate(document):
        target = document
        *parents, leaf = path
        for parent in parents:
            target = target[parent]
        target[leaf] = value

    return mutate


CONDITIONS = {
    # 1.2 opted in at this boundary
    "1.2 mode shadow": ({"rule": {"mode": "shadow"}}, "mode"),
    "1.2 column not in accept_at": ({"rule": {"accept_at": ["merge"]}}, "accept-at"),
    # 1.3 trust root, dispatch shape and the routed entry
    "1.3 not routed in this hive": ({"policy": {"routed": {}}}, "routed"),
    "1.3 trust config refused": ({"policy": {"problems": ("retyped",)}}, "trust-config"),
    "1.3 producer is another entry": (
        {"run": {"producer__backend": "elsewhere"}},
        "verified",
    ),
    # 1.4 the signature verifies offline
    "1.4 unsigned": ({"run": {"sign": False}}, "signed"),
    "1.4 trusted root not installed": ({"policy": {"material": "empty"}}, "trusted-root"),
    "1.4 bytes cannot be reproduced": (
        {
            "result": lambda r: _replace_attestation(
                r, {**r.attestation, "wall_seconds": float("nan")}
            )
        },
        "signed",
    ),
    "1.4 tampered document": (
        {"result": lambda r: _replace_attestation(r, {**r.attestation, "wall_seconds": 1.0})},
        "verified",
    ),
    # 1.5 the validator is pinned
    "1.5 validator digest not allow-listed": (
        {"rule": {"validator_digests": ["f" * 64]}},
        "verified",
    ),
    # 1.6 this content and this command
    "1.6 another tree": ({"attest": {"tree": "c" * 40}}, "verified"),
    "1.6 another cmd_hash": ({"attest": {"cmd_hash": "fedcba9876543210"}}, "verified"),
    # 1.7 green, complete and not vacuous
    "1.7 red": ({"run": {"outcome": "fail", "exit_code": 1}}, "green"),
    "1.7 problems": ({"run": {"outcome": "error", "exit_code": None}}, "green"),
    "1.7 not reconciled": ({"run": {"shards__reconciled": False}}, "shards"),
    "1.7 not disjoint": ({"run": {"shards": 2, "shards__disjoint": False}}, "shards"),
    "1.7 a fence shard missing": (
        {
            "run": {
                "shards": 2,
                "mutate": _mutating(
                    ("fence", "shards"), [{"index": 1, "state": "fenced", "mechanism": "sysctl"}]
                ),
            }
        },
        "shards",
    ),
    "1.7 a runner shard missing": (
        {"run": {"shards": 2, "mutate": lambda d: d["runner"]["shards"].pop()}},
        "shards",
    ),
    "1.7 a cache shard missing": (
        {"run": {"shards": 2, "mutate": lambda d: d["cache"]["shards"].pop()}},
        "shards",
    ),
    "1.7 verdict digests not one per shard": (
        {"run": {"shards__verdict_sha256": ["e" * 64] * 2}},
        "shards",
    ),
    "1.7 planned for another shard count": ({"run": {"shards": 2, "planned": 1}}, "shard-verdicts"),
    "1.7 a fetched shard failed": (
        {"run": {"failing": frozenset({f"{KEY}-1-of-1"})}},
        "shard-verdicts",
    ),
    "1.7 a fetched shard missing": (
        {"run": {"shards": 2, "missing": frozenset({f"{KEY}-2-of-2"})}},
        "shard-verdicts",
    ),
    "1.7 vacuous": ({"run": {"junit__tests": 1, "junit__passed": 0, "junit__skipped": 1}}, "junit"),
    "1.7 no junit digest": ({"run": {"junit__sha256": None}}, "junit"),
    "1.7 merged report missing": ({"run": {"junit": None}}, "junit"),
    "1.7 merged report differs": ({"run": {"junit": JUNIT + b"<!-- -->"}}, "junit"),
    # 1.8 fenced
    "1.8 unfenced": (
        {
            "run": {
                "fence": {
                    "state": "unfenced",
                    "mechanisms": [],
                    "shards": [{"index": 1, "state": "unfenced", "mechanism": None}],
                }
            }
        },
        "fence",
    ),
    "1.8 mixed (one planted unfenced shard)": (
        {
            "run": {
                "fence": {
                    "state": "mixed",
                    "mechanisms": ["sysctl"],
                    "shards": [
                        {"index": 1, "state": "fenced", "mechanism": "sysctl"},
                        {"index": 2, "state": "unfenced", "mechanism": None},
                    ],
                }
            }
        },
        "fence",
    ),
    "1.8 mechanism not allow-listed": ({"rule": {"fence_mechanisms": ["apparmor"]}}, "fence"),
    "1.8 not-applicable but not exempt": (
        {
            "run": {
                "fence": {
                    "state": "not-applicable",
                    "mechanisms": [],
                    "shards": [{"index": 1, "state": "not-applicable", "mechanism": None}],
                }
            }
        },
        "fence",
    ),
    # 1.9 no cache candidate code could have written
    "1.9 signer restored a cache": ({"run": {"cache__signer": "restore-verified"}}, "cache"),
    "1.9 shard restored unverified": (
        {"run": {"cache__shards": [{"index": 1, "mode": "restore-unverified", "manifests": []}]}},
        "cache",
    ),
    "1.9 shard saved": (
        {"run": {"cache__shards": [{"index": 1, "mode": "save", "manifests": []}]}},
        "cache",
    ),
    # Amendment LC: restore-verified counts only while the entry pins a seed_identity (LC.5)
    "1.9 shard restored a seed, no seed_identity pinned": (
        {
            "run": {
                "cache__shards": [{"index": 1, "mode": "restore-verified", "manifests": [MANIFEST]}]
            }
        },
        "cache",
    ),
    # 1.10 fresh
    "1.10 too old": ({"policy": {"clock": SIGNED_AT + 2 * DAY}}, "verified"),
    "1.10 max_age shortens the TTL": ({"rule": {"max_age": "PT10M"}}, "verified"),
    "1.10 signed in the future": (
        {"policy": {"clock": SIGNED_AT - dt.timedelta(hours=1)}},
        "verified",
    ),
    # 1.11 complete provenance
    "1.11 a field missing": ({"run": {"runner__signer__label": _DELETE}}, "verified"),
    # 1.12 the key is allow-listed
    "1.12 key not in accept_keys": ({"rule": {"accept_keys": ["docs"]}}, "accept-keys"),
    # 1.13 a local run still stands before the integration branch
    "1.13 lands by PR": ({"policy": {"landing": "pr"}}, "local-landing"),
    "1.13 loose": ({"policy": {"validation": "loose"}}, "local-landing"),
    # run binding (requirement 2): a genuine same-tree attestation from another run
    "run replayed from another run": ({"run": {"claims_run": (999, 1)}}, "run-binding"),
    "run replayed from another attempt": ({"result": lambda r: _rerun(r)}, "run-binding"),
    "corr is another dispatch": (
        {"run": {"corr": "11111111-2222-4333-8444-555555555555"}},
        "request-binding",
    ),
    "corr unknown to the client": ({"run": {"corr": None}}, "request-binding"),
    "wrapper is another commit": ({"run": {"request__wrapper": "d" * 40}}, "request-binding"),
    # the runner rule of section 6b
    "self-hosted shard": (
        {"run": {"mutate": lambda d: d["runner"]["shards"][0].update(environment="self-hosted")}},
        "runner",
    ),
}


def _replace_attestation(result: RemoteResult, attestation) -> RemoteResult:
    return RemoteResult(
        ref=result.ref,
        verdicts=result.verdicts,
        attestation=attestation,
        bundle=result.bundle,
        corr=result.corr,
    )


def _rerun(result: RemoteResult) -> RemoteResult:
    """The ledger saw attempt 2; the attestation was signed by attempt 1."""
    return RemoteResult(
        ref=result.ref.with_run(result.ref.run_id, 2),
        verdicts=result.verdicts,
        attestation=result.attestation,
        bundle=result.bundle,
        corr=result.corr,
    )


@pytest.mark.parametrize("case", sorted(CONDITIONS))
def test_condition_broken(world, case):
    setup, check = CONDITIONS[case]
    rule = world.rule(**setup.get("rule", {}))
    policy_changes = dict(setup.get("policy", {}))
    if policy_changes.get("material") == "empty":
        policy_changes["material"] = Material({})
    clock = policy_changes.pop("clock", NOW)
    recorded = Recorded()
    policy = world.policy(rule, clock=clock, recorder=recorded, **policy_changes)
    result = world.run(**setup.get("run", {}))
    if "result" in setup:
        result = setup["result"](result)
    args = {"tree": TREE, "cmd_hash": CMD_HASH, **setup.get("attest", {})}
    decision = policy.attest(ENTRY, KEY, "submit", args["tree"], args["cmd_hash"], result)
    assert isinstance(decision, Advisory), case
    if recorded.reports:  # a routed shadow/accept entry: every check evaluated and recorded
        (report,) = recorded.reports
        assert check in _failed(report), (case, report.reason)
    else:
        assert check in ("routed", "trust-config"), case


def test_the_baseline_of_the_condition_table_is_accepted(world):
    # Guard: every case above differs from an accepted run by its one change only.
    assert isinstance(_attest(world.policy(), world.run()), Accepted)


def _seeded_rule(world):
    pins = world.rule().pins.model_dump() | {"seed_identity": SEED_IDENTITY}
    return world.rule(pins=pins)


def test_a_restore_verified_run_is_accepted_while_a_seed_identity_is_pinned(world):
    """Condition 9 with Amendment LC, LC.3: ``none`` and ``restore-verified`` (with its seed
    manifest digests) count; the report says which."""
    rule = _seeded_rule(world)
    shards = [{"index": 1, "mode": "restore-verified", "manifests": [MANIFEST, "6" * 64]}]
    recorded = Recorded()
    decision = _attest(world.policy(rule, recorder=recorded), world.run(cache__shards=shards))
    assert isinstance(decision, Accepted)
    (report,) = recorded.reports
    (cache,) = [check for check in report.checks if check.name == "cache"]
    assert cache.ok and "signed seed manifest" in cache.detail


@pytest.mark.parametrize(
    ("shards", "detail"),
    [
        ([{"index": 1, "mode": "restore-verified", "manifests": []}], "no seed manifest"),
        ([{"index": 1, "mode": "restore-unverified", "manifests": []}], "LC.3"),
        ([{"index": 1, "mode": "save", "manifests": []}], "LC.3"),
        (
            [
                {"index": 1, "mode": "restore-verified", "manifests": [MANIFEST]},
                {"index": 2, "mode": "restore-unverified", "manifests": []},
            ],
            "LC.3",
        ),
    ],
)
def test_with_a_seed_identity_save_and_unverified_restores_stay_advisory(world, shards, detail):
    rule = _seeded_rule(world)
    recorded = Recorded()
    result = world.run(shards=len(shards), cache__shards=shards)
    assert isinstance(_attest(world.policy(rule, recorder=recorded), result), Advisory)
    (report,) = recorded.reports
    (cache,) = [check for check in report.checks if check.name == "cache"]
    assert not cache.ok and detail in cache.detail


# ---- re-verification at use -----------------------------------------------------------------


@pytest.fixture
def stored(world, tmp_path):
    """One accepted attestation in the attested store, read back as a candidate."""
    store = AttestedStore(tmp_path / "validation", clock=lambda: NOW)
    assert isinstance(_attest(world.policy(recorder=store), world.run()), Accepted)
    (found,) = list(store.find(TREE, CMD_HASH, KEY))
    return store, found


def _reverify(policy, found, *, boundary="submit", key=KEY, tree=TREE, cmd_hash=CMD_HASH):
    return policy.reverify(
        ENTRY,
        key,
        boundary,
        tree,
        cmd_hash,
        binding=found.binding,
        material=found.material,
        digests=found.digests,
    )


def test_reverify_accepts_the_unchanged_record(world, stored):
    _store, found = stored
    report = _reverify(world.policy(), found)
    assert report.accepted, report.reason
    assert report.check("stored-material").ok


REMOVALS = {
    "validator digest removed": ({"rule": {"validator_digests": ["f" * 64]}}, "verified"),
    "trusted root pin changed": (
        {
            "rule": {
                "pins": {
                    "repository_id": 123456789,
                    "identity": IDENTITY,
                    "source_ref": "refs/heads/main",
                    "trusted_root_sha256": "0" * 64,
                }
            }
        },
        "trusted-root",
    ),
    "identity pin changed": (
        {"rule": {"pins": "other-identity"}},
        "verified",
    ),
    "key removed from accept_keys": ({"rule": {"accept_keys": []}}, "accept-keys"),
    "column removed from accept_at": ({"rule": {"accept_at": ["merge"]}}, "accept-at"),
    "fence mechanism removed": ({"rule": {"fence_mechanisms": ["apparmor"]}}, "fence"),
    "mode back to shadow": ({"rule": {"mode": "shadow"}}, "mode"),
    "entry no longer routed": ({"policy": {"routed": {}}}, "routed"),
    "TTL expired since ingest": ({"clock": SIGNED_AT + 2 * DAY}, "verified"),
}


@pytest.mark.parametrize("case", sorted(REMOVALS))
def test_reverify_a_removed_pin_or_allow_list_entry_no_longer_counts(world, stored, case):
    _store, found = stored
    setup, check = REMOVALS[case]
    rule_changes = dict(setup.get("rule", {}))
    if rule_changes.get("pins") == "other-identity":
        rule_changes["pins"] = {
            "repository_id": 123456789,
            "identity": f"https://github.com/{REPOSITORY}/.github/workflows/other.yml@refs/heads/main",
            "source_ref": "refs/heads/main",
            "trusted_root_sha256": hashlib.sha256(world.root).hexdigest(),
        }
    policy = world.policy(
        world.rule(**rule_changes), clock=setup.get("clock", NOW), **setup.get("policy", {})
    )
    report = _reverify(policy, found)
    assert not report.accepted
    assert check in _failed(report), report.reason


@pytest.mark.parametrize("part", ["attestation", "bundle", "junit"])
def test_reverify_a_retained_file_that_changed_fails(world, stored, part):
    _store, found = stored
    material = replace(found.material, **{part: getattr(found.material, part) + b"\n"})
    report = world.policy().reverify(
        ENTRY,
        KEY,
        "submit",
        TREE,
        CMD_HASH,
        binding=found.binding,
        material=material,
        digests=found.digests,
    )
    assert not report.accepted and "stored-material" in _failed(report)


def test_reverify_at_a_stricter_column_or_another_tree_never_counts(world, stored):
    _store, found = stored
    policy = world.policy()
    for column in ("molecule", "union", "postland", "finish"):
        assert not _reverify(policy, found, boundary=column).accepted
    assert not _reverify(policy, found, tree="c" * 40).accepted
    assert not _reverify(policy, found, key="docs").accepted


def test_the_store_skips_a_record_whose_files_are_gone(world, stored):
    store, found = stored
    (found.path.parent / found.record["files"]["bundle"]["file"]).unlink()
    assert list(store.find(TREE, CMD_HASH, KEY)) == []


@pytest.mark.parametrize(
    "signed_at",
    [None, 7, "", "not a time", "2026-12-14T00:00:00", ["2026-12-14T00:00:00+00:00"]],
    ids=["null", "number", "empty", "garbage", "naive", "list"],
)
def test_a_record_with_a_malformed_signed_at_never_disables_the_key(world, stored, signed_at):
    """``find`` sorts on ``signature.signed_at``: a record whose value is not a timezone-aware
    instant is skipped (it can never count), and the key's good record is still found."""
    store, found = stored
    bad = dict(found.record, signature=dict(found.record["signature"], signed_at=signed_at))
    (found.path.parent / f"{BACKEND}-999.json").write_text(json.dumps(bad))
    assert [r.path for r in store.find(TREE, CMD_HASH, KEY)] == [found.path]


def test_find_orders_by_the_signing_instant_not_its_text(world, stored):
    """Newest first by instant, not by text: ``09:00+08:00`` (01:00Z) sorts after
    ``02:00+00:00`` (02:00Z) although its text sorts first."""
    store, found = stored
    for name, signed_at in (("1", "2026-12-14T09:00:00+08:00"), ("2", "2026-12-14T02:00:00+00:00")):
        record = dict(found.record, signature=dict(found.record["signature"], signed_at=signed_at))
        (found.path.parent / f"{BACKEND}-{name}.json").write_text(json.dumps(record))
    order = [r.path.name for r in store.find(TREE, CMD_HASH, KEY)]
    assert order.index(f"{BACKEND}-2.json") < order.index(f"{BACKEND}-1.json")


def _drop(report: TrustReport, name: str) -> TrustReport:
    return replace(report, checks=tuple(check for check in report.checks if check.name != name))


@pytest.mark.parametrize("name", expected_checks("submit"))
def test_an_accepted_attest_report_requires_every_return_time_check(world, name):
    """A return-time report missing any expected check name is not accepted, even with every
    present check passing: a check never evaluated is never a pass."""
    report = world.policy().evaluate(ENTRY, KEY, "submit", TREE, CMD_HASH, world.run())
    assert report is not None and report.accepted, report.reason
    assert report.check("stored-material") is None
    dropped = _drop(report, name)
    assert not dropped.failed and not dropped.accepted
    assert isinstance(dropped.decision, Advisory) and name in dropped.reason


@pytest.mark.parametrize("name", expected_checks("submit", at_use=True))
def test_an_accepted_reverify_report_requires_every_at_use_check(world, stored, name):
    _store, found = stored
    report = _reverify(world.policy(), found)
    assert report.accepted, report.reason
    assert report.check("shard-verdicts") is None
    dropped = _drop(report, name)
    assert not dropped.failed and not dropped.accepted


# ---- the edge: config, global layer only ----------------------------------------------------


def _routing() -> dict:
    return {
        "enabled": True,
        "backends": [
            {
                "name": BACKEND,
                "type": "gh-actions",
                "repository": REPOSITORY,
                "dispatch": "main-with-input",
            },
            {"name": "factory-local-any", "type": "local"},
        ],
    }


def _trust_dict(world: World, **changes) -> dict:
    return {BACKEND: world.rule(**changes).model_dump(mode="json")}


def _edge_cfg(world: World, *, trust: dict | None, keys=("unit", "docs")) -> dict:
    work = {
        "gate": {"model": "keys"},
        "attest": {
            "drift_check": "true",
            "keys": [{"name": name, "cmd": f"just attest-{name}"} for name in keys],
        },
        "validation_routing": _routing(),
    }
    if trust is not None:
        work["validation_trust"] = trust
    return {"work": work}


def _settings(world: World, tmp_path: Path, **changes):
    from beadhive.bootstrap.attested_validation import HiveTrustSettings

    values = {
        "integration_branch": "main",
        "landing": "local",
        "validation": "relaxed",
        "ttl": DAY,
        "repo": world.repo,
        "validation_root": tmp_path / "validation",
        "home": tmp_path / "home",
    }
    values.update(changes)
    return HiveTrustSettings(**values)


def _edge_policy(world, tmp_path, cfg, entry=None, **changes):
    from beadhive.bootstrap import attested_validation

    return attested_validation.trust_policy_for_hive(
        cfg,
        entry or {},
        _settings(world, tmp_path, **changes),
        clock=lambda: NOW,
        material=Material({hashlib.sha256(world.root).hexdigest(): world.root}),
        record=False,
    )


def test_edge_reads_trust_from_the_global_layer(world, tmp_path):
    from beadhive.bootstrap import attested_validation

    cfg = _edge_cfg(world, trust=_trust_dict(world))
    inputs = attested_validation.trust_inputs(cfg, {})
    assert inputs.problems == () and set(inputs.trust) == {BACKEND}
    assert inputs.routed[BACKEND] == ENTRY
    policy = _edge_policy(world, tmp_path, cfg)
    assert policy.counts(ENTRY, KEY, "submit")
    assert isinstance(_attest(policy, world.run()), Accepted)


def test_edge_never_honours_the_environment_layer(world, tmp_path, monkeypatch):
    from beadhive.bootstrap import attested_validation

    monkeypatch.setenv("BH_WORK__VALIDATION_TRUST", json.dumps(_trust_dict(world)))
    monkeypatch.setenv(
        f"BH_WORK__VALIDATION_TRUST__{BACKEND.upper().replace('-', '_')}__MODE", "accept"
    )
    cfg = _edge_cfg(world, trust=None)
    assert attested_validation.trust_inputs(cfg, {}).trust == {}
    policy = _edge_policy(world, tmp_path, cfg)
    assert not policy.counts(ENTRY, KEY, "submit")
    assert isinstance(_attest(policy, world.run()), Advisory)


def test_edge_a_per_hive_trust_layer_turns_every_remote_off(world, tmp_path):
    from beadhive.bootstrap import attested_validation

    cfg = _edge_cfg(world, trust=_trust_dict(world))
    hive = {"work": {"validation_trust": _trust_dict(world)}}
    inputs = attested_validation.trust_inputs(cfg, hive)
    assert inputs.problems and "per-hive layer" in inputs.problems[0]
    assert not _edge_policy(world, tmp_path, cfg, hive).counts(ENTRY, KEY, "submit")


def test_edge_a_retyped_or_invalid_trust_turns_every_remote_off(world, tmp_path):
    from beadhive.bootstrap import attested_validation

    cfg = _edge_cfg(world, trust={BACKEND: {"type": "gh-actions", "mode": "sometimes"}})
    assert attested_validation.trust_inputs(cfg, {}).problems
    assert not _edge_policy(world, tmp_path, cfg).counts(ENTRY, KEY, "submit")


@pytest.mark.parametrize(
    "hive_work,field_name,value",
    [({"landing": "pr"}, "landing", "pr"), ({"validation": "loose"}, "validation", "loose")],
)
def test_edge_condition_13_is_the_hives_effective_config(
    world, hive, hive_work, field_name, value, tmp_path
):
    from beadhive import selective_validation

    entry, _repo = hive
    cfg = _edge_cfg(world, trust=_trust_dict(world))
    settings = selective_validation.hive_trust_settings(cfg, {**entry, "work": hive_work})
    assert getattr(settings, field_name) == value
    policy = _edge_policy(world, tmp_path, cfg, **{field_name: value})
    assert not policy.counts(ENTRY, KEY, "submit")


def test_edge_ttl_is_the_shorter_of_global_and_hive(world, hive):
    from beadhive import selective_validation

    entry, repo = hive
    cfg = _edge_cfg(world, trust=None)
    cfg["work"]["ledger_ttl"] = "PT6H"
    settings = selective_validation.hive_trust_settings(
        cfg, {**entry, "work": {"ledger_ttl": "P2D"}}
    )
    assert settings.ttl == dt.timedelta(hours=6)
    assert settings.repo == repo and settings.integration_branch == "main"


def test_edge_trusted_root_is_content_addressed(tmp_path):
    from beadhive.bootstrap import attested_validation

    root = b'{"mediaType": "planted"}\n'
    digest = hashlib.sha256(root).hexdigest()
    path = attested_validation.trusted_root_path(digest, home=tmp_path)
    assert path == tmp_path / "validation" / "trusted-roots" / f"{digest}.jsonl"
    material = attested_validation.FileTrustMaterial(home=tmp_path)
    assert material.trusted_root(digest) is None
    path.parent.mkdir(parents=True)
    path.write_bytes(root)
    assert material.trusted_root(digest) == root
    assert attested_validation.trusted_root_path("../etc", home=tmp_path) is None


# ---- the boundary read filter at selective_validation's exact-tree reuse seam -----------------


def _make_hive(workspace: Path, monkeypatch, world: World, name: str = "repo"):
    """Hive ``name`` with one commit under ``workspace`` (selected as GIT_WORKSPACE), and the
    world's runs made for its HEAD tree.  Fixed git identity and dates: two hives made this way
    have the same commit and tree."""
    from beadhive import registry

    repo = workspace / "github" / "org" / name
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    monkeypatch.setenv("GIT_WORKSPACE", str(workspace))
    entry = {"provider": "github", "org": "org", "repo": name}
    assert registry.hive_dir(entry) == repo
    (repo / "fixture.txt").write_text("fixture\n")
    _git(repo, "add", "fixture.txt")
    _git(repo, "commit", "-q", "-m", "fixture")
    world.tree = _git(repo, "rev-parse", "HEAD^{tree}")
    world.commit = _git(repo, "rev-parse", "HEAD")
    return entry, repo


@pytest.fixture
def hive(tmp_path, monkeypatch, world):
    from beadhive import host

    host.mint_if_needed()
    return _make_hive(tmp_path / "ws", monkeypatch, world)


def _plant(world: World, entry) -> None:
    """An accepted remote attestation of ``KEY`` at the hive's HEAD tree, in its store."""
    from beadhive import selective_validation

    root = selective_validation.hive_trust_settings({}, entry, create=True).validation_root
    store = AttestedStore(root, clock=lambda: NOW)
    decision = world.policy(recorder=store).attest(
        ENTRY, KEY, "submit", world.tree, CMD_HASH, world.run()
    )
    assert isinstance(decision, Accepted), decision


def _gate(world, entry, cfg, monkeypatch, *, phase, target_ref, record=False):
    from beadhive import selective_validation
    from beadhive.bootstrap import attested_validation

    real = _REAL_REUSE_FILTER
    material = Material({hashlib.sha256(world.root).hexdigest(): world.root})
    factory = keyless_factory(repo=world.repo, integration_branch="main")
    monkeypatch.setattr(
        attested_validation,
        "reuse_filter",
        lambda *a, **k: real(
            *a, clock=lambda: NOW, material=material, verifier_factory=factory, **k
        ),
    )
    ran: list[str] = []

    def runner(cmd):
        ran.append(cmd)
        if record:
            from beadhive import validation_ledger

            validation_ledger.record(entry, "HEAD", cmd, 0, cfg=cfg)
        return 0

    rc = selective_validation.run(
        entry,
        cfg,
        base_rev="HEAD",
        head_rev="HEAD",
        runner=runner,
        full=True,
        phase=phase,
        target_ref=target_ref,
    )
    return rc, ran


@pytest.mark.parametrize(
    "phase,target_ref",
    [
        ("check", "wt/bead/issue/bh-x"),
        ("submit", "refs/heads/wt/batch/g"),
        ("merge", "wt/bead/epic/bh-e"),
    ],
)
def test_accept_reuses_the_attestation_only_at_its_column(
    world, hive, monkeypatch, capsys, phase, target_ref
):
    entry, _repo = hive
    _plant(world, entry)
    rc, ran = _gate(
        world,
        entry,
        _edge_cfg(world, trust=_trust_dict(world)),
        monkeypatch,
        phase=phase,
        target_ref=target_ref,
    )
    assert rc == 0 and ran == ["just attest-docs"]
    assert "unit: remote attestation reused (gh-phase2 run" in capsys.readouterr().out


@pytest.mark.parametrize(
    "phase,target_ref",
    [
        ("merge", "main"),  # a standalone bead onto the integration branch: finish
        ("merge", "refs/heads/main"),
        ("merge", None),  # no target: finish
        ("molecule", "wt/bead/epic/bh-e"),
        ("merge", "wt/bead/issue/bh-x"),  # merge onto a non-container: finish
        ("submit", "wt/bead/epic/bh-e"),
        ("postland", "wt/bead/epic/bh-e"),
    ],
)
def test_the_read_filter_never_moves_an_attestation_to_another_column(
    world, hive, monkeypatch, phase, target_ref
):
    entry, _repo = hive
    _plant(world, entry)
    rc, ran = _gate(
        world,
        entry,
        _edge_cfg(world, trust=_trust_dict(world)),
        monkeypatch,
        phase=phase,
        target_ref=target_ref,
    )
    assert rc == 0 and sorted(ran) == ["just attest-docs", "just attest-unit"]


@pytest.mark.parametrize(
    "trust,reads",
    [(None, False), ("off", False), ("shadow", False), ("accept", True)],
)
def test_the_may_accept_pre_check_runs_before_the_integration_branch_is_read(
    world, monkeypatch, capsys, trust, reads
):
    """With no trust entry accepting at any column, the gate reads nothing else: not even
    ``config.integration_branch`` (which it would need to work out its own column)."""
    from beadhive import selective_validation
    from beadhive.bootstrap import attested_validation

    read: list[bool] = []

    def integration_branch(*_a):
        read.append(True)
        raise RuntimeError("integration branch read")

    monkeypatch.setattr(selective_validation.config, "integration_branch", integration_branch)
    cfg = _edge_cfg(world, trust=_trust_dict(world, mode=trust) if trust else None)
    assert attested_validation.may_accept_at(cfg, None) is reads
    assert selective_validation._attested_reuse({}, cfg, "submit", "wt/bead/issue/b") is None
    assert bool(read) is reads
    assert ("attested reuse unavailable" in capsys.readouterr().err) is reads


class _SubmitWorktree:
    """The worktree double a real single-bead ``bh work submit`` validation sees: the hive's
    own repository stands in for the clean clone, and every key command the evaluator hands
    its ``CheckoutKeyRunner`` is recorded instead of run."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.ran: list[str] = []
        self.target_refs: list[str | None] = []

    def _branch_sha(self, entry, branch):
        return _git(self.repo, "rev-parse", branch)

    def measuring_base(self, cfg, entry, bead, fork_of=None):
        return "main"

    def clone_for_branch(self, entry, branch):
        return self.repo

    def clean_checkout(self, entry, ref, cmd, **kwargs):
        self.ran.append(cmd)
        self.target_refs.append(kwargs.get("target_ref"))
        return 0


def _submit_api(worktree: _SubmitWorktree):
    """``impl__validate_submit_checkout``'s collaborators: the REAL ``selective_validation``
    (and through it the real read filter), doubles for telemetry and the console only."""
    from types import SimpleNamespace

    from beadhive import registry, selective_validation, validation_ledger

    return SimpleNamespace(
        worktree=worktree,
        selective_validation=selective_validation,
        config=SimpleNamespace(validate_cmd=lambda *a, **k: "just check"),
        registry=registry,
        validation_ledger=validation_ledger,
        validation_records=SimpleNamespace(running_runs=lambda *a, **k: []),
        otel=SimpleNamespace(
            count_validation=lambda *a, **k: None, record_validation_duration=lambda *a: None
        ),
        typer=SimpleNamespace(echo=lambda *a, **k: None, Exit=SystemExit),
        time=SimpleNamespace(perf_counter=lambda: 0),
        RETRYABLE_VALIDATION_EXIT=75,
        _vres=lambda rc: "pass",
        _hive=lambda entry: "hive",
    )


@pytest.mark.parametrize("trust", ["accept", "absent"])
def test_a_single_bead_submit_reaches_the_attested_read_path(
    world, hive, monkeypatch, capsys, trust
):
    """End to end through ``bh work submit``'s own validation call
    (``work_submission.impl__validate_submit_checkout``): with an accepted attestation planted
    for the bead's tree and a trust entry accepting at ``submit``, the submit's target (its own
    bead branch) puts the gate at the ``submit`` column, the attested store is read and the
    attested key is not run.  With no trust configured the same submit runs every key."""
    from beadhive import selective_validation, work_submission

    entry, repo = hive
    branch = "wt/bead/issue/bh-x"
    _git(repo, "branch", branch)
    _plant(world, entry)
    cfg = _edge_cfg(world, trust=_trust_dict(world) if trust == "accept" else None)
    real = _REAL_REUSE_FILTER
    material = Material({hashlib.sha256(world.root).hexdigest(): world.root})
    factory = keyless_factory(repo=world.repo, integration_branch="main")
    from beadhive.bootstrap import attested_validation

    boundaries: list[str] = []

    def reuse_filter(*a, **k):
        found = real(*a, clock=lambda: NOW, material=material, verifier_factory=factory, **k)
        if found is not None:
            boundaries.append(found.boundary)
        return found

    monkeypatch.setattr(attested_validation, "reuse_filter", reuse_filter)
    seen: list[str | None] = []
    real_run = selective_validation.run

    def run(*a, **k):
        seen.append(k.get("target_ref"))
        return real_run(*a, **k)

    monkeypatch.setattr(selective_validation, "run", run)
    worktree = _SubmitWorktree(repo)
    work_submission.impl__validate_submit_checkout(
        _submit_api(worktree), entry, branch, cfg, bead="bh-x"
    )
    assert seen == [branch]
    assert set(worktree.target_refs) == {branch}
    out = capsys.readouterr().out
    if trust == "accept":
        assert boundaries == ["submit"]
        assert worktree.ran == ["just attest-docs"]
        assert "unit: remote attestation reused (gh-phase2 run" in out
        assert "verified at submit" in out
    else:
        assert boundaries == []
        assert sorted(worktree.ran) == ["just attest-docs", "just attest-unit"]
        assert "remote attestation reused" not in out


def test_accept_only_for_listed_keys_at_reuse(world, hive, monkeypatch):
    entry, _repo = hive
    _plant(world, entry)
    cfg = _edge_cfg(world, trust=_trust_dict(world, accept_keys=["docs"]))
    _rc, ran = _gate(world, entry, cfg, monkeypatch, phase="check", target_ref="wt/bead/issue/b")
    assert sorted(ran) == ["just attest-docs", "just attest-unit"]


def test_shadow_gates_still_run_locally(world, hive, monkeypatch):
    entry, _repo = hive
    _plant(world, entry)
    cfg = _edge_cfg(world, trust=_trust_dict(world, mode="shadow"))
    _rc, ran = _gate(world, entry, cfg, monkeypatch, phase="check", target_ref="wt/bead/issue/b")
    assert sorted(ran) == ["just attest-docs", "just attest-unit"]


def test_reuse_at_use_fails_once_the_validator_is_no_longer_allow_listed(world, hive, monkeypatch):
    entry, _repo = hive
    _plant(world, entry)
    cfg = _edge_cfg(world, trust=_trust_dict(world, validator_digests=["f" * 64]))
    _rc, ran = _gate(world, entry, cfg, monkeypatch, phase="check", target_ref="wt/bead/issue/b")
    assert "just attest-unit" in ran


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


_VOLATILE = re.compile(r"[0-9]+\.[0-9]+s\b|run-[0-9a-f]{32}|[0-9a-f]{32}")


def _shape(snapshot: dict[str, bytes]) -> list[str]:
    """The written paths, with the per-run ids and timings that differ between any two runs
    normalised away."""
    return sorted(_VOLATILE.sub("<v>", path) for path in snapshot)


@pytest.mark.parametrize(
    "trust",
    [None, "off", "accept-elsewhere"],
    ids=["absent", "mode-off", "accept-at-merge-only"],
)
def test_trust_off_receipt_identity(world, hive, tmp_path, monkeypatch, capsys, trust):
    """Trust off is today's gate.  Two identical hives (same commit and tree), each with an
    attested record planted: one gated with no trust or routing at all (today), one under the
    trust configuration.  The same output (receipt digests and every key line), the same keys
    run, the same records written (paths, up to per-run ids), and the attested store neither
    read into a decision nor written."""
    from beadhive import private_paths

    baseline_cfg = _edge_cfg(world, trust=None)
    del baseline_cfg["work"]["validation_routing"]
    if trust is None:
        cfg = _edge_cfg(world, trust=None)
    elif trust == "off":
        cfg = _edge_cfg(world, trust=_trust_dict(world, mode="off"))
    else:
        cfg = _edge_cfg(world, trust=_trust_dict(world, accept_at=["merge"]))
    outcomes = []
    for (entry, repo), config in (
        (hive, baseline_cfg),
        (_make_hive(tmp_path / "ws", monkeypatch, world, "twin"), cfg),
    ):
        _plant(world, entry)
        root = private_paths.git_private_root(repo)
        attested = _snapshot(root / "validation" / ATTESTED_DIR)
        before = _snapshot(root)
        rc, ran = _gate(
            world,
            entry,
            config,
            monkeypatch,
            phase="check",
            target_ref="wt/bead/issue/b",
            record=True,
        )
        out = capsys.readouterr()
        written = {k: v for k, v in _snapshot(root).items() if before.get(k) != v}
        assert _snapshot(root / "validation" / ATTESTED_DIR) == attested
        assert not (root / "validation" / TRUST_REPORTS_DIR).exists()
        outcomes.append((rc, ran, _VOLATILE.sub("<v>", out.out), out.err, _shape(written)))
    assert outcomes[0] == outcomes[1]
    rc, ran, _out, _err, written = outcomes[0]
    assert rc == 0 and sorted(ran) == ["just attest-docs", "just attest-unit"]
    assert any("verdicts" in path for path in written)  # the comparison has records in it


def test_an_accepted_reuse_writes_nothing_to_the_local_ledger(world, hive, monkeypatch):
    """Routing ADR D4's invariant: an accepted remote result is no runs/, verdicts/ or carried/
    record, and the local ledger still says absent for the key."""
    from beadhive import private_paths, validation_ledger
    from beadhive.modules.work.domain.impact import AttestKey

    entry, repo = hive
    _plant(world, entry)
    root = private_paths.git_private_root(repo)
    _rc, ran = _gate(
        world,
        entry,
        _edge_cfg(world, trust=_trust_dict(world)),
        monkeypatch,
        phase="check",
        target_ref="wt/bead/issue/b",
    )
    assert "just attest-unit" not in ran
    unit = AttestKey(KEY, f"just attest-{KEY}", selectors={})
    assert validation_ledger.key_verdict(entry, "HEAD", unit).state == "absent"
    validation = root / "validation"
    assert not (validation / "verdicts" / world.tree / f"{CMD_HASH}.json").exists()
    assert not (validation / "carried" / world.tree / f"{CMD_HASH}.json").exists()
    assert not any(
        b"just attest-unit" in path.read_bytes()
        for path in (validation / "runs").rglob("*")
        if path.is_file()
    )


# ---- run binding and the recorder, named ----------------------------------------------------


def test_a_pre_claimed_attestation_artifact_from_another_run_never_counts(world):
    """A candidate shard can pre-claim the artifact name ``attestation`` and fill it with a
    GENUINE attestation and bundle of the same tree from an earlier run (no shard holds
    ``id-token``, so it cannot sign one of its own).  The certificate binds the earlier run,
    and the seam binds the signed run to the route ledger's: it never counts."""
    earlier = world.run(claims_run=(4242, 1))  # signed by the earlier run 4242
    current = world.run()  # the route ledger's run
    replayed = RemoteResult(
        ref=current.ref,
        verdicts=current.verdicts,
        attestation=earlier.attestation,
        bundle=earlier.bundle,
        corr=current.corr,
    )
    recorded = Recorded()
    decision = _attest(world.policy(recorder=recorded), replayed)
    assert isinstance(decision, Advisory) and "run-binding" in decision.reason
    (report,) = recorded.reports
    assert report.check("verified").ok  # genuine signature, genuine tree: only the run differs
    assert not report.check("run-binding").ok


def test_an_acceptance_that_cannot_be_recorded_is_advisory(world):
    class Broken:
        def record(self, report):
            raise OSError("read-only store")

    decision = _attest(world.policy(recorder=Broken()), world.run())
    assert isinstance(decision, Advisory) and "could not be written" in decision.reason


def test_may_shadow_at_reads_only_shadow_at_of_a_live_mode():
    from beadhive.bootstrap import attested_validation as av

    def cfg(rule):
        return {"work": {"validation_trust": {"e": rule}}}

    on = {"mode": "shadow", "shadow_at": ["finish-exact"]}
    assert av.may_shadow_at(cfg(on), "finish-exact") is True
    assert av.may_shadow_at(cfg(on), None) is True
    assert av.may_shadow_at(cfg(on), "submit") is False
    assert av.may_shadow_at(cfg({**on, "mode": "accept"}), "finish-exact") is True
    assert av.may_shadow_at(cfg({**on, "mode": "off"}), "finish-exact") is False
    assert av.may_shadow_at(cfg({"mode": "accept", "accept_at": ["submit"]}), None) is False
    assert av.may_shadow_at({"work": {}}, None) is False
    assert av.may_shadow_at({}, "finish-exact") is False
