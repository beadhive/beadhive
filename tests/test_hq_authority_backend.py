"""Production port/CLI against real SSH-signed commits and enforced bare HQ."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import config, host, hosts
from beadhive import host_heartbeat as hb
from beadhive import hq_authority_guard as guard
from beadhive.cli import app
from beadhive.hq_control_plane import (
    ControlPlaneError,
    GitControlPlane,
    bind_broker,
    candidate_ref,
    fingerprint,
    install_guard,
    registration_ref,
)
from harness import worker_exit
from harness.shared_build import once_per_worker
from harness.short_socket_dir import short_socket_dir

# The stale-takeover HQ runs its operator plane on one timeline that lags the real clock by this
# much, from provisioning onward. The pre-receive hook reads the real clock, so a receipt with a
# lease shorter than the lag is already aged when it is accepted, while every first_seen, grant
# and authority issued_at the plane stamps still comes from the same (lagged) timeline.
STALE_TIMELINE_LAG_S = 31
# A prepared HQ's hive policy and authority grant are valid this long from its build.
PREPARED_VALIDITY_S = 3600
#: First element of a prepared HQ's ``once_per_worker`` key: (PREPARED_HQ, kind, prefixes, stale).
PREPARED_HQ = "prepared-hq"

# frame_process spawns hq_frame_sandbox.__file__ (a script inside the checkout): a whole-tree read.
pytestmark = pytest.mark.reads_repo(paths=["**"])


def frame_process(b, code, *args):
    from beadhive import hq_frame_sandbox

    return subprocess.run(
        [
            sys.executable,
            hq_frame_sandbox.__file__,
            "--server-root",
            str(b["remote"]),
            "--broker-dir",
            str(b["broker_dir"]),
            "--frame-home",
            str(b["frame_home"]),
            "--deny-file",
            str(b["operator"]),
            "--writable-path",
            str(b["repo"]),
            "--frame-env-file",
            str(b["frame_env"]),
            "--",
            sys.executable,
            "-c",
            code,
            str(b["repo"]),
            str(b["runtime"]),
            *map(str, args),
        ],
        cwd=b["repo"],
        capture_output=True,
        text=True,
        timeout=40,
    )


def publish_result(b, lease):
    code = """
import sys, os
from pathlib import Path
from beadhive.host_heartbeat import HeartbeatLease
from beadhive.hq_control_plane import GitControlPlane
lease = HeartbeatLease.model_validate_json(sys.argv[3])
plane = GitControlPlane(Path(sys.argv[1]),
                       authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
print(plane.heartbeat(lease, signing_key=sys.argv[2]))
"""
    return frame_process(b, code, lease.model_dump_json(exclude_none=True))


def publish(b, lease):
    result = publish_result(b, lease)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def git(repo, *args, data=None, check=True):
    result = subprocess.run(
        ["git", "-c", "protocol.ext.allow=always", *args],
        cwd=repo,
        input=data,
        capture_output=True,
        text=True,
    )
    if check:
        assert result.returncode == 0, result.stderr
    return result.stdout.strip() if check else result


def key(path):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    return path.with_suffix(".pub").read_text().strip()


class _PreparedHq:
    """One fully provisioned enforced HQ, snapshotted once and restored in place per test.

    Generating keys, installing the guard, binding brokers, granting an authority and signing the
    registration evidence dominate the cost of each test, and none of it depends on the test.
    The prepared tree is built once per worker and parameterisation (:func:`prepared_hqs`), then
    copied back over a fixed live root before every test (paths embedded in git config, anchors
    and the broker stay valid).
    """

    def __init__(self, root: Path, prefixes: tuple[str, ...], stale: bool):
        self.root = root
        self.built_at = time.time()
        lag = STALE_TIMELINE_LAG_S if stale else 0
        self.clock = (lambda: time.time() - lag) if lag else time.time
        self.live = root / "live"
        self.snap = root / "snap"
        self.values = self._build(prefixes, stale)

    def _build(self, prefixes, stale):
        tmp_path = self.live
        tmp_path.mkdir()
        remote, repo = tmp_path / "hq.git", tmp_path / "client-one"
        repo.mkdir()
        git(repo, "init", "--bare", "-q", "-b", "main", str(remote))
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.name", "Fixture")
        git(repo, "config", "user.email", "fixture@example.invalid")
        git(repo, "remote", "add", "origin", str(remote))
        (repo / "unchanged").write_text("main history stays unchanged")
        git(repo, "add", "unchanged")
        git(repo, "commit", "-qm", "initial")
        git(repo, "push", "-q", "origin", "main")
        op_repo = tmp_path / "operator-client"
        git(repo, "clone", "-q", str(remote), str(op_repo))
        git(op_repo, "config", "user.name", "Operator")
        git(op_repo, "config", "user.email", "operator@example.invalid")
        operator, runtime = tmp_path / "operator", tmp_path / "runtime"
        operator_public, runtime_public = key(operator), key(runtime)
        digest = install_guard(
            op_repo,
            operator_public,
            "recovery-generation-one",
            confirm_server_custody=True,
            hive_policies={
                prefix: {
                    "config_revision": "config-one",
                    "config_head": "",
                    "valid_until": time.time() + PREPARED_VALIDITY_S,
                    "requires": {"isolation": "kvm"},
                    "evict_after_s": 1 if stale else 900,
                }
                for prefix in prefixes
            },
        )
        # AF_UNIX paths cap at 107 bytes; tmp_path can be far longer (bh-qdeecs).
        broker_dir = short_socket_dir()
        broker_dir.chmod(0o755)
        endpoint = broker_dir / "git.sock"
        broker = self.start_broker(remote, endpoint, self.root / "build-broker.log")
        try:
            frame_anchor = bind_broker(repo, remote, endpoint, digest, role="frame")
            op_anchor = bind_broker(op_repo, remote, endpoint, digest, role="operator")
            frame_home = tmp_path / "frame-home"
            frame_home.mkdir()
            frame_env = tmp_path / "frame-env.json"
            frame_env.write_text(
                json.dumps(
                    {
                        "PYTHONPATH": str(Path(hb.__file__).parents[1]),
                        "FRAME_AUTHORITY_ANCHOR": str(frame_anchor),
                    }
                )
            )
            values = dict(
                repo=repo,
                op_repo=op_repo,
                frame_home=frame_home,
                frame_env=frame_env,
                frame_anchor=frame_anchor,
                op_anchor=op_anchor,
                remote=remote,
                operator=operator,
                runtime=runtime,
                operator_public=operator_public,
                public=runtime_public,
                digest=digest,
                tmp=tmp_path,
                broker_dir=broker_dir,
                endpoint=endpoint,
            )
            with pytest.MonkeyPatch.context() as patch:
                self.patch_host(patch, values)
                self.provision(values)
        finally:
            broker.terminate()
            broker.wait(timeout=5)
            worker_exit.discard(broker)
        endpoint.unlink(missing_ok=True)
        subprocess.run(["cp", "-a", str(self.live), str(self.snap)], check=True)
        return values

    @staticmethod
    def start_broker(remote, endpoint, log_path):
        """Start the HQ's Git broker on ``endpoint``. It is stopped at worker exit too
        (:func:`harness.worker_exit.stop_process_at_exit`), so a worker that never reaches its
        fixture's teardown cannot leak it; an owner that stops it calls ``worker_exit.discard``."""
        with log_path.open("w") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(remote / "bh-git-broker.py"),
                    "serve",
                    str(remote),
                    str(endpoint),
                ],
                stdout=log,
                stderr=log,
            )
        worker_exit.stop_process_at_exit(process)
        for _ in range(100):
            if endpoint.exists() or process.poll() is not None:
                break
            time.sleep(0.01)
        if not endpoint.exists():
            process.terminate()  # a broker that never bound must not outlive the failed start
            process.wait(timeout=5)
            worker_exit.discard(process)
        assert endpoint.exists(), "Git broker failed to start"
        return process

    @staticmethod
    def patch_host(patch, values):
        anchor = {"hq": {"authority_anchor": str(values["op_anchor"])}}
        patch.setattr(config, "load", lambda: anchor)
        patch.setattr(config, "load_host", lambda: anchor)
        patch.setattr(config, "hq_dir", lambda: values["op_repo"])
        patch.setattr(config, "home", lambda: values["tmp"] / "home")
        patch.setattr(host, "host_id", lambda: "host-one")
        patch.setattr(host, "signing_key", lambda: str(values["runtime"]))

    def provision(self, values):
        repo, op_repo = values["repo"], values["op_repo"]
        release = {"id": "release-one", "digest": "sha256:" + "1" * 64}
        caps = {
            "isolation": "kvm",
            "trust_zone": "self-hosted",
            "arch": "x86_64",
            "harnesses": ["codex"],
            "max_sessions": 2,
        }
        manifest = hosts.HostManifest(
            host_id="host-one",
            frame_id="frame-one",
            instance_ref="vm-one",
            release=release,
            capabilities=caps,
            os="linux",
            arch="x86_64",
            label="one",
            role="executor",
            identity={"kind": "none"},
        )
        hosts.save(repo, manifest)
        authority = hb.ObservationAuthority(
            "frame-one",
            "host-one",
            "vm-one",
            fingerprint(values["public"]),
            1,
            "fleet-one",
            "config-one",
            time.time() + PREPARED_VALIDITY_S,
        )
        plane = GitControlPlane(op_repo, authority_anchor=values["op_anchor"], clock=self.clock)
        desired = {"declared": True, "release": release, "caps": caps, "profile": "fleet-profile"}
        git(repo, "remote", "set-url", "origin", plane._remote(plane._policy()))
        plane.grant(
            authority, values["public"], desired, expected="", operator_key=str(values["operator"])
        )
        plane.publish_registration_evidence(manifest, signing_key=str(values["runtime"]))
        values.update(authority=authority, manifest=manifest, desired=desired, release=release)

    def restore(self):
        shutil.rmtree(self.live, ignore_errors=True)
        subprocess.run(["cp", "-a", str(self.snap), str(self.live)], check=True)


def _still_valid(prepared: _PreparedHq) -> bool:
    """Reuse a prepared HQ until half its grants' validity is gone, so a long serial session never
    restores an expired one (a lane's worker session is far shorter)."""
    return time.time() - prepared.built_at < PREPARED_VALIDITY_S / 2


def prepared_hqs(tmp_path_factory, kind: str, build_env: dict[str, str] | None = None):
    """The ``_prepared_hqs`` getter: ``get(prefixes, stale)`` is this worker's prepared HQ of
    ``kind`` for those prefixes, built (with ``build_env`` set) on first use from ANY module that
    shares it (harness.shared_build.once_per_worker), so a worker moving between those modules
    never rebuilds it. Tests receive it restored from its snapshot (``backend``)."""

    def get(prefixes, stale):
        def build():
            with pytest.MonkeyPatch.context() as patch:
                for name, value in (build_env or {}).items():
                    patch.setenv(name, value)
                return _PreparedHq(tmp_path_factory.mktemp(f"{kind}-hq"), prefixes, stale)

        key = (PREPARED_HQ, kind, prefixes, stale)
        return once_per_worker(key, build, reusable=_still_valid)

    return get


@pytest.fixture(scope="session")
def _prepared_hqs(tmp_path_factory):
    return prepared_hqs(tmp_path_factory, "signed")


@pytest.fixture
def backend(_prepared_hqs, monkeypatch, request):
    stale = hasattr(request, "param")
    prepared = _prepared_hqs(tuple(getattr(request, "param", ("bh",))), stale)
    prepared.restore()
    values = copy.deepcopy(prepared.values)
    remote, op_repo, operator = values["remote"], values["op_repo"], values["operator"]
    authority, release = values["authority"], values["release"]
    process = prepared.start_broker(remote, values["endpoint"], prepared.root / "broker.log")

    def cleanup():
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)
        worker_exit.discard(process)
        # Only this fixture's own terminated broker has its socket removed, so a leaked live broker
        # still trips the product guard instead of being masked.
        values["endpoint"].unlink(missing_ok=True)

    request.addfinalizer(cleanup)
    prepared.patch_host(monkeypatch, values)
    plane = GitControlPlane(op_repo, authority_anchor=values["op_anchor"], clock=prepared.clock)

    def lease(sequence=1, **changes):
        data = dict(
            frame_id="frame-one",
            holderIdentity="host-one",
            instance_ref="vm-one",
            key_id=authority.key_fingerprint,
            epoch=1,
            audience="fleet-one",
            config_revision="config-one",
            seq=sequence,
            renewTime=datetime.fromtimestamp(plane.clock(), UTC).isoformat(),
            release=release,
            state_seen="pending",
            conformance={
                "profile": "fleet-profile",
                "status": "conformant",
                "checks": [{"id": "required", "status": "pass"}],
            },
            report_digest="sha256:" + "2" * 64,
        )
        return hb.HeartbeatLease(**{**data, **changes})

    def accept(sequence=1, **changes):
        beat = publish(result, lease(sequence, **changes))
        # The CAS input only: accept_observation re-reads and verifies the signed authority
        # itself, so the bare ref replaces a second full broker read (fetch + verify) per beat.
        expected = git(remote, "rev-parse", guard.HEAD)
        plane.accept_observation("frame-one", expected=expected, operator_key=str(operator))
        return beat

    result = {k: v for k, v in values.items() if k not in ("release",)}
    result.update(plane=plane, lease=lease, accept=accept)
    yield result


def apply(b, verb, **changes):
    plan = b["plane"].lifecycle(verb, "frame-one")
    options = dict(
        expected=plan["revision"],
        expected_host_id=plan["host_id"],
        expected_release=plan["release"],
        operator_key=str(b["operator"]),
        confirm=True,
    )
    return b["plane"].lifecycle(verb, "frame-one", "apply", **{**options, **changes})


