"""``on_remote_red`` in the routed gate's wait (trust ADR Amendment RR, delta 2).

Against the in-memory ``FakeRemoteBackend`` (extended here to write each shard's ``verdict-v2``
and to hand back a planted signed document), a real route ledger in a temporary directory, a
trust seam that evaluates the planted document, and an injected clock and sleeper: no network,
no real GitHub run, no wall-clock wait.  Planted dummy values only.

| Case | Outcome | Tests |
|---|---|---|
| Setting absent or ``local`` | byte-identical: the red reruns locally, nothing new is read or
  recorded | ``test_absent_and_local_are_todays_path`` |
| ``fail``, signed and fenced decided red | the gate fails at once naming the remote run; no
  local run of that key; its report and shard records are kept |
  ``test_fail_with_a_decided_red_fails_the_key_at_once`` |
| ``fail`` with an error, vacuous, unfenced, unsigned or not-decided result | as ``local``, and
  nothing is recorded | ``test_fail_with_a_red_that_is_not_decided_behaves_as_local`` |
| Per-key override | that key only | ``test_a_per_key_override_applies_to_that_key_only`` |
| Fail-fast | stops a re-routed key before its local run, and the runs still waiting |
  ``test_fail_fast_*`` |
| ``release-exact`` | unchanged under ``fail`` | ``test_release_exact_is_unchanged_under_fail`` |
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from beadhive.modules.config.contracts import ValidationRoutingConfig
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.route_ledger import RouteLedger
from beadhive.modules.work.application.trust_policy import (
    TrustCheck,
    TrustReport,
    expected_checks,
)
from beadhive.modules.work.application.validation_router import (
    Candidate,
    GateKey,
    Pacing,
    RouterIO,
    ValidationRouter,
)
from beadhive.modules.work.contracts.remote_backend import RemoteVerdict, RunRef
from beadhive.modules.work.domain.remote_attestation import command_hash

TREE = "a" * 40
COMMIT = "b" * 40
BEAD = "bh-x"
REPOSITORY = "example/example"
CANDIDATE = Candidate(tree=TREE, commit=COMMIT, bead=BEAD)
NEVER_BLOCKS = "a remote red never blocks — running locally"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key(name: str) -> GateKey:
    return GateKey(name, command_hash(f"just attest-{name}"))


@dataclass
class SignedFake(FakeRemoteBackend):
    """The fake, plus what a signed run adds: each shard's ``verdict-v2`` file in its verdict
    artifact, and a key attestation folded from the fetched shards as the writer folds them.

    ``exit_codes`` overrides a failing shard's exit code; ``signed`` overrides fields of the
    signed document; ``unsigned`` hands back no signed material."""

    exit_codes: dict = field(default_factory=dict)
    signed: dict = field(default_factory=dict)
    unsigned: bool = False
    material_calls: list = field(default_factory=list)
    _last: dict = field(default_factory=dict)

    def fetch(self, ref: RunRef) -> list[RemoteVerdict]:
        out = []
        for verdict in super().fetch(ref):
            body = dict(verdict.verdict)
            if verdict.shard.label in self.exit_codes:
                body["exit_code"] = self.exit_codes[verdict.shard.label]
            report = verdict.junit_paths[0]
            v2 = {
                "outcome": body["outcome"],
                "exit_code": body["exit_code"],
                "junit": [report.name],
                "junit_sha256": {report.name: _sha(report.read_bytes())},
            }
            path = (
                report.parent.parent / verdict.shard.name / f"verdict-v2-{verdict.shard.label}.json"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(v2, sort_keys=True), encoding="utf-8")
            out.append(
                RemoteVerdict(verdict.shard, body, verdict.junit_paths, verdict.problems, path)
            )
        self._last[ref.ref] = out
        return out

    def signed_material(self, ref: RunRef, key: str):
        self.material_calls.append(key)
        if self.unsigned:
            return None, None
        mine = sorted(
            (v for v in self._last[ref.ref] if v.shard.key == key), key=lambda v: v.shard.index
        )
        failing = [v for v in mine if v.verdict["outcome"] == "fail"]
        document = {
            "producer": {"backend": self.name, "type": "gh-actions"},
            "outcome": "fail" if failing else "pass",
            "exit_code": failing[0].verdict["exit_code"] if failing else 0,
            "problems": [],
            "shards": {
                "count": mine[0].shard.count,
                "verdict_sha256": [_sha(v.verdict_v2.read_bytes()) for v in mine],
            },
            "junit": {"expected": True, "tests": len(mine), "failed": len(failing), "errors": 0},
            **self.signed,
        }
        bundle = self.workdir / "bundle.json"
        return document, bundle


class Trust:
    """Counts every remote entry; ``evaluate`` reports the planted document: every expected
    check ok but the outcome's (``green``, ``shard-verdicts``) and any named in ``failing``;
    ``policy`` answers ``remote_red_policy`` (``None``: the seam has no such method)."""

    trust: dict = {}
    problems: tuple = ()

    def __init__(self, policy: dict | None = None, *, failing: dict | None = None) -> None:
        self.policy = policy
        self.failing = failing or {}
        self.evaluated: list[str] = []
        if policy is None:
            self.remote_red_policy = None  # type: ignore[assignment]

    def counts(self, entry, key, boundary) -> bool:
        return True

    def remote_red_policy(self, name: str, key: str) -> str:
        assert self.policy is not None
        return self.policy.get(key, self.policy.get("*", "local"))

    def evaluate(self, entry, key, boundary, tree, cmd_hash, result):
        self.evaluated.append(key)
        document = result.attestation
        bad = {"green": "outcome 'fail'", "shard-verdicts": "the fetched shards are red"}
        if document is None:
            bad["signed"] = "the run is not signed (no attestation or bundle)"
        bad.update(self.failing)
        checks = tuple(
            TrustCheck(name, name not in bad, bad.get(name, "holds"))
            for name in expected_checks(boundary)
        )
        verified = SimpleNamespace(attestation=document) if document is not None else None
        return TrustReport(
            entry, key, boundary, tree, cmd_hash, "accept", checks, verified=verified
        )

    def attest(self, *args):  # pragma: no cover - a red is never attested
        raise AssertionError("a remote red is never attested")


class Clock:
    def __init__(self, fakes) -> None:
        self.now = 0.0
        self.fakes = fakes

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        for fake in self.fakes:
            for run in list(fake._runs.values()):
                fake.advance(run.ref)


@dataclass
class Recorded:
    reports: list = field(default_factory=list)
    shards: list = field(default_factory=list)
    lines: list = field(default_factory=list)


def router(tmp_path, trust, *fakes, boundary="submit", shards=None):
    entries = [
        {"name": fake.name, "type": "gh-actions", "repository": REPOSITORY, "shards": shards or {}}
        for fake in fakes
    ]
    table = ValidationRoutingConfig.model_validate(
        {"enabled": True, "backends": [*entries, {"name": "loc", "type": "local"}]}
    )
    clock = Clock(fakes)
    seen = Recorded()
    io = RouterIO(
        backends={fake.name: fake for fake in fakes},
        clock=clock,
        sleep=clock.sleep,
        echo=seen.lines.append,
        warn=seen.lines.append,
        pacing=Pacing(first_delay=1, factor=1, max_delay=1, find_within=5),
        record_report=seen.reports.append,
        store_shards=lambda name, verdicts: seen.shards.append((name, list(verdicts))),
    )
    ledger = RouteLedger(tmp_path / "routes", now=lambda: 1000.0)
    return ValidationRouter(table, trust, ledger, io, boundary=boundary), seen


class LocalRuns:
    def __init__(self) -> None:
        self.ran: list[str] = []

    def __call__(self, name: str) -> int:
        self.ran.append(name)
        return 0


def fake(tmp_path, name="gh", **kw) -> SignedFake:
    return SignedFake(workdir=tmp_path / name, repository=REPOSITORY, name=name, **kw)


ECVN5W = frozenset({"stateful-4-of-6"})


def _run(tmp_path, trust, **kw):
    backend = fake(tmp_path, failing=kw.pop("failing", ECVN5W), **kw)
    r, seen = router(tmp_path, trust, backend, shards={"stateful": 6})
    gate = r.start([key("stateful")], CANDIDATE)
    runs = LocalRuns()
    out = gate.finish(runs)
    return out, runs, seen, backend


# ---- absent / local: byte-identical ------------------------------------------------------------


def test_absent_and_local_are_todays_path(tmp_path):
    results = []
    for name, trust in (
        ("absent", Trust(None)),
        ("local", Trust({"*": "local"})),
        ("override-local", Trust({"*": "local", "stateful": "local"})),
    ):
        out, runs, seen, backend = _run(tmp_path / name, trust)
        assert out == {"stateful": 0} and runs.ran == ["stateful"]  # it reran locally
        assert backend.material_calls == [] and trust.evaluated == []  # nothing new was read
        assert seen.reports == [] and seen.shards == []  # nothing new was recorded
        (red,) = [line for line in seen.lines if "remote red" in line]
        assert red == (f"  ✗ stateful: remote red on gh (a shard failed); {NEVER_BLOCKS}")
        results.append(seen.lines)
    assert results[0] == results[1] == results[2]


class Sharing(Trust):
    """A seam whose entry shares results (trust ADR Amendment PE)."""

    def __init__(self, policy, *, shares: bool = True) -> None:
        super().__init__(policy)
        self._shares = shares

    def shares(self, entry, boundary) -> bool:
        return self._shares and boundary in ("submit", "merge")


@pytest.mark.parametrize("policy", ["local", "fail"])
def test_a_sharing_entry_keeps_an_undecided_gate_reds_shard_records(tmp_path, policy):
    out, runs, seen, _backend = _run(tmp_path, Sharing({"*": policy}), unsigned=True)
    assert out == {"stateful": 0} and runs.ran == ["stateful"]  # the gate is unchanged
    ((entry, verdicts),) = seen.shards
    assert entry == "gh" and len(verdicts) == 6


def test_an_entry_that_does_not_share_keeps_nothing_new(tmp_path):
    _out, _runs, seen, _backend = _run(tmp_path, Sharing({"*": "local"}, shares=False))
    assert seen.shards == [] and seen.reports == []


# ---- fail and a decided red ----------------------------------------------------------------------


def test_fail_with_a_decided_red_fails_the_key_at_once(tmp_path):
    out, runs, seen, backend = _run(tmp_path, Trust({"stateful": "fail"}))
    assert out == {"stateful": 1}  # the signed exit code: a red, never unknown
    assert runs.ran == []  # no local run of the key
    (line,) = [line for line in seen.lines if "decided remote red" in line]
    run = backend._runs[next(iter(backend._runs))]
    url = f"https://github.com/{REPOSITORY}/actions/runs/{run.run_id}"
    assert f"run {run.run_id} ({url})" in line
    assert "exit 1 in stateful-4-of-6" in line
    assert "failing tests: fake::stateful-4-of-6" in line
    assert "on_remote_red fail: the gate fails, no local run" in line
    # Its trust report names the policy, and its shard records are stored (delta 3).
    (report,) = seen.reports
    assert report.remote_red_policy == "fail" and report.key == "stateful"
    ((entry, verdicts),) = seen.shards
    assert entry == "gh" and len(verdicts) == 6


def _not_decided(tmp_path, **kw):
    trust = Trust({"*": "fail"}, failing=kw.pop("trust_failing", None))
    out, runs, seen, backend = _run(tmp_path, trust, **kw)
    assert out == {"stateful": 0} and runs.ran == ["stateful"]  # as local: it reran locally
    assert seen.reports == [] and seen.shards == []  # a red found not decided records neither
    (line,) = [line for line in seen.lines if "remote red" in line]
    assert "not a decided red" in line and "running locally" in line
    return line


@pytest.mark.parametrize(
    ("case", "kw", "item"),
    [
        ("unfenced", {"trust_failing": {"fence": "the run was unfenced"}}, "item 2"),
        ("unsigned", {"unsigned": True}, "item 2"),
        (
            "a validator digest not allow-listed",
            {"trust_failing": {"verified": "digest"}},
            "item 2",
        ),
        (
            "signed by another producer",
            {"signed": {"producer": {"backend": "x", "type": "gh-actions"}}},
            "item 1",
        ),
        (
            "an error beside the red (a missing shard)",
            {"missing": frozenset({"stateful-2-of-6"})},
            "item 4",
        ),
        ("signed problems", {"signed": {"problems": ["stateful-2-of-6: lost"]}}, "item 3"),
        ("exit 75", {"exit_codes": {"stateful-4-of-6": 75}}, "item 3"),
        ("a death by signal", {"exit_codes": {"stateful-4-of-6": 137}}, "item 3"),
        (
            "vacuous merged report",
            {"signed": {"junit": {"expected": True, "tests": 6, "failed": 0, "errors": 0}}},
            "item 8",
        ),
    ],
)
def test_fail_with_a_red_that_is_not_decided_behaves_as_local(tmp_path, case, kw, item):
    line = _not_decided(tmp_path, **kw)
    assert f"({item}:" in line, (case, line)


class RaisingTrust(Trust):
    def evaluate(self, *args):
        raise RuntimeError("a planted seam bug")


def test_an_evaluation_that_raises_decides_nothing_and_runs_locally(tmp_path):
    out, runs, seen, _backend = _run(tmp_path, RaisingTrust({"*": "fail"}))
    assert out == {"stateful": 0} and runs.ran == ["stateful"] and seen.reports == []
    assert any("(item 2: the red could not be evaluated (RuntimeError))" in x for x in seen.lines)


def test_a_leg_split_key_is_never_decided_and_nothing_is_read(tmp_path):
    backend = fake(tmp_path, failing=frozenset({"rust-1-of-1"}))
    trust = Trust({"*": "fail"})
    r, seen = router(tmp_path, trust, backend)
    gate = r.start([key("rust")], CANDIDATE)
    runs = LocalRuns()
    assert gate.finish(runs) == {"rust": 0} and runs.ran == ["rust"]
    assert backend.material_calls == [] and trust.evaluated == []
    assert any("(item leg-split:" in line for line in seen.lines)


# ---- per-key override and fail-fast ------------------------------------------------------------


def _two_keys(tmp_path, policy):
    backend = fake(tmp_path, failing=frozenset({"stateful-4-of-6", "unit-1-of-1"}))
    r, seen = router(tmp_path, Trust(policy), backend, shards={"stateful": 6})
    return r.start([key("unit"), key("stateful")], CANDIDATE), seen


def test_a_per_key_override_applies_to_that_key_only(tmp_path):
    gate, seen = _two_keys(tmp_path, {"*": "local", "stateful": "fail"})
    runs = LocalRuns()
    assert gate.finish(runs) == {"stateful": 1, "unit": 0}
    assert runs.ran == ["unit"]  # unit is local: its red reran; stateful's did not
    assert any(f"unit: remote red on gh (a shard failed); {NEVER_BLOCKS}" in x for x in seen.lines)


def test_fail_fast_stops_a_rerouted_key_before_its_local_run(tmp_path):
    gate, _seen = _two_keys(tmp_path, {"*": "local", "stateful": "fail"})
    stopped_after: list[str] = []  # the caller's fail-fast, set through the hook
    runs = LocalRuns()
    out = gate.finish(
        runs, stopped=lambda: bool(stopped_after), on_red=lambda n, _rc: stopped_after.append(n)
    )
    assert stopped_after == ["stateful"]
    assert out == {"stateful": 1, "unit": None} and runs.ran == []


@dataclass
class StuckFake(SignedFake):
    """A run that starts and never completes."""

    def advance(self, ref: RunRef) -> None:
        run = self._run(ref)
        if run.step < 2:
            super().advance(ref)


def test_fail_fast_stops_the_remote_runs_still_waiting_inside_the_wait(tmp_path):
    red = fake(tmp_path, "gh-a", failing=ECVN5W)
    slow = StuckFake(workdir=tmp_path / "gh-b", repository=REPOSITORY, name="gh-b")
    table = ValidationRoutingConfig.model_validate(
        {
            "enabled": True,
            "backends": [
                {
                    "name": "gh-a",
                    "type": "gh-actions",
                    "repository": REPOSITORY,
                    "shards": {"stateful": 6},
                    "accepts": {"keys": ["stateful"]},
                },
                {
                    "name": "gh-b",
                    "type": "gh-actions",
                    "repository": REPOSITORY,
                    "accepts": {"keys": ["docs"]},
                },
                {"name": "loc", "type": "local"},
            ],
        }
    )
    clock = Clock([red, slow])
    lines: list[str] = []
    io = RouterIO(
        backends={"gh-a": red, "gh-b": slow},
        clock=clock,
        sleep=clock.sleep,
        echo=lines.append,
        warn=lines.append,
        pacing=Pacing(first_delay=1, factor=1, max_delay=1, find_within=5),
    )
    ledger = RouteLedger(tmp_path / "routes", now=lambda: 1000.0)
    gate = ValidationRouter(table, Trust({"*": "fail"}), ledger, io, boundary="submit").start(
        [key("stateful"), key("docs")], CANDIDATE
    )
    assert {remote.backend.name for remote in gate.remote} == {"gh-a", "gh-b"}
    stopped_after: list[str] = []
    runs = LocalRuns()
    out = gate.finish(
        runs, stopped=lambda: bool(stopped_after), on_red=lambda n, _rc: stopped_after.append(n)
    )
    assert out == {"stateful": 1, "docs": None} and runs.ran == []
    assert slow.cancels == 1  # the run still waiting was stopped at once, not waited on
    assert any("remote gate run(s) stopped: fail-fast" in line for line in lines)


# ---- release-exact: never consulted -------------------------------------------------------------


def test_release_exact_is_unchanged_under_fail(tmp_path):
    backend = fake(tmp_path, failing=ECVN5W)
    trust = Trust({"*": "fail"})
    r, seen = router(tmp_path, trust, backend, boundary="release-exact", shards={"stateful": 6})
    gate = r.start(
        [key("stateful")], Candidate(tree=TREE, commit=COMMIT, bead=BEAD, release=COMMIT)
    )
    runs = LocalRuns()
    assert gate.finish(runs) == {"stateful": 0} and runs.ran == ["stateful"]
    assert backend.material_calls == [] and trust.evaluated == [] and seen.reports == []
    assert any(
        f"stateful: remote red on gh (a shard failed); {NEVER_BLOCKS}" in x for x in seen.lines
    )


# ---- the caller's hook: fail-fast set inside the wait -------------------------------------------


class _HookGate:
    """A routed gate whose wait decides ``stateful`` red under fail, then answers ``unit`` the
    way ``finish`` does: not run once the caller's fail-fast is set, else run locally."""

    def __init__(self) -> None:
        self.unit_ran = False

    def finish(self, run_local, stopped, on_red=None):
        assert on_red is not None
        on_red("stateful", 1)
        if stopped():
            return {"stateful": 1, "unit": None}
        self.unit_ran = True
        return {"stateful": 1, "unit": run_local("unit")}

    def retry_local(self, _name, rc, _rerun):
        return rc


@pytest.mark.parametrize("fail_fast", [True, False])
def test_the_gate_sets_its_fail_fast_from_a_red_decided_inside_the_wait(monkeypatch, fail_fast):
    from beadhive import selective_validation

    monkeypatch.setattr(selective_validation, "historical_costs", lambda *_a: {})
    keys = {
        name: SimpleNamespace(name=name, cmd=f"just attest-{name}", policy="required")
        for name in ("stateful", "unit")
    }
    gate, ran = _HookGate(), []
    rc = selective_validation._run_keys(
        None,
        {},
        lambda cmd: ran.append(cmd) or 0,
        by_name=keys,
        names=[],
        active_keys=list(keys.values()),
        outcomes={},
        unaffected_run=dict.fromkeys(keys, False),
        fail_fast=fail_fast,
        stopped_after="",
        precheck_red=False,
        validation_started=0.0,
        gate=gate,
    )
    assert rc == 1  # the decided red blocks the gate either way
    assert gate.unit_ran is (not fail_fast)
    assert ran == ([] if fail_fast else ["just attest-unit"])
