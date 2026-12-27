"""On ``hq.route: api`` a fleet publication that loosens trust is refused (bh-ww127d).

bh signs nothing on that route yet, so the one rule in ``ApiConfigStore.publish_snapshot``
covers every fleet writer: ``config set``, ``config unset`` and the mode and profile verbs.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from beadhive import hq_control_plane, hq_trust_profile
from beadhive.cli import app
from beadhive.modules.config.domain.ports import FleetConfigDocument
from test_hq_api_config_publish import ConfigStub, home, stub
from test_hq_api_route_plane import api_host, no_sql, service

__all__ = ["ConfigStub", "api_host", "home", "no_sql", "service", "stub"]  # fixtures

HIVE = {"provider": "github", "org": "o", "repo": "r", "prefix": "r", "kind": "org-native"}
POLICY = {"config_revision": "c1", "evict_after_s": 60}


def _fleet(hq=None, hive=None, work=None, repos=None):
    data = {
        "schema_version": 1,
        "delimiter": "/",
        "providers": ["github"],
        "managed_repos": repos if repos is not None else [],
        "hq": {"mode": "dolt-server", **(hq or {})},
    }
    if hive is not None:
        data["hive"] = hive
    if work is not None:
        data["work"] = work
    return (FleetConfigDocument("fleet.yaml", json.dumps(data) + "\n"),)


def _repo(**extra):
    return [{**HIVE, **extra}]


def _trust(**entry):
    return {"validation_trust": {"gha": {"type": "gh-actions", **entry}}}


def _signers(*lines):
    return (*_fleet(), FleetConfigDocument("allowed_signers", "".join(f"{x}\n" for x in lines)))


#: (what is committed, what is published, the key bh names). Every one loosens.
LOOSER = {
    "profile": (_fleet(), _fleet(hq={"trust_profile": "open"}), "hq.trust_profile"),
    "profile-unset": (_fleet(hq={"trust_profile": "attested"}), _fleet(), "hq.trust_profile"),
    "profile-unknown": (_fleet(), _fleet(hq={"trust_profile": "lax"}), "hq.trust_profile"),
    "authority": (
        _fleet(),
        _fleet(hq={"default_authority_mode": "trusted"}),
        "hq.default_authority_mode",
    ),
    "authority-unset-to-profile-column": (
        _fleet(hq={"trust_profile": "trusted", "default_authority_mode": "signed"}),
        _fleet(hq={"trust_profile": "trusted"}),
        "hq.default_authority_mode",
    ),
    "admission": (_fleet(), _fleet(hq={"admission_policy": "open"}), "hq.admission_policy"),
    "admission-unset": (
        _fleet(hq={"trust_profile": "open", "admission_policy": "manual"}),
        _fleet(hq={"trust_profile": "open"}),
        "hq.admission_policy",
    ),
    "write-policy": (_fleet(), _fleet(hive={"write_policy": "open"}), "hive.write_policy"),
    "write-policy-unset": (
        _fleet(hive={"write_policy": "fenced"}),
        _fleet(),
        "hive.write_policy",
    ),
    "write-policy-of-one-hive": (
        _fleet(repos=_repo()),
        _fleet(repos=_repo(hive={"write_policy": "open"})),
        "managed_repos[].hive.write_policy",
    ),
    "write-policy-of-a-new-hive": (
        _fleet(),
        _fleet(repos=_repo(hive={"write_policy": "open"})),
        "managed_repos[].hive.write_policy",
    ),
    "integration-mode": (
        _fleet(),
        _fleet(work={"integration": {"mode": "shared"}}),
        "work.integration.mode",
    ),
    "signing": (_fleet(work={"enforce_signing": True}), _fleet(), "work.enforce_signing"),
    "signing-of-one-hive": (
        _fleet(work={"enforce_signing": True}, repos=_repo()),
        _fleet(work={"enforce_signing": True}, repos=_repo(work={"enforce_signing": False})),
        "managed_repos[].work.enforce_signing",
    ),
    "validation-trust": (
        _fleet(work=_trust()),
        _fleet(work=_trust(mode="shadow")),
        "work.validation_trust",
    ),
    "frame-requires": (
        _fleet(repos=_repo(frame_policy={**POLICY, "requires": {"isolation": "container"}})),
        _fleet(repos=_repo(frame_policy=POLICY)),
        "managed_repos[].frame_policy.requires",
    ),
    "frame-requires-across-a-rename": (
        _fleet(repos=_repo(frame_policy={**POLICY, "requires": {"isolation": "vm"}})),
        _fleet(repos=[{**HIVE, "prefix": "s", "frame_policy": POLICY}]),
        "managed_repos[].frame_policy.requires",
    ),
    "signer-added": (_signers("a key-a"), _signers("a key-a", "b key-b"), "allowed_signers"),
    "unreadable-committed": (
        (FleetConfigDocument("fleet.yaml", "hq: [planted\n"),),
        _fleet(),
        "fleet.yaml",
    ),
}

#: Tightening, and what decides neither trust nor a signature.
ALLOWED = {
    "profile": (_fleet(), _fleet(hq={"trust_profile": "attested"})),
    "authority": (_fleet(hq={"trust_profile": "trusted"}), _fleet()),
    "admission": (_fleet(hq={"admission_policy": "open"}), _fleet()),
    "write-policy": (_fleet(), _fleet(hive={"write_policy": "fenced"})),
    "integration-mode": (_fleet(work={"integration": {"mode": "shared"}}), _fleet()),
    "signing": (_fleet(), _fleet(work={"enforce_signing": True})),
    "validation-trust-off": (_fleet(work=_trust(mode="shadow")), _fleet(work=_trust())),
    "validation-trust-removed": (_fleet(work=_trust(mode="shadow")), _fleet()),
    "frame-requires-added": (
        _fleet(repos=_repo(frame_policy=POLICY)),
        _fleet(repos=_repo(frame_policy={**POLICY, "requires": {"isolation": "container"}})),
    ),
    "signer-removed": (_signers("a key-a", "b key-b"), _signers("a key-a")),
    "review-gate": (_fleet(), _fleet(work={"review_gate": "gh:pr"})),
}


@pytest.mark.parametrize("name", sorted(LOOSER))
def test_a_loosening_publication_is_named(name):
    before, after, key = LOOSER[name]
    assert key in hq_trust_profile.loosened(before, after)


@pytest.mark.parametrize("name", sorted(ALLOWED))
def test_tightening_and_unrelated_edits_are_not(name):
    before, after = ALLOWED[name]
    assert hq_trust_profile.loosened(before, after) == []


def _commit(stub, documents):
    stub.documents = [(d.path, d.content) for d in documents]


def _posts(stub):
    return [call for call in stub.calls if call[0] != "GET"]


def _cli(*argv):
    return CliRunner().invoke(app, list(argv))


def _assert_refused(result, stub, key):
    assert result.exit_code != 0, result.output
    # ``main`` prints a control-plane error; CliRunner keeps it as the exception.
    message = result.output + str(result.exception)
    assert key in message and "BH_HQ_ROUTE=sql" in message, message
    assert _posts(stub) == []


def test_the_store_refuses_before_any_post(home, stub):
    store = hq_control_plane.control_plane().config_store()
    with pytest.raises(hq_control_plane.ControlPlaneError, match="BH_HQ_ROUTE=sql"):
        store.publish_snapshot(_fleet(hq={"trust_profile": "open"}), expected_revision="head-1")
    assert _posts(stub) == []


@pytest.mark.parametrize(
    "key, value",
    [
        ("hq.trust_profile", "open"),
        ("hq.default_authority_mode", "trusted"),
        ("hive.write_policy", "open"),
    ],
)
def test_config_set_that_loosens_is_refused(home, stub, key, value):
    _commit(stub, _fleet())
    _assert_refused(_cli("config", "set", key, value, "--scope", "fleet"), stub, key)


def test_config_unset_that_falls_back_to_a_looser_default_is_refused(home, stub):
    _commit(stub, _fleet(hq={"trust_profile": "attested"}))
    result = _cli("config", "unset", "hq.trust_profile", "--scope", "fleet")
    _assert_refused(result, stub, "hq.trust_profile")


def test_config_set_that_tightens_is_published(home, stub):
    _commit(stub, _fleet())
    result = _cli("config", "set", "hive.write_policy", "fenced", "--scope", "fleet")
    assert result.exit_code == 0, result.output
    assert len(stub.sent("/config/apply")) == 1


@pytest.mark.parametrize(
    "verb, key",
    [
        ("mode-trusted", "hq.default_authority_mode"),
        ("profile-open", "hq.trust_profile"),
        ("profile-trusted", "hq.trust_profile"),
    ],
)
def test_a_verb_that_loosens_meets_the_same_rule(home, stub, monkeypatch, verb, key):
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")  # past the signed host's refusal
    _commit(stub, _fleet())
    _assert_refused(_cli("hq", "authority", verb, "--confirm"), stub, key)