def test_real_cli_repeated_beats_observation_and_admission(backend):
    from harness.hq_membership_conformance import assert_common_membership_reads

    b = backend
    main = git(b["remote"], "rev-parse", "main")
    for sequence in range(1, 4):
        path = b["tmp"] / "lease.json"
        path.write_text(b["lease"](sequence).model_dump_json(exclude_none=True))
        code = """
import sys, os
from pathlib import Path
from beadhive import config, host
from beadhive.cli import app
from typer.testing import CliRunner
anchor = os.environ["FRAME_AUTHORITY_ANCHOR"]
os.environ["BH_SKIP_SETUP_CHECK"] = "1"
config.load = lambda: {"schema_version": 1, "hq": {"authority_anchor": anchor}}
config.load_host = lambda: {"schema_version": 1, "hq": {"authority_anchor": anchor}}
config.hq_dir = lambda: Path(sys.argv[1])
host.host_id = lambda: "host-one"
host.signing_key = lambda: sys.argv[2]
result = CliRunner().invoke(app, ["host", "heartbeat", sys.argv[3], "--json"])
print(result.output)
raise SystemExit(result.exit_code)
"""
        result = frame_process(b, code, path)
        assert result.returncode == 0, result.stderr + result.stdout
        sha = json.loads(result.stdout.strip().splitlines()[-1])["sha"]
        assert not git(b["repo"], "show", "-s", "--format=%P", sha)
        result = CliRunner().invoke(
            app,
            [
                "hq",
                "authority",
                "observe",
                "--frame",
                "frame-one",
                "--expected-revision",
                b["plane"]._read()[0],
                "--operator-key",
                str(b["operator"]),
                "--confirm",
            ],
        )
        assert result.exit_code == 0, result.output
    assert git(b["remote"], "rev-parse", "main") == main
    candidate = hb.load_trusted_authority(b["op_repo"], "frame-one")
    assert (
        candidate.sequence == 3
        and not candidate.eligible
        and candidate.lifecycle_state == "pending"
    )
    assert hb.observe(b["op_repo"], b["manifest"]).fresh
    plan = b["plane"].lifecycle("admit", "frame-one")
    result = CliRunner().invoke(
        app,
        [
            "host",
            "admit",
            "apply",
            "frame-one",
            "--expected-revision",
            plan["revision"],
            "--expected-host-id",
            "host-one",
            "--expected-release",
            plan["release"],
            "--operator-key",
            str(b["operator"]),
            "--confirm",
        ],
    )
    assert result.exit_code == 0, result.output
    active = hb.load_trusted_authority(b["op_repo"], "frame-one")
    assert (
        active.eligible
        and active.lifecycle_state == "active"
        and active.authority.candidate_expires_at is None
    )
    assert_common_membership_reads(b["plane"], b["manifest"], sha)
    before = b["plane"]._read()[0]
    assert apply(b, "admit")["state"] == "active"
    assert b["plane"]._read()[0] == before


def test_restore_client_and_sqlite_preserves_receipt_floor(backend):
    b = backend
    first = b["accept"](1)
    accepted = b["plane"].watch_state("frame-one")
    b["accept"](2)
    second = b["tmp"] / "client-two"
    git(b["repo"], "clone", "-q", str(b["remote"]), str(second))
    op_anchor = bind_broker(second, b["remote"], b["endpoint"], b["digest"], role="operator")
    plane = GitControlPlane(second, authority_anchor=op_anchor)
    snapshot = plane.watch_state("frame-one")
    assert snapshot.sequence == 2 and snapshot.first_seen >= accepted.first_seen
    git(b["repo"], "push", "--force", "origin", f"{first}:{candidate_ref('frame-one')}")
    restored = hb.observe(
        second,
        b["manifest"],
        observer_dir=b["tmp"] / "empty-observer",
        trusted_authority_lookup=lambda *_: plane.watch_state("frame-one"),
    )
    assert restored.status == "replay" and not restored.fresh
    anchor = bind_broker(second, b["remote"], b["endpoint"], b["digest"], role="frame")
    env = b["tmp"] / "second-env.json"
    env.write_text(
        json.dumps(
            {"PYTHONPATH": str(Path(hb.__file__).parents[1]), "FRAME_AUTHORITY_ANCHOR": str(anchor)}
        )
    )
    result = publish_result({**b, "repo": second, "frame_env": env}, b["lease"](2))
    assert result.returncode != 0 and "accepted sequence" in result.stderr


def test_receipt_poll_is_idempotent_and_does_not_refresh(backend):
    b = backend
    b["accept"](1)
    before = b["plane"]._read()[0]
    snapshot = b["plane"].watch_state("frame-one")
    assert (
        b["plane"].accept_observation("frame-one", expected=before, operator_key=str(b["operator"]))
        == before
    )
    assert b["plane"].watch_state("frame-one").first_seen == snapshot.first_seen


def test_candidate_cannot_write_authority_or_receipts(backend):
    b = backend
    expected, state, _ = b["plane"]._read()
    with pytest.raises(ControlPlaneError):
        b["plane"]._write(state, expected, str(b["runtime"]))
    assert b["plane"]._read()[0] == expected
    # The frame bypasses the port and directly asks the protected broker to write authority.
    code = r"""
import json, os, sys
from pathlib import Path
from beadhive.hq_control_plane import GitControlPlane, _git
from beadhive import hq_authority_guard as guard
plane = GitControlPlane(Path(sys.argv[1]), authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
expected, state, policy = plane._read()
state["revision"] += 1
blob = _git(plane.hq_dir, "hash-object", "-w", "--stdin", data=json.dumps(state))
tree = _git(plane.hq_dir, "mktree", data=f"100644 blob {blob}\tauthority.json\n")
sha = _git(plane.hq_dir, "-c", "gpg.format=ssh", "-c", f"user.signingkey={sys.argv[2]}",
           "commit-tree", "-S", tree, "-p", expected, data="unauthorized receipt\n")
_git(plane.hq_dir, "-c", "protocol.ext.allow=always", "push", "--atomic", plane._remote(policy),
     f"{sha}:{guard.HEAD}", f"{sha}:{guard.WITNESS}{state['revision']:020d}")
"""
    result = frame_process(b, code)
    assert result.returncode != 0 and "pre-receive hook declined" in result.stderr
    assert b["plane"]._read()[0] == expected


def test_signed_old_authority_rollback_rejected_at_receive(backend):
    b = backend
    old = b["plane"]._read()[0]
    b["accept"](1)
    current = b["plane"]._read()[0]
    result = git(b["repo"], "push", "--force", "origin", f"{old}:{guard.HEAD}", check=False)
    assert result.returncode != 0
    assert b["plane"]._read()[0] == current
    # Simulate an operator restore of only the head; retained remote witnesses detect it.
    git(b["remote"], "update-ref", guard.HEAD, old)
    with pytest.raises(ControlPlaneError, match="rollback"):
        b["plane"].watch_state("frame-one")


@pytest.mark.parametrize(
    "path", ["hooks/pre-receive", "bh-authority-guard.py", guard.POLICY, "bh-authority-operators"]
)
def test_changed_server_enforcement_fails_closed(backend, path):
    b = backend
    target = b["remote"] / path
    target.write_text(target.read_text() + "\n# changed\n")
    with pytest.raises(ControlPlaneError):
        b["plane"].watch_state("frame-one")


@pytest.mark.parametrize("pin", ["policy", "client"])
def test_interpreter_digest_mismatch_fails_closed_for_each_pin(backend, pin):
    """Server and client pin the interpreter separately, normally on one shared file that is read
    once per check: a wrong digest on either pin must still refuse (bh-fz61i)."""
    b = backend
    anchor = b["op_anchor"]
    record = json.loads(anchor.read_text())
    policy = json.loads((b["remote"] / guard.POLICY).read_text())
    assert record["client_interpreter"] == policy["interpreter"]  # the shared-file case
    if pin == "client":
        record["client_interpreter_digest"] = "0" * 64
    else:
        # The policy bytes are pinned by the anchor; re-pin them so only the digest differs.
        policy["interpreter_digest"] = "0" * 64
        encoded = json.dumps(policy).encode()
        (b["remote"] / guard.POLICY).write_bytes(encoded)
        record["policy_digest"] = hashlib.sha256(encoded).hexdigest()
    anchor.write_text(json.dumps(record))
    with pytest.raises(ControlPlaneError, match="executable/trust bytes changed"):
        b["plane"].watch_state("frame-one")


def test_missing_policy_binding_is_not_ready(backend):
    b = backend
    b["plane"].authority_anchor = None
    with pytest.raises(ControlPlaneError, match="provisioned"):
        b["plane"].watch_state("frame-one")
    assert GitControlPlane(b["repo"]).authority_anchor is None


@pytest.mark.parametrize(
    "field,value", [("epoch", 999999), ("instance_ref", "other-vm"), ("key_id", "SHA256:unknown")]
)
def test_ungranted_predecessor_cannot_poison_epoch(backend, field, value):
    b = backend
    ungranted = b["lease"](100, **{field: value})
    payload = ungranted.model_dump_json(exclude_none=True)
    blob = git(b["repo"], "hash-object", "-w", "--stdin", data=payload)
    tree = git(b["repo"], "mktree", data=f"100644 blob {blob}\theartbeat.json\n")
    sha = git(
        b["repo"],
        "-c",
        "gpg.format=ssh",
        "-c",
        f"user.signingkey={b['runtime']}",
        "commit-tree",
        "-S",
        tree,
        data="poison\n",
    )
    git(b["repo"], "push", "origin", f"{sha}:{candidate_ref('frame-one')}")
    b["accept"](1)
    assert b["plane"].watch_state("frame-one").sequence == 1


def test_admission_requires_three_beats_declared_policy_and_exact_expected_values(backend):
    """One three-beat candidate serves every admission refusal (bh-88f8w).

    Admit evaluates the declared policy against the candidate's current desired record at
    admit time, so each mismatch is written over the same verified beats, refused for its own
    reason, and reverted; the closing admit proves the beats were admissible all along.
    """
    b = backend
    b["accept"](1)
    with pytest.raises(ControlPlaneError, match="three"):
        apply(b, "admit")
    for seq in (2, 3):
        b["accept"](seq)
    with pytest.raises(ControlPlaneError, match="expected"):
        apply(b, "admit", expected_host_id="wrong-host")
    with pytest.raises(ControlPlaneError, match="confirm"):
        apply(b, "admit", confirm=False)
    for change, reason in (
        ({"declared": False}, "declared"),
        ({"caps": {}}, "capability"),
        ({"profile": "different"}, "conformant"),
    ):
        sha, state, _ = b["plane"]._read()
        desired = state["frames"]["frame-one"]["candidate"]["desired"]
        original = copy.deepcopy(desired)
        desired.update(change)
        b["plane"]._write(state, sha, str(b["operator"]))
        with pytest.raises(ControlPlaneError, match=reason):
            apply(b, "admit")
        sha, state, _ = b["plane"]._read()
        assert state["frames"]["frame-one"]["candidate"]["state"] == "pending", change
        state["frames"]["frame-one"]["candidate"]["desired"] = original
        b["plane"]._write(state, sha, str(b["operator"]))
    assert apply(b, "admit")["state"] == "active"


def test_lifecycle_cordon_drain_park_resume_quarantine_retire(backend):
    b = backend
    for seq in (1, 2, 3):
        b["accept"](seq)
    apply(b, "admit")
    apply(b, "cordon")
    assert not b["plane"].watch_state("frame-one").eligible
    assert apply(b, "resume")["state"] == "active"
    with pytest.raises(ControlPlaneError, match="illegal"):
        apply(b, "park")
    apply(b, "drain", deadline=time.time() + 600)
    b["accept"](4, state_seen="drained")
    assert apply(b, "park")["state"] == "parked"
    assert apply(b, "resume")["state"] == "active"
    assert apply(b, "quarantine")["state"] == "quarantined"
    with pytest.raises(ControlPlaneError, match="illegal"):
        apply(b, "resume")
    assert apply(b, "retire")["state"] == "retired"
    assert b["plane"].watch_state("frame-one") is None
    result = publish_result(b, b["lease"](5))
    assert result.returncode != 0 and "operator-granted" in result.stderr


def test_first_observer_rejects_expired_and_future_sender(backend):
    b = backend
    for seq, offset in ((1, -1000), (2, 1000)):
        renew = datetime.fromtimestamp(time.time() + offset, UTC).isoformat()
        publish(b, b["lease"](seq, renewTime=renew))
        with pytest.raises(ControlPlaneError, match="expired or future"):
            b["plane"].accept_observation(
                "frame-one", expected=b["plane"]._read()[0], operator_key=str(b["operator"])
            )
    assert b["plane"].watch_state("frame-one").sequence == 0


def test_frame_process_cannot_write_server_or_read_operator_key(backend):
    b = backend
    code = """
import errno, os, sys
from pathlib import Path
root, operator = Path(sys.argv[3]), Path(sys.argv[4])
for path in (root / "config", root / "bh-authority-policy.json", root / "hooks/pre-receive",
             root / "refs/heads/bh-authority", root / "new-receipt"):
    try:
        with path.open("w") as stream:
            stream.write("unauthorized")
    except OSError as exc:
        assert exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM), (path, exc)
    else:
        raise AssertionError("frame wrote server authority file")
assert operator.read_bytes() == b"", "operator private key leaked into frame process"
caps = Path("/proc/self/status").read_text()
assert "CapEff:\\t0000000000000000" in caps
assert not os.access(root, os.W_OK)
print("custody-enforced")
"""
    result = frame_process(b, code, b["remote"], b["operator"])
    assert result.returncode == 0, result.stderr
    assert "custody-enforced" in result.stdout


def test_writable_server_frame_publication_denied(backend):
    b = backend
    with pytest.raises(ControlPlaneError, match="read-only mount custody|filesystem write access"):
        GitControlPlane(b["repo"], authority_anchor=b["frame_anchor"]).heartbeat(
            b["lease"](), signing_key=str(b["runtime"])
        )


@pytest.mark.parametrize(
    "broker_request", [b"../other.git\n", b"git-receive-pack /other/path\n", b"sh -c id\n"]
)
def test_broker_rejects_path_and_command_escape(backend, broker_request):
    b = backend
    before = b["plane"]._read()[0]
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(str(b["endpoint"]))
        connection.sendall(broker_request)
        assert connection.recv(64) == b""
    assert b["plane"]._read()[0] == before


