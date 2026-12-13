"""Raw HQ documents must satisfy their declared contracts without changing bytes."""

from __future__ import annotations

import base64
import os
import subprocess
import warnings

import pytest

from beadhive import hq_document_validation
from beadhive.beadyard_identity import new_document, parse_document
from beadhive.hive_schema import HiveSchemaRecord as LegacyHiveSchemaRecord
from beadhive.hive_schema_contracts import HiveSchemaRecord
from beadhive.hq_document_validation import (
    DocumentValidationError,
    clear_validated_snapshots,
    validate_document,
    validate_documents,
    validate_documents_memoized,
    validate_repair_carrier,
    validate_settings_mapping,
)
from beadhive.modules.config.contracts import BeadhiveConfig
from beadhive.modules.config.domain.ports import FleetConfigDocument
from beadhive.signer_policy import _KEY_TYPES, SignerPolicyError, validate_allowed_signers


def test_hive_record_reexport_is_same_pure_contract():
    assert LegacyHiveSchemaRecord is HiveSchemaRecord
    assert HiveSchemaRecord.model_fields["schema_version"].description.startswith(
        "The real bd/Dolt migration-count"
    )


@pytest.mark.parametrize("version", [None, False, True, "1", 0, -1, 2, 1.0])
@pytest.mark.parametrize("scope", ["host", "fleet"])
def test_explicit_settings_version_must_be_current_integer(scope, version):
    with pytest.raises(DocumentValidationError) as captured:
        validate_settings_mapping({"schema_version": version}, scope=scope)
    assert captured.value.path == "schema_version"
    assert captured.value.code == "unsupported_schema_version"


def test_legacy_missing_version_checks_full_shape_without_stamping():
    document = {"work": {"max_commits": 3}}
    validate_settings_mapping(document, scope="fleet")
    assert "schema_version" not in document
    with pytest.raises(DocumentValidationError, match="schema_type"):
        validate_settings_mapping({"work": {"max_commits": "3"}}, scope="fleet")


@pytest.mark.parametrize("scope", ["host", "fleet"])
def test_tracker_github_timeout_cap_is_enforced_on_load_without_echoing_the_value(scope):
    def document(value):
        return {"plugins": {"tracker-github": {"timeout_seconds": value}}}

    for accepted in (0.5, 30, 300, 300.0):
        validate_settings_mapping(document(accepted), scope=scope)
    for refused in (300.0001, 301, 1e9):
        with pytest.raises(DocumentValidationError) as captured:
            validate_settings_mapping(document(refused), scope=scope)
        assert captured.value.path == "plugins.tracker-github.timeout_seconds"
        assert captured.value.code == "validation_timeout_seconds_above_300"
        assert str(refused) not in str(captured.value)


def test_legacy_beads_section_validates_live_engine_and_keeps_opaque_extensions():
    for beads in (None, {}, {"engine": None}, {"engine": ""}, {"engine": "bd"}):
        validate_settings_mapping({"beads": beads}, scope="host")
    validate_settings_mapping({"beads": {"engine": "bd", "extension": {"future": 1}}}, scope="host")
    for beads in (3, "bd", [], {"engine": 3}, {"engine": "br"}):
        with pytest.raises(DocumentValidationError):
            validate_settings_mapping({"beads": beads}, scope="host")


def test_validation_does_not_consult_ambient_settings(monkeypatch):
    monkeypatch.setenv("BH_DOLT__BACKEND", "invalid-ambient-backend")
    validate_settings_mapping({}, scope="fleet")
    validate_settings_mapping({"dolt": {"backend": "docker"}}, scope="host")


def test_ordered_snapshot_requires_exact_unique_documents():
    fleet = FleetConfigDocument("fleet.yaml", "schema_version: 1\n")
    workspace = FleetConfigDocument("workspace.toml", "# legacy empty provider list\n")
    validate_documents((fleet, workspace))
    with pytest.raises(DocumentValidationError, match="duplicate_path"):
        validate_documents((fleet, fleet))
    with pytest.raises(DocumentValidationError, match="required"):
        validate_documents((workspace,))


