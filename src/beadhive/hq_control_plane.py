"""HQ port with protected Git authority, independent observer, and admission."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from . import config, gitref, hq_authority_ceiling, hq_git_broker, hq_manifest_guard
from . import hq_authority_enforce as authority_mode
from . import hq_authority_guard as guard
from .hq_authority_enforce import enforced as authority_enforced
from .hq_port import (
    HqDeadline,
    HqOutcomeUnknown,
    HqRefused,
    HqRouteError,
    HqUnavailable,
    configured_route,
)
from .run import run

if TYPE_CHECKING:
    from .host_heartbeat_core import AuthoritySnapshot
    from .modules.config.domain.ports import FleetConfigSnapshot


def _signed_expiry(issued_at, duration, ceiling):
    """The sentinel without ``duration``; else ``issued_at + duration`` under the ceiling."""
    try:
        return hq_authority_ceiling.signed_expiry(issued_at, duration, ceiling)
    except ValueError as exc:
        raise ControlPlaneError(str(exc)) from None


class ControlPlaneError(ValueError):
    """Unavailable protection, rejected authority, or unsupported binding."""


def _unavailable(message, code, exc):
    """Refusal text: stable `code` plus the underlying ValueError's message (bh-ay9lb).

    Only ``str(exc)`` is surfaced (never a repr or payload), collapsed to one line and
    bounded, so an operator sees why without an exception hook."""
    reason = " ".join(str(exc).split())[:200] or "unspecified"
    return f"{message} [{code}]: {reason}"


def _frame_rebind_caveat(route):
    """The qualification of the ``hive_policy_bound`` repair (bh-vjfwrc, bh-fkuzyn): on the api
    route hq-service v0.1.9 keeps the frame's principal (v0.1.8 renames it and needs a Gateway
    re-point); on the direct-SQL route the frame keeps its provisioned one (bh-hdx4c7)."""
    from .hq_rebind_principal import caveat

    return caveat(route)


def _require_operator_key(operator_key):
    """Key-less operator mutations are trusted-mode only (bh-l4q0s); refuse before any I/O."""
    if authority_mode.key_required(operator_key):
        raise ControlPlaneError("mutation requires separate --operator-key")


class CommittedManifestAbsent(FileNotFoundError):
    """A verified selected snapshot contains no document for this host."""


def _reject_reason(stored):
    """Redacted reason code from a receiver ``rejected`` result's revision column (bh-uy398)."""
    prefix = "reject:"
    code = stored[len(prefix) :] if isinstance(stored, str) and stored.startswith(prefix) else ""
    return code if code and code.replace("_", "").isalnum() and len(code) <= 40 else "unspecified"


class HqLeaseUnknown(ControlPlaneError):
    """An exact frame proposal may have been accepted; do not refresh its CAS.

    ``reason`` says why the acknowledgment is unknown: ``"deadline"`` (the operation budget ran
    out while polling), ``"transport"`` (a connection/credential failure after the proposal
    committed) or ``"unknown"`` (the submit COMMIT itself was uncertain). The text carries only
    the request id, digest and original CAS revision — never a credential or driver exception.
    """

    def __init__(self, request_id, request_sha256, expected_revision, reason="unknown"):
        self.request_id = request_id
        self.request_sha256 = request_sha256
        self.expected_revision = expected_revision
        self.reason = reason
        cause = {
            "deadline": "the operation deadline was exhausted while awaiting the result",
            "transport": "the result read failed after the proposal committed",
        }.get(reason, "the proposal COMMIT outcome is uncertain")
        super().__init__(
            f"HQ hive lease acknowledgment unknown for request {request_id} "
            f"(digest sha256:{request_sha256}) against original revision {expected_revision}: "
            f"{cause}. The signed proposal is committed or may be; this is NOT evidence that "
            f"HQ is unreachable"
        )


@dataclass(frozen=True)
class HqConsistencyToken:
    """Provider-issued identity of one qualified config/authority read boundary."""

    backend_identity: str
    generation: str
    revision: str

    def __post_init__(self):
        if any(
            not isinstance(value, str) or not value
            for value in (self.backend_identity, self.generation, self.revision)
        ):
            raise ControlPlaneError("HQ consistency token requires backend/generation/revision")


@dataclass(frozen=True)
class ConfigAuthoritySnapshot:
    """Both immutable views from one provider-qualified authoritative transaction.

    Only the backend issues this result; joining independent reads does not qualify.
    The token revision identifies the combined read, while config.commit_revision and
    authority.authority.config_revision retain their distinct document/policy meaning.
    SQL must reject mixed, revoked or expired facts before returning this result.
    """

    token: HqConsistencyToken
    config: FleetConfigSnapshot
    authority: AuthoritySnapshot

    def __post_init__(self):
        from .host_heartbeat_core import AuthoritySnapshot
        from .modules.config.domain.ports import FleetConfigSnapshot

        if (
            not isinstance(self.token, HqConsistencyToken)
            or not isinstance(self.config, FleetConfigSnapshot)
            or not isinstance(self.authority, AuthoritySnapshot)
            or self.token.backend_identity != self.config.backend_identity
            or self.token.generation != self.config.generation
            or self.authority.authority.beadyard_id != self.config.beadyard_id
            or max(self.config.fetched_at, self.authority.checked_at)
            >= min(self.config.valid_until, self.authority.valid_until)
        ):
            raise ControlPlaneError("inconsistent HQ config/authority provenance")


class HqControlPlane(Protocol):
    def load_host_manifest(self, host_id: str): ...
    def fetch_config(self, frame: str, *, holder_identity: str | None = None) -> dict: ...
    def publish_registration(self, manifest: str, *, attempts: int = 3) -> bool: ...
    def heartbeat(self, lease, *, signing_key: str) -> str: ...
    def watch_state(self, frame: str): ...
    def authority_status(self) -> dict: ...
    def eligibility_authority_status(self) -> dict: ...
    def observe(self, manifest, *, now=None, observer_dir=None): ...
    def read_eligibility(self, manifest, *, now=None): ...
    def read_hive_lease(self, prefix, *, holder_identity=None): ...
    def read_hive_lease_record(self, prefix, *, holder_identity=None): ...
    def publish_hive_lease(self, prefix, lease, *, expected, operation, force=False): ...
    def config_store(self, *, operator_key=None, duration=None, ceiling=None): ...
    def load_config_authority_snapshot(
        self, frame: str, *, revision: str | None = None
    ) -> ConfigAuthoritySnapshot: ...
    def heartbeat_reference(self, lease): ...
    def publish_registration_evidence(self, manifest, *, signing_key): ...
    def grant(self, authority, public_key, desired, *, expected, operator_key): ...
    def accept_observation(self, frame, *, expected, operator_key, holder_identity=""): ...
    def renew(self, *, expected, operator_key, duration=None, ceiling=None, frame=None): ...
    def lifecycle(
        self,
        verb,
        frame,
        action="plan",
        *,
        expected="",
        expected_host_id="",
        expected_release="",
        operator_key="",
        confirm=False,
        supersede=False,
        deadline=None,
        emergency_prefix="",
        emergency_reason="",
        emergency_duration=600,
        execution_digest="",
    ): ...


OPEN_ADMISSION_REFUSED = (
    "open admission requires a trusted fleet: the operator runs `bh hq authority mode-trusted "
    "--operator-key <key> --confirm` once; until then a frame joins through `bh hq authority "
    "grant` and `bh host` lifecycle admit"
)


def session_only_lease_refusal(prefix: str, operation: str) -> str:
    """Why a session-only frame cannot move its own hive lease, and what can (bh-rlzab).

    A 0.23 session-only incarnation (server-stamped ``_session``/``_evidence`` rows, no signed
    inbox table) has nowhere to publish a signed hive-lease proposal, and a frame holds only
    ``SELECT`` on the placement row. Placement is then the director's: name the verb rather
    than surface the runtime's internal "has no signed inbox"."""
    return (
        f"{prefix}: this frame's incarnation is session-only (server-stamped session rows, no "
        f"signed inbox), so it cannot publish a hive-lease {operation} itself: placement is the "
        f"director's on a session-only frame. From a host with the director credential "
        f"(BH_HQ_OPERATOR_SETTINGS or --operator-settings carrying hq.sql.placement_writer) run "
        f"`bh hq placement show {prefix}` for the revision, then "
        f"`bh hq placement release {prefix} --expected-revision <R> --confirm` to release it, "
        f"or `bh hq placement place {prefix} --frame <frame> --expected-revision <R> --confirm` "
        f"to move it directly. No hive-lease proposal was published."
    )


def open_admission_guard(desired: dict) -> dict:
    """Open admission (bh-taa04.3): in a TRUSTED fleet a registering frame is admitted directly
    — one authority write recording its holder identity, instance and runtime key as an
    ACTIVE, declared incarnation — with no operator grant record, no enrollment/observation
    gate (``observe`` / ``lifecycle admit``) and no operator key. Cordon, drain and retire
    still act on the record like on any other.

    Trust delta: in a trusted fleet anything that can reach HQ with write access and register
    can join. Refused (fail closed) unless this process has learned a trusted fleet default.
    Returns the desired policy with ``declared`` set."""
    if not authority_mode.fleet_trusted():
        raise ControlPlaneError(OPEN_ADMISSION_REFUSED)
    if not isinstance(desired, dict):
        raise ControlPlaneError("open admission requires the frame's desired policy")
    return {**desired, "declared": True}