def test_supersede_retires_previous_signer_atomically(backend):
    b = backend
    for seq in (1, 2, 3):
        b["accept"](seq)
    apply(b, "admit")
    previous_key = b["authority"].key_fingerprint
    new_key = b["tmp"] / "replacement-runtime"
    public = key(new_key)
    authority = replace(
        b["authority"],
        holder_identity="host-two",
        instance_ref="vm-two",
        key_fingerprint=fingerprint(public),
        epoch=2,
        candidate_expires_at=time.time() + 3600,
    )
    b["plane"].grant(
        authority,
        public,
        b["desired"],
        expected=b["plane"]._read()[0],
        operator_key=str(b["operator"]),
    )
    manifest = b["manifest"].model_copy(update={"host_id": "host-two", "instance_ref": "vm-two"})
    b["plane"].publish_registration_evidence(manifest, signing_key=str(new_key))
    active = b["plane"].watch_state("frame-one")
    assert active.eligible and active.authority.key_fingerprint == previous_key
    assert len(active.alternatives) == 1 and not active.alternatives[0].eligible
    b["accept"](4, state_seen="active")
    assert b["plane"].watch_state("frame-one").sequence == 4
    new_client = {**b, "runtime": new_key}
    for seq in (1, 2, 3):
        record = b["lease"](
            seq,
            holderIdentity="host-two",
            instance_ref="vm-two",
            key_id=authority.key_fingerprint,
            epoch=2,
        )
        publish(new_client, record)
        b["plane"].accept_observation(
            "frame-one",
            expected=b["plane"]._read()[0],
            operator_key=str(b["operator"]),
            holder_identity="host-two",
        )
    with pytest.raises(ControlPlaneError, match="supersede"):
        apply(b, "admit")
    apply(b, "admit", supersede=True)
    assert b["plane"].watch_state("frame-one").authority.key_fingerprint != previous_key
    result = publish_result(b, b["lease"](5))
    assert result.returncode != 0 and "operator-granted" in result.stderr
    _, state, _ = b["plane"]._read()
    trust = b["plane"]._trust(state)
    assert b["public"] not in trust.read_text()


def test_operator_renewal_after_expiry_preserves_authoritative_receipts(backend, monkeypatch):
    b = backend
    b["accept"](1)
    before, state, _ = b["plane"]._read()
    frames = json.loads(json.dumps(state["frames"]))
    expired_head = b["plane"]._write(state, before, str(b["operator"]), duration=20)
    # Advance only the reader, within the protected broker's existing 30-second skew bound.
    # Publication/readback must finish while live; renewal still uses real signed Git writes.
    monkeypatch.setattr(b["plane"], "clock", lambda: state["expires_at"] + 1)
    with pytest.raises(ControlPlaneError, match="expired"):
        b["plane"].watch_state("frame-one")
    renewed = b["plane"].renew(expected=expired_head, operator_key=str(b["operator"]))
    _, restored, _ = b["plane"]._read()
    assert renewed != expired_head and restored["frames"] == frames
    assert b["plane"].watch_state("frame-one").sequence == 1
    replay = publish_result(b, b["lease"](1))
    assert replay.returncode != 0 and "accepted sequence" in replay.stderr


def test_frame_environment_and_host_proc_aliases_excluded(backend):
    b = backend
    code = """
import os, sys
from pathlib import Path
assert "SSH_AUTH_SOCK" not in os.environ
assert "OPERATOR_SECRET" not in os.environ
operator_pid = sys.argv[3]
assert not Path("/proc", operator_pid, "root").exists()
assert not Path("/proc", operator_pid, "fd").exists()
assert "NoNewPrivs:\\t1" in Path("/proc/self/status").read_text()
print("environment-and-proc-protected")
"""
    old = os.environ.get("OPERATOR_SECRET")
    os.environ["OPERATOR_SECRET"] = "operator-only"
    try:
        result = frame_process(b, code, os.getpid())
    finally:
        if old is None:
            del os.environ["OPERATOR_SECRET"]
        else:
            os.environ["OPERATOR_SECRET"] = old
    assert result.returncode == 0, result.stderr


def test_mutable_client_origin_and_config_cannot_replace_protected_authority(backend):
    b = backend
    expected = b["plane"]._read()[0]
    git(b["repo"], "remote", "set-url", "origin", "file:///nonexistent-attacker.git")
    git(b["repo"], "config", "bh.authorityPolicyDigest", "attacker")
    # The protected anchor selects broker/policy/generation independently of checkout configuration.
    publish(b, b["lease"](1))
    assert b["plane"]._read()[0] == expected
    b["plane"].accept_observation("frame-one", expected=expected, operator_key=str(b["operator"]))
    assert b["plane"].watch_state("frame-one").sequence == 1


def test_actual_console_reads_real_config_identity_and_protected_anchor(backend):
    b = backend
    (b["frame_home"] / "config.yaml").write_text(
        "schema_version: 1\nhq:\n  mode: git\n  authority_anchor: " + str(b["frame_anchor"]) + "\n"
    )
    (b["frame_home"] / "host.yaml").write_text(
        "host_id: host-one\nlabel: runtime\nsigning_key: " + str(b["runtime"]) + "\n"
    )
    environment = json.loads(b["frame_env"].read_text())
    environment.update(BH_HOME=str(b["frame_home"]), BH_HQ=str(b["repo"]))
    b["frame_env"].write_text(json.dumps(environment))
    lease_file = b["frame_home"] / "lease.json"
    lease_file.write_text(b["lease"]().model_dump_json(exclude_none=True))
    console = Path(sys.executable).parent / "bh"
    code = """
import os, sys
# Supported debug setup override only; no product configuration/identity/provider substitutions.
os.environ["BH_SKIP_SETUP_CHECK"] = "1"
os.execv(sys.argv[3], [sys.argv[3], "host", "heartbeat", sys.argv[4], "--json"])
"""
    result = frame_process(b, code, console, lease_file)
    assert result.returncode == 0, result.stderr + result.stdout
    row = json.loads(result.stdout.strip().splitlines()[-1])
    assert row["ref"] == candidate_ref("frame-one")
    b["plane"].accept_observation(
        "frame-one", expected=b["plane"]._read()[0], operator_key=str(b["operator"])
    )
    assert b["plane"].watch_state("frame-one").sha == row["sha"]


@pytest.mark.parametrize("kind", ["url-rewrite", "environment"])
def test_authority_transport_rejects_git_input_injection(backend, monkeypatch, kind):
    b = backend
    if kind == "url-rewrite":
        git(b["op_repo"], "config", "url.file:///attacker.git.insteadOf", "ext::")
    else:
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "url.file:///attacker.git.insteadOf")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", "ext::")
    with pytest.raises(ControlPlaneError, match="rewrite|injection"):
        b["plane"].watch_state("frame-one")


def test_future_checkout_anchor_is_provisioned_without_client_mutation(backend):
    b = backend
    future = b["tmp"] / "future-client"
    anchor = bind_broker(future, b["remote"], b["endpoint"], b["digest"])
    assert anchor.is_file() and not future.exists()
    assert json.loads(anchor.read_text())["role"] == "frame"


SIGNER_REUSE = "candidate key mismatch, operator key reuse, or incarnation signer reuse"


def retire_incarnation(b, host_id):
    plan = b["plane"].lifecycle("retire", "frame-one", expected_host_id=host_id)
    return b["plane"].lifecycle(
        "retire",
        "frame-one",
        "apply",
        expected=plan["revision"],
        expected_host_id=host_id,
        expected_release=plan["release"],
        confirm=True,
        operator_key=str(b["operator"]),
    )


def test_admitted_frame_candidates_bindings_cleanup_and_signer_reuse(backend):
    """One admitted incarnation hosts every candidate-side invariant in sequence (bh-88f8w).

    Each step leaves the active incarnation exactly as admitted (asserted), so the next step
    starts from the precondition its former standalone test built with its own three beats:
    active signer reuse refused; an expired candidate retired without disturbing the active
    authority or its carrier; config fetched for the exact holder binding; retired signer
    reuse refused once the active incarnation is retired.
    """
    b = backend
    plane = b["plane"]
    for sequence in (1, 2, 3):
        b["accept"](sequence)
    apply(b, "admit")
    active = plane.watch_state("frame-one")

    def assert_active_unchanged():
        current = plane.watch_state("frame-one")
        assert current.eligible and current.authority == active.authority
        assert current.sha == active.sha and current.sequence == active.sequence
        assert git(b["remote"], "rev-parse", hb.ref_name("frame-one")) == active.sha

    # The active signer cannot be re-enrolled under another holder.
    reused_signer = replace(
        b["authority"], holder_identity="host-two", instance_ref="vm-two", epoch=2
    )
    head = plane._read()[0]
    with pytest.raises(ControlPlaneError, match=SIGNER_REUSE):
        plane.grant(
            reused_signer, b["public"], b["desired"], expected=head, operator_key=str(b["operator"])
        )
    assert plane._read()[0] == head

    # An expired candidate is cleaned up and the active authority and carrier are preserved.
    replacement_key = b["tmp"] / "cleanup-key"
    public = key(replacement_key)
    authority = replace(
        b["authority"],
        holder_identity="host-two",
        instance_ref="vm-two",
        key_fingerprint=fingerprint(public),
        epoch=2,
    )
    plane.grant(
        authority,
        public,
        b["desired"],
        expected=plane._read()[0],
        operator_key=str(b["operator"]),
    )
    lease = b["lease"](
        1,
        holderIdentity="host-two",
        instance_ref="vm-two",
        epoch=2,
        key_id=authority.key_fingerprint,
    )
    publish({**b, "runtime": replacement_key}, lease)
    sha, state, _ = plane._read()
    state["frames"]["frame-one"]["candidate"]["authority"]["candidate_expires_at"] = time.time() - 1
    plane._write(state, sha, str(b["operator"]))
    retire_incarnation(b, "host-two")
    assert_active_unchanged()
    assert git(
        b["remote"], "rev-parse", "--verify", candidate_ref("frame-one"), check=False
    ).returncode

    # Config fetch selects the exact active or candidate desired binding.
    next_public = key(b["tmp"] / "next-config-key")
    next_authority = replace(
        b["authority"],
        holder_identity="host-next",
        instance_ref="vm-next",
        key_fingerprint=fingerprint(next_public),
        epoch=3,
    )
    next_desired = {
        **b["desired"],
        "profile": "new-profile",
        "release": {"id": "next-release", "digest": "sha256:" + "2" * 64},
        "caps": {**b["desired"]["caps"], "max_sessions": 8},
    }
    plane.grant(
        next_authority,
        next_public,
        next_desired,
        expected=plane._read()[0],
        operator_key=str(b["operator"]),
    )
    with pytest.raises(ControlPlaneError, match="exact holder identity"):
        plane.fetch_config("frame-one")
    for holder, expected, binding in (
        ("host-one", b["desired"], b["authority"]),
        ("host-next", next_desired, next_authority),
    ):
        actual = plane.fetch_config("frame-one", holder_identity=holder)
        assert all(actual[k] == v for k, v in expected.items())
        expected_authority = asdict(
            replace(binding, candidate_expires_at=None) if holder == "host-one" else binding
        )
        expected_authority.pop("beadyard_id")
        assert actual["authority"] == expected_authority
    for holder in ("not-granted", "host-two"):
        with pytest.raises(ControlPlaneError, match="unknown, expired or retired"):
            plane.fetch_config("frame-one", holder_identity=holder)
    retire_incarnation(b, "host-next")
    assert_active_unchanged()

    # Once retired, the formerly active signer still cannot be re-enrolled.
    assert apply(b, "retire")["state"] == "retired"
    head = plane._read()[0]
    with pytest.raises(ControlPlaneError, match=SIGNER_REUSE):
        plane.grant(
            reused_signer, b["public"], b["desired"], expected=head, operator_key=str(b["operator"])
        )
    assert plane._read()[0] == head


def raw_frame_push(b, refspec):
    code = """
import os, subprocess, sys
from pathlib import Path
from beadhive.hq_control_plane import GitControlPlane
plane = GitControlPlane(Path(sys.argv[1]), authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
policy = plane._policy()
result = subprocess.run([policy["executables"]["git"]["path"], "-c", "protocol.ext.allow=always",
                         "push", "--force", plane._remote(policy), sys.argv[3]],
                        cwd=plane.hq_dir, capture_output=True, text=True)
print(result.stdout)
print(result.stderr, file=sys.stderr)
raise SystemExit(result.returncode)
"""
    return frame_process(b, code, refspec)


def carrier_commit(b, *, signed=True, lease=None):
    payload = (lease or b["lease"]()).model_dump_json(exclude_none=True)
    blob = git(b["repo"], "hash-object", "-w", "--stdin", data=payload)
    tree = git(b["repo"], "mktree", data=f"100644 blob {blob}\theartbeat.json\n")
    signing = ["-S"] if signed else []
    return git(
        b["repo"],
        "-c",
        "gpg.format=ssh",
        "-c",
        f"user.signingkey={b['runtime']}",
        "commit-tree",
        *signing,
        tree,
        data="raw frame carrier\n",
    )


def test_raw_frame_receive_requires_own_authorized_carrier(backend):
    """Every raw-carrier attack against one accepted receipt (bh-88f8w).

    A refused push changes nothing, which each attack asserts, so all five see the exact
    precondition their former parametrised cases each paid a full accepted beat to build.
    """
    b = backend
    b["accept"](1)
    reference = candidate_ref("frame-one")
    before = git(b["remote"], "rev-parse", reference)
    authority_head = git(b["remote"], "rev-parse", guard.HEAD)
    for attack in ("unsigned", "delete", "unknown-ref", "cross-frame", "wrong-epoch"):
        lease = b["lease"](2, epoch=999) if attack == "wrong-epoch" else b["lease"](2)
        sha = carrier_commit(b, signed=attack != "unsigned", lease=lease)
        destination = {
            "unknown-ref": "refs/heads/escape",
            "cross-frame": candidate_ref("victim"),
        }.get(attack, reference)
        refspec = ":" + reference if attack == "delete" else sha + ":" + destination
        result = raw_frame_push(b, refspec)
        assert result.returncode != 0 and "pre-receive hook declined" in result.stderr, attack
        assert git(b["remote"], "rev-parse", reference) == before, attack
        assert git(b["remote"], "rev-parse", guard.HEAD) == authority_head, attack
        if destination != reference:
            assert not git(b["remote"], "for-each-ref", destination), attack