def test_memoized_snapshot_validation_reparses_only_changed_bytes(monkeypatch):
    """bh-931we: a byte-identical revision is not re-parsed; any change, and every failure,
    goes through the canonical validator again (a success is the only thing remembered)."""
    clear_validated_snapshots()
    seen = []
    real = hq_document_validation.validate_document
    monkeypatch.setattr(
        hq_document_validation,
        "validate_document",
        lambda path, content: (seen.append(path), real(path, content))[1],
    )
    fleet = FleetConfigDocument("fleet.yaml", "schema_version: 1\n")
    workspace = FleetConfigDocument("workspace.toml", "# legacy empty provider list\n")
    validate_documents_memoized((fleet, workspace))
    validate_documents_memoized((fleet, workspace))
    assert seen == ["fleet.yaml", "workspace.toml"]

    changed = FleetConfigDocument("fleet.yaml", "schema_version: 1\nmanaged_repos: []\n")
    validate_documents_memoized((changed, workspace))
    validate_documents_memoized((workspace, fleet))  # order is part of the identity
    assert len(seen) == 6

    invalid = FleetConfigDocument("fleet.yaml", "schema_version: 2\n")
    for _ in range(2):
        with pytest.raises(DocumentValidationError, match="unsupported_schema_version"):
            validate_documents_memoized((invalid,))
    assert seen[-2:] == ["fleet.yaml", "fleet.yaml"]
    with pytest.raises(DocumentValidationError, match="duplicate_path"):
        validate_documents_memoized((fleet, fleet))
    clear_validated_snapshots()


def test_beadyard_identity_document_is_validated_in_normal_and_repair_views():
    fleet = FleetConfigDocument("fleet.yaml", "schema_version: 1\n")
    identity = FleetConfigDocument("beadyard.json", new_document())
    assert parse_document(identity.content)
    validate_documents((fleet, identity))
    validate_repair_carrier((fleet, identity))
    for malformed in (
        '{"beadyard_id":"00000000-0000-0000-0000-000000000000"}',
        '{"beadyard_id":"not-a-uuid"}',
        '{"beadyard_id":"not-a-uuid","beadyard_id":"not-a-uuid"}',
    ):
        invalid = (fleet, FleetConfigDocument("beadyard.json", malformed))
        for validator in (validate_documents, validate_repair_carrier):
            with pytest.raises(DocumentValidationError, match="canonical_uuid4"):
                validator(invalid)


def test_raw_repair_view_retains_invalid_schema_but_rejects_unsafe_carriers():
    invalid_version = (FleetConfigDocument("fleet.yaml", "schema_version: true\n"),)
    validate_repair_carrier(invalid_version)
    with pytest.raises(DocumentValidationError, match="schema_version"):
        validate_documents(invalid_version)
    for unsafe in (
        FleetConfigDocument("fleet.yaml", "password: dummy-canary\n"),
        FleetConfigDocument("fleet.yaml", "url: https://user:dummy-canary@example.invalid\n"),
        FleetConfigDocument("../escape.yaml", "safe: true\n"),
        FleetConfigDocument("fleet.yaml", "invalid: [\n"),
    ):
        with pytest.raises(DocumentValidationError) as caught:
            validate_repair_carrier((unsafe,))
        assert "dummy-canary" not in str(caught.value)


def test_raw_schema_blocks_coercion_but_preserves_canonical_enum_strings_and_defaults():
    validate_settings_mapping({}, scope="fleet")
    validate_settings_mapping({"dolt": {"backend": "docker"}}, scope="host")
    validate_settings_mapping(
        {"work": {"routing": {"tiers": [{"model": "openai/gpt-5", "floor": "SIMPLE"}]}}},
        scope="fleet",
    )
    validate_settings_mapping({"managed_repos": [{"kind": ""}]}, scope="fleet")
    for document in (
        {"otel": {"enabled": "false"}},
        {"work": {"max_commits": "3"}},
        {"dolt": {"backend": "not-an-enum"}},
        {"work": {"routing": {"tiers": [{"model": "openai/gpt-5", "floor": "simple"}]}}},
        {
            "work": {
                "routing": {
                    "tiers": [{"model": "openai/gpt-5", "floor": "REASONING", "ceiling": "SIMPLE"}]
                }
            }
        },
    ):
        with pytest.raises(DocumentValidationError):
            validate_settings_mapping(document, scope="fleet")