def _git(directory, *args, data=None):
    forbidden = {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
    if any(name in os.environ for name in forbidden):
        raise ControlPlaneError("Git environment injection is unsupported for authority operations")
    result = run(
        ["git", *args],
        cwd=str(directory),
        capture=True,
        check=False,
        text_input=data,
        timeout=gitref.GIT_TIMEOUT,
    )
    if result.returncode:
        raise ControlPlaneError(gitref.message(result))
    return (result.stdout or "").strip()


def fingerprint(public_key):
    return guard.fingerprint(public_key)


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _hook_text(remote, policy):
    return (
        f"#!{policy['interpreter']}\nimport runpy\n"
        f"runpy.run_path({str(remote / 'bh-authority-guard.py')!r}, run_name='__main__')\n"
    )


def install_guard(
    hq_dir,
    operator_public_key,
    generation,
    *,
    interpreter=None,
    confirm_server_custody=False,
    hive_policies=None,
):
    if not confirm_server_custody or not generation:
        raise ControlPlaneError("explicit operator server custody and recovery generation required")
    guard.validate_hive_policies(hive_policies or {})
    url = _git(hq_dir, "remote", "get-url", "origin")
    if url.startswith("file://"):
        url = url[7:]
    if ":" in url:
        raise ControlPlaneError("provisioning requires a controlled local bare HQ")
    remote = (Path(hq_dir) / url).resolve()
    if _git(remote, "rev-parse", "--is-bare-repository") != "true":
        raise ControlPlaneError("controlled bare HQ required")
    policy_path, hook = remote / guard.POLICY, remote / "hooks/pre-receive"
    if (
        hook.exists()
        or policy_path.exists()
        or _git(
            remote,
            "for-each-ref",
            "--format=%(refname)",
            guard.HEAD,
            guard.WITNESS,
            guard.CONFIG_HEAD,
            guard.CONFIG_WITNESS,
        )
    ):
        raise ControlPlaneError("existing authority protection requires out-of-band recovery")
    interpreter = str(Path(interpreter or sys.executable).resolve())
    if not os.access(interpreter, os.X_OK):
        raise ControlPlaneError("explicit executable server interpreter required")
    anchor = remote / "bh-authority-operators"
    anchor.write_text("operator " + operator_public_key.strip() + "\n")
    server_guard, server_broker = remote / "bh-authority-guard.py", remote / "bh-git-broker.py"
    server_guard.write_bytes(Path(guard.__file__).read_bytes())
    server_broker.write_bytes(Path(hq_git_broker.__file__).read_bytes())
    from ruamel import yaml

    from .hosts import HostManifest

    libraries = remote / "bh-guard-libs"
    yaml_source = Path(yaml.__file__).parent
    for source in yaml_source.rglob("*.py"):
        if "__pycache__" in source.parts:
            continue
        target = libraries / "ruamel/yaml" / source.relative_to(yaml_source)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    (libraries / "manifest_guard.py").write_bytes(Path(hq_manifest_guard.__file__).read_bytes())
    # The receive hook imports this file as a standalone module from its sealed runtime.
    # Copy the pure source, not the public compatibility surface with package imports.
    from .modules.config.domain import beadyard_identity as identity_contract

    (libraries / "beadyard_identity.py").write_bytes(Path(identity_contract.__file__).read_bytes())
    (libraries / "host-manifest.schema.json").write_text(
        gitref.encode(HostManifest.model_json_schema())
    )
    runtime_files = {
        str(p.relative_to(libraries)): _digest(p) for p in libraries.rglob("*") if p.is_file()
    }
    executables = {}
    for name, program in (("git", "git"), ("ssh_keygen", "ssh-keygen")):
        executable = shutil.which(program)
        if not executable:
            raise ControlPlaneError(f"server executable missing: {program}")
        executable = str(Path(executable).resolve())
        executables[name] = {"path": executable, "digest": _digest(executable)}
    policy = {
        "hive_policies": hive_policies or {},
        "generation": generation,
        "server_root": str(remote),
        "operator_signers": str(anchor),
        "operator_signers_digest": _digest(anchor),
        "operator_fingerprints": [fingerprint(operator_public_key)],
        "guard_digest": _digest(server_guard),
        "broker_digest": _digest(server_broker),
        "runtime_files": runtime_files,
        "interpreter": interpreter,
        "interpreter_digest": _digest(interpreter),
        "executables": executables,
        "server_path": os.pathsep.join(
            sorted({str(Path(v["path"]).parent) for v in executables.values()})
        ),
        "custody": "operator-only-filesystem-writes",
    }
    if authority_mode.trusted():
        # Provisioned by a trusted-mode operator (bh-l4q0s): the receive guard also admits
        # key-less (unsigned, trailer-marked) authority/config commits. Pinned with the policy
        # digest by every client anchor; a signed install's policy bytes are unchanged.
        policy["authority_mode"] = guard.TRUSTED
    policy_path.write_text(gitref.encode(policy))
    hook.write_text(_hook_text(remote, policy))
    hook.chmod(0o755)
    for path in (remote, *remote.rglob("*")):
        if path.is_symlink():
            raise ControlPlaneError("server authority tree must not contain symlinks")
        path.chmod(path.stat().st_mode & ~0o022)
    return _digest(policy_path)


def _broker_url(endpoint, interpreter):
    source = Path(hq_git_broker.__file__).resolve()
    paths = str(endpoint) + interpreter + str(source)
    if any(c.isspace() for c in paths) or "%" in paths:
        raise ControlPlaneError("broker paths cannot contain whitespace or percent escapes")
    return f"ext::{interpreter} {source} client {endpoint} %S"


def bind_broker(
    hq_dir, server_root, endpoint, policy_digest, *, client_interpreter=None, role="frame"
):
    """Operator provisions a protected per-client anchor, outside client Git config."""
    remote, endpoint = Path(server_root).resolve(), Path(endpoint).resolve()
    if role not in {"operator", "frame"} or not os.access(remote, os.W_OK):
        raise ControlPlaneError("anchor provisioning requires operator filesystem custody")
    policy = json.loads((remote / guard.POLICY).read_text())
    if _digest(remote / guard.POLICY) != policy_digest or policy["server_root"] != str(remote):
        raise ControlPlaneError("provided protected server policy digest mismatch")
    interpreter = str(Path(client_interpreter or sys.executable).resolve())
    if not os.access(interpreter, os.X_OK):
        raise ControlPlaneError("executable client interpreter required")
    identity = hashlib.sha256(str(Path(hq_dir).resolve()).encode()).hexdigest()[:24]
    protected = remote / f"bh-client-anchor-{identity}.json"
    record = {
        "server_root": str(remote),
        "socket": str(endpoint),
        "policy_digest": policy_digest,
        "generation": policy["generation"],
        "role": role,
        "client_interpreter": interpreter,
        "client_interpreter_digest": _digest(interpreter),
    }
    protected.write_text(gitref.encode(record))
    protected.chmod(0o644)
    return protected


def candidate_ref(frame):
    from .host_heartbeat_core import ref_name

    return ref_name(frame).replace("/heartbeat/", "/candidate-heartbeat/")


def registration_ref(authority):
    from .host_heartbeat_core import ref_name

    binding = (
        authority["holder_identity"],
        authority["instance_ref"],
        authority["key_fingerprint"],
    )
    suffix = hashlib.sha256(json.dumps(binding, separators=(",", ":")).encode()).hexdigest()[:24]
    return ref_name(authority["frame_id"]).replace("/heartbeat/", "/registration/") + "/" + suffix


def verified_anchor_role(hq_dir, anchor):
    """Classify only an anchor with verified custody, digest and recovery generation."""
    return GitControlPlane(hq_dir, authority_anchor=anchor)._policy()["client"]["role"]


def _release_cas_refusal(expected, running):
    """The ``--expected-release`` refusal: both values, and which release it is compared to.

    The CAS compares against the release the frame runs (its latest verified heartbeat's
    measured digest, the ``release`` a plan prints), never the registration's (bh-4y946b)."""
    return (
        f"expected release mismatch: --expected-release {expected or '(empty)'} but the frame "
        f"runs {running or '(no verified heartbeat)'} (the latest verified heartbeat's "
        "release, printed as `release` by plan/check)"
    )


def _session_release(session) -> str:
    """The release digest a session-row frame's evidence row measured, as the plan prints it
    for ``--expected-release``; empty when there is no session or no current measurement."""
    if session is None:
        return ""
    observation = session.observation
    if not observation.evidence_epoch_matches or not observation.measured_at:
        return ""
    return str((observation.evidence_release or {}).get("digest") or "")


def _session_summary(session) -> dict:
    """The session-row liveness an emergency plan/check shows (stamps and ages, no secrets)."""
    observation = session.observation
    return {
        "status": observation.status,
        "fresh": observation.fresh,
        "renewed_at": observation.renewed_at,
        "age_seconds": observation.age_seconds,
        "session_ttl_s": observation.session_ttl_s,
        "evidence_status": observation.evidence_status,
        "evidence_measured_at": observation.measured_at,
        "evidence_age_seconds": observation.evidence_age_seconds,
        "evidence_ttl_s": observation.evidence_ttl_s,
        "evidence_release": dict(observation.evidence_release or {}),
    }


def _require_admit_release(registered, running, desired):
    """Ordinary admit judges the release the frame runs (bh-qe7a5u).

    *running* is the verified heartbeat's measured release and must be exactly the grant's
    ``desired.release``, as before. The registration's release is what the frame ran when it
    registered and is never refreshed, so it is informational: it may lag the running release
    after an in-place upgrade, never lead it or be missing
    (:func:`~beadhive.hq_authority_guard.registration_release_current`). Each refusal names
    both values."""
    from .frame_emergency import describe_release

    if running != desired["release"]:
        raise ControlPlaneError(
            f"admit release mismatch: the frame runs {describe_release(running)} but its grant "
            f"names {describe_release(desired['release'])}"
        )
    if not guard.registration_release_current(registered, running):
        raise ControlPlaneError(
            "admit release mismatch: the registration names "
            f"{describe_release(registered)}, which is not the running release "
            f"{describe_release(running)} or an earlier release it was upgraded from"
        )


class GitControlPlane:
    def __init__(self, hq_dir, *, authority_anchor=None, clock=time.time, policy_digest=""):
        self.hq_dir, self.clock = Path(hq_dir), clock
        self.authority_anchor = Path(authority_anchor) if authority_anchor else None
        # Legacy callers cannot turn a mutable Git-config digest into authority.
        if policy_digest:
            raise ControlPlaneError("use an operator-provisioned protected authority anchor")

    def load_host_manifest(self, host_id: str):
        from . import hosts

        return hosts.load(self.hq_dir, host_id)

    def config_store(self, *, operator_key=None, duration=None, ceiling=None):
        from .hq_fleet_config import GitFleetConfigRevisionStore

        return GitFleetConfigRevisionStore(
            self, _git, operator_key=operator_key, duration=duration, ceiling=ceiling
        )

    def load_config_authority_snapshot(self, frame, *, revision=None):
        raise ControlPlaneError("atomic config/authority snapshot unsupported by Git binding")

    def authority_status(self):
        sha, state, _ = self._operator_read()
        return {
            "revision": sha,
            "state": state,
            "authority_ready": bool(sha) and self.clock() < state["expires_at"],
        }

    def eligibility_authority_status(self):
        revision, state, _ = self._read()
        return {"revision": revision, "state": state, "authority_ready": True}

    def read_eligibility(self, manifest, *, now=None):
        """Qualify constituent reads against one protected monotonic authority revision.

        This is a Git read bracket, not an atomic SQL composite snapshot promise.
        Every read verifies protected policy/witnesses and current validity.
        """
        # One verified read opens the bracket and every constituent decision is taken from it
        # (bh-a6cm3): desired state and the observation's trusted authority come from this
        # ``state`` and the transport from this custody-verified ``policy``. The closing read
        # below is a second full read (custody re-hash, signature, witness, expiry); witness
        # revisions are monotonic, so an unchanged revision there proves no other revision
        # existed in between, i.e. the per-constituent re-reads this replaced could only have
        # returned these same content-addressed bytes.
        revision, state, policy = self._read()
        desired = self._desired(manifest.frame_id, state, holder_identity=manifest.host_id)
        from .beadyard_identity_file import read_identity

        owner = read_identity(self.hq_dir)
        if manifest.beadyard_id != owner or desired["authority"].get("beadyard_id") != owner:
            raise ControlPlaneError("frame belongs to a different beadyard")
        observation = self._observe_verified(manifest, state, policy, now=now)
        current, _, _ = self._read()
        if current != revision:
            raise ControlPlaneError("authority changed during eligibility read")
        return revision, desired, observation

    def read_hive_lease_record(self, prefix, *, holder_identity=None):
        from .host_lease_contracts import HostLease, lease_ref
        from .hq_frame_lease import read

        return read(
            self,
            prefix,
            holder_identity=holder_identity,
            git=_git,
            error=ControlPlaneError,
            decode=HostLease.from_record,
            lease_ref=lease_ref,
            json_decode=gitref.decode,
        )

    def read_hive_lease(self, prefix, *, holder_identity=None):
        return self.read_hive_lease_record(prefix, holder_identity=holder_identity)[1]

    def read_placement(self, prefix):
        """The raw placement row for `prefix` (bh-a94qw), or ``None`` when unseeded.

        No resolver and no holder qualification: this is what the director last CASed (or the
        receiver last accepted), read through the frame's own SELECT grant. Callers decide
        placement-first adopts from it; write gates keep using :meth:`read_hive_lease_record`.
        """
        from .hq_sql_placement import PlacementError, parse_row

        try:
            result = self._runtime_authority().read_frame_composite(
                prefix=prefix, enforce=authority_enforced()
            )
            lease_row = result[8]
            return None if lease_row is None else parse_row(prefix, lease_row)
        except PlacementError as exc:
            raise ControlPlaneError(f"placement row for {prefix} invalid: {exc}") from None
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("qualified SQL placement row unavailable") from None

    def require_frame_placeable(self, prefix):
        """Refuse a frame's own hive-lease proposal on a director-placed hive (bh-a94qw).

        In signed hive-lease mode a director-owned row drops the proposal resolver, so a
        proposal could never become the lease: refuse before anything moves. Receiver mode
        keeps accepting proposals against director rows (the Φ3 rollback path)."""
        if not self.signed_hive_lease:
            return None
        placed = self.read_placement(prefix)
        if placed is not None and placed.director:
            raise ControlPlaneError(
                f"PLACEMENT: hive {prefix} is placed by the director ({placed.describe()}); a "
                "frame cannot place itself in dolt-server HQ. Ask the director or operator to "
                "place this frame, then adopt. Nothing was changed."
            )
        return placed

    def publish_hive_lease(self, prefix, lease, *, expected, operation, force=False):
        from . import host, hosts
        from .host_lease_contracts import HostLease, lease_ref
        from .hq_frame_lease import publish

        return publish(
            self,
            prefix,
            lease,
            expected=expected,
            operation=operation,
            force=force,
            git=_git,
            error=ControlPlaneError,
            decode=HostLease.from_record,
            lease_ref=lease_ref,
            manifest=hosts.load(self.hq_dir, host.host_id()),
            signing_key=host.signing_key(),
            json_decode=gitref.decode,
            json_encode=gitref.encode,
        )

    def observe(self, manifest, *, now=None, observer_dir=None):
        from . import host_heartbeat_core as hb

        try:
            policy = self._policy()
        except ControlPlaneError:
            # Git-only compatibility diagnostics may verify an existing signed
            # carrier, but cannot derive freshness without protected authority.
            return hb.observe(
                self.hq_dir,
                manifest,
                now=now,
                observer_dir=observer_dir,
                trusted_authority_lookup=lambda *_: None,
            )

        def trusted_authority(_directory, frame):
            try:
                return self.watch_state(frame)
            except ControlPlaneError:
                return None

        return hb.observe(
            self.hq_dir,
            manifest,
            now=now,
            observer_dir=observer_dir,
            remote=self._remote(policy),
            transport_options=["-c", "protocol.ext.allow=always"],
            trusted_authority_lookup=trusted_authority,
        )

    def _observe_verified(self, manifest, state, policy, *, now=None):
        """:meth:`observe` against an authority ``state``/``policy`` this caller already read.

        Only for a caller that brackets the observation with a closing :meth:`_read` and
        refuses on a changed revision (:meth:`read_eligibility`), so the trusted authority
        here is the one that bracket proves current.
        """
        from . import host_heartbeat_core as hb

        def trusted_authority(_directory, frame):
            try:
                return self._watch(frame, state)
            except ControlPlaneError:
                return None

        return hb.observe(
            self.hq_dir,
            manifest,
            now=now,
            remote=self._remote(policy),
            transport_options=["-c", "protocol.ext.allow=always"],
            trusted_authority_lookup=trusted_authority,
        )

    def _policy(self):
        if self.authority_anchor is None:
            raise ControlPlaneError("protected authority anchor has not been provisioned")
        try:
            client = json.loads(self.authority_anchor.read_text())
            remote = Path(client["server_root"])
            paths = (
                self.authority_anchor,
                remote,
                remote / "hooks",
                remote / "hooks/pre-receive",
                remote / guard.POLICY,
                remote / "bh-authority-guard.py",
                remote / "bh-git-broker.py",
            )
            if any(
                p.is_symlink()
                or p.stat().st_uid != remote.stat().st_uid
                or p.stat().st_mode & 0o022
                for p in paths
            ):
                raise ControlPlaneError("protected authority custody changed")
            writable = os.access(remote, os.W_OK)
            if (
                client["role"] == "frame"
                and remote.stat().st_uid == os.geteuid()
                and not os.statvfs(remote).f_flag & os.ST_RDONLY
            ):
                raise ControlPlaneError(
                    "frame-owned server requires enforced read-only mount custody"
                )
            if client["role"] == "frame" and writable:
                raise ControlPlaneError(
                    "frame process must not have server filesystem write access"
                )
            if client["role"] == "operator" and not writable:
                raise ControlPlaneError("operator anchor cannot be used from a frame sandbox")
            encoded = (remote / guard.POLICY).read_bytes()
            if hashlib.sha256(encoded).hexdigest() != client["policy_digest"]:
                raise ControlPlaneError(
                    "authority policy trust anchor changed; out-of-band recovery required"
                )
            policy = json.loads(encoded)
            if (
                policy["server_root"] != str(remote)
                or policy["generation"] != client["generation"]
                or policy["custody"] != "operator-only-filesystem-writes"
            ):
                raise ControlPlaneError("protected server/generation binding mismatch")
            if (remote / "hooks/pre-receive").read_text() != _hook_text(
                remote, policy
            ) or not os.access(remote / "hooks/pre-receive", os.X_OK):
                raise ControlPlaneError("authority receive guard absent or changed")
            # The server and client interpreter are usually one file, and hashing it is the
            # dominant cost of this check (a 31 MB static CPython: about 0.1 s). Read each
            # distinct path once per check; every expected digest is still compared (bh-fz61i).
            read: dict[str, str] = {}
            for path, digest in (
                (remote / "bh-authority-guard.py", policy["guard_digest"]),
                (remote / "bh-git-broker.py", policy["broker_digest"]),
                (Path(policy["operator_signers"]), policy["operator_signers_digest"]),
                (Path(policy["interpreter"]), policy["interpreter_digest"]),
                (Path(client["client_interpreter"]), client["client_interpreter_digest"]),
            ):
                if str(path) not in read:
                    read[str(path)] = _digest(path)
                if read[str(path)] != digest:
                    raise ControlPlaneError("provisioned authority executable/trust bytes changed")
            libraries = remote / "bh-guard-libs"
            files = {str(p.relative_to(libraries)): p for p in libraries.rglob("*") if p.is_file()}
            if set(files) != set(policy["runtime_files"]):
                raise ControlPlaneError("provisioned guard runtime file set changed")
            for relative, path in files.items():
                if (
                    path.is_symlink()
                    or path.stat().st_uid != remote.stat().st_uid
                    or path.stat().st_mode & 0o022
                    or _digest(path) != policy["runtime_files"][relative]
                ):
                    raise ControlPlaneError("provisioned guard runtime bytes/custody changed")
            for executable in policy["executables"].values():
                if _digest(executable["path"]) != executable["digest"]:
                    raise ControlPlaneError("provisioned server executable changed")
            endpoint = Path(client["socket"])
            if (
                endpoint.is_symlink()
                or endpoint.stat().st_uid != remote.stat().st_uid
                or endpoint.parent.stat().st_mode & 0o022
            ):
                raise ControlPlaneError("broker endpoint custody changed")
            if client["role"] == "frame" and os.access(endpoint.parent, os.W_OK):
                raise ControlPlaneError("frame can rewrite broker endpoint")
            rewritten = (
                run(
                    [
                        policy["executables"]["git"]["path"],
                        "config",
                        "--get-regexp",
                        r"^url\..*\.(insteadof|pushinsteadof)$",
                    ],
                    cwd=str(self.hq_dir),
                    capture=True,
                    check=False,
                    timeout=gitref.GIT_TIMEOUT,
                )
                if self.hq_dir.exists()
                else None
            )
            if rewritten is not None and rewritten.returncode != 1:
                raise ControlPlaneError(
                    "Git URL rewrite configuration cannot select authority transport"
                )
            return {**policy, "client": client}
        except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ControlPlaneError("protected authority backend unavailable") from exc

    def _remote(self, policy):
        client = policy["client"]
        return _broker_url(Path(client["socket"]), client["client_interpreter"])

    def _read(self, *, allow_expired=False):
        policy = self._policy()
        rows = _git(
            self.hq_dir,
            "-c",
            "protocol.ext.allow=always",
            "ls-remote",
            self._remote(policy),
            guard.HEAD,
            guard.WITNESS + "*",
        ).splitlines()
        refs = dict(row.split()[::-1] for row in rows)
        sha = refs.get(guard.HEAD, "")
        witnesses = sorted(ref for ref in refs if ref.startswith(guard.WITNESS))
        if not sha:
            if witnesses:
                raise ControlPlaneError("missing authority head with retained witnesses")
            return "", {}, policy
        _git(
            self.hq_dir,
            "-c",
            "protocol.ext.allow=always",
            "fetch",
            "--no-tags",
            self._remote(policy),
            sha,
        )
        try:
            authority_mode.require_fleet_compatible()
        except authority_mode.AuthorityModeConflict as exc:
            raise ControlPlaneError(str(exc)) from None
        # Trusted mode (bh-mk97e) accepts signed and unsigned commits without verifying them;
        # the witness/rollback floor and generation below still hold.
        if authority_enforced():
            try:
                _git(
                    self.hq_dir,
                    "-c",
                    f"gpg.ssh.allowedSignersFile={policy['operator_signers']}",
                    "-c",
                    f"gpg.ssh.program={policy['executables']['ssh_keygen']['path']}",
                    "verify-commit",
                    sha,
                )
            except ControlPlaneError:
                header = _git(self.hq_dir, "cat-file", "-p", sha).split("\n\n", 1)[0]
                if not authority_mode.unsigned_commit(header):
                    raise
                # A host that joined after the fleet went trusted learns the operator-signed
                # fleet default from the config carrier (bh-taa04.3), then re-resolves.
                if authority_mode.discoverable():
                    self.config_store().discover_fleet_default(policy)
                if authority_enforced():
                    raise ControlPlaneError(
                        authority_mode.unsigned_refusal("HQ authority")
                    ) from None
        if (
            int(_git(self.hq_dir, "cat-file", "-s", f"{sha}:authority.json")) > 4 * 1024 * 1024
            or _git(self.hq_dir, "ls-tree", "--name-only", sha) != "authority.json"
        ):
            raise ControlPlaneError("invalid authority carrier")
        state = json.loads(_git(self.hq_dir, "show", f"{sha}:authority.json"))
        guard.validate_state(state)
        guard.refuse_release_policy(state)
        if (
            not witnesses
            or witnesses[-1] != f"{guard.WITNESS}{state['revision']:020d}"
            or refs[witnesses[-1]] != sha
        ):
            raise ControlPlaneError("authority rollback or inconsistent witness detected")
        if state["generation"] != policy["generation"] or self.clock() < state["issued_at"] - 30:
            raise ControlPlaneError("authority recovery generation or clock mismatch")
        if not allow_expired and self.clock() >= state["expires_at"] and authority_enforced():
            # BH_HQ_AUTHORITY_ENFORCE=false (UNSUPPORTED, dev-only) skips expiry on this host.
            raise ControlPlaneError("authority validity interval expired")
        return sha, state, policy

    def _operator_read(self):
        sha, state, policy = self._read(allow_expired=True)
        if policy["client"]["role"] != "operator":
            raise ControlPlaneError(
                "operator operation requires a protected operator anchor and checkout"
            )
        return sha, state, policy

    def _write(
        self,
        state,
        expected,
        operator_key,
        *,
        duration=None,
        renew=False,
        updates=(),
        expires_at_cap=None,
        ceiling=None,
    ):
        """Sign and publish ``state``.

        Expiry: an explicit ``duration`` signs ``issued_at + duration`` (ceiling-checked); a
        ``renew`` without one signs the no-expiry sentinel; any other operator mutation keeps
        the signed life (``guard.operator_signed_expiry``), so a non-expiring authority stays
        non-expiring and a first-ever authority starts non-expiring (bh-y929l).

        Key-less in trusted mode (bh-l4q0s): an unsigned commit carrying
        :data:`~beadhive.hq_authority_enforce.UNSIGNED_TRAILER`; the server guard admits it only
        when provisioned trusted. Signed mode still refuses a key-less mutation.
        """
        _require_operator_key(operator_key)
        current, previous, policy = self._operator_read()
        if current != expected:
            raise ControlPlaneError("expected authority revision/duration mismatch")
        bound = any(
            record["authority"].get("beadyard_id") is not None for _, record in guard.records(state)
        )
        issued_at = self.clock()
        if duration is not None or renew or "expires_at" not in previous:
            expires_at = _signed_expiry(issued_at, duration, ceiling)
        else:
            expires_at = guard.operator_signed_expiry(previous, issued_at)
        if expires_at_cap is not None:
            expires_at = min(expires_at, expires_at_cap)
        state.update(
            domain=guard.DOMAIN_V2 if bound else guard.DOMAIN,
            generation=policy["generation"],
            revision=previous.get("revision", 0) + 1,
            issued_at=issued_at,
            expires_at=expires_at,
        )
        guard.validate_state(state)
        guard.refuse_release_policy(state)
        blob = _git(self.hq_dir, "hash-object", "-w", "--stdin", data=gitref.encode(state))
        tree = _git(self.hq_dir, "mktree", data=f"100644 blob {blob}\tauthority.json\n")
        args, message = authority_mode.commit_tree_args(
            tree, expected, operator_key, f"HQ authority revision {state['revision']}\n"
        )
        sha = _git(self.hq_dir, *args, data=message)
        if operator_key:
            _git(
                self.hq_dir,
                "-c",
                f"gpg.ssh.allowedSignersFile={policy['operator_signers']}",
                "-c",
                f"gpg.ssh.program={policy['executables']['ssh_keygen']['path']}",
                "verify-commit",
                sha,
            )
        witness = f"{guard.WITNESS}{state['revision']:020d}"
        push = [
            "-c",
            "protocol.ext.allow=always",
            "push",
            "--atomic",
            f"--force-with-lease={guard.HEAD}:{expected}",
            f"--force-with-lease={witness}:",
        ]
        for reference, old, _new in updates:
            push += [f"--force-with-lease={reference}:{old}"]
        push += [self._remote(policy), f"{sha}:{guard.HEAD}", f"{sha}:{witness}"]
        push += [f"{new}:{reference}" for reference, old, new in updates]
        _git(self.hq_dir, *push)
        if self._read()[0] != sha:
            raise ControlPlaneError("authority changed before readback")
        return sha

    def renew(self, *, expected, operator_key, duration=None, ceiling=None, frame=None):
        if frame:
            # bh-2chzr: the grant re-bind is SQL-only; a Git HQ grant is re-issued by `grant`.
            raise ControlPlaneError(
                "rebind --frame re-binds a SQL HQ frame grant; on Git HQ re-grant the frame "
                "with `bh hq authority grant`"
            )
        sha, state, _ = self._operator_read()
        if not sha:
            raise ControlPlaneError("cannot renew absent authority")
        return self._write(
            state, expected, operator_key, duration=duration, renew=True, ceiling=ceiling
        )

    def _trust(self, state):
        path = Path(_git(self.hq_dir, "rev-parse", "--git-path", "bh-authority-signers"))
        if not path.is_absolute():
            path = self.hq_dir / path
        path.write_text(
            "".join(
                "frame " + r["public_key"].strip() + "\n"
                for _, r in guard.records(state)
                if r["state"] != "retired"
            )
        )
        return path

    def _snapshot(self, frame, record, state, *, candidate=False):
        from .host_heartbeat_core import AuthoritySnapshot, ObservationAuthority, ref_name

        if record is None or record["state"] == "retired":
            return None
        auth = ObservationAuthority(**record["authority"])
        expiry = authority_mode.snapshot_validity(
            self.clock(), state["expires_at"], auth.candidate_expires_at
        )
        if self.clock() >= expiry:
            return None
        receipt = record["receipt"]
        return AuthoritySnapshot(
            auth,
            self.clock(),
            expiry,
            receipt["sequence"],
            receipt["sha"],
            receipt["first_seen"],
            record["state"],
            record["state"] == "active" and not record["cordoned"],
            candidate_ref(frame) if candidate else ref_name(frame),
        )

    def watch_state(self, frame):
        _, state, _ = self._read()
        return self._watch(frame, state)

    def _watch(self, frame, state):
        from dataclasses import replace

        entry = state.get("frames", {}).get(frame)
        if entry is None:
            return None
        self._trust(state)
        active = self._snapshot(frame, entry["active"], state)
        pending = self._snapshot(frame, entry["candidate"], state, candidate=True)
        return replace(active, alternatives=(pending,)) if active and pending else active or pending

    def _select(self, lease):
        from .host_heartbeat_core import _authority_matches

        snapshot = self.watch_state(lease.frame_id)
        for selected in () if snapshot is None else (snapshot, *snapshot.alternatives):
            if _authority_matches(lease, selected.authority):
                return selected
        raise ControlPlaneError("heartbeat requires a current operator-granted incarnation")

    def heartbeat_reference(self, lease):
        return self._select(lease).carrier_ref

    def heartbeat(self, lease, *, signing_key):
        from . import host_heartbeat_core as hb

        policy = self._policy()
        if policy["client"]["role"] != "frame":
            raise ControlPlaneError(
                "runtime publication requires a separate protected frame anchor"
            )
        snapshot = self._select(lease)
        if lease.seq <= snapshot.sequence:
            raise ControlPlaneError("heartbeat replays durable accepted sequence floor")
        result = hb.publish(
            self.hq_dir,
            lease,
            signing_key=signing_key,
            remote=self._remote(policy),
            reference=snapshot.carrier_ref,
            transport_options=["-c", "protocol.ext.allow=always"],
            trusted_authority_lookup=lambda *_: self._select(lease),
        )
        self._select(lease)  # reject a revocation race on readback
        return result

    def fetch_config(self, frame, *, holder_identity=None):
        _, state, _ = self._read()
        return self._desired(frame, state, holder_identity=holder_identity)

    def _desired(self, frame, state, *, holder_identity=None):
        entry = state.get("frames", {}).get(frame)
        if entry is None:
            raise ControlPlaneError("unknown declared frame")
        # BH_HQ_AUTHORITY_ENFORCE=false (UNSUPPORTED, bh-6pqul): an expired grant still names
        # this frame's desired state; only a retired incarnation is unavailable.
        enforce = authority_enforced()
        available = [
            record
            for slot in ("active", "candidate")
            if (record := entry[slot]) is not None
            and (
                self._snapshot(frame, record, state, candidate=slot == "candidate") is not None
                if enforce
                else record["state"] != "retired"
            )
            and (
                holder_identity is None or record["authority"]["holder_identity"] == holder_identity
            )
        ]
        if not available:
            raise ControlPlaneError("unknown, expired or retired frame incarnation")
        if len(available) != 1:
            raise ControlPlaneError(
                "config requires exact holder identity for coexisting incarnations"
            )
        record = available[0]
        return {
            **record["desired"],
            **({"emergency": record["emergency"]} if "emergency" in record else {}),
            "state": record["state"],
            "cordoned": record["cordoned"],
            "authority": record["authority"],
        }

    def publish_registration(self, manifest, *, attempts=3):
        from . import host, hosts, hq_manifest_publication

        record = hosts.load(self.hq_dir, manifest)
        remote, signing_key, ssh_keygen = None, None, None
        if record.frame_id:
            policy = self._policy()
            remote = self._remote(policy)
            signing_key = host.signing_key()
            if not signing_key:
                raise hq_manifest_publication.HostPublicationError(
                    "frame registration requires its own runtime signing key"
                )
            ssh_keygen = policy["executables"]["ssh_keygen"]["path"]
        changed = hq_manifest_publication._publish_host_manifest_git(
            self.hq_dir,
            manifest,
            attempts=attempts,
            remote_override=remote,
            signing_key=signing_key,
            ssh_keygen=ssh_keygen,
        )
        if record.frame_id:
            self.publish_registration_evidence(record, signing_key=signing_key)
        return changed

    def publish_registration_evidence(self, manifest, *, signing_key):
        from .beadyard_identity_file import read_identity

        if manifest.beadyard_id != read_identity(self.hq_dir):
            raise ControlPlaneError("registration belongs to another beadyard")
        policy = self._policy()
        # Pending registration is authenticated evidence, never an authority grant.
        public_path = Path(signing_key + ".pub")
        if not public_path.exists():
            public_path = Path(signing_key)
        fp = fingerprint(public_path.read_text())
        reference = registration_ref(
            {
                "frame_id": manifest.frame_id,
                "holder_identity": manifest.host_id,
                "instance_ref": manifest.instance_ref,
                "key_fingerprint": fp,
            }
        )
        remote = self._remote(policy)
        expected = gitref.remote_sha(
            remote, reference, cwd=self.hq_dir, git_options=["-c", "protocol.ext.allow=always"]
        )
        blob = _git(
            self.hq_dir,
            "hash-object",
            "-w",
            "--stdin",
            data=gitref.encode(manifest.model_dump(mode="json", exclude_none=True)),
        )
        tree = _git(self.hq_dir, "mktree", data=f"100644 blob {blob}\tregistration.json\n")
        sha = _git(
            self.hq_dir,
            "-c",
            "gpg.format=ssh",
            "-c",
            f"user.signingkey={signing_key}",
            "commit-tree",
            "-S",
            tree,
            data="Frame candidate registration\n",
        )
        _git(
            self.hq_dir,
            "-c",
            "protocol.ext.allow=always",
            "push",
            f"--force-with-lease={reference}:{expected}",
            remote,
            f"{sha}:{reference}",
        )
        return sha

    def admit_open(self, authority, public_key, desired, *, expected, operator_key=""):
        """Open admission (bh-taa04.3): see :func:`open_admission_guard`."""
        desired = open_admission_guard(desired)
        return self.grant(
            authority,
            public_key,
            desired,
            expected=expected,
            operator_key=operator_key,
            admitted=True,
        )

    def grant(self, authority, public_key, desired, *, expected, operator_key, admitted=False):
        from .beadyard_identity_file import read_identity
        from .hq_authority_payload import authority_payload

        if authority.beadyard_id != read_identity(self.hq_dir):
            raise ControlPlaneError("candidate belongs to a different beadyard")
        sha, state, policy = self._operator_read()
        if (
            sha != expected
            or not admitted
            and (
                authority.candidate_expires_at is None
                or authority.candidate_expires_at <= self.clock()
            )
        ):
            raise ControlPlaneError(
                "candidate grant requires exact revision and bounded future expiry"
            )
        fp = fingerprint(public_key)
        if (
            fp != authority.key_fingerprint
            or fp in policy["operator_fingerprints"]
            or any(
                r["authority"]["key_fingerprint"] == fp
                for _, r in guard.records(state or {"frames": {}})
            )
        ):
            raise ControlPlaneError(
                "candidate key mismatch, operator key reuse, or incarnation signer reuse"
            )
        if any(
            r["authority"]["holder_identity"] == authority.holder_identity
            for _, r in guard.records(state or {"frames": {}})
        ):
            raise ControlPlaneError("candidate holder identity already names an incarnation")
        frames = state.setdefault("frames", {})
        entry = frames.setdefault(
            authority.frame_id,
            {"active": None, "candidate": None, "retired": [], "epoch_floor": -1},
        )
        if entry["candidate"] is not None or authority.epoch <= entry["epoch_floor"]:
            raise ControlPlaneError(
                "candidate exists or epoch does not advance operator-granted floor"
            )
        if admitted and entry["active"] is not None:
            raise ControlPlaneError("open admission: frame already has an active incarnation")
        entry["active" if admitted else "candidate"] = {
            "authority": authority_payload(authority),
            "public_key": public_key.strip(),
            "state": "active" if admitted else "pending",
            "desired": desired,
            "cordoned": False,
            "drain_deadline": None,
            "receipt": {
                "sequence": 0,
                "sha": "",
                "first_seen": None,
                "consecutive": 0,
                "lease": None,
                "registration": None,
            },
        }
        entry["epoch_floor"] = authority.epoch
        return self._write(state, expected, operator_key)

    def release_policy(self, frame, action="plan", **_kwargs):
        """Fail closed: release ranges need the SQL HQ release catalog (bh-vfrem.5)."""
        raise ControlPlaneError("release-policy requires the protected SQL control plane")

    def bind_beadyard(self, *, expected, operator_key):
        """Atomically bind every live legacy frame without replacing its incarnation.

        The old signed runtime/registration carriers remain recorded as history,
        but do not qualify new intake until the same signer publishes fresh v2
        evidence and the ordinary observation path accepts it.
        """
        from .beadyard_identity import parse_document
        from .beadyard_identity_file import read_identity

        owner = read_identity(self.hq_dir)
        main_document = _git(self.hq_dir, "show", "main:beadyard.json")
        if owner is None or parse_document(main_document) != owner:
            raise ControlPlaneError("canonical Git HQ identity unavailable")
        snapshot = self.config_store().load_snapshot()
        if snapshot.beadyard_id != owner:
            raise ControlPlaneError("committed fleet config belongs to another beadyard")
        sha, state, _policy = self._operator_read()
        if sha != expected or state.get("domain") != guard.DOMAIN:
            raise ControlPlaneError("exact legacy authority revision required for binding")
        now = self.clock()
        if int(state["expires_at"] - now) < 1:
            raise ControlPlaneError("expired authority cannot be revived by identity binding")
        live = [
            record
            for entry in state["frames"].values()
            for record in (entry["active"], entry["candidate"])
            if record is not None
        ]
        if not live:
            raise ControlPlaneError("no live legacy grants require identity binding")
        for record in live:
            authority = record["authority"]
            expiry = authority["candidate_expires_at"]
            if (
                "beadyard_id" in authority
                or (
                    expiry is None
                    and record["state"] not in {"active", "draining", "drained", "parked"}
                )
                or (expiry is not None and expiry <= now)
            ):
                raise ControlPlaneError("expired or already bound grant cannot be rebound")
            authority["beadyard_id"] = owner
        # Keep the signed life exactly: a v1->v2 bind never raises expiry.
        return self._write(state, expected, operator_key, expires_at_cap=state["expires_at"])

    def accept_observation(self, frame, *, expected, operator_key, holder_identity=""):
        from . import host_heartbeat_core as hb
        from . import hosts

        sha, state, policy = self._operator_read()
        if sha != expected:
            raise ControlPlaneError("expected authority revision changed")
        entry = state["frames"].get(frame)
        record = entry["active"] or entry["candidate"] if entry else None
        candidate = bool(entry and record is entry["candidate"])
        if holder_identity and entry:
            for slot in ("active", "candidate"):
                selected = entry[slot]
                if selected and selected["authority"]["holder_identity"] == holder_identity:
                    record, candidate = selected, slot == "candidate"
                    break
            else:
                raise ControlPlaneError("unknown granted holder")
        if record is None:
            raise ControlPlaneError("unknown or retired candidate")
        authority = hb.ObservationAuthority(**record["authority"])
        now = self.clock()
        if authority.candidate_expires_at is not None and now >= authority.candidate_expires_at:
            raise ControlPlaneError("candidate grant expired")
        reference = candidate_ref(frame) if candidate else hb.ref_name(frame)
        remote = self._remote(policy)
        beat = gitref.remote_sha(
            remote, reference, cwd=self.hq_dir, git_options=["-c", "protocol.ext.allow=always"]
        )
        if not beat:
            raise ControlPlaneError("heartbeat absent")
        _git(self.hq_dir, "-c", "protocol.ext.allow=always", "fetch", "--no-tags", remote, beat)
        envelope = hb.framelease_envelope(self.hq_dir, beat, self._trust(state))
        payload = {k: v for k, v in envelope["spec"].items() if k != "signature"}
        lease = hb.HeartbeatLease.model_validate(payload)
        if not hb._authority_matches(lease, authority):
            raise ControlPlaneError("ungranted heartbeat incarnation")
        receipt = record["receipt"]
        if lease.seq == receipt["sequence"] and beat == receipt["sha"]:
            return sha
        if lease.seq <= receipt["sequence"]:
            raise ControlPlaneError("heartbeat replays accepted sequence floor")
        age = now - lease.observed_at
        if age < -30 or age >= lease.leaseDurationSeconds:
            raise ControlPlaneError("first observation is expired or future-skewed")
        same_identity = receipt["lease"] is None or receipt["lease"].get(
            "beadyard_id"
        ) == payload.get("beadyard_id")
        streak = (
            receipt["consecutive"] + 1
            if same_identity and lease.seq == receipt["sequence"] + 1
            else 1
        )
        if (
            receipt["lease"]
            and now - receipt["first_seen"] >= receipt["lease"]["leaseDurationSeconds"]
        ):
            streak = 1
        registration_sha = gitref.remote_sha(
            remote,
            registration_ref(record["authority"]),
            cwd=self.hq_dir,
            git_options=["-c", "protocol.ext.allow=always"],
        )
        registration = None
        if registration_sha:
            _git(
                self.hq_dir,
                "-c",
                "protocol.ext.allow=always",
                "fetch",
                "--no-tags",
                remote,
                registration_sha,
            )
            if (
                hb._fingerprint(self.hq_dir, registration_sha, self._trust(state))
                != authority.key_fingerprint
            ):
                raise ControlPlaneError("registration signer mismatch")
            if (
                _git(self.hq_dir, "show", "-s", "--format=%P", registration_sha)
                or _git(self.hq_dir, "ls-tree", "--name-only", registration_sha)
                != "registration.json"
                or int(_git(self.hq_dir, "cat-file", "-s", f"{registration_sha}:registration.json"))
                > hb.MAX_BYTES
            ):
                raise ControlPlaneError("invalid registration carrier")
            manifest = hosts.HostManifest.model_validate_json(
                _git(self.hq_dir, "show", f"{registration_sha}:registration.json")
            )
            if (
                manifest.frame_id,
                manifest.host_id,
                manifest.instance_ref,
                manifest.beadyard_id,
            ) != (
                frame,
                authority.holder_identity,
                authority.instance_ref,
                authority.beadyard_id,
            ):
                raise ControlPlaneError("registration incarnation mismatch")
            registration = manifest.model_dump(mode="json", exclude_none=True)
        record["receipt"] = {
            "sequence": lease.seq,
            "sha": beat,
            "first_seen": now,
            "consecutive": streak,
            "lease": payload,
            "registration": registration,
        }
        if record["state"] == "draining" and lease.state_seen == "drained":
            record["state"] = "drained"
        return self._write(state, expected, operator_key)

    def lifecycle(
        self,
        verb,
        frame,
        action="plan",
        *,
        expected="",
        expected_host_id="",
        expected_release="",
        operator_key="",
        confirm=False,
        supersede=False,
        deadline=None,
        emergency_prefix="",
        emergency_reason="",
        emergency_duration=600,
        execution_digest="",
    ):
        from .host_heartbeat_core import HeartbeatLease, ref_name

        sha, state, policy = self._operator_read()
        entry = state.get("frames", {}).get(frame)
        if entry is None:
            raise ControlPlaneError("frame has no operator grant")
        record = (
            entry["candidate"]
            if verb == "admit" and entry["candidate"]
            else entry["active"] or entry["candidate"]
        )
        if expected_host_id:
            matching = [
                r
                for r in (entry["active"], entry["candidate"], *reversed(entry["retired"]))
                if r and r["authority"]["holder_identity"] == expected_host_id
            ]
            if matching:
                record = matching[0]
        if record is None:
            record = entry["retired"][-1] if entry["retired"] else None
        if record is None:
            raise ControlPlaneError("unknown incarnation")
        from . import frame_emergency

        a, r = record["authority"], record["receipt"]
        lease, current = r["lease"], record["state"]
        release = lease["release"]["digest"] if lease else ""
        result = {
            "frame_id": frame,
            "host_id": a["holder_identity"],
            "instance_ref": a["instance_ref"],
            "key_fingerprint": a["key_fingerprint"],
            "epoch": a["epoch"],
            "revision": sha,
            "state": current,
            "cordoned": record["cordoned"],
            "release": release,
            "registration_release": ((r["registration"] or {}).get("release") or {}).get("digest"),
            "toplevel": lease.get("toplevel") if lease else None,
            "image": lease.get("image") if lease else None,
            "capabilities": (r["registration"] or {}).get("capabilities"),
            "attestor_evidence_kind": "ssh-runtime-signature",
            "consecutive_verified_beats": r["consecutive"],
            "conformance": lease["conformance"] if lease else None,
            "emergency": frame_emergency.status(record, self.clock()),
            "prior_active": entry["active"]["authority"]
            if record is entry["candidate"] and entry["active"]
            else None,
        }
        if action in {"plan", "check"}:
            return result
        if action != "apply" or not confirm or authority_mode.key_required(operator_key):
            raise ControlPlaneError("apply requires explicit --confirm and separate operator key")
        if expected != sha or expected_host_id != a["holder_identity"]:
            raise ControlPlaneError("expected authoritative revision/host/release mismatch")
        if expected_release != release:
            raise ControlPlaneError(_release_cas_refusal(expected_release, release))
        updates = []
        remote = self._remote(policy)
        if verb in {"emergency-admit", "emergency-revoke"}:
            now = self.clock()
            if state["expires_at"] <= now:
                raise ControlPlaneError("emergency mutation requires current authority")
            if verb == "emergency-admit":
                from .host_manifest_contracts import HostManifest
                from .hq_authority_guard import requirements

                hive = policy.get("hive_policies", {}).get(emergency_prefix)
                if hive is None or now >= hive["valid_until"]:
                    raise ControlPlaneError("emergency requires explicit current hive scope")
                requirements(hive["requires"], record["desired"]["caps"])
                if hive["config_revision"] != a["config_revision"]:
                    raise ControlPlaneError("emergency hive config revision mismatch")
                if record is entry["candidate"] and entry["active"]:
                    raise ControlPlaneError("emergency cannot supersede active incarnation")
                registration = (
                    HostManifest.model_validate(r["registration"]) if r["registration"] else None
                )
                parsed = HeartbeatLease.model_validate(lease) if lease else None
                frame_emergency.authorize(
                    record,
                    prefix=emergency_prefix,
                    reason=emergency_reason,
                    duration=emergency_duration,
                    revision=sha,
                    now=now,
                    registration=registration,
                    beat=parsed,
                    execution_digest=execution_digest,
                )
                if record is entry["candidate"]:
                    entry["active"], entry["candidate"] = record, None
                    reference = ref_name(frame)
                    updates.append(
                        (
                            reference,
                            gitref.remote_sha(
                                remote,
                                reference,
                                cwd=self.hq_dir,
                                git_options=["-c", "protocol.ext.allow=always"],
                            ),
                            r["sha"],
                        )
                    )
                    updates.append((candidate_ref(frame), r["sha"], ""))
            else:
                frame_emergency.revoke(record, now)
        elif verb == "admit":
            reviewing_emergency = current == "active" and record.get("emergency", {}).get(
                "review_required"
            )
            if current == "active" and not record["cordoned"] and not reviewing_emergency:
                return result
            if not reviewing_emergency and (
                record is not entry["candidate"] or current != "pending"
            ):
                raise ControlPlaneError("admit requires pending candidate")
            desired, registration = record["desired"], r["registration"]
            if not desired["declared"] or not registration:
                raise ControlPlaneError(
                    "admit requires declared frame and authenticated registration"
                )
            if not lease or r["consecutive"] < 3:
                raise ControlPlaneError("admit requires three consecutive verified beats")
            parsed = HeartbeatLease.model_validate(lease)
            now = self.clock()
            if (
                (a["candidate_expires_at"] is not None and now >= a["candidate_expires_at"])
                or now - r["first_seen"] >= parsed.leaseDurationSeconds
                or now - parsed.observed_at >= parsed.leaseDurationSeconds
                or now >= state["expires_at"]
            ):
                raise ControlPlaneError("admit requires fresh trusted observation")
            _require_admit_release(registration.get("release"), lease["release"], desired)
            if registration.get("capabilities") != desired["caps"]:
                raise ControlPlaneError("admit capability mismatch")
            conformance = lease["conformance"]
            if (
                conformance["profile"] != desired["profile"]
                or conformance["status"] != "conformant"
                or not conformance["checks"]
                or any(c["status"] == "fail" for c in conformance["checks"])
            ):
                raise ControlPlaneError("admit requires conformant evidence")
            if reviewing_emergency:
                record["emergency"].update(review_required=False, revoked_at=now)
                record["cordoned"] = False
                self._write(state, sha, operator_key)
                frame_emergency.audit("reviewed-admission", record, revision=sha)
                return self.lifecycle(verb, frame, "check", expected_host_id=expected_host_id)
            if entry["active"] and not supersede:
                raise ControlPlaneError("another active incarnation requires explicit --supersede")
            if entry["active"]:
                old = entry["active"]
                old.update(state="retired", cordoned=True)
                entry["retired"].append(old)
                old_registration = registration_ref(old["authority"])
                old_sha = gitref.remote_sha(
                    remote,
                    old_registration,
                    cwd=self.hq_dir,
                    git_options=["-c", "protocol.ext.allow=always"],
                )
                if old_sha:
                    updates.append((old_registration, old_sha, ""))
            entry["active"], entry["candidate"] = record, None
            record.update(state="active", cordoned=False)
            a["candidate_expires_at"] = None
            reference = ref_name(frame)
            updates.append(
                (
                    reference,
                    gitref.remote_sha(
                        remote,
                        reference,
                        cwd=self.hq_dir,
                        git_options=["-c", "protocol.ext.allow=always"],
                    ),
                    r["sha"],
                )
            )
            updates.append((candidate_ref(frame), r["sha"], ""))
        elif verb == "retire":
            if current == "retired":
                return result
            slot = "candidate" if record is entry["candidate"] else "active"
            record.update(state="retired", cordoned=True)
            entry[slot] = None
            entry["retired"].append(record)
            for reference in (
                candidate_ref(frame) if slot == "candidate" else ref_name(frame),
                registration_ref(a),
            ):
                old = gitref.remote_sha(
                    remote,
                    reference,
                    cwd=self.hq_dir,
                    git_options=["-c", "protocol.ext.allow=always"],
                )
                if old:
                    updates.append((reference, old, ""))
        elif verb == "cordon":
            if current != "active":
                raise ControlPlaneError("cordon requires active frame")
            if record["cordoned"]:
                return result
            record["cordoned"] = True
        else:
            transitions = {
                "drain": ({"active", "draining"}, "draining"),
                "park": ({"drained", "parked"}, "parked"),
                "resume": ({"parked", "active"}, "active"),
                "quarantine": (
                    {"pending", "active", "draining", "drained", "parked", "quarantined"},
                    "quarantined",
                ),
            }
            if verb not in transitions or current not in transitions[verb][0]:
                raise ControlPlaneError("illegal lifecycle transition")
            target = transitions[verb][1]
            if current == target and not (verb == "resume" and record["cordoned"]):
                return result
            if verb == "drain":
                if deadline is None or deadline <= self.clock():
                    raise ControlPlaneError("drain requires future deadline")
                record["drain_deadline"] = deadline
            record.update(state=target, cordoned=verb != "resume")
        self._write(state, expected, operator_key, updates=updates)
        if verb in {"emergency-admit", "emergency-revoke"}:
            frame_emergency.audit(verb, record, revision=sha)
        # Return the exact selected incarnation's authoritative state after readback.
        return self.lifecycle(verb, frame, "check", expected_host_id=expected_host_id)


def _validated_sql_binding(settings):
    """Do not render Pydantic's raw rejected HOST values, which may be secrets."""
    from pydantic import ValidationError

    from .modules.config.contracts import HqSqlConfig

    try:
        return HqSqlConfig.model_validate(settings)
    except (ValidationError, TypeError, ValueError):
        raise ControlPlaneError("invalid SQL HOST binding") from None


def _committed_host_manifest(snapshot, host_id: str):
    """``hosts/<host_id>.yaml`` from a verified committed config snapshot, validated."""
    from ruamel.yaml import YAML

    from . import hosts

    documents = [item for item in snapshot.documents if item.path == f"hosts/{host_id}.yaml"]
    if not documents:
        raise CommittedManifestAbsent(f"committed host manifest unavailable for {host_id}")
    if len(documents) != 1:
        raise ControlPlaneError("committed host manifest selection invalid")
    try:
        raw = YAML(typ="safe").load(documents[0].content)
        if isinstance(raw, dict) and "state" not in raw:
            raw = {**raw, "state": "active"}
        return hosts.HostManifest.model_validate(raw)
    except Exception:  # noqa: BLE001 - malformed committed input must not expose values
        raise ControlPlaneError("committed host manifest invalid") from None


class SqlControlPlane:
    """SQL config capability; runtime authority needs an explicit separate binding."""

    def release_upgrade(self, frame, action="plan", **kwargs):
        """Rotate a pending release through an exact reviewed, operator-signed SQL CAS."""
        from .frame_release_upgrade import release_upgrade

        return release_upgrade(self, frame, action, **kwargs)

    def release_policy(self, frame, action="plan", **kwargs):
        """Reviewed operator-signed release-policy publication; never advances the epoch."""
        from .frame_release_policy import release_policy

        return release_policy(self, frame, action, **kwargs)

    config_backend = "sql"

    @staticmethod
    def verified_manifest_absence(error: BaseException) -> bool:
        return isinstance(error, CommittedManifestAbsent)

    def __init__(self, settings, *, broker=None, clock=time.time, fence_reader=None):
        from .hq_sql_guard import guard_sql_open
        from .hq_sql_runtime import hive_lease_mode, liveness_mode

        guard_sql_open("SqlControlPlane")
        self.settings = _validated_sql_binding(settings).model_dump()
        self.broker, self.clock = broker, clock
        #: ``prefix -> EpochFence | None``: the hive's current remote ``refs/bh/epoch``.
        #: Signed hive-lease mode resolves the holder against it (bh-qv8ig).
        self.fence_reader = fence_reader or _registry_fence_reader
        try:
            # Fail at selection, not mid-read, on a malformed BH_HQ_SQL_LIVENESS or
            # BH_HQ_SQL_HIVE_LEASE.
            liveness_mode(self.settings)
            hive_lease_mode(self.settings)
        except ValueError as exc:
            raise ControlPlaneError(str(exc)) from None

    def load_host_manifest(self, host_id: str):
        return _committed_host_manifest(self.config_store().load_snapshot(), host_id)

    def config_store(self, *, operator_key=None, duration=None, ceiling=None):
        from .hq_sql_config import SqlFleetConfigRevisionStore

        return SqlFleetConfigRevisionStore(self.settings, broker=self.broker, clock=self.clock)

    def _runtime_authority(self):
        from .hq_sql_runtime import SqlRuntimeAuthority

        if self.settings.get("runtime") is None:
            raise ControlPlaneError("AUTHORITY_NOT_READY: SQL runtime binding unavailable")
        try:
            # Every frame read starts here: a signed pin in a trusted fleet refuses up front with
            # the actionable message instead of a generic "unavailable" (bh-taa04.3).
            authority_mode.require_fleet_compatible()
        except authority_mode.AuthorityModeConflict as exc:
            raise ControlPlaneError(str(exc)) from None
        return SqlRuntimeAuthority(self.settings, broker=self.broker, clock=self.clock)

    def authority_status(self):
        if self.settings.get("runtime") is None:
            return {"revision": "", "state": "AUTHORITY_NOT_READY", "authority_ready": False}
        enforce = authority_enforced()
        try:
            # Disabled enforcement (UNSUPPORTED, bh-6pqul) still reports an expired authority,
            # honestly marked not ready, instead of failing the status read.
            revision, state, _, _ = self._runtime_authority().load_state(allow_expired=not enforce)
        except ValueError as exc:
            raise ControlPlaneError(str(exc)) from None
        ready = enforce or self.clock() < state["expires_at"]
        return {"revision": revision, "state": state, "authority_ready": ready}

    def authority_signature(self, revision, state):
        """The signature verdict of the committed authority at `revision`, read AS OF that
        commit (so `state` needs no second comparison), over the binding that reads status."""
        if self.settings.get("runtime") is not None:
            return self._runtime_authority().head_signature(revision)
        return self._operator().head_signature(revision)

    def eligibility_authority_status(self):
        if self.settings.get("runtime") is None:
            return self.authority_status()
        try:
            head, state, *_ = self._runtime_authority().read_frame_composite()
            return {"revision": head, "state": state, "authority_ready": True}
        except ValueError:
            raise ControlPlaneError("qualified SQL authority unavailable") from None

    def fetch_config(self, frame, *, holder_identity=None):
        try:
            (_head, _state, route, _slot, record, _snapshot, _policies, _observation, _lease) = (
                self._runtime_authority().read_frame_composite()
            )
            if frame != route.frame_id or (
                holder_identity is not None and holder_identity != route.holder_identity
            ):
                raise ControlPlaneError("frame config identity differs from authenticated grant")
            return {
                **record["desired"],
                **({"emergency": record["emergency"]} if "emergency" in record else {}),
                "state": record["state"],
                "cordoned": record["cordoned"],
                "authority": record["authority"],
            }
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("qualified SQL frame config unavailable") from None

    def observe(self, manifest, *, now=None, observer_dir=None):
        if observer_dir is not None:
            raise ControlPlaneError("SQL observer storage is protected server-local custody")
        peer = self._peer_observation(manifest, now=now)
        if peer is not None:
            return peer
        return self.read_eligibility(manifest, now=now)[2]

    def _peer_observation(self, manifest, *, now=None):
        """Another frame's display liveness from hq-service's rows (bh-gq3um), or ``None``
        when `manifest` is this host's own incarnation (its registry route is this binding's
        principal), which keeps the full eligibility composite.

        The composite reads only this host's own principal, so every other frame used to fail
        its identity check and show stale with no LAST_SEEN. A frame that renews through
        hq-service is judged on its ``hq_live_incarnations`` row
        (:func:`beadhive.hq_sql_peer_liveness.judge`); a frame without one stays unavailable,
        with that reason. Read-only and never used to admit a write."""
        import math

        from .hq_sql_peer_liveness import judge

        at = self.clock() if now is None else now
        if type(at) not in (int, float) or not math.isfinite(at):
            raise ControlPlaneError("eligibility clock invalid")
        try:
            read = self._runtime_authority().read_peer_liveness(
                manifest.frame_id,
                manifest.host_id,
                manifest.instance_ref,
                enforce=authority_enforced(),
            )
            if read is None:
                return None
            route, slot, record, live, policy = read
            if getattr(manifest, "beadyard_id", None) != record["authority"].get("beadyard_id"):
                raise ControlPlaneError("frame belongs to a different beadyard")
            if live is None:
                raise ControlPlaneError("frame has no hq-service liveness row")
            return judge(
                live,
                policy,
                now=at,
                principal=route.principal,
                epoch=route.epoch,
                candidate=slot == "candidate",
            )
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError(f"qualified SQL peer liveness unavailable: {exc}") from None

    def watch_state(self, frame):
        try:
            (head, state, route, slot, record, _snapshot, _policies, row, _lease) = (
                self._runtime_authority().read_frame_composite()
            )
            if frame != route.frame_id:
                return None
            return self._authority_snapshot(state, route, slot, record, row)
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("qualified SQL frame state unavailable") from None

    def _authority_snapshot(self, state, route, slot, record, row):
        from .host_heartbeat_core import AuthoritySnapshot, ObservationAuthority

        authority = ObservationAuthority(**record["authority"])
        checked = self.clock()
        validity = authority_mode.snapshot_validity(
            checked, state["expires_at"], authority.candidate_expires_at
        )
        if row is None:
            sequence, digest, first_seen = 0, "", None
        else:
            observation = self._public_observation(
                row,
                route,
                slot,
                granted_public_key=record["public_key"],
                now=checked,
                signed=self.signed_liveness,
            )
            sequence, digest = row[0], row[1]
            first_seen = row[2] - observation.lease.leaseDurationSeconds
        return AuthoritySnapshot(
            authority,
            checked,
            validity,
            sequence,
            digest,
            first_seen,
            record["state"],
            record["state"] == "active" and not record["cordoned"],
            f"sql:observation/{route.principal}/{route.epoch}",
        )

    def load_config_authority_snapshot(self, frame, *, revision=None):
        try:
            (head, state, route, slot, record, snapshot, _policies, row, _lease) = (
                self._runtime_authority().read_frame_composite()
            )
            if (
                frame != route.frame_id
                or revision is not None
                and revision != snapshot.commit_revision
            ):
                raise ControlPlaneError(
                    "SQL config/authority snapshot identity or revision mismatch"
                )
            authority = self._authority_snapshot(state, route, slot, record, row)
            return ConfigAuthoritySnapshot(
                HqConsistencyToken(snapshot.backend_identity, snapshot.generation, head),
                snapshot,
                authority,
            )
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("qualified SQL config/authority snapshot unavailable") from None

    def heartbeat_reference(self, lease):
        from .hq_framelease_contracts import HeartbeatLease

        lease = HeartbeatLease.model_validate(lease)
        (_head, _state, route, _slot, record, _snapshot, _policies, _row, _lease) = (
            self._runtime_authority().read_frame_composite()
        )
        authority = record["authority"]
        if (
            lease.frame_id != route.frame_id
            or lease.holderIdentity != route.holder_identity
            or lease.instance_ref != route.instance_ref
            or lease.epoch != route.epoch
            or lease.key_id != route.signer_fingerprint
            or lease.audience != authority["audience"]
            or lease.config_revision != authority["config_revision"]
            or lease.beadyard_id != authority.get("beadyard_id")
        ):
            raise ControlPlaneError("heartbeat reference differs from current grant")
        return f"sql:inbox/{route.principal}/{route.epoch}"

    def publish_registration_evidence(self, manifest, *, signing_key, deadline=None):
        import uuid

        from . import hosts
        from .hq_sql_signatures import sign_registration

        manifest = hosts.HostManifest.model_validate(manifest)
        runtime = self._runtime_authority()
        if deadline is None:
            deadline = time.monotonic() + self.settings["runtime"]["operation_timeout"]
        try:
            (head, _state, route, _slot, record, _snapshot, _policies, _observation, _lease) = (
                runtime.read_frame_composite(deadline=deadline)
            )
            authority = record["authority"]
            if (
                manifest.frame_id != route.frame_id
                or manifest.host_id != route.holder_identity
                or manifest.instance_ref != route.instance_ref
                or authority["key_fingerprint"] != route.signer_fingerprint
                or manifest.beadyard_id != _snapshot.beadyard_id
                or manifest.beadyard_id != authority.get("beadyard_id")
            ):
                raise ControlPlaneError("registration manifest differs from current grant")
            request_id = str(uuid.uuid4())
            request = {
                "domain": (
                    "beadhive/sql-registration/v2"
                    if manifest.beadyard_id is not None
                    else "beadhive/sql-registration/v1"
                ),
                "request_id": request_id,
                "principal": route.principal,
                "frame_id": route.frame_id,
                "holder_identity": route.holder_identity,
                "instance_ref": route.instance_ref,
                "epoch": route.epoch,
                "key_fingerprint": route.signer_fingerprint,
                "audience": authority["audience"],
                "authority_revision": head,
                "manifest": manifest.model_dump(mode="json", exclude_none=True),
            }
            if manifest.beadyard_id is not None:
                request["beadyard_id"] = manifest.beadyard_id
            _, digest = runtime.publish_inbox(
                "registration",
                sign_registration(request, signing_key=signing_key),
                binding=route,
                expected_head=head,
                request_id=request_id,
                deadline=deadline,
            )
            return digest
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("SQL registration evidence unavailable") from None

    def publish_registration(self, manifest, *, attempts=3):
        from ruamel.yaml import YAML

        from . import host, hosts

        if type(attempts) is not int or attempts < 1:
            raise ControlPlaneError("registration attempt bound invalid")
        if self.settings.get("runtime") is None:
            raise ControlPlaneError("AUTHORITY_NOT_READY: SQL runtime binding unavailable")
        deadline = time.monotonic() + self.settings["runtime"]["operation_timeout"]
        if isinstance(manifest, hosts.HostManifest):
            record = manifest
        elif isinstance(manifest, str):
            (*_other, snapshot, _policies, _observation, _lease) = (
                self._runtime_authority().read_frame_composite(deadline=deadline)
            )
            documents = [
                document
                for document in snapshot.documents
                if document.path == f"hosts/{manifest}.yaml"
            ]
            if len(documents) != 1:
                raise ControlPlaneError("committed host manifest unavailable")
            record = hosts.HostManifest.model_validate(YAML(typ="safe").load(documents[0].content))
        else:
            raise ControlPlaneError("validated registration manifest required")
        key = host.signing_key()
        if not key:
            raise ControlPlaneError("frame registration requires its own runtime signing key")
        self.publish_registration_evidence(record, signing_key=key, deadline=deadline)
        return True

    def _operator(self):
        from .hq_sql_operator import SqlRuntimeOperator

        return SqlRuntimeOperator(self.settings, broker=self.broker, clock=self.clock)

    def _operator_deadline(self):
        binding = self.settings.get("authority_writer")
        if binding is None:
            raise ControlPlaneError("separate authority writer capability unavailable")
        return time.monotonic() + binding["operation_timeout"]

    def admit_open(self, authority, public_key, desired, *, expected, operator_key=""):
        """Open admission (bh-taa04.3): see :func:`open_admission_guard`."""
        desired = open_admission_guard(desired)
        return self.grant(
            authority,
            public_key,
            desired,
            expected=expected,
            operator_key=operator_key,
            admitted=True,
        )

    def grant(self, authority, public_key, desired, *, expected, operator_key, admitted=False):
        from .host_heartbeat_core import ObservationAuthority
        from .hq_grant_rules import GrantRefused, grant_transition
        from .hq_sql_signatures import public_key_problem

        _require_operator_key(operator_key)

        if not isinstance(authority, ObservationAuthority):
            raise ControlPlaneError("validated candidate authority required")
        # Validate both keys before any read or mutation, naming which key and why
        # (fixed reasons, never key material) instead of the generic "unavailable"
        # (bh-k1jwq).  OpenSSH trailing comments, spaces included, are accepted.
        for role, key in (
            ("candidate public key", public_key),
            (
                "operator public key (runtime_operator_public_key)",
                self.settings.get("runtime_operator_public_key"),
            ),
        ):
            problem = public_key_problem(key)
            if problem is not None:
                raise ControlPlaneError(f"SQL candidate grant: {role} invalid: {problem}")
        operator = self._operator()
        budget = self._operator_deadline()
        try:
            head, original, _crossref, _policies = operator.load(deadline=budget)
            transition = grant_transition(
                original,
                head=head,
                expected=expected,
                authority=authority,
                public_key=public_key,
                desired=desired,
                admitted=admitted,
                now=self.clock(),
                operator_public_key=self.settings["runtime_operator_public_key"],
            )
            return operator.publish(
                transition.state,
                expected_revision=expected,
                operator_key=operator_key,
                provisioned_route=transition.provisioned_route,
                deadline=budget,
            )
        except GrantRefused as exc:
            raise ControlPlaneError(str(exc)) from None
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError(
                _unavailable("SQL candidate grant unavailable", "candidate_grant_refused", exc)
            ) from None

    def prune_inbox(self, frame, *, retention_s, dry_run=False):
        """Operator-side bounded retention of signed-mode heartbeat inbox rows (bh-ce886)."""
        operator = self._operator()
        budget = self._operator_deadline()
        try:
            return operator.prune_inbox(
                frame, retention_s=retention_s, dry_run=dry_run, deadline=budget
            )
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            # SqlOperatorError messages are fixed text, never row or credential content.
            raise ControlPlaneError(f"SQL inbox prune unavailable: {exc}") from None

    def bind_beadyard(self, *, expected, operator_key):
        """Bind the existing SQL authority ledger to its current committed HQ ID."""
        _require_operator_key(operator_key)
        operator = self._operator()
        budget = self._operator_deadline()
        try:
            snapshot = self.config_store().load_snapshot()
            owner = snapshot.beadyard_id
            local_pin = config.load_host().get("hq", {}).get("beadyard_id")
            if owner is None or local_pin != owner:
                raise ControlPlaneError("SQL HQ identity and local pin must agree")
            head, original, _crossref, _policies = operator.load(deadline=budget)
            if head != expected or original["domain"] != guard.DOMAIN:
                raise ControlPlaneError("exact legacy authority revision required for binding")
            now = self.clock()
            remaining = int(original["expires_at"] - now)
            if remaining < 1:
                raise ControlPlaneError("expired authority cannot be revived by identity binding")
            state = json.loads(json.dumps(original))
            live = [
                record
                for entry in state["frames"].values()
                for record in (entry["active"], entry["candidate"])
                if record is not None
            ]
            if not live:
                raise ControlPlaneError("no live legacy grants require identity binding")
            for record in live:
                authority = record["authority"]
                expiry = authority["candidate_expires_at"]
                if (
                    "beadyard_id" in authority
                    or (
                        expiry is None
                        and record["state"] not in {"active", "draining", "drained", "parked"}
                    )
                    or (expiry is not None and expiry <= now)
                ):
                    raise ControlPlaneError("expired or already bound grant cannot be rebound")
                authority["beadyard_id"] = owner
            state.update(
                domain=guard.DOMAIN_V2,
                revision=original["revision"] + 1,
                issued_at=now,
                # A v1->v2 bind never raises expiry; a non-expiring authority stays so.
                expires_at=(
                    original["expires_at"]
                    if hq_authority_ceiling.non_expiring(original["expires_at"])
                    else now + remaining
                ),
            )
            guard.validate_state(state)
            guard.validate_legacy_binding_transition(original, state, trusted_now=now)
            return operator.publish(
                state, expected_revision=expected, operator_key=operator_key, deadline=budget
            )
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("SQL authority identity binding unavailable") from None

    def renew(
        self,
        *,
        expected,
        operator_key,
        duration=None,
        ceiling=None,
        frame=None,
        sql_only_fleet=None,
    ):
        """Rebind: re-sign the current authority against the current config head.

        `frame` (``bh hq authority rebind --frame``, bh-2chzr) also re-binds that frame's
        active/candidate grant ``config_revision`` to the current hive frame-policy revision.
        Without it a grant keeps its revision (a plain rebind never re-admits a frame to a
        changed policy), which is how a grant could stay on an old revision through every
        rebind and release upgrade while adopt refused it.

        A frame rebind that changes the principal a granted slot derives is refused unless
        `sql_only_fleet` asserts that no frame of this HQ is served through hq-service (see
        :meth:`_refuse_principal_move`). ``None`` reads the opt-in from
        ``BH_HQ_REBIND_SQL_ONLY_FLEET`` (bh-hdx4c7)."""
        _require_operator_key(operator_key)
        # Validate the explicit duration against the ceiling before any I/O.
        _signed_expiry(0, duration, ceiling)
        # Principal moves an SQL-only-fleet rebind applied while the frame kept its provisioned
        # principal; read by the CLI to remind the operator (bh-witi14).
        self.last_kept_principal_moves = []
        operator = self._operator()
        budget = self._operator_deadline()
        try:
            head, current, _crossref, _policies = operator.load(deadline=budget)
            if head != expected:
                raise ControlPlaneError("original authority revision changed")
            state = json.loads(json.dumps(current))
            state["revision"] += 1
            state["issued_at"] = self.clock()
            state["expires_at"] = _signed_expiry(state["issued_at"], duration, ceiling)
            if frame:
                self._rebind_frame_grant(state, frame)
                if sql_only_fleet is None:
                    from .hq_rebind_principal import sql_only_fleet_opted_in

                    sql_only_fleet = sql_only_fleet_opted_in()
                if not sql_only_fleet:
                    self._refuse_principal_move(current, state, frame)
                else:
                    from .hq_rebind_principal import state_moves

                    self.last_kept_principal_moves = state_moves(current, state, frame)
            return operator.publish(
                state,
                expected_revision=expected,
                operator_key=operator_key,
                deadline=budget,
            )
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError(
                _unavailable("SQL authority renewal unavailable", "authority_renewal_refused", exc)
            ) from None

    def _rebind_frame_grant(self, state, frame):
        """Point `frame`'s active/candidate grant at the current frame-policy revision.

        The target is the ``config_revision`` the current config head's ``managed_repos``
        frame policies carry: the projection the publication about to be signed will bind.
        A grant serves every hive its revision matches, so the target must be unambiguous:
        refused when no hive has a frame policy, or when hives carry different revisions
        (align them in fleet.yaml first). Only ``config_revision`` changes — never the
        incarnation binding (holder, instance, key, epoch, audience), so the frame keeps its
        incarnation and replay floor and its next beat follows the new revision.

        The name the grant DERIVES moves with it (``sql_principal`` hashes ``config_revision``,
        bh-vjfwrc). bh's own SQL route never re-derives it after admission (bh-hdx4c7): the
        frame logs in as the account provisioned for it, its registry row is found by that
        authenticated account (``route_at``) and matched to the grant by incarnation (frame,
        holder, instance, epoch, key), and the director's failover reads the registry the same
        way. hq-service v0.1.9 (bh-hq-2n6v) reads the registry that way too, but v0.1.8 and
        frames on bh older than 0.44.2 (bh-fkuzyn) key a frame by the derived name, and this host
        cannot tell which serve the fleet, so this route refuses a principal-changing frame
        rebind (:meth:`_refuse_principal_move`) unless the operator asserts the fleet is
        SQL-only.
        """
        from .hq_hive_policy import project_hive_policies

        entry = state.get("frames", {}).get(frame)
        records = [entry[slot] for slot in ("active", "candidate") if entry and entry.get(slot)]
        if not records:
            raise ControlPlaneError(
                f"rebind --frame {frame}: no active or candidate grant for that frame"
            )
        try:
            snapshot = self.config_store().load_snapshot()
            policies = project_hive_policies(
                snapshot, valid_until=state["expires_at"], now=state["issued_at"]
            )
        except ValueError:
            raise ControlPlaneError(
                f"rebind --frame {frame}: current hive frame policies unavailable"
            ) from None
        revisions = sorted({policy["config_revision"] for policy in policies.values()})
        if len(revisions) != 1:
            detail = (
                "no managed hive carries a frame_policy"
                if not revisions
                else "managed hives carry different frame_policy.config_revision values ("
                + ", ".join(
                    f"{prefix}={policy['config_revision']}"
                    for prefix, policy in sorted(policies.items())
                )
                + "); align them in fleet.yaml and publish the config first"
            )
            raise ControlPlaneError(f"rebind --frame {frame}: {detail}. Nothing was changed.")
        for record in records:
            record["authority"]["config_revision"] = revisions[0]

    @staticmethod
    def _refuse_principal_move(before, after, frame):
        """A frame rebind that changes a granted slot's derived principal, unless the operator
        asserted an SQL-only fleet (bh-hdx4c7).

        This route publishes the authority and leaves the principal registry alone. bh's SQL
        readers find the frame by its provisioned account, so for them that is safe, and so
        is hq-service v0.1.9 with frames on bh 0.44.2 or later (both resolve the registered
        principal by incarnation, bh-hq-2n6v / bh-fkuzyn). But ``hq.route`` is per host, and
        hq-service v0.1.8 or a frame on an older bh keys a frame by the name its grant derives:
        a frame served that way would be refused ``unprovisioned_principal``. Nothing in HQ
        state tells reliably which service and frame clients serve the fleet, so the operator
        says so with ``BH_HQ_REBIND_SQL_ONLY_FLEET=1``. Refused, nothing published; a rebind
        that changes no derived principal (the grant already on the target revision) passes."""
        from . import hq_rebind_principal

        moves = hq_rebind_principal.state_moves(before, after, frame)
        if moves:
            raise ControlPlaneError(hq_rebind_principal.sql_refusal(frame, moves))

    def accept_observation(self, frame, *, expected, operator_key, holder_identity=""):
        _require_operator_key(operator_key)
        operator = self._operator()
        budget = self._operator_deadline()
        try:
            head, original, _crossref, _policies = operator.load(deadline=budget)
            if head != expected:
                raise ControlPlaneError("original authority revision changed")
            entry = original.get("frames", {}).get(frame)
            if entry is None:
                raise ControlPlaneError("unknown frame observation")
            selected = [
                record
                for record in (entry["active"], entry["candidate"])
                if record is not None
                and (
                    not holder_identity or record["authority"]["holder_identity"] == holder_identity
                )
            ]
            if len(selected) != 1:
                raise ControlPlaneError("observation requires exact granted holder")
            holder = selected[0]["authority"]["holder_identity"]
            record, _registration, receipts = operator.evidence(
                frame, holder, expected_revision=head, deadline=budget
            )
            if not receipts:
                raise ControlPlaneError("accepted protected heartbeat absent")
            latest = receipts[0][3]
            if self.clock() - receipts[0][2] >= latest.leaseDurationSeconds:
                raise ControlPlaneError("accepted protected heartbeat expired")
            if record["state"] != "draining" or latest.state_seen != "drained":
                return head
            state = json.loads(json.dumps(original))
            target = state["frames"][frame]
            for slot in ("active", "candidate"):
                candidate = target[slot]
                if candidate and candidate["authority"]["holder_identity"] == holder:
                    candidate["state"] = "drained"
                    break
            state["revision"] += 1
            state["issued_at"] = self.clock()
            state["expires_at"] = guard.operator_signed_expiry(original, state["issued_at"])
            return operator.publish(
                state,
                expected_revision=head,
                operator_key=operator_key,
                deadline=budget,
            )
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("SQL protected observation unavailable") from None

    def lifecycle(
        self,
        verb,
        frame,
        action="plan",
        *,
        expected="",
        expected_host_id="",
        expected_release="",
        operator_key="",
        confirm=False,
        supersede=False,
        deadline=None,
        emergency_prefix="",
        emergency_reason="",
        emergency_duration=600,
        execution_digest="",
        _sql_deadline=None,
    ):
        operator = self._operator()
        budget = _sql_deadline or self._operator_deadline()
        try:
            head, original, _crossref, _policies = operator.load(deadline=budget)
            entry = original.get("frames", {}).get(frame)
            if entry is None:
                raise ControlPlaneError("frame has no operator grant")
            selected = [
                (slot, record)
                for slot, record in (("active", entry["active"]), ("candidate", entry["candidate"]))
                if record is not None
                and (
                    not expected_host_id
                    or record["authority"]["holder_identity"] == expected_host_id
                )
            ]
            if not selected and expected_host_id:
                selected = [
                    ("retired", record)
                    for record in reversed(entry["retired"])
                    if record["authority"]["holder_identity"] == expected_host_id
                ][:1]
            if not selected:
                raise ControlPlaneError("unknown protected incarnation")
            if len(selected) != 1:
                raise ControlPlaneError("lifecycle requires exact holder identity")
            slot, record = selected[0]
            authority = record["authority"]
            registration = None
            receipts = []
            if slot != "retired":
                _evidence_record, registration, receipts = operator.evidence(
                    frame,
                    authority["holder_identity"],
                    expected_revision=head,
                    deadline=budget,
                )
            latest = receipts[0][3] if receipts else None
            streak = 0
            for index, (sequence, _digest, first_seen, beat) in enumerate(receipts):
                if index and receipts[index - 1][0] != sequence + 1:
                    break
                if index and receipts[index - 1][2] - first_seen >= beat.leaseDurationSeconds:
                    break
                streak += 1
            from . import frame_emergency

            session = None
            if (
                verb == "emergency-admit"
                and slot != "retired"
                and latest is None
                and self.session_liveness_reader is True
            ):
                # A data-switched frame is live by its server-stamped session row and has no
                # accepted receipts (bh-r70zoy); emergency admission judges that row instead.
                try:
                    session = operator.session_evidence(
                        frame,
                        authority["holder_identity"],
                        expected_revision=head,
                        deadline=budget,
                    )
                except ValueError as exc:
                    if isinstance(exc, ControlPlaneError):
                        raise
                    raise ControlPlaneError(f"emergency admission: {exc}") from None
            release = latest.release.digest if latest else _session_release(session)
            result = {
                "frame_id": frame,
                "host_id": authority["holder_identity"],
                "instance_ref": authority["instance_ref"],
                "key_fingerprint": authority["key_fingerprint"],
                "epoch": authority["epoch"],
                "revision": head,
                "state": record["state"],
                "cordoned": record["cordoned"],
                "release": release,
                "registration_release": (
                    registration.release.digest
                    if registration is not None and registration.release is not None
                    else None
                ),
                "toplevel": latest.toplevel if latest else None,
                "image": latest.image if latest else None,
                "capabilities": (registration.capabilities.model_dump() if registration else None),
                "attestor_evidence_kind": (
                    "hq-server-session-row" if session is not None else "ed25519-runtime-signature"
                ),
                "consecutive_verified_beats": streak,
                "conformance": (latest.conformance.model_dump() if latest else None),
                "emergency": frame_emergency.status(record, self.clock()),
                "prior_active": entry["active"]["authority"]
                if slot == "candidate" and entry["active"]
                else None,
            }
            if session is not None:
                result["liveness_carrier"] = "session"
                result["session"] = _session_summary(session)
            if action in {"plan", "check"}:
                return result
            if action != "apply" or not confirm or authority_mode.key_required(operator_key):
                raise ControlPlaneError("apply requires explicit --confirm and operator key")
            if expected != head or expected_host_id != authority["holder_identity"]:
                raise ControlPlaneError("original authority/holder/release CAS mismatch")
            if expected_release != release:
                raise ControlPlaneError(_release_cas_refusal(expected_release, release))
            state = json.loads(json.dumps(original))
            target = state["frames"][frame]
            record = target[slot] if slot != "retired" else None
            now = self.clock()
            if slot == "retired" and verb != "retire":
                raise ControlPlaneError("retired incarnation cannot transition")
            if verb in {"emergency-admit", "emergency-revoke"}:
                from . import frame_emergency

                if original["expires_at"] <= now:
                    raise ControlPlaneError("emergency mutation requires current authority")
                if verb == "emergency-admit":
                    if slot == "candidate" and target["active"]:
                        raise ControlPlaneError(
                            "emergency admission cannot supersede active incarnation"
                        )
                    policy = _policies.get(emergency_prefix)
                    if policy is None or now >= policy["valid_until"]:
                        raise ControlPlaneError("emergency requires explicit current hive scope")
                    from .hq_authority_guard import requirements

                    requirements(policy["requires"], record["desired"]["caps"])
                    if policy["config_revision"] != authority["config_revision"]:
                        raise ControlPlaneError("emergency hive config revision mismatch")
                    try:
                        frame_emergency.authorize(
                            record,
                            prefix=emergency_prefix,
                            reason=emergency_reason,
                            duration=emergency_duration,
                            revision=head,
                            now=now,
                            registration=registration,
                            beat=latest,
                            execution_digest=execution_digest,
                            session=session,
                        )
                    except ValueError as exc:
                        # Fixed text naming the refused field (never key material), not the
                        # generic outage below.
                        if isinstance(exc, ControlPlaneError):
                            raise
                        raise ControlPlaneError(str(exc)) from None
                    if slot == "candidate":
                        target["active"], target["candidate"] = record, None
                else:
                    frame_emergency.revoke(record, now)
            elif verb == "admit":
                reviewing_emergency = slot == "active" and record.get("emergency", {}).get(
                    "review_required"
                )
                if not reviewing_emergency and (
                    slot != "candidate" or record["state"] != "pending"
                ):
                    raise ControlPlaneError("admit requires pending candidate")
                if (
                    not record["desired"]["declared"]
                    or registration is None
                    or latest is None
                    or streak < 3
                    or (
                        authority["candidate_expires_at"] is not None
                        and now >= authority["candidate_expires_at"]
                    )
                    or now - receipts[0][2] >= latest.leaseDurationSeconds
                    or registration.capabilities.model_dump() != record["desired"]["caps"]
                    or latest.conformance.status != "conformant"
                    or latest.conformance.profile != record["desired"]["profile"]
                    or not latest.conformance.checks
                    or any(check.status == "fail" for check in latest.conformance.checks)
                ):
                    raise ControlPlaneError("admit requires current complete trusted evidence")
                _require_admit_release(
                    registration.release.model_dump() if registration.release else None,
                    latest.release.model_dump(),
                    record["desired"],
                )
                if reviewing_emergency:
                    record["emergency"].update(review_required=False, revoked_at=now)
                if not reviewing_emergency and target["active"] and not supersede:
                    raise ControlPlaneError("another active incarnation requires supersede")
                if not reviewing_emergency and target["active"]:
                    old = target["active"]
                    old.update(state="retired", cordoned=True)
                    target["retired"].append(old)
                if not reviewing_emergency:
                    target["active"], target["candidate"] = record, None
                record.update(state="active", cordoned=False)
                record["authority"]["candidate_expires_at"] = None
            elif verb == "retire":
                if slot == "retired":
                    return result
                record.update(state="retired", cordoned=True)
                target[slot] = None
                target["retired"].append(record)
            elif verb == "cordon":
                if record["state"] != "active":
                    raise ControlPlaneError("cordon requires active frame")
                if record["cordoned"]:
                    return result
                record["cordoned"] = True
            else:
                transitions = {
                    "drain": ({"active", "draining"}, "draining"),
                    "park": ({"drained", "parked"}, "parked"),
                    "resume": ({"parked", "active"}, "active"),
                    "quarantine": (
                        {"pending", "active", "draining", "drained", "parked", "quarantined"},
                        "quarantined",
                    ),
                }
                if verb not in transitions or record["state"] not in transitions[verb][0]:
                    raise ControlPlaneError("illegal lifecycle transition")
                destination = transitions[verb][1]
                if record["state"] == destination and not (verb == "resume" and record["cordoned"]):
                    return result
                if verb == "drain":
                    if type(deadline) not in (int, float) or deadline <= now:
                        raise ControlPlaneError("drain requires future deadline")
                    record["drain_deadline"] = deadline
                record.update(state=destination, cordoned=verb != "resume")
            state["revision"] += 1
            state["issued_at"] = now
            state["expires_at"] = guard.operator_signed_expiry(original, now)
            operator.publish(
                state,
                expected_revision=head,
                operator_key=operator_key,
                deadline=budget,
            )
            if verb in {"emergency-admit", "emergency-revoke"}:
                frame_emergency.audit(verb, record, revision=head)
            return self.lifecycle(
                verb,
                frame,
                "check",
                expected_host_id=expected_host_id,
                _sql_deadline=budget,
            )
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("SQL operator lifecycle unavailable") from None

    @property
    def signed_liveness(self) -> bool:
        """``hq.sql.liveness: signed`` — read-time signed heartbeats, advisory lease expiry."""
        from .hq_sql_runtime import signed_liveness

        return signed_liveness(self.settings)

    @property
    def signed_hive_lease(self) -> bool:
        """Signed liveness with proposal-accepted hive leases (no receiver acknowledgment)."""
        from .hq_sql_runtime import signed_hive_lease

        return signed_hive_lease(self.settings)

    def _hive_fence(self, prefix):
        """The hive's current remote epoch fence; any failure to read it fails closed."""
        try:
            return self.fence_reader(prefix)
        except ControlPlaneError:
            raise
        except Exception as exc:  # noqa: BLE001 - git/registry failures all fail closed
            raise ControlPlaneError(
                f"signed hive lease for {prefix} needs its refs/bh/epoch fence, which could not "
                f"be read ({type(exc).__name__})"
            ) from None

    def require_hive_policy(self, prefix):
        """Refuse BEFORE any fence moves when the signed authority confers no hive policy.

        Every hive-lease acceptance path (the receiver, and signed proposals) rejects a prefix
        outside the operator-signed hive policy. Checking it first keeps adopt from advancing
        ``refs/bh/epoch`` toward a lease that can never be accepted (bh-qv8ig: agent-hitch
        burned epochs 18-21 this way). Read-only.
        """
        binding, policy = self._hive_policy_binding(prefix)
        if policy is None:
            raise ControlPlaneError(
                f"PLACEMENT: hive {prefix} has no operator-signed frame policy in the HQ "
                f"authority, so no hive lease for it can be accepted. Give its fleet.yaml "
                f"managed_repos entry a frame_policy (config_revision "
                f"{binding['grant_config_revision']}), publish the config, renew the HQ "
                f"authority, then adopt again. Nothing was changed."
            )
        if not binding["bound"]:
            if binding["slot"] != "active":
                detail = f"this frame's grant is in the {binding['slot']} slot, not active"
            else:
                detail = (
                    f"the hive policy is on config revision {binding['policy_config_revision']} "
                    f"but this frame's grant is on {binding['grant_config_revision']}; re-bind "
                    f"the grant from an operator host: {binding['repair']}. Note: "
                    f"{binding['repair_caveat']}"
                )
            raise ControlPlaneError(
                f"PLACEMENT: hive {prefix}'s signed frame policy is not bound to this frame's "
                f"active grant ({detail}). Nothing was changed."
            )
        return policy

    def hive_policy_binding(self, prefix, *, holder_identity=None):
        """Read-only: is `holder_identity`'s grant bound to `prefix`'s signed frame policy?

        The predicate adopt, the receiver and the placement director all enforce: an active
        grant whose ``config_revision`` equals the hive policy's. ``bh host eligible --hive``
        reports it as ``hive_policy_bound`` (bh-2chzr). `holder_identity` defaults to this
        frame; another identity is looked up in the same verified authority state. Returns a
        dict with ``bound``, both revisions, the ``slot`` and the ``repair`` command."""
        return self._hive_policy_binding(prefix, holder_identity=holder_identity)[0]

    def _hive_policy_binding(self, prefix, *, holder_identity=None):
        enforce = authority_enforced()
        try:
            # Session-routed (bh-n0ttm): liveness is irrelevant to the binding, but without
            # ``session_liveness`` the composite reads the receiver's public-observation row,
            # which a session-only incarnation's principal is not granted. The switch reads
            # the session tables when they exist and the observation row otherwise.
            _head, state, route, slot, record, _snapshot, policies, *_ = (
                self._runtime_authority().read_frame_composite(
                    enforce=enforce, session_liveness=True
                )
            )
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError(f"qualified SQL hive policy unavailable: {exc}") from None
        frame_id = route.frame_id
        if holder_identity is not None and holder_identity != route.holder_identity:
            matches = [
                (fid, name, candidate)
                for fid, entry in (state.get("frames") or {}).items()
                for name in ("active", "candidate")
                if (candidate := (entry or {}).get(name)) is not None
                and candidate["authority"]["holder_identity"] == holder_identity
            ]
            if len(matches) != 1:
                raise ControlPlaneError(f"no unique current grant for {holder_identity}")
            frame_id, slot, record = matches[0]
        policy = policies.get(prefix)
        grant_revision = record["authority"]["config_revision"]
        binding = {
            "prefix": prefix,
            "frame_id": frame_id,
            "slot": slot,
            "grant_config_revision": grant_revision,
            "policy_config_revision": policy["config_revision"] if policy else None,
            "bound": policy is not None
            and slot == "active"
            and policy["config_revision"] == grant_revision,
            "repair": (
                f"bh hq authority rebind --frame {frame_id} --expected-revision <R> "
                "--operator-key <key> --confirm (R from `bh hq authority status`; "
                "--operator-key may be omitted in trusted mode)"
            ),
            "repair_caveat": _frame_rebind_caveat("sql"),
        }
        return binding, policy

    @staticmethod
    def _public_observation(row, route, slot, *, granted_public_key, now, signed=False):
        """Verify one observation row; ``signed`` rows come from the frame's own inbox.

        A receiver row's freshness is the receiver's first-seen clock. A ``signed`` row
        (:func:`beadhive.hq_sql_runtime.newest_signed_heartbeat`) carries
        ``accepted_until = renewTime + leaseDurationSeconds``, so its age is the reader's
        clock minus the signed ``renewTime``; up to 30 s of future skew clamps to age 0.
        """
        from .host_heartbeat_core import VerifiedObservation
        from .hq_sql_runtime import SIGNED_LIVENESS_SKEW_SECONDS
        from .hq_sql_signatures import canonical, verify_heartbeat

        if row is None:
            return VerifiedObservation("missing", candidate=slot == "candidate")
        sequence, digest, accepted_until, body, envelope_body, signer = row
        try:
            if isinstance(body, memoryview):
                body = body.tobytes()
            if isinstance(envelope_body, memoryview):
                envelope_body = envelope_body.tobytes()
            if isinstance(body, str):
                body = body.encode()
            if isinstance(envelope_body, str):
                envelope_body = envelope_body.encode()
            envelope = json.loads(envelope_body)
            if envelope_body != canonical(envelope):
                raise ValueError()
            lease, verified_digest = verify_heartbeat(
                envelope, granted_public_key=granted_public_key
            )
            if (
                type(sequence) is not int
                or sequence < 1
                or lease.seq != sequence
                or lease.frame_id != route.frame_id
                or lease.holderIdentity != route.holder_identity
                or lease.instance_ref != route.instance_ref
                or lease.epoch != route.epoch
                or lease.key_id != signer
                or signer != route.signer_fingerprint
                or digest != verified_digest
                or body != canonical(lease.model_dump(mode="json", exclude_none=True))
            ):
                raise ValueError()
            first_seen = accepted_until - lease.leaseDurationSeconds
            age = now - first_seen
            if signed:
                if first_seen != lease.observed_at or age < -SIGNED_LIVENESS_SKEW_SECONDS:
                    raise ValueError()
                age = max(age, 0)
            elif age < 0:
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise ControlPlaneError("protected public observation invalid") from None
        return VerifiedObservation(
            "fresh" if now < accepted_until else "stale",
            verified=True,
            fresh=now < accepted_until,
            age_seconds=age,
            lease=lease,
            sha=digest,
            candidate=slot == "candidate",
            age_basis="signed-envelope-reader-clock" if signed else "protected-receiver-first-seen",
        )

    #: The SQL plane's eligibility read is data-switched onto session rows (bh-owqdg): callers
    #: may name the hive so the statement also reports ``current_hive_lease_holder``.
    session_liveness_reader = True

    def _composite_observation(self, row, route, slot, record, session, *, now):
        """Use the qualified transaction's selected liveness carrier for every reader."""
        if session is not None:
            return session
        return self._public_observation(
            row,
            route,
            slot,
            granted_public_key=record["public_key"],
            now=now,
            signed=self.signed_liveness,
        )

    def read_eligibility(self, manifest, *, now=None, prefix=None):
        """Return one qualified SQL config/authority/observation read boundary.

        When this incarnation's ``_session``/``_evidence`` tables exist (the data switch,
        bh-owqdg), the observation is the one-statement
        :class:`~beadhive.hq_sql_session.SessionObservation`; otherwise the signed or
        receiver-accepted observation exactly as before.
        """
        import math

        at = self.clock() if now is None else now
        if type(at) not in (int, float) or not math.isfinite(at):
            raise ControlPlaneError("eligibility clock invalid")
        # BH_HQ_AUTHORITY_ENFORCE=false (UNSUPPORTED, dev-only): expired authority and an
        # unbound config head are tolerated; the frame-identity comparisons below still hold.
        enforce = authority_enforced()
        try:
            result = self._runtime_authority().read_frame_composite(
                enforce=enforce, session_liveness=True, session_prefix=prefix
            )
            head, _state, route, slot, record, _snapshot, policies, row, _ = result[:9]
            session = result[9] if len(result) > 9 else None
            if (
                manifest.frame_id != route.frame_id
                or manifest.host_id != route.holder_identity
                or manifest.instance_ref != route.instance_ref
                or getattr(manifest, "beadyard_id", None) != _snapshot.beadyard_id
                or getattr(manifest, "beadyard_id", None) != record["authority"].get("beadyard_id")
                or enforce
                and not any(
                    policy["config_revision"] == record["authority"]["config_revision"]
                    for policy in policies.values()
                )
            ):
                raise ControlPlaneError("manifest or desired policy differs from current grant")
            desired = {
                **record["desired"],
                **({"emergency": record["emergency"]} if "emergency" in record else {}),
                "state": record["state"],
                "cordoned": record["cordoned"],
                "authority": record["authority"],
            }
            observation = self._composite_observation(row, route, slot, record, session, now=at)
            policy = record["desired"].get("release_policy")
            lease = getattr(observation, "lease", None)
            if policy is not None and session is None and lease is not None:
                # Signed-beat carrier under a release range: the catalog row for the beat's
                # measured digest, AS OF the head this composite verified.
                row = self._runtime_authority().read_release_catalog_row(
                    head, policy["catalog"], lease.release.model_dump()
                )
                observation = dataclasses.replace(observation, release_catalog_row=row)
            elif policy is not None and session is not None:
                # Session carrier: the manifest release stays the reference and need not equal
                # the grant's; it must itself be admitted (ADR section 4), judged on its own
                # catalog row AS OF the same verified head.
                held = getattr(manifest, "release", None)
                manifest_release = held.model_dump() if held is not None else None
                if manifest_release is not None and manifest_release != record["desired"].get(
                    "release"
                ):
                    row = self._runtime_authority().read_release_catalog_row(
                        head, policy["catalog"], manifest_release
                    )
                    observation = dataclasses.replace(observation, manifest_release_catalog_row=row)
            return head, desired, observation
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("qualified SQL eligibility unavailable") from None

    def read_hive_lease_record(self, prefix, *, holder_identity=None, incumbent_identity=None):
        from .host_lease_contracts import HostLease, _parse_stamp
        from .hq_sql_signatures import canonical

        if holder_identity is not None and incumbent_identity is not None:
            raise ControlPlaneError("hive lease identity qualifier ambiguous")
        signed = self.signed_liveness
        # Signed hive-lease mode (bh-qv8ig): the holder is resolved from the frame's own
        # signed proposals bound to the hive's current remote epoch fence, read FIRST so the
        # SQL operation budget is not spent on git.
        proposals = self.signed_hive_lease
        fence = self._hive_fence(prefix) if proposals else None
        # BH_HQ_AUTHORITY_ENFORCE=false (UNSUPPORTED, dev-only): skip authority expiry, config
        # binding, cordon/admission state and emergency review; lease ownership still holds.
        enforce = authority_enforced()

        try:
            (
                _head,
                _state,
                route,
                slot,
                record,
                _snapshot,
                policies,
                observation_row,
                lease_row,
                *extra,
            ) = self._runtime_authority().read_frame_composite(
                prefix=prefix,
                enforce=enforce,
                session_liveness=True,
                session_prefix=prefix,
                **({"hive_lease_epoch": fence.epoch} if fence is not None else {}),
            )
            session = extra[0] if extra else None
            evidence = extra[1] if len(extra) > 1 else None
            receiver = None
            # bh-a94qw: a director-written placement row (its witness verifies) owns the
            # hive's placement, so the 0.22.8 proposal resolver is dropped for it — frames'
            # signed proposals no longer count. The row stays bound to the epoch fence.
            director_owned = lease_row is not None and _director_row(prefix, lease_row)
            if lease_row is not None:
                revision, body, _request_id, _request_sha = lease_row
                if isinstance(body, memoryview):
                    body = body.tobytes()
                if isinstance(body, str):
                    body = body.encode()
                envelope = json.loads(body)
                if body != canonical(envelope) or set(envelope) != {"authority", "lease"}:
                    raise ControlPlaneError("protected hive lease carrier invalid")
                raw = envelope["lease"]
                if (
                    not isinstance(raw, dict)
                    or set(raw) != {"host_id", "label", "epoch", "adopted_at", "expires_at"}
                    or any(
                        type(raw[key]) is not str
                        for key in ("host_id", "label", "adopted_at", "expires_at")
                    )
                    or type(raw["epoch"]) is not int
                    or raw["epoch"] < 1
                    or _parse_stamp(raw["adopted_at"]) <= 0
                    or _parse_stamp(raw["expires_at"]) <= 0
                ):
                    raise ControlPlaneError("protected hive lease record invalid")
                # Signed liveness: expiry is an advisory failover hint (not part of the
                # record); tombstones and foreign holders are still refused below and by
                # every caller.
                receiver = (
                    revision,
                    HostLease(**raw, advisory_expiry=signed or session is not None),
                )
            if proposals:
                from .hq_signed_hive_lease import SignedHiveLeaseConflict, resolve

                try:
                    resolved = resolve(
                        prefix=prefix,
                        route=route,
                        slot=slot,
                        record=record,
                        fence=fence,
                        evidence=evidence if not director_owned else None,
                        receiver=receiver,
                    )
                except SignedHiveLeaseConflict as exc:
                    raise ControlPlaneError(f"signed hive lease fails closed: {exc}") from None
                if resolved.lease is None:
                    return resolved.revision, None
                revision, lease = resolved.revision, resolved.lease
            elif receiver is None:
                return "", None
            else:
                revision, lease = receiver
            from .frame_emergency import locally_active
            from .hq_authority_guard import emergency_review_required

            emergency = locally_active(record, prefix, self.clock())
            if proposals and resolved.source == "proposal":
                # Verified against this exact active grant by the resolver.
                same_incarnation = True
            elif proposals and resolved.source == "fence":
                same_incarnation = False  # another host's tenure; never this frame's
            else:
                # The lease names this exact grant, or an archived active predecessor
                # from a reviewed release rotation of the same identity lineage.
                same_incarnation = envelope["authority"] == {
                    "frame_id": route.frame_id,
                    **record["authority"],
                } or guard.same_incumbent_after_rotation(
                    envelope["authority"], route.frame_id, record
                )
            # Trusted (bh-mk97e) still honours emergency review, state, cordon and hive scope;
            # only deprecated BH_HQ_AUTHORITY_ENFORCE=false waives that content.
            waive = authority_mode.content_waived()
            if (
                not waive
                and (holder_identity is not None or incumbent_identity is not None)
                and emergency_review_required(record)
                and not emergency
            ):
                return revision, None
            if incumbent_identity is not None:
                if (
                    incumbent_identity != route.holder_identity
                    or not same_incarnation
                    or lease.host_id != incumbent_identity
                ):
                    return revision, None
            if holder_identity is not None:
                policy = policies.get(prefix)
                observation = self._composite_observation(
                    observation_row, route, slot, record, session, now=self.clock()
                )
                # Session evidence is authenticated by the exact committed principal route,
                # with freshness judged by the HQ server. Neither an old inbox beat nor the
                # hive lease's advisory expiry can substitute for this incarnation's proof.
                session_ok = session is None or (
                    session.session_epoch_matches
                    and not session.candidate
                    and session.authenticated_fresh_heartbeat
                    and session.conformance_pass
                    and session.release_matches
                    and (
                        session.current_hive_lease_holder
                        or proposals
                        and resolved.source == "proposal"
                    )
                )
                authority_ok = waive or not (
                    record["state"] != "active"
                    or record["cordoned"]
                    or policy is None
                    or enforce
                    and (
                        self.clock() >= policy["valid_until"]
                        or policy["config_revision"] != record["authority"]["config_revision"]
                    )
                )
                if (
                    holder_identity != route.holder_identity
                    or not same_incarnation
                    or lease.host_id != holder_identity
                    or (not lease.advisory_expiry and lease.is_expired(self.clock()))
                    or slot != "active"
                    or not authority_ok
                    or not observation.verified
                    or not session_ok
                    or (not observation.fresh and not emergency)
                ):
                    return revision, None
            return revision, lease
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("qualified SQL hive lease unavailable") from None

    def read_hive_lease(self, prefix, *, holder_identity=None):
        return self.read_hive_lease_record(prefix, holder_identity=holder_identity)[1]

    def read_placement(self, prefix):
        """The raw placement row for `prefix` (bh-a94qw), or ``None`` when unseeded.

        No resolver and no holder qualification: this is what the director last CASed (or the
        receiver last accepted), read through the frame's own SELECT grant. Callers decide
        placement-first adopts from it; write gates keep using :meth:`read_hive_lease_record`.
        """
        from .hq_sql_placement import PlacementError, parse_row

        try:
            result = self._runtime_authority().read_frame_composite(
                prefix=prefix, enforce=authority_enforced()
            )
            lease_row = result[8]
            return None if lease_row is None else parse_row(prefix, lease_row)
        except PlacementError as exc:
            raise ControlPlaneError(f"placement row for {prefix} invalid: {exc}") from None
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError("qualified SQL placement row unavailable") from None

    def require_frame_placeable(self, prefix):
        """Refuse a frame's own hive-lease proposal on a director-placed hive (bh-a94qw).

        In signed hive-lease mode a director-owned row drops the proposal resolver, so a
        proposal could never become the lease: refuse before anything moves. Receiver mode
        keeps accepting proposals against director rows (the Φ3 rollback path)."""
        if not self.signed_hive_lease:
            return None
        placed = self.read_placement(prefix)
        if placed is not None and placed.director:
            raise ControlPlaneError(
                f"PLACEMENT: hive {prefix} is placed by the director ({placed.describe()}); a "
                "frame cannot place itself in dolt-server HQ. Ask the director or operator to "
                "place this frame, then adopt. Nothing was changed."
            )
        return placed

    def heartbeat(self, lease, *, signing_key):
        from .hq_framelease_contracts import HeartbeatLease
        from .hq_sql_runtime import InboxUnknown, SessionOnlyIncarnation
        from .hq_sql_signatures import sign_heartbeat

        if self.settings.get("runtime") is None:
            raise ControlPlaneError("AUTHORITY_NOT_READY: SQL runtime binding unavailable")
        deadline = time.monotonic() + self.settings["runtime"]["operation_timeout"]
        lease = HeartbeatLease.model_validate(lease)
        runtime = self._runtime_authority()
        enforce = authority_enforced()
        try:
            head, state, _, _ = runtime.load_state(deadline=deadline, allow_expired=not enforce)
            binding = runtime.load_frame_binding(expected_head=head, deadline=deadline)
            entry = state.get("frames", {}).get(lease.frame_id)
            selected = [
                record
                for record in ((entry or {}).get("active"), (entry or {}).get("candidate"))
                if record is not None
                and record["authority"]["holder_identity"] == binding.holder_identity
                and record["authority"]["instance_ref"] == binding.instance_ref
                and record["authority"]["epoch"] == binding.epoch
                and record["authority"]["key_fingerprint"] == binding.signer_fingerprint
            ]
            if len(selected) != 1 or binding.frame_id != lease.frame_id:
                raise ControlPlaneError("frame principal has no exact operator-granted incarnation")
            authority = selected[0]["authority"]
            if (
                selected[0]["state"] == "retired"
                or enforce
                and authority["candidate_expires_at"] is not None
                and self.clock() >= authority["candidate_expires_at"]
                or (
                    lease.frame_id,
                    lease.holderIdentity,
                    lease.instance_ref,
                    lease.key_id,
                    lease.epoch,
                    lease.audience,
                    lease.config_revision,
                    lease.beadyard_id,
                )
                != (
                    authority["frame_id"],
                    authority["holder_identity"],
                    authority["instance_ref"],
                    authority["key_fingerprint"],
                    authority["epoch"],
                    authority["audience"],
                    authority["config_revision"],
                    authority.get("beadyard_id"),
                )
            ):
                raise ControlPlaneError("heartbeat does not match current granted incarnation")
            _, digest = runtime.publish_inbox(
                "heartbeat",
                sign_heartbeat(lease, signing_key=signing_key),
                binding=binding,
                expected_head=head,
                deadline=deadline,
            )
            return digest
        except (InboxUnknown, SessionOnlyIncarnation):
            raise
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError(str(exc)) from None

    def propose_hive_lease(
        self, prefix, lease, *, expected, operation, force=False, signing_key, deadline=None
    ):
        """Submit a signed frame proposal; only the separate receiver can mutate the lease."""
        import uuid

        from .host_lease_contracts import HostLease, lease_ref
        from .hq_sql_runtime import SessionOnlyIncarnation
        from .hq_sql_signatures import sign_hive_request

        lease_ref(prefix)
        if (
            self.settings.get("runtime") is None
            or force
            or operation not in {"adopt", "renew", "release"}
            or not isinstance(lease, HostLease)
            or not isinstance(expected, str)
        ):
            raise ControlPlaneError("frame hive lease proposal requires bound unforced operation")
        runtime = self._runtime_authority()
        try:
            head, state, _, _ = runtime.load_state(deadline=deadline)
            binding = runtime.load_frame_binding(expected_head=head, deadline=deadline)
            entry = state.get("frames", {}).get(binding.frame_id)
            record = entry.get("active") if entry else None
            if (
                record is None
                or record["authority"]["holder_identity"] != binding.holder_identity
                or record["authority"]["instance_ref"] != binding.instance_ref
                or record["authority"]["epoch"] != binding.epoch
                or record["authority"]["key_fingerprint"] != binding.signer_fingerprint
                or operation in {"adopt", "renew"}
                and (record["state"] != "active" or record["cordoned"])
                or operation != "release"
                and lease.host_id != binding.holder_identity
                or operation == "release"
                and lease.host_id != ""
            ):
                raise ControlPlaneError("hive lease proposal requires exact active incarnation")
            if operation != "release":
                from .frame_emergency import cap_lease

                lease = cap_lease(record, prefix, lease, self.clock())
            authority = record["authority"]
            request_id = str(uuid.uuid4())
            request = {
                "domain": (
                    "beadhive/sql-hive-lease/v2"
                    if authority.get("beadyard_id") is not None
                    else "beadhive/sql-hive-lease/v1"
                ),
                "request_id": request_id,
                "principal": binding.principal,
                "frame_id": binding.frame_id,
                "holder_identity": binding.holder_identity,
                "instance_ref": binding.instance_ref,
                "epoch": binding.epoch,
                "key_fingerprint": binding.signer_fingerprint,
                "audience": authority["audience"],
                "config_revision": authority["config_revision"],
                "authority_revision": head,
                "prefix": prefix,
                "expected_revision": expected,
                "operation": operation,
                "force": False,
                "lease": lease.to_record(),
            }
            if authority.get("beadyard_id") is not None:
                request["beadyard_id"] = authority["beadyard_id"]
            _, digest = runtime.publish_inbox(
                "hive_lease",
                sign_hive_request(request, signing_key=signing_key),
                binding=binding,
                expected_head=head,
                request_id=request_id,
                deadline=deadline,
            )
            return request_id, digest.removeprefix("sha256:"), binding, authority["audience"]
        except SessionOnlyIncarnation:
            raise ControlPlaneError(session_only_lease_refusal(prefix, operation)) from None
        except ValueError as exc:
            if isinstance(exc, ControlPlaneError):
                raise
            raise ControlPlaneError(str(exc)) from None

    def _recognised_signed_proposal(self, prefix, lease, request_id):
        """Read a just-committed signed proposal back as the resolved lease, or refuse.

        A physical read: acceptance is "this proposal is the lease at the current fence".
        Holder qualification (fresh heartbeat, admission) stays with every write gate, which
        reads with ``holder_identity`` exactly as before.
        """
        revision, current = self.read_hive_lease_record(prefix)
        if (
            current is None
            or current.epoch != lease.epoch
            or current.host_id != lease.host_id
            or current.adopted_at != lease.adopted_at
        ):
            raise ControlPlaneError(
                f"signed hive lease proposal {request_id} for {prefix} is committed but is not "
                f"the lease at the current epoch fence (resolved: "
                f"{current.describe() if current is not None else 'no holder'}); nothing may "
                "write this hive until an unforced adopt completes"
            )
        return revision

    def publish_hive_lease(self, prefix, lease, *, expected, operation, force=False):
        from . import host
        from .hq_sql_runtime import (
            InboxUnknown,
            SqlRuntimeDeadline,
            SqlRuntimeUnavailable,
        )
        from .hq_sql_transport import SqlTransportError

        if self.settings.get("runtime") is None:
            raise ControlPlaneError("AUTHORITY_NOT_READY: SQL runtime binding unavailable")
        self.require_frame_placeable(prefix)
        deadline = time.monotonic() + self.settings["runtime"]["operation_timeout"]
        try:
            signing_key = host.signing_key()
            if time.monotonic() >= deadline:
                raise ControlPlaneError("hive lease signing deadline exceeded")
            request_id, digest, binding, audience = self.propose_hive_lease(
                prefix,
                lease,
                expected=expected,
                operation=operation,
                force=force,
                signing_key=signing_key,
                deadline=deadline,
            )
        except InboxUnknown as exc:
            raise HqLeaseUnknown(exc.request_id, exc.payload_sha256, expected) from None
        if self.signed_hive_lease:
            # bh-qv8ig: no receiver acknowledgment to await. The committed signed proposal IS
            # the lease once it verifies at the current fence epoch; prove that by reading it
            # back through the same resolver every write gate uses.
            return self._recognised_signed_proposal(prefix, lease, request_id)
        if time.monotonic() >= deadline:
            raise HqLeaseUnknown(request_id, digest, expected, "deadline")
        # The proposal is committed from here on: nothing below may surface as a generic
        # connection error, because that hides the request and invites a repeated adoption
        # (bh-ktw0o). Budget exhaustion and transport loss both mean "acknowledgment unknown".
        try:
            runtime = self._runtime_authority()
            while time.monotonic() < deadline:
                result = runtime.read_public_result(
                    request_id,
                    request_sha256=digest,
                    principal=binding,
                    audience=audience,
                    expected_revision=expected,
                    deadline=deadline,
                )
                if time.monotonic() >= deadline:
                    raise HqLeaseUnknown(request_id, digest, expected, "deadline")
                if result is not None:
                    status, revision = result
                    if status == "rejected":
                        # bh-uy398: a durable receiver refusal is definite, not an outage.
                        raise ControlPlaneError(
                            f"trusted receiver rejected hive lease proposal {request_id}: "
                            f"reason={_reject_reason(revision)} (a definite refusal, NOT an HQ "
                            f"outage; the CAS revision {expected} was not consumed)"
                        )
                    if status != "accepted" or not revision:
                        raise ControlPlaneError("trusted receiver rejected hive lease proposal")
                    return revision
                time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        except SqlRuntimeDeadline:
            raise HqLeaseUnknown(request_id, digest, expected, "deadline") from None
        except (SqlRuntimeUnavailable, SqlTransportError):
            reason = "deadline" if time.monotonic() >= deadline else "transport"
            raise HqLeaseUnknown(request_id, digest, expected, reason) from None
        raise HqLeaseUnknown(request_id, digest, expected, "deadline")

    def __getattr__(self, name):
        if name in {
            "fetch_config",
            "publish_registration",
            "heartbeat",
            "watch_state",
            "observe",
            "read_eligibility",
            "read_hive_lease",
            "read_hive_lease_record",
            "publish_hive_lease",
            "load_config_authority_snapshot",
            "heartbeat_reference",
            "publish_registration_evidence",
            "grant",
            "accept_observation",
            "renew",
            "lifecycle",
        }:

            def unavailable(*_args, **_kwargs):
                raise ControlPlaneError("AUTHORITY_NOT_READY: SQL runtime binding unavailable")

            return unavailable
        raise AttributeError(name)


def _director_row(prefix, lease_row) -> bool:
    """Whether a raw placement row was written by the director (bh-a94qw)."""
    from .hq_sql_placement import is_director_row

    return is_director_row(prefix, lease_row)


def _managed_hive_dir(entry) -> Path:
    """The local checkout of managed hive `entry` — :func:`beadhive.registry.hive_dir`'s layout.

    Resolved through the config facade's composition ports rather than by importing
    ``registry``, which would pull this module's import edges into the config import cycle
    (bh-nyuyy.3). ``tests/test_hq_signed_hive_lease.py`` pins parity with ``registry.hive_dir``.
    """
    if str(entry.get("kind", "")) == "hq":  # registry.HQ_KIND: local HQ infra, not a triplet
        return config.hq_dir()
    missing = [k for k in ("provider", "org", "repo") if not entry.get(k)]
    if missing:  # mirrors registry.entry_triplet (not imported here, see above) (bh-s5721)
        raise ControlPlaneError(
            f"fleet entry missing {'/'.join(missing)} (provider/org/repo): "
            f"prefix={entry.get('prefix')!r}"
        )
    return (
        config._workspace_root_for_transition()
        / str(entry["provider"])
        / str(entry["org"])
        / str(entry["repo"])
    )


def _is_checkout_root(directory: Path) -> bool:
    """Whether `directory` is the top level of a Git checkout (``git rev-parse``, no path guess)."""
    result = run(
        ["git", "-C", str(directory), "rev-parse", "--show-toplevel"],
        capture=True,
        check=False,
        timeout=gitref.GIT_TIMEOUT,
    )
    if result.returncode:
        return False
    return Path((result.stdout or "").strip()).resolve() == Path(directory).resolve()


def _registry_fence_reader(prefix):
    """Read `prefix`'s ``refs/bh/epoch`` from its local clone's ``origin`` — the same remote
    and checkout the two-phase adopt CASes (:func:`beadhive.host_cli` adopt path).

    A hive this host does not carry cannot be resolved here and fails closed. The read is
    ``host_fence.read_fence`` expressed over ``gitref`` and the neutral fence contract, so this
    module never imports the fence IO module (bh-nyuyy.3 import boundary).
    """
    from .host_lease_contracts import EPOCH_REF, EpochFence

    entries = [
        entry
        for entry in config.load().get("managed_repos", []) or []
        if str(entry.get("prefix") or "") == prefix
    ]
    if len(entries) != 1:
        raise ControlPlaneError(f"hive {prefix} is not exactly one managed hive on this host")
    hive_dir = _managed_hive_dir(entries[0])
    if not _is_checkout_root(hive_dir):
        raise ControlPlaneError(
            f"hive {prefix} is not cloned on this host; its epoch fence cannot be read"
        )
    _sha, record = gitref.read_remote("origin", EPOCH_REF, cwd=Path(hive_dir))
    return None if record is None else EpochFence.from_record(record)


def host_sql_settings():
    """This host's validated ``hq.sql`` settings, as the SQL control plane and the SQL port
    adapter (bh-v3dyp) both take them."""
    cfg = config.load_host().get("hq", {})
    return _validated_sql_binding(cfg.get("sql", {})).model_dump()


def control_plane(hq_dir=None):
    # Backend connection/trust must be available before fleet/effective resolution.
    host_config = config.load_host()
    if _route(host_config) == "api":
        return api_control_plane(host_config)
    cfg = host_config.get("hq", {})
    sql = _validated_sql_binding(cfg.get("sql", {}))
    if sql.enabled:
        return SqlControlPlane(sql.model_dump())
    if cfg.get("mode", "git") != "git":
        raise ControlPlaneError(f"unsupported HQ control-plane mode: {cfg.get('mode')}")
    return GitControlPlane(hq_dir or config.hq_dir(), authority_anchor=cfg.get("authority_anchor"))


def attach_fleet_config(hq_dir=None, *, bootstrap=None, operator_key=None, hive_local=False):
    """Read back central config using only host-injected connection/trust inputs.

    Returning a binding and committed snapshot performs no checkout/Beads hydration,
    source migration, host identity change or implicit backend switch. `hive_local` lets a
    SQL read that only feeds hive-local config degrade a transient outage to the bounded-age
    cached verified snapshot in trusted mode (``load_snapshot_or_cached``, bh-kjxe9).
    """
    settings = bootstrap if bootstrap is not None else config.load_host().get("hq", {})
    if _route({"hq": settings}) == "api":
        store = api_control_plane({"hq": settings}).config_store()
        if hive_local:
            return store, store.load_snapshot_or_cached()
        return store, store.load_snapshot()
    mode = settings.get("mode", "git")
    sql = _validated_sql_binding(settings.get("sql", {}))
    if sql.enabled:
        store = SqlControlPlane(sql.model_dump()).config_store()
        if hive_local:
            return store, store.load_snapshot_or_cached()
        return store, store.load_snapshot()
    if mode != "git":
        raise ControlPlaneError(f"unsupported HQ configuration bootstrap mode: {mode}")
    plane = GitControlPlane(
        hq_dir or config.hq_dir(), authority_anchor=settings.get("authority_anchor")
    )
    store = plane.config_store(operator_key=operator_key)
    return store, store.load_snapshot()


# ---- route=api: the control plane over the HQ port (bh-e437a) ------------------------------


class HqPlaneUnavailable(HqUnavailable, ControlPlaneError):
    """The api plane could not serve a call: no hq-service route for the method, or the
    service could not be reached or read. Nothing was written, and SQL was never tried.

    Both an :class:`~beadhive.hq_port.HqUnavailable` (the port taxonomy) and a
    :class:`ControlPlaneError`, so a caller that already reports a control-plane refusal
    (every ``except ValueError`` CLI path) reports this one the same way."""


class HqPlaneRefused(HqRefused, ControlPlaneError):
    """The api plane refused what hq-service served: a definite verdict on the response (it is
    not bound to the signed authority record, ``authority_unbound``), or the service's own
    refusal of the request, with its code. Nothing was returned, and SQL was never tried.

    Both an :class:`~beadhive.hq_port.HqRefused` and a :class:`ControlPlaneError`, like
    :class:`HqPlaneUnavailable`."""


def _lease_refusal_hint(code) -> str:
    """The recovery a hive-lease refusal names, appended to its message (bh-8nla1l)."""
    if code == "bound_registration_required":
        return (
            ". This incarnation has no registration at hq-service: run "
            f"`{config.BINARY_ALIAS} hq publish-registration` (preview it with --dry-run), "
            "then adopt again"
        )
    return ""


def safe_plane_error(method, exc):
    """A copy of the api plane error *exc* whose text is ``<method>: `` plus its allow-list
    description (:func:`beadhive.heartbeat_diagnostics.describe`, over the adapter error it
    wraps when there is one): the class and a refusal's code are kept, raw exception text is
    not (bh-igd1m)."""
    from . import heartbeat_diagnostics

    source = exc.__cause__ if isinstance(exc.__cause__, Exception) else exc
    text = f"{method}: {heartbeat_diagnostics.describe(source)}"
    if isinstance(exc, HqPlaneRefused):
        return HqPlaneRefused(exc.code, text)
    if isinstance(exc, HqPlaneUnavailable):
        return HqPlaneUnavailable(text)
    return ControlPlaneError(text)


def _service_signs(_record):
    """The ``signer`` an api-plane admission passes: hq-service builds and signs the grant
    itself, so a call here is a defect, never a local signature."""
    raise ControlPlaneError("route=api: hq-service signs the grant; no local signer is used")


#: The control-plane methods a ``route: api`` host has no hq-service route for yet. Each raises
#: :class:`HqPlaneUnavailable` naming itself; none falls back to SQL. Later beads of bh-6se58
#: move names out of this set as the service gains the route.
API_UNROUTED = frozenset(
    {
        "accept_observation",
        "bind_beadyard",
        "fetch_config",
        "grant",
        "heartbeat",
        "heartbeat_reference",
        "lifecycle",
        "load_config_authority_snapshot",
        "propose_hive_lease",
        "prune_inbox",
        "read_placement",
        "release_upgrade",
        "require_frame_placeable",
        "require_hive_policy",
        "watch_state",
    }
)

#: The frame-lifecycle verbs of the operator's emergency break-glass. hq-service exposes no
#: route for either, so an api host refuses them naming the SQL-route opt-in (bh-4y946b).
EMERGENCY_VERBS = frozenset({"emergency-admit", "emergency-revoke"})

#: Seconds a committed config snapshot read through the port stays valid when the service
#: names no validity (the SQL store's default ``hq.sql.cache_ttl``).
API_CONFIG_VALID_FOR_S = 30.0

#: Seconds one api-plane read may take end to end (the SQL plane's default operation timeout).
API_DEADLINE_S = 15.0


def _no_api_route(method: str) -> HqPlaneUnavailable:
    return HqPlaneUnavailable(f"{method}: no hq-service route on an hq.route api host")


def _route(host_config) -> str:
    """The host's ``hq.route`` (:func:`beadhive.hq_port.configured_route`), as a
    control-plane refusal when invalid."""
    try:
        return configured_route(host_config)
    except HqRouteError as exc:
        raise ControlPlaneError(str(exc)) from None


def host_route() -> str:
    """This host's ``hq.route`` (``BH_HQ_ROUTE`` > ``hq.route`` > ``hq.mode: api`` > ``sql``)."""
    return _route(config.load_host())


def _api_port(host_config):
    """The hq-service adapter :func:`beadhive.hq_service_adapter.select_hq_port` builds for
    ``route: api``, with whatever response verifier it wires. Lazy, so a ``route: sql`` host
    never imports the HTTP adapter. Resolved by name, not imported: the adapter reaches the SQL
    adapter (its ``sql`` route), and a static edge would add an import cycle to the reviewed
    snapshot (``scripts/check_import_boundaries.py``)."""
    import importlib

    adapter = importlib.import_module(f"{__package__}.hq_service_adapter")
    try:
        return adapter.select_hq_port(host_config, route="api")
    except HqRouteError as exc:
        raise ControlPlaneError(str(exc)) from None


def api_control_plane(host_config):
    """The control plane of a ``route: api`` host: every read goes through the HQ port. The
    host's restore floor (``hq.api.floor_path``) also custodies the bounded-age cached config
    snapshot (:meth:`ApiConfigStore.load_snapshot_or_cached`)."""
    from collections.abc import Mapping

    hq = host_config.get("hq") if isinstance(host_config, Mapping) else None
    api = hq.get("api") if isinstance(hq, Mapping) else None
    api = api if isinstance(api, Mapping) else {}
    return ApiControlPlane(
        _api_port(host_config),
        floor_path=str(api.get("floor_path") or "") or None,
        operator_public_key=str(api.get("operator_public_key") or ""),
    )


def host_api_plane():
    """The api control plane of this host's own config (the operator CLI verbs')."""
    return api_control_plane(config.load_host())


class ApiConfigStore:
    """Committed fleet config over the port's ``read_config`` (the SQL store's read shape).

    Every snapshot is bound to the signed authority record (bh-h9dn1): the authority envelope
    the config read carries must be the head and record a separate verified ``GET /authority``
    serves, or the read is refused (:class:`HqPlaneRefused` ``authority_unbound``). A pinned
    ``revision`` must still be the current config head, as on the SQL store. Publication is
    ``/config/{plan,apply}`` (:meth:`publish_snapshot`); every other public store method has no
    hq-service route and raises :class:`HqPlaneUnavailable` naming itself."""

    def __init__(self, plane):
        self._plane = plane

    def load_snapshot(self, *, revision=None, deadline=None):
        snapshot = self._plane._bound_snapshot(deadline=deadline)
        if revision is not None and revision != snapshot.commit_revision:
            raise ControlPlaneError("requested configuration revision is no longer current")
        return snapshot

    def publish_snapshot(self, documents, *, expected_revision, deadline=None):
        """Publish the ordered snapshot over ``expected_revision`` and return the committed one.

        The SQL publisher's own carrier, host-only, secret, schema and plugin checks run here,
        before any request, and then the one rule every fleet writer meets: a publication that
        loosens trust (:func:`beadhive.hq_trust_profile.loosened`) or that needs the operator's
        signature is refused, since the api route is not given the key yet."""
        from . import config_publish_signal, hq_trust_profile
        from .hq_sql_config import SqlConfigError, _check_plugin_settings
        from .hq_sql_config import _validated_with_fleet_json as validated

        try:
            documents = validated(tuple(documents))
            previous = self.load_snapshot(deadline=deadline)
            if previous.commit_revision != expected_revision:
                raise ControlPlaneError(
                    "the committed config changed since it was read; nothing was sent. Read it "
                    "again and run the command again"
                )
            _check_plugin_settings(documents, previous.documents)
        except SqlConfigError as exc:
            raise ControlPlaneError(f"fleet config refused, nothing was sent: {exc}") from None
        looser = hq_trust_profile.loosened(previous.documents, documents)
        if looser:  # names only: a config value is never printed
            raise ControlPlaneError(
                f"this publication loosens trust ({', '.join(looser)}) and bh does not sign on "
                "hq.route: api yet, so nothing was published: run the same command with "
                "BH_HQ_ROUTE=sql"
            )
        try:
            result = self._plane._publish_config(documents, expected_revision, deadline)
        finally:
            config_publish_signal.published()  # seen by this process's next config load
        try:
            return self.load_snapshot()
        except (HqUnavailable, HqRefused, HqDeadline, ControlPlaneError) as exc:
            done = (
                "needed no change"
                if result["outcome"] == "unchanged"
                else f"publication {result['publication_id']} was accepted"
            )
            raise ControlPlaneError(
                f"fleet config {done} at authority revision {result['revision']}, but reading it "
                f"back failed: {exc}"
            ) from exc

    def load_snapshot_or_cached(self, *, warn=None):
        """:meth:`load_snapshot`, degrading an unavailable service to the cached verified
        snapshot (the SQL store's ``load_snapshot_or_cached`` rules, bh-kjxe9): trusted
        authority mode only, a snapshot bound within ``API_CONFIG_VALID_FOR_S``, and a restore
        floor that still names the authority head it was bound to. A refusal never degrades."""
        return self._plane._snapshot_or_cached(warn=warn)

    def authority_binding(self, crossref, policies, *, expires_at, deadline=None):
        """``(bound, latest_head, bound_snapshot)``: bound only on an exact cross-reference to
        the current committed head. A tolerated descendant head needs the config history,
        which the port does not serve here, so it reports not bound (reporting only)."""
        snapshot = self.load_snapshot(deadline=deadline)
        head = snapshot.commit_revision
        bound = (snapshot.backend_identity, snapshot.generation, head) == tuple(crossref)
        return bound, head, snapshot if bound else None

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def unrouted(*_args, **_kwargs):
            raise _no_api_route(f"config_store.{name}")

        return unrouted


def _announce_fenced(plan) -> None:
    """Print, before the apply, the frames the service's plan says the publication fences."""
    fenced = (plan.get("summary") or {}).get("fenced") or []
    if not fenced:
        return
    print(f"notice: this publication fences {len(fenced)} frame grant(s):", file=sys.stderr)
    for entry in fenced:
        print(
            "  frame {frame_id} ({slot}) on hive {prefix}: {reason}".format_map(
                {
                    key: str(entry.get(key) or "?")
                    for key in ("frame_id", "slot", "prefix", "reason")
                }
            ),
            file=sys.stderr,
        )
    if any(entry.get("reason") == "revision" for entry in fenced):
        print(
            "  a `revision` entry is renewed with `bh hq authority rebind --frame <frame>`",
            file=sys.stderr,
        )


#: Processes that already warned about a degraded api config read (once per floor path).
_API_DEGRADED_WARNED: set = set()


class ApiControlPlane:
    """The HQ control plane of an ``hq.route: api`` host (bh-e437a).

    Every call is one HQ port call on the hq-service adapter; it opens no SQL connection and
    never falls back to SQL. Port results are the verified shapes the SQL adapter returns
    (``read_authority``: ``(head, state, crossref, policies)``; ``read_config``: a
    :class:`~beadhive.modules.config.domain.ports.FleetConfigSnapshot`; ``read_eligibility``:
    ``(head, desired, observation)``). A method in :data:`API_UNROUTED` raises
    :class:`HqPlaneUnavailable` naming the method.
    """

    config_backend = "api"

    @staticmethod
    def verified_manifest_absence(error: BaseException) -> bool:
        return isinstance(error, CommittedManifestAbsent)

    #: The eligibility read takes the hive, so it also reports ``current_hive_lease_holder``
    #: (the hive-lease row through the port), as the SQL session reader does (bh-h9dn1).
    session_liveness_reader = True

    def __init__(
        self,
        port,
        *,
        clock=time.time,
        deadline_s=API_DEADLINE_S,
        floor_path=None,
        operator_public_key="",
    ):
        self.port, self.clock = port, clock
        self._deadline_s = deadline_s
        self._floor_path = floor_path
        self._operator_public_key = operator_public_key

    def _port_call(self, method, *args, deadline=None, **kwargs):
        """``port.<method>(...)`` under one bounded deadline. An unavailable service is an
        :class:`HqPlaneUnavailable` and a refusal an :class:`HqPlaneRefused` (its code kept),
        each naming the method; nothing is retried or rerouted."""
        if deadline is None:
            deadline = time.monotonic() + self._deadline_s
        try:
            return getattr(self.port, method)(*args, deadline=deadline, **kwargs)
        except (HqPlaneUnavailable, HqPlaneRefused):
            raise
        except HqUnavailable as exc:
            raise HqPlaneUnavailable(f"{method}: {exc}") from exc
        except HqRefused as exc:
            raise HqPlaneRefused(exc.code, f"{method}: {exc.reason}") from exc

    @staticmethod
    def _api_read_error(method, exc):
        """Map a :class:`~beadhive.hq_api_eligibility.ApiReadError` onto the plane's errors."""
        if exc.code == "authority_unbound":
            return HqPlaneRefused("authority_unbound", f"{method}: {exc.reason}")
        if exc.code == "grant_mismatch":
            return ControlPlaneError(exc.reason)
        return HqPlaneUnavailable(f"{method}: {exc.reason}")

    def _signed_authority(self, *, deadline=None):
        """The verified ``GET /authority`` envelope the api reads are bound to."""
        return self._port_call("read_authority", deadline=deadline)

    def _bound_snapshot(self, *, deadline=None):
        """The committed config snapshot, bound to the signed authority record (bh-h9dn1)."""
        from . import hq_api_eligibility as api_reads

        result = self._port_call("read_config", deadline=deadline)
        if not isinstance(result, dict):  # the SQL adapter's snapshot passes through
            return self._snapshot(result)
        authority = self._signed_authority(deadline=deadline)
        try:
            head, _record = api_reads.bind_envelope(
                result.get("authority"), authority, what="config read"
            )
        except api_reads.ApiReadError as exc:
            raise self._api_read_error("read_config", exc) from None
        snapshot = self._snapshot(result)
        # The bound head names the operator's config: its fleet default is authorised when
        # verified (signed), as the SQL binding learns it. Unverified (trusted), only a host
        # pinned trusted adopts a trusted default, from the unsigned authority it already
        # honours (bh-obx3g); a signed host never reaches here with an unsigned record.
        if authority_enforced():
            authority_mode.observe_fleet_default(snapshot, authorised=True, via="api")
        else:
            authority_mode.observe_pinned_fleet_default(snapshot)
        self._remember(snapshot, head)
        return snapshot

    # ---- bounded-age cached snapshot (the SQL store's bh-kjxe9 fallback) ------------------

    def _cache_path(self):
        if not self._floor_path or not Path(self._floor_path).is_absolute():
            return None
        floor = Path(self._floor_path)
        return floor.with_name(floor.name + ".config-snapshot")

    def _remember(self, snapshot, head):
        """Persist the snapshot just bound to authority ``head``, owner-only, best effort."""
        from .modules.config.domain.ports import ordered_documents_digest as _digest

        path = self._cache_path()
        if path is None:
            return
        body = json.dumps(
            {
                "authority_head": head,
                "backend_identity": snapshot.backend_identity,
                "generation": snapshot.generation,
                "head": snapshot.commit_revision,
                "fetched_at": snapshot.fetched_at,
                "digest": _digest(snapshot.documents),
                "documents": [[item.path, item.content] for item in snapshot.documents],
            },
            sort_keys=True,
        )
        temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(body)
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)

    def _cached(self, now):
        """``(reason, snapshot)``: the cached snapshot iff it is within the validity window
        and the restore floor still names the authority head it was bound to."""
        from .modules.config.domain.ports import (
            FleetConfigDocument,
            FleetConfigSnapshot,
        )
        from .modules.config.domain.ports import ordered_documents_digest as _digest

        path = self._cache_path()
        if path is None or not path.exists() or path.is_symlink():
            return "no cached verified snapshot", None
        floor_path = Path(self._floor_path)
        try:
            if path.stat().st_mode & 0o077 or floor_path.stat().st_mode & 0o077:
                return "cached snapshot custody changed", None
            cached = json.loads(path.read_text())
            floor = json.loads(floor_path.read_text())
            documents = tuple(FleetConfigDocument(p, c) for p, c in cached["documents"])
            fetched_at = float(cached["fetched_at"])
            authority_head = str(cached["authority_head"])
            snapshot = FleetConfigSnapshot(
                cached["backend_identity"],
                cached["head"],
                cached["generation"],
                fetched_at,
                fetched_at + API_CONFIG_VALID_FOR_S,
                documents,
            )
            digest = cached["digest"]
        except (OSError, ValueError, KeyError, TypeError):
            return "cached snapshot unreadable", None
        if floor.get("head") != authority_head:
            return "restore floor moved past the cached snapshot", None
        if _digest(documents) != digest:
            return "cached snapshot digest mismatch", None
        if not fetched_at <= now < fetched_at + API_CONFIG_VALID_FOR_S:
            return f"cached snapshot older than {int(API_CONFIG_VALID_FOR_S)}s", None
        return None, snapshot

    def _snapshot_or_cached(self, *, warn=None):
        try:
            return self._bound_snapshot()
        except HqPlaneUnavailable as exc:
            if not authority_mode.trusted():
                raise HqPlaneUnavailable(
                    f"{exc}; no cached fallback in signed authority mode"
                ) from None
            reason, snapshot = self._cached(self.clock())
            if snapshot is None:
                raise HqPlaneUnavailable(f"{exc}; no cached fallback: {reason}") from None
            if self._floor_path not in _API_DEGRADED_WARNED:
                _API_DEGRADED_WARNED.add(self._floor_path)
                age = max(0, int(self.clock() - snapshot.fetched_at))
                message = (
                    f"⚠ {exc}; using the cached verified HQ config "
                    f"{snapshot.commit_revision[:12]} ({age}s old) for this hive-local command"
                )
                if warn is not None:
                    warn(message)
                else:
                    print(message, file=sys.stderr)
            return snapshot

    def _port_write(self, method, *args, **kwargs):
        """``port.<method>(...)`` for a write, under one bounded deadline. A definite refusal is
        :class:`HqPlaneRefused` (code kept), an unreachable service :class:`HqPlaneUnavailable`;
        a write whose outcome is unknown says so. Nothing is retried or rerouted."""
        deadline = time.monotonic() + self._deadline_s
        try:
            return getattr(self.port, method)(*args, deadline=deadline, **kwargs)
        except HqRefused as exc:
            raise HqPlaneRefused(exc.code, f"{method}: {exc.reason}") from exc
        except HqOutcomeUnknown as exc:
            raise ControlPlaneError(
                f"{method}: the write may have committed; re-read before retrying ({exc})"
            ) from exc
        except (HqUnavailable, HqDeadline) as exc:
            raise HqPlaneUnavailable(f"{method}: {exc}") from exc

    def config_store(self, *, operator_key=None, duration=None, ceiling=None):
        return ApiConfigStore(self)

    def _publish_config(self, documents, expected_revision, deadline):
        """``port.publish_config``, with what to do next added to each way it can fail."""
        if deadline is None:  # one share each: plan, the sends and the comparison
            deadline = time.monotonic() + self._deadline_s * 4
        try:
            return self.port.publish_config(
                documents,
                expected_revision=expected_revision,
                vet=_announce_fenced,
                deadline=deadline,
            )
        except HqRefused as exc:
            hint = ""
            if exc.code == "stale_revision" and "authority rebind" not in exc.reason:
                hint = (
                    ". Read the config again and rerun; if it is refused again, hq-service still "
                    "serves the config head of the last rebind: run `bh hq authority rebind`"
                )
            raise HqPlaneRefused(exc.code, f"publish_config: {exc.reason}{hint}") from exc
        except HqOutcomeUnknown as exc:
            raise ControlPlaneError(f"publish_config: {exc}") from exc
        except (HqUnavailable, HqDeadline) as exc:
            hint = ""
            if " 404" in str(exc):
                hint = (
                    " (no /config/plan route: it needs hq-service v0.1.14; publish with "
                    "BH_HQ_ROUTE=sql)"
                )
            raise HqPlaneUnavailable(f"publish_config: {exc}{hint}; nothing was applied") from exc

    # ---- join and provisioning (bh-obhfx): the port's admission writes ------------------
    # No SQL login, no grant, no secret: hq-service holds the only database account, so
    # ``register_incarnation`` passes no ``login_secret`` and ``admit`` no local signer.

    def publish_manifest(self, manifest, *, expected_revision):
        """``PUT /manifests/{host_id}``: publish this host's manifest; returns the config head.
        The service CASes its own config head (``expected_revision`` is the head this caller
        read, kept for an unknown outcome)."""
        from . import config_publish_signal

        if hasattr(manifest, "model_dump"):
            manifest = manifest.model_dump(mode="json", exclude_none=True)
        try:
            return self._port_write(
                "publish_manifest", dict(manifest), expected_revision=expected_revision
            )
        finally:
            config_publish_signal.published()

    def withdraw_manifest(self, host_id, *, expected_revision):
        """``DELETE /manifests/{host_id}``: withdraw a host's manifest; returns the config head
        (unchanged, ``replayed``, when there was none)."""
        from . import config_publish_signal

        try:
            return self._port_write(
                "withdraw_manifest", host_id, expected_revision=expected_revision
            )
        finally:
            config_publish_signal.published()

    def register_incarnation(self, authority, *, expected):
        """``POST /incarnations``: register *authority*'s incarnation (its liveness row) with
        hq-service. The principal is derived, never chosen: ``frame_`` + 20 hex of the
        canonical authority identity. Operator-bound at the Gateway. Returns the (unchanged)
        authority head."""
        from .hq_sql_signatures import sql_principal

        route = (
            sql_principal(authority),
            authority.frame_id,
            authority.holder_identity,
            authority.instance_ref,
            authority.epoch,
            authority.key_fingerprint,
        )
        return self._port_write(
            "register_incarnation", route, expected_revision=expected, frame_address=""
        )

    def admit_open(self, authority, public_key, desired, *, expected, operator_key=""):
        """``POST /admissions/{frame}`` (``kind: open``): open admission in a trusted fleet
        (:func:`open_admission_guard`). hq-service builds and signs the ACTIVE grant from the
        committed manifest; the incarnation must already be registered. Frame-bound at the
        Gateway. Returns the new authority head."""
        from .hq_port import AdmissionRequest

        desired = open_admission_guard(desired)
        request = AdmissionRequest(
            frame=authority.frame_id,
            authority=authority,
            public_key=public_key,
            desired=desired,
            admitted=True,
        )
        return self._port_write(
            "admit",
            authority.frame_id,
            request,
            signer=_service_signs,
            expected_revision=expected,
        )

    def plan_admission(self, authority, public_key, desired, *, expected):
        """``POST /admissions/{frame}`` with ``"plan": true`` (hq-service v0.1.4, bh-j7pdz):
        the plan of the open admission :meth:`admit_open` would make, for the operator to sign
        (an operator-signed authority is never replaced unsigned). Nothing is written.
        Frame-bound at the Gateway. Returns ``(request body, plan)``."""
        from .hq_port import AdmissionRequest, admission_body

        desired = open_admission_guard(desired)
        request = AdmissionRequest(
            frame=authority.frame_id,
            authority=authority,
            public_key=public_key,
            desired=desired,
            admitted=True,
        )
        plan = self._port_write(
            "plan_admission", authority.frame_id, request, expected_revision=expected
        )
        return admission_body(request, expected), plan

    def apply_admission(self, frame, body):
        """``POST /admissions/{frame}`` with the planned, operator-signed apply ``body``
        (bh-j7pdz). Frame-bound at the Gateway. Returns the new authority head."""
        return self._port_write("apply_admission", frame, body)

    def load_host_manifest(self, host_id: str):
        return _committed_host_manifest(self.config_store().load_snapshot(), host_id)

    def _snapshot(self, result):
        """The verified ``read_config`` result as a ``FleetConfigSnapshot``.

        hq-service ``GET /config`` (v0.1.0, ``store/reads.go`` ``ConfigRead``) is ``{authority:
        {head, record, signature}, publication, sequence, documents_sha256, documents: [{path,
        kind, ordinal, sha256, content}]}``. The signed ``record`` carries the config
        cross-reference (``config_backend``, ``config_generation``, ``config_head``), which is the
        snapshot's backend identity, generation and commit revision; the documents must digest to
        ``documents_sha256``. The service states no validity window, so the snapshot's is the
        plane's own ``API_CONFIG_VALID_FOR_S``."""
        from .modules.config.domain.ports import (
            FleetConfigDocument,
            FleetConfigSnapshot,
            ordered_documents_digest,
        )

        if isinstance(result, FleetConfigSnapshot):
            return result
        try:
            record = result["authority"]["record"]
            documents = tuple(
                FleetConfigDocument(str(item["path"]), str(item["content"]))
                for item in result["documents"]
            )
            if ordered_documents_digest(documents) != result["documents_sha256"]:
                raise ValueError("config documents do not match their digest")
            fetched = float(self.clock())
            return FleetConfigSnapshot(
                record["config_backend"],
                record["config_head"],
                record["config_generation"],
                fetched,
                fetched + API_CONFIG_VALID_FOR_S,
                documents,
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            raise HqPlaneUnavailable(
                "read_config: the verified result is not a committed config snapshot"
            ) from None

    def authority_state(self, *, allow_expired=False):
        """``(head, state, crossref, policies)``: the verified operator authority.

        The verified ``GET /authority`` body is the signed envelope ``{head, record,
        signature}``; ``record`` is the signed authority (``state``, ``hive_policies`` and the
        ``config_backend`` / ``config_generation`` / ``config_head`` cross-reference), the same
        record the SQL operator writes. A 4-tuple (the SQL adapter's shape) passes through."""
        result = self._port_call("read_authority", allow_expired=allow_expired)
        if isinstance(result, tuple) and len(result) == 4:
            return result
        try:
            record = result["record"]
            crossref = (
                record["config_backend"],
                record["config_generation"],
                record["config_head"],
            )
            state = record["state"]
            float(state["expires_at"])
            return str(result["head"]), state, crossref, dict(record.get("hive_policies") or {})
        except (KeyError, TypeError, ValueError, AttributeError):
            raise HqPlaneUnavailable(
                "read_authority: the verified result is not an authority"
            ) from None

    def authority_status(self):
        enforce = authority_enforced()
        revision, state, *_ = self.authority_state(allow_expired=not enforce)
        ready = enforce or self.clock() < state["expires_at"]
        return {"revision": revision, "state": state, "authority_ready": ready}

    def authority_signature(self, revision, state):
        """The signature verdict of the authority at `revision`, verified here in either
        authority mode (trusted mode's response verifier checks no signature).

        hq-service ``GET /authority`` is ``{head, record, signature}``: the signed record and
        the committed ``operator_signature`` column. The verdict is ``unavailable`` unless
        this read's head and state are the ones the status printed."""
        from .hq_sql_signatures import (
            authority_signature_report,
            signature_report,
            verify_authority,
        )

        envelope = self._signed_authority()
        try:
            head, record, signature = (envelope[k] for k in ("head", "record", "signature"))
            same = head == revision and record["state"] == state
        except (KeyError, TypeError):
            return signature_report("unavailable")
        if not same:
            return signature_report("unavailable")
        return authority_signature_report(
            signature,
            public_key=self._operator_public_key,
            verify=lambda: verify_authority(
                record, signature, granted_public_key=self._operator_public_key
            ),
        )

    def eligibility_authority_status(self):
        """The verified authority status (``revision``, ``state``, ``authority_ready``)."""
        return self.authority_status()

    def read_eligibility(self, manifest, *, now=None, prefix=None):
        """``(head, desired, observation)``, bound to the signed authority record (bh-h9dn1).

        hq-service ``GET /eligibility/{frame}`` (v0.1.0, ``EligibilityRead``) is ``{head,
        config_head, frame_id, active, principal, epoch, route, liveness, release}``; the adapter
        returns it beside the verified ``authority`` envelope it checked head and config head
        against. The plane further requires the ``active`` grant to be the signed record's own
        and the committed manifest to be that grant's incarnation (the SQL plane's check), asks
        the service to judge the manifest's release, and folds principal, epoch, route,
        liveness and the release verdict into a session-carrier observation
        (:func:`beadhive.hq_api_eligibility.eligibility`), so the frame predicates evaluate as
        on the SQL session carrier. ``prefix`` also reads the hive's lease row for
        ``current_hive_lease_holder``. A 3-tuple (the SQL adapter's shape) passes through."""
        return self._eligibility(manifest, prefix=prefix)[0]

    def _eligibility(self, manifest, *, prefix=None, hive_lease=None):
        """``((head, desired, observation), active, policies)``; ``hive_lease`` is an
        already-read ``(revision, lease)`` for ``prefix``'s holder predicate."""
        from . import hq_api_eligibility as api_reads

        measured = api_reads.manifest_release(manifest)
        result = self._port_call(
            "read_eligibility",
            manifest.frame_id,
            **({"measured": measured} if measured is not None else {}),
        )
        if isinstance(result, tuple) and len(result) == 3:
            return result, None, {}
        lease_error = None
        if hive_lease is None and prefix is not None:
            # The lease row feeds ONE predicate, ``current_hive_lease_holder`` (bh-5i27m): a
            # failed lease read fails that predicate closed (no holder) and is surfaced as the
            # observation's ``reason``; it is not an authority read failure, so the frame's
            # other predicates are still judged on the signed eligibility read.
            try:
                hive_lease = self._hive_lease_row(prefix)
            except authority_mode.AuthorityEnforcementError:
                raise
            except (ValueError, OSError, RuntimeError) as exc:
                lease_error = f"hive lease unavailable for {prefix}: {exc}"
        try:
            head, active, desired, policies, observation = api_reads.eligibility(
                result,
                manifest,
                enforce=authority_enforced(),
                measured=measured,
                hive_lease=hive_lease[1] if hive_lease is not None else None,
            )
        except api_reads.ApiReadError as exc:
            raise self._api_read_error("read_eligibility", exc) from None
        if observation is None:  # no active grant
            from .host_heartbeat_core import VerifiedObservation

            observation = VerifiedObservation(
                status="missing", verified=True, age_basis="hq-server-session-row"
            )
        elif lease_error is not None:
            observation = dataclasses.replace(observation, reason=lease_error)
        return (head, desired, observation), active, policies

    def _hive_lease_row(self, prefix):
        """``(revision, lease)``: the hive's lease row, unqualified; ``("", None)`` when the
        service knows no lease for ``prefix`` (``unknown_prefix``: never adopted)."""
        from . import hq_api_eligibility as api_reads

        try:
            body = self._port_call("read_hive_lease", prefix)
        except HqPlaneRefused as exc:
            if exc.code == "unknown_prefix":
                return "", None
            raise
        if isinstance(body, tuple) and len(body) == 2:  # the SQL adapter's shape
            return body
        try:
            return api_reads.hive_lease(prefix, body)
        except api_reads.ApiReadError as exc:
            raise self._api_read_error("read_hive_lease", exc) from None

    def read_hive_lease_record(self, prefix, *, holder_identity=None, incumbent_identity=None):
        """``(revision, lease)`` over the port's hive-lease read (bh-h9dn1).

        Unqualified, the row as stored. ``incumbent_identity`` returns it only when it names
        that host and the host holds a current grant in the signed authority; ``holder_identity``
        only when, in addition, the holder's grant is active, uncordoned and bound to the hive's
        signed policy and its session evidence passes (the SQL session reader's conjuncts:
        epoch, fresh session, conformance, release, current holder), or an emergency grant is
        locally active. The api lease carries no authority envelope, so the SQL reader's
        same-incarnation lineage check is the signed grant's holder identity here."""
        from .frame_emergency import locally_active
        from .hq_authority_guard import emergency_review_required

        if holder_identity is not None and incumbent_identity is not None:
            raise ControlPlaneError("hive lease identity qualifier ambiguous")
        revision, lease = self._hive_lease_row(prefix)
        identity = holder_identity if holder_identity is not None else incumbent_identity
        if lease is None or identity is None:
            return revision, lease
        if lease.host_id != identity:
            return revision, None
        try:
            manifest = self.load_host_manifest(identity)
        except FileNotFoundError:
            return revision, None
        (_head, _desired, observation), active, policies = self._eligibility(
            manifest, prefix=prefix, hive_lease=(revision, lease)
        )
        if active is None:
            return revision, None
        emergency = locally_active(active, prefix, self.clock())
        waive = authority_mode.content_waived()
        if not waive and emergency_review_required(active) and not emergency:
            return revision, None
        if incumbent_identity is not None:
            return revision, lease
        policy = policies.get(prefix)
        authority_ok = waive or not (
            active["state"] != "active"
            or active["cordoned"]
            or policy is None
            or authority_enforced()
            and (
                self.clock() >= policy["valid_until"]
                or policy["config_revision"] != active["authority"]["config_revision"]
            )
        )
        session_ok = (
            getattr(observation, "session_epoch_matches", False)
            and not observation.candidate
            and getattr(observation, "authenticated_fresh_heartbeat", False)
            and getattr(observation, "conformance_pass", False)
            and getattr(observation, "release_matches", False)
            and getattr(observation, "current_hive_lease_holder", False)
        )
        if (
            not authority_ok
            or not observation.verified
            or not session_ok
            or (not observation.fresh and not emergency)
        ):
            return revision, None
        return revision, lease

    def read_hive_lease(self, prefix, *, holder_identity=None):
        return self.read_hive_lease_record(prefix, holder_identity=holder_identity)[1]

    def publish_hive_lease(self, prefix, lease, *, expected, operation, force=False):
        """Submit this frame's signed hive-lease request through the port (bh-h9dn1).

        hq-service v0.1.0 ``POST /hive-leases/{prefix}`` takes the same signed request envelope
        the SQL frame writes to its inbox (``beadhive/sql-hive-lease/v1``/``v2``,
        :func:`~beadhive.hq_sql_signatures.sign_hive_request`) and decides it at once
        (``lease.Decide``); the answer's revision is the new lease revision, the next CAS. The
        request is built from this frame's verified grant and route
        (:func:`beadhive.hq_frame_grant.frame_grant`; ``authority_revision`` is the verified
        head) with the SQL plane's own client-side checks. A refusal is :class:`HqPlaneRefused`
        carrying the service's code; a write whose outcome is unknown is
        :class:`HqLeaseUnknown`. Never SQL."""
        import importlib
        import uuid

        from . import host
        from .host_lease_contracts import HostLease, lease_ref
        from .hq_port import HqOutcomeUnknown
        from .hq_sql_signatures import SqlSignatureError, sign_hive_request

        lease_ref(prefix)
        if (
            force
            or operation not in {"adopt", "renew", "release"}
            or not isinstance(lease, HostLease)
            or not isinstance(expected, str)
        ):
            raise ControlPlaneError("frame hive lease proposal requires bound unforced operation")
        frame = host.enrolled_frame_id()
        if not frame:
            raise ControlPlaneError("AUTHORITY_NOT_READY: this host has no host.frame_id")
        result = self._port_call("read_eligibility", frame)
        # Resolved by name: hq_frame_grant reads this module's ApiControlPlane, and a static
        # edge would add an import cycle to the reviewed snapshot (as ``_api_port``).
        frame_grant = importlib.import_module(f"{__package__}.hq_frame_grant").frame_grant
        try:
            grant = frame_grant(result, frame)
        except HqRefused as exc:
            raise HqPlaneRefused(exc.code, f"publish_hive_lease: {exc.reason}") from None
        except HqUnavailable as exc:
            raise HqPlaneUnavailable(f"publish_hive_lease: {exc}") from None
        record, route = grant.record, grant.route
        moving = operation in {"adopt", "renew"}
        if (
            moving
            and (record["state"] != "active" or record["cordoned"])
            or operation != "release"
            and lease.host_id != route.holder_identity
            or operation == "release"
            and lease.host_id != ""
        ):
            raise ControlPlaneError("hive lease proposal requires exact active incarnation")
        if operation != "release":
            from .frame_emergency import cap_lease

            lease = cap_lease(record, prefix, lease, self.clock())
        authority = record["authority"]
        request_id = str(uuid.uuid4())
        request = {
            "domain": (
                "beadhive/sql-hive-lease/v2"
                if authority.get("beadyard_id") is not None
                else "beadhive/sql-hive-lease/v1"
            ),
            "request_id": request_id,
            "principal": route.principal,
            "frame_id": route.frame_id,
            "holder_identity": route.holder_identity,
            "instance_ref": route.instance_ref,
            "epoch": route.epoch,
            "key_fingerprint": route.signer_fingerprint,
            "audience": authority["audience"],
            "config_revision": authority["config_revision"],
            "authority_revision": grant.head,
            "prefix": prefix,
            "expected_revision": expected,
            "operation": operation,
            "force": False,
            "lease": lease.to_record(),
        }
        if authority.get("beadyard_id") is not None:
            request["beadyard_id"] = authority["beadyard_id"]
        try:
            envelope = sign_hive_request(request, signing_key=host.signing_key())
        except SqlSignatureError as exc:
            raise ControlPlaneError(f"hive lease request signing failed: {exc}") from None
        try:
            submission = self._port_call("submit_hive_lease", grant.anchor, prefix, envelope)
        except HqOutcomeUnknown:
            raise HqLeaseUnknown(request_id, "", expected, "unknown") from None
        if submission.outcome == "refused":
            raise HqPlaneRefused(
                submission.refusal or "refused",
                f"hq-service refused the hive lease {operation} for {prefix} (request "
                f"{request_id}): {submission.refusal}. A definite refusal, NOT an HQ outage; the "
                f"CAS revision {expected or '(absent)'} was not consumed"
                + _lease_refusal_hint(submission.refusal),
            )
        if not submission.revision:
            raise HqLeaseUnknown(request_id, submission.digest, expected, "unknown")
        return submission.revision

    # ---- registration evidence (bh-igd1m): the SQL plane's publish_registration(_evidence) --

    def publish_registration_evidence(self, manifest, *, signing_key, snapshot=None):
        """Submit this incarnation's signed registration through ``POST /registrations``.

        The request is the SQL plane's (:meth:`SqlControlPlane.publish_registration_evidence`):
        ``beadhive/sql-registration/v2`` when the manifest binds a beadyard (``v1`` otherwise),
        the full manifest, and the grant's identity, audience and verified authority head,
        signed by this frame's own key (:func:`~beadhive.hq_sql_signatures.sign_registration`).
        The grant and route come from the verified eligibility read
        (:func:`beadhive.hq_frame_grant.frame_grant`), the beadyard from the bound config
        snapshot; the same client-side checks refuse a manifest that is not this grant's.

        hq-service decides at once (``store/registration.go``): the answer is the accepted
        revision ``sha256:<request digest>``. A refusal is :class:`HqPlaneRefused` with the
        service's code. A timeout or lost connection after the request was sent is a
        :class:`ControlPlaneError` naming the request (the outcome is unknown). A 5xx answer is
        :class:`HqPlaneUnavailable`, but the adapter cannot tell a failure before the commit
        from one after it, so the registration MAY be stored then too; both messages say so
        (a repeat is then refused ``evidence_conflict``). Every error's text is bh's fixed text
        or the :mod:`~beadhive.heartbeat_diagnostics` allow-list description: never exception
        text, key material or a response body. Never SQL."""
        import importlib
        import uuid

        from . import heartbeat_diagnostics, host, hosts
        from .hq_sql_signatures import SqlSignatureError, sign_registration

        method = "publish_registration"
        manifest = hosts.HostManifest.model_validate(manifest)
        # The manifest's frame, as the join before this reads it; an enrolled host.frame_id must
        # agree. The Gateway binds the eligibility read to the caller's own frame anyway.
        frame = manifest.frame_id
        enrolled = host.enrolled_frame_id()
        if not frame or (enrolled and enrolled != frame):
            raise ControlPlaneError("registration manifest differs from this host's frame")
        frame_grant = importlib.import_module(f"{__package__}.hq_frame_grant").frame_grant
        try:
            result = self.port.read_eligibility(frame, deadline=time.monotonic() + self._deadline_s)
            grant = frame_grant(result, frame)
        except HqRefused as exc:
            raise HqPlaneRefused(
                exc.code, f"{method}: {heartbeat_diagnostics.describe(exc)}"
            ) from None
        except (HqUnavailable, HqDeadline) as exc:
            raise HqPlaneUnavailable(f"{method}: {heartbeat_diagnostics.describe(exc)}") from None
        if snapshot is None:
            snapshot = self._registration_snapshot()
        if snapshot.commit_revision != grant.config_head:
            raise ControlPlaneError(
                f"{method}: authority moved between the eligibility and config reads"
            )
        record, route = grant.record, grant.route
        authority = record["authority"]
        if (
            manifest.frame_id != route.frame_id
            or manifest.host_id != route.holder_identity
            or manifest.instance_ref != route.instance_ref
            or authority["key_fingerprint"] != route.signer_fingerprint
            or manifest.beadyard_id != snapshot.beadyard_id
            or manifest.beadyard_id != authority.get("beadyard_id")
        ):
            raise ControlPlaneError("registration manifest differs from current grant")
        request_id = str(uuid.uuid4())
        request = {
            "domain": (
                "beadhive/sql-registration/v2"
                if manifest.beadyard_id is not None
                else "beadhive/sql-registration/v1"
            ),
            "request_id": request_id,
            "principal": route.principal,
            "frame_id": route.frame_id,
            "holder_identity": route.holder_identity,
            "instance_ref": route.instance_ref,
            "epoch": route.epoch,
            "key_fingerprint": route.signer_fingerprint,
            "audience": authority["audience"],
            "authority_revision": grant.head,
            "manifest": manifest.model_dump(mode="json", exclude_none=True),
        }
        if manifest.beadyard_id is not None:
            request["beadyard_id"] = manifest.beadyard_id
        try:
            envelope = sign_registration(request, signing_key=signing_key)
        except SqlSignatureError as exc:
            raise ControlPlaneError(
                f"registration signing failed: {heartbeat_diagnostics.safe_message(str(exc))}"
            ) from None
        try:
            submission = self.port.submit_registration(
                grant.anchor, envelope, deadline=time.monotonic() + self._deadline_s
            )
        except HqOutcomeUnknown:
            raise ControlPlaneError(
                f"{method}: the outcome of registration {request_id} is unknown; it may have "
                "been accepted. A repeat for this incarnation is refused evidence_conflict "
                "if it was"
            ) from None
        except HqRefused as exc:  # a malformed call (bad_request) is not a Submission
            raise HqPlaneRefused(
                exc.code, f"{method}: {heartbeat_diagnostics.describe(exc)}"
            ) from None
        except (HqUnavailable, HqDeadline) as exc:
            raise HqPlaneUnavailable(
                f"{method}: {heartbeat_diagnostics.describe(exc)}. If hq-service answered 5xx, "
                f"registration {request_id} may still have been stored; a repeat for this "
                "incarnation is refused evidence_conflict if it was"
            ) from None
        if submission.outcome == "refused":
            code = submission.refusal or "refused"
            raise HqPlaneRefused(
                code,
                f"hq-service refused the registration of {route.holder_identity} epoch "
                f"{route.epoch} (request {request_id}): code={code}. A definite refusal, NOT "
                "an HQ outage",
            )
        if not submission.revision:
            raise HqPlaneUnavailable(f"{method}: hq-service response carries no revision")
        return submission.revision

    def _registration_snapshot(self):
        """The bound config snapshot for a registration, its read errors described through the
        allow-list (:func:`safe_plane_error`): ``_port_call`` keeps the adapter's text, which
        can carry URLs and credential references."""
        try:
            return self._bound_snapshot()
        except (HqPlaneUnavailable, HqPlaneRefused) as exc:
            raise safe_plane_error("publish_registration", exc) from None

    def publish_registration(self, manifest, *, attempts=3):
        """The SQL plane's :meth:`SqlControlPlane.publish_registration` on hq-service: the
        committed manifest of ``manifest`` (a host id) or the given ``HostManifest``, signed
        with this host's recorded frame key and submitted once. ``attempts`` is validated as
        on SQL; nothing is retried (the service answers at once). Returns ``True``."""
        from . import host, hosts

        if type(attempts) is not int or attempts < 1:
            raise ControlPlaneError("registration attempt bound invalid")
        snapshot = None
        if isinstance(manifest, hosts.HostManifest):
            record = manifest
        elif isinstance(manifest, str):
            snapshot = self._registration_snapshot()
            try:
                record = _committed_host_manifest(snapshot, manifest)
            except CommittedManifestAbsent:
                raise ControlPlaneError("committed host manifest unavailable") from None
        else:
            raise ControlPlaneError("validated registration manifest required")
        key = host.signing_key()
        if not key:
            raise ControlPlaneError("frame registration requires its own runtime signing key")
        self.publish_registration_evidence(record, signing_key=key, snapshot=snapshot)
        return True

    def hive_policy_binding(self, prefix, *, holder_identity=None):
        """Read-only: is ``holder_identity``'s grant bound to ``prefix``'s signed frame policy
        (``bh host eligible --hive``'s ``hive_policy_bound``)? The SQL plane's dict, read from
        the verified signed authority. ``holder_identity`` defaults to this host."""
        if holder_identity is None:
            from . import host

            holder_identity = host.host_id()
        _head, state, _crossref, policies = self.authority_state(
            allow_expired=not authority_enforced()
        )
        matches = [
            (frame_id, name, grant)
            for frame_id, entry in (state.get("frames") or {}).items()
            for name in ("active", "candidate")
            if (grant := (entry or {}).get(name)) is not None
            and grant["authority"]["holder_identity"] == holder_identity
        ]
        if len(matches) != 1:
            raise ControlPlaneError(f"no unique current grant for {holder_identity}")
        frame_id, slot, grant = matches[0]
        policy = policies.get(prefix)
        grant_revision = grant["authority"]["config_revision"]
        return {
            "prefix": prefix,
            "frame_id": frame_id,
            "slot": slot,
            "grant_config_revision": grant_revision,
            "policy_config_revision": policy["config_revision"] if policy else None,
            "bound": policy is not None
            and slot == "active"
            and policy["config_revision"] == grant_revision,
            "repair": (
                f"bh hq authority rebind --frame {frame_id} --expected-revision <R> "
                "--operator-key <key> --confirm (R from `bh hq authority status`; "
                "--operator-key may be omitted in trusted mode)"
            ),
            "repair_caveat": _frame_rebind_caveat("api"),
        }

    def observe(self, manifest, *, now=None, observer_dir=None):
        if observer_dir is not None:
            raise ControlPlaneError("api observer storage is protected server-local custody")
        return self.read_eligibility(manifest, now=now)[2]

    def renew(self, *, expected, operator_key, duration=None, ceiling=None, frame=None):
        """Rebind through ``POST /authority/rebind/{plan,apply}`` (bh-lejfy). With ``frame``,
        :attr:`last_frame_rebind` then holds what the applied rebind did to the frame's
        principal (bh-vjfwrc), for the CLI to report; ``None`` until a frame rebind applies."""
        from . import hq_api_operator

        self.last_frame_rebind = None
        seen = {}
        try:
            head = hq_api_operator.rebind(
                self,
                expected=expected,
                operator_key=operator_key,
                duration=duration,
                ceiling=ceiling,
                frame=frame,
                report=seen,
            )
            if frame:
                self.last_frame_rebind = seen
            return head
        except hq_api_operator.ApiOperatorError as exc:
            raise ControlPlaneError(str(exc)) from None

    def rebind_plan(self, *, expected="", duration=None, ceiling=None, frame=None):
        """``bh hq authority rebind --plan``: ``POST /authority/rebind/plan`` only (bh-hb75g)."""
        from . import hq_api_operator

        try:
            return hq_api_operator.rebind_plan(
                self, expected=expected, duration=duration, ceiling=ceiling, frame=frame
            )
        except hq_api_operator.ApiOperatorError as exc:
            raise ControlPlaneError(str(exc)) from None

    def operator_publish_manifest(self, manifest, **kwargs):
        """``bh hq authority publish-manifest``: the signed manifest publication that also
        rebinds (``POST /manifests/{host_id}/publish/{plan,apply}``, hq-service v0.1.3)."""
        from . import config_publish_signal, hq_api_operator

        try:
            return hq_api_operator.publish_manifest(self, manifest, **kwargs)
        except hq_api_operator.ApiOperatorError as exc:
            raise ControlPlaneError(str(exc)) from None
        finally:
            if not kwargs.get("plan_only"):
                config_publish_signal.published()

    def release_policy(self, frame, action="plan", **kwargs):
        """Release-policy plan/apply through ``POST /authority/release-policy/{frame}/...``."""
        from . import hq_api_operator

        try:
            return hq_api_operator.release_policy(self, frame, action, **kwargs)
        except hq_api_operator.ApiOperatorError as exc:
            raise ControlPlaneError(str(exc)) from None

    def lifecycle(self, verb, *_args, **_kwargs):
        """Frame lifecycle verbs have no hq-service route yet (``lifecycle`` stays in
        :data:`API_UNROUTED`). Emergency admission/revocation is the operator's break-glass, so
        its refusal names the explicit way out rather than the generic unrouted error: the
        protected SQL route, opted into for this one invocation (bh-4y946b). Nothing is
        written and SQL is never tried implicitly."""
        if verb in EMERGENCY_VERBS:
            raise HqPlaneUnavailable(
                f"lifecycle: {verb}: hq-service has no emergency-admission route, so an "
                "hq.route api host cannot write it; opt in to the protected SQL route for "
                f"this one command: BH_HQ_ROUTE=sql {config.BINARY_ALIAS} host {verb} ... "
                "--operator-settings <file> (or $BH_HQ_OPERATOR_SETTINGS) naming the "
                "hq.sql.authority_writer binding"
            )
        raise _no_api_route("lifecycle")

    def __getattr__(self, name):
        if name in API_UNROUTED:

            def unrouted(*_args, **_kwargs):
                raise _no_api_route(name)

            return unrouted
        raise AttributeError(name)