def test_raw_retired_key_cannot_publish_after_operator_retire(backend):
    b = backend
    b["accept"](1)
    apply(b, "retire")
    sha = carrier_commit(b, lease=b["lease"](2))
    for reference in (candidate_ref("frame-one"), hb.ref_name("frame-one"), "refs/heads/escape"):
        result = raw_frame_push(b, sha + ":" + reference)
        assert result.returncode != 0 and "pre-receive hook declined" in result.stderr


def test_signed_own_manifest_publication_and_pinned_runtime_inventory(backend):
    b = backend
    for name in ("gpg.format", "user.signingkey", "commit.gpgsign", "gpg.ssh.program"):
        assert git(b["repo"], "config", "--get", name, check=False).returncode == 1
    code = """
import os, sys
from pathlib import Path
from beadhive import host
from beadhive.hq_control_plane import GitControlPlane
host.signing_key = lambda: sys.argv[2]
plane = GitControlPlane(Path(sys.argv[1]), authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
print(plane.publish_registration("host-one"))
"""
    result = frame_process(b, code)
    assert result.returncode == 0, result.stderr
    assert "True" in result.stdout
    remote_manifest = git(b["remote"], "show", "main:hosts/host-one.yaml")
    assert remote_manifest == hosts.manifest_path(b["repo"], "host-one").read_text().strip()
    assert b["plane"].watch_state("frame-one") is not None
    b["accept"](1)
    b["accept"](2)
    assert not list((b["remote"] / "bh-guard-libs").rglob("*.pyc"))
    assert b["plane"].watch_state("frame-one").sequence == 2


@pytest.mark.parametrize(
    "attack",
    [
        "wrong-host",
        "extra-path",
        "wrong-binding",
        "unsigned",
        "delete",
        "invalid-schema",
        "duplicate-yaml",
        "custom-tag",
        "retired",
    ],
)
def test_raw_main_receive_requires_exact_signed_own_manifest(backend, attack):
    b = backend
    before = git(b["remote"], "rev-parse", "main")
    path = hosts.manifest_path(b["repo"], "host-one")
    if attack == "wrong-host":
        path = b["repo"] / "hosts/victim.yaml"
        path.write_text(hosts.manifest_path(b["repo"], "host-one").read_text())
    elif attack == "extra-path":
        (b["repo"] / "unrelated").write_text("unrelated mutation")
        git(b["repo"], "add", "unrelated")
    elif attack == "wrong-binding":
        path.write_text(
            json.dumps(
                b["manifest"]
                .model_copy(update={"instance_ref": "victim-vm"})
                .model_dump(mode="json")
            )
        )
    if attack == "invalid-schema":
        path.write_text(path.read_text().replace("role: executor", "role: illegal"))
    elif attack == "duplicate-yaml":
        path.write_text(path.read_text() + "\nhost_id: host-one\n")
    elif attack == "custom-tag":
        path.write_text(
            path.read_text() + "\ncapacity: !!python/object/apply:os.system ['false']\n"
        )
    elif attack == "retired":
        apply(b, "retire")
    git(b["repo"], "add", str(path))
    tree = git(b["repo"], "write-tree")
    signed = [] if attack == "unsigned" else ["-S"]
    sha = git(
        b["repo"],
        "-c",
        "gpg.format=ssh",
        "-c",
        f"user.signingkey={b['runtime']}",
        "commit-tree",
        *signed,
        tree,
        "-p",
        before,
        data="raw main attack\n",
    )
    result = raw_frame_push(
        b, ":refs/heads/main" if attack == "delete" else sha + ":refs/heads/main"
    )
    assert result.returncode != 0 and "pre-receive hook declined" in result.stderr
    assert git(b["remote"], "rev-parse", "main") == before


def test_candidate_holder_identity_cannot_reuse_incarnation(backend):
    b = backend
    public = key(b["tmp"] / "different-key")
    for retired in (False, True):
        if retired:
            apply(b, "retire")
        authority = replace(
            b["authority"],
            key_fingerprint=fingerprint(public),
            epoch=2,
            instance_ref="different-vm",
        )
        with pytest.raises(ControlPlaneError, match="holder identity"):
            b["plane"].grant(
                authority,
                public,
                b["desired"],
                expected=b["plane"]._read()[0],
                operator_key=str(b["operator"]),
            )


def test_raw_registration_cross_incarnation_denied(backend):
    b = backend
    manifest = b["manifest"].model_copy(update={"instance_ref": "another-incarnation"})
    blob = git(
        b["repo"], "hash-object", "-w", "--stdin", data=manifest.model_dump_json(exclude_none=True)
    )
    tree = git(b["repo"], "mktree", data=f"100644 blob {blob}\tregistration.json\n")
    sha = git(
        b["repo"],
        "-c",
        "gpg.format=ssh",
        "-c",
        f"user.signingkey={b['runtime']}",
        "commit-tree",
        "-S",
        tree,
        data="cross-incarnation registration\n",
    )
    result = raw_frame_push(b, sha + ":" + registration_ref(asdict(b["authority"])))
    assert result.returncode != 0 and "pre-receive hook declined" in result.stderr


def test_first_carrier_between_retire_prepare_and_receive_requires_retry(backend, monkeypatch):
    b = backend
    plane = b["plane"]
    original = plane._write
    sha = carrier_commit(b)

    def interleave(*args, **kwargs):
        # Operator prepared deletion before the first runtime carrier existed.
        result = raw_frame_push(b, sha + ":" + candidate_ref("frame-one"))
        assert result.returncode == 0, result.stderr
        return original(*args, **kwargs)

    monkeypatch.setattr(plane, "_write", interleave)
    with pytest.raises(ControlPlaneError, match="pre-receive hook declined"):
        apply(b, "retire")
    monkeypatch.setattr(plane, "_write", original)
    apply(b, "retire")
    for reference in (candidate_ref("frame-one"), registration_ref(asdict(b["authority"]))):
        assert not git(b["remote"], "for-each-ref", "--format=%(objectname)", reference)
        assert raw_frame_push(b, sha + ":" + reference).returncode != 0


def test_complete_receive_session_serializes_actual_operator_client(backend):
    from concurrent.futures import ThreadPoolExecutor

    from beadhive.hq_git_broker import receive_lock

    b = backend
    # The first client stalls after real receive-pack advertisement. This owns
    # the transaction lock before authorization, throughout Git's input phase.
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(5)
    connection.connect(str(b["endpoint"]))
    connection.sendall(b"git-receive-pack\n")
    assert connection.recv(65536)
    with pytest.raises(TimeoutError, match="lock deadline"):
        with receive_lock(b["remote"], timeout=0.1):
            pass
    head = git(b["remote"], "rev-parse", guard.HEAD)
    with ThreadPoolExecutor() as executor:
        entered = __import__("threading").Event()

        def retire():
            entered.set()
            return apply(b, "retire")

        future = executor.submit(retire)
        assert entered.wait(2)
        time.sleep(0.3)
        assert not future.done()
        assert git(b["remote"], "rev-parse", guard.HEAD) == head
        connection.close()
        assert future.result(timeout=20)["state"] == "retired"
    assert git(b["remote"], "rev-parse", guard.HEAD) != head
    assert not git(
        b["remote"],
        "for-each-ref",
        "--format=%(objectname)",
        registration_ref(asdict(b["authority"])),
    )


def test_additive_frame_retire_keeps_legacy_retire_four_parameters(backend):
    import inspect

    from beadhive import host_cli

    assert tuple(inspect.signature(host_cli.retire_cmd).parameters) == (
        "dry_run",
        "backup",
        "confirm",
        "purge",
    )
    b = backend
    result = CliRunner().invoke(app, ["host", "frame-retire", "plan", "frame-one"])
    assert result.exit_code == 0, result.output
    plan = json.loads(result.stdout)
    result = CliRunner().invoke(
        app,
        [
            "host",
            "frame-retire",
            "apply",
            "frame-one",
            "--expected-revision",
            plan["revision"],
            "--expected-host-id",
            plan["host_id"],
            "--expected-release",
            plan["release"],
            "--operator-key",
            str(b["operator"]),
            "--confirm",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["state"] == "retired"


def test_committed_fleet_snapshot_cas_and_document_order(backend):
    from beadhive.hq_fleet_config import FleetConfigError
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    plane = b["plane"]
    store = plane.config_store(operator_key=str(b["operator"]))
    documents = (
        FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),
        FleetConfigDocument(
            "workspace-prototypes.toml",
            '[[provider]]\nprovider="github"\nname="prototypes"\npath="prototypes"\n',
        ),
        FleetConfigDocument(
            "workspace.toml", '[[provider]]\nprovider="github"\nname="contrib"\npath="contrib"\n'
        ),
        FleetConfigDocument("allowed_signers", "# public policy\n"),
    )
    initial_main = git(b["remote"], "rev-parse", "main")
    first = store.publish_snapshot(documents, expected_revision="")
    assert first.documents == documents
    assert first.backend_identity.startswith("git:")
    assert first.generation == "recovery-generation-one"
    assert first.fetched_at < first.valid_until
    assert store.load_snapshot().commit_revision == first.commit_revision
    (b["op_repo"] / "fleet.yaml").write_text("dirty local file must never replace committed config")
    assert store.load_snapshot().documents == documents
    second = store.publish_snapshot(documents[:-1], expected_revision=first.commit_revision)
    assert second.commit_revision != first.commit_revision
    with pytest.raises(FleetConfigError, match="expected configuration revision changed"):
        store.publish_snapshot(documents, expected_revision=first.commit_revision)
    with pytest.raises(FleetConfigError, match="no longer current"):
        store.load_snapshot(revision=first.commit_revision)
    assert git(b["remote"], "rev-parse", "main") == initial_main
    assert store.load_snapshot().commit_revision == second.commit_revision


def test_signed_git_config_v2_binds_immutable_beadyard_identity(backend):
    from beadhive.beadyard_identity import DOCUMENT_PATH, new_document, parse_document
    from beadhive.beadyard_identity_file import create_identity
    from beadhive.hq_fleet_config import FleetConfigError
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    store = b["plane"].config_store(operator_key=str(b["operator"]))
    create_identity(b["op_repo"])
    identity_doc = FleetConfigDocument(DOCUMENT_PATH, (b["op_repo"] / DOCUMENT_PATH).read_text())
    documents = (
        FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),
        identity_doc,
    )
    first = store.publish_snapshot(documents, expected_revision="")
    assert first.beadyard_id == parse_document(identity_doc.content)
    state = json.loads(git(b["remote"], "show", f"{first.commit_revision}:config.json"))
    assert state["domain"] == guard.CONFIG_DOMAIN_V2
    for attempted in (
        documents[:-1],
        documents[:-1] + (FleetConfigDocument(DOCUMENT_PATH, new_document()),),
    ):
        with pytest.raises(FleetConfigError, match="beadyard identity publication conflict"):
            store.publish_snapshot(attempted, expected_revision=first.commit_revision)
    assert store.load_snapshot().commit_revision == first.commit_revision
    (b["op_repo"] / DOCUMENT_PATH).unlink()
    with pytest.raises(FleetConfigError, match="conflicts with local HQ"):
        store.load_snapshot()


def test_bound_git_frame_grant_and_eligibility_reject_foreign_hq(backend):
    from uuid import uuid4

    from beadhive.beadyard_identity import DOCUMENT_PATH
    from beadhive.beadyard_identity_file import create_identity
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    plane = b["plane"]
    apply(b, "retire")
    owner = create_identity(b["op_repo"])
    documents = (
        FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),
        FleetConfigDocument(DOCUMENT_PATH, (b["op_repo"] / DOCUMENT_PATH).read_text()),
    )
    plane.config_store(operator_key=str(b["operator"])).publish_snapshot(
        documents, expected_revision=""
    )
    second_key = b["tmp"] / "second-runtime"
    second_public = key(second_key)
    authority = hb.ObservationAuthority(
        "frame-two",
        "host-two",
        "vm-two",
        fingerprint(second_public),
        1,
        "fleet-one",
        "config-one",
        time.time() + 3600,
        owner,
    )
    plane.grant(
        authority,
        second_public,
        b["desired"],
        expected=plane._read()[0],
        operator_key=str(b["operator"]),
    )
    snapshot = plane.watch_state("frame-two")
    assert snapshot.authority.beadyard_id == owner
    manifest = b["manifest"].model_copy(
        update={
            "frame_id": "frame-two",
            "host_id": "host-two",
            "instance_ref": "vm-two",
            "beadyard_id": owner,
        }
    )
    assert plane.read_eligibility(manifest)[0] == plane._read()[0]
    with pytest.raises(ControlPlaneError, match="different beadyard"):
        plane.read_eligibility(manifest.model_copy(update={"beadyard_id": str(uuid4())}))
    with pytest.raises(ControlPlaneError, match="different beadyard"):
        plane.read_eligibility(manifest.model_copy(update={"beadyard_id": None}))