def test_generated_schema_is_actual_canonical_contract():
    schema = BeadhiveConfig.model_json_schema()
    assert schema["properties"]["schema_version"]["default"] == 1
    # Published v1 keeps its historical output schema. The private HQ raw
    # validator derives its accepted input exceptions from these model owners.
    assert schema["$defs"]["RoutingTierConfig"]["properties"]["floor"]["$ref"] == (
        "#/$defs/ComplexityTier"
    )
    assert schema["$defs"]["ManagedRepoEntry"]["properties"]["kind"]["anyOf"][0]["enum"] == [
        "org-native",
        "personal",
        "prototype",
        "fork",
        "external",
        "hq",
    ]


def test_failure_never_renders_rejected_values_or_dynamic_keys():
    canary = "secret-canary-should-not-appear"
    with pytest.raises(DocumentValidationError) as captured:
        validate_settings_mapping({"metadata": {canary: [canary]}}, scope="host")
    assert canary not in str(captured.value)
    assert canary not in repr(captured.value)


def test_workspace_provider_contract_matches_pinned_git_workspace_1101():
    valid = (
        '[[provider]]\nprovider = "github"\nname = "one"\npath = "github"\n'
        'include = ["org/*"]\n[provider.extension]\nfuture = "opaque"\n'
    )
    validate_document("workspace.toml", valid)
    for invalid in (
        '[[provider]]\nprovider = "github"\nname = "one"\n',
        '[[provider]]\ntype = "github"\nname = "one"\npath = "github"\n',
        '[[provider]]\nprovider = ["github"]\nname = "one"\npath = "github"\n',
        '[[provider]]\nprovider = "github"\nname = 4\npath = "github"\n',
    ):
        with pytest.raises(DocumentValidationError):
            validate_document("workspace.toml", invalid)


def test_manifest_contracts_validate_identity_and_observed_beads_count():
    host = (
        "host_id: frame-1\nlabel: Frame\nos: linux\narch: x86_64\n"
        "role: executor\nidentity:\n  kind: none\n"
    )
    validate_document("hosts/frame-1.yaml", host)
    with pytest.raises(DocumentValidationError, match="schema_type"):
        validate_document("hosts/frame-1.yaml", host + "remote_only_hives: not-a-list\n")
    with pytest.raises(DocumentValidationError, match="path_identity_mismatch"):
        validate_document("hosts/frame-2.yaml", host)
    hive = (
        "provider: github\norg: acme\nrepo: app\nschema_version: 59\n"
        'observed_at: "2026-08-01T00:00:00Z"\n'
    )
    validate_document("hives/github/acme/app.yaml", hive)
    with pytest.raises(DocumentValidationError, match="schema_type"):
        validate_document(
            "hives/github/acme/app.yaml", hive.replace("schema_version: 59", "schema_version: '59'")
        )
    with pytest.raises(DocumentValidationError, match="path_identity_mismatch"):
        validate_document("hives/github/acme/other.yaml", hive)


def _generated_public_key(tmp_path, algorithm: str) -> tuple[str, str]:
    private = tmp_path / algorithm
    subprocess.run(
        ["ssh-keygen", "-q", "-t", algorithm, "-N", "", "-f", str(private)],
        check=True,
        capture_output=True,
        timeout=10,
    )
    key_type, encoded, *_ = private.with_suffix(".pub").read_text().split()
    return key_type, encoded