def test_protected_legacy_git_adoption_preserves_live_grant_then_binds_same_incarnation(backend):
    from beadhive import hq_beadyard
    from beadhive.frame_eligibility import EligibilityFacts, eligible
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    plane = b["plane"]
    for sequence in (1, 2, 3):
        b["accept"](sequence)
    apply(b, "admit")
    legacy_lease_code = """
import os,sys,time
from pathlib import Path
from beadhive import host,host_lease
from beadhive.hq_control_plane import GitControlPlane
host.host_id=lambda:"host-one"
host.signing_key=lambda:sys.argv[2]
plane=GitControlPlane(Path(sys.argv[1]),authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
lease=host_lease.HostLease("host-one","fixture",1,host_lease.now_stamp(),
                           host_lease.now_stamp(time.time()+900))
print(plane.publish_hive_lease("bh",lease,expected="",operation="adopt"))
"""
    old_lease_result = frame_process(b, legacy_lease_code)
    assert old_lease_result.returncode == 0, old_lease_result.stderr + old_lease_result.stdout
    old_lease_sha = old_lease_result.stdout.strip()
    old_lease_envelope = json.loads(git(b["repo"], "show", f"{old_lease_sha}:hive-lease.json"))
    assert old_lease_envelope["domain"] == "beadhive-frame-hive-lease-v1"
    store = plane.config_store(operator_key=str(b["operator"]))
    legacy = store.publish_snapshot(
        (FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),),
        expected_revision="",
    )
    assert legacy.beadyard_id is None
    original_main = git(b["op_repo"], "rev-parse", "main")
    before_revision, before_state, _policy = plane._operator_read()
    original_frames = json.loads(json.dumps(before_state["frames"]))
    old_beat = git(b["remote"], "rev-parse", hb.ref_name("frame-one"))
    adopted = hq_beadyard.adopt_legacy(
        hq_dir=b["op_repo"], expected_revision=original_main, operator_key=b["operator"]
    )
    assert adopted.state == "bound"
    assert store.load_snapshot().beadyard_id == adopted.beadyard_id
    assert plane._operator_read()[0] == before_revision
    assert plane._operator_read()[1]["frames"] == original_frames
    assert git(b["remote"], "rev-parse", hb.ref_name("frame-one")) == old_beat
    bound_manifest = b["manifest"].model_copy(update={"beadyard_id": adopted.beadyard_id})
    with pytest.raises(ControlPlaneError, match="different beadyard"):
        plane.read_eligibility(bound_manifest)
    with pytest.raises(ControlPlaneError, match="exact legacy authority revision"):
        plane.bind_beadyard(expected="wrong", operator_key=str(b["operator"]))
    bound_revision = plane.bind_beadyard(expected=before_revision, operator_key=str(b["operator"]))
    after_revision, after_state, _policy = plane._operator_read()
    assert after_revision == bound_revision != before_revision
    assert after_state["domain"] == guard.DOMAIN_V2
    before_record = original_frames["frame-one"]["active"]
    after_record = after_state["frames"]["frame-one"]["active"]
    assert before_record is not None and after_record is not None
    assert after_record["authority"] == {
        **before_record["authority"],
        "beadyard_id": adopted.beadyard_id,
    }
    assert {k: v for k, v in after_record.items() if k != "authority"} == {
        k: v for k, v in before_record.items() if k != "authority"
    }
    assert after_state["frames"]["frame-one"]["epoch_floor"] == 1
    assert after_state["frames"]["frame-one"]["retired"] == []
    assert git(b["remote"], "rev-parse", hb.ref_name("frame-one")) == old_beat
    _revision, desired, old_observation = plane.read_eligibility(bound_manifest)
    assert not eligible(
        bound_manifest, {"requires": {}}, EligibilityFacts(old_observation, desired)
    ).allowed
    assert publish_result(b, b["lease"](4)).returncode != 0
    plane.publish_registration_evidence(bound_manifest, signing_key=str(b["runtime"]))
    for sequence in (4, 5, 6):
        beat = b["lease"](
            sequence,
            domain="beadhive/frame-heartbeat/v2",
            beadyard_id=adopted.beadyard_id,
        )
        assert publish_result(b, beat).returncode == 0
        plane.accept_observation(
            "frame-one", expected=plane._read()[0], operator_key=str(b["operator"])
        )
    after_refresh = plane._operator_read()[1]["frames"]["frame-one"]["active"]
    assert after_refresh["receipt"]["consecutive"] == 3
    assert after_refresh["receipt"]["registration"]["beadyard_id"] == adopted.beadyard_id
    _revision, desired, fresh_observation = plane.read_eligibility(bound_manifest)
    assert eligible(
        bound_manifest, {"requires": {}}, EligibilityFacts(fresh_observation, desired)
    ).allowed
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == old_lease_sha
    # A historical v1 lease remains an incumbent for exact CAS renewal, but it
    # cannot authorize a new pick after the HQ has bound its identity.
    assert plane.read_hive_lease("bh", holder_identity="host-one") is None
    from beadhive.hq_beadyard_policy import refresh_after_adoption

    renewed_policy = refresh_after_adoption(
        b["op_repo"],
        expected_policy_digest=b["digest"],
        expected_config_head="",
        expected_config_parent=legacy.commit_revision,
        anchors=(b["op_anchor"], b["frame_anchor"]),
        operator_anchor=b["op_anchor"],
    )
    assert renewed_policy != b["digest"]
    for failure in ("downgrade", "foreign"):
        forged = json.loads(json.dumps(old_lease_envelope))
        forged.update(
            operation="renew",
            authority_revision=plane._read()[0],
            expected_lease_sha=old_lease_sha,
        )
        if failure == "foreign":
            from uuid import uuid4

            forged["domain"] = "beadhive-frame-hive-lease-v2"
            forged["authority"]["beadyard_id"] = str(uuid4())
        blob = git(b["repo"], "hash-object", "-w", "--stdin", data=json.dumps(forged))
        tree = git(b["repo"], "mktree", data=f"100644 blob {blob}\thive-lease.json\n")
        commit = git(
            b["repo"],
            "-c",
            "gpg.format=ssh",
            "-c",
            f"user.signingkey={b['runtime']}",
            "commit-tree",
            "-S",
            tree,
            data=f"foreign {failure} renewal\n",
        )
        result = raw_frame_push(b, f"{commit}:refs/bh/lease/bh")
        assert result.returncode != 0 and "pre-receive hook declined" in result.stderr
        assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == old_lease_sha
    hosts.save(b["repo"], bound_manifest)
    renewal_code = """
import os,sys,time
from pathlib import Path
from beadhive import host,host_lease
from beadhive.hq_control_plane import GitControlPlane
host.host_id=lambda:"host-one"
host.signing_key=lambda:sys.argv[2]
plane=GitControlPlane(Path(sys.argv[1]),authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
sha,prior=plane.read_hive_lease_record("bh")
assert prior is not None and prior.host_id=="host-one"
assert plane.read_hive_lease("bh",holder_identity="host-one") is None
lease=host_lease.HostLease(prior.host_id,prior.label,prior.epoch,prior.adopted_at,
                           host_lease.now_stamp(time.time()+900))
print(plane.publish_hive_lease("bh",lease,expected=sha,operation="renew"))
"""
    renewed = frame_process(b, renewal_code)
    assert renewed.returncode == 0, renewed.stderr + renewed.stdout
    renewed_sha = renewed.stdout.strip()
    assert renewed_sha != old_lease_sha
    renewed_envelope = json.loads(git(b["repo"], "show", f"{renewed_sha}:hive-lease.json"))
    assert renewed_envelope["domain"] == "beadhive-frame-hive-lease-v2"
    assert renewed_envelope["lease"]["epoch"] == old_lease_envelope["lease"]["epoch"]
    assert renewed_envelope["lease"]["adopted_at"] == old_lease_envelope["lease"]["adopted_at"]
    assert plane.read_hive_lease("bh", holder_identity="host-one") is not None
    apply(b, "cordon")
    release_code = """
import os,sys,time
from pathlib import Path
from beadhive import host,host_lease
from beadhive.hq_control_plane import GitControlPlane
host.host_id=lambda:"host-one"
host.signing_key=lambda:sys.argv[2]
plane=GitControlPlane(Path(sys.argv[1]),authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
sha,prior=plane.read_hive_lease_record("bh")
lease=host_lease.HostLease("",prior.label,prior.epoch,prior.adopted_at,
                           host_lease.now_stamp(time.time()-1))
print(plane.publish_hive_lease("bh",lease,expected=sha,operation="release"))
"""
    released = frame_process(b, release_code)
    assert released.returncode == 0, released.stderr + released.stdout
    assert plane.read_hive_lease("bh") is not None
    assert plane.read_hive_lease("bh").is_tombstone
    with pytest.raises(ControlPlaneError, match="different beadyard"):
        plane.read_eligibility(bound_manifest.model_copy(update={"beadyard_id": None}))


def test_bound_hive_adopt_requires_fresh_bound_heartbeat_at_signed_broker(backend):
    from uuid import uuid4

    from beadhive import host_lease, hq_beadyard
    from beadhive.hq_beadyard_policy import refresh_after_adoption
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    plane = b["plane"]
    for sequence in (1, 2, 3):
        b["accept"](sequence)
    apply(b, "admit")
    old_beat = git(b["remote"], "rev-parse", hb.ref_name("frame-one"))

    def direct_push(operation, lease, expected, title):
        revision, current, _policy = plane._operator_read()
        authority = current["frames"]["frame-one"]["active"]["authority"]
        envelope = {
            "domain": (
                "beadhive-frame-hive-lease-v2"
                if authority.get("beadyard_id")
                else "beadhive-frame-hive-lease-v1"
            ),
            "authority_revision": revision,
            "expected_lease_sha": expected,
            "operation": operation,
            "prefix": "bh",
            "authority": {"frame_id": "frame-one", **authority},
            "lease": lease,
        }
        blob = git(b["repo"], "hash-object", "-w", "--stdin", data=json.dumps(envelope))
        tree = git(b["repo"], "mktree", data=f"100644 blob {blob}\thive-lease.json\n")
        signed = git(
            b["repo"],
            "-c",
            "gpg.format=ssh",
            "-c",
            f"user.signingkey={b['runtime']}",
            "commit-tree",
            "-S",
            tree,
            data=title + "\n",
        )
        return signed, raw_frame_push(b, f"{signed}:refs/bh/lease/bh")

    legacy_lease = {
        "host_id": "host-one",
        "label": "fixture",
        "epoch": 1,
        "adopted_at": host_lease.now_stamp(),
        "expires_at": host_lease.now_stamp(time.time() + 900),
    }
    old_sha, old_result = direct_push("adopt", legacy_lease, "", "Legacy first adoption")
    assert old_result.returncode == 0, old_result.stderr + old_result.stdout
    legacy = plane.config_store(operator_key=str(b["operator"])).publish_snapshot(
        (FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),),
        expected_revision="",
    )
    original_main = git(b["op_repo"], "rev-parse", "main")
    owner = hq_beadyard.adopt_legacy(
        hq_dir=b["op_repo"], expected_revision=original_main, operator_key=b["operator"]
    ).beadyard_id
    previous, _state, _policy = plane._operator_read()
    plane.bind_beadyard(expected=previous, operator_key=str(b["operator"]))
    refresh_after_adoption(
        b["op_repo"],
        expected_policy_digest=b["digest"],
        expected_config_head="",
        expected_config_parent=legacy.commit_revision,
        anchors=(b["op_anchor"], b["frame_anchor"]),
        operator_anchor=b["op_anchor"],
    )
    _head, state, _policy = plane._operator_read()
    record = state["frames"]["frame-one"]["active"]
    assert record["authority"]["beadyard_id"] == owner
    assert record["receipt"]["lease"].get("beadyard_id") is None
    assert git(b["remote"], "rev-parse", hb.ref_name("frame-one")) == old_beat
    fresh_adoption = {
        **legacy_lease,
        "epoch": 2,
        "adopted_at": host_lease.now_stamp(),
        "expires_at": host_lease.now_stamp(time.time() + 900),
    }
    _signed, rejected = direct_push(
        "adopt", fresh_adoption, old_sha, "Bound adopt with retained old heartbeat"
    )
    assert rejected.returncode != 0 and "pre-receive hook declined" in rejected.stderr
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == old_sha
    bridge_lease = {**legacy_lease, "expires_at": host_lease.now_stamp(time.time() + 1000)}
    bridge_sha, bridge_result = direct_push(
        "renew", bridge_lease, old_sha, "Exact first legacy-to-bound renewal"
    )
    assert bridge_result.returncode == 0, bridge_result.stderr + bridge_result.stdout
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == bridge_sha
    _signed, rejected_again = direct_push(
        "renew",
        {**bridge_lease, "expires_at": host_lease.now_stamp(time.time() + 1100)},
        bridge_sha,
        "Second renewal with stale unbound heartbeat",
    )
    assert rejected_again.returncode != 0 and "pre-receive hook declined" in rejected_again.stderr
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == bridge_sha
    assert (
        publish_result(
            b, b["lease"](4, domain="beadhive/frame-heartbeat/v2", beadyard_id=owner)
        ).returncode
        == 0
    )
    with pytest.raises(ControlPlaneError, match="registration incarnation mismatch"):
        plane.accept_observation(
            "frame-one", expected=plane._read()[0], operator_key=str(b["operator"])
        )
    _signed, missing_registration = direct_push(
        "adopt", fresh_adoption, bridge_sha, "Bound beat without bound registration"
    )
    assert missing_registration.returncode != 0
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == bridge_sha
    bound_manifest = b["manifest"].model_copy(update={"beadyard_id": owner})
    plane.publish_registration_evidence(bound_manifest, signing_key=str(b["runtime"]))
    plane.accept_observation(
        "frame-one", expected=plane._read()[0], operator_key=str(b["operator"])
    )
    for sequence in (5, 6):
        assert (
            publish_result(
                b, b["lease"](sequence, domain="beadhive/frame-heartbeat/v2", beadyard_id=owner)
            ).returncode
            == 0
        )
        plane.accept_observation(
            "frame-one", expected=plane._read()[0], operator_key=str(b["operator"])
        )
    bound_beat = git(b["remote"], "rev-parse", hb.ref_name("frame-one"))
    foreign = publish_result(
        b, b["lease"](7, domain="beadhive/frame-heartbeat/v2", beadyard_id=str(uuid4()))
    )
    assert foreign.returncode != 0
    assert git(b["remote"], "rev-parse", hb.ref_name("frame-one")) == bound_beat
    fresh_sha, fresh_result = direct_push(
        "adopt", fresh_adoption, bridge_sha, "Fresh bound adoption"
    )
    assert fresh_result.returncode == 0, fresh_result.stderr + fresh_result.stdout
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == fresh_sha