@pytest.mark.parametrize("algorithm", ["ed25519", "rsa", "ecdsa"])
@pytest.mark.usefixtures("runtime_test_scope")
def test_openssh_generated_signer_key_and_options(tmp_path, algorithm):
    key_type, key = _generated_public_key(tmp_path, algorithm)
    policy = (
        f'# policy\noperator@example.invalid namespaces="file,git",valid-after="20240101Z" '
        f"{key_type} {key} optional comment\n"
    )
    validate_allowed_signers(policy)
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(policy)
    result = subprocess.run(
        [
            "ssh-keygen",
            "-Y",
            "match-principals",
            "-f",
            str(allowed),
            "-I",
            "operator@example.invalid",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.stdout.strip() == "operator@example.invalid"


@pytest.mark.usefixtures("runtime_test_scope")
def test_openssh_signer_rejects_truncated_key_mismatch_and_bad_option(tmp_path):
    key_type, key = _generated_public_key(tmp_path, "ed25519")
    raw = base64.b64decode(key)
    truncated = base64.b64encode(raw[:-1]).decode()
    for invalid in (
        "operator@example.invalid ssh-ed25519 not-base64!",
        f"operator@example.invalid {key_type} {truncated}",
        f"operator@example.invalid ssh-rsa {key}",
        f"operator@example.invalid unknown-opt=yes {key_type} {key}",
        f"operator@example.invalid valid-after=20241399 {key_type} {key}",
    ):
        with pytest.raises(SignerPolicyError):
            validate_allowed_signers(invalid)


def _ssh_string(value: bytes) -> bytes:
    return len(value).to_bytes(4, "big") + value


@pytest.mark.usefixtures("runtime_test_scope")
def test_openssh_certificate_and_security_key_carrier_shapes(tmp_path):
    _generated_public_key(tmp_path, "ed25519")
    ca = tmp_path / "ca"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(ca)],
        check=True,
        capture_output=True,
        timeout=10,
    )
    leaf = tmp_path / "ed25519.pub"
    subprocess.run(
        ["ssh-keygen", "-q", "-s", str(ca), "-I", "test", "-n", "operator", str(leaf)],
        check=True,
        capture_output=True,
        timeout=10,
    )
    cert_type, cert_blob, *_ = (tmp_path / "ed25519-cert.pub").read_text().split()
    validate_allowed_signers(f"operator@example.invalid {cert_type} {cert_blob}\n")
    cert_raw = base64.b64decode(cert_blob)
    with pytest.raises(SignerPolicyError, match="invalid_public_key"):
        validate_allowed_signers(
            f"operator@example.invalid {cert_type} {base64.b64encode(cert_raw[:-1]).decode()}\n"
        )

    _, encoded = _generated_public_key(tmp_path, "ecdsa")
    original = base64.b64decode(encoded)
    type_length = int.from_bytes(original[:4], "big")
    material = original[4 + type_length :]
    sk_type = b"sk-ecdsa-sha2-nistp256@openssh.com"
    sk_blob = _ssh_string(sk_type) + material + _ssh_string(b"ssh:")
    validate_allowed_signers(
        f"operator@example.invalid {sk_type.decode()} {base64.b64encode(sk_blob).decode()}\n"
    )


@pytest.mark.usefixtures("runtime_test_scope")
def test_signer_rejects_ecdsa_off_curve(tmp_path):
    key_type, encoded = _generated_public_key(tmp_path, "ecdsa")
    raw = bytearray(base64.b64decode(encoded))
    raw[-1] ^= 0x80
    with pytest.raises(SignerPolicyError, match="invalid_public_key"):
        validate_allowed_signers(
            f"operator@example.invalid {key_type} {base64.b64encode(raw).decode()}"
        )


def _counted_settings_validation(monkeypatch) -> list[tuple[dict, str]]:
    monkeypatch.setattr(hq_document_validation, "_EMPTY_VALID", set())
    original = hq_document_validation._validate_mapping
    calls: list[tuple[dict, str]] = []

    def counted(document, *, scope):
        calls.append((dict(document), scope))
        return original(document, scope=scope)

    monkeypatch.setattr(hq_document_validation, "_validate_mapping", counted)
    return calls


def test_an_empty_settings_layer_is_validated_once_per_scope(monkeypatch):
    calls = _counted_settings_validation(monkeypatch)

    for _ in range(3):
        validate_settings_mapping({}, scope="fleet")
        validate_settings_mapping({}, scope="host")

    assert calls == [({}, "fleet"), ({}, "host")]


def test_a_non_empty_settings_layer_is_validated_every_time(monkeypatch):
    calls = _counted_settings_validation(monkeypatch)
    validate_settings_mapping({}, scope="fleet")

    for _ in range(2):
        with pytest.raises(DocumentValidationError):
            validate_settings_mapping({"work": {"max_commits": "3"}}, scope="fleet")
        validate_settings_mapping({"dolt": {"backend": "docker"}}, scope="host")

    assert len(calls) == 5


def test_a_failed_empty_settings_validation_is_not_remembered(monkeypatch):
    monkeypatch.setattr(hq_document_validation, "_EMPTY_VALID", set())
    failures = []

    def refusing(document, *, scope):
        failures.append(scope)
        raise DocumentValidationError(scope, "<root>", "mapping_required")

    monkeypatch.setattr(hq_document_validation, "_validate_mapping", refusing)
    for _ in range(2):
        with pytest.raises(DocumentValidationError):
            validate_settings_mapping({}, scope="fleet")

    assert failures == ["fleet", "fleet"]
    assert hq_document_validation._EMPTY_VALID == set()


# Fixed fixture: the algorithms the signer parser is specified to accept. Independent of the
# host's OpenSSH build, so the parser test cannot drift with the runner image.
_SPECIFIED_KEY_ALGORITHMS = frozenset(
    {
        "ssh-ed25519",
        "ssh-rsa",
        "sk-ssh-ed25519@openssh.com",
        "sk-ecdsa-sha2-nistp256@openssh.com",
        "ecdsa-sha2-nistp256",
        "ecdsa-sha2-nistp384",
        "ecdsa-sha2-nistp521",
        "ssh-ed25519-cert-v01@openssh.com",
        "ssh-rsa-cert-v01@openssh.com",
        "sk-ssh-ed25519-cert-v01@openssh.com",
        "sk-ecdsa-sha2-nistp256-cert-v01@openssh.com",
        "ecdsa-sha2-nistp256-cert-v01@openssh.com",
        "ecdsa-sha2-nistp384-cert-v01@openssh.com",
        "ecdsa-sha2-nistp521-cert-v01@openssh.com",
    }
)


def _ssh_string(data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + data


def _dsa_style_blob() -> str:
    """A structurally well-formed ssh-dss public key: type, then the p, q, g, y integers."""
    fields = [b"ssh-dss", b"\x00\x81", b"\x00\x82", b"\x02", b"\x03"]
    return base64.b64encode(b"".join(_ssh_string(field) for field in fields)).decode("ascii")


def test_signer_parser_accepts_the_specified_key_algorithms():
    # Product decision (bh-sesnwe): the parser is a fail-closed allow-list, so algorithms it
    # cannot structurally validate (e.g. legacy ssh-dss) stay rejected rather than handled
    # generically. The test pins the allow-list to a fixed fixture, not to the host's ssh.
    assert _SPECIFIED_KEY_ALGORITHMS == _KEY_TYPES
    blob = _dsa_style_blob()
    # With a leading option the key-type position is evaluated, so the rejection reason is the
    # allow-list itself. If ssh-dss were admitted the reason would change (or the line pass).
    with pytest.raises(SignerPolicyError) as excinfo:
        validate_allowed_signers(f"a cert-authority ssh-dss {blob}\n")
    assert excinfo.value.code == "invalid_key_type"
    with pytest.raises(SignerPolicyError) as bare:
        validate_allowed_signers(f"a ssh-dss {blob}\n")
    assert bare.value.code == "invalid_options"


def _openssh_uncovered_algorithms() -> set[str]:
    result = subprocess.run(
        ["ssh", "-Q", "key"], check=True, capture_output=True, text=True, timeout=10
    )
    supported = set(result.stdout.splitlines())
    assert supported
    return supported - _KEY_TYPES


def _report_uncovered_algorithms(record_property) -> list[str]:
    """Report-only: surface extras in lane output (property, stdout, warning); never fail."""
    extras = sorted(_openssh_uncovered_algorithms())
    if extras:
        record_property("openssh_key_algorithms_outside_parser", ",".join(extras))
        message = "installed OpenSSH lists key algorithms outside the signer parser: " + ", ".join(
            extras
        )
        print(f"toolchain-conformance report-only: {message}")
        warnings.warn(message, UserWarning, stacklevel=2)
    return extras


@pytest.mark.usefixtures("runtime_test_scope")
def test_toolchain_conformance_installed_openssh_key_algorithms_are_reported(record_property):
    """Toolchain conformance, report-only: surfaces `ssh -Q key` algorithms the parser rejects."""
    _report_uncovered_algorithms(record_property)


@pytest.mark.usefixtures("runtime_test_scope")
def test_toolchain_conformance_reports_extras_from_a_stubbed_ssh(tmp_path, monkeypatch):
    stub = tmp_path / "bin" / "ssh"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\nprintf '%s\\n' ssh-ed25519 ssh-dss ssh-dss-cert-v01@openssh.com\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{os.environ['PATH']}")
    recorded: dict[str, str] = {}

    with pytest.warns(UserWarning, match="ssh-dss"):
        extras = _report_uncovered_algorithms(lambda key, value: recorded.update({key: value}))

    assert extras == ["ssh-dss", "ssh-dss-cert-v01@openssh.com"]
    assert recorded == {"openssh_key_algorithms_outside_parser": ",".join(extras)}