@pytest.mark.parametrize("bound", [False, True])
def test_signed_authority_receive_rejects_reused_signer_holder_and_ungranted_epoch(backend, bound):
    from beadhive import hq_beadyard
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    plane = b["plane"]
    if bound:
        plane.config_store(operator_key=str(b["operator"])).publish_snapshot(
            (FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),),
            expected_revision="",
        )
        main = git(b["op_repo"], "rev-parse", "main")
        hq_beadyard.adopt_legacy(
            hq_dir=b["op_repo"], expected_revision=main, operator_key=b["operator"]
        )
        plane.bind_beadyard(expected=plane._read()[0], operator_key=str(b["operator"]))
    original_head, original, policy = plane._read()
    other_key = key(b["tmp"] / "other-runtime")
    for failure in ("signer", "holder", "epoch"):
        state = json.loads(json.dumps(original))
        state["revision"] += 1
        state["issued_at"] = time.time()
        if failure == "epoch":
            state["frames"]["frame-one"]["candidate"]["authority"]["epoch"] += 1
        else:
            original_record = state["frames"]["frame-one"]["candidate"]
            duplicate = json.loads(json.dumps(original_record))
            duplicate["authority"]["frame_id"] = "frame-two"
            if failure == "signer":
                duplicate["authority"]["holder_identity"] = "host-two"
            else:
                duplicate["public_key"] = other_key
                duplicate["authority"]["key_fingerprint"] = fingerprint(other_key)
            state["frames"]["frame-two"] = {
                "active": None,
                "candidate": duplicate,
                "retired": [],
                "epoch_floor": duplicate["authority"]["epoch"],
            }
        blob = git(b["op_repo"], "hash-object", "-w", "--stdin", data=json.dumps(state))
        tree = git(b["op_repo"], "mktree", data=f"100644 blob {blob}\tauthority.json\n")
        signed = git(
            b["op_repo"],
            "-c",
            "gpg.format=ssh",
            "-c",
            f"user.signingkey={b['operator']}",
            "commit-tree",
            "-S",
            tree,
            "-p",
            original_head,
            data=f"invalid {failure}\n",
        )
        remote = plane._remote(policy)
        result = git(
            b["op_repo"],
            "push",
            "--atomic",
            remote,
            f"{signed}:{guard.HEAD}",
            f"{signed}:{guard.WITNESS}{state['revision']:020d}",
            check=False,
        )
        assert result.returncode != 0 and "pre-receive hook declined" in result.stderr, failure
        assert plane._read()[0] == original_head


def test_legacy_binding_predicate_preserves_live_grant_bytes_and_rejects_expiry_revival(backend):
    from uuid import uuid4

    _revision, original, _policy = backend["plane"]._read()
    now = time.time()
    owner = str(uuid4())

    def bound_copy(previous):
        updated = json.loads(json.dumps(previous))
        updated["domain"] = guard.DOMAIN_V2
        updated["revision"] += 1
        updated["issued_at"] = now
        for entry in updated["frames"].values():
            for slot in ("active", "candidate"):
                if entry[slot] is not None:
                    entry[slot]["authority"]["beadyard_id"] = owner
        return updated

    valid = bound_copy(original)
    guard.validate_legacy_binding_transition(original, valid, trusted_now=now)
    for mutation in ("receipt", "floor", "retired", "expiry-extension", "backdate", "state"):
        proposed = json.loads(json.dumps(valid))
        candidate = proposed["frames"]["frame-one"]["candidate"]
        if mutation == "receipt":
            candidate["receipt"]["consecutive"] = 1
        elif mutation == "floor":
            proposed["frames"]["frame-one"]["epoch_floor"] += 1
        elif mutation == "retired":
            proposed["frames"]["frame-one"]["retired"].append(candidate)
        elif mutation == "expiry-extension":
            proposed["expires_at"] = original["expires_at"] + 1
        elif mutation == "backdate":
            proposed["issued_at"] = original["issued_at"] - 1
        else:
            candidate["state"] = "active"
        with pytest.raises(ValueError):
            guard.validate_legacy_binding_transition(original, proposed, trusted_now=now)
    expired = json.loads(json.dumps(original))
    expired["frames"]["frame-one"]["candidate"]["authority"]["candidate_expires_at"] = now - 1
    with pytest.raises(ValueError, match="incarnation beyond UUID"):
        guard.validate_legacy_binding_transition(expired, bound_copy(expired), trusted_now=now)


def test_explicit_git_identity_policy_refresh_recovers_partial_rotation(backend, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from beadhive import hq_beadyard, hq_beadyard_policy, hq_git_broker
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    legacy = (
        b["plane"]
        .config_store(operator_key=str(b["operator"]))
        .publish_snapshot(
            (FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),),
            expected_revision="",
        )
    )
    original_main = git(b["op_repo"], "rev-parse", "main")
    hq_beadyard.adopt_legacy(
        hq_dir=b["op_repo"], expected_revision=original_main, operator_key=b["operator"]
    )
    original_authority = b["plane"]._read()[0]
    b["plane"].bind_beadyard(expected=original_authority, operator_key=str(b["operator"]))
    original_policy = (b["remote"] / guard.POLICY).read_bytes()
    original_anchor = b["frame_anchor"].read_bytes()
    options = dict(
        expected_policy_digest=b["digest"],
        expected_config_head="",
        expected_config_parent=legacy.commit_revision,
        anchors=(b["op_anchor"], b["frame_anchor"]),
        operator_anchor=b["op_anchor"],
    )
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="anchor set"):
        hq_beadyard_policy.refresh_after_adoption(
            b["op_repo"], **{**options, "anchors": (b["op_anchor"],)}
        )
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="digest"):
        hq_beadyard_policy.refresh_after_adoption(
            b["op_repo"], **{**options, "expected_policy_digest": "0" * 64}
        )
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="original config HEAD"):
        hq_beadyard_policy.refresh_after_adoption(
            b["op_repo"], **{**options, "expected_config_parent": "0" * 40}
        )
    tampered_anchor = json.loads(original_anchor)
    tampered_anchor["policy_digest"] = "f" * 64
    b["frame_anchor"].write_text(json.dumps(tampered_anchor))
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="anchor changed"):
        hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)
    b["frame_anchor"].write_bytes(original_anchor)
    pinned_guard = b["remote"] / "bh-authority-guard.py"
    original_guard = pinned_guard.read_bytes()
    pinned_guard.write_bytes(original_guard + b"\n# unauthorized edit\n")
    with pytest.raises(ControlPlaneError, match="bytes changed"):
        hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)
    pinned_guard.write_bytes(original_guard)
    original_atomic = hq_beadyard_policy._atomic
    waiting = []

    def concurrent_receive_lock():
        with hq_git_broker.receive_lock(b["remote"], timeout=5):
            return True

    def stop_before_anchors(path, content, **kwargs):
        if path in {b["frame_anchor"], b["op_anchor"]}:
            waiting.append(pool.submit(concurrent_receive_lock))
            time.sleep(0.1)
            assert not waiting[0].done(), "a receive entered during policy rotation"
            raise hq_beadyard_policy.PolicyRefreshError("interrupted after policy")
        return original_atomic(path, content, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(hq_beadyard_policy, "_atomic", stop_before_anchors)
        with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="interrupted"):
            hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)
        assert waiting[0].result(timeout=5) is True
    assert (b["remote"] / guard.POLICY).read_bytes() != original_policy
    assert b["frame_anchor"].read_bytes() == original_anchor
    with pytest.raises(ControlPlaneError, match="trust anchor changed"):
        b["plane"]._policy()
    original_hook = (b["remote"] / "hooks/pre-receive").read_bytes()
    (b["remote"] / "hooks/pre-receive").write_bytes(original_hook + b"\n# changed\n")
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="receive hook changed"):
        hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)
    assert b["frame_anchor"].read_bytes() == original_anchor
    (b["remote"] / "hooks/pre-receive").write_bytes(original_hook)
    pending_path = hq_beadyard_policy._intent(b["remote"])
    pending_path.chmod(0o666)
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="custody changed"):
        hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)
    assert b["frame_anchor"].read_bytes() == original_anchor
    pending_path.chmod(0o600)
    anchor_updates = []

    def stop_after_one_anchor(path, content, **kwargs):
        if path in {b["frame_anchor"], b["op_anchor"]}:
            anchor_updates.append(path)
            if len(anchor_updates) == 2:
                raise hq_beadyard_policy.PolicyRefreshError("interrupted between anchors")
        return original_atomic(path, content, **kwargs)

    monkeypatch.setattr(hq_beadyard_policy, "_atomic", stop_after_one_anchor)
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="between anchors"):
        hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)
    active_digest = hq_beadyard_policy._digest((b["remote"] / guard.POLICY).read_bytes())
    matching = sum(
        json.loads(path.read_text())["policy_digest"] == active_digest
        for path in (b["op_anchor"], b["frame_anchor"])
    )
    assert matching == 1
    monkeypatch.setattr(hq_beadyard_policy, "_atomic", original_atomic)
    refreshed = hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)
    assert refreshed != b["digest"]
    assert hq_beadyard_policy._intent(b["remote"]).exists() is False
    assert hq_beadyard_policy._completion(b["remote"]).is_file()
    # The first response can be lost after the durable completion rename.
    assert hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options) == refreshed
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    cli_retry = CliRunner().invoke(
        app,
        [
            "hq",
            "beadyard-policy-refresh",
            "--expected-policy-digest",
            b["digest"],
            "--expected-config-head",
            "",
            "--expected-config-parent",
            legacy.commit_revision,
            "--anchor",
            str(b["op_anchor"]),
            "--anchor",
            str(b["frame_anchor"]),
            "--operator-anchor",
            str(b["op_anchor"]),
            "--confirm",
        ],
    )
    assert cli_retry.exit_code == 0, cli_retry.output
    assert json.loads(cli_retry.stdout)["policy_digest"] == refreshed
    receipt_path = hq_beadyard_policy._completion(b["remote"])
    original_receipt = receipt_path.read_bytes()
    altered_receipt = json.loads(original_receipt)
    altered_receipt["new_head"] = "0" * 40
    receipt_path.write_text(json.dumps(altered_receipt))
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="unrelated fields"):
        hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)
    receipt_path.write_bytes(original_receipt)
    assert b["plane"]._policy()["hive_policies"]["bh"]["config_head"] == (
        b["plane"].config_store().load_snapshot().commit_revision
    )
    before = json.loads(original_policy)
    after = json.loads((b["remote"] / guard.POLICY).read_bytes())
    expected = json.loads(original_policy)
    expected["hive_policies"]["bh"]["config_head"] = after["hive_policies"]["bh"]["config_head"]
    assert after == expected
    assert before["generation"] == after["generation"]
    assert b["plane"]._read()[0] != original_authority
    store = b["plane"].config_store(operator_key=str(b["operator"]))
    current = store.load_snapshot()
    store.publish_snapshot(
        (
            FleetConfigDocument(
                "fleet.yaml",
                "schema_version: 1\nmanaged_repos: []\nwork:\n  validate_cmd: just check\n",
            ),
            *(doc for doc in current.documents if doc.path != "fleet.yaml"),
        ),
        expected_revision=current.commit_revision,
    )
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="original config HEAD"):
        hq_beadyard_policy.refresh_after_adoption(b["op_repo"], **options)


def test_identity_policy_refresh_refuses_later_config_head(backend):
    from beadhive import hq_beadyard, hq_beadyard_policy
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    store = b["plane"].config_store(operator_key=str(b["operator"]))
    legacy = store.publish_snapshot(
        (FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),),
        expected_revision="",
    )
    original_main = git(b["op_repo"], "rev-parse", "main")
    adopted = hq_beadyard.adopt_legacy(
        hq_dir=b["op_repo"], expected_revision=original_main, operator_key=b["operator"]
    )
    after_adoption = store.load_snapshot()
    assert after_adoption.beadyard_id == adopted.beadyard_id
    store.publish_snapshot(
        (
            FleetConfigDocument(
                "fleet.yaml",
                "schema_version: 1\nmanaged_repos: []\nwork:\n  validate_cmd: just check\n",
            ),
            *(doc for doc in after_adoption.documents if doc.path != "fleet.yaml"),
        ),
        expected_revision=after_adoption.commit_revision,
    )
    with pytest.raises(hq_beadyard_policy.PolicyRefreshError, match="original config HEAD"):
        hq_beadyard_policy.refresh_after_adoption(
            b["op_repo"],
            expected_policy_digest=b["digest"],
            expected_config_head="",
            expected_config_parent=legacy.commit_revision,
            anchors=(b["op_anchor"], b["frame_anchor"]),
            operator_anchor=b["op_anchor"],
        )
    assert (
        json.loads((b["remote"] / guard.POLICY).read_text())["hive_policies"]["bh"]["config_head"]
        == ""
    )


def test_git_adoption_keeps_pinned_config_parent_when_another_operator_advances(
    backend, monkeypatch
):
    from beadhive import hq_beadyard, hq_fleet_config
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    store = b["plane"].config_store(operator_key=str(b["operator"]))
    legacy = store.publish_snapshot(
        (FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),),
        expected_revision="",
    )
    original_main = git(b["op_repo"], "rev-parse", "main")
    original_commit = hq_beadyard._commit_git_adoption
    monkeypatch.setattr(
        hq_beadyard,
        "_commit_git_adoption",
        lambda *_args: (_ for _ in ()).throw(
            hq_beadyard.BeadyardOperationError("interrupted before main CAS")
        ),
    )
    with pytest.raises(hq_beadyard.BeadyardOperationError, match="interrupted"):
        hq_beadyard.adopt_legacy(
            hq_dir=b["op_repo"], expected_revision=original_main, operator_key=b["operator"]
        )
    monkeypatch.setattr(hq_beadyard, "_commit_git_adoption", original_commit)
    with monkeypatch.context() as independent_host:
        independent_host.setattr(hq_fleet_config, "read_identity", lambda _root: None)
        advanced = store.publish_snapshot(
            (
                FleetConfigDocument(
                    "fleet.yaml",
                    "schema_version: 1\nmanaged_repos: []\nwork:\n  validate_cmd: just check\n",
                ),
            ),
            expected_revision=legacy.commit_revision,
        )
    with pytest.raises(hq_beadyard.BeadyardOperationError, match="config changed"):
        hq_beadyard.adopt_legacy(
            hq_dir=b["op_repo"], expected_revision=original_main, operator_key=b["operator"]
        )
    assert git(b["op_repo"], "rev-parse", "main") == original_main
    assert store._read(allow_legacy_bound=True)[0] == advanced.commit_revision
    assert hq_beadyard.inspect(b["op_repo"]).state == "pending"


def test_git_adoption_recovers_lost_completion_after_later_config_edit(backend, monkeypatch):
    from beadhive import hq_beadyard
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    store = b["plane"].config_store(operator_key=str(b["operator"]))
    original = store.publish_snapshot(
        (FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),),
        expected_revision="",
    )
    original_main = git(b["op_repo"], "rev-parse", "main")
    finish = hq_beadyard._finish_git_adoption

    def lost_completed_reply(root):
        finish(root)
        raise hq_beadyard.BeadyardOperationError("lost final adoption reply")

    monkeypatch.setattr(hq_beadyard, "_finish_git_adoption", lost_completed_reply)
    with pytest.raises(hq_beadyard.BeadyardOperationError, match="lost final"):
        hq_beadyard.adopt_legacy(
            hq_dir=b["op_repo"], expected_revision=original_main, operator_key=b["operator"]
        )
    first_bound = store.load_snapshot()
    assert first_bound.beadyard_id is not None
    assert first_bound.commit_revision != original.commit_revision
    assert hq_beadyard.inspect(b["op_repo"]).state == "bound"
    assert hq_beadyard._completed_original(b["op_repo"]) is not None
    later = store.publish_snapshot(
        (
            FleetConfigDocument(
                "fleet.yaml",
                "schema_version: 1\nmanaged_repos: []\nwork:\n  validate_cmd: just check\n",
            ),
            *(doc for doc in first_bound.documents if doc.path != "fleet.yaml"),
        ),
        expected_revision=first_bound.commit_revision,
    )
    (b["op_repo"] / "unrelated-staged.txt").write_text("operator work remains staged\n")
    git(b["op_repo"], "add", "unrelated-staged.txt")
    staged_before_retry = git(b["op_repo"], "status", "--porcelain")
    monkeypatch.setattr(hq_beadyard, "_finish_git_adoption", finish)
    retried = hq_beadyard.adopt_legacy(
        hq_dir=b["op_repo"], expected_revision=original_main, operator_key=b["operator"]
    )
    assert retried.state == "bound"
    assert retried.beadyard_id == first_bound.beadyard_id
    assert git(b["op_repo"], "status", "--porcelain") == staged_before_retry
    assert store.load_snapshot().commit_revision == later.commit_revision
    assert store.load_snapshot().documents == later.documents
    with pytest.raises(hq_beadyard.BeadyardOperationError, match="original revision"):
        hq_beadyard.adopt_legacy(
            hq_dir=b["op_repo"],
            expected_revision=later.commit_revision,
            operator_key=b["operator"],
        )


def test_config_schema_denies_pre_hash_and_privileged_invalid_git_carrier(backend):
    from beadhive import gitref
    from beadhive.hq_fleet_config import FleetConfigError
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    store = b["plane"].config_store(operator_key=str(b["operator"]))
    valid = (FleetConfigDocument("fleet.yaml", "schema_version: 1\n"),)
    first = store.publish_snapshot(valid, expected_revision="")
    invalid = (FleetConfigDocument("fleet.yaml", "schema_version: true\n"),)
    calls = []
    original_git = store.git

    def trace_git(*args, **kwargs):
        calls.append(args)
        return original_git(*args, **kwargs)

    store.git = trace_git
    with pytest.raises(FleetConfigError, match="schema_version"):
        store.publish_snapshot(invalid, expected_revision=first.commit_revision)
    assert calls == []  # rejected before hash-object, commit-tree, or remote access
    store.git = original_git
    assert store.load_snapshot().commit_revision == first.commit_revision

    # Simulate a privileged out-of-band signed carrier. Signature, generation,
    # revision witness, and bytes are authentic; the declared settings schema is not.
    state = json.loads(git(b["op_repo"], "show", f"{first.commit_revision}:config.json"))
    state["revision"] += 1
    state["documents"] = [asdict(invalid[0])]
    encoded = gitref.encode(state)
    blob = git(b["op_repo"], "hash-object", "-w", "--stdin", data=encoded)
    tree = git(b["op_repo"], "mktree", data=f"100644 blob {blob}\tconfig.json\n")
    bad_head = git(
        b["op_repo"],
        "-c",
        "gpg.format=ssh",
        "-c",
        f"user.signingkey={b['operator']}",
        "commit-tree",
        "-S",
        tree,
        "-p",
        first.commit_revision,
        data="Privileged invalid schema fixture\n",
    )
    git(b["remote"], "fetch", str(b["op_repo"]), bad_head)
    git(b["remote"], "update-ref", guard.CONFIG_HEAD, bad_head, first.commit_revision)
    git(b["remote"], "update-ref", f"{guard.CONFIG_WITNESS}{state['revision']:020d}", bad_head)
    with pytest.raises(FleetConfigError, match="schema_version"):
        store.load_snapshot()
    raw = store.inspect_raw_for_repair()
    assert raw.expected_revision == bad_head and raw.documents == invalid
    repaired = store.publish_snapshot(valid, expected_revision=raw.expected_revision)
    assert repaired.documents == valid


def test_fleet_config_rollback_expiry_and_protected_publication(backend):
    from beadhive.hq_fleet_config import FleetConfigError
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    store = b["plane"].config_store(operator_key=str(b["operator"]))
    docs = (FleetConfigDocument("fleet.yaml", "schema_version: 1\n"),)
    first = store.publish_snapshot(docs, expected_revision="")
    second = store.publish_snapshot(docs, expected_revision=first.commit_revision)
    # Operator-owned remote restore cannot roll back the head while newer witnesses survive.
    git(b["remote"], "update-ref", guard.CONFIG_HEAD, first.commit_revision)
    with pytest.raises(FleetConfigError, match="rollback"):
        store.load_snapshot()
    git(b["remote"], "update-ref", guard.CONFIG_HEAD, second.commit_revision)
    original_clock = b["plane"].clock
    b["plane"].clock = lambda: second.valid_until
    with pytest.raises(FleetConfigError, match="validity expired"):
        store.load_snapshot()
    b["plane"].clock = original_clock
    result = frame_process(
        b,
        """
import os, sys
from pathlib import Path
from beadhive.hq_control_plane import GitControlPlane
from beadhive.modules.config.domain.ports import FleetConfigDocument
plane = GitControlPlane(Path(sys.argv[1]), authority_anchor=os.environ['FRAME_AUTHORITY_ANCHOR'])
plane.config_store(operator_key=sys.argv[2]).publish_snapshot(
    (FleetConfigDocument('fleet.yaml', 'schema_version: 1\\n'),), expected_revision=sys.argv[3])
""",
        second.commit_revision,
    )
    assert result.returncode != 0
    assert "operator custody" in result.stderr
    assert store.load_snapshot().commit_revision == second.commit_revision


def test_attach_fleet_config_reads_only_host_bootstrap(backend, monkeypatch):
    from beadhive.hq_control_plane import attach_fleet_config, control_plane
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    snapshot = (
        b["plane"]
        .config_store(operator_key=str(b["operator"]))
        .publish_snapshot(
            (FleetConfigDocument("fleet.yaml", "schema_version: 1\n"),), expected_revision=""
        )
    )
    monkeypatch.setattr(config, "load", lambda: pytest.fail("recursive effective config load"))
    monkeypatch.setattr(
        config,
        "load_host",
        lambda: {"hq": {"mode": "git", "authority_anchor": str(b["op_anchor"])}},
    )
    _, readback = attach_fleet_config(b["op_repo"])
    assert readback.commit_revision == snapshot.commit_revision
    assert control_plane(b["op_repo"]).authority_anchor == b["op_anchor"]
    for mode in ("dolt-server", "invalid"):
        with pytest.raises(ControlPlaneError, match="unsupported HQ configuration bootstrap mode"):
            attach_fleet_config(b["op_repo"], bootstrap={"mode": mode})


def test_fleet_config_refuses_credential_paths_and_duplicate_documents(backend):
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    store = b["plane"].config_store(operator_key=str(b["operator"]))
    fleet = FleetConfigDocument("fleet.yaml", "schema_version: 1\n")
    for documents in (
        (fleet, FleetConfigDocument("host.yaml", "host-only")),
        (fleet, FleetConfigDocument("../credential", "private")),
        (fleet, fleet),
    ):
        with pytest.raises(ValueError):
            store.publish_snapshot(documents, expected_revision="")
    assert not git(b["remote"], "show-ref", guard.CONFIG_HEAD, check=False).returncode == 0


def test_raw_frame_receive_cannot_publish_config_or_witness(backend):
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    snapshot = (
        b["plane"]
        .config_store(operator_key=str(b["operator"]))
        .publish_snapshot(
            (FleetConfigDocument("fleet.yaml", "schema_version: 1\n"),), expected_revision=""
        )
    )
    # Raw Git cannot bypass adapter-level role checks, even with an operator-signed object.
    code = """
import os, subprocess, sys
from pathlib import Path
from beadhive.hq_control_plane import GitControlPlane
plane = GitControlPlane(Path(sys.argv[1]), authority_anchor=os.environ['FRAME_AUTHORITY_ANCHOR'])
policy = plane._policy()
remote = plane._remote(policy)
git = policy['executables']['git']['path']
subprocess.run([git, '-c', 'protocol.ext.allow=always', 'fetch', remote, sys.argv[3]],
               cwd=plane.hq_dir, check=True)
result = subprocess.run([git, '-c', 'protocol.ext.allow=always', 'push', remote,
                         sys.argv[3] + ':refs/bh/config-witness/00000000000000000002'],
                        cwd=plane.hq_dir, capture_output=True, text=True)
print(result.stderr)
raise SystemExit(result.returncode)
"""
    result = frame_process(b, code, snapshot.commit_revision)
    assert result.returncode != 0
    assert "frame cannot write configuration" in result.stdout, result.stderr + result.stdout
    assert b["plane"].config_store().load_snapshot().commit_revision == snapshot.commit_revision


def test_git_composite_snapshot_refuses_without_joining_independent_reads(tmp_path, monkeypatch):
    plane = GitControlPlane(tmp_path)
    monkeypatch.setattr(plane, "watch_state", lambda *_: pytest.fail("independent authority read"))
    monkeypatch.setattr(plane, "config_store", lambda **_: pytest.fail("independent config read"))
    with pytest.raises(ControlPlaneError, match="atomic config/authority snapshot unsupported"):
        plane.load_config_authority_snapshot("frame-a")


def test_eligibility_bracket_after_new_beat_admission_and_expiry_waiver(backend, monkeypatch):
    """Bracketed eligibility reads, then the expired-authority waiver, on one admitted frame.

    The waiver half needs only an admitted frame with a beat 4 (bh-88f8w); it starts where the
    bracket ends instead of rebuilding three beats and an admission.
    """
    b = backend
    for seq in (1, 2, 3):
        b["accept"](seq)
    apply(b, "admit")
    publish(b, b["lease"](4, state_seen="active"))
    # One opening and one closing authority read bracket the whole decision (bh-a6cm3):
    # desired state and the heartbeat's trusted authority come from the opening read.
    plane, reads, original_read = b["plane"], [], b["plane"]._read
    plane._read = lambda **kw: reads.append(kw) or original_read(**kw)
    plane.fetch_config = plane.watch_state = lambda *_a, **_k: pytest.fail("independent read")
    try:
        revision, desired, observation = plane.read_eligibility(b["manifest"])
    finally:
        del plane._read, plane.fetch_config, plane.watch_state
    assert len(reads) == 2
    assert revision == b["plane"]._read()[0]
    assert desired["state"] == "active"
    assert observation.verified and not observation.fresh and observation.lease.seq == 4
    b["plane"].accept_observation("frame-one", expected=revision, operator_key=str(b["operator"]))
    revision, desired, observation = b["plane"].read_eligibility(b["manifest"])
    assert revision == b["plane"]._read()[0]
    assert observation.verified and observation.fresh and observation.lease.seq == 4

    # BH_HQ_AUTHORITY_ENFORCE=false (UNSUPPORTED, bh-6pqul) reads expired Git authority.
    before, state, _ = b["plane"]._read()
    expired = b["plane"]._write(state, before, str(b["operator"]), duration=60)
    # Publish and verify a live signed authority before advancing only the reader.
    # A one-second wall-clock lease can expire inside signed Git publication under load.
    monkeypatch.setattr(b["plane"], "clock", lambda: state["expires_at"] + 1)
    with pytest.raises(ControlPlaneError, match="expired"):
        b["plane"].read_eligibility(b["manifest"])
    monkeypatch.setenv("BH_HQ_AUTHORITY_ENFORCE", "false")
    revision, desired, _observation = b["plane"].read_eligibility(b["manifest"])
    assert revision == expired and desired["state"] == "active"
    monkeypatch.setenv("BH_HQ_AUTHORITY_ENFORCE", "true")
    with pytest.raises(ControlPlaneError, match="expired"):
        b["plane"].read_eligibility(b["manifest"])


def test_hive_ownership_rejects_unrelated_origin(backend):
    b = backend
    assert b["plane"].read_hive_lease("bh") is None
    git(b["op_repo"], "remote", "set-url", "origin", str(b["tmp"] / "untrusted.git"))
    with pytest.raises(ControlPlaneError, match="origin differs"):
        b["plane"].read_hive_lease("bh")


def test_real_frame_signed_hive_lease_adopt_renew_and_cordoned_release(backend):
    b = backend
    for seq in (1, 2, 3):
        b["accept"](seq)
    apply(b, "admit")
    code = """
import sys,os,json
from pathlib import Path
from beadhive import config,host,host_lease
config.load_host = lambda: {"hq": {"authority_anchor": os.environ["FRAME_AUTHORITY_ANCHOR"]}}
config.load = lambda: {"managed_repos": []}
host.host_id = lambda: "host-one"
host.signing_key = lambda: sys.argv[2]
# Canonical fixture catalog is provisioned separately in protected server policy.
from beadhive import registry
registry.resolve_hive = lambda cfg,prefix: {"prefix": "bh", "requires": {"isolation": "kvm"}}
cwd=Path(sys.argv[1])
a=host_lease.adopt("origin","bh",host_id="host-one",label="fixture",cwd=cwd)
r=host_lease.renew("origin","bh",host_id="host-one",cwd=cwd)
assert a.lease.epoch == r.lease.epoch
assert a.sha != r.sha
print(json.dumps({"epoch": r.lease.epoch,"sha": r.sha}))
"""
    result = frame_process(b, code)
    assert result.returncode == 0, result.stderr + result.stdout
    assert json.loads(result.stdout)["epoch"] == 1
    # Separate bounded operations and accept a real new heartbeat before the loop tick.
    b["accept"](4, state_seen="active")
    keeper_code = (
        code.split("a=host_lease.adopt")[0]
        + """
from beadhive import localloop
config.hq_dir=lambda:cwd
registry.hive_dir_for=lambda cfg,hive:cwd
registry.entry_for_dir=lambda cfg,directory:{"prefix":"bh","requires":{"isolation":"kvm"}}
keeper=localloop.lease_keeper_for("bh",cfg={"host":{"lease":{"ttl":30,"renew_interval":10000}}},hive_dir=cwd)
assert isinstance(keeper.keeper,localloop.HostLeaseKeeper)
status=keeper.renew(active=True)
assert status.held and status.renewed,status
"""
    )
    result = frame_process(b, keeper_code)
    assert result.returncode == 0, result.stderr + result.stdout
    apply(b, "cordon")
    release_code = """
import sys,os
from pathlib import Path
from beadhive import config,host,host_lease
config.load_host=lambda: {"hq":{"authority_anchor":os.environ["FRAME_AUTHORITY_ANCHOR"]}}
host.host_id=lambda:"host-one"
host.signing_key=lambda:sys.argv[2]
out=host_lease.release("origin","bh",host_id="host-one",cwd=Path(sys.argv[1]))
assert out.lease.is_tombstone
"""
    result = frame_process(b, release_code)
    assert result.returncode == 0, result.stderr + result.stdout


def test_frame_hive_lease_guard_rejects_forgery_binding_and_cas_replays(backend, monkeypatch):
    b = backend
    for seq in (1, 2, 3):
        b["accept"](seq)
    apply(b, "admit")
    code = """
import sys,os,time
from pathlib import Path
from beadhive import host,host_lease
from beadhive.hq_control_plane import GitControlPlane
host.host_id=lambda:"host-one"
host.signing_key=lambda:sys.argv[2]
plane=GitControlPlane(Path(sys.argv[1]),authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
lease=host_lease.HostLease("host-one","fixture",1,host_lease.now_stamp(),host_lease.now_stamp(time.time()+900))
print(plane.publish_hive_lease("bh",lease,expected="",operation="adopt"))
"""
    result = frame_process(b, code)
    assert result.returncode == 0, result.stderr + result.stdout
    sha = result.stdout.strip()
    base = json.loads(git(b["repo"], "show", f"{sha}:hive-lease.json"))
    import copy

    for failure in ("holder", "incarnation", "authority", "expected", "unsigned", "wrong_signer"):
        data = copy.deepcopy(base)
        data["operation"] = "renew"
        data["expected_lease_sha"] = sha
        if failure == "holder":
            data["lease"]["host_id"] = "host-two"
        elif failure == "incarnation":
            data["authority"]["epoch"] += 1
        elif failure == "authority":
            data["authority_revision"] = "0" * 40
        elif failure == "expected":
            data["expected_lease_sha"] = "f" * 40
        blob = git(b["repo"], "hash-object", "-w", "--stdin", data=json.dumps(data))
        tree = git(b["repo"], "mktree", data=f"100644 blob {blob}\thive-lease.json\n")
        args = [
            "-c",
            "gpg.format=ssh",
            "-c",
            f"user.signingkey={b['operator'] if failure == 'wrong_signer' else b['runtime']}",
            "commit-tree",
        ]
        if failure != "unsigned":
            args.append("-S")
        forged = git(b["repo"], *args, tree, data=f"forged {failure}\n")
        result = raw_frame_push(b, f"{forged}:refs/bh/lease/bh")
        assert result.returncode != 0 and "pre-receive hook declined" in result.stderr, failure
        assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == sha
    # Read-side intake must honor exactly the same protected policy validity.
    old_clock = b["plane"].clock
    expiry = b["plane"]._policy()["hive_policies"]["bh"]["valid_until"]
    b["plane"].clock = lambda: expiry - 0.001
    assert b["plane"].read_hive_lease("bh", holder_identity="host-one") is not None
    b["plane"].clock = lambda: expiry
    assert b["plane"].read_hive_lease("bh", holder_identity="host-one") is None
    b["plane"].clock = old_clock
    # A config read cannot mask concurrent authority revocation.
    factory = b["plane"].config_store
    store = factory()
    original_read = store._read

    def revoke_during_config():
        result = original_read()
        apply(b, "cordon")
        return result

    store._read = revoke_during_config
    monkeypatch.setattr(b["plane"], "config_store", lambda: store)
    with pytest.raises(ControlPlaneError, match="authority changed"):
        b["plane"].read_hive_lease("bh", holder_identity="host-one")
    monkeypatch.setattr(b["plane"], "config_store", factory)
    # Revoked/retired exact signer cannot resume intake, even with current authority revision.
    apply(b, "retire")
    data = copy.deepcopy(base)
    data["operation"] = "renew"
    data["authority_revision"] = b["plane"]._read()[0]
    data["expected_lease_sha"] = sha
    blob = git(b["repo"], "hash-object", "-w", "--stdin", data=json.dumps(data))
    tree = git(b["repo"], "mktree", data=f"100644 blob {blob}\thive-lease.json\n")
    forged = git(
        b["repo"],
        "-c",
        "gpg.format=ssh",
        "-c",
        f"user.signingkey={b['runtime']}",
        "commit-tree",
        "-S",
        tree,
        data="retired renewal\n",
    )
    assert raw_frame_push(b, f"{forged}:refs/bh/lease/bh").returncode != 0
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == sha


def test_verified_operator_anchor_preserves_config_only_legacy_executor(backend, monkeypatch):
    from beadhive import frame_eligibility

    b = backend
    monkeypatch.setattr(
        config,
        "load_host",
        lambda: {"hq": {"mode": "git", "authority_anchor": str(b["op_anchor"])}},
    )
    assert frame_eligibility.decision_for("legacy-unenrolled", hq_dir=b["op_repo"]) is None

    # An operator anchor proves this host has no frame role; it cannot repair an
    # unsupported SQL config mode without an explicit selected HOST SQL binding.
    monkeypatch.setattr(
        config,
        "load_host",
        lambda: {"hq": {"mode": "dolt-server", "authority_anchor": str(b["op_anchor"])}},
    )
    decision = frame_eligibility.decision_for("legacy-unenrolled", hq_dir=b["op_repo"])
    assert dict(decision.predicates) == {"authority_available": False}


def test_config_head_advance_fences_old_hive_projection(backend):
    from beadhive.modules.config.domain.ports import FleetConfigDocument

    b = backend
    for seq in (1, 2, 3):
        b["accept"](seq)
    apply(b, "admit")
    code = """
import sys,os,time
from pathlib import Path
from beadhive import host,host_lease
from beadhive.hq_control_plane import GitControlPlane
host.host_id=lambda:"host-one"
host.signing_key=lambda:sys.argv[2]
plane=GitControlPlane(Path(sys.argv[1]),authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
lease=host_lease.HostLease("host-one","fixture",1,host_lease.now_stamp(),host_lease.now_stamp(time.time()+900))
print(plane.publish_hive_lease("bh",lease,expected="",operation="adopt"))
"""
    result = frame_process(b, code)
    assert result.returncode == 0, result.stderr + result.stdout
    sha = result.stdout.strip()
    assert b["plane"].read_hive_lease("bh", holder_identity="host-one") is not None
    b["plane"].config_store(operator_key=str(b["operator"])).publish_snapshot(
        (FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n"),),
        expected_revision="",
    )
    assert b["plane"].read_hive_lease("bh", holder_identity="host-one") is None
    code = code.replace('expected="",operation="adopt"', f'expected="{sha}",operation="renew"')
    result = frame_process(b, code)
    assert result.returncode != 0 and "pre-receive hook declined" in result.stderr
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == sha
    release_code = """
import sys,os
from pathlib import Path
from beadhive import config,host,host_lease
config.load_host=lambda:{"hq":{"authority_anchor":os.environ["FRAME_AUTHORITY_ANCHOR"]}}
host.host_id=lambda:"host-one"
host.signing_key=lambda:sys.argv[2]
out=host_lease.release("origin","bh",host_id="host-one",cwd=Path(sys.argv[1]))
assert out.lease.is_tombstone
"""
    result = frame_process(b, release_code)
    assert result.returncode == 0, result.stderr + result.stdout


@pytest.mark.parametrize("backend", [("bh", "stale", "quarantine", "retire")], indirect=True)
def test_real_foreign_holder_takeover_requires_authenticated_incumbent_evidence(backend):
    b = backend
    for seq in (1, 2, 3):
        b["accept"](seq)
    apply(b, "admit")
    runtime = b["repo"] / "second-runtime"
    public = key(runtime)
    second_authority = replace(
        b["authority"],
        frame_id="frame-two",
        holder_identity="host-two",
        instance_ref="vm-two",
        key_fingerprint=fingerprint(public),
    )
    second_manifest = b["manifest"].model_copy(
        update={"frame_id": "frame-two", "host_id": "host-two", "instance_ref": "vm-two"}
    )
    hosts.save(b["repo"], second_manifest)
    b["plane"].grant(
        second_authority,
        public,
        b["desired"],
        expected=b["plane"]._read()[0],
        operator_key=str(b["operator"]),
    )
    second = {**b, "runtime": runtime, "manifest": second_manifest}
    register = """
import sys,os
from pathlib import Path
from beadhive import hosts
from beadhive.hq_control_plane import GitControlPlane
plane=GitControlPlane(Path(sys.argv[1]),authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
plane.publish_registration_evidence(hosts.load(Path(sys.argv[1]),"host-two"),signing_key=sys.argv[2])
"""
    result = frame_process(second, register)
    assert result.returncode == 0, result.stderr + result.stdout
    for seq in (1, 2, 3):
        lease = b["lease"](seq).model_copy(
            update={
                "frame_id": "frame-two",
                "holderIdentity": "host-two",
                "instance_ref": "vm-two",
                "key_id": second_authority.key_fingerprint,
            }
        )
        publish(second, lease)
        b["plane"].accept_observation(
            "frame-two", expected=b["plane"]._read()[0], operator_key=str(b["operator"])
        )
    plan = b["plane"].lifecycle("admit", "frame-two")
    b["plane"].lifecycle(
        "admit",
        "frame-two",
        "apply",
        expected=plan["revision"],
        expected_host_id=plan["host_id"],
        expected_release=plan["release"],
        operator_key=str(b["operator"]),
        confirm=True,
    )
    # Separate canonical hives retain monotonic lease epochs for each independent case.
    create = """
import sys,os,time,json
from pathlib import Path
from beadhive import host,host_lease
from beadhive.hq_control_plane import GitControlPlane
host.host_id=lambda:"host-one"
host.signing_key=lambda:sys.argv[2]
plane=GitControlPlane(Path(sys.argv[1]),authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
leases={}
for prefix in ("bh","stale","quarantine","retire"):
 lease=host_lease.HostLease("host-one","incumbent",1,host_lease.now_stamp(),host_lease.now_stamp(time.time()+900))
 leases[prefix]=plane.publish_hive_lease(prefix,lease,expected="",operation="adopt")
print(json.dumps(leases))
"""
    result = frame_process(b, create)
    assert result.returncode == 0, result.stderr + result.stdout
    incumbent = json.loads(result.stdout)
    attempt = """
import sys,os,time
from pathlib import Path
from beadhive import host,host_lease
from beadhive.hq_control_plane import GitControlPlane
host.host_id=lambda:"host-two"
host.signing_key=lambda:sys.argv[2]
plane=GitControlPlane(Path(sys.argv[1]),authority_anchor=os.environ["FRAME_AUTHORITY_ANCHOR"])
lease=host_lease.HostLease("host-two","challenger",2,host_lease.now_stamp(),host_lease.now_stamp(time.time()+900))
print(plane.publish_hive_lease(sys.argv[3],lease,expected=sys.argv[4],operation="adopt"))
"""
    result = frame_process(second, attempt, "bh", incumbent["bh"])
    assert result.returncode != 0 and "pre-receive hook declined" in result.stderr
    assert git(b["remote"], "rev-parse", "refs/bh/lease/bh") == incumbent["bh"]
    # Receipt aging by data: this HQ's plane timeline lags the real clock by
    # STALE_TIMELINE_LAG_S, so a 30 s lease beat is already older than its lease to the
    # pre-receive hook (real clock) the moment it is accepted. No real wait, no clock rewind.
    b["accept"](4, state_seen="active", leaseDurationSeconds=30, intervalSeconds=1)
    for prefix in ("stale", "quarantine", "retire"):
        if prefix == "quarantine":
            apply(b, "quarantine")
        elif prefix == "retire":
            apply(b, "retire")
        result = frame_process(second, attempt, prefix, incumbent[prefix])
        assert result.returncode == 0, result.stderr + result.stdout
        assert git(b["remote"], "rev-parse", f"refs/bh/lease/{prefix}") == result.stdout.strip()
        current = b["plane"].read_hive_lease(prefix, holder_identity="host-two")
        assert current.host_id == "host-two" and current.epoch == 2


def test_broker_starts_when_the_base_tmp_dir_exceeds_the_unix_socket_limit(tmp_path):
    """bh-qdeecs: a runner's long pytest base dir must not push the broker socket past 107 bytes."""
    long_root = tmp_path.joinpath(*["long-base-directory-segment"] * 5, "prepared")
    long_root.mkdir(parents=True)
    assert len(bytes(long_root / "live" / "broker" / "git.sock")) > 110

    prepared = _PreparedHq(long_root, ("bh",), stale=False)

    endpoint = prepared.values["endpoint"]
    assert len(bytes(endpoint)) < 108
    assert not str(endpoint).startswith(str(long_root))
    process = prepared.start_broker(
        prepared.values["remote"], endpoint, prepared.root / "long-broker.log"
    )
    try:
        assert endpoint.exists()
    finally:
        process.terminate()
        process.wait(timeout=5)
        worker_exit.discard(process)
